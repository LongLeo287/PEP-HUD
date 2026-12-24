# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Full backpack catalog, crafting recipes, category normalization & 64x64 icon sync.

Strictly read-only against verified public community web sources:
- Gameta (`gameta.gg/petit-planet`: furniture, recipes, 15-locale `mcnames.json`)
- StarSeaTools (`starseatools.com`: public handbook JSON — 309 DIY crafting recipes,
  42 flower seeds, materials, shop goods, item icons)
- Petit Planet Recipes Wiki (`petitplanetrecipes.wiki`: `vi/data/craftables.json`,
  public item icons)

Applies all database updates on a staged copy of `catalog.sqlite3`, verifies
SQLite integrity, foreign keys, creature catalog invariants, zero OCR collisions,
and PIL + SHA-256 integrity of every icon before atomic replacement.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import time
import unicodedata
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image

from fishing_intelligence.catalog_validation import validate_creature_catalog
from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase
from fishing_intelligence.migrations import migrate
from tools.import_gameta_i18n import (
    DEFAULT_CACHE_DIR,
    GAMETA_BASE,
    GAMETA_LOCALE_SPECS,
    PoliteGametaClient,
    _fetch_chunk,
    discover_gameta_endpoints,
    parse_mcnames_js,
)
from tools.reconcile_gather_materials_20261223 import check_ocr_gather_and_fauna_collisions

ROOT = Path(__file__).resolve().parent.parent
ASSET_ROOT = ROOT / "assets"
MANIFEST_PATH = ASSET_ROOT / "manifest.json"
UA = {"User-Agent": "PEP-HUD/1.0.2 (owner-local catalog verification; read-only)"}
SNAPSHOT_VERSION = "2026-12-25.1"
RETRIEVED_AT = "2026-12-25"
TIMESTAMP = "2026-12-25T02:45:00+00:00"

STARSEA_OMNIDEX_URL = "https://starseatools.com/omnidex"
PPR_CRAFTABLES_URL = "https://petitplanetrecipes.wiki/vi/data/craftables.json"

RARITY_INT_TO_CODE = {
    0: "q-grey",
    1: "q-green",
    2: "q-blue",
    3: "q-purple",
    4: "q-gold",
}

RECIPE_CAT_VI_TO_SLUG: dict[str, str] = {
    "Bí Quyết": "secret_recipe",
    "Canh Súp": "soup",
    "Món Chủ Đạo": "signature_dish",
    "Món Hầm": "stew",
    "Món Xào": "stir_fry",
    "Món Ăn Bí Ẩn": "mysterious_dish",
    "Món Đãi Khách": "banquet_dish",
    "Món Đơn Giản": "simple_dish",
    "Tráng Miệng": "dessert",
    "Xiên Nướng": "grilled_dish",
    "Đại Tiệc Kỳ Tích": "miracle_feast",
    "Đồ Chiên": "fried_food",
    "Đồ Uống": "drink",
}

FURNITURE_CAT_FALLBACK_VI_TO_SLUG: dict[str, str] = {
    "Ghế Ngồi": "seating",
    "Đồ Gia Dụng": "household_goods",
    "Đồ Trang Trí": "decor",
    "Chậu Cây": "planters",
    "Trang Trí Đường Phố": "street_decor",
    "Đồ Treo Trang Trí": "wall_decor",
    "Chiếu Sáng": "lighting",
    "Bàn": "tables",
    "Sàn": "flooring",
    "Tủ": "cabinets",
    "Tường": "walls",
    "Trang Trí Công Viên": "park_decor",
    "Giá Đỡ": "shelves",
    "Khác": "other",
    "Giải Trí": "entertainment",
    "Trang Trí Nông Trại": "farm_decor",
    "Thảm": "rugs",
    "Hạng Mục Xây Dựng": "construction",
    "Giường": "beds",
    "Tiểu Cảnh Nước": "water_features",
    "Cơ Sở Vật Chất": "facilities",
    "Điện Gia Dụng": "appliances",
    "Vách Ngăn": "partitions",
    "Cửa Sổ": "windows",
    "Kiến Trúc": "architecture",
    "Thiết Bị Nhà Bếp": "kitchen_appliances",
    "Phòng Tắm": "bathroom",
    "Đá Cảnh": "ornamental_rocks",
    "Cây Cảnh": "ornamental_trees",
    "Thùng Cất Trữ": "storage_chests",
    "Trang Trí Vùng Nước": "water_decor",
    "Cây Treo": "hanging_plants",
}

# Explicit backpack-relevant seed / consumable / missing-furniture ID sets
CROP_SEED_IDS: frozenset[int] = frozenset({
    30212, 30213, 30259,
    120006, 120025, 120038, 120052, 120066, 120080, 120094,
    120108, 120122, 120136, 120150, 120164, 120178, 120206,
})
TREE_SHRUB_SEED_IDS: frozenset[int] = frozenset({
    30225, 30226, 30227, 30228, 30229, 30230, 30231, 30232, 30252,
    50354, 50355, 50356, 50357, 50358, 50359, 50363, 50367,
    51003, 51008, 51013, 51018,
})
CONSUMABLE_BACKPACK_IDS: frozenset[int] = frozenset({
    20001, 20003, 20004, 20005, 20006, 20014, 20015,
    20080, 20081, 20082, 20090,
    20110, 20111, 20112, 20113, 20114,
    30138, 30139, 30140, 30141, 30200,
    2000050, 2000051, 2000052,
    2200001,
})
MISSING_FURNITURE_IDS: frozenset[int] = frozenset({
    1450, 1677, 1678, 1769, 1978, 1979, 1980,
    2439, 2440, 2441, 2442, 2443, 2444, 2445, 2447, 2448, 2449, 2450,
    8001, 9901,
})


