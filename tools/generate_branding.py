# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generate the cozy Petit Planet PEP HUD logo (512x512 PNG) and multi-res ICO."""

from __future__ import annotations

import math
from pathlib import Path
import struct

from PIL import Image, ImageDraw, ImageFilter


ROOT = Path(__file__).resolve().parent.parent
BRANDING_DIR = ROOT / "assets" / "branding"
ICO_SIZES: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)

# Cozy Petit Planet palette
COCOA_DARK = (42, 33, 26, 255)       # #2A211A
COCOA_MID = (54, 43, 34, 255)        # #362B22
COCOA_LIGHT = (76, 61, 48, 255)      # #4C3D30
IVORY = (250, 244, 230, 255)         # #FAF4E6
IVORY_SOFT = (242, 231, 207, 255)    # #F2E7CF
HONEY_GOLD = (245, 196, 81, 255)     # #F5C451
HONEY_BRIGHT = (255, 228, 148, 255)  # #FFE494
HONEY_DEEP = (212, 148, 42, 255)     # #D4942A
TEAL_WAVE = (108, 196, 174, 255)     # #6CC4AE
TEAL_LIGHT = (164, 224, 206, 255)    # #A4E0CE


def _draw_four_point_star(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    outer_r: float,
    inner_r: float,
    fill: tuple[int, int, int, int],
) -> None:
    pts: list[tuple[float, float]] = []
    for i in range(8):
        angle = i * (math.pi / 4.0) - math.pi / 2.0
        r = outer_r if i % 2 == 0 else inner_r
        pts.append((cx + math.cos(angle) * r, cy + math.sin(angle) * r))
    draw.polygon(pts, fill=fill)


