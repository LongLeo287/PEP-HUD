# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Render real Tk Status Bar and Activity Overlay screenshots for visual QA.

Captures the actual rendered Tk canvases via Win32 ``PrintWindow``
(``PW_RENDERFULLCONTENT``) with the real privately-loaded ``vi-vn.ttf`` font
(``SDK_VN_Web``), verified catalog entity metadata, and verified ``64x64`` PNG
icons from ``assets/icons/``.  No game process or PhotoAlbum files are touched.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import sys
import time
from typing import Tuple

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw

from fishing_intelligence.activity import ActivityEvent
from fishing_intelligence.assets import resolve_asset_root
from fishing_intelligence.catalog_audit import entity_visual, quality_class_key, rarity_token
from fishing_intelligence.catalog_terms import ANY_LABELS, CONDITION_FIELDS
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.database import LocalDatabase
from fishing_intelligence.observer import FishingObservation, ObserverStatus
from fishing_intelligence.overlay import (
    ActivityPanelRenderer,
    DesktopOverlay,
    OverlayLayout,
    OverlayViewModel,
    Rect,
    StatusBarRenderer,
)
from fishing_intelligence.overlay_settings import OverlaySettings, default_status_bar_settings


ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "receipts" / "overlay-redesign-20261222"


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


def _capture_tk_window(widget, canvas, width: int, height: int) -> Image.Image:
    """Capture the exact live GDI pixels of a Tk canvas via PrintWindow."""
    if sys.platform != "win32":
        raise RuntimeError("Tk PrintWindow capture requires Windows")
    widget.geometry(f"{width}x{height}+60+60")
    widget.deiconify()
    widget.lift()
    for _ in range(5):
        widget.update_idletasks()
        widget.update()
        time.sleep(0.025)
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd = int(canvas.winfo_id())

    hdc_window = user32.GetDC(wintypes.HWND(hwnd))
    hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_window, width, height)
    old = gdi32.SelectObject(hdc_mem, hbmp)
    try:
        # PW_CLIENTONLY | PW_RENDERFULLCONTENT = 3 captures exact Tk Canvas pixels
        ok = user32.PrintWindow(wintypes.HWND(hwnd), hdc_mem, 3)
        if not ok:
            gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_window, 0, 0, 0x00CC0020)
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        buf = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, height, buf, ctypes.byref(bmi), 0)
        img = Image.frombuffer("RGBA", (width, height), buf, "raw", "BGRA", 0, 1).copy()
        r, g, b, _ = img.split()
        alpha = Image.new("L", (width, height), 255)
        img = Image.merge("RGBA", (r, g, b, alpha))
        return img
    finally:
        gdi32.SelectObject(hdc_mem, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(wintypes.HWND(hwnd), hdc_window)
        widget.withdraw()
        widget.update()


def _apply_rounded_alpha(img: Image.Image, radius: int, *, opacity: float = 1.0) -> Image.Image:
    """Clip a captured surface to a smooth 2x-supersampled rounded silhouette."""
    w, h = img.size
    ss = 2
    mask = Image.new("L", (w * ss, h * ss), 0)
    draw = ImageDraw.Draw(mask)
    r = min(radius * ss, (w * ss) // 2, (h * ss) // 2)
    fill_alpha = max(0, min(255, round(255 * opacity)))
    draw.rounded_rectangle((0, 0, w * ss - 1, h * ss - 1), radius=r, fill=fill_alpha)
    mask = mask.resize((w, h), Image.Resampling.LANCZOS)
    out = img.copy()
    out.putalpha(mask)
    return out


def _apply_composite_rounded_alpha(
    img: Image.Image,
    capsules: tuple[tuple[int, int, int, int, int], ...],
    *,
    opacity: float = 1.0,
) -> Image.Image:
    """Clip a captured surface to a union of smooth 2x-supersampled rounded capsules."""
    w, h = img.size
    ss = 2
    mask = Image.new("L", (w * ss, h * ss), 0)
    draw = ImageDraw.Draw(mask)
    fill_alpha = max(0, min(255, round(255 * opacity)))
    for x, y, cw, ch, radius in capsules:
        if cw <= 0 or ch <= 0:
            continue
        r = min(radius * ss, (cw * ss) // 2, (ch * ss) // 2)
        draw.rounded_rectangle(
            (x * ss, y * ss, (x + cw) * ss - 1, (y + ch) * ss - 1),
            radius=r,
            fill=fill_alpha,
        )
    mask = mask.resize((w, h), Image.Resampling.LANCZOS)
    out = img.copy()
    out.putalpha(mask)
    return out
def _scale_rgba_alpha(img: Image.Image, opacity: float) -> Image.Image:
    """Multiply per-pixel alpha by master opacity (mirrors Win32 SourceConstantAlpha)."""
    factor = max(0.0, min(1.0, float(opacity)))
    rgba = img.convert("RGBA")
    if factor >= 0.999:
        return rgba
    r, g, b, a = rgba.split()
    a = a.point(lambda v: max(0, min(255, round(v * factor))))
    return Image.merge("RGBA", (r, g, b, a))


def _draw_snow_and_water_swatch(width: int, height: int) -> Image.Image:
    """Procedural bright snow (top half) + deep dark emerald water (bottom half) for contrast QA."""
    from PIL import ImageFilter
    img = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(img)
    snow_h = int(height * 0.50)
    for y in range(snow_h):
        t = y / max(1, snow_h - 1)
        r = round(214 + 24 * t)
        g = round(228 + 18 * t)
        b = round(244 + 10 * t)
        draw.line((0, y, width, y), fill=(r, g, b, 255))
    # Deep dark coastal water below snow bank
    for y in range(snow_h, height):
        t = (y - snow_h) / max(1, height - snow_h - 1)
        r = round(14 + 6 * t)
        g = round(72 - 22 * t)
        b = round(88 - 20 * t)
        draw.line((0, y, width, y), fill=(r, g, b, 255))
    caustics = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    cd = ImageDraw.Draw(caustics)
    for cx, cy, rx, ry in (
        (int(width * 0.25), int(height * 0.64), 54, 10),
        (int(width * 0.68), int(height * 0.78), 64, 11),
        (int(width * 0.45), int(height * 0.90), 50, 9),
    ):
        cd.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), outline=(72, 168, 178, 65), width=2)
    caustics = caustics.filter(ImageFilter.GaussianBlur(radius=2.5))
    img.alpha_composite(caustics)
    return img


def _draw_coastal_swatch(width: int, height: int) -> Image.Image:
    """Procedural bright turquoise water + pink beach sand backdrop (simulates live coast)."""
    from PIL import ImageFilter
    img = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(img)
    sand_h = int(height * 0.34)
    for y in range(sand_h):
        t = y / max(1, sand_h - 1)
        r = round(184 + 28 * t)
        g = round(128 + 20 * t)
        b = round(168 + 18 * t)
        draw.line((0, y, width, y), fill=(r, g, b, 255))
    # Turquoise-emerald shallow ocean below pink beach
    for y in range(sand_h, height):
        t = (y - sand_h) / max(1, height - sand_h - 1)
        r = round(12 + 16 * t)
        g = round(142 - 22 * t)
        b = round(154 - 16 * t)
        draw.line((0, y, width, y), fill=(r, g, b, 255))
    # Soft sunlit water caustic shimmer
    caustics = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    cd = ImageDraw.Draw(caustics)
    for cx, cy, rx, ry in (
        (int(width * 0.22), int(height * 0.58), 54, 10),
        (int(width * 0.68), int(height * 0.68), 64, 11),
        (int(width * 0.45), int(height * 0.84), 50, 9),
    ):
        cd.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), outline=(145, 240, 234, 85), width=2)
    caustics = caustics.filter(ImageFilter.GaussianBlur(radius=2.5))
    img.alpha_composite(caustics)
    return img


