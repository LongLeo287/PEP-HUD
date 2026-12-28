# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure-data placement, interaction state machine, and 2x PIL renderer for Orders Overlay.

Kept strictly independent of Tkinter and Win32 HWNDs so layout clamping,
Alt+Hover / 3-second inline confirm / Alt+Drag transitions, and preview PNG
rendering can be exercised directly in unit tests and offline tools.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Mapping

from .hud_render import (
    _load_cached_pil_icon,
    _load_pil_font,
    _rounded_vertical_gradient,
    is_purple_hex,
    parse_hex_color,
    pil_available,
    pil_draw_text,
    pil_textbbox,
    resolve_status_category_icon,
)
from .i18n import DEFAULT_LANGUAGE, normalize_language, t as i18n_t
from .orders import (
    CompletedOrderSnapshot,
    Order,
    OrderManager,
    OrderStatus,
    format_order_display,
)
from .ui_theme import ThemeTokens, resolve_theme


CONFIRM_TIMEOUT_SECONDS: float = 3.0
HOVER_LEAVE_DEBOUNCE_SECONDS: float = 0.22
DRAG_THRESHOLD_PX: int = 4
DEFAULT_ORDERS_ANCHOR_Y_RATIO: float = 0.195
DEFAULT_TOP_RIGHT_MENU_RATIO: float = 0.155
_SUPERSAMPLE: int = 2

ORDERS_CATEGORY_ICON_KEYS: dict[str, str] = {
    "fish": "fish",
    "shore_creature": "shellfish",
    "bug": "insect",
}

CONFIRMABLE_ACTIONS: frozenset[str] = frozenset({"reset", "cancel"})

# Cozy stage-colored progress bands (Dark, Light) for Orders Overlay & Tab Đơn hàng
ORDER_PROGRESS_STAGE_COLORS: tuple[tuple[float, str, str], ...] = (
    (1.00, "#52D689", "#1F9B54"),  # 100%: Complete Emerald
    (0.75, "#4AC79B", "#259B73"),  # 75%-<100%: Bright Mint Teal
    (0.50, "#A8CC54", "#7AA82C"),  # 50%-<75%: Fresh Meadow Lime
    (0.25, "#EBB84F", "#D69A1F"),  # 25%-<50%: Honey Gold
    (0.00, "#E59A62", "#D97A3A"),  # 0%-<25%: Warm Peach/Caramel
)


