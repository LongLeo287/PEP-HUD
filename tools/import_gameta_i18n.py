# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Polite, read-only, cached 15-locale Gameta i18n importer for PEP HUD.

Fetches localized Gameta Petit Planet data across all 15 official in-game
languages using strict slug / exact numeric ``game_item_id`` joins only
(never cross-language string similarity), writes verified provenance rows into
``entity_i18n(entity_id, lang, name, aliases, source_url, fetched_at, sha256)``,
and produces per-locale HUD/manager JSON packs separating verified game terms
(``"origin": "gameta"`` / ``"verified_game"``) from app-only UI strings
(``"origin": "app_ui"``).

Safety:
- Read-only HTTP GET only with ``User-Agent: PEP-HUD/1.0.0``, rate limiting,
  and persistent on-disk response caching.
- Never modifies ``catalog.sqlite3`` in-place: writes to a staged copy, runs
  SQLite integrity + foreign-key + creature-catalog validation, and replaces
  atomically only when ``--apply`` is passed.
- Flips a locale from ``community_pending`` to ``verified`` ONLY when active
  HUD entity coverage reaches 100%.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import html as html_lib
import json
from pathlib import Path
import random
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import time
from typing import Any, Callable, Mapping
import urllib.request

from fishing_intelligence.activity import ActivityBannerRecognizer
from fishing_intelligence.catalog_validation import validate_creature_catalog
from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase
from fishing_intelligence.i18n import (
    LOCALE_REGISTRY,
    STATUS_COMMUNITY_PENDING,
    STATUS_VERIFIED,
)
from fishing_intelligence.migrations import migrate


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE_DIR = ROOT / ".catalog-evidence" / "gameta-i18n-cache"
DEFAULT_REPORT_PATH = ROOT / ".catalog-evidence" / "gameta-i18n-report-20261224.json"
USER_AGENT = "PEP-HUD/1.0.0"
GAMETA_BASE = "https://gameta.gg/petit-planet"

# (pep_lang, url_prefix, data_prefix, i18n_code, expected_hreflang)
GAMETA_LOCALE_SPECS: tuple[tuple[str, str, str, str, str], ...] = (
    ("en",    "",         "",         "en",      "en"),
    ("vi",    "vi/",      "vi/",      "vi",      "vi"),
    ("de",    "de/",      "de/",      "de",      "de"),
    ("es",    "es/",      "es/",      "es",      "es"),
    ("fr",    "fr/",      "fr/",      "fr",      "fr"),
    ("id",    "id/",      "id/",      "id",      "id"),
    ("it",    "it/",      "it/",      "it",      "it"),
    ("ja",    "ja/",      "ja/",      "ja",      "ja"),
    ("ko",    "ko/",      "ko/",      "ko",      "ko"),
    ("pt",    "pt/",      "pt/",      "pt",      "pt-BR"),
    ("ru",    "ru/",      "ru/",      "ru",      "ru"),
    ("th",    "th/",      "th/",      "th",      "th"),
    ("tr",    "tr/",      "tr/",      "tr",      "tr"),
    ("zh-CN", "zh-hans/", "zh-hans/", "zh-hans", "zh-Hans"),
    ("zh-TW", "zh-hant/", "zh-hant/", "zh-hant", "zh-Hant"),
)

# Representative Gameta creature detail pages for extracting standalone
# per-locale habitat, All Year, Any Weather, Rain, and Snow terms directly
# from Gameta's SSR fact table (<div class="frow">).
HABITAT_DETAIL_PROBES: tuple[tuple[str, str, str], ...] = (
    ("river",         "fish",            "calico-koi"),            # Rivers + All year + Any Weather
    ("plains_lake",   "fish",            "rice-fish"),             # Lowland lake
    ("mountain_lake", "fish",            "red-spotted-loach"),     # Highland lake + Rain
    ("ocean",         "fish",            "yellowback-demoiselle"), # Sea
    ("snow_weather",  "fish",            "chum-salmon"),           # Snow weather
    ("air",           "bugs",            "hummingbird-hawkmoth"),  # Airborne
    ("trees",         "bugs",            "giant-hornet"),          # Trees
    ("flowers",       "bugs",            "honey-bee"),             # Flower beds
    ("bushes",        "bugs",            "mantis"),                # Shrubs
    ("ground",        "bugs",            "six-spot-ground-beetle"),# Ground
    ("rock",          "bugs",            "giant-land-snail"),      # Rock
    ("crops",         "bugs",            "black-chafer-beetle"),   # Crops
    ("cliff",         "bugs",            "blizzard-leopard-gecko"),# Cliffs
    ("tidal_zone",    "shore-creatures", "pea-pebble-crab"),       # Intertidal Zone
)

# Parent tree slug -> fruit game_item_id (exact Petit Planet IDs verified in catalog).
TREE_FRUIT_ITEM_IDS: dict[str, int] = {
    "apple-tree": 30161,
    "plum-tree": 30169,
    "avocado-tree": 30265,
    "mango-tree": 30266,
    "cactus": 30267,
    "bamboo": 30268,
}

# Verified gameta canonical_id section -> (chunk_name, url_section)
GAMETA_SECTION_SPECS: dict[str, tuple[str, str]] = {
    "fish": ("fauna:fish", "fish"),
    "bugs": ("fauna:bug", "bugs"),
    "shore-creatures": ("fauna:shore", "shore-creatures"),
    "trees": ("trees", "trees"),
    "crops": ("crops", "crops"),
    "recipes": ("recipes", "recipes"),
    "furniture": ("furniture", "furniture"),
    "clothes": ("clothes", "clothes"),
    "outfits": ("outfits", "outfits"),
    "neighbors": ("neighbors", "neighbors"),
    "events": ("events", "events"),
    "guides": ("guides", "guides"),
}


@dataclass(frozen=True, slots=True)
class CachedResponse:
    url: str
    body: bytes
    sha256: str
    fetched_at: str
    http_status: int
    content_type: str
    from_cache: bool

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class PoliteGametaClient:
    """Read-only, rate-limited, disk-cached HTTP GET client."""

    def __init__(
        self,
        cache_dir: Path = DEFAULT_CACHE_DIR,
        *,
        delay_seconds: float = 0.20,
        refresh: bool = False,
        timeout: float = 25.0,
        opener: Callable[[urllib.request.Request], Any] | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.delay_seconds = max(0.0, float(delay_seconds))
        self.refresh = bool(refresh)
        self.timeout = float(timeout)
        self._opener = opener
        self._last_network_at = 0.0
        self.network_requests = 0
        self.cache_hits = 0

    def _cache_paths(self, url: str) -> tuple[Path, Path]:
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()
        return self.cache_dir / f"{key}.body", self.cache_dir / f"{key}.meta.json"

    def get(self, url: str) -> CachedResponse:
        body_path, meta_path = self._cache_paths(url)
        if not self.refresh and body_path.is_file() and meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            body = body_path.read_bytes()
            sha = hashlib.sha256(body).hexdigest()
            if meta.get("url") == url and meta.get("sha256") == sha:
                self.cache_hits += 1
                return CachedResponse(
                    url=url,
                    body=body,
                    sha256=sha,
                    fetched_at=str(meta["fetched_at"]),
                    http_status=int(meta.get("http_status", 200)),
                    content_type=str(meta.get("content_type", "")),
                    from_cache=True,
                )

        if self._opener is None and self.delay_seconds > 0 and self._last_network_at > 0:
            elapsed = time.monotonic() - self._last_network_at
            if elapsed < self.delay_seconds:
                time.sleep(self.delay_seconds - elapsed)

        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "*/*",
                "Accept-Charset": "utf-8",
            },
            method="GET",
        )
        if self._opener is not None:
            resp_ctx = self._opener(req)
        else:
            resp_ctx = urllib.request.urlopen(req, timeout=self.timeout)

        with resp_ctx as resp:
            body = resp.read()
            http_status = int(getattr(resp, "status", 200) or 200)
            headers = getattr(resp, "headers", None)
            content_type = str(headers.get("Content-Type", "")) if headers is not None else ""

        self._last_network_at = time.monotonic()
        self.network_requests += 1
        sha = hashlib.sha256(body).hexdigest()
        fetched_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        body_path.write_bytes(body)
        meta_path.write_text(
            json.dumps(
                {
                    "url": url,
                    "sha256": sha,
                    "fetched_at": fetched_at,
                    "http_status": http_status,
                    "content_type": content_type,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return CachedResponse(
            url=url,
            body=body,
            sha256=sha,
            fetched_at=fetched_at,
            http_status=http_status,
            content_type=content_type,
            from_cache=False,
        )


# ---------------------------------------------------------------------------
# Pure-Python Gameta JS / HTML Parsers
# ---------------------------------------------------------------------------


def _unescape_js_string(raw: str) -> str:
    """Unescape a JS string/template literal cleanly without mangling UTF-8."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "\\" and i + 1 < n:
            nxt = raw[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
            elif nxt == "r":
                out.append("\r")
                i += 2
            elif nxt == "t":
                out.append("\t")
                i += 2
            elif nxt == "u" and i + 6 <= n and re.fullmatch(r"[0-9a-fA-F]{4}", raw[i + 2 : i + 6]):
                out.append(chr(int(raw[i + 2 : i + 6], 16)))
                i += 6
            elif nxt == "x" and i + 4 <= n and re.fullmatch(r"[0-9a-fA-F]{2}", raw[i + 2 : i + 4]):
                out.append(chr(int(raw[i + 2 : i + 4], 16)))
                i += 4
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _unescape_js_template_literal_for_json(raw: str) -> str:
    """Unescape the outer JS template literal wrapping ``JSON.parse(`...`)``."""
    out: list[str] = []
    i = 0
    n = len(raw)
    while i < n:
        if raw[i] == "\\" and i + 1 < n:
            out.append(raw[i + 1])
            i += 2
        else:
            out.append(raw[i])
            i += 1
    return "".join(out)


def _match_js_str_value(text: str, pos: int) -> tuple[str, int] | None:
    if pos >= len(text) or text[pos] not in ("`", '"', "'"):
        return None
    quote = text[pos]
    i = pos + 1
    n = len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return _unescape_js_string(text[pos + 1 : i]), i + 1
        i += 1
    return None


def parse_fauna_js(js_text: str) -> dict[str, Any]:
    """Parse ``fauna.json`` Nuxt chunk -> ``kinds`` dict (fish / bug / shore)."""
    m = re.search(r"kinds:JSON\.parse\(`(.*?)`\)(?:,|})", js_text, re.S)
    if not m:
        raise ValueError("Could not locate kinds:JSON.parse(`...`) in fauna chunk")
    return json.loads(_unescape_js_template_literal_for_json(m.group(1)))


def parse_mcnames_js(js_text: str) -> dict[int, str]:
    """Parse ``mcnames.json`` chunk -> ``{game_item_id: localized_name}``."""
    out: dict[int, str] = {}
    i = 0
    n = len(js_text)
    pattern = re.compile(r"(?:{|,)(\d+):")
    while i < n:
        m = pattern.search(js_text, i)
        if not m:
            break
        gid = int(m.group(1))
        parsed = _match_js_str_value(js_text, m.end())
        if parsed is None:
            i = m.end()
            continue
        val, next_i = parsed
        out[gid] = val.strip()
        i = next_i
    return out


def parse_omni_id_map(js_text: str) -> dict[str, int]:
    """Parse ``omni-*.json`` ``id:{key:int,...}`` mapping."""
    m = re.search(r"id:\{(.*?)\}", js_text, re.S)
    if not m:
        return {}
    block = m.group(1)
    out: dict[str, int] = {}
    for entry in re.finditer(r'(?:"([^"]+)"|\'([^\']+)\'|`([^`]+)`|([a-zA-Z0-9_./-]+)):(\d+(?:e\d+)?)', block):
        key = entry.group(1) or entry.group(2) or entry.group(3) or entry.group(4)
        val = int(float(entry.group(5)))
        if key:
            out[key] = val
    return out


def parse_omni_crop_js(js_text: str) -> dict[int, tuple[str, str]]:
    """Parse ``omni-crop.json`` ``gr:{crop_slug:[{i:id,n:`name`,...}]}`` -> ``{gid: (crop_slug, name)}``."""
    out: dict[int, tuple[str, str]] = {}
    gr_idx = js_text.find("gr:{")
    if gr_idx < 0:
        return out
    block = js_text[gr_idx + 4 :]
    for crop_m in re.finditer(r'(?:"([^"]+)"|([a-z0-9-]+)):\[(.*?)\]', block, re.S):
        crop_slug = crop_m.group(1) or crop_m.group(2)
        arr = crop_m.group(3)
        for item_m in re.finditer(r"i:(\d+),n:", arr):
            gid = int(item_m.group(1))
            parsed = _match_js_str_value(arr, item_m.end())
            if parsed is not None:
                out[gid] = (crop_slug, parsed[0].strip())
    return out


def parse_materials_js(js_text: str) -> tuple[list[str], dict[str, str]]:
    """Parse ``materials.json`` -> ``(group_heads, {slug: name})``."""
    heads: list[str] = []
    for hm in re.finditer(r"head:", js_text):
        parsed = _match_js_str_value(js_text, hm.end())
        if parsed is not None and parsed[0].strip():
            heads.append(parsed[0].strip())

    slug_to_name: dict[str, str] = {}
    # Materials items have {name:`...`,slug:`...`,icon:`...`,desc:...}
    # Careful: nested `furn:[{name:`...`,slug:`...`}]` also have name/slug!
    # Top-level materials always have `,desc:` right after `icon:`!
    for m in re.finditer(r"\{name:", js_text):
        p_name = _match_js_str_value(js_text, m.end())
        if p_name is None:
            continue
        name, pos = p_name
        if not js_text.startswith(",slug:", pos):
            continue
        p_slug = _match_js_str_value(js_text, pos + 6)
        if p_slug is None:
            continue
        slug, pos2 = p_slug
        # Distinguish material items from nested furniture items by checking for `,desc:` shortly after
        window = js_text[pos2 : pos2 + 120]
        if ",desc:" in window and slug not in slug_to_name:
            slug_to_name[slug] = name.strip()
    return heads, slug_to_name


def parse_trees_js(js_text: str) -> tuple[dict[str, str], dict[str, str]]:
    """Parse ``trees.json`` -> ``({tree_slug: tree_name}, {tree_slug: fruit_name})``."""
    trees: dict[str, str] = {}
    fruits: dict[str, str] = {}
    for m in re.finditer(r"\{slug:", js_text):
        p_slug = _match_js_str_value(js_text, m.end())
        if p_slug is None:
            continue
        slug, pos = p_slug
        if not js_text.startswith(",name:", pos):
            continue
        p_name = _match_js_str_value(js_text, pos + 6)
        if p_name is None:
            continue
        name, pos2 = p_name
        trees[slug] = name.strip()
        # Check for fruit:{name:`...`} before next `{slug:`
        next_entry = js_text.find("{slug:", pos2)
        chunk = js_text[pos2 : next_entry if next_entry > 0 else pos2 + 400]
        fm = re.search(r"fruit:\{name:", chunk)
        if fm:
            p_fname = _match_js_str_value(chunk, fm.end())
            if p_fname is not None and p_fname[0].strip():
                fruits[slug] = p_fname[0].strip()
    return trees, fruits


def parse_flowers_js(js_text: str) -> dict[str, str]:
    """Parse ``flowers.json`` -> ``{icon_path: flower_name}``."""
    out: dict[str, str] = {}
    for m in re.finditer(r"\{name:", js_text):
        p_name = _match_js_str_value(js_text, m.end())
        if p_name is None:
            continue
        name, pos = p_name
        if not js_text.startswith(",icon:", pos):
            continue
        p_icon = _match_js_str_value(js_text, pos + 6)
        if p_icon is None:
            continue
        icon, _ = p_icon
        if icon.startswith("/pp/"):
            out[icon] = name.strip()
    return out


def parse_slug_name_js(js_text: str) -> dict[str, str]:
    """Parse slug->name pairs from standard Gameta domain chunks."""
    out: dict[str, str] = {}
    # Pattern A: {slug:`...`,name:`...`}
    for m in re.finditer(r"\{slug:", js_text):
        p_slug = _match_js_str_value(js_text, m.end())
        if p_slug is None:
            continue
        slug, pos = p_slug
        if not js_text.startswith(",name:", pos):
            continue
        p_name = _match_js_str_value(js_text, pos + 6)
        if p_name is not None and slug not in out:
            out[slug] = p_name[0].strip()
    # Pattern B: {name:`...`,slug:`...`}
    for m in re.finditer(r"\{name:", js_text):
        p_name = _match_js_str_value(js_text, m.end())
        if p_name is None:
            continue
        name, pos = p_name
        if not js_text.startswith(",slug:", pos):
            continue
        p_slug = _match_js_str_value(js_text, pos + 6)
        if p_slug is not None and p_slug[0] not in out:
            out[p_slug[0]] = name.strip()
    # Pattern C: guides use {slug:`...`,title:`...`} or {title:`...`,slug:`...`}
    if not out:
        for m in re.finditer(r"\{slug:", js_text):
            p_slug = _match_js_str_value(js_text, m.end())
            if p_slug is None:
                continue
            slug, pos = p_slug
            tm = re.search(r",title:", js_text[pos : pos + 120])
            if tm:
                p_title = _match_js_str_value(js_text, pos + tm.end())
                if p_title is not None and slug not in out:
                    out[slug] = p_title[0].strip()
    return out


def parse_recipe_ingredient_categories(js_text: str) -> dict[str, str]:
    """Extract verified generic Fruit / Mushroom / Flower labels from canonical recipes."""
    targets = {
        "aromatic-fruit-tea": ("fruit", 0),
        "mushroom-soup": ("mushroom", 0),
        "blissful-floral-and-fruit-tea": ("flower", 1),
    }
    found: dict[str, str] = {}
    for slug, (label_key, ing_idx) in targets.items():
        marker = f"slug:`{slug}`"
        idx = js_text.find(marker)
        if idx < 0:
            marker = f'slug:"{slug}"'
            idx = js_text.find(marker)
        if idx < 0:
            continue
        window = js_text[idx : idx + 800]
        im = re.search(r"ings:\[(.*?)\]", window, re.S)
        if not im:
            continue
        ings_block = im.group(1)
        names: list[str] = []
        for nm in re.finditer(r"\{name:", ings_block):
            parsed = _match_js_str_value(ings_block, nm.end())
            if parsed is not None:
                names.append(parsed[0].strip())
        if len(names) > ing_idx and names[ing_idx]:
            found[label_key] = names[ing_idx]
    return found


def parse_detail_frows(page_html: str) -> list[tuple[str, str]]:
    """Extract ``(label, value)`` pairs from Gameta's ``<div class="frow">`` table."""
    rows: list[tuple[str, str]] = []
    for m in re.finditer(
        r'<div class="frow">\s*<span class="fk"[^>]*>(.*?)</span>\s*<span class="fv"[^>]*>(.*?)</span>\s*</div>',
        page_html,
        re.S,
    ):
        fk = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(1))).split())
        fv = " ".join(html_lib.unescape(re.sub(r"<[^>]+>", " ", m.group(2))).split())
        if fk or fv:
            rows.append((fk, fv))
    return rows


