# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the official PEP HUD Logo A1 branding assets (512x512 PNG + multi-res ICO).

Logo A1 is the official PEP HUD emblem (sea-wave planet + golden star + Saturn ring +
sprout crest). Run with ``--source <master-image>`` to extract a zero-white-halo RGBA
master from a flat-white high-res raster source, or run with no arguments to rebuild
``assets/branding/pep-hud.ico`` from the committed ``assets/branding/pep-hud-logo.png``
and synchronize SHA-256 hashes in ``assets/manifest.json``.
"""

from __future__ import annotations

import argparse
from collections import deque
import hashlib
import io
import json
from pathlib import Path
import struct

from PIL import Image, ImageFilter


ROOT = Path(__file__).resolve().parent.parent
BRANDING_DIR = ROOT / "assets" / "branding"
MANIFEST_PATH = ROOT / "assets" / "manifest.json"
ICO_SIZES: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)


def extract_logo_from_white_bg(source: Image.Image) -> Image.Image:
    """Extract a crisp, zero-white-halo RGBA emblem from a flat-white RGB master.

    Removes exterior white background and dark-outline-enclosed interior ring holes,
    computes continuous anti-aliased alpha along the outer dark outline, and
    decontaminates semi-transparent edge RGB toward the true dark espresso outline so
    no white fringe appears on dark taskbars or dark themes.
    """
    import numpy as np

    rgb = np.array(source.convert("RGB"), dtype=np.float32)
    h, w, _ = rgb.shape

    near_white = (rgb.min(axis=2) >= 236.0) & ((rgb.max(axis=2) - rgb.min(axis=2)) <= 18.0)
    visited = np.zeros((h, w), dtype=bool)
    bg_seed = np.zeros((h, w), dtype=bool)

    for y in range(h):
        for x in range(w):
            if not near_white[y, x] or visited[y, x]:
                continue
            q: deque[tuple[int, int]] = deque([(y, x)])
            visited[y, x] = True
            pixels: list[tuple[int, int]] = []
            touches_border = False
            while q:
                cy, cx = q.popleft()
                pixels.append((cy, cx))
                if cy == 0 or cy == h - 1 or cx == 0 or cx == w - 1:
                    touches_border = True
                for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                    if 0 <= ny < h and 0 <= nx < w and near_white[ny, nx] and not visited[ny, nx]:
                        visited[ny, nx] = True
                        q.append((ny, nx))
            if touches_border:
                for py, px in pixels:
                    bg_seed[py, px] = True
            elif len(pixels) >= 120:
                ys = np.array([p[0] for p in pixels])
                xs = np.array([p[1] for p in pixels])
                mean_min = float(rgb[ys, xs].min(axis=1).mean())
                comp_mask = np.zeros((h, w), dtype=bool)
                comp_mask[ys, xs] = True
                dil = np.array(
                    Image.fromarray((comp_mask * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(11))
                ) > 0
                ring = dil & (~comp_mask) & (~near_white)
                ring_lum = float(rgb[ring].mean()) if ring.any() else 255.0
                # Enclosed pure-white gaps bordered by dark outline (e.g. Saturn ring holes)
                if mean_min >= 248.0 and ring_lum < 150.0:
                    for py, px in pixels:
                        bg_seed[py, px] = True

    bg_u8 = (bg_seed * 255).astype(np.uint8)
    dil2 = np.array(Image.fromarray(bg_u8).filter(ImageFilter.MaxFilter(7))) > 0
    dil3 = np.array(Image.fromarray(bg_u8).filter(ImageFilter.MaxFilter(11))) > 0
    fringe = dil2 & (~bg_seed)

    outline_sample = dil3 & (~dil2) & (rgb.mean(axis=2) < 120.0)
    f_outline = (
        np.median(rgb[outline_sample], axis=0)
        if outline_sample.any()
        else np.array([76.0, 52.0, 36.0], dtype=np.float32)
    )

    alpha = np.ones((h, w), dtype=np.float32)
    alpha[bg_seed] = 0.0
    out_rgb = rgb.copy()

    vec_wf = 255.0 - f_outline
    denom = float(np.dot(vec_wf, vec_wf))
    fy, fx = np.nonzero(fringe)
    c_fringe = rgb[fy, fx]
    proj_alpha = np.clip(np.sum((255.0 - c_fringe) * vec_wf[None, :], axis=1) / denom, 0.0, 1.0)
    proj_alpha = np.where(proj_alpha < 0.04, 0.0, np.where(proj_alpha > 0.96, 1.0, proj_alpha))
    alpha[fy, fx] = proj_alpha

    semi_idx = (proj_alpha > 0.0) & (proj_alpha < 1.0)
    a_semi = proj_alpha[semi_idx][:, None]
    unmixed = np.clip((c_fringe[semi_idx] - (1.0 - a_semi) * 255.0) / np.maximum(a_semi, 0.15), 0.0, 255.0)
    w_lock = np.clip((a_semi - 0.15) / 0.65, 0.0, 1.0)
    clean_fg = np.minimum(w_lock * unmixed + (1.0 - w_lock) * f_outline[None, :], f_outline[None, :] + 35.0)
    out_rgb[fy[semi_idx], fx[semi_idx]] = clean_fg
    out_rgb[bg_seed] = f_outline
    out_rgb[fy[proj_alpha == 0.0], fx[proj_alpha == 0.0]] = f_outline

    rgba = np.dstack(
        [
            np.clip(np.round(out_rgb), 0, 255).astype(np.uint8),
            np.clip(np.round(alpha * 255.0), 0, 255).astype(np.uint8),
        ]
    )
    return Image.fromarray(rgba, mode="RGBA")


def _tight_crop_rgba(master: Image.Image, alpha_threshold: int = 16) -> Image.Image:
    rgba = master.convert("RGBA")
    alpha = rgba.getchannel("A")
    mask = alpha.point(lambda a: 255 if a >= alpha_threshold else 0)
    bbox = mask.getbbox()
    if bbox is None:
        return rgba
    return rgba.crop(bbox)


def render_framed_icon(
    cropped: Image.Image,
    target_size: int,
    *,
    pad_frac: float = 0.04,
    sharpen_small: bool = False,
) -> Image.Image:
    """Center-fit a tight RGBA emblem onto a transparent square canvas."""
    inner = max(1, int(round(target_size * (1.0 - 2.0 * pad_frac))))
    scale = min(inner / max(1, cropped.width), inner / max(1, cropped.height))
    nw = max(1, int(round(cropped.width * scale)))
    nh = max(1, int(round(cropped.height * scale)))
    resized = cropped.resize((nw, nh), Image.Resampling.LANCZOS)
    if sharpen_small:
        r, g, b, a = resized.split()
        rgb_sharp = Image.merge("RGB", (r, g, b)).filter(
            ImageFilter.UnsharpMask(radius=0.8, percent=95, threshold=3)
        )
        sr, sg, sb = rgb_sharp.split()
        resized = Image.merge("RGBA", (sr, sg, sb, a))
    canvas = Image.new("RGBA", (target_size, target_size), (0, 0, 0, 0))
    canvas.paste(resized, ((target_size - nw) // 2, (target_size - nh) // 2))
    return canvas


def save_multi_res_ico(
    master: Image.Image,
    output_path: Path,
    sizes: tuple[int, ...] = ICO_SIZES,
) -> None:
    """Write a true multi-resolution Windows ICO containing PNG-encoded frames."""
    cropped = _tight_crop_rgba(master)
    frames: list[tuple[int, bytes]] = []
    for dim in sizes:
        if dim <= 24:
            frame = render_framed_icon(cropped, dim, pad_frac=0.0, sharpen_small=True)
        elif dim <= 32:
            frame = render_framed_icon(cropped, dim, pad_frac=0.015, sharpen_small=True)
        elif dim <= 64:
            frame = render_framed_icon(cropped, dim, pad_frac=0.03, sharpen_small=False)
        else:
            frame = render_framed_icon(cropped, dim, pad_frac=0.04, sharpen_small=False)
        buf = io.BytesIO()
        frame.save(buf, format="PNG", optimize=True)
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


def sync_branding_manifest(png_path: Path, ico_path: Path) -> None:
    """Update SHA-256 and size_bytes for branding_logo and branding_ico in assets/manifest.json."""
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assets = manifest.setdefault("assets", {})
    for key, path, mime, note in (
        (
            "branding_logo",
            png_path,
            "image/png",
            "PEP HUD official Logo A1 application emblem (512x512 RGBA, Copyright (c) 2026 LongLeo).",
        ),
        (
            "branding_ico",
            ico_path,
            "image/x-icon",
            "PEP HUD official Logo A1 multi-resolution Windows icon (16..256px, Copyright (c) 2026 LongLeo).",
        ),
    ):
        raw = path.read_bytes()
        entry = assets.get(key)
        if not isinstance(entry, dict):
            entry = {}
            assets[key] = entry
        entry["filename"] = f"branding/{path.name}"
        entry["kind"] = "branding"
        entry["mime_type"] = mime
        entry["sha256"] = hashlib.sha256(raw).hexdigest()
        entry["size_bytes"] = len(raw)
        entry["license"] = "AGPL-3.0-or-later"
        entry["provenance_note"] = note
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build PEP HUD Logo A1 PNG/ICO assets and sync manifest.")
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="Optional high-res raster source image (flat white background or RGBA).",
    )
    args = parser.parse_args(argv)

    BRANDING_DIR.mkdir(parents=True, exist_ok=True)
    png_path = BRANDING_DIR / "pep-hud-logo.png"
    ico_path = BRANDING_DIR / "pep-hud.ico"

    if args.source is not None:
        with Image.open(args.source) as raw:
            if raw.mode in ("RGBA", "LA") and raw.convert("RGBA").getchannel("A").getextrema()[0] < 250:
                master = raw.convert("RGBA")
            else:
                master = extract_logo_from_white_bg(raw)
        cropped = _tight_crop_rgba(master)
        logo_512 = render_framed_icon(cropped, 512, pad_frac=0.04, sharpen_small=False)
        logo_512.save(png_path, format="PNG", optimize=True)
        save_multi_res_ico(master, ico_path, ICO_SIZES)
    else:
        if not png_path.is_file():
            raise FileNotFoundError(f"Canonical logo missing: {png_path}")
        with Image.open(png_path) as existing:
            master = existing.convert("RGBA")
        save_multi_res_ico(master, ico_path, ICO_SIZES)

    sync_branding_manifest(png_path, ico_path)
    print(f"Updated {png_path} ({png_path.stat().st_size} bytes)")
    print(f"Updated {ico_path} ({ico_path.stat().st_size} bytes, sizes={ICO_SIZES})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
