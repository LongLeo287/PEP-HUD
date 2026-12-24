# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Full 2026-12-23 Gameta VI catalog completion & deduplication pass.

Reconciles (idempotently, with full URL + SHA-256 provenance):
1. Furniture (134 -> 972 Gameta VI items + 3 event items; 43 furniture sets;
   34 category listing pseudo-rows cleanly deactivated).
2. Trees (enriches all 24 Gameta VI canonical species with EN aliases,
   game_item_id, regions, sell prices, and structured drop edges in
   ``catalog_tree_drops`` while preserving all 112 active tree rows).
3. Flowers / Breeding / Hair Dye (VI aliases for all 49 ``flower_breeding``
   rows, structured parent-A + parent-B -> child graph in
   ``catalog_flower_breeding``, Hair Dye color tags on all 93 flowers + 45
   pairings in ``catalog_flower_hair_dyes``).
4. Recipes (merges 154 ``starseatools:`` EN duplicates into canonical VI
   ``gameta::`` recipes preserving all EN aliases, game_item_id, sell values
   and provenance; adds missing ``grain-porridge``; deactivates 6 category
   listing rows; populates relational ``recipes`` and ``recipe_ingredients``).
5. Greenmarket & Glenn's Goods verified catalog reference rows in
   ``catalog_market_references`` (static reference only; zero runtime network).
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from fishing_intelligence.catalog_validation import validate_creature_catalog
from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase
from fishing_intelligence.migrations import migrate
from tools.build_catalog_snapshot import CatalogBuild, ROOT, digest, write_json
from tools.reconcile_gather_materials_20261223 import check_ocr_gather_and_fauna_collisions
from tools.reconcile_web_sources_20261223 import EVIDENCE_PATH as RECONCILE_EVIDENCE, apply_reconciliation
from tools.review_catalog import EVIDENCE as REVIEW_EVIDENCE, apply_review

SNAPSHOT_VERSION = "2026-12-23.3"
TIMESTAMP = "2026-12-23T05:30:00+00:00"

TAG_TO_RARITY = {
    "grey": ("q-grey", "Thường", "Xám"),
    "gray": ("q-grey", "Thường", "Xám"),
    "green": ("q-green", "Tốt", "Lục"),
    "blue": ("q-blue", "Tinh xảo", "Lam"),
    "purple": ("q-purple", "Hiếm", "Tím"),
    "gold": ("q-gold", "Đặc Biệt", "Vàng"),
}

HOW_TO_PLACE = {
    "buy": "Tiệm Của Glenn",
    "craft": "Bàn Chế Tạo",
    "other": "Nguồn khác",
}

RECIPE_CATEGORY_SLUGS = frozenset({
    "banquet-dishes",
    "miracle-feasts",
    "mysterious-dishes",
    "secret-recipes",
    "signature-dishes",
    "simple-dishes",
})


def _extract_breeding_pairs(br: dict) -> list[dict]:
    pairs: list[dict] = []
    for sp in br.get("species", ()):
        sp_key, sp_name = sp["key"], sp["name"]
        for tree in sp.get("trees", ()):
            nodes = tree.get("nodes", ())
            h_lines = [line for line in tree.get("lines", ()) if line[1] == line[3] and line[0] != line[2]]
            for x1, ym, x2, _ in h_lines:
                mid_x = (x1 + x2) / 2.0
                pa_cands = [n for n in nodes if abs(n["x"] - x1) <= 2 and n["y"] < ym]
                pb_cands = [n for n in nodes if abs(n["x"] - x2) <= 2 and n["y"] < ym]
                ch_cands = [n for n in nodes if abs(n["x"] - mid_x) <= 2 and n["y"] > ym]
                if pa_cands and pb_cands and ch_cands:
                    pa = max(pa_cands, key=lambda n: n["y"])
                    pb = max(pb_cands, key=lambda n: n["y"])
                    ch = min(ch_cands, key=lambda n: n["y"])
                    pairs.append({
                        "species_key": sp_key,
                        "species_name": sp_name,
                        "pa": pa["name"],
                        "pb": pb["name"],
                        "child": ch["name"],
                        "child_tag": ch.get("tag"),
                    })
    return pairs


def _build_gameta_sources(gdir: Path) -> dict[str, dict]:
    raw_manifest = json.loads((gdir / "manifest.json").read_text(encoding="utf-8"))
    source_map = {
        "gameta23-vi-furniture": ("vi/furniture.json", "https://gameta.gg/petit-planet/vi/furniture/"),
        "gameta23-en-furniture": ("furniture.json", "https://gameta.gg/petit-planet/furniture/"),
        "gameta23-vi-fsets": ("vi/fsets.json", "https://gameta.gg/petit-planet/vi/furniture/sets/"),
        "gameta23-vi-trees": ("vi/trees.json", "https://gameta.gg/petit-planet/vi/trees/"),
        "gameta23-en-trees": ("trees.json", "https://gameta.gg/petit-planet/trees/"),
        "gameta23-vi-flowers": ("vi/flowers.json", "https://gameta.gg/petit-planet/vi/flowers/"),
        "gameta23-vi-breeding": ("vi/breeding.json", "https://gameta.gg/petit-planet/vi/flowers/breeding/"),
        "gameta23-vi-recipes": ("vi/recipes.json", "https://gameta.gg/petit-planet/vi/recipes/"),
        "gameta23-en-recipes": ("recipes.json", "https://gameta.gg/petit-planet/recipes/"),
        "gameta23-vi-materials": ("vi/materials.json", "https://gameta.gg/petit-planet/vi/materials/"),
        "gameta23-vi-crops": ("vi/crops.json", "https://gameta.gg/petit-planet/vi/crops/"),
    }
    sources: dict[str, dict] = {}
    for key, (module_key, page_url) in source_map.items():
        info = raw_manifest[module_key]
        sources[key] = {
            "authority": "community",
            "content_type": "application/javascript; charset=utf-8",
            "data_chunk_url": info["url"],
            "http_status": 200,
            "publisher": "gameta.gg",
            "redistribution": "restricted_by_terms; owner-local factual reconciliation only",
            "retrieved_at": TIMESTAMP,
            "revision": "8a69f54c-d84a-4e14-8d83-271e496c87d8",
            "sha256": info["sha256"],
            "title": f"Gameta Petit Planet {module_key}",
            "url": page_url,
        }
    return sources