# ---------------------------------------------------------------------------
# Gameta Endpoint Discovery & 15-Locale Fetcher
# ---------------------------------------------------------------------------


def discover_gameta_endpoints(client: PoliteGametaClient) -> dict[str, Any]:
    """Discover Nuxt data loader map, _i18n hash, and hreflang URLs from root page."""
    root_resp = client.get(f"{GAMETA_BASE}/fish/")
    root_html = root_resp.text

    hreflangs = dict(re.findall(r'hreflang="([^"]+)"\s+href="([^"]+)"', root_html))
    scripts = sorted(set(re.findall(r"/_nuxt/([A-Za-z0-9_-]+\.js)", root_html)))

    entry_match = re.search(r'"#entry"\s*:\s*"/petit-planet/_nuxt/([^"]+\.js)"', root_html)
    entry_script = entry_match.group(1) if entry_match else None

    i18n_hashes: dict[str, str] = {}
    if entry_script:
        entry_js = client.get(f"{GAMETA_BASE}/_nuxt/{entry_script}").text
        im = re.search(r"`/_i18n`,\{([^}]+)\}", entry_js)
        if im:
            for pair in re.finditer(r'(?:"([^"]+)"|([a-zA-Z-]+)):`([a-f0-9]+)`', im.group(1)):
                loc_code = pair.group(1) or pair.group(2)
                i18n_hashes[loc_code] = pair.group(3)

    data_chunks: dict[str, str] = {}
    loader_script: str | None = None
    for sc in scripts:
        if sc == entry_script:
            continue
        js = client.get(f"{GAMETA_BASE}/_nuxt/{sc}").text
        pairs = re.findall(
            r'"\.\./data/([^"]+\.json)"\s*:\s*\(\)\s*=>\s*n\(\(\)\s*=>\s*import\(`\./([^`]+\.js)`\)',
            js,
        )
        if len(pairs) >= 100:
            loader_script = sc
            data_chunks = dict(pairs)
            break

    if not data_chunks:
        raise RuntimeError("Failed to discover Gameta Nuxt data loader chunk")
    if not i18n_hashes:
        raise RuntimeError("Failed to discover Gameta _i18n messages hash")

    return {
        "root_url": root_resp.url,
        "root_sha256": root_resp.sha256,
        "root_fetched_at": root_resp.fetched_at,
        "hreflangs": hreflangs,
        "entry_script": entry_script,
        "loader_script": loader_script,
        "i18n_hashes": i18n_hashes,
        "data_chunks": data_chunks,
    }


def _fetch_chunk(
    client: PoliteGametaClient,
    data_chunks: Mapping[str, str],
    key: str,
) -> CachedResponse | None:
    chunk_file = data_chunks.get(key)
    if not chunk_file:
        return None
    return client.get(f"{GAMETA_BASE}/_nuxt/{chunk_file}")


def fetch_all_gameta_locales(
    client: PoliteGametaClient,
    *,
    locales: tuple[str, ...] | None = None,
) -> dict[str, Any]:
    """Fetch all required Gameta chunks, _i18n messages, and habitat detail pages."""
    endpoints = discover_gameta_endpoints(client)
    data_chunks = endpoints["data_chunks"]
    i18n_hashes = endpoints["i18n_hashes"]

    # Shared omni slug/icon -> game_item_id maps (IDs are language-invariant)
    omni_material_ids = parse_omni_id_map(_fetch_chunk(client, data_chunks, "omni-material.json").text)
    omni_flower_icon_ids = parse_omni_id_map(_fetch_chunk(client, data_chunks, "omni-flower.json").text)
    omni_tree_ids = parse_omni_id_map(_fetch_chunk(client, data_chunks, "omni-tree.json").text)

    wanted = set(locales) if locales is not None else {spec[0] for spec in GAMETA_LOCALE_SPECS}
    per_locale: dict[str, dict[str, Any]] = {}

    for pep_lang, url_pfx, data_pfx, i18n_code, hreflang in GAMETA_LOCALE_SPECS:
        if pep_lang not in wanted:
            continue
        page_base = f"{GAMETA_BASE}/{url_pfx}" if url_pfx else f"{GAMETA_BASE}/"

        # 1. Official _i18n messages.json
        msg_hash = i18n_hashes.get(i18n_code) or next(iter(i18n_hashes.values()))
        msg_resp = client.get(f"{GAMETA_BASE}/_i18n/{msg_hash}/{i18n_code}/messages.json")
        msg_payload = json.loads(msg_resp.text).get(i18n_code, {})

        # 2. Core domain data chunks
        domain_files = (
            "fauna.json",
            "mcnames.json",
            "materials.json",
            "trees.json",
            "flowers.json",
            "crops.json",
            "omni-crop.json",
            "recipes.json",
            "furniture.json",
            "clothes.json",
            "outfits.json",
            "neighbors.json",
            "events.json",
            "guides.json",
        )
        responses: dict[str, CachedResponse] = {}
        for fname in domain_files:
            key = f"{data_pfx}{fname}" if data_pfx else fname
            resp = _fetch_chunk(client, data_chunks, key)
            if resp is not None:
                responses[fname] = resp

        fauna_kinds = parse_fauna_js(responses["fauna.json"].text)
        mcnames = parse_mcnames_js(responses["mcnames.json"].text)
        mat_heads, materials_by_slug = parse_materials_js(responses["materials.json"].text)
        trees_by_slug, tree_fruits_by_slug = parse_trees_js(responses["trees.json"].text)
        flowers_by_icon = parse_flowers_js(responses["flowers.json"].text)
        crops_by_slug = parse_slug_name_js(responses["crops.json"].text)
        omni_crops_by_gid = parse_omni_crop_js(responses["omni-crop.json"].text)
        recipes_by_slug = parse_slug_name_js(responses["recipes.json"].text)
        recipe_ing_cats = parse_recipe_ingredient_categories(responses["recipes.json"].text)
        furniture_by_slug = parse_slug_name_js(responses["furniture.json"].text)
        clothes_by_slug = parse_slug_name_js(responses["clothes.json"].text)
        outfits_by_slug = parse_slug_name_js(responses["outfits.json"].text)
        neighbors_by_slug = parse_slug_name_js(responses["neighbors.json"].text)
        events_by_slug = parse_slug_name_js(responses["events.json"].text)
        guides_by_slug = parse_slug_name_js(responses["guides.json"].text)

        # Build slug lookup tables for fauna + game_item_id tables for materials/flowers/fruits
        fauna_slugs: dict[str, dict[str, str]] = {"fish": {}, "bug": {}, "shore": {}}
        fauna_times: dict[str, str] = {}
        fauna_habitat_heads: dict[str, str] = {}
        for kind in ("fish", "bug", "shore"):
            for group in fauna_kinds[kind]["groups"]:
                fauna_habitat_heads[f"{kind}:{group['key']}"] = str(group.get("head") or "").strip()
                for item in group["list"]:
                    fauna_slugs[kind][item["slug"]] = str(item["name"]).strip()
                    tk = item.get("tk")
                    tm = str(item.get("time") or "").strip()
                    if tk and tm and tk not in fauna_times:
                        fauna_times[tk] = tm

        materials_by_gid: dict[int, tuple[str, str]] = {}
        for slug, gid in omni_material_ids.items():
            if slug in materials_by_slug:
                materials_by_gid[gid] = (slug, materials_by_slug[slug])

        flowers_by_gid: dict[int, str] = {}
        for icon_path, gid in omni_flower_icon_ids.items():
            if icon_path in flowers_by_icon:
                flowers_by_gid[gid] = flowers_by_icon[icon_path]

        fruits_by_gid: dict[int, tuple[str, str]] = {}
        for tree_slug, gid in TREE_FRUIT_ITEM_IDS.items():
            if tree_slug in tree_fruits_by_slug:
                fruits_by_gid[gid] = (tree_slug, tree_fruits_by_slug[tree_slug])

        trees_by_gid: dict[int, tuple[str, str]] = {}
        for tree_slug, gid in omni_tree_ids.items():
            if tree_slug in trees_by_slug:
                trees_by_gid[gid] = (tree_slug, trees_by_slug[tree_slug])

        # 3. Fetch 14 representative creature detail pages for standalone habitats, All Year, Rain, Snow, Any Weather
        detail_terms: dict[str, str] = {}
        detail_provenance: dict[str, dict[str, str]] = {}
        for probe_key, section, slug in HABITAT_DETAIL_PROBES:
            detail_url = f"{page_base}{section}/{slug}/"
            dresp = client.get(detail_url)
            frows = parse_detail_frows(dresp.text)
            if len(frows) >= 4:
                habitat_val = frows[0][1]
                season_val = frows[2][1]
                weather_val = frows[3][1]
                if probe_key == "snow_weather":
                    detail_terms["weather.snow"] = weather_val
                else:
                    detail_terms[f"habitat.{probe_key}"] = habitat_val
                if probe_key == "river":
                    detail_terms["season.all_year"] = season_val
                    detail_terms["weather.any"] = weather_val
                elif probe_key == "mountain_lake":
                    detail_terms["weather.rain"] = weather_val
                detail_provenance[probe_key] = {
                    "url": detail_url,
                    "sha256": dresp.sha256,
                    "fetched_at": dresp.fetched_at,
                }

        per_locale[pep_lang] = {
            "pep_lang": pep_lang,
            "url_prefix": url_pfx,
            "data_prefix": data_pfx,
            "i18n_code": i18n_code,
            "hreflang": hreflang,
            "page_base": page_base,
            "messages_resp": msg_resp,
            "messages": msg_payload,
            "responses": responses,
            "fauna_slugs": fauna_slugs,
            "fauna_times": fauna_times,
            "fauna_habitat_heads": fauna_habitat_heads,
            "mcnames": mcnames,
            "material_heads": mat_heads,
            "materials_by_slug": materials_by_slug,
            "materials_by_gid": materials_by_gid,
            "trees_by_slug": trees_by_slug,
            "trees_by_gid": trees_by_gid,
            "fruits_by_gid": fruits_by_gid,
            "flowers_by_gid": flowers_by_gid,
            "crops_by_slug": crops_by_slug,
            "omni_crops_by_gid": omni_crops_by_gid,
            "recipes_by_slug": recipes_by_slug,
            "recipe_ing_cats": recipe_ing_cats,
            "furniture_by_slug": furniture_by_slug,
            "clothes_by_slug": clothes_by_slug,
            "outfits_by_slug": outfits_by_slug,
            "neighbors_by_slug": neighbors_by_slug,
            "events_by_slug": events_by_slug,
            "guides_by_slug": guides_by_slug,
            "detail_terms": detail_terms,
            "detail_provenance": detail_provenance,
        }

    return {
        "endpoints": endpoints,
        "omni_material_ids": omni_material_ids,
        "omni_flower_icon_ids": omni_flower_icon_ids,
        "omni_tree_ids": omni_tree_ids,
        "locales": per_locale,
    }


# ---------------------------------------------------------------------------
# Strict Slug / ID Entity Resolver (ZERO String Similarity)
# ---------------------------------------------------------------------------


def _parse_gameta_canonical_id(canonical_id: str) -> tuple[str, str] | None:
    """Return ``(section, slug)`` iff ``canonical_id`` is a ``gameta::`` slug ID."""
    m = re.fullmatch(r"gameta::petit-planet:[^:]+:([^:]+):(.+)", canonical_id or "")
    if not m:
        return None
    return m.group(1), m.group(2)


def resolve_entity_from_gameta(
    entity: Mapping[str, Any],
    loc_data: Mapping[str, Any],
) -> tuple[str, list[str], str, str, str] | None:
    """Resolve ``(name, aliases, source_url, fetched_at, sha256)`` strictly by slug or exact ``game_item_id``.

    Returns ``None`` if neither a Gameta slug nor an exact numeric ``game_item_id``
    matches. Never uses string similarity or cross-language fuzzy matching.
    """
    cid = str(entity["canonical_id"])
    domain = str(entity["domain"])
    gid = entity.get("game_item_id")
    page_base: str = loc_data["page_base"]
    responses: Mapping[str, CachedResponse] = loc_data["responses"]
    mcnames: Mapping[int, str] = loc_data["mcnames"]

    primary: tuple[str, str, CachedResponse] | None = None
    extra_names: list[str] = []

    # 1. Strict Gameta slug match from canonical_id
    parsed_cid = _parse_gameta_canonical_id(cid)
    if parsed_cid is not None:
        section, slug = parsed_cid
        if section == "fish" and slug in loc_data["fauna_slugs"]["fish"]:
            primary = (loc_data["fauna_slugs"]["fish"][slug], f"{page_base}fish/{slug}/", responses["fauna.json"])
        elif section == "bugs" and slug in loc_data["fauna_slugs"]["bug"]:
            primary = (loc_data["fauna_slugs"]["bug"][slug], f"{page_base}bugs/{slug}/", responses["fauna.json"])
        elif section == "shore-creatures" and slug in loc_data["fauna_slugs"]["shore"]:
            primary = (loc_data["fauna_slugs"]["shore"][slug], f"{page_base}shore-creatures/{slug}/", responses["fauna.json"])
        elif section == "trees" and slug in loc_data["trees_by_slug"]:
            primary = (loc_data["trees_by_slug"][slug], f"{page_base}trees/{slug}/", responses["trees.json"])
        elif section == "crops" and slug in loc_data["crops_by_slug"]:
            primary = (loc_data["crops_by_slug"][slug], f"{page_base}crops/{slug}/", responses["crops.json"])
        elif section == "recipes" and slug in loc_data["recipes_by_slug"]:
            primary = (loc_data["recipes_by_slug"][slug], f"{page_base}recipes/{slug}/", responses["recipes.json"])
        elif section == "furniture" and slug in loc_data["furniture_by_slug"]:
            primary = (loc_data["furniture_by_slug"][slug], f"{page_base}furniture/{slug}/", responses["furniture.json"])
        elif section == "clothes" and slug in loc_data["clothes_by_slug"]:
            primary = (loc_data["clothes_by_slug"][slug], f"{page_base}clothes/{slug}/", responses["clothes.json"])
        elif section == "outfits" and slug in loc_data["outfits_by_slug"]:
            primary = (loc_data["outfits_by_slug"][slug], f"{page_base}outfits/{slug}/", responses["outfits.json"])
        elif section == "neighbors" and slug in loc_data["neighbors_by_slug"]:
            primary = (loc_data["neighbors_by_slug"][slug], f"{page_base}neighbors/{slug}/", responses["neighbors.json"])
        elif section == "events" and slug in loc_data["events_by_slug"]:
            primary = (loc_data["events_by_slug"][slug], f"{page_base}events/{slug}/", responses["events.json"])
        elif section == "guides" and slug in loc_data["guides_by_slug"]:
            primary = (loc_data["guides_by_slug"][slug], f"{page_base}guides/{slug}/", responses["guides.json"])

    # 2. Strict exact numeric game_item_id match
    if gid is not None:
        gid_int = int(gid)
        if primary is None:
            if gid_int in loc_data["materials_by_gid"]:
                _slug, name = loc_data["materials_by_gid"][gid_int]
                primary = (name, f"{page_base}materials/", responses["materials.json"])
            elif gid_int in loc_data["flowers_by_gid"]:
                primary = (loc_data["flowers_by_gid"][gid_int], f"{page_base}flowers/", responses["flowers.json"])
            elif gid_int in loc_data["fruits_by_gid"]:
                tree_slug, name = loc_data["fruits_by_gid"][gid_int]
                primary = (name, f"{page_base}trees/{tree_slug}/", responses["trees.json"])
            elif gid_int in loc_data["omni_crops_by_gid"]:
                crop_slug, name = loc_data["omni_crops_by_gid"][gid_int]
                primary = (name, f"{page_base}crops/{crop_slug}/", responses["omni-crop.json"])
            elif gid_int in loc_data["trees_by_gid"]:
                tree_slug, name = loc_data["trees_by_gid"][gid_int]
                primary = (name, f"{page_base}trees/{tree_slug}/", responses["trees.json"])
            elif gid_int in mcnames:
                domain_url = {
                    "crops": f"{page_base}crops/",
                    "flowers": f"{page_base}flowers/",
                    "materials": f"{page_base}materials/",
                    "wood": f"{page_base}materials/",
                    "shells": f"{page_base}materials/",
                    "fruits": f"{page_base}trees/",
                    "trees": f"{page_base}trees/",
                    "luca_fruits": f"{page_base}luca-arbor/",
                    "recipes": f"{page_base}recipes/",
                    "furniture": f"{page_base}furniture/",
                    "outfits": f"{page_base}clothes/",
                }.get(domain, page_base)
                primary = (mcnames[gid_int], domain_url, responses["mcnames.json"])

        # Collect distinct Gameta alias if mcnames gives a secondary variant for the exact same ID
        if primary is not None and gid_int in mcnames:
            alt = mcnames[gid_int].strip()
            if alt and alt != primary[0]:
                extra_names.append(alt)

    if primary is None or not primary[0].strip():
        return None
    name, source_url, resp = primary
    aliases = sorted(set(a for a in extra_names if a and a != name))
    return name.strip(), aliases, source_url, resp.fetched_at, resp.sha256


