# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""100% Read-Only Backpack Scanner (Stage 1) — multi-resolution, 15-language-independent.

Operates purely on supplied frames/images (never sends input, never reads game
memory, never modifies game files or the packaged catalog):

1. **Panel & 3-Tab Detection**: segments the cream backpack panel and classifies
   the active right-side tab (``consumables``, ``farming_materials``,
   ``creatures``) purely from visual geometry & dark-brown active pill state
   (works identically across all 15 in-game languages and resolutions).
2. **4-Column Circular Grid Extraction**: adapts to Unity ``CanvasScaler Expand``
   scaling and automatically excludes top/bottom half-cut scrolled rows.
3. **3-Region Slot Decomposition**:
   - Icon core: CIE-LAB spatial grid + HSV hue + luminance gradient matched
     against tab-scoped verified catalog PNG icons (``assets/icons/``).
   - Top-left badge: sparkle/star count (``0..3``) + disc quality tier kept
     strictly separate from item artwork color.
   - Bottom-right quantity: blank fast-path (``= 1``) + crisp dark-ink digit
     reader (PP-OCRv5 rec-only when available, with a pure-NumPy fallback).
4. **2-Phase Sequence Stitching**:
   - Phase 1: FFT vertical phase correlation (``delta_y``) for live scrolling.
   - Phase 2: Row-signature overlap alignment for discrete static page captures,
     preventing duplicates and flagging scroll gaps fail-closed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import time
from typing import Any, Mapping, Sequence

try:
    import numpy as np
    from PIL import Image
    _CV_DEPS_AVAILABLE = True
except ImportError:  # pragma: no cover - bare clean-install venvs
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    _CV_DEPS_AVAILABLE = False

from .assets import resolve_asset_root, resolve_entity_icon
from .database import BUNDLED_CATALOG, LocalDatabase
from .i18n import DEFAULT_LANGUAGE, normalize_language, resolve_localized_entity_name


BACKPACK_TAB_ORDER: tuple[str, ...] = (
    "consumables",
    "farming_materials",
    "creatures",
    "other_tab_3",
    "other_tab_4",
    "other_tab_5",
)
PRIMARY_BACKPACK_TABS: tuple[str, ...] = ("consumables", "farming_materials", "creatures")

TAB_CATALOG_DOMAINS: Mapping[str, tuple[str, ...]] = {
    "consumables": ("recipes", "furniture"),
    "farming_materials": ("crops", "flowers", "materials", "wood", "fruits", "shells", "trees"),
    "creatures": ("fish", "shore_creatures", "insects"),
}

# Canonical normalized ratios measured relative to detected backpack panel (pw, ph).
_CANONICAL_TAB_Y_REL: tuple[float, ...] = (0.3837, 0.4500, 0.5163, 0.5826, 0.6489, 0.7152)
_CANONICAL_COL_X_REL: tuple[float, ...] = (0.1586, 0.3271, 0.4989, 0.6725)
_CANONICAL_SLOT_D_W_REL: float = 0.1410
_CANONICAL_ROW_PITCH_H_REL: float = 0.0786

_DESC_WORK_SIZE = 48
_LAB_GRID_N = 8
_HUE_BINS = 12
_DESC_DIM = (_LAB_GRID_N * _LAB_GRID_N * 3) + (_LAB_GRID_N * _LAB_GRID_N) + _HUE_BINS  # 268 floats


@dataclass(frozen=True, slots=True)
class BackpackPanelDetection:
    """Detected backpack panel rectangle and active tab classification."""

    bbox: tuple[int, int, int, int]  # (x, y, width, height)
    tab: str
    tab_index: int
    tab_score: float
    grid_y_bounds: tuple[int, int]
    slot_diameter: float
    row_pitch: float


@dataclass(frozen=True, slots=True)
class BackpackSlotScan:
    """One decomposed circular slot from a backpack page."""

    row_index: int
    col_index: int
    center: tuple[int, int]
    radius: int
    tab: str
    canonical_id: str | None
    display_name: str | None
    quantity: int
    quantity_source: str  # implicit_blank | ocr_digits | template_digits | fallback_1
    badge_stars: int
    disc_tier: str  # gold | purple | blue | neutral
    confidence: float
    top1_score: float
    margin: float
    needs_review: bool
    top_candidates: tuple[tuple[str, float], ...] = ()
    descriptor: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class BackpackRowScan:
    """One complete (unclipped) 4-column row of backpack slots."""

    row_index: int
    center_y: int
    slots: tuple[BackpackSlotScan, ...]
    signature: Any = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class BackpackPageScan:
    """Complete read-only scan output for a single backpack page/frame."""

    panel: BackpackPanelDetection
    rows: tuple[BackpackRowScan, ...]
    clipped_rows_skipped: int
    elapsed_ms: float
    source_label: str = ""
    grid_strip_gray: Any = field(default=None, repr=False, compare=False)

    @property
    def slots(self) -> tuple[BackpackSlotScan, ...]:
        return tuple(slot for row in self.rows for slot in row.slots)

    @property
    def matched_count(self) -> int:
        return sum(1 for slot in self.slots if not slot.needs_review and slot.canonical_id is not None)

    @property
    def needs_review_count(self) -> int:
        return sum(1 for slot in self.slots if slot.needs_review or slot.canonical_id is None)


@dataclass(frozen=True, slots=True)
class PageTransitionAudit:
    """Audit record for stitching page[i-1] -> page[i]."""

    from_page: int
    to_page: int
    overlap_rows: int
    overlap_similarity: float
    phase_delta_y_px: float | None
    phase_response: float | None
    duplicate_page: bool
    gap_warning: bool


@dataclass(frozen=True, slots=True)
class BackpackTabStitchResult:
    """Deduplicated multi-page inventory result for one backpack tab."""

    tab: str
    page_count: int
    unique_rows: tuple[BackpackRowScan, ...]
    unique_slots: tuple[BackpackSlotScan, ...]
    transitions: tuple[PageTransitionAudit, ...]
    duplicate_rows_removed: int
    gap_warnings: int
    matched_slots: int
    needs_review_slots: int
    total_elapsed_ms: float


def _to_rgb_array(image: Any) -> "np.ndarray":
    """Convert PIL.Image, NumPy array, path, or BGRA32 CaptureFrame to HxWx3 uint8 RGB."""
    if not _CV_DEPS_AVAILABLE:
        raise RuntimeError("Backpack scanner requires numpy and Pillow")
    if isinstance(image, (str, Path)):
        with Image.open(image) as opened:
            return np.asarray(opened.convert("RGB"), dtype=np.uint8)
    if isinstance(image, Image.Image):
        return np.asarray(image.convert("RGB"), dtype=np.uint8)
    if isinstance(image, np.ndarray):
        if image.ndim == 3 and image.shape[2] == 3:
            return image.astype(np.uint8, copy=False)
        if image.ndim == 3 and image.shape[2] == 4:
            return image[:, :, :3].astype(np.uint8, copy=False)
        raise ValueError(f"unsupported ndarray shape for RGB image: {image.shape}")
    payload = getattr(image, "payload", None)
    if payload is not None and getattr(image, "pixel_format", None) == "BGRA32":
        fw = int(getattr(image, "width", 0))
        fh = int(getattr(image, "height", 0))
        stride = int(getattr(image, "stride", None) or (fw * 4))
        buf = np.frombuffer(payload, dtype=np.uint8)
        rows = np.lib.stride_tricks.as_strided(buf, shape=(fh, fw, 4), strides=(stride, 4, 1))
        return np.ascontiguousarray(rows[:, :, 2::-1])
    raise TypeError(f"unsupported image input type: {type(image)!r}")


