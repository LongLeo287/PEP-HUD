# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Pure-data and desktop overlay rendering for a read-only fishing panel.

The pure-data renderer remains suitable for tests and other hosts. The
optional :class:`DesktopOverlay` uses only standard-library Tkinter and the
existing read-only observer; it never activates the game or sends input to it.
"""

from __future__ import annotations

import argparse
from collections import deque
import ctypes
import ctypes.wintypes as wintypes
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
import logging
import logging.handlers
import json
import math
import os
import re
import sqlite3
import sys
import time
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Protocol
from uuid import uuid4

from .activity import (
    DEFAULT_SERVER_REGION, FAUNA_COIN_EVENT_TYPES, GATHER_CATEGORIES, GATHER_EVENT_TYPES, GATHER_LABELS,
    SERVER_DAILY_RESET_HOUR, ActivityBannerRecognizer, ActivityEvent, ActivityLedger, ActivityRenderQueue,
    ActivityRenderSlot, BannerStackQueueTracker, GatherBurstSummary, GatherBurstTracker, StaminaServerProfile,
    activity_tier_token, is_same_banner_prefix_refinement, normalize_server_region,
    server_profile_for_region, stamina_server_profile, valid_coin_value,
)
from .app_paths import (
    default_overlay_log_path as _app_default_overlay_log_path,
    default_overlay_settings_path,
    default_status_bar_settings_path,
)
from .assets import resolve_asset_root, resolve_entity_icon
from .hud_render import (
    ActivityChromeLayout,
    FarmTimerButtonSpec,
    HudDockItemSpec,
    StatusGoalBarSpec,
    StatusPillSpec,
    StatusTextRun,
    Win32LayeredSurface,
    apply_rounded_window_region,
    is_purple_hex,
    hud_edge_margin_px,
    is_tk_widget,
    load_crisp_icon_photo,
    measure_activity_text_width,
    measure_rgba_horizontal_insets,
    measure_rgba_vertical_insets,
    measure_status_text_width,
    pil_available,
    pil_to_photoimage,
    plan_status_watermark_size,
    register_private_font,
    render_activity_card_image,
    render_activity_layered_image,
    render_farm_timer_buttons_image,
    render_hud_dock_image,
    render_status_bar_image,
    render_status_watermark_image,
    render_uid_mask_image,
    resolve_tk_font_family,
    safe_bottom_margin,
    safe_left_margin,
    safe_right_bottom_y,
    safe_right_margin,
    safe_right_top_y,
    stack_gap_px,
)
from .icon_matcher import CatalogIconMatcher
from .daily_checklist import (
    DailyChecklistStore,
    current_daily_period_key,
    normalize_uid_key,
    seconds_until_daily_reset,
)
from .checklist_overlay_render import (
    DEFAULT_CHECKLIST_DOCK_MODE,
    RESET_REVEAL_ANIM_SECONDS,
    clamp_checklist_overlay_pos,
    compute_left_corridor_bounds,
    compute_right_stack_checklist_bounds,
    normalize_checklist_dock_mode,
    normalize_checklist_fade_delay,
    plan_checklist_overlay_rect,
    plan_right_stack_activity_y,
    render_checklist_overlay_image,
    resolve_checklist_overlay_state,
    screen_pos_to_checklist_rel,
    should_show_checklist_overlay,
)
from .telemetry import read_telemetry
from .ui_theme import normalize_activity_tier, resolve_activity_tier_style, resolve_theme
from .catalog_audit import (
    entity_visual,
    quality_badge_visual,
    quality_class_key,
    rarity_label,
    rarity_token,
    visual_hex,
)
from .catalog_terms import ANY_LABELS, CONDITION_FIELDS, CREATURE_DOMAINS, condition_display, term_label, term_labels
from .catch_panel import CatchPanelFrame, CatchPanelRecognizer, PanelOwnership, normalize_ocr_text
from .live import (
    DEFAULT_CATCH_PANEL_ROI,
    DEFAULT_CURRENT_FISH_ROI,
    DEFAULT_REFERENCE_SIZE,
    DeferredBannerCrop,
    DeferredBannerRetryQueue,
    GameplayHudMetricsAdapter,
    GameplaySurfaceGate,
    LiveCurrentFishAdapter,
    LiveUidAdapter,
    STATUS_DOCK_ABOVE_CHAT,
    STATUS_DOCK_ABOVE_FARM,
    STATUS_DOCK_ABOVE_SHARE,
    STATUS_DOCK_DEFAULT,
    STATUS_DOCK_TIERS,
    StatusDockTierTracker,
    WindowsWindowCaptureProvider,
    _CHAT_INPUT_CAPSULE,
    _uid_watermark_present,
    detect_game_language_from_hud_frame,
    detect_status_dock_tier,
    enable_physical_window_coordinates,
)
from .launcher_profiles import ProfileStore
from .gameta_refresh import GametaRefreshManager
from .i18n import (
    DEFAULT_GAME_LANGUAGE,
    DEFAULT_LANGUAGE,
    GAME_LANGUAGE_AUTO,
    allowed_game_languages,
    localize_condition_term,
    normalize_game_language,
    normalize_language,
    resolve_localized_entity_name,
    t as i18n_t,
)
from .observer import FishingObservation, FishingObserver, ObserverStatus
from .orders import OrderManager, default_orders_path
from .orders_overlay_render import (
    DRAG_THRESHOLD_PX,
    HOVER_LEAVE_DEBOUNCE_SECONDS,
    OrdersOverlayController,
    OrdersOverlayRenderResult,
    OrdersOverlayViewState,
    TOP_RIGHT_AUTO_HEAL_Y_RATIO,
    TOP_RIGHT_SAFE_ZONE_MIN_Y_PX,
    build_orders_overlay_view_state,
    clamp_orders_overlay_pos,
    orders_pos_in_top_right_zone,
    plan_orders_overlay_rect,
    render_orders_overlay_image,
    screen_pos_to_orders_rel,
    top_right_orders_safe_y_min,
)
from .live import THREAD_PRIORITY_BELOW_NORMAL, set_current_thread_below_normal_priority
from .overlay_history import LocalClock, OverlayHistory, ProcessSession, default_history_path, os_local_time, utcnow
from .overlay_control import (
    overlay_stop_listener,
    overlay_uid_rescan_listener,
    overlay_visibility_toggle_listener,
)
from .process_session import WindowsProcess
from .status_notification import (
    StatusNotification,
    StatusNotificationGate,
    notification_from_event,
    notification_from_snapshot_entry,
)
from .overlay_settings import (
    DEFAULT_FARM_GOAL_TARGET,
    DEFAULT_FARM_TIMER_SIDE,
    DEFAULT_HUD_TRANSITION_MS,
    DEFAULT_PANEL_HEIGHT,
    DEFAULT_PANEL_WIDTH,
    DEFAULT_ROW3_AUTO_HIDE_SECONDS,
    DEFAULT_SESSION_GOAL_METRIC,
    DEFAULT_SESSION_GOAL_TARGET,
    DEFAULT_SETTINGS_PATH,
    DEFAULT_STATUS_AUTO_HIDE_SECONDS,
    DEFAULT_STATUS_BAR_HEIGHT,
    DEFAULT_STATUS_BAR_SETTINGS_PATH,
    DEFAULT_STATUS_BAR_WIDTH,
    FARM_GOAL_CATEGORIES,
    OverlaySettings,
    OverlaySettingsStore,
    StatusBarSettingsStore,
    OverlaySettingsWindow,
    clamp_overlay_settings,
    default_farm_goals,
    default_status_bar_settings,
    effective_activity_auto_hide_seconds,
    effective_checklist_auto_hide_seconds,
    effective_master_auto_hide_seconds,
    effective_orders_auto_hide_seconds,
    effective_row2_auto_hide_seconds,
    effective_row3_auto_hide_seconds,
    normalize_farm_goals,
    normalize_farm_timer_side,
    normalize_hud_transition_ms,
    normalize_orders_overlay_rel_coord,
    normalize_row3_auto_hide_seconds,
    normalize_session_goal_metric,
    normalize_session_goal_target,
    normalize_status_auto_hide_seconds,
    reset_orders_overlay_position,
    safe_overlay_rect,
    safe_status_bar_rect,
    settings_file_signature,
    run_settings,
)

OVERLAY_LOG_MAX_BYTES = 2_000_000
OVERLAY_LOG_BACKUP_COUNT = 2

GAME_SCALE_REF_WIDTH = 1920.0
GAME_SCALE_REF_HEIGHT = 1080.0
GAME_SCALE_HUD_MULTIPLIER = 1.18
MIN_GAME_SCALE = 0.60
MAX_GAME_SCALE = 3.50


def compute_game_scale(viewport_width: int, viewport_height: int) -> float:
    """Compute unified HUD scale from the active game viewport or scene size.

    Tracks Petit Planet's Unity ``CanvasScaler`` (``Expand 1920x1080``)
    UI factor ``min(w / 1920, h / 1080) * 1.18`` so HUD proportions match the
    in-game reward banner and bottom HUD identically across aspect ratios:
      - 1280x720  (16:9)  -> 0.787
      - 1600x900  (16:9)  -> 0.983
      - 1920x1080 (16:9)  -> 1.180
      - 2560x1440 (2K)    -> 1.573
      - 2560x1600 (16:10) -> 1.573
      - 3440x1440 (21:9)  -> 1.573
      - 3840x2160 (4K)    -> 2.360
    """
    if viewport_width <= 0 or viewport_height <= 0:
        return 1.0
    unity_scale = min(viewport_width / GAME_SCALE_REF_WIDTH, viewport_height / GAME_SCALE_REF_HEIGHT)
    raw = unity_scale * GAME_SCALE_HUD_MULTIPLIER
    return max(MIN_GAME_SCALE, min(MAX_GAME_SCALE, raw))

ACTIVITY_CARD_FIXED_WIDTH = 242
ACTIVITY_CARD_BASE_WIDTHS: Mapping[int, int] = {
    1: 224,
    2: 242,
    3: 256,
}
ACTIVITY_CARD_FIXED_HEIGHTS: Mapping[int, int] = {
    1: 50,
    2: 58,
    3: 68,
}
ACTIVITY_RIBBON_INSETS: Mapping[int, int] = {
    1: 4,
    2: 3,
    3: 2,
}


def default_overlay_log_path() -> Path:
    """Return the default rotating log path under ``<data_dir>/logs/fishing-overlay.log``."""
    return _app_default_overlay_log_path()


def configure_overlay_logging(
    *,
    level: int | str = logging.INFO,
    log_path: Path | None = None,
    max_bytes: int = OVERLAY_LOG_MAX_BYTES,
    backup_count: int = OVERLAY_LOG_BACKUP_COUNT,
    logger: logging.Logger | None = None,
    include_console: bool = False,
) -> logging.handlers.RotatingFileHandler:
    """Configure UTF-8 rotating file logging for the desktop overlay (<= 2 MB)."""
    target_path = Path(log_path) if log_path is not None else default_overlay_log_path()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        try:
            if target_path.stat().st_size > max_bytes:
                target_path.write_text("", encoding="utf-8")
        except OSError:
            pass
    handler = logging.handlers.RotatingFileHandler(
        str(target_path),
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handler.setFormatter(formatter)
    target_logger = logger if logger is not None else logging.getLogger()
    for existing in list(target_logger.handlers):
        target_logger.removeHandler(existing)
        try:
            existing.close()
        except Exception:
            pass
    target_logger.setLevel(level)
    target_logger.addHandler(handler)
    if include_console:
        console = logging.StreamHandler()
        console.setFormatter(formatter)
        target_logger.addHandler(console)
    return handler


_LOG = logging.getLogger(__name__)
_WINDOW_TITLE = "Petit Planet Fishing Intelligence"
_INSTANCE_MUTEX = r"Local\PetitPlanetFishingIntelligenceOverlay"
_GWL_EXSTYLE = -20
_EX_TOPMOST = 0x00000008
_EX_TRANSPARENT = 0x00000020
_EX_TOOLWINDOW = 0x00000080
_EX_APPWINDOW = 0x00040000
_EX_LAYERED = 0x00080000
_EX_NOACTIVATE = 0x08000000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_SWP_STYLE_REFRESH = (
    _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED
)
_INPUT_PASSTHROUGH = _EX_TOOLWINDOW | _EX_LAYERED | _EX_NOACTIVATE
_REQUIRED_EXSTYLE = _INPUT_PASSTHROUGH | _EX_TOPMOST

@dataclass(frozen=True, slots=True)
class Rect:
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def intersects(self, other: "Rect") -> bool:
        return (
            self.width > 0 and self.height > 0 and other.width > 0 and other.height > 0
            and self.x < other.right
            and other.x < self.right
            and self.y < other.bottom
            and other.y < self.bottom
        )

    def intersection(self, other: "Rect") -> "Rect | None":
        x, y = max(self.x, other.x), max(self.y, other.y)
        width, height = min(self.right, other.right) - x, min(self.bottom, other.bottom) - y
        if width > 0 and height > 0:
            return Rect(x, y, width, height)
        if self.width == 0 and self.height == 0 and other.x <= self.x <= other.right and other.y <= self.y <= other.bottom:
            return self
        return None


@dataclass(frozen=True, slots=True)
class OverlayLayout:
    """Independent fishing-panel and bottom-status-bar placement."""

    screen_width: int
    screen_height: int
    panel: Rect
    reserved: Mapping[str, Rect]
    status_bar: Rect | None = None
    scale: float = 1.0
    origin: tuple[int, int] = (0, 0)
    status_dock_tier: str = STATUS_DOCK_DEFAULT
    scene_rect: Rect | None = None

    @classmethod
    def compact_default(
        cls,
        screen_width: int,
        screen_height: int,
        *,
        panel_width: int = 320,
        panel_height: int = 212,
        margin: int = 24,
        status_bar_width: int = DEFAULT_STATUS_BAR_WIDTH,
        status_bar_height: int = DEFAULT_STATUS_BAR_HEIGHT,
    ) -> "OverlayLayout":
        if screen_width <= 0 or screen_height <= 0:
            raise ValueError("screen dimensions must be positive")
        panel_width = min(panel_width, max(160, screen_width - (2 * margin)))
        panel_height = min(panel_height, max(120, screen_height - (2 * margin)))
        reserved = {
            "top_left_menu": Rect(0, 0, min(360, screen_width // 3), min(160, screen_height // 4)),
            "top_center_icons": Rect(
                max(0, (screen_width - min(420, screen_width)) // 2),
                0,
                min(420, screen_width),
                min(140, screen_height // 4),
            ),
            "bottom_left_fish_result": Rect(
                0,
                max(0, screen_height - min(220, screen_height)),
                min(620, round(screen_width * 0.25)),
                min(220, screen_height),
            ),
            "bottom_right_stamina_food": Rect(
                max(0, screen_width - min(440, round(screen_width * 0.18))),
                max(0, screen_height - min(260, screen_height)),
                min(440, round(screen_width * 0.18)),
                min(260, screen_height),
            ),
            "bottom_center_farm_toolbar": Rect(
                max(0, (screen_width - round(screen_width * 0.34)) // 2),
                max(0, screen_height - round(screen_height * 0.20)),
                round(screen_width * 0.34),
                round(screen_height * 0.20),
            ),
        }
        safe_x, safe_y, safe_width, safe_height = safe_overlay_rect(
            screen_width, screen_height, panel_width=panel_width, panel_height=panel_height, margin=margin,
        )
        panel = Rect(safe_x, safe_y, safe_width, safe_height)
        bar_x, bar_y, bar_width, bar_height = safe_status_bar_rect(
            screen_width, screen_height, bar_width=status_bar_width,
            bar_height=status_bar_height, margin=margin,
        )
        toolbar = reserved["bottom_center_farm_toolbar"]
        bar_y = max(0, toolbar.y - margin - bar_height)
        status_bar = Rect(bar_x, bar_y, bar_width, bar_height)
        return cls(screen_width, screen_height, panel, reserved, status_bar)

    def panel_overlaps_reserved(self) -> bool:
        return any(self.panel.intersects(region) for region in self.reserved.values())

    def status_bar_overlaps_reserved(self) -> bool:
        return self.status_bar is not None and any(self.status_bar.intersects(region) for region in self.reserved.values())

    @classmethod
    def fit_window(cls, client: Rect, work: Rect | None, dpi: float,
                   panel_settings: OverlaySettings, status_settings: OverlaySettings,
                   *, avoid_farm_toolbar: bool = False,
                   status_dock_tier: str | None = None,
                   scene_rect: Rect | tuple[int, int, int, int] | None = None) -> "OverlayLayout":
        """Lay out the two surfaces in physical client pixels scaled to the game viewport."""
        del dpi
        if avoid_farm_toolbar:
            tier = STATUS_DOCK_ABOVE_FARM
        elif status_dock_tier is None:
            tier = STATUS_DOCK_DEFAULT
        elif status_dock_tier in STATUS_DOCK_TIERS:
            tier = status_dock_tier
        else:
            raise ValueError(f"unsupported status_dock_tier: {status_dock_tier!r}")
        width, height = client.width, client.height
        scene = Rect(0, 0, width, height)
        resolved_scene: Rect | None = None
        if scene_rect is not None:
            sr = scene_rect if isinstance(scene_rect, Rect) else Rect(*scene_rect)
            clipped = sr.intersection(scene)
            if clipped is not None and clipped.width > 0 and clipped.height > 0:
                scene = clipped
                resolved_scene = clipped
        sx, sy, sw, sh = scene.x, scene.y, scene.width, scene.height
        scale = compute_game_scale(sw, sh)
        margin = max(1, min(round(16 * scale), sw // 10, sh // 10))
        visible = client.intersection(work) if work else client
        origin = (client.x, client.y)
        if visible is None:
            empty = Rect(0, 0, 0, 0)
            return cls(width, height, empty, {}, empty, scale, origin, tier, resolved_scene)
        empty = Rect(visible.x - client.x, visible.y - client.y, 0, 0)
        vis_rel = Rect(visible.x - client.x, visible.y - client.y, visible.width, visible.height)
        active_vis = vis_rel.intersection(scene) or vis_rel
        inset = min(margin, max(0, (active_vis.width - 1) // 2), max(0, (active_vis.height - 1) // 2))
        safe = Rect(active_vis.x + inset, active_vis.y + inset,
                    max(0, active_vis.width - 2 * inset), max(0, active_vis.height - 2 * inset))
        visible_bottom = active_vis.bottom
        bar_bottom_margin = min(max(4, active_vis.height // 8), hud_edge_margin_px(sh))
        share_gap = min(inset, max(4, round(8.0 * scale)))
        chat_gap = min(inset, max(8, round(10.0 * scale)))
        farm_gap = min(inset, max(6, round(11.0 * scale)))
        status_bottom_limit = max(safe.y + 1, visible_bottom - bar_bottom_margin)

        top_left_w = min(round(240 * scale), sw // 3)
        top_left_h = min(round(108 * scale), sh // 4)
        top_center_w = min(round(284 * scale), sw)
        top_center_h = min(round(95 * scale), sh // 4)
        bot_left_w = min(round(418 * scale), round(sw * 0.25))
        bot_left_h = max(1, min(round(148 * scale), round(sh * 0.34)))
        bot_right_w = min(round(297 * scale), round(sw * 0.18))
        bot_right_h = max(1, min(round(176 * scale), round(sh * 0.34)))
        gauge_w = min(round(380 * scale), round(sw * 0.22))
        gauge_h = max(1, round(sh * 0.12))

        reserved: dict[str, Rect] = {
            "top_left_menu": Rect(sx, sy, top_left_w, top_left_h),
            "top_center_icons": Rect(sx + max(0, (sw - top_center_w) // 2), sy, top_center_w, top_center_h),
            "bottom_left_fish_result": Rect(sx, sy + sh - bot_left_h, bot_left_w, bot_left_h),
            "bottom_right_stamina_food": Rect(sx + sw - bot_right_w, sy + sh - bot_right_h, bot_right_w, bot_right_h),
            "gauge": Rect(sx + sw - gauge_w, sy + round(sh * 0.76), gauge_w, gauge_h),
        }
        if tier == STATUS_DOCK_ABOVE_FARM:
            farm_w = min(round(588 * scale), round(sw * 0.34))
            farm_h = max(1, round(sh * 0.20))
            reserved["bottom_center_farm_toolbar"] = Rect(
                sx + max(0, (sw - farm_w) // 2),
                sy + max(0, sh - farm_h),
                farm_w,
                farm_h,
            )
        if tier == STATUS_DOCK_ABOVE_SHARE:
            share_width = min(sw, max(1, round(345 * scale)))
            share_top = sy + round(sh * 0.953)
            reserved["bottom_center_share_prompt"] = Rect(
                sx + max(0, (sw - share_width) // 2),
                max(sy, share_top),
                share_width,
                max(1, (sy + sh) - share_top),
            )
        if tier == STATUS_DOCK_ABOVE_CHAT:
            try:
                cx, cy, cw, _ch = _CHAT_INPUT_CAPSULE.map_to(sw, sh)
                chat_top = min(sy + round(sh * 0.896), sy + cy)
                chat_left = sx + cx
                chat_width = cw
            except ValueError:
                chat_width = min(sw, max(1, round(sw * 0.46)))
                chat_left = sx + max(0, (sw - chat_width) // 2)
                chat_top = sy + round(sh * 0.896)
            reserved["bottom_center_chat_input"] = Rect(
                chat_left,
                max(sy, chat_top),
                min(sw, chat_width),
                max(1, (sy + sh) - max(sy, chat_top)),
            )

        top = max(safe.y, reserved["top_center_icons"].bottom + inset, reserved["top_left_menu"].bottom + inset)
        bottom_names = ["bottom_left_fish_result", "bottom_right_stamina_food", "gauge"]
        if "bottom_center_farm_toolbar" in reserved:
            bottom_names.append("bottom_center_farm_toolbar")
        bottom = min(safe.bottom, *(reserved[name].y - inset for name in bottom_names))

        def custom(settings: OverlaySettings, obstacles, *, bottom_limit: int | None = None) -> Rect | None:
            if settings.position_mode != "custom":
                return None
            max_bottom = safe.bottom if bottom_limit is None else bottom_limit
            avail_h = max(1, max_bottom - safe.y)
            w, h = min(settings.width, safe.width), min(settings.height, avail_h)
            candidate = Rect(min(max(settings.x, safe.x), safe.right - w),
                             min(max(settings.y, safe.y), max_bottom - h), w, h)
            return candidate if not any(candidate.intersects(box) for box in obstacles) else None

        panel = custom(panel_settings, reserved.values()) if panel_settings.visible else empty
        if panel is None:
            visible_right = active_vis.right
            panel_max_w = max(1, visible_right - safe.x)
            panel_width = min(panel_max_w, round(max(panel_settings.width, 460) * scale))
            panel_height = min(bottom - top, round(panel_settings.height * scale), round(180 * scale))
            if panel_height > 0:
                desired_y = max(top, min(bottom - panel_height, sy + round(sh * 0.47)))
                panel_x = max(safe.x, visible_right - panel_width)
                panel = Rect(panel_x, desired_y, panel_width, panel_height)
            else:
                panel = empty

        obstacles = (*reserved.values(), panel) if panel.width else tuple(reserved.values())
        bar = custom(status_settings, obstacles, bottom_limit=status_bottom_limit) if status_settings.visible else empty
        if bar is None:
            left = max(safe.x, reserved["bottom_left_fish_result"].right + inset)
            right = min(safe.right, reserved["bottom_right_stamina_food"].x - inset, reserved["gauge"].x - inset)
            toolbar = reserved.get("bottom_center_farm_toolbar")
            chat_input = reserved.get("bottom_center_chat_input")
            share_prompt = reserved.get("bottom_center_share_prompt")
            if toolbar is not None:
                bar_bottom = min(status_bottom_limit, toolbar.y - farm_gap)
            elif chat_input is not None:
                bar_bottom = min(status_bottom_limit, chat_input.y - chat_gap)
            elif share_prompt is not None:
                bar_bottom = min(status_bottom_limit, share_prompt.y - share_gap)
            else:
                bar_bottom = status_bottom_limit
            min_bar_w = round(72 * scale)
            min_bar_h = round(32 * scale)
            panel_overlaps_x = bool(panel.width and panel.x < right and left < panel.right)
            below_top = max(top, panel.bottom + inset) if panel_overlaps_x else top
            central_below = Rect(left, below_top, max(0, right - left), max(0, bar_bottom - below_top))
            beside_right = min(right, panel.x - inset) if panel_overlaps_x else right
            central_beside = Rect(left, top, max(0, beside_right - left), max(0, bar_bottom - top))
            min_multi_row_h = min(round(168 * scale), max(0, bar_bottom - top))

            if (panel_overlaps_x
                    and central_below.height < min_multi_row_h
                    and central_beside.width >= min_bar_w
                    and central_beside.height >= min_bar_h):
                if (toolbar and panel.width and panel_settings.position_mode == "safe"
                        and central_beside.width < round(480 * scale)
                        and safe.width >= round(400 * scale)):
                    card_width = min(panel.width, round((safe.width - inset) * .35))
                    panel = replace(panel, x=max(safe.x, panel.right - card_width), width=card_width)
                    beside_right = min(right, panel.x - inset)
                    central_beside = Rect(left, top, max(0, beside_right - left), max(0, bar_bottom - top))
                central = central_beside
            else:
                central = central_below

            below_panel = max(top, panel.bottom + inset) if panel.width else top
            above_hud = Rect(safe.x, below_panel, safe.width, max(0, bottom - below_panel))
            bar = next((lane for lane in (central, central_beside, central_below, above_hud)
                        if lane.width >= min_bar_w and lane.height >= min_bar_h), empty)
        if not bar.width or not bar.height:
            bar = Rect(max(0, visible.x - client.x), max(0, visible.y - client.y), 0, 0)
        return cls(width, height, panel, reserved, bar, scale, origin, tier, resolved_scene)


FARM_TIMER_CATEGORIES: tuple[str, ...] = ("fish", "shore_creatures", "insects")


def map_activity_to_farm_timer_category(
    event_type: str | None,
    category: str | None = None,
) -> str | None:
    """Map a verified local activity event to one of the 3 fauna stopwatch categories."""
    et = str(event_type or "").strip().casefold()
    cat = str(category or "").strip().casefold()
    if et == "catch":
        return "fish"
    if et == "shellfish_pickup":
        return "shore_creatures"
    if et == "insect_catch":
        return "insects"
    if cat == "fish":
        return "fish"
    if cat in {"shellfish", "sea_creatures", "shore_creatures", "shore_other", "crustacean"}:
        return "shore_creatures"
    if cat in {"insect", "insects", "bugs"}:
        return "insects"
    return None


def format_timer_elapsed(seconds: float | None) -> str:
    """Format stopwatch elapsed seconds as ``MM:SS`` (or ``H:MM:SS`` when >= 1 hour)."""
    if seconds is None or not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not math.isfinite(seconds):
        return "00:00"
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_pace_per_catch(
    seconds_per_catch: float | None,
    *,
    locale: str = DEFAULT_LANGUAGE,
) -> str | None:
    """Format average time per catch: ``XX.Xs/con`` (<60s) or ``Xp YYs/con`` (>=60s)."""
    if (
        seconds_per_catch is None
        or not isinstance(seconds_per_catch, (int, float))
        or isinstance(seconds_per_catch, bool)
        or not math.isfinite(seconds_per_catch)
        or seconds_per_catch <= 0.0
    ):
        return None
    lang = normalize_language(locale)
    spc = float(seconds_per_catch)
    if spc < 60.0:
        return i18n_t("farm_rate.sec_per_catch", lang, sec=f"{spc:.1f}")
    mins, secs = divmod(int(round(spc)), 60)
    return i18n_t("farm_rate.min_sec_per_catch", lang, min=mins, sec=f"{secs:02d}")


@dataclass(frozen=True, slots=True)
class FarmTimerCompletedRun:
    """Immutable completed fauna stopwatch run ready for SQLite persistence."""

    category: str
    started_at: datetime
    ended_at: datetime
    duration_seconds: float
    caught_count: int
    seconds_per_catch: float | None


class FarmTimerController:
    """Per-category fauna stopwatch state machine (Fish / Shore / Insects)."""

    def __init__(self) -> None:
        self.active_category: str | None = None
        self.started_at: datetime | None = None
        self.started_monotonic: float | None = None
        self.caught_count: int = 0

    def elapsed(self, now_monotonic: float) -> float:
        if self.active_category is None or self.started_monotonic is None:
            return 0.0
        return max(0.0, float(now_monotonic) - float(self.started_monotonic))

    def _finish_locked(self, now_wall: datetime, now_monotonic: float) -> FarmTimerCompletedRun | None:
        if self.active_category is None or self.started_at is None or self.started_monotonic is None:
            return None
        dur = max(0.0, float(now_monotonic) - float(self.started_monotonic))
        cnt = int(self.caught_count)
        spc = round(dur / cnt, 2) if (cnt > 0 and dur > 0.0) else None
        run = FarmTimerCompletedRun(
            category=self.active_category,
            started_at=self.started_at,
            ended_at=now_wall,
            duration_seconds=round(dur, 2),
            caught_count=cnt,
            seconds_per_catch=spc,
        )
        self.active_category = None
        self.started_at = None
        self.started_monotonic = None
        self.caught_count = 0
        return run

    def toggle(
        self,
        category: str,
        *,
        now_wall: datetime,
        now_monotonic: float,
    ) -> FarmTimerCompletedRun | None:
        """Start, stop, or switch stopwatch category; returns any completed run."""
        norm = str(category or "").strip().casefold()
        if norm not in FARM_TIMER_CATEGORIES:
            return None
        if self.active_category == norm:
            return self._finish_locked(now_wall, now_monotonic)
        completed = self._finish_locked(now_wall, now_monotonic) if self.active_category is not None else None
        self.active_category = norm
        self.started_at = now_wall
        self.started_monotonic = float(now_monotonic)
        self.caught_count = 0
        return completed

    def finish(self, *, now_wall: datetime, now_monotonic: float) -> FarmTimerCompletedRun | None:
        """Finalize and clear any active stopwatch run (e.g. on exit/session close)."""
        return self._finish_locked(now_wall, now_monotonic)

    def record_event(self, event: ActivityEvent) -> bool:
        """Increment ``caught_count`` when a verified local event matches the active category."""
        if self.active_category is None or not getattr(event, "verified_local", False):
            return False
        mapped = map_activity_to_farm_timer_category(event.event_type, event.category)
        if mapped != self.active_category:
            return False
        qty = event.quantity if (isinstance(event.quantity, int) and event.quantity > 0) else 1
        self.caught_count += qty
        return True

    def reconcile_refined_event(self, prev_event: ActivityEvent, new_event: ActivityEvent) -> bool:
        """Adjust ``caught_count`` when an accepted event's category changes on prefix refinement."""
        if self.active_category is None or not getattr(new_event, "verified_local", False):
            return False
        old_mapped = map_activity_to_farm_timer_category(prev_event.event_type, prev_event.category)
        new_mapped = map_activity_to_farm_timer_category(new_event.event_type, new_event.category)
        if old_mapped == new_mapped:
            return False
        changed = False
        if old_mapped == self.active_category:
            old_qty = prev_event.quantity if (isinstance(prev_event.quantity, int) and prev_event.quantity > 0) else 1
            self.caught_count = max(0, self.caught_count - old_qty)
            changed = True
        if new_mapped == self.active_category:
            new_qty = new_event.quantity if (isinstance(new_event.quantity, int) and new_event.quantity > 0) else 1
            self.caught_count += new_qty
            changed = True
        return changed

    def active_display_parts(
        self,
        now_monotonic: float,
        *,
        locale: str = DEFAULT_LANGUAGE,
    ) -> tuple[str, str]:
        """Return ``(elapsed_mm_ss, pace_per_catch_or_dash)`` for the running timer."""
        if self.active_category is None or self.started_monotonic is None:
            return "", ""
        dur = self.elapsed(now_monotonic)
        elapsed_txt = format_timer_elapsed(dur)
        pace_txt = (
            format_pace_per_catch(dur / float(self.caught_count), locale=locale)
            if (self.caught_count > 0 and dur > 0.0)
            else None
        )
        return elapsed_txt, pace_txt or "—"


def plan_farm_timer_buttons(
    *,
    scale: float = 1.0,
    active_category: str | None = None,
    elapsed_text: str = "",
    pace_text: str = "",
    asset_root: Path | None = None,
    locale: str = DEFAULT_LANGUAGE,
) -> tuple[int, int, tuple[FarmTimerButtonSpec, ...], dict[str, tuple[int, int, int, int]]]:
    """Compute scaled geometry and hit rectangles for the 3 side stopwatch buttons."""
    sc = max(0.55, float(scale))
    pad = max(2, round(3.0 * sc))
    btn_h = max(22, round(27.0 * sc))
    gap = max(3, round(4.5 * sc))
    icon_px = max(11, round(15.0 * sc))
    clock_px = max(10, round(13.0 * sc))
    time_px = max(9, round(11.5 * sc))
    pace_px = max(8, round(10.5 * sc))
    pad_x = max(5, round(6.5 * sc))
    icon_gap = max(3, round(4.0 * sc))
    text_gap = max(4, round(5.5 * sc))
    pace_gap = max(5, round(6.5 * sc))

    def _w(text: str, px: int) -> int:
        if not text:
            return 0
        measured = measure_status_text_width(text, px, asset_root=asset_root, tabular=True, locale=locale)
        return measured if measured is not None else max(12, round(len(text) * px * 0.56))

    icon_map = {
        "fish": "fish",
        "shore_creatures": "shellfish",
        "insects": "insect",
    }
    specs: list[FarmTimerButtonSpec] = []
    hit_rects: dict[str, tuple[int, int, int, int]] = {}
    cursor_x = pad
    for cat in FARM_TIMER_CATEGORIES:
        is_active = active_category == cat
        clock_cx = pad_x + clock_px // 2
        icon_cx = pad_x + clock_px + icon_gap + icon_px // 2
        text_x = pad_x + clock_px + icon_gap + icon_px + text_gap
        if is_active:
            e_txt = elapsed_text or "00:00"
            p_txt = pace_text or "—"
            tw = _w(e_txt, time_px)
            pw = _w(p_txt, pace_px)
            pace_x = text_x + tw + pace_gap
            btn_w = pace_x + pw + pad_x
        else:
            e_txt = ""
            p_txt = ""
            pace_x = 0
            btn_w = pad_x + clock_px + icon_gap + icon_px + pad_x
        spec = FarmTimerButtonSpec(
            category=cat,
            left=cursor_x,
            top=pad,
            width=btn_w,
            height=btn_h,
            active=is_active,
            elapsed_text=e_txt,
            pace_text=p_txt,
            label="",
            icon_key=icon_map[cat],
            clock_cx=clock_cx,
            icon_cx=icon_cx,
            text_x=text_x,
            pace_x=pace_x,
            time_px=time_px,
            pace_px=pace_px,
            label_px=pace_px,
            icon_px=icon_px,
        )
        specs.append(spec)
        hit_rects[cat] = (cursor_x, pad, cursor_x + btn_w, pad + btn_h)
        cursor_x += btn_w + gap
    total_w = max(1, cursor_x - gap + pad)
    total_h = btn_h + 2 * pad
    return total_w, total_h, tuple(specs), hit_rects


_FAUNA_DOCK_ICON_KEYS: dict[str, str] = {
    "fish": "fish",
    "shore_creatures": "shellfish",
    "insects": "insect",
}


def plan_hud_dock(
    *,
    scale: float = 1.0,
    side: str = DEFAULT_FARM_TIMER_SIDE,
    show_speed: bool = True,
    show_goal: bool = True,
    speed_active_category: str | None = None,
    speed_elapsed_text: str = "",
    speed_menu_open: bool = False,
    goal_menu_open: bool = False,
    goal_enabled_categories: tuple[str, ...] | set[str] | list[str] = (),
    goal_completed_categories: tuple[str, ...] | set[str] | list[str] = (),
    asset_root: Path | None = None,
    locale: str = DEFAULT_LANGUAGE,
) -> tuple[int, int, tuple[HudDockItemSpec, ...], dict[str, tuple[int, int, int, int]]]:
    """Compute scaled geometry and hit rectangles for the vertical 2-circular-icon dock.

    Top row: Speed (Farm Timer) circular button (or compact running pill ``[clock][cat][MM:SS]``).
    Bottom row: Goal (Farm Goal) circular button (multi-select fauna goal toggle flyout).
    Horizontal flyouts expand away from the Status Bar (leftward when ``side='left'``,
    rightward when ``side='right'``).
    """
    if not show_speed and not show_goal:
        return 0, 0, (), {}
    sc = max(0.55, float(scale))
    norm_side = normalize_farm_timer_side(side)
    pad = max(2, round(3.0 * sc))
    circle_d = max(22, round(28.0 * sc))
    row_gap = max(4, round(5.5 * sc))
    menu_gap = max(4, round(6.0 * sc))
    chip_size = max(20, round(24.0 * sc))
    chip_gap = max(3, round(4.0 * sc))
    tray_pad_x = max(4, round(5.0 * sc))
    tray_pad_y = max(2, round(2.5 * sc))
    tray_h = chip_size + 2 * tray_pad_y
    tray_w = 2 * tray_pad_x + 3 * chip_size + 2 * chip_gap
    row_h = max(circle_d, tray_h)
    icon_px = max(11, round(15.5 * sc))
    chip_icon_px = max(12, round(chip_size * 0.76))
    circle_icon_px = max(12, round(circle_d * 0.62))
    time_px = max(9, round(11.8 * sc))

    def _w(text: str, px: int) -> int:
        if not text:
            return 0
        measured = measure_status_text_width(text, px, asset_root=asset_root, tabular=True, locale=locale)
        return measured if measured is not None else max(12, round(len(text) * px * 0.56))

    enabled_goals = {c for c in goal_enabled_categories if c in FARM_GOAL_CATEGORIES}
    completed_goals = {c for c in goal_completed_categories if c in FARM_GOAL_CATEGORIES}

    speed_running = speed_active_category in FARM_TIMER_CATEGORIES
    if speed_running:
        e_txt = speed_elapsed_text or "00:00"
        pill_pad_x = max(6, round(7.5 * sc))
        clock_px = max(11, round(15.0 * sc))
        div_gap = max(4, round(5.0 * sc))
        icon_gap = max(3, round(4.5 * sc))
        tw = _w(e_txt, time_px)
        clock_cx = pill_pad_x + clock_px // 2
        divider_x = pill_pad_x + clock_px + div_gap
        icon_cx = divider_x + div_gap + icon_px // 2
        text_x = divider_x + div_gap + icon_px + icon_gap
        speed_anchor_w = max(circle_d, text_x + tw + pill_pad_x)
    else:
        e_txt = ""
        clock_cx = icon_cx = text_x = divider_x = 0
        speed_anchor_w = circle_d

    row_widths: list[int] = []
    if show_speed:
        row_widths.append(speed_anchor_w + ((menu_gap + tray_w) if speed_menu_open else 0))
    if show_goal:
        row_widths.append(circle_d + ((menu_gap + tray_w) if goal_menu_open else 0))
    total_w = max(1, max(row_widths) + 2 * pad)

    rows_count = int(show_speed) + int(show_goal)
    total_h = 2 * pad + rows_count * row_h + (row_gap if rows_count == 2 else 0)

    specs: list[HudDockItemSpec] = []
    hit_rects: dict[str, tuple[int, int, int, int]] = {}
    row_top = pad

    def _add_tray(top_y: int, anchor_left: int, anchor_w: int, prefix: str, active_cats: set[str], done_cats: set[str]) -> None:
        tray_top = top_y + (row_h - tray_h) // 2
        if norm_side == "left":
            tray_left = anchor_left - menu_gap - tray_w
        else:
            tray_left = anchor_left + anchor_w + menu_gap
        specs.append(HudDockItemSpec(
            action_id=f"{prefix}_tray",
            kind="menu_tray",
            left=tray_left,
            top=tray_top,
            width=tray_w,
            height=tray_h,
        ))
        cx = tray_left + tray_pad_x
        cy = tray_top + tray_pad_y
        for cat in FARM_TIMER_CATEGORIES:
            aid = f"{prefix}_cat:{cat}"
            specs.append(HudDockItemSpec(
                action_id=aid,
                kind="menu_chip",
                left=cx,
                top=cy,
                width=chip_size,
                height=chip_size,
                icon_key=_FAUNA_DOCK_ICON_KEYS[cat],
                active=(cat in active_cats),
                completed=(cat in done_cats),
                icon_px=chip_icon_px,
            ))
            hit_rects[aid] = (cx, cy, cx + chip_size, cy + chip_size)
            cx += chip_size + chip_gap

    if show_speed:
        btn_top = row_top + (row_h - circle_d) // 2
        anchor_left = (total_w - pad - speed_anchor_w) if norm_side == "left" else pad
        if speed_menu_open:
            _add_tray(
                row_top, anchor_left, speed_anchor_w, "speed",
                {speed_active_category} if speed_running and speed_active_category else set(),
                set(),
            )
        if speed_running and speed_active_category is not None:
            specs.append(HudDockItemSpec(
                action_id="speed_running",
                kind="running_pill",
                left=anchor_left,
                top=btn_top,
                width=speed_anchor_w,
                height=circle_d,
                icon_key="stopwatch",
                secondary_icon_key=_FAUNA_DOCK_ICON_KEYS[speed_active_category],
                text=e_txt,
                active=True,
                menu_open=speed_menu_open,
                clock_cx=clock_cx,
                icon_cx=icon_cx,
                text_x=text_x,
                icon_px=icon_px,
                text_px=time_px,
                divider_x=divider_x,
            ))
            hit_rects["speed_trigger"] = (anchor_left, btn_top, anchor_left + divider_x, btn_top + circle_d)
            hit_rects["speed_running_stop"] = (anchor_left + divider_x + 1, btn_top, anchor_left + speed_anchor_w, btn_top + circle_d)
        else:
            specs.append(HudDockItemSpec(
                action_id="speed_trigger",
                kind="circle_btn",
                left=anchor_left,
                top=btn_top,
                width=circle_d,
                height=circle_d,
                icon_key="stopwatch",
                active=False,
                menu_open=speed_menu_open,
                icon_px=circle_icon_px,
            ))
            hit_rects["speed_trigger"] = (anchor_left, btn_top, anchor_left + circle_d, btn_top + circle_d)
        row_top += row_h + row_gap

    if show_goal:
        btn_top = row_top + (row_h - circle_d) // 2
        anchor_left = (total_w - pad - circle_d) if norm_side == "left" else pad
        if goal_menu_open:
            _add_tray(row_top, anchor_left, circle_d, "goal", enabled_goals, completed_goals)
        all_done = bool(enabled_goals) and enabled_goals.issubset(completed_goals)
        specs.append(HudDockItemSpec(
            action_id="goal_trigger",
            kind="circle_btn",
            left=anchor_left,
            top=btn_top,
            width=circle_d,
            height=circle_d,
            icon_key="goal",
            active=bool(enabled_goals),
            completed=all_done,
            menu_open=goal_menu_open,
            icon_px=circle_icon_px,
        ))
        hit_rects["goal_trigger"] = (anchor_left, btn_top, anchor_left + circle_d, btn_top + circle_d)

    return total_w, total_h, tuple(specs), hit_rects


def plan_status_watermark_rect(
    status_rect: tuple[int, int, int, int] | None = None,
    *,
    wm_size: tuple[int, int],
    scale: float = 1.0,
    origin_x: int = 0,
    origin_y: int = 0,
    screen_width: int = 1920,
    screen_height: int = 1080,
    scene_rect: Rect | None = None,
    uid_roi_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Place the slim ``[Logo A1] LongLeo`` watermark at the bottom-right corner left of ``UID:``.

    Uses the exact same ``bottom_right`` Unity CanvasScaler ``Expand`` anchor as
    ``default_uid_roi()`` so the watermark aligns cleanly with the game's ``UID:``
    text line across all aspect ratios/resolutions while remaining strictly to the
    left of the UID OCR ROI (0px overlap) and well clear of the centered Status Bar
    and 3 side stopwatch buttons.
    """
    del status_rect
    wm_w, wm_h = max(1, int(wm_size[0])), max(1, int(wm_size[1]))
    sc_rect = scene_rect if scene_rect is not None else Rect(0, 0, max(1, int(screen_width)), max(1, int(screen_height)))
    if uid_roi_rect is None:
        from .live import default_uid_roi

        ux, uy, uw, uh = default_uid_roi().map_to(max(1, sc_rect.width), max(1, sc_rect.height))
        uid_left = int(origin_x + sc_rect.x + ux)
        uid_top = int(origin_y + sc_rect.y + uy)
        uid_h = int(uh)
    else:
        uid_left = int(uid_roi_rect[0])
        uid_top = int(uid_roi_rect[1])
        uid_h = max(1, int(uid_roi_rect[3]))

    wm_scale = max(0.55, float(scale) if scale > 0 else (uid_h / 27.0))
    gap_x = max(6, round(10.0 * wm_scale))
    uid_text_cy = float(uid_top) + (0.53 * float(uid_h))
    wx = uid_left - gap_x - wm_w
    wy = round(uid_text_cy - (wm_h / 2.0))

    min_x = int(origin_x + sc_rect.x + 4)
    max_x = max(min_x, uid_left - gap_x - wm_w)
    wx = max(min_x, min(max_x, wx))

    min_y = int(origin_y + sc_rect.y + 2)
    max_y = max(min_y, int(origin_y + sc_rect.y + sc_rect.height) - wm_h - 2)
    wy = max(min_y, min(max_y, wy))
    return int(wx), int(wy), int(wm_w), int(wm_h)


def plan_uid_mask_rect(
    *,
    origin_x: int = 0,
    origin_y: int = 0,
    screen_width: int = 1920,
    screen_height: int = 1080,
    scene_rect: Rect | None = None,
    uid_roi_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Return screen-space ``(x, y, width, height)`` covering 100% of the bottom-right UID ROI.

    Uses the exact ``bottom_right`` Unity CanvasScaler ``Expand`` mapping of
    ``default_uid_roi()`` so the opaque ``UID: ••••••••`` pill completely covers
    real UID digits at every resolution while never touching the Watermark to its
    left or the action icons above.
    """
    sc_rect = scene_rect if scene_rect is not None else Rect(0, 0, max(1, int(screen_width)), max(1, int(screen_height)))
    if uid_roi_rect is None:
        from .live import default_uid_roi

        ux, uy, uw, uh = default_uid_roi().map_to(max(1, sc_rect.width), max(1, sc_rect.height))
        mx = int(origin_x + sc_rect.x + ux)
        my = int(origin_y + sc_rect.y + uy)
        mw = max(1, int(uw))
        mh = max(1, int(uh))
    else:
        mx, my, mw, mh = (int(uid_roi_rect[0]), int(uid_roi_rect[1]), max(1, int(uid_roi_rect[2])), max(1, int(uid_roi_rect[3])))

    min_x = int(origin_x + sc_rect.x)
    max_x = max(min_x, int(origin_x + sc_rect.x + sc_rect.width) - mw)
    mx = max(min_x, min(max_x, mx))
    min_y = int(origin_y + sc_rect.y)
    max_y = max(min_y, int(origin_y + sc_rect.y + sc_rect.height) - mh)
    my = max(min_y, min(max_y, my))
    return int(mx), int(my), int(mw), int(mh)


@dataclass(frozen=True, slots=True)
class SessionGoalProgress:
    """Verified progress snapshot for the optional Session Goal bar on the Status Bar."""

    metric: str
    current: int
    target: int
    ratio: float
    completed: bool
    label: str


def compute_session_goal(
    *,
    metric: str,
    target: int,
    counts: Mapping[str, Any],
    coins_total: int | None,
    stamina_spent: int | None,
    locale: str = DEFAULT_LANGUAGE,
) -> SessionGoalProgress:
    """Compute clamped progress and compact localized label for a Session Goal."""
    norm_metric = normalize_session_goal_metric(metric)
    norm_target = normalize_session_goal_target(target)
    lang = normalize_language(locale)

    def _count_sum(keys: tuple[str, ...]) -> int:
        total = 0
        for k in keys:
            raw = str(counts.get(k, "")).strip()
            if re.fullmatch(r"[0-9]+", raw):
                total += int(raw)
        return total

    if norm_metric == "fish":
        current = _count_sum(("fish",))
    elif norm_metric == "coins":
        current = coins_total if type(coins_total) is int and coins_total > 0 else 0
    elif norm_metric == "stamina":
        current = stamina_spent if type(stamina_spent) is int and stamina_spent > 0 else 0
    else:
        current = _count_sum(("fish", "shellfish", "sea_creatures", "insect", "insects"))

    ratio = min(1.0, max(0.0, float(current) / float(norm_target)))
    completed = current >= norm_target

    def _fmt_num(val: int) -> str:
        return f"{val:,}".replace(",", ".") if lang == "vi" else f"{val:,}"

    if norm_metric == "coins":
        if lang == "vi":
            label = f"{_fmt_num(current)}/{_fmt_num(norm_target)} xu"
        else:
            label = f"{_fmt_num(current)}/{_fmt_num(norm_target)} {i18n_t('status_bar.coins', lang)}"
    elif norm_metric == "stamina":
        label = f"⚡ {_fmt_num(current)}/{_fmt_num(norm_target)}"
    else:
        label = f"{_fmt_num(current)}/{_fmt_num(norm_target)}"

    return SessionGoalProgress(
        metric=norm_metric,
        current=current,
        target=norm_target,
        ratio=ratio,
        completed=completed,
        label=label,
    )


def compute_farm_goals(
    farm_goals: Mapping[str, Mapping[str, Any]] | None,
    *,
    counts: Mapping[str, Any],
    locale: str = DEFAULT_LANGUAGE,
) -> tuple[SessionGoalProgress, ...]:
    """Compute independent progress items for all enabled multi-select fauna goals."""
    normalized = normalize_farm_goals(farm_goals)
    lang = normalize_language(locale)

    def _count_sum(keys: tuple[str, ...]) -> int:
        total = 0
        for k in keys:
            raw = str(counts.get(k, "")).strip()
            if re.fullmatch(r"[0-9]+", raw):
                total += int(raw)
        return total

    def _fmt_num(val: int) -> str:
        return f"{val:,}".replace(",", ".") if lang == "vi" else f"{val:,}"

    aliases_by_cat = {
        "fish": ("fish",),
        "shore_creatures": ("shellfish", "sea_creatures", "shore_creatures"),
        "insects": ("insect", "insects"),
    }
    results: list[SessionGoalProgress] = []
    for cat in FARM_GOAL_CATEGORIES:
        entry = normalized.get(cat)
        if not isinstance(entry, dict) or not bool(entry.get("enabled", False)):
            continue
        target = normalize_session_goal_target(entry.get("target", DEFAULT_FARM_GOAL_TARGET))
        current = _count_sum(aliases_by_cat[cat])
        ratio = min(1.0, max(0.0, float(current) / float(target)))
        completed = current >= target
        results.append(SessionGoalProgress(
            metric=cat,
            current=current,
            target=target,
            ratio=ratio,
            completed=completed,
            label=f"{_fmt_num(current)}/{_fmt_num(target)}",
        ))
    return tuple(results)


@dataclass(frozen=True, slots=True)
class StatusSections:
    """Typed status-bar contract; each section has an independent source.

    Gather keys are deliberately an allowlist so planting, flower trees, seeds
    and mine points cannot appear as harvests.
    """

    clock: str = "not_observed"
    playtime: str = "not_observed"
    playtime_today: str = "not_observed"
    elapsed_seconds: float | None = None
    stamina_spent: int | None = None
    stamina_current: int | None = None
    stamina_spent_today: int | None = None
    coins_total: int | None = None
    coins_unpriced_count: int = 0
    server_day_key: str | None = None
    fauna_counts: Mapping[str, Any] = field(default_factory=dict)
    gather_counts: Mapping[str, Any] = field(default_factory=dict)
    catch_notification: StatusNotification | None = None


@dataclass(frozen=True, slots=True)
class OverlayViewModel:
    """Text and values displayed by the compact panel."""

    session_state: str
    current_fish: str
    catch_count: str
    stamina_before: str
    stamina_after: str
    stamina_delta: str
    food_item: str
    food_count: str
    confidence: str
    status: str
    frame_id: str = ""
    regions: Mapping[str, tuple[int, int, int, int]] = field(default_factory=dict)
    frame_width: int | None = None
    frame_height: int | None = None
    catch_name: str = "—"
    catch_icon: str = "—"
    catch_category: str = "—"
    catch_habitat: str = "—"
    catch_confidence: str = "—"
    catch_status: str = "not_observed"
    catch_ownership: str = "unknown"
    catch_display_state: str = "current"
    catch_diagnostic: str = ""
    result_evidence: bool | None = None
    catch_stamina: str = "—"
    catch_food: str = "—"
    session_total_events: str = "—"
    session_total_items: str = "—"
    session_total_stamina_delta: str = "—"
    session_total_food: str = "—"
    intelligence_state: str = ""
    state_since: str = ""
    context: str = ""
    evidence_lines: tuple[str, ...] = ()
    candidate_names: tuple[str, ...] = ()
    advice_lines: tuple[str, ...] = ()
    degraded_reasons: tuple[str, ...] = ()
    raw_evidence: Any = None
    provenance: Mapping[str, Any] = field(default_factory=dict)
    current_fish_target: str | None = None
    current_fish_target_status: str = "not_observed"
    scene_state: str = "not_observed"
    shadow_quality: str = "unknown"
    shadow_confidence: float = 0
    hud_confidence: float = 0
    activity_monitor_elapsed: str = "not_observed"
    activity_playtime: str = "not_observed"
    activity_playtime_today: str = "not_observed"
    activity_elapsed_seconds: float | None = None
    activity_clock: str = "not_observed"
    activity_lifetime: str = "unavailable"
    activity_counts: Mapping[str, str] = field(default_factory=dict)
    activity_tiers: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    activity_stamina_spent: int | None = None
    activity_stamina_current: int | None = None
    activity_stamina_spent_today: int | None = None
    activity_coins_total: int | None = None
    activity_coins_unpriced_count: int = 0
    activity_provenance: Mapping[str, str] = field(default_factory=dict)
    activity_counters_hidden: bool = False
    activity_notification: StatusNotification | None = None
    status_sections: StatusSections | None = None
    telemetry: Mapping[str, Any] = field(default_factory=dict)
    telemetry_enabled: bool = False

    @property
    def current_target(self) -> str | None:
        """Compatibility alias for callers that call the field a target."""
        return self.current_fish_target

    @classmethod
    def from_observation(
        cls,
        observation: FishingObservation,
        catch_event=None,
        session_totals=None,
        *,
        catch_held: bool = False,
        result_evidence: bool | None = None,
        current_fish_target: str | None = None,
        current_fish_target_status: str = "not_observed",
        dashboard: Mapping[str, Any] | None = None,
    ) -> "OverlayViewModel":
        def value(number: int | None, missing: str = "—") -> str:
            return missing if number is None else str(number)

        unavailable = "unavailable (no result-panel evidence)"

        if observation.status is ObserverStatus.WAITING:
            state = "WAITING"
        elif observation.status is ObserverStatus.DEGRADED:
            state = "DEGRADED"
        else:
            state = "ACTIVE"
        status = observation.status.value
        if observation.message:
            status = f"{status}: {observation.message}"
        recognized_event = catch_event if catch_event and catch_event.observation_status == "recognized" else None
        catch_name = "—"
        if catch_event and catch_event.observation_status == "recognized":
            catch_name = catch_event.canonical_name or catch_event.display_name or "—"
        catch_icon = (catch_event.icon_key or catch_event.icon_hash or "—") if catch_event else "—"
        catch_category = catch_event.category or "—" if catch_event else "—"
        catch_habitat = (
            catch_event.habitat
            if recognized_event and isinstance(getattr(catch_event, "habitat", None), str)
            and catch_event.habitat.strip()
            else "—"
        )
        catch_confidence = f"{catch_event.confidence:.2%}" if catch_event else "—"
        catch_status = catch_event.observation_status if catch_event else "not_observed"
        catch_stamina = "—"
        catch_food = "—"
        if catch_event:
            if catch_event.stamina_before is not None or catch_event.stamina_after is not None:
                before = "—" if catch_event.stamina_before is None else str(catch_event.stamina_before)
                after = "—" if catch_event.stamina_after is None else str(catch_event.stamina_after)
                catch_stamina = f"{before} -> {after}"
            if catch_event.food_item or catch_event.food_count is not None:
                catch_food = f"{catch_event.food_item or '—'} x{catch_event.food_count if catch_event.food_count is not None else '—'}"
        totals = session_totals or {}
        dashboard = dashboard or {}
        coins_data = dashboard.get("coins")
        if isinstance(coins_data, Mapping):
            raw_coins_total = coins_data.get("total")
            raw_coins_unpriced = coins_data.get("unpriced_count", 0)
        else:
            raw_coins_total = coins_data
            raw_coins_unpriced = 0
        coins_total = raw_coins_total if type(raw_coins_total) is int and raw_coins_total >= 0 else None
        coins_unpriced_count = raw_coins_unpriced if type(raw_coins_unpriced) is int and raw_coins_unpriced >= 0 else 0
        total_delta = totals.get("stamina_delta")
        current_fish = (
            recognized_event.display_name or recognized_event.canonical_name
            if recognized_event else observation.current_fish
        ) or "—"
        catch_count = (
            recognized_event.catch_count
            if recognized_event and recognized_event.catch_count is not None
            else observation.catch_count
        )
        stamina_before = observation.stamina_before
        stamina_after = observation.stamina_after
        if recognized_event:
            stamina_before = stamina_before if stamina_before is not None else recognized_event.stamina_before
            stamina_after = stamina_after if stamina_after is not None else recognized_event.stamina_after
        observed_food_item = observation.food_item
        observed_food_count = observation.food_count
        if recognized_event:
            observed_food_item = observed_food_item or recognized_event.food_item
            observed_food_count = observed_food_count if observed_food_count is not None else recognized_event.food_count
        observed_delta = (
            stamina_after - stamina_before
            if stamina_before is not None and stamina_after is not None else None
        )
        def total_text(key: str) -> str:
            value_ = totals.get(key)
            if value_ is None:
                return "unavailable (no persisted event evidence)" if result_evidence is not None else "—"
            return str(value_)

        if result_evidence is False:
            current_fish = unavailable
            catch_count_text = unavailable
            stamina_before_text = unavailable
            stamina_after_text = unavailable
            stamina_delta_text = unavailable
            food_item_text = unavailable
            food_count_text = unavailable
        else:
            catch_count_text = value(
                catch_count,
                "unavailable (no count evidence)" if result_evidence is True else "—",
            )
            stamina_before_text = value(
                stamina_before,
                "unavailable (no stamina ROI evidence)" if result_evidence is True else "—",
            )
            stamina_after_text = value(
                stamina_after,
                "unavailable (no stamina ROI evidence)" if result_evidence is True else "—",
            )
            stamina_delta_text = (
                "unavailable (no stamina ROI evidence)"
                if observed_delta is None and result_evidence is True
                else ("—" if observed_delta is None else f"{observed_delta:+g}")
            )
            food_item_text = observed_food_item or (
                "unavailable (no food ROI evidence)" if result_evidence is True else "—"
            )
            food_count_text = value(
                observed_food_count,
                "unavailable (no food ROI evidence)" if result_evidence is True else "—",
            )

        return cls(
            session_state=state,
            current_fish=current_fish or "—",
            catch_count=catch_count_text,
            stamina_before=stamina_before_text,
            stamina_after=stamina_after_text,
            stamina_delta=stamina_delta_text,
            food_item=food_item_text,
            food_count=food_count_text,
            confidence=f"{observation.confidence:.0%}",
            status=status,
            frame_id=observation.frame_id or "",
            regions=observation.regions,
            frame_width=observation.frame_width,
            frame_height=observation.frame_height,
            catch_name=catch_name,
            catch_icon=catch_icon,
            catch_category=catch_category,
            catch_habitat=catch_habitat,
            catch_confidence=catch_confidence,
            catch_status=catch_status,
            catch_ownership=getattr(catch_event, "ownership", "unknown") if catch_event else "unknown",
            catch_display_state="held" if catch_held else "current",
            catch_diagnostic=(catch_event.diagnostics or "") if catch_event else "",
            result_evidence=result_evidence,
            catch_stamina=catch_stamina,
            catch_food=catch_food,
            session_total_events=total_text("catch_count"),
            session_total_items=total_text("total_items"),
            session_total_stamina_delta=(
                "unavailable (no persisted event evidence)"
                if total_delta is None and result_evidence is not None
                else ("—" if total_delta is None else f"{total_delta:+g}")
            ),
            session_total_food=total_text("food_count"),
            current_fish_target=(
                current_fish_target.strip()
                if isinstance(current_fish_target, str) and current_fish_target.strip()
                else None
            ),
            current_fish_target_status=(
                current_fish_target_status if current_fish_target_status in
                {"not_observed", "recognized", "catalog_unresolved"} else "not_observed"
            ),
            activity_monitor_elapsed=str(dashboard.get("monitor_session_elapsed", dashboard.get("elapsed", "not_observed"))),
            activity_playtime=str(dashboard.get("playtime", "not_observed")),
            activity_playtime_today=str(dashboard.get("playtime_today", "not_observed")),
            activity_elapsed_seconds=(
                float(dashboard["elapsed_seconds"])
                if isinstance(dashboard.get("elapsed_seconds"), (int, float)) and not isinstance(dashboard.get("elapsed_seconds"), bool)
                else None
            ),
            activity_clock=str(dashboard.get("clock", "not_observed")),
            activity_lifetime=str(dashboard.get("lifetime", "unavailable")),
            activity_counts=dict(dashboard.get("counts", {})),
            activity_tiers=dashboard.get("tiers", {}),
            activity_stamina_spent=dashboard.get("stamina", {}).get(
                "spent_today", dashboard.get("stamina", {}).get("spent")
            ),
            activity_stamina_current=dashboard.get("stamina", {}).get("stamina_current"),
            activity_stamina_spent_today=dashboard.get("stamina", {}).get("spent_today"),
            activity_coins_total=coins_total,
            activity_coins_unpriced_count=coins_unpriced_count,
            activity_provenance=dict(dashboard.get("provenance", {})),
            activity_counters_hidden=bool(dashboard.get("counters_hidden")),
            activity_notification=dashboard.get("notification"),
            status_sections=StatusSections(
                clock=str(dashboard.get("clock", "not_observed")),
                playtime=str(dashboard.get("playtime", "not_observed")),
                playtime_today=str(dashboard.get("playtime_today", "not_observed")),
                elapsed_seconds=(
                    float(dashboard["elapsed_seconds"])
                    if isinstance(dashboard.get("elapsed_seconds"), (int, float)) and not isinstance(dashboard.get("elapsed_seconds"), bool)
                    else None
                ),
                stamina_spent=(dashboard.get("stamina", {}) or {}).get(
                    "spent_today", (dashboard.get("stamina", {}) or {}).get("spent")
                ),
                stamina_current=(dashboard.get("stamina", {}) or {}).get("stamina_current"),
                stamina_spent_today=(dashboard.get("stamina", {}) or {}).get("spent_today"),
                coins_total=coins_total,
                coins_unpriced_count=coins_unpriced_count,
                server_day_key=(dashboard.get("stamina", {}) or {}).get("server_day_key"),
                fauna_counts={key: value for key, value in dict(dashboard.get("counts", {})).items()
                              if key in {"fish", "shellfish", "sea_creatures", "insect", "insects"}},
                gather_counts={key: value for key, value in dict(dashboard.get("counts", {})).items()
                               if key in {"flower_harvest", "fruit_harvest", "crop_harvest", "gather_flower",
                                          "gather_fruit", "gather_crop", "gather_wood", "gather_sap",
                                          "gather_ore", "gather_shell", "gather_coral", "gather_coral_branch",
                                          "gather_mushroom", "gather_weed"}},
                catch_notification=dashboard.get("notification"),
            ),
            telemetry=dict(dashboard.get("telemetry", {})),
            telemetry_enabled=bool(dashboard.get("telemetry_enabled", False)),
        )

    @classmethod
    def from_intelligence(cls, snapshot) -> "OverlayViewModel":
        """Create a display-only model from a read-only intelligence snapshot."""
        state = snapshot.state
        context = snapshot.context
        detections = snapshot.detections
        plan = snapshot.plan
        evidence = tuple(
            f"{item.kind}: {'detected' if item.detected else 'not_observed'} "
            f"({item.confidence:.0%})" + (" [stable]" if item.stable else "")
            for item in detections
        )
        return cls(
            session_state=state.state.value.upper(), current_fish="—", catch_count="—",
            stamina_before="—", stamina_after="—", stamina_delta="—", food_item="—", food_count="—",
            confidence=f"{context.confidence:.0%}", status="degraded" if snapshot.degraded_reasons else "advisory",
            intelligence_state=state.state.value, state_since=state.state_since.isoformat(),
            context=context.context.value, evidence_lines=evidence,
            candidate_names=tuple(item.name for item in plan.candidates), advice_lines=plan.next_best_advice,
            degraded_reasons=snapshot.degraded_reasons,
            raw_evidence=snapshot.raw_evidence, provenance=snapshot.provenance,
            current_fish_target=None,
        )


@dataclass(frozen=True, slots=True)
class OverlayRender:
    """Renderer output that a host UI can draw without game integration."""

    panel: Rect
    reserved_regions: Mapping[str, Rect]
    lines: tuple[str, ...]
    logical_lines: tuple[str, ...] = ()
    surface: str = "fishing"
    status_chips: tuple[tuple[str, str, str, str], ...] = ()
    accent: str | None = None
    asset_path: str | None = None
    scale: float = 1.0
    accent_line: int | None = None
    compact_activity: bool = False
    activity_badge: object | None = None
    activity_icon: str | None = None
    activity_category: str | None = None
    activity_meta_chips: tuple[tuple[str, str], ...] = ()
    activity_tier: str | None = None
    activity_sprite_key: str | None = None
    status_notification: StatusNotification | None = None
    status_rows: tuple[tuple[tuple[str, str, str, str], ...], ...] = ()
    goal_progress: SessionGoalProgress | None = None
    goal_progresses: tuple[SessionGoalProgress, ...] = ()

    def to_text(self) -> str:
        return "\n".join(self.logical_lines or self.lines)


class OverlayRenderer:
    """Render an :class:`OverlayViewModel` into deterministic text lines."""

    def __init__(self, layout: OverlayLayout) -> None:
        self.layout = layout

    @property
    def _line_width(self) -> int:
        """Pixel-safe character budget for the fixed-size Tk text font.

        Tk's proportional Segoe UI glyphs are wider than the old six-pixel
        estimate for long mixed-case diagnostics. Keep a deliberate margin so
        wrapped lines never reach the canvas edge and get clipped.
        """
        return max(32, (self.layout.panel.width - 32) // 8)

    def _wrap_lines(self, lines: tuple[str, ...]) -> tuple[str, ...]:
        """Wrap instead of truncating long diagnostics or aggregate lines."""
        wrapped: list[str] = []
        for line in lines:
            parts = textwrap.wrap(
                line,
                width=self._line_width,
                break_long_words=True,
                break_on_hyphens=False,
                replace_whitespace=False,
                drop_whitespace=True,
            )
            wrapped.extend(parts or [""])
        return tuple(wrapped)

    @staticmethod
    def _short_value(value: str) -> str:
        """Collapse verbose evidence reasons for the on-game surface."""
        if not value or value.startswith("unavailable") or value == "—":
            return "unavailable"
        return value

    def _compact_idle_lines(self, view_model: OverlayViewModel) -> tuple[str, ...]:
        """Keep the game-facing idle surface quiet; diagnostics stay in logs."""
        lines = [
            *self._activity_dashboard_lines(view_model),
            f"Phiên / Session: {view_model.session_state}",
            f"Status: {view_model.status}",
        ]
        if view_model.current_fish_target:
            lines.insert(1, f"Cá đang câu / Current fish: {view_model.current_fish_target}")
        return tuple(lines)

    def _activity_dashboard_lines(self, view_model: OverlayViewModel) -> tuple[str, ...]:
        """Render evidence-gated activity counts in a compact horizontal band."""
        counts = view_model.activity_counts

        def count(key: str, label: str) -> str:
            value = counts.get(key, "not_observed")
            provenance = view_model.activity_provenance.get(key, "no ROI/OCR event evidence")
            return f"{label}={value} [{provenance}]"

        return (
            f"Theo dõi={view_model.activity_monitor_elapsed} | Giờ={view_model.activity_clock} | Chơi={view_model.activity_playtime} | Tiêu hao thể lực={view_model.activity_stamina_spent if view_model.activity_stamina_spent is not None else 'not_observed'}",
            " | ".join((
                count("fish", "Cá"), count("shellfish", "Sinh vật biển"), count("insect", "Côn trùng"),
            )),
            " | ".join((
                count("gather_wood", "Gỗ"), count("gather_sap", "Nhựa cây"), count("gather_ore", "Quặng"),
                count("gather_fruit", "Trái cây"), count("flower_harvest", "Hoa thu hoạch"),
                count("gather_shell", "Vỏ sò"), count("gather_coral", "San hô"),
                count("gather_mushroom", "Nấm"), count("gather_weed", "Cỏ dại"),
                count("gather_crop", "Cây trồng"),
            )),
        )

    def _recognized_lines(self, view_model: OverlayViewModel) -> tuple[str, ...]:
        """Render recognized data and concise markers for missing fields."""
        lines = [
            *self._activity_dashboard_lines(view_model),
            f"Phiên / Session: {view_model.session_state}",
            *(([f"Cá đang câu / Current fish: {view_model.current_fish_target}"] if view_model.current_fish_target else [])),
            f"Cá / Fish: {self._short_value(view_model.current_fish)}",
            f"Độ tin cậy / Confidence: {view_model.confidence}",
            f"Trạng thái / Status: {view_model.status}",
            f"Bắt được / Catch: {self._short_value(view_model.catch_name)}",
            f"Nhóm / Catch Category: {self._short_value(view_model.catch_category)}",
            f"Nơi sinh sống / Habitat: {self._short_value(view_model.catch_habitat)}",
            f"Tin cậy kết quả / Catch Confidence: {self._short_value(view_model.catch_confidence)}",
            f"Trạng thái bắt / Catch Status: {view_model.catch_status}",
        ]
        if view_model.catch_display_state == "held":
            lines.append("Catch Display: held from last recognized event")
        if not (view_model.catch_diagnostic or "").startswith("optional metrics unavailable"):
            lines[3:3] = [
                f"Lượt bắt / Catches: {self._short_value(view_model.catch_count)}",
                f"Thể lực / Stamina: {self._short_value(view_model.stamina_before)} -> {self._short_value(view_model.stamina_after)} (delta {self._short_value(view_model.stamina_delta)})",
                f"Mồi / Food: {self._short_value(view_model.food_item)} x{self._short_value(view_model.food_count)}",
            ]
            lines.append(
                "Tổng phiên / Session totals: "
                f"events={self._short_value(view_model.session_total_events)} "
                f"items={self._short_value(view_model.session_total_items)} "
                f"stamina delta={self._short_value(view_model.session_total_stamina_delta)} "
                f"food={self._short_value(view_model.session_total_food)}"
            )
        if view_model.catch_icon and view_model.catch_icon != "—":
            lines.insert(8, f"Biểu tượng / Catch Icon: {view_model.catch_icon}")
        return tuple(lines)

    def render(self, view_model: OverlayViewModel) -> OverlayRender:
        if view_model.result_evidence is False:
            compact = self._compact_idle_lines(view_model)
            return OverlayRender(self.layout.panel, self.layout.reserved, self._wrap_lines(compact), compact)
        if view_model.result_evidence is True:
            recognized = self._recognized_lines(view_model)
            return OverlayRender(self.layout.panel, self.layout.reserved, self._wrap_lines(recognized), recognized)
        base_lines = (
            *self._activity_dashboard_lines(view_model),
            f"Phiên / Session: {view_model.session_state}",
            *(([f"Cá đang câu / Current fish: {view_model.current_fish_target}"] if view_model.current_fish_target else [])),
            f"Cá / Fish: {view_model.current_fish}",
            f"Lượt bắt / Catches: {view_model.catch_count}",
            (
                "Thể lực / Stamina: "
                f"{view_model.stamina_before} -> {view_model.stamina_after} "
                f"(delta {view_model.stamina_delta})"
            ),
            f"Mồi / Food: {view_model.food_item} x{view_model.food_count}",
            f"Độ tin cậy / Confidence: {view_model.confidence}",
            f"Trạng thái / Status: {view_model.status}",
            f"Bảng kết quả / Catch Panel: {view_model.catch_name}",
            f"Biểu tượng / Catch Icon: {view_model.catch_icon}",
            f"Nhóm / Catch Category: {view_model.catch_category}",
            f"Nơi sinh sống / Habitat: {view_model.catch_habitat}",
            f"Tin cậy kết quả / Catch Confidence: {view_model.catch_confidence}",
            f"Trạng thái bắt / Catch Status: {view_model.catch_status}",
            *((["Catch Display: held from last recognized event"] if view_model.catch_display_state == "held" else [])),
            f"Catch Stamina: {view_model.catch_stamina}",
            f"Catch Food: {view_model.catch_food}",
            (
                "Tổng phiên / Session totals: "
                f"events={view_model.session_total_events} "
                f"items={view_model.session_total_items} "
                f"stamina delta={view_model.session_total_stamina_delta} "
                f"food={view_model.session_total_food}"
            ),
        )
        if view_model.catch_diagnostic:
            base_lines += (f"Catch diagnostic: {view_model.catch_diagnostic}",)
        intelligence_lines: tuple[str, ...] = ()
        if view_model.intelligence_state:
            intelligence_lines = (
                f"Fishing state: {view_model.intelligence_state}",
                f"State since: {view_model.state_since}",
                f"Context: {view_model.context}",
                "Evidence: " + ("; ".join(view_model.evidence_lines) if view_model.evidence_lines else "—"),
                "Candidates: " + (", ".join(view_model.candidate_names) if view_model.candidate_names else "—"),
                "Advice: " + ("; ".join(view_model.advice_lines) if view_model.advice_lines else "—"),
            )
            if view_model.degraded_reasons:
                intelligence_lines += ("Degraded: " + "; ".join(view_model.degraded_reasons),)
        lines = base_lines + intelligence_lines
        return OverlayRender(self.layout.panel, self.layout.reserved, self._wrap_lines(lines), lines)

    def render_intelligence(self, snapshot) -> OverlayRender:
        return self.render(OverlayViewModel.from_intelligence(snapshot))


class FishingOverlayRenderer:
    """Render a compact, ownership-gated catch card."""

    def __init__(self, layout: OverlayLayout) -> None:
        self.layout = layout

    @staticmethod
    def _value(value: str | None) -> str:
        if not value or value == "—" or str(value).startswith("unavailable"):
            return "not_observed"
        return value

    @classmethod
    def _field(cls, label: str, value: str | None) -> str | None:
        value = cls._value(value)
        return None if value == "not_observed" else f"{label}: {value}"

    def render(self, view_model: OverlayViewModel) -> OverlayRender:
        recognized = (
            view_model.result_evidence is not False
            and view_model.catch_status == "recognized"
            and view_model.catch_ownership not in {"foreign", "foreign_player"}
            and bool(view_model.catch_name and self._value(view_model.catch_name) != "not_observed")
        )
        if recognized:
            heading = "VỪA BẮT" if view_model.catch_display_state == "held" else "ĐÃ XÁC NHẬN"
            lines = [f"🎣 CÂU CÁ   ·   {heading}"]
            identity = (
                self._field("🐟 Fish", view_model.catch_name),
                self._field("🗺 Habitat", view_model.catch_habitat),
            )
            lines.extend(item for item in identity if item)
            category = self._field("Nhóm", view_model.catch_category)
            if category:
                lines.append(category)
            evidence = (
                self._field("Độ tin cậy", view_model.catch_confidence),
            )
            if any(evidence):
                lines.append("  ·  ".join(item for item in evidence if item))
            totals = (
                self._field("# Catches", view_model.catch_count),
                self._field("⏱ Session", view_model.session_total_events),
            )
            if any(totals):
                lines.append("  ·  ".join(item for item in totals if item))
            metrics = (
                self._field("⚡ Stamina", view_model.catch_stamina),
                self._field("🍎 Food", view_model.catch_food),
            )
            if any(metrics):
                lines.append("  ·  ".join(item for item in metrics if item))
            lines = tuple(lines)
        else:
            if view_model.scene_state in {"foreign", "unknown", "unavailable", "low_confidence"}:
                detail = {
                    "foreign": "Kết quả của người khác",
                    "unknown": "Chưa xác định người bắt",
                    "unavailable": "Mất tín hiệu · Đang kết nối lại",
                    "low_confidence": "Chưa đủ bằng chứng nhận dạng",
                }
                lines = ("🎣 CÂU CÁ  ·  CHƯA XÁC NHẬN", detail[view_model.scene_state])
            elif view_model.current_fish_target:
                lines = ("🎣 CÂU CÁ  ·  MỤC TIÊU", view_model.current_fish_target,
                         f"HUD  ·  {view_model.hud_confidence:.0%}  ·  Chưa xác nhận bắt")
            elif view_model.shadow_quality in {"normal", "gold", "purple", "vivid"}:
                shadow = {
                    "normal": "Bóng cá",
                    "gold": "Bóng cá viền vàng",
                    "purple": "Bóng cá viền tím",
                    "vivid": "Bóng cá màu nổi bật",
                }[view_model.shadow_quality]
                lines = ("🎣 CÂU CÁ  ·  QUAN SÁT", f"{shadow}  ·  {view_model.shadow_confidence:.0%}",
                         "Chưa xác định loài")
            elif view_model.scene_state == "idle":
                lines = ("🎣 CÂU CÁ  ·  QUAN SÁT", "Chưa thấy bóng cá hoặc kết quả")
            else:
                lines = ("🎣 FISHING  ·  CHƯA QUAN SÁT", "Chưa có result banner local")
        return OverlayRender(self.layout.panel, self.layout.reserved, lines, lines, "fishing")

    def render_intelligence(self, snapshot) -> OverlayRender:
        return self.render(OverlayViewModel.from_intelligence(snapshot))


_COMPACT_SEASON_SHORT = {
    "mùa xuân": "Xuân",
    "xuân": "Xuân",
    "mùa hè": "Hè",
    "hè": "Hè",
    "mùa hạ": "Hạ",
    "hạ": "Hạ",
    "mùa thu": "Thu",
    "thu": "Thu",
    "mùa đông": "Đông",
    "đông": "Đông",
    "mùa tuyết phủ": "Tuyết Phủ",
}


def _compact_season_text(value: str) -> str:
    """Shorten Vietnamese season labels for a narrow Activity Overlay card.

    Examples: ``'Mùa xuân · Mùa hè'`` -> ``'Xuân/Hè'``,
    ``'Mùa xuân · Mùa hạ · Mùa thu'`` -> ``'Xuân/Hạ/Thu'``,
    ``'Mùa đông'`` -> ``'Đông'``, all 4 seasons -> ``'Quanh năm'``.
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.casefold() in {"quanh năm", "cả năm", "toàn mùa"}:
        return "Quanh năm"
    parts = [part.strip() for part in re.split(r"\s*[·,/&]\s*", raw) if part.strip()]
    shortened: list[str] = []
    canonical_four: set[str] = set()
    for part in parts:
        key = " ".join(part.casefold().split())
        short = _COMPACT_SEASON_SHORT.get(key)
        if short is None:
            if key.startswith("mùa "):
                short = part[4:].strip()
            else:
                short = part
        if short and short not in shortened:
            shortened.append(short)
        norm_season = {"Xuân": "spring", "Hè": "summer", "Hạ": "summer", "Thu": "autumn", "Đông": "winter"}.get(short)
        if norm_season:
            canonical_four.add(norm_season)
    if len(canonical_four) == 4 and len(shortened) == 4:
        return "Quanh năm"
    return "/".join(shortened)


def _compact_activity_metadata_lines(
    habitat: str | None,
    exclusive_regions: tuple[str, ...],
    availability_constraints: tuple[str, ...],
    *,
    locale: str = DEFAULT_LANGUAGE,
) -> tuple[str, ...]:
    """Split Activity Overlay metadata into 2 concise semantic lines.

    Line 1 (Where): ``Địa điểm · Khu vực`` (e.g. ``Đại dương · Hexia``).
    Line 2 (When):  ``Mùa rút gọn · Giờ/Thời tiết`` (e.g. ``Xuân/Hè · Ban ngày``).
    Empty lines are omitted so 1-detail creatures stay extra slim.
    """
    lang = normalize_language(locale)
    where_parts: list[str] = []
    if habitat:
        base_habitat = term_label("habitat", habitat) or habitat
        where_parts.append(localize_condition_term(base_habitat, lang))
    if exclusive_regions:
        where_parts.append(" / ".join(localize_condition_term(r, lang) for r in exclusive_regions))
    where_line = " · ".join(where_parts)

    when_parts: list[str] = []
    for term in availability_constraints:
        raw_term = str(term or "").strip()
        if not raw_term:
            continue
        if term_labels("season", raw_term) is not None:
            compact_season = _compact_season_text(raw_term)
            if compact_season:
                when_parts.append(localize_condition_term(compact_season, lang))
        else:
            display_term = condition_display(raw_term)
            if display_term:
                when_parts.append(localize_condition_term(display_term, lang))
    when_line = " · ".join(when_parts)
    return tuple(line for line in (where_line, when_line) if line)


class ActivityPanelRenderer:
    """Render the last accepted local activity, independent of the current HUD."""

    def __init__(self, layout: OverlayLayout) -> None:
        self.layout = layout

    def render(
        self,
        view: OverlayViewModel,
        event: ActivityEvent | None,
        visual=None,
        *,
        burst: GatherBurstSummary | None = None,
        locale: str = DEFAULT_LANGUAGE,
        database=None,
    ) -> OverlayRender:
        scale = self.layout.scale
        lang = normalize_language(locale)
        if event is not None and not event.verified_local and event.ownership is PanelOwnership.UNKNOWN:
            _activity_label, activity_icon = event.label_icon
            localized_name = resolve_localized_entity_name(
                database, event.canonical_id, lang, fallback=event.name
            )
            name = f"{activity_icon} {localized_name}" if localized_name else i18n_t("activity.title", lang)
            header = (name, i18n_t("activity.unknown_owner", lang))
            return OverlayRender(self.layout.panel, self.layout.reserved, header, header, "activity", scale=scale)
        if event is None or not event.verified_local:
            header = (i18n_t("activity.title", lang),)
            panel = replace(self.layout.panel, height=min(round(44 * scale), self.layout.panel.height))
            return OverlayRender(panel, self.layout.reserved, header, header, "activity", scale=scale)

        activity_label, activity_icon = event.label_icon
        display_name = resolve_localized_entity_name(
            database, event.canonical_id, lang, fallback=event.name
        ) or event.name
        active_burst = (
            burst
            if (burst is not None and event.event_type in GATHER_EVENT_TYPES
                and burst.latest_canonical_id == event.canonical_id)
            else None
        )
        if active_burst is not None and active_burst.latest_count > 1:
            name = f"{activity_icon} {display_name} ×{active_burst.latest_count}"
        elif event.quantity is not None:
            name = f"{activity_icon} {display_name} ×{event.quantity}"
        else:
            name = f"{activity_icon} {display_name}"
        lines = [name]
        if active_burst is not None:
            burst_line = (
                active_burst.localized_summary_line(locale=lang, database=database)
                if hasattr(active_burst, "localized_summary_line")
                else active_burst.summary_line
            )
            if burst_line:
                lines.append(burst_line)
        else:
            catch = event.catch
            habitat = event.habitat or (visual.habitat if visual else None)
            if not habitat and catch and catch.catalog_status in {"verified", "observed", "community"}:
                habitat = catch.habitat
            lines.extend(_compact_activity_metadata_lines(
                habitat, tuple(event.exclusive_regions), tuple(event.availability_constraints),
                locale=lang,
            ))

        is_gather = event.event_type in GATHER_EVENT_TYPES or event.event_type == "coin_pickup"
        activity_tier = None if is_gather else (
            normalize_activity_tier(event.quality_class) or normalize_activity_tier(event.tier)
        )
        sprite_keys = {
            "fish": "fish",
            "sea_creatures": "shellfish",
            "shellfish": "shellfish",
            "shore_other": "shellfish",
            "crustacean": "shellfish",
            "insects": "insect",
            "insect": "insect",
            "bugs": "insect",
            "wood": "gather_wood",
            "sap": "gather_sap",
            "coin": "coins",
            "flowers": "gather_flower",
            "flower": "gather_flower",
            "fruits": "gather_fruit",
            "fruit": "gather_fruit",
            "crops": "gather_crop",
            "crop": "gather_crop",
            "ore": "gather_ore",
            "shells": "gather_shell",
            "shell": "gather_shell",
            "coral": "gather_coral",
            "coral_branch": "gather_coral",
            "mushroom": "gather_mushroom",
            "mushrooms": "gather_mushroom",
            "weed": "gather_weed",
            "weeds": "gather_weed",
        }
        sprite_key = {
            "catch": "fish",
            "shellfish_pickup": "shellfish",
            "insect_catch": "insect",
            "coin_pickup": "coins",
            "flower_harvest": "gather_flower",
            "fruit_harvest": "gather_fruit",
            "crop_harvest": "gather_crop",
        }.get(event.event_type)
        if sprite_key is None:
            sprite_key = sprite_keys.get((event.category or "").strip().casefold())

        badge_meta = None if is_gather else quality_badge_visual(event.quality_class)
        accent = badge_meta.background if badge_meta else (visual_hex(event.tier_color) if event.tier_color else None)
        content = tuple(lines)
        return OverlayRender(
            self.layout.panel, self.layout.reserved, content, content, "activity",
            accent=accent, asset_path=visual.asset_path if visual else None,
            activity_badge=None, activity_icon=activity_icon,
            activity_category=None,
            activity_meta_chips=(),
            activity_tier=activity_tier,
            activity_sprite_key=sprite_key,
            scale=scale, compact_activity=True,
        )


class StatusBarRenderer:
    """Render a low-profile evidence-gated status strip.

    Provenance remains in the view model, logs and receipts rather than being
    rendered over the game.
    """

    _CHIPS = (
        ("fish", "Cá", "🐟"),
        ("shellfish", "Sinh vật biển", "🌊"),
        ("insect", "Côn trùng", "🦗"),
        ("gather_wood", "Gỗ", "🪵"),
        ("gather_sap", "Nhựa cây", "🟠"),
        ("gather_ore", "Quặng", "⛏"),
        ("gather_fruit", "Trái cây", "🍎"),
        ("gather_flower", "Hoa", "🌼"),
        ("gather_shell", "Vỏ sò", "🐚"),
        ("gather_coral", "San hô", "🪸"),
        ("gather_mushroom", "Nấm", "🍄"),
        ("gather_weed", "Cỏ dại", "🌿"),
        ("gather_crop", "Cây trồng", "🌾"),
    )

    _COUNTER_ALIASES = {
        "fish": ("fish",),
        "shellfish": ("shellfish", "sea_creatures"),
        "insect": ("insect", "insects"),
        "gather_wood": ("gather_wood",),
        "gather_sap": ("gather_sap",),
        "gather_ore": ("gather_ore",),
        "gather_fruit": ("gather_fruit", "fruit_harvest"),
        "gather_flower": ("gather_flower", "flower_harvest"),
        "gather_shell": ("gather_shell",),
        "gather_coral": ("gather_coral", "gather_coral_branch"),
        "gather_mushroom": ("gather_mushroom",),
        "gather_weed": ("gather_weed",),
        "gather_crop": ("gather_crop", "crop_harvest"),
    }

    def __init__(self, layout: OverlayLayout) -> None:
        self.layout = layout

    @staticmethod
    def _time_value(value: str, *, wall: bool = False) -> str:
        if not isinstance(value, str):
            return "—"
        value = value.split(maxsplit=1)[0] if wall and value.strip() else value
        hours = r"(?:[01][0-9]|2[0-3])" if wall else r"[0-9]{2,}"
        return value if re.fullmatch(hours + r":[0-5][0-9]:[0-5][0-9]", value) else "—"

    _CHIP_I18N_KEYS = {
        "fish": "fauna.fish",
        "shellfish": "fauna.shellfish",
        "insect": "fauna.insect",
        "gather_wood": "gather.wood",
        "gather_sap": "gather.sap",
        "gather_ore": "gather.ore",
        "gather_fruit": "gather.fruit",
        "gather_flower": "gather.flower",
        "gather_shell": "gather.shell",
        "gather_coral": "gather.coral",
        "gather_mushroom": "gather.mushroom",
        "gather_weed": "gather.weed",
        "gather_crop": "gather.crop",
    }

    def render(
        self,
        view_model: OverlayViewModel,
        *,
        show_gather_row: bool = True,
        gather_categories: Mapping[str, bool] | None = None,
        locale: str = DEFAULT_LANGUAGE,
        session_goal_enabled: bool = False,
        session_goal_metric: str = DEFAULT_SESSION_GOAL_METRIC,
        session_goal_target: int = DEFAULT_SESSION_GOAL_TARGET,
        farm_goals: Mapping[str, Mapping[str, Any]] | None = None,
        idle_collapsed: bool = False,
        row1_only: bool = False,
        row1_show_clock: bool = True,
        row1_show_playtime: bool = True,
        row1_show_stamina: bool = True,
        row1_show_coins: bool = True,
        row2_enabled: bool = True,
        row2_show_fish: bool = True,
        row2_show_shore: bool = True,
        row2_show_bug: bool = True,
    ) -> OverlayRender:
        bar = self.layout.status_bar or Rect(0, 0, 0, 0)
        lang = normalize_language(locale)
        sections = view_model.status_sections
        clock_value = sections.clock if sections else view_model.activity_clock
        playtime_value = sections.playtime if sections else view_model.activity_playtime
        counts = dict(view_model.activity_counts)
        if sections:
            counts = {**dict(sections.fauna_counts), **dict(sections.gather_counts)}
        r1_clock = bool(row1_show_clock)
        r1_play = bool(row1_show_playtime)
        r1_stam = bool(row1_show_stamina)
        r1_coins = bool(row1_show_coins)
        if not (r1_clock or r1_play or r1_stam or r1_coins):
            r1_clock = True
        system_row = []
        if r1_clock:
            system_row.append(("clock", i18n_t("status_bar.clock", lang), "", self._time_value(clock_value, wall=True)))
        if r1_play:
            system_row.append(("playtime", i18n_t("status_bar.playtime", lang), "", self._time_value(playtime_value)))
        current = sections.stamina_current if sections else view_model.activity_stamina_current
        spent = sections.stamina_spent_today if sections else view_model.activity_stamina_spent_today
        if spent is None:
            spent = sections.stamina_spent if sections else view_model.activity_stamina_spent
        if r1_stam:
            if type(current) is int and current >= 0:
                system_row.append(("stamina_current", i18n_t("status_bar.stamina_current", lang), "", str(current)))
            if type(spent) is int and spent >= 0 and (spent or type(current) is int):
                system_row.append(("stamina", i18n_t("status_bar.stamina_spent", lang), "", str(spent)))
        coins_total = sections.coins_total if sections else view_model.activity_coins_total
        if r1_coins and type(coins_total) is int and coins_total > 0:
            system_row.append(("coins", i18n_t("status_bar.coins", lang), "", _format_coin_total(coins_total, locale=lang)))
        if not system_row:
            system_row.append(("clock", i18n_t("status_bar.clock", lang), "", self._time_value(clock_value, wall=True)))

        if view_model.telemetry_enabled:
            telemetry = view_model.telemetry
            telemetry_rendered = False
            for metric, label_text, value in (
                ("cpu_percent", "CPU", f"{telemetry.get('cpu_percent'):.0f}%" if isinstance(telemetry.get("cpu_percent"), (int, float)) else None),
                ("gpu_percent", "GPU", f"{telemetry.get('gpu_percent'):.0f}%" if isinstance(telemetry.get("gpu_percent"), (int, float)) else None),
                ("ram_bytes", "RAM", f"{telemetry.get('ram_bytes') / (1024 ** 3):.1f} GB" if isinstance(telemetry.get("ram_bytes"), (int, float)) else None),
                ("network_bytes_per_sec", i18n_t("status_bar.network", lang), f"{telemetry.get('network_bytes_per_sec') / 1024:.1f} KB/s" if isinstance(telemetry.get("network_bytes_per_sec"), (int, float)) else None),
            ):
                if value is not None:
                    system_row.append((metric, label_text, "", value))
                    telemetry_rendered = True
            if not telemetry_rendered:
                system_row.append(("telemetry", i18n_t("status_bar.telemetry", lang), "", i18n_t("status_bar.telemetry_unavailable", lang)))

        def counter_chip(key: str, default_label: str, icon: str):
            i18n_key = self._CHIP_I18N_KEYS.get(key)
            label = i18n_t(i18n_key, lang) if i18n_key else default_label
            aliases = self._COUNTER_ALIASES.get(key, (key,))
            numeric_total = 0
            found_any = False
            for alias in aliases:
                raw = str(counts.get(alias, "")).strip()
                if re.fullmatch(r"[0-9]+", raw):
                    numeric_total += int(raw)
                    found_any = True
            if not found_any or numeric_total <= 0:
                return None
            breakdown_counts = {}
            tier_maps = () if key.startswith("gather_") else tuple(
                view_model.activity_tiers.get(alias, {}) for alias in aliases
            )
            for tier_map in tier_maps:
                for raw_tier, count in (tier_map or {}).items():
                    tier = activity_tier_token(raw_tier)
                    if tier and type(count) is int and count > 0:
                        breakdown_counts[tier] = breakdown_counts.get(tier, 0) + count
            def _localized_tier_label(tier_key: str) -> str:
                if tier_key in {"gold", "purple", "white"}:
                    loc = i18n_t(f"tiers.{tier_key}", lang)
                    if loc and loc != f"tiers.{tier_key}":
                        return loc
                return rarity_label(tier_key)

            breakdown = sorted(f"{_localized_tier_label(tier)} {count}" for tier, count in breakdown_counts.items())
            return (key, label, icon, " · ".join((str(numeric_total), *breakdown)))

        chip_by_key = {key: (label, icon) for key, label, icon in self._CHIPS}
        fauna_toggle_map = {
            "fish": bool(row2_show_fish),
            "shellfish": bool(row2_show_shore),
            "insect": bool(row2_show_bug),
        }
        fauna_keys = ("fish", "shellfish", "insect")
        if row2_enabled:
            fauna_row = tuple(
                chip
                for key in fauna_keys
                if fauna_toggle_map.get(key, True)
                for chip in (counter_chip(key, *chip_by_key[key]),)
                if chip is not None
            )
        else:
            fauna_row = ()
        gather_keys = tuple(f"gather_{cat}" for cat in GATHER_CATEGORIES)
        if show_gather_row:
            gather_row = tuple(
                chip
                for cat, key in zip(GATHER_CATEGORIES, gather_keys)
                if (gather_categories is None or gather_categories.get(cat, True))
                for chip in (counter_chip(key, *chip_by_key[key]),)
                if chip is not None
            )
        else:
            gather_row = ()

        collapse_to_row1 = bool(idle_collapsed or row1_only)
        if collapse_to_row1:
            fauna_row = ()
            gather_row = ()
        rows = tuple(row for row in (tuple(system_row), fauna_row, gather_row) if row)
        chips = tuple(chip for row in rows for chip in row)
        summaries = tuple(f"{label} {value}" for _, label, _, value in chips)
        goal_progresses: tuple[SessionGoalProgress, ...] = ()
        goal_progress: SessionGoalProgress | None = None
        if not collapse_to_row1:
            multi_goals = compute_farm_goals(farm_goals, counts=counts, locale=lang) if farm_goals else ()
            if multi_goals:
                goal_progresses = multi_goals
                goal_progress = multi_goals[0]
            elif session_goal_enabled:
                goal_progress = compute_session_goal(
                    metric=session_goal_metric,
                    target=session_goal_target,
                    counts=counts,
                    coins_total=coins_total if type(coins_total) is int else None,
                    stamina_spent=spent if type(spent) is int else None,
                    locale=lang,
                )
                goal_progresses = (goal_progress,)
        return OverlayRender(bar, self.layout.reserved, summaries, summaries, "status_bar", chips,
                             accent=None,
                             status_notification=None,
                             scale=self.layout.scale, status_rows=rows,
                             goal_progress=goal_progress,
                             goal_progresses=goal_progresses)


LegacyOverlayRenderer = OverlayRenderer
OverlayRenderer = FishingOverlayRenderer


class OverlayUnavailable(RuntimeError):
    """The optional desktop overlay cannot be created in this environment."""


@dataclass(frozen=True, slots=True)
class WindowIdentity:
    """Read-only identity metadata for one candidate top-level window."""

    hwnd: int
    process_id: int
    process_name: str
    title: str
    visible: bool = True
    alive: bool = True


class WindowTargetProvider(Protocol):
    """Small injectable boundary for target/foreground Win32 observations."""

    def resolve(self, *, title_contains: str, window_handle: int | None) -> WindowIdentity | None:
        ...

    def foreground_hwnd(self) -> int | None:
        ...


_WIN32_DLL_CACHE: dict[tuple[int, str], object] = {}


def _private_win32_dll(name: str):
    """Return a module-private ``ctypes.WinDLL`` instance isolated from ``ctypes.windll``."""
    factory = getattr(ctypes, "WinDLL", None)
    if factory is None:
        raise OSError(f"ctypes.WinDLL is unavailable for {name}")
    if isinstance(factory, type) and issubclass(factory, ctypes.CDLL):
        key = (id(factory), name)
        dll = _WIN32_DLL_CACHE.get(key)
        if dll is None:
            dll = factory(name, use_last_error=True)
            _WIN32_DLL_CACHE[key] = dll
        return dll
    return factory(name, use_last_error=True)


class _WindowsWindowTargetProvider:
    """Resolve a window using title, process identity, and live HWND state."""

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    def __init__(self, user32=None, kernel32=None, *, expected_process_name: str | None = None) -> None:
        self.user32 = user32 or _private_win32_dll("user32")
        self.kernel32 = kernel32 or _private_win32_dll("kernel32")
        self.expected_process_name = expected_process_name.casefold() if expected_process_name else None
        self.kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        self.kernel32.OpenProcess.restype = wintypes.HANDLE
        self.kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        )
        self.kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        self.kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.kernel32.CloseHandle.restype = wintypes.BOOL
        self.user32.GetForegroundWindow.argtypes = ()
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.IsWindow.argtypes = (wintypes.HWND,)
        self.user32.IsWindow.restype = wintypes.BOOL
        self.user32.IsIconic.argtypes = (wintypes.HWND,)
        self.user32.IsIconic.restype = wintypes.BOOL
        self.user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        self.user32.IsWindowVisible.restype = wintypes.BOOL
        self.user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        self.user32.GetAncestor.restype = wintypes.HWND
        self.user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
        self.user32.GetWindow.restype = wintypes.HWND
        self.user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        self.user32.GetWindowLongW.restype = wintypes.LONG
        self.user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
        self.user32.GetWindowTextLengthW.restype = ctypes.c_int
        self.user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user32.GetWindowTextW.restype = ctypes.c_int
        self.user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        self.user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        self.user32.EnumWindows.argtypes = (ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM)
        self.user32.EnumWindows.restype = wintypes.BOOL

    def foreground_hwnd(self) -> int | None:
        hwnd = self.user32.GetForegroundWindow()
        return int(hwnd) if hwnd else None

    def root_owner_hwnd(self, hwnd: int | None) -> int | None:
        """Walk the ``GW_OWNER`` chain to find the top-level owner HWND (if any)."""
        if not hwnd:
            return None
        current = int(hwnd)
        seen = {current}
        for _ in range(8):
            owner = self.user32.GetWindow(wintypes.HWND(current), 4)
            owner_int = int(owner) if owner else 0
            if not owner_int or owner_int in seen:
                break
            seen.add(owner_int)
            current = owner_int
        return current

    def owns_foreground(self, foreground: int | None, target_hwnd: int) -> bool:
        """Return True if ``foreground`` is ``target_hwnd`` or owned by it via ``GW_OWNER``."""
        from .live import is_hwnd_owned_by

        return is_hwnd_owned_by(self.user32, foreground, target_hwnd)

    def _process_name(self, process_id: int) -> str | None:
        handle = self.kernel32.OpenProcess(self._PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
        if not handle:
            return None
        try:
            size = wintypes.DWORD(32768)
            path = ctypes.create_unicode_buffer(size.value)
            if not self.kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                return None
            return Path(path.value).name
        finally:
            self.kernel32.CloseHandle(handle)

    def _read(self, hwnd: int) -> WindowIdentity | None:
        if not hwnd or not self.user32.IsWindow(wintypes.HWND(hwnd)):
            return None
        if self.user32.IsIconic(wintypes.HWND(hwnd)) or not self.user32.IsWindowVisible(wintypes.HWND(hwnd)):
            return None
        if self.user32.GetAncestor(hwnd, 3) != hwnd or self.user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & 0x80:
            return None
        length = self.user32.GetWindowTextLengthW(wintypes.HWND(hwnd))
        if length <= 0:
            return None
        title = ctypes.create_unicode_buffer(length + 1)
        self.user32.GetWindowTextW(wintypes.HWND(hwnd), title, length + 1)
        process_id = wintypes.DWORD()
        if not self.user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(process_id)):
            return None
        process_name = self._process_name(int(process_id.value))
        if not process_name:
            return None
        return WindowIdentity(int(hwnd), int(process_id.value), process_name, title.value)

    def resolve(self, *, title_contains: str, window_handle: int | None) -> WindowIdentity | None:
        if window_handle is not None:
            return self._read(int(window_handle))
        needle = title_contains.casefold()
        matches: list[WindowIdentity] = []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback_type
        def callback(hwnd: int, _lparam: int) -> bool:
            identity = self._read(int(hwnd))
            if identity is not None and needle in identity.title.casefold():
                matches.append(identity)
            return True

        self.user32.EnumWindows(callback, 0)
        if self.expected_process_name:
            matches = [
                item for item in matches
                if item.process_name.casefold() == self.expected_process_name
            ]
        if len(matches) > 1:
            exact = [item for item in matches if item.title.casefold() == needle]
            if len(exact) == 1:
                return exact[0]
            raise OverlayUnavailable(f"multiple visible windows match {title_contains!r}; use --hwnd")
        return matches[0] if matches else None


class ForegroundTargetValidator:
    """Accept only a live, identity-matched target that owns the foreground."""

    def __init__(
        self,
        *,
        title_contains: str = "PetitPlanet",
        window_handle: int | None = None,
        process_name: str = "PetitPlanet.exe",
        provider: WindowTargetProvider | None = None,
    ) -> None:
        if window_handle is None and not title_contains.strip():
            raise ValueError("title_contains or window_handle is required")
        if not process_name.strip():
            raise ValueError("process_name is required")
        self.title_contains = title_contains
        self.window_handle = window_handle
        self.process_name = process_name.casefold()
        self.provider = provider or _WindowsWindowTargetProvider(expected_process_name=process_name)
        self._bound_process_id: int | None = None

    def _matches_main_window(self, identity: WindowIdentity | None) -> bool:
        if (identity is None or not identity.alive or not identity.visible
                or identity.hwnd <= 0 or identity.process_id <= 0
                or self.window_handle not in (None, identity.hwnd)
                or self._bound_process_id not in (None, identity.process_id)
                or identity.process_name.casefold() != self.process_name):
            return False
        title = identity.title.strip().casefold()
        return (self.title_contains.casefold() in title
                and (self.process_name != "petitplanet.exe" or title == "petitplanet"))

    def validate(self) -> WindowIdentity | None:
        """Return the target only while all identity and foreground checks pass."""
        try:
            foreground = self.provider.foreground_hwnd()
            candidate_hwnd = self.window_handle
            if candidate_hwnd is None and isinstance(self.provider, _WindowsWindowTargetProvider):
                candidate_hwnd = self.provider.root_owner_hwnd(foreground) if foreground else None
            identity = self.provider.resolve(
                title_contains=self.title_contains,
                window_handle=candidate_hwnd,
            )
        except (OSError, RuntimeError, OverlayUnavailable):
            return None
        if not self._matches_main_window(identity):
            return None
        owns_fn = getattr(self.provider, "owns_foreground", None)
        foreground_ok = (
            bool(owns_fn(foreground, identity.hwnd))
            if callable(owns_fn)
            else (foreground == identity.hwnd)
        )
        if not foreground_ok:
            return None
        if self.window_handle is not None:
            self._bound_process_id = identity.process_id
        return identity

    def discover(self) -> WindowIdentity | None:
        """Find the game for process metadata even when its window lacks focus."""
        try:
            target = self.provider.resolve(title_contains=self.title_contains, window_handle=self.window_handle)
        except (OSError, RuntimeError, OverlayUnavailable):
            return None
        return target if self._matches_main_window(target) else None


@contextmanager
def _single_overlay(kernel32, user32):
    """Reserve one overlay per Windows session and recognize pre-mutex windows."""
    kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
    user32.FindWindowW.restype = wintypes.HWND
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, _INSTANCE_MUTEX)
    error = ctypes.get_last_error()
    if not handle:
        raise OverlayUnavailable(f"Unable to reserve the overlay instance (Win32 error {error})")
    try:
        if error == 183 or user32.FindWindowW(None, _WINDOW_TITLE):
            raise OverlayUnavailable("An overlay is already running. Stop it in its original terminal before relaunching.")
        yield
    finally:
        kernel32.CloseHandle(handle)


_WM_ERASEBKGND = 0x0014
_WM_MOUSEACTIVATE = 0x0021
_WM_DISPLAYCHANGE = 0x007E
_WM_NCHITTEST = 0x0084
_WM_MOUSEMOVE = 0x0200
_WM_LBUTTONDOWN = 0x0201
_WM_LBUTTONUP = 0x0202
_WM_LBUTTONDBLCLK = 0x0203
_WM_CAPTURECHANGED = 0x0215
_WM_MOUSELEAVE = 0x02A3
_WM_DPICHANGED = 0x02E0
_WM_MENUCHAR = 0x0120
_MNC_CLOSE = 1
_MA_NOACTIVATE = 3
_TME_LEAVE = 0x00000002
_VK_LBUTTON = 0x01
_VK_MENU = 0x12
_KEY_DOWN_MASK = 0x8000
_HTTRANSPARENT = -1
_HTCLIENT = 1
_GWLP_WNDPROC = -4
_WNDPROC_TYPE = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)
_NOACTIVATE_SUBCLASSES: dict[int, tuple[object, int]] = {}
_ORDERS_SUBCLASSES: set[int] = set()
_DISPLAY_CHANGE_CALLBACKS: dict[int, Callable[[], None]] = {}
_CLICKABLE_HITTEST_HANDLERS: dict[int, tuple[Callable[[int, int], bool], Callable[[int, int], None], bool]] = {}
_ORDERS_EVENT_HANDLERS: dict[int, tuple[Callable[[int, int], bool], Callable[[str, int, int, int, int], None], Callable[[], bool] | None]] = {}


class _TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


def _win32_lbutton_is_down(user32=None) -> bool:
    """Return whether the primary mouse button is currently held down."""
    if sys.platform != "win32":
        return False
    try:
        u32 = user32 or _private_win32_dll("user32")
        get_async = getattr(u32, "GetAsyncKeyState", None)
        if get_async is not None:
            if getattr(get_async, "argtypes", None) != (ctypes.c_int,):
                get_async.argtypes = (ctypes.c_int,)
                get_async.restype = wintypes.SHORT
            return bool(int(get_async(_VK_LBUTTON)) & _KEY_DOWN_MASK)
    except Exception:
        pass
    return False


def _win32_cursor_pos(user32=None) -> tuple[int, int] | None:
    """Query physical screen cursor coordinates via ``GetCursorPos``."""
    if sys.platform != "win32":
        return None
    try:
        u32 = user32 or _private_win32_dll("user32")
        fn = getattr(u32, "GetCursorPos", None)
        if fn is None:
            return None
        fn.argtypes = (ctypes.c_void_p,)
        fn.restype = wintypes.BOOL
        pt = _Point(0, 0)
        if fn(ctypes.byref(pt)):
            return (int(pt.x), int(pt.y))
    except Exception:
        pass
    return None


def _win32_alt_is_down(user32=None) -> bool:
    """Return whether either Alt key is currently held down (read-only query)."""
    if sys.platform != "win32":
        return False
    try:
        u32 = user32 or _private_win32_dll("user32")
        get_async = getattr(u32, "GetAsyncKeyState", None)
        if get_async is not None:
            if getattr(get_async, "argtypes", None) != (ctypes.c_int,):
                get_async.argtypes = (ctypes.c_int,)
                get_async.restype = wintypes.SHORT
            return bool(int(get_async(_VK_MENU)) & _KEY_DOWN_MASK)
        get_key_state = getattr(u32, "GetKeyState", None)
        if get_key_state is None:
            return False
        if getattr(get_key_state, "argtypes", None) != (ctypes.c_int,):
            get_key_state.argtypes = (ctypes.c_int,)
            get_key_state.restype = wintypes.SHORT
        return bool(int(get_key_state(_VK_MENU)) & _KEY_DOWN_MASK)
    except Exception:
        return False


_CURSOR_SHOWING = 0x00000001
_ELEVATION_CACHE: dict[int, bool] = {}
_SELF_ELEVATED_CACHE: bool | None = None


class _CURSORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("hCursor", wintypes.HANDLE),
        ("ptScreenPos", wintypes.POINT),
    ]


_SCREEN_CAPTURE_EXES = frozenset({"screenclippinghost.exe", "snippingtool.exe"})


def _win32_hwnd_is_screen_capture_tool(hwnd: int | None = None, user32=None) -> bool:
    """Return True when ``hwnd`` (or the current foreground window) is Windows Snipping Tool.

    Used ONLY when Streamer Mode is OFF so pressing ``Win+Shift+S`` or ``PrintScreen``
    does not hide PEP HUD before Windows captures the screenshot.
    """
    if sys.platform != "win32":
        return False
    try:
        u32 = user32 or _private_win32_dll("user32")
        if hwnd is None:
            fn_fg = getattr(u32, "GetForegroundWindow", None)
            if fn_fg is None:
                return False
            fn_fg.restype = wintypes.HWND
            hwnd = int(fn_fg() or 0)
        if not hwnd:
            return False
        pid = wintypes.DWORD(0)
        u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        u32.GetWindowThreadProcessId.restype = wintypes.DWORD
        u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        if not pid.value:
            return False
        kernel32 = _private_win32_dll("kernel32")
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        )
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        h_proc = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h_proc:
            return False
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(len(buf))
            if not kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size)):
                return False
            exe = os.path.basename(buf.value).casefold()
            return exe in _SCREEN_CAPTURE_EXES
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception:
        return False


def _win32_cursor_showing(user32=None, *, target_rect: tuple[int, int, int, int] | None = None) -> bool:
    """Return True when the OS mouse cursor is globally unlocked/visible (not camera-locked).

    Read-only ``GetCursorInfo`` + ``GetClipCursor`` query unaffected by Windows UIPI
    even when an elevated (High-IL) game such as ``PetitPlanet.exe`` holds foreground
    focus and blocks ``GetAsyncKeyState(VK_MENU)`` for Medium-IL overlays.

    In Petit Planet, normal gameplay locks the camera via ``CursorLockMode.Locked``
    (``GetClipCursor`` is a 0x0 or tiny <=100x100 center box and cursor is hidden at
    screen center). Holding ``Alt`` (``Alt Show Cursor``) unlocks ``GetClipCursor``
    to the full viewport/screen and frees pointer movement across the screen — whether
    the game displays an OS hardware cursor (``CURSOR_SHOWING``) or a custom Unity
    software cursor.
    """
    if sys.platform != "win32":
        return False
    try:
        u32 = user32 or _private_win32_dll("user32")
        clip_unlocked: bool | None = None
        clip_fn = getattr(u32, "GetClipCursor", None)
        if clip_fn is not None:
            try:
                try:
                    if getattr(clip_fn, "argtypes", None) != (ctypes.c_void_p,):
                        clip_fn.argtypes = (ctypes.c_void_p,)
                        clip_fn.restype = wintypes.BOOL
                except AttributeError:
                    pass
                clip = wintypes.RECT()
                if clip_fn(ctypes.byref(clip)):
                    cw = int(clip.right) - int(clip.left)
                    ch = int(clip.bottom) - int(clip.top)
                    if 0 <= cw <= 100 and 0 <= ch <= 100:
                        return False
                    if cw > 100 and ch > 100:
                        clip_unlocked = True
            except Exception:
                pass

        fn = getattr(u32, "GetCursorInfo", None)
        if fn is None:
            return False
        try:
            if getattr(fn, "argtypes", None) != (ctypes.c_void_p,):
                fn.argtypes = (ctypes.c_void_p,)
                fn.restype = wintypes.BOOL
        except AttributeError:
            pass
        ci = _CURSORINFO()
        ci.cbSize = ctypes.sizeof(_CURSORINFO)
        if not fn(ctypes.byref(ci)):
            return False
        if (int(ci.flags) & _CURSOR_SHOWING) and bool(ci.hCursor):
            return True
        if clip_unlocked and target_rect is not None and len(target_rect) == 4:
            tx, ty, tw, th = (int(target_rect[0]), int(target_rect[1]), int(target_rect[2]), int(target_rect[3]))
            if tw > 200 and th > 200:
                cx = tx + tw // 2
                cy = ty + th // 2
                px, py = int(ci.ptScreenPos.x), int(ci.ptScreenPos.y)
                if abs(px - cx) > 40 or abs(py - cy) > 40:
                    return True
        return False
    except Exception:
        return False


def _win32_pid_is_elevated(pid: int | None) -> bool | None:
    """Return whether ``pid`` runs with an elevated (High-IL) token (cached, read-only)."""
    if sys.platform != "win32" or not isinstance(pid, int) or pid <= 0:
        return None
    if pid in _ELEVATION_CACHE:
        return _ELEVATION_CACHE[pid]
    try:
        kernel32 = _private_win32_dll("kernel32")
        advapi32 = _private_win32_dll("advapi32")
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle.restype = wintypes.BOOL
        advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = (
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        )
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        h_proc = kernel32.OpenProcess(0x1000, False, wintypes.DWORD(pid))
        if not h_proc:
            err = ctypes.get_last_error()
            if err == 5:
                _ELEVATION_CACHE[pid] = True
                return True
            return None
        try:
            h_tok = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(h_proc, 0x0008, ctypes.byref(h_tok)):
                err = ctypes.get_last_error()
                if err == 5:
                    _ELEVATION_CACHE[pid] = True
                    return True
                return None
            try:
                elev = wintypes.DWORD(0)
                ret = wintypes.DWORD(0)
                if advapi32.GetTokenInformation(h_tok, 20, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret)):
                    val = bool(elev.value)
                    _ELEVATION_CACHE[pid] = val
                    return val
                return None
            finally:
                kernel32.CloseHandle(h_tok)
        finally:
            kernel32.CloseHandle(h_proc)
    except Exception:
        return None


def _win32_self_is_elevated() -> bool:
    global _SELF_ELEVATED_CACHE
    if _SELF_ELEVATED_CACHE is None:
        _SELF_ELEVATED_CACHE = bool(_win32_pid_is_elevated(os.getpid()))
    return bool(_SELF_ELEVATED_CACHE)


def _win32_uipi_blocks_async_keys(target_pid: int | None) -> bool:
    """Return True when target game is elevated while PEP HUD runs non-elevated."""
    if sys.platform != "win32" or not isinstance(target_pid, int) or target_pid <= 0:
        return False
    if _win32_self_is_elevated():
        return False
    return bool(_win32_pid_is_elevated(target_pid))


def _win32_hud_interact_active(
    user32=None,
    *,
    uipi_cursor_fallback: bool = False,
    target_rect: tuple[int, int, int, int] | None = None,
) -> bool:
    """Return True when the user can interact with Alt-gated HUD overlays.

    Checks ``GetAsyncKeyState(VK_MENU)`` first; when Windows UIPI blocks
    key-state queries against an elevated foreground game (e.g. ``PetitPlanet.exe``
    running as Admin while PEP HUD runs non-elevated), falls back to the
    read-only global ``GetCursorInfo`` + ``GetClipCursor`` unlocked-cursor check
    matching Petit Planet's ``Alt Show Cursor`` behavior.
    """
    if _win32_alt_is_down(user32):
        return True
    if uipi_cursor_fallback:
        return _win32_cursor_showing(user32, target_rect=target_rect)
    return False


def _tk_alt_is_down(event) -> bool:
    """Recognize Tk's Mod1/Alt state for the non-native fallback surface."""
    try:
        state = int(getattr(event, "state", 0))
    except (TypeError, ValueError):
        return False
    return bool(state & (0x0008 | 0x20000))


def _hide_layered_child_hwnds(hwnd: int | None, user32=None) -> int:
    """Hide unused Tk child HWNDs inside a per-pixel ``UpdateLayeredWindow`` top-level HWND.

    On Windows, Tk's inner wrapper container and Canvas child HWNDs expand to
    fill 100% of the top-level frame after ``UpdateLayeredWindow`` resizes it,
    intercepting ``WM_NCHITTEST`` / ``WM_MOUSEMOVE`` / ``WM_LBUTTONDOWN`` before
    the top-level subclassed WndProc ever sees them. Hiding those unused child
    HWNDs keeps the 32-bit DIB layered bitmap 100% intact while routing 100% of
    mouse hit-testing, hover, click, and drag directly to the true ``GA_ROOT``
    layered HWND.
    """
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return 0
    try:
        u32 = user32 or _private_win32_dll("user32")
        enum_children = getattr(u32, "EnumChildWindows", None)
        show_window = getattr(u32, "ShowWindow", None)
        if enum_children is None or show_window is None:
            return 0
        enum_cb_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        enum_children.argtypes = (wintypes.HWND, enum_cb_t, wintypes.LPARAM)
        enum_children.restype = wintypes.BOOL
        show_window.argtypes = (wintypes.HWND, ctypes.c_int)
        show_window.restype = wintypes.BOOL
        children: list[int] = []

        def _collect(ch_hwnd, _lp):
            h = int(ch_hwnd)
            if h > 0:
                children.append(h)
            return True

        cb = enum_cb_t(_collect)
        enum_children(wintypes.HWND(hwnd), cb, 0)
        for ch in children:
            show_window(wintypes.HWND(ch), 0)
        return len(children)
    except Exception:
        return 0


def _set_farm_timer_clickthrough(hwnd: int | None, *, clickthrough: bool, user32=None) -> bool:
    """Toggle ``WS_EX_TRANSPARENT`` on the dock HWND while preserving ``WS_EX_NOACTIVATE``."""
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return False
    try:
        u32 = user32 or _private_win32_dll("user32")
        get_long = getattr(u32, "GetWindowLongW", None)
        set_long = getattr(u32, "SetWindowLongW", None)
        if get_long is None or set_long is None:
            return False
        if isinstance(get_long, ctypes._CFuncPtr) and getattr(get_long, "argtypes", None) != (wintypes.HWND, ctypes.c_int):
            get_long.argtypes = (wintypes.HWND, ctypes.c_int)
            get_long.restype = wintypes.LONG
        if isinstance(set_long, ctypes._CFuncPtr) and getattr(set_long, "argtypes", None) != (wintypes.HWND, ctypes.c_int, wintypes.LONG):
            set_long.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
            set_long.restype = wintypes.LONG
        current = int(get_long(wintypes.HWND(hwnd), _GWL_EXSTYLE))
        base = _EX_LAYERED | _EX_TOOLWINDOW | _EX_NOACTIVATE
        if clickthrough:
            target = (current & ~_EX_APPWINDOW) | base | _EX_TRANSPARENT
        else:
            target = (current & ~(_EX_TRANSPARENT | _EX_APPWINDOW)) | base
        if target != current:
            set_long(wintypes.HWND(hwnd), _GWL_EXSTYLE, target)
            set_pos = getattr(u32, "SetWindowPos", None)
            if set_pos is not None:
                try:
                    if isinstance(set_pos, ctypes._CFuncPtr):
                        set_pos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
                        set_pos.restype = wintypes.BOOL
                    set_pos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, _SWP_STYLE_REFRESH)
                except Exception:
                    pass
        verified = int(get_long(wintypes.HWND(hwnd), _GWL_EXSTYLE))
        if (verified & base) != base:
            return False
        return bool(verified & _EX_TRANSPARENT) == bool(clickthrough)
    except Exception:
        return False


def _render_dock_hint_image(
    text: str,
    tokens,
    *,
    scale: float = 1.0,
    asset_root: str | Path | None = None,
    locale: str | None = None,
):
    """Render a compact 2x-supersampled Petit Planet styled Alt+Click hint pill."""
    if not pil_available() or not text:
        return None
    try:
        from PIL import Image, ImageDraw
        from .hud_render import _load_pil_font, _rounded_vertical_gradient, parse_hex_color
    except Exception:
        return None
    sc = max(0.70, min(1.60, float(scale)))
    s = 2
    font_px = max(10, round(11.5 * sc))
    font = _load_pil_font(font_px * s, asset_root=asset_root, locale=locale)
    if font is None:
        return None
    probe = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    probe_draw = ImageDraw.Draw(probe)
    bbox = probe_draw.textbbox((0, 0), text, font=font)
    text_w_s = max(1, int(bbox[2] - bbox[0]))
    text_h_s = max(1, int(bbox[3] - bbox[1]))
    pad_x = max(10, round(12.0 * sc))
    pad_y = max(6, round(7.5 * sc))
    badge_d = max(6, round(7.0 * sc))
    gap = max(6, round(7.0 * sc))
    max_w = max(220, round(360.0 * sc))
    logical_w = min(max_w, pad_x * 2 + badge_d + gap + math.ceil(text_w_s / s) + 2)
    logical_h = max(28, pad_y * 2 + max(badge_d, math.ceil(text_h_s / s)) + 2)
    W, H = logical_w * s, logical_h * s
    is_dark = parse_hex_color(tokens.surface)[0] < 128
    border_hex = tokens.accent if not is_purple_hex(tokens.accent) else ("#e0b45c" if is_dark else "#b98528")
    rim_hex = tokens.border if not is_purple_hex(tokens.border) else ("#725f4e" if is_dark else "#d5c3a8")
    fg_hex = tokens.foreground if not is_purple_hex(tokens.foreground) else ("#f6efe2" if is_dark else "#3b2c20")
    body_alpha = 236 if is_dark else 244
    radius = H // 2
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shell = _rounded_vertical_gradient(
        W,
        H,
        radius,
        parse_hex_color(tokens.surface_top, body_alpha),
        parse_hex_color(tokens.surface, body_alpha),
    )
    canvas.alpha_composite(shell, (0, 0))
    draw = ImageDraw.Draw(canvas)
    border_w = max(1, round(1.0 * sc * s))
    sheen_col = (255, 238, 196, 40) if is_dark else (255, 255, 255, 165)
    inset = border_w
    if W > 2 * inset + 4 and H > 2 * inset + 4:
        draw.rounded_rectangle(
            (inset, inset, W - 1 - inset, H - 1 - inset),
            radius=max(1, radius - inset),
            outline=sheen_col,
            width=max(1, round(0.6 * sc * s)),
        )
    draw.rounded_rectangle(
        (0, 0, W - 1, H - 1),
        radius=radius,
        outline=parse_hex_color(rim_hex, 190 if is_dark else 210),
        width=border_w,
    )
    bx = pad_x * s + (badge_d * s) // 2
    by = H // 2
    r = max(4, (badge_d * s) // 2)
    draw.polygon(
        [(bx, by - r), (bx + r, by), (bx, by + r), (bx - r, by)],
        fill=parse_hex_color(border_hex, 255),
    )
    tx = pad_x * s + badge_d * s + gap * s - bbox[0]
    ty = (H - text_h_s) // 2 - bbox[1]
    draw.text((tx, ty), text, font=font, fill=parse_hex_color(fg_hex, 255))
    return canvas.resize((logical_w, logical_h), Image.Resampling.LANCZOS)


def _unpack_lparam_xy(lparam: int) -> tuple[int, int]:
    """Decode signed 16-bit (x, y) coordinates from a Win32 LPARAM."""
    raw = int(lparam)
    x = ctypes.c_short(raw & 0xFFFF).value
    y = ctypes.c_short((raw >> 16) & 0xFFFF).value
    return int(x), int(y)


def _install_noactivate_wndproc(
    hwnd: int,
    user32=None,
    *,
    on_display_change: Callable[[], None] | None = None,
    hit_test_client: Callable[[int, int], bool] | None = None,
    on_client_click: Callable[[int, int], None] | None = None,
    require_alt: bool = False,
    is_alt_active: Callable[[], bool] | None = None,
) -> bool:
    """Subclass an overlay HWND for no-activate, zero-erase-flicker, display sync, and optional Alt+Click.

    - ``WM_MOUSEACTIVATE`` -> ``MA_NOACTIVATE`` (never steals focus from game)
    - ``WM_ERASEBKGND`` -> ``1`` (prevents Tk/Windows background erase flashes on layered HWNDs)
    - ``WM_DISPLAYCHANGE`` / ``WM_DPICHANGED`` -> invokes optional ``on_display_change`` callback
    - Optional ``hit_test_client`` + ``on_client_click`` (+ ``require_alt``): allows hit-tested
      clicks (gated by Alt when ``require_alt=True`` for the Speed/Goal side dock) while keeping
      ``MA_NOACTIVATE`` and never stealing focus from the game.
    """
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return False
    if on_display_change is not None:
        _DISPLAY_CHANGE_CALLBACKS[hwnd] = on_display_change
    if hit_test_client is not None and on_client_click is not None:
        _CLICKABLE_HITTEST_HANDLERS[hwnd] = (hit_test_client, on_client_click, bool(require_alt), is_alt_active)
    if hwnd in _NOACTIVATE_SUBCLASSES:
        return True
    try:
        u32 = user32 or _private_win32_dll("user32")
        set_ptr = getattr(u32, "SetWindowLongPtrW", None) or getattr(u32, "SetWindowLongW", None)
        call_prev = getattr(u32, "CallWindowProcW", None)
        screen_to_client = getattr(u32, "ScreenToClient", None)
        if set_ptr is None or call_prev is None:
            return False
        ptr_t = ctypes.c_ssize_t if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
        set_ptr.argtypes = (wintypes.HWND, ctypes.c_int, ptr_t)
        set_ptr.restype = ptr_t
        call_prev.argtypes = (ptr_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        call_prev.restype = ctypes.c_ssize_t
        if screen_to_client is not None:
            screen_to_client.argtypes = (wintypes.HWND, ctypes.c_void_p)
            screen_to_client.restype = wintypes.BOOL

        holder: list[int] = [0]

        def _check_alt_clickable(handlers) -> bool:
            alt_fn = handlers[3] if len(handlers) >= 4 else None
            if callable(alt_fn):
                try:
                    return bool(alt_fn())
                except Exception:
                    return _win32_alt_is_down(u32)
            return _win32_alt_is_down(u32)

        @_WNDPROC_TYPE
        def _wndproc(h, msg, wparam, lparam):
            if msg == _WM_MOUSEACTIVATE:
                return _MA_NOACTIVATE
            if msg == _WM_ERASEBKGND:
                return 1
            if msg == _WM_NCHITTEST:
                handlers = _CLICKABLE_HITTEST_HANDLERS.get(int(h))
                if handlers is not None and screen_to_client is not None:
                    hit_fn, _click_fn, req_alt = handlers[:3]
                    if req_alt and not _check_alt_clickable(handlers):
                        return _HTTRANSPARENT
                    sx, sy = _unpack_lparam_xy(lparam)
                    pt = _Point(sx, sy)
                    if screen_to_client(wintypes.HWND(h), ctypes.byref(pt)):
                        try:
                            return _HTCLIENT if hit_fn(int(pt.x), int(pt.y)) else _HTTRANSPARENT
                        except Exception:
                            return _HTTRANSPARENT
                    return _HTTRANSPARENT
            if msg == _WM_LBUTTONDOWN:
                handlers = _CLICKABLE_HITTEST_HANDLERS.get(int(h))
                if handlers is not None:
                    hit_fn, _click_fn, req_alt = handlers[:3]
                    if (not req_alt) or _check_alt_clickable(handlers):
                        cx, cy = _unpack_lparam_xy(lparam)
                        try:
                            if hit_fn(cx, cy):
                                return 0
                        except Exception:
                            pass
                    return 0
            if msg == _WM_LBUTTONUP:
                handlers = _CLICKABLE_HITTEST_HANDLERS.get(int(h))
                if handlers is not None:
                    hit_fn, click_fn, req_alt = handlers[:3]
                    if (not req_alt) or _check_alt_clickable(handlers):
                        cx, cy = _unpack_lparam_xy(lparam)
                        try:
                            if hit_fn(cx, cy):
                                click_fn(cx, cy)
                        except Exception:
                            pass
                    return 0
            if msg in (_WM_DISPLAYCHANGE, _WM_DPICHANGED):
                cb = _DISPLAY_CHANGE_CALLBACKS.get(int(h))
                if cb is not None:
                    try:
                        cb()
                    except Exception:
                        pass
            return call_prev(holder[0], h, msg, wparam, lparam)

        cb_addr = ctypes.cast(_wndproc, ctypes.c_void_p).value
        prev = int(set_ptr(wintypes.HWND(hwnd), _GWLP_WNDPROC, int(cb_addr)))
        if not prev:
            return False
        holder[0] = prev
        _NOACTIVATE_SUBCLASSES[hwnd] = (_wndproc, prev)
        return True
    except Exception:
        _LOG.debug("WM_MOUSEACTIVATE subclass skipped for hwnd=%s", hwnd, exc_info=True)
        return False


def _install_orders_wndproc(
    hwnd: int,
    user32=None,
    *,
    on_display_change: Callable[[], None] | None = None,
    hit_test_client: Callable[[int, int], bool] | None = None,
    on_event: Callable[[str, int, int, int, int], None] | None = None,
    is_dragging: Callable[[], bool] | None = None,
    is_alt_active: Callable[[], bool] | None = None,
) -> bool:
    """Subclass the dedicated Orders Overlay HWND for Alt-gated hover, drag, and clicks.

    - ``WM_MOUSEACTIVATE`` -> ``MA_NOACTIVATE`` (zero focus steal from Petit Planet)
    - ``WM_ERASEBKGND`` -> ``1``
    - ``WM_NCHITTEST`` -> ``HTCLIENT`` unconditionally while dragging or when Alt is held
      over the card; ``HTTRANSPARENT`` when Alt is released
    - ``WM_LBUTTONDOWN`` / ``WM_LBUTTONUP`` / ``WM_CAPTURECHANGED`` manage ``SetCapture`` /
      ``ReleaseCapture`` so Alt+Drag tracks smoothly at any mouse velocity
    - Always replaces any generic ``_install_noactivate_wndproc`` previously installed on
      the same HWND so Orders events never leak to Tk's canvas bindings.
    """
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return False
    if on_display_change is not None:
        _DISPLAY_CHANGE_CALLBACKS[hwnd] = on_display_change
    if hit_test_client is not None and on_event is not None:
        _ORDERS_EVENT_HANDLERS[hwnd] = (hit_test_client, on_event, is_dragging, is_alt_active)
    if hwnd in _ORDERS_SUBCLASSES and hwnd in _NOACTIVATE_SUBCLASSES:
        return True
    try:
        u32 = user32 or _private_win32_dll("user32")
        set_ptr = getattr(u32, "SetWindowLongPtrW", None) or getattr(u32, "SetWindowLongW", None)
        call_prev = getattr(u32, "CallWindowProcW", None)
        screen_to_client = getattr(u32, "ScreenToClient", None)
        client_to_screen = getattr(u32, "ClientToScreen", None)
        track_mouse = getattr(u32, "TrackMouseEvent", None)
        set_capture = getattr(u32, "SetCapture", None)
        release_capture = getattr(u32, "ReleaseCapture", None)
        if set_ptr is None or call_prev is None:
            return False
        ptr_t = ctypes.c_ssize_t if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
        set_ptr.argtypes = (wintypes.HWND, ctypes.c_int, ptr_t)
        set_ptr.restype = ptr_t
        call_prev.argtypes = (ptr_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        call_prev.restype = ctypes.c_ssize_t
        if screen_to_client is not None:
            screen_to_client.argtypes = (wintypes.HWND, ctypes.c_void_p)
            screen_to_client.restype = wintypes.BOOL
        if client_to_screen is not None:
            client_to_screen.argtypes = (wintypes.HWND, ctypes.c_void_p)
            client_to_screen.restype = wintypes.BOOL
        if track_mouse is not None:
            track_mouse.argtypes = (ctypes.c_void_p,)
            track_mouse.restype = wintypes.BOOL
        if set_capture is not None:
            set_capture.argtypes = (wintypes.HWND,)
            set_capture.restype = wintypes.HWND
        if release_capture is not None:
            release_capture.argtypes = ()
            release_capture.restype = wintypes.BOOL

        if hwnd in _NOACTIVATE_SUBCLASSES and hwnd not in _ORDERS_SUBCLASSES:
            _old_cb, old_prev = _NOACTIVATE_SUBCLASSES.pop(hwnd)
            try:
                set_ptr(wintypes.HWND(hwnd), _GWLP_WNDPROC, int(old_prev))
            except Exception:
                pass

        holder: list[int] = [0]
        tracking_leave: list[bool] = [False]
        captured: list[bool] = [False]

        def _client_to_screen_xy(h_wnd, cx: int, cy: int, *, prefer_cursor_pos: bool = False) -> tuple[int, int]:
            if prefer_cursor_pos:
                pos = _win32_cursor_pos(u32)
                if pos is not None:
                    return pos
            if client_to_screen is not None:
                pt = _Point(cx, cy)
                if client_to_screen(wintypes.HWND(h_wnd), ctypes.byref(pt)):
                    return (int(pt.x), int(pt.y))
            return (cx, cy)

        def _is_dragging_now(handlers) -> bool:
            if captured[0]:
                return True
            drag_fn = handlers[2] if len(handlers) >= 3 else None
            if callable(drag_fn):
                try:
                    return bool(drag_fn())
                except Exception:
                    return False
            return False

        def _is_orders_alt_now(handlers) -> bool:
            alt_fn = handlers[3] if len(handlers) >= 4 else None
            if callable(alt_fn):
                try:
                    return bool(alt_fn())
                except Exception:
                    return _win32_alt_is_down(u32)
            return _win32_alt_is_down(u32)

        @_WNDPROC_TYPE
        def _wndproc(h, msg, wparam, lparam):
            if msg == _WM_MOUSEACTIVATE:
                return _MA_NOACTIVATE
            if msg == _WM_ERASEBKGND:
                return 1
            if msg == _WM_MENUCHAR:
                return _MNC_CLOSE << 16
            if msg == _WM_NCHITTEST:
                handlers = _ORDERS_EVENT_HANDLERS.get(int(h))
                if handlers is not None:
                    alt_now = _is_orders_alt_now(handlers)
                    if not alt_now:
                        captured[0] = False
                        return _HTTRANSPARENT
                    if _is_dragging_now(handlers):
                        return _HTCLIENT
                    hit_fn = handlers[0]
                    if screen_to_client is not None:
                        sx, sy = _unpack_lparam_xy(lparam)
                        pt = _Point(sx, sy)
                        if screen_to_client(wintypes.HWND(h), ctypes.byref(pt)):
                            try:
                                return _HTCLIENT if hit_fn(int(pt.x), int(pt.y)) else _HTTRANSPARENT
                            except Exception:
                                return _HTTRANSPARENT
                return _HTTRANSPARENT
            if msg == _WM_MOUSEMOVE:
                handlers = _ORDERS_EVENT_HANDLERS.get(int(h))
                if handlers is not None:
                    evt_fn = handlers[1]
                    dragging_now = _is_dragging_now(handlers)
                    alt_now = _is_orders_alt_now(handlers)
                    if dragging_now or alt_now:
                        if not dragging_now and not tracking_leave[0] and track_mouse is not None:
                            tme = _TRACKMOUSEEVENT(
                                ctypes.sizeof(_TRACKMOUSEEVENT),
                                _TME_LEAVE,
                                wintypes.HWND(h),
                                0,
                            )
                            if track_mouse(ctypes.byref(tme)):
                                tracking_leave[0] = True
                        cx, cy = _unpack_lparam_xy(lparam)
                        sx, sy = _client_to_screen_xy(h, cx, cy, prefer_cursor_pos=dragging_now)
                        try:
                            evt_fn("move", cx, cy, sx, sy)
                        except Exception:
                            pass
                    else:
                        if tracking_leave[0]:
                            tracking_leave[0] = False
                        try:
                            evt_fn("leave", 0, 0, 0, 0)
                        except Exception:
                            pass
                return 0
            if msg == _WM_MOUSELEAVE:
                tracking_leave[0] = False
                handlers = _ORDERS_EVENT_HANDLERS.get(int(h))
                if handlers is not None:
                    if _is_dragging_now(handlers):
                        return 0
                    try:
                        handlers[1]("leave", 0, 0, 0, 0)
                    except Exception:
                        pass
                return 0
            if msg in (_WM_LBUTTONDOWN, _WM_LBUTTONDBLCLK):
                handlers = _ORDERS_EVENT_HANDLERS.get(int(h))
                if handlers is not None and _is_orders_alt_now(handlers):
                    cx, cy = _unpack_lparam_xy(lparam)
                    sx, sy = _client_to_screen_xy(h, cx, cy, prefer_cursor_pos=True)
                    try:
                        handlers[1]("down", cx, cy, sx, sy)
                    except Exception:
                        pass
                return 0
            if msg == _WM_LBUTTONUP:
                if captured[0]:
                    captured[0] = False
                    if release_capture is not None:
                        try:
                            release_capture()
                        except Exception:
                            pass
                handlers = _ORDERS_EVENT_HANDLERS.get(int(h))
                if handlers is not None:
                    cx, cy = _unpack_lparam_xy(lparam)
                    sx, sy = _client_to_screen_xy(h, cx, cy, prefer_cursor_pos=True)
                    try:
                        handlers[1]("up", cx, cy, sx, sy)
                    except Exception:
                        pass
                return 0
            if msg == _WM_CAPTURECHANGED:
                captured[0] = False
                handlers = _ORDERS_EVENT_HANDLERS.get(int(h))
                if handlers is not None and _is_dragging_now(handlers):
                    try:
                        handlers[1]("cancel_drag", 0, 0, 0, 0)
                    except Exception:
                        pass
                return 0
            if msg in (_WM_DISPLAYCHANGE, _WM_DPICHANGED):
                cb = _DISPLAY_CHANGE_CALLBACKS.get(int(h))
                if cb is not None:
                    try:
                        cb()
                    except Exception:
                        pass
            return call_prev(holder[0], h, msg, wparam, lparam)

        cb_addr = ctypes.cast(_wndproc, ctypes.c_void_p).value
        prev = int(set_ptr(wintypes.HWND(hwnd), _GWLP_WNDPROC, int(cb_addr)))
        if not prev:
            return False
        holder[0] = prev
        _NOACTIVATE_SUBCLASSES[hwnd] = (_wndproc, prev)
        _ORDERS_SUBCLASSES.add(hwnd)
        return True
    except Exception:
        _LOG.debug("Orders WndProc subclass skipped for hwnd=%s", hwnd, exc_info=True)
        return False


def _remove_noactivate_wndproc(hwnd: int | None, user32=None) -> bool:
    """Restore the original ``WndProc`` for a previously subclassed overlay HWND."""
    if not isinstance(hwnd, int):
        return False
    _DISPLAY_CHANGE_CALLBACKS.pop(hwnd, None)
    _CLICKABLE_HITTEST_HANDLERS.pop(hwnd, None)
    _ORDERS_EVENT_HANDLERS.pop(hwnd, None)
    _ORDERS_SUBCLASSES.discard(hwnd)
    if hwnd not in _NOACTIVATE_SUBCLASSES:
        return False
    _cb, prev = _NOACTIVATE_SUBCLASSES.pop(hwnd)
    if sys.platform != "win32":
        return True
    try:
        u32 = user32 or _private_win32_dll("user32")
        set_ptr = getattr(u32, "SetWindowLongPtrW", None) or getattr(u32, "SetWindowLongW", None)
        u32.IsWindow.argtypes = (wintypes.HWND,)
        u32.IsWindow.restype = wintypes.BOOL
        if set_ptr is not None and u32.IsWindow(wintypes.HWND(hwnd)):
            ptr_t = ctypes.c_ssize_t if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_long
            set_ptr.argtypes = (wintypes.HWND, ctypes.c_int, ptr_t)
            set_ptr.restype = ptr_t
            set_ptr(wintypes.HWND(hwnd), _GWLP_WNDPROC, int(prev))
        return True
    except Exception:
        return False


_WDA_NONE = 0x00000000
_WDA_EXCLUDEFROMCAPTURE = 0x00000011
_EVENT_SYSTEM_FOREGROUND = 0x0003
_WINEVENT_OUTOFCONTEXT = 0x0000
_WINEVENT_SKIPOWNPROCESS = 0x0002
_WINEVENTPROC_TYPE = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.HWND,
    wintypes.LONG,
    wintypes.LONG,
    wintypes.DWORD,
    wintypes.DWORD,
)


def _apply_display_affinity(hwnd: int | None, exclude_from_capture: bool, user32=None) -> bool:
    """Apply ``SetWindowDisplayAffinity`` (``WDA_EXCLUDEFROMCAPTURE = 0x11``) with safe fallback.

    Excludes the overlay HWND from screenshots, OBS/screen capture, and Windows
    Graphics Capture (preventing any possibility of WGC self-capturing the HUD).
    On older Windows builds (< Win10 2004) where ``0x11`` is unsupported, fails
    safely to ``False`` without raising.
    """
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return False
    try:
        u32 = user32 or _private_win32_dll("user32")
        fn = getattr(u32, "SetWindowDisplayAffinity", None)
        if fn is None:
            return False
        fn.argtypes = (wintypes.HWND, wintypes.DWORD)
        fn.restype = wintypes.BOOL
        affinity = _WDA_EXCLUDEFROMCAPTURE if exclude_from_capture else _WDA_NONE
        ok = bool(fn(wintypes.HWND(hwnd), wintypes.DWORD(affinity)))
        if not ok and exclude_from_capture:
            _LOG.debug(
                "SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) unsupported on this OS build (hwnd=0x%X err=%d)",
                hwnd, ctypes.get_last_error(),
            )
        return ok
    except Exception:
        _LOG.debug("SetWindowDisplayAffinity skipped (hwnd=0x%X)", hwnd, exc_info=True)
        return False


class WinEventForegroundHook:
    """Out-of-context Win32 ``EVENT_SYSTEM_FOREGROUND`` hook for <5ms Alt-Tab reactions.

    Installed on the Tk main thread so Windows dispatches foreground-change
    notifications directly through Tk's message loop with zero extra threads.
    Always falls back cleanly to polling when unavailable or on non-Windows.
    """

    def __init__(self, on_foreground: Callable[[int], None], *, user32=None) -> None:
        self._on_foreground = on_foreground
        self._user32 = user32
        self._handle: int | None = None
        self._cb: object | None = None

    @property
    def active(self) -> bool:
        return bool(self._handle)

    def start(self) -> bool:
        if sys.platform != "win32" or self._handle:
            return bool(self._handle)
        try:
            u32 = self._user32 or _private_win32_dll("user32")
            set_hook = getattr(u32, "SetWinEventHook", None)
            if set_hook is None:
                return False
            set_hook.argtypes = (
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HMODULE,
                _WINEVENTPROC_TYPE,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.DWORD,
            )
            set_hook.restype = wintypes.HANDLE

            @_WINEVENTPROC_TYPE
            def _proc(_hook, event, hwnd, _id_obj, _id_child, _thread, _time):
                if int(event) == _EVENT_SYSTEM_FOREGROUND:
                    try:
                        self._on_foreground(int(hwnd) if hwnd else 0)
                    except Exception:
                        _LOG.debug("foreground event callback error", exc_info=True)

            handle = set_hook(
                _EVENT_SYSTEM_FOREGROUND,
                _EVENT_SYSTEM_FOREGROUND,
                0,
                _proc,
                0,
                0,
                _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS,
            )
            handle_int = int(handle) if handle else 0
            if not handle_int:
                return False
            self._user32 = u32
            self._cb = _proc
            self._handle = handle_int
            return True
        except Exception:
            _LOG.debug("SetWinEventHook unavailable; using poll fallback", exc_info=True)
            return False

    def close(self) -> None:
        handle, self._handle = self._handle, None
        cb, self._cb = self._cb, None
        del cb
        if not handle or sys.platform != "win32":
            return
        try:
            u32 = self._user32 or _private_win32_dll("user32")
            unhook = getattr(u32, "UnhookWinEvent", None)
            if unhook is not None:
                unhook.argtypes = (wintypes.HANDLE,)
                unhook.restype = wintypes.BOOL
                unhook(wintypes.HANDLE(handle))
        except Exception:
            _LOG.debug("UnhookWinEvent skipped", exc_info=True)


def _show_windows_overlay(
    root,
    user32,
    opacity=None,
    *,
    per_pixel_alpha: bool = False,
    show_window: bool = True,
    clickable: bool = False,
    install_wndproc: bool = True,
) -> tuple[int, int]:
    """Style Tk's outer HWND while hidden, then optionally show it without activation.

    When ``per_pixel_alpha`` is True, ``SetLayeredWindowAttributes`` is skipped
    so the layered HWND remains eligible for true 32-bit premultiplied BGRA
    ``UpdateLayeredWindow(ULW_ALPHA)`` compositing.  When ``clickable`` is True
    (3-button side stopwatch dock), ``WS_EX_TRANSPARENT`` is omitted so Alt+Click
    hits the 3 buttons directly while ``WS_EX_NOACTIVATE`` + ``MA_NOACTIVATE``
    keeps game focus 100% untouched.
    """
    root.update_idletasks()
    child = root.winfo_id()
    hwnd = int(root.wm_frame(), 0)
    user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
    user32.GetAncestor.restype = wintypes.HWND
    if not hwnd or hwnd == child or user32.GetAncestor(child, 2) != hwnd:
        raise OverlayUnavailable("The Tk top-level overlay HWND could not be resolved")

    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    user32.SetWindowLongW.restype = wintypes.LONG
    current = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    if clickable:
        desired_bits = _EX_LAYERED | _EX_TOOLWINDOW | _EX_NOACTIVATE
        target_style = (current & ~(_EX_TRANSPARENT | _EX_APPWINDOW)) | desired_bits
    else:
        desired_bits = _INPUT_PASSTHROUGH
        target_style = (current & ~_EX_APPWINDOW) | desired_bits
    user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, target_style)
    set_pos = getattr(user32, "SetWindowPos", None)
    if set_pos is not None:
        try:
            set_pos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
            set_pos.restype = wintypes.BOOL
            set_pos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, _SWP_STYLE_REFRESH)
        except Exception:
            pass
    applied_ex = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    if (applied_ex & desired_bits) != desired_bits or (applied_ex & _EX_APPWINDOW) != 0:
        raise OverlayUnavailable("Windows did not apply the overlay input styles")
    if install_wndproc:
        _install_noactivate_wndproc(hwnd, user32)

    if opacity is not None and not per_pixel_alpha:
        user32.SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD)
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        if not user32.SetLayeredWindowAttributes(wintypes.HWND(hwnd), 0, round(255*opacity), 2):
            raise OverlayUnavailable("Windows could not apply the requested opacity")
    if not show_window:
        return hwnd, int(user32.GetWindowLongW(hwnd, _GWL_EXSTYLE))
    return _reveal_windows_overlay(root, hwnd, user32, clickable=clickable)


def _reveal_windows_overlay(root, hwnd: int, user32, *, clickable: bool = False) -> tuple[int, int]:
    """Reveal an already-styled (and pre-painted) overlay HWND without activation."""
    user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.ShowWindow.restype = wintypes.BOOL
    user32.ShowWindow(wintypes.HWND(hwnd), 4)
    if not user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0073):
        raise OverlayUnavailable("Windows could not show the overlay without activation")
    style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    if (style & _EX_APPWINDOW) != 0 or (style & _EX_TOOLWINDOW) == 0:
        user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
        user32.SetWindowLongW.restype = wintypes.LONG
        user32.SetWindowLongW(hwnd, _GWL_EXSTYLE, (style & ~_EX_APPWINDOW) | _EX_TOOLWINDOW)
        user32.SetWindowPos(wintypes.HWND(hwnd), None, 0, 0, 0, 0, _SWP_STYLE_REFRESH)
        style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    required = (_EX_LAYERED | _EX_TOOLWINDOW | _EX_NOACTIVATE | _EX_TOPMOST) if clickable else _REQUIRED_EXSTYLE
    base_bits = (_EX_LAYERED | _EX_TOOLWINDOW | _EX_NOACTIVATE) if clickable else _INPUT_PASSTHROUGH
    if style & required != required:
        if (style & base_bits) == base_bits and not (style & _EX_TOPMOST):
            try:
                root.attributes("-topmost", True)
                root.update_idletasks()
            except Exception:
                pass
            user32.SetWindowPos(hwnd, wintypes.HWND(-1), 0, 0, 0, 0, 0x0033)
            style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
    if style & required != required:
        raise OverlayUnavailable(
            f"Windows did not retain the required overlay styles "
            f"(got=0x{style & 0xFFFFFFFF:08X} required=0x{_REQUIRED_EXSTYLE:08X})"
        )
    return hwnd, style


def _ease_out_cubic(t: float) -> float:
    """Smooth cubic ease-out curve ``1 - (1 - t)^3`` clamped to ``[0, 1]``."""
    clamped = max(0.0, min(1.0, float(t)))
    inv = 1.0 - clamped
    return 1.0 - (inv * inv * inv)


BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


def set_process_below_normal_priority() -> bool:
    if sys.platform != "win32":
        return False
    try:
        kernel32 = _private_win32_dll("kernel32")
        kernel32.GetCurrentProcess.argtypes = ()
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.SetPriorityClass.restype = wintypes.BOOL
        return bool(kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS))
    except Exception:
        _LOG.debug("below-normal process priority skipped", exc_info=True)
        return False


_set_process_below_normal_priority = set_process_below_normal_priority


def _set_native_window_alpha(hwnd: int | None, opacity: float) -> bool:
    """Update a layered Win32 overlay HWND's alpha cleanly without redrawing."""
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return False
    try:
        alpha = max(0, min(255, round(255.0 * float(opacity))))
        user32 = _private_win32_dll("user32")
        user32.SetLayeredWindowAttributes.argtypes = (wintypes.HWND, wintypes.COLORREF, ctypes.c_ubyte, wintypes.DWORD)
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        return bool(user32.SetLayeredWindowAttributes(wintypes.HWND(hwnd), 0, alpha, 2))
    except Exception:
        _LOG.debug("native window alpha update skipped", exc_info=True)
        return False


def _apply_native_window_bounds(hwnd: int | None, x: int, y: int, width: int, height: int) -> None:
    """Atomically move and resize a Win32 overlay HWND without activation.

    On Windows, Tk's ``geometry()`` on an ``overrideredirect(True)`` window
    shown via ``ShowWindow(SW_SHOWNOACTIVATE)`` can resize the HWND in place
    after ``canvas.configure()`` while keeping the previous ``(x, y)`` origin.
    Calling ``SetWindowPos`` with ``SWP_NOZORDER | SWP_NOACTIVATE`` guarantees
    0px right-edge drift on the Activity Card and 0px downward jump on the
    bottom-anchored Status Bar when its row count or dock tier changes.
    """
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return
    if width <= 0 or height <= 0:
        return
    try:
        user32 = _private_win32_dll("user32")
        user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetWindowPos(
            wintypes.HWND(hwnd),
            wintypes.HWND(-1),
            int(x), int(y), int(width), int(height),
            0x0010,
        )
    except Exception:
        _LOG.debug("native window bounds update skipped", exc_info=True)


class _Point(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD)]


def window_display_metrics(window_handle: int) -> tuple[Rect | None, int | None]:
    """Read the work area and physical DPI for the target's monitor."""
    if sys.platform != "win32":
        return None, None
    user32 = _private_win32_dll("user32")
    hwnd = wintypes.HWND(window_handle)
    user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    monitor = user32.MonitorFromWindow(hwnd, 2)
    info = _MonitorInfo(size=ctypes.sizeof(_MonitorInfo))
    work = None
    dpi = None
    if monitor and user32.GetMonitorInfoW(wintypes.HANDLE(monitor), ctypes.byref(info)):
        mon_region = info.monitor
        work_region = info.work
        monitor_rect = Rect(
            mon_region.left, mon_region.top,
            mon_region.right - mon_region.left, mon_region.bottom - mon_region.top,
        )
        work = Rect(
            work_region.left, work_region.top,
            work_region.right - work_region.left, work_region.bottom - work_region.top,
        )
        client_bounds = window_client_bounds(window_handle)
        if client_bounds is not None:
            cx, cy, cw, ch = client_bounds
            if (cx <= monitor_rect.x and cy <= monitor_rect.y
                    and cx + cw >= monitor_rect.right and cy + ch >= monitor_rect.bottom):
                work = Rect(
                    min(cx, monitor_rect.x),
                    min(cy, monitor_rect.y),
                    max(cx + cw, monitor_rect.right) - min(cx, monitor_rect.x),
                    max(cy + ch, monitor_rect.bottom) - min(cy, monitor_rect.y),
                )
            elif (cw >= monitor_rect.width - 16
                  and cy + ch >= monitor_rect.bottom
                  and work is not None):
                work = Rect(work.x, work.y, work.width, max(work.height, monitor_rect.bottom - work.y))
    if monitor:
        try:
            shcore = _private_win32_dll("shcore")
            measure = getattr(shcore, "GetDpiForMonitor", None)
        except OSError:
            measure = None
        if measure:
            measure.argtypes = (
                wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT),
            )
            measure.restype = ctypes.c_long
            x_dpi, y_dpi = wintypes.UINT(), wintypes.UINT()
            if measure(wintypes.HANDLE(monitor), 0, ctypes.byref(x_dpi), ctypes.byref(y_dpi)) == 0:
                dpi = x_dpi.value or None
    if dpi is None and (measure_window := getattr(user32, "GetDpiForWindow", None)):
        try:
            measure_window.argtypes = (wintypes.HWND,)
            measure_window.restype = wintypes.UINT
            dpi = measure_window(hwnd) or None
        except Exception:
            dpi = None
    if dpi is None:
        try:
            gdi32 = _private_win32_dll("gdi32")
            user32.GetDC.argtypes = (wintypes.HWND,)
            user32.GetDC.restype = wintypes.HDC
            user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
            user32.ReleaseDC.restype = ctypes.c_int
            gdi32.GetDeviceCaps.argtypes = (wintypes.HDC, ctypes.c_int)
            gdi32.GetDeviceCaps.restype = ctypes.c_int
            hdc = user32.GetDC(None)
            if hdc:
                try:
                    val = int(gdi32.GetDeviceCaps(hdc, 88))
                    if val >= 48:
                        dpi = val
                finally:
                    user32.ReleaseDC(None, hdc)
        except Exception:
            dpi = None
    if dpi is None:
        dpi = 96
    return work, dpi


def window_client_bounds(window_handle: int) -> tuple[int, int, int, int] | None:
    """Return ``(screen_x, screen_y, width, height)`` for an HWND client area.

    This is a read-only query used to align the overlay with the captured
    client surface. It intentionally does not activate or otherwise interact
    with the selected window.
    """

    if sys.platform != "win32":
        return None
    user32 = _private_win32_dll("user32")
    user32.IsWindow.argtypes = (wintypes.HWND,)
    user32.IsWindow.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.c_void_p)
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = (wintypes.HWND, ctypes.c_void_p)
    user32.ClientToScreen.restype = wintypes.BOOL
    hwnd = wintypes.HWND(window_handle)
    if not user32.IsWindow(hwnd):
        return None
    rect = wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    point = _Point(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(point)):
        return None
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    return int(point.x), int(point.y), int(width), int(height)


def _event_timestamp(value: datetime | str | None) -> float | None:
    """Return a comparable timestamp for a catch event, when available."""
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _fit_label(text: str, width: int, measure: Callable[[str], int], suffix: str = "") -> str:
    """Elide only the visual label, leaving a verified quantity or quality visible."""
    text = " ".join(text.split())
    if measure(text) <= width:
        return text
    tail = "…" + suffix
    if measure(tail) > width:
        return ""
    low, high = 0, len(text) - len(suffix)
    while low < high:
        mid = (low + high + 1) // 2
        if measure(text[:mid] + tail) <= width:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + tail


def _wrap_status_text(text: str, width: int, measure: Callable[[str], int]) -> list[str]:
    """Wrap a chip by measured glyph width, including unbroken values."""
    lines = [""]
    for word in text.split():
        candidate = f"{lines[-1]} {word}".strip()
        if measure(candidate) <= width:
            lines[-1] = candidate
            continue
        if lines[-1]:
            lines.append("")
        if measure(word) <= width:
            lines[-1] = word
            continue
        for char in word:
            if lines[-1] and measure(lines[-1] + char) > width:
                lines.append("")
            lines[-1] += char
    return lines


_COMPACT_COUNTER_LABELS = {
    "fish": "Cá",
    "shellfish": "Biển",
    "insect": "Côn trùng",
    "gather_wood": "Gỗ",
    "gather_sap": "Nhựa cây",
    "gather_ore": "Quặng",
    "gather_fruit": "Trái cây",
    "fruit_harvest": "Trái cây",
    "gather_flower": "Hoa",
    "flower_harvest": "Hoa",
    "gather_shell": "Vỏ sò",
    "gather_coral": "San hô",
    "gather_coral_branch": "San hô",
    "gather_mushroom": "Nấm",
    "gather_weed": "Cỏ dại",
    "gather_crop": "Cây trồng",
    "crop_harvest": "Cây trồng",
}

_COMMON_TIER_PREFIXES = (
    "xám", "thường", "trắng", "grey", "gray", "white", "common", "standard", "normal",
    "weiß", "weiss", "común", "blanc", "putih", "bianco", "白", "일반", "ธรรมดา", "beyaz", "обыч",
)
_TIER_TOKEN_PREFIXES = (
    ("vàng rực rỡ", "vivid"),
    ("sặc sỡ", "vivid"),
    ("rực rỡ", "vivid"),
    ("vivid", "vivid"),
    ("radiant", "vivid"),
    ("vàng độc quyền", "gold"),
    ("vàng", "gold"),
    ("gold", "gold"),
    ("epic", "gold"),
    ("oro", "gold"),
    ("or", "gold"),
    ("ouro", "gold"),
    ("emas", "gold"),
    ("altın", "gold"),
    ("altin", "gold"),
    ("золот", "gold"),
    ("ทอง", "gold"),
    ("金", "gold"),
    ("골드", "gold"),
    ("황금", "gold"),
    ("tím", "purple"),
    ("hiếm", "purple"),
    ("purple", "purple"),
    ("rare", "purple"),
    ("lila", "purple"),
    ("morado", "purple"),
    ("púrpura", "purple"),
    ("violet", "purple"),
    ("ungu", "purple"),
    ("viola", "purple"),
    ("roxo", "purple"),
    ("mor", "purple"),
    ("фиолет", "purple"),
    ("ม่วง", "purple"),
    ("紫", "purple"),
    ("보라", "purple"),
)


def _extract_fauna_tiers(value: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Parse ``'267 · Tím 76 · Vàng 1 · Xám 190'`` into ``('267', (('purple','76'), ('gold','1')))``.

    Common/Gray (``Xám``) is omitted from the tier breakdown. Order is fixed:
    Purple (Tím) first, then Gold (Vàng), then Vivid (Sặc sỡ).
    """
    parts = [part.strip() for part in str(value).split(" · ") if part.strip()]
    if len(parts) <= 1:
        return (parts[0] if parts else str(value)), ()
    head, rest = parts[0], parts[1:]
    totals: dict[str, int] = {}
    for item in rest:
        match = re.match(r"^(.*?)\s+([0-9]+)$", item)
        if not match:
            continue
        label_cf = match.group(1).strip().casefold()
        if any(label_cf.startswith(prefix) for prefix in _COMMON_TIER_PREFIXES):
            continue
        tier_key = next((tk for prefix, tk in _TIER_TOKEN_PREFIXES if label_cf.startswith(prefix)), None)
        if tier_key is None:
            continue
        totals[tier_key] = totals.get(tier_key, 0) + int(match.group(2))
    ordered = tuple(
        (tk, str(totals[tk]))
        for tk in ("purple", "gold", "vivid")
        if totals.get(tk, 0) > 0
    )
    return head, ordered


def _compact_counter_value(value: str) -> str:
    """Format fauna counter value cleanly using structured tier tokens (no 'T'/'V' letters)."""
    head, tiers = _extract_fauna_tiers(value)
    if not tiers:
        return head
    tier_text = " ".join(f"\x1f{tk}:{cnt}" for tk, cnt in tiers)
    return f"{head} {tier_text}"


def _parse_fauna_display(content: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """Split a fauna chip content string into base text (e.g. ``'Cá 267'``) and tier gem badges."""
    if "\x1f" not in content:
        return content, ()
    head_part, _, rest = content.partition("\x1f")
    tiers: list[tuple[str, str]] = []
    for token in (rest.split("\x1f")):
        clean = token.strip()
        if ":" in clean:
            tk, cnt = clean.split(":", 1)
            tk = tk.strip()
            cnt = cnt.strip()
            if tk in {"purple", "gold", "vivid"} and cnt:
                tiers.append((tk, cnt))
    return head_part.rstrip(), tuple(tiers)


def _plain_fauna_display(content: str) -> str:
    """Plain fallback text without control separators (for non-PIL Tk hosts)."""
    base, tiers = _parse_fauna_display(content)
    if not tiers:
        return base
    syms = {"purple": "◆", "gold": "★", "vivid": "✦"}
    return f"{base} " + " ".join(f"{syms.get(tk, '◆')}{cnt}" for tk, cnt in tiers)


def _format_coin_total(amount: int, *, locale: str = DEFAULT_LANGUAGE) -> str:
    """Format a verified positive coin total in the active app language."""
    lang = normalize_language(locale)
    if lang == "vi":
        return f"{int(amount):,}".replace(",", ".") + " xu"
    unit = i18n_t("status_bar.coins", lang)
    return f"{int(amount):,} {unit}"


def _is_gather_status_row(row) -> bool:
    """Return True if ``row`` is a non-empty Row 3 gather sub-row."""
    return bool(row) and all(
        str(item[0]).startswith("gather_") or str(item[0]).endswith("_harvest")
        for item in row
    )


def _wrap_gather_row_chips(gather_chips: Sequence[tuple], *, max_per_row: int = 5) -> tuple[tuple, ...]:
    """Split >5 gather chips into 2 balanced centered sub-rows (max 5/row) to avoid tiny downscaling."""
    items = tuple(gather_chips)
    n = len(items)
    if n == 0:
        return ()
    if n <= max_per_row:
        return (items,)
    split_at = (n + 1) // 2
    if split_at > max_per_row:
        rows: list[tuple] = []
        for idx in range(0, n, max_per_row):
            rows.append(items[idx:idx + max_per_row])
        return tuple(rows)
    return (items[:split_at], items[split_at:])


def _compact_status_rows(rows, *, locale: str = DEFAULT_LANGUAGE):
    """Build strictly 3 independent functional HUD sections from canonical ``StatusBarRenderer`` rows.

    - Row 1 (always visible): Time · Playtime · Stamina (lightning + pure int) · Coins
    - Row 2 (fauna only, never merged with Row 3): Fish · Shore · Insect (localized)
    - Row 3 (gather only, never merged with Row 2): 1-5 gather categories on 1 compact line,
      or 6-10 categories wrapped cleanly into 2 balanced centered sub-rows (max 5/row) so
      fonts and icons never downscale tiny or stretch excessively wide.
    """
    lang = normalize_language(locale)
    system_chips = []
    fauna_chips = []
    gather_chips = []
    telemetry_chips = []

    def _compact_label(key: str, label: str) -> str:
        clean = str(label or "").strip()
        if key == "shellfish":
            if lang == "vi" and (clean == "Sinh vật biển" or not clean):
                return "Biển"
            if clean:
                return clean
            return i18n_t("fauna.shellfish", lang)
        if clean:
            return clean
        i18n_key = StatusBarRenderer._CHIP_I18N_KEYS.get(key)
        if i18n_key:
            return i18n_t(i18n_key, lang)
        return _COMPACT_COUNTER_LABELS.get(key, key) if lang == "vi" else key

    for row in rows:
        for key, label, icon, value in row:
            if key in {"clock", "playtime", "stamina_current", "stamina", "coins"}:
                system_chips.append((key, value))
            elif key in {"fish", "shellfish", "insect"}:
                fauna_chips.append((key, _compact_label(key, label), icon, _compact_counter_value(value)))
            elif key.startswith("gather_") or key.endswith("_harvest"):
                gather_chips.append((key, _compact_label(key, label), icon, value))
            else:
                telemetry_chips.append((key, label, icon, value))

    fauna_rank = {"fish": 0, "shellfish": 1, "insect": 2}
    fauna_chips.sort(key=lambda item: fauna_rank.get(item[0], 99))

    system_row = []
    if system_chips:
        by_key = dict(system_chips)
        parts: list[str] = []
        clock_val = by_key.get("clock")
        if clock_val is not None:
            parts.append(clock_val[:5] if re.fullmatch(r"[0-2][0-9]:[0-5][0-9]:[0-5][0-9]", clock_val) else clock_val)
        play_val = by_key.get("playtime")
        if play_val is not None:
            parts.append(play_val)
        spent = by_key.get("stamina")
        if spent is not None and str(spent).strip().isdigit() and int(str(spent).strip()) > 0:
            parts.append(f"⚡ {int(str(spent).strip())}")
        coins_val = by_key.get("coins")
        if coins_val is not None:
            raw_coins = str(coins_val).strip()
            if raw_coins.isdigit():
                if int(raw_coins) > 0:
                    parts.append(_format_coin_total(int(raw_coins), locale=lang))
            elif raw_coins:
                parts.append(raw_coins)
        if parts:
            system_row.append(("system", "", "", " · ".join(parts)))
    system_row.extend(telemetry_chips)

    result = []
    if system_row:
        result.append(tuple(system_row))
    if fauna_chips:
        result.append(tuple(fauna_chips))
    if gather_chips:
        result.extend(_wrap_gather_row_chips(gather_chips, max_per_row=5))
    return tuple(result)


def _parse_system_segments(content: str) -> list[tuple[str, str]]:
    """Split compact Row 1 system content into semantic charm-bearing segments.

    Separates local clock (with clock charm) and process playtime (plain text)
    so every ``·`` separator dot across Row 1 gets identical symmetrical spacing.
    Works across all 15 localized coin currency units (``xu``, ``Dough``, etc.).
    """
    tokens = [part.strip() for part in str(content).split(" · ") if part.strip()]
    segments: list[tuple[str, str]] = []
    seen_clock = False
    for tok in tokens:
        if tok.startswith("⚡"):
            stamina_num = tok.lstrip("⚡").strip()
            if stamina_num:
                segments.append(("stamina", stamina_num))
        elif tok.endswith(" xu") or (bool(tok) and tok[0].isdigit() and " " in tok and ":" not in tok):
            segments.append(("coins", tok))
        elif not seen_clock:
            segments.append(("clock", tok))
            seen_clock = True
        else:
            segments.append(("playtime", tok))
    return segments


def _stable_digit_sample(text: str, measure) -> str:
    """Replace digits with the widest glyph in the active font to prevent horizontal jitter."""
    if not any(ch.isdigit() for ch in text):
        return text
    widest = max("0123456789", key=measure)
    return re.sub(r"[0-9]", widest, text)


def _stable_text_width(text: str, measure) -> int:
    """Measure text with fixed-digit width reservation so ticking digits never jitter."""
    raw = measure(text)
    sample = _stable_digit_sample(text, measure)
    return raw if sample == text else max(raw, measure(sample))


def _system_segments_width(
    segments: list[tuple[str, str]],
    measure,
    charm_px: int,
    charm_gap: int,
    dot_gap: int,
) -> int:
    total = 0
    for idx, (kind, text) in enumerate(segments):
        if idx > 0:
            total += dot_gap
        if kind != "playtime":
            total += charm_px + charm_gap
        total += _stable_text_width(text, measure)
    return total


def _fauna_display_width(
    content: str,
    measure,
    gem_px: int,
    gem_gap: int,
    tier_gap: int,
    *,
    total_tier_gap: int | None = None,
) -> int:
    """Measure Row 2 fauna chip text + miniature colored tier gem icons with tabular digits."""
    base, tiers = _parse_fauna_display(content)
    total = _stable_text_width(base, measure)
    if tiers:
        total += max(5, tier_gap) if total_tier_gap is None else max(4, total_tier_gap)
        for idx, (_tk, cnt) in enumerate(tiers):
            if idx > 0:
                total += tier_gap
            total += gem_px + gem_gap + _stable_text_width(cnt, measure)
    return total


def _status_plan(rows, lane: Rect, measure, measure_icon, line_height: int, icon_height: int,
                 padding: int, gap: int, compact: bool, *, pad_y: int | None = None,
                 outer_pad: int | None = None, sprite_px: int = 0, charm_px: int = 0,
                 row_gap: int | None = None, fauna_gap: int | None = None,
                 gather_gap: int | None = None, gather_sub_gap: int | None = None,
                 icon_text_gap: int | None = None,
                 charm_gap: int | None = None, dot_gap: int | None = None,
                 total_tier_gap: int | None = None, gem_gap: int | None = None,
                 tier_gap: int | None = None, require_icons: bool = False,
                 row1_compact: bool = False, row2_compact: bool = False,
                 row3_compact: bool = False, locale: str = DEFAULT_LANGUAGE):
    """Measure every row against its final chip widths before touching the canvas."""
    py = padding if pad_y is None else pad_y
    op = padding if outer_pad is None else outer_pad
    rg = gap if row_gap is None else row_gap
    gsg = max(2, rg // 2) if gather_sub_gap is None else gather_sub_gap
    budget = lane.width - 2 * op
    if lane.height > lane.width:
        wrapped = []
        for row in rows:
            longest = max(measure(word) for _, label, _, value in row
                          for word in _plain_fauna_display(f"{label} {value}".strip()).split())
            columns = max(1, (budget + gap) // (longest + 2 * padding + gap))
            wrapped.extend(row[start:start + columns] for start in range(0, len(row), columns))
        rows = wrapped
    gap_total = 0
    for r_idx in range(1, len(rows)):
        if _is_gather_status_row(rows[r_idx - 1]) and _is_gather_status_row(rows[r_idx]):
            gap_total += gsg
        else:
            gap_total += rg
    height = 2 * op + gap_total
    if height + len(rows) * (line_height + 2 * py) > lane.height:
        return None
    norm_loc = normalize_language(locale)
    short = (
        {"gather_sap": "Nhựa", "gather_flower": "Hoa", "gather_fruit": "Quả", "gather_crop": "Cây",
         "gather_shell": "Vỏ sò", "gather_coral": "San hô", "gather_coral_branch": "San hô",
         "gather_mushroom": "Nấm", "gather_weed": "Cỏ", "stamina": "⚡"}
        if norm_loc == "vi"
        else {"stamina": "⚡"}
    )
    eff_charm_gap = (max(5, round(charm_px * 0.40)) if charm_px > 0 else 0) if charm_gap is None else charm_gap
    eff_dot_gap = (max(16, round(charm_px * 1.32)) if charm_px > 0 else 0) if dot_gap is None else dot_gap
    gem_px = max(7, round(charm_px * 0.80)) if charm_px > 0 else 0
    eff_gem_gap = (max(2, round(gem_px * 0.26)) if gem_px > 0 else 0) if gem_gap is None else gem_gap
    eff_tier_gap = (max(5, round(gem_px * 0.52)) if gem_px > 0 else 0) if tier_gap is None else tier_gap
    eff_total_tier_gap = (max(6, round(gem_px * 0.65)) if gem_px > 0 else 0) if total_tier_gap is None else total_tier_gap
    eff_icon_text_gap = max(5, gap) if icon_text_gap is None else icon_text_gap
    width = 0
    planned = []
    for row in rows:
        row_keys = {k for k, *_ in row}
        is_fauna_row = bool(row_keys and row_keys <= {"fish", "shellfish", "insect"})
        is_gather_row = bool(row_keys and all(k.startswith("gather_") or k.endswith("_harvest") for k in row_keys))
        row_omit_icons = (row2_compact and is_fauna_row) or (row3_compact and is_gather_row)
        if fauna_gap is not None and is_fauna_row:
            item_gap = fauna_gap
        elif gather_gap is not None and is_gather_row:
            item_gap = gather_gap
        else:
            item_gap = gap
        available = budget - item_gap * (len(row) - 1)
        if available <= 2 * padding * len(row):
            return None
        cells = []
        for key, label, icon, value in row:
            if compact:
                label = short.get(key, label)
            content = f"{label} {value}".strip()
            plain_content = _plain_fauna_display(content)
            natural = _stable_text_width(plain_content, measure)
            use_system_charms = False
            use_fauna_gems = False
            if key in {"clock", "playtime"}:
                sample = "0" * max(2, len(value.partition(":")[0])) + ":00:00"
                natural = max(natural, measure(f"{label} {sample}".strip()))
            elif key == "system":
                segs = _parse_system_segments(content) if (not compact and charm_px > 0) else []
                if segs:
                    if row1_compact:
                        charmed_w = _system_segments_width(segs, measure, 0, 0, eff_dot_gap) + 4
                    else:
                        charmed_w = _system_segments_width(segs, measure, charm_px, eff_charm_gap, eff_dot_gap) + 4
                    if charmed_w + 2 * padding <= available:
                        natural = charmed_w
                        use_system_charms = True
                    else:
                        natural = _stable_text_width(content, measure) + 2
                else:
                    natural = _stable_text_width(content, measure) + 2
            elif key in {"fish", "shellfish", "insect"} and "\x1f" in content and not compact and gem_px > 0:
                gem_w = _fauna_display_width(
                    content, measure, gem_px, eff_gem_gap, eff_tier_gap,
                    total_tier_gap=eff_total_tier_gap,
                ) + 2
                natural = max(gem_w, _stable_text_width(_parse_fauna_display(content)[0], measure))
                use_fauna_gems = True
            if icon and not row_omit_icons:
                if not compact and sprite_px > 0:
                    icon_width = sprite_px + eff_icon_text_gap
                else:
                    icon_width = measure_icon(icon) + max(2, gap - 1)
            else:
                icon = ""
                icon_width = 0
            cells.append((key, content, icon, natural + 2 * padding, icon_width, use_system_charms, use_fauna_gems))

        has_row_icons = any(cell[4] > 0 for cell in cells)
        show_icons = not compact and not row_omit_icons and sum(cell[3] + cell[4] for cell in cells) <= available
        if require_icons and has_row_icons and not show_icons:
            return None
        slots = [cell[3] + (cell[4] if show_icons else 0) for cell in cells]
        remaining = available
        for index, pos in enumerate(sorted(range(len(row)), key=slots.__getitem__)):
            slots[pos] = min(slots[pos], remaining // (len(row) - index))
            remaining -= slots[pos]

        items = []
        row_height = 0
        for (key, content, icon, _, icon_width, use_system_charms, use_fauna_gems), slot in zip(cells, slots):
            if not show_icons:
                icon, icon_width = "", 0
            inner = slot - 2 * padding - icon_width
            if not content:
                return None
            if use_system_charms and inner >= _system_segments_width(
                _parse_system_segments(content),
                measure,
                0 if row1_compact else charm_px,
                0 if row1_compact else eff_charm_gap,
                eff_dot_gap,
            ):
                lines = [content]
            elif use_fauna_gems and inner >= _fauna_display_width(
                content, measure, gem_px, eff_gem_gap, eff_tier_gap,
                total_tier_gap=eff_total_tier_gap,
            ):
                lines = [content]
            else:
                plain = _plain_fauna_display(content)
                lines = [plain]
                if measure(plain) > inner:
                    if any(measure(word) > inner for word in plain.split()):
                        return None
                    lines = _wrap_status_text(plain, inner, measure)
            eff_icon_h = max(icon_height, sprite_px) if (icon and sprite_px > 0) else (
                icon_height if icon else (charm_px if (use_system_charms and not row1_compact) else 0)
            )
            row_height = max(row_height, line_height * len(lines), eff_icon_h)
            items.append((key, "\n".join(lines), icon, slot, icon_width))
        row_height += 2 * py
        height += row_height
        if height > lane.height:
            return None
        width = max(width, budget - remaining)
        planned.append((items, row_height))
    return width + 2 * op, height, planned


class _CatchResultRetention:
    """Keep the newest recognized result, optionally expiring after it disappears."""

    def __init__(self, hold_ms: int | None, *, clock: Callable[[], float] | None = None) -> None:
        if hold_ms is not None and hold_ms < 0:
            raise ValueError("catch_hold_ms must be non-negative")
        self.hold_ms = hold_ms
        self._clock = clock or time.monotonic
        self._event = None
        self._event_timestamp: float | None = None
        self._hold_started_at: float | None = None

    def record(self, event, *, force: bool = False) -> bool:
        """Store only a strictly newer recognized event (or any event when ``force=True`` for FIFO replay)."""
        if event is None or (not isinstance(event, ActivityEvent) and event.observation_status != "recognized"):
            return False
        timestamp = _event_timestamp(event.occurred_at if isinstance(event, ActivityEvent) else event.captured_at)
        if not force and self._event_timestamp is not None:
            if timestamp is None or timestamp < self._event_timestamp or (
                timestamp == self._event_timestamp and not isinstance(event, ActivityEvent)
            ):
                return False
        self._event = event
        self._event_timestamp = timestamp
        self._hold_started_at = None
        return True

    def start_hold(self) -> None:
        if self._event is not None and self._hold_started_at is None:
            self._hold_started_at = self._clock()

    def current(self):
        """Return ``(event, within_hold)`` and expire the event at the deadline."""
        if self._event is None:
            return None, False
        if self._hold_started_at is None:
            return self._event, False
        if self.hold_ms is not None and self._clock() - self._hold_started_at >= self.hold_ms / 1000:
            return None, False
        return self._event, True

    def reset(self) -> None:
        self._event = None
        self._event_timestamp = None
        self._hold_started_at = None


class DesktopOverlay:
    """A topmost, non-interactive Tk overlay driven by a ``FishingObserver``.

    Tkinter is imported only when this class is instantiated so pure observer
    and renderer users do not need a display. On Windows, the top-level
    wrapper is styled for click-through and shown without activation.
    """

    _POLL_MS = 75
    _BACKGROUND_SLEEP_MS = 1000
    _MENU_IDLE_POLL_MS = 500
    _ACTIVITY_HIDE_ANIM_S = 0.24
    _ACTIVITY_SHOW_ANIM_S = 0.10
    _ACTIVITY_UPDATE_ANIM_S = 0.10
    _ACTIVITY_SHOW_SLIDE_PX = 10
    _ACTIVITY_UPDATE_SLIDE_PX = 6
    _ACTIVITY_HIDE_SLIDE_PX = 12
    _STATUS_SLIDE_ANIM_S = 0.13
    _STATUS_FADE_ANIM_S = 0.14
    _ROW3_MOTION_ANIM_S = 0.25
    _ROW3_ANIM_TICK_MS = 28
    _ANIM_TICK_MS = 16
    _STATUS_CLOCK_TICK_MS = 200
    _DEFAULT_ACTIVITY_IDLE_HIDE_SECONDS = 4.0
    _UID_RESCAN_AFTER_NON_GAMEPLAY_S = 15.0
    _POST_MENU_BANNER_GRACE_SECONDS = 3.0
    _ORDERS_ALT_GRACE_SECONDS = 0.22
    _ORDERS_EXPANDED_HOVER_PAD_PX = 12
    _FARM_DOCK_MENU_COLLAPSE_MS = 7000
    _FARM_DOCK_HINT_SECONDS = 7.0
    _DEFAULT_CATCH_HOLD_MS = None
    _DEFAULT_FRAME_SIZE = (1280, 720)
    _PANEL_WIDTH = DEFAULT_PANEL_WIDTH
    _PANEL_HEIGHT = DEFAULT_PANEL_HEIGHT

    def __init__(
        self,
        observer,
        *,
        window_handle: int | None = None,
        refresh_ms: int = _POLL_MS,
        catch_hold_ms: int | None = _DEFAULT_CATCH_HOLD_MS,
        activity_idle_hide_seconds: float | None = _DEFAULT_ACTIVITY_IDLE_HIDE_SECONDS,
        clock: Callable[[], float] | None = None,
        root=None,
        catch_panel_adapter=None,
        catch_panel_recognizer=None,
        activity_banner_recognizer: ActivityBannerRecognizer | None = None,
        current_fish_adapter=None,
        persist_session: bool = False,
        target_validator: ForegroundTargetValidator | None = None,
        settings_path: str | Path | None = DEFAULT_SETTINGS_PATH,
        status_settings_path: str | Path | None = DEFAULT_STATUS_BAR_SETTINGS_PATH,
        history: OverlayHistory | None = None,
        asset_root: Path | None = None,
        gameplay_gate: GameplaySurfaceGate | None = None,
        hud_metrics_adapter=None,
        gameta_refresh: GametaRefreshManager | None = None,
        stamina_profile: StaminaServerProfile | None = None,
        telemetry_provider=None,
        uid_adapter: LiveUidAdapter | None = None,
        profile_store: ProfileStore | None = None,
        order_manager: OrderManager | None = None,
        orders_path: str | Path | None = None,
        max_concurrent_banners: int = 1,
        banner_drain_interval_s: float = 0.0,
    ) -> None:
        if refresh_ms < 50:
            raise ValueError("refresh_ms must be at least 50 milliseconds")
        if catch_hold_ms is not None and catch_hold_ms < 0:
            raise ValueError("catch_hold_ms must be non-negative")
        if sys.platform == "win32":
            enable_physical_window_coordinates()
        try:
            if root is None:
                import tkinter as tk

                root = tk.Tk()
        except Exception as exc:
            raise OverlayUnavailable(f"Tkinter overlay unavailable: {exc}") from exc
        self.observer = observer
        self.window_handle = window_handle
        self.refresh_ms = refresh_ms
        self.catch_hold_ms = catch_hold_ms
        self.activity_idle_hide_seconds = activity_idle_hide_seconds
        self._activity_idle_explicit_override = (
            activity_idle_hide_seconds != self._DEFAULT_ACTIVITY_IDLE_HIDE_SECONDS
        )
        self._last_banner_at: float | None = None
        self._activity_idle_hidden = False
        self._activity_anim: dict[str, Any] | None = None
        self._activity_anim_after_id = None
        self._activity_layered_surface = Win32LayeredSurface()
        self._activity_layered_image = None
        self._activity_layered_pad = 0
        self._activity_layered_key: object = None
        self._activity_per_pixel_active = False
        self._activity_event_seq = 0
        self._activity_consumed_seq = 0
        self._activity_shown_seq = 0
        self._activity_last_rendered_seq = 0
        self._activity_current_alpha = 0.0
        self._activity_current_dx = 0
        self._activity_recover_from: tuple[float, int] | None = None
        self._status_anim_bottom_y: float | None = None
        self._status_slide_anim: dict[str, Any] | None = None
        self._status_slide_after_id = None
        self._status_fade_anim: dict[str, Any] | None = None
        self._status_fade_after_id = None
        self._status_layered_surface = Win32LayeredSurface()
        self._status_layered_image = None
        self._status_layered_key: object = None
        self._status_per_pixel_active = False
        self._farm_timer_controller = FarmTimerController()
        self._farm_timer_layered_surface = Win32LayeredSurface()
        self._farm_timer_layered_image = None
        self._farm_timer_layered_key: object = None
        self._farm_timer_native_hwnd: int | None = None
        self._farm_timer_native_rect: tuple[int, int, int, int] | None = None
        self._farm_timer_visible = False
        self._farm_timer_per_pixel_active = False
        self._farm_timer_hit_rects: dict[str, tuple[int, int, int, int]] = {}
        self._farm_timer_last_tick_sec: int | None = None
        self._speed_menu_open: bool = False
        self._goal_menu_open: bool = False
        self._farm_timer_menu_after_id = None
        self._farm_timer_alt_clickthrough_state: bool | None = None
        self._farm_timer_hint_after_id = None
        self._farm_timer_hint_requested = False
        self._farm_timer_hint_seen_session = False
        self._farm_timer_hint_checked_init = False
        self._farm_timer_hint_visible = False
        self._farm_timer_hint_until = 0.0
        self._farm_timer_hint_layered_surface = Win32LayeredSurface()
        self._farm_timer_hint_layered_image = None
        self._farm_timer_hint_layered_key: object = None
        self._farm_timer_hint_native_hwnd: int | None = None
        self._farm_timer_hint_native_rect: tuple[int, int, int, int] | None = None
        self._watermark_layered_surface = Win32LayeredSurface()
        self._watermark_layered_image = None
        self._watermark_layered_key: object = None
        self._watermark_native_hwnd: int | None = None
        self._watermark_native_rect: tuple[int, int, int, int] | None = None
        self._watermark_visible = False
        self._watermark_per_pixel_active = False
        self._uid_mask_layered_surface = Win32LayeredSurface()
        self._uid_mask_layered_image = None
        self._uid_mask_layered_key: object = None
        self._uid_mask_native_hwnd: int | None = None
        self._uid_mask_native_rect: tuple[int, int, int, int] | None = None
        self._uid_mask_visible = False
        self._uid_mask_per_pixel_active = False
        self._orders_controller = OrdersOverlayController()
        self._orders_layered_surface = Win32LayeredSurface()
        self._orders_layered_image = None
        self._orders_layered_key: object = None
        self._orders_native_hwnd: int | None = None
        self._orders_native_rect: tuple[int, int, int, int] | None = None
        self._orders_visible = False
        self._orders_per_pixel_active = False
        self._orders_alt_clickthrough_state: bool | None = None
        self._orders_alt_last_true_mono: float = -999.0
        self._orders_last_hover_pos: tuple[int, int] | None = None
        self._orders_hover_anchor: tuple[str, int, int] | None = None
        self._orders_header_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._orders_button_rects: dict[str, tuple[int, int, int, int]] = {}
        self._orders_last_tick_sec: int | None = None
        self._orders_committed_state: tuple[Any, ...] | None = None
        self._orders_confirm_after_id = None
        self._orders_leave_after_id = None
        self._orders_fade_anim: dict[str, Any] | None = None
        self._orders_fade_after_id = None
        self._orders_current_alpha: float = 0.0
        self._pending_orders_events: list[tuple[str, int, int, int, int]] = []
        self._last_orders_file_stamp: tuple[int, int] | None = None
        self._checklist_store: DailyChecklistStore | None = None
        self._checklist_layered_surface = Win32LayeredSurface()
        self._checklist_layered_image = None
        self._checklist_layered_key: object = None
        self._checklist_native_hwnd: int | None = None
        self._checklist_native_rect: tuple[int, int, int, int] | None = None
        self._checklist_visible = False
        self._checklist_per_pixel_active = False
        self._checklist_alt_clickthrough_state: bool | None = None
        self._checklist_alt_hover = False
        self._checklist_hovered_item: str | None = None
        self._checklist_hovered_peek = False
        self._checklist_dragging = False
        self._checklist_drag_pending = False
        self._checklist_drag_origin: tuple[int, int] | None = None
        self._checklist_drag_win_origin: tuple[int, int] | None = None
        self._checklist_drag_preview_pos: tuple[int, int] | None = None
        self._checklist_pressed_item: str | None = None
        self._checklist_pressed_peek: bool = False
        self._checklist_pressed_pos: tuple[int, int] | None = None
        self._checklist_header_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._checklist_item_rects: dict[str, tuple[int, int, int, int]] = {}
        self._checklist_peek_rect: tuple[int, int, int, int] | None = None
        self._checklist_last_period_key: str | None = None
        self._checklist_reveal_started_mono: float | None = None
        self._checklist_peek_period_key: str | None = None
        self._checklist_committed_state: tuple[Any, ...] | None = None
        self._checklist_fade_anim: dict[str, Any] | None = None
        self._checklist_fade_after_id = None
        self._checklist_current_alpha: float = 0.0
        self._checklist_idle_active_val: int = 0
        self._checklist_last_activity_at: float | None = None
        self._checklist_idle_hidden: bool = False
        self._shared_hud_last_activity_at: float | None = None
        self._pending_checklist_events: list[tuple[str, int, int, int, int]] = []
        self._alt_lbtn_was_down: bool = False
        self._alt_lbtn_target: str | None = None
        self._orders_down_handled: bool = False
        self._orders_up_handled: bool = False
        self._checklist_down_handled: bool = False
        self._checklist_up_handled: bool = False
        self._pending_fg_hide = False
        self._pending_fg_return = False
        self._pending_display_change = False
        self._pending_farm_clicks: list[tuple[int, int]] = []
        self._pending_status_wake = False
        self._win32_pump_after_id = None
        self._status_current_alpha = 0.0
        self._status_clock_after_id = None
        self._last_status_tick_key: tuple[int | None, str | None] | None = None
        self.root = root
        self._stopped = False
        self._native_hwnd: int | None = None
        self._visible = self._status_visible = False
        self._card_available = False
        self._validated_target: WindowIdentity | None = None
        self._last_frame_size = self._DEFAULT_FRAME_SIZE
        self.catch_panel_adapter = catch_panel_adapter
        self.catch_panel_recognizer = catch_panel_recognizer
        self.activity_banner_recognizer = activity_banner_recognizer
        self.current_fish_adapter = current_fish_adapter
        self.persist_session = persist_session
        self.target_validator = target_validator
        self._settings_store = OverlaySettingsStore(settings_path) if settings_path is not None else None
        self.settings = (self._settings_store.load() if self._settings_store is not None else OverlaySettings())
        self._status_settings_store = StatusBarSettingsStore(status_settings_path) if status_settings_path is not None else None
        self.status_settings = (self._status_settings_store.load() if self._status_settings_store is not None
                                else default_status_bar_settings())
        if order_manager is not None:
            self._order_manager: OrderManager | None = order_manager
        else:
            if orders_path is not None:
                resolved_orders_path = Path(orders_path)
            elif self._status_settings_store is not None:
                resolved_orders_path = self._status_settings_store.path.parent / "orders.json"
            elif self._settings_store is not None:
                resolved_orders_path = self._settings_store.path.parent / "orders.json"
            else:
                resolved_orders_path = default_orders_path()
            try:
                self._order_manager = OrderManager(path=resolved_orders_path)
            except Exception:
                _LOG.exception("Orders manager init failed; running without orders overlay")
                self._order_manager = None
        self._record_orders_file_stamp()
        if self._settings_store is not None and self._settings_store.path.is_file():
            self.status_settings = replace(
                self.status_settings,
                locale=self.settings.language,
                language=self.settings.language,
                game_language=self.settings.game_language,
                exclude_from_capture=self.settings.exclude_from_capture,
                streamer_mode=self.settings.streamer_mode,
            )
        self._detected_game_language: str | None = None
        self._detected_game_language_source: str | None = None
        self._hotkey_overlay_hidden: bool = False
        self._chime_played_order_ids: set[str] = set()
        self._hud_lang_last_probe_mono: float = -999.0
        self._hud_lang_reprobe_needed: bool = True
        self._hud_lang_probe_attempts: int = 0
        self._sampled_hud_lang: tuple[str, tuple[str, ...]] | None = None
        self._sync_recognizer_game_language()
        self._session_id: int | None = None
        self.stamina_profile = stamina_profile
        self._fauna_price_cache: dict[str, int | None] = {}
        self._ledger = ActivityLedger(
            datetime.now(timezone.utc),
            stamina_profile=stamina_profile,
            price_lookup=self._lookup_fauna_sell_value,
        )
        self._clock = clock or time.monotonic
        self._local_clock = LocalClock(self._clock)
        self._history = history
        self._asset_root = asset_root
        self._icon_cache: dict[tuple[str, int], Any] = {}
        self._activity_bg_image = None
        self._status_bg_images: dict[str, Any] = {}
        init_locale = self._active_app_language()
        private_family, _ = register_private_font(
            self._asset_root, locale=init_locale, data_dir=self._resolve_data_dir(),
        )
        self._ui_font_family = resolve_tk_font_family(self.root, private_family, fallback="Segoe UI")
        self.gameplay_gate = gameplay_gate
        self.hud_metrics_adapter = hud_metrics_adapter
        self.gameta_refresh = gameta_refresh
        self.telemetry_provider = telemetry_provider
        self.uid_adapter = uid_adapter
        self.profile_store = profile_store
        self._active_uid: str | None = None
        self._active_player_name: str | None = None
        self._last_uid_process_pid: int | None = None
        self._non_gameplay_since: float | None = None
        self._uid_absent_non_gameplay_frames: int = 0
        self._sampled_uid_obs = None
        self._sampled_player_name: str | None = None
        self._background_uid_rescan_pending: bool = False
        self._last_background_uid_probe_mono: float = -999.0
        self._pending_bg_uid = None
        self._hud_metrics = None
        self._capture_server_day = None
        self._farm_toolbar_visible = False
        self._status_dock_tier = STATUS_DOCK_DEFAULT
        self._status_dock_tier_tracker = StatusDockTierTracker(
            confirm_frames=1,
            confirm_drop_frames=2,
            chat_confirm_frames=1,
            chat_drop_frames=1,
            farm_confirm_frames=1,
            farm_drop_frames=1,
        )
        self._last_fast_dock_monotonic: float | None = None
        self._status_applied_region: tuple[int, int, int] | None = None
        self._gameplay_active = gameplay_gate is None
        self._last_gameplay_reason: str | None = None
        self._last_tool_kind = "unknown"
        self._last_logged_gate_state: tuple[bool, str, str] | None = None
        self._event_visual = (None, None)
        self._process = None
        self._process_session = None
        self._status_session_id: str | None = None
        self._status_session_started_monotonic: float | None = None
        self._next_discovery = 0.0
        self._lifetime = history.event_count() if history and history.path != ":memory:" else None
        self._last_view = None
        self._published_snapshot = None
        self._focus_cutoff = None
        self._activity_updated_at: float | None = None
        self._notification_gate = StatusNotificationGate()
        self._active_panel_key: tuple | None = None
        self._catch_retention = _CatchResultRetention(catch_hold_ms, clock=clock)
        self._gather_queue = BannerStackQueueTracker(clear_frames_required=3, min_clear_seconds=0.40)
        self._fauna_queue = BannerStackQueueTracker(
            clear_frames_required=4,
            min_clear_seconds=0.80,
            saturated_coalesce_seconds=0.80,
        )
        self._gather_burst = GatherBurstTracker(window_seconds=2.5)
        self._max_concurrent_banners = max(1, int(max_concurrent_banners))
        self._banner_drain_interval_s = max(0.0, float(banner_drain_interval_s))
        self._render_queue = ActivityRenderQueue(
            burst_tracker=self._gather_burst,
            max_concurrent_banners=self._max_concurrent_banners,
            min_slot_duration_s=self._banner_drain_interval_s,
        )
        self._last_reconciled_ledger_version = None
        self._pending_render_rollback = None
        self._last_slot_commit: dict[str, tuple[ActivityEvent, float, int | None]] = {}
        self._deferred_retry_queue = DeferredBannerRetryQueue(
            max_entries=64, ttl_seconds=8.0, max_bytes=3 * 1024 * 1024,
        )
        self._accepted_slot_epochs: dict[str, tuple[int | None, str, float]] = {}
        self._recent_accepted_ring: deque[tuple[str, int | None, float, str | None, str, int | None]] = deque(maxlen=32)
        self._last_sample_backlog_pressure: bool = False
        self._last_backlog_hud_obs_at: float = -999.0
        self._menu_closed_pending_grace = False
        self._post_menu_banner_grace_until = 0.0
        self._post_menu_grace_logged = False
        self._row3_last_gather_snapshot: tuple[tuple[str, int], ...] | None = None
        self._row3_last_activity_at: float | None = None
        self._row3_auto_hide_active_val: int = 0
        self._row3_auto_hidden: bool = False
        self._row3_anim: dict[str, Any] | None = None
        self._row3_anim_after_id: Any = None
        self._row3_anim_progress: float = 1.0
        self._row3_target_progress: float = 1.0
        self._row3_motion_initialized: bool = False
        self._status_row3_last_alpha: float = 1.0
        self._status_idle_last_counts_snapshot: tuple[tuple[str, int], ...] | None = None
        self._status_idle_last_activity_at: float | None = None
        self._status_idle_auto_hide_active_val: int = 0
        self._status_idle_collapsed: bool = False
        self._canvas = self._build_canvas()
        self._executor = None
        self._pending = None
        self._next_poll = 0.0
        self._next_settings_check = 0.0
        self._last_settings_stamp = {}
        for _store in (self._settings_store, self._status_settings_store):
            if _store is not None:
                _sig = settings_file_signature(_store.path)
                if _sig is not None:
                    self._last_settings_stamp[_store.path] = _sig
        self._last_state = None
        if sys.platform == "win32":
            self.root.update_idletasks()
            user32 = _private_win32_dll("user32")
            user32.GetForegroundWindow.argtypes = ()
            user32.GetForegroundWindow.restype = wintypes.HWND
            _LOG.info("initial hidden wrappers card=%s bar=%s foreground=%s", self.root.wm_frame(),
                      self.status_root.wm_frame(), hex(int(user32.GetForegroundWindow() or 0)))
        self._status_settings_changed(self.status_settings)
        self._settings_changed(self.settings)

    def _build_canvas(self):
        self._theme_tokens = resolve_theme(getattr(self.settings, "theme", "system"))
        self.root.withdraw()
        self.root.title(_WINDOW_TITLE)
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        if sys.platform != "win32":
            self.root.attributes("-topmost", True)
        import tkinter as tk

        canvas = tk.Canvas(
            self.root,
            width=self.settings.width,
            height=self.settings.height,
            background=self._theme_tokens.surface,
            highlightthickness=1,
            highlightbackground=self._theme_tokens.accent,
            borderwidth=0,
        )
        canvas.pack(fill="both", expand=True)
        self.status_root = tk.Toplevel(self.root)
        self.status_root.withdraw()
        self.root.protocol("WM_DELETE_WINDOW", self.stop)
        self.status_root.protocol("WM_DELETE_WINDOW", self.stop)
        self.status_root.title("Petit Planet Status Bar")
        self.status_root.overrideredirect(True)
        self.status_root.resizable(False, False)
        if sys.platform != "win32":
            self.status_root.attributes("-topmost", True)
        self._status_canvas = tk.Canvas(
            self.status_root,
            width=1,
            height=1,
            background=self._theme_tokens.surface,
            highlightthickness=1,
            highlightbackground=self._theme_tokens.accent,
            borderwidth=0,
        )
        self._status_canvas.pack(fill="both", expand=True)
        self._farm_timer_root = None
        self._farm_timer_canvas = None
        self._farm_timer_hint_root = None
        self._farm_timer_hint_canvas = None
        self._watermark_root = tk.Toplevel(self.root)
        self._watermark_root.withdraw()
        self._watermark_root.protocol("WM_DELETE_WINDOW", self.stop)
        self._watermark_root.title("Petit Planet Watermark")
        self._watermark_root.overrideredirect(True)
        self._watermark_root.resizable(False, False)
        if sys.platform != "win32":
            self._watermark_root.attributes("-topmost", True)
        self._uid_mask_root = tk.Toplevel(self.root)
        self._uid_mask_root.withdraw()
        self._uid_mask_root.protocol("WM_DELETE_WINDOW", self.stop)
        self._uid_mask_root.title("Petit Planet UID Mask")
        self._uid_mask_root.overrideredirect(True)
        self._uid_mask_root.resizable(False, False)
        if sys.platform != "win32":
            self._uid_mask_root.attributes("-topmost", True)
        self._orders_root = tk.Toplevel(self.root)
        self._orders_root.withdraw()
        self._orders_root.protocol("WM_DELETE_WINDOW", self.stop)
        self._orders_root.title("Petit Planet Orders")
        self._orders_root.overrideredirect(True)
        self._orders_root.resizable(False, False)
        if sys.platform != "win32":
            self._orders_root.attributes("-topmost", True)
        self._checklist_root = tk.Toplevel(self.root)
        self._checklist_root.withdraw()
        self._checklist_root.protocol("WM_DELETE_WINDOW", self.stop)
        self._checklist_root.title("Petit Planet Daily Checklist")
        self._checklist_root.overrideredirect(True)
        self._checklist_root.resizable(False, False)
        if sys.platform != "win32":
            self._checklist_root.attributes("-topmost", True)
        else:
            try:
                _u32 = _private_win32_dll("user32")
                _u32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
                _u32.GetWindowLongW.restype = wintypes.LONG
                _u32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
                _u32.SetWindowLongW.restype = wintypes.LONG
                for _ov_w in (
                    self.root,
                    self.status_root,
                    self._watermark_root,
                    self._uid_mask_root,
                    self._orders_root,
                    self._checklist_root,
                ):
                    try:
                        _ov_w.update_idletasks()
                        _fh = int(_ov_w.wm_frame(), 0)
                        if _fh > 0:
                            _cex = int(_u32.GetWindowLongW(wintypes.HWND(_fh), _GWL_EXSTYLE))
                            _nex = (_cex & ~_EX_APPWINDOW) | _EX_TOOLWINDOW
                            if _nex != _cex:
                                _u32.SetWindowLongW(wintypes.HWND(_fh), _GWL_EXSTYLE, _nex)
                    except Exception:
                        pass
            except Exception:
                pass
        self._checklist_canvas = tk.Canvas(
            self._checklist_root,
            width=1,
            height=1,
            background=self._theme_tokens.surface,
            highlightthickness=0,
            borderwidth=0,
        )
        self._checklist_canvas.pack(fill="both", expand=True)
        self._orders_canvas = tk.Canvas(
            self._orders_root,
            width=1,
            height=1,
            background=self._theme_tokens.surface,
            highlightthickness=0,
            borderwidth=0,
        )
        self._orders_canvas.pack(fill="both", expand=True)
        self._orders_canvas.bind(
            "<Motion>",
            lambda ev: (
                None
                if (sys.platform == "win32" and getattr(self, "_orders_per_pixel_active", False))
                else self._handle_orders_event(
                    "move",
                    int(getattr(ev, "x", 0)),
                    int(getattr(ev, "y", 0)),
                    int(getattr(ev, "x_root", 0)),
                    int(getattr(ev, "y_root", 0)),
                    alt_down=_tk_alt_is_down(ev),
                )
            ),
        )
        self._orders_canvas.bind(
            "<Leave>",
            lambda ev: (
                None
                if (sys.platform == "win32" and getattr(self, "_orders_per_pixel_active", False))
                else self._handle_orders_event("leave", 0, 0, 0, 0, alt_down=_tk_alt_is_down(ev))
            ),
        )
        self._orders_canvas.bind(
            "<ButtonPress-1>",
            lambda ev: (
                None
                if (sys.platform == "win32" and getattr(self, "_orders_per_pixel_active", False))
                else self._handle_orders_event(
                    "down",
                    int(getattr(ev, "x", 0)),
                    int(getattr(ev, "y", 0)),
                    int(getattr(ev, "x_root", 0)),
                    int(getattr(ev, "y_root", 0)),
                    alt_down=_tk_alt_is_down(ev),
                )
            ),
        )
        self._orders_canvas.bind(
            "<ButtonRelease-1>",
            lambda ev: (
                None
                if (sys.platform == "win32" and getattr(self, "_orders_per_pixel_active", False))
                else self._handle_orders_event(
                    "up",
                    int(getattr(ev, "x", 0)),
                    int(getattr(ev, "y", 0)),
                    int(getattr(ev, "x_root", 0)),
                    int(getattr(ev, "y_root", 0)),
                    alt_down=_tk_alt_is_down(ev),
                )
            ),
        )
        return canvas

    def _show(self) -> None:
        if getattr(self, "_stopped", False):
            return
        if getattr(self, "gameplay_gate", None) is not None:
            if self._scene_expired():
                self._suppress_scene(draw=True)
                return
            if getattr(self, "_published_snapshot", None) is None:
                return
        validator = getattr(self, "target_validator", None)
        if validator and (self._validated_target is None or validator.validate() != self._validated_target):
            self._hide()
            self._reset_capture()
            return
        last = getattr(self, "_last_view", None)
        precision_farming_mode = self._is_precision_farming_mode(last[0] if (last is not None and last[0] is not None) else None)
        if precision_farming_mode and getattr(self, "_visible", False):
            self._hide_activity()
        card_space = last is None or bool(last[0].panel.width and last[0].panel.height)
        card_idle_hidden = bool(getattr(self, "_activity_idle_hidden", False))
        card_hiding = bool(
            isinstance(getattr(self, "_activity_anim", None), dict)
            and self._activity_anim.get("mode") == "hide"
        )
        if (self._effective_activity_enabled() and card_space
                and getattr(self, "_card_available", False)
                and not precision_farming_mode
                and not card_idle_hidden and not card_hiding):
            if getattr(self, "_last_banner_at", None) is None:
                self._last_banner_at = self._now_monotonic()
            target_opacity = float(getattr(self, "settings", OverlaySettings()).opacity)
            event_seq = int(getattr(self, "_activity_event_seq", 0))
            shown_seq = int(getattr(self, "_activity_shown_seq", 0))
            recover_from = getattr(self, "_activity_recover_from", None)
            self._activity_recover_from = None
            has_layered = getattr(self, "_activity_layered_image", None) is not None
            if not self._visible:
                _LOG.info("show target=%s", self._target_handle() if hasattr(self, "_validated_target") else None)
                if sys.platform == "win32":
                    user32 = _private_win32_dll("user32")
                    use_per_pixel = has_layered
                    card_rect = getattr(self, "_card_native_rect", None)
                    scale = float(getattr(self, "_card_scale", 1.0))
                    offset_px = max(4, round(self._ACTIVITY_SHOW_SLIDE_PX * scale))
                    start_alpha = (
                        target_opacity
                        if self._hud_transition_seconds(self._ACTIVITY_SHOW_ANIM_S) <= 0.0
                        else min(target_opacity, target_opacity * 0.55)
                    )
                    if use_per_pixel:
                        hwnd, _ = _show_windows_overlay(
                            self.root, user32, None, per_pixel_alpha=True, show_window=False,
                        )
                        _install_noactivate_wndproc(hwnd, user32, on_display_change=self._on_display_change)
                        _apply_display_affinity(
                            hwnd,
                            self._effective_hud_exclude(getattr(self, "settings", None)),
                            user32,
                        )
                        first_init = self._native_hwnd is None
                        if first_init:
                            self._native_hwnd = hwnd
                        self._activity_per_pixel_active = True
                        if card_rect is not None:
                            cx, cy, _cw, _ch = card_rect
                            self._commit_activity_surface(cx + offset_px, cy, start_alpha, upload=True)
                        hwnd, style = _reveal_windows_overlay(self.root, hwnd, user32)
                        if first_init:
                            _LOG.info("overlay_hwnd=0x%X exstyle=0x%08X", self._native_hwnd, style)
                    else:
                        hwnd, style = _show_windows_overlay(
                            self.root, user32, start_alpha, per_pixel_alpha=False, show_window=True,
                        )
                        _install_noactivate_wndproc(hwnd, user32, on_display_change=self._on_display_change)
                        _apply_display_affinity(
                            hwnd,
                            self._effective_hud_exclude(getattr(self, "settings", None)),
                            user32,
                        )
                        if self._native_hwnd is None:
                            self._native_hwnd = hwnd
                            _LOG.info("overlay_hwnd=0x%X exstyle=0x%08X", self._native_hwnd, style)
                        self._activity_per_pixel_active = False
                        if card_rect is not None:
                            cx, cy, cw, ch = card_rect
                            self.root.geometry(f"{cw}x{ch}+{cx + offset_px}+{cy}")
                            _apply_native_window_bounds(self._native_hwnd, cx + offset_px, cy, cw, ch)
                            apply_rounded_window_region(
                                self._native_hwnd, cw, ch,
                                getattr(self, "_card_round_radius", min(ch // 2, 20)),
                            )
                    self._visible = True
                    self._activity_shown_seq = event_seq
                    self._start_activity_show_anim(target_opacity, start_alpha=start_alpha)
                elif not self.root.winfo_ismapped():
                    self.root.deiconify()
                    self._visible = True
                    self._activity_shown_seq = event_seq
                else:
                    self._visible = True
                    self._activity_shown_seq = event_seq
            elif recover_from is not None:
                start_alpha, start_dx = recover_from
                self._activity_shown_seq = event_seq
                if sys.platform == "win32" and getattr(self, "_activity_per_pixel_active", False) and has_layered:
                    card_rect = getattr(self, "_card_native_rect", None)
                    if card_rect is not None:
                        self._commit_activity_surface(card_rect[0] + start_dx, card_rect[1], start_alpha, upload=True)
                self._start_activity_show_anim(
                    target_opacity,
                    start_alpha=start_alpha,
                    start_offset_px=start_dx,
                )
            elif event_seq != shown_seq:
                self._activity_shown_seq = event_seq
                card_rect = getattr(self, "_card_native_rect", None)
                cur_anim = getattr(self, "_activity_anim", None)
                if isinstance(cur_anim, dict) and cur_anim.get("mode") == "show":
                    if card_rect is not None:
                        cur_anim["base_rect"] = card_rect
                        cur_anim["target_alpha"] = target_opacity
                        cur_alpha = float(getattr(self, "_activity_current_alpha", 0.0))
                        cur_dx = int(getattr(self, "_activity_current_dx", 0))
                        self._commit_activity_surface(
                            card_rect[0] + cur_dx, card_rect[1], cur_alpha, upload=True,
                        )
                else:
                    if cur_anim is not None:
                        self._cancel_activity_anim()
                    if card_rect is not None:
                        self._commit_activity_surface(
                            card_rect[0], card_rect[1], target_opacity, upload=True,
                        )
            elif getattr(self, "_activity_anim", None) is None:
                card_rect = getattr(self, "_card_native_rect", None)
                if card_rect is not None:
                    self._commit_activity_surface(card_rect[0], card_rect[1], target_opacity, upload=True)
        elif self._visible and not card_hiding:
            self._cancel_activity_anim()
            self._withdraw(self.root, self._native_hwnd)
            self._visible = False
        bar_space = all(getattr(self, "_status_content_size", (0, 0)))
        if hasattr(self, "status_root") and getattr(self, "status_settings", OverlaySettings()).visible and bar_space:
            status_opacity = float(self.status_settings.opacity)
            has_status_layered = getattr(self, "_status_layered_image", None) is not None
            if not self._status_visible:
                self._cancel_status_fade_anim()
                if sys.platform == "win32":
                    user32 = _private_win32_dll("user32")
                    use_per_pixel = has_status_layered
                    status_rect = getattr(self, "_status_native_rect", None)
                    if use_per_pixel:
                        hwnd, _ = _show_windows_overlay(
                            self.status_root, user32, None, per_pixel_alpha=True, show_window=False,
                        )
                        _install_noactivate_wndproc(
                            hwnd,
                            user32,
                            on_display_change=self._on_display_change,
                            hit_test_client=self._status_bar_hit_test,
                            on_client_click=self._schedule_status_bar_wake_click,
                        )
                        _apply_display_affinity(
                            hwnd,
                            self._effective_hud_exclude(getattr(self, "status_settings", None)),
                            user32,
                        )
                        first_init = getattr(self, "_status_native_hwnd", None) is None
                        if first_init:
                            self._status_native_hwnd = hwnd
                        self._status_per_pixel_active = True
                        if status_rect is not None:
                            sx, sy, sw, sh = status_rect
                            self._status_anim_bottom_y = float(sy + sh)
                            self._commit_status_surface(sx, sy, 0.0, upload=True)
                        hwnd, style = _reveal_windows_overlay(self.status_root, hwnd, user32)
                        if first_init:
                            _LOG.info("status_bar_hwnd=0x%X exstyle=0x%08X", hwnd, style)
                    else:
                        hwnd, style = _show_windows_overlay(
                            self.status_root, user32, 0.0, per_pixel_alpha=False, show_window=True,
                        )
                        _install_noactivate_wndproc(hwnd, user32, on_display_change=self._on_display_change)
                        _apply_display_affinity(
                            hwnd,
                            self._effective_hud_exclude(getattr(self, "status_settings", None)),
                            user32,
                        )
                        if getattr(self, "_status_native_hwnd", None) is None:
                            self._status_native_hwnd = hwnd
                            _LOG.info("status_bar_hwnd=0x%X exstyle=0x%08X", hwnd, style)
                        self._status_per_pixel_active = False
                        if status_rect is not None:
                            sx, sy, sw, sh = status_rect
                            self._status_anim_bottom_y = float(sy + sh)
                            if getattr(self, "_status_geometry", None):
                                self.status_root.geometry(self._status_geometry)
                            _apply_native_window_bounds(self._status_native_hwnd, sx, sy, sw, sh)
                            radius = getattr(self, "_status_bar_radius", None) or min(sh // 2, 15)
                            apply_rounded_window_region(self._status_native_hwnd, sw, sh, radius)
                            self._status_applied_region = (sw, sh, radius)
                    self._status_visible = True
                    self._row3_motion_initialized = True
                    self._start_status_fade_anim(0.0, status_opacity, hide_on_complete=False)
                elif not self.status_root.winfo_ismapped():
                    self.status_root.deiconify()
                    self._status_visible = True
                    self._row3_motion_initialized = True
                else:
                    self._status_visible = True
                    self._row3_motion_initialized = True
            else:
                cur_fade = getattr(self, "_status_fade_anim", None)
                status_rect = getattr(self, "_status_native_rect", None)
                if isinstance(cur_fade, dict) and cur_fade.get("hide_on_complete"):
                    resume_alpha = max(0.0, min(status_opacity, float(getattr(self, "_status_current_alpha", 0.0))))
                    self._start_status_fade_anim(resume_alpha, status_opacity, hide_on_complete=False)
                elif isinstance(cur_fade, dict) and not cur_fade.get("hide_on_complete"):
                    if (sys.platform == "win32" and getattr(self, "_status_per_pixel_active", False)
                            and has_status_layered and status_rect is not None
                            and getattr(self, "_status_slide_anim", None) is None):
                        cur_a = max(0.0, min(status_opacity, float(getattr(self, "_status_current_alpha", 0.0))))
                        self._commit_status_surface(status_rect[0], status_rect[1], cur_a, upload=True)
                elif (sys.platform == "win32" and getattr(self, "_status_per_pixel_active", False)
                        and has_status_layered and status_rect is not None
                        and getattr(self, "_status_slide_anim", None) is None):
                    self._commit_status_surface(status_rect[0], status_rect[1], status_opacity, upload=True)
                elif not getattr(self, "_status_per_pixel_active", False):
                    _set_native_window_alpha(getattr(self, "_status_native_hwnd", None), status_opacity)
        elif getattr(self, "_status_visible", False):
            self._cancel_status_slide_anim()
            self._cancel_status_fade_anim()
            self._cancel_row3_anim()
            self._withdraw(self.status_root, getattr(self, "_status_native_hwnd", None))
            self._status_visible = False
            self._status_anim_bottom_y = None
            self._status_applied_region = None
            self._status_current_alpha = 0.0
            self._row3_motion_initialized = False
        self._sync_farm_timer_dock()
        self._sync_status_watermark()
        self._sync_uid_mask()
        self._sync_orders_overlay()
        self._sync_checklist_overlay()

    def _cancel_after(self, attr_name: str) -> None:
        after_id = getattr(self, attr_name, None)
        if after_id is not None:
            setattr(self, attr_name, None)
            root = getattr(self, "root", None)
            if root is not None and hasattr(root, "after_cancel"):
                try:
                    root.after_cancel(after_id)
                except Exception:
                    pass

    def _cancel_activity_anim(self) -> None:
        self._cancel_after("_activity_anim_after_id")
        self._activity_anim = None

    def _cancel_status_slide_anim(self) -> None:
        self._cancel_after("_status_slide_after_id")
        self._status_slide_anim = None

    def _cancel_status_fade_anim(self) -> None:
        self._cancel_after("_status_fade_after_id")
        self._status_fade_anim = None

    def _cancel_orders_fade_anim(self) -> None:
        self._cancel_after("_orders_fade_after_id")
        self._orders_fade_anim = None

    def _cancel_checklist_fade_anim(self) -> None:
        self._cancel_after("_checklist_fade_after_id")
        self._checklist_fade_anim = None

    def _cancel_row3_anim(self) -> None:
        self._cancel_after("_row3_anim_after_id")
        self._row3_anim = None

    def _overlay_fade_seconds(self) -> float:
        cfg = getattr(self, "status_settings", None) or getattr(self, "settings", None)
        ms = normalize_hud_transition_ms(
            getattr(cfg, "hud_transition_ms", DEFAULT_HUD_TRANSITION_MS)
            if cfg is not None else DEFAULT_HUD_TRANSITION_MS
        )
        return 0.0 if ms <= 0 else float(ms) / 1000.0

    def _gameplay_overlays_allowed(self) -> bool:
        if getattr(self, "_hotkey_overlay_hidden", False) or getattr(self, "_stopped", False):
            return False
        if not bool(getattr(self, "_gameplay_active", True)):
            return False
        if getattr(self, "_last_state", None) == "non_gameplay_surface":
            return False
        if getattr(self, "_focus_cutoff", None) is not None or bool(getattr(self, "_discard", False)):
            return False
        validator = getattr(self, "target_validator", None)
        if validator is not None and getattr(self, "_validated_target", None) is None:
            return False
        if self._scene_expired():
            return False
        return True

    def _hud_transition_seconds(self, default_s: float) -> float:
        """Scale a HUD animation duration cleanly from ``hud_transition_ms`` (0/150/250/400)."""
        cfg = getattr(self, "status_settings", None) or getattr(self, "settings", None)
        ms = normalize_hud_transition_ms(
            getattr(cfg, "hud_transition_ms", DEFAULT_HUD_TRANSITION_MS)
            if cfg is not None else DEFAULT_HUD_TRANSITION_MS
        )
        if ms <= 0:
            return 0.0
        return max(0.04, float(default_s) * (float(ms) / float(DEFAULT_HUD_TRANSITION_MS)))

    def _effective_activity_enabled(self) -> bool:
        """Return whether the Activity Overlay (Noti) surface is enabled by user settings."""
        ov_cfg = getattr(self, "settings", None)
        st_cfg = getattr(self, "status_settings", None)
        if ov_cfg is not None:
            if not bool(getattr(ov_cfg, "visible", True)):
                return False
            if not bool(getattr(ov_cfg, "activity_overlay_enabled", True)):
                return False
        if st_cfg is not None and not bool(getattr(st_cfg, "activity_overlay_enabled", True)):
            return False
        return True

    def _effective_activity_idle_seconds(self) -> float:
        """Resolve active Activity Overlay idle auto-hide timeout (seconds; 0 = disabled)."""
        if bool(getattr(self, "_activity_idle_explicit_override", False)):
            raw = getattr(self, "activity_idle_hide_seconds", None)
            return float(raw) if (raw is not None and float(raw) > 0.0) else 0.0
        cfg = getattr(self, "status_settings", None) or getattr(self, "settings", None)
        if cfg is not None:
            return float(effective_activity_auto_hide_seconds(cfg))
        raw = getattr(self, "activity_idle_hide_seconds", None)
        return float(raw) if (raw is not None and float(raw) > 0.0) else 0.0

    def _start_row3_anim(self, target_progress: float, *, now: float | None = None) -> bool:
        """Start a smooth cubic ease-out height + opacity transition for Status Bar Row 3."""
        self._cancel_after("_row3_anim_after_id")
        target_p = max(0.0, min(1.0, float(target_progress)))
        cur_p = max(0.0, min(1.0, float(getattr(self, "_row3_anim_progress", 1.0))))
        self._row3_target_progress = target_p
        delta = abs(target_p - cur_p)
        base_dur = self._hud_transition_seconds(self._ROW3_MOTION_ANIM_S)
        if delta < 1e-4 or base_dur <= 0.0 or getattr(self, "_stopped", False):
            self._row3_anim_progress = target_p
            self._row3_anim = None
            return False
        start_time = self._now_monotonic() if now is None else float(now)
        duration = max(0.06, float(base_dur) * delta)
        self._row3_anim = {
            "started_at": start_time,
            "duration": duration,
            "start_progress": cur_p,
            "target_progress": target_p,
        }
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after"):
            try:
                self._row3_anim_after_id = root.after(self._ROW3_ANIM_TICK_MS, self._step_row3_anim)
            except Exception:
                self._row3_anim_after_id = None
        return True

    def _step_row3_anim(self, *, now: float | None = None) -> bool:
        """Advance one smooth cubic ease-out Row 3 reveal/collapse frame (~36 FPS, 0% GPU)."""
        self._row3_anim_after_id = None
        anim = getattr(self, "_row3_anim", None)
        if (
            not isinstance(anim, dict)
            or getattr(self, "_stopped", False)
            or not getattr(self, "_status_visible", False)
        ):
            self._row3_anim = None
            return False
        last = getattr(self, "_last_view", None)
        if last is None or last[0] is None or last[1] is None:
            self._row3_anim = None
            return False
        layout, view = last
        cur = self._now_monotonic() if now is None else float(now)
        duration = max(0.01, float(anim["duration"]))
        t = max(0.0, min(1.0, (cur - float(anim["started_at"])) / duration))
        eased = _ease_out_cubic(t)
        start_p = float(anim["start_progress"])
        target_p = float(anim["target_progress"])
        p = target_p if t >= 1.0 else (start_p + (target_p - start_p) * eased)
        self._row3_anim_progress = max(0.0, min(1.0, p))
        if t >= 1.0:
            self._row3_anim = None
        render = self._render_status_model(layout, view, update_row3_anim=False)
        self._draw_status(render, row3_progress=self._row3_anim_progress)
        self._position_status_bar(layout)
        self._sync_status_watermark(layout)
        self._sync_farm_timer_dock(layout, now=cur)
        if t >= 1.0:
            return False
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after"):
            try:
                self._row3_anim_after_id = root.after(self._ROW3_ANIM_TICK_MS, self._step_row3_anim)
            except Exception:
                self._row3_anim_after_id = None
        return True

    def _now_monotonic(self) -> float:
        clock = getattr(self, "_clock", None)
        return float(clock()) if callable(clock) else time.monotonic()

    def _activity_master_alpha(self, opacity: float) -> float:
        """Map user opacity (0.20..1.00) linearly to UpdateLayeredWindow SourceConstantAlpha."""
        return max(0.0, min(1.0, float(opacity)))

    def _commit_activity_surface(self, x: int, y: int, alpha: float, *, upload: bool = False) -> bool:
        """Apply Activity Overlay position & opacity via ``UpdateLayeredWindow`` (or Tk fallback)."""
        hwnd = getattr(self, "_native_hwnd", None)
        card_rect = getattr(self, "_card_native_rect", None)
        self._activity_current_alpha = float(alpha)
        if card_rect is not None:
            self._activity_current_dx = int(x) - int(card_rect[0])
        layered_img = getattr(self, "_activity_layered_image", None)
        surface = getattr(self, "_activity_layered_surface", None)
        per_pixel = bool(
            sys.platform == "win32"
            and getattr(self, "_activity_per_pixel_active", False)
            and layered_img is not None
            and surface is not None
            and isinstance(hwnd, int) and hwnd > 0
        )
        if per_pixel:
            pad = int(getattr(self, "_activity_layered_pad", 0))
            lx, ly = int(x) - pad, int(y) - pad
            master_a = self._activity_master_alpha(alpha)
            size_changed = getattr(layered_img, "size", None) != surface.size
            if upload or not surface.ready or size_changed:
                return surface.commit(
                    hwnd, layered_img, lx, ly,
                    alpha=master_a,
                    content_key=getattr(self, "_activity_layered_key", None),
                )
            return surface.update_transform(hwnd, lx, ly, alpha=master_a)
        _set_native_window_alpha(hwnd, alpha)
        if card_rect is not None:
            _apply_native_window_bounds(hwnd, int(x), int(y), int(card_rect[2]), int(card_rect[3]))
        return False

    def _start_activity_show_anim(
        self,
        target_opacity: float,
        *,
        start_alpha: float = 0.0,
        start_offset_px: int | None = None,
        now: float | None = None,
    ) -> None:
        self._cancel_activity_anim()
        card_rect = getattr(self, "_card_native_rect", None)
        if card_rect is None:
            _set_native_window_alpha(getattr(self, "_native_hwnd", None), target_opacity)
            self._activity_current_alpha = float(target_opacity)
            self._activity_current_dx = 0
            return
        dur = self._overlay_fade_seconds()
        if dur <= 0.0:
            self._commit_activity_surface(card_rect[0], card_rect[1], float(target_opacity), upload=False)
            return
        scale = float(getattr(self, "_card_scale", 1.0))
        offset_px = (
            max(4, round(self._ACTIVITY_SHOW_SLIDE_PX * scale))
            if start_offset_px is None
            else int(start_offset_px)
        )
        start_time = self._now_monotonic() if now is None else float(now)
        self._activity_anim = {
            "mode": "show",
            "started_at": start_time,
            "duration": dur,
            "start_alpha": float(start_alpha),
            "target_alpha": float(target_opacity),
            "base_rect": card_rect,
            "offset_px": offset_px,
        }
        self._step_activity_anim(now=start_time)

    def _start_activity_update_anim(self, target_opacity: float, *, now: float | None = None) -> None:
        """Crisp 120ms micro-nudge/cross-fade when a new banner replaces an active card (honors Reduced Motion)."""
        self._cancel_activity_anim()
        card_rect = getattr(self, "_card_native_rect", None)
        if card_rect is None:
            _set_native_window_alpha(getattr(self, "_native_hwnd", None), target_opacity)
            self._activity_current_alpha = float(target_opacity)
            self._activity_current_dx = 0
            return
        dur = self._hud_transition_seconds(self._ACTIVITY_UPDATE_ANIM_S)
        if dur <= 0.0:
            self._commit_activity_surface(card_rect[0], card_rect[1], float(target_opacity), upload=False)
            return
        scale = float(getattr(self, "_card_scale", 1.0))
        offset_px = max(3, round(self._ACTIVITY_UPDATE_SLIDE_PX * scale))
        start_alpha = min(float(target_opacity), 0.55)
        start_time = self._now_monotonic() if now is None else float(now)
        self._activity_anim = {
            "mode": "update",
            "started_at": start_time,
            "duration": dur,
            "start_alpha": start_alpha,
            "target_alpha": float(target_opacity),
            "base_rect": card_rect,
            "offset_px": offset_px,
        }
        self._step_activity_anim(now=start_time)

    def _start_activity_hide_anim(self, *, now: float | None = None) -> None:
        if not getattr(self, "_visible", False):
            self._activity_idle_hidden = True
            return
        existing = getattr(self, "_activity_anim", None)
        if isinstance(existing, dict) and existing.get("mode") == "hide":
            return
        self._cancel_activity_anim()
        card_rect = getattr(self, "_card_native_rect", None)
        cur_alpha = float(getattr(self, "_activity_current_alpha", 0.0))
        start_opacity = cur_alpha if cur_alpha > 0.01 else float(getattr(getattr(self, "settings", None), "opacity", 0.80))
        scale = float(getattr(self, "_card_scale", 1.0))
        offset_px = max(4, round(self._ACTIVITY_HIDE_SLIDE_PX * scale))
        start_time = self._now_monotonic() if now is None else float(now)
        dur = self._overlay_fade_seconds()
        if card_rect is None or dur <= 0.0:
            self._withdraw(self.root, getattr(self, "_native_hwnd", None))
            self._visible = False
            self._activity_idle_hidden = True
            self._activity_current_alpha = 0.0
            self._activity_current_dx = 0
            return
        self._activity_anim = {
            "mode": "hide",
            "started_at": start_time,
            "duration": dur,
            "start_alpha": start_opacity,
            "target_alpha": 0.0,
            "base_rect": card_rect,
            "offset_px": offset_px,
        }
        self._step_activity_anim(now=start_time)

    def _step_activity_anim(self, *, now: float | None = None) -> bool:
        """Advance one lightweight Win32 fade/glide tick (zero PIL redraws)."""
        self._activity_anim_after_id = None
        anim = getattr(self, "_activity_anim", None)
        if not isinstance(anim, dict) or getattr(self, "_stopped", False):
            return False
        cur = self._now_monotonic() if now is None else float(now)
        duration = max(0.01, float(anim["duration"]))
        progress = max(0.0, min(1.0, (cur - float(anim["started_at"])) / duration))
        eased = _ease_out_cubic(progress)
        mode = anim["mode"]
        bx, by, bw, bh = anim["base_rect"]
        offset = int(anim["offset_px"])
        hwnd = getattr(self, "_native_hwnd", None)
        if mode == "hide":
            alpha = float(anim["start_alpha"]) * (1.0 - eased)
            dx = round(offset * eased)
        else:
            alpha = float(anim["start_alpha"]) + (float(anim["target_alpha"]) - float(anim["start_alpha"])) * eased
            dx = round(offset * (1.0 - eased))
        self._commit_activity_surface(bx + dx, by, alpha, upload=False)
        if progress >= 1.0:
            self._activity_anim = None
            if mode == "hide":
                self._withdraw(self.root, hwnd)
                self._visible = False
                self._activity_idle_hidden = True
                self._activity_current_alpha = 0.0
                self._activity_current_dx = 0
            else:
                self._commit_activity_surface(bx, by, float(anim["target_alpha"]), upload=False)
            return False
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after"):
            self._activity_anim_after_id = root.after(self._ANIM_TICK_MS, self._step_activity_anim)
        return True

    def _is_cursor_over_activity_card(self, cursor_pos: tuple[int, int] | None = None) -> bool:
        """Return True when the pointer currently hovers over the visible Activity Overlay card."""
        if not getattr(self, "_visible", False):
            return False
        card_rect = getattr(self, "_card_native_rect", None)
        if card_rect is None or len(card_rect) != 4:
            return False
        cx, cy, cw, ch = int(card_rect[0]), int(card_rect[1]), int(card_rect[2]), int(card_rect[3])
        if cw <= 0 or ch <= 0:
            return False
        pos = cursor_pos
        if pos is None:
            if sys.platform != "win32":
                return False
            try:
                user32 = _private_win32_dll("user32")
                pt = wintypes.POINT()
                user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
                user32.GetCursorPos.restype = wintypes.BOOL
                if not user32.GetCursorPos(ctypes.byref(pt)):
                    return False
                pos = (int(pt.x), int(pt.y))
            except Exception:
                return False
        px, py = int(pos[0]), int(pos[1])
        return cx <= px <= (cx + cw) and cy <= py <= (cy + ch)

    def _check_activity_idle_hide(
        self,
        *,
        now: float | None = None,
        cursor_pos: tuple[int, int] | None = None,
    ) -> bool:
        """Auto-hide the Activity Overlay cleanly after configured idle timeout.

        Clean-room Hover-Pause guard: while the cursor hovers over the visible
        Activity card, pause the auto-hide countdown so players can read details
        without rushing; on cursor leave, shift ``_last_banner_at`` forward by the
        paused interval so the remaining countdown resumes smoothly.
        """
        idle_limit = self._effective_activity_idle_seconds()
        if idle_limit <= 0.0:
            self._activity_idle_hidden = False
            self._activity_hovered = False
            self._activity_hover_paused_at = None
            return False
        cur = self._now_monotonic() if now is None else float(now)
        last_banner_at = getattr(self, "_last_banner_at", None)
        if last_banner_at is None:
            if getattr(self, "_visible", False):
                self._last_banner_at = cur
            return False
        if getattr(self, "_activity_idle_hidden", False):
            self._activity_hovered = False
            self._activity_hover_paused_at = None
            return True

        hovering = self._is_cursor_over_activity_card(cursor_pos=cursor_pos)
        paused_at = getattr(self, "_activity_hover_paused_at", None)
        if hovering:
            self._activity_hovered = True
            if paused_at is None:
                self._activity_hover_paused_at = cur
            cur_anim = getattr(self, "_activity_anim", None)
            if isinstance(cur_anim, dict) and cur_anim.get("mode") == "hide":
                self._cancel_activity_anim()
                target_opacity = float(getattr(getattr(self, "settings", None), "opacity", 0.80))
                card_rect = getattr(self, "_card_native_rect", None)
                if card_rect is not None:
                    self._commit_activity_surface(card_rect[0], card_rect[1], target_opacity, upload=False)
            return False
        if paused_at is not None:
            paused_delta = max(0.0, cur - float(paused_at))
            self._last_banner_at = float(last_banner_at) + paused_delta
            last_banner_at = self._last_banner_at
            self._activity_hover_paused_at = None
        self._activity_hovered = False

        if (cur - float(last_banner_at)) < float(idle_limit):
            return False
        if getattr(self, "_gather_burst", None) is not None:
            self._gather_burst.clear()
        if getattr(self, "_visible", False):
            self._start_activity_hide_anim(now=cur)
        else:
            self._activity_idle_hidden = True
        return True

    def _current_status_anim_bottom(self, *, now: float | None = None) -> float | None:
        anim = getattr(self, "_status_slide_anim", None)
        if isinstance(anim, dict):
            cur = self._now_monotonic() if now is None else float(now)
            duration = max(0.01, float(anim["duration"]))
            progress = max(0.0, min(1.0, (cur - float(anim["started_at"])) / duration))
            eased = _ease_out_cubic(progress)
            return float(anim["start_bottom"]) + (float(anim["target_bottom"]) - float(anim["start_bottom"])) * eased
        return getattr(self, "_status_anim_bottom_y", None)

    def _start_status_slide_anim(self, start_bottom: float, target_bottom: float, *, now: float | None = None) -> None:
        self._cancel_status_slide_anim()
        dur = self._hud_transition_seconds(self._STATUS_SLIDE_ANIM_S)
        if dur <= 0.0:
            self._status_anim_bottom_y = float(target_bottom)
            native_rect = getattr(self, "_status_native_rect", None)
            if native_rect is not None:
                sx, _ty, sw, sh = native_rect
                alpha = float(getattr(self, "_status_current_alpha", 0.0) or getattr(getattr(self, "status_settings", None), "opacity", 0.80))
                self._commit_status_surface(sx, round(target_bottom) - sh, alpha, upload=False)
            return
        start_time = self._now_monotonic() if now is None else float(now)
        self._status_slide_anim = {
            "started_at": start_time,
            "duration": dur,
            "start_bottom": float(start_bottom),
            "target_bottom": float(target_bottom),
        }
        self._step_status_slide(now=start_time)

    def _status_master_alpha(self, opacity: float) -> float:
        """Map user Status Bar opacity (0.20..1.00) linearly to UpdateLayeredWindow SourceConstantAlpha."""
        return max(0.0, min(1.0, float(opacity)))

    def _commit_status_surface(self, x: int, y: int, alpha: float, *, upload: bool = False) -> bool:
        """Apply Status Bar position & opacity via 32-bit UpdateLayeredWindow (or Tk fallback)."""
        hwnd = getattr(self, "_status_native_hwnd", None)
        status_rect = getattr(self, "_status_native_rect", None)
        self._status_current_alpha = float(alpha)
        layered_img = getattr(self, "_status_layered_image", None)
        surface = getattr(self, "_status_layered_surface", None)
        per_pixel = bool(
            sys.platform == "win32"
            and getattr(self, "_status_per_pixel_active", False)
            and layered_img is not None
            and surface is not None
            and isinstance(hwnd, int) and hwnd > 0
        )
        if per_pixel:
            master_a = self._status_master_alpha(alpha)
            size_changed = getattr(layered_img, "size", None) != surface.size
            if upload or not surface.ready or size_changed:
                return surface.commit(
                    hwnd, layered_img, int(x), int(y),
                    alpha=master_a,
                    content_key=getattr(self, "_status_layered_key", None),
                )
            return surface.update_transform(hwnd, int(x), int(y), alpha=master_a)
        _set_native_window_alpha(hwnd, alpha)
        if status_rect is not None:
            _apply_native_window_bounds(hwnd, int(x), int(y), int(status_rect[2]), int(status_rect[3]))
        return False

    def _step_status_slide(self, *, now: float | None = None) -> bool:
        """Advance one smooth cubic ease-out vertical slide frame for the Status Bar."""
        self._status_slide_after_id = None
        anim = getattr(self, "_status_slide_anim", None)
        if not isinstance(anim, dict) or getattr(self, "_stopped", False) or not getattr(self, "_status_visible", False):
            self._status_slide_anim = None
            return False
        native_rect = getattr(self, "_status_native_rect", None)
        if native_rect is None:
            self._status_slide_anim = None
            return False
        sx, _target_y, sw, sh = native_rect
        cur = self._now_monotonic() if now is None else float(now)
        duration = max(0.01, float(anim["duration"]))
        progress = max(0.0, min(1.0, (cur - float(anim["started_at"])) / duration))
        eased = _ease_out_cubic(progress)
        cur_bottom = float(anim["start_bottom"]) + (float(anim["target_bottom"]) - float(anim["start_bottom"])) * eased
        self._status_anim_bottom_y = cur_bottom
        cur_y = round(cur_bottom) - sh
        alpha = float(getattr(self, "_status_current_alpha", 0.0) or getattr(getattr(self, "status_settings", None), "opacity", 0.80))
        if getattr(self, "_status_per_pixel_active", False):
            self._commit_status_surface(sx, cur_y, alpha, upload=False)
        else:
            hwnd = getattr(self, "_status_native_hwnd", None)
            _apply_native_window_bounds(hwnd, sx, cur_y, sw, sh)
        if getattr(self, "_farm_timer_visible", False):
            ft_rect = getattr(self, "_farm_timer_native_rect", None)
            ft_hwnd = getattr(self, "_farm_timer_native_hwnd", None)
            ft_surf = getattr(self, "_farm_timer_layered_surface", None)
            if ft_rect is not None and ft_surf is not None and isinstance(ft_hwnd, int) and ft_hwnd > 0 and ft_surf.ready:
                ft_y = round(cur_bottom) - int(ft_rect[3])
                ft_surf.update_transform(ft_hwnd, int(ft_rect[0]), ft_y, alpha=self._status_master_alpha(alpha))
        if progress >= 1.0:
            self._status_anim_bottom_y = float(anim["target_bottom"])
            self._status_slide_anim = None
            return False
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after"):
            self._status_slide_after_id = root.after(self._ANIM_TICK_MS, self._step_status_slide)
        return True

    def _start_status_fade_anim(
        self,
        start_alpha: float,
        target_alpha: float,
        *,
        hide_on_complete: bool = False,
        now: float | None = None,
    ) -> None:
        self._cancel_status_fade_anim()
        dur = self._overlay_fade_seconds()
        start_time = self._now_monotonic() if now is None else float(now)
        self._status_fade_anim = {
            "started_at": start_time,
            "duration": max(0.001, dur),
            "start_alpha": float(start_alpha),
            "target_alpha": float(target_alpha),
            "hide_on_complete": bool(hide_on_complete),
        }
        self._step_status_fade(now=(start_time + 1.0) if dur <= 0.0 else start_time)

    def _start_orders_fade_anim(
        self,
        start_alpha: float,
        target_alpha: float,
        *,
        hide_on_complete: bool = False,
        now: float | None = None,
    ) -> None:
        self._cancel_orders_fade_anim()
        dur = self._overlay_fade_seconds()
        start_time = self._now_monotonic() if now is None else float(now)
        self._orders_fade_anim = {
            "started_at": start_time,
            "duration": max(0.001, dur),
            "start_alpha": float(start_alpha),
            "target_alpha": float(target_alpha),
            "hide_on_complete": bool(hide_on_complete),
        }
        self._step_orders_fade(now=(start_time + 1.0) if dur <= 0.0 else start_time)

    def _step_orders_fade(self, *, now: float | None = None) -> bool:
        self._orders_fade_after_id = None
        anim = getattr(self, "_orders_fade_anim", None)
        if not isinstance(anim, dict) or getattr(self, "_stopped", False):
            self._orders_fade_anim = None
            return False
        cur = self._now_monotonic() if now is None else float(now)
        duration = max(0.001, float(anim["duration"]))
        progress = max(0.0, min(1.0, (cur - float(anim["started_at"])) / duration))
        eased = _ease_out_cubic(progress)
        alpha = float(anim["start_alpha"]) + (float(anim["target_alpha"]) - float(anim["start_alpha"])) * eased
        self._orders_current_alpha = alpha
        hwnd = getattr(self, "_orders_native_hwnd", None)
        rect = getattr(self, "_orders_native_rect", None)
        surface = getattr(self, "_orders_layered_surface", None)
        if (
            sys.platform == "win32"
            and getattr(self, "_orders_per_pixel_active", False)
            and rect is not None
            and surface is not None
            and isinstance(hwnd, int) and hwnd > 0
            and surface.ready
        ):
            surface.update_transform(hwnd, int(rect[0]), int(rect[1]), alpha=max(0.0, min(1.0, alpha)))
        elif isinstance(hwnd, int) and hwnd > 0:
            _set_native_window_alpha(hwnd, alpha)
        if progress >= 1.0:
            self._orders_fade_anim = None
            if anim.get("hide_on_complete"):
                self._hide_orders_overlay()
            return False
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after"):
            self._orders_fade_after_id = root.after(self._ANIM_TICK_MS, self._step_orders_fade)
        return True

    def _start_checklist_fade_anim(
        self,
        start_alpha: float,
        target_alpha: float,
        *,
        hide_on_complete: bool = False,
        now: float | None = None,
    ) -> None:
        self._cancel_checklist_fade_anim()
        dur = self._overlay_fade_seconds()
        start_time = self._now_monotonic() if now is None else float(now)
        self._checklist_fade_anim = {
            "started_at": start_time,
            "duration": max(0.001, dur),
            "start_alpha": float(start_alpha),
            "target_alpha": float(target_alpha),
            "hide_on_complete": bool(hide_on_complete),
        }
        self._step_checklist_fade(now=(start_time + 1.0) if dur <= 0.0 else start_time)

    def _step_checklist_fade(self, *, now: float | None = None) -> bool:
        self._checklist_fade_after_id = None
        anim = getattr(self, "_checklist_fade_anim", None)
        if not isinstance(anim, dict) or getattr(self, "_stopped", False):
            self._checklist_fade_anim = None
            return False
        cur = self._now_monotonic() if now is None else float(now)
        duration = max(0.001, float(anim["duration"]))
        progress = max(0.0, min(1.0, (cur - float(anim["started_at"])) / duration))
        eased = _ease_out_cubic(progress)
        alpha = float(anim["start_alpha"]) + (float(anim["target_alpha"]) - float(anim["start_alpha"])) * eased
        self._checklist_current_alpha = alpha
        hwnd = getattr(self, "_checklist_native_hwnd", None)
        rect = getattr(self, "_checklist_native_rect", None)
        surface = getattr(self, "_checklist_layered_surface", None)
        if (
            sys.platform == "win32"
            and getattr(self, "_checklist_per_pixel_active", False)
            and rect is not None
            and surface is not None
            and isinstance(hwnd, int) and hwnd > 0
            and surface.ready
        ):
            surface.update_transform(hwnd, int(rect[0]), int(rect[1]), alpha=max(0.0, min(1.0, alpha)))
        elif isinstance(hwnd, int) and hwnd > 0:
            _set_native_window_alpha(hwnd, alpha)
        if progress >= 1.0:
            self._checklist_fade_anim = None
            if anim.get("hide_on_complete"):
                self._hide_checklist_overlay()
            return False
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after"):
            self._checklist_fade_after_id = root.after(self._ANIM_TICK_MS, self._step_checklist_fade)
        return True

    def _step_status_fade(self, *, now: float | None = None) -> bool:
        """Advance one lightweight Win32 alpha fade tick for Status Bar transitions."""
        self._status_fade_after_id = None
        anim = getattr(self, "_status_fade_anim", None)
        if not isinstance(anim, dict) or getattr(self, "_stopped", False):
            self._status_fade_anim = None
            return False
        cur = self._now_monotonic() if now is None else float(now)
        duration = max(0.01, float(anim["duration"]))
        progress = max(0.0, min(1.0, (cur - float(anim["started_at"])) / duration))
        eased = _ease_out_cubic(progress)
        alpha = float(anim["start_alpha"]) + (float(anim["target_alpha"]) - float(anim["start_alpha"])) * eased
        hwnd = getattr(self, "_status_native_hwnd", None)
        native_rect = getattr(self, "_status_native_rect", None)
        if getattr(self, "_status_per_pixel_active", False) and native_rect is not None:
            sx, sy, _sw, sh = native_rect
            cur_bottom = getattr(self, "_status_anim_bottom_y", None)
            cur_y = (round(cur_bottom) - sh) if cur_bottom is not None else sy
            self._commit_status_surface(sx, cur_y, alpha, upload=False)
            if getattr(self, "_watermark_visible", False):
                wm_rect = getattr(self, "_watermark_native_rect", None)
                wm_hwnd = getattr(self, "_watermark_native_hwnd", None)
                wm_surf = getattr(self, "_watermark_layered_surface", None)
                if wm_rect is not None and wm_surf is not None and isinstance(wm_hwnd, int) and wm_hwnd > 0 and wm_surf.ready:
                    wm_surf.update_transform(wm_hwnd, int(wm_rect[0]), int(wm_rect[1]), alpha=self._status_master_alpha(alpha))
        else:
            self._status_current_alpha = alpha
            _set_native_window_alpha(hwnd, alpha)
        if progress >= 1.0:
            self._status_fade_anim = None
            if anim.get("hide_on_complete"):
                self._cancel_status_slide_anim()
                self._cancel_row3_anim()
                if hasattr(self, "status_root"):
                    self._withdraw(self.status_root, hwnd)
                self._status_visible = False
                self._status_draw_key = self._status_rect = None
                self._status_anim_bottom_y = None
                self._status_applied_region = None
                self._status_current_alpha = 0.0
                self._row3_motion_initialized = False
                self._hide_status_watermark()
                if getattr(self, "_orders_fade_anim", None) is None:
                    self._hide_orders_overlay()
                if getattr(self, "_checklist_fade_anim", None) is None:
                    self._hide_checklist_overlay()
            return False
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after"):
            self._status_fade_after_id = root.after(self._ANIM_TICK_MS, self._step_status_fade)
        return True

    @staticmethod
    def _withdraw(root, hwnd) -> None:
        try:
            if sys.platform == "win32" and hwnd is not None:
                user32 = _private_win32_dll("user32")
                user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
                user32.ShowWindow.restype = wintypes.BOOL
                user32.ShowWindow(wintypes.HWND(hwnd), 0)
        finally:
            root.withdraw()

    def _hide(self) -> None:
        """Withdraw every overlay surface, including the native topmost HWND."""
        self._cancel_activity_anim()
        self._cancel_status_slide_anim()
        self._cancel_status_fade_anim()
        self._cancel_orders_fade_anim()
        self._cancel_checklist_fade_anim()
        self._cancel_row3_anim()
        self._row3_motion_initialized = False
        self._published_snapshot = None
        self._published_scene_stamp = None
        self._status_content_size = (0, 0)
        self._status_draw_key = self._status_rect = None
        self._status_anim_bottom_y = None
        self._status_applied_region = None
        try:
            self._withdraw(self.root, self._native_hwnd)
        finally:
            self._visible = False
            self._card_available = False
        if hasattr(self, "status_root"):
            try:
                self._withdraw(self.status_root, getattr(self, "_status_native_hwnd", None))
            finally:
                self._status_visible = False
        self._hide_farm_timer_dock()
        self._hide_status_watermark()
        self._hide_uid_mask()
        self._hide_orders_overlay()
        self._hide_checklist_overlay()
        self._orders_last_activity_at = None
        self._orders_idle_hidden = False
        self._checklist_last_activity_at = None
        self._checklist_idle_hidden = False
        self._shared_hud_last_activity_at = None

    def toggle_overlay_visibility(self) -> bool:
        """Toggle visibility of Status Bar, Activity Overlay, and Orders Overlay without stopping tracking.

        Returns True when overlays are now visible, False when hidden.
        """
        now_hidden = not bool(getattr(self, "_hotkey_overlay_hidden", False))
        self._hotkey_overlay_hidden = now_hidden
        if now_hidden:
            self._cancel_activity_anim()
            self._cancel_status_slide_anim()
            self._cancel_status_fade_anim()
            self._cancel_row3_anim()
            try:
                self._withdraw(self.root, self._native_hwnd)
            finally:
                self._visible = False
            if hasattr(self, "status_root"):
                try:
                    self._withdraw(self.status_root, getattr(self, "_status_native_hwnd", None))
                finally:
                    self._status_visible = False
            self._hide_farm_timer_dock()
            self._hide_status_watermark()
            self._hide_orders_overlay()
            self._hide_checklist_overlay()
            _LOG.info("overlay_visibility_toggled visible=False")
            return False
        self._invalidate_all_layered_surfaces()
        self._rerender_visible_surfaces_for_settings(allow_show=True)
        _LOG.info("overlay_visibility_toggled visible=True")
        return True

    def _invalidate_all_layered_surfaces(self) -> None:
        """Invalidate all draw keys and cached Win32 DIB/HBITMAP surfaces after a settings reload."""
        self._activity_draw_key = None
        self._status_draw_key = None
        self._status_layered_key = None
        self._activity_layered_key = None
        self._orders_layered_key = None
        self._orders_committed_state = None
        self._checklist_layered_key = None
        self._checklist_committed_state = None
        self._farm_timer_layered_key = None
        self._farm_timer_hint_layered_key = None
        self._watermark_layered_key = None
        self._uid_mask_layered_key = None
        self._published_snapshot = None
        self._last_status_tick_key = None
        for surf_attr in (
            "_activity_layered_surface",
            "_status_layered_surface",
            "_orders_layered_surface",
            "_checklist_layered_surface",
            "_watermark_layered_surface",
            "_uid_mask_layered_surface",
            "_farm_timer_layered_surface",
            "_farm_timer_hint_layered_surface",
        ):
            surf = getattr(self, surf_attr, None)
            inv = getattr(surf, "invalidate", None)
            if callable(inv):
                inv()

    def _streamer_mode_active(self) -> bool:
        return bool(
            getattr(getattr(self, "status_settings", None), "streamer_mode", False)
            or getattr(getattr(self, "settings", None), "streamer_mode", False)
        )

    def _effective_hud_exclude(self, cfg=None) -> bool:
        if self._streamer_mode_active():
            return True
        if cfg is None:
            cfg = getattr(self, "status_settings", None) or getattr(self, "settings", None)
        return bool(getattr(cfg, "streamer_mode", False) or getattr(cfg, "exclude_from_capture", False))

    def _uipi_cursor_fallback_needed(self) -> bool:
        target = getattr(self, "_validated_target", None)
        pid = getattr(target, "process_id", None)
        if pid is None:
            pid = getattr(target, "pid", None)
        if pid is None:
            proc = getattr(self, "_process", None)
            pid = getattr(proc, "pid", None)
        if pid is None and sys.platform == "win32":
            hwnd = getattr(target, "hwnd", None)
            if isinstance(hwnd, int) and hwnd > 0:
                try:
                    u32 = _private_win32_dll("user32")
                    out_pid = wintypes.DWORD(0)
                    u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
                    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
                    u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(out_pid))
                    if out_pid.value:
                        pid = int(out_pid.value)
                except Exception:
                    pass
        return _win32_uipi_blocks_async_keys(pid)

    def _is_hud_alt_active(self, user32=None) -> bool:
        """Return whether Alt / cursor-unlocked HUD interaction is active (UIPI-safe)."""
        target_rect = None
        last = getattr(self, "_last_view", None)
        if isinstance(last, tuple) and len(last) >= 1 and last[0] is not None:
            lay = last[0]
            sw = int(getattr(lay, "screen_width", 0) or 0)
            sh = int(getattr(lay, "screen_height", 0) or 0)
            ox = int(getattr(lay, "origin_x", 0) or 0)
            oy = int(getattr(lay, "origin_y", 0) or 0)
            if sw > 0 and sh > 0:
                target_rect = (ox, oy, sw, sh)
        if target_rect is None:
            target = getattr(self, "_validated_target", None)
            if target is not None:
                cr = getattr(target, "client_rect", None) or getattr(target, "rect", None)
                if cr is not None:
                    if hasattr(cr, "x"):
                        target_rect = (int(cr.x), int(cr.y), int(cr.width), int(cr.height))
                    elif isinstance(cr, (tuple, list)) and len(cr) == 4:
                        target_rect = (int(cr[0]), int(cr[1]), int(cr[2]), int(cr[3]))
                elif sys.platform == "win32":
                    hwnd = getattr(target, "hwnd", None)
                    if isinstance(hwnd, int) and hwnd > 0:
                        try:
                            bounds = window_client_bounds(hwnd)
                            if bounds is not None:
                                target_rect = bounds
                            else:
                                u32 = user32 or _private_win32_dll("user32")
                                wr = wintypes.RECT()
                                u32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
                                u32.GetWindowRect.restype = wintypes.BOOL
                                if u32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(wr)):
                                    target_rect = (int(wr.left), int(wr.top), int(wr.right - wr.left), int(wr.bottom - wr.top))
                        except Exception:
                            pass
        return _win32_hud_interact_active(
            user32,
            uipi_cursor_fallback=self._uipi_cursor_fallback_needed(),
            target_rect=target_rect,
        )

    def _uid_scan_in_progress(self) -> bool:
        """Return True while single-shot UID OCR is waiting to lock/rescan."""
        uid_adapter = getattr(self, "uid_adapter", None)
        if uid_adapter is None:
            return False
        if getattr(uid_adapter, "locked_uid", None) is None:
            return True
        return bool(getattr(uid_adapter, "_rescan_armed", False))

    def _hide_uid_mask(self) -> None:
        """Withdraw only the Streamer Mode opaque UID cover window."""
        mask_root = getattr(self, "_uid_mask_root", None)
        if mask_root is not None:
            try:
                self._withdraw(mask_root, getattr(self, "_uid_mask_native_hwnd", None))
            except Exception:
                pass
        self._uid_mask_visible = False
        self._uid_mask_native_rect = None

    def _sync_uid_mask(self, layout: OverlayLayout | None = None) -> None:
        """Show/hide the opaque ``UID: ••••••••`` privacy cover when Streamer Mode is active.

        Always applies ``WDA_NONE (0x0)`` so screenshots, OBS, and livestreams capture
        the opaque cover over the real UID while all PEP HUD panels stay hidden (0x11).
        Temporarily stays hidden during single-shot UID lock or manual UID rescan.
        """
        mask_root = getattr(self, "_uid_mask_root", None)
        if mask_root is None or getattr(self, "_stopped", False):
            return
        if (not self._streamer_mode_active()
                or getattr(self, "_focus_cutoff", None) is not None
                or self._uid_scan_in_progress()):
            if getattr(self, "_uid_mask_visible", False):
                self._hide_uid_mask()
            return
        validator = getattr(self, "target_validator", None)
        if validator is not None and getattr(self, "_validated_target", None) is None:
            if getattr(self, "_uid_mask_visible", False):
                self._hide_uid_mask()
            return

        if layout is None:
            last = getattr(self, "_last_view", None)
            layout = last[0] if (last is not None and last[0] is not None) else None
        if layout is None:
            return
        origin_x = int(layout.origin[0])
        origin_y = int(layout.origin[1])
        screen_w = int(layout.screen_width)
        screen_h = int(layout.screen_height)
        scene = layout.scene_rect or Rect(0, 0, screen_w, screen_h)

        mx, my, mw, mh = plan_uid_mask_rect(
            origin_x=origin_x,
            origin_y=origin_y,
            screen_width=screen_w,
            screen_height=screen_h,
            scene_rect=scene,
        )
        self._uid_mask_native_rect = (int(mx), int(my), int(mw), int(mh))
        mask_scale = max(0.55, float(mh) / 27.0)
        status_cfg = getattr(self, "status_settings", None)
        status_tokens = resolve_theme(getattr(status_cfg, "theme", "system"))
        asset_root = getattr(self, "_asset_root", None)

        cache_key = (mw, mh, status_tokens, round(mask_scale, 3), str(asset_root or ""))
        if cache_key != getattr(self, "_uid_mask_layered_key", None) or getattr(self, "_uid_mask_layered_image", None) is None:
            self._uid_mask_layered_image = render_uid_mask_image(
                mw,
                mh,
                status_tokens,
                scale=mask_scale,
                asset_root=asset_root,
                transparent_outer=True,
            )
            self._uid_mask_layered_key = cache_key

        img = getattr(self, "_uid_mask_layered_image", None)
        if sys.platform == "win32" and img is not None:
            user32 = _private_win32_dll("user32")
            surface = getattr(self, "_uid_mask_layered_surface", None)
            if not getattr(self, "_uid_mask_visible", False):
                hwnd, _ = _show_windows_overlay(
                    mask_root, user32, None, per_pixel_alpha=True, show_window=False, clickable=False,
                )
                _install_noactivate_wndproc(hwnd, user32, on_display_change=self._on_display_change)
                _apply_display_affinity(hwnd, False, user32)
                self._uid_mask_native_hwnd = hwnd
                self._uid_mask_per_pixel_active = True
                if surface is not None:
                    surface.commit(hwnd, img, int(mx), int(my), alpha=1.0, content_key=cache_key)
                _reveal_windows_overlay(mask_root, hwnd, user32, clickable=False)
                self._uid_mask_visible = True
            else:
                hwnd = getattr(self, "_uid_mask_native_hwnd", None)
                if surface is not None and isinstance(hwnd, int) and hwnd > 0:
                    _apply_display_affinity(hwnd, False, user32)
                    surface.commit(hwnd, img, int(mx), int(my), alpha=1.0, content_key=cache_key)
        else:
            mask_root.geometry(f"{mw}x{mh}+{int(mx)}+{int(my)}")
            if not getattr(self, "_uid_mask_visible", False):
                mask_root.deiconify()
                self._uid_mask_visible = True

    def _hide_status_watermark(self) -> None:
        """Withdraw only the click-through slim watermark pill."""
        wm_root = getattr(self, "_watermark_root", None)
        if wm_root is not None:
            try:
                self._withdraw(wm_root, getattr(self, "_watermark_native_hwnd", None))
            except Exception:
                pass
        self._watermark_visible = False
        self._watermark_native_rect = None

    def _sync_status_watermark(self, layout: OverlayLayout | None = None) -> None:
        """Render and atomically position/show/hide the slim ``[Logo A1] LongLeo`` watermark."""
        if getattr(self, "_hotkey_overlay_hidden", False):
            self._hide_status_watermark()
            return
        wm_root = getattr(self, "_watermark_root", None)
        if wm_root is None or getattr(self, "_stopped", False):
            return
        status_cfg = getattr(self, "status_settings", None)
        status_rect = getattr(self, "_status_native_rect", None)
        status_visible = bool(getattr(self, "_status_visible", False))
        cfg_visible = bool(getattr(status_cfg, "visible", True)) if status_cfg is not None else True
        if not cfg_visible or not status_visible or status_rect is None:
            if getattr(self, "_watermark_visible", False):
                self._hide_status_watermark()
            return

        if layout is None:
            last = getattr(self, "_last_view", None)
            layout = last[0] if (last is not None and last[0] is not None) else None
        origin_x = int(layout.origin[0]) if layout is not None else 0
        origin_y = int(layout.origin[1]) if layout is not None else 0
        screen_w = int(layout.screen_width) if layout is not None else 1920
        screen_h = int(layout.screen_height) if layout is not None else 1080
        scene = (layout.scene_rect if layout is not None else None) or Rect(0, 0, screen_w, screen_h)

        from .live import default_uid_roi

        ux, uy, uw, uh = default_uid_roi().map_to(max(1, scene.width), max(1, scene.height))
        uid_roi_screen = (
            int(origin_x + scene.x + ux),
            int(origin_y + scene.y + uy),
            int(uw),
            int(uh),
        )
        wm_scale = max(0.55, float(uh) / 27.0)

        status_tokens = resolve_theme(getattr(status_cfg, "theme", "system"))
        asset_root = getattr(self, "_asset_root", None)
        wm_w, wm_h = plan_status_watermark_size(scale=wm_scale, asset_root=asset_root)

        wx, wy, wm_w, wm_h = plan_status_watermark_rect(
            status_rect,
            wm_size=(wm_w, wm_h),
            scale=wm_scale,
            origin_x=origin_x,
            origin_y=origin_y,
            screen_width=screen_w,
            screen_height=screen_h,
            scene_rect=scene,
            uid_roi_rect=uid_roi_screen,
        )
        self._watermark_native_rect = (int(wx), int(wy), int(wm_w), int(wm_h))

        cache_key = (wm_w, wm_h, status_tokens, round(wm_scale, 3), str(asset_root or ""))
        if cache_key != getattr(self, "_watermark_layered_key", None) or getattr(self, "_watermark_layered_image", None) is None:
            self._watermark_layered_image = render_status_watermark_image(
                status_tokens,
                scale=wm_scale,
                asset_root=asset_root,
                transparent_outer=True,
            )
            self._watermark_layered_key = cache_key

        img = getattr(self, "_watermark_layered_image", None)
        status_opacity = float(getattr(status_cfg, "opacity", 0.80))
        if isinstance(getattr(self, "_status_fade_anim", None), dict):
            cur_alpha = float(getattr(self, "_status_current_alpha", 0.0) or status_opacity)
        else:
            cur_alpha = status_opacity
        master_alpha = max(0.0, min(1.0, cur_alpha))

        if sys.platform == "win32" and img is not None:
            user32 = _private_win32_dll("user32")
            surface = getattr(self, "_watermark_layered_surface", None)
            if not getattr(self, "_watermark_visible", False):
                hwnd, _ = _show_windows_overlay(
                    wm_root, user32, None, per_pixel_alpha=True, show_window=False, clickable=False,
                )
                _install_noactivate_wndproc(hwnd, user32, on_display_change=self._on_display_change)
                _apply_display_affinity(
                    hwnd,
                    self._effective_hud_exclude(status_cfg),
                    user32,
                )
                self._watermark_native_hwnd = hwnd
                self._watermark_per_pixel_active = True
                if surface is not None:
                    surface.commit(hwnd, img, int(wx), int(wy), alpha=master_alpha, content_key=cache_key)
                _reveal_windows_overlay(wm_root, hwnd, user32, clickable=False)
                self._watermark_visible = True
            else:
                hwnd = getattr(self, "_watermark_native_hwnd", None)
                if surface is not None and isinstance(hwnd, int) and hwnd > 0:
                    _apply_display_affinity(hwnd, self._effective_hud_exclude(status_cfg), user32)
                    surface.commit(hwnd, img, int(wx), int(wy), alpha=master_alpha, content_key=cache_key)
        else:
            wm_root.geometry(f"{wm_w}x{wm_h}+{int(wx)}+{int(wy)}")
            if not getattr(self, "_watermark_visible", False):
                wm_root.deiconify()
                self._watermark_visible = True

    def _hide_farm_timer_dock(self) -> None:
        """Withdraw only the Alt+Click side dock and its hint."""
        self._cancel_farm_timer_menu_auto_collapse()
        self._speed_menu_open = False
        self._goal_menu_open = False
        self._farm_timer_alt_clickthrough_state = None
        ft_root = getattr(self, "_farm_timer_root", None)
        if ft_root is not None:
            try:
                self._withdraw(ft_root, getattr(self, "_farm_timer_native_hwnd", None))
            except Exception:
                pass
        self._farm_timer_visible = False
        self._farm_timer_native_rect = None
        self._hide_farm_timer_hint()

    def _cancel_farm_timer_menu_auto_collapse(self) -> None:
        after_id = getattr(self, "_farm_timer_menu_after_id", None)
        self._farm_timer_menu_after_id = None
        root = getattr(self, "root", None)
        if after_id is not None and root is not None and hasattr(root, "after_cancel"):
            try:
                root.after_cancel(after_id)
            except Exception:
                pass

    def _collapse_farm_timer_menu(self) -> None:
        self._farm_timer_menu_after_id = None
        if getattr(self, "_stopped", False):
            return
        changed = bool(getattr(self, "_speed_menu_open", False) or getattr(self, "_goal_menu_open", False))
        self._speed_menu_open = False
        self._goal_menu_open = False
        if changed:
            self._sync_farm_timer_dock()

    def _schedule_farm_timer_menu_auto_collapse(self) -> None:
        self._cancel_farm_timer_menu_auto_collapse()
        root = getattr(self, "root", None)
        if root is None or not hasattr(root, "after"):
            return
        try:
            self._farm_timer_menu_after_id = root.after(
                self._FARM_DOCK_MENU_COLLAPSE_MS,
                self._collapse_farm_timer_menu,
            )
        except Exception:
            self._farm_timer_menu_after_id = None

    def _persist_farm_dock_hint_seen(self) -> None:
        """Persist the local one-time seen flag so the dock hint never repeats."""
        self._farm_timer_hint_seen_session = True
        status_cfg = getattr(self, "status_settings", None)
        if status_cfg is not None and not bool(getattr(status_cfg, "farm_dock_hint_seen", False)):
            self.status_settings = replace(status_cfg, farm_dock_hint_seen=True)
        cfg = getattr(self, "settings", None)
        if cfg is not None and not bool(getattr(cfg, "farm_dock_hint_seen", False)):
            self.settings = replace(cfg, farm_dock_hint_seen=True)
        stamp_map = getattr(self, "_last_settings_stamp", None)
        for store, target_cfg in (
            (getattr(self, "_status_settings_store", None), getattr(self, "status_settings", None)),
            (getattr(self, "_settings_store", None), getattr(self, "settings", None)),
        ):
            if store is None or target_cfg is None:
                continue
            try:
                store.save(target_cfg)
                if isinstance(stamp_map, dict):
                    sig = settings_file_signature(store.path)
                    if sig is not None:
                        stamp_map[store.path] = sig
            except OSError:
                _LOG.debug("farm dock hint seen flag save skipped", exc_info=True)

    def _hide_farm_timer_hint(self) -> None:
        after_id = getattr(self, "_farm_timer_hint_after_id", None)
        self._farm_timer_hint_after_id = None
        root = getattr(self, "root", None)
        if after_id is not None and root is not None and hasattr(root, "after_cancel"):
            try:
                root.after_cancel(after_id)
            except Exception:
                pass
        if getattr(self, "_farm_timer_hint_seen_session", False):
            self._farm_timer_hint_requested = False
            self._farm_timer_hint_until = 0.0
        hint_root = getattr(self, "_farm_timer_hint_root", None)
        if hint_root is not None:
            try:
                self._withdraw(hint_root, getattr(self, "_farm_timer_hint_native_hwnd", None))
            except Exception:
                pass
        self._farm_timer_hint_visible = False
        self._farm_timer_hint_native_rect = None

    def _expire_farm_timer_hint(self) -> None:
        self._farm_timer_hint_after_id = None
        self._farm_timer_hint_requested = False
        self._farm_timer_hint_until = 0.0
        self._hide_farm_timer_hint()

    def _farm_timer_hint_text(self, locale: str | None = None) -> str:
        lang = locale if locale is not None else self._active_app_language()
        return i18n_t("farm_rate.dock_alt_click_hint", lang)

    def _sync_farm_timer_hint(
        self,
        dx: int,
        dy: int,
        dw: int,
        dh: int,
        *,
        scale: float,
        side: str,
        status_cfg,
        origin_x: int,
        origin_y: int,
        screen_w: int,
        now: float | None = None,
    ) -> None:
        """Show the compact Petit Planet Alt+Click hint near the dock once."""
        if not getattr(self, "_farm_timer_hint_requested", False):
            return
        cur_now = self._now_monotonic() if now is None else float(now)
        until = float(getattr(self, "_farm_timer_hint_until", 0.0) or 0.0)
        if until <= 0.0:
            until = cur_now + float(self._FARM_DOCK_HINT_SECONDS)
            self._farm_timer_hint_until = until
        elif cur_now >= until:
            self._expire_farm_timer_hint()
            return
        hint_root = getattr(self, "_farm_timer_hint_root", None)
        canvas = getattr(self, "_farm_timer_hint_canvas", None)
        if hint_root is None or canvas is None:
            return
        sc = max(0.70, min(1.60, float(scale)))
        ui_locale = self._active_app_language()
        hint_text = self._farm_timer_hint_text(ui_locale)
        tokens = resolve_theme(getattr(status_cfg, "theme", "system"))
        asset_root = getattr(self, "_asset_root", None)
        cache_key = (hint_text, tokens, round(sc, 3), ui_locale, str(asset_root or ""))
        if cache_key != getattr(self, "_farm_timer_hint_layered_key", None):
            img = _render_dock_hint_image(
                hint_text, tokens, scale=sc, asset_root=asset_root, locale=ui_locale,
            )
            self._farm_timer_hint_layered_image = img
            self._farm_timer_hint_layered_key = cache_key
        img = getattr(self, "_farm_timer_hint_layered_image", None)
        if img is not None:
            width, height = int(img.width), int(img.height)
        else:
            width = max(190, min(round(360 * sc), round((len(hint_text) * 7.2 + 34) * sc)))
            height = max(30, round(36 * sc))
        gap = max(6, round(8 * sc))
        hint_x = (dx + dw - width) if side == "right" else dx
        hint_y = max(origin_y + 4, dy - height - gap)
        if screen_w > 0:
            hint_x = max(origin_x + 4, min(origin_x + screen_w - width - 4, hint_x))
        self._farm_timer_hint_native_rect = (int(hint_x), int(hint_y), int(width), int(height))
        if not getattr(self, "_farm_timer_hint_seen_session", False):
            self._persist_farm_dock_hint_seen()
        status_opacity = float(getattr(status_cfg, "opacity", 0.80))
        master_alpha = max(0.0, min(1.0, status_opacity))
        if sys.platform == "win32" and img is not None:
            user32 = _private_win32_dll("user32")
            surface = getattr(self, "_farm_timer_hint_layered_surface", None)
            if not getattr(self, "_farm_timer_hint_visible", False):
                hwnd, _ = _show_windows_overlay(
                    hint_root, user32, None, per_pixel_alpha=True, show_window=False, clickable=False,
                )
                _install_noactivate_wndproc(hwnd, user32, on_display_change=self._on_display_change)
                _apply_display_affinity(hwnd, self._effective_hud_exclude(status_cfg), user32)
                self._farm_timer_hint_native_hwnd = hwnd
                if surface is not None:
                    surface.commit(hwnd, img, int(hint_x), int(hint_y), alpha=master_alpha, content_key=cache_key)
                _reveal_windows_overlay(hint_root, hwnd, user32, clickable=False)
                self._farm_timer_hint_visible = True
            else:
                hwnd = getattr(self, "_farm_timer_hint_native_hwnd", None)
                if surface is not None and isinstance(hwnd, int) and hwnd > 0:
                    surface.commit(hwnd, img, int(hint_x), int(hint_y), alpha=master_alpha, content_key=cache_key)
        else:
            canvas.configure(width=width, height=height, background=tokens.surface)
            canvas.delete("all")
            canvas.create_rectangle(
                1, 1, width - 1, height - 1,
                fill=tokens.surface, outline=tokens.accent, width=max(1, round(sc)),
            )
            canvas.create_text(
                width // 2, height // 2, text=hint_text, fill=tokens.foreground,
                width=max(1, width - round(20 * sc)), justify="center",
                font=(getattr(self, "_ui_font_family", None) or "Segoe UI", -max(9, round(11 * sc)), "bold"),
            )
            try:
                hint_root.geometry(f"{width}x{height}+{int(hint_x)}+{int(hint_y)}")
            except Exception:
                return
            if not getattr(self, "_farm_timer_hint_visible", False):
                hint_root.deiconify()
                self._farm_timer_hint_visible = True
        if getattr(self, "_farm_timer_hint_after_id", None) is None:
            remaining_ms = max(1, round(max(0.0, until - cur_now) * 1000))
            root = getattr(self, "root", None)
            if root is not None and hasattr(root, "after"):
                try:
                    self._farm_timer_hint_after_id = root.after(remaining_ms, self._expire_farm_timer_hint)
                except Exception:
                    self._farm_timer_hint_after_id = None

    def _status_bar_hit_test(self, cx: int, cy: int) -> bool:
        """Accept click-to-wake ONLY while Auto-Hide Idle collapsed the Status Bar to Row 1."""
        if not bool(getattr(self, "_status_idle_collapsed", False)):
            return False
        rect = getattr(self, "_status_native_rect", None)
        if rect is None:
            return False
        _x, _y, w, h = rect
        return 0 <= cx <= w and 0 <= cy <= h

    def _schedule_status_bar_wake_click(self, _cx: int, _cy: int) -> None:
        if getattr(self, "_stopped", False):
            return
        root = getattr(self, "root", None)
        if is_tk_widget(root):
            self._pending_status_wake = True
            return
        if root is not None and hasattr(root, "after"):
            try:
                root.after(0, self._wake_status_idle)
                return
            except Exception:
                pass
        self._wake_status_idle()

    def _note_status_activity(
        self,
        *,
        event: ActivityEvent | None = None,
        now_mono: float | None = None,
        wake_orders: bool = True,
    ) -> bool:
        """Record fresh Event Ledger activity (or explicit click-to-wake) and wake matching Auto-Hide timers.

        Row 2 auto-hide wakes ONLY on Row 2 fauna commits; Row 3 auto-hide wakes ONLY
        on Row 3 gather commits; Master Auto-Hide wakes on any committed Event Ledger
        event or explicit user click-to-wake (never on menu/dialog/Alt-Tab/stamina ticks).
        """
        clock_fn = getattr(self, "_clock", None)
        now = float(now_mono) if now_mono is not None else float(clock_fn() if callable(clock_fn) else time.monotonic())
        if event is not None:
            etype = str(getattr(event, "event_type", "") or "")
            if etype in FAUNA_COIN_EVENT_TYPES:
                self._row2_last_activity_at = now
                self._row2_auto_hidden = False
            elif etype in GATHER_EVENT_TYPES or etype == "coin_pickup":
                self._row3_last_activity_at = now
                self._row3_auto_hidden = False
        self._status_idle_last_activity_at = now
        self._shared_hud_last_activity_at = now
        master_s = effective_master_auto_hide_seconds(getattr(self, "status_settings", None))
        if master_s > 0:
            self._status_idle_auto_hide_active_val = master_s
        if wake_orders or master_s > 0:
            self._orders_last_activity_at = now
            self._orders_idle_hidden = False
            self._checklist_last_activity_at = now
            self._checklist_idle_hidden = False
        was_collapsed = bool(getattr(self, "_status_idle_collapsed", False))
        if was_collapsed:
            self._status_idle_collapsed = False
            self._status_draw_key = None
        return was_collapsed

    def _wake_status_idle(self, *, now_mono: float | None = None) -> bool:
        """Expand the Status Bar after idle collapse without waking/expanding Orders Overlay."""
        woke = self._note_status_activity(now_mono=now_mono, wake_orders=False)
        if woke:
            self._rerender_visible_surfaces_for_settings()
        return woke

    def _farm_timer_hit_test(self, cx: int, cy: int) -> bool:
        """Return True if client coordinate ``(cx, cy)`` lands on any interactive dock button/chip."""
        for x1, y1, x2, y2 in getattr(self, "_farm_timer_hit_rects", {}).values():
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                return True
        return False

    def _farm_timer_action_at(self, cx: int, cy: int) -> str | None:
        for action_id, (x1, y1, x2, y2) in getattr(self, "_farm_timer_hit_rects", {}).items():
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                return action_id
        return None

    def _farm_timer_category_at(self, cx: int, cy: int) -> str | None:
        action = self._farm_timer_action_at(cx, cy)
        if action is None:
            return None
        if action.startswith("speed_cat:"):
            return action.split(":", 1)[1]
        if action in FARM_TIMER_CATEGORIES:
            return action
        return None

    def _schedule_farm_timer_client_click(self, cx: int, cy: int) -> None:
        """Dispatch Win32 WndProc click onto the Tk main thread without re-entering Tcl/Tk."""
        if getattr(self, "_stopped", False):
            return
        root = getattr(self, "root", None)
        if is_tk_widget(root):
            queue = getattr(self, "_pending_farm_clicks", None)
            if isinstance(queue, list):
                queue.append((int(cx), int(cy)))
            else:
                self._pending_farm_clicks = [(int(cx), int(cy))]
            return
        if root is not None and hasattr(root, "after"):
            try:
                root.after(0, lambda x=int(cx), y=int(cy): self._handle_farm_timer_client_click(x, y))
                return
            except Exception:
                pass
        self._handle_farm_timer_client_click(int(cx), int(cy))

    def _toggle_farm_goal_category(self, category: str) -> dict[str, dict[str, int | bool]] | None:
        """Toggle one fauna category in multi-select ``farm_goals`` and refresh HUD + settings."""
        norm = str(category or "").strip().casefold()
        if norm not in FARM_GOAL_CATEGORIES:
            return None
        status_cfg = getattr(self, "status_settings", None)
        if status_cfg is None:
            return None
        goals = normalize_farm_goals(getattr(status_cfg, "farm_goals", None))
        goals[norm] = {
            "enabled": not bool(goals[norm].get("enabled", False)),
            "target": normalize_session_goal_target(goals[norm].get("target", DEFAULT_FARM_GOAL_TARGET)),
        }
        any_enabled = any(bool(entry.get("enabled", False)) for entry in goals.values())
        updated_status = replace(
            status_cfg,
            farm_goals=goals,
            session_goal_enabled=any_enabled,
        )
        self.status_settings = updated_status
        if hasattr(self, "settings") and self.settings is not None:
            self.settings = replace(
                self.settings,
                farm_goals=goals,
                session_goal_enabled=any_enabled,
            )
        stamp_map = getattr(self, "_last_settings_stamp", None)
        for store, cfg in (
            (getattr(self, "_status_settings_store", None), self.status_settings),
            (getattr(self, "_settings_store", None), getattr(self, "settings", None)),
        ):
            if store is None or cfg is None:
                continue
            try:
                store.save(cfg)
                if isinstance(stamp_map, dict):
                    sig = settings_file_signature(store.path)
                    if sig is not None:
                        stamp_map[store.path] = sig
            except OSError:
                _LOG.debug("goal toggle settings save skipped", exc_info=True)
        self._status_draw_key = None
        self._rerender_visible_surfaces_for_settings()
        return goals

    def _handle_farm_timer_client_click(self, cx: int, cy: int) -> str | None:
        action = self._farm_timer_action_at(cx, cy)
        if action is None:
            return None
        self._note_status_activity()
        if getattr(self, "_farm_timer_hint_visible", False):
            self._expire_farm_timer_hint()
        if action == "speed_trigger":
            self._speed_menu_open = not bool(getattr(self, "_speed_menu_open", False))
            if self._speed_menu_open:
                self._goal_menu_open = False
                self._schedule_farm_timer_menu_auto_collapse()
            else:
                self._cancel_farm_timer_menu_auto_collapse()
            self._sync_farm_timer_dock()
            return action
        if action == "speed_running_stop":
            self._finalize_farm_timer()
            self._speed_menu_open = False
            self._cancel_farm_timer_menu_auto_collapse()
            self._sync_farm_timer_dock()
            return action
        if action.startswith("speed_cat:"):
            cat = action.split(":", 1)[1]
            self._speed_menu_open = False
            self._cancel_farm_timer_menu_auto_collapse()
            self._on_farm_timer_click(cat)
            return cat
        if action == "goal_trigger":
            self._goal_menu_open = not bool(getattr(self, "_goal_menu_open", False))
            if self._goal_menu_open:
                self._speed_menu_open = False
                self._schedule_farm_timer_menu_auto_collapse()
            else:
                self._cancel_farm_timer_menu_auto_collapse()
            self._sync_farm_timer_dock()
            return action
        if action.startswith("goal_cat:"):
            cat = action.split(":", 1)[1]
            self._toggle_farm_goal_category(cat)
            if bool(getattr(self, "_goal_menu_open", False)):
                self._schedule_farm_timer_menu_auto_collapse()
            return action
        if action in FARM_TIMER_CATEGORIES:
            self._on_farm_timer_click(action)
            return action
        return None

    def _persist_farm_timer_run(self, run: FarmTimerCompletedRun | None) -> bool:
        if run is None:
            return False
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        recorder = getattr(history, "record_farm_timer", None)
        if history is None or session is None or not callable(recorder):
            return False
        if run.duration_seconds < 0.5 and run.caught_count == 0:
            return False
        active_uid = getattr(self, "_active_uid", None)
        try:
            recorder(
                session,
                category=run.category,
                started_at=run.started_at,
                ended_at=run.ended_at,
                duration_seconds=run.duration_seconds,
                caught_count=run.caught_count,
                uid=active_uid,
            )
            return True
        except Exception:
            _LOG.debug("farm timer run persistence skipped", exc_info=True)
            return False

    def _finalize_farm_timer(self, *, ended_at_override: datetime | None = None) -> FarmTimerCompletedRun | None:
        controller = getattr(self, "_farm_timer_controller", None)
        if controller is None or controller.active_category is None:
            return None
        now_wall = ended_at_override if ended_at_override is not None else utcnow()
        now_mono = self._now_monotonic()
        if ended_at_override is not None and controller.started_at is not None:
            wall_dur = max(0.0, (ended_at_override - controller.started_at).total_seconds())
            if controller.started_monotonic is not None:
                now_mono = controller.started_monotonic + wall_dur
        run = controller.finish(now_wall=now_wall, now_monotonic=now_mono)
        self._persist_farm_timer_run(run)
        self._farm_timer_last_tick_sec = None
        return run

    def _on_farm_timer_click(self, category: str) -> FarmTimerCompletedRun | None:
        """Toggle or switch one of the 3 fauna stopwatches without stealing game focus."""
        self._note_status_activity()
        controller = getattr(self, "_farm_timer_controller", None)
        if controller is None:
            controller = self._farm_timer_controller = FarmTimerController()
        completed = controller.toggle(
            category,
            now_wall=utcnow(),
            now_monotonic=self._now_monotonic(),
        )
        if completed is not None:
            self._persist_farm_timer_run(completed)
        self._farm_timer_last_tick_sec = None
        self._sync_farm_timer_dock()
        return completed

    def _sync_farm_timer_dock(self, layout: OverlayLayout | None = None, *, now: float | None = None) -> None:
        """Farm Timers / Session Goal side dock is retired; keep hidden cleanly."""
        self._speed_menu_open = False
        self._goal_menu_open = False
        self._cancel_farm_timer_menu_auto_collapse()
        self._farm_timer_hint_requested = False
        self._farm_timer_hint_until = 0.0
        if getattr(self, "_farm_timer_visible", False):
            self._hide_farm_timer_dock()
        if getattr(self, "_farm_timer_hint_visible", False):
            self._hide_farm_timer_hint()
        return

        if layout is None:
            last = getattr(self, "_last_view", None)
            layout = last[0] if (last is not None and last[0] is not None) else None
        scale = float(layout.scale if layout is not None else getattr(self, "_card_scale", 1.0))
        origin_x = int(layout.origin[0]) if layout is not None else 0
        origin_y = int(layout.origin[1]) if layout is not None else 0
        screen_w = int(layout.screen_width) if layout is not None else 1920

        controller = getattr(self, "_farm_timer_controller", None)
        active_cat = controller.active_category if (controller is not None and show_speed) else None
        now_mono = self._now_monotonic() if now is None else float(now)
        ui_locale = self._active_app_language()
        elapsed_txt, _pace_txt = (
            controller.active_display_parts(now_mono, locale=ui_locale)
            if (controller is not None and active_cat is not None)
            else ("", "")
        )
        side = normalize_farm_timer_side(getattr(status_cfg, "farm_timer_side", DEFAULT_FARM_TIMER_SIDE))
        status_tokens = resolve_theme(getattr(status_cfg, "theme", "system"))
        asset_root = getattr(self, "_asset_root", None)

        raw_goals = getattr(status_cfg, "farm_goals", None)
        last_view = getattr(self, "_last_view", None)
        view_obj = last_view[1] if (last_view is not None and len(last_view) >= 2) else None
        counts_map: dict[str, Any] = {}
        if view_obj is not None:
            counts_map.update(dict(getattr(view_obj, "activity_counts", {}) or {}))
            sections = getattr(view_obj, "status_sections", None)
            if sections is not None:
                counts_map.update(dict(getattr(sections, "fauna_counts", {}) or {}))
        goal_progs = compute_farm_goals(raw_goals, counts=counts_map, locale=ui_locale)
        enabled_goal_cats = tuple(gp.metric for gp in goal_progs)
        completed_goal_cats = tuple(gp.metric for gp in goal_progs if gp.completed)
        speed_menu_open = bool(getattr(self, "_speed_menu_open", False)) and show_speed
        goal_menu_open = bool(getattr(self, "_goal_menu_open", False)) and show_goal

        dw, dh, items, hit_rects = plan_hud_dock(
            scale=scale,
            side=side,
            show_speed=show_speed,
            show_goal=show_goal,
            speed_active_category=active_cat,
            speed_elapsed_text=elapsed_txt,
            speed_menu_open=speed_menu_open,
            goal_menu_open=goal_menu_open,
            goal_enabled_categories=enabled_goal_cats,
            goal_completed_categories=completed_goal_cats,
            asset_root=asset_root,
            locale=ui_locale,
        )
        self._farm_timer_hit_rects = hit_rects

        sx, sy, sw, sh = status_rect
        cur_bottom = getattr(self, "_status_anim_bottom_y", None)
        anchor_bottom = round(cur_bottom) if cur_bottom is not None else (sy + sh)
        gap = max(5, round(8.0 * scale))
        dx = (sx - gap - dw) if side == "left" else (sx + sw + gap)
        if screen_w > 0:
            dx = max(origin_x + 4, min(origin_x + screen_w - dw - 4, dx))
        dy = max(origin_y + 4, anchor_bottom - dh)
        self._farm_timer_native_rect = (int(dx), int(dy), int(dw), int(dh))

        cache_key = (
            dw, dh, show_speed, show_goal, active_cat, elapsed_txt,
            speed_menu_open, goal_menu_open, enabled_goal_cats, completed_goal_cats,
            side, status_tokens, round(scale, 3), ui_locale,
        )
        if cache_key != getattr(self, "_farm_timer_layered_key", None) or getattr(self, "_farm_timer_layered_image", None) is None:
            img = render_hud_dock_image(
                dw, dh, items, status_tokens,
                scale=scale,
                asset_root=asset_root,
                locale=ui_locale,
                transparent_outer=True,
            )
            self._farm_timer_layered_image = img
            self._farm_timer_layered_key = cache_key

        img = getattr(self, "_farm_timer_layered_image", None)
        status_opacity = float(getattr(status_cfg, "opacity", 0.80))
        master_alpha = max(0.0, min(1.0, status_opacity))

        if sys.platform == "win32" and img is not None:
            user32 = _private_win32_dll("user32")
            surface = getattr(self, "_farm_timer_layered_surface", None)
            if not getattr(self, "_farm_timer_visible", False):
                want_ct = not self._is_hud_alt_active(user32)
                hwnd, _ = _show_windows_overlay(
                    ft_root, user32, None, per_pixel_alpha=True, show_window=False, clickable=not want_ct,
                )
                _install_noactivate_wndproc(
                    hwnd,
                    user32,
                    on_display_change=self._on_display_change,
                    hit_test_client=self._farm_timer_hit_test,
                    on_client_click=self._schedule_farm_timer_client_click,
                    require_alt=True,
                    is_alt_active=lambda u=user32: self._is_hud_alt_active(u),
                )
                _apply_display_affinity(
                    hwnd,
                    self._effective_hud_exclude(status_cfg),
                    user32,
                )
                self._farm_timer_native_hwnd = hwnd
                self._farm_timer_per_pixel_active = True
                if surface is not None:
                    surface.commit(hwnd, img, int(dx), int(dy), alpha=master_alpha, content_key=cache_key)
                _reveal_windows_overlay(ft_root, hwnd, user32, clickable=True)
                _hide_layered_child_hwnds(hwnd, user32)
                _set_farm_timer_clickthrough(hwnd, clickthrough=want_ct, user32=user32)
                self._farm_timer_alt_clickthrough_state = want_ct
                self._farm_timer_visible = True
            else:
                hwnd = getattr(self, "_farm_timer_native_hwnd", None)
                if surface is not None and isinstance(hwnd, int) and hwnd > 0:
                    surface.commit(hwnd, img, int(dx), int(dy), alpha=master_alpha, content_key=cache_key)
                    self._sync_farm_timer_alt_state(user32)
        else:
            ft_root.geometry(f"{dw}x{dh}+{int(dx)}+{int(dy)}")
            if hasattr(self, "_farm_timer_canvas"):
                self._farm_timer_canvas.configure(width=dw, height=dh)
            if not getattr(self, "_farm_timer_visible", False):
                ft_root.deiconify()
                self._farm_timer_visible = True
        if getattr(self, "_farm_timer_hint_requested", False):
            self._sync_farm_timer_hint(
                int(dx), int(dy), int(dw), int(dh),
                scale=scale, side=side, status_cfg=status_cfg,
                origin_x=origin_x, origin_y=origin_y, screen_w=screen_w,
                now=now_mono,
            )
        if active_cat is not None and controller is not None:
            self._farm_timer_last_tick_sec = int(controller.elapsed(now_mono))


    def _record_orders_file_stamp(self) -> None:
        mgr = getattr(self, "_order_manager", None)
        if mgr is None:
            self._last_orders_file_stamp = None
            return
        try:
            st = mgr.store.path.stat()
            self._last_orders_file_stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._last_orders_file_stamp = None

    def reload_orders(self, *, force: bool = False) -> bool:
        """Cheaply watch ``orders.json`` mtime/size for external edits (ManagerWindow <-> Overlay)."""
        mgr = getattr(self, "_order_manager", None)
        if mgr is None:
            return False
        path = mgr.store.path
        try:
            st = path.stat()
            stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if not force and stamp == getattr(self, "_last_orders_file_stamp", None):
            return False
        self._last_orders_file_stamp = stamp
        try:
            mgr.reload()
        except Exception:
            _LOG.debug("orders.json reload failed", exc_info=True)
            return False
        ctrl = getattr(self, "_orders_controller", None)
        if ctrl is not None and mgr.active_order is not None:
            ctrl.dismiss_completed_banner()
        self._orders_layered_key = None
        self._sync_orders_overlay()
        return True

    def _ingest_order_event(self, event: ActivityEvent) -> None:
        """Feed accepted fauna events into OrderManager in parallel without affecting Status/Activity."""
        mgr = getattr(self, "_order_manager", None)
        if mgr is None:
            return
        self.reload_orders(force=False)
        try:
            result = mgr.ingest_event(event)
        except Exception:
            _LOG.debug("OrderManager.ingest_event failed", exc_info=True)
            return
        self._record_orders_file_stamp()
        ctrl = getattr(self, "_orders_controller", None)
        if result.order_completed and result.completed_snapshot is not None:
            hist = getattr(self, "_history", None)
            if hist is not None and hasattr(hist, "flush"):
                try:
                    hist.flush(checkpoint=False)
                except Exception:
                    pass
            if ctrl is not None:
                ctrl.set_completed_banner(result.completed_snapshot)
            self._maybe_play_order_complete_chime(result.completed_snapshot.order_id)
        if result.applied or result.order_completed:
            self._orders_layered_key = None
            self._sync_orders_overlay()

    def _maybe_play_order_complete_chime(self, order_id: str, *, play_fn=None) -> bool:
        """Play the gentle Order Complete Chime exactly once per completed order."""
        oid = str(order_id or "").strip()
        played_ids = getattr(self, "_chime_played_order_ids", None)
        if played_ids is None:
            played_ids = set()
            self._chime_played_order_ids = played_ids
        if oid and oid in played_ids:
            return False
        cfg = getattr(self, "status_settings", None) or getattr(self, "settings", None)
        enabled = True if cfg is None else bool(getattr(cfg, "order_complete_sound_enabled", True))
        if not enabled:
            return False
        tone = str(getattr(cfg, "order_complete_sound_tone", "soft_bell") if cfg is not None else "soft_bell")
        volume = int(getattr(cfg, "order_complete_sound_volume", 60) if cfg is not None else 60)
        if oid:
            played_ids.add(oid)
        try:
            from .sound import play_order_complete_chime

            return bool(play_order_complete_chime(tone=tone, volume=volume, enabled=True, play_fn=play_fn))
        except Exception:
            return False

    def _reconcile_refined_order_event(self, prev_event: ActivityEvent, refined: ActivityEvent) -> None:
        """Reconcile Orders when an accepted event is refined in place (e.g. crop -> fish)."""
        mgr = getattr(self, "_order_manager", None)
        if mgr is None:
            return
        self.reload_orders(force=False)
        try:
            reconcile_fn = getattr(mgr, "reconcile_refined_event", None)
            if callable(reconcile_fn):
                result = reconcile_fn(prev_event, refined)
            else:
                result = mgr.ingest_event(refined)
        except Exception:
            _LOG.debug("OrderManager.reconcile_refined_event failed", exc_info=True)
            return
        self._record_orders_file_stamp()
        ctrl = getattr(self, "_orders_controller", None)
        if result.order_completed and result.completed_snapshot is not None:
            hist = getattr(self, "_history", None)
            if hist is not None and hasattr(hist, "flush"):
                try:
                    hist.flush(checkpoint=False)
                except Exception:
                    pass
            if ctrl is not None:
                ctrl.set_completed_banner(result.completed_snapshot)
            self._maybe_play_order_complete_chime(result.completed_snapshot.order_id)
        if result.applied or result.order_completed:
            self._orders_layered_key = None
            self._sync_orders_overlay()

    def _suspend_orders_for_shutdown(self) -> None:
        """Freeze active elapsed duration on game close / app exit without resetting any order."""
        mgr = getattr(self, "_order_manager", None)
        if mgr is None:
            return
        try:
            mgr.suspend_for_shutdown()
            self._record_orders_file_stamp()
        except Exception:
            _LOG.debug("OrderManager.suspend_for_shutdown skipped", exc_info=True)

    def _orders_hit_test(self, cx: int, cy: int) -> bool:
        rect = getattr(self, "_orders_native_rect", None)
        if rect is None:
            return False
        return 0 <= int(cx) < int(rect[2]) and 0 <= int(cy) < int(rect[3])

    def _effective_orders_alt_active(self, user32=None, *, now: float | None = None) -> bool:
        """Return Alt/HUD-interact state for Orders Overlay with 220ms UIPI anti-flicker grace.

        Under Windows UIPI (elevated PetitPlanet.exe), ``GetClipCursor`` /
        ``GetCursorInfo`` can dip False for a single tick during cursor swaps or
        layered-window updates. Holding the unlocked state for ~220ms (and locking
        it while dragging or holding a mouse button press inside Orders Overlay)
        prevents rapid clickthrough / expanded <-> collapsed flicker.
        """
        now_mono = self._now_monotonic() if now is None else float(now)
        ctrl = getattr(self, "_orders_controller", None)
        pressed_or_dragging = bool(
            (ctrl is not None and (ctrl.dragging or getattr(ctrl, "_pressed_button", None) is not None))
            or bool(getattr(self, "_checklist_dragging", False))
            or bool(getattr(self, "_checklist_drag_pending", False))
        )
        raw_alt = self._is_hud_alt_active(user32)
        if raw_alt:
            self._orders_alt_last_true_mono = now_mono
            return True
        if pressed_or_dragging:
            uipi_blocked = self._uipi_cursor_fallback_needed()
            if uipi_blocked or _win32_lbutton_is_down(user32):
                return True
        was_unlocked = bool(
            (ctrl is not None and ctrl.alt_hover)
            or bool(getattr(self, "_checklist_alt_hover", False))
            or getattr(self, "_orders_alt_clickthrough_state", None) is False
            or getattr(self, "_checklist_alt_clickthrough_state", None) is False
        )
        if was_unlocked:
            last_true = float(getattr(self, "_orders_alt_last_true_mono", -999.0))
            grace_s = float(getattr(self, "_ORDERS_ALT_GRACE_SECONDS", 0.22))
            if (now_mono - last_true) < grace_s:
                return True
        return False

    def _orders_pointer_in_expanded_rect(
        self,
        pos: tuple[int, int] | None = None,
        *,
        pad_px: int | None = None,
    ) -> bool:
        """Check whether the screen cursor is strictly inside Orders Overlay.

        When collapsed (``alt_hover=False``), requires cursor strictly inside the
        Orders rect (0px padding) so hovering Status Bar or outside never expands
        Orders. When already expanded (``alt_hover=True``), applies 12px outer
        padding so edge jitter never bounces expanded <-> collapsed.
        """
        rect = getattr(self, "_orders_native_rect", None)
        if rect is None or int(rect[2]) <= 0 or int(rect[3]) <= 0:
            return False
        pt = pos if pos is not None else (_win32_cursor_pos() if sys.platform == "win32" else None)
        if pt is None:
            return False
        ctrl = getattr(self, "_orders_controller", None)
        if pad_px is None:
            pad = (
                int(getattr(self, "_ORDERS_EXPANDED_HOVER_PAD_PX", 12))
                if (ctrl is not None and ctrl.alt_hover)
                else 0
            )
        else:
            pad = max(0, int(pad_px))
        px, py = int(pt[0]), int(pt[1])
        rx, ry, rw, rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
        return (rx - pad) <= px < (rx + rw + pad) and (ry - pad) <= py < (ry + rh + pad)

    def _enqueue_orders_event(self, kind: str, cx: int, cy: int, sx: int, sy: int) -> None:
        events = getattr(self, "_pending_orders_events", None)
        if isinstance(events, list):
            if kind == "move" and events and events[-1][0] in ("move", "leave"):
                events[-1] = (kind, int(cx), int(cy), int(sx), int(sy))
            elif kind == "leave" and events and events[-1][0] == "leave":
                return
            else:
                events.append((kind, int(cx), int(cy), int(sx), int(sy)))

    def _schedule_orders_leave_debounce(self) -> None:
        self._cancel_after("_orders_leave_after_id")
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after") and not getattr(self, "_stopped", False):
            try:
                delay_ms = max(225, int(round(float(HOVER_LEAVE_DEBOUNCE_SECONDS) * 1000.0)) + 10)
                self._orders_leave_after_id = root.after(delay_ms, self._on_orders_leave_debounce)
            except Exception:
                self._orders_leave_after_id = None

    def _on_orders_leave_debounce(self) -> None:
        self._orders_leave_after_id = None
        if getattr(self, "_stopped", False):
            return
        ctrl = getattr(self, "_orders_controller", None)
        if ctrl is None or not ctrl.alt_hover or ctrl.is_pressed_or_dragging:
            return
        is_alt = self._effective_orders_alt_active() if sys.platform == "win32" else True
        inside = self._orders_pointer_in_expanded_rect()
        if ctrl.poll_hover_leave(self._now_monotonic(), pointer_inside=inside, alt_down=is_alt):
            self._cancel_after("_orders_confirm_after_id")
            self._orders_hover_anchor = None
            self._orders_last_hover_pos = None
            self._sync_orders_overlay()

    def _schedule_orders_confirm_timeout(self) -> None:
        self._cancel_after("_orders_confirm_after_id")
        root = getattr(self, "root", None)
        if root is not None and hasattr(root, "after") and not getattr(self, "_stopped", False):
            try:
                self._orders_confirm_after_id = root.after(3050, self._on_orders_confirm_timeout)
            except Exception:
                self._orders_confirm_after_id = None

    def _on_orders_confirm_timeout(self) -> None:
        self._orders_confirm_after_id = None
        if getattr(self, "_stopped", False):
            return
        ctrl = getattr(self, "_orders_controller", None)
        if ctrl is not None and ctrl.expire_confirm(self._now_monotonic()):
            self._sync_orders_overlay()

    def _persist_orders_overlay_position(self, rel_x: float, rel_y: float) -> None:
        rx = normalize_orders_overlay_rel_coord(rel_x)
        ry = normalize_orders_overlay_rel_coord(rel_y)
        status_cfg = getattr(self, "status_settings", None)
        if status_cfg is None:
            return
        updated = replace(status_cfg, orders_overlay_rel_x=rx, orders_overlay_rel_y=ry)
        store = getattr(self, "_status_settings_store", None)
        if store is not None:
            try:
                updated = store.save(updated)
                stamp_map = getattr(self, "_last_settings_stamp", None)
                if isinstance(stamp_map, dict):
                    sig = settings_file_signature(store.path)
                    if sig is not None:
                        stamp_map[store.path] = sig
            except Exception:
                _LOG.debug("Failed to persist Orders Overlay position", exc_info=True)
        self.status_settings = updated

    def _orders_layout_context(self, layout: OverlayLayout | None = None) -> dict[str, Any]:
        if layout is None:
            last = getattr(self, "_last_view", None)
            layout = last[0] if (last is not None and last[0] is not None) else None
        if layout is None:
            return {
                "origin": (0, 0),
                "screen_width": 1920,
                "screen_height": 1080,
                "scale": float(getattr(self, "_card_scale", 1.0)),
                "scene_rect": None,
                "work_rect": None,
                "top_right_menu_bottom": None,
                "activity_area_top": None,
                "activity_area_right": None,
            }
        scene_tuple = (
            (layout.scene_rect.x, layout.scene_rect.y, layout.scene_rect.width, layout.scene_rect.height)
            if layout.scene_rect is not None
            else None
        )
        activity_top = int(layout.panel.y) if (layout.panel is not None and layout.panel.height > 0) else None
        activity_right = int(layout.panel.right) if (layout.panel is not None and layout.panel.width > 0) else None
        return {
            "origin": (int(layout.origin[0]), int(layout.origin[1])),
            "screen_width": int(layout.screen_width),
            "screen_height": int(layout.screen_height),
            "scale": float(layout.scale),
            "scene_rect": scene_tuple,
            "work_rect": None,
            "top_right_menu_bottom": None,
            "activity_area_top": activity_top,
            "activity_area_right": activity_right,
        }

    def _execute_orders_action(self, action_id: str) -> bool:
        """Execute an Orders Overlay button action without touching Status Bar or Event Ledger."""
        mgr = getattr(self, "_order_manager", None)
        ctrl = getattr(self, "_orders_controller", None)
        if mgr is None or ctrl is None:
            return False
        self.reload_orders(force=False)
        prev_auto_save = bool(getattr(mgr, "auto_save", True))
        mutated = False
        try:
            if hasattr(mgr, "auto_save"):
                mgr.auto_save = False
            if action_id in ("start", "next"):
                ctrl.dismiss_completed_banner()
                mgr.start_next_order()
                mutated = True
            elif action_id == "pause":
                mgr.pause_active_order()
                mutated = True
            elif action_id == "resume":
                mgr.resume_active_order()
                mutated = True
            elif action_id == "reset":
                mgr.reset_active_order_counts()
                mutated = True
            elif action_id == "cancel":
                mgr.cancel_order()
                mutated = True
            elif action_id == "done":
                ctrl.dismiss_completed_banner()
            else:
                return False
        except Exception:
            _LOG.debug("Orders Overlay action %s skipped", action_id, exc_info=True)
            return False
        finally:
            if hasattr(mgr, "auto_save"):
                mgr.auto_save = prev_auto_save
        self._cancel_after("_orders_confirm_after_id")
        self._orders_layered_key = None
        self._orders_committed_state = None
        self._sync_orders_overlay()
        if mutated and prev_auto_save:
            try:
                mgr.save()
            except Exception:
                _LOG.debug("Orders Overlay deferred save skipped", exc_info=True)
        self._record_orders_file_stamp()
        return True

    @property
    def _orders_drag_active(self) -> bool:
        ctrl = getattr(self, "_orders_controller", None)
        return bool(ctrl is not None and ctrl.dragging)

    def _capture_orders_hover_anchor(self) -> None:
        """Pin the current Orders Overlay anchor so minimal -> expanded never shifts under the cursor."""
        rect = getattr(self, "_orders_native_rect", None)
        if rect is None or int(rect[2]) <= 0 or int(rect[3]) <= 0:
            return
        status_cfg = getattr(self, "status_settings", None)
        rel_x = normalize_orders_overlay_rel_coord(getattr(status_cfg, "orders_overlay_rel_x", None))
        rel_y = normalize_orders_overlay_rel_coord(getattr(status_cfg, "orders_overlay_rel_y", None))
        rx, ry, rw, _rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
        if rel_x is not None and rel_y is not None:
            self._orders_hover_anchor = ("top_left", rx, ry)
        else:
            self._orders_hover_anchor = ("top_right", rx + rw, ry)

    def _handle_orders_event(
        self,
        kind: str,
        cx: int,
        cy: int,
        sx: int,
        sy: int,
        *,
        alt_down: bool | None = None,
        now: float | None = None,
    ) -> str | None:
        """Process one hover/drag/click event on the Tk main thread."""
        ctrl = getattr(self, "_orders_controller", None)
        if ctrl is None or getattr(self, "_stopped", False):
            return None
        now_mono = self._now_monotonic() if now is None else float(now)
        is_alt = self._effective_orders_alt_active(now=now_mono) if alt_down is None else bool(alt_down)
        rect = getattr(self, "_orders_native_rect", None) or (0, 0, 240, 80)

        if kind == "move":
            if ctrl.dragging:
                moved = ctrl.on_drag_move(sx, sy, alt_down=is_alt)
                if moved is not None:
                    self._sync_orders_overlay(now=now_mono)
                    return "drag_move"
                self._commit_orders_drag_pos()
                self._sync_orders_overlay(now=now_mono)
                return "drag_end"
            promoted = ctrl.maybe_promote_button_drag(sx, sy, alt_down=is_alt)
            if promoted is not None:
                self._sync_orders_overlay(now=now_mono)
                return "drag_move"
            if is_alt and not ctrl.alt_hover and not (0 <= int(cx) < int(rect[2]) and 0 <= int(cy) < int(rect[3])):
                return None
            self._cancel_after("_orders_leave_after_id")
            was_hover = bool(ctrl.alt_hover)
            if ctrl.on_alt_hover_move(
                cx,
                cy,
                button_rects=getattr(self, "_orders_button_rects", {}),
                alt_down=is_alt,
                now=now_mono,
            ):
                if not was_hover and ctrl.alt_hover:
                    self._capture_orders_hover_anchor()
                elif not ctrl.alt_hover:
                    self._orders_hover_anchor = None
                    self._orders_last_hover_pos = None
                self._sync_orders_overlay(now=now_mono)
                return "hover"
            return None

        if kind == "leave":
            if ctrl.is_pressed_or_dragging:
                return None
            if is_alt and self._orders_pointer_in_expanded_rect():
                ctrl.cancel_hover_leave()
                self._cancel_after("_orders_leave_after_id")
                return None
            if ctrl.schedule_hover_leave(now_mono, alt_down=is_alt):
                self._cancel_after("_orders_leave_after_id")
                self._cancel_after("_orders_confirm_after_id")
                self._orders_hover_anchor = None
                self._orders_last_hover_pos = None
                self._sync_orders_overlay(now=now_mono)
                return "leave"
            if ctrl.leave_pending_until is not None:
                self._schedule_orders_leave_debounce()
                return "leave_pending"
            return None

        if kind == "down":
            res = ctrl.on_mouse_down(
                cx,
                cy,
                sx,
                sy,
                win_x=int(rect[0]),
                win_y=int(rect[1]),
                header_rect=getattr(self, "_orders_header_rect", (0, 0, 0, 0)),
                button_rects=getattr(self, "_orders_button_rects", {}),
                alt_down=is_alt,
                now=now_mono,
                card_rect=(0, 0, int(rect[2]), int(rect[3])),
            )
            if res == "drag_start":
                self._orders_hover_anchor = ("top_left", int(rect[0]), int(rect[1]))
                self._sync_orders_overlay(now=now_mono)
            return res

        if kind == "up":
            outcome, action_id = ctrl.on_mouse_up(
                cx,
                cy,
                button_rects=getattr(self, "_orders_button_rects", {}),
                alt_down=is_alt,
                now=now_mono,
                sx=sx,
                sy=sy,
            )
            if outcome == "drag_end":
                self._commit_orders_drag_pos()
                self._sync_orders_overlay(now=now_mono)
                return "drag_end"
            if outcome == "armed":
                self._schedule_orders_confirm_timeout()
                self._orders_layered_key = None
                self._orders_committed_state = None
                self._sync_orders_overlay(now=now_mono)
                return f"armed:{action_id}"
            if outcome == "execute" and action_id is not None:
                self._execute_orders_action(action_id)
                return f"execute:{action_id}"
            self._sync_orders_overlay(now=now_mono)
            return outcome

        if kind == "cancel_drag":
            if ctrl.dragging:
                if getattr(ctrl, "drag_moved", False) and ctrl.drag_preview_pos is not None:
                    self._commit_orders_drag_pos()
                ctrl.cancel_drag(preserve_pressed=True)
                self._sync_orders_overlay(now=now_mono)
                return "cancel_drag"
            if ctrl.cancel_drag(preserve_pressed=True):
                self._sync_orders_overlay(now=now_mono)
                return "cancel_drag"
            return None

        return None

    def _commit_orders_drag_pos(self) -> None:
        ctrl = getattr(self, "_orders_controller", None)
        if ctrl is None or ctrl.drag_preview_pos is None:
            return
        px, py = ctrl.drag_preview_pos
        ctrl.drag_preview_pos = None
        rect = getattr(self, "_orders_native_rect", None)
        cw = int(rect[2]) if rect is not None else 240
        ch = int(rect[3]) if rect is not None else 80
        ctx = self._orders_layout_context()
        cx, cy = clamp_orders_overlay_pos(
            px,
            py,
            client_origin=ctx["origin"],
            client_width=ctx["screen_width"],
            client_height=ctx["screen_height"],
            card_width=cw,
            card_height=ch,
            scale=ctx["scale"],
            scene_rect=ctx["scene_rect"],
            work_rect=ctx["work_rect"],
        )
        if ctrl.alt_hover:
            self._orders_hover_anchor = ("top_left", cx, cy)
        rel_x, rel_y = screen_pos_to_orders_rel(
            cx,
            cy,
            client_origin=ctx["origin"],
            client_width=ctx["screen_width"],
            client_height=ctx["screen_height"],
            card_width=cw,
            card_height=ch,
            scale=ctx["scale"],
            scene_rect=ctx["scene_rect"],
            work_rect=ctx["work_rect"],
        )
        self._persist_orders_overlay_position(rel_x, rel_y)

    def _sync_orders_alt_state(self, user32=None) -> bool | None:
        """Toggle ``WS_EX_TRANSPARENT`` on Orders Overlay strictly on Alt transitions.

        Uses 220ms UIPI unlock hysteresis so transient 1-tick cursor/clip glitches
        never bounce ``WS_EX_TRANSPARENT`` or collapse/re-expand Orders Overlay.
        Strictly requires the cursor inside the Orders Overlay rect (never Status Bar)
        to expand ``alt_hover``.
        """
        if (
            sys.platform != "win32"
            or not getattr(self, "_orders_visible", False)
            or not isinstance(getattr(self, "_orders_native_hwnd", None), int)
            or self._orders_native_hwnd <= 0
        ):
            return None
        now_mono = self._now_monotonic()
        alt_down = self._effective_orders_alt_active(user32, now=now_mono)
        ctrl = getattr(self, "_orders_controller", None)
        dragging = bool(ctrl is not None and ctrl.dragging)
        pressed_or_dragging = bool(ctrl is not None and ctrl.is_pressed_or_dragging)
        want_ct = not (alt_down or pressed_or_dragging)
        prev_ct = getattr(self, "_orders_alt_clickthrough_state", None)
        if prev_ct != want_ct:
            _set_farm_timer_clickthrough(self._orders_native_hwnd, clickthrough=want_ct, user32=user32)
            self._orders_alt_clickthrough_state = want_ct
            _LOG.info("orders_overlay clickthrough=%s alt_down=%s dragging=%s", want_ct, alt_down, dragging)
        if ctrl is not None:
            if not want_ct and alt_down and not dragging:
                pos = _win32_cursor_pos(user32)
                if pos is not None:
                    inside = self._orders_pointer_in_expanded_rect(pos)
                    if inside:
                        ctrl.cancel_hover_leave()
                        self._cancel_after("_orders_leave_after_id")
                        if (not ctrl.alt_hover) or (pos != getattr(self, "_orders_last_hover_pos", None)):
                            self._orders_last_hover_pos = pos
                            rect = getattr(self, "_orders_native_rect", None) or (0, 0, 0, 0)
                            self._handle_orders_event(
                                "move",
                                pos[0] - int(rect[0]),
                                pos[1] - int(rect[1]),
                                pos[0],
                                pos[1],
                                alt_down=True,
                                now=now_mono,
                            )
                    elif ctrl.alt_hover and not pressed_or_dragging:
                        if ctrl.leave_pending_until is None:
                            self._handle_orders_event("leave", 0, 0, pos[0], pos[1], alt_down=True, now=now_mono)
                        elif ctrl.poll_hover_leave(now_mono, pointer_inside=False, alt_down=True):
                            self._cancel_after("_orders_leave_after_id")
                            self._cancel_after("_orders_confirm_after_id")
                            self._orders_hover_anchor = None
                            self._orders_last_hover_pos = None
                            self._sync_orders_overlay(now=now_mono)
            elif want_ct and not pressed_or_dragging and ctrl.alt_hover:
                if ctrl.on_hover_leave(now_mono):
                    self._cancel_after("_orders_leave_after_id")
                    self._cancel_after("_orders_confirm_after_id")
                    self._orders_hover_anchor = None
                    self._orders_last_hover_pos = None
                    self._sync_orders_overlay(now=now_mono)
        return want_ct

    def _drain_orders_wndproc_event(self, kind: str, cx: int, cy: int, sx: int, sy: int) -> str | None:
        if kind == "down":
            if getattr(self, "_orders_down_handled", False):
                return None
            self._orders_down_handled = True
            self._orders_up_handled = False
            self._alt_lbtn_target = "orders"
            return self._handle_orders_event(kind, cx, cy, sx, sy)
        if kind == "up":
            if getattr(self, "_orders_up_handled", False):
                return None
            self._orders_up_handled = True
            res = self._handle_orders_event(kind, cx, cy, sx, sy)
            if not getattr(self, "_alt_lbtn_was_down", False):
                self._orders_down_handled = False
                self._orders_up_handled = False
                if getattr(self, "_alt_lbtn_target", None) == "orders":
                    self._alt_lbtn_target = None
            return res
        return self._handle_orders_event(kind, cx, cy, sx, sy)

    def _drain_checklist_wndproc_event(self, kind: str, cx: int, cy: int, sx: int, sy: int) -> None:
        if kind == "down":
            if getattr(self, "_checklist_down_handled", False):
                return
            self._checklist_down_handled = True
            self._checklist_up_handled = False
            self._alt_lbtn_target = "checklist"
            self._handle_checklist_event(kind, cx, cy, sx, sy)
            return
        if kind == "up":
            if getattr(self, "_checklist_up_handled", False):
                return
            self._checklist_up_handled = True
            self._handle_checklist_event(kind, cx, cy, sx, sy)
            if not getattr(self, "_alt_lbtn_was_down", False):
                self._checklist_down_handled = False
                self._checklist_up_handled = False
                if getattr(self, "_alt_lbtn_target", None) == "checklist":
                    self._alt_lbtn_target = None
            return
        self._handle_checklist_event(kind, cx, cy, sx, sy)

    def _poll_alt_lbutton_fallback(self, user32=None, *, now: float | None = None) -> str | None:
        if sys.platform != "win32" or getattr(self, "_stopped", False):
            return None
        ord_vis = bool(getattr(self, "_orders_visible", False))
        chk_vis = bool(getattr(self, "_checklist_visible", False))
        if not (ord_vis or chk_vis):
            self._alt_lbtn_was_down = False
            self._alt_lbtn_target = None
            self._orders_down_handled = False
            self._orders_up_handled = False
            self._checklist_down_handled = False
            self._checklist_up_handled = False
            return None
        now_mono = self._now_monotonic() if now is None else float(now)
        alt_now = self._effective_orders_alt_active(user32, now=now_mono)
        was_down = bool(getattr(self, "_alt_lbtn_was_down", False))
        if not alt_now and not was_down:
            self._orders_down_handled = False
            self._orders_up_handled = False
            self._checklist_down_handled = False
            self._checklist_up_handled = False
            self._alt_lbtn_target = None
            return None
        lbtn_now = _win32_lbutton_is_down(user32)
        if lbtn_now and not was_down:
            self._alt_lbtn_was_down = True
            if getattr(self, "_orders_down_handled", False) or getattr(self, "_checklist_down_handled", False):
                return "dedup_down"
            if not alt_now:
                return None
            pos = _win32_cursor_pos(user32)
            if pos is None:
                return None
            sx, sy = int(pos[0]), int(pos[1])
            if ord_vis:
                rect = getattr(self, "_orders_native_rect", None)
                if rect is not None and int(rect[0]) <= sx < int(rect[0]) + int(rect[2]) and int(rect[1]) <= sy < int(rect[1]) + int(rect[3]):
                    ctrl = getattr(self, "_orders_controller", None)
                    if ctrl is not None and not ctrl.alt_hover:
                        self._handle_orders_event(
                            "move",
                            sx - int(rect[0]),
                            sy - int(rect[1]),
                            sx,
                            sy,
                            alt_down=True,
                            now=now_mono,
                        )
                        rect = getattr(self, "_orders_native_rect", None) or rect
                    self._alt_lbtn_target = "orders"
                    self._orders_down_handled = True
                    self._orders_up_handled = False
                    self._handle_orders_event(
                        "down",
                        sx - int(rect[0]),
                        sy - int(rect[1]),
                        sx,
                        sy,
                        alt_down=True,
                        now=now_mono,
                    )
                    return "orders_down"
            if chk_vis:
                rect = getattr(self, "_checklist_native_rect", None)
                if rect is not None and int(rect[0]) <= sx < int(rect[0]) + int(rect[2]) and int(rect[1]) <= sy < int(rect[1]) + int(rect[3]):
                    self._alt_lbtn_target = "checklist"
                    self._checklist_down_handled = True
                    self._checklist_up_handled = False
                    self._handle_checklist_event(
                        "down",
                        sx - int(rect[0]),
                        sy - int(rect[1]),
                        sx,
                        sy,
                        alt_down=True,
                        now=now_mono,
                    )
                    return "checklist_down"
            return None
        if lbtn_now and was_down:
            target = getattr(self, "_alt_lbtn_target", None)
            if target == "orders":
                ctrl = getattr(self, "_orders_controller", None)
                if ctrl is not None and ctrl.is_pressed_or_dragging:
                    pos = _win32_cursor_pos(user32)
                    rect = getattr(self, "_orders_native_rect", None)
                    if pos is not None and rect is not None:
                        self._handle_orders_event(
                            "move",
                            int(pos[0]) - int(rect[0]),
                            int(pos[1]) - int(rect[1]),
                            int(pos[0]),
                            int(pos[1]),
                            alt_down=alt_now,
                            now=now_mono,
                        )
            elif target == "checklist":
                if getattr(self, "_checklist_drag_pending", False) or getattr(self, "_checklist_dragging", False):
                    pos = _win32_cursor_pos(user32)
                    rect = getattr(self, "_checklist_native_rect", None)
                    if pos is not None and rect is not None:
                        self._handle_checklist_event(
                            "move",
                            int(pos[0]) - int(rect[0]),
                            int(pos[1]) - int(rect[1]),
                            int(pos[0]),
                            int(pos[1]),
                            alt_down=alt_now,
                            now=now_mono,
                        )
            return None
        if not lbtn_now and was_down:
            self._alt_lbtn_was_down = False
            target = getattr(self, "_alt_lbtn_target", None)
            self._alt_lbtn_target = None
            res_tag: str | None = None
            if target == "orders" and not getattr(self, "_orders_up_handled", False):
                self._orders_up_handled = True
                pos = _win32_cursor_pos(user32)
                rect = getattr(self, "_orders_native_rect", None) or (0, 0, 0, 0)
                sx, sy = (int(pos[0]), int(pos[1])) if pos is not None else (int(rect[0]), int(rect[1]))
                self._handle_orders_event(
                    "up",
                    sx - int(rect[0]),
                    sy - int(rect[1]),
                    sx,
                    sy,
                    alt_down=True,
                    now=now_mono,
                )
                res_tag = "orders_up"
            elif target == "checklist" and not getattr(self, "_checklist_up_handled", False):
                self._checklist_up_handled = True
                pos = _win32_cursor_pos(user32)
                rect = getattr(self, "_checklist_native_rect", None) or (0, 0, 0, 0)
                sx, sy = (int(pos[0]), int(pos[1])) if pos is not None else (int(rect[0]), int(rect[1]))
                self._handle_checklist_event(
                    "up",
                    sx - int(rect[0]),
                    sy - int(rect[1]),
                    sx,
                    sy,
                    alt_down=True,
                    now=now_mono,
                )
                res_tag = "checklist_up"
            self._orders_down_handled = False
            self._orders_up_handled = False
            self._checklist_down_handled = False
            self._checklist_up_handled = False
            return res_tag
        return None

    def _process_orders_events(self) -> None:
        """Drain deferred Orders Overlay WndProc events; zero polling when idle."""
        ctrl = getattr(self, "_orders_controller", None)
        if ctrl is None or getattr(self, "_stopped", False):
            return
        events = getattr(self, "_pending_orders_events", None)
        if isinstance(events, list) and events:
            batch = list(events)
            events.clear()
            for kind, cx, cy, sx, sy in batch:
                self._drain_orders_wndproc_event(kind, cx, cy, sx, sy)
        if sys.platform == "win32" and getattr(self, "_orders_visible", False):
            now_mono = self._now_monotonic()
            if ctrl.dragging:
                is_alt = self._effective_orders_alt_active(now=now_mono)
                uipi_blocked = self._uipi_cursor_fallback_needed()
                btn_down = True if uipi_blocked else _win32_lbutton_is_down()
                if not is_alt or not btn_down:
                    ctrl.dragging = False
                    self._commit_orders_drag_pos()
                    if not is_alt:
                        ctrl.on_hover_leave(now_mono)
                        self._orders_hover_anchor = None
                        self._orders_last_hover_pos = None
                    self._sync_orders_overlay(now=now_mono)
                else:
                    pos = _win32_cursor_pos()
                    if pos is not None:
                        prev = ctrl.drag_preview_pos
                        moved = ctrl.on_drag_move(pos[0], pos[1], alt_down=True)
                        if moved is not None and moved != prev:
                            self._sync_orders_overlay(now=now_mono)
            elif ctrl.alt_hover and not ctrl.is_pressed_or_dragging:
                is_alt = self._effective_orders_alt_active(now=now_mono)
                if not is_alt:
                    if ctrl.on_hover_leave(now_mono):
                        self._cancel_after("_orders_leave_after_id")
                        self._cancel_after("_orders_confirm_after_id")
                        self._orders_hover_anchor = None
                        self._orders_last_hover_pos = None
                        self._sync_orders_overlay(now=now_mono)
                elif ctrl.leave_pending_until is not None:
                    inside = self._orders_pointer_in_expanded_rect()
                    if ctrl.poll_hover_leave(now_mono, pointer_inside=inside, alt_down=True):
                        self._cancel_after("_orders_leave_after_id")
                        self._cancel_after("_orders_confirm_after_id")
                        self._orders_hover_anchor = None
                        self._orders_last_hover_pos = None
                        self._sync_orders_overlay(now=now_mono)
        self._pump_checklist_events()

    def _active_checklist_store(self) -> DailyChecklistStore | None:
        store = getattr(self, "_checklist_store", None)
        if store is not None:
            return store
        data_dir = self._resolve_data_dir()
        if data_dir is None:
            return None
        try:
            store = DailyChecklistStore(data_dir=data_dir)
            self._checklist_store = store
            return store
        except Exception:
            return None

    def _active_checklist_uid(self) -> str:
        override = getattr(getattr(self, "status_settings", None), "tracking_uid_override", None)
        if override:
            return normalize_uid_key(override)
        for attr in ("_detected_uid", "_active_uid", "_session_uid"):
            val = getattr(self, attr, None)
            if val:
                return normalize_uid_key(str(val))
        return normalize_uid_key(None)

    def _active_checklist_server_region(self) -> str:
        store = self._active_checklist_store()
        if store is not None:
            uid = self._active_checklist_uid()
            rev_sig = store.revision_signature() if hasattr(store, "revision_signature") else None
            cache = getattr(self, "_checklist_region_cache", None)
            if rev_sig is not None and isinstance(cache, tuple) and cache[0] == (id(store), rev_sig, uid):
                if cache[1] is not None:
                    return cache[1]
            else:
                resolved: str | None = None
                try:
                    saved = store.get_meta(uid, "server_region")
                    if isinstance(saved, str) and saved.strip():
                        resolved = normalize_server_region(saved)
                except Exception:
                    resolved = None
                if rev_sig is not None:
                    self._checklist_region_cache = ((id(store), rev_sig, uid), resolved)
                if resolved is not None:
                    return resolved
        prof = getattr(self, "stamina_profile", None)
        reg = getattr(prof, "region", None) if prof is not None else None
        return str(reg or "asia")

    def _hide_checklist_overlay(self) -> None:
        """Withdraw only the dedicated Checklist Daily Overlay surface."""
        self._cancel_checklist_fade_anim()
        self._checklist_alt_hover = False
        self._checklist_hovered_item = None
        self._checklist_hovered_peek = False
        self._checklist_dragging = False
        self._checklist_drag_pending = False
        self._checklist_drag_origin = None
        self._checklist_drag_win_origin = None
        self._checklist_drag_preview_pos = None
        self._checklist_pressed_item = None
        self._checklist_pressed_peek = False
        self._checklist_pressed_pos = None
        self._checklist_alt_clickthrough_state = None
        self._checklist_current_alpha = 0.0
        chk_root = getattr(self, "_checklist_root", None)
        if chk_root is not None:
            try:
                self._withdraw(chk_root, getattr(self, "_checklist_native_hwnd", None))
            except Exception:
                pass
        self._checklist_visible = False
        self._checklist_native_rect = None
        self._checklist_committed_state = None
        if getattr(self, "_visible", False):
            last = getattr(self, "_last_view", None)
            lay = last[0] if (last is not None and last[0] is not None) else None
            if lay is not None:
                try:
                    self._position(lay)
                except Exception:
                    pass

    def _checklist_hit_test(self, cx: int, cy: int) -> bool:
        if not getattr(self, "_checklist_visible", False):
            return False
        rect = getattr(self, "_checklist_native_rect", None)
        if rect is None:
            return False
        return 0 <= int(cx) < int(rect[2]) and 0 <= int(cy) < int(rect[3])

    def _enqueue_checklist_event(self, kind: str, cx: int, cy: int, sx: int, sy: int) -> None:
        events = getattr(self, "_pending_checklist_events", None)
        if isinstance(events, list):
            events.append((kind, int(cx), int(cy), int(sx), int(sy)))

    def _is_precision_farming_mode(self, layout: OverlayLayout | None = None) -> bool:
        if layout is not None:
            return bool(getattr(layout, "status_dock_tier", None) == STATUS_DOCK_ABOVE_FARM)
        last = getattr(self, "_last_view", None)
        if isinstance(last, tuple) and len(last) >= 1 and last[0] is not None:
            return bool(getattr(last[0], "status_dock_tier", None) == STATUS_DOCK_ABOVE_FARM)
        return bool(
            getattr(self, "_status_dock_tier", STATUS_DOCK_DEFAULT) == STATUS_DOCK_ABOVE_FARM
            or getattr(self, "_farm_toolbar_visible", False)
        )

    @staticmethod
    def _rect_occupies_right_column(
        rect: tuple[int, int, int, int] | None,
        origin_x: int,
        client_width: int,
        scale: float,
    ) -> bool:
        if rect is None:
            return False
        right_col_w = max(220, round(244 * max(0.55, float(scale))))
        return (int(rect[0]) + int(rect[2]) - int(origin_x)) >= (int(client_width) - right_col_w - 40)

    def _commit_checklist_drag_pos(self) -> None:
        pos = getattr(self, "_checklist_drag_preview_pos", None)
        rect = getattr(self, "_checklist_native_rect", None)
        if pos is None or rect is None:
            return
        last = getattr(self, "_last_view", None)
        layout = last[0] if (last is not None and last[0] is not None) else None
        ctx = self._orders_layout_context(layout)
        sw, sh = max(1, int(ctx["screen_width"])), max(1, int(ctx["screen_height"]))
        cw, ch = max(1, int(rect[2])), max(1, int(rect[3]))
        rel_x, rel_y = screen_pos_to_checklist_rel(
            int(pos[0]),
            int(pos[1]),
            client_origin=ctx["origin"],
            client_width=sw,
            client_height=sh,
            card_width=cw,
            card_height=ch,
            scale=float(ctx["scale"]),
            scene_rect=ctx["scene_rect"],
            work_rect=ctx["work_rect"],
            top_right_menu_bottom=ctx.get("top_right_menu_bottom"),
        )
        stamp_map = getattr(self, "_last_settings_stamp", None)
        stat_cache = getattr(self, "_last_settings_stat", None)
        for store_attr, cfg_attr in (("_status_settings_store", "status_settings"), ("_settings_store", "settings")):
            st_obj = getattr(self, store_attr, None)
            cur_cfg = getattr(self, cfg_attr, None)
            if cur_cfg is None:
                continue
            updated = replace(cur_cfg, checklist_overlay_rel_x=rel_x, checklist_overlay_rel_y=rel_y)
            if st_obj is not None:
                try:
                    updated = st_obj.save(updated)
                    sig = settings_file_signature(st_obj.path)
                    if sig is not None:
                        if isinstance(stamp_map, dict):
                            stamp_map[st_obj.path] = sig
                        if isinstance(stat_cache, dict):
                            stat_cache[st_obj.path] = (sig[0], sig[1])
                except Exception:
                    pass
            setattr(self, cfg_attr, updated)

    def _handle_checklist_event(
        self,
        kind: str,
        cx: int,
        cy: int,
        sx: int,
        sy: int,
        *,
        alt_down: bool | None = None,
        now: float | None = None,
    ) -> None:
        now_mono = self._now_monotonic() if now is None else float(now)
        if kind == "leave":
            if not self._checklist_dragging and not getattr(self, "_checklist_drag_pending", False):
                self._checklist_alt_hover = False
                self._checklist_hovered_item = None
                self._checklist_hovered_peek = False
                self._sync_checklist_overlay(now=now_mono)
            return

        if kind == "move":
            if alt_down is False and (self._checklist_dragging or getattr(self, "_checklist_drag_pending", False)):
                was_drag = bool(self._checklist_dragging)
                self._checklist_dragging = False
                self._checklist_drag_pending = False
                self._checklist_pressed_item = None
                self._checklist_pressed_peek = False
                self._checklist_pressed_pos = None
                if was_drag:
                    self._commit_checklist_drag_pos()
                self._checklist_drag_origin = None
                self._checklist_drag_win_origin = None
                self._checklist_drag_preview_pos = None
                self._checklist_alt_hover = False
                self._checklist_hovered_item = None
                self._checklist_hovered_peek = False
                self._sync_checklist_overlay(now=now_mono)
                return
            if getattr(self, "_checklist_drag_pending", False) and not self._checklist_dragging and self._checklist_drag_origin is not None:
                dx0 = sx - self._checklist_drag_origin[0]
                dy0 = sy - self._checklist_drag_origin[1]
                if math.hypot(dx0, dy0) >= float(DRAG_THRESHOLD_PX):
                    self._checklist_dragging = True
                    self._checklist_pressed_item = None
                    self._checklist_pressed_peek = False
                    self._checklist_pressed_pos = None
            if self._checklist_dragging and self._checklist_drag_origin is not None and self._checklist_drag_win_origin is not None:
                dx = sx - self._checklist_drag_origin[0]
                dy = sy - self._checklist_drag_origin[1]
                next_pos = (
                    self._checklist_drag_win_origin[0] + dx,
                    self._checklist_drag_win_origin[1] + dy,
                )
                if next_pos != self._checklist_drag_preview_pos:
                    self._checklist_drag_preview_pos = next_pos
                    self._sync_checklist_overlay(now=now_mono)
                return
            self._checklist_alt_hover = True
            hovered = None
            for key, (rx, ry, rw, rh) in (getattr(self, "_checklist_item_rects", None) or {}).items():
                if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                    hovered = key
                    break
            peek_hit = False
            pk = getattr(self, "_checklist_peek_rect", None)
            if pk is not None and pk[0] <= cx <= pk[0] + pk[2] and pk[1] <= cy <= pk[1] + pk[3]:
                peek_hit = True
            if hovered != self._checklist_hovered_item or peek_hit != self._checklist_hovered_peek:
                self._checklist_hovered_item = hovered
                self._checklist_hovered_peek = peek_hit
                self._sync_checklist_overlay(now=now_mono)
            return

        if kind == "down":
            self._checklist_drag_pending = False
            self._checklist_dragging = False
            self._checklist_pressed_item = None
            self._checklist_pressed_peek = False
            self._checklist_pressed_pos = None
            pk = getattr(self, "_checklist_peek_rect", None)
            if pk is not None and pk[0] <= cx <= pk[0] + pk[2] and pk[1] <= cy <= pk[1] + pk[3]:
                self._checklist_pressed_peek = True
            else:
                for key, (rx, ry, rw, rh) in (getattr(self, "_checklist_item_rects", None) or {}).items():
                    if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                        self._checklist_pressed_item = key
                        break
            rect = getattr(self, "_checklist_native_rect", None)
            if rect is not None:
                self._checklist_alt_hover = True
                self._checklist_drag_pending = True
                self._checklist_drag_origin = (int(sx), int(sy))
                self._checklist_drag_win_origin = (int(rect[0]), int(rect[1]))
                self._checklist_drag_preview_pos = (int(rect[0]), int(rect[1]))
                self._checklist_pressed_pos = (int(sx), int(sy))
            return

        if kind == "up":
            if (
                not self._checklist_dragging
                and getattr(self, "_checklist_drag_pending", False)
                and self._checklist_drag_origin is not None
                and self._checklist_drag_win_origin is not None
            ):
                dx0 = sx - self._checklist_drag_origin[0]
                dy0 = sy - self._checklist_drag_origin[1]
                if math.hypot(dx0, dy0) >= float(DRAG_THRESHOLD_PX):
                    self._checklist_dragging = True
                    self._checklist_drag_preview_pos = (
                        self._checklist_drag_win_origin[0] + dx0,
                        self._checklist_drag_win_origin[1] + dy0,
                    )
                    self._checklist_pressed_item = None
                    self._checklist_pressed_peek = False
            was_dragging = bool(self._checklist_dragging)
            pressed_peek = bool(getattr(self, "_checklist_pressed_peek", False))
            pressed_item = getattr(self, "_checklist_pressed_item", None)
            self._checklist_drag_pending = False
            self._checklist_pressed_peek = False
            self._checklist_pressed_item = None
            self._checklist_pressed_pos = None
            if was_dragging:
                self._checklist_dragging = False
                self._commit_checklist_drag_pos()
                self._checklist_drag_origin = None
                self._checklist_drag_win_origin = None
                self._checklist_drag_preview_pos = None
                self._sync_checklist_overlay(now=now_mono)
                return
            self._checklist_drag_origin = None
            self._checklist_drag_win_origin = None
            self._checklist_drag_preview_pos = None
            if pressed_peek:
                self._checklist_peek_period_key = self._checklist_last_period_key
                self._checklist_layered_key = None
                self._checklist_committed_state = None
                self._sync_checklist_overlay(now=now_mono)
                return
            if pressed_item is not None:
                store = self._active_checklist_store()
                if store is not None:
                    store.overlay_click_item(
                        self._active_checklist_uid(),
                        pressed_item,
                        server_region=self._active_checklist_server_region(),
                        now_utc=utcnow(),
                    )
                    self._checklist_items_cache = None
                    self._checklist_layered_key = None
                    self._checklist_committed_state = None
                    self._sync_checklist_overlay(now=now_mono)
            return

        if kind == "cancel_drag":
            self._checklist_drag_pending = False
            self._checklist_pressed_item = None
            self._checklist_pressed_peek = False
            self._checklist_pressed_pos = None
            if self._checklist_dragging:
                self._checklist_dragging = False
                self._commit_checklist_drag_pos()
                self._checklist_drag_origin = None
                self._checklist_drag_win_origin = None
                self._checklist_drag_preview_pos = None
                self._sync_checklist_overlay(now=now_mono)

    def _pump_checklist_events(self) -> None:
        if getattr(self, "_stopped", False):
            return
        events = getattr(self, "_pending_checklist_events", None)
        if isinstance(events, list) and events:
            batch = list(events)
            events.clear()
            for kind, cx, cy, sx, sy in batch:
                self._drain_checklist_wndproc_event(kind, cx, cy, sx, sy)
        if sys.platform == "win32" and getattr(self, "_checklist_visible", False):
            hwnd = getattr(self, "_checklist_native_hwnd", None)
            if isinstance(hwnd, int) and hwnd > 0:
                now_mono = self._now_monotonic()
                user32 = _private_win32_dll("user32")
                alt_now = self._effective_orders_alt_active(user32, now=now_mono)
                lbtn = _win32_lbutton_is_down(user32)
                uipi_blocked = self._uipi_cursor_fallback_needed()
                btn_down = True if uipi_blocked else lbtn
                busy = bool(self._checklist_dragging or getattr(self, "_checklist_drag_pending", False))
                want_ct = not (alt_now or busy or (btn_down and self._checklist_alt_hover))
                if want_ct != getattr(self, "_checklist_alt_clickthrough_state", None):
                    _set_farm_timer_clickthrough(hwnd, clickthrough=want_ct, user32=user32)
                    self._checklist_alt_clickthrough_state = want_ct
                if self._checklist_dragging:
                    if not alt_now or not btn_down:
                        self._checklist_up_handled = True
                        self._checklist_dragging = False
                        self._checklist_drag_pending = False
                        self._checklist_pressed_item = None
                        self._checklist_pressed_peek = False
                        self._checklist_pressed_pos = None
                        self._commit_checklist_drag_pos()
                        self._checklist_drag_origin = None
                        self._checklist_drag_win_origin = None
                        self._checklist_drag_preview_pos = None
                        if not alt_now:
                            self._checklist_alt_hover = False
                            self._checklist_hovered_item = None
                            self._checklist_hovered_peek = False
                        self._sync_checklist_overlay(now=now_mono)
                    else:
                        pos = _win32_cursor_pos(user32)
                        if pos is not None and self._checklist_drag_origin is not None and self._checklist_drag_win_origin is not None:
                            rect = getattr(self, "_checklist_native_rect", None) or (0, 0, 0, 0)
                            self._handle_checklist_event(
                                "move",
                                int(pos[0]) - int(rect[0]),
                                int(pos[1]) - int(rect[1]),
                                int(pos[0]),
                                int(pos[1]),
                                alt_down=True,
                                now=now_mono,
                            )
                elif getattr(self, "_checklist_drag_pending", False):
                    if not alt_now:
                        self._checklist_drag_pending = False
                        self._checklist_pressed_item = None
                        self._checklist_pressed_peek = False
                        self._checklist_pressed_pos = None
                        self._checklist_drag_origin = None
                        self._checklist_drag_win_origin = None
                        self._checklist_drag_preview_pos = None
                    elif not btn_down:
                        self._checklist_up_handled = True
                        pos = _win32_cursor_pos(user32)
                        rect = getattr(self, "_checklist_native_rect", None) or (0, 0, 0, 0)
                        sx, sy = (int(pos[0]), int(pos[1])) if pos is not None else (int(rect[0]), int(rect[1]))
                        self._handle_checklist_event(
                            "up",
                            sx - int(rect[0]),
                            sy - int(rect[1]),
                            sx,
                            sy,
                            alt_down=True,
                            now=now_mono,
                        )
                    else:
                        pos = _win32_cursor_pos(user32)
                        if pos is not None:
                            rect = getattr(self, "_checklist_native_rect", None) or (0, 0, 0, 0)
                            self._handle_checklist_event(
                                "move",
                                int(pos[0]) - int(rect[0]),
                                int(pos[1]) - int(rect[1]),
                                int(pos[0]),
                                int(pos[1]),
                                alt_down=True,
                                now=now_mono,
                            )
                elif alt_now and not want_ct:
                    pos = _win32_cursor_pos(user32)
                    rect = getattr(self, "_checklist_native_rect", None)
                    if pos is not None and rect is not None:
                        rx, ry, rw, rh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
                        if rx <= pos[0] < rx + rw and ry <= pos[1] < ry + rh:
                            self._handle_checklist_event("move", pos[0] - rx, pos[1] - ry, pos[0], pos[1], alt_down=True, now=now_mono)
                        elif self._checklist_alt_hover and not busy:
                            self._checklist_alt_hover = False
                            self._checklist_hovered_item = None
                            self._checklist_hovered_peek = False
                            self._sync_checklist_overlay(now=now_mono)
                elif self._checklist_alt_hover and not alt_now and not busy:
                    self._checklist_alt_hover = False
                    self._checklist_hovered_item = None
                    self._checklist_hovered_peek = False
                    self._sync_checklist_overlay(now=now_mono)

    def _sync_checklist_overlay(
        self,
        layout: OverlayLayout | None = None,
        *,
        now: float | None = None,
        now_utc: datetime | None = None,
    ) -> bool:
        """Render and atomically position/show/hide the native Win32/PIL Checklist Daily Overlay."""
        if getattr(self, "_hotkey_overlay_hidden", False) or getattr(self, "_stopped", False):
            self._hide_checklist_overlay()
            return False
        chk_root = getattr(self, "_checklist_root", None)
        store = self._active_checklist_store()
        if chk_root is None or store is None:
            return False

        status_cfg = getattr(self, "status_settings", None)
        overlay_enabled = bool(getattr(status_cfg, "show_checklist_overlay", True)) if status_cfg is not None else True
        pre_reset_enabled = bool(getattr(status_cfg, "checklist_pre_reset_alert_enabled", True)) if status_cfg is not None else True
        fade_delay_s = float(normalize_checklist_fade_delay(getattr(status_cfg, "checklist_fade_delay_seconds", 4)))
        dock_mode = normalize_checklist_dock_mode(getattr(status_cfg, "checklist_overlay_dock", DEFAULT_CHECKLIST_DOCK_MODE))
        compact = bool(getattr(status_cfg, "checklist_overlay_compact", False)) if status_cfg is not None else False
        transition_ms = int(getattr(status_cfg, "hud_transition_ms", 250)) if status_cfg is not None else 250

        if layout is None:
            last = getattr(self, "_last_view", None)
            layout = last[0] if (last is not None and last[0] is not None) else None

        now_mono = self._now_monotonic() if now is None else float(now)
        utc_now = now_utc if now_utc is not None else utcnow()
        uid = self._active_checklist_uid()
        region = self._active_checklist_server_region()
        ui_locale = self._active_app_language()

        day_key = current_daily_period_key(region, utc_now)
        prev_day = getattr(self, "_checklist_last_period_key", None)
        if prev_day is not None and prev_day != day_key:
            self._checklist_peek_period_key = None
            self._checklist_reveal_started_mono = None if transition_ms <= 0 else now_mono
        self._checklist_last_period_key = day_key

        reveal_progress = 1.0
        rev_start = getattr(self, "_checklist_reveal_started_mono", None)
        if rev_start is not None:
            elapsed_rev = max(0.0, now_mono - float(rev_start))
            if elapsed_rev >= RESET_REVEAL_ANIM_SECONDS:
                self._checklist_reveal_started_mono = None
                reveal_progress = 1.0
            else:
                reveal_progress = elapsed_rev / RESET_REVEAL_ANIM_SECONDS

        sec_to_reset = seconds_until_daily_reset(region, utc_now)
        rev_sig = store.revision_signature() if hasattr(store, "revision_signature") else None
        items_cache = getattr(self, "_checklist_items_cache", None)
        cache_key = (rev_sig, uid, region, day_key, ui_locale, fade_delay_s)
        if rev_sig is not None and isinstance(items_cache, tuple) and items_cache[0] == cache_key:
            cached_vis, all_pinned, cached_fading = items_cache[1], items_cache[2], items_cache[3]
            if not cached_fading:
                vis_items = cached_vis
            else:
                rebuilt_vis = []
                still_fading = False
                for it in cached_vis:
                    if not it.fading:
                        rebuilt_vis.append(it)
                        continue
                    comp_raw = it.completed_at
                    if not comp_raw:
                        continue
                    try:
                        comp_dt = datetime.fromisoformat(str(comp_raw).replace("Z", "+00:00"))
                        if comp_dt.tzinfo is None:
                            comp_dt = comp_dt.replace(tzinfo=timezone.utc)
                    except ValueError:
                        continue
                    elapsed_g = (utc_now - comp_dt).total_seconds()
                    if elapsed_g >= fade_delay_s:
                        continue
                    rem_g = max(0.0, fade_delay_s - elapsed_g)
                    still_fading = True
                    rebuilt_vis.append(replace(it, grace_remaining_s=rem_g))
                vis_items = rebuilt_vis
                self._checklist_items_cache = (cache_key, vis_items, all_pinned, still_fading)
                self._checklist_has_fading_items = still_fading
        else:
            if hasattr(store, "build_overlay_items_pair"):
                vis_items, all_pinned = store.build_overlay_items_pair(
                    uid, server_region=region, now_utc=utc_now, grace_seconds=fade_delay_s, locale=ui_locale,
                )
            else:
                vis_items = store.build_overlay_items(
                    uid, server_region=region, now_utc=utc_now, grace_seconds=fade_delay_s, locale=ui_locale,
                )
                all_pinned = store.build_overlay_items(
                    uid, server_region=region, now_utc=utc_now, grace_seconds=fade_delay_s, locale=ui_locale, include_all_pinned=True,
                )
            has_fading = any(getattr(it, "fading", False) for it in vis_items)
            self._checklist_has_fading_items = has_fading
            if rev_sig is not None:
                self._checklist_items_cache = (cache_key, vis_items, all_pinned, has_fading)
                self._checklist_items_cache_rev = rev_sig
        self._checklist_sync_initialized = True
        peek_ok = getattr(self, "_checklist_peek_period_key", None) == day_key
        view_state = resolve_checklist_overlay_state(
            visible_items=vis_items,
            all_pinned_items=all_pinned,
            seconds_to_reset=sec_to_reset,
            daily_period_key=day_key,
            overlay_enabled=overlay_enabled,
            pre_reset_alert_enabled=pre_reset_enabled,
            peek_override=peek_ok,
            reveal_progress=reveal_progress,
        )

        gameplay_ok = bool(getattr(self, "_gameplay_active", True))
        status_visible = bool(getattr(self, "_status_visible", False))
        status_gate_ok = status_visible if hasattr(self, "status_root") else True
        cur_fade = getattr(self, "_status_fade_anim", None)
        fading_out = isinstance(cur_fade, dict) and bool(cur_fade.get("hide_on_complete"))
        non_gameplay_state = getattr(self, "_last_state", None) == "non_gameplay_surface"
        precision_farming_mode = bool(layout is not None and layout.status_dock_tier == STATUS_DOCK_ABOVE_FARM)
        focus_lost = getattr(self, "_focus_cutoff", None) is not None or bool(getattr(self, "_discard", False))
        validator = getattr(self, "target_validator", None)
        target_lost = validator is not None and getattr(self, "_validated_target", None) is None

        if not should_show_checklist_overlay(
            view_state,
            hotkey_hidden=bool(getattr(self, "_hotkey_overlay_hidden", False)),
            stopped=bool(getattr(self, "_stopped", False)),
            gameplay_ok=gameplay_ok,
            status_gate_ok=status_gate_ok,
            fading_out=fading_out,
            non_gameplay_state=non_gameplay_state,
            precision_farming_mode=precision_farming_mode,
            focus_lost=focus_lost,
            target_lost=target_lost,
        ):
            if getattr(self, "_checklist_visible", False):
                if fading_out:
                    cur_chk_fade = getattr(self, "_checklist_fade_anim", None)
                    if not (isinstance(cur_chk_fade, dict) and cur_chk_fade.get("hide_on_complete")):
                        cur_a = float(getattr(self, "_checklist_current_alpha", 0.0))
                        start_a = cur_a if cur_a > 0.01 else float(getattr(status_cfg, "opacity", 0.80))
                        self._start_checklist_fade_anim(start_a, 0.0, hide_on_complete=True, now=now_mono)
                else:
                    self._hide_checklist_overlay()
            return False

        chk_idle_s = effective_checklist_auto_hide_seconds(status_cfg)
        master_s = effective_master_auto_hide_seconds(status_cfg)
        if chk_idle_s > 0 and view_state.mode != "pre_reset_blur":
            alt_chk = bool(self._checklist_alt_hover or self._checklist_dragging or getattr(self, "_checklist_drag_pending", False))
            if master_s > 0:
                if getattr(self, "_shared_hud_last_activity_at", None) is None:
                    self._shared_hud_last_activity_at = (
                        self._status_idle_last_activity_at
                        if getattr(self, "_status_idle_last_activity_at", None) is not None
                        else now_mono
                    )
                if alt_chk:
                    self._shared_hud_last_activity_at = now_mono
                    self._status_idle_last_activity_at = now_mono
                    self._orders_last_activity_at = now_mono
                self._checklist_idle_active_val = chk_idle_s
                self._checklist_last_activity_at = float(self._shared_hud_last_activity_at)
                idle_anchor = float(self._shared_hud_last_activity_at)
            else:
                if (
                    alt_chk
                    or getattr(self, "_checklist_idle_active_val", 0) != chk_idle_s
                    or getattr(self, "_checklist_last_activity_at", None) is None
                ):
                    self._checklist_idle_active_val = chk_idle_s
                    self._checklist_last_activity_at = now_mono
                    self._checklist_idle_hidden = False
                idle_anchor = float(self._checklist_last_activity_at)
            if not alt_chk and (now_mono - idle_anchor) >= float(chk_idle_s):
                self._checklist_idle_hidden = True
                if getattr(self, "_checklist_visible", False):
                    cur_chk_fade = getattr(self, "_checklist_fade_anim", None)
                    if not (isinstance(cur_chk_fade, dict) and cur_chk_fade.get("hide_on_complete")):
                        cur_a = float(getattr(self, "_checklist_current_alpha", 0.0))
                        start_a = cur_a if cur_a > 0.01 else float(getattr(status_cfg, "opacity", 0.80))
                        self._start_checklist_fade_anim(start_a, 0.0, hide_on_complete=True, now=now_mono)
                return False
            self._checklist_idle_hidden = False
        else:
            self._checklist_idle_active_val = 0
            self._checklist_idle_hidden = False

        if layout is None and not getattr(self, "_checklist_visible", False):
            return False

        ctx = self._orders_layout_context(layout)
        scale = float(ctx["scale"])
        sw, sh = int(ctx["screen_width"]), int(ctx["screen_height"])
        ox_c, oy_c = int(ctx["origin"][0]), int(ctx["origin"][1])
        tl_bottom = None
        tc_left = None
        tab_wheel_top = None
        if layout is not None and getattr(layout, "reserved", None):
            tl_rect = layout.reserved.get("top_left_menu")
            if tl_rect is not None:
                tl_bottom = int(tl_rect.bottom) - oy_c
            tc_rect = layout.reserved.get("top_center_icons")
            if tc_rect is not None:
                tc_left = int(tc_rect.x) - ox_c
            br_tops: list[int] = []
            for rkey in ("gauge", "bottom_right_stamina_food"):
                rr = layout.reserved.get(rkey)
                if rr is not None and rr.height > 0:
                    br_tops.append(int(rr.y) - oy_c)
            if br_tops:
                tab_wheel_top = min(br_tops)

        rel_x = normalize_orders_overlay_rel_coord(getattr(status_cfg, "checklist_overlay_rel_x", None))
        rel_y = normalize_orders_overlay_rel_coord(getattr(status_cfg, "checklist_overlay_rel_y", None))
        ord_rect = getattr(self, "_orders_native_rect", None) if getattr(self, "_orders_visible", False) else None
        ord_on_right = self._rect_occupies_right_column(ord_rect, ox_c, sw, scale)
        ord_insets = getattr(self, "_orders_visual_insets", (0, 0))
        ord_bot_pad = int(ord_insets[1]) if isinstance(ord_insets, tuple) and len(ord_insets) == 2 else 0
        ord_bottom = (int(ord_rect[1]) + int(ord_rect[3]) - ord_bot_pad - oy_c) if ord_on_right else None
        ord_right = (int(ord_rect[0]) + int(ord_rect[2]) - ox_c) if ord_on_right else None
        right_edge_x = ord_right if ord_right is not None else (sw - hud_edge_margin_px(sh))

        act_enabled = bool(getattr(status_cfg, "activity_overlay_enabled", True)) if status_cfg is not None else True
        act_reserve = (
            int(layout.panel.height)
            if (act_enabled and layout is not None and layout.panel is not None and layout.panel.height > 0)
            else 0
        )

        if self._checklist_dragging or (rel_x is not None and rel_y is not None):
            max_w = min(max(200, round(244 * scale)), max(200, round(sw * 0.34)))
            max_h = max(200, round(sh * 0.38))
        elif dock_mode == "right":
            max_w, _ry_top, max_h = compute_right_stack_checklist_bounds(
                sw,
                sh,
                scale=scale,
                orders_bottom=ord_bottom,
                top_right_menu_bottom=ctx.get("top_right_menu_bottom"),
                tab_wheel_top=tab_wheel_top,
                activity_reserve_height=act_reserve,
            )
        else:
            _lx, _ly, max_w, max_h = compute_left_corridor_bounds(
                sw, sh, scale=scale, top_left_menu_bottom=tl_bottom, top_center_left=tc_left,
            )

        status_tokens = resolve_theme(getattr(status_cfg, "theme", "system"))
        items_sig = tuple(
            (it.item_key, it.title, it.count, it.target, it.completed, it.fading, round(it.grace_remaining_s, 1))
            for it in view_state.items
        )
        sec_key = view_state.seconds_to_reset if view_state.show_countdown else 0
        cache_key = (
            view_state.mode,
            items_sig,
            sec_key,
            round(view_state.reveal_progress, 2),
            view_state.remaining_count,
            view_state.total_pinned_count,
            bool(self._checklist_alt_hover),
            self._checklist_hovered_item if self._checklist_alt_hover else None,
            bool(self._checklist_hovered_peek) if self._checklist_alt_hover else False,
            status_tokens,
            round(scale, 3),
            ui_locale,
            compact,
            dock_mode,
            max_w,
            max_h,
        )
        content_changed = (
            cache_key != getattr(self, "_checklist_layered_key", None)
            or getattr(self, "_checklist_layered_image", None) is None
        )
        if content_changed:
            rendered = render_checklist_overlay_image(
                view_state,
                status_tokens,
                scale=scale,
                alt_hover=bool(self._checklist_alt_hover),
                hovered_item_key=self._checklist_hovered_item if self._checklist_alt_hover else None,
                hovered_peek=bool(self._checklist_hovered_peek) if self._checklist_alt_hover else False,
                locale=ui_locale,
                compact=compact,
                max_width=max_w,
                max_height=max_h,
                data_dir=self._resolve_data_dir(),
            )
            self._checklist_layered_image = rendered.image
            self._checklist_visual_insets = measure_rgba_vertical_insets(rendered.image)
            self._checklist_horiz_insets = measure_rgba_horizontal_insets(rendered.image)
            self._checklist_layered_key = cache_key
            self._checklist_header_rect = rendered.header_rect
            self._checklist_item_rects = dict(rendered.item_rects)
            self._checklist_peek_rect = rendered.peek_rect
            cw, ch = rendered.width, rendered.height
        else:
            img_ref = getattr(self, "_checklist_layered_image", None)
            cw, ch = (int(img_ref.width), int(img_ref.height)) if img_ref is not None else (240, 120)

        if self._checklist_dragging and self._checklist_drag_preview_pos is not None:
            cx, cy = clamp_checklist_overlay_pos(
                self._checklist_drag_preview_pos[0],
                self._checklist_drag_preview_pos[1],
                client_origin=ctx["origin"],
                client_width=sw,
                client_height=sh,
                card_width=cw,
                card_height=ch,
                scale=scale,
                scene_rect=ctx["scene_rect"],
                work_rect=ctx["work_rect"],
                top_right_menu_bottom=ctx.get("top_right_menu_bottom"),
            )
        else:
            cx, cy, cw, ch = plan_checklist_overlay_rect(
                client_origin=ctx["origin"],
                client_width=sw,
                client_height=sh,
                card_width=cw,
                card_height=ch,
                scale=scale,
                dock_mode=dock_mode,
                rel_x=rel_x,
                rel_y=rel_y,
                scene_rect=ctx["scene_rect"],
                work_rect=ctx["work_rect"],
                top_left_menu_bottom=tl_bottom,
                top_right_menu_bottom=ctx.get("top_right_menu_bottom"),
                orders_bottom=ord_bottom,
                activity_area_top=ctx["activity_area_top"],
                right_edge_x=right_edge_x,
                tab_wheel_top=tab_wheel_top,
            )
            chk_insets = getattr(self, "_checklist_visual_insets", (0, 0))
            chk_top_pad = int(chk_insets[0]) if isinstance(chk_insets, tuple) and len(chk_insets) == 2 else 0
            chk_h_insets = getattr(self, "_checklist_horiz_insets", (0, 0))
            chk_right_pad = int(chk_h_insets[1]) if isinstance(chk_h_insets, tuple) and len(chk_h_insets) == 2 else 0
            dock_cx = max(ox_c, min(ox_c + sw - cw, ox_c + sw - hud_edge_margin_px(sh) - cw + chk_right_pad))
            if (rel_x is None and dock_mode == "right") or (
                rel_x is not None and abs(dock_cx - cx) <= round(80.0 * max(0.55, scale))
            ):
                cx = dock_cx
            if ord_rect is not None and cx < (int(ord_rect[0]) + int(ord_rect[2])) and (cx + cw) > int(ord_rect[0]):
                ord_bot_screen = int(ord_rect[1]) + int(ord_rect[3]) - ord_bot_pad
                gap_px = stack_gap_px(scale)
                target_cy = ord_bot_screen + gap_px - chk_top_pad
                vis_gap = (cy + chk_top_pad) - ord_bot_screen
                if (vis_gap < gap_px and (cy + ch) > int(ord_rect[1])) or (
                    ord_on_right and gap_px < vis_gap <= round(80.0 * max(0.55, scale))
                ):
                    _, cy = clamp_checklist_overlay_pos(
                        cx,
                        target_cy,
                        client_origin=ctx["origin"],
                        client_width=sw,
                        client_height=sh,
                        card_width=cw,
                        card_height=ch,
                        scale=scale,
                        scene_rect=ctx["scene_rect"],
                        work_rect=ctx["work_rect"],
                        top_right_menu_bottom=ctx.get("top_right_menu_bottom"),
                    )
            elif ord_on_right and rel_x is None and rel_y is None and chk_top_pad > 0:
                cy = max(int(ctx["origin"][1]), cy - chk_top_pad)
        prev_chk_rect = getattr(self, "_checklist_native_rect", None)
        self._checklist_native_rect = (int(cx), int(cy), int(cw), int(ch))

        img = getattr(self, "_checklist_layered_image", None)
        master_alpha = max(0.0, min(1.0, float(getattr(status_cfg, "opacity", 0.80))))
        commit_sig = (cache_key, int(cx), int(cy), int(cw), int(ch), round(master_alpha, 4))
        if getattr(self, "_checklist_visible", False) and commit_sig == getattr(self, "_checklist_committed_state", None):
            return True

        if sys.platform == "win32" and img is not None:
            user32 = _private_win32_dll("user32")
            surface = getattr(self, "_checklist_layered_surface", None)
            if not getattr(self, "_checklist_visible", False):
                want_ct = not (
                    self._effective_orders_alt_active(user32, now=now_mono)
                    or self._checklist_dragging
                    or getattr(self, "_checklist_drag_pending", False)
                )
                hwnd, _ = _show_windows_overlay(
                    chk_root,
                    user32,
                    None,
                    per_pixel_alpha=True,
                    show_window=False,
                    clickable=not want_ct,
                    install_wndproc=False,
                )
                _install_orders_wndproc(
                    hwnd,
                    user32,
                    on_display_change=self._on_display_change,
                    hit_test_client=self._checklist_hit_test,
                    on_event=self._enqueue_checklist_event,
                    is_dragging=lambda: bool(
                        self._checklist_dragging or getattr(self, "_checklist_drag_pending", False)
                    ),
                    is_alt_active=lambda u=user32: self._effective_orders_alt_active(u),
                )
                _apply_display_affinity(hwnd, self._effective_hud_exclude(status_cfg), user32)
                self._checklist_native_hwnd = hwnd
                self._checklist_per_pixel_active = True
                init_a = master_alpha if self._overlay_fade_seconds() <= 0.0 else 0.0
                if surface is not None:
                    surface.commit(hwnd, img, int(cx), int(cy), alpha=init_a, content_key=cache_key)
                _reveal_windows_overlay(chk_root, hwnd, user32, clickable=True)
                _hide_layered_child_hwnds(hwnd, user32)
                _set_farm_timer_clickthrough(hwnd, clickthrough=want_ct, user32=user32)
                self._checklist_alt_clickthrough_state = want_ct
                self._checklist_visible = True
                self._checklist_current_alpha = init_a
                self._checklist_committed_state = commit_sig
                if self._overlay_fade_seconds() > 0.0:
                    self._start_checklist_fade_anim(0.0, master_alpha, hide_on_complete=False, now=now_mono)
            else:
                cur_chk_fade = getattr(self, "_checklist_fade_anim", None)
                if isinstance(cur_chk_fade, dict) and cur_chk_fade.get("hide_on_complete"):
                    resume_a = max(0.0, min(master_alpha, float(getattr(self, "_checklist_current_alpha", 0.0))))
                    self._start_checklist_fade_anim(resume_a, master_alpha, hide_on_complete=False, now=now_mono)
                hwnd = getattr(self, "_checklist_native_hwnd", None)
                if surface is not None and isinstance(hwnd, int) and hwnd > 0:
                    eff_a = (
                        float(getattr(self, "_checklist_current_alpha", master_alpha))
                        if isinstance(getattr(self, "_checklist_fade_anim", None), dict)
                        else master_alpha
                    )
                    if not content_changed and surface.ready and surface.size == (int(cw), int(ch)):
                        surface.update_transform(hwnd, int(cx), int(cy), alpha=eff_a)
                    else:
                        surface.commit(hwnd, img, int(cx), int(cy), alpha=eff_a, content_key=cache_key)
                    self._checklist_committed_state = commit_sig
        else:
            chk_root.geometry(f"{cw}x{ch}+{int(cx)}+{int(cy)}")
            if hasattr(self, "_checklist_canvas"):
                self._checklist_canvas.configure(width=cw, height=ch)
            if not getattr(self, "_checklist_visible", False):
                chk_root.deiconify()
                self._checklist_visible = True
                self._checklist_current_alpha = master_alpha
            self._checklist_committed_state = commit_sig
        if prev_chk_rect != self._checklist_native_rect and layout is not None and getattr(self, "_visible", False):
            try:
                self._position(layout)
            except Exception:
                pass
        return True

    def _hide_orders_overlay(self) -> None:
        """Withdraw only the dedicated Orders Overlay window (never cancels active order)."""
        self._cancel_orders_fade_anim()
        self._cancel_after("_orders_confirm_after_id")
        self._cancel_after("_orders_leave_after_id")
        self._orders_current_alpha = 0.0
        ctrl = getattr(self, "_orders_controller", None)
        if ctrl is not None:
            ctrl.cancel_drag()
            ctrl.alt_hover = False
            ctrl.hovered_button = None
            ctrl.cancel_hover_leave()
            ctrl.clear_confirm()
        orders_root = getattr(self, "_orders_root", None)
        if orders_root is not None:
            try:
                self._withdraw(orders_root, getattr(self, "_orders_native_hwnd", None))
            except Exception:
                pass
        was_vis = bool(getattr(self, "_orders_visible", False))
        self._orders_visible = False
        self._orders_native_rect = None
        self._orders_committed_state = None
        self._checklist_layered_key = None
        self._checklist_committed_state = None
        if was_vis and getattr(self, "_checklist_visible", False):
            try:
                self._sync_checklist_overlay()
            except Exception:
                pass
        self._checklist_committed_state = None
        self._orders_alt_clickthrough_state = None
        self._orders_alt_last_true_mono = -999.0
        self._orders_last_hover_pos = None
        self._orders_hover_anchor = None

    def _sync_orders_overlay(self, layout: OverlayLayout | None = None, *, now: float | None = None) -> None:
        """Render and atomically position/show/hide the dedicated Orders Overlay."""
        if getattr(self, "_hotkey_overlay_hidden", False):
            self._hide_orders_overlay()
            return
        orders_root = getattr(self, "_orders_root", None)
        mgr = getattr(self, "_order_manager", None)
        ctrl = getattr(self, "_orders_controller", None)
        if orders_root is None or mgr is None or ctrl is None or getattr(self, "_stopped", False):
            return
        if layout is None:
            last = getattr(self, "_last_view", None)
            layout = last[0] if (last is not None and last[0] is not None) else None
        status_cfg = getattr(self, "status_settings", None)
        show_orders = bool(getattr(status_cfg, "show_orders_overlay", True)) if status_cfg is not None else True
        gameplay_ok = bool(getattr(self, "_gameplay_active", True))
        status_visible = bool(getattr(self, "_status_visible", False))
        status_gate_ok = status_visible if hasattr(self, "status_root") else True
        cur_fade = getattr(self, "_status_fade_anim", None)
        fading_out = isinstance(cur_fade, dict) and bool(cur_fade.get("hide_on_complete"))
        non_gameplay_state = getattr(self, "_last_state", None) == "non_gameplay_surface"
        precision_farming_mode = self._is_precision_farming_mode(layout)
        focus_lost = getattr(self, "_focus_cutoff", None) is not None or bool(getattr(self, "_discard", False))
        validator = getattr(self, "target_validator", None)
        target_lost = validator is not None and getattr(self, "_validated_target", None) is None
        if (
            not show_orders
            or not gameplay_ok
            or not status_gate_ok
            or fading_out
            or non_gameplay_state
            or precision_farming_mode
            or focus_lost
            or target_lost
        ):
            if getattr(self, "_orders_visible", False):
                if fading_out:
                    cur_ord_fade = getattr(self, "_orders_fade_anim", None)
                    if not (isinstance(cur_ord_fade, dict) and cur_ord_fade.get("hide_on_complete")):
                        cur_oa = float(getattr(self, "_orders_current_alpha", 0.0))
                        start_oa = cur_oa if cur_oa > 0.01 else float(getattr(status_cfg, "opacity", 0.80))
                        self._start_orders_fade_anim(
                            start_oa,
                            0.0,
                            hide_on_complete=True,
                            now=self._now_monotonic() if now is None else float(now),
                        )
                else:
                    self._hide_orders_overlay()
            return

        if layout is None and not getattr(self, "_orders_visible", False):
            return

        now_mono = self._now_monotonic() if now is None else float(now)
        confirm_action = ctrl.active_confirm_action(now_mono)
        streamer = self._streamer_mode_active()
        ui_locale = self._active_app_language()
        status_tokens = resolve_theme(getattr(status_cfg, "theme", "system"))
        asset_root = getattr(self, "_asset_root", None)
        ctx = self._orders_layout_context(layout)
        scale = float(ctx["scale"])

        view_state = build_orders_overlay_view_state(
            mgr,
            completed_snapshot=ctrl.completed_banner,
            streamer_mode=streamer,
        )
        elapsed_tick = int(view_state.elapsed_seconds) if ctrl.alt_hover else 0
        cat_sig = tuple(
            (c["category"], c["count"], c["target"], bool(c["completed"]))
            for c in view_state.categories
        )
        orders_idle_s = effective_orders_auto_hide_seconds(status_cfg)
        master_s = effective_master_auto_hide_seconds(status_cfg)
        if orders_idle_s > 0:
            activity_sig = (view_state.mode, view_state.order_id, cat_sig, view_state.queued_count)
            alt_now = bool(ctrl.alt_hover or ctrl.is_pressed_or_dragging)
            if not alt_now and sys.platform == "win32":
                try:
                    u32_ord = _private_win32_dll("user32")
                    if self._effective_orders_alt_active(u32_ord, now=now_mono):
                        pos_ord = _win32_cursor_pos(u32_ord)
                        if pos_ord is not None and self._orders_pointer_in_expanded_rect(pos_ord):
                            alt_now = True
                except Exception:
                    alt_now = False
            prev_orders_sig = getattr(self, "_orders_last_activity_sig", None)
            sig_changed = prev_orders_sig is not None and prev_orders_sig != activity_sig
            if master_s > 0:
                if getattr(self, "_shared_hud_last_activity_at", None) is None:
                    self._shared_hud_last_activity_at = (
                        self._status_idle_last_activity_at
                        if getattr(self, "_status_idle_last_activity_at", None) is not None
                        else now_mono
                    )
                if alt_now or sig_changed:
                    self._shared_hud_last_activity_at = now_mono
                    self._status_idle_last_activity_at = now_mono
                    self._checklist_last_activity_at = now_mono
                self._orders_idle_active_val = orders_idle_s
                self._orders_last_activity_at = float(self._shared_hud_last_activity_at)
                idle_anchor = float(self._shared_hud_last_activity_at)
            else:
                if (
                    alt_now
                    or getattr(self, "_orders_idle_active_val", 0) != orders_idle_s
                    or getattr(self, "_orders_last_activity_at", None) is None
                    or sig_changed
                ):
                    self._orders_idle_active_val = orders_idle_s
                    self._orders_last_activity_at = now_mono
                    self._orders_idle_hidden = False
                idle_anchor = float(self._orders_last_activity_at)
            self._orders_last_activity_sig = activity_sig
            if not alt_now and (now_mono - idle_anchor) >= float(orders_idle_s):
                self._orders_idle_hidden = True
                if getattr(self, "_orders_visible", False):
                    cur_ord_fade = getattr(self, "_orders_fade_anim", None)
                    if not (isinstance(cur_ord_fade, dict) and cur_ord_fade.get("hide_on_complete")):
                        cur_a = float(getattr(self, "_orders_current_alpha", 0.0))
                        start_a = cur_a if cur_a > 0.01 else float(getattr(status_cfg, "opacity", 0.80))
                        self._start_orders_fade_anim(start_a, 0.0, hide_on_complete=True, now=now_mono)
                return
            self._orders_idle_hidden = False
        else:
            self._orders_idle_active_val = 0
            self._orders_idle_hidden = False

        orders_compact = bool(getattr(status_cfg, "orders_overlay_compact", False)) if status_cfg is not None else False
        cache_key = (
            view_state.mode,
            view_state.order_id,
            view_state.order_code,
            view_state.customer_name,
            view_state.batch_label,
            cat_sig,
            elapsed_tick,
            view_state.queued_count,
            bool(ctrl.alt_hover),
            ctrl.hovered_button if ctrl.alt_hover else None,
            confirm_action if ctrl.alt_hover else None,
            status_tokens,
            round(scale, 3),
            ui_locale,
            orders_compact,
        )
        content_changed = (
            cache_key != getattr(self, "_orders_layered_key", None)
            or getattr(self, "_orders_layered_image", None) is None
        )
        if content_changed:
            rendered = render_orders_overlay_image(
                view_state,
                status_tokens,
                scale=scale,
                alt_hover=bool(ctrl.alt_hover),
                hovered_button=ctrl.hovered_button if ctrl.alt_hover else None,
                confirm_action=confirm_action if ctrl.alt_hover else None,
                asset_root=asset_root,
                locale=ui_locale,
                compact=orders_compact,
            )
            self._orders_layered_image = rendered.image
            self._orders_visual_insets = measure_rgba_vertical_insets(rendered.image)
            self._orders_horiz_insets = measure_rgba_horizontal_insets(rendered.image)
            self._orders_layered_key = cache_key
            self._orders_header_rect = rendered.header_rect
            self._orders_button_rects = dict(rendered.button_rects)
            ow, oh = rendered.width, rendered.height
        else:
            prev_rect = getattr(self, "_orders_native_rect", None)
            img_ref = getattr(self, "_orders_layered_image", None)
            if img_ref is not None:
                ow, oh = int(img_ref.width), int(img_ref.height)
            elif prev_rect is not None:
                ow, oh = int(prev_rect[2]), int(prev_rect[3])
            else:
                ow, oh = 240, 80

        if ctrl.dragging and ctrl.drag_preview_pos is not None:
            ox, oy = clamp_orders_overlay_pos(
                ctrl.drag_preview_pos[0],
                ctrl.drag_preview_pos[1],
                client_origin=ctx["origin"],
                client_width=ctx["screen_width"],
                client_height=ctx["screen_height"],
                card_width=ow,
                card_height=oh,
                scale=scale,
                scene_rect=ctx["scene_rect"],
                work_rect=ctx["work_rect"],
            )
            self._orders_hover_anchor = ("top_left", ox, oy)
        elif ctrl.alt_hover and getattr(self, "_orders_hover_anchor", None) is not None:
            anchor_kind, ax, ay = self._orders_hover_anchor
            raw_x = (ax - ow) if anchor_kind == "top_right" else ax
            ox, oy = clamp_orders_overlay_pos(
                raw_x,
                ay,
                client_origin=ctx["origin"],
                client_width=ctx["screen_width"],
                client_height=ctx["screen_height"],
                card_width=ow,
                card_height=oh,
                scale=scale,
                scene_rect=ctx["scene_rect"],
                work_rect=ctx["work_rect"],
            )
        else:
            self._orders_hover_anchor = None
            rel_x = normalize_orders_overlay_rel_coord(getattr(status_cfg, "orders_overlay_rel_x", None))
            rel_y = normalize_orders_overlay_rel_coord(getattr(status_cfg, "orders_overlay_rel_y", None))
            ox, oy, ow, oh = plan_orders_overlay_rect(
                client_origin=ctx["origin"],
                client_width=ctx["screen_width"],
                client_height=ctx["screen_height"],
                card_width=ow,
                card_height=oh,
                scale=scale,
                rel_x=rel_x,
                rel_y=rel_y,
                scene_rect=ctx["scene_rect"],
                work_rect=ctx["work_rect"],
                top_right_menu_bottom=ctx.get("top_right_menu_bottom"),
                activity_area_top=ctx["activity_area_top"],
                activity_area_right=ctx.get("activity_area_right"),
            )
            c_ox, c_oy = int(ctx["origin"][0]), int(ctx["origin"][1])
            c_sw, c_sh = max(1, int(ctx["screen_width"])), max(1, int(ctx["screen_height"]))
            ord_h_insets = getattr(self, "_orders_horiz_insets", (0, 0))
            ord_right_pad = int(ord_h_insets[1]) if isinstance(ord_h_insets, tuple) and len(ord_h_insets) == 2 else 0
            dock_ox = max(c_ox, min(c_ox + c_sw - ow, c_ox + c_sw - hud_edge_margin_px(c_sh) - ow + ord_right_pad))
            snapped_orders_x = False
            if rel_x is None or abs(dock_ox - ox) <= round(80.0 * max(0.55, scale)):
                if ox != dock_ox:
                    snapped_orders_x = True
                ox = dock_ox
            if rel_x is not None and rel_y is not None:
                top_pad = max(10, round(10.0 * max(0.60, min(3.50, scale))))
                bot_pad = safe_bottom_margin(c_sh)
                span_y = max(0, (c_oy + c_sh - oh - bot_pad) - (c_oy + top_pad))
                raw_y = c_oy + top_pad + round(float(rel_y) * span_y)
                heal_ceil = c_oy + safe_right_top_y(c_sh)
                y_healed = orders_pos_in_top_right_zone(ox, ow, c_ox, c_sw) and raw_y < heal_ceil and oy > raw_y
                if y_healed or snapped_orders_x:
                    healed_rx, healed_ry = screen_pos_to_orders_rel(
                        ox,
                        oy,
                        client_origin=ctx["origin"],
                        client_width=ctx["screen_width"],
                        client_height=ctx["screen_height"],
                        card_width=ow,
                        card_height=oh,
                        scale=scale,
                        scene_rect=ctx["scene_rect"],
                        work_rect=ctx["work_rect"],
                    )
                    if abs(healed_rx - float(rel_x)) >= 0.002 or abs(healed_ry - float(rel_y)) >= 0.002:
                        self._persist_orders_overlay_position(healed_rx, healed_ry)
        prev_orders_rect = getattr(self, "_orders_native_rect", None)
        self._orders_native_rect = (int(ox), int(oy), int(ow), int(oh))

        img = getattr(self, "_orders_layered_image", None)
        status_opacity = float(getattr(status_cfg, "opacity", 0.80))
        master_alpha = max(0.0, min(1.0, status_opacity))
        commit_sig = (cache_key, int(ox), int(oy), int(ow), int(oh), round(master_alpha, 4))
        if getattr(self, "_orders_visible", False) and commit_sig == getattr(self, "_orders_committed_state", None):
            if view_state.mode == "active" and ctrl.alt_hover:
                self._orders_last_tick_sec = int(view_state.elapsed_seconds)
            return

        if sys.platform == "win32" and img is not None:
            user32 = _private_win32_dll("user32")
            surface = getattr(self, "_orders_layered_surface", None)
            if not getattr(self, "_orders_visible", False):
                want_ct = not (self._effective_orders_alt_active(user32, now=now_mono) or ctrl.is_pressed_or_dragging)
                hwnd, _ = _show_windows_overlay(
                    orders_root,
                    user32,
                    None,
                    per_pixel_alpha=True,
                    show_window=False,
                    clickable=not want_ct,
                    install_wndproc=False,
                )
                _install_orders_wndproc(
                    hwnd,
                    user32,
                    on_display_change=self._on_display_change,
                    hit_test_client=self._orders_hit_test,
                    on_event=self._enqueue_orders_event,
                    is_dragging=lambda: self._orders_drag_active,
                    is_alt_active=lambda u=user32: self._effective_orders_alt_active(u),
                )
                _apply_display_affinity(
                    hwnd,
                    self._effective_hud_exclude(status_cfg),
                    user32,
                )
                self._orders_native_hwnd = hwnd
                self._orders_per_pixel_active = True
                init_a = master_alpha if self._overlay_fade_seconds() <= 0.0 else 0.0
                if surface is not None:
                    surface.commit(hwnd, img, int(ox), int(oy), alpha=init_a, content_key=cache_key)
                _reveal_windows_overlay(orders_root, hwnd, user32, clickable=True)
                _hide_layered_child_hwnds(hwnd, user32)
                _set_farm_timer_clickthrough(hwnd, clickthrough=want_ct, user32=user32)
                self._orders_alt_clickthrough_state = want_ct
                self._orders_visible = True
                self._orders_current_alpha = init_a
                self._orders_committed_state = commit_sig
                if self._overlay_fade_seconds() > 0.0:
                    self._start_orders_fade_anim(0.0, master_alpha, hide_on_complete=False, now=now_mono)
            else:
                cur_ord_fade = getattr(self, "_orders_fade_anim", None)
                if isinstance(cur_ord_fade, dict) and cur_ord_fade.get("hide_on_complete"):
                    resume_a = max(0.0, min(master_alpha, float(getattr(self, "_orders_current_alpha", 0.0))))
                    self._start_orders_fade_anim(resume_a, master_alpha, hide_on_complete=False, now=now_mono)
                hwnd = getattr(self, "_orders_native_hwnd", None)
                if surface is not None and isinstance(hwnd, int) and hwnd > 0:
                    eff_a = (
                        float(getattr(self, "_orders_current_alpha", master_alpha))
                        if isinstance(getattr(self, "_orders_fade_anim", None), dict)
                        else master_alpha
                    )
                    if not content_changed and surface.ready and surface.size == (int(ow), int(oh)):
                        surface.update_transform(hwnd, int(ox), int(oy), alpha=eff_a)
                    else:
                        surface.commit(hwnd, img, int(ox), int(oy), alpha=eff_a, content_key=cache_key)
                    self._orders_committed_state = commit_sig
        else:
            orders_root.geometry(f"{ow}x{oh}+{int(ox)}+{int(oy)}")
            if hasattr(self, "_orders_canvas"):
                self._orders_canvas.configure(width=ow, height=oh)
            if not getattr(self, "_orders_visible", False):
                orders_root.deiconify()
                self._orders_visible = True
                self._orders_current_alpha = master_alpha
            self._orders_committed_state = commit_sig

        if view_state.mode == "active" and ctrl.alt_hover:
            self._orders_last_tick_sec = int(view_state.elapsed_seconds)
        if prev_orders_rect != self._orders_native_rect and getattr(self, "_checklist_visible", False):
            try:
                self._sync_checklist_overlay(layout, now=now_mono)
            except Exception:
                pass

    def _hide_activity(self) -> None:
        """Withdraw only the activity card; keep the independent status bar."""
        self._cancel_activity_anim()
        root = getattr(self, "root", None)
        if root is not None:
            self._withdraw(root, getattr(self, "_native_hwnd", None))
        if hasattr(self, "_canvas"):
            self._canvas.delete("all")
            self._activity_draw_key = self._activity_image = None
        self._visible = False
        self._card_available = False

    def _schedule_refresh(self) -> None:
        if not self._stopped:
            delay = self.refresh_ms
            if getattr(self, "_executor", None):
                capture = getattr(getattr(self, "observer", None), "_capture", None)
                reward_waiting = bool(
                    getattr(self, "_gameplay_active", True)
                    and getattr(capture, "has_pending_reward", False)
                )
                remaining = math.ceil((self._next_poll - time.monotonic()) * 1000)
                if self._pending:
                    delay = 8
                elif reward_waiting:
                    delay = 1
                else:
                    delay = min(35, max(1, remaining))
            self.root.after(delay, self.refresh)

    def _validate_target(self) -> WindowIdentity | None:
        if self.target_validator is None:
            handle = self._target_handle()
            if handle is None:
                return WindowIdentity(0, 0, "", "", alive=False, visible=False)
            return WindowIdentity(handle, 0, "", "")
        target = self.target_validator.validate()
        if target is None:
            return None
        if self._validated_target is not None and target != self._validated_target:
            self._hide()
            self._reset_capture()
        if getattr(self, "_history", None) is not None:
            self._attach_process(target, foreground=True)
            if self._process_session is None or self._process_session.pid != target.process_id:
                return None
        self._validated_target = target
        capture = getattr(self.observer, "_capture", None)
        if capture is not None and hasattr(capture, "window_handle"):
            if getattr(capture, "window_handle", None) != target.hwnd:
                close = getattr(capture, "close", None)
                if close is not None:
                    close()
                capture.window_handle = target.hwnd
        return target

    def _attach_process(self, target: WindowIdentity, *, foreground: bool) -> None:
        active = self._process_session
        if active is not None:
            return
        process = None
        try:
            process = WindowsProcess(target.process_id)
            created, token = process.identity
        except OSError:
            if process:
                process.close()
            process = None
            if not foreground:
                return
            created = token = None
        try:
            if process and process.exit_time() is not None:
                process.close()
                return
            observed_at = utcnow()
            now_mono = self._clock()
            attach_uid = getattr(self, "_active_uid", None) or getattr(
                getattr(self, "settings", None), "tracking_uid", None,
            )
            profile = getattr(self, "stamina_profile", None)
            if hasattr(self._history, "resume_or_attach"):
                session, resumed_existing = self._history.resume_or_attach(
                    target.process_id,
                    created,
                    observed_at=observed_at,
                    monotonic=now_mono,
                    process_token=token,
                    uid=attach_uid,
                    stamina_profile=profile,
                )
            else:
                session = self._history.attach(
                    target.process_id, created, observed_at=observed_at,
                    monotonic=now_mono, process_token=token,
                )
                resumed_existing = False
            ledger = ActivityLedger(session.started_at, stamina_profile=profile,
                                    process_session_id=session.session_id,
                                    price_lookup=self._lookup_fauna_sell_value)
            ledger.ensure_server_day(observed_at)
            status_id = self._open_status_session(session, ledger.server_day_key, observed_at)
            ledger.status_session_id = status_id
            status_origin = None
            if status_id:
                started_at = self._history.status_started_at(status_id)
                if resumed_existing and float(getattr(session, "accumulated_seconds", 0.0)) > 0.0:
                    status_origin = now_mono - session.elapsed(now_mono)
                else:
                    status_origin = now_mono - max(0.0, (observed_at - started_at).total_seconds())
                metrics = self._history.status_metrics(status_id)
                through_frame = metrics.get("through_frame")
                if not through_frame:
                    ledger.restore_hud_metrics(metrics, at=observed_at)
                for committed in self._history.committed_events(session.session_id, status_session_id=status_id):
                    ledger.project(committed.event, event_id=committed.event_id)
                    if committed.event.frame_id == through_frame:
                        ledger.restore_hud_metrics(metrics, at=observed_at)
                ledger.invalidate_hud_continuity()
            elif ledger.stamina_profile is None or not ledger.stamina_profile.configured:
                for committed in self._history.committed_events(session.session_id, unscoped_only=True):
                    ledger.project(committed.event, event_id=committed.event_id)
                if ledger.stamina_profile is None:
                    ledger.restore_hud_metrics(self._history.session_metrics(session.session_id), at=observed_at)
            ledger.restore_presence(self._history.banner_active(session), self._history.active_banner_ids(session))
        except Exception:
            if process:
                process.close()
            raise
        self._process, self._process_session, self._ledger = process, session, ledger
        self._hud_metrics = None
        self._capture_server_day = None
        if target.process_id and target.process_id != getattr(self, "_last_uid_process_pid", None):
            self._last_uid_process_pid = target.process_id
            self.trigger_uid_rescan(clear_lock=True)
            self._hud_lang_reprobe_needed = True
            self._hud_lang_last_probe_mono = -999.0
            self._hud_lang_probe_attempts = 0
        self._status_session_id = status_id
        self._status_session_uid = (
            self._history.status_session_uid(status_id) if (status_id and self._history is not None) else None
        )
        self._status_session_started_monotonic = status_origin
        self._clear_current_status()
        self._last_reconciled_ledger_version = self._history.ledger_version(
            session.session_id, status_session_id=status_id,
        )
        pending_outbox = self._history.pending_render_count(
            session.session_id, status_session_id=status_id,
        )
        self._activity_last_rendered_seq = int(getattr(ledger, "ledger_seq", 0))
        if pending_outbox == 0 and ledger.last_event:
            ledger.last_event = self._activity_metadata(ledger.last_event)
            self._catch_retention.record(ledger.last_event)
            self._activity_idle_hidden = True
        _LOG.info("session_open=%s source=%s elapsed=%.1f restored=%d", session.session_id,
                  session.start_source, session.elapsed(self._clock()), ledger.event_count)
        if process and self._history.path != ":memory:":
            try:
                process.keep_exit_watch(self._history, session)
            except OSError:
                _LOG.exception("exit watcher unavailable; tracking continues in overlay")
        if self._history.path != ":memory:":
            try:
                if hasattr(self._history, "reconcile_expired_sessions"):
                    self._history.reconcile_expired_sessions(
                        active_session_id=session.session_id, now=observed_at,
                    )
                else:
                    self._history.reconcile_orphan_sessions(
                        active_session_id=session.session_id, now=observed_at,
                    )
            except (OSError, sqlite3.Error):
                _LOG.debug("expired session reconcile skipped", exc_info=True)

    def _sync_process(self) -> None:
        hist = getattr(self, "_history", None)
        if hist is not None and hasattr(hist, "flush_if_due"):
            try:
                hist.flush_if_due()
            except sqlite3.Error:
                pass
        if hist is None or self.target_validator is None:
            return
        session = self._process_session
        if self._process is not None:
            ended = self._process.exit_time()
            if ended is None:
                return
            now_mono = self._clock()
            exit_code = None
            exit_code_fn = getattr(self._process, "exit_code", None)
            if callable(exit_code_fn):
                try:
                    exit_code = exit_code_fn()
                except OSError:
                    exit_code = None
            self._save_hud_metrics()
            self._finalize_farm_timer()
            self._suspend_orders_for_shutdown()
            if exit_code is not None and exit_code != 0:
                if hasattr(self._history, "preserve_session"):
                    self._history.preserve_session(session, now_mono, at=ended)
                else:
                    self._history.heartbeat(session, now_mono)
                _LOG.info("session_preserved_on_crash=%s exit_code=%s at=%s",
                          session.session_id, exit_code, ended.isoformat())
            else:
                self._history.heartbeat(session, now_mono)
                self._history.finish(session, ended, now_mono, source="win32_process_exit")
                _LOG.info("session_exit=%s exit_code=%s ended_at=%s",
                          session.session_id, exit_code, ended.isoformat())
            self._process.close()
            self._process = None
            self._process_session = None
            self._status_session_id = self._status_session_started_monotonic = None
            self._clear_current_status()
        if self._clock() < self._next_discovery:
            return
        self._next_discovery = self._clock() + 1
        discovered = self.target_validator.discover()
        if session and self._process_session and discovered and discovered.process_id != session.pid:
            self._history.finish_untracked(session.session_id)
            self._process_session = None
        if discovered:
            self._attach_process(discovered, foreground=False)

    def _target_handle(self) -> int | None:
        validated = getattr(self, "_validated_target", None)
        if validated is not None:
            return validated.hwnd
        window_handle = getattr(self, "window_handle", None)
        if window_handle is not None:
            return window_handle
        return getattr(getattr(getattr(self, "observer", None), "_capture", None), "active_window_handle", None)

    def _layout_for(self, observation: FishingObservation) -> OverlayLayout:
        width = observation.frame_width or self._last_frame_size[0]
        height = observation.frame_height or self._last_frame_size[1]
        self._last_frame_size = (width, height)
        handle = self._target_handle()
        bounds = window_client_bounds(handle) if handle else None
        work, dpi = window_display_metrics(handle) if bounds else (None, None)
        if dpi is None:
            root = getattr(self, "root", None)
            dpi = float(root.tk.call("tk", "scaling")) * 72 if root else 96
        dock_tier = getattr(self, "_status_dock_tier", STATUS_DOCK_DEFAULT)
        if (getattr(self, "_farm_toolbar_visible", False)
                or getattr(getattr(self, "_hud_metrics", None), "farm", None) is not None):
            dock_tier = STATUS_DOCK_ABOVE_FARM
        elif dock_tier not in STATUS_DOCK_TIERS:
            dock_tier = STATUS_DOCK_DEFAULT
        scene_rect = None
        last_frame = getattr(getattr(self, "observer", None), "last_frame", None)
        raw_scene = getattr(last_frame, "scene_rect", None)
        if raw_scene is not None and len(raw_scene) == 4:
            sx, sy, sw, sh = raw_scene
            if sw > 0 and sh > 0:
                fw = getattr(last_frame, "width", None) or width
                fh = getattr(last_frame, "height", None) or height
                cw, ch = (bounds[2], bounds[3]) if bounds else (width, height)
                if fw > 0 and fh > 0 and (fw != cw or fh != ch):
                    scene_rect = Rect(
                        round(sx * cw / fw), round(sy * ch / fh),
                        max(1, round(sw * cw / fw)), max(1, round(sh * ch / fh)),
                    )
                else:
                    scene_rect = Rect(int(sx), int(sy), int(sw), int(sh))
        if bounds is not None:
            self._last_display_metrics = (work, dpi)
        return OverlayLayout.fit_window(
            Rect(*(bounds or (0, 0, width, height))), work, dpi,
            getattr(self, "settings", OverlaySettings()),
            getattr(self, "status_settings", default_status_bar_settings()),
            status_dock_tier=dock_tier,
            scene_rect=scene_rect,
        )

    def _position(self, layout: OverlayLayout) -> None:
        if getattr(self, "_hotkey_overlay_hidden", False):
            return
        if not layout.panel.width or not layout.panel.height:
            return
        origin_x, origin_y = layout.origin
        w, h = layout.panel.width, layout.panel.height
        card_x = layout.panel.x
        if getattr(getattr(self, "settings", None), "position_mode", "safe") != "custom" and layout.screen_width > 0:
            card_x = max(0, min(layout.screen_width, layout.panel.right) - w)
        elif layout.screen_width > 0:
            max_x = max(0, layout.screen_width - w)
            card_x = min(max(0, card_x), max_x)
        panel_rel_y = layout.panel.y
        if getattr(getattr(self, "settings", None), "position_mode", "safe") != "custom":
            ord_bot = None
            chk_bot = None
            ord_insets = getattr(self, "_orders_visual_insets", (0, 0))
            ord_bot_pad = int(ord_insets[1]) if isinstance(ord_insets, tuple) and len(ord_insets) == 2 else 0
            chk_insets = getattr(self, "_checklist_visual_insets", (0, 0))
            chk_bot_pad = int(chk_insets[1]) if isinstance(chk_insets, tuple) and len(chk_insets) == 2 else 0
            act_insets = getattr(self, "_activity_visual_insets", (0, 0))
            act_top_pad = int(act_insets[0]) if isinstance(act_insets, tuple) and len(act_insets) == 2 else 0
            if getattr(self, "_orders_visible", False):
                orct = getattr(self, "_orders_native_rect", None)
                if self._rect_occupies_right_column(orct, origin_x, layout.screen_width, layout.scale):
                    ord_bot = int(orct[1]) + int(orct[3]) - ord_bot_pad - origin_y
            if getattr(self, "_checklist_visible", False):
                crct = getattr(self, "_checklist_native_rect", None)
                if self._rect_occupies_right_column(crct, origin_x, layout.screen_width, layout.scale):
                    chk_bot = int(crct[1]) + int(crct[3]) - chk_bot_pad - origin_y
            br_tops: list[int] = []
            if getattr(layout, "reserved", None):
                for rkey in ("gauge", "bottom_right_stamina_food"):
                    rr = layout.reserved.get(rkey)
                    if rr is not None and rr.height > 0:
                        br_tops.append(int(rr.y) - origin_y)
            tw_top = min(br_tops) if br_tops else None
            panel_rel_y = plan_right_stack_activity_y(
                default_y=panel_rel_y,
                panel_height=h,
                client_height=layout.screen_height,
                scale=layout.scale,
                orders_bottom=ord_bot,
                checklist_bottom=chk_bot,
                tab_wheel_top=tw_top,
            )
            if act_top_pad > 0:
                panel_rel_y = max(0, panel_rel_y - act_top_pad)
        x, y = origin_x + card_x, origin_y + panel_rel_y
        radius = min(h // 2, round(20 * layout.scale))
        prev_rect = getattr(self, "_card_native_rect", None)
        size_changed = prev_rect is not None and (prev_rect[2], prev_rect[3]) != (w, h)
        viewport_sig = (layout.origin, layout.screen_width, layout.screen_height, round(layout.scale, 3))
        prev_viewport_sig = getattr(self, "_card_viewport_sig", None)
        viewport_changed = prev_viewport_sig is not None and prev_viewport_sig != viewport_sig
        self._card_viewport_sig = viewport_sig
        self._card_native_rect = (x, y, w, h)
        self._card_round_radius = radius
        self._card_scale = layout.scale
        has_layered = bool(
            sys.platform == "win32"
            and getattr(self, "_activity_layered_image", None) is not None
        )
        per_pixel = bool(has_layered and getattr(self, "_activity_per_pixel_active", False))
        if viewport_changed:
            cur_anim = getattr(self, "_activity_anim", None)
            if isinstance(cur_anim, dict) and cur_anim.get("mode") != "hide":
                self._cancel_activity_anim()
            self._activity_recover_from = None
        if not has_layered:
            self.root.geometry(f"{w}x{h}+{x}+{y}")
        elif (viewport_changed or size_changed) and not (per_pixel and getattr(self, "_visible", False)):
            self.root.geometry(f"{w}x{h}+{x}+{y}")
        hwnd = getattr(self, "_native_hwnd", None)
        seq_pending = int(getattr(self, "_activity_event_seq", 0)) != int(getattr(self, "_activity_shown_seq", 0))
        cur_anim = getattr(self, "_activity_anim", None)
        anim_pending = (
            cur_anim is not None
            or getattr(self, "_activity_recover_from", None) is not None
            or seq_pending
        )
        if not anim_pending:
            if per_pixel and getattr(self, "_visible", False):
                target_opacity = float(getattr(getattr(self, "settings", None), "opacity", 0.80))
                self._commit_activity_surface(x, y, target_opacity, upload=True)
            elif not per_pixel:
                _apply_native_window_bounds(hwnd, x, y, w, h)
        elif (per_pixel and getattr(self, "_visible", False) and not seq_pending
              and isinstance(cur_anim, dict) and cur_anim.get("mode") == "show"):
            cur_anim["base_rect"] = (x, y, w, h)
            cur_alpha = float(getattr(self, "_activity_current_alpha", 0.0))
            cur_dx = int(getattr(self, "_activity_current_dx", 0))
            self._commit_activity_surface(x + cur_dx, y, cur_alpha, upload=True)
        if not has_layered:
            apply_rounded_window_region(hwnd, w, h, radius)

    def _position_status_bar(self, layout: OverlayLayout) -> None:
        if getattr(self, "_hotkey_overlay_hidden", False):
            return
        self._status_rect = None
        origin_x, origin_y = layout.origin
        lane = layout.status_bar
        width, height = getattr(self, "_status_content_size", (0, 0))
        if lane is None or not (0 < width <= lane.width and 0 < height <= lane.height):
            if width and height:
                self._status_draw_key = None
            self._cancel_status_slide_anim()
            self._cancel_status_fade_anim()
            self._cancel_row3_anim()
            self._status_content_size = (0, 0)
            self._status_geometry = None
            self._status_native_rect = None
            self._status_anim_bottom_y = None
            if getattr(self, "_status_visible", False) and hasattr(self, "status_root"):
                self._withdraw(self.status_root, getattr(self, "_status_native_hwnd", None))
                self._status_visible = False
                self._status_applied_region = None
            self._hide_status_watermark()
            return
        x = lane.x
        if self.status_settings.position_mode == "safe":
            scene = layout.scene_rect or Rect(0, 0, layout.screen_width, layout.screen_height)
            scene_center_x = scene.x + (scene.width // 2)
            ideal_x = scene_center_x - (width // 2)
            x = max(lane.x, min(lane.right - width, ideal_x))
        st_insets = getattr(self, "_status_visual_insets", (0, 0))
        st_bot_pad = int(st_insets[1]) if isinstance(st_insets, tuple) and len(st_insets) == 2 else 0
        anchor_bottom = min(layout.screen_height, lane.bottom + st_bot_pad) if st_bot_pad > 0 else lane.bottom
        y = anchor_bottom - height
        x += origin_x
        y += origin_y
        target_bottom = anchor_bottom + origin_y
        prev_rect = getattr(self, "_status_native_rect", None)
        prev_h = prev_rect[3] if prev_rect is not None else height
        self._status_rect = Rect(x - origin_x, y - origin_y, width, height)
        self._status_anchor_bottom = target_bottom
        self._status_native_rect = (x, y, width, height)
        geometry = f"{width}x{height}+{x}+{y}"
        hwnd = getattr(self, "_status_native_hwnd", None)
        per_pixel = bool(
            sys.platform == "win32"
            and getattr(self, "_status_layered_image", None) is not None
            and (getattr(self, "_status_per_pixel_active", False) or not getattr(self, "_status_visible", False))
        )
        radius = getattr(self, "_status_bar_radius", None) or min(height // 2, round(15 * layout.scale))
        if not per_pixel:
            region = (width, height, radius)
            if region != getattr(self, "_status_applied_region", None):
                apply_rounded_window_region(hwnd, width, height, radius)
                self._status_applied_region = region
        target_opacity = float(getattr(getattr(self, "status_settings", None), "opacity", 0.80))
        viewport_sig = (layout.origin, layout.screen_width, layout.screen_height, round(layout.scale, 3))
        prev_viewport_sig = getattr(self, "_status_viewport_sig", None)
        viewport_changed = prev_viewport_sig is not None and prev_viewport_sig != viewport_sig
        self._status_viewport_sig = viewport_sig
        if geometry != getattr(self, "_status_geometry", None) or viewport_changed:
            self._status_geometry = geometry
            current_bottom = self._current_status_anim_bottom()
            height_changed = prev_h != height
            if (not viewport_changed
                    and getattr(self, "_status_visible", False)
                    and current_bottom is not None
                    and abs(target_bottom - current_bottom) >= 2.0):
                if per_pixel:
                    cur_y = round(current_bottom) - height
                    self._commit_status_surface(x, cur_y, self._status_current_alpha or target_opacity, upload=True)
                self._start_status_slide_anim(current_bottom, float(target_bottom))
            elif (not viewport_changed
                  and getattr(self, "_status_visible", False)
                  and height_changed and per_pixel):
                self._cancel_status_slide_anim()
                self._status_anim_bottom_y = float(target_bottom)
                self._commit_status_surface(x, y, target_opacity, upload=True)
            else:
                self._cancel_status_slide_anim()
                if viewport_changed:
                    cur_fade = getattr(self, "_status_fade_anim", None)
                    if isinstance(cur_fade, dict) and not cur_fade.get("hide_on_complete"):
                        self._cancel_status_fade_anim()
                self._status_anim_bottom_y = float(target_bottom)
                if per_pixel and getattr(self, "_status_visible", False):
                    self._commit_status_surface(x, y, target_opacity, upload=True)
                elif not per_pixel:
                    self.status_root.geometry(geometry)
                    _apply_native_window_bounds(hwnd, x, y, width, height)
        elif per_pixel and getattr(self, "_status_visible", False) and getattr(self, "_status_slide_anim", None) is None:
            self._commit_status_surface(x, y, target_opacity, upload=True)

    def _load_cached_icon(self, asset_path: str | None, max_size: int):
        """Load and downscale a verified local PNG/GIF icon once per size."""
        if not asset_path:
            return None
        key = (asset_path, max(16, int(max_size)))
        cache = getattr(self, "_icon_cache", None)
        if cache is None:
            cache = self._icon_cache = {}
        if key in cache:
            return cache[key]
        import tkinter as tk
        try:
            image = None
            if pil_available() and is_tk_widget(self.root):
                try:
                    image = load_crisp_icon_photo(asset_path, key[1], master=self.root)
                except Exception:
                    image = None
            if image is None:
                image = tk.PhotoImage(master=self.root, file=asset_path)
                largest = max(image.width(), image.height())
                if largest > key[1]:
                    reduction = max(1, math.ceil(largest / key[1]))
                    image = image.subsample(reduction)
            if len(cache) >= 64:
                cache.clear()
            cache[key] = image
            return image
        except (tk.TclError, OSError):
            _LOG.warning("catalog image could not be decoded: %s", asset_path)
            return None

    def _draw(self, render: OverlayRender) -> None:
        tokens = getattr(self, "_theme_tokens", None) or resolve_theme(
            getattr(getattr(self, "settings", None), "theme", "system")
        )
        ui_font = getattr(self, "_ui_font_family", None) or tokens.font_family
        activity_key = (render, tokens, ui_font)
        if render.surface == "activity" and activity_key == getattr(self, "_activity_draw_key", None):
            return
        self._activity_draw_key = None
        min_draw_h = max(18, round(32 * min(1.0, render.scale)))
        if not render.lines or render.panel.width < 64 or render.panel.height < min_draw_h:
            self._canvas.delete("all")
            self._activity_card_width = self._activity_card_height = 0
            self._activity_image = None
            self._activity_bg_image = None
            return
        if render.surface == "activity":
            self._draw_activity(render)
            self._activity_draw_key = activity_key
            return
        canvas = self._canvas
        width, height = render.panel.width, render.panel.height
        canvas.configure(width=width, height=height, background=tokens.surface, highlightthickness=0)
        canvas.delete("all")
        gold = render.surface != "activity" and any("viền vàng" in line for line in render.lines)
        accent = render.accent or ("#FFCE73" if gold else tokens.accent)
        canvas.create_rectangle(0, 0, 4, height, fill=accent, outline="")
        icon, _, header = render.lines[0].partition(" ")
        canvas.create_text(25, 21, text=icon, fill=accent, font=("Segoe UI Emoji", -16))
        from tkinter.font import Font
        size = -12 if width > 210 else -10
        metrics = Font(root=self.root, family=ui_font, size=size, weight="bold")
        canvas.create_text(43, 21, anchor="w", text=_fit_label(header, width - 48, metrics.measure),
                           fill=accent, font=(ui_font, size, "bold"))
        canvas.create_line(16, 39, width-16, 39, fill=tokens.border)
        compact = height < 180 or width < 260
        y = 43 if compact else 47
        self._activity_image = None
        if render.asset_path and not compact:
            self._activity_image = self._load_cached_icon(render.asset_path, 40)
            if self._activity_image is not None:
                canvas.create_image(width - 16, y, anchor="ne", image=self._activity_image)
        for index, line in enumerate(render.lines[1:]):
            for source, label in (("🐟 Fish:", "Cá ·"), ("🗺 Habitat:", "Nơi xuất hiện ·"),
                                  ("# Catches:", "Số lượng ·"), ("⏱ Session:", "Lượt bắt ·"),
                                  ("⚡ Stamina:", "Thể lực ·"), ("🍎 Food:", "Thức ăn ·")):
                line = line.replace(source, label)
            size = 12 if compact else (19 if index == 0 else 14)
            available = width - (76 if self._activity_image and y < 87 else 30)
            item = canvas.create_text(16, y, anchor="nw", text=line, width=available,
                                      fill=tokens.foreground if not index else tokens.muted,
                                      font=(ui_font, -size, "bold" if not index else "normal"))
            bottom = canvas.bbox(item)[3]
            if bottom > height - 3 or canvas.bbox(item)[2] > width:
                canvas.delete(item)
                break
            y = bottom + (2 if compact else 5)

    def _draw_activity(self, render: OverlayRender) -> None:
        canvas = self._canvas
        max_width, max_height = render.panel.width, render.panel.height
        width = max_width
        self._activity_card_height = self._activity_card_width = 0
        canvas.delete("all")
        self._activity_image = None
        self._activity_bg_image = None
        self._activity_layered_image = None
        self._activity_layered_pad = 0
        self._activity_layered_key = None
        min_draw_h = max(18, round(32 * min(1.0, render.scale)))
        if not render.lines or width < 64 or max_height < min_draw_h:
            return
        scale = render.scale
        tokens = getattr(self, "_theme_tokens", None) or resolve_theme(
            getattr(getattr(self, "settings", None), "theme", "system")
        )
        ui_font = getattr(self, "_ui_font_family", None) or tokens.font_family
        is_dark = int(tokens.surface.lstrip("#")[0:2], 16) < 128
        pad_x = min(round(5 * scale), max(2, width // 14))
        pad_y = min(round(7.5 * scale), max(2, max_height // 9))
        left_pad = pad_x
        right_pad = pad_x
        accent = render.accent or tokens.accent
        canvas.configure(background=tokens.background, highlightthickness=0)
        use_pil = pil_available() and is_tk_widget(canvas) and is_tk_widget(getattr(self, "root", None))
        chrome = ActivityChromeLayout()

        if render.compact_activity:
            from tkinter.font import Font

            tier_style = resolve_activity_tier_style(render.activity_tier, is_dark=is_dark)
            title_fill = tier_style.title if tier_style is not None else tokens.foreground
            detail_fill = (
                tier_style.metadata
                if tier_style is not None
                else (tokens.accent if is_dark else tokens.muted)
            )
            has_sparkle = bool(tier_style is not None and tier_style.sparkle_primary)

            if render.asset_path and max_width >= 150 * scale:
                self._activity_image = self._load_cached_icon(render.asset_path, round(44 * scale))

            fallback_sprite_key = (
                render.activity_sprite_key
                if (self._activity_image is None and use_pil and max_width >= 150 * scale)
                else None
            )

            raw_title = render.lines[0]
            if ((self._activity_image is not None or fallback_sprite_key is not None)
                    and render.activity_icon and raw_title.startswith(render.activity_icon + " ")):
                display_raw_title = raw_title[len(render.activity_icon) + 1:]
            else:
                display_raw_title = raw_title

            meta_lines: list[str] = []
            for raw_line in render.lines[1:]:
                clean_line = raw_line[len("Nơi xuất hiện: "):] if raw_line.startswith("Nơi xuất hiện: ") else raw_line
                clean_line = clean_line.strip()
                if clean_line:
                    meta_lines.append(clean_line)
            if len(meta_lines) > 2:
                meta_lines = [meta_lines[0], " · ".join(meta_lines[1:])]

            line_count = min(3, 1 + len(meta_lines))
            base_width_1x = ACTIVITY_CARD_BASE_WIDTHS.get(line_count, ACTIVITY_CARD_FIXED_WIDTH)
            base_width = min(max_width, max(min(max_width, round(160 * scale)), round(base_width_1x * scale)))
            fixed_height = min(max_height, round(ACTIVITY_CARD_FIXED_HEIGHTS[line_count] * scale))
            ribbon_inset = round(ACTIVITY_RIBBON_INSETS[line_count] * scale) if fixed_height >= round(40 * scale) else 0

            layered_params: dict[str, Any] | None = None
            asset_root = getattr(self, "_asset_root", None)
            has_emblem = (self._activity_image is not None) or (fallback_sprite_key is not None)
            final_h = fixed_height
            tile_size = final_h if has_emblem else 0
            tile_gap = round(12 * scale) if has_emblem else 0
            emblem_left = 0 if has_emblem else round(12 * scale)
            header_left = emblem_left + tile_size + tile_gap
            tail_fade_w = round(34 * scale)
            body_right_pad = round(6 * scale) + (round(6 * scale) if has_sparkle else 0)
            eff_right_pad = body_right_pad + tail_fade_w

            act_fonts = getattr(self, "_activity_fonts", None)
            if act_fonts is None:
                act_fonts = self._activity_fonts = {}
            for density in (1, .90, .80, .70):
                factor = scale * density
                title_px = max(9, round(14.8 * factor))
                ui_locale = self._active_app_language()
                detail_px = max(8, round(12.2 * factor))
                fkey = (ui_font, title_px, detail_px)
                cached_f = act_fonts.get(fkey)
                if cached_f is None:
                    if len(act_fonts) >= 16:
                        act_fonts.clear()
                    cached_f = (
                        Font(root=self.root, family=ui_font, size=-title_px, weight="normal"),
                        Font(root=self.root, family=ui_font, size=-detail_px, weight="normal"),
                    )
                    act_fonts[fkey] = cached_f
                title_font, detail_font = cached_f

                def _measure_title(text: str) -> int:
                    w = title_font.measure(text)
                    if use_pil:
                        pw = measure_activity_text_width(
                            text, title_px, asset_root=asset_root, bold=False, scale=scale, locale=ui_locale,
                        )
                        if pw is not None:
                            w = max(w, pw)
                    return w

                def _measure_detail(text: str) -> int:
                    w = detail_font.measure(text)
                    if use_pil:
                        pw = measure_activity_text_width(
                            text, detail_px, asset_root=asset_root, bold=False, scale=scale, locale=ui_locale,
                        )
                        if pw is not None:
                            w = max(w, pw)
                    return w

                title_lh = title_font.metrics("linespace")
                detail_lh = detail_font.metrics("linespace") if meta_lines else 0
                line_gap = max(2, round(5.5 * factor)) if meta_lines else 0
                meta_gap = max(2, round(4.5 * factor)) if len(meta_lines) > 1 else 0
                body_h = max(1, final_h - 2 * ribbon_inset)

                full_title_w = _measure_title(display_raw_title)
                full_meta_w = max((_measure_detail(line) for line in meta_lines), default=0)
                needed_width = header_left + max(full_title_w, full_meta_w) + eff_right_pad
                if needed_width <= max_width:
                    width = max(base_width, needed_width)
                    name = display_raw_title
                    display_meta_lines = list(meta_lines)
                elif density > .70:
                    continue
                else:
                    width = max_width
                    text_avail = max(1, width - header_left - eff_right_pad)
                    suffix = re.search(r" ×[0-9]+$", display_raw_title)
                    name = _fit_label(
                        display_raw_title, text_avail, _measure_title,
                        suffix.group() if suffix else "",
                    )
                    display_meta_lines = [
                        _fit_label(line, text_avail, _measure_detail)
                        for line in meta_lines
                    ]
                    display_meta_lines = [line for line in display_meta_lines if line]
                if not name:
                    continue

                fixed_fade_start_x = max(
                    (tile_size // 2) if has_emblem else round(24 * scale),
                    width - tail_fade_w,
                )
                if not (sys.platform == "win32" and getattr(self, "_activity_per_pixel_active", False)):
                    canvas.configure(width=width, height=final_h)
                canvas.delete("all")

                actual_meta_block_h = (
                    len(display_meta_lines) * detail_lh
                    + max(0, len(display_meta_lines) - 1) * meta_gap
                )
                actual_text_h = title_lh + (line_gap if display_meta_lines else 0) + actual_meta_block_h
                max_text_h = (final_h - 2) if use_pil else (body_h - 2)
                if actual_text_h > max_text_h and density > .70:
                    continue

                tile_top = 0
                tile_cy = final_h / 2.0
                text_top = max(
                    ribbon_inset + 1,
                    min(final_h - ribbon_inset - actual_text_h - 1, round(tile_cy - actual_text_h / 2.0)),
                )

                title = canvas.create_text(
                    header_left, text_top, anchor="nw", text=name,
                    fill=title_fill,
                    font=(ui_font, -title_px, "normal"),
                )
                title_box = canvas.bbox(title)
                if title_box is None or title_box[2] > width - 2 or title_box[3] > final_h - 1:
                    continue

                icon_tile_box = None
                fallback_tile_box = None
                if self._activity_image is not None and tile_size > 0:
                    tx1, ty1 = emblem_left, tile_top
                    tx2, ty2 = tx1 + tile_size, ty1 + tile_size
                    if tx2 <= width - 2 and ty2 <= final_h:
                        icon_tile_box = (tx1, ty1, tx2, ty2)
                        canvas.create_image(
                            (tx1 + tx2) // 2, (ty1 + ty2) // 2,
                            anchor="center", image=self._activity_image,
                        )
                elif fallback_sprite_key is not None and tile_size > 0:
                    tx1, ty1 = emblem_left, tile_top
                    tx2, ty2 = tx1 + tile_size, ty1 + tile_size
                    if tx2 <= width - 2 and ty2 <= final_h:
                        fallback_tile_box = (tx1, ty1, tx2, ty2)

                meta_y = title_box[3] + line_gap
                meta_overflow = False
                max_text_right = max(title_box[2], header_left + _measure_title(name))
                for idx_m, m_text in enumerate(display_meta_lines):
                    meta_item = canvas.create_text(
                        header_left, meta_y, anchor="nw",
                        text=m_text,
                        fill=detail_fill,
                        font=(ui_font, -detail_px, "normal"),
                    )
                    mb = canvas.bbox(meta_item)
                    if mb is None or mb[2] > width - 2 or mb[3] > final_h - 1:
                        canvas.delete(meta_item)
                        if density > .70:
                            meta_overflow = True
                        break
                    max_text_right = max(max_text_right, mb[2], header_left + _measure_detail(m_text))
                    meta_y = mb[3] + (meta_gap if idx_m + 1 < len(display_meta_lines) else 0)
                if meta_overflow:
                    continue

                fade_start_x = min(
                    width - max(12, round(24 * scale)),
                    max(fixed_fade_start_x, max_text_right + body_right_pad),
                )
                self._activity_card_width = width
                self._activity_card_height = final_h
                chrome = ActivityChromeLayout(
                    icon_tile=icon_tile_box,
                    meta_pills=(),
                    category_pill=None,
                    badge_pill=None,
                    divider_y=None,
                    fallback_glyph_box=fallback_tile_box,
                    fallback_sprite_key=fallback_sprite_key if fallback_tile_box is not None else None,
                )
                layered_params = {
                    "title": name,
                    "meta_lines": tuple(display_meta_lines),
                    "title_px": title_px,
                    "detail_px": detail_px,
                    "header_left": header_left,
                    "text_top": text_top,
                    "line_gap": line_gap,
                    "meta_gap": meta_gap,
                    "icon_tile": icon_tile_box or fallback_tile_box,
                    "icon_path": render.asset_path if icon_tile_box is not None else None,
                    "fallback_sprite_key": fallback_sprite_key if fallback_tile_box is not None else None,
                    "fade_start_x": fade_start_x,
                    "ribbon_inset": ribbon_inset,
                }
                break

            height = self._activity_card_height
            if not height:
                canvas.delete("all")
                return
            if not (sys.platform == "win32" and getattr(self, "_activity_per_pixel_active", False)):
                canvas.configure(width=width, height=height)
            if use_pil:
                if layered_params is not None:
                    layered_img, layered_pad = render_activity_layered_image(
                        width, height, tokens,
                        title=layered_params["title"],
                        meta_lines=layered_params["meta_lines"],
                        title_px=layered_params["title_px"],
                        detail_px=layered_params["detail_px"],
                        header_left=layered_params["header_left"],
                        text_top=layered_params["text_top"],
                        line_gap=layered_params["line_gap"],
                        meta_gap=layered_params["meta_gap"],
                        icon_tile=layered_params["icon_tile"],
                        icon_path=layered_params["icon_path"],
                        fallback_sprite_key=layered_params["fallback_sprite_key"],
                        accent=accent,
                        scale=scale,
                        asset_root=getattr(self, "_asset_root", None),
                        tier=render.activity_tier,
                        fade_start_x=layered_params["fade_start_x"],
                        ribbon_inset=layered_params["ribbon_inset"],
                        locale=self._active_app_language(),
                    )
                    self._activity_layered_image = layered_img
                    self._activity_visual_insets = measure_rgba_vertical_insets(layered_img)
                    self._activity_layered_pad = layered_pad
                    self._activity_layered_key = (
                        width, height, tokens, render.activity_tier,
                        layered_params["title"], layered_params["meta_lines"],
                        layered_params["icon_path"], layered_params["fallback_sprite_key"],
                        layered_params["fade_start_x"], layered_params["ribbon_inset"], round(scale, 3),
                    )
                    if (sys.platform == "win32"
                            and getattr(self, "_activity_per_pixel_active", False)
                            and layered_img is not None):
                        return
                bg_pil = render_activity_card_image(
                    width, height, tokens,
                    accent=accent,
                    badge_bg=None,
                    scale=scale, chrome=chrome,
                    asset_root=getattr(self, "_asset_root", None),
                    tier=render.activity_tier,
                    fade_start_x=layered_params["fade_start_x"] if layered_params is not None else None,
                    ribbon_inset=layered_params["ribbon_inset"] if layered_params is not None else 0,
                )
                bg_photo = pil_to_photoimage(bg_pil, master=self.root)
                if bg_photo is not None:
                    self._activity_bg_image = bg_photo
                    bg_item = canvas.create_image(0, 0, anchor="nw", image=bg_photo)
                    canvas.tag_lower(bg_item)
                    return
            rail_fill = tier_style.surface_bottom if tier_style is not None else tokens.surface
            rail = canvas.create_rectangle(1, 1, width - 1, height - 1, fill=rail_fill, outline="")
            canvas.tag_lower(rail)
            return

        from tkinter.font import Font
        padding = pad_x
        if render.asset_path and max_width >= 220 * scale:
            self._activity_image = self._load_cached_icon(render.asset_path, round(32 * scale))
        image_width = (self._activity_image.width() + padding) if self._activity_image is not None else 0

        header, *details = render.lines
        if header in {"Hoạt động", i18n_t("activity.title", self._active_app_language())}:
            icon, title_text = "", header
        else:
            icon, _, title_text = header.partition(" ")
        for density in (1, .85):
            canvas.delete("all")
            factor = scale * density
            head_font = Font(root=self.root, family=ui_font, size=-round(16 * factor), weight="bold")
            measured_w = (round(27 * factor) if icon else 0) + head_font.measure(title_text)
            for index, line in enumerate(details, 1):
                detail_size = round((20 if index == 1 else 15) * factor)
                detail_weight = "bold" if index == 1 or index == render.accent_line else "normal"
                d_font = Font(root=self.root, family=ui_font, size=-detail_size, weight=detail_weight)
                measured_w = max(measured_w, d_font.measure(line) + (image_width if index == 1 else 0))
            width = min(max_width, max(min(max_width, round(168 * scale)), measured_w + left_pad + right_pad + round(6 * factor)))
            canvas.configure(width=width, height=max_height)
            head_y = round(21 * factor)
            if icon:
                canvas.create_text(left_pad, head_y, anchor="w", text=icon, fill=accent,
                                   font=("Segoe UI Emoji", -round(19 * factor)))
            heading = canvas.create_text(left_pad + (round(27 * factor) if icon else 0), head_y, anchor="w",
                                         text=title_text, fill=tokens.foreground,
                                         font=(ui_font, -round(16 * factor), "bold"))
            x1, y1, x2, y2 = canvas.bbox(heading)
            if x1 < 0 or y1 < 0 or x2 > width or y2 > max_height:
                continue
            if not details:
                self._activity_card_height = max_height
                chrome = ActivityChromeLayout()
                break
            divider = round(35 * factor)
            y = divider + round(6 * factor)
            if self._activity_image:
                canvas.create_image(width - right_pad, y, anchor="ne", image=self._activity_image)
            for index, line in enumerate(details, 1):
                size = round((20 if index == 1 else 15) * factor)
                available = width - left_pad - right_pad - (image_width if index == 1 else 0)
                color = tokens.muted if index > 1 else tokens.foreground
                weight = "bold" if index == 1 or index == render.accent_line else "normal"
                item = canvas.create_text(left_pad, y, anchor="nw", text=line, fill=color,
                                          width=max(1, available), font=(ui_font, -size, weight))
                bottom = canvas.bbox(item)[3]
                if bottom > max_height - 3:
                    canvas.delete(item)
                    break
                y = bottom + round(3 * factor)
            else:
                self._activity_card_height = min(max_height, y + padding)
                chrome = ActivityChromeLayout(divider_y=divider)
                break
        height = self._activity_card_height
        if not height:
            canvas.delete("all")
            return
        self._activity_card_width = width
        canvas.configure(width=width, height=height)
        if use_pil:
            bg_pil = render_activity_card_image(width, height, tokens, accent=accent, scale=scale, chrome=chrome)
            bg_photo = pil_to_photoimage(bg_pil, master=self.root)
            if bg_photo is not None:
                self._activity_bg_image = bg_photo
                bg_item = canvas.create_image(0, 0, anchor="nw", image=bg_photo)
                canvas.tag_lower(bg_item)
                return
        rail = canvas.create_rectangle(1, 1, max(2, round(4 * scale)), height - 1, fill=accent, outline="")
        canvas.tag_lower(rail)

    def _active_app_language(self) -> str:
        """Return the effective live display language for all 4 overlay surfaces.

        - When ``game_language == "auto"`` AND a verified in-game HUD/banner
          language has been detected (``_detected_game_language``), automatically
          follow the detected game language across Status Bar, Activity Overlay,
          Orders Overlay, and Farm Timers so switching Petit Planet's language
          instantly flips all overlays.
        - When ``game_language`` is explicitly pinned (not ``"auto"``) or no
          live game language is currently detected (e.g. immediately after a
          manual ``app_language`` change in Settings), use ``app_language``.
        """
        settings = getattr(self, "settings", None)
        status_settings = getattr(self, "status_settings", None)
        game_lang = normalize_game_language(
            getattr(settings, "game_language", None)
            or getattr(status_settings, "game_language", None)
            or DEFAULT_GAME_LANGUAGE,
            default=DEFAULT_GAME_LANGUAGE,
        )
        if game_lang == GAME_LANGUAGE_AUTO:
            detected = getattr(self, "_detected_game_language", None)
            if isinstance(detected, str) and detected.strip():
                norm_det = normalize_language(detected, default="")
                if norm_det:
                    return norm_det
        settings_lang = getattr(settings, "language", None)
        status_lang = getattr(status_settings, "language", None)
        return normalize_language(settings_lang or status_lang or DEFAULT_LANGUAGE)

    def _sync_recognizer_game_language(self) -> None:
        """Propagate ``game_language`` and ``edition`` into both catalog recognizers."""
        settings = getattr(self, "settings", None)
        game_lang = normalize_game_language(
            getattr(settings, "game_language", DEFAULT_GAME_LANGUAGE),
            default=DEFAULT_GAME_LANGUAGE,
        )
        edition = getattr(settings, "edition", None) if settings is not None else None
        for attr in ("catch_panel_recognizer", "activity_banner_recognizer"):
            rec = getattr(self, attr, None)
            setter = getattr(rec, "set_game_language", None)
            if callable(setter):
                setter(game_lang, edition=edition)
        if game_lang != GAME_LANGUAGE_AUTO:
            self._detected_game_language = None
            self._detected_game_language_source = None

    @property
    def detected_game_language(self) -> str | None:
        """Return the latest verified in-game language detected from HUD or banners."""
        cached = getattr(self, "_detected_game_language", None)
        if isinstance(cached, str) and cached:
            return cached
        for attr in ("catch_panel_recognizer", "activity_banner_recognizer"):
            rec = getattr(self, attr, None)
            detected = getattr(rec, "detected_game_language", None)
            if isinstance(detected, str) and detected:
                self._detected_game_language = detected
                return detected
        return None

    def _apply_detected_game_language(
        self,
        detected_lang: str | None,
        *,
        source: str = "banner",
        rerender: bool = True,
    ) -> bool:
        """Apply a verified live game language across recognizers, Status Bar, Activity Overlay, and history."""
        if not isinstance(detected_lang, str) or not detected_lang.strip():
            return False
        norm_lang = normalize_language(detected_lang, default="")
        if not norm_lang:
            return False
        settings = getattr(self, "settings", None)
        game_lang = normalize_game_language(
            getattr(settings, "game_language", DEFAULT_GAME_LANGUAGE)
            if settings is not None else DEFAULT_GAME_LANGUAGE,
            default=DEFAULT_GAME_LANGUAGE,
        )
        edition = getattr(settings, "edition", None) if settings is not None else None
        allowed = allowed_game_languages(game_lang, edition=edition)
        if norm_lang not in allowed:
            return False
        prev_lang = getattr(self, "_detected_game_language", None)
        prev_effective = self._active_app_language()
        self._detected_game_language = norm_lang
        self._detected_game_language_source = str(source or "banner")
        for attr in ("catch_panel_recognizer", "activity_banner_recognizer"):
            rec = getattr(self, attr, None)
            if rec is not None and hasattr(rec, "detected_game_language"):
                try:
                    rec.detected_game_language = norm_lang
                except Exception:
                    pass
        changed = norm_lang != prev_lang
        if changed:
            _LOG.info(
                "game_language_detected locale=%s previous=%s source=%s effective_ui=%s",
                norm_lang,
                prev_lang,
                source,
                self._active_app_language(),
            )
            self._save_hud_metrics()
        if changed or source == "hud_top_right":
            try:
                self._hot_reload_ocr_for_language(norm_lang)
            except Exception:
                _LOG.debug("OCR hot-reload after auto-detect skipped", exc_info=True)
        if rerender and (changed or self._active_app_language() != prev_effective):
            self._activity_draw_key = None
            self._status_draw_key = None
            self._status_layered_key = None
            self._activity_layered_key = None
            self._orders_layered_key = None
            self._orders_committed_state = None
            self._checklist_layered_key = None
            self._checklist_committed_state = None
            self._farm_timer_layered_key = None
            self._farm_timer_hint_layered_key = None
            self._last_status_tick_key = None
            self._published_snapshot = None
            self._refresh_ui_font_for_language(self._active_app_language())
            self._rerender_visible_surfaces_for_settings()
        return changed

    def _sync_detected_game_language(self, *, preferred_recognizer=None, source: str = "banner") -> str | None:
        """Propagate the latest auto-detected game language from the active recognizer across all surfaces."""
        candidates = []
        if preferred_recognizer is not None:
            candidates.append(preferred_recognizer)
        for attr in ("catch_panel_recognizer", "activity_banner_recognizer"):
            rec = getattr(self, attr, None)
            if rec is not None and rec not in candidates:
                candidates.append(rec)
        for rec in candidates:
            detected = getattr(rec, "detected_game_language", None)
            if isinstance(detected, str) and detected:
                self._apply_detected_game_language(detected, source=source)
                return self._detected_game_language
        return getattr(self, "_detected_game_language", None)

    def _resolve_data_dir(self) -> Path | None:
        """Return the active portable data directory for settings, lang packs, and fonts."""
        for store_attr in ("_settings_store", "_status_settings_store"):
            store = getattr(self, store_attr, None)
            path = getattr(store, "path", None)
            if path is not None:
                try:
                    return Path(path).parent
                except Exception:
                    continue
        return None

    def _refresh_ui_font_for_language(self, lang: str) -> None:
        if not hasattr(self, "root"):
            return
        try:
            from .hud_render import clear_font_caches
            clear_font_caches()
            private_family, _ = register_private_font(
                getattr(self, "_asset_root", None),
                locale=lang,
                data_dir=self._resolve_data_dir(),
            )
            self._ui_font_family = resolve_tk_font_family(self.root, private_family, fallback="Segoe UI")
        except Exception:
            pass

    def _installed_nonlatin_probe_providers(
        self,
        *,
        active_recognizer: str | None = None,
        allowed_languages: Sequence[str] | None = None,
    ) -> list[tuple[Any, tuple[str, ...]]]:
        """Build 1-shot fallback OCR providers for installed non-Latin language packs.

        Strictly inspects only non-Latin packs that are genuinely installed in
        ``<data_dir>/lang_packs/`` so auto-detect works for ``th``/``ja``/``ko``/
        ``zh-CN``/``zh-TW``/``ru`` without ever scanning uninstalled packs.
        """
        from .i18n import LATIN_LANGUAGES
        from .lang_packs import LANGUAGE_OCR_RECOGNIZER, is_language_installed
        from .ocr import OnnxOcrProvider, catch_panel_ocr_provider

        data_dir = self._resolve_data_dir()
        allowed_set = (
            {normalize_language(c, default="") for c in allowed_languages}
            if allowed_languages is not None
            else None
        )
        providers: list[tuple[Any, tuple[str, ...]]] = []
        if active_recognizer and active_recognizer != "latin":
            latin_scoped = tuple(
                c for c in LATIN_LANGUAGES if allowed_set is None or c in allowed_set
            )
            if latin_scoped:
                try:
                    lat_prov = catch_panel_ocr_provider("vi-VN", data_dir=data_dir)
                    if isinstance(lat_prov, OnnxOcrProvider):
                        providers.append((lat_prov, latin_scoped))
                except Exception:
                    pass
        rec_to_langs: dict[str, list[str]] = {}
        for code in ("th", "ja", "ko", "zh-CN", "zh-TW", "ru"):
            if allowed_set is not None and code not in allowed_set:
                continue
            rec_key = LANGUAGE_OCR_RECOGNIZER.get(code, "latin")
            if rec_key == "latin" or rec_key == active_recognizer:
                continue
            if not is_language_installed(code, data_dir=data_dir):
                continue
            rec_to_langs.setdefault(rec_key, []).append(code)

        for rec_key, langs in rec_to_langs.items():
            try:
                prov = catch_panel_ocr_provider(langs[0], data_dir=data_dir)
                if isinstance(prov, OnnxOcrProvider):
                    providers.append((prov, tuple(langs)))
            except Exception:
                continue
        return providers

    def _hot_reload_ocr_for_language(self, game_language: str, *, data_dir: Path | None = None) -> bool:
        """Hot-reload the live OCR provider across all real adapters when game_language switches script."""
        from .lang_packs import LANGUAGE_OCR_RECOGNIZER
        from .ocr import OnnxOcrProvider, UnavailableOcrProvider, catch_panel_ocr_provider

        resolved_data_dir = data_dir if data_dir is not None else self._resolve_data_dir()
        norm_game = normalize_game_language(game_language, default=DEFAULT_GAME_LANGUAGE)
        target_lang = "vi-VN" if norm_game == GAME_LANGUAGE_AUTO else norm_game
        target_rec = LANGUAGE_OCR_RECOGNIZER.get(norm_game, "latin") if norm_game != GAME_LANGUAGE_AUTO else "latin"

        current_ocr = getattr(getattr(self, "catch_panel_adapter", None), "ocr", None)
        if current_ocr is None:
            current_ocr = getattr(getattr(self, "observer", None), "_ocr", None)
        if current_ocr is None:
            current_ocr = getattr(getattr(self, "catch_panel", None), "_ocr", None)
        if isinstance(current_ocr, OnnxOcrProvider) and getattr(current_ocr, "recognizer_language", None) == target_rec:
            return False

        new_ocr = catch_panel_ocr_provider(target_lang, data_dir=resolved_data_dir)
        if isinstance(new_ocr, UnavailableOcrProvider):
            if isinstance(current_ocr, OnnxOcrProvider):
                _LOG.warning("OCR hot-reload skipped for %s (%s): keeping current recognizer", target_lang, new_ocr.diagnostic)
                return False
            return False

        cp_adapter = getattr(self, "catch_panel_adapter", None)
        targets: list[tuple[Any, str]] = [
            (getattr(self, "observer", None), "_ocr"),
            (cp_adapter, "ocr"),
            (getattr(cp_adapter, "_primary_actor", None), "ocr"),
            (getattr(cp_adapter, "ownership_resolver", None), "ocr"),
            (getattr(self, "hud_metrics_adapter", None), "ocr"),
            (getattr(self, "current_fish_adapter", None), "ocr"),
            (getattr(self, "uid_adapter", None), "ocr"),
            (getattr(self, "catch_panel", None), "_ocr"),
            (getattr(self, "hud_metrics", None), "_ocr"),
            (getattr(self, "ownership_resolver", None), "_ocr"),
        ]
        for target_obj, attr_name in targets:
            if target_obj is not None and hasattr(target_obj, attr_name):
                try:
                    setattr(target_obj, attr_name, new_ocr)
                except Exception:
                    pass
        if cp_adapter is not None and hasattr(cp_adapter, "_slot_ocr_cache"):
            try:
                cp_adapter._slot_ocr_cache.clear()
            except Exception:
                pass
        _LOG.info("OCR engine hot-reloaded live for language=%s recognizer=%s", target_lang, target_rec)
        return True

    def _hot_reload_catalog_database(self, *, data_dir: Path | None = None) -> bool:
        """Hot-reload the read-only game catalog DB across live recognizers after silent OTA update."""
        from .database import LocalDatabase, clear_active_catalog_cache, resolve_active_catalog_path

        resolved_data_dir = data_dir if data_dir is not None else self._resolve_data_dir()
        clear_active_catalog_cache()
        active_path = resolve_active_catalog_path(resolved_data_dir)
        try:
            new_db = LocalDatabase(active_path, read_only=True)
        except Exception as exc:
            _LOG.info("Catalog hot-reload skipped (%s): %s", active_path, exc)
            return False

        old_owned = getattr(self, "_owned_hot_catalog_db", None)
        swapped = False
        for attr in ("catch_panel_recognizer", "activity_banner_recognizer"):
            rec = getattr(self, attr, None)
            if rec is None:
                continue
            try:
                rec.database = new_db
                if hasattr(rec, "_catch_lookup_version"):
                    rec._catch_lookup_version = None
                if hasattr(rec, "_lookup_version"):
                    rec._lookup_version = None
                if hasattr(rec, "_version"):
                    rec._version = None
                swapped = True
            except Exception:
                pass
        if swapped:
            self._owned_hot_catalog_db = new_db
            if old_owned is not None and old_owned is not new_db:
                try:
                    old_owned.close()
                except Exception:
                    pass
            _LOG.info("Hot-reloaded active game catalog database -> %s", active_path)
            return True
        try:
            new_db.close()
        except Exception:
            pass
        return False

    def _rerender_visible_surfaces_for_settings(self, *, allow_show: bool = False) -> None:
        """Hot-reload visible Activity Overlay, Status Bar, UID Mask, and Orders immediately after a settings change."""
        if getattr(self, "_hotkey_overlay_hidden", False):
            return
        last = getattr(self, "_last_view", None)
        if last is None:
            self._sync_uid_mask()
            self._sync_orders_overlay()
            self._sync_checklist_overlay()
            return
        layout, view = last
        if layout is None or view is None:
            self._sync_uid_mask()
            self._sync_orders_overlay()
            self._sync_checklist_overlay()
            return
        active_lang = self._active_app_language()
        need_show = False
        if (hasattr(self, "_status_canvas")
                and getattr(self, "status_settings", OverlaySettings()).visible
                and (allow_show or getattr(self, "_status_visible", False) or getattr(self, "_status_content_size", (0, 0))[0] > 0)):
            status_render = self._render_status_model(layout, view)
            self._draw_status(status_render)
            self._position_status_bar(layout)
            if allow_show and not getattr(self, "_status_visible", False) and all(getattr(self, "_status_content_size", (0, 0))):
                need_show = True
            self._sync_farm_timer_dock(layout)
            self._sync_status_watermark(layout)
            self._sync_uid_mask(layout)
            self._sync_orders_overlay(layout)
            self._sync_checklist_overlay(layout)
        elif getattr(self, "_farm_timer_visible", False) or getattr(self, "_watermark_visible", False):
            self._hide_farm_timer_dock()
            self._hide_status_watermark()
            self._sync_uid_mask(layout)
            self._sync_orders_overlay(layout)
            self._sync_checklist_overlay(layout)
        else:
            self._sync_uid_mask(layout)
            self._sync_orders_overlay(layout)
            self._sync_checklist_overlay(layout)
        if (hasattr(self, "_canvas")
                and (getattr(self, "_visible", False) or allow_show)
                and self._effective_activity_enabled()
                and not getattr(self, "_activity_idle_hidden", False)):
            retention = getattr(self, "_catch_retention", None)
            display, _held = retention.current() if retention is not None else (None, False)
            if display is not None and display.verified_local:
                database = getattr(getattr(self, "catch_panel_recognizer", None), "database", None)
                visual = getattr(self, "_event_visual", (None, None))[1]
                active_burst = (
                    getattr(self, "_gather_burst", None).current(display.canonical_id)
                    if getattr(self, "_gather_burst", None) is not None
                    else None
                )
                act_render = ActivityPanelRenderer(layout).render(
                    view, display, visual, burst=active_burst, locale=active_lang, database=database,
                )
                self._place_card(layout, act_render)
                if allow_show and not getattr(self, "_visible", False):
                    need_show = True
        if need_show:
            if getattr(self, "gameplay_gate", None) is not None and getattr(self, "_published_snapshot", None) is None:
                if getattr(self, "_gameplay_active", False) and not self._scene_expired():
                    self._published_snapshot = ("settings_rerender", self._now_monotonic())
            self._show()
            self._sync_farm_timer_dock(layout)
            self._sync_status_watermark(layout)
            self._sync_uid_mask(layout)
            self._sync_orders_overlay(layout)
            self._sync_checklist_overlay(layout)

    _GATHER_COUNT_KEYS = frozenset({
        "flower_harvest", "fruit_harvest", "crop_harvest",
        "gather_flower", "gather_fruit", "gather_crop",
        "gather_wood", "gather_sap", "gather_ore",
        "gather_shell", "gather_coral", "gather_coral_branch",
        "gather_mushroom", "gather_weed",
    })

    _GATHER_CATEGORY_ALIASES = {
        "flower_harvest": "flower",
        "fruit_harvest": "fruit",
        "crop_harvest": "crop",
        "coral_branch": "coral",
        "gather_coral_branch": "coral",
    }

    def _effective_show_row2(
        self,
        status_cfg: OverlaySettings | None,
        *,
        fauna_counts: Mapping[str, Any] | None = None,
        now_mono: float | None = None,
    ) -> bool:
        """Return whether Status Bar Row 2 (fauna) should currently render, honoring per-item auto-hide."""
        row2_on = True if status_cfg is None else bool(getattr(status_cfg, "row2_enabled", True))
        if not row2_on:
            self._row2_auto_hidden = False
            return False
        if effective_master_auto_hide_seconds(status_cfg) > 0:
            self._row2_auto_hidden = False
            self._row2_auto_hide_active_val = 0
            return True
        auto_hide_s = effective_row2_auto_hide_seconds(status_cfg)
        show_map = {
            "fish": True if status_cfg is None else bool(getattr(status_cfg, "row2_show_fish", True)),
            "shellfish": True if status_cfg is None else bool(getattr(status_cfg, "row2_show_shore", True)),
            "insect": True if status_cfg is None else bool(getattr(status_cfg, "row2_show_bug", True)),
        }
        snap: tuple[tuple[str, int], ...] | None = None
        if fauna_counts is not None:
            totals: dict[str, int] = {}
            alias_to_cat = {
                "fish": "fish",
                "shellfish": "shellfish",
                "sea_creatures": "shellfish",
                "insect": "insect",
                "insects": "insect",
            }
            for raw_k, raw_v in sorted(fauna_counts.items()):
                cat = alias_to_cat.get(str(raw_k).strip().casefold())
                if cat is None or not show_map.get(cat, True):
                    continue
                if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                    val = int(raw_v)
                elif isinstance(raw_v, str) and raw_v.strip().isdigit():
                    val = int(raw_v.strip())
                else:
                    continue
                totals[cat] = totals.get(cat, 0) + val
            snap = tuple(sorted(totals.items()))
        if auto_hide_s <= 0:
            self._row2_auto_hidden = False
            self._row2_auto_hide_active_val = 0
            if snap is not None:
                self._row2_last_fauna_snapshot = snap
            return True
        now = float(self._clock() if now_mono is None else now_mono)
        if (
            getattr(self, "_row2_auto_hide_active_val", 0) != auto_hide_s
            or getattr(self, "_row2_last_activity_at", None) is None
        ):
            self._row2_auto_hide_active_val = auto_hide_s
            self._row2_last_activity_at = now
            self._row2_auto_hidden = False
        if snap is not None:
            prev_snap = getattr(self, "_row2_last_fauna_snapshot", None)
            if prev_snap is not None:
                prev_map = dict(prev_snap)
                if any(val > prev_map.get(key, 0) for key, val in snap):
                    self._row2_last_activity_at = now
                    self._row2_auto_hidden = False
                for key, val in snap:
                    if val > prev_map.get(key, 0):
                        prev_map[key] = val
                self._row2_last_fauna_snapshot = tuple(sorted(prev_map.items()))
            elif snap:
                self._row2_last_fauna_snapshot = snap
        last_at = float(self._row2_last_activity_at)
        self._row2_auto_hidden = (now - last_at) >= float(auto_hide_s)
        return not bool(self._row2_auto_hidden)

    def _effective_show_gather_row(
        self,
        status_cfg: OverlaySettings | None,
        *,
        gather_counts: Mapping[str, Any] | None = None,
        now_mono: float | None = None,
    ) -> bool:
        """Return whether Status Bar Row 3 should currently render, honoring auto-hide.

        Session gather counts are never cleared when Row 3 auto-hides; any increase
        in an enabled gather category immediately resets the timer and reveals Row 3.
        """
        show_gather = True if status_cfg is None else bool(getattr(status_cfg, "show_status_gather_row", True))
        if not show_gather:
            self._row3_auto_hidden = False
            return False
        if effective_master_auto_hide_seconds(status_cfg) > 0:
            self._row3_auto_hidden = False
            self._row3_auto_hide_active_val = 0
            return True
        auto_hide_s = effective_row3_auto_hide_seconds(status_cfg)
        enabled_map = getattr(status_cfg, "status_gather_categories", None) if status_cfg is not None else None
        snap: tuple[tuple[str, int], ...] | None = None
        if gather_counts is not None:
            totals_by_cat: dict[str, int] = {}
            for raw_k, raw_v in sorted(gather_counts.items()):
                raw_key = str(raw_k)
                stripped = raw_key.removeprefix("gather_")
                norm_k = self._GATHER_CATEGORY_ALIASES.get(
                    raw_key,
                    self._GATHER_CATEGORY_ALIASES.get(stripped, stripped),
                )
                if isinstance(enabled_map, Mapping) and enabled_map.get(norm_k, True) is False:
                    continue
                if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                    val = int(raw_v)
                elif isinstance(raw_v, str) and raw_v.strip().isdigit():
                    val = int(raw_v.strip())
                else:
                    continue
                totals_by_cat[norm_k] = totals_by_cat.get(norm_k, 0) + val
            snap = tuple(sorted(totals_by_cat.items()))
        if auto_hide_s <= 0:
            self._row3_auto_hidden = False
            self._row3_auto_hide_active_val = 0
            if snap is not None:
                self._row3_last_gather_snapshot = snap
            return True
        now = float(self._clock() if now_mono is None else now_mono)
        if (
            getattr(self, "_row3_auto_hide_active_val", 0) != auto_hide_s
            or getattr(self, "_row3_last_activity_at", None) is None
        ):
            self._row3_auto_hide_active_val = auto_hide_s
            self._row3_last_activity_at = now
            self._row3_auto_hidden = False
        if snap is not None:
            prev_snap = getattr(self, "_row3_last_gather_snapshot", None)
            if prev_snap is not None:
                prev_map = dict(prev_snap)
                if any(val > prev_map.get(key, 0) for key, val in snap):
                    self._row3_last_activity_at = now
                    self._row3_auto_hidden = False
                for key, val in snap:
                    if val > prev_map.get(key, 0):
                        prev_map[key] = val
                self._row3_last_gather_snapshot = tuple(sorted(prev_map.items()))
            elif snap:
                self._row3_last_gather_snapshot = snap
        last_at = float(self._row3_last_activity_at)
        self._row3_auto_hidden = (now - last_at) >= float(auto_hide_s)
        return not bool(self._row3_auto_hidden)

    _LEDGER_IDLE_WAKE_KEYS = frozenset({
        "fish", "shellfish", "sea_creatures", "insect", "insects", "catches",
        "flower", "fruit", "crop", "wood", "sap", "ore", "shell", "coral",
        "mushroom", "weed", "coin_pickup",
    }) | _GATHER_COUNT_KEYS

    def _effective_status_idle_collapsed(
        self,
        status_cfg: OverlaySettings | None,
        *,
        counts: Mapping[str, Any] | None = None,
        now_mono: float | None = None,
    ) -> bool:
        """Return whether Master Auto-Hide Idle is currently collapsing Status Bar to Row 1 only."""
        idle_s = effective_master_auto_hide_seconds(status_cfg)
        snap: tuple[tuple[str, int], ...] | None = None
        if counts is not None:
            pairs: list[tuple[str, int]] = []
            for raw_k, raw_v in sorted(counts.items()):
                key_s = str(raw_k).strip().casefold()
                if key_s not in self._LEDGER_IDLE_WAKE_KEYS:
                    continue
                if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
                    pairs.append((key_s, int(raw_v)))
                elif isinstance(raw_v, str) and raw_v.strip().isdigit():
                    pairs.append((key_s, int(raw_v.strip())))
            snap = tuple(pairs)
        if idle_s <= 0:
            self._status_idle_collapsed = False
            self._status_idle_auto_hide_active_val = 0
            if snap is not None:
                self._status_idle_last_counts_snapshot = snap
            return False
        now = float(self._clock() if now_mono is None else now_mono)
        ft_ctrl = getattr(self, "_farm_timer_controller", None)
        if (
            (ft_ctrl is not None and getattr(ft_ctrl, "active_category", None) is not None)
            or bool(getattr(self, "_speed_menu_open", False))
            or bool(getattr(self, "_goal_menu_open", False))
        ):
            self._status_idle_auto_hide_active_val = idle_s
            self._status_idle_last_activity_at = now
            self._status_idle_collapsed = False
            if snap is not None:
                self._status_idle_last_counts_snapshot = snap
            return False
        if (
            getattr(self, "_status_idle_auto_hide_active_val", 0) != idle_s
            or getattr(self, "_status_idle_last_activity_at", None) is None
        ):
            self._status_idle_auto_hide_active_val = idle_s
            self._status_idle_last_activity_at = now
            self._shared_hud_last_activity_at = now
            self._status_idle_collapsed = False
        if snap is not None:
            prev_snap = getattr(self, "_status_idle_last_counts_snapshot", None)
            if prev_snap is not None:
                prev_map = dict(prev_snap)
                if any(val > prev_map.get(key, 0) for key, val in snap):
                    self._status_idle_last_activity_at = now
                    self._shared_hud_last_activity_at = now
                    self._orders_last_activity_at = now
                    self._orders_idle_hidden = False
                    self._checklist_last_activity_at = now
                    self._checklist_idle_hidden = False
                    self._status_idle_collapsed = False
                for key, val in snap:
                    if val > prev_map.get(key, 0):
                        prev_map[key] = val
                self._status_idle_last_counts_snapshot = tuple(sorted(prev_map.items()))
            elif snap:
                self._status_idle_last_counts_snapshot = snap
        shared_at = getattr(self, "_shared_hud_last_activity_at", None)
        last_at = float(shared_at if shared_at is not None else self._status_idle_last_activity_at)
        self._status_idle_last_activity_at = last_at
        self._status_idle_collapsed = (now - last_at) >= float(idle_s)
        return bool(self._status_idle_collapsed)

    @staticmethod
    def _view_all_counts(view: OverlayViewModel | None) -> dict[str, Any]:
        if view is None:
            return {}
        merged: dict[str, Any] = dict(getattr(view, "activity_counts", {}) or {})
        sections = getattr(view, "status_sections", None)
        if sections is not None:
            merged.update(dict(getattr(sections, "fauna_counts", {}) or {}))
            merged.update(dict(getattr(sections, "gather_counts", {}) or {}))
        return merged

    @classmethod
    def _view_gather_counts(cls, view: OverlayViewModel | None) -> Mapping[str, Any] | None:
        if view is None:
            return None
        sections = getattr(view, "status_sections", None)
        if sections is not None:
            section_counts = getattr(sections, "gather_counts", None)
            if isinstance(section_counts, Mapping):
                return section_counts
        direct_counts = getattr(view, "gather_counts", None)
        if isinstance(direct_counts, Mapping):
            return direct_counts
        activity_counts = getattr(view, "activity_counts", None)
        if isinstance(activity_counts, Mapping):
            return {
                key: value
                for key, value in activity_counts.items()
                if key in cls._GATHER_COUNT_KEYS
            }
        return None

    def _has_enabled_gather_counts(
        self,
        status_cfg: OverlaySettings | None,
        gather_counts: Mapping[str, Any] | None,
    ) -> bool:
        if not isinstance(gather_counts, Mapping) or not gather_counts:
            return False
        enabled_map = getattr(status_cfg, "status_gather_categories", None) if status_cfg is not None else None
        for raw_k, raw_v in gather_counts.items():
            raw_key = str(raw_k)
            stripped = raw_key.removeprefix("gather_")
            norm_k = self._GATHER_CATEGORY_ALIASES.get(
                raw_key,
                self._GATHER_CATEGORY_ALIASES.get(stripped, stripped),
            )
            if isinstance(enabled_map, Mapping) and enabled_map.get(norm_k, True) is False:
                continue
            if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool) and int(raw_v) > 0:
                return True
            if isinstance(raw_v, str) and raw_v.strip().isdigit() and int(raw_v.strip()) > 0:
                return True
        return False

    def _render_status_model(
        self,
        layout: OverlayLayout,
        view: OverlayViewModel,
        *,
        update_row3_anim: bool = True,
    ) -> OverlayRender:
        status_cfg = getattr(self, "status_settings", None)
        clock_fn = getattr(self, "_clock", None)
        now_mono = float(clock_fn()) if callable(clock_fn) else time.monotonic()
        idle_collapsed = self._effective_status_idle_collapsed(
            status_cfg,
            counts=self._view_all_counts(view),
            now_mono=now_mono,
        )
        precision_farming_mode = bool(layout.status_dock_tier == STATUS_DOCK_ABOVE_FARM)
        row1_only = bool(idle_collapsed or precision_farming_mode)
        gather_counts = self._view_gather_counts(view)
        show_row2 = self._effective_show_row2(
            status_cfg,
            fauna_counts=self._view_all_counts(view),
            now_mono=now_mono,
        )
        show_gather = self._effective_show_gather_row(
            status_cfg,
            gather_counts=gather_counts,
            now_mono=now_mono,
        )
        has_gather_chips = (not row1_only) and self._has_enabled_gather_counts(status_cfg, gather_counts)
        if update_row3_anim:
            if not has_gather_chips:
                self._cancel_row3_anim()
                self._row3_anim_progress = 0.0
                self._row3_target_progress = 0.0
                self._row3_motion_initialized = bool(getattr(self, "_status_visible", False))
            else:
                target_p = 1.0 if show_gather else 0.0
                if (
                    getattr(self, "_status_visible", False)
                    and getattr(self, "_row3_motion_initialized", False)
                ):
                    prev_target = float(getattr(self, "_row3_target_progress", target_p))
                    if abs(target_p - prev_target) >= 1e-4:
                        self._start_row3_anim(target_p, now=now_mono)
                    elif getattr(self, "_row3_anim", None) is None and target_p <= 0.0:
                        self._row3_anim_progress = 0.0
                else:
                    self._cancel_row3_anim()
                    self._row3_anim_progress = target_p
                    self._row3_target_progress = target_p
                    self._row3_motion_initialized = bool(getattr(self, "_status_visible", False))
        anim_cur = getattr(self, "_row3_anim", None)
        if isinstance(anim_cur, dict) and (now_mono - float(anim_cur.get("started_at", now_mono))) >= max(0.01, float(anim_cur.get("duration", 0.0))):
            self._cancel_after("_row3_anim_after_id")
            self._row3_anim = None
            self._row3_anim_progress = max(0.0, min(1.0, float(anim_cur.get("target_progress", 0.0))))
        r3_progress = float(getattr(self, "_row3_anim_progress", 1.0 if show_gather else 0.0))
        gather_master_on = True if status_cfg is None else bool(getattr(status_cfg, "show_status_gather_row", True))
        render_gather = bool(gather_master_on and (show_gather or r3_progress > 0.0) and not row1_only)
        gather_cats = getattr(status_cfg, "status_gather_categories", None) if status_cfg is not None else None
        farm_goals = None
        goal_enabled = False
        goal_metric = DEFAULT_SESSION_GOAL_METRIC
        goal_target = DEFAULT_SESSION_GOAL_TARGET
        r1_clock = True if status_cfg is None else bool(getattr(status_cfg, "row1_show_clock", True))
        r1_play = True if status_cfg is None else bool(getattr(status_cfg, "row1_show_playtime", True))
        r1_stam = True if status_cfg is None else bool(getattr(status_cfg, "row1_show_stamina", True))
        r1_coins = True if status_cfg is None else bool(getattr(status_cfg, "row1_show_coins", True))
        r2_fish = True if status_cfg is None else bool(getattr(status_cfg, "row2_show_fish", True))
        r2_shore = True if status_cfg is None else bool(getattr(status_cfg, "row2_show_shore", True))
        r2_bug = True if status_cfg is None else bool(getattr(status_cfg, "row2_show_bug", True))
        lang = self._active_app_language()
        return StatusBarRenderer(layout).render(
            view,
            show_gather_row=render_gather,
            gather_categories=gather_cats,
            locale=lang,
            session_goal_enabled=goal_enabled,
            session_goal_metric=goal_metric,
            session_goal_target=goal_target,
            farm_goals=farm_goals,
            idle_collapsed=idle_collapsed,
            row1_only=precision_farming_mode,
            row1_show_clock=r1_clock,
            row1_show_playtime=r1_play,
            row1_show_stamina=r1_stam,
            row1_show_coins=r1_coins,
            row2_enabled=show_row2,
            row2_show_fish=r2_fish,
            row2_show_shore=r2_shore,
            row2_show_bug=r2_bug,
        )

    def _draw_status(self, render: OverlayRender, *, row3_progress: float | None = None) -> None:
        if not hasattr(self, "_status_canvas"):
            return
        from tkinter.font import Font

        ui_locale = self._active_app_language()
        raw_rows = tuple(row for row in (render.status_rows or (render.status_chips,)) if row)
        bar_rows = _compact_status_rows(raw_rows, locale=ui_locale)

        lane = render.panel
        status_theme = getattr(getattr(self, "status_settings", None), "theme", "system")
        status_tokens = resolve_theme(status_theme)
        ui_font = getattr(self, "_ui_font_family", None) or "Segoe UI"
        safe_accent = None if is_purple_hex(render.accent) else render.accent
        goal_items = render.goal_progresses or ((render.goal_progress,) if render.goal_progress is not None else ())
        if row3_progress is None:
            r3_p = float(getattr(self, "_row3_anim_progress", 1.0)) if getattr(self, "_row3_anim", None) is not None else 1.0
        else:
            r3_p = float(row3_progress)
        r3_p = max(0.0, min(1.0, r3_p))
        has_gather_in_rows = bool(
            len(bar_rows) >= 2
            and _is_gather_status_row(bar_rows[-1])
        )
        r3_p_key = (round(r3_p, 3) if r3_p < 1.0 else 1.0) if has_gather_in_rows else None
        status_cfg_draw = getattr(self, "status_settings", None)
        row1_compact = bool(getattr(status_cfg_draw, "row1_compact", False)) if status_cfg_draw is not None else False
        row2_compact = bool(getattr(status_cfg_draw, "row2_compact", False)) if status_cfg_draw is not None else False
        row3_compact = bool(getattr(status_cfg_draw, "row3_compact", False)) if status_cfg_draw is not None else False
        cache_key = (
            lane.width, lane.height, render.scale, bar_rows, safe_accent,
            status_tokens, ui_font, ui_locale, goal_items, r3_p_key,
            row1_compact, row2_compact, row3_compact,
        )
        if cache_key == getattr(self, "_status_draw_key", None):
            return
        canvas = self._status_canvas

        def clear():
            canvas.delete("all")
            if hasattr(self, "_status_bg_images"):
                self._status_bg_images.clear()
            self._status_layered_image = None
            self._status_layered_key = None
            self._status_content_size = (0, 0)
            self._status_rect = None
            self._status_bar_radius = None
            self._status_bar_box = None
            self._status_draw_key = cache_key
            self._status_geometry = None

        if not bar_rows or lane.width <= 0 or lane.height <= 0:
            clear()
            return

        if not hasattr(self, "_status_fonts"):
            self._status_fonts = {}
        if not hasattr(self, "_status_metrics"):
            self._status_metrics = {}

        use_cute_pil = bool(pil_available() and is_tk_widget(canvas) and is_tk_widget(getattr(self, "status_root", None)))
        asset_root = getattr(self, "_asset_root", None)
        attempts = (
            (1, False), (1, False), (.92, False), (.85, False), (.74, False),
            (.64, False), (.60, True), (.54, True), (.46, True), (.42, True),
        )
        selected = None
        for attempt, (density, compact) in enumerate(attempts):
            scale = render.scale * density
            min_text_px = 8
            min_icon_px = 9
            text_px = max(min_text_px, round(12.8 * scale))
            text_font = (ui_font, -text_px, "normal")
            icon_font = ("Segoe UI Emoji", -max(min_icon_px, round(13.5 * scale)))
            fonts = (text_font, icon_font)
            if fonts not in self._status_fonts:
                if len(self._status_fonts) >= 16:
                    self._status_fonts.clear()
                    self._status_metrics.clear()
                font_root = getattr(self, "status_root", None) or getattr(self, "root", None)
                self._status_fonts[fonts] = (
                    Font(root=font_root, family=text_font[0], size=text_font[1], weight="normal"),
                    Font(root=font_root, family=icon_font[0], size=icon_font[1]),
                )
            if fonts not in self._status_metrics:
                text_metrics, icon_metrics = self._status_fonts[fonts]

                def _make_measurer(tm, px):
                    def _m(t: str) -> int:
                        if use_cute_pil:
                            pw = measure_status_text_width(t, px, asset_root=asset_root, tabular=True, locale=ui_locale)
                            if pw is not None:
                                return pw
                        return tm.measure(t)
                    return lru_cache(maxsize=256)(_m)

                self._status_metrics[fonts] = (
                    _make_measurer(text_metrics, text_px),
                    lru_cache(maxsize=32)(icon_metrics.measure),
                    text_metrics.metrics("linespace"), icon_metrics.metrics("linespace"),
                )
            tight_h = attempt == 1
            padding = (
                max(3, round(6.5 * scale)) if not attempt
                else (max(3, round(4.0 * scale)) if tight_h else (max(2, round(3.5 * scale)) if not compact else 2))
            )
            single_bar_input = len(bar_rows) == 1 and len(bar_rows[0]) == 1
            bar_pad_x = (
                (padding + max(4, round(6.0 * scale))) if (single_bar_input and not attempt)
                else ((padding + max(3, round(4.0 * scale))) if not attempt else padding)
            )
            pad_y = (
                (max(2, round(2.5 * scale)) if single_bar_input else max(2, round(3.5 * scale))) if not attempt
                else (max(2, round(3.0 * scale)) if tight_h else (max(2, round(2.5 * scale)) if not compact else 2))
            )
            outer_pad = (
                (max(3, round(5.5 * scale)) if single_bar_input else max(4, round(7.0 * scale))) if not attempt
                else (max(4, round(6.0 * scale)) if tight_h else (max(3, round(5.0 * scale)) if not compact else 3))
            )
            gap = (
                max(3, round(5.5 * scale)) if not attempt
                else (max(3, round(4.0 * scale)) if tight_h else (max(2, round(3.5 * scale)) if not compact else 2))
            )
            row_gap = (
                max(5, round(10.0 * scale)) if (len(bar_rows) > 1 and not attempt)
                else (max(5, round(9.0 * scale)) if (len(bar_rows) > 1 and tight_h) else (
                    max(4, round(7.5 * scale)) if (len(bar_rows) > 1 and not compact) else max(3, round(5.5 * scale))
                ))
            )
            sprite_px = max(12, round(18.5 * scale)) if (use_cute_pil and not compact) else 0
            charm_px = max(9, round(14.0 * scale)) if (use_cute_pil and not compact) else 0
            charm_gap = max(3, round(5.5 * scale)) if (charm_px > 0 and not attempt) else (max(2, round(charm_px * 0.30)) if charm_px > 0 else 0)
            dot_side = max(4, round(7.5 * scale)) if not attempt else max(3, round(5.5 * scale))
            dot_gap = (2 * dot_side + max(2, round(charm_px * 0.28))) if charm_px > 0 else 0
            gem_px = max(7, round(charm_px * 0.80)) if charm_px > 0 else 0
            gem_gap = max(2, round(2.6 * scale)) if (gem_px > 0 and not attempt) else (max(1, round(gem_px * 0.22)) if gem_px > 0 else 0)
            tier_gap = max(3, round(5.2 * scale)) if (gem_px > 0 and not attempt) else (max(3, round(gem_px * 0.48)) if gem_px > 0 else 0)
            total_tier_gap = max(4, round(6.5 * scale)) if (gem_px > 0 and not attempt) else (max(3, round(gem_px * 0.50)) if gem_px > 0 else 0)
            icon_text_gap = max(3, round(5.0 * scale)) if not attempt else max(2, round(3.0 * scale))
            fauna_gap = max(8, round(15.0 * scale)) if not attempt else max(4, round(7.0 * scale))
            gather_gap = max(6, round(13.0 * scale)) if not attempt else max(4, round(5.5 * scale))
            gather_sub_gap = max(3, round(5.5 * scale)) if not attempt else max(2, round(4.0 * scale))
            reserved_goal_h = (
                (max(3, round(4.0 * scale)) + max(14, round(17.0 * scale)))
                if goal_items
                else 0
            )
            plan_lane = (
                replace(lane, height=max(18, lane.height - reserved_goal_h))
                if reserved_goal_h > 0 and lane.height > reserved_goal_h + 18
                else lane
            )

            bar_plan = _status_plan(
                bar_rows, plan_lane, *self._status_metrics[fonts],
                bar_pad_x, gap, compact, pad_y=pad_y, outer_pad=outer_pad,
                sprite_px=sprite_px, charm_px=charm_px, row_gap=row_gap,
                fauna_gap=fauna_gap, gather_gap=gather_gap, gather_sub_gap=gather_sub_gap,
                icon_text_gap=icon_text_gap,
                charm_gap=charm_gap, dot_gap=dot_gap, total_tier_gap=total_tier_gap,
                gem_gap=gem_gap, tier_gap=tier_gap,
                require_icons=(not compact and density >= 0.74),
                row1_compact=row1_compact,
                row2_compact=row2_compact,
                row3_compact=row3_compact,
                locale=ui_locale,
            )
            if not bar_plan and plan_lane is not lane and attempt == len(attempts) - 1:
                bar_plan = _status_plan(
                    bar_rows, lane, *self._status_metrics[fonts],
                    bar_pad_x, gap, compact, pad_y=pad_y, outer_pad=outer_pad,
                    sprite_px=sprite_px, charm_px=charm_px, row_gap=row_gap,
                    fauna_gap=fauna_gap, gather_gap=gather_gap, gather_sub_gap=gather_sub_gap,
                    icon_text_gap=icon_text_gap,
                    charm_gap=charm_gap, dot_gap=dot_gap, total_tier_gap=total_tier_gap,
                    gem_gap=gem_gap, tier_gap=tier_gap,
                    require_icons=False,
                    row1_compact=row1_compact,
                    row2_compact=row2_compact,
                    row3_compact=row3_compact,
                    locale=ui_locale,
                )
            if not bar_plan:
                continue
            selected = (
                scale, text_px, text_font, icon_font, padding, bar_pad_x, pad_y, outer_pad,
                gap, row_gap, gather_sub_gap, bar_plan, sprite_px, charm_px, compact, fonts,
                charm_gap, dot_gap, gem_px, gem_gap, tier_gap, total_tier_gap,
                icon_text_gap, fauna_gap, gather_gap,
            )
            break

        if selected is None:
            clear()
            return

        (scale, text_px, text_font, icon_font, padding, bar_pad_x, pad_y, outer_pad,
         gap, row_gap, gather_sub_gap, bar_plan, sprite_px, charm_px, compact, sel_fonts,
         charm_gap, dot_gap, gem_px, gem_gap, tier_gap, total_tier_gap,
         icon_text_gap, fauna_gap, gather_gap) = selected
        measure_text = self._status_metrics[sel_fonts][0]

        width, height, bar_planned = bar_plan
        gather_row_start_idx: int | None = None
        for r_idx in range(len(bar_planned) - 1, 0, -1):
            if _is_gather_status_row(bar_planned[r_idx][0]):
                gather_row_start_idx = r_idx
            else:
                break
        last_row_is_gather = gather_row_start_idx is not None
        animating_row3 = bool(last_row_is_gather and (0.0 < r3_p < 1.0))
        row3_alpha = 1.0 if last_row_is_gather else 0.0
        row3_slide_dy = 0
        row3_clip_bottom: int | None = None
        if last_row_is_gather and gather_row_start_idx is not None:
            r3_rows = bar_planned[gather_row_start_idx:]
            r3_block_h = sum(rh for _items, rh in r3_rows) + gather_sub_gap * max(0, len(r3_rows) - 1)
            base_rows = bar_planned[:gather_row_start_idx]
            non_r3_widths = []
            for n_items, _nh in base_rows:
                rk = {k for k, *_ in n_items}
                ig = fauna_gap if (rk and rk <= {"fish", "shellfish", "insect"}) else gap
                non_r3_widths.append(sum(slot for _, _, _, slot, _ in n_items) + ig * max(0, len(n_items) - 1))
            base_w = min(lane.width, max(non_r3_widths) + 2 * outer_pad) if non_r3_widths else width
            base_h = max(outer_pad * 2 + 12, height - (r3_block_h + row_gap))
            if r3_p <= 0.0:
                bar_planned = base_rows
                height = base_h
                width = base_w
                gather_row_start_idx = None
                last_row_is_gather = False
                row3_alpha = 0.0
            elif animating_row3:
                height = max(base_h, round(base_h + (height - base_h) * r3_p))
                width = max(min(base_w, width), round(base_w + (width - base_w) * r3_p))
                row3_alpha = max(0.0, min(1.0, (r3_p - 0.10) / 0.90))
                row3_slide_dy = round((1.0 - r3_p) * min(r3_block_h * 0.35, 8.0 * scale))
                row3_clip_bottom = max(outer_pad + 1, height - outer_pad)
        self._status_row3_last_alpha = row3_alpha
        goal_bar_specs: list[StatusGoalBarSpec] = []
        if goal_items:
            goal_strip_h = max(14, round(17.0 * scale))
            goal_top_gap = max(3, round(4.0 * scale))
            goal_row_gap = max(2, round(3.0 * scale))
            goal_label_px = max(8, round(10.5 * scale))
            goal_icon_px = max(11, round(14.0 * scale))
            goal_icon_gap = max(3, round(4.5 * scale))
            pad_x_goal = outer_pad + max(4, round(6.0 * scale))
            label_gap = max(5, round(7.0 * scale))
            col_gap = max(10, round(13.0 * scale))
            track_h = max(4, round(5.5 * scale))
            min_track_w = max(42, round(60.0 * scale)) if len(goal_items) > 1 else max(56, round(86.0 * scale))

            def _goal_icon_key(metric: str) -> str:
                return _FAUNA_DOCK_ICON_KEYS.get(metric, "")

            def _measure_goal_label(lbl: str) -> int:
                m = (
                    measure_status_text_width(lbl, goal_label_px, asset_root=asset_root, tabular=True, locale=ui_locale)
                    if use_cute_pil
                    else None
                )
                return m if m is not None else measure_text(lbl)

            measured_items = [
                (gp, _goal_icon_key(gp.metric), _measure_goal_label(gp.label))
                for gp in goal_items
            ]
            single_row_min_w = (2 * pad_x_goal) + col_gap * max(0, len(measured_items) - 1) + sum(
                (goal_icon_px + goal_icon_gap if ikey else 0) + min_track_w + label_gap + lw
                for _gp, ikey, lw in measured_items
            )
            use_horizontal = (len(measured_items) == 1) or (single_row_min_w <= lane.width)
            if use_horizontal:
                extra_goal_h = goal_top_gap + goal_strip_h
                if height + extra_goal_h <= lane.height:
                    if width < single_row_min_w and lane.width >= single_row_min_w:
                        width = single_row_min_w
                    elif width < single_row_min_w:
                        width = min(lane.width, max(width, single_row_min_w))
                    strip_cy = float(height - outer_pad + goal_top_gap) + (goal_strip_h / 2.0)
                    height += extra_goal_h
                    avail_w = max(40, width - (2 * pad_x_goal) - col_gap * max(0, len(measured_items) - 1))
                    slot_w = avail_w / float(len(measured_items))
                    for idx, (gp, ikey, lw) in enumerate(measured_items):
                        slot_left = round(pad_x_goal + idx * (slot_w + col_gap))
                        slot_right = round(slot_left + slot_w)
                        cur_x = slot_left
                        icon_cx = icon_cy = icon_sz = 0
                        if ikey:
                            icon_cx = cur_x + goal_icon_px // 2
                            icon_cy = round(strip_cy)
                            icon_sz = goal_icon_px
                            cur_x += goal_icon_px + goal_icon_gap
                        lbl_x = max(cur_x + 18 + label_gap, slot_right - lw)
                        tr_w = max(14, lbl_x - label_gap - cur_x)
                        tr_top = round(strip_cy - (track_h / 2.0))
                        goal_bar_specs.append(StatusGoalBarSpec(
                            track_left=cur_x,
                            track_top=tr_top,
                            track_width=tr_w,
                            track_height=track_h,
                            ratio=gp.ratio,
                            completed=gp.completed,
                            label=gp.label,
                            label_x=lbl_x,
                            label_cy=strip_cy,
                            label_px=goal_label_px,
                            icon_key=ikey,
                            icon_cx=icon_cx,
                            icon_cy=icon_cy,
                            icon_px=icon_sz,
                        ))
            else:
                stacked_h = goal_top_gap + len(measured_items) * goal_strip_h + max(0, len(measured_items) - 1) * goal_row_gap
                if height + stacked_h <= lane.height:
                    min_row_w = max(
                        (2 * pad_x_goal) + (goal_icon_px + goal_icon_gap if ikey else 0) + min_track_w + label_gap + lw
                        for _gp, ikey, lw in measured_items
                    )
                    if width < min_row_w:
                        width = min(lane.width, max(width, min_row_w))
                    base_y = float(height - outer_pad + goal_top_gap)
                    height += stacked_h
                    for idx, (gp, ikey, lw) in enumerate(measured_items):
                        strip_cy = base_y + idx * (goal_strip_h + goal_row_gap) + (goal_strip_h / 2.0)
                        cur_x = pad_x_goal
                        icon_cx = icon_cy = icon_sz = 0
                        if ikey:
                            icon_cx = cur_x + goal_icon_px // 2
                            icon_cy = round(strip_cy)
                            icon_sz = goal_icon_px
                            cur_x += goal_icon_px + goal_icon_gap
                        lbl_x = max(cur_x + 20 + label_gap, width - pad_x_goal - lw)
                        tr_w = max(16, lbl_x - label_gap - cur_x)
                        tr_top = round(strip_cy - (track_h / 2.0))
                        goal_bar_specs.append(StatusGoalBarSpec(
                            track_left=cur_x,
                            track_top=tr_top,
                            track_width=tr_w,
                            track_height=track_h,
                            ratio=gp.ratio,
                            completed=gp.completed,
                            label=gp.label,
                            label_x=lbl_x,
                            label_cy=strip_cy,
                            label_px=goal_label_px,
                            icon_key=ikey,
                            icon_cx=icon_cx,
                            icon_cy=icon_cy,
                            icon_px=icon_sz,
                        ))

        single_bar_pill = len(bar_planned) == 1 and len(bar_planned[0][0]) == 1 and not goal_bar_specs
        bar_radius = (height // 2) if single_bar_pill else min(round(14 * render.scale), height // 2)
        bar_capsule = (0, 0, width, height, bar_radius)

        pill_specs: list[StatusPillSpec] = []
        layered_text_runs: list[StatusTextRun] = []
        row3_pill_specs: list[StatusPillSpec] = []
        row3_layered_text_runs: list[StatusTextRun] = []
        row_dividers: list[int] = []
        row3_divider_y: int | None = None
        draw_entries: list[tuple[str, int, int, int, int, str, str, int,
                                 tuple[int, int, int, int] | None,
                                 list[tuple[str, int, str]]]] = []

        top_cursor = outer_pad
        for row_idx, (items, row_height) in enumerate(bar_planned):
            is_gather_subrow = bool(gather_row_start_idx is not None and row_idx >= gather_row_start_idx)
            is_anim_r3_row = bool(animating_row3 and is_gather_subrow)
            is_r3_continuation = bool(gather_row_start_idx is not None and row_idx > gather_row_start_idx)
            if row_idx > 0 and not is_r3_continuation:
                div_pos = top_cursor - row_gap // 2
                if is_anim_r3_row:
                    row3_divider_y = div_pos
                else:
                    row_dividers.append(div_pos)
            row_keys = {k for k, *_ in items}
            if row_keys and row_keys <= {"fish", "shellfish", "insect"}:
                item_gap = fauna_gap
            elif row_keys and all(k.startswith("gather_") or k.endswith("_harvest") for k in row_keys):
                item_gap = gather_gap
            else:
                item_gap = gap
            row_w = sum(slot for _, _, _, slot, _ in items) + item_gap * max(0, len(items) - 1)
            left_cursor = max(outer_pad, (width - row_w) // 2)
            row_top = top_cursor + (row3_slide_dy if is_anim_r3_row else 0)
            target_pills = row3_pill_specs if is_anim_r3_row else pill_specs
            target_runs = row3_layered_text_runs if is_anim_r3_row else layered_text_runs
            for key, content, icon, slot, icon_width in items:
                sprite_box = None
                inline_charms: list[tuple[str, int, int, int]] = []
                tier_gems: list[tuple[str, int, int, int]] = []
                text_runs: list[tuple[str, int, str]] = []
                cy = row_top + row_height / 2.0
                cy_int = round(cy)

                if use_cute_pil and key == "system" and charm_px > 0 and "\n" not in content:
                    segs = _parse_system_segments(content)
                    eff_c_px = 0 if row1_compact else charm_px
                    eff_c_gap = 0 if row1_compact else charm_gap
                    needed = _system_segments_width(segs, measure_text, eff_c_px, eff_c_gap, dot_gap)
                    inner = slot - 2 * bar_pad_x
                    if segs and needed <= inner:
                        cursor_x = left_cursor + bar_pad_x + max(0, (inner - needed) // 2)
                        for idx, (seg_kind, seg_text) in enumerate(segs):
                            if idx > 0:
                                dot_cx = cursor_x + dot_gap // 2
                                inline_charms.append(("dot", dot_cx, cy_int, charm_px))
                                cursor_x += dot_gap
                            if not row1_compact and seg_kind != "playtime":
                                charm_cx = cursor_x + charm_px // 2
                                inline_charms.append((seg_kind, charm_cx, cy_int, charm_px))
                                text_x = cursor_x + charm_px + charm_gap
                            else:
                                text_x = cursor_x
                            text_runs.append((seg_kind, text_x, seg_text))
                            target_runs.append(StatusTextRun(
                                x=text_x, cy=cy, text=seg_text,
                                color_role=seg_kind if seg_kind in {"stamina", "coins"} else "foreground",
                                tabular_digits=True,
                            ))
                            cursor_x = text_x + _stable_text_width(seg_text, measure_text)
                elif use_cute_pil and ((icon and icon_width > 0 and sprite_px > 0) or (key in {"fish", "shellfish", "insect"} and row2_compact)):
                    if icon and icon_width > 0 and sprite_px > 0:
                        diam = min(row_height - 2, sprite_px)
                        sx1 = left_cursor + max(3, bar_pad_x - 1)
                        sy1 = row_top + (row_height - diam) // 2
                        sprite_box = (sx1, sy1, sx1 + diam, sy1 + diam)
                        text_x = sprite_box[2] + icon_text_gap
                    else:
                        text_x = left_cursor + bar_pad_x
                    if key in {"fish", "shellfish", "insect"} and "\x1f" in content and gem_px > 0:
                        base_text, tiers = _parse_fauna_display(content)
                        text_runs.append(("foreground", text_x, base_text))
                        target_runs.append(StatusTextRun(
                            x=text_x, cy=cy, text=base_text, color_role="foreground", tabular_digits=True,
                        ))
                        cur_x = text_x + _stable_text_width(base_text, measure_text) + total_tier_gap
                        for t_idx, (tk, cnt) in enumerate(tiers):
                            if t_idx > 0:
                                cur_x += tier_gap
                            gem_cx = cur_x + gem_px // 2
                            tier_gems.append((tk, gem_cx, cy_int, gem_px))
                            num_x = cur_x + gem_px + gem_gap
                            role = "tier_purple" if tk == "purple" else "tier_gold"
                            text_runs.append((role, num_x, cnt))
                            target_runs.append(StatusTextRun(
                                x=num_x, cy=cy, text=cnt, color_role=role, tabular_digits=True,
                            ))
                            cur_x = num_x + _stable_text_width(cnt, measure_text)
                    else:
                        plain_text = _plain_fauna_display(content)
                        text_runs.append(("foreground", text_x, plain_text))
                        target_runs.append(StatusTextRun(
                            x=text_x, cy=cy, text=plain_text, color_role="foreground", tabular_digits=True,
                        ))
                else:
                    plain_text = _plain_fauna_display(content)
                    tx = left_cursor + bar_pad_x + icon_width
                    target_runs.append(StatusTextRun(
                        x=tx, cy=cy, text=plain_text, color_role="foreground", tabular_digits=True,
                    ))

                target_pills.append(StatusPillSpec(
                    key=key, left=left_cursor, top=row_top, width=slot, height=row_height,
                    sprite_box=sprite_box, inline_charms=tuple(inline_charms),
                    tier_gems=tuple(tier_gems),
                ))
                if not is_anim_r3_row or row3_alpha > 0.05:
                    draw_entries.append((
                        key, left_cursor, row_top, slot, row_height, content, icon, icon_width,
                        sprite_box, text_runs,
                    ))
                left_cursor += slot + item_gap
            next_is_r3_cont = bool(
                gather_row_start_idx is not None
                and row_idx >= gather_row_start_idx
                and (row_idx + 1) < len(bar_planned)
            )
            top_cursor += row_height + (gather_sub_gap if next_is_r3_cont else row_gap)

        previous = getattr(self, "_status_tag", "status_b")
        tag = "status_a" if previous == "status_b" else "status_b"
        hidden = {"tags": (tag,), "state": "hidden"}
        bg_photo = None
        if use_cute_pil:
            self._status_layered_image = render_status_bar_image(
                width, height, pill_specs, status_tokens,
                scale=render.scale,
                transparent_outer=True,
                bar_capsule=bar_capsule,
                asset_root=asset_root,
                row_dividers=tuple(row_dividers),
                text_runs=tuple(layered_text_runs),
                text_px=text_px,
                locale=ui_locale,
                goal_bars=tuple(goal_bar_specs),
                row3_pills=tuple(row3_pill_specs),
                row3_text_runs=tuple(row3_layered_text_runs),
                row3_divider_y=row3_divider_y,
                row3_alpha=row3_alpha,
                row3_clip_bottom=row3_clip_bottom,
            )
            self._status_visual_insets = measure_rgba_vertical_insets(self._status_layered_image)
            self._status_layered_key = cache_key
            if (sys.platform == "win32"
                    and getattr(self, "_status_per_pixel_active", False)
                    and self._status_layered_image is not None):
                self._status_tag = tag
                self._status_draw_key = cache_key
                self._status_rect = None
                self._status_content_size = (width, height)
                self._status_bar_radius = bar_radius
                self._status_bar_box = (0, 0, width, height)
                _LOG.debug("status chips=%s size=%sx%s (per-pixel)", render.lines, width, height)
                return
            bg_pil = render_status_bar_image(
                width, height, pill_specs, status_tokens,
                scale=render.scale,
                bar_capsule=bar_capsule,
                asset_root=asset_root,
                row_dividers=tuple(row_dividers),
                goal_bars=tuple(goal_bar_specs),
                row3_pills=tuple(row3_pill_specs),
                row3_divider_y=row3_divider_y,
                row3_alpha=row3_alpha,
                row3_clip_bottom=row3_clip_bottom,
            )
            bg_photo = pil_to_photoimage(bg_pil, master=getattr(self, "status_root", None))
        else:
            self._status_layered_image = None
            self._status_layered_key = None
        if not hasattr(self, "_status_bg_images"):
            self._status_bg_images = {}
        try:
            if bg_photo is not None:
                self._status_bg_images[tag] = bg_photo
                canvas.create_image(0, 0, anchor="nw", image=bg_photo, **hidden)

            is_dark_status = int(status_tokens.surface.lstrip("#")[0:2], 16) < 128
            icon_tint = "#f6df9d" if is_dark_status else "#5a4332"
            stamina_tint = "#f7c57c" if is_dark_status else "#9a5712"
            coins_tint = "#f8de7a" if is_dark_status else "#8f5e0c"
            tier_purple_tint = "#e8d0ff" if is_dark_status else "#6d34b8"
            tier_gold_tint = "#ffe27a" if is_dark_status else "#9e6608"
            for (key, left, top, slot, row_height, content, icon, icon_width,
                 sprite_box, text_runs) in draw_entries:
                center = top + row_height / 2
                color = status_tokens.foreground
                if bg_photo is not None:
                    rect_fill = ""
                    rect_outline = ""
                else:
                    raw_fill = status_tokens.surface_alt
                    rect_fill = status_tokens.highlight if is_purple_hex(raw_fill) else raw_fill
                    rect_outline = ""
                canvas.create_rectangle(left, top, left + slot, top + row_height,
                                        fill=rect_fill, outline=rect_outline, **hidden)
                if bg_photo is not None and text_runs:
                    for seg_kind, tx, seg_text in text_runs:
                        seg_col = (
                            coins_tint if seg_kind == "coins"
                            else stamina_tint if seg_kind == "stamina"
                            else tier_purple_tint if seg_kind == "tier_purple"
                            else tier_gold_tint if seg_kind == "tier_gold"
                            else color
                        )
                        canvas.create_text(tx, center, anchor="w", text=seg_text,
                                           fill=seg_col, font=text_font, **hidden)
                elif bg_photo is not None and sprite_box is not None:
                    text_x = sprite_box[2] + max(4, round(4.5 * scale))
                    canvas.create_text(text_x, center, anchor="w", text=_plain_fauna_display(content),
                                       fill=color, font=text_font, **hidden)
                else:
                    if icon:
                        canvas.create_text(left + bar_pad_x, center, anchor="w", text=icon,
                                           fill=icon_tint, font=icon_font, **hidden)
                    canvas.create_text(left + bar_pad_x + icon_width, center, anchor="w",
                                       text=_plain_fauna_display(content),
                                       fill=color, font=text_font, **hidden)

            canvas.configure(width=width, height=height, background=status_tokens.background, highlightthickness=0)
            canvas.itemconfigure(tag, state="normal")
            canvas.delete(previous)
            self._status_bg_images.pop(previous, None)
        except Exception:
            canvas.delete(tag)
            self._status_bg_images.pop(tag, None)
            raise
        self._status_tag = tag
        self._status_draw_key = cache_key
        self._status_rect = None
        self._status_content_size = (width, height)
        self._status_bar_radius = bar_radius
        self._status_bar_box = (0, 0, width, height)
        _LOG.debug("status chips=%s size=%sx%s", render.lines, width, height)

    def render_snapshot(self, snapshot) -> OverlayRender:
        """Render a composed intelligence snapshot without invoking any input path."""
        self._roll_status_session(utcnow())
        width, height = self._last_frame_size
        defaults = OverlayLayout.compact_default(width, height, panel_width=self._PANEL_WIDTH, panel_height=self._PANEL_HEIGHT)
        settings = clamp_overlay_settings(getattr(self, "settings", OverlaySettings()), screen_width=width, screen_height=height)
        panel = defaults.panel if settings.position_mode == "safe" else Rect(
            settings.x, settings.y, settings.width, settings.height
        )
        layout = OverlayLayout(width, height, panel, defaults.reserved, defaults.status_bar)
        render = OverlayRenderer(layout).render_intelligence(snapshot)
        if getattr(self, "_pending", None) is not None or getattr(self, "gameplay_gate", None) is not None:
            return render
        self._draw(render)
        self._position(layout)
        if hasattr(self, "_status_canvas"):
            status_view = replace(OverlayViewModel.from_intelligence(snapshot),
                                  activity_clock=os_local_time(utcnow()).strftime("%H:%M:%S"))
            self._draw_status(self._render_status_model(layout, status_view))
            self._position_status_bar(layout)
        self._card_available = True
        self._show()
        return render

    def _settings_changed(
        self,
        settings: OverlaySettings,
        *,
        _rerender: bool = True,
        _prev_override: OverlaySettings | None = None,
    ) -> None:
        prev_settings = _prev_override if _prev_override is not None else getattr(self, "settings", None)
        prev_lang = getattr(prev_settings, "language", None)
        prev_act_enabled = (
            bool(getattr(prev_settings, "activity_overlay_enabled", True) and getattr(prev_settings, "visible", True))
            if prev_settings is not None else True
        )
        prev_act_idle_hidden = bool(getattr(self, "_activity_idle_hidden", False))
        self.settings = settings
        if _rerender and hasattr(self, "status_settings") and self.status_settings is not None:
            sync_updates: dict[str, Any] = {}
            for shared_attr in (
                "locale",
                "language",
                "game_language",
                "theme",
                "opacity",
                "streamer_mode",
                "exclude_from_capture",
                "tracking_uid_override",
                "hud_transition_ms",
                "master_auto_hide_enabled",
                "master_auto_hide_seconds",
            ):
                new_val = getattr(settings, shared_attr, None)
                if getattr(self.status_settings, shared_attr, None) != new_val:
                    sync_updates[shared_attr] = new_val
            if sync_updates:
                self.status_settings = replace(self.status_settings, **sync_updates)
        self._theme_tokens = resolve_theme(getattr(settings, "theme", "system"))
        self._invalidate_all_layered_surfaces()
        if prev_lang is not None and prev_lang != settings.language:
            self._detected_game_language = None
            self._detected_game_language_source = None
            self._checklist_items_cache = None
            try:
                from .i18n import clear_locale_cache
                clear_locale_cache()
            except Exception:
                pass
            self._refresh_ui_font_for_language(settings.language)
        elif prev_lang != settings.language:
            self._checklist_items_cache = None
            self._refresh_ui_font_for_language(settings.language)
        prev_game_lang = getattr(prev_settings, "game_language", None)
        if prev_game_lang != settings.game_language:
            try:
                self._hot_reload_ocr_for_language(settings.game_language)
            except Exception:
                _LOG.debug("OCR hot-reload skipped", exc_info=True)
            if normalize_game_language(settings.game_language, default=DEFAULT_GAME_LANGUAGE) == GAME_LANGUAGE_AUTO:
                self._hud_lang_reprobe_needed = True
                self._hud_lang_probe_attempts = 0
                self._hud_lang_last_probe_mono = -999.0
        self._sync_recognizer_game_language()
        prev_uid_override = getattr(prev_settings, "tracking_uid_override", None)
        new_uid_override = getattr(settings, "tracking_uid_override", None)
        if (
            isinstance(new_uid_override, str)
            and new_uid_override.strip().isdigit()
            and new_uid_override.strip().strip("0")
            and new_uid_override != prev_uid_override
            and new_uid_override != getattr(self, "_active_uid", None)
        ):
            try:
                self._apply_detected_uid(
                    SimpleNamespace(uid=new_uid_override.strip(), locked=True, confidence=1.0),
                    None,
                    observed_at=utcnow(),
                )
            except Exception:
                _LOG.debug("Live tracking_uid_override apply skipped", exc_info=True)
        try:
            self._canvas.configure(background=self._theme_tokens.background,
                                   highlightbackground=self._theme_tokens.accent)
        except Exception:
            pass
        if hasattr(self, "_catch_retention"):
            self._catch_retention.hold_ms = self.catch_hold_ms
        cur_act_anim = getattr(self, "_activity_anim", None)
        if isinstance(cur_act_anim, dict) and cur_act_anim.get("mode") in ("show", "update"):
            cur_act_anim["target_alpha"] = float(settings.opacity)
        try:
            if sys.platform != "win32":
                self.root.attributes("-alpha", settings.opacity)
        except Exception:
            pass
        if sys.platform == "win32":
            excl = self._effective_hud_exclude(settings)
            if getattr(self, "_native_hwnd", None):
                _apply_display_affinity(self._native_hwnd, excl)
            if getattr(self, "_status_native_hwnd", None):
                _apply_display_affinity(self._status_native_hwnd, excl)
            if getattr(self, "_farm_timer_native_hwnd", None):
                _apply_display_affinity(self._farm_timer_native_hwnd, excl)
            if getattr(self, "_farm_timer_hint_native_hwnd", None):
                _apply_display_affinity(self._farm_timer_hint_native_hwnd, excl)
            if getattr(self, "_watermark_native_hwnd", None):
                _apply_display_affinity(self._watermark_native_hwnd, excl)
            if getattr(self, "_orders_native_hwnd", None):
                _apply_display_affinity(self._orders_native_hwnd, excl)
            if getattr(self, "_checklist_native_hwnd", None):
                _apply_display_affinity(self._checklist_native_hwnd, excl)
        self._orders_layered_key = None
        self._checklist_layered_key = None
        eff_act_s = effective_activity_auto_hide_seconds(settings)
        self._activity_idle_explicit_override = False
        self.activity_idle_hide_seconds = float(eff_act_s) if eff_act_s > 0 else 0.0
        if eff_act_s <= 0:
            if isinstance(getattr(self, "_activity_anim", None), dict) and self._activity_anim.get("mode") == "hide":
                self._cancel_activity_anim()
            self._activity_idle_hidden = False
        elif prev_settings is None or effective_activity_auto_hide_seconds(prev_settings) != eff_act_s:
            if isinstance(getattr(self, "_activity_anim", None), dict) and self._activity_anim.get("mode") == "hide":
                self._cancel_activity_anim()
            if getattr(self, "_visible", False):
                self._last_banner_at = self._now_monotonic()
            self._activity_idle_hidden = False
        if not self._effective_activity_enabled():
            self._cancel_activity_anim()
            if sys.platform == "win32" and self._native_hwnd:
                user32 = _private_win32_dll("user32")
                user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
                user32.ShowWindow.restype = wintypes.BOOL
                user32.ShowWindow(wintypes.HWND(self._native_hwnd), 0)
            self.root.withdraw()
            self._visible = False
            if _rerender:
                self._sync_uid_mask()
                self._sync_orders_overlay()
        elif _rerender:
            allow_show = (not prev_act_enabled) or (prev_act_idle_hidden and not self._activity_idle_hidden)
            self._rerender_visible_surfaces_for_settings(allow_show=allow_show)

    def _status_settings_changed(
        self,
        settings: OverlaySettings,
        *,
        _rerender: bool = True,
        _prev_override: OverlaySettings | None = None,
    ) -> None:
        prev_status = _prev_override if _prev_override is not None else getattr(self, "status_settings", None)
        prev_lang = getattr(prev_status, "language", None)
        prev_visible = True if prev_status is None else bool(getattr(prev_status, "visible", True))
        prev_master_on = False if prev_status is None else bool(getattr(prev_status, "master_auto_hide_enabled", False))
        new_master_on = bool(getattr(settings, "master_auto_hide_enabled", False))
        master_toggled = prev_status is not None and (prev_master_on != new_master_on)

        prev_r2_hide = effective_row2_auto_hide_seconds(prev_status) if prev_status is not None else 0
        new_r2_hide = effective_row2_auto_hide_seconds(settings)
        r2_toggle_changed = prev_status is not None and (
            bool(getattr(prev_status, "row2_auto_hide_enabled", False)) != bool(getattr(settings, "row2_auto_hide_enabled", False))
            or bool(getattr(prev_status, "row2_enabled", True)) != bool(getattr(settings, "row2_enabled", True))
        )
        if new_r2_hide <= 0:
            self._row2_auto_hide_active_val = 0
            self._row2_last_activity_at = None
            self._row2_auto_hidden = False
        elif new_r2_hide != prev_r2_hide or master_toggled or r2_toggle_changed:
            self._row2_auto_hide_active_val = new_r2_hide
            self._row2_last_activity_at = float(self._clock())
            self._row2_auto_hidden = False

        prev_auto_hide = effective_row3_auto_hide_seconds(prev_status) if prev_status is not None else 0
        new_auto_hide = effective_row3_auto_hide_seconds(settings)
        r3_toggle_changed = prev_status is not None and (
            bool(getattr(prev_status, "row3_auto_hide_enabled", False)) != bool(getattr(settings, "row3_auto_hide_enabled", False))
            or bool(getattr(prev_status, "show_status_gather_row", True)) != bool(getattr(settings, "show_status_gather_row", True))
            or getattr(prev_status, "status_gather_categories", None) != getattr(settings, "status_gather_categories", None)
        )
        if new_auto_hide <= 0:
            self._row3_auto_hide_active_val = 0
            self._row3_last_activity_at = None
            self._row3_auto_hidden = False
        elif new_auto_hide != prev_auto_hide or master_toggled or r3_toggle_changed:
            self._row3_auto_hide_active_val = new_auto_hide
            self._row3_last_activity_at = float(self._clock())
            self._row3_auto_hidden = False

        prev_idle = effective_master_auto_hide_seconds(prev_status) if prev_status is not None else 0
        new_idle = effective_master_auto_hide_seconds(settings)
        if new_idle <= 0:
            self._status_idle_auto_hide_active_val = 0
            self._status_idle_last_activity_at = None
            self._status_idle_collapsed = False
        else:
            dock_or_bar_changed = prev_status is None or any(
                getattr(prev_status, attr, None) != getattr(settings, attr, None)
                for attr in (
                    "master_auto_hide_enabled",
                    "master_auto_hide_seconds",
                    "status_auto_hide_seconds",
                    "show_farm_rate_on_status",
                    "show_farm_goal_button",
                    "farm_timer_side",
                    "farm_goals",
                    "session_goal_enabled",
                    "row1_compact",
                    "row1_show_clock",
                    "row1_show_playtime",
                    "row1_show_stamina",
                    "row1_show_coins",
                    "row2_enabled",
                    "row2_compact",
                    "row2_show_fish",
                    "row2_show_shore",
                    "row2_show_bug",
                    "row3_compact",
                    "show_status_gather_row",
                    "status_gather_categories",
                    "visible",
                )
            )
            if new_idle != prev_idle or dock_or_bar_changed:
                now_cfg = float(self._clock())
                self._status_idle_auto_hide_active_val = new_idle
                self._status_idle_last_activity_at = now_cfg
                self._shared_hud_last_activity_at = now_cfg
                self._status_idle_collapsed = False

        prev_act_hide = effective_activity_auto_hide_seconds(prev_status) if prev_status is not None else -1
        new_act_hide = effective_activity_auto_hide_seconds(settings)
        self._activity_idle_explicit_override = False
        self.activity_idle_hide_seconds = float(new_act_hide) if new_act_hide > 0 else 0.0
        if new_act_hide <= 0:
            if isinstance(getattr(self, "_activity_anim", None), dict) and self._activity_anim.get("mode") == "hide":
                self._cancel_activity_anim()
            self._activity_idle_hidden = False
        elif new_act_hide != prev_act_hide or master_toggled:
            if isinstance(getattr(self, "_activity_anim", None), dict) and self._activity_anim.get("mode") == "hide":
                self._cancel_activity_anim()
            if getattr(self, "_visible", False):
                self._last_banner_at = float(self._clock())
            self._activity_idle_hidden = False

        prev_ord_hide = effective_orders_auto_hide_seconds(prev_status) if prev_status is not None else 0
        new_ord_hide = effective_orders_auto_hide_seconds(settings)
        if new_ord_hide <= 0:
            self._orders_idle_active_val = 0
            self._orders_idle_hidden = False
        elif new_ord_hide != prev_ord_hide or master_toggled or (
            prev_status is None
            or getattr(prev_status, "orders_overlay_compact", False) != getattr(settings, "orders_overlay_compact", False)
            or getattr(prev_status, "show_orders_overlay", True) != getattr(settings, "show_orders_overlay", True)
            or bool(getattr(prev_status, "orders_auto_hide_enabled", False)) != bool(getattr(settings, "orders_auto_hide_enabled", False))
        ):
            self._orders_idle_active_val = new_ord_hide
            self._orders_last_activity_at = float(self._clock())
            self._orders_idle_hidden = False
        prev_chk_hide = effective_checklist_auto_hide_seconds(prev_status) if prev_status is not None else 0
        new_chk_hide = effective_checklist_auto_hide_seconds(settings)
        if new_chk_hide <= 0:
            self._checklist_idle_active_val = 0
            self._checklist_idle_hidden = False
        elif new_chk_hide != prev_chk_hide or master_toggled or (
            prev_status is None
            or getattr(prev_status, "checklist_overlay_compact", False) != getattr(settings, "checklist_overlay_compact", False)
            or getattr(prev_status, "show_checklist_overlay", True) != getattr(settings, "show_checklist_overlay", True)
            or bool(getattr(prev_status, "checklist_auto_hide_enabled", False)) != bool(getattr(settings, "checklist_auto_hide_enabled", False))
        ):
            self._checklist_idle_active_val = new_chk_hide
            self._checklist_last_activity_at = float(self._clock())
            self._checklist_idle_hidden = False
        first_dock_check = not bool(getattr(self, "_farm_timer_hint_checked_init", False))
        self._farm_timer_hint_checked_init = True
        prev_any_dock = (
            False
            if first_dock_check
            else bool(
                getattr(prev_status, "show_farm_rate_on_status", False)
                or getattr(prev_status, "show_farm_goal_button", False)
            )
        )
        new_any_dock = bool(
            getattr(settings, "show_farm_rate_on_status", False)
            or getattr(settings, "show_farm_goal_button", False)
        )
        hint_seen = bool(
            getattr(settings, "farm_dock_hint_seen", False)
            or getattr(self, "_farm_timer_hint_seen_session", False)
        )
        if new_any_dock and not prev_any_dock and not hint_seen:
            self._farm_timer_hint_requested = True
            self._farm_timer_hint_until = 0.0
        elif not new_any_dock:
            self._farm_timer_hint_requested = False
            self._farm_timer_hint_until = 0.0
            self._hide_farm_timer_hint()
        self.status_settings = settings
        if _rerender and hasattr(self, "settings") and self.settings is not None:
            sync_updates = {}
            for shared_attr in (
                "locale",
                "language",
                "game_language",
                "theme",
                "opacity",
                "streamer_mode",
                "exclude_from_capture",
                "hud_transition_ms",
                "master_auto_hide_enabled",
                "master_auto_hide_seconds",
            ):
                new_val = getattr(settings, shared_attr, None)
                if getattr(self.settings, shared_attr, None) != new_val:
                    sync_updates[shared_attr] = new_val
            if sync_updates:
                self.settings = replace(self.settings, **sync_updates)
        status_tokens = resolve_theme(getattr(settings, "theme", "system"))
        self._invalidate_all_layered_surfaces()
        if prev_lang is not None and prev_lang != settings.language:
            self._detected_game_language = None
            self._detected_game_language_source = None
            self._checklist_items_cache = None
            try:
                from .i18n import clear_locale_cache
                clear_locale_cache()
            except Exception:
                pass
            self._refresh_ui_font_for_language(settings.language)
        elif prev_lang != settings.language:
            self._checklist_items_cache = None
            self._refresh_ui_font_for_language(settings.language)
        prev_game_lang = getattr(prev_status, "game_language", None)
        if prev_game_lang != settings.game_language:
            try:
                self._hot_reload_ocr_for_language(settings.game_language)
            except Exception:
                _LOG.debug("OCR hot-reload skipped", exc_info=True)
            if normalize_game_language(settings.game_language, default=DEFAULT_GAME_LANGUAGE) == GAME_LANGUAGE_AUTO:
                self._hud_lang_reprobe_needed = True
                self._hud_lang_probe_attempts = 0
                self._hud_lang_last_probe_mono = -999.0
        self._sync_recognizer_game_language()
        cur_status_fade = getattr(self, "_status_fade_anim", None)
        if isinstance(cur_status_fade, dict) and not cur_status_fade.get("hide_on_complete"):
            cur_status_fade["target_alpha"] = float(settings.opacity)
        cur_ord_fade = getattr(self, "_orders_fade_anim", None)
        if isinstance(cur_ord_fade, dict) and not cur_ord_fade.get("hide_on_complete"):
            cur_ord_fade["target_alpha"] = float(settings.opacity)
        cur_chk_fade = getattr(self, "_checklist_fade_anim", None)
        if isinstance(cur_chk_fade, dict) and not cur_chk_fade.get("hide_on_complete"):
            cur_chk_fade["target_alpha"] = float(settings.opacity)
        try:
            self._status_canvas.configure(background=status_tokens.background,
                                          highlightbackground=status_tokens.accent)
        except Exception:
            pass
        if hasattr(self, "status_root"):
            try:
                if sys.platform != "win32":
                    self.status_root.attributes("-alpha", settings.opacity)
            except Exception:
                pass
            if sys.platform == "win32":
                excl = self._effective_hud_exclude(settings)
                if getattr(self, "_native_hwnd", None):
                    _apply_display_affinity(self._native_hwnd, excl)
                if getattr(self, "_status_native_hwnd", None):
                    _apply_display_affinity(self._status_native_hwnd, excl)
                if getattr(self, "_farm_timer_native_hwnd", None):
                    _apply_display_affinity(self._farm_timer_native_hwnd, excl)
                if getattr(self, "_farm_timer_hint_native_hwnd", None):
                    _apply_display_affinity(self._farm_timer_hint_native_hwnd, excl)
                if getattr(self, "_watermark_native_hwnd", None):
                    _apply_display_affinity(self._watermark_native_hwnd, excl)
                if getattr(self, "_orders_native_hwnd", None):
                    _apply_display_affinity(self._orders_native_hwnd, excl)
                if getattr(self, "_checklist_native_hwnd", None):
                    _apply_display_affinity(self._checklist_native_hwnd, excl)
            self._orders_layered_key = None
            self._checklist_layered_key = None
            if not getattr(settings, "show_orders_overlay", True):
                self._hide_orders_overlay()
            if not getattr(settings, "show_checklist_overlay", True) and not getattr(settings, "checklist_pre_reset_alert_enabled", True):
                self._hide_checklist_overlay()
            if not settings.visible:
                self._cancel_status_slide_anim()
                self._cancel_status_fade_anim()
                if sys.platform == "win32" and getattr(self, "_status_native_hwnd", None):
                    user32 = _private_win32_dll("user32")
                    user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
                    user32.ShowWindow.restype = wintypes.BOOL
                    user32.ShowWindow(wintypes.HWND(self._status_native_hwnd), 0)
                self.status_root.withdraw()
                self._status_visible = False
                self._hide_farm_timer_dock()
                self._hide_status_watermark()
                if _rerender:
                    self._sync_uid_mask()
                    self._sync_orders_overlay()
                    self._sync_checklist_overlay()
            elif _rerender:
                self._rerender_visible_surfaces_for_settings(allow_show=(not prev_visible))

    def open_settings(self, panel: str = "fishing") -> OverlaySettingsWindow:
        """Open independent settings for ``fishing`` or ``status_bar``."""

        if panel not in {"fishing", "status_bar"}:
            raise ValueError("panel must be fishing or status_bar")

        self._hide()
        screen_size = self._last_frame_size
        current = self.settings if panel == "fishing" else self.status_settings
        settings = clamp_overlay_settings(current, screen_width=screen_size[0], screen_height=screen_size[1])
        if settings.position_mode == "safe":
            default_layout = OverlayLayout.compact_default(
                screen_size[0], screen_size[1], panel_width=self._PANEL_WIDTH, panel_height=self._PANEL_HEIGHT,
            )
            safe = default_layout.panel if panel == "fishing" else default_layout.status_bar
            assert safe is not None
            settings = replace(settings, x=safe.x, y=safe.y, width=safe.width, height=safe.height)

        def closed() -> None:
            if panel == "fishing" and self._settings_store is not None:
                self._settings_changed(self._settings_store.load())
            elif panel == "status_bar" and self._status_settings_store is not None:
                self._status_settings_changed(self._status_settings_store.load())
            if not self._stopped and self._validate_target() is not None:
                self._show()

        window = OverlaySettingsWindow(
            self.root,
            settings=settings,
            store=self._settings_store if panel == "fishing" else self._status_settings_store,
            on_change=self._settings_changed if panel == "fishing" else self._status_settings_changed,
            on_close=closed,
            screen_size=screen_size,
            panel_kind=panel,
            active_uid=getattr(self, "_active_uid", None),
            active_player_name=getattr(self, "_active_player_name", None),
        )
        self._settings_window = window
        return window

    def reset_session(self) -> None:
        """Reset standalone preview state. A game process owns its live session."""
        if getattr(self, "_history", None) is not None:
            return
        self._catch_retention.reset()
        self._ledger.reset(datetime.now(timezone.utc))
        if getattr(self, "_gather_queue", None) is not None:
            self._gather_queue.reset()
        if getattr(self, "_fauna_queue", None) is not None:
            self._fauna_queue.reset()
        if hasattr(self, "_last_slot_commit"):
            self._last_slot_commit.clear()
        capture_provider = getattr(self.observer, "capture", None)
        notify_refocus = getattr(capture_provider, "notify_target_refocus", None)
        if callable(notify_refocus):
            try:
                notify_refocus(reason="foreground_reset")
            except Exception:
                pass
        if getattr(self, "_deferred_retry_queue", None) is not None:
            self._deferred_retry_queue.clear()
        if getattr(self, "_accepted_slot_epochs", None) is not None:
            self._accepted_slot_epochs.clear()
        if getattr(self, "_gather_burst", None) is not None:
            self._gather_burst.clear()
        if getattr(self, "_render_queue", None) is not None:
            self._render_queue.reset()
        self._last_reconciled_ledger_version = None
        if getattr(self, "_notification_gate", None) is not None:
            self._notification_gate.reset()
        self._session_id = None
        self._activity_updated_at = None
        if getattr(self, "_pending", None) is not None:
            self._discard = True

    def _open_status_session(self, process: ProcessSession | None, day_key: date | None,
                             started_at: datetime, *, uid: str | None = None,
                             close_previous_at: datetime | None = None) -> str | None:
        if day_key is None:
            return None
        profile = self.stamina_profile
        history = getattr(self, "_history", None)
        effective_uid = uid if uid is not None else getattr(self, "_active_uid", None)
        if history is not None:
            status_id = history.open_status_session(
                process.session_id if process else None,
                server_day_key=str(day_key), server_region=profile.normalized_region,
                server_timezone=profile.timezone_name, reset_hour=profile.reset_hour,
                started_at=started_at, uid=effective_uid,
                close_previous_at=close_previous_at,
            )
        else:
            status_id = f"standalone:{day_key}:uid:{effective_uid}" if effective_uid else f"standalone:{day_key}"
        _LOG.info("status_session_open=%s server_day_key=%s uid=%s region=%s timezone=%s reset_hour=%s",
                  status_id, day_key, effective_uid, profile.normalized_region, profile.timezone_name, profile.reset_hour)
        return status_id

    def _clear_current_status(self) -> None:
        """Clear only transient surfaces. The process ledger and its history are independent."""
        self._last_view = None
        self._published_snapshot = None
        self._published_scene_stamp = None
        self._unconfirmed_hud_frame = None
        self._status_draw_key = None
        self._status_content_size = (0, 0)
        self._status_rect = self._status_geometry = None
        self._active_panel_key = None
        self._activity_updated_at = None
        self._last_banner_at = None
        self._activity_idle_hidden = False
        self._cancel_activity_anim()
        self._cancel_status_slide_anim()
        self._cancel_status_fade_anim()
        self._status_anim_bottom_y = None
        self._event_visual = (None, None)
        pending = getattr(self, "_hud_metrics", None)
        if pending is not None and not self._ledger.accepts_server_time(getattr(pending, "captured_at", None)):
            self._hud_metrics = None
        self._catch_retention.reset()
        if getattr(self, "_gather_queue", None) is not None:
            self._gather_queue.reset()
        if getattr(self, "_fauna_queue", None) is not None:
            self._fauna_queue.reset()
        if hasattr(self, "_last_slot_commit"):
            self._last_slot_commit.clear()
        capture_provider = getattr(self.observer, "capture", None)
        notify_refocus = getattr(capture_provider, "notify_target_refocus", None)
        if callable(notify_refocus):
            try:
                notify_refocus(reason="foreground_reset")
            except Exception:
                pass
        if getattr(self, "_gather_burst", None) is not None:
            self._gather_burst.clear()
        if getattr(self, "_render_queue", None) is not None:
            self._render_queue.reset()
        self._hide_activity()
        self._activity_draw_key = None
        self._activity_image = None
        if hasattr(self, "_status_canvas"):
            if getattr(self, "_status_visible", False) and hasattr(self, "status_root"):
                self._withdraw(self.status_root, getattr(self, "_status_native_hwnd", None))
                self._status_visible = False
            self._status_canvas.delete("all")
        if getattr(self, "_notification_gate", None) is not None:
            self._notification_gate.reset()

    def _roll_status_session(self, observed_at: datetime) -> bool:
        """Tk owns the day transition. Commit history before publishing a fresh projection."""
        profile = getattr(self, "stamina_profile", None)
        if profile is None or not profile.configured:
            return False
        process = getattr(self, "_process_session", None)
        if getattr(self, "_history", None) is not None and process is None:
            return False
        current = profile.server_day(observed_at)
        old = self._ledger.server_day_key
        if current is None or (old is not None and current < old):
            return False
        if old == current and getattr(self, "_status_session_id", None) is not None:
            return False
        rollover_boundary = observed_at
        close_prev_at = None
        is_day_rollover = bool(old is not None and current > old)
        if is_day_rollover:
            try:
                reset_dt = profile.day_start(current)
                if reset_dt <= observed_at:
                    rollover_boundary = reset_dt
                    close_prev_at = reset_dt
            except Exception:
                pass
            self._save_hud_metrics()
            self._finalize_farm_timer(ended_at_override=rollover_boundary)
        status_id = self._open_status_session(
            process, current, rollover_boundary, close_previous_at=close_prev_at,
        )
        self._status_session_id = status_id
        self._status_session_started_monotonic = (
            self._clock() - max(0.0, (observed_at - rollover_boundary).total_seconds())
        )
        if current == old:
            self._ledger.status_session_id = status_id
            return False
        if not is_day_rollover:
            self._finalize_farm_timer()
        self._ledger.rollover_server_day(current, status_id)
        self._row2_last_fauna_snapshot = None
        self._row3_last_gather_snapshot = None
        self._status_idle_last_counts_snapshot = None
        self._clear_current_status()
        _LOG.info("status_session_rollover old_server_day=%s new_server_day=%s reset_at=%s",
                  old, current, rollover_boundary.isoformat())
        return True

    def _activity_dashboard(self, local_at: datetime, sampled_at: float | None = None,
                            observed_at: datetime | None = None) -> dict[str, Any]:
        session = getattr(self, "_process_session", None)
        history = getattr(self, "_history", None)
        now = self._clock()
        self._roll_status_session(observed_at or local_at)
        status_started = getattr(self, "_status_session_started_monotonic", None)
        sampled = now if sampled_at is None else sampled_at
        process_elapsed = (session.elapsed(sampled) if session else
                           (local_at - self._ledger.started_at).total_seconds())
        elapsed = sampled - status_started if status_started is not None else process_elapsed

        def duration(value: float) -> str:
            hours, remainder = divmod(max(0, int(value)), 3600)
            minutes, seconds = divmod(remainder, 60)
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        keys = set(self._ledger.counts)
        if self._ledger.food_current_total is not None:
            keys.add("food")
        if self._ledger.food_used is not None:
            keys.add("food_used")
        counts = {}
        for key in keys:
            if key in self._ledger.counts:
                counts[key] = str(self._ledger.status_counts.get(key, self._ledger.counts[key]))
        counts["total"] = str(self._ledger.event_count) if session or history is None else "unavailable"
        if self._ledger.food_current_total is not None:
            counts["food"] = str(self._ledger.food_current_total)
        if self._ledger.food_used is not None:
            counts["food_used"] = str(self._ledger.food_used)
        retention = getattr(self, "status_settings", OverlaySettings()).retention_ms
        hidden = (retention is not None and self._activity_updated_at is not None
                  and now - self._activity_updated_at >= retention / 1000)
        has_process_clock = (
            session is not None
            and session.start_source in {"win32_process_creation", "first_valid_observation"}
        )
        verified_start = session is not None and session.start_source == "win32_process_creation"
        today = "not_observed"
        if verified_start and self._ledger.server_day_key is not None:
            reset = self.stamina_profile.day_start(self._ledger.server_day_key)
            today = duration(min(process_elapsed, ((observed_at or local_at) - reset).total_seconds()))
        telemetry = read_telemetry(getattr(self, "telemetry_provider", None))
        return {
            "monitor_session_elapsed": duration(elapsed) if session or history is None else "unavailable",
            "playtime": duration(process_elapsed) if has_process_clock else "not_observed",
            "playtime_today": today,
            "elapsed_seconds": max(0.0, float(process_elapsed)) if has_process_clock else None,
            "clock": local_at.strftime("%H:%M:%S"),
            "lifetime": getattr(self, "_lifetime", None),
            "counts": counts,
            "tiers": {key: dict(values) for key, values in self._ledger.tier_counts.items()},
            "stamina": self._ledger.stamina,
            "coins": self._ledger.coins,
            "status_session_id": getattr(self, "_status_session_id", None),
            "server_day_key": str(self._ledger.server_day_key) if self._ledger.server_day_key else None,
            "provenance": {**dict.fromkeys(keys, "accepted local events for this game process"),
                           "session": session.start_source if session else "unavailable",
                           "playtime": session.start_source if has_process_clock else "not_observed",
                           "playtime_today": "process since server reset" if today != "not_observed" else today,
                           "clock": f"OS local time {local_at:%z}", "lifetime": "tool history"},
            "counters_hidden": hidden,
            "notification": (
                getattr(getattr(self, "_notification_gate", None), "last", None)
            ),
            "telemetry": telemetry.as_mapping(),
            "telemetry_enabled": getattr(self, "telemetry_provider", None) is not None,
        }

    def _reload_settings(self, *, force: bool = False) -> bool:
        now = time.monotonic()
        if not force and now < getattr(self, "_next_settings_check", 0.0):
            return False
        self._next_settings_check = now + 0.20
        reloaded = False
        stamp_map = getattr(self, "_last_settings_stamp", None)
        if stamp_map is None:
            stamp_map = self._last_settings_stamp = {}
        stat_cache = getattr(self, "_last_settings_stat", None)
        if stat_cache is None:
            stat_cache = self._last_settings_stat = {}
        now_ns = time.time_ns()

        def _fast_file_sig(file_path: Path):
            if not force:
                try:
                    st = file_path.stat()
                    quick = (int(st.st_mtime_ns), int(st.st_size))
                except OSError:
                    stat_cache.pop(file_path, None)
                    return None
                if (
                    stat_cache.get(file_path) == quick
                    and file_path in stamp_map
                    and (now_ns - quick[0]) > 150_000_000
                ):
                    return stamp_map[file_path]
                sig_val = settings_file_signature(file_path)
                if sig_val is not None:
                    stat_cache[file_path] = quick
                return sig_val
            sig_val = settings_file_signature(file_path)
            if sig_val is not None:
                stat_cache[file_path] = (sig_val[0], sig_val[1])
            return sig_val

        ov_store = getattr(self, "_settings_store", None)
        st_store = getattr(self, "_status_settings_store", None)
        new_ov: OverlaySettings | None = None
        new_st: OverlaySettings | None = None
        if ov_store is not None:
            sig = _fast_file_sig(ov_store.path)
            if sig is not None and (force or stamp_map.get(ov_store.path) != sig):
                stamp_map[ov_store.path] = sig
                new_ov = ov_store.load()
                reloaded = True
        if st_store is not None:
            sig = _fast_file_sig(st_store.path)
            if sig is not None and (force or stamp_map.get(st_store.path) != sig):
                stamp_map[st_store.path] = sig
                new_st = st_store.load()
                reloaded = True
        if new_ov is not None and new_st is not None:
            prev_ov = getattr(self, "settings", None)
            prev_st = getattr(self, "status_settings", None)
            prev_ov_enabled = bool(
                getattr(prev_ov, "activity_overlay_enabled", True)
                and getattr(prev_ov, "visible", True)
            )
            prev_st_visible = bool(getattr(prev_st, "visible", True))
            prev_act_idle_hidden = bool(getattr(self, "_activity_idle_hidden", False))
            self.settings = new_ov
            self.status_settings = new_st
            self._status_settings_changed(new_st, _rerender=False, _prev_override=prev_st)
            self._settings_changed(new_ov, _rerender=False, _prev_override=prev_ov)
            allow_show = (
                (not prev_st_visible and bool(new_st.visible))
                or (not prev_ov_enabled and self._effective_activity_enabled())
                or (prev_act_idle_hidden and not bool(getattr(self, "_activity_idle_hidden", False)))
            )
            self._rerender_visible_surfaces_for_settings(allow_show=allow_show)
        elif new_ov is not None:
            self._settings_changed(new_ov, _rerender=True)
        elif new_st is not None:
            self._status_settings_changed(new_st, _rerender=True)
        if self.reload_orders(force=force):
            reloaded = True
        chk_store = self._active_checklist_store()
        if chk_store is not None:
            chk_path = getattr(chk_store, "path", None) or getattr(chk_store, "db_path", None)
            if chk_path is not None:
                if hasattr(chk_store, "revision_signature"):
                    chk_sig = chk_store.revision_signature()
                else:
                    wal_path = Path(str(chk_path) + "-wal")
                    chk_sig = (
                        settings_file_signature(chk_path),
                        settings_file_signature(wal_path) if wal_path.exists() else None,
                    )
                if chk_path not in stamp_map:
                    stamp_map[chk_path] = chk_sig
                elif force or stamp_map.get(chk_path) != chk_sig:
                    stamp_map[chk_path] = chk_sig
                    self._checklist_items_cache = None
                    new_reg = self._active_checklist_server_region()
                    cur_prof = getattr(self, "stamina_profile", None)
                    cur_reg = normalize_server_region(getattr(cur_prof, "region", None)) if cur_prof is not None else None
                    if new_reg != cur_reg:
                        try:
                            self.stamina_profile = server_profile_for_region(new_reg)
                        except Exception:
                            pass
                    self._checklist_layered_key = None
                    self._checklist_committed_state = None
                    self._sync_checklist_overlay()
                    reloaded = True
        data_dir = self._resolve_data_dir()
        if data_dir is not None:
            lp_installed = data_dir / "lang_packs" / "installed.json"
            lp_sig = _fast_file_sig(lp_installed)
            if lp_installed not in stamp_map:
                stamp_map[lp_installed] = lp_sig
            elif lp_sig is not None and stamp_map.get(lp_installed) != lp_sig:
                stamp_map[lp_installed] = lp_sig
                try:
                    from .i18n import clear_locale_cache

                    clear_locale_cache()
                except Exception:
                    pass
                cur_game_lang = normalize_game_language(
                    getattr(getattr(self, "settings", None), "game_language", DEFAULT_GAME_LANGUAGE),
                    default=DEFAULT_GAME_LANGUAGE,
                )
                if cur_game_lang == GAME_LANGUAGE_AUTO:
                    det = getattr(self, "_detected_game_language", None)
                    if det:
                        self._hot_reload_ocr_for_language(det)
                    else:
                        self._hud_lang_reprobe_needed = True
                        self._hud_lang_probe_attempts = 0
                        self._hud_lang_last_probe_mono = -999.0
                else:
                    self._hot_reload_ocr_for_language(cur_game_lang)
                self._invalidate_all_layered_surfaces()
                self._refresh_ui_font_for_language(self._active_app_language())
                self._rerender_visible_surfaces_for_settings()
                reloaded = True
            cat_meta = data_dir / "catalog" / "catalog_meta.json"
            cat_sig = _fast_file_sig(cat_meta)
            if cat_meta not in stamp_map:
                stamp_map[cat_meta] = cat_sig
            elif cat_sig is not None and stamp_map.get(cat_meta) != cat_sig:
                stamp_map[cat_meta] = cat_sig
                if self._hot_reload_catalog_database(data_dir=data_dir):
                    self._rerender_visible_surfaces_for_settings()
                    reloaded = True
        return reloaded

    @staticmethod
    def _is_gameplay(evidence) -> bool:
        return bool(evidence.active and getattr(evidence, "tool_kind", None) in GameplaySurfaceGate.TOOL_KINDS)

    def _update_gameplay_gate(self, evidence) -> bool:
        """Admission is per capture. A previous gameplay frame cannot open a menu."""
        self._gameplay_active = self._is_gameplay(evidence)
        self._last_gameplay_reason = evidence.reason
        self._last_tool_kind = getattr(evidence, "tool_kind", "unknown")
        return self._gameplay_active

    def _capture_target_valid(self, expected=None) -> bool:
        validator = getattr(self, "target_validator", None)
        if validator is None:
            return True
        expected = expected or getattr(self, "_validated_target", None)
        capture = getattr(self.observer, "_capture", None)
        handle = getattr(capture, "active_window_handle", None)
        try:
            if expected is None or (isinstance(handle, int) and handle != expected.hwnd):
                return False
            if validator.validate() == expected:
                return True
            return self._is_transient_focus_blip(expected)
        except (OSError, RuntimeError, OverlayUnavailable):
            return False

    def _scene_expired(self, frame=None) -> bool:
        if getattr(self, "gameplay_gate", None) is None:
            return False
        stamp = (getattr(frame, "captured_monotonic", None) if frame is not None
                 else getattr(self, "_sample_stamp", None))
        return self._scene_blocked_since(stamp)

    def _scene_blocked_since(self, stamp) -> bool:
        capture = getattr(getattr(self, "observer", None), "_capture", None)
        cutoff = getattr(capture, "gameplay_blocked_at", None)
        return isinstance(cutoff, (int, float)) and (stamp is None or stamp <= cutoff)

    def _sample(self, expected_target: WindowIdentity | None = None):
        """Only a synchronous host can rotate here. The vision worker never writes Tk or history."""
        self._hud_metrics = None
        self._sampled_uid_obs = None
        self._sampled_player_name = None
        self._sample_focus_valid = True
        self._sample_crossed_scene = False
        profile = getattr(self, "stamina_profile", None)
        if profile and profile.configured:
            now = utcnow()
            if getattr(self, "_executor", None) is None:
                self._roll_status_session(now)
            elif not self._ledger.accepts_server_time(now):
                return FishingObservation(now, ObserverStatus.WAITING), (), None
        observation = self.observer.observe()
        frame = self.observer.last_frame
        if getattr(self, "_sample_stamp", None) is not None and self._scene_expired():
            self._sample_crossed_scene = True
            self._reset_vision_evidence()
        self._sample_stamp = getattr(frame, "captured_monotonic", None)
        if frame is None:
            focus_valid = self._capture_target_valid(expected_target)
            self._sample_focus_valid = focus_valid
            if observation.status == ObserverStatus.DEGRADED and observation.message:
                if (not focus_valid) or self._is_benign_capture_degraded_message(observation.message):
                    _LOG.debug("capture benign lifecycle state: %s", observation.message)
                else:
                    now_warn = self._clock()
                    last_msg, last_at = getattr(self, "_last_capture_degraded_log", (None, -999.0))
                    if observation.message != last_msg or (now_warn - last_at) >= 15.0:
                        self._last_capture_degraded_log = (observation.message, now_warn)
                        cap_diag = getattr(getattr(self.observer, "_capture", None), "capture_diagnostics", {}) or {}
                        _LOG.warning(
                            "[CAPTURE_WGC_FAILED] capture degraded (os_build=%s backend=%s failures=%s): %s",
                            cap_diag.get("os_build"),
                            cap_diag.get("capture_tier") or "unknown",
                            cap_diag.get("consecutive_failures", 0),
                            observation.message,
                        )
            self._check_silent_health_faults(frame=None, target=expected_target, focus_valid=focus_valid)
            self._reset_vision_evidence()
            self._gameplay_active = False
            self._last_gameplay_reason = "no captured frame"
            self._last_tool_kind = "unknown"
            self._hud_metrics = None
            if not focus_valid:
                self._farm_toolbar_visible = False
                self._status_dock_tier = STATUS_DOCK_DEFAULT
                if getattr(self, "_status_dock_tier_tracker", None) is not None:
                    self._status_dock_tier_tracker.reset()
            else:
                non_gp_since = getattr(self, "_non_gameplay_since", None)
                non_gp_elapsed = (self._clock() - non_gp_since) if non_gp_since is not None else 0.0
                if non_gp_elapsed >= 0.6:
                    self._farm_toolbar_visible = False
                    self._status_dock_tier = STATUS_DOCK_DEFAULT
                    if getattr(self, "_status_dock_tier_tracker", None) is not None:
                        self._status_dock_tier_tracker.reset()
            return observation, (), None
        day = None
        if profile and profile.configured:
            day = profile.server_day(frame.captured_at)
            if day is None or day != profile.server_day(utcnow()):
                return observation, (), None
            if day != getattr(self, "_capture_server_day", None):
                self._reset_vision_evidence()
                self._capture_server_day = day
        gameplay_gate = getattr(self, "gameplay_gate", None)
        gate_open = True
        gate_evidence = None
        capture = getattr(self.observer, "_capture", None)
        if gameplay_gate is not None:
            cached_gate_fn = getattr(capture, "gate_evidence_for", None)
            if callable(cached_gate_fn) and isinstance(gameplay_gate, GameplaySurfaceGate):
                cached = cached_gate_fn(frame.frame_id)
                if cached is not None and (
                    frame.payload is None or getattr(gameplay_gate, "hysteresis_frames", 0) == 3
                ):
                    gate_evidence = cached
            if gate_evidence is None:
                gate_evidence = gameplay_gate.inspect(frame)
            elif not self._is_gameplay(gate_evidence) and callable(getattr(gameplay_gate, "reset", None)):
                gameplay_gate.reset()
            gate_open = self._update_gameplay_gate(gate_evidence)
            reason = str(getattr(gate_evidence, "reason", ""))
            tool_kind = str(getattr(gate_evidence, "tool_kind", "unknown"))
            prev_logged = getattr(self, "_last_logged_gate_state", None)
            if not gate_open:
                gate_key = (False, reason, tool_kind)
                if prev_logged != gate_key:
                    self._last_logged_gate_state = gate_key
                    _LOG.info("gameplay surface gate closed reason=%s tool=%s tab_light=%.4f tab_dark=%.4f "
                              "tool_light=%.4f tool_dark=%.4f shortcuts=%d/3",
                              reason, tool_kind,
                              getattr(gate_evidence, "tab_light_ratio", 0.0),
                              getattr(gate_evidence, "tab_dark_ratio", 0.0),
                              getattr(gate_evidence, "tool_light_ratio", 0.),
                              getattr(gate_evidence, "tool_dark_ratio", 0.),
                              getattr(gate_evidence, "shortcut_count", 0))
            elif prev_logged is None or not prev_logged[0]:
                self._last_logged_gate_state = (True, reason, tool_kind)
                _LOG.info("gameplay surface gate open reason=%s tool=%s shortcuts=%d/3",
                          reason, tool_kind, getattr(gate_evidence, "shortcut_count", 0))
        else:
            self._gameplay_active = True
            self._last_tool_kind = "unknown"
        focus_valid = self._capture_target_valid(expected_target)
        focused = gate_open and focus_valid
        self._sample_focus_valid = focus_valid
        if self._scene_expired(frame):
            self._gameplay_active = gate_open = False
        if not focus_valid or not gate_open:
            menu_panels: list[CatchPanelFrame] = []
            bg_menu_tracking = False
            if not gate_open:
                self._menu_closed_pending_grace = True
                if getattr(self, "_non_gameplay_since", None) is None:
                    self._non_gameplay_since = self._clock()
                    self._uid_absent_non_gameplay_frames = 0
                if frame.payload is not None and not _uid_watermark_present(frame):
                    self._uid_absent_non_gameplay_frames = getattr(self, "_uid_absent_non_gameplay_frames", 0) + 1
                uid_adapter_idle = getattr(self, "uid_adapter", None)
                if (
                    focus_valid
                    and uid_adapter_idle is not None
                    and self._is_valid_inworld_probe_frame(frame)
                    and (
                        getattr(uid_adapter_idle, "locked_uid", None) is None
                        or getattr(uid_adapter_idle, "_rescan_armed", False)
                    )
                ):
                    try:
                        self._sampled_uid_obs = uid_adapter_idle.observe(frame)
                    except Exception:
                        _LOG.debug("non-gameplay uid observation skipped", exc_info=True)
                gate_reason = str(getattr(gate_evidence, "reason", "") or "") if gameplay_gate is not None else ""
                if (
                    focus_valid
                    and not self._scene_expired(frame)
                    and self._is_valid_inworld_probe_frame(frame)
                    and not gate_reason.startswith("chat")
                    and not gate_reason.startswith("event")
                    and self.catch_panel_adapter is not None
                    and self.catch_panel_recognizer is not None
                ):
                    from .live import LiveCatchPanelAdapter as _LiveMenuAdapter
                    if isinstance(self.catch_panel_adapter, _LiveMenuAdapter):
                        bg_menu_tracking = True
                        self._bg_menu_tracking_active = True
                        capture_menu = getattr(self.observer, "_capture", None)
                        menu_replay = getattr(capture_menu, "last_captured_frames", ()) or (frame,)
                        if menu_replay[-1].frame_id != frame.frame_id:
                            menu_replay = (*menu_replay, frame)
                        if day is not None:
                            menu_replay = tuple(
                                cf for cf in menu_replay if profile.server_day(cf.captured_at) == day
                            )
                        for menu_frame in menu_replay:
                            if not self._is_valid_inworld_probe_frame(menu_frame):
                                continue
                            try:
                                menu_panels.extend(
                                    self.catch_panel_adapter.observe_many(
                                        menu_frame,
                                        gameplay_hud_verified=False,
                                        allow_menu_ribbons=True,
                                    )
                                )
                            except Exception:
                                _LOG.debug("background menu ribbon observe failed", exc_info=True)
            if not focus_valid:
                self._bg_menu_tracking_active = False
                self._farm_toolbar_visible = False
                self._status_dock_tier = STATUS_DOCK_DEFAULT
                if getattr(self, "_status_dock_tier_tracker", None) is not None:
                    self._status_dock_tier_tracker.reset()
            else:
                non_gp_since = getattr(self, "_non_gameplay_since", None)
                non_gp_elapsed = (self._clock() - non_gp_since) if non_gp_since is not None else 0.0
                if non_gp_elapsed >= 0.6:
                    self._farm_toolbar_visible = False
                    self._status_dock_tier = STATUS_DOCK_DEFAULT
                    if getattr(self, "_status_dock_tier_tracker", None) is not None:
                        self._status_dock_tier_tracker.reset()
            self.observer.last_frame = None
            capture = getattr(self.observer, "_capture", None)
            release_bufs = getattr(capture, "release_frame_buffers", None)
            if callable(release_bufs):
                release_bufs()
            if not bg_menu_tracking:
                self._reset_vision_evidence()
            return observation, tuple(menu_panels), None
        away_since = getattr(self, "_non_gameplay_since", None)
        was_bg_menu_tracking = bool(getattr(self, "_bg_menu_tracking_active", False))
        if away_since is not None:
            self._non_gameplay_since = None
            self._bg_menu_tracking_active = False
            away_s = self._clock() - away_since
            brief_farm_switch = bool(
                away_s < 0.80
                and getattr(self, "_last_tool_kind", None) == "shovel"
            )
            if getattr(self, "_menu_closed_pending_grace", False):
                self._menu_closed_pending_grace = False
                if not brief_farm_switch and not was_bg_menu_tracking:
                    self._hud_lang_reprobe_needed = True
                    self._hud_lang_probe_attempts = 0
                    grace_s = float(getattr(self, "_POST_MENU_BANNER_GRACE_SECONDS", 3.0))
                    if grace_s > 0.0:
                        self._post_menu_banner_grace_until = float(self._clock()) + grace_s
                        self._post_menu_grace_logged = True
                        _LOG.info("post-menu banner grace armed for %.1fs", grace_s)
            uid_absent_frames = int(getattr(self, "_uid_absent_non_gameplay_frames", 0))
            self._uid_absent_non_gameplay_frames = 0
            uid_adapter_rearm = getattr(self, "uid_adapter", None)
            threshold = float(getattr(self, "_UID_RESCAN_AFTER_NON_GAMEPLAY_S", 15.0))
            if away_s >= threshold and uid_adapter_rearm is not None:
                rearm = getattr(uid_adapter_rearm, "trigger_uid_rescan", None)
                if callable(rearm):
                    try:
                        rearm(clear_lock=False, allow_prefix_switch=(uid_absent_frames >= 5))
                    except TypeError:
                        rearm(clear_lock=False)
        capture = getattr(self.observer, "_capture", None)
        replay = getattr(capture, "last_captured_frames", ()) or (frame,)
        if replay[-1].frame_id != frame.frame_id:
            replay = (*replay, frame)
        if day is not None:
            replay = tuple(candidate for candidate in replay if profile.server_day(candidate.captured_at) == day)
        if gameplay_gate is not None:
            cached_gate_fn = getattr(capture, "gate_evidence_for", None)
            for index in range(len(replay) - 2, -1, -1):
                candidate_frame = replay[index]
                evidence = (
                    cached_gate_fn(candidate_frame.frame_id)
                    if callable(cached_gate_fn) and isinstance(gameplay_gate, GameplaySurfaceGate)
                    else None
                )
                if evidence is None:
                    evidence = gameplay_gate.inspect(candidate_frame)
                if self._scene_expired(candidate_frame) or not self._is_gameplay(evidence):
                    replay = replay[index + 1:]
                    self._sample_crossed_scene = True
                    if not was_bg_menu_tracking:
                        self._reset_vision_evidence()
                    break
        grace_until = float(getattr(self, "_post_menu_banner_grace_until", 0.0) or 0.0)
        in_post_menu_grace = grace_until > 0.0 and float(self._clock()) < grace_until
        if grace_until > 0.0 and not in_post_menu_grace:
            self._post_menu_banner_grace_until = 0.0
            if getattr(self, "_post_menu_grace_logged", False):
                self._post_menu_grace_logged = False
                _LOG.info("post-menu banner grace ended")
        panels = []
        backlog_pressure = False
        if in_post_menu_grace:
            if getattr(self, "_gather_queue", None) is not None:
                self._gather_queue.reset()
            if getattr(self, "_fauna_queue", None) is not None:
                self._fauna_queue.reset()
            if getattr(self, "_gather_burst", None) is not None:
                self._gather_burst.clear()
        elif self.catch_panel_adapter and self.catch_panel_recognizer:
            observe_many = getattr(self.catch_panel_adapter, "observe_many", None)
            from .live import LiveCatchPanelAdapter as _LiveAdapter
            supports_hud_flag = isinstance(self.catch_panel_adapter, _LiveAdapter)
            verified_hud = True if (gameplay_gate is not None and gate_open) else None
            pending_reward_backlog = bool(getattr(capture, "has_pending_reward", False))
            now_batch_start = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
            oldest_mono = getattr(replay[0], "captured_monotonic", None) if replay else None
            batch_lag = max(0.0, now_batch_start - float(oldest_mono)) if oldest_mono is not None else 0.0
            batch_backlog = bool(
                batch_lag >= 0.25
                or (pending_reward_backlog and batch_lag >= 0.20)
                or len(replay) >= 4
            )
            adapter_rois = getattr(self.catch_panel_adapter, "rois", ()) if supports_hud_flag else ()
            active_replay, decimated_n = self._decimate_replay_batch(
                replay,
                adapter_rois,
                backlog_pressure=batch_backlog,
                max_kept=4 if batch_backlog else 6,
            )
            if decimated_n > 0 and hasattr(self.catch_panel_adapter, "_diag_batch_frames_decimated"):
                self.catch_panel_adapter._diag_batch_frames_decimated += decimated_n
            tick_deadline = now_batch_start + 0.45
            for r_idx, candidate in enumerate(active_replay):
                if getattr(self, "_discard", False) or self._scene_expired(frame):
                    self._release_sample_full_frames(capture)
                    return observation, (), None
                now_cand = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
                if (
                    batch_backlog
                    and r_idx > 0
                    and r_idx < len(active_replay) - 1
                    and now_cand >= tick_deadline
                ):
                    if hasattr(self.catch_panel_adapter, "_diag_batch_frames_decimated"):
                        self.catch_panel_adapter._diag_batch_frames_decimated += 1
                    continue
                cand_mono = getattr(candidate, "captured_monotonic", None)
                cand_lag = (
                    max(0.0, now_cand - float(cand_mono))
                    if cand_mono is not None
                    else 0.0
                )
                cand_backlog = bool(
                    cand_lag >= 0.25
                    or (pending_reward_backlog and cand_lag >= 0.20)
                    or len(replay) >= 4
                )
                if cand_backlog:
                    backlog_pressure = True
                if callable(observe_many):
                    batch = tuple(
                        observe_many(
                            candidate,
                            gameplay_hud_verified=verified_hud,
                            backlog_pressure=cand_backlog,
                        )
                        if supports_hud_flag
                        else observe_many(candidate)
                    )
                    if not batch:
                        batch = (CatchPanelFrame(
                            candidate.frame_id, candidate.captured_at, (0, 0, candidate.width, candidate.height),
                            panel_visible=False, result_presence="absent", captured_monotonic=candidate.captured_monotonic,
                        ),)
                    panels.extend(batch)
                else:
                    panels.append(self.catch_panel_adapter.observe(candidate))
            self._last_sample_backlog_pressure = backlog_pressure
            drain_crops = getattr(self.catch_panel_adapter, "drain_deferred_crops", None)
            retry_q = getattr(self, "_deferred_retry_queue", None)
            if callable(drain_crops) and retry_q is not None:
                now_enqueue = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
                for crop in drain_crops():
                    retry_q.enqueue(replace(crop, enqueued_at=now_enqueue), now_enqueue)
        else:
            self._last_sample_backlog_pressure = False

        result_mode = any(
            getattr(panel, "panel_visible", False) or getattr(panel, "shaped_anchors", ())
            for panel in panels)
        hud_metrics_adapter = getattr(self, "hud_metrics_adapter", None)
        if self._scene_expired(frame):
            self._reset_vision_evidence()
            self._release_sample_full_frames(capture)
            return observation, (), None
        if isinstance(hud_metrics_adapter, GameplayHudMetricsAdapter):
            now_hud = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
            last_hud = float(getattr(self, "_last_backlog_hud_obs_at", -999.0))
            run_hud = (not (result_mode and backlog_pressure)) or ((now_hud - last_hud) >= 0.50)
            if run_hud:
                if backlog_pressure:
                    self._last_backlog_hud_obs_at = now_hud
                hud_frames = replay[-1:] if (backlog_pressure or len(replay) > 1) else replay
                self._hud_metrics = hud_metrics_adapter.observe_batch(hud_frames, reward=result_mode)
        tracker = getattr(self, "_status_dock_tier_tracker", None)
        cur_tier = tracker.tier if tracker is not None else getattr(self, "_status_dock_tier", STATUS_DOCK_DEFAULT)
        frame_ts = getattr(frame, "captured_monotonic", None)
        raw_tier = None
        if capture is not None and frame_ts is not None:
            latest_dock = getattr(capture, "latest_dock_tier", None)
            if isinstance(latest_dock, tuple) and len(latest_dock) == 2:
                cached_tier, cached_ts = latest_dock
                if cached_tier is not None and cached_ts is not None and abs(float(cached_ts) - float(frame_ts)) <= 0.002:
                    raw_tier = cached_tier
        if raw_tier is None:
            raw_tier = detect_status_dock_tier(frame, current_tier=cur_tier)
        dock_tier = (
            tracker.observe(raw_tier, timestamp=frame_ts)
            if tracker is not None
            else raw_tier
        )
        self._status_dock_tier = dock_tier
        self._farm_toolbar_visible = (dock_tier == STATUS_DOCK_ABOVE_FARM)
        if not self._farm_toolbar_visible and getattr(getattr(self, "_hud_metrics", None), "farm", None) is not None:
            self._hud_metrics = None
        if result_mode:
            _LOG.debug("banner_fast_path frame=%s panels=%d", frame.frame_id, len(panels))
            self._release_sample_full_frames(capture)
            return observation, panels, None
        settings_for_lang = getattr(self, "settings", None)
        if (
            gate_open
            and settings_for_lang is not None
            and normalize_game_language(getattr(settings_for_lang, "game_language", DEFAULT_GAME_LANGUAGE)) == GAME_LANGUAGE_AUTO
        ):
            now_lang = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
            reprobe = bool(getattr(self, "_hud_lang_reprobe_needed", False))
            last_probe = float(getattr(self, "_hud_lang_last_probe_mono", -999.0))
            attempts = int(getattr(self, "_hud_lang_probe_attempts", 0))
            max_attempts = int(getattr(self, "_HUD_LANG_PROBE_MAX_ATTEMPTS", 5))
            retry_interval = float(getattr(self, "_HUD_LANG_PROBE_RETRY_SECONDS", 4.0))
            has_reward_pending = bool(getattr(capture, "has_pending_reward", False))
            grace_until = float(getattr(self, "_post_menu_banner_grace_until", 0.0) or 0.0)
            in_post_menu_settle = grace_until > 0.0 and (grace_until - now_lang) > 2.0
            already_locked = bool(getattr(self, "_detected_game_language", None))
            should_probe = reprobe or (
                not already_locked
                and attempts < max_attempts
                and (now_lang - last_probe) >= retry_interval
            )
            if not has_reward_pending and not in_post_menu_settle and should_probe and self._is_valid_inworld_probe_frame(frame):
                ocr_for_lang = getattr(getattr(self, "catch_panel_adapter", None), "ocr", None)
                if ocr_for_lang is not None and frame is not None:
                    self._hud_lang_last_probe_mono = now_lang
                    self._hud_lang_reprobe_needed = False
                    next_attempts = attempts + 1
                    self._hud_lang_probe_attempts = next_attempts
                    allowed_hud_langs = allowed_game_languages(
                        GAME_LANGUAGE_AUTO,
                        edition=getattr(settings_for_lang, "edition", None),
                    )
                    fallback_provs = self._installed_nonlatin_probe_providers(
                        active_recognizer=getattr(ocr_for_lang, "recognizer_language", None),
                        allowed_languages=allowed_hud_langs,
                    )
                    det_lang, det_hits = detect_game_language_from_hud_frame(
                        frame,
                        ocr_for_lang,
                        allowed_languages=allowed_hud_langs,
                        fallback_ocr_providers=fallback_provs or None,
                    )
                    if det_lang:
                        self._sampled_hud_lang = (det_lang, det_hits)
                        self._hud_lang_probe_attempts = 0
                    elif next_attempts >= max_attempts or already_locked:
                        self._emit_silent_fault(
                            "LANG_DETECT_FAILED",
                            (
                                f"1-shot Backpack HUD language probe returned no match after "
                                f"{next_attempts}/{max_attempts} in-world attempt(s) "
                                f"(client={frame.width}x{frame.height})"
                            ),
                            cooldown_s=60.0,
                        )
                    else:
                        _LOG.debug(
                            "1-shot Backpack HUD language probe attempt %d/%d returned no match (client=%dx%d); deferring retry",
                            next_attempts,
                            max_attempts,
                            frame.width,
                            frame.height,
                        )
        uid_adapter = getattr(self, "uid_adapter", None)
        if uid_adapter is not None and self._is_valid_inworld_probe_frame(frame):
            try:
                self._sampled_uid_obs = uid_adapter.observe(frame)
            except Exception:
                _LOG.debug("uid observation skipped", exc_info=True)
        if hud_metrics_adapter is not None and not isinstance(hud_metrics_adapter, GameplayHudMetricsAdapter):
            self._hud_metrics = hud_metrics_adapter.observe(frame)
        playtime_roi = getattr(self, "playtime_roi", None)
        if frame and playtime_roi:
            try:
                from .observer import VisionResult
                regions = {"playtime": playtime_roi.for_frame(frame)}
                result = self.current_fish_adapter.ocr.read(frame, VisionResult(True, 1, regions))
                value = result.get("playtime") or ""
                if result.field_confidence.get("playtime", 0) >= .9 and re.fullmatch(r"[0-9]{1,4}:[0-5][0-9]:[0-5][0-9]", value):
                    _LOG.info("game_playtime_ocr=%s frame=%s roi=%s confidence=%.3f",
                              value, frame.frame_id, regions["playtime"], result.field_confidence["playtime"])
            except Exception:
                _LOG.warning("playtime unavailable", exc_info=True)
        hud = None
        if isinstance(self.current_fish_adapter, LiveCurrentFishAdapter):
            hud = self.current_fish_adapter.observe(frame, ocr_only=True)
        elif self.current_fish_adapter:
            hud = self.current_fish_adapter.observe(frame)
        self._check_silent_health_faults(frame=frame, target=expected_target)
        self._release_sample_full_frames(capture)
        return observation, panels, hud

    def _release_sample_full_frames(self, capture: object | None) -> None:
        observer = getattr(self, "observer", None)
        if isinstance(observer, FishingObserver):
            observer.last_frame = None
        release_bufs = getattr(capture, "release_frame_buffers", None)
        if callable(release_bufs):
            release_bufs()

    _HUD_LANG_PROBE_MAX_ATTEMPTS: int = 5
    _HUD_LANG_PROBE_RETRY_SECONDS: float = 4.0
    _MIN_VALID_PROBE_CLIENT_WIDTH: int = 640
    _MIN_VALID_PROBE_CLIENT_HEIGHT: int = 480

    @classmethod
    def _is_valid_inworld_probe_frame(cls, frame: CaptureFrame | None) -> bool:
        """Return True iff ``frame`` is a valid non-black client frame (>= 640x480) ready for 1-shot probing."""
        if (
            frame is None
            or frame.payload is None
            or frame.pixel_format != "BGRA32"
            or int(frame.width) < cls._MIN_VALID_PROBE_CLIENT_WIDTH
            or int(frame.height) < cls._MIN_VALID_PROBE_CLIENT_HEIGHT
        ):
            return False
        if WindowsWindowCaptureProvider._is_all_black_frame(frame.width, frame.height, frame.payload):
            return False
        return True

    def _emit_silent_fault(self, code: str, detail: str, *, cooldown_s: float = 30.0) -> bool:
        """Emit one rate-limited structured silent-fault WARNING into fishing-overlay.log."""
        now_m = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
        seen = getattr(self, "_silent_fault_times", None)
        if seen is None:
            seen = {}
            self._silent_fault_times = seen
        last_at = float(seen.get(code, -9999.0))
        if (now_m - last_at) < float(cooldown_s):
            return False
        seen[code] = now_m
        self._last_fault_code = str(code)
        _LOG.warning("[%s] %s", code, detail)
        return True

    @staticmethod
    def _is_benign_capture_degraded_message(message: object) -> bool:
        """Return True for normal user lifecycle states (Alt-Tab, minimize, game closed)."""
        low = str(message or "").strip().lower()
        if not low:
            return False
        benign_tokens = (
            "not foreground",
            "minimized",
            "no longer valid",
            "window closed",
            "window is closed",
            "idle",
            "unfocused",
            "paused",
        )
        return any(tok in low for tok in benign_tokens)

    def _check_silent_health_faults(
        self,
        *,
        frame: CaptureFrame | None,
        target: WindowIdentity | None,
        focus_valid: bool | None = None,
    ) -> None:
        """Detect silent capture/UID stalls and persist zero-PII runtime-health.json."""
        now_m = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
        attached = target is not None or getattr(self, "_validated_target", None) is not None
        if not attached:
            return
        is_fg = (
            bool(focus_valid)
            if focus_valid is not None
            else bool(getattr(self, "_sample_focus_valid", True))
        )
        if getattr(self, "_health_attached_since", None) is None:
            self._health_attached_since = now_m
        capture = getattr(getattr(self, "observer", None), "_capture", None)
        cap_diag = getattr(capture, "capture_diagnostics", {}) if capture is not None else {}
        backend = str(cap_diag.get("capture_tier") or "none")
        total_frames = int(cap_diag.get("frames_copied") or cap_diag.get("capture_count") or 0)
        black_frames = int(cap_diag.get("gdi_black_frame_streak") or 0)

        if frame is not None and int(frame.width) >= self._MIN_VALID_PROBE_CLIENT_WIDTH and int(frame.height) >= self._MIN_VALID_PROBE_CLIENT_HEIGHT:
            self._health_last_client_size = f"{int(frame.width)}x{int(frame.height)}"
        if frame is not None and frame.payload is not None and frame.width > 0 and frame.height > 0:
            if not WindowsWindowCaptureProvider._is_all_black_frame(frame.width, frame.height, frame.payload):
                if getattr(self, "_health_first_frame_at", None) is None:
                    self._health_first_frame_at = now_m
                self._health_last_client_size = f"{int(frame.width)}x{int(frame.height)}"
        else:
            if not is_fg:
                self._health_attached_since = now_m
            elif getattr(self, "_health_first_frame_at", None) is None and (now_m - self._health_attached_since) >= 10.0:
                self._emit_silent_fault(
                    "CAPTURE_NO_FRAMES_10S",
                    (
                        f"game attached for {now_m - self._health_attached_since:.1f}s with 0 valid frames "
                        f"(os_build={cap_diag.get('os_build')} backend={backend})"
                    ),
                    cooldown_s=30.0,
                )

        uid_detected = bool(
            getattr(self, "_active_uid", None)
            or getattr(getattr(self, "uid_adapter", None), "locked_uid", None)
            or (getattr(self, "_sampled_uid_obs", None) and getattr(self._sampled_uid_obs, "uid", None))
        )
        first_frame_at = getattr(self, "_health_first_frame_at", None)
        if not uid_detected and first_frame_at is not None and (now_m - first_frame_at) >= 15.0:
            roi_stats = "roi=unavailable"
            if frame is not None and frame.payload is not None and frame.pixel_format == "BGRA32":
                try:
                    import numpy as np
                    from .live import default_uid_roi, _bgr

                    rect = default_uid_roi().for_frame(frame)
                    crop = _bgr(frame, rect)
                    luma = 0.114 * crop[:, :, 0] + 0.587 * crop[:, :, 1] + 0.299 * crop[:, :, 2]
                    light_ratio = float((luma >= 165.0).mean())
                    roi_stats = (
                        f"client={frame.width}x{frame.height} uid_roi={rect} "
                        f"mean_luma={float(luma.mean()):.1f} std_luma={float(luma.std()):.1f} light_ratio={light_ratio:.3f}"
                    )
                except Exception:
                    roi_stats = f"client={frame.width}x{frame.height}"
            self._emit_silent_fault(
                "UID_STUCK_15S",
                f"UID undetected after {now_m - first_frame_at:.1f}s of frames ({roi_stats}; backend={backend})",
                cooldown_s=60.0,
            )

        last_write = float(getattr(self, "_health_last_write_mono", -999.0))
        if (now_m - last_write) >= 5.0:
            self._health_last_write_mono = now_m
            data_dir = getattr(self, "_health_data_dir", None)
            if data_dir is None:
                hp = getattr(getattr(self, "_history", None), "path", None)
                if hp and str(hp) != ":memory:":
                    data_dir = Path(str(hp)).expanduser().resolve().parent
                    self._health_data_dir = data_dir
            if data_dir is not None:
                from .ocr import UnavailableOcrProvider

                ocr_obj = getattr(getattr(self, "catch_panel_adapter", None), "ocr", None)
                ocr_diag = str(getattr(ocr_obj, "diagnostic", "") or "")
                if ocr_obj is None:
                    ocr_status = "unknown"
                elif isinstance(ocr_obj, UnavailableOcrProvider):
                    ocr_status = "missing" if "missing" in ocr_diag.casefold() else "failed"
                else:
                    ocr_status = "ready"
                try:
                    from .settings_ia import write_runtime_health_snapshot

                    write_runtime_health_snapshot(
                        data_dir,
                        {
                            "game_attached": True,
                            "game_mode": "Unknown",
                            "game_client_size": getattr(self, "_health_last_client_size", None),
                            "game_elevated": None,
                            "capture_backend": backend,
                            "capture_total_frames": total_frames,
                            "capture_black_frames": black_frames,
                            "last_fault_code": getattr(self, "_last_fault_code", None),
                            "ocr_status": ocr_status,
                            "uid_detected": uid_detected,
                            "detected_game_language": getattr(self, "_detected_game_language", None),
                        },
                    )
                except Exception:
                    pass

    @staticmethod
    def _decimate_replay_batch(
        replay: Sequence[CaptureFrame],
        rois: Sequence[RegionOfInterest] = (),
        *,
        backlog_pressure: bool = False,
        max_kept: int = 6,
    ) -> tuple[list[CaptureFrame], int]:
        """Collapse visually unchanged intermediate frames in a multi-frame replay batch (<1ms).

        Always preserves ``replay[0]``, every frame where any banner slot visibly
        changes (arrival, departure, vertical shift, or horizontal settlement),
        and ``replay[-1]``. Under ``backlog_pressure``, caps the kept count to
        ``max_kept`` (preserving ``kept[0]`` and the newest changed frames) so a
        sustained burst can never spiral into multi-second latency.
        """
        frames = list(replay)
        n = len(frames)
        if n <= 2:
            return frames, 0
        banner_rois = tuple(
            r for r in rois
            if getattr(r, "name", "").startswith(("activity_banner_row_", "catch_result_lower_left"))
        )
        if not banner_rois:
            if backlog_pressure and n > max_kept:
                kept = [frames[0], *frames[-(max_kept - 1):]]
                return kept, n - len(kept)
            return frames, 0
        try:
            import numpy as np
            from .live import _bgr, _ribbon_row_rect
        except Exception:
            return frames, 0

        def _sig(fr: CaptureFrame):
            if fr.payload is None or fr.pixel_format != "BGRA32":
                return None
            out = []
            for r in banner_rois:
                rect = r.for_frame(fr)
                nrect = _ribbon_row_rect(fr, rect, "name")
                if nrect[2] < 8 or nrect[3] < 8:
                    out.append((False, 0, 0, 0.0, None))
                    continue
                bgr = _bgr(fr, nrect)[::4, ::4, :]
                b = bgr[:, :, 0]
                g = bgr[:, :, 1]
                rd = bgr[:, :, 2]
                cmax = np.maximum(np.maximum(b, g), rd)
                cmin = np.minimum(np.minimum(b, g), rd)
                luma = (77 * rd.astype(np.uint16) + 150 * g.astype(np.uint16) + 29 * b.astype(np.uint16)) >> 8
                mask = (luma > 205) & ((cmax.astype(np.int16) - cmin.astype(np.int16)) < 55)
                cnt = int(np.count_nonzero(mask))
                if cnt < 4:
                    out.append((False, 0, 0, 0.0, None))
                else:
                    ys = np.flatnonzero(mask.any(axis=1))
                    xs = np.flatnonzero(mask.any(axis=0))
                    out.append((True, cnt, int(xs[-1]), float(ys.mean()), mask))
            return tuple(out)

        def _changed(prev_sig, cur_sig) -> bool:
            if prev_sig is None or cur_sig is None or len(prev_sig) != len(cur_sig):
                return True
            for p_slot, c_slot in zip(prev_sig, cur_sig):
                p_pres, p_cnt, p_xm, p_yc, p_mask = p_slot
                c_pres, c_cnt, c_xm, c_yc, c_mask = c_slot
                if p_pres != c_pres:
                    return True
                if not p_pres:
                    continue
                if abs(c_cnt - p_cnt) > max(4, int(0.12 * max(p_cnt, 1))):
                    return True
                if abs(c_xm - p_xm) >= 3 or abs(c_yc - p_yc) >= 1.2:
                    return True
                if p_mask is not None and c_mask is not None and p_mask.shape == c_mask.shape:
                    union = int(np.count_nonzero(p_mask | c_mask))
                    if union > 0:
                        inter = int(np.count_nonzero(p_mask & c_mask))
                        if (inter / union) < 0.82:
                            return True
            return False

        kept: list[CaptureFrame] = [frames[0]]
        last_sig = _sig(frames[0])
        for fr in frames[1:-1]:
            cur_sig = _sig(fr)
            if _changed(last_sig, cur_sig):
                kept.append(fr)
                last_sig = cur_sig
        if frames[-1] is not kept[-1]:
            kept.append(frames[-1])
        if backlog_pressure and len(kept) > max(2, int(max_kept)):
            lim = max(2, int(max_kept))
            kept = [kept[0], *kept[-(lim - 1):]]
        return kept, max(0, n - len(kept))

    def _reset_capture(self, *, refocus: bool = True):
        self._hud_metrics = None
        self._sample_stamp = None
        self._sample_crossed_scene = False
        self._unconfirmed_hud_frame = None
        self._published_snapshot = None
        self._published_scene_stamp = None
        if getattr(self, "_ledger", None) is not None:
            self._ledger.invalidate_hud_continuity()
        self._validated_target = None
        self.observer.last_frame = None
        self._gameplay_active = getattr(self, "gameplay_gate", None) is None
        self._last_logged_gate_state = None
        gate = getattr(self, "gameplay_gate", None)
        if gate is not None and callable(getattr(gate, "reset", None)):
            gate.reset()
        if getattr(self, "_gather_queue", None) is not None:
            self._gather_queue.reset()
        if getattr(self, "_fauna_queue", None) is not None:
            self._fauna_queue.reset()
        if hasattr(self, "_last_slot_commit"):
            self._last_slot_commit.clear()
        if refocus:
            capture_provider = getattr(self.observer, "capture", None) or getattr(self.observer, "_capture", None)
            notify_refocus = getattr(capture_provider, "notify_target_refocus", None)
            if callable(notify_refocus):
                try:
                    notify_refocus(reason="foreground_reset")
                except Exception:
                    pass
        self._farm_toolbar_visible = False
        self._status_dock_tier = STATUS_DOCK_DEFAULT
        self._last_fast_dock_monotonic = None
        if getattr(self, "_status_dock_tier_tracker", None) is not None:
            self._status_dock_tier_tracker.reset()
        capture = getattr(self.observer, "_capture", None)
        if hasattr(capture, "close"):
            capture.close()
        self._reset_vision_evidence()

    def trigger_uid_rescan(self, *, clear_lock: bool = False, allow_prefix_switch: bool = False) -> None:
        """Manually arm a single-shot bottom-right UID OCR rescan on the next gameplay frame.

        When PetitPlanet.exe is visible and non-minimized in the background
        (e.g. side-by-side Windowed mode while the user clicked ``Quét lại UID``
        in ManagerWindow), also arm an immediate read-only background UID probe
        so UID updates without requiring the user to click back into the game.
        """
        uid_adapter = getattr(self, "uid_adapter", None)
        if uid_adapter is not None:
            rearm = getattr(uid_adapter, "trigger_uid_rescan", None)
            if callable(rearm):
                try:
                    rearm(clear_lock=clear_lock, allow_prefix_switch=allow_prefix_switch)
                except TypeError:
                    rearm(clear_lock=clear_lock)
            elif callable(getattr(uid_adapter, "reset_reverify_timer", None)):
                uid_adapter.reset_reverify_timer()
        if clear_lock:
            self._active_uid = None
            self._active_player_name = None
        self._hud_lang_reprobe_needed = True
        self._hud_lang_last_probe_mono = -999.0
        self._hud_lang_probe_attempts = 0
        self._background_uid_rescan_pending = True
        self._last_background_uid_probe_mono = -999.0
        streamer_mask_active = bool(getattr(self, "_uid_mask_visible", False) or self._streamer_mode_active())
        if (
            not getattr(self, "_stopped", False)
            and (getattr(self, "_validated_target", None) is None or streamer_mask_active)
            and getattr(self, "_executor", None) is not None
            and getattr(self, "_pending", None) is None
            and getattr(self, "_pending_bg_uid", None) is None
        ):
            self._maybe_run_background_uid_probe(executor=self._executor)

    def _probe_background_uid(
        self,
        discovered: WindowIdentity,
        *,
        explicit_rescan: bool = False,
    ) -> tuple[object | None, datetime | None]:
        """Strictly read-only one-shot UID probe for a visible unfocused game window."""
        uid_adapter = getattr(self, "uid_adapter", None)
        capture = getattr(getattr(self, "observer", None), "_capture", None)
        cap_bg = getattr(capture, "capture_background_frame", None)
        if uid_adapter is None or not callable(cap_bg):
            return None, None
        max_reads = max(1, int(getattr(uid_adapter, "confirm_frames", 3))) if explicit_rescan else 1
        last_obs = None
        last_at = None
        streamer_safe = bool(getattr(self, "_uid_mask_visible", False) or self._streamer_mode_active())
        for idx in range(max_reads):
            if getattr(self, "_stopped", False):
                break
            try:
                try:
                    bg_frame = cap_bg(discovered.hwnd, streamer_safe=streamer_safe)
                except TypeError:
                    bg_frame = cap_bg(discovered.hwnd)
            except Exception as exc:
                now_bg_warn = self._clock() if callable(getattr(self, "_clock", None)) else time.monotonic()
                last_bg_msg, last_bg_at = getattr(self, "_last_bg_uid_capture_warn", (None, -999.0))
                err_txt = f"{type(exc).__name__}: {exc}"
                if err_txt != last_bg_msg or (now_bg_warn - last_bg_at) >= 15.0:
                    self._last_bg_uid_capture_warn = (err_txt, now_bg_warn)
                    cap_diag = getattr(capture, "capture_diagnostics", {}) or {}
                    _LOG.warning(
                        "background uid capture failed (os_build=%s backend=%s): %s",
                        cap_diag.get("os_build"),
                        cap_diag.get("capture_tier") or "one_shot",
                        err_txt,
                    )
                break
            if bg_frame is None:
                break
            if not self._is_valid_inworld_probe_frame(bg_frame):
                break
            self._health_last_client_size = f"{int(bg_frame.width)}x{int(bg_frame.height)}"
            if getattr(self, "_health_first_frame_at", None) is None:
                self._health_first_frame_at = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
            last_at = bg_frame.captured_at
            try:
                obs = uid_adapter.observe(bg_frame, force=True)
            except Exception:
                _LOG.debug("background uid ocr skipped", exc_info=True)
                break
            last_obs = obs
            if obs is not None and obs.locked and obs.uid and (not explicit_rescan or obs.switched or not getattr(uid_adapter, "_rescan_armed", False)):
                break
            if idx + 1 < max_reads:
                if obs is None or (not obs.raw_text and getattr(uid_adapter, "_pending_count", 0) == 0):
                    break
                time.sleep(0.06)
        return last_obs, last_at

    def _collect_background_uid_probe(self) -> bool:
        """Consume a completed background UID probe on the UI thread (never shows overlays)."""
        pending = getattr(self, "_pending_bg_uid", None)
        if pending is None:
            return False
        if not pending.done():
            root = getattr(self, "root", None)
            if root is not None and not getattr(self, "_stopped", False):
                try:
                    root.after(120, self._collect_background_uid_probe)
                except Exception:
                    pass
            return False
        self._pending_bg_uid = None
        try:
            uid_obs, observed_at = pending.result()
        except Exception:
            _LOG.debug("background uid probe rejected", exc_info=True)
            return False
        if uid_obs is None:
            return False
        override_uid = getattr(getattr(self, "settings", None), "tracking_uid_override", None)
        if isinstance(override_uid, str) and override_uid.strip().isdigit() and override_uid.strip().strip("0"):
            return False
        if getattr(uid_obs, "locked", False) and getattr(uid_obs, "uid", None):
            self._apply_detected_uid(uid_obs, None, observed_at=observed_at or utcnow())
            return True
        return False

    def _maybe_run_background_uid_probe(self, *, executor=None) -> bool:
        """Probe UID read-only when PetitPlanet.exe is visible & non-minimized in background."""
        uid_adapter = getattr(self, "uid_adapter", None)
        validator = getattr(self, "target_validator", None)
        capture = getattr(getattr(self, "observer", None), "_capture", None)
        if (
            uid_adapter is None
            or validator is None
            or not callable(getattr(capture, "capture_background_frame", None))
            or getattr(self, "_pending_bg_uid", None) is not None
        ):
            return False
        override_uid = getattr(getattr(self, "settings", None), "tracking_uid_override", None)
        if isinstance(override_uid, str) and override_uid.strip().isdigit() and override_uid.strip().strip("0"):
            return False
        explicit_rescan = bool(getattr(self, "_background_uid_rescan_pending", False))
        needs_initial_uid = getattr(self, "_active_uid", None) is None and getattr(uid_adapter, "locked_uid", None) is None
        if not explicit_rescan and not needs_initial_uid:
            return False
        now_mono = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
        last_mono = float(getattr(self, "_last_background_uid_probe_mono", -999.0))
        if not explicit_rescan and (now_mono - last_mono) < 1.5:
            return False
        discovered = validator.discover()
        if discovered is None or not discovered.alive or not discovered.visible:
            return False
        if getattr(self, "_history", None) is not None and self._process_session is None:
            try:
                self._attach_process(discovered, foreground=False)
            except Exception:
                _LOG.debug("background process attach skipped", exc_info=True)
        self._last_background_uid_probe_mono = now_mono
        self._background_uid_rescan_pending = False
        if executor is not None:
            self._pending_bg_uid = executor.submit(
                self._probe_background_uid,
                discovered,
                explicit_rescan=explicit_rescan,
            )
            root = getattr(self, "root", None)
            if root is not None and not getattr(self, "_stopped", False):
                try:
                    root.after(120, self._collect_background_uid_probe)
                except Exception:
                    pass
            return True
        uid_obs, observed_at = self._probe_background_uid(discovered, explicit_rescan=explicit_rescan)
        if uid_obs is not None and getattr(uid_obs, "locked", False) and getattr(uid_obs, "uid", None):
            self._apply_detected_uid(uid_obs, None, observed_at=observed_at or utcnow())
            return True
        return False

    def _reset_vision_evidence(self):
        if getattr(self, "current_fish_adapter", None):
            self.current_fish_adapter._cached_target = None
        if getattr(self, "catch_panel_adapter", None):
            self.catch_panel_adapter.reset_capture_evidence()
        reset_hud = getattr(getattr(self, "hud_metrics_adapter", None), "reset_capture_evidence", None)
        if reset_hud is not None:
            reset_hud()

    def _save_hud_metrics(self) -> None:
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        if history is not None and session is not None:
            snapshot = dict(self._ledger.hud_metrics_snapshot())
            det_lang = getattr(self, "_detected_game_language", None)
            if isinstance(det_lang, str) and det_lang:
                snapshot["detected_game_language"] = det_lang
                det_src = getattr(self, "_detected_game_language_source", None)
                if isinstance(det_src, str) and det_src:
                    snapshot["detected_game_language_source"] = det_src
            status_id = getattr(self, "_status_session_id", None)
            if status_id:
                history.save_status_metrics(status_id, snapshot)
            elif self._ledger.stamina_profile is None:
                history.save_session_metrics(session.session_id, snapshot)

    def _observe_hud_metrics(self, metrics) -> None:
        if metrics is None:
            return
        accepted = self._ledger.observe_hud_metrics(metrics)
        if accepted and getattr(metrics, "stable", False):
            self._save_hud_metrics()
            _LOG.debug("hud_metrics frame=%s stamina=%s food=%s food_used=%s stable=%s",
                       metrics.frame_id, metrics.stamina_current,
                       self._ledger.food_current_total, self._ledger.food_used, metrics.stable)

    def _suppress_scene(self, *, draw):
        """Forget transient visuals without advancing or clearing the ledger."""
        if getattr(self, "_last_state", None) != "non_gameplay_surface":
            if getattr(self, "_ledger", None) is not None:
                self._ledger.invalidate_hud_continuity()
        self._last_view = None
        self._published_snapshot = None
        self._published_scene_stamp = None
        if draw and (getattr(self, "_last_state", None) != "non_gameplay_surface"
                     or getattr(self, "_visible", False) or getattr(self, "_status_visible", False)):
            if (sys.platform == "win32"
                    and getattr(self, "_status_visible", False)
                    and isinstance(getattr(self, "_status_native_hwnd", None), int)
                    and hasattr(self, "status_root")
                    and getattr(self, "_executor", None) is not None):
                now_sup = self._now_monotonic()
                if getattr(self, "_visible", False):
                    self._start_activity_hide_anim(now=now_sup)
                    self._card_available = False
                if getattr(self, "_farm_timer_visible", False):
                    self._hide_farm_timer_dock()
                if getattr(self, "_orders_visible", False):
                    cur_of = getattr(self, "_orders_fade_anim", None)
                    if not (isinstance(cur_of, dict) and cur_of.get("hide_on_complete")):
                        cur_oa = float(getattr(self, "_orders_current_alpha", 0.0))
                        start_oa = cur_oa if cur_oa > 0.01 else float(getattr(self, "status_settings", OverlaySettings()).opacity)
                        self._start_orders_fade_anim(start_oa, 0.0, hide_on_complete=True, now=now_sup)
                if getattr(self, "_checklist_visible", False):
                    cur_cf = getattr(self, "_checklist_fade_anim", None)
                    if not (isinstance(cur_cf, dict) and cur_cf.get("hide_on_complete")):
                        cur_ca = float(getattr(self, "_checklist_current_alpha", 0.0))
                        start_ca = cur_ca if cur_ca > 0.01 else float(getattr(self, "status_settings", OverlaySettings()).opacity)
                        self._start_checklist_fade_anim(start_ca, 0.0, hide_on_complete=True, now=now_sup)
                self._orders_last_activity_at = None
                self._orders_idle_hidden = False
                self._checklist_last_activity_at = None
                self._checklist_idle_hidden = False
                cur_fade = getattr(self, "_status_fade_anim", None)
                if not (isinstance(cur_fade, dict) and cur_fade.get("hide_on_complete")):
                    cur_alpha = float(getattr(self, "_status_current_alpha", 0.0))
                    start_alpha = cur_alpha if cur_alpha > 0.01 else float(getattr(self, "status_settings", OverlaySettings()).opacity)
                    self._start_status_fade_anim(
                        start_alpha,
                        0.0,
                        hide_on_complete=True,
                        now=now_sup,
                    )
            else:
                self._hide()
        if self._streamer_mode_active() and getattr(self, "_validated_target", None) is not None and getattr(self, "_focus_cutoff", None) is None:
            self._sync_uid_mask()
        self._last_state = "non_gameplay_surface"

    def _recognize_activity(self, panel, *, visual_only: bool = False) -> ActivityEvent | None:
        candidate = replace(panel, panel_changed=True)
        activity = getattr(self, "activity_banner_recognizer", None)
        if panel.activity_action:
            event = activity.recognize(candidate) if activity else None
        else:
            recognizer = self.catch_panel_recognizer
            if candidate.catch_count is None and candidate.activity_quantity is not None:
                candidate = replace(candidate, catch_count=candidate.activity_quantity)
            catch = (recognizer.recognize(candidate, debounce=False, visual_only=visual_only) if isinstance(recognizer, CatchPanelRecognizer)
                     else recognizer.recognize(candidate))
            event = ActivityEvent.from_catch(catch, banner_id=panel.banner_id)
            if activity and panel.result_presence == "candidate":
                reward = activity.recognize(candidate)
                if event and reward and reward.canonical_id != event.canonical_id:
                    return None
                event = event or reward
        if event is None:
            return None
        event = replace(event, banner_anchor=panel.anchor_name, stamina_evidence=panel.stamina_evidence,
                        signal_evidence={**panel.signal_evidence, **event.signal_evidence})
        return self._activity_metadata(event)

    def _lookup_fauna_sell_value(self, canonical_id: str) -> int | None:
        """Read-only catalog sell_value lookup for fish, sea creatures, and insects."""
        if not canonical_id:
            return None
        cache = getattr(self, "_fauna_price_cache", None)
        if isinstance(cache, dict) and canonical_id in cache:
            return cache[canonical_id]
        database = getattr(getattr(self, "catch_panel_recognizer", None), "database", None)
        if database is None:
            database = getattr(getattr(self, "activity_banner_recognizer", None), "database", None)
        if database is None:
            return None
        try:
            row = database.connection.execute(
                "SELECT sell_value FROM catalog_entities WHERE canonical_id=? AND active=1 "
                "AND domain IN ('fish', 'shore_creatures', 'insects')",
                (canonical_id,),
            ).fetchone()
        except sqlite3.Error:
            return None
        price = valid_coin_value(row["sell_value"]) if row is not None else None
        if isinstance(cache, dict):
            cache[canonical_id] = price
        return price

    def _activity_metadata(self, event: ActivityEvent) -> ActivityEvent:
        """Use the same conflict-aware projection for new and restored cards."""
        database = getattr(getattr(self, "catch_panel_recognizer", None), "database", None)
        if database is None:
            return event
        visual = entity_visual(database, event.canonical_id, getattr(self, "_asset_root", None))
        source_ids = tuple(sorted(set(event.metadata_source_ids).union(visual.source_ids)))
        self._event_visual = (event.canonical_id, visual)
        if event.event_type in GATHER_EVENT_TYPES or event.event_type == "coin_pickup":
            return replace(event, habitat=visual.habitat, metadata_source_ids=source_ids)
        tier = rarity_token(visual.quality)
        entity = database.connection.execute(
            "SELECT * FROM catalog_entities WHERE canonical_id=? AND active=1", (event.canonical_id,),
        ).fetchone()
        facts = database.catalog_creature_facts(dict(entity)) if entity and entity["domain"] in CREATURE_DOMAINS else None
        if facts:
            visual = replace(visual, habitat=facts["habitat"])
            self._event_visual = (event.canonical_id, visual)
            if event.catch is not None:
                event = replace(event, catch=replace(event.catch, habitat=facts["habitat"]))
        exclusive_regions = tuple(facts["exclusive_zones"]) if facts else ()
        availability_constraints = tuple(
            facts[field] for field in CONDITION_FIELDS
            if facts and facts[field] and facts[field] != ANY_LABELS[field]
        )
        special_variant = (entity["special_variant"] if facts and "special_variant" not in facts["disputed_fields"]
                           else None)
        if facts and facts["quality_state"] == "unresolved":
            tier = None
        shown_quality = visual.quality if tier else None
        quality_class = quality_class_key(
            shown_quality, special_variant, bool(exclusive_regions),
        )
        sell_value = (
            valid_coin_value(entity["sell_value"])
            if entity is not None and event.event_type in FAUNA_COIN_EVENT_TYPES
            else event.sell_value
        )
        return replace(event, habitat=visual.habitat, tier=tier, tier_color=visual.tier_color if tier else None,
                       tier_field=visual.quality_field if tier else None, tier_source_value=shown_quality,
                       metadata_source_ids=source_ids, exclusive_regions=exclusive_regions,
                       availability_constraints=availability_constraints, quality_class=quality_class,
                       sell_value=sell_value)

    def _apply_detected_uid(self, uid_obs, discovered_name: str | None, *, observed_at: datetime) -> None:
        """Bind or switch active UID, map player name, and isolate per-UID ledger state."""
        if uid_obs is None or not getattr(uid_obs, "locked", False) or not getattr(uid_obs, "uid", None):
            return
        uid = str(uid_obs.uid)
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        profile_store = getattr(self, "profile_store", None)
        previous_uid = getattr(self, "_active_uid", None)
        clean_discovered = discovered_name.strip() if isinstance(discovered_name, str) and discovered_name.strip() else None

        if uid != previous_uid:
            if previous_uid is not None:
                self._save_hud_metrics()
            self._active_uid = uid
            mapped_name: str | None = None
            uid_server_region: str | None = None
            stored_label: str | None = None
            stored_user_locked = False
            if profile_store is not None:
                try:
                    if profile_store.is_truncated_prefix(uid):
                        _LOG.info("uid_truncated_prefix_blocked_from_profiles uid_len=%d", len(uid))
                        return
                    stored_prof = profile_store.find_by_uid(uid)
                    if stored_prof is not None:
                        uid_server_region = stored_prof.server_region
                        stored_user_locked = (getattr(stored_prof, "name_source", None) == "user_setting")
                        raw_stored = stored_prof.label.strip() if stored_prof.label else ""
                        if stored_user_locked and raw_stored:
                            stored_label = raw_stored
                        elif raw_stored and raw_stored not in {f"UID {uid}", uid} and getattr(stored_prof, "name_source", None) != "center_nameplate_ocr":
                            stored_label = raw_stored
                except (ValueError, OSError, sqlite3.Error):
                    pass
            if history is not None:
                try:
                    existing_profile = history.uid_profile(uid)
                    hist_name: str | None = None
                    hist_user_locked = False
                    if existing_profile and existing_profile.get("display_name"):
                        candidate_name = str(existing_profile["display_name"]).strip()
                        hist_src = str(existing_profile.get("name_source") or "").strip()
                        hist_user_locked = (hist_src == "user_setting")
                        if hist_user_locked and candidate_name:
                            hist_name = candidate_name
                        elif candidate_name and candidate_name not in {f"UID {uid}", uid} and hist_src != "center_nameplate_ocr":
                            hist_name = candidate_name
                    if stored_user_locked and stored_label is not None:
                        mapped_name = stored_label
                    elif hist_user_locked and hist_name is not None:
                        mapped_name = hist_name
                    elif stored_label is not None:
                        mapped_name = stored_label
                    elif hist_name is not None:
                        mapped_name = hist_name
                    else:
                        mapped_name = clean_discovered

                    if uid_server_region is None and existing_profile and existing_profile.get("server_region"):
                        uid_server_region = str(existing_profile["server_region"])

                    if stored_user_locked and stored_label is not None and (not hist_user_locked or hist_name != stored_label):
                        history.record_uid_seen(
                            uid,
                            display_name=stored_label,
                            name_source="user_setting",
                            seen_at=observed_at,
                            increment_session=True,
                            server_region=uid_server_region,
                        )
                    else:
                        allow_discovered_save = not (stored_user_locked or hist_user_locked or stored_label is not None or hist_name is not None)
                        name_to_save = clean_discovered if allow_discovered_save else None
                        history.record_uid_seen(
                            uid,
                            display_name=name_to_save,
                            name_source="detected_profile" if name_to_save else None,
                            seen_at=observed_at,
                            increment_session=True,
                            server_region=uid_server_region,
                        )
                except (ValueError, sqlite3.Error):
                    _LOG.debug("failed to persist uid profile", exc_info=True)
            else:
                mapped_name = stored_label if stored_label is not None else clean_discovered
            if profile_store is not None:
                try:
                    sync_source = "user_setting" if (stored_user_locked or (mapped_name and history is not None and (existing_profile or {}).get("name_source") == "user_setting")) else None
                    profile_store.upsert_detected(
                        uid,
                        display_name=mapped_name,
                        name_source=sync_source,
                        server_region=uid_server_region,
                    )
                except (ValueError, OSError, sqlite3.Error):
                    _LOG.debug("failed to sync detected uid to profile store", exc_info=True)

            current_stamina_profile = getattr(self, "stamina_profile", None)
            if (uid_server_region is not None
                    and current_stamina_profile is not None
                    and not getattr(self, "_server_profile_explicit_override", False)
                    and current_stamina_profile.reset_hour == SERVER_DAILY_RESET_HOUR):
                try:
                    uid_clock = server_profile_for_region(uid_server_region)
                    if uid_clock != current_stamina_profile:
                        self.stamina_profile = uid_clock
                except ValueError:
                    pass

            resumed_uid = getattr(self, "_status_session_uid", None)
            if resumed_uid is None and history is not None and getattr(self, "_status_session_id", None):
                try:
                    resumed_uid = history.status_session_uid(self._status_session_id)
                except sqlite3.Error:
                    resumed_uid = None

            profile_changed = (
                getattr(self, "stamina_profile", None) != current_stamina_profile
            )
            if previous_uid is None and (resumed_uid is None or resumed_uid == uid) and not profile_changed:
                if history is not None and session is not None:
                    try:
                        history.bind_session_uid(
                            session.session_id,
                            uid,
                            status_session_id=getattr(self, "_status_session_id", None),
                            claim_unscoped=True,
                        )
                    except (ValueError, sqlite3.Error):
                        _LOG.debug("failed to bind initial session uid", exc_info=True)
                self._status_session_uid = uid
                _LOG.info("uid_locked uid=%s mapped_name=%r confidence=%.4f",
                          uid, mapped_name, float(getattr(uid_obs, "confidence", 0.0)))
            else:
                active_profile = getattr(self, "stamina_profile", None)
                day_key = (
                    active_profile.server_day(observed_at)
                    if (active_profile is not None and active_profile.configured)
                    else getattr(self._ledger, "server_day_key", None)
                )
                new_status_id = self._open_status_session(session, day_key, observed_at, uid=uid)
                new_ledger = ActivityLedger(
                    session.started_at if session else observed_at,
                    stamina_profile=getattr(self, "stamina_profile", None),
                    process_session_id=session.session_id if session else None,
                    price_lookup=self._lookup_fauna_sell_value,
                )
                new_ledger.ensure_server_day(observed_at)
                new_ledger.status_session_id = new_status_id
                if history is not None and session is not None and new_status_id is not None:
                    try:
                        metrics = history.status_metrics(new_status_id)
                        through_frame = metrics.get("through_frame")
                        if not through_frame:
                            new_ledger.restore_hud_metrics(metrics, at=observed_at)
                        for committed in history.committed_events(session.session_id, status_session_id=new_status_id):
                            new_ledger.project(committed.event, event_id=committed.event_id)
                            if committed.event.frame_id == through_frame:
                                new_ledger.restore_hud_metrics(metrics, at=observed_at)
                        new_ledger.invalidate_hud_continuity()
                    except sqlite3.Error:
                        _LOG.debug("failed to restore switched uid ledger", exc_info=True)
                self._ledger = new_ledger
                self._status_session_id = new_status_id
                self._status_session_uid = uid
                self._status_session_started_monotonic = self._clock()
                self._clear_current_status()
                self._last_reconciled_ledger_version = (
                    history.ledger_version(session.session_id, status_session_id=new_status_id)
                    if (history is not None and session is not None)
                    else None
                )
                pending_outbox = (
                    history.pending_render_count(session.session_id, status_session_id=new_status_id)
                    if (history is not None and session is not None)
                    else 0
                )
                self._activity_last_rendered_seq = int(getattr(new_ledger, "ledger_seq", 0))
                if pending_outbox == 0 and new_ledger.last_event:
                    new_ledger.last_event = self._activity_metadata(new_ledger.last_event)
                    self._catch_retention.record(new_ledger.last_event)
                    self._activity_idle_hidden = True
                _LOG.info("uid_switched from=%s to=%s mapped_name=%r status_session=%s restored=%d",
                          previous_uid or resumed_uid, uid, mapped_name, new_status_id, new_ledger.event_count)

            self._active_player_name = mapped_name
            panel_adapter = getattr(self, "catch_panel_adapter", None)
            if mapped_name and panel_adapter is not None and callable(getattr(panel_adapter, "set_local_player_name", None)):
                panel_adapter.set_local_player_name(mapped_name)
            self._sync_uid_mask()

    def _map_uid_from_local_event(self, event: ActivityEvent) -> None:
        """Auto-map locked UID to confirmed local actor name from an accepted local event."""
        uid = getattr(self, "_active_uid", None)
        current_name = getattr(self, "_active_player_name", None)
        if not uid or (current_name and current_name not in {f"UID {uid}", uid}):
            return
        evidence = event.ownership_evidence or ""
        match = re.search(r"ocr='([^']+)'", evidence)
        if not match:
            return
        confirmed_name = match.group(1).strip()
        if not confirmed_name:
            return
        history = getattr(self, "_history", None)
        profile_store = getattr(self, "profile_store", None)
        if profile_store is not None:
            try:
                st_prof = profile_store.find_by_uid(uid)
                if st_prof is not None and st_prof.label and st_prof.label.strip() not in {"", uid, f"UID {uid}"}:
                    self._active_player_name = st_prof.label.strip()
                    return
            except (ValueError, OSError, sqlite3.Error):
                pass
        if history is not None:
            try:
                ex_prof = history.uid_profile(uid)
                if ex_prof and ex_prof.get("name_source") == "user_setting" and ex_prof.get("display_name"):
                    self._active_player_name = str(ex_prof["display_name"]).strip()
                    return
            except sqlite3.Error:
                pass
        self._active_player_name = confirmed_name
        if history is not None:
            try:
                history.record_uid_seen(
                    uid, display_name=confirmed_name, name_source="local_event_ownership", seen_at=event.occurred_at,
                )
            except (ValueError, sqlite3.Error):
                pass
        if profile_store is not None:
            try:
                profile_store.upsert_detected(uid, display_name=confirmed_name)
            except (ValueError, OSError, sqlite3.Error):
                pass
        _LOG.info("uid_mapped_player uid=%s display_name=%r source=local_event_ownership", uid, confirmed_name)

    def _persist_activity(self, event: ActivityEvent) -> bool:
        history = getattr(self, "_history", None)
        if history is not None:
            session = self._process_session
            if session is None:
                return False
            try:
                recorded = bool(
                    history.record(
                        session, event,
                        status_session_id=getattr(self, "_status_session_id", None),
                        uid=getattr(self, "_active_uid", None),
                    )
                )
            except sqlite3.OperationalError as exc:
                _LOG.warning(
                    "transient_sqlite_contention_retryable frame=%s banner=%s err=%s",
                    event.frame_id, event.banner_id, exc,
                )
                return False
            if not recorded:
                return False
            if self._lifetime is not None:
                self._lifetime += 1
            return True
        database = getattr(self.catch_panel_recognizer, "database", None)
        if not self.persist_session or database is None:
            return True
        if self._session_id is None:
            if database.connection.execute("PRAGMA database_list").fetchone()[2]:
                return True
            self._session_id = database.start_session(event.occurred_at)
        if event.catch and event.event_type == "catch":
            self.catch_panel_recognizer.persist(self._session_id, event.catch)
        else:
            database.record_activity_event(
                self._session_id, event.event_type, occurred_at=event.occurred_at,
                category=event.category, confidence=event.confidence,
                ownership=event.ownership, ownership_evidence=event.ownership_evidence,
                payload={"canonical_id": event.canonical_id, "canonical_name": event.name,
                         "frame_id": event.frame_id, "banner_id": event.banner_id, "quantity": event.quantity,
                         "source": event.source, "action_evidence": event.action_evidence,
                         "roi": event.source_roi, "catalog_status": event.catalog_status,
                         "habitat": event.habitat, "exclusive_regions": event.exclusive_regions,
                         "availability_constraints": event.availability_constraints,
                         "quality_class": event.quality_class,
                         "tier": event.tier, "tier_color": event.tier_color,
                         "tier_field": event.tier_field, "metadata_source_ids": event.metadata_source_ids},
            )
        return True

    def _on_accepted_activity(self, event: ActivityEvent) -> None:
        """Wake Status Bar Auto-Hide Idle, update active fauna stopwatch, feed Orders, and trigger Gameta."""
        self._note_status_activity(event=event)
        controller = getattr(self, "_farm_timer_controller", None)
        if controller is not None and controller.record_event(event):
            if getattr(self, "_farm_timer_visible", False):
                self._sync_farm_timer_dock()
        self._ingest_order_event(event)
        manager = getattr(self, "gameta_refresh", None)
        if manager is None or getattr(self, "_stopped", False):
            return
        try:
            manager.trigger(event)
        except Exception:
            _LOG.exception("Gameta refresh trigger failed")

    def _on_refined_activity(self, prev_event: ActivityEvent, refined: ActivityEvent) -> None:
        """Propagate in-place prefix refinement to FarmTimerController, OrderManager, and Gameta."""
        self._note_status_activity(event=refined)
        controller = getattr(self, "_farm_timer_controller", None)
        if controller is not None and hasattr(controller, "reconcile_refined_event"):
            if controller.reconcile_refined_event(prev_event, refined):
                if getattr(self, "_farm_timer_visible", False):
                    self._sync_farm_timer_dock()
        self._reconcile_refined_order_event(prev_event, refined)
        manager = getattr(self, "gameta_refresh", None)
        if manager is None or getattr(self, "_stopped", False):
            return
        try:
            manager.trigger(refined)
        except Exception:
            _LOG.exception("Gameta refresh trigger failed on refinement")

    def _publish_notification(self, notification: StatusNotification | None) -> bool:
        gate = getattr(self, "_notification_gate", None)
        if gate is None:
            return False
        return gate.accept(notification)

    def notify_snapshot_entry(self, entry: Mapping[str, Any], *, snapshot_key: str | None = None) -> bool:
        """Publish one already hash-verified provider row without persistence."""
        return self._publish_notification(notification_from_snapshot_entry(entry, snapshot_key=snapshot_key))

    @property
    def gameta_diagnostics(self) -> dict[str, Any]:
        """Return enrichment diagnostics without exposing them to event state."""
        manager = getattr(self, "gameta_refresh", None)
        return dict(manager.diagnostics) if manager is not None else {"status": "disabled"}

    def _place_card(self, layout, render):
        self._draw(render)
        width = getattr(self, "_activity_card_width", render.panel.width)
        card = replace(render.panel, x=render.panel.right - width, width=width,
                       height=getattr(self, "_activity_card_height", render.panel.height))
        self._position(replace(layout, panel=card))
        self._card_available = bool(card.width and card.height)
        return card

    def _clear_burst_if_outbox_idle(self) -> None:
        """Reset rolling gather burst once game banners vanish and outbox is drained."""
        session = getattr(self, "_process_session", None)
        history = getattr(self, "_history", None)
        if session is not None and history is not None:
            try:
                if history.pending_render_count(session.session_id) > 0:
                    return
            except Exception:
                pass
        burst = getattr(self, "_gather_burst", None)
        if burst is not None:
            burst.clear()
        queue = getattr(self, "_render_queue", None)
        if queue is not None and hasattr(queue, "_last_burst_occurred_at"):
            queue._last_burst_occurred_at = None

    def _ensure_render_queue(self) -> ActivityRenderQueue:
        queue = getattr(self, "_render_queue", None)
        burst = getattr(self, "_gather_burst", None)
        if queue is None:
            queue = ActivityRenderQueue(
                burst_tracker=burst if isinstance(burst, GatherBurstTracker) else None,
                max_concurrent_banners=max(1, int(getattr(self, "_max_concurrent_banners", 1) or 1)),
                min_slot_duration_s=max(0.0, float(getattr(self, "_banner_drain_interval_s", 0.0) or 0.0)),
            )
            self._render_queue = queue
        elif isinstance(burst, GatherBurstTracker) and queue.burst_tracker is not burst:
            queue.burst_tracker = burst
        return queue

    def reconcile_status_from_ledger(self, *, force: bool = False) -> bool:
        """Idempotently reconcile Status Bar counters from committed ``accepted_events``."""
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        ledger = getattr(self, "_ledger", None)
        if history is None or session is None or ledger is None:
            return False
        status_id = getattr(self, "_status_session_id", None)
        version = history.ledger_version(session.session_id, status_session_id=status_id)
        if not force and version == getattr(self, "_last_reconciled_ledger_version", None):
            return False
        committed = history.committed_events(
            session.session_id,
            status_session_id=status_id,
            unscoped_only=(status_id is None),
        )
        ledger.rebuild_from_events(committed, preserve_hud_metrics=True, preserve_presence=True)
        self._last_reconciled_ledger_version = version
        return True

    def _enqueue_uncertain_banner(self, panel: CatchPanelFrame, *, reason: str) -> int | None:
        """Record a non-foreign uncertain/unmatched banner candidate without incrementing counters."""
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        if history is None or session is None or not hasattr(history, "record_uncertain"):
            return None
        own_val = str(getattr(panel.ownership, "value", panel.ownership) or "unknown").strip().casefold()
        if own_val == "foreign_player":
            return None
        candidates: list[str] = []
        raw_text = panel.ocr_text if isinstance(panel.ocr_text, str) else None
        if raw_text and raw_text.strip():
            for rec_attr in ("catch_panel_recognizer", "activity_banner_recognizer"):
                rec = getattr(self, rec_attr, None)
                cand_fn = getattr(rec, "candidate_catalog_matches", None)
                if callable(cand_fn):
                    try:
                        for cid, _cname in cand_fn(raw_text):
                            if cid not in candidates:
                                candidates.append(cid)
                    except Exception:
                        pass
        try:
            queue_id = history.record_uncertain(
                session,
                frame_id=panel.frame_id,
                occurred_at=panel.captured_at,
                reason=reason,
                ocr_text=raw_text,
                ocr_confidence=panel.ocr_confidence,
                ownership=own_val,
                anchor_name=panel.anchor_name,
                roi=panel.roi,
                candidate_ids=candidates[:8],
                status_session_id=getattr(self, "_status_session_id", None),
                uid=getattr(self, "_active_uid", None),
            )
            retry_q = getattr(self, "_deferred_retry_queue", None)
            if retry_q is not None and queue_id is not None:
                retry_q.attach_uncertain_queue_id(panel.frame_id, queue_id)
            return queue_id
        except Exception:
            _LOG.debug("uncertain event enqueue skipped", exc_info=True)
            return None

    @staticmethod
    def _extract_frame_seq(frame_id: str | None) -> int | None:
        if not isinstance(frame_id, str) or not frame_id:
            return None
        base = frame_id.split("|", 1)[0]
        parts = base.rsplit("-", 1)
        if len(parts) == 2 and parts[1].isdigit():
            try:
                return int(parts[1])
            except ValueError:
                return None
        return None

    def _record_recent_accepted(
        self,
        *,
        frame_id: str,
        captured_monotonic: float,
        anchor_name: str | None,
        canonical_id: str,
        slot_epoch: int | None,
    ) -> None:
        ring = getattr(self, "_recent_accepted_ring", None)
        if ring is None:
            ring = deque(maxlen=32)
            self._recent_accepted_ring = ring
        ring.append((
            str(frame_id),
            self._extract_frame_seq(frame_id),
            float(captured_monotonic),
            anchor_name,
            str(canonical_id),
            slot_epoch,
        ))

    def _is_deferred_crop_already_accepted(
        self,
        crop: DeferredBannerCrop,
        *,
        canonical_id: str | None = None,
    ) -> bool:
        """Return True when this frame, slot/epoch, or recent shifted banner already accepted."""
        ledger = getattr(self, "_ledger", None)
        if ledger is not None and crop.frame_id in getattr(ledger, "_seen_frames", ()):
            return True
        accepted_slots = getattr(self, "_accepted_slot_epochs", None) or {}
        slot_rec = accepted_slots.get(crop.anchor_name)
        if slot_rec is not None:
            acc_ep, acc_cid, acc_mono = slot_rec
            newer_epoch = bool(crop.slot_epoch is not None and crop.slot_epoch > (acc_ep or 0))
            if not newer_epoch:
                if crop.slot_epoch is not None and acc_ep is not None and acc_ep == crop.slot_epoch:
                    if canonical_id is None or acc_cid == canonical_id:
                        return True
                if canonical_id is not None and acc_cid == canonical_id:
                    if -1.0 <= (float(crop.captured_monotonic) - float(acc_mono)) <= 1.5:
                        return True
        ring = getattr(self, "_recent_accepted_ring", None)
        if ring:
            crop_seq = self._extract_frame_seq(crop.frame_id)
            crop_mono = float(crop.captured_monotonic)
            for _acc_fid, acc_seq, acc_mono, acc_anchor, acc_cid, acc_ep in reversed(ring):
                if canonical_id is not None and acc_cid != canonical_id:
                    continue
                same_slot = bool(acc_anchor and crop.anchor_name and acc_anchor == crop.anchor_name)
                shifted_slot = bool(
                    acc_anchor in ("activity_banner_row_1", "activity_banner_row_2")
                    and crop.anchor_name in ("activity_banner_row_1", "activity_banner_row_2")
                    and acc_anchor != crop.anchor_name
                )
                if not (same_slot or shifted_slot):
                    continue
                if same_slot and crop.slot_epoch is not None and crop.slot_epoch > (acc_ep or 0):
                    continue
                dt = crop_mono - float(acc_mono)
                within_time = (-1.0 <= dt <= 1.5)
                within_frames = (
                    crop_seq is not None and acc_seq is not None and abs(crop_seq - acc_seq) <= 10
                )
                if within_time or within_frames:
                    if canonical_id is not None or same_slot:
                        return True
        return False

    def _process_deferred_banner_retries(self, *, now: float, draw: bool) -> bool:
        """Run at most ONE bounded multi-variant re-OCR retry once backlog clears.

        Promotes via ``promote_uncertain_event`` (or canonical ledger record)
        ONLY when both canonical match and strict local ownership succeed AND
        the slot/epoch has not already been accepted. Never mutates live
        ``BannerStackQueueTracker._prev_stack`` with stale frames.
        """
        retry_q = getattr(self, "_deferred_retry_queue", None)
        adapter = getattr(self, "catch_panel_adapter", None)
        recheck_fn = getattr(adapter, "recheck_deferred_crop", None)
        if retry_q is None or not callable(recheck_fn):
            return False
        expired = retry_q.evict_expired(now)
        history = getattr(self, "_history", None)
        if history is not None and hasattr(history, "dismiss_uncertain_event"):
            for exp in expired:
                if exp.uncertain_queue_id is not None:
                    try:
                        history.dismiss_uncertain_event(exp.uncertain_queue_id, status="expired")
                    except Exception:
                        pass
        crop = retry_q.pop_ready(now, is_already_accepted=self._is_deferred_crop_already_accepted)
        if crop is None:
            return False
        rechecked = recheck_fn(crop)
        if rechecked is None:
            return False
        event = self._recognize_activity(rechecked)
        if event is None or not event.verified_local:
            return False
        if self._is_deferred_crop_already_accepted(crop, canonical_id=event.canonical_id):
            retry_q.skipped_already_accepted += 1
            return False
        if not self._ledger.accepts_server_time(event.occurred_at) or event.frame_id in self._ledger._seen_frames:
            return False
        banner_id = f"deferred:{crop.anchor_name}:{crop.slot_epoch or 0}:{event.canonical_id}:{crop.frame_id}"
        event = replace(event, banner_id=banner_id)
        session = getattr(self, "_process_session", None)
        if (
            crop.uncertain_queue_id is not None
            and history is not None
            and session is not None
            and hasattr(history, "promote_uncertain_event")
        ):
            try:
                promoted = bool(
                    history.promote_uncertain_event(
                        crop.uncertain_queue_id,
                        session,
                        event,
                        status_session_id=getattr(self, "_status_session_id", None),
                        uid=getattr(self, "_active_uid", None),
                    )
                )
            except Exception:
                _LOG.debug("deferred uncertain promotion failed", exc_info=True)
                promoted = False
            if not promoted:
                return False
            if getattr(self, "_lifetime", None) is not None:
                self._lifetime += 1
            projected_rec = self._ledger.project(event)
        else:
            if not self._persist_activity(event):
                return False
            projected_rec = self._ledger.project(event)

        accepted_slots = getattr(self, "_accepted_slot_epochs", None)
        if accepted_slots is not None and crop.anchor_name:
            accepted_slots[crop.anchor_name] = (crop.slot_epoch, event.canonical_id, crop.captured_monotonic)
        self._record_recent_accepted(
            frame_id=event.frame_id,
            captured_monotonic=crop.captured_monotonic,
            anchor_name=crop.anchor_name,
            canonical_id=event.canonical_id,
            slot_epoch=crop.slot_epoch,
        )
        if hasattr(adapter, "_diag_deferred_promotions"):
            adapter._diag_deferred_promotions += 1
        ledger_backed = history is not None and session is not None
        gather_burst = getattr(self, "_gather_burst", None)
        if not draw:
            self._catch_retention.record(event)
            if gather_burst is not None:
                gather_burst.record(event, now)
                if ledger_backed:
                    self._burst_dirty_from_headless = True
            if projected_rec is not None:
                self._activity_last_rendered_seq = max(
                    int(getattr(self, "_activity_last_rendered_seq", 0)),
                    int(projected_rec.ledger_seq),
                )
        self._publish_notification(notification_from_event(event))
        self._on_accepted_activity(event)
        _LOG.info(
            "local_activity_deferred_promoted frame=%s queue_id=%s id=%s name=%r source=%s",
            event.frame_id, crop.uncertain_queue_id, event.canonical_id, event.name, event.source,
        )
        return True

    def _ack_activity_render_slots(self, slots: list[ActivityRenderSlot]) -> int:
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        self._pending_render_rollback = None
        if history is None or session is None or not slots:
            return 0
        status_id = getattr(self, "_status_session_id", None)
        acked = 0
        for slot in slots:
            acked += history.ack_render_events(
                slot.event_ids,
                session_id=session.session_id,
                status_session_id=status_id,
                render_mode=slot.render_mode,
                render_batch_id=slot.batch_id,
            )
        return acked

    def _release_unacked_render_slots(self, slots: list[ActivityRenderSlot]) -> None:
        queue = getattr(self, "_render_queue", None)
        rollback = getattr(self, "_pending_render_rollback", None)
        self._pending_render_rollback = None
        if queue is None:
            return
        for slot in slots:
            queue.release_slot(slot.batch_id)
        if rollback is not None:
            prev_entries, prev_summary, prev_occurred_at = rollback
            queue.burst_tracker._entries = list(prev_entries)
            queue.burst_tracker._last_summary = prev_summary
            queue._last_burst_occurred_at = prev_occurred_at

    def _prepare_activity_render_slots(self, *, now: float) -> list[ActivityRenderSlot]:
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        if history is None or session is None:
            return []
        status_id = getattr(self, "_status_session_id", None)
        if history.pending_render_count(session.session_id, status_session_id=status_id) <= 0:
            return []
        pending = history.pending_render_events(session.session_id, status_session_id=status_id)
        if not pending:
            return []
        queue = self._ensure_render_queue()
        if getattr(self, "_burst_dirty_from_headless", False):
            queue.burst_tracker.clear()
            queue._last_burst_occurred_at = None
            self._burst_dirty_from_headless = False
        self._pending_render_rollback = (
            list(queue.burst_tracker._entries),
            queue.burst_tracker._last_summary,
            queue._last_burst_occurred_at,
        )
        drained: list[ActivityRenderSlot] = []
        if queue.min_slot_duration_s > 0.0:
            drained = queue.drain_next(pending, now)
        else:
            offset = 0
            while offset < len(pending):
                step = queue.drain_next(pending[offset:], now)
                if not step:
                    break
                drained.extend(step)
                consumed_ids = {eid for slot in step for eid in slot.event_ids}
                advanced = 0
                while offset + advanced < len(pending) and pending[offset + advanced].event_id in consumed_ids:
                    advanced += 1
                if advanced == 0:
                    break
                offset += advanced
        if not drained:
            return []
        latest = drained[-1]
        display_ev = latest.display_event
        if hasattr(self, "_activity_metadata"):
            display_ev = self._activity_metadata(display_ev)
        retention = getattr(self, "_catch_retention", None)
        if retention is not None:
            if isinstance(retention, _CatchResultRetention):
                retention.record(display_ev, force=True)
            else:
                retention.record(display_ev)
        self._activity_updated_at = now
        self._last_banner_at = now
        self._activity_idle_hidden = False
        self._activity_event_seq = int(getattr(self, "_activity_event_seq", 0)) + 1
        prev_anim = getattr(self, "_activity_anim", None)
        if isinstance(prev_anim, dict) and prev_anim.get("mode") == "hide":
            self._activity_recover_from = (
                float(getattr(self, "_activity_current_alpha", 0.0)),
                int(getattr(self, "_activity_current_dx", 0)),
            )
            if hasattr(self, "_cancel_activity_anim"):
                self._cancel_activity_anim()
        elif isinstance(prev_anim, dict) and prev_anim.get("mode") != "show":
            if hasattr(self, "_cancel_activity_anim"):
                self._cancel_activity_anim()
        return drained

    def _prepare_activity_render_from_ledger(
        self,
        *,
        now: float,
    ) -> tuple[list[ActivityRenderSlot], int]:
        """Subscribe Activity Overlay strictly from Event Ledger via cursor.

        Uses the durable SQLite ``overlay_render_outbox`` when attached, or
        subscribes directly to ``ActivityLedger.events_since(cursor)`` for
        in-memory / non-SQLite hosts. Always honors ``GatherBurstTracker``'s
        strict 1-3 most recent banners cap.
        """
        ledger = getattr(self, "_ledger", None)
        ledger_seq = int(getattr(ledger, "ledger_seq", 0)) if ledger is not None else 0
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        if history is not None and session is not None:
            drained = self._prepare_activity_render_slots(now=now)
            return drained, ledger_seq
        if ledger is None or not hasattr(ledger, "events_since"):
            return [], 0
        last_seq = int(getattr(self, "_activity_last_rendered_seq", 0))
        new_records = ledger.events_since(last_seq)
        if not new_records:
            return [], last_seq
        queue = self._ensure_render_queue()
        self._pending_render_rollback = (
            list(queue.burst_tracker._entries),
            queue.burst_tracker._last_summary,
            queue._last_burst_occurred_at,
        )
        pending = [
            SimpleNamespace(
                seq=rec.ledger_seq,
                event_id=rec.event_key,
                event=rec.event,
            )
            for rec in new_records
        ]
        drained: list[ActivityRenderSlot] = []
        if queue.min_slot_duration_s > 0.0:
            drained = queue.drain_next(pending, now)
        else:
            offset = 0
            while offset < len(pending):
                step = queue.drain_next(pending[offset:], now)
                if not step:
                    break
                drained.extend(step)
                consumed_ids = {eid for slot in step for eid in slot.event_ids}
                advanced = 0
                while offset + advanced < len(pending) and pending[offset + advanced].event_id in consumed_ids:
                    advanced += 1
                if advanced == 0:
                    break
                offset += advanced
        if not drained:
            return [], last_seq
        latest = drained[-1]
        display_ev = latest.display_event
        if hasattr(self, "_activity_metadata"):
            display_ev = self._activity_metadata(display_ev)
        retention = getattr(self, "_catch_retention", None)
        if retention is not None:
            if isinstance(retention, _CatchResultRetention):
                retention.record(display_ev, force=True)
            else:
                retention.record(display_ev)
        self._activity_updated_at = now
        self._last_banner_at = now
        self._activity_idle_hidden = False
        self._activity_event_seq = int(getattr(self, "_activity_event_seq", 0)) + 1
        prev_anim = getattr(self, "_activity_anim", None)
        if isinstance(prev_anim, dict) and prev_anim.get("mode") == "hide":
            self._activity_recover_from = (
                float(getattr(self, "_activity_current_alpha", 0.0)),
                int(getattr(self, "_activity_current_dx", 0)),
            )
            if hasattr(self, "_cancel_activity_anim"):
                self._cancel_activity_anim()
        elif isinstance(prev_anim, dict) and prev_anim.get("mode") != "show":
            if hasattr(self, "_cancel_activity_anim"):
                self._cancel_activity_anim()
        target_seq = max(int(s) for slot in drained for s in slot.outbox_seqs)
        return drained, target_seq

    def _build_activity_render(
        self,
        layout: OverlayLayout,
        view: OverlayViewModel,
        display: ActivityEvent,
        *,
        burst_override: GatherBurstSummary | None = None,
        use_burst_override: bool = False,
    ) -> OverlayRender:
        visual = None
        database = getattr(getattr(self, "catch_panel_recognizer", None), "database", None)
        if display and database is not None:
            key, cached = getattr(self, "_event_visual", (None, None))
            if key != display.canonical_id:
                cached = entity_visual(database, display.canonical_id, getattr(self, "_asset_root", None))
                self._event_visual = (display.canonical_id, cached)
                _LOG.info("activity_metadata id=%s sources=%s category=%s tier_color=%s image=%s",
                          display.canonical_id, cached.source_ids, cached.category, cached.tier_color,
                          bool(cached.asset_path))
            visual = cached
        if use_burst_override:
            active_burst = burst_override
        else:
            active_burst = (
                getattr(self, "_gather_burst", None).current(display.canonical_id)
                if getattr(self, "_gather_burst", None) is not None
                else None
            )
        active_lang = self._active_app_language()
        return ActivityPanelRenderer(layout).render(
            view, display, visual, burst=active_burst, locale=active_lang, database=database,
        )

    def drain_pending_render_queue(
        self,
        *,
        layout: OverlayLayout | None = None,
        now: float | None = None,
    ) -> list[ActivityRenderSlot]:
        """Drain and render the next FIFO batch from Event Ledger / outbox without re-running OCR."""
        if not getattr(self, "settings", OverlaySettings()).visible:
            return []
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        ledger = getattr(self, "_ledger", None)
        if (history is None or session is None) and ledger is None:
            return []
        last = getattr(self, "_last_view", None)
        active_layout = layout or (last[0] if last is not None else None)
        if active_layout is None:
            return []
        now_mono = self._clock() if now is None else float(now)
        drained, target_seq = self._prepare_activity_render_from_ledger(now=now_mono)
        if not drained:
            return []
        try:
            if last is not None and last[1] is not None:
                view = last[1]
            else:
                local_clock = getattr(self, "_local_clock", None)
                stamp = (
                    local_clock.tick(force=True)
                    if local_clock is not None
                    else os_local_time(utcnow())
                )
                dashboard = self._activity_dashboard(stamp, now_mono, observed_at=utcnow())
                view = OverlayViewModel.from_observation(
                    FishingObservation(stamp, ObserverStatus.WAITING), dashboard=dashboard,
                )
                self._last_view = (active_layout, view)
            latest = drained[-1]
            display = latest.display_event
            if hasattr(self, "_activity_metadata"):
                display = self._activity_metadata(display)
            act_render = self._build_activity_render(
                active_layout, view, display,
                burst_override=latest.burst_summary, use_burst_override=True,
            )
            if self._scene_expired():
                self._release_unacked_render_slots(drained)
                self._suppress_scene(draw=True)
                return []
            self._place_card(active_layout, act_render)
            if self._scene_expired():
                self._release_unacked_render_slots(drained)
                self._suppress_scene(draw=True)
                return []
            if getattr(self, "_published_snapshot", None) is None:
                self._published_snapshot = (active_layout, act_render, None)
            self._activity_consumed_seq = int(getattr(self, "_activity_event_seq", 0))
            self._show()
            self._ack_activity_render_slots(drained)
            self._activity_last_rendered_seq = max(
                int(getattr(self, "_activity_last_rendered_seq", 0)),
                int(target_seq),
            )
            return drained
        except Exception:
            self._release_unacked_render_slots(drained)
            _LOG.exception("activity_overlay_drain_isolated_error (ledger/status/orders preserved)")
            return []

    def _consume_background_menu_panels(self, observation, panels) -> int:
        """Admit Status-tracked reward banners while overlays stay hidden in Ba Lo/Gift/Mail/Star screens.

        Commits strictly through Event Ledger -> SQLite -> Orders/Status counters
        WITHOUT showing any visual overlay or flashing Activity Overlay on exit.
        """
        if not panels:
            return 0
        if getattr(self, "stamina_profile", None) and not self._ledger.accepts_server_time(observation.captured_at):
            return 0
        self._roll_status_session(utcnow())
        panels_seq = [panels] if isinstance(panels, CatchPanelFrame) else list(panels)
        capture_groups: list[tuple[str, list[CatchPanelFrame]]] = []
        for panel in panels_seq:
            base_fid = panel.frame_id.split("|", 1)[0]
            if capture_groups and capture_groups[-1][0] == base_fid:
                capture_groups[-1][1].append(panel)
            else:
                capture_groups.append((base_fid, [panel]))

        gather_queue = getattr(self, "_gather_queue", None)
        fauna_queue = getattr(self, "_fauna_queue", None)
        committed_count = 0
        for _base_fid, group in capture_groups:
            stationary_map: dict[str, str] = {}
            slot_epochs_map: dict[str, int] = {}
            group_mono: float | None = None
            for p in group:
                if p.captured_monotonic is not None:
                    group_mono = p.captured_monotonic
                if isinstance(getattr(p, "signal_evidence", None), Mapping):
                    s = p.signal_evidence.get("stationary_slots")
                    if isinstance(s, Mapping):
                        stationary_map.update(s)
                    ep = p.signal_evidence.get("slot_epochs")
                    if isinstance(ep, Mapping):
                        for k_ep, v_ep in ep.items():
                            if isinstance(k_ep, str) and isinstance(v_ep, int) and not isinstance(v_ep, bool):
                                slot_epochs_map[k_ep] = v_ep

            recognized_gather: dict[int, ActivityEvent] = {}
            recognized_fauna: dict[int, ActivityEvent] = {}
            stack_entries: list[tuple[int, str, int | None, int | None, str | None]] = []
            fauna_stack_entries: list[tuple[int, str, int | None, int | None, str | None]] = []
            seen_row_names: set[str] = set()

            def _menu_row_rank(name: str | None, fallback: int) -> int:
                if isinstance(name, str) and name.startswith("activity_banner_row_"):
                    suffix = name.rsplit("_", 1)[-1]
                    if suffix.isdigit():
                        return int(suffix)
                return 100 + fallback

            for idx, panel in enumerate(group):
                if (panel.panel_visible
                        and panel.ownership == "local_player"
                        and (panel.ownership_evidence or "").strip()):
                    ev = self._recognize_activity(panel)
                    if ev is not None and (ev.event_type in GATHER_EVENT_TYPES or ev.event_type == "coin_pickup"):
                        recognized_gather[idx] = ev
                        if panel.anchor_name:
                            seen_row_names.add(panel.anchor_name)
                        stack_entries.append((
                            _menu_row_rank(panel.anchor_name, idx),
                            ev.canonical_id,
                            idx,
                            slot_epochs_map.get(panel.anchor_name or ""),
                            panel.anchor_name,
                        ))
                    elif ev is not None and ev.event_type in FAUNA_COIN_EVENT_TYPES:
                        recognized_fauna[idx] = ev
                        if panel.anchor_name:
                            seen_row_names.add(panel.anchor_name)
                        fauna_stack_entries.append((
                            _menu_row_rank(panel.anchor_name, idx),
                            ev.canonical_id,
                            idx,
                            slot_epochs_map.get(panel.anchor_name or ""),
                            panel.anchor_name,
                        ))

            for row_name, stat_cid in stationary_map.items():
                if row_name in seen_row_names:
                    continue
                stat_rank = _menu_row_rank(row_name, 0)
                if gather_queue is not None and stat_cid in getattr(gather_queue, "_prev_stack", ()):
                    stack_entries.append((stat_rank, stat_cid, None, slot_epochs_map.get(row_name), row_name))
                elif fauna_queue is not None and stat_cid in getattr(fauna_queue, "_prev_stack", ()):
                    fauna_stack_entries.append((stat_rank, stat_cid, None, slot_epochs_map.get(row_name), row_name))

            queue_now = group_mono if group_mono is not None else self._clock()
            no_local_banner = not stack_entries and not fauna_stack_entries

            def _menu_bind_arrivals(entries, arrivals_list):
                bound: dict[int, str] = {}
                for pos, occ_id in arrivals_list:
                    panel_idx = entries[pos][2]
                    if panel_idx is not None and panel_idx not in bound:
                        bound[panel_idx] = occ_id
                        continue
                    target_cid = entries[pos][1]
                    for _rank, cid, cand_idx, _ep, _sname in entries:
                        if cand_idx is not None and cid == target_cid and cand_idx not in bound:
                            bound[cand_idx] = occ_id
                            break
                return bound

            new_gather_by_idx: dict[int, str] = {}
            if gather_queue is not None:
                if stack_entries:
                    stack_entries.sort(key=lambda t: t[0])
                    ordered_cids = tuple(t[1] for t in stack_entries)
                    ordered_epochs = (
                        tuple(t[3] for t in stack_entries)
                        if any(t[3] is not None for t in stack_entries)
                        else None
                    )
                    ordered_slots = (
                        tuple(t[4] for t in stack_entries)
                        if any(t[4] is not None for t in stack_entries)
                        else None
                    )
                    arrivals = gather_queue.observe_stack(
                        ordered_cids,
                        slot_epochs=ordered_epochs,
                        slot_names=ordered_slots,
                        now=queue_now,
                    )
                    new_gather_by_idx = _menu_bind_arrivals(stack_entries, arrivals)
                elif no_local_banner:
                    gather_queue.observe_stack((), now=queue_now)
            else:
                new_gather_by_idx = {k: f"m:{k}" for k in recognized_gather}

            new_fauna_by_idx: dict[int, str] = {}
            if fauna_queue is not None:
                if fauna_stack_entries:
                    fauna_stack_entries.sort(key=lambda t: t[0])
                    ordered_f_cids = tuple(t[1] for t in fauna_stack_entries)
                    ordered_f_epochs = (
                        tuple(t[3] for t in fauna_stack_entries)
                        if any(t[3] is not None for t in fauna_stack_entries)
                        else None
                    )
                    ordered_f_slots = (
                        tuple(t[4] for t in fauna_stack_entries)
                        if any(t[4] is not None for t in fauna_stack_entries)
                        else None
                    )
                    f_arrivals = fauna_queue.observe_stack(
                        ordered_f_cids,
                        slot_epochs=ordered_f_epochs,
                        slot_names=ordered_f_slots,
                        now=queue_now,
                    )
                    new_fauna_by_idx = _menu_bind_arrivals(fauna_stack_entries, f_arrivals)
                elif no_local_banner:
                    fauna_queue.observe_stack((), now=queue_now)
            else:
                new_fauna_by_idx = {k: f"mf:{k}" for k in recognized_fauna}

            accepted_slots = getattr(self, "_accepted_slot_epochs", None)
            if accepted_slots is None:
                accepted_slots = {}
                self._accepted_slot_epochs = accepted_slots
            last_slot_commit = getattr(self, "_last_slot_commit", None)
            if last_slot_commit is None:
                last_slot_commit = {}
                self._last_slot_commit = last_slot_commit

            for idx, panel in enumerate(group):
                if not self._ledger.advance_frame(panel.frame_id, panel.captured_at, panel.captured_monotonic):
                    continue
                event = recognized_gather.get(idx) if idx in new_gather_by_idx else (
                    recognized_fauna.get(idx) if idx in new_fauna_by_idx else None
                )
                if event is None or not event.verified_local:
                    continue
                if panel.anchor_name:
                    cur_ep = slot_epochs_map.get(panel.anchor_name)
                    prev_acc = accepted_slots.get(panel.anchor_name)
                    if cur_ep is not None and prev_acc is not None and prev_acc[0] == cur_ep and prev_acc[1] == event.canonical_id:
                        continue
                    seq_tag = new_gather_by_idx.get(idx) or new_fauna_by_idx.get(idx) or (
                        f"ep{cur_ep}" if cur_ep is not None else panel.frame_id
                    )
                    event = replace(event, banner_id=f"menu:{panel.anchor_name}:{seq_tag}:{event.canonical_id}")
                committed_rec = self._ledger.commit(event, persist=self._persist_activity)
                if committed_rec is None:
                    continue
                committed_count += 1
                if panel.anchor_name:
                    cur_ep = slot_epochs_map.get(panel.anchor_name)
                    accepted_slots[panel.anchor_name] = (cur_ep, event.canonical_id, panel.captured_monotonic)
                    last_slot_commit[panel.anchor_name] = (event.canonical_id, panel.captured_monotonic)
                self._record_recent_accepted(
                    frame_id=event.frame_id,
                    captured_monotonic=panel.captured_monotonic,
                    anchor_name=panel.anchor_name,
                    canonical_id=event.canonical_id,
                    slot_epoch=slot_epochs_map.get(panel.anchor_name or ""),
                )
                self._activity_last_rendered_seq = max(
                    int(getattr(self, "_activity_last_rendered_seq", 0)),
                    int(committed_rec.ledger_seq),
                )
                history = getattr(self, "_history", None)
                session = getattr(self, "_process_session", None)
                if history is not None and session is not None:
                    try:
                        pending_rows = history.pending_render_events(
                            session.session_id,
                            status_session_id=getattr(self, "_status_session_id", None),
                            limit=32,
                        )
                        if pending_rows:
                            history.ack_render_events(
                                [r.event_id for r in pending_rows],
                                session_id=session.session_id,
                                status_session_id=getattr(self, "_status_session_id", None),
                                render_mode="background_menu",
                            )
                    except Exception:
                        _LOG.debug("background menu outbox ack skipped", exc_info=True)
                self._on_accepted_activity(event)
                _LOG.info(
                    "local_activity_accepted_background_menu frame=%s id=%s name=%r type=%s qty=%s",
                    event.frame_id, event.canonical_id, event.name, event.event_type, event.quantity,
                )
        return committed_count

    def _consume(self, observation, panels, hud, *, draw=True):
        if getattr(self, "_sample_crossed_scene", False):
            self._sample_crossed_scene = False
            self._suppress_scene(draw=draw)
        if (not getattr(self, "_gameplay_active", True) or self._scene_expired()
                or (getattr(self, "gameplay_gate", None) is not None
                    and getattr(self, "_last_tool_kind", None) not in GameplaySurfaceGate.TOOL_KINDS)):
            uid_obs_idle = getattr(self, "_sampled_uid_obs", None)
            self._sampled_uid_obs = None
            self._sampled_player_name = None
            if (
                uid_obs_idle is not None
                and getattr(uid_obs_idle, "locked", False)
                and getattr(uid_obs_idle, "uid", None)
                and getattr(self, "_sample_focus_valid", True)
            ):
                override_uid = getattr(getattr(self, "settings", None), "tracking_uid_override", None)
                if not (isinstance(override_uid, str) and override_uid.strip().isdigit() and override_uid.strip().strip("0")):
                    self._apply_detected_uid(uid_obs_idle, None, observed_at=observation.captured_at)
            self._hud_metrics = None
            self._suppress_scene(draw=draw)
            if (
                not self._scene_expired()
                and getattr(self, "_sample_focus_valid", True)
                and panels
            ):
                self._consume_background_menu_panels(observation, panels)
            return
        if draw and not self._capture_target_valid():
            self._hide()
            self._reset_capture()
            return
        self._roll_status_session(utcnow())
        uid_obs = getattr(self, "_sampled_uid_obs", None)
        sampled_name = getattr(self, "_sampled_player_name", None)
        self._sampled_uid_obs = None
        self._sampled_player_name = None
        if getattr(self, "_active_uid", None) is None:
            override_uid = getattr(getattr(self, "settings", None), "tracking_uid_override", None)
            if isinstance(override_uid, str) and override_uid.strip().isdigit() and override_uid.strip().strip("0"):
                self._apply_detected_uid(
                    SimpleNamespace(uid=override_uid.strip(), locked=True, confidence=1.0),
                    None,
                    observed_at=observation.captured_at,
                )
        if uid_obs is not None:
            override_uid = getattr(getattr(self, "settings", None), "tracking_uid_override", None)
            if not (isinstance(override_uid, str) and override_uid.strip().isdigit() and override_uid.strip().strip("0")):
                self._apply_detected_uid(uid_obs, sampled_name, observed_at=observation.captured_at)
        metrics = getattr(self, "_hud_metrics", None)
        self._hud_metrics = None
        sampled_hud_lang = getattr(self, "_sampled_hud_lang", None)
        self._sampled_hud_lang = None
        if sampled_hud_lang is not None:
            det_lang, _det_hits = sampled_hud_lang
            self._apply_detected_game_language(det_lang, source="hud_top_right", rerender=draw)
        if getattr(self, "stamina_profile", None) and not self._ledger.accepts_server_time(observation.captured_at):
            return
        if not getattr(self, "_sample_focus_valid", True):
            self._ledger.invalidate_hud_continuity()
            if draw:
                self._hide()
                self._reset_capture()
            return
        if getattr(self, "_focus_cutoff", None) is not None:
            self._ledger.invalidate_hud_continuity()
        else:
            self._observe_hud_metrics(metrics)
        state = "idle" if observation.frame_id else "unavailable"
        if hud and hud.display_name:
            state = "current_fish"
        elif hud and hud.visual_quality in {"normal", "gold", "purple", "vivid"}:
            state = "shadow"
        if not panels:
            if self._ledger.observe_presence(clear=True, live=True):
                self._active_panel_key = None
                if hasattr(self, "_last_slot_commit"):
                    self._last_slot_commit.clear()
                if getattr(self, "_process_session", None) is not None:
                    self._history.clear_banner(self._process_session)
            gather_queue = getattr(self, "_gather_queue", None)
            if gather_queue is not None:
                had_stack = bool(getattr(gather_queue, "_prev_stack", ()))
                gather_queue.observe_stack((), now=self._clock())
                if not gather_queue._prev_stack:
                    if hasattr(self, "_last_slot_commit"):
                        self._last_slot_commit.clear()
                    if had_stack:
                        self._clear_burst_if_outbox_idle()
            fauna_queue = getattr(self, "_fauna_queue", None)
            if fauna_queue is not None:
                fauna_queue.observe_stack((), now=self._clock())
                if not fauna_queue._prev_stack and hasattr(self, "_last_slot_commit"):
                    self._last_slot_commit.clear()
            self._catch_retention.start_hold()
        capture_groups: list[tuple[str, list[CatchPanelFrame]]] = []
        for panel in panels:
            base_fid = panel.frame_id.split("|", 1)[0] if isinstance(panel.frame_id, str) else ""
            if capture_groups and capture_groups[-1][0] == base_fid:
                capture_groups[-1][1].append(panel)
            else:
                capture_groups.append((base_fid, [panel]))

        if len(capture_groups) >= 2:
            later_foreign: list[tuple[int, str, str, float | None]] = []
            for g_idx, (_bfid, grp) in enumerate(capture_groups):
                for p in grp:
                    if (
                        p.panel_visible
                        and p.ownership == PanelOwnership.FOREIGN_PLAYER
                        and p.anchor_name
                        and p.ocr_text
                    ):
                        later_foreign.append((
                            g_idx,
                            p.anchor_name,
                            normalize_ocr_text(p.ocr_text),
                            p.captured_monotonic,
                        ))
            if later_foreign:
                for g_idx, (_bfid, grp) in enumerate(capture_groups):
                    for p_idx, p in enumerate(grp):
                        if not (p.panel_visible and p.ownership == PanelOwnership.LOCAL_PLAYER and p.anchor_name and p.ocr_text):
                            continue
                        p_key = normalize_ocr_text(p.ocr_text)
                        for f_gidx, f_anchor, f_key, f_mono in later_foreign:
                            if f_gidx <= g_idx or f_anchor != p.anchor_name or f_key != p_key:
                                continue
                            dt_ok = (
                                p.captured_monotonic is None
                                or f_mono is None
                                or (0.0 <= float(f_mono) - float(p.captured_monotonic) <= 0.60)
                            )
                            if dt_ok:
                                grp[p_idx] = replace(
                                    p,
                                    ownership=PanelOwnership.FOREIGN_PLAYER,
                                    ownership_evidence=f"intra-batch retroactive foreign veto on {f_anchor}",
                                )
                                break
        excl_drops = getattr(getattr(self, "catch_panel_adapter", None), "_recent_excluded_plant_drops", None)
        if excl_drops:
            from .activity import is_same_banner_prefix_refinement as _is_prefix_ref
            for _bfid, grp in capture_groups:
                for p_idx, p in enumerate(grp):
                    if not (p.panel_visible and p.ownership == PanelOwnership.LOCAL_PLAYER and p.anchor_name and p.ocr_text):
                        continue
                    drop_rec = excl_drops.get(p.anchor_name)
                    if drop_rec is None:
                        continue
                    drop_text, drop_mono = drop_rec
                    dt_ok = (
                        p.captured_monotonic is None
                        or drop_mono is None
                        or (-0.10 <= float(drop_mono) - float(p.captured_monotonic) <= 0.45)
                    )
                    if dt_ok and _is_prefix_ref(p.ocr_text, drop_text):
                        grp[p_idx] = replace(
                            p,
                            panel_visible=False,
                            result_presence="absent",
                            diagnostic=f"excluded plant-stage prefix veto ({drop_text!r})",
                        )

        gather_queue = getattr(self, "_gather_queue", None)
        fauna_queue = getattr(self, "_fauna_queue", None)
        gather_burst = getattr(self, "_gather_burst", None)
        accepted_new_activity = False
        for _base_fid, group in capture_groups:
            stationary_map: dict[str, str] = {}
            slot_epochs_map: dict[str, int] = {}
            saturated_shift_slots: set[str] = set()
            group_mono: float | None = None
            for p in group:
                if p.captured_monotonic is not None:
                    group_mono = p.captured_monotonic
                if isinstance(getattr(p, "signal_evidence", None), Mapping):
                    s = p.signal_evidence.get("stationary_slots")
                    if isinstance(s, Mapping):
                        stationary_map.update(s)
                    ep = p.signal_evidence.get("slot_epochs")
                    if isinstance(ep, Mapping):
                        for k_ep, v_ep in ep.items():
                            if isinstance(k_ep, str) and isinstance(v_ep, int) and not isinstance(v_ep, bool):
                                slot_epochs_map[k_ep] = v_ep
                    sat_ep = p.signal_evidence.get("saturated_shift_epochs")
                    if isinstance(sat_ep, Mapping):
                        for k_sat, v_sat in sat_ep.items():
                            if (
                                isinstance(k_sat, str)
                                and isinstance(v_sat, int)
                                and not isinstance(v_sat, bool)
                                and slot_epochs_map.get(k_sat) == v_sat
                            ):
                                saturated_shift_slots.add(k_sat)

            recognized_gather: dict[int, ActivityEvent] = {}
            recognized_fauna: dict[int, ActivityEvent] = {}
            stack_entries: list[tuple[int, str, int | None, int | None, str | None]] = []
            fauna_stack_entries: list[tuple[int, str, int | None, int | None, str | None]] = []
            seen_row_names: set[str] = set()

            def _row_rank(name: str | None, fallback: int) -> int:
                if isinstance(name, str) and name.startswith("activity_banner_row_"):
                    suffix = name.rsplit("_", 1)[-1]
                    if suffix.isdigit():
                        return int(suffix)
                return 100 + fallback

            for idx, panel in enumerate(group):
                if (panel.panel_visible
                        and panel.ownership == "local_player"
                        and (panel.ownership_evidence or "").strip()):
                    ev = self._recognize_activity(panel)
                    if ev is not None and (ev.event_type in GATHER_EVENT_TYPES or ev.event_type == "coin_pickup"):
                        recognized_gather[idx] = ev
                        if panel.anchor_name:
                            seen_row_names.add(panel.anchor_name)
                        stack_entries.append((
                            _row_rank(panel.anchor_name, idx),
                            ev.canonical_id,
                            idx,
                            slot_epochs_map.get(panel.anchor_name or ""),
                            panel.anchor_name,
                        ))
                    elif ev is not None and ev.event_type in FAUNA_COIN_EVENT_TYPES:
                        recognized_fauna[idx] = ev
                        if panel.anchor_name:
                            seen_row_names.add(panel.anchor_name)
                        fauna_stack_entries.append((
                            _row_rank(panel.anchor_name, idx),
                            ev.canonical_id,
                            idx,
                            slot_epochs_map.get(panel.anchor_name or ""),
                            panel.anchor_name,
                        ))

            for s_anchor, s_cid in stationary_map.items():
                if s_anchor not in seen_row_names and isinstance(s_cid, str) and s_cid:
                    is_fauna_cid = any(
                        tok in s_cid for tok in (":fish:", ":insects:", ":bugs:", ":shore_creatures:", ":shore-creatures:", "fish:")
                    )
                    if is_fauna_cid:
                        fauna_stack_entries.append((
                            _row_rank(s_anchor, 99),
                            s_cid,
                            None,
                            slot_epochs_map.get(s_anchor),
                            s_anchor,
                        ))
                    elif any(tok in s_cid for tok in (
                        "wood:", "materials:", "shells:", "fruits:", "crops:", "flowers:", "weeds:", "currency:",
                        ":trees:wildgrass", ":trees:shiitake-mushroom",
                        ":trees:enoki-mushroom", ":trees:oyster-mushroom",
                    )):
                        stack_entries.append((
                            _row_rank(s_anchor, 99),
                            s_cid,
                            None,
                            slot_epochs_map.get(s_anchor),
                            s_anchor,
                        ))

            queue_now = group_mono if group_mono is not None else self._clock()
            no_local_banner = all(
                (not p.panel_visible and p.result_presence in (None, "absent"))
                or p.ownership == "foreign_player"
                for p in group
            )

            def _bind_arrivals(
                entries: list[tuple[int, str, int | None, int | None, str | None]],
                arrivals: list[tuple[int, str]],
            ) -> dict[int, str]:
                bound: dict[int, str] = {}
                for pos, occ_id in arrivals:
                    panel_idx = entries[pos][2]
                    if panel_idx is not None and panel_idx not in bound:
                        bound[panel_idx] = occ_id
                        continue
                    target_cid = entries[pos][1]
                    for _rank, cid, cand_idx, _ep, _sname in entries:
                        if cand_idx is not None and cid == target_cid and cand_idx not in bound:
                            bound[cand_idx] = occ_id
                            break
                return bound

            new_gather_by_idx: dict[int, str] = {}
            if gather_queue is not None:
                if stack_entries:
                    stack_entries.sort(key=lambda item: item[0])
                    ordered_cids = tuple(item[1] for item in stack_entries)
                    ordered_epochs = (
                        tuple(item[3] for item in stack_entries)
                        if any(item[3] is not None for item in stack_entries)
                        else None
                    )
                    ordered_slots = (
                        tuple(item[4] for item in stack_entries)
                        if any(item[4] for item in stack_entries)
                        else None
                    )
                    arrivals = gather_queue.observe_stack(
                        ordered_cids,
                        slot_epochs=ordered_epochs,
                        slot_names=ordered_slots,
                        now=queue_now,
                        saturated_shift_slots=saturated_shift_slots or None,
                    )
                    new_gather_by_idx = _bind_arrivals(stack_entries, arrivals)
                elif no_local_banner:
                    had_stack = bool(getattr(gather_queue, "_prev_stack", ()))
                    gather_queue.observe_stack((), now=queue_now)
                    if had_stack and not getattr(gather_queue, "_prev_stack", ()):
                        self._clear_burst_if_outbox_idle()

            new_fauna_by_idx: dict[int, str] = {}
            fauna_queue_had_prior = bool(fauna_queue is not None and fauna_queue._seq > 0)
            if fauna_queue is not None:
                if fauna_stack_entries:
                    fauna_stack_entries.sort(key=lambda item: item[0])
                    ordered_f_cids = tuple(item[1] for item in fauna_stack_entries)
                    ordered_f_epochs = (
                        tuple(item[3] for item in fauna_stack_entries)
                        if any(item[3] is not None for item in fauna_stack_entries)
                        else None
                    )
                    ordered_f_slots = (
                        tuple(item[4] for item in fauna_stack_entries)
                        if any(item[4] for item in fauna_stack_entries)
                        else None
                    )
                    f_arrivals = fauna_queue.observe_stack(
                        ordered_f_cids,
                        slot_epochs=ordered_f_epochs,
                        slot_names=ordered_f_slots,
                        now=queue_now,
                        saturated_shift_slots=saturated_shift_slots or None,
                    )
                    new_fauna_by_idx = _bind_arrivals(fauna_stack_entries, f_arrivals)
                elif no_local_banner:
                    fauna_queue.observe_stack((), now=queue_now)

            for idx, panel in enumerate(group):
                if not self._ledger.advance_frame(panel.frame_id, panel.captured_at, panel.captured_monotonic):
                    continue
                _LOG.debug("frame=%s roi=%s presence=%s confidence=%s owner=%s shape=%s diagnostics=%s",
                           panel.frame_id, panel.roi, panel.result_presence, panel.ocr_confidence, panel.ownership,
                           (panel.panel_visible, panel.panel_changed), panel.diagnostic)
                clear = not panel.panel_visible and panel.result_presence in (None, "absent")
                live = panel.captured_monotonic is not None or panel.result_presence is not None
                if self._ledger.observe_presence(clear=clear, live=live):
                    self._active_panel_key = None
                    if hasattr(self, "_last_slot_commit"):
                        self._last_slot_commit.clear()
                    if getattr(self, "_process_session", None) is not None:
                        self._history.clear_banner(self._process_session)
                if not panel.panel_visible:
                    self._catch_retention.start_hold()
                    continue
                if panel.ownership != "local_player" or not (panel.ownership_evidence or "").strip():
                    state = "foreign" if panel.ownership == "foreign_player" else "unknown"
                    if state == "unknown" and (
                        (isinstance(panel.ocr_text, str) and panel.ocr_text.strip())
                        or panel.result_presence in {"candidate", "uncertain"}
                    ):
                        self._enqueue_uncertain_banner(panel, reason="unknown_ownership")
                    self._catch_retention.start_hold()
                    continue

                if idx in recognized_gather and gather_queue is not None:
                    if idx not in new_gather_by_idx:
                        cand_ev = recognized_gather[idx]
                        qty_upgraded = self._ledger.upgrade_active_quantity(
                            cand_ev.canonical_id, cand_ev.quantity,
                        )
                        if qty_upgraded is not None:
                            upgraded_ev, qty_delta = qty_upgraded
                            if (getattr(self, "_history", None) is not None
                                    and getattr(self, "_process_session", None) is not None
                                    and upgraded_ev.quantity is not None):
                                try:
                                    self._history.update_event_quantity(
                                        self._process_session, upgraded_ev.frame_id, upgraded_ev.quantity,
                                    )
                                except Exception:
                                    _LOG.debug("quantity history upgrade skipped", exc_info=True)
                            pending_in_outbox = (
                                getattr(self, "_history", None) is not None
                                and getattr(self, "_process_session", None) is not None
                                and self._history.is_event_pending(self._process_session.session_id, upgraded_ev.frame_id)
                            )
                            if not (draw and pending_in_outbox):
                                self._catch_retention.record(upgraded_ev)
                                if gather_burst is not None:
                                    gather_burst.upgrade_latest_quantity(upgraded_ev.canonical_id, qty_delta)
                            self._publish_notification(notification_from_event(upgraded_ev))
                            accepted_new_activity = True
                            self._sync_detected_game_language(
                                preferred_recognizer=getattr(self, "activity_banner_recognizer", None),
                                source="banner_gather",
                            )
                        state = "result"
                        continue
                    event = replace(recognized_gather[idx], banner_id=new_gather_by_idx[idx])
                    panel_key = (normalize_ocr_text(panel.ocr_text), panel.icon_key, panel.icon_hash,
                                 normalize_ocr_text(panel.activity_action), event.banner_id)
                elif idx in recognized_fauna and fauna_queue is not None:
                    if idx not in new_fauna_by_idx:
                        cand_ev = recognized_fauna[idx]
                        upgraded = self._ledger.upgrade_active_metadata(
                            cand_ev.canonical_id,
                            tier=cand_ev.tier,
                            quality_class=cand_ev.quality_class,
                            tier_color=cand_ev.tier_color,
                            tier_field=cand_ev.tier_field,
                            tier_source_value=cand_ev.tier_source_value,
                            is_new_codex=bool(
                                cand_ev.is_new_codex
                                or (isinstance(panel.signal_evidence, Mapping)
                                    and bool(panel.signal_evidence.get("is_new_codex")))
                            ),
                        )
                        if upgraded is not None:
                            if (getattr(self, "_history", None) is not None
                                    and getattr(self, "_process_session", None) is not None):
                                try:
                                    self._history.update_event_metadata(
                                        self._process_session, upgraded.frame_id, upgraded,
                                    )
                                except Exception:
                                    _LOG.debug("metadata history upgrade skipped", exc_info=True)
                            self._catch_retention.record(upgraded)
                            self._publish_notification(notification_from_event(upgraded))
                            accepted_new_activity = True
                            self._sync_detected_game_language(
                                preferred_recognizer=getattr(self, "catch_panel_recognizer", None),
                                source="banner_fauna",
                            )
                        state = "result"
                        continue
                    restored_fence = (
                        not fauna_queue_had_prior
                        and bool(panel.banner_id)
                        and panel.banner_id in self._ledger._seen_banners
                    )
                    chosen_bid = panel.banner_id if restored_fence else new_fauna_by_idx[idx]
                    event = replace(recognized_fauna[idx], banner_id=chosen_bid)
                    panel_key = (normalize_ocr_text(panel.ocr_text), panel.icon_key, panel.icon_hash,
                                 normalize_ocr_text(panel.activity_action), event.banner_id)
                else:
                    panel_key = (normalize_ocr_text(panel.ocr_text), panel.icon_key, panel.icon_hash,
                                 normalize_ocr_text(panel.activity_action), panel.banner_id)
                    if self._ledger.active is not None and panel_key == getattr(self, "_active_panel_key", None):
                        state = "result"
                        continue
                    event = recognized_fauna.get(idx) or self._recognize_activity(panel)
                    if event is None:
                        state = "low_confidence"
                        if panel.result_presence == "uncertain":
                            unc_reason = "uncertain_presence"
                        elif not (isinstance(panel.ocr_text, str) and panel.ocr_text.strip()):
                            unc_reason = "unreadable_banner"
                        elif panel.ocr_confidence is None or panel.ocr_confidence < 0.80:
                            unc_reason = "low_confidence"
                        else:
                            unc_reason = "catalog_mismatch"
                        self._enqueue_uncertain_banner(panel, reason=unc_reason)
                        self._catch_retention.start_hold()
                        continue
                state = "result"
                slot_commits = getattr(self, "_last_slot_commit", None)
                if slot_commits is None:
                    slot_commits = {}
                    self._last_slot_commit = slot_commits
                single_visible_slot = (len(stack_entries) + len(fauna_stack_entries)) == 1
                anchor_key = panel.anchor_name if isinstance(panel.anchor_name, str) and panel.anchor_name else None
                cur_slot_epoch = slot_epochs_map.get(anchor_key) if anchor_key else None
                if single_visible_slot and anchor_key and anchor_key in slot_commits:
                    prev_ev, prev_ts, prev_ep = slot_commits[anchor_key]
                    same_epoch = (prev_ep is None or cur_slot_epoch is None or cur_slot_epoch == prev_ep)
                    if (
                        same_epoch
                        and 0.0 <= (queue_now - prev_ts) <= 0.65
                        and prev_ev.canonical_id != event.canonical_id
                        and is_same_banner_prefix_refinement(prev_ev.name, event.name)
                    ):
                        refined = self._ledger.refine_active_event(prev_ev, event)
                        if refined is not None:
                            if (getattr(self, "_history", None) is not None
                                    and getattr(self, "_process_session", None) is not None):
                                try:
                                    self._history.replace_event_identity(
                                        self._process_session, prev_ev.frame_id, refined,
                                    )
                                except Exception:
                                    _LOG.debug("prefix refinement history update skipped", exc_info=True)
                            if (prev_ev.event_type in GATHER_EVENT_TYPES
                                    and refined.event_type in FAUNA_COIN_EVENT_TYPES
                                    and gather_queue is not None):
                                gather_queue.reset()
                            slot_commits[anchor_key] = (refined, queue_now, cur_slot_epoch)
                            self._record_recent_accepted(
                                frame_id=event.frame_id,
                                captured_monotonic=float(
                                    panel.captured_monotonic if panel.captured_monotonic is not None else queue_now
                                ),
                                anchor_name=anchor_key,
                                canonical_id=refined.canonical_id,
                                slot_epoch=cur_slot_epoch,
                            )
                            self._active_panel_key = panel_key
                            pending_in_outbox = (
                                getattr(self, "_history", None) is not None
                                and getattr(self, "_process_session", None) is not None
                                and self._history.is_event_pending(self._process_session.session_id, prev_ev.frame_id)
                            )
                            if not (draw and pending_in_outbox):
                                self._catch_retention.record(refined)
                                if gather_burst is not None:
                                    gather_burst.replace_latest_event(prev_ev.canonical_id, refined)
                            self._publish_notification(notification_from_event(refined))
                            self._on_refined_activity(prev_ev, refined)
                            if idx in recognized_gather:
                                self._sync_detected_game_language(
                                    preferred_recognizer=getattr(self, "activity_banner_recognizer", None),
                                    source="banner_gather",
                                )
                            else:
                                self._sync_detected_game_language(
                                    preferred_recognizer=getattr(self, "catch_panel_recognizer", None),
                                    source="banner_fauna",
                                )
                            accepted_new_activity = True
                            _LOG.info(
                                "local_activity_prefix_refined frame=%s prev_id=%s new_id=%s prev_name=%r new_name=%r counters=%s",
                                event.frame_id, prev_ev.canonical_id, refined.canonical_id,
                                prev_ev.name, refined.name, dict(self._ledger.counts),
                            )
                            continue
                committed_record = self._ledger.commit(event, self._persist_activity)
                if committed_record is None:
                    continue
                if anchor_key:
                    slot_commits[anchor_key] = (event, queue_now, cur_slot_epoch)
                    acc_mono_val = float(panel.captured_monotonic if panel.captured_monotonic is not None else queue_now)
                    acc_slots = getattr(self, "_accepted_slot_epochs", None)
                    if acc_slots is not None:
                        acc_slots[anchor_key] = (
                            cur_slot_epoch,
                            event.canonical_id,
                            acc_mono_val,
                        )
                    self._record_recent_accepted(
                        frame_id=event.frame_id,
                        captured_monotonic=acc_mono_val,
                        anchor_name=anchor_key,
                        canonical_id=event.canonical_id,
                        slot_epoch=cur_slot_epoch,
                    )
                if idx in recognized_gather:
                    self._sync_detected_game_language(
                        preferred_recognizer=getattr(self, "activity_banner_recognizer", None),
                        source="banner_gather",
                    )
                else:
                    self._sync_detected_game_language(
                        preferred_recognizer=getattr(self, "catch_panel_recognizer", None),
                        source="banner_fauna",
                    )
                self._map_uid_from_local_event(event)
                if panel.captured_monotonic is not None:
                    _LOG.info("accepted_latency frame=%s capture_to_accept_ms=%.2f", event.frame_id,
                              (self._clock() - panel.captured_monotonic) * 1000)
                if self._ledger.server_day_key is not None:
                    self._save_hud_metrics()
                self._active_panel_key = panel_key
                if not draw:
                    self._catch_retention.record(event)
                    if gather_burst is not None:
                        gather_burst.record(event, self._clock())
                        if (getattr(self, "_history", None) is not None
                                and getattr(self, "_process_session", None) is not None):
                            self._burst_dirty_from_headless = True
                    self._activity_last_rendered_seq = max(
                        int(getattr(self, "_activity_last_rendered_seq", 0)),
                        int(committed_record.ledger_seq),
                    )
                self._publish_notification(notification_from_event(event))
                self._on_accepted_activity(event)
                accepted_new_activity = True
                if not draw:
                    now_accept = self._clock()
                    self._activity_updated_at = now_accept
                    self._last_banner_at = now_accept
                    self._activity_idle_hidden = False
                    self._activity_event_seq = int(getattr(self, "_activity_event_seq", 0)) + 1
                _LOG.debug("session_stamina=%s frame=%s", self._ledger.stamina, event.frame_id)
                catch = event.catch
                _LOG.info("local_activity frame=%s type=%s id=%s name=%r category=%s quantity=%s "
                          "confidence=%.4f owner=%s source=%s roi=%s catalog=%s time=%s counters=%s "
                          "habitat=%r tier=%s tier_color=%s tier_field=%s metadata_sources=%s stamina=%s food=%s",
                          event.frame_id, event.event_type, event.canonical_id, event.name, event.category,
                          event.quantity, event.confidence, event.ownership_evidence, event.source, event.source_roi,
                          event.catalog_status, event.occurred_at, dict(self._ledger.counts),
                          event.habitat, event.tier, event.tier_color, event.tier_field, event.metadata_source_ids,
                          catch.stamina_after if catch else None,
                          catch.food_count if catch else None)
        if not getattr(self, "_last_sample_backlog_pressure", False):
            now_retry = float(self._clock()) if callable(getattr(self, "_clock", None)) else time.monotonic()
            if self._process_deferred_banner_retries(now=now_retry, draw=draw):
                accepted_new_activity = True
        self.reconcile_status_from_ledger()
        defer_status_draw = False
        has_pending_outbox = (
            getattr(self, "_history", None) is not None
            and getattr(self, "_process_session", None) is not None
            and self._history.pending_render_count(
                self._process_session.session_id,
                status_session_id=getattr(self, "_status_session_id", None),
            ) > 0
        )
        if draw:
            if (metrics is not None and not metrics.stable and metrics.stamina_current is not None
                    and metrics.stamina_current != self._ledger.stamina.get("stamina_current")):
                self._unconfirmed_hud_frame = observation.frame_id
                defer_status_draw = True
            elif observation.frame_id and observation.frame_id == getattr(self, "_unconfirmed_hud_frame", None):
                defer_status_draw = True
            if defer_status_draw and not accepted_new_activity and not has_pending_outbox:
                return
        layout = self._layout_for(observation)
        local_clock = getattr(self, "_local_clock", None)
        if local_clock:
            local_now = local_clock.tick() or local_clock.stamp
            sampled_at = local_clock.sampled_monotonic
        else:
            local_now = os_local_time(observation.captured_at)
            sampled_at = None
        dashboard = self._activity_dashboard(local_now, sampled_at, observed_at=utcnow())
        display, held = self._catch_retention.current()
        view = OverlayViewModel.from_observation(
            observation, display.catch if display else None, catch_held=held,
            result_evidence=bool(display and display.catch),
            current_fish_target=hud.display_name if hud else None,
            current_fish_target_status=(
                "recognized" if hud and hud.display_name else
                ("catalog_unresolved" if hud and hud.observed_name else "not_observed")
            ),
            dashboard=dashboard,
        )
        view = replace(view, scene_state=state, shadow_quality=hud.visual_quality if hud else "unknown",
                       shadow_confidence=hud.visual_confidence if hud else 0,
                       hud_confidence=hud.confidence if hud else 0)
        capture = getattr(self.observer, "_capture", None)
        timing = getattr(capture, "capture_diagnostics", {})
        if state != getattr(self, "_last_state", None) or timing.get("capture_count", 0) % 10 == 0:
            current_fish = getattr(self, "current_fish_adapter", None)
            catch_panel = getattr(self, "catch_panel_adapter", None)
            model = (
                getattr(current_fish, "visual_detector", None)
                or getattr(catch_panel, "visual_detector", None)
            )
            ocr = (
                getattr(current_fish, "ocr", None)
                or getattr(catch_panel, "ocr", None)
            )
            shadow = hud.signal_evidence.get("fish_shadow", {}) if hud else {}
            banner_diag = getattr(catch_panel, "diagnostics", None)
            _LOG.info("target=%s size=%s state=%s->%s frame=%s replay=%d panel=%s hud=%s shadow=%s shadow_roi=%s score=%.4f "
                      "model_available=%s model_runs=%s ocr_runs=%s cache_hits=%s banner_diag=%s capture=%s",
                      self._target_handle(), self._last_frame_size, getattr(self, "_last_state", None), state,
                      observation.frame_id, len(panels), panels[-1].roi if panels else None,
                      hud.roi if hud else None, view.shadow_quality, shadow.get("roi"), view.shadow_confidence,
                      getattr(model, "available", False), getattr(model, "inferences", 0), getattr(ocr, "inferences", 0),
                      getattr(ocr, "cache_hits", 0), banner_diag, timing)
            self._last_state = state
        if not draw:
            self._last_view = (layout, view)
            return
        status = (
            self._render_status_model(layout, view)
            if (getattr(self, "status_settings", OverlaySettings()).visible and not defer_status_draw)
            else None
        )
        if self._scene_expired():
            self._suppress_scene(draw=True)
            return
        self._last_view = (layout, view)
        scene_stamp = getattr(self, "_sample_stamp", None)
        status_changed = (
            status is not None
            and (
                getattr(self, "_published_snapshot", None) is None
                or getattr(self, "_published_snapshot", (None, None, None))[2] != status
                or getattr(self, "_published_snapshot", (None, None, None))[0] != layout
            )
        )
        if status is not None and status_changed:
            self._draw_status(status)
            self._position_status_bar(layout)
            if self._scene_expired():
                self._suppress_scene(draw=True)
                return
        session = getattr(self, "_process_session", None)
        now_mono = self._clock() if callable(getattr(self, "_clock", None)) else time.monotonic()
        play_sec = (
            int(session.elapsed(now_mono))
            if session is not None and session.start_source in {"win32_process_creation", "first_valid_observation"}
            else None
        )
        if not defer_status_draw:
            self._last_status_tick_key = (play_sec, dashboard.get("clock"))

        drained_slots: list[ActivityRenderSlot] = []
        target_ledger_seq = int(getattr(self, "_activity_last_rendered_seq", 0))
        burst_override: GatherBurstSummary | None = None
        use_burst_override = False
        render = None
        card = None
        try:
            if self._effective_activity_enabled():
                drained_slots, target_ledger_seq = self._prepare_activity_render_from_ledger(now=now_mono)
                if drained_slots:
                    latest_slot = drained_slots[-1]
                    display = latest_slot.display_event
                    if hasattr(self, "_activity_metadata"):
                        display = self._activity_metadata(display)
                    burst_override = latest_slot.burst_summary
                    use_burst_override = True
            card_idle_hidden = self._check_activity_idle_hide() if hasattr(self, "_check_activity_idle_hide") else False
            has_live_activity_update = bool(drained_slots) or (
                int(getattr(self, "_activity_event_seq", 0)) != int(getattr(self, "_activity_consumed_seq", 0))
            )
            activity_may_show = has_live_activity_update or bool(getattr(self, "_visible", False))
            if (
                self._effective_activity_enabled()
                and display is not None
                and display.verified_local
                and activity_may_show
                and not card_idle_hidden
            ):
                render = self._build_activity_render(
                    layout, view, display,
                    burst_override=burst_override, use_burst_override=use_burst_override,
                )
            snapshot = (layout, render, status)
            if self._scene_expired():
                self._release_unacked_render_slots(drained_slots)
                self._suppress_scene(draw=True)
                return
            activity_seq_pending = (
                render is not None
                and (
                    bool(drained_slots)
                    or int(getattr(self, "_activity_event_seq", 0)) != int(getattr(self, "_activity_consumed_seq", 0))
                )
            )
            if snapshot == getattr(self, "_published_snapshot", None) and not activity_seq_pending and not status_changed:
                self._published_scene_stamp = scene_stamp
                return
            if render is not None:
                card = self._place_card(layout, render)
            elif getattr(self, "_card_available", True):
                cur_act_anim = getattr(self, "_activity_anim", None)
                if not (isinstance(cur_act_anim, dict) and cur_act_anim.get("mode") == "hide"):
                    self._hide_activity()
                    if card_idle_hidden:
                        self._activity_idle_hidden = True
            if self._scene_expired():
                self._release_unacked_render_slots(drained_slots)
                self._suppress_scene(draw=True)
                return
            if not defer_status_draw:
                self._published_snapshot = snapshot
                self._published_scene_stamp = scene_stamp
            elif render is not None and (accepted_new_activity or drained_slots):
                self._published_snapshot = (layout, render, None)
                self._published_scene_stamp = scene_stamp
            if render is not None:
                self._activity_consumed_seq = int(getattr(self, "_activity_event_seq", 0))
            self._show()
            if drained_slots and render is not None:
                self._ack_activity_render_slots(drained_slots)
                self._activity_last_rendered_seq = max(
                    int(getattr(self, "_activity_last_rendered_seq", 0)),
                    int(target_ledger_seq),
                )
        except Exception:
            self._release_unacked_render_slots(drained_slots)
            _LOG.exception("activity_overlay_render_isolated_error (ledger/status/orders preserved)")
            if status is not None and not defer_status_draw:
                self._published_snapshot = (layout, None, status)
                self._published_scene_stamp = scene_stamp
                try:
                    self._show()
                except Exception:
                    pass
        actual = (card,
                  getattr(self, "_status_rect", None) if getattr(self, "_status_visible", False) else None,
                  layout.status_dock_tier)
        if sys.platform == "win32" and actual != getattr(self, "_logged_layout", None) and self._target_handle():
            _LOG.info("layout target=0x%X scale=%.3f tier=%s panel=%s bar=%s reserved_overlap=%s/%s",
                      self._target_handle(), layout.scale, layout.status_dock_tier,
                      actual[0], actual[1], *(bool(rect and any(rect.intersects(region) for region in layout.reserved.values()))
                                              for rect in actual[:2]))
            self._logged_layout = actual

    def _poll_fast_dock_tier(self) -> bool:
        """Apply fresh zero-OCR WGC pixel dock-tier updates without waiting for slow OCR."""
        if not getattr(self, "_gameplay_active", True) or not getattr(self, "_status_visible", False):
            return False
        capture = getattr(getattr(self, "observer", None), "_capture", None)
        latest = getattr(capture, "latest_dock_tier", None)
        tracker = getattr(self, "_status_dock_tier_tracker", None)
        new_tier = getattr(self, "_status_dock_tier", STATUS_DOCK_DEFAULT)
        if isinstance(latest, tuple) and len(latest) == 2:
            raw_tier, stamp = latest
            if raw_tier in STATUS_DOCK_TIERS and isinstance(stamp, (int, float)):
                last_stamp = getattr(self, "_last_fast_dock_monotonic", None)
                if last_stamp is None or stamp > last_stamp:
                    self._last_fast_dock_monotonic = float(stamp)
                    new_tier = tracker.observe(raw_tier, timestamp=float(stamp)) if tracker is not None else raw_tier
        prev_tier = getattr(self, "_status_dock_tier", STATUS_DOCK_DEFAULT)
        last_view = getattr(self, "_last_view", None)
        applied_tier = (
            getattr(last_view[0], "status_dock_tier", prev_tier)
            if (last_view is not None and last_view[0] is not None)
            else prev_tier
        )
        if new_tier == prev_tier and new_tier == applied_tier:
            return False
        self._status_dock_tier = new_tier
        self._farm_toolbar_visible = new_tier == STATUS_DOCK_ABOVE_FARM
        if not self._farm_toolbar_visible and getattr(getattr(self, "_hud_metrics", None), "farm", None) is not None:
            self._hud_metrics = None
        last_view = getattr(self, "_last_view", None)
        if last_view is not None:
            old_layout, view = last_view
            if hasattr(self, "_layout_for") and getattr(self, "_last_frame_size", None):
                new_layout = self._layout_for(
                    FishingObservation(
                        utcnow(),
                        ObserverStatus.WAITING,
                        frame_width=old_layout.screen_width,
                        frame_height=old_layout.screen_height,
                    )
                )
            else:
                new_layout = OverlayLayout.fit_window(
                    Rect(*old_layout.origin, old_layout.screen_width, old_layout.screen_height),
                    None,
                    96,
                    getattr(self, "settings", OverlaySettings()),
                    getattr(self, "status_settings", default_status_bar_settings()),
                    status_dock_tier=new_tier,
                    scene_rect=old_layout.scene_rect,
                )
            self._last_view = (new_layout, view)
            farm_mode_toggled = (new_tier == STATUS_DOCK_ABOVE_FARM) != (prev_tier == STATUS_DOCK_ABOVE_FARM)
            need_redraw = (
                farm_mode_toggled
                or new_layout.scale != old_layout.scale
                or (
                    new_layout.status_bar is not None
                    and old_layout.status_bar is not None
                    and new_layout.status_bar.width != old_layout.status_bar.width
                )
            )
            if need_redraw and hasattr(self, "_draw_status"):
                self._draw_status(self._render_status_model(new_layout, view))
            self._position_status_bar(new_layout)
            if hasattr(self, "_sync_farm_timer_dock"):
                self._sync_farm_timer_dock(new_layout)
            if hasattr(self, "_sync_status_watermark"):
                self._sync_status_watermark(new_layout)
            if farm_mode_toggled:
                if new_tier == STATUS_DOCK_ABOVE_FARM:
                    if getattr(self, "_visible", False):
                        self._hide_activity()
                elif getattr(self, "_card_available", False) and self._effective_activity_enabled():
                    self._position(new_layout)
                    self._show()
            if hasattr(self, "_sync_orders_overlay"):
                self._sync_orders_overlay(new_layout)
            if hasattr(self, "_sync_checklist_overlay"):
                self._sync_checklist_overlay(new_layout)
            if sys.platform == "win32" and hasattr(self, "_target_handle") and self._target_handle():
                actual = (
                    None,
                    getattr(self, "_status_rect", None) if getattr(self, "_status_visible", False) else None,
                    new_layout.status_dock_tier,
                )
                if actual != getattr(self, "_logged_layout", None):
                    _LOG.info(
                        "layout target=0x%X scale=%.3f tier=%s panel=%s bar=%s reserved_overlap=%s/%s",
                        self._target_handle(), new_layout.scale, new_layout.status_dock_tier,
                        actual[0], actual[1], False,
                        bool(actual[1] and any(actual[1].intersects(region) for region in new_layout.reserved.values())),
                    )
                    self._logged_layout = actual
        return True

    def _poll_fast_stamina(self) -> bool:
        """Consume confirmed <0.6ms HsvStaminaOcr samples directly from WGC without waiting for banner OCR."""
        if (not getattr(self, "_gameplay_active", True) or self._scene_expired()
                or getattr(self, "_focus_cutoff", None) is not None
                or getattr(self, "_discard", False)):
            return False
        capture = getattr(getattr(self, "observer", None), "_capture", None)
        drain = getattr(capture, "drain_fast_stamina", None)
        if not callable(drain):
            return False
        samples = drain()
        if not samples:
            return False
        if not self._capture_target_valid():
            return False
        ledger = getattr(self, "_ledger", None)
        if ledger is None:
            return False
        before = dict(ledger.stamina)
        for snap in samples:
            if getattr(self, "stamina_profile", None) and not ledger.accepts_server_time(snap.captured_at):
                continue
            self._observe_hud_metrics(snap)
        return ledger.stamina != before

    def _cancel_status_clock_timer(self) -> None:
        after_id = getattr(self, "_status_clock_after_id", None)
        self._status_clock_after_id = None
        if after_id is not None and hasattr(self, "root"):
            try:
                self.root.after_cancel(after_id)
            except Exception:
                pass

    def _schedule_status_clock_timer(self) -> None:
        if getattr(self, "_stopped", False) or not hasattr(self, "root"):
            return
        self._cancel_status_clock_timer()
        try:
            self._status_clock_after_id = self.root.after(
                self._STATUS_CLOCK_TICK_MS, self._on_status_clock_timer,
            )
        except Exception:
            self._status_clock_after_id = None

    def _on_status_clock_timer(self) -> None:
        self._status_clock_after_id = None
        if getattr(self, "_stopped", False):
            return
        try:
            self._tick_status()
        except sqlite3.Error:
            _LOG.debug("status clock tick deferred on history lock", exc_info=True)
        except Exception:
            _LOG.debug("status clock tick error", exc_info=True)
        self._schedule_status_clock_timer()

    _PLAYTIME_HEARTBEAT_INTERVAL_S = 45.0

    def _maybe_heartbeat_playtime(self, now_mono: float) -> bool:
        """Persist elapsed PlayTime to SQLite every 45s without closing the open session."""
        session = getattr(self, "_process_session", None)
        history = getattr(self, "_history", None)
        if session is None or history is None:
            return False
        hb_fn = getattr(history, "heartbeat", None)
        if not callable(hb_fn):
            return False
        last_hb = getattr(self, "_last_playtime_heartbeat_mono", None)
        if last_hb is not None and (now_mono - float(last_hb)) < self._PLAYTIME_HEARTBEAT_INTERVAL_S:
            return False
        try:
            hb_fn(session, now_mono)
            self._last_playtime_heartbeat_mono = now_mono
            return True
        except sqlite3.Error:
            _LOG.debug("playtime heartbeat deferred on history lock", exc_info=True)
            return False

    def _hide_native_hwnds_win32_only(self) -> None:
        """Hide all native overlay HWNDs via pure Win32 ShowWindow without touching Tcl/Tk.

        Safe to invoke inside Win32 ``WINEVENTPROC`` / ``WndProc`` callbacks while
        ``_tkinter`` is inside ``Tcl_DoOneEvent`` with the GIL released.
        """
        if sys.platform != "win32":
            return
        try:
            user32 = _private_win32_dll("user32")
            user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
            user32.ShowWindow.restype = wintypes.BOOL
            for attr in ("_native_hwnd", "_status_native_hwnd", "_farm_timer_native_hwnd", "_farm_timer_hint_native_hwnd", "_watermark_native_hwnd", "_uid_mask_native_hwnd", "_orders_native_hwnd", "_checklist_native_hwnd"):
                hwnd = getattr(self, attr, None)
                if isinstance(hwnd, int) and hwnd > 0:
                    user32.ShowWindow(wintypes.HWND(hwnd), 0)
        except Exception:
            pass

    def _sync_farm_timer_alt_state(self, user32=None) -> bool | None:
        """Keep the side dock click-through while Alt is up and interactive only while Alt is held.

        Immediately collapses any open Speed/Goal submenu the instant Alt is released.
        """
        if (
            sys.platform != "win32"
            or not getattr(self, "_farm_timer_visible", False)
            or not isinstance(getattr(self, "_farm_timer_native_hwnd", None), int)
            or self._farm_timer_native_hwnd <= 0
        ):
            return None
        want_ct = not self._is_hud_alt_active(user32)
        prev_ct = getattr(self, "_farm_timer_alt_clickthrough_state", None)
        if prev_ct != want_ct:
            _set_farm_timer_clickthrough(self._farm_timer_native_hwnd, clickthrough=want_ct, user32=user32)
            self._farm_timer_alt_clickthrough_state = want_ct
            _LOG.info("farm_timer_dock clickthrough=%s", want_ct)
            if want_ct and (getattr(self, "_speed_menu_open", False) or getattr(self, "_goal_menu_open", False)):
                self._speed_menu_open = False
                self._goal_menu_open = False
                self._cancel_farm_timer_menu_auto_collapse()
                self._sync_farm_timer_dock()
        return want_ct

    def _pump_win32_callbacks(self) -> None:
        """Drain deferred Win32 hook/WndProc events from clean Tk mainloop context."""
        self._win32_pump_after_id = None
        if getattr(self, "_stopped", False):
            return
        verify_deadline = getattr(self, "_pending_fg_verify_deadline", None)
        if verify_deadline is not None:
            now_v = self._clock()
            validator = getattr(self, "target_validator", None)
            validated = getattr(self, "_validated_target", None)
            if validator is None or validated is None:
                self._pending_fg_verify_deadline = None
                self._pending_fg_verify_hwnd = None
            else:
                live_ok = validator.validate()
                if live_ok == validated:
                    self._pending_fg_verify_deadline = None
                    self._pending_fg_verify_hwnd = None
                    self._transient_focus_blip_since = None
                elif now_v >= float(verify_deadline) or not self._is_transient_focus_blip(validated):
                    self._pending_fg_verify_deadline = None
                    v_hwnd = int(getattr(self, "_pending_fg_verify_hwnd", 0) or 0)
                    self._pending_fg_verify_hwnd = None
                    if not (not self._streamer_mode_active() and _win32_hwnd_is_screen_capture_tool()):
                        if getattr(self, "_focus_cutoff", None) is None:
                            self._focus_cutoff = now_v
                        self._discard = True
                        if (getattr(self, "_visible", False)
                                or getattr(self, "_status_visible", False)
                                or getattr(self, "_uid_mask_visible", False)
                                or getattr(self, "_orders_visible", False)
                                or getattr(self, "_checklist_visible", False)):
                            self._hide()
                            _LOG.info("hidden after transient focus verify: foreground=0x%X", v_hwnd)
        if getattr(self, "_pending_fg_hide", False):
            self._pending_fg_hide = False
            validator_h = getattr(self, "target_validator", None)
            validated_h = getattr(self, "_validated_target", None)
            if validator_h is not None and validated_h is not None and validator_h.validate() == validated_h:
                self._focus_cutoff = None
                self._discard = False
                self._on_foreground_return()
            else:
                self._hide()
        if getattr(self, "_pending_fg_return", False):
            self._pending_fg_return = False
            self._on_foreground_return()
        if getattr(self, "_pending_display_change", False):
            self._pending_display_change = False
            self._handle_display_change()
        if getattr(self, "_pending_status_wake", False):
            self._pending_status_wake = False
            self._wake_status_idle()
        clicks = getattr(self, "_pending_farm_clicks", None)
        if isinstance(clicks, list) and clicks:
            batch = list(clicks)
            clicks.clear()
            for cx, cy in batch:
                self._handle_farm_timer_client_click(cx, cy)
        self._process_orders_events()
        self._sync_orders_alt_state()
        self._poll_alt_lbutton_fallback()
        self._sync_farm_timer_alt_state()
        self._poll_fast_dock_tier()
        self._ensure_overlays_topmost(force=False)
        root = getattr(self, "root", None)
        if not getattr(self, "_stopped", False) and root is not None and hasattr(root, "after"):
            try:
                self._win32_pump_after_id = root.after(12, self._pump_win32_callbacks)
            except Exception:
                self._win32_pump_after_id = None

    _TRANSIENT_FOCUS_GRACE_SECONDS = 0.18
    _TOPMOST_CHECK_INTERVAL_S = 1.5

    def _is_transient_focus_blip(self, expected_target, fg_hwnd: int | None = None) -> bool:
        if expected_target is None:
            return False
        validator = getattr(self, "target_validator", None)
        provider = getattr(validator, "provider", None) if validator is not None else None
        user32 = getattr(provider, "user32", None) if provider is not None else None
        if user32 is None:
            return False
        from .live import is_transient_non_app_foreground

        live_fg = fg_hwnd
        if live_fg is None:
            fg_fn = getattr(provider, "foreground_hwnd", None)
            if callable(fg_fn):
                try:
                    live_fg = fg_fn()
                except Exception:
                    live_fg = None
            elif callable(getattr(user32, "GetForegroundWindow", None)):
                try:
                    raw = user32.GetForegroundWindow()
                    live_fg = int(raw) if raw else 0
                except Exception:
                    live_fg = 0
        return bool(is_transient_non_app_foreground(user32, live_fg, expected_target.hwnd))

    def _ensure_overlays_topmost(self, *, force: bool = False) -> int:
        if sys.platform != "win32" or getattr(self, "_stopped", False):
            return 0
        now_m = self._clock()
        last_chk = float(getattr(self, "_last_topmost_check_mono", -999.0))
        if not force and (now_m - last_chk) < self._TOPMOST_CHECK_INTERVAL_S:
            return 0
        self._last_topmost_check_mono = now_m
        target = getattr(self, "_validated_target", None)
        target_hwnd = int(target.hwnd) if (target is not None and getattr(target, "hwnd", None)) else 0
        visible_hwnds: list[int] = []
        pairs = (
            ("_status_visible", "_status_native_hwnd"),
            ("_orders_visible", "_orders_native_hwnd"),
            ("_checklist_visible", "_checklist_native_hwnd"),
            ("_visible", "_native_hwnd"),
            ("_farm_timer_visible", "_farm_timer_native_hwnd"),
            ("_watermark_visible", "_watermark_native_hwnd"),
            ("_uid_mask_visible", "_uid_mask_native_hwnd"),
        )
        for vis_attr, hwnd_attr in pairs:
            if not getattr(self, vis_attr, False):
                continue
            h = getattr(self, hwnd_attr, None)
            if isinstance(h, int) and h > 0:
                visible_hwnds.append(h)
        if not visible_hwnds:
            return 0
        try:
            u32 = _private_win32_dll("user32")
            u32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
            u32.GetWindowLongW.restype = wintypes.LONG
            u32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
            u32.GetWindow.restype = wintypes.HWND
            u32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
            u32.SetWindowPos.restype = wintypes.BOOL
        except Exception:
            return 0
        reasserted = 0
        flags = 0x0001 | 0x0002 | 0x0010 | 0x0200
        for hwnd in visible_hwnds:
            try:
                ex = int(u32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE))
                needs_top = not bool(ex & _EX_TOPMOST)
                if not needs_top and target_hwnd > 0:
                    cur = hwnd
                    for _ in range(16):
                        prev_h = u32.GetWindow(wintypes.HWND(cur), 3)
                        prev_int = int(prev_h) if prev_h else 0
                        if not prev_int or prev_int == cur:
                            break
                        if prev_int == target_hwnd:
                            needs_top = True
                            break
                        cur = prev_int
                if needs_top:
                    u32.SetWindowPos(wintypes.HWND(hwnd), wintypes.HWND(-1), 0, 0, 0, 0, flags)
                    reasserted += 1
            except Exception:
                continue
        return reasserted

    def _on_foreground_event(self, fg_hwnd: int) -> None:
        """React to Win32 ``EVENT_SYSTEM_FOREGROUND`` in <5ms for instant Alt-Tab hide/show."""
        if getattr(self, "_stopped", False):
            return
        validator = getattr(self, "target_validator", None)
        if validator is None:
            return
        validated = getattr(self, "_validated_target", None)
        provider = getattr(validator, "provider", None)
        owns_fn = getattr(provider, "owns_foreground", None)
        user32 = getattr(provider, "user32", None)
        root = getattr(self, "root", None)
        real_tk = is_tk_widget(root)

        def _is_target_fg(candidate_hwnd: int | None, target_hwnd: int | None) -> bool:
            if not target_hwnd or not candidate_hwnd:
                return False
            if callable(owns_fn):
                try:
                    return bool(owns_fn(candidate_hwnd, target_hwnd))
                except Exception:
                    return int(candidate_hwnd) == int(target_hwnd)
            return int(candidate_hwnd) == int(target_hwnd)

        if validated is not None and not _is_target_fg(fg_hwnd, validated.hwnd):
            if not self._streamer_mode_active() and _win32_hwnd_is_screen_capture_tool(fg_hwnd):
                return
            if user32 is not None:
                from .live import is_transient_non_app_foreground, win32_window_class_name

                live_fg = 0
                try:
                    raw_fg = user32.GetForegroundWindow()
                    live_fg = int(raw_fg) if raw_fg else 0
                except Exception:
                    live_fg = 0
                if live_fg and _is_target_fg(live_fg, validated.hwnd):
                    self._pending_fg_verify_deadline = None
                    self._pending_fg_verify_hwnd = None
                    return
                if (
                    is_transient_non_app_foreground(user32, fg_hwnd, validated.hwnd)
                    or is_transient_non_app_foreground(user32, live_fg, validated.hwnd)
                ):
                    if getattr(self, "_pending_fg_verify_deadline", None) is None:
                        self._pending_fg_verify_deadline = self._clock() + self._TRANSIENT_FOCUS_GRACE_SECONDS
                        self._pending_fg_verify_hwnd = int(fg_hwnd)
                    return
                cls_label = win32_window_class_name(user32, fg_hwnd) or "unknown"
            else:
                cls_label = "mock"
            if getattr(self, "_focus_cutoff", None) is None:
                self._focus_cutoff = self._clock()
            self._discard = True
            self._pending_fg_verify_deadline = None
            self._pending_fg_verify_hwnd = None
            if (getattr(self, "_visible", False)
                    or getattr(self, "_status_visible", False)
                    or getattr(self, "_uid_mask_visible", False)
                    or getattr(self, "_orders_visible", False)
                    or getattr(self, "_checklist_visible", False)):
                if real_tk:
                    self._hide_native_hwnds_win32_only()
                    self._pending_fg_hide = True
                    self._pending_fg_return = False
                else:
                    self._hide()
                _LOG.info("hidden immediately via WinEventHook: foreground=0x%X class=%s", int(fg_hwnd), cls_label)
            return

        if validated is not None and _is_target_fg(fg_hwnd, validated.hwnd):
            self._pending_fg_verify_deadline = None
            self._pending_fg_verify_hwnd = None
            self._transient_focus_blip_since = None

        if not (getattr(self, "_visible", False) or getattr(self, "_status_visible", False)):
            target_now = validator.validate()
            if target_now is not None and _is_target_fg(fg_hwnd, target_now.hwnd):
                self._next_poll = 0.0
                if real_tk:
                    self._pending_fg_hide = False
                    self._pending_fg_return = True
                elif not getattr(self, "_fg_wake_scheduled", False) and root is not None:
                    self._fg_wake_scheduled = True
                    try:
                        root.after(0, self._on_foreground_return)
                    except Exception:
                        self._fg_wake_scheduled = False

    def _on_foreground_return(self) -> None:
        self._fg_wake_scheduled = False
        if not getattr(self, "_stopped", False):
            self._ensure_overlays_topmost(force=True)
            self.refresh()

    def _on_display_change(self) -> None:
        """React to OS WM_DISPLAYCHANGE / WM_DPICHANGED without re-entering Tcl/Tk."""
        if getattr(self, "_stopped", False):
            return
        if getattr(self, "_display_change_scheduled", False):
            return
        self._display_change_scheduled = True
        root = getattr(self, "root", None)
        if is_tk_widget(root):
            self._pending_display_change = True
            return
        if root is not None and hasattr(root, "after"):
            try:
                root.after(0, self._handle_display_change)
                return
            except Exception:
                pass
        self._handle_display_change()

    def _handle_display_change(self) -> None:
        self._display_change_scheduled = False
        if getattr(self, "_stopped", False):
            return
        self._last_display_metrics = None
        self._status_draw_key = None
        self._activity_draw_key = None
        self._tick_status(force_bounds=True)

    def _tick_status(self, *, force_bounds: bool = False) -> None:
        rotated = self._roll_status_session(utcnow())
        if rotated:
            if hasattr(self, "status_root"):
                self._withdraw(self.status_root, getattr(self, "_status_native_hwnd", None))
                self._status_visible = False
            self._last_status_tick_key = None
            return
        self._maybe_heartbeat_playtime(self._clock())
        if (not getattr(self, "_gameplay_active", True) or self._scene_expired()
                or getattr(self, "_focus_cutoff", None) is not None
                or getattr(self, "_discard", False)):
            return
        self._poll_fast_dock_tier()
        self._ensure_overlays_topmost(force=False)
        if (
            sys.platform == "win32"
            and getattr(self, "_status_visible", False)
            and getattr(self, "_status_idle_collapsed", False)
        ):
            status_cfg_alt = getattr(self, "status_settings", None)
            if status_cfg_alt is not None and (
                getattr(status_cfg_alt, "show_farm_rate_on_status", False)
                or getattr(status_cfg_alt, "show_farm_goal_button", False)
            ):
                try:
                    if self._is_hud_alt_active(_private_win32_dll("user32")):
                        self._wake_status_idle()
                except Exception:
                    pass
        stamina_changed = self._poll_fast_stamina()
        status_reconciled = self.reconcile_status_from_ledger()
        last = getattr(self, "_last_view", None)
        if last is not None:
            self.drain_pending_render_queue(layout=last[0], now=self._clock())
        if (not getattr(self, "_status_visible", False) or last is None or last[1] is None
                or not getattr(self, "status_settings", OverlaySettings()).visible):
            return
        local_clock = getattr(self, "_local_clock", None)
        clock_stamp = local_clock.tick() if local_clock is not None else None
        now_mono = self._clock()
        session = getattr(self, "_process_session", None)
        play_sec = (
            int(session.elapsed(now_mono))
            if session is not None and session.start_source in {"win32_process_creation", "first_valid_observation"}
            else None
        )
        prev_key = getattr(self, "_last_status_tick_key", None)
        playtime_rolled = play_sec is not None and (prev_key is None or prev_key[0] != play_sec)
        layout, _ = last
        handle = self._target_handle() if hasattr(self, "_target_handle") else None
        live_bounds = window_client_bounds(handle) if handle else None
        live_display = window_display_metrics(handle) if live_bounds is not None else None
        prev_display = getattr(self, "_last_display_metrics", None)
        display_changed = bool(
            live_display is not None and prev_display is not None and live_display != prev_display
        )
        bounds_changed = bool(
            live_bounds is not None
            and (
                force_bounds
                or (live_bounds[0], live_bounds[1]) != layout.origin
                or live_bounds[2] != layout.screen_width
                or live_bounds[3] != layout.screen_height
                or display_changed
            )
        )
        ft_controller = getattr(self, "_farm_timer_controller", None)
        ft_ticked = bool(
            ft_controller is not None
            and ft_controller.active_category is not None
            and getattr(self, "_farm_timer_visible", False)
            and int(ft_controller.elapsed(now_mono)) != getattr(self, "_farm_timer_last_tick_sec", None)
        )
        if hasattr(self, "_check_activity_idle_hide"):
            self._check_activity_idle_hide(now=now_mono)
        prev_r2_hidden = bool(getattr(self, "_row2_auto_hidden", False))
        self._effective_show_row2(
            getattr(self, "status_settings", None),
            fauna_counts=self._view_all_counts(last[1]),
            now_mono=now_mono,
        )
        r2_hidden_flipped = bool(getattr(self, "_row2_auto_hidden", False)) != prev_r2_hidden
        prev_r3_hidden = bool(getattr(self, "_row3_auto_hidden", False))
        self._effective_show_gather_row(
            getattr(self, "status_settings", None),
            gather_counts=self._view_gather_counts(last[1]),
            now_mono=now_mono,
        )
        r3_hidden_flipped = bool(getattr(self, "_row3_auto_hidden", False)) != prev_r3_hidden
        prev_idle_collapsed = bool(getattr(self, "_status_idle_collapsed", False))
        self._effective_status_idle_collapsed(
            getattr(self, "status_settings", None),
            counts=self._view_all_counts(last[1]),
            now_mono=now_mono,
        )
        idle_collapsed_flipped = bool(getattr(self, "_status_idle_collapsed", False)) != prev_idle_collapsed
        if clock_stamp is None and not playtime_rolled and not stamina_changed and not status_reconciled and not bounds_changed and not r2_hidden_flipped and not r3_hidden_flipped and not idle_collapsed_flipped:
            if ft_ticked:
                self._sync_farm_timer_dock(layout, now=now_mono)
            orders_ctrl = getattr(self, "_orders_controller", None)
            orders_mgr = getattr(self, "_order_manager", None)
            status_cfg_ord = getattr(self, "status_settings", None)
            orders_has_idle = effective_orders_auto_hide_seconds(status_cfg_ord) > 0
            if (
                orders_ctrl is not None
                and orders_mgr is not None
                and (
                    orders_has_idle
                    or (
                        orders_ctrl.alt_hover
                        and getattr(self, "_orders_visible", False)
                        and orders_mgr.active_order is not None
                        and int(orders_mgr.current_elapsed_seconds()) != getattr(self, "_orders_last_tick_sec", None)
                    )
                )
            ):
                self._sync_orders_overlay(layout, now=now_mono)
            chk_store_idle = getattr(self, "_checklist_store", None)
            chk_needs_sync = (
                not getattr(self, "_checklist_sync_initialized", False)
                or getattr(self, "_checklist_reveal_started_mono", None) is not None
                or getattr(self, "_checklist_has_fading_items", False)
                or effective_checklist_auto_hide_seconds(status_cfg_ord) > 0
                or getattr(self, "_checklist_alt_hover", False)
                or getattr(self, "_checklist_dragging", False)
            )
            if not chk_needs_sync and chk_store_idle is not None:
                rev_now = chk_store_idle.revision_signature() if hasattr(chk_store_idle, "revision_signature") else None
                if rev_now is None or rev_now != getattr(self, "_checklist_items_cache_rev", None):
                    chk_needs_sync = True
                else:
                    reg_now = self._active_checklist_server_region()
                    utc_idle = utcnow()
                    if (
                        current_daily_period_key(reg_now, utc_idle) != getattr(self, "_checklist_last_period_key", None)
                        or seconds_until_daily_reset(reg_now, utc_idle) <= 305
                    ):
                        chk_needs_sync = True
            if chk_needs_sync:
                self._sync_checklist_overlay(layout, now=now_mono)
            return
        stamp = (
            clock_stamp
            or (local_clock.tick(force=True) if local_clock is not None else os_local_time(utcnow()))
        )
        sampled_mono = now_mono if (playtime_rolled or local_clock is None) else local_clock.sampled_monotonic
        if bounds_changed and live_bounds is not None:
            layout = self._layout_for(
                FishingObservation(stamp, ObserverStatus.WAITING, frame_width=live_bounds[2], frame_height=live_bounds[3])
            )
            self._published_snapshot = None
        dashboard = self._activity_dashboard(stamp, sampled_mono, observed_at=utcnow())
        view = OverlayViewModel.from_observation(
            FishingObservation(stamp, ObserverStatus.WAITING), dashboard=dashboard,
        )
        self._last_view = (layout, view)
        self._last_status_tick_key = (play_sec, dashboard.get("clock"))
        self._draw_status(self._render_status_model(layout, view))
        self._position_status_bar(layout)
        self._sync_farm_timer_dock(layout, now=now_mono)
        self._sync_status_watermark(layout)
        self._sync_uid_mask(layout)
        self._sync_orders_overlay(layout, now=now_mono)
        self._sync_checklist_overlay(layout, now=now_mono)
        card = None
        if (bounds_changed
                and getattr(self, "_visible", False)
                and not getattr(self, "_activity_idle_hidden", False)
                and getattr(self, "settings", OverlaySettings()).visible):
            display, _held = self._catch_retention.current() if hasattr(self, "_catch_retention") else (None, False)
            if display is not None and display.verified_local:
                database = getattr(getattr(self, "catch_panel_recognizer", None), "database", None)
                visual = getattr(self, "_event_visual", (None, None))[1]
                active_burst = (
                    getattr(self, "_gather_burst", None).current(display.canonical_id)
                    if getattr(self, "_gather_burst", None) is not None
                    else None
                )
                active_lang = self._active_app_language()
                act_render = ActivityPanelRenderer(layout).render(
                    view, display, visual, burst=active_burst, locale=active_lang, database=database,
                )
                card = self._place_card(layout, act_render)
        if bounds_changed and sys.platform == "win32" and handle:
            actual = (
                card,
                getattr(self, "_status_rect", None) if getattr(self, "_status_visible", False) else None,
                layout.status_dock_tier,
            )
            if actual != getattr(self, "_logged_layout", None):
                _LOG.info(
                    "layout target=0x%X scale=%.3f tier=%s panel=%s bar=%s reserved_overlap=%s/%s",
                    handle, layout.scale, layout.status_dock_tier,
                    actual[0], actual[1],
                    *(bool(rect and any(rect.intersects(region) for region in layout.reserved.values()))
                      for rect in actual[:2]),
                )
                self._logged_layout = actual

    def refresh(self) -> None:
        if self._stopped:
            return
        pending = getattr(self, "_pending", None)
        executor = getattr(self, "_executor", None)
        if pending and executor is not None and not pending.done():
            expired = self._scene_expired()
            published_stamp = getattr(self, "_published_scene_stamp", None)
            if expired or (published_stamp is not None and self._scene_blocked_since(published_stamp)):
                self._suppress_scene(draw=True)
            live = self.target_validator.validate() if self.target_validator else None
            if self.target_validator and live != self._validated_target:
                transient_blip = (
                    live is None
                    and self._validated_target is not None
                    and self._is_transient_focus_blip(self._validated_target)
                )
                if transient_blip:
                    now_blip = self._clock()
                    if getattr(self, "_transient_focus_blip_since", None) is None:
                        self._transient_focus_blip_since = now_blip
                    blip_elapsed = now_blip - float(self._transient_focus_blip_since)
                else:
                    self._transient_focus_blip_since = None
                    blip_elapsed = self._TRANSIENT_FOCUS_GRACE_SECONDS + 1.0
                if blip_elapsed >= self._TRANSIENT_FOCUS_GRACE_SECONDS:
                    if getattr(self, "_focus_cutoff", None) is None:
                        self._focus_cutoff = self._clock()
                    self._discard = True
                    snipping_active = (
                        not self._streamer_mode_active()
                        and _win32_hwnd_is_screen_capture_tool()
                    )
                    if not snipping_active and (
                            self._visible or self._status_visible
                            or getattr(self, "_uid_mask_visible", False)
                            or getattr(self, "_orders_visible", False)
                            or getattr(self, "_checklist_visible", False)):
                        self._hide()
                        _LOG.info("hidden during sample: target lost")
            elif self.target_validator and live == self._validated_target:
                self._transient_focus_blip_since = None
            if not getattr(self, "_gameplay_active", True) and not expired:
                self._suppress_scene(draw=True)
            self._schedule_refresh()
            return
        if hasattr(self, "_check_activity_idle_hide"):
            self._check_activity_idle_hide()
        try:
            self._tick_status()
        except sqlite3.Error:
            _LOG.exception("status session unavailable, retrying before capture")
            self._hide()
            self._schedule_refresh()
            return
        self._reload_settings()
        expired = self._scene_expired()
        published_stamp = getattr(self, "_published_scene_stamp", None)
        if expired or (published_stamp is not None and self._scene_blocked_since(published_stamp)):
            self._suppress_scene(draw=True)
        enabled = (getattr(self, "settings", OverlaySettings()).visible or
                   getattr(self, "status_settings", OverlaySettings()).visible or
                   bool(getattr(getattr(self, "status_settings", OverlaySettings()), "show_orders_overlay", True)))
        if pending:
            live = self.target_validator.validate() if self.target_validator else None
            if self.target_validator and live != self._validated_target:
                transient_blip = (
                    live is None
                    and self._validated_target is not None
                    and self._is_transient_focus_blip(self._validated_target)
                )
                if transient_blip:
                    now_blip = self._clock()
                    if getattr(self, "_transient_focus_blip_since", None) is None:
                        self._transient_focus_blip_since = now_blip
                    blip_elapsed = now_blip - float(self._transient_focus_blip_since)
                else:
                    self._transient_focus_blip_since = None
                    blip_elapsed = self._TRANSIENT_FOCUS_GRACE_SECONDS + 1.0
                if blip_elapsed >= self._TRANSIENT_FOCUS_GRACE_SECONDS:
                    if getattr(self, "_focus_cutoff", None) is None:
                        self._focus_cutoff = self._clock()
                    self._discard = True
                    snipping_active = (
                        not self._streamer_mode_active()
                        and _win32_hwnd_is_screen_capture_tool()
                    )
                    if not snipping_active and (
                            self._visible or self._status_visible
                            or getattr(self, "_uid_mask_visible", False)
                            or getattr(self, "_orders_visible", False)
                            or getattr(self, "_checklist_visible", False)):
                        self._hide()
                        _LOG.info("hidden during sample: target lost")
            elif self.target_validator and live == self._validated_target:
                self._transient_focus_blip_since = None
            if not pending.done():
                if not getattr(self, "_gameplay_active", True) and not expired:
                    self._suppress_scene(draw=True)
                self._schedule_refresh()
                return
            self._pending = None
            if self._discard:
                self._reset_capture()
            else:
                try:
                    observation, panels, hud = pending.result()
                    self._consume(observation, panels, hud)
                except Exception:
                    _LOG.exception("sample rejected")
                    self._hide()
                    self._reset_capture(refocus=False)
            self._schedule_refresh()
            return
        try:
            history = getattr(self, "_history", None)
            recording = history is not None and history.path != ":memory:"
            if enabled or recording:
                self._sync_process()
                target = self._validate_target()
            else:
                target = None
        except (OSError, sqlite3.Error):
            _LOG.exception("process lifecycle metadata unavailable")
            target = None
        if target is None:
            if (
                self._validated_target is not None
                and self._is_transient_focus_blip(self._validated_target)
            ):
                now_blip = self._clock()
                if getattr(self, "_transient_focus_blip_since", None) is None:
                    self._transient_focus_blip_since = now_blip
                if (now_blip - float(self._transient_focus_blip_since)) < self._TRANSIENT_FOCUS_GRACE_SECONDS:
                    self._schedule_refresh()
                    return
            self._transient_focus_blip_since = None
            snipping_active = (
                not self._streamer_mode_active()
                and _win32_hwnd_is_screen_capture_tool()
            )
            if not snipping_active and (
                    self._visible
                    or getattr(self, "_status_visible", False)
                    or getattr(self, "_uid_mask_visible", False)
                    or getattr(self, "_orders_visible", False)
                    or getattr(self, "_checklist_visible", False)):
                self._hide()
                _LOG.info("hidden: target lost or disabled")
            capture = getattr(self.observer, "_capture", None)
            stream_active = bool(getattr(capture, "capture_diagnostics", {}).get("stream_active"))
            if self._validated_target is not None or stream_active:
                self._reset_capture()
            self._collect_background_uid_probe()
            if enabled or recording:
                self._maybe_run_background_uid_probe(executor=executor)
            if executor:
                self.root.after(self._BACKGROUND_SLEEP_MS, self.refresh)
                return
        elif executor:
            capture = getattr(getattr(self, "observer", None), "_capture", None)
            reward_waiting = bool(getattr(capture, "has_pending_reward", False))
            if time.monotonic() >= self._next_poll or reward_waiting:
                poll_ms = (
                    self.refresh_ms
                    if getattr(self, "_gameplay_active", True)
                    else self._MENU_IDLE_POLL_MS
                )
                self._next_poll = time.monotonic() + poll_ms / 1000
                self._discard = False
                self._focus_cutoff = None
                self._pending = executor.submit(self._sample, self._validated_target)
        else:
            self._consume(*self._sample())
        self._schedule_refresh()

    def run(self) -> None:
        if self._stopped or self._executor is not None:
            return
        try:
            self._executor = ThreadPoolExecutor(
                max_workers=1,
                thread_name_prefix="vision",
                initializer=set_current_thread_below_normal_priority,
            )
            if sys.platform == "win32" and getattr(self, "target_validator", None) is not None:
                hook = WinEventForegroundHook(self._on_foreground_event)
                if hook.start():
                    self._foreground_hook = hook
            self._schedule_status_clock_timer()
            self._pump_win32_callbacks()
            self.refresh()
            self.root.mainloop()
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def _release_process(self) -> None:
        process, self._process = self._process, None
        try:
            ended = process.exit_time()
            if ended is not None and self._process_session is not None and self._history is not None:
                now_mono = self._clock()
                exit_code = None
                exit_code_fn = getattr(process, "exit_code", None)
                if callable(exit_code_fn):
                    try:
                        exit_code = exit_code_fn()
                    except OSError:
                        exit_code = None
                self._save_hud_metrics()
                self._finalize_farm_timer()
                self._suspend_orders_for_shutdown()
                if exit_code is not None and exit_code != 0:
                    if hasattr(self._history, "preserve_session"):
                        self._history.preserve_session(self._process_session, now_mono, at=ended)
                    else:
                        self._history.heartbeat(self._process_session, now_mono)
                else:
                    self._history.finish(self._process_session, ended, now_mono, source="win32_process_exit")
        except (OSError, sqlite3.Error):
            _LOG.exception("process exit metadata unavailable on shutdown")
        finally:
            process.close()

    def _finalize_active_session_on_stop(self, *, manual_stop: bool = False) -> None:
        """Atomically flush metrics, timers, orders, and finalize/preserve the active session."""
        try:
            self._save_hud_metrics()
        except Exception:
            _LOG.debug("save_hud_metrics on stop skipped", exc_info=True)
        try:
            self._finalize_farm_timer()
        except Exception:
            _LOG.debug("finalize_farm_timer on stop skipped", exc_info=True)
        try:
            self._suspend_orders_for_shutdown()
        except Exception:
            _LOG.debug("suspend_orders_for_shutdown on stop skipped", exc_info=True)
        history = getattr(self, "_history", None)
        session = getattr(self, "_process_session", None)
        if history is not None and session is not None:
            now_mono = self._clock()
            now_utc = utcnow()
            try:
                history.heartbeat(session, now_mono)
                if manual_stop:
                    history.finish(session, now_utc, now_mono, source="manual_stop")
                    _LOG.info("session_manual_stop=%s ended_at=%s", session.session_id, now_utc.isoformat())
                elif hasattr(history, "flush"):
                    history.flush(checkpoint=True)
            except sqlite3.ProgrammingError as exc:
                if "closed database" in str(exc).casefold():
                    _LOG.debug("session finalization on stop skipped: history connection already closed")
                else:
                    _LOG.exception("session finalization on stop failed")
            except (OSError, sqlite3.Error):
                _LOG.exception("session finalization on stop failed")

    def stop(self, *, manual_stop: bool = False) -> None:
        if self._stopped:
            return
        self._finalize_active_session_on_stop(manual_stop=bool(manual_stop))
        self._stopped = True
        self._cancel_status_clock_timer()
        self._cancel_farm_timer_menu_auto_collapse()
        self._cancel_after("_farm_timer_hint_after_id")
        self._cancel_after("_orders_confirm_after_id")
        self._cancel_after("_win32_pump_after_id")
        with ExitStack() as cleanup:
            if getattr(self, "_foreground_hook", None) is not None:
                cleanup.callback(self._foreground_hook.close)
                self._foreground_hook = None
            if getattr(self, "_activity_layered_surface", None) is not None:
                cleanup.callback(self._activity_layered_surface.close)
            if getattr(self, "_status_layered_surface", None) is not None:
                cleanup.callback(self._status_layered_surface.close)
            if getattr(self, "_farm_timer_layered_surface", None) is not None:
                cleanup.callback(self._farm_timer_layered_surface.close)
            if getattr(self, "_farm_timer_hint_layered_surface", None) is not None:
                cleanup.callback(self._farm_timer_hint_layered_surface.close)
            if getattr(self, "_watermark_layered_surface", None) is not None:
                cleanup.callback(self._watermark_layered_surface.close)
            if getattr(self, "_uid_mask_layered_surface", None) is not None:
                cleanup.callback(self._uid_mask_layered_surface.close)
            if getattr(self, "_orders_layered_surface", None) is not None:
                cleanup.callback(self._orders_layered_surface.close)
            if getattr(self, "_checklist_layered_surface", None) is not None:
                cleanup.callback(self._checklist_layered_surface.close)
            cleanup.callback(self.root.destroy)
            if getattr(self, "status_root", None) is not None:
                cleanup.callback(self.status_root.destroy)
            if getattr(self, "_farm_timer_root", None) is not None:
                cleanup.callback(self._farm_timer_root.destroy)
            if getattr(self, "_farm_timer_hint_root", None) is not None:
                cleanup.callback(self._farm_timer_hint_root.destroy)
            if getattr(self, "_watermark_root", None) is not None:
                cleanup.callback(self._watermark_root.destroy)
            if getattr(self, "_uid_mask_root", None) is not None:
                cleanup.callback(self._uid_mask_root.destroy)
            if getattr(self, "_orders_root", None) is not None:
                cleanup.callback(self._orders_root.destroy)
            if getattr(self, "_checklist_root", None) is not None:
                cleanup.callback(self._checklist_root.destroy)
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_native_hwnd", None))
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_status_native_hwnd", None))
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_farm_timer_native_hwnd", None))
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_farm_timer_hint_native_hwnd", None))
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_watermark_native_hwnd", None))
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_uid_mask_native_hwnd", None))
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_orders_native_hwnd", None))
            cleanup.callback(_remove_noactivate_wndproc, getattr(self, "_checklist_native_hwnd", None))
            capture = getattr(self.observer, "_capture", None)
            if getattr(capture, "close", None) is not None:
                cleanup.callback(capture.close)
            if getattr(self, "_process", None) is not None:
                cleanup.callback(self._release_process)
            if getattr(self, "gameta_refresh", None) is not None:
                cleanup.callback(self.gameta_refresh.close)

            with ExitStack() as workers:
                if getattr(self, "_executor", None):
                    workers.callback(self._executor.shutdown, wait=True, cancel_futures=True)
                self._hide()
            self._executor = None
            pending, self._pending = getattr(self, "_pending", None), None
            if pending is not None and not pending.cancelled() and not getattr(self, "_discard", False):
                try:
                    observation, panels, _ = pending.result()
                    if panels and getattr(self, "_focus_cutoff", None) is None and self._capture_target_valid():
                        self._consume(observation, panels, None, draw=False)
                except Exception:
                    _LOG.exception("last capture could not be recorded")
            self._discard = True
            self._validated_target = None
            self._activity_image = None
            self._activity_bg_image = None
            if hasattr(self, "_status_bg_images"):
                self._status_bg_images.clear()
            if hasattr(self, "_icon_cache"):
                self._icon_cache.clear()
            if hasattr(self, "_status_fonts"):
                self._status_fonts.clear()
            if self.observer is not None:
                self.observer.last_frame = None
            self._reset_vision_evidence()
            getattr(self, "_status_metrics", {}).clear()
            getattr(self, "_status_fonts", {}).clear()
            _LOG.info("monitor stopped capture=%s", getattr(capture, "capture_diagnostics", {}))


def run_overlay(
    *,
    title: str = "PetitPlanet",
    duration_seconds: int | None = None,
    hwnd: int | None = None,
    rois=(),
    refresh_ms: int = DesktopOverlay._POLL_MS,
    catch_hold_ms: int | None = DesktopOverlay._DEFAULT_CATCH_HOLD_MS,
    database_path: str | None = None,
    catch_panel_roi=DEFAULT_CATCH_PANEL_ROI,
    current_fish_roi=DEFAULT_CURRENT_FISH_ROI,
    ownership_anchor_roi=None,
    local_player_name: str = "LongLeo",
    foreign_player_names=("Cloud",),
    ocr_language: str = "vi-VN",
    read_only_catalog: bool | None = None,
    settings_path: str | Path | None = DEFAULT_SETTINGS_PATH,
    status_settings_path: str | Path | None = DEFAULT_STATUS_BAR_SETTINGS_PATH,
    history_path: str | Path | None = None,
    no_history: bool | None = None,
    gameta_star_code: str | None = None,
    server_region: str | None = DEFAULT_SERVER_REGION,
    server_timezone: str | None = None,
    server_reset_hour: int = SERVER_DAILY_RESET_HOUR,
) -> None:
    """Create and run a desktop overlay using the existing live observer."""

    from .live import (
        LiveCatchPanelAdapter, NameAnchorOwnershipResolver, RoiVisionProvider, RegionOfInterest, WindowsWindowCaptureProvider,
        default_catch_panel_rois,
    )
    from .database import BUNDLED_CATALOG, LocalDatabase, resolve_active_catalog_path
    from .ocr import catch_panel_ocr_provider
    from .observer import FishingObserver

    if sys.platform != "win32":
        raise OverlayUnavailable("The live desktop overlay requires Windows")
    enable_physical_window_coordinates()
    try:
        from .ocr import configure_opencv_cpu_only
        from .error_log import enable_crash_faulthandler

        configure_opencv_cpu_only()
        if settings_path is not None:
            enable_crash_faulthandler(Path(settings_path).resolve().parent)
    except Exception:
        pass
    initial_settings = (
        OverlaySettingsStore(settings_path).load()
        if settings_path is not None
        else OverlaySettings()
    )
    effective_ocr_language = ocr_language
    if initial_settings.game_language != GAME_LANGUAGE_AUTO:
        effective_ocr_language = initial_settings.game_language
    if no_history is None:
        no_history = history_path is None and read_only_catalog is not False
    read_only_catalog = database_path != ":memory:"
    if server_timezone is None:
        try:
            stamina_profile = server_profile_for_region(server_region, reset_hour=server_reset_hour)
        except ValueError:
            stamina_profile = stamina_server_profile(
                region=server_region, timezone_name=server_timezone, reset_hour=server_reset_hour,
            )
    else:
        stamina_profile = stamina_server_profile(
            region=server_region, timezone_name=server_timezone, reset_hour=server_reset_hour,
        )
    active_data_dir = Path(settings_path).resolve().parent if settings_path is not None else None
    catalog_path = resolve_active_catalog_path(active_data_dir) if database_path is None else database_path
    kernel32 = _private_win32_dll("kernel32")
    user32 = _private_win32_dll("user32")
    history_file = ":memory:" if no_history else history_path or default_history_path()
    if str(history_file) != ":memory:" and Path(history_file).exists() and (
            Path(history_file).samefile(BUNDLED_CATALOG)
            or (read_only_catalog and Path(history_file).samefile(catalog_path))):
        raise ValueError("Overlay history must be separate from the catalog")
    with (_single_overlay(kernel32, user32),
          overlay_stop_listener() as stop_requested,
          overlay_uid_rescan_listener() as uid_rescan_requested,
          overlay_visibility_toggle_listener() as visibility_toggle_requested,
          LocalDatabase(catalog_path, read_only=read_only_catalog) as database,
          OverlayHistory(history_file, wal_batch_enabled=True) as history, ExitStack() as startup):
        capture = WindowsWindowCaptureProvider(
            title_contains=title, window_handle=hwnd, frame_namespace=uuid4().hex,
            foreground_only=True, frame_ring_size=4, diagnostic_ring_size=1,
        )
        startup.callback(capture.close)
        gameta_refresh = None
        if gameta_star_code:
            gameta_refresh = (GametaRefreshManager(gameta_star_code, snapshot_dir=None)
                              if history.path == ":memory:" else GametaRefreshManager(gameta_star_code))
            startup.callback(gameta_refresh.close)
        from .ocr import UnavailableOcrProvider

        ocr = catch_panel_ocr_provider(effective_ocr_language)
        if isinstance(ocr, UnavailableOcrProvider):
            ocr_diag = str(getattr(ocr, "diagnostic", "") or "OCR unavailable")
            code = "OCR_MODEL_MISSING" if "missing" in ocr_diag.casefold() or "not found" in ocr_diag.casefold() else "OCR_INIT_FAILED"
            _LOG.warning("[%s] %s", code, ocr_diag)
        hud_metrics = GameplayHudMetricsAdapter(capture, ocr=ocr)
        _LOG.info("%s | catalog_read_only=%s | app_language=%s game_language=%s",
                  ocr.diagnostic, read_only_catalog, initial_settings.language, initial_settings.game_language)
        _LOG.info(
            "ownership_anchor=%s local_name=%s foreign_names=%s",
            ownership_anchor_roi, local_player_name, tuple(foreign_player_names),
        )
        _LOG.info("stamina_server_profile=%s", stamina_profile.as_dict())
        observer = FishingObserver(capture, RoiVisionProvider(()), ocr)
        configured_panel_rois = (
            default_catch_panel_rois()
            if tuple(catch_panel_roi) == tuple(DEFAULT_CATCH_PANEL_ROI)
            else (RegionOfInterest("catch_result_panel", catch_panel_roi, reference_size=DEFAULT_REFERENCE_SIZE),)
        )
        configured_panel_rois += tuple(roi for roi in rois if roi.name == "activity_banner")
        recognizer = CatchPanelRecognizer(
            database,
            game_language=initial_settings.game_language,
            edition=initial_settings.edition,
        )
        activity_recognizer = ActivityBannerRecognizer(
            database,
            game_language=initial_settings.game_language,
            edition=initial_settings.edition,
        )
        activity_action_roi = next((roi for roi in rois if roi.name == "activity_action"), None)
        ownership_resolver = None
        if ownership_anchor_roi is not None:
            ownership_resolver = NameAnchorOwnershipResolver(
                ocr,
                RegionOfInterest(
                    "ownership_anchor", ownership_anchor_roi,
                    reference_size=DEFAULT_REFERENCE_SIZE,
                ),
                local_player_name=local_player_name,
                foreign_player_names=foreign_player_names,
            )
        panel = LiveCatchPanelAdapter(
            capture, configured_panel_rois,
            ocr=ocr,
            icon_matcher=CatalogIconMatcher(asset_root=resolve_asset_root()),
            field_rois={
                roi.name: roi for roi in rois
                if roi.name in {"stamina_before", "stamina_after", "stamina_current", "food_item",
                                "food_count", "catch_count", "activity_quantity"}
            },
            identity_resolver=recognizer.resolve_catalog_id,
            activity_identity_resolver=activity_recognizer.resolve_catalog_id,
            activity_action_roi=activity_action_roi,
            ownership_resolver=ownership_resolver,
            overlay_sampling=True,
            local_name=local_player_name, foreign_names=tuple(foreign_player_names),
        )
        panel._ensure_icon_only_pool()
        if panel.icon_matcher is not None:
            panel.icon_matcher.warm_icon_only_index(blocking=False)
        profile_store = (
            ProfileStore(Path(history.path).parent / "profiles.sqlite3")
            if history.path != ":memory:"
            else None
        )
        known_uids: tuple[str, ...] = ()
        if profile_store is not None:
            try:
                known_uids = tuple(p.uid for p in profile_store.list())
            except (OSError, sqlite3.Error):
                known_uids = ()
        uid_adapter = LiveUidAdapter(ocr, known_uids=known_uids)
        overlay = DesktopOverlay(
            observer, window_handle=hwnd, refresh_ms=refresh_ms, catch_hold_ms=catch_hold_ms,
            catch_panel_adapter=panel,
            catch_panel_recognizer=recognizer,
            activity_banner_recognizer=activity_recognizer,
            current_fish_adapter=None,
            persist_session=False, history=history,
            asset_root=resolve_asset_root(database_path),
            settings_path=settings_path,
            status_settings_path=status_settings_path,
            gameplay_gate=GameplaySurfaceGate(hysteresis_frames=3),
            hud_metrics_adapter=hud_metrics,
            gameta_refresh=gameta_refresh,
            stamina_profile=stamina_profile,
            uid_adapter=uid_adapter,
            profile_store=profile_store,
            target_validator=ForegroundTargetValidator(
                title_contains=title,
                window_handle=hwnd,
                process_name="PetitPlanet.exe",
            ),
        )
        startup.pop_all()
        startup.callback(overlay.stop)
        overlay.playtime_roi = next((roi for roi in rois if roi.name == "playtime"), None)
        def check_stop_request() -> None:
            if stop_requested():
                overlay.stop(manual_stop=True)
                return
            if visibility_toggle_requested():
                _LOG.info("overlay_visibility_toggle_requested_via_ipc")
                overlay.toggle_overlay_visibility()
            if uid_rescan_requested():
                _LOG.info("uid_rescan_requested_via_ipc")
                overlay.trigger_uid_rescan(allow_prefix_switch=True)
            overlay._reload_settings()
            if not overlay._stopped:
                overlay.root.after(120, check_stop_request)

        overlay.root.after(120, check_stop_request)
        if duration_seconds:
            overlay.root.after(round(duration_seconds * 1000), overlay.stop)
        overlay.run()


def _parse_hwnd(value: str) -> int:
    try:
        parsed = int(value, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("HWND must be decimal or 0x-prefixed") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("HWND must be positive")
    return parsed


def _parse_roi(value: str):
    from .live import DEFAULT_REFERENCE_SIZE, RegionOfInterest

    try:
        name, coords = value.split("=", 1)
        rect = tuple(int(item.strip()) for item in coords.split(","))
        if len(rect) != 4:
            raise ValueError
        return RegionOfInterest(name.strip(), rect, DEFAULT_REFERENCE_SIZE)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("ROI must be name=x,y,width,height") from exc


def _parse_roi_rect(value: str):
    try:
        rect = tuple(int(item.strip()) for item in value.split(","))
        if len(rect) != 4 or rect[0] < 0 or rect[1] < 0 or rect[2] <= 0 or rect[3] <= 0:
            raise ValueError
        return rect
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("ROI must be x,y,width,height with positive dimensions") from exc


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Always-on-top read-only Petit Planet activity overlay")
    parser.add_argument("--duration-seconds", type=int, help="stop this monitor after a bounded run")
    parser.add_argument("--run", action="store_true", help="open the live Tk overlay and refresh until interrupted")
    parser.add_argument("--history", nargs="?", const="sessions", metavar="SESSION_ID",
                        help="print saved sessions, or events for one session, as JSON")
    parser.add_argument("--history-file", type=Path, help="opt into a separate overlay history SQLite path")
    parser.add_argument("--no-history", action="store_true", help="keep observation in RAM (default, overrides recording)")
    parser.add_argument("--settings", action="store_true", help="open the Vietnamese settings window only")
    parser.add_argument("--settings-file", default=str(DEFAULT_SETTINGS_PATH), help="separate JSON file for overlay settings")
    parser.add_argument("--status-settings-file", default=str(DEFAULT_STATUS_BAR_SETTINGS_PATH), help="separate JSON file for bottom status bar settings")
    parser.add_argument("--settings-panel", choices=("fishing", "status_bar"), default="fishing", help="panel whose independent settings are edited")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--title", default="PetitPlanet", help="visible window title or unambiguous substring")
    target.add_argument("--hwnd", type=_parse_hwnd, help="explicit Windows HWND (decimal or 0x-prefixed)")
    parser.add_argument(
        "--roi", action="append", type=_parse_roi, default=[],
        help="semantic OCR ROI at 1920x1080: name=x,y,width,height (activity_banner, activity_action, stamina_current, playtime, catch metrics)"
    )
    parser.add_argument("--interval-ms", type=int, default=DesktopOverlay._POLL_MS, help="refresh interval (default: 125)")
    parser.add_argument(
        "--catch-hold-ms", type=int, default=DesktopOverlay._DEFAULT_CATCH_HOLD_MS,
        help="optional activity-card retention after the banner disappears (default: keep latest indefinitely; 0 disables hold)",
    )
    parser.add_argument("--database", help="custom SQLite catalog; defaults to the packaged catalog")
    catalog_mode = parser.add_mutually_exclusive_group()
    catalog_mode.add_argument(
        "--read-only-catalog", dest="read_only_catalog", action="store_true", default=None,
        help="open the catalog read-only (default)",
    )
    catalog_mode.add_argument(
        "--record-session", dest="read_only_catalog", action="store_false",
        help="save sessions in the separate tool history, keeping the catalog read-only",
    )
    parser.add_argument("--ocr-language", default="vi-VN", help="requested BCP-47 OCR language")
    parser.add_argument("--diagnostics", action="store_true", help="log OCR provider, HWNDs, client size, and mapped catch ROI")
    parser.add_argument("--server-region", default=os.environ.get("PETIT_PLANET_SERVER_REGION", DEFAULT_SERVER_REGION),
                        help="server region for the daily status boundary (asia/america/europe/tw_hk_mo; default: asia)")
    parser.add_argument("--server-timezone", default=os.environ.get("PETIT_PLANET_SERVER_TIMEZONE"),
                        help="optional explicit IANA/fixed UTC server timezone (defaults to server region offset)")
    parser.add_argument("--server-reset-hour", type=int,
                        default=int(os.environ.get("PETIT_PLANET_SERVER_RESET_HOUR", str(SERVER_DAILY_RESET_HOUR))),
                        help=f"server-day reset hour (default: {SERVER_DAILY_RESET_HOUR})")
    parser.add_argument(
        "--gameta-star-code", default=os.environ.get("PETIT_PLANET_GAMETA_STAR_CODE"),
        help="optional exact owner Star Code for asynchronous read-only Gameta enrichment (or PETIT_PLANET_GAMETA_STAR_CODE)",
    )
    parser.add_argument("--log-level", choices=("INFO", "WARNING"), help="log verbosity for --run")
    parser.add_argument("--log-file", type=Path, help="optional rotating UTF-8 log file path (default: logs/fishing-overlay.log)")
    parser.add_argument(
        "--catch-panel-roi", type=_parse_roi_rect, default=DEFAULT_CATCH_PANEL_ROI,
        help="catch-result ROI at the 1920x1080 reference size (default: lower-left result lane)",
    )
    parser.add_argument(
        "--current-fish-roi", type=_parse_roi_rect, default=DEFAULT_CURRENT_FISH_ROI,
        help="HUD/current-fish ROI at the 1920x1080 reference size (default: lower-left HUD lane)",
    )
    parser.add_argument("--ownership-anchor-roi", type=_parse_roi_rect, default=None,
        help="actor/name anchor ROI at the 1920x1080 reference size; requires exact LongLeo/Cloud OCR evidence",
    )
    parser.add_argument(
        "--local-player-name", default="LongLeo",
        help="exact local actor/name anchor label used for ownership (default: LongLeo)",
    )
    parser.add_argument(
        "--foreign-player-name", action="append", dest="foreign_player_names", default=["Cloud"],
        help="exact friend/foreign actor label to exclude; repeatable (default: Cloud)",
    )
    args = parser.parse_args(argv)
    if args.history is not None:
        if args.settings or args.run or args.no_history:
            parser.error("--history cannot be combined with --run, --settings or --no-history")
        path = args.history_file or default_history_path()
        if not path.is_file():
            print("[]")
            return 0
        with OverlayHistory(path, read_only=True) as history:
            rows = history.sessions() if args.history == "sessions" else history.history(args.history)
            print(json.dumps(rows, ensure_ascii=True, indent=2))
        return 0
    if args.settings and args.run:
        parser.error("--settings and --run cannot be used together")
    if args.settings:
        run_settings(
            args.settings_file if args.settings_panel == "fishing" else args.status_settings_file,
            panel_kind=args.settings_panel,
        )
        return 0
    if not args.run:
        parser.print_help()
        return 0
    if args.duration_seconds is not None and not 1 <= args.duration_seconds <= 86400:
        parser.error("--duration-seconds must be 1..86400")
    if args.interval_ms < 50:
        parser.error("--interval-ms must be at least 50")
    if args.catch_hold_ms is not None and args.catch_hold_ms < 0:
        parser.error("--catch-hold-ms must be non-negative")
    if not 0 <= args.server_reset_hour <= 23:
        parser.error("--server-reset-hour must be 0..23")
    if args.read_only_catalog and args.database == ":memory:":
        parser.error("--read-only-catalog requires an existing --database")
    if args.diagnostics or args.log_level or args.log_file:
        configure_overlay_logging(
            level=logging.DEBUG if args.diagnostics else (args.log_level or logging.INFO),
            log_path=args.log_file,
            include_console=bool(sys.stderr is not None and hasattr(sys.stderr, "isatty") and sys.stderr.isatty()),
        )
    from .app_paths import resolve_app_root, resolve_data_dir
    from .crash_guard import (
        install_crash_hooks,
        is_interactive_desktop,
        is_manager_sentinel_alive,
        record_exception_crash,
        show_standalone_crash_dialog,
    )

    started_mono = time.monotonic()
    if args.history_file is not None:
        overlay_data_dir = Path(args.history_file).expanduser().resolve().parent
    elif args.settings_file:
        overlay_data_dir = Path(args.settings_file).expanduser().resolve().parent
    else:
        overlay_data_dir = resolve_data_dir(create=True)
    restore_hooks = install_crash_hooks(
        overlay_data_dir,
        component="overlay",
        app_root=resolve_app_root(),
        started_monotonic=started_mono,
    )
    try:
        run_overlay(
            title=args.title, duration_seconds=args.duration_seconds, hwnd=args.hwnd, rois=args.roi, refresh_ms=args.interval_ms,
            catch_hold_ms=args.catch_hold_ms, database_path=args.database,
            catch_panel_roi=args.catch_panel_roi, ocr_language=args.ocr_language,
            current_fish_roi=args.current_fish_roi,
            ownership_anchor_roi=args.ownership_anchor_roi,
            local_player_name=args.local_player_name,
            foreign_player_names=tuple(args.foreign_player_names),
            read_only_catalog=args.read_only_catalog,
            settings_path=args.settings_file,
            status_settings_path=args.status_settings_file,
            history_path=args.history_file,
            no_history=args.no_history or (args.history_file is None and args.read_only_catalog is not False),
            gameta_star_code=args.gameta_star_code,
            server_region=args.server_region, server_timezone=args.server_timezone,
            server_reset_hour=args.server_reset_hour,
        )
    except (OverlayUnavailable, OSError, sqlite3.Error, ValueError) as exc:
        if sys.stderr is None:
            return 1
        parser.exit(1, f"{exc}\n")
    except Exception as exc:
        record = record_exception_crash(
            overlay_data_dir,
            source="overlay_main",
            exc_type=type(exc),
            exc_value=exc,
            exc_tb=exc.__traceback__,
            component="overlay",
            app_root=resolve_app_root(),
            started_monotonic=started_mono,
        )
        if not is_manager_sentinel_alive(overlay_data_dir) and is_interactive_desktop():
            try:
                show_standalone_crash_dialog(
                    record,
                    data_dir=overlay_data_dir,
                    app_root=resolve_app_root(),
                )
            except Exception:
                pass
        return 1
    finally:
        restore_hooks()
    return 0


__all__ = [
    "DesktopOverlay",
    "ForegroundTargetValidator",
    "OverlaySettings",
    "OverlaySettingsStore",
    "OverlaySettingsWindow",
    "OverlayLayout",
    "OverlayRender",
    "OverlayRenderer",
    "FishingOverlayRenderer",
    "LegacyOverlayRenderer",
    "StatusBarRenderer",
    "OverlayUnavailable",
    "OverlayViewModel",
    "GAME_SCALE_HUD_MULTIPLIER",
    "GAME_SCALE_REF_HEIGHT",
    "GAME_SCALE_REF_WIDTH",
    "MAX_GAME_SCALE",
    "MIN_GAME_SCALE",
    "Rect",
    "WindowIdentity",
    "compute_game_scale",
    "configure_overlay_logging",
    "default_overlay_log_path",
    "run_overlay",
    "run_settings",
    "window_client_bounds",
]


if __name__ == "__main__":
    raise SystemExit(main())
