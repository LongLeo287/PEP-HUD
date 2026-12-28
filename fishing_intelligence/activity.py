# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Evidence-gated activity events shared by the two native overlay surfaces."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone, tzinfo
import math
import os
import re
from typing import Any, Callable, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .catch_panel import (
    CatchPanelEvent,
    CatchPanelFrame,
    PanelOwnership,
    _candidate_vowel_drop_matches,
    _comparison_keys,
    _folded_words,
    _unique_vowel_drop_match,
)
from .database import CHANGE_CATEGORIES
from .i18n import (
    DEFAULT_GAME_LANGUAGE,
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    allowed_game_languages,
    normalize_game_language,
    normalize_language,
)
from .ocr_corrections import normalize_banner_ocr_variants

_ACTIVITY_LOCALE_PRIORITY: dict[str, int] = {code: idx for idx, code in enumerate(SUPPORTED_LANGUAGES)}


ACTIVITY_LABELS = {
    "catch": ("Câu cá", "🎣"),
    "shellfish_pickup": ("Gắp sinh vật biển", "🌊"),
    "insect_catch": ("Bắt côn trùng", "🐞"),
    "flower_water": ("Tưới hoa", "💧"),
    "tree_water": ("Tưới cây", "💧"),
    "tree_chop": ("Chặt cây", "🪓"),
    "gather": ("Nhặt", "✋"),
    "coin_pickup": ("Nhặt xu", "🪙"),
    "flower_plant": ("Trồng hoa", "🌱"),
    "flower_harvest": ("Thu hoạch hoa", "🌼"),
    "fruit_harvest": ("Thu hoạch trái cây", "🍎"),
    "crop_harvest": ("Thu hoạch cây trồng", "🌾"),
    "tree_plant": ("Trồng cây", "🌱"),
    "tree_harvest": ("Thu hoạch cây", "🌳"),
}

GATHER_CATEGORIES: tuple[str, ...] = (
    "wood", "sap", "ore", "fruit", "flower", "shell", "coral", "mushroom", "weed", "crop",
)
GATHER_LABELS = {
    "wood": ("Gỗ", "🪵"),
    "sap": ("Nhựa cây", "🟠"),
    "ore": ("Quặng", "⛏"),
    "fruit": ("Trái cây", "🍎"),
    "flower": ("Hoa", "🌼"),
    "shell": ("Vỏ sò", "🐚"),
    "coral": ("San hô", "🪸"),
    "mushroom": ("Nấm", "🍄"),
    "weed": ("Cỏ dại", "🌿"),
    "crop": ("Cây trồng", "🌾"),
}
_LEGACY_GATHER_LABELS = {
    "coral_branch": ("San hô", "🪸"),
}
_GATHER_CATEGORY_NORMALIZE = {
    "coral_branch": "coral",
}
GATHER_ALLOWED_CATEGORIES = frozenset((*GATHER_LABELS, *_LEGACY_GATHER_LABELS))
_HARVEST_GROUPS = {"flower_harvest": "flower", "fruit_harvest": "fruit", "crop_harvest": "crop"}
GATHER_EVENT_TYPES = frozenset({"gather", *_HARVEST_GROUPS})
FAUNA_COIN_EVENT_TYPES = frozenset({"catch", "shellfish_pickup", "insect_catch"})
COIN_PICKUP_CANONICAL_ID = "currency:xu"
COIN_PICKUP_CANONICAL_NAME = "Xu"
_EXCLUDED_GATHER_ENTITY_KINDS = frozenset({
    "flower_seed",
    "flower_breeding",
    "dug_plant",
    "seedling",
    "crop_seed",
    "tree_seed",
})
_EXCLUDED_GATHER_MARKERS = re.compile(
    r"\b(?:flower trees?|flower plants?|seeds?|seedlings?|saplings?|buds?|sprouts?|shrubs?|bushes?|"
    r"breeding|recipes?|hybrid|crop family|"
    r"min(?:e|ing) points?|(?:ore|resource) nodes?|deposits?|cay hoa|nu hoa|mam hoa|hat giong|hat hoa|"
    r"cay con|cay giong|lai tao|lai hoa|diem khai thac|mo (?:quang|thach anh|vang|da)|"
    r"quang (?:sat|dong|thach anh) (?:kim luu|nguyen chat)|"
    r"actions?|tools?|setup|preview|selection|planting|sowing|watering|digging|xem truoc|"
    r"chi dao|dao dat|xeng|binh tuoi|tuoi nuoc|chat cay|"
    r"knospen?|setzlinge?|samen|pflanzen?|strauch|"
    r"boutons?|germes?|graines?|arbustes?|"
    r"plantulas?|semillas?|matas?|"
    r"botoes|botao|mudas?|sementes?|"
    r"bocciol[io]|piantin[ae]|semi|piant[ae]|"
    r"tomurcugu|tomurcuk|fidesi|fide|tohumu|tohum|bitkisi|bitki)\b|"
    r"^(?:cay|nu|mam|brote|brotes)\b|"
    r"\b(?:plant|plants)\b|"
    r"^(?:(?:chi|da|dang) )?(?:xuc|cuoc|gieo|trong|tuoi|chon|shovel|hoe|dig|sow|plant|select)\b"
)
_EXCLUDED_PLANT_STAGE_NONLATIN = re.compile(
    r"(?:の株|の蕾|の苗|の種|꽃봉오리|모종|씨앗|"
    r"花苞|花蕾|幼苗|花苗|种子|種子|植株|盆栽|"
    r"бутон|росток|семена|куст|саженец|"
    r"ดอกตูม|ต้นกล้า|เมล็ด|^ต้น)"
)
_EXCLUDED_PLANT_STAGE_EXEMPT = frozenset({"brote de bambu"})
_EXCLUDED_WEED_MARKERS = re.compile(
    r"\b(?:flower trees?|seeds?|seedlings?|saplings?|buds?|sprouts?|breeding|recipes?|hybrid|crop family|"
    r"cay hoa|nu hoa|mam hoa|hat giong|hat hoa|cay con|cay giong|lai tao|lai hoa|"
    r"actions?|tools?|setup|preview|selection|planting|sowing|watering|digging|xem truoc|"
    r"chi dao|dao dat|xeng|binh tuoi|tuoi nuoc|chat cay)\b"
)
_RESULT_ANCHOR = re.compile(r"activity_banner(?:_row_[1-9]\d*)?|catch_result_(?:panel|lower_left|top_right)")

_ACTION_DOMAINS = {
    "shellfish_pickup": {"shore", "shore_creatures", "sea_creatures", "sea_creature", "shellfish"},
    "insect_catch": {"insects", "insect", "bugs", "bug"},
    "flower_harvest": {"flowers", "flower"},
    "fruit_harvest": {"fruit", "fruits", "crops", "trees", "tree", "foods"},
    "crop_harvest": {"crops"},
}

_SUBTYPES = {
    "shell": {"shell", "shells", "seashell", "seashells", "vỏ sò", "vỏ ốc", "gather_shell"},
    "fruit": {"fruit", "fruits", "trái cây", "gather_fruit"},
    "wood": {"wood", "logs", "log", "gỗ", "gather_wood"},
    "sap": {"sap", "tree sap", "resin", "amber", "nhựa cây", "nhựa tổng hợp", "synthetic rubber", "gather_sap"},
    "ore": {"ore", "ores", "quặng", "gather_ore"},
    "coral": {"coral", "coral_branch", "coral branch", "coral_branches", "nhánh san hô", "san hô",
              "gather_coral", "gather_coral_branch"},
    "flower": {"flower", "flowers", "flower_harvest", "hoa", "gather_flower"},
    "mushroom": {"mushroom", "mushrooms", "nấm", "gather_mushroom"},
    "weed": {"weed", "weeds", "wildgrass", "cỏ dại", "gather_weed"},
    "crop": {"crop", "crops", "crop_harvest", "cây trồng", "gather_crop"},
}
_FORAGE_TREE_MUSHROOM_IDS = frozenset({
    "gameta::petit-planet:vi:trees:shiitake-mushroom",
    "gameta::petit-planet:vi:trees:enoki-mushroom",
    "gameta::petit-planet:vi:trees:oyster-mushroom",
})
_FORAGE_TREE_WEED_IDS = frozenset({
    "gameta::petit-planet:vi:trees:wildgrass",
})
_FORAGE_TREE_IDS = _FORAGE_TREE_MUSHROOM_IDS | _FORAGE_TREE_WEED_IDS
_GATHER_DOMAINS = {"gather", "gatherables", "materials", "resources", "foraging", "shore", "foods",
                   "coral", "weeds", "trees", *set().union(*_SUBTYPES.values())}
_GENERIC_TYPES = frozenset((*_ACTION_DOMAINS, "gather", "coin_pickup"))
ACTIVE_ACTIVITY_TYPES = _GENERIC_TYPES | {"catch", "shellfish_pickup", "insect_catch"}
_DEFERRED_ACTIONS = frozenset(ACTIVITY_LABELS) - ACTIVE_ACTIVITY_TYPES


SUPPORTED_SERVER_REGIONS: tuple[str, ...] = ("asia", "america", "europe", "tw_hk_mo")
DEFAULT_SERVER_REGION: str = "asia"
SERVER_DAILY_RESET_HOUR: int = 6

# Fixed UTC offsets (no DST shift) matching official Petit Planet
# 06:00 server-time daily resets:
#   asia     : UTC+08:00 @ 06:00  (= 22:00 UTC previous day = 05:00 VN UTC+7)
#   tw_hk_mo : UTC+08:00 @ 06:00  (= 22:00 UTC previous day = 05:00 VN UTC+7)
#   europe   : UTC+01:00 @ 06:00  (= 05:00 UTC = 12:00 VN UTC+7)
#   america  : UTC-05:00 @ 06:00  (= 11:00 UTC = 18:00 VN UTC+7)
SERVER_REGION_SPECS: dict[str, tuple[str, int, int]] = {
    "asia": ("UTC+08:00", 8, SERVER_DAILY_RESET_HOUR),
    "tw_hk_mo": ("UTC+08:00", 8, SERVER_DAILY_RESET_HOUR),
    "europe": ("UTC+01:00", 1, SERVER_DAILY_RESET_HOUR),
    "america": ("UTC-05:00", -5, SERVER_DAILY_RESET_HOUR),
}

_SERVER_REGION_ALIASES: dict[str, str] = {
    "asia": "asia",
    "america": "america",
    "usa": "america",
    "us": "america",
    "na": "america",
    "europe": "europe",
    "eur": "europe",
    "eu": "europe",
    "tw_hk_mo": "tw_hk_mo",
    "tw-hk-mo": "tw_hk_mo",
    "thm": "tw_hk_mo",
    "tw": "tw_hk_mo",
    "hk": "tw_hk_mo",
    "mo": "tw_hk_mo",
    "sar": "tw_hk_mo",
    "cht": "tw_hk_mo",
}


def normalize_server_region(value: str | None, *, default: str | None = DEFAULT_SERVER_REGION) -> str:
    """Normalize a server region token into one of ``asia``, ``america``, ``europe``, ``tw_hk_mo``."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return default
        raise ValueError("server_region is required")
    if not isinstance(value, str):
        raise ValueError(f"unsupported server_region: {value!r}")
    key = value.strip().casefold().replace(" ", "_")
    normalized = _SERVER_REGION_ALIASES.get(key)
    if normalized is None:
        raise ValueError(
            f"unsupported server_region {value!r}; expected one of {', '.join(SUPPORTED_SERVER_REGIONS)}"
        )
    return normalized


def server_reset_day_key(now_utc: datetime, server_region: str | None = DEFAULT_SERVER_REGION) -> str:
    """Return the exact ``YYYY-MM-DD`` server reset day key for a timezone-aware timestamp.

    Uses official Petit Planet fixed-offset 06:00 server-time daily resets
    (100% DST-invariant regardless of host OS timezone):
    - ``asia``     : UTC+08:00 @ 06:00 (22:00 UTC prev day = 05:00 VN UTC+7)
    - ``tw_hk_mo`` : UTC+08:00 @ 06:00 (22:00 UTC prev day = 05:00 VN UTC+7)
    - ``europe``   : UTC+01:00 @ 06:00 (05:00 UTC = 12:00 VN UTC+7)
    - ``america``  : UTC-05:00 @ 06:00 (11:00 UTC = 18:00 VN UTC+7)
    """
    if not isinstance(now_utc, datetime) or now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise ValueError("now_utc must be a timezone-aware datetime")
    region = normalize_server_region(server_region)
    tz_label, offset_hours, reset_hour = SERVER_REGION_SPECS[region]
    server_tz = timezone(timedelta(hours=offset_hours), tz_label)
    server_local = now_utc.astimezone(timezone.utc).astimezone(server_tz)
    if server_local.hour < reset_hour:
        return (server_local.date() - timedelta(days=1)).isoformat()
    return server_local.date().isoformat()


def local_reset_hhmm_for_region(
    server_region: str | None = DEFAULT_SERVER_REGION,
    local_tz: tzinfo | None = None,
) -> str:
    """Convert the server's fixed 06:00 daily reset into the host OS local ``HH:MM`` clock.

    Example on a Vietnam ``UTC+7`` PC:
    - ``asia`` / ``tw_hk_mo`` (``06:00 UTC+8``) -> ``"05:00"``
    - ``europe`` (``06:00 UTC+1``)              -> ``"12:00"``
    - ``america`` (``06:00 UTC-5``)             -> ``"18:00"``
    """
    region = normalize_server_region(server_region)
    tz_label, offset_hours, reset_hour = SERVER_REGION_SPECS[region]
    server_tz = timezone(timedelta(hours=offset_hours), tz_label)
    target_tz = local_tz if local_tz is not None else datetime.now().astimezone().tzinfo
    if target_tz is None:
        target_tz = timezone.utc
    ref_day = datetime.now(target_tz).date()
    server_reset = datetime(ref_day.year, ref_day.month, ref_day.day, reset_hour, 0, tzinfo=server_tz)
    return server_reset.astimezone(target_tz).strftime("%H:%M")


def server_profile_for_region(
    server_region: str | None = DEFAULT_SERVER_REGION,
    *,
    reset_hour: int | None = None,
) -> "StaminaServerProfile":
    """Build a verified :class:`StaminaServerProfile` for a supported server region."""
    region = normalize_server_region(server_region)
    tz_label, _offset_hours, default_reset = SERVER_REGION_SPECS[region]
    hour = default_reset if reset_hour is None else reset_hour
    return StaminaServerProfile(region=region, timezone_name=tz_label, reset_hour=hour)


@dataclass(frozen=True, slots=True)
class StaminaServerProfile:
    """Explicit server-day clock for the verified stamina tracker.

    A process/overlay lifetime is not a day boundary.  ``region`` is kept as
    provenance and must be one of the configured server families; callers must
    provide the IANA or fixed UTC timezone instead of silently inheriting
    Windows local time.  An incomplete/unknown profile is deliberately unverified.
    """

    region: str | None = None
    timezone_name: str | None = None
    reset_hour: int = 0

    _KNOWN_REGIONS = frozenset({"ASIA", "USA", "EUR", "THM", "AMERICA", "EUROPE", "TW_HK_MO"})

    @property
    def normalized_region(self) -> str | None:
        token = self.region.strip().upper() if isinstance(self.region, str) else ""
        return token or None

    @property
    def configured(self) -> bool:
        if self.normalized_region not in self._KNOWN_REGIONS:
            return False
        if not isinstance(self.timezone_name, str) or not self.timezone_name.strip():
            return False
        if type(self.reset_hour) is not int or not 0 <= self.reset_hour <= 23:
            return False
        try:
            self._tzinfo()
        except (ZoneInfoNotFoundError, ValueError):
            return False
        return True

    def _tzinfo(self):
        name = self.timezone_name.strip()
        fixed = re.fullmatch(r"UTC([+-])(\d{2}):(\d{2})", name, re.IGNORECASE)
        if fixed:
            hours, minutes = int(fixed.group(2)), int(fixed.group(3))
            if hours > 23 or minutes > 59:
                raise ValueError("invalid fixed server timezone")
            delta = timedelta(hours=hours, minutes=minutes)
            if fixed.group(1) == "-":
                delta = -delta
            return timezone(delta, name.upper())
        return ZoneInfo(name)

    @property
    def status(self) -> str:
        return "verified_server_day" if self.configured else "unverified_server_timezone"

    def server_day(self, stamp: datetime) -> date | None:
        if not self.configured or stamp.tzinfo is None or stamp.utcoffset() is None:
            return None
        local = stamp.astimezone(self._tzinfo())
        if local.hour < self.reset_hour:
            return local.date() - timedelta(days=1)
        return local.date()

    def day_start(self, day: date) -> datetime:
        """UTC instant of the configured local reset, independent of the PC's timezone."""
        return datetime(day.year, day.month, day.day, self.reset_hour, tzinfo=self._tzinfo()).astimezone(timezone.utc)

    def as_dict(self) -> dict[str, Any]:
        return {
            "region": self.normalized_region,
            "timezone": self.timezone_name,
            "reset_hour": self.reset_hour,
            "status": self.status,
        }


