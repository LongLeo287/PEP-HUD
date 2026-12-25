# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only backpack inventory planner for Cooking, Crafting, and Flower Breeding.

Strictly evidence-backed against ``catalog.sqlite3``:
- **Cooking (Nấu ăn)**: evaluates all 164 verified recipes + 400 ingredient rows
  into ``craftable_now``, ``missing_one``, and ``unlock_suggestions``.
- **Crafting (Chế tạo)**: evaluates all 309 verified relational DIY crafting
  recipes + 590 ingredient rows from ``catalog_crafting_recipes`` and
  ``catalog_crafting_ingredients`` into ``craftable_now``, ``missing_one``, and
  ``unlock_suggestions`` alongside owned crafting materials; fails closed to
  ``status="data_unavailable"`` if a custom catalog lacks crafting tables.
- **Flower Breeding (Lai hoa)**: evaluates all 49 verified flower breeding pairs
  from ``catalog_flower_breeding`` into ``ready_to_breed``, ``missing_one_parent``,
  and ``unowned_child_suggestions``.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import re
import sqlite3
from typing import Any, Mapping, Sequence

from .database import BUNDLED_CATALOG, LocalDatabase
from .i18n import DEFAULT_LANGUAGE, normalize_language, resolve_localized_entity_name


_QUALITY_SUFFIX_RE = re.compile(r"\s*\((Cao Cấp|Đặc Biệt|Thường)\)\s*$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class IngredientCheck:
    ingredient_name: str
    required: int
    available: int
    missing: int
    quality_requirement: str | None = None
    resolution_kind: str = "exact"  # exact | category | unresolved


@dataclass(frozen=True, slots=True)
class CookingRecipePlan:
    recipe_id: int
    canonical_id: str | None
    name: str
    cookware: str | None
    category: str | None
    buff: str | None
    sell_value: int | None
    status: str  # craftable_now | missing_one | missing_more | data_unavailable
    max_servings: int
    ingredients: tuple[IngredientCheck, ...]
    missing_ingredients: tuple[IngredientCheck, ...]
    already_owned_dish: bool = False


@dataclass(frozen=True, slots=True)
class CookingPlanReport:
    status: str
    total_recipes: int
    craftable_now: tuple[CookingRecipePlan, ...]
    missing_one: tuple[CookingRecipePlan, ...]
    unlock_suggestions: tuple[CookingRecipePlan, ...]
    unresolved_ingredient_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CraftingRecipePlan:
    crafting_recipe_id: int
    diy_game_item_id: int | None
    output_canonical_id: str | None
    name: str
    category: str | None
    rarity: str | None
    sell_value: int | None
    status: str  # craftable_now | missing_one | missing_more
    max_craftable: int
    ingredients: tuple[IngredientCheck, ...]
    missing_ingredients: tuple[IngredientCheck, ...]
    already_owned: bool = False


@dataclass(frozen=True, slots=True)
class CraftingPlanReport:
    status: str  # available | data_unavailable
    reason: str | None
    craftable_catalog_furniture: int
    structured_recipes_available: int
    owned_materials: Mapping[str, int]
    owned_furniture_count: int
    total_recipes: int = 0
    craftable_now: tuple[CraftingRecipePlan, ...] = ()
    missing_one: tuple[CraftingRecipePlan, ...] = ()
    unlock_suggestions: tuple[CraftingRecipePlan, ...] = ()


@dataclass(frozen=True, slots=True)
class FlowerBreedingPlanItem:
    breeding_id: int
    species_name: str
    parent_a_id: str
    parent_a_name: str
    parent_a_qty: int
    parent_b_id: str
    parent_b_name: str
    parent_b_qty: int
    child_id: str
    child_name: str
    child_rarity: str | None
    child_owned_qty: int
    status: str  # ready_to_breed | missing_one_parent | missing_both_parents
    missing_parents: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FlowerBreedingPlanReport:
    status: str
    total_recipes: int
    ready_to_breed: tuple[FlowerBreedingPlanItem, ...]
    missing_one_parent: tuple[FlowerBreedingPlanItem, ...]
    unowned_child_suggestions: tuple[FlowerBreedingPlanItem, ...]


@dataclass(frozen=True, slots=True)
class BackpackPlanBundle:
    cooking: CookingPlanReport
    crafting: CraftingPlanReport
    flower_breeding: FlowerBreedingPlanReport


def _extract_quality_req(ingredient_name: str) -> tuple[str, str | None]:
    match = _QUALITY_SUFFIX_RE.search(ingredient_name)
    if not match:
        return ingredient_name.strip(), None
    base = ingredient_name[:match.start()].strip()
    return base, match.group(1).strip()


def _item_satisfies_quality(item: Mapping[str, Any], quality_req: str | None) -> bool:
    if not quality_req:
        return True
    req = quality_req.casefold()
    stars = int(item.get("badge_stars") or 0)
    disc_tier = str(item.get("disc_tier") or "").strip().casefold()
    if req == "đặc biệt":
        return disc_tier == "gold" or stars >= 2
    if req == "cao cấp":
        return disc_tier in {"purple", "gold"} or stars >= 1
    return True


def _normalize_inventory_entries(
    inventory: Mapping[str, int] | Sequence[Any],
) -> list[dict[str, Any]]:
    """Normalize either ``{canonical_id: qty}`` or ``StoredBackpackItem``/dict sequences."""
    entries: list[dict[str, Any]] = []
    if isinstance(inventory, Mapping):
        for cid, qty in inventory.items():
            if cid and int(qty) > 0:
                entries.append({
                    "canonical_id": str(cid),
                    "quantity": int(qty),
                    "badge_stars": 0,
                    "disc_tier": None,
                })
        return entries
    for raw in inventory:
        if isinstance(raw, Mapping):
            cid = raw.get("canonical_id")
            needs_rev = bool(raw.get("needs_review", False))
            qty = int(raw.get("quantity") or 0)
            stars = int(raw.get("badge_stars") or 0)
            disc_tier = raw.get("disc_tier")
        else:
            cid = getattr(raw, "canonical_id", None)
            needs_rev = bool(getattr(raw, "needs_review", False))
            qty = int(getattr(raw, "quantity", 0) or 0)
            stars = int(getattr(raw, "badge_stars", 0) or 0)
            disc_tier = getattr(raw, "disc_tier", None)
        if not needs_rev and cid and qty > 0:
            entries.append({
                "canonical_id": str(cid),
                "quantity": qty,
                "badge_stars": stars,
                "disc_tier": disc_tier,
            })
    return entries


def _load_catalog_meta(db: LocalDatabase) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]], dict[int, str]]:
    """Build read-only lookup maps from ``catalog_entities`` and ``catalog_entity_aliases``."""
    entities: dict[str, dict[str, Any]] = {}
    name_to_cids: dict[str, list[str]] = {}
    id_to_cid: dict[int, str] = {}

    for row in db.connection.execute(
        """SELECT id, canonical_id, canonical_name, domain, entity_kind, category, habitat, rarity, quality_label
           FROM catalog_entities WHERE active=1"""
    ):
        cid = str(row["canonical_id"])
        meta = dict(row)
        entities[cid] = meta
        id_to_cid[int(row["id"])] = cid
        cname = str(row["canonical_name"] or "").strip().casefold()
        if cname:
            name_to_cids.setdefault(cname, []).append(cid)

    for row in db.connection.execute(
        """SELECT e.canonical_id, a.alias
           FROM catalog_entity_aliases a
           JOIN catalog_entities e ON e.id = a.catalog_entity_id
           WHERE e.active=1 AND a.verification_status NOT IN ('stale', 'conflict')"""
    ):
        cid = str(row["canonical_id"])
        alias = str(row["alias"] or "").strip().casefold()
        if alias and cid not in name_to_cids.get(alias, ()):
            name_to_cids.setdefault(alias, []).append(cid)

    return entities, name_to_cids, id_to_cid


