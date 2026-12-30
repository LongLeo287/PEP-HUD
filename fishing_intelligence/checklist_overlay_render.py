# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Pure-data state machine, zero-collision geometry, and 2x PIL renderer for Checklist Daily Overlay.

Strictly independent of Tkinter and Win32 HWNDs so state transitions (5-minute
pre-reset compact blur -> 06:00 reveal scale-out -> Alt+Click checkmark +
strikethrough 3-5s grace fade -> 100% auto-hide), zero-OCR-ROI-overlap geometry,
and 15-language PIL rendering can be tested deterministically with 0% GPU.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any, Sequence

from .daily_checklist import (
    ChecklistOverlayItem,
    PRE_RESET_ALERT_WINDOW_SECONDS,
    format_countdown_mmss,
)
from .hud_render import (
    HUD_UNIFIED_SURFACE_ALPHA_DARK,
    HUD_UNIFIED_SURFACE_ALPHA_LIGHT,
    _downscale_2x_rgba,
    _load_pil_font,
    _rounded_vertical_gradient,
    hud_edge_margin_px,
    parse_hex_color,
    pil_available,
    pil_draw_text,
    pil_textbbox,
    safe_bottom_margin,
    safe_left_margin,
    safe_right_bottom_y,
    safe_right_margin,
    safe_right_top_y,
    stack_gap_px,
)
from .i18n import DEFAULT_LANGUAGE, normalize_language, t as i18n_t
from .orders_overlay_render import (
    orders_pos_in_top_right_zone,
    top_right_orders_safe_y_min,
)
from .ui_theme import ThemeTokens, resolve_theme


_SUPERSAMPLE: int = 2
_CHECKLIST_BLUR_BASE_CACHE: dict[tuple[Any, ...], Any] = {}
CHECKLIST_DOCK_MODES: tuple[str, ...] = ("right", "left")
DEFAULT_CHECKLIST_DOCK_MODE: str = "right"
MAX_VISIBLE_CHECKLIST_ROWS: int = 5
RIGHT_STACK_TOP_Y_RATIO: float = 0.16
RIGHT_STACK_TOP_MENU_RATIO: float = 0.16
RIGHT_STACK_TAB_WHEEL_TOP_RATIO: float = 0.74
RIGHT_STACK_GAP_BASE_PX: int = 12
CHECKLIST_FADE_DELAY_OPTIONS: tuple[int, ...] = (3, 4, 5)
DEFAULT_CHECKLIST_FADE_DELAY_SECONDS: int = 4
RESET_REVEAL_ANIM_SECONDS: float = 0.28


@dataclass(frozen=True, slots=True)
class ChecklistOverlayViewState:
    """Presentation state resolved for one tick of the Checklist Daily Overlay."""

    mode: str
    items: tuple[ChecklistOverlayItem, ...] = ()
    seconds_to_reset: int = 0
    daily_period_key: str = ""
    reveal_progress: float = 1.0
    compact_blur: bool = False
    show_countdown: bool = False
    countdown_urgent: bool = False
    remaining_count: int = 0
    total_pinned_count: int = 0


@dataclass(frozen=True, slots=True)
class ChecklistOverlayRenderResult:
    """Rendered RGBA image and client-relative hit rectangles for Checklist Overlay."""

    image: Any
    width: int
    height: int
    header_rect: tuple[int, int, int, int]
    item_rects: dict[str, tuple[int, int, int, int]]
    peek_rect: tuple[int, int, int, int] | None = None
    columns: int = 1
    rendered_strings: tuple[str, ...] = ()


def normalize_checklist_dock_mode(value: object) -> str:
    raw = str(value or "").strip().casefold()
    return raw if raw in CHECKLIST_DOCK_MODES else DEFAULT_CHECKLIST_DOCK_MODE


def normalize_checklist_fade_delay(value: object) -> int:
    if isinstance(value, bool) or value is None:
        return DEFAULT_CHECKLIST_FADE_DELAY_SECONDS
    try:
        parsed = int(round(float(value)))
    except (TypeError, ValueError):
        return DEFAULT_CHECKLIST_FADE_DELAY_SECONDS
    if parsed in CHECKLIST_FADE_DELAY_OPTIONS:
        return parsed
    return min(CHECKLIST_FADE_DELAY_OPTIONS, key=lambda opt: abs(opt - parsed))