def _draw_simulated_backdrop(width: int, height: int, *, mode: str) -> Image.Image:
    """Paint a cozy Petit Planet procedural sky/ocean/beach backdrop (no game files copied)."""
    img = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(img)
    if mode == "dark":
        # Starry twilight sky over gentle glowing ocean waves
        sky_h = int(height * 0.56)
        for y in range(sky_h):
            t = y / max(1, sky_h - 1)
            r = round(10 + 18 * t)
            g = round(25 + 48 * t)
            b = round(60 + 78 * t)
            draw.line((0, y, width, y), fill=(r, g, b, 255))
        for y in range(sky_h, height):
            t = (y - sky_h) / max(1, height - sky_h - 1)
            r = round(14 + 12 * t)
            g = round(84 + 36 * t)
            b = round(126 + 24 * t)
            draw.line((0, y, width, y), fill=(r, g, b, 255))
        # Cozy glowing stars
        stars = (
            (110, 74, 5), (240, 128, 3), (380, 62, 6), (520, 145, 4), (690, 88, 5),
            (860, 58, 3), (1040, 112, 6), (1180, 72, 4), (165, 210, 3), (780, 195, 4),
        )
        for sx, sy, sr in stars:
            if sx < width and sy < sky_h:
                draw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(255, 232, 130, 235))
        draw.pieslice((-120, sky_h - 110, 520, sky_h + 150), 180, 360, fill=(24, 52, 86, 255))
        draw.pieslice((width - 420, sky_h - 90, width + 180, sky_h + 140), 180, 360, fill=(20, 46, 78, 255))
        for row in range(6):
            wy = sky_h + 24 + row * 28
            ww = 150 - row * 14
            draw.rounded_rectangle((width // 2 - ww, wy, width // 2 + ww, wy + 7), radius=4, fill=(130, 195, 245, 70))
    else:
        # Bright sunlit sky, pink beach sand bar, and turquoise reef water (simulates 20:59:53 / 21:11:51)
        sky_h = int(height * 0.24)
        sand_h = int(height * 0.38)
        for y in range(sky_h):
            t = y / max(1, sky_h - 1)
            r = round(76 + 52 * t)
            g = round(176 + 38 * t)
            b = round(242 + 10 * t)
            draw.line((0, y, width, y), fill=(r, g, b, 255))
        for cx, cy, rx, ry in ((180, 72, 92, 26), (242, 60, 66, 22), (890, 66, 108, 28), (968, 58, 72, 22)):
            draw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=(255, 255, 255, 215))
        # Pink beach sand horizon
        for y in range(sky_h, sand_h):
            t = (y - sky_h) / max(1, sand_h - sky_h - 1)
            r = round(204 - 16 * t)
            g = round(144 - 12 * t)
            b = round(184 - 14 * t)
            draw.line((0, y, width, y), fill=(r, g, b, 255))
        # Bright turquoise-emerald coastal water
        for y in range(sand_h, height):
            t = (y - sand_h) / max(1, height - sand_h - 1)
            r = round(8 + 20 * t)
            g = round(148 - 32 * t)
            b = round(162 - 28 * t)
            draw.line((0, y, width, y), fill=(r, g, b, 255))
        for sx, sy, sr in ((260, sand_h + 36, 4), (440, sand_h + 64, 4), (790, sand_h + 44, 3), (980, sand_h + 72, 4)):
            draw.ellipse((sx - sr, sy - sr, sx + sr, sy + sr), fill=(225, 255, 248, 165))
    return img


def _build_creature_event(
    db: LocalDatabase,
    asset_root: Path,
    now: datetime,
    canonical_name: str,
    *,
    fallback_rarity: str,
    quantity: int | None = None,
    frame_id: str = "preview-1",
    force_lines: int | None = None,
):
    row = db.connection.execute(
        "SELECT * FROM catalog_entities WHERE active=1 AND canonical_name=? LIMIT 1",
        (canonical_name,),
    ).fetchone()
    if row is None:
        row = db.connection.execute(
            "SELECT * FROM catalog_entities WHERE active=1 AND domain='fish' AND rarity=? LIMIT 1",
            (fallback_rarity,),
        ).fetchone()
    assert row is not None, f"Missing preview specimen for {canonical_name!r} / {fallback_rarity}"
    canonical_id = row["canonical_id"]
    visual = entity_visual(db, canonical_id, asset_root)
    facts = db.catalog_creature_facts(dict(row))
    tier = rarity_token(visual.quality)
    excl = tuple(facts["exclusive_zones"])
    constraints = tuple(
        facts[field] for field in CONDITION_FIELDS
        if facts[field] and facts[field] != ANY_LABELS[field]
    )
    habitat = visual.habitat
    if force_lines == 1:
        habitat = None
        excl = ()
        constraints = ()
        visual = replace(visual, habitat=None)
    elif force_lines == 2:
        constraints = ()
    q_class = quality_class_key(visual.quality if tier else None, row["special_variant"], bool(excl))
    domain = row["domain"]
    if domain == "insects":
        event_type, category = "insect_catch", "insect"
    elif domain in {"shore_creatures", "shellfish"}:
        event_type, category = "shellfish_pickup", "shore_other"
    elif domain in {"wood", "flowers", "fruits", "crops", "shells", "materials"}:
        event_type, category = "gather", domain
    else:
        event_type, category = "catch", "fish"
    event = ActivityEvent(
        event_type=event_type,
        category=category,
        canonical_id=canonical_id,
        name=row["canonical_name"],
        occurred_at=now,
        frame_id=frame_id,
        confidence=0.99,
        ownership=PanelOwnership.LOCAL_PLAYER,
        ownership_evidence="preview: local player",
        source="Banner",
        catalog_status="verified",
        quantity=quantity,
        habitat=habitat,
        tier=tier,
        tier_color=visual.tier_color,
        exclusive_regions=excl,
        availability_constraints=constraints,
        quality_class=q_class,
    )
    return event, visual


def _build_sample_data(asset_root: Path):
    now = datetime(2026, 12, 22, 14, 18, 45, tzinfo=timezone.utc)
    with LocalDatabase.open_catalog() as db:
        gather_1line_event, gather_1line_visual = _build_creature_event(
            db, asset_root, now, "Gỗ Ngân Hạnh", fallback_rarity="q-grey", frame_id="preview-gather-1line", force_lines=1,
        )
        white_1line_event, white_1line_visual = _build_creature_event(
            db, asset_root, now, "Cá Mòi", fallback_rarity="q-grey", frame_id="preview-white-1line", force_lines=1,
        )
        white_2line_event, white_2line_visual = _build_creature_event(
            db, asset_root, now, "Tôm Hùm Vân Sóng", fallback_rarity="q-grey", frame_id="preview-white-2line", force_lines=2,
        )
        white_2line_short_event, white_2line_short_visual = _build_creature_event(
            db, asset_root, now, "Cá Măng Sữa", fallback_rarity="q-grey", frame_id="preview-white-short", force_lines=2,
        )
        white_3line_event, white_3line_visual = _build_creature_event(
            db, asset_root, now, "Cá Tráp Chân Vàng", fallback_rarity="q-grey", frame_id="preview-white-3line",
        )
        purple_1line_event, purple_1line_visual = _build_creature_event(
            db, asset_root, now, "Cá Bò Da", fallback_rarity="q-purple", frame_id="preview-purple-1line", force_lines=1,
        )
        purple_2line_event, purple_2line_visual = _build_creature_event(
            db, asset_root, now, "Bọ Rùa Đồng Tiền Xanh", fallback_rarity="q-purple", frame_id="preview-purple-2line", force_lines=2,
        )
        purple_3line_event, purple_3line_visual = _build_creature_event(
            db, asset_root, now, "Tôm Càng Biển", fallback_rarity="q-purple", frame_id="preview-purple-3line",
        )
        gold_1line_event, gold_1line_visual = _build_creature_event(
            db, asset_root, now, "Cá Thiên Thần Bạc Hà Đỏ", fallback_rarity="q-gold", quantity=2,
            frame_id="preview-gold-1line", force_lines=1,
        )
        gold_2line_event, gold_2line_visual = _build_creature_event(
            db, asset_root, now, "Cá Thiên Thần Bạc Hà Đỏ", fallback_rarity="q-gold", quantity=2,
            frame_id="preview-gold-2line", force_lines=2,
        )
        gold_3line_event, gold_3line_visual = _build_creature_event(
            db, asset_root, now, "Cá Thiên Thần Bạc Hà Đỏ", fallback_rarity="q-gold", quantity=2,
            frame_id="preview-gold-3line",
        )

    tier_samples = {
        "gather_1line": (gather_1line_event, gather_1line_visual),
        "white_1line": (white_1line_event, white_1line_visual),
        "white_short": (white_2line_short_event, white_2line_short_visual),
        "white_2line": (white_2line_event, white_2line_visual),
        "white": (white_3line_event, white_3line_visual),
        "purple_1line": (purple_1line_event, purple_1line_visual),
        "purple_2line": (purple_2line_event, purple_2line_visual),
        "purple": (purple_3line_event, purple_3line_visual),
        "gold_1line": (gold_1line_event, gold_1line_visual),
        "gold_2line": (gold_2line_event, gold_2line_visual),
        "gold": (gold_3line_event, gold_3line_visual),
    }

    active_dashboard = {
        "clock": "23:34:06",
        "playtime": "04:48:17",
        "stamina": {"stamina_current": 86, "spent_today": 1536, "spent": 1536},
        "coins": {"total": 12449, "priced_count": 474, "unpriced_count": 0},
        "counts": {
            "fish": "267",
            "shellfish": "157",
            "insect": "50",
            "gather_wood": "7",
            "gather_sap": "14",
            "gather_ore": "12",
            "gather_fruit": "4",
            "gather_flower": "38",
            "gather_shell": "30",
            "gather_coral": "39",
            "gather_mushroom": "6",
            "gather_weed": "9",
        },
        "tiers": {
            "fish": {"purple": 76, "gold": 1},
            "shellfish": {"purple": 34, "gold": 2},
            "insect": {"purple": 15},
        },
    }
    two_row_dashboard = {
        "clock": "23:34:06",
        "playtime": "04:48:17",
        "stamina": {"stamina_current": 86, "spent_today": 1536, "spent": 1536},
        "coins": {"total": 12449, "priced_count": 474, "unpriced_count": 0},
        "counts": {
            "fish": "267",
            "shellfish": "157",
            "insect": "50",
        },
        "tiers": {
            "fish": {"purple": 76, "gold": 1},
            "shellfish": {"purple": 34, "gold": 2},
            "insect": {"purple": 15},
        },
    }
    idle_dashboard = {
        "clock": "23:34:06",
        "playtime": "00:12:04",
        "counts": {"fish": "0", "insect": "0", "shellfish": "0", "gather_wood": "0"},
    }
    obs = FishingObservation(now, ObserverStatus.WAITING, frame_id="preview-1")
    active_view = OverlayViewModel.from_observation(obs, dashboard=active_dashboard)
    two_row_view = OverlayViewModel.from_observation(obs, dashboard=two_row_dashboard)
    idle_view = OverlayViewModel.from_observation(obs, dashboard=idle_dashboard)
    return tier_samples, active_view, two_row_view, idle_view


def render_all(out_dir: Path = OUT_DIR) -> dict[str, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    asset_root = resolve_asset_root()
    assert asset_root is not None, "assets/ directory is required"
    tier_samples, active_view, two_row_view, idle_view = _build_sample_data(asset_root)
    event, visual = tier_samples["gold"]

    overlay = DesktopOverlay(None, settings_path=None, status_settings_path=None, asset_root=asset_root)
    saved: dict[str, Path] = {}
    try:
        print(f"Loaded UI font family: {overlay._ui_font_family}")
        for tier_name, (ev, vis) in tier_samples.items():
            print(f"Tier {tier_name}: {ev.name} | icon={vis.asset_path} | quality={ev.quality_class}")
        layout = OverlayLayout.fit_window(
            Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1040), 96.0,
            OverlaySettings(width=440, height=320),
            default_status_bar_settings(1920, 1080),
        )
        # Ensure generous lane width for active preview
        layout = replace(
            layout,
            panel=Rect(1420, 320, 440, 260),
            status_bar=Rect(360, 860, 1200, 200),
            scale=1.0,
        )

        captured: dict[str, Image.Image] = {}

        # Render dedicated White (both short Cá Mòi + medium Cá Tráp Chân Vàng),
        # Purple, and Gold borderless UpdateLayeredWindow previews composited over
        # bright turquoise coastal water + pink sand (real 0.80 opacity).
        overlay._settings_changed(replace(overlay.settings, theme="dark"))
        act_opacity_dark = overlay.settings.opacity

        def _capture_activity_layered(ev, vis, *, opacity: float) -> Image.Image:
            t_render = ActivityPanelRenderer(layout).render(active_view, ev, vis)
            overlay._draw(t_render)
            layered = getattr(overlay, "_activity_layered_image", None)
            if layered is not None:
                # Per-pixel RGBA already encodes translucent ribbon glass +
                # crisp opaque icon disc & text; scale master alpha identically
                # to Win32 UpdateLayeredWindow SourceConstantAlpha (default 0.80 -> 1.0).
                master_alpha = min(1.0, float(opacity) / 0.80)
                return _scale_rgba_alpha(layered, master_alpha)
            tw, th = overlay._activity_card_width, overlay._activity_card_height
            t_raw = _capture_tk_window(overlay.root, overlay._canvas, tw, th)
            return _apply_rounded_alpha(t_raw, min(20, th // 2), opacity=opacity)

        # Render each tier (White, Purple, Gold) across ALL 3 line counts
        # (1-line, 2-line, 3-line) over BOTH bright snow (top) and deep dark
        # water (bottom), anchored FLUSH against the right screen edge (2px).
        right_margin = 2

        def _render_tier_sheet(keys_snow: tuple[str, ...], keys_water: tuple[str, ...]) -> Image.Image:
            snow_imgs = [_capture_activity_layered(*tier_samples[k], opacity=act_opacity_dark) for k in keys_snow]
            water_imgs = [_capture_activity_layered(*tier_samples[k], opacity=act_opacity_dark) for k in keys_water]
            all_imgs = snow_imgs + water_imgs
            sw_w = max(im.width for im in all_imgs) + 56
            gap = 14
            snow_h = sum(im.height for im in snow_imgs) + gap * (len(snow_imgs) + 1)
            water_h = sum(im.height for im in water_imgs) + gap * (len(water_imgs) + 1)
            sw_h = max(snow_h, water_h) * 2
            scene = _draw_snow_and_water_swatch(sw_w, sw_h)
            half = sw_h // 2
            y_cur = max(10, (half - (sum(im.height for im in snow_imgs) + gap * (len(snow_imgs) - 1))) // 2)
            for card_img in snow_imgs:
                scene.alpha_composite(card_img, (sw_w - card_img.width - right_margin, y_cur))
                y_cur += card_img.height + gap
            y_cur = half + max(10, (half - (sum(im.height for im in water_imgs) + gap * (len(water_imgs) - 1))) // 2)
            for card_img in water_imgs:
                scene.alpha_composite(card_img, (sw_w - card_img.width - right_margin, y_cur))
                y_cur += card_img.height + gap
            return scene

        # White sheet: 1-line, 2-line (Tôm Hùm Vân Sóng), 3-line (Cá Tráp Chân Vàng) on both snow & water
        white_scene = _render_tier_sheet(
            ("white_1line", "white_2line", "white"),
            ("white_short", "white_2line", "white"),
        )
        white_path = out_dir / "activity-tier-white.png"
        white_scene.convert("RGB").save(white_path)
        saved["activity-tier-white"] = white_path

        # Purple sheet: 1-line, 2-line, 3-line on both snow & dark water
        purple_scene = _render_tier_sheet(
            ("purple_1line", "purple_2line", "purple"),
            ("purple_1line", "purple_2line", "purple"),
        )
        purple_path = out_dir / "activity-tier-purple.png"
        purple_scene.convert("RGB").save(purple_path)
        saved["activity-tier-purple"] = purple_path

        # Gold sheet: 1-line, 2-line, 3-line on both snow & dark water
        gold_scene = _render_tier_sheet(
            ("gold_1line", "gold_2line", "gold"),
            ("gold_1line", "gold_2line", "gold"),
        )
        gold_path = out_dir / "activity-tier-gold.png"
        gold_scene.convert("RGB").save(gold_path)
        saved["activity-tier-gold"] = gold_path

        # Combined uniform-template matrix (1-line Gather, 2-line White, 2-line Purple, 3-line Gold)
        matrix_scene = _render_tier_sheet(
            ("gather_1line", "white_2line", "purple_2line", "gold"),
            ("gather_1line", "white_2line", "purple_2line", "gold"),
        )
        matrix_path = out_dir / "activity-lines-matrix.png"
        matrix_scene.convert("RGB").save(matrix_path)
        saved["activity-lines-matrix"] = matrix_path

        def _capture_status_layered(view_obj, *, opacity: float) -> Image.Image:
            st_render = StatusBarRenderer(layout).render(view_obj)
            overlay._draw_status(st_render)
            layered = getattr(overlay, "_status_layered_image", None)
            if layered is not None:
                master_alpha = min(1.0, float(opacity) / 0.80)
                return _scale_rgba_alpha(layered, master_alpha)
            sw, sh = overlay._status_content_size
            st_raw = _capture_tk_window(overlay.status_root, overlay._status_canvas, sw, sh)
            st_radius = getattr(overlay, "_status_bar_radius", None) or min(14, sh // 2)
            return _apply_rounded_alpha(st_raw, st_radius, opacity=opacity)

        for theme in ("dark", "light"):
            overlay._settings_changed(replace(overlay.settings, theme=theme))
            overlay._status_settings_changed(replace(overlay.status_settings, theme=theme))
            act_opacity = overlay.settings.opacity
            st_opacity = overlay.status_settings.opacity

            # 1. Active Activity Overlay (Gold sample)
            act_img_full = _capture_activity_layered(event, visual, opacity=1.0)
            act_path = out_dir / f"activity-{theme}.png"
            act_img_full.save(act_path)
            saved[f"activity-{theme}"] = act_path
            captured[f"activity-{theme}"] = _capture_activity_layered(event, visual, opacity=act_opacity)

            # Capture 1-line Gather, 2-line White, 2-line Purple, and 3-line Gold
            # at real opacity anchored flush right (right_margin=2px).
            tier_layers: list[Image.Image] = [
                _capture_activity_layered(*tier_samples[name], opacity=act_opacity)
                for name in ("gather_1line", "white_2line", "purple_2line", "gold")
            ]

            # 2. Status Bar 3-Row (System + Fauna + All 8 Gather Categories)
            st3_img = _capture_status_layered(active_view, opacity=st_opacity)
            st_path = out_dir / f"status-{theme}.png"
            st3_img.save(st_path)
            saved[f"status-{theme}"] = st_path
            captured[f"status-{theme}"] = st3_img

            # 3. Status Bar 1-Row, 2-Row, and 3-Row comparison sheet over bright snow & dark water
            st1_img = _capture_status_layered(idle_view, opacity=st_opacity)
            st2_img = _capture_status_layered(two_row_view, opacity=st_opacity)
            if theme == "dark":
                idle_path = out_dir / "status-idle-dark.png"
                st1_img.save(idle_path)
                saved["status-idle-dark"] = idle_path
            sheet_w = max(st1_img.width, st2_img.width, st3_img.width) + 64
            gap = 18
            half_h = st1_img.height + st2_img.height + st3_img.height + gap * 4
            sheet = _draw_snow_and_water_swatch(sheet_w, half_h * 2)
            for half_idx in (0, 1):
                y_cur = half_idx * half_h + gap
                for bar_im in (st1_img, st2_img, st3_img):
                    sheet.alpha_composite(bar_im, ((sheet_w - bar_im.width) // 2, y_cur))
                    y_cur += bar_im.height + gap
            sheet_path = out_dir / f"status-123rows-{theme}.png"
            sheet.convert("RGB").save(sheet_path)
            saved[f"status-123rows-{theme}"] = sheet_path

            # 4. Combined preview over simulated Petit Planet backdrop at REAL default opacity
            bg_w, bg_h = 1280, 680
            scene = _draw_simulated_backdrop(bg_w, bg_h, mode=theme)
            st_layer = captured[f"status-{theme}"]
            card_y = 216
            for layer in tier_layers:
                act_x = bg_w - layer.width - right_margin
                scene.alpha_composite(layer, (act_x, card_y))
                card_y += layer.height + 14
            st_x = max(24, (bg_w - st_layer.width) // 2)
            st_y = bg_h - st_layer.height - 22
            scene.alpha_composite(st_layer, (st_x, st_y))
            comb_path = out_dir / f"combined-{theme}.png"
            scene.convert("RGB").save(comb_path)
            saved[f"combined-{theme}"] = comb_path

        return saved
    finally:
        overlay.stop()


if __name__ == "__main__":
    results = render_all()
    for name, path in results.items():
        print(f"SAVED {name}: {path} ({path.stat().st_size} bytes)")