def _rgb_to_lab_approx(rgb_u8: np.ndarray) -> np.ndarray:
    """Fast vectorized sRGB uint8 -> CIE-LAB float32 conversion (CPU, <0.2ms for 40x40)."""
    rgb = rgb_u8.astype(np.float32) / 255.0
    # sRGB linearize (piecewise approximation accurate to <0.5 dE)
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    # D65 XYZ normalized to reference white (0.95047, 1.0, 1.08883)
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    eps = 0.008856
    kappa = 7.787
    fx = np.where(x > eps, np.cbrt(np.maximum(x, 0.0)), kappa * x + 16.0 / 116.0)
    fy = np.where(y > eps, np.cbrt(np.maximum(y, 0.0)), kappa * y + 16.0 / 116.0)
    fz = np.where(z > eps, np.cbrt(np.maximum(z, 0.0)), kappa * z + 16.0 / 116.0)

    L = (116.0 * fy - 16.0) / 100.0  # [0, 1]
    a = (500.0 * (fx - fy)) / 128.0  # approx [-1, 1]
    b_ch = (200.0 * (fy - fz)) / 128.0  # approx [-1, 1]
    return np.stack((L, a, b_ch), axis=-1).astype(np.float32)


def _circular_mask(size: int, radius_frac: float = 0.44) -> np.ndarray:
    yy, xx = np.ogrid[:size, :size]
    c = (size - 1) / 2.0
    r = size * radius_frac
    return ((xx - c) ** 2 + (yy - c) ** 2) <= (r * r)


_WORK_CIRCLE_MASK = _circular_mask(_DESC_WORK_SIZE, 0.44) if _CV_DEPS_AVAILABLE else None


def _hue_hist_12(rgb_u8: np.ndarray, weights: np.ndarray) -> np.ndarray:
    """12-bin zero-mean saturation-weighted HSV hue histogram over weighted pixels."""
    rgb = rgb_u8.astype(np.float32) / 255.0
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin
    sat = np.where(cmax > 1e-4, delta / np.maximum(cmax, 1e-4), 0.0)
    valid = (weights > 0.22) & (delta > 0.06) & (sat > 0.12)
    if not np.any(valid):
        return np.zeros(_HUE_BINS, dtype=np.float32)
    rv, gv, bv = r[valid], g[valid], b[valid]
    dv = delta[valid]
    cmaxv = cmax[valid]
    wv = (sat[valid] * weights[valid]).astype(np.float32)
    hue = np.zeros_like(dv)
    mr = cmaxv == rv
    mg = (~mr) & (cmaxv == gv)
    mb = (~mr) & (~mg)
    hue[mr] = ((gv[mr] - bv[mr]) / dv[mr]) % 6.0
    hue[mg] = ((bv[mg] - rv[mg]) / dv[mg]) + 2.0
    hue[mb] = ((rv[mb] - gv[mb]) / dv[mb]) + 4.0
    bins = np.clip(((hue / 6.0) % 1.0 * _HUE_BINS).astype(np.int32), 0, _HUE_BINS - 1)
    hist = np.bincount(bins, weights=wv, minlength=_HUE_BINS).astype(np.float32)
    hist = hist - float(hist.mean())
    norm = float(np.linalg.norm(hist))
    return (hist / norm) if norm > 1e-6 else np.zeros(_HUE_BINS, dtype=np.float32)


def _compute_slot_descriptor_from_work(
    rgb_work: np.ndarray,
    fg_weights: np.ndarray,
) -> np.ndarray | None:
    """Compute a 268-float zero-mean L2-normalized LAB + silhouette + HSV descriptor."""
    w = (fg_weights.astype(np.float32) * _WORK_CIRCLE_MASK.astype(np.float32))
    if float(w.sum()) < 6.0:
        return None
    lab = _rgb_to_lab_approx(rgb_work)
    step = _DESC_WORK_SIZE // _LAB_GRID_N
    lab_grid = np.zeros((_LAB_GRID_N, _LAB_GRID_N, 3), dtype=np.float32)
    occ_grid = np.zeros((_LAB_GRID_N, _LAB_GRID_N), dtype=np.float32)
    for gy in range(_LAB_GRID_N):
        y0, y1 = gy * step, (gy + 1) * step
        for gx in range(_LAB_GRID_N):
            x0, x1 = gx * step, (gx + 1) * step
            cw = w[y0:y1, x0:x1]
            s = float(cw.sum())
            occ = min(1.0, s / (step * step * 0.52))
            occ_grid[gy, gx] = occ
            if s > 1e-4:
                mean_lab = (lab[y0:y1, x0:x1] * cw[:, :, None]).sum(axis=(0, 1)) / s
                lab_grid[gy, gx, 0] = (mean_lab[0] - 0.50) * occ
                lab_grid[gy, gx, 1] = mean_lab[1] * 1.60 * occ
                lab_grid[gy, gx, 2] = mean_lab[2] * 1.60 * occ

    lab_vec = lab_grid.reshape(-1)
    lab_vec = lab_vec - float(lab_vec.mean())
    ln = float(np.linalg.norm(lab_vec))
    if ln > 1e-6:
        lab_vec = lab_vec / ln

    occ_vec = occ_grid.reshape(-1)
    occ_vec = occ_vec - float(occ_vec.mean())
    on = float(np.linalg.norm(occ_vec))
    if on > 1e-6:
        occ_vec = occ_vec / on

    hue_vec = _hue_hist_12(rgb_work, w)

    # Zero-mean multi-cue blend: 52% spatial LAB + 25% spatial silhouette + 23% HSV hue
    combined = np.concatenate((lab_vec * 0.721, occ_vec * 0.500, hue_vec * 0.480)).astype(np.float32)
    cn = float(np.linalg.norm(combined))
    if cn <= 1e-6:
        return None
    return combined / cn


def extract_catalog_backpack_descriptor(icon_path: str | Path) -> np.ndarray | None:
    """Extract a 103-float descriptor from a transparent catalog PNG icon."""
    p = Path(icon_path)
    if not p.is_file():
        return None
    try:
        with Image.open(p) as opened:
            rgba = opened.convert("RGBA")
        arr = np.asarray(rgba, dtype=np.uint8)
        alpha = arr[:, :, 3] > 20
        ys, xs = np.nonzero(alpha)
        if len(xs) < 8:
            return None
        trimmed = rgba.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
        tw, th = trimmed.size
        target_art = round(_DESC_WORK_SIZE * 0.78)
        scale = min(target_art / max(1, tw), target_art / max(1, th))
        nw, nh = max(1, round(tw * scale)), max(1, round(th * scale))
        resized = trimmed.resize((nw, nh), Image.Resampling.BILINEAR)
        canvas = Image.new("RGBA", (_DESC_WORK_SIZE, _DESC_WORK_SIZE), (0, 0, 0, 0))
        ox = (_DESC_WORK_SIZE - nw) // 2
        oy = (_DESC_WORK_SIZE - nh) // 2
        canvas.paste(resized, (ox, oy))
        carr = np.asarray(canvas, dtype=np.uint8)
        fg_w = (carr[:, :, 3].astype(np.float32) / 255.0)
        return _compute_slot_descriptor_from_work(carr[:, :, :3], fg_w)
    except Exception:
        return None