def _slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or ""))
    ascii_str = norm.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_str).strip("_")
    return slug or "other"


def _slugify_dash(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text or ""))
    ascii_str = norm.encode("ascii", "ignore").decode("ascii").lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_str).strip("-")
    return slug or "item"


def _extract_gameta_furniture_cat_map(fvi_js: str, fen_js: str) -> dict[str, str]:
    """Derive exact VI -> canonical ASCII slug mapping from Gameta furniture chunks."""
    mapping = dict(FURNITURE_CAT_FALLBACK_VI_TO_SLUG)
    # Match each kind's first item slug between VI and EN to verify EN kind name
    kind_pat = re.compile(r'\{name:`([^`]+)`,group:`[^`]+`,list:\[\{slug:`([^`]+)`')
    vi_by_first_slug = {m.group(2): m.group(1) for m in kind_pat.finditer(fvi_js)}
    en_by_first_slug = {m.group(2): m.group(1) for m in kind_pat.finditer(fen_js)}
    for first_slug, vi_name in vi_by_first_slug.items():
        en_name = en_by_first_slug.get(first_slug)
        if en_name:
            mapping[vi_name] = _slugify(en_name)
    return mapping


def _discover_starsea_handbook_url(client: PoliteGametaClient) -> str:
    html = client.get(STARSEA_OMNIDEX_URL).text
    m = re.search(r'"full"\s*:\s*"(/b41/starsea-handbook-en\.[^"]+\.json)"', html)
    if not m:
        raise RuntimeError("Could not locate starsea-handbook-en JSON URL on starseatools.com/omnidex")
    return "https://starseatools.com" + m.group(1)


def _ensure_source_ref_and_snapshot(
    db: sqlite3.Connection,
    *,
    page_identity: str,
    url: str,
    title: str,
    publisher: str,
    sha256: str,
    fetched_at: str,
) -> tuple[int, int]:
    row = db.execute(
        "SELECT id, source_reference_id FROM source_snapshots WHERE page_identity=? LIMIT 1",
        (page_identity,),
    ).fetchone()
    if row is not None:
        return int(row["source_reference_id"]), int(row["id"])
    cur_ref = db.execute(
        """INSERT INTO source_references
           (kind, url, title, publisher, captured_at, owner_provided, notes, created_at)
           VALUES ('website_reference', ?, ?, ?, ?, 0, ?, ?)""",
        (url, title, publisher, fetched_at, f"sha256={sha256}", TIMESTAMP),
    )
    ref_id = int(cur_ref.lastrowid)
    snap_json = json.dumps({"url": url, "response_sha256": sha256, "fetched_at": fetched_at}, sort_keys=True)
    snap_sha = hashlib.sha256(snap_json.encode("utf-8")).hexdigest()
    cur_snap = db.execute(
        """INSERT INTO source_snapshots
           (source_reference_id, source_url, page_identity, retrieved_at, snapshot_json,
            sha256, parser_version, verification_status, http_status, content_type, robots_allowed)
           VALUES (?, ?, ?, ?, ?, ?, 'sync_full_backpack_20261225', 'community', 200, 'application/json', 1)""",
        (ref_id, url, page_identity, fetched_at, snap_json, snap_sha),
    )
    return ref_id, int(cur_snap.lastrowid)