# ---------------------------------------------------------------------------
# Active HUD Entity Identification & Database Import
# ---------------------------------------------------------------------------


def collect_active_hud_entities(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return the exact active catalog entities recognized by ``ActivityBannerRecognizer``."""
    rows = conn.execute(
        """SELECT id, canonical_id, canonical_name, domain, entity_kind, category,
                  game_item_id, verification_status
             FROM catalog_entities
            WHERE active=1 AND verification_status NOT IN ('stale','conflict')
            ORDER BY domain, canonical_id"""
    ).fetchall()
    hud: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        cats = ActivityBannerRecognizer._gather_categories(d)
        if d["domain"] in {"fish", "insects", "shore_creatures"} or len(cats) == 1:
            d["hud_groups"] = sorted(cats) if cats else [d["domain"]]
            hud.append(d)
    return hud


def apply_entity_i18n_to_db(
    conn: sqlite3.Connection,
    fetched: Mapping[str, Any],
) -> dict[str, Any]:
    """Populate ``entity_i18n`` in ``conn`` and compute exact per-locale coverage."""
    migrate(conn)
    all_active = [
        dict(r)
        for r in conn.execute(
            "SELECT id, canonical_id, canonical_name, domain, game_item_id FROM catalog_entities WHERE active=1 ORDER BY id"
        ).fetchall()
    ]
    hud_entities = collect_active_hud_entities(conn)
    hud_ids = {row["id"] for row in hud_entities}
    hud_by_id = {row["id"]: row for row in hud_entities}

    # Existing verified catalog_entity_aliases (used by vi & en for the 21 non-Gameta HUD entities)
    existing_alias_langs: dict[int, set[str]] = defaultdict(set)
    for r in conn.execute(
        "SELECT catalog_entity_id, lower(locale) AS loc FROM catalog_entity_aliases WHERE alias IS NOT NULL AND trim(alias) != ''"
    ):
        existing_alias_langs[int(r["catalog_entity_id"])].add(str(r["loc"]))

    # Clear & repopulate entity_i18n cleanly inside a single transaction
    conn.execute("DELETE FROM entity_i18n")

    en_hud_names: dict[int, str] = {}
    coverage: dict[str, dict[str, Any]] = {}
    samples: dict[str, list[dict[str, str]]] = {}

    # Process en first so we can measure English-identical counts transparently
    ordered_langs = ["en"] + [lang for lang in fetched["locales"] if lang != "en"]
    for lang in ordered_langs:
        loc_data = fetched["locales"][lang]
        rows_to_insert: list[tuple[int, str, str, str | None, str, str, str]] = []
        hud_from_gameta: dict[int, tuple[str, str]] = {}
        by_domain_counts: Counter[str] = Counter()

        for ent in all_active:
            resolved = resolve_entity_from_gameta(ent, loc_data)
            if resolved is None:
                continue
            name, aliases, source_url, fetched_at, sha256 = resolved
            aliases_json = json.dumps(aliases, ensure_ascii=False) if aliases else None
            rows_to_insert.append((ent["id"], lang, name, aliases_json, source_url, fetched_at, sha256))
            by_domain_counts[ent["domain"]] += 1
            if ent["id"] in hud_ids:
                hud_from_gameta[ent["id"]] = (name, source_url)

        conn.executemany(
            """INSERT INTO entity_i18n (entity_id, lang, name, aliases, source_url, fetched_at, sha256)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            rows_to_insert,
        )

        if lang == "en":
            en_hud_names = {eid: val[0] for eid, val in hud_from_gameta.items()}

        # Compute total active HUD coverage:
        # Gameta entity_i18n rows OR pre-existing verified catalog_entity_aliases for that exact lang
        hud_covered_ids = set(hud_from_gameta.keys())
        for eid in hud_ids:
            if lang.lower() in existing_alias_langs.get(eid, set()):
                hud_covered_ids.add(eid)

        missing_hud = sorted(
            (
                {
                    "canonical_id": hud_by_id[eid]["canonical_id"],
                    "canonical_name": hud_by_id[eid]["canonical_name"],
                    "domain": hud_by_id[eid]["domain"],
                    "game_item_id": hud_by_id[eid]["game_item_id"],
                }
                for eid in (hud_ids - hud_covered_ids)
            ),
            key=lambda x: (x["domain"], x["canonical_id"]),
        )
        same_as_en = sum(
            1 for eid, (nm, _) in hud_from_gameta.items()
            if lang != "en" and en_hud_names.get(eid) == nm
        )

        # Deterministic 5-entity sample across fauna + gather domains
        rng = random.Random(f"pep-hud-sample-20261224-{lang}")
        sample_pool = [
            (hud_by_id[eid]["canonical_id"], hud_by_id[eid]["domain"], nm, url)
            for eid, (nm, url) in sorted(hud_from_gameta.items())
        ]
        chosen = rng.sample(sample_pool, min(5, len(sample_pool)))
        samples[lang] = [
            {"canonical_id": cid, "domain": dom, "name": nm, "source_url": url}
            for cid, dom, nm, url in chosen
        ]

        is_complete_hud = len(hud_covered_ids) == len(hud_ids)
        coverage[lang] = {
            "lang": lang,
            "hud_covered": len(hud_covered_ids),
            "hud_from_gameta": len(hud_from_gameta),
            "hud_total": len(hud_ids),
            "hud_pct": round(100.0 * len(hud_covered_ids) / len(hud_ids), 2) if hud_ids else 0.0,
            "full_catalog_covered": len(rows_to_insert),
            "full_catalog_total": len(all_active),
            "hud_same_as_en": same_as_en,
            "missing_hud_count": len(missing_hud),
            "missing_hud_entities": missing_hud,
            "by_domain": dict(sorted(by_domain_counts.items())),
            "status": STATUS_VERIFIED if is_complete_hud else STATUS_COMMUNITY_PENDING,
        }

    conn.commit()
    return {
        "hud_total": len(hud_ids),
        "full_catalog_total": len(all_active),
        "coverage": coverage,
        "samples": samples,
    }


# ---------------------------------------------------------------------------
# Locale JSON Generation (Verified Game Terms vs "origin": "app_ui")
# ---------------------------------------------------------------------------


def _msg_get(messages: Mapping[str, Any], dotted_key: str) -> str | None:
    cur: Any = messages
    for part in dotted_key.split("."):
        if not isinstance(cur, Mapping):
            return None
        cur = cur.get(part)
    return cur.strip() if isinstance(cur, str) and cur.strip() else None


