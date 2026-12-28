# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local OCR providers for selected BGRA window regions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import sys
import time
import unicodedata
from pathlib import Path

from .observer import CaptureFrame, OcrResult, VisionResult


DEFAULT_LANGUAGE = "vi-VN"


def _model_dir_candidates() -> tuple[Path, ...]:
    """Return safe, local OCR model locations in precedence order.

    Wheels contain the Python package but the verified ONNX artifacts are
    provisioned separately by ``setup_ocr.ps1``.  Consequently the old
    ``package-parent / models`` guess resolves to ``site-packages/models``
    after an installed entrypoint is used.  Keep an explicit environment
    override, then support source/editable installs and the documented
    workspace runtime without coupling the package to one absolute path.
    """

    locations: list[Path] = []
    configured = os.environ.get("PETIT_PLANET_OCR_MODEL_DIR")
    if configured:
        locations.append(Path(configured).expanduser())
    module_root = Path(__file__).resolve().parent
    locations.extend((
        module_root.parent / "models" / "ocr",
        module_root.parent.parent / "models" / "ocr",
        Path.cwd() / "models" / "ocr",
    ))
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        locations.append(Path(bundle_root) / "models" / "ocr")
    unique: list[Path] = []
    seen: set[str] = set()
    for location in locations:
        key = str(location.resolve()).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(location)
    return tuple(unique)


def _resolve_model_dir() -> Path:
    for location in _model_dir_candidates():
        if (location / "manifest.json").is_file():
            return location
    # Preserve the most actionable path in the eventual diagnostic when the
    # setup has not been run yet.
    return _model_dir_candidates()[0]


MODEL_DIR = _resolve_model_dir()


class OcrUnavailable(RuntimeError):
    """A local OCR dependency, model, language, or pixel input is unavailable."""


# Clean-room 8x12 fallback digit bitmaps (used only if bundled font is unavailable).
_FALLBACK_DIGIT_BITMAPS: dict[str, tuple[str, ...]] = {
    "0": (
        "..####..",
        ".##..##.",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        ".##..##.",
        "..####..",
    ),
    "1": (
        "...###..",
        "..####..",
        ".##.##..",
        "....##..",
        "....##..",
        "....##..",
        "....##..",
        "....##..",
        "....##..",
        "....##..",
        "....##..",
        ".######.",
    ),
    "2": (
        ".######.",
        "##....##",
        "......##",
        "......##",
        ".....##.",
        "....##..",
        "...##...",
        "..##....",
        ".##.....",
        "##......",
        "##......",
        "########",
    ),
    "3": (
        ".######.",
        "##....##",
        "......##",
        "......##",
        ".....##.",
        "..####..",
        ".....##.",
        "......##",
        "......##",
        "......##",
        "##....##",
        ".######.",
    ),
    "4": (
        "....###.",
        "...####.",
        "..##.##.",
        ".##..##.",
        "##...##.",
        "##...##.",
        "########",
        ".....##.",
        ".....##.",
        ".....##.",
        ".....##.",
        ".....##.",
    ),
    "5": (
        "########",
        "##......",
        "##......",
        "##......",
        "#######.",
        "......##",
        "......##",
        "......##",
        "......##",
        "......##",
        "##....##",
        ".######.",
    ),
    "6": (
        "..#####.",
        ".##.....",
        "##......",
        "##......",
        "#######.",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        ".##..##.",
        "..####..",
    ),
    "7": (
        "########",
        "......##",
        ".....##.",
        ".....##.",
        "....##..",
        "....##..",
        "...##...",
        "...##...",
        "..##....",
        "..##....",
        "..##....",
        "..##....",
    ),
    "8": (
        ".######.",
        "##....##",
        "##....##",
        "##....##",
        ".##..##.",
        "..####..",
        ".##..##.",
        "##....##",
        "##....##",
        "##....##",
        "##....##",
        ".######.",
    ),
    "9": (
        "..####..",
        ".##..##.",
        "##....##",
        "##....##",
        "##....##",
        ".#######",
        "......##",
        "......##",
        "......##",
        ".....##.",
        ".##.##..",
        "..###...",
    ),
}

_HSV_TEMPLATE_CACHE: dict[str, tuple[dict[str, object], dict[str, float]]] = {}


class HsvStaminaOcr:
    """Detector-less, clean-room HSV + connected-column stamina digit reader.

    Reads fixed-HUD white normal stamina digits (``6..999``) and orange-red
    low stamina digits (``0..5``) in ``<1ms`` on CPU without invoking neural
    OCR.  Any ambiguous, flooded, or out-of-geometry crop fails closed so the
    caller can fall back cleanly to :class:`OnnxOcrProvider`.
    """

    TEMPLATE_W = 12
    TEMPLATE_H = 16
    MIN_CORRELATION = 0.72
    MIN_MARGIN = 0.08

    def __init__(self, *, font_path: Path | None = None, illuminant_ttl: float = 2.0) -> None:
        from .icon_matcher import IlluminantCache

        self._font_path = font_path
        self._templates: dict[str, object] | None = None
        self._aspect_ref: dict[str, float] | None = None
        self.illuminant_cache = IlluminantCache(ttl_seconds=illuminant_ttl)
        self.diagnostic = "provider=hsv-stamina-fastpath confidence=template-ncc"

    def _ensure_templates(self) -> tuple[dict[str, object], dict[str, float]]:
        if self._templates is not None and self._aspect_ref is not None:
            return self._templates, self._aspect_ref
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont

        font_path = self._font_path
        if font_path is None:
            try:
                from .assets import resolve_font_asset
                font_path = resolve_font_asset()
            except Exception:
                font_path = None
        cache_key = str(font_path.resolve()) if font_path is not None and font_path.is_file() else "__fallback__"
        cached = _HSV_TEMPLATE_CACHE.get(cache_key)
        if cached is not None:
            self._templates, self._aspect_ref = cached
            return cached

        templates: dict[str, object] = {}
        aspect_ref: dict[str, float] = {}
        font = None
        if font_path is not None and font_path.is_file():
            try:
                font = ImageFont.truetype(str(font_path), 44)
            except OSError:
                font = None

        for digit in "0123456789":
            if font is not None:
                canvas = Image.new("L", (64, 64), 0)
                ImageDraw.Draw(canvas).text((10, 4), digit, fill=255, font=font)
                arr = np.asarray(canvas, dtype=np.uint8)
                ys, xs = np.nonzero(arr >= 96)
                crop = Image.fromarray(arr[ys.min():ys.max() + 1, xs.min():xs.max() + 1], mode="L")
                aspect_ref[digit] = float(xs.max() - xs.min() + 1) / float(ys.max() - ys.min() + 1)
            else:
                rows = _FALLBACK_DIGIT_BITMAPS[digit]
                arr = np.array([[255 if ch == "#" else 0 for ch in row] for row in rows], dtype=np.uint8)
                crop = Image.fromarray(arr, mode="L")
                aspect_ref[digit] = 0.42 if digit == "1" else 0.70
            resized = crop.resize((self.TEMPLATE_W, self.TEMPLATE_H), Image.Resampling.BILINEAR)
            vec = np.asarray(resized, dtype=np.float32) * (1.0 / 255.0)
            vec = vec - float(vec.mean())
            norm = float(np.linalg.norm(vec))
            templates[digit] = vec / norm if norm > 1e-6 else vec

        _HSV_TEMPLATE_CACHE[cache_key] = (templates, aspect_ref)
        self._templates, self._aspect_ref = templates, aspect_ref
        return templates, aspect_ref

    def _classify_mask(
        self,
        mask,
        mode: str,
        templates: dict[str, object],
        aspect_ref: dict[str, float],
    ) -> tuple[str | None, float, str]:
        import numpy as np
        from PIL import Image

        if float(mask.mean()) > 0.45:
            return None, 0.0, f"{mode}:flood"
        h_img, w_img = mask.shape
        row_sum = mask.sum(axis=1)
        active_rows = row_sum >= 2
        if not active_rows.any():
            return None, 0.0, f"{mode}:no-rows"
        ys = np.nonzero(active_rows)[0]
        y0, y1 = int(ys[0]), int(ys[-1]) + 1
        span_h = y1 - y0
        if span_h < max(8, int(h_img * 0.28)) or span_h > int(h_img * 0.90):
            return None, 0.0, f"{mode}:bad-h:{span_h}"

        band = mask[y0:y1, :]
        active_cols = band.sum(axis=0) >= 2
        runs: list[tuple[int, int]] = []
        in_run = False
        start = 0
        for x in range(w_img):
            if active_cols[x] and not in_run:
                start = x
                in_run = True
            elif not active_cols[x] and in_run:
                if x - start >= 3:
                    runs.append((start, x))
                in_run = False
        if in_run and w_img - start >= 3:
            runs.append((start, w_img))
        if not (1 <= len(runs) <= 3):
            return None, 0.0, f"{mode}:runs:{len(runs)}"

        digits: list[str] = []
        min_corr = 1.0
        min_margin = 1.0
        min_glyph_h = max(6, min(8, round(band.shape[0] * 0.25)))
        for x0, x1 in runs:
            sub = band[:, x0:x1]
            ry = np.nonzero(sub.any(axis=1))[0]
            if len(ry) < min_glyph_h:
                return None, 0.0, f"{mode}:short-glyph"
            gy0, gy1 = int(ry[0]), int(ry[-1]) + 1
            glyph = sub[gy0:gy1, :]
            gh, gw = glyph.shape
            aspect = gw / max(1, gh)
            if not (0.18 <= aspect <= 1.05):
                return None, 0.0, f"{mode}:aspect:{aspect:.2f}"
            g_img = Image.fromarray((glyph.astype(np.uint8) * 255), mode="L").resize(
                (self.TEMPLATE_W, self.TEMPLATE_H), Image.Resampling.BILINEAR
            )
            vec = np.asarray(g_img, dtype=np.float32) * (1.0 / 255.0)
            vec = vec - float(vec.mean())
            norm = float(np.linalg.norm(vec))
            if norm < 1e-6:
                return None, 0.0, f"{mode}:zero-norm"
            vec /= norm
            scores: list[tuple[float, str]] = []
            for d_ch, tmpl in templates.items():
                a_diff = abs(aspect - aspect_ref[d_ch])
                corr = float(np.sum(vec * tmpl)) - 0.35 * max(0.0, a_diff - 0.14)
                scores.append((corr, d_ch))
            scores.sort(reverse=True)
            best_s, best_d = scores[0]
            margin = best_s - scores[1][0]
            min_corr = min(min_corr, best_s)
            min_margin = min(min_margin, margin)
            digits.append(best_d)

        text = "".join(digits)
        if min_corr >= self.MIN_CORRELATION and min_margin >= self.MIN_MARGIN:
            conf = min(0.995, 0.85 + 0.145 * min(1.0, (min_corr - self.MIN_CORRELATION) / 0.23))
            return text, conf, f"{mode}:corr={min_corr:.3f}:m={min_margin:.3f}"
        return None, max(0.0, min_corr), f"{mode}:ambig:{text}:corr={min_corr:.3f}:m={min_margin:.3f}"

    def read_rgb(
        self,
        rgb,
        *,
        illuminant_gains: tuple[float, float, float] | None = None,
    ) -> tuple[str | None, float, str]:
        """Classify an RGB numpy array (or PIL RGB Image) into ``0..999`` or ``None``."""
        import numpy as np

        if illuminant_gains is not None:
            from .icon_matcher import apply_illuminant_gains
            rgb = apply_illuminant_gains(rgb, illuminant_gains)
        arr = np.asarray(rgb, dtype=np.float32) * (1.0 / 255.0)
        if arr.ndim != 3 or arr.shape[2] < 3 or arr.shape[0] < 10 or arr.shape[1] < 10:
            return None, 0.0, "invalid-shape"
        r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
        mx = np.maximum(np.maximum(r, g), b)
        mn = np.minimum(np.minimum(r, g), b)
        df = mx - mn
        is_rmax = (mx == r) & (df > 1e-5)
        hue_ratio = np.where(is_rmax, (g - b) / np.maximum(df, 1e-5), -9.0)
        orange = is_rmax & (mx >= 0.55) & (df >= 0.35 * mx) & (hue_ratio >= -0.25) & (hue_ratio <= 0.75)
        white = (mx >= 0.76) & (df <= 0.25 * mx)

        templates, aspect_ref = self._ensure_templates()
        min_px = max(14, min(36, round(36 * (arr.shape[0] * arr.shape[1]) / (54 * 82))))
        o_cnt = int(orange.sum())
        w_cnt = int(white.sum())
        if o_cnt >= min_px and o_cnt >= w_cnt:
            return self._classify_mask(orange, "orange", templates, aspect_ref)
        if w_cnt >= min_px:
            text, conf, info = self._classify_mask(white, "white", templates, aspect_ref)
            if text is not None:
                return text, conf, info
            # Bright sea-foam or sand behind crisp white digits can flood the
            # broad white mask; try one tighter bright-core mask before neural
            # fallback, while still refusing uniform glare/snow.
            if info.endswith(":flood") or ":bad-h:" in info:
                tight = (mx >= 0.87) & (df <= 0.14 * mx)
                if int(tight.sum()) >= min_px and float(tight.mean()) <= 0.40:
                    t_text, t_conf, t_info = self._classify_mask(tight, "white-tight", templates, aspect_ref)
                    if t_text is not None:
                        return t_text, t_conf, t_info
            return text, conf, info
        return None, 0.0, "empty"

    def read(self, frame: CaptureFrame, rect: tuple[int, int, int, int]) -> OcrResult:
        """Read stamina digits directly from a BGRA32 ``CaptureFrame`` ROI."""
        import numpy as np

        x, y, width, height = rect
        stride = frame.stride or frame.width * 4
        if (
            frame.pixel_format != "BGRA32" or frame.payload is None
            or stride < frame.width * 4 or len(frame.payload) < stride * frame.height
            or min(width, height) <= 0 or min(x, y) < 0
            or x + width > frame.width or y + height > frame.height
        ):
            return OcrResult({}, 0.0, diagnostic=f"{self.diagnostic} invalid-frame")

        squeeze = getattr(frame, "horizontal_scale", 1.0)
        if squeeze < 1.0:
            crop = _ocr_crop(frame, rect)
            rgb = np.asarray(crop, dtype=np.uint8)
        else:
            raw = np.frombuffer(frame.payload, dtype=np.uint8)
            rows = raw[:frame.height * stride].reshape(frame.height, stride)
            bgra = rows[y:y + height, x * 4:(x + width) * 4].reshape(height, width, 4)
            rgb = bgra[:, :, 2::-1]

        text, conf, info = self.read_rgb(rgb)
        if text is None:
            gains = self.illuminant_cache.gains_for_frame(frame)
            if gains != (1.0, 1.0, 1.0):
                wb_text, wb_conf, wb_info = self.read_rgb(rgb, illuminant_gains=gains)
                if wb_text is not None:
                    text, conf, info = wb_text, wb_conf, f"{wb_info}:wb"
        if text is None:
            return OcrResult({}, 0.0, diagnostic=f"{self.diagnostic} fallback={info}")
        return OcrResult(
            {"stamina_current": text},
            conf,
            {"stamina_current": conf},
            diagnostic=f"{self.diagnostic} {info}",
        )