def _category_matcher_for(base_name: str):
    """Return a predicate ``(entity_meta) -> bool`` for verified broad cooking ingredient classes."""
    key = base_name.strip().casefold()
    if key == "cá":
        return lambda m: m.get("domain") == "fish"
    if key == "cá biển":
        return lambda m: m.get("domain") == "fish" and "đại dương" in str(m.get("habitat") or "").casefold()
    if key == "cá nước ngọt":
        return lambda m: m.get("domain") == "fish" and "đại dương" not in str(m.get("habitat") or "").casefold()
    if key == "cua":
        return lambda m: m.get("domain") == "shore_creatures" and "cua" in str(m.get("canonical_name") or "").casefold()
    if key in {"sinh vật biển", "hải sản"}:
        return lambda m: m.get("domain") == "shore_creatures"
    if key == "tôm":
        return lambda m: m.get("domain") == "shore_creatures" and "tôm" in str(m.get("canonical_name") or "").casefold()
    if key in {"ốc", "sò", "vỏ sò", "sò ốc"}:
        return lambda m: m.get("domain") in {"shore_creatures", "shells"} and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("ốc", "sò", "trai", "hàu", "nghêu")
        )
    if key == "tôm hùm":
        return lambda m: m.get("domain") == "shore_creatures" and "tôm hùm" in str(m.get("canonical_name") or "").casefold()
    if key == "ngũ cốc":
        return lambda m: m.get("domain") == "crops" and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("lúa mì", "lúa gạo", "lúa nước", "ngô")
        )
    if key == "hoa":
        return lambda m: m.get("domain") == "flowers" and str(m.get("entity_kind") or "") == "flower"
    if key == "trái cây":
        return lambda m: m.get("domain") in {"fruits", "luca_fruits"} or (
            m.get("domain") == "crops" and any(
                tok in str(m.get("canonical_name") or "").casefold()
                for tok in ("dưa lưới", "dâu", "dứa", "thanh long", "chanh dây", "việt quất", "táo", "cam", "lê", "đào")
            )
        )
    if key == "trái cây đỏ":
        return lambda m: m.get("domain") in {"fruits", "crops"} and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("táo", "dâu tây", "thanh long", "mận")
        )
    if key == "trái cây vàng":
        return lambda m: m.get("domain") in {"fruits", "crops"} and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("xoài", "dứa", "chanh dây", "dưa lưới")
        )
    if key == "trái cây xanh":
        return lambda m: m.get("domain") in {"fruits", "crops"} and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("bơ", "dưa lưới", "quả xương rồng")
        )
    if key == "trái cây xanh lam":
        return lambda m: m.get("domain") in {"fruits", "crops"} and "việt quất" in str(m.get("canonical_name") or "").casefold()
    if key == "trái cây hoặc hoa":
        fruit_fn = _category_matcher_for("trái cây")
        flower_fn = _category_matcher_for("hoa")
        return lambda m: flower_fn(m) or fruit_fn(m)
    if key == "nấm":
        return lambda m: "nấm" in str(m.get("canonical_name") or "").casefold() and m.get("domain") in {"trees", "materials", "crops", "ingredients"}
    if key in {"rau", "rau củ"}:
        return lambda m: m.get("domain") == "crops"
    if key == "rau củ đỏ":
        return lambda m: m.get("domain") == "crops" and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("cà chua", "ớt", "cà rốt")
        )
    if key == "rau củ vàng":
        return lambda m: m.get("domain") == "crops" and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("ngô", "khoai tây", "tỏi")
        )
    if key == "rau củ xanh":
        return lambda m: m.get("domain") == "crops" and any(
            tok in str(m.get("canonical_name") or "").casefold() for tok in ("bắp cải", "dưa chuột")
        )
    if key == "món thịt":
        return lambda m: m.get("domain") in {"fish", "shore_creatures"} or (
            m.get("domain") == "consumables" and any(
                tok in str(m.get("canonical_name") or "").casefold() for tok in ("thịt", "trứng")
            )
        )
    if key == "đồ chay":
        return lambda m: m.get("domain") in {"crops", "fruits", "flowers"} or (
            "nấm" in str(m.get("canonical_name") or "").casefold()
        )
    if "đồ chay" in key and "món thịt" in key:
        veg_fn = _category_matcher_for("đồ chay")
        meat_fn = _category_matcher_for("món thịt")
        return lambda m: veg_fn(m) or meat_fn(m)
    if key == "côn trùng":
        return lambda m: m.get("domain") == "insects"
    return None


