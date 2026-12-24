# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fetch, PIL-validate, normalize (64x64 compact PNG), and pin missing verified icons.

Covers missing active icons across:
- flowers (91 -> 93/93 real flowers)
- recipes (164 -> 166/166 active recipes, incl. grain-porridge & mysterious-dish)
- trees (0 -> 24/24 Gameta VI canonical trees)
- materials / wood / shells (any missing items with verified Gameta or wiki icons)
- furniture (0 -> 972/972 Gameta VI furniture items)

Every downloaded image is converted to a compact <=64x64 PNG, verified with
PIL, SHA-256 hashed (both source bytes and normalized PNG bytes), and pinned in
``assets/manifest.json``.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
ASSET_ROOT = ROOT / "assets"
MANIFEST_PATH = ASSET_ROOT / "manifest.json"
CATALOG_PATH = ROOT / "fishing_intelligence" / "catalog_data" / "catalog.sqlite3"
UA = {"User-Agent": "PetitPlanetTools/0.1 (owner-local icon verification; read-only)"}
RETRIEVED_AT = "2026-12-23"


def _gameta_icon_url(rel_path: str) -> str:
    cleaned = rel_path.strip()
    if cleaned.startswith("http://") or cleaned.startswith("https://"):
        return cleaned
    return f"https://gameta.gg/petit-planet/_ipx/q_80&fit_inside&s_128x128{cleaned}"


def _download_and_normalize(url: str, *, retries: int = 2) -> dict:
    last_err: Exception | None = None
    raw: bytes | None = None
    for attempt in range(retries + 1):
        try:
            req = Request(url, headers=UA)
            with urlopen(req, timeout=20) as resp:
                if getattr(resp, "status", 200) != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                raw = resp.read()
            break
        except (HTTPError, URLError, TimeoutError, OSError, RuntimeError) as exc:
            last_err = exc
            if isinstance(exc, HTTPError) and exc.code in (403, 404, 410):
                raise
            if attempt < retries:
                time.sleep(0.4 * (attempt + 1))
    if raw is None:
        raise RuntimeError(f"Download failed for {url}: {last_err}")

    source_sha = hashlib.sha256(raw).hexdigest()
    with Image.open(io.BytesIO(raw)) as src:
        src.load()
        src_format = src.format or "WEBP"
        src_dims = f"{src.width}x{src.height}"
        rgba = src.convert("RGBA")
        rgba.thumbnail((64, 64), Image.Resampling.LANCZOS)
        # Quantize lightly to adaptive palette with transparency only if it stays crisp,
        # OR keep compact RGBA optimize=True — let's use compact 256-color RGBA palette
        # via FASTOCTREE when it saves space and keeps full alpha cleanly, else RGBA PNG.
        buf_rgba = io.BytesIO()
        rgba.save(buf_rgba, format="PNG", optimize=True)
        png_bytes = buf_rgba.getvalue()
        width, height = rgba.size

    # Re-verify PNG bytes with PIL
    with Image.open(io.BytesIO(png_bytes)) as check:
        check.load()
        assert check.format == "PNG" and check.width > 0 and check.height > 0

    return {
        "png_bytes": png_bytes,
        "sha256": hashlib.sha256(png_bytes).hexdigest(),
        "size_bytes": len(png_bytes),
        "width": width,
        "height": height,
        "source_sha256": source_sha,
        "source_format": src_format,
        "source_dimensions": src_dims,
    }


def _collect_targets(con: sqlite3.Connection, manifest: dict, gdir: Path) -> list[dict]:
    entity_icons: dict[str, str] = manifest.get("entity_icons", {})

    # Build supplemental name -> Gameta icon map from materials & trees JSONs
    mat_data = json.loads((gdir / "vi_materials.parsed.json").read_text(encoding="utf-8"))
    supp_icon_by_name: dict[str, tuple[str, str]] = {}
    for grp in mat_data.get("groups", ()):
        for item in grp.get("list", ()):
            if item.get("icon"):
                supp_icon_by_name[item["name"].strip().casefold()] = (
                    item["icon"],
                    "https://gameta.gg/petit-planet/vi/materials/",
                )
    tree_data = json.loads((gdir / "vi_trees.parsed.json").read_text(encoding="utf-8"))
    for grp in tree_data.get("groups", ()):
        for item in grp.get("list", ()):
            fr = item.get("fruit")
            if isinstance(fr, dict) and fr.get("name") and fr.get("icon"):
                supp_icon_by_name.setdefault(
                    fr["name"].strip().casefold(),
                    (fr["icon"], "https://gameta.gg/petit-planet/vi/trees/"),
                )

    page_urls = {
        "flowers": "https://gameta.gg/petit-planet/vi/flowers/",
        "recipes": "https://gameta.gg/petit-planet/vi/recipes/",
        "trees": "https://gameta.gg/petit-planet/vi/trees/",
        "materials": "https://gameta.gg/petit-planet/vi/materials/",
        "wood": "https://gameta.gg/petit-planet/vi/materials/",
        "shells": "https://gameta.gg/petit-planet/vi/materials/",
        "furniture": "https://gameta.gg/petit-planet/vi/furniture/",
    }

    targets: list[dict] = []
    for domain in ("flowers", "recipes", "trees", "materials", "wood", "shells", "furniture"):
        rows = con.execute(
            """SELECT canonical_id, canonical_name, entity_kind, game_item_id, source_payload_json
               FROM catalog_entities WHERE active=1 AND domain=? ORDER BY canonical_id""",
            (domain,),
        ).fetchall()
        for row in rows:
            cid = row["canonical_id"]
            if cid in entity_icons:
                continue
            pl = json.loads(row["source_payload_json"] or "{}") if row["source_payload_json"] else {}
            gicon = pl.get("gameta_icon") or (pl.get("gameta_tree") or {}).get("icon")
            source_site = "gameta.gg"
            source_page = page_urls[domain]
            source_url = None
            match_method = "gameta_payload_icon"
            if gicon:
                source_url = _gameta_icon_url(gicon)
            elif row["canonical_name"].strip().casefold() in supp_icon_by_name:
                rel, spage = supp_icon_by_name[row["canonical_name"].strip().casefold()]
                source_url = _gameta_icon_url(rel)
                source_page = spage
                match_method = "exact_vi_name"
            elif domain in ("materials", "wood", "shells") and row["game_item_id"]:
                source_site = "petitplanetrecipes.wiki"
                source_url = f"https://petitplanetrecipes.wiki/media/items/{int(row['game_item_id'])}.webp"
                source_page = "https://petitplanetrecipes.wiki/vi/"
                match_method = "game_item_id"
            if not source_url:
                continue
            # Stem: game_item_id if unique numeric, else stable hash/slug
            slug_part = cid.split(":")[-1]
            stem = str(int(row["game_item_id"])) if row["game_item_id"] else slug_part
            targets.append({
                "domain": domain,
                "canonical_id": cid,
                "canonical_name": row["canonical_name"],
                "game_item_id": row["game_item_id"],
                "stem": stem,
                "source_site": source_site,
                "source_url": source_url,
                "source_page_url": source_page,
                "match_method": match_method,
            })
    return targets


