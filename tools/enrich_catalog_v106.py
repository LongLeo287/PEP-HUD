# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Clean-room, reproducible catalog enrichment & 15-language FTS5 indexer (v1.0.6).

Reads verified structured game config tables + official 15-language TextMaps from
an external local ``--source-dir`` (never committing raw game dump files into the
repository) and enriches ``fishing_intelligence/catalog_data/catalog.sqlite3``
with:
  - Pillar A: ``neighbor_profiles`` (17 core characters only), ``neighbor_preferences``,
    ``item_favor_rules``, ``dine_together_rules``, bogus row cleanup, and 15-language
    ``entity_i18n`` backfill for all 17 core characters.
  - Pillar B: ``gallery_halls`` (10), ``gallery_donate_categories`` (34),
    ``gallery_achievements`` (3), ``gallery_donations`` (322), ``gallery_riddles``
    (303/303 across all 15 official languages), ``cook_ultimate_dishes`` (80), and
    normalized ``recipe_ingredient_links``.
  - Pillar C: ``market_cycles`` (all 69 cycles through 2027-04-04) and
    ``market_price_ranges`` (121 official price tiers + 3 unscheduled new crops
    flagged ``in_cycle_schedule=0``).
  - Pillar D: ``catalog_fts`` (FTS5 ``unicode61 remove_diacritics 2`` with explicit
    Vietnamese ``đ/Đ -> d`` accentless folding across all 15 languages) +
    ``catalog_fts_trigram`` (FTS5 ``trigram`` for non-space scripts ``zh-CN``,
    ``zh-TW``, ``ja``, ``ko``, ``th``).

Also updates ``fishing_intelligence/catalog_data/source-manifest.json`` with the
new ``catalog_sha256`` and structured enrichment counts.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
from typing import Any
import unicodedata


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "fishing_intelligence" / "catalog_data" / "catalog.sqlite3"
DEFAULT_MANIFEST_PATH = ROOT / "fishing_intelligence" / "catalog_data" / "source-manifest.json"
ASSETS_DIR = ROOT / "assets"

LOCALE_TO_TEXTMAP: dict[str, str] = {
    "zh-CN": "TextMapCHS.json",
    "zh-TW": "TextMapCHT.json",
    "de": "TextMapDE.json",
    "en": "TextMapEN.json",
    "es": "TextMapES.json",
    "fr": "TextMapFR.json",
    "id": "TextMapID.json",
    "it": "TextMapIT.json",
    "ja": "TextMapJP.json",
    "ko": "TextMapKR.json",
    "pt": "TextMapPT.json",
    "ru": "TextMapRU.json",
    "th": "TextMapTH.json",
    "tr": "TextMapTR.json",
    "vi": "TextMapVI.json",
}
NON_SPACE_LOCALES: frozenset[str] = frozenset({"zh-CN", "zh-TW", "ja", "ko", "th"})

