# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Ultra-fast (<5ms) 15-language FTS5 catalog search & cross-link query API.

Strictly read-only against the active game catalog resolved via
``resolve_active_catalog_path(data_dir)`` (so silent OTA catalog updates
automatically upgrade search, Neighbors, Omni-Gallery riddles, cooking cross-
links, and Greenmarket schedules without restarting PEP HUD).
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any, Iterator, Mapping, Sequence
import unicodedata

from .activity import DEFAULT_SERVER_REGION, normalize_server_region
from .assets import resolve_asset_root, resolve_entity_icon
from .daily_checklist import (
    current_greenmarket_slot,
    seconds_until_greenmarket_shift,
    server_timezone_for_region,
)
from .database import resolve_active_catalog_path
from .i18n import DEFAULT_LANGUAGE, SUPPORTED_LANGUAGES, normalize_language


NON_SPACE_LOCALES: frozenset[str] = frozenset({"zh-CN", "zh-TW", "ja", "ko", "th"})
_FTS_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_NON_LATIN_SCRIPT_RE = re.compile(
    r"[\u0E00-\u0E7F\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]"
)

_VEGETABLE_SLUGS: frozenset[str] = frozenset({
    "tomato", "potato", "cabbage", "carrot", "eggplant", "cucumber", "pepper", "garlic", "corn",
})
_GRAIN_SLUGS: frozenset[str] = frozenset({"wheat", "rice", "corn"})
_FRUIT_CROP_SLUGS: frozenset[str] = frozenset({
    "melon", "passion-fruit", "pineapple", "strawberry", "dragon-fruit", "blueberry",
})


