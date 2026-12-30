# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Persistent, Vietnamese settings UI for the read-only desktop overlay.

The settings file is deliberately independent from the catalog/session database.
The window in this module is the only interactive surface: the game overlay is
hidden while it is open and is re-created with click-through styles afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Callable

from .app_paths import (
    INSTALLER_SEED_SETTINGS_NAME,
    OVERLAY_SETTINGS_NAME,
    STATUS_BAR_SETTINGS_NAME,
    default_overlay_settings_path,
    default_status_bar_settings_path,
    load_installer_seed_settings,
    preserve_corrupt_json,
)
from .hotkeys import (
    DEFAULT_HOTKEYS_ENABLED,
    default_hotkey_bindings,
    normalize_hotkey_bindings,
)
from .sound import (
    DEFAULT_ORDER_SOUND_ENABLED,
    DEFAULT_ORDER_SOUND_TONE,
    DEFAULT_ORDER_SOUND_VOLUME,
    normalize_order_sound_tone,
    normalize_order_sound_volume,
)
from .checklist_overlay_render import (
    DEFAULT_CHECKLIST_DOCK_MODE,
    DEFAULT_CHECKLIST_FADE_DELAY_SECONDS,
    normalize_checklist_dock_mode,
    normalize_checklist_fade_delay,
)
from .i18n import (
    DEFAULT_EDITION,
    DEFAULT_GAME_LANGUAGE,
    DEFAULT_LANGUAGE,
    normalize_edition,
    normalize_game_language,
    normalize_language,
)
from .ui_theme import SUPPORTED_THEMES, normalize_locale, normalize_theme, resolve_theme


DEFAULT_SETTINGS_PATH = Path(OVERLAY_SETTINGS_NAME)
DEFAULT_STATUS_BAR_SETTINGS_PATH = Path(STATUS_BAR_SETTINGS_NAME)
SETTINGS_SCHEMA_VERSION = 1
MIN_WIDTH, MAX_WIDTH = 160, 1600
MIN_HEIGHT, MAX_HEIGHT = 120, 1200
MIN_OPACITY, MAX_OPACITY = 0.20, 1.0
DEFAULT_OPACITY = 0.80
DEFAULT_PANEL_WIDTH, DEFAULT_PANEL_HEIGHT, DEFAULT_PANEL_MARGIN = 420, 320, 24
DEFAULT_STATUS_BAR_WIDTH, DEFAULT_STATUS_BAR_HEIGHT = 1600, 72
STATUS_GATHER_CATEGORY_KEYS: tuple[str, ...] = (
    "wood", "sap", "ore", "fruit", "flower", "shell", "coral", "mushroom", "weed", "crop",
)
ROW3_AUTO_HIDE_OPTIONS: tuple[int, ...] = (0, 10, 15, 30, 45, 60)
DEFAULT_ROW3_AUTO_HIDE_SECONDS = 0
STATUS_AUTO_HIDE_OPTIONS: tuple[int, ...] = (0, 30, 60, 180, 300, 600)
DEFAULT_STATUS_AUTO_HIDE_SECONDS = 0
MASTER_AUTO_HIDE_OPTIONS: tuple[int, ...] = (15, 30, 60, 180, 300)
DEFAULT_MASTER_AUTO_HIDE_SECONDS = 30
HUD_TRANSITION_MS_OPTIONS: tuple[int, ...] = (0, 150, 250, 400)
DEFAULT_HUD_TRANSITION_MS = 250
ROW2_AUTO_HIDE_OPTIONS: tuple[int, ...] = (10, 20, 30, 60, 180, 300)
DEFAULT_ROW2_AUTO_HIDE_SECONDS = 30
ROW3_AUTO_HIDE_DURATION_OPTIONS: tuple[int, ...] = (10, 20, 30, 60, 180, 300)
DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS = 30
ACTIVITY_AUTO_HIDE_OPTIONS: tuple[int, ...] = (2, 3, 4, 5, 8, 10)
DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS = 4
ORDERS_AUTO_HIDE_OPTIONS: tuple[int, ...] = (15, 30, 60, 180, 300)
DEFAULT_ORDERS_AUTO_HIDE_SECONDS = 30
CHECKLIST_AUTO_HIDE_OPTIONS: tuple[int, ...] = (15, 30, 60, 180, 300)
DEFAULT_CHECKLIST_AUTO_HIDE_SECONDS = 30
SESSION_GOAL_METRICS: tuple[str, ...] = ("creatures", "fish", "coins", "stamina")
DEFAULT_SESSION_GOAL_METRIC = "creatures"
DEFAULT_SESSION_GOAL_TARGET = 100
MIN_SESSION_GOAL_TARGET, MAX_SESSION_GOAL_TARGET = 1, 999_999
FARM_GOAL_CATEGORIES: tuple[str, ...] = ("fish", "shore_creatures", "insects")
DEFAULT_FARM_GOAL_TARGET = 100
FARM_TIMER_SIDES: tuple[str, ...] = ("left", "right")
DEFAULT_FARM_TIMER_SIDE = "left"