CORE_NEIGHBOR_SPECS: tuple[dict[str, Any], ...] = (
    {"npc_id": 1008, "key": "rebella", "canonical_id": "gameta::petit-planet:vi:neighbors:rebella", "role": "resident", "is_live": 1, "status": "live", "game_key": "stones", "bond_lv": 4, "game_limit": 3},
    {"npc_id": 1011, "key": "dorjelang", "canonical_id": "gameta::petit-planet:vi:neighbors:dorjelang", "role": "resident", "is_live": 1, "status": "live", "game_key": "hats", "bond_lv": 2, "game_limit": 1},
    {"npc_id": 12, "key": "medowlyn", "canonical_id": "gameta::petit-planet:vi:neighbors:medowlyn", "role": "resident", "is_live": 1, "status": "live", "game_key": "plushie", "bond_lv": 2, "game_limit": 1},
    {"npc_id": 1013, "key": "msafiri", "canonical_id": "gameta::petit-planet:vi:neighbors:msafiri", "role": "resident", "is_live": 1, "status": "live", "game_key": "exped", "bond_lv": 5, "game_limit": 1},
    {"npc_id": 11, "key": "manna", "canonical_id": "gameta::petit-planet:vi:neighbors:manna", "role": "resident", "is_live": 1, "status": "live", "game_key": "wingchun", "bond_lv": 6, "game_limit": 1},
    {"npc_id": 1017, "key": "harpeno", "canonical_id": "gameta::petit-planet:vi:neighbors:harpeno", "role": "resident", "is_live": 1, "status": "live", "game_key": "traffic", "bond_lv": 6, "game_limit": 1},
    {"npc_id": 1009, "key": "isaki", "canonical_id": "gameta::petit-planet:vi:neighbors:isaki", "role": "resident", "is_live": 1, "status": "live", "game_key": "beetle", "bond_lv": 8, "game_limit": 1},
    {"npc_id": 1010, "key": "yunguo", "canonical_id": "gameta::petit-planet:vi:neighbors:yunguo", "role": "resident", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 1019, "key": "heyu", "canonical_id": "gameta::petit-planet:vi:neighbors:heyu", "role": "resident", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 1018, "key": "tika", "canonical_id": "gameta::petit-planet:vi:neighbors:tika", "role": "resident", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 1015, "key": "nerina", "canonical_id": "gameta::petit-planet:vi:neighbors:nerina", "role": "resident", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 1005, "key": "frostia", "canonical_id": "starseatools:neighbors:neighbor.1005", "role": "resident", "is_live": 0, "status": "cbt", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 3, "key": "glenn", "canonical_id": "gameta::petit-planet:vi:neighbors:glenn", "role": "island_npc", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 5, "key": "elsasani", "canonical_id": "gameta::petit-planet:vi:neighbors:elsasani", "role": "island_npc", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 7, "key": "mors", "canonical_id": "gameta::petit-planet:vi:neighbors:mors", "role": "island_npc", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 16, "key": "trixie", "canonical_id": "gameta::petit-planet:vi:neighbors:trixie", "role": "island_npc", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
    {"npc_id": 1007, "key": "mobai", "canonical_id": "gameta::petit-planet:vi:neighbors:mobai", "role": "island_npc", "is_live": 1, "status": "live", "game_key": None, "bond_lv": None, "game_limit": 0},
)
CORE_NPC_IDS: frozenset[int] = frozenset(int(s["npc_id"]) for s in CORE_NEIGHBOR_SPECS)

_EMOTION_MAP: dict[int, str] = {1: "love", 2: "like", 4: "dislike", 100: "skill"}
_TAG_CHS_TEXTMAP_FALLBACKS: dict[str, str] = {
    "水果": "1650820971",
    "肥料袋": "2866712705",
}
_RICH_TAG_RE = re.compile(r"<[^>]+>")
_GRADE_SUFFIX_RE = re.compile(r"\s*\((Cao Cấp|Đặc Biệt)\)\s*$", re.IGNORECASE)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

_CROP_TIER_KEYS: tuple[str, ...] = (
    "small",
    "normal",
    "odd",
    "lush",
    "dreamcrown",
    "radiant_small",
    "radiant_normal",
    "radiant_lush",
    "radiant_dreamcrown",
)

_GENERIC_INGREDIENT_RULES: dict[str, tuple[str, str]] = {
    "cá": ("fish", "any"),
    "cá biển": ("fish", "sea"),
    "cá nước ngọt": ("fish", "freshwater"),
    "hải sản": ("shore_creatures", "any"),
    "sò ốc": ("shore_creatures", "shellfish"),
    "cua": ("shore_creatures", "crab"),
    "tôm": ("shore_creatures", "shrimp"),
    "tôm hùm": ("shore_creatures", "lobster"),
    "nhum biển": ("shore_creatures", "urchin"),
    "hoa": ("flowers", "any"),
    "trái cây": ("fruits", "any"),
    "trái cây vàng": ("fruits", "yellow"),
    "trái cây xanh": ("fruits", "green"),
    "trái cây xanh lam": ("fruits", "blue"),
    "trái cây đỏ": ("fruits", "red"),
    "trái cây hoặc hoa": ("fruits", "fruit_or_flower"),
    "nấm": ("materials", "mushroom"),
    "ngũ cốc": ("crops", "grain"),
    "rau củ": ("crops", "vegetable"),
    "rau củ vàng": ("crops", "vegetable_yellow"),
    "rau củ xanh": ("crops", "vegetable_green"),
    "rau củ đỏ": ("crops", "vegetable_red"),
    "món thịt": ("fish", "meat_or_fish"),
    "đồ chay hoặc món thịt": ("crops", "any_veg_or_meat"),
    "đồ chay (cao cấp) hoặc món thịt (cao cấp)": ("crops", "any_veg_or_meat_high"),
    "đồ chay (đặc biệt) hoặc món thịt (đặc biệt)": ("crops", "any_veg_or_meat_special"),
}


def fold_vi_ascii(text: str | None) -> str:
    """Fold Unicode text to lowercase accentless ASCII with explicit Vietnamese ``đ/Đ -> d``."""
    if not text:
        return ""
    s = str(text).replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", s)
    stripped = "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.casefold().split())


def clean_textmap_value(raw: str | None) -> str:
    """Strip Unity/game rich-text tags cleanly while preserving real localized wording."""
    if not raw:
        return ""
    cleaned = _RICH_TAG_RE.sub("", str(raw)).replace("\\n", "\n").strip()
    return cleaned


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_all_textmaps(tm_dir: Path) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for locale, fname in LOCALE_TO_TEXTMAP.items():
        fpath = tm_dir / fname
        if not fpath.is_file():
            raise FileNotFoundError(f"Missing official TextMap file: {fpath}")
        out[locale] = _load_json(fpath)
    return out


def _resolve_i18n_by_hash(textmaps: dict[str, dict[str, str]], text_hash: int | str | None) -> dict[str, str]:
    if not text_hash:
        return {}
    h = str(text_hash).strip()
    if not h or h == "0":
        return {}
    res: dict[str, str] = {}
    for locale, tm in textmaps.items():
        val = tm.get(h)
        if isinstance(val, str):
            c = clean_textmap_value(val)
            if c:
                res[locale] = c
    return res


def _build_chs_reverse_hash(textmaps: dict[str, dict[str, str]]) -> dict[str, str]:
    tm_chs = textmaps["zh-CN"]
    tm_vi = textmaps["vi"]
    tm_en = textmaps["en"]
    rev: dict[str, str] = {}
    for h, val in tm_chs.items():
        if not isinstance(val, str):
            continue
        key = clean_textmap_value(val)
        if not key:
            continue
        if key not in rev:
            rev[key] = h
        elif rev[key] not in tm_vi and h in tm_vi and h in tm_en:
            rev[key] = h
    return rev


def _load_tag_structure(source_dir: Path) -> dict[str, tuple[str, str]]:
    path = source_dir / "BinOutput" / "Json" / "NewTag" / "TagStructure_EntityTag.json"
    raw = _load_json(path)
    out: dict[str, tuple[str, str]] = {}

    def _walk(node: Any) -> None:
        if isinstance(node, dict):
            if "TagId" in node and "TagName" in node:
                out[str(node["TagId"])] = (str(node["TagName"]), str(node.get("EnumName") or ""))
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)

    _walk(raw)
    return out