def resolve_checklist_overlay_state(
    *,
    visible_items: Sequence[ChecklistOverlayItem],
    all_pinned_items: Sequence[ChecklistOverlayItem],
    seconds_to_reset: int,
    daily_period_key: str,
    overlay_enabled: bool = True,
    pre_reset_alert_enabled: bool = True,
    peek_override: bool = False,
    reveal_progress: float = 1.0,
) -> ChecklistOverlayViewState:
    """Resolve the exact 4-state Checklist Daily Overlay state machine.

    - State 1 (``pre_reset_blur``): ``0 < seconds_to_reset <= 300`` and
      ``pre_reset_alert_enabled`` and not ``peek_override`` -> compact blurred
      card with crisp 5-minute countdown layered on top.
    - State 2 (``reset_reveal``): right after ``06:00`` rollover while
      ``0.0 <= reveal_progress < 1.0`` -> countdown hidden, sharp card smoothly
      scales out to the full daily list.
    - State 3 (``active``): normal sharp checklist showing incomplete items plus
      recently completed items still in their 3-5s checkmark/strikethrough fade.
    - State 4 (``hidden``): 100% of overlay items completed & faded out (outside
      the 5-minute pre-reset window), OR overlay disabled outside pre-reset alert.
    """
    sec = max(0, int(seconds_to_reset))
    in_pre_reset = pre_reset_alert_enabled and (0 < sec <= PRE_RESET_ALERT_WINDOW_SECONDS)
    vis = tuple(visible_items)
    all_pin = tuple(all_pinned_items)
    rem_cnt = sum(1 for it in all_pin if not it.completed)

    if in_pre_reset and not peek_override:
        preview_items = vis if vis else all_pin
        return ChecklistOverlayViewState(
            mode="pre_reset_blur",
            items=preview_items[:4],
            seconds_to_reset=sec,
            daily_period_key=daily_period_key,
            reveal_progress=0.0,
            compact_blur=True,
            show_countdown=True,
            countdown_urgent=sec <= 60,
            remaining_count=rem_cnt,
            total_pinned_count=len(all_pin),
        )

    if not overlay_enabled and not (in_pre_reset and peek_override):
        return ChecklistOverlayViewState(
            mode="hidden",
            items=(),
            seconds_to_reset=sec,
            daily_period_key=daily_period_key,
            reveal_progress=1.0,
            remaining_count=rem_cnt,
            total_pinned_count=len(all_pin),
        )

    if not vis:
        return ChecklistOverlayViewState(
            mode="hidden",
            items=(),
            seconds_to_reset=sec,
            daily_period_key=daily_period_key,
            reveal_progress=1.0,
            remaining_count=0,
            total_pinned_count=len(all_pin),
        )

    rev = max(0.0, min(1.0, float(reveal_progress)))
    if rev < 1.0:
        return ChecklistOverlayViewState(
            mode="reset_reveal",
            items=vis,
            seconds_to_reset=sec,
            daily_period_key=daily_period_key,
            reveal_progress=rev,
            compact_blur=False,
            show_countdown=False,
            countdown_urgent=False,
            remaining_count=rem_cnt,
            total_pinned_count=len(all_pin),
        )

    return ChecklistOverlayViewState(
        mode="active",
        items=vis,
        seconds_to_reset=sec,
        daily_period_key=daily_period_key,
        reveal_progress=1.0,
        compact_blur=False,
        show_countdown=False,
        countdown_urgent=False,
        remaining_count=rem_cnt,
        total_pinned_count=len(all_pin),
    )


def should_show_checklist_overlay(
    view_state: ChecklistOverlayViewState,
    *,
    hotkey_hidden: bool = False,
    stopped: bool = False,
    gameplay_ok: bool = True,
    status_gate_ok: bool = True,
    fading_out: bool = False,
    non_gameplay_state: bool = False,
    precision_farming_mode: bool = False,
    focus_lost: bool = False,
    target_lost: bool = False,
) -> bool:
    """Enforce the exact same visibility/hiding contract as Status Bar & Orders Overlay."""
    if view_state.mode == "hidden":
        return False
    if (
        hotkey_hidden
        or stopped
        or not gameplay_ok
        or not status_gate_ok
        or fading_out
        or non_gameplay_state
        or precision_farming_mode
        or focus_lost
        or target_lost
    ):
        return False
    return True


