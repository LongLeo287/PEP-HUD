# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Anti-aliased cozy Petit Planet HUD surface rendering and private font loader.

Pillow (``PIL``) is strictly optional so bare stdlib clean-install environments
continue to import and run with pure-Tk fallbacks.  When Pillow is available,
overlay card and status-bar chrome are composited at 2x supersampling for
smooth rounded cards, pill capsules, top-edge sunlit/sky sheen, and framed
creature/item icon tiles.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from dataclasses import dataclass
import logging
import math
from pathlib import Path
import re
import sys
from typing import Iterable, Sequence

from .assets import (
    resolve_asset_root,
    resolve_branding_logo,
    resolve_font_asset,
    resolve_font_face_index,
    resolve_font_family,
    resolve_manifest_asset,
)
from .ui_theme import ThemeTokens, resolve_activity_tier_style

try:
    from PIL import Image, ImageDraw, ImageFont, ImageTk
    _PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - optional in bare clean-install venvs
    Image = ImageDraw = ImageFont = ImageTk = None  # type: ignore[assignment]
    _PIL_AVAILABLE = False


_LOG = logging.getLogger(__name__)
_FR_PRIVATE = 0x10
_REGISTERED_FONTS: dict[Path, bool] = {}
_SUPERSAMPLE = 2
_STATUS_ICON_IMG_CACHE: dict[tuple[Path, int], object] = {}
_PIL_FONT_CACHE: dict[tuple[str, int, int], object] = {}
_WIN32_DLL_CACHE: dict[tuple[int, str], object] = {}

_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_DIB_RGB_COLORS = 0
_BI_RGB = 0


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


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
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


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

# Verified manifest-backed Petit Planet 64x64 PNGs for cozy Status Bar counter pills.
STATUS_CATEGORY_MANIFEST_KEYS: dict[str, str] = {
    "fish": "icon:fish:41287",                      # Cá Hề (Clownfish)
    "shellfish": "icon:shore_creatures:43077",      # Cua Dâu Tây (Strawberry Crab)
    "insect": "icon:insects:44054",                 # Bướm Hổ Vằn (Monarch Butterfly)
    "gather_wood": "icon:wood:30106",               # Gỗ Ngân Hạnh (Ginkgo Wood)
    "gather_sap": "icon:materials:30031",           # Nhựa Cây (Tree Sap — verified orange resin icon)
    "gather_ore": "icon:materials:30130",           # Quặng Sắt (Iron Ore)
    "gather_fruit": "icon:fruits:30161",            # Táo (Rosy Apple)
    "fruit_harvest": "icon:fruits:30161",
    "gather_flower": "icon:flowers:52064",          # Adonis Băng Cam (Marigold Blossom)
    "flower_harvest": "icon:flowers:52064",
    "gather_shell": "icon:shells:30050",            # Vỏ Sò Vỡ (Broken Seashell)
    "gather_coral": "icon:materials:30051",         # Nhánh San Hô (Coral Branch)
    "gather_coral_branch": "icon:materials:30051",  # Legacy alias -> Coral
    "gather_mushroom": "icon:trees:50130",          # Nấm Hương (Shiitake Mushroom)
    "gather_weed": "icon:trees:50000",              # Cỏ Dại (Wildgrass)
    "gather_crop": "icon:crops:120138",             # Cà Rốt (Leafy Carrot)
    "crop_harvest": "icon:crops:120138",
}


def resolve_status_category_icon(key: str, asset_root: str | Path | None = None) -> Path | None:
    """Resolve the verified Petit Planet PNG icon for a Status Bar category pill."""
    asset_key = STATUS_CATEGORY_MANIFEST_KEYS.get(key)
    if not asset_key:
        return None
    root = asset_root if asset_root is not None else resolve_asset_root()
    if root is None:
        return None
    return resolve_manifest_asset(root, asset_key)


def _crop_transparent_margins(rgba, *, alpha_threshold: int = 12):
    """Trim outer transparent margins using ``alpha > alpha_threshold`` bounding box."""
    if rgba is None or rgba.mode != "RGBA":
        return rgba
    try:
        alpha = rgba.split()[3]
        mask = alpha.point(lambda a: 255 if a > alpha_threshold else 0)
        bbox = mask.getbbox()
        if bbox is not None:
            bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
            if bw > 0 and bh > 0 and (bw < rgba.width or bh < rgba.height):
                return rgba.crop(bbox)
    except Exception:
        pass
    return rgba


def _load_cached_pil_icon(path: Path, target_px: int, *, normalize_bbox: bool = True):
    """Load, trim transparent padding, and LANCZOS-resize a verified PNG icon."""
    if not pil_available() or target_px <= 0:
        return None
    cache_key = (path.resolve(), int(target_px), bool(normalize_bbox))
    cached = _STATUS_ICON_IMG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        with Image.open(path) as opened:
            rgba = opened.convert("RGBA")
            if normalize_bbox:
                rgba = _crop_transparent_margins(rgba, alpha_threshold=12)
            w, h = rgba.size
            if w <= 0 or h <= 0:
                return None
            ratio = min(target_px / w, target_px / h)
            nw, nh = max(1, round(w * ratio)), max(1, round(h * ratio))
            if (nw, nh) != (w, h):
                rgba = rgba.resize((nw, nh), Image.Resampling.LANCZOS)
            if len(_STATUS_ICON_IMG_CACHE) >= 96:
                _STATUS_ICON_IMG_CACHE.clear()
            _STATUS_ICON_IMG_CACHE[cache_key] = rgba
            return rgba
    except Exception:
        return None