def fold_vi_ascii(text: str | None) -> str:
    """Fold Unicode text to lowercase accentless ASCII with explicit Vietnamese ``đ/Đ -> d``."""
    if not text:
        return ""
    s = str(text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", s)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.casefold().split())


_CONN_TLS = threading.local()
_PORTRAIT_CACHE: dict[tuple[str, int, int], dict[str, str]] = {}


def _catalog_path(db_path: str | Path | None = None, data_dir: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser().resolve()
    return resolve_active_catalog_path(data_dir)


@contextmanager
def _open_catalog_ro(
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> Iterator[sqlite3.Connection]:
    path = _catalog_path(db_path, data_dir)
    st = path.stat()
    sig = (str(path), int(st.st_mtime_ns), int(st.st_size))
    cached = getattr(_CONN_TLS, "catalog_conn", None)
    if cached is not None and cached[0] == sig:
        conn = cached[1]
    else:
        if cached is not None:
            try:
                cached[1].close()
            except Exception:
                pass
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        _CONN_TLS.catalog_conn = (sig, conn)
    yield conn


def _get_cached_portrait_map(conn: sqlite3.Connection, db_path: str | Path | None, data_dir: str | Path | None) -> dict[str, str]:
    path = _catalog_path(db_path, data_dir)
    st = path.stat()
    sig = (str(path), int(st.st_mtime_ns), int(st.st_size))
    cached = _PORTRAIT_CACHE.get(sig)
    if cached is not None:
        return cached
    pmap = {
        str(r["canonical_id"]): str(r["portrait_icon"])
        for r in conn.execute("SELECT canonical_id, portrait_icon FROM neighbor_profiles")
    } if _table_exists(conn, "neighbor_profiles") else {}
    _PORTRAIT_CACHE.clear()
    _PORTRAIT_CACHE[sig] = pmap
    return pmap


def _parse_json_safe(raw: str | None, default: Any = None) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _pick_i18n(mapping: Mapping[str, Any] | None, lang: str, fallback: str = "") -> str:
    if not isinstance(mapping, Mapping):
        return fallback
    for cand in (lang, "en", "vi", "zh-CN"):
        val = mapping.get(cand)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for val in mapping.values():
        if isinstance(val, str) and val.strip():
            return val.strip()
    return fallback


def _fts_prefix_query(raw_query: str) -> str:
    tokens = _FTS_TOKEN_RE.findall(raw_query)
    if not tokens:
        return ""
    parts: list[str] = []
    for tok in tokens[:8]:
        safe = tok.replace('"', "")
        if not safe:
            continue
        if len(safe) >= 2:
            parts.append(f'"{safe}"*')
        else:
            parts.append(f'"{safe}"')
    return " AND ".join(parts)


def _fts_trigram_query(raw_query: str) -> str:
    cleaned = raw_query.strip().replace('"', "")
    if len(cleaned) < 3:
        return ""
    return f'"{cleaned}"'


@lru_cache(maxsize=1)
def _cached_asset_root() -> Path:
    return resolve_asset_root()


@lru_cache(maxsize=4096)
def _cached_entity_icon(canonical_id: str, domain: str, game_item_id: int | None) -> str | None:
    try:
        resolved = resolve_entity_icon(
            _cached_asset_root(),
            canonical_id=canonical_id,
            domain=domain,
            game_item_id=game_item_id,
        )
        if resolved is not None:
            return str(resolved)
    except Exception:
        pass
    return None


def _resolve_icon_rel(
    canonical_id: str,
    domain: str,
    game_item_id: int | None,
    portrait_map: Mapping[str, str],
) -> str | None:
    if canonical_id in portrait_map:
        return portrait_map[canonical_id]
    return _cached_entity_icon(canonical_id, domain, game_item_id)


def _entity_i18n_name_map(
    conn: sqlite3.Connection,
    entity_ids: Sequence[int],
    lang: str,
) -> dict[int, str]:
    if not entity_ids:
        return {}
    placeholders = ",".join("?" for _ in entity_ids)
    out: dict[int, str] = {}
    for row in conn.execute(
        f"SELECT entity_id, name FROM entity_i18n WHERE lang = ? AND entity_id IN ({placeholders})",
        (lang, *entity_ids),
    ):
        out[int(row["entity_id"])] = str(row["name"])
    return out


def search_catalog(
    query: str,
    *,
    lang: str = DEFAULT_LANGUAGE,
    domains: Sequence[str] | None = None,
    limit: int = 48,
    offset: int = 0,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Search active catalog entities across 15 languages + riddles in <5ms.

    Supports:
    - Accentless Vietnamese folding (``ca dong co`` -> ``Cá Đồng Cỏ``)
    - Cross-lingual transparent search (active ``lang`` + ``en`` + ``vi``)
    - Arbitrary substring matching for non-space scripts (``zh-CN``, ``zh-TW``,
      ``ja``, ``ko``, ``th``) via ``catalog_fts_trigram`` + fast 1-2 char fallback
    - Direct search against all 303 Omni-Gallery difficult riddles
    """
    t0 = time.perf_counter()
    norm_lang = normalize_language(lang)
    raw_q = " ".join(str(query or "").strip().split())
    lim = max(1, min(200, int(limit)))
    off = max(0, int(offset))
    domain_set = tuple(sorted({str(d).strip() for d in domains if str(d).strip()})) if domains else ()

    with _open_catalog_ro(db_path, data_dir) as conn:
        portrait_map = _get_cached_portrait_map(conn, db_path, data_dir)

        if not raw_q:
            where_dom = ""
            params: list[Any] = []
            if domain_set:
                where_dom = f" AND e.domain IN ({','.join('?' for _ in domain_set)})"
                params.extend(domain_set)
            total_row = conn.execute(
                f"SELECT COUNT(*) FROM catalog_entities e WHERE e.active = 1{where_dom}",
                params,
            ).fetchone()
            total = int(total_row[0]) if total_row else 0
            rows = conn.execute(
                f"""SELECT e.id, e.canonical_id, e.canonical_name, e.domain, e.entity_kind,
                           e.sell_value, e.game_item_id, e.rarity, e.quality_label,
                           COALESCE(i.name, e.canonical_name) AS loc_name
                    FROM catalog_entities e
                    LEFT JOIN entity_i18n i ON i.entity_id = e.id AND i.lang = ?
                    WHERE e.active = 1{where_dom}
                    ORDER BY e.domain, loc_name
                    LIMIT ? OFFSET ?""",
                [norm_lang, *params, lim, off],
            ).fetchall()
            items = [
                {
                    "entity_id": int(r["id"]),
                    "canonical_id": str(r["canonical_id"]),
                    "name": str(r["loc_name"]),
                    "domain": str(r["domain"]),
                    "entity_kind": str(r["entity_kind"]),
                    "sell_value": r["sell_value"],
                    "game_item_id": r["game_item_id"],
                    "rarity": r["rarity"],
                    "quality_label": r["quality_label"],
                    "icon_path": _resolve_icon_rel(
                        str(r["canonical_id"]), str(r["domain"]), r["game_item_id"], portrait_map,
                    ),
                    "match_source": "browse",
                    "match_snippet": str(r["loc_name"]),
                }
                for r in rows
            ]
            return {
                "query": raw_q,
                "lang": norm_lang,
                "total": total,
                "items": items,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        folded_q = fold_vi_ascii(raw_q)
        has_non_latin = bool(_NON_LATIN_SCRIPT_RE.search(raw_q))
        search_langs = tuple(dict.fromkeys((norm_lang, "en", "vi")))
        lang_ph = ",".join("?" for _ in search_langs)
        dom_clause = f" AND domain IN ({','.join('?' for _ in domain_set)})" if domain_set else ""

        candidates: dict[int, tuple[float, str, str]] = {}

        def _record(eid: int, score: float, src: str, snippet: str) -> None:
            prev = candidates.get(eid)
            if prev is None or score < prev[0]:
                candidates[eid] = (score, src, snippet)

        if has_non_latin or norm_lang in NON_SPACE_LOCALES:
            tri_q = _fts_trigram_query(raw_q)
            if tri_q and _table_exists(conn, "catalog_fts_trigram"):
                tri_sql = (
                    "SELECT entity_id, lang, name, riddle_text, bm25(catalog_fts_trigram, 10.0, 2.0) AS rnk "
                    "FROM catalog_fts_trigram WHERE catalog_fts_trigram MATCH ?"
                    f"{dom_clause} ORDER BY rnk LIMIT 180"
                )
                for row in conn.execute(tri_sql, [tri_q, *domain_set]):
                    eid = int(row["entity_id"])
                    nm = str(row["name"] or "")
                    rd = str(row["riddle_text"] or "")
                    rlang = str(row["lang"] or "")
                    lang_bonus = -5.0 if rlang == norm_lang else 0.0
                    if raw_q == nm:
                        _record(eid, -100.0 + lang_bonus, "name", nm)
                    elif raw_q in nm:
                        _record(eid, -50.0 + lang_bonus + float(row["rnk"]), "name", nm)
                    elif raw_q in rd:
                        _record(eid, -10.0 + lang_bonus + float(row["rnk"]), "riddle", rd[:140])
                    else:
                        _record(eid, float(row["rnk"]) + lang_bonus, "name", nm)
            elif len(raw_q) < 3:
                like_pat = f"%{raw_q}%"
                like_dom = f" AND e.domain IN ({','.join('?' for _ in domain_set)})" if domain_set else ""
                for row in conn.execute(
                    f"""SELECT i.entity_id, i.lang, i.name
                        FROM entity_i18n i
                        JOIN catalog_entities e ON e.id = i.entity_id AND e.active = 1
                        WHERE i.name LIKE ?{like_dom}
                        LIMIT 120""",
                    [like_pat, *domain_set],
                ):
                    eid = int(row["entity_id"])
                    nm = str(row["name"])
                    bonus = -5.0 if str(row["lang"]) == norm_lang else 0.0
                    sc = (-100.0 if nm == raw_q else (-60.0 if nm.startswith(raw_q) else -30.0)) + bonus
                    _record(eid, sc, "name", nm)

        if _table_exists(conn, "catalog_fts"):
            fts_q_orig = _fts_prefix_query(raw_q)
            fts_q_ascii = _fts_prefix_query(folded_q) if folded_q and folded_q != raw_q.casefold() else ""
            fts_queries = tuple(dict.fromkeys(q for q in (fts_q_orig, fts_q_ascii) if q))
            for fq in fts_queries:
                sql = (
                    "SELECT entity_id, lang, name, name_ascii, aliases, tags_text, riddle_text, "
                    "bm25(catalog_fts, 12.0, 10.0, 6.0, 3.0, 2.0) AS rnk "
                    f"FROM catalog_fts WHERE catalog_fts MATCH ? AND lang IN ({lang_ph}){dom_clause} "
                    "ORDER BY rnk LIMIT 180"
                )
                for row in conn.execute(sql, [fq, *search_langs, *domain_set]):
                    eid = int(row["entity_id"])
                    nm = str(row["name"] or "")
                    nm_a = str(row["name_ascii"] or "")
                    al = str(row["aliases"] or "")
                    rd = str(row["riddle_text"] or "")
                    rlang = str(row["lang"] or "")
                    lang_bonus = -4.0 if rlang == norm_lang else 0.0
                    rnk = float(row["rnk"])

                    if raw_q.casefold() == nm.casefold() or (folded_q and folded_q == nm_a):
                        _record(eid, -100.0 + lang_bonus, "name", nm)
                    elif nm.casefold().startswith(raw_q.casefold()) or (folded_q and nm_a.startswith(folded_q)):
                        _record(eid, -65.0 + lang_bonus + rnk * 0.1, "name", nm)
                    elif raw_q.casefold() in nm.casefold() or (folded_q and folded_q in nm_a):
                        _record(eid, -40.0 + lang_bonus + rnk * 0.1, "name", nm)
                    elif raw_q.casefold() in al.casefold():
                        _record(eid, -25.0 + lang_bonus + rnk * 0.1, "alias", al[:100])
                    elif rd and (raw_q.casefold() in rd.casefold() or (folded_q and folded_q in rd.casefold())):
                        _record(eid, -12.0 + lang_bonus + rnk * 0.1, "riddle", rd[:140])
                    else:
                        _record(eid, rnk + lang_bonus, "tags", nm)

        if not candidates and _table_exists(conn, "catalog_fts"):
            fq = _fts_prefix_query(raw_q) or _fts_prefix_query(folded_q)
            if fq:
                sql = (
                    "SELECT entity_id, lang, name, riddle_text, "
                    "bm25(catalog_fts, 12.0, 10.0, 6.0, 3.0, 2.0) AS rnk "
                    f"FROM catalog_fts WHERE catalog_fts MATCH ?{dom_clause} ORDER BY rnk LIMIT 100"
                )
                for row in conn.execute(sql, [fq, *domain_set]):
                    eid = int(row["entity_id"])
                    nm = str(row["name"] or "")
                    rd = str(row["riddle_text"] or "")
                    src = "riddle" if (rd and raw_q.casefold() in rd.casefold()) else "name"
                    _record(eid, float(row["rnk"]), src, rd[:140] if src == "riddle" else nm)

        ordered_eids = [eid for eid, _meta in sorted(candidates.items(), key=lambda kv: (kv[1][0], kv[0]))]
        total = len(ordered_eids)
        page_eids = ordered_eids[off : off + lim]
        if not page_eids:
            return {
                "query": raw_q,
                "lang": norm_lang,
                "total": total,
                "items": [],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        ph = ",".join("?" for _ in page_eids)
        ent_rows = {
            int(r["id"]): r
            for r in conn.execute(
                f"""SELECT id, canonical_id, canonical_name, domain, entity_kind,
                           sell_value, game_item_id, rarity, quality_label
                    FROM catalog_entities WHERE id IN ({ph}) AND active = 1""",
                page_eids,
            )
        }
        loc_names = _entity_i18n_name_map(conn, page_eids, norm_lang)

        items: list[dict[str, Any]] = []
        for eid in page_eids:
            r = ent_rows.get(eid)
            if r is None:
                continue
            _score, src, snippet = candidates[eid]
            cid = str(r["canonical_id"])
            dom = str(r["domain"])
            loc_name = loc_names.get(eid) or str(r["canonical_name"])
            items.append({
                "entity_id": eid,
                "canonical_id": cid,
                "name": loc_name,
                "domain": dom,
                "entity_kind": str(r["entity_kind"]),
                "sell_value": r["sell_value"],
                "game_item_id": r["game_item_id"],
                "rarity": r["rarity"],
                "quality_label": r["quality_label"],
                "icon_path": _resolve_icon_rel(cid, dom, r["game_item_id"], portrait_map),
                "match_source": src,
                "match_snippet": snippet,
            })

        return {
            "query": raw_q,
            "lang": norm_lang,
            "total": total,
            "items": items,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }


def search_gallery_riddles(
    query: str,
    *,
    lang: str = DEFAULT_LANGUAGE,
    limit: int = 20,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Search all 303 Omni-Gallery difficult riddles in ANY of the 15 languages in <5ms."""
    t0 = time.perf_counter()
    norm_lang = normalize_language(lang)
    raw_q = " ".join(str(query or "").strip().split())
    lim = max(1, min(100, int(limit)))

    with _open_catalog_ro(db_path, data_dir) as conn:
        if not _table_exists(conn, "gallery_riddles"):
            return {"query": raw_q, "lang": norm_lang, "total": 0, "items": [], "elapsed_ms": 0.0}

        matched_eids: list[int] = []
        seen: set[int] = set()

        if not raw_q:
            for r in conn.execute("SELECT entity_id FROM gallery_riddles ORDER BY creature_id LIMIT ?", (lim,)):
                matched_eids.append(int(r["entity_id"]))
        else:
            folded_q = fold_vi_ascii(raw_q)
            has_non_latin = bool(_NON_LATIN_SCRIPT_RE.search(raw_q))

            if (has_non_latin or norm_lang in NON_SPACE_LOCALES) and _table_exists(conn, "catalog_fts_trigram"):
                tri_q = _fts_trigram_query(raw_q)
                if tri_q:
                    for r in conn.execute(
                        "SELECT entity_id FROM catalog_fts_trigram "
                        "WHERE catalog_fts_trigram MATCH ? AND riddle_text != '' "
                        "ORDER BY bm25(catalog_fts_trigram, 1.0, 10.0) LIMIT 100",
                        (f"riddle_text:{tri_q}",),
                    ):
                        eid = int(r["entity_id"])
                        if eid not in seen:
                            seen.add(eid)
                            matched_eids.append(eid)

            if _table_exists(conn, "catalog_fts"):
                for fq in tuple(dict.fromkeys(q for q in (_fts_prefix_query(raw_q), _fts_prefix_query(folded_q)) if q)):
                    for r in conn.execute(
                        "SELECT entity_id FROM catalog_fts "
                        "WHERE catalog_fts MATCH ? AND riddle_text != '' "
                        "ORDER BY bm25(catalog_fts, 1.0, 1.0, 1.0, 1.0, 15.0) LIMIT 100",
                        (f"riddle_text:{fq}",),
                    ):
                        eid = int(r["entity_id"])
                        if eid not in seen:
                            seen.add(eid)
                            matched_eids.append(eid)

            if not matched_eids:
                like_pat = f"%{raw_q}%"
                for r in conn.execute(
                    "SELECT entity_id FROM gallery_riddles WHERE riddle_i18n_json LIKE ? LIMIT 60",
                    (like_pat,),
                ):
                    eid = int(r["entity_id"])
                    if eid not in seen:
                        seen.add(eid)
                        matched_eids.append(eid)

        total = len(matched_eids)
        page_eids = matched_eids[:lim]
        if not page_eids:
            return {
                "query": raw_q,
                "lang": norm_lang,
                "total": 0,
                "items": [],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            }

        ph = ",".join("?" for _ in page_eids)
        loc_names = _entity_i18n_name_map(conn, page_eids, norm_lang)
        rows_by_eid = {
            int(r["entity_id"]): r
            for r in conn.execute(
                f"""SELECT gr.creature_id, gr.entity_id, gr.entity_canonical_id, gr.domain,
                           gr.riddle_vi, gr.riddle_en, gr.riddle_i18n_json,
                           e.canonical_name, e.habitat, e.season, e.weather, e.sell_value,
                           gd.donate_type_id, gdc.name_i18n_json AS cat_i18n_json
                    FROM gallery_riddles gr
                    JOIN catalog_entities e ON e.id = gr.entity_id
                    LEFT JOIN gallery_donations gd ON gd.game_item_id = gr.creature_id
                    LEFT JOIN gallery_donate_categories gdc ON gdc.donate_type_id = gd.donate_type_id
                    WHERE gr.entity_id IN ({ph})""",
                page_eids,
            )
        }

        items: list[dict[str, Any]] = []
        for eid in page_eids:
            r = rows_by_eid.get(eid)
            if r is None:
                continue
            r_map = _parse_json_safe(r["riddle_i18n_json"], {})
            c_map = _parse_json_safe(r["cat_i18n_json"], {})
            items.append({
                "creature_id": int(r["creature_id"]),
                "entity_id": eid,
                "canonical_id": str(r["entity_canonical_id"]),
                "name": loc_names.get(eid) or str(r["canonical_name"]),
                "domain": str(r["domain"]),
                "riddle_text": _pick_i18n(r_map, norm_lang, str(r["riddle_en"])),
                "donate_type_id": r["donate_type_id"],
                "donate_category": _pick_i18n(c_map, norm_lang, ""),
                "habitat": r["habitat"],
                "season": r["season"],
                "weather": r["weather"],
                "sell_value": r["sell_value"],
            })

        return {
            "query": raw_q,
            "lang": norm_lang,
            "total": total,
            "items": items,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }


def _entity_matches_domain_filter(ent_row: sqlite3.Row, target_domain: str, target_filter: str | None) -> bool:
    dom = str(ent_row["domain"] or "")
    cid = str(ent_row["canonical_id"] or "")
    slug = cid.rsplit(":", 1)[-1].casefold() if ":" in cid else ""
    hab = fold_vi_ascii(ent_row["habitat"])
    cat = fold_vi_ascii(ent_row["category"])
    name_f = fold_vi_ascii(ent_row["canonical_name"])
    flt = str(target_filter or "any").split(":", 1)[0]

    if dom != target_domain:
        if target_domain == "fruits" and dom == "crops" and slug in _FRUIT_CROP_SLUGS:
            return True
        if flt == "fruit_or_flower" and dom == "flowers":
            return True
        return False

    if flt in ("any", "", "any_veg_or_meat", "any_veg_or_meat_high", "any_veg_or_meat_special", "fruit_or_flower"):
        return True
    if dom == "fish":
        if flt == "freshwater":
            return any(k in hab for k in ("song", "ho", "suoi", "dam", "ao", "river", "lake"))
        if flt == "sea":
            return any(k in hab for k in ("bien", "dai duong", "vinh", "sea", "ocean"))
        return True
    if dom == "shore_creatures":
        if flt == "crab":
            return "cua" in name_f or "crab" in slug
        if flt == "lobster":
            return "tom hum" in name_f or "lobster" in slug
        if flt == "shrimp":
            return "tom" in name_f or "shrimp" in slug
        if flt == "urchin":
            return "nhum" in name_f or "urchin" in slug
        if flt == "shellfish":
            return any(k in name_f for k in ("so", "oc", "ngao", "hau", "trai", "diep"))
        return True
    if dom == "crops":
        if flt == "grain":
            return slug in _GRAIN_SLUGS
        if flt.startswith("vegetable"):
            return slug in _VEGETABLE_SLUGS
        return True
    if dom == "materials" and flt == "mushroom":
        return "nam" in name_f or "mushroom" in slug or "nam" in cat
    return True


def get_entity_cross_links(
    canonical_id: str,
    *,
    lang: str = DEFAULT_LANGUAGE,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Return full 2-way catalog graph for one ``canonical_id``."""
    norm_lang = normalize_language(lang)
    with _open_catalog_ro(db_path, data_dir) as conn:
        ent = conn.execute(
            "SELECT * FROM catalog_entities WHERE canonical_id = ? LIMIT 1",
            (str(canonical_id),),
        ).fetchone()
        if ent is None:
            return None
        eid = int(ent["id"])
        dom = str(ent["domain"] or "")
        gid = int(ent["game_item_id"]) if ent["game_item_id"] is not None else None
        loc_map = _entity_i18n_name_map(conn, [eid], norm_lang)
        loc_name = loc_map.get(eid) or str(ent["canonical_name"])

        portrait_map = {
            str(r["canonical_id"]): str(r["portrait_icon"])
            for r in conn.execute("SELECT canonical_id, portrait_icon FROM neighbor_profiles WHERE canonical_id = ?", (canonical_id,))
        } if _table_exists(conn, "neighbor_profiles") else {}

        entity_info = {
            "entity_id": eid,
            "canonical_id": str(ent["canonical_id"]),
            "name": loc_name,
            "domain": dom,
            "entity_kind": str(ent["entity_kind"] or ""),
            "game_item_id": gid,
            "sell_value": ent["sell_value"],
            "buy_value": ent["buy_value"],
            "habitat": ent["habitat"],
            "season": ent["season"],
            "weather": ent["weather"],
            "server_time_start": ent["server_time_start"],
            "server_time_end": ent["server_time_end"],
            "rarity": ent["rarity"],
            "quality_label": ent["quality_label"],
            "tier_color": ent["tier_color"],
            "item_color": ent["item_color"],
            "shadow_size": ent["shadow_size"],
            "icon_path": _resolve_icon_rel(str(ent["canonical_id"]), dom, gid, portrait_map),
        }

        cooking_recipes: list[dict[str, Any]] = []
        if _table_exists(conn, "recipe_ingredient_links"):
            seen_rec: set[str] = set()
            for r in conn.execute(
                """SELECT rl.recipe_canonical_id, rl.ingredient_name, rl.quantity, rl.match_type,
                          rl.target_domain, rl.target_filter,
                          ce.id AS rec_eid, ce.canonical_name AS rec_name_vi, ce.sell_value AS rec_sell
                   FROM recipe_ingredient_links rl
                   LEFT JOIN catalog_entities ce ON ce.canonical_id = rl.recipe_canonical_id
                   WHERE rl.target_canonical_id = ?
                      OR (rl.match_type = 'domain_tag' AND rl.target_domain IN (?, 'fruits'))""",
                (canonical_id, dom),
            ):
                if r["match_type"] == "domain_tag":
                    if not _entity_matches_domain_filter(ent, str(r["target_domain"] or ""), r["target_filter"]):
                        continue
                rcid = str(r["recipe_canonical_id"])
                if rcid in seen_rec:
                    continue
                seen_rec.add(rcid)
                rec_name = str(r["rec_name_vi"] or rcid)
                if r["rec_eid"] is not None:
                    rec_name = _entity_i18n_name_map(conn, [int(r["rec_eid"])], norm_lang).get(int(r["rec_eid"]), rec_name)
                cooking_recipes.append({
                    "recipe_canonical_id": rcid,
                    "name": rec_name,
                    "ingredient_label": str(r["ingredient_name"]),
                    "quantity": float(r["quantity"]),
                    "match_type": str(r["match_type"]),
                    "sell_value": r["rec_sell"],
                })

        miracle_feast: list[dict[str, Any]] = []
        if _table_exists(conn, "cook_ultimate_dishes") and (gid is not None or dom == "recipes"):
            for r in conn.execute(
                "SELECT dish_item_id, dish_canonical_id, dish_tag, chef_level, prob_curve "
                "FROM cook_ultimate_dishes WHERE dish_canonical_id = ? OR dish_item_id = ? ORDER BY chef_level",
                (canonical_id, gid if gid is not None else -1),
            ):
                miracle_feast.append(dict(r))

        crafting_as_material: list[dict[str, Any]] = []
        crafting_as_output: list[dict[str, Any]] = []
        if _table_exists(conn, "catalog_crafting_recipes") and _table_exists(conn, "catalog_crafting_ingredients"):
            for r in conn.execute(
                """SELECT cr.id AS craft_id, cr.output_entity_id, cr.output_canonical_id AS out_cid,
                          cr.output_name_vi AS out_name, ci.quantity
                   FROM catalog_crafting_ingredients ci
                   JOIN catalog_crafting_recipes cr ON cr.id = ci.crafting_recipe_id
                   WHERE ci.material_entity_id = ? OR ci.material_canonical_id = ?""",
                (eid, canonical_id),
            ):
                out_name = str(r["out_name"] or "")
                if r["output_entity_id"] is not None:
                    out_name = _entity_i18n_name_map(conn, [int(r["output_entity_id"])], norm_lang).get(
                        int(r["output_entity_id"]), out_name,
                    )
                crafting_as_material.append({
                    "output_canonical_id": r["out_cid"],
                    "name": out_name,
                    "material_qty": int(r["quantity"] or 1),
                })

            for r in conn.execute(
                """SELECT ci.material_entity_id, ci.material_canonical_id AS mat_cid,
                          ci.material_name_vi, ci.material_name_en, ci.quantity
                   FROM catalog_crafting_recipes cr
                   JOIN catalog_crafting_ingredients ci ON ci.crafting_recipe_id = cr.id
                   WHERE cr.output_entity_id = ? OR cr.output_canonical_id = ?
                      OR (cr.diy_game_item_id IS NOT NULL AND cr.diy_game_item_id = ?)""",
                (eid, canonical_id, gid if gid is not None else -1),
            ):
                mat_name = str(r["material_name_en"] if norm_lang == "en" else (r["material_name_vi"] or r["material_name_en"] or ""))
                if r["material_entity_id"] is not None:
                    mat_name = _entity_i18n_name_map(conn, [int(r["material_entity_id"])], norm_lang).get(
                        int(r["material_entity_id"]), mat_name,
                    )
                crafting_as_output.append({
                    "material_canonical_id": r["mat_cid"],
                    "name": mat_name,
                    "quantity": int(r["quantity"] or 1),
                })

        flower_breeding: list[dict[str, Any]] = []
        flower_hair_dyes: list[dict[str, Any]] = []
        if dom == "flowers":
            if _table_exists(conn, "catalog_flower_breeding"):
                for r in conn.execute(
                    "SELECT * FROM catalog_flower_breeding WHERE child_entity_id = ? OR parent_a_entity_id = ? OR parent_b_entity_id = ?",
                    (eid, eid, eid),
                ):
                    flower_breeding.append(dict(r))
            if _table_exists(conn, "catalog_flower_hair_dyes") and ent["item_color"]:
                col_str = str(ent["item_color"]).strip()
                for r in conn.execute(
                    "SELECT * FROM catalog_flower_hair_dyes WHERE flower_color_a_vi = ? OR flower_color_b_vi = ?",
                    (col_str, col_str),
                ):
                    flower_hair_dyes.append(dict(r))

        tree_drops: list[dict[str, Any]] = []
        if _table_exists(conn, "catalog_tree_drops"):
            for r in conn.execute(
                "SELECT * FROM catalog_tree_drops WHERE tree_entity_id = ? OR drop_entity_id = ?",
                (eid, eid),
            ):
                tree_drops.append(dict(r))

        gallery_info: dict[str, Any] | None = None
        if gid is not None and _table_exists(conn, "gallery_donations"):
            gd = conn.execute(
                """SELECT gd.donate_type_id, gd.donate_count, gd.coupon_count,
                          gdc.gallery_id, gdc.name_i18n_json AS cat_i18n,
                          gh.name_i18n_json AS hall_i18n
                   FROM gallery_donations gd
                   LEFT JOIN gallery_donate_categories gdc ON gdc.donate_type_id = gd.donate_type_id
                   LEFT JOIN gallery_halls gh ON gh.gallery_id = gdc.gallery_id
                   WHERE gd.game_item_id = ?""",
                (gid,),
            ).fetchone()
            gr = conn.execute(
                "SELECT riddle_vi, riddle_en, riddle_i18n_json FROM gallery_riddles WHERE creature_id = ?",
                (gid,),
            ).fetchone() if _table_exists(conn, "gallery_riddles") else None
            if gd is not None or gr is not None:
                gallery_info = {
                    "donate_type_id": gd["donate_type_id"] if gd else None,
                    "donate_category": _pick_i18n(_parse_json_safe(gd["cat_i18n"], {}), norm_lang) if gd else None,
                    "hall_id": gd["gallery_id"] if gd else None,
                    "hall_name": _pick_i18n(_parse_json_safe(gd["hall_i18n"], {}), norm_lang) if gd else None,
                    "donate_count": gd["donate_count"] if gd else None,
                    "coupon_count": gd["coupon_count"] if gd else None,
                    "riddle_text": (
                        _pick_i18n(_parse_json_safe(gr["riddle_i18n_json"], {}), norm_lang, str(gr["riddle_en"]))
                        if gr is not None else None
                    ),
                }

        neighbor_prefs: list[dict[str, Any]] = []
        if _table_exists(conn, "neighbor_preferences") and _table_exists(conn, "neighbor_profiles"):
            for r in conn.execute(
                """SELECT np.npc_id, np.neighbor_key, np.canonical_id AS npc_cid, np.entity_id AS npc_eid,
                          np.portrait_icon, pref.emotion, pref.style
                   FROM neighbor_preferences pref
                   JOIN neighbor_profiles np ON np.npc_id = pref.npc_id
                   WHERE pref.entity_canonical_id = ? OR (pref.game_item_id IS NOT NULL AND pref.game_item_id = ?)
                   ORDER BY CASE pref.emotion WHEN 'love' THEN 1 WHEN 'like' THEN 2 ELSE 3 END, np.npc_id""",
                (canonical_id, gid if gid is not None else -1),
            ):
                npc_nm = _entity_i18n_name_map(conn, [int(r["npc_eid"])], norm_lang).get(
                    int(r["npc_eid"]), str(r["neighbor_key"]).title(),
                )
                neighbor_prefs.append({
                    "npc_id": int(r["npc_id"]),
                    "neighbor_key": str(r["neighbor_key"]),
                    "name": npc_nm,
                    "emotion": str(r["emotion"]),
                    "portrait_icon": str(r["portrait_icon"]),
                })

        return {
            "entity": entity_info,
            "cooking_recipes": cooking_recipes,
            "miracle_feast": miracle_feast,
            "crafting_as_material": crafting_as_material,
            "crafting_as_output": crafting_as_output,
            "flower_breeding": flower_breeding,
            "flower_hair_dyes": flower_hair_dyes,
            "tree_drops": tree_drops,
            "gallery": gallery_info,
            "neighbors": neighbor_prefs,
        }


def get_uid_collection_status(
    uid: str | None,
    history_db_path: str | Path,
    *,
    canonical_ids: Sequence[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Aggregate accepted live events per ``canonical_id`` for one UID in <5ms."""
    path = Path(history_db_path).expanduser().resolve()
    if not path.is_file():
        return {}
    clean_uid = str(uid or "").strip()
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2.0)
    conn.row_factory = sqlite3.Row
    try:
        if not _table_exists(conn, "accepted_events"):
            return {}
        ae_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(accepted_events)")}
        has_ss = _table_exists(conn, "status_sessions") and "status_session_id" in ae_cols
        ss_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(status_sessions)")} if has_ss else set()
        has_ps = _table_exists(conn, "process_sessions") and "session_id" in ae_cols
        ps_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(process_sessions)")} if has_ps else set()

        joins: list[str] = []
        uid_exprs: list[str] = []
        if "uid" in ae_cols:
            uid_exprs.append("ae.uid")
        if has_ss and "uid" in ss_cols:
            joins.append("LEFT JOIN status_sessions ss ON ss.status_session_id = ae.status_session_id")
            uid_exprs.append("ss.uid")
        if has_ps and "uid" in ps_cols:
            joins.append("LEFT JOIN process_sessions ps ON ps.session_id = ae.session_id")
            uid_exprs.append("ps.uid")

        where_parts: list[str] = ["ae.canonical_id IS NOT NULL", "ae.canonical_id != ''"]
        params: list[Any] = []
        if clean_uid and uid_exprs:
            uid_expr = f"COALESCE({', '.join(uid_exprs)})" if len(uid_exprs) > 1 else uid_exprs[0]
            where_parts.append(f"{uid_expr} = ?")
            params.append(clean_uid)
        if canonical_ids:
            cids = tuple(dict.fromkeys(str(c) for c in canonical_ids if c))
            if cids:
                where_parts.append(f"ae.canonical_id IN ({','.join('?' for _ in cids)})")
                params.extend(cids)

        sql = (
            "SELECT ae.canonical_id, COUNT(*) AS cnt, MIN(ae.occurred_at) AS first_seen, "
            "MAX(ae.occurred_at) AS last_seen "
            f"FROM accepted_events ae {' '.join(joins)} "
            f"WHERE {' AND '.join(where_parts)} "
            "GROUP BY ae.canonical_id"
        )
        out: dict[str, dict[str, Any]] = {}
        for row in conn.execute(sql, params):
            out[str(row["canonical_id"])] = {
                "count": int(row["cnt"]),
                "first_seen": str(row["first_seen"]),
                "last_seen": str(row["last_seen"]),
            }
        return out
    finally:
        conn.close()


def list_neighbor_profiles(
    *,
    lang: str = DEFAULT_LANGUAGE,
    include_cbt: bool = False,
    include_island_npcs: bool = True,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Return structured profiles for the verified core Petit Planet characters."""
    norm_lang = normalize_language(lang)
    with _open_catalog_ro(db_path, data_dir) as conn:
        if not _table_exists(conn, "neighbor_profiles"):
            return []
        where: list[str] = []
        if not include_cbt:
            where.append("is_live = 1")
        if not include_island_npcs:
            where.append("role = 'resident'")
        where_sql = f" WHERE {' AND '.join(where)}" if where else ""
        rows = conn.execute(
            f"SELECT * FROM neighbor_profiles{where_sql} ORDER BY CASE role WHEN 'resident' THEN 0 ELSE 1 END, is_live DESC, npc_id"
        ).fetchall()
        loc_names = _entity_i18n_name_map(conn, [int(r["entity_id"]) for r in rows], norm_lang)

        out: list[dict[str, Any]] = []
        for r in rows:
            eid = int(r["entity_id"])
            fp_list = _parse_json_safe(r["favor_planet_i18n_json"], [])
            fp_loc = ", ".join(_pick_i18n(m, norm_lang) for m in fp_list if isinstance(m, Mapping)) if fp_list else None
            out.append({
                "npc_id": int(r["npc_id"]),
                "neighbor_key": str(r["neighbor_key"]),
                "canonical_id": str(r["canonical_id"]),
                "name": loc_names.get(eid) or str(r["neighbor_key"]).title(),
                "role": str(r["role"]),
                "is_live": bool(r["is_live"]),
                "status": str(r["status"]),
                "birth_month": int(r["birth_month"]),
                "birth_day": int(r["birth_day"]),
                "birthday_md": str(r["birthday_md"]),
                "schedule_out": r["schedule_out"],
                "schedule_in": r["schedule_in"],
                "favor_planet": fp_loc,
                "portrait_icon": str(r["portrait_icon"]),
                "prefs_available": bool(r["prefs_available"]),
                "daily_game_key": r["daily_game_key"],
                "daily_game_bond_lv": r["daily_game_bond_lv"],
                "daily_game_limit": int(r["daily_game_limit"]),
            })
        return out


def get_neighbor_detail(
    npc_id: int | str,
    *,
    lang: str = DEFAULT_LANGUAGE,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Return full profile + grouped localized Loves/Likes/Dislikes/Skills + dining rules."""
    norm_lang = normalize_language(lang)
    with _open_catalog_ro(db_path, data_dir) as conn:
        if not _table_exists(conn, "neighbor_profiles"):
            return None
        if isinstance(npc_id, int) or str(npc_id).isdigit():
            row = conn.execute("SELECT * FROM neighbor_profiles WHERE npc_id = ?", (int(npc_id),)).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM neighbor_profiles WHERE neighbor_key = ? OR canonical_id = ?",
                (str(npc_id).casefold(), str(npc_id)),
            ).fetchone()
        if row is None:
            return None

        nid = int(row["npc_id"])
        eid = int(row["entity_id"])
        loc_name = _entity_i18n_name_map(conn, [eid], norm_lang).get(eid) or str(row["neighbor_key"]).title()
        fp_list = _parse_json_safe(row["favor_planet_i18n_json"], [])
        fp_loc = ", ".join(_pick_i18n(m, norm_lang) for m in fp_list if isinstance(m, Mapping)) if fp_list else None

        grouped: dict[str, list[dict[str, Any]]] = {"love": [], "like": [], "dislike": [], "skill": []}
        for pref in conn.execute(
            "SELECT * FROM neighbor_preferences WHERE npc_id = ? ORDER BY order_index, id",
            (nid,),
        ):
            emo = str(pref["emotion"])
            p_map = _parse_json_safe(pref["label_i18n_json"], {})
            lbl = _pick_i18n(p_map, norm_lang, str(pref["label_en"] or pref["label_vi"] or pref["label_key"]))
            grouped.setdefault(emo, []).append({
                "source_table": str(pref["source_table"]),
                "style": int(pref["style"]),
                "game_item_id": pref["game_item_id"],
                "entity_canonical_id": pref["entity_canonical_id"],
                "label_key": str(pref["label_key"]),
                "label": lbl,
            })

        dine_rules = [
            {
                "party_id": int(dr["party_id"]),
                "tier_key": str(dr["tier_key"]),
                "min_npc": int(dr["min_npc"]),
                "max_npc": int(dr["max_npc"]),
                "min_food": int(dr["min_food"]),
                "max_food": int(dr["max_food"]),
                "min_bond_lv": int(dr["min_bond_lv"]),
                "weekly_limit": int(dr["weekly_limit"]),
                "stamina_bonus": int(dr["stamina_bonus"]),
                "cookstar_rules": _parse_json_safe(dr["cookstar_rules_json"], []),
                "affinity_tiers": _parse_json_safe(dr["affinity_tiers_json"], []),
            }
            for dr in conn.execute("SELECT * FROM dine_together_rules ORDER BY party_id")
        ] if _table_exists(conn, "dine_together_rules") else []

        favor_rules = [
            {
                "id": int(fr["id"]),
                "tag_type": _pick_i18n(_parse_json_safe(fr["tag_i18n_json"], {}), norm_lang, str(fr["tag_type"])),
                "rank": int(fr["rank"]),
                "favor": int(fr["favor"]),
            }
            for fr in conn.execute("SELECT * FROM item_favor_rules ORDER BY id")
        ] if _table_exists(conn, "item_favor_rules") else []

        return {
            "profile": {
                "npc_id": nid,
                "neighbor_key": str(row["neighbor_key"]),
                "canonical_id": str(row["canonical_id"]),
                "name": loc_name,
                "role": str(row["role"]),
                "is_live": bool(row["is_live"]),
                "status": str(row["status"]),
                "birth_month": int(row["birth_month"]),
                "birth_day": int(row["birth_day"]),
                "birthday_md": str(row["birthday_md"]),
                "schedule_out": row["schedule_out"],
                "schedule_in": row["schedule_in"],
                "favor_planet": fp_loc,
                "portrait_icon": str(row["portrait_icon"]),
                "prefs_available": bool(row["prefs_available"]),
                "daily_game_key": row["daily_game_key"],
                "daily_game_bond_lv": row["daily_game_bond_lv"],
                "daily_game_limit": int(row["daily_game_limit"]),
            },
            "loves": grouped["love"],
            "likes": grouped["like"],
            "dislikes": grouped["dislike"],
            "skills": grouped["skill"],
            "dine_together_rules": dine_rules,
            "item_favor_rules": favor_rules,
        }


def suggest_cheapest_stamina_meal(
    npc_ids: Sequence[int | str],
    *,
    lang: str = DEFAULT_LANGUAGE,
    party_tier: str = "small",
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Pick the cheapest verified dishes avoiding ALL dislikes of selected Neighbors for +50 Stamina."""
    norm_lang = normalize_language(lang)
    with _open_catalog_ro(db_path, data_dir) as conn:
        resolved_npcs: list[int] = []
        for raw_id in npc_ids:
            if isinstance(raw_id, int) or str(raw_id).isdigit():
                resolved_npcs.append(int(raw_id))
            else:
                r = conn.execute(
                    "SELECT npc_id FROM neighbor_profiles WHERE neighbor_key = ?",
                    (str(raw_id).casefold(),),
                ).fetchone()
                if r is not None:
                    resolved_npcs.append(int(r["npc_id"]))

        rule_row = conn.execute(
            "SELECT * FROM dine_together_rules WHERE tier_key = ? LIMIT 1",
            (str(party_tier or "small").casefold(),),
        ).fetchone() if _table_exists(conn, "dine_together_rules") else None
        dish_count = int(rule_row["min_food"]) if rule_row is not None else 3
        stamina_bonus = int(rule_row["stamina_bonus"]) if rule_row is not None else 50

        disliked_cids: set[str] = set()
        disliked_gids: set[int] = set()
        disliked_terms: set[str] = set()
        loved_cids: set[str] = set()
        loved_gids: set[int] = set()
        liked_terms: set[str] = set()

        if resolved_npcs and _table_exists(conn, "neighbor_preferences"):
            ph = ",".join("?" for _ in resolved_npcs)
            for p in conn.execute(
                f"SELECT emotion, game_item_id, entity_canonical_id, label_vi, label_en "
                f"FROM neighbor_preferences WHERE npc_id IN ({ph}) AND emotion IN ('love', 'like', 'dislike')",
                resolved_npcs,
            ):
                emo = str(p["emotion"])
                cid = str(p["entity_canonical_id"] or "")
                gid = int(p["game_item_id"]) if p["game_item_id"] is not None else None
                terms = {fold_vi_ascii(p["label_vi"]), fold_vi_ascii(p["label_en"])} - {""}
                if emo == "dislike":
                    if cid:
                        disliked_cids.add(cid)
                    if gid is not None:
                        disliked_gids.add(gid)
                    disliked_terms.update(terms)
                elif emo == "love":
                    if cid:
                        loved_cids.add(cid)
                    if gid is not None:
                        loved_gids.add(gid)
                elif emo == "like":
                    liked_terms.update(terms)

        rec_rows = conn.execute(
            """SELECT id, canonical_id, canonical_name, game_item_id, sell_value, category
               FROM catalog_entities
               WHERE domain = 'recipes' AND active = 1 AND sell_value IS NOT NULL AND sell_value > 0
               ORDER BY sell_value ASC, id ASC"""
        ).fetchall()
        loc_names = _entity_i18n_name_map(conn, [int(r["id"]) for r in rec_rows], norm_lang)

        ing_by_rec: dict[str, list[str]] = {}
        if _table_exists(conn, "recipe_ingredient_links"):
            for r in conn.execute("SELECT recipe_canonical_id, ingredient_name FROM recipe_ingredient_links"):
                ing_by_rec.setdefault(str(r["recipe_canonical_id"]), []).append(str(r["ingredient_name"]))

        candidates: list[dict[str, Any]] = []
        for r in rec_rows:
            cid = str(r["canonical_id"])
            gid = int(r["game_item_id"]) if r["game_item_id"] is not None else None
            if cid in disliked_cids or (gid is not None and gid in disliked_gids):
                continue
            ings = ing_by_rec.get(cid, [])
            search_blob = fold_vi_ascii(
                " ".join([str(r["canonical_name"]), str(r["category"] or ""), *ings])
            )
            if any(dt and dt in search_blob for dt in disliked_terms):
                continue

            is_loved = (cid in loved_cids) or (gid is not None and gid in loved_gids)
            like_hits = sum(1 for lt in liked_terms if lt and lt in search_blob)
            sell_val = float(r["sell_value"] or 10.0)
            candidates.append({
                "canonical_id": cid,
                "game_item_id": gid,
                "name": loc_names.get(int(r["id"])) or str(r["canonical_name"]),
                "sell_value": sell_val,
                "ingredients": ings,
                "is_loved": is_loved,
                "like_hits": like_hits,
                "_sort_key": (sell_val, 0 if is_loved else 1, -like_hits, cid),
            })

        candidates.sort(key=lambda item: item["_sort_key"])
        chosen = candidates[:dish_count]
        for item in chosen:
            item.pop("_sort_key", None)

        return {
            "party_tier": str(party_tier or "small").casefold(),
            "npc_ids": resolved_npcs,
            "stamina_bonus": stamina_bonus,
            "dish_count_required": dish_count,
            "estimated_total_sell_value": round(sum(float(d["sell_value"]) for d in chosen), 2),
            "disliked_filtered_count": len(disliked_cids) + len(disliked_gids) + len(disliked_terms),
            "dishes": chosen,
        }


def get_market_schedule(
    server: str = DEFAULT_SERVER_REGION,
    *,
    now: datetime | None = None,
    lookahead_weeks: int = 3,
    lang: str = DEFAULT_LANGUAGE,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Return the active Greenmarket cycle + ``lookahead_weeks`` upcoming cycles."""
    region = normalize_server_region(server)
    norm_lang = normalize_language(lang)
    now_utc = (now.astimezone(timezone.utc) if (now and now.tzinfo) else (now.replace(tzinfo=timezone.utc) if now else datetime.now(timezone.utc)))
    tz = server_timezone_for_region(region)
    now_local = now_utc.astimezone(tz)
    now_local_str = now_local.strftime("%Y-%m-%d %H:%M:%S")
    la = max(0, min(20, int(lookahead_weeks)))

    with _open_catalog_ro(db_path, data_dir) as conn:
        if not _table_exists(conn, "market_cycles"):
            return {"server": region, "current_cycle": None, "upcoming_cycles": []}

        cur_row = conn.execute(
            "SELECT * FROM market_cycles WHERE start_ts <= ? AND end_ts >= ? ORDER BY cycle_id LIMIT 1",
            (now_local_str, now_local_str),
        ).fetchone()
        if cur_row is not None:
            up_rows = conn.execute(
                "SELECT * FROM market_cycles WHERE cycle_id > ? ORDER BY cycle_id LIMIT ?",
                (int(cur_row["cycle_id"]), la),
            ).fetchall()
        else:
            up_rows = conn.execute(
                "SELECT * FROM market_cycles WHERE start_ts > ? ORDER BY cycle_id LIMIT ?",
                (now_local_str, la),
            ).fetchall()

        all_rows = ([cur_row] if cur_row is not None else []) + list(up_rows)
        crop_cids: set[str] = set()
        for r in all_rows:
            crop_cids.update(_parse_json_safe(r["crop_canonical_ids_json"], []))
            crop_cids.update(_parse_json_safe(r["alt_crop_canonical_ids_json"], []) or [])
        cid_to_name: dict[str, str] = {}
        if crop_cids:
            ph = ",".join("?" for _ in crop_cids)
            for er in conn.execute(
                f"""SELECT e.canonical_id, COALESCE(i.name, e.canonical_name) AS loc_name
                    FROM catalog_entities e
                    LEFT JOIN entity_i18n i ON i.entity_id = e.id AND i.lang = ?
                    WHERE e.canonical_id IN ({ph})""",
                [norm_lang, *crop_cids],
            ):
                cid_to_name[str(er["canonical_id"])] = str(er["loc_name"])

        def _fmt_cycle(r: sqlite3.Row | None) -> dict[str, Any] | None:
            if r is None:
                return None
            cids = _parse_json_safe(r["crop_canonical_ids_json"], [])
            gids = _parse_json_safe(r["crop_ids_json"], [])
            end_dt = datetime.strptime(str(r["end_ts"]), "%Y-%m-%d %H:%M:%S").replace(tzinfo=tz)
            sec_left = max(0, int((end_dt - now_local).total_seconds()))
            return {
                "cycle_id": int(r["cycle_id"]),
                "start_ts": str(r["start_ts"]),
                "end_ts": str(r["end_ts"]),
                "is_deterministic": bool(r["is_deterministic"]),
                "rollover_weekday": str(r["rollover_weekday"]),
                "seconds_until_end": sec_left,
                "crops": [
                    {
                        "game_item_id": int(g),
                        "canonical_id": str(c),
                        "name": cid_to_name.get(str(c), str(c)),
                    }
                    for g, c in zip(gids, cids)
                ],
            }

        return {
            "server": region,
            "lang": norm_lang,
            "local_time": now_local_str,
            "current_slot": current_greenmarket_slot(region, now_utc),
            "seconds_to_price_shift": seconds_until_greenmarket_shift(region, now_utc),
            "daily_total_cap": 200,
            "non_up_discount": 0.5,
            "current_cycle": _fmt_cycle(cur_row),
            "upcoming_cycles": [_fmt_cycle(r) for r in up_rows],
        }


def evaluate_market_price(
    crop_canonical_id: str,
    tier: str | int,
    price: int | float,
    qty: int = 1,
    *,
    in_up_week: bool = True,
    db_path: str | Path | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Evaluate a Greenmarket crop price against official ``pricemin..pricemax`` ranges."""
    obs_price = float(price)
    quantity = max(1, int(qty))
    with _open_catalog_ro(db_path, data_dir) as conn:
        if not _table_exists(conn, "market_price_ranges"):
            raise ValueError("market_price_ranges table not available in catalog")

        row = None
        if isinstance(tier, int) or str(tier).isdigit():
            row = conn.execute(
                "SELECT * FROM market_price_ranges WHERE (parent_crop_canonical_id = ? OR entity_canonical_id = ?) AND tier_index = ? LIMIT 1",
                (crop_canonical_id, crop_canonical_id, int(tier)),
            ).fetchone()
        else:
            t_norm = str(tier or "normal").strip().casefold()
            row = conn.execute(
                "SELECT * FROM market_price_ranges WHERE (parent_crop_canonical_id = ? OR entity_canonical_id = ?) AND tier_key = ? LIMIT 1",
                (crop_canonical_id, crop_canonical_id, t_norm),
            ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM market_price_ranges WHERE entity_canonical_id = ? LIMIT 1",
                (crop_canonical_id,),
            ).fetchone()
        if row is None:
            raise KeyError(f"Unknown market crop/tier: {crop_canonical_id!r} / {tier!r}")

        pmin = int(row["pricemin"])
        pmax = int(row["pricemax"])
        non_up_disc = float(row["non_up_discount"] or 0.5)
        out_of_range = False
        range_status = "valid"
        if obs_price < pmin:
            out_of_range = True
            range_status = "below_min"
        elif obs_price > pmax:
            out_of_range = True
            range_status = "above_max"

        pct_of_max = round((obs_price / pmax) * 100.0, 1) if pmax > 0 else 0.0
        if out_of_range:
            rating = "invalid_out_of_range"
        elif pct_of_max >= 85.0:
            rating = "peak"
        elif pct_of_max >= 60.0:
            rating = "good"
        else:
            rating = "low"

        effective_unit = obs_price if in_up_week else (obs_price * non_up_disc)
        total_dough = round(effective_unit * quantity, 2)
        baseline_min_total = round(pmin * quantity, 2)
        off_week_total = round((obs_price * non_up_disc) * quantity, 2)

        return {
            "crop_canonical_id": str(row["parent_crop_canonical_id"]),
            "harvest_canonical_id": str(row["entity_canonical_id"]),
            "game_item_id": int(row["game_item_id"]),
            "tier_index": int(row["tier_index"]),
            "tier_key": str(row["tier_key"]),
            "pricemin": pmin,
            "pricemax": pmax,
            "observed_price": obs_price,
            "qty": quantity,
            "in_up_week": bool(in_up_week),
            "in_cycle_schedule": bool(row["in_cycle_schedule"]),
            "out_of_range": out_of_range,
            "range_status": range_status,
            "pct_of_max": pct_of_max,
            "rating": rating,
            "total_dough": total_dough,
            "gain_vs_min": round(total_dough - baseline_min_total, 2),
            "gain_vs_off_week": round(total_dough - off_week_total, 2),
            "sell_limit": int(row["sell_limit"]),
            "friend_sell_limit": int(row["friend_sell_limit"]),
            "daily_total_cap": int(row["daily_total_cap"]),
        }


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    r = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1",
        (name,),
    ).fetchone()
    return r is not None


__all__ = [
    "NON_SPACE_LOCALES",
    "evaluate_market_price",
    "fold_vi_ascii",
    "get_entity_cross_links",
    "get_market_schedule",
    "get_neighbor_detail",
    "get_uid_collection_status",
    "list_neighbor_profiles",
    "search_catalog",
    "search_gallery_riddles",
    "suggest_cheapest_stamina_meal",
]
