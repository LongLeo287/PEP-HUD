# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ultra-lightweight CPU circular banner icon matcher (0% GPU, <1ms/match).

Extracts compact 56-float L2-normalized descriptors (4x4 circular-interior
spatial RGB grid + 8-bin saturation-weighted hue histogram) from:
- Verified offline 64x64 catalog PNG icons (lazy on-demand cached in RAM), and
- Live BGRA32 reward-ribbon circular icon ROIs.

Used for three fail-closed banner reliability improvements:
1. Cross-verification of borderline / vowel-repaired OCR matches (blocks wrong
   fuzzy mappings from polluting Activity Overlay and Status Bar).
2. Disambiguation/rescue of ambiguous Vietnamese diacritic OCR candidates.
3. Visual slot-shift continuity (``Slot 1 -> Slot 2``) so rapid consecutive
   banners never double-count or get swallowed.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import threading
import time
from typing import Any, Mapping, Sequence

from .assets import load_asset_manifest, resolve_asset_root, resolve_entity_icon

try:
    import numpy as np
    from PIL import Image
    _CV_DEPS_AVAILABLE = True
except ImportError:  # pragma: no cover - bare clean-install venvs
    np = None  # type: ignore[assignment]
    Image = None  # type: ignore[assignment]
    _CV_DEPS_AVAILABLE = False

_ICON_WORK_SIZE = 32
_WARM_BADGE_BG = (246.0, 244.0, 238.0)

# Calibrated strict thresholds for text-free icon-only backup matching across
# unique-SHA banner-eligible catalog icons (~712 unique icons; 0.05ms dot).
# Pairs with shared icon SHA-256 or narrow (<0.06) top-1 vs top-2 margin stay
# strictly fail-closed rather than guessing.
DEFAULT_ICON_ONLY_MIN_SIMILARITY: float = 0.88
DEFAULT_ICON_ONLY_MIN_MARGIN: float = 0.06


def apply_illuminant_gains(rgb, gains: tuple[float, float, float] | None):
    """Apply bounded RGB white-balance gains on CPU (<0.1ms) without mutating input."""
    if not _CV_DEPS_AVAILABLE or rgb is None or gains is None:
        return rgb
    rg, gg, bg = float(gains[0]), float(gains[1]), float(gains[2])
    if abs(rg - 1.0) <= 1e-3 and abs(gg - 1.0) <= 1e-3 and abs(bg - 1.0) <= 1e-3:
        return rgb
    arr = np.asarray(rgb, dtype=np.float32)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return rgb
    out = arr[:, :, :3].copy()
    out[:, :, 0] *= rg
    out[:, :, 1] *= gg
    out[:, :, 2] *= bg
    return np.clip(np.round(out), 0.0, 255.0).astype(np.uint8)


