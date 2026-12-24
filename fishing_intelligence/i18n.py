# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""15-language official Petit Planet i18n registry and verified locale loader.

Strictly enforces the zero-hallucination terminology rule:
- All 15 official Petit Planet in-game languages (grouped into ``latin`` and
  ``cjk`` editions) are registered with explicit metadata.
- Only languages with verified official in-game terminology (currently ``vi``
  and ``en`` in the bundled catalog, plus any verified community drop-in pack)
  have ``status == "verified"`` and localized game entity resolution.
- Languages awaiting verified official game terms remain explicitly marked
  ``status == "community_pending"`` — never machine-translated or fabricated.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
import sys
from typing import Any, Mapping


APP_VERSION = "1.0.2"
DEFAULT_LANGUAGE = "vi"
GAME_LANGUAGE_AUTO = "auto"
DEFAULT_GAME_LANGUAGE = GAME_LANGUAGE_AUTO
DEFAULT_EDITION = "latin"
SUPPORTED_EDITIONS: tuple[str, ...] = ("latin", "cjk")
LOCALES_DIR = Path(__file__).resolve().with_name("locales")

STATUS_VERIFIED = "verified"
STATUS_COMMUNITY_PENDING = "community_pending"


@dataclass(frozen=True, slots=True)
class LocaleInfo:
    """Metadata for one of the 15 official Petit Planet in-game languages."""

    code: str
    native_name: str
    edition: str
    status: str
    ocr_model: str
    gameta_slug: str
    gameta_audit: str
    terminology_source: str | None = None

    @property
    def is_verified(self) -> bool:
        return self.status == STATUS_VERIFIED