class UnavailableOcrProvider:
    def __init__(self, diagnostic: str) -> None:
        self.diagnostic = diagnostic

    def read(self, frame: CaptureFrame, vision: VisionResult) -> OcrResult:
        raise OcrUnavailable(self.diagnostic)


def _ocr_crop(frame, rect):
    """Crop in captured coordinates. Only restore documented provider compression."""
    from PIL import Image

    x, y, width, height = rect
    stride = frame.stride or frame.width * 4
    if (
        frame.pixel_format != "BGRA32" or frame.payload is None
        or stride < frame.width * 4 or len(frame.payload) < stride * frame.height
    ):
        raise OcrUnavailable("OCR requires a complete BGRA32 frame")
    if min(width, height) <= 0 or min(x, y) < 0 or x + width > frame.width or y + height > frame.height:
        raise OcrUnavailable(f"OCR ROI {rect} is outside the captured frame")

    crop = Image.frombytes(
        "RGB", (width, height), memoryview(frame.payload)[y * stride + x * 4:], "raw", "BGRX", stride, 1
    )
    if getattr(frame, "hdr_active", False):
        import numpy as np
        from .display_hdr import tonemap_roi_hdr_bgra

        rgb_arr = np.asarray(crop, dtype=np.uint8)
        mapped = tonemap_roi_hdr_bgra(
            rgb_arr,
            hdr_active=True,
            sdr_white_nits=float(getattr(frame, "sdr_white_nits", 203.0)),
        )
        if mapped is not rgb_arr:
            crop = Image.fromarray(mapped, mode="RGB")
    squeeze = getattr(frame, "horizontal_scale", 1.)
    if squeeze < 1:
        natural_width = round(width / max(squeeze, .25))
        crop = crop.resize((natural_width, height), Image.Resampling.LANCZOS)
    return crop


def soft_edge_chebyshev_filter(
    image,
    *,
    soft_edge: int = 24,
    target_rgb: tuple[int, int, int] = (255, 255, 255),
    threshold: int = 72,
):
    """Pure-NumPy Soft-Edge Chebyshev (L-inf) contrast filter preserving anti-aliasing.

    Designed strictly as a low-confidence / high-glare banner OCR fallback for PP-OCRv5:
    instead of harsh binary thresholding (which breaks thin diacritics and strokes),
    pixels within Chebyshev distance ``threshold`` of ``target_rgb`` map to full ink
    and transition smoothly across ``[threshold, threshold + soft_edge]`` onto a clean
    high-contrast canvas.
    """
    from PIL import Image
    import numpy as np

    if isinstance(image, Image.Image):
        rgb = np.asarray(image.convert("RGB"), dtype=np.int16)
    else:
        arr = np.asarray(image)
        if arr.ndim != 3 or arr.shape[2] < 3:
            raise ValueError("soft_edge_chebyshev_filter expects an RGB image or HxWx3+ array")
        rgb = arr[:, :, :3].astype(np.int16)

    t = np.asarray(target_rgb, dtype=np.int16).reshape(1, 1, 3)
    cheb_dist = np.max(np.abs(rgb - t), axis=2).astype(np.float32)
    edge = max(1.0, float(soft_edge))
    low = float(max(0, int(threshold)))
    # Smooth linear ramp: 1.0 inside [0, low], smooth ramp across [low, low + edge], 0.0 beyond.
    alpha = np.clip((low + edge - cheb_dist) / edge, 0.0, 1.0)
    # Render dark anti-aliased ink (20) on clean light paper (245) for PP-OCRv5 accuracy.
    luma = np.clip(np.round(245.0 - alpha * 225.0), 0, 255).astype(np.uint8)
    return Image.fromarray(luma, mode="L").convert("RGB")


def _neutral_glyph_ink_rgb(rgb):
    """Luminance-neutral white/cream banner glyph mask resilient to icy snow and HDR shifts."""
    import numpy as np
    low = rgb.min(axis=2)
    high = rgb.max(axis=2)
    return (low >= 205) & ((high.astype(np.int16) - low.astype(np.int16)) <= 45)


def _clean_banner_canvas(crop):
    """Render isolated white/cream banner lettering as crisp dark ink on white paper."""
    from PIL import Image
    import numpy as np

    rgb = np.asarray(crop.convert("RGB"), dtype=np.uint8)
    ink = _neutral_glyph_ink_rgb(rgb)
    ys, xs = np.nonzero(ink)
    if len(xs) < 24:
        return None
    # Reject flooded bright glare that covers >45% of the crop.
    if float(ink.mean()) > 0.45:
        return None
    canvas = np.full(ink.shape, 245, dtype=np.uint8)
    canvas[ink] = 20
    clean = Image.fromarray(canvas, mode="L").convert("RGB")
    if clean.height < 96:
        scale = min(2.0, 96.0 / max(1, clean.height))
        if scale > 1.05:
            clean = clean.resize(
                (max(1, round(clean.width * scale)), max(1, round(clean.height * scale))),
                Image.Resampling.LANCZOS,
            )
    return clean