def _download_and_normalize_icon(urls: list[tuple[str, str, str]], *, retries: int = 2) -> dict[str, Any] | None:
    """Try candidate (site, page_url, icon_url) sources in order; normalize to <=64x64 compact PNG."""
    for site, page_url, url in urls:
        raw: bytes | None = None
        for attempt in range(retries + 1):
            try:
                req = Request(url, headers=UA)
                with urlopen(req, timeout=18) as resp:
                    if getattr(resp, "status", 200) != 200:
                        raise RuntimeError(f"HTTP {resp.status}")
                    raw = resp.read()
                break
            except (HTTPError, URLError, TimeoutError, OSError, RuntimeError) as exc:
                if isinstance(exc, HTTPError) and exc.code in (403, 404, 410):
                    break
                if attempt < retries:
                    time.sleep(0.3 * (attempt + 1))
        if not raw:
            continue
        try:
            source_sha = hashlib.sha256(raw).hexdigest()
            with Image.open(io.BytesIO(raw)) as src:
                src.load()
                src_format = src.format or "WEBP"
                src_dims = f"{src.width}x{src.height}"
                rgba = src.convert("RGBA")
                rgba.thumbnail((64, 64), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgba.save(buf, format="PNG", optimize=True)
                png_bytes = buf.getvalue()
                width, height = rgba.size
            with Image.open(io.BytesIO(png_bytes)) as chk:
                chk.load()
                assert chk.format == "PNG" and 0 < chk.width <= 64 and 0 < chk.height <= 64
            return {
                "site": site,
                "page_url": page_url,
                "url": url,
                "png_bytes": png_bytes,
                "sha256": hashlib.sha256(png_bytes).hexdigest(),
                "size_bytes": len(png_bytes),
                "width": width,
                "height": height,
                "source_sha256": source_sha,
                "source_format": src_format,
                "source_dimensions": src_dims,
            }
        except Exception:
            continue
    return None


def run_sync(
    *,
    cache_dir: Path,
    apply_changes: bool = True,
    workers: int = 12,
) -> dict[str, Any]:
    client = PoliteGametaClient(cache_dir=cache_dir, delay_seconds=0.10)
    endpoints = discover_gameta_endpoints(client)
    chunks = endpoints["data_chunks"]

    # 1. Fetch Gameta furniture/recipes chunks + all 15-locale mcnames
    fvi_resp = _fetch_chunk(client, chunks, "vi/furniture.json")
    fen_resp = _fetch_chunk(client, chunks, "furniture.json")
    assert fvi_resp is not None and fen_resp is not None
    furn_cat_map = _extract_gameta_furniture_cat_map(fvi_resp.text, fen_resp.text)

    mcnames_by_lang: dict[str, tuple[dict[int, str], str, str, str]] = {}
    for pep_lang, _url_pfx, data_pfx, _i18n_code, _hreflang in GAMETA_LOCALE_SPECS:
        key = f"{data_pfx}mcnames.json" if data_pfx else "mcnames.json"
        resp = _fetch_chunk(client, chunks, key)
        if resp is not None:
            mcnames_by_lang[pep_lang] = (parse_mcnames_js(resp.text), resp.url, resp.fetched_at, resp.sha256)
    mc_vi = mcnames_by_lang["vi"][0]
    mc_en = mcnames_by_lang["en"][0]

    # 2. Fetch StarSeaTools handbook & PPR craftables
    starsea_hb_url = _discover_starsea_handbook_url(client)
    starsea_resp = client.get(starsea_hb_url)
    starsea_hb = json.loads(starsea_resp.text)

    ppr_craft_resp = client.get(PPR_CRAFTABLES_URL)
    ppr_craftables = json.loads(ppr_craft_resp.text)
    ppr_craft_by_id = {int(c["id"]): c for c in ppr_craftables if isinstance(c, dict) and c.get("id")}

    counts: Counter[str] = Counter()

    # Work on a staged copy of catalog.sqlite3
    with TemporaryDirectory() as tmpdir:
        staged_db_path = Path(tmpdir) / "catalog.sqlite3"
        shutil.copy2(BUNDLED_CATALOG, staged_db_path)

        with LocalDatabase(staged_db_path) as ldb:
            db = ldb.connection
            migrate(db)

            starsea_ref_id, starsea_snap_id = _ensure_source_ref_and_snapshot(
                db,
                page_identity="starsea-handbook-en-20261225",
                url=starsea_hb_url,
                title="StarSeaTools Petit Planet Handbook (DIY, Seeds, Materials)",
                publisher="starseatools.com",
                sha256=starsea_resp.sha256,
                fetched_at=starsea_resp.fetched_at,
            )
            ppr_ref_id, ppr_snap_id = _ensure_source_ref_and_snapshot(
                db,
                page_identity="ppr-craftables-vi-20261225",
                url=PPR_CRAFTABLES_URL,
                title="Petit Planet Recipes Wiki VI Craftables",
                publisher="petitplanetrecipes.wiki",
                sha256=ppr_craft_resp.sha256,
                fetched_at=ppr_craft_resp.fetched_at,
            )
            gameta_mc_ref_id, _gameta_mc_snap_id = _ensure_source_ref_and_snapshot(
                db,
                page_identity="gameta-mcnames-vi-20261225",
                url=mcnames_by_lang["vi"][1],
                title="Gameta Petit Planet VI Item Names (mcnames)",
                publisher="gameta.gg",
                sha256=mcnames_by_lang["vi"][3],
                fetched_at=mcnames_by_lang["vi"][2],
            )

            # --------------------------------------------------------------
            # A. Normalize non-canonical Vietnamese categories -> ASCII slugs
            # --------------------------------------------------------------
            for row in db.execute(
                "SELECT id, domain, category, source_payload_json FROM catalog_entities WHERE active=1 AND category IS NOT NULL"
            ).fetchall():
                cat = str(row["category"])
                if not any(ord(ch) > 127 or " " in cat or cat != cat.lower() for ch in cat):
                    continue
                dom = str(row["domain"])
                if dom == "furniture":
                    new_cat = furn_cat_map.get(cat) or _slugify(cat)
                elif dom == "recipes":
                    new_cat = RECIPE_CAT_VI_TO_SLUG.get(cat) or _slugify(cat)
                else:
                    new_cat = _slugify(cat)
                pl: dict[str, Any] = {}
                if row["source_payload_json"]:
                    try:
                        parsed = json.loads(row["source_payload_json"])
                        if isinstance(parsed, dict):
                            pl = parsed
                    except (ValueError, TypeError):
                        pass
                pl.setdefault("category_vi", cat)
                db.execute(
                    "UPDATE catalog_entities SET category=?, source_payload_json=?, updated_at=? WHERE id=?",
                    (new_cat, json.dumps(pl, ensure_ascii=False, sort_keys=True), TIMESTAMP, int(row["id"])),
                )
                counts[f"category_normalized:{dom}"] += 1

            # Helper to insert entity safely without colliding on (domain, canonical_name)
            existing_by_gid: dict[int, sqlite3.Row] = {}
            for r in db.execute(
                "SELECT id, canonical_id, canonical_name, domain, entity_kind, game_item_id "
                "FROM catalog_entities WHERE active=1 AND game_item_id IS NOT NULL"
            ).fetchall():
                existing_by_gid[int(r["game_item_id"])] = r

            used_names_by_dom: dict[str, set[str]] = {}
            for r in db.execute("SELECT domain, canonical_name FROM catalog_entities").fetchall():
                used_names_by_dom.setdefault(str(r["domain"]), set()).add(str(r["canonical_name"]))

            def _upsert_entity(
                *,
                canonical_id: str,
                canonical_name: str,
                domain: str,
                entity_kind: str,
                category: str,
                game_item_id: int | None,
                rarity: str | None = None,
                sell_value: float | None = None,
                payload: dict[str, Any] | None = None,
                ref_id: int = gameta_mc_ref_id,
                en_name: str | None = None,
            ) -> int:
                row = db.execute(
                    "SELECT id, canonical_name FROM catalog_entities WHERE canonical_id=?",
                    (canonical_id,),
                ).fetchone()
                pl_json = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
                if row is not None:
                    eid = int(row["id"])
                    db.execute(
                        "UPDATE catalog_entities SET active=1, category=?, source_payload_json=?, updated_at=? WHERE id=?",
                        (category, pl_json, TIMESTAMP, eid),
                    )
                else:
                    dom_used = used_names_by_dom.setdefault(domain, set())
                    cname = canonical_name.strip()
                    if cname in dom_used:
                        cname = f"{cname} ({game_item_id})" if game_item_id is not None else f"{cname} ({canonical_id.split(':')[-1]})"
                    dom_used.add(cname)
                    cur = db.execute(
                        """INSERT INTO catalog_entities
                           (canonical_id, canonical_name, domain, entity_kind, category,
                            rarity, sell_value, game_item_id, source_payload_json,
                            active, verification_status, source_reference_id, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'community', ?, ?, ?)""",
                        (
                            canonical_id, cname, domain, entity_kind, category,
                            rarity, sell_value, game_item_id, pl_json,
                            ref_id, TIMESTAMP, TIMESTAMP,
                        ),
                    )
                    eid = int(cur.lastrowid)
                    counts[f"new_entity:{domain}"] += 1
                # Ensure VI & EN aliases
                for loc, aval, is_pri in (("vi", canonical_name.strip(), 1), ("en", (en_name or "").strip(), 0)):
                    if not aval:
                        continue
                    db.execute(
                        """INSERT OR IGNORE INTO catalog_entity_aliases
                           (catalog_entity_id, alias, locale, is_primary, verification_status, source_reference_id)
                           VALUES (?, ?, ?, ?, 'community', ?)""",
                        (eid, aval, loc, is_pri, ref_id),
                    )
                if game_item_id is not None:
                    existing_by_gid.setdefault(game_item_id, db.execute(
                        "SELECT id, canonical_id, canonical_name, domain, entity_kind, game_item_id "
                        "FROM catalog_entities WHERE id=?", (eid,)
                    ).fetchone())
                return eid

            # --------------------------------------------------------------
            # B. Add Missing Verified Backpack Entities (Seeds, Consumables, Missing Furniture)
            # --------------------------------------------------------------
            # B1. 17 Crop Seeds + 21 Tree/Shrub/Wildgrass Seeds -> domain='seeds'
            for gid in sorted(CROP_SEED_IDS | TREE_SHRUB_SEED_IDS):
                if gid in existing_by_gid:
                    continue
                vi_name = mc_vi.get(gid)
                en_name = mc_en.get(gid)
                if not vi_name:
                    continue
                kind = "crop_seed" if gid in CROP_SEED_IDS else "tree_seed"
                cid = f"seeds:{_slugify_dash(en_name or vi_name)}-{gid}"
                _upsert_entity(
                    canonical_id=cid,
                    canonical_name=vi_name,
                    domain="seeds",
                    entity_kind=kind,
                    category=kind,
                    game_item_id=gid,
                    en_name=en_name,
                    payload={"game_item_id": gid, "name_en": en_name, "source": "gameta_mcnames+starsea"},
                )

            # B2. Consumables / Shop Ingredients (Meat, Egg, Milk, Fertilizers, Fireworks, Scarecrow, Tools, Star Anchor)
            shop_name_by_gid = {int(row[0]): str(row[1]) for row in starsea_hb.get("shops", {}).get("goods", ())}
            for gid in sorted(CONSUMABLE_BACKPACK_IDS):
                if gid in existing_by_gid:
                    continue
                vi_name = mc_vi.get(gid)
                en_name = mc_en.get(gid) or shop_name_by_gid.get(gid)
                if not vi_name and gid == 30200:
                    vi_name = "Mỏ Neo Sao"
                    en_name = "Star Anchor"
                if not vi_name:
                    continue
                if gid in (2000050, 2000051, 2000052):
                    ek, cat = "cooking_ingredient", "cooking_ingredient"
                elif gid in (20080, 20081, 20082, 20090, 2200001):
                    ek, cat = "farming_supply", "farming_supply"
                elif 20001 <= gid <= 20020:
                    ek, cat = "tool", "tool"
                elif 20110 <= gid <= 20120:
                    ek, cat = "firework", "firework"
                else:
                    ek, cat = "consumable", "consumable"
                cid = f"consumables:{_slugify_dash(en_name or vi_name)}-{gid}"
                _upsert_entity(
                    canonical_id=cid,
                    canonical_name=vi_name,
                    domain="consumables",
                    entity_kind=ek,
                    category=cat,
                    game_item_id=gid,
                    en_name=en_name,
                    payload={"game_item_id": gid, "name_en": en_name, "source": "gameta_mcnames+starsea"},
                )

            # B3. Missing Furniture items (<10000) with real names & icons
            for gid in sorted(MISSING_FURNITURE_IDS):
                if gid in existing_by_gid:
                    continue
                vi_name = mc_vi.get(gid)
                en_name = mc_en.get(gid)
                if not vi_name:
                    continue
                cid = f"furniture:{_slugify_dash(en_name or vi_name)}-{gid}"
                _upsert_entity(
                    canonical_id=cid,
                    canonical_name=vi_name,
                    domain="furniture",
                    entity_kind="furniture",
                    category="other",
                    game_item_id=gid,
                    en_name=en_name,
                    payload={"game_item_id": gid, "name_en": en_name, "source": "gameta_mcnames+ppr"},
                )

            # B4. Dug-up Plants & Seedlings (domain='plants'):
            # Collect all 50000..59999 and 120000..129999 items in mcnames not already in existing_by_gid
            # (deduplicating repeated identical VI names like multiple "Mầm Lúa Mì" stages to 1 canonical row per name
            # while storing sibling gids in payload so we only fetch 1 icon per distinct plant/seedling!).
            plant_candidates_by_name: dict[str, list[int]] = {}
            for gid in sorted(mc_vi):
                if gid in existing_by_gid:
                    continue
                if gid in CROP_SEED_IDS or gid in TREE_SHRUB_SEED_IDS:
                    continue
                if not ((50000 <= gid < 60000) or (120000 <= gid < 130000)):
                    continue
                vi_name = mc_vi[gid].strip()
                if not vi_name:
                    continue
                # Skip flower seeds already covered under flowers
                if "hạt giống" in vi_name.lower():
                    continue
                plant_candidates_by_name.setdefault(vi_name, []).append(gid)

            for vi_name, gids in sorted(plant_candidates_by_name.items()):
                primary_gid = gids[0]
                en_name = mc_en.get(primary_gid)
                is_seedling = "mầm" in vi_name.lower() or "seedling" in (en_name or "").lower()
                ek = "seedling" if is_seedling else "dug_plant"
                cid = f"plants:{_slugify_dash(en_name or vi_name)}-{primary_gid}"
                _upsert_entity(
                    canonical_id=cid,
                    canonical_name=vi_name,
                    domain="plants",
                    entity_kind=ek,
                    category=ek,
                    game_item_id=primary_gid,
                    en_name=en_name,
                    payload={
                        "game_item_id": primary_gid,
                        "sibling_game_item_ids": gids[1:] if len(gids) > 1 else [],
                        "name_en": en_name,
                        "source": "gameta_mcnames+ppr",
                    },
                )

            # B5. Add Inspo Cards (domain='diy_cards') + Populate 309 Verified Crafting Recipes!
            starsea_mats = starsea_hb.get("materials", {})
            for diy in starsea_hb.get("diy", ()):
                diy_id = int(diy["id"])
                out_id = int(diy["outId"])
                out_en = str(diy.get("n") or mc_en.get(out_id) or f"Item {out_id}").strip()
                out_vi = str(mc_vi.get(out_id) or (ppr_craft_by_id.get(out_id) or {}).get("name") or out_en).strip()
                cat_slug = _slugify(str(diy.get("cat") or "other"))
                rarity_code = RARITY_INT_TO_CODE.get(int(diy.get("r", 0)), "q-grey")
                sell_val = float(diy["p"]) if diy.get("p") is not None else None

                out_ent = existing_by_gid.get(out_id)
                out_eid = int(out_ent["id"]) if out_ent is not None else None
                out_cid = str(out_ent["canonical_id"]) if out_ent is not None else None

                # Upsert Inspo Card entity (domain='diy_cards')
                card_vi = mc_vi.get(diy_id) or f"Thẻ Tạo: {out_vi}"
                card_en = mc_en.get(diy_id) or f"Inspo Card: {out_en}"
                card_cid = f"diy_cards:{_slugify_dash(out_en)}-{diy_id}"
                _upsert_entity(
                    canonical_id=card_cid,
                    canonical_name=card_vi,
                    domain="diy_cards",
                    entity_kind="diy_card",
                    category=cat_slug,
                    game_item_id=diy_id,
                    rarity=rarity_code,
                    sell_value=sell_val,
                    en_name=card_en,
                    ref_id=starsea_ref_id,
                    payload={
                        "diy_game_item_id": diy_id,
                        "output_game_item_id": out_id,
                        "output_canonical_id": out_cid,
                        "name_en": card_en,
                    },
                )

                # Upsert relational catalog_crafting_recipes
                db.execute(
                    """INSERT INTO catalog_crafting_recipes
                       (diy_game_item_id, output_game_item_id, output_entity_id, output_canonical_id,
                        output_name_vi, output_name_en, category, rarity, sell_value,
                        source_url, source_snapshot_id, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(diy_game_item_id) DO UPDATE SET
                           output_game_item_id=excluded.output_game_item_id,
                           output_entity_id=excluded.output_entity_id,
                           output_canonical_id=excluded.output_canonical_id,
                           output_name_vi=excluded.output_name_vi,
                           output_name_en=excluded.output_name_en,
                           category=excluded.category,
                           rarity=excluded.rarity,
                           sell_value=excluded.sell_value,
                           updated_at=excluded.updated_at""",
                    (
                        diy_id, out_id, out_eid, out_cid,
                        out_vi, out_en, cat_slug, rarity_code, sell_val,
                        starsea_hb_url, starsea_snap_id, TIMESTAMP,
                    ),
                )
                cr_row = db.execute(
                    "SELECT id FROM catalog_crafting_recipes WHERE diy_game_item_id=?", (diy_id,)
                ).fetchone()
                cr_id = int(cr_row["id"])
                counts["crafting.recipes"] += 1

                ppr_entry = ppr_craft_by_id.get(out_id) or {}
                ppr_mat_names = {
                    int(m["id"]): str(m["name"]).strip()
                    for m in (ppr_entry.get("craft") or ())
                    if isinstance(m, dict) and m.get("id") and m.get("name")
                }

                structured_ings: list[dict[str, Any]] = []
                for pair in diy.get("mats") or ():
                    if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                        continue
                    mat_gid = int(pair[0])
                    qty = max(1, int(pair[1]))
                    mat_ent = existing_by_gid.get(mat_gid)
                    mat_eid = int(mat_ent["id"]) if mat_ent is not None else None
                    mat_cid = str(mat_ent["canonical_id"]) if mat_ent is not None else None
                    mat_vi = (
                        (str(mat_ent["canonical_name"]) if mat_ent is not None else None)
                        or mc_vi.get(mat_gid)
                        or ppr_mat_names.get(mat_gid)
                        or str((starsea_mats.get(str(mat_gid)) or {}).get("n") or f"Material {mat_gid}")
                    ).strip()
                    mat_en = (
                        mc_en.get(mat_gid)
                        or str((starsea_mats.get(str(mat_gid)) or {}).get("n") or "")
                    ).strip() or None

                    db.execute(
                        """INSERT INTO catalog_crafting_ingredients
                           (crafting_recipe_id, material_game_item_id, material_entity_id,
                            material_canonical_id, material_name_vi, material_name_en, quantity)
                           VALUES (?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(crafting_recipe_id, material_game_item_id) DO UPDATE SET
                               material_entity_id=excluded.material_entity_id,
                               material_canonical_id=excluded.material_canonical_id,
                               material_name_vi=excluded.material_name_vi,
                               material_name_en=excluded.material_name_en,
                               quantity=excluded.quantity""",
                        (cr_id, mat_gid, mat_eid, mat_cid, mat_vi, mat_en, qty),
                    )
                    counts["crafting.ingredients"] += 1
                    structured_ings.append({
                        "material_game_item_id": mat_gid,
                        "material_canonical_id": mat_cid,
                        "ingredient_name": mat_vi,
                        "ingredient_name_en": mat_en,
                        "quantity": qty,
                    })

                # Mirror verified ingredients into furniture entity payload for instant planner lookup
                if out_eid is not None and structured_ings:
                    f_row = db.execute(
                        "SELECT source_payload_json FROM catalog_entities WHERE id=?", (out_eid,)
                    ).fetchone()
                    fpl: dict[str, Any] = {}
                    if f_row and f_row["source_payload_json"]:
                        try:
                            parsed = json.loads(f_row["source_payload_json"])
                            if isinstance(parsed, dict):
                                fpl = parsed
                        except (ValueError, TypeError):
                            pass
                    fpl["how"] = "craft"
                    fpl["diy_game_item_id"] = diy_id
                    fpl["ingredients"] = structured_ings
                    db.execute(
                        "UPDATE catalog_entities SET source_payload_json=?, updated_at=? WHERE id=?",
                        (json.dumps(fpl, ensure_ascii=False, sort_keys=True), TIMESTAMP, out_eid),
                    )

            # --------------------------------------------------------------
            # C. Populate 15-Locale entity_i18n from Gameta mcnames.json
            # --------------------------------------------------------------
            all_gid_entities = db.execute(
                "SELECT id, game_item_id FROM catalog_entities WHERE active=1 AND game_item_id IS NOT NULL"
            ).fetchall()
            existing_i18n = {
                (int(r["entity_id"]), str(r["lang"]))
                for r in db.execute("SELECT entity_id, lang FROM entity_i18n").fetchall()
            }
            i18n_inserts: list[tuple[Any, ...]] = []
            for erow in all_gid_entities:
                eid = int(erow["id"])
                gid = int(erow["game_item_id"])
                for pep_lang, (m_map, src_url, fetched_at, sha) in mcnames_by_lang.items():
                    if (eid, pep_lang) in existing_i18n:
                        continue
                    loc_name = m_map.get(gid)
                    if not loc_name:
                        continue
                    i18n_inserts.append((eid, pep_lang, loc_name, "[]", src_url, fetched_at, sha))
            if i18n_inserts:
                db.executemany(
                    """INSERT OR IGNORE INTO entity_i18n
                       (entity_id, lang, name, aliases, source_url, fetched_at, sha256)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    i18n_inserts,
                )
                counts["entity_i18n.added"] = len(i18n_inserts)

            db.commit()

            # --------------------------------------------------------------
            # D. Sync Missing 64x64 Icons (PIL + SHA-256 + Deduplicated!)
            # --------------------------------------------------------------
            manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
            assets: dict[str, dict[str, Any]] = manifest.setdefault("assets", {})
            entity_icons: dict[str, str] = manifest.setdefault("entity_icons", {})
            gid_icons: dict[str, str] = manifest.setdefault("game_item_icons", {})

            icon_domains = (
                "flowers", "trees", "furniture", "materials", "wood", "shells",
                "luca_fruits", "seeds", "plants", "consumables",
            )
            placeholders = ",".join("?" for _ in icon_domains)
            missing_icon_rows = db.execute(
                f"""SELECT canonical_id, canonical_name, domain, game_item_id, source_payload_json
                    FROM catalog_entities
                    WHERE active=1 AND domain IN ({placeholders}) AND game_item_id IS NOT NULL
                    ORDER BY domain, game_item_id""",
                icon_domains,
            ).fetchall()

            targets: list[dict[str, Any]] = []
            for row in missing_icon_rows:
                cid = str(row["canonical_id"])
                if cid in entity_icons:
                    continue
                gid = int(row["game_item_id"])
                dom = str(row["domain"])
                # Reuse already-downloaded icon by game_item_id if available
                if str(gid) in gid_icons and gid_icons[str(gid)] in assets:
                    entity_icons[cid] = gid_icons[str(gid)]
                    counts["icons.reused_by_gid"] += 1
                    continue
                urls = [
                    ("starseatools.com", STARSEA_OMNIDEX_URL, f"https://assets.starseatools.com/v1/game/items/{gid}.webp"),
                    ("petitplanetrecipes.wiki", "https://petitplanetrecipes.wiki/vi/", f"https://petitplanetrecipes.wiki/media/items/{gid}.webp"),
                ]
                targets.append({
                    "canonical_id": cid,
                    "domain": dom,
                    "gid": gid,
                    "urls": urls,
                })

            print(f"Downloading missing 64x64 icons for {len(targets)} entities...", flush=True)
            downloaded: dict[int, dict[str, Any]] = {}
            failed_gids: list[int] = []
            unique_by_gid: dict[int, list[tuple[str, str, str]]] = {t["gid"]: t["urls"] for t in targets}

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_download_and_normalize_icon, urls): gid for gid, urls in unique_by_gid.items()}
                done = 0
                for fut in as_completed(futs):
                    gid = futs[fut]
                    done += 1
                    res = fut.result()
                    if res is not None:
                        downloaded[gid] = res
                    else:
                        failed_gids.append(gid)
                    if done % 100 == 0 or done == len(unique_by_gid):
                        print(f"  icons progress: {done}/{len(unique_by_gid)} ok={len(downloaded)} miss={len(failed_gids)}", flush=True)

            # Index existing assets by (domain, sha256) to deduplicate identical PNGs cleanly
            existing_by_dom_sha: dict[tuple[str, str], str] = {}
            for k, entry in assets.items():
                if isinstance(entry, dict) and entry.get("kind") == "icon" and entry.get("domain") and entry.get("sha256"):
                    existing_by_dom_sha[(str(entry["domain"]), str(entry["sha256"]))] = k

            new_files_staged: list[tuple[Path, bytes]] = []
            for t in targets:
                info = downloaded.get(t["gid"])
                if info is None:
                    continue
                dom = t["domain"]
                sha = info["sha256"]
                existing_key = existing_by_dom_sha.get((dom, sha))
                if existing_key is not None:
                    asset_key = existing_key
                    entry = assets[asset_key]
                    ents = list(entry.get("catalog_entities") or [])
                    if t["canonical_id"] not in ents:
                        ents.append(t["canonical_id"])
                        entry["catalog_entities"] = sorted(ents)
                    counts["icons.dedup_sha256"] += 1
                else:
                    stem = str(t["gid"])
                    asset_key = f"icon:{dom}:{stem}"
                    rel_file = f"icons/{dom}/{stem}.png"
                    if asset_key in assets or (ASSET_ROOT / rel_file).exists():
                        stem = f"{stem}-{sha[:8]}"
                        asset_key = f"icon:{dom}:{stem}"
                        rel_file = f"icons/{dom}/{stem}.png"
                    new_files_staged.append((ASSET_ROOT / rel_file, info["png_bytes"]))
                    assets[asset_key] = {
                        "filename": rel_file,
                        "kind": "icon",
                        "domain": dom,
                        "mime_type": "image/png",
                        "source_site": info["site"],
                        "source_url": info["url"],
                        "source_page_url": info["page_url"],
                        "retrieved_at": RETRIEVED_AT,
                        "match_method": "game_item_id",
                        "game_item_id": t["gid"],
                        "catalog_entities": [t["canonical_id"]],
                        "license": "community-verified",
                        "provenance_tier": "community-verified",
                        "width": info["width"],
                        "height": info["height"],
                        "size_bytes": info["size_bytes"],
                        "sha256": sha,
                        "source_sha256": info["source_sha256"],
                        "source_format": info["source_format"],
                        "source_dimensions": info["source_dimensions"],
                    }
                    existing_by_dom_sha[(dom, sha)] = asset_key
                    counts[f"icons.new_file:{dom}"] += 1
                entity_icons[t["canonical_id"]] = asset_key
                gid_icons.setdefault(str(t["gid"]), asset_key)
                counts["icons.mapped"] += 1

            # Map diy_cards to their output furniture icon (0 extra PNG files!)
            for r in db.execute(
                "SELECT canonical_id, game_item_id, source_payload_json FROM catalog_entities WHERE active=1 AND domain='diy_cards'"
            ).fetchall():
                cid = str(r["canonical_id"])
                if cid in entity_icons:
                    continue
                pl = json.loads(r["source_payload_json"] or "{}")
                out_cid = pl.get("output_canonical_id")
                out_gid = pl.get("output_game_item_id")
                mapped_key = (entity_icons.get(out_cid) if out_cid else None) or (gid_icons.get(str(out_gid)) if out_gid else None)
                if mapped_key and mapped_key in assets:
                    entity_icons[cid] = mapped_key
                    counts["icons.diy_mapped_to_furniture"] += 1

            # --------------------------------------------------------------
            # E. Strict Validation Gate BEFORE touching repo files
            # --------------------------------------------------------------
            integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
            assert integrity == "ok", f"integrity_check failed: {integrity}"
            fk = db.execute("PRAGMA foreign_key_check").fetchall()
            assert not fk, f"foreign_key_check failed: {fk[:5]}"
            val = validate_creature_catalog(db)
            assert not val["issues"], f"validate_creature_catalog issues: {val['issues']}"
            assert val["gaps"]["insects"]["null:tier_color"] == 31, val["gaps"]["insects"]
            colls = check_ocr_gather_and_fauna_collisions(db)
            assert colls == {}, f"OCR collisions detected: {colls}"
            amb = ldb.ambiguous_catalog_ids()
            assert amb == frozenset(), f"ambiguous catalog IDs: {amb}"
            bad_cats = [
                (r["domain"], r["category"])
                for r in db.execute("SELECT DISTINCT domain, category FROM catalog_entities WHERE active=1 AND category IS NOT NULL")
                if any(ord(ch) > 127 or " " in r["category"] or r["category"] != r["category"].lower() for ch in r["category"])
            ]
            assert not bad_cats, f"Non-canonical categories remain: {bad_cats}"

        # Write staged icon files, re-verify ALL manifest icons, then commit DB & manifests
        if apply_changes:
            for fpath, png_bytes in new_files_staged:
                fpath.parent.mkdir(parents=True, exist_ok=True)
                fpath.write_bytes(png_bytes)

            icon_entries = [e for e in assets.values() if isinstance(e, dict) and e.get("kind") == "icon"]
            total_icon_bytes = 0
            dom_counts: dict[str, int] = {}
            site_counts: dict[str, int] = {}
            for entry in icon_entries:
                fpath = ASSET_ROOT / entry["filename"]
                data = fpath.read_bytes()
                assert len(data) == entry["size_bytes"], f"size mismatch: {entry['filename']}"
                assert hashlib.sha256(data).hexdigest() == entry["sha256"], f"sha256 mismatch: {entry['filename']}"
                with Image.open(fpath) as im:
                    im.load()
                    assert 0 < im.width <= 64 and 0 < im.height <= 64
                total_icon_bytes += len(data)
                d = str(entry.get("domain", "unknown"))
                dom_counts[d] = dom_counts.get(d, 0) + 1
                s = str(entry.get("source_site", "unknown"))
                site_counts[s] = site_counts.get(s, 0) + 1

            manifest["community_icons"] = {
                "updated_at": RETRIEVED_AT,
                "unique_icon_files": len(icon_entries),
                "mapped_catalog_entities": len(entity_icons),
                "mapped_game_item_ids": len(gid_icons),
                "total_bytes": total_icon_bytes,
                "by_domain": dict(sorted(dom_counts.items())),
                "by_domain_files": dict(sorted(dom_counts.items())),
                "by_source_site": dict(sorted(site_counts.items())),
            }
            tmp_m = MANIFEST_PATH.with_suffix(".json.tmp")
            tmp_m.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp_m.replace(MANIFEST_PATH)

            # Atomically replace bundled catalog.sqlite3 and update source-manifest.json
            tmp_db = BUNDLED_CATALOG.with_suffix(".sqlite3.tmp")
            shutil.copy2(staged_db_path, tmp_db)
            tmp_db.replace(BUNDLED_CATALOG)
            new_cat_sha = hashlib.sha256(BUNDLED_CATALOG.read_bytes()).hexdigest()

            src_manifest = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
            src_manifest["snapshot_version"] = SNAPSHOT_VERSION
            src_manifest["catalog_sha256"] = new_cat_sha
            sources_map = src_manifest.setdefault("sources", {})
            sources_map["gameta-mcnames-vi-20261225"] = {
                "authority": "community",
                "content_type": "application/javascript; charset=utf-8",
                "http_status": 200,
                "redistribution": "no_general_grant_found",
                "retrieved_at": mcnames_by_lang["vi"][2],
                "sha256": mcnames_by_lang["vi"][3],
                "url": mcnames_by_lang["vi"][1],
            }
            sources_map["ppr-craftables-vi-20261225"] = {
                "authority": "community",
                "content_type": "application/json; charset=utf-8",
                "http_status": 200,
                "redistribution": "no_general_grant_found",
                "retrieved_at": ppr_craft_resp.fetched_at,
                "sha256": ppr_craft_resp.sha256,
                "url": PPR_CRAFTABLES_URL,
            }
            sources_map["starsea-handbook-en-20261225"] = {
                "authority": "community",
                "content_type": "application/json; charset=utf-8",
                "http_status": 200,
                "redistribution": "no_general_grant_found",
                "retrieved_at": starsea_resp.fetched_at,
                "sha256": starsea_resp.sha256,
                "url": starsea_hb_url,
            }
            src_manifest["sources"] = dict(sorted(sources_map.items()))
            src_manifest["backpack_catalog_sync_20261225"] = {
                "synced_at": TIMESTAMP,
                "starsea_handbook_url": starsea_hb_url,
                "starsea_handbook_sha256": starsea_resp.sha256,
                "ppr_craftables_url": PPR_CRAFTABLES_URL,
                "ppr_craftables_sha256": ppr_craft_resp.sha256,
                "counts": dict(sorted(counts.items())),
            }
            tmp_sm = SOURCE_MANIFEST.with_suffix(".json.tmp")
            tmp_sm.write_text(json.dumps(src_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp_sm.replace(SOURCE_MANIFEST)

            return {
                "applied": True,
                "catalog_sha256": new_cat_sha,
                "counts": dict(sorted(counts.items())),
                "failed_icon_gids": len(failed_gids),
                "total_icon_files": len(icon_entries),
                "total_mapped_entities": len(entity_icons),
                "total_icon_bytes": total_icon_bytes,
                "total_icon_mb": round(total_icon_bytes / (1024 * 1024), 2),
                "by_domain_icons": dict(sorted(dom_counts.items())),
                "by_source_site": dict(sorted(site_counts.items())),
            }

    return {"applied": False, "counts": dict(sorted(counts.items()))}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync full backpack catalog, crafting recipes, and 64x64 icons")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    res = run_sync(cache_dir=args.cache_dir, apply_changes=not args.dry_run, workers=args.workers)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