def _draw_cozy_sprite(
    canvas,
    draw,
    kind: str,
    cx: float,
    cy: float,
    size: float,
    *,
    is_dark: bool,
    asset_root: str | Path | None = None,
) -> None:
    """Draw a cute 2x-supersampled Petit Planet sprite or mini charm (zero purple)."""
    r = max(2.0, size / 2.0)
    outline = (92, 67, 48, 240) if is_dark else (86, 62, 44, 240)
    stroke = max(1, round(size * 0.085))

    if kind == "dot":
        dr = max(1.5, size * 0.14)
        dot_col = (188, 168, 142, 180) if is_dark else (162, 138, 114, 195)
        draw.ellipse((cx - dr, cy - dr, cx + dr, cy + dr), fill=dot_col)
        return

    if kind == "clock":
        # Warm cream Petit Planet clock dial with espresso rim and sunny hands
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(255, 247, 224, 255), outline=outline, width=stroke)
        dot_r = max(1.2, r * 0.16)
        draw.ellipse((cx - dot_r, cy - r * 0.68 - dot_r, cx + dot_r, cy - r * 0.68 + dot_r), fill=(230, 174, 56, 255))
        hand_w = max(1, round(size * 0.10))
        draw.line((cx, cy, cx - r * 0.40, cy - r * 0.34), fill=outline, width=hand_w)
        draw.line((cx, cy, cx + r * 0.46, cy - r * 0.18), fill=(214, 148, 38, 255), width=hand_w)
        draw.ellipse((cx - dot_r, cy - dot_r, cx + dot_r, cy + dot_r), fill=outline)
        return

    if kind == "stopwatch":
        # Cozy Petit Planet pocket stopwatch: honey crown + cream dial + espresso/gold hands
        dial_r = r * 0.80
        dial_cy = cy + r * 0.11
        crown_w = max(2.0, dial_r * 0.52)
        crown_h = max(1.6, dial_r * 0.24)
        # Top stopwatch stem & cap
        stem_w = max(1.5, dial_r * 0.24)
        draw.rectangle(
            (cx - stem_w / 2.0, dial_cy - dial_r - crown_h * 0.9, cx + stem_w / 2.0, dial_cy - dial_r + 1.0),
            fill=(232, 178, 62, 255),
        )
        draw.rounded_rectangle(
            (cx - crown_w / 2.0, dial_cy - dial_r - crown_h * 1.45, cx + crown_w / 2.0, dial_cy - dial_r - crown_h * 0.45),
            radius=max(1, round(crown_h * 0.45)),
            fill=(244, 198, 82, 255),
            outline=outline,
            width=max(1, stroke // 2),
        )
        # Side pusher knob at ~45 deg top-right
        px = cx + dial_r * 0.72
        py = dial_cy - dial_r * 0.72
        pr_knob = max(1.4, dial_r * 0.18)
        draw.ellipse((px - pr_knob, py - pr_knob, px + pr_knob, py + pr_knob), fill=(240, 186, 68, 255), outline=outline, width=max(1, stroke // 2))
        # Main watch dial
        draw.ellipse(
            (cx - dial_r, dial_cy - dial_r, cx + dial_r, dial_cy + dial_r),
            fill=(255, 248, 228, 255),
            outline=outline,
            width=stroke,
        )
        # Subtle honey top arc highlight inside dial
        inner_r = dial_r * 0.76
        draw.arc(
            (cx - inner_r, dial_cy - inner_r, cx + inner_r, dial_cy + inner_r),
            start=215,
            end=325,
            fill=(242, 194, 84, 210),
            width=max(1, round(size * 0.065)),
        )
        # 12/3/6/9 miniature hour pips
        pip_r = max(1.0, dial_r * 0.10)
        for dx_m, dy_m in ((0.0, -0.68), (0.68, 0.0), (0.0, 0.68), (-0.68, 0.0)):
            draw.ellipse(
                (cx + dial_r * dx_m - pip_r, dial_cy + dial_r * dy_m - pip_r,
                 cx + dial_r * dx_m + pip_r, dial_cy + dial_r * dy_m + pip_r),
                fill=(186, 138, 66, 220),
            )
        hand_w = max(1, round(size * 0.095))
        draw.line((cx, dial_cy, cx, dial_cy - dial_r * 0.54), fill=outline, width=hand_w)
        draw.line((cx, dial_cy, cx + dial_r * 0.48, dial_cy - dial_r * 0.22), fill=(214, 146, 36, 255), width=hand_w)
        pin_r = max(1.3, dial_r * 0.15)
        draw.ellipse((cx - pin_r, dial_cy - pin_r, cx + pin_r, dial_cy + pin_r), fill=outline)
        return

    if kind == "goal":
        # Cozy Petit Planet concentric honey-gold & ivory target emblem (zero Unicode)
        r_outer = r * 0.88
        r_mid = r * 0.58
        r_core = r * 0.28
        draw.ellipse(
            (cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer),
            fill=(255, 247, 224, 255),
            outline=outline,
            width=stroke,
        )
        draw.ellipse(
            (cx - r_mid, cy - r_mid, cx + r_mid, cy + r_mid),
            fill=(244, 196, 78, 255),
            outline=(152, 102, 34, 235),
            width=max(1, stroke // 2),
        )
        draw.ellipse(
            (cx - r_core, cy - r_core, cx + r_core, cy + r_core),
            fill=(218, 128, 52, 255),
            outline=(120, 68, 28, 230),
            width=max(1, stroke // 2),
        )
        _draw_sparkle(draw, cx, cy, r * 0.22, (255, 250, 232, 245))
        return

    if kind == "stamina":
        # Cozy plump honey-gold energy lightning charm matching coin height & optical weight
        pts = (
            (cx + r * 0.20, cy - r * 0.98),
            (cx - r * 0.70, cy + r * 0.08),
            (cx - r * 0.04, cy + r * 0.08),
            (cx - r * 0.24, cy + r * 0.98),
            (cx + r * 0.72, cy - r * 0.12),
            (cx + r * 0.06, cy - r * 0.12),
        )
        draw.polygon(pts, fill=(247, 190, 66, 255), outline=(118, 74, 24, 245))
        inner_pts = (
            (cx + r * 0.11, cy - r * 0.68),
            (cx - r * 0.38, cy - r * 0.03),
            (cx + r * 0.16, cy - r * 0.03),
        )
        draw.polygon(inner_pts, fill=(255, 243, 198, 228))
        return

    if kind == "coins":
        # Plump shiny Petit Planet golden coin with sunlit sheen & center star
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(245, 197, 66, 255), outline=(156, 104, 24, 250), width=stroke)
        ir = r * 0.72
        draw.ellipse((cx - ir, cy - ir, cx + ir, cy + ir), fill=(252, 214, 92, 255), outline=(212, 148, 34, 210), width=max(1, stroke // 2))
        _draw_sparkle(draw, cx, cy, r * 0.42, (255, 248, 214, 245))
        return

    # Verified Petit Planet 64x64 PNG sprite for mapped categories (bbox-normalized)
    icon_path = resolve_status_category_icon(kind, asset_root)
    if icon_path is not None:
        sprite = _load_cached_pil_icon(icon_path, max(10, round(size * 0.84)), normalize_bbox=True)
        if sprite is not None:
            px = round(cx - sprite.width / 2)
            py = round(cy - sprite.height / 2)
            canvas.alpha_composite(sprite, (px, py))
            return

    if kind == "gather_wood":
        # Cute rounded warm caramel wood log with cream tree-ring end + tiny green sprout
        lw, lh = r * 1.48, r * 0.88
        x1, y1, x2, y2 = cx - lw / 2, cy - lh / 2 + r * 0.12, cx + lw / 2, cy + lh / 2 + r * 0.12
        draw.rounded_rectangle((x1, y1, x2, y2), radius=max(2, round(lh * 0.45)),
                               fill=(186, 124, 72, 255), outline=(102, 65, 38, 245), width=stroke)
        # Cream cut end on right side
        er = lh * 0.44
        ex = x2 - er * 0.95
        ey = (y1 + y2) / 2
        draw.ellipse((ex - er * 0.78, ey - er, ex + er * 0.78, ey + er),
                     fill=(244, 219, 179, 255), outline=(102, 65, 38, 245), width=max(1, stroke // 2))
        draw.ellipse((ex - er * 0.28, ey - er * 0.35, ex + er * 0.28, ey + er * 0.35),
                     outline=(158, 106, 62, 210), width=max(1, stroke // 2))
        # Cute little sprout leaf on top-left
        leaf_box = (cx - r * 0.52, cy - r * 0.78, cx + r * 0.06, cy - r * 0.22)
        draw.ellipse(leaf_box, fill=(116, 192, 92, 255), outline=(64, 114, 52, 240), width=max(1, stroke // 2))
        return

    if kind == "gather_sap":
        # Cute warm amber honey-gold sap droplet with sunny cream sheen
        pts = (
            (cx, cy - r * 0.88),
            (cx + r * 0.62, cy + r * 0.14),
            (cx, cy + r * 0.86),
            (cx - r * 0.62, cy + r * 0.14),
        )
        draw.polygon(pts, fill=(238, 174, 52, 255), outline=(124, 76, 22, 245))
        draw.ellipse((cx - r * 0.62, cy - r * 0.18, cx + r * 0.62, cy + r * 0.86),
                     fill=(238, 174, 52, 255), outline=(124, 76, 22, 245), width=stroke)
        draw.ellipse((cx - r * 0.28, cy + r * 0.04, cx - r * 0.02, cy + r * 0.34),
                     fill=(255, 244, 198, 225))
        return

    if kind == "gather_ore":
        # Cute faceted warm sky-teal & honey crystal nugget
        pts = (
            (cx, cy - r * 0.88),
            (cx + r * 0.74, cy - r * 0.16),
            (cx + r * 0.46, cy + r * 0.80),
            (cx - r * 0.46, cy + r * 0.80),
            (cx - r * 0.74, cy - r * 0.16),
        )
        draw.polygon(pts, fill=(118, 188, 206, 255), outline=(72, 62, 50, 245))
        draw.polygon(((cx, cy - r * 0.82), (cx + r * 0.56, cy - r * 0.16), (cx, cy + r * 0.22)),
                     fill=(238, 214, 142, 235))
        _draw_sparkle(draw, cx - r * 0.22, cy - r * 0.28, r * 0.26, (255, 252, 240, 240))
        return

    if kind == "gather_shell":
        # Cute scalloped warm peach-cream seashell
        draw.pieslice((cx - r * 0.88, cy - r * 0.75, cx + r * 0.88, cy + r * 0.95),
                      190, 350, fill=(246, 206, 172, 255), outline=(120, 82, 58, 245), width=stroke)
        for dx in (-0.34, 0.0, 0.34):
            draw.line((cx, cy + r * 0.55, cx + r * dx, cy - r * 0.50), fill=(156, 110, 82, 200), width=max(1, stroke // 2))
        return

    if kind in {"gather_coral", "gather_coral_branch"}:
        # Cute rounded warm coral-salmon reef branches
        bw = max(2, round(size * 0.18))
        coral = (238, 132, 118, 255)
        draw.line((cx, cy + r * 0.72, cx, cy - r * 0.58), fill=coral, width=bw)
        draw.line((cx, cy + r * 0.10, cx - r * 0.56, cy - r * 0.42), fill=coral, width=bw)
        draw.line((cx, cy - r * 0.04, cx + r * 0.56, cy - r * 0.52), fill=coral, width=bw)
        for bx, by in ((cx, cy - r * 0.58), (cx - r * 0.56, cy - r * 0.42), (cx + r * 0.56, cy - r * 0.52)):
            tr = bw * 0.58
            draw.ellipse((bx - tr, by - tr, bx + tr, by + tr), fill=(248, 168, 154, 255))
        return

    if kind == "gather_mushroom":
        # Cute cozy warm-terracotta mushroom cap on cream stem
        stem_w, stem_h = r * 0.56, r * 0.72
        draw.rounded_rectangle(
            (cx - stem_w / 2, cy - r * 0.04, cx + stem_w / 2, cy + stem_h),
            radius=max(1, round(stem_w * 0.35)),
            fill=(246, 231, 204, 255), outline=(116, 78, 52, 240), width=max(1, stroke // 2),
        )
        draw.pieslice(
            (cx - r * 0.88, cy - r * 0.86, cx + r * 0.88, cy + r * 0.46),
            180, 360, fill=(214, 96, 78, 255), outline=(116, 56, 44, 245), width=stroke,
        )
        for sx, sy, sr in ((-0.32, -0.34, 0.14), (0.28, -0.40, 0.13), (0.02, -0.60, 0.11)):
            draw.ellipse((cx + r * sx - r * sr, cy + r * sy - r * sr,
                          cx + r * sx + r * sr, cy + r * sy + r * sr),
                         fill=(255, 244, 224, 235))
        return

    if kind == "gather_weed":
        # Cute tied fresh meadow-green wildgrass blades
        gw = max(2, round(size * 0.16))
        draw.line((cx - r * 0.16, cy + r * 0.68, cx - r * 0.64, cy - r * 0.46), fill=(104, 184, 84, 255), width=gw)
        draw.line((cx, cy + r * 0.72, cx, cy - r * 0.76), fill=(122, 202, 92, 255), width=gw)
        draw.line((cx + r * 0.16, cy + r * 0.68, cx + r * 0.64, cy - r * 0.44), fill=(96, 174, 78, 255), width=gw)
        draw.rounded_rectangle(
            (cx - r * 0.34, cy + r * 0.14, cx + r * 0.34, cy + r * 0.44),
            radius=max(1, round(r * 0.14)),
            fill=(242, 214, 138, 255), outline=(136, 98, 44, 230), width=max(1, stroke // 2),
        )
        return

    # Warm fallback emblem if asset_root is absent in a synthetic test
    fallback_colors = {
        "fish": (244, 152, 72, 255),
        "insect": (242, 194, 72, 255),
        "shellfish": (232, 102, 86, 255),
        "gather_flower": (245, 178, 56, 255),
        "flower_harvest": (245, 178, 56, 255),
        "gather_fruit": (228, 98, 96, 255),
        "fruit_harvest": (228, 98, 96, 255),
        "gather_crop": (240, 142, 54, 255),
        "crop_harvest": (240, 142, 54, 255),
        "gather_mushroom": (214, 96, 78, 255),
        "gather_weed": (112, 194, 88, 255),
    }
    fill_col = fallback_colors.get(kind, (240, 196, 92, 255))
    draw.ellipse((cx - r * 0.72, cy - r * 0.72, cx + r * 0.72, cy + r * 0.72),
                 fill=fill_col, outline=outline, width=stroke)


def _draw_tier_gem_icon(
    draw,
    tier: str,
    cx: float,
    cy: float,
    size: float,
    *,
    is_dark: bool,
) -> None:
    """Draw a crisp 2x-supersampled miniature colored tier gem icon (Purple / Gold).

    Strictly a miniature inline icon replacing `'T'` and `'V'` text on Row 2
    fauna chips — never a row/pill background fill.
    """
    r = max(2.2, size / 2.0)
    rx = r * 0.84
    ry = r * 0.94
    diamond = (
        (cx, cy - ry),
        (cx + rx, cy),
        (cx, cy + ry),
        (cx - rx, cy),
    )
    facet = (
        (cx, cy - ry * 0.78),
        (cx + rx * 0.44, cy - ry * 0.06),
        (cx, cy + ry * 0.06),
        (cx - rx * 0.44, cy - ry * 0.06),
    )
    if tier == "purple":
        fill = (192, 128, 255, 255) if is_dark else (142, 74, 224, 255)
        rim = (102, 48, 172, 250) if is_dark else (86, 36, 148, 250)
        sheen = (238, 214, 255, 235)
    else:
        # Gold / Vivid tier gem: luminous honey-amber-gold diamond
        fill = (250, 206, 74, 255) if is_dark else (228, 166, 26, 255)
        rim = (156, 102, 14, 250) if is_dark else (138, 88, 10, 250)
        sheen = (255, 248, 206, 240)
    draw.polygon(diamond, fill=fill, outline=rim)
    draw.polygon(facet, fill=sheen)
    if tier == "vivid":
        _draw_sparkle(draw, cx, cy, r * 0.48, (255, 254, 238, 250))


def pil_available() -> bool:
    """Return True when Pillow and ImageTk are available for 2x HUD chrome."""
    return bool(_PIL_AVAILABLE and Image is not None and ImageDraw is not None and ImageTk is not None)


def parse_hex_color(value: str, alpha: int = 255) -> tuple[int, int, int, int]:
    """Parse ``#RRGGBB`` (or ``#RGB``) into an ``(R, G, B, A)`` tuple."""
    text = (value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) != 6:
        return (15, 36, 64, alpha)
    try:
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16), alpha)
    except ValueError:
        return (15, 36, 64, alpha)


def blend_rgba(
    base: tuple[int, int, int, int],
    over: tuple[int, int, int, int],
    ratio: float,
) -> tuple[int, int, int, int]:
    """Linearly interpolate two RGBA colors."""
    t = max(0.0, min(1.0, float(ratio)))
    return (
        round(base[0] + (over[0] - base[0]) * t),
        round(base[1] + (over[1] - base[1]) * t),
        round(base[2] + (over[2] - base[2]) * t),
        round(base[3] + (over[3] - base[3]) * t),
    )


def is_purple_hex(value: str | None) -> bool:
    """Return True if a hex color falls in the purple/violet/magenta band.

    Used by the Status Bar fail-closed guard and tests to guarantee no purple
    line, strip, border, or pill chrome ever appears in Status Bar rendering.
    """
    if not isinstance(value, str) or not value.strip().startswith("#"):
        return False
    r, g, b, _ = parse_hex_color(value)
    rf, gf, bf = r / 255.0, g / 255.0, b / 255.0
    mx, mn = max(rf, gf, bf), min(rf, gf, bf)
    delta = mx - mn
    if delta < 0.08:
        return False
    if mx == rf:
        hue = 60.0 * (((gf - bf) / delta) % 6.0)
    elif mx == gf:
        hue = 60.0 * (((bf - rf) / delta) + 2.0)
    else:
        hue = 60.0 * (((rf - gf) / delta) + 4.0)
    # Purple / violet / magenta band roughly spans 255..320 degrees.
    return 255.0 <= hue <= 320.0


def clear_font_caches() -> None:
    """Clear PIL & private font lookup caches (used after on-demand language pack install/delete)."""
    _PIL_FONT_PATH_CACHE.clear()
    _PIL_FONT_CACHE.clear()
    _PIL_FONT_FALLBACK_MAP.clear()
    _PIL_FONT_NOTDEF_CACHE.clear()
    _PIL_FONT_GLYPH_CACHE.clear()


def register_private_font(
    asset_root: str | Path | None = None,
    *,
    locale: str | None = None,
    data_dir: str | Path | None = None,
) -> tuple[str | None, Path | None]:
    """Privately register a verified bundled or language-pack SIL OFL font for this process on Windows.

    Uses ``AddFontResourceExW(..., FR_PRIVATE, 0)`` so no system-wide font
    install or admin privilege is required, and falls back cleanly on headless
    or non-Windows environments.
    """
    font_path = resolve_font_asset(asset_root, locale=locale, data_dir=data_dir)
    if font_path is None:
        return None, None
    resolved = font_path.resolve()
    registered = _REGISTERED_FONTS.get(resolved)
    if registered is None:
        registered = False
        if sys.platform == "win32":
            try:
                gdi32 = _private_win32_dll("gdi32")
                gdi32.AddFontResourceExW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID)
                gdi32.AddFontResourceExW.restype = ctypes.c_int
                added = int(gdi32.AddFontResourceExW(str(resolved), _FR_PRIVATE, None))
                registered = added > 0
            except Exception:
                _LOG.debug("private font registration unavailable for %s", resolved, exc_info=True)
        _REGISTERED_FONTS[resolved] = registered
    family = resolve_font_family(resolved, locale=locale) if registered else None
    return family, resolved


def resolve_tk_font_family(root, preferred_family: str | None, fallback: str = "Segoe UI") -> str:
    """Return ``preferred_family`` when Tk can actually use it, else ``fallback``."""
    if not preferred_family or root is None:
        return fallback
    try:
        from tkinter import font as tkfont
        families = tkfont.families(root)
        if preferred_family in families:
            return preferred_family
    except Exception:
        pass
    return fallback


def apply_rounded_window_region(hwnd: int | None, width: int, height: int, radius: int) -> None:
    """Clip a native Windows overlay HWND to a smooth rounded rectangle."""
    if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0:
        return
    if width <= 0 or height <= 0:
        return
    try:
        r = max(2, min(int(radius), width // 2, height // 2))
        gdi32 = _private_win32_dll("gdi32")
        user32 = _private_win32_dll("user32")
        gdi32.CreateRoundRectRgn.argtypes = (
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        )
        gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
        gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
        gdi32.DeleteObject.restype = wintypes.BOOL
        user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
        user32.SetWindowLongW.restype = wintypes.LONG
        user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HRGN, wintypes.BOOL)
        user32.SetWindowRgn.restype = ctypes.c_int
        region = gdi32.CreateRoundRectRgn(0, 0, int(width), int(height), r * 2, r * 2)
        if region:
            if not user32.SetWindowRgn(wintypes.HWND(hwnd), region, True):
                gdi32.DeleteObject(region)
    except Exception:
        _LOG.debug("rounded window region skipped", exc_info=True)


def _draw_sparkle(draw, cx: float, cy: float, radius: float, fill: tuple[int, int, int, int]) -> None:
    """Draw a tiny cozy 4-point Petit Planet star sparkle."""
    inner = max(1.0, radius * 0.30)
    points = (
        (cx, cy - radius),
        (cx + inner, cy - inner),
        (cx + radius, cy),
        (cx + inner, cy + inner),
        (cx, cy + radius),
        (cx - inner, cy + inner),
        (cx - radius, cy),
        (cx - inner, cy - inner),
    )
    draw.polygon(points, fill=fill)


def _rounded_vertical_gradient(
    width: int,
    height: int,
    radius: int,
    top_rgba: tuple[int, int, int, int],
    bottom_rgba: tuple[int, int, int, int],
):
    """Create a vertical gradient RGBA image clipped to a rounded rectangle."""
    grad = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    px = ImageDraw.Draw(grad)
    span = max(1, height - 1)
    for y in range(height):
        color = blend_rgba(top_rgba, bottom_rgba, y / span)
        px.line((0, y, width, y), fill=color)
    mask = Image.new("L", (width, height), 0)
    mask_draw = ImageDraw.Draw(mask)
    mask_draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=radius, fill=255)
    result = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    result.paste(grad, (0, 0), mask)
    return result


@dataclass(frozen=True, slots=True)
class StatusPillSpec:
    """Geometry and semantic role for one pill inside the Status Bar."""

    key: str
    left: int
    top: int
    width: int
    height: int
    sprite_box: tuple[int, int, int, int] | None = None
    inline_charms: tuple[tuple[str, int, int, int], ...] = ()
    tier_gems: tuple[tuple[str, int, int, int], ...] = ()


@dataclass(frozen=True, slots=True)
class StatusTextRun:
    """A single positioned text run inside the 32-bit layered Status Bar."""

    x: int
    cy: float
    text: str
    color_role: str = "foreground"  # foreground | stamina | coins | tier_purple | tier_gold | muted
    tabular_digits: bool = True


@dataclass(frozen=True, slots=True)
class StatusGoalBarSpec:
    """Geometry and state for one slim Session Goal progress bar inside Status Bar."""

    track_left: int
    track_top: int
    track_width: int
    track_height: int
    ratio: float
    completed: bool
    label: str
    label_x: int
    label_cy: float
    label_px: int
    icon_key: str = ""
    icon_cx: int = 0
    icon_cy: int = 0
    icon_px: int = 0


@dataclass(frozen=True, slots=True)
class HudDockItemSpec:
    """Geometry and semantic visual state for one item in the vertical 2-icon HUD dock."""

    action_id: str
    kind: str  # "menu_tray" | "circle_btn" | "running_pill" | "menu_chip"
    left: int
    top: int
    width: int
    height: int
    icon_key: str = ""
    secondary_icon_key: str = ""
    text: str = ""
    active: bool = False
    completed: bool = False
    menu_open: bool = False
    clock_cx: int = 0
    icon_cx: int = 0
    text_x: int = 0
    icon_px: int = 0
    text_px: int = 0
    divider_x: int = 0


@dataclass(frozen=True, slots=True)
class FarmTimerButtonSpec:
    """Geometry and localized content for one side stopwatch button."""

    category: str
    left: int
    top: int
    width: int
    height: int
    active: bool = False
    elapsed_text: str = ""
    pace_text: str = ""
    label: str = ""
    icon_key: str = ""
    clock_cx: int = 0
    icon_cx: int = 0
    text_x: int = 0
    pace_x: int = 0
    time_px: int = 0
    pace_px: int = 0
    label_px: int = 0
    icon_px: int = 0


_CLOCK_TEXT_RE = re.compile(r"^\d{1,2}(?::\d{2})+$")


def _draw_tabular_text(
    draw,
    x: float,
    cy: float,
    text: str,
    font,
    fill: tuple[int, int, int, int],
    *,
    digit_cell_w: float,
    tabular: bool = True,
) -> float:
    """Draw regular-weight bundled SIL OFL text with crisp proportional numerals.

    - Colon clocks (``HH:MM:SS`` / ``MM:SS``) center each proportional digit group
      inside a fixed group box so colons never wiggle and narrow digits like ``1``
      keep natural tight kerning (zero ``0 1`` gap).
    - Counters and metrics (``Cá 18``, ``349``, ``421``, ``74 xu``) render with
      natural proportional kerning while ``_stable_text_width`` locks the outer
      chip/segment width (zero ``1 8`` / ``3 49`` gaps and zero horizontal jitter).
    """
    if not text:
        return x
    # Vertical centering based on script-appropriate reference ascender/descender
    # height so rows never bob vertically across Latin, Vietnamese, CJK, Thai, or Cyrillic.
    try:
        ref_sample = "08Cá"
        for ch in text:
            o = ord(ch)
            if 0x0E00 <= o <= 0x0E7F:
                ref_sample = "08กั"
                break
            if 0xAC00 <= o <= 0xD7AF:
                ref_sample = "08한"
                break
            if (0x4E00 <= o <= 0x9FFF) or (0x3040 <= o <= 0x30FF):
                ref_sample = "08中"
                break
            if 0x0400 <= o <= 0x04FF:
                ref_sample = "08Дg"
                break
        ref = pil_textbbox(draw, ref_sample, font, stroke_width=0)
        y = round(cy - (ref[1] + ref[3]) / 2.0)
    except Exception:
        y = round(cy)
    if tabular and _CLOCK_TEXT_RE.match(text):
        cursor = float(x)
        parts = text.split(":")
        try:
            colon_adv = pil_textlength(draw, ":", font)
        except Exception:
            cb = pil_textbbox(draw, ":", font, stroke_width=0)
            colon_adv = max(0.0, float(cb[2] - cb[0]))
        for idx, group in enumerate(parts):
            if idx > 0:
                pil_draw_text(draw, (round(cursor), y), ":", font, fill=fill, stroke_width=0)
                cursor += colon_adv
            box_w = len(group) * digit_cell_w
            try:
                gw = pil_textlength(draw, group, font)
                dx = max(0.0, (box_w - gw) / 2.0)
            except Exception:
                dx = 0.0
            pil_draw_text(draw, (round(cursor + dx), y), group, font, fill=fill, stroke_width=0)
            cursor += box_w
        return cursor
    adv = pil_draw_text(draw, (round(x), y), text, font, fill=fill, stroke_width=0)
    return x + max(0.0, adv)


def render_status_bar_image(
    width: int,
    height: int,
    pills: Sequence[StatusPillSpec],
    tokens: ThemeTokens,
    *,
    scale: float = 1.0,
    transparent_outer: bool = False,
    bar_capsule: tuple[int, int, int, int, int] | None = None,
    asset_root: str | Path | None = None,
    row_dividers: Sequence[int] = (),
    text_runs: Sequence[StatusTextRun] = (),
    text_px: int = 12,
    surface_alpha: int | None = None,
    locale: str | None = None,
    goal_bar: StatusGoalBarSpec | None = None,
    goal_bars: Sequence[StatusGoalBarSpec] = (),
    row3_pills: Sequence[StatusPillSpec] = (),
    row3_text_runs: Sequence[StatusTextRun] = (),
    row3_divider_y: int | None = None,
    row3_alpha: float = 1.0,
    row3_clip_bottom: int | None = None,
):
    """Render 2x-supersampled Petit Planet cozy Status Bar chrome as a PIL RGBA image.

    Guarantees zero purple chrome colors in surfaces, borders, dividers, and
    pill fills; miniature colored Purple/Gold tier gem icons are drawn strictly
    as tiny inline badges on Row 2 fauna chips when supplied in ``pill.tier_gems``.
    When ``text_runs`` is provided with ``transparent_outer=True``, renders the
    complete 32-bit RGBA surface ready for ``UpdateLayeredWindow(ULW_ALPHA)``.
    Optional ``row3_*`` arguments composite Row 3 onto an isolated clipped/faded
    layer during smooth reveal/collapse transitions with zero Row 1/Row 2 jitter.
    """
    if not pil_available() or width <= 0 or height <= 0:
        return None
    s = _SUPERSAMPLE
    W, H = width * s, height * s
    is_dark = parse_hex_color(tokens.surface)[0] < 128
    outer_bg = (0, 0, 0, 0) if transparent_outer else parse_hex_color(tokens.background, 255)
    canvas = Image.new("RGBA", (W, H), outer_bg)
    draw = ImageDraw.Draw(canvas)

    border_hex = tokens.border
    if is_purple_hex(border_hex):
        border_hex = "#725f4e" if is_dark else "#d5c3a8"
    border_width = max(1, round(1.0 * scale * s))
    border_alpha = 165 if is_dark else 195
    body_alpha = (
        int(surface_alpha)
        if surface_alpha is not None
        else ((192 if is_dark else 210) if transparent_outer else 255)
    )

    bar_pills = list(pills)
    r3_pills_list = list(row3_pills)
    r3_alpha_clamped = max(0.0, min(1.0, float(row3_alpha)))

    # Steady Status Bar capsule (anchored at bottom)
    if bar_capsule is not None:
        bx, by, bw, bh, br = bar_capsule
    else:
        bx, by, bw, bh = 0, 0, width, height
        single_pill = (len(bar_pills) + len(r3_pills_list)) == 1
        br = (bh // 2) if single_pill else min(round(14 * scale), bh // 2)

    single_bar_pill = (len(bar_pills) == 1) and not r3_pills_list

    if bw > 0 and bh > 0:
        BX, BY, BW, BH, BR = bx * s, by * s, bw * s, bh * s, min(br * s, (bh * s) // 2, (bw * s) // 2)
        top_col = parse_hex_color(tokens.surface_top, body_alpha)
        bot_col = parse_hex_color(tokens.surface, body_alpha)
        shell = _rounded_vertical_gradient(BW, BH, BR, top_col, bot_col)
        canvas.alpha_composite(shell, (BX, BY))
        rim_layer = Image.new("RGBA", (BW, BH), (0, 0, 0, 0))
        rim_draw = ImageDraw.Draw(rim_layer)
        # Subtle warm sunlit inner top-edge highlight inside the glass rim
        inner_inset = max(2, border_width)
        inner_r = max(1, BR - inner_inset)
        sheen_col = (255, 238, 196, 46) if is_dark else (255, 255, 255, 165)
        if BW > 2 * inner_inset + 4 and BH > 2 * inner_inset + 4:
            rim_draw.rounded_rectangle(
                (inner_inset, inner_inset, BW - 1 - inner_inset, BH - 1 - inner_inset),
                radius=inner_r,
                outline=sheen_col,
                width=max(1, round(0.75 * scale * s)),
            )
        rim_draw.rounded_rectangle(
            (0, 0, BW - 1, BH - 1),
            radius=BR,
            outline=parse_hex_color(border_hex, border_alpha),
            width=border_width,
        )
        # Soft gold horizontal hairline dividers strictly separating Row 1 / Row 2 / Row 3
        # Drawn onto rim_layer BEFORE alpha_composite so they blend cleanly over
        # the translucent glass surface without punching a lower-alpha hole!
        div_inset = max(round(14 * scale * s), min(BW // 10, round(20 * scale * s)))
        div_col = (244, 206, 106, 72) if is_dark else (188, 148, 78, 115)
        div_w = max(1, round(0.75 * scale * s))
        if row_dividers:
            for div_y in row_dividers:
                dy = round(div_y * s) - BY
                if 4 < dy < BH - 4 and div_inset < BW - div_inset:
                    rim_draw.line((div_inset, dy, BW - div_inset, dy), fill=div_col, width=div_w)
        if row3_divider_y is not None and r3_alpha_clamped > 0.01:
            r3_dy = round(row3_divider_y * s) - BY
            if 4 < r3_dy < BH - 4 and div_inset < BW - div_inset:
                r3_div_a = max(1, round(div_col[3] * r3_alpha_clamped))
                rim_draw.line(
                    (div_inset, r3_dy, BW - div_inset, r3_dy),
                    fill=(div_col[0], div_col[1], div_col[2], r3_div_a),
                    width=div_w,
                )
        canvas.alpha_composite(rim_layer, (BX, BY))
        # Delicate Starsea 4-point warm sparkles subtly tucked in the outer capsule corners,
        # strictly clear of Row 1 text runs (so e.g. '127 Dough' never collides with a sparkle).
        spark_main = (248, 222, 136, 175) if is_dark else (214, 158, 52, 180)
        left_text_edge = min((r.x for r in text_runs), default=bx + bw) if text_runs else (bx + bw)
        right_text_clear = (bx + bw) - round(12.5 * scale)
        row1_right_busy = any(
            (r.cy <= by + round(26 * scale)) and (r.x >= right_text_clear - round(40 * scale))
            for r in text_runs
        ) if text_runs else False
        if not single_bar_pill and bw >= round(160 * scale) and bh >= round(36 * scale):
            if left_text_edge >= bx + round(12 * scale):
                _draw_sparkle(draw, BX + round(8.5 * scale * s), BY + round(8.5 * scale * s), 2.6 * scale * s, spark_main)
            if not row1_right_busy:
                _draw_sparkle(draw, BX + BW - round(8.5 * scale * s), BY + round(8.5 * scale * s), 2.6 * scale * s, spark_main)
        elif single_bar_pill and bw >= round(96 * scale) and bh >= round(20 * scale):
            if left_text_edge >= bx + round(11 * scale):
                _draw_sparkle(draw, BX + round(8.0 * scale * s), BY + round(8.0 * scale * s), 2.2 * scale * s, spark_main)
            if not row1_right_busy:
                _draw_sparkle(draw, BX + BW - round(8.0 * scale * s), BY + round(8.0 * scale * s), 2.2 * scale * s, spark_main)
        elif bw >= round(72 * scale) and bh >= round(20 * scale) and not row1_right_busy:
            _draw_sparkle(draw, BX + BW - round(8.0 * scale * s), BY + round(7.5 * scale * s), 2.1 * scale * s, spark_main)

    def _draw_pills_onto(target_canvas, target_draw, pills_seq: Sequence[StatusPillSpec]) -> None:
        for pill in pills_seq:
            x1 = max(2, pill.left * s)
            y1 = max(2, pill.top * s)
            x2 = min(W - 3, (pill.left + pill.width) * s)
            y2 = min(H - 3, (pill.top + pill.height) * s)
            pw, ph = x2 - x1, y2 - y1
            if not single_bar_pill and pill.key != "system" and pw > 4 and ph > 4:
                pr = min(ph // 2, pw // 2)
                if pill.key in {"fish", "insect", "shellfish"}:
                    base_hex = tokens.chip_tint_fauna
                elif pill.key.startswith("gather_"):
                    base_hex = tokens.chip_tint_gather
                else:
                    base_hex = tokens.surface_alt
                if is_purple_hex(base_hex):
                    base_hex = tokens.surface_alt
                surf_rgba = parse_hex_color(tokens.surface, body_alpha)
                chip_alpha = min(218, body_alpha + 10) if transparent_outer else 255
                fill_rgba = blend_rgba(surf_rgba, parse_hex_color(base_hex, chip_alpha), 0.72 if is_dark else 0.82)
                target_draw.rounded_rectangle(
                    (x1, y1, x2 - 1, y2 - 1),
                    radius=pr,
                    fill=fill_rgba,
                    outline=parse_hex_color(tokens.pill_border, 95 if is_dark else 140),
                    width=max(1, round(0.75 * scale * s)),
                )
            # Cute circular warm-cream medallion holding colorful Petit Planet category sprite
            if pill.sprite_box is not None:
                sx1, sy1, sx2, sy2 = (v * s for v in pill.sprite_box)
                sw_box, sh_box = sx2 - sx1, sy2 - sy1
                if sw_box > 6 and sh_box > 6:
                    diam = min(sw_box, sh_box)
                    scx, scy = (sx1 + sx2) / 2.0, (sy1 + sy2) / 2.0
                    mx1, my1 = round(scx - diam / 2.0), round(scy - diam / 2.0)
                    med_fill = parse_hex_color(tokens.icon_tile_bg, 248 if is_dark else 255)
                    med_rim = parse_hex_color(tokens.pill_border, 155 if is_dark else 190)
                    target_draw.ellipse(
                        (mx1, my1, mx1 + diam - 1, my1 + diam - 1),
                        fill=med_fill,
                        outline=med_rim,
                        width=max(1, round(0.75 * scale * s)),
                    )
                    _draw_cozy_sprite(
                        target_canvas, target_draw, pill.key, scx, scy, diam * 0.88,
                        is_dark=is_dark, asset_root=asset_root,
                    )
            # Cozy inline mini charms on Row 1 (clock, stamina lightning, golden coin, warm dots)
            for charm_kind, ccx, ccy, csize in pill.inline_charms:
                _draw_cozy_sprite(
                    target_canvas, target_draw, charm_kind, ccx * s, ccy * s, csize * s,
                    is_dark=is_dark, asset_root=asset_root,
                )
            # Miniature colored Purple/Gold tier gem icons on Row 2 fauna chips
            for tier_kind, gcx, gcy, gsize in pill.tier_gems:
                _draw_tier_gem_icon(
                    target_draw, tier_kind, gcx * s, gcy * s, gsize * s, is_dark=is_dark,
                )

    _draw_pills_onto(canvas, draw, bar_pills)

    # Crisp 2x-supersampled regular-weight bundled SIL OFL typography (tabular fixed digit width)
    pil_font = (
        _load_pil_font(round(text_px * s), asset_root=asset_root, bold=False, locale=locale)
        if (text_runs or row3_text_runs)
        else None
    )
    role_colors = {
        "foreground": parse_hex_color(tokens.foreground, 255),
        "muted": parse_hex_color(tokens.muted, 245),
        "stamina": (249, 206, 118, 255) if is_dark else (154, 87, 18, 255),
        "coins": (248, 222, 122, 255) if is_dark else (143, 94, 12, 255),
        "tier_purple": (232, 208, 255, 255) if is_dark else (109, 52, 184, 255),
        "tier_gold": (255, 226, 122, 255) if is_dark else (158, 102, 8, 255),
    }
    digit_cell_w = (
        max(pil_textlength(draw, d, pil_font) for d in "0123456789")
        if pil_font is not None
        else 0.0
    )

    if text_runs and pil_font is not None:
        for run in text_runs:
            col = role_colors.get(run.color_role, role_colors["foreground"])
            _draw_tabular_text(
                draw, run.x * s, run.cy * s, run.text, pil_font, col,
                digit_cell_w=digit_cell_w, tabular=run.tabular_digits,
            )

    # Optional animated Row 3 layer (smooth alpha + bottom-clipped so it never bleeds past capsule rim)
    if (r3_pills_list or row3_text_runs) and r3_alpha_clamped > 0.01:
        r3_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        r3_draw = ImageDraw.Draw(r3_layer)
        _draw_pills_onto(r3_layer, r3_draw, r3_pills_list)
        if row3_text_runs and pil_font is not None:
            for run in row3_text_runs:
                col = role_colors.get(run.color_role, role_colors["foreground"])
                _draw_tabular_text(
                    r3_draw, run.x * s, run.cy * s, run.text, pil_font, col,
                    digit_cell_w=digit_cell_w, tabular=run.tabular_digits,
                )
        if row3_clip_bottom is not None:
            clip_y = max(0, min(H, round(row3_clip_bottom * s)))
            if clip_y < H:
                r3_draw.rectangle((0, clip_y, W - 1, H - 1), fill=(0, 0, 0, 0))
        if r3_alpha_clamped < 0.999:
            r_c, g_c, b_c, a_c = r3_layer.split()
            a_c = a_c.point(lambda v: round(v * r3_alpha_clamped))
            r3_layer = Image.merge("RGBA", (r_c, g_c, b_c, a_c))
        canvas.alpha_composite(r3_layer)

    # Optional slim rounded Session Goal progress bar(s) at bottom inner edge of capsule
    active_goal_bars: list[StatusGoalBarSpec] = list(goal_bars) if goal_bars else ([goal_bar] if goal_bar is not None else [])
    goal_font_cache: dict[int, tuple[object, float]] = {}
    for gbar in active_goal_bars:
        if gbar is None or gbar.track_width <= 4 or gbar.track_height <= 0:
            continue
        if gbar.icon_key and gbar.icon_px > 0:
            _draw_cozy_sprite(
                canvas, draw, gbar.icon_key, gbar.icon_cx * s, gbar.icon_cy * s, gbar.icon_px * s,
                is_dark=is_dark, asset_root=asset_root,
            )
        tx1 = max(2, round(gbar.track_left * s))
        ty1 = max(2, round(gbar.track_top * s))
        tx2 = min(W - 3, round((gbar.track_left + gbar.track_width) * s))
        ty2 = min(H - 3, round((gbar.track_top + gbar.track_height) * s))
        tw_px = max(2, tx2 - tx1)
        th_px = max(2, ty2 - ty1)
        tr = max(2, th_px // 2)
        track_fill = (255, 248, 232, 42) if is_dark else (110, 88, 66, 40)
        track_border = (255, 236, 198, 56) if is_dark else (138, 114, 88, 62)
        draw.rounded_rectangle(
            (tx1, ty1, tx2, ty2),
            radius=tr,
            fill=track_fill,
            outline=track_border,
            width=max(1, round(0.65 * scale * s)),
        )
        clamped_ratio = max(0.0, min(1.0, float(gbar.ratio)))
        if clamped_ratio > 0.0:
            fill_w = max(th_px, round(tw_px * clamped_ratio))
            fx2 = min(tx2, tx1 + fill_w)
            if gbar.completed:
                bar_fill = (79, 209, 148, 246) if is_dark else (43, 158, 103, 246)
                bar_hi = (176, 245, 212, 115) if is_dark else (142, 230, 186, 100)
            else:
                bar_fill = (234, 179, 72, 246) if is_dark else (214, 152, 40, 246)
                bar_hi = (255, 226, 150, 115) if is_dark else (250, 214, 128, 100)
            draw.rounded_rectangle((tx1, ty1, fx2, ty2), radius=tr, fill=bar_fill)
            if th_px >= 6 and (fx2 - tx1) > th_px:
                hi_y2 = ty1 + max(1, th_px // 3)
                draw.rounded_rectangle((tx1 + 1, ty1 + 1, fx2 - 1, hi_y2), radius=max(1, tr // 2), fill=bar_hi)
        if gbar.label:
            cached_gf = goal_font_cache.get(gbar.label_px)
            if cached_gf is None:
                gf = _load_pil_font(round(gbar.label_px * s), asset_root=asset_root, bold=False, locale=locale)
                gdw = (
                    max(pil_textlength(draw, d, gf) for d in "0123456789")
                    if gf is not None else 0.0
                )
                cached_gf = (gf, gdw)
                goal_font_cache[gbar.label_px] = cached_gf
            goal_font, g_digit_w = cached_gf
            if goal_font is not None:
                if gbar.completed:
                    lbl_col = (132, 236, 186, 255) if is_dark else (28, 126, 78, 255)
                else:
                    lbl_col = (248, 218, 134, 255) if is_dark else (146, 98, 16, 255)
                _draw_tabular_text(
                    draw, gbar.label_x * s, gbar.label_cy * s, gbar.label, goal_font, lbl_col,
                    digit_cell_w=g_digit_w, tabular=True,
                )

    final_img = canvas.resize((width, height), Image.Resampling.LANCZOS)
    if transparent_outer:
        # Exact 2x2 box-filter alpha eliminates Lanczos ringing outside rounded corners.
        final_alpha = canvas.split()[3].resize((width, height), Image.Resampling.BOX)
        final_img.putalpha(final_alpha)
    return final_img


_WATERMARK_LABEL = "LongLeo"


def _load_branding_logo_rgba(asset_root: str | Path | None, target_px: int):
    """Return a cached crisp RGBA Logo A1 image sized to ``target_px`` (or None)."""
    if not pil_available() or target_px <= 0:
        return None
    logo_path = resolve_branding_logo(asset_root)
    if logo_path is None or not logo_path.is_file():
        return None
    cache_key = (logo_path.resolve(), int(target_px))
    cached = _STATUS_ICON_IMG_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        with Image.open(logo_path) as raw:
            rgba = raw.convert("RGBA")
            resized = rgba.resize((int(target_px), int(target_px)), Image.Resampling.LANCZOS)
        if len(_STATUS_ICON_IMG_CACHE) > 256:
            _STATUS_ICON_IMG_CACHE.clear()
        _STATUS_ICON_IMG_CACHE[cache_key] = resized
        return resized
    except Exception:
        return None


def plan_status_watermark_size(
    *,
    scale: float = 1.0,
    asset_root: str | Path | None = None,
    label: str = _WATERMARK_LABEL,
) -> tuple[int, int]:
    """Return compact logical ``(width, height)`` for the slim ``[Logo A1] LongLeo`` watermark."""
    sc = max(0.55, float(scale))
    pad_x = max(5, round(6.5 * sc))
    pad_y = max(2, round(2.5 * sc))
    logo_px = max(10, round(13.0 * sc))
    gap = max(3, round(3.8 * sc))
    text_px = max(8, round(9.6 * sc))
    measured = measure_status_text_width(label, text_px, asset_root=asset_root, tabular=False, locale="en")
    text_w = measured if measured is not None else max(28, round(len(label) * text_px * 0.56))
    width = pad_x + logo_px + gap + text_w + pad_x
    height = max(logo_px, text_px + 2) + 2 * pad_y
    return int(width), int(height)


def render_status_watermark_image(
    tokens: ThemeTokens,
    *,
    scale: float = 1.0,
    asset_root: str | Path | None = None,
    transparent_outer: bool = True,
    surface_alpha: int | None = None,
    label: str = _WATERMARK_LABEL,
):
    """Render a 2x-supersampled ultra-slim ``[Logo A1] LongLeo`` watermark pill.

    Uses the exact Petit Planet Dark Cozy / Light Sunlit warm espresso, ivory,
    and honey-gold tokens (zero purple chrome, zero white halo, zero UID/Star Code).
    """
    if not pil_available():
        return None
    width, height = plan_status_watermark_size(scale=scale, asset_root=asset_root, label=label)
    if width <= 0 or height <= 0:
        return None
    sc = max(0.55, float(scale))
    s = _SUPERSAMPLE
    W, H = width * s, height * s
    is_dark = parse_hex_color(tokens.surface)[0] < 128
    outer_bg = (0, 0, 0, 0) if transparent_outer else parse_hex_color(tokens.background, 255)
    canvas = Image.new("RGBA", (W, H), outer_bg)

    border_hex = tokens.border
    if is_purple_hex(border_hex):
        border_hex = "#725f4e" if is_dark else "#d5c3a8"
    body_alpha = (
        int(surface_alpha)
        if surface_alpha is not None
        else ((154 if is_dark else 182) if transparent_outer else 255)
    )
    border_alpha = 132 if is_dark else 166
    radius = min(H // 2, W // 2)

    top_col = parse_hex_color(tokens.surface_top, body_alpha)
    bot_col = parse_hex_color(tokens.surface, body_alpha)
    shell = _rounded_vertical_gradient(W, H, radius, top_col, bot_col)
    canvas.alpha_composite(shell, (0, 0))

    rim_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    rim_draw = ImageDraw.Draw(rim_layer)
    border_w = max(1, round(0.75 * sc * s))
    sheen_col = (255, 238, 196, 36) if is_dark else (255, 255, 255, 145)
    inner_inset = max(1, border_w)
    if W > 2 * inner_inset + 4 and H > 2 * inner_inset + 4:
        rim_draw.rounded_rectangle(
            (inner_inset, inner_inset, W - 1 - inner_inset, H - 1 - inner_inset),
            radius=max(1, radius - inner_inset),
            outline=sheen_col,
            width=max(1, round(0.6 * sc * s)),
        )
    rim_draw.rounded_rectangle(
        (0, 0, W - 1, H - 1),
        radius=radius,
        outline=parse_hex_color(border_hex, border_alpha),
        width=border_w,
    )
    canvas.alpha_composite(rim_layer, (0, 0))

    pad_x = max(5, round(6.5 * sc))
    logo_px = max(10, round(13.0 * sc))
    gap = max(3, round(3.8 * sc))
    text_px = max(8, round(9.6 * sc))

    logo_s = logo_px * s
    logo_img = _load_branding_logo_rgba(asset_root, logo_s)
    if logo_img is not None:
        lx = pad_x * s
        ly = (H - logo_s) // 2
        if is_dark:
            # Gentle 92% presence so the emblem sits calmly without distracting gameplay
            r_c, g_c, b_c, a_c = logo_img.split()
            a_c = a_c.point(lambda v: (v * 235) // 255)
            logo_draw = Image.merge("RGBA", (r_c, g_c, b_c, a_c))
        else:
            logo_draw = logo_img
        canvas.alpha_composite(logo_draw, (lx, ly))

    pil_font = _load_pil_font(round(text_px * s), asset_root=asset_root, bold=False, locale="en")
    if pil_font is not None:
        draw = ImageDraw.Draw(canvas)
        text_col = (242, 232, 210, 206) if is_dark else (74, 55, 40, 212)
        tx = (pad_x + logo_px + gap) * s
        cy = H / 2.0
        _draw_tabular_text(draw, float(tx), cy, label, pil_font, text_col, digit_cell_w=0.0, tabular=False)

    final_img = canvas.resize((width, height), Image.Resampling.LANCZOS)
    if transparent_outer:
        final_alpha = canvas.split()[3].resize((width, height), Image.Resampling.BOX)
        final_img.putalpha(final_alpha)
    return final_img



_UID_MASK_LABEL = "UID: ••••••••"


def render_uid_mask_image(
    width: int,
    height: int,
    tokens: ThemeTokens,
    *,
    scale: float = 1.0,
    asset_root: str | Path | None = None,
    transparent_outer: bool = True,
    label: str = _UID_MASK_LABEL,
):
    """Render a 100%-opaque Streamer Mode ``UID: ••••••••`` privacy cover pill.

    Uses ``alpha=255`` across the pill interior so zero real UID pixels can ever
    bleed through in screenshots, OBS recordings, or livestreams, while matching
    the Petit Planet Dark Cozy / Light Sunlit warm palette (zero purple chrome).
    """
    if not pil_available() or width <= 0 or height <= 0:
        return None
    sc = max(0.55, float(scale))
    s = _SUPERSAMPLE
    W, H = width * s, height * s
    is_dark = parse_hex_color(tokens.surface)[0] < 128
    outer_bg = (0, 0, 0, 0) if transparent_outer else parse_hex_color(tokens.background, 255)
    canvas = Image.new("RGBA", (W, H), outer_bg)

    border_hex = tokens.border
    if is_purple_hex(border_hex):
        border_hex = "#725f4e" if is_dark else "#d5c3a8"
    # Soft corner radius keeps the entire UID glyph area covered at solid alpha=255
    radius = min(H // 2, max(4, round(6.5 * sc * s)))
    top_col = parse_hex_color(tokens.surface_top, 255)
    bot_col = parse_hex_color(tokens.surface, 255)
    shell = _rounded_vertical_gradient(W, H, radius, top_col, bot_col)
    canvas.alpha_composite(shell, (0, 0))

    rim_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    rim_draw = ImageDraw.Draw(rim_layer)
    border_w = max(1, round(0.85 * sc * s))
    sheen_col = (255, 238, 196, 42) if is_dark else (255, 255, 255, 165)
    inner_inset = max(1, border_w)
    if W > 2 * inner_inset + 4 and H > 2 * inner_inset + 4:
        rim_draw.rounded_rectangle(
            (inner_inset, inner_inset, W - 1 - inner_inset, H - 1 - inner_inset),
            radius=max(1, radius - inner_inset),
            outline=sheen_col,
            width=max(1, round(0.6 * sc * s)),
        )
    rim_draw.rounded_rectangle(
        (0, 0, W - 1, H - 1),
        radius=radius,
        outline=parse_hex_color(border_hex, 210 if is_dark else 220),
        width=border_w,
    )
    canvas.alpha_composite(rim_layer, (0, 0))

    text_px = max(9, min(height - 4, round(12.2 * sc)))
    pil_font = _load_pil_font(round(text_px * s), asset_root=asset_root, bold=False, locale="en")
    if pil_font is not None:
        # Draw onto a separate transparent layer and alpha_composite onto canvas so
        # the opaque pill interior remains strictly alpha=255 (never degraded by
        # PIL ImageDraw's direct-replace RGBA semantics).
        txt_layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(txt_layer)
        text_col = (244, 235, 214, 255) if is_dark else (68, 52, 38, 255)
        dot_col = (244, 216, 134, 255) if is_dark else (128, 92, 46, 255)
        cy = H * 0.50
        bullet_count = label.count("•")
        if bullet_count > 0 and label.rstrip("•").endswith((" ", ":")):
            prefix = label.rstrip("•").rstrip()
            prefix_w = float(draw.textlength(prefix, font=pil_font)) if hasattr(draw, "textlength") else float(
                draw.textbbox((0, 0), prefix, font=pil_font)[2]
            )
            dot_r = max(2.2, round(2.25 * sc * s, 2))
            dot_step = max(dot_r * 2.9, round(7.2 * sc * s, 2))
            gap_after_prefix = max(4.0, round(6.5 * sc * s, 2))
            dots_total_w = (bullet_count - 1) * dot_step + 2.0 * dot_r
            total_w = prefix_w + gap_after_prefix + dots_total_w
            start_x = max(6.0 * s, (W - total_w) / 2.0)
            _draw_tabular_text(draw, start_x, cy, prefix, pil_font, text_col, digit_cell_w=0.0, tabular=False)
            first_cx = start_x + prefix_w + gap_after_prefix + dot_r
            for i in range(bullet_count):
                dcx = first_cx + i * dot_step
                draw.ellipse(
                    (dcx - dot_r, cy - dot_r, dcx + dot_r, cy + dot_r),
                    fill=dot_col,
                )
        else:
            tw = float(draw.textlength(label, font=pil_font)) if hasattr(draw, "textlength") else float(
                draw.textbbox((0, 0), label, font=pil_font)[2]
            )
            tx = max(6.0 * s, (W - tw) / 2.0)
            _draw_tabular_text(draw, tx, cy, label, pil_font, text_col, digit_cell_w=0.0, tabular=False)
        canvas.alpha_composite(txt_layer, (0, 0))

    final_img = canvas.resize((width, height), Image.Resampling.LANCZOS)
    if transparent_outer:
        final_alpha = canvas.split()[3].resize((width, height), Image.Resampling.BOX)
        final_img.putalpha(final_alpha)
    return final_img



_FARM_TIMER_ICON_FALLBACK: dict[str, str] = {
    "fish": "fish",
    "shore_creatures": "shellfish",
    "insects": "insect",
}


def render_farm_timer_buttons_image(
    width: int,
    height: int,
    buttons: Sequence[FarmTimerButtonSpec],
    tokens: ThemeTokens,
    *,
    scale: float = 1.0,
    asset_root: str | Path | None = None,
    locale: str | None = None,
    transparent_outer: bool = False,
):
    """Render 2x-supersampled compact stopwatch buttons in Petit Planet cozy style.

    Uses warm espresso/ivory/honey-gold chrome only (zero purple pixels). Active
    buttons receive a honey-gold rim and show elapsed + pace text; idle buttons
    show their localized fauna label.
    """
    if not pil_available() or width <= 0 or height <= 0:
        return None
    s = _SUPERSAMPLE
    W, H = width * s, height * s
    is_dark = parse_hex_color(tokens.surface)[0] < 128
    outer_bg = (0, 0, 0, 0) if transparent_outer else parse_hex_color(tokens.surface, 255)
    canvas = Image.new("RGBA", (W, H), outer_bg)
    draw = ImageDraw.Draw(canvas)

    def _safe_hex(value: str | None, fallback: str) -> str:
        if not value or is_purple_hex(value):
            return fallback
        return value

    border_hex = _safe_hex(tokens.border, "#725f4e" if is_dark else "#d5c3a8")
    pill_border_hex = _safe_hex(tokens.pill_border, "#635141" if is_dark else "#c9b596")
    active_hex = _safe_hex(tokens.accent, "#f4ce6a" if is_dark else "#c9962a")
    highlight_hex = _safe_hex(tokens.highlight, "#f6d469" if is_dark else "#e4b84c")
    chip_hex = _safe_hex(
        tokens.chip_tint_fauna,
        _safe_hex(tokens.surface_alt, "#4a3c30" if is_dark else "#f7efe0"),
    )

    def _digit_width(font) -> float:
        try:
            if hasattr(draw, "textlength"):
                return max(float(draw.textlength(d, font=font)) for d in "0123456789")
            return max(float(draw.textbbox((0, 0), d, font=font, stroke_width=0)[2]) for d in "0123456789")
        except Exception:
            return float(font.size) if hasattr(font, "size") else 8.0

    time_fonts: dict[int, object] = {}
    pace_fonts: dict[int, object] = {}
    label_fonts: dict[int, object] = {}

    for button in buttons:
        x1 = max(1, round(button.left * s))
        y1 = max(1, round(button.top * s))
        x2 = min(W - 2, round((button.left + button.width) * s) - 1)
        y2 = min(H - 2, round((button.top + button.height) * s) - 1)
        pw, ph = x2 - x1 + 1, y2 - y1 + 1
        if pw <= 2 or ph <= 2:
            continue
        pr = max(2, ph // 2)
        body_a = (206 if is_dark else 222) if transparent_outer else 255
        base_rgba = parse_hex_color(chip_hex, body_a)
        top_rgba = blend_rgba(parse_hex_color(tokens.surface_top, body_a), base_rgba, 0.55 if is_dark else 0.30)
        bot_rgba = blend_rgba(parse_hex_color(tokens.surface, body_a), base_rgba, 0.70 if is_dark else 0.44)
        pill = _rounded_vertical_gradient(pw, ph, pr, top_rgba, bot_rgba)
        canvas.alpha_composite(pill, (x1, y1))
        if button.active:
            draw.rounded_rectangle(
                (x1, y1, x2, y2),
                radius=pr,
                outline=parse_hex_color(active_hex, 255),
                width=max(2, round(1.6 * scale * s)),
            )
            inset = max(2, round(1.6 * scale * s))
            if pw > inset * 2 + 4 and ph > inset * 2 + 4:
                draw.rounded_rectangle(
                    (x1 + inset, y1 + inset, x2 - inset, y2 - inset),
                    radius=max(1, pr - inset),
                    outline=parse_hex_color(highlight_hex, 150),
                    width=max(1, round(0.8 * scale * s)),
                )
        else:
            draw.rounded_rectangle(
                (x1, y1, x2, y2),
                radius=pr,
                outline=parse_hex_color(pill_border_hex, 140 if is_dark else 175),
                width=max(1, round(0.8 * scale * s)),
            )

        cy = (button.top + button.height / 2.0) * s
        icon_px = max(8, int(button.icon_px or round(12.0 * scale)))
        clock_px = max(10, round(icon_px * 1.15))
        if button.clock_cx > 0:
            clock_cx = button.left + button.clock_cx
        else:
            clock_cx = button.left + button.height * 0.32
        if button.icon_cx > 0:
            icon_cx = button.left + button.icon_cx
        else:
            icon_cx = clock_cx + clock_px * 0.9
        if button.text_x > 0:
            text_x = button.left + button.text_x
        else:
            text_x = icon_cx + icon_px * 0.85
        if button.pace_x > 0:
            pace_x = button.left + button.pace_x
        else:
            pace_x = text_x + button.width * 0.42

        _draw_cozy_sprite(
            canvas, draw, "clock", clock_cx * s, cy, clock_px * s,
            is_dark=is_dark, asset_root=asset_root,
        )
        icon_key = button.icon_key or _FARM_TIMER_ICON_FALLBACK.get(button.category, button.category)
        _draw_cozy_sprite(
            canvas, draw, icon_key, icon_cx * s, cy, icon_px * s,
            is_dark=is_dark, asset_root=asset_root,
        )

        if button.active:
            elapsed_text = button.elapsed_text or "00:00"
            pace_text = button.pace_text or "—"
            time_px = max(8, int(button.time_px or round(12.0 * scale)))
            pace_px = max(8, int(button.pace_px or round(10.5 * scale)))
            if time_px not in time_fonts:
                time_fonts[time_px] = _load_pil_font(round(time_px * s), asset_root=asset_root, bold=False, locale=locale)
            if pace_px not in pace_fonts:
                pace_fonts[pace_px] = _load_pil_font(round(pace_px * s), asset_root=asset_root, bold=False, locale=locale)
            time_font = time_fonts[time_px]
            pace_font = pace_fonts[pace_px]
            time_col = (249, 219, 138, 255) if is_dark else (146, 96, 14, 255)
            pace_col = (235, 222, 192, 244) if is_dark else (112, 92, 68, 255)
            if time_font is not None:
                _draw_tabular_text(
                    draw, text_x * s, cy, elapsed_text, time_font, time_col,
                    digit_cell_w=_digit_width(time_font), tabular=True,
                )
            if pace_font is not None:
                _draw_tabular_text(
                    draw, pace_x * s, cy, pace_text, pace_font, pace_col,
                    digit_cell_w=_digit_width(pace_font), tabular=False,
                )
        elif button.label:
            label_px = max(8, int(button.label_px or round(11.0 * scale)))
            if label_px not in label_fonts:
                label_fonts[label_px] = _load_pil_font(round(label_px * s), asset_root=asset_root, bold=False, locale=locale)
            label_font = label_fonts[label_px]
            if label_font is not None:
                _draw_tabular_text(
                    draw, text_x * s, cy, button.label, label_font,
                    parse_hex_color(tokens.foreground, 255),
                    digit_cell_w=_digit_width(label_font), tabular=False,
                )

    final_img = canvas.resize((width, height), Image.Resampling.LANCZOS)
    if transparent_outer:
        final_alpha = canvas.split()[3].resize((width, height), Image.Resampling.BOX)
        final_img.putalpha(final_alpha)
    return final_img


def render_hud_dock_image(
    width: int,
    height: int,
    items: Sequence[HudDockItemSpec],
    tokens: ThemeTokens,
    *,
    scale: float = 1.0,
    asset_root: str | Path | None = None,
    locale: str | None = None,
    transparent_outer: bool = True,
):
    """Render 2x-supersampled vertical 2-circular-icon dock (Speed + Goal) and horizontal flyouts.

    Strictly native PIL per-pixel alpha in Petit Planet warm espresso, ivory cream,
    and honey-gold palette (zero purple chrome, zero Unicode symbols, zero WebView2).
    """
    if not pil_available() or width <= 0 or height <= 0:
        return None
    s = _SUPERSAMPLE
    W, H = width * s, height * s
    is_dark = parse_hex_color(tokens.surface)[0] < 128
    outer_bg = (0, 0, 0, 0) if transparent_outer else parse_hex_color(tokens.surface, 255)
    canvas = Image.new("RGBA", (W, H), outer_bg)
    draw = ImageDraw.Draw(canvas)

    def _safe_hex(value: str | None, fallback: str) -> str:
        if not value or is_purple_hex(value):
            return fallback
        return value

    border_hex = _safe_hex(tokens.border, "#725f4e" if is_dark else "#d5c3a8")
    pill_border_hex = _safe_hex(tokens.pill_border, "#635141" if is_dark else "#c9b596")
    active_hex = _safe_hex(tokens.accent, "#f4ce6a" if is_dark else "#c9962a")
    highlight_hex = _safe_hex(tokens.highlight, "#f6d469" if is_dark else "#e4b84c")
    chip_hex = _safe_hex(
        tokens.chip_tint_fauna,
        _safe_hex(tokens.surface_alt, "#4a3c30" if is_dark else "#f7efe0"),
    )
    jade_rgba = (79, 209, 148, 250) if is_dark else (43, 158, 103, 250)
    body_a = (208 if is_dark else 224) if transparent_outer else 255
    tray_a = (196 if is_dark else 214) if transparent_outer else 255

    def _digit_width(font) -> float:
        try:
            if hasattr(draw, "textlength"):
                return max(float(draw.textlength(d, font=font)) for d in "0123456789")
            return max(float(draw.textbbox((0, 0), d, font=font, stroke_width=0)[2]) for d in "0123456789")
        except Exception:
            return float(font.size) if hasattr(font, "size") else 8.0

    font_cache: dict[int, object] = {}

    for item in items:
        x1 = max(1, round(item.left * s))
        y1 = max(1, round(item.top * s))
        x2 = min(W - 2, round((item.left + item.width) * s) - 1)
        y2 = min(H - 2, round((item.top + item.height) * s) - 1)
        pw, ph = x2 - x1 + 1, y2 - y1 + 1
        if pw <= 2 or ph <= 2:
            continue

        if item.kind == "menu_tray":
            pr = max(2, min(ph // 2, pw // 2))
            top_rgba = parse_hex_color(tokens.surface_top, tray_a)
            bot_rgba = parse_hex_color(tokens.surface, tray_a)
            tray = _rounded_vertical_gradient(pw, ph, pr, top_rgba, bot_rgba)
            canvas.alpha_composite(tray, (x1, y1))
            rim = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
            rim_draw = ImageDraw.Draw(rim)
            bw = max(1, round(0.95 * scale * s))
            sheen = (255, 238, 196, 48) if is_dark else (255, 255, 255, 165)
            if pw > 2 * bw + 4 and ph > 2 * bw + 4:
                rim_draw.rounded_rectangle(
                    (bw, bw, pw - 1 - bw, ph - 1 - bw),
                    radius=max(1, pr - bw),
                    outline=sheen,
                    width=max(1, round(0.65 * scale * s)),
                )
            rim_draw.rounded_rectangle(
                (0, 0, pw - 1, ph - 1),
                radius=pr,
                outline=parse_hex_color(border_hex, 185 if is_dark else 205),
                width=bw,
            )
            canvas.alpha_composite(rim, (x1, y1))
            continue

        if item.kind == "circle_btn":
            # Circular glass button using warm espresso/ivory vertical gradient masked to ellipse
            grad = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
            gdraw = ImageDraw.Draw(grad)
            base_rgba = parse_hex_color(chip_hex, body_a)
            top_rgba = blend_rgba(parse_hex_color(tokens.surface_top, body_a), base_rgba, 0.45 if is_dark else 0.22)
            bot_rgba = blend_rgba(parse_hex_color(tokens.surface, body_a), base_rgba, 0.65 if is_dark else 0.36)
            span = max(1, ph - 1)
            for row_y in range(ph):
                gdraw.line((0, row_y, pw, row_y), fill=blend_rgba(top_rgba, bot_rgba, row_y / span))
            mask = Image.new("L", (pw, ph), 0)
            ImageDraw.Draw(mask).ellipse((0, 0, pw - 1, ph - 1), fill=255)
            disc = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
            disc.paste(grad, (0, 0), mask)
            canvas.alpha_composite(disc, (x1, y1))

            if item.completed:
                rim_col = jade_rgba
                rim_w = max(2, round(1.55 * scale * s))
            elif item.active or item.menu_open:
                rim_col = parse_hex_color(active_hex, 255)
                rim_w = max(2, round(1.55 * scale * s))
            else:
                rim_col = parse_hex_color(border_hex, 185 if is_dark else 205)
                rim_w = max(1, round(1.0 * scale * s))
            draw.ellipse((x1, y1, x2, y2), outline=rim_col, width=rim_w)
            inset = max(2, rim_w)
            if pw > inset * 2 + 4 and ph > inset * 2 + 4:
                sheen_col = (
                    parse_hex_color(highlight_hex, 145)
                    if (item.active or item.menu_open)
                    else ((255, 240, 200, 56) if is_dark else (255, 255, 255, 175))
                )
                draw.ellipse(
                    (x1 + inset, y1 + inset, x2 - inset, y2 - inset),
                    outline=sheen_col,
                    width=max(1, round(0.70 * scale * s)),
                )
            cx = (item.left + item.width / 2.0) * s
            cy = (item.top + item.height / 2.0) * s
            icon_px = max(10, int(item.icon_px or round(item.height * 0.58)))
            _draw_cozy_sprite(
                canvas, draw, item.icon_key or "stopwatch", cx, cy, icon_px * s,
                is_dark=is_dark, asset_root=asset_root,
            )
            continue

        if item.kind == "running_pill":
            pr = max(2, ph // 2)
            base_rgba = parse_hex_color(chip_hex, body_a)
            top_rgba = blend_rgba(parse_hex_color(tokens.surface_top, body_a), base_rgba, 0.50 if is_dark else 0.28)
            bot_rgba = blend_rgba(parse_hex_color(tokens.surface, body_a), base_rgba, 0.68 if is_dark else 0.42)
            pill = _rounded_vertical_gradient(pw, ph, pr, top_rgba, bot_rgba)
            canvas.alpha_composite(pill, (x1, y1))
            rim_w = max(2, round(1.55 * scale * s))
            draw.rounded_rectangle(
                (x1, y1, x2, y2),
                radius=pr,
                outline=parse_hex_color(active_hex, 255),
                width=rim_w,
            )
            inset = max(2, rim_w)
            if pw > inset * 2 + 4 and ph > inset * 2 + 4:
                draw.rounded_rectangle(
                    (x1 + inset, y1 + inset, x2 - inset, y2 - inset),
                    radius=max(1, pr - inset),
                    outline=parse_hex_color(highlight_hex, 130),
                    width=max(1, round(0.75 * scale * s)),
                )
            cy = (item.top + item.height / 2.0) * s
            icon_px = max(10, int(item.icon_px or round(item.height * 0.56)))
            clock_px = max(10, round(icon_px * 1.04))
            clock_cx = (item.left + item.clock_cx) if item.clock_cx > 0 else (item.left + item.height * 0.46)
            icon_cx = (item.left + item.icon_cx) if item.icon_cx > 0 else (clock_cx + icon_px * 1.15)
            text_x = (item.left + item.text_x) if item.text_x > 0 else (icon_cx + icon_px * 0.80)

            _draw_cozy_sprite(
                canvas, draw, item.icon_key or "stopwatch", clock_cx * s, cy, clock_px * s,
                is_dark=is_dark, asset_root=asset_root,
            )
            if item.divider_x > 0:
                div_x = round((item.left + item.divider_x) * s)
                div_pad = max(3, round(item.height * 0.22 * s))
                div_col = (244, 206, 106, 95) if is_dark else (184, 144, 72, 130)
                draw.line((div_x, y1 + div_pad, div_x, y2 - div_pad), fill=div_col, width=max(1, round(0.8 * scale * s)))
            if item.secondary_icon_key:
                _draw_cozy_sprite(
                    canvas, draw, item.secondary_icon_key, icon_cx * s, cy, icon_px * s,
                    is_dark=is_dark, asset_root=asset_root,
                )
            elapsed_text = item.text or "00:00"
            text_px = max(9, int(item.text_px or round(11.5 * scale)))
            if text_px not in font_cache:
                font_cache[text_px] = _load_pil_font(round(text_px * s), asset_root=asset_root, bold=False, locale=locale)
            tfont = font_cache[text_px]
            if tfont is not None:
                time_col = (249, 219, 138, 255) if is_dark else (146, 96, 14, 255)
                _draw_tabular_text(
                    draw, text_x * s, cy, elapsed_text, tfont, time_col,
                    digit_cell_w=_digit_width(tfont), tabular=True,
                )
            continue

        if item.kind == "menu_chip":
            pr = max(2, min(pw // 2, ph // 2))
            if item.active:
                active_tint = (234, 184, 72, 74 if is_dark else 92)
                base_rgba = blend_rgba(parse_hex_color(chip_hex, body_a), active_tint, 0.42 if is_dark else 0.50)
                draw.rounded_rectangle(
                    (x1, y1, x2, y2),
                    radius=pr,
                    fill=base_rgba,
                    outline=parse_hex_color(active_hex, 255),
                    width=max(2, round(1.35 * scale * s)),
                )
            else:
                idle_fill = parse_hex_color(chip_hex, 135 if is_dark else 165)
                draw.rounded_rectangle(
                    (x1, y1, x2, y2),
                    radius=pr,
                    fill=idle_fill,
                    outline=parse_hex_color(pill_border_hex, 110 if is_dark else 145),
                    width=max(1, round(0.75 * scale * s)),
                )
            cx = (item.left + item.width / 2.0) * s
            cy = (item.top + item.height / 2.0) * s
            icon_px = max(10, int(item.icon_px or round(min(item.width, item.height) * 0.72)))
            _draw_cozy_sprite(
                canvas, draw, item.icon_key, cx, cy, icon_px * s,
                is_dark=is_dark, asset_root=asset_root,
            )
            if item.active:
                # Tiny crisp honey-gold / jade active indicator pip at bottom-right of chip
                pip_r = max(2.2, round(2.6 * scale * s))
                pip_cx = x2 - pip_r - max(1, round(1.5 * scale * s))
                pip_cy = y2 - pip_r - max(1, round(1.5 * scale * s))
                pip_fill = jade_rgba if item.completed else parse_hex_color(active_hex, 255)
                pip_rim = (42, 32, 24, 240) if is_dark else (255, 250, 238, 245)
                draw.ellipse(
                    (pip_cx - pip_r, pip_cy - pip_r, pip_cx + pip_r, pip_cy + pip_r),
                    fill=pip_fill,
                    outline=pip_rim,
                    width=max(1, round(0.75 * scale * s)),
                )

    final_img = canvas.resize((width, height), Image.Resampling.LANCZOS)
    if transparent_outer:
        final_alpha = canvas.split()[3].resize((width, height), Image.Resampling.BOX)
        final_img.putalpha(final_alpha)
    return final_img


@dataclass(frozen=True, slots=True)
class ActivityChromeLayout:
    """Box coordinates for optional cozy sub-surfaces on the Activity Card."""

    icon_tile: tuple[int, int, int, int] | None = None
    meta_pills: tuple[tuple[int, int, int, int], ...] = ()
    category_pill: tuple[int, int, int, int] | None = None
    badge_pill: tuple[int, int, int, int] | None = None
    divider_y: int | None = None
    fallback_glyph_box: tuple[int, int, int, int] | None = None
    fallback_sprite_key: str | None = None


def _banner_ribbon_gradient(
    width: int,
    height: int,
    top_rgba: tuple[int, int, int, int],
    bottom_rgba: tuple[int, int, int, int],
    *,
    fade_start_x: int,
    ribbon_start_x: int | None = None,
    ribbon_top: int = 0,
    ribbon_bottom: int | None = None,
):
    """Build a borderless Petit Planet banner-ribbon RGBA surface.

    When ``ribbon_start_x`` is supplied (the circular icon medallion center
    ``icon_cx``), the colored translucent ribbon starts cleanly at ``x = icon_cx``
    and spans ``[ribbon_top, ribbon_bottom)`` vertically so there is **exact 0%
    alpha** behind and to the left of the circular icon head.  When omitted,
    falls back to a semicircular left cap for icon-free cards.  The right tail
    dissolves smoothly via a per-pixel cosine ease-out alpha ramp to exact 0%.
    """
    r_top = max(0, min(height - 1, int(ribbon_top)))
    r_bot = height if ribbon_bottom is None else max(r_top + 1, min(height, int(ribbon_bottom)))
    body_h = max(1, r_bot - r_top)

    grad = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    px = ImageDraw.Draw(grad)
    span = max(1, body_h - 1)
    for y in range(r_top, r_bot):
        color = blend_rgba(top_rgba, bottom_rgba, (y - r_top) / span)
        px.line((0, y, width, y), fill=color)

    shape_mask = Image.new("L", (width, height), 0)
    sm_draw = ImageDraw.Draw(shape_mask)
    if ribbon_start_x is not None:
        sx = max(0, min(width - 1, int(ribbon_start_x)))
        sm_draw.rectangle((sx, r_top, width - 1, r_bot - 1), fill=255)
        fs_floor = sx
    else:
        radius = max(2, min(body_h // 2, width // 2))
        sm_draw.ellipse((0, r_top, 2 * radius - 1, r_bot - 1), fill=255)
        if width > radius:
            sm_draw.rectangle((radius, r_top, width - 1, r_bot - 1), fill=255)
        fs_floor = radius

    # Smooth horizontal fade-out tail (gentle cosine ease-out reaching exact 0%
    # transparent right up to the right edge so there is zero abrupt cut).
    fs = max(fs_floor, min(width - 2, int(fade_start_x)))
    zero_end = max(fs + 1, width - max(2, min(4, (width - fs) // 16)))
    tail_span = max(1, zero_end - fs)
    horiz_row = bytearray(width)
    for x in range(width):
        if x <= fs:
            horiz_row[x] = 255
        elif x >= zero_end:
            horiz_row[x] = 0
        else:
            t = min(1.0, (x - fs) / tail_span)
            ease = 0.5 * (1.0 + math.cos(math.pi * t))
            horiz_row[x] = max(0, min(255, round(255.0 * (ease ** 1.45))))
    horiz_strip = Image.frombytes("L", (width, 1), bytes(horiz_row))
    horiz_mask = horiz_strip.resize((width, height), Image.Resampling.NEAREST)

    from PIL import ImageChops
    combined_mask = ImageChops.multiply(shape_mask, horiz_mask)
    # Combine with grad's own base alpha (e.g. translucent body fill)
    grad_alpha = ImageChops.multiply(grad.split()[3], combined_mask)
    grad.putalpha(grad_alpha)
    return grad, combined_mask


def render_activity_card_image(
    width: int,
    height: int,
    tokens: ThemeTokens,
    *,
    accent: str | None = None,
    badge_bg: str | None = None,
    scale: float = 1.0,
    chrome: ActivityChromeLayout | None = None,
    transparent_outer: bool = False,
    asset_root: str | Path | None = None,
    tier: str | None = None,
    fade_start_x: int | None = None,
    ribbon_inset: int = 0,
):
    """Render 2x-supersampled borderless Petit Planet banner-ribbon chrome as PIL RGBA.

    Matches the in-game reward banner silhouette: large crisp circular white
    icon head seamlessly joined to the colored translucent ribbon starting from
    ``x = icon_cx`` rightward (zero background behind/left of the circle),
    zero outer border stroke, unmistakable Trắng / Tím / Vàng ribbon fill, and
    smooth horizontal opacity fade-out tail.  Status Bar chrome remains
    completely separate and strictly zero-purple.
    """
    if not pil_available() or width <= 0 or height <= 0:
        return None
    s = _SUPERSAMPLE
    W, H = width * s, height * s
    is_dark = parse_hex_color(tokens.surface)[0] < 128
    tier_style = resolve_activity_tier_style(tier, is_dark=is_dark)
    top_col = parse_hex_color(tier_style.surface_top if tier_style else tokens.surface_top, 255)
    bot_col = parse_hex_color(tier_style.surface_bottom if tier_style else tokens.surface, 255)

    outer_bg = (0, 0, 0, 0) if transparent_outer else bot_col
    canvas = Image.new("RGBA", (W, H), outer_bg)

    if fade_start_x is not None:
        fs_2x = max(H // 2, min(W - 1, int(round(fade_start_x * s))))
    else:
        tail_w = min(W // 3, round(46 * scale * s))
        fs_2x = max(H // 2, W - tail_w)

    tile = (chrome.icon_tile or chrome.fallback_glyph_box) if chrome is not None else None
    if transparent_outer:
        ribbon_sx = round(((tile[0] + tile[2]) / 2.0) * s) if tile is not None else None
        ri_2x = max(0, min(H // 4, int(round(ribbon_inset * s))))
        ribbon_img, _ = _banner_ribbon_gradient(
            W, H, top_col, bot_col,
            fade_start_x=fs_2x,
            ribbon_start_x=ribbon_sx,
            ribbon_top=ri_2x,
            ribbon_bottom=H - ri_2x,
        )
        canvas.alpha_composite(ribbon_img)
    else:
        radius_1x = max(2, min(height // 2, width // 2))
        card_img = _rounded_vertical_gradient(W, H, radius_1x * s, top_col, bot_col)
        canvas.alpha_composite(card_img)

    draw = ImageDraw.Draw(canvas)

    if chrome is not None:
        # Pure borderless circular warm-white/ivory icon disc seamlessly joined to ribbon
        if tile is not None:
            tx1, ty1, tx2, ty2 = (v * s for v in tile)
            tw, th = tx2 - tx1, ty2 - ty1
            if tw > 8 and th > 8:
                diam = min(tw, th)
                cx, cy = (tx1 + tx2) / 2, (ty1 + ty2) / 2
                ex1, ey1 = round(cx - diam / 2), round(cy - diam / 2)
                ex2, ey2 = ex1 + diam - 1, ey1 + diam - 1
                cream_rgba = (255, 254, 250, 255)
                draw.ellipse((ex1, ey1, ex2, ey2), fill=cream_rgba)
                if chrome.fallback_glyph_box is not None and chrome.icon_tile is None:
                    if chrome.fallback_sprite_key:
                        _draw_cozy_sprite(
                            canvas, draw, chrome.fallback_sprite_key,
                            cx, cy, diam * 0.80,
                            is_dark=is_dark, asset_root=asset_root,
                        )
                    else:
                        _draw_sparkle(draw, cx, cy, diam * 0.25, parse_hex_color(tokens.icon_tile_border, 220))

        # Plump full-capsule quality pill (retained for optional non-fauna callers only)
        if chrome.badge_pill is not None:
            bx1, by1, bx2, by2 = (v * s for v in chrome.badge_pill)
            bw, bh = bx2 - bx1, by2 - by1
            if bw > 6 and bh > 6:
                br = min(bh // 2, bw // 2)
                pill_tint = parse_hex_color(badge_bg or tokens.highlight, 255)
                if is_dark:
                    bg_rgba = blend_rgba(parse_hex_color(tokens.surface_alt, 255), pill_tint, 0.28)
                    out_rgba = (pill_tint[0], pill_tint[1], pill_tint[2], 185)
                else:
                    bg_rgba = blend_rgba((255, 252, 242, 255), pill_tint, 0.34)
                    out_rgba = blend_rgba(pill_tint, parse_hex_color(tokens.foreground, 255), 0.20)
                    out_rgba = (out_rgba[0], out_rgba[1], out_rgba[2], 190)
                draw.rounded_rectangle(
                    (bx1, by1, bx2 - 1, by2 - 1),
                    radius=br,
                    fill=bg_rgba,
                    outline=out_rgba,
                    width=max(1, round(0.9 * s)),
                )

        # Optional subtle category pill
        if chrome.category_pill is not None:
            cx1, cy1, cx2, cy2 = (v * s for v in chrome.category_pill)
            cw, ch = cx2 - cx1, cy2 - cy1
            if cw > 6 and ch > 6:
                cr = min(ch // 2, cw // 2)
                draw.rounded_rectangle(
                    (cx1, cy1, cx2 - 1, cy2 - 1),
                    radius=cr,
                    fill=parse_hex_color(tokens.surface_alt, 180 if is_dark else 220),
                    outline=parse_hex_color(tokens.pill_border, 110 if is_dark else 155),
                    width=max(1, round(0.8 * s)),
                )

        # Whisper-thin warm hairline divider
        if chrome.divider_y is not None:
            dy = chrome.divider_y * s
            draw.line(
                (round(14 * scale * s), dy, W - round(14 * scale * s), dy),
                fill=parse_hex_color(tokens.pill_border, 95 if is_dark else 150),
                width=max(1, round(0.8 * s)),
            )

        # Optional minimal metadata pills (only when explicitly supplied)
        for px1, py1, px2, py2 in chrome.meta_pills:
            x1, y1, x2, y2 = px1 * s, py1 * s, px2 * s, py2 * s
            pw, ph = x2 - x1, y2 - y1
            if pw > 8 and ph > 6:
                pr = min(ph // 2, pw // 2)
                fill_rgba = parse_hex_color(tokens.surface_alt, 170 if is_dark else 205)
                draw.rounded_rectangle(
                    (x1, y1, x2 - 1, y2 - 1),
                    radius=pr,
                    fill=fill_rgba,
                )

    # Subtle floating Starsea glints near the ribbon fade shoulder (Purple: 1, Gold: 2)
    if tier_style is not None and tier_style.sparkle_primary and width >= round(100 * scale) and height >= round(32 * scale):
        sp_x = min(W - round(22 * scale * s), fs_2x + round(4 * scale * s))
        _draw_sparkle(
            draw,
            sp_x,
            round(11.0 * scale * s),
            3.3 * scale * s,
            parse_hex_color(tier_style.sparkle_primary, 220 if is_dark else 205),
        )
        if tier_style.sparkle_secondary:
            _draw_sparkle(
                draw,
                sp_x + round(9.0 * scale * s),
                round(17.5 * scale * s),
                2.0 * scale * s,
                parse_hex_color(tier_style.sparkle_secondary, 185 if is_dark else 175),
            )

    return canvas.resize((width, height), Image.Resampling.LANCZOS)


_PIL_FONT_PATH_CACHE: dict[tuple[str, str, str], tuple[str, int] | None] = {}
_PIL_FONT_FALLBACK_MAP: dict[int, Any] = {}
_PIL_FONT_NOTDEF_CACHE: dict[int, tuple[tuple[int, int], bytes]] = {}
_PIL_FONT_GLYPH_CACHE: dict[tuple[int, str], bool] = {}


def pil_font_has_glyph(font: Any, ch: str) -> bool:
    """Return True iff ``font`` contains a real (non-.notdef) glyph for ``ch``."""
    if font is None or not ch or ch.isspace():
        return True
    fid = id(font)
    key = (fid, ch)
    cached = _PIL_FONT_GLYPH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        notdef = _PIL_FONT_NOTDEF_CACHE.get(fid)
        if notdef is None:
            nd_mask = font.getmask("\uffff")
            notdef = (nd_mask.size, bytes(nd_mask))
            if len(_PIL_FONT_NOTDEF_CACHE) >= 128:
                _PIL_FONT_NOTDEF_CACHE.clear()
            _PIL_FONT_NOTDEF_CACHE[fid] = notdef
        mask = font.getmask(ch)
        has = not (mask.size == notdef[0] and bytes(mask) == notdef[1])
    except Exception:
        has = True
    if len(_PIL_FONT_GLYPH_CACHE) >= 4096:
        _PIL_FONT_GLYPH_CACHE.clear()
    _PIL_FONT_GLYPH_CACHE[key] = has
    return has


def _split_font_runs(text: str, font: Any) -> list[tuple[str, Any]]:
    """Split ``text`` into contiguous runs using bundled Latin fallback for missing glyphs."""
    if not text:
        return []
    fb = _PIL_FONT_FALLBACK_MAP.get(id(font))
    if fb is None or fb is font:
        return [(text, font)]
    runs: list[tuple[str, Any]] = []
    cur_buf: list[str] = []
    cur_font: Any = None
    for ch in text:
        if ch.isspace():
            chosen = cur_font if cur_font is not None else font
        else:
            chosen = font if pil_font_has_glyph(font, ch) else fb
        if cur_font is None:
            cur_font = chosen
            cur_buf.append(ch)
        elif chosen is cur_font:
            cur_buf.append(ch)
        else:
            runs.append(("".join(cur_buf), cur_font))
            cur_font = chosen
            cur_buf = [ch]
    if cur_buf and cur_font is not None:
        runs.append(("".join(cur_buf), cur_font))
    return runs


def pil_textlength(draw: Any, text: str, font: Any) -> float:
    """Measure exact advance width with automatic bundled Latin glyph fallback."""
    if not text:
        return 0.0
    total = 0.0
    for seg, fnt in _split_font_runs(text, font):
        if hasattr(draw, "textlength"):
            total += max(0.0, float(draw.textlength(seg, font=fnt)))
        else:
            bb = draw.textbbox((0, 0), seg, font=fnt, stroke_width=0)
            total += max(0.0, float(bb[2] - bb[0]))
    return total


def pil_textbbox(draw: Any, text: str, font: Any, *, stroke_width: int = 0) -> tuple[int, int, int, int]:
    """Compute composite bounding box across primary + fallback font runs."""
    if not text:
        return (0, 0, 0, 0)
    runs = _split_font_runs(text, font)
    if len(runs) == 1:
        bb = draw.textbbox((0, 0), runs[0][0], font=runs[0][1], stroke_width=stroke_width)
        return (int(bb[0]), int(bb[1]), int(bb[2]), int(bb[3]))
    cursor = 0.0
    min_x = 10**9
    min_y = 10**9
    max_x = -10**9
    max_y = -10**9
    for seg, fnt in runs:
        bb = draw.textbbox((0, 0), seg, font=fnt, stroke_width=stroke_width)
        min_x = min(min_x, round(cursor) + int(bb[0]))
        min_y = min(min_y, int(bb[1]))
        max_x = max(max_x, round(cursor) + int(bb[2]))
        max_y = max(max_y, int(bb[3]))
        if hasattr(draw, "textlength"):
            cursor += max(0.0, float(draw.textlength(seg, font=fnt)))
        else:
            cursor += max(0.0, float(bb[2] - bb[0]))
    if min_x > max_x:
        return (0, 0, 0, 0)
    return (int(min_x), int(min_y), int(max_x), int(max_y))


def pil_draw_text(
    draw: Any,
    xy: tuple[float, float],
    text: str,
    font: Any,
    *,
    fill: Any,
    anchor: str | None = None,
    stroke_width: int = 0,
) -> float:
    """Draw ``text`` with automatic bundled Latin glyph fallback, returning advance width."""
    if not text:
        return 0.0
    x0, y0 = float(xy[0]), float(xy[1])
    runs = _split_font_runs(text, font)
    if len(runs) == 1:
        seg, fnt = runs[0]
        kw: dict[str, Any] = {"font": fnt, "fill": fill, "stroke_width": stroke_width}
        if anchor is not None:
            kw["anchor"] = anchor
        draw.text((round(x0), round(y0)), seg, **kw)
        if hasattr(draw, "textlength"):
            return max(0.0, float(draw.textlength(seg, font=fnt)))
        bb = draw.textbbox((0, 0), seg, font=fnt, stroke_width=stroke_width)
        return max(0.0, float(bb[2] - bb[0]))
    cursor = x0
    prim_asc = 0
    try:
        prim_asc = int(font.getmetrics()[0])
    except Exception:
        prim_asc = 0
    for seg, fnt in runs:
        seg_y = y0
        if anchor is None and fnt is not font and prim_asc > 0:
            try:
                fnt_asc = int(fnt.getmetrics()[0])
                seg_y = y0 + (prim_asc - fnt_asc)
            except Exception:
                seg_y = y0
        kw = {"font": fnt, "fill": fill, "stroke_width": stroke_width}
        if anchor is not None:
            kw["anchor"] = anchor
        draw.text((round(cursor), round(seg_y)), seg, **kw)
        if hasattr(draw, "textlength"):
            cursor += max(0.0, float(draw.textlength(seg, font=fnt)))
        else:
            bb = draw.textbbox((0, 0), seg, font=fnt, stroke_width=stroke_width)
            cursor += max(0.0, float(bb[2] - bb[0]))
    return max(0.0, cursor - x0)


def _load_pil_font(
    size_px: int,
    *,
    asset_root: str | Path | None = None,
    bold: bool = False,
    locale: str | None = None,
    data_dir: str | Path | None = None,
):
    """Load ONLY a verified bundled SIL OFL TrueType/OpenType font for PIL rendering.

    Never reads fonts from the user's game folder or ``C:\\Windows\\Fonts``.
    For script-subset fonts lacking ASCII digits/Latin (e.g. ``NotoSansThai-Regular.ttf``),
    automatically attaches the always-bundled ``BeVietnamPro-Regular.ttf`` fallback so
    clocks, counters, percentages, and Latin codes render with zero tofu boxes.
    """
    del bold  # All overlay typography uses crisp regular-weight bundled fonts.
    if not pil_available() or ImageFont is None:
        return None
    px = max(8, int(round(size_px)))
    path_key = (
        str(asset_root) if asset_root is not None else "",
        str(locale or ""),
        str(data_dir) if data_dir is not None else "",
    )
    resolved_entry = _PIL_FONT_PATH_CACHE.get(path_key, False)
    if resolved_entry is False:
        font_path = resolve_font_asset(asset_root, locale=locale, data_dir=data_dir)
        if font_path is not None and font_path.is_file():
            resolved_entry = (str(font_path.resolve()), resolve_font_face_index(font_path, locale=locale))
        else:
            resolved_entry = None
        if len(_PIL_FONT_PATH_CACHE) >= 64:
            _PIL_FONT_PATH_CACHE.clear()
        _PIL_FONT_PATH_CACHE[path_key] = resolved_entry
    if resolved_entry is not None:
        cand, face_index = resolved_entry
        key = (cand, face_index, px)
        cached = _PIL_FONT_CACHE.get(key)
        if cached is not None:
            return cached
        try:
            loaded = ImageFont.truetype(cand, px, index=face_index)
            if len(_PIL_FONT_CACHE) >= 96:
                _PIL_FONT_CACHE.clear()
            _PIL_FONT_CACHE[key] = loaded
            # Attach always-bundled Latin fallback if this font lacks ASCII digits/letters (e.g. Thai subset).
            if (not pil_font_has_glyph(loaded, "0")) or (not pil_font_has_glyph(loaded, "A")):
                fb_path = resolve_font_asset(asset_root, asset_key="font_be_vietnam_pro", data_dir=data_dir)
                if fb_path is not None and fb_path.is_file() and str(fb_path.resolve()) != cand:
                    fb_key = (str(fb_path.resolve()), 0, px)
                    fb_font = _PIL_FONT_CACHE.get(fb_key)
                    if fb_font is None:
                        fb_font = ImageFont.truetype(str(fb_path.resolve()), px, index=0)
                        _PIL_FONT_CACHE[fb_key] = fb_font
                    _PIL_FONT_FALLBACK_MAP[id(loaded)] = fb_font
            return loaded
        except Exception:
            _LOG.debug("bundled font load failed for %s (index=%d)", cand, face_index, exc_info=True)
    try:
        return ImageFont.load_default(size=px)
    except TypeError:
        return ImageFont.load_default()


def measure_status_text_width(
    text: str,
    size_px: int,
    *,
    asset_root: str | Path | None = None,
    tabular: bool = True,
    locale: str | None = None,
) -> int | None:
    """Measure exact 2x-supersampled tabular PIL advance matching ``_draw_tabular_text``.

    Guarantees 0px layout/render drift and 0px horizontal jitter on ticking
    clocks, stamina numbers, coins, and fauna/gather counters.
    """
    if not pil_available() or Image is None or ImageDraw is None:
        return None
    if not text:
        return 0
    s = _SUPERSAMPLE
    font = _load_pil_font(round(size_px * s), asset_root=asset_root, bold=False, locale=locale)
    if font is None:
        return None
    try:
        dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        if tabular and _CLOCK_TEXT_RE.match(text):
            digit_cell_w = max(pil_textlength(dummy, d, font) for d in "0123456789")
            parts = text.split(":")
            colon_adv = pil_textlength(dummy, ":", font)
            cursor = sum(len(group) * digit_cell_w for group in parts) + colon_adv * max(0, len(parts) - 1)
            return max(0, math.ceil(cursor / s))
        adv = pil_textlength(dummy, text, font)
        return max(0, math.ceil(adv / s))
    except Exception:
        return None


def measure_activity_text_width(
    text: str,
    size_px: int,
    *,
    asset_root: str | Path | None = None,
    bold: bool = False,
    scale: float = 1.0,
    locale: str | None = None,
) -> int | None:
    """Measure exact 2x-supersampled regular-weight PIL text width in logical pixels.

    Activity Overlay text strictly uses regular-weight bundled SIL OFL fonts with
    ``stroke_width=0`` (no faux-bold bloat).
    """
    if not pil_available() or Image is None or ImageDraw is None:
        return None
    if not text:
        return 0
    s = _SUPERSAMPLE
    font = _load_pil_font(round(size_px * s), asset_root=asset_root, bold=False, locale=locale)
    if font is None:
        return None
    try:
        dummy = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        bbox = pil_textbbox(dummy, text, font, stroke_width=0)
        return max(0, math.ceil((bbox[2] - min(0, bbox[0])) / s))
    except Exception:
        return None


def premultiply_rgba_to_bgra(image) -> bytes:
    """Convert a PIL RGBA image into Win32 premultiplied 32-bit BGRA bytes.

    Uses Pillow's native C premultiplied fast path (``RGBa`` -> ``BGRa`` raw
    encoder) for zero NumPy temporary allocations and exact ``AC_SRC_ALPHA``
    premultiplication: every pixel with ``alpha == 0`` produces exact
    ``(0, 0, 0, 0)`` BGRA bytes so ``UpdateLayeredWindow(ULW_ALPHA)`` has zero
    corner halo, zero dark bleed, and silky-smooth anti-aliased edges.
    """
    if image is None:
        return b""
    rgba = image.convert("RGBA") if image.mode != "RGBA" else image
    try:
        return rgba.convert("RGBa").tobytes("raw", "BGRa")
    except Exception:
        pass
    try:
        import numpy as np

        arr = np.asarray(rgba, dtype=np.uint8)
        a = arr[:, :, 3:4].astype(np.uint16)
        r_pre = ((arr[:, :, 0:1].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
        g_pre = ((arr[:, :, 1:2].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
        b_pre = ((arr[:, :, 2:3].astype(np.uint16) * a + 127) // 255).astype(np.uint8)
        bgra = np.concatenate((b_pre, g_pre, r_pre, arr[:, :, 3:4]), axis=2)
        return np.ascontiguousarray(bgra).tobytes()
    except Exception:
        raw = rgba.tobytes()
        out = bytearray(len(raw))
        for i in range(0, len(raw), 4):
            a = raw[i + 3]
            if a == 0:
                continue
            if a == 255:
                out[i] = raw[i + 2]
                out[i + 1] = raw[i + 1]
                out[i + 2] = raw[i]
                out[i + 3] = 255
            else:
                out[i] = (raw[i + 2] * a + 127) // 255
                out[i + 1] = (raw[i + 1] * a + 127) // 255
                out[i + 2] = (raw[i] * a + 127) // 255
                out[i + 3] = a
        return bytes(out)


class Win32LayeredSurface:
    """Reusable 32-bit premultiplied BGRA ``UpdateLayeredWindow`` surface cache.

    Keeps one GDI memory DC + top-down 32-bit DIB section alive while the
    card content is unchanged so 60 Hz slide/fade animations only call
    ``UpdateLayeredWindow`` with updated ``(x, y)`` and ``SourceConstantAlpha``
    — zero PIL redraws, zero DIB reallocations, and 0% GPU.
    """

    def __init__(self) -> None:
        self._hdc_mem = None
        self._hbmp = None
        self._old_obj = None
        self._bits_ptr = None
        self._size: tuple[int, int] = (0, 0)
        self._content_key: object = None
        self._rgn_cleared_hwnd: int | None = None
        self.last_error: int = 0
        self.upload_count: int = 0
        self.transform_count: int = 0

    @property
    def ready(self) -> bool:
        return bool(self._hdc_mem and self._hbmp and self._size[0] > 0 and self._size[1] > 0)

    @property
    def size(self) -> tuple[int, int]:
        return self._size

    def invalidate(self) -> None:
        """Invalidate the cached content key so the next ``commit()`` forces a fresh DIB pixel upload."""
        self._content_key = None

    def _release_bitmap(self, gdi32) -> None:
        if self._hdc_mem and self._old_obj:
            try:
                gdi32.SelectObject(self._hdc_mem, self._old_obj)
            except Exception:
                pass
            self._old_obj = None
        if self._hbmp:
            try:
                gdi32.DeleteObject(self._hbmp)
            except Exception:
                pass
            self._hbmp = None
        self._bits_ptr = None
        self._size = (0, 0)
        self._content_key = None

    def close(self) -> None:
        if sys.platform != "win32":
            self._size = (0, 0)
            self._content_key = None
            return
        try:
            gdi32 = _private_win32_dll("gdi32")
            gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
            gdi32.SelectObject.restype = wintypes.HGDIOBJ
            gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
            gdi32.DeleteObject.restype = wintypes.BOOL
            gdi32.DeleteDC.argtypes = (wintypes.HDC,)
            gdi32.DeleteDC.restype = wintypes.BOOL
            self._release_bitmap(gdi32)
            if self._hdc_mem:
                gdi32.DeleteDC(self._hdc_mem)
                self._hdc_mem = None
        except Exception:
            self._hdc_mem = self._hbmp = self._old_obj = self._bits_ptr = None
            self._size = (0, 0)
            self._content_key = None
        self._rgn_cleared_hwnd = None

    def _configure_win32(self, user32, gdi32) -> None:
        user32.GetDC.argtypes = (wintypes.HWND,)
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
        user32.ReleaseDC.restype = ctypes.c_int
        user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongW.restype = wintypes.LONG
        user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
        user32.SetWindowLongW.restype = wintypes.LONG
        user32.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, *([ctypes.c_int] * 4), wintypes.UINT)
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HRGN, wintypes.BOOL)
        user32.SetWindowRgn.restype = ctypes.c_int
        user32.UpdateLayeredWindow.argtypes = (
            wintypes.HWND,
            wintypes.HDC,
            ctypes.POINTER(_POINT),
            ctypes.POINTER(_SIZE),
            wintypes.HDC,
            ctypes.POINTER(_POINT),
            wintypes.COLORREF,
            ctypes.POINTER(_BLENDFUNCTION),
            wintypes.DWORD,
        )
        user32.UpdateLayeredWindow.restype = wintypes.BOOL
        gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateDIBSection.argtypes = (
            wintypes.HDC,
            ctypes.POINTER(_BITMAPINFO),
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
            wintypes.HANDLE,
            wintypes.DWORD,
        )
        gdi32.CreateDIBSection.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = (wintypes.HDC,)
        gdi32.DeleteDC.restype = wintypes.BOOL

    def commit(
        self,
        hwnd: int | None,
        image,
        x: int,
        y: int,
        *,
        alpha: float = 1.0,
        content_key: object = None,
    ) -> bool:
        """Upload premultiplied BGRA pixels (if changed) and blit via ``UpdateLayeredWindow``."""
        if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0 or image is None:
            return False
        w, h = image.size
        if w <= 0 or h <= 0:
            return False
        try:
            user32 = _private_win32_dll("user32")
            gdi32 = _private_win32_dll("gdi32")
            self._configure_win32(user32, gdi32)
            hdc_screen = user32.GetDC(None)
            if not hdc_screen:
                return False
            try:
                if not self._hdc_mem:
                    self._hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
                    if not self._hdc_mem:
                        return False
                need_upload = (
                    not self._hbmp
                    or self._size != (w, h)
                    or content_key is None
                    or content_key != self._content_key
                )
                if need_upload:
                    bgra = premultiply_rgba_to_bgra(image)
                    if len(bgra) != w * h * 4:
                        return False
                    if self._size != (w, h) or not self._hbmp or not self._bits_ptr:
                        self._release_bitmap(gdi32)
                        bmi = _BITMAPINFO()
                        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                        bmi.bmiHeader.biWidth = w
                        bmi.bmiHeader.biHeight = -h  # top-down DIB
                        bmi.bmiHeader.biPlanes = 1
                        bmi.bmiHeader.biBitCount = 32
                        bmi.bmiHeader.biCompression = _BI_RGB
                        bits_ptr = ctypes.c_void_p()
                        hbmp = gdi32.CreateDIBSection(
                            hdc_screen, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0
                        )
                        if not hbmp or not bits_ptr.value:
                            if hbmp:
                                gdi32.DeleteObject(hbmp)
                            return False
                        self._hbmp = hbmp
                        self._bits_ptr = bits_ptr
                        self._old_obj = gdi32.SelectObject(self._hdc_mem, self._hbmp)
                        self._size = (w, h)
                    ctypes.memmove(self._bits_ptr.value, bgra, len(bgra))
                    self._content_key = content_key
                    self.upload_count += 1

                if self._rgn_cleared_hwnd != hwnd:
                    user32.SetWindowRgn(wintypes.HWND(hwnd), None, False)
                    self._rgn_cleared_hwnd = hwnd

                pt_dst = _POINT(int(x), int(y))
                sz = _SIZE(int(w), int(h))
                pt_src = _POINT(0, 0)
                byte_alpha = max(0, min(255, round(255.0 * float(alpha))))
                blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, byte_alpha, _AC_SRC_ALPHA)
                ctypes.set_last_error(0)
                ok = bool(
                    user32.UpdateLayeredWindow(
                        wintypes.HWND(hwnd),
                        hdc_screen,
                        ctypes.byref(pt_dst),
                        ctypes.byref(sz),
                        self._hdc_mem,
                        ctypes.byref(pt_src),
                        0,
                        ctypes.byref(blend),
                        _ULW_ALPHA,
                    )
                )
                err = 0 if ok else int(ctypes.get_last_error())
                if not ok and err == 87:
                    # Recover if SetLayeredWindowAttributes previously switched this HWND
                    # into LWA mode: toggle WS_EX_LAYERED off/on cleanly and retry once.
                    ex = int(user32.GetWindowLongW(wintypes.HWND(hwnd), -20))
                    user32.SetWindowLongW(wintypes.HWND(hwnd), -20, ex & ~0x00080000)
                    user32.SetWindowLongW(wintypes.HWND(hwnd), -20, ex | 0x00080000)
                    ctypes.set_last_error(0)
                    ok = bool(
                        user32.UpdateLayeredWindow(
                            wintypes.HWND(hwnd),
                            hdc_screen,
                            ctypes.byref(pt_dst),
                            ctypes.byref(sz),
                            self._hdc_mem,
                            ctypes.byref(pt_src),
                            0,
                            ctypes.byref(blend),
                            _ULW_ALPHA,
                        )
                    )
                    err = 0 if ok else int(ctypes.get_last_error())
                self.last_error = err
                if not ok:
                    _LOG.warning(
                        "UpdateLayeredWindow commit failed hwnd=0x%X rect=(%d,%d,%dx%d) alpha=%d err=%d",
                        hwnd, int(x), int(y), int(w), int(h), byte_alpha, err,
                    )
                return ok
            finally:
                user32.ReleaseDC(None, hdc_screen)
        except Exception:
            _LOG.warning("UpdateLayeredWindow commit exception", exc_info=True)
            return False

    def update_transform(self, hwnd: int | None, x: int, y: int, *, alpha: float = 1.0) -> bool:
        """Update position and master alpha of the cached DIB surface with zero redraws."""
        if sys.platform != "win32" or not isinstance(hwnd, int) or hwnd <= 0 or not self.ready:
            return False
        try:
            user32 = _private_win32_dll("user32")
            gdi32 = _private_win32_dll("gdi32")
            self._configure_win32(user32, gdi32)
            hdc_screen = user32.GetDC(None)
            if not hdc_screen:
                return False
            try:
                w, h = self._size
                pt_dst = _POINT(int(x), int(y))
                sz = _SIZE(int(w), int(h))
                pt_src = _POINT(0, 0)
                byte_alpha = max(0, min(255, round(255.0 * float(alpha))))
                blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, byte_alpha, _AC_SRC_ALPHA)
                ctypes.set_last_error(0)
                ok = bool(
                    user32.UpdateLayeredWindow(
                        wintypes.HWND(hwnd),
                        hdc_screen,
                        ctypes.byref(pt_dst),
                        ctypes.byref(sz),
                        self._hdc_mem,
                        ctypes.byref(pt_src),
                        0,
                        ctypes.byref(blend),
                        _ULW_ALPHA,
                    )
                )
                self.last_error = 0 if ok else int(ctypes.get_last_error())
                if ok:
                    self.transform_count += 1
                if not ok:
                    _LOG.warning(
                        "UpdateLayeredWindow transform failed hwnd=0x%X pos=(%d,%d) alpha=%d err=%d",
                        hwnd, int(x), int(y), byte_alpha, self.last_error,
                    )
                return ok
            finally:
                user32.ReleaseDC(None, hdc_screen)
        except Exception:
            _LOG.warning("UpdateLayeredWindow transform exception", exc_info=True)
            return False


def compute_activity_text_baselines(
    *,
    title_ascent: int,
    title_descent: int,
    detail_ascent: int,
    detail_descent: int,
    meta_count: int,
    medallion_cy: float,
    body_top_y: int,
    body_bot_y: int,
    line_gap: int,
    meta_gap: int,
    min_v_pad: int,
) -> tuple[int, tuple[int, ...]]:
    """Compute invariant font-metric text baselines for 1-, 2-, or 3-line Activity cards.

    Strictly independent of glyph ink bounding boxes so species names with or without
    descenders (``g/y/p``) or stacked Vietnamese diacritics (*Cá Rô Phi*, *Rệp Len Tuyết*,
    *Còng Trắng*, *Cá Quế Đốm Đỏ*) share identical baseline positions and line spacing.
    """
    n_meta = max(0, int(meta_count))
    title_cap_h = max(1, round(title_ascent * 0.84))
    title_desc_h = max(1, round(title_descent * 0.65))
    detail_cap_h = max(1, round(detail_ascent * 0.84))
    detail_desc_h = max(1, round(detail_descent * 0.65))

    pitch_title_to_meta = title_desc_h + max(0, int(line_gap)) + detail_cap_h
    pitch_meta_to_meta = detail_desc_h + max(0, int(meta_gap)) + detail_cap_h

    if n_meta == 0:
        block_h = title_cap_h + round(title_descent * 0.25)
    elif n_meta == 1:
        block_h = title_cap_h + pitch_title_to_meta + round(detail_descent * 0.25)
    else:
        block_h = (
            title_cap_h
            + pitch_title_to_meta
            + (n_meta - 1) * pitch_meta_to_meta
            + round(detail_descent * 0.25)
        )

    desired_top = round(medallion_cy - block_h / 2.0)
    clamped_top = max(
        int(body_top_y) + int(min_v_pad),
        min(int(body_bot_y) - int(min_v_pad) - block_h, desired_top),
    )
    title_baseline = clamped_top + title_cap_h
    meta_baselines = tuple(
        title_baseline + pitch_title_to_meta + idx * pitch_meta_to_meta
        for idx in range(n_meta)
    )
    return title_baseline, meta_baselines


def _font_metrics_pair(font, fallback_px: float) -> tuple[int, int]:
    try:
        asc, desc = font.getmetrics()
        return max(1, int(asc)), max(1, abs(int(desc)))
    except Exception:
        return max(1, round(fallback_px * 0.95)), max(1, round(fallback_px * 0.28))


def render_activity_layered_image(
    card_width: int,
    card_height: int,
    tokens: ThemeTokens,
    *,
    title: str,
    meta_lines: Sequence[str] = (),
    title_px: int = 15,
    detail_px: int = 12,
    header_left: int = 68,
    text_top: int = 10,
    line_gap: int = 3,
    meta_gap: int = 2,
    icon_tile: tuple[int, int, int, int] | None = None,
    icon_path: str | None = None,
    fallback_sprite_key: str | None = None,
    accent: str | None = None,
    scale: float = 1.0,
    asset_root: str | Path | None = None,
    tier: str | None = None,
    shadow_pad: int | None = None,
    fade_start_x: int | None = None,
    ribbon_inset: int = 0,
    locale: str | None = None,
):
    """Render a 2x-supersampled borderless Petit Planet banner-ribbon RGBA surface.

    Replicates the exact in-game reward banner silhouette:
    - ZERO outer border stroke around the ribbon.
    - Large crisp circular warm-white icon medallion on the left (diameter
      matching or slightly proud of the ribbon body height) with **0% alpha**
      empty space behind and to the left of the circular icon arc.
    - Colored translucent ribbon body (Trắng / Tím / Vàng or warm espresso for
      neutral gather cards) joined seamlessly from ``x = icon_cx`` rightward.
    - Crisp regular-weight bundled SIL OFL typography (``stroke_width=0``, zero
      faux-bold, zero double-draw shadow heaviness) vertically centered on the
      icon medallion center ``cy``.
    - Smooth per-pixel horizontal opacity fade-out tail dissolving cleanly to
      0% transparent right up to the right edge via ``UpdateLayeredWindow``.
    """
    if not pil_available() or card_width <= 0 or card_height <= 0:
        return None, 0
    s = _SUPERSAMPLE
    pad = 0 if shadow_pad is None else max(0, int(shadow_pad))
    total_w = card_width + 2 * pad
    total_h = card_height + 2 * pad
    W, H = total_w * s, total_h * s
    CW, CH = card_width * s, card_height * s
    OX, OY = pad * s, pad * s

    is_dark = parse_hex_color(tokens.surface)[0] < 128
    tier_style = resolve_activity_tier_style(tier, is_dark=is_dark)
    norm_tier = (tier or "").strip().casefold()

    top_rgb = parse_hex_color(tier_style.surface_top if tier_style else tokens.surface_top, 255)
    bot_rgb = parse_hex_color(tier_style.surface_bottom if tier_style else tokens.surface, 255)
    ribbon_is_light = (top_rgb[0] + top_rgb[1] + top_rgb[2]) > 384
    # Bake translucent glass ribbon opacity directly into the ribbon pixels
    # (~80-86%) while keeping the circular warm-white icon disc and crisp
    # regular-weight typography fully legible over dark water & bright snow.
    if is_dark:
        if norm_tier == "gold":
            body_alpha = 216
        elif norm_tier == "purple":
            body_alpha = 212
        elif norm_tier == "white":
            body_alpha = 208
        else:
            body_alpha = 204
    else:
        body_alpha = 226 if norm_tier in {"purple", "gold"} else 220
    top_col = (top_rgb[0], top_rgb[1], top_rgb[2], body_alpha)
    bot_col = (bot_rgb[0], bot_rgb[1], bot_rgb[2], body_alpha)

    # Pre-load regular-weight bundled SIL OFL font (ZERO faux-bold, stroke_width=0,
    # ZERO double-draw shadow) and measure exact ink boxes so:
    # (a) fade_start_x ALWAYS starts strictly AFTER the rightmost text pixel;
    # (b) full 1-, 2-, or 3-line text block centers precisely on medallion cy.
    title_fill_hex = tier_style.title if tier_style is not None else tokens.foreground
    detail_fill_hex = (
        tier_style.metadata
        if tier_style is not None
        else (tokens.accent if is_dark else tokens.muted)
    )
    title_rgba = parse_hex_color(title_fill_hex, 255)
    detail_rgba = parse_hex_color(detail_fill_hex, 245)

    pil_title_font = _load_pil_font(round(title_px * s), asset_root=asset_root, bold=False, locale=locale)
    pil_detail_font = _load_pil_font(round(detail_px * s), asset_root=asset_root, bold=False, locale=locale)

    measure_draw = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    try:
        t_bbox = pil_textbbox(measure_draw, title, pil_title_font, stroke_width=0)
    except Exception:
        t_bbox = (0, 0, round(len(title) * title_px * 0.55 * s), round(title_px * s))
    meta_bboxes: list[tuple[int, int, int, int]] = []
    for m_text in meta_lines:
        try:
            meta_bboxes.append(pil_textbbox(measure_draw, m_text, pil_detail_font, stroke_width=0))
        except Exception:
            meta_bboxes.append((0, 0, round(len(m_text) * detail_px * 0.52 * s), round(detail_px * s)))

    tx_rel = round(header_left * s)
    actual_text_right_2x = tx_rel + int(t_bbox[2])
    for mb in meta_bboxes:
        actual_text_right_2x = max(actual_text_right_2x, tx_rel + int(mb[2]))
    min_post_text_pad_2x = max(round(6 * scale * s), 6)
    min_tail_room_2x = max(round(20 * scale * s), 12)
    safe_fs_floor = min(CW - min_tail_room_2x, actual_text_right_2x + min_post_text_pad_2x)

    ribbon_sx_2x: int | None = None
    if icon_tile is not None:
        ribbon_sx_2x = round(((icon_tile[0] + icon_tile[2]) / 2.0) * s)
    ri_2x = max(0, min(CH // 4, int(round(ribbon_inset * s))))
    ribbon_top_2x = ri_2x
    ribbon_bot_2x = CH - ri_2x

    fs_min_2x = ribbon_sx_2x if ribbon_sx_2x is not None else (CH // 2)
    if fade_start_x is not None:
        fs_2x = max(fs_min_2x, safe_fs_floor, min(CW - 2, int(round(fade_start_x * s))))
    else:
        tail_w = min(CW // 2, round(72 * scale * s))
        fs_2x = max(fs_min_2x, safe_fs_floor, CW - tail_w)
    fs_2x = min(CW - max(8, round(10 * scale * s)), fs_2x)

    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))

    # 1. Borderless translucent banner-ribbon body starting strictly at
    #    x = icon_cx rightward so there is exact 0% alpha behind and to the
    #    left of the circular white icon medallion (zero blurred outer halo).
    ribbon_img, _ = _banner_ribbon_gradient(
        CW, CH, top_col, bot_col,
        fade_start_x=fs_2x,
        ribbon_start_x=ribbon_sx_2x,
        ribbon_top=ribbon_top_2x,
        ribbon_bottom=ribbon_bot_2x,
    )
    canvas.alpha_composite(ribbon_img, (OX, OY))

    draw = ImageDraw.Draw(canvas)

    # 2. Large crisp circular warm-white/ivory icon medallion seamlessly
    #    joined to the ribbon body (proud of or matching ribbon height, with
    #    bold enlarged creature/gather sprite inside and 0% alpha outside its
    #    left arc).
    medallion_cy = OY + CH / 2.0
    if icon_tile is not None:
        tx1, ty1, tx2, ty2 = (OX + icon_tile[0] * s, OY + icon_tile[1] * s,
                              OX + icon_tile[2] * s, OY + icon_tile[3] * s)
        tw, th = tx2 - tx1, ty2 - ty1
        if tw > 8 and th > 8:
            diam = min(tw, th)
            cx, cy = (tx1 + tx2) / 2.0, (ty1 + ty2) / 2.0
            medallion_cy = cy
            ex1, ey1 = round(cx - diam / 2.0), round(cy - diam / 2.0)
            ex2, ey2 = ex1 + diam - 1, ey1 + diam - 1
            disc_rgba = (255, 254, 251, 255)
            draw.ellipse((ex1, ey1, ex2, ey2), fill=disc_rgba)

            # Composite verified PNG icon (transparent-margin normalized so artwork
            # uniformly fills ~76% of the circular medallion diameter) or 2x cozy sprite
            icon_drawn = False
            if icon_path:
                loaded_icon = _load_cached_pil_icon(
                    Path(icon_path), max(16, round(diam * 0.76)), normalize_bbox=True,
                )
                if loaded_icon is not None:
                    ix = round(cx - loaded_icon.width / 2.0)
                    iy = round(cy - loaded_icon.height / 2.0)
                    canvas.alpha_composite(loaded_icon, (ix, iy))
                    icon_drawn = True
            if not icon_drawn and fallback_sprite_key:
                _draw_cozy_sprite(
                    canvas, draw, fallback_sprite_key,
                    cx, cy, diam * 0.80,
                    is_dark=is_dark, asset_root=asset_root,
                )
                icon_drawn = True
            if not icon_drawn:
                _draw_sparkle(draw, cx, cy, diam * 0.24, parse_hex_color(tokens.icon_tile_border, 220))
            # Strictly borderless white circular medallion: no dark/colored outline ring.

    # 3. Subtle floating Starsea glints near the fade shoulder on Purple (1) & Gold (2)
    if tier_style is not None and tier_style.sparkle_primary and card_width >= round(100 * scale) and card_height >= round(32 * scale):
        sp_x = OX + min(CW - round(22 * scale * s), fs_2x + round(4 * scale * s))
        sp_y = OY + ribbon_top_2x + round(10.0 * scale * s)
        _draw_sparkle(
            draw,
            sp_x,
            sp_y,
            3.3 * scale * s,
            parse_hex_color(tier_style.sparkle_primary, 225 if is_dark else 208),
        )
        if tier_style.sparkle_secondary:
            _draw_sparkle(
                draw,
                sp_x + round(9.0 * scale * s),
                sp_y + round(6.5 * scale * s),
                2.0 * scale * s,
                parse_hex_color(tier_style.sparkle_secondary, 192 if is_dark else 182),
            )

    # 4. Crisp 2x-supersampled regular-weight bundled SIL OFL typography
    #    (stroke_width=0, zero faux-bold, zero double-draw) positioned on fixed
    #    font-metric baselines centered on ``medallion_cy`` so 1/2/3-line cards
    #    keep uniform line spacing across all Vietnamese diacritics and descenders.
    lg_2x = max(round(2.0 * scale * s), round(line_gap * s)) if meta_lines else 0
    mg_2x = max(round(1.5 * scale * s), round(meta_gap * s)) if len(meta_lines) > 1 else 0
    min_v_pad = max(2, round(3.0 * scale * s))
    body_top_y = OY + ribbon_top_2x
    body_bot_y = OY + ribbon_bot_2x

    t_asc, t_desc = _font_metrics_pair(pil_title_font, title_px * s)
    d_asc, d_desc = _font_metrics_pair(pil_detail_font, detail_px * s)
    title_bl, meta_bls = compute_activity_text_baselines(
        title_ascent=t_asc,
        title_descent=t_desc,
        detail_ascent=d_asc,
        detail_descent=d_desc,
        meta_count=len(meta_lines),
        medallion_cy=medallion_cy,
        body_top_y=body_top_y,
        body_bot_y=body_bot_y,
        line_gap=lg_2x,
        meta_gap=mg_2x,
        min_v_pad=min_v_pad,
    )

    tx = OX + tx_rel
    if title:
        try:
            pil_draw_text(draw, (tx, title_bl), title, pil_title_font, fill=title_rgba, anchor="ls", stroke_width=0)
        except ValueError:
            pil_draw_text(draw, (tx, title_bl - t_asc), title, pil_title_font, fill=title_rgba, stroke_width=0)

    for m_text, meta_bl in zip(meta_lines, meta_bls):
        try:
            pil_draw_text(draw, (tx, meta_bl), m_text, pil_detail_font, fill=detail_rgba, anchor="ls", stroke_width=0)
        except ValueError:
            pil_draw_text(draw, (tx, meta_bl - d_asc), m_text, pil_detail_font, fill=detail_rgba, stroke_width=0)

    final_img = canvas.resize((total_w, total_h), Image.Resampling.LANCZOS)
    # Exact 2x2 box-filter alpha eliminates Lanczos-3 ringing lobes so pixels
    # outside the circular icon left arc and ribbon edges stay exact alpha=0.
    final_alpha = canvas.split()[3].resize((total_w, total_h), Image.Resampling.BOX)
    final_img.putalpha(final_alpha)
    return final_img, pad


def _five_point_star(cx: float, cy: float, r_outer: float, r_inner: float) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(10):
        ang = math.radians(-90.0 + i * 36.0)
        rad = r_outer if (i % 2 == 0) else r_inner
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    return pts


def render_language_flag_icon(
    code: str,
    *,
    width: int = 20,
    height: int = 14,
    is_dark: bool = True,
):
    """Render a crisp 4x-supersampled rounded-corner PIL flag icon for all 15 locales + ``auto``.

    Avoids monochrome Windows Tk emoji rendering by drawing clean vector flags
    with a subtle 1px border so light flags (JP/KO/ID/RU) pop on both Dark & Light themes.
    """
    if not pil_available():
        return None
    w = max(14, int(width))
    h = max(10, int(height))
    s = 4
    W, H = w * s, h * s
    norm = str(code or "").strip()
    low = norm.casefold()
    if low in {"zh-cn", "zh_cn"}:
        key = "zh-CN"
    elif low in {"zh-tw", "zh_tw"}:
        key = "zh-TW"
    else:
        key = low

    flag = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(flag)

    if key == "auto":
        # Cute honey-gold globe/sparkle badge for Auto-Detect
        bg_top = (70, 52, 30, 255) if is_dark else (255, 245, 218, 255)
        gold = (242, 198, 92, 255) if is_dark else (196, 134, 24, 255)
        spark = (255, 242, 196, 255) if is_dark else (228, 168, 42, 255)
        d.rectangle((0, 0, W, H), fill=bg_top)
        gx, gy = W * 0.44, H * 0.50
        gr = H * 0.36
        lw = max(2, round(1.1 * s))
        d.ellipse((gx - gr, gy - gr, gx + gr, gy + gr), outline=gold, width=lw)
        d.ellipse((gx - gr * 0.48, gy - gr, gx + gr * 0.48, gy + gr), outline=gold, width=max(1, lw - 1))
        d.line((gx - gr, gy, gx + gr, gy), fill=gold, width=max(1, lw - 1))
        _draw_sparkle(d, W * 0.79, H * 0.30, H * 0.19, spark)
    elif key == "vi":
        d.rectangle((0, 0, W, H), fill=(218, 37, 29, 255))
        d.polygon(_five_point_star(W * 0.50, H * 0.52, H * 0.31, H * 0.12), fill=(255, 205, 0, 255))
    elif key == "en":
        # Crisp UK Union Jack (iconic and sharp at 20x14px)
        d.rectangle((0, 0, W, H), fill=(1, 33, 105, 255))
        d.line((0, 0, W, H), fill=(255, 255, 255, 255), width=max(4, round(H * 0.22)))
        d.line((W, 0, 0, H), fill=(255, 255, 255, 255), width=max(4, round(H * 0.22)))
        d.line((0, 0, W, H), fill=(200, 16, 46, 255), width=max(2, round(H * 0.10)))
        d.line((W, 0, 0, H), fill=(200, 16, 46, 255), width=max(2, round(H * 0.10)))
        cw_w = round(W * 0.24)
        ch_w = round(H * 0.34)
        d.rectangle(((W - cw_w) // 2, 0, (W + cw_w) // 2, H), fill=(255, 255, 255, 255))
        d.rectangle((0, (H - ch_w) // 2, W, (H + ch_w) // 2), fill=(255, 255, 255, 255))
        cw_r = round(W * 0.14)
        ch_r = round(H * 0.20)
        d.rectangle(((W - cw_r) // 2, 0, (W + cw_r) // 2, H), fill=(200, 16, 46, 255))
        d.rectangle((0, (H - ch_r) // 2, W, (H + ch_r) // 2), fill=(200, 16, 46, 255))
    elif key == "es":
        d.rectangle((0, 0, W, H), fill=(170, 21, 27, 255))
        d.rectangle((0, round(H * 0.25), W, round(H * 0.75)), fill=(241, 191, 0, 255))
        cx, cy, rr = round(W * 0.30), round(H * 0.50), max(2, round(H * 0.12))
        d.rounded_rectangle((cx - rr, cy - rr, cx + rr, cy + rr), radius=max(1, rr // 2), fill=(170, 21, 27, 255))
    elif key == "id":
        d.rectangle((0, 0, W, H // 2), fill=(206, 17, 38, 255))
        d.rectangle((0, H // 2, W, H), fill=(255, 255, 255, 255))
    elif key == "fr":
        t1, t2 = W // 3, (2 * W) // 3
        d.rectangle((0, 0, t1, H), fill=(0, 35, 149, 255))
        d.rectangle((t1, 0, t2, H), fill=(255, 255, 255, 255))
        d.rectangle((t2, 0, W, H), fill=(237, 41, 57, 255))
    elif key == "de":
        t1, t2 = H // 3, (2 * H) // 3
        d.rectangle((0, 0, W, t1), fill=(24, 24, 24, 255))
        d.rectangle((0, t1, W, t2), fill=(221, 0, 0, 255))
        d.rectangle((0, t2, W, H), fill=(255, 206, 0, 255))
    elif key == "pt":
        split = round(W * 0.40)
        d.rectangle((0, 0, split, H), fill=(0, 102, 0, 255))
        d.rectangle((split, 0, W, H), fill=(218, 24, 24, 255))
        rr = round(H * 0.21)
        d.ellipse((split - rr, H // 2 - rr, split + rr, H // 2 + rr), fill=(255, 204, 0, 255))
        ri = max(2, round(rr * 0.52))
        d.ellipse((split - ri, H // 2 - ri, split + ri, H // 2 + ri), fill=(218, 24, 24, 255))
    elif key == "tr":
        d.rectangle((0, 0, W, H), fill=(227, 10, 23, 255))
        cx, cy = W * 0.41, H * 0.50
        r1 = H * 0.28
        r2 = H * 0.22
        d.ellipse((cx - r1, cy - r1, cx + r1, cy + r1), fill=(255, 255, 255, 255))
        d.ellipse((cx + H * 0.08 - r2, cy - r2, cx + H * 0.08 + r2, cy + r2), fill=(227, 10, 23, 255))
        d.polygon(_five_point_star(W * 0.64, H * 0.50, H * 0.14, H * 0.055), fill=(255, 255, 255, 255))
    elif key == "it":
        t1, t2 = W // 3, (2 * W) // 3
        d.rectangle((0, 0, t1, H), fill=(0, 146, 70, 255))
        d.rectangle((t1, 0, t2, H), fill=(255, 255, 255, 255))
        d.rectangle((t2, 0, W, H), fill=(206, 43, 55, 255))
    elif key == "zh-CN":
        d.rectangle((0, 0, W, H), fill=(222, 41, 16, 255))
        d.polygon(_five_point_star(W * 0.22, H * 0.34, H * 0.20, H * 0.08), fill=(255, 222, 0, 255))
        for fx, fy in ((0.39, 0.17), (0.45, 0.29), (0.45, 0.45), (0.39, 0.57)):
            d.polygon(_five_point_star(W * fx, H * fy, H * 0.068, H * 0.028), fill=(255, 222, 0, 255))
    elif key == "zh-TW":
        d.rectangle((0, 0, W, H), fill=(254, 0, 0, 255))
        d.rectangle((0, 0, W // 2, H // 2), fill=(0, 0, 149, 255))
        sx, sy = W * 0.25, H * 0.25
        ro, ri = H * 0.16, H * 0.09
        sun_pts = []
        for i in range(24):
            ang = math.radians(i * 15.0)
            rad = ro if (i % 2 == 0) else ri
            sun_pts.append((sx + rad * math.cos(ang), sy + rad * math.sin(ang)))
        d.polygon(sun_pts, fill=(255, 255, 255, 255))
    elif key == "ja":
        d.rectangle((0, 0, W, H), fill=(255, 255, 255, 255))
        rr = H * 0.29
        d.ellipse((W * 0.5 - rr, H * 0.5 - rr, W * 0.5 + rr, H * 0.5 + rr), fill=(188, 0, 45, 255))
    elif key == "ko":
        d.rectangle((0, 0, W, H), fill=(255, 255, 255, 255))
        cx, cy = W * 0.50, H * 0.50
        rr = H * 0.26
        d.pieslice((cx - rr, cy - rr, cx + rr, cy + rr), 180, 360, fill=(205, 46, 58, 255))
        d.pieslice((cx - rr, cy - rr, cx + rr, cy + rr), 0, 180, fill=(0, 71, 160, 255))
        rh = rr * 0.50
        d.ellipse((cx - rr, cy - rh, cx, cy + rh), fill=(205, 46, 58, 255))
        d.ellipse((cx, cy - rh, cx + rr, cy + rh), fill=(0, 71, 160, 255))
        bw_t = max(2, round(1.5 * s))
        for (x1, y1, x2, y2) in (
            (0.16, 0.28, 0.28, 0.14),
            (0.72, 0.14, 0.84, 0.28),
            (0.16, 0.72, 0.28, 0.86),
            (0.72, 0.86, 0.84, 0.72),
        ):
            d.line((W * x1, H * y1, W * x2, H * y2), fill=(28, 28, 28, 255), width=bw_t)
    elif key == "ru":
        t1, t2 = H // 3, (2 * H) // 3
        d.rectangle((0, 0, W, t1), fill=(255, 255, 255, 255))
        d.rectangle((0, t1, W, t2), fill=(0, 57, 166, 255))
        d.rectangle((0, t2, W, H), fill=(213, 43, 30, 255))
    elif key == "th":
        s1 = round(H / 6.0)
        s2 = round(H * 2.0 / 6.0)
        s4 = round(H * 4.0 / 6.0)
        s5 = round(H * 5.0 / 6.0)
        d.rectangle((0, 0, W, s1), fill=(165, 25, 49, 255))
        d.rectangle((0, s1, W, s2), fill=(244, 245, 248, 255))
        d.rectangle((0, s2, W, s4), fill=(45, 42, 74, 255))
        d.rectangle((0, s4, W, s5), fill=(244, 245, 248, 255))
        d.rectangle((0, s5, W, H), fill=(165, 25, 49, 255))
    else:
        d.rectangle((0, 0, W, H), fill=(120, 120, 130, 255))

    # Rounded corner mask + crisp subtle 1px border
    r4 = max(4, round(2.4 * s))
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=r4, fill=255)
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    out.paste(flag, (0, 0), mask)
    rim_col = (255, 255, 255, 70) if is_dark else (0, 0, 0, 58)
    ImageDraw.Draw(out).rounded_rectangle((0, 0, W - 1, H - 1), radius=r4, outline=rim_col, width=s)
    return out.resize((w, h), Image.Resampling.LANCZOS)


def is_tk_widget(obj) -> bool:
    """Return True only for a real Tkinter widget, never for a MagicMock or None."""
    return obj is not None and isinstance(getattr(obj, "_w", None), str)


def pil_to_photoimage(image, *, master=None):
    """Convert a PIL image to an ``ImageTk.PhotoImage`` bound to ``master``."""
    if not pil_available() or image is None or not is_tk_widget(master):
        return None
    return ImageTk.PhotoImage(image, master=master)


def load_crisp_icon_photo(asset_path: str, target_size: int, *, master=None, normalize_bbox: bool = True):
    """Load, bbox-trim transparent margins, and LANCZOS-resize a verified PNG icon."""
    if not pil_available() or not asset_path or not is_tk_widget(master):
        return None
    size = max(16, int(target_size))
    with Image.open(asset_path) as opened:
        rgba = opened.convert("RGBA")
        if normalize_bbox:
            rgba = _crop_transparent_margins(rgba, alpha_threshold=12)
        w, h = rgba.size
        if w <= 0 or h <= 0:
            return None
        scale = min(size / w, size / h)
        new_w = max(1, round(w * scale))
        new_h = max(1, round(h * scale))
        if (new_w, new_h) != (w, h):
            rgba = rgba.resize((new_w, new_h), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(rgba, master=master)


__all__ = [
    "ActivityChromeLayout",
    "FarmTimerButtonSpec",
    "HudDockItemSpec",
    "STATUS_CATEGORY_MANIFEST_KEYS",
    "StatusGoalBarSpec",
    "StatusPillSpec",
    "StatusTextRun",
    "Win32LayeredSurface",
    "apply_rounded_window_region",
    "blend_rgba",
    "compute_activity_text_baselines",
    "is_purple_hex",
    "is_tk_widget",
    "load_crisp_icon_photo",
    "measure_activity_text_width",
    "measure_status_text_width",
    "parse_hex_color",
    "pil_available",
    "pil_to_photoimage",
    "plan_status_watermark_size",
    "premultiply_rgba_to_bgra",
    "register_private_font",
    "render_activity_card_image",
    "render_activity_layered_image",
    "render_farm_timer_buttons_image",
    "render_hud_dock_image",
    "render_language_flag_icon",
    "render_status_bar_image",
    "render_status_watermark_image",
    "render_uid_mask_image",
    "resolve_status_category_icon",
    "resolve_tk_font_family",
]