def extract_gameta_hud_labels(loc_data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Extract all HUD game category, habitat, season, weather, and time labels from Gameta."""
    msg = loc_data["messages"]
    dt = loc_data["detail_terms"]
    ft = loc_data["fauna_times"]
    mc = loc_data["mcnames"]
    rc = loc_data["recipe_ing_cats"]
    mat_heads: list[str] = loc_data["material_heads"]
    trees = loc_data["trees_by_slug"]

    def game_entry(value: str | None, source_key: str) -> dict[str, str] | None:
        if not value or not str(value).strip():
            return None
        return {"value": str(value).strip(), "origin": "gameta", "source": source_key}

    # Gather categories from Gameta verified labels
    ore_label = _msg_get(msg, "ss.sk1") or (mat_heads[1] if len(mat_heads) > 1 else None)
    fruit_label = rc.get("fruit") or _msg_get(msg, "pl.fruit")
    flower_label = _msg_get(msg, "pl.flowers.crumb") or rc.get("flower")
    mushroom_label = rc.get("mushroom")

    fauna = {
        "fish": game_entry(_msg_get(msg, "fa.fish.crumb"), "gameta._i18n.fa.fish.crumb"),
        "shellfish": game_entry(_msg_get(msg, "fa.shore.crumb"), "gameta._i18n.fa.shore.crumb"),
        "insect": game_entry(_msg_get(msg, "fa.bug.crumb"), "gameta._i18n.fa.bug.crumb"),
    }
    gather = {
        "wood": game_entry(_msg_get(msg, "tre.wood"), "gameta._i18n.tre.wood"),
        "sap": game_entry(mc.get(30031), "gameta.materials.tree-sap"),
        "ore": game_entry(ore_label, "gameta._i18n.ss.sk1"),
        "fruit": game_entry(fruit_label, "gameta.recipes.aromatic-fruit-tea.ing0"),
        "flower": game_entry(flower_label, "gameta._i18n.pl.flowers.crumb"),
        "shell": game_entry(mc.get(42016), "gameta.mcnames.42016"),
        "coral": game_entry(mc.get(30051), "gameta.materials.coral-branch"),
        "mushroom": game_entry(mushroom_label, "gameta.recipes.mushroom-soup.ing0"),
        "weed": game_entry(trees.get("wildgrass"), "gameta.trees.wildgrass"),
    }
    conditions = {
        "all_year": game_entry(dt.get("season.all_year"), "gameta.detail.calico-koi.season"),
        "spring": game_entry(_msg_get(msg, "fa.season0"), "gameta._i18n.fa.season0"),
        "summer": game_entry(_msg_get(msg, "fa.season1"), "gameta._i18n.fa.season1"),
        "autumn": game_entry(_msg_get(msg, "fa.season2"), "gameta._i18n.fa.season2"),
        "winter": game_entry(_msg_get(msg, "fa.season3"), "gameta._i18n.fa.season3"),
        "spr": game_entry(_msg_get(msg, "fa.sea0"), "gameta._i18n.fa.sea0"),
        "sum": game_entry(_msg_get(msg, "fa.sea1"), "gameta._i18n.fa.sea1"),
        "aut": game_entry(_msg_get(msg, "fa.sea2"), "gameta._i18n.fa.sea2"),
        "win": game_entry(_msg_get(msg, "fa.sea3"), "gameta._i18n.fa.sea3"),
        "all_day": game_entry(ft.get("all"), "gameta.fauna.time.all"),
        "day": game_entry(ft.get("day") or _msg_get(msg, "fa.t.day"), "gameta._i18n.fa.t.day"),
        "night": game_entry(ft.get("night") or _msg_get(msg, "fa.t.night"), "gameta._i18n.fa.t.night"),
        "any_weather": game_entry(dt.get("weather.any"), "gameta.detail.calico-koi.weather"),
        "rain": game_entry(dt.get("weather.rain"), "gameta.detail.red-spotted-loach.weather"),
        "snow": game_entry(dt.get("weather.snow"), "gameta.detail.chum-salmon.weather"),
        "ocean": game_entry(dt.get("habitat.ocean"), "gameta.detail.yellowback-demoiselle.habitat"),
        "river": game_entry(dt.get("habitat.river"), "gameta.detail.calico-koi.habitat"),
        "mountain_lake": game_entry(dt.get("habitat.mountain_lake"), "gameta.detail.red-spotted-loach.habitat"),
        "plains_lake": game_entry(dt.get("habitat.plains_lake"), "gameta.detail.rice-fish.habitat"),
        "tidal_zone": game_entry(dt.get("habitat.tidal_zone"), "gameta.detail.pea-pebble-crab.habitat"),
        "air": game_entry(dt.get("habitat.air"), "gameta.detail.hummingbird-hawkmoth.habitat"),
        "trees": game_entry(dt.get("habitat.trees"), "gameta.detail.giant-hornet.habitat"),
        "ground": game_entry(dt.get("habitat.ground"), "gameta.detail.six-spot-ground-beetle.habitat"),
        "rock": game_entry(dt.get("habitat.rock"), "gameta.detail.giant-land-snail.habitat"),
        "flowers": game_entry(dt.get("habitat.flowers"), "gameta.detail.honey-bee.habitat"),
        "bushes": game_entry(dt.get("habitat.bushes"), "gameta.detail.mantis.habitat"),
        "cliff": game_entry(dt.get("habitat.cliff"), "gameta.detail.blizzard-leopard-gecko.habitat"),
        "crops": game_entry(dt.get("habitat.crops"), "gameta.detail.black-chafer-beetle.habitat"),
    }
    misc_game = {
        "coins": game_entry(_msg_get(msg, "fu.dough"), "gameta._i18n.fu.dough"),
        "star_code": game_entry(_msg_get(msg, "sc.nav"), "gameta._i18n.sc.nav"),
        "tier_common": game_entry(_msg_get(msg, "pl.k.normal"), "gameta._i18n.pl.k.normal"),
        "tier_grey": game_entry(_msg_get(msg, "dye.gray"), "gameta._i18n.dye.gray"),
    }
    return {
        "fauna": fauna,
        "gather": gather,
        "conditions": conditions,
        "misc_game": misc_game,
    }


def _wrap_app_ui(mapping: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in mapping.items():
        if isinstance(val, Mapping):
            if "value" in val and "origin" in val:
                out[key] = dict(val)
            else:
                out[key] = _wrap_app_ui(val)
        elif isinstance(val, str):
            out[key] = {"value": val, "origin": "app_ui"}
    return out


# App-only UI string translations (explicitly marked "origin": "app_ui" — NOT in-game Petit Planet terms).
# Keys here have no in-game equivalent (e.g. "Data folder", "Close to tray", "Check for updates",
# tray menu controls, overlay status badges). Listed in the Milestone 2 receipt for owner review.
APP_UI_STRINGS_BY_LOCALE: dict[str, dict[str, dict[str, str]]] = {
    "de": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Nur lesen · Sicher"},
        "status": {"game_attached": "Mit Petit Planet verbunden", "game_waiting": "Warte auf Spielstart", "overlay_running": "Overlay aktiv", "overlay_stopped": "Overlay gestoppt", "uid_locked": "Gesperrte UID: {uid}", "uid_waiting": "Warte auf automatische UID-Erkennung"},
        "status_bar": {"clock": "Uhr", "playtime": "Spielzeit", "stamina_current": "Ausdauer", "stamina_spent": "Verbrauchte Ausdauer", "telemetry": "System", "telemetry_unavailable": "nicht verfügbar"},
        "activity": {"title": "Aktivität", "unknown_owner": "Unbekannter Fänger", "foreign_owner": "Fang eines anderen Spielers", "signal_lost": "Signal verloren · Verbinde neu", "low_confidence": "Unzureichende Erkennungsdaten"},
        "tiers": {"purple": "Selten", "gold": "Gold"},
        "servers": {"asia": "Asia (UTC+8 · Reset 04:00)", "america": "America (UTC-5 · Reset 04:00)", "europe": "Europe (UTC+1 · Reset 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Reset 04:00)", "reset_info": "Täglicher Reset um {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Profile", "history": "Verlauf", "settings": "Einstellungen"},
        "profiles": {"section_live": "Spiel- & UID-Status", "section_list": "Erkannte UID-Profile", "section_editor": "Ausgewähltes Profil bearbeiten", "rescan_uid": "UID neu scannen", "rescan_sent": "UID-Rescan-Signal an Overlay gesendet.", "rescan_not_running": "Overlay läuft nicht — starte das Overlay zum UID-Scan.", "refresh": "Aktualisieren", "col_uid": "UID", "col_name": "Anzeigename", "col_server": "Server", "field_uid": "UID", "field_display_name": "Anzeigename", "field_server": "Server", "copy_star_code": "Kopieren", "copied_star_code": "Code in Zwischenablage kopiert.", "empty_star_code": "Dieses Profil hat noch keinen Code.", "save_profile": "Profil speichern", "saved_profile": "Profil für UID {uid} gespeichert.", "no_profiles": "Noch keine UID-Profile — starte Petit Planet zur automatischen Erkennung.", "select_prompt": "Wähle ein UID-Profil zum Bearbeiten aus."},
        "history": {"filter_uid": "UID-Profil", "filter_date": "Serverdatum", "all_uids": "Alle UIDs", "all_dates": "Alle Daten", "refresh": "Aktualisieren", "col_time": "Zeitraum", "col_duration": "Dauer", "col_stamina": "Ausdauer", "col_fauna": "Tiere", "col_gather": "Sammeln", "detail_title": "Sitzungsdetails", "detail_fauna": "Tiere", "detail_gather": "Sammeln (9 Kategorien)", "detail_items": "Aufgezeichnete Gegenstände", "col_item_name": "Name", "col_item_category": "Kategorie", "col_item_tier": "Stufe", "col_item_qty": "Menge", "empty_sessions": "Noch keine Sitzungen aufgezeichnet.", "empty_items": "Keine Gegenstände in dieser Sitzung.", "ongoing": "Aktiv"},
        "settings": {"section_appearance": "Sprache & Darstellung", "section_row3": "Zeile 3 — Sammel-Kategorien", "section_storage": "Datenordner", "section_behavior": "App-Verhalten", "section_updates": "Updates", "language": "Sprache", "language_pending_suffix": "Community ausstehend", "language_pending_note": "Einige Spielbegriffe warten noch auf Verifizierung; fehlende Einträge fallen sauber zurück.", "theme": "Design", "theme_dark": "Dunkel", "theme_light": "Hell", "theme_system": "System", "opacity": "Deckkraft", "show_row3": "Zeile 3 anzeigen (Sammeln)", "data_folder": "Aktiver Ordner", "choose_folder": "Ordner wählen...", "open_folder": "Ordner öffnen", "folder_updated": "Datenordner verschoben nach: {path}", "folder_error": "Datenordner konnte nicht geändert werden: {error}", "close_behavior": "Beim Schließen (X)", "close_to_tray": "In den System-Tray minimieren", "close_exit": "PEP HUD vollständig beenden", "start_with_windows": "Mit Windows starten", "start_with_windows_saved": "Windows-Autostart aktualisiert.", "current_version": "Aktuelle Version", "check_updates": "Nach Updates suchen", "checking_updates": "Suche nach neuer Version...", "up_to_date": "Du verwendest die neueste Version (v{version}).", "update_available": "Update v{latest} verfügbar ({asset}).", "update_error": "Update-Prüfung fehlgeschlagen (offline oder Netzwerkfehler).", "apply_update": "Jetzt aktualisieren", "saved_live": "Einstellungen direkt übernommen."},
        "tray": {"status_attached": "PEP HUD v{version} · Verbunden", "status_waiting": "PEP HUD v{version} · Warte", "open_manager": "PEP HUD öffnen", "toggle_theme": "Dunkel / Hell wechseln", "rescan_uid": "UID neu scannen", "open_data_folder": "Datenordner öffnen", "exit_app": "PEP HUD beenden"},
        "controls": {"start_overlay": "Overlay starten", "stop_overlay": "Overlay stoppen", "overlay_started": "Schreibgeschütztes Overlay gestartet (PID {pid}).", "overlay_already_running": "Overlay läuft bereits.", "overlay_stopped_ok": "Stopp-Signal an Overlay gesendet.", "overlay_not_running": "Overlay läuft derzeit nicht."},
    },
    "es": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Solo lectura · Seguro"},
        "status": {"game_attached": "Conectado a Petit Planet", "game_waiting": "Esperando al juego", "overlay_running": "Overlay activo", "overlay_stopped": "Overlay detenido", "uid_locked": "UID fijado: {uid}", "uid_waiting": "Esperando detección automática de UID"},
        "status_bar": {"clock": "Hora", "playtime": "Juego", "stamina_current": "Resistencia", "stamina_spent": "Resistencia usada", "telemetry": "Sistema", "telemetry_unavailable": "no disponible"},
        "activity": {"title": "Actividad", "unknown_owner": "Jugador desconocido", "foreign_owner": "Captura de otro jugador", "signal_lost": "Señal perdida · Reconectando", "low_confidence": "Evidencia de reconocimiento insuficiente"},
        "tiers": {"purple": "Raro", "gold": "Oro"},
        "servers": {"asia": "Asia (UTC+8 · Reinicio 04:00)", "america": "America (UTC-5 · Reinicio 04:00)", "europe": "Europe (UTC+1 · Reinicio 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Reinicio 04:00)", "reset_info": "Reinicio diario a las {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Perfiles", "history": "Historial", "settings": "Ajustes"},
        "profiles": {"section_live": "Estado del juego y UID", "section_list": "Perfiles UID detectados", "section_editor": "Editar perfil seleccionado", "rescan_uid": "Reescanear UID", "rescan_sent": "Señal de reescaneo de UID enviada al overlay.", "rescan_not_running": "El overlay no está activo — inícialo para escanear el UID.", "refresh": "Actualizar", "col_uid": "UID", "col_name": "Nombre", "col_server": "Servidor", "field_uid": "UID", "field_display_name": "Nombre", "field_server": "Servidor", "copy_star_code": "Copiar", "copied_star_code": "Código copiado al portapapeles.", "empty_star_code": "Este perfil aún no tiene código.", "save_profile": "Guardar perfil", "saved_profile": "Perfil guardado para UID {uid}.", "no_profiles": "Sin perfiles UID aún — abre Petit Planet para detectarlos.", "select_prompt": "Selecciona un perfil UID para editarlo."},
        "history": {"filter_uid": "Perfil UID", "filter_date": "Fecha del servidor", "all_uids": "Todos los UID", "all_dates": "Todas las fechas", "refresh": "Actualizar", "col_time": "Horario", "col_duration": "Duración", "col_stamina": "Resistencia", "col_fauna": "Fauna", "col_gather": "Recolección", "detail_title": "Detalles de la sesión", "detail_fauna": "Fauna", "detail_gather": "Recolección (9 categorías)", "detail_items": "Objetos registrados", "col_item_name": "Nombre", "col_item_category": "Categoría", "col_item_tier": "Calidad", "col_item_qty": "Cant.", "empty_sessions": "Aún no hay sesiones registradas.", "empty_items": "No hay objetos en esta sesión.", "ongoing": "Activa"},
        "settings": {"section_appearance": "Idioma y apariencia", "section_row3": "Fila 3 — Categorías de recolección", "section_storage": "Carpeta de datos", "section_behavior": "Comportamiento de la app", "section_updates": "Actualizaciones", "language": "Idioma", "language_pending_suffix": "Pendiente de comunidad", "language_pending_note": "Faltan algunos términos verificados del juego; se usa respaldo seguro.", "theme": "Tema", "theme_dark": "Oscuro", "theme_light": "Claro", "theme_system": "Sistema", "opacity": "Opacidad", "show_row3": "Mostrar fila 3 (Recolección)", "data_folder": "Carpeta activa", "choose_folder": "Elegir carpeta...", "open_folder": "Abrir carpeta", "folder_updated": "Carpeta de datos movida a: {path}", "folder_error": "No se pudo cambiar la carpeta de datos: {error}", "close_behavior": "Al cerrar (X)", "close_to_tray": "Ocultar en la bandeja del sistema", "close_exit": "Salir de PEP HUD por completo", "start_with_windows": "Iniciar con Windows", "start_with_windows_saved": "Inicio con Windows actualizado.", "current_version": "Versión actual", "check_updates": "Buscar actualizaciones", "checking_updates": "Buscando la última versión...", "up_to_date": "Tienes la última versión (v{version}).", "update_available": "Actualización v{latest} disponible ({asset}).", "update_error": "No se pudieron comprobar actualizaciones (sin conexión o error de red).", "apply_update": "Actualizar ahora", "saved_live": "Ajustes aplicados al instante."},
        "tray": {"status_attached": "PEP HUD v{version} · Conectado", "status_waiting": "PEP HUD v{version} · Esperando", "open_manager": "Abrir PEP HUD", "toggle_theme": "Cambiar Oscuro / Claro", "rescan_uid": "Reescanear UID", "open_data_folder": "Abrir carpeta de datos", "exit_app": "Salir de PEP HUD"},
        "controls": {"start_overlay": "Iniciar Overlay", "stop_overlay": "Detener Overlay", "overlay_started": "Overlay solo lectura iniciado (PID {pid}).", "overlay_already_running": "El overlay ya está activo.", "overlay_stopped_ok": "Señal de parada enviada al overlay.", "overlay_not_running": "El overlay no está en ejecución."},
    },
    "fr": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Lecture seule · Sûr"},
        "status": {"game_attached": "Connecté à Petit Planet", "game_waiting": "En attente du jeu", "overlay_running": "Overlay actif", "overlay_stopped": "Overlay arrêté", "uid_locked": "UID verrouillé : {uid}", "uid_waiting": "En attente de détection automatique de l'UID"},
        "status_bar": {"clock": "Heure", "playtime": "Jeu", "stamina_current": "Endurance", "stamina_spent": "Endurance utilisée", "telemetry": "Système", "telemetry_unavailable": "indisponible"},
        "activity": {"title": "Activité", "unknown_owner": "Joueur inconnu", "foreign_owner": "Prise d'un autre joueur", "signal_lost": "Signal perdu · Reconnexion", "low_confidence": "Preuve de reconnaissance insuffisante"},
        "tiers": {"purple": "Rare", "gold": "Or"},
        "servers": {"asia": "Asia (UTC+8 · Réinit. 04:00)", "america": "America (UTC-5 · Réinit. 04:00)", "europe": "Europe (UTC+1 · Réinit. 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Réinit. 04:00)", "reset_info": "Réinitialisation quotidienne à {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Profils", "history": "Historique", "settings": "Paramètres"},
        "profiles": {"section_live": "État du jeu et UID", "section_list": "Profils UID détectés", "section_editor": "Modifier le profil sélectionné", "rescan_uid": "Rescanner l'UID", "rescan_sent": "Signal de rescan UID envoyé à l'overlay.", "rescan_not_running": "L'overlay ne tourne pas — lancez-le pour scanner l'UID.", "refresh": "Actualiser", "col_uid": "UID", "col_name": "Nom affiché", "col_server": "Serveur", "field_uid": "UID", "field_display_name": "Nom affiché", "field_server": "Serveur", "copy_star_code": "Copier", "copied_star_code": "Code copié dans le presse-papiers.", "empty_star_code": "Ce profil n'a pas encore de code.", "save_profile": "Enregistrer", "saved_profile": "Profil enregistré pour l'UID {uid}.", "no_profiles": "Aucun profil UID — ouvrez Petit Planet pour la détection auto.", "select_prompt": "Sélectionnez un profil UID à modifier."},
        "history": {"filter_uid": "Profil UID", "filter_date": "Date serveur", "all_uids": "Tous les UID", "all_dates": "Toutes les dates", "refresh": "Actualiser", "col_time": "Plage horaire", "col_duration": "Durée", "col_stamina": "Endurance", "col_fauna": "Faune", "col_gather": "Récolte", "detail_title": "Détails de la session", "detail_fauna": "Faune", "detail_gather": "Récolte (9 catégories)", "detail_items": "Objets enregistrés", "col_item_name": "Nom", "col_item_category": "Catégorie", "col_item_tier": "Qualité", "col_item_qty": "Qté", "empty_sessions": "Aucune session enregistrée.", "empty_items": "Aucun objet dans cette session.", "ongoing": "En cours"},
        "settings": {"section_appearance": "Langue et apparence", "section_row3": "Ligne 3 — Catégories de récolte", "section_storage": "Dossier de données", "section_behavior": "Comportement de l'application", "section_updates": "Mises à jour", "language": "Langue", "language_pending_suffix": "En attente communauté", "language_pending_note": "Certains termes officiels restent à vérifier ; repli sûr actif.", "theme": "Thème", "theme_dark": "Sombre", "theme_light": "Clair", "theme_system": "Système", "opacity": "Opacité", "show_row3": "Afficher la ligne 3 (Récolte)", "data_folder": "Dossier actif", "choose_folder": "Choisir un dossier...", "open_folder": "Ouvrir le dossier", "folder_updated": "Dossier de données déplacé vers : {path}", "folder_error": "Impossible de changer le dossier de données : {error}", "close_behavior": "Bouton Fermer (X)", "close_to_tray": "Réduire dans la zone de notification", "close_exit": "Quitter complètement PEP HUD", "start_with_windows": "Démarrer avec Windows", "start_with_windows_saved": "Démarrage Windows mis à jour.", "current_version": "Version actuelle", "check_updates": "Vérifier les mises à jour", "checking_updates": "Recherche de la dernière version...", "up_to_date": "Vous utilisez la dernière version (v{version}).", "update_available": "Mise à jour v{latest} disponible ({asset}).", "update_error": "Impossible de vérifier les mises à jour (hors ligne ou erreur réseau).", "apply_update": "Mettre à jour", "saved_live": "Paramètres appliqués en direct."},
        "tray": {"status_attached": "PEP HUD v{version} · Connecté", "status_waiting": "PEP HUD v{version} · En attente", "open_manager": "Ouvrir PEP HUD", "toggle_theme": "Basculer Sombre / Clair", "rescan_uid": "Rescanner l'UID", "open_data_folder": "Ouvrir le dossier de données", "exit_app": "Quitter PEP HUD"},
        "controls": {"start_overlay": "Démarrer l'Overlay", "stop_overlay": "Arrêter l'Overlay", "overlay_started": "Overlay lecture seule démarré (PID {pid}).", "overlay_already_running": "L'overlay est déjà en cours.", "overlay_stopped_ok": "Signal d'arrêt envoyé à l'overlay.", "overlay_not_running": "L'overlay n'est pas actif."},
    },
    "id": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Hanya Baca · Aman"},
        "status": {"game_attached": "Terhubung ke Petit Planet", "game_waiting": "Menunggu game dibuka", "overlay_running": "Overlay berjalan", "overlay_stopped": "Overlay berhenti", "uid_locked": "UID terkunci: {uid}", "uid_waiting": "Menunggu deteksi UID otomatis"},
        "status_bar": {"clock": "Jam", "playtime": "Main", "stamina_current": "Stamina", "stamina_spent": "Stamina Terpakai", "telemetry": "Sistem", "telemetry_unavailable": "tidak tersedia"},
        "activity": {"title": "Aktivitas", "unknown_owner": "Pemain tidak dikenal", "foreign_owner": "Tangkapan pemain lain", "signal_lost": "Sinyal terputus · Menyambung ulang", "low_confidence": "Bukti pengenalan belum cukup"},
        "tiers": {"purple": "Langka", "gold": "Emas"},
        "servers": {"asia": "Asia (UTC+8 · Reset 04:00)", "america": "America (UTC-5 · Reset 04:00)", "europe": "Europe (UTC+1 · Reset 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Reset 04:00)", "reset_info": "Reset harian pukul {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Profil", "history": "Riwayat", "settings": "Pengaturan"},
        "profiles": {"section_live": "Status Game & UID", "section_list": "Profil UID Terdeteksi", "section_editor": "Edit Profil Terpilih", "rescan_uid": "Pindai Ulang UID", "rescan_sent": "Sinyal pindai ulang UID dikirim ke overlay.", "rescan_not_running": "Overlay belum berjalan — jalankan overlay untuk memindai UID.", "refresh": "Muat Ulang", "col_uid": "UID", "col_name": "Nama Tampilan", "col_server": "Server", "field_uid": "UID", "field_display_name": "Nama Tampilan", "field_server": "Server", "copy_star_code": "Salin", "copied_star_code": "Kode disalin ke papan klip.", "empty_star_code": "Profil ini belum memiliki kode.", "save_profile": "Simpan Profil", "saved_profile": "Profil untuk UID {uid} disimpan.", "no_profiles": "Belum ada profil UID — buka Petit Planet untuk deteksi otomatis.", "select_prompt": "Pilih profil UID dari daftar untuk mengedit."},
        "history": {"filter_uid": "Profil UID", "filter_date": "Tanggal Server", "all_uids": "Semua UID", "all_dates": "Semua Tanggal", "refresh": "Muat Ulang", "col_time": "Rentang Waktu", "col_duration": "Durasi", "col_stamina": "Stamina", "col_fauna": "Fauna", "col_gather": "Kumpul", "detail_title": "Detail Sesi Terpilih", "detail_fauna": "Fauna", "detail_gather": "Rincian Kumpul (9 Kategori)", "detail_items": "Item Tercatat", "col_item_name": "Nama Item", "col_item_category": "Kategori", "col_item_tier": "Tingkat", "col_item_qty": "Jml", "empty_sessions": "Belum ada sesi tercatat.", "empty_items": "Belum ada item pada sesi ini.", "ongoing": "Aktif"},
        "settings": {"section_appearance": "Bahasa & Tampilan", "section_row3": "Baris 3 — Kategori Kumpul", "section_storage": "Folder Data", "section_behavior": "Perilaku Aplikasi", "section_updates": "Pembaruan", "language": "Bahasa", "language_pending_suffix": "Menunggu Komunitas", "language_pending_note": "Sebagian istilah game masih menunggu verifikasi resmi; tampilan cadangan tetap aman.", "theme": "Tema", "theme_dark": "Gelap", "theme_light": "Terang", "theme_system": "Sistem", "opacity": "Opasitas", "show_row3": "Tampilkan Baris 3 (Kumpul)", "data_folder": "Folder Aktif", "choose_folder": "Pilih Folder...", "open_folder": "Buka Folder", "folder_updated": "Folder data dipindahkan ke: {path}", "folder_error": "Gagal memindahkan folder data: {error}", "close_behavior": "Aksi Tombol Tutup (X)", "close_to_tray": "Sembunyikan ke System Tray", "close_exit": "Keluar sepenuhnya dari PEP HUD", "start_with_windows": "Jalankan bersama Windows", "start_with_windows_saved": "Pengaturan mulai bersama Windows disimpan.", "current_version": "Versi Saat Ini", "check_updates": "Periksa Pembaruan", "checking_updates": "Memeriksa rilis terbaru...", "up_to_date": "Anda memakai versi terbaru (v{version}).", "update_available": "Pembaruan v{latest} tersedia ({asset}).", "update_error": "Gagal memeriksa pembaruan (offline atau kesalahan jaringan).", "apply_update": "Perbarui Sekarang", "saved_live": "Pengaturan diterapkan langsung."},
        "tray": {"status_attached": "PEP HUD v{version} · Terhubung", "status_waiting": "PEP HUD v{version} · Menunggu", "open_manager": "Buka PEP HUD", "toggle_theme": "Ubah Gelap / Terang", "rescan_uid": "Pindai Ulang UID", "open_data_folder": "Buka Folder Data", "exit_app": "Keluar PEP HUD"},
        "controls": {"start_overlay": "Jalankan Overlay", "stop_overlay": "Hentikan Overlay", "overlay_started": "Overlay hanya-baca dijalankan (PID {pid}).", "overlay_already_running": "Overlay sudah berjalan.", "overlay_stopped_ok": "Sinyal berhenti dikirim ke overlay.", "overlay_not_running": "Overlay sedang tidak berjalan."},
    },
    "it": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Sola lettura · Sicuro"},
        "status": {"game_attached": "Connesso a Petit Planet", "game_waiting": "In attesa del gioco", "overlay_running": "Overlay attivo", "overlay_stopped": "Overlay fermo", "uid_locked": "UID bloccato: {uid}", "uid_waiting": "In attesa di rilevamento automatico UID"},
        "status_bar": {"clock": "Ora", "playtime": "Gioco", "stamina_current": "Vigore", "stamina_spent": "Vigore speso", "telemetry": "Sistema", "telemetry_unavailable": "non disponibile"},
        "activity": {"title": "Attività", "unknown_owner": "Giocatore sconosciuto", "foreign_owner": "Cattura di un altro giocatore", "signal_lost": "Segnale perso · Riconnessione", "low_confidence": "Prove di riconoscimento insufficienti"},
        "tiers": {"purple": "Raro", "gold": "Oro"},
        "servers": {"asia": "Asia (UTC+8 · Reset 04:00)", "america": "America (UTC-5 · Reset 04:00)", "europe": "Europe (UTC+1 · Reset 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Reset 04:00)", "reset_info": "Reset giornaliero alle {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Profili", "history": "Cronologia", "settings": "Impostazioni"},
        "profiles": {"section_live": "Stato gioco e UID", "section_list": "Profili UID rilevati", "section_editor": "Modifica profilo selezionato", "rescan_uid": "Scansiona di nuovo UID", "rescan_sent": "Segnale di scansione UID inviato all'overlay.", "rescan_not_running": "L'overlay non è attivo — avvialo per scansionare l'UID.", "refresh": "Aggiorna", "col_uid": "UID", "col_name": "Nome visualizzato", "col_server": "Server", "field_uid": "UID", "field_display_name": "Nome visualizzato", "field_server": "Server", "copy_star_code": "Copia", "copied_star_code": "Codice copiato negli appunti.", "empty_star_code": "Questo profilo non ha ancora un codice.", "save_profile": "Salva profilo", "saved_profile": "Profilo salvato per UID {uid}.", "no_profiles": "Nessun profilo UID — apri Petit Planet per il rilevamento.", "select_prompt": "Seleziona un profilo UID da modificare."},
        "history": {"filter_uid": "Profilo UID", "filter_date": "Data server", "all_uids": "Tutti gli UID", "all_dates": "Tutte le date", "refresh": "Aggiorna", "col_time": "Intervallo", "col_duration": "Durata", "col_stamina": "Vigore", "col_fauna": "Fauna", "col_gather": "Raccolta", "detail_title": "Dettagli sessione", "detail_fauna": "Fauna", "detail_gather": "Raccolta (9 categorie)", "detail_items": "Oggetti registrati", "col_item_name": "Nome", "col_item_category": "Categoria", "col_item_tier": "Grado", "col_item_qty": "Qtà", "empty_sessions": "Nessuna sessione registrata.", "empty_items": "Nessun oggetto in questa sessione.", "ongoing": "Attiva"},
        "settings": {"section_appearance": "Lingua e aspetto", "section_row3": "Riga 3 — Categorie raccolta", "section_storage": "Cartella dati", "section_behavior": "Comportamento app", "section_updates": "Aggiornamenti", "language": "Lingua", "language_pending_suffix": "In attesa community", "language_pending_note": "Alcuni termini di gioco attendono verifica; attivo il fallback sicuro.", "theme": "Tema", "theme_dark": "Scuro", "theme_light": "Chiaro", "theme_system": "Sistema", "opacity": "Opacità", "show_row3": "Mostra riga 3 (Raccolta)", "data_folder": "Cartella attiva", "choose_folder": "Scegli cartella...", "open_folder": "Apri cartella", "folder_updated": "Cartella dati spostata in: {path}", "folder_error": "Impossibile cambiare cartella dati: {error}", "close_behavior": "Azione pulsante Chiudi (X)", "close_to_tray": "Riduci nell'area di notifica", "close_exit": "Esci completamente da PEP HUD", "start_with_windows": "Avvia con Windows", "start_with_windows_saved": "Avvio con Windows aggiornato.", "current_version": "Versione attuale", "check_updates": "Controlla aggiornamenti", "checking_updates": "Controllo ultima versione...", "up_to_date": "Hai già l'ultima versione (v{version}).", "update_available": "Aggiornamento v{latest} disponibile ({asset}).", "update_error": "Impossibile controllare aggiornamenti (offline o errore di rete).", "apply_update": "Aggiorna ora", "saved_live": "Impostazioni applicate in tempo reale."},
        "tray": {"status_attached": "PEP HUD v{version} · Connesso", "status_waiting": "PEP HUD v{version} · In attesa", "open_manager": "Apri PEP HUD", "toggle_theme": "Cambia Scuro / Chiaro", "rescan_uid": "Scansiona di nuovo UID", "open_data_folder": "Apri cartella dati", "exit_app": "Esci da PEP HUD"},
        "controls": {"start_overlay": "Avvia Overlay", "stop_overlay": "Ferma Overlay", "overlay_started": "Overlay sola lettura avviato (PID {pid}).", "overlay_already_running": "L'overlay è già in esecuzione.", "overlay_stopped_ok": "Segnale di arresto inviato all'overlay.", "overlay_not_running": "L'overlay non è attivo."},
    },
    "ja": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "読み取り専用 · 安全"},
        "status": {"game_attached": "Petit Planet に接続中", "game_waiting": "ゲーム起動待ち", "overlay_running": "オーバーレイ稼働中", "overlay_stopped": "オーバーレイ停止中", "uid_locked": "ロック中のUID: {uid}", "uid_waiting": "ゲーム起動時のUID自動検出を待機中"},
        "status_bar": {"clock": "時刻", "playtime": "プレイ", "stamina_current": "スタミナ", "stamina_spent": "消費スタミナ", "telemetry": "システム", "telemetry_unavailable": "取得不可"},
        "activity": {"title": "アクティビティ", "unknown_owner": "取得者不明", "foreign_owner": "他プレイヤーの取得", "signal_lost": "信号喪失 · 再接続中", "low_confidence": "認識根拠が不足しています"},
        "tiers": {"purple": "レア", "gold": "ゴールド"},
        "servers": {"asia": "Asia (UTC+8 · 04:00リセット)", "america": "America (UTC-5 · 04:00リセット)", "europe": "Europe (UTC+1 · 04:00リセット)", "tw_hk_mo": "TW, HK, MO (UTC+8 · 04:00リセット)", "reset_info": "毎日 {hour:02d}:00 にリセット ({timezone})"},
        "tabs": {"profiles": "プロフィール", "history": "履歴", "settings": "設定"},
        "profiles": {"section_live": "ゲーム & UID 状態", "section_list": "検出済み UID プロフィール", "section_editor": "選択中のプロフィールを編集", "rescan_uid": "UID を再スキャン", "rescan_sent": "オーバーレイへ UID 再スキャン要求を送信しました。", "rescan_not_running": "オーバーレイが停止中です — 起動してから再スキャンしてください。", "refresh": "更新", "col_uid": "UID", "col_name": "表示名", "col_server": "サーバー", "field_uid": "UID", "field_display_name": "表示名", "field_server": "サーバー", "copy_star_code": "コピー", "copied_star_code": "コードをクリップボードにコピーしました。", "empty_star_code": "このプロフィールにはコードが未設定です。", "save_profile": "保存", "saved_profile": "UID {uid} のプロフィールを保存しました。", "no_profiles": "UID プロフィールがありません — ゲームを開くと自動検出されます。", "select_prompt": "編集する UID プロフィールを選択してください。"},
        "history": {"filter_uid": "UID プロフィール", "filter_date": "サーバー日付", "all_uids": "すべての UID", "all_dates": "すべての日付", "refresh": "更新", "col_time": "時間帯", "col_duration": "時間", "col_stamina": "スタミナ", "col_fauna": "生物", "col_gather": "採集", "detail_title": "選択セッションの詳細", "detail_fauna": "生物", "detail_gather": "採集内訳 (9カテゴリ)", "detail_items": "記録アイテム一覧", "col_item_name": "アイテム名", "col_item_category": "カテゴリ", "col_item_tier": "品質", "col_item_qty": "数量", "empty_sessions": "記録されたセッションはまだありません。", "empty_items": "このセッションに記録されたアイテムはありません。", "ongoing": "実行中"},
        "settings": {"section_appearance": "言語と外観", "section_row3": "3行目 — 採集カテゴリ", "section_storage": "データフォルダ", "section_behavior": "アプリ動作", "section_updates": "アップデート", "language": "言語", "language_pending_suffix": "コミュニティ検証待ち", "language_pending_note": "一部のゲーム用語は検証待ちのため、不足項目は安全にフォールバックします。", "theme": "テーマ", "theme_dark": "ダーク", "theme_light": "ライト", "theme_system": "システム", "opacity": "不透明度", "show_row3": "3行目を表示 (採集)", "data_folder": "現在のフォルダ", "choose_folder": "フォルダを選択...", "open_folder": "フォルダを開く", "folder_updated": "データフォルダを変更しました: {path}", "folder_error": "データフォルダを変更できませんでした: {error}", "close_behavior": "閉じるボタン (X) の動作", "close_to_tray": "タスクトレイに最小化", "close_exit": "PEP HUD を完全に終了", "start_with_windows": "Windows 起動時に自動起動", "start_with_windows_saved": "Windows 自動起動設定を更新しました。", "current_version": "現在のバージョン", "check_updates": "アップデートを確認", "checking_updates": "最新リリースを確認中...", "up_to_date": "最新バージョン (v{version}) を使用中です。", "update_available": "新しいバージョン v{latest} があります ({asset})。", "update_error": "アップデートを確認できませんでした (オフラインまたは通信エラー)。", "apply_update": "今すぐ更新", "saved_live": "設定を即時反映しました。"},
        "tray": {"status_attached": "PEP HUD v{version} · 接続中", "status_waiting": "PEP HUD v{version} · 待機中", "open_manager": "PEP HUD を開く", "toggle_theme": "ダーク / ライト切替", "rescan_uid": "UID を再スキャン", "open_data_folder": "データフォルダを開く", "exit_app": "PEP HUD を終了"},
        "controls": {"start_overlay": "オーバーレイ起動", "stop_overlay": "オーバーレイ停止", "overlay_started": "読み取り専用オーバーレイを起動しました (PID {pid})。", "overlay_already_running": "オーバーレイはすでに起動しています。", "overlay_stopped_ok": "オーバーレイへ停止要求を送信しました。", "overlay_not_running": "オーバーレイは現在起動していません。"},
    },
    "ko": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "읽기 전용 · 안전"},
        "status": {"game_attached": "Petit Planet 연결됨", "game_waiting": "게임 실행 대기 중", "overlay_running": "오버레이 실행 중", "overlay_stopped": "오버레이 중지됨", "uid_locked": "고정된 UID: {uid}", "uid_waiting": "게임 진입 시 UID 자동 감지 대기 중"},
        "status_bar": {"clock": "시각", "playtime": "플레이", "stamina_current": "스태미나", "stamina_spent": "소모 스태미나", "telemetry": "시스템", "telemetry_unavailable": "사용 불가"},
        "activity": {"title": "활동", "unknown_owner": "획득자 불명", "foreign_owner": "다른 플레이어의 획득", "signal_lost": "신호 끊김 · 재연결 중", "low_confidence": "인식 근거 부족"},
        "tiers": {"purple": "희귀", "gold": "골드"},
        "servers": {"asia": "Asia (UTC+8 · 04:00 초기화)", "america": "America (UTC-5 · 04:00 초기화)", "europe": "Europe (UTC+1 · 04:00 초기화)", "tw_hk_mo": "TW, HK, MO (UTC+8 · 04:00 초기화)", "reset_info": "매일 {hour:02d}:00 초기화 ({timezone})"},
        "tabs": {"profiles": "프로필", "history": "기록", "settings": "설정"},
        "profiles": {"section_live": "게임 및 UID 상태", "section_list": "감지된 UID 프로필", "section_editor": "선택한 프로필 편집", "rescan_uid": "UID 다시 스캔", "rescan_sent": "오버레이에 UID 재스캔 신호를 보냈습니다.", "rescan_not_running": "오버레이가 실행 중이 아닙니다 — 먼저 오버레이를 실행하세요.", "refresh": "새로고침", "col_uid": "UID", "col_name": "표시 이름", "col_server": "서버", "field_uid": "UID", "field_display_name": "표시 이름", "field_server": "서버", "copy_star_code": "복사", "copied_star_code": "코드를 클립보드에 복사했습니다.", "empty_star_code": "이 프로필에는 아직 코드가 없습니다.", "save_profile": "프로필 저장", "saved_profile": "UID {uid} 프로필을 저장했습니다.", "no_profiles": "아직 UID 프로필이 없습니다 — 게임을 열면 자동 감지됩니다.", "select_prompt": "편집할 UID 프로필을 목록에서 선택하세요."},
        "history": {"filter_uid": "UID 프로필", "filter_date": "서버 날짜", "all_uids": "모든 UID", "all_dates": "모든 날짜", "refresh": "새로고침", "col_time": "시간대", "col_duration": "시간", "col_stamina": "스태미나", "col_fauna": "생물", "col_gather": "채집", "detail_title": "선택 세션 상세", "detail_fauna": "생물", "detail_gather": "채집 내역 (9개 분류)", "detail_items": "기록된 아이템", "col_item_name": "아이템명", "col_item_category": "분류", "col_item_tier": "등급", "col_item_qty": "수량", "empty_sessions": "기록된 세션이 아직 없습니다.", "empty_items": "이 세션에 기록된 아이템이 없습니다.", "ongoing": "진행 중"},
        "settings": {"section_appearance": "언어 및 모양", "section_row3": "3행 — 채집 분류", "section_storage": "데이터 폴더", "section_behavior": "앱 동작", "section_updates": "업데이트", "language": "언어", "language_pending_suffix": "커뮤니티 검수 대기", "language_pending_note": "일부 게임 용어가 검수 대기 중이며 누락 항목은 안전하게 대체됩니다.", "theme": "테마", "theme_dark": "다크", "theme_light": "라이트", "theme_system": "시스템", "opacity": "투명도", "show_row3": "3행 표시 (채집)", "data_folder": "현재 폴더", "choose_folder": "폴더 선택...", "open_folder": "폴더 열기", "folder_updated": "데이터 폴더를 이동했습니다: {path}", "folder_error": "데이터 폴더를 변경할 수 없습니다: {error}", "close_behavior": "닫기 버튼 (X) 동작", "close_to_tray": "시스템 트레이로 숨기기", "close_exit": "PEP HUD 완전히 종료", "start_with_windows": "Windows 시작 시 자동 실행", "start_with_windows_saved": "Windows 시작 설정을 저장했습니다.", "current_version": "현재 버전", "check_updates": "업데이트 확인", "checking_updates": "최신 릴리스 확인 중...", "up_to_date": "최신 버전(v{version})을 사용 중입니다.", "update_available": "업데이트 v{latest} 사용 가능 ({asset}).", "update_error": "업데이트를 확인할 수 없습니다 (오프라인 또는 네트워크 오류).", "apply_update": "지금 업데이트", "saved_live": "설정이 즉시 적용되었습니다."},
        "tray": {"status_attached": "PEP HUD v{version} · 연결됨", "status_waiting": "PEP HUD v{version} · 대기 중", "open_manager": "PEP HUD 열기", "toggle_theme": "다크 / 라이트 전환", "rescan_uid": "UID 다시 스캔", "open_data_folder": "데이터 폴더 열기", "exit_app": "PEP HUD 종료"},
        "controls": {"start_overlay": "오버레이 시작", "stop_overlay": "오버레이 중지", "overlay_started": "읽기 전용 오버레이를 시작했습니다 (PID {pid}).", "overlay_already_running": "오버레이가 이미 실행 중입니다.", "overlay_stopped_ok": "오버레이에 중지 신호를 보냈습니다.", "overlay_not_running": "오버레이가 현재 실행 중이 아닙니다."},
    },
    "pt": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Somente leitura · Seguro"},
        "status": {"game_attached": "Conectado ao Petit Planet", "game_waiting": "Aguardando o jogo", "overlay_running": "Overlay em execução", "overlay_stopped": "Overlay parado", "uid_locked": "UID fixado: {uid}", "uid_waiting": "Aguardando detecção automática de UID"},
        "status_bar": {"clock": "Hora", "playtime": "Jogo", "stamina_current": "Vigor", "stamina_spent": "Vigor gasto", "telemetry": "Sistema", "telemetry_unavailable": "indisponível"},
        "activity": {"title": "Atividade", "unknown_owner": "Jogador desconhecido", "foreign_owner": "Captura de outro jogador", "signal_lost": "Sinal perdido · Reconectando", "low_confidence": "Evidência de reconhecimento insuficiente"},
        "tiers": {"purple": "Raro", "gold": "Ouro"},
        "servers": {"asia": "Asia (UTC+8 · Reset 04:00)", "america": "America (UTC-5 · Reset 04:00)", "europe": "Europe (UTC+1 · Reset 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Reset 04:00)", "reset_info": "Reset diário às {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Perfis", "history": "Histórico", "settings": "Configurações"},
        "profiles": {"section_live": "Status do jogo e UID", "section_list": "Perfis UID detectados", "section_editor": "Editar perfil selecionado", "rescan_uid": "Reescanear UID", "rescan_sent": "Sinal de rescan de UID enviado ao overlay.", "rescan_not_running": "O overlay não está ativo — inicie o overlay para escanear o UID.", "refresh": "Atualizar", "col_uid": "UID", "col_name": "Nome de exibição", "col_server": "Servidor", "field_uid": "UID", "field_display_name": "Nome de exibição", "field_server": "Servidor", "copy_star_code": "Copiar", "copied_star_code": "Código copiado para a área de transferência.", "empty_star_code": "Este perfil ainda não possui código.", "save_profile": "Salvar perfil", "saved_profile": "Perfil salvo para UID {uid}.", "no_profiles": "Nenhum perfil UID ainda — abra o Petit Planet para detectar.", "select_prompt": "Selecione um perfil UID para editar."},
        "history": {"filter_uid": "Perfil UID", "filter_date": "Data do servidor", "all_uids": "Todos os UIDs", "all_dates": "Todas as datas", "refresh": "Atualizar", "col_time": "Horário", "col_duration": "Duração", "col_stamina": "Vigor", "col_fauna": "Fauna", "col_gather": "Coleta", "detail_title": "Detalhes da sessão", "detail_fauna": "Fauna", "detail_gather": "Coleta (9 categorias)", "detail_items": "Itens registrados", "col_item_name": "Nome do item", "col_item_category": "Categoria", "col_item_tier": "Raridade", "col_item_qty": "Qtd", "empty_sessions": "Nenhuma sessão registrada ainda.", "empty_items": "Nenhum item nesta sessão.", "ongoing": "Ativa"},
        "settings": {"section_appearance": "Idioma e aparência", "section_row3": "Linha 3 — Categorias de coleta", "section_storage": "Pasta de dados", "section_behavior": "Comportamento do app", "section_updates": "Atualizações", "language": "Idioma", "language_pending_suffix": "Pendente da comunidade", "language_pending_note": "Alguns termos do jogo aguardam verificação; fallback seguro ativo.", "theme": "Tema", "theme_dark": "Escuro", "theme_light": "Claro", "theme_system": "Sistema", "opacity": "Opacidade", "show_row3": "Mostrar linha 3 (Coleta)", "data_folder": "Pasta ativa", "choose_folder": "Escolher pasta...", "open_folder": "Abrir pasta", "folder_updated": "Pasta de dados movida para: {path}", "folder_error": "Não foi possível alterar a pasta de dados: {error}", "close_behavior": "Ação do botão Fechar (X)", "close_to_tray": "Ocultar na bandeja do sistema", "close_exit": "Sair completamente do PEP HUD", "start_with_windows": "Iniciar com o Windows", "start_with_windows_saved": "Inicialização com o Windows atualizada.", "current_version": "Versão atual", "check_updates": "Verificar atualizações", "checking_updates": "Verificando última versão...", "up_to_date": "Você está na versão mais recente (v{version}).", "update_available": "Atualização v{latest} disponível ({asset}).", "update_error": "Não foi possível verificar atualizações (offline ou erro de rede).", "apply_update": "Atualizar agora", "saved_live": "Configurações aplicadas ao vivo."},
        "tray": {"status_attached": "PEP HUD v{version} · Conectado", "status_waiting": "PEP HUD v{version} · Aguardando", "open_manager": "Abrir PEP HUD", "toggle_theme": "Alternar Escuro / Claro", "rescan_uid": "Reescanear UID", "open_data_folder": "Abrir pasta de dados", "exit_app": "Sair do PEP HUD"},
        "controls": {"start_overlay": "Iniciar Overlay", "stop_overlay": "Parar Overlay", "overlay_started": "Overlay somente leitura iniciado (PID {pid}).", "overlay_already_running": "O overlay já está em execução.", "overlay_stopped_ok": "Sinal de parada enviado ao overlay.", "overlay_not_running": "O overlay não está em execução."},
    },
    "ru": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Только чтение · Безопасно"},
        "status": {"game_attached": "Подключено к Petit Planet", "game_waiting": "Ожидание игры", "overlay_running": "Оверлей запущен", "overlay_stopped": "Оверлей остановлен", "uid_locked": "Закреплённый UID: {uid}", "uid_waiting": "Ожидание автоопределения UID"},
        "status_bar": {"clock": "Время", "playtime": "Игра", "stamina_current": "Энергия", "stamina_spent": "Потрачено энергии", "telemetry": "Система", "telemetry_unavailable": "недоступно"},
        "activity": {"title": "Активность", "unknown_owner": "Неизвестный игрок", "foreign_owner": "Улов другого игрока", "signal_lost": "Сигнал потерян · Переподключение", "low_confidence": "Недостаточно данных для распознавания"},
        "tiers": {"purple": "Редкий", "gold": "Золотой"},
        "servers": {"asia": "Asia (UTC+8 · Сброс 04:00)", "america": "America (UTC-5 · Сброс 04:00)", "europe": "Europe (UTC+1 · Сброс 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Сброс 04:00)", "reset_info": "Ежедневный сброс в {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Профили", "history": "История", "settings": "Настройки"},
        "profiles": {"section_live": "Статус игры и UID", "section_list": "Найденные профили UID", "section_editor": "Редактировать профиль", "rescan_uid": "Пересканировать UID", "rescan_sent": "Сигнал пересканирования UID отправлен в оверлей.", "rescan_not_running": "Оверлей не запущен — запустите оверлей для сканирования UID.", "refresh": "Обновить", "col_uid": "UID", "col_name": "Имя", "col_server": "Сервер", "field_uid": "UID", "field_display_name": "Имя", "field_server": "Сервер", "copy_star_code": "Копировать", "copied_star_code": "Код скопирован в буфер обмена.", "empty_star_code": "У этого профиля пока нет кода.", "save_profile": "Сохранить", "saved_profile": "Профиль UID {uid} сохранён.", "no_profiles": "Профилей UID пока нет — откройте Petit Planet.", "select_prompt": "Выберите профиль UID для редактирования."},
        "history": {"filter_uid": "Профиль UID", "filter_date": "Дата сервера", "all_uids": "Все UID", "all_dates": "Все даты", "refresh": "Обновить", "col_time": "Время", "col_duration": "Длительность", "col_stamina": "Энергия", "col_fauna": "Фауна", "col_gather": "Сбор", "detail_title": "Детали сессии", "detail_fauna": "Фауна", "detail_gather": "Сбор (9 категорий)", "detail_items": "Записанные предметы", "col_item_name": "Предмет", "col_item_category": "Категория", "col_item_tier": "Качество", "col_item_qty": "Кол-во", "empty_sessions": "Сессий пока нет.", "empty_items": "В этой сессии нет предметов.", "ongoing": "Активна"},
        "settings": {"section_appearance": "Язык и внешний вид", "section_row3": "Строка 3 — Категории сбора", "section_storage": "Папка данных", "section_behavior": "Поведение приложения", "section_updates": "Обновления", "language": "Язык", "language_pending_suffix": "Ожидает проверки", "language_pending_note": "Часть игровых терминов ещё проверяется; действует безопасный откат.", "theme": "Тема", "theme_dark": "Тёмная", "theme_light": "Светлая", "theme_system": "Системная", "opacity": "Прозрачность", "show_row3": "Показывать строку 3 (Сбор)", "data_folder": "Активная папка", "choose_folder": "Выбрать папку...", "open_folder": "Открыть папку", "folder_updated": "Папка данных перенесена в: {path}", "folder_error": "Не удалось сменить папку данных: {error}", "close_behavior": "Кнопка закрытия (X)", "close_to_tray": "Свернуть в системный трей", "close_exit": "Полностью выйти из PEP HUD", "start_with_windows": "Запускать с Windows", "start_with_windows_saved": "Автозапуск Windows обновлён.", "current_version": "Текущая версия", "check_updates": "Проверить обновления", "checking_updates": "Проверка последнего релиза...", "up_to_date": "Установлена последняя версия (v{version}).", "update_available": "Доступно обновление v{latest} ({asset}).", "update_error": "Не удалось проверить обновления (офлайн или ошибка сети).", "apply_update": "Обновить сейчас", "saved_live": "Настройки применены."},
        "tray": {"status_attached": "PEP HUD v{version} · Подключено", "status_waiting": "PEP HUD v{version} · Ожидание", "open_manager": "Открыть PEP HUD", "toggle_theme": "Переключить тему", "rescan_uid": "Пересканировать UID", "open_data_folder": "Открыть папку данных", "exit_app": "Выход из PEP HUD"},
        "controls": {"start_overlay": "Запустить оверлей", "stop_overlay": "Остановить оверлей", "overlay_started": "Оверлей только для чтения запущен (PID {pid}).", "overlay_already_running": "Оверлей уже запущен.", "overlay_stopped_ok": "Сигнал остановки отправлен в оверлей.", "overlay_not_running": "Оверлей сейчас не запущен."},
    },
    "th": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "อ่านอย่างเดียว · ปลอดภัย"},
        "status": {"game_attached": "เชื่อมต่อกับ Petit Planet แล้ว", "game_waiting": "กำลังรอเปิดเกม", "overlay_running": "โอเวอร์เลย์กำลังทำงาน", "overlay_stopped": "โอเวอร์เลย์หยุดทำงาน", "uid_locked": "UID ที่ล็อกไว้: {uid}", "uid_waiting": "รอตรวจจับ UID อัตโนมัติเมื่อเข้าเกม"},
        "status_bar": {"clock": "เวลา", "playtime": "เล่น", "stamina_current": "พลังงาน", "stamina_spent": "พลังงานที่ใช้", "telemetry": "ระบบ", "telemetry_unavailable": "ไม่มีข้อมูล"},
        "activity": {"title": "กิจกรรม", "unknown_owner": "ไม่ทราบผู้จับ", "foreign_owner": "ผลลัพธ์ของผู้เล่นอื่น", "signal_lost": "สัญญาณขาดหาย · กำลังเชื่อมต่อใหม่", "low_confidence": "หลักฐานการตรวจจับไม่เพียงพอ"},
        "tiers": {"purple": "หายาก", "gold": "ทอง"},
        "servers": {"asia": "Asia (UTC+8 · รีเซ็ต 04:00)", "america": "America (UTC-5 · รีเซ็ต 04:00)", "europe": "Europe (UTC+1 · รีเซ็ต 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · รีเซ็ต 04:00)", "reset_info": "รีเซ็ตรายวันเวลา {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "โปรไฟล์", "history": "ประวัติ", "settings": "ตั้งค่า"},
        "profiles": {"section_live": "สถานะเกมและ UID", "section_list": "โปรไฟล์ UID ที่พบ", "section_editor": "แก้ไขโปรไฟล์ที่เลือก", "rescan_uid": "สแกน UID ใหม่", "rescan_sent": "ส่งคำสั่งสแกน UID ใหม่ไปยังโอเวอร์เลย์แล้ว", "rescan_not_running": "โอเวอร์เลย์ยังไม่ทำงาน — เปิดโอเวอร์เลย์เพื่อสแกน UID", "refresh": "รีเฟรช", "col_uid": "UID", "col_name": "ชื่อที่แสดง", "col_server": "เซิร์ฟเวอร์", "field_uid": "UID", "field_display_name": "ชื่อที่แสดง", "field_server": "เซิร์ฟเวอร์", "copy_star_code": "คัดลอก", "copied_star_code": "คัดลอกรหัสไปยังคลิปบอร์ดแล้ว", "empty_star_code": "โปรไฟล์นี้ยังไม่มีรหัส", "save_profile": "บันทึกโปรไฟล์", "saved_profile": "บันทึกโปรไฟล์ UID {uid} แล้ว", "no_profiles": "ยังไม่มีโปรไฟล์ UID — เปิดเกมเพื่อตรวจจับอัตโนมัติ", "select_prompt": "เลือกโปรไฟล์ UID เพื่อแก้ไข"},
        "history": {"filter_uid": "โปรไฟล์ UID", "filter_date": "วันที่เซิร์ฟเวอร์", "all_uids": "UID ทั้งหมด", "all_dates": "ทุกวันที่", "refresh": "รีเฟรช", "col_time": "ช่วงเวลา", "col_duration": "ระยะเวลา", "col_stamina": "พลังงาน", "col_fauna": "สิ่งมีชีวิต", "col_gather": "เก็บเกี่ยว", "detail_title": "รายละเอียดเซสชัน", "detail_fauna": "สิ่งมีชีวิต", "detail_gather": "การเก็บเกี่ยว (9 หมวด)", "detail_items": "รายการไอเทมที่บันทึก", "col_item_name": "ชื่อไอเทม", "col_item_category": "หมวดหมู่", "col_item_tier": "ระดับ", "col_item_qty": "จำนวน", "empty_sessions": "ยังไม่มีเซสชันที่บันทึกไว้", "empty_items": "ยังไม่มีไอเทมในเซสชันนี้", "ongoing": "กำลังทำงาน"},
        "settings": {"section_appearance": "ภาษาและรูปลักษณ์", "section_row3": "แถวที่ 3 — หมวดเก็บเกี่ยว", "section_storage": "โฟลเดอร์ข้อมูล", "section_behavior": "การทำงานของแอป", "section_updates": "อัปเดต", "language": "ภาษา", "language_pending_suffix": "รอชุมชนตรวจสอบ", "language_pending_note": "คำศัพท์เกมบางส่วนยังรอการตรวจสอบ รายการที่ขาดจะใช้ข้อความสำรองอย่างปลอดภัย", "theme": "ธีม", "theme_dark": "มืด", "theme_light": "สว่าง", "theme_system": "ตามระบบ", "opacity": "ความโปร่งใส", "show_row3": "แสดงแถวที่ 3 (เก็บเกี่ยว)", "data_folder": "โฟลเดอร์ที่ใช้งาน", "choose_folder": "เลือกโฟลเดอร์...", "open_folder": "เปิดโฟลเดอร์", "folder_updated": "ย้ายโฟลเดอร์ข้อมูลไปยัง: {path}", "folder_error": "ไม่สามารถเปลี่ยนโฟลเดอร์ข้อมูลได้: {error}", "close_behavior": "เมื่อกดปุ่มปิด (X)", "close_to_tray": "ซ่อนไว้ที่ System Tray", "close_exit": "ออกจาก PEP HUD ทั้งหมด", "start_with_windows": "เปิดอัตโนมัติพร้อม Windows", "start_with_windows_saved": "บันทึกการเปิดพร้อม Windows แล้ว", "current_version": "เวอร์ชันปัจจุบัน", "check_updates": "ตรวจสอบอัปเดต", "checking_updates": "กำลังตรวจสอบเวอร์ชันล่าสุด...", "up_to_date": "คุณใช้เวอร์ชันล่าสุดแล้ว (v{version})", "update_available": "มีอัปเดตใหม่ v{latest} ({asset})", "update_error": "ไม่สามารถตรวจสอบอัปเดตได้ (ออฟไลน์หรือเครือข่ายขัดข้อง)", "apply_update": "อัปเดตทันที", "saved_live": "ใช้การตั้งค่าทันทีแล้ว"},
        "tray": {"status_attached": "PEP HUD v{version} · เชื่อมต่อแล้ว", "status_waiting": "PEP HUD v{version} · รอเกม", "open_manager": "เปิด PEP HUD", "toggle_theme": "สลับโหมดมืด / สว่าง", "rescan_uid": "สแกน UID ใหม่", "open_data_folder": "เปิดโฟลเดอร์ข้อมูล", "exit_app": "ออกจาก PEP HUD"},
        "controls": {"start_overlay": "เริ่มโอเวอร์เลย์", "stop_overlay": "หยุดโอเวอร์เลย์", "overlay_started": "เริ่มโอเวอร์เลย์แบบอ่านอย่างเดียวแล้ว (PID {pid})", "overlay_already_running": "โอเวอร์เลย์กำลังทำงานอยู่แล้ว", "overlay_stopped_ok": "ส่งคำสั่งหยุดไปยังโอเวอร์เลย์แล้ว", "overlay_not_running": "โอเวอร์เลย์ไม่ได้ทำงานอยู่"},
    },
    "tr": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "Salt Okunur · Güvenli"},
        "status": {"game_attached": "Petit Planet'e bağlı", "game_waiting": "Oyun bekleniyor", "overlay_running": "Katman çalışıyor", "overlay_stopped": "Katman durdu", "uid_locked": "Kilitli UID: {uid}", "uid_waiting": "Otomatik UID algılaması bekleniyor"},
        "status_bar": {"clock": "Saat", "playtime": "Oyun", "stamina_current": "Dayanıklılık", "stamina_spent": "Harcanan Dayanıklılık", "telemetry": "Sistem", "telemetry_unavailable": "kullanılamıyor"},
        "activity": {"title": "Etkinlik", "unknown_owner": "Bilinmeyen oyuncu", "foreign_owner": "Başka oyuncunun yakalaması", "signal_lost": "Sinyal kayboldu · Yeniden bağlanıyor", "low_confidence": "Yetersiz tanıma kanıtı"},
        "tiers": {"purple": "Nadir", "gold": "Altın"},
        "servers": {"asia": "Asia (UTC+8 · Sıfırlama 04:00)", "america": "America (UTC-5 · Sıfırlama 04:00)", "europe": "Europe (UTC+1 · Sıfırlama 04:00)", "tw_hk_mo": "TW, HK, MO (UTC+8 · Sıfırlama 04:00)", "reset_info": "Günlük sıfırlama {hour:02d}:00 ({timezone})"},
        "tabs": {"profiles": "Profiller", "history": "Geçmiş", "settings": "Ayarlar"},
        "profiles": {"section_live": "Oyun ve UID Durumu", "section_list": "Algılanan UID Profilleri", "section_editor": "Seçili Profili Düzenle", "rescan_uid": "UID'yi Yeniden Tara", "rescan_sent": "UID yeniden tarama sinyali katmana gönderildi.", "rescan_not_running": "Katman çalışmıyor — UID taramak için katmanı başlatın.", "refresh": "Yenile", "col_uid": "UID", "col_name": "Görünen Ad", "col_server": "Sunucu", "field_uid": "UID", "field_display_name": "Görünen Ad", "field_server": "Sunucu", "copy_star_code": "Kopyala", "copied_star_code": "Kod panoya kopyalandı.", "empty_star_code": "Bu profilde henüz kod yok.", "save_profile": "Profili Kaydet", "saved_profile": "UID {uid} profili kaydedildi.", "no_profiles": "Henüz UID profili yok — otomatik algılama için oyunu açın.", "select_prompt": "Düzenlemek için bir UID profili seçin."},
        "history": {"filter_uid": "UID Profili", "filter_date": "Sunucu Tarihi", "all_uids": "Tüm UID'ler", "all_dates": "Tüm Tarihler", "refresh": "Yenile", "col_time": "Zaman Aralığı", "col_duration": "Süre", "col_stamina": "Dayanıklılık", "col_fauna": "Canlılar", "col_gather": "Toplama", "detail_title": "Seçili Oturum Ayrıntıları", "detail_fauna": "Canlılar", "detail_gather": "Toplama (9 Kategori)", "detail_items": "Kaydedilen Öğeler", "col_item_name": "Öğe Adı", "col_item_category": "Kategori", "col_item_tier": "Derece", "col_item_qty": "Adet", "empty_sessions": "Henüz oturum kaydedilmedi.", "empty_items": "Bu oturumda öğe yok.", "ongoing": "Aktif"},
        "settings": {"section_appearance": "Dil ve Görünüm", "section_row3": "Satır 3 — Toplama Kategorileri", "section_storage": "Veri Klasörü", "section_behavior": "Uygulama Davranışı", "section_updates": "Güncellemeler", "language": "Dil", "language_pending_suffix": "Topluluk Bekleniyor", "language_pending_note": "Bazı oyun terimleri doğrulama bekliyor; eksik alanlarda güvenli yedek kullanılır.", "theme": "Tema", "theme_dark": "Koyu", "theme_light": "Açık", "theme_system": "Sistem", "opacity": "Opaklık", "show_row3": "Satır 3'ü Göster (Toplama)", "data_folder": "Etkin Klasör", "choose_folder": "Klasör Seç...", "open_folder": "Klasörü Aç", "folder_updated": "Veri klasörü taşındı: {path}", "folder_error": "Veri klasörü değiştirilemedi: {error}", "close_behavior": "Kapatma Düğmesi (X)", "close_to_tray": "Sistem Tepsisine Gizle", "close_exit": "PEP HUD'dan tamamen çık", "start_with_windows": "Windows ile başlat", "start_with_windows_saved": "Windows başlangıç ayarı güncellendi.", "current_version": "Geçerli Sürüm", "check_updates": "Güncellemeleri Denetle", "checking_updates": "Son sürüm denetleniyor...", "up_to_date": "En güncel sürümü kullanıyorsunuz (v{version}).", "update_available": "Yeni sürüm v{latest} mevcut ({asset}).", "update_error": "Güncellemeler denetlenemedi (çevrimdışı veya ağ hatası).", "apply_update": "Şimdi Güncelle", "saved_live": "Ayarlar anında uygulandı."},
        "tray": {"status_attached": "PEP HUD v{version} · Bağlı", "status_waiting": "PEP HUD v{version} · Bekliyor", "open_manager": "PEP HUD'u Aç", "toggle_theme": "Koyu / Açık Değiştir", "rescan_uid": "UID'yi Yeniden Tara", "open_data_folder": "Veri Klasörünü Aç", "exit_app": "PEP HUD'dan Çık"},
        "controls": {"start_overlay": "Katmanı Başlat", "stop_overlay": "Katmanı Durdur", "overlay_started": "Salt okunur katman başlatıldı (PID {pid}).", "overlay_already_running": "Katman zaten çalışıyor.", "overlay_stopped_ok": "Katmana durdurma sinyali gönderildi.", "overlay_not_running": "Katman şu anda çalışmıyor."},
    },
    "zh-CN": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "只读 · 安全"},
        "status": {"game_attached": "已连接 Petit Planet", "game_waiting": "等待游戏启动", "overlay_running": "悬浮层运行中", "overlay_stopped": "悬浮层已停止", "uid_locked": "已锁定 UID: {uid}", "uid_waiting": "等待进入游戏后自动识别 UID"},
        "status_bar": {"clock": "时间", "playtime": "游玩", "stamina_current": "体力", "stamina_spent": "已消耗体力", "telemetry": "系统", "telemetry_unavailable": "暂无数据"},
        "activity": {"title": "动态", "unknown_owner": "未知归属", "foreign_owner": "其他玩家的收获", "signal_lost": "信号丢失 · 正在重连", "low_confidence": "识别依据不足"},
        "tiers": {"purple": "稀有", "gold": "金色"},
        "servers": {"asia": "Asia (UTC+8 · 04:00 重置)", "america": "America (UTC-5 · 04:00 重置)", "europe": "Europe (UTC+1 · 04:00 重置)", "tw_hk_mo": "TW, HK, MO (UTC+8 · 04:00 重置)", "reset_info": "每日 {hour:02d}:00 重置 ({timezone})"},
        "tabs": {"profiles": "档案", "history": "历史记录", "settings": "设置"},
        "profiles": {"section_live": "游戏与 UID 状态", "section_list": "已识别的 UID 档案", "section_editor": "编辑选中档案", "rescan_uid": "重新扫描 UID", "rescan_sent": "已向悬浮层发送重新扫描 UID 信号。", "rescan_not_running": "悬浮层未运行 — 请先启动悬浮层再扫描 UID。", "refresh": "刷新", "col_uid": "UID", "col_name": "显示名称", "col_server": "服务器", "field_uid": "UID", "field_display_name": "显示名称", "field_server": "服务器", "copy_star_code": "复制", "copied_star_code": "已复制到剪贴板。", "empty_star_code": "该档案尚未设置星空码。", "save_profile": "保存档案", "saved_profile": "已保存 UID {uid} 档案。", "no_profiles": "暂无 UID 档案 — 启动游戏后将自动识别。", "select_prompt": "请从列表中选择一个 UID 档案进行编辑。"},
        "history": {"filter_uid": "UID 档案", "filter_date": "服务器日期", "all_uids": "全部 UID", "all_dates": "全部日期", "refresh": "刷新", "col_time": "时间段", "col_duration": "时长", "col_stamina": "体力", "col_fauna": "生物", "col_gather": "采集", "detail_title": "选中会话详情", "detail_fauna": "生物", "detail_gather": "采集分类 (9 项)", "detail_items": "已记录物品", "col_item_name": "物品名称", "col_item_category": "分类", "col_item_tier": "品质", "col_item_qty": "数量", "empty_sessions": "暂无会话记录。", "empty_items": "本次会话暂无物品记录。", "ongoing": "进行中"},
        "settings": {"section_appearance": "语言与外观", "section_row3": "第 3 行 — 采集分类", "section_storage": "数据文件夹", "section_behavior": "应用行为", "section_updates": "更新", "language": "语言", "language_pending_suffix": "等待社区核验", "language_pending_note": "部分游戏词条尚待核验，缺失项将安全回退显示。", "theme": "主题", "theme_dark": "深色", "theme_light": "浅色", "theme_system": "跟随系统", "opacity": "不透明度", "show_row3": "显示第 3 行 (采集)", "data_folder": "当前目录", "choose_folder": "选择文件夹...", "open_folder": "打开文件夹", "folder_updated": "数据文件夹已切换至: {path}", "folder_error": "无法切换数据文件夹: {error}", "close_behavior": "点击关闭按钮 (X)", "close_to_tray": "最小化到系统托盘", "close_exit": "完全退出 PEP HUD", "start_with_windows": "随 Windows 启动", "start_with_windows_saved": "已更新 Windows 开机自启设置。", "current_version": "当前版本", "check_updates": "检查更新", "checking_updates": "正在检查最新版本...", "up_to_date": "已是最新版本 (v{version})。", "update_available": "发现新版本 v{latest} ({asset})。", "update_error": "无法检查更新 (离线或网络错误)。", "apply_update": "立即更新", "saved_live": "设置已实时生效。"},
        "tray": {"status_attached": "PEP HUD v{version} · 已连接", "status_waiting": "PEP HUD v{version} · 等待中", "open_manager": "打开 PEP HUD", "toggle_theme": "切换深色 / 浅色", "rescan_uid": "重新扫描 UID", "open_data_folder": "打开数据文件夹", "exit_app": "退出 PEP HUD"},
        "controls": {"start_overlay": "启动悬浮层", "stop_overlay": "停止悬浮层", "overlay_started": "已启动只读悬浮层 (PID {pid})。", "overlay_already_running": "悬浮层已在运行中。", "overlay_stopped_ok": "已发送停止悬浮层请求。", "overlay_not_running": "悬浮层当前未运行。"},
    },
    "zh-TW": {
        "app": {"name": "PEP HUD", "title": "PEP HUD v{version}", "edition_latin": "Latin", "edition_cjk": "CJK", "version_badge": "v{version} · {edition}", "read_only_badge": "唯讀 · 安全"},
        "status": {"game_attached": "已連線至 Petit Planet", "game_waiting": "等待遊戲啟動", "overlay_running": "懸浮層執行中", "overlay_stopped": "懸浮層已停止", "uid_locked": "已鎖定 UID: {uid}", "uid_waiting": "等待進入遊戲後自動偵測 UID"},
        "status_bar": {"clock": "時間", "playtime": "遊玩", "stamina_current": "體力", "stamina_spent": "已消耗體力", "telemetry": "系統", "telemetry_unavailable": "尚無資料"},
        "activity": {"title": "動態", "unknown_owner": "未知歸屬", "foreign_owner": "其他玩家的收穫", "signal_lost": "訊號中斷 · 重新連線中", "low_confidence": "辨識依據不足"},
        "tiers": {"purple": "稀有", "gold": "金色"},
        "servers": {"asia": "Asia (UTC+8 · 04:00 重置)", "america": "America (UTC-5 · 04:00 重置)", "europe": "Europe (UTC+1 · 04:00 重置)", "tw_hk_mo": "TW, HK, MO (UTC+8 · 04:00 重置)", "reset_info": "每日 {hour:02d}:00 重置 ({timezone})"},
        "tabs": {"profiles": "檔案", "history": "歷史紀錄", "settings": "設定"},
        "profiles": {"section_live": "遊戲與 UID 狀態", "section_list": "已偵測的 UID 檔案", "section_editor": "編輯選取的檔案", "rescan_uid": "重新掃描 UID", "rescan_sent": "已向懸浮層送出重新掃描 UID 訊號。", "rescan_not_running": "懸浮層未執行 — 請先啟動懸浮層再掃描 UID。", "refresh": "重新整理", "col_uid": "UID", "col_name": "顯示名稱", "col_server": "伺服器", "field_uid": "UID", "field_display_name": "顯示名稱", "field_server": "伺服器", "copy_star_code": "複製", "copied_star_code": "已複製到剪貼簿。", "empty_star_code": "此檔案尚未設定星空碼。", "save_profile": "儲存檔案", "saved_profile": "已儲存 UID {uid} 檔案。", "no_profiles": "尚無 UID 檔案 — 開啟遊戲後將自動偵測。", "select_prompt": "請從清單中選取一個 UID 檔案進行編輯。"},
        "history": {"filter_uid": "UID 檔案", "filter_date": "伺服器日期", "all_uids": "全部 UID", "all_dates": "全部日期", "refresh": "重新整理", "col_time": "時段", "col_duration": "時長", "col_stamina": "體力", "col_fauna": "生物", "col_gather": "採集", "detail_title": "選取工作階段詳情", "detail_fauna": "生物", "detail_gather": "採集分類 (9 項)", "detail_items": "已記錄物品", "col_item_name": "物品名稱", "col_item_category": "分類", "col_item_tier": "品質", "col_item_qty": "數量", "empty_sessions": "尚無工作階段紀錄。", "empty_items": "本次工作階段尚無物品紀錄。", "ongoing": "進行中"},
        "settings": {"section_appearance": "語言與外觀", "section_row3": "第 3 列 — 採集分類", "section_storage": "資料資料夾", "section_behavior": "應用程式行為", "section_updates": "更新", "language": "語言", "language_pending_suffix": "等待社群核驗", "language_pending_note": "部分遊戲詞彙尚待核驗，缺漏項目將安全回退顯示。", "theme": "主題", "theme_dark": "深色", "theme_light": "淺色", "theme_system": "跟隨系統", "opacity": "不透明度", "show_row3": "顯示第 3 列 (採集)", "data_folder": "目前資料夾", "choose_folder": "選擇資料夾...", "open_folder": "開啟資料夾", "folder_updated": "資料資料夾已切換至: {path}", "folder_error": "無法切換資料資料夾: {error}", "close_behavior": "按下關閉按鈕 (X)", "close_to_tray": "隱藏至系統匣", "close_exit": "完全結束 PEP HUD", "start_with_windows": "隨 Windows 啟動", "start_with_windows_saved": "已更新 Windows 開機啟動設定。", "current_version": "目前版本", "check_updates": "檢查更新", "checking_updates": "正在檢查最新版本...", "up_to_date": "目前已是最新版本 (v{version})。", "update_available": "有新版本 v{latest} 可用 ({asset})。", "update_error": "無法檢查更新 (離線或網路錯誤)。", "apply_update": "立即更新", "saved_live": "設定已即時套用。"},
        "tray": {"status_attached": "PEP HUD v{version} · 已連線", "status_waiting": "PEP HUD v{version} · 等待中", "open_manager": "開啟 PEP HUD", "toggle_theme": "切換深色 / 淺色", "rescan_uid": "重新掃描 UID", "open_data_folder": "開啟資料資料夾", "exit_app": "結束 PEP HUD"},
        "controls": {"start_overlay": "啟動懸浮層", "stop_overlay": "停止懸浮層", "overlay_started": "已啟動唯讀懸浮層 (PID {pid})。", "overlay_already_running": "懸浮層已在執行中。", "overlay_stopped_ok": "已送出停止懸浮層要求。", "overlay_not_running": "懸浮層目前未執行。"},
    },
}


# Keys that represent verified game terms (never marked "origin": "app_ui")
GAME_TERM_KEYS: frozenset[str] = frozenset(
    {
        "status_bar.coins",
        "activity.year_round",
        "activity.all_day",
        "activity.any_weather",
        "fauna.fish",
        "fauna.shellfish",
        "fauna.insect",
        "gather.wood",
        "gather.sap",
        "gather.ore",
        "gather.fruit",
        "gather.flower",
        "gather.shell",
        "gather.coral",
        "gather.mushroom",
        "gather.weed",
        "tiers.white",
        "tiers.grey",
        "profiles.col_star_code",
        "profiles.field_star_code",
        "history.col_coins",
    }
)


def _plain_str(val: Any) -> str:
    if isinstance(val, Mapping) and isinstance(val.get("value"), str):
        return val["value"]
    return str(val)


def build_locale_pack(
    lang: str,
    loc_data: Mapping[str, Any],
    cov_info: Mapping[str, Any],
    existing_pack: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a complete locale JSON pack with strict game-term vs app_ui origin tagging."""
    info = LOCALE_REGISTRY[lang]
    gameta_labels = extract_gameta_hud_labels(loc_data)
    fauna_l = gameta_labels["fauna"]
    gather_l = gameta_labels["gather"]
    cond_l = gameta_labels["conditions"]
    misc_l = gameta_labels["misc_game"]

    # Start from existing verified pack for vi/en (preserving in-game VI/EN terms)
    # or from APP_UI_STRINGS_BY_LOCALE for the 13 newly imported locales.
    if lang in ("vi", "en") and existing_pack is not None:
        pack: dict[str, Any] = {}
        for section, body in existing_pack.items():
            if section == "_meta" or not isinstance(body, Mapping):
                continue
            sec_out: dict[str, Any] = {}
            for k, v in body.items():
                full_key = f"{section}.{k}"
                text = _plain_str(v)
                if full_key in GAME_TERM_KEYS:
                    sec_out[k] = {"value": text, "origin": "verified_game"}
                else:
                    sec_out[k] = {"value": text, "origin": "app_ui"}
            pack[section] = sec_out
    else:
        app_ui = APP_UI_STRINGS_BY_LOCALE[lang]
        pack = _wrap_app_ui(app_ui)

        # Inject verified Gameta game terms
        coins_entry = misc_l["coins"] or {"value": "Dough", "origin": "gameta"}
        star_entry = misc_l["star_code"] or {"value": "Star Code", "origin": "gameta"}
        common_entry = misc_l["tier_common"] or {"value": "Plain", "origin": "gameta"}
        grey_entry = misc_l["tier_grey"] or common_entry

        pack["status_bar"]["coins"] = dict(coins_entry)
        pack["history"]["col_coins"] = dict(coins_entry)
        pack["profiles"]["col_star_code"] = dict(star_entry)
        pack["profiles"]["field_star_code"] = dict(star_entry)
        pack["activity"]["year_round"] = dict(cond_l["all_year"])
        pack["activity"]["all_day"] = dict(cond_l["all_day"])
        pack["activity"]["any_weather"] = dict(cond_l["any_weather"])
        pack["fauna"] = {k: dict(v) for k, v in fauna_l.items() if v is not None}
        pack["gather"] = {k: dict(v) for k, v in gather_l.items() if v is not None}
        pack["tiers"]["white"] = dict(common_entry)
        pack["tiers"]["grey"] = dict(grey_entry)

    # Add verified per-locale conditions (habitats, seasons, weather, time) from Gameta
    # For vi, keep canonical Vietnamese terms from catalog_terms.py; for all others use Gameta!
    if lang == "vi":
        pack["conditions"] = {
            "all_year": {"value": "Quanh năm", "origin": "verified_game"},
            "spring": {"value": "Mùa xuân", "origin": "verified_game"},
            "summer": {"value": "Mùa hè", "origin": "verified_game"},
            "autumn": {"value": "Mùa thu", "origin": "verified_game"},
            "winter": {"value": "Mùa đông", "origin": "verified_game"},
            "spr": {"value": "Xuân", "origin": "verified_game"},
            "sum": {"value": "Hè", "origin": "verified_game"},
            "aut": {"value": "Thu", "origin": "verified_game"},
            "win": {"value": "Đông", "origin": "verified_game"},
            "all_day": {"value": "Cả ngày", "origin": "verified_game"},
            "day": {"value": "Ban ngày", "origin": "verified_game"},
            "night": {"value": "Ban đêm", "origin": "verified_game"},
            "any_weather": {"value": "Mọi thời tiết", "origin": "verified_game"},
            "rain": {"value": "Mưa", "origin": "verified_game"},
            "snow": {"value": "Tuyết", "origin": "verified_game"},
            "ocean": {"value": "Đại dương", "origin": "verified_game"},
            "river": {"value": "Sông", "origin": "verified_game"},
            "mountain_lake": {"value": "Hồ núi", "origin": "verified_game"},
            "plains_lake": {"value": "Hồ đồng bằng", "origin": "verified_game"},
            "tidal_zone": {"value": "Vùng triều", "origin": "verified_game"},
            "air": {"value": "Trên không", "origin": "verified_game"},
            "trees": {"value": "Cây cối", "origin": "verified_game"},
            "ground": {"value": "Mặt đất", "origin": "verified_game"},
            "rock": {"value": "Đá", "origin": "verified_game"},
            "flowers": {"value": "Khóm hoa", "origin": "verified_game"},
            "bushes": {"value": "Bụi cây", "origin": "verified_game"},
            "cliff": {"value": "Vách núi", "origin": "verified_game"},
            "crops": {"value": "Cây trồng", "origin": "verified_game"},
        }
    else:
        pack["conditions"] = {k: dict(v) for k, v in cond_l.items() if v is not None}

    # Count HUD labels covered
    hud_label_count = (
        len(pack.get("fauna", {}))
        + len(pack.get("gather", {}))
        + len(pack.get("conditions", {}))
    )

    is_verified = cov_info["status"] == STATUS_VERIFIED
    meta: dict[str, Any] = {
        "locale": lang,
        "native_name": info.native_name,
        "edition": info.edition,
        "status": STATUS_VERIFIED if is_verified else STATUS_COMMUNITY_PENDING,
        "ocr_model": info.ocr_model,
        "gameta_base_url": loc_data["page_base"],
        "gameta_i18n_url": loc_data["messages_resp"].url,
        "gameta_i18n_sha256": loc_data["messages_resp"].sha256,
        "hud_entities_covered": cov_info["hud_covered"],
        "hud_entities_total": cov_info["hud_total"],
        "hud_coverage_pct": cov_info["hud_pct"],
        "full_catalog_entities_covered": cov_info["full_catalog_covered"],
        "hud_labels_covered": hud_label_count,
        "missing_hud_entities_count": cov_info["missing_hud_count"],
        "terminology_source": (
            f"Verified Petit Planet {lang.upper()} in-game UI + catalog.sqlite3 + Gameta ({loc_data['page_base']})"
            if is_verified
            else (
                f"Gameta ({loc_data['page_base']}) slug/ID import: "
                f"{cov_info['hud_covered']}/{cov_info['hud_total']} HUD entities ({cov_info['hud_pct']}%), "
                f"{cov_info['missing_hud_count']} non-Gameta gather gaps pending"
            )
        ),
    }
    if lang != "en" and cov_info["hud_same_as_en"] > 50:
        meta["upstream_note"] = (
            f"Gameta {lang} currently returns English-identical names for "
            f"{cov_info['hud_same_as_en']}/{cov_info['hud_from_gameta']} HUD entities "
            "(UI labels, habitats, seasons, and descriptions are localized)."
        )

    ordered: dict[str, Any] = {"_meta": meta}
    for sec in (
        "app", "status", "status_bar", "activity", "fauna", "gather",
        "tiers", "conditions", "servers", "tabs", "profiles", "history",
        "settings", "tray", "controls",
    ):
        if sec in pack:
            ordered[sec] = pack[sec]
    return ordered


def collect_app_ui_keys(pack: Mapping[str, Any], prefix: str = "") -> list[str]:
    """Return sorted dotted keys marked ``"origin": "app_ui"`` in a locale pack."""
    found: list[str] = []
    for k, v in pack.items():
        if k == "_meta":
            continue
        full = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, Mapping):
            if v.get("origin") == "app_ui":
                found.append(full)
            elif "value" not in v:
                found.extend(collect_app_ui_keys(v, full))
    return sorted(found)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Staged Atomic Catalog Update & CLI
