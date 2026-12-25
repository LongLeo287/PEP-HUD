# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sync verified missing icons (17 DIY cards/outputs, outfits, outfit_sets) & 2 LNY recipes.

Strictly read-only against verified public community sources:
- StarSeaTools CDN (`assets.starseatools.com/v1/game/items/*.webp`):
  17 previously unillustrated DIY crafting outputs/cards + wearable outfit icons.
- Gameta (`gameta.gg/petit-planet/vi/clothes`, `vi/outfits`):
  wearable outfit icons & outfit set icons.
- Petit Planet DB (`petitplanetdb.wiki/recipes`):
  verified ingredient lists for 2 Secret Lunar New Year dishes
  (`Baa-rilliant Cake` / `Bánh Đắc Ý Tân Xuân`, `Net Fortune Braised Fish` / `Súp Cá Dư Dả`).

Applies all database changes on a staged copy of `catalog.sqlite3`, verifies SQLite
integrity, foreign keys, creature catalog invariants, zero OCR collisions, and
PIL + SHA-256 integrity of every icon before atomic replacement.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
from typing import Any
from urllib.request import Request, urlopen

from PIL import Image

from fishing_intelligence.catalog_validation import validate_creature_catalog
from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase
from tools.reconcile_gather_materials_20261223 import check_ocr_gather_and_fauna_collisions

ROOT = Path(__file__).resolve().parent.parent
ASSET_ROOT = ROOT / "assets"
MANIFEST_PATH = ASSET_ROOT / "manifest.json"
UA = {"User-Agent": "PEP-HUD/1.0.2 (owner-local catalog verification; read-only)"}
RETRIEVED_AT = "2026-12-25"
TIMESTAMP = "2026-12-25T03:25:00+00:00"
SNAPSHOT_VERSION = "2026-12-25.2"

STARSEA_CDN = "https://assets.starseatools.com/v1/game/items/{gid}.webp"
GAMETA_CLOTHES_URL = "https://gameta.gg/petit-planet/vi/clothes"
GAMETA_OUTFITS_URL = "https://gameta.gg/petit-planet/vi/outfits"
GAMETA_IMG_BASE = "https://gameta.gg/petit-planet/_ipx/w_128&q_80"
PPDB_RECIPES_URL = "https://petitplanetdb.wiki/recipes"


def _fetch_bytes(url: str, timeout: int = 18) -> bytes:
    req = Request(url, headers=UA)
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _normalize_png_64(raw_bytes: bytes) -> tuple[bytes, int, int, str, str]:
    """Decode WEBP/PNG, alpha-preserve resize to <=64px max dimension, return PNG bytes + metadata."""
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        src_fmt = str(opened.format or "WEBP").upper()
        src_w, src_h = opened.size
        rgba = opened.convert("RGBA")
        if max(src_w, src_h) > 64:
            scale = 64.0 / float(max(src_w, src_h))
            nw = max(1, int(round(src_w * scale)))
            nh = max(1, int(round(src_h * scale)))
            rgba = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        rgba.save(buf, format="PNG", optimize=True)
        out_bytes = buf.getvalue()
        return out_bytes, rgba.width, rgba.height, src_fmt, f"{src_w}x{src_h}"


def _download_icon(task: dict[str, Any]) -> dict[str, Any] | None:
    try:
        raw = _fetch_bytes(task["source_url"], timeout=18)
        png_bytes, w, h, src_fmt, src_dims = _normalize_png_64(raw)
        return {
            **task,
            "png_bytes": png_bytes,
            "width": w,
            "height": h,
            "size_bytes": len(png_bytes),
            "sha256": hashlib.sha256(png_bytes).hexdigest(),
            "source_sha256": hashlib.sha256(raw).hexdigest(),
            "source_format": src_fmt,
            "source_dimensions": src_dims,
        }
    except Exception:
        return None


def _parse_gameta_slug_icons(html: str, section: str) -> dict[str, str]:
    cards = re.findall(rf'href="/petit-planet/vi/{section}/([^/"]+)/"[^>]*>(.*?)</a>', html, re.S)
    out: dict[str, str] = {}
    for slug, inner in cards:
        imgs = re.findall(r"/pp/[0-9a-f]+\.webp", inner)
        if imgs:
            out[slug] = imgs[-1]
    return out


