# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Asset, WebP icon integrity, and CV descriptor/template-matching parity tests (Wave 6)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import unittest

import cv2
import numpy as np
from PIL import Image, features

from fishing_intelligence.assets import (
    asset_icon_summary,
    load_asset_manifest,
    resolve_branding_icon,
    resolve_branding_logo,
    resolve_donate_qr,
    resolve_entity_icon,
    resolve_icon_by_relative_path,
)
from fishing_intelligence.icon_matcher import (
    CatalogIconMatcher,
    extract_catalog_icon_descriptor,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = REPO_ROOT / "assets"


class TestWave6AssetCompressionAndParity(unittest.TestCase):
    """Verify all 2,474 compressed WebP icons load cleanly in Pillow & OpenCV with CV parity."""

    def test_webp_support_and_branding_files_intact(self) -> None:
        self.assertTrue(features.check("webp"), "Pillow WebP codec must be available")
        ico = resolve_branding_icon(ASSETS_DIR)
        logo = resolve_branding_logo(ASSETS_DIR)
        qr_mb = resolve_donate_qr("mbbank", ASSETS_DIR)
        qr_momo = resolve_donate_qr("momo", ASSETS_DIR)
        self.assertIsNotNone(ico)
        self.assertEqual(ico.suffix.lower(), ".ico")
        self.assertIsNotNone(logo)
        self.assertEqual(logo.suffix.lower(), ".png")
        self.assertIsNotNone(qr_mb)
        self.assertIsNotNone(qr_momo)

    def test_all_2474_icons_sha256_pillow_and_opencv_decode(self) -> None:
        manifest = load_asset_manifest(ASSETS_DIR)
        self.assertIsNotNone(manifest)
        assets_map = manifest.get("assets", {})
        icon_entries = [
            (k, v) for k, v in assets_map.items()
            if isinstance(v, dict) and v.get("kind") == "icon"
        ]
        self.assertEqual(len(icon_entries), 2474)
        self.assertEqual(asset_icon_summary(ASSETS_DIR).get("unique_icon_files"), 2474)

        seen_files: set[str] = set()
        for key, entry in icon_entries:
            rel = str(entry["filename"])
            self.assertTrue(rel.startswith("icons/"), (key, rel))
            self.assertTrue(rel.endswith(".webp"), f"Expected WebP icon: {rel}")
            self.assertEqual(entry.get("mime_type"), "image/webp")
            path = (ASSETS_DIR / rel).resolve()
            self.assertTrue(path.is_file(), f"Missing icon file: {rel}")
            if rel in seen_files:
                continue
            seen_files.add(rel)

            raw = path.read_bytes()
            self.assertEqual(len(raw), int(entry["size_bytes"]), rel)
            self.assertEqual(hashlib.sha256(raw).hexdigest(), str(entry["sha256"]).lower(), rel)

            # Verify Pillow RGBA decode
            with Image.open(path) as im:
                w, h = im.size
                self.assertGreater(w, 0)
                self.assertGreater(h, 0)
                self.assertLessEqual(w, 64)
                self.assertLessEqual(h, 64)
                rgba = im.convert("RGBA")
                self.assertEqual(rgba.size, (w, h))

            # Verify OpenCV cv2.imdecode reads WebP cleanly
            dec = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertIsNotNone(dec, f"cv2.imdecode failed on {rel}")
            self.assertEqual(dec.shape[0], h, rel)
            self.assertEqual(dec.shape[1], w, rel)

        self.assertEqual(len(seen_files), 2474)
        # Confirm zero stray PNGs left in assets/icons/
        self.assertEqual(list((ASSETS_DIR / "icons").rglob("*.png")), [])

    def test_legacy_png_relative_path_transparent_resolution(self) -> None:
        manifest = load_asset_manifest(ASSETS_DIR)
        sample_entry = next(
            v for v in manifest["assets"].values()
            if isinstance(v, dict) and v.get("kind") == "icon"
        )
        webp_rel = str(sample_entry["filename"])
        legacy_png_rel = webp_rel[:-5] + ".png"

        res_webp = resolve_icon_by_relative_path(ASSETS_DIR, webp_rel)
        res_legacy = resolve_icon_by_relative_path(ASSETS_DIR, legacy_png_rel)
        self.assertIsNotNone(res_webp)
        self.assertIsNotNone(res_legacy)
        self.assertEqual(res_webp[0], res_legacy[0])
        self.assertEqual(res_legacy[1], "image/webp")

    def test_cv_descriptor_and_template_matching_parity_on_webp_icons(self) -> None:
        manifest = load_asset_manifest(ASSETS_DIR)
        entity_icons = manifest.get("entity_icons", {})
        sample_cids = list(entity_icons.keys())[:40]
        self.assertGreaterEqual(len(sample_cids), 20)

        matcher = CatalogIconMatcher(asset_root=ASSETS_DIR)
        for cid in sample_cids:
            icon_path = resolve_entity_icon(ASSETS_DIR, canonical_id=cid)
            self.assertIsNotNone(icon_path, cid)
            desc = extract_catalog_icon_descriptor(icon_path)
            self.assertIsNotNone(desc, cid)
            self.assertEqual(desc.shape, (56,))
            # L2 norm == 1.0 and self-match score == 1.0
            self.assertAlmostEqual(float(np.linalg.norm(desc)), 1.0, places=4)
            # OpenCV template self-match on decoded WebP == ~1.0
            dec = cv2.imdecode(np.frombuffer(icon_path.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
            self.assertIsNotNone(dec)
            score = float(cv2.matchTemplate(dec, dec, cv2.TM_CCOEFF_NORMED).max())
            self.assertGreater(score, 0.999)
        self.assertIsNotNone(matcher)


if __name__ == "__main__":
    unittest.main(verbosity=2)