def classify_disc_tier(rim_rgb: tuple[float, float, float]) -> str:
    """Classify the circular slot disc quality tier strictly from rim color."""
    r, g, b = rim_rgb
    # Gold/Yellow disc (e.g. R~205..235, G~165..205, B~55..135)
    if r >= 180 and g >= 140 and (r - b) >= 65 and (g - b) >= 40:
        return "gold"
    # Purple/Lavender disc (e.g. R~145..185, G~115..160, B~148..195, R & B both > G)
    if b >= 135 and r >= 130 and (b - g) >= 14 and (r - g) >= 10:
        return "purple"
    # Soft blue/cyan disc
    if b >= 150 and (b - r) >= 16:
        return "blue"
    return "neutral"


def extract_live_slot_descriptor(
    rgb: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
) -> tuple[np.ndarray | None, str, tuple[float, float, float]]:
    """Extract foreground-separated descriptor and disc quality tier for one circular slot."""
    h, w = rgb.shape[:2]
    r_crop = max(8, int(round(radius * 0.96)))
    x0, y0 = max(0, cx - r_crop), max(0, cy - r_crop)
    x1, y1 = min(w, cx + r_crop), min(h, cy + r_crop)
    if (x1 - x0) < 12 or (y1 - y0) < 12:
        return None, "neutral", (230.0, 225.0, 205.0)

    patch = rgb[y0:y1, x0:x1]
    # Estimate slot disc rim background color (ring 0.72r..0.92r)
    ph, pw = patch.shape[:2]
    yy, xx = np.ogrid[:ph, :pw]
    pcx, pcy = (pw - 1) / 2.0, (ph - 1) / 2.0
    dist_sq = (xx - pcx) ** 2 + (yy - pcy) ** 2
    ring = (dist_sq >= (r_crop * 0.72) ** 2) & (dist_sq <= (r_crop * 0.92) ** 2)
    if np.any(ring):
        rim_med = np.median(patch[ring].astype(np.float32), axis=0)
    else:
        rim_med = np.array([225.0, 220.0, 205.0], dtype=np.float32)
    rim_tuple = (float(rim_med[0]), float(rim_med[1]), float(rim_med[2]))
    disc_tier = classify_disc_tier(rim_tuple)

    # Resample patch to _DESC_WORK_SIZE x _DESC_WORK_SIZE using fast NumPy indexing
    ys = np.linspace(0, ph - 1, _DESC_WORK_SIZE).astype(np.intp)
    xs = np.linspace(0, pw - 1, _DESC_WORK_SIZE).astype(np.intp)
    work = patch[np.ix_(ys, xs)]

    # Subtract slot's own disc rim background AND cream panel background while
    # preserving inner artwork edges (handles orange/gold fish on gold discs cleanly).
    work_f = work.astype(np.float32)
    diff_rim = np.abs(work_f - rim_med[None, None, :]).sum(axis=2)
    cream_ref = np.array([234.0, 229.0, 206.0], dtype=np.float32)
    diff_cream = np.abs(work_f - cream_ref[None, None, :]).sum(axis=2)
    fg_dist = np.minimum(diff_rim, diff_cream)
    color_fg = np.clip((fg_dist - 22.0) / 50.0, 0.0, 1.0)
    # Local gradient preserves interior strokes even when item hue matches disc rim
    gray_w = 0.299 * work_f[:, :, 0] + 0.587 * work_f[:, :, 1] + 0.114 * work_f[:, :, 2]
    edge = np.hypot(
        np.abs(np.diff(gray_w, axis=1, prepend=gray_w[:, :1])),
        np.abs(np.diff(gray_w, axis=0, prepend=gray_w[:1, :])),
    )
    inner_core = _circular_mask(_DESC_WORK_SIZE, 0.34).astype(np.float32)
    edge_fg = np.clip((edge - 14.0) / 36.0, 0.0, 1.0) * inner_core
    fg_w = np.maximum(color_fg, edge_fg * 0.85)
    # Mask out the bottom-right quantity digits and top-left badge pips so they never distort icon match
    fg_w[int(_DESC_WORK_SIZE * 0.72):, int(_DESC_WORK_SIZE * 0.62):] *= 0.10
    fg_w[:int(_DESC_WORK_SIZE * 0.24), :int(_DESC_WORK_SIZE * 0.28)] *= 0.20

    desc = _compute_slot_descriptor_from_work(work, fg_w)
    return desc, disc_tier, rim_tuple