def _parse_duration_seconds(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    raw = str(value).strip().casefold()
    if not raw:
        return None
    if raw.endswith("ms"):
        try:
            return int(round(float(raw[:-2].strip())))
        except (TypeError, ValueError):
            return None
    if raw.endswith(("m", "p")) and not raw.endswith("ms"):
        try:
            return int(round(float(raw[:-1].strip()) * 60))
        except (TypeError, ValueError):
            return None
    try:
        return int(float(raw.rstrip("s")))
    except (TypeError, ValueError):
        return None


def _snap_option(parsed: int | None, options: tuple[int, ...], default: int) -> int:
    if parsed is None:
        return default
    if parsed in options:
        return parsed
    return default


def _nearest_positive_option(parsed: int | None, options: tuple[int, ...], default: int) -> int:
    if parsed is None or parsed <= 0:
        return default
    if parsed in options:
        return parsed
    return min(options, key=lambda opt: (abs(opt - parsed), opt))


def normalize_row3_auto_hide_seconds(value: object) -> int:
    """Normalize Row 3 auto-hide delay (supports legacy ``0..60`` and extended ``10..300``)."""
    parsed = _parse_duration_seconds(value)
    if parsed is None:
        return DEFAULT_ROW3_AUTO_HIDE_SECONDS
    if parsed in ROW3_AUTO_HIDE_OPTIONS or parsed in ROW3_AUTO_HIDE_DURATION_OPTIONS:
        return parsed
    return DEFAULT_ROW3_AUTO_HIDE_SECONDS


def normalize_status_auto_hide_seconds(value: object) -> int:
    """Normalize Status Bar idle auto-hide delay to ``0, 15, 30, 60, 180, 300, 600`` seconds."""
    parsed = _parse_duration_seconds(value)
    if parsed is None:
        return DEFAULT_STATUS_AUTO_HIDE_SECONDS
    if parsed in STATUS_AUTO_HIDE_OPTIONS or parsed in MASTER_AUTO_HIDE_OPTIONS:
        return parsed
    return DEFAULT_STATUS_AUTO_HIDE_SECONDS


def normalize_master_auto_hide_seconds(value: object) -> int:
    """Normalize Master Auto-Hide idle timeout to ``15, 30, 60, 180, 300`` seconds."""
    return _nearest_positive_option(
        _parse_duration_seconds(value),
        MASTER_AUTO_HIDE_OPTIONS,
        DEFAULT_MASTER_AUTO_HIDE_SECONDS,
    )


def normalize_hud_transition_ms(value: object) -> int:
    """Normalize HUD hide/show transition duration to ``0, 150, 250, 400`` ms."""
    parsed = _parse_duration_seconds(value)
    if parsed is None:
        return DEFAULT_HUD_TRANSITION_MS
    if parsed in HUD_TRANSITION_MS_OPTIONS:
        return parsed
    return DEFAULT_HUD_TRANSITION_MS


def normalize_row2_auto_hide_seconds(value: object) -> int:
    """Normalize Row 2 per-item auto-hide timeout to ``10, 20, 30, 60, 180, 300`` seconds."""
    return _nearest_positive_option(
        _parse_duration_seconds(value),
        ROW2_AUTO_HIDE_OPTIONS,
        DEFAULT_ROW2_AUTO_HIDE_SECONDS,
    )


def normalize_gather_row_auto_hide_seconds(value: object) -> int:
    """Normalize Row 3 per-item auto-hide timeout to ``10, 20, 30, 60, 180, 300`` seconds."""
    return _nearest_positive_option(
        _parse_duration_seconds(value),
        ROW3_AUTO_HIDE_DURATION_OPTIONS,
        DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS,
    )


def normalize_activity_auto_hide_seconds(value: object) -> int:
    """Normalize Activity Overlay (Noti) auto-hide timeout to ``2, 3, 4, 5, 8, 10`` seconds.

    Migrates the legacy 30s default smoothly to the crisp 4s default.
    """
    parsed = _parse_duration_seconds(value)
    if parsed == 30:
        return DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS
    return _nearest_positive_option(
        parsed,
        ACTIVITY_AUTO_HIDE_OPTIONS,
        DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS,
    )


def normalize_orders_auto_hide_seconds(value: object) -> int:
    """Normalize Orders Overlay auto-hide timeout to ``15, 30, 60, 180, 300`` seconds."""
    return _nearest_positive_option(
        _parse_duration_seconds(value),
        ORDERS_AUTO_HIDE_OPTIONS,
        DEFAULT_ORDERS_AUTO_HIDE_SECONDS,
    )


def normalize_checklist_auto_hide_seconds(value: object) -> int:
    """Normalize Checklist Overlay auto-hide timeout to ``15, 30, 60, 180, 300`` seconds."""
    return _nearest_positive_option(
        _parse_duration_seconds(value),
        CHECKLIST_AUTO_HIDE_OPTIONS,
        DEFAULT_CHECKLIST_AUTO_HIDE_SECONDS,
    )


def effective_master_auto_hide_seconds(settings: "OverlaySettings | None") -> int:
    """Return active Master Auto-Hide seconds (``>0`` when enabled, ``0`` when off)."""
    if settings is None:
        return 0
    if bool(getattr(settings, "master_auto_hide_enabled", False)):
        return normalize_master_auto_hide_seconds(
            getattr(settings, "master_auto_hide_seconds", DEFAULT_MASTER_AUTO_HIDE_SECONDS)
        )
    legacy = normalize_status_auto_hide_seconds(
        getattr(settings, "status_auto_hide_seconds", DEFAULT_STATUS_AUTO_HIDE_SECONDS)
    )
    return legacy if legacy > 0 else 0


def effective_row2_auto_hide_seconds(settings: "OverlaySettings | None") -> int:
    """Return active Row 2 auto-hide timeout honoring Master Auto-Hide precedence."""
    if settings is None:
        return 0
    master_s = effective_master_auto_hide_seconds(settings)
    if master_s > 0:
        return master_s
    if bool(getattr(settings, "row2_auto_hide_enabled", False)):
        return normalize_row2_auto_hide_seconds(
            getattr(settings, "row2_auto_hide_seconds", DEFAULT_ROW2_AUTO_HIDE_SECONDS)
        )
    return 0


def effective_row3_auto_hide_seconds(settings: "OverlaySettings | None") -> int:
    """Return active Row 3 auto-hide timeout honoring Master Auto-Hide precedence."""
    if settings is None:
        return 0
    master_s = effective_master_auto_hide_seconds(settings)
    if master_s > 0:
        return master_s
    if bool(getattr(settings, "row3_auto_hide_enabled", False)):
        return normalize_gather_row_auto_hide_seconds(
            getattr(settings, "gather_row_auto_hide_seconds", DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS)
        )
    legacy = normalize_row3_auto_hide_seconds(
        getattr(settings, "row3_auto_hide_seconds", DEFAULT_ROW3_AUTO_HIDE_SECONDS)
    )
    return legacy if legacy > 0 else 0


def effective_activity_auto_hide_seconds(settings: "OverlaySettings | None") -> int:
    """Return active Activity Overlay (Noti) auto-hide timeout.

    When Master Auto-Hide is ON, cap Noti at ``min(master_s, activity_s)`` so
    transient activity notifications always fade out crisply (default 4s) even
    when Status Bar / Orders use a longer 30s-300s master timer.
    """
    if settings is None:
        return DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS
    act_s = normalize_activity_auto_hide_seconds(
        getattr(settings, "activity_auto_hide_seconds", DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS)
    )
    master_s = effective_master_auto_hide_seconds(settings)
    if master_s > 0:
        return min(master_s, act_s)
    if bool(getattr(settings, "activity_auto_hide_enabled", True)):
        return act_s
    return 0


def effective_orders_auto_hide_seconds(settings: "OverlaySettings | None") -> int:
    """Return active Orders Overlay auto-hide timeout honoring Master Auto-Hide."""
    if settings is None:
        return 0
    master_s = effective_master_auto_hide_seconds(settings)
    if master_s > 0:
        return master_s
    if bool(getattr(settings, "orders_auto_hide_enabled", False)):
        return normalize_orders_auto_hide_seconds(
            getattr(settings, "orders_auto_hide_seconds", DEFAULT_ORDERS_AUTO_HIDE_SECONDS)
        )
    return 0


def effective_checklist_auto_hide_seconds(settings: "OverlaySettings | None") -> int:
    """Return active Checklist Overlay auto-hide timeout honoring Master Auto-Hide."""
    if settings is None:
        return 0
    master_s = effective_master_auto_hide_seconds(settings)
    if master_s > 0:
        return master_s
    if bool(getattr(settings, "checklist_auto_hide_enabled", False)):
        return normalize_checklist_auto_hide_seconds(
            getattr(settings, "checklist_auto_hide_seconds", DEFAULT_CHECKLIST_AUTO_HIDE_SECONDS)
        )
    return 0


def normalize_farm_timer_side(value: object) -> str:
    """Normalize the side position of the vertical 2-icon HUD dock (``'left'`` or ``'right'``)."""
    token = str(value or "").strip().casefold()
    return token if token in FARM_TIMER_SIDES else DEFAULT_FARM_TIMER_SIDE


def normalize_session_goal_metric(value: object) -> str:
    """Normalize persisted or user-selected legacy session goal metric."""
    token = str(value or "").strip().casefold()
    return token if token in SESSION_GOAL_METRICS else DEFAULT_SESSION_GOAL_METRIC


def normalize_session_goal_target(value: object) -> int:
    """Clamp session goal target to a positive integer in ``1..999_999``."""
    parsed = _int_value(value, DEFAULT_SESSION_GOAL_TARGET)
    return max(MIN_SESSION_GOAL_TARGET, min(MAX_SESSION_GOAL_TARGET, parsed))


def normalize_orders_overlay_rel_coord(value: object) -> float | None:
    """Normalize an optional relative Orders Overlay anchor coordinate into ``[0.0, 1.0]``."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(parsed):
        return None
    return max(0.0, min(1.0, parsed))


def reset_orders_overlay_position(settings: "OverlaySettings") -> "OverlaySettings":
    """Return a copy of ``settings`` with Orders Overlay position reset to default anchor."""
    return replace(settings, orders_overlay_rel_x=None, orders_overlay_rel_y=None)


def reset_checklist_overlay_position(settings: "OverlaySettings") -> "OverlaySettings":
    """Return a copy of ``settings`` with Daily Checklist Overlay position reset to default right-edge stack."""
    return replace(
        settings,
        checklist_overlay_dock=DEFAULT_CHECKLIST_DOCK_MODE,
        checklist_overlay_rel_x=None,
        checklist_overlay_rel_y=None,
    )


_FARM_GOAL_CATEGORY_ALIASES: dict[str, str] = {
    "fish": "fish",
    "shore_creatures": "shore_creatures",
    "shellfish": "shore_creatures",
    "sea_creatures": "shore_creatures",
    "shore": "shore_creatures",
    "insects": "insects",
    "insect": "insects",
    "bugs": "insects",
}


def default_farm_goals() -> dict[str, dict[str, int | bool]]:
    """Return a fresh multi-select farm goal map for Fish, Shore Creatures, and Insects."""
    return {
        cat: {"enabled": False, "target": DEFAULT_FARM_GOAL_TARGET}
        for cat in FARM_GOAL_CATEGORIES
    }


def normalize_farm_goals(
    value: object,
    *,
    legacy_enabled: bool = False,
    legacy_metric: str | None = None,
    legacy_target: object = None,
) -> dict[str, dict[str, int | bool]]:
    """Normalize multi-select ``farm_goals`` and migrate legacy single-category config safely."""
    normalized = default_farm_goals()
    if isinstance(value, dict):
        has_cat_keys = any(
            _FARM_GOAL_CATEGORY_ALIASES.get(str(k).strip().casefold()) in normalized
            for k in value.keys()
        )
        if has_cat_keys:
            for raw_key, raw_entry in value.items():
                cat = _FARM_GOAL_CATEGORY_ALIASES.get(str(raw_key).strip().casefold())
                if cat not in normalized:
                    continue
                if isinstance(raw_entry, dict):
                    normalized[cat] = {
                        "enabled": raw_entry.get("enabled", False) is True,
                        "target": normalize_session_goal_target(raw_entry.get("target", DEFAULT_FARM_GOAL_TARGET)),
                    }
                elif isinstance(raw_entry, bool):
                    normalized[cat] = {
                        "enabled": raw_entry,
                        "target": DEFAULT_FARM_GOAL_TARGET,
                    }
                elif isinstance(raw_entry, (int, float)) and raw_entry > 0:
                    normalized[cat] = {
                        "enabled": True,
                        "target": normalize_session_goal_target(raw_entry),
                    }
            return normalized
        if any(k in value for k in ("enabled", "metric", "category", "target")):
            legacy_enabled = value.get("enabled", legacy_enabled) is True
            legacy_metric = str(value.get("category") or value.get("metric") or legacy_metric or "").strip().casefold()
            if "target" in value:
                legacy_target = value.get("target")

    raw_metric = str(legacy_metric or "").strip().casefold()
    clamped_target = normalize_session_goal_target(
        legacy_target if legacy_target is not None else DEFAULT_FARM_GOAL_TARGET
    )
    mapped_cat = _FARM_GOAL_CATEGORY_ALIASES.get(raw_metric)
    if mapped_cat in normalized:
        normalized[mapped_cat] = {
            "enabled": bool(legacy_enabled),
            "target": clamped_target,
        }
    elif raw_metric == "creatures" and legacy_enabled:
        for cat in FARM_GOAL_CATEGORIES:
            normalized[cat] = {
                "enabled": True,
                "target": clamped_target,
            }
    return normalized
STATUS_GATHER_CATEGORY_LABELS_VI: dict[str, str] = {
    "wood": "Gỗ",
    "sap": "Nhựa cây",
    "ore": "Quặng",
    "fruit": "Trái cây",
    "flower": "Hoa",
    "shell": "Vỏ sò",
    "coral": "San hô",
    "mushroom": "Nấm",
    "weed": "Cỏ dại",
    "crop": "Cây trồng",
}


def default_status_gather_categories() -> dict[str, bool]:
    """Return a fresh dict enabling all 10 Status Bar Row 3 gather categories."""
    return {key: True for key in STATUS_GATHER_CATEGORY_KEYS}


def normalize_status_gather_categories(value: object) -> dict[str, bool]:
    """Normalize persisted or caller-supplied per-category Row 3 toggles."""
    normalized = default_status_gather_categories()
    if isinstance(value, dict):
        alias_map = {"coral_branch": "coral"}
        for raw_key, enabled in value.items():
            key = alias_map.get(str(raw_key).strip().casefold(), str(raw_key).strip().casefold())
            if key in normalized:
                normalized[key] = enabled is not False
    return normalized


def safe_overlay_rect(
    screen_width: int,
    screen_height: int,
    *,
    panel_width: int = DEFAULT_PANEL_WIDTH,
    panel_height: int = DEFAULT_PANEL_HEIGHT,
    margin: int = DEFAULT_PANEL_MARGIN,
) -> tuple[int, int, int, int]:
    """Choose a client-relative panel rectangle outside the known HUD lanes."""

    if screen_width <= 0 or screen_height <= 0:
        raise ValueError("screen dimensions must be positive")
    panel_width = min(panel_width, max(160, screen_width - (2 * margin)))
    panel_height = min(panel_height, max(120, screen_height - (2 * margin)))
    reserved = (
        (0, 0, min(360, screen_width // 3), min(160, screen_height // 4)),
        (
            max(0, (screen_width - min(420, screen_width)) // 2),
            0,
            min(420, screen_width),
            min(140, screen_height // 4),
        ),
        (
            0,
            max(0, screen_height - min(220, screen_height)),
            min(620, screen_width // 2),
            min(220, screen_height),
        ),
        (
            max(0, screen_width - min(440, screen_width // 2)),
            max(0, screen_height - min(260, screen_height)),
            min(440, screen_width // 2),
            min(260, screen_height),
        ),
    )

    def overlaps(candidate: tuple[int, int, int, int], region: tuple[int, int, int, int]) -> bool:
        x, y, width, height = candidate
        rx, ry, rwidth, rheight = region
        return x < rx + rwidth and rx < x + width and y < ry + rheight and ry < y + height

    right = max(0, screen_width - panel_width - margin)
    left_of_bottom_hud = max(0, screen_width - min(440, screen_width // 2) - panel_width - margin)
    below_top_hud = min(screen_height - panel_height, min(140, screen_height // 4) + margin)
    candidates = (
        (right, max(0, (screen_height - panel_height) // 2), panel_width, panel_height),
        (right, max(0, screen_height - min(260, screen_height) - panel_height - margin), panel_width, panel_height),
        (left_of_bottom_hud, below_top_hud, panel_width, panel_height),
        (margin, max(0, (screen_height - panel_height) // 2), panel_width, panel_height),
        (margin, max(0, screen_height - min(220, screen_height) - panel_height - margin), panel_width, panel_height),
        (max(0, (screen_width - panel_width) // 2), below_top_hud, panel_width, panel_height),
    )
    return next(
        (candidate for candidate in candidates if not any(overlaps(candidate, region) for region in reserved)),
        candidates[0],
    )


def safe_status_bar_rect(
    screen_width: int,
    screen_height: int,
    *,
    bar_width: int = DEFAULT_STATUS_BAR_WIDTH,
    bar_height: int = DEFAULT_STATUS_BAR_HEIGHT,
    margin: int = DEFAULT_PANEL_MARGIN,
) -> tuple[int, int, int, int]:
    """Choose the empty horizontal bottom lane between the known HUD lanes."""

    if screen_width <= 0 or screen_height <= 0:
        raise ValueError("screen dimensions must be positive")
    left_hud = min(620, round(screen_width * 0.25))
    right_hud = min(440, round(screen_width * 0.18))
    available = max(160, screen_width - left_hud - right_hud - (2 * margin))
    width = min(bar_width, available)
    height = min(bar_height, max(48, screen_height - (2 * margin)))
    x = min(screen_width - width, left_hud + margin)
    y = max(0, screen_height - height - margin)
    return x, y, width, height


def _int_value(value, fallback: int) -> int:
    try:
        if isinstance(value, bool):
            raise ValueError
        return int(round(float(value)))
    except (TypeError, ValueError, OverflowError):
        return fallback


def _float_value(value, fallback: float) -> float:
    try:
        if isinstance(value, bool):
            raise ValueError
        result = float(value)
        return result if math.isfinite(result) else fallback
    except (TypeError, ValueError, OverflowError):
        return fallback


@dataclass(frozen=True, slots=True)
class OverlaySettings:
    """Validated overlay geometry and visibility settings.

    ``x`` and ``y`` are relative to the PetitPlanet client area.  Width and
    height are clamped again for the current client size at render time, so a
    configuration made on a larger screen cannot place the panel off-screen.
    """

    min_height = MIN_HEIGHT
    x: int = 24
    y: int = 24
    width: int = DEFAULT_PANEL_WIDTH
    height: int = DEFAULT_PANEL_HEIGHT
    opacity: float = DEFAULT_OPACITY
    visible: bool = True
    position_mode: str = "safe"
    retention_ms: int | None = None
    theme: str = "system"
    locale: str = DEFAULT_LANGUAGE
    language: str = DEFAULT_LANGUAGE
    game_language: str = DEFAULT_GAME_LANGUAGE
    close_to_tray: bool = True
    start_with_windows: bool = False
    auto_start_overlay_with_game: bool = False
    tracking_uid_override: str | None = None
    auto_check_updates: bool = True
    auto_install_updates: bool = False
    auto_update_lang_packs: bool = True
    exclude_from_capture: bool = False
    streamer_mode: bool = False
    edition: str = DEFAULT_EDITION
    show_status_gather_row: bool = True
    status_gather_categories: dict[str, bool] = field(default_factory=default_status_gather_categories)
    row3_auto_hide_seconds: int = DEFAULT_ROW3_AUTO_HIDE_SECONDS
    status_auto_hide_seconds: int = DEFAULT_STATUS_AUTO_HIDE_SECONDS
    master_auto_hide_enabled: bool = False
    master_auto_hide_seconds: int = DEFAULT_MASTER_AUTO_HIDE_SECONDS
    hud_transition_ms: int = DEFAULT_HUD_TRANSITION_MS
    row1_compact: bool = False
    row1_show_clock: bool = True
    row1_show_playtime: bool = True
    row1_show_stamina: bool = True
    row1_show_coins: bool = True
    row2_enabled: bool = True
    row2_compact: bool = False
    row2_show_fish: bool = True
    row2_show_shore: bool = True
    row2_show_bug: bool = True
    row2_auto_hide_enabled: bool = False
    row2_auto_hide_seconds: int = DEFAULT_ROW2_AUTO_HIDE_SECONDS
    row3_compact: bool = False
    row3_auto_hide_enabled: bool = False
    gather_row_auto_hide_seconds: int = DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS
    activity_overlay_enabled: bool = True
    activity_auto_hide_enabled: bool = True
    activity_auto_hide_seconds: int = DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS
    show_farm_rate_on_status: bool = False
    show_farm_goal_button: bool = False
    farm_dock_hint_seen: bool = False
    farm_timer_side: str = DEFAULT_FARM_TIMER_SIDE
    farm_goals: dict[str, dict[str, int | bool]] = field(default_factory=default_farm_goals)
    session_goal_enabled: bool = False
    session_goal_metric: str = DEFAULT_SESSION_GOAL_METRIC
    session_goal_target: int = DEFAULT_SESSION_GOAL_TARGET
    show_orders_overlay: bool = True
    orders_overlay_compact: bool = False
    orders_auto_hide_enabled: bool = False
    orders_auto_hide_seconds: int = DEFAULT_ORDERS_AUTO_HIDE_SECONDS
    orders_overlay_rel_x: float | None = None
    orders_overlay_rel_y: float | None = None
    show_checklist_overlay: bool = True
    checklist_overlay_compact: bool = False
    checklist_auto_hide_enabled: bool = False
    checklist_auto_hide_seconds: int = DEFAULT_CHECKLIST_AUTO_HIDE_SECONDS
    checklist_overlay_dock: str = DEFAULT_CHECKLIST_DOCK_MODE
    checklist_pre_reset_alert_enabled: bool = True
    checklist_fade_delay_seconds: int = DEFAULT_CHECKLIST_FADE_DELAY_SECONDS
    checklist_overlay_rel_x: float | None = None
    checklist_overlay_rel_y: float | None = None
    order_complete_sound_enabled: bool = DEFAULT_ORDER_SOUND_ENABLED
    order_complete_sound_tone: str = DEFAULT_ORDER_SOUND_TONE
    order_complete_sound_volume: int = DEFAULT_ORDER_SOUND_VOLUME
    hotkeys_enabled: bool = DEFAULT_HOTKEYS_ENABLED
    hotkey_bindings: dict[str, str] = field(default_factory=default_hotkey_bindings)

    @property
    def gather_row_enabled(self) -> bool:
        """Canonical alias for ``show_status_gather_row``."""
        return bool(self.show_status_gather_row)

    @property
    def orders_overlay_enabled(self) -> bool:
        """Canonical alias for ``show_orders_overlay``."""
        return bool(self.show_orders_overlay)

    @property
    def app_language(self) -> str:
        """Canonical display language for ManagerWindow, Status Bar, History, and Activity Overlay."""
        return normalize_language(self.language or self.locale, default=DEFAULT_LANGUAGE)

    def clamped(self, *, screen_width: int | None = None, screen_height: int | None = None) -> "OverlaySettings":
        defaults = type(self)()
        width = max(MIN_WIDTH, min(MAX_WIDTH, _int_value(self.width, defaults.width)))
        height = max(self.min_height, min(MAX_HEIGHT, _int_value(self.height, defaults.height)))
        if screen_width is not None and screen_width > 0:
            width = min(width, max(MIN_WIDTH, screen_width))
        if screen_height is not None and screen_height > 0:
            height = min(height, max(self.min_height, screen_height))
        max_x = max(0, (screen_width - width) if screen_width and screen_width > 0 else MAX_WIDTH)
        max_y = max(0, (screen_height - height) if screen_height and screen_height > 0 else MAX_HEIGHT)
        raw_lang = self.language if (self.language and str(self.language).strip()) else self.locale
        normalized_lang = normalize_language(raw_lang, default=DEFAULT_LANGUAGE)
        normalized_game_lang = normalize_game_language(self.game_language, default=DEFAULT_GAME_LANGUAGE)
        r1_clock = bool(self.row1_show_clock)
        r1_play = bool(self.row1_show_playtime)
        r1_stam = bool(self.row1_show_stamina)
        r1_coins = bool(self.row1_show_coins)
        if not (r1_clock or r1_play or r1_stam or r1_coins):
            r1_clock = True
        return replace(
            self,
            x=max(0, min(max_x, _int_value(self.x, 24))),
            y=max(0, min(max_y, _int_value(self.y, 24))),
            width=width,
            height=height,
            opacity=max(MIN_OPACITY, min(MAX_OPACITY, _float_value(self.opacity, DEFAULT_OPACITY))),
            visible=bool(self.visible),
            position_mode=self.position_mode if self.position_mode in {"safe", "custom"} else "safe",
            retention_ms=None if self.retention_ms is None else max(0, min(86_400_000, _int_value(self.retention_ms, 0))),
            theme=normalize_theme(self.theme),
            locale=normalized_lang,
            language=normalized_lang,
            game_language=normalized_game_lang,
            close_to_tray=bool(self.close_to_tray),
            start_with_windows=bool(self.start_with_windows),
            auto_start_overlay_with_game=bool(self.auto_start_overlay_with_game),
            tracking_uid_override=(
                str(self.tracking_uid_override).strip()
                if isinstance(self.tracking_uid_override, str) and str(self.tracking_uid_override).strip().isdigit()
                and 1 <= len(str(self.tracking_uid_override).strip()) <= 32
                and str(self.tracking_uid_override).strip().strip("0")
                else None
            ),
            auto_check_updates=bool(self.auto_check_updates),
            auto_install_updates=bool(self.auto_install_updates),
            auto_update_lang_packs=bool(self.auto_update_lang_packs),
            exclude_from_capture=bool(self.exclude_from_capture),
            streamer_mode=bool(self.streamer_mode),
            edition=normalize_edition(self.edition, default=DEFAULT_EDITION),
            show_status_gather_row=bool(self.show_status_gather_row),
            status_gather_categories=normalize_status_gather_categories(self.status_gather_categories),
            row3_auto_hide_seconds=normalize_row3_auto_hide_seconds(self.row3_auto_hide_seconds),
            status_auto_hide_seconds=normalize_status_auto_hide_seconds(self.status_auto_hide_seconds),
            master_auto_hide_enabled=bool(self.master_auto_hide_enabled),
            master_auto_hide_seconds=normalize_master_auto_hide_seconds(self.master_auto_hide_seconds),
            hud_transition_ms=normalize_hud_transition_ms(self.hud_transition_ms),
            row1_compact=bool(self.row1_compact),
            row1_show_clock=r1_clock,
            row1_show_playtime=r1_play,
            row1_show_stamina=r1_stam,
            row1_show_coins=r1_coins,
            row2_enabled=bool(self.row2_enabled),
            row2_compact=bool(self.row2_compact),
            row2_show_fish=bool(self.row2_show_fish),
            row2_show_shore=bool(self.row2_show_shore),
            row2_show_bug=bool(self.row2_show_bug),
            row2_auto_hide_enabled=bool(self.row2_auto_hide_enabled),
            row2_auto_hide_seconds=normalize_row2_auto_hide_seconds(self.row2_auto_hide_seconds),
            row3_compact=bool(self.row3_compact),
            row3_auto_hide_enabled=bool(self.row3_auto_hide_enabled),
            gather_row_auto_hide_seconds=normalize_gather_row_auto_hide_seconds(self.gather_row_auto_hide_seconds),
            activity_overlay_enabled=bool(self.activity_overlay_enabled),
            activity_auto_hide_enabled=bool(self.activity_auto_hide_enabled),
            activity_auto_hide_seconds=normalize_activity_auto_hide_seconds(self.activity_auto_hide_seconds),
            show_farm_rate_on_status=bool(self.show_farm_rate_on_status),
            show_farm_goal_button=bool(self.show_farm_goal_button),
            farm_dock_hint_seen=bool(self.farm_dock_hint_seen),
            farm_timer_side=normalize_farm_timer_side(self.farm_timer_side),
            farm_goals=normalize_farm_goals(self.farm_goals),
            session_goal_enabled=bool(self.session_goal_enabled),
            session_goal_metric=normalize_session_goal_metric(self.session_goal_metric),
            session_goal_target=normalize_session_goal_target(self.session_goal_target),
            show_orders_overlay=bool(self.show_orders_overlay),
            orders_overlay_compact=bool(self.orders_overlay_compact),
            orders_auto_hide_enabled=bool(self.orders_auto_hide_enabled),
            orders_auto_hide_seconds=normalize_orders_auto_hide_seconds(self.orders_auto_hide_seconds),
            orders_overlay_rel_x=normalize_orders_overlay_rel_coord(self.orders_overlay_rel_x),
            orders_overlay_rel_y=normalize_orders_overlay_rel_coord(self.orders_overlay_rel_y),
            show_checklist_overlay=bool(self.show_checklist_overlay),
            checklist_overlay_compact=bool(self.checklist_overlay_compact),
            checklist_auto_hide_enabled=bool(self.checklist_auto_hide_enabled),
            checklist_auto_hide_seconds=normalize_checklist_auto_hide_seconds(self.checklist_auto_hide_seconds),
            checklist_overlay_dock=normalize_checklist_dock_mode(self.checklist_overlay_dock),
            checklist_pre_reset_alert_enabled=bool(self.checklist_pre_reset_alert_enabled),
            checklist_fade_delay_seconds=normalize_checklist_fade_delay(self.checklist_fade_delay_seconds),
            checklist_overlay_rel_x=normalize_orders_overlay_rel_coord(self.checklist_overlay_rel_x),
            checklist_overlay_rel_y=normalize_orders_overlay_rel_coord(self.checklist_overlay_rel_y),
            order_complete_sound_enabled=bool(self.order_complete_sound_enabled),
            order_complete_sound_tone=normalize_order_sound_tone(self.order_complete_sound_tone),
            order_complete_sound_volume=normalize_order_sound_volume(self.order_complete_sound_volume),
            hotkeys_enabled=bool(self.hotkeys_enabled),
            hotkey_bindings=normalize_hotkey_bindings(self.hotkey_bindings),
        )

    @classmethod
    def from_mapping(cls, value: object) -> "OverlaySettings":
        if not isinstance(value, dict):
            return cls()
        migrated, _src_ver = migrate_settings_mapping(value)
        return cls._from_migrated_mapping(migrated)

    @classmethod
    def _from_migrated_mapping(cls, value: dict[str, object]) -> "OverlaySettings":
        default = cls()
        raw_lang = value.get("app_language", value.get("language", value.get("locale", default.language)))
        normalized_lang = normalize_language(raw_lang, default=default.language)
        normalized_game_lang = normalize_game_language(value.get("game_language", default.game_language), default=default.game_language)
        legacy_goal_enabled = value.get("session_goal_enabled", default.session_goal_enabled) is True
        legacy_goal_metric = value.get("session_goal_metric", default.session_goal_metric)
        legacy_goal_target = value.get("session_goal_target", default.session_goal_target)
        raw_farm_goals = value.get("farm_goals", value.get("farm_goal"))
        if raw_farm_goals is not None:
            normalized_goals = normalize_farm_goals(
                raw_farm_goals,
                legacy_enabled=legacy_goal_enabled,
                legacy_metric=str(legacy_goal_metric or ""),
                legacy_target=legacy_goal_target,
            )
        else:
            normalized_goals = normalize_farm_goals(
                None,
                legacy_enabled=legacy_goal_enabled,
                legacy_metric=str(legacy_goal_metric or ""),
                legacy_target=legacy_goal_target,
            )
        effective_goal_enabled = legacy_goal_enabled or any(
            bool(entry.get("enabled", False)) for entry in normalized_goals.values()
        )
        raw_legacy_status_hide = normalize_status_auto_hide_seconds(
            value.get("status_auto_hide_seconds", default.status_auto_hide_seconds),
        )
        if "master_auto_hide_enabled" in value:
            master_hide_enabled = value.get("master_auto_hide_enabled") is True
        else:
            master_hide_enabled = raw_legacy_status_hide > 0
        if "master_auto_hide_seconds" in value:
            master_hide_seconds = normalize_master_auto_hide_seconds(value.get("master_auto_hide_seconds"))
        elif raw_legacy_status_hide > 0:
            master_hide_seconds = normalize_master_auto_hide_seconds(raw_legacy_status_hide)
        else:
            master_hide_seconds = DEFAULT_MASTER_AUTO_HIDE_SECONDS

        raw_legacy_r3_hide = normalize_row3_auto_hide_seconds(
            value.get("row3_auto_hide_seconds", default.row3_auto_hide_seconds),
        )
        if "row3_auto_hide_enabled" in value:
            r3_hide_enabled = value.get("row3_auto_hide_enabled") is True
        else:
            r3_hide_enabled = raw_legacy_r3_hide > 0
        if "gather_row_auto_hide_seconds" in value:
            gather_r3_hide_s = normalize_gather_row_auto_hide_seconds(value.get("gather_row_auto_hide_seconds"))
        elif raw_legacy_r3_hide > 0:
            gather_r3_hide_s = normalize_gather_row_auto_hide_seconds(raw_legacy_r3_hide)
        else:
            gather_r3_hide_s = DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS

        raw_show_gather = value.get(
            "show_status_gather_row",
            value.get("gather_row_enabled", default.show_status_gather_row),
        ) is not False
        raw_show_orders = value.get(
            "show_orders_overlay",
            value.get("orders_overlay_enabled", default.show_orders_overlay),
        ) is not False
        raw_visible = value.get("visible", default.visible) is not False
        if "activity_overlay_enabled" in value:
            activity_enabled = value.get("activity_overlay_enabled") is not False
        else:
            activity_enabled = raw_visible

        streamer_flag = value.get("streamer_mode", default.streamer_mode) is True
        raw_hotkeys = value.get("hotkeys")
        if isinstance(raw_hotkeys, dict):
            hk_enabled = raw_hotkeys.get("enabled", default.hotkeys_enabled) is not False
            hk_bindings = normalize_hotkey_bindings(raw_hotkeys.get("bindings"))
        else:
            hk_enabled = value.get("hotkeys_enabled", default.hotkeys_enabled) is not False
            hk_bindings = normalize_hotkey_bindings(value.get("hotkey_bindings"))
        raw_orders_cfg = value.get("orders")
        if isinstance(raw_orders_cfg, dict):
            ord_snd_enabled = raw_orders_cfg.get(
                "complete_sound_enabled",
                value.get("order_complete_sound_enabled", default.order_complete_sound_enabled),
            ) is not False
            ord_snd_tone = normalize_order_sound_tone(
                raw_orders_cfg.get("complete_sound_tone", value.get("order_complete_sound_tone", default.order_complete_sound_tone))
            )
            ord_snd_vol = normalize_order_sound_volume(
                raw_orders_cfg.get("complete_sound_volume", value.get("order_complete_sound_volume", default.order_complete_sound_volume))
            )
        else:
            ord_snd_enabled = value.get("order_complete_sound_enabled", default.order_complete_sound_enabled) is not False
            ord_snd_tone = normalize_order_sound_tone(value.get("order_complete_sound_tone", default.order_complete_sound_tone))
            ord_snd_vol = normalize_order_sound_volume(value.get("order_complete_sound_volume", default.order_complete_sound_volume))
        settings = cls(
            x=_int_value(value.get("x"), default.x),
            y=_int_value(value.get("y"), default.y),
            width=_int_value(value.get("width"), default.width),
            height=_int_value(value.get("height"), default.height),
            opacity=_float_value(value.get("opacity"), default.opacity),
            visible=raw_visible,
            position_mode=value.get("position_mode", "custom"),
            retention_ms=value.get("retention_ms"),
            theme=normalize_theme(value.get("theme", default.theme)),
            locale=normalized_lang,
            language=normalized_lang,
            game_language=normalized_game_lang,
            close_to_tray=value.get("close_to_tray", default.close_to_tray) is not False,
            start_with_windows=value.get("start_with_windows", default.start_with_windows) is True,
            auto_start_overlay_with_game=value.get("auto_start_overlay_with_game", default.auto_start_overlay_with_game) is not False,
            tracking_uid_override=value.get("tracking_uid_override"),
            auto_check_updates=value.get("auto_check_updates", default.auto_check_updates) is not False,
            auto_install_updates=value.get("auto_install_updates", default.auto_install_updates) is True,
            auto_update_lang_packs=value.get("auto_update_lang_packs", default.auto_update_lang_packs) is not False,
            exclude_from_capture=streamer_flag,
            streamer_mode=streamer_flag,
            edition=normalize_edition(value.get("edition", default.edition), default=default.edition),
            show_status_gather_row=raw_show_gather,
            status_gather_categories=normalize_status_gather_categories(value.get("status_gather_categories")),
            row3_auto_hide_seconds=raw_legacy_r3_hide,
            status_auto_hide_seconds=raw_legacy_status_hide,
            master_auto_hide_enabled=master_hide_enabled,
            master_auto_hide_seconds=master_hide_seconds,
            hud_transition_ms=normalize_hud_transition_ms(value.get("hud_transition_ms", default.hud_transition_ms)),
            row1_compact=value.get("row1_compact", default.row1_compact) is True,
            row1_show_clock=value.get("row1_show_clock", default.row1_show_clock) is not False,
            row1_show_playtime=value.get("row1_show_playtime", default.row1_show_playtime) is not False,
            row1_show_stamina=value.get("row1_show_stamina", default.row1_show_stamina) is not False,
            row1_show_coins=value.get("row1_show_coins", default.row1_show_coins) is not False,
            row2_enabled=value.get("row2_enabled", default.row2_enabled) is not False,
            row2_compact=value.get("row2_compact", default.row2_compact) is True,
            row2_show_fish=value.get("row2_show_fish", default.row2_show_fish) is not False,
            row2_show_shore=value.get("row2_show_shore", default.row2_show_shore) is not False,
            row2_show_bug=value.get("row2_show_bug", default.row2_show_bug) is not False,
            row2_auto_hide_enabled=value.get("row2_auto_hide_enabled", default.row2_auto_hide_enabled) is True,
            row2_auto_hide_seconds=normalize_row2_auto_hide_seconds(
                value.get("row2_auto_hide_seconds", default.row2_auto_hide_seconds),
            ),
            row3_compact=value.get("row3_compact", default.row3_compact) is True,
            row3_auto_hide_enabled=r3_hide_enabled,
            gather_row_auto_hide_seconds=gather_r3_hide_s,
            activity_overlay_enabled=activity_enabled,
            activity_auto_hide_enabled=value.get("activity_auto_hide_enabled", default.activity_auto_hide_enabled) is not False,
            activity_auto_hide_seconds=normalize_activity_auto_hide_seconds(
                value.get("activity_auto_hide_seconds", default.activity_auto_hide_seconds),
            ),
            show_farm_rate_on_status=value.get("show_farm_rate_on_status", default.show_farm_rate_on_status) is True,
            show_farm_goal_button=value.get("show_farm_goal_button", default.show_farm_goal_button) is True,
            farm_dock_hint_seen=value.get("farm_dock_hint_seen", default.farm_dock_hint_seen) is True,
            farm_timer_side=normalize_farm_timer_side(value.get("farm_timer_side", default.farm_timer_side)),
            farm_goals=normalized_goals,
            session_goal_enabled=effective_goal_enabled,
            session_goal_metric=normalize_session_goal_metric(legacy_goal_metric),
            session_goal_target=normalize_session_goal_target(legacy_goal_target),
            show_orders_overlay=raw_show_orders,
            orders_overlay_compact=value.get("orders_overlay_compact", default.orders_overlay_compact) is True,
            orders_auto_hide_enabled=value.get("orders_auto_hide_enabled", default.orders_auto_hide_enabled) is True,
            orders_auto_hide_seconds=normalize_orders_auto_hide_seconds(
                value.get("orders_auto_hide_seconds", default.orders_auto_hide_seconds),
            ),
            orders_overlay_rel_x=normalize_orders_overlay_rel_coord(value.get("orders_overlay_rel_x")),
            orders_overlay_rel_y=normalize_orders_overlay_rel_coord(value.get("orders_overlay_rel_y")),
            show_checklist_overlay=value.get("show_checklist_overlay", default.show_checklist_overlay) is not False,
            checklist_overlay_compact=value.get("checklist_overlay_compact", default.checklist_overlay_compact) is True,
            checklist_auto_hide_enabled=value.get("checklist_auto_hide_enabled", default.checklist_auto_hide_enabled) is True,
            checklist_auto_hide_seconds=normalize_checklist_auto_hide_seconds(
                value.get("checklist_auto_hide_seconds", default.checklist_auto_hide_seconds),
            ),
            checklist_overlay_dock=(
                DEFAULT_CHECKLIST_DOCK_MODE
                if (
                    value.get("checklist_dock_v2") is not True
                    and str(value.get("checklist_overlay_dock") or "").strip().casefold() == "left"
                    and normalize_orders_overlay_rel_coord(value.get("checklist_overlay_rel_x")) is None
                    and normalize_orders_overlay_rel_coord(value.get("checklist_overlay_rel_y")) is None
                )
                else normalize_checklist_dock_mode(
                    value.get("checklist_overlay_dock", default.checklist_overlay_dock),
                )
            ),
            checklist_pre_reset_alert_enabled=(
                value.get("checklist_pre_reset_alert_enabled", default.checklist_pre_reset_alert_enabled) is not False
            ),
            checklist_fade_delay_seconds=normalize_checklist_fade_delay(
                value.get("checklist_fade_delay_seconds", default.checklist_fade_delay_seconds),
            ),
            checklist_overlay_rel_x=normalize_orders_overlay_rel_coord(value.get("checklist_overlay_rel_x")),
            checklist_overlay_rel_y=normalize_orders_overlay_rel_coord(value.get("checklist_overlay_rel_y")),
            order_complete_sound_enabled=ord_snd_enabled,
            order_complete_sound_tone=ord_snd_tone,
            order_complete_sound_volume=ord_snd_vol,
            hotkeys_enabled=hk_enabled,
            hotkey_bindings=hk_bindings,
        )
        return settings.clamped()

    def to_mapping(
        self,
        *,
        screen_width: int | None = None,
        screen_height: int | None = None,
    ) -> dict[str, object]:
        settings = self.clamped(screen_width=screen_width, screen_height=screen_height)
        return {
            "version": SETTINGS_SCHEMA_VERSION,
            "x": settings.x,
            "y": settings.y,
            "width": settings.width,
            "height": settings.height,
            "opacity": round(settings.opacity, 4),
            "visible": settings.visible,
            "position_mode": settings.position_mode,
            "retention_ms": settings.retention_ms,
            "theme": settings.theme,
            "locale": settings.language,
            "language": settings.language,
            "app_language": settings.language,
            "game_language": settings.game_language,
            "close_to_tray": settings.close_to_tray,
            "start_with_windows": settings.start_with_windows,
            "auto_start_overlay_with_game": settings.auto_start_overlay_with_game,
            "tracking_uid_override": settings.tracking_uid_override,
            "auto_check_updates": settings.auto_check_updates,
            "auto_install_updates": settings.auto_install_updates,
            "auto_update_lang_packs": settings.auto_update_lang_packs,
            "exclude_from_capture": settings.exclude_from_capture,
            "streamer_mode": settings.streamer_mode,
            "edition": settings.edition,
            "show_status_gather_row": settings.show_status_gather_row,
            "status_gather_categories": dict(settings.status_gather_categories),
            "row3_auto_hide_seconds": settings.row3_auto_hide_seconds,
            "status_auto_hide_seconds": settings.status_auto_hide_seconds,
            "master_auto_hide_enabled": settings.master_auto_hide_enabled,
            "master_auto_hide_seconds": settings.master_auto_hide_seconds,
            "hud_transition_ms": settings.hud_transition_ms,
            "row1_compact": settings.row1_compact,
            "row1_show_clock": settings.row1_show_clock,
            "row1_show_playtime": settings.row1_show_playtime,
            "row1_show_stamina": settings.row1_show_stamina,
            "row1_show_coins": settings.row1_show_coins,
            "row2_enabled": settings.row2_enabled,
            "row2_compact": settings.row2_compact,
            "row2_show_fish": settings.row2_show_fish,
            "row2_show_shore": settings.row2_show_shore,
            "row2_show_bug": settings.row2_show_bug,
            "row2_auto_hide_enabled": settings.row2_auto_hide_enabled,
            "row2_auto_hide_seconds": settings.row2_auto_hide_seconds,
            "row3_compact": settings.row3_compact,
            "row3_auto_hide_enabled": settings.row3_auto_hide_enabled,
            "gather_row_auto_hide_seconds": settings.gather_row_auto_hide_seconds,
            "activity_overlay_enabled": settings.activity_overlay_enabled,
            "activity_auto_hide_enabled": settings.activity_auto_hide_enabled,
            "activity_auto_hide_seconds": settings.activity_auto_hide_seconds,
            "show_farm_rate_on_status": settings.show_farm_rate_on_status,
            "show_farm_goal_button": settings.show_farm_goal_button,
            "farm_dock_hint_seen": settings.farm_dock_hint_seen,
            "farm_timer_side": settings.farm_timer_side,
            "farm_goals": {
                cat: {"enabled": bool(entry["enabled"]), "target": int(entry["target"])}
                for cat, entry in settings.farm_goals.items()
            },
            "session_goal_enabled": settings.session_goal_enabled,
            "session_goal_metric": settings.session_goal_metric,
            "session_goal_target": settings.session_goal_target,
            "show_orders_overlay": settings.show_orders_overlay,
            "orders_overlay_compact": settings.orders_overlay_compact,
            "orders_auto_hide_enabled": settings.orders_auto_hide_enabled,
            "orders_auto_hide_seconds": settings.orders_auto_hide_seconds,
            "orders_overlay_rel_x": (
                None if settings.orders_overlay_rel_x is None else round(settings.orders_overlay_rel_x, 4)
            ),
            "orders_overlay_rel_y": (
                None if settings.orders_overlay_rel_y is None else round(settings.orders_overlay_rel_y, 4)
            ),
            "show_checklist_overlay": settings.show_checklist_overlay,
            "checklist_overlay_compact": settings.checklist_overlay_compact,
            "checklist_auto_hide_enabled": settings.checklist_auto_hide_enabled,
            "checklist_auto_hide_seconds": settings.checklist_auto_hide_seconds,
            "checklist_overlay_dock": settings.checklist_overlay_dock,
            "checklist_dock_v2": True,
            "checklist_pre_reset_alert_enabled": settings.checklist_pre_reset_alert_enabled,
            "checklist_fade_delay_seconds": settings.checklist_fade_delay_seconds,
            "checklist_overlay_rel_x": (
                None if settings.checklist_overlay_rel_x is None else round(settings.checklist_overlay_rel_x, 4)
            ),
            "checklist_overlay_rel_y": (
                None if settings.checklist_overlay_rel_y is None else round(settings.checklist_overlay_rel_y, 4)
            ),
            "orders": {
                "complete_sound_enabled": bool(settings.order_complete_sound_enabled),
                "complete_sound_tone": str(settings.order_complete_sound_tone),
                "complete_sound_volume": int(settings.order_complete_sound_volume),
            },
            "hotkeys": {
                "enabled": bool(settings.hotkeys_enabled),
                "bindings": dict(settings.hotkey_bindings),
            },
        }


def default_overlay_settings(screen_width: int = 1280, screen_height: int = 720) -> OverlaySettings:
    """Return safe target-relative defaults for a client size."""

    x, y, width, height = safe_overlay_rect(screen_width, screen_height)
    return OverlaySettings(x=x, y=y, width=width, height=height, position_mode="safe")


def clamp_overlay_settings(settings: OverlaySettings, *, screen_width: int | None = None, screen_height: int | None = None) -> OverlaySettings:
    """Return settings safe for the given client bounds."""

    return settings.clamped(screen_width=screen_width, screen_height=screen_height)


def migrate_settings_mapping(raw: object) -> tuple[dict[str, object], int]:
    """Deterministically migrate a raw settings JSON dict to ``SETTINGS_SCHEMA_VERSION``.

    - Missing or ``0`` version is migrated from legacy v0 -> v1 (normalizing
      ``locale`` -> ``language``/``app_language``, ``coral_branch`` -> ``coral``,
      and legacy single-metric ``session_goal_*``/``farm_goal`` -> ``farm_goals``).
    - Unsupported future versions (> ``SETTINGS_SCHEMA_VERSION``) fail closed
      with ``ValueError`` so callers can recover from ``.bak`` or defaults
      without silently overwriting a newer schema.
    """
    if not isinstance(raw, dict):
        raise ValueError("settings payload must be a JSON object")
    raw_ver = raw.get("version", 0)
    if isinstance(raw_ver, bool) or not isinstance(raw_ver, int):
        raise ValueError(f"invalid settings schema version: {raw_ver!r}")
    if raw_ver < 0 or raw_ver > SETTINGS_SCHEMA_VERSION:
        raise ValueError(f"unsupported settings schema version: {raw_ver!r}")

    data: dict[str, object] = dict(raw)
    if raw_ver == 0:
        if "language" not in data and "app_language" not in data and "locale" in data:
            data["language"] = data["locale"]
            data["app_language"] = data["locale"]
        if "farm_goals" not in data:
            data["farm_goals"] = normalize_farm_goals(
                data.get("farm_goal"),
                legacy_enabled=data.get("session_goal_enabled") is True,
                legacy_metric=str(data.get("session_goal_metric") or ""),
                legacy_target=data.get("session_goal_target"),
            )
        if isinstance(data.get("status_gather_categories"), dict):
            data["status_gather_categories"] = normalize_status_gather_categories(
                data.get("status_gather_categories")
            )
        data["version"] = SETTINGS_SCHEMA_VERSION
    return data, raw_ver


@dataclass(frozen=True, slots=True)
class SettingsLoadResult:
    """Detailed outcome of loading/migrating/recovering a settings JSON file."""

    settings: OverlaySettings
    source_version: int | None
    migrated: bool = False
    recovered_from_backup: bool = False


def settings_file_signature(path: str | os.PathLike[str]) -> tuple[int, int, str] | None:
    """Return ``(st_mtime_ns, st_size, blake2b_hex)`` for a settings JSON file, or ``None``.

    Combines nanosecond mtime, byte size, and a fast 16-byte content digest so
    rapid back-to-back toggles within the same Windows filesystem tick and
    identical byte length (e.g. ``0.8`` -> ``0.9`` or ``10`` -> ``20``) are
    never skipped.
    """
    target = Path(path)
    try:
        st = target.stat()
        raw = target.read_bytes()
    except OSError:
        return None
    digest = hashlib.blake2b(raw, digest_size=16).hexdigest()
    return (int(st.st_mtime_ns), int(st.st_size), digest)


def _atomic_write_bytes(target: Path, payload: bytes, *, sync: bool = True) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            if sync:
                os.fsync(handle.fileno())
        last_exc: OSError | None = None
        for attempt in range(8):
            try:
                os.replace(temporary, target)
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                time.sleep(min(0.04, 0.008 * (attempt + 1)))
        if last_exc is not None:
            raise last_exc
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class OverlaySettingsStore:
    """Atomic, version-migrated JSON persistence isolated from ``petit_planet.sqlite3``."""

    settings_type = OverlaySettings

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        if path is None or Path(path) == DEFAULT_SETTINGS_PATH:
            self.path = default_overlay_settings_path()
        else:
            self.path = Path(path)

    @property
    def backup_path(self) -> Path:
        return self.path.with_name(f"{self.path.name}.bak")

    def _read_and_parse(self, source: Path) -> tuple[OverlaySettings, int]:
        with source.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
        migrated_map, source_version = migrate_settings_mapping(raw)
        settings = self.settings_type._from_migrated_mapping(migrated_map)
        settings = replace(
            settings,
            x=max(0, _int_value(migrated_map.get("x"), settings.x)),
            y=max(0, _int_value(migrated_map.get("y"), settings.y)),
        )
        return settings, source_version

    def load_with_status(self, *, auto_migrate: bool = False) -> SettingsLoadResult:
        """Load settings with schema migration and automatic ``.bak`` crash recovery."""
        try:
            settings, src_ver = self._read_and_parse(self.path)
            migrated = src_ver < SETTINGS_SCHEMA_VERSION
            if migrated and auto_migrate:
                self.save(settings)
            return SettingsLoadResult(
                settings=settings,
                source_version=src_ver,
                migrated=migrated,
                recovered_from_backup=False,
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            if isinstance(exc, (ValueError, TypeError, json.JSONDecodeError)) and self.path.is_file():
                preserve_corrupt_json(self.path)

        if self.backup_path.is_file():
            try:
                settings, src_ver = self._read_and_parse(self.backup_path)
                return SettingsLoadResult(
                    settings=settings,
                    source_version=src_ver,
                    migrated=(src_ver < SETTINGS_SCHEMA_VERSION),
                    recovered_from_backup=True,
                )
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass

        default_settings = self.settings_type()
        seed = load_installer_seed_settings(self.path.parent)
        if isinstance(seed, dict):
            seed_lang = seed.get("ui_language", seed.get("language", seed.get("locale")))
            updates: dict[str, object] = {}
            if isinstance(seed_lang, str) and seed_lang.strip():
                norm_lang = normalize_language(seed_lang, default=default_settings.language)
                updates["language"] = norm_lang
                updates["locale"] = norm_lang
            if isinstance(seed.get("auto_start_overlay_with_game"), bool):
                updates["auto_start_overlay_with_game"] = bool(seed["auto_start_overlay_with_game"])
            if updates:
                default_settings = replace(default_settings, **updates)

        return SettingsLoadResult(
            settings=default_settings,
            source_version=None,
            migrated=False,
            recovered_from_backup=False,
        )

    def load(self) -> OverlaySettings:
        return self.load_with_status(auto_migrate=False).settings

    def save(
        self,
        settings: OverlaySettings,
        *,
        screen_width: int | None = None,
        screen_height: int | None = None,
        _allow_clear_hint_seen: bool = False,
        sync: bool = True,
    ) -> OverlaySettings:
        normalized = settings.clamped(screen_width=screen_width, screen_height=screen_height)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        prev_bytes: bytes | None = None
        if self.path.is_file():
            try:
                prev_bytes = self.path.read_bytes()
                prev_raw = json.loads(prev_bytes.decode("utf-8"))
                migrate_settings_mapping(prev_raw)
                if (
                    not _allow_clear_hint_seen
                    and not normalized.farm_dock_hint_seen
                    and isinstance(prev_raw, dict)
                    and prev_raw.get("farm_dock_hint_seen") is True
                ):
                    normalized = replace(normalized, farm_dock_hint_seen=True)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                prev_bytes = None
        serialized = (
            json.dumps(
                normalized.to_mapping(screen_width=screen_width, screen_height=screen_height),
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        ).encode("utf-8")
        if prev_bytes is not None and prev_bytes == serialized:
            return normalized
        if prev_bytes is not None:
            try:
                _atomic_write_bytes(self.backup_path, prev_bytes, sync=False)
            except OSError:
                pass
        _atomic_write_bytes(self.path, serialized, sync=sync)
        return normalized

    def reset(self) -> OverlaySettings:
        return self.save(self.settings_type(), _allow_clear_hint_seen=True)


@dataclass(frozen=True, slots=True)
class StatusSettings(OverlaySettings):
    min_height = 64
    width: int = DEFAULT_STATUS_BAR_WIDTH
    height: int = DEFAULT_STATUS_BAR_HEIGHT


class StatusBarSettingsStore(OverlaySettingsStore):
    """JSON store for the independent bottom status bar surface."""

    settings_type = StatusSettings

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        if path is None or Path(path) == DEFAULT_STATUS_BAR_SETTINGS_PATH:
            self.path = default_status_bar_settings_path()
        else:
            self.path = Path(path)


def default_status_bar_settings(screen_width: int = 1280, screen_height: int = 720) -> OverlaySettings:
    """Return bounds-aware defaults for the independent status bar."""

    x, y, width, height = safe_status_bar_rect(screen_width, screen_height)
    return StatusSettings(x=x, y=y, width=width, height=height, position_mode="safe")


class OverlaySettingsWindow:
    """Interactive settings window; never sends input to PetitPlanet."""

    FIELD_LABELS = ("Vị trí X", "Vị trí Y", "Chiều rộng", "Chiều cao", "Độ trong suốt (%)")
    ACTION_LABELS = ("Lưu", "Đặt lại", "Đóng")

    def __init__(
        self,
        master=None,
        *,
        settings: OverlaySettings | None = None,
        store: OverlaySettingsStore | None = None,
        on_change: Callable[[OverlaySettings], None] | None = None,
        on_close: Callable[[], None] | None = None,
        screen_size: tuple[int, int] = (1280, 720),
        panel_kind: str = "fishing",
        active_uid: str | None = None,
        active_player_name: str | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import ttk

        self._tk = tk
        self._ttk = ttk
        self._owns_root = master is None
        self.root = master or tk.Tk()
        self.window = self.root if self._owns_root else tk.Toplevel(self.root)
        self.window.title("Cài đặt overlay Petit Planet")
        self.window.resizable(False, False)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.store = store
        self.on_change = on_change
        self.on_close = on_close
        self.screen_size = screen_size
        if panel_kind not in {"fishing", "status_bar"}:
            raise ValueError("panel_kind must be fishing or status_bar")
        self.panel_kind = panel_kind
        initial = settings or (store.load() if store else OverlaySettings())
        if settings is None and store is not None and not store.path.exists():
            initial = (default_status_bar_settings if panel_kind == "status_bar" else default_overlay_settings)(*screen_size)
        self.settings = initial.clamped(
            screen_width=screen_size[0], screen_height=screen_size[1]
        )
        self._updating = False
        self._drag_start: tuple[int, int, int, int] | None = None
        self._vars = {
            "x": tk.StringVar(), "y": tk.StringVar(), "width": tk.StringVar(),
            "height": tk.StringVar(), "opacity": tk.StringVar(), "retention": tk.StringVar(),
        }
        self._theme_var = tk.StringVar(value=self.settings.theme)
        self._locale_var = tk.StringVar(value=self.settings.locale)
        self._visible_var = tk.BooleanVar(value=self.settings.visible)
        self._show_gather_row_var = tk.BooleanVar(value=self.settings.show_status_gather_row)
        self._gather_cat_vars = {
            key: tk.BooleanVar(value=bool(self.settings.status_gather_categories.get(key, True)))
            for key in STATUS_GATHER_CATEGORY_KEYS
        }
        self.active_uid = active_uid
        self.active_player_name = active_player_name
        uid_summary = (
            f"UID đang theo dõi: {active_uid}" + (f" · {active_player_name}" if active_player_name else "")
            if active_uid else "UID tự động: chờ nhận diện góc phải dưới cùng"
        )
        self._uid_var = tk.StringVar(value=uid_summary)
        self._status_var = tk.StringVar(value="Thay đổi được áp dụng ngay; bấm Lưu để ghi cấu hình.")
        self._build(ttk)
        self._set_fields(self.settings)
        self._apply(self.settings)

    def _build(self, ttk) -> None:
        shell_tokens = resolve_theme("light")
        self.window.configure(background=shell_tokens.background)
        style = ttk.Style(self.window)
        style.configure("PP.TFrame", background=shell_tokens.background)
        style.configure("PP.TLabel", background=shell_tokens.background, foreground=shell_tokens.foreground,
                        font=(shell_tokens.font_family, 10))
        style.configure("PP.Title.TLabel", background=shell_tokens.background, foreground=shell_tokens.accent,
                        font=(shell_tokens.font_family, 13, "bold"))
        style.configure("PP.Muted.TLabel", background=shell_tokens.background, foreground=shell_tokens.muted,
                        font=(shell_tokens.font_family, 9))
        style.configure("PP.TCheckbutton", background=shell_tokens.background, foreground=shell_tokens.foreground,
                        font=(shell_tokens.font_family, 10))

        frame = ttk.Frame(self.window, padding=14, style="PP.TFrame")
        frame.grid(sticky="nsew")
        heading_text = (
            "Cài đặt thanh trạng thái Petit Planet"
            if self.panel_kind == "status_bar"
            else "Cài đặt overlay Petit Planet"
        )
        ttk.Label(frame, text=heading_text, style="PP.Title.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 10)
        )
        labels = tuple(zip(("x", "y", "width", "height", "opacity"), self.FIELD_LABELS))
        retention_label = "Giữ số lượt (giây, trống = luôn giữ)" if self.panel_kind == "status_bar" else "Giữ sự kiện (giây, trống = luôn giữ)"
        labels += (("retention", retention_label),)
        for row, (key, label) in enumerate(labels, 1):
            ttk.Label(frame, text=label, style="PP.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 8), pady=3)
            entry = ttk.Entry(frame, textvariable=self._vars[key], width=11)
            entry.grid(row=row, column=1, sticky="w", pady=3)
            entry.bind("<Return>", lambda _event: self.apply_fields())
            entry.bind("<FocusOut>", lambda _event: self.apply_fields())
        ttk.Label(frame, text="Theme / chủ đề", style="PP.TLabel").grid(row=7, column=0, sticky="w", padx=(0, 8), pady=3)
        theme_box = ttk.Combobox(frame, textvariable=self._theme_var, values=("system", "dark", "light"),
                                 state="readonly", width=11)
        theme_box.grid(row=7, column=1, sticky="w", pady=3)
        theme_box.bind("<<ComboboxSelected>>", lambda _event: self.apply_fields())
        ttk.Label(frame, text="Locale / ngôn ngữ", style="PP.TLabel").grid(row=8, column=0, sticky="w", padx=(0, 8), pady=3)
        locale_box = ttk.Combobox(frame, textvariable=self._locale_var, values=("vi", "en"),
                                  state="readonly", width=11)
        locale_box.grid(row=8, column=1, sticky="w", pady=3)
        locale_box.bind("<<ComboboxSelected>>", lambda _event: self.apply_fields())
        ttk.Checkbutton(
            frame, text="Hiển thị overlay", variable=self._visible_var,
            command=self.apply_fields, style="PP.TCheckbutton",
        ).grid(row=9, column=0, columnspan=2, sticky="w", pady=(8, 4))
        next_row = 10
        if self.panel_kind == "status_bar":
            ttk.Checkbutton(
                frame, text="Hiển thị dòng Nhặt (Dòng 3)", variable=self._show_gather_row_var,
                command=self.apply_fields, style="PP.TCheckbutton",
            ).grid(row=next_row, column=0, columnspan=4, sticky="w", pady=(4, 2))
            next_row += 1
            gather_box = ttk.Frame(frame, style="PP.TFrame")
            gather_box.grid(row=next_row, column=0, columnspan=4, sticky="w", pady=(2, 4))
            for idx, key in enumerate(STATUS_GATHER_CATEGORY_KEYS):
                ttk.Checkbutton(
                    gather_box,
                    text=STATUS_GATHER_CATEGORY_LABELS_VI[key],
                    variable=self._gather_cat_vars[key],
                    command=self.apply_fields,
                    style="PP.TCheckbutton",
                ).grid(row=idx // 4, column=idx % 4, sticky="w", padx=(0, 10), pady=1)
            next_row += 1
        self.preview = self._tk.Canvas(
            frame, width=320, height=176, background=shell_tokens.surface,
            highlightthickness=1, highlightbackground=shell_tokens.border, borderwidth=0,
        )
        self.preview.grid(row=1, column=2, rowspan=8, columnspan=2, padx=(16, 0))
        self.preview.bind("<ButtonPress-1>", self._drag_begin)
        self.preview.bind("<B1-Motion>", self._drag_move)
        self.preview.bind("<ButtonRelease-1>", lambda _event: self.apply_fields())
        ttk.Label(frame, textvariable=self._uid_var, style="PP.Muted.TLabel", wraplength=520).grid(
            row=next_row, column=0, columnspan=4, sticky="w", pady=(8, 0)
        )
        ttk.Label(frame, textvariable=self._status_var, style="PP.Muted.TLabel", wraplength=520).grid(
            row=next_row + 1, column=0, columnspan=4, sticky="w", pady=(4, 8)
        )
        buttons = ttk.Frame(frame, style="PP.TFrame")
        buttons.grid(row=next_row + 2, column=0, columnspan=4, sticky="e")
        ttk.Button(buttons, text="Lưu", command=self.save).pack(side="left", padx=4)
        ttk.Button(buttons, text="Đặt lại", command=self.reset).pack(side="left", padx=4)
        ttk.Button(buttons, text="Đóng", command=self.close).pack(side="left", padx=4)

    def _set_fields(self, settings: OverlaySettings) -> None:
        self._updating = True
        try:
            self._vars["x"].set(str(settings.x)); self._vars["y"].set(str(settings.y))
            self._vars["width"].set(str(settings.width)); self._vars["height"].set(str(settings.height))
            self._vars["opacity"].set(str(round(settings.opacity * 100)))
            self._vars["retention"].set("" if settings.retention_ms is None else f"{settings.retention_ms / 1000:g}")
            self._visible_var.set(settings.visible)
            self._theme_var.set(settings.theme)
            self._locale_var.set(settings.locale)
            self._show_gather_row_var.set(settings.show_status_gather_row)
            for key, var in self._gather_cat_vars.items():
                var.set(bool(settings.status_gather_categories.get(key, True)))
        finally:
            self._updating = False

    def _draw_preview(self) -> None:
        self.preview.delete("all")
        width, height = self.screen_size
        scale = min(300 / max(1, width), 152 / max(1, height))
        panel = self.settings.clamped(screen_width=width, screen_height=height)
        tokens = resolve_theme(panel.theme)
        self.preview.configure(background=tokens.background, highlightbackground=tokens.border)
        sx1, sy1 = 10, 12
        sx2, sy2 = sx1 + width * scale, sy1 + height * scale
        self.preview.create_rectangle(sx1, sy1, sx2, sy2, fill=tokens.surface_alt, outline=tokens.border, width=1)
        px1, py1 = sx1 + panel.x * scale, sy1 + panel.y * scale
        px2, py2 = sx1 + (panel.x + panel.width) * scale, sy1 + (panel.y + panel.height) * scale
        self.preview.create_rectangle(
            px1, py1, px2, py2,
            fill=tokens.surface if panel.visible else tokens.surface_alt,
            outline=tokens.accent if panel.visible else tokens.muted,
            width=2,
        )
        if px2 - px1 > 16 and py2 - py1 > 12:
            d = min(10, (py2 - py1) - 4)
            self.preview.create_oval(
                px1 + 4, py1 + 2, px1 + 4 + d, py1 + 2 + d,
                fill=tokens.highlight if self.panel_kind == "status_bar" else tokens.icon_tile_bg,
                outline=tokens.icon_tile_border,
                width=1,
            )
        label = "Thanh trạng thái" if self.panel_kind == "status_bar" else "Hoạt động"
        self.preview.create_text(
            sx1 + 6, sy1 + 4, anchor="nw",
            text=f"{label} · {round(panel.opacity * 100)}% · {panel.theme}",
            fill=tokens.foreground,
            font=(tokens.font_family, 8, "bold"),
        )

    def _drag_begin(self, event) -> None:
        self._drag_start = (event.x, event.y, self.settings.x, self.settings.y)

    def _drag_move(self, event) -> None:
        if self._drag_start is None:
            return
        start_x, start_y, original_x, original_y = self._drag_start
        width, height = self.screen_size
        scale = min(300 / max(1, width), 150 / max(1, height))
        self.settings = replace(self.settings, x=original_x + round((event.x - start_x) / scale), y=original_y + round((event.y - start_y) / scale)).clamped(
            screen_width=width, screen_height=height
        )
        self._set_fields(self.settings)
        self._apply(self.settings)

    def _apply(self, settings: OverlaySettings) -> None:
        self.settings = settings.clamped(screen_width=self.screen_size[0], screen_height=self.screen_size[1])
        self._draw_preview()
        if self.on_change is not None:
            self.on_change(self.settings)

    def apply_fields(self) -> OverlaySettings:
        if self._updating:
            return self.settings
        opacity_percent = _float_value(self._vars["opacity"].get(), self.settings.opacity * 100)
        seconds = self._vars["retention"].get().strip()
        settings = type(self.settings)(
            x=_int_value(self._vars["x"].get(), self.settings.x),
            y=_int_value(self._vars["y"].get(), self.settings.y),
            width=_int_value(self._vars["width"].get(), self.settings.width),
            height=_int_value(self._vars["height"].get(), self.settings.height),
            opacity=opacity_percent / 100,
            visible=bool(self._visible_var.get()),
            position_mode="custom",
            retention_ms=round(max(0, min(86400, _float_value(seconds, (self.settings.retention_ms or 0) / 1000))) * 1000)
            if seconds else None,
            theme=normalize_theme(self._theme_var.get()),
            locale=normalize_language(self._locale_var.get()),
            language=normalize_language(self._locale_var.get()),
            game_language=self.settings.game_language,
            close_to_tray=self.settings.close_to_tray,
            start_with_windows=self.settings.start_with_windows,
            auto_check_updates=self.settings.auto_check_updates,
            auto_install_updates=self.settings.auto_install_updates,
            auto_update_lang_packs=self.settings.auto_update_lang_packs,
            edition=self.settings.edition,
            show_status_gather_row=bool(self._show_gather_row_var.get()),
            status_gather_categories={
                key: bool(var.get()) for key, var in self._gather_cat_vars.items()
            },
            row3_auto_hide_seconds=self.settings.row3_auto_hide_seconds,
            status_auto_hide_seconds=self.settings.status_auto_hide_seconds,
            show_farm_rate_on_status=self.settings.show_farm_rate_on_status,
            show_farm_goal_button=self.settings.show_farm_goal_button,
            farm_dock_hint_seen=self.settings.farm_dock_hint_seen,
            farm_timer_side=self.settings.farm_timer_side,
            farm_goals=self.settings.farm_goals,
            session_goal_enabled=self.settings.session_goal_enabled,
            session_goal_metric=self.settings.session_goal_metric,
            session_goal_target=self.settings.session_goal_target,
            show_orders_overlay=self.settings.show_orders_overlay,
            orders_overlay_rel_x=self.settings.orders_overlay_rel_x,
            orders_overlay_rel_y=self.settings.orders_overlay_rel_y,
            show_checklist_overlay=self.settings.show_checklist_overlay,
            checklist_overlay_compact=self.settings.checklist_overlay_compact,
            checklist_overlay_dock=self.settings.checklist_overlay_dock,
            checklist_pre_reset_alert_enabled=self.settings.checklist_pre_reset_alert_enabled,
            checklist_fade_delay_seconds=self.settings.checklist_fade_delay_seconds,
            checklist_overlay_rel_x=self.settings.checklist_overlay_rel_x,
            checklist_overlay_rel_y=self.settings.checklist_overlay_rel_y,
        ).clamped(screen_width=self.screen_size[0], screen_height=self.screen_size[1])
        self._set_fields(settings)
        self._apply(settings)
        return self.settings

    def save(self) -> OverlaySettings:
        settings = self.apply_fields()
        if self.store is not None:
            settings = self.store.save(settings, screen_width=self.screen_size[0], screen_height=self.screen_size[1])
            self.settings = settings
        self._status_var.set("Đã lưu cấu hình overlay riêng.")
        return settings

    def reset(self) -> OverlaySettings:
        settings = (default_status_bar_settings if self.panel_kind == "status_bar" else default_overlay_settings)(*self.screen_size)
        self._set_fields(settings)
        self._apply(settings)
        self._status_var.set("Đã đặt lại mặc định; bấm Lưu để ghi cấu hình.")
        return settings

    def close(self) -> None:
        if self.on_close is not None:
            self.on_close()
        if self._owns_root:
            self.root.destroy()
        else:
            self.window.destroy()


def run_settings(path: str | os.PathLike[str] | None = None, *, panel_kind: str = "fishing") -> None:
    """Run the standalone settings window without opening or targeting the game."""

    from .live import enable_physical_window_coordinates
    enable_physical_window_coordinates()
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    size = root.winfo_screenwidth(), root.winfo_screenheight()
    root.destroy()
    resolved = path if path is not None else (
        default_status_bar_settings_path() if panel_kind == "status_bar" else default_overlay_settings_path()
    )
    store = StatusBarSettingsStore(resolved) if panel_kind == "status_bar" else OverlaySettingsStore(resolved)
    window = OverlaySettingsWindow(store=store, panel_kind=panel_kind, screen_size=size)
    window.root.mainloop()


__all__ = [
    "DEFAULT_OPACITY", "DEFAULT_PANEL_HEIGHT", "DEFAULT_PANEL_MARGIN", "DEFAULT_PANEL_WIDTH", "DEFAULT_SETTINGS_PATH",
    "DEFAULT_STATUS_BAR_HEIGHT", "DEFAULT_STATUS_BAR_SETTINGS_PATH", "DEFAULT_STATUS_BAR_WIDTH",
    "MAX_HEIGHT", "MAX_OPACITY", "MAX_WIDTH", "MIN_HEIGHT", "MIN_OPACITY", "MIN_WIDTH",
    "SETTINGS_SCHEMA_VERSION",
    "STATUS_GATHER_CATEGORY_KEYS", "STATUS_GATHER_CATEGORY_LABELS_VI",
    "OverlaySettings", "OverlaySettingsStore", "OverlaySettingsWindow", "SettingsLoadResult",
    "clamp_overlay_settings",
    "DEFAULT_ROW3_AUTO_HIDE_SECONDS",
    "ROW3_AUTO_HIDE_OPTIONS",
    "MASTER_AUTO_HIDE_OPTIONS",
    "DEFAULT_MASTER_AUTO_HIDE_SECONDS",
    "HUD_TRANSITION_MS_OPTIONS",
    "DEFAULT_HUD_TRANSITION_MS",
    "ROW2_AUTO_HIDE_OPTIONS",
    "DEFAULT_ROW2_AUTO_HIDE_SECONDS",
    "ROW3_AUTO_HIDE_DURATION_OPTIONS",
    "DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS",
    "ACTIVITY_AUTO_HIDE_OPTIONS",
    "DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS",
    "ORDERS_AUTO_HIDE_OPTIONS",
    "DEFAULT_ORDERS_AUTO_HIDE_SECONDS",
    "effective_activity_auto_hide_seconds",
    "effective_master_auto_hide_seconds",
    "effective_orders_auto_hide_seconds",
    "effective_row2_auto_hide_seconds",
    "effective_row3_auto_hide_seconds",
    "default_overlay_settings", "default_status_bar_settings", "default_status_gather_categories",
    "migrate_settings_mapping",
    "normalize_activity_auto_hide_seconds",
    "normalize_gather_row_auto_hide_seconds",
    "normalize_hud_transition_ms",
    "normalize_master_auto_hide_seconds",
    "normalize_orders_auto_hide_seconds",
    "normalize_orders_overlay_rel_coord",
    "normalize_row2_auto_hide_seconds",
    "normalize_row3_auto_hide_seconds",
    "normalize_status_gather_categories",
    "reset_orders_overlay_position",
    "run_settings", "safe_overlay_rect", "safe_status_bar_rect",
    "settings_file_signature",
    "StatusBarSettingsStore", "StatusSettings",
]
