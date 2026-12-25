# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""100% Read-Only Backpack Scanner (Stage 2) — multi-resolution, 15-language-independent.

Operates purely on supplied frames/images (never sends input, never reads game
memory, never modifies game files or the packaged catalog):

1. **Panel & Target 2-Tab Detection**: segments the right-anchored cream
   backpack panel (aspect-ratio independent across 16:9, 16:10, 21:9, 4:3) and
   classifies the active right-side tab purely from visual geometry & dark-brown
   active pill state (works identically across all 15 in-game languages).
   Target scan scope is strictly locked to the 2 gameplay-relevant tabs:
   ``farming_materials`` (*Trồng Trọt & Nguyên Liệu*) and ``creatures``
   (*Sinh Vật*); non-target tabs are clearly marked ignored without polluting
   inventory statistics.
2. **Per-Slot Circular Disc Center Snapping**: adapts to Unity
   ``CanvasScaler Expand`` scaling, compensates for Petit Planet's curved/tilted
   backpack panel geometry via cached FFT disc-ring correlation, and excludes
   both top/bottom half-cut scrolled rows and the bottom filter bar.
3. **2-Stage Multi-Scale + High-Res (48x48) Discriminative Icon Matching**:
   - Stage 1: precomputes multi-scale (normal + compact) 24x24 disc-composited
     RGB + smoothed-edge + inner-core BLAS matrices per ``(tab, disc_tier)``,
     evaluating EVERY catalog item in the active tab in <0.8 ms/slot.
   - Stage 2: re-ranks Top-8 candidates at high resolution (48x48) composited
     onto the slot's measured disc rim color across 3 scales and 5 subpixel
     shifts, combining CIE-LAB + RGB + gradient edge correlation with
     discriminative-variance pixel weighting (focusing automatically on seed
     jar/packet stickers, flower bud colors, tree fruit dots, and creature
     markings).
   - **Top-left badge**: warm ivory-gold 4-point sparkle/star count (``0..3``)
     and disc quality tier kept strictly separate from item artwork color.
   - **Bottom-right quantity**: espresso-brown ink + cream-halo detector
     (blank = ``1``) with baseline-aligned multi-font NCC digit reader and
     PP-OCRv5 rec-only fallback for ambiguous crops.
4. **2-Phase Sequence Stitching**:
   - Phase 1: FFT vertical phase correlation (``delta_y``) for live scrolling.
   - Phase 2: Star- and tier-aware row-signature overlap alignment for discrete
     page captures, preventing duplicate counting while preserving distinct
     star-tier rows of the same creature.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re
import time
from typing import Any, Mapping, Sequence

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    _CV_DEPS_AVAILABLE = True
except ImportError:  # pragma: no cover - bare clean-install venvs
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    _CV_DEPS_AVAILABLE = False

from .assets import resolve_asset_root, resolve_entity_icon, resolve_font_asset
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
TARGET_BACKPACK_TABS: tuple[str, ...] = ("farming_materials", "creatures")
PRIMARY_BACKPACK_TABS: tuple[str, ...] = TARGET_BACKPACK_TABS

TAB_CATALOG_DOMAINS: Mapping[str, tuple[str, ...]] = {
    "consumables": ("recipes", "fruits", "consumables"),
    "farming_materials": (
        "crops", "flowers", "seeds", "plants", "materials", "wood",
        "fruits", "luca_fruits", "shells", "trees", "consumables",
    ),
    "creatures": ("fish", "shore_creatures", "insects"),
}

# Canonical normalized ratios measured relative to detected backpack panel (pw, ph).
_CANONICAL_TAB_Y_REL: tuple[float, ...] = (0.3837, 0.4500, 0.5163, 0.5826, 0.6489, 0.7152)
_CANONICAL_COL_X_REL: tuple[float, ...] = (0.1586, 0.3271, 0.4989, 0.6725)
_CANONICAL_SLOT_D_W_REL: float = 0.1410
_CANONICAL_ROW_PITCH_H_REL: float = 0.0786
_CANONICAL_TAB_PITCH_W_REL: float = 0.1365
_CANONICAL_ROW_PITCH_W_REL: float = 0.1615

_DESC_WORK_SIZE = 48
_FINE_SIZE = 24
_RERANK_SIZE = 44
_CARD_COARSE_SIZE = 12
_LAB_GRID_N = 8
_HUE_BINS = 12
_DESC_DIM = (_LAB_GRID_N * _LAB_GRID_N * 3) + (_LAB_GRID_N * _LAB_GRID_N) + _HUE_BINS  # 268 floats

# Canonical disc background RGB medians per quality tier (measured from real backpack discs)
_TIER_BG_RGB: Mapping[str, tuple[float, float, float]] = {
    "neutral": (202.0, 203.0, 198.0),
    "blue": (132.0, 181.0, 186.0),
    "purple": (158.0, 133.0, 164.0),
    "gold": (210.0, 166.0, 60.0),
}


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

    @property
    def is_target_tab(self) -> bool:
        return self.tab in TARGET_BACKPACK_TABS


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
    ignored_tab: bool = False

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


@dataclass(frozen=True, slots=True)
class ScrollFrameUpdate:
    """Real-time result of feeding one frame into ``BackpackLiveScrollTracker``."""

    status: str  # no_panel | ignored_tab | motion_blur | unchanged | full_scan | incremental_scan
    tab: str | None
    new_rows_scanned: int
    reused_rows: int
    total_unique_rows: int
    total_unique_slots: int
    delta_y_px: float | None
    scroll_gap_detected: bool
    gap_warning_message: str | None
    elapsed_ms: float
    page_scan: BackpackPageScan | None = None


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
    """Fast vectorized sRGB uint8/float -> CIE-LAB float32 conversion."""
    rgb = rgb_u8.astype(np.float32) / 255.0
    lin = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    x = (0.4124564 * r + 0.3575761 * g + 0.1804375 * b) / 0.95047
    y = (0.2126729 * r + 0.7151522 * g + 0.0721750 * b) / 1.00000
    z = (0.0193339 * r + 0.1191920 * g + 0.9503041 * b) / 1.08883

    eps = 0.008856
    kappa = 7.787
    fx = np.where(x > eps, np.cbrt(np.maximum(x, 0.0)), kappa * x + 16.0 / 116.0)
    fy = np.where(y > eps, np.cbrt(np.maximum(y, 0.0)), kappa * y + 16.0 / 116.0)
    fz = np.where(z > eps, np.cbrt(np.maximum(z, 0.0)), kappa * z + 16.0 / 116.0)

    L = (116.0 * fy - 16.0) / 100.0
    a = (500.0 * (fx - fy)) / 128.0
    b_ch = (200.0 * (fy - fz)) / 128.0
    return np.stack((L, a, b_ch), axis=-1).astype(np.float32)


def _circular_mask(size: int, radius_frac: float = 0.44) -> np.ndarray:
    yy, xx = np.ogrid[:size, :size]
    c = (size - 1) / 2.0
    r = size * radius_frac
    return ((xx - c) ** 2 + (yy - c) ** 2) <= (r * r)


def _grad_mag(rgb_f: np.ndarray) -> np.ndarray:
    """Fast 3x3-smoothed luminance gradient magnitude for subpixel-shift-tolerant edge ZNCC."""
    gray = 0.299 * rgb_f[..., 0] + 0.587 * rgb_f[..., 1] + 0.114 * rgb_f[..., 2]
    gx = np.diff(gray, axis=-1, prepend=gray[..., :1])
    gy = np.diff(gray, axis=-2, prepend=gray[..., :1, :])
    mag = np.hypot(gx, gy).astype(np.float32)
    p_x = np.pad(mag, [(0, 0)] * (mag.ndim - 1) + [(1, 1)], mode="edge")
    bx = (p_x[..., :-2] + 2.0 * p_x[..., 1:-1] + p_x[..., 2:]) * 0.25
    p_y = np.pad(bx, [(0, 0)] * (mag.ndim - 2) + [(1, 1), (0, 0)], mode="edge")
    by = (p_y[..., :-2, :] + 2.0 * p_y[..., 1:-1, :] + p_y[..., 2:, :]) * 0.25
    return by.astype(np.float32)


def _build_fine_valid_mask(size: int = _FINE_SIZE) -> np.ndarray:
    """Circular core mask excluding top-left badge/buff corner and bottom-right quantity digits."""
    m = _circular_mask(size, 0.47).astype(np.float32)
    m[int(size * 0.66):, int(size * 0.56):] = 0.0
    m[:int(size * 0.28), :int(size * 0.28)] = 0.0
    return m


def _build_center_core_mask(size: int = _FINE_SIZE) -> np.ndarray:
    """Inner label/sticker ROI mask for distinguishing seed jars, packets, and soup bowls."""
    m = np.zeros((size, size), dtype=np.float32)
    y0, y1 = int(round(size * 0.34)), int(round(size * 0.78))
    x0, x1 = int(round(size * 0.26)), int(round(size * 0.74))
    m[y0:y1, x0:x1] = 1.0
    m[int(size * 0.68):, int(size * 0.58):] = 0.0
    return m


_WORK_CIRCLE_MASK = _circular_mask(_DESC_WORK_SIZE, 0.44) if _CV_DEPS_AVAILABLE else None
_WORK_INNER_CORE = _circular_mask(_DESC_WORK_SIZE, 0.36).astype(np.float32) if _CV_DEPS_AVAILABLE else None
_FINE_VALID_MASK = _build_fine_valid_mask(_FINE_SIZE) if _CV_DEPS_AVAILABLE else None
_FINE_CENTER_MASK = _build_center_core_mask(_FINE_SIZE) if _CV_DEPS_AVAILABLE else None
_FINE_VALID_IDX = np.nonzero(_FINE_VALID_MASK > 0.5) if _CV_DEPS_AVAILABLE else None
_FINE_CENTER_IDX = np.nonzero(_FINE_CENTER_MASK > 0.5) if _CV_DEPS_AVAILABLE else None
_RERANK_VALID_MASK = _build_fine_valid_mask(_RERANK_SIZE) if _CV_DEPS_AVAILABLE else None
_RERANK_VALID_IDX = np.nonzero(_RERANK_VALID_MASK > 0.5) if _CV_DEPS_AVAILABLE else None
_RERANK_SEED_BOOST = None
if _CV_DEPS_AVAILABLE:
    _sb = np.ones((_RERANK_SIZE, _RERANK_SIZE), dtype=np.float32)
    _sb[int(round(_RERANK_SIZE * 0.30)):int(round(_RERANK_SIZE * 0.78)), int(round(_RERANK_SIZE * 0.24)):int(round(_RERANK_SIZE * 0.74))] = 2.8
    _sb[int(_RERANK_SIZE * 0.66):, int(_RERANK_SIZE * 0.56):] = 0.0
    _RERANK_SEED_BOOST = _sb[_RERANK_VALID_IDX]