# ---------------------------------------------------------------------------


def run_import(
    *,
    cache_dir: Path = DEFAULT_CACHE_DIR,
    report_path: Path = DEFAULT_REPORT_PATH,
    locales_dir: Path = ROOT / "fishing_intelligence" / "locales",
    catalog_path: Path = BUNDLED_CATALOG,
    manifest_path: Path = SOURCE_MANIFEST,
    delay_seconds: float = 0.20,
    refresh: bool = False,
    apply_db: bool = False,
    write_locales: bool = False,
    opener: Callable[[urllib.request.Request], Any] | None = None,
) -> dict[str, Any]:
    client = PoliteGametaClient(
        cache_dir=cache_dir,
        delay_seconds=delay_seconds,
        refresh=refresh,
        opener=opener,
    )
    fetched = fetch_all_gameta_locales(client)

    input_sha = sha256_file(catalog_path)
    with TemporaryDirectory() as tmp:
        staged_db = Path(tmp) / "catalog.sqlite3"
        shutil.copy2(catalog_path, staged_db)
        conn = sqlite3.connect(str(staged_db))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            db_result = apply_entity_i18n_to_db(conn, fetched)
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            checks = validate_creature_catalog(conn)
            entity_i18n_total = int(conn.execute("SELECT count(*) FROM entity_i18n").fetchone()[0])
            if integrity != "ok":
                raise RuntimeError(f"Staged catalog integrity_check failed: {integrity}")
            if fk_issues:
                raise RuntimeError(f"Staged catalog foreign_key_check failed: {fk_issues}")
            if checks["issues"]:
                raise RuntimeError(f"Creature catalog validation failed: {checks['issues']}")
        finally:
            conn.close()

        staged_sha = sha256_file(staged_db)

        # Build all 15 locale JSON packs
        locale_packs: dict[str, dict[str, Any]] = {}
        hud_labels_counts: dict[str, int] = {}
        for pep_lang, *_ in GAMETA_LOCALE_SPECS:
            existing_path = locales_dir / f"{pep_lang}.json"
            existing_pack = (
                json.loads(existing_path.read_text(encoding="utf-8"))
                if existing_path.is_file()
                else None
            )
            pack = build_locale_pack(
                pep_lang,
                fetched["locales"][pep_lang],
                db_result["coverage"][pep_lang],
                existing_pack=existing_pack,
            )
            locale_packs[pep_lang] = pack
            hud_labels_counts[pep_lang] = int(pack["_meta"]["hud_labels_covered"])

        if write_locales:
            locales_dir.mkdir(parents=True, exist_ok=True)
            for pep_lang, pack in locale_packs.items():
                target = locales_dir / f"{pep_lang}.json"
                tmp_loc = locales_dir / f".{pep_lang}.json.tmp"
                tmp_loc.write_text(
                    json.dumps(pack, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                tmp_loc.replace(target)

        if apply_db:
            atomic_tmp = catalog_path.with_suffix(".sqlite3.staging")
            shutil.copy2(staged_db, atomic_tmp)
            atomic_tmp.replace(catalog_path)
            if manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["catalog_sha256"] = staged_sha
                manifest["snapshot_version"] = "2026-12-24.1"
                manifest["gameta_i18n_revision"] = {
                    "date": "2026-12-24",
                    "input_catalog_sha256": input_sha,
                    "output_catalog_sha256": staged_sha,
                    "locales_imported": len(GAMETA_LOCALE_SPECS),
                    "entity_i18n_rows": entity_i18n_total,
                    "hud_entities_total": db_result["hud_total"],
                    "verified_locales": sorted(
                        lang for lang, c in db_result["coverage"].items() if c["status"] == STATUS_VERIFIED
                    ),
                    "community_pending_locales": sorted(
                        lang for lang, c in db_result["coverage"].items() if c["status"] != STATUS_VERIFIED
                    ),
                    "root_url": fetched["endpoints"]["root_url"],
                    "root_sha256": fetched["endpoints"]["root_sha256"],
                    "user_agent": USER_AGENT,
                    "verification": {
                        "integrity": "ok",
                        "foreign_keys": 0,
                        "creature_issues": 0,
                    },
                }
                manifest_tmp = manifest_path.with_suffix(".json.staging")
                manifest_tmp.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                manifest_tmp.replace(manifest_path)

    app_ui_keys = collect_app_ui_keys(locale_packs["en"])
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "user_agent": USER_AGENT,
        "network_requests": client.network_requests,
        "cache_hits": client.cache_hits,
        "input_catalog_sha256": input_sha,
        "output_catalog_sha256": staged_sha,
        "entity_i18n_rows": entity_i18n_total,
        "hud_total": db_result["hud_total"],
        "full_catalog_total": db_result["full_catalog_total"],
        "hud_labels_counts": hud_labels_counts,
        "coverage": db_result["coverage"],
        "samples": db_result["samples"],
        "app_ui_keys": app_ui_keys,
        "applied_db": apply_db,
        "wrote_locales": write_locales,
    }
    if report_path is not None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Polite read-only 15-locale Gameta i18n importer for PEP HUD.")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT_PATH)
    parser.add_argument("--delay", type=float, default=0.20, help="Polite delay between live HTTP requests (seconds).")
    parser.add_argument("--refresh", action="store_true", help="Ignore local cache and re-fetch live.")
    parser.add_argument("--write-locales", action="store_true", help="Write all 15 fishing_intelligence/locales/<lang>.json files.")
    parser.add_argument("--apply", action="store_true", help="Atomically replace bundled catalog.sqlite3 and update source-manifest.json.")
    args = parser.parse_args(argv)

    report = run_import(
        cache_dir=args.cache_dir,
        report_path=args.report,
        delay_seconds=args.delay,
        refresh=args.refresh,
        apply_db=args.apply,
        write_locales=args.write_locales,
    )
    print(f"entity_i18n rows: {report['entity_i18n_rows']} (net={report['network_requests']}, cache={report['cache_hits']})")
    print(f"input_sha256 : {report['input_catalog_sha256']}")
    print(f"output_sha256: {report['output_catalog_sha256']}")
    print("\nLang    | HUD Covered | Full Catalog | HUD Labels | Status            | Same-as-EN")
    print("--------|-------------|--------------|------------|-------------------|-----------")
    for pep_lang, *_ in GAMETA_LOCALE_SPECS:
        c = report["coverage"][pep_lang]
        lbl = report["hud_labels_counts"][pep_lang]
        print(
            f"{pep_lang:7s} | {c['hud_covered']:3d}/{c['hud_total']:<3d} ({c['hud_pct']:5.1f}%)"
            f" | {c['full_catalog_covered']:4d}/{c['full_catalog_total']:<4d}"
            f"    | {lbl:10d} | {c['status']:17s} | {c['hud_same_as_en']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