class IlluminantCache:
    """Lightweight CPU ambient white-balance estimator cached with a 2s TTL.

    Samples a strided 32x20 grid across a live BGRA32 frame (<0.2ms) and computes
    bounded gray-world RGB gains ``(r_gain, g_gain, b_gain)`` so strong orange
    sunset or cool blue night lighting does not degrade HSV stamina digits or
    circular banner icon matching. Neutral daylight frames return ``(1.0, 1.0, 1.0)``.
    """

    def __init__(
        self,
        *,
        ttl_seconds: float = 2.0,
        min_gain: float = 0.72,
        max_gain: float = 1.38,
        neutral_deadband: float = 0.06,
    ) -> None:
        self.ttl_seconds = max(0.1, float(ttl_seconds))
        self.min_gain = float(min_gain)
        self.max_gain = float(max_gain)
        self.neutral_deadband = max(0.0, float(neutral_deadband))
        self._cached_at: float | None = None
        self._cached_gains: tuple[float, float, float] = (1.0, 1.0, 1.0)
        self.recomputes: int = 0

    def reset(self) -> None:
        self._cached_at = None
        self._cached_gains = (1.0, 1.0, 1.0)

    def estimate_rgb(self, rgb) -> tuple[float, float, float]:
        """Estimate bounded ``(r_gain, g_gain, b_gain)`` from an HxWx3 RGB array."""
        if not _CV_DEPS_AVAILABLE or rgb is None:
            return (1.0, 1.0, 1.0)
        arr = np.asarray(rgb, dtype=np.float32)
        if arr.ndim != 3 or arr.shape[2] < 3 or arr.shape[0] < 4 or arr.shape[1] < 4:
            return (1.0, 1.0, 1.0)
        ys = np.linspace(0, arr.shape[0] - 1, min(20, arr.shape[0])).astype(np.intp)
        xs = np.linspace(0, arr.shape[1] - 1, min(32, arr.shape[1])).astype(np.intp)
        sample = arr[np.ix_(ys, xs)][:, :, :3].reshape(-1, 3)
        mx = sample.max(axis=1)
        mn = sample.min(axis=1)
        mid = sample[(mx >= 18.0) & (mn <= 245.0)]
        pts = mid if len(mid) >= 24 else sample
        mean_r = float(pts[:, 0].mean())
        mean_g = float(pts[:, 1].mean())
        mean_b = float(pts[:, 2].mean())
        lum = (mean_r + mean_g + mean_b) / 3.0
        if lum < 12.0:
            return (1.0, 1.0, 1.0)
        max_dev = max(abs(mean_r - lum), abs(mean_g - lum), abs(mean_b - lum)) / lum
        if max_dev <= self.neutral_deadband:
            return (1.0, 1.0, 1.0)
        rg = max(self.min_gain, min(self.max_gain, lum / max(mean_r, 1.0)))
        gg = max(self.min_gain, min(self.max_gain, lum / max(mean_g, 1.0)))
        bg = max(self.min_gain, min(self.max_gain, lum / max(mean_b, 1.0)))
        return (round(rg, 4), round(gg, 4), round(bg, 4))

    def gains_for_frame(self, frame: Any, *, now: float | None = None) -> tuple[float, float, float]:
        """Return cached or freshly sampled RGB gains for a live BGRA32 frame."""
        if not _CV_DEPS_AVAILABLE or frame is None:
            return (1.0, 1.0, 1.0)
        stamp = (
            float(now) if now is not None
            else (
                float(frame.captured_monotonic)
                if getattr(frame, "captured_monotonic", None) is not None
                else time.monotonic()
            )
        )
        if self._cached_at is not None and 0.0 <= (stamp - self._cached_at) < self.ttl_seconds:
            return self._cached_gains
        payload = getattr(frame, "payload", None)
        if payload is None or getattr(frame, "pixel_format", None) != "BGRA32":
            return (1.0, 1.0, 1.0)
        fw = int(getattr(frame, "width", 0))
        fh = int(getattr(frame, "height", 0))
        if fw < 16 or fh < 16:
            return (1.0, 1.0, 1.0)
        stride = int(getattr(frame, "stride", None) or (fw * 4))
        buf = np.frombuffer(payload, dtype=np.uint8)
        if buf.size < (fh - 1) * stride + fw * 4:
            return (1.0, 1.0, 1.0)
        # Sample 20x32 scene grid across the central 80% viewport (skipping HUD rims)
        y0, y1 = max(0, fh // 10), min(fh - 1, fh - max(1, fh // 10))
        x0, x1 = max(0, fw // 10), min(fw - 1, fw - max(1, fw // 10))
        ys = np.linspace(y0, y1, 20).astype(np.intp)
        xs = np.linspace(x0, x1, 32).astype(np.intp)
        rows = np.lib.stride_tricks.as_strided(
            buf, shape=(fh, fw, 4), strides=(stride, 4, 1),
        )
        rgb_grid = rows[np.ix_(ys, xs)][:, :, 2::-1]
        gains = self.estimate_rgb(rgb_grid)
        self._cached_at = stamp
        self._cached_gains = gains
        self.recomputes += 1
        return gains


def _circular_interior_mask(size: int = _ICON_WORK_SIZE):
    yy, xx = np.ogrid[:size, :size]
    center = (size - 1) / 2.0
    radius = size * 0.39  # strictly inside circular white medallion border (78% diameter)
    return ((xx - center) ** 2 + (yy - center) ** 2) <= (radius ** 2)


_CIRCLE_MASK_32 = _circular_interior_mask(_ICON_WORK_SIZE) if _CV_DEPS_AVAILABLE else None


def _rgb_to_hue_hist_8(rgb_01, mask) -> "np.ndarray":
    """Compute 8-bin saturation-weighted hue histogram over masked RGB pixels in [0, 1]."""
    pts = rgb_01[mask]
    if pts.size == 0:
        return np.zeros(8, dtype=np.float32)
    r = pts[:, 0]
    g = pts[:, 1]
    b = pts[:, 2]
    cmax = np.maximum(np.maximum(r, g), b)
    cmin = np.minimum(np.minimum(r, g), b)
    delta = cmax - cmin
    sat = np.where(cmax > 1e-4, delta / np.maximum(cmax, 1e-4), 0.0)
    # Downweight near-white badge background and near-black shadow pixels.
    weight = sat * np.clip((1.0 - np.abs(cmax - 0.58) * 1.4), 0.15, 1.0)
    valid = (delta > 0.06) & (sat > 0.10)
    if not np.any(valid):
        return np.zeros(8, dtype=np.float32)
    rv, gv, bv = r[valid], g[valid], b[valid]
    dv = delta[valid]
    cmaxv = cmax[valid]
    wv = weight[valid]

    hue = np.zeros_like(dv)
    m_r = cmaxv == rv
    m_g = (~m_r) & (cmaxv == gv)
    m_b = (~m_r) & (~m_g)
    hue[m_r] = ((gv[m_r] - bv[m_r]) / dv[m_r]) % 6.0
    hue[m_g] = ((bv[m_g] - rv[m_g]) / dv[m_g]) + 2.0
    hue[m_b] = ((rv[m_b] - gv[m_b]) / dv[m_b]) + 4.0
    hue_01 = (hue / 6.0) % 1.0
    bins = np.clip((hue_01 * 8.0).astype(np.int32), 0, 7)
    hist = np.bincount(bins, weights=wv, minlength=8).astype(np.float32)
    total = float(hist.sum())
    if total > 1e-6:
        hist /= total
    return hist


def _descriptor_from_rgb32(rgb32, *, extra_mask=None) -> "np.ndarray | None":
    """Compute a 56-float L2-normalized descriptor from a 32x32 uint8/float32 RGB array."""
    if not _CV_DEPS_AVAILABLE or rgb32 is None:
        return None
    rgb_01 = np.asarray(rgb32, dtype=np.float32) / 255.0
    if rgb_01.shape[:2] != (_ICON_WORK_SIZE, _ICON_WORK_SIZE) or rgb_01.shape[2] < 3:
        return None
    rgb_01 = rgb_01[:, :, :3]
    mask = _CIRCLE_MASK_32 if extra_mask is None else (_CIRCLE_MASK_32 & np.asarray(extra_mask, dtype=bool))

    # Compute pixel foreground weight (colored / darker artwork stands out from
    # the warm-white circular badge disc across both catalog PNGs and live frames).
    cmax = rgb_01.max(axis=2)
    cmin = rgb_01.min(axis=2)
    sat = np.where(cmax > 1e-4, (cmax - cmin) / np.maximum(cmax, 1e-4), 0.0)
    darkness = np.clip(0.95 - cmax, 0.0, 1.0)
    fg_w = (0.15 + 1.8 * sat + 1.4 * darkness) * mask.astype(np.float32)

    grid = np.zeros((4, 4, 3), dtype=np.float32)
    for gy in range(4):
        y0, y1 = gy * 8, (gy + 1) * 8
        for gx in range(4):
            x0, x1 = gx * 8, (gx + 1) * 8
            cell_w = fg_w[y0:y1, x0:x1]
            w_sum = float(cell_w.sum())
            if w_sum > 1e-5:
                cell_rgb = rgb_01[y0:y1, x0:x1]
                # Center around warm-white medallion neutral so colored artwork
                # drives cosine similarity rather than the shared white badge.
                mean_rgb = (cell_rgb * cell_w[:, :, None]).sum(axis=(0, 1)) / w_sum
                grid[gy, gx] = mean_rgb - np.array([0.82, 0.81, 0.79], dtype=np.float32)

    spatial = grid.reshape(-1)
    s_norm = float(np.linalg.norm(spatial))
    if s_norm > 1e-5:
        spatial = spatial / s_norm

    hue_hist = _rgb_to_hue_hist_8(rgb_01, mask)
    h_norm = float(np.linalg.norm(hue_hist))
    if h_norm > 1e-5:
        hue_hist = hue_hist / h_norm

    # Blend 65% spatial structure/color + 35% global hue distribution
    vec = np.concatenate((spatial * 0.806, hue_hist * 0.592)).astype(np.float32)
    v_norm = float(np.linalg.norm(vec))
    if v_norm <= 1e-6:
        return None
    return vec / v_norm


def extract_catalog_icon_descriptor(icon_path: str | Path) -> "np.ndarray | None":
    """Extract a 56-float visual descriptor from an offline catalog PNG icon."""
    if not _CV_DEPS_AVAILABLE:
        return None
    p = Path(icon_path)
    if not p.is_file():
        return None
    try:
        with Image.open(p) as opened:
            rgba = opened.convert("RGBA")
        arr = np.asarray(rgba, dtype=np.uint8)
        alpha = arr[:, :, 3] > 16
        ys, xs = np.nonzero(alpha)
        if len(xs) < 8:
            return None
        # Trim transparent margins and center inside the 76%-diameter medallion
        # canvas. Mask empty transparent border pixels out of the spatial/hue
        # descriptor so wide/short sprites (e.g. wood:manh-go-vo 64x33) never
        # inject synthetic white background cells that anti-correlate with dark
        # or translucent live game banner backdrops.
        trimmed = rgba.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
        tw, th = trimmed.size
        target_art = round(_ICON_WORK_SIZE * 0.76)
        scale = min(target_art / max(1, tw), target_art / max(1, th))
        nw, nh = max(1, round(tw * scale)), max(1, round(th * scale))
        resized = trimmed.resize((nw, nh), Image.Resampling.BILINEAR)
        ox = (_ICON_WORK_SIZE - nw) // 2
        oy = (_ICON_WORK_SIZE - nh) // 2
        alpha_canvas = Image.new("RGBA", (_ICON_WORK_SIZE, _ICON_WORK_SIZE), (0, 0, 0, 0))
        alpha_canvas.paste(resized, (ox, oy))
        alpha_mask = np.asarray(alpha_canvas, dtype=np.uint8)[:, :, 3] > 24
        aspect_ratio = min(tw, th) / max(1, max(tw, th))
        circle_pixels = max(1, int(np.count_nonzero(_CIRCLE_MASK_32))) if _CIRCLE_MASK_32 is not None else (_ICON_WORK_SIZE * _ICON_WORK_SIZE)
        opaque_frac = int(np.count_nonzero(alpha_mask)) / circle_pixels
        use_alpha_mask = bool(
            (aspect_ratio <= 0.65 or opaque_frac < 0.35)
            and int(np.count_nonzero(alpha_mask)) >= 8
        )
        canvas = Image.new("RGBA", (_ICON_WORK_SIZE, _ICON_WORK_SIZE), (246, 244, 238, 255))
        canvas.alpha_composite(resized, (ox, oy))
        return _descriptor_from_rgb32(
            np.asarray(canvas.convert("RGB"), dtype=np.uint8),
            extra_mask=alpha_mask if use_alpha_mask else None,
        )
    except Exception:
        return None


def extract_live_icon_descriptor(
    frame: Any,
    icon_rect: tuple[int, int, int, int],
    *,
    illuminant_gains: tuple[float, float, float] | None = None,
) -> "np.ndarray | None":
    """Extract a 56-float visual descriptor from a live BGRA32 banner icon ROI (<0.4ms)."""
    if not _CV_DEPS_AVAILABLE or frame is None:
        return None
    payload = getattr(frame, "payload", None)
    if payload is None or getattr(frame, "pixel_format", None) != "BGRA32":
        return None
    x, y, w, h = icon_rect
    if w < 10 or h < 10:
        return None
    fw, fh = int(getattr(frame, "width", 0)), int(getattr(frame, "height", 0))
    if x < 0 or y < 0 or x + w > fw or y + h > fh:
        return None
    stride = int(getattr(frame, "stride", None) or (fw * 4))
    buf = np.frombuffer(payload, dtype=np.uint8)
    if buf.size < (y + h - 1) * stride + (x + w) * 4:
        return None
    rows = np.lib.stride_tricks.as_strided(
        buf[y * stride + x * 4:],
        shape=(h, w, 4),
        strides=(stride, 4, 1),
    )
    # When icon_rect is wider than tall (e.g. calibrated 96x75 icon band where
    # x=0..14 is outer viewport margin scenery outside the circular medallion),
    # horizontally crop to the centered square medallion so the 4x4 spatial grid
    # aligns 1:1 with centered catalog PNG descriptors instead of shifting left.
    if w > h + 4:
        sq_x = min(w - h, max(0, round((w - h) * 0.58)))
        rows = rows[:, sq_x:sq_x + h, :]
        w = h
    # Fast pure-NumPy 32x32 grid sampling avoids Pillow object allocation (<0.3ms).
    ys = np.linspace(0, h - 1, _ICON_WORK_SIZE).astype(np.intp)
    xs = np.linspace(0, w - 1, _ICON_WORK_SIZE).astype(np.intp)
    rgb32 = rows[np.ix_(ys, xs)][:, :, 2::-1]
    if illuminant_gains is not None:
        rgb32 = apply_illuminant_gains(rgb32, illuminant_gains)
    # Reject nearly flat/empty crops (no badge/artwork contrast)
    if int(rgb32.max()) - int(rgb32.min()) < 18:
        return None
    return _descriptor_from_rgb32(rgb32)


def cosine_similarity(vec_a: Any, vec_b: Any) -> float:
    if not _CV_DEPS_AVAILABLE or vec_a is None or vec_b is None:
        return 0.0
    val = float(np.dot(vec_a, vec_b))
    return max(-1.0, min(1.0, val))


class CatalogIconMatcher:
    """Lazy on-demand CPU circular icon verifier, diacritic rescuer, and shift tracker."""

    def __init__(self, *, asset_root: str | Path | None = None, illuminant_ttl: float = 2.0) -> None:
        self._asset_root = resolve_asset_root(asset_root)
        self._cache: dict[str, Any] = {}
        self._catalog_pool: dict[str, str] = {}
        self._icon_only_cids: tuple[str, ...] = ()
        self._icon_only_matrix: Any = None
        self._icon_only_dirty: bool = True
        self._warmup_started: bool = False
        self._lock = threading.RLock()
        self.illuminant_cache = IlluminantCache(ttl_seconds=illuminant_ttl)

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def register_descriptor(self, canonical_id: str, descriptor: Any) -> None:
        """Register or override a descriptor (useful for unit/stress tests)."""
        with self._lock:
            self._cache[canonical_id] = descriptor
            if canonical_id in self._catalog_pool:
                self._icon_only_dirty = True

    def register_catalog_pool(self, entries: Mapping[str, str]) -> None:
        """Register banner-eligible ``{canonical_id: canonical_name}`` for icon-only backup."""
        if not entries:
            return
        with self._lock:
            changed = False
            for cid, cname in entries.items():
                if isinstance(cid, str) and cid and isinstance(cname, str) and cname.strip():
                    if self._catalog_pool.get(cid) != cname.strip():
                        self._catalog_pool[cid] = cname.strip()
                        changed = True
            if changed:
                self._icon_only_dirty = True

    def canonical_name_for(self, canonical_id: str | None) -> str | None:
        if not canonical_id:
            return None
        return self._catalog_pool.get(canonical_id)

    def _unique_sha_pool_cids(self) -> list[str]:
        """Return pool canonical IDs excluding any entities sharing an identical icon asset."""
        with self._lock:
            pool_cids = list(self._catalog_pool.keys())
        if not pool_cids:
            return []
        manifest = load_asset_manifest(self._asset_root) if self._asset_root is not None else None
        entity_icons = manifest.get("entity_icons") if isinstance(manifest, dict) else None
        assets = manifest.get("assets") if isinstance(manifest, dict) else None
        if not isinstance(entity_icons, dict) or not isinstance(assets, dict):
            return pool_cids
        sha_counts: Counter[str] = Counter()
        cid_sha: dict[str, str] = {}
        for cid in pool_cids:
            if cid in self._cache and self._cache[cid] is not None and cid not in entity_icons:
                # Explicitly injected test descriptor without manifest entry.
                continue
            ak = entity_icons.get(cid)
            if not isinstance(ak, str) or not ak:
                continue
            ent = assets.get(ak)
            if not isinstance(ent, dict) or ent.get("kind") != "icon":
                continue
            sha = str(ent.get("sha256") or ent.get("filename") or "")
            if sha:
                sha_counts[sha] += 1
                cid_sha[cid] = sha
        unique: list[str] = []
        for cid in pool_cids:
            sha = cid_sha.get(cid)
            if sha is not None:
                if sha_counts[sha] == 1:
                    unique.append(cid)
            elif cid in self._cache and self._cache[cid] is not None:
                unique.append(cid)
        return unique

    def _build_icon_only_matrix(self) -> int:
        if not _CV_DEPS_AVAILABLE:
            return 0
        eligible = self._unique_sha_pool_cids()
        cids: list[str] = []
        vecs: list[Any] = []
        for cid in eligible:
            vec = self.descriptor_for(cid)
            if vec is not None:
                cids.append(cid)
                vecs.append(vec)
        mat = np.vstack(vecs).astype(np.float32) if vecs else None
        with self._lock:
            self._icon_only_cids = tuple(cids)
            self._icon_only_matrix = mat
            self._icon_only_dirty = False
        return len(cids)

    def warm_icon_only_index(self, *, blocking: bool = False) -> int:
        """Build the vectorized icon-only index (async by default to avoid frame stalls)."""
        if not _CV_DEPS_AVAILABLE:
            return 0
        if blocking:
            return self._build_icon_only_matrix()
        with self._lock:
            if not self._icon_only_dirty and self._icon_only_matrix is not None:
                return len(self._icon_only_cids)
            if self._warmup_started:
                return len(self._icon_only_cids)
            self._warmup_started = True

        def _worker() -> None:
            try:
                self._build_icon_only_matrix()
            finally:
                with self._lock:
                    self._warmup_started = False

        t = threading.Thread(target=_worker, name="PEP-IconOnlyWarmup", daemon=True)
        t.start()
        return len(self._icon_only_cids)

    def match_icon_only(
        self,
        live_vec: Any,
        *,
        min_similarity: float = DEFAULT_ICON_ONLY_MIN_SIMILARITY,
        min_margin: float = DEFAULT_ICON_ONLY_MIN_MARGIN,
        allow_sync_build: bool = False,
    ) -> tuple[str | None, float, float]:
        """High-confidence text-free icon backup match with strict top-1 & margin gates.

        Returns ``(canonical_id_or_None, top1_similarity, top1_minus_top2_margin)``.
        Never blocks a live frame on cold disk I/O unless ``allow_sync_build=True``
        or all pool descriptors are already cached in RAM.
        """
        if not _CV_DEPS_AVAILABLE or live_vec is None:
            return None, 0.0, 0.0
        with self._lock:
            need_build = self._icon_only_dirty or self._icon_only_matrix is None
            pool_keys = tuple(self._catalog_pool.keys())
            all_cached = bool(pool_keys) and all(cid in self._cache for cid in pool_keys)
        if need_build:
            if not pool_keys:
                return None, 0.0, 0.0
            if all_cached or allow_sync_build:
                self._build_icon_only_matrix()
            else:
                self.warm_icon_only_index(blocking=False)
                return None, 0.0, 0.0
        with self._lock:
            mat = self._icon_only_matrix
            cids = self._icon_only_cids
        if mat is None or not cids:
            return None, 0.0, 0.0
        scores = mat @ np.asarray(live_vec, dtype=np.float32)
        if scores.size == 0:
            return None, 0.0, 0.0
        if scores.size == 1:
            top1 = max(-1.0, min(1.0, float(scores[0])))
            margin = top1
            if top1 >= float(min_similarity) and margin >= float(min_margin):
                return cids[0], top1, margin
            return None, top1, margin
        top2_idx = np.argpartition(scores, -2)[-2:]
        i1, i2 = int(top2_idx[0]), int(top2_idx[1])
        if float(scores[i2]) > float(scores[i1]):
            i1, i2 = i2, i1
        top1 = max(-1.0, min(1.0, float(scores[i1])))
        top2 = max(-1.0, min(1.0, float(scores[i2])))
        margin = top1 - top2
        if top1 < float(min_similarity) or margin < float(min_margin):
            return None, top1, margin
        return cids[i1], top1, margin

    def descriptor_for(self, canonical_id: str | None) -> Any:
        if not _CV_DEPS_AVAILABLE or not canonical_id:
            return None
        if canonical_id in self._cache:
            return self._cache[canonical_id]
        icon_path = resolve_entity_icon(self._asset_root, canonical_id=canonical_id)
        vec = extract_catalog_icon_descriptor(icon_path) if icon_path is not None else None
        self._cache[canonical_id] = vec
        return vec

    def extract_live_signature(self, frame: Any, icon_rect: tuple[int, int, int, int]) -> Any:
        gains = self.illuminant_cache.gains_for_frame(frame)
        return extract_live_icon_descriptor(frame, icon_rect, illuminant_gains=gains)

    def similarity(self, live_vec: Any, canonical_id: str | None) -> float | None:
        if live_vec is None or not canonical_id:
            return None
        ref = self.descriptor_for(canonical_id)
        if ref is None:
            return None
        return cosine_similarity(live_vec, ref)

    def verify_candidate(
        self,
        live_vec: Any,
        canonical_id: str | None,
        *,
        min_similarity: float = 0.15,
    ) -> tuple[bool, float | None]:
        """Cross-verify an OCR candidate against its real catalog icon.

        Returns ``(True, score)`` when verified or when no icon asset exists for
        the entity; returns ``(False, score)`` when a verified catalog icon
        clearly contradicts the live circular banner icon.
        """
        score = self.similarity(live_vec, canonical_id)
        if score is None:
            return True, None
        return (score >= float(min_similarity)), score

    def rescue_candidates(
        self,
        live_vec: Any,
        candidate_ids: Sequence[str],
        *,
        min_similarity: float = 0.45,
        min_margin: float = 0.06,
    ) -> tuple[str | None, float]:
        """Pick the unambiguous icon winner among close diacritic OCR candidates."""
        if live_vec is None or not candidate_ids:
            return None, 0.0
        scored: list[tuple[float, str]] = []
        seen: set[str] = set()
        for cid in candidate_ids:
            if not cid or cid in seen:
                continue
            seen.add(cid)
            sim = self.similarity(live_vec, cid)
            if sim is not None:
                scored.append((sim, cid))
        if not scored:
            return None, 0.0
        scored.sort(reverse=True)
        best_score, best_id = scored[0]
        if best_score < float(min_similarity):
            return None, best_score
        if len(scored) >= 2 and (best_score - scored[1][0]) < float(min_margin):
            return None, best_score
        return best_id, best_score

    @staticmethod
    def visual_same_icon(vec_a: Any, vec_b: Any, *, threshold: float = 0.84) -> bool:
        """Return True when two live banner slots display the same circular icon."""
        if vec_a is None or vec_b is None:
            return False
        return cosine_similarity(vec_a, vec_b) >= float(threshold)


__all__ = [
    "CatalogIconMatcher",
    "DEFAULT_ICON_ONLY_MIN_MARGIN",
    "DEFAULT_ICON_ONLY_MIN_SIMILARITY",
    "IlluminantCache",
    "apply_illuminant_gains",
    "cosine_similarity",
    "extract_catalog_icon_descriptor",
    "extract_live_icon_descriptor",
]