def stamina_server_profile(*, region: str | None = None, timezone_name: str | None = None,
                           reset_hour: int = 0) -> StaminaServerProfile:
    """Resolve explicit CLI/environment profile without using OS local time."""

    region = region if region is not None else os.environ.get("PETIT_PLANET_SERVER_REGION")
    timezone_name = timezone_name if timezone_name is not None else os.environ.get("PETIT_PLANET_SERVER_TIMEZONE")
    return StaminaServerProfile(region=region, timezone_name=timezone_name, reset_hour=reset_hour)
_ACTION_ALIASES = {
    "shellfish_pickup": ("bắt sinh vật biển", "gắp sinh vật biển", "caught sea creature"),
    "insect_catch": ("đã bắt côn trùng", "caught insect"),
    "tree_chop": ("đã chặt cây", "chopped tree"),
    "tree_water": ("đã tưới cây", "watered tree"),
    "flower_water": ("đã tưới hoa", "watered flower"),
    "flower_harvest": ("đã thu hoạch hoa", "harvested flowers"),
    "fruit_harvest": ("đã thu hoạch trái cây", "thu hoạch quả", "hái quả", "harvested fruit"),
    "crop_harvest": ("đã thu hoạch cây trồng", "harvested crops"),
    "gather": ("đã nhặt", "picked up", "gathered"),
    "coin_pickup": ("nhặt xu", "đã nhặt xu", "nhận xu", "đã nhận xu"),
}


def _tokens(value: str | None) -> set[str]:
    return _comparison_keys(value)


_SUBTYPE_TOKENS = {
    group: set().union(*(_tokens(name) for name in names)) for group, names in _SUBTYPES.items()
}
_QUARTZ_NAMES = _tokens("Thạch Anh") | _tokens("Quartz")
# Verified in-game Petit Planet currency labels (catalog guides: Dough -> Xu).
_VERIFIED_COIN_TOKENS = _tokens("Xu") | _tokens("Dough")
_VERIFIED_COIN_ROW = {
    "canonical_id": COIN_PICKUP_CANONICAL_ID,
    "canonical_name": COIN_PICKUP_CANONICAL_NAME,
    "domain": "currency",
    "entity_kind": "currency",
    "category": "coin",
    "verification_status": "verified",
    "groups": {"coin"},
}
_WOOD_MATERIAL_NAMES = _tokens("Sợi Xương Rồng") | _tokens("Cactus Fiber")
_FRUIT_MATERIAL_NAMES = _tokens("Măng Tre") | _tokens("Bamboo Shoot")
_MUSHROOM_MATERIAL_NAMES = (
    _tokens("Nấm Mối") | _tokens("Nấm Đùi Gà")
    | _tokens("Nấm Hương") | _tokens("Nấm Kim Châm") | _tokens("Nấm Bào Ngư")
    | _tokens("Termite Mushroom") | _tokens("King Oyster Mushroom")
    | _tokens("Shiitake Mushroom") | _tokens("Enoki Mushroom") | _tokens("Oyster Mushroom")
)
_ORE_EXTRA_NAMES = (
    _tokens("Khối Muối") | _tokens("Salt Ore")
    | _tokens("Huỳnh Thạch Đặc Dụng") | _tokens("Special Fluorite")
    | _tokens("Tinh Thể Tuyết") | _tokens("Snow Crystal")
    | _tokens("Đá Vụn") | _tokens("Đá Chế Tác") | _tokens("Stone")
    | _tokens("Khối Đá Chưa Biết") | _tokens("Unidentified Stone")
    | _tokens("Đất Sét") | _tokens("Clay")
)


def is_excluded_plant_stage_label(value: str | None) -> bool:
    """Return True when ``value`` names a dug plant, bud, seedling, or seed across 15 languages."""
    if not isinstance(value, str) or not value.strip():
        return False
    raw = " ".join(value.strip().split())
    if _EXCLUDED_PLANT_STAGE_NONLATIN.search(raw.casefold()):
        return True
    keys = _tokens(raw)
    if keys & _EXCLUDED_PLANT_STAGE_EXEMPT:
        return False
    return any(
        _EXCLUDED_GATHER_MARKERS.search(key.replace("_", " ").replace("-", " "))
        for key in keys
    )


def _non_reward(keys: set[str], *, allow_weed_prefix: bool = False) -> bool:
    if keys & _EXCLUDED_PLANT_STAGE_EXEMPT:
        return False
    pattern = _EXCLUDED_WEED_MARKERS if allow_weed_prefix else _EXCLUDED_GATHER_MARKERS
    return bool(keys & _DEFERRED_ACTIONS) or any(
        pattern.search(key.replace("_", " ").replace("-", " "))
        or (not allow_weed_prefix and _EXCLUDED_PLANT_STAGE_NONLATIN.search(key))
        for key in keys
    )


def _action_table() -> dict[str, str]:
    table = {}
    for event_type in _GENERIC_TYPES | _DEFERRED_ACTIONS:
        names = (ACTIVITY_LABELS[event_type][0], *_ACTION_ALIASES.get(event_type, ()))
        for name in names:
            table.update(dict.fromkeys(_tokens(name), event_type))
    return table


_ACTIONS = _action_table()
_GATHER_ACTIONS = {
    key: group for group, (label, _) in GATHER_LABELS.items()
    for phrase in (f"Nhặt {label}", f"Đã nhặt {label}") for key in _tokens(phrase)
}
_GATHER_ACTIONS.update(dict.fromkeys(_tokens("Nhặt vỏ ốc") | _tokens("Đã nhặt vỏ ốc"), "shell"))
_GATHER_ACTIONS.update(dict.fromkeys(_tokens("Nhặt nhánh san hô") | _tokens("Đã nhặt nhánh san hô"), "coral"))
_GATHER_ACTIONS.update(dict.fromkeys(_tokens("Nhặt nhựa cây") | _tokens("Đã nhặt nhựa cây"), "sap"))
_ACTIONS.update(dict.fromkeys(_GATHER_ACTIONS, "gather"))


def activity_action(value: str | None) -> str | None:
    """Identify explicit actions, including deferred actions to reject their banners."""
    keys = _tokens(value)
    hits = {_ACTIONS[key] for key in keys if key in _ACTIONS}
    # An unrecognized action is otherwise discarded by the OCR adapter and
    # a selected item's name can be mistaken for an actionless reward.
    if not hits and _non_reward(keys):
        return "non_reward"
    return next(iter(hits)) if len(hits) == 1 else None


def _gather_result(panel: CatchPanelFrame) -> bool:
    """Require a visible result detection in its own ROI, never a tool or preview surface."""
    if panel.result_presence != "candidate" or not isinstance(panel.roi, tuple) or len(panel.roi) != 4:
        return False
    x, y, width, height = panel.roi
    if any(type(v) is not int for v in panel.roi) or min(x, y) < 0 or min(width, height) <= 0:
        return False
    geometry = panel.signal_evidence.get("geometry", {})
    if not isinstance(geometry, Mapping):
        return False
    if "frame_size" in geometry:
        size = geometry["frame_size"]
        if (not isinstance(size, (list, tuple)) or len(size) != 2 or any(type(v) is not int for v in size)
                or x + width > size[0] or y + height > size[1]):
            return False
    anchor = panel.anchor_name or geometry.get("anchor")
    return (
        (anchor is None or (isinstance(anchor, str) and _RESULT_ANCHOR.fullmatch(anchor) is not None))
        and (not panel.shaped_anchors or anchor in panel.shaped_anchors)
        and (not panel.shaped_rois or panel.roi in panel.shaped_rois)
        and geometry.get("anchor", anchor) == anchor
        and geometry.get("roi", panel.roi) in (panel.roi, list(panel.roi))
    )


def is_same_banner_prefix_refinement(prev_name: str | None, curr_name: str | None) -> bool:
    """Return True when ``curr_name`` is a longer exact prefix/suffix completion of ``prev_name``.

    During banner slide-in / reveal animation, Frame 1 can momentarily read a
    truncated catalog prefix or suffix (e.g. ``Vỏ Sò`` -> ``Vỏ Sò Vỡ``,
    ``Nhum Biển`` -> ``Nhum Biển Tuxedo``, ``Dâu Tây`` -> ``Cua Dâu Tây``,
    ``Seashell`` -> ``Broken Seashell``) before Frame 2 reveals the full title
    on the exact same slot. Matching strictly on word boundaries (or CJK
    substring boundaries) lets the pipeline refine the single event in place
    without ever double-counting.
    """
    if not isinstance(prev_name, str) or not isinstance(curr_name, str):
        return False
    prev_raw = " ".join(prev_name.strip().split())
    curr_raw = " ".join(curr_name.strip().split())
    if not prev_raw or not curr_raw:
        return False
    prev_words = tuple(_folded_words(prev_raw))
    curr_words = tuple(_folded_words(curr_raw))
    if prev_words and curr_words and len(curr_words) > len(prev_words):
        if curr_words[:len(prev_words)] == prev_words or curr_words[-len(prev_words):] == prev_words:
            return True
    # CJK scripts without word spaces (ja / zh-cn / zh-tw)
    if (
        len(prev_raw) >= 2
        and len(curr_raw) > len(prev_raw)
        and " " not in prev_raw
        and " " not in curr_raw
        and any(ord(ch) >= 0x3000 for ch in prev_raw)
    ):
        return curr_raw.startswith(prev_raw) or curr_raw.endswith(prev_raw)
    return False


def event_time(value: datetime | str) -> datetime | None:
    try:
        stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        return stamp if stamp.utcoffset() is not None else None
    except (TypeError, ValueError, AttributeError):
        return None