def _has_guest_subline_strokes(crop_image, line1_norm_box: tuple[float, float, float, float] | None) -> bool:
    """Ultra-fast (<0.5ms) Layer-A check for dimmer Line-2 guest strokes below Line 1.

    Inspects the un-thresholded original RGB banner crop directly underneath a
    matched Line-1 box (x aligned with Line-1 start, y from line1_bottom + 2px
    to slot_bottom - 6px).  Clean centered local 1-line banners sit lower
    (``ny1 >= 0.70``) and short-circuit in ~2 microseconds with zero extra OCR.
    """
    if line1_norm_box is None:
        return False
    nx0, _ny0, nx1, ny1 = line1_norm_box
    if ny1 > 0.68:
        return False
    cw, ch = crop_image.size
    if cw < 40 or ch < 32:
        return False
    sy0 = min(ch, int(round(ny1 * ch)) + max(1, round(0.02 * ch)))
    sy1 = max(sy0, ch - max(4, round(0.06 * ch)))
    if sy1 - sy0 < max(10, round(0.14 * ch)):
        return False
    sx0 = max(0, int(round(nx0 * cw)) - max(2, round(0.008 * cw)))
    sx1 = min(cw, max(int(round(nx1 * cw)) + 4, sx0 + round(0.35 * cw)))
    if sx1 - sx0 < 20:
        return False
    import numpy as np

    sub = np.asarray(crop_image.crop((sx0, sy0, sx1, sy1)).convert("RGB"), dtype=np.uint8)
    r = sub[:, :, 0].astype(np.int32)
    g = sub[:, :, 1].astype(np.int32)
    b = sub[:, :, 2].astype(np.int32)
    luma = (77 * r + 150 * g + 29 * b) >> 8
    mx = np.maximum(np.maximum(r, g), b)
    mn = np.minimum(np.minimum(r, g), b)
    spread = mx - mn
    flat = luma.ravel()
    k = max(0, min(flat.size - 1, flat.size // 4))
    p25 = int(np.partition(flat, k)[k])
    thresh = max(105, p25 + 26)
    bright = (luma >= thresh) & (spread <= 60)
    bright_cnt = int(np.count_nonzero(bright))
    total = bright.size
    if total == 0 or bright_cnt < 20 or bright_cnt * 100 > total * 45:
        return False
    transitions = np.count_nonzero(bright[:, 1:] != bright[:, :-1], axis=1)
    trans_rows = int(np.count_nonzero(transitions >= 4))
    active_cols = int(np.count_nonzero(bright.sum(axis=0) >= 3))
    min_rows = max(5, round(0.07 * ch))
    min_cols = max(6, round(0.010 * cw))
    return trans_rows >= min_rows and active_cols >= min_cols


def _iter_roi_variants(frame, rect, *, actor=False, single=False, banner=False):
    """Yield preprocessing variants lazily so early-exit reads avoid unused PIL work."""
    from PIL import Image, ImageOps
    crop = _ocr_crop(frame, rect)
    width, height = crop.size
    gray = crop.convert("L")
    low, high = gray.getextrema()
    if high - low < 8:
        return
    yield "crop", crop
    if single:
        return
    if banner:
        clean = _clean_banner_canvas(crop)
        if clean is not None:
            yield "clean", clean
    # The lower-left current-fish label is small at the owner's 2560x1600
    # client size. A bounded 3x Lanczos pass gives the detector enough glyph
    # pixels without allowing arbitrary ROI dimensions to allocate unbounded
    # working images.
    scale = min(3.0, 1024 / max(width, height))
    if actor:
        # Check the native nameplate and one independent scale. A conflicting
        # actor can never be voted away by more expensive OCR variants.
        scale = min(scale, max(1.25, 88 / height))
    scaled = crop.resize((max(1, round(width * scale)), max(1, round(height * scale))), Image.Resampling.LANCZOS)
    yield "upscale", scaled
    if actor:
        return
    contrast = ImageOps.autocontrast(scaled.convert("L"), cutoff=1)
    yield "contrast", contrast
    if banner:
        # Pure-NumPy Soft-Edge Chebyshev fallback (soft_edge=24) triggered ONLY
        # after native crop / clean / upscale / contrast fail on high-glare banners.
        yield "chebyshev_soft", soft_edge_chebyshev_filter(scaled, soft_edge=24)
    # A threshold centered on the stretched gray levels also keeps white
    # lettering on a dark panel available as a separate OCR pass.
    threshold = contrast.point(lambda shade: 255 if shade >= 160 else 0)
    yield "threshold", threshold


def _roi_variants(frame, rect, *, actor=False, single=False, banner=False):
    return dict(_iter_roi_variants(frame, rect, actor=actor, single=single, banner=banner))


def _select_text(readings):
    """Select an observed line using agreement across preprocessing variants."""
    groups: dict[str, dict[str, tuple[str, float | None]]] = {}
    for variant, lines in readings.items():
        for text, score in lines:
            text = " ".join(text.split())
            if not any(char.isalnum() for char in text):
                continue
            if score is not None and (not math.isfinite(score) or not 0 <= score <= 1):
                continue
            key = unicodedata.normalize("NFC", text).casefold()
            best = groups.setdefault(key, {})
            previous = best.get(variant)
            if previous is None or (score or 0) > (previous[1] or 0):
                best[variant] = (text, score)
    ranked = []
    for group in groups.values():
        scores = [score for _, score in group.values() if score is not None]
        # Windows.Media.Ocr provides text and geometry. Variant agreement is
        # a heuristic and an isolated Windows hit stays below the catch gate.
        confidence = sum(scores) / len(scores) if scores else (0.7 if len(group) >= 2 else 0.4)
        text = max(group.values(), key=lambda item: item[1] or 0)[0]
        ranked.append((confidence >= 0.5, len(group), confidence, text, tuple(group)))
    if not ranked:
        return None, 0.0, ()
    _, _, confidence, text, variants = max(ranked, key=lambda item: item[:3])
    return text, confidence, variants


class _RoiOcrProvider:
    def read(self, frame: CaptureFrame, vision: VisionResult) -> OcrResult:
        return self._read(frame, vision)

    def read_banner(self, frame, vision, resolve, *, primary_only=False, max_variants: int | None = None):
        """Retry plausible banner labels using only their own OCR evidence."""
        return self._read(frame, vision, resolve, primary_only=primary_only, max_variants=max_variants)

    def read_diagnostic(self, frame, vision):
        """Bound auxiliary HUD/ownerless reads to one detector pass."""
        return self._read(frame, vision, primary_only=True)

    def _read(self, frame, vision, resolve=None, *, primary_only=False, max_variants: int | None = None):
        texts, scores, candidates, groups = {}, {}, {}, {}
        details = [self.diagnostic]
        for name, rect in vision.regions.items():
            check = resolve if name == "catch_name" else None
            cache = getattr(self, "_roi_cache", None)
            if cache is not None and frame.payload is not None:
                x, y, width, height = rect
                stride = frame.stride or frame.width * 4
                digest = hashlib.blake2s(digest_size=16)
                data = memoryview(frame.payload)
                for row in range(y, y+height):
                    offset = row * stride + x * 4
                    digest.update(data[offset:offset+width*4])
                key = name, rect, digest.digest(), check is not None, getattr(frame, "horizontal_scale", 1.), primary_only
                entry = cache.get(key)
                ttl = .375 if name == "ownership_anchor" else 2.
                if entry and time.monotonic() - entry[0] < ttl:
                    self.cache_hits += 1
                    candidates[name] = entry[3]
                    groups[name] = entry[4]
                    if name == "catch_name":
                        self._last_read_banner_upper_half = bool(entry[5]) if len(entry) > 5 else False
                        self._last_read_banner_left_x_ratio = entry[6] if len(entry) > 6 else None
                        self._last_read_banner_has_line2 = bool(entry[7]) if len(entry) > 7 else False
                        self._last_read_banner_box_geometry_checked = bool(entry[8]) if len(entry) > 8 else False
                        self._last_read_banner_subline_ink = bool(entry[9]) if len(entry) > 9 else False
                    if entry[1]:
                        texts[name], scores[name] = entry[1:3]
                    details.append(f"{name} ROI={rect} identical-pixels")
                    continue
            variant_stream = _iter_roi_variants(
                frame, rect,
                actor=name == "ownership_anchor" and isinstance(self, OnnxOcrProvider),
                single=primary_only,
                banner=check is not None and isinstance(self, OnnxOcrProvider),
            )
            readings = {}
            line2_texts: dict[str, set[str]] = {}
            upper_half_seen = False
            left_x_ratio_seen: float | None = None
            has_line2_seen = False
            box_geometry_checked = False
            subline_ink_seen = False
            raw_crop_image = None
            has_any_variant = False
            crop_resolved_for_subline = False
            for variant, image in variant_stream:
                has_any_variant = True
                if variant == "crop" and raw_crop_image is None:
                    raw_crop_image = image
                # When 'crop' already matched the catalog item and we only need
                # 'upscale' to verify a suspected dim Line-2 guest name, skip
                # 'clean' because _clean_banner_canvas strips dim Line-2 pixels.
                if variant == "clean" and crop_resolved_for_subline:
                    continue
                if hasattr(self, "_last_banner_subline_suspect"):
                    self._last_banner_subline_suspect = False
                if hasattr(self, "_last_banner_upper_half"):
                    self._last_banner_upper_half = False
                if hasattr(self, "_last_banner_left_x_ratio"):
                    self._last_banner_left_x_ratio = None
                if hasattr(self, "_last_banner_has_line2"):
                    self._last_banner_has_line2 = False
                if hasattr(self, "_last_banner_line2_labels"):
                    self._last_banner_line2_labels = set()
                if hasattr(self, "_last_banner_box_geometry_checked"):
                    self._last_banner_box_geometry_checked = False
                if hasattr(self, "_last_banner_line1_norm_box"):
                    self._last_banner_line1_norm_box = None
                if check is not None and hasattr(self, "_read_banner_lines"):
                    self._current_banner_variant = variant
                    self._current_banner_single_pass = bool(max_variants == 1)
                    try:
                        readings[variant] = self._read_banner_lines(image, check)
                    finally:
                        self._current_banner_variant = None
                        self._current_banner_single_pass = False
                else:
                    readings[variant] = self._read_lines(image)
                if getattr(self, "_last_banner_upper_half", False):
                    upper_half_seen = True
                if left_x_ratio_seen is None and getattr(self, "_last_banner_left_x_ratio", None) is not None:
                    left_x_ratio_seen = float(self._last_banner_left_x_ratio)
                if getattr(self, "_last_banner_has_line2", False):
                    has_line2_seen = True
                if getattr(self, "_last_banner_box_geometry_checked", False):
                    box_geometry_checked = True
                # Layer A (<0.5ms): inspect the un-thresholded original RGB crop
                # directly below Line 1 when full-slot OCR has not already
                # detected a Line-2 actor box (catches dim/short 3-letter guest
                # names and prevents 'clean' canvas from erasing Line 2).
                if (check is not None and not has_line2_seen and not subline_ink_seen
                        and raw_crop_image is not None):
                    line1_norm_box = getattr(self, "_last_banner_line1_norm_box", None)
                    if line1_norm_box is not None and _has_guest_subline_strokes(raw_crop_image, line1_norm_box):
                        subline_ink_seen = True
                subline_suspect = bool(
                    getattr(self, "_last_banner_subline_suspect", False)
                    or ((upper_half_seen or subline_ink_seen) and not has_line2_seen)
                )
                line2_texts[variant] = set(getattr(self, "_last_banner_line2_labels", ()))
                if check and cache is not None:
                    # Retain all lines in this variant, including vetoes,
                    # but never pay for further votes on an exact match unless
                    # Line 1 sits in the upper half (guest 2-line layout) and
                    # a dimmer Line 2 player name may only appear on upscale.
                    latest = [(t, s) for t, s in readings[variant] if (s or 0) >= .5]
                    if (variant == "crop" and len(latest) == 1 and subline_suspect
                            and any(s >= .85 and check(t) for t, s in latest)):
                        crop_resolved_for_subline = True
                    if (not (variant in ("crop", "clean") and len(latest) == 1 and subline_suspect)
                            and any(s >= (.85 if len(latest) == 1 else .92) and check(t) for t, s in latest)):
                        break
                    if (len(latest) >= 3 and all(len(t.strip()) <= 1 for t, _ in latest)):
                        break
                    if len(readings) >= 2 and all(len(v) > 1 for v in readings.values()):
                        break
                if cache is not None and variant == "crop" and name != "ownership_anchor":
                    first = readings[variant]
                    if (not (check and subline_suspect)
                            and len(first) == 1 and (first[0][1] or 0) >= (.92 if check else .96)
                            and (check is None or check(first[0][0]))):
                        break
                if cache is not None and len(readings) == 2:
                    text, score, matches = _select_text(readings)
                    if (not (check and subline_suspect and all(len(v) <= 1 for v in readings.values()))
                            and len(matches) == 2 and score >= 0.90 and (check is None or check(text))):
                        break
                    if (check and not subline_suspect
                            and all(len(lines) == 1 and (lines[0][1] or 0) >= .85 for lines in readings.values())):
                        ids = {check(lines[0][0]) for lines in readings.values()}
                        if len(ids) == 1 and isinstance(next(iter(ids)), str):
                            break
                    if not any(readings.values()) and (check is not None or rect[3] >= 160 or image.convert("L").getextrema()[1] < 140):
                        break
                if max_variants is not None and len(readings) >= max_variants:
                    break
            # Co-op Guest Line-2 Safeguard under backlog_pressure / primary_only:
            # if 'crop' detected upper-half Line-1 or subline strokes below
            # Line 1 without confirming Line 2 yet, ALWAYS pay for ONE 'upscale'
            # pass so dim guest names (e.g. 'Cloud') are never bypassed by
            # backlog_pressure=True (fixes live 2026-12-28 f=852 row_2 leak).
            if (
                check is not None
                and has_any_variant
                and (upper_half_seen or subline_ink_seen or getattr(self, "_last_banner_subline_suspect", False))
                and not has_line2_seen
                and "upscale" not in readings
                and raw_crop_image is not None
                and raw_crop_image.width >= 40
                and raw_crop_image.height >= 20
            ):
                from PIL import Image as _PilImage
                up_img = raw_crop_image.resize(
                    (raw_crop_image.width * 2, raw_crop_image.height * 2),
                    _PilImage.Resampling.LANCZOS,
                )
                if hasattr(self, "_last_banner_has_line2"):
                    self._last_banner_has_line2 = False
                if hasattr(self, "_last_banner_line2_labels"):
                    self._last_banner_line2_labels = set()
                if hasattr(self, "_read_banner_lines"):
                    self._current_banner_variant = "upscale"
                    self._current_banner_single_pass = False
                    try:
                        readings["upscale"] = self._read_banner_lines(up_img, check)
                    finally:
                        self._current_banner_variant = None
                        self._current_banner_single_pass = False
                else:
                    readings["upscale"] = self._read_lines(up_img)
                if getattr(self, "_last_banner_has_line2", False):
                    has_line2_seen = True
                if getattr(self, "_last_banner_box_geometry_checked", False):
                    box_geometry_checked = True
                line2_texts["upscale"] = set(getattr(self, "_last_banner_line2_labels", ()))
            if not has_any_variant:
                if name == "catch_name":
                    self._last_read_banner_upper_half = False
                    self._last_read_banner_left_x_ratio = None
                    self._last_read_banner_has_line2 = False
                    self._last_read_banner_box_geometry_checked = False
                    self._last_read_banner_subline_ink = False
                details.append(f"{name} ROI={rect} blank")
                continue
            text, confidence, agreeing = _select_text(readings)
            # For banner crops, preserve dimmer Line-2 guest sub-lines strictly
            # below Line 1 down to 0.30 confidence so a fading/low-contrast
            # guest name stays as an ownership veto; same-baseline non-catalog
            # text and catalog identity lines require >= 0.50.
            def _min_line_score(variant_name: str, raw_line: str) -> float:
                if check is None or check(raw_line):
                    return 0.50
                if box_geometry_checked:
                    return 0.30 if " ".join(raw_line.split()) in line2_texts.get(variant_name, ()) else 0.50
                return 0.30

            groups[name] = tuple(tuple(
                (" ".join(line.split()), float(score)) for line, score in lines
                if line.strip() and score is not None
                and (_min_line_score(vname, line) <= score <= 1)
            ) for vname, lines in readings.items())
            candidates[name] = tuple(dict.fromkeys(item for group in groups[name] for item in group))
            if name == "ownership_anchor":
                labels = {" ".join(line.split()).casefold() for lines in readings.values()
                          for line, score in lines if line.strip() and (score is None or score >= 0.5)}
                if len(labels) != 1:
                    text, confidence = None, 0.0
                    details.append("owner missing or ambiguous")
            if name == "catch_name":
                self._last_read_banner_upper_half = upper_half_seen
                self._last_read_banner_left_x_ratio = left_x_ratio_seen
                self._last_read_banner_has_line2 = has_line2_seen
                self._last_read_banner_box_geometry_checked = box_geometry_checked
                self._last_read_banner_subline_ink = subline_ink_seen
            if cache is not None:
                if len(cache) >= 16:
                    cache.pop(next(iter(cache)))
                cache[key] = (
                    time.monotonic(), text, confidence, candidates[name], groups[name],
                    upper_half_seen, left_x_ratio_seen, has_line2_seen, box_geometry_checked,
                    subline_ink_seen,
                )
            details.append(
                f"{name} ROI={rect} runs={','.join(readings)} "
                f"matched={','.join(agreeing) or 'none'}"
            )
            if text:
                texts[name] = text
                scores[name] = confidence
        return OcrResult(
            texts=texts, confidence=min(scores.values(), default=0.0),
            field_confidence=scores, diagnostic=" | ".join(details), lines=candidates, line_groups=groups,
        )


class WindowsNativeOcrProvider(_RoiOcrProvider):
    """Windows.Media.Ocr via PyWinRT, with an explicit locale boundary."""

    def __init__(self, language: str = DEFAULT_LANGUAGE) -> None:
        if sys.platform != "win32":
            raise OcrUnavailable("Windows Native OCR requires Windows")
        try:
            from winrt.windows.globalization import Language
            from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
            from winrt.windows.media.ocr import OcrEngine
            from winrt.windows.storage.streams import Buffer
            available = ", ".join(item.language_tag for item in OcrEngine.available_recognizer_languages)
            locale = Language(language)
            self._engine = OcrEngine.try_create_from_language(locale) if OcrEngine.is_language_supported(locale) else None
            self._max_dimension = OcrEngine.max_image_dimension
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise OcrUnavailable(f"Windows Native OCR initialization failed: {exc}") from exc
        if self._engine is None:
            raise OcrUnavailable(f"Windows Native OCR language {language} unavailable (installed: {available or 'none'})")
        self._bitmap = SoftwareBitmap
        self._gray8 = BitmapPixelFormat.GRAY8
        self._buffer = Buffer
        self.diagnostic = f"provider=windows-native language={language} confidence=variant-agreement"

    def _read_lines(self, image):
        gray = image.convert("L")
        gray.thumbnail((self._max_dimension, self._max_dimension))
        pixels = gray.tobytes()
        buffer = self._buffer(len(pixels))
        buffer.length = len(pixels)
        memoryview(buffer)[:] = pixels

        async def recognize(bitmap):
            return await self._engine.recognize_async(bitmap)

        with self._bitmap.create_copy_from_buffer(buffer, self._gray8, *gray.size) as bitmap:
            result = asyncio.run(recognize(bitmap))
        return [(line.text, None) for line in result.lines]


def _verify_artifact_file(directory: Path, artifact: dict) -> Path:
    path = directory / artifact["filename"]
    if path.resolve().parent != directory.resolve():
        raise OcrUnavailable(f"PP-OCRv5 model path escapes its directory: {path}")
    with path.open("rb") as model:
        digest = hashlib.file_digest(model, "sha256").hexdigest()
    if digest != artifact["sha256"]:
        raise OcrUnavailable(f"PP-OCRv5 SHA-256 mismatch for {path.name}")
    return path


def _verify_artifact_file_in_dirs(directories: list[Path], artifact: dict) -> Path:
    """Locate and SHA-256-verify an ONNX artifact across candidate directories."""
    last_exc: Exception | None = None
    filename = artifact["filename"]
    for directory in directories:
        if not directory or not directory.is_dir():
            continue
        candidate = directory / filename
        if not candidate.is_file():
            continue
        try:
            return _verify_artifact_file(directory, artifact)
        except OcrUnavailable as exc:
            last_exc = exc
            raise
    if last_exc is not None:
        raise last_exc
    raise OcrUnavailable(f"PP-OCRv5 model missing: {filename} (install required language pack)")


def _dynamic_ocr_pack_dir(data_dir: Path | None = None) -> Path | None:
    try:
        from .lang_packs import lang_packs_dir

        cand = lang_packs_dir(data_dir, create=False) / "ocr"
        if cand.is_dir():
            return cand
    except Exception:
        pass
    return None


def _verified_models(
    directory: Path,
    language: str,
    *,
    data_dir: Path | None = None,
    extra_dirs: tuple[Path, ...] = (),
):
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        configured_langs = manifest["languages"]
        lang_key = str(language or "").strip().replace("_", "-").casefold()
        configured_map = {str(item).strip().replace("_", "-").casefold(): item for item in configured_langs}
        if lang_key not in configured_map:
            short = lang_key.split("-", 1)[0]
            if short in configured_map:
                lang_key = short
            else:
                raise OcrUnavailable(
                    f"PP-OCRv5 language {language} unavailable (configured: {', '.join(configured_langs)})"
                )
        detector_path = _verify_artifact_file(directory, manifest["artifacts"]["detector"])
        recognizers = manifest.get("recognizers")
        lang_rec_map = manifest.get("language_recognizers")
        recognizer_language = manifest["recognizer_language"]
        rec_artifact = manifest["artifacts"]["recognizer"]
        if isinstance(recognizers, dict) and isinstance(lang_rec_map, dict):
            mapped_rec = lang_rec_map.get(lang_key) or lang_rec_map.get(lang_key.split("-", 1)[0])
            if isinstance(mapped_rec, str) and mapped_rec in recognizers:
                rec_artifact = recognizers[mapped_rec]
                recognizer_language = mapped_rec
        rec_dirs: list[Path] = []
        dyn_ocr = _dynamic_ocr_pack_dir(data_dir)
        if dyn_ocr is not None:
            rec_dirs.append(dyn_ocr)
        for ex in extra_dirs:
            if ex is not None:
                rec_dirs.append(Path(ex))
        rec_dirs.append(directory)
        recognizer_path = _verify_artifact_file_in_dirs(rec_dirs, rec_artifact)
        return {"detector": detector_path, "recognizer": recognizer_path}, recognizer_language
    except OcrUnavailable:
        raise
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise OcrUnavailable(f"PP-OCRv5 models unavailable: {exc}. Run .\\setup_ocr.ps1") from exc


def verified_ocr_summary(directory: Path | None = None, *, data_dir: Path | None = None) -> dict[str, object]:
    """Verify the detector and every recognizer present in ``directory`` and ``<data_dir>/lang_packs/ocr/``."""
    model_dir = Path(directory) if directory is not None else _resolve_model_dir()
    manifest_path = model_dir / "manifest.json"
    if not manifest_path.is_file():
        return {"ok": False, "model_dir": str(model_dir), "error": "manifest.json missing"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        det = _verify_artifact_file(model_dir, manifest["artifacts"]["detector"])
        dyn_ocr = _dynamic_ocr_pack_dir(data_dir)
        search_dirs = [d for d in (model_dir, dyn_ocr) if d is not None and d.is_dir()]
        verified_recs: list[str] = []
        seen_keys: set[str] = set()
        recognizers = manifest.get("recognizers")
        if isinstance(recognizers, dict) and recognizers:
            for rec_key, artifact in recognizers.items():
                for sdir in search_dirs:
                    rec_path = sdir / artifact["filename"]
                    if rec_path.is_file():
                        _verify_artifact_file(sdir, artifact)
                        if rec_key not in seen_keys:
                            seen_keys.add(rec_key)
                            verified_recs.append(f"{rec_key}:{rec_path.name}")
                        break
        else:
            rec = _verify_artifact_file(model_dir, manifest["artifacts"]["recognizer"])
            verified_recs.append(f"{manifest.get('recognizer_language', 'latin')}:{rec.name}")
        return {
            "ok": bool(verified_recs),
            "edition": manifest.get("edition", "unified"),
            "detector": det.name,
            "recognizers": verified_recs,
            "languages": list(manifest.get("languages", ())),
        }
    except Exception as exc:
        return {"ok": False, "model_dir": str(model_dir), "error": str(exc)}


_OPENCV_CPU_CONFIGURED = False


def configure_opencv_cpu_only() -> dict[str, object]:
    """Enforce strict CPU-only OpenCV execution (0% GPU/OpenCL, 1 thread)."""
    global _OPENCV_CPU_CONFIGURED
    info: dict[str, object] = {"available": False, "opencl": False, "threads": 1}
    try:
        import cv2

        info["available"] = True
        ocl = getattr(cv2, "ocl", None)
        if ocl is not None and callable(getattr(ocl, "setUseOpenCL", None)):
            ocl.setUseOpenCL(False)
            use_ocl = getattr(ocl, "useOpenCL", None)
            info["opencl"] = bool(use_ocl()) if callable(use_ocl) else False
        set_threads = getattr(cv2, "setNumThreads", None)
        if callable(set_threads):
            set_threads(1)
        get_threads = getattr(cv2, "getNumThreads", None)
        info["threads"] = int(get_threads()) if callable(get_threads) else 1
        _OPENCV_CPU_CONFIGURED = True
    except Exception:
        pass
    return info


_CPU_TOPOLOGY_CACHE: dict[str, int] | None = None
_ORT_THREADS_LOGGED: bool = False


def detect_cpu_topology(*, force_refresh: bool = False) -> dict[str, int]:
    """Inspect Windows P-core / E-core physical topology via ``GetLogicalProcessorInformationEx``.

    Clean-room hybrid-core calibration: on Windows 10/11 Intel 12th–15th gen hybrid
    CPUs, ``Processor.EfficiencyClass`` distinguishes Performance cores (higher class)
    from Efficiency cores (class 0). Fails gracefully to ``os.cpu_count()`` on
    non-Windows or older APIs with zero PII.
    """
    global _CPU_TOPOLOGY_CACHE
    if _CPU_TOPOLOGY_CACHE is not None and not force_refresh:
        return dict(_CPU_TOPOLOGY_CACHE)

    logical = max(1, int(os.cpu_count() or 4))
    result = {
        "logical_cores": logical,
        "physical_cores": max(1, logical // 2) if logical >= 2 else 1,
        "p_cores": 0,
        "e_cores": 0,
        "hybrid": 0,
    }
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            fn = getattr(k32, "GetLogicalProcessorInformationEx", None)
            if fn is not None:
                fn.argtypes = (wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD))
                fn.restype = wintypes.BOOL
                relation_processor_core = 0
                buf_len = wintypes.DWORD(0)
                fn(relation_processor_core, None, ctypes.byref(buf_len))
                if buf_len.value > 0:
                    raw = (ctypes.c_ubyte * buf_len.value)()
                    if fn(relation_processor_core, ctypes.byref(raw), ctypes.byref(buf_len)):
                        buf = bytes(raw[: buf_len.value])
                        offset = 0
                        core_classes: list[int] = []
                        # SYSTEM_LOGICAL_PROCESSOR_INFORMATION_EX header:
                        # DWORD Relationship (4B), DWORD Size (4B)
                        # PROCESSOR_RELATIONSHIP: BYTE Flags (1B), BYTE EfficiencyClass (1B),
                        # BYTE Reserved[20], WORD GroupCount (2B), GROUP_AFFINITY GroupMask[...]
                        while offset + 10 <= len(buf):
                            rel = int.from_bytes(buf[offset : offset + 4], "little")
                            entry_size = int.from_bytes(buf[offset + 4 : offset + 8], "little")
                            if entry_size < 10 or offset + entry_size > len(buf):
                                break
                            if rel == relation_processor_core:
                                eff_class = int(buf[offset + 9])
                                core_classes.append(eff_class)
                            offset += entry_size
                        if core_classes:
                            result["physical_cores"] = len(core_classes)
                            unique_classes = set(core_classes)
                            if len(unique_classes) > 1:
                                max_class = max(unique_classes)
                                result["p_cores"] = sum(1 for c in core_classes if c == max_class)
                                result["e_cores"] = sum(1 for c in core_classes if c < max_class)
                                result["hybrid"] = 1
                            else:
                                result["p_cores"] = len(core_classes)
                                result["e_cores"] = 0
                                result["hybrid"] = 0
        except Exception:
            pass
    _CPU_TOPOLOGY_CACHE = dict(result)
    return result


def recommended_ort_intra_threads(
    cpu_count: int | None = None,
    *,
    topology: Mapping[str, int] | None = None,
) -> int:
    """Return bounded ONNX Runtime intra-op CPU threads (2..4), preferring P-cores on hybrid CPUs."""
    global _ORT_THREADS_LOGGED
    if cpu_count is not None:
        return min(4, max(2, int(cpu_count) // 2))
    topo = dict(topology) if topology is not None else detect_cpu_topology()
    p_cores = int(topo.get("p_cores", 0) or 0)
    e_cores = int(topo.get("e_cores", 0) or 0)
    logical = max(1, int(topo.get("logical_cores", os.cpu_count() or 4) or 4))
    physical = max(1, int(topo.get("physical_cores", max(1, logical // 2)) or 1))
    if p_cores > 0 and e_cores > 0:
        # Hybrid CPU (e.g. Intel 12th-15th gen): calibrate on Performance cores so ORT avoids slow E-cores.
        chosen = min(4, max(2, p_cores // 2 if p_cores >= 6 else p_cores))
    elif physical >= 4:
        chosen = min(4, max(2, physical // 2))
    else:
        chosen = min(4, max(2, logical // 2))
    if not _ORT_THREADS_LOGGED and topology is None:
        _ORT_THREADS_LOGGED = True
        import logging

        logging.getLogger(__name__).info(
            "ONNX Runtime CPU thread calibration: intra_op=%d (physical=%d p_cores=%d e_cores=%d logical=%d)",
            chosen,
            physical,
            p_cores,
            e_cores,
            logical,
        )
    return chosen


def ort_optimized_model_cache_path(
    model_path: Path,
    *,
    data_dir: Path | None = None,
    ort_version: str | None = None,
) -> Path | None:
    """Return `<data_dir>/cache/ort/<stem>.<key>.ort<ver>.optimized.onnx` (fail-open to None)."""
    try:
        resolved_model = Path(model_path).resolve()
        if not resolved_model.is_file():
            return None
        if data_dir is not None:
            base_data = Path(data_dir).expanduser().resolve()
        else:
            from .app_paths import resolve_data_dir

            base_data = resolve_data_dir(create=False)
        cache_dir = base_data / "cache" / "ort"
        cache_dir.mkdir(parents=True, exist_ok=True)
        stat_res = resolved_model.stat()
        key_src = f"{resolved_model.name}:{stat_res.st_size}:{stat_res.st_mtime_ns}".encode("utf-8")
        # Include fast content hash prefix (first+last 64KB + size) so identical models across copies share cache
        h = hashlib.sha256()
        h.update(key_src)
        with resolved_model.open("rb") as fh:
            h.update(fh.read(65536))
            if stat_res.st_size > 65536:
                fh.seek(max(0, stat_res.st_size - 65536))
                h.update(fh.read(65536))
        digest = h.hexdigest()[:16]
        ver_raw = ort_version
        if ver_raw is None:
            import onnxruntime

            ver_raw = str(getattr(onnxruntime, "__version__", "0"))
        ver_slug = "".join(ch if ch.isalnum() or ch in (".", "_") else "_" for ch in ver_raw)
        return cache_dir / f"{resolved_model.stem}.{digest}.ort{ver_slug}.optimized.onnx"
    except Exception:
        return None


def build_ort_session_options(
    *,
    intra_op_num_threads: int | None = None,
    inter_op_num_threads: int = 1,
    optimized_model_filepath: Path | None = None,
    disable_graph_opt: bool = False,
):
    """Build CPU-efficient ONNX Runtime SessionOptions with ``allow_spinning='0'``."""
    import onnxruntime

    sess_opt = onnxruntime.SessionOptions()
    sess_opt.log_severity_level = 4
    sess_opt.enable_cpu_mem_arena = False
    sess_opt.intra_op_num_threads = (
        recommended_ort_intra_threads()
        if intra_op_num_threads is None
        else max(1, int(intra_op_num_threads))
    )
    sess_opt.inter_op_num_threads = max(1, int(inter_op_num_threads))
    sess_opt.graph_optimization_level = (
        onnxruntime.GraphOptimizationLevel.ORT_DISABLE_ALL
        if disable_graph_opt
        else onnxruntime.GraphOptimizationLevel.ORT_ENABLE_ALL
    )
    try:
        sess_opt.add_session_config_entry("session.intra_op.allow_spinning", "0")
    except Exception:
        pass
    if optimized_model_filepath is not None and not disable_graph_opt:
        try:
            Path(optimized_model_filepath).parent.mkdir(parents=True, exist_ok=True)
            sess_opt.optimized_model_filepath = str(Path(optimized_model_filepath).resolve())
        except Exception:
            pass
    return sess_opt


def create_optimized_ort_session(
    model_path: Path,
    *,
    data_dir: Path | None = None,
    intra_op_num_threads: int | None = None,
):
    """Create a CPU-only ONNX Runtime InferenceSession with spinning disabled & disk cache."""
    import onnxruntime

    resolved_model = Path(model_path).resolve()
    ort_ver = str(getattr(onnxruntime, "__version__", "0"))
    cache_path = ort_optimized_model_cache_path(resolved_model, data_dir=data_dir, ort_version=ort_ver)
    providers = ["CPUExecutionProvider"]

    # Fast path: reuse existing pre-optimized model from disk cache (fail-open on corrupt cache).
    if cache_path is not None and cache_path.is_file():
        try:
            if cache_path.stat().st_size > 1024:
                cached_opts = build_ort_session_options(
                    intra_op_num_threads=intra_op_num_threads,
                    inter_op_num_threads=1,
                    optimized_model_filepath=None,
                    disable_graph_opt=True,
                )
                return onnxruntime.InferenceSession(
                    str(cache_path),
                    sess_options=cached_opts,
                    providers=providers,
                )
        except Exception:
            try:
                cache_path.unlink(missing_ok=True)
            except OSError:
                pass

    # Standard path: optimize graph once and write to cache_path (fail-open if cache dir read-only).
    if cache_path is not None:
        try:
            opts = build_ort_session_options(
                intra_op_num_threads=intra_op_num_threads,
                inter_op_num_threads=1,
                optimized_model_filepath=cache_path,
                disable_graph_opt=False,
            )
            return onnxruntime.InferenceSession(
                str(resolved_model),
                sess_options=opts,
                providers=providers,
            )
        except Exception:
            try:
                cache_path.unlink(missing_ok=True)
            except OSError:
                pass

    # Read-only fallback: run in-memory without writing optimized cache file.
    fallback_opts = build_ort_session_options(
        intra_op_num_threads=intra_op_num_threads,
        inter_op_num_threads=1,
        optimized_model_filepath=None,
        disable_graph_opt=False,
    )
    return onnxruntime.InferenceSession(
        str(resolved_model),
        sess_options=fallback_opts,
        providers=providers,
    )


_ORT_SESSION_PATCH_LOCK = __import__("threading").Lock()


class OnnxOcrProvider(_RoiOcrProvider):
    """PaddleOCR detection and multi-script recognition from verified local & language-pack artifacts."""

    def __init__(
        self,
        language: str = DEFAULT_LANGUAGE,
        *,
        model_dir: Path | None = None,
        data_dir: Path | None = None,
    ) -> None:
        model_dir = model_dir or _resolve_model_dir()
        paths, recognizer_language = _verified_models(model_dir, language, data_dir=data_dir)
        self.language = language
        self.recognizer_language = recognizer_language
        self._model_dir = model_dir
        self._data_dir = data_dir
        configure_opencv_cpu_only()
        try:
            import onnxruntime  # noqa: F401 - required by RapidOCR's lazy loader
            from rapidocr import ModelType, OCRVersion, RapidOCR
            from rapidocr.inference_engine.onnxruntime.main import OrtInferSession

            intra_threads = recommended_ort_intra_threads()
            det_path = paths["detector"].resolve()
            rec_path = paths["recognizer"].resolve()
            det_session = create_optimized_ort_session(
                det_path,
                data_dir=data_dir,
                intra_op_num_threads=intra_threads,
            )
            rec_session = create_optimized_ort_session(
                rec_path,
                data_dir=data_dir,
                intra_op_num_threads=intra_threads,
            )
            self._det_session = det_session
            self._rec_session = rec_session

            prebound = {
                str(det_path).casefold(): det_session,
                str(rec_path).casefold(): rec_session,
            }

            with _ORT_SESSION_PATCH_LOCK:
                orig_init = OrtInferSession.__init__

                def _bound_ort_init(ort_self, cfg):
                    mp = cfg.get("model_path", None) if hasattr(cfg, "get") else None
                    if mp:
                        try:
                            key = str(Path(mp).resolve()).casefold()
                        except Exception:
                            key = str(mp).casefold()
                        sess = prebound.get(key)
                        if sess is not None:
                            ort_self.session = sess
                            return
                    orig_init(ort_self, cfg)

                OrtInferSession.__init__ = _bound_ort_init
                try:
                    self._engine = RapidOCR(params={
                        "Global.use_cls": False,
                        "Global.text_score": 0.0,
                        "Global.log_level": "error",
                        "Det.ocr_version": OCRVersion.PPOCRV5,
                        "Det.model_type": ModelType.MOBILE,
                        "Det.model_path": str(det_path),
                        "Det.limit_type": "max",
                        # Native banner crops (<=571px) run unscaled at <=640px; 1024 matches
                        # _roi_variants' upscale ceiling so stacked Vietnamese diacritics stay crisp.
                        "Det.limit_side_len": 1024,
                        "Det.mean": [0.485, 0.456, 0.406],
                        "Det.std": [0.229, 0.224, 0.225],
                        "Rec.ocr_version": OCRVersion.PPOCRV5,
                        "Rec.model_type": ModelType.MOBILE,
                        "Rec.model_path": str(rec_path),
                        "Rec.lang_type": recognizer_language,
                        "EngineConfig.onnxruntime.intra_op_num_threads": intra_threads,
                        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                        "EngineConfig.onnxruntime.use_cuda": False,
                        "EngineConfig.onnxruntime.use_dml": False,
                        "EngineConfig.onnxruntime.enable_cpu_mem_arena": False,
                    })
                    if callable(getattr(self._engine, "_load_det_model", None)):
                        self._engine._load_det_model()
                    if callable(getattr(self._engine, "_load_rec_model", None)):
                        self._engine._load_rec_model()
                finally:
                    OrtInferSession.__init__ = orig_init
        except (ImportError, OSError, RuntimeError, TypeError, ValueError) as exc:
            raise OcrUnavailable(f"PP-OCRv5 runtime unavailable: {exc}. Run .\\setup_ocr.ps1") from exc
        self._roi_cache = {}
        self._fast_rec_enabled = True
        self._hsv_stamina = HsvStaminaOcr()
        self.inferences = self.cache_hits = 0
        self.hsv_stamina_hits = self.hsv_stamina_fallbacks = 0
        self.diagnostic = f"provider=pp-ocrv5-onnx language={language} model_language={recognizer_language} confidence=engine-score"

    def _detect_lines(self, image):
        self.inferences += 1
        # RapidOCR keeps the previous call's options. A fixed numeric crop
        # must never disable text detection on a later actor or banner.
        return self._engine(image.convert("RGB"), use_det=True, use_cls=False, use_rec=True)

    def _read_lines(self, image):
        result = self._detect_lines(image)
        return list(zip(result.txts or (), result.scores or ()))

    def _read_split_line(self, image, spans, joined, resolve):
        """Re-read the union of adjacent boxes once, preserving independent lines."""
        from PIL import Image
        import numpy as np
        if not isinstance(image, Image.Image) or image.mode != "RGB":
            return None
        # The opaque white/cream strokes survive the animated scenery under a
        # translucent ribbon across both warm and cool snow/ice lighting.
        area = image.crop((int(spans[0][0]), int(min(s[2] for s in spans)),
                           int(spans[-1][1])+1, int(max(s[3] for s in spans))+1))
        ink = _neutral_glyph_ink_rgb(np.asarray(area, dtype=np.uint8))
        y, x = np.nonzero(ink)
        if len(x) < 30 or x.max()-x.min() < area.width * .65:
            return None
        pad = max(2, round(.07 * image.height))
        mask = Image.fromarray(ink.astype(np.uint8)*255)
        line = mask.crop((x.min()-pad, y.min()-pad, x.max()+pad+1, y.max()+pad+1))
        # Give the recognizer more horizontal separation between diacritics.
        line = line.resize((round(1.3 * line.width), line.height), Image.Resampling.LANCZOS)
        self.inferences += 1
        result = self._engine(line.convert("RGB"), use_det=False, use_cls=False, use_rec=True)
        if not result.txts or len(result.txts) != 1 or not result.scores:
            return None
        label, score = result.txts[0], result.scores[0]
        if not .92 <= score <= 1:
            return None
        # Confirm a missing glyph in an existing word. A different word
        # (including a player or quantity) must remain a separate veto.
        def fold(value):
            return "".join(c for c in unicodedata.normalize("NFD", value.casefold())
                           if not unicodedata.combining(c))
        old, new = fold(joined), fold(label)
        # On frame 482 the detector split the quantity into a lone "2".
        # Only a second reading of these same adjacent boxes can restore
        # a multiplication sign. This is still just one OCR alternative.
        prefix, _, digits = old.rpartition(" ")
        if prefix and digits.isdecimal() and new in (f"{prefix} × {digits}", f"{prefix} ×{digits}"):
            return label, score
        if not resolve(label):
            return None
        if old.count(" ") == new.count(" ") and len(new) == len(old)+1 and any(
                new[:i]+new[i+1:] == old for i in range(len(new))):
            return label, score
        return None

    def _try_fast_rec_banner(self, image, resolve):
        """Ultra-fast ~22ms rec-only path for crisp centered 1-line local banners.

        Strictly gated: requires clean centered 1-line white glyph bounds,
        zero Line-2 guest subline strokes below the glyph band, high recognizer
        confidence (>= 0.92), and an exact catalog resolution. Any ambiguity,
        upper-half guest geometry, or subline stroke falls back immediately to
        the full DBNet det+rec pipeline.
        """
        if not getattr(self, "_fast_rec_enabled", False):
            return None
        engine = getattr(self, "_engine", None)
        if engine is None:
            return None
        try:
            from PIL import Image
            import numpy as np
        except ImportError:
            return None
        if not isinstance(image, Image.Image):
            return None
        img_w, img_h = image.size
        if img_w < 80 or img_h < 24:
            return None
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        ink = _neutral_glyph_ink_rgb(rgb)
        if int(np.count_nonzero(ink)) < 35:
            return None
        # Compute vertical ink profile to confirm single centered line
        row_counts = ink.sum(axis=1)
        active_ys = np.flatnonzero(row_counts >= 2)
        if len(active_ys) < max(6, round(0.14 * img_h)):
            return None
        y0, y1 = int(active_ys[0]), int(active_ys[-1])
        ink_h = y1 - y0 + 1
        cy = (y0 + y1) / 2.0
        # Strictly reject guest 2-line upper-half layout (empirically top<=0.20,
        # center<=0.41, bottom<=0.58) and any tall 2-line stack; only unmistakably
        # centered 1-line local banners (top>=0.21, center>=0.44, bottom>=0.62)
        # may bypass full DBNet det+rec (fixes live 2026-12-28 Co-op leaks).
        if y0 < round(0.21 * img_h) or y1 > round(0.86 * img_h) or y1 < round(0.62 * img_h):
            return None
        if not (0.44 * img_h <= cy <= 0.65 * img_h) or not (0.14 * img_h <= ink_h <= 0.56 * img_h):
            return None
        # Reject any 2-band vertical gap inside [y0..y1] (two stacked lines).
        gap_min = max(3, round(0.03 * img_h))
        empty_run = 0
        for row_cnt in row_counts[y0:y1 + 1]:
            if int(row_cnt) < 2:
                empty_run += 1
                if empty_run >= gap_min:
                    return None
            else:
                empty_run = 0
        col_counts = ink[y0:y1 + 1, :].sum(axis=0)
        active_xs = np.flatnonzero(col_counts >= 2)
        if len(active_xs) < 12:
            return None
        x0, x1 = int(active_xs[0]), int(active_xs[-1])
        if x0 > round(0.30 * img_w) or (x1 - x0) < 18:
            return None
        norm_box = (x0 / img_w, y0 / img_h, (x1 + 1) / img_w, (y1 + 1) / img_h)
        # Fail-closed Co-op guest check (<0.3ms): any text-like strokes below
        # Line 1 immediately bypasses fast-path into full det+rec!
        if _has_guest_subline_strokes(image, norm_box):
            return None
        pad_x = max(4, round(0.10 * img_h))
        pad_y = max(3, round(0.08 * img_h))
        tight = image.crop((
            max(0, x0 - pad_x),
            max(0, y0 - pad_y),
            min(img_w, x1 + 1 + pad_x),
            min(img_h, y1 + 1 + pad_y),
        )).convert("RGB")
        self.inferences += 1
        res = engine(tight, use_det=False, use_cls=False, use_rec=True)
        txts = res.txts or ()
        scores = res.scores or ()
        if len(txts) != 1 or len(scores) != 1:
            return None
        label = " ".join(str(txts[0]).split())
        score = float(scores[0])
        if not label:
            return None
        single_pass = bool(getattr(self, "_current_banner_single_pass", False))
        resolved = bool(resolve(label))
        # Fast-rec already verified single centered 1-line geometry and zero
        # Line-2 guest subline strokes; accept >= 0.85 exact catalog matches
        # immediately (avoiding a redundant 85ms DBNet det+rec pass). Under
        # backlog_pressure (single_pass=True), also return clean single-line
        # non-catalog reads (>= 0.85, len>=4) so downstream icon rescue can run
        # without paying for a second DBNet pass on the same crop.
        if resolved and (0.85 <= score <= 1.0):
            pass
        elif single_pass and (0.85 <= score <= 1.0) and len(label) >= 4:
            pass
        else:
            return None
        self._last_banner_box_geometry_checked = True
        self._last_banner_has_line2 = False
        self._last_banner_line2_labels = set()
        self._last_banner_line1_norm_box = norm_box
        self._last_banner_left_x_ratio = x0 / img_w
        self._last_banner_upper_half = False
        self._last_banner_subline_suspect = False
        return [(label, score)]

    def _read_banner_lines(self, image, resolve):
        """Validate item geometry in the actual crop, at any preprocessing scale.

        Clusters detected text boxes into Line 1 (item baseline) and Line 2
        (strictly below Line 1 for guest player names). Same-baseline split
        fragments (e.g. ``"Cua"`` + ``"Dâu Tây"``) only participate in
        horizontal Line-1 joining/disambiguation and NEVER become guest actor
        ownership vetoes.
        """
        # Only run rec-only fast-path on the native 'crop' variant; fallback
        # variants ('clean', 'upscale', 'contrast', 'threshold') are already
        # compensating for a native-crop miss and must not burn extra rec runs.
        if getattr(self, "_current_banner_variant", "crop") == "crop":
            fast_hits = self._try_fast_rec_banner(image, resolve)
            if fast_hits is not None:
                return fast_hits
        detect_image = image
        # Safe far-right dead-margin trim on real ONNX instances (preserves full
        # vertical height for Line-2 guest names and left x0/x1 coordinates).
        if getattr(self, "_fast_rec_enabled", False):
            try:
                from PIL import Image
                import numpy as np
                if isinstance(image, Image.Image) and image.width >= 360 and image.height >= 24:
                    ink = _neutral_glyph_ink_rgb(np.asarray(image.convert("RGB"), dtype=np.uint8))
                    active_xs = np.flatnonzero(ink.sum(axis=0) >= 2)
                    if len(active_xs) >= 12:
                        margin = max(80, round(1.5 * image.height))
                        tight_w = min(image.width, max(round(image.width * 0.56), int(active_xs[-1]) + margin))
                        if tight_w <= image.width - 64:
                            detect_image = image.crop((0, 0, tight_w, image.height))
            except Exception:
                detect_image = image
        result = self._detect_lines(detect_image)
        hits = list(zip(result.txts or (), result.scores or ()))
        boxes = result.boxes
        has_boxes = boxes is not None and len(boxes) == len(hits) and len(hits) > 0
        self._last_banner_box_geometry_checked = bool(has_boxes)
        self._last_banner_has_line2 = False
        self._last_banner_line2_labels = set()
        self._last_banner_line1_norm_box = None
        if not hits:
            self._last_banner_left_x_ratio = None
            self._last_banner_upper_half = False
            self._last_banner_subline_suspect = False
            return []

        if has_boxes:
            img_w = max(1, image.width)
            img_h = max(1, image.height)
            # Build geometry tuples: (x0, x1, y0, y1, cy, h, idx, text, score)
            items = []
            for i, (label, score) in enumerate(hits):
                box = boxes[i]
                x0, y0 = float(box[:, 0].min()), float(box[:, 1].min())
                x1, y1 = float(box[:, 0].max()), float(box[:, 1].max())
                items.append((x0, x1, y0, y1, (y0 + y1) / 2.0, max(1.0, y1 - y0), i, label, float(score)))

            def _same_baseline(a, b) -> bool:
                # Words on the same horizontal line are side-by-side (not
                # vertically stacked on top of each other) and share a close
                # vertical baseline.  DBNet unclip can cause 10-15% vertical
                # polygon overlap between Line 1 and Line 2; horizontal overlap
                # immediately separates vertically stacked guest lines.
                x_overlap = min(a[1], b[1]) - max(a[0], b[0])
                min_w = max(1.0, min(a[1] - a[0], b[1] - b[0]))
                if x_overlap >= 0.35 * min_w:
                    return False
                v_overlap = min(a[3], b[3]) - max(a[2], b[2])
                min_h = max(1.0, min(a[5], b[5]))
                return v_overlap >= 0.35 * min_h and abs(a[4] - b[4]) <= 0.25 * max(a[5], b[5])

            def _is_below_line1(box_item, l1_center: float, l1_bottom: float, l1_h: float) -> bool:
                return (
                    box_item[4] > l1_bottom
                    or (box_item[2] >= l1_center and box_item[4] > l1_center + 0.35 * l1_h)
                )

            def _valid_item_span(left_x: float, top_y: float, bottom_y: float) -> bool:
                height_r = (bottom_y - top_y) / img_h
                center_r = (bottom_y + top_y) / (2.0 * img_h)
                return 0.0 <= left_x / img_w <= 0.30 and 0.12 <= height_r <= 0.85 and 0.20 <= center_r <= 0.80

            def _is_upper_half(top_y: float, bottom_y: float) -> bool:
                # Empirically across all real local 1-line banners:
                #   top_r >= 0.218, center_r >= 0.474, bottom_r >= 0.705.
                # Empirically across guest 2-line banners (including Vietnamese
                # descenders like 'g' in "Nấm Hương" / "Quả Xương Rồng"):
                #   top_r <= 0.16, center_r <= 0.41, bottom_r <= 0.58.
                top_r = top_y / img_h
                bottom_r = bottom_y / img_h
                center_r = (bottom_y + top_y) / (2.0 * img_h)
                return (
                    (bottom_r <= 0.58 and center_r <= 0.41 and top_r <= 0.20)
                    or (bottom_r <= 0.49 and center_r <= 0.38)
                )

            # Group boxes into horizontal rows ordered top-to-bottom.
            rows: list[list[tuple]] = []
            for item in sorted(items, key=lambda it: (it[4], it[0])):
                placed = False
                for row in rows:
                    if _same_baseline(row[0], item):
                        row.append(item)
                        placed = True
                        break
                if not placed:
                    rows.append([item])
            for row in rows:
                row.sort(key=lambda it: it[0])

            # Try to resolve Line 1 (the topmost row containing a valid item).
            # Tuple: (text, score, x0, x1, y0, y1, h, matched_box_indices)
            line1_match: tuple[str, float, float, float, float, float, float, set[int]] | None = None
            for row in rows:
                spans_ge50 = [it for it in row if it[8] >= 0.50]
                # 1. Try horizontal joining of adjacent same-baseline boxes first
                #    so split names like ("Cua", "Dâu Tây") resolve to "Cua Dâu Tây"
                #    instead of mis-matching the trailing token "Dâu Tây".
                if 2 <= len(spans_ge50) <= 5:
                    top_y = min(s[2] for s in spans_ge50)
                    bot_y = max(s[3] for s in spans_ge50)
                    if (
                        spans_ge50[0][0] <= 0.30 * img_w
                        and all(0.12 <= (s[3] - s[2]) / img_h <= 0.85 and 0.20 <= s[4] / img_h <= 0.80 for s in spans_ge50)
                        and all(-0.04 <= (r_s[0] - l_s[1]) / img_w <= 0.15 for l_s, r_s in zip(spans_ge50, spans_ge50[1:]))
                    ):
                        words = [s[7].strip() for s in spans_ge50]
                        joined = " ".join(words)
                        if not resolve(joined):
                            for k, (l_s, r_s) in enumerate(zip(spans_ge50, spans_ge50[1:])):
                                if (l_s[1] > r_s[0] and len(words[k + 1]) > 2 and words[k + 1][1] == " "
                                        and words[k].endswith(words[k + 1][0])):
                                    words[k + 1] = words[k + 1][2:]
                            joined = " ".join(words)
                        if resolve(joined):
                            line1_match = (
                                joined,
                                min(s[8] for s in spans_ge50),
                                spans_ge50[0][0],
                                spans_ge50[-1][1],
                                top_y,
                                bot_y,
                                max(1.0, bot_y - top_y),
                                {s[6] for s in spans_ge50},
                            )
                            break
                        if not any(resolve(w) for w in words) and not getattr(self, "_current_banner_single_pass", False):
                            raw_spans = [(s[0], s[1], s[2], s[3], s[6]) for s in spans_ge50]
                            merged = self._read_split_line(image, raw_spans, joined, resolve)
                            if merged:
                                line1_match = (
                                    merged[0],
                                    float(merged[1]),
                                    spans_ge50[0][0],
                                    spans_ge50[-1][1],
                                    top_y,
                                    bot_y,
                                    max(1.0, bot_y - top_y),
                                    {s[6] for s in spans_ge50},
                                )
                                break
                # 2. Otherwise check single boxes on this row.
                for s in spans_ge50:
                    if resolve(s[7]) and _valid_item_span(s[0], s[2], s[3]):
                        line1_match = (s[7], s[8], s[0], s[1], s[2], s[3], s[5], {s[6]})
                        break
                if line1_match is not None:
                    break

            if line1_match is not None:
                m_text, m_score, m_x0, m_x1, m_y0, m_y1, m_h, m_indices = line1_match
                m_cy = (m_y0 + m_y1) / 2.0
                matched_upper = _is_upper_half(m_y0, m_y1)
                matched_left_ratio = m_x0 / img_w
                self._last_banner_line1_norm_box = (m_x0 / img_w, m_y0 / img_h, m_x1 / img_w, m_y1 / img_h)
                lines = [(m_text, m_score)]
                line2_labels: set[str] = set()
                # ONLY preserve non-Line-1 boxes strictly below Line 1 as Line-2
                # actor vetoes. Same-baseline fragments (e.g. "Cua" beside "Dâu Tây"
                # or icon-edge noise on Line 1) must NEVER become foreign player vetoes,
                # while vertically stacked Line-2 guest names are NEVER dropped.
                for s in items:
                    if s[6] in m_indices:
                        continue
                    if _is_below_line1(s, m_cy, m_y1, m_h):
                        if s[8] >= 0.30 and s[7].strip():
                            lines.append((s[7], s[8]))
                            line2_labels.add(" ".join(s[7].split()))
                self._last_banner_left_x_ratio = matched_left_ratio
                self._last_banner_upper_half = bool(matched_upper)
                self._last_banner_has_line2 = bool(line2_labels)
                self._last_banner_line2_labels = line2_labels
                self._last_banner_subline_suspect = bool(matched_upper and not line2_labels)
                return lines

        lines = []
        matched_upper_half = False
        matched_left_x_ratio: float | None = None
        for i, (label, score) in enumerate(hits):
            # Preserve non-item lines when no Line-1 catalog match was found.
            # A detector fallback covering the whole crop is not a text box.
            if resolve(label):
                if boxes is None or i >= len(boxes):
                    continue
                box = boxes[i]
                x, top = box.min(axis=0)
                _, bottom = box.max(axis=0)
                height = (bottom - top) / image.height
                center = (bottom + top) / (2 * image.height)
                if not (0 <= x / image.width <= .30 and .12 <= height <= .85 and .20 <= center <= .80):
                    continue
                if matched_left_x_ratio is None:
                    matched_left_x_ratio = float(x) / max(1, image.width)
                if bottom / image.height <= 0.49 and center <= 0.38:
                    matched_upper_half = True
            lines.append((label, score))
        self._last_banner_left_x_ratio = matched_left_x_ratio
        self._last_banner_upper_half = bool(matched_upper_half)
        self._last_banner_subline_suspect = bool(matched_upper_half and len(lines) == 1)
        return lines

    def read_stamina(self, frame, rect):
        """Read one calibrated numeric line via <1ms HsvOcr fast-path, with neural fallback.

        Supports both white stamina digits and low-contrast orange-red low
        stamina digits (e.g. ``1`` -> ``0``) across normal and shifted wheel
        positions.  Falls back to ``latin_PP-OCRv5_rec_mobile.onnx`` (and
        ink-isolated contrast enhancement) only when ``HsvStaminaOcr`` is
        ambiguous or unavailable.
        """
        hsv_reader = getattr(self, "_hsv_stamina", None)
        if hsv_reader is not None:
            try:
                hsv_result = hsv_reader.read(frame, rect)
                hsv_text = (hsv_result.get("stamina_current") or "").strip()
                hsv_conf = float(hsv_result.field_confidence.get("stamina_current", 0.0))
                if (
                    hsv_text and hsv_text.isascii() and hsv_text.isdecimal()
                    and len(hsv_text) <= 3 and hsv_conf >= 0.85
                ):
                    self.hsv_stamina_hits = getattr(self, "hsv_stamina_hits", 0) + 1
                    return hsv_result
            except Exception:
                pass
            self.hsv_stamina_fallbacks = getattr(self, "hsv_stamina_fallbacks", 0) + 1

        crop = _ocr_crop(frame, rect)
        self.inferences += 1
        result = self._engine(crop, use_det=False, use_cls=False, use_rec=True)
        best_text: str | None = None
        best_score = 0.0
        if result.txts and len(result.txts) == 1 and result.scores:
            raw_text = (result.txts[0] or "").strip()
            raw_score = float(result.scores[0])
            if raw_text:
                best_text, best_score = raw_text, raw_score
        raw_valid = bool(best_text and best_text.isascii() and best_text.isdecimal() and len(best_text) <= 3)
        if raw_valid and best_score >= 0.90:
            return OcrResult({"stamina_current": best_text}, best_score, {"stamina_current": best_score})

        # Fallback for low-contrast orange-red low stamina ("1", "0") or bright
        # glare behind white digits: isolate digit ink cleanly and upscale.
        try:
            from PIL import Image
            import numpy as np

            rgb = np.asarray(crop, dtype=np.uint8)
            r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]
            white_ink = (r >= 195) & (g >= 180) & (b >= 155)
            red_ink = (
                (r >= 150) & (g >= 48) & (g <= 145) & (b <= 100)
                & ((r.astype(np.int16) - b.astype(np.int16)) >= 75)
            )
            ink = red_ink if int(red_ink.sum()) >= 18 else (white_ink | red_ink)
            ys, xs = np.nonzero(ink)
            if len(xs) >= 12:
                pad = max(4, round(min(crop.width, crop.height) * 0.16))
                x1, x2 = max(0, int(xs.min()) - pad), min(crop.width, int(xs.max()) + pad + 1)
                y1, y2 = max(0, int(ys.min()) - pad), min(crop.height, int(ys.max()) + pad + 1)
                # Render dark digits on crisp light backdrop for PP-OCRv5 rec
                canvas = np.full((y2 - y1, x2 - x1), 245, dtype=np.uint8)
                canvas[ink[y1:y2, x1:x2]] = 20
                enhanced = Image.fromarray(canvas, mode="L").convert("RGB")
                if enhanced.height < 48:
                    scale = max(1.5, 48.0 / max(1, enhanced.height))
                    enhanced = enhanced.resize(
                        (max(1, round(enhanced.width * scale)), max(1, round(enhanced.height * scale))),
                        Image.Resampling.LANCZOS,
                    )
                self.inferences += 1
                alt = self._engine(enhanced, use_det=False, use_cls=False, use_rec=True)
                if alt.txts and len(alt.txts) == 1 and alt.scores:
                    alt_text = (alt.txts[0] or "").strip()
                    alt_score = float(alt.scores[0])
                    alt_valid = bool(alt_text and alt_text.isascii() and alt_text.isdecimal() and len(alt_text) <= 3)
                    if alt_valid and (not raw_valid or alt_score > best_score):
                        best_text, best_score = alt_text, alt_score
        except Exception:
            pass

        if not best_text:
            return OcrResult({}, 0.)
        return OcrResult({"stamina_current": best_text}, best_score, {"stamina_current": best_score})

    @staticmethod
    def _has_unconsumed_right_uid_ink(image, box, *, pad_px: int = 0, dark_ink: bool = False) -> bool:
        """Return True if unconsumed digit strokes remain immediately to the right of a UID box."""
        import numpy as np

        if box is None:
            return False
        x0, y0 = float(box[:, 0].min()), float(box[:, 1].min())
        x1, y1 = float(box[:, 0].max()), float(box[:, 1].max())
        box_h = max(1.0, y1 - y0)
        img_w, img_h = image.size
        usable_right = img_w - max(0, pad_px)
        # If the matched UID box runs flush against the right boundary of the
        # unpadded ROI crop, trailing digits may have been clipped off-frame.
        if x1 >= usable_right - max(2.0, 0.12 * box_h):
            return True
        rx0 = int(math.ceil(x1)) + max(2, round(0.08 * box_h))
        rx1 = min(usable_right, int(math.ceil(x1 + 2.5 * box_h)))
        ry0 = max(max(0, pad_px), int(math.floor(y0)))
        ry1 = min(img_h - max(0, pad_px), int(math.ceil(y1)))
        if rx1 - rx0 < max(4, round(0.22 * box_h)) or ry1 - ry0 < 4:
            return False
        rgb = np.asarray(image.crop((rx0, ry0, rx1, ry1)).convert("RGB"), dtype=np.uint8)
        if dark_ink:
            ink = rgb.max(axis=2) <= 100
        else:
            low_ch = rgb.min(axis=2)
            spread = rgb.max(axis=2).astype(np.int16) - low_ch.astype(np.int16)
            ink = (low_ch >= 165) & (spread <= 55)
        ink_ratio = float(ink.mean())
        # Reject empty background and uniform bright snow/glare floods.
        if not (0.03 <= ink_ratio <= 0.45):
            return False
        band_h = ry1 - ry0
        active_cols = ink.sum(axis=0) >= max(3, round(0.22 * band_h))
        active_indices = np.nonzero(active_cols)[0]
        if len(active_indices) < max(3, round(0.18 * box_h)):
            return False
        # Require clipped glyph strokes to start close to the matched box edge
        # and contain real horizontal stroke transitions (not a solid bright bar).
        if int(active_indices[0]) > max(8, round(1.15 * box_h)):
            return False
        transitions = np.count_nonzero(ink[:, 1:] != ink[:, :-1], axis=1)
        trans_rows = int(np.count_nonzero(transitions >= 2))
        return trans_rows >= max(3, round(0.25 * band_h))

    def read_uid(self, frame, rect):
        """Read the bottom-right ``UID: <digits>`` watermark with anti-clipping verification.

        Supports all valid 6-12 digit UIDs without length bans.  Adds crisp
        upscaling + border padding so trailing digits never clip on DBNet's
        canvas edge, checks for unconsumed ink to the right of the matched box,
        and cross-verifies with autocontrast / white-ink isolation whenever
        Pass 1 confidence is below ``0.96`` or clipped.
        """
        import re
        from PIL import Image, ImageFilter, ImageOps
        import numpy as np

        crop = _ocr_crop(frame, rect)
        gray = crop.convert("L")
        low, high = gray.getextrema()
        if high - low < 8:
            return OcrResult({}, 0.0, diagnostic=self.diagnostic)

        uid_pattern = re.compile(r"(?i)\bUID\s*[:：;.\-]?\s*([0-9]{6,12})\b")
        pad = 12

        def _pad_uniform(img):
            arr = np.asarray(img.convert("RGB"), dtype=np.uint8)
            if arr.shape[0] >= 4:
                border_pixels = np.concatenate((arr[:2].reshape(-1, 3), arr[-2:].reshape(-1, 3)), axis=0)
            else:
                border_pixels = arr.reshape(-1, 3)
            bg = tuple(int(v) for v in np.median(border_pixels, axis=0))
            return ImageOps.expand(img.convert("RGB"), border=pad, fill=bg)

        def pick(result, img, *, dark_ink: bool = False) -> tuple[str | None, str | None, float, bool]:
            best_t: str | None = None
            best_uid: str | None = None
            best_s = 0.0
            best_clipped = True
            boxes = getattr(result, "boxes", None)
            txts = result.txts or ()
            scores = result.scores or ()
            for idx, (raw_t, raw_s) in enumerate(zip(txts, scores)):
                text = " ".join(str(raw_t).split())
                score = float(raw_s)
                if not text or not math.isfinite(score) or not 0.0 <= score <= 1.0:
                    continue
                match = uid_pattern.search(text)
                if not match:
                    continue
                uid_digits = match.group(1)
                if not uid_digits.isascii() or not uid_digits.isdecimal() or not uid_digits.strip("0"):
                    continue
                box = boxes[idx] if (boxes is not None and idx < len(boxes)) else None
                clipped = self._has_unconsumed_right_uid_ink(img, box, pad_px=pad, dark_ink=dark_ink)
                if best_t is None or (best_clipped and not clipped) or (clipped == best_clipped and score > best_s):
                    best_t, best_uid, best_s, best_clipped = text, uid_digits, score, clipped
            return best_t, best_uid, best_s, best_clipped

        # Pass 1: crisp 2x-4x upscale + 12px uniform padding so even tiny
        # 1024x768 bottom-right glyphs (~14px crop) sit solidly inside DBNet's
        # sweet spot with zero edge clipping.
        scale = min(4.0, max(2.0, 76.0 / max(1, crop.height)))
        upscaled = crop.resize(
            (max(1, round(crop.width * scale)), max(1, round(crop.height * scale))),
            Image.Resampling.LANCZOS,
        )
        padded = _pad_uniform(upscaled)
        p1_text, p1_uid, p1_score, p1_clipped = pick(self._detect_lines(padded), padded, dark_ink=False)
        if p1_text and not p1_clipped and p1_score >= 0.96:
            return OcrResult({"uid": p1_text}, p1_score, {"uid": p1_score}, diagnostic=self.diagnostic)

        # Pass 2: cross-verify with autocontrast + white-ink isolation whenever
        # Pass 1 is missing, clipped, or below 0.96 confidence.
        candidates: list[tuple[str, str, float, bool]] = []
        if p1_text and p1_uid:
            candidates.append((p1_text, p1_uid, p1_score, p1_clipped))

        autocontrast = ImageOps.autocontrast(padded.convert("L"), cutoff=1).convert("RGB")
        ac_text, ac_uid, ac_score, ac_clipped = pick(self._detect_lines(autocontrast), autocontrast, dark_ink=False)
        if ac_text and ac_uid:
            candidates.append((ac_text, ac_uid, ac_score, ac_clipped))

        rgb = np.asarray(upscaled.convert("RGB"), dtype=np.uint8)
        low_ch = rgb.min(axis=2)
        spread = rgb.max(axis=2).astype(np.int16) - low_ch.astype(np.int16)
        ink = (low_ch >= 165) & (spread <= 55)
        if int(ink.sum()) >= 20 and float(ink.mean()) <= 0.45:
            canvas = np.full(ink.shape, 245, dtype=np.uint8)
            canvas[ink] = 20
            isolated = ImageOps.expand(Image.fromarray(canvas, mode="L").convert("RGB"), border=pad, fill=(245, 245, 245))
            iso_text, iso_uid, iso_score, iso_clipped = pick(self._detect_lines(isolated), isolated, dark_ink=True)
            if iso_text and iso_uid:
                candidates.append((iso_text, iso_uid, iso_score, iso_clipped))
        elif float(np.median(rgb.mean(axis=2))) >= 150.0:
            # Bright snow / white background: white-ink isolation skips because
            # the background itself is white, so isolate the UID's dark
            # drop-shadow / outline strokes against a local bright background.
            gray_up = upscaled.convert("L")
            blur_radius = max(3, round(upscaled.height * 0.14))
            bg_est = np.asarray(gray_up.filter(ImageFilter.GaussianBlur(radius=blur_radius)), dtype=np.float32)
            gray_arr = np.asarray(gray_up, dtype=np.float32)
            shadow_depth = np.clip(bg_est - gray_arr, 0.0, 255.0)
            if float(shadow_depth.max()) >= 8.0:
                p99 = max(12.0, float(np.percentile(shadow_depth, 99.0)))
                shadow_canvas = np.clip(255.0 - (shadow_depth / p99) * 235.0, 0.0, 255.0).astype(np.uint8)
                shadow_img = ImageOps.expand(
                    Image.fromarray(shadow_canvas, mode="L").convert("RGB"),
                    border=pad,
                    fill=(250, 250, 250),
                )
                sh_text, sh_uid, sh_score, sh_clipped = pick(self._detect_lines(shadow_img), shadow_img, dark_ink=True)
                if sh_text and sh_uid:
                    candidates.append((sh_text, sh_uid, sh_score, sh_clipped))

        valid = [item for item in candidates if not item[3]]
        if not valid:
            return OcrResult({}, 0.0, diagnostic=f"{self.diagnostic} uid-clipped-or-empty")

        # Group unclipped reads by extracted UID digits; prefer multi-variant agreement.
        grouped: dict[str, list[tuple[str, float]]] = {}
        for text, uid_digits, score, _clipped in valid:
            grouped.setdefault(uid_digits, []).append((text, score))

        ranked = sorted(
            (
                (len(entries), max(s for _, s in entries), len(uid_digits), uid_digits, max(entries, key=lambda x: x[1])[0])
                for uid_digits, entries in grouped.items()
            ),
            reverse=True,
        )
        top_count, top_score, _top_len, _top_uid, top_text = ranked[0]
        # If multiple unclipped variants disagree with no consensus (count==1)
        # and close scores, fail closed so a 1-digit glare misread cannot lock.
        if top_count == 1 and len(ranked) > 1 and (top_score - ranked[1][1]) < 0.05:
            return OcrResult({}, 0.0, diagnostic=f"{self.diagnostic} uid-variant-conflict")
        return OcrResult({"uid": top_text}, top_score, {"uid": top_score}, diagnostic=self.diagnostic)


def catch_panel_ocr_provider(
    language: str = DEFAULT_LANGUAGE,
    *,
    model_dir: Path | None = None,
    data_dir: Path | None = None,
):
    """Use the verified offline PP-OCRv5 model (bundled or installed language pack) for catch identity."""
    try:
        return OnnxOcrProvider(language, model_dir=model_dir, data_dir=data_dir)
    except OcrUnavailable as exc:
        return UnavailableOcrProvider(f"OCR unavailable | {exc}")


def optional_ocr_provider(language: str = DEFAULT_LANGUAGE, *, data_dir: Path | None = None):
    """Prefer Windows OCR if it supports the requested locale, then use ONNX."""
    if sys.platform == "win32":
        # ORT 1.26 can fail to load if WinRT has already activated OcrEngine.
        # Preload the optional runtime before probing WinRT in this process.
        try:
            import onnxruntime  # noqa: F401
        except (ImportError, OSError):
            pass
    try:
        return WindowsNativeOcrProvider(language)
    except OcrUnavailable as native_error:
        try:
            provider = OnnxOcrProvider(language, data_dir=data_dir)
        except OcrUnavailable as model_error:
            return UnavailableOcrProvider(f"OCR unavailable | {native_error} | {model_error}")
        provider.diagnostic += f" | {native_error}"
        return provider