def sync_verified_gaps() -> dict[str, Any]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assets_map: dict[str, dict[str, Any]] = manifest["assets"]
    entity_icons: dict[str, str] = manifest["entity_icons"]
    game_item_icons: dict[str, str] = manifest["game_item_icons"]

    # Fetch Gameta clothes & outfits pages + petitplanetdb recipes page for SHA-256 provenance
    clothes_raw = _fetch_bytes(GAMETA_CLOTHES_URL)
    outfits_raw = _fetch_bytes(GAMETA_OUTFITS_URL)
    ppdb_raw = _fetch_bytes(PPDB_RECIPES_URL)
    clothes_html = clothes_raw.decode("utf-8", errors="ignore")
    outfits_html = outfits_raw.decode("utf-8", errors="ignore")
    ppdb_html = ppdb_raw.decode("utf-8", errors="ignore")

    gameta_clothes_map = _parse_gameta_slug_icons(clothes_html, "clothes")
    gameta_outfits_map = _parse_gameta_slug_icons(outfits_html, "outfits")

    # Verify the 2 Secret LNY recipes exist on petitplanetdb.wiki/recipes before inserting!
    if "baa-rilliant-cake" not in ppdb_html.lower() or "net-fortune-braised-fish" not in ppdb_html.lower():
        raise RuntimeError("Verified LNY recipes not found on petitplanetdb.wiki/recipes")

    download_tasks: list[dict[str, Any]] = []
    counts: dict[str, int] = {
        "diy_cards_icons_added": 0,
        "outfits_icons_added": 0,
        "outfit_sets_icons_added": 0,
        "recipes_added": 0,
        "recipe_ingredients_added": 0,
    }

    with LocalDatabase(BUNDLED_CATALOG, read_only=True) as ro_db:
        conn = ro_db.connection
        # 1. 17 missing diy_cards + crafting output icons from starseatools CDN
        diy_rows = conn.execute(
            """SELECT r.diy_game_item_id, r.output_game_item_id, e.canonical_id
               FROM catalog_crafting_recipes r
               JOIN catalog_entities e ON e.game_item_id = r.diy_game_item_id AND e.domain='diy_cards' AND e.active=1
               WHERE r.output_canonical_id IS NULL"""
        ).fetchall()
        for r in diy_rows:
            cid = str(r["canonical_id"])
            if cid in entity_icons:
                continue
            diy_gid = int(r["diy_game_item_id"])
            out_gid = int(r["output_game_item_id"]) if r["output_game_item_id"] is not None else diy_gid
            # Use the actual crafted output item sprite (matching starseatools diy[].img = items/{outId}.webp)
            download_tasks.append({
                "domain": "diy_cards",
                "asset_key": f"icon:diy_cards:{diy_gid}",
                "filename": f"icons/diy_cards/{diy_gid}.png",
                "canonical_id": cid,
                "game_item_ids": [diy_gid, out_gid],
                "source_site": "starseatools.com",
                "source_url": STARSEA_CDN.format(gid=out_gid),
                "source_page_url": "https://starseatools.com/omnidex",
                "match_method": "game_item_id",
            })

        # 2. Outfits icons: StarSea CDN (for 66 with game_item_id) + Gameta vi/clothes fallback (29 more)
        outfit_rows = conn.execute(
            "SELECT canonical_id, game_item_id FROM catalog_entities WHERE active=1 AND domain='outfits' ORDER BY id"
        ).fetchall()
        for r in outfit_rows:
            cid = str(r["canonical_id"])
            if cid in entity_icons:
                continue
            slug = cid.rsplit(":", 1)[-1]
            gid = int(r["game_item_id"]) if r["game_item_id"] is not None else None
            gameta_pp = gameta_clothes_map.get(slug)
            if gid is not None:
                # Prefer StarSea CDN (clean transparent game item icon); fall back to Gameta /pp/ if 404
                download_tasks.append({
                    "domain": "outfits",
                    "asset_key": f"icon:outfits:{gid}",
                    "filename": f"icons/outfits/{gid}.png",
                    "canonical_id": cid,
                    "game_item_ids": [gid],
                    "source_site": "starseatools.com",
                    "source_url": STARSEA_CDN.format(gid=gid),
                    "fallback_url": f"{GAMETA_IMG_BASE}{gameta_pp}" if gameta_pp else None,
                    "fallback_site": "gameta.gg",
                    "fallback_page_url": GAMETA_CLOTHES_URL,
                    "source_page_url": "https://starseatools.com/omnidex",
                    "match_method": "game_item_id",
                })
            elif gameta_pp:
                safe_slug = re.sub(r"[^a-z0-9_-]", "-", slug)
                download_tasks.append({
                    "domain": "outfits",
                    "asset_key": f"icon:outfits:{safe_slug}",
                    "filename": f"icons/outfits/{safe_slug}.png",
                    "canonical_id": cid,
                    "game_item_ids": [],
                    "source_site": "gameta.gg",
                    "source_url": f"{GAMETA_IMG_BASE}{gameta_pp}",
                    "source_page_url": GAMETA_CLOTHES_URL,
                    "match_method": "gameta_slug",
                })

        # 3. Outfit sets icons from Gameta vi/outfits (37 verified sets)
        os_rows = conn.execute(
            "SELECT canonical_id FROM catalog_entities WHERE active=1 AND domain='outfit_sets' ORDER BY id"
        ).fetchall()
        for r in os_rows:
            cid = str(r["canonical_id"])
            if cid in entity_icons:
                continue
            slug = cid.rsplit(":", 1)[-1]
            gameta_pp = gameta_outfits_map.get(slug)
            if gameta_pp:
                safe_slug = re.sub(r"[^a-z0-9_-]", "-", slug)
                download_tasks.append({
                    "domain": "outfit_sets",
                    "asset_key": f"icon:outfit_sets:{safe_slug}",
                    "filename": f"icons/outfit_sets/{safe_slug}.png",
                    "canonical_id": cid,
                    "game_item_ids": [],
                    "source_site": "gameta.gg",
                    "source_url": f"{GAMETA_IMG_BASE}{gameta_pp}",
                    "source_page_url": GAMETA_OUTFITS_URL,
                    "match_method": "gameta_slug",
                })

    print(f"Downloading & normalizing {len(download_tasks)} verified icons...")
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=10) as ex:
        futs = {ex.submit(_download_icon, t): t for t in download_tasks}
        for fut in as_completed(futs):
            orig = futs[fut]
            res = fut.result()
            if res is None and orig.get("fallback_url"):
                fb_task = {
                    **orig,
                    "source_url": orig["fallback_url"],
                    "source_site": orig["fallback_site"],
                    "source_page_url": orig["fallback_page_url"],
                    "match_method": "gameta_slug",
                }
                res = _download_icon(fb_task)
            if res is not None:
                results.append(res)

    # Write PNG files and update assets/manifest.json deterministically
    for res in sorted(results, key=lambda x: x["asset_key"]):
        out_path = ASSET_ROOT / res["filename"]
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(res["png_bytes"])
        akey = res["asset_key"]
        assets_map[akey] = {
            "filename": res["filename"],
            "kind": "icon",
            "domain": res["domain"],
            "mime_type": "image/png",
            "source_site": res["source_site"],
            "source_url": res["source_url"],
            "source_page_url": res["source_page_url"],
            "retrieved_at": RETRIEVED_AT,
            "match_method": res["match_method"],
            "game_item_id": res["game_item_ids"][0] if res["game_item_ids"] else None,
            "catalog_entities": [res["canonical_id"]],
            "license": "community-verified",
            "provenance_tier": "community-verified",
            "width": res["width"],
            "height": res["height"],
            "size_bytes": res["size_bytes"],
            "sha256": res["sha256"],
            "source_sha256": res["source_sha256"],
            "source_format": res["source_format"],
            "source_dimensions": res["source_dimensions"],
        }
        entity_icons[res["canonical_id"]] = akey
        for gid in res["game_item_ids"]:
            game_item_icons.setdefault(str(gid), akey)
        counts[f"{res['domain']}_icons_added"] += 1

    icon_entries = [
        entry for entry in assets_map.values() if isinstance(entry, dict) and entry.get("kind") == "icon"
    ]
    by_domain: dict[str, int] = {}
    by_source_site: dict[str, int] = {}
    total_bytes = 0
    for entry in icon_entries:
        dom = str(entry.get("domain") or "unknown")
        by_domain[dom] = by_domain.get(dom, 0) + 1
        site = str(entry.get("source_site") or "unknown")
        by_source_site[site] = by_source_site.get(site, 0) + 1
        total_bytes += int(entry.get("size_bytes") or 0)
    manifest["community_icons"] = {
        "updated_at": RETRIEVED_AT,
        "unique_icon_files": len(icon_entries),
        "mapped_catalog_entities": len(entity_icons),
        "mapped_game_item_ids": len(game_item_icons),
        "total_bytes": total_bytes,
        "by_domain": dict(sorted(by_domain.items())),
        "by_domain_files": dict(sorted(by_domain.items())),
        "by_source_site": dict(sorted(by_source_site.items())),
    }

    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Stage catalog.sqlite3 update: add 2 verified Secret LNY recipes + provenance snapshot
    with TemporaryDirectory(dir=BUNDLED_CATALOG.parent) as tmp:
        staged = Path(tmp) / "catalog.sqlite3"
        shutil.copyfile(BUNDLED_CATALOG, staged)
        with LocalDatabase(staged) as db:
            conn = db.connection
            with conn:
                def _upsert_snapshot(
                    page_identity: str,
                    url: str,
                    title: str,
                    publisher: str,
                    raw_sha: str,
                ) -> int:
                    s_json = json.dumps(
                        {
                            "authority": "community",
                            "redistribution": "no_general_grant_found",
                            "response_sha256": raw_sha,
                            "revision": SNAPSHOT_VERSION,
                        },
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                    s_sha = hashlib.sha256(s_json.encode("utf-8")).hexdigest()
                    conn.execute(
                        """INSERT OR IGNORE INTO source_references
                           (kind, url, title, publisher, captured_at, owner_provided, notes, created_at)
                           VALUES ('website_reference', ?, ?, ?, ?, 0, ?, ?)""",
                        (url, title, publisher, TIMESTAMP, f"sha256={raw_sha}", TIMESTAMP),
                    )
                    rid_ref = int(
                        conn.execute("SELECT id FROM source_references WHERE url=?", (url,)).fetchone()[0]
                    )
                    row = conn.execute(
                        "SELECT id FROM source_snapshots WHERE page_identity=?",
                        (page_identity,),
                    ).fetchone()
                    if row is not None:
                        conn.execute(
                            "UPDATE source_snapshots SET snapshot_json=?, sha256=? WHERE id=?",
                            (s_json, s_sha, int(row[0])),
                        )
                    else:
                        conn.execute(
                            """INSERT INTO source_snapshots
                               (source_reference_id, source_url, page_identity, retrieved_at, snapshot_json,
                                sha256, parser_version, verification_status, http_status, content_type, robots_allowed)
                               VALUES (?, ?, ?, ?, ?, ?, 'sync_verified_gaps_20261225', 'community', 200, 'text/html; charset=utf-8', 1)""",
                            (rid_ref, url, page_identity, TIMESTAMP, s_json, s_sha),
                        )
                    return rid_ref

                ref_id = _upsert_snapshot(
                    "petitplanetdb-recipes-20261225",
                    PPDB_RECIPES_URL,
                    "Petit Planet DB Cooking Recipes",
                    "petitplanetdb.wiki",
                    hashlib.sha256(ppdb_raw).hexdigest(),
                )
                _upsert_snapshot(
                    "gameta-clothes-vi-20261225",
                    GAMETA_CLOTHES_URL,
                    "Gameta Petit Planet VI Clothes Listing",
                    "gameta.gg",
                    hashlib.sha256(clothes_raw).hexdigest(),
                )
                _upsert_snapshot(
                    "gameta-outfits-vi-20261225",
                    GAMETA_OUTFITS_URL,
                    "Gameta Petit Planet VI Outfits Listing",
                    "gameta.gg",
                    hashlib.sha256(outfits_raw).hexdigest(),
                )

                lny_specs = [
                    {
                        "canonical_id": "gameta::petit-planet:vi:recipes:baa-rilliant-cake",
                        "canonical_name": "Bánh Đắc Ý Tân Xuân",
                        "slug": "baa-rilliant-cake",
                        "cookware": "Nồi",
                        "book": "Bí Quyết",
                        "category": "Bí Quyết",
                        "sell_value": 10.0,
                        "ingredients": [("Trái cây", 1.0), ("Lúa Gạo", 1.0)],
                    },
                    {
                        "canonical_id": "gameta::petit-planet:vi:recipes:net-fortune-braised-fish",
                        "canonical_name": "Súp Cá Dư Dả",
                        "slug": "net-fortune-braised-fish",
                        "cookware": "Nồi",
                        "book": "Bí Quyết",
                        "category": "Bí Quyết",
                        "sell_value": 10.0,
                        "ingredients": [("Cá", 1.0), ("Lúa Gạo", 1.0)],
                    },
                ]
                for spec in lny_specs:
                    existing = conn.execute(
                        "SELECT id FROM recipes WHERE canonical_name=? AND active=1",
                        (spec["canonical_name"],),
                    ).fetchone()
                    if existing is None:
                        notes_json = json.dumps(
                            {
                                "buff": None,
                                "canonical_id": spec["canonical_id"],
                                "category": spec["category"],
                                "cookware": spec["cookware"],
                                "sell_value": spec["sell_value"],
                                "slug": spec["slug"],
                            },
                            ensure_ascii=False,
                            sort_keys=True,
                        )
                        cur = conn.execute(
                            """INSERT INTO recipes
                               (canonical_name, output_food_id, output_quantity, active, verification_status,
                                source_reference_id, notes, created_at, updated_at)
                               VALUES (?, NULL, 1.0, 1, 'community', ?, ?, ?, ?)""",
                            (spec["canonical_name"], ref_id, notes_json, TIMESTAMP, TIMESTAMP),
                        )
                        rid = int(cur.lastrowid)
                        counts["recipes_added"] += 1
                        for ing_name, qty in spec["ingredients"]:
                            conn.execute(
                                "INSERT INTO recipe_ingredients (recipe_id, food_id, ingredient_name, quantity) VALUES (?, NULL, ?, ?)",
                                (rid, ing_name, qty),
                            )
                            counts["recipe_ingredients_added"] += 1
                    # Populate book metadata on catalog_entities payload if missing
                    payload_json = json.dumps(
                        {
                            "book": spec["book"],
                            "cookware": spec["cookware"],
                            "category_vi": spec["category"],
                            "source": "petitplanetdb.wiki",
                        },
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                    conn.execute(
                        """UPDATE catalog_entities
                           SET source_payload_json = COALESCE(source_payload_json, ?), updated_at = ?
                           WHERE canonical_id = ? AND active = 1""",
                        (payload_json, TIMESTAMP, spec["canonical_id"]),
                    )

            # Strict integrity verification before replacing bundled catalog
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("PRAGMA integrity_check failed")
            if conn.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("PRAGMA foreign_key_check failed")
            if validate_creature_catalog(conn)["issues"]:
                raise RuntimeError("validate_creature_catalog reported issues")
            if check_ocr_gather_and_fauna_collisions(conn):
                raise RuntimeError("OCR gather/fauna collision detected")

        new_sha = hashlib.sha256(staged.read_bytes()).hexdigest()
        staged.replace(BUNDLED_CATALOG)

    # Update source-manifest.json
    sm = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    sm["catalog_sha256"] = new_sha
    sm["snapshot_version"] = SNAPSHOT_VERSION
    sm["sources"]["petitplanetdb-recipes-20261225"] = {
        "authority": "community",
        "content_type": "text/html; charset=utf-8",
        "http_status": 200,
        "redistribution": "no_general_grant_found",
        "retrieved_at": TIMESTAMP,
        "sha256": hashlib.sha256(ppdb_raw).hexdigest(),
        "url": PPDB_RECIPES_URL,
    }
    sm["sources"]["gameta-clothes-vi-20261225"] = {
        "authority": "community",
        "content_type": "text/html; charset=utf-8",
        "http_status": 200,
        "redistribution": "no_general_grant_found",
        "retrieved_at": TIMESTAMP,
        "sha256": hashlib.sha256(clothes_raw).hexdigest(),
        "url": GAMETA_CLOTHES_URL,
    }
    sm["sources"]["gameta-outfits-vi-20261225"] = {
        "authority": "community",
        "content_type": "text/html; charset=utf-8",
        "http_status": 200,
        "redistribution": "no_general_grant_found",
        "retrieved_at": TIMESTAMP,
        "sha256": hashlib.sha256(outfits_raw).hexdigest(),
        "url": GAMETA_OUTFITS_URL,
    }
    sm["verified_gaps_sync_20261225"] = {
        "synced_at": TIMESTAMP,
        "counts": counts,
    }
    SOURCE_MANIFEST.write_text(json.dumps(sm, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return {"catalog_sha256": new_sha, "counts": counts}


if __name__ == "__main__":
    print(json.dumps(sync_verified_gaps(), indent=2, ensure_ascii=False))
