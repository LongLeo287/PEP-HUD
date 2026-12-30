# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""UID-scoped, server-reset-aware Daily & Weekly Checklist data model and SQLite store.

Strictly portable inside ``<data_dir>/daily-checklist.sqlite3`` (separate from
the read-only game catalog).  Supports all 4 official Petit Planet server clocks
(``asia``, ``tw_hk_mo``, ``europe``, ``america``), the independent HoYoLAB
``00:00 UTC+8`` check-in clock, Greenmarket ``12:00 / 20:00`` price-shift clock,
``Monday 06:00`` weekly rollover, per-UID Neighbor roster & 7 verified daily
mini-games, up to 20 custom user tasks per UID, and post-completion grace-timer
metadata for the native Win32/PIL Checklist Daily Overlay.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Mapping
import uuid
from zoneinfo import ZoneInfo

from .activity import (
    DEFAULT_SERVER_REGION,
    SERVER_DAILY_RESET_HOUR,
    SERVER_REGION_SPECS,
    SUPPORTED_SERVER_REGIONS,
    normalize_server_region,
)
from .app_paths import resolve_data_dir
from .i18n import DEFAULT_LANGUAGE, normalize_language, t as i18n_t


DAILY_CHECKLIST_DB_NAME = "daily-checklist.sqlite3"
DEFAULT_UID_KEY = "default"
MAX_CUSTOM_TASKS_PER_UID = 20
PRE_RESET_ALERT_WINDOW_SECONDS = 300

CHECKLIST_STAGES: tuple[str, ...] = ("phone", "planet", "neighbors", "extra", "weekly")
RESET_CYCLES: tuple[str, ...] = (
    "daily_06",
    "daily_greenmarket",
    "daily_hoyolab_00_utc8",
    "weekly_mon_06",
    "monthly_06",
    "custom_manual",
)
TASK_KINDS: tuple[str, ...] = ("checkbox", "counter", "multi_slot", "neighbor")

_UTC_PLUS_8 = timezone(timedelta(hours=8), "UTC+08:00")
_HOYOLAB_TZ = ZoneInfo("Etc/GMT-8")