def _draw_cozy_fish(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    scale: float,
) -> None:
    """Draw a sleek, friendly stylized fish arching over a gentle wave."""
    # Body silhouette via smooth parametric oval/teardrop points
    body_pts: list[tuple[float, float]] = []
    steps = 64
    for i in range(steps):
        theta = (2.0 * math.pi * i) / steps
        # Gentle plump body tapering toward the right tail
        x = math.cos(theta)
        y = math.sin(theta) * (0.62 - 0.16 * x)
        # Slight cozy upward arch
        arch = -0.14 * (x * x)
        px = cx + (x * 265.0 - 30.0) * scale
        py = cy + ((y + arch) * 235.0 - 15.0) * scale
        body_pts.append((px, py))

    # Tail fin (playful forked crescent on the right)
    tail_pts = [
        (cx + 195.0 * scale, cy - 22.0 * scale),
        (cx + 345.0 * scale, cy - 135.0 * scale),
        (cx + 318.0 * scale, cy - 12.0 * scale),
        (cx + 355.0 * scale, cy + 115.0 * scale),
        (cx + 195.0 * scale, cy + 28.0 * scale),
    ]
    draw.polygon(tail_pts, fill=HONEY_DEEP)
    tail_inner = [
        (cx + 215.0 * scale, cy - 12.0 * scale),
        (cx + 316.0 * scale, cy - 92.0 * scale),
        (cx + 296.0 * scale, cy - 8.0 * scale),
        (cx + 324.0 * scale, cy + 78.0 * scale),
        (cx + 215.0 * scale, cy + 16.0 * scale),
    ]
    draw.polygon(tail_inner, fill=HONEY_GOLD)

    # Dorsal fin
    dorsal = [
        (cx - 85.0 * scale, cy - 128.0 * scale),
        (cx - 10.0 * scale, cy - 228.0 * scale),
        (cx + 92.0 * scale, cy - 178.0 * scale),
        (cx + 72.0 * scale, cy - 110.0 * scale),
    ]
    draw.polygon(dorsal, fill=HONEY_GOLD)

    # Ventral fin
    ventral = [
        (cx - 20.0 * scale, cy + 102.0 * scale),
        (cx + 48.0 * scale, cy + 168.0 * scale),
        (cx + 92.0 * scale, cy + 92.0 * scale),
    ]
    draw.polygon(ventral, fill=HONEY_DEEP)

    # Main fish body in warm ivory + golden dorsal half clipped cleanly inside body silhouette
    body_mask = Image.new("L", draw._image.size, 0)
    ImageDraw.Draw(body_mask).polygon(body_pts, fill=255)
    body_layer = Image.new("RGBA", draw._image.size, (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(body_layer)
    bdraw.polygon(body_pts, fill=IVORY)
    stripe_pts: list[tuple[float, float]] = [
        (cx - 320.0 * scale, cy - 320.0 * scale),
        (cx + 320.0 * scale, cy - 320.0 * scale),
    ]
    for i in range(40, -1, -1):
        t = i / 40.0
        x = -1.05 + 2.10 * t
        y_mid = -0.06 - 0.14 * (x * x) + 0.09 * math.sin(t * math.pi)
        stripe_pts.append((cx + (x * 265.0 - 30.0) * scale, cy + (y_mid * 235.0 - 15.0) * scale))
    stripe_layer = Image.new("RGBA", draw._image.size, (0, 0, 0, 0))
    ImageDraw.Draw(stripe_layer).polygon(stripe_pts, fill=HONEY_GOLD)
    stripe_clipped = Image.new("RGBA", draw._image.size, (0, 0, 0, 0))
    stripe_clipped.paste(stripe_layer, (0, 0), body_mask)
    body_layer.alpha_composite(stripe_clipped)
    draw._image.alpha_composite(body_layer)

    # Cozy highlight sheen along upper back
    sheen_box = (
        cx - 180.0 * scale,
        cy - 120.0 * scale,
        cx + 60.0 * scale,
        cy - 30.0 * scale,
    )
    draw.arc(sheen_box, start=200, end=330, fill=HONEY_BRIGHT, width=max(4, int(14 * scale)))

    # Gill curve
    gill_box = (
        cx - 145.0 * scale,
        cy - 88.0 * scale,
        cx - 35.0 * scale,
        cy + 65.0 * scale,
    )
    draw.arc(gill_box, start=-55, end=58, fill=COCOA_LIGHT, width=max(4, int(12 * scale)))

    # Cute expressive eye
    ex = cx - 165.0 * scale
    ey = cy - 32.0 * scale
    er = 28.0 * scale
    draw.ellipse((ex - er, ey - er, ex + er, ey + er), fill=COCOA_DARK)
    # Eye sparkle
    sr = 10.0 * scale
    draw.ellipse((ex - er * 0.42 - sr, ey - er * 0.42 - sr, ex - er * 0.42 + sr, ey - er * 0.42 + sr), fill=IVORY)

    # Soft cheek blush
    bx = cx - 122.0 * scale
    by = cy + 20.0 * scale
    draw.ellipse((bx - 22 * scale, by - 13 * scale, bx + 22 * scale, by + 13 * scale), fill=(244, 162, 134, 210))


def render_logo(size: int = 512) -> Image.Image:
    """Render the 4x supersampled PEP HUD badge logo."""
    ss = size * 4
    canvas = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    pad = int(ss * 0.045)
    radius = int(ss * 0.23)

    # Soft outer shadow
    shadow = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        (pad, pad + int(ss * 0.015), ss - pad, ss - pad + int(ss * 0.015)),
        radius=radius,
        fill=(18, 13, 10, 120),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=int(ss * 0.025)))
    canvas.alpha_composite(shadow)

    # Cozy rounded-square cocoa badge base
    draw.rounded_rectangle(
        (pad, pad, ss - pad, ss - pad),
        radius=radius,
        fill=COCOA_MID,
        outline=HONEY_GOLD,
        width=int(ss * 0.028),
    )

    # Warm radial cocoa highlight in center
    glow = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    cx = cy = ss / 2.0
    gdraw.ellipse((ss * 0.14, ss * 0.12, ss * 0.86, ss * 0.84), fill=(98, 76, 56, 135))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=int(ss * 0.09)))
    # Mask glow cleanly inside rounded rect
    mask = Image.new("L", (ss, ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (pad + int(ss * 0.016), pad + int(ss * 0.016), ss - pad - int(ss * 0.016), ss - pad - int(ss * 0.016)),
        radius=max(8, radius - int(ss * 0.016)),
        fill=255,
    )
    glow_clipped = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    glow_clipped.paste(glow, (0, 0), mask)
    canvas.alpha_composite(glow_clipped)

    draw = ImageDraw.Draw(canvas)

    # Inner compass/planet ivory ring
    ring_r = ss * 0.355
    draw.ellipse(
        (cx - ring_r, cy - ring_r, cx + ring_r, cy + ring_r),
        outline=(250, 244, 230, 88),
        width=int(ss * 0.012),
    )

    # Compass cardinal pointer diamonds (N / E / S / W)
    tick_r = ss * 0.355
    tick_len = ss * 0.044
    tick_w = ss * 0.020
    for angle_deg, is_north in ((270, True), (0, False), (90, False), (180, False)):
        ang = math.radians(angle_deg)
        tx = cx + math.cos(ang) * tick_r
        ty = cy + math.sin(ang) * tick_r
        ox = cx + math.cos(ang) * (tick_r + tick_len)
        oy = cy + math.sin(ang) * (tick_r + tick_len)
        ix = cx + math.cos(ang) * (tick_r - tick_len * 0.65)
        iy = cy + math.sin(ang) * (tick_r - tick_len * 0.65)
        px = -math.sin(ang) * tick_w
        py = math.cos(ang) * tick_w
        fill = HONEY_BRIGHT if is_north else HONEY_GOLD
        draw.polygon([(ox, oy), (tx + px, ty + py), (ix, iy), (tx - px, ty - py)], fill=fill)

    # Subtle gentle teal wave arc at the lower curve with rounded caps
    wave_y = cy + ss * 0.170
    wave_pts: list[tuple[float, float]] = []
    for i in range(41):
        t = i / 40.0
        wx = cx - ss * 0.25 + t * ss * 0.50
        wy = wave_y + math.sin(t * math.pi * 2.4 - 0.4) * (ss * 0.020)
        wave_pts.append((wx, wy))
    w1 = int(ss * 0.026)
    draw.line(wave_pts, fill=TEAL_WAVE, width=w1, joint="curve")
    for px, py in (wave_pts[0], wave_pts[-1]):
        draw.ellipse((px - w1 / 2, py - w1 / 2, px + w1 / 2, py + w1 / 2), fill=TEAL_WAVE)

    wave2_pts = [(x, y + ss * 0.056) for x, y in wave_pts[7:-7]]
    w2 = int(ss * 0.017)
    draw.line(wave2_pts, fill=TEAL_LIGHT, width=w2, joint="curve")
    for px, py in (wave2_pts[0], wave2_pts[-1]):
        draw.ellipse((px - w2 / 2, py - w2 / 2, px + w2 / 2, py + w2 / 2), fill=TEAL_LIGHT)

    # Stylized Petit Planet cozy fish centered in the compass ring
    _draw_cozy_fish(draw, cx - ss * 0.015, cy - ss * 0.038, scale=(ss / 1024.0) * 0.85)

    # Sparkle stars (Petit Planet signature cozy starlight)
    _draw_four_point_star(draw, cx + ss * 0.240, cy - ss * 0.240, ss * 0.072, ss * 0.022, HONEY_BRIGHT)
    _draw_four_point_star(draw, cx - ss * 0.255, cy - ss * 0.205, ss * 0.042, ss * 0.013, IVORY)
    _draw_four_point_star(draw, cx - ss * 0.235, cy + ss * 0.215, ss * 0.036, ss * 0.011, HONEY_GOLD)

    # Small glowing star dot (well clear of the tail fin)
    dot_r = ss * 0.014
    dx, dy = cx + ss * 0.140, cy - ss * 0.275
    draw.ellipse((dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r), fill=IVORY_SOFT)

    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def save_multi_res_ico(master: Image.Image, output_path: Path, sizes: tuple[int, ...] = ICO_SIZES) -> None:
    """Write a true multi-resolution Windows ICO containing PNG-encoded frames."""
    frames: list[tuple[int, bytes]] = []
    import io
    for dim in sizes:
        resized = master.resize((dim, dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, format="PNG", optimize=True)
        frames.append((dim, buf.getvalue()))

    # ICO header: reserved(2)=0, type(2)=1 (icon), count(2)
    header = struct.pack("<HHH", 0, 1, len(frames))
    directory = bytearray()
    offset = 6 + 16 * len(frames)
    image_data = bytearray()
    for dim, png_bytes in frames:
        w = 0 if dim >= 256 else dim
        h = 0 if dim >= 256 else dim
        directory.extend(struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(png_bytes), offset))
        image_data.extend(png_bytes)
        offset += len(png_bytes)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(header + bytes(directory) + bytes(image_data))


def main() -> int:
    BRANDING_DIR.mkdir(parents=True, exist_ok=True)
    logo = render_logo(512)
    png_path = BRANDING_DIR / "pep-hud-logo.png"
    ico_path = BRANDING_DIR / "pep-hud.ico"
    logo.save(png_path, format="PNG", optimize=True)
    save_multi_res_ico(logo, ico_path, ICO_SIZES)
    print(f"Generated {png_path} ({png_path.stat().st_size} bytes)")
    print(f"Generated {ico_path} ({ico_path.stat().st_size} bytes, sizes={ICO_SIZES})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