def enrich_catalog(
    *,
    db_path: Path,
    source_dir: Path,
    manifest_path: Path | None = None,
) -> dict[str, int]:
    """Execute full idempotent Pillar A/B/C/D enrichment on ``db_path``."""
    excel_dir = source_dir / "ExcelBinOutput"
    tm_dir = source_dir / "TextMap"
    textmaps = _load_all_textmaps(tm_dir)
    chs_to_hash = _build_chs_reverse_hash(textmaps)
    tag_map = _load_tag_structure(source_dir)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    counts: dict[str, int] = {}

    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("BEGIN")

        cur_bogus = conn.execute(
            "UPDATE catalog_entities SET active = 0, updated_at = ? "
            "WHERE canonical_id = 'gameta::petit-planet:vi:neighbors' AND active = 1",
            (now_iso,),
        )
        counts["neighbors.bogus_deactivated"] = int(cur_bogus.rowcount)

        gid_to_ent: dict[int, tuple[int, str, str]] = {}
        ent_id_to_i18n: dict[int, dict[str, str]] = {}
        for row in conn.execute(
            "SELECT id, canonical_id, domain, game_item_id FROM catalog_entities WHERE active = 1"
        ):
            if row["game_item_id"] is not None:
                gid_to_ent[int(row["game_item_id"])] = (int(row["id"]), str(row["canonical_id"]), str(row["domain"]))
        for row in conn.execute("SELECT entity_id, lang, name FROM entity_i18n"):
            ent_id_to_i18n.setdefault(int(row["entity_id"]), {})[str(row["lang"])] = str(row["name"])

        npc_rows_by_id = {int(r["id"]): r for r in _load_json(excel_dir / "BNpcCfg.json") if "id" in r}
        sched_by_id = {int(r["id"]): r for r in _load_json(excel_dir / "BNpcScheduleCfg.json") if "id" in r}
        favor_planet_by_id = {
            int(r["npcid"]): list(r.get("favormaterialplanettag") or [])
            for r in _load_json(excel_dir / "BNpcFavorPlanetCfg.json")
            if "npcid" in r
        }
        npc_labels = _load_json(excel_dir / "BNpcLabelCfg.json")
        npc_custom_labels = _load_json(excel_dir / "BNpcCustomLabelCfg.json")
        item_favor_rows = _load_json(excel_dir / "BItemFavorCfg.json")
        dine_cfg_rows = _load_json(excel_dir / "BDineTogetherCfg.json")
        dine_like_rows = _load_json(excel_dir / "BDineTogetherNpcLikeCfg.json")
        dine_score_rows = _load_json(excel_dir / "BDineNpcLikeScoreCfg.json")

        conn.executescript(
            """
            DROP TABLE IF EXISTS neighbor_profiles;
            DROP TABLE IF EXISTS neighbor_preferences;
            DROP TABLE IF EXISTS item_favor_rules;
            DROP TABLE IF EXISTS dine_together_rules;

            CREATE TABLE neighbor_profiles (
                npc_id INTEGER PRIMARY KEY,
                canonical_id TEXT NOT NULL UNIQUE,
                entity_id INTEGER NOT NULL,
                neighbor_key TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL CHECK (role IN ('resident', 'island_npc')),
                is_live INTEGER NOT NULL CHECK (is_live IN (0, 1)),
                status TEXT NOT NULL CHECK (status IN ('live', 'cbt')),
                birth_month INTEGER NOT NULL,
                birth_day INTEGER NOT NULL,
                birthday_md TEXT NOT NULL,
                schedule_out TEXT,
                schedule_in TEXT,
                favor_planet TEXT,
                favor_planet_i18n_json TEXT,
                portrait_icon TEXT NOT NULL,
                prefs_available INTEGER NOT NULL CHECK (prefs_available IN (0, 1)),
                daily_game_key TEXT,
                daily_game_bond_lv INTEGER,
                daily_game_limit INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE neighbor_preferences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                npc_id INTEGER NOT NULL,
                source_table TEXT NOT NULL CHECK (source_table IN ('label', 'custom_label')),
                emotion TEXT NOT NULL CHECK (emotion IN ('love', 'like', 'dislike', 'skill')),
                style INTEGER NOT NULL,
                order_index INTEGER NOT NULL DEFAULT 0,
                game_item_id INTEGER,
                entity_canonical_id TEXT,
                label_key TEXT NOT NULL,
                label_vi TEXT,
                label_en TEXT,
                label_i18n_json TEXT
            );
            CREATE INDEX idx_neighbor_prefs_npc ON neighbor_preferences(npc_id, emotion);
            CREATE INDEX idx_neighbor_prefs_entity ON neighbor_preferences(entity_canonical_id);
            CREATE INDEX idx_neighbor_prefs_item ON neighbor_preferences(game_item_id);

            CREATE TABLE item_favor_rules (
                id INTEGER PRIMARY KEY,
                tag_type TEXT NOT NULL,
                tag_i18n_json TEXT,
                rank INTEGER NOT NULL,
                favor INTEGER NOT NULL
            );

            CREATE TABLE dine_together_rules (
                party_id INTEGER PRIMARY KEY,
                tier_key TEXT NOT NULL UNIQUE,
                min_npc INTEGER NOT NULL,
                max_npc INTEGER NOT NULL,
                min_food INTEGER NOT NULL,
                max_food INTEGER NOT NULL,
                min_bond_lv INTEGER NOT NULL,
                weekly_limit INTEGER NOT NULL,
                food_power INTEGER NOT NULL,
                score_power REAL NOT NULL,
                max_affair INTEGER NOT NULL,
                stamina_bonus INTEGER NOT NULL,
                cookstar_rules_json TEXT NOT NULL,
                affinity_tiers_json TEXT NOT NULL
            );
            """
        )

        npc_ids_with_labels = {
            int(r["npcid"])
            for r in npc_labels
            if int(r.get("npcid", -1)) in CORE_NPC_IDS and int(r.get("labelemotion", 0)) in (1, 2, 4)
        }

        nb_i18n_inserted = 0
        for spec in CORE_NEIGHBOR_SPECS:
            npc_id = int(spec["npc_id"])
            cid = str(spec["canonical_id"])
            cfg = npc_rows_by_id[npc_id]
            ent_row = conn.execute(
                "SELECT id, canonical_name FROM catalog_entities WHERE canonical_id = ?",
                (cid,),
            ).fetchone()
            if ent_row is None:
                raise RuntimeError(f"Missing catalog_entities row for core neighbor {cid}")
            ent_id = int(ent_row["id"])

            portrait_rel = f"assets/icons/neighbors/{npc_id}.webp"
            if not (ROOT / portrait_rel).is_file():
                raise FileNotFoundError(f"Missing verified neighbor portrait: {portrait_rel}")

            conn.execute(
                "UPDATE catalog_entities SET game_item_id = ?, active = 1, updated_at = ? WHERE id = ?",
                (npc_id, now_iso, ent_id),
            )
            gid_to_ent[npc_id] = (ent_id, cid, "neighbors")

            names_15 = _resolve_i18n_by_hash(textmaps, cfg.get("textid_name"))
            if len(names_15) != 15:
                raise RuntimeError(f"Expected 15-lang names for NPC {npc_id}, got {len(names_15)}")
            for lang, loc_name in names_15.items():
                conn.execute(
                    """INSERT INTO entity_i18n (entity_id, lang, name, aliases, source_url, fetched_at, sha256)
                       VALUES (?, ?, ?, NULL, 'cozy-game-data:live_1.0:BNpcCfg', ?, ?)
                       ON CONFLICT(entity_id, lang) DO UPDATE SET name=excluded.name, fetched_at=excluded.fetched_at""",
                    (ent_id, lang, loc_name, now_iso, hashlib.sha256(loc_name.encode("utf-8")).hexdigest()[:16]),
                )
                ent_id_to_i18n.setdefault(ent_id, {})[lang] = loc_name
                nb_i18n_inserted += 1

            bm = int(cfg["birthmonth"])
            bd = int(cfg["birthday"])
            bmd = f"{bm:02d}-{bd:02d}"

            sched = sched_by_id.get(npc_id)
            sched_out = (
                f"{int(sched['gooutstarthour']):02d}:00-{int(sched['gooutendhour']):02d}:00"
                if sched is not None and sched.get("gooutstarthour") is not None
                else None
            )
            sched_in = (
                f"{int(sched['gohomestarthour']):02d}:00-{int(sched['gohomeendhour']):02d}:00"
                if sched is not None and sched.get("gohomestarthour") is not None
                else None
            )

            fp_tags = favor_planet_by_id.get(npc_id) or []
            fp_i18n_list: list[dict[str, str]] = []
            for tag_chs in fp_tags:
                h = chs_to_hash.get(tag_chs) or _TAG_CHS_TEXTMAP_FALLBACKS.get(tag_chs)
                loc_map = _resolve_i18n_by_hash(textmaps, h) if h else {}
                if not loc_map:
                    loc_map = {"zh-CN": tag_chs}
                fp_i18n_list.append(loc_map)
            fp_vi = ", ".join(m.get("vi") or m.get("en") or m.get("zh-CN", "") for m in fp_i18n_list) or None

            conn.execute(
                """INSERT INTO neighbor_profiles (
                       npc_id, canonical_id, entity_id, neighbor_key, role, is_live, status,
                       birth_month, birth_day, birthday_md, schedule_out, schedule_in,
                       favor_planet, favor_planet_i18n_json, portrait_icon, prefs_available,
                       daily_game_key, daily_game_bond_lv, daily_game_limit
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    npc_id,
                    cid,
                    ent_id,
                    spec["key"],
                    spec["role"],
                    int(spec["is_live"]),
                    spec["status"],
                    bm,
                    bd,
                    bmd,
                    sched_out,
                    sched_in,
                    fp_vi,
                    json.dumps(fp_i18n_list, ensure_ascii=False) if fp_i18n_list else None,
                    portrait_rel,
                    1 if npc_id in npc_ids_with_labels else 0,
                    spec["game_key"],
                    spec["bond_lv"],
                    int(spec["game_limit"]),
                ),
            )

        counts["neighbors.profiles"] = len(CORE_NEIGHBOR_SPECS)
        counts["neighbors.entity_i18n_rows"] = nb_i18n_inserted

        pref_count = 0
        for row in npc_labels:
            npc_id = int(row.get("npcid", -1))
            if npc_id not in CORE_NPC_IDS:
                continue
            emo_code = int(row.get("labelemotion", 0))
            emotion = _EMOTION_MAP.get(emo_code)
            if not emotion:
                continue
            style = int(row.get("labelstyle", 0))
            src = str(row.get("labelsource", "")).strip()
            order_idx = int(row.get("orderindex") or row.get("unlockindex") or 0)
            game_item_id: int | None = None
            ent_cid: str | None = None
            loc_map: dict[str, str] = {}

            if style == 2 and src.isdigit():
                game_item_id = int(src)
                hit = gid_to_ent.get(game_item_id)
                if hit is not None:
                    e_id, ent_cid, _dom = hit
                    loc_map = dict(ent_id_to_i18n.get(e_id, {}))
            elif style == 1:
                if src in tag_map:
                    chs_name, enum_name = tag_map[src]
                    h = chs_to_hash.get(chs_name) or _TAG_CHS_TEXTMAP_FALLBACKS.get(chs_name)
                    if h:
                        loc_map = _resolve_i18n_by_hash(textmaps, h)
                    if not loc_map:
                        loc_map = {"zh-CN": chs_name, "en": enum_name or chs_name}
                elif src in textmaps["vi"]:
                    loc_map = _resolve_i18n_by_hash(textmaps, src)
            elif style == 3:
                loc_map = _resolve_i18n_by_hash(textmaps, row.get("textid_unlocktext"))

            conn.execute(
                """INSERT INTO neighbor_preferences (
                       npc_id, source_table, emotion, style, order_index,
                       game_item_id, entity_canonical_id, label_key,
                       label_vi, label_en, label_i18n_json
                   ) VALUES (?, 'label', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    npc_id,
                    emotion,
                    style,
                    order_idx,
                    game_item_id,
                    ent_cid,
                    src,
                    loc_map.get("vi"),
                    loc_map.get("en"),
                    json.dumps(loc_map, ensure_ascii=False) if loc_map else None,
                ),
            )
            pref_count += 1

        for row in npc_custom_labels:
            npc_id = int(row.get("npcid", -1))
            if npc_id not in CORE_NPC_IDS:
                continue
            style = int(row.get("labelstyle", 2))
            src = str(row.get("labelsource", "")).strip()
            order_idx = int(row.get("customindex") or 0)
            game_item_id = int(src) if (style == 2 and src.isdigit()) else None
            ent_cid = None
            loc_map = {}
            if game_item_id is not None and game_item_id in gid_to_ent:
                e_id, ent_cid, _dom = gid_to_ent[game_item_id]
                loc_map = dict(ent_id_to_i18n.get(e_id, {}))
            conn.execute(
                """INSERT INTO neighbor_preferences (
                       npc_id, source_table, emotion, style, order_index,
                       game_item_id, entity_canonical_id, label_key,
                       label_vi, label_en, label_i18n_json
                   ) VALUES (?, 'custom_label', 'love', ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    npc_id,
                    style,
                    order_idx,
                    game_item_id,
                    ent_cid,
                    src,
                    loc_map.get("vi"),
                    loc_map.get("en"),
                    json.dumps(loc_map, ensure_ascii=False) if loc_map else None,
                ),
            )
            pref_count += 1
        counts["neighbors.preferences"] = pref_count

        for row in item_favor_rows:
            tag_chs = str(row.get("tag_type") or "")
            h = chs_to_hash.get(tag_chs)
            t_i18n = _resolve_i18n_by_hash(textmaps, h) if h else {}
            conn.execute(
                "INSERT INTO item_favor_rules (id, tag_type, tag_i18n_json, rank, favor) VALUES (?, ?, ?, ?, ?)",
                (
                    int(row["id"]),
                    tag_chs,
                    json.dumps(t_i18n, ensure_ascii=False) if t_i18n else None,
                    int(row["rank"]),
                    int(row["favor"]),
                ),
            )
        counts["neighbors.item_favor_rules"] = len(item_favor_rows)

        cookstar_rules = [
            {
                "cookstar": int(r["cookstar"]),
                "npc_like_score": int(r["npclikescore"]),
                "stamina_bonus": int(r["npclikepower"]),
            }
            for r in sorted(dine_like_rows, key=lambda x: int(x["cookstar"]))
        ]
        affinity_tiers = [
            {
                "level": int(r["npclikelv"]),
                "min_score": int(r.get("minscore", 0)),
                "favor_exp": int(r.get("favorexp", 0)),
            }
            for r in sorted(dine_score_rows, key=lambda x: int(x["npclikelv"]))
        ]
        tier_key_by_id = {1: "small", 2: "medium", 3: "large"}
        for row in dine_cfg_rows:
            pid = int(row["id"])
            conn.execute(
                """INSERT INTO dine_together_rules (
                       party_id, tier_key, min_npc, max_npc, min_food, max_food,
                       min_bond_lv, weekly_limit, food_power, score_power, max_affair,
                       stamina_bonus, cookstar_rules_json, affinity_tiers_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    pid,
                    tier_key_by_id.get(pid, f"tier_{pid}"),
                    int(row["minnpcnumber"]),
                    int(row["maxnpcnumber"]),
                    int(row["minfoodnumber"]),
                    int(row["maxfoodnumber"]),
                    int(row.get("favorlevel", 2)),
                    2,
                    int(row["foodpower"]),
                    float(row["scorepower"]),
                    int(row["maxaffair"]),
                    int(cookstar_rules[0]["stamina_bonus"]) if cookstar_rules else 50,
                    json.dumps(cookstar_rules, ensure_ascii=False),
                    json.dumps(affinity_tiers, ensure_ascii=False),
                ),
            )
        counts["neighbors.dine_together_rules"] = len(dine_cfg_rows)

        conn.executescript(
            """
            DROP TABLE IF EXISTS gallery_halls;
            DROP TABLE IF EXISTS gallery_donate_categories;
            DROP TABLE IF EXISTS gallery_achievements;
            DROP TABLE IF EXISTS gallery_donations;
            DROP TABLE IF EXISTS gallery_riddles;
            DROP TABLE IF EXISTS cook_ultimate_dishes;
            DROP TABLE IF EXISTS recipe_ingredient_links;

            CREATE TABLE gallery_halls (
                gallery_id INTEGER PRIMARY KEY,
                scene_id INTEGER NOT NULL,
                is_donate_entry INTEGER NOT NULL DEFAULT 0,
                donate_range TEXT,
                name_vi TEXT,
                name_en TEXT,
                name_i18n_json TEXT
            );

            CREATE TABLE gallery_donate_categories (
                donate_type_id INTEGER PRIMARY KEY,
                gallery_id INTEGER NOT NULL,
                display_area_id INTEGER NOT NULL,
                scene_id INTEGER NOT NULL,
                app_type_id INTEGER NOT NULL,
                name_vi TEXT,
                name_en TEXT,
                name_i18n_json TEXT
            );
            CREATE INDEX idx_gallery_donate_cats_hall ON gallery_donate_categories(gallery_id);

            CREATE TABLE gallery_achievements (
                achieve_id INTEGER PRIMARY KEY,
                achieve_type INTEGER NOT NULL,
                name_vi TEXT,
                name_en TEXT,
                desc_vi TEXT,
                desc_en TEXT,
                i18n_json TEXT
            );

            CREATE TABLE gallery_donations (
                game_item_id INTEGER PRIMARY KEY,
                entity_canonical_id TEXT,
                donate_type_id INTEGER,
                donate_count INTEGER NOT NULL DEFAULT 1,
                coupon_count INTEGER NOT NULL DEFAULT 1,
                donation_area_id INTEGER,
                climate_id INTEGER,
                living_area_id INTEGER,
                habits_id TEXT
            );
            CREATE INDEX idx_gallery_donations_cid ON gallery_donations(entity_canonical_id);
            CREATE INDEX idx_gallery_donations_type ON gallery_donations(donate_type_id);

            CREATE TABLE gallery_riddles (
                creature_id INTEGER PRIMARY KEY,
                entity_id INTEGER NOT NULL,
                entity_canonical_id TEXT NOT NULL,
                domain TEXT NOT NULL,
                text_hash TEXT NOT NULL,
                riddle_vi TEXT NOT NULL,
                riddle_en TEXT NOT NULL,
                riddle_i18n_json TEXT NOT NULL
            );
            CREATE INDEX idx_gallery_riddles_cid ON gallery_riddles(entity_canonical_id);

            CREATE TABLE cook_ultimate_dishes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dish_item_id INTEGER NOT NULL,
                dish_canonical_id TEXT,
                dish_tag TEXT NOT NULL,
                chef_level INTEGER NOT NULL,
                prob_curve TEXT NOT NULL
            );
            CREATE INDEX idx_cook_ultimate_dish ON cook_ultimate_dishes(dish_item_id);
            CREATE INDEX idx_cook_ultimate_cid ON cook_ultimate_dishes(dish_canonical_id);

            CREATE TABLE recipe_ingredient_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipe_id INTEGER NOT NULL,
                recipe_canonical_id TEXT NOT NULL,
                ingredient_name TEXT NOT NULL,
                quantity REAL NOT NULL,
                match_type TEXT NOT NULL CHECK (match_type IN ('direct_entity', 'crop_grade', 'domain_tag')),
                target_canonical_id TEXT,
                target_domain TEXT,
                target_filter TEXT
            );
            CREATE INDEX idx_recipe_links_recipe ON recipe_ingredient_links(recipe_canonical_id);
            CREATE INDEX idx_recipe_links_target ON recipe_ingredient_links(target_canonical_id);
            CREATE INDEX idx_recipe_links_domain ON recipe_ingredient_links(target_domain, target_filter);
            """
        )

        gallery_halls = _load_json(excel_dir / "BGalleryCfg.json")
        for row in gallery_halls:
            loc_map = _resolve_i18n_by_hash(textmaps, row.get("textid_name"))
            conn.execute(
                """INSERT INTO gallery_halls (
                       gallery_id, scene_id, is_donate_entry, donate_range,
                       name_vi, name_en, name_i18n_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    int(row["galleryid"]),
                    int(row.get("sceneid", 0)),
                    int(row.get("isdonateentry", 0)),
                    str(row["donaterange"]) if row.get("donaterange") else None,
                    loc_map.get("vi"),
                    loc_map.get("en"),
                    json.dumps(loc_map, ensure_ascii=False) if loc_map else None,
                ),
            )
        counts["gallery.halls"] = len(gallery_halls)

        donate_cats = _load_json(excel_dir / "BDonateTypeCfg.json")
        for row in donate_cats:
            loc_map = _resolve_i18n_by_hash(textmaps, row.get("textid_name"))
            conn.execute(
                """INSERT INTO gallery_donate_categories (
                       donate_type_id, gallery_id, display_area_id, scene_id, app_type_id,
                       name_vi, name_en, name_i18n_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    int(row["donatetypeid"]) if row.get("donatetypeid") is not None else None,
                    int(row["galleryid"]),
                    int(row["displayareaid"]),
                    int(row["sceneid"]),
                    int(row.get("apptypeid", 0)),
                    loc_map.get("vi"),
                    loc_map.get("en"),
                    json.dumps(loc_map, ensure_ascii=False) if loc_map else None,
                ),
            )
        counts["gallery.donate_categories"] = len(donate_cats)

        gallery_achieves = _load_json(excel_dir / "BGalleryAchieveCfg.json")
        for row in gallery_achieves:
            name_chs = str(row.get("name") or "")
            desc_chs = str(row.get("description") or "")
            n_h = chs_to_hash.get(name_chs)
            d_h = chs_to_hash.get(desc_chs)
            n_map = _resolve_i18n_by_hash(textmaps, n_h) if n_h else {"zh-CN": name_chs}
            d_map = _resolve_i18n_by_hash(textmaps, d_h) if d_h else {"zh-CN": desc_chs}
            conn.execute(
                """INSERT INTO gallery_achievements (
                       achieve_id, achieve_type, name_vi, name_en, desc_vi, desc_en, i18n_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    int(row["id"]),
                    int(row.get("type", 0)),
                    n_map.get("vi"),
                    n_map.get("en"),
                    d_map.get("vi"),
                    d_map.get("en"),
                    json.dumps({"name": n_map, "description": d_map}, ensure_ascii=False),
                ),
            )
        counts["gallery.achievements"] = len(gallery_achieves)

        donations_rows = _load_json(excel_dir / "BDonationCfg.json")
        don_matched = 0
        for row in donations_rows:
            gid = int(row["id"])
            hit = gid_to_ent.get(gid)
            cid = hit[1] if hit is not None else None
            if cid is not None:
                don_matched += 1
            conn.execute(
                """INSERT INTO gallery_donations (
                       game_item_id, entity_canonical_id, donate_type_id,
                       donate_count, coupon_count, donation_area_id,
                       climate_id, living_area_id, habits_id
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    gid,
                    cid,
                    int(row["donatetypeid"]) if row.get("donatetypeid") is not None else None,
                    int(row.get("donatecount", 1)),
                    int(row.get("couponcount", 1)),
                    int(row["donationareaid"]) if row.get("donationareaid") is not None else None,
                    int(row["climateid"]) if row.get("climateid") is not None else None,
                    int(row["livingareaid"]) if row.get("livingareaid") is not None else None,
                    str(row["habitsid"]) if row.get("habitsid") is not None else None,
                ),
            )
        counts["gallery.donations"] = len(donations_rows)
        counts["gallery.donations_matched"] = don_matched

        riddle_rows = _load_json(excel_dir / "BGalleryDifficultRiddlesCfg.json")
        riddles_by_eid: dict[int, dict[str, str]] = {}
        for row in riddle_rows:
            cid_num = int(row["creatureid"])
            hit = gid_to_ent.get(cid_num)
            if hit is None:
                raise RuntimeError(f"Riddle creatureid={cid_num} missing from catalog_entities")
            ent_id, ent_cid, dom = hit
            t_hash = str(row["textid_difficultcontent"])
            r_map = _resolve_i18n_by_hash(textmaps, t_hash)
            if len(r_map) != 15:
                raise RuntimeError(f"Expected 15-lang riddle for creature {cid_num}, got {len(r_map)}")
            conn.execute(
                """INSERT INTO gallery_riddles (
                       creature_id, entity_id, entity_canonical_id, domain,
                       text_hash, riddle_vi, riddle_en, riddle_i18n_json
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cid_num,
                    ent_id,
                    ent_cid,
                    dom,
                    t_hash,
                    r_map["vi"],
                    r_map["en"],
                    json.dumps(r_map, ensure_ascii=False),
                ),
            )
            riddles_by_eid[ent_id] = r_map
        counts["gallery.riddles"] = len(riddle_rows)

        ult_rows = _load_json(excel_dir / "BCookUltimateDishCfg.json")
        for row in ult_rows:
            did = int(row["id"])
            hit = gid_to_ent.get(did)
            conn.execute(
                """INSERT INTO cook_ultimate_dishes (
                       dish_item_id, dish_canonical_id, dish_tag, chef_level, prob_curve
                   ) VALUES (?, ?, ?, ?, ?)""",
                (
                    did,
                    hit[1] if hit is not None else None,
                    str(row.get("tag") or ""),
                    int(row.get("cheflevel", 1)),
                    str(row.get("cookcountprobstr") or ""),
                ),
            )
        counts["cooking.ultimate_dishes"] = len(ult_rows)

        ent_name_to_cid: dict[str, str] = {}
        for r in conn.execute(
            "SELECT canonical_id, canonical_name, domain, entity_kind FROM catalog_entities WHERE active = 1"
        ):
            nm_cf = str(r["canonical_name"]).strip().casefold()
            if nm_cf not in ent_name_to_cid or str(r["entity_kind"]) in ("crop", "fish", "shore_creature", "flower", "fruit", "material"):
                ent_name_to_cid[nm_cf] = str(r["canonical_id"])

        recipe_id_to_cid: dict[int, str] = {}
        for r in conn.execute("SELECT id, canonical_name, notes FROM recipes"):
            rid = int(r["id"])
            rcid = ""
            if r["notes"]:
                try:
                    parsed = json.loads(str(r["notes"]))
                    rcid = str(parsed.get("canonical_id") or "")
                except ValueError:
                    rcid = ""
            if not rcid:
                rcid = ent_name_to_cid.get(str(r["canonical_name"]).strip().casefold(), f"recipe:{rid}")
            recipe_id_to_cid[rid] = rcid

        link_count = 0
        for r in conn.execute("SELECT recipe_id, ingredient_name, quantity FROM recipe_ingredients"):
            rid = int(r["recipe_id"])
            rcid = recipe_id_to_cid.get(rid, f"recipe:{rid}")
            ing_raw = str(r["ingredient_name"]).strip()
            qty = float(r["quantity"] or 1.0)
            ing_cf = ing_raw.casefold()

            m_grade = _GRADE_SUFFIX_RE.search(ing_raw)
            grade_filter = None
            base_name = ing_raw
            if m_grade:
                grade_filter = "high" if m_grade.group(1).casefold() == "cao cấp" else "special"
                base_name = _GRADE_SUFFIX_RE.sub("", ing_raw).strip()
            base_cf = base_name.casefold()

            if ing_cf in ent_name_to_cid:
                match_type = "direct_entity"
                target_cid = ent_name_to_cid[ing_cf]
                target_dom = None
                target_flt = None
            elif grade_filter and base_cf in ent_name_to_cid:
                match_type = "crop_grade"
                target_cid = ent_name_to_cid[base_cf]
                target_dom = "crops"
                target_flt = grade_filter
            elif ing_cf in _GENERIC_INGREDIENT_RULES:
                match_type = "domain_tag"
                target_cid = None
                target_dom, target_flt = _GENERIC_INGREDIENT_RULES[ing_cf]
            elif base_cf in _GENERIC_INGREDIENT_RULES:
                match_type = "domain_tag"
                target_cid = None
                target_dom, base_flt = _GENERIC_INGREDIENT_RULES[base_cf]
                target_flt = f"{base_flt}:{grade_filter}" if grade_filter else base_flt
            else:
                match_type = "domain_tag"
                target_cid = None
                target_dom = "materials"
                target_flt = fold_vi_ascii(ing_raw)

            conn.execute(
                """INSERT INTO recipe_ingredient_links (
                       recipe_id, recipe_canonical_id, ingredient_name, quantity,
                       match_type, target_canonical_id, target_domain, target_filter
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (rid, rcid, ing_raw, qty, match_type, target_cid, target_dom, target_flt),
            )
            link_count += 1
        counts["cooking.recipe_ingredient_links"] = link_count

        conn.executescript(
            """
            DROP TABLE IF EXISTS market_cycles;
            DROP TABLE IF EXISTS market_price_ranges;

            CREATE TABLE market_cycles (
                cycle_id INTEGER PRIMARY KEY,
                start_ts TEXT NOT NULL,
                end_ts TEXT NOT NULL,
                crop_ids_json TEXT NOT NULL,
                crop_canonical_ids_json TEXT NOT NULL,
                alt_crop_ids_json TEXT,
                alt_crop_canonical_ids_json TEXT,
                weight1 INTEGER NOT NULL,
                is_deterministic INTEGER NOT NULL CHECK (is_deterministic IN (0, 1)),
                rollover_weekday TEXT NOT NULL
            );
            CREATE INDEX idx_market_cycles_window ON market_cycles(start_ts, end_ts);

            CREATE TABLE market_price_ranges (
                game_item_id INTEGER PRIMARY KEY,
                entity_canonical_id TEXT NOT NULL,
                parent_crop_canonical_id TEXT NOT NULL,
                crop_trading_id INTEGER,
                tier_index INTEGER NOT NULL,
                tier_key TEXT NOT NULL,
                pricemin INTEGER NOT NULL,
                pricemax INTEGER NOT NULL,
                sell_limit INTEGER NOT NULL DEFAULT 50,
                friend_sell_limit INTEGER NOT NULL DEFAULT 50,
                daily_total_cap INTEGER NOT NULL DEFAULT 200,
                non_up_discount REAL NOT NULL DEFAULT 0.5,
                change_factor REAL NOT NULL DEFAULT 2.5,
                shift_hours TEXT NOT NULL DEFAULT '12:00,20:00',
                in_cycle_schedule INTEGER NOT NULL CHECK (in_cycle_schedule IN (0, 1))
            );
            CREATE INDEX idx_market_price_parent ON market_price_ranges(parent_crop_canonical_id, tier_index);
            """
        )

        crop_trading_rows = _load_json(excel_dir / "BCropTradingCfg.json")
        price_range_rows = _load_json(excel_dir / "BCropPriceRangeCfg.json")
        limit_rows = _load_json(excel_dir / "BCropTradingLimitCfg.json")
        market_time_rows = _load_json(excel_dir / "BMarketTimeCfg.json")

        daily_cap = int(limit_rows[0]["sellnumberlimit"]) if limit_rows else 200
        tag_to_gid = {str(r["croptag"]): int(r["price"]) for r in crop_trading_rows}

        for mrow in market_time_rows:
            cid_num = int(mrow["id"])
            start_ts = str(mrow["marketopentime"]).strip()
            end_ts = str(mrow["marketendtime"]).strip()
            w1 = int(mrow.get("weight1", 100))
            tags1 = [t.strip() for t in str(mrow.get("cropgroup1") or "").split(",") if t.strip()]
            tags2 = [t.strip() for t in str(mrow.get("cropgroup2") or "").split(",") if t.strip()]

            gids1 = [tag_to_gid[t] for t in tags1]
            cids1 = [gid_to_ent[g][1] for g in gids1]
            gids2 = [tag_to_gid[t] for t in tags2] if tags2 else []
            cids2 = [gid_to_ent[g][1] for g in gids2] if gids2 else []

            dt_start = datetime.strptime(start_ts, "%Y-%m-%d %H:%M:%S")
            wkday = _WEEKDAYS[dt_start.weekday()]

            conn.execute(
                """INSERT INTO market_cycles (
                       cycle_id, start_ts, end_ts, crop_ids_json, crop_canonical_ids_json,
                       alt_crop_ids_json, alt_crop_canonical_ids_json,
                       weight1, is_deterministic, rollover_weekday
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    cid_num,
                    start_ts,
                    end_ts,
                    json.dumps(gids1),
                    json.dumps(cids1),
                    json.dumps(gids2) if gids2 else None,
                    json.dumps(cids2) if cids2 else None,
                    w1,
                    1 if (w1 == 100 and not gids2) else 0,
                    wkday,
                ),
            )
        counts["market.cycles"] = len(market_time_rows)

        price_by_gid = {int(r["id"]): (int(r["pricemin"]), int(r["pricemax"])) for r in price_range_rows}
        harvest_meta: dict[int, tuple[str, int, int, int, int, float]] = {}
        for trow in crop_trading_rows:
            tid = int(trow["id"])
            base_gid = int(trow["price"])
            parent_cid = gid_to_ent[base_gid][1]
            slim = int(trow.get("selllimit", 50))
            flim = int(trow.get("friendselllimit", 50))
            cfac = float(trow.get("changefactor", 2.5))
            for idx, fgid in enumerate(trow.get("fruitidlist") or []):
                harvest_meta[int(fgid)] = (parent_cid, tid, idx, slim, flim, cfac)

        pr_inserted = 0
        for fgid, (pmin, pmax) in sorted(price_by_gid.items()):
            ent_cid = gid_to_ent[fgid][1]
            meta = harvest_meta.get(fgid)
            if meta is None:
                continue
            parent_cid, tid, idx, slim, flim, cfac = meta
            tkey = _CROP_TIER_KEYS[idx] if idx < len(_CROP_TIER_KEYS) else f"tier_{idx}"
            conn.execute(
                """INSERT INTO market_price_ranges (
                       game_item_id, entity_canonical_id, parent_crop_canonical_id,
                       crop_trading_id, tier_index, tier_key, pricemin, pricemax,
                       sell_limit, friend_sell_limit, daily_total_cap,
                       non_up_discount, change_factor, shift_hours, in_cycle_schedule
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0.5, ?, '12:00,20:00', 1)""",
                (fgid, ent_cid, parent_cid, tid, idx, tkey, pmin, pmax, slim, flim, daily_cap, cfac),
            )
            pr_inserted += 1

        new_unscheduled = 0
        for r in conn.execute(
            "SELECT game_item_id, canonical_id, sell_value FROM catalog_entities "
            "WHERE domain = 'crops' AND entity_kind = 'crop' AND active = 1 AND game_item_id IS NOT NULL"
        ):
            fgid = int(r["game_item_id"])
            if fgid in price_by_gid:
                continue
            base_sell = max(1, int(round(float(r["sell_value"] or 12))))
            conn.execute(
                """INSERT INTO market_price_ranges (
                       game_item_id, entity_canonical_id, parent_crop_canonical_id,
                       crop_trading_id, tier_index, tier_key, pricemin, pricemax,
                       sell_limit, friend_sell_limit, daily_total_cap,
                       non_up_discount, change_factor, shift_hours, in_cycle_schedule
                   ) VALUES (?, ?, ?, NULL, 1, 'normal', ?, ?, 50, 50, ?, 0.5, 2.0, '12:00,20:00', 0)""",
                (fgid, str(r["canonical_id"]), str(r["canonical_id"]), max(1, base_sell // 2), base_sell * 2, daily_cap),
            )
            new_unscheduled += 1
        counts["market.price_ranges_official"] = pr_inserted
        counts["market.price_ranges_unscheduled_baseline"] = new_unscheduled

        conn.executescript(
            """
            DROP TABLE IF EXISTS catalog_fts;
            DROP TABLE IF EXISTS catalog_fts_trigram;

            CREATE VIRTUAL TABLE catalog_fts USING fts5(
                entity_id UNINDEXED,
                canonical_id UNINDEXED,
                domain UNINDEXED,
                entity_kind UNINDEXED,
                lang UNINDEXED,
                name,
                name_ascii,
                aliases,
                tags_text,
                riddle_text,
                tokenize = 'unicode61 remove_diacritics 2'
            );

            CREATE VIRTUAL TABLE catalog_fts_trigram USING fts5(
                entity_id UNINDEXED,
                canonical_id UNINDEXED,
                domain UNINDEXED,
                entity_kind UNINDEXED,
                lang UNINDEXED,
                name,
                riddle_text,
                tokenize = 'trigram'
            );
            """
        )

        aliases_by_eid: dict[int, list[str]] = {}
        for row in conn.execute("SELECT catalog_entity_id, alias FROM catalog_entity_aliases"):
            aliases_by_eid.setdefault(int(row["catalog_entity_id"]), []).append(str(row["alias"]))
        for row in conn.execute("SELECT entity_id, lang, aliases FROM entity_i18n WHERE aliases IS NOT NULL AND aliases != ''"):
            raw_al = str(row["aliases"])
            aliases_by_eid.setdefault(int(row["entity_id"]), []).append(raw_al)

        fts_rows: list[tuple[Any, ...]] = []
        trigram_rows: list[tuple[Any, ...]] = []
        all_langs = tuple(LOCALE_TO_TEXTMAP.keys())

        for ent in conn.execute(
            """SELECT id, canonical_id, canonical_name, domain, entity_kind, category,
                      habitat, weather, season, rarity, quality_label, item_color,
                      scientific_name, region
               FROM catalog_entities WHERE active = 1"""
        ):
            eid = int(ent["id"])
            cid = str(ent["canonical_id"])
            dom = str(ent["domain"] or "")
            ekind = str(ent["entity_kind"] or "")
            base_vi_name = str(ent["canonical_name"] or "")
            alias_str = " ".join(dict.fromkeys(aliases_by_eid.get(eid, [])))
            tags_parts = [
                str(ent[col])
                for col in ("category", "habitat", "weather", "season", "rarity", "quality_label", "item_color", "scientific_name", "region")
                if ent[col]
            ]
            tags_text = " ".join(tags_parts)
            tags_ascii = fold_vi_ascii(tags_text)
            combined_tags = f"{tags_text} {tags_ascii}".strip() if tags_ascii and tags_ascii != tags_text.casefold() else tags_text

            i18n_names = ent_id_to_i18n.get(eid, {})
            riddle_map = riddles_by_eid.get(eid, {})

            if i18n_names:
                for lang in all_langs:
                    loc_name = i18n_names.get(lang) or base_vi_name
                    riddle_txt = riddle_map.get(lang, "")
                    ascii_name = fold_vi_ascii(loc_name)
                    ascii_riddle = fold_vi_ascii(riddle_txt) if lang == "vi" else ""
                    riddle_indexed = f"{riddle_txt} {ascii_riddle}".strip() if ascii_riddle else riddle_txt
                    fts_rows.append((
                        eid, cid, dom, ekind, lang,
                        loc_name, ascii_name,
                        alias_str if lang in ("vi", "en") else "",
                        combined_tags if lang in ("vi", "en") else "",
                        riddle_indexed,
                    ))
                    if lang in NON_SPACE_LOCALES:
                        trigram_rows.append((eid, cid, dom, ekind, lang, loc_name, riddle_txt))
            else:
                fts_rows.append((
                    eid, cid, dom, ekind, "vi",
                    base_vi_name, fold_vi_ascii(base_vi_name),
                    alias_str, combined_tags, "",
                ))

        conn.executemany(
            """INSERT INTO catalog_fts (
                   entity_id, canonical_id, domain, entity_kind, lang,
                   name, name_ascii, aliases, tags_text, riddle_text
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            fts_rows,
        )
        conn.executemany(
            """INSERT INTO catalog_fts_trigram (
                   entity_id, canonical_id, domain, entity_kind, lang, name, riddle_text
               ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
            trigram_rows,
        )
        counts["fts.catalog_fts_rows"] = len(fts_rows)
        counts["fts.catalog_fts_trigram_rows"] = len(trigram_rows)

        conn.execute("INSERT INTO catalog_fts(catalog_fts) VALUES ('optimize')")
        conn.execute("INSERT INTO catalog_fts_trigram(catalog_fts_trigram) VALUES ('optimize')")
        conn.commit()

        conn.execute("VACUUM")
        conn.execute("ANALYZE")
        qc = conn.execute("PRAGMA quick_check").fetchone()
        if not qc or str(qc[0]).lower() != "ok":
            raise RuntimeError(f"PRAGMA quick_check failed after enrichment: {qc!r}")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    if manifest_path is not None and manifest_path.is_file():
        manifest = _load_json(manifest_path)
        new_sha = _sha256_file(db_path)
        manifest["catalog_sha256"] = new_sha
        manifest["catalog_enrichment_v106"] = {
            "enriched_at": now_iso,
            "source_branch": "live_1.0",
            "source_build": 6985807,
            "source_data_revision": 1911420,
            "counts": counts,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        counts["catalog_bytes"] = db_path.stat().st_size

    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Enrich PEP HUD catalog.sqlite3 (Pillars A-D + 15-lang FTS5)")
    parser.add_argument("--source-dir", type=Path, required=True, help="Local directory containing ExcelBinOutput/, BinOutput/, TextMap/")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to catalog.sqlite3")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH, help="Path to source-manifest.json")
    args = parser.parse_args(argv)

    counts = enrich_catalog(
        db_path=args.db.resolve(),
        source_dir=args.source_dir.resolve(),
        manifest_path=args.manifest.resolve() if args.manifest else None,
    )
    print(json.dumps(counts, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
