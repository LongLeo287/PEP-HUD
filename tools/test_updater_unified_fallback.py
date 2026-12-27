# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit tests for forward-compatible unified portable fallback in updater.match_edition_asset."""

from __future__ import annotations

import tkinter as tk
import unittest
from unittest import mock

from fishing_intelligence.manager_window import _build_ui_primitives, resolve_manager_palette
from fishing_intelligence.updater import UNIFIED_ASSET_SUFFIX, match_edition_asset


class UpdaterUnifiedFallbackTests(unittest.TestCase):
    def test_dual_edition_release_matches_exact_edition_zip(self) -> None:
        assets = [
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.3/SHA256SUMS.txt",
                "size": 256,
            },
            {
                "name": "PEP-HUD-v1.0.3-win64-latin-portable.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.3/PEP-HUD-v1.0.3-win64-latin-portable.zip",
                "size": 100_000_000,
            },
            {
                "name": "PEP-HUD-v1.0.3-win64-cjk-portable.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.3/PEP-HUD-v1.0.3-win64-cjk-portable.zip",
                "size": 135_000_000,
            },
            {
                "name": "PEP-HUD-v1.0.3-win64-portable.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.3/PEP-HUD-v1.0.3-win64-portable.zip",
                "size": 102_000_000,
            },
        ]
        latin = match_edition_asset(assets, "latin")
        cjk = match_edition_asset(assets, "cjk")
        self.assertIsNotNone(latin)
        self.assertIsNotNone(cjk)
        self.assertEqual(latin.name, "PEP-HUD-v1.0.3-win64-latin-portable.zip")
        self.assertEqual(cjk.name, "PEP-HUD-v1.0.3-win64-cjk-portable.zip")

    def test_unified_v104_release_fallback_for_both_editions_and_ignores_lang_packs(self) -> None:
        self.assertEqual(UNIFIED_ASSET_SUFFIX, "-win64-portable.zip")
        assets = [
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/SHA256SUMS.txt",
                "size": 256,
            },
            {
                "name": "pep-hud-lang-cjk-win64-portable.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/pep-hud-lang-cjk-win64-portable.zip",
                "size": 24_000_000,
            },
            {
                "name": "pep-hud-lang-ja.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/pep-hud-lang-ja.zip",
                "size": 24_000_000,
            },
            {
                "name": "PEP-HUD-v1.0.4-win64-portable.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/PEP-HUD-v1.0.4-win64-portable.zip",
                "size": 98_000_000,
            },
        ]
        latin = match_edition_asset(assets, "latin")
        cjk = match_edition_asset(assets, "cjk")
        self.assertIsNotNone(latin)
        self.assertIsNotNone(cjk)
        self.assertEqual(latin.name, "PEP-HUD-v1.0.4-win64-portable.zip")
        self.assertEqual(cjk.name, "PEP-HUD-v1.0.4-win64-portable.zip")

    def test_lang_pack_only_release_fails_closed(self) -> None:
        assets = [
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/SHA256SUMS.txt",
                "size": 128,
            },
            {
                "name": "pep-hud-lang-cjk-win64-portable.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/pep-hud-lang-cjk-win64-portable.zip",
                "size": 24_000_000,
            },
        ]
        self.assertIsNone(match_edition_asset(assets, "latin"))
        self.assertIsNone(match_edition_asset(assets, "cjk"))


class CozyDropdownPopupDirectionAndScrollbarTests(unittest.TestCase):
    def test_short_dialog_opens_downward_using_rcwork_and_uses_slim_canvas_scrollbar(self) -> None:
        root = tk.Tk()
        root.withdraw()
        try:
            ui = _build_ui_primitives(tk)
            pal = resolve_manager_palette("dark")
            # Short Onboarding-like dialog centered slightly below monitor midpoint
            dlg = tk.Toplevel(root)
            dlg.geometry("480x320+400+360")
            var = tk.StringVar(value="Tiếng Việt (vi)")
            values = tuple(f"Lang {i}" for i in range(1, 10))
            dd = ui["CozyDropdown"](
                dlg,
                textvariable=var,
                values=values,
                palette=pal,
                parent_bg=pal.card_bg,
                width=360,
                height=36,
            )
            dd.pack(padx=20, pady=(180, 20))
            dlg.update()

            # Simulate 1920x1040 monitor work area rcWork where dialog bottom is tight
            # (~100px below dropdown inside dialog) but monitor has >400px below!
            with mock.patch.object(dd, "_popup_work_area", return_value=(0, 0, 1920, 1040)):
                dd._toggle_popup()
                pop = dd._popup
                self.assertIsNotNone(pop)
                try:
                    self.assertFalse(pop._dropdown_opened_upward)
                    self.assertTrue(pop._dropdown_scrollable)
                    self.assertIsInstance(pop._dropdown_scrollbar, tk.Canvas)
                    self.assertEqual(pop._dropdown_scrollbar.cget("bg"), pal.popup_bg)
                finally:
                    dd._close_popup()
            dlg.destroy()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