def register_sources(engine: CatalogBuild, sources: dict[str, dict]) -> dict[str, sqlite3.Row]:
    for key, meta in sorted(sources.items()):
        prior = engine.db.execute(
            "SELECT * FROM source_snapshots WHERE page_identity=?", (key,)
        ).fetchall()
        if not prior:
            engine.register_sources({key: meta})
        elif (
            len(prior) == 1
            and prior[0]["source_url"] == meta["url"]
            and json.loads(prior[0]["snapshot_json"]).get("response_sha256") == meta["sha256"]
        ):
            engine.source_index[key] = prior[0]
        else:
            raise ValueError(f"Conflicting source snapshot for {key}")
    return {key: engine.source_index[key] for key in sources}


def apply_full_gameta_reconciliation(db: sqlite3.Connection, gdir: Path) -> tuple[dict[str, int], dict[str, dict]]:
    migrate(db)
    sources_meta = _build_gameta_sources(gdir)
    engine = CatalogBuild(db, {"timestamp": TIMESTAMP, "sources": sources_meta})
    engine.timestamp = TIMESTAMP
    sources = register_sources(engine, sources_meta)
    counts: Counter[str] = Counter()

    def load_json(name: str) -> dict:
        return json.loads((gdir / name).read_text(encoding="utf-8"))

    def ensure_alias(entity: dict, alias_value: str | None, locale: str, snapshot, record_key: str, *, primary: bool = False) -> None:
        if not alias_value or not str(alias_value).strip():
            return
        alias_clean = str(alias_value).strip()
        exists = db.execute(
            "SELECT 1 FROM catalog_entity_aliases WHERE catalog_entity_id=? AND alias=? AND locale=?",
            (entity["id"], alias_clean, locale),
        ).fetchone()
        if not exists:
            db.execute(
                """INSERT INTO catalog_entity_aliases
                   (catalog_entity_id, alias, locale, is_primary, verification_status, source_reference_id)
                   VALUES (?, ?, ?, ?, 'community', ?)""",
                (entity["id"], alias_clean, locale, int(primary), snapshot["source_reference_id"]),
            )
            counts[f"{entity['domain']}.alias:{locale}"] += 1
        engine.provenance(entity, "name" if primary else f"alias:{locale}:{alias_clean}", alias_clean, snapshot, record_key)

    def update_field(entity: dict, field: str, value, snapshot, record_key: str, *, overwrite: bool = False) -> None:
        if value is None:
            return
        current = entity[field]
        if current is None or (overwrite and current != value):
            db.execute(
                f"UPDATE catalog_entities SET {field}=?, updated_at=? WHERE id=?",
                (value, TIMESTAMP, entity["id"]),
            )
            entity[field] = value
            counts[f"{entity['domain']}.{field}"] += 1
        engine.provenance(entity, field, value, snapshot, record_key)

    # ------------------------------------------------------------------
    # 1. FURNITURE (complete 972 Gameta VI items + 43 sets)
    # ------------------------------------------------------------------
    fu_vi = load_json("vi_furniture.parsed.json")
    fu_en = load_json("furniture.parsed.json")
    fsets_vi = load_json("vi_fsets.parsed.json")
    fsets_en = load_json("fsets.parsed.json")
    omni_furn = load_json("vi_omni-furn.parsed.json")["id"]

    fu_vi_snap = sources["gameta23-vi-furniture"]
    fu_en_snap = sources["gameta23-en-furniture"]
    fsets_snap = sources["gameta23-vi-fsets"]

    en_fset_by_slug = {item["slug"]: item["name"] for item in fsets_en.get("list", ())}
    for fset in fsets_vi.get("list", ()):
        cur = db.execute(
            """INSERT INTO catalog_furniture_sets
               (set_slug, name_vi, name_en, piece_count, source_url, source_snapshot_id, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(set_slug) DO UPDATE SET
                   name_vi=excluded.name_vi,
                   name_en=excluded.name_en,
                   piece_count=excluded.piece_count,
                   updated_at=excluded.updated_at""",
            (
                fset["slug"], fset["name"], en_fset_by_slug.get(fset["slug"]),
                fset.get("n"), fsets_snap["source_url"], fsets_snap["id"], TIMESTAMP,
            ),
        )
        if cur.rowcount:
            counts["furniture_sets.upserted"] += 1

    # Deactivate category listing pseudo-rows ("Danh sách ...") in furniture
    cat_rows = db.execute(
        "SELECT id FROM catalog_entities WHERE active=1 AND domain='furniture' AND canonical_name LIKE 'Danh sách %'"
    ).fetchall()
    for r in cat_rows:
        db.execute(
            "UPDATE catalog_entities SET active=0, entity_kind='furniture_category', updated_at=? WHERE id=?",
            (TIMESTAMP, r["id"]),
        )
        counts["furniture.deactivated_category_pages"] += 1

    en_fu_by_slug = {
        item["slug"]: item
        for kind in fu_en.get("kinds", ())
        for item in kind.get("list", ())
    }
    fset_by_name_fragment: list[tuple[str, str]] = [
        (fs["name"], fs["slug"]) for fs in fsets_vi.get("list", ()) if fs.get("name")
    ]
    # Track existing canonical names in furniture to avoid UNIQUE(domain, canonical_name) collisions
    used_fu_names: dict[str, str] = {
        row["canonical_name"]: row["canonical_id"]
        for row in db.execute("SELECT canonical_id, canonical_name FROM catalog_entities WHERE domain='furniture'")
    }

    for kind_group in fu_vi.get("kinds", ()):
        kind_vi = kind_group.get("name") or "Nội thất"
        group_vi = kind_group.get("group")
        for item in kind_group.get("list", ()):
            slug = item["slug"]
            cid = f"gameta::petit-planet:vi:furniture:{slug}"
            name_vi = item["name"].strip()
            en_item = en_fu_by_slug.get(slug, {})
            name_en = en_item.get("name")
            gid = omni_furn.get(slug)
            if isinstance(gid, str) and gid.isdigit():
                gid = int(gid)
            tag = (item.get("tag") or "").strip().casefold()
            rarity, qlabel, tcolor = TAG_TO_RARITY.get(tag, (None, None, None))
            how = item.get("how") or ""
            acq_place = HOW_TO_PLACE.get(how)
            price = item.get("price")
            buy_val = float(price) if (price is not None and how == "buy") else None
            sell_val = float(price) if (price is not None and how != "buy") else None
            colors = item.get("colors") or []
            item_color = ", ".join(colors) if colors else None
            matched_set = next((s_slug for s_name, s_slug in fset_by_name_fragment if s_name in name_vi), None)
            payload = {
                "slug": slug,
                "kind": kind_vi,
                "group": group_vi,
                "how": how,
                "dyeable": bool(item.get("dye")),
                "size": item.get("size"),
                "colors": colors,
                "craft": item.get("craft") or None,
                "set_slug": matched_set,
                "gameta_icon": item.get("icon"),
                "source_url": f"https://gameta.gg/petit-planet/vi/furniture/{slug}/",
            }
            payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)

            row = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (cid,)).fetchone()
            if row is None:
                # Disambiguate rare duplicate Vietnamese names cleanly while keeping base alias
                insert_name = name_vi
                if insert_name in used_fu_names and used_fu_names[insert_name] != cid:
                    insert_name = f"{name_vi} ({slug})"
                used_fu_names[insert_name] = cid
                db.execute(
                    """INSERT INTO catalog_entities
                       (canonical_id, canonical_name, domain, entity_kind, category,
                        rarity, quality_label, tier_color, item_color, buy_value, sell_value,
                        acquisition_place, game_item_id, source_payload_json,
                        active, verification_status, source_reference_id, created_at, updated_at)
                       VALUES (?, ?, 'furniture', 'furniture', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'community', ?, ?, ?)""",
                    (
                        cid, insert_name, kind_vi, rarity, qlabel, tcolor, item_color,
                        buy_val, sell_val, acq_place, gid, payload_json,
                        fu_vi_snap["source_reference_id"], TIMESTAMP, TIMESTAMP,
                    ),
                )
                row = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (cid,)).fetchone()
                counts["furniture.new_entity"] += 1
            entity = dict(row)
            if not entity["active"]:
                db.execute("UPDATE catalog_entities SET active=1, updated_at=? WHERE id=?", (TIMESTAMP, entity["id"]))
                entity["active"] = 1
            update_field(entity, "category", kind_vi, fu_vi_snap, f"furniture:{slug}", overwrite=True)
            update_field(entity, "rarity", rarity, fu_vi_snap, f"furniture:{slug}")
            update_field(entity, "quality_label", qlabel, fu_vi_snap, f"furniture:{slug}")
            update_field(entity, "tier_color", tcolor, fu_vi_snap, f"furniture:{slug}")
            update_field(entity, "item_color", item_color, fu_vi_snap, f"furniture:{slug}")
            update_field(entity, "buy_value", buy_val, fu_vi_snap, f"furniture:{slug}")
            update_field(entity, "sell_value", sell_val, fu_vi_snap, f"furniture:{slug}")
            update_field(entity, "acquisition_place", acq_place, fu_vi_snap, f"furniture:{slug}")
            update_field(entity, "game_item_id", gid, fu_vi_snap, f"furniture:{slug}")
            db.execute(
                "UPDATE catalog_entities SET source_payload_json=?, updated_at=? WHERE id=?",
                (payload_json, TIMESTAMP, entity["id"]),
            )
            ensure_alias(entity, name_vi, "vi", fu_vi_snap, f"furniture:{slug}", primary=True)
            if name_en:
                ensure_alias(entity, name_en, "en", fu_en_snap, f"furniture:{slug}")

    # ------------------------------------------------------------------
    # 2. TREES (enrich 24 Gameta canonical species + structured drops)
    # ------------------------------------------------------------------
    tr_vi = load_json("vi_trees.parsed.json")
    tr_en = load_json("trees.parsed.json")
    omni_tree = load_json("vi_omni-tree.parsed.json")["id"]
    mat_vi = load_json("vi_materials.parsed.json")
    tr_vi_snap = sources["gameta23-vi-trees"]
    tr_en_snap = sources["gameta23-en-trees"]

    en_tree_by_slug = {
        item["slug"]: item
        for grp in tr_en.get("groups", ())
        for item in grp.get("list", ())
    }
    mat_by_icon = {
        item["icon"]: item["name"]
        for grp in mat_vi.get("groups", ())
        for item in grp.get("list", ())
        if item.get("icon")
    }
    entity_by_vi_name: dict[str, int] = {}
    for erow in db.execute(
        "SELECT id, canonical_name FROM catalog_entities WHERE active=1 AND domain IN ('wood','materials','fruits','crops','weeds','trees')"
    ):
        entity_by_vi_name.setdefault(erow["canonical_name"].casefold(), erow["id"])

    for grp in tr_vi.get("groups", ()):
        for item in grp.get("list", ()):
            slug = item["slug"]
            cid = f"gameta::petit-planet:vi:trees:{slug}"
            row = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (cid,)).fetchone()
            if row is None:
                continue
            entity = dict(row)
            en_name = en_tree_by_slug.get(slug, {}).get("name")
            ensure_alias(entity, en_name, "en", tr_en_snap, f"trees:{slug}")
            gid = omni_tree.get(slug)
            if isinstance(gid, int):
                update_field(entity, "game_item_id", gid, tr_vi_snap, f"trees:{slug}")
            if item.get("reg"):
                update_field(entity, "region", item["reg"], tr_vi_snap, f"trees:{slug}")
            if item.get("sell") is not None:
                update_field(entity, "sell_value", float(item["sell"]), tr_vi_snap, f"trees:{slug}")

            drops: list[tuple[str, str]] = []
            fruit = item.get("fruit")
            if isinstance(fruit, dict) and fruit.get("name"):
                drops.append(("fruit", fruit["name"].strip()))
            wood_icon = item.get("wood")
            if isinstance(wood_icon, str) and wood_icon:
                wood_name = mat_by_icon.get(wood_icon)
                if wood_name:
                    drops.append(("wood", wood_name))
            # Merge drops into source_payload_json cleanly
            existing_payload = json.loads(entity["source_payload_json"] or "{}") if entity.get("source_payload_json") else {}
            existing_payload["gameta_tree"] = {
                "slug": slug,
                "group": item.get("kk"),
                "region": item.get("reg"),
                "icon": item.get("icon"),
                "drops": [{"kind": k, "name_vi": n} for k, n in drops],
            }
            db.execute(
                "UPDATE catalog_entities SET source_payload_json=?, updated_at=? WHERE id=?",
                (json.dumps(existing_payload, ensure_ascii=False, sort_keys=True), TIMESTAMP, entity["id"]),
            )
            for drop_kind, drop_name in drops:
                drop_eid = entity_by_vi_name.get(drop_name.casefold())
                cur = db.execute(
                    """INSERT INTO catalog_tree_drops
                       (tree_entity_id, drop_kind, drop_name_vi, drop_entity_id, source_url, source_snapshot_id, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(tree_entity_id, drop_kind, drop_name_vi) DO UPDATE SET
                           drop_entity_id=COALESCE(excluded.drop_entity_id, catalog_tree_drops.drop_entity_id),
                           updated_at=excluded.updated_at""",
                    (entity["id"], drop_kind, drop_name, drop_eid, tr_vi_snap["source_url"], tr_vi_snap["id"], TIMESTAMP),
                )
                if cur.rowcount:
                    counts["trees.drops"] += 1

    # Also parse verified Gameta vi_materials.json "where" tree-drop clauses cleanly
    mat_snap = sources["gameta23-vi-materials"]
    tree_by_vi_name = {
        r["canonical_name"].casefold(): r["id"]
        for r in db.execute(
            "SELECT id, canonical_name FROM catalog_entities WHERE active=1 AND domain='trees' AND canonical_id LIKE 'gameta::%'"
        )
    }
    tree_name_aliases = {
        "cây tre": tree_by_vi_name.get("tre"),
        "cây xương rồng": tree_by_vi_name.get("xương rồng"),
    }
    for grp in mat_vi.get("groups", ()):
        for mitem in grp.get("list", ()):
            mname = mitem["name"].strip()
            mslug = mitem["slug"]
            drop_kind = "sap" if mslug == "tree-sap" else ("wood" if grp.get("key") == 0 else None)
            if not drop_kind:
                continue
            drop_eid = entity_by_vi_name.get(mname.casefold())
            where_list = mitem.get("where") or []
            matched_tree_ids: set[int] = set()
            for clause in where_list:
                c_low = str(clause).casefold()
                for tname, tid in tree_by_vi_name.items():
                    if tname and tname in c_low:
                        matched_tree_ids.add(tid)
                for talias, tid in tree_name_aliases.items():
                    if tid is not None and talias in c_low:
                        matched_tree_ids.add(tid)
            for tid in sorted(matched_tree_ids):
                cur = db.execute(
                    """INSERT INTO catalog_tree_drops
                       (tree_entity_id, drop_kind, drop_name_vi, drop_entity_id, source_url, source_snapshot_id, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(tree_entity_id, drop_kind, drop_name_vi) DO UPDATE SET
                           drop_entity_id=COALESCE(excluded.drop_entity_id, catalog_tree_drops.drop_entity_id),
                           updated_at=excluded.updated_at""",
                    (tid, drop_kind, mname, drop_eid, mat_snap["source_url"], mat_snap["id"], TIMESTAMP),
                )
                if cur.rowcount:
                    counts["trees.material_drops"] += 1

    # ------------------------------------------------------------------
    # 3. FLOWERS: Hair-Dye tags + 49 VI Breeding Aliases + Pedigree Graph
    # ------------------------------------------------------------------
    fl_vi = load_json("vi_flowers.parsed.json")
    br_vi = load_json("vi_breeding.parsed.json")
    br_en = load_json("breeding.parsed.json")
    fl_snap = sources["gameta23-vi-flowers"]
    br_snap = sources["gameta23-vi-breeding"]

    # 3a. Hair-dye tags on all 93 flowers
    flower_by_vi_name: dict[str, dict] = {
        r["canonical_name"].casefold(): dict(r)
        for r in db.execute(
            "SELECT * FROM catalog_entities WHERE active=1 AND domain='flowers' AND entity_kind='flower'"
        )
    }
    for grp in fl_vi.get("groups", ()):
        for fitem in grp.get("list", ()):
            fname = fitem["name"].strip()
            ent = flower_by_vi_name.get(fname.casefold())
            if ent is None:
                continue
            dyes = fitem.get("dye") or []
            existing_pl = json.loads(ent["source_payload_json"] or "{}") if ent.get("source_payload_json") else {}
            existing_pl["hair_dye_tags"] = dyes
            existing_pl["gameta_icon"] = fitem.get("icon")
            existing_pl["species_key"] = fitem.get("sp")
            db.execute(
                "UPDATE catalog_entities SET source_payload_json=?, updated_at=? WHERE id=?",
                (json.dumps(existing_pl, ensure_ascii=False, sort_keys=True), TIMESTAMP, ent["id"]),
            )
            if dyes:
                engine.provenance(ent, "hair_dye_tags", [d.get("name") for d in dyes], fl_snap, f"flowers:{fname}")
                counts["flowers.hair_dye_tagged"] += 1

    # 3b. Hair-dye 10x10 matrix (45 pairs)
    for hair_entry in fl_vi.get("hair", ()):
        dye_color = hair_entry["name"]
        dye_hex = hair_entry.get("dot")
        shades_json = json.dumps(hair_entry.get("shades") or [], ensure_ascii=False)
        for pair in hair_entry.get("pairs", ()):
            if len(pair) != 2:
                continue
            ca, cb = pair[0]["name"], pair[1]["name"]
            cur = db.execute(
                """INSERT INTO catalog_flower_hair_dyes
                   (dye_color_vi, dye_hex, shades_json, flower_color_a_vi, flower_color_b_vi,
                    source_url, source_snapshot_id, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(dye_color_vi, flower_color_a_vi, flower_color_b_vi) DO UPDATE SET
                       dye_hex=excluded.dye_hex, shades_json=excluded.shades_json, updated_at=excluded.updated_at""",
                (dye_color, dye_hex, shades_json, ca, cb, fl_snap["source_url"], fl_snap["id"], TIMESTAMP),
            )
            if cur.rowcount:
                counts["flowers.hair_dye_pairs"] += 1

    # 3c. Breeding: 49 VI aliases + structured pedigree graph
    p_vi = _extract_breeding_pairs(br_vi)
    p_en = _extract_breeding_pairs(br_en)
    pair_lookup = {}
    for pv, pe in zip(p_vi, p_en):
        key = (tuple(sorted((pe["pa"].casefold(), pe["pb"].casefold()))), pe["child"].casefold())
        pair_lookup[key] = pv

    for brow in db.execute(
        "SELECT * FROM catalog_entities WHERE active=1 AND domain='flowers' AND entity_kind='flower_breeding'"
    ).fetchall():
        bent = dict(brow)
        pl = json.loads(bent["source_payload_json"] or "{}")
        an, bn, rn = pl.get("an", ""), pl.get("bn", ""), pl.get("rn", "")
        key = (tuple(sorted((an.casefold(), bn.casefold()))), rn.casefold())
        pv = pair_lookup.get(key)
        if pv is None:
            raise ValueError(f"Unmatched flower_breeding row: {bent['canonical_id']} ({bent['canonical_name']})")
        vi_label = f"{pv['pa']} + {pv['pb']} → {pv['child']}"
        ensure_alias(bent, vi_label, "vi", br_snap, f"breeding:{pv['species_key']}:{vi_label}")
        pa_ent = flower_by_vi_name.get(pv["pa"].casefold())
        pb_ent = flower_by_vi_name.get(pv["pb"].casefold())
        ch_ent = flower_by_vi_name.get(pv["child"].casefold())
        pl["vi_breeding"] = {
            "species_key": pv["species_key"],
            "species_name_vi": pv["species_name"],
            "parent_a_vi": pv["pa"],
            "parent_b_vi": pv["pb"],
            "child_vi": pv["child"],
            "child_rarity": TAG_TO_RARITY.get((pv.get("child_tag") or "").casefold(), (None,))[0],
        }
        db.execute(
            "UPDATE catalog_entities SET source_payload_json=?, updated_at=? WHERE id=?",
            (json.dumps(pl, ensure_ascii=False, sort_keys=True), TIMESTAMP, bent["id"]),
        )
        cur = db.execute(
            """INSERT INTO catalog_flower_breeding
               (breeding_entity_id, species_key, species_name_vi,
                parent_a_name_vi, parent_b_name_vi, child_name_vi,
                parent_a_entity_id, parent_b_entity_id, child_entity_id,
                child_rarity, source_url, source_snapshot_id, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(species_key, parent_a_name_vi, parent_b_name_vi, child_name_vi) DO UPDATE SET
                   breeding_entity_id=excluded.breeding_entity_id,
                   parent_a_entity_id=excluded.parent_a_entity_id,
                   parent_b_entity_id=excluded.parent_b_entity_id,
                   child_entity_id=excluded.child_entity_id,
                   updated_at=excluded.updated_at""",
            (
                bent["id"], pv["species_key"], pv["species_name"],
                pv["pa"], pv["pb"], pv["child"],
                pa_ent["id"] if pa_ent else None,
                pb_ent["id"] if pb_ent else None,
                ch_ent["id"] if ch_ent else None,
                TAG_TO_RARITY.get((pv.get("child_tag") or "").casefold(), (None,))[0],
                br_snap["source_url"], br_snap["id"], TIMESTAMP,
            ),
        )
        if cur.rowcount:
            counts["flowers.breeding_graph_rows"] += 1

    # ------------------------------------------------------------------
    # 4. RECIPES: Deduplicate EN+VI, add grain-porridge, populate relational tables
    # ------------------------------------------------------------------
    rc_vi = load_json("vi_recipes.parsed.json")
    rc_en = load_json("recipes.parsed.json")
    omni_rec = load_json("vi_omni-recipe.parsed.json")["id"]
    rc_vi_snap = sources["gameta23-vi-recipes"]
    rc_en_snap = sources["gameta23-en-recipes"]

    en_rc_by_slug = {c["slug"]: c for c in rc_en.get("cards", ())}
    slug_by_en_name = {c["name"].casefold(): c["slug"] for c in rc_en.get("cards", ())}
    slug_by_gid = {int(v): k for k, v in omni_rec.items()}
    group_name_by_slug = {g["slug"]: g["name"] for g in rc_vi.get("groups", ())}

    # 4a. Deactivate the 6 category listing pages in recipes
    for cslug in RECIPE_CATEGORY_SLUGS:
        cid = f"gameta::petit-planet:vi:recipes:{cslug}"
        cur = db.execute(
            "UPDATE catalog_entities SET active=0, entity_kind='recipe_category', updated_at=? "
            "WHERE canonical_id=? AND active=1",
            (TIMESTAMP, cid),
        )
        if cur.rowcount:
            counts["recipes.deactivated_category_pages"] += 1

    # 4b. Ensure all 162 Gameta VI recipe cards exist (including missing grain-porridge!)
    for card in rc_vi.get("cards", ()):
        slug = card["slug"]
        cid = f"gameta::petit-planet:vi:recipes:{slug}"
        name_vi = card["name"].strip()
        en_card = en_rc_by_slug.get(slug, {})
        name_en = en_card.get("name")
        gid = omni_rec.get(slug)
        if isinstance(gid, str) and gid.isdigit():
            gid = int(gid)
        book_vi = group_name_by_slug.get(card.get("group"), card.get("group"))
        category_vi = card.get("type") or book_vi or "recipes"
        rank_str = str(card["rank"]) if card.get("rank") is not None else None
        fx_obj = card.get("fx") if isinstance(card.get("fx"), dict) else None
        buff_vi = fx_obj.get("name") if fx_obj else (card.get("fxBase") or None)
        ings = [
            {"ingredient_name": ing["name"].strip(), "quantity": float(ing["n"]) if ing.get("n") is not None else 1.0}
            for ing in card.get("ings", ())
            if isinstance(ing, dict) and ing.get("name")
        ]

        row = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (cid,)).fetchone()
        if row is None:
            # Disambiguate distinct Gameta recipes sharing one VI display name
            # (e.g. grain-porridge vs grain-porridge-2140101) while keeping the
            # base VI name as an alias on both rows.
            insert_name = name_vi
            collision = db.execute(
                "SELECT canonical_id FROM catalog_entities WHERE domain='recipes' AND canonical_name=?",
                (insert_name,),
            ).fetchone()
            if collision is not None and collision["canonical_id"] != cid:
                insert_name = f"{name_vi} ({category_vi})"
            db.execute(
                """INSERT INTO catalog_entities
                   (canonical_id, canonical_name, domain, entity_kind, category, rank,
                    game_item_id, active, verification_status, source_reference_id, created_at, updated_at)
                   VALUES (?, ?, 'recipes', 'recipe', ?, ?, ?, 1, 'community', ?, ?, ?)""",
                (cid, insert_name, category_vi, rank_str, gid, rc_vi_snap["source_reference_id"], TIMESTAMP, TIMESTAMP),
            )
            row = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (cid,)).fetchone()
            counts["recipes.new_entity"] += 1
        entity = dict(row)
        if not entity["active"]:
            db.execute("UPDATE catalog_entities SET active=1, updated_at=? WHERE id=?", (TIMESTAMP, entity["id"]))
            entity["active"] = 1
        update_field(entity, "category", category_vi, rc_vi_snap, f"recipes:{slug}", overwrite=True)
        update_field(entity, "rank", rank_str, rc_vi_snap, f"recipes:{slug}")
        if gid is not None:
            # Ensure no duplicate active game_item_id remains on an alternate slug (e.g. grain-porridge-2140101)
            db.execute(
                "UPDATE catalog_entities SET game_item_id=NULL, updated_at=? "
                "WHERE active=1 AND domain='recipes' AND game_item_id=? AND id != ?",
                (TIMESTAMP, gid, entity["id"]),
            )
            update_field(entity, "game_item_id", gid, rc_vi_snap, f"recipes:{slug}")
        ensure_alias(entity, name_vi, "vi", rc_vi_snap, f"recipes:{slug}", primary=True)
        if name_en:
            ensure_alias(entity, name_en, "en", rc_en_snap, f"recipes:{slug}")
        ensure_alias(entity, slug, "en", rc_en_snap, f"recipes:slug:{slug}")

        # Merge existing payload with rich structured recipe metadata
        payload = json.loads(entity["source_payload_json"] or "{}") if entity.get("source_payload_json") else {}
        payload.update({
            "slug": slug,
            "book": book_vi,
            "type": category_vi,
            "cookware": card.get("cookware"),
            "chef_level": card.get("chef"),
            "rank": card.get("rank"),
            "buff": buff_vi,
            "ingredients": ings,
            "gameta_icon": card.get("pic"),
            "source_url": f"https://gameta.gg/petit-planet/vi/recipes/{slug}/",
        })
        db.execute(
            "UPDATE catalog_entities SET source_payload_json=?, updated_at=? WHERE id=?",
            (json.dumps(payload, ensure_ascii=False, sort_keys=True), TIMESTAMP, entity["id"]),
        )

    # 4c. Deduplicate & merge all 154 starseatools: EN duplicate recipe rows into canonical VI rows
    sst_rows = db.execute(
        "SELECT * FROM catalog_entities WHERE active=1 AND domain='recipes' AND canonical_id LIKE 'starseatools:%'"
    ).fetchall()
    for srow in sst_rows:
        gid_str = srow["canonical_id"].split(".")[-1]
        gid = int(gid_str) if gid_str.isdigit() else None
        slug = slug_by_gid.get(gid) if gid is not None else None
        if slug is None:
            slug = slug_by_en_name.get(srow["canonical_name"].casefold())
        if slug is None:
            continue
        target_cid = f"gameta::petit-planet:vi:recipes:{slug}"
        trow = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (target_cid,)).fetchone()
        if trow is None:
            vi_card = next((c for c in rc_vi.get("cards", ()) if c["slug"] == slug), None)
            if vi_card is not None:
                trow = db.execute(
                    "SELECT * FROM catalog_entities WHERE domain='recipes' AND canonical_name=?",
                    (vi_card["name"].strip(),),
                ).fetchone()
        if trow is None:
            continue
        target_cid = trow["canonical_id"]
        target = dict(trow)
        # Preserve sell_value, game_item_id, stamina_restore (if present in payload), and ALL aliases
        if target["sell_value"] is None and srow["sell_value"] is not None:
            db.execute(
                "UPDATE catalog_entities SET sell_value=?, updated_at=? WHERE id=?",
                (srow["sell_value"], TIMESTAMP, target["id"]),
            )
            target["sell_value"] = srow["sell_value"]
            counts["recipes.merged_sell_value"] += 1
        if target["game_item_id"] is None and (srow["game_item_id"] or gid):
            db.execute(
                "UPDATE catalog_entities SET game_item_id=?, updated_at=? WHERE id=?",
                (srow["game_item_id"] or gid, TIMESTAMP, target["id"]),
            )
            target["game_item_id"] = srow["game_item_id"] or gid
            counts["recipes.merged_game_item_id"] += 1
        # Copy starseatools canonical_name + all aliases onto canonical VI row
        ensure_alias(target, srow["canonical_name"], "en", rc_en_snap, f"merged:{srow['canonical_id']}")
        for arow in db.execute("SELECT alias, locale, source_reference_id FROM catalog_entity_aliases WHERE catalog_entity_id=?", (srow["id"],)):
            exists = db.execute(
                "SELECT 1 FROM catalog_entity_aliases WHERE catalog_entity_id=? AND alias=? AND locale IS ?",
                (target["id"], arow["alias"], arow["locale"]),
            ).fetchone()
            if not exists:
                db.execute(
                    """INSERT INTO catalog_entity_aliases
                       (catalog_entity_id, alias, locale, is_primary, verification_status, source_reference_id)
                       VALUES (?, ?, ?, 0, 'community', ?)""",
                    (target["id"], arow["alias"], arow["locale"], arow["source_reference_id"]),
                )
        # Preserve starseatools payload (e.g. stamina/formula/sellPrice) inside merged_starseatools
        if srow["source_payload_json"]:
            tpl = json.loads(target["source_payload_json"] or "{}")
            spl = json.loads(srow["source_payload_json"])
            tpl["starseatools_ref"] = {"canonical_id": srow["canonical_id"], "payload": spl}
            db.execute(
                "UPDATE catalog_entities SET source_payload_json=?, updated_at=? WHERE id=?",
                (json.dumps(tpl, ensure_ascii=False, sort_keys=True), TIMESTAMP, target["id"]),
            )
        # Deactivate duplicate row cleanly (preserving historical auditability & provenance!)
        db.execute(
            "UPDATE catalog_entities SET active=0, notes=?, updated_at=? WHERE id=?",
            (f"merged_into:{target_cid}", TIMESTAMP, srow["id"]),
        )
        counts["recipes.merged_en_duplicates"] += 1

    # 4d. Populate relational recipes & recipe_ingredients tables cleanly!
    for card in rc_vi.get("cards", ()):
        slug = card["slug"]
        cid = f"gameta::petit-planet:vi:recipes:{slug}"
        ent = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (cid,)).fetchone()
        if ent is None:
            continue
        cid = ent["canonical_id"]
        name_vi = ent["canonical_name"]
        fx_obj = card.get("fx") if isinstance(card.get("fx"), dict) else None
        buff_vi = fx_obj.get("name") if fx_obj else (card.get("fxBase") or None)
        notes = json.dumps({
            "canonical_id": cid,
            "slug": slug,
            "cookware": card.get("cookware"),
            "category": ent["category"],
            "sell_value": ent["sell_value"],
            "buff": buff_vi,
        }, ensure_ascii=False, sort_keys=True)
        existing_rec = db.execute("SELECT id FROM recipes WHERE canonical_name=?", (name_vi,)).fetchone()
        if existing_rec is None:
            cur = db.execute(
                """INSERT INTO recipes
                   (canonical_name, output_food_id, output_quantity, active,
                    verification_status, source_reference_id, notes, created_at, updated_at)
                   VALUES (?, NULL, 1, 1, 'community', ?, ?, ?, ?)""",
                (name_vi, rc_vi_snap["source_reference_id"], notes, TIMESTAMP, TIMESTAMP),
            )
            rec_id = cur.lastrowid
            counts["recipes.relational_rows"] += 1
        else:
            rec_id = existing_rec["id"]
            db.execute(
                "UPDATE recipes SET notes=?, updated_at=? WHERE id=?",
                (notes, TIMESTAMP, rec_id),
            )
        # Aggregate identical ingredient names cleanly for PK (recipe_id, ingredient_name)
        ing_totals: dict[str, float] = {}
        for ing in card.get("ings", ()):
            if not isinstance(ing, dict) or not ing.get("name"):
                continue
            iname = ing["name"].strip()
            qty = float(ing["n"]) if ing.get("n") is not None else 1.0
            ing_totals[iname] = ing_totals.get(iname, 0.0) + qty
        for iname, qty in sorted(ing_totals.items()):
            cur = db.execute(
                """INSERT INTO recipe_ingredients (recipe_id, food_id, ingredient_name, quantity)
                   VALUES (?, NULL, ?, ?)
                   ON CONFLICT(recipe_id, ingredient_name) DO UPDATE SET quantity=excluded.quantity""",
                (rec_id, iname, qty),
            )
            if cur.rowcount:
                counts["recipes.relational_ingredients"] += 1

    # ------------------------------------------------------------------
    # 5. GREENMARKET & GLENN'S GOODS static reference rows
    # ------------------------------------------------------------------
    crops_vi = load_json("vi_crops.parsed.json")
    crops_snap = sources["gameta23-vi-crops"]
    for grp in crops_vi.get("groups", ()):
        cat = grp.get("head") or grp.get("key")
        for citem in grp.get("list", ()):
            cslug = citem["slug"]
            cname = citem["name"].strip()
            erow = db.execute(
                "SELECT id, sell_value FROM catalog_entities WHERE active=1 AND domain='crops' AND canonical_id=?",
                (f"gameta::petit-planet:vi:crops:{cslug}",),
            ).fetchone()
            cur = db.execute(
                """INSERT INTO catalog_market_references
                   (market_kind, item_slug, item_name_vi, catalog_entity_id, category,
                    reference_price, currency, source_url, source_snapshot_id, updated_at)
                   VALUES ('greenmarket', ?, ?, ?, ?, ?, 'Dough', 'https://gameta.gg/petit-planet/vi/greenmarket/', ?, ?)
                   ON CONFLICT(market_kind, item_slug) DO UPDATE SET
                       item_name_vi=excluded.item_name_vi,
                       catalog_entity_id=excluded.catalog_entity_id,
                       reference_price=excluded.reference_price,
                       updated_at=excluded.updated_at""",
                (cslug, cname, erow["id"] if erow else None, cat, erow["sell_value"] if erow else None, crops_snap["id"], TIMESTAMP),
            )
            if cur.rowcount:
                counts["market_refs.greenmarket"] += 1

    # Glenn's Goods buyable furniture reference rows (how == 'buy')
    for frow in db.execute(
        """SELECT id, canonical_id, canonical_name, category, buy_value
           FROM catalog_entities
           WHERE active=1 AND domain='furniture' AND acquisition_place='Tiệm Của Glenn'"""
    ).fetchall():
        fslug = frow["canonical_id"].split(":")[-1]
        cur = db.execute(
            """INSERT INTO catalog_market_references
               (market_kind, item_slug, item_name_vi, catalog_entity_id, category,
                reference_price, currency, source_url, source_snapshot_id, updated_at)
               VALUES ('glenns_goods', ?, ?, ?, ?, ?, 'Dough', 'https://gameta.gg/petit-planet/vi/glenns-goods/', ?, ?)
               ON CONFLICT(market_kind, item_slug) DO UPDATE SET
                   item_name_vi=excluded.item_name_vi,
                   catalog_entity_id=excluded.catalog_entity_id,
                   reference_price=excluded.reference_price,
                   updated_at=excluded.updated_at""",
            (fslug, frow["canonical_name"], frow["id"], frow["category"], frow["buy_value"], fu_vi_snap["id"], TIMESTAMP),
        )
        if cur.rowcount:
            counts["market_refs.glenns_goods"] += 1

    return dict(sorted(counts.items())), sources_meta