def sync_icons(gdir: Path, *, workers: int = 10) -> dict:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assets: dict[str, dict] = manifest.setdefault("assets", {})
    entity_icons: dict[str, str] = manifest.setdefault("entity_icons", {})
    gid_icons: dict[str, str] = manifest.setdefault("game_item_icons", {})

    con = sqlite3.connect(f"file:{CATALOG_PATH}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        targets = _collect_targets(con, manifest, gdir)
    finally:
        con.close()

    # Deduplicate downloads by exact source_url
    unique_urls = sorted({t["source_url"] for t in targets})
    print(f"Missing icon targets: {len(targets)} entities across {len(unique_urls)} unique source URLs")

    downloaded: dict[str, dict] = {}
    failed: list[tuple[str, str]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {pool.submit(_download_and_normalize, url): url for url in unique_urls}
        done_count = 0
        for fut in as_completed(futs):
            url = futs[fut]
            done_count += 1
            try:
                downloaded[url] = fut.result()
            except Exception as exc:
                failed.append((url, str(exc)))
            if done_count % 100 == 0 or done_count == len(unique_urls):
                print(f"  progress: {done_count}/{len(unique_urls)} ok={len(downloaded)} err={len(failed)}", flush=True)

    # Index existing assets by (domain, sha256) for clean deduplication
    existing_by_dom_sha: dict[tuple[str, str], str] = {}
    for k, entry in assets.items():
        if entry.get("kind") == "icon" and entry.get("domain") and entry.get("sha256"):
            existing_by_dom_sha[(entry["domain"], entry["sha256"])] = k

    new_files = 0
    new_mappings = 0
    by_domain_added: dict[str, int] = {}

    for t in targets:
        info = downloaded.get(t["source_url"])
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
        else:
            # Determine unique filename under assets/icons/<domain>/
            dom_dir = ASSET_ROOT / "icons" / dom
            dom_dir.mkdir(parents=True, exist_ok=True)
            stem = t["stem"]
            asset_key = f"icon:{dom}:{stem}"
            rel_file = f"icons/{dom}/{stem}.png"
            if asset_key in assets or (ASSET_ROOT / rel_file).exists():
                stem = f"{stem}-{sha[:8]}"
                asset_key = f"icon:{dom}:{stem}"
                rel_file = f"icons/{dom}/{stem}.png"
            (ASSET_ROOT / rel_file).write_bytes(info["png_bytes"])
            assets[asset_key] = {
                "filename": rel_file,
                "kind": "icon",
                "domain": dom,
                "mime_type": "image/png",
                "source_site": t["source_site"],
                "source_url": t["source_url"],
                "source_page_url": t["source_page_url"],
                "retrieved_at": RETRIEVED_AT,
                "match_method": t["match_method"],
                "game_item_id": t["game_item_id"],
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
            new_files += 1
            by_domain_added[dom] = by_domain_added.get(dom, 0) + 1

        entity_icons[t["canonical_id"]] = asset_key
        if t["game_item_id"] is not None:
            gid_icons.setdefault(str(t["game_item_id"]), asset_key)
        new_mappings += 1

    # Recompute community_icons summary & verify EVERY asset file with PIL + SHA-256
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
            assert im.width > 0 and im.height > 0
        total_icon_bytes += len(data)
        d = entry.get("domain", "unknown")
        dom_counts[d] = dom_counts.get(d, 0) + 1
        s = entry.get("source_site", "unknown")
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

    tmp = MANIFEST_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    tmp.replace(MANIFEST_PATH)

    return {
        "new_files": new_files,
        "new_mappings": new_mappings,
        "failed_urls": len(failed),
        "failed_samples": failed[:10],
        "by_domain_added": dict(sorted(by_domain_added.items())),
        "total_icon_files": len(icon_entries),
        "total_mapped_entities": len(entity_icons),
        "total_icon_bytes": total_icon_bytes,
        "by_domain_total": dict(sorted(dom_counts.items())),
        "by_source_site": dict(sorted(site_counts.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync and PIL-verify missing Gameta/community 64x64 icons")
    parser.add_argument("--gameta-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=10)
    args = parser.parse_args(argv)
    result = sync_icons(args.gameta_dir, workers=args.workers)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