# Cached FFT disc-ring kernels keyed by (radius, fh, fw) and 1px refinement kernels keyed by radius
_SNAP_KERNEL_CACHE: dict[tuple[int, int, int], tuple[np.ndarray, int, int]] = {}
_SNAP_FINE_KERNEL_CACHE: dict[int, tuple[np.ndarray, int, int]] = {}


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
    """Vectorized 268-float zero-mean L2-normalized LAB + silhouette + HSV descriptor (<0.1 ms)."""
    w = (fg_weights.astype(np.float32) * _WORK_CIRCLE_MASK.astype(np.float32))
    if float(w.sum()) < 6.0:
        return None
    # Downsample 48x48 -> 24x24 (stride 2) before expensive cbrt LAB transform (4x faster, identical 8x8 pooled stats)
    w24 = w[::2, ::2]
    rgb24 = rgb_work[::2, ::2]
    lab24 = _rgb_to_lab_approx(rgb24)
    step = (_DESC_WORK_SIZE // 2) // _LAB_GRID_N  # 3
    w_blocks = w24.reshape(_LAB_GRID_N, step, _LAB_GRID_N, step)
    s_grid = w_blocks.sum(axis=(1, 3))
    occ_grid = np.minimum(1.0, s_grid / (step * step * 0.52)).astype(np.float32)
    lab_w_blocks = (lab24 * w24[:, :, None]).reshape(_LAB_GRID_N, step, _LAB_GRID_N, step, 3)
    mean_lab = lab_w_blocks.sum(axis=(1, 3)) / np.maximum(s_grid[:, :, None], 1e-4)
    has_fg = (s_grid > 1e-4).astype(np.float32)
    lab_grid = np.empty((_LAB_GRID_N, _LAB_GRID_N, 3), dtype=np.float32)
    lab_grid[:, :, 0] = (mean_lab[:, :, 0] - 0.50) * occ_grid * has_fg
    lab_grid[:, :, 1] = mean_lab[:, :, 1] * 1.60 * occ_grid * has_fg
    lab_grid[:, :, 2] = mean_lab[:, :, 2] * 1.60 * occ_grid * has_fg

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

    hue_vec = _hue_hist_12(rgb24, w24)

    combined = np.concatenate((lab_vec * 0.721, occ_vec * 0.500, hue_vec * 0.480)).astype(np.float32)
    cn = float(np.linalg.norm(combined))
    if cn <= 1e-6:
        return None
    return combined / cn


def _load_trimmed_icon_rgba(
    icon_path: str | Path,
    size: int,
    fill_frac: float = 0.80,
) -> tuple[np.ndarray, np.ndarray] | None:
    """Load transparent PNG, alpha-trim, center on ``size x size`` canvas -> ``(rgb_f32, alpha_f32)``."""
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
        target_art = round(size * fill_frac)
        scale = min(target_art / max(1, tw), target_art / max(1, th))
        nw, nh = max(1, round(tw * scale)), max(1, round(th * scale))
        resized = trimmed.resize((nw, nh), Image.Resampling.BILINEAR)
        canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        ox = (size - nw) // 2
        oy = (size - nh) // 2
        canvas.paste(resized, (ox, oy))
        carr = np.asarray(canvas, dtype=np.uint8)
        return carr[:, :, :3].astype(np.float32), (carr[:, :, 3].astype(np.float32) / 255.0)
    except Exception:
        return None


def extract_catalog_backpack_descriptor(icon_path: str | Path) -> np.ndarray | None:
    """Extract a 268-float descriptor from a transparent catalog PNG icon."""
    loaded = _load_trimmed_icon_rgba(icon_path, _DESC_WORK_SIZE, fill_frac=0.80)
    if loaded is None:
        return None
    rgb_f, alpha_f = loaded
    return _compute_slot_descriptor_from_work(rgb_f.astype(np.uint8), alpha_f)


def classify_disc_tier(rim_rgb: tuple[float, float, float]) -> str:
    """Classify the circular slot disc quality tier strictly from rim color."""
    r, g, b = rim_rgb
    if r >= 180 and g >= 140 and (r - b) >= 65 and (g - b) >= 40:
        return "gold"
    if b >= 135 and r >= 130 and (b - g) >= 14 and (r - g) >= 10:
        return "purple"
    if b >= 150 and (b - r) >= 16:
        return "blue"
    return "neutral"


def _refine_slot_center(
    rgb: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
) -> tuple[int, int, float]:
    """Snap ``(cx, cy)`` to the exact circular slot disc center using cached FFT correlation (<0.25 ms/slot)."""
    h, w = rgb.shape[:2]
    pad = int(round(radius * 1.65))
    x0, y0 = max(0, cx - pad), max(0, cy - pad)
    x1, y1 = min(w, cx + pad), min(h, cy + pad)
    if (x1 - x0) < radius * 2 or (y1 - y0) < radius * 2:
        return cx, cy, 0.0

    patch = rgb[y0:y1, x0:x1].astype(np.int16)
    dist = np.abs(patch[:, :, 0] - 234) + np.abs(patch[:, :, 1] - 229) + np.abs(patch[:, :, 2] - 206)
    mask = (dist > 22).astype(np.float32)

    stride = 3 if radius >= 48 else 2
    m2 = mask[::stride, ::stride]
    mh, mw = m2.shape
    r2 = max(4, round(radius * 0.96 / stride))
    ring_w2 = max(2, round(r2 * 0.16))
    kc = r2 + ring_w2
    ks = 2 * kc + 1
    if mh <= ks or mw <= ks:
        return cx, cy, float(mask.mean())

    fh = 1 << (mh + ks - 1).bit_length()
    fw = 1 << (mw + ks - 1).bit_length()
    kkey = (radius, stride, fh, fw)
    cached_k = _SNAP_KERNEL_CACHE.get(kkey)
    if cached_k is None:
        ky, kx = np.ogrid[:ks, :ks]
        d2 = (kx - kc) ** 2 + (ky - kc) ** 2
        kern = np.where(d2 <= r2 * r2, 1.0, np.where(d2 <= kc * kc, -2.0, 0.0)).astype(np.float32)
        kf_conj = np.conj(np.fft.rfft2(kern, s=(fh, fw)))
        if len(_SNAP_KERNEL_CACHE) >= 32:
            _SNAP_KERNEL_CACHE.clear()
        _SNAP_KERNEL_CACHE[kkey] = (kf_conj, kc, ks)
    else:
        kf_conj, kc, ks = cached_k

    corr_full = np.fft.irfft2(np.fft.rfft2(m2, s=(fh, fw)) * kf_conj, s=(fh, fw))
    valid_h = mh - ks + 1
    valid_w = mw - ks + 1
    corr_valid = corr_full[:valid_h, :valid_w]

    icx2, icy2 = (cx - x0) // stride, (cy - y0) // stride
    sr = max(3, int(round(r2 * 0.90)))
    ry0 = max(0, icy2 - sr - kc)
    ry1 = min(valid_h, icy2 + sr - kc + 1)
    rx0 = max(0, icx2 - sr - kc)
    rx1 = min(valid_w, icx2 + sr - kc + 1)
    if ry1 <= ry0 or rx1 <= rx0:
        return cx, cy, float(mask.mean())

    sub_corr = corr_valid[ry0:ry1, rx0:rx1]
    flat_idx = int(np.argmax(sub_corr))
    rel_y, rel_x = divmod(flat_idx, sub_corr.shape[1])
    best_y2 = ry0 + rel_y + kc
    best_x2 = rx0 + rel_x + kc

    bx, by = best_x2 * stride, best_y2 * stride
    cached_f = _SNAP_FINE_KERNEL_CACHE.get(radius)
    if cached_f is None:
        r1 = max(8, round(radius * 0.96))
        ring_w1 = max(3, round(radius * 0.14))
        kc1 = r1 + ring_w1
        ks1 = 2 * kc1 + 1
        ky1, kx1 = np.ogrid[:ks1, :ks1]
        d21 = (kx1 - kc1) ** 2 + (ky1 - kc1) ** 2
        kern1 = np.where(d21 <= r1 * r1, 1.0, np.where(d21 <= kc1 * kc1, -2.0, 0.0)).astype(np.float32)
        if len(_SNAP_FINE_KERNEL_CACHE) >= 32:
            _SNAP_FINE_KERNEL_CACHE.clear()
        _SNAP_FINE_KERNEL_CACHE[radius] = (kern1, r1, kc1)
    else:
        kern1, r1, kc1 = cached_f

    ph, pw = mask.shape
    best_sc1 = -1e9
    fx, fy = bx, by
    for dy in (-1, 0, 1):
        ny = by + dy
        if ny - kc1 < 0 or ny + kc1 + 1 > ph:
            continue
        for dx in (-1, 0, 1):
            nx = bx + dx
            if nx - kc1 < 0 or nx + kc1 + 1 > pw:
                continue
            sc = float((mask[ny - kc1:ny + kc1 + 1, nx - kc1:nx + kc1 + 1] * kern1).sum())
            if sc > best_sc1:
                best_sc1 = sc
                fx, fy = nx, ny

    iy0, iy1 = max(0, fy - r1), min(ph, fy + r1 + 1)
    ix0, ix1 = max(0, fx - r1), min(pw, fx + r1 + 1)
    sub = mask[iy0:iy1, ix0:ix1]
    fill_ratio = float(sub.mean()) if sub.size > 0 else 0.0
    return x0 + fx, y0 + fy, fill_ratio


def extract_live_slot_descriptor(
    rgb: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
) -> tuple[np.ndarray | None, str, tuple[float, float, float]]:
    """Extract foreground-separated descriptor and disc quality tier for one circular slot."""
    h, w = rgb.shape[:2]
    r_crop = max(8, int(round(radius * 0.98)))
    x0, y0 = max(0, cx - r_crop), max(0, cy - r_crop)
    x1, y1 = min(w, cx + r_crop), min(h, cy + r_crop)
    if (x1 - x0) < 12 or (y1 - y0) < 12:
        return None, "neutral", (230.0, 225.0, 205.0)

    patch = rgb[y0:y1, x0:x1]
    ph, pw = patch.shape[:2]
    r_step = 2 if ph >= 64 else 1
    p_sub = patch[::r_step, ::r_step]
    sph, spw = p_sub.shape[:2]
    yy, xx = np.ogrid[:sph, :spw]
    pcx, pcy = (spw - 1) / 2.0, (sph - 1) / 2.0
    sr_eff = radius / float(r_step)
    dist_sq = (xx - pcx) ** 2 + (yy - pcy) ** 2
    ring = (dist_sq >= (sr_eff * 0.72) ** 2) & (dist_sq <= (sr_eff * 0.90) ** 2)
    if np.any(ring):
        rim_med = np.median(p_sub[ring].astype(np.float32), axis=0)
    else:
        rim_med = np.array([225.0, 220.0, 205.0], dtype=np.float32)
    rim_tuple = (float(rim_med[0]), float(rim_med[1]), float(rim_med[2]))
    disc_tier = classify_disc_tier(rim_tuple)

    ys = np.linspace(0, ph - 1, _DESC_WORK_SIZE).astype(np.intp)
    xs = np.linspace(0, pw - 1, _DESC_WORK_SIZE).astype(np.intp)
    work = patch[np.ix_(ys, xs)]

    work_f = work.astype(np.float32)
    diff_rim = np.abs(work_f - rim_med[None, None, :]).sum(axis=2)
    cream_ref = np.array([234.0, 229.0, 206.0], dtype=np.float32)
    diff_cream = np.abs(work_f - cream_ref[None, None, :]).sum(axis=2)
    fg_dist = np.minimum(diff_rim, diff_cream)
    bg_floor = 34.0 if disc_tier in ("gold", "purple") else 22.0
    color_fg = np.clip((fg_dist - bg_floor) / 50.0, 0.0, 1.0)
    gray_w = 0.299 * work_f[:, :, 0] + 0.587 * work_f[:, :, 1] + 0.114 * work_f[:, :, 2]
    edge = np.hypot(
        np.abs(np.diff(gray_w, axis=1, prepend=gray_w[:, :1])),
        np.abs(np.diff(gray_w, axis=0, prepend=gray_w[:1, :])),
    )
    edge_fg = np.clip((edge - 14.0) / 36.0, 0.0, 1.0) * _WORK_INNER_CORE
    fg_w = np.maximum(color_fg, edge_fg * 0.85)
    fg_w[int(_DESC_WORK_SIZE * 0.68):, int(_DESC_WORK_SIZE * 0.58):] *= 0.05
    fg_w[:int(_DESC_WORK_SIZE * 0.28), :int(_DESC_WORK_SIZE * 0.28)] *= 0.10

    desc = _compute_slot_descriptor_from_work(work, fg_w)
    return desc, disc_tier, rim_tuple


def detect_top_left_badge_stars(rgb: np.ndarray, cx: int, cy: int, radius: int) -> int:
    """Detect crisp bright 4-point star/sparkle pips (``0..3``) on the slot's top-left outer rim."""
    h, w = rgb.shape[:2]
    x0 = max(0, int(round(cx - radius * 1.15)))
    x1 = min(w, int(round(cx - radius * 0.04)))
    y0 = max(0, int(round(cy - radius * 1.18)))
    y1 = min(h, int(round(cy - radius * 0.18)))
    if (x1 - x0) < 6 or (y1 - y0) < 6:
        return 0
    roi = rgb[y0:y1, x0:x1].astype(np.int16)
    rh, rw = roi.shape[:2]
    yy, xx = np.ogrid[y0:y1, x0:x1]
    dist_sq = (xx - cx) ** 2 + (yy - cy) ** 2
    rim_zone = (dist_sq >= (radius * 0.72) ** 2) & (dist_sq <= (radius * 1.24) ** 2)

    r, g, b = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
    # Matches both Petit Planet's warm ivory-gold 4-point sparkles (255,254,214)
    # and pure-white synthetic test pips (252,250,248), strictly brighter than cream panel (234,229,206).
    bright = rim_zone & (r >= 246) & (g >= 242) & (b >= 188) & ((r - b) <= 68)
    b_ys, b_xs = np.nonzero(bright)
    if len(b_xs) < 2:
        return 0

    visited = np.zeros_like(bright, dtype=bool)
    min_pip = max(2, int(round((radius / 60.0) ** 2 * 14)))
    max_pip = max(28, int(round((radius / 60.0) ** 2 * 220)))
    max_span = max(8, int(round(radius * 0.42)))
    pips = 0
    for py_raw, px_raw in zip(b_ys.tolist(), b_xs.tolist()):
        if visited[py_raw, px_raw]:
            continue
        stack = [(py_raw, px_raw)]
        visited[py_raw, px_raw] = True
        area = 0
        min_y = max_y = py_raw
        min_x = max_x = px_raw
        while stack:
            sy, sx = stack.pop()
            area += 1
            if sy < min_y:
                min_y = sy
            if sy > max_y:
                max_y = sy
            if sx < min_x:
                min_x = sx
            if sx > max_x:
                max_x = sx
            for ny, nx in ((sy - 1, sx), (sy + 1, sx), (sy, sx - 1), (sy, sx + 1)):
                if 0 <= ny < rh and 0 <= nx < rw and bright[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    stack.append((ny, nx))
        if min_pip <= area <= max_pip and (max_x - min_x + 1) <= max_span and (max_y - min_y + 1) <= max_span:
            pips += 1
    return min(3, pips)


# Minimal 5x7 canonical digit bitmaps (0..9) for synthetic & zero-font fallback.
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
_FONT_DIGIT_TEMPLATES_CACHE: tuple[tuple[str, ...], np.ndarray] | None = None
_FONT_TMPL_H, _FONT_TMPL_W = 16, 12


def _get_font_digit_templates() -> tuple[tuple[str, ...], np.ndarray] | None:
    """Lazily render crisp normalized 16x12 digit templates from bundled open-source fonts."""
    global _FONT_DIGIT_TEMPLATES_CACHE
    if _FONT_DIGIT_TEMPLATES_CACHE is not None:
        return _FONT_DIGIT_TEMPLATES_CACHE
    if not _CV_DEPS_AVAILABLE:
        return None
    font_paths = []
    for key in ("font_be_vietnam_pro_medium", "font_be_vietnam_pro", "font_noto_sans"):
        fp = resolve_font_asset(asset_key=key)
        if fp is not None and fp not in font_paths:
            font_paths.append(fp)
    if not font_paths:
        fp = resolve_font_asset(locale="vi")
        if fp is not None:
            font_paths.append(fp)
    if not font_paths:
        return None
    labels: list[str] = []
    vecs: list[np.ndarray] = []
    try:
        for fp in font_paths[:2]:
            for sz in (24, 30):
                font = ImageFont.truetype(str(fp), sz)
                for d in "0123456789":
                    canvas = Image.new("L", (44, 52), 0)
                    draw = ImageDraw.Draw(canvas)
                    draw.text((8, 6), d, fill=255, font=font)
                    arr = np.asarray(canvas, dtype=np.float32) / 255.0
                    ys, xs = np.nonzero(arr > 0.25)
                    if len(xs) < 4:
                        continue
                    crop = canvas.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
                    res = np.asarray(crop.resize((_FONT_TMPL_W, _FONT_TMPL_H), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
                    # Add 1px-dilated bold variant to match rounded game stack numerals
                    padded_r = np.pad(res, 1, mode="constant")
                    dilated = np.maximum.reduce([
                        padded_r[1:-1, 1:-1], padded_r[:-2, 1:-1], padded_r[2:, 1:-1],
                        padded_r[1:-1, :-2], padded_r[1:-1, 2:],
                    ])
                    for variant in (res, np.clip(res * 1.45, 0.0, 1.0), dilated):
                        v = variant.reshape(-1)
                        v = v - float(v.mean())
                        n = float(np.linalg.norm(v))
                        if n > 1e-6:
                            labels.append(d)
                            vecs.append(v / n)
        for d, bm in _DIGIT_ARRAYS.items():
            pil_bm = Image.fromarray((bm * 255).astype(np.uint8), mode="L")
            res = np.asarray(pil_bm.resize((_FONT_TMPL_W, _FONT_TMPL_H), Image.Resampling.NEAREST), dtype=np.float32) / 255.0
            v = res.reshape(-1)
            v = v - float(v.mean())
            n = float(np.linalg.norm(v))
            if n > 1e-6:
                labels.append(d)
                vecs.append(v / n)
        if vecs:
            _FONT_DIGIT_TEMPLATES_CACHE = (tuple(labels), np.stack(vecs, axis=0).astype(np.float32))
            return _FONT_DIGIT_TEMPLATES_CACHE
    except Exception:
        return None
    return None


def _read_digits_fast_template(
    ink_mask: np.ndarray,
    gray_roi: np.ndarray | None = None,
) -> tuple[int | None, float]:
    """Ultra-fast (<0.2 ms) baseline-aligned multi-font NCC digit reader."""
    ys, xs = np.nonzero(ink_mask)
    if len(xs) < 6:
        return None, 0.0
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    sub = ink_mask[y0:y1, x0:x1]
    sh, sw = sub.shape
    if sh < 5 or sw < 3:
        return None, 0.0

    col_sums = sub.sum(axis=0)
    col_has = col_sums > 0
    raw_runs: list[tuple[int, int]] = []
    start = None
    for i, flag in enumerate(col_has):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if i - start >= 2:
                raw_runs.append((start, i))
            start = None
    if start is not None and sw - start >= 2:
        raw_runs.append((start, sw))

    runs: list[tuple[int, int]] = []
    for c0, c1 in raw_runs:
        rw = c1 - c0
        if rw > sh * 1.12 and rw <= sh * 2.15:
            mid_lo = c0 + max(2, int(rw * 0.35))
            mid_hi = c0 + min(rw - 2, int(rw * 0.65))
            if mid_hi > mid_lo:
                split_x = mid_lo + int(np.argmin(col_sums[mid_lo:mid_hi]))
                runs.append((c0, split_x))
                runs.append((split_x, c1))
                continue
        runs.append((c0, c1))

    if not runs:
        return None, 0.0

    # Drop leading spurious jar/item border slivers that don't share the rightmost digit's baseline/height!
    if len(runs) >= 2:
        right_glyph = sub[:, runs[-1][0]:runs[-1][1]]
        rys = np.nonzero(right_glyph.any(axis=1))[0]
        if len(rys) >= 4:
            ref_y0, ref_y1 = int(rys[0]), int(rys[-1])
            ref_h = ref_y1 - ref_y0 + 1
            filtered_runs: list[tuple[int, int]] = []
            for idx_r, (c0, c1) in enumerate(runs):
                g = sub[:, c0:c1]
                gys = np.nonzero(g.any(axis=1))[0]
                if len(gys) < 4:
                    continue
                gy0, gy1 = int(gys[0]), int(gys[-1])
                gh = gy1 - gy0 + 1
                if idx_r == 0 and len(runs) >= 2:
                    off_base = abs(gy1 - ref_y1) > max(2, int(ref_h * 0.22))
                    short_art = gh < ref_h * 0.65
                    thin_edge = (c0 == 0 and (c1 - c0) <= max(3, int(ref_h * 0.25)) and len(runs) >= 3)
                    if off_base or short_art or thin_edge:
                        continue
                filtered_runs.append((c0, c1))
            if filtered_runs:
                runs = filtered_runs

    if not runs or len(runs) > 3:
        return None, 0.0

    font_tmpls = _get_font_digit_templates()
    digits: list[str] = []
    min_conf = 1.0
    for c0, c1 in runs:
        glyph = sub[:, c0:c1]
        gys = np.nonzero(glyph.any(axis=1))[0]
        if len(gys) < 4:
            continue
        gy0, gy1 = int(gys[0]), int(gys[-1]) + 1
        gh = gy1 - gy0
        gw = c1 - c0
        if gh < 5 or gw < 2:
            continue
        if gw <= max(2, round(gh * 0.36)):
            digits.append("1")
            min_conf = min(min_conf, 0.85)
            continue

        if font_tmpls is not None:
            labels, mat = font_tmpls
            if gray_roi is not None:
                g_crop = gray_roi[y0 + gy0:y0 + gy1, x0 + c0:x0 + c1]
                inv = np.clip((215.0 - g_crop) / 155.0, 0.0, 1.0)
                pil_g = Image.fromarray((inv * 255).astype(np.uint8), mode="L")
            else:
                pil_g = Image.fromarray((glyph[gy0:gy1, :] * 255).astype(np.uint8), mode="L")
            res = np.asarray(pil_g.resize((_FONT_TMPL_W, _FONT_TMPL_H), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
            v = res.reshape(-1)
            v = v - float(v.mean())
            n = float(np.linalg.norm(v))
            if n <= 1e-6:
                continue
            scores = mat @ (v / n)
            best_per_digit: dict[str, float] = {}
            for lbl, sc in zip(labels, scores):
                fsc = float(sc)
                if fsc > best_per_digit.get(lbl, -1e9):
                    best_per_digit[lbl] = fsc
            ranked = sorted(best_per_digit.items(), key=lambda kv: kv[1], reverse=True)
            best_d, top1 = ranked[0]
            top2 = ranked[1][1] if len(ranked) >= 2 else 0.0
            margin = top1 - top2
            conf = top1 if margin >= 0.035 else (top1 * 0.80)
            digits.append(best_d)
            min_conf = min(min_conf, conf)
        else:
            ry = np.linspace(0, gh - 1, 7).astype(np.intp)
            rx = np.linspace(0, gw - 1, 5).astype(np.intp)
            sample = glyph[gy0:gy1, :][np.ix_(ry, rx)].astype(np.float32)
            best_d, best_score = "1", -1e9
            for d, tmpl in _DIGIT_ARRAYS.items():
                inter = float(np.minimum(sample, tmpl).sum())
                union = float(np.maximum(sample, tmpl).sum())
                score = inter / max(1.0, union)
                if score > best_score:
                    best_score, best_d = score, d
            digits.append(best_d)
            min_conf = min(min_conf, best_score)

    if not digits:
        return None, 0.0
    val = int("".join(digits))
    if 1 <= val <= 999:
        return val, float(min_conf)
    return None, 0.0


def _read_digits_template_fallback(ink_mask: np.ndarray) -> int | None:
    """Backward-compatible helper returning pure-NumPy template digit value."""
    val, _conf = _read_digits_fast_template(ink_mask, None)
    return val


def read_slot_quantity(
    rgb: np.ndarray,
    cx: int,
    cy: int,
    radius: int,
    *,
    rec_engine: Any = None,
) -> tuple[int, str]:
    """Read bottom-right quantity digits (blank = 1) using espresso-brown halo filtering + fast NCC + PP-OCRv5."""
    h, w = rgb.shape[:2]
    x0 = max(0, int(round(cx + radius * 0.10)))
    x1 = min(w, int(round(cx + radius * 1.22)))
    y0 = max(0, int(round(cy + radius * 0.30)))
    y1 = min(h, int(round(cy + radius * 1.16)))
    if (x1 - x0) < 8 or (y1 - y0) < 8:
        return 1, "implicit_blank"

    roi = rgb[y0:y1, x0:x1]
    r = roi[:, :, 0].astype(np.int16)
    g = roi[:, :, 1].astype(np.int16)
    b = roi[:, :, 2].astype(np.int16)
    # Espresso-brown numeral ink (real game medRGB ≈ (88, 66, 38), synthetic (88, 68, 50))
    ink = (
        (r >= 28) & (r <= 140)
        & (g >= 20) & (g <= 118)
        & (b >= 10) & (b <= 95)
        & ((r - b) >= 10)
        & ((r - g) >= 4)
    )
    rh, rw = ink.shape
    min_ink = max(6, int(round((radius / 32.0) ** 2 * 7)))
    ink_ys, ink_xs = np.nonzero(ink)
    if len(ink_xs) < min_ink:
        return 1, "implicit_blank"

    # Real stack digits always carry a bright cream outline halo separating them from artwork
    cream_halo = (r >= 195) & (g >= 185) & (b >= 152)
    visited = np.zeros_like(ink, dtype=bool)
    min_dh = max(5, int(round(radius * 0.22)))
    max_dh = max(14, int(round(radius * 0.64)))
    max_dw = max(16, int(round(radius * 0.85)))
    candidates: list[tuple[int, int, int, int, list[tuple[int, int]]]] = []
    for py_raw, px_raw in zip(ink_ys.tolist(), ink_xs.tolist()):
        if visited[py_raw, px_raw]:
            continue
        stack = [(py_raw, px_raw)]
        visited[py_raw, px_raw] = True
        pts: list[tuple[int, int]] = []
        cy0 = cy1 = py_raw
        cx0 = cx1 = px_raw
        while stack:
            sy, sx = stack.pop()
            pts.append((sy, sx))
            if sy < cy0:
                cy0 = sy
            if sy > cy1:
                cy1 = sy
            if sx < cx0:
                cx0 = sx
            if sx > cx1:
                cx1 = sx
            for ny, nx in (
                (sy - 1, sx), (sy + 1, sx), (sy, sx - 1), (sy, sx + 1),
                (sy - 1, sx - 1), (sy - 1, sx + 1), (sy + 1, sx - 1), (sy + 1, sx + 1),
            ):
                if 0 <= ny < rh and 0 <= nx < rw and ink[ny, nx] and not visited[ny, nx]:
                    visited[ny, nx] = True
                    stack.append((ny, nx))
        ch = cy1 - cy0 + 1
        cw = cx1 - cx0 + 1
        if ch < min_dh or ch > max_dh or cw > max_dw or len(pts) < max(5, min_ink // 2):
            continue
        if cy0 == 0 and cy1 < int(rh * 0.55):
            continue
        # Reject ultra-sparse diagonal item outlines while preserving hollow '0' and slim '1'/'7'
        fill_density = len(pts) / float(max(1, ch * cw))
        if fill_density < 0.20:
            continue
        hy0, hy1 = max(0, cy0 - 2), min(rh, cy1 + 3)
        hx0, hx1 = max(0, cx0 - 2), min(rw, cx1 + 3)
        halo_box = cream_halo[hy0:hy1, hx0:hx1]
        ink_box = ink[hy0:hy1, hx0:hx1]
        non_ink = ~ink_box
        if not np.any(non_ink):
            continue
        if float(halo_box[non_ink].mean()) < 0.28:
            continue
        candidates.append((cx0, cx1, cy0, cy1, pts))

    if not candidates:
        return 1, "implicit_blank"

    # Anchor on the rightmost valid digit and chain baseline-aligned neighbors to its left
    candidates.sort(key=lambda c: c[1], reverse=True)
    ref_x0, ref_x1, ref_y0, ref_y1, _ = candidates[0]
    ref_h = ref_y1 - ref_y0 + 1
    kept = [candidates[0]]
    left_edge = ref_x0
    for cand in candidates[1:]:
        cx0, cx1, cy0, cy1, pts = cand
        cw = cx1 - cx0 + 1
        ch = cy1 - cy0 + 1
        same_base = abs(cy1 - ref_y1) <= max(3, int(round(ref_h * 0.22)))
        same_top = abs(cy0 - ref_y0) <= max(3, int(round(ref_h * 0.24)))
        near_left = (left_edge - cx1) <= max(6, int(round(ref_h * 0.55))) and cx0 < left_edge
        if same_base and same_top and near_left and len(kept) < 3:
            # Verify the leading candidate has a real cream outline separating it from item artwork
            left_halo_x0 = max(0, cx0 - 2)
            left_halo = cream_halo[cy0:cy1 + 1, left_halo_x0:cx0]
            left_ok = (left_halo.size == 0) or (float(left_halo.mean()) >= 0.20)
            if left_ok and (len(pts) / float(max(1, ch * cw))) >= 0.21:
                kept.append(cand)
                left_edge = cx0

    clean_ink = np.zeros_like(ink, dtype=bool)
    for _, _, _, _, pts in kept:
        for sy, sx in pts:
            clean_ink[sy, sx] = True

    roi_f = roi.astype(np.float32)
    roi_gray = 0.299 * roi_f[:, :, 0] + 0.587 * roi_f[:, :, 1] + 0.114 * roi_f[:, :, 2]
    tmpl_val, tmpl_conf = _read_digits_fast_template(clean_ink, roi_gray)
    if tmpl_val is not None and 2 <= tmpl_val <= 99 and tmpl_conf >= 0.52:
        return tmpl_val, "template_digits"

    if rec_engine is not None:
        try:
            ys, xs = np.nonzero(clean_ink)
            y_min, y_max = int(ys.min()), int(ys.max())
            x_min, x_max = int(xs.min()), int(xs.max())
            pad = max(4, int(round(radius * 0.15)))
            nat = rgb[
                max(0, y0 + y_min - 2):min(h, y0 + y_max + 3),
                max(0, x0 + x_min - 2):min(w, x0 + x_max + 3),
            ]
            pil_crop = Image.fromarray(nat, mode="RGB")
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
                cleaned = raw_txt.translate(str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "S": "5", "B": "8"}))
                digits = re.sub(r"[^0-9]", "", cleaned)
                if digits and conf >= 0.55:
                    val = int(digits)
                    if len(digits) == 3 and digits.startswith("1") and conf < 0.92:
                        val = int(digits[1:])
                    if 1 <= val <= 999:
                        return val, "ocr_digits"
        except Exception:
            pass

    if tmpl_val is not None and 2 <= tmpl_val <= 999:
        return tmpl_val, "template_digits"
    return 1, "fallback_1"


def detect_backpack_panel(image: Any) -> BackpackPanelDetection | None:
    """Detect the cream backpack panel and classify its active tab (aspect-ratio & language independent)."""
    rgb = _to_rgb_array(image)
    h, w = rgb.shape[:2]
    if w < 320 or h < 240:
        return None
    step = 4 if (w >= 1600 and h >= 900) else (2 if (w >= 960 and h >= 540) else 1)
    sub_arr = rgb[::step, ::step].astype(np.int16)
    sh, sw = sub_arr.shape[:2]
    r, g, b = sub_arr[:, :, 0], sub_arr[:, :, 1], sub_arr[:, :, 2]

    cream = (
        (r >= 210) & (r <= 253)
        & (g >= 200) & (g <= 247)
        & (b >= 170) & (b <= 232)
        & ((r - b) >= 10) & ((r - b) <= 60)
        & ((r - g) >= -3) & ((r - g) <= 24)
    )

    col_frac = cream.mean(axis=0)
    # Require >= 0.24 vertical cream coverage with tight bridge (<=1.5%) so cream game-world
    # objects (e.g. stoves, snow, mirrors) adjacent to the panel never merge into panel width.
    in_run = col_frac >= 0.24
    bridge = max(3, int(round(sw * 0.015)))
    closed = in_run.copy()
    idx_x = 0
    while idx_x < sw:
        if closed[idx_x]:
            j = idx_x + 1
            while j < sw and not closed[j] and (j - idx_x) <= bridge:
                j += 1
            if j < sw and closed[j]:
                closed[idx_x:j] = True
            idx_x = j
        else:
            idx_x += 1

    runs: list[tuple[int, int]] = []
    start = None
    min_run_w = max(45, int(sw * 0.14))
    for x, flag in enumerate(closed):
        if flag and start is None:
            start = x
        elif not flag and start is not None:
            if (x - start) >= min_run_w:
                runs.append((start, x - 1))
            start = None
    if start is not None and (sw - start) >= min_run_w:
        runs.append((start, sw - 1))
    if not runs:
        return None

    best_bbox: tuple[int, int, int, int] | None = None
    for rx1, rx2 in reversed(runs):
        while rx1 < rx2 and col_frac[rx1] < 0.20:
            rx1 += 1
        while rx2 > rx1 and col_frac[rx2] < 0.20:
            rx2 -= 1
        pw_s = rx2 - rx1 + 1
        row_frac = cream[:, rx1:rx2 + 1].mean(axis=1)
        ys = np.where(row_frac >= 0.14)[0]
        if len(ys) < (120 // step):
            continue
        ry1, ry2 = int(ys[0]), int(ys[-1])
        ph_s = ry2 - ry1 + 1
        aspect = ph_s / max(1, pw_s)
        if pw_s * step >= 120 and ph_s * step >= 220 and 1.35 <= aspect <= 2.95:
            best_bbox = (rx1 * step, ry1 * step, min(w - rx1 * step, pw_s * step), min(h - ry1 * step, ph_s * step))
            break
    if best_bbox is None:
        return None

    x1, y1, pw, ph = best_bbox
    tx1 = x1 + int(round(pw * 0.80))
    tx2 = min(w, x1 + int(round(pw * 0.96)))
    if (tx2 - tx1) < 10:
        return None

    # Dynamic 6-tab comb detection in the right-hand tab strip (adapts automatically across
    # 16:9, 16:10, 21:9, 4:3); falls back to canonical ratios for synthetic panels where
    # inactive tab glyphs are not drawn in dark brown.
    y_lo = y1 + int(round(ph * 0.16))
    y_hi = y1 + int(round(ph * 0.84))
    strip_full = rgb[y_lo:y_hi, tx1:tx2].astype(np.int16)
    sr, sg, sb = strip_full[:, :, 0], strip_full[:, :, 1], strip_full[:, :, 2]
    dark_brown_full = (
        (sr >= 45) & (sr <= 145)
        & (sg >= 35) & (sg <= 125)
        & (sb >= 20) & (sb <= 105)
        & ((sr - sb) >= 8)
    )
    prof = dark_brown_full.mean(axis=1).astype(np.float32)

    # Count distinct dark-brown clusters in the tab strip to detect real 6-icon strip vs synthetic 1-pill panel
    dark_clusters = 0
    in_c = False
    c_len = 0
    min_clen = max(6, int(round(pw * 0.015)))
    for v in prof:
        if v >= 0.08:
            c_len += 1
            if not in_c and c_len >= min_clen:
                in_c = True
                dark_clusters += 1
        else:
            in_c = False
            c_len = 0

    best_idx = 0
    best_score = -1.0
    is_real_strip = dark_clusters >= 4
    if is_real_strip:
        tab_pitch = pw * _CANONICAL_TAB_PITCH_W_REL
        win_h = max(8, int(round(pw * 0.088)))
        small_w = max(5, int(round(pw * 0.045)))
        smooth = np.convolve(prof, np.ones(win_h, dtype=np.float32) / win_h, mode="same")
        smooth_s = np.convolve(prof, np.ones(small_w, dtype=np.float32) / small_w, mode="same")
        max_y0 = len(prof) - int(round(5 * tab_pitch)) - 1
        best_y0 = 0
        best_comb = -1.0
        for y0_rel in range(0, max(1, max_y0), 2):
            sc = 0.0
            for k in range(6):
                p_idx = int(round(y0_rel + k * tab_pitch))
                if 0 <= p_idx < len(smooth_s):
                    sc += float(smooth_s[p_idx])
            if sc > best_comb:
                best_comb = sc
                best_y0 = y0_rel
        for k in range(6):
            p_idx = min(len(smooth) - 1, max(0, int(round(best_y0 + k * tab_pitch))))
            sc = float(smooth[p_idx])
            if sc > best_score:
                best_score = sc
                best_idx = k
    else:
        win_h = max(8, int(round(ph * 0.044)))
        for idx, y_rel in enumerate(_CANONICAL_TAB_Y_REL):
            cy = y1 + int(round(y_rel * ph))
            ty0 = max(0, cy - win_h // 2)
            ty1 = min(h, cy + win_h // 2)
            if ty1 <= ty0:
                continue
            strip = rgb[ty0:ty1, tx1:tx2].astype(np.int16)
            sr2, sg2, sb2 = strip[:, :, 0], strip[:, :, 1], strip[:, :, 2]
            dark_brown = (
                (sr2 >= 52) & (sr2 <= 138)
                & (sg2 >= 38) & (sg2 <= 118)
                & (sb2 >= 26) & (sb2 <= 98)
                & ((sr2 - sb2) >= 8)
            )
            score = float(dark_brown.mean())
            if score > best_score:
                best_score = score
                best_idx = idx

    if best_score < 0.22:
        return None

    slot_d = pw * _CANONICAL_SLOT_D_W_REL
    if is_real_strip:
        # Exclude top currency/title header and bottom filter/search bar cleanly on real screens
        grid_y_top = y1 + int(round(pw * 0.115))
        grid_y_bottom = y1 + ph - int(round(pw * 0.205))
        row_pitch = pw * _CANONICAL_ROW_PITCH_W_REL
    else:
        grid_y_top = y1 + int(round(ph * 0.062))
        grid_y_bottom = y1 + int(round(ph * 0.992))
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
    g_step = 2 if panel.slot_diameter >= 70.0 else 1
    sub = rgb[gy_top:gy_bot:g_step, gx1:gx2:g_step].astype(np.int16)
    dist = np.abs(sub[:, :, 0] - 234) + np.abs(sub[:, :, 1] - 229) + np.abs(sub[:, :, 2] - 206)
    non_bg = (dist > 28).astype(np.float32)

    col_xs = [x1 + int(round(r * pw)) for r in _CANONICAL_COL_X_REL]
    cprof = non_bg.mean(axis=0)
    search_r = max(2, int(round(panel.slot_diameter * 0.16 / g_step)))
    refined_cols: list[int] = []
    for cx in col_xs:
        rel_c = (cx - gx1) // g_step
        lo = max(0, rel_c - search_r)
        hi = min(len(cprof), rel_c + search_r + 1)
        if hi > lo and float(cprof[lo:hi].max()) > 0.20:
            win = cprof[lo:hi]
            idxs = np.arange(lo, hi, dtype=np.float32)
            refined_cols.append(gx1 + int(round(float((idxs * win).sum() / max(1e-5, float(win.sum()))) * g_step)))
        else:
            refined_cols.append(cx)

    rprof = non_bg.mean(axis=1)
    in_row = rprof >= 0.12
    raw_runs: list[tuple[int, int]] = []
    start = None
    min_run_h = max(4, int(round(panel.slot_diameter * 0.20 / g_step)))
    for i, flag in enumerate(in_row):
        if flag and start is None:
            start = i
        elif not flag and start is not None:
            if (i - start) >= min_run_h:
                raw_runs.append((start * g_step, (i - 1) * g_step))
            start = None
    if start is not None and (len(in_row) - start) >= min_run_h:
        raw_runs.append((start * g_step, (len(in_row) - 1) * g_step))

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
        if (abs_cy - slot_r * 0.94) < gy_top - 2 or (abs_cy + slot_r * 0.86) > gy_bot + 2:
            clipped_skipped += 1
            continue
        complete_row_ys.append(abs_cy)

    return refined_cols, complete_row_ys, clipped_skipped


@dataclass
class _TierMatrices:
    """Pre-composited multi-scale flattened unit-norm BLAS matrices for one ``(tab, disc_tier)``."""

    mat_rgb: Any    # (N, M_valid * 3) float32 at normal fill
    mat_edge: Any   # (N, M_valid) float32 at normal fill
    mat_ctr: Any    # (N, M_ctr * 3) float32 at normal fill
    mat_rgb_c: Any  # (N, M_valid * 3) float32 at compact fill (0.62)
    mat_edge_c: Any # (N, M_valid) float32 at compact fill (0.62)


@dataclass
class _TabIconBank:
    cids: tuple[str, ...]
    names: tuple[str, ...]
    domains: tuple[str, ...]
    entity_kinds: tuple[str, ...]
    icon_keys: tuple[str, ...]
    coarse_mat: Any    # (N, _DESC_DIM) float32
    fine_rgb: Any      # (N, S, S, 3) float32 or None when synthetic-only
    fine_alpha: Any    # (N, S, S) float32 or None when synthetic-only
    compact_rgb: Any = None   # (N, S, S, 3) float32 at fill=0.62
    compact_alpha: Any = None # (N, S, S) float32 at fill=0.62
    is_seed: tuple[bool, ...] = ()
    tier_mats: dict[str, _TierMatrices] = field(default_factory=dict)


@dataclass
class _CardIconBank:
    cids: tuple[str, ...]
    names: tuple[str, ...]
    coarse_mat: Any  # (M, 12*12*3) unit-norm float32 for <0.05 ms Top-K filtering
    fine_rgb: Any    # (M, 24*24*3) unit-norm float32
    fine_edge: Any   # (M, 24*24) unit-norm float32


def _normalize_rows(mat: np.ndarray) -> np.ndarray:
    centered = mat - mat.mean(axis=1, keepdims=True)
    norms = np.linalg.norm(centered, axis=1, keepdims=True) + 1e-6
    return (centered / norms).astype(np.float32)


def _normalize_vec(vec: np.ndarray) -> np.ndarray:
    v = vec.astype(np.float32)
    v = v - float(v.mean())
    n = float(np.linalg.norm(v)) + 1e-6
    return (v / n).astype(np.float32)


class BackpackCatalogIndex:
    """Tab-scoped BLAS-accelerated PNG icon index built lazily from ``catalog.sqlite3`` + ``assets/icons/``."""

    def __init__(
        self,
        *,
        database: LocalDatabase | None = None,
        asset_root: str | Path | None = None,
    ) -> None:
        self._database = database
        self._asset_root = Path(asset_root) if asset_root is not None else resolve_asset_root()
        self._tab_cache: dict[str, _TabIconBank] = {}
        self._card_cache: dict[str, _CardIconBank] = {}
        self._rerank_icon_cache: dict[tuple[str, float], tuple[np.ndarray, np.ndarray] | None] = {}
        self._rerank_feat_cache: dict[tuple[str, float, str], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None] = {}
        self._entity_names: dict[str, str] = {}

    def _get_rerank_icon(self, icon_key: str, fill_frac: float) -> tuple[np.ndarray, np.ndarray] | None:
        key = (icon_key, fill_frac)
        if key in self._rerank_icon_cache:
            return self._rerank_icon_cache[key]
        loaded = _load_trimmed_icon_rgba(icon_key, _RERANK_SIZE, fill_frac=fill_frac)
        self._rerank_icon_cache[key] = loaded
        return loaded

    def _get_rerank_features(
        self,
        icon_key: str,
        fill_frac: float,
        disc_tier: str,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None:
        """Lazily cache pre-composited, unit-normalized 44x44 Stage-2 features per (icon, scale, tier)."""
        tier = disc_tier if disc_tier in _TIER_BG_RGB else "neutral"
        key = (icon_key, fill_frac, tier)
        if key in self._rerank_feat_cache:
            return self._rerank_feat_cache[key]
        loaded = self._get_rerank_icon(icon_key, fill_frac)
        if loaded is None:
            self._rerank_feat_cache[key] = None
            return None
        t_rgb_f, t_a = loaded
        bg_vec = np.array(_TIER_BG_RGB[tier], dtype=np.float32)
        comp = t_rgb_f * t_a[:, :, None] + bg_vec[None, None, :] * (1.0 - t_a[:, :, None])
        t_edg = _grad_mag(comp)
        rf, gf, bf = comp[..., 0] / 255.0, comp[..., 1] / 255.0, comp[..., 2] / 255.0
        lum = (0.299 * rf + 0.587 * gf + 0.114 * bf) * 0.60
        rg = (rf - gf) * 1.90
        yb = (0.5 * (rf + gf) - bf) * 1.90
        t_opp = np.stack((lum, rg, yb), axis=-1).astype(np.float32)
        rvy, rvx = _RERANK_VALID_IDX
        tv_rgb_raw = comp[rvy, rvx, :]
        tv_opp_raw = t_opp[rvy, rvx, :]
        feat = (
            _normalize_vec(tv_rgb_raw.reshape(-1)),
            _normalize_vec(tv_opp_raw.reshape(-1)),
            _normalize_vec(t_edg[rvy, rvx].reshape(-1)),
            np.concatenate((tv_rgb_raw / 255.0, tv_opp_raw), axis=-1).astype(np.float32),
        )
        self._rerank_feat_cache[key] = feat
        return feat

    def _ensure_tier_matrices(self, bank: _TabIconBank, disc_tier: str) -> _TierMatrices:
        tier = disc_tier if disc_tier in _TIER_BG_RGB else "neutral"
        cached = bank.tier_mats.get(tier)
        if cached is not None:
            return cached
        bg_vec = np.array(_TIER_BG_RGB[tier], dtype=np.float32)
        comp = bank.fine_rgb * bank.fine_alpha[:, :, :, None] + bg_vec[None, None, None, :] * (1.0 - bank.fine_alpha[:, :, :, None])
        c_edge = _grad_mag(comp)

        vy, vx = _FINE_VALID_IDX
        cy, cx = _FINE_CENTER_IDX
        rgb_valid = comp[:, vy, vx, :].reshape(len(bank.cids), -1)
        edge_valid = c_edge[:, vy, vx].reshape(len(bank.cids), -1)
        rgb_ctr = comp[:, cy, cx, :].reshape(len(bank.cids), -1)

        if bank.compact_rgb is not None and bank.compact_alpha is not None:
            comp_c = bank.compact_rgb * bank.compact_alpha[:, :, :, None] + bg_vec[None, None, None, :] * (1.0 - bank.compact_alpha[:, :, :, None])
            c_edge_c = _grad_mag(comp_c)
            mat_rgb_c = _normalize_rows(comp_c[:, vy, vx, :].reshape(len(bank.cids), -1))
            mat_edge_c = _normalize_rows(c_edge_c[:, vy, vx].reshape(len(bank.cids), -1))
        else:
            mat_rgb_c = _normalize_rows(rgb_valid)
            mat_edge_c = _normalize_rows(edge_valid)

        tm = _TierMatrices(
            mat_rgb=_normalize_rows(rgb_valid),
            mat_edge=_normalize_rows(edge_valid),
            mat_ctr=_normalize_rows(rgb_ctr),
            mat_rgb_c=mat_rgb_c,
            mat_edge_c=mat_edge_c,
        )
        bank.tier_mats[tier] = tm
        return tm

    def _ensure_tab_bank(self, tab: str, *, locale: str = DEFAULT_LANGUAGE) -> _TabIconBank:
        cache_key = f"{tab}:{normalize_language(locale)}"
        if cache_key in self._tab_cache:
            return self._tab_cache[cache_key]
        domains = TAB_CATALOG_DOMAINS.get(tab, ())
        if not domains or self._asset_root is None:
            empty = _TabIconBank((), (), (), (), (), np.zeros((0, _DESC_DIM), dtype=np.float32), None, None, ())
            self._tab_cache[cache_key] = empty
            return empty

        cids: list[str] = []
        names: list[str] = []
        doms: list[str] = []
        ekinds: list[str] = []
        icon_keys: list[str] = []
        vecs: list[np.ndarray] = []
        f_rgbs: list[np.ndarray] = []
        f_alphas: list[np.ndarray] = []
        c_rgbs: list[np.ndarray] = []
        c_alphas: list[np.ndarray] = []
        is_seeds: list[bool] = []
        plant_dedup_vecs: list[np.ndarray] = []

        def _populate(db: LocalDatabase) -> None:
            placeholders = ",".join("?" for _ in domains)
            domain_priority = {
                "recipes": 0, "fruits": 1, "luca_fruits": 2, "fish": 3, "shore_creatures": 4, "insects": 5,
                "seeds": 6, "crops": 7, "flowers": 8, "materials": 9, "wood": 10,
                "shells": 11, "trees": 12, "consumables": 13, "plants": 14,
            }
            rows = sorted(
                db.connection.execute(
                    f"SELECT id, canonical_id, canonical_name, domain, entity_kind, category FROM catalog_entities "
                    f"WHERE active=1 AND domain IN ({placeholders}) ORDER BY id",
                    domains,
                ).fetchall(),
                key=lambda r: (domain_priority.get(str(r["domain"]), 50), int(r["id"])),
            )
            seen_icon_sigs: set[str] = set()
            for r in rows:
                dom = str(r["domain"])
                cat = str(r["category"] or "")
                ek = str(r["entity_kind"] or "")
                if dom == "consumables":
                    if tab == "consumables" and cat in ("cooking_ingredient", "farming_supply", "tool"):
                        continue
                    if tab == "farming_materials" and cat not in ("cooking_ingredient", "farming_supply"):
                        continue
                cid = str(r["canonical_id"])
                icon_path = resolve_entity_icon(self._asset_root, canonical_id=cid)
                if icon_path is None:
                    continue
                try:
                    icon_sig = hashlib.sha256(icon_path.read_bytes()).hexdigest()
                except OSError:
                    icon_sig = str(icon_path)
                if icon_sig in seen_icon_sigs:
                    continue
                seen_icon_sigs.add(icon_sig)
                desc = extract_catalog_backpack_descriptor(icon_path)
                if desc is None:
                    continue
                seed_flag = (dom == "seeds") or (dom == "flowers" and ek == "flower_seed")
                # Picked flowers & seed jars sit slightly smaller (~0.75-0.76) inside the circular disc
                if seed_flag:
                    fill = 0.76
                elif dom == "flowers":
                    fill = 0.74
                else:
                    fill = 0.80
                fine = _load_trimmed_icon_rgba(icon_path, _FINE_SIZE, fill_frac=fill)
                if fine is None:
                    continue
                compact = _load_trimmed_icon_rgba(icon_path, _FINE_SIZE, fill_frac=0.62)
                if compact is None:
                    compact = fine
                # Deduplicate near-identical seedling/withered-plant clone icons inside `plants`
                # (different game_item_ids that share identical dirt-mound artwork) so they never cancel margin!
                if dom == "plants":
                    pv = _normalize_vec((fine[0] * fine[1][:, :, None]).reshape(-1))
                    if plant_dedup_vecs:
                        sims = np.dot(np.stack(plant_dedup_vecs, axis=0), pv)
                        if float(sims.max()) >= 0.992:
                            continue
                    plant_dedup_vecs.append(pv)

                loc_name = resolve_localized_entity_name(db, cid, locale, fallback=str(r["canonical_name"])) or str(r["canonical_name"])
                cids.append(cid)
                names.append(loc_name)
                doms.append(dom)
                ekinds.append(ek)
                icon_keys.append(str(icon_path))
                vecs.append(desc)
                f_rgbs.append(fine[0])
                f_alphas.append(fine[1])
                c_rgbs.append(compact[0])
                c_alphas.append(compact[1])
                is_seeds.append(seed_flag)
                self._entity_names[cid] = loc_name

        if self._database is not None:
            _populate(self._database)
        elif Path(BUNDLED_CATALOG).is_file():
            with LocalDatabase(BUNDLED_CATALOG, read_only=True) as db:
                _populate(db)

        mat = np.stack(vecs, axis=0).astype(np.float32) if vecs else np.zeros((0, _DESC_DIM), dtype=np.float32)
        frgb = np.stack(f_rgbs, axis=0).astype(np.float32) if f_rgbs else None
        falpha = np.stack(f_alphas, axis=0).astype(np.float32) if f_alphas else None
        crgb = np.stack(c_rgbs, axis=0).astype(np.float32) if c_rgbs else None
        calpha = np.stack(c_alphas, axis=0).astype(np.float32) if c_alphas else None
        bank = _TabIconBank(
            tuple(cids), tuple(names), tuple(doms), tuple(ekinds), tuple(icon_keys),
            mat, frgb, falpha, crgb, calpha, tuple(is_seeds),
        )
        self._tab_cache[cache_key] = bank
        return bank

    def _ensure_tab(self, tab: str, *, locale: str = DEFAULT_LANGUAGE) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], np.ndarray]:
        """Backward-compatible accessor returning ``(cids, names, icon_keys, coarse_mat)``."""
        b = self._ensure_tab_bank(tab, locale=locale)
        return b.cids, b.names, b.icon_keys, b.coarse_mat

    def _ensure_card_bank(self, *, locale: str = DEFAULT_LANGUAGE) -> _CardIconBank:
        """Build BLAS-indexed DIY Inspo Card & Furniture bank composited onto card cream."""
        norm_loc = normalize_language(locale)
        if norm_loc in self._card_cache:
            return self._card_cache[norm_loc]
        if self._asset_root is None:
            empty = _CardIconBank((), (), None, None, None)
            self._card_cache[norm_loc] = empty
            return empty

        cids: list[str] = []
        names: list[str] = []
        f_rgbs: list[np.ndarray] = []
        f_alphas: list[np.ndarray] = []

        def _populate(db: LocalDatabase) -> None:
            rows = db.connection.execute(
                """SELECT canonical_id, canonical_name, domain
                   FROM catalog_entities
                   WHERE active=1 AND domain IN ('diy_cards', 'furniture')
                   ORDER BY CASE domain WHEN 'diy_cards' THEN 0 ELSE 1 END, id"""
            ).fetchall()
            seen_icon_paths: set[str] = set()
            for r in rows:
                cid = str(r["canonical_id"])
                icon_path = resolve_entity_icon(self._asset_root, canonical_id=cid)
                if icon_path is None:
                    continue
                icon_key = str(icon_path)
                if icon_key in seen_icon_paths:
                    continue
                seen_icon_paths.add(icon_key)
                fine = _load_trimmed_icon_rgba(icon_path, _FINE_SIZE, fill_frac=0.84)
                if fine is None:
                    continue
                loc_name = resolve_localized_entity_name(db, cid, norm_loc, fallback=str(r["canonical_name"])) or str(r["canonical_name"])
                cids.append(cid)
                names.append(loc_name)
                f_rgbs.append(fine[0])
                f_alphas.append(fine[1])

        if self._database is not None:
            _populate(self._database)
        elif Path(BUNDLED_CATALOG).is_file():
            with LocalDatabase(BUNDLED_CATALOG, read_only=True) as db:
                _populate(db)

        if not f_rgbs:
            empty = _CardIconBank((), (), None, None, None)
            self._card_cache[norm_loc] = empty
            return empty

        rgb_arr = np.stack(f_rgbs, axis=0)
        a_arr = np.stack(f_alphas, axis=0)
        card_bg = np.array([245.0, 241.0, 224.0], dtype=np.float32)
        comp = rgb_arr * a_arr[:, :, :, None] + card_bg[None, None, None, :] * (1.0 - a_arr[:, :, :, None])
        edge = _grad_mag(comp)

        # Coarse 12x12 pooled representation for instant Top-32 filtering (<0.05 ms!)
        coarse = comp.reshape(len(cids), _CARD_COARSE_SIZE, 2, _CARD_COARSE_SIZE, 2, 3).mean(axis=(2, 4))
        coarse_mat = _normalize_rows(coarse.reshape(len(cids), -1))
        fine_rgb = _normalize_rows(comp.reshape(len(cids), -1))
        fine_edge = _normalize_rows(edge.reshape(len(cids), -1))

        bank = _CardIconBank(tuple(cids), tuple(names), coarse_mat, fine_rgb, fine_edge)
        self._card_cache[norm_loc] = bank
        return bank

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
        old = self._tab_cache.get(cache_key)
        vec = np.asarray(descriptor, dtype=np.float32)
        norm = float(np.linalg.norm(vec))
        if norm > 1e-6:
            vec = vec / norm
        if old is None:
            new_bank = _TabIconBank(
                (canonical_id,), (display_name,), (tab,), ("synthetic",),
                (f"synthetic:{canonical_id}",), vec[None, :], None, None, None, None, (False,),
            )
        else:
            new_mat = np.vstack([old.coarse_mat, vec[None, :]]) if old.coarse_mat.shape[0] > 0 else vec[None, :]
            new_bank = _TabIconBank(
                old.cids + (canonical_id,),
                old.names + (display_name,),
                old.domains + (tab,),
                old.entity_kinds + ("synthetic",),
                old.icon_keys + (f"synthetic:{canonical_id}",),
                new_mat,
                None,
                None,
                None,
                None,
                old.is_seed + (False,),
            )
        self._tab_cache[cache_key] = new_bank
        self._entity_names[canonical_id] = display_name

    def match_tilted_card(
        self,
        rgb: np.ndarray,
        cx: int,
        cy: int,
        radius: int,
        *,
        locale: str = DEFAULT_LANGUAGE,
        top_k: int = 3,
    ) -> tuple[str | None, str | None, float, float, float, bool, tuple[tuple[str, float], ...]]:
        """Coarse-to-fine BLAS de-rotated DIY Inspo Card matcher (<1.2 ms/card!)."""
        bank = self._ensure_card_bank(locale=locale)
        if bank.fine_rgb is None or len(bank.cids) == 0:
            return None, None, 0.0, 0.0, 0.0, True, ()
        h, w = rgb.shape[:2]
        rc = max(10, int(round(radius * 0.96)))
        x0, y0 = max(0, cx - rc), max(0, cy - rc)
        x1, y1 = min(w, cx + rc), min(h, cy + rc)
        if (x1 - x0) < 16 or (y1 - y0) < 16:
            return None, None, 0.0, 0.0, 0.0, True, ()

        pil_patch = Image.fromarray(rgb[y0:y1, x0:x1])
        rot = pil_patch.rotate(17.0, resample=Image.Resampling.BILINEAR)
        rw, rh = rot.size
        in_r = max(6, int(round(rw * 0.285)))
        pad_px = max(2, round(in_r * (2.0 / _FINE_SIZE)))
        base_crop = rot.crop((
            max(0, rw // 2 - in_r - pad_px),
            max(0, rh // 2 - in_r - pad_px),
            min(rw, rw // 2 + in_r + pad_px),
            min(rh, rh // 2 + in_r + pad_px),
        )).resize((_FINE_SIZE + 4, _FINE_SIZE + 4), Image.Resampling.BILINEAR)
        base_arr = np.asarray(base_crop, dtype=np.float32)
        base_edge = _grad_mag(base_arr)

        # Stage 1: Coarse 12x12 BLAS filter -> Top-48 candidates (<0.05 ms!)
        c_live = base_arr[2:2 + _FINE_SIZE, 2:2 + _FINE_SIZE].reshape(_CARD_COARSE_SIZE, 2, _CARD_COARSE_SIZE, 2, 3).mean(axis=(1, 3))
        c_scores = bank.coarse_mat @ _normalize_vec(c_live.reshape(-1))
        cand_n = min(48, len(c_scores))
        cand_idx = np.argsort(c_scores)[::-1][:cand_n]

        sub_rgb = bank.fine_rgb[cand_idx]
        sub_edge = bank.fine_edge[cand_idx]
        best_scores = np.full(cand_n, -1.0, dtype=np.float32)
        for dy, dx in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
            live = base_arr[2 + dy:2 + dy + _FINE_SIZE, 2 + dx:2 + dx + _FINE_SIZE]
            le = base_edge[2 + dy:2 + dy + _FINE_SIZE, 2 + dx:2 + dx + _FINE_SIZE]
            sc_rgb = sub_rgb @ _normalize_vec(live.reshape(-1))
            sc_edg = sub_edge @ _normalize_vec(le.reshape(-1))
            best_scores = np.maximum(best_scores, 0.62 * sc_rgb + 0.38 * sc_edg)

        k = min(top_k, cand_n)
        local_order = np.argsort(best_scores)[::-1][:k]
        top1_local = int(local_order[0])
        top1_idx = int(cand_idx[top1_local])
        top1_score = float(best_scores[top1_local])
        top2_score = float(best_scores[int(local_order[1])]) if k >= 2 else 0.0
        margin = max(0.0, top1_score - top2_score)
        top_cands = tuple((bank.cids[int(cand_idx[int(li)])], round(float(best_scores[int(li)]), 4)) for li in local_order)
        conf = max(0.0, min(1.0, 0.72 * max(0.0, top1_score) + 0.28 * min(1.0, margin / 0.08)))
        accepted = (top1_score >= 0.56 and margin >= 0.045) or (top1_score >= 0.68 and margin >= 0.018)
        if accepted:
            return bank.cids[top1_idx], bank.names[top1_idx], round(conf, 4), round(top1_score, 4), round(margin, 4), False, top_cands
        return None, None, round(conf, 4), round(top1_score, 4), round(margin, 4), True, top_cands

    def match(
        self,
        tab: str,
        descriptor: np.ndarray | None,
        *,
        rgb: np.ndarray | None = None,
        center: tuple[int, int] | None = None,
        radius: int | None = None,
        disc_tier: str = "neutral",
        rim_rgb: tuple[float, float, float] | None = None,
        locale: str = DEFAULT_LANGUAGE,
        min_score: float = 0.68,
        min_margin: float = 0.025,
        strong_score: float = 0.88,
        top_k: int = 3,
    ) -> tuple[str | None, str | None, float, float, float, bool, tuple[tuple[str, float], ...]]:
        """Pre-composited global BLAS ZNCC matching across ALL tab-scoped catalog icons (<1 ms/slot!)."""
        if descriptor is None:
            return None, None, 0.0, 0.0, 0.0, True, ()
        bank = self._ensure_tab_bank(tab, locale=locale)
        if bank.coarse_mat.shape[0] == 0:
            return None, None, 0.0, 0.0, 0.0, True, ()

        # Synthetic / descriptor-only fallback (used by synthetic unit tests)
        if bank.fine_rgb is None or rgb is None or center is None or radius is None:
            coarse_scores = bank.coarse_mat @ descriptor
            k = min(top_k, len(coarse_scores))
            order = np.argsort(coarse_scores)[::-1][:k]
            top1_idx = int(order[0])
            top1_score = float(coarse_scores[top1_idx])
            top2_score = float(coarse_scores[int(order[1])]) if k >= 2 else 0.0
            margin = max(0.0, top1_score - top2_score)
            top_cands = tuple((bank.cids[int(i)], round(float(coarse_scores[int(i)]), 4)) for i in order)
            conf = max(0.0, min(1.0, 0.72 * max(0.0, top1_score) + 0.28 * min(1.0, margin / 0.10)))
            accepted = (top1_score >= min_score) and (margin >= min_margin or top1_score >= strong_score)
            if accepted:
                return bank.cids[top1_idx], bank.names[top1_idx], round(conf, 4), round(top1_score, 4), round(margin, 4), False, top_cands
            return None, None, round(conf, 4), round(top1_score, 4), round(margin, 4), True, top_cands

        # Stage 1: Multi-scale pre-composited BLAS global scan over ALL N items in this tab
        # (evaluates BOTH normal fill and compact fill=0.62 so compact items like Egg, Stone,
        # Ores, Hybrid Flowers, and small insects are never dropped before Stage-2 re-ranking!)
        tm = self._ensure_tier_matrices(bank, disc_tier)
        h, w = rgb.shape[:2]
        cx, cy = center
        rc = max(8, int(round(radius * 1.00)))
        pad_s = max(2, round(rc * (2.0 / _FINE_SIZE)))
        y0, y1 = max(0, cy - rc - pad_s), min(h, cy + rc + pad_s)
        x0, x1 = max(0, cx - rc - pad_s), min(w, cx + rc + pad_s)
        if (y1 - y0) < 12 or (x1 - x0) < 12:
            return None, None, 0.0, 0.0, 0.0, True, ()

        crop_pil = Image.fromarray(rgb[y0:y1, x0:x1])
        base_live = np.asarray(
            crop_pil.resize((_FINE_SIZE + 4, _FINE_SIZE + 4), Image.Resampling.BILINEAR),
            dtype=np.float32,
        )
        base_edge = _grad_mag(base_live)
        vy, vx = _FINE_VALID_IDX
        cy_i, cx_i = _FINE_CENTER_IDX

        live0 = base_live[2:2 + _FINE_SIZE, 2:2 + _FINE_SIZE]
        edge0 = base_edge[2:2 + _FINE_SIZE, 2:2 + _FINE_SIZE]
        v_rgb0 = _normalize_vec(live0[vy, vx, :].reshape(-1))
        v_edg0 = _normalize_vec(edge0[vy, vx].reshape(-1))
        v_ctr0 = _normalize_vec(live0[cy_i, cx_i, :].reshape(-1))

        sc_rgb0 = tm.mat_rgb @ v_rgb0
        sc_edg0 = tm.mat_edge @ v_edg0
        sc_ctr0 = tm.mat_ctr @ v_ctr0
        prelim_norm = 0.50 * sc_rgb0 + 0.30 * sc_edg0 + 0.20 * sc_ctr0

        sc_rgb_c0 = tm.mat_rgb_c @ v_rgb0
        sc_edg_c0 = tm.mat_edge_c @ v_edg0
        prelim_comp = 0.62 * sc_rgb_c0 + 0.38 * sc_edg_c0

        prelim = np.maximum(prelim_norm, prelim_comp)

        cand_n = min(32, len(prelim))
        cand_idx = np.argsort(prelim)[::-1][:cand_n]

        sub_rgb = tm.mat_rgb[cand_idx]
        sub_edge = tm.mat_edge[cand_idx]
        sub_ctr = tm.mat_ctr[cand_idx]
        sub_rgb_c = tm.mat_rgb_c[cand_idx]
        sub_edge_c = tm.mat_edge_c[cand_idx]
        best_full = sc_rgb0[cand_idx].copy()
        best_edge = sc_edg0[cand_idx].copy()
        best_ctr = sc_ctr0[cand_idx].copy()
        best_comp_rgb = sc_rgb_c0[cand_idx].copy()
        best_comp_edge = sc_edg_c0[cand_idx].copy()

        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            live_s = base_live[2 + dy:2 + dy + _FINE_SIZE, 2 + dx:2 + dx + _FINE_SIZE]
            edge_s = base_edge[2 + dy:2 + dy + _FINE_SIZE, 2 + dx:2 + dx + _FINE_SIZE]
            vr_s = _normalize_vec(live_s[vy, vx, :].reshape(-1))
            ve_s = _normalize_vec(edge_s[vy, vx].reshape(-1))
            vc_s = _normalize_vec(live_s[cy_i, cx_i, :].reshape(-1))
            best_full = np.maximum(best_full, sub_rgb @ vr_s)
            best_edge = np.maximum(best_edge, sub_edge @ ve_s)
            best_ctr = np.maximum(best_ctr, sub_ctr @ vc_s)
            best_comp_rgb = np.maximum(best_comp_rgb, sub_rgb_c @ vr_s)
            best_comp_edge = np.maximum(best_comp_edge, sub_edge_c @ ve_s)

        fine_scores = np.maximum(
            0.50 * best_full + 0.30 * best_edge + 0.20 * best_ctr,
            0.62 * best_comp_rgb + 0.38 * best_comp_edge,
        )
        local_order = np.argsort(fine_scores)[::-1]

        # Seed jar / seed packet boost before Stage-2 selection
        if len(local_order) >= 2 and bank.is_seed[int(cand_idx[int(local_order[0])])] and bank.is_seed[int(cand_idx[int(local_order[1])])]:
            seed_scores = 0.30 * best_full + 0.15 * best_edge + 0.55 * best_ctr
            for li in range(cand_n):
                if bank.is_seed[int(cand_idx[li])]:
                    fine_scores[li] = max(float(fine_scores[li]), float(seed_scores[li]))
            local_order = np.argsort(fine_scores)[::-1]

        # Stage 2: High-Resolution (36x36) Multi-Scale Discriminative Opponent-Chroma Re-Ranking
        # Runs over Top-6 candidates whenever Stage-1 top-1/margin is not overwhelmingly decisive.
        s1_top1 = float(fine_scores[int(local_order[0])])
        s1_top2 = float(fine_scores[int(local_order[1])]) if cand_n >= 2 else 0.0
        s1_margin = max(0.0, s1_top1 - s1_top2)
        needs_stage2 = (s1_top1 < 0.86) or (s1_margin < 0.065)

        if needs_stage2 and cand_n >= 2:
            rerank_n = min(6, cand_n)
            rr_cands = [int(cand_idx[int(li)]) for li in local_order[:rerank_n]]
            pad_r = max(2, round(rc * (2.0 / _RERANK_SIZE)))
            ry0, ry1 = max(0, cy - rc - pad_r), min(h, cy + rc + pad_r)
            rx0, rx1 = max(0, cx - rc - pad_r), min(w, cx + rc + pad_r)
            live_rr_pad = np.asarray(
                Image.fromarray(rgb[ry0:ry1, rx0:rx1]).resize(
                    (_RERANK_SIZE + 4, _RERANK_SIZE + 4), Image.Resampling.BILINEAR
                ),
                dtype=np.float32,
            )
            edge_rr_pad = _grad_mag(live_rr_pad)
            rvy, rvx = _RERANK_VALID_IDX

            rf_p, gf_p, bf_p = live_rr_pad[..., 0] / 255.0, live_rr_pad[..., 1] / 255.0, live_rr_pad[..., 2] / 255.0
            opp_rr_pad = np.stack((
                (0.299 * rf_p + 0.587 * gf_p + 0.114 * bf_p) * 0.60,
                (rf_p - gf_p) * 1.90,
                (0.5 * (rf_p + gf_p) - bf_p) * 1.90,
            ), axis=-1).astype(np.float32)

            shift_rgb_list: list[np.ndarray] = []
            shift_opp_list: list[np.ndarray] = []
            shift_edg_list: list[np.ndarray] = []
            shift_raw_list: list[np.ndarray] = []
            for dy, dx in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)):
                l_rgb = live_rr_pad[2 + dy:2 + dy + _RERANK_SIZE, 2 + dx:2 + dx + _RERANK_SIZE]
                l_edg = edge_rr_pad[2 + dy:2 + dy + _RERANK_SIZE, 2 + dx:2 + dx + _RERANK_SIZE]
                l_opp = opp_rr_pad[2 + dy:2 + dy + _RERANK_SIZE, 2 + dx:2 + dx + _RERANK_SIZE]
                lv_rgb = l_rgb[rvy, rvx, :]
                lv_opp = l_opp[rvy, rvx, :]
                shift_rgb_list.append(_normalize_vec(lv_rgb.reshape(-1)))
                shift_opp_list.append(_normalize_vec(lv_opp.reshape(-1)))
                shift_edg_list.append(_normalize_vec(l_edg[rvy, rvx].reshape(-1)))
                shift_raw_list.append(np.concatenate((lv_rgb / 255.0, lv_opp), axis=-1).astype(np.float32))

            live_rgb_mat = np.stack(shift_rgb_list, axis=1)  # (D_rgb, 5)
            live_opp_mat = np.stack(shift_opp_list, axis=1)  # (D_opp, 5)
            live_edg_mat = np.stack(shift_edg_list, axis=1)  # (D_edg, 5)

            # Gather cached pre-composited Stage-2 template vectors for all (cand, scale) pairs
            # and score ALL 5 shifts simultaneously via 3 single BLAS gemm calls (<0.5 ms total!)
            t_rgb_rows: list[np.ndarray] = []
            t_opp_rows: list[np.ndarray] = []
            t_edg_rows: list[np.ndarray] = []
            t_raw_rows: list[np.ndarray] = []
            t_owner: list[int] = []
            for j, c_idx in enumerate(rr_cands):
                ik = bank.icon_keys[c_idx]
                scales = (0.70, 0.76, 0.82) if bank.is_seed[c_idx] else (0.60, 0.70, 0.80)
                for ff in scales:
                    ft = self._get_rerank_features(ik, ff, disc_tier)
                    if ft is None:
                        continue
                    t_rgb_rows.append(ft[0])
                    t_opp_rows.append(ft[1])
                    t_edg_rows.append(ft[2])
                    t_raw_rows.append(ft[3])
                    t_owner.append(j)

            rr_base_scores = np.full(rerank_n, -1.0, dtype=np.float32)
            rr_best_shift: list[int] = [0] * rerank_n
            rr_best_feat: list[np.ndarray | None] = [None] * rerank_n

            if t_rgb_rows:
                sc_mat = (
                    0.42 * (np.stack(t_rgb_rows, axis=0) @ live_rgb_mat)
                    + 0.36 * (np.stack(t_opp_rows, axis=0) @ live_opp_mat)
                    + 0.22 * (np.stack(t_edg_rows, axis=0) @ live_edg_mat)
                )  # (T, 5)
                row_best_sh = np.argmax(sc_mat, axis=1)
                row_best_sc = sc_mat[np.arange(len(t_owner)), row_best_sh]
                for ti, owner_j in enumerate(t_owner):
                    sc_val = float(row_best_sc[ti])
                    if sc_val > float(rr_base_scores[owner_j]):
                        rr_base_scores[owner_j] = sc_val
                        rr_best_shift[owner_j] = int(row_best_sh[ti])
                        rr_best_feat[owner_j] = t_raw_rows[ti]

            # Discriminative-Variance Weighted Re-Ranking over the Top-4 aligned 44x44 templates:
            # Sharply focuses on distinguishing stickers, petals, fruit dots, and markings!
            rr_order = np.argsort(rr_base_scores)[::-1]
            top_feats = [rr_best_feat[int(i)] for i in rr_order[:4] if rr_best_feat[int(i)] is not None]
            if len(top_feats) >= 2:
                feat_stack = np.stack(top_feats, axis=0)  # (K, M, 6)
                pix_var = feat_stack.std(axis=0).mean(axis=-1)  # (M,)
                vmax = float(pix_var.max())
                if vmax > 1e-4:
                    norm_v = pix_var / vmax
                    w_pix = (0.06 + 0.94 * (norm_v ** 1.8)).astype(np.float32)
                    if any(bank.is_seed[rr_cands[int(i)]] for i in rr_order[:2]) and _RERANK_SEED_BOOST is not None:
                        w_pix = w_pix * _RERANK_SEED_BOOST
                    w_sqrt = np.sqrt(w_pix)[:, None]

                    rr_final = np.empty(rerank_n, dtype=np.float32)
                    for j in range(rerank_n):
                        ft = rr_best_feat[j]
                        if ft is None:
                            rr_final[j] = rr_base_scores[j]
                            continue
                        live_raw = shift_raw_list[rr_best_shift[j]]
                        tw = (ft * w_sqrt).reshape(-1)
                        lw = (live_raw * w_sqrt).reshape(-1)
                        tw = tw - float(tw.mean())
                        lw = lw - float(lw.mean())
                        tn = float(np.linalg.norm(tw)) + 1e-6
                        ln = float(np.linalg.norm(lw)) + 1e-6
                        disc_sc = float(np.dot(tw / tn, lw / ln))
                        rr_final[j] = 0.44 * float(rr_base_scores[j]) + 0.56 * disc_sc
                else:
                    rr_final = rr_base_scores
            else:
                rr_final = rr_base_scores

            rr_ord2 = np.argsort(rr_final)[::-1]
            # Focused Top-2 direct RGB/Chroma L1 tiebreaker on the Top-12% pixels where
            # Candidate 1 and Candidate 2 differ most (separates near-twin seed packets,
            # flower color variants, dug buds, and similar insects/lobsters cleanly!)
            if rerank_n >= 2:
                i1, i2 = int(rr_ord2[0]), int(rr_ord2[1])
                if float(rr_final[i1]) >= 0.78 and (float(rr_final[i1]) - float(rr_final[i2])) < 0.018:
                    f1, f2 = rr_best_feat[i1], rr_best_feat[i2]
                    if f1 is not None and f2 is not None:
                        diff12 = np.abs(f1 - f2).mean(axis=-1)
                        k_focus = max(24, int(round(len(diff12) * 0.12)))
                        focus_idx = np.argpartition(diff12, -k_focus)[-k_focus:]
                        l1_raw = shift_raw_list[rr_best_shift[i1]]
                        l2_raw = shift_raw_list[rr_best_shift[i2]]
                        d1 = float(np.abs(f1[focus_idx] - l1_raw[focus_idx]).mean())
                        d2 = float(np.abs(f2[focus_idx] - l2_raw[focus_idx]).mean())
                        s1_l1 = max(0.0, 1.0 - d1 * 1.45)
                        s2_l1 = max(0.0, 1.0 - d2 * 1.45)
                        rr_final[i1] = 0.65 * float(rr_final[i1]) + 0.35 * s1_l1
                        rr_final[i2] = 0.65 * float(rr_final[i2]) + 0.35 * s2_l1
                        rr_ord2 = np.argsort(rr_final)[::-1]

            k = min(top_k, rerank_n)
            top1_idx = rr_cands[int(rr_ord2[0])]
            top1_score = float(rr_final[int(rr_ord2[0])])
            top2_score = float(rr_final[int(rr_ord2[1])]) if k >= 2 else 0.0
            margin = max(0.0, top1_score - top2_score)
            top_cands = tuple(
                (bank.cids[rr_cands[int(ri)]], round(float(rr_final[int(ri)]), 4))
                for ri in rr_ord2[:k]
            )
            conf = max(0.0, min(1.0, 0.72 * max(0.0, top1_score) + 0.28 * min(1.0, margin / 0.08)))
            accepted = (
                (top1_score >= 0.56 and margin >= 0.040)
                or (top1_score >= 0.66 and margin >= 0.018)
                or (top1_score >= 0.78 and margin >= 0.008)
                or (top1_score >= 0.88 and margin >= 0.003)
            )
            if accepted:
                return bank.cids[top1_idx], bank.names[top1_idx], round(conf, 4), round(top1_score, 4), round(margin, 4), False, top_cands
            return None, None, round(conf, 4), round(top1_score, 4), round(margin, 4), True, top_cands

        k = min(top_k, cand_n)
        top1_local = int(local_order[0])
        top1_idx = int(cand_idx[top1_local])
        top1_score = float(fine_scores[top1_local])
        top2_score = float(fine_scores[int(local_order[1])]) if k >= 2 else 0.0
        margin = max(0.0, top1_score - top2_score)
        top_cands = tuple(
            (bank.cids[int(cand_idx[int(li)])], round(float(fine_scores[int(li)]), 4))
            for li in local_order[:k]
        )

        conf = max(0.0, min(1.0, 0.72 * max(0.0, top1_score) + 0.28 * min(1.0, margin / 0.10)))
        accepted = (
            (top1_score >= 0.56 and margin >= 0.045)
            or (top1_score >= 0.65 and margin >= 0.022)
            or (top1_score >= 0.78 and margin >= 0.010)
        )
        if accepted:
            return bank.cids[top1_idx], bank.names[top1_idx], round(conf, 4), round(top1_score, 4), round(margin, 4), False, top_cands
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
    h, w = a.shape
    win = np.hanning(h)[:, None].astype(np.float32)
    fa = np.fft.rfft2(a * win)
    fb = np.fft.rfft2(b * win)
    cross = fa * np.conj(fb)
    denom = np.abs(cross) + 1e-6
    corr = np.fft.irfft2(cross / denom, s=(h, w))
    col0 = corr[:, 0]
    peak_idx = int(np.argmax(col0))
    peak_val = float(col0[peak_idx])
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
        return float(np.dot(row_a.signature, row_b.signature)) * 0.65
    sim = float(np.dot(row_a.signature, row_b.signature))
    n_slots = max(1, len(row_a.slots))
    exact_matches = 0
    cid_mismatches = 0
    qty_mismatches = 0
    star_mismatches = 0
    tier_mismatches = 0
    for sa, sb in zip(row_a.slots, row_b.slots):
        same_cid = (sa.canonical_id is not None and sa.canonical_id == sb.canonical_id)
        if sa.canonical_id is not None and sb.canonical_id is not None and sa.canonical_id != sb.canonical_id:
            cid_mismatches += 1
        if sa.quantity != sb.quantity:
            qty_mismatches += 1
        if sa.badge_stars != sb.badge_stars:
            star_mismatches += 1
        if sa.disc_tier != sb.disc_tier:
            tier_mismatches += 1
        if sa.quantity == sb.quantity and sa.disc_tier == sb.disc_tier and sa.badge_stars == sb.badge_stars and (same_cid or (sa.canonical_id is None and sb.canonical_id is None)):
            exact_matches += 1
    bonus = 0.06 * (exact_matches / n_slots)
    penalty = (
        0.35 * (cid_mismatches / n_slots)
        + 0.28 * (qty_mismatches / n_slots)
        + 0.25 * (star_mismatches / n_slots)
        + 0.20 * (tier_mismatches / n_slots)
    )
    return max(0.0, min(1.0, sim + bonus - penalty))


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

        phase_res = estimate_vertical_scroll_delta(prev_page.grid_strip_gray, curr_page.grid_strip_gray)
        phase_dy = phase_res[0] if phase_res is not None else None
        phase_resp = phase_res[1] if phase_res is not None else None
        expected_overlap_from_phase: int | None = None
        if phase_dy is not None and phase_resp is not None and phase_resp >= 0.14 and prev_page.panel.row_pitch > 10:
            row_shift = int(round(phase_dy / prev_page.panel.row_pitch))
            if 0 <= row_shift <= len(prev_rows):
                expected_overlap_from_phase = max(0, len(prev_rows) - row_shift)

        max_k = min(len(prev_rows), len(curr_rows))
        best_k = 0
        best_sim = 0.0
        for k in range(1, max_k + 1):
            tail = prev_rows[-k:]
            head = curr_rows[:k]
            sims = [_row_pair_similarity(a, b) for a, b in zip(tail, head)]
            mean_sim = float(sum(sims) / len(sims))
            min_sim = float(min(sims))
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
        target_tabs: Sequence[str] = TARGET_BACKPACK_TABS,
        min_score: float = 0.68,
        min_margin: float = 0.025,
        strong_score: float = 0.88,
    ) -> None:
        self.locale = normalize_language(locale)
        self.catalog_index = catalog_index or BackpackCatalogIndex(database=database, asset_root=asset_root)
        self._ocr_engine = ocr_engine
        self._enable_ocr_digits = bool(enable_ocr_digits)
        self._ocr_init_attempted = ocr_engine is not None
        self.target_tabs = tuple(target_tabs)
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

    def _scan_single_row(
        self,
        rgb: np.ndarray,
        panel: BackpackPanelDetection,
        col_xs: Sequence[int],
        r_idx: int,
        cy_raw: int,
        slot_r: int,
        active_locale: str,
        rec_engine: Any,
        *,
        pre_snapped: Sequence[tuple[int, int, int, float] | None] | None = None,
    ) -> BackpackRowScan | None:
        """Scan one unclipped 4-column row of backpack slots (reusing pre-snapped centers when supplied)."""
        row_slots: list[BackpackSlotScan] = []
        for c_idx, cx_raw in enumerate(col_xs):
            if pre_snapped is not None and c_idx < len(pre_snapped):
                snap = pre_snapped[c_idx]
                if snap is None:
                    continue
                cx, cy, fill_ratio = snap[0], snap[1], snap[3]
                if fill_ratio < 0.36:
                    continue
            else:
                y0, y1_s = max(0, cy_raw - slot_r), min(rgb.shape[0], cy_raw + slot_r)
                x0, x1_s = max(0, cx_raw - slot_r), min(rgb.shape[1], cx_raw + slot_r)
                cell = rgb[y0:y1_s:2, x0:x1_s:2].astype(np.int16)
                if cell.size == 0:
                    continue
                dist_bg = np.abs(cell[:, :, 0] - 234) + np.abs(cell[:, :, 1] - 229) + np.abs(cell[:, :, 2] - 206)
                if float((dist_bg > 26).mean()) < 0.12:
                    continue

                cx, cy, fill_ratio = _refine_slot_center(rgb, cx_raw, cy_raw, slot_r)
                if fill_ratio < 0.36:
                    continue

            desc, disc_tier, rim_rgb = extract_live_slot_descriptor(rgb, cx, cy, slot_r)
            if desc is None:
                continue

            cid, dname, conf, top1, margin, needs_rev, top_cands = self.catalog_index.match(
                panel.tab,
                desc,
                rgb=rgb,
                center=(cx, cy),
                radius=slot_r,
                disc_tier=disc_tier,
                rim_rgb=rim_rgb,
                locale=active_locale,
                min_score=self.min_score,
                min_margin=self.min_margin,
                strong_score=self.strong_score,
            )
            if panel.tab == "consumables" and (needs_rev or top1 < 0.68):
                card_res = self.catalog_index.match_tilted_card(rgb, cx, cy, slot_r, locale=active_locale)
                if (not card_res[5]) and (needs_rev or card_res[3] > top1 + 0.06):
                    cid, dname, conf, top1, margin, needs_rev, top_cands = card_res
                elif needs_rev and card_res[3] > top1 + 0.08:
                    cid, dname, conf, top1, margin, needs_rev, top_cands = card_res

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
        if not row_slots:
            return None
        return BackpackRowScan(
            row_index=r_idx,
            center_y=cy_raw,
            slots=tuple(row_slots),
            signature=_row_signature(row_slots),
        )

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
        if self.target_tabs and panel.tab not in self.target_tabs:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return BackpackPageScan(
                panel=panel,
                rows=(),
                clipped_rows_skipped=0,
                elapsed_ms=round(elapsed_ms, 2),
                source_label=source_label,
                grid_strip_gray=None,
                ignored_tab=True,
            )
        col_xs, row_ys, clipped_skipped = _detect_grid_rows_and_cols(rgb, panel)
        active_locale = normalize_language(locale or self.locale)
        rec_engine = self._get_rec_engine()
        slot_r = max(8, int(round(panel.slot_diameter * 0.50)))

        x1, _y1, pw, _ph = panel.bbox
        gy_top, gy_bot = panel.grid_y_bounds
        gx1 = x1 + int(round(pw * 0.08))
        gx2 = x1 + int(round(pw * 0.78))
        s_step = 4 if pw >= 600 else (2 if pw >= 300 else 1)
        strip_rgb = rgb[gy_top:gy_bot:s_step, gx1:gx2:s_step]
        grid_gray = (
            0.299 * strip_rgb[:, :, 0] + 0.587 * strip_rgb[:, :, 1] + 0.114 * strip_rgb[:, :, 2]
        ).astype(np.float32)

        rows_out: list[BackpackRowScan] = []
        for r_idx, cy_raw in enumerate(row_ys):
            row = self._scan_single_row(rgb, panel, col_xs, r_idx, cy_raw, slot_r, active_locale, rec_engine)
            if row is not None:
                rows_out.append(row)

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
        """Scan a mixed sequence of backpack pages, grouping and stitching per target tab."""
        by_tab: dict[str, list[BackpackPageScan]] = {}
        for idx, img in enumerate(images):
            label = str(img.name) if isinstance(img, Path) else f"page_{idx}"
            page = self.scan_page(img, source_label=label, locale=locale)
            if page is None or page.ignored_tab:
                continue
            by_tab.setdefault(page.panel.tab, []).append(page)
        return {
            tab: stitch_backpack_pages(pages, overlap_threshold=overlap_threshold)
            for tab, pages in by_tab.items()
        }


def _fast_row_thumbnail(
    rgb: np.ndarray,
    col_xs: Sequence[int],
    cy_raw: int,
    slot_r: int,
) -> tuple[np.ndarray, int, tuple[int, ...], list[tuple[int, int, int, float] | None]]:
    """Compute a disc-snapped (<2 ms) 4-column visual + quantity fingerprint for incremental overlap.

    Returns ``(thumb_vec, occupied_count, fast_qtys, pre_snapped_slots)`` so downstream
    ``_scan_single_row`` reuses the exact FFT-snapped disc centers with zero redundant work.
    """
    h, w = rgb.shape[:2]
    r_box = max(8, int(round(slot_r * 0.96)))
    parts: list[np.ndarray] = []
    qtys: list[int] = []
    snapped: list[tuple[int, int, int, float] | None] = []
    occupied = 0
    for cx_raw in col_xs[:4]:
        y0_c, y1_c = max(0, cy_raw - slot_r), min(h, cy_raw + slot_r)
        x0_c, x1_c = max(0, cx_raw - slot_r), min(w, cx_raw + slot_r)
        cell = rgb[y0_c:y1_c:2, x0_c:x1_c:2].astype(np.int16)
        if cell.size == 0 or float(((np.abs(cell[:, :, 0] - 234) + np.abs(cell[:, :, 1] - 229) + np.abs(cell[:, :, 2] - 206)) > 26).mean()) < 0.12:
            parts.append(np.zeros(16 * 16 * 3, dtype=np.float32))
            qtys.append(0)
            snapped.append(None)
            continue
        cx, cy, fill = _refine_slot_center(rgb, cx_raw, cy_raw, slot_r)
        if fill < 0.36:
            parts.append(np.zeros(16 * 16 * 3, dtype=np.float32))
            qtys.append(0)
            snapped.append(None)
            continue
        occupied += 1
        snapped.append((cx, cy, slot_r, fill))
        y0, y1 = max(0, cy - r_box), min(h, cy + r_box)
        x0, x1 = max(0, cx - r_box), min(w, cx + r_box)
        sub = rgb[y0:y1, x0:x1]
        ys = np.linspace(0, max(0, sub.shape[0] - 1), 16).astype(np.intp)
        xs = np.linspace(0, max(0, sub.shape[1] - 1), 16).astype(np.intp)
        thumb = sub[np.ix_(ys, xs)].astype(np.float32)
        parts.append((thumb / 255.0).reshape(-1))
        q_val, _ = read_slot_quantity(rgb, cx, cy, slot_r, rec_engine=None)
        qtys.append(q_val)
    vec = np.concatenate(parts).astype(np.float32)
    vec = vec - float(vec.mean())
    n = float(np.linalg.norm(vec)) + 1e-6
    return (vec / n).astype(np.float32), occupied, tuple(qtys), snapped


@dataclass
class _LiveTabState:
    unique_rows: list[BackpackRowScan]
    prev_page_rows: list[BackpackRowScan]
    prev_page_thumbs: list[tuple[np.ndarray, int, tuple[int, ...]]]
    prev_grid_strip: np.ndarray | None
    transitions: list[PageTransitionAudit]
    page_count: int = 0
    duplicate_rows_removed: int = 0
    gap_warnings: int = 0
    total_elapsed_ms: float = 0.0


class BackpackLiveScrollTracker:
    """100% Read-Only Live Scroll Tracker & Incremental Row Scanner.

    Designed to keep up smoothly with real-time mouse wheel / drag scrolling in Petit Planet:
    - Idle / stationary frames short-circuit in < 6 ms (0 slot matching).
    - Mid-scroll motion-blur frames (when ``require_settle=True``) short-circuit in < 6 ms.
    - Incremental scroll steps (1-5 newly revealed rows) match overlapping head rows against
      the previous page's tail rows using lightweight (<0.5 ms/row) visual thumbnails plus
      FFT vertical phase shift, reusing already-matched ``BackpackRowScan`` entries and
      running full matching ONLY on newly revealed rows!
    - If the player drags/scrolls > 1 full page in a single jump (0 overlapping rows),
      immediately flags ``scroll_gap_detected=True`` so the UI can warn the player rather
      than silently missing items.
    """

    def __init__(
        self,
        scanner: BackpackScanner | None = None,
        *,
        require_settle: bool = False,
        unchanged_diff_threshold: float = 2.0,
        motion_diff_threshold: float = 4.5,
        thumb_overlap_threshold: float = 0.90,
        locale: str | None = None,
    ) -> None:
        self.scanner = scanner or BackpackScanner()
        self.require_settle = bool(require_settle)
        self.unchanged_diff_threshold = float(unchanged_diff_threshold)
        self.motion_diff_threshold = float(motion_diff_threshold)
        self.thumb_overlap_threshold = float(thumb_overlap_threshold)
        self.locale = locale
        self._tabs: dict[str, _LiveTabState] = {}
        self._last_raw_strip: np.ndarray | None = None
        self._last_raw_tab: str | None = None

    def reset(self, tab: str | None = None) -> None:
        """Clear accumulated scroll state for one tab or all tabs."""
        if tab is None:
            self._tabs.clear()
            self._last_raw_strip = None
            self._last_raw_tab = None
        else:
            self._tabs.pop(tab, None)
            if self._last_raw_tab == tab:
                self._last_raw_strip = None
                self._last_raw_tab = None

    @staticmethod
    def _extract_fast_strip(rgb: np.ndarray, panel: BackpackPanelDetection) -> np.ndarray:
        x1, _y1, pw, _ph = panel.bbox
        gy_top, gy_bot = panel.grid_y_bounds
        gx1 = x1 + int(round(pw * 0.08))
        gx2 = x1 + int(round(pw * 0.78))
        sub = rgb[gy_top:gy_bot, gx1:gx2]
        ys = np.linspace(0, max(0, sub.shape[0] - 1), 128).astype(np.intp)
        xs = np.linspace(0, max(0, sub.shape[1] - 1), 64).astype(np.intp)
        sampled = sub[np.ix_(ys, xs)].astype(np.float32)
        return (0.299 * sampled[:, :, 0] + 0.587 * sampled[:, :, 1] + 0.114 * sampled[:, :, 2]).astype(np.float32)

    def process_frame(self, image: Any, *, source_label: str = "") -> ScrollFrameUpdate:
        """Process one live frame/image incrementally with <6 ms idle/motion fast-path."""
        t0 = time.perf_counter()
        rgb = _to_rgb_array(image)
        panel = detect_backpack_panel(rgb)
        if panel is None:
            self._last_raw_strip = None
            self._last_raw_tab = None
            return ScrollFrameUpdate(
                status="no_panel", tab=None, new_rows_scanned=0, reused_rows=0,
                total_unique_rows=0, total_unique_slots=0, delta_y_px=None,
                scroll_gap_detected=False, gap_warning_message=None,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )
        if self.scanner.target_tabs and panel.tab not in self.scanner.target_tabs:
            self._last_raw_strip = None
            self._last_raw_tab = None
            return ScrollFrameUpdate(
                status="ignored_tab", tab=panel.tab, new_rows_scanned=0, reused_rows=0,
                total_unique_rows=0, total_unique_slots=0, delta_y_px=None,
                scroll_gap_detected=False, gap_warning_message=None,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            )

        tab = panel.tab
        fast_strip = self._extract_fast_strip(rgb, panel)
        state = self._tabs.get(tab)

        # Live video settle guard: if consecutive raw frames are still moving rapidly, skip in <6 ms!
        if self.require_settle and self._last_raw_tab == tab and self._last_raw_strip is not None:
            raw_diff = float(np.abs(fast_strip - self._last_raw_strip).mean())
            self._last_raw_strip = fast_strip
            if raw_diff > self.motion_diff_threshold:
                tot_r = len(state.unique_rows) if state else 0
                tot_s = sum(len(r.slots) for r in state.unique_rows) if state else 0
                return ScrollFrameUpdate(
                    status="motion_blur", tab=tab, new_rows_scanned=0, reused_rows=0,
                    total_unique_rows=tot_r, total_unique_slots=tot_s, delta_y_px=None,
                    scroll_gap_detected=False, gap_warning_message=None,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )
        else:
            self._last_raw_strip = fast_strip
            self._last_raw_tab = tab

        # Stationary / duplicate frame fast-path (<6 ms!)
        if state is not None and state.prev_grid_strip is not None:
            settled_diff = float(np.abs(fast_strip - state.prev_grid_strip).mean())
            if settled_diff < self.unchanged_diff_threshold:
                tot_s = sum(len(r.slots) for r in state.unique_rows)
                return ScrollFrameUpdate(
                    status="unchanged", tab=tab, new_rows_scanned=0, reused_rows=len(state.prev_page_rows),
                    total_unique_rows=len(state.unique_rows), total_unique_slots=tot_s, delta_y_px=0.0,
                    scroll_gap_detected=False, gap_warning_message=None,
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                )

        # Detect grid rows & compute disc-snapped lightweight per-row thumbnails (<2 ms/row)
        col_xs, row_ys, clipped_skipped = _detect_grid_rows_and_cols(rgb, panel)
        slot_r = max(8, int(round(panel.slot_diameter * 0.50)))
        curr_raw_thumbs = [_fast_row_thumbnail(rgb, col_xs, cy, slot_r) for cy in row_ys]
        curr_thumbs = [(v, occ, q) for v, occ, q, _sn in curr_raw_thumbs]
        curr_snaps = [sn for _v, _occ, _q, sn in curr_raw_thumbs]
        active_locale = normalize_language(self.locale or self.scanner.locale)
        rec_engine = self.scanner._get_rec_engine()

        # First page for this tab -> full scan (reusing pre-snapped disc centers!)
        if state is None:
            rows_out: list[BackpackRowScan] = []
            thumbs_kept: list[tuple[np.ndarray, int, tuple[int, ...]]] = []
            for r_idx, (cy_raw, th, sn) in enumerate(zip(row_ys, curr_thumbs, curr_snaps)):
                row = self.scanner._scan_single_row(
                    rgb, panel, col_xs, r_idx, cy_raw, slot_r, active_locale, rec_engine, pre_snapped=sn,
                )
                if row is not None:
                    rows_out.append(row)
                    thumbs_kept.append(th)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            page = BackpackPageScan(
                panel=panel, rows=tuple(rows_out), clipped_rows_skipped=clipped_skipped,
                elapsed_ms=elapsed_ms, source_label=source_label, grid_strip_gray=fast_strip,
            )
            self._tabs[tab] = _LiveTabState(
                unique_rows=list(rows_out),
                prev_page_rows=list(rows_out),
                prev_page_thumbs=thumbs_kept,
                prev_grid_strip=fast_strip,
                transitions=[],
                page_count=1,
                total_elapsed_ms=elapsed_ms,
            )
            tot_s = sum(len(r.slots) for r in rows_out)
            return ScrollFrameUpdate(
                status="full_scan", tab=tab, new_rows_scanned=len(rows_out), reused_rows=0,
                total_unique_rows=len(rows_out), total_unique_slots=tot_s, delta_y_px=None,
                scroll_gap_detected=False, gap_warning_message=None,
                elapsed_ms=elapsed_ms, page_scan=page,
            )

        # Estimate vertical scroll shift via fast 128x64 FFT phase correlation (<1.5 ms)
        phase_res = estimate_vertical_scroll_delta(state.prev_grid_strip, fast_strip)
        gy_top, gy_bot = panel.grid_y_bounds
        scale_y = float(max(1, gy_bot - gy_top)) / 128.0
        phase_dy = round(phase_res[0] * scale_y, 2) if phase_res is not None else None
        phase_resp = phase_res[1] if phase_res is not None else None

        # Match head[0..k-1] of current page against tail[-k:] of previous page using curve-aligned
        # thumbnails + exact quantity verification (prevents identical-looking seed-jar rows with
        # different quantities like 87 vs 77 from ever colliding!)
        prev_thumbs = state.prev_page_thumbs
        max_k = min(len(prev_thumbs), len(curr_thumbs))
        best_k = 0
        best_sim = 0.0
        for k in range(1, max_k + 1):
            sims: list[float] = []
            valid_k = True
            for (v_a, occ_a, q_a), (v_b, occ_b, q_b) in zip(prev_thumbs[-k:], curr_thumbs[:k]):
                if occ_a != occ_b:
                    valid_k = False
                    break
                qty_diff = sum(1 for qa, qb in zip(q_a, q_b) if qa != qb)
                # Reject if more than 0 slots have differing quantities (or tighten sim sharply)
                if qty_diff > 0:
                    valid_k = False
                    break
                s_val = float(np.dot(v_a, v_b))
                if s_val < (self.thumb_overlap_threshold - 0.05):
                    valid_k = False
                    break
                sims.append(s_val)
            if not valid_k or not sims:
                continue
            mean_s = float(sum(sims) / len(sims))
            if mean_s >= self.thumb_overlap_threshold and (mean_s > best_sim or (abs(mean_s - best_sim) < 0.008 and k > best_k)):
                best_sim = mean_s
                best_k = k

        # Reuse exact already-scanned BackpackRowScan objects for the k overlapping head rows,
        # and run full slot matching ONLY for the newly revealed rows [best_k:]!
        reused_rows: list[BackpackRowScan] = []
        new_rows: list[BackpackRowScan] = []
        kept_thumbs: list[tuple[np.ndarray, int, tuple[int, ...]]] = []
        if best_k > 0:
            for r_idx in range(best_k):
                prev_r = state.prev_page_rows[len(state.prev_page_rows) - best_k + r_idx]
                reused_rows.append(BackpackRowScan(
                    row_index=r_idx,
                    center_y=row_ys[r_idx],
                    slots=prev_r.slots,
                    signature=prev_r.signature,
                ))
                kept_thumbs.append(curr_thumbs[r_idx])
            for r_idx in range(best_k, len(row_ys)):
                row = self.scanner._scan_single_row(
                    rgb, panel, col_xs, r_idx, row_ys[r_idx], slot_r, active_locale, rec_engine,
                    pre_snapped=curr_snaps[r_idx],
                )
                if row is not None:
                    new_rows.append(row)
                    kept_thumbs.append(curr_thumbs[r_idx])
            # Secondary safety check: if best_k == len(curr_thumbs), page is a duplicate
            is_dup = (best_k == len(row_ys))
            gap_detected = False
            gap_msg = None
            state.duplicate_rows_removed += best_k
            state.unique_rows.extend(new_rows)
            status = "unchanged" if is_dup else "incremental_scan"
        else:
            # 0 overlapping rows -> player scrolled/dragged > 1 full page in one jump!
            for r_idx, (cy_raw, th, sn) in enumerate(zip(row_ys, curr_thumbs, curr_snaps)):
                row = self.scanner._scan_single_row(
                    rgb, panel, col_xs, r_idx, cy_raw, slot_r, active_locale, rec_engine, pre_snapped=sn,
                )
                if row is not None:
                    new_rows.append(row)
                    kept_thumbs.append(th)
            # Double-check with full row_signature overlap in case thumbnail shifted slightly
            fallback_k = 0
            fallback_sim = 0.0
            max_fk = min(len(state.prev_page_rows), len(new_rows))
            for k in range(1, max_fk + 1):
                sims = [_row_pair_similarity(a, b) for a, b in zip(state.prev_page_rows[-k:], new_rows[:k])]
                if min(sims) >= 0.58 and (sum(sims) / len(sims)) > fallback_sim:
                    fallback_sim = sum(sims) / len(sims)
                    fallback_k = k
            if fallback_k > 0 and fallback_sim >= 0.72:
                best_k = fallback_k
                best_sim = fallback_sim
                is_dup = (fallback_k == len(new_rows))
                gap_detected = False
                gap_msg = None
                state.duplicate_rows_removed += fallback_k
                state.unique_rows.extend(new_rows[fallback_k:])
                status = "unchanged" if is_dup else "full_scan"
            else:
                is_dup = False
                gap_detected = bool(state.prev_page_rows and new_rows)
                gap_msg = (
                    "scroll_gap_detected: scrolled past >1 page without overlap; slow down slightly to avoid missed rows"
                    if gap_detected
                    else None
                )
                if gap_detected:
                    state.gap_warnings += 1
                state.unique_rows.extend(new_rows)
                status = "full_scan"

        all_curr_rows = reused_rows + new_rows
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        state.transitions.append(PageTransitionAudit(
            from_page=state.page_count - 1,
            to_page=state.page_count,
            overlap_rows=best_k,
            overlap_similarity=round(min(1.0, best_sim), 4),
            phase_delta_y_px=phase_dy,
            phase_response=phase_resp,
            duplicate_page=is_dup,
            gap_warning=gap_detected,
        ))
        state.prev_page_rows = all_curr_rows
        state.prev_page_thumbs = kept_thumbs
        state.prev_grid_strip = fast_strip
        state.page_count += 1
        state.total_elapsed_ms += elapsed_ms

        page = BackpackPageScan(
            panel=panel, rows=tuple(all_curr_rows), clipped_rows_skipped=clipped_skipped,
            elapsed_ms=elapsed_ms, source_label=source_label, grid_strip_gray=fast_strip,
        )
        tot_s = sum(len(r.slots) for r in state.unique_rows)
        return ScrollFrameUpdate(
            status=status, tab=tab, new_rows_scanned=len(new_rows), reused_rows=len(reused_rows),
            total_unique_rows=len(state.unique_rows), total_unique_slots=tot_s,
            delta_y_px=phase_dy, scroll_gap_detected=gap_detected,
            gap_warning_message=gap_msg, elapsed_ms=elapsed_ms, page_scan=page,
        )

    def build_tab_result(self, tab: str) -> BackpackTabStitchResult | None:
        """Export the accumulated deduplicated ``BackpackTabStitchResult`` for ``tab``."""
        state = self._tabs.get(tab)
        if state is None:
            return None
        unique_slots = tuple(slot for row in state.unique_rows for slot in row.slots)
        matched = sum(1 for s in unique_slots if not s.needs_review and s.canonical_id is not None)
        return BackpackTabStitchResult(
            tab=tab,
            page_count=state.page_count,
            unique_rows=tuple(state.unique_rows),
            unique_slots=unique_slots,
            transitions=tuple(state.transitions),
            duplicate_rows_removed=state.duplicate_rows_removed,
            gap_warnings=state.gap_warnings,
            matched_slots=matched,
            needs_review_slots=len(unique_slots) - matched,
            total_elapsed_ms=round(state.total_elapsed_ms, 2),
        )

    def all_results(self) -> dict[str, BackpackTabStitchResult]:
        """Export accumulated deduplicated results for all scanned target tabs."""
        out: dict[str, BackpackTabStitchResult] = {}
        for tab in self._tabs:
            res = self.build_tab_result(tab)
            if res is not None:
                out[tab] = res
        return out


__all__ = [
    "BACKPACK_TAB_ORDER",
    "PRIMARY_BACKPACK_TABS",
    "TARGET_BACKPACK_TABS",
    "TAB_CATALOG_DOMAINS",
    "BackpackCatalogIndex",
    "BackpackLiveScrollTracker",
    "BackpackPageScan",
    "BackpackPanelDetection",
    "BackpackRowScan",
    "BackpackScanner",
    "BackpackSlotScan",
    "BackpackTabStitchResult",
    "PageTransitionAudit",
    "ScrollFrameUpdate",
    "classify_disc_tier",
    "detect_backpack_panel",
    "detect_top_left_badge_stars",
    "estimate_vertical_scroll_delta",
    "extract_catalog_backpack_descriptor",
    "extract_live_slot_descriptor",
    "read_slot_quantity",
    "stitch_backpack_pages",
]