def detect_top_left_badge_stars(rgb: np.ndarray, cx: int, cy: int, radius: int) -> int:
    """Detect crisp bright 4-point star/sparkle pips (``0..3``) on the slot's top-left outer rim."""
    h, w = rgb.shape[:2]
    x0 = max(0, int(round(cx - radius * 1.12)))
    x1 = min(w, int(round(cx - radius * 0.24)))
    y0 = max(0, int(round(cy - radius * 1.12)))
    y1 = min(h, int(round(cy - radius * 0.24)))
    if (x1 - x0) < 6 or (y1 - y0) < 6:
        return 0
    roi = rgb[y0:y1, x0:x1].astype(np.int16)
    rh, rw = roi.shape[:2]
    # Strictly require pixels on/outside the top-left circular rim (dist >= 0.78*r)
    # so white artwork inside furniture/fish icons never triggers false star counts.
    yy, xx = np.ogrid[y0:y1, x0:x1]
    dist_sq = (xx - cx) ** 2 + (yy - cy) ** 2
    rim_zone = (dist_sq >= (radius * 0.78) ** 2) & (dist_sq <= (radius * 1.32) ** 2)

    r, g, b = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
    # Crisp white/silver sparkle pips: pure bright white (R,G,B >= 240, very low chroma |R-B|<=12)
    bright = rim_zone & (r >= 240) & (g >= 238) & (b >= 234) & (np.abs(r - b) <= 12)
    if int(bright.sum()) < 2:
        return 0

    visited = np.zeros_like(bright, dtype=bool)
    pips = 0
    max_pip = max(24, int((radius * 0.28) ** 2))
    for py in range(rh):
        for px in range(rw):
            if not bright[py, px] or visited[py, px]:
                continue
            stack = [(py, px)]
            visited[py, px] = True
            area = 0
            while stack:
                sy, sx = stack.pop()
                area += 1
                for ny, nx in ((sy - 1, sx), (sy + 1, sx), (sy, sx - 1), (sy, sx + 1)):
                    if 0 <= ny < rh and 0 <= nx < rw and bright[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            if 2 <= area <= max_pip:
                pips += 1
    return min(3, pips)


# Minimal 5x7 canonical digit bitmaps (0..9) for zero-dependency fallback reading.
_DIGIT_TEMPLATES_5X7: dict[str, tuple[str, ...]] = {
    "0": ("01110", "10001", "10011", "10101", "11001", "10001", "01110"),
    "1": ("00100", "01100", "00100", "00100", "00100", "00100", "01110"),
    "2": ("01110", "10001", "00001", "00110", "01000", "10000", "11111"),
    "3": ("11110", "00001", "00001", "01110", "00001", "00001", "11110"),
    "4": ("00010", "00110", "01010", "10010", "11111", "00010", "00010"),
    "5": ("11111", "10000", "11110", "00001", "00001", "10001", "01110"),
    "6": ("00110", "01000", "10000", "11110", "10001", "10001", "01110"),
    "7": ("11111", "00001", "00010", "00100", "01000", "01000", "01000"),
    "8": ("01110", "10001", "10001", "01110", "10001", "10001", "01110"),
    "9": ("01110", "10001", "10001", "01111", "00001", "00010", "01100"),
}
_DIGIT_ARRAYS: dict[str, Any] = (
    {
        d: np.array([[1.0 if ch == "1" else 0.0 for ch in row] for row in rows], dtype=np.float32)
        for d, rows in _DIGIT_TEMPLATES_5X7.items()
    }
    if _CV_DEPS_AVAILABLE
    else {}
)


def _read_digits_template_fallback(ink_mask: np.ndarray) -> int | None:
    """Lightweight pure-NumPy connected-component digit reader fallback (1..999)."""
    ys, xs = np.nonzero(ink_mask)
    if len(xs) < 6:
        return None
    sub = ink_mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    sh, sw = sub.shape
    if sh < 5 or sw < 3:
        return None
    # Split columns by blank vertical gaps into individual digits
    col_has = sub.any(axis=0)
    runs: list[tuple[int, int]] = []
    start = None
    for i, flag in enumerate(col_has):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if i - start >= 2:
                runs.append((start, i))
            start = None
    if start is not None and sw - start >= 2:
        runs.append((start, sw))
    if not runs or len(runs) > 3:
        return None
    digits: list[str] = []
    for c0, c1 in runs:
        glyph = sub[:, c0:c1]
        gys = np.nonzero(glyph.any(axis=1))[0]
        if len(gys) < 4:
            continue
        glyph = glyph[gys[0]:gys[-1] + 1, :]
        # Narrow thin stroke -> '1'
        if glyph.shape[1] <= max(2, round(glyph.shape[0] * 0.34)):
            digits.append("1")
            continue
        # Resample to 7x5
        ry = np.linspace(0, glyph.shape[0] - 1, 7).astype(np.intp)
        rx = np.linspace(0, glyph.shape[1] - 1, 5).astype(np.intp)
        sample = glyph[np.ix_(ry, rx)].astype(np.float32)
        best_d, best_score = "1", -1e9
        for d, tmpl in _DIGIT_ARRAYS.items():
            # IoU + pixel agreement
            inter = float(np.minimum(sample, tmpl).sum())
            union = float(np.maximum(sample, tmpl).sum())
            score = inter / max(1.0, union)
            if score > best_score:
                best_score, best_d = score, d
        digits.append(best_d)
    if not digits:
        return None
    val = int("".join(digits))
    return val if 1 <= val <= 999 else None


def read_slot_quantity(
    rgb: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    *,
    rec_engine: Any = None,
) -> tuple[int, str]:
    """Read bottom-right quantity digits (blank = 1) using ink-gate + optional PP-OCRv5 rec."""
    h, w = rgb.shape[:2]
    x0 = max(0, int(round(cx + radius * 0.18)))
    x1 = min(w, int(round(cx + radius * 1.18)))
    y0 = max(0, int(round(cy + radius * 0.36)))
    y1 = min(h, int(round(cy + radius * 1.12)))
    if (x1 - x0) < 8 or (y1 - y0) < 8:
        return 1, "implicit_blank"

    roi = rgb[y0:y1, x0:x1]
    r = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    b = roi[:, :, 2].astype(np.int16)
    # Petit Planet backpack quantities are dark-brown text (R~65..135, G~50..115, B~35..95)
    # anchored right at the lower-right rim, surrounded by warm cream/light outline.
    ink = (r <= 132) & (g <= 116) & (b <= 98) & ((r - b) >= 4) & ((r + g + b) >= 65)
    # Restrict to lower-right sub-zone where digits sit and drop dark artwork touching
    # the top or left boundary (real quantity digits sit on a cream halo away from top/left).
    rh, rw = ink.shape
    anchor_ink = ink[int(rh * 0.12):, int(rw * 0.12):].copy()
    ink_px = int(anchor_ink.sum())
    min_ink = max(6, int(round((radius / 32.0) ** 2 * 8)))
    if ink_px < min_ink:
        return 1, "implicit_blank"

    ah, aw = anchor_ink.shape
    visited = np.zeros_like(anchor_ink, dtype=bool)
    clean_ink = np.zeros_like(anchor_ink, dtype=bool)
    for py in range(ah):
        for px in range(aw):
            if not anchor_ink[py, px] or visited[py, px]:
                continue
            stack = [(py, px)]
            visited[py, px] = True
            comp: list[tuple[int, int]] = []
            touches_art = False
            while stack:
                sy, sx = stack.pop()
                comp.append((sy, sx))
                if sy == 0 or sx == 0:
                    touches_art = True
                for ny, nx in ((sy - 1, sx), (sy + 1, sx), (sy, sx - 1), (sy, sx + 1)):
                    if 0 <= ny < ah and 0 <= nx < aw and anchor_ink[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            # Keep digit strokes (not large artwork blobs touching top/left boundary)
            if not (touches_art and len(comp) > max(18, int(radius * 0.9))):
                for sy, sx in comp:
                    clean_ink[sy, sx] = True
    anchor_ink = clean_ink
    if int(anchor_ink.sum()) < min_ink:
        return 1, "implicit_blank"

    # Extract connected components in the lower-right anchor zone that look like digit strokes
    ys, xs = np.nonzero(anchor_ink)
    y_min, y_max = int(ys.min()), int(ys.max())
    x_min, x_max = int(xs.min()), int(xs.max())
    bh = y_max - y_min + 1
    bw = x_max - x_min + 1
    # Digit height is typically ~0.26..0.55 of slot radius (8..18px at r=32)
    if bh < max(5, int(radius * 0.18)) or bw < 3:
        return 1, "implicit_blank"
    # Verify surrounding cream/light halo so dark creature claws/tails aren't mistaken for digits
    ay0 = y0 + int(rh * 0.12)
    ax0 = x0 + int(rw * 0.12)
    hy0, hy1 = max(0, ay0 + y_min - 3), min(h, ay0 + y_max + 4)
    hx0, hx1 = max(0, ax0 + x_min - 3), min(w, ax0 + x_max + 4)
    halo_roi = rgb[hy0:hy1, hx0:hx1].astype(np.int16)
    light_halo = ((halo_roi[:, :, 0] >= 185) & (halo_roi[:, :, 1] >= 175) & (halo_roi[:, :, 2] >= 150)).mean()
    if float(light_halo) < 0.22:
        return 1, "implicit_blank"

    if rec_engine is not None:
        try:
            # Render crisp dark-strokes-on-white padded crop for ultra-fast PP-OCRv5 rec-only
            crop_ink = anchor_ink[y_min:y_max + 1, x_min:x_max + 1]
            # Also crop natural grayscale from halo_roi for cleaner anti-aliased strokes
            pad = max(4, int(round(radius * 0.15)))
            nat = rgb[max(0, ay0 + y_min - 2):min(h, ay0 + y_max + 3),
                      max(0, ax0 + x_min - 2):min(w, ax0 + x_max + 3)]
            pil_crop = Image.fromarray(nat, mode="RGB")
            # Upscale to ~36px height for sharp PP-OCRv5 rec
            scale = max(2.0, 36.0 / max(1, pil_crop.height))
            up = pil_crop.resize(
                (max(8, round(pil_crop.width * scale)), max(16, round(pil_crop.height * scale))),
                Image.Resampling.BICUBIC,
            )
            padded = Image.new("RGB", (up.width + 2 * pad, up.height + 2 * pad), (240, 235, 215))
            padded.paste(up, (pad, pad))
            res = rec_engine(padded, use_det=False, use_cls=False, use_rec=True)
            txts = getattr(res, "txts", None) or ()
            scores = getattr(res, "scores", None) or ()
            if txts:
                raw_txt = str(txts[0]).strip()
                conf = float(scores[0]) if scores else 0.0
                # Common single-char OCR digit confusions on tiny numerals
                cleaned = raw_txt.translate(str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "S": "5", "B": "8"}))
                digits = re.sub(r"[^0-9]", "", cleaned)
                if digits and conf >= 0.55:
                    val = int(digits)
                    # Reject spurious leading '1' from slot border artifact on 99-capped stacks (e.g. '199' -> 99)
                    if len(digits) == 3 and digits.startswith("1") and conf < 0.92:
                        val = int(digits[1:])
                    if 2 <= val <= 999:
                        return val, "ocr_digits"
                    if val == 1:
                        return 1, "ocr_digits"
        except Exception:
            pass

    fallback = _read_digits_template_fallback(anchor_ink)
    if fallback is not None and 2 <= fallback <= 999:
        return fallback, "template_digits"
    return 1, "fallback_1"