def order_progress_milestones(
    target: int | float,
    *,
    include_minor: bool = False,
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Return ``(major_fractions, minor_fractions)`` divider positions in ``(0, 1)``.

    - ``target < 40``: 2 segments (50% tick)
    - ``40 <= target < 500`` (e.g. 50, 100, 200, 300, 400): 4 segments (25/50/75%)
    - ``500 <= target < 800`` (e.g. 500): 5 segments (20/40/60/80%)
    - ``target >= 800`` (e.g. 1000): 5 major segments (20/40/60/80%, steps of 200),
      plus optional subtle minor half-ticks at 10/30/50/70/90% (steps of 100) when
      ``include_minor=True`` on wider progress bars.
    """
    try:
        t = int(target)
    except (TypeError, ValueError):
        return ((), ())
    if t <= 1:
        return ((), ())
    if t < 40:
        return ((0.5,), ())
    if t < 500:
        return ((0.25, 0.50, 0.75), ())
    major = (0.20, 0.40, 0.60, 0.80)
    if t >= 800 and include_minor:
        minor = (0.10, 0.30, 0.50, 0.70, 0.90)
        return (major, minor)
    return (major, ())


def order_progress_stage_color(
    current: int | float,
    target: int | float,
    is_dark: bool,
    *,
    completed: bool = False,
) -> str:
    """Return the cozy stage hex color for an order category's progress percentage."""
    if completed:
        ratio = 1.0
    else:
        try:
            t = float(target)
            c = float(current)
            ratio = max(0.0, min(1.0, c / t)) if t > 0.0 else 0.0
        except (TypeError, ValueError):
            ratio = 0.0
    for threshold, dark_hex, light_hex in ORDER_PROGRESS_STAGE_COLORS:
        if ratio >= threshold:
            return dark_hex if is_dark else light_hex
    return ORDER_PROGRESS_STAGE_COLORS[-1][1 if is_dark else 2]


@dataclass(frozen=True, slots=True)
class OrdersOverlayViewState:
    """Presentation snapshot for rendering the dedicated Orders Overlay."""

    mode: str  # "idle" | "active" | "paused" | "completed"
    order_id: str | None = None
    order_code: str | None = None
    customer_name: str | None = None
    batch_label: str | None = None
    categories: tuple[dict[str, Any], ...] = ()
    elapsed_seconds: float = 0.0
    queued_count: int = 0
    streamer_mode: bool = False


@dataclass(frozen=True, slots=True)
class OrdersOverlayRenderResult:
    """Rendered RGBA image and client-relative hit rectangles for Orders Overlay."""

    image: Any
    width: int
    height: int
    header_rect: tuple[int, int, int, int]
    button_rects: dict[str, tuple[int, int, int, int]]
    buttons: tuple[tuple[str, str], ...]
    footer_text: str = ""
    footer_rect: tuple[int, int, int, int] | None = None


def format_orders_footer_text(
    mode: str,
    queued_count: int,
    *,
    locale: str = DEFAULT_LANGUAGE,
) -> str:
    """Build a crisp, localized remaining-orders footer string across all 15 locales."""
    lang = normalize_language(locale)
    q = max(0, int(queued_count or 0))
    if q > 0:
        if q == 1:
            return i18n_t("orders.footer_queued_one", lang, count=q)
        return i18n_t("orders.footer_queued", lang, count=q)
    if mode == "idle":
        return i18n_t("orders.footer_empty", lang)
    return i18n_t("orders.footer_no_queued", lang)


def format_elapsed_hms(seconds: float | None) -> str:
    """Format active farming elapsed seconds as ``HH:MM:SS``."""
    total = max(0, int(seconds or 0.0))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def build_orders_overlay_view_state(
    manager: OrderManager | None,
    *,
    completed_snapshot: CompletedOrderSnapshot | None = None,
    streamer_mode: bool = False,
    now=None,
) -> OrdersOverlayViewState:
    """Build a Streamer-Mode-safe overlay view state from an :class:`OrderManager`."""
    if manager is None:
        return OrdersOverlayViewState(mode="idle", streamer_mode=bool(streamer_mode))

    queued_count = len(manager.queued_orders)
    active = manager.active_order
    if active is not None:
        disp = format_order_display(
            active,
            streamer_mode=streamer_mode,
            mask_customer_name_in_streamer_mode=True,
            now=now,
        )
        mode = "paused" if active.status == OrderStatus.PAUSED else "active"
        return OrdersOverlayViewState(
            mode=mode,
            order_id=disp["order_id"],
            order_code=disp["order_code"],
            customer_name=disp["customer_name"],
            batch_label=disp["batch_label"],
            categories=tuple(disp["categories"]),
            elapsed_seconds=float(disp["elapsed_seconds"]),
            queued_count=queued_count,
            streamer_mode=bool(streamer_mode),
        )

    if completed_snapshot is not None:
        disp = format_order_display(
            completed_snapshot,
            streamer_mode=streamer_mode,
            mask_customer_name_in_streamer_mode=True,
        )
        return OrdersOverlayViewState(
            mode="completed",
            order_id=disp["order_id"],
            order_code=disp["order_code"],
            customer_name=disp["customer_name"],
            batch_label=disp["batch_label"],
            categories=tuple(disp["categories"]),
            elapsed_seconds=float(disp["elapsed_seconds"]),
            queued_count=queued_count,
            streamer_mode=bool(streamer_mode),
        )

    return OrdersOverlayViewState(
        mode="idle",
        queued_count=queued_count,
        streamer_mode=bool(streamer_mode),
    )


def resolve_overlay_buttons(
    mode: str,
    *,
    queued_count: int = 0,
    confirm_action: str | None = None,
    locale: str = DEFAULT_LANGUAGE,
) -> tuple[tuple[str, str], ...]:
    """Return ordered ``(action_id, label)`` pairs for the Alt+Hover action row."""
    lang = normalize_language(locale)
    if mode == "idle":
        if queued_count > 0:
            return (("start", i18n_t("orders.btn_start", lang)),)
        return ()
    if mode == "active":
        reset_lbl = (
            i18n_t("orders.btn_confirm_reset", lang)
            if confirm_action == "reset"
            else i18n_t("orders.btn_reset", lang)
        )
        cancel_lbl = (
            i18n_t("orders.btn_confirm_cancel", lang)
            if confirm_action == "cancel"
            else i18n_t("orders.btn_cancel", lang)
        )
        return (
            ("pause", i18n_t("orders.btn_pause", lang)),
            ("reset", reset_lbl),
            ("cancel", cancel_lbl),
        )
    if mode == "paused":
        reset_lbl = (
            i18n_t("orders.btn_confirm_reset", lang)
            if confirm_action == "reset"
            else i18n_t("orders.btn_reset", lang)
        )
        cancel_lbl = (
            i18n_t("orders.btn_confirm_cancel", lang)
            if confirm_action == "cancel"
            else i18n_t("orders.btn_cancel", lang)
        )
        return (
            ("resume", i18n_t("orders.btn_resume", lang)),
            ("reset", reset_lbl),
            ("cancel", cancel_lbl),
        )
    if mode == "completed":
        items: list[tuple[str, str]] = []
        if queued_count > 0:
            items.append(("next", i18n_t("orders.btn_next", lang)))
        items.append(("done", i18n_t("orders.btn_done", lang)))
        return tuple(items)
    return ()


def _intersect_rects(
    a: tuple[int, int, int, int],
    b: tuple[int, int, int, int],
) -> tuple[int, int, int, int] | None:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1 = max(ax, bx)
    y1 = max(ay, by)
    x2 = min(ax + aw, bx + bw)
    y2 = min(ay + ah, by + bh)
    if x2 > x1 and y2 > y1:
        return (x1, y1, x2 - x1, y2 - y1)
    return None


def _visible_scene_bounds(
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    ox, oy = int(client_origin[0]), int(client_origin[1])
    cw, ch = max(1, int(client_width)), max(1, int(client_height))
    if scene_rect is not None:
        sx, sy, sw, sh = (int(scene_rect[0]), int(scene_rect[1]), int(scene_rect[2]), int(scene_rect[3]))
        clipped = _intersect_rects((sx, sy, max(0, sw), max(0, sh)), (0, 0, cw, ch))
        if clipped is not None:
            sx, sy, sw, sh = clipped
        else:
            sx, sy, sw, sh = 0, 0, cw, ch
    else:
        sx, sy, sw, sh = 0, 0, cw, ch

    scene_screen = (ox + sx, oy + sy, sw, sh)
    if work_rect is not None:
        wx, wy, ww, wh = (int(work_rect[0]), int(work_rect[1]), int(work_rect[2]), int(work_rect[3]))
        clipped_vis = _intersect_rects(scene_screen, (wx, wy, max(0, ww), max(0, wh)))
        if clipped_vis is not None:
            return clipped_vis
    return scene_screen


def plan_orders_overlay_rect(
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    card_width: int,
    card_height: int,
    scale: float = 1.0,
    rel_x: float | None = None,
    rel_y: float | None = None,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
    top_left_menu_bottom: int | None = None,
    top_right_menu_bottom: int | None = None,
    activity_area_top: int | None = None,
    activity_area_right: int | None = None,
) -> tuple[int, int, int, int]:
    """Compute physical screen coordinates ``(x, y, w, h)`` for the Orders Overlay.

    - Default anchor (``rel_x is None`` or ``rel_y is None``): right edge
      aligned with the Activity Overlay's right margin, directly below the
      top-right game menu (``y ≈ 0.16 * client_h``, strictly below ``0.13 * h``)
      and strictly above the Activity Overlay band (``y ≈ 0.47 * h``) even when
      expanded to 3 categories + Alt+Hover action buttons. Keeping the top-right
      corner fixed prevents the card from jumping out from under the cursor on
      minimal <-> expanded transitions.
    - Custom Alt+Drag position: maps normalized ``rel_x, rel_y in [0, 1]`` into
      the visible game viewport and clamps strictly inside multi-monitor
      (including negative coordinate) bounds.
    """
    ox, oy = int(client_origin[0]), int(client_origin[1])
    sc = max(0.60, min(3.50, float(scale)))
    cw = max(1, int(card_width))
    ch = max(1, int(card_height))
    vis_x, vis_y, vis_w, vis_h = _visible_scene_bounds(
        client_origin=(ox, oy),
        client_width=client_width,
        client_height=client_height,
        scene_rect=scene_rect,
        work_rect=work_rect,
    )
    vis_right = vis_x + vis_w
    vis_bottom = vis_y + vis_h
    pad = max(4, round(4.0 * sc))
    min_x = vis_x + pad
    max_x = max(min_x, vis_right - cw - pad)
    min_y = vis_y + pad
    max_y = max(min_y, vis_bottom - ch - pad)

    if rel_x is not None and rel_y is not None:
        rx = max(0.0, min(1.0, float(rel_x)))
        ry = max(0.0, min(1.0, float(rel_y)))
        span_x = max(0, max_x - min_x)
        span_y = max(0, max_y - min_y)
        x = min_x + round(rx * span_x)
        y = min_y + round(ry * span_y)
        x = max(min_x, min(max_x, x))
        y = max(min_y, min(max_y, y))
        return (int(x), int(y), int(cw), int(ch))

    gap = max(6, round(10.0 * sc))
    if activity_area_right is not None:
        desired_right = ox + int(activity_area_right)
        x = max(min_x, min(max_x, desired_right - cw))
    else:
        right_margin = max(pad, min(round(20.0 * sc), max(pad, vis_w // 20)))
        x = max(min_x, min(max_x, vis_right - right_margin - cw))

    min_menu_bottom = vis_y + round(vis_h * DEFAULT_TOP_RIGHT_MENU_RATIO)
    explicit_menu_bottom = top_right_menu_bottom if top_right_menu_bottom is not None else top_left_menu_bottom
    if explicit_menu_bottom is not None:
        top_bound = max(min_y, min_menu_bottom, oy + int(explicit_menu_bottom) + gap)
    else:
        top_bound = max(min_y, min_menu_bottom)

    if activity_area_top is not None:
        activity_top_screen = oy + int(activity_area_top)
    else:
        # Match OverlayLayout.fit_window Activity Overlay band (y ≈ 0.47 * h).
        activity_top_screen = vis_y + round(vis_h * 0.47)

    # Ensure bottom edge stays strictly above the Activity Overlay band when
    # vertical space permits, without ever pushing above the top-right game menu.
    activity_max_y = activity_top_screen - gap - ch
    if activity_max_y >= top_bound:
        upper_y_limit = min(max_y, activity_max_y)
    else:
        # Very short viewport or expanded hover card: stay as high as possible
        # below the top-right menu while remaining on-screen.
        upper_y_limit = min(max_y, max(top_bound, activity_max_y))

    desired_y = vis_y + round(vis_h * DEFAULT_ORDERS_ANCHOR_Y_RATIO)
    y = max(top_bound, min(upper_y_limit, desired_y))
    y = max(min_y, min(max_y, y))
    return (int(x), int(y), int(cw), int(ch))


def clamp_orders_overlay_pos(
    screen_x: int,
    screen_y: int,
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    card_width: int,
    card_height: int,
    scale: float = 1.0,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int]:
    """Clamp raw screen coordinates ``(x, y)`` strictly inside the visible game/monitor rect."""
    sc = max(0.60, min(3.50, float(scale)))
    cw = max(1, int(card_width))
    ch = max(1, int(card_height))
    vis_x, vis_y, vis_w, vis_h = _visible_scene_bounds(
        client_origin=client_origin,
        client_width=client_width,
        client_height=client_height,
        scene_rect=scene_rect,
        work_rect=work_rect,
    )
    pad = max(4, round(4.0 * sc))
    min_x = vis_x + pad
    max_x = max(min_x, vis_x + vis_w - cw - pad)
    min_y = vis_y + pad
    max_y = max(min_y, vis_y + vis_h - ch - pad)
    return (
        int(max(min_x, min(max_x, int(screen_x)))),
        int(max(min_y, min(max_y, int(screen_y)))),
    )


def screen_pos_to_orders_rel(
    screen_x: int,
    screen_y: int,
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    card_width: int,
    card_height: int,
    scale: float = 1.0,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
) -> tuple[float, float]:
    """Convert dragged screen coordinates back to normalized ``(rel_x, rel_y)`` in ``[0, 1]``."""
    sc = max(0.60, min(3.50, float(scale)))
    cw = max(1, int(card_width))
    ch = max(1, int(card_height))
    vis_x, vis_y, vis_w, vis_h = _visible_scene_bounds(
        client_origin=client_origin,
        client_width=client_width,
        client_height=client_height,
        scene_rect=scene_rect,
        work_rect=work_rect,
    )
    pad = max(4, round(4.0 * sc))
    min_x = vis_x + pad
    max_x = max(min_x, vis_x + vis_w - cw - pad)
    min_y = vis_y + pad
    max_y = max(min_y, vis_y + vis_h - ch - pad)
    span_x = max(1, max_x - min_x)
    span_y = max(1, max_y - min_y)
    cx = max(min_x, min(max_x, int(screen_x)))
    cy = max(min_y, min(max_y, int(screen_y)))
    return (
        round(max(0.0, min(1.0, (cx - min_x) / span_x)), 4),
        round(max(0.0, min(1.0, (cy - min_y) / span_y)), 4),
    )


def _point_in_rect(px: int, py: int, rect: tuple[int, int, int, int]) -> bool:
    x1, y1, x2, y2 = rect
    return x1 <= px <= x2 and y1 <= py <= y2


class OrdersOverlayController:
    """Pure interaction state machine for Alt+Hover reveal, 3s inline confirm, and Alt+Drag."""

    def __init__(
        self,
        *,
        confirm_timeout_s: float = CONFIRM_TIMEOUT_SECONDS,
        hover_leave_debounce_s: float = HOVER_LEAVE_DEBOUNCE_SECONDS,
        drag_threshold_px: int = DRAG_THRESHOLD_PX,
    ) -> None:
        self.confirm_timeout_s = max(0.5, float(confirm_timeout_s))
        self.hover_leave_debounce_s = max(0.0, float(hover_leave_debounce_s))
        self.drag_threshold_px = max(1, int(drag_threshold_px))
        self.alt_hover: bool = False
        self.hovered_button: str | None = None
        self.confirm_action: str | None = None
        self.confirm_until: float = 0.0
        self.leave_pending_until: float | None = None
        self.dragging: bool = False
        self.drag_moved: bool = False
        self._drag_offset: tuple[int, int] = (0, 0)
        self.drag_preview_pos: tuple[int, int] | None = None
        self._press_origin_screen: tuple[int, int] | None = None
        self._press_win_origin: tuple[int, int] | None = None
        self._pressed_button: str | None = None
        self.completed_banner: CompletedOrderSnapshot | None = None

    def set_completed_banner(self, snapshot: CompletedOrderSnapshot | None) -> None:
        self.completed_banner = snapshot
        self.clear_confirm()

    def dismiss_completed_banner(self) -> None:
        self.completed_banner = None
        self.clear_confirm()

    def clear_confirm(self) -> bool:
        if self.confirm_action is None:
            return False
        self.confirm_action = None
        self.confirm_until = 0.0
        return True

    def expire_confirm(self, now: float) -> bool:
        """Auto-revert pending 3-second inline confirm if elapsed; returns True when cleared."""
        if self.confirm_action is not None and float(now) >= self.confirm_until:
            self.confirm_action = None
            self.confirm_until = 0.0
            return True
        return False

    def active_confirm_action(self, now: float) -> str | None:
        self.expire_confirm(now)
        return self.confirm_action

    def on_alt_hover_move(
        self,
        cx: int,
        cy: int,
        *,
        button_rects: Mapping[str, tuple[int, int, int, int]],
        alt_down: bool,
        now: float,
    ) -> bool:
        """Handle WM_MOUSEMOVE; returns True if render state changed."""
        changed = self.expire_confirm(now)
        if not alt_down:
            self.leave_pending_until = None
            if self.alt_hover or self.hovered_button is not None:
                self.alt_hover = False
                self.hovered_button = None
                self.clear_confirm()
                return True
            return changed

        # Any active Alt+Hover motion cancels a pending leave debounce immediately.
        self.leave_pending_until = None
        if not self.alt_hover:
            self.alt_hover = True
            changed = True

        new_hover: str | None = None
        for action_id, rect in button_rects.items():
            if _point_in_rect(cx, cy, rect):
                new_hover = action_id
                break
        if new_hover != self.hovered_button:
            self.hovered_button = new_hover
            changed = True
        return changed

    @property
    def is_pressed_or_dragging(self) -> bool:
        """Return True while dragging or holding a mouse button press inside Orders Overlay."""
        return bool(self.dragging or self._pressed_button is not None)

    def cancel_hover_leave(self) -> None:
        """Cancel any armed 220ms hover-collapse debounce timer."""
        self.leave_pending_until = None

    def schedule_hover_leave(self, now: float, *, alt_down: bool) -> bool:
        """Arm a 220ms collapse debounce on WM_MOUSELEAVE while Alt stays held.

        If Alt is already released (and no drag/button press is active),
        collapses immediately and returns True.
        """
        if self.is_pressed_or_dragging:
            self.leave_pending_until = None
            return False
        if not alt_down or self.hover_leave_debounce_s <= 0.0:
            return self.on_hover_leave(now)
        if not self.alt_hover:
            self.leave_pending_until = None
            return False
        if self.leave_pending_until is None:
            self.leave_pending_until = float(now) + self.hover_leave_debounce_s
        return False

    def poll_hover_leave(self, now: float, *, pointer_inside: bool, alt_down: bool) -> bool:
        """Finalize or cancel a pending hover-leave debounce against the expanded rect."""
        if self.is_pressed_or_dragging:
            self.leave_pending_until = None
            return False
        if not alt_down:
            return self.on_hover_leave(now)
        if pointer_inside:
            self.leave_pending_until = None
            return False
        if self.leave_pending_until is not None and float(now) >= self.leave_pending_until:
            return self.on_hover_leave(now)
        return False

    def on_hover_leave(self, now: float) -> bool:
        """Handle WM_MOUSELEAVE (or Alt release); collapses hover row cleanly."""
        changed = self.expire_confirm(now)
        self.leave_pending_until = None
        if self.dragging:
            return changed
        self._pressed_button = None
        self._press_origin_screen = None
        self._press_win_origin = None
        if self.alt_hover or self.hovered_button is not None or self.confirm_action is not None:
            self.alt_hover = False
            self.hovered_button = None
            self.clear_confirm()
            return True
        return changed

    def on_mouse_down(
        self,
        cx: int,
        cy: int,
        sx: int,
        sy: int,
        *,
        win_x: int,
        win_y: int,
        header_rect: tuple[int, int, int, int],
        button_rects: Mapping[str, tuple[int, int, int, int]],
        alt_down: bool,
        now: float,
        card_rect: tuple[int, int, int, int] | None = None,
    ) -> str | None:
        """Begin Alt+Drag on the header or anywhere on the card outside an action button.

        When pressing directly on an action button, records press origin so small
        clicks (< 4px) activate the button cleanly while drags (>= 4px) seamlessly
        promote to dragging the overlay without misfiring the button.
        """
        self.expire_confirm(now)
        self._pressed_button = None
        self._press_origin_screen = None
        self._press_win_origin = None
        self.drag_moved = False
        if not alt_down:
            return None
        for action_id, rect in button_rects.items():
            if _point_in_rect(cx, cy, rect):
                self._pressed_button = action_id
                self._press_origin_screen = (int(sx), int(sy))
                self._press_win_origin = (int(win_x), int(win_y))
                return None
        drag_zone = card_rect if card_rect is not None else header_rect
        if _point_in_rect(cx, cy, drag_zone) or _point_in_rect(cx, cy, header_rect):
            self.dragging = True
            self.drag_moved = False
            self.leave_pending_until = None
            self._press_origin_screen = (int(sx), int(sy))
            self._press_win_origin = (int(win_x), int(win_y))
            self._drag_offset = (int(sx) - int(win_x), int(sy) - int(win_y))
            self.drag_preview_pos = (int(win_x), int(win_y))
            self.clear_confirm()
            return "drag_start"
        return None

    def maybe_promote_button_drag(self, sx: int, sy: int, *, alt_down: bool) -> tuple[int, int] | None:
        """Promote a held button press into a drag once movement reaches ``drag_threshold_px``."""
        if self.dragging:
            return self.on_drag_move(sx, sy, alt_down=alt_down)
        if self._pressed_button is None or self._press_origin_screen is None or self._press_win_origin is None:
            return None
        if not alt_down:
            self._pressed_button = None
            self._press_origin_screen = None
            self._press_win_origin = None
            return None
        ox, oy = self._press_origin_screen
        if math.hypot(int(sx) - ox, int(sy) - oy) < float(self.drag_threshold_px):
            return None
        wx0, wy0 = self._press_win_origin
        self._pressed_button = None
        self.hovered_button = None
        self.dragging = True
        self.drag_moved = True
        self.leave_pending_until = None
        self._drag_offset = (ox - wx0, oy - wy0)
        self.clear_confirm()
        nx = int(sx) - self._drag_offset[0]
        ny = int(sy) - self._drag_offset[1]
        self.drag_preview_pos = (nx, ny)
        return (nx, ny)

    def on_drag_move(self, sx: int, sy: int, *, alt_down: bool) -> tuple[int, int] | None:
        """Return proposed ``(win_x, win_y)`` during an active Alt+Drag."""
        if not self.dragging:
            return None
        if not alt_down:
            self.dragging = False
            return None
        if self._press_origin_screen is not None:
            ox, oy = self._press_origin_screen
            if math.hypot(int(sx) - ox, int(sy) - oy) >= float(self.drag_threshold_px):
                self.drag_moved = True
        else:
            self.drag_moved = True
        nx = int(sx) - self._drag_offset[0]
        ny = int(sy) - self._drag_offset[1]
        self.drag_preview_pos = (nx, ny)
        return (nx, ny)

    def cancel_drag(self) -> bool:
        self._pressed_button = None
        self._press_origin_screen = None
        self._press_win_origin = None
        if not self.dragging:
            self.drag_moved = False
            return False
        self.dragging = False
        self.drag_moved = False
        self.drag_preview_pos = None
        return True

    def on_mouse_up(
        self,
        cx: int,
        cy: int,
        *,
        button_rects: Mapping[str, tuple[int, int, int, int]],
        alt_down: bool,
        now: float,
        sx: int | None = None,
        sy: int | None = None,
    ) -> tuple[str, str | None]:
        """Finish Alt+Drag or evaluate Alt+Click button action / 3s inline confirm.

        Returns ``(kind, action_id)`` where ``kind`` is one of:
        ``"drag_end"``, ``"armed"``, ``"execute"``, ``"ignored"``, ``"noop"``.
        """
        self.expire_confirm(now)
        press_origin = self._press_origin_screen
        pressed_btn = self._pressed_button
        self._pressed_button = None
        self._press_origin_screen = None
        self._press_win_origin = None
        if self.dragging:
            self.dragging = False
            return ("drag_end", None)
        if not alt_down:
            return ("ignored", None)
        if press_origin is not None and sx is not None and sy is not None:
            if math.hypot(int(sx) - press_origin[0], int(sy) - press_origin[1]) >= float(self.drag_threshold_px):
                return ("noop", None)

        hit_action: str | None = None
        for action_id, rect in button_rects.items():
            if _point_in_rect(cx, cy, rect):
                hit_action = action_id
                break
        if hit_action is None:
            self.clear_confirm()
            return ("noop", None)
        if pressed_btn is not None and hit_action != pressed_btn:
            return ("noop", None)

        if hit_action in CONFIRMABLE_ACTIONS:
            if self.confirm_action == hit_action and float(now) < self.confirm_until:
                self.clear_confirm()
                return ("execute", hit_action)
            self.confirm_action = hit_action
            self.confirm_until = float(now) + self.confirm_timeout_s
            return ("armed", hit_action)

        self.clear_confirm()
        return ("execute", hit_action)


# ---------------------------------------------------------------------------
# Vector mini-glyph helpers (zero Unicode tofu risk across custom game fonts)
# ---------------------------------------------------------------------------


def _draw_btn_glyph(draw, kind: str, cx: float, cy: float, size: float, color: tuple[int, int, int, int]) -> None:
    r = max(2.5, size * 0.44)
    sw = max(1, round(size * 0.16))
    if kind in ("start", "resume", "next"):
        pts = [
            (cx - r * 0.65, cy - r * 0.85),
            (cx + r * 0.85, cy),
            (cx - r * 0.65, cy + r * 0.85),
        ]
        draw.polygon(pts, fill=color)
        if kind == "next":
            bx = cx + r * 0.92
            draw.line((bx, cy - r * 0.78, bx, cy + r * 0.78), fill=color, width=sw)
        return
    if kind == "pause":
        bar_w = max(2.0, r * 0.46)
        gap = max(2.0, r * 0.40)
        draw.rounded_rectangle(
            (cx - gap / 2 - bar_w, cy - r * 0.82, cx - gap / 2, cy + r * 0.82),
            radius=max(1, round(bar_w * 0.35)),
            fill=color,
        )
        draw.rounded_rectangle(
            (cx + gap / 2, cy - r * 0.82, cx + gap / 2 + bar_w, cy + r * 0.82),
            radius=max(1, round(bar_w * 0.35)),
            fill=color,
        )
        return
    if kind == "reset":
        draw.arc((cx - r, cy - r, cx + r, cy + r), start=45, end=330, fill=color, width=sw)
        # Arrow tip at ~330 deg (top-right)
        ax = cx + r * math.cos(math.radians(330))
        ay = cy + r * math.sin(math.radians(330))
        draw.polygon(
            [(ax + r * 0.15, ay + r * 0.35), (ax - r * 0.45, ay + r * 0.05), (ax + r * 0.25, ay - r * 0.35)],
            fill=color,
        )
        return
    if kind == "cancel":
        d = r * 0.72
        draw.line((cx - d, cy - d, cx + d, cy + d), fill=color, width=sw)
        draw.line((cx + d, cy - d, cx - d, cy + d), fill=color, width=sw)
        return
    if kind == "done" or kind == "check":
        pts = [
            (cx - r * 0.82, cy + r * 0.04),
            (cx - r * 0.22, cy + r * 0.66),
            (cx + r * 0.86, cy - r * 0.66),
        ]
        draw.line(pts, fill=color, width=sw, joint="curve")


def _draw_grip_dots(draw, x2: float, cy: float, scale_s: float, color: tuple[int, int, int, int]) -> None:
    dr = max(1.4, 1.35 * scale_s)
    dx = max(4.0, 4.2 * scale_s)
    dy = max(4.0, 4.0 * scale_s)
    for col in range(2):
        for row in (-1, 0, 1):
            px = x2 - (1 - col) * dx - dr
            py = cy + row * dy
            draw.ellipse((px - dr, py - dr, px + dr, py + dr), fill=color)


def _measure_text(draw, text: str, font) -> tuple[int, int, int, int]:
    if not text:
        return (0, 0, 0, 0)
    bbox = pil_textbbox(draw, text, font, stroke_width=0)
    return (int(bbox[0]), int(bbox[1]), int(bbox[2] - bbox[0]), int(bbox[3] - bbox[1]))


def _elide_pil_text(draw, text: str, font, max_w: int) -> str:
    if not text or max_w <= 0:
        return ""
    _, _, w, _ = _measure_text(draw, text, font)
    if w <= max_w:
        return text
    ell = "..."
    _, _, ew, _ = _measure_text(draw, ell, font)
    if ew >= max_w:
        return ell
    lo, hi = 1, len(text)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid].rstrip() + ell
        _, _, cw, _ = _measure_text(draw, cand, font)
        if cw <= max_w:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _draw_orders_milestone_bar(
    canvas,
    *,
    bar_x1: int,
    bar_y1: int,
    bar_x2: int,
    bar_y2: int,
    ratio: float,
    cnt_val: int,
    tgt_val: int,
    done_flag: bool,
    is_dark: bool,
    sc: float,
    ssaa: int = 2,
    with_sheen: bool = True,
) -> None:
    """Draw a high-contrast segmented milestone progress bar onto ``canvas``.

    Uses a rounded-pill alpha mask so tiny non-zero progress (e.g. ``2/100``)
    hugs the left end cleanly without circular pill bulging, and cuts crisp
    2-3px high-contrast divider gaps between every milestone block so segments
    are unmistakable even at ``0/100`` on Dark mode.
    """
    from PIL import Image, ImageChops, ImageDraw
    from .hud_render import parse_hex_color

    bar_w = max(1, int(bar_x2) - int(bar_x1))
    bar_h = max(1, int(bar_y2) - int(bar_y1))
    bar_r = max(2, bar_h // 2)

    # High-contrast warm unfilled track clearly lifted off the dark card (#241C16)
    track_col = (84, 69, 56, 242) if is_dark else (216, 200, 175, 245)
    track_rim = (118, 98, 80, 145) if is_dark else (182, 162, 134, 165)
    tick_col = (22, 17, 13, 255) if is_dark else (252, 247, 238, 255)

    # Build rounded-pill alpha mask matching exact track geometry
    mask = Image.new("L", (bar_w, bar_h), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle((0, 0, bar_w - 1, bar_h - 1), radius=bar_r, fill=255)

    strip = Image.new("RGBA", (bar_w, bar_h), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(strip)
    sdraw.rectangle((0, 0, bar_w - 1, bar_h - 1), fill=track_col)

    clamped_ratio = max(0.0, min(1.0, float(ratio)))
    if clamped_ratio > 0.0:
        min_fill_px = max(3, round(2.6 * sc * ssaa))
        fill_w = bar_w if clamped_ratio >= 1.0 else max(min_fill_px, round(bar_w * clamped_ratio))
        fx2 = min(bar_w, fill_w)
        stage_hex = order_progress_stage_color(cnt_val, tgt_val, is_dark, completed=done_flag)
        fill_col = parse_hex_color(stage_hex, 255)
        sdraw.rectangle((0, 0, max(0, fx2 - 1), bar_h - 1), fill=fill_col)

    # Crisp 2-3px high-contrast milestone divider gaps cutting across track & fill
    major_ticks, _minor_ticks = order_progress_milestones(tgt_val, include_minor=False)
    tick_w = max(3, round(2.2 * sc * ssaa))
    half_tw = tick_w // 2
    for frac in major_ticks:
        tx_m = round(bar_w * frac)
        if bar_r < tx_m < bar_w - bar_r:
            x_l = max(0, tx_m - half_tw)
            x_r = min(bar_w - 1, x_l + tick_w - 1)
            sdraw.rectangle((x_l, 0, x_r, bar_h - 1), fill=tick_col)

    # Clip strip cleanly to rounded-pill silhouette and add subtle outer rim
    alpha_ch = strip.getchannel("A")
    strip.putalpha(ImageChops.multiply(alpha_ch, mask))
    rim_layer = Image.new("RGBA", (bar_w, bar_h), (0, 0, 0, 0))
    rim_draw = ImageDraw.Draw(rim_layer)
    rim_draw.rounded_rectangle(
        (0, 0, bar_w - 1, bar_h - 1),
        radius=bar_r,
        outline=track_rim,
        width=max(1, round(0.7 * sc * ssaa)),
    )
    # Re-cut dividers over rim so milestone notches stay razor sharp top-to-bottom
    for frac in major_ticks:
        tx_m = round(bar_w * frac)
        if bar_r < tx_m < bar_w - bar_r:
            x_l = max(0, tx_m - half_tw)
            x_r = min(bar_w - 1, x_l + tick_w - 1)
            rim_draw.rectangle((x_l, 0, x_r, bar_h - 1), fill=(0, 0, 0, 0))
    strip.alpha_composite(rim_layer, (0, 0))
    canvas.alpha_composite(strip, (int(bar_x1), int(bar_y1)))


def render_orders_overlay_image(
    state: OrdersOverlayViewState,
    tokens: ThemeTokens | None = None,
    *,
    scale: float = 1.0,
    alt_hover: bool = False,
    hovered_button: str | None = None,
    confirm_action: str | None = None,
    asset_root: str | Path | None = None,
    locale: str = DEFAULT_LANGUAGE,
    compact: bool = False,
) -> OrdersOverlayRenderResult:
    """Render the dedicated Orders Overlay as a 2x-supersampled transparent RGBA image.

    - Minimal default view (``alt_hover=False, compact=False``): compact header + 1–3
      parallel category progress lines (real PNG fauna icons + slim bar + ``count/target``
      + ``✓`` when complete), ZERO buttons.
    - Compact single-row pill (``alt_hover=False, compact=True``): ultra-slim single-row
      capsule showing status dot + category icon(s) + slim milestone bar + ``count/target``,
      hiding the customer header row until ``Alt+Hover`` expands full controls.
    - Alt+Hover view (``alt_hover=True``): reveals compact secondary info line
      (status, active elapsed time, remaining queued count) + hover-highlighted
      state-specific action buttons with 3-second inline confirm styling.
    """
    lang = normalize_language(locale)
    tok = tokens if tokens is not None else resolve_theme("dark")
    sc = max(0.65, min(2.40, float(scale)))
    buttons = (
        resolve_overlay_buttons(
            state.mode,
            queued_count=state.queued_count,
            confirm_action=confirm_action,
            locale=lang,
        )
        if alt_hover
        else ()
    )

    is_idle = state.mode == "idle"
    use_compact_pill = bool(compact and not alt_hover and not is_idle and state.categories)
    pad_x = max(10, round(13.0 * sc))
    pad_y = max(7, round(9.0 * sc))
    header_h = max(20, round(22.0 * sc))
    row_h = max(22, round(24.0 * sc))
    row_gap = max(4, round(5.5 * sc))
    sec_h = max(15, round(17.0 * sc))
    btn_h = max(22, round(25.0 * sc))
    btn_gap = max(5, round(6.5 * sc))
    footer_h = max(14, round(16.0 * sc))
    footer_gap = max(4, round(5.0 * sc))
    footer_text = format_orders_footer_text(state.mode, state.queued_count, locale=lang)
    show_footer = bool(alt_hover or (is_idle and state.queued_count == 0))

    # Fallback pure-geometry calculation when Pillow is absent
    if not pil_available():
        if use_compact_pill:
            n_cats = max(1, len(state.categories))
            logical_w = round((72 + n_cats * 126) * sc)
            logical_h = max(30, round(34.0 * sc))
            return OrdersOverlayRenderResult(
                image=None,
                width=int(logical_w),
                height=int(logical_h),
                header_rect=(0, 0, int(logical_w), int(logical_h)),
                button_rects={},
                buttons=(),
                footer_text="",
                footer_rect=None,
            )
        logical_w = round((220 if is_idle else 264) * sc)
        btn_rects: dict[str, tuple[int, int, int, int]] = {}
        footer_rect: tuple[int, int, int, int] | None = None
        if is_idle:
            y_cur = pad_y + header_h
            if alt_hover:
                y_cur += 10 + sec_h
                if buttons:
                    y_cur += 6
                    bw = max(40, (logical_w - pad_x * 2 - btn_gap * max(0, len(buttons) - 1)) // len(buttons))
                    bx = pad_x
                    for aid, _lbl in buttons:
                        btn_rects[aid] = (bx, y_cur, bx + bw, y_cur + btn_h)
                        bx += bw + btn_gap
                    y_cur += btn_h
                y_cur += footer_gap
                footer_rect = (pad_x, y_cur, logical_w - pad_x, y_cur + footer_h)
                y_cur += footer_h
            elif show_footer:
                y_cur += footer_gap
                footer_rect = (pad_x, y_cur, logical_w - pad_x, y_cur + footer_h)
                y_cur += footer_h
            logical_h = y_cur + pad_y
        else:
            n_rows = max(1, len(state.categories))
            y_cur = pad_y + header_h + 6 + n_rows * row_h + max(0, n_rows - 1) * row_gap
            if alt_hover:
                y_cur += 8 + sec_h
                if buttons:
                    y_cur += 6
                    bw = max(40, (logical_w - pad_x * 2 - btn_gap * max(0, len(buttons) - 1)) // len(buttons))
                    bx = pad_x
                    for aid, _lbl in buttons:
                        btn_rects[aid] = (bx, y_cur, bx + bw, y_cur + btn_h)
                        bx += bw + btn_gap
                    y_cur += btn_h
                y_cur += footer_gap
                footer_rect = (pad_x, y_cur, logical_w - pad_x, y_cur + footer_h)
                y_cur += footer_h
            logical_h = y_cur + pad_y
        header_rect = (0, 0, logical_w, pad_y + header_h + 4)
        return OrdersOverlayRenderResult(
            image=None,
            width=int(logical_w),
            height=int(logical_h),
            header_rect=header_rect,
            button_rects=btn_rects,
            buttons=buttons,
            footer_text=footer_text if show_footer else "",
            footer_rect=footer_rect,
        )

    from PIL import Image, ImageDraw

    s = _SUPERSAMPLE
    is_dark = parse_hex_color(tok.surface)[0] < 128
    accent_hex = tok.accent if not is_purple_hex(tok.accent) else ("#f4ce6a" if is_dark else "#c88a2b")
    border_hex = tok.border if not is_purple_hex(tok.border) else ("#725f4e" if is_dark else "#d5c3a8")
    fg_hex = tok.foreground if not is_purple_hex(tok.foreground) else ("#fffdf7" if is_dark else "#3b2d22")
    muted_hex = tok.muted if not is_purple_hex(tok.muted) else ("#e4d6c1" if is_dark else "#7a634f")

    font_hdr = _load_pil_font(max(10, round(12.5 * sc)) * s, asset_root=asset_root, locale=lang)
    font_row = _load_pil_font(max(10, round(11.5 * sc)) * s, asset_root=asset_root, locale=lang)
    font_meta = _load_pil_font(max(9, round(10.0 * sc)) * s, asset_root=asset_root, locale=lang)
    font_btn = _load_pil_font(max(9, round(10.5 * sc)) * s, asset_root=asset_root, locale=lang)

    probe = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    pdraw = ImageDraw.Draw(probe)

    # Compact single-row pill mode (status dot + inline category icon(s) + count/target + slim milestone bar)
    if use_compact_pill:
        c_pad_x = max(9, round(11.0 * sc))
        c_pad_y = max(5, round(6.5 * sc))
        c_icon_d = max(15, round(18.0 * sc))
        c_bar_w = max(42, round((56.0 if len(state.categories) == 1 else 44.0) * sc))
        c_bar_h = max(5, round(6.0 * sc))
        c_inner_gap = max(4, round(5.5 * sc))
        c_sep_gap = max(8, round(10.0 * sc))
        dot_r_l = max(3.5, round(3.8 * sc))
        dot_block_w = round(dot_r_l * 2 + 7.0 * sc)
        chk_w_l = round(12.0 * sc)

        cat_specs: list[tuple[dict[str, Any], str, int, bool, int]] = []
        content_w = dot_block_w
        for idx, item in enumerate(state.categories):
            ptxt = str(item.get("progress_text") or f"{item.get('count', 0)}/{item.get('target', 1)}")
            _, _, tw_s, _ = _measure_text(pdraw, ptxt, font_row)
            tw_l = math.ceil(tw_s / s)
            done_flag = bool(item.get("completed", False)) or float(item.get("progress_ratio", 0.0)) >= 1.0
            seg_w = c_icon_d + c_inner_gap + c_bar_w + c_inner_gap + tw_l + (chk_w_l if done_flag else 0)
            cat_specs.append((item, ptxt, tw_l, done_flag, seg_w))
            if idx > 0:
                content_w += c_sep_gap
            content_w += seg_w

        logical_w = max(round(132 * sc), c_pad_x * 2 + content_w)
        logical_h = max(30, round(c_pad_y * 2 + max(c_icon_d, round(20.0 * sc))))

        W, H = logical_w * s, logical_h * s
        radius = H // 2
        body_alpha = 232 if is_dark else 242
        if state.mode == "completed":
            top_col = parse_hex_color("#3d3320" if is_dark else "#fbf1d8", body_alpha)
            bot_col = parse_hex_color("#2e2618" if is_dark else "#f3e3bd", body_alpha)
            rim_col = parse_hex_color("#e5b94c" if is_dark else "#c88a2b", 225)
        elif state.mode == "paused":
            top_col = parse_hex_color(tok.surface_top, body_alpha)
            bot_col = parse_hex_color(tok.surface, body_alpha)
            rim_col = parse_hex_color("#d99a3a" if is_dark else "#c07d1f", 205)
        else:
            top_col = parse_hex_color(tok.surface_top, body_alpha)
            bot_col = parse_hex_color(tok.surface, body_alpha)
            rim_col = parse_hex_color(border_hex, 188 if is_dark else 208)

        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        shell = _rounded_vertical_gradient(W, H, radius, top_col, bot_col)
        canvas.alpha_composite(shell, (0, 0))
        draw = ImageDraw.Draw(canvas)
        border_w = max(1, round((1.2 if state.mode == "completed" else 1.0) * sc * s))
        sheen_col = (255, 240, 200, 38) if is_dark else (255, 255, 255, 170)
        if W > 2 * border_w + 6 and H > 2 * border_w + 6:
            draw.rounded_rectangle(
                (border_w, border_w, W - 1 - border_w, H - 1 - border_w),
                radius=max(2, radius - border_w),
                outline=sheen_col,
                width=max(1, round(0.7 * sc * s)),
            )
        draw.rounded_rectangle((0, 0, W - 1, H - 1), radius=radius, outline=rim_col, width=border_w)

        fg_rgba = parse_hex_color(fg_hex, 255)
        green_rgba = parse_hex_color("#4ade80" if is_dark else "#1f8f4c", 255)
        amber_rgba = parse_hex_color("#f5b942" if is_dark else "#c67d14", 255)
        track_col = (24, 19, 15, 200) if is_dark else (218, 203, 180, 230)
        tick_col = (34, 27, 22, 220) if is_dark else (250, 245, 236, 225)
        tile_bg = parse_hex_color(tok.icon_tile_bg, 240)
        tile_rim = parse_hex_color(tok.icon_tile_border, 190)
        div_col = parse_hex_color(border_hex, 115 if is_dark else 145)

        cy = H / 2.0
        dot_r = dot_r_l * s
        dot_cx = c_pad_x * s + dot_r
        if state.mode == "completed":
            badge_r = max(5.5, round(5.8 * sc * s))
            badge_cx = c_pad_x * s + badge_r
            draw.ellipse((badge_cx - badge_r, cy - badge_r, badge_cx + badge_r, cy + badge_r), fill=green_rgba)
            _draw_btn_glyph(draw, "check", badge_cx, cy, badge_r * 1.4, (24, 34, 24, 255))
        else:
            dot_col = green_rgba if state.mode == "active" else amber_rgba
            draw.ellipse((dot_cx - dot_r, cy - dot_r, dot_cx + dot_r, cy + dot_r), fill=dot_col)

        cur_x = (c_pad_x + dot_block_w) * s
        bar_h_s = c_bar_h * s
        bar_r_s = max(2, bar_h_s // 2)
        icon_d_s = c_icon_d * s
        for idx, (item, ptxt, tw_l, done_flag, _seg_w) in enumerate(cat_specs):
            if idx > 0:
                sep_x = cur_x + (c_sep_gap * s) // 2
                draw.line((sep_x, round(c_pad_y * s), sep_x, H - round(c_pad_y * s)), fill=div_col, width=max(1, round(0.8 * sc * s)))
                cur_x += c_sep_gap * s

            ic_r = icon_d_s / 2.0
            ic_cx = cur_x + ic_r
            draw.ellipse(
                (ic_cx - ic_r, cy - ic_r, ic_cx + ic_r, cy + ic_r),
                fill=tile_bg,
                outline=tile_rim,
                width=max(1, round(0.8 * sc * s)),
            )
            icon_key = ORDERS_CATEGORY_ICON_KEYS.get(str(item.get("category") or ""), "fish")
            icon_path = resolve_status_category_icon(icon_key, asset_root)
            sprite = (
                _load_cached_pil_icon(icon_path, max(10, round(icon_d_s * 0.78)), normalize_bbox=True)
                if icon_path is not None
                else None
            )
            if sprite is not None:
                canvas.alpha_composite(sprite, (round(ic_cx - sprite.width / 2), round(cy - sprite.height / 2)))
            cur_x += icon_d_s + c_inner_gap * s

            bar_x1 = round(cur_x)
            bar_x2 = bar_x1 + c_bar_w * s
            bar_y1 = round(cy - bar_h_s / 2.0)
            bar_y2 = bar_y1 + bar_h_s
            ratio = max(0.0, min(1.0, float(item.get("progress_ratio", 0.0))))
            cnt_val = item.get("count", 0)
            tgt_val = item.get("target", 1)
            _draw_orders_milestone_bar(
                canvas,
                bar_x1=bar_x1,
                bar_y1=bar_y1,
                bar_x2=bar_x2,
                bar_y2=bar_y2,
                ratio=ratio,
                cnt_val=cnt_val,
                tgt_val=tgt_val,
                done_flag=done_flag,
                is_dark=is_dark,
                sc=sc,
                ssaa=s,
                with_sheen=False,
            )
            cur_x = bar_x2 + c_inner_gap * s

            px0, py0, ptw, pth = _measure_text(draw, ptxt, font_row)
            pil_draw_text(
                draw,
                (round(cur_x) - px0, round(cy - pth / 2.0) - py0),
                ptxt,
                font_row,
                fill=green_rgba if done_flag else fg_rgba,
            )
            cur_x += tw_l * s
            if done_flag:
                chk_cx = cur_x + (chk_w_l * s) / 2.0
                _draw_btn_glyph(draw, "check", chk_cx, cy, round(10.0 * sc * s), green_rgba)
                cur_x += chk_w_l * s

        final_img = canvas.resize((logical_w, logical_h), Image.Resampling.LANCZOS)
        return OrdersOverlayRenderResult(
            image=final_img,
            width=int(logical_w),
            height=int(logical_h),
            header_rect=(0, 0, int(logical_w), int(logical_h)),
            button_rects={},
            buttons=(),
            footer_text="",
            footer_rect=None,
        )

    # Measure button row width if Alt+Hovering
    btn_icon_sz = max(9, round(10.5 * sc))
    btn_pad_x = max(8, round(10.0 * sc))
    btn_inner_gap = max(4, round(5.0 * sc))
    measured_btn_widths: list[tuple[str, str, int]] = []
    total_btn_w = 0
    for aid, lbl in buttons:
        _, _, tw_s, _ = _measure_text(pdraw, lbl, font_btn)
        bw = btn_pad_x * 2 + btn_icon_sz + btn_inner_gap + math.ceil(tw_s / s)
        measured_btn_widths.append((aid, lbl, bw))
        total_btn_w += bw
    if len(measured_btn_widths) > 1:
        total_btn_w += btn_gap * (len(measured_btn_widths) - 1)

    # Build header & secondary text strings
    if is_idle:
        if state.queued_count > 0:
            header_title = i18n_t("orders.overlay_idle_queued", lang, count=state.queued_count)
        else:
            header_title = i18n_t("tabs.orders", lang)
        header_code = ""
        header_suffix = ""
    else:
        header_code = state.order_code or "#001"
        header_title = state.customer_name or ""
        header_suffix = f" ({state.batch_label})" if state.batch_label else ""

    status_key = {
        "active": "orders.status_active",
        "paused": "orders.status_paused",
        "completed": "orders.status_completed",
        "idle": "orders.status_idle",
    }.get(state.mode, "orders.status_idle")
    status_label = i18n_t(status_key, lang)
    elapsed_str = format_elapsed_hms(state.elapsed_seconds)
    if is_idle:
        secondary_line = i18n_t("orders.overlay_idle_hint", lang)
    else:
        secondary_line = f"{status_label} · {elapsed_str}"

    # Measure minimal completed hint when completed & not hovering
    completed_hint_text = (
        i18n_t("orders.overlay_completed_hint", lang)
        if (state.mode == "completed" and not alt_hover)
        else ""
    )

    _, _, fw_s, _ = _measure_text(pdraw, footer_text, font_meta)
    footer_needed_w = pad_x * 2 + round(12 * sc) + math.ceil(fw_s / s) + 6

    # Compute logical card width cleanly
    if is_idle:
        _, _, hw_s, _ = _measure_text(pdraw, header_title, font_hdr)
        base_w = pad_x * 2 + round(16 * sc) + math.ceil(hw_s / s) + round(18 * sc)
        if show_footer:
            base_w = max(base_w, footer_needed_w)
        if alt_hover:
            _, _, sw_s, _ = _measure_text(pdraw, secondary_line, font_meta)
            base_w = max(base_w, pad_x * 2 + math.ceil(sw_s / s) + 8, pad_x * 2 + total_btn_w)
        logical_w = max(round(176 * sc), min(round(340 * sc), base_w))
    else:
        min_active_w = round(238 * sc)
        max_active_w = round(360 * sc)
        hdr_full = (
            f"{header_code} · {header_title}{header_suffix}"
            if header_title
            else f"{header_code}{header_suffix}"
        )
        _, _, hw_s, _ = _measure_text(pdraw, hdr_full, font_hdr)
        needed_w = max(min_active_w, pad_x * 2 + round(18 * sc) + math.ceil(hw_s / s) + round(22 * sc))
        if alt_hover:
            _, _, sw_s, _ = _measure_text(pdraw, secondary_line, font_meta)
            needed_w = max(needed_w, pad_x * 2 + math.ceil(sw_s / s) + 6, pad_x * 2 + total_btn_w, footer_needed_w)
        elif completed_hint_text:
            _, _, cw_s, _ = _measure_text(pdraw, completed_hint_text, font_meta)
            needed_w = max(needed_w, pad_x * 2 + math.ceil(cw_s / s) + 6)
        logical_w = min(max_active_w, needed_w)

    # Compute logical card height cleanly
    y_cursor = pad_y + header_h
    cat_list = state.categories
    cat_top = y_cursor + max(5, round(6.5 * sc))
    if not is_idle:
        n_rows = max(1, len(cat_list))
        y_cursor = cat_top + n_rows * row_h + max(0, n_rows - 1) * row_gap
        if completed_hint_text:
            y_cursor += max(4, round(5.0 * sc)) + sec_h

    divider_y: int | None = None
    sec_top: int | None = None
    btn_top: int | None = None
    footer_top: int | None = None
    if alt_hover:
        divider_y = y_cursor + max(5, round(6.0 * sc))
        sec_top = divider_y + max(4, round(5.0 * sc))
        y_cursor = sec_top + sec_h
        if measured_btn_widths:
            btn_top = y_cursor + max(5, round(6.5 * sc))
            y_cursor = btn_top + btn_h
        footer_top = y_cursor + footer_gap
        y_cursor = footer_top + footer_h
    elif show_footer:
        # Idle empty card (no active order & no queued orders): always show clear empty state
        footer_top = y_cursor + footer_gap
        y_cursor = footer_top + footer_h

    logical_h = y_cursor + pad_y

    # Allocate 2x-supersampled canvas
    W, H = logical_w * s, logical_h * s
    radius = min(H // 2, round(14.0 * sc * s))
    body_alpha = 232 if is_dark else 242

    if state.mode == "completed":
        top_col = parse_hex_color("#3d3320" if is_dark else "#fbf1d8", body_alpha)
        bot_col = parse_hex_color("#2e2618" if is_dark else "#f3e3bd", body_alpha)
        rim_col = parse_hex_color("#e5b94c" if is_dark else "#c88a2b", 225)
    elif state.mode == "paused":
        top_col = parse_hex_color(tok.surface_top, body_alpha)
        bot_col = parse_hex_color(tok.surface, body_alpha)
        rim_col = parse_hex_color("#d99a3a" if is_dark else "#c07d1f", 205)
    else:
        top_col = parse_hex_color(tok.surface_top, body_alpha)
        bot_col = parse_hex_color(tok.surface, body_alpha)
        rim_col = parse_hex_color(
            accent_hex if alt_hover else border_hex,
            215 if alt_hover else (188 if is_dark else 208),
        )

    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    shell = _rounded_vertical_gradient(W, H, radius, top_col, bot_col)
    canvas.alpha_composite(shell, (0, 0))
    draw = ImageDraw.Draw(canvas)

    border_w = max(1, round((1.25 if (alt_hover or state.mode == "completed") else 1.0) * sc * s))
    sheen_col = (255, 240, 200, 38) if is_dark else (255, 255, 255, 170)
    inset = border_w
    if W > 2 * inset + 6 and H > 2 * inset + 6:
        draw.rounded_rectangle(
            (inset, inset, W - 1 - inset, H - 1 - inset),
            radius=max(2, radius - inset),
            outline=sheen_col,
            width=max(1, round(0.7 * sc * s)),
        )
    draw.rounded_rectangle(
        (0, 0, W - 1, H - 1),
        radius=radius,
        outline=rim_col,
        width=border_w,
    )

    fg_rgba = parse_hex_color(fg_hex, 255)
    muted_rgba = parse_hex_color(muted_hex, 232)
    accent_rgba = parse_hex_color(accent_hex, 255)
    green_rgba = parse_hex_color("#4ade80" if is_dark else "#1f8f4c", 255)
    amber_rgba = parse_hex_color("#f5b942" if is_dark else "#c67d14", 255)

    # Header row
    hdr_cy = (pad_y + header_h / 2.0) * s
    dot_r = max(3.5, round(3.8 * sc * s))
    dot_cx = pad_x * s + dot_r
    if state.mode == "active":
        dot_col = green_rgba
    elif state.mode == "paused":
        dot_col = amber_rgba
    elif state.mode == "completed":
        dot_col = accent_rgba
    else:
        dot_col = parse_hex_color(muted_hex, 175)

    if state.mode == "completed":
        badge_r = max(6.0, round(6.5 * sc * s))
        badge_cx = pad_x * s + badge_r
        draw.ellipse(
            (badge_cx - badge_r, hdr_cy - badge_r, badge_cx + badge_r, hdr_cy + badge_r),
            fill=green_rgba,
        )
        _draw_btn_glyph(draw, "check", badge_cx, hdr_cy, badge_r * 1.4, (24, 34, 24, 255))
        tx = int(badge_cx + badge_r + round(6.5 * sc * s))
    else:
        draw.ellipse((dot_cx - dot_r, hdr_cy - dot_r, dot_cx + dot_r, hdr_cy + dot_r), fill=dot_col)
        tx = int(dot_cx + dot_r + round(6.5 * sc * s))

    right_reserve = round(18.0 * sc * s) if alt_hover else 0
    max_hdr_text_w = max(20, W - pad_x * s - right_reserve - tx)

    if is_idle:
        elided = _elide_pil_text(draw, header_title, font_hdr, max_hdr_text_w)
        bx0, by0, _bw, bh = _measure_text(draw, elided, font_hdr)
        pil_draw_text(draw, (tx - bx0, round(hdr_cy - bh / 2.0) - by0), elided, font_hdr, fill=fg_rgba)
    else:
        # Order code in warm honey-gold, followed by optional " · Customer"
        bx0, by0, code_w, code_h = _measure_text(draw, header_code, font_hdr)
        pil_draw_text(draw, (tx - bx0, round(hdr_cy - code_h / 2.0) - by0), header_code, font_hdr, fill=accent_rgba)
        tx += code_w
        rest = (f" · {header_title}" if header_title else "") + header_suffix
        if rest:
            rem_w = max(0, W - pad_x * s - right_reserve - tx)
            elided_rest = _elide_pil_text(draw, rest, font_hdr, rem_w)
            if elided_rest:
                rx0, ry0, _rw, rh = _measure_text(draw, elided_rest, font_hdr)
                pil_draw_text(draw, (tx - rx0, round(hdr_cy - rh / 2.0) - ry0), elided_rest, font_hdr, fill=fg_rgba)

    if alt_hover:
        _draw_grip_dots(draw, W - pad_x * s, hdr_cy, sc * s, parse_hex_color(muted_hex, 165))

    header_rect = (0, 0, logical_w, pad_y + header_h + 4)

    # Category progress lines (1–3 parallel independent categories)
    if not is_idle and cat_list:
        icon_tile_d = max(16, round(19.0 * sc * s))
        bar_h_s = max(7, round(7.5 * sc * s))
        bar_r_s = max(3, bar_h_s // 2)
        track_col = (24, 19, 15, 200) if is_dark else (218, 203, 180, 230)
        tick_col = (34, 27, 22, 220) if is_dark else (250, 245, 236, 225)
        tile_bg = parse_hex_color(tok.icon_tile_bg, 240)
        tile_rim = parse_hex_color(tok.icon_tile_border, 190)

        # Pre-measure widest count/target label so all progress bars align right cleanly
        max_cnt_w = 0
        for item in cat_list:
            ptxt = str(item.get("progress_text") or f"{item.get('count', 0)}/{item.get('target', 1)}")
            _, _, tw, _ = _measure_text(draw, ptxt, font_row)
            max_cnt_w = max(max_cnt_w, tw)
        check_slot_w = round(14.0 * sc * s)
        cnt_block_w = max_cnt_w + check_slot_w

        for idx, item in enumerate(cat_list):
            ry_top = (cat_top + idx * (row_h + row_gap)) * s
            rcy = ry_top + (row_h * s) / 2.0

            # Real PNG fauna icon inside cozy circular tile
            ic_cx = pad_x * s + icon_tile_d / 2.0
            ic_r = icon_tile_d / 2.0
            draw.ellipse(
                (ic_cx - ic_r, rcy - ic_r, ic_cx + ic_r, rcy + ic_r),
                fill=tile_bg,
                outline=tile_rim,
                width=max(1, round(0.8 * sc * s)),
            )
            icon_key = ORDERS_CATEGORY_ICON_KEYS.get(str(item.get("category") or ""), "fish")
            icon_path = resolve_status_category_icon(icon_key, asset_root)
            sprite = (
                _load_cached_pil_icon(icon_path, max(10, round(icon_tile_d * 0.78)), normalize_bbox=True)
                if icon_path is not None
                else None
            )
            if sprite is not None:
                canvas.alpha_composite(
                    sprite,
                    (round(ic_cx - sprite.width / 2), round(rcy - sprite.height / 2)),
                )

            # Milestone-segmented & stage-colored progress bar between icon and count/target
            bar_x1 = round(ic_cx + ic_r + round(7.5 * sc * s))
            bar_x2 = W - pad_x * s - cnt_block_w - round(7.5 * sc * s)
            bar_y1 = round(rcy - bar_h_s / 2.0)
            bar_y2 = bar_y1 + bar_h_s
            if bar_x2 > bar_x1 + 12:
                ratio = max(0.0, min(1.0, float(item.get("progress_ratio", 0.0))))
                cnt_val = item.get("count", 0)
                tgt_val = item.get("target", 1)
                done_flag = bool(item.get("completed", False)) or ratio >= 1.0
                _draw_orders_milestone_bar(
                    canvas,
                    bar_x1=bar_x1,
                    bar_y1=bar_y1,
                    bar_x2=bar_x2,
                    bar_y2=bar_y2,
                    ratio=ratio,
                    cnt_val=cnt_val,
                    tgt_val=tgt_val,
                    done_flag=done_flag,
                    is_dark=is_dark,
                    sc=sc,
                    ssaa=s,
                    with_sheen=True,
                )

            # Right-aligned count/target + completion checkmark
            ptxt = str(item.get("progress_text") or f"{item.get('count', 0)}/{item.get('target', 1)}")
            done_flag = bool(item.get("completed", False))
            px0, py0, ptw, pth = _measure_text(draw, ptxt, font_row)
            text_right = W - pad_x * s - check_slot_w
            pil_draw_text(
                draw,
                (text_right - ptw - px0, round(rcy - pth / 2.0) - py0),
                ptxt,
                font_row,
                fill=green_rgba if done_flag else fg_rgba,
            )
            if done_flag:
                chk_cx = W - pad_x * s - check_slot_w / 2.0 + round(1.5 * sc * s)
                _draw_btn_glyph(draw, "check", chk_cx, rcy, round(11.0 * sc * s), green_rgba)

    # Minimal completed hint line (when completed and not Alt+Hovering)
    if completed_hint_text:
        hint_y = (y_cursor - sec_h) * s + (sec_h * s) / 2.0
        elided_hint = _elide_pil_text(draw, completed_hint_text, font_meta, W - pad_x * 2 * s)
        hx0, hy0, _hw, hh = _measure_text(draw, elided_hint, font_meta)
        pil_draw_text(
            draw,
            (pad_x * s - hx0, round(hint_y - hh / 2.0) - hy0),
            elided_hint,
            font_meta,
            fill=accent_rgba,
        )

    # Alt+Hover secondary info line + action button row
    button_rects: dict[str, tuple[int, int, int, int]] = {}
    if alt_hover and divider_y is not None and sec_top is not None:
        div_col = parse_hex_color(border_hex, 115 if is_dark else 145)
        draw.line(
            (pad_x * s, divider_y * s, W - pad_x * s, divider_y * s),
            fill=div_col,
            width=max(1, round(0.8 * sc * s)),
        )
        sec_cy = (sec_top + sec_h / 2.0) * s
        elided_sec = _elide_pil_text(draw, secondary_line, font_meta, W - pad_x * 2 * s)
        sx0, sy0, _sw, sh = _measure_text(draw, elided_sec, font_meta)
        pil_draw_text(
            draw,
            (pad_x * s - sx0, round(sec_cy - sh / 2.0) - sy0),
            elided_sec,
            font_meta,
            fill=muted_rgba,
        )

        if measured_btn_widths and btn_top is not None:
            # Distribute available width evenly if card is slightly wider than buttons sum
            avail_btn_w = logical_w - pad_x * 2
            extra = max(0, avail_btn_w - total_btn_w)
            per_extra = extra // len(measured_btn_widths) if measured_btn_widths else 0
            bx = pad_x
            for idx, (aid, lbl, bw_base) in enumerate(measured_btn_widths):
                bw = bw_base + per_extra
                if idx == len(measured_btn_widths) - 1 and bx + bw < logical_w - pad_x:
                    bw = min(bw + 4, logical_w - pad_x - bx)
                x1, y1, x2, y2 = bx, btn_top, bx + bw, btn_top + btn_h
                button_rects[aid] = (int(x1), int(y1), int(x2), int(y2))
                bx = x2 + btn_gap

                is_hovered = hovered_button == aid
                is_confirm = confirm_action == aid
                is_primary = aid in ("start", "resume", "next")

                if is_confirm:
                    bfill = parse_hex_color("#c94a38" if is_dark else "#d64535", 242)
                    brim = parse_hex_color("#ff9b8a" if is_dark else "#9c261b", 250)
                    bfg = (255, 250, 245, 255)
                elif is_primary:
                    bfill = parse_hex_color(
                        ("#f9dc84" if is_hovered else accent_hex)
                        if is_dark
                        else ("#f7d162" if is_hovered else "#f4c84c"),
                        245,
                    )
                    brim = parse_hex_color("#fff0b5" if is_hovered else "#c9962c", 235)
                    bfg = parse_hex_color("#2a1d11", 255)
                elif aid == "cancel":
                    bfill = parse_hex_color(
                        ("#6b342d" if is_hovered else "#4a2c26")
                        if is_dark
                        else ("#f6cbc6" if is_hovered else "#f8e0dc"),
                        235,
                    )
                    brim = parse_hex_color("#e07c70" if is_hovered else "#8c4a40", 215)
                    bfg = parse_hex_color("#ffd2cc" if is_dark else "#8e251c", 255)
                else:
                    bfill = parse_hex_color(
                        ("#59493b" if is_hovered else tok.surface_alt)
                        if is_dark
                        else ("#e6d8be" if is_hovered else tok.surface_alt),
                        235,
                    )
                    brim = parse_hex_color(accent_hex if is_hovered else border_hex, 230 if is_hovered else 190)
                    bfg = fg_rgba

                r_btn = (btn_h * s) // 2
                draw.rounded_rectangle(
                    (x1 * s, y1 * s, x2 * s, y2 * s),
                    radius=r_btn,
                    fill=bfill,
                    outline=brim,
                    width=max(1, round((1.2 if is_hovered or is_confirm else 0.9) * sc * s)),
                )

                # Center glyph + text inside button
                _, _, ltw_s, lth_s = _measure_text(draw, lbl, font_btn)
                ic_s = btn_icon_sz * s
                igap_s = btn_inner_gap * s
                content_w = ic_s + igap_s + ltw_s
                start_x = (x1 * s) + ((x2 - x1) * s - content_w) / 2.0
                bcy = (y1 * s + y2 * s) / 2.0
                _draw_btn_glyph(draw, aid, start_x + ic_s / 2.0, bcy, ic_s, bfg)
                lx0, ly0, _, _ = _measure_text(draw, lbl, font_btn)
                pil_draw_text(
                    draw,
                    (round(start_x + ic_s + igap_s) - lx0, round(bcy - lth_s / 2.0) - ly0),
                    lbl,
                    font_btn,
                    fill=bfg,
                )

    # Clear compact remaining-orders / empty-state footer strictly below action buttons
    footer_rect: tuple[int, int, int, int] | None = None
    if show_footer and footer_top is not None:
        footer_rect = (int(pad_x), int(footer_top), int(logical_w - pad_x), int(footer_top + footer_h))
        f_cy = (footer_top + footer_h / 2.0) * s
        f_dot_r = max(2.2, round(2.5 * sc * s))
        f_dot_cx = pad_x * s + f_dot_r
        f_dot_col = accent_rgba if state.queued_count > 0 else parse_hex_color(muted_hex, 165)
        draw.ellipse(
            (f_dot_cx - f_dot_r, f_cy - f_dot_r, f_dot_cx + f_dot_r, f_cy + f_dot_r),
            fill=f_dot_col,
        )
        f_tx = int(f_dot_cx + f_dot_r + round(5.5 * sc * s))
        elided_footer = _elide_pil_text(draw, footer_text, font_meta, max(20, W - pad_x * s - f_tx))
        fx0, fy0, _ftw, fth = _measure_text(draw, elided_footer, font_meta)
        f_text_col = accent_rgba if state.queued_count > 0 else muted_rgba
        pil_draw_text(
            draw,
            (f_tx - fx0, round(f_cy - fth / 2.0) - fy0),
            elided_footer,
            font_meta,
            fill=f_text_col,
        )

    final_img = canvas.resize((logical_w, logical_h), Image.Resampling.LANCZOS)
    return OrdersOverlayRenderResult(
        image=final_img,
        width=int(logical_w),
        height=int(logical_h),
        header_rect=header_rect,
        button_rects=button_rects,
        buttons=buttons,
        footer_text=footer_text if show_footer else "",
        footer_rect=footer_rect,
    )


__all__ = [
    "CONFIRMABLE_ACTIONS",
    "CONFIRM_TIMEOUT_SECONDS",
    "ORDER_PROGRESS_STAGE_COLORS",
    "order_progress_milestones",
    "order_progress_stage_color",
    "DEFAULT_ORDERS_ANCHOR_Y_RATIO",
    "DRAG_THRESHOLD_PX",
    "ORDERS_CATEGORY_ICON_KEYS",
    "OrdersOverlayController",
    "OrdersOverlayRenderResult",
    "OrdersOverlayViewState",
    "build_orders_overlay_view_state",
    "clamp_orders_overlay_pos",
    "format_elapsed_hms",
    "format_orders_footer_text",
    "plan_orders_overlay_rect",
    "render_orders_overlay_image",
    "resolve_overlay_buttons",
    "screen_pos_to_orders_rel",
]