# Exact 15 official Petit Planet in-game languages (9 Latin + 6 CJK/Non-Latin).
_BUILTIN_LOCALES: tuple[LocaleInfo, ...] = (
    # --- Latin Edition (9 languages sharing latin_PP-OCRv5) ---
    LocaleInfo(
        code="vi",
        native_name="Tiếng Việt",
        edition="latin",
        status=STATUS_VERIFIED,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="vi",
        gameta_audit="localized_complete_in_catalog",
        terminology_source="catalog.sqlite3 (2,322 VI aliases across 24 domains) + verified in-game VN UI",
    ),
    LocaleInfo(
        code="en",
        native_name="English",
        edition="latin",
        status=STATUS_VERIFIED,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="",
        gameta_audit="localized_complete_in_catalog",
        terminology_source="catalog.sqlite3 (2,752 EN aliases across gameplay domains) + verified in-game EN UI",
    ),
    LocaleInfo(
        code="es",
        native_name="Español",
        edition="latin",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="es",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="id",
        native_name="Bahasa Indonesia",
        edition="latin",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="id",
        gameta_audit="gameta_imported_597_of_618_hud_upstream_en_species_fallback",
    ),
    LocaleInfo(
        code="fr",
        native_name="Français",
        edition="latin",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="fr",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="de",
        native_name="Deutsch",
        edition="latin",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="de",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="pt",
        native_name="Português",
        edition="latin",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="pt",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="tr",
        native_name="Türkçe",
        edition="latin",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="tr",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="it",
        native_name="Italiano",
        edition="latin",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="latin_PP-OCRv5",
        gameta_slug="it",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    # --- CJK / Non-Latin Edition (6 languages) ---
    LocaleInfo(
        code="zh-CN",
        native_name="简体中文",
        edition="cjk",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="ch_PP-OCRv5",
        gameta_slug="zh-hans",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="zh-TW",
        native_name="繁體中文",
        edition="cjk",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="chinese_cht_PP-OCRv5",
        gameta_slug="zh-hant",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="ja",
        native_name="日本語",
        edition="cjk",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="japan_PP-OCRv5",
        gameta_slug="ja",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="ko",
        native_name="한국어",
        edition="cjk",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="korean_PP-OCRv5",
        gameta_slug="ko",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="ru",
        native_name="Русский",
        edition="cjk",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="cyrillic_PP-OCRv5",
        gameta_slug="ru",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
    LocaleInfo(
        code="th",
        native_name="ภาษาไทย",
        edition="cjk",
        status=STATUS_COMMUNITY_PENDING,
        ocr_model="th_PP-OCRv5",
        gameta_slug="th",
        gameta_audit="gameta_imported_597_of_618_hud_21_non_gameta_gaps",
    ),
)

LOCALE_REGISTRY: dict[str, LocaleInfo] = {item.code: item for item in _BUILTIN_LOCALES}
SUPPORTED_LANGUAGES: tuple[str, ...] = tuple(item.code for item in _BUILTIN_LOCALES)
LATIN_LANGUAGES: tuple[str, ...] = tuple(item.code for item in _BUILTIN_LOCALES if item.edition == "latin")
CJK_LANGUAGES: tuple[str, ...] = tuple(item.code for item in _BUILTIN_LOCALES if item.edition == "cjk")

_LANGUAGE_ALIASES: dict[str, str] = {
    "vi": "vi", "vi-vn": "vi", "vn": "vi",
    "en": "en", "en-us": "en", "en-gb": "en",
    "es": "es", "es-es": "es", "es-la": "es", "es-419": "es",
    "id": "id", "id-id": "id",
    "fr": "fr", "fr-fr": "fr",
    "de": "de", "de-de": "de",
    "pt": "pt", "pt-br": "pt", "pt-pt": "pt",
    "tr": "tr", "tr-tr": "tr",
    "it": "it", "it-it": "it",
    "zh-cn": "zh-CN", "zh-hans": "zh-CN", "zh": "zh-CN", "chs": "zh-CN",
    "zh-tw": "zh-TW", "zh-hant": "zh-TW", "zh-hk": "zh-TW", "cht": "zh-TW",
    "ja": "ja", "ja-jp": "ja", "jp": "ja",
    "ko": "ko", "ko-kr": "ko", "kr": "ko",
    "ru": "ru", "ru-ru": "ru",
    "th": "th", "th-th": "th",
}

# Verified in-game EN habitat / season / time / weather terms for Activity Overlay
# when locale == "en" (strictly paired with catalog_terms.py Vietnamese terms).
_VERIFIED_CONDITION_EN: dict[str, str] = {
    "quanh năm": "All Year",
    "mùa xuân": "Spring",
    "xuân": "Spring",
    "mùa hè": "Summer",
    "hè": "Summer",
    "mùa hạ": "Summer",
    "hạ": "Summer",
    "mùa thu": "Autumn",
    "thu": "Autumn",
    "mùa đông": "Winter",
    "đông": "Winter",
    "mùa tuyết phủ": "Snowy Season",
    "mọi thời tiết": "Any Weather",
    "mưa": "Rain",
    "tuyết": "Snow",
    "cả ngày": "All Day",
    "ban ngày": "Day",
    "ngày": "Day",
    "ban đêm": "Night",
    "đêm": "Night",
    "đại dương": "Ocean",
    "biển ven bờ": "Coast",
    "sông": "River",
    "hồ núi": "Mountain Lake",
    "hồ đồng bằng": "Plains Lake",
    "dưới thác nước": "Waterfall",
    "vùng ven biển": "Shore",
    "vùng triều": "Tidal Zone",
    "trên không": "Air",
    "cây cối": "Trees",
    "trên cành cây": "Tree Branch",
    "mặt đất": "Ground",
    "bãi cỏ": "Grass",
    "đá": "Rock",
    "quặng": "Ore",
    "khóm hoa": "Flowers",
    "gần hoa": "Near Flowers",
    "bụi cây": "Bushes",
    "gần bụi cây": "Near Bushes",
    "vách núi": "Cliff",
    "vách đá": "Cliff",
    "cây trồng": "Crops",
    "gần cây trồng": "Near Crops",
}


def normalize_edition(value: object, *, default: str = DEFAULT_EDITION) -> str:
    """Normalize edition into ``'latin'`` or ``'cjk'``."""
    token = str(value or "").strip().casefold()
    if token in SUPPORTED_EDITIONS:
        return token
    return default if default in SUPPORTED_EDITIONS else DEFAULT_EDITION


def get_active_edition() -> str:
    """Return the active build/runtime edition (``'latin'`` or ``'cjk'``).

    Precedence:
    1. Explicit ``PEP_HUD_EDITION`` environment variable.
    2. Bundled ``edition.json`` (written by portable builds next to the exe /
       ``_MEIPASS`` / package root).
    3. Default ``'latin'``.
    """
    env_val = os.environ.get("PEP_HUD_EDITION", "").strip()
    if env_val:
        return normalize_edition(env_val, default=DEFAULT_EDITION)
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        candidates.append(exe_dir / "edition.json")
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "edition.json")
    pkg_dir = Path(__file__).resolve().parent
    candidates.extend((pkg_dir / "edition.json", pkg_dir.parent / "edition.json"))
    for cfg in candidates:
        if cfg.is_file():
            try:
                raw = json.loads(cfg.read_text(encoding="utf-8"))
                if isinstance(raw, Mapping) and raw.get("edition"):
                    return normalize_edition(raw["edition"], default=DEFAULT_EDITION)
            except (OSError, ValueError, json.JSONDecodeError):
                continue
    return DEFAULT_EDITION


def list_selectable_locales(
    *,
    edition: str | None = None,
    frozen: bool | None = None,
    locales_dir: Path | None = None,
) -> tuple[LocaleInfo, ...]:
    """Return languages selectable in the Settings UI for the active build mode.

    - Frozen portable builds or explicit edition filter: 9 Latin languages for
      ``latin``, 6 Non-Latin languages for ``cjk``.
    - Source/dev runs without an explicit edition filter: all 15 official languages.
    """
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else bool(frozen)
    if edition is not None:
        return list_locales(edition=normalize_edition(edition), locales_dir=locales_dir)
    if is_frozen:
        return list_locales(edition=get_active_edition(), locales_dir=locales_dir)
    return list_locales(edition=None, locales_dir=locales_dir)


def normalize_language(value: object, *, default: str = DEFAULT_LANGUAGE) -> str:
    """Normalize a language tag into one of the 15 official Petit Planet codes."""
    if value is None:
        return default
    raw = str(value).strip().replace("_", "-")
    if not raw:
        return default
    if raw in LOCALE_REGISTRY:
        return raw
    folded = raw.casefold()
    if folded in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[folded]
    prefix = folded.split("-", 1)[0]
    if prefix in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[prefix]
    return default


def normalize_game_language(value: object, *, default: str = DEFAULT_GAME_LANGUAGE) -> str:
    """Normalize in-game OCR/catalog language into ``'auto'`` or one of the 15 official codes."""
    if value is None:
        return default
    raw = str(value).strip().replace("_", "-")
    if not raw:
        return default
    if raw.casefold() in {"auto", "auto-detect", "autodetect", "default"}:
        return GAME_LANGUAGE_AUTO
    fallback = default if default == GAME_LANGUAGE_AUTO else normalize_language(default)
    normalized = normalize_language(raw, default="")
    return normalized if normalized else fallback


def allowed_game_languages(
    game_language: object = DEFAULT_GAME_LANGUAGE,
    *,
    edition: str | None = None,
) -> tuple[str, ...]:
    """Return the ordered tuple of catalog/OCR languages enabled for banner matching.

    - When ``game_language == 'auto'``:
      * ``edition == 'latin'`` -> 9 Latin languages (``vi, en, es, id, fr, de, pt, tr, it``)
      * ``edition == 'cjk'`` -> 6 CJK/Non-Latin languages + ``en``
      * ``edition is None`` -> all 15 official languages
    - When ``game_language`` is an explicit official language code:
      * Returns that exact language (single-element tuple).
    """
    normalized = normalize_game_language(game_language)
    if normalized != GAME_LANGUAGE_AUTO:
        return (normalized,)
    if edition is None:
        return SUPPORTED_LANGUAGES
    ed = normalize_edition(edition)
    if ed == "latin":
        return LATIN_LANGUAGES
    return (*CJK_LANGUAGES, "en")


_CONDITION_TERM_TO_KEY: dict[str, str] = {
    "quanh năm": "conditions.all_year",
    "mùa xuân": "conditions.spring",
    "xuân": "conditions.spr",
    "mùa hè": "conditions.summer",
    "hè": "conditions.sum",
    "mùa hạ": "conditions.summer",
    "hạ": "conditions.sum",
    "mùa thu": "conditions.autumn",
    "thu": "conditions.aut",
    "mùa đông": "conditions.winter",
    "đông": "conditions.win",
    "mọi thời tiết": "conditions.any_weather",
    "mưa": "conditions.rain",
    "tuyết": "conditions.snow",
    "cả ngày": "conditions.all_day",
    "ban ngày": "conditions.day",
    "ngày": "conditions.day",
    "ban đêm": "conditions.night",
    "đêm": "conditions.night",
    "đại dương": "conditions.ocean",
    "biển ven bờ": "conditions.ocean",
    "sông": "conditions.river",
    "hồ núi": "conditions.mountain_lake",
    "hồ đồng bằng": "conditions.plains_lake",
    "vùng ven biển": "conditions.tidal_zone",
    "vùng triều": "conditions.tidal_zone",
    "trên không": "conditions.air",
    "cây cối": "conditions.trees",
    "trên cành cây": "conditions.trees",
    "mặt đất": "conditions.ground",
    "bãi cỏ": "conditions.ground",
    "đá": "conditions.rock",
    "khóm hoa": "conditions.flowers",
    "gần hoa": "conditions.flowers",
    "bụi cây": "conditions.bushes",
    "gần bụi cây": "conditions.bushes",
    "vách núi": "conditions.cliff",
    "vách đá": "conditions.cliff",
    "cây trồng": "conditions.crops",
    "gần cây trồng": "conditions.crops",
    # Verified English condition aliases so EN terms normalize back to any app_language (including VI).
    "all year": "conditions.all_year",
    "year-round": "conditions.all_year",
    "spring": "conditions.spring",
    "spr": "conditions.spr",
    "summer": "conditions.summer",
    "sum": "conditions.sum",
    "autumn": "conditions.autumn",
    "aut": "conditions.aut",
    "fall": "conditions.autumn",
    "winter": "conditions.winter",
    "win": "conditions.win",
    "any weather": "conditions.any_weather",
    "rain": "conditions.rain",
    "rainy": "conditions.rain",
    "snow": "conditions.snow",
    "snowy": "conditions.snow",
    "all day": "conditions.all_day",
    "day": "conditions.day",
    "daytime": "conditions.day",
    "night": "conditions.night",
    "nighttime": "conditions.night",
    "ocean": "conditions.ocean",
    "sea": "conditions.ocean",
    "coast": "conditions.ocean",
    "river": "conditions.river",
    "rivers": "conditions.river",
    "mountain lake": "conditions.mountain_lake",
    "highland lake": "conditions.mountain_lake",
    "plains lake": "conditions.plains_lake",
    "lowland lake": "conditions.plains_lake",
    "tidal zone": "conditions.tidal_zone",
    "intertidal zone": "conditions.tidal_zone",
    "shore": "conditions.tidal_zone",
    "air": "conditions.air",
    "airborne": "conditions.air",
    "trees": "conditions.trees",
    "tree branch": "conditions.trees",
    "ground": "conditions.ground",
    "grass": "conditions.ground",
    "rock": "conditions.rock",
    "flowers": "conditions.flowers",
    "flower beds": "conditions.flowers",
    "near flowers": "conditions.flowers",
    "bushes": "conditions.bushes",
    "shrubs": "conditions.bushes",
    "near bushes": "conditions.bushes",
    "cliff": "conditions.cliff",
    "cliffs": "conditions.cliff",
    "crops": "conditions.crops",
    "near crops": "conditions.crops",
}


def _flatten_strings(payload: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for key, value in payload.items():
        if key == "_meta":
            continue
        full_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            if isinstance(value.get("value"), str) and "origin" in value:
                flat[full_key] = value["value"]
            else:
                flat.update(_flatten_strings(value, full_key))
        elif isinstance(value, str):
            flat[full_key] = value
    return flat


def _flatten_origins(payload: Mapping[str, Any], prefix: str = "") -> dict[str, str]:
    origins: dict[str, str] = {}
    for key, value in payload.items():
        if key == "_meta":
            continue
        full_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, Mapping):
            if isinstance(value.get("value"), str) and isinstance(value.get("origin"), str):
                origins[full_key] = value["origin"]
            else:
                origins.update(_flatten_origins(value, full_key))
        elif isinstance(value, str):
            origins[full_key] = "plain"
    return origins


def _locale_file_path(code: str, locales_dir: Path | None = None) -> Path:
    base = Path(locales_dir) if locales_dir is not None else LOCALES_DIR
    return base / f"{code}.json"


def _read_locale_json(code: str, locales_dir: Path | None = None) -> dict[str, Any] | None:
    path = _locale_file_path(code, locales_dir)
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def get_locale_info(code: object, *, locales_dir: Path | None = None) -> LocaleInfo:
    """Return :class:`LocaleInfo` for a language, honoring verified drop-in packs."""
    normalized = normalize_language(code)
    base = LOCALE_REGISTRY[normalized]
    if base.is_verified and locales_dir is None:
        return base
    raw = _read_locale_json(normalized, locales_dir=locales_dir)
    if raw is not None:
        meta = raw.get("_meta")
        if (
            isinstance(meta, Mapping)
            and meta.get("status") == STATUS_VERIFIED
            and isinstance(meta.get("terminology_source"), str)
            and meta["terminology_source"].strip()
        ):
            return LocaleInfo(
                code=base.code,
                native_name=str(meta.get("native_name") or base.native_name),
                edition=base.edition,
                status=STATUS_VERIFIED,
                ocr_model=base.ocr_model,
                gameta_slug=base.gameta_slug,
                gameta_audit=base.gameta_audit,
                terminology_source=meta["terminology_source"].strip(),
            )
    return base


def list_locales(
    *,
    edition: str | None = None,
    locales_dir: Path | None = None,
) -> tuple[LocaleInfo, ...]:
    """List registered official languages (all 15 by default, or filtered by edition)."""
    target_edition = normalize_edition(edition) if edition is not None else None
    items = [get_locale_info(item.code, locales_dir=locales_dir) for item in _BUILTIN_LOCALES]
    if target_edition is not None:
        items = [item for item in items if item.edition == target_edition]
    return tuple(items)


def verified_locales(
    *,
    edition: str | None = None,
    locales_dir: Path | None = None,
) -> tuple[LocaleInfo, ...]:
    """Return only languages with verified official game terminology."""
    return tuple(item for item in list_locales(edition=edition, locales_dir=locales_dir) if item.is_verified)


def pending_locales(
    *,
    edition: str | None = None,
    locales_dir: Path | None = None,
) -> tuple[LocaleInfo, ...]:
    """Return languages marked ``community_pending`` awaiting verified game terms."""
    return tuple(item for item in list_locales(edition=edition, locales_dir=locales_dir) if not item.is_verified)


def is_verified_locale(code: object, *, locales_dir: Path | None = None) -> bool:
    """Return True iff the language has verified official terminology."""
    return get_locale_info(code, locales_dir=locales_dir).is_verified


@lru_cache(maxsize=32)
def _load_locale_strings_cached(code: str, locales_dir_str: str) -> dict[str, str]:
    raw = _read_locale_json(code, locales_dir=Path(locales_dir_str))
    if raw is None:
        return {}
    return _flatten_strings(raw)


def load_locale_strings(code: object, *, locales_dir: Path | None = None) -> dict[str, str]:
    """Load flattened UTF-8 UI strings for a registered locale pack on disk."""
    normalized = normalize_language(code)
    base = str((Path(locales_dir) if locales_dir is not None else LOCALES_DIR).resolve())
    return dict(_load_locale_strings_cached(normalized, base))


def clear_locale_cache() -> None:
    """Clear the cached locale string tables (useful after community pack drop-in)."""
    _load_locale_strings_cached.cache_clear()


def t(
    key: str,
    locale: object = DEFAULT_LANGUAGE,
    *,
    locales_dir: Path | None = None,
    **kwargs: object,
) -> str:
    """Translate a dotted UI key with automatic English (``en``) fallback.

    Fallback order (never blank, never fabricated):
    1. Requested locale pack on disk (non-empty value).
    2. English (``en``) reference pack.
    3. Vietnamese (``vi``) reference pack.
    4. Raw ``key`` (never raises KeyError).
    """
    normalized = normalize_language(locale)
    base = str((Path(locales_dir) if locales_dir is not None else LOCALES_DIR).resolve())
    text = _load_locale_strings_cached(normalized, base).get(key)
    if not text and normalized != "en":
        text = _load_locale_strings_cached("en", base).get(key)
    if not text and normalized != "vi":
        text = _load_locale_strings_cached("vi", base).get(key)
    if not text:
        return key
    if kwargs:
        try:
            return text.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return text
    return text


def validate_locale_completeness(
    *,
    reference: str = "vi",
    locales_dir: Path | None = None,
) -> dict[str, list[str]]:
    """Verify every verified locale defines all keys present in ``reference``."""
    ref_strings = load_locale_strings(reference, locales_dir=locales_dir)
    ref_keys = set(ref_strings)
    missing_by_locale: dict[str, list[str]] = {}
    for info in verified_locales(locales_dir=locales_dir):
        strings = load_locale_strings(info.code, locales_dir=locales_dir)
        missing = sorted(ref_keys - set(strings))
        if missing:
            missing_by_locale[info.code] = missing
    return missing_by_locale


def load_locale_origins(code: object, *, locales_dir: Path | None = None) -> dict[str, str]:
    """Return ``{dotted_key: origin}`` for a locale pack file (``app_ui`` / ``gameta`` / ``verified_game``)."""
    normalized = normalize_language(code)
    raw = _read_locale_json(normalized, locales_dir=locales_dir)
    if raw is None:
        return {}
    return _flatten_origins(raw)


def validate_all_locale_packs(
    *,
    reference: str = "vi",
    locales_dir: Path | None = None,
) -> dict[str, list[str]]:
    """Verify every locale pack JSON file on disk defines all keys present in ``reference``."""
    ref_raw = _read_locale_json(reference, locales_dir=locales_dir)
    if ref_raw is None:
        return {}
    ref_keys = set(_flatten_strings(ref_raw))
    missing_by_locale: dict[str, list[str]] = {}
    for info in list_locales(locales_dir=locales_dir):
        raw = _read_locale_json(info.code, locales_dir=locales_dir)
        if raw is None:
            missing_by_locale[info.code] = sorted(ref_keys)
            continue
        missing = sorted(ref_keys - set(_flatten_strings(raw)))
        if missing:
            missing_by_locale[info.code] = missing
    return missing_by_locale


def localize_condition_term(
    term: str | None,
    locale: object = DEFAULT_LANGUAGE,
    *,
    locales_dir: Path | None = None,
) -> str:
    """Localize a verified habitat/season/time/weather term with English (``en``) fallback."""
    raw = str(term or "").strip()
    if not raw:
        return ""
    lang = normalize_language(locale)
    base = str((Path(locales_dir) if locales_dir is not None else LOCALES_DIR).resolve())

    def _translate_single(token: str) -> str:
        folded = " ".join(token.casefold().split())
        cond_key = _CONDITION_TERM_TO_KEY.get(folded)
        if lang == "vi":
            # Preserve already-Vietnamese verified terms directly; translate EN condition aliases into VI.
            if folded in _VERIFIED_CONDITION_EN:
                return token.strip()
            if cond_key is not None:
                vi_val = _load_locale_strings_cached("vi", base).get(cond_key)
                if vi_val:
                    return vi_val
            return token.strip()
        if lang == "en":
            direct_en = _VERIFIED_CONDITION_EN.get(folded)
            if direct_en is not None:
                return direct_en
            if cond_key is not None:
                en_val = _load_locale_strings_cached("en", base).get(cond_key)
                if en_val:
                    return en_val
            return token.strip()
        if cond_key is not None:
            resolved = _load_locale_strings_cached(lang, base).get(cond_key)
            if resolved:
                return resolved
        # Automatic English (en) fallback when the selected locale lacks a term.
        direct_en = _VERIFIED_CONDITION_EN.get(folded)
        if direct_en is not None:
            return direct_en
        if cond_key is not None:
            en_val = _load_locale_strings_cached("en", base).get(cond_key)
            if en_val:
                return en_val
        return token.strip()

    if "/" in raw:
        return "/".join(_translate_single(p) for p in raw.split("/") if p.strip())
    return _translate_single(raw)


def resolve_localized_entity_name(
    database: Any,
    canonical_id: str | None,
    locale: object = DEFAULT_LANGUAGE,
    *,
    fallback: str | None = None,
) -> str | None:
    """Resolve a verified localized entity display name from the catalog.

    Queries ``database.localized_entity_name(canonical_id, lang)`` across all
    15 official languages (``entity_i18n`` -> ``catalog_entity_aliases`` ->
    automatic English ``en`` fallback -> ``canonical_name``), never returning
    blank or fabricating translations.
    """
    if not canonical_id:
        return fallback
    lang = normalize_language(locale)
    if database is not None:
        resolver = getattr(database, "localized_entity_name", None)
        if callable(resolver):
            resolved = resolver(canonical_id, lang)
            if isinstance(resolved, str) and resolved.strip():
                return resolved.strip()
            if lang != "en":
                en_resolved = resolver(canonical_id, "en")
                if isinstance(en_resolved, str) and en_resolved.strip():
                    return en_resolved.strip()
    return fallback


__all__ = [
    "APP_VERSION",
    "CJK_LANGUAGES",
    "DEFAULT_EDITION",
    "DEFAULT_GAME_LANGUAGE",
    "DEFAULT_LANGUAGE",
    "GAME_LANGUAGE_AUTO",
    "LATIN_LANGUAGES",
    "LOCALES_DIR",
    "LOCALE_REGISTRY",
    "LocaleInfo",
    "STATUS_COMMUNITY_PENDING",
    "STATUS_VERIFIED",
    "SUPPORTED_EDITIONS",
    "SUPPORTED_LANGUAGES",
    "allowed_game_languages",
    "clear_locale_cache",
    "get_active_edition",
    "get_locale_info",
    "is_verified_locale",
    "list_locales",
    "list_selectable_locales",
    "load_locale_origins",
    "load_locale_strings",
    "localize_condition_term",
    "normalize_edition",
    "normalize_game_language",
    "normalize_language",
    "pending_locales",
    "resolve_localized_entity_name",
    "t",
    "validate_all_locale_packs",
    "validate_locale_completeness",
    "verified_locales",
]