def detect_backpack_panel(image: Any) -> BackpackPanelDetection | None:
    """Detect the cream backpack panel and classify its active tab (language-independent)."""
    rgb = _to_rgb_array(image)
    h, w = rgb.shape[:2]
    if w < 320 or h < 240:
        return None
    arr = rgb.astype(np.int16)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]

    # Warm cream backpack panel paper: R~215..252, G~205..246, B~172..230, warm (R>B)
    cream = (
        (r >= 210) & (r <= 253)
        & (g >= 200) & (g <= 247)
        & (b >= 170) & (b <= 232)
        & ((r - b) >= 10) & ((r - b) <= 60)
        & ((r - g) >= -3) & ((r - g) <= 24)
    )

    col_frac = cream.mean(axis=0)
    # A full dense 4-column grid still leaves >=12% cream paper in the row gaps & header.
    # Morphologically bridge short dark item-column dips (<= 6% of frame width) so the
    # entire backpack card stays one contiguous horizontal span regardless of item density.
    in_run = col_frac >= 0.12
    bridge = max(12, int(round(w * 0.045)))
    closed = in_run.copy()
    idx_x = 0
    while idx_x < w:
        if closed[idx_x]:
            j = idx_x + 1
            while j < w and not closed[j] and (j - idx_x) <= bridge:
                j += 1
            if j < w and closed[j]:
                closed[idx_x:j] = True
            idx_x = j
        else:
            idx_x += 1

    runs: list[tuple[int, int]] = []
    start = None
    for x, flag in enumerate(closed):
        if flag and start is None:
            start = x
        elif not flag and start is not None:
            if (x - start) >= max(90, int(w * 0.14)):
                runs.append((start, x - 1))
            start = None
    if start is not None and (w - start) >= max(90, int(w * 0.14)):
        runs.append((start, w - 1))
    if not runs:
        return None

    # Prefer the rightmost valid vertical cream panel (backpack always docks on the right)
    best_bbox: tuple[int, int, int, int] | None = None
    for rx1, rx2 in reversed(runs):
        # Trim outer anti-aliased edge columns to exact cream boundary (>= 0.14 cream)
        while rx1 < rx2 and col_frac[rx1] < 0.14:
            rx1 += 1
        while rx2 > rx1 and col_frac[rx2] < 0.14:
            rx2 -= 1
        pw = rx2 - rx1 + 1
        row_frac = cream[:, rx1:rx2 + 1].mean(axis=1)
        ys = np.where(row_frac >= 0.12)[0]
        if len(ys) < 120:
            continue
        ry1, ry2 = int(ys[0]), int(ys[-1])
        ph = ry2 - ry1 + 1
        aspect = ph / max(1, pw)
        if pw >= 120 and ph >= 220 and 1.35 <= aspect <= 2.95:
            best_bbox = (rx1, ry1, pw, ph)
            break
    if best_bbox is None:
        return None

    x1, y1, pw, ph = best_bbox
    # Verify right-side tab strip and locate active dark-brown tab pill
    tx1 = x1 + int(round(pw * 0.83))
    tx2 = min(w, x1 + int(round(pw * 0.95)))
    if (tx2 - tx1) < 10:
        return None

    win_h = max(8, int(round(ph * 0.044)))
    best_idx = 0
    best_score = -1.0
    tab_scores: list[float] = []
    for idx, y_rel in enumerate(_CANONICAL_TAB_Y_REL):
        cy = y1 + int(round(y_rel * ph))
        ty0 = max(0, cy - win_h // 2)
        ty1 = min(h, cy + win_h // 2)
        if ty1 <= ty0:
            tab_scores.append(0.0)
            continue
        strip = arr[ty0:ty1, tx1:tx2]
        sr, sg, sb = strip[:, :, 0], strip[:, :, 1], strip[:, :, 2]
        dark_brown = (
            (sr >= 52) & (sr <= 138)
            & (sg >= 38) & (sg <= 118)
            & (sb >= 26) & (sb <= 98)
            & ((sr - sb) >= 8)
        )
        score = float(dark_brown.mean())
        tab_scores.append(score)
        if score > best_score:
            best_score = score
            best_idx = idx

    # Fail-closed: an open backpack panel ALWAYS has a prominent dark-brown active tab (>= 0.25 fill)
    if best_score < 0.22:
        return None

    grid_y_top = y1 + int(round(ph * 0.062))
    grid_y_bottom = y1 + int(round(ph * 0.992))
    slot_d = pw * _CANONICAL_SLOT_D_W_REL
    row_pitch = ph * _CANONICAL_ROW_PITCH_H_REL
    return BackpackPanelDetection(
        bbox=best_bbox,
        tab=BACKPACK_TAB_ORDER[best_idx],
        tab_index=best_idx,
        tab_score=round(best_score, 4),
        grid_y_bounds=(grid_y_top, grid_y_bottom),
        slot_diameter=slot_d,
        row_pitch=row_pitch,
    )


def _detect_grid_rows_and_cols(
    rgb: np.ndarray,
    panel: BackpackPanelDetection,
) -> tuple[list[int], list[int], int]:
    """Detect 4 column centers and all complete (unclipped) row centers inside ``panel``."""
    x1, y1, pw, ph = panel.bbox
    gy_top, gy_bot = panel.grid_y_bounds
    gx1 = x1 + int(round(pw * 0.05))
    gx2 = x1 + int(round(pw * 0.80))
    sub = rgb[gy_top:gy_bot, gx1:gx2].astype(np.int16)
    dist = np.abs(sub[:, :, 0] - 234) + np.abs(sub[:, :, 1] - 229) + np.abs(sub[:, :, 2] - 206)
    non_bg = (dist > 28).astype(np.float32)

    # Canonical 4 column centers, lightly refined against observed column profile
    col_xs = [x1 + int(round(r * pw)) for r in _CANONICAL_COL_X_REL]
    cprof = non_bg.mean(axis=0)
    search_r = max(4, int(round(panel.slot_diameter * 0.16)))
    refined_cols: list[int] = []
    for cx in col_xs:
        rel_c = cx - gx1
        lo = max(0, rel_c - search_r)
        hi = min(len(cprof), rel_c + search_r + 1)
        if hi > lo and float(cprof[lo:hi].max()) > 0.20:
            # Center of mass inside the local peak band
            win = cprof[lo:hi]
            idxs = np.arange(lo, hi, dtype=np.float32)
            refined_cols.append(gx1 + int(round(float((idxs * win).sum() / max(1e-5, float(win.sum()))))))
        else:
            refined_cols.append(cx)

    # Detect occupied row bands from horizontal non-bg profile
    rprof = non_bg.mean(axis=1)
    in_row = rprof >= 0.12
    raw_runs: list[tuple[int, int]] = []
    start = None
    min_run_h = max(8, int(round(panel.slot_diameter * 0.20)))
    for i, flag in enumerate(in_row):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if (i - start) >= min_run_h:
                raw_runs.append((start, i - 1))
            start = None
    if start is not None and (len(in_row) - start) >= min_run_h:
        raw_runs.append((start, len(in_row) - 1))

    # Filter out half-cut top/bottom rows while preserving full rows (including short icons!)
    slot_d = panel.slot_diameter
    slot_r = slot_d * 0.5
    complete_row_ys: list[int] = []
    clipped_skipped = 0
    for idx_r, (ry0, ry1) in enumerate(raw_runs):
        run_h = ry1 - ry0 + 1
        abs_y0 = gy_top + ry0
        abs_y1 = gy_top + ry1
        abs_cy = (abs_y0 + abs_y1) // 2
        touches_top = (idx_r == 0 and ry0 <= max(3, int(round(slot_d * 0.08))))
        touches_bot = (idx_r == len(raw_runs) - 1 and (gy_bot - 1 - abs_y1) <= max(3, int(round(slot_d * 0.08))))
        if (touches_top or touches_bot) and run_h < slot_d * 0.84:
            clipped_skipped += 1
            continue
        if run_h < slot_d * 0.62:
            clipped_skipped += 1
            continue
        if (abs_cy - slot_r * 0.86) < gy_top - 2 or (abs_cy + slot_r * 0.86) > gy_bot + 2:
            clipped_skipped += 1
            continue
        complete_row_ys.append(abs_cy)

    return refined_cols, complete_row_ys, clipped_skipped


class BackpackCatalogIndex:
    """Tab-scoped verified PNG icon index built lazily from ``catalog.sqlite3`` + ``assets/icons/``."""

    def __init__(
        self,
        *,
        database: LocalDatabase | None = None,
        asset_root: str | Path | None = None,
    ) -> None:
        self._database = database
        self._asset_root = Path(asset_root) if asset_root is not None else resolve_asset_root()
        self._tab_cache: dict[str, tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], np.ndarray]] = {}
        self._entity_names: dict[str, str] = {}

    def _ensure_tab(self, tab: str, *, locale: str = DEFAULT_LANGUAGE) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], np.ndarray]:
        cache_key = f"{tab}:{normalize_language(locale)}"
        if cache_key in self._tab_cache:
            return self._tab_cache[cache_key]
        domains = TAB_CATALOG_DOMAINS.get(tab, ())
        if not domains or self._asset_root is None:
            empty = ((), (), (), np.zeros((0, _DESC_DIM), dtype=np.float32))
            self._tab_cache[cache_key] = empty
            return empty

        cids: list[str] = []
        names: list[str] = []
        icon_keys: list[str] = []
        vecs: list[np.ndarray] = []

        def _populate(db: LocalDatabase) -> None:
            placeholders = ",".join("?" for _ in domains)
            rows = db.connection.execute(
                f"SELECT canonical_id, canonical_name FROM catalog_entities "
                f"WHERE active=1 AND domain IN ({placeholders}) ORDER BY id",
                domains,
            ).fetchall()
            seen_icon_paths: set[str] = set()
            for r in rows:
                cid = str(r["canonical_id"])
                icon_path = resolve_entity_icon(self._asset_root, canonical_id=cid)
                if icon_path is None:
                    continue
                icon_key = str(icon_path)
                # Deduplicate identical icon files inside the same tab so alias entities
                # pointing to the same PNG never collapse top1-vs-top2 margin to 0.
                if icon_key in seen_icon_paths:
                    continue
                seen_icon_paths.add(icon_key)
                desc = extract_catalog_backpack_descriptor(icon_path)
                if desc is None:
                    continue
                loc_name = resolve_localized_entity_name(db, cid, locale, fallback=str(r["canonical_name"])) or str(r["canonical_name"])
                cids.append(cid)
                names.append(loc_name)
                icon_keys.append(icon_key)
                vecs.append(desc)
                self._entity_names[cid] = loc_name

        if self._database is not None:
            _populate(self._database)
        elif Path(BUNDLED_CATALOG).is_file():
            with LocalDatabase(BUNDLED_CATALOG, read_only=True) as db:
                _populate(db)

        mat = np.stack(vecs, axis=0).astype(np.float32) if vecs else np.zeros((0, _DESC_DIM), dtype=np.float32)
        entry = (tuple(cids), tuple(names), tuple(icon_keys), mat)
        self._tab_cache[cache_key] = entry
        return entry

    def register_synthetic_icon(
        self,
        tab: str,
        canonical_id: str,
        display_name: str,
        descriptor: np.ndarray,
        *,
        locale: str = DEFAULT_LANGUAGE,
    ) -> None:
        """Register an in-memory descriptor (useful for synthetic unit tests)."""
        cache_key = f"{tab}:{normalize_language(locale)}"
        old_cids, old_names, old_keys, old_mat = self._tab_cache.get(
            cache_key, ((), (), (), np.zeros((0, len(descriptor)), dtype=np.float32)),
        )
        vec = np.asarray(descriptor, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-6:
            vec = vec / norm
        new_mat = np.vstack([old_mat, vec[None, :]]) if old_mat.shape[0] > 0 else vec[None, :]
        self._tab_cache[cache_key] = (
            old_cids + (canonical_id,),
            old_names + (display_name,),
            old_keys + (f"synthetic:{canonical_id}",),
            new_mat,
        )
        self._entity_names[canonical_id] = display_name

    def match(
        self,
        tab: str,
        descriptor: np.ndarray | None,
        *,
        locale: str = DEFAULT_LANGUAGE,
        min_score: float = 0.68,
        min_margin: float = 0.025,
        strong_score: float = 0.88,
        top_k: int = 3,
    ) -> tuple[str | None, str | None, float, float, float, bool, tuple[tuple[str, float], ...]]:
        """Match one slot descriptor against tab-scoped catalog icons (fail-closed)."""
        if descriptor is None:
            return None, None, 0.0, 0.0, 0.0, True, ()
        cids, names, _keys, mat = self._ensure_tab(tab, locale=locale)
        if mat.shape[0] == 0:
            return None, None, 0.0, 0.0, 0.0, True, ()
        scores = mat @ descriptor
        k = min(top_k, len(scores))
        if k == 0:
            return None, None, 0.0, 0.0, 0.0, True, ()
        order = np.argsort(scores)[::-1][:k]
        top1_idx = int(order[0])
        top1_score = float(scores[top1_idx])
        top2_score = float(scores[int(order[1])]) if k >= 2 else 0.0
        margin = max(0.0, top1_score - top2_score)
        top_cands = tuple((cids[int(i)], round(float(scores[int(i)]), 4)) for i in order)

        # Calibrated confidence blending cosine similarity and top-1/top-2 separation
        conf = max(0.0, min(1.0, 0.72 * max(0.0, top1_score) + 0.28 * min(1.0, margin / 0.10)))
        accepted = (top1_score >= min_score) and (margin >= min_margin or top1_score >= strong_score)
        if accepted:
            return cids[top1_idx], names[top1_idx], round(conf, 4), round(top1_score, 4), round(margin, 4), False, top_cands
        return None, None, round(conf, 4), round(top1_score, 4), round(margin, 4), True, top_cands


def estimate_vertical_scroll_delta(
    prev_grid_gray: np.ndarray | None,
    curr_grid_gray: np.ndarray | None,
) -> tuple[float, float] | None:
    """Phase 1 (live scroll): 1D/2D FFT phase correlation returning ``(delta_y_px, peak_response)``."""
    if prev_grid_gray is None or curr_grid_gray is None:
        return None
    if prev_grid_gray.shape != curr_grid_gray.shape or prev_grid_gray.size < 64:
        return None
    a = prev_grid_gray.astype(np.float32)
    b = curr_grid_gray.astype(np.float32)
    a = a - a.mean()
    b = b - b.mean()
    # Apply vertical Hanning window to suppress edge wrap artifacts
    h, w = a.shape
    win = np.hanning(h)[:, None].astype(np.float32)
    fa = np.fft.rfft2(a * win)
    fb = np.fft.rfft2(b * win)
    cross = fa * np.conj(fb)
    denom = np.abs(cross) + 1e-6
    corr = np.fft.irfft2(cross / denom, s=(h, w))
    # Restrict to zero-horizontal-shift column (vertical scrolling only)
    col0 = corr[:, 0]
    peak_idx = int(np.argmax(col0))
    peak_val = float(col0[peak_idx])
    # Convert circular shift index into signed vertical scroll delta (+ = scrolled down)
    delta_y = float(peak_idx if peak_idx <= h // 2 else peak_idx - h)
    return round(delta_y, 2), round(peak_val, 4)


def _row_signature(slots: Sequence[BackpackSlotScan]) -> np.ndarray | None:
    """Build an L2-normalized row visual signature across the 4 column positions."""
    parts: list[np.ndarray] = []
    by_col = {s.col_index: s for s in slots}
    tier_code = {"neutral": 0.0, "blue": 0.35, "purple": 0.70, "gold": 1.0}
    has_any = False
    for c in range(4):
        s = by_col.get(c)
        if s is not None and s.descriptor is not None:
            has_any = True
            meta = np.array([
                tier_code.get(s.disc_tier, 0.0) * 0.25,
                min(1.0, s.quantity / 99.0) * 0.20,
                (s.badge_stars / 3.0) * 0.15,
            ], dtype=np.float32)
            parts.append(np.concatenate((s.descriptor, meta)))
        else:
            parts.append(np.zeros(_DESC_DIM + 3, dtype=np.float32))
    if not has_any:
        return None
    vec = np.concatenate(parts).astype(np.float32)
    n = float(np.linalg.norm(vec))
    return (vec / n) if n > 1e-6 else None


def _row_pair_similarity(row_a: BackpackRowScan, row_b: BackpackRowScan) -> float:
    if row_a.signature is None or row_b.signature is None:
        return 0.0
    if len(row_a.slots) != len(row_b.slots):
        # Penalize mismatched slot occupancy count (e.g. partial last row vs full row)
        return float(np.dot(row_a.signature, row_b.signature)) * 0.65
    sim = float(np.dot(row_a.signature, row_b.signature))
    # Require consistent quantities across slots in overlapping rows
    qty_matches = sum(
        1 for sa, sb in zip(row_a.slots, row_b.slots)
        if sa.quantity == sb.quantity and sa.disc_tier == sb.disc_tier
    )
    qty_bonus = 0.06 * (qty_matches / max(1, len(row_a.slots)))
    return min(1.0, sim + qty_bonus)


def stitch_backpack_pages(
    pages: Sequence[BackpackPageScan],
    *,
    overlap_threshold: float = 0.68,
) -> BackpackTabStitchResult:
    """2-phase sequence stitching combining FFT ``delta_y`` prior + row-signature overlap."""
    if not pages:
        return BackpackTabStitchResult(
            tab="unknown", page_count=0, unique_rows=(), unique_slots=(),
            transitions=(), duplicate_rows_removed=0, gap_warnings=0,
            matched_slots=0, needs_review_slots=0, total_elapsed_ms=0.0,
        )
    tab = pages[0].panel.tab
    unique_rows: list[BackpackRowScan] = list(pages[0].rows)
    transitions: list[PageTransitionAudit] = []
    dup_removed = 0
    gap_warnings = 0
    total_ms = float(pages[0].elapsed_ms)

    for idx in range(1, len(pages)):
        prev_page = pages[idx - 1]
        curr_page = pages[idx]
        total_ms += float(curr_page.elapsed_ms)

        prev_rows = prev_page.rows
        curr_rows = curr_page.rows
        if not curr_rows:
            continue

        # Phase 1: FFT vertical scroll delta prior (for live scrolling / same-size grids)
        phase_res = estimate_vertical_scroll_delta(prev_page.grid_strip_gray, curr_page.grid_strip_gray)
        phase_dy = phase_res[0] if phase_res is not None else None
        phase_resp = phase_res[1] if phase_res is not None else None
        expected_overlap_from_phase: int | None = None
        if phase_dy is not None and phase_resp is not None and phase_resp >= 0.14 and prev_page.panel.row_pitch > 10:
            row_shift = int(round(phase_dy / prev_page.panel.row_pitch))
            if 0 <= row_shift <= len(prev_rows):
                expected_overlap_from_phase = max(0, len(prev_rows) - row_shift)

        # Phase 2: Row-signature overlap search over k in [1 .. min(len(prev), len(curr))]
        max_k = min(len(prev_rows), len(curr_rows))
        best_k = 0
        best_sim = 0.0
        for k in range(1, max_k + 1):
            tail = prev_rows[-k:]
            head = curr_rows[:k]
            sims = [_row_pair_similarity(a, b) for a, b in zip(tail, head)]
            mean_sim = float(sum(sims) / len(sims))
            min_sim = float(min(sims))
            # Mild prior tie-breaker when Phase 1 agrees with k
            bonus = 0.02 if (expected_overlap_from_phase is not None and abs(k - expected_overlap_from_phase) <= 1) else 0.0
            if min_sim >= (overlap_threshold - 0.10) and (mean_sim + bonus) > best_sim:
                best_sim = mean_sim + bonus
                best_k = k

        is_dup_page = False
        if best_sim >= overlap_threshold and best_k > 0:
            if best_k == len(curr_rows):
                is_dup_page = True
            dup_removed += best_k
            unique_rows.extend(curr_rows[best_k:])
            gap = False
        else:
            # No overlapping row found -> append all rows and flag gap warning!
            best_k = 0
            unique_rows.extend(curr_rows)
            gap = bool(prev_rows and curr_rows)
            if gap:
                gap_warnings += 1

        transitions.append(PageTransitionAudit(
            from_page=idx - 1,
            to_page=idx,
            overlap_rows=best_k,
            overlap_similarity=round(min(1.0, best_sim), 4),
            phase_delta_y_px=phase_dy,
            phase_response=phase_resp,
            duplicate_page=is_dup_page,
            gap_warning=gap,
        ))

    unique_slots = tuple(slot for row in unique_rows for slot in row.slots)
    matched = sum(1 for s in unique_slots if not s.needs_review and s.canonical_id is not None)
    needs_rev = len(unique_slots) - matched
    return BackpackTabStitchResult(
        tab=tab,
        page_count=len(pages),
        unique_rows=tuple(unique_rows),
        unique_slots=unique_slots,
        transitions=tuple(transitions),
        duplicate_rows_removed=dup_removed,
        gap_warnings=gap_warnings,
        matched_slots=matched,
        needs_review_slots=needs_rev,
        total_elapsed_ms=round(total_ms, 2),
    )


class BackpackScanner:
    """High-level 100% read-only backpack page scanner and sequence stitcher."""

    def __init__(
        self,
        *,
        database: LocalDatabase | None = None,
        asset_root: str | Path | None = None,
        catalog_index: BackpackCatalogIndex | None = None,
        ocr_engine: Any = None,
        enable_ocr_digits: bool = True,
        locale: str = DEFAULT_LANGUAGE,
        min_score: float = 0.68,
        min_margin: float = 0.025,
        strong_score: float = 0.88,
    ) -> None:
        self.locale = normalize_language(locale)
        self.catalog_index = catalog_index or BackpackCatalogIndex(database=database, asset_root=asset_root)
        self._ocr_engine = ocr_engine
        self._enable_ocr_digits = bool(enable_ocr_digits)
        self._ocr_init_attempted = ocr_engine is not None
        self.min_score = float(min_score)
        self.min_margin = float(min_margin)
        self.strong_score = float(strong_score)

    def _get_rec_engine(self) -> Any:
        if not self._enable_ocr_digits:
            return None
        if self._ocr_engine is not None:
            return self._ocr_engine
        if self._ocr_init_attempted:
            return None
        self._ocr_init_attempted = True
        try:
            from .ocr import OnnxOcrProvider
            provider = OnnxOcrProvider("vi-VN")
            self._ocr_engine = getattr(provider, "_engine", None)
        except Exception:
            self._ocr_engine = None
        return self._ocr_engine

    def scan_page(
        self,
        image: Any,
        *,
        source_label: str = "",
        locale: str | None = None,
    ) -> BackpackPageScan | None:
        """Scan one backpack screenshot/frame read-only and return decomposed rows & slots."""
        t0 = time.perf_counter()
        rgb = _to_rgb_array(image)
        panel = detect_backpack_panel(rgb)
        if panel is None:
            return None
        col_xs, row_ys, clipped_skipped = _detect_grid_rows_and_cols(rgb, panel)
        active_locale = normalize_language(locale or self.locale)
        rec_engine = self._get_rec_engine()
        slot_r = max(8, int(round(panel.slot_diameter * 0.50)))

        # Extract normalized grayscale grid strip for Phase-1 FFT delta_y correlation
        x1, _y1, pw, _ph = panel.bbox
        gy_top, gy_bot = panel.grid_y_bounds
        gx1 = x1 + int(round(pw * 0.08))
        gx2 = x1 + int(round(pw * 0.78))
        strip_rgb = rgb[gy_top:gy_bot, gx1:gx2]
        grid_gray = (
            0.299 * strip_rgb[:, :, 0] + 0.587 * strip_rgb[:, :, 1] + 0.114 * strip_rgb[:, :, 2]
        ).astype(np.float32)

        rows_out: list[BackpackRowScan] = []
        for r_idx, cy in enumerate(row_ys):
            row_slots: list[BackpackSlotScan] = []
            for c_idx, cx in enumerate(col_xs):
                # Check slot occupancy inside the circle (skip empty trailing slots)
                y0, y1_s = max(0, cy - slot_r), min(rgb.shape[0], cy + slot_r)
                x0, x1_s = max(0, cx - slot_r), min(rgb.shape[1], cx + slot_r)
                cell = rgb[y0:y1_s, x0:x1_s].astype(np.int16)
                if cell.size == 0:
                    continue
                dist_bg = np.abs(cell[:, :, 0] - 234) + np.abs(cell[:, :, 1] - 229) + np.abs(cell[:, :, 2] - 206)
                if float((dist_bg > 26).mean()) < 0.12:
                    continue

                desc, disc_tier, _rim = extract_live_slot_descriptor(rgb, cx, cy, slot_r)
                cid, dname, conf, top1, margin, needs_rev, top_cands = self.catalog_index.match(
                    panel.tab,
                    desc,
                    locale=active_locale,
                    min_score=self.min_score,
                    min_margin=self.min_margin,
                    strong_score=self.strong_score,
                )
                stars = detect_top_left_badge_stars(rgb, cx, cy, slot_r)
                qty, qty_src = read_slot_quantity(rgb, cx, cy, slot_r, rec_engine=rec_engine)
                row_slots.append(BackpackSlotScan(
                    row_index=r_idx,
                    col_index=c_idx,
                    center=(cx, cy),
                    radius=slot_r,
                    tab=panel.tab,
                    canonical_id=cid,
                    display_name=dname,
                    quantity=qty,
                    quantity_source=qty_src,
                    badge_stars=stars,
                    disc_tier=disc_tier,
                    confidence=conf,
                    top1_score=top1,
                    margin=margin,
                    needs_review=needs_rev,
                    top_candidates=top_cands,
                    descriptor=desc,
                ))
            if row_slots:
                sig = _row_signature(row_slots)
                rows_out.append(BackpackRowScan(
                    row_index=r_idx,
                    center_y=cy,
                    slots=tuple(row_slots),
                    signature=sig,
                ))

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return BackpackPageScan(
            panel=panel,
            rows=tuple(rows_out),
            clipped_rows_skipped=clipped_skipped,
            elapsed_ms=round(elapsed_ms, 2),
            source_label=source_label,
            grid_strip_gray=grid_gray,
        )

    def scan_sequence(
        self,
        images: Sequence[Any],
        *,
        overlap_threshold: float = 0.68,
        locale: str | None = None,
    ) -> dict[str, BackpackTabStitchResult]:
        """Scan a mixed sequence of backpack pages, grouping and stitching per tab."""
        by_tab: dict[str, list[BackpackPageScan]] = {}
        for idx, img in enumerate(images):
            label = str(img.name) if isinstance(img, Path) else f"page_{idx}"
            page = self.scan_page(img, source_label=label, locale=locale)
            if page is None:
                continue
            by_tab.setdefault(page.panel.tab, []).append(page)
        return {
            tab: stitch_backpack_pages(pages, overlap_threshold=overlap_threshold)
            for tab, pages in by_tab.items()
        }


__all__ = [
    "BACKPACK_TAB_ORDER",
    "PRIMARY_BACKPACK_TABS",
    "TAB_CATALOG_DOMAINS",
    "BackpackCatalogIndex",
    "BackpackPageScan",
    "BackpackPanelDetection",
    "BackpackRowScan",
    "BackpackScanner",
    "BackpackSlotScan",
    "BackpackTabStitchResult",
    "PageTransitionAudit",
    "classify_disc_tier",
    "detect_backpack_panel",
    "detect_top_left_badge_stars",
    "estimate_vertical_scroll_delta",
    "extract_catalog_backpack_descriptor",
    "extract_live_slot_descriptor",
    "read_slot_quantity",
    "stitch_backpack_pages",
]