def observed_quantity(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def valid_coin_value(value: Any) -> int | None:
    """Return a verified positive integer coin value, or None when missing/invalid."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return int(round(value))


_ACTIVITY_TIER_ALIASES = {
    # Accounting has its own normalized vocabulary.  These mappings use only
    # explicit quality/tier tokens; item colour is deliberately not accepted.
    "grey": "grey", "gray": "grey", "xám": "grey", "xam": "grey",
    "purple": "purple", "rare": "purple", "hiếm": "purple", "hiem": "purple",
    "gold": "gold", "stellar": "gold", "cấp sao": "gold", "cap sao": "gold",
    "vivid": "vivid", "radiant": "vivid", "rực rỡ": "vivid", "ruc ro": "vivid",
    # quality_class values are explicit quality facts, not colour inference.
    "gold exclusive": "gold", "gold radiant": "vivid",
    "gold radiant exclusive": "vivid",
}


def activity_tier_token(value: str | None) -> str | None:
    """Normalize an explicit activity tier for accounting and status display.

    Unknown/NULL values remain ``None`` so the ledger and history can retain
    them as an unresolved bucket.  This function never examines a colour
    field, preventing a missing tier from being inferred from item colour.
    """

    if not isinstance(value, str):
        return None
    token = " ".join(value.casefold().strip().replace("_", " ").split())
    if token.startswith("q-"):
        token = token[2:]
    return _ACTIVITY_TIER_ALIASES.get(token)


def stamina_summary(spent: int, verified_events: int, event_count: int) -> dict[str, int | str | None]:
    return {
        "spent": spent if verified_events and verified_events == event_count else None,
        "verified_events": verified_events,
        "missing_events": event_count - verified_events,
        "status": ("verified_events" if verified_events == event_count and event_count
                   else "missing_delta_evidence" if event_count else "no_observed_events"),
    }


def activity_domain(event_type: str, category: str | None) -> str:
    if event_type == "coin_pickup":
        return "coins"
    if event_type == "gather":
        return {
            "shell": "shells", "fruit": "fruits", "wood": "wood", "sap": "sap",
            "ore": "ore", "coral": "coral", "coral_branch": "coral",
            "flower": "flowers", "crop": "crops", "mushroom": "mushrooms", "weed": "weeds",
        }.get(category, "gather")
    return {
        "catch": "fish", "shellfish_pickup": "sea_creatures", "insect_catch": "insects",
        "flower_harvest": "flowers",
        "fruit_harvest": "fruits", "crop_harvest": "crops",
    }[event_type]


@dataclass(frozen=True, slots=True)
class ActivityEvent:
    event_type: str
    category: str | None
    canonical_id: str
    name: str
    occurred_at: datetime
    frame_id: str
    confidence: float
    ownership: PanelOwnership | str
    ownership_evidence: str
    source: str
    catalog_status: str | None = None
    quantity: int | None = None
    banner_id: str | None = None
    catch: CatchPanelEvent | None = None
    action_evidence: str | None = None
    source_roi: tuple[int, int, int, int] | None = None
    signal_evidence: Mapping[str, Any] = field(default_factory=dict)
    habitat: str | None = None
    tier: str | None = None
    tier_color: str | None = None
    tier_field: str | None = None
    metadata_source_ids: tuple[int, ...] = ()
    tier_source_value: str | None = None
    banner_anchor: str | None = None
    stamina_evidence: Mapping[str, Any] | None = None
    # Catalog-backed exclusive zones.  This is intentionally separate from
    # habitat: a fish can be in a river while its exclusive region is Taffeh.
    exclusive_regions: tuple[str, ...] = ()
    # Only restrictive catalog conditions are rendered on the live card.
    # Defaults such as ``Quanh năm`` and ``Cả Ngày`` stay out of the overlay.
    availability_constraints: tuple[str, ...] = ()
    quality_class: str | None = None
    sell_value: int | None = None
    is_new_codex: bool = False

    def __post_init__(self) -> None:
        # Old receipts may carry catalogue rarity. Gather and coin pickups never use it.
        if self.event_type in GATHER_EVENT_TYPES or self.event_type == "coin_pickup":
            for key in ("tier", "tier_color", "tier_field", "tier_source_value", "quality_class", "sell_value"):
                object.__setattr__(self, key, None)
        elif self.sell_value is not None:
            object.__setattr__(self, "sell_value", valid_coin_value(self.sell_value))

    @property
    def verified_local(self) -> bool:
        if self.event_type in GATHER_EVENT_TYPES and any(
            _non_reward(_tokens(label), allow_weed_prefix=(self.category == "weed"))
            for label in (self.name, self.category, self.action_evidence, self.banner_anchor)
        ):
            return False
        return (
            self.event_type in ACTIVE_ACTIVITY_TYPES and self.ownership == PanelOwnership.LOCAL_PLAYER
            and bool(self.ownership_evidence.strip()) and .5 <= self.confidence <= 1
            and bool(self.canonical_id.strip() and self.name.strip() and self.frame_id)
            and (self.event_type != "gather" or self.category in GATHER_ALLOWED_CATEGORIES)
        )

    @property
    def identity(self) -> tuple[str, str | None, str]:
        return self.event_type, self.category, self.canonical_id

    @property
    def stamina_cost(self) -> int | None:
        evidence = self.stamina_evidence or {}
        before, after = evidence.get("before"), evidence.get("after")
        if (evidence.get("method") not in {"paired_result_fields", "adjacent_hud_frames"}
                or evidence.get("after_frame") != self.frame_id or not evidence.get("before_frame")
                or observed_quantity(before) is None or observed_quantity(after) is None):
            return None
        source_frame = evidence.get("source_frame", self.frame_id)
        if evidence["method"] == "paired_result_fields":
            if (evidence["before_frame"] != source_frame or not evidence.get("before_roi")
                    or not evidence.get("after_roi") or evidence["before_roi"] == evidence["after_roi"]):
                return None
            for key in ("before_confidence", "after_confidence"):
                score = evidence.get(key)
                if type(score) not in (int, float) or not .90 <= score <= 1:
                    return None
        elif evidence["before_frame"] == source_frame:
            return None
        cost = before - after
        return cost if cost in (1, 2) else None

    @property
    def label_icon(self) -> tuple[str, str]:
        if self.event_type == "gather":
            info = GATHER_LABELS.get(self.category) or _LEGACY_GATHER_LABELS.get(self.category)
            if info is not None:
                label, icon = info
                return f"Nhặt {label.lower()}", icon
        return ACTIVITY_LABELS[self.event_type]

    @property
    def counter_keys(self) -> tuple[str, ...]:
        if self.event_type == "coin_pickup":
            return ()
        if self.event_type in GATHER_EVENT_TYPES:
            raw_group = _HARVEST_GROUPS.get(self.event_type, self.category)
            group = _GATHER_CATEGORY_NORMALIZE.get(raw_group, raw_group)
            return (f"gather_{group}",) if group in GATHER_ALLOWED_CATEGORIES else ()
        return ({
            "catch": "fish", "shellfish_pickup": "shellfish", "insect_catch": "insect",
            "tree_water": "flower_water",
        }.get(self.event_type, self.event_type),)

    @classmethod
    def from_catch(cls, event: CatchPanelEvent | None, *, banner_id: str | None = None) -> ActivityEvent | None:
        if not event or event.observation_status != "recognized":
            return None
        stamp = event_time(event.captured_at)
        name = event.canonical_name or event.display_name
        if not (event.canonical_id and name and stamp and event.category in (CHANGE_CATEGORIES | {"insect"})):
            return None
        signals = []
        if (event.ocr_confidence or 0) >= .5:
            signals.append("OCR")
        if (event.icon_confidence or 0) >= .5:
            signals.append("icon")
        sig_ev = dict(event.signal_evidence) if isinstance(event.signal_evidence, Mapping) else {}
        match_source = str(sig_ev.get("match_source") or "")
        if match_source == "icon_backup":
            source = "Banner · Icon Backup"
        elif match_source == "backlog_reocr_icon_backup":
            source = "Banner · Re-OCR + Icon Backup"
        elif match_source == "backlog_reocr":
            source = "Banner · Re-OCR Backup"
        else:
            source = f"Banner · {' + '.join(signals)}" if signals else "Banner kết quả"
        default_event_type = (
            "catch"
            if event.category == "fish"
            else ("insect_catch" if event.category == "insect" else "shellfish_pickup")
        )
        return cls(
            event.activity_type or default_event_type, event.category,
            event.canonical_id, name, stamp, event.frame_id, event.confidence, event.ownership,
            event.ownership_evidence or "", source, event.catalog_status,
            observed_quantity(event.catch_count), banner_id, event, source_roi=event.roi,
            signal_evidence=sig_ev,
        )


class ActivityBannerRecognizer:
    """Resolve an explicit action and an exact, unambiguous catalog identity."""

    def __init__(
        self,
        database,
        *,
        game_language: str = DEFAULT_GAME_LANGUAGE,
        edition: str | None = None,
    ) -> None:
        self.database = database
        self.game_language = normalize_game_language(game_language)
        self.edition = edition
        self.detected_game_language: str | None = None
        self._version = None
        self._refresh_index()

    def set_game_language(self, game_language: str = DEFAULT_GAME_LANGUAGE, *, edition: str | None = None) -> None:
        """Update active in-game language filter and rebuild the index lazily."""
        normalized = normalize_game_language(game_language)
        if normalized != self.game_language or edition != self.edition:
            self.game_language = normalized
            self.edition = edition
            self._version = None

    def _refresh_index(self) -> None:
        connection = self.database.connection
        version = (
            connection.total_changes,
            connection.execute("PRAGMA data_version").fetchone()[0],
            self.game_language,
            self.edition,
        )
        if version == self._version:
            return
        allowed_langs = allowed_game_languages(self.game_language, edition=self.edition)
        allowed_set = set(allowed_langs)
        allowed = _GATHER_DOMAINS.union(*_ACTION_DOMAINS.values())
        rows = {row["id"]: dict(row) for row in connection.execute(
            """SELECT id, canonical_id, canonical_name, domain, entity_kind, category, verification_status
               FROM catalog_entities WHERE active=1 AND verification_status NOT IN ('stale','conflict')"""
        ) if row["domain"] in allowed and row["entity_kind"] not in _EXCLUDED_GATHER_ENTITY_KINDS}
        all_aliases = defaultdict(list)
        indexed_aliases: dict[int, list[tuple[str, str]]] = defaultdict(list)
        alias_cols = {r[1] for r in connection.execute("PRAGMA table_info(catalog_entity_aliases)")}
        has_locale_col = "locale" in alias_cols
        alias_sql = (
            """SELECT catalog_entity_id, alias, locale FROM catalog_entity_aliases
               WHERE verification_status NOT IN ('stale','conflict') ORDER BY alias"""
            if has_locale_col else
            """SELECT catalog_entity_id, alias, NULL FROM catalog_entity_aliases
               WHERE verification_status NOT IN ('stale','conflict') ORDER BY alias"""
        )
        for row in connection.execute(alias_sql):
            entity = rows.get(row[0])
            if entity is None:
                continue
            alias_text = row[1]
            if entity["domain"] in _GATHER_DOMAINS and _non_reward(
                _tokens(alias_text), allow_weed_prefix=(entity["domain"] == "weeds")
            ):
                continue
            all_aliases[row[0]].append(alias_text)
            alias_lang = normalize_language(row[2], default="") if row[2] else ""
            if not alias_lang or alias_lang in allowed_set:
                effective_lang = alias_lang or (allowed_langs[0] if len(allowed_langs) == 1 else "vi")
                indexed_aliases[row[0]].append((alias_text, effective_lang))

        has_i18n = bool(
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entity_i18n'"
            ).fetchone()
        )
        if has_i18n:
            i18n_cols = {r[1] for r in connection.execute("PRAGMA table_info(entity_i18n)")}
            if {"entity_id", "lang", "name"} <= i18n_cols:
                for entity_id, raw_lang, i18n_name in connection.execute(
                    "SELECT entity_id, lang, name FROM entity_i18n "
                    "WHERE name IS NOT NULL AND trim(name) != ''"
                ):
                    entity = rows.get(int(entity_id))
                    if entity is None:
                        continue
                    norm_lang = normalize_language(raw_lang, default="")
                    if not norm_lang or norm_lang not in allowed_set:
                        continue
                    text = str(i18n_name).strip()
                    if entity["domain"] in _GATHER_DOMAINS and _non_reward(
                        _tokens(text), allow_weed_prefix=(entity["domain"] == "weeds")
                    ):
                        continue
                    indexed_aliases[int(entity_id)].append((text, norm_lang))

        self._names: dict[str, dict[str, dict]] = defaultdict(dict)
        vowel_entries: list[tuple[str, dict, tuple[str, ...]]] = []

        def _put_name(key: str, cid: str, entry: dict) -> None:
            bucket = self._names[key]
            existing = bucket.get(cid)
            if existing is None:
                bucket[cid] = entry
                return
            old_loc = existing.get("_matched_locale")
            new_loc = entry.get("_matched_locale")
            old_pri = _ACTIVITY_LOCALE_PRIORITY.get(old_loc, 999) if isinstance(old_loc, str) else 999
            new_pri = _ACTIVITY_LOCALE_PRIORITY.get(new_loc, 999) if isinstance(new_loc, str) else 999
            if new_pri < old_pri:
                bucket[cid] = entry

        for row in rows.values():
            all_names = (row["canonical_name"], *all_aliases[row["id"]])
            row["groups"] = self._gather_categories(row, all_names)
            if not row["groups"] and not any(row["domain"] in _ACTION_DOMAINS[action]
                                             for action in ("insect_catch", "shellfish_pickup")):
                continue
            canonical_name_str = str(row["canonical_name"] or "")
            cid_str = str(row["canonical_id"] or "")
            canonical_lang = (
                "en"
                if cid_str.startswith("starseatools:") and canonical_name_str.isascii()
                else "vi"
            )
            if self.game_language == DEFAULT_GAME_LANGUAGE or canonical_lang in allowed_set:
                for key in _tokens(canonical_name_str):
                    _put_name(key, row["canonical_id"], {**row, "_matched_locale": canonical_lang})
            for label, label_lang in indexed_aliases.get(row["id"], ()):
                for key in _tokens(label):
                    _put_name(key, row["canonical_id"], {**row, "_matched_locale": label_lang})
            c_words = tuple(_folded_words(row["canonical_name"]))
            if len(c_words) >= 2:
                vowel_entries.append((row["canonical_id"], row, c_words))
        self._vowel_index = tuple(vowel_entries)
        self._ambiguous = self.database.ambiguous_catalog_ids()
        self._version = version

    def _matches(self, label: str, *, allow_vowel_repair: bool = True) -> dict[str, dict]:
        self._refresh_index()
        keys = _tokens(label)
        matches = {cid: row for key in keys for cid, row in self._names.get(key, {}).items()}
        if matches:
            if matches.keys() & self._ambiguous:
                return {}
            if len(matches) == 1:
                detected = next(iter(matches.values())).get("_matched_locale")
                if isinstance(detected, str) and detected:
                    self.detected_game_language = detected
            return matches
        if keys and keys <= _VERIFIED_COIN_TOKENS:
            return {COIN_PICKUP_CANONICAL_ID: dict(_VERIFIED_COIN_ROW)}
        if not allow_vowel_repair or not label:
            return {}
        # Curated fail-closed OCR glyph/word repair (requires unique verified
        # catalog hit + >=0.85 confidence + Icon CV cross-verification).
        corrected_hits: dict[str, dict] = {}
        for variant in normalize_banner_ocr_variants(label):
            for key in _tokens(variant):
                for cid, row in self._names.get(key, {}).items():
                    corrected_hits[cid] = row
        if len(corrected_hits) == 1 and not (corrected_hits.keys() & self._ambiguous):
            cid, row = next(iter(corrected_hits.items()))
            detected = row.get("_matched_locale")
            if isinstance(detected, str) and detected:
                self.detected_game_language = detected
            return {cid: {**row, "_vowel_repaired": True, "_ocr_corrected": True}}
        repaired = _unique_vowel_drop_match(label, self._vowel_index, self._ambiguous)
        if len(repaired) == 1:
            row = repaired[0]
            return {row["canonical_id"]: row}
        return {}

    def is_exact_identity(self, label: str) -> bool:
        return len(self._matches(label, allow_vowel_repair=False)) == 1

    def has_identity(self, label: str) -> bool:
        return self.resolve_catalog_id(label) is not None

    def resolve_catalog_id(self, label: str) -> str | None:
        rows = self._matches(label)
        return next(iter(rows)) if len(rows) == 1 else None

    def banner_catalog_names(self) -> dict[str, str]:
        """Return active gather ``{canonical_id: canonical_name}`` for icon-only backup matching."""
        self._refresh_index()
        out: dict[str, str] = {}
        for bucket in getattr(self, "_names", {}).values():
            for cid, row in bucket.items():
                if cid == COIN_PICKUP_CANONICAL_ID:
                    continue
                if not self._eligible(row, "gather"):
                    continue
                cname = row.get("canonical_name")
                if isinstance(cid, str) and cid and isinstance(cname, str) and cname.strip():
                    out.setdefault(cid, cname.strip())
        return out

    def candidate_catalog_matches(self, label: str | None) -> list[tuple[str, str]]:
        """Return close multi-word catalog ``(canonical_id, canonical_name)`` candidates for icon CV rescue."""
        if not label or not label.strip():
            return []
        self._refresh_index()
        found: dict[str, str] = {}
        for variant in normalize_banner_ocr_variants(label.strip()):
            for cid, row in self._matches(variant, allow_vowel_repair=False).items():
                found.setdefault(str(cid), str(row["canonical_name"]))
        rows = _candidate_vowel_drop_matches(label.strip(), self._vowel_index, self._ambiguous)
        for r in rows:
            found.setdefault(str(r["canonical_id"]), str(r["canonical_name"]))
        return list(found.items())

    @staticmethod
    def _gather_categories(row: dict, names=()) -> set[str]:
        if "groups" in row:
            return row["groups"]
        row = dict(row)
        if row.get("entity_kind") in _EXCLUDED_GATHER_ENTITY_KINDS:
            return set()
        domain = row["domain"]
        if domain not in _GATHER_DOMAINS:
            return set()
        # Only the 4 verified ground-forageable entries in domain='trees'
        # (Wildgrass + 3 Mushrooms) are admitted; actual trees, saplings,
        # flower trees, and the duplicate Bamboo tree stay strictly excluded.
        if domain == "trees":
            cid = row.get("canonical_id") or ""
            if cid in _FORAGE_TREE_MUSHROOM_IDS:
                return {"mushroom"}
            if cid in _FORAGE_TREE_WEED_IDS:
                return {"weed"}
            return set()
        labels = names or (row.get("canonical_name"),)
        tokens = set().union(*(_tokens(value) for value in (
            row.get("category"), row.get("entity_kind"), domain, row.get("canonical_name")
        )))
        if _non_reward(tokens, allow_weed_prefix=(domain == "weeds")):
            return set()
        if domain == "weeds":
            return {"weed"}
        groups = {group for group, keys in _SUBTYPE_TOKENS.items() if tokens & keys}
        # Bundled wood/sap, ore/stone/clay, fruit, mushroom, and coral items
        # use the generic materials/material type. Resource nodes share names
        # and are never admitted here.
        if domain in {"materials", "resources", "coral"}:
            for label in labels:
                keys = _tokens(label)
                if (keys & _SUBTYPE_TOKENS["sap"]
                        or any(key.startswith("nhua ") or key.endswith(" sap") or key.endswith(" resin") for key in keys)):
                    groups.add("sap")
                if keys & _WOOD_MATERIAL_NAMES or keys & _SUBTYPE_TOKENS["wood"]:
                    groups.add("wood")
                if keys & _FRUIT_MATERIAL_NAMES:
                    groups.add("fruit")
                if keys & _MUSHROOM_MATERIAL_NAMES:
                    groups.add("mushroom")
                if (keys & _QUARTZ_NAMES or keys & _ORE_EXTRA_NAMES
                        or any(key.startswith("quang ") or key.endswith(" ore") for key in keys)):
                    groups.add("ore")
                if keys & _SUBTYPE_TOKENS["coral"]:
                    groups.add("coral")
        return groups

    @classmethod
    def _eligible(cls, row: dict, action: str) -> bool:
        if row.get("canonical_id") == COIN_PICKUP_CANONICAL_ID:
            return action in {"gather", "coin_pickup"}
        if action == "coin_pickup":
            return False
        if action == "gather":
            return len(cls._gather_categories(row)) == 1
        if action == "fruit_harvest":
            groups = cls._gather_categories(row)
            return row["domain"] in _ACTION_DOMAINS[action] and bool(groups & {"fruit", "crop"}) and not (groups - {"fruit", "crop"})
        if action == "flower_harvest":
            groups = cls._gather_categories(row)
            return row["domain"] in _ACTION_DOMAINS[action] and groups == {"flower"}
        if action == "crop_harvest":
            groups = cls._gather_categories(row)
            return row["domain"] in _ACTION_DOMAINS[action] and groups == {"crop"}
        return row["domain"] in _ACTION_DOMAINS[action]

    def recognize(self, panel: CatchPanelFrame) -> ActivityEvent | None:
        from .catch_panel import is_coop_overflow_bag_toast

        if is_coop_overflow_bag_toast(
            panel.ocr_text,
            signal_evidence=panel.signal_evidence,
            icon_key=panel.icon_key,
            icon_hash=panel.icon_hash,
            anchor_name=panel.anchor_name,
        ):
            return None
        action = activity_action(panel.activity_action)
        values = {observed_quantity(value) for value in (panel.activity_quantity, panel.catch_count)
                  if value is not None}
        quantity = values.pop() if len(values) == 1 else None
        evidence = panel.signal_evidence.get("quantity", {})
        if not quantity or evidence.get("status") in {"absent", "uncertain"}:
            quantity = None
        inferred_gather = (
            not panel.activity_action
            and panel.result_presence == "candidate"
            and panel.panel_changed
        )
        if inferred_gather:
            action = "gather"
        stamp = event_time(panel.captured_at)
        single_line_ribbon = bool(
            inferred_gather
            and isinstance(panel.anchor_name, str)
            and panel.anchor_name.startswith("activity_banner_row_")
            and "single-line local" in (panel.ownership_evidence or "")
        )
        min_name_conf = 0.72 if single_line_ribbon else 0.80
        if (
            action not in _GENERIC_TYPES or not stamp or not panel.panel_visible or panel.ownership != PanelOwnership.LOCAL_PLAYER
            or ((action in GATHER_EVENT_TYPES or action == "coin_pickup") and not _gather_result(panel))
            or panel.result_presence in {"uncertain", "absent"} or not (panel.ownership_evidence or "").strip()
            or not min_name_conf <= (panel.ocr_confidence or 0) <= 1
            or (not inferred_gather and not .8 <= (panel.activity_action_confidence or 0) <= 1)
        ):
            return None
        rows = self._matches(panel.ocr_text)
        if len(rows) != 1:
            return None
        row = next(iter(rows.values()))
        icon_verified = bool(
            isinstance(panel.signal_evidence, Mapping)
            and panel.signal_evidence.get("icon_verified")
        )
        if row.get("_vowel_repaired") and (panel.ocr_confidence or 0) < (0.72 if icon_verified else 0.85):
            return None
        if not self._eligible(row, action):
            return None
        is_coin_pickup = row.get("canonical_id") == COIN_PICKUP_CANONICAL_ID
        if is_coin_pickup and (panel.ocr_confidence or 0) < 0.85:
            return None
        explicit = {_GATHER_ACTIONS[key] for key in _tokens(panel.activity_action) if key in _GATHER_ACTIONS}
        if explicit and not is_coin_pickup and row["groups"] != explicit and not (explicit == {"fruit"} and row["groups"] == {"crop"}):
            return None
        action_confidence = panel.ocr_confidence if inferred_gather else panel.activity_action_confidence
        if is_coin_pickup:
            event_type = "coin_pickup"
            category = "coin"
        elif action == "gather":
            event_type = "gather"
            groups = self._gather_categories(row)
            groups = explicit or groups
            category = next(iter(groups)) if len(groups) == 1 else None
        else:
            event_type = action
            category = row["category"]
        match_source = str(panel.signal_evidence.get("match_source") or "") if isinstance(panel.signal_evidence, Mapping) else ""
        if match_source == "icon_backup":
            ev_source = "Banner · Icon Backup"
        elif match_source == "backlog_reocr_icon_backup":
            ev_source = "Banner · Re-OCR + Icon Backup"
        elif match_source == "backlog_reocr":
            ev_source = "Banner · Re-OCR Backup"
        else:
            ev_source = "Banner · OCR tên vật phẩm" if inferred_gather else "Banner · OCR hành động"
        return ActivityEvent(
            event_type, category, row["canonical_id"], row["canonical_name"], stamp, panel.frame_id,
            min(panel.ocr_confidence, action_confidence), panel.ownership,
            panel.ownership_evidence,
            ev_source,
            row["verification_status"], quantity, panel.banner_id,
            action_evidence=panel.activity_action or "tên vật phẩm trên banner",
            source_roi=panel.roi,
            signal_evidence={**panel.signal_evidence, "action_confidence": panel.activity_action_confidence,
                             "name_confidence": panel.ocr_confidence, "ocr_provider": panel.ocr_diagnostic},
        )


@dataclass(frozen=True, slots=True)
class LedgerRecord:
    """One immutable, strictly monotonic event committed to ``ActivityLedger``."""

    ledger_seq: int
    event_key: str
    event: ActivityEvent
    committed_at: datetime


def make_ledger_event_key(event: ActivityEvent) -> str:
    """Build a deterministic deduplication key for Event Ledger admission."""
    if event.banner_id and not (
        ":" in event.banner_id
        and event.banner_id.split(":", 1)[0].startswith(("activity_banner_row_", "catch_result_"))
    ):
        return f"banner:{event.banner_id}"
    return f"frame:{event.frame_id}|{event.banner_id or event.canonical_id}"


class ActivityLedger:
    """Single-source-of-truth Event Ledger for accepted, process-scoped events."""

    def __init__(self, started_at: datetime, *, stamina_profile: StaminaServerProfile | None = None,
                 process_session_id: str | None = None,
                 price_lookup: Callable[[str], int | float | None] | None = None) -> None:
        self.started_at = started_at
        self.process_session_id = process_session_id
        self.status_session_id: str | None = None
        self.stamina_profile = stamina_profile
        self._price_lookup = price_lookup
        self.server_day_key: date | None = (
            stamina_profile.server_day(started_at) if stamina_profile is not None else None
        )
        self.counts: Counter[str] = Counter()
        self.quantities: Counter[str] = Counter()
        self.status_counts: Counter[str] = Counter()
        self.item_tiers: Counter[tuple[str, str, str | None]] = Counter()
        self.tier_counts: dict[str, Counter[str]] = defaultdict(Counter)
        self.last_event: ActivityEvent | None = None
        self.active: tuple[str, str | None, str] | None = None
        self._latest_frame_at = started_at
        self._latest_frame_ids: set[str] = set()
        self._seen_frames: set[str] = set()
        self._seen_banners: set[str] = set()
        self._seen_event_keys: set[str] = set()
        self._applied_event_ids: set[str] = set()
        self._ledger_seq: int = 0
        self._entries: list[LedgerRecord] = []
        self._stamina_applied_frames: set[str] = set()
        self._active_banner_id: str | None = None
        self._last_monotonic = float("-inf")
        self._clear_frames = 0
        self.event_count = 0
        self._session_coins = 0
        self._pickup_coins = 0
        self._priced_fauna_count = 0
        self._unpriced_fauna_count = 0
        self._stamina_spent = 0
        self._verified_stamina_events = 0
        self._hud_stamina_spent = 0
        self._hud_stamina_current: int | None = None
        self._hud_stamina_frames: dict[str, None] = {}
        self._last_hud_at: datetime | None = None
        self._last_stamina_at: datetime | None = None
        self._rebase_hud = False
        self._food_slots: dict[str, tuple[int, str]] = {}
        self._food_current_total: int | None = None
        self._food_used = 0
        self._hud_metrics_observed = False

    @property
    def stamina(self) -> dict[str, int | str | None]:
        summary = stamina_summary(self._stamina_spent, self._verified_stamina_events, self.event_count)
        current = self._hud_stamina_current
        if self.stamina_profile is not None:
            if not self.stamina_profile.configured:
                return {**summary, "spent": None, "spent_today": None,
                        "stamina_current": current, "status": self.stamina_profile.status,
                        "server_day_key": str(self.server_day_key) if self.server_day_key else None}
            # Food observations alone never verify a stamina balance.
            stamina_observed = self._hud_stamina_current is not None
            spent = self._hud_stamina_spent if stamina_observed else None
            return {**summary, "spent": spent, "spent_today": spent,
                    "stamina_current": current,
                    "status": ("verified_server_day" if stamina_observed
                               else "awaiting_verified_hud"),
                    "server_day_key": str(self.server_day_key) if self.server_day_key else None}
        if self._hud_stamina_current is not None:
            # The fixed gameplay HUD measures the whole monitored session,
            # including watering/planting/chopping which have no result banner.
            # Prefer it over partial banner deltas to avoid double counting.
            return {**summary, "spent": self._hud_stamina_spent,
                    "status": "verified_hud_snapshots"}
        return summary

    @property
    def coins(self) -> dict[str, int]:
        """Session coin total from verified fauna catches plus direct coin pickups."""
        return {
            "total": self._session_coins,
            "priced_count": self._priced_fauna_count,
            "unpriced_count": self._unpriced_fauna_count,
            "pickup_coins": self._pickup_coins,
        }

    @property
    def food_current_total(self) -> int | None:
        return self._food_current_total

    @property
    def food_used(self) -> int | None:
        return self._food_used if self._food_current_total is not None else None

    def hud_metrics_snapshot(self) -> dict[str, Any]:
        """Persist verified counters together with their exact process and status scope."""
        spent = self._hud_stamina_spent if self._hud_stamina_current is not None else None
        return {
            "process_session_id": self.process_session_id,
            "status_session_id": self.status_session_id,
            "through_frame": self.last_event.frame_id if self.last_event else None,
            "hud_frame_ids": list(self._hud_stamina_frames),
            "last_hud_at": self._last_hud_at.isoformat() if self._last_hud_at else None,
            "last_stamina_at": self._last_stamina_at.isoformat() if self._last_stamina_at else None,
            "stamina_spent": spent,
            "stamina_spent_today": spent if self.server_day_key is not None else None,
            "stamina_current": self._hud_stamina_current,
            "food_used": self.food_used,
            "food_current_total": self._food_current_total,
            "hud_metrics_observed": self._hud_metrics_observed,
            "server_day_key": str(self.server_day_key) if self.server_day_key else None,
        }

    def restore_hud_metrics(self, snapshot: Mapping[str, Any] | None, *, at: datetime | None = None) -> None:
        """Restore counters saved for the same game process session."""
        if not snapshot:
            return
        values = snapshot
        if self.status_session_id is not None and (
            values.get("status_session_id") != self.status_session_id
            or values.get("process_session_id") != self.process_session_id
        ):
            return
        saved_day = values.get("server_day_key")
        current_day = self.stamina_profile.server_day(at) if self.stamina_profile is not None and at else self.server_day_key
        if self.stamina_profile is not None and (
            not current_day or current_day != self.server_day_key or saved_day != str(current_day)
        ):
            return
        for key, attribute in (
            ("stamina_spent_today" if "stamina_spent_today" in values else "stamina_spent", "_hud_stamina_spent"),
            ("food_used", "_food_used"),
            ("food_current_total", "_food_current_total"),
        ):
            value = values.get(key)
            if type(value) is int and value >= 0:
                setattr(self, attribute, value)
        current = values.get("stamina_current")
        if type(current) is int and current >= 0:
            self._hud_stamina_current = current
        self._hud_metrics_observed = bool(values.get("hud_metrics_observed"))
        recent = values.get("hud_frame_ids")
        if isinstance(recent, list):
            self._hud_stamina_frames = dict.fromkeys(key for key in recent[-32:] if isinstance(key, str))
        self._last_hud_at = event_time(values.get("last_hud_at"))
        self._last_stamina_at = event_time(values.get("last_stamina_at"))
        # A monitor restart has no continuous observation of the gap.
        self.invalidate_hud_continuity()

    def accepts_server_time(self, stamp: datetime | str | None) -> bool:
        """Admission never rotates the day. The owner commits the boundary first."""
        if self.stamina_profile is None or not self.stamina_profile.configured:
            return True
        observed = event_time(stamp) if stamp is not None else None
        return observed is not None and self.stamina_profile.server_day(observed) == self.server_day_key

    def ensure_server_day(self, stamp: datetime) -> tuple[date | None, date | None]:
        """Return ``(old, current)`` and reset current status at a boundary."""
        if self.stamina_profile is None or not self.stamina_profile.configured:
            return self.server_day_key, self.server_day_key
        current = self.stamina_profile.server_day(stamp)
        if current is None or (self.server_day_key is not None and current < self.server_day_key):
            return self.server_day_key, self.server_day_key
        previous = self.server_day_key
        if previous is not None and previous != current:
            self.rollover_server_day(current)
        else:
            self.server_day_key = current
        return previous, current

    def rollover_server_day(self, day: date, status_session_id: str | None = None) -> None:
        """Discard only the active status projection; history remains intact."""
        self.counts.clear()
        self.quantities.clear()
        self.status_counts.clear()
        self.item_tiers.clear()
        self.tier_counts.clear()
        self.last_event = None
        self.active = None
        self._latest_frame_ids.clear()
        self._seen_frames.clear()
        self._seen_banners.clear()
        self._applied_event_ids.clear()
        self._stamina_applied_frames.clear()
        self._active_banner_id = None
        self._clear_frames = 0
        self.event_count = 0
        self._session_coins = 0
        self._pickup_coins = 0
        self._priced_fauna_count = 0
        self._unpriced_fauna_count = 0
        self._stamina_spent = 0
        self._verified_stamina_events = 0
        self._hud_stamina_spent = 0
        self._hud_stamina_current = None
        self._hud_stamina_frames.clear()
        self._applied_event_ids.clear()
        self._stamina_applied_frames.clear()
        self._last_hud_at = self._last_stamina_at = None
        self._rebase_hud = False
        self._food_slots.clear()
        self._food_current_total = None
        self._food_used = 0
        self._hud_metrics_observed = False
        self.server_day_key = day
        self.status_session_id = status_session_id

    def invalidate_hud_continuity(self) -> None:
        """Retain the verified day totals, but never charge an unobserved focus gap."""
        self._rebase_hud = True
        self._food_slots.clear()

    def _apply_stamina(self, current: int, stamp: datetime | None, *, paired_before: int | None = None) -> bool:
        """HUD and accepted result pairs advance the same balance, once per decrease."""
        if stamp is not None and self._last_stamina_at is not None and stamp < self._last_stamina_at:
            return False
        previous = self._hud_stamina_current
        if paired_before is not None:
            # A HUD sample between the two readings may include part of this charge.
            if previous is not None and current <= previous <= paired_before:
                paired_before = previous
            self._hud_stamina_spent += paired_before - current
        elif previous is not None and not self._rebase_hud:
            drop = previous - current
            # Retain the existing HUD plausibility window. A truncated digit
            # must not become the baseline for a second, fictitious deduction.
            if drop > 10:
                return False
            if drop > 0:
                self._hud_stamina_spent += drop
        self._hud_stamina_current = current
        self._last_stamina_at = stamp
        self._rebase_hud = False
        return True

    def observe_hud_metrics(self, snapshot) -> bool:
        """Only the adapter confirms numeric OCR across distinct frames."""
        if snapshot is None:
            return False
        if not getattr(snapshot, "focused", True):
            self.invalidate_hud_continuity()
            return False
        stamp = event_time(getattr(snapshot, "captured_at", None))
        frame_id = getattr(snapshot, "frame_id", None)
        if (not getattr(snapshot, "stable", False) or not self.accepts_server_time(stamp)
                or not isinstance(frame_id, str) or not frame_id.strip() or frame_id in self._hud_stamina_frames
                or (stamp is not None and self._last_hud_at is not None and stamp < self._last_hud_at)):
            return False
        current = observed_quantity(getattr(snapshot, "stamina_current", None))
        evidence = getattr(snapshot, "evidence", {}) or {}
        if self.stamina_profile is not None:
            if not isinstance(evidence, Mapping):
                return False
            confirmations = evidence.get("stable_frames", 2)
            if type(confirmations) is not int or confirmations < 2:
                return False
            scores = evidence.get("confidence")
            score = scores.get("stamina_current") if isinstance(scores, Mapping) else None
            if type(score) not in (int, float) or not .85 <= score <= 1:
                current = None
        slots = [(name, count, image) for name, count, image in getattr(snapshot, "food_slots", ())
                 if name and image and observed_quantity(count) is not None]
        accepted = current is not None and self._apply_stamina(current, stamp)
        if not accepted and not slots:
            return False
        self._last_hud_at = stamp
        self._hud_stamina_frames[frame_id] = None
        if len(self._hud_stamina_frames) > 32:
            del self._hud_stamina_frames[next(iter(self._hud_stamina_frames))]
        for slot_name, count, image_hash in slots:
            previous = self._food_slots.get(slot_name)
            if previous is not None and previous[1] == image_hash:
                drop = previous[0] - count
                if 0 < drop <= 50:
                    self._food_used += drop
            self._food_slots[slot_name] = (count, image_hash)
        if slots:
            self._food_current_total = sum(count for _name, count, _hash in slots)
        self._hud_metrics_observed = True
        return True

    def advance_frame(self, frame_id: str, stamp: datetime | str, monotonic: float | None = None) -> bool:
        occurred = event_time(stamp)
        if not frame_id or occurred is None or not self.accepts_server_time(occurred):
            return False
        if monotonic is not None:
            if monotonic < self._last_monotonic:
                return False
            self._last_monotonic = monotonic
        elif occurred < self._latest_frame_at:
            return False
        if occurred != self._latest_frame_at:
            self._latest_frame_at = occurred
            self._latest_frame_ids.clear()
        if frame_id in self._latest_frame_ids or frame_id in self._seen_frames:
            return False
        self._latest_frame_ids.add(frame_id)
        return True

    @property
    def ledger_seq(self) -> int:
        """Strictly monotonic sequence number of the latest committed LedgerRecord."""
        return self._ledger_seq

    @property
    def entries(self) -> tuple[LedgerRecord, ...]:
        """Immutable ordered view of all committed LedgerRecords in admission order."""
        return tuple(self._entries)

    def events_since(self, cursor_seq: int) -> tuple[LedgerRecord, ...]:
        """Return all committed LedgerRecords strictly after ``cursor_seq`` in FIFO order."""
        cutoff = int(cursor_seq)
        if cutoff <= 0:
            return tuple(self._entries)
        if not self._entries or self._entries[-1].ledger_seq <= cutoff:
            return ()
        return tuple(rec for rec in self._entries if rec.ledger_seq > cutoff)

    def commit(
        self,
        event: ActivityEvent,
        persist=None,
        *,
        event_key: str | None = None,
    ) -> LedgerRecord | None:
        """Single admission gate: validate, dedup by event_key, persist, and project.

        Returns the committed ``LedgerRecord`` with a strictly monotonic
        ``ledger_seq``, or ``None`` if rejected, duplicate, or persistence failed.
        """
        resolved_key = event_key if (isinstance(event_key, str) and event_key) else make_ledger_event_key(event)
        if (
            not event.verified_local
            or event.occurred_at != self._latest_frame_at or event.frame_id not in self._latest_frame_ids
            or event.frame_id in self._seen_frames
            or resolved_key in self._seen_event_keys
            or (event.banner_id and event.banner_id in self._seen_banners)
            or (not event.banner_id and event.identity == self.active)
        ):
            return None
        if persist is not None and not persist(event):
            return None
        return self.project(event, event_key=resolved_key)

    def record(self, event: ActivityEvent, persist=None) -> bool:
        return self.commit(event, persist=persist) is not None

    def _accumulate_event(self, event: ActivityEvent, *, apply_hud_stamina: bool = True) -> None:
        self.last_event = event
        self.event_count += 1
        cost = event.stamina_cost
        if cost is not None:
            self._stamina_spent += cost
            self._verified_stamina_events += 1
            if (
                apply_hud_stamina
                and self.server_day_key is not None
                and event.frame_id not in self._stamina_applied_frames
            ):
                pair = event.stamina_evidence
                self._apply_stamina(pair["after"], event.occurred_at, paired_before=pair["before"])
                self._stamina_applied_frames.add(event.frame_id)
        tier = activity_tier_token(event.quality_class) or activity_tier_token(event.tier)
        item_quantity = event.quantity if event.quantity is not None else 1
        if event.event_type in FAUNA_COIN_EVENT_TYPES:
            unit_price = valid_coin_value(event.sell_value)
            if unit_price is None and self._price_lookup is not None:
                unit_price = valid_coin_value(self._price_lookup(event.canonical_id))
            if unit_price is not None:
                self._session_coins += unit_price * item_quantity
                self._priced_fauna_count += item_quantity
            else:
                self._unpriced_fauna_count += item_quantity
        elif event.event_type == "coin_pickup":
            self._session_coins += item_quantity
            self._pickup_coins += item_quantity
        if event.event_type not in GATHER_EVENT_TYPES and event.event_type != "coin_pickup":
            self.item_tiers[activity_domain(event.event_type, event.category), event.canonical_id, tier] += item_quantity
        for key in event.counter_keys:
            self.counts[key] += 1
            # Increment Row 2 & Row 3 status counts by exact verified item quantity
            # (defaults to 1 when no ×N / xN multiplier suffix is present).
            self.status_counts[key] += item_quantity
            if event.quantity is not None:
                self.quantities[key] += event.quantity
            if tier:
                self.tier_counts[key][tier] += item_quantity

    def project(
        self,
        event: ActivityEvent,
        *,
        event_id: str | None = None,
        event_key: str | None = None,
    ) -> LedgerRecord | None:
        if not self.accepts_server_time(event.occurred_at):
            return None
        if event_id is not None and event_id in self._applied_event_ids:
            return None
        resolved_key = event_key if (isinstance(event_key, str) and event_key) else make_ledger_event_key(event)
        if not event.verified_local or event.frame_id in self._seen_frames or (
            resolved_key in self._seen_event_keys
        ) or (
            event.banner_id and event.banner_id in self._seen_banners
        ):
            return None
        self._seen_frames.add(event.frame_id)
        self._seen_event_keys.add(resolved_key)
        if event_id is not None:
            self._applied_event_ids.add(event_id)
        if event.banner_id:
            # When a new item replaces the previous item on the same banner slot
            # (e.g. activity_banner_row_1:fishA -> activity_banner_row_1:fishB),
            # release the replaced item's slot dedupe key so a subsequent catch of
            # fishA on that slot is never dropped if 2 empty frames were skipped.
            if ":" in event.banner_id:
                slot_prefix = event.banner_id.split(":", 1)[0] + ":"
                if slot_prefix.startswith(("activity_banner_row_", "catch_result_")):
                    self._seen_banners = {
                        bid for bid in self._seen_banners
                        if not bid.startswith(slot_prefix) or bid == event.banner_id
                    }
            self._seen_banners.add(event.banner_id)
        self._active_banner_id = event.banner_id
        self.active = event.identity
        self._accumulate_event(event, apply_hud_stamina=True)
        self._ledger_seq += 1
        rec = LedgerRecord(
            ledger_seq=self._ledger_seq,
            event_key=resolved_key,
            event=event,
            committed_at=event.occurred_at,
        )
        self._entries.append(rec)
        return rec

    def rebuild_from_events(
        self,
        events: Iterable[Any],
        *,
        preserve_hud_metrics: bool = True,
        preserve_presence: bool = True,
    ) -> int:
        """Idempotently rebuild event-derived Status counters from committed ``accepted_events``.

        Calling this repeatedly with the same committed stream produces identical
        counts, quantities, coins, and tiers without double-counting delayed
        callbacks or disrupting live HUD stamina/food or banner presence fences.
        """
        self.counts.clear()
        self.quantities.clear()
        self.status_counts.clear()
        self.item_tiers.clear()
        self.tier_counts.clear()
        self.event_count = 0
        self._session_coins = 0
        self._pickup_coins = 0
        self._priced_fauna_count = 0
        self._unpriced_fauna_count = 0
        self._stamina_spent = 0
        self._verified_stamina_events = 0
        self._applied_event_ids.clear()
        self.last_event = None
        if not preserve_presence:
            self._seen_frames.clear()
            self._seen_banners.clear()
            self._seen_event_keys.clear()
            self._entries.clear()
            self._active_banner_id = None
            self.active = None
        if not preserve_hud_metrics:
            self._hud_stamina_spent = 0
            self._hud_stamina_current = None
            self._hud_stamina_frames.clear()
            self._stamina_applied_frames.clear()
            self._last_hud_at = self._last_stamina_at = None
            self._rebase_hud = False
            self._food_slots.clear()
            self._food_current_total = None
            self._food_used = 0
            self._hud_metrics_observed = False

        seen_in_pass: set[str] = set()
        seen_frames_in_pass: set[str] = set()
        existing_by_frame = {rec.event.frame_id: rec for rec in self._entries}
        rebuilt_entries: list[LedgerRecord] = []
        for item in events:
            event_id: str | None = None
            if isinstance(item, ActivityEvent):
                event = item
            elif isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], ActivityEvent):
                event_id = str(item[0]) if item[0] is not None else None
                event = item[1]
            elif hasattr(item, "event") and isinstance(getattr(item, "event"), ActivityEvent):
                raw_id = getattr(item, "event_id", None)
                event_id = str(raw_id) if raw_id is not None else None
                event = getattr(item, "event")
            else:
                continue
            if not event.verified_local or not self.accepts_server_time(event.occurred_at):
                continue
            if event_id is not None:
                if event_id in seen_in_pass:
                    continue
                seen_in_pass.add(event_id)
                self._applied_event_ids.add(event_id)
            elif event.frame_id in seen_frames_in_pass:
                continue
            seen_frames_in_pass.add(event.frame_id)
            self._seen_frames.add(event.frame_id)
            ev_key = make_ledger_event_key(event)
            self._seen_event_keys.add(ev_key)
            if not preserve_presence:
                if event.banner_id:
                    self._seen_banners.add(event.banner_id)
                self._active_banner_id = event.banner_id
                self.active = event.identity
            self._accumulate_event(event, apply_hud_stamina=True)
            prev_rec = existing_by_frame.get(event.frame_id)
            if prev_rec is not None:
                rebuilt_entries.append(replace(prev_rec, event=event))
            else:
                self._ledger_seq += 1
                rebuilt_entries.append(LedgerRecord(
                    ledger_seq=self._ledger_seq,
                    event_key=ev_key,
                    event=event,
                    committed_at=event.occurred_at,
                ))
        self._entries = rebuilt_entries
        return self.event_count

    _TIER_RANK = {None: 0, "grey": 1, "purple": 2, "gold": 3, "vivid": 4}

    def upgrade_active_metadata(
        self,
        canonical_id: str,
        *,
        tier: str | None = None,
        quality_class: str | None = None,
        tier_color: str | None = None,
        tier_field: str | None = None,
        tier_source_value: str | None = None,
        is_new_codex: bool = False,
    ) -> ActivityEvent | None:
        """Upgrade tier/quality or New Codex metadata on the active fauna event in-place.

        Never increments ``event_count``, ``counts``, ``status_counts``, or
        ``coins``. When a visible banner reveals a higher verified tier
        (e.g. ``None/grey -> purple -> gold -> vivid``/Radiant) or New Codex
        flag 1-2 frames after initial admission, re-buckets the existing item's
        tier count cleanly in place so it never double-counts.
        """
        cur = self.last_event
        if (
            cur is None
            or cur.canonical_id != canonical_id
            or cur.event_type in GATHER_EVENT_TYPES
            or cur.event_type == "coin_pickup"
        ):
            return None
        old_tier = activity_tier_token(cur.quality_class) or activity_tier_token(cur.tier)
        new_tier = activity_tier_token(quality_class) or activity_tier_token(tier)
        old_rank = self._TIER_RANK.get(old_tier, 0)
        new_rank = self._TIER_RANK.get(new_tier, 0)
        tier_upgraded = new_rank > old_rank
        quality_enriched = (
            new_rank >= old_rank
            and bool(quality_class)
            and quality_class != cur.quality_class
        )
        codex_upgraded = bool(is_new_codex) and not cur.is_new_codex
        if not (tier_upgraded or quality_enriched or codex_upgraded):
            return None
        item_quantity = cur.quantity if cur.quantity is not None else 1
        if tier_upgraded:
            domain = activity_domain(cur.event_type, cur.category)
            old_item_key = (domain, cur.canonical_id, old_tier)
            if self.item_tiers.get(old_item_key, 0) >= item_quantity:
                self.item_tiers[old_item_key] -= item_quantity
                if self.item_tiers[old_item_key] <= 0:
                    del self.item_tiers[old_item_key]
            self.item_tiers[(domain, cur.canonical_id, new_tier)] += item_quantity
            for key in cur.counter_keys:
                if old_tier and self.tier_counts[key].get(old_tier, 0) >= item_quantity:
                    self.tier_counts[key][old_tier] -= item_quantity
                    if self.tier_counts[key][old_tier] <= 0:
                        del self.tier_counts[key][old_tier]
                if new_tier:
                    self.tier_counts[key][new_tier] += item_quantity
        upgraded = replace(
            cur,
            tier=(tier if tier_upgraded and tier else cur.tier),
            quality_class=(quality_class if (tier_upgraded or quality_enriched) else cur.quality_class),
            tier_color=(tier_color if (tier_upgraded or quality_enriched) and tier_color else cur.tier_color),
            tier_field=(tier_field if (tier_upgraded or quality_enriched) and tier_field else cur.tier_field),
            tier_source_value=(
                tier_source_value if (tier_upgraded or quality_enriched) and tier_source_value else cur.tier_source_value
            ),
            is_new_codex=(cur.is_new_codex or bool(is_new_codex)),
        )
        self.last_event = upgraded
        if self._entries and self._entries[-1].event.frame_id == upgraded.frame_id:
            self._entries[-1] = replace(self._entries[-1], event=upgraded)
        return upgraded

    def upgrade_active_quantity(
        self,
        canonical_id: str,
        quantity: int | None,
    ) -> tuple[ActivityEvent, int] | None:
        """Upgrade an active gather/coin event's quantity in-place when ``×N`` resolves 1-2 frames later.

        When Frame 1 slides in without the right-side ``×2``/``×3`` suffix
        (admitted with ``quantity=None``, counting +1) and Frame 2 on the same
        stationary slot reads the explicit verified ``quantity > 1``, add only
        the exact delta ``(quantity - old_qty)`` to ``status_counts`` /
        ``quantities`` / coins WITHOUT incrementing ``event_count`` or emitting
        a duplicate event.
        """
        cur = self.last_event
        if (
            cur is None
            or cur.canonical_id != canonical_id
            or quantity is None
            or quantity <= 1
            or (cur.event_type not in GATHER_EVENT_TYPES and cur.event_type != "coin_pickup")
        ):
            return None
        old_qty = cur.quantity if (cur.quantity is not None and cur.quantity > 0) else 1
        if quantity <= old_qty:
            return None
        delta = quantity - old_qty
        if cur.event_type == "coin_pickup":
            self._session_coins += delta
            self._pickup_coins += delta
        for key in cur.counter_keys:
            self.status_counts[key] += delta
            if cur.quantity is None:
                self.quantities[key] += quantity
            else:
                self.quantities[key] += delta
        upgraded = replace(cur, quantity=quantity)
        self.last_event = upgraded
        if self._entries and self._entries[-1].event.frame_id == upgraded.frame_id:
            self._entries[-1] = replace(self._entries[-1], event=upgraded)
        return upgraded, delta

    def refine_active_event(
        self,
        prev_event: ActivityEvent,
        new_event: ActivityEvent,
    ) -> ActivityEvent | None:
        """Refine the active event's catalog identity in place without incrementing counts.

        Used when a single non-saturated banner slot reads a clipped prefix/suffix
        on Frame 1 (e.g. ``Vỏ Sò``) and resolves to the complete catalog name on
        Frame 2 (``Vỏ Sò Vỡ``) milliseconds later with no absence gap. Reverses
        ``prev_event``'s counters/coins/tiers and applies ``new_event`` while
        keeping ``event_count`` strictly unchanged (+0 net events).
        """
        cur = self.last_event
        if (
            cur is None
            or not new_event.verified_local
            or cur.frame_id != prev_event.frame_id
            or cur.canonical_id != prev_event.canonical_id
            or new_event.canonical_id == cur.canonical_id
        ):
            return None
        old_qty = cur.quantity if cur.quantity is not None else 1
        old_tier = activity_tier_token(cur.quality_class) or activity_tier_token(cur.tier)
        # 1. Reverse previous contribution cleanly
        if cur.event_type in FAUNA_COIN_EVENT_TYPES:
            old_price = valid_coin_value(cur.sell_value)
            if old_price is None and self._price_lookup is not None:
                old_price = valid_coin_value(self._price_lookup(cur.canonical_id))
            if old_price is not None:
                self._session_coins = max(0, self._session_coins - old_price * old_qty)
                self._priced_fauna_count = max(0, self._priced_fauna_count - old_qty)
            else:
                self._unpriced_fauna_count = max(0, self._unpriced_fauna_count - old_qty)
        elif cur.event_type == "coin_pickup":
            self._session_coins = max(0, self._session_coins - old_qty)
            self._pickup_coins = max(0, self._pickup_coins - old_qty)
        if cur.event_type not in GATHER_EVENT_TYPES and cur.event_type != "coin_pickup":
            old_key = (activity_domain(cur.event_type, cur.category), cur.canonical_id, old_tier)
            if self.item_tiers.get(old_key, 0) >= old_qty:
                self.item_tiers[old_key] -= old_qty
                if self.item_tiers[old_key] <= 0:
                    del self.item_tiers[old_key]
        for key in cur.counter_keys:
            if self.counts.get(key, 0) > 0:
                self.counts[key] -= 1
                if self.counts[key] <= 0:
                    del self.counts[key]
            if self.status_counts.get(key, 0) >= old_qty:
                self.status_counts[key] -= old_qty
                if self.status_counts[key] <= 0:
                    del self.status_counts[key]
            if cur.quantity is not None and self.quantities.get(key, 0) >= cur.quantity:
                self.quantities[key] -= cur.quantity
                if self.quantities[key] <= 0:
                    del self.quantities[key]
            if old_tier and self.tier_counts[key].get(old_tier, 0) >= old_qty:
                self.tier_counts[key][old_tier] -= old_qty
                if self.tier_counts[key][old_tier] <= 0:
                    del self.tier_counts[key][old_tier]

        # 2. Construct refined event preserving original frame/timestamp/stamina
        new_qty_field = new_event.quantity if new_event.quantity is not None else cur.quantity
        refined = replace(
            new_event,
            occurred_at=cur.occurred_at,
            frame_id=cur.frame_id,
            banner_id=new_event.banner_id or cur.banner_id,
            quantity=new_qty_field,
            stamina_evidence=cur.stamina_evidence,
        )
        new_qty = refined.quantity if refined.quantity is not None else 1
        new_tier = activity_tier_token(refined.quality_class) or activity_tier_token(refined.tier)
        # 3. Apply refined contribution (event_count unchanged!)
        if refined.event_type in FAUNA_COIN_EVENT_TYPES:
            new_price = valid_coin_value(refined.sell_value)
            if new_price is None and self._price_lookup is not None:
                new_price = valid_coin_value(self._price_lookup(refined.canonical_id))
            if new_price is not None:
                self._session_coins += new_price * new_qty
                self._priced_fauna_count += new_qty
            else:
                self._unpriced_fauna_count += new_qty
        elif refined.event_type == "coin_pickup":
            self._session_coins += new_qty
            self._pickup_coins += new_qty
        if refined.event_type not in GATHER_EVENT_TYPES and refined.event_type != "coin_pickup":
            self.item_tiers[activity_domain(refined.event_type, refined.category), refined.canonical_id, new_tier] += new_qty
        for key in refined.counter_keys:
            self.counts[key] += 1
            self.status_counts[key] += new_qty
            if refined.quantity is not None:
                self.quantities[key] += refined.quantity
            if new_tier:
                self.tier_counts[key][new_tier] += new_qty

        self._seen_frames.add(new_event.frame_id)
        if refined.banner_id:
            self._seen_banners.add(refined.banner_id)
        self._active_banner_id = refined.banner_id
        self.active = refined.identity
        self.last_event = refined
        if self._entries and self._entries[-1].event.frame_id == refined.frame_id:
            self._entries[-1] = replace(self._entries[-1], event=refined)
        return refined

    def restore_presence(self, active: bool, visible_ids: set[str]) -> None:
        """Past receipts restore totals. Only still-visible occurrences block a new catch."""
        self._seen_banners = set(visible_ids) if active and self.last_event else set()
        if not active:
            self.active = None
            self._active_banner_id = None

    def observe_presence(self, *, clear: bool, live: bool) -> bool:
        self._clear_frames = self._clear_frames + 1 if clear else 0
        if self.active is None:
            # A ribbon can span reset. Its process-level occurrence remains
            # fenced until two clear live samples, even with an empty day.
            return self.server_day_key is not None and live and self._clear_frames == 2
        if clear and self._clear_frames >= (2 if live else 1):
            # A banner id identifies one visible occurrence, not every future
            # catch of the same item. Release it after the result ribbon has
            # actually disappeared so the next identical catch can count.
            if live:
                self._seen_banners.clear()
                self._active_banner_id = None
            self.active = None
            return True
        return False

    def reset(self, at: datetime) -> None:
        self.started_at = at
        self._latest_frame_at = max(at, self._latest_frame_at)
        self._latest_frame_ids.clear()
        self.counts.clear()
        self.quantities.clear()
        self.status_counts.clear()
        self.item_tiers.clear()
        self.tier_counts.clear()
        self.last_event = None
        self.event_count = 0
        self._session_coins = 0
        self._pickup_coins = 0
        self._priced_fauna_count = 0
        self._unpriced_fauna_count = 0
        self._stamina_spent = 0
        self._verified_stamina_events = 0
        self._hud_stamina_spent = 0
        self._hud_stamina_current = None
        self._hud_stamina_frames.clear()
        self._applied_event_ids.clear()
        self._stamina_applied_frames.clear()
        self._last_hud_at = self._last_stamina_at = None
        self._rebase_hud = False
        self._food_slots.clear()
        self._food_current_total = None
        self._food_used = 0
        self._hud_metrics_observed = False
        # Keep the continuity and replay guards across reset. A banner already
        # on-screen when reset was pressed does not create a second event.


class BannerStackQueueTracker:
    """Track ordered max-2-slot local banner stacks and emit exact new arrivals.

    Petit Planet renders at most 2 simultaneous left-side reward banners
    (Slot 1 & Slot 2). Handles rapid identical pickups (``[A] -> [A, A]`` =>
    ``+1 A``), FIFO queue scrolling in either direction (``[A, B] -> [B, C]``
    => ``+1 C``; ``[B, C] -> [D, B]`` => ``+1 D``), stationary frames (``+0``),
    partial fade-outs (``[A, B] -> [B]`` => ``+0``), and single-frame OCR
    dropouts without double-counting.
    """

    MAX_SLOTS = 2

    def __init__(
        self,
        *,
        clear_frames_required: int = 2,
        max_slots: int = MAX_SLOTS,
        saturated_coalesce_seconds: float = 0.35,
        min_clear_seconds: float = 0.40,
        ping_pong_grace_seconds: float = 0.85,
    ) -> None:
        self.clear_frames_required = max(1, int(clear_frames_required))
        self.max_slots = max(1, int(max_slots))
        self.saturated_coalesce_seconds = max(0.0, float(saturated_coalesce_seconds))
        self.min_clear_seconds = max(0.0, float(min_clear_seconds))
        self.ping_pong_grace_seconds = max(0.0, float(ping_pong_grace_seconds))
        self._prev_stack: tuple[str, ...] = ()
        self._prev_slots: tuple[str, ...] = ()
        self._prev_epochs: tuple[int | None, ...] = ()
        self._prev_slot_epochs: dict[str, tuple[str, int]] = {}
        self._recent_seen: dict[str, tuple[str, int | None, float]] = {}
        self._recent_slot_items: dict[str, tuple[str, int | None, float]] = {}
        self._recent_slot_commits: dict[str, tuple[str, int | None, float]] = {}
        self._shrink_frames: int = 0
        self._last_saturated_pulse_at: float | None = None
        self._last_pulse_item: str | None = None
        self._empty_frames = 0
        self._empty_since: float | None = None
        self._seq = 0

    @staticmethod
    def _is_subsequence(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
        if not needle:
            return True
        if len(needle) > len(haystack):
            return False
        it = iter(haystack)
        return all(item in it for item in needle)

    @classmethod
    def diff_arrivals(cls, prev: tuple[str, ...], curr: tuple[str, ...]) -> tuple[int, ...]:
        """Return indices in ``curr`` corresponding to newly arrived items."""
        if not curr:
            return ()
        if not prev:
            return tuple(range(len(curr)))
        # Bottom-append FIFO: longest prefix of curr that is an ordered subsequence of prev.
        k_pre = 0
        for length in range(min(len(curr), len(prev)), 0, -1):
            if cls._is_subsequence(curr[:length], prev):
                k_pre = length
                break
        # Top-prepend FIFO: longest suffix of curr that is an ordered subsequence of prev.
        k_suf = 0
        for length in range(min(len(curr), len(prev)), 0, -1):
            if cls._is_subsequence(curr[len(curr) - length:], prev):
                k_suf = length
                break
        if k_pre >= k_suf:
            return tuple(range(k_pre, len(curr)))
        return tuple(range(0, len(curr) - k_suf))

    def next_occurrence_id(self, canonical_id: str) -> str:
        self._seq += 1
        return f"queue:{self._seq}:{canonical_id}"

    def observe_stack(
        self,
        items: tuple[str, ...] | list[str],
        *,
        slot_epochs: tuple[int | None, ...] | list[int | None] | None = None,
        slot_names: tuple[str | None, ...] | list[str | None] | None = None,
        now: float | None = None,
        saturated_shift_slots: Sequence[str] | set[str] | frozenset[str] | None = None,
    ) -> list[tuple[int, str]]:
        """Compare visible local stack against previous state and return ``[(index, occurrence_id), ...]``.

        When a slot shows the exact same item as before (either saturated
        ``[Tre, Tre] -> [Tre, Tre]`` or a rapid single-slot re-entry
        ``[A, A] -> [A]`` / ``[A] -> [A]`` after a brief fade gap shorter than
        ``min_clear_seconds``), pure subsequence diffing yields ``+0``. Passing
        per-slot foreground transition epochs (``slot_epochs``) and optional
        ``slot_names`` allows a genuine slide-in, vertical scroll, or sustained
        re-entry pulse to emit exact ``+1`` per pickup while keeping stationary
        frames and brief snow-glare flickers strictly ``+0``.
        """
        raw_items = list(items)
        filtered: list[tuple[str, int | None, str]] = []
        for idx, item in enumerate(raw_items):
            if isinstance(item, str) and item:
                ep = (
                    slot_epochs[idx]
                    if (slot_epochs is not None and idx < len(slot_epochs)
                        and isinstance(slot_epochs[idx], int) and not isinstance(slot_epochs[idx], bool))
                    else None
                )
                sname = (
                    str(slot_names[idx])
                    if (slot_names is not None and idx < len(slot_names) and slot_names[idx])
                    else f"pos:{len(filtered)}"
                )
                filtered.append((item, ep, sname))
                if len(filtered) >= self.max_slots:
                    break
        curr = tuple(item for item, _, _ in filtered)
        curr_slots = tuple(sname for _, _, sname in filtered)
        curr_epochs = tuple(ep for _, ep, _ in filtered)
        if not curr:
            self._empty_frames += 1
            if now is not None and self._empty_since is None:
                self._empty_since = float(now)
            elapsed_ok = (
                now is None
                or self.min_clear_seconds <= 0.0
                or (self._empty_since is not None and (float(now) - self._empty_since) >= self.min_clear_seconds)
            )
            if self._empty_frames >= self.clear_frames_required and elapsed_ok:
                self._prev_stack = ()
                self._prev_slots = ()
                self._prev_epochs = ()
                self._prev_slot_epochs.clear()
                self._recent_seen.clear()
                self._recent_slot_items.clear()
                self._recent_slot_commits.clear()
                self._shrink_frames = 0
                self._last_saturated_pulse_at = None
                self._last_pulse_item = None
            return []
        self._empty_frames = 0
        self._empty_since = None
        new_indices = self.diff_arrivals(self._prev_stack, curr)
        # Prevent 2-slot alternation ping-pong false double-counts (fixes live
        # 02:10:54-55 frames 1994-1996: [A row_1] -> [B row_2 while row_1
        # settle-waited] -> [A row_1] -> [same B shifted up to row_1] in 307ms).
        if (
            new_indices == (0,)
            and len(curr) == 1
            and len(self._prev_stack) == 1
            and curr[0] != self._prev_stack[0]
            and now is not None
            and slot_names is not None
            and self.ping_pong_grace_seconds > 0.0
        ):
            cur_item = curr[0]
            cur_slot = curr_slots[0]
            prev_slot = self._prev_slots[0] if self._prev_slots else None
            seen = self._recent_seen.get(cur_item)
            if seen is not None:
                seen_slot, _seen_ep, seen_at = seen
                age = float(now) - float(seen_at)
                if 0.0 <= age <= self.ping_pong_grace_seconds:
                    # Cross-slot re-emergence (row_1 item returning after row_2
                    # briefly masked it) OR upward FIFO shift (row_2 -> row_1).
                    if (seen_slot == cur_slot and prev_slot is not None and prev_slot != cur_slot) or (
                        seen_slot != cur_slot
                    ):
                        new_indices = ()

        # Prevent len 1 -> len 2 bounce double-counts when row_1 briefly missed
        # for 1 frame while row_2 stayed/committed (e.g. live Tre 3872->3873 &
        # Soi Xuong Rong 4171->4172: [row_1: A] -> [row_2: A] (epoch pulse) ->
        # [row_1: A, row_2: A] 0.205s later with the SAME epochs), while still
        # emitting +1 when one of the two slots is genuinely brand-new (e.g.
        # [row_2: A] -> [row_1: A (new), row_2: A]).
        if (
            new_indices
            and len(curr) > len(self._prev_stack)
            and slot_names is not None
        ):
            prev_by_slot = {
                self._prev_slots[j]: (self._prev_stack[j], self._prev_epochs[j] if j < len(self._prev_epochs) else None)
                for j in range(min(len(self._prev_slots), len(self._prev_stack)))
            }

            def _slot_already_known(s_item: str, s_ep: int | None, s_name: str) -> bool:
                prev_same = prev_by_slot.get(s_name)
                if prev_same is not None and prev_same[0] == s_item:
                    prev_ep = prev_same[1]
                    if s_ep is None or prev_ep is None or s_ep <= prev_ep:
                        return True
                if now is not None:
                    rc = self._recent_slot_commits.get(s_name)
                    if rc is not None and rc[0] == s_item and 0.0 <= (float(now) - rc[2]) <= 0.45:
                        if s_ep is None or rc[1] is None or s_ep <= rc[1]:
                            return True
                    rs = self._recent_slot_items.get(s_name)
                    if rs is not None and rs[0] == s_item and 0.0 <= (float(now) - rs[2]) <= 0.85:
                        if s_ep is None or rs[1] is None or s_ep <= rs[1]:
                            return True
                    # Dual-slot synchronized shift coalesce guard (fixes live
                    # 2026-12-28 f=869->870 (+136ms), f=895->896 (+186ms),
                    # f=1508->1509 (+206ms)): when one slot briefly dropped OCR
                    # on the shift frame and returns 1-2 frames later with its
                    # shifted epoch while its sibling ALREADY emitted +1 for the
                    # exact same item within saturated_coalesce_seconds, absorb
                    # the returning sibling instead of double-counting.
                    prev_ep_rec = self._prev_slot_epochs.get(s_name)
                    coalesce_win = max(self.saturated_coalesce_seconds, 0.40)
                    if (
                        prev_ep_rec is not None
                        and prev_ep_rec[0] == s_item
                        and s_ep is not None
                        and s_ep > prev_ep_rec[1]
                        and self._last_pulse_item == s_item
                        and self._last_saturated_pulse_at is not None
                        and 0.0 <= (float(now) - self._last_saturated_pulse_at) < coalesce_win
                    ):
                        return True
                return False

            if all(_slot_already_known(it, ep, sn) for it, ep, sn in filtered):
                new_indices = ()
            else:
                # Attribute the arrival cleanly to the genuinely new slot(s)
                # rather than a slot that was already present in _prev_slots.
                unaccounted = tuple(
                    i for i, (it, ep, sn) in enumerate(filtered) if not _slot_already_known(it, ep, sn)
                )
                if unaccounted and len(unaccounted) <= len(new_indices):
                    new_indices = unaccounted

        # Never emit a same-item epoch pulse when the visible stack SHRINKS
        # (e.g. [A, A] -> [A] when Slot 2 fades out -> fixes live 23:57:38
        # Thạch Anh +1) UNLESS the remaining slot explicitly carries a
        # saturated-stack shift epoch recovered after transient unknown frames
        # (fixes live 02:07:12 frame 1281 3rd Mảnh Gỗ Vỡ).
        stack_shrank = len(curr) < len(self._prev_stack)
        sat_slots = set(saturated_shift_slots) if saturated_shift_slots else set()
        if not new_indices and slot_epochs is not None and (not stack_shrank or bool(sat_slots)):
            pulsed_slots: list[int] = []
            for i, (item, ce, skey) in enumerate(filtered):
                if ce is None:
                    continue
                if stack_shrank and skey not in sat_slots:
                    continue
                prev_entry = self._prev_slot_epochs.get(skey)
                if prev_entry is not None and prev_entry[0] == item and ce > prev_entry[1]:
                    pulsed_slots.append(i)
                elif (
                    not stack_shrank
                    and slot_names is None
                    and len(curr) == len(self._prev_stack)
                    and i < len(self._prev_epochs)
                    and self._prev_stack[i] == item
                    and self._prev_epochs[i] is not None
                    and ce > self._prev_epochs[i]
                ):
                    pulsed_slots.append(i)
            if pulsed_slots:
                # Apply coalesce guard against BOTH the prior pulse AND the
                # initial arrival of the same banner (fixes live 00:01:38
                # Nguyệt Quý Hồng x2 at +411ms and 00:01:04 Táo x2 at +309ms).
                coalesce_win = max(
                    self.saturated_coalesce_seconds,
                    0.44 if len(curr) == 1 else self.saturated_coalesce_seconds,
                )
                coalesced = (
                    now is not None
                    and self._last_saturated_pulse_at is not None
                    and 0.0 <= (float(now) - self._last_saturated_pulse_at) < coalesce_win
                )
                if not coalesced:
                    # A synchronized shift or single-slot re-entry pulse on a
                    # same-item stack [A, A] emits +1 (attributed to the newest
                    # pulsed slot). However, when BOTH slots independently
                    # pulsed on a 2-distinct-item stack [A, B] -> [A, B] (A != B,
                    # e.g. live 21:44:04 Hoa Muoi Gio Trang + Tim f=154->159),
                    # a single-item FIFO shift cannot preserve (A, B), so both
                    # pulsed slots are genuine arrivals (+2).
                    if len(pulsed_slots) == 2 and len(curr) == 2 and curr[0] != curr[1]:
                        new_indices = (pulsed_slots[0], pulsed_slots[1])
                    else:
                        new_indices = (pulsed_slots[-1],)
                    if now is not None:
                        self._last_saturated_pulse_at = float(now)
                        self._last_pulse_item = curr[pulsed_slots[-1]]
        elif new_indices and now is not None:
            self._last_saturated_pulse_at = float(now)
            self._last_pulse_item = curr[new_indices[-1]]

        # 1-frame blink shrink hysteresis (fixes live Manh Go Vo 3775->3776:
        # [B, A] -> [B] (1-frame row_2 blink) -> [B, A] in 0.218s):
        # require clear_frames_required (>=2) consecutive absent frames before
        # shrinking a subsequence out of _prev_stack so a 1-frame blink never
        # re-emits the blinking slot when it returns on the next frame.
        hold_blink_shrink = (
            stack_shrank
            and not new_indices
            and self._is_subsequence(curr, self._prev_stack)
            and self.clear_frames_required > 1
        )
        if hold_blink_shrink:
            self._shrink_frames += 1
            if self._shrink_frames >= self.clear_frames_required:
                self._prev_stack = curr
                self._prev_slots = curr_slots
                self._prev_epochs = curr_epochs
                self._shrink_frames = 0
        else:
            self._shrink_frames = 0
            self._prev_stack = curr
            self._prev_slots = curr_slots
            self._prev_epochs = curr_epochs

        for item, ce, skey in filtered:
            if ce is not None:
                self._prev_slot_epochs[skey] = (item, ce)
            if now is not None:
                self._recent_seen[item] = (skey, ce, float(now))
                self._recent_slot_items[skey] = (item, ce, float(now))
        if now is not None:
            for idx in new_indices:
                c_item, c_ep, c_slot = filtered[idx]
                self._recent_slot_commits[c_slot] = (c_item, c_ep, float(now))
        if now is not None and self._recent_seen:
            prune_after = max(2.0, self.ping_pong_grace_seconds * 2.0)
            self._recent_seen = {
                k: v for k, v in self._recent_seen.items() if (float(now) - v[2]) <= prune_after
            }
            self._recent_slot_items = {
                k: v for k, v in self._recent_slot_items.items() if (float(now) - v[2]) <= prune_after
            }
            self._recent_slot_commits = {
                k: v for k, v in self._recent_slot_commits.items() if (float(now) - v[2]) <= prune_after
            }
        return [(idx, self.next_occurrence_id(curr[idx])) for idx in new_indices]

    def reset(self) -> None:
        self._prev_stack = ()
        self._prev_slots = ()
        self._prev_epochs = ()
        self._prev_slot_epochs.clear()
        self._recent_seen.clear()
        self._recent_slot_items.clear()
        self._recent_slot_commits.clear()
        self._shrink_frames = 0
        self._last_saturated_pulse_at = None
        self._last_pulse_item = None
        self._empty_frames = 0
        self._empty_since = None
        return


@dataclass(frozen=True, slots=True)
class GatherBurstSummary:
    """Rolling ~2.5s burst summary for rapid gather pickups on the Activity Overlay."""

    latest_canonical_id: str
    latest_name: str
    latest_count: int
    other_items: tuple[tuple[str, int], ...] = ()
    other_items_with_ids: tuple[tuple[str, str, int], ...] = ()

    @property
    def summary_line(self) -> str | None:
        if not self.other_items:
            return None
        parts = " · ".join(f"{name} ×{count}" for name, count in self.other_items)
        return f"Vừa nhặt: {parts}"

    def localized_summary_line(
        self,
        *,
        locale: str = DEFAULT_LANGUAGE,
        database: Any = None,
    ) -> str | None:
        """Render the rolling gather burst line in ``locale`` using verified catalog names."""
        if not self.other_items and not self.other_items_with_ids:
            return None
        from .i18n import normalize_language, resolve_localized_entity_name, t as i18n_t

        lang = normalize_language(locale)
        prefix = i18n_t("activity.just_gathered", lang)
        if self.other_items_with_ids:
            parts = " · ".join(
                f"{resolve_localized_entity_name(database, cid, lang, fallback=name) or name} ×{count}"
                for cid, name, count in self.other_items_with_ids
            )
        else:
            parts = " · ".join(f"{name} ×{count}" for name, count in self.other_items)
        return f"{prefix}: {parts}"


class GatherBurstTracker:
    """Aggregate rapid gather pickups within a rolling window (default 2.5s).

    Fauna catches (fish/insects/sea creatures) bypass and reset the gather
    burst so they always display the full Petit Planet creature card.
    """

    def __init__(self, *, window_seconds: float = 2.5, max_banners: int = 3) -> None:
        self.window_seconds = max(0.5, float(window_seconds))
        self.max_banners = max(1, int(max_banners))
        self._entries: list[tuple[float, str, str, int]] = []
        self._last_summary: GatherBurstSummary | None = None

    def record(self, event: ActivityEvent, now: float) -> GatherBurstSummary | None:
        if not event.verified_local or event.event_type not in GATHER_EVENT_TYPES:
            self.clear()
            return None
        # Strictly evict any banner older than window_seconds from ``now`` (never
        # chain ancient vanished banners indefinitely across slow 2s intervals)
        # AND cap aggregation strictly to the 1-3 most recent banners.
        if self._entries:
            self._entries = [
                entry
                for entry in self._entries
                if 0.0 <= (now - entry[0]) <= self.window_seconds
            ]
        qty = event.quantity if event.quantity is not None and event.quantity > 0 else 1
        self._entries.append((now, event.canonical_id, event.name, qty))
        if len(self._entries) > self.max_banners:
            self._entries = self._entries[-self.max_banners:]
        totals: dict[str, int] = {}
        names: dict[str, str] = {}
        order: list[str] = []
        for _ts, cid, name, count in self._entries:
            if cid not in totals:
                order.append(cid)
                totals[cid] = 0
            totals[cid] += count
            names[cid] = name
        latest_cid = event.canonical_id
        other_items = tuple(
            (names[cid], totals[cid]) for cid in order if cid != latest_cid
        )
        other_items_with_ids = tuple(
            (cid, names[cid], totals[cid]) for cid in order if cid != latest_cid
        )
        self._last_summary = GatherBurstSummary(
            latest_canonical_id=latest_cid,
            latest_name=names[latest_cid],
            latest_count=totals[latest_cid],
            other_items=other_items,
            other_items_with_ids=other_items_with_ids,
        )
        return self._last_summary

    def upgrade_latest_quantity(self, canonical_id: str, delta: int) -> GatherBurstSummary | None:
        """Apply an in-place quantity delta when a stationary gather banner reveals ``×N``."""
        if delta <= 0 or not self._entries:
            return self._last_summary
        ts, cid, name, old_qty = self._entries[-1]
        if cid != canonical_id:
            return self._last_summary
        self._entries[-1] = (ts, cid, name, old_qty + int(delta))
        totals: dict[str, int] = {}
        names: dict[str, str] = {}
        order: list[str] = []
        for _ts, e_cid, e_name, count in self._entries:
            if e_cid not in totals:
                order.append(e_cid)
                totals[e_cid] = 0
            totals[e_cid] += count
            names[e_cid] = e_name
        other_items = tuple((names[c], totals[c]) for c in order if c != cid)
        other_items_with_ids = tuple((c, names[c], totals[c]) for c in order if c != cid)
        self._last_summary = GatherBurstSummary(
            latest_canonical_id=cid,
            latest_name=names[cid],
            latest_count=totals[cid],
            other_items=other_items,
            other_items_with_ids=other_items_with_ids,
        )
        return self._last_summary

    def replace_latest_event(self, old_canonical_id: str, new_event: ActivityEvent) -> GatherBurstSummary | None:
        """Replace the latest burst entry in-place after a prefix-refinement swap."""
        if not self._entries:
            return None
        ts, cid, _name, old_qty = self._entries[-1]
        if cid != old_canonical_id:
            return self._last_summary
        if not new_event.verified_local or new_event.event_type not in GATHER_EVENT_TYPES:
            self._entries.pop()
            if not self._entries:
                self._last_summary = None
                return None
            self.clear()
            return None
        qty = new_event.quantity if new_event.quantity is not None and new_event.quantity > 0 else old_qty
        self._entries[-1] = (ts, new_event.canonical_id, new_event.name, qty)
        totals: dict[str, int] = {}
        names: dict[str, str] = {}
        order: list[str] = []
        for _ts, e_cid, e_name, count in self._entries:
            if e_cid not in totals:
                order.append(e_cid)
                totals[e_cid] = 0
            totals[e_cid] += count
            names[e_cid] = e_name
        latest_cid = new_event.canonical_id
        other_items = tuple((names[c], totals[c]) for c in order if c != latest_cid)
        other_items_with_ids = tuple((c, names[c], totals[c]) for c in order if c != latest_cid)
        self._last_summary = GatherBurstSummary(
            latest_canonical_id=latest_cid,
            latest_name=names[latest_cid],
            latest_count=totals[latest_cid],
            other_items=other_items,
            other_items_with_ids=other_items_with_ids,
        )
        return self._last_summary

    def current(self, canonical_id: str | None = None) -> GatherBurstSummary | None:
        if self._last_summary is None:
            return None
        if canonical_id is not None and self._last_summary.latest_canonical_id != canonical_id:
            return None
        return self._last_summary

    def clear(self) -> None:
        self._entries.clear()
        self._last_summary = None


@dataclass(frozen=True, slots=True)
class ActivityRenderSlot:
    """One active Activity Overlay banner slot produced from the durable outbox."""

    batch_id: str
    event_ids: tuple[str, ...]
    outbox_seqs: tuple[int, ...]
    display_event: ActivityEvent
    burst_summary: GatherBurstSummary | None
    render_mode: str
    rendered_at: float
    total_quantity: int


class ActivityRenderQueue:
    """Ledger-first FIFO consumer for Activity Overlay banners.

    - Consumes committed events strictly in FIFO outbox order without deduping
      duplicate items (every distinct ``event_id`` is rendered or folded into a
      ``GatherBurstSummary`` with its exact quantity preserved).
    - Enforces ``max_concurrent_banners`` by keeping excess events pending in
      the durable outbox instead of dropping them.
    - Never triggers OCR, never reads game memory, and never sends input.
    """

    def __init__(
        self,
        *,
        burst_tracker: GatherBurstTracker | None = None,
        max_concurrent_banners: int = 1,
        min_slot_duration_s: float = 0.0,
    ) -> None:
        if max_concurrent_banners < 1:
            raise ValueError("max_concurrent_banners must be at least 1")
        if min_slot_duration_s < 0:
            raise ValueError("min_slot_duration_s must be non-negative")
        self.burst_tracker = burst_tracker if burst_tracker is not None else GatherBurstTracker(window_seconds=2.5)
        self.max_concurrent_banners = int(max_concurrent_banners)
        self.min_slot_duration_s = float(min_slot_duration_s)
        self._active_slots: list[ActivityRenderSlot] = []
        self._batch_seq = 0
        self._last_burst_occurred_at: datetime | None = None

    @property
    def active_slots(self) -> tuple[ActivityRenderSlot, ...]:
        return tuple(self._active_slots)

    def _within_burst_window(self, prev_at: datetime | None, next_at: datetime) -> bool:
        if prev_at is None:
            return True
        delta = (next_at - prev_at).total_seconds()
        return -self.burst_tracker.window_seconds <= delta <= self.burst_tracker.window_seconds

    def retire_elapsed(self, now: float) -> list[ActivityRenderSlot]:
        if not self._active_slots:
            return []
        retired: list[ActivityRenderSlot] = []
        remaining: list[ActivityRenderSlot] = []
        for slot in self._active_slots:
            if (now - slot.rendered_at) >= self.min_slot_duration_s:
                retired.append(slot)
            else:
                remaining.append(slot)
        self._active_slots = remaining
        return retired

    def release_slot(self, batch_id: str) -> bool:
        for idx, slot in enumerate(self._active_slots):
            if slot.batch_id == batch_id:
                del self._active_slots[idx]
                return True
        return False

    def can_drain(self, pending: Sequence[Any], now: float) -> bool:
        if not pending:
            return False
        if len(self._active_slots) < self.max_concurrent_banners:
            return True
        if any((now - slot.rendered_at) >= self.min_slot_duration_s for slot in self._active_slots):
            return True
        head = pending[0]
        head_event = getattr(head, "event", None)
        if (
            self._active_slots
            and isinstance(head_event, ActivityEvent)
            and head_event.event_type in GATHER_EVENT_TYPES
            and self._active_slots[-1].display_event.event_type in GATHER_EVENT_TYPES
            and self._within_burst_window(self._last_burst_occurred_at, head_event.occurred_at)
        ):
            return True
        return False

    def _next_batch_id(self, first_seq: int, last_seq: int) -> str:
        self._batch_seq += 1
        return f"render-{self._batch_seq}:{first_seq}-{last_seq}"

    def _collect_gather_batch(self, pending: Sequence[Any], start_idx: int) -> int:
        end_idx = start_idx + 1
        first_at = pending[start_idx].event.occurred_at
        while end_idx < len(pending):
            cand = pending[end_idx].event
            if not cand.verified_local or cand.event_type not in GATHER_EVENT_TYPES:
                break
            if not self._within_burst_window(first_at, cand.occurred_at):
                break
            end_idx += 1
        return end_idx

    def _build_gather_slot(
        self,
        batch: Sequence[Any],
        now: float,
        *,
        continue_existing_burst: bool,
    ) -> ActivityRenderSlot:
        first_event = batch[0].event
        if not continue_existing_burst:
            self.burst_tracker.clear()
        summary: GatherBurstSummary | None = None
        total_qty = 0
        for entry in batch:
            ev = entry.event
            qty = ev.quantity if (ev.quantity is not None and ev.quantity > 0) else 1
            total_qty += qty
            summary = self.burst_tracker.record(ev, now)
            self._last_burst_occurred_at = ev.occurred_at
        last_event = batch[-1].event
        is_merged = (
            len(batch) > 1
            or continue_existing_burst
            or (
                summary is not None
                and (
                    bool(summary.other_items)
                    or summary.latest_count > (first_event.quantity if first_event.quantity else 1)
                )
            )
        )
        return ActivityRenderSlot(
            batch_id=self._next_batch_id(int(batch[0].seq), int(batch[-1].seq)),
            event_ids=tuple(str(entry.event_id) for entry in batch),
            outbox_seqs=tuple(int(entry.seq) for entry in batch),
            display_event=last_event,
            burst_summary=summary,
            render_mode="burst_summary" if is_merged else "banner",
            rendered_at=now,
            total_quantity=total_qty,
        )

    def drain_next(self, pending: Sequence[Any], now: float) -> list[ActivityRenderSlot]:
        """Drain up to ``max_concurrent_banners`` FIFO slots from ``pending`` without dropping."""
        if not pending:
            return []
        self.retire_elapsed(now)
        produced: list[ActivityRenderSlot] = []
        idx = 0

        # If all banner slots are full but the active card is an ongoing gather
        # burst and the FIFO head continues that same burst window, update the
        # active burst slot in place while keeping concurrency <= max_concurrent_banners.
        if (
            len(self._active_slots) >= self.max_concurrent_banners
            and self._active_slots
            and pending[0].event.verified_local
            and pending[0].event.event_type in GATHER_EVENT_TYPES
            and self._active_slots[-1].display_event.event_type in GATHER_EVENT_TYPES
            and self._within_burst_window(self._last_burst_occurred_at, pending[0].event.occurred_at)
        ):
            end_idx = self._collect_gather_batch(pending, 0)
            slot = self._build_gather_slot(pending[0:end_idx], now, continue_existing_burst=True)
            self._active_slots[-1] = slot
            produced.append(slot)
            return produced

        while idx < len(pending) and len(self._active_slots) < self.max_concurrent_banners:
            entry = pending[idx]
            ev = entry.event
            if not ev.verified_local:
                idx += 1
                continue
            if ev.event_type in GATHER_EVENT_TYPES:
                continue_burst = (
                    self._last_burst_occurred_at is not None
                    and self._within_burst_window(self._last_burst_occurred_at, ev.occurred_at)
                    and self.burst_tracker.current() is not None
                )
                end_idx = self._collect_gather_batch(pending, idx)
                slot = self._build_gather_slot(
                    pending[idx:end_idx], now, continue_existing_burst=continue_burst,
                )
                self._active_slots.append(slot)
                produced.append(slot)
                idx = end_idx
            else:
                self.burst_tracker.clear()
                self._last_burst_occurred_at = None
                qty = ev.quantity if (ev.quantity is not None and ev.quantity > 0) else 1
                slot = ActivityRenderSlot(
                    batch_id=self._next_batch_id(int(entry.seq), int(entry.seq)),
                    event_ids=(str(entry.event_id),),
                    outbox_seqs=(int(entry.seq),),
                    display_event=ev,
                    burst_summary=None,
                    render_mode="banner",
                    rendered_at=now,
                    total_quantity=qty,
                )
                self._active_slots.append(slot)
                produced.append(slot)
                idx += 1
        return produced

    def reset(self) -> None:
        self._active_slots.clear()
        self._last_burst_occurred_at = None
        self.burst_tracker.clear()
