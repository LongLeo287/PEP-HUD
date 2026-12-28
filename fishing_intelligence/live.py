# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only Windows capture and optional OCR adapters.

The adapters in this module only inspect pixels from a selected window.  They
never activate a window, send input, read process memory, inject code, or
write game files.  ``python -m fishing_intelligence.live --help`` shows the
one-shot diagnostic command.
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wintypes
import hashlib
import logging
import math
import os
import re
import shutil
import sqlite3
import sys
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Condition, Event, Lock, Thread
from typing import Callable, Iterable, Mapping, MutableMapping, Protocol, Sequence

from .observer import (
    CaptureFrame,
    CaptureProvider,
    FishingObserver,
    OcrProvider,
    OcrResult,
    VisionProvider,
    VisionResult,
)
from .catch_panel import (
    CatchPanelFrame,
    IconProvider,
    PanelOwnership,
    UnavailableIconProvider,
    normalize_ocr_text,
    _panel_ownership,
)
from .icon_matcher import CatalogIconMatcher
from .activity import ACTIVE_ACTIVITY_TYPES, activity_action, is_excluded_plant_stage_label
from .ocr import (
    DEFAULT_LANGUAGE, HsvStaminaOcr, OcrUnavailable, OnnxOcrProvider, UnavailableOcrProvider,
    WindowsNativeOcrProvider, catch_panel_ocr_provider, optional_ocr_provider,
)

_LOG = logging.getLogger(__name__)
_CAPTURE_WARN_LOCK = Lock()
_CAPTURE_WARN_STATE: dict[str, tuple[str, float]] = {}


def _log_capture_warning_rate_limited(
    code: str,
    message: str,
    *,
    cooldown_s: float = 30.0,
    now: float | None = None,
) -> bool:
    """Emit a capture WARNING immediately on state change, or rate-limited for duplicates."""
    cur = time.monotonic() if now is None else float(now)
    with _CAPTURE_WARN_LOCK:
        prev = _CAPTURE_WARN_STATE.get(code)
        if prev is not None and prev[0] == message and (cur - prev[1]) < float(cooldown_s):
            return False
        _CAPTURE_WARN_STATE[code] = (message, cur)
    _LOG.warning("[%s] %s", code, message)
    return True


def _reset_capture_warning_rate_limits() -> None:
    """Clear rate-limit cache (for isolated tests)."""
    with _CAPTURE_WARN_LOCK:
        _CAPTURE_WARN_STATE.clear()

# Catalog resolvers return a unique ID. Older boolean callbacks can only
# distinguish OCR variants by their normalized text.
_IdentityResolver = Callable[[str], str | bool | None]


class WindowCaptureError(RuntimeError):
    """A selected window could not be captured read-only."""


class WgcFallbackRequired(WindowCaptureError):
    """Raised when WGC cannot deliver valid non-black frames and GDI fallback should take over."""


_PW_CLIENTONLY = 0x00000001
_PW_RENDERFULLCONTENT = 0x00000002
_SRCCOPY = 0x00CC0020
_DIB_RGB_COLORS = 0


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


def _windows_build_number() -> int | None:
    """Return the numeric Windows OS build (e.g. 19045 on Win10 22H2, 26100 on Win11 24H2)."""
    if sys.platform != "win32":
        return None
    get_ver = getattr(sys, "getwindowsversion", None)
    if not callable(get_ver):
        return None
    try:
        return int(get_ver().build)
    except Exception:
        return None


def _wgc_supports_force_sdr(wgc_cls: object | None = None) -> bool:
    """Return True iff the installed ``WindowsCapture`` constructor accepts ``force_sdr``."""
    if wgc_cls is None:
        try:
            from windows_capture import WindowsCapture as _cls
            wgc_cls = _cls
        except Exception:
            return False
    try:
        import inspect
        return "force_sdr" in inspect.signature(wgc_cls.__init__).parameters
    except Exception:
        return False


def _build_wgc_tier_candidates(
    window_handle: int,
    interval_ms: int | None,
    *,
    windows_build: int | None = None,
    force_sdr: bool | None = None,
) -> tuple[tuple[str, dict[str, object], int | None], ...]:
    """Return Windows Graphics Capture constructor tiers ordered newest -> most compatible.

    Filters out flags unsupported by the detected Windows build so Win10 / Win11 < 24H2
    never passes Win11-only WinRT properties to ``GraphicsCaptureSession``. Standard WGC
    always requests ``DXGI_FORMAT_B8G8R8A8_UNORM`` (and passes ``force_sdr=True`` whenever
    supported by the installed ``windows_capture`` backend).

    1. Win11 24H2+ (Build >= 26100): cursor_capture=False, draw_border=False, minimum_update_interval
    2. Win11 21H2-23H2 (Build >= 22000): cursor_capture=False, draw_border=False
    3. Win10 2004-22H2 (Build >= 19041): cursor_capture=False (omits draw_border & minimum_update_interval)
    4. Win10 1903-1909 (Build >= 18362): window_hwnd only (cursor_capture=None)
    5. Pre-1903 (Build < 18362): empty tuple -> immediate PrintWindow/BitBlt fallback
    """
    build = _windows_build_number() if windows_build is None else windows_build
    if build is not None and build < 18362:
        return ()
    include_force_sdr = _wgc_supports_force_sdr() if force_sdr is None else bool(force_sdr)
    extra: dict[str, object] = {"force_sdr": True} if include_force_sdr else {}
    tiers: list[tuple[str, dict[str, object], int | None]] = []
    if interval_ms is not None and (build is None or build >= 26100):
        tiers.append((
            "wgc_win11_24h2",
            {
                "window_hwnd": window_handle,
                "cursor_capture": False,
                "draw_border": False,
                "minimum_update_interval": int(interval_ms),
                **extra,
            },
            int(interval_ms),
        ))
    if build is None or build >= 22000:
        tiers.append((
            "wgc_win11_21h2",
            {"window_hwnd": window_handle, "cursor_capture": False, "draw_border": False, **extra},
            None,
        ))
    if build is None or build >= 19041:
        tiers.append((
            "wgc_win10_2004",
            {"window_hwnd": window_handle, "cursor_capture": False, **extra},
            None,
        ))
    tiers.append((
        "wgc_win10_1903",
        {"window_hwnd": window_handle, "cursor_capture": None, **extra},
        None,
    ))
    return tuple(tiers)


def _pixels_all_black(pixels, width: int, height: int) -> bool:
    """Fast (<0.05ms) check for all-zero RGB frames from broken WGC/PrintWindow paths."""
    if width <= 0 or height <= 0 or pixels is None:
        return True
    try:
        if hasattr(pixels, "shape") and len(pixels.shape) == 3 and pixels.shape[2] >= 3:
            step_y = max(1, height // 32)
            step_x = max(1, width // 32)
            return int(pixels[::step_y, ::step_x, :3].max()) == 0
        if isinstance(pixels, (bytes, bytearray, memoryview)):
            total = len(pixels)
            if total < 4:
                return True
            stride = max(4, (total // 2048) & ~3)
            for idx in range(0, total - 2, stride):
                if pixels[idx] or pixels[idx + 1] or pixels[idx + 2]:
                    return False
            return True
    except Exception:
        return False
    return False


_VALID_ROI_ANCHORS = frozenset({
    "top_left",
    "top_right",
    "bottom_left",
    "bottom_right",
    "bottom_center",
    "center_left",
    "center",
})


def _unity_ui_scale(width: int, height: int) -> float:
    """Petit Planet Unity CanvasScaler (1920x1080, ScreenMatchMode.Expand) scale factor.

    Empirically verified on live 2560x1600 (16:10 -> 1.3333) and 1280x720
    (16:9 -> 0.6667, exact 0.50x ratio to 2560x1600 across Esc, Q/C/Enter,
    banner stack, stamina gauge/digits, food count, and UID watermark).
    """
    return min(width / 1920.0, height / 1080.0)


@dataclass(frozen=True, slots=True)
class RegionOfInterest:
    """A semantic ROI, optionally defined in a reference coordinate space.

    ``rect`` is ``(x, y, width, height)``.  With ``reference_size`` it is
    scaled to the live frame; without it, coordinates are already pixels.
    When ``anchor`` is specified alongside ``reference_size``, coordinates are
    mapped with Petit Planet's Unity ``Expand(1920x1080)`` UI scale pinned to
    that viewport edge/corner/center so HUD ROIs stay pixel-accurate across
    16:10, 16:9 (720p/900p/1080p/2K/4K), 21:9 ultrawide, and custom windows.
    This is deliberately metadata-only: no game asset or template is bundled.
    """

    name: str
    rect: tuple[int, int, int, int]
    reference_size: tuple[int, int] | None = None
    # Runtime anchor in viewport-relative coordinates. ``rect`` remains the
    # legacy/reference rectangle for diagnostics and API compatibility, but a
    # normalized anchor is always mapped from the current frame/scene size.
    normalized_rect: tuple[float, float, float, float] | None = None
    anchor: str | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("ROI name must not be empty")
        if len(self.rect) != 4 or any(value < 0 for value in self.rect):
            raise ValueError(f"invalid ROI {self.name!r}")
        if self.rect[2] == 0 or self.rect[3] == 0:
            raise ValueError(f"ROI {self.name!r} must have positive dimensions")
        if self.reference_size is not None and (
            len(self.reference_size) != 2 or any(value <= 0 for value in self.reference_size)
        ):
            raise ValueError("reference_size must contain two positive dimensions")
        if self.normalized_rect is not None:
            if len(self.normalized_rect) != 4 or any(value < 0 for value in self.normalized_rect):
                raise ValueError("normalized_rect must contain four non-negative values")
            if self.normalized_rect[2] <= 0 or self.normalized_rect[3] <= 0:
                raise ValueError("normalized_rect must have positive dimensions")
            if self.normalized_rect[0] + self.normalized_rect[2] > 1.000001 or self.normalized_rect[1] + self.normalized_rect[3] > 1.000001:
                raise ValueError("normalized_rect must fit within the viewport")
        if self.anchor is not None:
            if self.anchor not in _VALID_ROI_ANCHORS:
                raise ValueError(f"unsupported ROI anchor {self.anchor!r}")
            if self.reference_size is None:
                raise ValueError("anchored ROI requires reference_size")

    def for_frame(self, frame: CaptureFrame) -> tuple[int, int, int, int]:
        if self.name == "catch_result_lower_left" and _uses_reward_ribbon(frame):
            return _RIBBON_ROIS["panel"].for_frame(frame)
        if frame.scene_rect is None or (self.reference_size is None and self.normalized_rect is None):
            return self.map_to(frame.width, frame.height)
        x, y, w, h = frame.scene_rect
        a, b, rw, rh = self.map_to(w, h)
        return x + a, y + b, rw, rh

    def map_to(self, frame_width: int, frame_height: int) -> tuple[int, int, int, int]:
        if frame_width <= 0 or frame_height <= 0:
            raise ValueError("frame dimensions must be positive")
        x, y, width, height = self.rect
        if self.anchor is not None and self.reference_size is not None:
            ref_width, ref_height = self.reference_size
            scale = _unity_ui_scale(frame_width, frame_height) / _unity_ui_scale(ref_width, ref_height)
            if self.anchor in {"top_right", "bottom_right"}:
                x0 = frame_width - (ref_width - x) * scale
            elif self.anchor in {"bottom_center", "center"}:
                x0 = frame_width / 2.0 + (x - ref_width / 2.0) * scale
            else:
                x0 = x * scale
            if self.anchor in {"bottom_left", "bottom_right", "bottom_center"}:
                y0 = frame_height - (ref_height - y) * scale
            elif self.anchor in {"center_left", "center"}:
                y0 = frame_height / 2.0 + (y - ref_height / 2.0) * scale
            else:
                y0 = y * scale
            x1 = x0 + width * scale
            y1 = y0 + height * scale
            x = round(x0)
            y = round(y0)
            width = max(1, round(x1) - x)
            height = max(1, round(y1) - y)
        elif self.normalized_rect is not None:
            nx, ny, nw, nh = self.normalized_rect
            x = round(nx * frame_width)
            y = round(ny * frame_height)
            width = round(nw * frame_width)
            height = round(nh * frame_height)
        elif self.reference_size is not None:
            ref_width, ref_height = self.reference_size
            x = round(x * frame_width / ref_width)
            y = round(y * frame_height / ref_height)
            width = round(width * frame_width / ref_width)
            height = round(height * frame_height / ref_height)
        x = min(max(0, x), frame_width)
        y = min(max(0, y), frame_height)
        width = min(width, frame_width - x)
        height = min(height, frame_height - y)
        if width <= 0 or height <= 0:
            raise ValueError(f"ROI {self.name!r} is outside the frame")
        return x, y, width, height


ROI = RegionOfInterest
Roi = RegionOfInterest


def _anchored_roi(
    name: str,
    rect: tuple[int, int, int, int],
    reference_size: tuple[int, int],
    anchor: str,
) -> RegionOfInterest:
    """Create an edge/corner/center-anchored ROI with uniform viewport UI scale."""
    return RegionOfInterest(name, rect, reference_size=reference_size, anchor=anchor)


def _normalized_roi(
    name: str,
    rect: tuple[int, int, int, int],
    reference_size: tuple[int, int],
) -> RegionOfInterest:
    """Create a viewport-relative ROI from one calibration receipt.

    The integer rectangle is retained only as a human-readable calibration
    record. Runtime mapping uses normalized ``x/y/w/h`` against the actual
    frame or detected scene viewport, so a 2560x1600 owner capture cannot
    become an implicit physical-pixel dependency.
    """
    rw, rh = reference_size
    x, y, width, height = rect
    return RegionOfInterest(
        name,
        rect,
        normalized_rect=(x / rw, y / rh, width / rw, height / rh),
    )

# Result panels move with the game viewport. These are semantic reference
# anchors, not a single fixed screenshot scale. The adaptive adapter checks
# both the lower-left label and the top-right banner seen in owner captures.
DEFAULT_CATCH_PANEL_ROI = (0, 600, 500, 180)
DEFAULT_REFERENCE_SIZE = (1920, 1080)
DEFAULT_TOP_RIGHT_CATCH_PANEL_ROI = (1320, 80, 560, 220)
DEFAULT_TOP_RIGHT_REFERENCE_SIZE = (1920, 1080)
# The game's current-target banner is a fixed lower-left HUD lane. Keep this
# anchor independent from the result adapter, but map it through the same
# reference viewport transform at every resolution/DPI. On the owner's
# 2560x1600 client this maps to (0,889,800,178), covering the icon and label
# without hard-coding physical pixels.
DEFAULT_CURRENT_FISH_ROI = (0, 600, 600, 120)
CURRENT_FISH_MIN_OCR_CONFIDENCE = 0.5
# Bottom-right ``UID: <digits>`` watermark is always anchored to the lower-right
# corner across Home Planet, Precision Farming, and Starsea Market / visiting
# islands.  In 2560x1600 reference space, the walk icon above ends at y=1563
# while the UID text line sits at y=1576..1590, x=2332..2487.
DEFAULT_UID_ROI = (2250, 1564, 310, 36)
DEFAULT_UID_REFERENCE_SIZE = (2560, 1600)
_UID_PATTERN = re.compile(r"(?i)\bUID\s*[:：;.\-]?\s*([0-9]{6,12})\b")


def default_uid_roi() -> RegionOfInterest:
    """Return the bottom-right anchored ROI for the ``UID: <digits>`` watermark."""
    return _anchored_roi("uid_watermark", DEFAULT_UID_ROI, DEFAULT_UID_REFERENCE_SIZE, "bottom_right")


def parse_uid_text(value: str | None) -> str | None:
    """Strictly extract a 6-12 digit non-zero ASCII UID from a ``UID: <digits>`` string."""
    if not isinstance(value, str) or not value.strip():
        return None
    match = _UID_PATTERN.search(" ".join(value.split()))
    if not match:
        return None
    uid = match.group(1)
    if not uid.isascii() or not uid.isdecimal() or not uid.strip("0"):
        return None
    return uid


def _uid_watermark_present(frame: CaptureFrame) -> bool:
    """Lightweight pixel-only check for bright watermark strokes in the bottom-right UID strip."""
    if frame.payload is None or frame.pixel_format != "BGRA32" or frame.width < 320 or frame.height < 180:
        return False
    try:
        rect = default_uid_roi().for_frame(frame)
    except ValueError:
        return False
    import numpy as np
    crop = _bgr(frame, rect)
    b, g, r = crop.transpose(2, 0, 1)
    low = np.minimum(np.minimum(b, g), r)
    high = np.maximum(np.maximum(b, g), r)
    small_strip = rect[3] <= 22
    min_luma = 145 if small_strip else 165
    min_ratio = 0.002 if small_strip else 0.008
    min_trans = 4 if small_strip else 6
    light = (low >= min_luma) & (high.astype(np.int16) - low.astype(np.int16) <= 55)
    light_ratio = float(light.mean())
    if not (min_ratio <= light_ratio <= 0.35):
        return False
    gap = max(1, round(rect[2] / 90))
    if gap >= crop.shape[1]:
        return False
    transitions = (light[:, :-gap] ^ light[:, gap:]).sum(axis=1)
    return bool(np.count_nonzero(transitions >= min_trans) >= max(2, round(rect[3] * 0.14)))

# Petit Planet renders a MAXIMUM of 2 simultaneous left-side reward banners
# (Slot 1 & Slot 2). Calibrated directly from live 16:10 gameplay captures
# (2560x1600 reference space):
#   - Slot 1 pill: y=856..944 (guest Line 1 y=854..902, Line 2 y=895..933;
#     local 1-line text y=877..933; 1-banner frames sit at this exact Y)
#   - Clean inter-slot gap: y=944..964 (midpoint y=954, zero vertical bleed)
#   - Slot 2 pill: y=964..1044 (local 1-line text y=978..1036; 100px pitch)
#   - Quest tracker ends <= y=427; bottom-left Q/C/Enter starts >= y=1473.
MAX_BANNER_SLOTS = 2
_STACKED_BANNER_ROWS_16_9 = (
    (0, 576, 500, 68),
    (0, 644, 500, 68),
)
_STACKED_BANNER_ROWS_16_10 = (
    (0, 854, 667, 100),
    (0, 954, 667, 100),
)

_EXPLICIT_QUANTITY_SUFFIX = re.compile(
    r"\s*[x×*+]\s*([0-9]{1,3}(?:[.,][0-9]{3})+|[0-9]{1,5}|\?+)\s*$",
    re.IGNORECASE,
)
_QUANTITY_FRAGMENT_RE = re.compile(
    r"^(?:[x×*+]\s*|[x×*+.,:·\-]?\s*[0-9]{1,5})$",
    re.IGNORECASE,
)
_REWARD_LEAD = re.compile(r"^(?:đã nhận|nhận được|đã câu được)(?:\s*[:：]\s*|\s+)", re.I)


def _quantity_suffix(value: str | None) -> int | None:
    """Read only an explicit reward quantity suffix (``×3``, ``x100``, ``×1,000``) from one OCR line."""

    if not isinstance(value, str):
        return None
    match = _EXPLICIT_QUANTITY_SUFFIX.search(value)
    if not match:
        return None
    digits = match.group(1).replace(",", "").replace(".", "")
    if not digits.isascii() or not digits.isdecimal():
        return None
    number = int(digits)
    return number if 1 <= number <= 999_999 else None


def _without_quantity_suffix(value: str | None) -> str | None:
    if not isinstance(value, str):
        return value
    match = _EXPLICIT_QUANTITY_SUFFIX.search(value)
    return value[:match.start()].strip() if match else value.strip()


def _ribbon_name(value: str | None) -> str | None:
    # Accept a complete item after an unambiguous receipt prefix only.
    # Arbitrary rightmost matches can strip a foreign actor or a HUD label.
    name = _without_quantity_suffix(value)
    return _REWARD_LEAD.sub("", name, count=1) if name else name


def _reward_quantity(lines, fields, metric_regions):
    """Keep a valid identity even when its optional quantity is missing or conflicting."""
    explicit_high: set[int] = set()
    explicit_low_seen = False
    field_values: set[int | None] = set()
    for label, score in lines:
        if label and _EXPLICIT_QUANTITY_SUFFIX.search(label):
            parsed = _quantity_suffix(label)
            if parsed is not None and score >= 0.65:
                explicit_high.add(parsed)
            else:
                explicit_low_seen = True
    for key in ("activity_quantity", "catch_count"):
        raw = (fields.get(key) or "").strip()
        if raw:
            field_values.add(int(raw) if raw.isascii() and raw.isdecimal() and len(raw) <= 5 else None)
        elif key in metric_regions:
            field_values.add(None)
    values: set[int | None] = set(explicit_high) | field_values
    if explicit_low_seen and not explicit_high:
        values.add(None)
    if not values:
        return {"status": "absent", "value": None}
    if len(values) != 1 or None in values or 0 in values:
        return {"status": "uncertain", "value": None}
    return {"status": "verified", "value": values.pop()}

# Calibrated on the native 16:10 playfield and pinned to their actual Unity UI
# edge/corner anchors so every crop scales uniformly across 16:10, 16:9
# (720p/900p/1080p/2K/4K), 21:9 ultrawide, and arbitrary windowed aspect ratios.
_RIBBON_ROIS = {
    name: _anchored_roi(name, rect, (2560, 1600), anchor)
    for name, (rect, anchor) in {
        "panel": ((0, 854, 667, 100), "center_left"),
        "glyphs": ((98, 875, 420, 60), "center_left"),
        "name": ((96, 854, 571, 100), "center_left"),
        "gauge": ((2090, 1255, 50, 104), "bottom_right"),
        "icon": ((0, 866, 96, 75), "center_left"),
        "reward_actor": ((1174, 598, 221, 70), "center"),
        "stamina_after": ((2012, 1276, 85, 60), "bottom_right"),
        "stamina_digits": ((2008, 1276, 82, 54), "bottom_right"),
        "stamina_digits_shifted": ((2136, 1276, 100, 54), "bottom_right"),
        "food_count": ((2200, 1311, 56, 54), "bottom_right"),
    }.items()
}


def _uses_reward_ribbon(frame: CaptureFrame) -> bool:
    width, height = frame.scene_rect[2:] if frame.scene_rect else (frame.width, frame.height)
    # Permit one pixel of aspect rounding when the compositor resizes.
    return width >= 320 and height >= 200 and abs(width - height * 1.6) <= 1


def _supports_reward_ribbon(frame: CaptureFrame) -> bool:
    """Return True for any valid gameplay viewport using anchored Unity ribbon ROIs.

    Covers 16:10 (2560x1600, 1280x800), 16:9 (1280x720, 1600x900, 1920x1080,
    2560x1440, 3840x2160), 21:9 ultrawide (3440x1440), 4:3, and arbitrary
    windowed aspect ratios.
    """
    width, height = frame.scene_rect[2:] if frame.scene_rect else (frame.width, frame.height)
    return width >= 320 and height >= 200 and 1.15 <= (width / height) <= 3.60


def _ribbon_row_rect(
    frame: CaptureFrame,
    row_rect: tuple[int, int, int, int],
    key: str,
) -> tuple[int, int, int, int]:
    """Map a ribbon sub-region (name/glyphs) onto the current stacked row."""

    panel = _RIBBON_ROIS["panel"].for_frame(frame)
    subrect = _RIBBON_ROIS[key].for_frame(frame)
    dx, dy = subrect[0] - panel[0], subrect[1] - panel[1]
    x, y, width, height = row_rect
    x += dx
    y += dy
    avail_w = max(0, row_rect[2] - dx)
    width = avail_w if key == "name" else min(subrect[2], avail_w)
    height = min(subrect[3], max(0, row_rect[3] - dy))
    if width <= 0 or height <= 0:
        raise ValueError(f"ribbon sub-region {key!r} is outside row {row_rect!r}")
    return x, y, width, height


def _separate_rois(first, second) -> bool:
    if first is None or second is None:
        return False
    x, y, width, height = first
    a, b, w, h = second
    return x + width <= a or a + w <= x or y + height <= b or b + h <= y


def _scene_rect(width: int, height: int, payload: bytes | object):
    """Crop symmetric black bars around a calibrated aspect ratio when pixels confirm them."""
    if width < 320 or height < 180 or payload is None:
        return None
    import numpy as np
    if isinstance(payload, np.ndarray):
        image = payload
    else:
        image = np.frombuffer(payload, np.uint8).reshape(height, width, 4)
    for aspect_height in (9, 10):
        vertical = width * aspect_height < height * 16
        content = round(width * aspect_height / 16) if vertical else round(height * 16 / aspect_height)
        length = height if vertical else width
        leading = (length - content) // 2
        trailing = leading + content
        if leading < 4:
            continue
        view = image if vertical else image.transpose(1, 0, 2)
        sample = view[:, ::16, :3]
        if sample[:leading-1].max() > 5 or sample[trailing+1:].max() > 5:
            continue
        if min(sample[leading:leading+4].mean(), sample[trailing-4:trailing].mean()) < 12:
            continue
        return (0, leading, width, content) if vertical else (leading, 0, content, height)
    return None


# WGC commonly delivers at 60 Hz while the Tk overlay polls every 125 ms.
# Keep a bounded burst so a short result banner can be replayed without
# retaining an unbounded amount of full-resolution game pixels. Eight frames
# cover roughly one second at the 125 ms sampling cadence, which is long
# enough to survive one slow OCR pass while remaining bounded (about 128 MiB
# for a 2560x1600 BGRA stream).
# OCR can take several hundred milliseconds on the first banner while WGC
# continues delivering frames at the 125 ms cadence. Keep enough chronological
# headroom to retain the complete transient row without evicting reward frames.
DEFAULT_CAPTURE_RING_SIZE = 32


def default_catch_panel_rois() -> tuple[RegionOfInterest, ...]:
    """Return adaptive result-panel anchors mapped against each live frame."""
    return (
        RegionOfInterest("catch_result_lower_left", DEFAULT_CATCH_PANEL_ROI, reference_size=DEFAULT_REFERENCE_SIZE),
        RegionOfInterest(
            "catch_result_top_right", DEFAULT_TOP_RIGHT_CATCH_PANEL_ROI,
            reference_size=DEFAULT_TOP_RIGHT_REFERENCE_SIZE,
        ),
    )


class WindowCaptureBackend(Protocol):
    def find_window(self, title_contains: str) -> int | None:
        ...

    def capture(self, window_handle: int) -> tuple[int, int, bytes]:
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


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DISPLAYCONFIG_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.UINT),
        ("size", wintypes.UINT),
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]


class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("rotation", wintypes.UINT),
        ("scaling", wintypes.UINT),
        ("refreshRate", _DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", wintypes.UINT),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_HEADER), ("viewGdiDeviceName", wintypes.WCHAR * 32)]


class _DISPLAYCONFIG_ADVANCED_COLOR_INFO(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_HEADER),
        ("value", wintypes.UINT),
        ("colorEncoding", wintypes.UINT),
        ("bitsPerColorChannel", wintypes.UINT),
    ]


def enable_physical_window_coordinates() -> None:
    """Enable highest available Per-Monitor DPI awareness across Win10 & Win11 builds."""
    if sys.platform != "win32":
        return
    try:
        user32 = _private_win32_dll("user32")
        set_dpi_ctx = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_dpi_ctx is not None:
            set_dpi_ctx.argtypes = (wintypes.HANDLE,)
            set_dpi_ctx.restype = wintypes.BOOL
            if set_dpi_ctx(wintypes.HANDLE(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 (Win10 1703+)
                return
    except Exception:
        pass
    try:
        shcore = _private_win32_dll("shcore")
        set_shcore = getattr(shcore, "SetProcessDpiAwareness", None)
        if set_shcore is not None:
            set_shcore.argtypes = (ctypes.c_int,)
            set_shcore.restype = ctypes.c_long
            # PROCESS_PER_MONITOR_DPI_AWARE = 2 (Win8.1 / Win10 1507-1607); E_ACCESSDENIED = already set
            res = int(set_shcore(2))
            if res in (0, -2147024891):
                return
    except Exception:
        pass
    try:
        user32 = _private_win32_dll("user32")
        legacy = getattr(user32, "SetProcessDPIAware", None)
        if legacy is not None:
            legacy.argtypes = ()
            legacy.restype = wintypes.BOOL
            legacy()
    except Exception:
        pass


_GW_OWNER = 4
_DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
_DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
_QDC_ONLY_ACTIVE_PATHS = 0x00000002


def is_hwnd_owned_by(user32, foreground_hwnd: int | None, target_hwnd: int | None, *, max_depth: int = 8) -> bool:
    """Return True if ``foreground_hwnd`` is ``target_hwnd`` or owned by it via ``GW_OWNER``."""
    if not foreground_hwnd or not target_hwnd:
        return False
    fg = int(foreground_hwnd)
    target = int(target_hwnd)
    if fg == target:
        return True
    get_window = getattr(user32, "GetWindow", None)
    if get_window is None:
        return False
    seen = {fg}
    current = fg
    for _ in range(max(1, int(max_depth))):
        try:
            owner = get_window(wintypes.HWND(current), _GW_OWNER)
        except Exception:
            return False
        owner_int = int(owner) if owner else 0
        if not owner_int or owner_int in seen:
            return False
        if owner_int == target:
            return True
        seen.add(owner_int)
        current = owner_int
    return False


@dataclass(frozen=True, slots=True)
class HdrDisplayStatus:
    """Read-only Windows HDR/DPI display diagnostic for a target window/monitor."""

    hdr_active: bool
    detail: str
    monitor_handle: int | None = None
    sdr_white_nits: float = 203.0
    dpi_x: int = 96
    dpi_y: int = 96
    dpi_scale: float = 1.0


def detect_windows_hdr_display(window_handle: int | None = None) -> HdrDisplayStatus:
    """Detect whether the target monitor has Windows HDR enabled + real SDR white nits & DPI.

    Delegates cleanly to :func:`fishing_intelligence.display_hdr.query_display_hdr_dpi`
    (Win32 CCD type 1/9/11 + ``Shcore.GetDpiForMonitor``). Always fails safe to
    ``hdr_active=False`` without raising.
    """
    from .display_hdr import query_display_hdr_dpi

    info = query_display_hdr_dpi(window_handle)
    return HdrDisplayStatus(
        hdr_active=info.hdr_active,
        detail=info.detail,
        monitor_handle=info.monitor_handle,
        sdr_white_nits=info.sdr_white_nits,
        dpi_x=info.dpi_x,
        dpi_y=info.dpi_y,
        dpi_scale=info.dpi_scale,
    )


def detect_hdr_luminance_clipping(frame_or_pixels, *, clip_threshold: int = 250, ratio_threshold: float = 0.35) -> tuple[bool, float]:
    """Detect washed-out / HDR-clipped highlight luminance on a BGRA32 frame or array."""
    import numpy as np

    if isinstance(frame_or_pixels, CaptureFrame):
        if frame_or_pixels.payload is None or frame_or_pixels.pixel_format != "BGRA32":
            return False, 0.0
        stride = frame_or_pixels.stride or frame_or_pixels.width * 4
        raw = np.frombuffer(frame_or_pixels.payload, dtype=np.uint8)
        rows = raw[:frame_or_pixels.height * stride].reshape(frame_or_pixels.height, stride)
        bgra = rows[:, :frame_or_pixels.width * 4].reshape(frame_or_pixels.height, frame_or_pixels.width, 4)
    else:
        bgra = np.asarray(frame_or_pixels)
        if bgra.ndim != 3 or bgra.shape[2] < 3:
            return False, 0.0
    sample = bgra[::8, ::8, :3]
    if sample.size == 0:
        return False, 0.0
    if np.issubdtype(sample.dtype, np.floating):
        clipped = (sample > 1.02).any(axis=2)
    else:
        clipped = (sample >= int(clip_threshold)).all(axis=2)
    ratio = float(clipped.mean())
    return ratio >= float(ratio_threshold), ratio


def tonemap_hdr_bgra(
    pixels,
    *,
    reference_white_nits: float = 203.0,
    exposure_scale: float = 1.0,
):
    """CPU-only, hue-preserving safe SDR tone-map for HDR FP16/FP32 or clipped BGRA32 frames.

    Preserves chromaticity (hue ratios) while compressing over-bright HDR
    highlights into SDR ``[0..255]`` so OCR white banner text and HUD colors
    remain readable when Windows HDR is active.
    """
    import numpy as np

    arr = np.asarray(pixels)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError("tonemap_hdr_bgra expects an HxWx3 or HxWx4 array")

    if np.issubdtype(arr.dtype, np.floating):
        # Linear HDR (e.g. WGC RGBA16F / scRGB where 1.0 == 80 nits)
        scale = (80.0 / max(1.0, float(reference_white_nits))) * max(0.1, float(exposure_scale))
        lin = np.maximum(0.0, arr[:, :, :3].astype(np.float32) * scale)
        # Luminance-based extended Reinhard tone-map (preserves hue cleanly)
        lum = 0.0722 * lin[:, :, 0] + 0.7152 * lin[:, :, 1] + 0.2126 * lin[:, :, 2]
        mapped_lum = lum / (1.0 + lum)
        ratio = np.where(lum > 1e-6, mapped_lum / np.maximum(lum, 1e-6), 0.0)
        sdr_lin = np.clip(lin * ratio[:, :, None], 0.0, 1.0)
        # sRGB OETF
        srgb = np.where(sdr_lin <= 0.0031308, 12.92 * sdr_lin, 1.055 * np.power(sdr_lin, 1.0 / 2.4) - 0.055)
        out_bgr = np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)
    else:
        # SDR-wrapped blown-out HDR uint8 BGRA: apply gentle highlight shoulder
        # compression above 0.65 luminance while preserving exact hue ratios.
        f = arr[:, :, :3].astype(np.float32) * (float(exposure_scale) / 255.0)
        lum = 0.0722 * f[:, :, 0] + 0.7152 * f[:, :, 1] + 0.2126 * f[:, :, 2]
        shoulder = np.where(lum <= 0.65, lum, 0.65 + (lum - 0.65) / (1.0 + 1.8 * (lum - 0.65)))
        ratio = np.where(lum > 1e-6, shoulder / np.maximum(lum, 1e-6), 1.0)
        out_bgr = np.clip(np.round(f * ratio[:, :, None] * 255.0), 0, 255).astype(np.uint8)

    if arr.shape[2] == 4:
        alpha = np.full(arr.shape[:2] + (1,), 255, dtype=np.uint8)
        return np.concatenate((out_bgr, alpha), axis=2)
    return out_bgr


class _GraphicsWindowCaptureBackend:
    """Read a selected compositor surface without falling back to desktop pixels."""

    def __init__(self, *, foreground_only: bool = False) -> None:
        if sys.platform != "win32":
            raise WindowCaptureError("Windows live capture requires Windows")
        enable_physical_window_coordinates()
        self.user32 = _private_win32_dll("user32")
        self.user32.GetForegroundWindow.argtypes = ()
        self.user32.GetForegroundWindow.restype = wintypes.HWND
        self.user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
        self.user32.GetWindow.restype = wintypes.HWND
        self.user32.IsWindow.argtypes = (wintypes.HWND,)
        self.user32.IsWindow.restype = wintypes.BOOL
        self.user32.IsIconic.argtypes = (wintypes.HWND,)
        self.user32.IsIconic.restype = wintypes.BOOL
        if hasattr(self.user32, "IsHungAppWindow"):
            self.user32.IsHungAppWindow.argtypes = (wintypes.HWND,)
            self.user32.IsHungAppWindow.restype = wintypes.BOOL
        self.user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        self.user32.IsWindowVisible.restype = wintypes.BOOL
        self.user32.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
        self.user32.GetWindowTextLengthW.restype = ctypes.c_int
        self.user32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        self.user32.GetWindowTextW.restype = ctypes.c_int
        self.user32.EnumWindows.argtypes = (ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM)
        self.user32.EnumWindows.restype = wintypes.BOOL
        self.user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.c_void_p)
        self.user32.GetClientRect.restype = wintypes.BOOL
        self.user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.c_void_p)
        self.user32.GetWindowRect.restype = wintypes.BOOL
        self.user32.ClientToScreen.argtypes = (wintypes.HWND, ctypes.c_void_p)
        self.user32.ClientToScreen.restype = wintypes.BOOL
        self.dwmapi = _private_win32_dll("dwmapi")
        self.dwmapi.DwmGetWindowAttribute.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        self.dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        self.foreground_only = foreground_only

    def is_foreground_or_owned(self, window_handle: int) -> bool:
        """Accept the target window or any helper popup owned by it (``GW_OWNER``)."""
        fg = self.user32.GetForegroundWindow()
        return is_hwnd_owned_by(self.user32, int(fg) if fg else None, window_handle)

    def find_window(self, title_contains: str) -> int | None:
        needle = title_contains.casefold()
        exact, partial = [], []
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        @callback_type
        def callback(hwnd: int, _lparam: int) -> bool:
            if not self.user32.IsWindowVisible(hwnd):
                return True
            length = self.user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            text = ctypes.create_unicode_buffer(length + 1)
            self.user32.GetWindowTextW(hwnd, text, length + 1)
            title = text.value.casefold()
            if title == needle:
                exact.append(int(hwnd))
                return False
            if needle in title:
                partial.append(int(hwnd))
            return True

        self.user32.EnumWindows(callback, 0)
        if not exact and len(partial) > 1:
            raise WindowCaptureError(f"multiple visible windows match {title_contains!r}; use --hwnd")
        matches = exact or partial
        return matches[0] if matches else None

    def _is_iconic(self, hwnd) -> bool:
        is_iconic_fn = getattr(self.user32, "IsIconic", None)
        if is_iconic_fn is None:
            return False
        try:
            return bool(is_iconic_fn(hwnd))
        except Exception:
            return False

    def is_window_hung(self, hwnd) -> bool:
        """Read-only Win32 ``IsHungAppWindow`` guard so PrintWindow never stalls on a hung target."""
        is_hung_fn = getattr(self.user32, "IsHungAppWindow", None)
        if is_hung_fn is None:
            return False
        try:
            return bool(is_hung_fn(wintypes.HWND(int(hwnd)) if isinstance(hwnd, int) else hwnd))
        except Exception:
            return False

    def capture_streamer_safe_uid(self, window_handle: int) -> tuple[int, int, bytes]:
        """Capture the target window's own client surface beneath any topmost UID cover mask.

        Checks ``IsHungAppWindow(hwnd)`` first so PEP HUD never blocks on a frozen
        target, then captures directly via ``PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT)``
        so the Streamer Mode UID cover never has to hide or flicker during UID rescan.
        """
        hwnd = wintypes.HWND(window_handle)
        if not self.user32.IsWindow(hwnd):
            raise WindowCaptureError(f"window handle {window_handle} is no longer valid")
        if self._is_iconic(hwnd):
            raise WindowCaptureError("selected window is minimized")
        if self.is_window_hung(hwnd):
            raise WindowCaptureError("target window is hung (IsHungAppWindow); skipping PrintWindow UID capture")
        width, height, raw, _tier = self.capture_gdi_client(window_handle)
        if self.is_window_hung(hwnd) or self._is_iconic(hwnd):
            raise WindowCaptureError("target window became hung or minimized during PrintWindow capture")
        return width, height, raw

    def _client_crop(self, hwnd, frame_width: int, frame_height: int):
        # Double-IsIconic ABA guard: reject before AND after geometry queries so a
        # mid-query minimize race can never return shifted/corrupted client ROIs.
        if self._is_iconic(hwnd):
            raise WindowCaptureError("selected window is minimized")
        client = wintypes.RECT()
        origin = wintypes.POINT()
        if not self.user32.GetClientRect(hwnd, ctypes.byref(client)) or not self.user32.ClientToScreen(hwnd, ctypes.byref(origin)):
            raise WindowCaptureError("could not query the selected window's client area")
        if self._is_iconic(hwnd):
            raise WindowCaptureError("selected window was minimized during client-area query (ABA guard)")
        width, height = client.right, client.bottom
        if width <= 0 or height <= 0:
            raise WindowCaptureError("selected window has an empty client area")

        def _finalize_crop(cx: int, cy: int, cw: int, ch: int) -> tuple[int, int, int, int]:
            if self._is_iconic(hwnd):
                raise WindowCaptureError("selected window was minimized during client-area query (ABA guard)")
            return cx, cy, cw, ch

        if (frame_width, frame_height) == (width, height):
            return _finalize_crop(0, 0, width, height)
        if frame_width < width or frame_height < height:
            raise WindowCaptureError(f"cannot map compositor frame {frame_width}x{frame_height} to client {width}x{height}")

        def _valid_crop(ox: int, oy: int) -> bool:
            return ox >= 0 and oy >= 0 and ox + width <= frame_width and oy + height <= frame_height

        # 1. Exact DWM extended frame bounds match (typical Win11 / Win10 DWM borderless & windowed).
        dwm_candidate: tuple[int, int, int, int] | None = None
        outer = wintypes.RECT()
        result = self.dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(outer), ctypes.sizeof(outer))
        if result == 0:
            dwm_w = outer.right - outer.left
            dwm_h = outer.bottom - outer.top
            dx, dy = origin.x - outer.left, origin.y - outer.top
            if (frame_width, frame_height) == (dwm_w, dwm_h) and _valid_crop(dx, dy):
                return _finalize_crop(dx, dy, width, height)
            if _valid_crop(dx, dy):
                dwm_candidate = (dx, dy, dwm_w, dwm_h)

        # 2. Exact GetWindowRect match (Win10 & Win11 21H2-23H2 WGC often includes DWM shadow border).
        win_candidate: tuple[int, int, int, int] | None = None
        get_win_rect = getattr(self.user32, "GetWindowRect", None)
        if get_win_rect is not None:
            wrect = wintypes.RECT()
            if get_win_rect(hwnd, ctypes.byref(wrect)):
                win_w = wrect.right - wrect.left
                win_h = wrect.bottom - wrect.top
                wx, wy = origin.x - wrect.left, origin.y - wrect.top
                if (frame_width, frame_height) == (win_w, win_h) and _valid_crop(wx, wy):
                    return _finalize_crop(wx, wy, width, height)
                if _valid_crop(wx, wy):
                    win_candidate = (wx, wy, win_w, win_h)

        # 3. Resilient small-border tolerance for Win10/Win11 DWM & high-DPI
        #    titlebar/border differences (prefer whichever valid candidate is
        #    closest to the delivered compositor dimensions).
        best_candidate: tuple[int, int, int] | None = None
        for cand in (dwm_candidate, win_candidate):
            if cand is None:
                continue
            cx, cy, cw, ch = cand
            if abs(frame_width - cw) <= 32 and abs(frame_height - ch) <= 32:
                dist = abs(frame_width - cw) + abs(frame_height - ch)
                if best_candidate is None or dist < best_candidate[0]:
                    best_candidate = (dist, cx, cy)
        if best_candidate is not None:
            return _finalize_crop(best_candidate[1], best_candidate[2], width, height)
        if (frame_width - width) <= 48 and (frame_height - height) <= 96:
            side_border = max(0, (frame_width - width) // 2)
            oy = max(0, min(frame_height - height, frame_height - height - side_border))
            return _finalize_crop(side_border, oy, width, height)

        raise WindowCaptureError(f"cannot map compositor frame {frame_width}x{frame_height} to client {width}x{height}")

    @staticmethod
    def release_gdi_cache(cache: dict[str, object] | None) -> None:
        """Free reusable GDI DC + DIBSection handles stored in ``cache``."""
        if not cache:
            return
        try:
            gdi32 = cache.get("gdi32")
            hbmp = cache.get("hbmp")
            old_obj = cache.get("old_obj")
            mem_dc = cache.get("mem_dc")
            if gdi32 is not None and mem_dc:
                if old_obj:
                    try:
                        gdi32.SelectObject(mem_dc, old_obj)
                    except Exception:
                        pass
                if hbmp:
                    try:
                        gdi32.DeleteObject(hbmp)
                    except Exception:
                        pass
                try:
                    gdi32.DeleteDC(mem_dc)
                except Exception:
                    pass
        finally:
            cache.clear()

    def _ensure_gdi_surface(self, cache: dict[str, object], width: int, height: int):
        if (
            cache.get("width") == width
            and cache.get("height") == height
            and cache.get("mem_dc")
            and cache.get("bits_ptr")
        ):
            return cache["gdi32"], cache["mem_dc"], cache["bits_ptr"]
        self.release_gdi_cache(cache)
        gdi32 = _private_win32_dll("gdi32")
        gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateDIBSection.argtypes = (
            wintypes.HDC, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
        )
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = (wintypes.HDC,)
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.BitBlt.argtypes = (
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        )
        gdi32.BitBlt.restype = wintypes.BOOL

        mem_dc = gdi32.CreateCompatibleDC(None)
        if not mem_dc:
            raise WindowCaptureError("GDI CreateCompatibleDC failed")
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = int(width)
        bmi.bmiHeader.biHeight = -int(height)  # Top-down 32-bit BGRA32
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            gdi32.DeleteDC(mem_dc)
            raise WindowCaptureError("GDI CreateDIBSection failed")
        old_obj = gdi32.SelectObject(mem_dc, hbmp)
        cache.update({
            "gdi32": gdi32,
            "mem_dc": mem_dc,
            "hbmp": hbmp,
            "old_obj": old_obj,
            "bits_ptr": bits_ptr,
            "width": int(width),
            "height": int(height),
        })
        return gdi32, mem_dc, bits_ptr

    def capture_gdi_client(
        self,
        window_handle: int,
        *,
        cache: dict[str, object] | None = None,
    ) -> tuple[int, int, bytes, str]:
        """Read-only GDI fallback: ``PrintWindow(PW_CLIENTONLY|PW_RENDERFULLCONTENT)`` -> ``BitBlt``."""
        hwnd = wintypes.HWND(window_handle)
        if not self.user32.IsWindow(hwnd):
            raise WindowCaptureError(f"window handle {window_handle} is no longer valid")
        if self.user32.IsIconic(hwnd):
            raise WindowCaptureError("selected window is minimized")
        if self.is_window_hung(hwnd):
            raise WindowCaptureError("selected window is hung (IsHungAppWindow)")
        client = wintypes.RECT()
        if not self.user32.GetClientRect(hwnd, ctypes.byref(client)):
            raise WindowCaptureError("could not query the selected window's client area")
        width, height = int(client.right - client.left), int(client.bottom - client.top)
        if width <= 0 or height <= 0:
            raise WindowCaptureError("selected window has an empty client area")

        owned_cache = cache is None
        surf_cache = {} if owned_cache else cache
        expected_bytes = width * height * 4
        black_fallback: tuple[bytes, str] | None = None
        try:
            gdi32, mem_dc, bits_ptr = self._ensure_gdi_surface(surf_cache, width, height)
            print_window = getattr(self.user32, "PrintWindow", None)
            if print_window is not None:
                print_window.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
                print_window.restype = wintypes.BOOL
            get_dc = getattr(self.user32, "GetDC", None)
            release_dc = getattr(self.user32, "ReleaseDC", None)
            if get_dc is not None and release_dc is not None:
                get_dc.argtypes = (wintypes.HWND,)
                get_dc.restype = wintypes.HDC
                release_dc.argtypes = (wintypes.HWND, wintypes.HDC)
                release_dc.restype = ctypes.c_int

            def _try_bitblt() -> tuple[bytes, str] | None:
                if get_dc is None or release_dc is None:
                    return None
                src_dc = get_dc(hwnd)
                if not src_dc:
                    return None
                try:
                    if gdi32.BitBlt(mem_dc, 0, 0, width, height, src_dc, 0, 0, _SRCCOPY):
                        if self._is_iconic(hwnd):
                            raise WindowCaptureError("selected window was minimized during GDI capture (ABA guard)")
                        raw_bb = ctypes.string_at(bits_ptr.value, expected_bytes)
                        return raw_bb, "gdi_bitblt"
                finally:
                    release_dc(hwnd, src_dc)
                return None

            # Fast-path: when a persistent GDI stream cache already confirmed BitBlt
            # succeeds (e.g. Win11 26300 D3D11 swapchain where PrintWindow returns black),
            # try BitBlt first to avoid redundant 16MB full-window PrintWindow churn (~8x faster).
            if not owned_cache and surf_cache.get("preferred_gdi_tier") == "gdi_bitblt":
                bb_fast = _try_bitblt()
                if bb_fast is not None and not _pixels_all_black(bb_fast[0], width, height):
                    return width, height, bb_fast[0], bb_fast[1]
                surf_cache.pop("preferred_gdi_tier", None)
                if bb_fast is not None:
                    black_fallback = bb_fast

            if print_window is not None:
                if print_window(hwnd, mem_dc, _PW_CLIENTONLY | _PW_RENDERFULLCONTENT):
                    if self._is_iconic(hwnd):
                        raise WindowCaptureError("selected window was minimized during GDI capture (ABA guard)")
                    raw = ctypes.string_at(bits_ptr.value, expected_bytes)
                    if not _pixels_all_black(raw, width, height):
                        if not owned_cache:
                            surf_cache["preferred_gdi_tier"] = "gdi_printwindow"
                        return width, height, raw, "gdi_printwindow"
                    black_fallback = (raw, "gdi_printwindow")

                # Fallback 2: PrintWindow(PW_RENDERFULLCONTENT) on full window cropped to client area
                # (often succeeds on Win10 D3D11/borderless windows when PW_CLIENTONLY returns black).
                wrect = wintypes.RECT()
                origin = wintypes.POINT()
                if self.user32.GetWindowRect(hwnd, ctypes.byref(wrect)) and self.user32.ClientToScreen(hwnd, ctypes.byref(origin)):
                    full_w = int(wrect.right - wrect.left)
                    full_h = int(wrect.bottom - wrect.top)
                    ox = max(0, int(origin.x - wrect.left))
                    oy = max(0, int(origin.y - wrect.top))
                    if full_w >= ox + width and full_h >= oy + height:
                        full_cache: dict[str, object] = {}
                        try:
                            _g2, full_dc, full_bits = self._ensure_gdi_surface(full_cache, full_w, full_h)
                            if print_window(hwnd, full_dc, _PW_RENDERFULLCONTENT):
                                full_raw = ctypes.string_at(full_bits.value, full_w * full_h * 4)
                                stride = full_w * 4
                                cropped = b"".join(
                                    full_raw[row * stride + ox * 4:row * stride + (ox + width) * 4]
                                    for row in range(oy, oy + height)
                                )
                                if not _pixels_all_black(cropped, width, height):
                                    if not owned_cache:
                                        surf_cache["preferred_gdi_tier"] = "gdi_printwindow"
                                    return width, height, cropped, "gdi_printwindow"
                                if black_fallback is None:
                                    black_fallback = (cropped, "gdi_printwindow")
                        finally:
                            self.release_gdi_cache(full_cache)

            # Fallback 3: Read-only BitBlt from window client DC.
            bb_res = _try_bitblt()
            if bb_res is not None:
                if not _pixels_all_black(bb_res[0], width, height):
                    if not owned_cache:
                        surf_cache["preferred_gdi_tier"] = "gdi_bitblt"
                    return width, height, bb_res[0], bb_res[1]
                if black_fallback is None:
                    black_fallback = bb_res

            if black_fallback is not None:
                return width, height, black_fallback[0], black_fallback[1]
            raise WindowCaptureError(
                f"Read-only PrintWindow and BitBlt capture failed (os_build={_windows_build_number()})"
            )
        finally:
            if owned_cache:
                self.release_gdi_cache(surf_cache)

    def capture(self, window_handle: int) -> tuple[int, int, bytes]:
        hwnd = wintypes.HWND(window_handle)
        if not self.user32.IsWindow(hwnd):
            raise WindowCaptureError(f"window handle {window_handle} is no longer valid")
        if self.user32.IsIconic(hwnd):
            raise WindowCaptureError("selected window is minimized")
        if self.is_window_hung(hwnd):
            raise WindowCaptureError("selected window is hung (IsHungAppWindow)")
        win_build = _windows_build_number()
        wgc_cls = None
        wgc_error: Exception | None = None
        try:
            from windows_capture import WindowsCapture
            wgc_cls = WindowsCapture
        except (ImportError, OSError) as exc:
            wgc_error = exc

        if wgc_cls is not None:
            for tier_name, kwargs, _ in _build_wgc_tier_candidates(window_handle, None, windows_build=win_build):
                ready = Event()
                pixels: list[tuple[int, int, object]] = []
                try:
                    capture = wgc_cls(**kwargs)
                except Exception as exc:
                    wgc_error = exc
                    continue

                @capture.event
                def on_frame_arrived(frame, control):
                    pixels.append((frame.width, frame.height, frame.frame_buffer.copy()))
                    control.stop()
                    ready.set()

                @capture.event
                def on_closed():
                    ready.set()

                try:
                    control = capture.start_free_threaded()
                    is_fin = getattr(control, "is_finished", None)
                    if callable(is_fin) and is_fin() and not pixels:
                        try:
                            control.wait()
                        except Exception as exc:
                            wgc_error = exc
                            continue
                    if not ready.wait(2.0):
                        try:
                            control.stop()
                        except Exception:
                            pass
                        wgc_error = WindowCaptureError(f"{tier_name} returned no frame within 2 seconds")
                        continue
                    control.wait()
                except Exception as exc:
                    wgc_error = exc
                    continue
                if not pixels:
                    wgc_error = WindowCaptureError("the selected window closed before a frame arrived")
                    continue
                frame_width, frame_height, data = pixels[0]
                if frame_width >= 64 and frame_height >= 64 and _pixels_all_black(data, frame_width, frame_height):
                    wgc_error = WgcFallbackRequired(f"{tier_name} returned an all-black frame")
                    break
                x, y, width, height = self._client_crop(hwnd, frame_width, frame_height)
                if self._is_iconic(hwnd):
                    raise WindowCaptureError("selected window was minimized during capture (ABA guard)")
                return width, height, data[y:y + height, x:x + width].tobytes()

        _LOG.warning(
            "[CAPTURE_FALLBACK_GDI] WGC one-shot capture unavailable (os_build=%s error=%s); falling back to read-only PrintWindow/BitBlt.",
            win_build,
            wgc_error,
        )
        width, height, raw, gdi_tier = self.capture_gdi_client(window_handle)
        _LOG.info(
            "One-shot read-only fallback succeeded (os_build=%s backend=%s size=%dx%d).",
            win_build, gdi_tier, width, height,
        )
        return width, height, raw

    def start_fallback_stream(self, window_handle: int, *, reason: str = ""):
        """Open a read-only PrintWindow/BitBlt fallback stream compatible with WGC consumers."""
        _log_capture_warning_rate_limited(
            "CAPTURE_FALLBACK_GDI",
            (
                f"Using read-only PrintWindow/BitBlt fallback capture stream "
                f"(os_build={_windows_build_number()} backend=gdi_printwindow reason={reason or 'wgc_unavailable'})"
            ),
            cooldown_s=30.0,
        )
        return _GdiFallbackCaptureStream(self, window_handle)

    def start_stream(self, window_handle: int, *, buffer_size=DEFAULT_CAPTURE_RING_SIZE):
        """Open one reusable WGC stream with automatic read-only PrintWindow/BitBlt fallback."""
        try:
            return _GraphicsCaptureStream(self, window_handle, buffer_size=buffer_size)
        except WindowCaptureError as exc:
            return self.start_fallback_stream(window_handle, reason=str(exc))


def _glyph_runs(white):
    """Scan each row once for distinct bright strokes and solid backdrop."""
    import numpy as np
    edges = np.diff(np.pad(white, ((0, 0), (1, 1))).astype(np.int8), axis=1)
    rows, starts = np.nonzero(edges > 0)
    return rows, np.nonzero(edges < 0)[1] - starts


def _ribbon_score(frame: CaptureFrame, row: tuple[int, int, int, int]) -> float:
    """Rank native reward rows without treating contrast or icon color as identity."""
    import numpy as np
    x, y, w, h = _ribbon_row_rect(frame, row, "glyphs")
    # A label floating mid-lane or an isolated HUD name lacks the two
    # adjacent structures in the 21/12 result captures.
    lead = x, y, max(1, w//3), h
    if not (_has_text(frame, lead) or _has_text(frame, lead, min_light=210, max_dark=176)):
        return 0.
    green = _bgr(frame, _ribbon_row_rect(frame, row, "icon"))[:, :, 1].astype(np.int16)
    edges = sum(np.count_nonzero(np.abs(np.diff(green, axis=i)) >= 24) for i in (0, 1))
    detail = edges / max(1, green.size)
    if detail < .004:
        return 0.
    # Precision Farming places the left tool-rail [3] watering-can circle right
    # inside row 1's glyph lane (x~100..225) while leaving the left icon band
    # (x=0..96) on empty ground. Require actual bright icon pixels in the icon
    # band during Precision Farming so [3] never triggers 700ms/frame OCR.
    if GameplaySurfaceGate._precision_farming_landmarks(frame):
        icon_crop = _bgr(frame, _ribbon_row_rect(frame, row, "icon"))
        if (icon_crop.sum(axis=2) > 500).mean() < 0.005:
            return 0.
    b, g, r = _bgr(frame, lead).transpose(2, 0, 1)
    ink = (b >= 175) & (g >= 175) & (r >= 175)
    # The camera toolbar can place an isolated icon in the label band.
    # A word has several separate strokes along the horizontal scan.
    gap = max(1, round(lead[2] / 70))
    if (ink[:, :-gap] ^ ink[:, gap:]).mean() < .025:
        return 0.
    # Bright edges of a character or the item grid can cross the icon and
    # first word. Require a line of separate strokes in the actual label.
    glyphs = _bgr(frame, (x, y, w, h))
    low = glyphs.min(axis=2)
    rows, lengths = _glyph_runs((low >= 195) & (glyphs.max(axis=2) - low <= 32))
    strokes = np.bincount(rows[lengths <= max(2, round(w * .035))])
    if np.count_nonzero(strokes >= 3) < max(2, round(h * .08)):
        return 0.
    luma_sum = b.astype(np.int16) + g.astype(np.int16) + r.astype(np.int16)
    paper = (luma_sum < 515) & (np.minimum(np.minimum(b, g), r) < 176)
    paper_ratio = float(paper.mean())
    if paper_ratio < .08:
        return 0.
    return float(min(detail, .25) * ink.mean() * paper_ratio)


def _stroke_filtered_glyph_ink(bgr):
    """Return foreground banner glyph ink mask, rejecting wide bright waves/snow/scenery.

    Real banner lettering consists of crisp bright neutral strokes bordered on
    both left and right by darker ribbon backdrop within ``±half`` pixels
    horizontally. Broad bright patches (ocean foam, snowbanks, sunlit walls,
    bright NPC clothes) passing behind the translucent ribbon tail lack dark
    backdrop on both sides and are excluded so moving scenery never shifts
    ``x_max`` or triggers false re-arm pulses.
    """
    import numpy as np

    b = bgr[:, :, 0]
    g = bgr[:, :, 1]
    r = bgr[:, :, 2]
    low_ch = np.minimum(np.minimum(b, g), r)
    high_ch = np.maximum(np.maximum(b, g), r)
    raw = (low_ch >= 205) & ((high_ch.astype(np.int16) - low_ch.astype(np.int16)) <= 45)
    if not raw.any():
        return raw
    w = raw.shape[1]
    half = max(6, round(w * 0.042))
    dark = low_ch < 185
    padded = np.pad(dark.astype(np.int16), ((0, 0), (half, half)), mode="constant", constant_values=0)
    csum = np.empty((dark.shape[0], padded.shape[1] + 1), dtype=np.int16)
    csum[:, 0] = 0
    np.cumsum(padded, axis=1, out=csum[:, 1:])
    has_left_dark = (csum[:, half:half + w] - csum[:, :w]) > 0
    has_right_dark = (csum[:, 2 * half + 1:2 * half + 1 + w] - csum[:, half + 1:half + 1 + w]) > 0
    return raw & has_left_dark & has_right_dark


def _same_sliding_label(old, new) -> bool:
    """Only suppress OCR for a translated copy of already-read lettering."""
    import numpy as np
    previous = np.count_nonzero(old)
    current = np.count_nonzero(new)
    if not previous or not current or abs(current - previous) > .05 * previous:
        return False
    # The toast slides horizontally. Align the last stroke, keeping all
    # digits and any second line in the comparison. Never wrap clipped ink.
    end = np.flatnonzero(new.any(axis=0))[-1]
    shift = end - np.flatnonzero(old.any(axis=0))[-1]
    if abs(shift) > old.shape[1] // 4:
        return False
    if shift:
        if shift < 0 and old[:, :-shift].any():
            return False
        old = np.roll(old, shift, axis=1)
    if np.count_nonzero(old ^ new) <= .02 * previous:
        return True
    # Subpixel animation changes antialiasing along the horizontal edges.
    # A new letter, quantity, or actor must still force a fresh reading.
    def expanded(ink):
        result = ink.copy()
        result[:, 1:] |= ink[:, :-1]
        result[:, :-1] |= ink[:, 1:]
        return result
    return np.count_nonzero((new & ~expanded(old)) | (old & ~expanded(new))) <= .004 * previous


_CHAT_SEND = _anchored_roi("chat_send", (1268, 1394, 156, 82), (2560, 1600), "bottom_center")
_CHAT_BACK = _anchored_roi("chat_back", (2380, 30, 120, 105), (2560, 1600), "top_right")
_CHAT_TITLE = _anchored_roi("chat_title_icon", (36, 45, 72, 71), (2560, 1600), "top_left")
_CLOSE_BUTTONS = (
    _anchored_roi("island_close", (2411, 48, 66, 66), (2560, 1600), "top_right"),
    _anchored_roi("camera_close", (2458, 49, 54, 54), (2560, 1600), "top_right"),
)
_GAMEPLAY_KEYS = tuple(
    _anchored_roi(name, rect, (2560, 1600), "bottom_left")
    for name, rect in (("key_q", (63, 1521, 41, 32)), ("key_c", (180, 1521, 40, 32)),
                       ("key_enter", (272, 1521, 89, 32)))
)
_ESC_KEY = _anchored_roi("key_esc", (46, 12, 60, 36), (2560, 1600), "top_left")
_HUD_LANGUAGE_BACKPACK_ROI = _anchored_roi("hud_lang_backpack", (2280, 100, 280, 120), (2560, 1600), "top_right")
_HUD_LANGUAGE_TOP_RIGHT = _anchored_roi("hud_lang_top_right", (1485, 100, 1075, 165), (2560, 1600), "top_right")
_FARM_ESC_KEY = _anchored_roi("farm_esc", (2332, 44, 58, 30), (2560, 1600), "top_right")
_FARM_TAB_KEY = _anchored_roi("farm_tab", (2394, 1352, 72, 34), (2560, 1600), "bottom_right")
_FARM_EDIT_KEY = _anchored_roi("farm_edit", (622, 1456, 44, 34), (2560, 1600), "bottom_left")
_FARM_NANG_LUC = _anchored_roi("farm_nang_luc", (1940, 36, 360, 108), (2560, 1600), "top_right")
_FARM_T_KEYS = (
    _anchored_roi("farm_t_key", (2135, 1528, 45, 32), (2560, 1600), "bottom_right"),
    _anchored_roi("farm_t_key_shifted", (2275, 1528, 45, 32), (2560, 1600), "bottom_right"),
)
_FARM_SCROLL_HINT = _anchored_roi("farm_scroll_hint", (1160, 1518, 250, 50), (2560, 1600), "bottom_center")
# Bottom-center ``[T] Chia Sẻ`` / ``[T] Thoát Chia Sẻ`` prompt seen on normal
# gameplay frames (calibrated in 2560x1600 reference space and anchored to
# ``bottom_center`` so offsets from screen center stay exact across 16:10,
# 16:9 720p/900p/1080p/2K/4K, 21:9 ultrawide, and custom windows:
#   - ``[T] Chia Sẻ``:       dark ``[T]`` at x=1200..1242, text at x=1250..1370
#   - ``[T] Thoát Chia Sẻ``: dark ``[T]`` at x=1160..1202, text at x=1210..1400
# Scanning centered keycap offsets catches any centered bottom-edge
# ``[Key] <Action>`` prompt regardless of label width.)
_SHARE_PROMPT_KEYCAP = _anchored_roi("share_prompt_keycap", (1200, 1526, 42, 36), (2560, 1600), "bottom_center")
_SHARE_PROMPT_TEXT = _anchored_roi("share_prompt_text", (1250, 1526, 120, 36), (2560, 1600), "bottom_center")
_SHARE_PROMPT_CANDIDATES = (
    (_SHARE_PROMPT_KEYCAP, _SHARE_PROMPT_TEXT),
    (
        _anchored_roi("share_prompt_keycap_exit", (1160, 1526, 42, 36), (2560, 1600), "bottom_center"),
        _anchored_roi("share_prompt_text_exit", (1210, 1526, 128, 36), (2560, 1600), "bottom_center"),
    ),
    *(
        (
            _anchored_roi(f"share_prompt_keycap_{kx}", (kx, 1526, 42, 36), (2560, 1600), "bottom_center"),
            _anchored_roi(f"share_prompt_text_{kx}", (kx + 50, 1526, 128, 36), (2560, 1600), "bottom_center"),
        )
        for kx in (1180, 1140, 1120, 1100, 1080, 1220, 1240)
    ),
)

STATUS_DOCK_DEFAULT = "bottom_default"
STATUS_DOCK_ABOVE_SHARE = "above_share_prompt"
STATUS_DOCK_ABOVE_CHAT = "above_chat_input"
STATUS_DOCK_ABOVE_FARM = "above_farming_hotbar"
STATUS_DOCK_TIERS = (
    STATUS_DOCK_DEFAULT,
    STATUS_DOCK_ABOVE_SHARE,
    STATUS_DOCK_ABOVE_CHAT,
    STATUS_DOCK_ABOVE_FARM,
)
# In-game Chat Input Bar (opened with Enter): bottom-center dark-espresso capsule
# with continuous warm-gold outline (x~31%..76%, y~89.8%..97.7% on 16:10) and
# solid warm-gold Send pill button on the right end (x~70%..76.3%, y~90.5%..96.8%).
# 100% language-agnostic pure pixel CV (0% OCR, works across all 15 languages).
_CHAT_INPUT_CAPSULE = _anchored_roi("chat_input_capsule", (794, 1437, 1158, 126), (2560, 1600), "bottom_center")
_CHAT_INPUT_SEND_PILL = _anchored_roi("chat_input_send_pill", (1792, 1448, 160, 100), (2560, 1600), "bottom_center")
_CHAT_INPUT_TOP_BORDER = _anchored_roi("chat_input_top_border", (845, 1428, 1050, 26), (2560, 1600), "bottom_center")
_CHAT_INPUT_INTERIOR = _anchored_roi("chat_input_interior", (896, 1456, 845, 80), (2560, 1600), "bottom_center")
_BANNER_STACK_DIFF_16_10 = _anchored_roi("banner_stack_diff_16_10", (0, 854, 667, 200), (2560, 1600), "center_left")
_BANNER_STACK_DIFF_16_9 = _anchored_roi("banner_stack_diff_16_9", (0, 576, 500, 136), (1920, 1080), "center_left")
_INTERACTION_KEY = _anchored_roi("key_f", (1685, 953, 36, 32), (2560, 1600), "center")
_INTERACTION_TEXT = _anchored_roi("interaction", (1760, 925, 190, 85), (2560, 1600), "center")
_PURCHASE_COIN = _anchored_roi("purchase_coin", (1840, 935, 220, 65), (2560, 1600), "center")
_PURCHASE_SECOND_BUTTON = _anchored_roi("purchase_second_button", (1760, 1035, 360, 85), (2560, 1600), "center")
_DIALOG_CHOICES = tuple(_anchored_roi("choice", (1760, y, 190, 65), (2560, 1600), "center")
                        for y in (880, 985))
# Bottom-center warm-cream NPC dialogue speech bubble (e.g. Msafiri) and
# right-side full-height warm-cream bag / seed-bar drawer (opened via [E] in
# Precision Farming). Both only fire when main gameplay HUD and Precision
# Farming landmarks are completely absent.
_NPC_DIALOG_BUBBLE = _anchored_roi("npc_dialog_bubble", (720, 1200, 1120, 340), (2560, 1600), "bottom_center")
_RIGHT_CREAM_DRAWER = _anchored_roi("right_cream_drawer", (1800, 80, 720, 1460), (2560, 1600), "top_right")
# Open-world bright-scene reference probes (upper-center & mid-left sky/ground)
# used to distinguish Winter snow / bright coastal sand from warm-cream UI panels.
_BRIGHT_SCENE_UPPER_PROBE = _anchored_roi("bright_scene_upper", (480, 160, 1120, 420), (2560, 1600), "center")
_BRIGHT_SCENE_LEFT_PROBE = _anchored_roi("bright_scene_left", (120, 440, 560, 560), (2560, 1600), "center_left")


def _warm_cream_ratio(
    frame: CaptureFrame,
    roi: RegionOfInterest,
    *,
    min_r: int = 215,
    min_warm_delta: int = 0,
) -> float:
    b, g, r = _bgr(frame, roi.for_frame(frame)).transpose(2, 0, 1)
    rb_delta = r.astype("int16") - b.astype("int16")
    cream = (
        (r >= min_r) & (g >= min_r - 7) & (b >= min_r - 30)
        & (rb_delta >= int(min_warm_delta)) & (rb_delta <= 50)
    )
    return float(cream.mean())


def _has_dark_dialog_text(frame: CaptureFrame, roi: RegionOfInterest) -> bool:
    """Confirm dark brown/charcoal dialog or drawer glyph strokes inside a cream panel."""
    b, g, r = _bgr(frame, roi.for_frame(frame)).transpose(2, 0, 1)
    dark_ink = (r <= 125) & (g <= 115) & (b <= 110)
    ratio = float(dark_ink.mean())
    return 0.0025 <= ratio <= 0.45


def is_bright_snow_or_sand_scene(frame: CaptureFrame) -> bool:
    """Detect bright Winter snowfields or sunlit coastal sand open-world backgrounds.

    Clean-room SceneStateDetector guard: prevents bright snow/sand backdrops from
    falsely triggering NPC dialog or right-drawer auto-hide of Status Bar / Orders.
    """
    if frame.payload is None or frame.pixel_format != "BGRA32" or min(frame.width, frame.height) < 180:
        return False
    bright_ratios: list[float] = []
    for probe in (_BRIGHT_SCENE_UPPER_PROBE, _BRIGHT_SCENE_LEFT_PROBE):
        b, g, r = _bgr(frame, probe.for_frame(frame)).transpose(2, 0, 1)
        rb_abs = abs(r.astype("int16") - b.astype("int16"))
        # Cool/neutral snow (R,G,B >= 215, low chroma) OR bright sunlit coastal sand
        snow_px = (r >= 215) & (g >= 215) & (b >= 215) & (rb_abs <= 18)
        sand_px = (r >= 215) & (g >= 200) & (b >= 165) & (r >= b) & ((r.astype("int16") - b.astype("int16")) <= 55)
        bright_ratios.append(float((snow_px | sand_px).mean()))
    return max(bright_ratios) >= 0.55 and (sum(bright_ratios) / len(bright_ratios)) >= 0.45


def _right_cream_drawer_present(frame: CaptureFrame) -> bool:
    """Detect full-height right-side warm-cream bag / seed-bar edit drawers."""
    bright_backdrop = is_bright_snow_or_sand_scene(frame)
    crop = _bgr(frame, _RIGHT_CREAM_DRAWER.for_frame(frame))
    b, g, r = crop.transpose(2, 0, 1)
    rb_delta = r.astype("int16") - b.astype("int16")
    min_warm = 8 if bright_backdrop else 0
    cream = (
        (r >= 215) & (g >= 208) & (b >= 185)
        & (rb_delta >= min_warm) & (rb_delta <= 50)
    )
    if float(cream.mean()) < 0.42:
        return False
    h = cream.shape[0]
    third = max(1, h // 3)
    if not (
        float(cream[:third].mean()) >= 0.25
        and float(cream[third:2 * third].mean()) >= 0.25
        and float(cream[2 * third:].mean()) >= 0.25
    ):
        return False
    if bright_backdrop and not _has_dark_dialog_text(frame, _RIGHT_CREAM_DRAWER):
        return False
    return True


def _has_purchase_coin(frame: CaptureFrame) -> bool:
    """Distinguish shop purchase prompts (``Mua <coin> 480`` + ``Xem Chi Tiết``) from world ``[F] Nhặt``."""
    b, g, r = _bgr(frame, _PURCHASE_COIN.for_frame(frame)).transpose(2, 0, 1)
    gold = (r >= 215) & (g >= 155) & (g <= 220) & (b <= 115) & (r.astype("int16") - b >= 110)
    if float(gold.mean()) < 0.012:
        return False
    b2, g2, r2 = _bgr(frame, _PURCHASE_SECOND_BUTTON.for_frame(frame)).transpose(2, 0, 1)
    second_text = (r2 > 210) & (g2 > 200) & (b2 > 159)
    return bool(second_text.mean() >= 0.025)


def detect_game_language_from_hud_frame(
    frame: CaptureFrame,
    ocr: OcrProvider | None,
    *,
    allowed_languages: Sequence[str] | None = None,
    fallback_ocr_providers: Sequence[tuple[OcrProvider, Sequence[str]]] | None = None,
) -> tuple[str | None, tuple[str, ...]]:
    """Read-only 1-shot probe of Petit Planet's top-right `[E]` Backpack caption.

    Reads ONLY the single tiny anchored ``top_right`` `[E]` Backpack icon label crop
    first (``Ba Lô`` in VI, ``Backpack`` in EN, and the verified official Backpack
    label across all 15 game languages). Falls back ONCE on the same single attempt
    to the broader top-right HUD strip ONLY if the Backpack crop returns empty,
    unmatched, or tied across locales sharing one word (e.g. ``Mochila`` in ES/PT
    or ``背包`` in zh-CN/zh-TW).

    When ``fallback_ocr_providers`` is provided (e.g. installed non-Latin language
    pack ONNX recognizers while ``game_language == 'auto'``), and the primary OCR
    returns no match, probes each installed fallback recognizer once against its
    matching language subset. Returns ``(None, ())`` fail-closed on missing
    frame/OCR or ambiguous text.
    """
    if (
        ocr is None
        or frame is None
        or frame.payload is None
        or frame.pixel_format != "BGRA32"
        or frame.width < 640
        or frame.height < 480
        or WindowsWindowCaptureProvider._is_all_black_frame(frame.width, frame.height, frame.payload)
    ):
        return None, ()
    from .i18n import detect_hud_game_language, normalize_language

    def _probe_roi(
        provider: OcrProvider,
        roi_obj: RegionOfInterest,
        langs: Sequence[str] | None,
    ) -> tuple[str | None, tuple[str, ...]]:
        rect = roi_obj.for_frame(frame)
        vision = VisionResult(ui_visible=True, confidence=1.0, regions={"hud_lang": rect})
        try:
            result = provider.read(frame, vision)
        except Exception:
            return None, ()
        raw_lines = result.lines.get("hud_lang", ()) if result is not None else ()
        confident_texts = [
            str(text).strip()
            for text, score in raw_lines
            if isinstance(text, str) and text.strip() and float(score or 0.0) >= 0.70
        ]
        if not confident_texts and result is not None:
            fallback_text = result.get("hud_lang")
            fallback_score = float(result.field_confidence.get("hud_lang", result.confidence) or 0.0)
            if isinstance(fallback_text, str) and fallback_text.strip() and fallback_score >= 0.70:
                confident_texts = [fallback_text.strip()]
        if not confident_texts:
            return None, ()
        return detect_hud_game_language(confident_texts, allowed_languages=langs)

    def _probe_provider(
        provider: OcrProvider,
        langs: Sequence[str] | None,
    ) -> tuple[str | None, tuple[str, ...]]:
        det_lang, det_hits = _probe_roi(provider, _HUD_LANGUAGE_BACKPACK_ROI, langs)
        if det_lang is not None:
            return det_lang, det_hits
        return _probe_roi(provider, _HUD_LANGUAGE_TOP_RIGHT, langs)

    det_lang, det_hits = _probe_provider(ocr, allowed_languages)
    if det_lang is not None or not fallback_ocr_providers:
        return det_lang, det_hits

    allowed_norm = (
        {normalize_language(c, default="") for c in allowed_languages}
        if allowed_languages is not None
        else None
    )
    for alt_ocr, alt_langs in fallback_ocr_providers:
        if alt_ocr is None or not alt_langs:
            continue
        scoped = tuple(
            norm
            for raw in alt_langs
            if (norm := normalize_language(raw, default=""))
            and (allowed_norm is None or norm in allowed_norm)
        )
        if not scoped:
            continue
        det_lang, det_hits = _probe_provider(alt_ocr, scoped)
        if det_lang is not None:
            return det_lang, det_hits
    return None, ()


def _button_caption(frame: CaptureFrame, roi: RegionOfInterest) -> bool:
    """A light legend inside a dark keycap, not just a bright patch of scenery."""
    b, g, r = _bgr(frame, roi.for_frame(frame)).transpose(2, 0, 1)
    dark = (r > 40) & (r < 122) & (g < 115) & (b < 109) & (r > b)
    return bool(dark.mean() >= .52 and .025 <= ((r > 210) & (g > 200) & (b > 159)).mean() <= .30)


def _main_shortcuts(frame: CaptureFrame) -> int:
    return sum(_button_caption(frame, key) for key in _GAMEPLAY_KEYS)


def _main_hud_present(frame: CaptureFrame, shortcut_count: int | None = None) -> bool:
    """Confirm open-world gameplay HUD even when a top-left FPS overlay covers Esc.

    Requires either ``Esc`` + at least 2 of ``Q/C/Enter``, OR all 3 bottom-left
    gameplay keycaps (``Q``, ``C``, ``Enter``) together with the bottom-right
    UID watermark (and never when the NPC/dialogue open-hand button is active).
    Always run after ``_blocking_menu(frame)``.
    """
    count = _main_shortcuts(frame) if shortcut_count is None else shortcut_count
    if count >= 2 and _button_caption(frame, _ESC_KEY):
        return True
    return (
        count == len(_GAMEPLAY_KEYS)
        and _uid_watermark_present(frame)
        and GameplaySurfaceGate._TAB_ICON.inspect(frame).kind != "interaction"
    )


def _chat_surface(frame: CaptureFrame) -> bool:
    """The full contacts screen overlays the reward rows. Never OCR contacts."""
    if frame.payload is None or frame.pixel_format != "BGRA32" or min(frame.width, frame.height) < 180:
        return False
    b, g, r = _bgr(frame, _CHAT_SEND.for_frame(frame)).transpose(2, 0, 1)
    if ((r >= 232) & (g >= 186) & (g <= 243) & (b < 145)).mean() < .40:
        return False
    for roi in (_CHAT_BACK, _CHAT_TITLE):
        b, g, r = _bgr(frame, roi.for_frame(frame)).transpose(2, 0, 1)
        if not (.03 <= ((r >= 216) & (g >= 210) & (b >= 160)).mean() <= .32
                and ((r <= 110) & (g <= 105) & (b <= 105)).mean() >= .55):
            return False
    return True


def _blocking_menu(frame: CaptureFrame) -> str | None:
    """Recognize a closed gameplay surface before sampling its lists as rewards."""
    if frame.payload is None or frame.pixel_format != "BGRA32" or min(frame.width, frame.height) < 180:
        return None
    if _chat_surface(frame):
        return "chat"
    # The furniture purchase preview still has all three gameplay shortcuts,
    # but displays a golden coin price inside the [F] pill ("Mua <coin> 480").
    # Ordinary open-world pickup prompts ("[F] Nhặt", "[F] Thu hoạch", etc.)
    # have no purchase coin and must NEVER close the gameplay gate or hide the
    # Status Bar. Likewise, NPC dialog hides Esc / Q-C-Enter; two stacked world
    # pickup items while main shortcuts are visible are normal gameplay.
    if (_button_caption(frame, _INTERACTION_KEY)
            and _button_caption(frame, _INTERACTION_TEXT)
            and _has_purchase_coin(frame)):
        return "event"
    if (all(_button_caption(frame, roi) for roi in _DIALOG_CHOICES)
            and (_main_shortcuts(frame) < 2 or not _button_caption(frame, _ESC_KEY))):
        return "dialog"
    if ((_main_shortcuts(frame) < 2 or not _button_caption(frame, _ESC_KEY))
            and not GameplaySurfaceGate._precision_farming_landmarks(frame)):
        bright_backdrop = is_bright_snow_or_sand_scene(frame)
        min_warm = 8 if bright_backdrop else 0
        if _warm_cream_ratio(frame, _NPC_DIALOG_BUBBLE, min_r=225, min_warm_delta=min_warm) >= 0.55:
            if (not bright_backdrop) or _has_dark_dialog_text(frame, _NPC_DIALOG_BUBBLE):
                return "dialog"
        if _right_cream_drawer_present(frame):
            return "menu"
    for roi in _CLOSE_BUTTONS:
        b, g, r = _bgr(frame, roi.for_frame(frame)).transpose(2, 0, 1)
        light = (r >= 216) & (g >= 210) & (b >= 160)
        if not (.32 <= light.mean() <= .67 and ((r < 92) & (g < 85) & (b < 81)).mean() >= .25):
            continue
        # The X has four bright diagonal arms separated by dark axial gaps.
        h, w = light.shape
        a, c = max(1, h//5), max(1, w//5)
        if (light[a:-a, c:-c].mean() >= .77
                and light[:a, 2*c:-2*c].mean() < .36 and light[-a:, 2*c:-2*c].mean() < .36
                and light[2*a:-2*a, :c].mean() < .36 and light[2*a:-2*a, -c:].mean() < .36):
            return "menu"
    return None


def _dialogue_glyphs(frame, panel):
    """Reject lit buildings and menu icons before they reserve a dialogue slot."""
    import numpy as np
    # While the main shortcut strip or Precision Farming HUD is present this
    # crop contains toolbar/ability headers and world scenery. Native rewards
    # occupy the separate left 2-slot banner lane.
    if _supports_reward_ribbon(frame) and (
        _main_hud_present(frame) or GameplaySurfaceGate._precision_farming_landmarks(frame)
    ):
        return False
    x, y, w, h = panel
    rect = x, y+h//4, w*4//5, h-h//4
    if not _has_text(frame, rect, min_light=195):
        return False
    # Count separate narrow white runs on several scanlines. Panes in the
    # 21/12 house light are wide, warm and divided by dark vertical posts.
    b, g, r = _bgr(frame, rect).transpose(2, 0, 1)
    low = np.minimum(np.minimum(b, g), r)
    white = (low >= 195) & (np.maximum(np.maximum(b, g), r) - low <= 32)
    rows, lengths = _glyph_runs(white)
    # In the shop and purchase dialogue the gaps between dark letters
    # mimic thin white strokes. Their solid pale backing spans much of
    # the panel. Check only this lane, never suppress the left toast.
    if np.unique(rows[lengths >= w * .28]).size >= max(4, round(h * .05)):
        return False
    strokes = np.bincount(rows[lengths <= max(2, round(w*.025))])
    return np.count_nonzero(strokes >= 4) >= max(3, round(h*.025))


def _pending_reward_rows(frame: CaptureFrame) -> tuple[int, float]:
    """Return an occupancy mask and a ranking hint, never an event."""
    if frame.width < 320 or frame.height < 180:
        return 0, 0.
    menu = _blocking_menu(frame)
    if menu in {"chat", "event"}:
        return 0, 0.
    ribbon = _supports_reward_ribbon(frame)
    rows = _STACKED_BANNER_ROWS_16_10 if ribbon else _STACKED_BANNER_ROWS_16_9
    reference = (2560, 1600) if ribbon else DEFAULT_REFERENCE_SIZE
    mask = 0
    score = 0.
    for index, row in enumerate(rows):
        rect = _anchored_roi("row", row, reference, "center_left").for_frame(frame)
        quality = _ribbon_score(frame, rect) if ribbon else float(_has_text(frame, rect))
        if quality:
            mask |= 1 << index
            score = max(score, quality)
    if _dialogue_glyphs(frame, default_catch_panel_rois()[1].for_frame(frame)):
        mask |= 1 << len(rows)
    return mask, score


def _pending_victim(rows: Sequence[int], scores: Sequence[float]) -> int:
    """Keep transitions and the best buffered image of a transient result."""
    for i, row in enumerate(rows):
        if not row and i+1 < len(rows) and rows[i+1] == 0 and (i == 0 or rows[i-1] == 0):
            return i
    # Score each contiguous run separately. Never let a sharper second
    # reward displace the only legible frame of the first one.
    redundant = []
    start = 0
    while start < len(rows):
        end = start+1
        while end < len(rows) and rows[end] == rows[start]:
            end += 1
        if rows[start] and end-start > 1:
            best = max(range(start, end), key=scores.__getitem__)
            redundant.extend(i for i in range(start, end) if i != best)
        start = end
    if redundant:
        return min(redundant, key=lambda i: (i == 0 or i+1 == len(rows)
                                             or rows[i-1] != rows[i+1], scores[i]))
    return next((i for i, row in enumerate(rows) if not row), 0)


@dataclass(slots=True)
class _FrameView:
    """Zero-copy numpy view wrapper for pre-copy gate inspection inside WGC callbacks."""

    width: int
    height: int
    payload: object
    scene_rect: tuple[int, int, int, int] | None = None
    pixel_format: str = "BGRA32"
    stride: int | None = None
    horizontal_scale: float = 1.0


class _GraphicsCaptureStream:
    """Persistent WGC stream with OS-level pacing and a bounded pending-frame ring.

    The overlay polls more slowly than WGC delivers compositor frames.  Passing
    ``minimum_update_interval`` paces DWM/D3D11 staging transfers at the OS
    level (<= 10 Hz active gameplay, <= 2 Hz while hidden on menus, 0 Hz when
    paused/closed in the background), and pre-copy gate inspection avoids
    allocating 16 MB BGRA payloads for closed-gate menu frames.
    """

    ACTIVE_MIN_UPDATE_INTERVAL_MS = 100
    MENU_IDLE_MIN_UPDATE_INTERVAL_MS = 500
    IDLE_GAMEPLAY_COPY_INTERVAL_S = 0.125
    ACTIVE_BANNER_COPY_INTERVAL_S = 0.100
    MENU_IDLE_COPY_INTERVAL_S = 0.50
    # Require >= 10 menu probes (~5s sustained menu) before stopping/restarting
    # WGC to 500ms OS pacing. Brief menus/dialogs/bag glances skip BGRA copies
    # at 0.50s in the callback with zero 600-1350ms WGC teardown blackout.
    MENU_IDLE_RECONFIGURE_PROBES = 10
    MAX_QUIET_STATIC_REUSES = 4
    MAX_WGC_SELF_HEAL_RECREATES = 1

    def __init__(
        self,
        backend: _GraphicsWindowCaptureBackend,
        window_handle: int,
        *,
        buffer_size: int = DEFAULT_CAPTURE_RING_SIZE,
    ) -> None:
        if buffer_size <= 0:
            raise ValueError("buffer_size must be positive")
        try:
            from windows_capture import WindowsCapture
        except (ImportError, OSError) as exc:
            raise WindowCaptureError(f"Windows Graphics Capture unavailable: {exc}. Run .\\setup_ocr.ps1") from exc
        self._windows_capture_cls = WindowsCapture
        self._backend = backend
        self.window_handle = int(window_handle)
        self._ready = Event()
        self._closed = Event()
        self._condition = Condition()
        self._lifecycle_lock = Lock()
        self._frames = deque(maxlen=buffer_size)
        self._has_pending_reward = False
        self._last_rows = 0
        self._buffer_size = buffer_size
        self._dropped_frames = 0
        self.pending_reward_drops = 0
        self.skipped = 0
        self.background_skipped = 0
        self.frames_copied = 0
        self.reconfigure_count = 0
        self._last_copy = 0.0
        self._menu_idle = False
        self._menu_idle_streak = 0
        self._paused = False
        self._reconfiguring = False
        self._current_interval_ms: int | None = self.ACTIVE_MIN_UPDATE_INTERVAL_MS
        self._desired_interval_ms: int | None = self.ACTIVE_MIN_UPDATE_INTERVAL_MS
        self._stack_digest: bytes | None = None
        self._gate = GameplaySurfaceGate(hysteresis_frames=3)
        self.gameplay_blocked_at: float | None = None
        self.latest_dock_tier: str | None = None
        self.latest_dock_monotonic: float | None = None
        self._hsv_stamina: HsvStaminaOcr | None = None
        self._fast_stamina_roi_cache: dict[str, tuple[bytes, int | None, tuple[int, int, int, int], float]] = {}
        self._fast_stamina_sig: tuple[tuple[int, int, int, int], int] | None = None
        self._fast_stamina_stable = 0
        self._fast_stamina_seq = 0
        self._fast_stamina_last_emitted: int | None = None
        self._fast_stamina_queue: deque[GameplayHudMetricsFrame] = deque(maxlen=16)
        self.client_pixels = hasattr(backend, "_client_crop")
        self.arrivals = ()
        self.arrival_monotonic = ()
        self.scene_rects = ()
        self.gate_evidences = ()
        self._error: Exception | None = None
        self._control = None
        self._capture = None
        self._closed_by_user = False
        self._win_build = _windows_build_number()
        self.capture_tier: str = "wgc_uninitialized"
        self._supports_interval_reconfigure = False
        self._wgc_valid_frames = 0
        self._wgc_black_streak = 0
        self._last_delivered_item: tuple | None = None
        self._consecutive_quiet_reuses: int = 0
        self._wgc_recreate_attempts: int = 0
        self._prefer_no_interval_tier: bool = False
        self.hdr_status = detect_windows_hdr_display(self.window_handle)
        self._hdr_warned = False
        self.hdr_tonemapped_frames = 0
        if self.hdr_status.hdr_active:
            _LOG.warning(
                "Windows HDR display detected (%s); ROI-only Reinhard SDR LUT armed (0%% SDR overhead).",
                self.hdr_status.detail,
            )
            self._hdr_warned = True
        with self._lifecycle_lock:
            self._start_capture_locked(self._current_interval_ms)

    def _create_capture(self, interval_ms: int | None):
        """Compatibility helper creating the highest-tier WGC instance."""
        last_exc: Exception | None = None
        for _tier_name, kwargs, _eff_interval in _build_wgc_tier_candidates(
            self.window_handle, interval_ms, windows_build=self._win_build,
        ):
            try:
                return self._windows_capture_cls(**kwargs)
            except Exception as exc:
                last_exc = exc
        raise WindowCaptureError(
            f"Windows Graphics Capture failed to construct (os_build={self._win_build}): {last_exc}"
        ) from last_exc

    def _on_frame_arrived(self, frame, _control) -> None:
        backend = self._backend
        if self._closed_by_user or self._paused or self._reconfiguring:
            self.skipped += 1
            return
        is_fg = (
            backend.is_foreground_or_owned(self.window_handle)
            if hasattr(backend, "is_foreground_or_owned")
            else backend.user32.GetForegroundWindow() == self.window_handle
        )
        if backend.foreground_only and not is_fg:
            self._gate.reset()
            self._stack_digest = None
            self._menu_idle = False
            self._menu_idle_streak = 0
            self.latest_dock_tier = None
            self.latest_dock_monotonic = None
            self._reset_fast_stamina_locked()
            self.gameplay_blocked_at = time.monotonic()
            self.background_skipped += 1
            return
        now = time.monotonic()
        # Gate pixel work strictly to actual consumer cadence:
        # <= 2 Hz (500ms) while hidden on menus/Terraforming/dialogue/bag drawer,
        # <= 10 Hz (100ms) during active reward banner scrolling, and
        # 8 Hz (125ms) during normal open-world gameplay.
        min_interval = (
            self.MENU_IDLE_COPY_INTERVAL_S
            if self._menu_idle
            else (self.ACTIVE_BANNER_COPY_INTERVAL_S if self._last_rows else self.IDLE_GAMEPLAY_COPY_INTERVAL_S)
        )
        if self._closed_by_user or self._paused or now - self._last_copy < min_interval:
            self.skipped += 1
            return
        self._last_copy = now
        stamp = datetime.now(timezone.utc)
        width, height = frame.width, frame.height
        pixels = frame.frame_buffer
        try:
            if hasattr(backend, "_is_iconic") and backend._is_iconic(self.window_handle):
                self.skipped += 1
                return
            if self.client_pixels:
                # Rank and gate the same client pixels that OCR receives.
                # A window border must not move the shortcut or ribbon ROI.
                x, y, width, height = backend._client_crop(self.window_handle, width, height)
                pixels = pixels[y:y+height, x:x+width]
            if hasattr(backend, "_is_iconic") and backend._is_iconic(self.window_handle):
                self.skipped += 1
                return
            if width <= 0 or height <= 0:
                raise WindowCaptureError("invalid WGC frame stride")
            if width >= 64 and height >= 64 and _pixels_all_black(pixels, width, height):
                if self._wgc_valid_frames == 0:
                    self._wgc_black_streak += 1
                    if self._wgc_black_streak >= 6:
                        _LOG.warning(
                            "[CAPTURE_BLACK_FRAMES] WGC consecutive all-black frames (os_build=%s backend=%s streak=%d); triggering PrintWindow/BitBlt fallback",
                            self._win_build, self.capture_tier, self._wgc_black_streak,
                        )
                        raise WgcFallbackRequired(
                            f"{self.capture_tier} returned {self._wgc_black_streak} consecutive all-black frames (os_build={self._win_build})"
                        )
            else:
                self._wgc_valid_frames += 1
                self._wgc_black_streak = 0
            hdr_tonemapped = False
            if getattr(pixels, "dtype", None) is not None and pixels.dtype.kind == "f":
                pixels = tonemap_hdr_bgra(pixels, reference_white_nits=self.hdr_status.sdr_white_nits)
                self.hdr_tonemapped_frames += 1
                hdr_tonemapped = True
            scene_rect = _scene_rect(width, height, pixels)
            gate_evidence: GameplaySurfaceEvidence | None = None
            if backend.foreground_only:
                view_hint = _FrameView(width, height, pixels, scene_rect=scene_rect, stride=width * 4)
                self._gate.last_evidence = None
                is_gameplay = bool(self._gate.is_gameplay(view_hint))
                gate_evidence = self._gate.last_evidence
                if not is_gameplay:
                    # Closed-gate menu/Terraforming/dialogue/bag surface:
                    # skip the 16 MB BGRA copy completely and pace DWM/D3D11
                    # down to <= 2 Hz once menu-idle persists.
                    self.gameplay_blocked_at = now
                    self._menu_idle = True
                    self._menu_idle_streak += 1
                    if self._menu_idle_streak >= self.MENU_IDLE_RECONFIGURE_PROBES:
                        self._desired_interval_ms = self.MENU_IDLE_MIN_UPDATE_INTERVAL_MS
                    self._stack_digest = None
                    self.latest_dock_tier = None
                    self.latest_dock_monotonic = None
                    self._reset_fast_stamina_locked()
                    payload = None
                    ranking = (0, 0.)
                else:
                    self._menu_idle = False
                    self._menu_idle_streak = 0
                    self._desired_interval_ms = self.ACTIVE_MIN_UPDATE_INTERVAL_MS
                    if not hdr_tonemapped and not self.hdr_status.hdr_active and not self._hdr_warned:
                        clipped, ratio = detect_hdr_luminance_clipping(pixels, ratio_threshold=0.55)
                        if clipped:
                            self._hdr_warned = True
                            _LOG.warning(
                                "High luminance clipping detected on WGC frame (ratio=%.2f); check Windows HDR settings.",
                                ratio,
                            )
                    payload = pixels.tobytes()
                    if len(payload) != width * height * 4:
                        raise WindowCaptureError("invalid WGC frame stride")
                    self.frames_copied += 1
                    hint = CaptureFrame("pending", stamp, width, height, payload, "BGRA32",
                                        width * 4, scene_rect,
                                        hdr_active=self.hdr_status.hdr_active,
                                        sdr_white_nits=self.hdr_status.sdr_white_nits)
                    # Zero-OCR pixel-only dock-tier telemetry (<0.2ms) updated
                    # at live WGC cadence so Status Bar tier transitions never
                    # stall behind neural OCR work.
                    self.latest_dock_tier = detect_status_dock_tier(hint, current_tier=self.latest_dock_tier)
                    self.latest_dock_monotonic = now
                    self._sample_fast_stamina(hint)
                    # Fast downsampled pixel-diff on the left banner stack ROI:
                    # skips redundant full row scoring when idle & pixels unchanged.
                    stack_roi = (_BANNER_STACK_DIFF_16_10 if _supports_reward_ribbon(hint) else _BANNER_STACK_DIFF_16_9).for_frame(hint)
                    stack_crop = _bgr(hint, stack_roi)[::4, ::4, :]
                    stack_digest = hashlib.blake2s(stack_crop.tobytes(), digest_size=12).digest()
                    if self._last_rows == 0 and stack_digest == self._stack_digest:
                        ranking = (0, 0.)
                    else:
                        self._stack_digest = stack_digest
                        ranking = _pending_reward_rows(hint)
            else:
                if not hdr_tonemapped and not self.hdr_status.hdr_active and not self._hdr_warned:
                    clipped, ratio = detect_hdr_luminance_clipping(pixels, ratio_threshold=0.55)
                    if clipped:
                        self._hdr_warned = True
                        _LOG.warning(
                            "High luminance clipping detected on WGC frame (ratio=%.2f); check Windows HDR settings.",
                            ratio,
                        )
                payload = pixels.tobytes()
                if len(payload) != width * height * 4:
                    raise WindowCaptureError("invalid WGC frame stride")
                self.frames_copied += 1
                hint = CaptureFrame("pending", stamp, width, height, payload, "BGRA32",
                                    width * 4, scene_rect,
                                    hdr_active=self.hdr_status.hdr_active,
                                    sdr_white_nits=self.hdr_status.sdr_white_nits)
                self.latest_dock_tier = detect_status_dock_tier(hint, current_tier=self.latest_dock_tier)
                self.latest_dock_monotonic = now
                self._sample_fast_stamina(hint)
                stack_roi = (_BANNER_STACK_DIFF_16_10 if _supports_reward_ribbon(hint) else _BANNER_STACK_DIFF_16_9).for_frame(hint)
                stack_crop = _bgr(hint, stack_roi)[::4, ::4, :]
                stack_digest = hashlib.blake2s(stack_crop.tobytes(), digest_size=12).digest()
                if self._last_rows == 0 and stack_digest == self._stack_digest:
                    ranking = (0, 0.)
                else:
                    self._stack_digest = stack_digest
                    ranking = _pending_reward_rows(hint)
        except Exception as exc:
            self.gameplay_blocked_at = now
            with self._condition:
                if isinstance(exc, WgcFallbackRequired):
                    self._frames.clear()
                    self._has_pending_reward = False
                self._error = exc
                self._condition.notify_all()
            return
        item = (width, height, payload, stamp, now, *ranking, scene_rect, gate_evidence)
        with self._condition:
            self._consecutive_quiet_reuses = 0
            self._wgc_recreate_attempts = 0
            if payload is not None:
                self._last_delivered_item = item
            if self._menu_idle:
                # Never queue dozens of menu frames while idle.
                self._frames.clear()
            elif len(self._frames) == self._buffer_size:
                victim = _pending_victim([old[5] for old in self._frames], [old[6] for old in self._frames])
                self.pending_reward_drops += bool(self._frames[victim][5])
                del self._frames[victim]
                self._dropped_frames += 1
            self._frames.append(item)
            self._has_pending_reward = any(bool(old[5]) for old in self._frames)
            self._ready.set()
            self._condition.notify_all()

    def _target_window_inactive_reason(self) -> str | None:
        """Return a non-failure reason when WGC silence is expected (minimized/unfocused/paused/closed)."""
        if self._closed_by_user:
            return "Windows Graphics Capture stream closed"
        if self._paused:
            return "Windows Graphics Capture stream is paused"
        backend = self._backend
        user32 = getattr(backend, "user32", None)
        hwnd = self.window_handle
        if user32 is not None:
            is_win = getattr(user32, "IsWindow", None)
            if callable(is_win):
                try:
                    if not is_win(wintypes.HWND(hwnd)):
                        return "selected window is no longer valid"
                except Exception:
                    pass
            is_vis = getattr(user32, "IsWindowVisible", None)
            if callable(is_vis):
                try:
                    if not is_vis(wintypes.HWND(hwnd)):
                        return "selected window is not visible"
                except Exception:
                    pass
        is_iconic = getattr(backend, "_is_iconic", None) or getattr(backend, "_is_window_iconic", None)
        if callable(is_iconic):
            try:
                if is_iconic(hwnd):
                    return "target window is minimized (IsIconic)"
            except Exception:
                pass
        if getattr(backend, "foreground_only", False):
            is_fg_fn = getattr(backend, "is_foreground_or_owned", None)
            try:
                if callable(is_fg_fn):
                    is_fg = bool(is_fg_fn(hwnd))
                elif user32 is not None and callable(getattr(user32, "GetForegroundWindow", None)):
                    is_fg = int(user32.GetForegroundWindow()) == int(hwnd)
                else:
                    is_fg = True
                if not is_fg:
                    return "selected window is not foreground"
            except Exception:
                pass
        return None

    def _on_closed(self) -> None:
        with self._condition:
            if not self._closed_by_user and not self._reconfiguring and not self._paused:
                self.gameplay_blocked_at = time.monotonic()
                inactive_reason = self._target_window_inactive_reason()
                if inactive_reason is not None:
                    self._error = WindowCaptureError(inactive_reason)
                else:
                    self._error = WgcFallbackRequired(
                        f"{self.capture_tier} stream closed unexpectedly (os_build={self._win_build})"
                    )
            if not self._reconfiguring and not self._paused:
                self._closed.set()
            self._ready.set()
            self._condition.notify_all()

    def _start_capture_locked(self, interval_ms: int | None) -> None:
        errors: list[str] = []
        effective_interval = None if self._prefer_no_interval_tier else interval_ms
        tiers = _build_wgc_tier_candidates(
            self.window_handle, effective_interval, windows_build=self._win_build,
        )
        if not tiers:
            _LOG.warning(
                "[CAPTURE_WGC_UNSUPPORTED] WGC unsupported on Windows build %s; falling back to read-only PrintWindow/BitBlt",
                self._win_build,
            )
            raise WindowCaptureError(
                f"Windows Graphics Capture unsupported on os_build={self._win_build}; PrintWindow/BitBlt fallback required"
            )
        for tier_name, kwargs, eff_interval in tiers:
            try:
                capture = self._windows_capture_cls(**kwargs)
            except Exception as exc:
                errors.append(f"{tier_name}(init): {exc}")
                continue

            @capture.event
            def on_frame_arrived(frame, control):
                self._on_frame_arrived(frame, control)

            @capture.event
            def on_closed():
                self._on_closed()

            try:
                control = capture.start_free_threaded()
            except Exception as exc:
                errors.append(f"{tier_name}(start): {exc}")
                continue

            is_fin = getattr(control, "is_finished", None)
            if callable(is_fin) and is_fin() and self._wgc_valid_frames == 0 and not self._frames:
                err_detail = "capture thread exited immediately"
                try:
                    control.wait()
                except Exception as exc:
                    err_detail = str(exc)
                errors.append(f"{tier_name}(async_start): {err_detail}")
                continue

            prev_tier = self.capture_tier
            self._capture = capture
            self._control = control
            self._current_interval_ms = eff_interval
            self.capture_tier = tier_name
            self._supports_interval_reconfigure = tier_name == "wgc_win11_24h2"
            if prev_tier != tier_name:
                if tier_name == "wgc_win11_24h2":
                    _LOG.info(
                        "WGC stream active (os_build=%s backend=%s interval_ms=%s)",
                        self._win_build, tier_name, eff_interval,
                    )
                else:
                    _LOG.warning(
                        "WGC stream using compatibility tier (os_build=%s backend=%s prior_errors=%s)",
                        self._win_build, tier_name, "; ".join(errors[:2]) or "none",
                    )
            return

        _LOG.warning(
            "[CAPTURE_WGC_FAILED] WGC failed across all compatibility tiers (os_build=%s errors=%s); falling back to PrintWindow/BitBlt",
            self._win_build, "; ".join(errors),
        )
        raise WindowCaptureError(
            f"Windows Graphics Capture failed across all compatibility tiers (os_build={self._win_build}): {'; '.join(errors)}"
        )

    def _stop_capture_locked(self) -> None:
        control, self._control = self._control, None
        capture, self._capture = self._capture, None
        if control is not None:
            stop_fn = getattr(control, "stop", None)
            if callable(stop_fn):
                try:
                    stop_fn()
                except Exception:
                    pass
            wait_fn = getattr(control, "wait", None)
            if callable(wait_fn):
                def _wait_bg() -> None:
                    try:
                        wait_fn()
                    except Exception:
                        pass

                waiter = Thread(target=_wait_bg, name="pep-hud-wgc-dispose", daemon=True)
                waiter.start()
                waiter.join(timeout=1.5)
            close_ctrl = getattr(control, "close", None)
            if callable(close_ctrl):
                try:
                    close_ctrl()
                except Exception:
                    pass
        if capture is not None:
            close_cap = getattr(capture, "close", None)
            if callable(close_cap):
                try:
                    close_cap()
                except Exception:
                    pass
        del control
        del capture

    def _recreate_wgc_session(self, *, reason: str, drop_min_interval: bool = True) -> bool:
        """Dispose wedged/closed WGC session completely and recreate a clean native WGC stream.

        Keeps WGC as Primary #1 on Windows 11 Build 26100+ (24H2/25H2/26300) when
        a ContentSize/DWM glitch or ``minimum_update_interval`` frame-pool wedge occurs,
        only escalating to PrintWindow/BitBlt fallback if clean WGC recreation also fails.
        """
        with self._lifecycle_lock:
            if self._closed_by_user or self._paused:
                return False
            if self._wgc_recreate_attempts >= self.MAX_WGC_SELF_HEAL_RECREATES:
                return False
            self._wgc_recreate_attempts += 1
            if drop_min_interval:
                self._prefer_no_interval_tier = True
            self._reconfiguring = True
            try:
                _LOG.info(
                    "Recreating WGC capture session cleanly (os_build=%s attempt=%d/%d drop_min_interval=%s reason=%s)",
                    self._win_build,
                    self._wgc_recreate_attempts,
                    self.MAX_WGC_SELF_HEAL_RECREATES,
                    drop_min_interval,
                    reason,
                )
                self._stop_capture_locked()
                with self._condition:
                    self._error = None
                    self._closed.clear()
                    self._frames.clear()
                    self._has_pending_reward = False
                    self._consecutive_quiet_reuses = 0
                if self._closed_by_user or self._paused:
                    return False
                next_interval = None if self._prefer_no_interval_tier else self._current_interval_ms
                self._start_capture_locked(next_interval)
                self.reconfigure_count += 1
                return True
            except WindowCaptureError as exc:
                with self._condition:
                    self._error = WgcFallbackRequired(str(exc))
                    self._condition.notify_all()
                return False
            finally:
                self._reconfiguring = False

    def _reconfigure_interval(self, interval_ms: int) -> None:
        # Avoid tearing down & recreating Win11 24H2/25H2 GraphicsCaptureSession on
        # menu open/close: _on_frame_arrived already paces copies to <=2 Hz on menu-idle
        # without incurring 600-1350ms WGC teardown blackouts or Build 26300 wedges.
        self._current_interval_ms = interval_ms
        return

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def current_interval_ms(self) -> int | None:
        return self._current_interval_ms

    @property
    def menu_idle(self) -> bool:
        return self._menu_idle

    def pause(self) -> None:
        """Stop WGC frame delivery completely while backgrounded/paused (0 copies/sec)."""
        with self._lifecycle_lock:
            if self._closed_by_user or self._paused:
                return
            self._paused = True
            self._stop_capture_locked()
            self._gate.reset()
            self._stack_digest = None
            self._menu_idle = False
            self._menu_idle_streak = 0
            self.latest_dock_tier = None
            self.latest_dock_monotonic = None
            self._reset_fast_stamina_locked()
            with self._condition:
                self._frames.clear()
                self._last_delivered_item = None
                self._consecutive_quiet_reuses = 0
                self._has_pending_reward = False

    def resume(self) -> None:
        """Resume WGC frame delivery after a pause."""
        with self._lifecycle_lock:
            if self._closed_by_user or not self._paused:
                return
            self._paused = False
            self._desired_interval_ms = self.ACTIVE_MIN_UPDATE_INTERVAL_MS
            self._start_capture_locked(self._desired_interval_ms)

    def _reset_fast_stamina_locked(self) -> None:
        self._fast_stamina_roi_cache.clear()
        self._fast_stamina_sig = None
        self._fast_stamina_stable = 0
        self._fast_stamina_last_emitted = None
        with self._condition:
            self._fast_stamina_queue.clear()

    def _sample_fast_stamina(self, hint: CaptureFrame) -> None:
        """Read stamina in <0.6ms via pixel-diff-cached HsvStaminaOcr on the WGC tick.

        Never invokes PP-OCRv5. Enqueues confirmed (2-frame) stamina changes so
        the Status Bar updates ``TL -36 -> -37 -> -38`` in real time without
        waiting behind slower banner OCR passes.
        """
        if not (_supports_reward_ribbon(hint) and hint.pixel_format == "BGRA32" and hint.payload is not None):
            return
        if self._hsv_stamina is None:
            self._hsv_stamina = HsvStaminaOcr()
        best: tuple[int, tuple[int, int, int, int], float] | None = None
        for key in ("stamina_digits", "stamina_digits_shifted"):
            try:
                region = _RIBBON_ROIS[key].for_frame(hint)
            except ValueError:
                continue
            digest = hashlib.blake2s(_bgr(hint, region).tobytes(), digest_size=12).digest()
            cached = self._fast_stamina_roi_cache.get(key)
            if cached is not None and cached[0] == digest and cached[2] == region:
                parsed, _, conf = cached[1], cached[2], cached[3]
                if parsed is not None and (best is None or conf > best[2]):
                    best = (parsed, region, conf)
                    if key == "stamina_digits" and conf >= 0.90:
                        break
                continue
            if not GameplayHudMetricsAdapter._digit_strokes(hint, region):
                self._fast_stamina_roi_cache[key] = (digest, None, region, 0.0)
                continue
            try:
                result = self._hsv_stamina.read(hint, region)
            except Exception:
                continue
            raw = (result.get("stamina_current") or "").strip()
            conf = float(result.field_confidence.get("stamina_current", 0.0))
            parsed = (
                FarmHudAdapter._parse_number(raw)
                if (raw and len(raw) <= 3 and conf >= 0.85)
                else None
            )
            self._fast_stamina_roi_cache[key] = (digest, parsed, region, conf)
            if parsed is not None and (best is None or conf > best[2]):
                best = (parsed, region, conf)
                if key == "stamina_digits" and conf >= 0.90:
                    break
        if best is None:
            self._fast_stamina_sig = None
            self._fast_stamina_stable = 0
            return
        stamina_val, region, conf = best
        sig = (region, stamina_val)
        if sig == self._fast_stamina_sig:
            self._fast_stamina_stable += 1
        else:
            self._fast_stamina_sig = sig
            self._fast_stamina_stable = 1
        if self._fast_stamina_stable >= 2 and stamina_val != self._fast_stamina_last_emitted:
            self._fast_stamina_seq += 1
            self._fast_stamina_last_emitted = stamina_val
            snap = GameplayHudMetricsFrame(
                frame_id=f"fast-stamina-{self.window_handle}-{self._fast_stamina_seq}",
                captured_at=hint.captured_at,
                stamina_current=stamina_val,
                farm=None,
                stable=True,
                regions={"stamina_current": region},
                evidence={
                    "method": "fast_hsv_stamina",
                    "stable_frames": self._fast_stamina_stable,
                    "confidence": {"stamina_current": conf},
                    "farm_surface": False,
                },
            )
            with self._condition:
                self._fast_stamina_queue.append(snap)

    def drain_fast_stamina(self) -> tuple["GameplayHudMetricsFrame", ...]:
        """Drain confirmed <1ms HsvStaminaOcr snapshots for immediate UI updates."""
        with self._condition:
            if not self._fast_stamina_queue:
                return ()
            items = tuple(self._fast_stamina_queue)
            self._fast_stamina_queue.clear()
            return items

    def drain_frames(self, timeout: float = 2.5) -> tuple[tuple[int, int, bytes | None], ...]:
        """Drain in order, yielding to the UI at the first new foreground row.

        WGC is event-driven (``FrameArrived`` fires only when pixels repaint):
        - If the window is minimized, unfocused, hidden, paused, or closed: raise a
          clean non-failure ``WindowCaptureError`` (0 WGC strikes, 0 warning spam).
        - If WGC already delivered valid frames and the capture thread is still alive
          with a static/unchanged scene for 2.5s: reuse the last valid frame cleanly
          (up to ``MAX_QUIET_STATIC_REUSES``) without tearing down WGC or warning.
        - If WGC unexpectedly closes or stays silent past the static threshold on an
          active foreground window: first attempt 1 clean full-disposal WGC session
          recreation (keeping WGC Primary #1), and ONLY raise ``WgcFallbackRequired``
          if genuine WGC recreation also fails.
        """
        for _cycle in range(2):
            deadline = time.monotonic() + timeout
            needs_recreate_reason: str | None = None
            with self._condition:
                if isinstance(self._error, WgcFallbackRequired):
                    inactive = self._target_window_inactive_reason()
                    if inactive is not None:
                        raise WindowCaptureError(inactive)
                    if (
                        self._wgc_recreate_attempts < self.MAX_WGC_SELF_HEAL_RECREATES
                        and self._wgc_valid_frames > 0
                        and "all-black" not in str(self._error).casefold()
                    ):
                        needs_recreate_reason = str(self._error)
                    else:
                        raise self._error
                while needs_recreate_reason is None and not self._frames:
                    if self._error is not None:
                        if (
                            isinstance(self._error, WgcFallbackRequired)
                            and self._wgc_recreate_attempts < self.MAX_WGC_SELF_HEAL_RECREATES
                            and self._wgc_valid_frames > 0
                            and "all-black" not in str(self._error).casefold()
                        ):
                            needs_recreate_reason = str(self._error)
                            break
                        raise self._error
                    inactive_now = self._target_window_inactive_reason()
                    if inactive_now is not None:
                        raise WindowCaptureError(inactive_now)
                    control = self._control
                    is_fin = getattr(control, "is_finished", None) if control is not None else None
                    if callable(is_fin) and is_fin():
                        if (
                            self._wgc_recreate_attempts < self.MAX_WGC_SELF_HEAL_RECREATES
                            and self._wgc_valid_frames > 0
                        ):
                            needs_recreate_reason = "capture_thread_exited"
                            break
                        _log_capture_warning_rate_limited(
                            "CAPTURE_WGC_FAILED",
                            (
                                f"WGC capture thread terminated unexpectedly "
                                f"(os_build={self._win_build} backend={self.capture_tier} valid_frames={self._wgc_valid_frames}); "
                                "falling back to PrintWindow/BitBlt"
                            ),
                            cooldown_s=30.0,
                        )
                        raise WgcFallbackRequired(
                            f"{self.capture_tier} capture thread exited (os_build={self._win_build})"
                        )
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        inactive_at_timeout = self._target_window_inactive_reason()
                        if inactive_at_timeout is not None:
                            raise WindowCaptureError(inactive_at_timeout)
                        # Case A (Static scene / no repaint): WGC is healthy and alive,
                        # and we already have a valid delivered frame -> reuse it cleanly
                        # without tearing down WGC or logging a false failure!
                        if (
                            self._wgc_valid_frames > 0
                            and self._last_delivered_item is not None
                            and self._consecutive_quiet_reuses < self.MAX_QUIET_STATIC_REUSES
                        ):
                            self._consecutive_quiet_reuses += 1
                            prev_item = self._last_delivered_item
                            now_reuse = time.monotonic()
                            stamp_reuse = datetime.now(timezone.utc)
                            self.arrivals = (stamp_reuse,)
                            self.arrival_monotonic = (now_reuse,)
                            self.scene_rects = (prev_item[7],)
                            self.gate_evidences = (prev_item[8],)
                            return ((prev_item[0], prev_item[1], prev_item[2]),)
                        # Case C: Sustained silence past static window -> attempt 1 clean WGC recreation
                        if (
                            self._wgc_recreate_attempts < self.MAX_WGC_SELF_HEAL_RECREATES
                            and self._wgc_valid_frames > 0
                            and self._control is not None
                        ):
                            needs_recreate_reason = f"sustained_quiet_timeout_{timeout:.1f}s"
                            break
                        _log_capture_warning_rate_limited(
                            "CAPTURE_WGC_FAILED",
                            (
                                f"WGC returned no frame within {timeout:.1f}s "
                                f"(os_build={self._win_build} backend={self.capture_tier} valid_frames={self._wgc_valid_frames}); "
                                "falling back to PrintWindow/BitBlt"
                            ),
                            cooldown_s=30.0,
                        )
                        raise WgcFallbackRequired(
                            f"{self.capture_tier} returned no frames within {timeout:.1f} seconds (os_build={self._win_build})"
                        )
                    self._condition.wait(min(remaining, 0.25))

                if needs_recreate_reason is None:
                    batch = []
                    rewards = 0
                    while self._frames:
                        item = self._frames.popleft()
                        batch.append(item)
                        new_rows = item[5] & ~self._last_rows
                        self._last_rows = item[5]
                        # A long run of toasts used to hold the UI for up to eight
                        # sequential OCR passes. Leave unprocessed captures queued
                        # with their timestamps and let settlement run between pairs.
                        rewards += bool(item[5])
                        if self._backend.foreground_only and (new_rows or rewards >= 2):
                            break
                    self._has_pending_reward = any(bool(old[5]) for old in self._frames)
                    self.arrivals = tuple(item[3] for item in batch)
                    self.arrival_monotonic = tuple(item[4] for item in batch)
                    self.scene_rects = tuple(item[7] for item in batch)
                    self.gate_evidences = tuple(item[8] for item in batch)
                    return tuple(item[:3] for item in batch)

            # Perform clean full-disposal WGC self-heal outside self._condition lock
            if not self._recreate_wgc_session(reason=needs_recreate_reason, drop_min_interval=True):
                with self._condition:
                    err = self._error
                if isinstance(err, WgcFallbackRequired):
                    raise err
                raise WgcFallbackRequired(
                    f"{self.capture_tier} recreation failed ({needs_recreate_reason}; os_build={self._win_build})"
                )

        raise WgcFallbackRequired(
            f"{self.capture_tier} returned no frames after recreation (os_build={self._win_build})"
        )

    @property
    def has_pending_reward(self) -> bool:
        """True when at least one undrained compositor frame carries a reward-row signal."""
        return bool(self._has_pending_reward)

    @property
    def dropped_frames(self) -> int:
        """Number of compositor frames evicted before a poll drained them."""

        with self._condition:
            return self._dropped_frames

    def next_frame(self, timeout: float = 2.0) -> tuple[int, int, bytes | None]:
        """Compatibility helper returning only the newest pending frame."""

        return self.drain_frames(timeout)[-1]

    def close(self) -> None:
        with self._lifecycle_lock:
            if self._closed_by_user:
                return
            self._closed_by_user = True
            self._paused = False
            self._stop_capture_locked()
            self._closed.set()
            with self._condition:
                self._frames.clear()
                self._last_delivered_item = None
                self._consecutive_quiet_reuses = 0
                self._has_pending_reward = False
                self._condition.notify_all()


class _GdiFallbackCaptureStream:
    """Read-only PrintWindow/BitBlt capture stream matching ``_GraphicsCaptureStream``.

    Activated automatically on Windows 10 (<1903/1809–22H2), Windows 11 (21H2–23H2),
    or GPU drivers where WGC fails, times out, or produces all-black frames.
    Reuses one compatible DC + 32-bit top-down DIBSection and runs the exact same
    ``GameplaySurfaceGate``, dock-tier, fast stamina, and reward-row logic as WGC.
    """

    def __init__(self, backend: "_GraphicsWindowCaptureBackend", window_handle: int) -> None:
        self._backend = backend
        self.window_handle = int(window_handle)
        self._gate = GameplaySurfaceGate(hysteresis_frames=3)
        self._gdi_cache: dict[str, object] = {}
        self._lock = Lock()
        self._paused = False
        self._closed_by_user = False
        self._menu_idle = False
        self.capture_tier = "gdi_printwindow"
        self.client_pixels = True
        self.gameplay_blocked_at: float | None = None
        self.latest_dock_tier: str | None = None
        self.latest_dock_monotonic: float | None = None
        self._hsv_stamina: HsvStaminaOcr | None = None
        self._fast_stamina_roi_cache: dict[str, tuple[bytes, int | None, tuple[int, int, int, int], float]] = {}
        self._fast_stamina_sig: tuple[tuple[int, int, int, int], int] | None = None
        self._fast_stamina_stable = 0
        self._fast_stamina_seq = 0
        self._fast_stamina_last_emitted: int | None = None
        self._fast_stamina_queue: deque[GameplayHudMetricsFrame] = deque(maxlen=16)
        self.arrivals: tuple[datetime, ...] = ()
        self.arrival_monotonic: tuple[float, ...] = ()
        self.scene_rects: tuple[tuple[int, int, int, int] | None, ...] = ()
        self.gate_evidences: tuple[GameplaySurfaceEvidence | None, ...] = ()
        self.pending_reward_drops = 0
        self.skipped = 0
        self.background_skipped = 0
        self.frames_copied = 0
        self.reconfigure_count = 0
        self._has_pending_reward = False

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def current_interval_ms(self) -> int | None:
        return None

    @property
    def menu_idle(self) -> bool:
        return self._menu_idle

    @property
    def dropped_frames(self) -> int:
        return 0

    @property
    def has_pending_reward(self) -> bool:
        return bool(self._has_pending_reward)

    def pause(self) -> None:
        with self._lock:
            self._paused = True
            self._gate.reset()
            self._menu_idle = False
            self.latest_dock_tier = None
            self.latest_dock_monotonic = None
            self._fast_stamina_roi_cache.clear()
            self._fast_stamina_sig = None
            self._fast_stamina_stable = 0
            self._fast_stamina_last_emitted = None
            self._fast_stamina_queue.clear()
            self._has_pending_reward = False

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def drain_fast_stamina(self) -> tuple["GameplayHudMetricsFrame", ...]:
        with self._lock:
            items = tuple(self._fast_stamina_queue)
            self._fast_stamina_queue.clear()
            return items

    def _sample_fast_stamina(self, hint: CaptureFrame) -> None:
        if not (_supports_reward_ribbon(hint) and hint.pixel_format == "BGRA32" and hint.payload is not None):
            return
        if self._hsv_stamina is None:
            self._hsv_stamina = HsvStaminaOcr()
        best: tuple[int, tuple[int, int, int, int], float] | None = None
        for key in ("stamina_digits", "stamina_digits_shifted"):
            try:
                region = _RIBBON_ROIS[key].for_frame(hint)
            except ValueError:
                continue
            digest = hashlib.blake2s(_bgr(hint, region).tobytes(), digest_size=12).digest()
            cached = self._fast_stamina_roi_cache.get(key)
            if cached is not None and cached[0] == digest and cached[2] == region:
                parsed, _, conf = cached[1], cached[2], cached[3]
                if parsed is not None and (best is None or conf > best[2]):
                    best = (parsed, region, conf)
                    if key == "stamina_digits" and conf >= 0.90:
                        break
                continue
            if not GameplayHudMetricsAdapter._digit_strokes(hint, region):
                self._fast_stamina_roi_cache[key] = (digest, None, region, 0.0)
                continue
            try:
                result = self._hsv_stamina.read(hint, region)
            except Exception:
                continue
            raw = (result.get("stamina_current") or "").strip()
            conf = float(result.field_confidence.get("stamina_current", 0.0))
            parsed = (
                FarmHudAdapter._parse_number(raw)
                if (raw and len(raw) <= 3 and conf >= 0.85)
                else None
            )
            self._fast_stamina_roi_cache[key] = (digest, parsed, region, conf)
            if parsed is not None and (best is None or conf > best[2]):
                best = (parsed, region, conf)
                if key == "stamina_digits" and conf >= 0.90:
                    break
        if best is None:
            self._fast_stamina_sig = None
            self._fast_stamina_stable = 0
            return
        stamina_val, region, conf = best
        sig = (region, stamina_val)
        if sig == self._fast_stamina_sig:
            self._fast_stamina_stable += 1
        else:
            self._fast_stamina_sig = sig
            self._fast_stamina_stable = 1
        if self._fast_stamina_stable >= 2 and stamina_val != self._fast_stamina_last_emitted:
            self._fast_stamina_seq += 1
            self._fast_stamina_last_emitted = stamina_val
            snap = GameplayHudMetricsFrame(
                frame_id=f"fast-stamina-gdi-{self.window_handle}-{self._fast_stamina_seq}",
                captured_at=hint.captured_at,
                stamina_current=stamina_val,
                stable=True,
                evidence={
                    "method": "fast_hsv_stamina_gdi",
                    "roi": region,
                    "confidence": round(conf, 4),
                    "stable_frames": self._fast_stamina_stable,
                },
            )
            self._fast_stamina_queue.append(snap)

    def drain_frames(self, timeout: float = 2.0) -> tuple[tuple[int, int, bytes | None], ...]:
        with self._lock:
            if self._closed_by_user:
                raise WindowCaptureError("Read-only GDI fallback capture stream is closed")
            if self._paused:
                self.skipped += 1
                raise WindowCaptureError("Read-only GDI fallback capture stream is paused")
            backend = self._backend
            is_fg = (
                backend.is_foreground_or_owned(self.window_handle)
                if hasattr(backend, "is_foreground_or_owned")
                else backend.user32.GetForegroundWindow() == self.window_handle
            )
            now = time.monotonic()
            if getattr(backend, "foreground_only", True) and not is_fg:
                self._gate.reset()
                self._menu_idle = False
                self.latest_dock_tier = None
                self.latest_dock_monotonic = None
                self.gameplay_blocked_at = now
                self.background_skipped += 1
                raise WindowCaptureError("selected window is not foreground")

            width, height, raw, tier_used = backend.capture_gdi_client(
                self.window_handle, cache=self._gdi_cache,
            )
            self.capture_tier = tier_used
            stamp = datetime.now(timezone.utc)
            scene_rect = _scene_rect(width, height, raw)
            gate_evidence: GameplaySurfaceEvidence | None = None
            payload: bytes | None = raw
            if getattr(backend, "foreground_only", True):
                hint = CaptureFrame("pending", stamp, width, height, raw, "BGRA32", width * 4, scene_rect)
                self._gate.last_evidence = None
                is_gameplay = bool(self._gate.is_gameplay(hint))
                gate_evidence = self._gate.last_evidence
                if not is_gameplay:
                    self.gameplay_blocked_at = now
                    self._menu_idle = True
                    self.latest_dock_tier = None
                    self.latest_dock_monotonic = None
                    payload = None
                else:
                    self._menu_idle = False
                    self.frames_copied += 1
                    self.latest_dock_tier = detect_status_dock_tier(hint, current_tier=self.latest_dock_tier)
                    self.latest_dock_monotonic = now
                    self._sample_fast_stamina(hint)
            else:
                self.frames_copied += 1
                hint = CaptureFrame("pending", stamp, width, height, raw, "BGRA32", width * 4, scene_rect)
                self.latest_dock_tier = detect_status_dock_tier(hint, current_tier=self.latest_dock_tier)
                self.latest_dock_monotonic = now
                self._sample_fast_stamina(hint)

            self.arrivals = (stamp,)
            self.arrival_monotonic = (now,)
            self.scene_rects = (scene_rect,)
            self.gate_evidences = (gate_evidence,)
            return ((width, height, payload),)

    def next_frame(self, timeout: float = 2.0) -> tuple[int, int, bytes | None]:
        return self.drain_frames(timeout)[-1]

    def close(self) -> None:
        with self._lock:
            self._closed_by_user = True
            self._paused = False
            self._has_pending_reward = False
            self._backend.release_gdi_cache(self._gdi_cache)


class WindowsWindowCaptureProvider(CaptureProvider):
    """Capture one visible window by title match or explicit HWND."""

    def __init__(
        self,
        *,
        title_contains: str = "PetitPlanet",
        window_handle: int | None = None,
        backend: WindowCaptureBackend | None = None,
        clock: Callable[[], datetime] | None = None,
        frame_ring_size: int = DEFAULT_CAPTURE_RING_SIZE,
        diagnostic_ring_size: int | None = None,
        frame_namespace: str = "",
        foreground_only: bool = False,
        windows_build: int | None = None,
    ) -> None:
        if window_handle is None and not title_contains.strip():
            raise ValueError("title_contains or window_handle is required")
        if frame_ring_size <= 0:
            raise ValueError("frame_ring_size must be positive")
        self.title_contains = title_contains
        self.window_handle = window_handle
        self._backend = backend or _GraphicsWindowCaptureBackend(foreground_only=foreground_only)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._sequence = 0
        self._active_window_handle: int | None = window_handle
        self._stream = None
        self._stream_handle: int | None = None
        self._capture_count = 0
        self._last_capture_ms: float | None = None
        self._last_frame_timestamp: datetime | None = None
        self._frame_ring_size = frame_ring_size
        self._frame_namespace = f"-{frame_namespace}" if frame_namespace else ""
        diag_maxlen = frame_ring_size if diagnostic_ring_size is None else max(0, int(diagnostic_ring_size))
        self._frame_ring: deque[CaptureFrame] = deque(maxlen=diag_maxlen)
        self._last_captured_frames: tuple[CaptureFrame, ...] = ()
        self._failures = self._starts = self._replayed = 0
        self._retry_at = 0.0
        self._closed_drops = self._closed_skips = self._closed_background_skips = 0
        self._closed_reward_drops = 0
        self._closed_frames_copied = 0
        self._last_gate_evidences: dict[str, GameplaySurfaceEvidence] = {}
        self._monotonic = time.monotonic
        self._win_build: int | None = _windows_build_number() if windows_build is None else int(windows_build)
        self._gdi_fallback_until: float = 0.0
        self._gdi_fallback_started_at: float = 0.0
        self._wgc_fallback_strikes: int = 0
        self._wgc_healthy_since: float | None = None
        self._gdi_black_frame_streak: int = 0
        self._gdi_healthy_frames: int = 0
        self._using_gdi_fallback: bool = False
        self._gdi_sticky_fallback: bool = False
        self._last_fallback_handle: int | None = None
        self._last_fallback_pid: int | None = None
        self._idle_since: float | None = None
        self._idle_released: bool = False
        self._idle_release_count: int = 0
        self._warn_last_logged: dict[str, tuple[str, float]] = {}

    # Safety-net fallback policy (WGC ALWAYS remains Primary #1 on all builds,
    # including Windows 11 Build 26100/26300!). Only genuine WGC creation/recreation
    # failures on active foreground frames escalate: 5s -> 30s -> 120s -> sticky GDI
    # after >= 3 genuine WGC failure cycles in a row while GDI returns healthy non-black frames.
    _WGC_FALLBACK_BACKOFF_SECONDS: tuple[float, ...] = (5.0, 30.0, 120.0)
    _WGC_STICKY_STRIKE_THRESHOLD: int = 4
    _WGC_STABILITY_RESET_SECONDS: float = 30.0
    _GDI_BLACK_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (5.0, 15.0, 30.0, 60.0)
    _GDI_BLACK_FRAME_RESET_STREAK: int = 3
    IDLE_RELEASE_SECONDS: float = 2.0

    def _warn_once_per_window(self, key: str, code: str, message: str, *, cooldown_s: float = 30.0) -> bool:
        now = self._monotonic()
        prev = self._warn_last_logged.get(key)
        if prev is not None and prev[0] == message and (now - prev[1]) < float(cooldown_s):
            return False
        self._warn_last_logged[key] = (message, now)
        _LOG.warning("[%s] %s", code, message)
        return True

    def _resolve_handle_pid(self, handle: int) -> int | None:
        user32 = getattr(self._backend, "user32", None)
        get_tid = getattr(user32, "GetWindowThreadProcessId", None) if user32 is not None else None
        if not callable(get_tid):
            return None
        try:
            pid = wintypes.DWORD(0)
            get_tid(wintypes.HWND(int(handle)), ctypes.byref(pid))
            return int(pid.value) if int(pid.value) > 0 else None
        except Exception:
            return None

    def _reset_fallback_state_for_new_target(self, handle: int, *, reason: str) -> None:
        self._using_gdi_fallback = False
        self._gdi_sticky_fallback = False
        self._gdi_fallback_until = 0.0
        self._gdi_fallback_started_at = 0.0
        self._wgc_fallback_strikes = 0
        self._wgc_healthy_since = None
        self._gdi_black_frame_streak = 0
        self._gdi_healthy_frames = 0
        self._last_fallback_handle = None
        self._last_fallback_pid = None
        self._close_stream()
        _LOG.info("WGC fallback state reset (%s; new_hwnd=%s); retrying WGC", reason, handle)

    @property
    def _force_gdi_fallback(self) -> bool:
        return self._gdi_sticky_fallback or self._using_gdi_fallback or (self._monotonic() < self._gdi_fallback_until)

    @_force_gdi_fallback.setter
    def _force_gdi_fallback(self, value: bool) -> None:
        if value:
            now = self._monotonic()
            self._using_gdi_fallback = True
            self._gdi_fallback_started_at = now
            self._gdi_fallback_until = max(self._gdi_fallback_until, now + self._WGC_FALLBACK_BACKOFF_SECONDS[0])
        else:
            self._using_gdi_fallback = False
            self._gdi_sticky_fallback = False
            self._gdi_fallback_until = 0.0
            self._gdi_black_frame_streak = 0

    @staticmethod
    def _is_all_black_frame(width: int, height: int, payload: bytes | object | None) -> bool:
        """Fast strided check for all-black PrintWindow/BitBlt GPU-accelerated frames."""
        if payload is None or width <= 0 or height <= 0:
            return False
        try:
            import numpy as np
            if isinstance(payload, np.ndarray):
                arr = payload
            else:
                expected = width * height * 4
                if len(payload) < expected:
                    return False
                arr = np.frombuffer(payload, dtype=np.uint8, count=expected).reshape((height, width, 4))
            step_y = max(1, height // 16)
            step_x = max(1, width // 16)
            sample = arr[::step_y, ::step_x, :3]
            return int(sample.max()) <= 2
        except Exception:
            return False

    def notify_target_refocus(self, *, reason: str = "refocus") -> bool:
        """Clear non-sticky WGC->GDI fallback cooldown on foreground recovery.

        Never clears sticky GDI PrintWindow once promoted for the current game
        HWND/PID (while GDI is returning healthy non-black frames), and never
        resets ``_wgc_fallback_strikes`` so repeated WGC stalls still escalate.
        """
        if self._gdi_sticky_fallback:
            return False
        had_fallback = self._using_gdi_fallback or (self._monotonic() < self._gdi_fallback_until)
        self._gdi_fallback_until = 0.0
        self._gdi_black_frame_streak = 0
        self._retry_at = 0.0
        if self._using_gdi_fallback:
            self._using_gdi_fallback = False
            self._close_stream()
            _LOG.info("WGC fallback cleared (%s; strikes=%d); retrying WGC on next capture", reason, self._wgc_fallback_strikes)
            return True
        if had_fallback:
            _LOG.info("WGC fallback cooldown cleared (%s; strikes=%d); retrying WGC on next capture", reason, self._wgc_fallback_strikes)
            return True
        return False

    @property
    def active_window_handle(self) -> int | None:
        """The last HWND selected for capture, if one has been selected."""

        return self._active_window_handle

    @property
    def gameplay_blocked_at(self) -> float | None:
        """Newest blocked surface, including undrained compositor frames."""
        return getattr(self._stream, "gameplay_blocked_at", None)

    @property
    def has_pending_reward(self) -> bool:
        """True when the live WGC stream has an undrained reward-banner frame ready."""
        return bool(getattr(self._stream, "has_pending_reward", False))

    @property
    def latest_dock_tier(self) -> tuple[str | None, float | None]:
        """Newest zero-OCR pixel dock-tier sample and its monotonic timestamp."""
        stream = self._stream
        if stream is None:
            return None, None
        return getattr(stream, "latest_dock_tier", None), getattr(stream, "latest_dock_monotonic", None)

    def drain_fast_stamina(self) -> tuple["GameplayHudMetricsFrame", ...]:
        """Return confirmed <1ms HsvStaminaOcr updates captured on the WGC stream."""
        stream = self._stream
        drain = getattr(stream, "drain_fast_stamina", None)
        return drain() if callable(drain) else ()

    @property
    def capture_diagnostics(self) -> dict[str, object]:
        """Read-only timing data for live cadence diagnostics."""
        return {
            "capture_count": self._capture_count,
            "last_capture_ms": self._last_capture_ms,
            "last_frame_timestamp": self._last_frame_timestamp.isoformat() if self._last_frame_timestamp else None,
            "stream_active": self._stream is not None,
            "stream_handle": self._stream_handle,
            "frames_last_capture": len(self._last_captured_frames),
            "ring_buffer_size": self._frame_ring_size,
            "pending_dropped_frames": self._closed_drops + getattr(self._stream, "dropped_frames", 0),
            "pending_reward_drops": self._closed_reward_drops + getattr(self._stream, "pending_reward_drops", 0),
            "sample_skips": self._closed_skips + getattr(self._stream, "skipped", 0),
            "background_skips": self._closed_background_skips + getattr(self._stream, "background_skipped", 0),
            "frames_copied": self._closed_frames_copied + getattr(self._stream, "frames_copied", 0),
            "capture_interval_ms": getattr(self._stream, "current_interval_ms", None),
            "capture_tier": getattr(self._stream, "capture_tier", None),
            "os_build": self._win_build,
            "menu_idle": bool(getattr(self._stream, "menu_idle", False)),
            "stream_paused": bool(getattr(self._stream, "paused", False)),
            "reconfigure_count": getattr(self._stream, "reconfigure_count", 0),
            "stream_starts": self._starts,
            "consecutive_failures": self._failures,
            "frames_replayed": self._replayed,
            "wgc_fallback_strikes": self._wgc_fallback_strikes,
            "gdi_fallback_active": self._using_gdi_fallback,
            "gdi_sticky_fallback": self._gdi_sticky_fallback,
            "gdi_black_frame_streak": self._gdi_black_frame_streak,
            "idle_released": self._idle_released,
            "idle_release_count": self._idle_release_count,
            "scene": self._last_captured_frames[-1].scene_rect if self._last_captured_frames else None,
            "batch_span_ms": round((self._last_captured_frames[-1].captured_at -
                                    self._last_captured_frames[0].captured_at).total_seconds()*1000, 1)
                             if self._last_captured_frames else None,
        }

    @property
    def last_captured_frames(self) -> tuple[CaptureFrame, ...]:
        """Frames drained during the most recent ``capture`` call.

        The tuple is immutable and is intentionally separate from the rolling
        diagnostic ring.  Consumers such as the overlay can replay this batch
        exactly once while still using the newest frame for ordinary HUD data.
        """

        return self._last_captured_frames

    @property
    def frame_ring_buffer(self) -> tuple[CaptureFrame, ...]:
        """Bounded recent-frame snapshot for diagnostics and deterministic replay."""

        return tuple(self._frame_ring)

    def gate_evidence_for(self, frame_id: str) -> GameplaySurfaceEvidence | None:
        """Return pre-computed gate evidence captured by the WGC stream for ``frame_id``."""
        return self._last_gate_evidences.get(frame_id)

    def note_target_idle(self, *, now: float | None = None, reason: str = "idle") -> bool:
        """Release cached capture streams & GDI/HBITMAP buffers after >=2.0s continuous idle.

        Clean-room Idle Release guard: when the target window is minimized
        (``IsIconic``), absent, or paused/occluded for ``>= IDLE_RELEASE_SECONDS``
        (2,000 ms), drop retained DC/HBITMAP/BGRA buffers so idle CPU/RAM fall to ~0.
        Buffers re-acquire transparently on foreground return.
        """
        cur = self._monotonic() if now is None else float(now)
        if self._idle_since is None:
            self._idle_since = cur
            return False
        if self._idle_released:
            return False
        if (cur - self._idle_since) < float(self.IDLE_RELEASE_SECONDS):
            return False
        had_resources = (
            self._stream is not None
            or bool(self._last_captured_frames)
            or bool(self._frame_ring)
            or bool(self._last_gate_evidences)
        )
        self._close_stream()
        self.release_frame_buffers()
        self._idle_released = True
        self._idle_release_count += 1
        if had_resources:
            _LOG.debug("Idle release triggered after %.2fs (%s); capture buffers dropped", cur - self._idle_since, reason)
        return True

    def note_target_active(self) -> None:
        """Reset idle release state on target foreground/active capture return."""
        self._idle_since = None
        self._idle_released = False

    def pause_stream(self) -> None:
        """Pause the active WGC stream and track continuous idle for buffer release."""
        stream = self._stream
        pause = getattr(stream, "pause", None)
        if callable(pause):
            pause()
        self.note_target_idle(reason="paused")

    def resume_stream(self) -> None:
        """Resume a previously paused WGC stream and clear idle state."""
        self.note_target_active()
        stream = self._stream
        resume = getattr(stream, "resume", None)
        if callable(resume):
            resume()

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        self._stream_handle = None
        if stream is not None:
            self._closed_skips += getattr(stream, "skipped", 0)
            self._closed_background_skips += getattr(stream, "background_skipped", 0)
            self._closed_frames_copied += getattr(stream, "frames_copied", 0)
            close = getattr(stream, "close", None)
            if close is not None:
                close()
            self._closed_drops += getattr(stream, "dropped_frames", 0)
            self._closed_reward_drops += getattr(stream, "pending_reward_drops", 0)

    def release_frame_buffers(self) -> None:
        """Drop retained full-frame BGRA buffers while keeping the stream alive."""
        self._last_captured_frames = ()
        self._frame_ring.clear()
        self._last_gate_evidences.clear()

    def close(self) -> None:
        """Stop the reusable capture stream without touching the target HWND."""
        self._close_stream()
        # Drop Python-owned full-resolution payloads immediately on lifecycle
        # transitions (foreground loss, target recreation, and shutdown).
        # Keeping the bounded deque alive across reconnects needlessly pins
        # several 2560x1600 BGRA frames.
        self.release_frame_buffers()

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback):
        self.close()

    def _ensure_stream(self, handle: int):
        now = self._monotonic()
        cur_pid = self._resolve_handle_pid(handle)
        target_changed = (
            (self._last_fallback_handle is not None and handle != self._last_fallback_handle)
            or (
                self._last_fallback_pid is not None
                and cur_pid is not None
                and cur_pid != self._last_fallback_pid
            )
        )
        if target_changed:
            self._reset_fallback_state_for_new_target(handle, reason="handle_or_pid_changed")
        elif (self._using_gdi_fallback or now < self._gdi_fallback_until) and not self._gdi_sticky_fallback:
            if now >= self._gdi_fallback_until:
                _LOG.info("WGC fallback cooldown expired (strikes=%d); retrying WGC", self._wgc_fallback_strikes)
                self._using_gdi_fallback = False
                self._gdi_fallback_until = 0.0
                self._gdi_black_frame_streak = 0
                self._close_stream()
        if self._stream is not None and self._stream_handle == handle:
            return self._stream
        self._close_stream()
        if (self._gdi_sticky_fallback or now < self._gdi_fallback_until) and hasattr(self._backend, "start_fallback_stream"):
            try:
                reason = "wgc_sticky_gdi" if self._gdi_sticky_fallback else "wgc_cooldown"
                self._stream = self._backend.start_fallback_stream(handle, reason=reason)
            except Exception:
                self._stream = None
                self._stream_handle = None
                raise
            self._stream_handle = handle
            self._using_gdi_fallback = True
            self._last_fallback_handle = handle
            if cur_pid is not None:
                self._last_fallback_pid = cur_pid
            self._starts += 1
            return self._stream
        self._using_gdi_fallback = False
        start_stream = getattr(self._backend, "start_stream", None)
        if start_stream is None:
            return None
        try:
            if isinstance(self._backend, _GraphicsWindowCaptureBackend):
                self._stream = start_stream(handle, buffer_size=self._frame_ring_size)
            else:
                self._stream = start_stream(handle)
        except Exception:
            self._stream = None
            self._stream_handle = None
            raise
        self._stream_handle = handle
        self._using_gdi_fallback = isinstance(self._stream, _GdiFallbackCaptureStream)
        if self._using_gdi_fallback:
            self._last_fallback_handle = handle
            if cur_pid is not None:
                self._last_fallback_pid = cur_pid
            if self._wgc_fallback_strikes == 0:
                self._wgc_fallback_strikes = 1
        self._starts += 1
        return self._stream

    def capture_background_frame(self, window_handle: int, *, streamer_safe: bool = False) -> CaptureFrame | None:
        """Strictly read-only one-shot client-area capture for an unfocused or streamer-masked window.

        Used only for background UID discovery / explicit ``Quét lại UID``. When
        ``streamer_safe=True``, checks ``IsHungAppWindow`` and captures directly via
        ``PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT)`` so the Streamer Mode UID
        cover never needs to hide or flicker.
        """
        handle = int(window_handle)
        if handle <= 0:
            return None
        if streamer_safe and hasattr(self._backend, "capture_streamer_safe_uid"):
            width, height, payload = self._backend.capture_streamer_safe_uid(handle)
        else:
            if hasattr(self._backend, "is_window_hung") and self._backend.is_window_hung(handle):
                raise WindowCaptureError("target window is hung (IsHungAppWindow); skipping background UID capture")
            width, height, payload = self._backend.capture(handle)
        if width <= 0 or height <= 0 or not payload:
            return None
        self._sequence += 1
        captured_at = datetime.now(timezone.utc)
        captured_mono = self._monotonic()
        return CaptureFrame(
            frame_id=f"bg-uid-{self._sequence}",
            captured_at=captured_at,
            width=width,
            height=height,
            payload=payload,
            pixel_format="BGRA32",
            stride=width * 4,
            scene_rect=_scene_rect(width, height, payload),
            captured_monotonic=captured_mono,
        )

    def capture(self) -> CaptureFrame:
        started = time.perf_counter()
        self._last_captured_frames = ()
        handle = self.window_handle
        if handle is None:
            handle = self._backend.find_window(self.title_contains)
            if handle is None:
                self._active_window_handle = None
                self.note_target_idle(reason="window_absent")
                self._close_stream()
                raise WindowCaptureError(f"no visible window title contains {self.title_contains!r}")
        self._active_window_handle = int(handle)
        handle = int(handle)
        is_iconic_fn = getattr(self._backend, "_is_window_iconic", None)
        if callable(is_iconic_fn):
            try:
                if is_iconic_fn(handle):
                    self.note_target_idle(reason="minimized")
                    raise WindowCaptureError("target window is minimized (IsIconic)")
            except WindowCaptureError:
                raise
            except Exception:
                pass
        self.note_target_active()
        if self._monotonic() < self._retry_at:
            raise WindowCaptureError("capture reconnect cooling down")
        try:
            stream = self._ensure_stream(handle)
            if stream is None:
                width, height, payload = self._backend.capture(handle)
            else:
                try:
                    drain_frames = getattr(stream, "drain_frames", None)
                    if drain_frames is not None:
                        raw_frames = drain_frames()
                    else:
                        raw_frames = (stream.next_frame(),)
                except WgcFallbackRequired as fallback_exc:
                    if not self._using_gdi_fallback and hasattr(self._backend, "start_fallback_stream"):
                        now_fb = self._monotonic()
                        self._wgc_fallback_strikes += 1
                        self._wgc_healthy_since = None
                        self._gdi_fallback_started_at = now_fb
                        self._using_gdi_fallback = True
                        self._last_fallback_handle = handle
                        cur_pid = self._resolve_handle_pid(handle)
                        if cur_pid is not None:
                            self._last_fallback_pid = cur_pid
                        self._gdi_black_frame_streak = 0
                        if self._wgc_fallback_strikes >= self._WGC_STICKY_STRIKE_THRESHOLD:
                            self._gdi_sticky_fallback = True
                            self._gdi_fallback_until = float("inf")
                            self._warn_once_per_window(
                                "wgc_fallback_transition",
                                "CAPTURE_FALLBACK_GDI",
                                (
                                    f"WGC promoted to sticky PrintWindow/BitBlt for current game process "
                                    f"(os_build={self._win_build} strike={self._wgc_fallback_strikes} reason={fallback_exc})"
                                ),
                                cooldown_s=60.0,
                            )
                        else:
                            backoff_idx = min(
                                self._wgc_fallback_strikes - 1,
                                len(self._WGC_FALLBACK_BACKOFF_SECONDS) - 1,
                            )
                            cooldown = self._WGC_FALLBACK_BACKOFF_SECONDS[backoff_idx]
                            self._gdi_fallback_until = now_fb + cooldown
                            self._warn_once_per_window(
                                "wgc_fallback_transition",
                                "CAPTURE_FALLBACK_GDI",
                                (
                                    f"WGC fallback active for {cooldown:.1f}s "
                                    f"(os_build={self._win_build} strike={self._wgc_fallback_strikes} reason={fallback_exc})"
                                ),
                                cooldown_s=30.0,
                            )
                        # Always dispose WGC session, frame pool, and COM references completely before fallback
                        self._close_stream()
                        stream = self._backend.start_fallback_stream(handle, reason=str(fallback_exc))
                        self._stream = stream
                        self._stream_handle = handle
                        self._starts += 1
                        raw_frames = stream.drain_frames()
                    else:
                        raise
                converted: list[tuple[int, int, bytes | None]] = []
                for source_width, source_height, raw in raw_frames:
                    backend = self._backend
                    if raw is None:
                        converted.append((source_width, source_height, None))
                    elif hasattr(backend, "_client_crop") and not getattr(stream, "client_pixels", False):
                        x, y, client_width, client_height = backend._client_crop(handle, source_width, source_height)
                        if isinstance(raw, bytes) and (x, y, client_width, client_height) == (0, 0, source_width, source_height):
                            payload = raw
                        elif hasattr(raw, "shape"):
                            payload = raw[y:y + client_height, x:x + client_width].tobytes()
                        else:
                            source_stride = source_width * 4
                            payload = b"".join(
                                raw[row * source_stride + x * 4:row * source_stride + (x + client_width) * 4]
                                for row in range(y, y + client_height)
                            )
                        converted.append((client_width, client_height, payload))
                    else:
                        converted.append((source_width, source_height, raw))
                if not converted:
                    raise WindowCaptureError("Windows Graphics Capture returned no frame")
                frames: list[CaptureFrame] = []
                self._last_gate_evidences.clear()
                arrivals = getattr(stream, "arrivals", ())
                monotonic_arrivals = getattr(stream, "arrival_monotonic", ())
                scene_rects = getattr(stream, "scene_rects", ())
                gate_evidences = getattr(stream, "gate_evidences", ())
                for index, (width, height, payload) in enumerate(converted):
                    expected = width * height * 4
                    if width <= 0 or height <= 0 or (payload is not None and len(payload) != expected):
                        raise WindowCaptureError("capture backend returned an invalid BGRA32 frame")
                    self._sequence += 1
                    frame_id = f"window-{int(handle)}{self._frame_namespace}-{self._sequence}"
                    captured_at = arrivals[index] if index < len(arrivals) else self._clock()
                    scene_rect = (
                        scene_rects[index]
                        if index < len(scene_rects)
                        else (_scene_rect(width, height, payload) if payload is not None else None)
                    )
                    if index < len(gate_evidences) and gate_evidences[index] is not None:
                        self._last_gate_evidences[frame_id] = gate_evidences[index]
                    stream_hdr = getattr(stream, "hdr_status", None)
                    frames.append(CaptureFrame(
                        frame_id=frame_id,
                        captured_at=captured_at,
                        width=width,
                        height=height,
                        payload=payload,
                        pixel_format="BGRA32",
                        stride=width * 4,
                        scene_rect=scene_rect,
                        captured_monotonic=monotonic_arrivals[index] if index < len(monotonic_arrivals) else None,
                        hdr_active=bool(getattr(stream_hdr, "hdr_active", False)),
                        sdr_white_nits=float(getattr(stream_hdr, "sdr_white_nits", 203.0)),
                    ))
                self._last_captured_frames = tuple(frames)
                self._frame_ring.extend(frames)
                self._failures = 0
                self._replayed += len(frames)
                self._capture_count += 1
                self._last_capture_ms = (time.perf_counter() - started) * 1000
                self._last_frame_timestamp = frames[-1].captured_at
                newest = frames[-1]
                if self._using_gdi_fallback:
                    if self._is_all_black_frame(newest.width, newest.height, newest.payload):
                        self._gdi_black_frame_streak += 1
                        if self._gdi_black_frame_streak >= self._GDI_BLACK_FRAME_RESET_STREAK:
                            now_blk = self._monotonic()
                            self._warn_once_per_window(
                                "gdi_black_reset",
                                "CAPTURE_BLACK_FRAMES",
                                (
                                    f"PrintWindow/BitBlt fallback returned {self._gdi_black_frame_streak} consecutive all-black frames "
                                    f"(os_build={_windows_build_number()} backend={getattr(self._stream, 'capture_tier', 'gdi')}); "
                                    f"clearing fallback to retry WGC (strikes={self._wgc_fallback_strikes})"
                                ),
                                cooldown_s=30.0,
                            )
                            self._gdi_black_frame_streak = 0
                            self._gdi_healthy_frames = 0
                            self._using_gdi_fallback = False
                            self._gdi_sticky_fallback = False
                            self._gdi_fallback_until = 0.0
                            self._close_stream()
                            if self._wgc_fallback_strikes >= 2:
                                backoff_idx = min(
                                    self._wgc_fallback_strikes - 1,
                                    len(self._GDI_BLACK_RETRY_BACKOFF_SECONDS) - 1,
                                )
                                self._retry_at = now_blk + self._GDI_BLACK_RETRY_BACKOFF_SECONDS[backoff_idx]
                    else:
                        self._gdi_black_frame_streak = 0
                        self._gdi_healthy_frames += 1
                elif self._wgc_fallback_strikes > 0:
                    now_ok = self._monotonic()
                    if self._wgc_healthy_since is None:
                        self._wgc_healthy_since = now_ok
                    elif (now_ok - self._wgc_healthy_since) >= self._WGC_STABILITY_RESET_SECONDS:
                        _LOG.info(
                            "WGC stream sustained healthy for %.1fs; clearing %d prior fallback strike(s)",
                            now_ok - self._wgc_healthy_since,
                            self._wgc_fallback_strikes,
                        )
                        self._wgc_fallback_strikes = 0
                        self._wgc_healthy_since = None
                        self._gdi_fallback_until = 0.0
                        self._gdi_black_frame_streak = 0
                return newest
        except Exception as exc:
            # A closed/recreated HWND invalidates the stream; reconnect once on
            # the next capture while preserving the read-only boundary.
            self.close()
            self._failures += 1
            if self._failures >= 2:
                self._retry_at = self._monotonic() + min(8, 2 ** min(3, self._failures-2))
            if isinstance(exc, WindowCaptureError):
                raise
            raise WindowCaptureError(f"Windows Graphics Capture stream failed: {exc}") from exc
        expected = width * height * 4
        if width <= 0 or height <= 0 or len(payload) != expected:
            raise WindowCaptureError("capture backend returned an invalid BGRA32 frame")
        self._sequence += 1
        captured_at = self._clock()
        self._capture_count += 1
        self._last_capture_ms = (time.perf_counter() - started) * 1000
        self._last_frame_timestamp = captured_at
        frame = CaptureFrame(
            frame_id=f"window-{int(handle)}{self._frame_namespace}-{self._sequence}",
            captured_at=captured_at,
            width=width,
            height=height,
            payload=payload,
            pixel_format="BGRA32",
            stride=width * 4,
            scene_rect=_scene_rect(width, height, payload),
            captured_monotonic=time.monotonic(),
        )
        self._last_captured_frames = (frame,)
        self._frame_ring.append(frame)
        return frame


WindowsCaptureProvider = WindowsWindowCaptureProvider


class RoiVisionProvider(VisionProvider):
    """Map configured ROIs into each live frame for OCR/template consumers."""

    def __init__(self, rois: Iterable[RegionOfInterest]) -> None:
        self._rois = tuple(rois)
        names = [roi.name for roi in self._rois]
        if len(names) != len(set(names)):
            raise ValueError("ROI names must be unique")

    def analyze(self, frame: CaptureFrame) -> VisionResult:
        regions = {roi.name: roi.for_frame(frame) for roi in self._rois}
        # Desktop captures first, then admits specific OCR lanes only after
        # foreground and gameplay validation. An empty plan must not issue an
        # OCR request (some providers interpret it as a full-frame scan).
        visible = bool(regions and frame.payload)
        return VisionResult(ui_visible=visible, confidence=1.0 if visible else 0.0, regions=regions)


def _bgr(frame, rect):
    import numpy as np
    x, y, w, h = rect
    payload = frame.payload
    if isinstance(payload, np.ndarray):
        return payload[y:y+h, x:x+w, :3]
    return np.ndarray((frame.height, frame.width, 4), np.uint8, buffer=payload,
                      strides=(frame.stride or frame.width*4, 4, 1))[y:y+h, x:x+w, :3]


def _has_text(frame, rect, *, min_light=175, max_dark=150):
    """A light glyph has local contrast. Ignore water, sky and uniform icon fills."""
    import numpy as np
    crop = _bgr(frame, rect)
    b, g, r = crop.transpose(2, 0, 1)
    light = (b >= min_light) & (g >= min_light) & (r >= min_light)
    if light.sum() < 12:
        return False
    dark = (b < max_dark) & (g < max_dark) & (r < max_dark)
    vw, vh = frame.scene_rect[2:] if frame.scene_rect else (frame.width, frame.height)
    ui_width = min(vw, round(vh * 1.6))
    gap = min(max(2, round(ui_width / 500)), max(1, crop.shape[1] // 4))
    strokes = (light[:, gap:] & dark[:, :-gap]) | (light[:, :-gap] & dark[:, gap:])
    return bool(np.count_nonzero(strokes.sum(axis=1) >= 4) >= 4)


class PanelAppearanceDetector:
    """Conservative byte-level panel appearance/change detector.

    It only says whether a configured ROI contains non-zero pixels and whether
    its digest changed. It does not classify a fish or infer an icon.
    """

    def __init__(self, *, min_nonzero_ratio: float = 0.05) -> None:
        if not 0.0 <= min_nonzero_ratio <= 1.0:
            raise ValueError("min_nonzero_ratio must be between 0 and 1")
        self.min_nonzero_ratio = min_nonzero_ratio
        self._last_digests: dict[tuple[int, int, int, int], str] = {}

    def inspect(self, frame: CaptureFrame, roi: tuple[int, int, int, int]) -> tuple[bool, bool, str]:
        if frame.payload is None or frame.pixel_format != "BGRA32":
            return False, False, "frame has no supported BGRA32 pixels"
        x, y, width, height = roi
        if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > frame.width or y + height > frame.height:
            return False, False, "panel ROI is outside the captured frame"
        import numpy as np
        pixels = _bgr(frame, roi)
        digest = hashlib.sha256(pixels.tobytes()).hexdigest()
        visible = np.count_nonzero(pixels[:, :, 0] | pixels[:, :, 1] | pixels[:, :, 2]) >= width*height*self.min_nonzero_ratio
        if len(self._last_digests) > 16:
            self._last_digests.clear()
        previous = self._last_digests.get((x, y, width, height))
        changed = visible and digest != previous
        self._last_digests[(x, y, width, height)] = digest
        return visible, changed, digest

    def looks_like_result_panel(self, frame: CaptureFrame, roi: tuple[int, int, int, int]) -> bool:
        """Require a banner-like dark surface with bright text contrast.

        Gameplay labels and map terrain can contain catalog-like text, but do
        not have the dark result-banner surface. This shape gate is scale
        independent and is enabled by the live catalog-aware path; low-level
        detector tests remain a generic pixel contract.
        """
        if frame.payload is None or frame.pixel_format != "BGRA32":
            return False
        x, y, width, height = roi
        if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > frame.width or y + height > frame.height:
            return False
        import numpy as np
        luminance = _bgr(frame, roi).sum(axis=2, dtype=np.uint16)
        dark_ratio = (luminance < 225).mean()
        bright_ratio = (luminance > 525).mean()
        return dark_ratio >= 0.08 and bright_ratio >= 0.01 and dark_ratio < 0.98


@dataclass(frozen=True, slots=True)
class GameplaySurfaceEvidence:
    """Pixel evidence that the normal playable HUD is currently visible.

    This is intentionally a small, fail-closed gate.  Event pages, reward
    menus and dialogue scenes can contain text that looks like a result banner.
    Check shortcut legends and reject blocking controls before running OCR.
    """

    active: bool
    tool_light_ratio: float
    tool_dark_ratio: float
    shortcut_count: int
    reason: str
    tab_light_ratio: float = 0.0
    tab_dark_ratio: float = 0.0
    tool_kind: str = "unknown"


@dataclass(frozen=True, slots=True)
class ToolIconEvidence:
    """Pixel evidence for the active tool button beside the ``Tab`` hint.

    The button is a much stronger scene anchor than arbitrary text.  Its ROI
    is authored in the native 2560x1600 game viewport and is only used as a
    visual admission gate; no OCR or input is involved.
    """

    active: bool
    light_ratio: float
    dark_ratio: float
    roi: tuple[int, int, int, int]
    kind: str
    reason: str


class ToolHudIconDetector:
    """Detect the fixed tool/interaction button next to the ``Tab`` label."""

    _REFERENCE_SIZE = (2560, 1600)
    # The outer cream button is stable across resolution/DPI changes.  Keep a
    # little margin around it so the circular mask below rejects scene art.
    _TAB_BUTTON = _anchored_roi("tab_tool_button", (2285, 1180, 250, 250), _REFERENCE_SIZE, "bottom_right")
    _AXE_FALLBACK = _anchored_roi("tab_axe_fallback", (2320, 1390, 240, 210), _REFERENCE_SIZE, "bottom_right")

    @staticmethod
    def _shape_features(frame: CaptureFrame, rect: tuple[int, int, int, int]) -> tuple[float, float, float]:
        """Return normalized glyph area and centroid from the fixed icon plate."""
        if frame.payload is None or frame.pixel_format != "BGRA32":
            return 0.0, 0.0, 0.0
        x, y, width, height = rect
        if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > frame.width or y + height > frame.height:
            return 0.0, 0.0, 0.0
        import numpy as np
        crop = _bgr(frame, rect)
        yy, xx = np.ogrid[:height, :width]
        center_x, center_y = (width - 1) / 2.0, (height - 1) / 2.0
        circle = (xx - center_x) ** 2 + (yy - center_y) ** 2 <= (min(width, height) * .41) ** 2
        circle[max(0, round(height * .82)):, :] = False
        gray = crop.mean(axis=2)
        brown = (
            (crop[:, :, 2] > 70)
            & (crop[:, :, 2] > crop[:, :, 1] * 1.05)
            & (crop[:, :, 1] > crop[:, :, 0] * 1.10)
        )
        glyph = ((gray < 140) | brown) & circle
        points_y, points_x = np.where(glyph)
        if len(points_x) == 0:
            return 0.0, 0.0, 0.0
        return (
            float(len(points_x) / max(1, width * height)),
            float(points_x.mean() / max(1, width)),
            float(points_y.mean() / max(1, height)),
        )

    @staticmethod
    def _classify_shape(area: float, center_x: float, center_y: float) -> tuple[str, float]:
        """Classify the icon silhouette only; no text or scene pixels are used."""
        del center_x
        # Broad calibrated bands from the owner-provided fixed Tab icons.
        # Values outside the bands remain unknown instead of inventing a tool.
        if area <= .095 and center_y >= .58:
            return "shovel", min(1.0, .68 + (.095 - area) * 2.0)
        if .105 <= area < .14:
            return "watering_can", .75
        if area >= .17:
            return "fishing_rod", .75
        if .14 <= area < .17:
            return "net", .72
        return "unknown", 0.0

    @classmethod
    def _ratios(cls, frame: CaptureFrame, rect: tuple[int, int, int, int]) -> tuple[float, float]:
        if frame.payload is None or frame.pixel_format != "BGRA32":
            return 0.0, 0.0
        x, y, width, height = rect
        if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > frame.width or y + height > frame.height:
            return 0.0, 0.0
        import numpy as np
        crop = _bgr(frame, rect)
        yy, xx = np.ogrid[:height, :width]
        center_x, center_y = (width - 1) / 2.0, (height - 1) / 2.0
        radius = min(width, height) * 0.43
        circle = (xx - center_x) ** 2 + (yy - center_y) ** 2 <= radius ** 2
        pixels = crop[circle]
        spread = pixels.max(axis=1).astype(np.int16) - pixels.min(axis=1).astype(np.int16)
        # Cream button plate and dark/gold tool glyph.  Scene highlights are
        # rejected by the low channel spread requirement.
        light = (pixels.min(axis=1) >= 150) & (spread <= 115)
        dark = pixels.max(axis=1) <= 120
        return float(np.count_nonzero(light) / len(pixels)), float(np.count_nonzero(dark) / len(pixels))

    def inspect(self, frame: CaptureFrame) -> ToolIconEvidence:
        roi = self._TAB_BUTTON.for_frame(frame)
        light, dark = self._ratios(frame, roi)
        if frame.payload is None or frame.pixel_format != "BGRA32":
            return ToolIconEvidence(False, light, dark, roi, "unknown", "unsupported or empty frame")
        # The open-hand interaction button is deliberately not gameplay-tool
        # evidence: it appears during NPC/dialogue interactions and must not
        # make the activity/status overlays visible.
        if light >= 0.10 and dark >= 0.30:
            return ToolIconEvidence(False, light, dark, roi, "interaction", "interaction hand button")
        if light >= 0.10 and dark >= 0.008:
            area, center_x, center_y = self._shape_features(frame, roi)
            kind, confidence = self._classify_shape(area, center_x, center_y)
            if kind != "unknown":
                return ToolIconEvidence(
                    True, light, dark, roi, kind,
                    f"fixed Tab icon silhouette ({kind}, confidence={confidence:.2f})",
                )
        # Chopping uses a lower/darker Tab affordance in the owner's capture.
        # Admit it only when a warm diagonal axe glyph exists in this second
        # locked ROI; this does not turn arbitrary dark scenery into a tool.
        axe_roi = self._AXE_FALLBACK.for_frame(frame)
        if frame.payload is not None and frame.pixel_format == "BGRA32":
            import numpy as np
            crop = _bgr(frame, axe_roi)
            warm = (
                (crop[:, :, 2] > 130)
                & (crop[:, :, 1] > 105)
                & (crop[:, :, 2] > crop[:, :, 0] * 1.10)
            )
            if float(np.count_nonzero(warm) / warm.size) >= .035:
                return ToolIconEvidence(True, light, dark, roi, "axe", "fixed lower Tab axe glyph")
        return ToolIconEvidence(False, light, dark, roi, "unknown", "unclassified Tab tool silhouette")


class GameplaySurfaceGate:
    """Allow live recognition only on the normal in-world gameplay surface.

    Coordinates are authored in the native 2560x1600 reference viewport and
    mapped through :class:`RegionOfInterest`, so DPI, resolution and letterbox
    changes follow the captured scene rather than a fixed desktop position.
    """

    _REFERENCE_SIZE = (2560, 1600)
    _TOOL_ROI = _anchored_roi("gameplay_tool_wheel", (2150, 1160, 390, 330), _REFERENCE_SIZE, "bottom_right")
    _TAB_ICON = ToolHudIconDetector()
    TOOL_KINDS = frozenset({"shovel", "net", "fishing_rod", "watering_can", "axe", "main_hud"})

    def __init__(self, *, hysteresis_frames: int = 0) -> None:
        self.hysteresis_frames = max(0, int(hysteresis_frames))
        self._was_active = False
        self._last_active_tool = "main_hud"
        self._transient_misses = 0
        self.last_evidence: GameplaySurfaceEvidence | None = None

    def reset(self) -> None:
        self._was_active = False
        self._last_active_tool = "main_hud"
        self._transient_misses = 0
        self.last_evidence = None

    @staticmethod
    def _precision_farming_landmarks(frame: CaptureFrame) -> bool:
        """Persistent Precision Farming landmarks that survive watering and tool switches.

        Never requires ``Tab`` or ``E``, which disappear while watering/using
        farming tools. Requires the top-left title + left tool rail + bottom
        hotbar (7-slot or 4-slot watering toolbar) plus persistent farming
        badges (top-right ``Esc`` or ``Năng Lực Trồng Trọt`` combined with
        ``T`` / ``Cuộn để đổi`` / ``Tab`` / ``E``), tolerant of cool blue
        sky/snow backgrounds behind translucent dark keycaps.
        """
        if not FarmHudAdapter.is_surface_present(frame):
            return False
        has_farm_esc = _farm_keycap_present(frame, _FARM_ESC_KEY)
        has_nang_luc = _farm_badge_present(frame, _FARM_NANG_LUC)
        has_secondary = (
            any(_farm_keycap_present(frame, key) for key in _FARM_T_KEYS)
            or _farm_keycap_present(frame, _FARM_SCROLL_HINT)
            or _farm_keycap_present(frame, _FARM_TAB_KEY)
            or _farm_keycap_present(frame, _FARM_EDIT_KEY)
        )
        if has_farm_esc:
            return has_nang_luc or has_secondary
        return has_nang_luc and has_secondary

    @staticmethod
    def _ratios(frame: CaptureFrame, rect: tuple[int, int, int, int]) -> tuple[float, float]:
        if frame.payload is None or frame.pixel_format != "BGRA32":
            return 0.0, 0.0
        x, y, width, height = rect
        if width <= 0 or height <= 0 or x < 0 or y < 0 or x + width > frame.width or y + height > frame.height:
            return 0.0, 0.0
        import numpy as np
        crop = _bgr(frame, rect)
        # With uint8 channels >=165 their spread is already <=90.
        b, g, r = crop.transpose(2, 0, 1)
        light = (b >= 165) & (g >= 165) & (r >= 165)
        dark = (b <= 105) & (g <= 105) & (r <= 105)
        total = float(width * height)
        return float(np.count_nonzero(light) / total), float(np.count_nonzero(dark) / total)

    def inspect(self, frame: CaptureFrame) -> GameplaySurfaceEvidence:
        if (frame.payload is None or frame.pixel_format != "BGRA32"
                or frame.width < 320 or frame.height < 180):
            self.reset()
            return GameplaySurfaceEvidence(False, 0.0, 0.0, 0, "unsupported or empty frame")
        if menu := _blocking_menu(frame):
            self.reset()
            return GameplaySurfaceEvidence(False, 0., 0., 0, f"{menu} controls visible", tool_kind=menu)
        shortcut_count = _main_shortcuts(frame)
        if not _main_hud_present(frame, shortcut_count):
            # Precision Farming ("Trồng Trọt Chính Xác") hides Q/C/Enter and
            # moves Esc to the top-right beside [X], replacing the bottom bar
            # with the 7-slot farming hotbar and left tool rail. Keep Status Bar
            # and stamina tracking active even while watering hides Tab/E.
            if self._precision_farming_landmarks(frame):
                self._was_active = True
                self._last_active_tool = "shovel"
                self._transient_misses = 0
                return GameplaySurfaceEvidence(
                    True, 0.0, 0.0, shortcut_count,
                    "precision farming HUD present", tool_kind="shovel",
                )
            # In-game Chat Input Bar (opened with Enter) hides bottom-left
            # Q/C/Enter and bottom-right Tab while keeping the live world open;
            # keep Status Bar visible so it smoothly glides above the chat bar.
            if chat_input_bar_present(frame):
                self._was_active = True
                self._last_active_tool = "main_hud"
                self._transient_misses = 0
                return GameplaySurfaceEvidence(
                    True, 0.0, 0.0, shortcut_count,
                    "in-game chat input bar present", tool_kind="main_hud",
                )
            if self.hysteresis_frames > 0 and self._was_active:
                self._transient_misses += 1
                if self._transient_misses <= self.hysteresis_frames:
                    return GameplaySurfaceEvidence(
                        True, 0.0, 0.0, shortcut_count,
                        "gameplay animation hysteresis", tool_kind=self._last_active_tool,
                    )
            self.reset()
            return GameplaySurfaceEvidence(False, 0., 0., shortcut_count,
                                           "main HUD keycaps absent", tool_kind="menu")
        tool_light, tool_dark = self._ratios(frame, self._TOOL_ROI.for_frame(frame))
        tab = self._TAB_ICON.inspect(frame)
        # Casting and collecting hide the Tab tool. The full Q/C/Enter
        # cluster plus Esc survives those actions. In Starsea Market / visiting
        # islands (Chợ Phiên), bare-hand Tab icons or dimmed shortcuts can
        # leave 2/3 shortcuts + Esc visible alongside the bottom-right UID
        # watermark; allow UID watermark presence as a secondary gameplay
        # confirmation ONLY after blocking menus and Esc/shortcut checks pass.
        uid_present = _uid_watermark_present(frame)
        # Empty-handed gathering / grabbing sea creatures on Snow & Starsea
        # islands shows the open-hand button above Tab; when _blocking_menu()
        # is clear and Esc + >=2/3 main shortcuts are present alongside that
        # Tab button, keep gameplay active so pickups never drop out.
        empty_hand_gameplay = bool(
            tab.kind == "interaction" and shortcut_count >= 2
        )
        active = tab.active or shortcut_count == len(_GAMEPLAY_KEYS) or uid_present or empty_hand_gameplay
        if active:
            self._was_active = True
            self._last_active_tool = tab.kind if tab.active else "main_hud"
            self._transient_misses = 0
            reason = (
                "main gameplay shortcuts present"
                if (tab.active or shortcut_count == len(_GAMEPLAY_KEYS))
                else "main gameplay HUD with UID watermark present"
            )
            return GameplaySurfaceEvidence(
                True, tool_light, tool_dark, shortcut_count,
                reason,
                tab.light_ratio, tab.dark_ratio, self._last_active_tool,
            )
        if self.hysteresis_frames > 0 and self._was_active:
            self._transient_misses += 1
            if self._transient_misses <= self.hysteresis_frames:
                return GameplaySurfaceEvidence(
                    True, tool_light, tool_dark, shortcut_count,
                    "gameplay animation hysteresis",
                    tab.light_ratio, tab.dark_ratio, self._last_active_tool,
                )
        self.reset()
        return GameplaySurfaceEvidence(
            False, tool_light, tool_dark, shortcut_count, tab.reason,
            tab.light_ratio, tab.dark_ratio, tab.kind,
        )

    def is_gameplay(self, frame: CaptureFrame) -> bool:
        evidence = self.inspect(frame)
        self.last_evidence = evidence
        return evidence.active


def _farm_keycap_present(frame: CaptureFrame, roi: RegionOfInterest) -> bool:
    """Detect a dark Precision Farming keycap even over cool blue sky, snow, or water."""
    if _button_caption(frame, roi):
        return True
    try:
        b, g, r = _bgr(frame, roi.for_frame(frame)).transpose(2, 0, 1)
    except ValueError:
        return False
    dark = (r < 126) & (g < 126) & (b < 134)
    bright = (r >= 195) & (g >= 195) & (b >= 180)
    return bool(dark.mean() >= 0.44 and 0.020 <= bright.mean() <= 0.36)


def _farm_badge_present(frame: CaptureFrame, roi: RegionOfInterest) -> bool:
    """Detect the top-right ``Năng Lực Trồng Trọt`` badge even over bright sky or snow."""
    if _button_caption(frame, roi):
        return True
    try:
        b, g, r = _bgr(frame, roi.for_frame(frame)).transpose(2, 0, 1)
    except ValueError:
        return False
    dark = (r < 130) & (g < 130) & (b < 136)
    bright = (r >= 195) & (g >= 195) & (b >= 180)
    return bool(dark.mean() >= 0.32 and 0.020 <= bright.mean() <= 0.38)


def _share_keycap_present(frame: CaptureFrame, roi: RegionOfInterest) -> bool:
    """Detect a dark bottom-center ``[T]`` keycap even over cool blue snow or water."""
    return _farm_keycap_present(frame, roi)


def share_prompt_present(frame: CaptureFrame) -> bool:
    """Pixel-only check for centered bottom-edge ``[T] Chia Sẻ`` / ``[T] Thoát Chia Sẻ`` prompts.

    Requires the normal top-left Esc + main shortcuts, a centered dark keycap
    capsule across the bottom prompt band (``x ~ 42%..49%``), and crisp white
    stroke transitions immediately to its right (including dark-outlined white
    glyphs over bright snow) so open brick/snow/grass ground or solid white
    blocks never false-lift.
    """
    if (frame.payload is None or frame.pixel_format != "BGRA32"
            or frame.width < 320 or frame.height < 180):
        return False
    if not _main_hud_present(frame):
        return False
    import numpy as np
    for keycap_roi, text_roi in _SHARE_PROMPT_CANDIDATES:
        if not _share_keycap_present(frame, keycap_roi):
            continue
        try:
            rect = text_roi.for_frame(frame)
        except ValueError:
            continue
        b, g, r = _bgr(frame, rect).transpose(2, 0, 1)
        low = np.minimum(np.minimum(b, g), r)
        high = np.maximum(np.maximum(b, g), r)
        white = (low >= 195) & ((high.astype(np.int16) - low.astype(np.int16)) <= 48)
        white_ratio = float(white.mean())
        gap = max(1, round(rect[2] / 45))
        if gap >= rect[2]:
            continue
        if 0.04 <= white_ratio <= 0.42:
            transitions = (white[:, :-gap] ^ white[:, gap:]).sum(axis=1)
            if np.count_nonzero(transitions >= 6) >= max(3, round(rect[3] * 0.20)):
                return True
        elif white_ratio > 0.42:
            # Bright snow/sky behind white text: require >= 8 true 1px
            # dark-outline glyph stroke edges across the row (at least 4
            # distinct strokes; strictly rejects solid white blocks which
            # have at most 2 outer edges, and pure snow which has 0).
            dark_outline = high <= 170
            outline_ratio = float(dark_outline.mean())
            if 0.02 <= outline_ratio <= 0.35:
                edges = (dark_outline[:, :-1] ^ dark_outline[:, 1:]).sum(axis=1)
                if np.count_nonzero(edges >= 8) >= max(3, round(rect[3] * 0.20)):
                    return True
    return False


def chat_input_bar_present(frame: CaptureFrame) -> bool:
    """Pure-CV, 100% language-agnostic check for the in-game Chat Input Bar (Enter).

    Detects the bottom-center dark-espresso capsule with warm-gold outline and
    right-side solid warm-gold Send pill button across 16:10, 16:9, 21:9, and
    4:3 viewports without running OCR. Strictly rejects full contacts/menu
    screens and normal gameplay frames where ``Q/C/Enter`` shortcuts are open.
    """
    if (
        frame.payload is None
        or frame.pixel_format != "BGRA32"
        or frame.width < 320
        or frame.height < 180
    ):
        return False
    if _blocking_menu(frame) is not None:
        return False
    if _main_shortcuts(frame) >= 2:
        return False
    import numpy as np

    try:
        send_rect = _CHAT_INPUT_SEND_PILL.for_frame(frame)
        top_rect = _CHAT_INPUT_TOP_BORDER.for_frame(frame)
        int_rect = _CHAT_INPUT_INTERIOR.for_frame(frame)
    except ValueError:
        return False

    def _warm_gold_mask(bgr):
        b = bgr[:, :, 0].astype(np.int16)
        g = bgr[:, :, 1].astype(np.int16)
        r = bgr[:, :, 2].astype(np.int16)
        return (
            (r >= 200) & (g >= 175) & (b <= 160)
            & ((r - b) >= 60) & ((g - b) >= 40) & ((r - g) <= 55)
        )

    # 1. Right-end warm-gold Send pill with dark paper-plane icon strokes.
    send_bgr = _bgr(frame, send_rect)
    send_gold = _warm_gold_mask(send_bgr)
    if float(send_gold.mean()) < 0.35:
        return False
    sb, sg, sr = send_bgr.transpose(2, 0, 1)
    send_dark = (sr <= 125) & (sg <= 120) & (sb <= 115)
    if float(send_dark.mean()) < 0.03:
        return False

    # 2. Continuous thin warm-gold top border across the capsule width
    #    (high column coverage >= 0.65, thin stroke area <= 0.48 so solid
    #    yellow floors or flower beds never false-trigger).
    top_bgr = _bgr(frame, top_rect)
    top_gold = _warm_gold_mask(top_bgr)
    if float(top_gold.any(axis=0).mean()) < 0.65 or float(top_gold.mean()) > 0.48:
        return False

    # 3. Dark warm-espresso capsule interior behind the text field.
    int_bgr = _bgr(frame, int_rect)
    ib = int_bgr[:, :, 0].astype(np.int16)
    ig = int_bgr[:, :, 1].astype(np.int16)
    ir = int_bgr[:, :, 2].astype(np.int16)
    dark_interior = (np.maximum(np.maximum(ir, ig), ib) < 125) & (ir >= ib - 8)
    return float(dark_interior.mean()) >= 0.45


def detect_status_dock_tier(frame: CaptureFrame, *, current_tier: str | None = None) -> str:
    """Classify which of the 4 vertical Status Bar dock tiers a frame requires.

    Priority order:
      1. ``above_farming_hotbar`` — Precision Farming (all 3 sub-tools [1]/[2]/[3]).
      2. ``above_chat_input`` — In-game Chat Input Bar (opened with Enter).
      3. Precision Farming lock: when already in ``above_farming_hotbar`` and
         normal gameplay HUD (top-left ``Esc`` + bottom-left ``Q/C/Enter``) is
         still absent, stay locked at ``above_farming_hotbar`` so watering
         animations, Tool 3 4-slot switches, or center toasts never drop the
         Status Bar onto the farming toolbar.
      4. ``above_share_prompt`` — Normal HUD with bottom-center ``[T] Chia Sẻ``.
      5. ``bottom_default`` — Normal HUD with open bottom-center edge.
    """
    if (frame.payload is None or frame.pixel_format != "BGRA32"
            or frame.width < 320 or frame.height < 180):
        return STATUS_DOCK_DEFAULT
    if GameplaySurfaceGate._precision_farming_landmarks(frame):
        return STATUS_DOCK_ABOVE_FARM
    if chat_input_bar_present(frame):
        return STATUS_DOCK_ABOVE_CHAT
    if current_tier == STATUS_DOCK_ABOVE_FARM and not _main_hud_present(frame):
        return STATUS_DOCK_ABOVE_FARM
    if share_prompt_present(frame):
        return STATUS_DOCK_ABOVE_SHARE
    return STATUS_DOCK_DEFAULT


_STATUS_DOCK_RANK: Mapping[str, int] = {
    STATUS_DOCK_DEFAULT: 0,
    STATUS_DOCK_ABOVE_SHARE: 1,
    STATUS_DOCK_ABOVE_CHAT: 2,
    STATUS_DOCK_ABOVE_FARM: 3,
}


class StatusDockTierTracker:
    """Thread-safe debounced 3-tier vertical dock state machine with asymmetric hysteresis.

    - Snaps cleanly on the first observed gameplay frame after startup/reset.
    - Lifting UP to a higher tier (to clear ``[T] Chia Sẻ`` or the Precision
      Farming toolbar) confirms quickly in ``confirm_frames`` distinct frames
      (~125-250ms at 8 Hz WGC cadence).
    - Dropping DOWN to a lower tier requires ``confirm_drop_frames`` consecutive
      distinct frames (defaults to ``confirm_frames`` when omitted for backwards
      compatibility). When exiting Precision Farming (``above_farming_hotbar``),
      consecutive non-farming frames settle directly onto the newest normal tier
      (``above_share_prompt`` or ``bottom_default``) so eating food / closing
      farming never double-bounces via ``bottom_default`` -> ``above_share_prompt``.
    - Deduplicates same-or-older frames (``ts <= last_timestamp``) so dual
      producers (WGC fast path + vision worker) never double-count one frame.
    """

    def __init__(self, *, confirm_frames: int = 2, confirm_drop_frames: int | None = None) -> None:
        self.confirm_frames = max(1, int(confirm_frames))
        self.confirm_drop_frames = (
            self.confirm_frames if confirm_drop_frames is None else max(1, int(confirm_drop_frames))
        )
        self._lock = Lock()
        self._tier = STATUS_DOCK_DEFAULT
        self._initialized = False
        self._pending_tier: str | None = None
        self._pending_count = 0
        self._last_timestamp: float | None = None

    @property
    def tier(self) -> str:
        with self._lock:
            return self._tier

    def reset(self) -> None:
        with self._lock:
            self._tier = STATUS_DOCK_DEFAULT
            self._initialized = False
            self._pending_tier = None
            self._pending_count = 0
            self._last_timestamp = None

    def observe(self, raw_tier: str, *, timestamp: float | None = None) -> str:
        candidate = raw_tier if raw_tier in STATUS_DOCK_TIERS else STATUS_DOCK_DEFAULT
        with self._lock:
            if timestamp is not None:
                ts = float(timestamp)
                if self._last_timestamp is not None and ts <= self._last_timestamp:
                    return self._tier
                self._last_timestamp = ts
            if not self._initialized:
                self._tier = candidate
                self._initialized = True
                self._pending_tier = None
                self._pending_count = 0
                return self._tier
            if candidate == self._tier:
                self._pending_tier = None
                self._pending_count = 0
                return self._tier
            cur_rank = _STATUS_DOCK_RANK.get(self._tier, 0)
            cand_rank = _STATUS_DOCK_RANK.get(candidate, 0)
            farm_rank = _STATUS_DOCK_RANK[STATUS_DOCK_ABOVE_FARM]
            if cur_rank == farm_rank and cand_rank < farm_rank:
                # Exiting Precision Farming: accumulate consecutive non-farm
                # frames and land directly on the latest settled normal tier
                # (avoids bottom_default -> above_share_prompt double-bounce).
                if self._pending_tier is not None and _STATUS_DOCK_RANK.get(self._pending_tier, 0) < farm_rank:
                    self._pending_count += 1
                    self._pending_tier = candidate
                else:
                    self._pending_tier = candidate
                    self._pending_count = 1
            elif candidate == self._pending_tier:
                self._pending_count += 1
            else:
                self._pending_tier = candidate
                self._pending_count = 1
            needed = self.confirm_frames if cand_rank > cur_rank else self.confirm_drop_frames
            if self._pending_count >= needed:
                self._tier = candidate
                self._pending_tier = None
                self._pending_count = 0
            return self._tier


FARM_HUD_REFERENCE_SIZE = (2560, 1600)


@dataclass(frozen=True, slots=True)
class FarmHudFrame:
    """Evidence-gated farming HUD snapshot.

    The food slots are positional on the farming HUD.  ``image_hash`` is kept
    as evidence so a quantity decrease is only attributed to the same visible
    item, never to a slot that changed to a different icon.
    """

    frame_id: str
    captured_at: datetime
    stamina_current: int | None
    food_slots: tuple[tuple[str, int, str], ...]
    stable: bool
    regions: Mapping[str, tuple[int, int, int, int]]
    evidence: Mapping[str, object] = field(default_factory=dict)

    @property
    def food_total(self) -> int | None:
        values = [count for _slot, count, _image_hash in self.food_slots]
        return sum(values) if values else None


class FarmHudAdapter:
    """Read the fixed farming HUD, not arbitrary on-screen text.

    This adapter is intentionally separate from result-banner recognition.
    It requires the farming title, the bottom-center watering/food toolbar and
    the left tool rail before asking OCR for the fixed numeric fields.
    """

    _TITLE = _anchored_roi("farm_title", (40, 20, 700, 150), FARM_HUD_REFERENCE_SIZE, "top_left")
    _TOOL_RAIL = _anchored_roi("farm_tool_rail", (0, 480, 300, 600), FARM_HUD_REFERENCE_SIZE, "center_left")
    _TOOLBAR = _anchored_roi("farm_food_toolbar", (850, 1240, 850, 320), FARM_HUD_REFERENCE_SIZE, "bottom_center")
    _TOOLBAR_CENTER = _anchored_roi("farm_food_toolbar_center", (1020, 1275, 520, 260), FARM_HUD_REFERENCE_SIZE, "bottom_center")
    _STAMINA = _anchored_roi("farm_stamina_current", (1940, 1190, 180, 180), FARM_HUD_REFERENCE_SIZE, "bottom_right")
    _FOOD_SLOTS = (
        ("food_slot_1", _anchored_roi("farm_food_slot_1", (1160, 1370, 150, 150), FARM_HUD_REFERENCE_SIZE, "bottom_center")),
        ("food_slot_2", _anchored_roi("farm_food_slot_2", (1340, 1370, 150, 150), FARM_HUD_REFERENCE_SIZE, "bottom_center")),
        ("food_slot_3", _anchored_roi("farm_food_slot_3", (1520, 1370, 150, 150), FARM_HUD_REFERENCE_SIZE, "bottom_center")),
    )
    _OCR_REGIONS = {
        "farm_title": _TITLE,
        "farm_action": _TOOLBAR,
        "stamina_current": _STAMINA,
        # Count crops are deliberately smaller than the slot so the status
        # strip cannot be mistaken for an inventory number.
        "food_slot_1_count": _anchored_roi("food_slot_1_count", (1190, 1420, 100, 70), FARM_HUD_REFERENCE_SIZE, "bottom_center"),
        "food_slot_2_count": _anchored_roi("food_slot_2_count", (1370, 1420, 100, 70), FARM_HUD_REFERENCE_SIZE, "bottom_center"),
        "food_slot_3_count": _anchored_roi("food_slot_3_count", (1550, 1420, 100, 70), FARM_HUD_REFERENCE_SIZE, "bottom_center"),
    }

    def __init__(self, capture: CaptureProvider, *, ocr: OcrProvider) -> None:
        self.capture = capture
        self.ocr = ocr
        self._last_signature: tuple | None = None
        self._stable_frames = 0

    @staticmethod
    def _title_matches(value: str | None) -> bool:
        if not value:
            return False
        import unicodedata
        folded = unicodedata.normalize("NFKD", value).casefold()
        folded = "".join(char for char in folded if not unicodedata.combining(char))
        compact = re.sub(r"[^a-z0-9]+", " ", folded).strip()
        # Support Vietnamese ("Trồng Trọt Chính Xác"), English ("Precision Farming"),
        # and common Latin/Romance/Germanic precision-farming titles.
        if "trot" in compact and ("xac" in compact or "x c" in compact):
            return True
        if "precision" in compact and ("farm" in compact or "agricult" in compact or "cultiv" in compact):
            return True
        if "prazis" in compact and ("anbau" in compact or "landwirt" in compact or "farm" in compact):
            return True
        if "bertani" in compact and "presisi" in compact:
            return True
        # Non-Latin verified Precision Farming header tokens (CJK/JA/KO/RU/TH).
        raw = str(value).strip()
        return any(tok in raw for tok in ("精准种植", "精準種植", "精密栽培", "정밀 재배", "Точное земледелие", "ทำฟาร์ม"))

    @staticmethod
    def _parse_number(value: str | None) -> int | None:
        if not isinstance(value, str):
            return None
        value = value.strip()
        if not value.isascii() or not value.isdecimal() or len(value) > 5:
            return None
        number = int(value)
        return number if number >= 0 else None

    @classmethod
    def is_surface_present(cls, frame: CaptureFrame) -> bool:
        """Pixel-only check for Precision Farming ("Trồng Trọt Chính Xác") across all 3 tools."""
        # The normal world HUD places Esc and ping in the farm header crop.
        # Its bottom toolbar is a shortcut, not the food-slot panel.
        if frame.payload is not None and frame.pixel_format == "BGRA32" and frame.width >= 320 and _button_caption(frame, _ESC_KEY):
            return False
        title_light, _ = GameplaySurfaceGate._ratios(frame, cls._TITLE.for_frame(frame))
        toolbar_light, _ = GameplaySurfaceGate._ratios(frame, cls._TOOLBAR.for_frame(frame))
        center_toolbar_light, _ = GameplaySurfaceGate._ratios(frame, cls._TOOLBAR_CENTER.for_frame(frame))
        tool_light, _ = GameplaySurfaceGate._ratios(frame, cls._TOOL_RAIL.for_frame(frame))
        has_toolbar = toolbar_light >= 0.12 or center_toolbar_light >= 0.09
        return title_light >= 0.02 and has_toolbar and tool_light >= 0.012

    def _surface_present(self, frame: CaptureFrame) -> bool:
        return self.is_surface_present(frame)

    def surface_present(self, frame: CaptureFrame) -> bool:
        """Return pixel-only evidence that the farming toolbar is visible.

        Layout must reserve the toolbar even when OCR is unavailable or the
        numeric fields are temporarily obscured by a banner. This method is
        limited to the fixed title/toolbar/tool-rail UI ROIs and performs no
        text recognition or input.
        """
        return self._surface_present(frame)

    def observe(self, frame: CaptureFrame | None = None) -> FarmHudFrame | None:
        frame = frame if frame is not None else self.capture.capture()
        if not self._surface_present(frame):
            self._last_signature = None
            self._stable_frames = 0
            return None
        regions = {name: roi.for_frame(frame) for name, roi in self._OCR_REGIONS.items()}
        try:
            if isinstance(self.ocr, OnnxOcrProvider):
                # A bright background and ping text can satisfy the pixel
                # gate. Admit the extra HUD fields only after reading the
                # header. An invalid one falls through to the digit gauge.
                title_roi = {"farm_title": regions["farm_title"]}
                result = self.ocr.read_diagnostic(frame, VisionResult(True, 1.0, title_roi))
            else:
                result = self.ocr.read(frame, VisionResult(True, 1.0, regions))
            title = result.get("farm_title")
            title_score = result.field_confidence.get("farm_title", result.confidence)
            if title_score < .85 or not self._title_matches(title):
                self._last_signature = None
                self._stable_frames = 0
                return None
            if isinstance(self.ocr, OnnxOcrProvider):
                numbers = {key: rect for key, rect in regions.items()
                           if key == "stamina_current" or key.endswith("_count")}
                result = self.ocr.read_diagnostic(frame, VisionResult(True, 1.0, numbers))
        except Exception as exc:
            _LOG.debug("farm HUD OCR unavailable: %s", exc)
            self._last_signature = None
            self._stable_frames = 0
            return None
        stamina = (self._parse_number(result.get("stamina_current"))
                   if result.field_confidence.get("stamina_current", 0) >= .85 else None)
        slots: list[tuple[str, int, str]] = []
        for slot_name, slot_roi in self._FOOD_SLOTS:
            count = self._parse_number(result.get(f"{slot_name}_count"))
            if count is None or result.field_confidence.get(f"{slot_name}_count", 0) < .85:
                continue
            # Exclude the lower-right quantity glyph.  The hash identifies the
            # item in the slot; changing its count must not look like a new
            # item and reset food-use attribution.
            x, y, width, height = slot_roi.for_frame(frame)
            icon_rect = (x + round(width * .12), y + round(height * .08),
                         max(1, round(width * .76)), max(1, round(height * .62)))
            image_hash = hashlib.sha256(_bgr(frame, icon_rect).tobytes()).hexdigest()
            slots.append((slot_name, count, image_hash))
        if stamina is None and not slots:
            self._last_signature = None
            self._stable_frames = 0
            return None
        signature = (stamina, tuple((name, count, image_hash) for name, count, image_hash in slots))
        if signature == self._last_signature:
            self._stable_frames += 1
        else:
            self._last_signature = signature
            self._stable_frames = 1
        return FarmHudFrame(
            frame_id=frame.frame_id, captured_at=frame.captured_at,
            stamina_current=stamina, food_slots=tuple(slots), stable=self._stable_frames >= 2,
            regions=regions,
            evidence={
                "method": "fixed_farming_hud_rois",
                "title": title,
                "title_confidence": title_score,
                "confidence": {**result.field_confidence, "farm_title": title_score},
                "stable_frames": self._stable_frames,
                "toolbar_roi": regions["farm_action"],
                "stamina_roi": regions["stamina_current"],
            },
        )


@dataclass(frozen=True, slots=True)
class GameplayHudMetricsFrame:
    """Stable numeric HUD evidence shared by farming and tool actions."""

    frame_id: str
    captured_at: datetime
    stamina_current: int | None
    farm: FarmHudFrame | None
    stable: bool
    regions: Mapping[str, tuple[int, int, int, int]]
    evidence: Mapping[str, object] = field(default_factory=dict)

    @property
    def food_slots(self) -> tuple[tuple[str, int, str], ...]:
        return self.farm.food_slots if self.farm is not None else ()


class GameplayHudMetricsAdapter:
    """Read only the anchored stamina/food HUD after gameplay admission.

    Farming supplies the additional title and food-slot evidence.  Chopping,
    watering and planting still pass through the same stamina ROI even though
    their farming toolbar is not visible.
    """

    _STAMINA = FarmHudAdapter._STAMINA

    def __init__(self, capture: CaptureProvider, *, ocr: OcrProvider) -> None:
        self.capture = capture
        self.ocr = ocr
        self.farm = FarmHudAdapter(capture, ocr=ocr)
        self._last_signature: tuple | None = None
        self._stable_frames = 0
        self._last_frame_id: str | None = None
        self._stamina_roi_cache: dict[str, tuple[bytes, int | None, tuple[int, int, int, int], float]] = {}

    def reset_capture_evidence(self) -> None:
        """Old samples cannot confirm a new day's stamina or food reading."""
        self._last_signature = self.farm._last_signature = None
        self._stable_frames = self.farm._stable_frames = 0
        self._last_frame_id = None
        self._stamina_roi_cache.clear()

    @staticmethod
    def _parse_number(value: str | None) -> int | None:
        return FarmHudAdapter._parse_number(value)

    @staticmethod
    def _digit_strokes(frame, rect):
        # The gauge changes from cream/white to orange-red near zero ("1", "0").
        # A resource, chat label or empty background in the same region is not
        # a numeric HUD. Narrow single digits like "1" occupy ~1.5-2% of width.
        b, g, r = _bgr(frame, rect).transpose(2, 0, 1)
        ink = ((r >= 190) & (g >= 175) & (b >= 150)) | (
            (r >= 150) & (g >= 48) & (g <= 145) & (b <= 100)
            & (r.astype("int16") - b >= 75)
        )
        ink_ratio = float(ink.mean())
        row_cov = float(ink.any(axis=1).mean())
        if .015 <= ink_ratio <= .50 and .32 <= row_cov <= .94:
            return True
        # White stamina digits over bright ocean foam/sand can push bright-pixel
        # share above 50%; admit them only when dark digit outline/backdrop
        # contrast is also present (rejecting uniform bright snow/glare).
        if .50 < ink_ratio <= .82 and row_cov >= .32:
            dark = (r <= 135) & (g <= 135) & (b <= 135)
            return float(dark.mean()) >= .03
        return False

    def _read_calibrated_stamina(self, frame: CaptureFrame) -> tuple[int | None, tuple[int, int, int, int] | None, float]:
        """Read stamina across both normal and Tab-hidden shifted wheel positions.

        Uses a fast pixel-diff cache per digit ROI so unchanged stamina digits
        skip PP-OCRv5 inference 100%.
        """
        best: tuple[int, tuple[int, int, int, int], float] | None = None
        for key in ("stamina_digits", "stamina_digits_shifted"):
            region = _RIBBON_ROIS[key].for_frame(frame)
            digest = hashlib.blake2s(_bgr(frame, region).tobytes(), digest_size=12).digest()
            cached = self._stamina_roi_cache.get(key)
            if cached is not None and cached[0] == digest and cached[2] == region:
                parsed, _, conf = cached[1], cached[2], cached[3]
                if parsed is not None:
                    if best is None or conf > best[2]:
                        best = (parsed, region, conf)
                        if key == "stamina_digits" and conf >= 0.90:
                            break
                continue
            if not self._digit_strokes(frame, region):
                self._stamina_roi_cache[key] = (digest, None, region, 0.0)
                continue
            try:
                result = self.ocr.read_stamina(frame, region)
            except Exception as exc:
                _LOG.debug("gameplay HUD stamina OCR unavailable (%s): %s", key, exc)
                continue
            raw = result.get("stamina_current")
            conf = float(result.field_confidence.get("stamina_current", 0.0))
            parsed = self._parse_number(raw) if conf >= 0.85 else None
            if parsed is not None and raw is not None and len(raw.strip()) <= 3:
                self._stamina_roi_cache[key] = (digest, parsed, region, conf)
                if best is None or conf > best[2]:
                    best = (parsed, region, conf)
                    if key == "stamina_digits" and conf >= 0.90:
                        break
            else:
                self._stamina_roi_cache[key] = (digest, None, region, conf)
        return best if best is not None else (None, None, 0.0)

    def observe(self, frame: CaptureFrame | None = None, *, gauge_only=False) -> GameplayHudMetricsFrame | None:
        frame = frame if frame is not None else self.capture.capture()
        if _blocking_menu(frame):
            self.reset_capture_evidence()
            return None
        if not frame.frame_id or self._last_frame_id == frame.frame_id:
            return None
        self._last_frame_id = frame.frame_id
        calibrated = (_supports_reward_ribbon(frame) and frame.pixel_format == "BGRA32"
                      and frame.payload is not None and isinstance(self.ocr, OnnxOcrProvider))
        # Pixel landmarks already detect Precision Farming in <0.2ms. Never run
        # PP-OCRv5 on Precision Farming headers/buttons/slots on every frame;
        # use the pixel-diff-cached <0.6ms HsvStaminaOcr fast-path directly.
        precision_farming_pixel = bool(calibrated and GameplaySurfaceGate._precision_farming_landmarks(frame))
        farm = None if (gauge_only or precision_farming_pixel) else self.farm.observe(frame)
        if farm is not None:
            stamina = farm.stamina_current
            regions = dict(farm.regions)
            scores = dict(farm.evidence["confidence"])
            if stamina is None and calibrated:
                # FarmHudAdapter's wide use_det=True ROI can miss low-contrast
                # orange-red single digits ("1", "0") while still reading food
                # slots. Fall back to the calibrated tight stamina digit reader.
                fb_stamina, fb_region, fb_conf = self._read_calibrated_stamina(frame)
                if fb_stamina is not None and fb_region is not None:
                    stamina = fb_stamina
                    regions["stamina_current"] = fb_region
                    scores["stamina_current"] = fb_conf
                    signature = (fb_region, stamina)
                    self._stable_frames = self._stable_frames + 1 if signature == self._last_signature else 1
                    self._last_signature = signature
                else:
                    self._last_signature = None
                    self._stable_frames = farm.evidence["stable_frames"]
            else:
                # The farming adapter has already compared these frame samples.
                self._last_signature = None
                self._stable_frames = farm.evidence["stable_frames"]
        else:
            if calibrated:
                stamina, region, confidence = self._read_calibrated_stamina(frame)
                if stamina is None or region is None:
                    self.reset_capture_evidence()
                    return None
                regions = {"stamina_current": region}
                scores = {"stamina_current": confidence}
            else:
                region = self._STAMINA.for_frame(frame)
                regions = {"stamina_current": region}
                try:
                    result = self.ocr.read(frame, VisionResult(True, 1.0, regions))
                except Exception as exc:
                    _LOG.debug("gameplay HUD OCR unavailable: %s", exc)
                    self.reset_capture_evidence()
                    return None
                scores = result.field_confidence
                confidence = scores.get("stamina_current", 0)
                stamina = self._parse_number(result.get("stamina_current")) if confidence >= .85 else None
                if stamina is None:
                    self.reset_capture_evidence()
                    return None
            signature = (region, stamina)
            self._stable_frames = self._stable_frames + 1 if signature == self._last_signature else 1
            self._last_signature = signature
        return GameplayHudMetricsFrame(
            frame_id=frame.frame_id, captured_at=frame.captured_at,
            stamina_current=stamina, farm=farm, stable=self._stable_frames >= 2,
            regions=regions,
            evidence={"method": "fixed_gameplay_hud_rois", "stable_frames": self._stable_frames,
                      "confidence": dict(scores), "farm_surface": farm is not None or precision_farming_pixel},
        )

    def observe_batch(self, frames, *, reward=False):
        """A short result can be the last opportunity to see the new balance.

        Compare the two newest distinct captures, even on the banner path.
        Only the newest frame can trigger the more expensive farm-slot scan.
        """
        latest = None
        for frame in frames[-2:]:
            current = self.observe(frame, gauge_only=reward or frame is not frames[-1])
            # Keep the newest reading, even while it needs confirmation.
            # An older stable 30 must not accompany a new receipt showing 28.
            if current is not None:
                latest = current
        return latest


@dataclass(frozen=True, slots=True)
class CurrentFishFrame:
    """One read-only HUD/current-target observation.

    This contract is deliberately independent from :class:`CatchPanelFrame`.
    A target label is useful context, but it is never a catch receipt and is
    never persisted or passed to the catch recognizer.
    """

    frame_id: str
    captured_at: datetime
    roi: tuple[int, int, int, int]
    hud_visible: bool
    observed_name: str | None = None
    display_name: str | None = None
    confidence: float = 0.0
    diagnostic: str | None = None
    ocr_diagnostic: str | None = None
    visual_quality: str = "unknown"
    visual_confidence: float = 0.0
    signal_evidence: Mapping[str, Mapping[str, object]] = field(default_factory=dict)


class LiveCurrentFishAdapter:
    """Read a lower-left HUD target from an already captured frame.

    Pixel evidence is checked before OCR.  ``observe(frame)`` is the normal
    overlay path and therefore reuses the observer's persistent capture
    stream; calling it without a frame is supported for one-shot callers.
    The optional catalog resolver returns a canonical display name only and
    cannot create a catch event or write to the database.
    """

    def __init__(
        self,
        capture: CaptureProvider,
        hud_roi: RegionOfInterest,
        *,
        ocr: OcrProvider,
        catalog_resolver: Callable[[str], str | None] | None = None,
        result_panel_detector: Callable[[CaptureFrame, tuple[int, int, int, int]], bool] | None = None,
    ) -> None:
        self.capture = capture
        self.hud_roi = hud_roi
        self.ocr = ocr
        self.catalog_resolver = catalog_resolver
        self.result_panel_detector = result_panel_detector
        self.appearance = PanelAppearanceDetector()
        self._last_digest = None
        self._last_ocr_at = 0.0
        self._cached_target: CurrentFishFrame | None = None
        self._ocr_interval_seconds = 2.0

    def _finish(self, target: CurrentFishFrame) -> CurrentFishFrame:
        self._last_ocr_at = time.monotonic()
        self._cached_target = target
        return target

    def observe(self, frame: CaptureFrame | None = None, *, ocr_only=False) -> CurrentFishFrame:
        frame = frame if frame is not None else self.capture.capture()
        rect = self.hud_roi.for_frame(frame)
        # The lower-left lane is shared by the current-target label and the
        # game's result ribbons.  Once the result adapter has identity
        # evidence, the pixels in this lane are not a current target.  Do this
        # before the HUD cache/OCR path so a previous target cannot remain on
        # screen while a stack of reward banners is visible.
        if self.result_panel_detector is not None:
            try:
                if self.result_panel_detector(frame, rect):
                    self._cached_target = None
                    return CurrentFishFrame(
                        frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                        hud_visible=False, diagnostic="result banner occupies current-target lane",
                        ocr_diagnostic=getattr(self.ocr, "diagnostic", None),
                    )
            except Exception as exc:
                _LOG.debug("result-panel lane gate unavailable: %s", exc)
        visible, _changed, _digest = self.appearance.inspect(frame, rect)
        if not visible:
            self._cached_target = None
            return CurrentFishFrame(
                frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                hud_visible=False, diagnostic="no HUD/current-fish pixel evidence",
                ocr_diagnostic=getattr(self.ocr, "diagnostic", None),
            )
        # Current-fish OCR remains independent from the activity ledger, but
        # it is not allowed to compete with an identity-confirmed result
        # banner in the shared lower-left lane.  In live ``ocr_only`` mode,
        # honor the diagnostic throttle interval even when animated water
        # pixels behind the HUD change every frame.
        key = (rect, _digest)
        now_mono = time.monotonic()
        if (self._cached_target is not None
                and (ocr_only or self._last_digest == key)
                and now_mono - self._last_ocr_at < self._ocr_interval_seconds):
            return replace(self._cached_target, frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect)
        self._last_digest = key
        if ocr_only and isinstance(self.ocr, OnnxOcrProvider):
            if _supports_reward_ribbon(frame) and GameplaySurfaceGate._precision_farming_landmarks(frame):
                return self._finish(CurrentFishFrame(
                    frame.frame_id, frame.captured_at, rect, False,
                    diagnostic="precision farming HUD active; skipping fish HUD OCR",
                ))
        if hasattr(self.ocr, "_roi_cache") and not _has_text(frame, rect):
            return self._finish(CurrentFishFrame(
                frame.frame_id, frame.captured_at, rect, False,
                diagnostic="no bright HUD glyphs",
            ))
        vision = VisionResult(ui_visible=True, confidence=1.0, regions={self.hud_roi.name: rect})
        try:
            if ocr_only and isinstance(self.ocr, OnnxOcrProvider):
                result = self.ocr.read_diagnostic(frame, vision)
            else:
                result = self.ocr.read(frame, vision)
        except Exception as exc:  # optional provider boundary
            return self._finish(CurrentFishFrame(
                frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                hud_visible=False, confidence=0.0, diagnostic=f"HUD/current-fish OCR unavailable: {exc}",
                ocr_diagnostic=getattr(self.ocr, "diagnostic", None),
            ))
        observed = result.get("current_fish") or result.get(self.hud_roi.name)
        confidence = result.field_confidence.get("current_fish", result.confidence)
        if confidence < CURRENT_FISH_MIN_OCR_CONFIDENCE:
            return self._finish(CurrentFishFrame(
                frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                hud_visible=bool(observed), confidence=confidence,
                diagnostic="HUD/current-fish OCR confidence below safe threshold",
                ocr_diagnostic=result.diagnostic or getattr(self.ocr, "diagnostic", None),
            ))
        if self.catalog_resolver and result.lines.get(self.hud_roi.name):
            matches = {}
            for line, score in result.lines[self.hud_roi.name]:
                label = self.catalog_resolver(line)
                if label:
                    matches[label] = max(matches.get(label, (0, "")), (score, line))
            if len(matches) == 1:
                confidence, observed = next(iter(matches.values()))
            elif len(matches) > 1:
                observed = None
        normalized = normalize_ocr_text(observed)
        if not normalized:
            return self._finish(CurrentFishFrame(
                frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                hud_visible=False, confidence=confidence,
                diagnostic="HUD/current-fish evidence present but name not observed",
                ocr_diagnostic=result.diagnostic or getattr(self.ocr, "diagnostic", None),
            ))
        safe_observed = observed if re.search(r"[^\W\d_]{2}", observed, flags=re.UNICODE) else None
        # Raw OCR is never a display fallback.  The resolver is the catalog
        # gate: unresolved, partial, garbage, and unverified aliases are all
        # intentionally hidden from the overlay.
        if self.catalog_resolver is None:
            return self._finish(CurrentFishFrame(
                frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                hud_visible=True, observed_name=safe_observed, confidence=confidence,
                diagnostic="HUD/current-fish text has no catalog resolver",
                ocr_diagnostic=result.diagnostic or getattr(self.ocr, "diagnostic", None),
            ))
        try:
            resolved = self.catalog_resolver(normalized)
        except Exception:
            resolved = None
        # Preserve the adapter's historical resolver contract for providers
        # that distinguish display casing, but only retry an input whose sole
        # normalization change was case.  Garbage and partial tokens cannot
        # reach this fallback because they are unchanged by casefolding.
        if (
            (not isinstance(resolved, str) or not resolved.strip())
            and observed != normalized
            and observed.casefold() == normalized
        ):
            try:
                resolved = self.catalog_resolver(observed)
            except Exception:
                resolved = None
        if not isinstance(resolved, str) or not resolved.strip():
            return self._finish(CurrentFishFrame(
                frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                hud_visible=True, observed_name=safe_observed, confidence=confidence,
                diagnostic="HUD/current-fish text is not an exact local catalog match",
                ocr_diagnostic=result.diagnostic or getattr(self.ocr, "diagnostic", None),
            ))
        return self._finish(CurrentFishFrame(
            frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
            hud_visible=True, observed_name=observed, display_name=resolved.strip(),
            confidence=confidence, ocr_diagnostic=result.diagnostic or getattr(self.ocr, "diagnostic", None),
        ))


@dataclass(frozen=True, slots=True)
class UidObservation:
    """Debounced bottom-right ``UID: <digits>`` observation."""

    frame_id: str
    captured_at: datetime
    roi: tuple[int, int, int, int]
    uid: str | None
    raw_text: str | None = None
    confidence: float = 0.0
    locked: bool = False
    switched: bool = False
    diagnostic: str | None = None


class LiveUidAdapter:
    """Single-shot bottom-right UID reader with anti-glitch stability debouncing.

    Supports all valid 6-12 digit UIDs.  Requires ``confirm_frames`` (default 2)
    consecutive matching reads at ``>= min_confidence`` (default ``0.90``) to
    initially lock a UID, and ``switch_confirm_frames`` (default 3) consecutive
    reads at ``>= switch_min_confidence`` (default ``0.93``) to switch away from
    an already-locked UID.  Never drops an already-locked UID on an occluded or
    noisy frame, and rejects strict truncated prefixes of ``locked_uid`` unless
    ``clear_lock=True`` or sustained UID-absent menu rescan armed prefix switch.
    In default single-shot mode (``reverify_interval_seconds=None``), once
    locked the adapter performs **0 periodic UID OCR calls** during continuous
    gameplay until re-armed on a new game process attach, returning from a
    sustained login/title/account-switch menu state, or explicit
    ``trigger_uid_rescan()``.
    """

    def __init__(
        self,
        ocr: OcrProvider,
        *,
        uid_roi: RegionOfInterest | None = None,
        confirm_frames: int = 3,
        switch_confirm_frames: int = 3,
        min_confidence: float = 0.96,
        switch_min_confidence: float = 0.96,
        reverify_interval_seconds: float | None = None,
        unlocked_poll_seconds: float = 0.35,
        known_uids: Iterable[str] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if confirm_frames < 1:
            raise ValueError("confirm_frames must be at least 1")
        if switch_confirm_frames < 1:
            raise ValueError("switch_confirm_frames must be at least 1")
        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError("min_confidence must be between 0 and 1")
        if not 0.0 <= switch_min_confidence <= 1.0:
            raise ValueError("switch_min_confidence must be between 0 and 1")
        self.ocr = ocr
        self.uid_roi = uid_roi or default_uid_roi()
        self.confirm_frames = int(confirm_frames)
        self.switch_confirm_frames = max(self.confirm_frames, int(switch_confirm_frames))
        self.min_confidence = float(min_confidence)
        self.switch_min_confidence = max(self.min_confidence, float(switch_min_confidence))
        self.reverify_interval_seconds: float | None = (
            None if reverify_interval_seconds is None else max(0.0, float(reverify_interval_seconds))
        )
        self.unlocked_poll_seconds = max(0.0, float(unlocked_poll_seconds))
        self._clock = clock or time.monotonic
        self.locked_uid: str | None = None
        self.locked_confidence: float = 0.0
        self._known_uids: set[str] = {
            u.strip() for u in (known_uids or ())
            if isinstance(u, str) and u.strip().isascii() and u.strip().isdecimal()
        }
        self._rescan_armed: bool = True
        self._allow_prefix_switch: bool = False
        self._pending_uid: str | None = None
        self._pending_count: int = 0
        self._last_checked_at: float = float("-inf")
        self._last_uid_digest: bytes | None = None
        self._name_pending: str | None = None
        self._name_pending_count: int = 0

    def trigger_uid_rescan(self, *, clear_lock: bool = False, allow_prefix_switch: bool = False) -> None:
        """Explicitly arm a single-shot UID OCR check on upcoming gameplay frames."""
        self._rescan_armed = True
        self._last_checked_at = float("-inf")
        self._last_uid_digest = None
        self._pending_uid = None
        self._pending_count = 0
        if clear_lock:
            self.locked_uid = None
            self.locked_confidence = 0.0
            self._allow_prefix_switch = False
        elif allow_prefix_switch:
            self._allow_prefix_switch = True

    def reset_reverify_timer(self) -> None:
        """Re-arm UID verification without dropping the existing lock."""
        self.trigger_uid_rescan(clear_lock=False)

    @staticmethod
    def _fallback_uid_rect(
        frame: CaptureFrame,
        primary_rect: tuple[int, int, int, int],
    ) -> tuple[int, int, int, int] | None:
        """Return a slightly wider bottom-right UID crop for small or 4:3 windowed frames."""
        if frame.width < 320 or frame.height < 180:
            return None
        if frame.height > 820 and (frame.width / max(1, frame.height)) >= 1.55:
            return None
        fb_w = max(primary_rect[2], min(frame.width, round(frame.width * 0.28)))
        fb_h = max(primary_rect[3], min(frame.height, max(32, round(frame.height * 0.055))))
        fb_rect = (frame.width - fb_w, frame.height - fb_h, fb_w, fb_h)
        return fb_rect if fb_rect != primary_rect else None

    def _extract_uid_from_result(self, result: OcrResult) -> tuple[str | None, str | None, float]:
        raw_text = result.get("uid") or result.get(self.uid_roi.name)
        score = float(result.field_confidence.get("uid", result.field_confidence.get(self.uid_roi.name, result.confidence)))
        parsed = parse_uid_text(raw_text)
        if not parsed and result.lines:
            for candidate_lines in result.lines.values():
                for line_text, line_score in candidate_lines:
                    candidate_uid = parse_uid_text(line_text)
                    if candidate_uid and float(line_score) >= score:
                        parsed = candidate_uid
                        raw_text = line_text
                        score = float(line_score)
        return parsed, raw_text, score

    def _read_uid_ocr(self, frame: CaptureFrame, rect: tuple[int, int, int, int]) -> OcrResult:
        read_uid = getattr(self.ocr, "read_uid", None)
        if callable(read_uid):
            return read_uid(frame, rect)
        return self.ocr.read(frame, VisionResult(True, 1.0, {"uid": rect}))

    def observe(self, frame: CaptureFrame, *, force: bool = False, now: float | None = None) -> UidObservation:
        rect = self.uid_roi.for_frame(frame)
        stamp = self._clock() if now is None else float(now)
        if not force and self.locked_uid is not None and self._pending_uid is None:
            if self.reverify_interval_seconds is None:
                if not self._rescan_armed:
                    return UidObservation(
                        frame_id=frame.frame_id,
                        captured_at=frame.captured_at,
                        roi=rect,
                        uid=self.locked_uid,
                        confidence=self.locked_confidence,
                        locked=True,
                        switched=False,
                        diagnostic="uid locked (single-shot)",
                    )
            elif (stamp - self._last_checked_at) < self.reverify_interval_seconds:
                return UidObservation(
                    frame_id=frame.frame_id,
                    captured_at=frame.captured_at,
                    roi=rect,
                    uid=self.locked_uid,
                    confidence=self.locked_confidence,
                    locked=True,
                    switched=False,
                    diagnostic="uid reverify throttled",
                )
        elif not force and (stamp - self._last_checked_at) < self.unlocked_poll_seconds:
            return UidObservation(
                frame_id=frame.frame_id,
                captured_at=frame.captured_at,
                roi=rect,
                uid=self.locked_uid,
                confidence=self.locked_confidence,
                locked=self.locked_uid is not None,
                switched=False,
                diagnostic="uid poll throttled",
            )
        self._last_checked_at = stamp
        uid_digest: bytes | None = None
        if (isinstance(self.ocr, OnnxOcrProvider) and self.locked_uid is not None
                and self._pending_uid is None and not force and not self._rescan_armed
                and frame.payload is not None and frame.pixel_format == "BGRA32"):
            uid_digest = hashlib.blake2s(_bgr(frame, rect).tobytes(), digest_size=12).digest()
            if uid_digest == self._last_uid_digest:
                return UidObservation(
                    frame_id=frame.frame_id,
                    captured_at=frame.captured_at,
                    roi=rect,
                    uid=self.locked_uid,
                    confidence=self.locked_confidence,
                    locked=True,
                    switched=False,
                    diagnostic="uid ROI unchanged; lock retained",
                )
        try:
            result = self._read_uid_ocr(frame, rect)
        except Exception as exc:
            self._pending_uid = None
            self._pending_count = 0
            return UidObservation(
                frame_id=frame.frame_id,
                captured_at=frame.captured_at,
                roi=rect,
                uid=self.locked_uid,
                confidence=self.locked_confidence,
                locked=self.locked_uid is not None,
                switched=False,
                diagnostic=f"uid OCR unavailable: {exc}",
            )

        parsed, raw_text, score = self._extract_uid_from_result(result)
        if (not parsed or not (self.min_confidence <= score <= 1.0)) and frame.payload is not None:
            fb_rect = self._fallback_uid_rect(frame, rect)
            if fb_rect is not None:
                try:
                    fb_result = self._read_uid_ocr(frame, fb_rect)
                    fb_parsed, fb_raw, fb_score = self._extract_uid_from_result(fb_result)
                    if fb_parsed and (
                        not parsed
                        or (fb_score > score and fb_score >= self.min_confidence)
                        or (score < self.min_confidence and fb_score > score)
                    ):
                        parsed, raw_text, score, rect = fb_parsed, fb_raw, fb_score, fb_rect
                except Exception:
                    pass
        if not parsed or not (self.min_confidence <= score <= 1.0):
            self._pending_uid = None
            self._pending_count = 0
            return UidObservation(
                frame_id=frame.frame_id,
                captured_at=frame.captured_at,
                roi=rect,
                uid=self.locked_uid,
                raw_text=raw_text,
                confidence=self.locked_confidence if self.locked_uid is not None else score,
                locked=self.locked_uid is not None,
                switched=False,
                diagnostic="uid missing or below confidence threshold; retaining lock" if self.locked_uid else "uid not confirmed",
            )

        if parsed == self.locked_uid:
            self.locked_confidence = score
            self._rescan_armed = False
            self._allow_prefix_switch = False
            if uid_digest is None and frame.payload is not None and frame.pixel_format == "BGRA32":
                uid_digest = hashlib.blake2s(_bgr(frame, rect).tobytes(), digest_size=12).digest()
            self._last_uid_digest = uid_digest
            self._pending_uid = None
            self._pending_count = 0
            return UidObservation(
                frame_id=frame.frame_id,
                captured_at=frame.captured_at,
                roi=rect,
                uid=self.locked_uid,
                raw_text=raw_text,
                confidence=score,
                locked=True,
                switched=False,
                diagnostic="uid confirmed",
            )

        is_switching = self.locked_uid is not None
        if not self._allow_prefix_switch:
            reference_uids = set(self._known_uids)
            if self.locked_uid is not None:
                reference_uids.add(self.locked_uid)
            if any(ref.startswith(parsed) and len(parsed) < len(ref) for ref in reference_uids):
                self._pending_uid = None
                self._pending_count = 0
                return UidObservation(
                    frame_id=frame.frame_id,
                    captured_at=frame.captured_at,
                    roi=rect,
                    uid=self.locked_uid,
                    raw_text=raw_text,
                    confidence=self.locked_confidence if self.locked_uid is not None else 0.0,
                    locked=self.locked_uid is not None,
                    switched=False,
                    diagnostic="uid truncated prefix rejected; retaining lock",
                )
        if is_switching:
            if score < self.switch_min_confidence:
                self._pending_uid = None
                self._pending_count = 0
                return UidObservation(
                    frame_id=frame.frame_id,
                    captured_at=frame.captured_at,
                    roi=rect,
                    uid=self.locked_uid,
                    raw_text=raw_text,
                    confidence=self.locked_confidence,
                    locked=True,
                    switched=False,
                    diagnostic="uid switch candidate below confidence threshold; retaining lock",
                )

        required_frames = self.switch_confirm_frames if is_switching else self.confirm_frames
        if parsed == self._pending_uid:
            self._pending_count += 1
        else:
            self._pending_uid = parsed
            self._pending_count = 1

        if self._pending_count >= required_frames:
            self.locked_uid = parsed
            self.locked_confidence = score
            self._known_uids.add(parsed)
            self._rescan_armed = False
            self._allow_prefix_switch = False
            if uid_digest is None and frame.payload is not None and frame.pixel_format == "BGRA32":
                uid_digest = hashlib.blake2s(_bgr(frame, rect).tobytes(), digest_size=12).digest()
            self._last_uid_digest = uid_digest
            self._pending_uid = None
            self._pending_count = 0
            return UidObservation(
                frame_id=frame.frame_id,
                captured_at=frame.captured_at,
                roi=rect,
                uid=self.locked_uid,
                raw_text=raw_text,
                confidence=score,
                locked=True,
                switched=True,
                diagnostic="uid locked",
            )
        return UidObservation(
            frame_id=frame.frame_id,
            captured_at=frame.captured_at,
            roi=rect,
            uid=self.locked_uid,
            raw_text=raw_text,
            confidence=self.locked_confidence if self.locked_uid is not None else score,
            locked=self.locked_uid is not None,
            switched=False,
            diagnostic=f"uid candidate confirming ({self._pending_count}/{required_frames})",
        )

    def observe_center_player_name(
        self,
        frame: CaptureFrame,
        *,
        foreign_names: Iterable[str] = (),
        catalog_resolver: _IdentityResolver | None = None,
        min_confidence: float = 0.90,
        confirm_frames: int = 2,
    ) -> str | None:
        """Fail-closed placeholder for center avatar nameplate reading.

        Floating center-screen text in gameplay frequently contains nearby NPC
        names, interaction prompts, or short UI labels (e.g. ``"Lam"``) that do
        not identify the local player's account.  Until an unambiguous profile
        identity anchor is verified, this method strictly fails closed and
        returns ``None`` so bogus OCR words never overwrite user profiles.
        """
        del frame, foreign_names, catalog_resolver, min_confidence, confirm_frames
        self._name_pending = None
        self._name_pending_count = 0
        return None


class NameAnchorOwnershipResolver:
    """Resolve result ownership from an explicit actor/name anchor ROI.

    The resolver is deliberately opt-in.  A result banner by itself does not
    establish that it belongs to the local player: the configured anchor must
    contain an exact OCR match for ``local_player_name`` (``LongLeo`` in the
    owner setup), while a friend name such as ``Cloud`` excludes the result.
    Missing/ambiguous anchor evidence remains ``unknown`` and therefore cannot
    be persisted as a catch.
    """

    def __init__(
        self,
        ocr: OcrProvider,
        anchor_roi: RegionOfInterest,
        *,
        local_player_name: str = "LongLeo",
        foreign_player_names: Iterable[str] = ("Cloud",),
    ) -> None:
        local = normalize_ocr_text(local_player_name)
        foreign = tuple(normalize_ocr_text(value) for value in foreign_player_names if normalize_ocr_text(value))
        if not local:
            raise ValueError("local_player_name must not be empty")
        if local in foreign:
            raise ValueError("local_player_name must not be a foreign player name")
        self.ocr = ocr
        self.anchor_roi = anchor_roi
        self.local_player_name = local
        self.foreign_player_names = foreign
        self._empty_anchor = None

    def _has_name_strokes(self, crop):
        b, g, r = crop.transpose(2, 0, 1)
        ink = (r >= 219) & (g >= 208) & (b >= 118) & (r >= b.astype("int16") - 15)
        gap = max(1, round(crop.shape[1]/110))
        # A single bright patch on a moving character can occupy as much
        # space as the nameplate, but lacks repeated letter boundaries.
        changes = (ink[:, :-gap] ^ ink[:, gap:]).sum(axis=1)
        letters = min(7, len(self.local_player_name))
        return (ink.mean() >= .01 and ink.any(axis=0).mean() >= .15
                and (changes >= min(crop.shape[1]//4, 2*letters)).mean() >= .09)

    def _line_rect(self, frame, rect):
        """Follow a single cream nameplate that still intersects the avatar anchor."""
        import numpy as np
        x, y, w, h = rect
        # Search only above/below the center avatar nameplate lane (covers
        # chopping/farming camera pitch down to y~493 on 2560x1600 while
        # rejecting distant lines like y=476), never touching HUD or chat.
        top = max(0, y - round(1.5 * h))
        strip = (x, top, w, min(frame.height, y + 2 * h) - top)
        b, g, r = _bgr(frame, strip).transpose(2, 0, 1)
        ink = (r >= 219) & (g >= 208) & (b >= 118) & (r.astype(np.int16) - b >= 25)
        gap = max(1, round(w/110))
        strokes = (ink[:, :-gap] ^ ink[:, gap:]).sum(axis=1)
        active = np.flatnonzero(strokes >= min(w//4, 2*min(7, len(self.local_player_name))))
        bands = np.split(active, np.where(np.diff(active) > max(2, round(h*.07)))[0]+1)
        lines = [band for band in bands if h*.10 <= len(band) <= h*.35
                 and band[-1]-band[0] < h*.46 and ink[band, w//3:2*w//3].any()]
        if len(lines) > 1:
            return None
        if not lines:
            return rect
        # A camera pan can clip the first or last letters (frame 482).
        # Extend only a line touching an edge and crossing the middle third.
        # Multiple runs of words, an unbounded span or excessive displacement
        # cannot identify this player's plate. OCR still needs the full name.
        band = lines[0]
        edge = max(1, round(w*.05))
        if ink[band, :edge].any() or ink[band, -edge:].any():
            left = max(0, x-w//2)
            right = min(frame.width, x+w+w//2)
            strip = left, top+int(band[0]), right-left, int(band[-1]-band[0]+1)
            b, g, r = _bgr(frame, strip).transpose(2, 0, 1)
            wide = (r >= 219) & (g >= 208) & (b >= 118) & (r.astype(np.int16)-b >= 25)
            cols = np.flatnonzero(wide.any(axis=0))
            if (not len(cols) or cols[0] == 0 or cols[-1] == right-left-1
                    or cols[-1]-cols[0] >= w-2*edge or (np.diff(cols) > .07*w).any()):
                return None
            adjusted = left + int((cols[0]+cols[-1])//2) - w//2
            if abs(adjusted-x) > .4*w or adjusted < 0 or adjusted+w > frame.width:
                return None
            x = adjusted
        center = top + int((lines[0][0]+lines[0][-1])//2)
        if abs(center - (y+h//2)) <= h*.18:
            return x, y, w, h
        return x, max(0, min(frame.height-h, center-h//2)), w, h

    def _locate(self, frame, panel_roi):
        rect = self.anchor_roi.for_frame(frame)
        if (self.anchor_roi is _RIBBON_ROIS["reward_actor"] and isinstance(self.ocr, OnnxOcrProvider)
                and frame.pixel_format == "BGRA32" and frame.payload is not None):
            # Empty sky/hat pixels caused four detection passes per reward
            # frame on 21/12. This is only a rejection gate on the calibrated
            # nameplate. Positive ownership still needs unambiguous exact OCR.
            rect = self._line_rect(frame, rect)
            if rect is None:
                return None, "ambiguous nameplate rows"
            crop = _bgr(frame, rect)
            key = rect, panel_roi, hashlib.blake2s(crop.tobytes(), digest_size=12).digest()
            now = time.monotonic()
            if self._empty_anchor and self._empty_anchor[0] == key and now < self._empty_anchor[1]:
                return None, "ownership anchor unchanged without name strokes"
            self._empty_anchor = None
            if not self._has_name_strokes(crop):
                self._empty_anchor = key, now + .375
                return None, "ownership anchor missing name strokes"
        return rect, None

    def empty_reason(self, frame, panel_roi):
        return self._locate(frame, panel_roi)[1]

    def __call__(self, frame: CaptureFrame, _panel_roi: tuple[int, int, int, int]):
        rect, reason = self._locate(frame, _panel_roi)
        if reason:
            return PanelOwnership.UNKNOWN, reason
        vision = VisionResult(ui_visible=True, confidence=1.0, regions={"ownership_anchor": rect})
        try:
            result = self.ocr.read(frame, vision)
        except Exception as exc:
            return PanelOwnership.UNKNOWN, f"ownership anchor OCR unavailable: {exc}"
        score = result.field_confidence.get("ownership_anchor", result.confidence)
        if not 0.80 <= score <= 1:
            return PanelOwnership.UNKNOWN, "ownership anchor below 80% confidence"
        observed = result.get("ownership_anchor")
        normalized = normalize_ocr_text(observed)
        if any(normalize_ocr_text(line) != normalized or not .8 <= confidence <= 1
               for line, confidence in result.lines.get("ownership_anchor", ())):
            return PanelOwnership.UNKNOWN, "ambiguous ownership anchor lines"
        if not normalized:
            return PanelOwnership.UNKNOWN, (
                f"ownership anchor missing; expected local name {self.local_player_name!r}"
            )
        # Match the complete normalized OCR label only.  Substrings and
        # multi-name OCR are unsafe: a friend named Cloudy must not be treated
        # as Cloud, and a gameplay word containing LongLeo must not establish
        # local ownership.
        local_match = normalized == self.local_player_name
        foreign_matches = tuple(name for name in self.foreign_player_names if normalized == name)
        evidence = f"ownership-anchor roi={rect} ocr={observed!r} score={score:.4f}"
        if local_match and not foreign_matches:
            return PanelOwnership.LOCAL_PLAYER, f"{evidence}; local-name={self.local_player_name}"
        if foreign_matches and not local_match:
            return PanelOwnership.FOREIGN_PLAYER, f"{evidence}; foreign-name={foreign_matches[0]}"
        if local_match and foreign_matches:
            return PanelOwnership.UNKNOWN, f"{evidence}; ambiguous local/foreign names"
        return PanelOwnership.UNKNOWN, f"{evidence}; no configured actor-name match"


def _average_color(frame: CaptureFrame, roi: tuple[int, int, int, int]) -> str | None:
    """Return a truthful coarse color sample for provenance, never identity."""
    if frame.payload is None or frame.pixel_format != "BGRA32":
        return None
    b, g, r = (int(value) for value in _bgr(frame, roi).mean(axis=(0, 1)))
    return f"#{r:02x}{g:02x}{b:02x}"


@dataclass(frozen=True, slots=True)
class BannerCandidate:
    """Catalog evidence from one banner, before any ownership decision."""

    frame_id: str
    captured_at: datetime
    anchor: str
    roi: tuple[int, int, int, int]
    name_roi: tuple[int, int, int, int]
    canonical_id: str
    label: str
    confidence: float


@dataclass(frozen=True, slots=True)
class DeferredBannerCrop:
    """Bounded in-memory cropped banner ROI retained for post-backlog multi-variant re-OCR.

    Stores ONLY the small banner row crop (BGRA32, ~200 KB) — never full
    screenshots, never persisted to disk, and zero UID/personal path data.
    """

    frame_id: str
    captured_at: datetime
    captured_monotonic: float
    enqueued_at: float
    anchor_name: str
    source_roi: tuple[int, int, int, int]
    frame_size: tuple[int, int]
    viewport: tuple[int, int, int, int]
    name_roi_rel: tuple[int, int, int, int]
    crop_frame: CaptureFrame
    slot_epoch: int | None = None
    live_icon_vec: Any = None
    reason: str = "backlog_pressure"
    uncertain_queue_id: int | None = None


class DeferredBannerRetryQueue:
    """Bounded in-memory ring buffer (entry cap + byte cap + TTL) for deferred banner OCR."""

    def __init__(
        self,
        *,
        max_entries: int = 64,
        ttl_seconds: float = 8.0,
        max_bytes: int = 3 * 1024 * 1024,
    ) -> None:
        self.max_entries = max(1, int(max_entries))
        self.ttl_seconds = max(0.5, float(ttl_seconds))
        self.max_bytes = max(0, int(max_bytes))
        self._items: deque[DeferredBannerCrop] = deque()
        self._total_bytes: int = 0
        self.evicted_capacity: int = 0
        self.evicted_expired: int = 0
        self.skipped_already_accepted: int = 0

    @staticmethod
    def _entry_bytes(entry: DeferredBannerCrop) -> int:
        payload = getattr(getattr(entry, "crop_frame", None), "payload", None)
        return len(payload) if payload is not None else 0

    @property
    def total_bytes(self) -> int:
        """Exact current payload bytes held in the bounded banner-crop buffer."""
        return self._total_bytes

    def __len__(self) -> int:
        return len(self._items)

    def clear(self) -> None:
        self._items.clear()
        self._total_bytes = 0

    def evict_expired(self, now: float) -> list[DeferredBannerCrop]:
        expired: list[DeferredBannerCrop] = []
        kept: deque[DeferredBannerCrop] = deque()
        kept_bytes = 0
        for item in self._items:
            if (float(now) - float(item.enqueued_at)) > self.ttl_seconds:
                expired.append(item)
                self.evicted_expired += 1
            else:
                kept.append(item)
                kept_bytes += self._entry_bytes(item)
        self._items = kept
        self._total_bytes = kept_bytes
        return expired

    def enqueue(self, entry: DeferredBannerCrop, now: float) -> None:
        self.evict_expired(now)
        # Replace older pending entry for the exact same (anchor, slot_epoch)
        # so rapid backlog frames keep only the sharpest newest crop per slot.
        if entry.slot_epoch is not None:
            for idx, existing in enumerate(self._items):
                if existing.anchor_name == entry.anchor_name and existing.slot_epoch == entry.slot_epoch:
                    self._total_bytes = max(0, self._total_bytes - self._entry_bytes(existing))
                    del self._items[idx]
                    break
        entry_bytes = self._entry_bytes(entry)
        while self._items and (
            len(self._items) >= self.max_entries
            or (self.max_bytes > 0 and (self._total_bytes + entry_bytes) > self.max_bytes)
        ):
            dropped = self._items.popleft()
            self._total_bytes = max(0, self._total_bytes - self._entry_bytes(dropped))
            self.evicted_capacity += 1
        self._items.append(entry)
        self._total_bytes += entry_bytes

    def attach_uncertain_queue_id(self, frame_id: str, queue_id: int | None) -> bool:
        if queue_id is None:
            return False
        for idx in range(len(self._items) - 1, -1, -1):
            item = self._items[idx]
            if item.frame_id == frame_id and item.uncertain_queue_id is None:
                self._items[idx] = replace(item, uncertain_queue_id=int(queue_id))
                return True
        return False

    def pop_ready(
        self,
        now: float,
        *,
        is_already_accepted: Callable[[DeferredBannerCrop], bool] | None = None,
    ) -> DeferredBannerCrop | None:
        self.evict_expired(now)
        while self._items:
            item = self._items.popleft()
            self._total_bytes = max(0, self._total_bytes - self._entry_bytes(item))
            if is_already_accepted is not None and is_already_accepted(item):
                self.skipped_already_accepted += 1
                continue
            return item
        return None


def _crop_capture_frame(frame: CaptureFrame, rect: tuple[int, int, int, int]) -> CaptureFrame | None:
    """Slice a compact BGRA32 ROI crop from ``frame`` into a lightweight ``CaptureFrame``."""
    if frame.payload is None or frame.pixel_format != "BGRA32":
        return None
    x, y, w, h = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    if w < 8 or h < 8 or x < 0 or y < 0 or x + w > frame.width or y + h > frame.height:
        return None
    try:
        import numpy as np

        stride = int(frame.stride or (frame.width * 4))
        buf = np.frombuffer(frame.payload, dtype=np.uint8)
        if buf.size < (y + h - 1) * stride + (x + w) * 4:
            return None
        rows = np.lib.stride_tricks.as_strided(
            buf[y * stride + x * 4:],
            shape=(h, w * 4),
            strides=(stride, 1),
        )
        crop_bytes = np.ascontiguousarray(rows).tobytes()
        return CaptureFrame(
            frame_id=frame.frame_id,
            captured_at=frame.captured_at,
            width=w,
            height=h,
            payload=crop_bytes,
            pixel_format="BGRA32",
            stride=w * 4,
            scene_rect=(0, 0, w, h),
            captured_monotonic=frame.captured_monotonic,
            horizontal_scale=getattr(frame, "horizontal_scale", 1.0),
        )
    except Exception:
        return None


class LiveCatchPanelAdapter:
    """Wire a live BGRA window capture to the catch-panel recognizer contract."""

    def __init__(
        self,
        capture: CaptureProvider,
        panel_roi: RegionOfInterest | Iterable[RegionOfInterest],
        *,
        ocr: OcrProvider | None = None,
        icon: IconProvider | None = None,
        icon_matcher: CatalogIconMatcher | None = None,
        field_rois: Mapping[str, RegionOfInterest] | None = None,
        identity_resolver: _IdentityResolver | None = None,
        activity_identity_resolver: _IdentityResolver | None = None,
        activity_action_roi: RegionOfInterest | None = None,
        ownership: PanelOwnership | str = PanelOwnership.UNKNOWN,
        ownership_evidence: str | None = None,
        local_name: str | None = None,
        foreign_names: tuple[str, ...] = (),
        ownership_resolver: Callable[[CaptureFrame, tuple[int, int, int, int]], tuple[PanelOwnership | str, str | None] | PanelOwnership | str] | None = None,
        overlay_sampling: bool = False,
        on_banner_candidate: Callable[[BannerCandidate], None] | None = None,
    ) -> None:
        self.capture = capture
        if isinstance(panel_roi, RegionOfInterest):
            panel_rois = (panel_roi,)
        else:
            panel_rois = tuple(panel_roi)
            if not panel_rois:
                raise ValueError("at least one catch result ROI is required")
            if not all(isinstance(roi, RegionOfInterest) for roi in panel_rois):
                raise TypeError("panel_roi must contain RegionOfInterest values")
        self.panel_rois = panel_rois
        # Backward-compatible access for diagnostics and existing callers.
        self.panel_roi = panel_rois[0]
        self.ocr = ocr if ocr is not None else catch_panel_ocr_provider()
        self.icon = icon or UnavailableIconProvider()
        self.icon_matcher = icon_matcher
        self.field_rois = dict(field_rois or {})
        self.identity_resolver = identity_resolver
        self.activity_identity_resolver = activity_identity_resolver
        self.activity_action_roi = activity_action_roi
        self.ownership = _panel_ownership(ownership, ownership_evidence)
        self.ownership_evidence = ownership_evidence
        self.ownership_resolver = ownership_resolver
        self.overlay_sampling = overlay_sampling
        self.on_banner_candidate = on_banner_candidate
        self.local_name = normalize_ocr_text(local_name)
        self.foreign_names = {normalize_ocr_text(name) for name in foreign_names}
        self._primary_actor = (
            NameAnchorOwnershipResolver(self.ocr, _RIBBON_ROIS["reward_actor"],
                                        local_player_name=self.local_name, foreign_player_names=foreign_names)
            if self.local_name and self.local_name not in self.foreign_names else None
        )
        self.appearance = PanelAppearanceDetector()
        self._last_metric_diagnostic: str | None = None
        self._stamina_baseline: tuple[str, float, tuple[int, int, int, int], int] | None = None
        self._result_lane: tuple[CaptureFrame, bool] | None = None
        self._local_ribbons = {}
        self._foreign_ribbons: dict[str, tuple[str, float | None, int]] = {}
        self._prev_local_ribbons: dict[str, str] = {}
        self._frame_primary_actor_cache: tuple[str, tuple[PanelOwnership, str | None]] | None = None
        self._frame_stationary_slots: dict[str, str] = {}
        self._slot_ink_telemetry: dict[str, dict[str, object]] = {}
        self._slot_epochs: dict[str, int] = {}
        self._slot_shifted_from_saturated: dict[str, int] = {}
        self._slot_icon_sigs: dict[str, tuple[str, object, float | None]] = {}
        self._prev_slot_icon_sigs: dict[str, tuple[str, object, float | None]] = {}
        self._slot_ocr_cache: dict[str, tuple[tuple[int, int, int, int], float | None, object, str]] = {}
        self._foreign_confirm_counts: dict[str, tuple[str, int]] = {}
        self._diag_ribbon_score_hits = 0
        self._diag_looks_like_panel_drops = 0
        self._diag_slot_cache_skips = 0
        self._diag_settle_waits = 0
        self._diag_icon_vetoes = 0
        self._diag_icon_rescues = 0
        self._diag_icon_backups = 0
        self._diag_deferred_enqueued = 0
        self._diag_deferred_promotions = 0
        self._diag_backlog_pressure_hits = 0
        self._diag_batch_frames_decimated = 0
        self._diag_visual_slot_shifts = 0
        self._diag_owner_reject_reasons: dict[str, int] = {}
        self._diag_silent_ribbon_drop_reasons: dict[str, int] = {}
        self._diag_silent_drop_last_log: float = 0.0
        self._slot_slide_defer_counts: dict[str, int] = {}
        self._recent_excluded_plant_drops: dict[str, tuple[str, float | None]] = {}
        self._last_frame_dims: tuple[int, int, tuple[int, int, int, int] | None] | None = None
        self._icon_pool_registered = False
        self._staged_deferred_crops: list[DeferredBannerCrop] = []

    @property
    def diagnostics(self) -> dict[str, object]:
        """Lightweight redacted pre-OCR drop and ownership-rejection telemetry."""
        return {
            "ribbon_score_hits": self._diag_ribbon_score_hits,
            "looks_like_panel_drops": self._diag_looks_like_panel_drops,
            "slot_cache_skips": self._diag_slot_cache_skips,
            "settle_waits": self._diag_settle_waits,
            "icon_vetoes": self._diag_icon_vetoes,
            "icon_rescues": self._diag_icon_rescues,
            "icon_backups": self._diag_icon_backups,
            "deferred_enqueued": self._diag_deferred_enqueued,
            "deferred_promotions": self._diag_deferred_promotions,
            "backlog_pressure_hits": self._diag_backlog_pressure_hits,
            "batch_frames_decimated": self._diag_batch_frames_decimated,
            "visual_slot_shifts": self._diag_visual_slot_shifts,
            "owner_reject_reasons": dict(self._diag_owner_reject_reasons),
            "silent_ribbon_drop_reasons": dict(self._diag_silent_ribbon_drop_reasons),
        }

    @staticmethod
    def _sanitize_ocr_snippet(text: str | None, *, max_chars: int = 24) -> str:
        """Return a short, digit-stripped, redacted OCR snippet safe for diagnostic logs."""
        if not isinstance(text, str) or not text.strip():
            return ""
        cleaned = re.sub(r"\d+", "#", text)
        cleaned = " ".join(cleaned.split())
        try:
            from .error_log import redact_log_text
            cleaned = redact_log_text(cleaned)
        except Exception:
            pass
        if len(cleaned) > max_chars:
            cleaned = cleaned[:max_chars - 1].rstrip() + "…"
        return cleaned

    def _record_silent_ribbon_drop(
        self,
        reason: str,
        *,
        frame_id: str,
        roi_name: str,
        now_mono: float | None = None,
        ocr_snippet: str | None = None,
    ) -> None:
        key = str(reason or "other")
        self._diag_silent_ribbon_drop_reasons[key] = self._diag_silent_ribbon_drop_reasons.get(key, 0) + 1
        snippet = self._sanitize_ocr_snippet(ocr_snippet)
        _LOG.debug(
            "banner_silent_ribbon_drop reason=%s frame=%s roi=%s snippet=%r",
            key, frame_id, roi_name, snippet,
        )
        now = float(now_mono) if now_mono is not None else time.monotonic()
        if (now - self._diag_silent_drop_last_log) >= 5.0 or self._diag_silent_drop_last_log <= 0.0:
            self._diag_silent_drop_last_log = now
            _LOG.info(
                "banner_silent_ribbon_drop reason=%s frame=%s roi=%s snippet=%r totals=%s",
                key, frame_id, roi_name, snippet, dict(self._diag_silent_ribbon_drop_reasons),
            )

    def drain_deferred_crops(self) -> tuple[DeferredBannerCrop, ...]:
        """Pop staged compact banner crops captured under backlog/uncertain OCR."""
        if not self._staged_deferred_crops:
            return ()
        drained = tuple(self._staged_deferred_crops)
        self._staged_deferred_crops.clear()
        return drained

    def _ensure_icon_only_pool(self) -> None:
        if self._icon_pool_registered or self.icon_matcher is None:
            return
        pool: dict[str, str] = {}
        for res_fn in (self.identity_resolver, self.activity_identity_resolver):
            owner_obj = getattr(res_fn, "__self__", None)
            names_fn = getattr(owner_obj, "banner_catalog_names", None) if owner_obj is not None else None
            if callable(names_fn):
                try:
                    for cid, cname in names_fn().items():
                        pool.setdefault(cid, cname)
                except Exception:
                    pass
        if pool:
            self.icon_matcher.register_catalog_pool(pool)
        self._icon_pool_registered = True

    def _record_owner_reject(self, ownership: PanelOwnership, evidence: str | None) -> None:
        ev = (evidence or "").casefold()
        if ownership == PanelOwnership.FOREIGN_PLAYER:
            if "sticky foreign" in ev:
                tag = "foreign_sticky"
            elif "sub-line" in ev:
                tag = "foreign_subline"
            elif "non-local actor" in ev:
                tag = "foreign_line2"
            else:
                tag = "foreign_anchor"
        else:
            if "ambiguous actor" in ev:
                tag = "unknown_ambiguous_actor"
            elif "secondary row" in ev:
                tag = "unknown_secondary"
            elif "missing name strokes" in ev or "without name strokes" in ev or "no configured actor" in ev or "below 80%" in ev:
                tag = "unknown_anchor"
            elif "guest" in ev:
                tag = "unknown_guest_layout"
            elif "confidence" in ev:
                tag = "unknown_low_conf"
            else:
                tag = "unknown_other"
        self._diag_owner_reject_reasons[tag] = self._diag_owner_reject_reasons.get(tag, 0) + 1

    def set_local_player_name(self, local_name: str | None) -> None:
        """Dynamically bind the active local player name (e.g. from UID profile mapping)."""
        normalized = normalize_ocr_text(local_name)
        if not normalized or normalized in self.foreign_names:
            return
        if normalized == self.local_name:
            return
        self.local_name = normalized
        self._primary_actor = NameAnchorOwnershipResolver(
            self.ocr,
            _RIBBON_ROIS["reward_actor"],
            local_player_name=local_name.strip(),
            foreign_player_names=tuple(self.foreign_names),
        )
        if isinstance(self.ownership_resolver, NameAnchorOwnershipResolver):
            self.ownership_resolver = NameAnchorOwnershipResolver(
                self.ownership_resolver.ocr,
                self.ownership_resolver.anchor_roi,
                local_player_name=local_name.strip(),
                foreign_player_names=self.ownership_resolver.foreign_player_names,
            )
        self._frame_primary_actor_cache = None

    def reset_capture_evidence(self) -> None:
        self.appearance._last_digests.clear()
        if self._primary_actor:
            self._primary_actor._empty_anchor = None
        self._stamina_baseline = None
        self._result_lane = None
        self._local_ribbons.clear()
        self._foreign_ribbons.clear()
        self._prev_local_ribbons.clear()
        self._frame_primary_actor_cache = None
        self._frame_stationary_slots.clear()
        self._slot_ink_telemetry.clear()
        self._slot_epochs.clear()
        self._slot_shifted_from_saturated.clear()
        self._slot_icon_sigs.clear()
        self._prev_slot_icon_sigs.clear()
        self._slot_ocr_cache.clear()
        self._foreign_confirm_counts.clear()
        self._slot_slide_defer_counts.clear()
        self._recent_excluded_plant_drops.clear()
        self._staged_deferred_crops.clear()

    def _ribbon_actor_labels(
        self,
        panel_lines: Iterable[tuple[str, float]],
        identity_resolver: _IdentityResolver | None,
    ) -> tuple[tuple[str, float], ...]:
        """Return non-catalog labels that occupy a result-ribbon name crop.

        Keep ambiguous and low-confidence secondary lines as vetoes. A row
        cannot inherit ownership from another row in the same capture.
        """
        actors: list[tuple[str, float]] = []
        for label, score in panel_lines:
            normalized = normalize_ocr_text(label)
            if not normalized:
                actors.append(("", 0.0))
                continue
            if (_EXPLICIT_QUANTITY_SUFFIX.fullmatch(label)
                    or _QUANTITY_FRAGMENT_RE.fullmatch(label.strip())
                    or activity_action(label)):
                continue
            try:
                is_catalog_entity = bool(identity_resolver and identity_resolver(label))
            except Exception:
                is_catalog_entity = False
            if is_catalog_entity:
                continue
            actors.append((normalized, score))
        return tuple(actors)

    def _actor_lines(self, result, lines, item, resolve):
        """Exclude alternative readings of the *same* item, never a second label.

        The exact catalog resolver must already have selected a unique item.
        A split variant must reconstruct that full label. A single variant
        may differ by one OCR character in a multi-word item.
        Neither rule supplies identity, quantity or local-player evidence.
        """
        groups = result.line_groups.get("catch_name", ()) if result else ()
        if not item or not resolve or len(groups) < 2 or not resolve(item):
            return lines

        def fold(text):
            text = normalize_ocr_text(text).replace("đ", "d")
            return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))

        name = fold(item)
        remaining = []
        for group in groups:
            parts = tuple((_ribbon_name(s) or s, score) for s, score in group)
            # Preserve every line co-observed with a full item, and any
            # explicit actor label, even when it resembles an item fragment.
            if any(resolve(s) or normalize_ocr_text(s) == self.local_name
                   or normalize_ocr_text(s) in self.foreign_names for s, _ in parts):
                remaining.extend(parts)
                continue
            variant = " ".join(fold(s) for s, _ in parts)
            if variant == name:
                continue
            # Also exclude a split-box reading of the exact same multi-word
            # item when one OCR character was dropped/substituted (e.g.
            # ("Cá Mng", "Süa") vs "Cá Mäng Süa"). A second-line guest actor
            # always changes word count or length by >1 and stays preserved.
            if 1 <= len(parts) <= 3 and " " in name and len(name) >= 7 and name.count(" ") == variant.count(" "):
                short, long = sorted((name, variant), key=len)
                if len(short) == len(long) and sum(a != b for a, b in zip(short, long)) == 1:
                    continue
                if len(long) == len(short) + 1 and any(
                    long[:i] + long[i+1:] == short for i in range(len(long))
                ):
                    continue
            remaining.extend(parts)
        return tuple(remaining)

    def _cached_primary_actor(self, frame: CaptureFrame, rect: tuple[int, int, int, int]) -> tuple[PanelOwnership, str | None]:
        cached = self._frame_primary_actor_cache
        if cached is not None and cached[0] is frame:
            return cached[1]
        result = self._primary_actor(frame, rect)
        self._frame_primary_actor_cache = (frame, result)
        return result

    def _result_owner(
        self, frame: CaptureFrame, rect: tuple[int, int, int, int], roi_name: str,
        actor_labels: tuple[tuple[str, float], ...], *, ribbon: bool, action: str | None,
        gather_row: bool = False, catalog_row: bool = False,
        guest_layout: bool = False, upper_half_guest_layout: bool = False,
        subline_guest_layout: bool = False, ocr_confidence: float = 0.0,
        gameplay_hud_verified: bool | None = None,
        vowel_repaired: bool = False,
        icon_verified: bool = False,
        has_line2_actor: bool = False,
        backlog_pressure: bool = False,
        allow_menu_ribbons: bool = False,
    ) -> tuple[PanelOwnership, str | None]:
        """An explicit veto wins over every positive signal, including a local row label."""
        owner, evidence = self.ownership, self.ownership_evidence
        if owner == PanelOwnership.FOREIGN_PLAYER:
            return owner, evidence
        secondary = roi_name.startswith("activity_banner_row_") and roi_name != "activity_banner_row_1"
        if gameplay_hud_verified is not None:
            gameplay_hud = bool(ribbon and not action and gameplay_hud_verified)
        else:
            gameplay_hud = bool(
                ribbon and not action
                and (_main_hud_present(frame)
                     or GameplaySurfaceGate._precision_farming_landmarks(frame))
            )
        min_single_line_conf = 0.72 if (not vowel_repaired or icon_verified) else 0.85
        single_line_local_eligible = bool(
            ribbon and not action
            and not guest_layout and not upper_half_guest_layout and not subline_guest_layout
            and not has_line2_actor
            and (gather_row or catalog_row)
            and ocr_confidence >= min_single_line_conf
            and (gameplay_hud or allow_menu_ribbons)
        )
        resolver = self.ownership_resolver
        if resolver is not None:
            try:
                resolved = resolver(frame, rect)
                owner, evidence = resolved if isinstance(resolved, tuple) else (resolved, None)
                owner = _panel_ownership(owner, evidence)
            except Exception as exc:
                return PanelOwnership.UNKNOWN, f"ownership resolver failed: {exc}"
            if owner != PanelOwnership.LOCAL_PLAYER:
                return owner, evidence
        if (secondary and not (gather_row or single_line_local_eligible) and not actor_labels
                and (resolver is None or isinstance(resolver, NameAnchorOwnershipResolver))):
            return PanelOwnership.UNKNOWN, "fixed actor anchor cannot identify a secondary row"

        # On bright snow/specular gameplay backgrounds, PP-OCRv5 can emit a
        # sub-0.80 noise fragment inside a strictly 1-line centered local ribbon
        # even when there is zero Line-2 / subline / upper-half guest geometry
        # and the real circular catalog icon matches the item. Filter ONLY those
        # sub-0.80 background speckles when icon_verified holds; ANY real guest
        # layout, ANY >=0.80 actor label, or ANY configured foreign name still
        # rejects fail-closed.
        effective_actor_labels = actor_labels
        if (
            actor_labels
            and ribbon
            and not action
            and icon_verified
            and not has_line2_actor
            and not subline_guest_layout
            and not upper_half_guest_layout
            and not any(name in self.foreign_names for name, _ in actor_labels)
            and all(score < 0.80 for _, score in actor_labels)
        ):
            effective_actor_labels = ()

        if effective_actor_labels:
            actors = {name for name, _ in effective_actor_labels}
            if len(actors) != 1 or any(not name or not .8 <= score <= 1 for name, score in effective_actor_labels):
                return PanelOwnership.UNKNOWN, f"ambiguous actor OCR in result ROI {rect}"
            actor = next(iter(actors))
            if actor in self.foreign_names or (self.local_name and actor != self.local_name):
                return PanelOwnership.FOREIGN_PLAYER, f"non-local actor {actor!r} in result ROI {rect}"
            if actor == self.local_name and (ribbon or action):
                return PanelOwnership.LOCAL_PLAYER, f"exact local actor in result ROI {rect}"
        elif ribbon and not action and subline_guest_layout:
            # Layer A fail-closed veto: text-like Line-2 glyph strokes detected
            # directly below Line 1 in the un-thresholded RGB banner crop ->
            # strictly a 2-line guest banner (even when PP-OCRv5 misses short/dim
            # guest names like 3-letter names or fades). Never consult the center
            # avatar nameplate or solo fallback!
            return (
                PanelOwnership.FOREIGN_PLAYER,
                f"2-line guest sub-line strokes below Line 1 in result ROI {rect}",
            )
        elif ribbon and not action and upper_half_guest_layout:
            # Layer B fail-closed veto: Line 1 sits in the guest upper-half band
            # rather than vertically centered local 1-line geometry. Never admit
            # via center overhead nameplate or solo fallback!
            return (
                PanelOwnership.UNKNOWN,
                f"guest upper-half Line-1 banner layout without local evidence in ROI {rect}",
            )
        elif (ribbon and (not secondary or gather_row or single_line_local_eligible) and not action
              and self._primary_actor and owner == PanelOwnership.UNKNOWN and resolver is None):
            # Under backlog_pressure, a verified single-line local ribbon (zero
            # Line-2 actor, zero subline/upper-half/compact guest layout, verified
            # gameplay HUD) is already strictly local — skip center-screen
            # ownership_anchor ONNX OCR so bright flowers/scenery behind the
            # avatar never burn +1-2 wasted DBNet+Rec calls/frame.
            if (backlog_pressure or (allow_menu_ribbons and not gameplay_hud)) and single_line_local_eligible:
                kind = "gather" if gather_row else "fauna"
                ctx_label = "menu/reward screen" if (allow_menu_ribbons and not gameplay_hud) else "gameplay HUD"
                return (
                    PanelOwnership.LOCAL_PLAYER,
                    f"single-line local {kind} ribbon on {ctx_label} in ROI {rect}",
                )
            primary_owner, primary_evidence = self._cached_primary_actor(frame, rect)
            if primary_owner == PanelOwnership.UNKNOWN and single_line_local_eligible:
                # Solo islands / occluded avatars omit the overhead nameplate, and
                # nearby friends produce multi-line center nameplates. A 1-line
                # centered local ribbon (fish, insects, sea creatures, or gather;
                # full circular icon, zero Line 2 actor, not guest compact/upper-half
                # layout) on a verified live gameplay HUD frame is strictly local.
                kind = "gather" if gather_row else "fauna"
                return (
                    PanelOwnership.LOCAL_PLAYER,
                    f"single-line local {kind} ribbon on gameplay HUD in ROI {rect}",
                )
            return primary_owner, primary_evidence
        return owner, evidence

    def observe(self, frame: CaptureFrame | None = None) -> CatchPanelFrame:
        frame = frame if frame is not None else self.capture.capture()
        panel = self._observe_panel(frame)
        return self._pair_stamina(frame, panel)

    def observe_many(
        self,
        frame: CaptureFrame | None = None,
        *,
        stop_after_local: bool = False,
        gameplay_hud_verified: bool | None = None,
        backlog_pressure: bool = False,
        allow_menu_ribbons: bool = False,
    ) -> tuple[CatchPanelFrame, ...]:
        """Observe every visible result row in one frame.

        ``observe`` intentionally remains a single-panel compatibility API.
        The desktop pipeline uses this method because the game can render a
        vertical stack of reward ribbons.  Each row gets a stable logical
        frame id, allowing the ledger to accept two different rewards from
        one capture while still deduplicating the same row across replayed
        frames. Only single-result callers may opt into early termination.
        With no visible row, emit one presence observation for this capture.
        """

        frame = frame if frame is not None else self.capture.capture()
        rois: list[RegionOfInterest] = []
        for source in self.panel_rois:
            if source.name not in {"catch_result_lower_left", "catch_result_panel"}:
                rois.append(source)
                continue
            if _supports_reward_ribbon(frame):
                rows = _STACKED_BANNER_ROWS_16_10
                reference = (2560, 1600)
            else:
                rows = _STACKED_BANNER_ROWS_16_9
                reference = DEFAULT_REFERENCE_SIZE
            rois.extend(
                _anchored_roi(f"activity_banner_row_{index}", rect, reference, "center_left")
                for index, rect in enumerate(rows, 1)
            )

        if allow_menu_ribbons:
            # In menu/drawer/reward screens (Ba Lo, Gift Box, Mail, Star), only
            # inspect calibrated left reward ribbon rows (never top-right or dialogue).
            rois = [r for r in rois if r.name.startswith("activity_banner_row_")]
        observed: list[CatchPanelFrame] = []
        uncertain: list[CatchPanelFrame] = []
        prev_foreign_snapshot = dict(self._foreign_ribbons)
        prev_local_snapshot = dict(self._prev_local_ribbons)
        self._prev_slot_icon_sigs = dict(self._slot_icon_sigs)
        self._frame_stationary_slots.clear()
        self._frame_primary_actor_cache = None
        try:
            for roi in rois:
                panel = self._observe_panel(
                    frame,
                    panel_rois=(roi,),
                    gameplay_hud_verified=gameplay_hud_verified,
                    backlog_pressure=backlog_pressure,
                    allow_menu_ribbons=allow_menu_ribbons,
                )
                if panel.result_presence == "uncertain":
                    uncertain.append(panel)
                if panel.panel_visible:
                    # A panel frame id is a capture identity, not a physical
                    # banner identity.  Include the semantic row so two accepted
                    # banners from one frame are independent ledger candidates.
                    # OCR can lose or regain the quantity during one visible occurrence.
                    try:
                        identity = self._result_identity(panel.ocr_text) if panel.ocr_text else None
                    except Exception:
                        identity = None
                    key = identity if isinstance(identity, str) else normalize_ocr_text(panel.ocr_text)
                    # A catch result can be shown in the primary toast and the
                    # result panel. Both presentations settle the same occurrence.
                    # Distinct stacked rows retain separate occurrence keys.
                    anchor = "activity_banner_row_1" if roi.name == "catch_result_top_right" else roi.name
                    stable_banner = panel.banner_id or f"{anchor}:{key}"
                    panel = replace(panel, frame_id=f"{panel.frame_id}|{roi.name}", banner_id=stable_banner)
                    observed.append(panel)
                    if (
                        stop_after_local
                        and getattr(getattr(panel, "ownership", None), "value", getattr(panel, "ownership", None))
                        == "local_player"
                        and (panel.ownership_evidence or "").strip()
                    ):
                        break
        finally:
            self._frame_primary_actor_cache = None

        # Cross-slot sticky foreign continuity: if a proven guest banner shifts
        # between Slot 1 and Slot 2 (e.g. [Guest, Local] -> [Local, Guest] or
        # vice versa) while Line 2 fades out, preserve FOREIGN_PLAYER on the
        # destination slot without contaminating an already-local sibling slot.
        if observed and prev_foreign_snapshot:
            def _panel_item_key(row: CatchPanelFrame) -> str:
                try:
                    cid = self._result_identity(row.ocr_text) if row.ocr_text else None
                except Exception:
                    cid = None
                return cid if isinstance(cid, str) and cid else normalize_ocr_text(row.ocr_text)

            slot_foreign_keys = {
                row.anchor_name: _panel_item_key(row)
                for row in observed
                if row.anchor_name and row.anchor_name.startswith("activity_banner_row_")
                and row.ownership == PanelOwnership.FOREIGN_PLAYER
            }
            for prev_slot, (f_key, f_stamp, f_absent) in prev_foreign_snapshot.items():
                if not f_key or f_absent >= 2:
                    continue
                if (frame.captured_monotonic is not None and f_stamp is not None
                        and not (0.0 <= frame.captured_monotonic - f_stamp <= 5.0)):
                    continue
                if slot_foreign_keys.get(prev_slot) == f_key:
                    continue
                for idx, row in enumerate(observed):
                    dest_slot = row.anchor_name
                    if (not dest_slot or not dest_slot.startswith("activity_banner_row_")
                            or dest_slot == prev_slot or row.ownership == PanelOwnership.FOREIGN_PLAYER):
                        continue
                    if _panel_item_key(row) != f_key:
                        continue
                    if prev_local_snapshot.get(dest_slot) == f_key:
                        continue
                    observed[idx] = replace(
                        row,
                        ownership=PanelOwnership.FOREIGN_PLAYER,
                        ownership_evidence=(
                            f"sticky foreign ribbon continuity across slot shift "
                            f"({prev_slot} -> {dest_slot}) for {f_key}"
                        ),
                    )
                    self._foreign_ribbons[dest_slot] = (f_key, frame.captured_monotonic, 0)
                    if self._foreign_ribbons.get(prev_slot, (None,))[0] == f_key:
                        self._foreign_ribbons.pop(prev_slot, None)
                    self._local_ribbons.pop(dest_slot, None)
                    slot_foreign_keys[dest_slot] = f_key
                    break

        current_local_slots: dict[str, str] = {}
        for s_slot, s_key in self._frame_stationary_slots.items():
            if s_slot.startswith("activity_banner_row_") and s_key:
                current_local_slots[s_slot] = s_key
        for row in observed:
            if (row.anchor_name and row.anchor_name.startswith("activity_banner_row_")
                    and row.ownership == PanelOwnership.LOCAL_PLAYER):
                try:
                    cid = self._result_identity(row.ocr_text) if row.ocr_text else None
                except Exception:
                    cid = None
                rkey = cid if isinstance(cid, str) and cid else normalize_ocr_text(row.ocr_text)
                if rkey:
                    current_local_slots[row.anchor_name] = rkey
        self._prev_local_ribbons = current_local_slots
        stationary = dict(self._frame_stationary_slots)
        slot_epochs = dict(self._slot_epochs)
        saturated_shift_epochs = dict(self._slot_shifted_from_saturated)
        extra_ev: dict[str, object] = {}
        if stationary:
            extra_ev["stationary_slots"] = stationary
        if slot_epochs:
            extra_ev["slot_epochs"] = slot_epochs
        if saturated_shift_epochs:
            extra_ev["saturated_shift_epochs"] = saturated_shift_epochs
        if extra_ev:
            if observed:
                observed = [
                    replace(row, signal_evidence={**row.signal_evidence, **extra_ev})
                    for row in observed
                ]
            elif uncertain:
                uncertain[0] = replace(
                    uncertain[0],
                    signal_evidence={**uncertain[0].signal_evidence, **extra_ev},
                )
        # The HUD asks about this same immutable capture after banner replay.
        # Re-running observe() here would pair stamina twice and repeat models.
        self._result_lane = (frame, bool(observed) or any(
            anchor.startswith("activity_banner_row_") for p in uncertain for anchor in p.shaped_anchors
        ))
        if observed:
            # The calibrated HUD pair belongs to the capture. Bind it once,
            # to the first local row, even if a foreign player owns row one.
            for index, row in enumerate(observed):
                if row.ownership == PanelOwnership.LOCAL_PLAYER and (row.ownership_evidence or "").strip():
                    observed[index] = self._pair_stamina(frame, row)
                    break
            else:
                self._stamina_baseline = None
            return tuple(observed)
        if uncertain:
            panel = replace(uncertain[0],
                            shaped_rois=tuple(rect for row in uncertain for rect in row.shaped_rois),
                            shaped_anchors=tuple(name for row in uncertain for name in row.shaped_anchors))
        return (self._pair_stamina(frame, panel),)

    def _mark_slot_absent(self, slot_name: str, *, monotonic: float | None = None) -> None:
        """Record that a banner slot lost its foreground glyphs (arms re-entry pulse)."""
        if not slot_name.startswith("activity_banner_row_"):
            return
        state = self._slot_ink_telemetry.get(slot_name)
        if state is None:
            return
        if state.get("present"):
            state["present"] = False
            state["absent_frames"] = 1
            state["absent_since"] = monotonic
            state["absent_pulse"] = True
        else:
            state["absent_frames"] = int(state.get("absent_frames", 0)) + 1
            if state.get("absent_since") is None and monotonic is not None:
                state["absent_since"] = monotonic
            state["absent_pulse"] = True

    def _inspect_slot_ink_pulse(
        self,
        slot_name: str,
        ink,
        roi_rect: tuple[int, int, int, int],
        *,
        sliding_edge: bool,
        monotonic: float | None = None,
    ) -> tuple[bool, dict[str, object] | None]:
        """Track opaque foreground glyph mask metrics for saturated & rapid re-entry pulses.

        Stationary banners behind moving world scenery keep identical glyph ink
        extent, vertical centroid, and dilated pixel overlap (``pulse_armed=False``),
        and brief (<0.35s) snow-glare dropouts that return pixel-aligned at rest
        do not false-trigger.  Genuine slide-in / fade-reset / vertical scroll
        shifts / sustained absence re-entries arm a pulse so rapid 3x/4x/5x
        identical pickups emit exact ``+1`` even at 10 Hz (100ms) capture.
        """
        if not slot_name.startswith("activity_banner_row_") or ink is None:
            return False, None
        import numpy as np

        state = self._slot_ink_telemetry.get(slot_name)
        count = int(np.count_nonzero(ink))
        if count < 30:
            self._mark_slot_absent(slot_name, monotonic=monotonic)
            return True, None
        ys = np.flatnonzero(ink.any(axis=1))
        xs = np.flatnonzero(ink.any(axis=0))
        if not len(ys) or not len(xs):
            return False, None
        x_max = int(xs[-1])
        y_center = float(ys.mean())
        metrics: dict[str, object] = {
            "x_max": x_max,
            "y_center": y_center,
            "count": count,
            "mask": ink,
            "unstable": False,
        }
        if state is None:
            self._slot_ink_telemetry[slot_name] = {
                "present": True,
                "pulse_armed": False,
                "pulse_reasons": set(),
                "absent_pulse": False,
                "absent_frames": 0,
                "absent_since": None,
                "resting_x_max": x_max,
                "resting_y": y_center,
                "resting_ink": count,
                "resting_mask": ink,
                "last_epoch_at": None,
                "last_seen_y": y_center,
                "last_seen_count": count,
                "last_seen_mono": monotonic,
                "last_committed_cid": None,
            }
            return False, metrics
        pulse = bool(state.get("pulse_armed", False))
        reasons = state.setdefault("pulse_reasons", set())
        roi_w, roi_h = max(1, roi_rect[2]), max(1, roi_rect[3])
        rest_x = int(state.get("resting_x_max", x_max))
        rest_y = float(state.get("resting_y", y_center))
        rest_ink = max(1, int(state.get("resting_ink", count)))
        prev_y = float(state.get("last_seen_y", rest_y))
        prev_count = max(1, int(state.get("last_seen_count", rest_ink)))
        prev_mono = state.get("last_seen_mono")
        dt_prev = (
            (float(monotonic) - float(prev_mono))
            if (monotonic is not None and prev_mono is not None)
            else None
        )
        continuous_stream = (dt_prev is not None and 0.0 <= dt_prev <= 0.45)
        rest_mask = state.get("resting_mask")
        retained_ratio = 1.0
        if rest_mask is not None and getattr(rest_mask, "shape", None) == ink.shape:
            rest_mask_cnt = int(np.count_nonzero(rest_mask))
            if rest_mask_cnt >= 30:
                dil = ink.copy()
                dil[:, 1:] |= ink[:, :-1]
                dil[:, :-1] |= ink[:, 1:]
                dil[1:, :] |= dil[:-1, :]
                dil[:-1, :] |= dil[1:, :]
                retained_ratio = float(np.count_nonzero(rest_mask & dil)) / float(rest_mask_cnt)

        left_jump_thresh = max(10, round(0.025 * roi_w))
        vert_jump_thresh = max(5.0, 0.05 * roi_h)
        rightward_settle_only = (x_max > rest_x + 4) and (abs(y_center - rest_y) < 3.0)
        mid_scroll = abs(y_center - rest_y) >= vert_jump_thresh
        fade_dip = count <= int(0.65 * rest_ink)
        # Do not treat the initial rightward slide-in settling of a newly-opened
        # banner as a second arrival pulse (fixes live 22:12:04 / 22:12:10 double-count).
        # Settlement Gate: only hold genuinely mid-motion frames inside a
        # continuous live stream (active vertical scroll away from rest_y OR
        # in-place fade-out where horizontal extent stays near rest_x while ink
        # density collapses). A brand-new settled shorter banner (different
        # x_max or after a time gap) is NEVER falsely held.
        active_scroll = bool(
            continuous_stream
            and mid_scroll
            and abs(y_center - prev_y) >= max(4.0, vert_jump_thresh * 0.8)
        )
        in_place_fade = bool(
            continuous_stream
            and fade_dip
            and abs(x_max - rest_x) <= max(16, round(0.03 * roi_w))
            and count < int(0.75 * prev_count)
        )
        is_saturated_stack = (
            len(getattr(self, "_prev_local_ribbons", ())) >= 2
            or sum(1 for st in self._slot_ink_telemetry.values() if st.get("present")) >= 2
        )
        last_epoch_at = state.get("last_epoch_at")
        in_settle_window = bool(
            not is_saturated_stack
            and last_epoch_at is not None
            and monotonic is not None
            and 0.0 <= (float(monotonic) - float(last_epoch_at)) < 0.75
        )
        in_initial_settle = bool(
            in_settle_window
            and (rightward_settle_only or abs(y_center - rest_y) < 4.0)
        )
        has_absence_gap = not state.get("present", False) or bool(state.get("absent_pulse", False))
        if sliding_edge and not in_initial_settle:
            reasons.add("slide")
            pulse = True
        if mid_scroll and (is_saturated_stack or count >= int(0.85 * rest_ink)) and (
            active_scroll or not in_settle_window or has_absence_gap
        ):
            reasons.add("scroll")
            pulse = True
        if fade_dip and (not in_settle_window or has_absence_gap):
            reasons.add("fade")
            pulse = True
        if (x_max - rest_x) <= -left_jump_thresh and (not in_settle_window or has_absence_gap):
            reasons.add("left_jump")
            pulse = True
        if retained_ratio <= 0.58 and not rightward_settle_only and (not in_settle_window or has_absence_gap):
            reasons.add("drift")
            pulse = True
        if has_absence_gap:
            abs_frames = int(state.get("absent_frames", 0))
            abs_since = state.get("absent_since")
            abs_elapsed = (
                (float(monotonic) - float(abs_since))
                if (monotonic is not None and abs_since is not None)
                else None
            )
            brief_unchanged_flicker = bool(
                abs_elapsed is not None
                and 0.0 <= abs_elapsed < 0.50
                and retained_ratio >= 0.62
                and abs(y_center - rest_y) < 5.0
                and count >= int(0.65 * rest_ink)
            )
            # On a non-saturated single slot, a 1-frame fade-out dropout
            # (~100-200ms before banner disappearance) must NOT arm "absent"
            # into a phantom +1 epoch bump. Require sustained absence AND
            # recovered glyph ink density before treating it as a new arrival.
            genuine_single_absence = bool(
                is_saturated_stack
                or (
                    count >= int(0.72 * rest_ink)
                    and (
                        abs_frames >= 3
                        or (abs_elapsed is not None and abs_elapsed >= 0.38 and abs_frames >= 2)
                        or (abs_elapsed is None and abs_frames >= 2)
                    )
                )
            )
            if not brief_unchanged_flicker and genuine_single_absence:
                reasons.add("absent")
                pulse = True
        metrics["unstable"] = bool(active_scroll or in_place_fade)
        state["present"] = True
        state["absent_pulse"] = False
        state["absent_frames"] = 0
        state["absent_since"] = None
        # Keep a genuine shift pulse sticky across transient unknown-ownership
        # frames until _commit_slot_epoch consumes and clears it (fixes live
        # 02:07:12 3rd Mảnh Gỗ Vỡ dropped when frames 1277-1280 were unknown).
        sticky_pulse = bool(state.get("pulse_armed") or pulse)
        state["pulse_armed"] = sticky_pulse
        if pulse and is_saturated_stack:
            state["pulse_saturated"] = True
        state["last_seen_y"] = y_center
        state["last_seen_count"] = count
        state["last_seen_mono"] = monotonic
        return sticky_pulse, metrics

    def _is_visual_shift_continuation(
        self,
        slot_name: str,
        canonical: str | None,
        live_icon_vec: object,
    ) -> bool:
        """Return True only for a genuine row_1 -> row_2 FIFO shift of an item.

        Requires that row_2 did NOT already hold ``canonical`` (preventing
        saturated monoculture ``[A, A] -> [A, A]`` flower harvests from wiping
        ``row_2``'s ``pulse_armed`` flag) and that ``row_1`` on the PREVIOUS
        frame matched both ``canonical`` and the live circular icon.
        """
        if (
            slot_name != "activity_banner_row_2"
            or not isinstance(canonical, str)
            or not canonical
            or self.icon_matcher is None
            or live_icon_vec is None
        ):
            return False
        prev_r2_cid = (self._slot_ink_telemetry.get("activity_banner_row_2") or {}).get("last_committed_cid")
        if prev_r2_cid == canonical:
            return False
        prev_s1 = self._prev_slot_icon_sigs.get("activity_banner_row_1")
        return bool(
            prev_s1 is not None
            and prev_s1[0] == canonical
            and prev_s1[1] is not None
            and self.icon_matcher.visual_same_icon(prev_s1[1], live_icon_vec)
        )

    def _commit_slot_epoch(
        self,
        slot_name: str,
        metrics: dict[str, object] | None,
        *,
        sliding_edge: bool,
        monotonic: float | None,
        visual_shift_continuation: bool = False,
        canonical_id: str | None = None,
        saturated_stack: bool = False,
    ) -> None:
        if not slot_name.startswith("activity_banner_row_"):
            return
        state = self._slot_ink_telemetry.get(slot_name)
        if slot_name not in self._slot_epochs:
            self._slot_epochs[slot_name] = 1
            if state is not None:
                if metrics is not None:
                    state["resting_x_max"] = metrics["x_max"]
                    state["resting_y"] = metrics["y_center"]
                    state["resting_ink"] = metrics["count"]
                    state["resting_mask"] = metrics.get("mask")
                state["pulse_armed"] = False
                state["pulse_saturated"] = False
                state.setdefault("pulse_reasons", set()).clear()
                state["last_epoch_at"] = monotonic
                if canonical_id:
                    state["last_committed_cid"] = canonical_id
            return
        if state is None or sliding_edge:
            return
        reasons: set[str] = state.setdefault("pulse_reasons", set())
        if visual_shift_continuation:
            # Slot 2 visually matches the exact icon + item that just shifted
            # up from Slot 1: absorb any motion pulse without bumping epoch.
            state["pulse_armed"] = False
            state["pulse_saturated"] = False
            reasons.clear()
            if canonical_id:
                state["last_committed_cid"] = canonical_id
            if metrics is not None:
                state["resting_x_max"] = metrics["x_max"]
                state["resting_y"] = metrics["y_center"]
                state["resting_ink"] = metrics["count"]
                state["resting_mask"] = metrics.get("mask")
            return
        prev_cid = state.get("last_committed_cid")
        if canonical_id and prev_cid and canonical_id != prev_cid:
            # New item replaced the previous item on this slot: anchor resting
            # metrics and last_epoch_at immediately so slide-in settling never
            # trips a 99ms phantom second epoch (fixes live 23:51:36 Nhánh San Hô).
            state["pulse_armed"] = False
            state["pulse_saturated"] = False
            reasons.clear()
            state["last_committed_cid"] = canonical_id
            state["last_epoch_at"] = monotonic
            if metrics is not None:
                state["resting_x_max"] = metrics["x_max"]
                state["resting_y"] = metrics["y_center"]
                state["resting_ink"] = metrics["count"]
                state["resting_mask"] = metrics.get("mask")
            return
        if state.get("pulse_armed"):
            effective_saturated = bool(saturated_stack or state.get("pulse_saturated"))
            # Wave/Snow/Camera-proof Anti-Dup Guard: when a continuous single
            # non-saturated slot still shows the exact same item with NO real
            # absence gap, NO left-edge slide-in, and NO vertical scroll, pure
            # background pixel drift ("drift") or live-icon lighting shift
            # ("icon_change" on the SAME canonical_id!) must NEVER bump
            # slot_epochs into a false x2 (fixes live 00:01:38 Nguyệt Quý Hồng x2).
            same_continuous_item = bool(canonical_id and prev_cid and canonical_id == prev_cid)
            genuine_rearm = bool(
                (reasons & {"absent", "slide", "scroll"})
                or (effective_saturated and (reasons & {"fade", "left_jump"}))
            )
            if same_continuous_item and not genuine_rearm:
                state["pulse_armed"] = False
                state["pulse_saturated"] = False
                reasons.clear()
                if metrics is not None:
                    state["resting_x_max"] = metrics["x_max"]
                    state["resting_y"] = metrics["y_center"]
                    state["resting_ink"] = metrics["count"]
                    state["resting_mask"] = metrics.get("mask")
                return
            # Require ink recovery before locking a new settled epoch so mid-fade
            # frames don't emit early before the new banner has landed.
            rest_ink = max(1, int(state.get("resting_ink", 1)))
            if metrics is not None and int(metrics["count"]) < int(0.72 * rest_ink):
                return
            last_at = state.get("last_epoch_at")
            min_cd = 0.40 if (effective_saturated or (reasons & {"absent", "slide", "scroll"})) else 0.65
            cooldown_ok = (
                monotonic is None
                or last_at is None
                or (monotonic - float(last_at)) >= min_cd
            )
            if cooldown_ok:
                new_ep = self._slot_epochs.get(slot_name, 1) + 1
                self._slot_epochs[slot_name] = new_ep
                if effective_saturated:
                    self._slot_shifted_from_saturated[slot_name] = new_ep
                else:
                    self._slot_shifted_from_saturated.pop(slot_name, None)
                state["last_epoch_at"] = monotonic
            state["pulse_armed"] = False
            state["pulse_saturated"] = False
            reasons.clear()
            if canonical_id:
                state["last_committed_cid"] = canonical_id
            if metrics is not None:
                state["resting_x_max"] = metrics["x_max"]
                state["resting_y"] = metrics["y_center"]
                state["resting_ink"] = metrics["count"]
                state["resting_mask"] = metrics.get("mask")
        elif metrics is not None:
            if canonical_id:
                state["last_committed_cid"] = canonical_id
            # Gently track resting position as an entering banner finishes sliding right.
            if int(metrics["x_max"]) > int(state.get("resting_x_max", 0)):
                state["resting_x_max"] = metrics["x_max"]
                state["resting_mask"] = metrics.get("mask")
            if int(metrics["count"]) > int(state.get("resting_ink", 0)):
                state["resting_ink"] = metrics["count"]
                if state.get("resting_mask") is None:
                    state["resting_mask"] = metrics.get("mask")

    def _result_identity(self, label: str) -> str | bool | None:
        catch = self.identity_resolver and self.identity_resolver(label)
        activity = self.activity_identity_resolver and self.activity_identity_resolver(label)
        if isinstance(catch, str) and isinstance(activity, str) and catch != activity:
            return None
        return catch or activity

    def _is_exact_catalog_match(self, label: str | None) -> bool:
        if not label or not label.strip():
            return False
        text = label.strip()
        checked = False
        for resolver in (self.identity_resolver, self.activity_identity_resolver):
            owner_obj = getattr(resolver, "__self__", None)
            if owner_obj is None:
                continue
            fn = getattr(owner_obj, "is_exact_catalog_match", None) or getattr(owner_obj, "is_exact_identity", None)
            if callable(fn):
                checked = True
                try:
                    if fn(text):
                        return True
                except Exception:
                    pass
        return not checked

    def _observe_panel(
        self,
        frame: CaptureFrame,
        *,
        panel_rois: Iterable[RegionOfInterest] | None = None,
        gameplay_hud_verified: bool | None = None,
        backlog_pressure: bool = False,
        allow_menu_ribbons: bool = False,
    ) -> CatchPanelFrame:
        candidates = []
        shaped_rois = []
        shaped_anchors = []
        active_rois = tuple(panel_rois or self.panel_rois)
        frame_dims = (int(frame.width), int(frame.height), getattr(frame, "scene_rect", None))
        prev_dims = getattr(self, "_last_frame_dims", None)
        if prev_dims is not None and prev_dims != frame_dims:
            self.reset_capture_evidence()
        self._last_frame_dims = frame_dims
        if menu := _blocking_menu(frame):
            if not allow_menu_ribbons or menu in {"chat", "event"}:
                self.reset_capture_evidence()
                return CatchPanelFrame(
                    frame.frame_id, frame.captured_at, active_rois[0].for_frame(frame), panel_visible=False,
                    result_presence="absent", captured_monotonic=frame.captured_monotonic,
                    diagnostic=f"{menu} controls visible",
                )
            active_rois = tuple(r for r in active_rois if r.name.startswith("activity_banner_row_"))
            if not active_rois:
                return CatchPanelFrame(
                    frame.frame_id, frame.captured_at, (0, 0, 0, 0), panel_visible=False,
                    result_presence="absent", captured_monotonic=frame.captured_monotonic,
                    diagnostic=f"{menu} controls visible (no ribbon ROIs)",
                )
        if backlog_pressure:
            self._diag_backlog_pressure_hits += 1
        for roi in active_rois:
            rect = roi.for_frame(frame)
            previous = self._local_ribbons.pop(roi.name, None)
            generic_activity = roi.name == "activity_banner"
            ribbon = (
                (roi.name == "catch_result_lower_left" or roi.name.startswith("activity_banner_row_"))
                and _supports_reward_ribbon(frame)
            )
            ribbon_scored = False
            if ribbon and frame.payload is not None and frame.pixel_format == "BGRA32":
                # White text immediately follows the circular reward icon.
                if not _ribbon_score(frame, rect):
                    self._mark_slot_absent(roi.name, monotonic=frame.captured_monotonic)
                    continue
                ribbon_scored = True
                self._diag_ribbon_score_hits += 1
            visible, changed, _digest = self.appearance.inspect(frame, rect)
            if not visible:
                if ribbon_scored:
                    self._record_silent_ribbon_drop(
                        "not_visible", frame_id=frame.frame_id, roi_name=roi.name, now_mono=frame.captured_monotonic,
                    )
                self._mark_slot_absent(roi.name, monotonic=frame.captured_monotonic)
                continue
            # In the catalog-aware live path, geometry/contrast is a cheap
            # candidate gate and must run before OCR.  For calibrated native
            # reward ribbons that already passed _ribbon_score() (which checks
            # snow/sand-safe luma_sum < 465 backdrop, icon edge detail, and
            # white glyph stroke scanlines), bypass the legacy <225 dark-pixel
            # gate that falsely drops semi-transparent ribbons over icy snow.
            if (not generic_activity and not ribbon_scored and self.identity_resolver is not None
                    and not self.appearance.looks_like_result_panel(frame, rect)):
                self._diag_looks_like_panel_drops += 1
                continue
            # The top menu has persistent bright shortcut labels at 2560x1600.
            # Require text contrast below that strip before invoking PP-OCR.
            if roi.name == "catch_result_top_right" and (self.overlay_sampling or hasattr(self.ocr, "_roi_cache")):
                x, y, w, h = rect
                # Faint moving scenery under the shortcuts can otherwise send
                # every frame through OCR. Reward lettering has bright strokes.
                if not _dialogue_glyphs(frame, rect):
                    continue
            shaped_rois.append(rect)
            shaped_anchors.append(roi.name)
            diagnostic: str | None = None
            ocr_text: str | None = None
            ocr_confidence: float | None = None
            ocr_diagnostic = getattr(self.ocr, "diagnostic", None)
            icon_key: str | None = None
            icon_hash: str | None = None
            icon_confidence: float | None = None
            ocr_texts: Mapping[str, str] = {}
            provider_unavailable = False
            action_text = None
            action_score = None
            sliding_edge = False
            true_left_edge_slide = False
            guest_compact_layout = False
            regions = {"catch_name": _ribbon_row_rect(frame, rect, "name") if ribbon else rect}
            if ribbon and frame.payload is not None and frame.pixel_format == "BGRA32":
                # While sliding in, or on compact 2-line guest banners whose
                # icon ends near x=46 and text starts near x=70, the first
                # letters precede the x=96 icon margin. Keep the OCR crop
                # inside this same reward row without clipping Line 1 or Line 2.
                gx, gy, _, gh = _ribbon_row_rect(frame, rect, "glyphs")
                # Strict extreme-left viewport border check (x < 12.5% of glyph
                # margin, strictly left of settled circular icon discs at x>=14%):
                # detect left-clipped mid-slide glyph strokes directly without
                # depending on the wider leading-zone _has_text() gate.
                import numpy as np
                edge_w = max(4, round((gx - rect[0]) * 0.125))
                if edge_w >= 4 and gh >= 8:
                    edge_bgr = _bgr(frame, (rect[0], gy, edge_w, gh))
                    eb, eg, er = edge_bgr.transpose(2, 0, 1)
                    e_light = (eb >= 175) & (eg >= 175) & (er >= 175)
                    e_dark = (eb < 150) & (eg < 150) & (er < 150)
                    if int(e_light.sum()) >= 12 and int(e_dark.sum()) >= 12:
                        e_trans = (e_light[:, 1:] & e_dark[:, :-1]) | (e_light[:, :-1] & e_dark[:, 1:])
                        true_left_edge_slide = int(np.count_nonzero(e_trans.sum(axis=1) >= 2)) >= 4
                leading = (rect[0], gy, (gx - rect[0]) // 2, gh)
                if true_left_edge_slide or (leading[2] and _has_text(frame, leading)):
                    regions["catch_name"] = rect
                    # A prefix outside the viewport cannot be recovered by
                    # increasing contrast. Read the entire visible row now,
                    # then give the next uncropped frame its normal budget.
                    sliding_edge = true_left_edge_slide or _has_text(frame, (rect[0], gy, max(1, leading[2] // 2), gh))
                elif gx > rect[0] + 4:
                    # Guest 2-line banners (e.g. "Cua Đá Dẹt / Choco") have a
                    # compact left icon (~x=0..46), a clean gap (~x=48..66), and
                    # bright white lettering starting near x=70 (before the x=96
                    # local icon margin). Require both the gap and white strokes
                    # so local full-width icons stay excluded while guest banners
                    # unclip cleanly.
                    gap_x = rect[0] + round((gx - rect[0]) * 0.49)
                    band_x = rect[0] + round((gx - rect[0]) * 0.68)
                    gap_w = max(1, band_x - gap_x)
                    band_w = max(1, gx - band_x)
                    gap = _bgr(frame, (gap_x, gy, gap_w, gh))
                    pre = _bgr(frame, (band_x, gy, band_w, gh))
                    gap_white = (gap[:, :, 2] >= 210) & (gap[:, :, 1] >= 205) & (gap[:, :, 0] >= 185)
                    white_strokes = (pre[:, :, 2] >= 210) & (pre[:, :, 1] >= 205) & (pre[:, :, 0] >= 185)
                    if gap_white.mean() < 0.01 and white_strokes.mean() >= 0.025:
                        guest_compact_layout = True
                        inset_x = min(gx - rect[0], max(0, round(rect[2] * 0.075)))
                        regions["catch_name"] = (rect[0] + inset_x, rect[1], rect[2] - inset_x, rect[3])
            if roi.name == "catch_result_top_right" and hasattr(self.ocr, "_roi_cache"):
                regions["catch_name"] = (x, y+h//4, w, h-h//4)
            if self.activity_action_roi:
                regions["activity_action"] = self.activity_action_roi.for_frame(frame)
            ink = None
            slot_pulse_armed = False
            slot_ink_metrics = None
            live_icon_vec = None
            if (ribbon and frame.payload is not None and frame.pixel_format == "BGRA32"
                    and not self.activity_action_roi):
                if self.icon_matcher is not None:
                    try:
                        live_icon_vec = self.icon_matcher.extract_live_signature(
                            frame, _ribbon_row_rect(frame, rect, "icon"),
                        )
                    except Exception:
                        live_icon_vec = None
                # Moving scenery under a translucent, stationary result makes
                # the raw pixel digest change. A duplicate is presence only.
                # Never reuse a positive ID, actor or quantity on a new frame.
                # Use a luminance-neutral bright low-saturation glyph mask so
                # icy-blue snow tint and HDR shifts never fracture glyph ink.
                # Always measure foreground glyph telemetry on the pure text
                # lane (excluding the circular icon disc) using stroke-edge
                # filtering so wide moving beach waves/snowbanks/NPCs in the
                # translucent tail never distort x_max or trigger false re-arms.
                import numpy as np
                ink_rect = _ribbon_row_rect(frame, rect, "name")
                ink = _stroke_filtered_glyph_ink(_bgr(frame, ink_rect))
                slot_pulse_armed, slot_ink_metrics = self._inspect_slot_ink_pulse(
                    roi.name, ink, ink_rect,
                    sliding_edge=true_left_edge_slide,
                    monotonic=frame.captured_monotonic,
                )
                # Visual icon change breaks the stationary OCR cache so rapid
                # consecutive banners with different items are never swallowed.
                # Do NOT add "icon_change" to pulse_reasons: camera rotation or
                # snow lighting changes behind the same item's badge must never
                # bump slot_epochs when OCR still confirms the identical item.
                # Under backlog_pressure, avoid letting minor translucent backdrop
                # shimmer break the stationary OCR cache when glyph ink is unchanged.
                if (not backlog_pressure and not slot_pulse_armed
                        and live_icon_vec is not None and self.icon_matcher is not None):
                    prev_sig = self._prev_slot_icon_sigs.get(roi.name)
                    if prev_sig is not None and prev_sig[1] is not None:
                        if not self.icon_matcher.visual_same_icon(prev_sig[1], live_icon_vec):
                            slot_pulse_armed = True
                # Cheap pre-OCR left-edge slide-in gate (<0.1ms): when bright
                # white glyph strokes are still clipped against the extreme left
                # viewport border (true_left_edge_slide), defer for up to 2
                # consecutive frames (~100-200ms) BEFORE paying ~83ms for ONNX
                # OCR on partial fragments like 'Tây Cam' / 'Hoàng'.
                if self.overlay_sampling and true_left_edge_slide:
                    defer_n = self._slot_slide_defer_counts.get(roi.name, 0)
                    if defer_n < 2:
                        self._slot_slide_defer_counts[roi.name] = defer_n + 1
                        self._diag_settle_waits += 1
                        continue
                else:
                    self._slot_slide_defer_counts.pop(roi.name, None)
                # Slot Settlement / Sharpness Gate: hold off OCR and event
                # publication on mid-slide, mid-scroll, or mid-fade frames so
                # blurred/partial glyphs never pollute Activity Overlay or Status Bar.
                if (self.overlay_sampling and slot_ink_metrics is not None
                        and slot_ink_metrics.get("unstable")):
                    self._diag_settle_waits += 1
                    continue
                if (previous and self.overlay_sampling and isinstance(self.ocr, OnnxOcrProvider)
                        and frame.captured_monotonic is not None and not slot_pulse_armed):
                    old_rect, stamp, old_ink, old_canonical = previous
                    if (old_rect == regions["catch_name"] and 0 < frame.captured_monotonic - stamp <= 2.0
                            and _same_sliding_label(old_ink, ink)):
                        self._local_ribbons[roi.name] = old_rect, frame.captured_monotonic, old_ink, old_canonical
                        if old_canonical:
                            self._frame_stationary_slots[roi.name] = old_canonical
                        self._diag_slot_cache_skips += 1
                        continue
                cached_slot = self._slot_ocr_cache.get(roi.name)
                if (cached_slot is not None and self.overlay_sampling and isinstance(self.ocr, OnnxOcrProvider)
                        and frame.captured_monotonic is not None):
                    c_rect, c_stamp, c_ink, c_outcome = cached_slot
                    dt_cache = (frame.captured_monotonic - c_stamp) if c_stamp is not None else -1.0
                    # NEVER indefinitely extend TTL on empty/foreign cache hits:
                    # cap "empty" retries to a fixed non-refreshed 0.20s window
                    # and confirmed "foreign" skips to a fixed non-refreshed 2.0s
                    # window so transient OCR misses always retry cleanly while
                    # confirmed stationary guest banners invoke PP-OCRv5 once.
                    max_ttl = 2.0 if c_outcome == "foreign" else 0.20
                    if (not slot_pulse_armed and c_rect == regions["catch_name"] and c_stamp is not None
                            and c_outcome in ("empty", "foreign")
                            and 0 < dt_cache <= max_ttl
                            and _same_sliding_label(c_ink, ink)):
                        if c_outcome == "foreign":
                            prev_f = self._foreign_ribbons.get(roi.name)
                            if prev_f is not None:
                                self._foreign_ribbons[roi.name] = (prev_f[0], frame.captured_monotonic, 0)
                        self._diag_slot_cache_skips += 1
                        continue
                    # Brief fixed non-refreshed empty-scenery cooldown (0.25s)
                    # prevents rippling water caustics from triggering back-to-back
                    # PP-OCRv5 storms while any real banner arrival immediately
                    # breaks the cooldown via neutral white-ink jump.
                    if (c_outcome == "empty_nolines"
                            and c_rect == regions["catch_name"]
                            and 0 < dt_cache <= 0.25):
                        prev_cnt = int(np.count_nonzero(c_ink))
                        cur_cnt = int(np.count_nonzero(ink))
                        if cur_cnt <= max(prev_cnt + 40, round(prev_cnt * 1.35)):
                            self._diag_slot_cache_skips += 1
                            continue
                self._slot_ocr_cache.pop(roi.name, None)
            panel_lines = ()
            ocr_result = None
            quantity_lines = ()
            identity_resolver = (self._result_identity if self.activity_identity_resolver else self.identity_resolver)
            vision = VisionResult(ui_visible=True, confidence=1.0, regions=regions)
            name_from_line = _ribbon_name if ribbon else _without_quantity_suffix
            try:
                if (ribbon and identity_resolver and callable(getattr(type(self.ocr), "read_banner", None))):
                    # Only the banner's own pixels and catalog match may
                    # determine the crop and OCR budget. Actor lookup is later.
                    live_banner_mode = self.overlay_sampling and not self.activity_action_roi
                    primary_budget = (sliding_edge or backlog_pressure) and live_banner_mode
                    if (isinstance(self.ocr, OnnxOcrProvider)
                            and type(self.ocr).read_banner is OnnxOcrProvider.read_banner
                            and live_banner_mode):
                        result = self.ocr.read_banner(
                            frame, vision, lambda label: identity_resolver(name_from_line(label) or label),
                            primary_only=primary_budget,
                            max_variants=1 if backlog_pressure else 3,
                        )
                    else:
                        result = self.ocr.read_banner(
                            frame, vision, lambda label: identity_resolver(name_from_line(label) or label),
                            primary_only=primary_budget,
                        )
                elif (roi.name == "catch_result_top_right" and self.overlay_sampling
                      and isinstance(self.ocr, OnnxOcrProvider) and not self.activity_action_roi):
                    result = self.ocr.read_diagnostic(frame, vision)
                else:
                    result = self.ocr.read(frame, vision)
                ocr_result = result
                raw_lines = result.lines.get("catch_name", ())
                panel_lines = tuple(
                    (name_from_line(label) or label, score)
                    for label, score in raw_lines
                )
                ocr_text = name_from_line(result.get("catch_name"))
                ocr_confidence = result.field_confidence.get("catch_name", result.confidence)
                quantity_lines = (*raw_lines, (result.get("catch_name"), ocr_confidence))
                ocr_diagnostic = result.diagnostic or ocr_diagnostic
                if self.activity_identity_resolver:
                    action_label = result.get("activity_action")
                    action_lines = ((action_label, result.field_confidence.get("activity_action", 0)),) if action_label else panel_lines
                    actions = {}
                    for label, score in action_lines:
                        if action := activity_action(label):
                            actions[action] = max(actions.get(action, (0, "")), (score, label))
                    if len(actions) > 1 or actions.keys() - ACTIVE_ACTIVITY_TYPES:
                        continue
                    if actions:
                        action_score, action_text = next(iter(actions.values()))
                        identity_resolver = self.activity_identity_resolver
                if generic_activity and not action_text:
                    if ribbon_scored:
                        self._record_silent_ribbon_drop(
                            "generic_no_action", frame_id=frame.frame_id, roi_name=roi.name, now_mono=frame.captured_monotonic,
                        )
                    continue
                if panel_lines and identity_resolver:
                    identities = {}
                    for label, score in panel_lines:
                        identity = None if activity_action(label) else identity_resolver(label)
                        if identity:
                            key = identity if isinstance(identity, str) else normalize_ocr_text(label)
                            identities[key] = max(identities.get(key, (0, "")), (score, label))
                    if len(identities) == 1:
                        ocr_confidence, ocr_text = next(iter(identities.values()))
                    elif len(identities) > 1:
                        if ribbon_scored:
                            self._record_silent_ribbon_drop(
                                "multi_identity_ambiguous", frame_id=frame.frame_id, roi_name=roi.name, now_mono=frame.captured_monotonic,
                            )
                        continue
            except Exception as exc:  # optional provider boundary
                diagnostic = str(exc)
                provider_unavailable = True
                ocr_confidence = 0.0
            canonical = None
            icon_rescued = False
            icon_backup_matched = False
            icon_backup_meta: dict[str, object] | None = None
            has_text_evidence = bool(ocr_text and ocr_text.strip())
            if has_text_evidence and identity_resolver is not None:
                try:
                    canonical = identity_resolver(ocr_text.strip())
                except Exception:
                    canonical = None
                has_text_evidence = bool(canonical)
            # Vietnamese Diacritic Rescue via real catalog circular icon CV (<0.6ms):
            # when OCR dropped/corrupted diacritics leaving 2-6 close catalog names,
            # use the circular badge icon on the left to pick the unambiguous winner.
            if (ribbon and not has_text_evidence and not provider_unavailable
                    and self.icon_matcher is not None and live_icon_vec is not None):
                probe_labels = [ocr_text.strip()] if (ocr_text and ocr_text.strip()) else []
                for pl_label, pl_score in panel_lines:
                    if pl_label and pl_label.strip() and pl_score >= 0.72 and pl_label.strip() not in probe_labels:
                        probe_labels.append(pl_label.strip())
                cand_by_id: dict[str, str] = {}
                for res_fn in (self.identity_resolver, self.activity_identity_resolver):
                    owner_obj = getattr(res_fn, "__self__", None)
                    cand_fn = getattr(owner_obj, "candidate_catalog_matches", None) if owner_obj is not None else None
                    if not callable(cand_fn):
                        continue
                    for p_label in probe_labels:
                        try:
                            for cid, cname in cand_fn(p_label):
                                cand_by_id.setdefault(cid, cname)
                        except Exception:
                            pass
                if cand_by_id:
                    rescued_id, rescued_sim = self.icon_matcher.rescue_candidates(
                        live_icon_vec, tuple(cand_by_id.keys()),
                    )
                    if rescued_id is not None:
                        canonical = rescued_id
                        ocr_text = cand_by_id[rescued_id]
                        has_text_evidence = True
                        icon_rescued = True
                        icon_confidence = rescued_sim
                        ocr_confidence = max(float(ocr_confidence or 0.0), 0.88)
                        self._diag_icon_rescues += 1
            upper_half_guest_layout = bool(getattr(self.ocr, "_last_read_banner_upper_half", False))
            subline_guest_layout = bool(getattr(self.ocr, "_last_read_banner_subline_ink", False))
            has_line2_actor = bool(getattr(self.ocr, "_last_read_banner_has_line2", False))
            # High-confidence icon-only backup fallback (0% extra CPU on normal
            # frames): invoke ONLY when text OCR yielded zero catalog match on a
            # strict 1-line local ribbon with ZERO guest/foreign/multi-line cues.
            icon_backup_attempted = False
            if (ribbon and not has_text_evidence and not provider_unavailable and not action_text
                    and not allow_menu_ribbons
                    and self.icon_matcher is not None and live_icon_vec is not None
                    and not true_left_edge_slide
                    and not guest_compact_layout
                    and not upper_half_guest_layout
                    and not subline_guest_layout
                    and not has_line2_actor
                    and len(panel_lines) <= 1):
                pre_actor_lines = self._actor_lines(ocr_result, panel_lines, ocr_text, identity_resolver)
                pre_actor_labels = self._ribbon_actor_labels(pre_actor_lines, identity_resolver)
                # Empty OCR or a single low-confidence (<0.72) garbled Line-1 item
                # reading is NOT a guest actor; any configured foreign name or
                # readable (>=0.72) non-catalog text still blocks fail-closed.
                has_blocking_actor = any(
                    (name in self.foreign_names) or (score >= 0.72)
                    for name, score in pre_actor_labels
                )
                hud_ok_for_icon_only = (
                    bool(gameplay_hud_verified)
                    if gameplay_hud_verified is not None
                    else bool(_main_hud_present(frame) or GameplaySurfaceGate._precision_farming_landmarks(frame))
                )
                # Prevent phantom icon-only matches on empty background scenery:
                # 1. A secondary stack row (activity_banner_row_2+) NEVER exists alone
                #    in Petit Planet; require row_1 presence on this or a recent frame.
                # 2. When OCR returned zero lines, require actual bright white glyph
                #    ink inside the banner text lane before running icon-only match.
                row_stack_ok = True
                if roi.name.startswith("activity_banner_row_") and roi.name != "activity_banner_row_1":
                    r1_tel = self._slot_ink_telemetry.get("activity_banner_row_1") or {}
                    r1_last_mono = r1_tel.get("last_present_monotonic")
                    r1_recent = (
                        frame.captured_monotonic is not None
                        and isinstance(r1_last_mono, (int, float))
                        and 0.0 <= float(frame.captured_monotonic) - float(r1_last_mono) <= 1.0
                    )
                    row_stack_ok = (
                        ("activity_banner_row_1" in shaped_anchors)
                        or ("activity_banner_row_1" in self._local_ribbons)
                        or r1_recent
                    )
                text_lane_has_ink = True
                if not panel_lines and not (ocr_text and ocr_text.strip()):
                    if frame.payload is not None and frame.pixel_format == "BGRA32":
                        text_lane_has_ink = bool(_has_text(frame, regions["catch_name"]))
                if not has_blocking_actor and hud_ok_for_icon_only and row_stack_ok and text_lane_has_ink:
                    icon_backup_attempted = True
                    self._ensure_icon_only_pool()
                    matched_id, matched_sim, matched_margin = self.icon_matcher.match_icon_only(live_icon_vec)
                    matched_name = self.icon_matcher.canonical_name_for(matched_id) if matched_id else None
                    if matched_id is not None and matched_name:
                        canonical = matched_id
                        ocr_text = matched_name
                        has_text_evidence = True
                        icon_rescued = True
                        icon_backup_matched = True
                        icon_confidence = matched_sim
                        ocr_confidence = max(float(ocr_confidence or 0.0), float(matched_sim))
                        icon_backup_meta = {
                            "canonical_id": matched_id,
                            "similarity": round(float(matched_sim), 4),
                            "margin": round(float(matched_margin), 4),
                        }
                        self._diag_icon_backups += 1
                        _LOG.info(
                            "banner_icon_backup frame=%s roi=%s id=%s sim=%.3f margin=%.3f",
                            frame.frame_id, roi.name, matched_id, float(matched_sim), float(matched_margin),
                        )
            if has_text_evidence and isinstance(canonical, str) and canonical and not provider_unavailable:
                # Diagnostic only. Desktop publication waits for ownership
                # and the complete batch. No UI is wired to this callback.
                candidate = BannerCandidate(
                    frame.frame_id, frame.captured_at, roi.name, rect, regions["catch_name"],
                    canonical, ocr_text, float(ocr_confidence or 0),
                )
                _LOG.info("banner_candidate frame=%s roi=%s id=%s confidence=%.4f",
                          candidate.frame_id, candidate.roi, candidate.canonical_id, candidate.confidence)
                if self.on_banner_candidate is not None:
                    try:
                        self.on_banner_candidate(candidate)
                    except Exception:
                        _LOG.warning("banner candidate listener failed", exc_info=True)
            try:
                icon_key, icon_hash, icon_confidence_provider = self.icon.extract(frame, rect)
                if icon_key or icon_hash or icon_confidence is None:
                    icon_confidence = icon_confidence_provider
            except Exception as exc:  # optional provider boundary
                diagnostic = f"{diagnostic}; icon: {exc}" if diagnostic else f"icon: {exc}"
                icon_confidence = 0.0

            # Non-zero pixels alone are ordinary gameplay. A provider failure
            # remains visible-but-unreadable for a low-confidence diagnostic;
            # an available provider with no text/icon is not a result panel.
            has_identity_evidence = has_text_evidence or bool(icon_key or icon_hash)
            if not has_identity_evidence and not provider_unavailable:
                if ribbon_scored:
                    has_any_ocr_text = bool((ocr_text and ocr_text.strip()) or any(t.strip() for t, _ in panel_lines))
                    max_line_conf = max(
                        [float(ocr_confidence or 0.0), *(float(s or 0.0) for _, s in panel_lines)],
                        default=0.0,
                    )
                    if icon_backup_attempted:
                        drop_reason = "icon_no_match"
                    elif not has_any_ocr_text:
                        drop_reason = "empty_ocr"
                    elif max_line_conf < 0.72:
                        drop_reason = "low_conf"
                    else:
                        drop_reason = "no_catalog_match"
                    raw_drop_snippet = (
                        ocr_text
                        if (isinstance(ocr_text, str) and ocr_text.strip())
                        else (panel_lines[0][0] if panel_lines else "")
                    )
                    if raw_drop_snippet and is_excluded_plant_stage_label(raw_drop_snippet):
                        self._recent_excluded_plant_drops[roi.name] = (
                            raw_drop_snippet,
                            frame.captured_monotonic,
                        )
                    self._record_silent_ribbon_drop(
                        drop_reason,
                        frame_id=frame.frame_id,
                        roi_name=roi.name,
                        now_mono=frame.captured_monotonic,
                        ocr_snippet=raw_drop_snippet,
                    )
                # If OCR ran degraded under backlog_pressure (1 variant) on a
                # clean local single-line ribbon and missed text, stage a compact
                # banner-only crop for one post-backlog multi-variant re-check.
                if (ribbon and backlog_pressure and not action_text
                        and not true_left_edge_slide and not guest_compact_layout
                        and not upper_half_guest_layout and not subline_guest_layout
                        and not has_line2_actor and len(panel_lines) <= 1):
                    crop_frame = _crop_capture_frame(frame, rect)
                    if crop_frame is not None:
                        cn = regions["catch_name"]
                        rel_cn = (
                            max(0, cn[0] - rect[0]),
                            max(0, cn[1] - rect[1]),
                            min(rect[2] - max(0, cn[0] - rect[0]), cn[2]),
                            min(rect[3] - max(0, cn[1] - rect[1]), cn[3]),
                        )
                        self._staged_deferred_crops.append(
                            DeferredBannerCrop(
                                frame_id=f"{frame.frame_id}|{roi.name}",
                                captured_at=frame.captured_at,
                                captured_monotonic=float(frame.captured_monotonic if frame.captured_monotonic is not None else time.monotonic()),
                                enqueued_at=float(frame.captured_monotonic if frame.captured_monotonic is not None else time.monotonic()),
                                anchor_name=roi.name,
                                source_roi=rect,
                                frame_size=(frame.width, frame.height),
                                viewport=frame.scene_rect or (0, 0, frame.width, frame.height),
                                name_roi_rel=rel_cn,
                                crop_frame=crop_frame,
                                slot_epoch=self._slot_epochs.get(roi.name),
                                live_icon_vec=live_icon_vec,
                                reason="backlog_pressure",
                            )
                        )
                        self._diag_deferred_enqueued += 1
                if (ribbon and ink is not None and self.overlay_sampling
                        and isinstance(self.ocr, OnnxOcrProvider) and frame.captured_monotonic is not None):
                    empty_tag = "empty_nolines" if not panel_lines else "empty"
                    if empty_tag == "empty_nolines" or ink.any():
                        self._slot_ocr_cache[roi.name] = (regions["catch_name"], frame.captured_monotonic, ink, empty_tag)
                continue
            if icon_backup_matched:
                actor_labels = ()
            else:
                actor_lines = self._actor_lines(ocr_result, panel_lines, ocr_text, identity_resolver) if ribbon else panel_lines
                actor_labels = self._ribbon_actor_labels(actor_lines, identity_resolver)
            is_gather_row = False
            is_catalog_row = bool(ribbon and has_text_evidence and ocr_text and bool(canonical))
            if ribbon and has_text_evidence and ocr_text and self.activity_identity_resolver is not None:
                try:
                    act_match = self.activity_identity_resolver(ocr_text.strip())
                    fauna_match = self.identity_resolver(ocr_text.strip()) if self.identity_resolver else None
                    is_gather_row = bool(act_match) and not bool(fauna_match)
                except Exception:
                    is_gather_row = False
            # If the pixel heuristic widened the OCR crop (e.g. bright white rim
            # on a local circular creature icon at x=65..96) yet PP-OCRv5 found
            # only 1 centered line whose text box starts at the normal local
            # text offset (x >= 78% of local glyph start), do not falsely reject
            # that genuine local banner as a guest compact layout.
            left_x_ratio = getattr(self.ocr, "_last_read_banner_left_x_ratio", None)
            confirmed_local_text_x = False
            if (guest_compact_layout and ribbon and not upper_half_guest_layout
                    and not subline_guest_layout
                    and not actor_labels and not has_line2_actor and isinstance(left_x_ratio, (int, float))):
                local_gx = _ribbon_row_rect(frame, rect, "glyphs")[0]
                text_start_in_row = (regions["catch_name"][0] - rect[0]) + (
                    float(left_x_ratio) * regions["catch_name"][2]
                )
                confirmed_local_text_x = text_start_in_row >= (local_gx - rect[0]) * 0.78
            effective_guest_layout = upper_half_guest_layout or subline_guest_layout or (
                guest_compact_layout and not confirmed_local_text_x
            )
            vowel_repaired = bool(has_text_evidence and not icon_rescued and not self._is_exact_catalog_match(ocr_text))
            # While sliding across the extreme left viewport edge, reject
            # fuzzy/low-conf readings AND hold a fresh non-saturated slot for 1
            # tick so a clipped prefix that is itself a valid catalog item
            # (e.g. "Vỏ Sò" while "Vỏ Sò Vỡ" is sliding in) settles cleanly.
            is_saturated_now = bool(
                len(self._prev_local_ribbons) >= 2
                or sum(1 for st in self._slot_ink_telemetry.values() if st.get("present")) >= 2
            )
            if (ribbon and true_left_edge_slide and self.overlay_sampling and has_text_evidence
                    and (vowel_repaired or float(ocr_confidence or 0.0) < 0.96
                         or (not is_saturated_now and previous is None))):
                self._diag_settle_waits += 1
                continue
            # Left-clipped plant-stage prefix guard (fixes live 2026-12-28
            # f=822->f=823 where sliding "Nụ Cúc Dại Xanh" had "Nụ " inside
            # x<96 so catch_name read "Cúc Dai Xanh" on Frame 1): when a fresh
            # non-saturated slot's OCR box hugs the left edge of catch_name
            # while white strokes already sit in the pre-margin strip right
            # before catch_name, defer 1 frame (capped at 2) so the prefix
            # slides into view and is cleanly rejected before ledger admission.
            if (ribbon and self.overlay_sampling and has_text_evidence
                    and not is_saturated_now and previous is None
                    and not guest_compact_layout and frame.payload is not None
                    and frame.pixel_format == "BGRA32"
                    and isinstance(left_x_ratio, (int, float)) and float(left_x_ratio) <= 0.045):
                cn_x = regions["catch_name"][0]
                if cn_x > rect[0] + 12:
                    pre_w = min(cn_x - rect[0], max(12, round((cn_x - rect[0]) * 0.48)))
                    _, gy_pre, _, gh_pre = _ribbon_row_rect(frame, rect, "glyphs")
                    pre_strip = (cn_x - pre_w, gy_pre, pre_w, gh_pre)
                    if _has_text(frame, pre_strip):
                        defer_n = self._slot_slide_defer_counts.get(roi.name, 0)
                        if defer_n < 2:
                            self._slot_slide_defer_counts[roi.name] = defer_n + 1
                            self._diag_settle_waits += 1
                            continue
            # Cross-Verification (Fail-Closed Anti-False-Positive): cross-check
            # low-confidence (<0.85) or vowel-repaired borderline (<0.90) readings
            # against the circular banner icon (vetoing mismatches), and also
            # compute ``icon_verified`` when bright snow triggered heuristic
            # ``guest_compact_layout`` or low-conf noise ``actor_labels``.
            ocr_conf_val = float(ocr_confidence or 0.0)
            needs_icon_verify = bool(
                ocr_conf_val < 0.85 or (vowel_repaired and ocr_conf_val < 0.90)
            )
            icon_verified = bool(icon_rescued)
            if (ribbon and has_text_evidence and isinstance(canonical, str) and canonical
                    and self.icon_matcher is not None and live_icon_vec is not None
                    and not icon_rescued
                    and (needs_icon_verify or guest_compact_layout or actor_labels)):
                icon_ok, icon_sim = self.icon_matcher.verify_candidate(live_icon_vec, canonical)
                if icon_sim is not None:
                    icon_confidence = icon_sim
                if needs_icon_verify and not icon_ok:
                    self._diag_icon_vetoes += 1
                    _LOG.info(
                        "banner_icon_veto frame=%s roi=%s id=%s ocr_conf=%.3f icon_sim=%.3f",
                        frame.frame_id, roi.name, canonical, ocr_conf_val, float(icon_sim or 0.0),
                    )
                    continue
                if icon_ok and icon_sim is not None:
                    icon_verified = True
            # If only the bright-pixel heuristic tripped guest_compact_layout on
            # snow/bright terrain while the real circular local icon matched the
            # catalog item (and zero upper-half / subline / Line-2 / actor cues
            # exist), do not falsely reject the local banner as a compact guest.
            if (guest_compact_layout and icon_verified and not upper_half_guest_layout
                    and not subline_guest_layout and not has_line2_actor and not actor_labels):
                effective_guest_layout = False
            ownership, ownership_evidence = self._result_owner(
                frame, rect, roi.name, actor_labels, ribbon=ribbon, action=action_text,
                gather_row=is_gather_row,
                catalog_row=is_catalog_row,
                guest_layout=effective_guest_layout,
                upper_half_guest_layout=upper_half_guest_layout,
                subline_guest_layout=subline_guest_layout,
                ocr_confidence=float(ocr_confidence or 0.0),
                gameplay_hud_verified=gameplay_hud_verified,
                vowel_repaired=vowel_repaired,
                icon_verified=icon_verified,
                has_line2_actor=has_line2_actor,
                backlog_pressure=backlog_pressure,
                allow_menu_ribbons=allow_menu_ribbons,
            )
            # Sticky foreign-banner continuity: once a visible ribbon row has
            # been proven to belong to a guest/foreign player (explicit Line-2
            # actor geometry, Layer-A sub-line strokes, configured foreign name,
            # or 2-frame agreement), a subsequent fade-out frame where Line 2
            # vanishes first must NEVER flip to local_player via the center
            # avatar nameplate.
            row_item_key = (
                canonical if has_text_evidence and isinstance(canonical, str) and canonical
                else normalize_ocr_text(ocr_text)
            )
            confirmed_foreign = False
            if ribbon and row_item_key:
                if ownership == PanelOwnership.FOREIGN_PLAYER:
                    prev_fc = self._foreign_confirm_counts.get(roi.name)
                    fc_count = (prev_fc[1] + 1) if (prev_fc is not None and prev_fc[0] == row_item_key) else 1
                    self._foreign_confirm_counts[roi.name] = (row_item_key, fc_count)
                    explicit_foreign_name = any(name in self.foreign_names for name, _ in actor_labels)
                    box_checked = bool(getattr(self.ocr, "_last_read_banner_box_geometry_checked", False))
                    confirmed_foreign = bool(
                        has_line2_actor
                        or subline_guest_layout
                        or explicit_foreign_name
                        or (not box_checked and bool(actor_labels))
                        or fc_count >= 2
                    )
                    if confirmed_foreign:
                        self._foreign_ribbons[roi.name] = (row_item_key, frame.captured_monotonic, 0)
                else:
                    self._foreign_confirm_counts.pop(roi.name, None)
                    prev_foreign = self._foreign_ribbons.get(roi.name)
                    if prev_foreign is not None:
                        prev_key, prev_stamp, prev_absent = prev_foreign
                        elapsed_f = (
                            (float(frame.captured_monotonic) - float(prev_stamp))
                            if (frame.captured_monotonic is not None and prev_stamp is not None)
                            else None
                        )
                        within_window = elapsed_f is None or (0.0 <= elapsed_f <= 5.0)
                        slot_state = self._slot_ink_telemetry.get(roi.name) or {}
                        pulse_reasons = slot_state.get("pulse_reasons") or set()
                        # Only a genuine absence gap or a brand-new left-edge
                        # slide-in after >=0.45s may clear sticky foreign; fade,
                        # drift, or left_jump pulses happen precisely when Line 2
                        # fades out first and MUST NEVER flip a guest banner to
                        # LOCAL_PLAYER (fixes live 2026-12-28 f=890->891, 902->903).
                        foreign_broken_by_pulse = bool(
                            slot_pulse_armed
                            and (
                                "absent" in pulse_reasons
                                or ("slide" in pulse_reasons and (elapsed_f is None or elapsed_f >= 0.45))
                            )
                        )
                        if prev_key == row_item_key and prev_absent < 2 and within_window and not foreign_broken_by_pulse:
                            ownership = PanelOwnership.FOREIGN_PLAYER
                            ownership_evidence = f"sticky foreign ribbon continuity for {row_item_key}"
                            self._foreign_ribbons[roi.name] = (row_item_key, frame.captured_monotonic, 0)
                            confirmed_foreign = True
                        elif prev_key != row_item_key or not within_window or foreign_broken_by_pulse:
                            self._foreign_ribbons.pop(roi.name, None)
            # Advisory models cannot establish ownership. Keep rejected rows
            # out of the expensive inference path while retaining OCR evidence.
            local = ownership == PanelOwnership.LOCAL_PLAYER
            visual_shift_continuation = False
            if (local and ribbon and has_text_evidence and isinstance(canonical, str) and canonical
                    and self._is_visual_shift_continuation(roi.name, canonical, live_icon_vec)):
                visual_shift_continuation = True
                self._diag_visual_slot_shifts += 1
            min_commit_conf = 0.72 if (not vowel_repaired or icon_verified) else 0.85
            if local and ribbon and has_text_evidence and not action_text and (ocr_confidence or 0) >= min_commit_conf:
                saturated_stack = bool(
                    len(self._prev_local_ribbons) >= 2
                    or sum(1 for st in self._slot_ink_telemetry.values() if st.get("present")) >= 2
                )
                self._commit_slot_epoch(
                    roi.name, slot_ink_metrics,
                    sliding_edge=true_left_edge_slide,
                    monotonic=frame.captured_monotonic,
                    visual_shift_continuation=visual_shift_continuation,
                    canonical_id=canonical if isinstance(canonical, str) else None,
                    saturated_stack=saturated_stack,
                )
                if isinstance(canonical, str) and canonical and live_icon_vec is not None:
                    self._slot_icon_sigs[roi.name] = (canonical, live_icon_vec, frame.captured_monotonic)
            if (local and ink is not None and ink.any() and has_text_evidence and identity_resolver
                    and not action_text and (ocr_confidence or 0) >= .85):
                cached_id = canonical if isinstance(canonical, str) and canonical else None
                self._local_ribbons[roi.name] = regions["catch_name"], frame.captured_monotonic, ink, cached_id
                self._slot_ocr_cache.pop(roi.name, None)
            elif (ownership == PanelOwnership.FOREIGN_PLAYER and confirmed_foreign
                  and ribbon and ink is not None and ink.any()
                  and self.overlay_sampling and isinstance(self.ocr, OnnxOcrProvider)
                  and frame.captured_monotonic is not None):
                self._slot_ocr_cache[roi.name] = (regions["catch_name"], frame.captured_monotonic, ink, "foreign")
            if ownership != PanelOwnership.LOCAL_PLAYER:
                self._record_owner_reject(ownership, ownership_evidence)
                if (ribbon and ownership == PanelOwnership.UNKNOWN and not action_text
                        and not true_left_edge_slide and not upper_half_guest_layout
                        and not subline_guest_layout and not has_line2_actor
                        and not guest_compact_layout
                        and not any(name in self.foreign_names for name, _ in actor_labels)):
                    crop_frame = _crop_capture_frame(frame, rect)
                    if crop_frame is not None:
                        cn = regions["catch_name"]
                        rel_cn = (
                            max(0, cn[0] - rect[0]),
                            max(0, cn[1] - rect[1]),
                            min(rect[2] - max(0, cn[0] - rect[0]), cn[2]),
                            min(rect[3] - max(0, cn[1] - rect[1]), cn[3]),
                        )
                        self._staged_deferred_crops.append(
                            DeferredBannerCrop(
                                frame_id=f"{frame.frame_id}|{roi.name}",
                                captured_at=frame.captured_at,
                                captured_monotonic=float(frame.captured_monotonic if frame.captured_monotonic is not None else time.monotonic()),
                                enqueued_at=float(frame.captured_monotonic if frame.captured_monotonic is not None else time.monotonic()),
                                anchor_name=roi.name,
                                source_roi=rect,
                                frame_size=(frame.width, frame.height),
                                viewport=frame.scene_rect or (0, 0, frame.width, frame.height),
                                name_roi_rel=rel_cn,
                                crop_frame=crop_frame,
                                slot_epoch=self._slot_epochs.get(roi.name),
                                live_icon_vec=live_icon_vec,
                                reason="backlog_pressure" if backlog_pressure else "uncertain_ocr",
                            )
                        )
                        self._diag_deferred_enqueued += 1
            if self.local_name and ownership != PanelOwnership.LOCAL_PLAYER:
                _LOG.info("candidate frame=%s roi=%s identity=%s confidence=%s owner=%s",
                          frame.frame_id, rect, has_identity_evidence, ocr_confidence, ownership.value)
            metric_evidence = {}
            metric_regions = {
                key: field_roi.for_frame(frame) for key, field_roi in self.field_rois.items()
                if (key in {"stamina_before", "stamina_after"}
                    or key != "stamina_current")
            }
            if metric_regions and ocr_result is not None:
                try:
                    metrics = self.ocr.read(frame, VisionResult(True, 1.0, metric_regions))
                    metric_evidence = {"rois": metric_regions, "confidence": dict(metrics.field_confidence)}
                    ocr_texts = {key: value for key, value in metrics.texts.items()
                                 if key in metric_regions and metrics.field_confidence.get(key, 0) >= 0.8}
                except Exception as exc:
                    diagnostic = f"metric OCR unavailable: {exc}"
            elif not self.overlay_sampling and not action_text and local and has_identity_evidence:
                ocr_texts = self._calibrated_metrics(frame, metric_evidence)
            quantity = _reward_quantity(quantity_lines, ocr_texts, metric_regions)
            metric_evidence["quantity"] = quantity
            if quantity["status"] == "uncertain":
                ocr_texts = {k: v for k, v in ocr_texts.items() if k not in ("activity_quantity", "catch_count")}
            elif quantity["value"] is not None and not ocr_texts.get("catch_count"):
                ocr_texts = {**ocr_texts, "activity_quantity": str(quantity["value"])}
            extra_cand_meta = {
                "icon_verified": bool(icon_verified),
                "match_source": "icon_backup" if icon_backup_matched else None,
                "icon_backup": icon_backup_meta,
            }
            candidates.append((
                int(has_identity_evidence), int(changed), rect, changed, diagnostic,
                ocr_text, ocr_confidence, ocr_diagnostic, icon_key, icon_hash,
                icon_confidence, ocr_texts, ownership, ownership_evidence, metric_evidence,
                action_text, action_score, roi.name, extra_cand_meta,
            ))
            _LOG.debug("result_candidate frame=%s shape=%s name_roi=%s confidence=%s action=%s owner=%s provider=%s",
                       frame.frame_id, rect, regions["catch_name"], ocr_confidence, action_score,
                       ownership.value, ocr_diagnostic)

        if not candidates:
            for roi in active_rois:
                if roi.name not in self._frame_stationary_slots:
                    self._slot_slide_defer_counts.pop(roi.name, None)
                cache_entry = self._slot_ocr_cache.get(roi.name)
                cached_this_frame = bool(
                    cache_entry is not None
                    and frame.captured_monotonic is not None
                    and cache_entry[1] is not None
                    and (
                        (cache_entry[3] == "empty_nolines" and 0.0 <= frame.captured_monotonic - cache_entry[1] <= 0.25)
                        or (cache_entry[3] == "empty" and 0.0 <= frame.captured_monotonic - cache_entry[1] <= 0.20)
                        or (cache_entry[3] == "foreign" and 0.0 <= frame.captured_monotonic - cache_entry[1] <= 2.0)
                    )
                )
                if roi.name not in self._frame_stationary_slots and not cached_this_frame:
                    self._mark_slot_absent(roi.name, monotonic=frame.captured_monotonic)
                    self._slot_ocr_cache.pop(roi.name, None)
                    self._foreign_confirm_counts.pop(roi.name, None)
                prev_foreign = self._foreign_ribbons.get(roi.name)
                if prev_foreign is not None:
                    prev_key, prev_stamp, prev_absent = prev_foreign
                    expired = (
                        frame.captured_monotonic is not None
                        and prev_stamp is not None
                        and frame.captured_monotonic - prev_stamp > 5.0
                    )
                    if expired or prev_absent + 1 >= 2:
                        self._foreign_ribbons.pop(roi.name, None)
                    else:
                        self._foreign_ribbons[roi.name] = (prev_key, prev_stamp, prev_absent + 1)
            rect = active_rois[0].for_frame(frame)
            return CatchPanelFrame(
                frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
                panel_visible=False, panel_changed=False,
                diagnostic="no catch-result panel evidence in configured ROIs",
                ocr_diagnostic=getattr(self.ocr, "diagnostic", None),
                signal_evidence={},
                captured_monotonic=frame.captured_monotonic,
                result_presence="uncertain" if shaped_rois else "absent", shaped_rois=tuple(shaped_rois),
                shaped_anchors=tuple(shaped_anchors),
            )

        (
            _identity, _changed, rect, changed, diagnostic, ocr_text,
            ocr_confidence, ocr_diagnostic, icon_key, icon_hash,
            icon_confidence, ocr_texts, ownership, ownership_evidence, metric_evidence,
            action_text, action_score, anchor_name, extra_cand_meta,
        ) = max(candidates, key=lambda item: (item[0], item[12] == PanelOwnership.LOCAL_PLAYER,
                                               max(item[6] or 0, item[10] or 0), item[1]))
        visible = True
        def numeric(key: str) -> float | None:
            value = ocr_texts.get(key) if visible else None
            if value is None:
                return None
            try:
                if not value.strip().isascii() or not value.strip().isdecimal() or len(value.strip()) > 9:
                    return None
                number = int(value.strip())
                if not math.isfinite(number) or number < 0:
                    return None
                return number
            except (TypeError, ValueError):
                return None
        catch_count = numeric("catch_count")
        missing_metrics = tuple(
            key for key in ("stamina_before", "stamina_after", "food_item", "food_count", "catch_count")
            if not (ocr_texts.get(key) if key == "food_item" else numeric(key) is not None)
        )
        if missing_metrics:
            metric_diagnostic = "optional metrics unavailable: " + ", ".join(missing_metrics)
            diagnostic = f"{diagnostic}; {metric_diagnostic}" if diagnostic else metric_diagnostic
            if metric_diagnostic != self._last_metric_diagnostic:
                _LOG.info("catch_panel_%s", metric_diagnostic)
                self._last_metric_diagnostic = metric_diagnostic
        else:
            self._last_metric_diagnostic = None
        color = _average_color(frame, rect)
        sig_ev: dict[str, Any] = {
            "geometry": {"anchor": anchor_name, "roi": rect,
                         "viewport": frame.scene_rect or (0, 0, frame.width, frame.height),
                         "frame_size": (frame.width, frame.height)},
            "ocr": {
                "detected": bool(ocr_text), "confidence": float(ocr_confidence or 0.0),
                "provider": ocr_diagnostic or "ocr", "evidence": ocr_text,
            },
            "icon": {
                "detected": bool(icon_key or icon_hash or extra_cand_meta.get("icon_backup")),
                "confidence": float(icon_confidence or 0.0),
                "provider": (
                    "CatalogIconMatcher"
                    if extra_cand_meta.get("icon_backup")
                    else type(self.icon).__name__
                ),
                "evidence": {"key": icon_key, "hash": icon_hash},
            },
            "color": {
                "detected": bool(visible), "confidence": 0.25 if visible else 0.0,
                "provider": "average-pixel-color", "evidence": color,
                "diagnostic": "coarse ROI average; not identity by itself",
            },
            "quantity": metric_evidence["quantity"],
            "metrics": metric_evidence,
        }
        if extra_cand_meta.get("icon_verified"):
            sig_ev["icon_verified"] = True
        if extra_cand_meta.get("match_source"):
            sig_ev["match_source"] = extra_cand_meta["match_source"]
        if extra_cand_meta.get("icon_backup"):
            sig_ev["icon_backup"] = extra_cand_meta["icon_backup"]
        return CatchPanelFrame(
            frame_id=frame.frame_id, captured_at=frame.captured_at, roi=rect,
            panel_visible=visible, panel_changed=changed, diagnostic=diagnostic, ocr_diagnostic=ocr_diagnostic,
            ocr_text=ocr_text, ocr_confidence=ocr_confidence, icon_key=icon_key,
            icon_hash=icon_hash, icon_confidence=icon_confidence,
            stamina_before=numeric("stamina_before"), stamina_after=numeric("stamina_after"),
            food_item=ocr_texts.get("food_item") if visible else None,
            food_count=numeric("food_count"),
            catch_count=int(catch_count) if catch_count is not None else None,
            color=color,
            ownership=ownership, ownership_evidence=ownership_evidence,
            activity_action=action_text, activity_action_confidence=action_score,
            activity_quantity=numeric("activity_quantity"),
            captured_monotonic=frame.captured_monotonic, result_presence="candidate", shaped_rois=tuple(shaped_rois),
            anchor_name=anchor_name, shaped_anchors=tuple(shaped_anchors),
            signal_evidence=sig_ev,
        )

    def recheck_deferred_crop(self, crop: DeferredBannerCrop) -> CatchPanelFrame | None:
        """Run one full multi-variant re-OCR + icon-backup check on a buffered banner crop.

        Strictly fail-closed: rejects ANY guest layout cue, Line-2 actor, or
        ambiguous match, and never touches full-frame capture or disk.
        """
        identity_resolver = (
            self._result_identity if self.activity_identity_resolver else self.identity_resolver
        )
        if identity_resolver is None or self.ocr is None:
            return None
        vision = VisionResult(ui_visible=True, confidence=1.0, regions={"catch_name": crop.name_roi_rel})
        try:
            if callable(getattr(type(self.ocr), "read_banner", None)):
                if isinstance(self.ocr, OnnxOcrProvider) and type(self.ocr).read_banner is OnnxOcrProvider.read_banner:
                    result = self.ocr.read_banner(
                        crop.crop_frame,
                        vision,
                        lambda label: identity_resolver(_ribbon_name(label) or label),
                        primary_only=False,
                        max_variants=3,
                    )
                else:
                    result = self.ocr.read_banner(
                        crop.crop_frame,
                        vision,
                        lambda label: identity_resolver(_ribbon_name(label) or label),
                        primary_only=False,
                    )
            else:
                result = self.ocr.read(crop.crop_frame, vision)
        except Exception:
            return None

        upper_half = bool(getattr(self.ocr, "_last_read_banner_upper_half", False))
        subline = bool(getattr(self.ocr, "_last_read_banner_subline_ink", False))
        has_line2 = bool(getattr(self.ocr, "_last_read_banner_has_line2", False))
        if upper_half or subline or has_line2:
            return None

        raw_lines = result.lines.get("catch_name", ())
        panel_lines = tuple((_ribbon_name(lbl) or lbl, score) for lbl, score in raw_lines)
        ocr_text = _ribbon_name(result.get("catch_name"))
        ocr_conf = float(result.field_confidence.get("catch_name", result.confidence) or 0.0)
        if panel_lines:
            identities: dict[str, tuple[float, str]] = {}
            for lbl, sc in panel_lines:
                ident = None if activity_action(lbl) else identity_resolver(lbl)
                if ident:
                    k = ident if isinstance(ident, str) else normalize_ocr_text(lbl)
                    identities[k] = max(identities.get(k, (0.0, "")), (sc, lbl))
            if len(identities) == 1:
                ocr_conf, ocr_text = next(iter(identities.values()))
            elif len(identities) > 1:
                return None

        canonical = None
        has_text = bool(ocr_text and ocr_text.strip())
        if has_text and is_excluded_plant_stage_label(ocr_text):
            return None
        if has_text:
            try:
                canonical = identity_resolver(ocr_text.strip())
            except Exception:
                canonical = None
            has_text = bool(canonical)

        icon_rescued = False
        icon_backup_matched = False
        icon_backup_meta: dict[str, object] | None = None
        icon_conf: float = 0.0
        live_vec = crop.live_icon_vec
        if not has_text and self.icon_matcher is not None and live_vec is not None:
            probe_labels = [ocr_text.strip()] if (ocr_text and ocr_text.strip()) else []
            for pl_lbl, pl_sc in panel_lines:
                if pl_lbl and pl_lbl.strip() and pl_sc >= 0.72 and pl_lbl.strip() not in probe_labels:
                    probe_labels.append(pl_lbl.strip())
            cand_by_id: dict[str, str] = {}
            for res_fn in (self.identity_resolver, self.activity_identity_resolver):
                owner_obj = getattr(res_fn, "__self__", None)
                cand_fn = getattr(owner_obj, "candidate_catalog_matches", None) if owner_obj is not None else None
                if callable(cand_fn):
                    for p_lbl in probe_labels:
                        try:
                            for cid, cname in cand_fn(p_lbl):
                                cand_by_id.setdefault(cid, cname)
                        except Exception:
                            pass
            if cand_by_id:
                rescued_id, rescued_sim = self.icon_matcher.rescue_candidates(live_vec, tuple(cand_by_id.keys()))
                if rescued_id is not None:
                    canonical = rescued_id
                    ocr_text = cand_by_id[rescued_id]
                    has_text = True
                    icon_rescued = True
                    icon_conf = float(rescued_sim)
                    ocr_conf = max(ocr_conf, 0.88)

        actor_lines = self._actor_lines(result, panel_lines, ocr_text, identity_resolver)
        actor_labels = self._ribbon_actor_labels(actor_lines, identity_resolver)
        has_blocking_recheck_actor = any(
            (name in self.foreign_names) or (score >= 0.72)
            for name, score in actor_labels
        )

        if not has_text and not has_blocking_recheck_actor and len(panel_lines) <= 1 and self.icon_matcher is not None and live_vec is not None:
            self._ensure_icon_only_pool()
            matched_id, matched_sim, matched_margin = self.icon_matcher.match_icon_only(live_vec)
            matched_name = self.icon_matcher.canonical_name_for(matched_id) if matched_id else None
            if matched_id is not None and matched_name:
                canonical = matched_id
                ocr_text = matched_name
                has_text = True
                icon_rescued = True
                icon_backup_matched = True
                actor_labels = ()
                icon_conf = float(matched_sim)
                ocr_conf = max(ocr_conf, float(matched_sim))
                icon_backup_meta = {
                    "canonical_id": matched_id,
                    "similarity": round(float(matched_sim), 4),
                    "margin": round(float(matched_margin), 4),
                }

        if not has_text or not isinstance(canonical, str) or not canonical:
            return None

        vowel_repaired = bool(not icon_rescued and not self._is_exact_catalog_match(ocr_text))
        icon_verified = bool(icon_rescued)
        needs_icon_verify = bool(ocr_conf < 0.85 or (vowel_repaired and ocr_conf < 0.90))
        if self.icon_matcher is not None and live_vec is not None and not icon_rescued and (needs_icon_verify or actor_labels):
            icon_ok, icon_sim = self.icon_matcher.verify_candidate(live_vec, canonical)
            if icon_sim is not None:
                icon_conf = float(icon_sim)
            if needs_icon_verify and not icon_ok:
                return None
            if icon_ok and icon_sim is not None:
                icon_verified = True

        # Strict fail-closed ownership gate: no foreign/ambiguous actors allowed.
        if actor_labels:
            if not (icon_verified and not any(n in self.foreign_names for n, _ in actor_labels) and all(s < 0.80 for _, s in actor_labels)):
                return None
        min_conf = 0.72 if (not vowel_repaired or icon_verified) else 0.85
        if ocr_conf < min_conf:
            return None
        if self.ownership == PanelOwnership.FOREIGN_PLAYER:
            return None

        is_gather_row = False
        if self.activity_identity_resolver is not None:
            try:
                act_match = self.activity_identity_resolver(ocr_text.strip())
                fauna_match = self.identity_resolver(ocr_text.strip()) if self.identity_resolver else None
                is_gather_row = bool(act_match) and not bool(fauna_match)
            except Exception:
                is_gather_row = False
        kind = "gather" if is_gather_row else "fauna"
        match_source = "backlog_reocr_icon_backup" if icon_backup_matched else "backlog_reocr"
        quantity = _reward_quantity((*raw_lines, (result.get("catch_name"), ocr_conf)), {}, {})
        sig_ev: dict[str, Any] = {
            "geometry": {
                "anchor": crop.anchor_name,
                "roi": crop.source_roi,
                "viewport": crop.viewport,
                "frame_size": crop.frame_size,
            },
            "ocr": {
                "detected": True,
                "confidence": ocr_conf,
                "provider": result.diagnostic or "deferred-reocr",
                "evidence": ocr_text,
            },
            "icon": {
                "detected": bool(icon_verified or icon_backup_matched),
                "confidence": icon_conf,
                "provider": "CatalogIconMatcher" if (icon_verified or icon_backup_matched) else type(self.icon).__name__,
                "evidence": {"key": None, "hash": None},
            },
            "quantity": quantity,
            "metrics": {"quantity": quantity},
            "match_source": match_source,
            "deferred_reason": crop.reason,
        }
        if icon_verified:
            sig_ev["icon_verified"] = True
        if icon_backup_meta is not None:
            sig_ev["icon_backup"] = icon_backup_meta
        return CatchPanelFrame(
            frame_id=crop.frame_id,
            captured_at=crop.captured_at,
            roi=crop.source_roi,
            panel_visible=True,
            panel_changed=True,
            diagnostic=f"deferred_{match_source}",
            ocr_diagnostic=result.diagnostic,
            ocr_text=ocr_text,
            ocr_confidence=ocr_conf,
            icon_confidence=icon_conf,
            ownership=PanelOwnership.LOCAL_PLAYER,
            ownership_evidence=f"single-line local {kind} ribbon ({match_source}) on gameplay HUD in ROI {crop.source_roi}",
            activity_quantity=quantity["value"] if quantity["status"] == "observed" else None,
            captured_monotonic=crop.captured_monotonic,
            result_presence="candidate",
            anchor_name=crop.anchor_name,
            signal_evidence=sig_ev,
        )

    def _calibrated_metrics(self, frame, evidence):
        """Read independently validated numeric crops on the anchored stamina gauge."""
        if not _supports_reward_ribbon(frame):
            return {}
        gauge_rect = _RIBBON_ROIS["gauge"].for_frame(frame)
        gauge = _bgr(frame, gauge_rect)
        if (gauge.min(axis=2) > 190).mean() < 0.08:
            return {}
        regions = {key: _RIBBON_ROIS[key].for_frame(frame) for key in ("stamina_after", "food_count")}
        try:
            result = self.ocr.read(frame, VisionResult(True, 1.0, regions))
        except Exception:
            return {}
        evidence.update(rois=regions, confidence=dict(result.field_confidence), gauge=gauge_rect)
        return {key: result.get(key) for key in regions
                if result.field_confidence.get(key, 0) >= .90 and (result.get(key) or "").isdecimal()}

    def _pair_stamina(self, frame: CaptureFrame, panel: CatchPanelFrame) -> CatchPanelFrame:
        baseline = self._stamina_baseline
        self._stamina_baseline = None
        metrics = panel.signal_evidence.get("metrics", {})
        rois = metrics.get("rois", {})
        scores = metrics.get("confidence", {})
        after = panel.stamina_after
        if (panel.ownership == PanelOwnership.LOCAL_PLAYER
                and panel.stamina_before is not None and after is not None
                and _separate_rois(rois.get("stamina_before"), rois.get("stamina_after"))
                and min(scores.get("stamina_before", 0), scores.get("stamina_after", 0)) >= .90):
            return replace(panel, stamina_evidence={
                "method": "paired_result_fields", "before": panel.stamina_before, "after": after,
                "before_frame": frame.frame_id, "after_frame": panel.frame_id,
                "source_frame": frame.frame_id,
                "before_roi": rois["stamina_before"], "after_roi": rois["stamina_after"],
                "before_confidence": scores["stamina_before"], "after_confidence": scores["stamina_after"],
            })

        # The desktop HUD adapter owns the calibrated gauge, including on a
        # reward frame. Never read it again for every empty row in a batch.
        if self.overlay_sampling and "stamina_current" not in self.field_rois:
            return panel
        if frame.captured_monotonic is None or frame.payload is None or frame.pixel_format != "BGRA32":
            return panel
        current = self.field_rois.get("stamina_current")
        if current is None:
            if not _supports_reward_ribbon(frame):
                return panel
            gauge_rect = _RIBBON_ROIS["gauge"].for_frame(frame)
            if (_bgr(frame, gauge_rect).min(axis=2) > 190).mean() < .08:
                return panel
            current = _RIBBON_ROIS["stamina_after"]
        rect = current.for_frame(frame)
        if panel.result_presence == "absent" or panel.ownership == PanelOwnership.LOCAL_PLAYER:
            if after is None or rois.get("stamina_after") != rect or scores.get("stamina_after", 0) < .90:
                try:
                    result = self.ocr.read(frame, VisionResult(True, 1.0, {"stamina_current": rect}))
                    value = (result.get("stamina_current") or "").strip()
                    after = int(value) if (value.isascii() and value.isdecimal() and len(value) <= 6
                                           and result.field_confidence.get("stamina_current", 0) >= .90) else None
                except Exception:
                    after = None
            if after is None:
                return panel
            if panel.result_presence == "absent":
                self._stamina_baseline = (frame.frame_id, frame.captured_monotonic, rect, after)
            elif baseline and panel.ownership == PanelOwnership.LOCAL_PLAYER:
                previous_id, previous_time, previous_rect, before = baseline
                if (previous_id != frame.frame_id and previous_rect == rect
                        and 0 < frame.captured_monotonic - previous_time <= .8 and before - after in (1, 2)):
                    return replace(panel, stamina_before=before, stamina_after=after, stamina_evidence={
                        "method": "adjacent_hud_frames", "before": before, "after": after,
                        "before_frame": previous_id, "after_frame": panel.frame_id,
                        "source_frame": frame.frame_id,
                        "before_roi": previous_rect, "after_roi": rect,
                    })
        return panel

    def has_confirmed_result_panel(self, frame: CaptureFrame, _hud_roi: tuple[int, int, int, int] | None = None) -> bool:
        """Reserve a scored reward row during replay, even if its name is unresolved.

        A standalone shape probe without a scored row still requires identity.
        Neither condition establishes a local catch.
        """

        if self._result_lane is not None and self._result_lane[0] is frame:
            return self._result_lane[1]
        panel = self._observe_panel(frame)
        return bool(
            panel.panel_visible
            and (panel.ocr_text or panel.icon_key or panel.icon_hash)
        )


class TesseractOcrProvider(OcrProvider):
    """Optional ROI OCR adapter using installed Pillow + pytesseract only."""

    def __init__(self) -> None:
        try:
            from PIL import Image  # type: ignore
            import pytesseract  # type: ignore
        except ImportError as exc:
            raise OcrUnavailable("OCR unavailable: install Pillow and pytesseract, then install Tesseract") from exc
        command = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
        if not command:
            local_candidates = (
                Path(__file__).resolve().parent.parent / "tools" / "tesseract" / "tesseract.exe",
                Path(__file__).resolve().parent.parent / ".ocr-venv" / "tesseract.exe",
            )
            command = next((str(path) for path in local_candidates if path.exists()), None)
        if not command:
            raise OcrUnavailable("OCR unavailable: Tesseract executable is not on PATH; see setup_ocr.ps1")
        self._image = Image
        self._pytesseract = pytesseract
        self._pytesseract.pytesseract.tesseract_cmd = command
        languages = set(self._pytesseract.get_languages(config=""))
        self._language = os.environ.get("TESSERACT_LANG") or ("vie+eng" if "vie" in languages else "eng")

    def read(self, frame: CaptureFrame, vision: VisionResult) -> OcrResult:
        if frame.payload is None or frame.pixel_format != "BGRA32":
            raise OcrUnavailable("OCR unavailable: frame has no supported BGRA32 pixels")
        stride = frame.stride or frame.width * 4
        image = self._image.frombuffer(
            "RGBA", (frame.width, frame.height), frame.payload, "raw", "BGRA", stride, 1
        )
        texts: dict[str, str] = {}
        confidences: list[float] = []
        for name, (x, y, width, height) in vision.regions.items():
            crop = image.crop((x, y, x + width, y + height))
            data = self._pytesseract.image_to_data(
                crop, lang=self._language, config="--psm 7", output_type=self._pytesseract.Output.DICT
            )
            words = [text.strip() for text in data.get("text", []) if text.strip()]
            if words:
                texts[name] = " ".join(words)
            for raw_conf in data.get("conf", []):
                try:
                    confidence = float(raw_conf)
                except (TypeError, ValueError):
                    continue
                if confidence >= 0:
                    confidences.append(confidence / 100.0)
        return OcrResult(texts=texts, confidence=sum(confidences) / len(confidences) if confidences else 0.0)


def observe_once(
    capture: CaptureProvider,
    vision: VisionProvider,
    ocr: OcrProvider | None = None,
):
    """Run exactly one read-only observation through the existing observer."""

    return FishingObserver(capture, vision, ocr or optional_ocr_provider()).observe()


def _parse_roi(value: str) -> RegionOfInterest:
    try:
        name, coords = value.split("=", 1)
        rect = tuple(int(item.strip()) for item in coords.split(","))
    except (ValueError, TypeError) as exc:
        raise argparse.ArgumentTypeError("ROI must be name=x,y,width,height") from exc
    if len(rect) != 4:
        raise argparse.ArgumentTypeError("ROI must be name=x,y,width,height")
    try:
        return RegionOfInterest(name.strip(), rect)  # type: ignore[arg-type]
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parse_hwnd(value: str) -> int:
    try:
        parsed = int(value, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("HWND must be decimal or 0x-prefixed") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("HWND must be positive")
    return parsed


def _parse_rect(value: str) -> tuple[int, int, int, int]:
    try:
        rect = tuple(int(item.strip()) for item in value.split(","))
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError("ROI must be x,y,width,height") from exc
    if len(rect) != 4 or rect[2] <= 0 or rect[3] <= 0 or rect[0] < 0 or rect[1] < 0:
        raise argparse.ArgumentTypeError("ROI must be x,y,width,height with positive dimensions")
    return rect  # type: ignore[return-value]


def _configure_console_output() -> None:
    """Keep Vietnamese catalog receipts printable on legacy Windows consoles."""

    try:
        encoding = (getattr(sys.stdout, "encoding", None) or "").casefold().replace("-", "")
        if encoding not in {"utf8", "utf8sig"}:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError, ValueError):
        # Embedded hosts and StringIO test doubles may not expose reconfigure.
        pass


class _OneShotGameplayCapture(WindowsWindowCaptureProvider):
    """Apply the desktop's foreground and surface guards to every CLI mode."""

    def capture_background_frame(self, window_handle: int, *, streamer_safe: bool = False) -> CaptureFrame | None:
        """Strictly read-only one-shot client-area capture for an unfocused or streamer-masked window.

        Used only for background UID discovery / explicit ``Quét lại UID``. When
        ``streamer_safe=True``, checks ``IsHungAppWindow`` and captures directly via
        ``PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT)`` so the Streamer Mode UID
        cover never needs to hide or flicker.
        """
        handle = int(window_handle)
        if handle <= 0:
            return None
        if streamer_safe and hasattr(self._backend, "capture_streamer_safe_uid"):
            width, height, payload = self._backend.capture_streamer_safe_uid(handle)
        else:
            if hasattr(self._backend, "is_window_hung") and self._backend.is_window_hung(handle):
                raise WindowCaptureError("target window is hung (IsHungAppWindow); skipping background UID capture")
            width, height, payload = self._backend.capture(handle)
        if width <= 0 or height <= 0 or not payload:
            return None
        self._sequence += 1
        captured_at = datetime.now(timezone.utc)
        captured_mono = self._monotonic()
        return CaptureFrame(
            frame_id=f"bg-uid-{self._sequence}",
            captured_at=captured_at,
            width=width,
            height=height,
            payload=payload,
            pixel_format="BGRA32",
            stride=width * 4,
            scene_rect=_scene_rect(width, height, payload),
            captured_monotonic=captured_mono,
        )

    def capture(self) -> CaptureFrame:
        from .overlay import ForegroundTargetValidator

        validator = ForegroundTargetValidator(title_contains=self.title_contains, window_handle=self.window_handle)
        target = validator.validate()
        if target is None:
            raise WindowCaptureError("main PetitPlanet window is not in the foreground")
        self.window_handle = target.hwnd
        frame = super().capture()
        if validator.validate() != target:
            raise WindowCaptureError("foreground changed during capture")
        gate = GameplaySurfaceGate()
        batch = self.last_captured_frames
        start = len(batch)
        for candidate in reversed(batch):
            cutoff = self.gameplay_blocked_at
            if (cutoff is not None and (candidate.captured_monotonic is None
                                        or candidate.captured_monotonic <= cutoff)) or not gate.is_gameplay(candidate):
                break
            start -= 1
        self._last_captured_frames = batch[start:]
        if not self._last_captured_frames:
            raise WindowCaptureError("main gameplay controls are not visible")
        return frame


def main(argv: Sequence[str] | None = None) -> int:
    _configure_console_output()
    parser = argparse.ArgumentParser(description="One-shot read-only Petit Planet observation")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--title", default="PetitPlanet", help="visible window title or unambiguous substring")
    target.add_argument("--hwnd", type=_parse_hwnd, help="explicit Windows HWND (decimal or 0x-prefixed)")
    parser.add_argument(
        "--roi", action="append", type=_parse_roi, default=[], help="semantic ROI: name=x,y,width,height"
    )
    parser.add_argument(
        "--catch-panel", action="store_true",
        help="read one catch-result panel ROI and print observation_status (read-only)",
    )
    parser.add_argument(
        "--current-fish", action="store_true",
        help="read the independent lower-left current-fish HUD ROI (read-only)",
    )
    parser.add_argument(
        "--catch-panel-roi", type=_parse_rect, default=DEFAULT_CATCH_PANEL_ROI,
        help="catch panel ROI at 1920x1080 reference coordinates (default: lower-left result lane)",
    )
    parser.add_argument("--database", type=Path, help="custom read-only SQLite catalog; defaults to the packaged catalog")
    parser.add_argument("--ocr-language", default=DEFAULT_LANGUAGE, help="requested BCP-47 OCR language (default: vi-VN)")
    parser.add_argument("--ocr-diagnostics", action="store_true", help="print local OCR provider and language status, then exit")
    args = parser.parse_args(argv)
    select_ocr = catch_panel_ocr_provider if (args.catch_panel or args.current_fish) else optional_ocr_provider
    ocr = select_ocr(args.ocr_language)
    if args.ocr_diagnostics:
        print(ocr.diagnostic)
        return int(isinstance(ocr, UnavailableOcrProvider))
    capture = _OneShotGameplayCapture(title_contains=args.title, window_handle=args.hwnd, foreground_only=True)
    if args.catch_panel:
        from .database import LocalDatabase
        from .catch_panel import CatchPanelRecognizer

        try:
            with capture, LocalDatabase.open_catalog(args.database) as database:
                frame = capture.capture()
                panel_rois = (
                    default_catch_panel_rois()
                    if tuple(args.catch_panel_roi) == tuple(DEFAULT_CATCH_PANEL_ROI)
                    else (RegionOfInterest("catch_result_panel", args.catch_panel_roi, reference_size=DEFAULT_REFERENCE_SIZE),)
                )
                recognizer = CatchPanelRecognizer(database)
                panel_adapter = LiveCatchPanelAdapter(
                    capture,
                    panel_rois,
                    ocr=ocr,
                    identity_resolver=recognizer.resolve_catalog_id,
                    local_name="LongLeo", foreign_names=("Cloud",),
                )
                selected_panel = None
                event = None
                replay_frames = capture.last_captured_frames or (frame,)
                for replay_frame in replay_frames:
                    candidate_panel = panel_adapter.observe(replay_frame)
                    candidate_event = recognizer.recognize(candidate_panel)
                    if candidate_event is not None:
                        selected_panel = candidate_panel
                        event = candidate_event
                        if candidate_event.observation_status == "recognized":
                            break
                panel = selected_panel or panel_adapter.observe(frame)
                timing = capture.capture_diagnostics
        except (WindowCaptureError, sqlite3.Error) as exc:
            print("observation_status=not_observed")
            print(f"diagnostic={exc}")
            return 1
        print(f"observation_status={event.observation_status if event else 'not_observed'}")
        print(f"capture=windows-graphics-capture hwnd=0x{capture.active_window_handle:X} frame={frame.width}x{frame.height} roi={panel.roi}")
        print(
            "capture_timing="
            f"count={timing['capture_count']} last_ms={timing['last_capture_ms']:.2f} "
            f"frame_timestamp={timing['last_frame_timestamp']} stream_active={timing['stream_active']}"
        )
        print(f"ocr={panel.ocr_diagnostic}")
        print(f"confidence={event.confidence if event else 0.0:.2%}")
        if event and event.diagnostics:
            print(f"diagnostic={event.diagnostics}")
        if panel.ocr_text:
            print(f"observed_text={panel.ocr_text}")
        if event and event.observation_status == "recognized":
            print(f"canonical_id={event.canonical_id}")
            print(f"canonical_name={event.canonical_name}")
            print(f"matched_alias={event.matched_alias or ''}")
            print(f"category={event.category}")
        return 0
    if args.current_fish:
        from .database import LocalDatabase
        from .catch_panel import CatchPanelRecognizer

        try:
            with capture, LocalDatabase.open_catalog(args.database) as database:
                frame = capture.capture()
                recognizer = CatchPanelRecognizer(database)
                adapter = LiveCurrentFishAdapter(
                    capture,
                    RegionOfInterest("current_fish", DEFAULT_CURRENT_FISH_ROI, reference_size=DEFAULT_REFERENCE_SIZE),
                    ocr=ocr,
                    catalog_resolver=recognizer.resolve_catalog_name,
                )
                target = adapter.observe(frame)
        except (WindowCaptureError, sqlite3.Error) as exc:
            print("current_fish_status=not_observed")
            print(f"diagnostic={exc}")
            return 1
        print(f"current_fish_status={'recognized' if target.display_name else ('visible' if target.hud_visible else 'not_observed')}")
        print(f"capture=windows-graphics-capture hwnd=0x{capture.active_window_handle:X} frame={frame.width}x{frame.height} roi={target.roi}")
        print(f"ocr={target.ocr_diagnostic}")
        print(f"confidence={target.confidence:.2%}")
        print(f"diagnostic={target.diagnostic or 'current-fish canonical catalog match'}")
        if target.observed_name:
            print(f"observed_text={target.observed_name}")
        if target.display_name:
            print(f"current_fish={target.display_name}")
        return 0
    with capture:
        observation = observe_once(capture, RoiVisionProvider(args.roi), ocr)
    print(f"status={observation.status.value} confidence={observation.confidence:.0%}")
    print(observation.message)
    if observation.current_fish:
        print(f"fish={observation.current_fish}")
    return 0


__all__ = [
    "OcrUnavailable",
    "ROI",
    "RegionOfInterest",
    "Roi",
    "RoiVisionProvider",
    "TesseractOcrProvider",
    "WindowsNativeOcrProvider",
    "UnavailableOcrProvider",
    "WindowCaptureBackend",
    "WindowCaptureError",
    "PanelAppearanceDetector",
    "GameplaySurfaceEvidence",
    "ToolIconEvidence",
    "ToolHudIconDetector",
    "GameplaySurfaceGate",
    "CurrentFishFrame",
    "LiveCurrentFishAdapter",
    "UidObservation",
    "LiveUidAdapter",
    "NameAnchorOwnershipResolver",
    "BannerCandidate",
    "LiveCatchPanelAdapter",
    "WindowsCaptureProvider",
    "WindowsWindowCaptureProvider",
    "observe_once",
    "optional_ocr_provider",
    "DEFAULT_CATCH_PANEL_ROI",
    "DEFAULT_CURRENT_FISH_ROI",
    "DEFAULT_UID_ROI",
    "DEFAULT_UID_REFERENCE_SIZE",
    "DEFAULT_REFERENCE_SIZE",
    "DEFAULT_TOP_RIGHT_CATCH_PANEL_ROI",
    "DEFAULT_TOP_RIGHT_REFERENCE_SIZE",
    "DEFAULT_CAPTURE_RING_SIZE",
    "default_catch_panel_rois",
    "default_uid_roi",
    "parse_uid_text",
]


if __name__ == "__main__":
    raise SystemExit(main())