def compute_left_corridor_bounds(
    client_width: int,
    client_height: int,
    *,
    scale: float,
    top_left_menu_bottom: int | None = None,
    banner_stack_top: int | None = None,
    top_center_left: int | None = None,
) -> tuple[int, int, int, int]:
    """Return safe ``(left, top, max_width, max_height)`` in client coords for Left Upper-Mid Dock.

    Mathematically guarantees 0px intersection with:
    - ``top_left_menu`` (above)
    - Left 2-slot Catch/Gather Banner OCR stack (below)
    - ``top_center_icons`` / center playfield (right)
    across both ``1920x1080`` (16:9) and ``1024x768`` (4:3).
    """
    sw = max(320, int(client_width))
    sh = max(240, int(client_height))
    s = max(0.55, float(scale))
    margin = max(6, round(10 * s))
    gap = stack_gap_px(s)

    default_tl_bottom = min(round(108 * s), sh // 4)
    y_top = max(margin, (int(top_left_menu_bottom) if top_left_menu_bottom is not None else default_tl_bottom) + gap)

    default_banner_top = round(sh * 0.435)
    y_bottom = min(
        sh - safe_bottom_margin(sh),
        (int(banner_stack_top) if banner_stack_top is not None else default_banner_top) - gap,
    )
    max_h = max(48, y_bottom - y_top)

    x_left = safe_left_margin(sw)
    max_w_cap = max(180, round(sw * 0.45) - x_left)
    if top_center_left is not None and top_center_left > x_left + 180:
        max_w_cap = min(max_w_cap, max(180, int(top_center_left) - x_left - gap))
    return x_left, y_top, max_w_cap, max_h


def _checklist_visible_bounds(
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    ox, oy = int(client_origin[0]), int(client_origin[1])
    if scene_rect is not None and scene_rect[2] > 0 and scene_rect[3] > 0:
        min_x = ox + int(scene_rect[0])
        min_y = oy + int(scene_rect[1])
        max_r = min_x + int(scene_rect[2])
        max_b = min_y + int(scene_rect[3])
    else:
        min_x, min_y = ox, oy
        max_r, max_b = ox + int(client_width), oy + int(client_height)

    if work_rect is not None and work_rect[2] > 0 and work_rect[3] > 0:
        min_x = max(min_x, int(work_rect[0]))
        min_y = max(min_y, int(work_rect[1]))
        max_r = min(max_r, int(work_rect[0]) + int(work_rect[2]))
        max_b = min(max_b, int(work_rect[1]) + int(work_rect[3]))
    return min_x, min_y, max(min_x + 1, max_r), max(min_y + 1, max_b)


def clamp_checklist_overlay_pos(
    x: int,
    y: int,
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    card_width: int,
    card_height: int,
    scale: float,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
    top_right_menu_bottom: int | None = None,
) -> tuple[int, int]:
    """Clamp Checklist Overlay screen coordinates cleanly inside the visible game client area."""
    _ox, oy = int(client_origin[0]), int(client_origin[1])
    min_x, min_y, max_r, max_b = _checklist_visible_bounds(
        client_origin=client_origin,
        client_width=client_width,
        client_height=client_height,
        scene_rect=scene_rect,
        work_rect=work_rect,
    )
    sc = max(0.55, float(scale))
    vis_w = max(1, max_r - min_x)
    vis_h = max(1, max_b - min_y)
    lo_x = min_x + safe_left_margin(vis_w)
    hi_x = max(lo_x, max_r - int(card_width) - hud_edge_margin_px(vis_h))
    lo_y = min_y + max(10, round(10.0 * sc))
    hi_y = max(lo_y, max_b - int(card_height) - safe_bottom_margin(vis_h))
    cx = max(lo_x, min(hi_x, int(x)))
    cy = max(lo_y, min(hi_y, int(y)))
    if orders_pos_in_top_right_zone(cx, int(card_width), min_x, vis_w):
        safe_min_y = min(
            hi_y,
            top_right_orders_safe_y_min(
                min_y,
                vis_h,
                top_right_menu_bottom=top_right_menu_bottom,
                oy=oy,
                scale=sc,
            ),
        )
        if cy < safe_min_y:
            cy = int(safe_min_y)
    return cx, cy


def screen_pos_to_checklist_rel(
    x: int,
    y: int,
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    card_width: int,
    card_height: int,
    scale: float,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
    top_right_menu_bottom: int | None = None,
) -> tuple[float, float]:
    cx, cy = clamp_checklist_overlay_pos(
        x,
        y,
        client_origin=client_origin,
        client_width=client_width,
        client_height=client_height,
        card_width=card_width,
        card_height=card_height,
        scale=scale,
        scene_rect=scene_rect,
        work_rect=work_rect,
        top_right_menu_bottom=top_right_menu_bottom,
    )
    min_x, min_y, max_r, max_b = _checklist_visible_bounds(
        client_origin=client_origin,
        client_width=client_width,
        client_height=client_height,
        scene_rect=scene_rect,
        work_rect=work_rect,
    )
    sc = max(0.55, float(scale))
    vis_w = max(1, max_r - min_x)
    vis_h = max(1, max_b - min_y)
    lo_x = min_x + safe_left_margin(vis_w)
    hi_x = max(lo_x, max_r - int(card_width) - hud_edge_margin_px(vis_h))
    lo_y = min_y + max(10, round(10.0 * sc))
    hi_y = max(lo_y, max_b - int(card_height) - safe_bottom_margin(vis_h))
    span_x = max(1, hi_x - lo_x)
    span_y = max(1, hi_y - lo_y)
    return (
        round(max(0.0, min(1.0, (cx - lo_x) / span_x)), 4),
        round(max(0.0, min(1.0, (cy - lo_y) / span_y)), 4),
    )


def compute_right_stack_checklist_bounds(
    client_width: int,
    client_height: int,
    *,
    scale: float,
    orders_bottom: int | None = None,
    top_right_menu_bottom: int | None = None,
    tab_wheel_top: int | None = None,
    activity_reserve_height: int = 0,
) -> tuple[int, int, int]:
    """Compute ``(max_width, y_top, max_height)`` for Slot 2 Checklist on the right edge."""
    sw = max(320, int(client_width))
    sh = max(240, int(client_height))
    s = max(0.55, float(scale))
    gap = stack_gap_px(s)
    tr_bottom = (int(top_right_menu_bottom) + gap) if top_right_menu_bottom is not None else safe_right_top_y(sh)
    top_anchor = max(tr_bottom, safe_right_top_y(sh))
    y_top = (int(orders_bottom) + gap) if orders_bottom is not None else top_anchor
    bottom_cap = safe_right_bottom_y(sh)
    if tab_wheel_top is not None:
        bottom_cap = min(bottom_cap, int(tab_wheel_top))
    safe_bottom = bottom_cap - gap
    act_res = max(0, int(activity_reserve_height))
    if act_res > 0:
        safe_bottom -= act_res + gap
    max_h = max(48, safe_bottom - y_top)
    max_w = min(max(200, round(244 * s)), max(200, round(sw * 0.34)))
    return max_w, y_top, max_h


def plan_right_stack_activity_y(
    *,
    default_y: int,
    panel_height: int,
    client_height: int,
    scale: float,
    orders_bottom: int | None = None,
    checklist_bottom: int | None = None,
    tab_wheel_top: int | None = None,
) -> int:
    """Compute Slot 3 client-relative Y for Activity Overlay strictly below Orders/Checklist and above Tab wheel."""
    sh = max(240, int(client_height))
    s = max(0.55, float(scale))
    ph = max(1, int(panel_height))
    gap = stack_gap_px(s)
    bottom_cap = safe_right_bottom_y(sh)
    if tab_wheel_top is not None:
        bottom_cap = min(bottom_cap, int(tab_wheel_top))
    safe_bottom = bottom_cap - gap
    above = [int(v) for v in (orders_bottom, checklist_bottom) if v is not None]
    if above:
        floor_y = max(above) + gap
        upper = max(floor_y, safe_bottom - ph)
        return min(floor_y, upper)
    top_anchor = safe_right_top_y(sh)
    return max(top_anchor, min(int(default_y), max(top_anchor, safe_bottom - ph)))


def plan_checklist_overlay_rect(
    *,
    client_origin: tuple[int, int],
    client_width: int,
    client_height: int,
    card_width: int,
    card_height: int,
    scale: float,
    dock_mode: str = DEFAULT_CHECKLIST_DOCK_MODE,
    rel_x: float | None = None,
    rel_y: float | None = None,
    scene_rect: tuple[int, int, int, int] | None = None,
    work_rect: tuple[int, int, int, int] | None = None,
    top_left_menu_bottom: int | None = None,
    banner_stack_top: int | None = None,
    top_right_menu_bottom: int | None = None,
    orders_bottom: int | None = None,
    activity_area_top: int | None = None,
    right_edge_x: int | None = None,
    tab_wheel_top: int | None = None,
) -> tuple[int, int, int, int]:
    """Compute final ``(screen_x, screen_y, width, height)`` for the Checklist Daily Overlay."""
    ox, oy = int(client_origin[0]), int(client_origin[1])
    sw = max(320, int(client_width))
    sh = max(240, int(client_height))
    s = max(0.55, float(scale))
    cw, ch = max(1, int(card_width)), max(1, int(card_height))
    min_x, min_y, max_r, max_b = _checklist_visible_bounds(
        client_origin=client_origin,
        client_width=sw,
        client_height=sh,
        scene_rect=scene_rect,
        work_rect=work_rect,
    )
    vis_w = max(1, max_r - min_x)
    vis_h = max(1, max_b - min_y)
    lo_x = min_x + safe_left_margin(vis_w)
    hi_x = max(lo_x, max_r - cw - hud_edge_margin_px(vis_h))
    lo_y = min_y + max(10, round(10.0 * s))
    hi_y = max(lo_y, max_b - ch - safe_bottom_margin(vis_h))

    if rel_x is not None and rel_y is not None:
        raw_x = lo_x + round(max(0.0, min(1.0, float(rel_x))) * max(0, hi_x - lo_x))
        raw_y = lo_y + round(max(0.0, min(1.0, float(rel_y))) * max(0, hi_y - lo_y))
        cx, cy = clamp_checklist_overlay_pos(
            raw_x, raw_y,
            client_origin=client_origin,
            client_width=sw,
            client_height=sh,
            card_width=cw,
            card_height=ch,
            scale=s,
            scene_rect=scene_rect,
            work_rect=work_rect,
            top_right_menu_bottom=top_right_menu_bottom,
        )
        return cx, cy, cw, ch

    mode = normalize_checklist_dock_mode(dock_mode)
    if mode == "right":
        gap = stack_gap_px(s)
        tr_bottom = (int(top_right_menu_bottom) + gap) if top_right_menu_bottom is not None else safe_right_top_y(sh)
        top_anchor = max(tr_bottom, safe_right_top_y(sh))
        bottom_cap = safe_right_bottom_y(sh)
        if tab_wheel_top is not None:
            bottom_cap = min(bottom_cap, int(tab_wheel_top))
        safe_bottom = bottom_cap - gap
        if orders_bottom is not None:
            floor_y = int(orders_bottom) + gap
            y_base = min(floor_y, max(floor_y, safe_bottom - ch))
        else:
            y_base = max(top_anchor, min(top_anchor, max(top_anchor, safe_bottom - ch)))
        _ = activity_area_top
        right_margin = hud_edge_margin_px(vis_h)
        if right_edge_x is not None:
            raw_x = min(max_r - right_margin, ox + int(right_edge_x)) - cw
        else:
            raw_x = max_r - right_margin - cw
        raw_y = oy + y_base
        cx = max(lo_x, min(hi_x, int(raw_x)))
        cy = max(lo_y, min(hi_y, int(raw_y)))
        return cx, cy, cw, ch

    lx, ly, _mw, mh = compute_left_corridor_bounds(
        sw, sh,
        scale=s,
        top_left_menu_bottom=top_left_menu_bottom,
        banner_stack_top=banner_stack_top,
    )
    y_clamped = ly
    if ch > mh:
        y_clamped = max(ly, ly + mh - ch)
    cx, cy = clamp_checklist_overlay_pos(
        ox + lx,
        oy + y_clamped,
        client_origin=client_origin,
        client_width=sw,
        client_height=sh,
        card_width=cw,
        card_height=ch,
        scale=s,
        scene_rect=scene_rect,
        work_rect=work_rect,
    )
    return cx, cy, cw, ch


def _truncate_text(draw: Any, text: str, font: Any, max_w: float) -> str:
    if max_w <= 16:
        return ""
    bbox = pil_textbbox(draw, text, font=font)
    if (bbox[2] - bbox[0]) <= max_w:
        return text
    ell = "..."
    lo, hi = 1, len(text)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid].rstrip() + ell
        b = pil_textbbox(draw, cand, font=font)
        if (b[2] - b[0]) <= max_w:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _draw_vector_check(draw: Any, cx: int, cy: int, radius: int, color: tuple[int, int, int, int], stroke: int) -> None:
    """Draw a crisp 2x vector checkmark inside a badge/circle (zero font-glyph dependence)."""
    pts = [
        (cx - round(radius * 0.45), cy + round(radius * 0.02)),
        (cx - round(radius * 0.12), cy + round(radius * 0.38)),
        (cx + round(radius * 0.50), cy - round(radius * 0.34)),
    ]
    draw.line(pts, fill=color, width=max(2, stroke), joint="curve")


def _draw_vector_clock(draw: Any, cx: int, cy: int, radius: int, color: tuple[int, int, int, int], stroke: int) -> None:
    """Draw a crisp 2x vector clock icon for the 5-minute pre-reset countdown."""
    draw.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline=color, width=max(2, stroke))
    draw.line([(cx, cy), (cx, cy - round(radius * 0.55))], fill=color, width=max(2, stroke))
    draw.line([(cx, cy), (cx + round(radius * 0.42), cy + round(radius * 0.18))], fill=color, width=max(2, stroke))