def plan_cooking(
    database: LocalDatabase,
    inventory: Mapping[str, int] | Sequence[Any],
    *,
    known_recipe_ids: set[str] | frozenset[str] = frozenset(),
    locale: str = DEFAULT_LANGUAGE,
) -> CookingPlanReport:
    """Evaluate all active cooking recipes in ``catalog.sqlite3`` against backpack stock."""
    lang = normalize_language(locale)
    inv_entries = _normalize_inventory_entries(inventory)
    entities, name_to_cids, _ = _load_catalog_meta(database)
    owned_cids = {e["canonical_id"] for e in inv_entries}

    recipes_rows = database.connection.execute(
        "SELECT id, canonical_name, notes FROM recipes WHERE active=1 ORDER BY id"
    ).fetchall()
    if not recipes_rows:
        return CookingPlanReport("data_unavailable", 0, (), (), (), ())

    ing_by_recipe: dict[int, list[tuple[str, int]]] = {}
    for r in database.connection.execute(
        "SELECT recipe_id, ingredient_name, quantity FROM recipe_ingredients ORDER BY recipe_id, rowid"
    ):
        rid = int(r["recipe_id"])
        name = str(r["ingredient_name"] or "").strip()
        qty = max(1, int(round(float(r["quantity"] or 1.0))))
        if name:
            ing_by_recipe.setdefault(rid, []).append((name, qty))

    craftable_now: list[CookingRecipePlan] = []
    missing_one: list[CookingRecipePlan] = []
    unlock_suggestions: list[CookingRecipePlan] = []
    unresolved_ings: set[str] = set()

    for rec in recipes_rows:
        rid = int(rec["id"])
        meta_notes: dict[str, Any] = {}
        if rec["notes"]:
            try:
                parsed = json.loads(rec["notes"])
                if isinstance(parsed, dict):
                    meta_notes = parsed
            except (ValueError, TypeError):
                pass
        rec_cid = str(meta_notes.get("canonical_id")) if meta_notes.get("canonical_id") else None
        rec_name = (
            resolve_localized_entity_name(database, rec_cid, lang, fallback=str(rec["canonical_name"]))
            or str(rec["canonical_name"])
        )
        sell_val_raw = meta_notes.get("sell_value")
        sell_val = int(round(float(sell_val_raw))) if isinstance(sell_val_raw, (int, float)) else None
        raw_ings = ing_by_recipe.get(rid, [])
        if not raw_ings:
            continue

        checks: list[IngredientCheck] = []
        missing_checks: list[IngredientCheck] = []
        servings_bounds: list[int] = []

        for raw_name, req_qty in raw_ings:
            base_name, qual_req = _extract_quality_req(raw_name)
            base_key = base_name.casefold()
            exact_cids = set(name_to_cids.get(base_key, ()))
            cat_pred = _category_matcher_for(base_name)

            if exact_cids:
                res_kind = "exact"
                avail = sum(
                    e["quantity"] for e in inv_entries
                    if e["canonical_id"] in exact_cids and _item_satisfies_quality(e, qual_req)
                )
            elif cat_pred is not None:
                res_kind = "category"
                avail = sum(
                    e["quantity"] for e in inv_entries
                    if e["canonical_id"] in entities
                    and cat_pred(entities[e["canonical_id"]])
                    and _item_satisfies_quality(e, qual_req)
                )
            else:
                res_kind = "unresolved"
                unresolved_ings.add(raw_name)
                avail = 0

            short = max(0, req_qty - avail)
            chk = IngredientCheck(
                ingredient_name=raw_name,
                required=req_qty,
                available=avail,
                missing=short,
                quality_requirement=qual_req,
                resolution_kind=res_kind,
            )
            checks.append(chk)
            if short > 0:
                missing_checks.append(chk)
            servings_bounds.append(avail // req_qty)

        already_owned = bool(rec_cid and (rec_cid in owned_cids or rec_cid in known_recipe_ids))
        max_serv = min(servings_bounds) if servings_bounds else 0
        if not missing_checks:
            status = "craftable_now"
        elif len(missing_checks) == 1:
            status = "missing_one"
        else:
            status = "missing_more"

        plan = CookingRecipePlan(
            recipe_id=rid,
            canonical_id=rec_cid,
            name=rec_name,
            cookware=str(meta_notes["cookware"]) if meta_notes.get("cookware") else None,
            category=str(meta_notes["category"]) if meta_notes.get("category") else None,
            buff=str(meta_notes["buff"]) if meta_notes.get("buff") else None,
            sell_value=sell_val,
            status=status,
            max_servings=max_serv,
            ingredients=tuple(checks),
            missing_ingredients=tuple(missing_checks),
            already_owned_dish=already_owned,
        )
        if status == "craftable_now":
            craftable_now.append(plan)
            if not already_owned:
                unlock_suggestions.append(plan)
        elif status == "missing_one":
            missing_one.append(plan)
            if not already_owned:
                unlock_suggestions.append(plan)

    craftable_now.sort(key=lambda r: (-(r.sell_value or 0), -r.max_servings, r.name))
    missing_one.sort(key=lambda r: (r.missing_ingredients[0].missing, -(r.sell_value or 0), r.name))
    unlock_suggestions.sort(key=lambda r: (0 if r.status == "craftable_now" else 1, -(r.sell_value or 0), r.name))

    return CookingPlanReport(
        status="available",
        total_recipes=len(recipes_rows),
        craftable_now=tuple(craftable_now),
        missing_one=tuple(missing_one),
        unlock_suggestions=tuple(unlock_suggestions),
        unresolved_ingredient_names=tuple(sorted(unresolved_ings)),
    )


def plan_crafting(
    database: LocalDatabase,
    inventory: Mapping[str, int] | Sequence[Any],
    *,
    locale: str = DEFAULT_LANGUAGE,
) -> CraftingPlanReport:
    """Evaluate verified crafting recipes against backpack stock; never fabricate missing recipes."""
    lang = normalize_language(locale)
    inv_entries = _normalize_inventory_entries(inventory)
    entities, name_to_cids, _ = _load_catalog_meta(database)

    qty_by_cid: dict[str, int] = {}
    for e in inv_entries:
        qty_by_cid[e["canonical_id"]] = qty_by_cid.get(e["canonical_id"], 0) + e["quantity"]

    owned_materials: dict[str, int] = {}
    owned_furniture_count = 0
    for e in inv_entries:
        meta = entities.get(e["canonical_id"])
        if meta is None:
            continue
        domain = str(meta.get("domain") or "")
        if domain == "furniture":
            owned_furniture_count += e["quantity"]
        elif domain in {"wood", "materials", "shells", "flowers", "weeds", "fruits", "crops"}:
            cid = e["canonical_id"]
            fallback = str(meta.get("canonical_name") or cid)
            name = resolve_localized_entity_name(database, cid, lang, fallback=fallback) or fallback
            owned_materials[name] = owned_materials.get(name, 0) + e["quantity"]

    craftable_furniture = 0
    for (payload,) in database.connection.execute(
        "SELECT source_payload_json FROM catalog_entities WHERE domain='furniture' AND active=1"
    ):
        if not payload:
            continue
        try:
            d = json.loads(payload)
        except (ValueError, TypeError):
            continue
        if isinstance(d, dict) and d.get("how") == "craft":
            craftable_furniture += 1

    has_craft_table = bool(
        database.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_crafting_recipes'"
        ).fetchone()
    )
    recipe_rows = (
        database.connection.execute(
            """SELECT id, diy_game_item_id, output_canonical_id, output_name_vi, output_name_en,
                      category, rarity, sell_value
               FROM catalog_crafting_recipes ORDER BY id"""
        ).fetchall()
        if has_craft_table
        else []
    )
    if not recipe_rows:
        return CraftingPlanReport(
            status="data_unavailable",
            reason="crafting_recipes_not_in_catalog",
            craftable_catalog_furniture=craftable_furniture,
            structured_recipes_available=0,
            owned_materials=owned_materials,
            owned_furniture_count=owned_furniture_count,
        )

    ings_by_cr: dict[int, list[sqlite3.Row]] = {}
    for r in database.connection.execute(
        """SELECT crafting_recipe_id, material_canonical_id, material_name_vi, material_name_en, quantity
           FROM catalog_crafting_ingredients ORDER BY crafting_recipe_id, material_game_item_id"""
    ).fetchall():
        ings_by_cr.setdefault(int(r["crafting_recipe_id"]), []).append(r)

    craftable_now: list[CraftingRecipePlan] = []
    missing_one: list[CraftingRecipePlan] = []
    unlock_suggestions: list[CraftingRecipePlan] = []
    structured_recipes = 0

    for rec in recipe_rows:
        cr_id = int(rec["id"])
        raw_ings = ings_by_cr.get(cr_id, [])
        if not raw_ings:
            continue
        structured_recipes += 1
        out_cid = str(rec["output_canonical_id"]) if rec["output_canonical_id"] else None
        if lang == "vi":
            fallback_name = str(rec["output_name_vi"] or rec["output_name_en"] or f"DIY #{cr_id}")
        else:
            fallback_name = str(rec["output_name_en"] or rec["output_name_vi"] or f"DIY #{cr_id}")
        rec_name = (
            resolve_localized_entity_name(database, out_cid, lang, fallback=fallback_name)
            or fallback_name
        )
        sell_val = int(round(float(rec["sell_value"]))) if rec["sell_value"] is not None else None

        checks: list[IngredientCheck] = []
        missing_checks: list[IngredientCheck] = []
        bounds: list[int] = []

        for ing in raw_ings:
            req_qty = max(1, int(ing["quantity"]))
            mat_cid = str(ing["material_canonical_id"]) if ing["material_canonical_id"] else None
            mat_vi = str(ing["material_name_vi"] or ing["material_name_en"] or "")
            mat_fallback = (
                mat_vi if lang == "vi" else str(ing["material_name_en"] or ing["material_name_vi"] or "")
            )
            mat_label = (
                resolve_localized_entity_name(database, mat_cid, lang, fallback=mat_fallback) or mat_fallback
            )
            if mat_cid:
                avail = qty_by_cid.get(mat_cid, 0)
                res_kind = "exact"
            else:
                exact_cids = set(name_to_cids.get(mat_vi.casefold(), ()))
                if exact_cids:
                    avail = sum(qty_by_cid.get(c, 0) for c in exact_cids)
                    res_kind = "exact"
                else:
                    avail = 0
                    res_kind = "unresolved"
            short = max(0, req_qty - avail)
            chk = IngredientCheck(
                ingredient_name=mat_label,
                required=req_qty,
                available=avail,
                missing=short,
                resolution_kind=res_kind,
            )
            checks.append(chk)
            if short > 0:
                missing_checks.append(chk)
            bounds.append(avail // req_qty)

        already_owned = bool(out_cid and qty_by_cid.get(out_cid, 0) > 0)
        max_craft = min(bounds) if bounds else 0
        if not missing_checks:
            status = "craftable_now"
        elif len(missing_checks) == 1:
            status = "missing_one"
        else:
            status = "missing_more"

        plan = CraftingRecipePlan(
            crafting_recipe_id=cr_id,
            diy_game_item_id=int(rec["diy_game_item_id"]) if rec["diy_game_item_id"] is not None else None,
            output_canonical_id=out_cid,
            name=rec_name,
            category=str(rec["category"]) if rec["category"] else None,
            rarity=str(rec["rarity"]) if rec["rarity"] else None,
            sell_value=sell_val,
            status=status,
            max_craftable=max_craft,
            ingredients=tuple(checks),
            missing_ingredients=tuple(missing_checks),
            already_owned=already_owned,
        )
        if status == "craftable_now":
            craftable_now.append(plan)
            if not already_owned:
                unlock_suggestions.append(plan)
        elif status == "missing_one":
            missing_one.append(plan)
            if not already_owned:
                unlock_suggestions.append(plan)

    craftable_now.sort(key=lambda r: (-(r.sell_value or 0), -r.max_craftable, r.name))
    missing_one.sort(key=lambda r: (r.missing_ingredients[0].missing, -(r.sell_value or 0), r.name))
    unlock_suggestions.sort(key=lambda r: (0 if r.status == "craftable_now" else 1, -(r.sell_value or 0), r.name))

    if structured_recipes == 0:
        return CraftingPlanReport(
            status="data_unavailable",
            reason="crafting_recipes_not_in_catalog",
            craftable_catalog_furniture=craftable_furniture,
            structured_recipes_available=0,
            owned_materials=owned_materials,
            owned_furniture_count=owned_furniture_count,
        )
    return CraftingPlanReport(
        status="available",
        reason=None,
        craftable_catalog_furniture=max(craftable_furniture, structured_recipes),
        structured_recipes_available=structured_recipes,
        owned_materials=owned_materials,
        owned_furniture_count=owned_furniture_count,
        total_recipes=structured_recipes,
        craftable_now=tuple(craftable_now),
        missing_one=tuple(missing_one),
        unlock_suggestions=tuple(unlock_suggestions),
    )


def plan_flower_breeding(
    database: LocalDatabase,
    inventory: Mapping[str, int] | Sequence[Any],
    *,
    locale: str = DEFAULT_LANGUAGE,
) -> FlowerBreedingPlanReport:
    """Cross-reference all 49 verified flower breeding pairs against backpack stock."""
    lang = normalize_language(locale)
    inv_entries = _normalize_inventory_entries(inventory)
    _, _, id_to_cid = _load_catalog_meta(database)

    qty_by_cid: dict[str, int] = {}
    for e in inv_entries:
        qty_by_cid[e["canonical_id"]] = qty_by_cid.get(e["canonical_id"], 0) + e["quantity"]

    rows = database.connection.execute(
        """SELECT id, species_name_vi, parent_a_name_vi, parent_b_name_vi, child_name_vi,
                  parent_a_entity_id, parent_b_entity_id, child_entity_id, child_rarity
           FROM catalog_flower_breeding ORDER BY id"""
    ).fetchall()
    if not rows:
        return FlowerBreedingPlanReport("data_unavailable", 0, (), (), ())

    ready: list[FlowerBreedingPlanItem] = []
    missing_one: list[FlowerBreedingPlanItem] = []
    unowned_suggestions: list[FlowerBreedingPlanItem] = []

    for r in rows:
        pa_cid = id_to_cid.get(int(r["parent_a_entity_id"])) if r["parent_a_entity_id"] is not None else ""
        pb_cid = id_to_cid.get(int(r["parent_b_entity_id"])) if r["parent_b_entity_id"] is not None else ""
        ch_cid = id_to_cid.get(int(r["child_entity_id"])) if r["child_entity_id"] is not None else ""
        if not (pa_cid and pb_cid and ch_cid):
            continue

        pa_name = resolve_localized_entity_name(database, pa_cid, lang, fallback=str(r["parent_a_name_vi"])) or str(r["parent_a_name_vi"])
        pb_name = resolve_localized_entity_name(database, pb_cid, lang, fallback=str(r["parent_b_name_vi"])) or str(r["parent_b_name_vi"])
        ch_name = resolve_localized_entity_name(database, ch_cid, lang, fallback=str(r["child_name_vi"])) or str(r["child_name_vi"])
        pa_qty = qty_by_cid.get(pa_cid, 0)
        pb_qty = qty_by_cid.get(pb_cid, 0)
        ch_qty = qty_by_cid.get(ch_cid, 0)

        same_parent = pa_cid == pb_cid
        missing: list[str] = []
        if same_parent:
            if pa_qty >= 2:
                status = "ready_to_breed"
            elif pa_qty == 1:
                status = "missing_one_parent"
                missing.append(pa_name)
            else:
                status = "missing_both_parents"
                missing.extend((pa_name, pb_name))
        else:
            if pa_qty <= 0:
                missing.append(pa_name)
            if pb_qty <= 0:
                missing.append(pb_name)
            if not missing:
                status = "ready_to_breed"
            elif len(missing) == 1:
                status = "missing_one_parent"
            else:
                status = "missing_both_parents"

        item = FlowerBreedingPlanItem(
            breeding_id=int(r["id"]),
            species_name=str(r["species_name_vi"]),
            parent_a_id=pa_cid,
            parent_a_name=pa_name,
            parent_a_qty=pa_qty,
            parent_b_id=pb_cid,
            parent_b_name=pb_name,
            parent_b_qty=pb_qty,
            child_id=ch_cid,
            child_name=ch_name,
            child_rarity=str(r["child_rarity"]) if r["child_rarity"] else None,
            child_owned_qty=ch_qty,
            status=status,
            missing_parents=tuple(missing),
        )
        if status == "ready_to_breed":
            ready.append(item)
            if ch_qty == 0:
                unowned_suggestions.append(item)
        elif status == "missing_one_parent":
            missing_one.append(item)
            if ch_qty == 0:
                unowned_suggestions.append(item)

    unowned_suggestions.sort(key=lambda x: (0 if x.status == "ready_to_breed" else 1, x.species_name, x.child_name))
    return FlowerBreedingPlanReport(
        status="available",
        total_recipes=len(rows),
        ready_to_breed=tuple(ready),
        missing_one_parent=tuple(missing_one),
        unowned_child_suggestions=tuple(unowned_suggestions),
    )


def build_backpack_plan(
    inventory: Mapping[str, int] | Sequence[Any],
    *,
    database: LocalDatabase | None = None,
    known_recipe_ids: set[str] | frozenset[str] = frozenset(),
    locale: str = DEFAULT_LANGUAGE,
) -> BackpackPlanBundle:
    """Compute Cooking, Crafting, and Flower Breeding reports in one read-only pass."""
    if database is not None:
        return BackpackPlanBundle(
            cooking=plan_cooking(database, inventory, known_recipe_ids=known_recipe_ids, locale=locale),
            crafting=plan_crafting(database, inventory, locale=locale),
            flower_breeding=plan_flower_breeding(database, inventory, locale=locale),
        )
    with LocalDatabase(BUNDLED_CATALOG, read_only=True) as db:
        return BackpackPlanBundle(
            cooking=plan_cooking(db, inventory, known_recipe_ids=known_recipe_ids, locale=locale),
            crafting=plan_crafting(db, inventory, locale=locale),
            flower_breeding=plan_flower_breeding(db, inventory, locale=locale),
        )


__all__ = [
    "BackpackPlanBundle",
    "CookingPlanReport",
    "CookingRecipePlan",
    "CraftingPlanReport",
    "CraftingRecipePlan",
    "FlowerBreedingPlanItem",
    "FlowerBreedingPlanReport",
    "IngredientCheck",
    "build_backpack_plan",
    "plan_cooking",
    "plan_crafting",
    "plan_flower_breeding",
]
