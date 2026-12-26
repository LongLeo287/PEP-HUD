# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused regression tests for Settings UX polish, scroll routing, HUD & Overlay IA, and Win32 restore repaint."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from fishing_intelligence.i18n import (
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    t,
    validate_all_locale_packs,
)
from fishing_intelligence.onboarding import complete_onboarding
from fishing_intelligence.overlay_settings import STATUS_GATHER_CATEGORY_KEYS
from fishing_intelligence.settings_ia import (
    SETTINGS_SECTIONS,
    SETTINGS_SECTION_BY_KEY,
    build_section_search_corpus,
    filter_settings_sections,
)


class TestSettingsUnifiedHudOverlayIAAndLocales(unittest.TestCase):
    def test_hud_overlay_merges_overlay_controls_and_row3_without_duplicate_nav_item(self) -> None:
        keys = [spec.key for spec in SETTINGS_SECTIONS]
        self.assertIn("general", keys)
        self.assertIn("hud_overlay", keys)
        self.assertNotIn("row3", keys)
        self.assertEqual(SETTINGS_SECTION_BY_KEY["hud_overlay"].group, "overlay")

        corpus_vi = build_section_search_corpus(lambda k: t(k, "vi"))
        # General stays focused on Language & Theme; HUD/OBS/Row3 resolve to hud_overlay
        res_obs = filter_settings_sections("OBS", corpus_vi)
        self.assertIn("hud_overlay", res_obs.matched_sections)
        self.assertNotIn("general", res_obs.matched_sections)

        res_row3 = filter_settings_sections("Hàng 3", corpus_vi)
        self.assertIn("hud_overlay", res_row3.matched_sections)

        res_streamer = filter_settings_sections("Streamer", corpus_vi)
        self.assertIn("hud_overlay", res_streamer.matched_sections)

        res_theme = filter_settings_sections("Giao diện", corpus_vi)
        self.assertIn("general", res_theme.matched_sections)

    def test_all_15_locales_have_hud_overlay_keys_and_parity(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        en = load_locale_strings("en")
        required = (
            "settings.nav_hud_overlay",
            "settings.section_hud_overlay",
            "settings.subtitle_hud_overlay",
            "settings.subtitle_general",
        )
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            for key in required:
                self.assertIn(key, strings, f"Missing {key} in {code}")
                self.assertTrue(strings[key].strip(), f"Blank {key} in {code}")
                if code != "vi":
                    self.assertEqual(strings[key], en[key], f"Mismatch for {key} in {code}")
        self.assertEqual(t("settings.nav_hud_overlay", "vi"), "HUD & Overlay")
        self.assertEqual(t("settings.nav_hud_overlay", "en"), "HUD & Overlay")


class TestManagerWindowSettingsScrollAndRestore(unittest.TestCase):
    def _require_tk(self) -> None:
        try:
            import tkinter as tk

            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

    def test_settings_mousewheel_scroll_tab_reset_hud_merge_and_restore_repaint(self) -> None:
        self._require_tk()
        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            complete_onboarding(d, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.root.update()
                app.notebook.select(2)
                app.root.update()

                # 1) Unified HUD & Overlay tab contains both overlay controls & 10 Row 3 chips; no row3 sidebar item
                self.assertNotIn("row3", app._settings_nav_rows)
                self.assertIn("hud_overlay", app._settings_nav_rows)
                app.select_settings_section("row3")  # legacy alias routes cleanly to hud_overlay
                self.assertEqual(app._active_settings_section, "hud_overlay")
                app.root.update()

                hud_panel = app._settings_panels["hud_overlay"]
                self.assertTrue(app._widget_is_descendant(app.opacity_scale, hud_panel))
                self.assertTrue(app._widget_is_descendant(app.exclude_capture_toggle, hud_panel))
                self.assertTrue(app._widget_is_descendant(app.streamer_mode_toggle, hud_panel))
                self.assertTrue(app._widget_is_descendant(app.status_auto_hide_combo, hud_panel))
                self.assertTrue(app._widget_is_descendant(app.row3_toggle, hud_panel))
                self.assertTrue(app._widget_is_descendant(app.row3_auto_hide_combo, hud_panel))
                self.assertEqual(set(app._gather_pills.keys()), set(STATUS_GATHER_CATEGORY_KEYS))

                # 2) Auto-collapse dropdown is never squished into "Tắt..."
                self.assertGreaterEqual(app.status_auto_hide_combo.winfo_width(), 180)
                self.assertGreaterEqual(app.row3_auto_hide_combo.winfo_width(), 160)

                # 3) MouseWheel routing from a deep descendant scrolls HUD & Overlay cleanly and clamps [0, 1]
                app.window.geometry("980x620")
                app.root.update()
                app._refresh_settings_scrollregion(reset_top=True)
                self.assertEqual(app._settings_right_canvas.yview()[0], 0.0)
                if app._settings_right_host.winfo_reqheight() > app._settings_right_canvas.winfo_height():
                    down_ev = SimpleNamespace(
                        widget=app.opacity_scale,
                        delta=-240,
                        num=0,
                        x_root=app.opacity_scale.winfo_rootx() + 5,
                        y_root=app.opacity_scale.winfo_rooty() + 5,
                    )
                    res = app._on_settings_mousewheel(down_ev)
                    self.assertEqual(res, "break")
                    after_down = app._settings_right_canvas.yview()[0]
                    self.assertGreater(after_down, 0.0)
                    self.assertLessEqual(after_down, 1.0)

                    # Scroll far up clamps cleanly back to 0.0
                    up_ev = SimpleNamespace(
                        widget=app.row3_toggle,
                        delta=2400,
                        num=0,
                        x_root=app.row3_toggle.winfo_rootx() + 5,
                        y_root=app.row3_toggle.winfo_rooty() + 5,
                    )
                    app._on_settings_mousewheel(up_ev)
                    self.assertEqual(app._settings_right_canvas.yview()[0], 0.0)

                # 4) Switching to farm_goal resets scroll to 0.0 with (0, 0) anchor and zero top gap
                app.select_settings_section("farm_goal")
                app.root.update()
                self.assertEqual(app._settings_right_canvas.yview()[0], 0.0)
                self.assertEqual(app._settings_right_canvas.coords(app._settings_window_id), [0.0, 0.0])
                self.assertEqual(app._settings_panels["farm_goal"].winfo_y(), 0)

                # 5) Cleanup status label stays unmapped when empty (no hollow bottom gap), maps when non-empty
                app.select_settings_section("cleanup")
                app.root.update()
                self.assertEqual(app._cleanup_status_lbl.winfo_manager(), "")
                app._cleanup_status_var.set("Cleaned 0 files")
                app.root.update()
                self.assertEqual(app._cleanup_status_lbl.winfo_manager(), "pack")
                app._cleanup_status_var.set("")
                app.root.update()
                self.assertEqual(app._cleanup_status_lbl.winfo_manager(), "")

                # 6) Hide -> show and minimize -> map restore path runs cleanly and preserves Win32 chrome
                app.hide_to_tray()
                self.assertEqual(app._restore_repaint_jobs, [])
                app.show_window()
                app.root.update()
                self.assertFalse(app._hidden_to_tray)

                if os.name == "nt":
                    import ctypes
                    from fishing_intelligence.manager_window import (
                        _FRAMELESS_WNDPROC_HOOKS,
                        _GWL_STYLE,
                        _WS_CAPTION,
                        _WS_THICKFRAME,
                        _resolve_win32_frame_hwnd,
                    )

                    hwnd = _resolve_win32_frame_hwnd(app.window)
                    self.assertGreater(hwnd, 0)
                    self.assertIn(hwnd, _FRAMELESS_WNDPROC_HOOKS)
                    style = int(ctypes.WinDLL("user32", use_last_error=True).GetWindowLongW(hwnd, _GWL_STYLE))
                    self.assertNotEqual(style & _WS_CAPTION, 0)
                    self.assertNotEqual(style & _WS_THICKFRAME, 0)

                app._on_window_map(SimpleNamespace(widget=app.window))
                app.root.update()
            finally:
                app.exit_application(stop_running_overlay=False)
                self.assertEqual(app._restore_repaint_jobs, [])


if __name__ == "__main__":
    unittest.main()