def _utc_now(now_utc: datetime | None = None) -> datetime:
    if now_utc is None:
        return datetime.now(timezone.utc)
    if now_utc.tzinfo is None or now_utc.utcoffset() is None:
        raise ValueError("now_utc must be timezone-aware")
    return now_utc.astimezone(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _parse_iso_utc(value: str | None) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def normalize_uid_key(uid: str | None) -> str:
    """Normalize a player UID into a safe non-empty partition key (default ``'default'``)."""
    raw = str(uid or "").strip()
    return raw if raw else DEFAULT_UID_KEY


def server_timezone_for_region(server_region: str | None = DEFAULT_SERVER_REGION) -> timezone:
    """Return the fixed UTC-offset timezone for one of the 4 official Petit Planet servers."""
    region = normalize_server_region(server_region)
    tz_label, offset_hours, _reset_hour = SERVER_REGION_SPECS[region]
    return timezone(timedelta(hours=offset_hours), tz_label)


def current_daily_period_key(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> str:
    """Return ``YYYY-MM-DD`` for the current ``06:00`` server-time day."""
    now = _utc_now(now_utc)
    server_tz = server_timezone_for_region(server_region)
    local = now.astimezone(server_tz)
    if local.hour < SERVER_DAILY_RESET_HOUR:
        return (local.date() - timedelta(days=1)).isoformat()
    return local.date().isoformat()


def current_weekly_period_key(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> str:
    """Return ``YYYY-Www`` anchored to ``Monday 06:00`` server time."""
    now = _utc_now(now_utc)
    server_tz = server_timezone_for_region(server_region)
    local = now.astimezone(server_tz)
    shifted = local - timedelta(hours=SERVER_DAILY_RESET_HOUR)
    iso = shifted.date().isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def current_monthly_period_key(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> str:
    """Return ``YYYY-MM`` anchored to the 1st of the month at ``06:00`` server time."""
    return current_daily_period_key(server_region, now_utc)[:7]


def current_hoyolab_period_key(now_utc: datetime | None = None) -> str:
    """Return ``YYYY-MM-DD`` for HoYoLAB check-in (always resets at ``00:00 UTC+8``)."""
    now = _utc_now(now_utc)
    return now.astimezone(_HOYOLAB_TZ).date().isoformat()


def current_greenmarket_slot(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> str:
    """Return active Greenmarket price slot (``morning`` | ``slot_12`` | ``slot_20``)."""
    now = _utc_now(now_utc)
    local = now.astimezone(server_timezone_for_region(server_region))
    if 12 <= local.hour < 20:
        return "slot_12"
    if local.hour >= 20 or local.hour < SERVER_DAILY_RESET_HOUR:
        return "slot_20"
    return "morning"


def period_key_for_cycle(
    reset_cycle: str,
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> str:
    """Resolve the active period key for a given ``reset_cycle``."""
    if reset_cycle == "daily_hoyolab_00_utc8":
        return f"hoyolab:{current_hoyolab_period_key(now_utc)}"
    if reset_cycle == "weekly_mon_06":
        return f"weekly:{current_weekly_period_key(server_region, now_utc)}"
    if reset_cycle == "monthly_06":
        return f"monthly:{current_monthly_period_key(server_region, now_utc)}"
    if reset_cycle == "custom_manual":
        return "manual"
    return f"daily:{current_daily_period_key(server_region, now_utc)}"


def seconds_until_daily_reset(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> int:
    """Return exact whole seconds until the next ``06:00`` server daily reset."""
    now = _utc_now(now_utc)
    server_tz = server_timezone_for_region(server_region)
    local = now.astimezone(server_tz)
    next_reset = local.replace(hour=SERVER_DAILY_RESET_HOUR, minute=0, second=0, microsecond=0)
    if local >= next_reset:
        next_reset += timedelta(days=1)
    return max(0, int((next_reset - local).total_seconds()))


def seconds_until_greenmarket_shift(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> int:
    """Return exact whole seconds until the next Greenmarket ``12:00`` or ``20:00`` price shift."""
    now = _utc_now(now_utc)
    server_tz = server_timezone_for_region(server_region)
    local = now.astimezone(server_tz)
    candidates = [
        local.replace(hour=12, minute=0, second=0, microsecond=0),
        local.replace(hour=20, minute=0, second=0, microsecond=0),
        (local + timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0),
    ]
    nxt = next(dt for dt in candidates if dt > local)
    return max(0, int((nxt - local).total_seconds()))


def seconds_until_weekly_reset(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
) -> int:
    """Return exact whole seconds until the next ``Monday 06:00`` server weekly reset."""
    now = _utc_now(now_utc)
    server_tz = server_timezone_for_region(server_region)
    local = now.astimezone(server_tz)
    days_ahead = (0 - local.weekday()) % 7
    candidate = (local + timedelta(days=days_ahead)).replace(
        hour=SERVER_DAILY_RESET_HOUR, minute=0, second=0, microsecond=0,
    )
    if candidate <= local:
        candidate += timedelta(days=7)
    return max(0, int((candidate - local).total_seconds()))


def seconds_until_hoyolab_reset(now_utc: datetime | None = None) -> int:
    """Return exact whole seconds until ``00:00 UTC+8`` HoYoLAB daily reset."""
    now = _utc_now(now_utc)
    local = now.astimezone(_HOYOLAB_TZ)
    nxt = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(0, int((nxt - local).total_seconds()))


def format_countdown_hms(seconds: int | float) -> str:
    """Format countdown seconds cleanly as ``Xd HH:MM`` (>=24h) or ``HH:MM:SS``."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours:02d}:{mins:02d}"
    return f"{hours:02d}:{mins:02d}:{secs:02d}"


def format_countdown_mmss(seconds: int | float) -> str:
    """Format short countdown seconds as ``MM:SS`` (e.g. ``04:59`` -> ``00:01``)."""
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    return f"{mins:02d}:{secs:02d}"


def format_reset_countdown_friendly(seconds: int | float, locale: str = DEFAULT_LANGUAGE) -> str:
    """Format daily reset countdown as friendly localized hours/minutes (e.g. ``Ngày mới sau 16 giờ 40 phút``)."""
    lang = normalize_language(locale)
    total_mins = max(1, (max(0, int(seconds)) + 59) // 60)
    hours, mins = divmod(total_mins, 60)
    if hours > 0:
        return i18n_t("checklist.reset_in_hm", lang, hours=hours, mins=mins)
    return i18n_t("checklist.reset_in_m", lang, mins=mins)


def local_daily_reset_hhmm(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
    local_tz: Any = None,
) -> str:
    """Return the user's local ``HH:MM`` clock equivalent to the server's ``06:00`` daily reset."""
    now = _utc_now(now_utc)
    server_tz = server_timezone_for_region(server_region)
    server_now = now.astimezone(server_tz)
    next_reset = server_now.replace(hour=SERVER_DAILY_RESET_HOUR, minute=0, second=0, microsecond=0)
    if server_now >= next_reset:
        next_reset += timedelta(days=1)
    target_tz = local_tz if local_tz is not None else datetime.now().astimezone().tzinfo
    if target_tz is None:
        target_tz = timezone.utc
    return next_reset.astimezone(target_tz).strftime("%H:%M")


def format_checklist_header_status(
    seconds_to_daily_reset: int | float,
    server_region: str | None = DEFAULT_SERVER_REGION,
    locale: str = DEFAULT_LANGUAGE,
    *,
    now_utc: datetime | None = None,
    local_tz: Any = None,
) -> str:
    """Format the Checklist header reset subtitle using the user's local reset ``HH:MM`` clock."""
    lang = normalize_language(locale)
    secs = max(0, int(seconds_to_daily_reset))
    total_mins = (secs + 59) // 60
    hours = total_mins // 60
    mins = total_mins % 60
    local_time = local_daily_reset_hhmm(server_region, now_utc=now_utc, local_tz=local_tz)
    if hours > 0:
        return i18n_t("checklist.header_status_hm", lang, time=local_time, hours=hours, mins=mins)
    return i18n_t("checklist.header_status_m", lang, time=local_time, mins=mins)


def local_greenmarket_shift_hhmms(
    server_region: str | None = DEFAULT_SERVER_REGION,
    now_utc: datetime | None = None,
    local_tz: Any = None,
) -> tuple[str, str]:
    """Return the user's local ``HH:MM`` clocks equivalent to Greenmarket ``12:00`` & ``20:00`` server time."""
    now = _utc_now(now_utc)
    server_tz = server_timezone_for_region(server_region)
    server_now = now.astimezone(server_tz)
    target_tz = local_tz if local_tz is not None else datetime.now().astimezone().tzinfo
    if target_tz is None:
        target_tz = timezone.utc
    t1 = server_now.replace(hour=12, minute=0, second=0, microsecond=0).astimezone(target_tz).strftime("%H:%M")
    t2 = server_now.replace(hour=20, minute=0, second=0, microsecond=0).astimezone(target_tz).strftime("%H:%M")
    return t1, t2


def format_task_slot_label(
    task_id: str,
    slot: str,
    server_region: str | None = DEFAULT_SERVER_REGION,
    *,
    now_utc: datetime | None = None,
    local_tz: Any = None,
) -> str:
    """Return the localized display label for a multi-slot task button."""
    if task_id == "planet_greenmarket" and slot in ("12:00", "20:00"):
        t1, t2 = local_greenmarket_shift_hhmms(server_region, now_utc=now_utc, local_tz=local_tz)
        return t1 if slot == "12:00" else t2
    return str(slot)


HOYOLAB_LANG_MAP: dict[str, str] = {
    "vi": "vi-vn",
    "en": "en-us",
    "zh-CN": "zh-cn",
    "zh-TW": "zh-tw",
    "ja": "ja-jp",
    "ko": "ko-kr",
    "th": "th-th",
    "id": "id-id",
    "de": "de-de",
    "es": "es-es",
    "fr": "fr-fr",
    "it": "it-it",
    "pt": "pt-pt",
    "ru": "ru-ru",
    "tr": "tr-tr",
}


def build_hoyolab_checkin_url(app_lang: str = DEFAULT_LANGUAGE, is_dark: bool = True) -> str:
    """Build the official Petit Planet HoYoLAB Daily Check-In URL localized to app language and theme."""
    lang_code = normalize_language(app_lang)
    hyl_lang = HOYOLAB_LANG_MAP.get(lang_code, "en-us")
    bbs_theme = "dark" if is_dark else "light"
    return (
        "https://act.hoyolab.com/planet/mx-community/signin/index.html"
        f"?hyl_presentation_style=fullscreen&hyl_auth_required=true"
        f"&lang={hyl_lang}&bbs_theme={bbs_theme}&bbs_theme_device=1"
        "#/pages/index?act_id=e202611201450041&biz=planet"
    )


def local_hoyolab_reset_hhmm(now_utc: datetime | None = None) -> str:
    """Return the user's local ``HH:MM`` clock equivalent to ``00:00 UTC+8`` (e.g. ``23:00`` in UTC+7)."""
    now = _utc_now(now_utc)
    hoyo_midnight = now.astimezone(_HOYOLAB_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    local_dt = hoyo_midnight.astimezone()
    return f"{local_dt.hour:02d}:{local_dt.minute:02d}"


@dataclass(frozen=True, slots=True)
class ChecklistTaskSpec:
    """Immutable definition for one verified built-in Petit Planet checklist task."""

    task_id: str
    stage: str
    kind: str
    target: int
    reset_cycle: str
    default_enabled: bool
    show_on_overlay: bool
    sort_order: int
    custom_target_editable: bool = False
    i18n_key: str = ""
    slots: tuple[str, ...] = ()
    hint_i18n_key: str = ""


@dataclass(frozen=True, slots=True)
class NeighborSpec:
    """Immutable definition for one verified Petit Planet Neighbor."""

    neighbor_id: str
    name: str
    default_active: bool
    sort_order: int
    game_i18n_key: str | None = None
    game_target: int = 0
    bond_lv: int | None = None
    default_pin_game: bool = False
    birthday_md: tuple[int, int] | None = None
    npc_id: int | None = None
    portrait_icon: str | None = None


BUILTIN_CHECKLIST_TASKS: tuple[ChecklistTaskSpec, ...] = (
    ChecklistTaskSpec(
        "phone_star_anchors", "phone", "checkbox", 1, "daily_06",
        True, True, 10, False, "checklist.task.phone_star_anchors",
        hint_i18n_key="checklist.hint.phone_star_anchors",
    ),
    ChecklistTaskSpec(
        "phone_daily_footprints", "phone", "checkbox", 1, "daily_06",
        True, True, 20, False, "checklist.task.phone_daily_footprints",
        hint_i18n_key="checklist.hint.phone_daily_footprints",
    ),
    ChecklistTaskSpec(
        "phone_event_rewards", "phone", "checkbox", 1, "daily_06",
        True, True, 30, False, "checklist.task.phone_event_rewards",
        hint_i18n_key="checklist.hint.phone_event_rewards",
    ),
    ChecklistTaskSpec(
        "phone_stardash", "phone", "counter", 3, "daily_06",
        True, True, 40, True, "checklist.task.phone_stardash",
        hint_i18n_key="checklist.hint.phone_stardash",
    ),
    ChecklistTaskSpec(
        "phone_hoyolab", "phone", "checkbox", 1, "daily_hoyolab_00_utc8",
        True, False, 50, False, "checklist.task.phone_hoyolab",
        hint_i18n_key="checklist.hint.phone_hoyolab",
    ),
    ChecklistTaskSpec(
        "phone_mailbox", "phone", "checkbox", 1, "daily_06",
        False, False, 60, False, "checklist.task.phone_mailbox",
        hint_i18n_key="checklist.hint.phone_mailbox",
    ),
    ChecklistTaskSpec(
        "phone_vip_card", "phone", "checkbox", 1, "daily_06",
        False, False, 70, False, "checklist.task.phone_vip_card",
        hint_i18n_key="checklist.hint.phone_vip_card",
    ),
    ChecklistTaskSpec(
        "phone_omnidex_rewards", "phone", "checkbox", 1, "daily_06",
        False, False, 80, False, "checklist.task.phone_omnidex_rewards",
        hint_i18n_key="checklist.hint.phone_omnidex_rewards",
    ),
    ChecklistTaskSpec(
        "planet_water_crops", "planet", "checkbox", 1, "daily_06",
        True, True, 110, False, "checklist.task.planet_water_crops",
        hint_i18n_key="checklist.hint.planet_water_crops",
    ),
    ChecklistTaskSpec(
        "planet_wood_rocks", "planet", "checkbox", 1, "daily_06",
        True, True, 120, False, "checklist.task.planet_wood_rocks",
        hint_i18n_key="checklist.hint.planet_wood_rocks",
    ),
    ChecklistTaskSpec(
        "planet_stars", "planet", "checkbox", 1, "daily_06",
        True, True, 130, False, "checklist.task.planet_stars",
        hint_i18n_key="checklist.hint.planet_stars",
    ),
    ChecklistTaskSpec(
        "planet_snowmen", "planet", "checkbox", 1, "daily_06",
        True, False, 140, False, "checklist.task.planet_snowmen",
        hint_i18n_key="checklist.hint.planet_snowmen",
    ),
    ChecklistTaskSpec(
        "planet_greenmarket", "planet", "multi_slot", 2, "daily_greenmarket",
        False, False, 150, False, "checklist.task.planet_greenmarket",
        slots=("12:00", "20:00"),
        hint_i18n_key="checklist.hint.planet_greenmarket",
    ),
    ChecklistTaskSpec(
        "planet_glenns_goods", "planet", "checkbox", 1, "daily_06",
        False, False, 160, False, "checklist.task.planet_glenns_goods",
        hint_i18n_key="checklist.hint.planet_glenns_goods",
    ),
    ChecklistTaskSpec(
        "planet_luca_arbor", "planet", "checkbox", 1, "daily_06",
        False, False, 170, False, "checklist.task.planet_luca_arbor",
        hint_i18n_key="checklist.hint.planet_luca_arbor",
    ),
    ChecklistTaskSpec(
        "planet_composter", "planet", "checkbox", 1, "daily_06",
        False, False, 180, False, "checklist.task.planet_composter",
        hint_i18n_key="checklist.hint.planet_composter",
    ),
    ChecklistTaskSpec(
        "weekly_host_meals", "neighbors", "counter", 2, "weekly_mon_06",
        True, False, 210, True, "checklist.task.weekly_host_meals",
        hint_i18n_key="checklist.hint.weekly_host_meals",
    ),
    ChecklistTaskSpec(
        "time_starsea_voyage", "extra", "checkbox", 1, "daily_06",
        True, False, 310, False, "checklist.task.time_starsea_voyage",
        hint_i18n_key="checklist.hint.time_starsea_voyage",
    ),
    ChecklistTaskSpec(
        "time_bazaar_jellies", "extra", "checkbox", 1, "daily_06",
        True, False, 320, False, "checklist.task.time_bazaar_jellies",
        hint_i18n_key="checklist.hint.time_bazaar_jellies",
    ),
    ChecklistTaskSpec(
        "time_cook_proficiency", "extra", "checkbox", 1, "daily_06",
        True, False, 330, False, "checklist.task.time_cook_proficiency",
        hint_i18n_key="checklist.hint.time_cook_proficiency",
    ),
    ChecklistTaskSpec(
        "time_gallery_quiz", "extra", "checkbox", 1, "daily_06",
        True, False, 340, False, "checklist.task.time_gallery_quiz",
        hint_i18n_key="checklist.hint.time_gallery_quiz",
    ),
    ChecklistTaskSpec(
        "time_box_hexia", "extra", "counter", 3, "daily_06",
        True, False, 350, True, "checklist.task.time_box_hexia",
        hint_i18n_key="checklist.hint.time_box_hexia",
    ),
    ChecklistTaskSpec(
        "time_box_taffeh", "extra", "counter", 3, "daily_06",
        True, False, 360, True, "checklist.task.time_box_taffeh",
        hint_i18n_key="checklist.hint.time_box_taffeh",
    ),
    ChecklistTaskSpec(
        "extra_buy_other_planet", "extra", "counter", 5, "daily_06",
        False, False, 370, True, "checklist.task.extra_buy_other_planet",
        hint_i18n_key="checklist.hint.extra_buy_other_planet",
    ),
    ChecklistTaskSpec(
        "extra_hat_wheel", "extra", "checkbox", 1, "daily_06",
        True, False, 380, False, "checklist.task.extra_hat_wheel",
        hint_i18n_key="checklist.hint.extra_hat_wheel",
    ),
    ChecklistTaskSpec(
        "extra_gift_starlights", "extra", "counter", 3, "daily_06",
        True, False, 390, True, "checklist.task.extra_gift_starlights",
        hint_i18n_key="checklist.hint.extra_gift_starlights",
    ),
    ChecklistTaskSpec(
        "extra_star_notes", "extra", "counter", 3, "daily_06",
        True, False, 400, True, "checklist.task.extra_star_notes",
        hint_i18n_key="checklist.hint.extra_star_notes",
    ),
    ChecklistTaskSpec(
        "extra_nimue_spellbubble_monthly", "extra", "counter", 2, "monthly_06",
        True, False, 405, False, "checklist.task.extra_nimue_spellbubble_monthly",
        hint_i18n_key="checklist.hint.extra_nimue_spellbubble_monthly",
    ),
    ChecklistTaskSpec(
        "periodic_gallery_donate", "extra", "checkbox", 1, "weekly_mon_06",
        False, False, 410, False, "checklist.task.periodic_gallery_donate",
        hint_i18n_key="checklist.hint.periodic_gallery_donate",
    ),
)

BUILTIN_TASKS_BY_ID: Mapping[str, ChecklistTaskSpec] = {spec.task_id: spec for spec in BUILTIN_CHECKLIST_TASKS}

BUILTIN_NEIGHBORS: tuple[NeighborSpec, ...] = (
    NeighborSpec("isaki", "Isaki", True, 10, "checklist.nb_game.beetle", 1, 8, False, npc_id=1009, portrait_icon="assets/icons/neighbors/1009.webp"),
    NeighborSpec("manna", "Manna", True, 20, "checklist.nb_game.wing", 1, 6, False, npc_id=11, portrait_icon="assets/icons/neighbors/11.webp"),
    NeighborSpec("dorjelang", "Dorjelang", True, 30, "checklist.nb_game.hat", 1, 2, False, npc_id=1011, portrait_icon="assets/icons/neighbors/1011.webp"),
    NeighborSpec("msafiri", "Msafiri", True, 40, "checklist.nb_game.exped", 1, 5, False, npc_id=1013, portrait_icon="assets/icons/neighbors/1013.webp"),
    NeighborSpec("harpeno", "Harpeno", True, 50, "checklist.nb_game.traffic", 1, 6, False, npc_id=1017, portrait_icon="assets/icons/neighbors/1017.webp"),
    NeighborSpec("medowlyn", "Medowlyn", True, 60, "checklist.nb_game.plush", 1, 2, False, npc_id=12, portrait_icon="assets/icons/neighbors/12.webp"),
    NeighborSpec("rebella", "Rebella", True, 70, "checklist.nb_game.stones", 1, 4, True, npc_id=1008, portrait_icon="assets/icons/neighbors/1008.webp"),
    NeighborSpec("yunguo", "Yunguo", True, 80, npc_id=1010, portrait_icon="assets/icons/neighbors/1010.webp"),
    NeighborSpec("heyu", "Heyu", True, 90, npc_id=1019, portrait_icon="assets/icons/neighbors/1019.webp"),
    NeighborSpec("tika", "Tika", True, 100, npc_id=1018, portrait_icon="assets/icons/neighbors/1018.webp"),
    NeighborSpec("nerina", "Nerina", True, 110, npc_id=1015, portrait_icon="assets/icons/neighbors/1015.webp"),
    NeighborSpec("frostia", "Frostia", False, 120, npc_id=1005, portrait_icon="assets/icons/neighbors/1005.webp"),
    NeighborSpec("elsasani", "Elsasani", False, 130, npc_id=5, portrait_icon="assets/icons/neighbors/5.webp"),
    NeighborSpec("glenn", "Glenn", False, 140, npc_id=3, portrait_icon="assets/icons/neighbors/3.webp"),
    NeighborSpec("mobai", "Mobai", False, 150, npc_id=1007, portrait_icon="assets/icons/neighbors/1007.webp"),
    NeighborSpec("mors", "Mors", False, 160, npc_id=7, portrait_icon="assets/icons/neighbors/7.webp"),
    NeighborSpec("trixie", "Trixie", False, 170, npc_id=16, portrait_icon="assets/icons/neighbors/16.webp"),
)

BUILTIN_NEIGHBORS_BY_ID: Mapping[str, NeighborSpec] = {nb.neighbor_id: nb for nb in BUILTIN_NEIGHBORS}


@dataclass(frozen=True, slots=True)
class ChecklistTaskView:
    """Resolved task state for one UID & current reset period."""

    task_id: str
    title: str
    stage: str
    kind: str
    target: int
    count: int
    completed: bool
    completed_at: str | None
    reset_cycle: str
    period_key: str
    enabled: bool
    show_on_overlay: bool
    sort_order: int
    custom_target_editable: bool
    is_custom: bool
    slots: tuple[str, ...] = ()
    slots_done: tuple[str, ...] = ()
    hint: str = ""


@dataclass(frozen=True, slots=True)
class ChecklistNeighborView:
    """Resolved Neighbor social & daily mini-game state for one UID & current day."""

    neighbor_id: str
    name: str
    active: bool
    sort_order: int
    talked: bool
    given: bool
    game_title: str | None
    game_target: int
    game_count: int
    game_completed: bool
    game_completed_at: str | None
    bond_lv: int | None
    show_game_on_overlay: bool
    birthday_md: str | None = None
    birthday_today: bool = False
    birthday_soon: bool = False
    game_enabled: bool = True
    npc_id: int | None = None
    portrait_icon: str | None = None


@dataclass(frozen=True, slots=True)
class ChecklistOverlayItem:
    """One renderable row on the native Win32/PIL Checklist Daily Overlay."""

    item_key: str
    title: str
    stage: str
    kind: str
    count: int
    target: int
    completed: bool
    completed_at: str | None
    fading: bool
    grace_remaining_s: float
    reset_cycle: str = "daily_06"


@dataclass(frozen=True, slots=True)
class ChecklistSummary:
    """Overall daily progress and live reset countdown telemetry."""

    completed_count: int
    total_count: int
    overlay_remaining_count: int
    overlay_total_count: int
    daily_period_key: str
    weekly_period_key: str
    hoyolab_period_key: str
    seconds_to_daily_reset: int
    seconds_to_greenmarket: int
    seconds_to_weekly_reset: int
    seconds_to_hoyolab_reset: int
    server_region: str


def default_checklist_db_path(data_dir: Path | None = None) -> Path:
    base = Path(data_dir).expanduser().resolve() if data_dir is not None else resolve_data_dir(create=True)
    return base / DAILY_CHECKLIST_DB_NAME


_CATALOG_BDAY_CACHE: dict[tuple[str, int, int], dict[str, tuple[int, int]]] = {}


def load_catalog_neighbor_birthdays(data_dir: Path | None = None) -> dict[str, tuple[int, int]]:
    """Load verified ``neighbor_key -> (birth_month, birth_day)`` from active ``catalog.sqlite3``.

    Uses ``resolve_active_catalog_path(data_dir)`` so OTA catalog updates
    automatically update birthdays without restarting PEP HUD.  Fails open
    to an empty dict if an older catalog lacks ``neighbor_profiles``.
    """
    try:
        from .database import resolve_active_catalog_path

        cat_path = resolve_active_catalog_path(data_dir)
        st = cat_path.stat()
        cache_key = (str(cat_path), int(st.st_mtime_ns), int(st.st_size))
        cached = _CATALOG_BDAY_CACHE.get(cache_key)
        if cached is not None:
            return cached
        conn = sqlite3.connect(cat_path.as_uri() + "?mode=ro", uri=True, timeout=2.0)
        try:
            has_tbl = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='neighbor_profiles' LIMIT 1"
            ).fetchone()
            if not has_tbl:
                result: dict[str, tuple[int, int]] = {}
            else:
                result = {
                    str(r[0]).casefold(): (int(r[1]), int(r[2]))
                    for r in conn.execute(
                        "SELECT neighbor_key, birth_month, birth_day FROM neighbor_profiles "
                        "WHERE birth_month IS NOT NULL AND birth_day IS NOT NULL"
                    )
                }
        finally:
            conn.close()
        _CATALOG_BDAY_CACHE.clear()
        _CATALOG_BDAY_CACHE[cache_key] = result
        return result
    except Exception:
        return {}


class DailyChecklistStore:
    """Thread-safe, WAL-enabled SQLite store for per-UID Daily & Weekly Checklists."""

    def __init__(self, path: str | Path | None = None, *, data_dir: Path | None = None) -> None:
        if path is not None:
            self.path = Path(path).expanduser().resolve()
        else:
            self.path = default_checklist_db_path(data_dir)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self, *, init_wal: bool = False):
        conn = sqlite3.connect(str(self.path), timeout=5.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            if init_wal:
                conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
            if conn.in_transaction:
                conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect(init_wal=True) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS checklist_task_config (
                    uid_key TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    enabled INTEGER NOT NULL,
                    show_on_overlay INTEGER NOT NULL,
                    target INTEGER NOT NULL,
                    sort_order INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid_key, task_id)
                );
                CREATE TABLE IF NOT EXISTS checklist_task_progress (
                    uid_key TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    period_key TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    completed INTEGER NOT NULL DEFAULT 0,
                    completed_at TEXT,
                    slots_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid_key, task_id, period_key)
                );
                CREATE TABLE IF NOT EXISTS checklist_custom_tasks (
                    uid_key TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT 'weekly',
                    kind TEXT NOT NULL DEFAULT 'checkbox',
                    target INTEGER NOT NULL DEFAULT 1,
                    reset_cycle TEXT NOT NULL DEFAULT 'daily_06',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    show_on_overlay INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL DEFAULT 600,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid_key, task_id)
                );
                CREATE TABLE IF NOT EXISTS checklist_neighbors (
                    uid_key TEXT NOT NULL,
                    neighbor_id TEXT NOT NULL,
                    active INTEGER NOT NULL,
                    show_game_on_overlay INTEGER NOT NULL DEFAULT 0,
                    game_enabled INTEGER NOT NULL DEFAULT 1,
                    sort_order INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid_key, neighbor_id)
                );
                CREATE TABLE IF NOT EXISTS checklist_neighbor_progress (
                    uid_key TEXT NOT NULL,
                    neighbor_id TEXT NOT NULL,
                    period_key TEXT NOT NULL,
                    talked INTEGER NOT NULL DEFAULT 0,
                    given INTEGER NOT NULL DEFAULT 0,
                    game_count INTEGER NOT NULL DEFAULT 0,
                    game_completed_at TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid_key, neighbor_id, period_key)
                );
                CREATE TABLE IF NOT EXISTS checklist_meta (
                    uid_key TEXT NOT NULL,
                    meta_key TEXT NOT NULL,
                    meta_value TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid_key, meta_key)
                );
                """
            )
            nb_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(checklist_neighbors)")}
            if "game_enabled" not in nb_cols:
                conn.execute(
                    "ALTER TABLE checklist_neighbors ADD COLUMN game_enabled INTEGER NOT NULL DEFAULT 1"
                )
            conn.execute(
                "UPDATE checklist_task_config SET target=1 WHERE task_id IN ('phone_star_anchors', 'planet_snowmen') AND target != 1"
            )
            conn.execute(
                "UPDATE checklist_task_config SET target=2 WHERE task_id='extra_nimue_spellbubble_monthly' AND target != 2"
            )
            conn.execute(
                "UPDATE checklist_neighbor_progress SET game_count=1, game_completed_at=COALESCE(game_completed_at, updated_at) WHERE neighbor_id='rebella' AND (game_count > 1 OR (game_count = 1 AND game_completed_at IS NULL))"
            )

    def revision_signature(self) -> tuple[int, int, int, int] | None:
        """O(1) ``stat()`` signature across DB + WAL for zero-overhead live Overlay sync."""
        try:
            st = self.path.stat()
            wal = self.path.with_name(self.path.name + "-wal")
            if wal.is_file():
                wst = wal.stat()
                return (int(st.st_mtime_ns), int(st.st_size), int(wst.st_mtime_ns), int(wst.st_size))
            return (int(st.st_mtime_ns), int(st.st_size), 0, 0)
        except OSError:
            return None

    def get_meta(self, uid_key: str | None, key: str, default: str | None = None) -> str | None:
        uid = normalize_uid_key(uid_key)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT meta_value FROM checklist_meta WHERE uid_key=? AND meta_key=?",
                (uid, str(key)),
            ).fetchone()
            return str(row["meta_value"]) if row is not None else default

    def set_meta(self, uid_key: str | None, key: str, value: str, *, now_utc: datetime | None = None) -> None:
        uid = normalize_uid_key(uid_key)
        stamp = _iso_utc(_utc_now(now_utc))
        with self._lock, self._connect() as conn:
            conn.execute(
                """INSERT INTO checklist_meta (uid_key, meta_key, meta_value, updated_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(uid_key, meta_key) DO UPDATE
                   SET meta_value=excluded.meta_value, updated_at=excluded.updated_at""",
                (uid, str(key), str(value), stamp),
            )

    def list_tasks(
        self,
        uid_key: str | None = None,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
        locale: str = DEFAULT_LANGUAGE,
        include_disabled: bool = True,
    ) -> list[ChecklistTaskView]:
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        lang = normalize_language(locale)
        region = normalize_server_region(server_region)

        with self._lock, self._connect() as conn:
            cfg_rows = {
                str(r["task_id"]): dict(r)
                for r in conn.execute(
                    "SELECT * FROM checklist_task_config WHERE uid_key=?", (uid,),
                )
            }
            custom_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM checklist_custom_tasks WHERE uid_key=? ORDER BY sort_order, created_at",
                    (uid,),
                )
            ]
            prog_rows: dict[tuple[str, str], dict[str, Any]] = {
                (str(r["task_id"]), str(r["period_key"])): dict(r)
                for r in conn.execute(
                    "SELECT * FROM checklist_task_progress WHERE uid_key=?", (uid,),
                )
            }

        views: list[ChecklistTaskView] = []
        for spec in BUILTIN_CHECKLIST_TASKS:
            cfg = cfg_rows.get(spec.task_id)
            enabled = bool(cfg["enabled"]) if cfg is not None else spec.default_enabled
            if not include_disabled and not enabled:
                continue
            show_ov = bool(cfg["show_on_overlay"]) if cfg is not None else spec.show_on_overlay
            target = 1 if spec.kind == "checkbox" else (max(1, int(cfg["target"])) if cfg is not None else spec.target)
            sort_order = int(cfg["sort_order"]) if cfg is not None else spec.sort_order
            pkey = period_key_for_cycle(spec.reset_cycle, region, now)
            prog = prog_rows.get((spec.task_id, pkey))
            count = min(target, max(0, int(prog["count"]))) if prog is not None else 0
            completed = bool(prog["completed"]) if prog is not None else False
            if count >= target and target > 0:
                completed = True
            completed_at = str(prog["completed_at"]) if (prog is not None and prog["completed_at"] and completed) else None
            slots_done: tuple[str, ...] = ()
            if spec.slots and prog is not None:
                try:
                    raw_slots = json.loads(str(prog["slots_json"] or "[]"))
                    if isinstance(raw_slots, list):
                        slots_done = tuple(str(s) for s in raw_slots if str(s) in spec.slots)
                except ValueError:
                    slots_done = ()
            title = i18n_t(spec.i18n_key, lang)
            hint = ""
            if spec.hint_i18n_key:
                if spec.task_id == "phone_hoyolab":
                    hint = i18n_t(spec.hint_i18n_key, lang, time=local_hoyolab_reset_hhmm(now))
                elif spec.task_id == "planet_greenmarket":
                    gm_t1, gm_t2 = local_greenmarket_shift_hhmms(region, now_utc=now)
                    hint = i18n_t(spec.hint_i18n_key, lang, t1=gm_t1, t2=gm_t2)
                else:
                    hint = i18n_t(spec.hint_i18n_key, lang)
            views.append(
                ChecklistTaskView(
                    task_id=spec.task_id,
                    title=title,
                    stage=spec.stage,
                    kind=spec.kind,
                    target=target,
                    count=count,
                    completed=completed,
                    completed_at=completed_at,
                    reset_cycle=spec.reset_cycle,
                    period_key=pkey,
                    enabled=enabled,
                    show_on_overlay=show_ov,
                    sort_order=sort_order,
                    custom_target_editable=spec.custom_target_editable,
                    is_custom=False,
                    slots=spec.slots,
                    slots_done=slots_done,
                    hint=hint,
                )
            )

        for crow in custom_rows:
            enabled = bool(crow["enabled"])
            if not include_disabled and not enabled:
                continue
            tid = str(crow["task_id"])
            reset_cycle = str(crow["reset_cycle"] or "daily_06")
            if reset_cycle not in RESET_CYCLES:
                reset_cycle = "daily_06"
            kind = str(crow["kind"] or "checkbox")
            if kind not in ("checkbox", "counter"):
                kind = "checkbox"
            target = max(1, int(crow["target"] or 1)) if kind == "counter" else 1
            pkey = period_key_for_cycle(reset_cycle, region, now)
            prog = prog_rows.get((tid, pkey))
            count = min(target, max(0, int(prog["count"]))) if prog is not None else 0
            completed = bool(prog["completed"]) if prog is not None else False
            if count >= target and target > 0:
                completed = True
            completed_at = str(prog["completed_at"]) if (prog is not None and prog["completed_at"] and completed) else None
            views.append(
                ChecklistTaskView(
                    task_id=tid,
                    title=str(crow["title"]),
                    stage=str(crow["stage"] or "weekly"),
                    kind=kind,
                    target=target,
                    count=count,
                    completed=completed,
                    completed_at=completed_at,
                    reset_cycle=reset_cycle,
                    period_key=pkey,
                    enabled=enabled,
                    show_on_overlay=bool(crow["show_on_overlay"]),
                    sort_order=int(crow["sort_order"] or 600),
                    custom_target_editable=True,
                    is_custom=True,
                )
            )

        views.sort(key=lambda item: (item.sort_order, item.task_id))
        return views

    def set_task_config(
        self,
        uid_key: str | None,
        task_id: str,
        *,
        enabled: bool | None = None,
        show_on_overlay: bool | None = None,
        target: int | None = None,
        sort_order: int | None = None,
        now_utc: datetime | None = None,
    ) -> None:
        uid = normalize_uid_key(uid_key)
        stamp = _iso_utc(_utc_now(now_utc))
        with self._lock, self._connect() as conn:
            if task_id in BUILTIN_TASKS_BY_ID:
                spec = BUILTIN_TASKS_BY_ID[task_id]
                cur = conn.execute(
                    "SELECT * FROM checklist_task_config WHERE uid_key=? AND task_id=?",
                    (uid, task_id),
                ).fetchone()
                cur_en = bool(cur["enabled"]) if cur is not None else spec.default_enabled
                cur_ov = bool(cur["show_on_overlay"]) if cur is not None else spec.show_on_overlay
                cur_tgt = int(cur["target"]) if cur is not None else spec.target
                cur_ord = int(cur["sort_order"]) if cur is not None else spec.sort_order
                new_en = cur_en if enabled is None else bool(enabled)
                new_ov = cur_ov if show_on_overlay is None else bool(show_on_overlay)
                new_tgt = 1 if spec.kind == "checkbox" else (max(1, min(999, int(target))) if target is not None else cur_tgt)
                new_ord = int(sort_order) if sort_order is not None else cur_ord
                conn.execute(
                    """INSERT INTO checklist_task_config
                       (uid_key, task_id, enabled, show_on_overlay, target, sort_order, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(uid_key, task_id) DO UPDATE SET
                       enabled=excluded.enabled,
                       show_on_overlay=excluded.show_on_overlay,
                       target=excluded.target,
                       sort_order=excluded.sort_order,
                       updated_at=excluded.updated_at""",
                    (uid, task_id, int(new_en), int(new_ov), new_tgt, new_ord, stamp),
                )
            else:
                cur = conn.execute(
                    "SELECT * FROM checklist_custom_tasks WHERE uid_key=? AND task_id=?",
                    (uid, task_id),
                ).fetchone()
                if cur is None:
                    raise KeyError(f"unknown checklist task_id: {task_id!r}")
                new_en = bool(cur["enabled"]) if enabled is None else bool(enabled)
                new_ov = bool(cur["show_on_overlay"]) if show_on_overlay is None else bool(show_on_overlay)
                new_tgt = max(1, min(999, int(target))) if target is not None else int(cur["target"])
                new_ord = int(sort_order) if sort_order is not None else int(cur["sort_order"])
                conn.execute(
                    """UPDATE checklist_custom_tasks
                       SET enabled=?, show_on_overlay=?, target=?, sort_order=?, updated_at=?
                       WHERE uid_key=? AND task_id=?""",
                    (int(new_en), int(new_ov), new_tgt, new_ord, stamp, uid, task_id),
                )

    def _resolve_task_meta(
        self,
        conn: sqlite3.Connection,
        uid: str,
        task_id: str,
    ) -> tuple[str, int, str, tuple[str, ...]]:
        """Return ``(kind, target, reset_cycle, slots)`` for a built-in or custom task."""
        if task_id in BUILTIN_TASKS_BY_ID:
            spec = BUILTIN_TASKS_BY_ID[task_id]
            cfg = conn.execute(
                "SELECT target FROM checklist_task_config WHERE uid_key=? AND task_id=?",
                (uid, task_id),
            ).fetchone()
            target = 1 if spec.kind == "checkbox" else (max(1, int(cfg["target"])) if cfg is not None else spec.target)
            return spec.kind, target, spec.reset_cycle, spec.slots
        crow = conn.execute(
            "SELECT kind, target, reset_cycle FROM checklist_custom_tasks WHERE uid_key=? AND task_id=?",
            (uid, task_id),
        ).fetchone()
        if crow is None:
            raise KeyError(f"unknown checklist task_id: {task_id!r}")
        kind = str(crow["kind"] or "checkbox")
        target = max(1, int(crow["target"] or 1)) if kind == "counter" else 1
        return kind, target, str(crow["reset_cycle"] or "daily_06"), ()

    def set_task_progress(
        self,
        uid_key: str | None,
        task_id: str,
        *,
        count: int | None = None,
        completed: bool | None = None,
        slots_done: tuple[str, ...] | list[str] | None = None,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> tuple[int, bool, str | None]:
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        stamp = _iso_utc(now)
        region = normalize_server_region(server_region)

        with self._lock, self._connect() as conn:
            kind, target, reset_cycle, spec_slots = self._resolve_task_meta(conn, uid, task_id)
            pkey = period_key_for_cycle(reset_cycle, region, now)
            cur = conn.execute(
                "SELECT * FROM checklist_task_progress WHERE uid_key=? AND task_id=? AND period_key=?",
                (uid, task_id, pkey),
            ).fetchone()
            cur_count = int(cur["count"]) if cur is not None else 0
            cur_comp = bool(cur["completed"]) if cur is not None else False
            cur_comp_at = str(cur["completed_at"]) if (cur is not None and cur["completed_at"]) else None
            cur_slots: list[str] = []
            if cur is not None:
                try:
                    parsed = json.loads(str(cur["slots_json"] or "[]"))
                    if isinstance(parsed, list):
                        cur_slots = [str(s) for s in parsed if str(s) in spec_slots]
                except ValueError:
                    cur_slots = []

            if slots_done is not None and spec_slots:
                new_slots = [str(s) for s in slots_done if str(s) in spec_slots]
                new_count = min(target, len(new_slots))
                new_comp = new_count >= target
            else:
                new_slots = cur_slots
                if count is not None:
                    new_count = max(0, min(target, int(count)))
                    new_comp = (new_count >= target) if completed is None else bool(completed)
                elif completed is not None:
                    new_comp = bool(completed)
                    new_count = target if new_comp else 0
                    if spec_slots:
                        new_slots = list(spec_slots) if new_comp else []
                else:
                    new_count = cur_count
                    new_comp = cur_comp

            if new_comp:
                new_comp_at = cur_comp_at if (cur_comp and cur_comp_at) else stamp
            else:
                new_comp_at = None

            conn.execute(
                """INSERT INTO checklist_task_progress
                   (uid_key, task_id, period_key, count, completed, completed_at, slots_json, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(uid_key, task_id, period_key) DO UPDATE SET
                   count=excluded.count,
                   completed=excluded.completed,
                   completed_at=excluded.completed_at,
                   slots_json=excluded.slots_json,
                   updated_at=excluded.updated_at""",
                (
                    uid,
                    task_id,
                    pkey,
                    new_count,
                    int(new_comp),
                    new_comp_at,
                    json.dumps(new_slots, ensure_ascii=False),
                    stamp,
                ),
            )
            return new_count, new_comp, new_comp_at

    def toggle_task(
        self,
        uid_key: str | None,
        task_id: str,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> tuple[int, bool, str | None]:
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        region = normalize_server_region(server_region)
        with self._lock, self._connect() as conn:
            _kind, _target, reset_cycle, _slots = self._resolve_task_meta(conn, uid, task_id)
            pkey = period_key_for_cycle(reset_cycle, region, now)
            cur = conn.execute(
                "SELECT completed FROM checklist_task_progress WHERE uid_key=? AND task_id=? AND period_key=?",
                (uid, task_id, pkey),
            ).fetchone()
            is_done = bool(cur["completed"]) if cur is not None else False
        return self.set_task_progress(
            uid, task_id, completed=not is_done, server_region=region, now_utc=now,
        )

    def step_task(
        self,
        uid_key: str | None,
        task_id: str,
        delta: int,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> tuple[int, bool, str | None]:
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        region = normalize_server_region(server_region)
        with self._lock, self._connect() as conn:
            _kind, target, reset_cycle, spec_slots = self._resolve_task_meta(conn, uid, task_id)
            pkey = period_key_for_cycle(reset_cycle, region, now)
            cur = conn.execute(
                "SELECT count, slots_json FROM checklist_task_progress WHERE uid_key=? AND task_id=? AND period_key=?",
                (uid, task_id, pkey),
            ).fetchone()
            cur_count = int(cur["count"]) if cur is not None else 0
            new_count = max(0, min(target, cur_count + int(delta)))
            if spec_slots:
                new_slots = list(spec_slots[:new_count])
                return self.set_task_progress(
                    uid, task_id, slots_done=new_slots, server_region=region, now_utc=now,
                )
        return self.set_task_progress(
            uid, task_id, count=new_count, server_region=region, now_utc=now,
        )

    def toggle_task_slot(
        self,
        uid_key: str | None,
        task_id: str,
        slot_label: str,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> tuple[int, bool, str | None]:
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        region = normalize_server_region(server_region)
        with self._lock, self._connect() as conn:
            _kind, _target, reset_cycle, spec_slots = self._resolve_task_meta(conn, uid, task_id)
            if slot_label not in spec_slots:
                raise ValueError(f"unknown slot {slot_label!r} for {task_id!r}")
            pkey = period_key_for_cycle(reset_cycle, region, now)
            cur = conn.execute(
                "SELECT slots_json FROM checklist_task_progress WHERE uid_key=? AND task_id=? AND period_key=?",
                (uid, task_id, pkey),
            ).fetchone()
            cur_slots: list[str] = []
            if cur is not None:
                try:
                    raw = json.loads(str(cur["slots_json"] or "[]"))
                    if isinstance(raw, list):
                        cur_slots = [str(s) for s in raw if str(s) in spec_slots]
                except ValueError:
                    cur_slots = []
            if slot_label in cur_slots:
                cur_slots = [s for s in cur_slots if s != slot_label]
            else:
                cur_slots.append(slot_label)
        return self.set_task_progress(
            uid, task_id, slots_done=cur_slots, server_region=region, now_utc=now,
        )

    def add_custom_task(
        self,
        uid_key: str | None,
        title: str,
        *,
        kind: str = "checkbox",
        target: int = 1,
        reset_cycle: str = "daily_06",
        stage: str = "weekly",
        show_on_overlay: bool = True,
        now_utc: datetime | None = None,
    ) -> str:
        uid = normalize_uid_key(uid_key)
        clean_title = " ".join(str(title or "").strip().split())[:80]
        if not clean_title:
            raise ValueError("custom task title must not be empty")
        clean_kind = kind if kind in ("checkbox", "counter") else "checkbox"
        clean_target = max(1, min(999, int(target))) if clean_kind == "counter" else 1
        clean_cycle = reset_cycle if reset_cycle in ("daily_06", "weekly_mon_06", "monthly_06", "custom_manual") else "daily_06"
        clean_stage = stage if stage in ("phone", "planet", "neighbors", "extra", "weekly") else "extra"
        stamp = _iso_utc(_utc_now(now_utc))
        task_id = f"custom_{uuid.uuid4().hex[:10]}"

        with self._lock, self._connect() as conn:
            cnt = int(
                conn.execute(
                    "SELECT COUNT(*) FROM checklist_custom_tasks WHERE uid_key=?", (uid,),
                ).fetchone()[0]
            )
            if cnt >= MAX_CUSTOM_TASKS_PER_UID:
                raise ValueError(f"maximum custom tasks ({MAX_CUSTOM_TASKS_PER_UID}) reached for UID")
            max_ord_row = conn.execute(
                "SELECT MAX(sort_order) FROM checklist_custom_tasks WHERE uid_key=?", (uid,),
            ).fetchone()
            next_ord = int(max_ord_row[0]) + 10 if (max_ord_row and max_ord_row[0] is not None) else 600
            conn.execute(
                """INSERT INTO checklist_custom_tasks
                   (uid_key, task_id, title, stage, kind, target, reset_cycle,
                    enabled, show_on_overlay, sort_order, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                (
                    uid, task_id, clean_title, clean_stage, clean_kind, clean_target,
                    clean_cycle, int(bool(show_on_overlay)), next_ord, stamp, stamp,
                ),
            )
        return task_id

    def update_custom_task(
        self,
        uid_key: str | None,
        task_id: str,
        *,
        title: str | None = None,
        kind: str | None = None,
        target: int | None = None,
        reset_cycle: str | None = None,
        show_on_overlay: bool | None = None,
        now_utc: datetime | None = None,
    ) -> None:
        uid = normalize_uid_key(uid_key)
        stamp = _iso_utc(_utc_now(now_utc))
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "SELECT * FROM checklist_custom_tasks WHERE uid_key=? AND task_id=?",
                (uid, task_id),
            ).fetchone()
            if cur is None:
                raise KeyError(f"unknown custom task_id: {task_id!r}")
            new_title = " ".join(str(title).strip().split())[:80] if title is not None else str(cur["title"])
            if not new_title:
                raise ValueError("custom task title must not be empty")
            new_kind = kind if kind in ("checkbox", "counter") else str(cur["kind"])
            new_target = (
                max(1, min(999, int(target))) if target is not None else int(cur["target"])
            ) if new_kind == "counter" else 1
            new_cycle = (
                reset_cycle if reset_cycle in ("daily_06", "weekly_mon_06", "monthly_06", "custom_manual") else str(cur["reset_cycle"])
            )
            new_ov = bool(cur["show_on_overlay"]) if show_on_overlay is None else bool(show_on_overlay)
            conn.execute(
                """UPDATE checklist_custom_tasks
                   SET title=?, kind=?, target=?, reset_cycle=?, show_on_overlay=?, updated_at=?
                   WHERE uid_key=? AND task_id=?""",
                (new_title, new_kind, new_target, new_cycle, int(new_ov), stamp, uid, task_id),
            )

    def move_task_order(
        self,
        uid_key: str | None,
        task_id: str,
        direction: int,
        *,
        stage: str | None = None,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> bool:
        """Move a task up (``direction < 0``) or down (``direction > 0``) within its stage."""
        step = -1 if int(direction) < 0 else 1
        tasks = self.list_tasks(
            uid_key,
            server_region=server_region,
            now_utc=now_utc,
            include_disabled=True,
        )
        target_task = next((t for t in tasks if t.task_id == task_id), None)
        if target_task is None:
            return False
        stg = stage or target_task.stage
        stage_list = [t for t in tasks if t.stage == stg]
        idx = next((i for i, t in enumerate(stage_list) if t.task_id == task_id), -1)
        swap_idx = idx + step
        if idx < 0 or swap_idx < 0 or swap_idx >= len(stage_list):
            return False
        stage_list[idx], stage_list[swap_idx] = stage_list[swap_idx], stage_list[idx]
        base = {"phone": 10, "planet": 110, "neighbors": 210, "extra": 310, "weekly": 510}.get(stg, 600)
        for pos, item in enumerate(stage_list):
            self.set_task_config(uid_key, item.task_id, sort_order=base + pos * 10, now_utc=now_utc)
        return True

    def delete_custom_task(self, uid_key: str | None, task_id: str) -> bool:
        uid = normalize_uid_key(uid_key)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM checklist_custom_tasks WHERE uid_key=? AND task_id=?",
                (uid, task_id),
            )
            conn.execute(
                "DELETE FROM checklist_task_progress WHERE uid_key=? AND task_id=?",
                (uid, task_id),
            )
            return cur.rowcount > 0

    def list_neighbors(
        self,
        uid_key: str | None = None,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
        locale: str = DEFAULT_LANGUAGE,
        active_only: bool = False,
    ) -> list[ChecklistNeighborView]:
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        lang = normalize_language(locale)
        region = normalize_server_region(server_region)
        pkey = period_key_for_cycle("daily_06", region, now)
        local_date = now.astimezone(server_timezone_for_region(region)).date()

        with self._lock, self._connect() as conn:
            cfg_rows = {
                str(r["neighbor_id"]): dict(r)
                for r in conn.execute("SELECT * FROM checklist_neighbors WHERE uid_key=?", (uid,))
            }
            prog_rows = {
                str(r["neighbor_id"]): dict(r)
                for r in conn.execute(
                    "SELECT * FROM checklist_neighbor_progress WHERE uid_key=? AND period_key=?",
                    (uid, pkey),
                )
            }

        catalog_bdays = load_catalog_neighbor_birthdays(self.path.parent)
        views: list[ChecklistNeighborView] = []
        for spec in BUILTIN_NEIGHBORS:
            cfg = cfg_rows.get(spec.neighbor_id)
            active = bool(cfg["active"]) if cfg is not None else spec.default_active
            if active_only and not active:
                continue
            pin_ov = bool(cfg["show_game_on_overlay"]) if cfg is not None else spec.default_pin_game
            game_en = bool(cfg.get("game_enabled", 1)) if cfg is not None else True
            sort_ord = int(cfg["sort_order"]) if cfg is not None else spec.sort_order
            prog = prog_rows.get(spec.neighbor_id)
            talked = bool(prog["talked"]) if prog is not None else False
            given = bool(prog["given"]) if prog is not None else False
            g_cnt = min(spec.game_target, max(0, int(prog["game_count"]))) if (prog is not None and spec.game_target > 0) else 0
            g_done = spec.game_target > 0 and g_cnt >= spec.game_target
            g_done_at = str(prog["game_completed_at"]) if (prog is not None and prog["game_completed_at"] and g_done) else None
            g_title = i18n_t(spec.game_i18n_key, lang) if spec.game_i18n_key else None

            bday_tuple = spec.birthday_md or catalog_bdays.get(spec.neighbor_id.casefold())
            bday_md_str = f"{bday_tuple[0]:02d}-{bday_tuple[1]:02d}" if bday_tuple is not None else None
            bday_today = False
            bday_soon = False
            if bday_tuple is not None:
                bm, bd = bday_tuple
                try:
                    bday_this_yr = local_date.replace(month=bm, day=bd)
                    delta = (bday_this_yr - local_date).days
                    if delta < 0:
                        bday_next_yr = local_date.replace(year=local_date.year + 1, month=bm, day=bd)
                        delta = (bday_next_yr - local_date).days
                    bday_today = delta == 0
                    bday_soon = 0 < delta <= 7
                except ValueError:
                    pass

            views.append(
                ChecklistNeighborView(
                    neighbor_id=spec.neighbor_id,
                    name=spec.name,
                    active=active,
                    sort_order=sort_ord,
                    talked=talked,
                    given=given,
                    game_title=g_title,
                    game_target=spec.game_target,
                    game_count=g_cnt,
                    game_completed=g_done,
                    game_completed_at=g_done_at,
                    bond_lv=spec.bond_lv,
                    show_game_on_overlay=pin_ov and game_en and spec.game_target > 0,
                    birthday_md=bday_md_str,
                    birthday_today=bday_today,
                    birthday_soon=bday_soon,
                    game_enabled=game_en,
                    npc_id=spec.npc_id,
                    portrait_icon=spec.portrait_icon,
                )
            )
        views.sort(key=lambda item: (item.sort_order, item.neighbor_id))
        return views

    def set_neighbor_config(
        self,
        uid_key: str | None,
        neighbor_id: str,
        *,
        active: bool | None = None,
        show_game_on_overlay: bool | None = None,
        game_enabled: bool | None = None,
        now_utc: datetime | None = None,
    ) -> None:
        if neighbor_id not in BUILTIN_NEIGHBORS_BY_ID:
            raise KeyError(f"unknown neighbor_id: {neighbor_id!r}")
        spec = BUILTIN_NEIGHBORS_BY_ID[neighbor_id]
        uid = normalize_uid_key(uid_key)
        stamp = _iso_utc(_utc_now(now_utc))
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "SELECT * FROM checklist_neighbors WHERE uid_key=? AND neighbor_id=?",
                (uid, neighbor_id),
            ).fetchone()
            cur_act = bool(cur["active"]) if cur is not None else spec.default_active
            cur_pin = bool(cur["show_game_on_overlay"]) if cur is not None else spec.default_pin_game
            cur_gen = bool(cur["game_enabled"]) if (cur is not None and "game_enabled" in cur.keys()) else True
            new_act = cur_act if active is None else bool(active)
            new_pin = cur_pin if show_game_on_overlay is None else bool(show_game_on_overlay)
            new_gen = cur_gen if game_enabled is None else bool(game_enabled)
            conn.execute(
                """INSERT INTO checklist_neighbors
                   (uid_key, neighbor_id, active, show_game_on_overlay, game_enabled, sort_order, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(uid_key, neighbor_id) DO UPDATE SET
                   active=excluded.active,
                   show_game_on_overlay=excluded.show_game_on_overlay,
                   game_enabled=excluded.game_enabled,
                   updated_at=excluded.updated_at""",
                (uid, neighbor_id, int(new_act), int(new_pin), int(new_gen), spec.sort_order, stamp),
            )

    def set_neighbor_progress(
        self,
        uid_key: str | None,
        neighbor_id: str,
        *,
        talked: bool | None = None,
        given: bool | None = None,
        game_count: int | None = None,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> tuple[bool, bool, int, str | None]:
        if neighbor_id not in BUILTIN_NEIGHBORS_BY_ID:
            raise KeyError(f"unknown neighbor_id: {neighbor_id!r}")
        spec = BUILTIN_NEIGHBORS_BY_ID[neighbor_id]
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        stamp = _iso_utc(now)
        pkey = period_key_for_cycle("daily_06", normalize_server_region(server_region), now)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "SELECT * FROM checklist_neighbor_progress WHERE uid_key=? AND neighbor_id=? AND period_key=?",
                (uid, neighbor_id, pkey),
            ).fetchone()
            cur_talk = bool(cur["talked"]) if cur is not None else False
            cur_give = bool(cur["given"]) if cur is not None else False
            cur_gcnt = int(cur["game_count"]) if cur is not None else 0
            cur_gat = str(cur["game_completed_at"]) if (cur is not None and cur["game_completed_at"]) else None
            new_talk = cur_talk if talked is None else bool(talked)
            new_give = cur_give if given is None else bool(given)
            new_gcnt = (
                max(0, min(spec.game_target, int(game_count)))
                if (game_count is not None and spec.game_target > 0)
                else cur_gcnt
            )
            if spec.game_target > 0 and new_gcnt >= spec.game_target:
                new_gat = cur_gat if (cur_gcnt >= spec.game_target and cur_gat) else stamp
            else:
                new_gat = None
            conn.execute(
                """INSERT INTO checklist_neighbor_progress
                   (uid_key, neighbor_id, period_key, talked, given, game_count, game_completed_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(uid_key, neighbor_id, period_key) DO UPDATE SET
                   talked=excluded.talked,
                   given=excluded.given,
                   game_count=excluded.game_count,
                   game_completed_at=excluded.game_completed_at,
                   updated_at=excluded.updated_at""",
                (uid, neighbor_id, pkey, int(new_talk), int(new_give), new_gcnt, new_gat, stamp),
            )
            return new_talk, new_give, new_gcnt, new_gat

    def reset_today(
        self,
        uid_key: str | None,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> None:
        """Reset all completions for the current daily (06:00 + HoYoLAB) period only."""
        uid = normalize_uid_key(uid_key)
        now = _utc_now(now_utc)
        region = normalize_server_region(server_region)
        daily_pk = period_key_for_cycle("daily_06", region, now)
        hoyo_pk = period_key_for_cycle("daily_hoyolab_00_utc8", region, now)
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM checklist_task_progress WHERE uid_key=? AND period_key IN (?, ?)",
                (uid, daily_pk, hoyo_pk),
            )
            conn.execute(
                "DELETE FROM checklist_neighbor_progress WHERE uid_key=? AND period_key=?",
                (uid, daily_pk),
            )

    def build_overlay_items(
        self,
        uid_key: str | None = None,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
        grace_seconds: float = 4.0,
        locale: str = DEFAULT_LANGUAGE,
        include_all_pinned: bool = False,
    ) -> list[ChecklistOverlayItem]:
        """Return ordered overlay items (incomplete OR within post-completion grace window)."""
        now = _utc_now(now_utc)
        grace_s = max(1.0, float(grace_seconds))
        tasks = self.list_tasks(
            uid_key, server_region=server_region, now_utc=now, locale=locale, include_disabled=False,
        )
        neighbors = self.list_neighbors(
            uid_key, server_region=server_region, now_utc=now, locale=locale, active_only=True,
        )

        items: list[ChecklistOverlayItem] = []
        for task in tasks:
            fading = False
            rem_s = 0.0
            if task.completed:
                if include_all_pinned:
                    fading = False
                else:
                    comp_dt = _parse_iso_utc(task.completed_at)
                    if comp_dt is None:
                        continue
                    elapsed = (now - comp_dt).total_seconds()
                    if elapsed >= grace_s:
                        continue
                    fading = True
                    rem_s = max(0.0, grace_s - elapsed)
            items.append(
                ChecklistOverlayItem(
                    item_key=f"task:{task.task_id}",
                    title=task.title,
                    stage=task.stage,
                    kind=task.kind,
                    count=task.count,
                    target=task.target,
                    completed=task.completed,
                    completed_at=task.completed_at,
                    fading=fading,
                    grace_remaining_s=rem_s,
                    reset_cycle=task.reset_cycle,
                )
            )

        for nb in neighbors:
            if not nb.game_enabled or not nb.show_game_on_overlay or not nb.game_title or nb.game_target <= 0:
                continue
            fading = False
            rem_s = 0.0
            if nb.game_completed:
                if include_all_pinned:
                    fading = False
                else:
                    comp_dt = _parse_iso_utc(nb.game_completed_at)
                    if comp_dt is None:
                        continue
                    elapsed = (now - comp_dt).total_seconds()
                    if elapsed >= grace_s:
                        continue
                    fading = True
                    rem_s = max(0.0, grace_s - elapsed)
            items.append(
                ChecklistOverlayItem(
                    item_key=f"nb_game:{nb.neighbor_id}",
                    title=f"{nb.name}: {nb.game_title}",
                    stage="neighbors",
                    kind="counter" if nb.game_target > 1 else "checkbox",
                    count=nb.game_count,
                    target=nb.game_target,
                    completed=nb.game_completed,
                    completed_at=nb.game_completed_at,
                    fading=fading,
                    grace_remaining_s=rem_s,
                    reset_cycle="daily_06",
                )
            )
        return items

    def build_overlay_items_pair(
        self,
        uid_key: str | None = None,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
        grace_seconds: float = 4.0,
        locale: str = DEFAULT_LANGUAGE,
    ) -> tuple[list[ChecklistOverlayItem], list[ChecklistOverlayItem]]:
        now = _utc_now(now_utc)
        grace_s = max(1.0, float(grace_seconds))
        tasks = self.list_tasks(
            uid_key, server_region=server_region, now_utc=now, locale=locale, include_disabled=False,
        )
        neighbors = self.list_neighbors(
            uid_key, server_region=server_region, now_utc=now, locale=locale, active_only=True,
        )
        vis_items: list[ChecklistOverlayItem] = []
        all_pinned: list[ChecklistOverlayItem] = []
        for task in tasks:
            all_pinned.append(
                ChecklistOverlayItem(
                    item_key=f"task:{task.task_id}",
                    title=task.title,
                    stage=task.stage,
                    kind=task.kind,
                    count=task.count,
                    target=task.target,
                    completed=task.completed,
                    completed_at=task.completed_at,
                    fading=False,
                    grace_remaining_s=0.0,
                    reset_cycle=task.reset_cycle,
                )
            )
            fading = False
            rem_s = 0.0
            if task.completed:
                comp_dt = _parse_iso_utc(task.completed_at)
                if comp_dt is None:
                    continue
                elapsed = (now - comp_dt).total_seconds()
                if elapsed >= grace_s:
                    continue
                fading = True
                rem_s = max(0.0, grace_s - elapsed)
            vis_items.append(
                ChecklistOverlayItem(
                    item_key=f"task:{task.task_id}",
                    title=task.title,
                    stage=task.stage,
                    kind=task.kind,
                    count=task.count,
                    target=task.target,
                    completed=task.completed,
                    completed_at=task.completed_at,
                    fading=fading,
                    grace_remaining_s=rem_s,
                    reset_cycle=task.reset_cycle,
                )
            )
        for nb in neighbors:
            if not nb.game_enabled or not nb.show_game_on_overlay or not nb.game_title or nb.game_target <= 0:
                continue
            kind = "counter" if nb.game_target > 1 else "checkbox"
            title = f"{nb.name}: {nb.game_title}"
            all_pinned.append(
                ChecklistOverlayItem(
                    item_key=f"nb_game:{nb.neighbor_id}",
                    title=title,
                    stage="neighbors",
                    kind=kind,
                    count=nb.game_count,
                    target=nb.game_target,
                    completed=nb.game_completed,
                    completed_at=nb.game_completed_at,
                    fading=False,
                    grace_remaining_s=0.0,
                    reset_cycle="daily_06",
                )
            )
            fading = False
            rem_s = 0.0
            if nb.game_completed:
                comp_dt = _parse_iso_utc(nb.game_completed_at)
                if comp_dt is None:
                    continue
                elapsed = (now - comp_dt).total_seconds()
                if elapsed >= grace_s:
                    continue
                fading = True
                rem_s = max(0.0, grace_s - elapsed)
            vis_items.append(
                ChecklistOverlayItem(
                    item_key=f"nb_game:{nb.neighbor_id}",
                    title=title,
                    stage="neighbors",
                    kind=kind,
                    count=nb.game_count,
                    target=nb.game_target,
                    completed=nb.game_completed,
                    completed_at=nb.game_completed_at,
                    fading=fading,
                    grace_remaining_s=rem_s,
                    reset_cycle="daily_06",
                )
            )
        return vis_items, all_pinned

    def overlay_click_item(
        self,
        uid_key: str | None,
        item_key: str,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
    ) -> dict[str, Any]:
        """Handle Alt+Click on one Checklist Overlay row (increment / complete / undo during grace)."""
        now = _utc_now(now_utc)
        region = normalize_server_region(server_region)
        if item_key.startswith("task:"):
            tid = item_key[5:]
            tasks = {
                tk.task_id: tk
                for tk in self.list_tasks(uid_key, server_region=region, now_utc=now, include_disabled=True)
            }
            cur = tasks.get(tid)
            if cur is None:
                return {"changed": False, "item_key": item_key}
            if cur.completed:
                if cur.kind in ("counter", "multi_slot") and cur.target > 1:
                    cnt, comp, comp_at = self.step_task(uid_key, tid, -1, server_region=region, now_utc=now)
                else:
                    cnt, comp, comp_at = self.set_task_progress(
                        uid_key, tid, completed=False, server_region=region, now_utc=now,
                    )
                return {"changed": True, "item_key": item_key, "count": cnt, "completed": comp, "completed_at": comp_at, "undone": True}
            if cur.kind in ("counter", "multi_slot") and cur.target > 1:
                cnt, comp, comp_at = self.step_task(uid_key, tid, 1, server_region=region, now_utc=now)
            else:
                cnt, comp, comp_at = self.set_task_progress(
                    uid_key, tid, completed=True, server_region=region, now_utc=now,
                )
            return {"changed": True, "item_key": item_key, "count": cnt, "completed": comp, "completed_at": comp_at, "undone": False}

        if item_key.startswith("nb_game:"):
            nid = item_key[8:]
            spec = BUILTIN_NEIGHBORS_BY_ID.get(nid)
            if spec is None or spec.game_target <= 0:
                return {"changed": False, "item_key": item_key}
            nbs = {
                nb.neighbor_id: nb
                for nb in self.list_neighbors(uid_key, server_region=region, now_utc=now, active_only=False)
            }
            cur_nb = nbs.get(nid)
            cur_cnt = cur_nb.game_count if cur_nb is not None else 0
            if cur_cnt >= spec.game_target:
                new_cnt = max(0, spec.game_target - 1)
                _t, _g, cnt, gat = self.set_neighbor_progress(
                    uid_key, nid, game_count=new_cnt, server_region=region, now_utc=now,
                )
                return {"changed": True, "item_key": item_key, "count": cnt, "completed": cnt >= spec.game_target, "completed_at": gat, "undone": True}
            new_cnt = min(spec.game_target, cur_cnt + 1)
            _t, _g, cnt, gat = self.set_neighbor_progress(
                uid_key, nid, game_count=new_cnt, server_region=region, now_utc=now,
            )
            return {"changed": True, "item_key": item_key, "count": cnt, "completed": cnt >= spec.game_target, "completed_at": gat, "undone": False}

        return {"changed": False, "item_key": item_key}

    def summary(
        self,
        uid_key: str | None = None,
        *,
        server_region: str | None = DEFAULT_SERVER_REGION,
        now_utc: datetime | None = None,
        locale: str = DEFAULT_LANGUAGE,
        grace_seconds: float = 4.0,
    ) -> ChecklistSummary:
        now = _utc_now(now_utc)
        region = normalize_server_region(server_region)
        tasks = self.list_tasks(
            uid_key, server_region=region, now_utc=now, locale=locale, include_disabled=False,
        )
        neighbors = self.list_neighbors(
            uid_key, server_region=region, now_utc=now, locale=locale, active_only=True,
        )
        total = len(tasks) + sum(1 for nb in neighbors if nb.game_target > 0 and nb.game_enabled)
        done = sum(1 for tk in tasks if tk.completed) + sum(1 for nb in neighbors if nb.game_target > 0 and nb.game_enabled and nb.game_completed)
        ov_all = self.build_overlay_items(
            uid_key, server_region=region, now_utc=now, grace_seconds=grace_seconds, locale=locale, include_all_pinned=True,
        )
        ov_rem = sum(1 for it in ov_all if not it.completed)
        return ChecklistSummary(
            completed_count=done,
            total_count=total,
            overlay_remaining_count=ov_rem,
            overlay_total_count=len(ov_all),
            daily_period_key=current_daily_period_key(region, now),
            weekly_period_key=current_weekly_period_key(region, now),
            hoyolab_period_key=current_hoyolab_period_key(now),
            seconds_to_daily_reset=seconds_until_daily_reset(region, now),
            seconds_to_greenmarket=seconds_until_greenmarket_shift(region, now),
            seconds_to_weekly_reset=seconds_until_weekly_reset(region, now),
            seconds_to_hoyolab_reset=seconds_until_hoyolab_reset(now),
            server_region=region,
        )


__all__ = [
    "BUILTIN_CHECKLIST_TASKS",
    "BUILTIN_NEIGHBORS",
    "BUILTIN_NEIGHBORS_BY_ID",
    "BUILTIN_TASKS_BY_ID",
    "CHECKLIST_STAGES",
    "ChecklistNeighborView",
    "ChecklistOverlayItem",
    "ChecklistSummary",
    "ChecklistTaskSpec",
    "ChecklistTaskView",
    "DAILY_CHECKLIST_DB_NAME",
    "DEFAULT_UID_KEY",
    "DailyChecklistStore",
    "HOYOLAB_LANG_MAP",
    "MAX_CUSTOM_TASKS_PER_UID",
    "NeighborSpec",
    "PRE_RESET_ALERT_WINDOW_SECONDS",
    "RESET_CYCLES",
    "SUPPORTED_SERVER_REGIONS",
    "build_hoyolab_checkin_url",
    "current_daily_period_key",
    "current_greenmarket_slot",
    "current_hoyolab_period_key",
    "current_monthly_period_key",
    "current_weekly_period_key",
    "default_checklist_db_path",
    "format_checklist_header_status",
    "format_countdown_hms",
    "format_countdown_mmss",
    "format_reset_countdown_friendly",
    "format_task_slot_label",
    "local_daily_reset_hhmm",
    "local_greenmarket_shift_hhmms",
    "local_hoyolab_reset_hhmm",
    "normalize_uid_key",
    "period_key_for_cycle",
    "seconds_until_daily_reset",
    "seconds_until_greenmarket_shift",
    "seconds_until_hoyolab_reset",
    "seconds_until_weekly_reset",
    "server_timezone_for_region",
]