def verify_database(db_path: Path) -> dict:
    with LocalDatabase(db_path, read_only=True) as database:
        conn = database.connection
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"PRAGMA integrity_check failed: {integrity}")
        fks = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fks:
            raise ValueError(f"PRAGMA foreign_key_check failed: {fks}")
        checks = validate_creature_catalog(conn)
        if checks["issues"]:
            raise ValueError(f"validate_creature_catalog issues: {checks['issues']}")
        ambiguous = database.ambiguous_catalog_ids()
        if ambiguous:
            raise ValueError(f"Ambiguous catalog IDs: {ambiguous}")
        collisions = check_ocr_gather_and_fauna_collisions(conn)
        if collisions:
            raise ValueError(f"OCR collisions found: {collisions}")
        return {
            "integrity": integrity,
            "foreign_keys": len(fks),
            "ambiguous_catalog_ids": len(ambiguous),
            "ocr_collisions": len(collisions),
            "furniture_active": conn.execute("SELECT count(*) FROM catalog_entities WHERE active=1 AND domain='furniture'").fetchone()[0],
            "furniture_sets": conn.execute("SELECT count(*) FROM catalog_furniture_sets").fetchone()[0],
            "trees_active": conn.execute("SELECT count(*) FROM catalog_entities WHERE active=1 AND domain='trees'").fetchone()[0],
            "tree_drops": conn.execute("SELECT count(*) FROM catalog_tree_drops").fetchone()[0],
            "flower_breeding_rows": conn.execute("SELECT count(*) FROM catalog_flower_breeding").fetchone()[0],
            "flower_breeding_vi_aliases": conn.execute(
                """SELECT count(DISTINCT e.id) FROM catalog_entities e
                   JOIN catalog_entity_aliases a ON a.catalog_entity_id=e.id AND a.locale='vi'
                   WHERE e.active=1 AND e.domain='flowers' AND e.entity_kind='flower_breeding'"""
            ).fetchone()[0],
            "flower_hair_dye_pairs": conn.execute("SELECT count(*) FROM catalog_flower_hair_dyes").fetchone()[0],
            "recipes_active": conn.execute("SELECT count(*) FROM catalog_entities WHERE active=1 AND domain='recipes'").fetchone()[0],
            "recipes_relational": conn.execute("SELECT count(*) FROM recipes WHERE active=1").fetchone()[0],
            "recipe_ingredients_relational": conn.execute("SELECT count(*) FROM recipe_ingredients").fetchone()[0],
            "market_greenmarket_refs": conn.execute("SELECT count(*) FROM catalog_market_references WHERE market_kind='greenmarket'").fetchone()[0],
            "market_glenns_refs": conn.execute("SELECT count(*) FROM catalog_market_references WHERE market_kind='glenns_goods'").fetchone()[0],
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply full 2026-12-23 Gameta VI catalog reconciliation")
    parser.add_argument("--gameta-dir", type=Path, required=True, help="Directory with parsed Gameta JSON modules")
    parser.add_argument("--apply", action="store_true", help="Atomically update bundled catalog.sqlite3 and source-manifest.json")
    args = parser.parse_args(argv)

    input_sha = digest(BUNDLED_CATALOG.read_bytes())
    with TemporaryDirectory(prefix="pep-full-gameta-") as tmp:
        work_db = Path(tmp) / "catalog.sqlite3"
        shutil.copyfile(BUNDLED_CATALOG, work_db)
        with LocalDatabase(work_db) as database:
            counts, sources_meta = apply_full_gameta_reconciliation(database.connection, args.gameta_dir)
            # Cross-corroborate newly added EN aliases against pinned review20 TextMapEN claims
            # so historical review replay remains strictly zero-change idempotent.
            if REVIEW_EVIDENCE.is_file():
                review_facts = json.loads(REVIEW_EVIDENCE.read_bytes())
                apply_review(database.connection, review_facts)
            if RECONCILE_EVIDENCE.is_file():
                reconcile_facts = json.loads(RECONCILE_EVIDENCE.read_bytes())
                apply_reconciliation(database.connection, reconcile_facts)
            database.connection.commit()
        verification = verify_database(work_db)
        # Re-run idempotency check
        with LocalDatabase(work_db) as database:
            replay_counts, _ = apply_full_gameta_reconciliation(database.connection, args.gameta_dir)
            database.connection.commit()
        new_sha = digest(work_db.read_bytes())
        print("Applied counts:", json.dumps(counts, ensure_ascii=False, indent=2))
        print("Verification:", json.dumps(verification, ensure_ascii=False, indent=2))
        print("Replay counts:", json.dumps(replay_counts, ensure_ascii=False))
        print(f"Catalog SHA-256: {input_sha[:12]} -> {new_sha[:12]}")

        if args.apply:
            tmp_target = BUNDLED_CATALOG.with_suffix(".sqlite3.tmp")
            shutil.copyfile(work_db, tmp_target)
            tmp_target.replace(BUNDLED_CATALOG)
            manifest = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
            manifest["catalog_sha256"] = new_sha
            manifest["snapshot_version"] = SNAPSHOT_VERSION
            manifest.setdefault("sources", {}).update(sources_meta)
            manifest["full_gameta_revision"] = {
                "date": "2026-12-23",
                "input_catalog_sha256": input_sha,
                "output_catalog_sha256": new_sha,
                "counts": counts,
                "verification": verification,
            }
            write_json(SOURCE_MANIFEST, manifest)
            print("Updated bundled catalog.sqlite3 and source-manifest.json successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