def _draw_vector_checklist_icon(draw: Any, x: int, y: int, size: int, color: tuple[int, int, int, int], stroke: int) -> None:
    """Draw a crisp 2x vector clipboard/checklist emblem."""
    r = max(2, size // 5)
    draw.rounded_rectangle((x, y, x + size, y + size), radius=r, outline=color, width=max(2, stroke))
    line_x1 = x + round(size * 0.25)
    line_x2 = x + round(size * 0.76)
    for frac in (0.34, 0.56, 0.76):
        ly = y + round(size * frac)
        draw.line([(line_x1, ly), (line_x2, ly)], fill=color, width=max(2, stroke))


def render_checklist_overlay_image(
    view_state: ChecklistOverlayViewState,
    tokens: ThemeTokens | None = None,
    *,
    is_dark: bool | None = None,
    scale: float = 1.0,
    alt_hover: bool = False,
    hovered_item_key: str | None = None,
    hovered_peek: bool = False,
    locale: str = DEFAULT_LANGUAGE,
    compact: bool = False,
    max_width: int | None = None,
    max_height: int | None = None,
    data_dir: Path | None = None,
) -> ChecklistOverlayRenderResult:
    """Render the Checklist Daily Overlay at 2x supersampling into an RGBA PIL image."""
    if not pil_available():
        raise RuntimeError("Pillow is required to render Checklist Overlay")
    from PIL import Image, ImageDraw, ImageFilter

    lang = normalize_language(locale)
    if tokens is not None:
        th = tokens
    elif is_dark is False:
        th = resolve_theme("light")
    else:
        th = resolve_theme("dark")
    if is_dark is None:
        is_dark = parse_hex_color(th.surface)[0] < 128
    else:
        is_dark = bool(is_dark)
    s = max(0.55, float(scale))
    ss = _SUPERSAMPLE

    rendered_strings: list[str] = []

    def _rgba(hex_code: str, alpha: int = 255) -> tuple[int, int, int, int]:
        rgb = parse_hex_color(hex_code)
        return (int(rgb[0]), int(rgb[1]), int(rgb[2]), int(alpha))

    body_alpha = HUD_UNIFIED_SURFACE_ALPHA_DARK if is_dark else HUD_UNIFIED_SURFACE_ALPHA_LIGHT
    if is_dark:
        bg_top = _rgba(th.surface_top, body_alpha)
        bg_bot = _rgba(th.surface, body_alpha)
        border_col = _rgba(th.border if th.border else "#6C5846", 188)
        fg_main = _rgba(th.foreground, 255)
        fg_muted = _rgba("#C9BCA9", 235)
        fg_done = _rgba("#9B9082", 215)
        accent_gold = _rgba("#EBB84F", 255)
        accent_urgent = _rgba("#F28444", 255)
        check_green = _rgba("#52D689", 255)
        check_fill = _rgba("#254032", 245)
        hover_bg = _rgba("#4A3B28", 242)
        box_outline = _rgba("#9B8A78", 220)
        scrim_col = _rgba("#1C1510", 155)
        pill_bg = _rgba("#362B22", 246)
    else:
        bg_top = _rgba(th.surface_top, body_alpha)
        bg_bot = _rgba(th.surface, body_alpha)
        border_col = _rgba(th.border if th.border else "#CDBFA9", 208)
        fg_main = _rgba(th.foreground, 255)
        fg_muted = _rgba("#6D5D4E", 235)
        fg_done = _rgba("#9B8C7C", 215)
        accent_gold = _rgba("#C98A1C", 255)
        accent_urgent = _rgba("#D85B24", 255)
        check_green = _rgba("#1F9B54", 255)
        check_fill = _rgba("#D9F2E2", 248)
        hover_bg = _rgba("#F4E4BC", 244)
        box_outline = _rgba("#8C7A68", 220)
        scrim_col = _rgba("#FAF5EB", 170)
        pill_bg = _rgba("#FFFDF8", 248)

    font_title = _load_pil_font(max(10, round(11.5 * s * ss)), bold=True, locale=lang, data_dir=data_dir)
    font_row = _load_pil_font(max(9, round((10.0 if compact else 10.8) * s * ss)), bold=False, locale=lang, data_dir=data_dir)
    font_meta = _load_pil_font(max(8, round(9.2 * s * ss)), bold=True, locale=lang, data_dir=data_dir)
    font_clock = _load_pil_font(max(13, round(16.0 * s * ss)), bold=True, locale=lang, data_dir=data_dir)

    pad_x = max(10, round((11 if compact else 13) * s))
    pad_y = max(10, round((10 if compact else 11) * s))
    bottom_pad = max(10, round(12 * s))
    header_h = max(22, round((24 if compact else 27) * s))
    row_h = max(19, round((20 if compact else 23) * s))
    row_gap = max(3, round(4 * s))
    radius = max(10, round(14 * s))

    if view_state.compact_blur:
        card_w = min(max_width or 9999, max(200, round(248 * s)))
        preview_rows = min(3, max(2, len(view_state.items)))
        card_h = min(max_height or 9999, max(88, pad_y * 2 + header_h + preview_rows * (row_h + row_gap) + round(6 * s)))

        W, H = card_w * ss, card_h * ss
        title_txt = i18n_t("checklist.overlay_title", lang)
        preview_slice = view_state.items[:preview_rows]
        blur_key = (
            W, H, radius * ss, is_dark, bg_top, bg_bot, box_outline, fg_main, fg_muted,
            scrim_col, round(s, 3), title_txt, tuple(it.title for it in preview_slice), lang,
        )
        cached_blur = _CHECKLIST_BLUR_BASE_CACHE.get(blur_key)
        if cached_blur is None:
            base = _rounded_vertical_gradient(W, H, radius * ss, bg_top, bg_bot)
            bdraw = ImageDraw.Draw(base)
            pil_draw_text(bdraw, (pad_x * ss, pad_y * ss), title_txt, font=font_title, fill=fg_muted)
            ry = (pad_y + header_h) * ss
            for it in preview_slice:
                bdraw.rounded_rectangle(
                    (pad_x * ss, ry + round(3 * s * ss), (pad_x + round(11 * s)) * ss, ry + round(14 * s * ss)),
                    radius=round(2.5 * s * ss),
                    outline=box_outline,
                    width=max(2, round(1.3 * ss)),
                )
                trunc = _truncate_text(bdraw, it.title, font_row, (card_w - pad_x * 2 - round(20 * s)) * ss)
                pil_draw_text(bdraw, ((pad_x + round(17 * s)) * ss, ry + round(2 * s * ss)), trunc, font=font_row, fill=fg_main)
                ry += (row_h + row_gap) * ss

            blurred = base.filter(ImageFilter.GaussianBlur(radius=max(2.6, 3.6 * s)))
            mask = Image.new("L", (W, H), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=radius * ss, fill=255)
            cached_blur = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            cached_blur.paste(blurred, (0, 0), mask)

            scrim_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            ImageDraw.Draw(scrim_layer).rounded_rectangle(
                (0, 0, W - 1, H - 1),
                radius=radius * ss,
                fill=(scrim_col[0], scrim_col[1], scrim_col[2], 95 if is_dark else 110),
            )
            cached_blur = Image.alpha_composite(cached_blur, scrim_layer)
            if len(_CHECKLIST_BLUR_BASE_CACHE) >= 16:
                _CHECKLIST_BLUR_BASE_CACHE.clear()
            _CHECKLIST_BLUR_BASE_CACHE[blur_key] = cached_blur
        canvas = cached_blur.copy()

        ring_col = accent_urgent if view_state.countdown_urgent else accent_gold
        overlay_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay_layer)
        draw.rounded_rectangle(
            (1, 1, W - 2, H - 2),
            radius=radius * ss,
            outline=ring_col,
            width=max(2, round(1.8 * ss)),
        )

        mmss = format_countdown_mmss(view_state.seconds_to_reset)
        alert_line = i18n_t("checklist.pre_reset_alert", lang, time=mmss)
        rendered_strings.append(alert_line)
        rendered_strings.append(mmss)

        clk_r = max(6, round(7.5 * s * ss))
        tb_clk = pil_textbbox(draw, mmss, font=font_clock)
        clk_w = tb_clk[2] - tb_clk[0]
        clk_h = tb_clk[3] - tb_clk[1]
        pill_max_w = W - round(28 * s * ss)
        sub_txt = _truncate_text(draw, alert_line, font_meta, pill_max_w - round(20 * s * ss))
        tb_sub = pil_textbbox(draw, sub_txt, font=font_meta)
        sub_w = tb_sub[2] - tb_sub[0]
        sub_h = tb_sub[3] - tb_sub[1]

        peek_lbl = i18n_t("checklist.pre_reset_peek_btn", lang) if alt_hover else ""
        pk_w = pk_h = 0
        if alt_hover:
            rendered_strings.append(peek_lbl)
            tb_pk = pil_textbbox(draw, peek_lbl, font=font_meta)
            pk_w = (tb_pk[2] - tb_pk[0]) + round(16 * s * ss)
            pk_h = (tb_pk[3] - tb_pk[1]) + round(8 * s * ss)

        gap_v1 = round(6 * s * ss)
        gap_v2 = round(8 * s * ss) if alt_hover else 0
        inner_h = clk_h + gap_v1 + sub_h + (gap_v2 + pk_h if alt_hover else 0)
        pill_pad_v = round(10 * s * ss)
        pill_h = min(H - round(16 * s * ss), inner_h + pill_pad_v * 2)
        row1_w = clk_r * 2 + round(7 * s * ss) + clk_w
        pill_w = min(pill_max_w, max(row1_w, sub_w, pk_w) + round(26 * s * ss))
        pill_x1 = (W - pill_w) // 2
        pill_y1 = (H - pill_h) // 2
        pill_box = (pill_x1, pill_y1, pill_x1 + pill_w, pill_y1 + pill_h)

        draw.rounded_rectangle(
            pill_box,
            radius=round(9 * s * ss),
            fill=(pill_bg[0], pill_bg[1], pill_bg[2], 212 if is_dark else 224),
            outline=ring_col,
            width=max(2, round(1.4 * ss)),
        )

        row1_x = (W - row1_w) // 2
        row1_y = pill_y1 + max(round(5 * s * ss), (pill_h - inner_h) // 2)
        _draw_vector_clock(draw, row1_x + clk_r, row1_y + clk_h // 2 + round(1.5 * ss), clk_r, ring_col, max(2, round(1.5 * ss)))
        pil_draw_text(draw, (row1_x + clk_r * 2 + round(7 * s * ss), row1_y - tb_clk[1] // 2), mmss, font=font_clock, fill=ring_col)

        sub_x = (W - sub_w) // 2
        sub_y = row1_y + clk_h + gap_v1
        pil_draw_text(draw, (sub_x, sub_y), sub_txt, font=font_meta, fill=fg_main)

        peek_rect: tuple[int, int, int, int] | None = None
        if alt_hover:
            pk_x = (W - pk_w) // 2
            pk_y = sub_y + sub_h + gap_v2
            draw.rounded_rectangle(
                (pk_x, pk_y, pk_x + pk_w, pk_y + pk_h),
                radius=round(5 * s * ss),
                fill=hover_bg if hovered_peek else _rgba("#4A3B2E" if is_dark else "#EAE0CF", 228),
                outline=accent_gold,
                width=max(1, round(1.0 * ss)),
            )
            pil_draw_text(draw, (pk_x + round(8 * s * ss), pk_y + round(3 * s * ss)), peek_lbl, font=font_meta, fill=accent_gold)
            peek_rect = (pk_x // ss, pk_y // ss, pk_w // ss, pk_h // ss)

        canvas = Image.alpha_composite(canvas, overlay_layer)

        final_img = _downscale_2x_rgba(canvas, card_w, card_h)
        return ChecklistOverlayRenderResult(
            image=final_img,
            width=card_w,
            height=card_h,
            header_rect=(0, 0, card_w, header_h + pad_y),
            item_rects={},
            peek_rect=peek_rect,
            columns=1,
            rendered_strings=tuple(rendered_strings),
        )

    items = list(view_state.items)
    title_txt = i18n_t("checklist.overlay_title", lang)
    prog_txt = f"{max(0, view_state.total_pinned_count - view_state.remaining_count)}/{max(1, view_state.total_pinned_count)}"
    rendered_strings.extend((title_txt, prog_txt))

    avail_h = int(max_height) if max_height is not None else 9999
    avail_w = int(max_width) if max_width is not None else 9999
    footer_gap_top = max(6, round(7 * s))
    footer_text_h = max(13, round(14 * s))
    header_gap_bot = max(4, round(5 * s))
    base_overhead = pad_y + header_h + header_gap_bot + bottom_pad
    row_step = max(1, row_h + row_gap)

    fit_no_footer = max(1, (avail_h - base_overhead + row_gap) // row_step)
    needs_footer = bool(alt_hover or len(items) > min(MAX_VISIBLE_CHECKLIST_ROWS, fit_no_footer))
    footer_h = (footer_gap_top + footer_text_h) if needs_footer else 0
    fit_with_footer = max(1, (avail_h - base_overhead - footer_h + row_gap) // row_step)

    card_w = min(avail_w, max(205, round((216 if compact else 238) * s)))
    col_w = card_w - pad_x * 2
    columns = 1
    col_gap = 0
    max_visible = min(MAX_VISIBLE_CHECKLIST_ROWS, fit_with_footer, len(items))
    rows_per_col = max_visible

    overflow_count = max(0, len(items) - max_visible)
    visible_slice = items[:max_visible]
    if overflow_count > 0 and footer_h == 0:
        footer_h = footer_gap_top + footer_text_h

    rows_height = (rows_per_col * row_h + max(0, rows_per_col - 1) * row_gap) if rows_per_col > 0 else row_h
    full_h = min(avail_h, base_overhead + rows_height + footer_h)
    full_h = max(pad_y + header_h + row_h + bottom_pad, full_h)
    eff_radius = min(full_h // 2, radius)

    W, H = card_w * ss, full_h * ss
    canvas = _rounded_vertical_gradient(W, H, eff_radius * ss, bg_top, bg_bot)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle(
        (1, 1, W - 2, H - 2),
        radius=eff_radius * ss,
        outline=accent_gold if alt_hover else border_col,
        width=max(2, round((1.6 if alt_hover else 1.2) * ss)),
    )

    icon_sz = max(11, round(13 * s * ss))
    hdr_y = pad_y * ss
    hdr_mid_y = hdr_y + (header_h * ss - round(4 * s * ss)) // 2
    _draw_vector_checklist_icon(draw, pad_x * ss, hdr_mid_y - icon_sz // 2, icon_sz, accent_gold, max(2, round(1.3 * ss)))
    tb_prog = pil_textbbox(draw, prog_txt, font=font_meta)
    prog_tw = max(1, tb_prog[2] - tb_prog[0])
    prog_th = max(1, tb_prog[3] - tb_prog[1])
    badge_pad_x = max(5, round(6.5 * s * ss))
    badge_pad_y = max(3, round(3.0 * s * ss))
    badge_w = prog_tw + badge_pad_x * 2
    badge_h = prog_th + badge_pad_y * 2
    badge_x2 = W - pad_x * ss
    badge_x1 = badge_x2 - badge_w
    badge_y1 = hdr_mid_y - badge_h // 2
    badge_y2 = badge_y1 + badge_h
    badge_fill = _rgba("#3F3022", 244) if is_dark else _rgba("#F0DFBE", 248)
    badge_outline = _rgba("#A88450", 224) if is_dark else _rgba("#C6A068", 224)
    badge_fg = _rgba("#FFE49E", 255) if is_dark else _rgba("#4A2D08", 255)
    draw.rounded_rectangle(
        (badge_x1, badge_y1, badge_x2, badge_y2),
        radius=badge_h // 2,
        fill=badge_fill,
        outline=badge_outline,
        width=max(1, round(1.0 * ss)),
    )
    pil_draw_text(
        draw,
        (badge_x1 + badge_pad_x - tb_prog[0], badge_y1 + (badge_h - prog_th) // 2 - tb_prog[1]),
        prog_txt,
        font=font_meta,
        fill=badge_fg,
    )
    title_max_w = max(40, badge_x1 - (pad_x * ss + icon_sz + round(8 * s * ss)) - round(8 * s * ss))
    title_draw = _truncate_text(draw, title_txt, font_title, title_max_w)
    tb_title = pil_textbbox(draw, title_draw, font=font_title)
    title_th = max(1, tb_title[3] - tb_title[1])
    title_fill = _rgba("#FFF8EE", 255) if is_dark else _rgba("#2A1E14", 255)
    pil_draw_text(
        draw,
        (pad_x * ss + icon_sz + round(6 * s * ss), hdr_mid_y - title_th // 2 - tb_title[1]),
        title_draw,
        font=font_title,
        fill=title_fill,
    )

    div_y = (pad_y + header_h - round(2 * s)) * ss
    draw.line([(pad_x * ss, div_y), (W - pad_x * ss, div_y)], fill=(*border_col[:3], 130), width=max(1, round(1.0 * ss)))

    item_rects: dict[str, tuple[int, int, int, int]] = {}
    start_y = pad_y + header_h + header_gap_bot
    box_sz = max(10, round(12 * s))
    for idx, it in enumerate(visible_slice):
        col_idx = idx // rows_per_col if columns == 2 else 0
        row_idx = idx % rows_per_col if columns == 2 else idx
        rx = pad_x + col_idx * (col_w + col_gap)
        ry = start_y + row_idx * (row_h + row_gap)
        if columns == 1:
            hit_x, hit_w = 0, card_w
        elif col_idx == 0:
            hit_x, hit_w = 0, pad_x + col_w + col_gap // 2
        else:
            hit_x = pad_x + col_w + col_gap // 2
            hit_w = max(col_w, card_w - hit_x)
        item_rects[it.item_key] = (hit_x, max(0, ry - row_gap // 2), hit_w, row_h + row_gap)

        fade_mult = 1.0
        if it.fading and it.grace_remaining_s < 0.8:
            fade_mult = max(0.20, it.grace_remaining_s / 0.8)

        def _a(col: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
            return (col[0], col[1], col[2], max(20, int(round(col[3] * fade_mult))))

        if alt_hover and hovered_item_key == it.item_key:
            draw.rounded_rectangle(
                ((rx - 3) * ss, ry * ss, (rx + col_w + 3) * ss, (ry + row_h) * ss),
                radius=round(5 * s * ss),
                fill=hover_bg,
            )

        bx1 = rx * ss
        by1 = (ry + (row_h - box_sz) // 2) * ss
        bx2 = bx1 + box_sz * ss
        by2 = by1 + box_sz * ss
        if it.completed:
            draw.rounded_rectangle(
                (bx1, by1, bx2, by2),
                radius=round(3.5 * s * ss),
                fill=_a(check_fill),
                outline=_a(check_green),
                width=max(2, round(1.4 * ss)),
            )
            _draw_vector_check(draw, (bx1 + bx2) // 2, (by1 + by2) // 2, (box_sz * ss) // 2, _a(check_green), max(2, round(1.6 * ss)))
        else:
            draw.rounded_rectangle(
                (bx1, by1, bx2, by2),
                radius=round(3.0 * s * ss),
                outline=_a(accent_gold if (alt_hover and hovered_item_key == it.item_key) else box_outline),
                width=max(2, round(1.3 * ss)),
            )

        cnt_w = 0
        cnt_str = ""
        if it.target > 1:
            cnt_str = f"{it.count}/{it.target}"
            rendered_strings.append(cnt_str)
            tb_c = pil_textbbox(draw, cnt_str, font=font_meta)
            cnt_w = (tb_c[2] - tb_c[0]) + round(6 * s * ss)
            pil_draw_text(
                draw,
                ((rx + col_w) * ss - (tb_c[2] - tb_c[0]), (ry + round(3 * s)) * ss),
                cnt_str,
                font=font_meta,
                fill=_a(check_green if it.completed else accent_gold),
            )

        text_x = (rx + box_sz + round(6 * s)) * ss
        text_max_w = max(24, col_w * ss - (box_sz + round(6 * s)) * ss - cnt_w)
        disp_title = _truncate_text(draw, it.title, font_row, text_max_w)
        rendered_strings.append(disp_title)
        tb_t = pil_textbbox(draw, disp_title, font=font_row)
        text_h = max(1, tb_t[3] - tb_t[1])
        text_y = ry * ss + max(0, (row_h * ss - text_h) // 2) - tb_t[1]
        text_fill = _a(fg_done if it.completed else fg_main)
        pil_draw_text(draw, (text_x, text_y), disp_title, font=font_row, fill=text_fill)
        if it.completed:
            strike_y = ry * ss + (row_h * ss) // 2
            strike_x2 = text_x + min(text_max_w, max(1, tb_t[2] - tb_t[0]))
            draw.line([(text_x, strike_y), (strike_x2, strike_y)], fill=_a(check_green), width=max(2, round(1.4 * ss)))

    if footer_h > 0:
        if overflow_count > 0:
            ftxt = i18n_t("checklist.overlay_more_items", lang, count=overflow_count)
        else:
            ftxt = i18n_t("checklist.overlay_alt_hint", lang)
        rendered_strings.append(ftxt)
        ftxt_draw = _truncate_text(draw, ftxt, font_meta, (card_w - pad_x * 2) * ss)
        tb_f = pil_textbbox(draw, ftxt_draw, font=font_meta)
        f_th = max(1, tb_f[3] - tb_f[1])
        footer_top_px = start_y + rows_height + footer_gap_top
        footer_bot_px = full_h - bottom_pad
        f_band_mid = ((footer_top_px + footer_bot_px) * ss) // 2
        fy = max(footer_top_px * ss - tb_f[1], min(footer_bot_px * ss - f_th - tb_f[1], f_band_mid - f_th // 2 - tb_f[1]))
        footer_fill = _rgba("#DCCFB9", 245) if is_dark else _rgba("#5C4B3C", 245)
        pil_draw_text(draw, (pad_x * ss, fy), ftxt_draw, font=font_meta, fill=footer_fill)

    out_w, out_h = card_w, full_h
    if view_state.mode == "reset_reveal" and view_state.reveal_progress < 1.0:
        p = max(0.0, min(1.0, float(view_state.reveal_progress)))
        eased = 1.0 - (1.0 - p) ** 3
        scale_f = 0.72 + 0.28 * eased
        out_w = max(120, round(card_w * scale_f))
        out_h = max(48, round(full_h * scale_f))
        final_img = canvas.resize((out_w, out_h), Image.Resampling.BILINEAR)
        scaled_rects = {
            k: (
                round(r[0] * scale_f),
                round(r[1] * scale_f),
                round(r[2] * scale_f),
                round(r[3] * scale_f),
            )
            for k, r in item_rects.items()
        }
        return ChecklistOverlayRenderResult(
            image=final_img,
            width=out_w,
            height=out_h,
            header_rect=(0, 0, out_w, round((header_h + pad_y) * scale_f)),
            item_rects=scaled_rects,
            columns=columns,
            rendered_strings=tuple(rendered_strings),
        )

    final_img = _downscale_2x_rgba(canvas, out_w, out_h)
    return ChecklistOverlayRenderResult(
        image=final_img,
        width=out_w,
        height=out_h,
        header_rect=(0, 0, out_w, header_h + pad_y),
        item_rects=item_rects,
        columns=columns,
        rendered_strings=tuple(rendered_strings),
    )


__all__ = [
    "CHECKLIST_DOCK_MODES",
    "CHECKLIST_FADE_DELAY_OPTIONS",
    "ChecklistOverlayRenderResult",
    "ChecklistOverlayViewState",
    "DEFAULT_CHECKLIST_DOCK_MODE",
    "DEFAULT_CHECKLIST_FADE_DELAY_SECONDS",
    "RESET_REVEAL_ANIM_SECONDS",
    "RIGHT_STACK_GAP_BASE_PX",
    "RIGHT_STACK_TAB_WHEEL_TOP_RATIO",
    "RIGHT_STACK_TOP_MENU_RATIO",
    "RIGHT_STACK_TOP_Y_RATIO",
    "clamp_checklist_overlay_pos",
    "compute_left_corridor_bounds",
    "compute_right_stack_checklist_bounds",
    "normalize_checklist_dock_mode",
    "normalize_checklist_fade_delay",
    "plan_checklist_overlay_rect",
    "plan_right_stack_activity_y",
    "render_checklist_overlay_image",
    "resolve_checklist_overlay_state",
    "should_show_checklist_overlay",
]
