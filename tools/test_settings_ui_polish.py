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

    def test_donate_dialog_centered_no_flash_chrome_qr_refs_and_missing_fallback(self) -> None:
        self._require_tk()
        from unittest.mock import patch
        import fishing_intelligence.manager_window as mw
        from fishing_intelligence.manager_window import (
            PepHudManagerWindow,
            _center_geometry_over_parent,
            _monitor_work_area_for_window,
        )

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
                app.window.lower()
                app.root.update()
                dlg = app.open_donate_dialog()
                dlg.lower()
                dlg.update()

                # 1) Title convention & centered geometry inside monitor work area (never (0, 0))
                self.assertEqual(dlg.title(), "PEP HUD")
                wa_l, wa_t, wa_r, wa_b = _monitor_work_area_for_window(app.window)
                geom = dlg.geometry()
                self.assertNotIn("+0+0", geom)
                gx, gy = dlg.winfo_x(), dlg.winfo_y()
                gw, gh = dlg.winfo_width(), dlg.winfo_height()
                self.assertGreaterEqual(gx, wa_l)
                self.assertGreaterEqual(gy, wa_t)
                self.assertLessEqual(gx + gw, wa_r + 24)
                self.assertLessEqual(gy + gh, wa_b + 60)

                # 2) Both QR PhotoImage refs stay alive on app & dialog with expected dimensions
                self.assertEqual(len(app._donate_qr_photos), 2)
                self.assertEqual(len(getattr(dlg, "_donate_qr_photos", [])), 2)
                for ph in dlg._donate_qr_photos:
                    self.assertGreaterEqual(ph.width(), 200)
                    self.assertGreaterEqual(ph.height(), 200)

                # 3) Win32 chrome stripped min/max boxes & bound Logo A1 HICONs
                if os.name == "nt":
                    import ctypes
                    from fishing_intelligence.manager_window import (
                        _GWL_STYLE,
                        _WS_MAXIMIZEBOX,
                        _WS_MINIMIZEBOX,
                        _resolve_win32_frame_hwnd,
                    )

                    hwnd = _resolve_win32_frame_hwnd(dlg)
                    self.assertGreater(hwnd, 0)
                    style = int(ctypes.WinDLL("user32", use_last_error=True).GetWindowLongW(hwnd, _GWL_STYLE))
                    self.assertEqual(style & _WS_MAXIMIZEBOX, 0)
                    self.assertEqual(style & _WS_MINIMIZEBOX, 0)
                    self.assertTrue(getattr(dlg, "_win32_hicons", None))

                # 4) Negative-coordinate secondary monitor clamping works cleanly
                with patch.object(mw, "_monitor_work_area_for_window", return_value=(-1920, 0, 0, 1040)):
                    dw, dh, nx, ny = _center_geometry_over_parent(dlg, None, 540, 410)
                    self.assertGreaterEqual(nx, -1912)
                    self.assertLessEqual(nx + dw, -8)
                    self.assertGreaterEqual(ny, 8)
                    self.assertLessEqual(ny + dh, 1032)

                app._close_donate_dialog()
                self.assertEqual(len(app._donate_qr_photos), 0)

                # 5) Missing QR assets degrade gracefully with explicit readable text (never empty boxes)
                with patch.object(mw, "resolve_donate_qr", return_value=None):
                    dlg_missing = app.open_donate_dialog()
                    dlg_missing.lower()
                    dlg_missing.update()
                    self.assertEqual(len(app._donate_qr_photos), 0)
                    texts: list[str] = []

                    def _collect_labels(w):
                        for ch in w.winfo_children():
                            if ch.winfo_class() == "Label":
                                texts.append(str(ch.cget("text")))
                            _collect_labels(ch)

                    _collect_labels(dlg_missing)
                    self.assertTrue(
                        any("GitHub #support" in txt for txt in texts),
                        f"Expected honest fallback message when QR missing, got: {texts}",
                    )
                    app._close_donate_dialog()
            finally:
                app.exit_application(stop_running_overlay=False)


class TestZeroFlickerInPlaceUpdatesAndOrdersUX(unittest.TestCase):
    def _require_tk(self) -> None:
        try:
            import tkinter as tk

            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

    def test_settings_toggles_dropdowns_theme_and_hide_restore_cause_zero_rebuilds(self) -> None:
        self._require_tk()
        import tkinter as tk
        from unittest.mock import patch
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
                app.window.lower()
                app.notebook.select(2)
                app.select_settings_section("hud_overlay")
                app.root.update()

                # Capture live widget identities before interactions
                orig_opacity = app.opacity_scale
                orig_excl = app.exclude_capture_toggle
                orig_streamer = app.streamer_mode_toggle
                orig_row3 = app.row3_toggle
                orig_combo = app.status_auto_hide_combo
                orig_orders_btn = app.orders_add_btn

                # Title-only self-explanatory settings do NOT instantiate redundant hint labels
                for removed_attr in (
                    "_app_lang_hint_lbl",
                    "_theme_hint_lbl",
                    "_opacity_hint_lbl",
                    "_status_auto_hide_hint_lbl",
                    "_row3_hint_lbl",
                    "_row3_auto_hide_hint_lbl",
                    "_farm_rate_hint_lbl",
                    "_farm_goal_btn_hint_lbl",
                    "_session_goal_hint_lbl",
                    "_data_folder_hint_lbl",
                    "_start_windows_hint_lbl",
                ):
                    self.assertFalse(hasattr(app, removed_attr), f"Redundant hint label should be removed: {removed_attr}")

                destroyed_widgets: list[str] = []
                orig_destroy = tk.Misc.destroy

                def _tracking_destroy(widget_self):
                    if widget_self is not app._tray_popup._top:
                        destroyed_widgets.append(str(widget_self))
                    return orig_destroy(widget_self)

                with patch.object(tk.Misc, "destroy", _tracking_destroy):
                    # 1) Toggling switches performs 0 widget destructions
                    app.exclude_capture_toggle._toggle()
                    app.row3_toggle._toggle()
                    app.farm_rate_toggle._toggle()
                    app.streamer_mode_toggle._toggle()
                    app.streamer_mode_toggle._toggle()

                    # 2) Changing dropdowns performs 0 widget destructions
                    vals = app.status_auto_hide_combo.cget("values")
                    self.assertGreaterEqual(len(vals), 2)
                    app.status_auto_hide_combo._choose(vals[1])
                    app.status_auto_hide_combo._choose(vals[0])

                    # 3) Switching Dark <-> Light theme in-place performs 0 widget destructions!
                    t1 = app.toggle_theme()
                    self.assertIn(t1, ("dark", "light"))
                    t2 = app.toggle_theme()
                    self.assertNotEqual(t2, t1)
                    self.assertEqual(app.toggle_theme(), t1)
                    app._theme_var.set("light")
                    app._on_appearance_changed()
                    app._theme_var.set("dark")
                    app._on_appearance_changed()

                    # 4) Switching Settings sub-tabs performs 0 widget destructions
                    for sec in ("general", "farm_goal", "system", "cleanup", "hud_overlay"):
                        app.select_settings_section(sec)

                    # 5) Hide to tray -> show window performs 0 widget destructions
                    app.hide_to_tray()
                    app.show_window()
                    app.root.update()

                self.assertEqual(destroyed_widgets, [], f"Expected 0 widget destructions, got: {destroyed_widgets[:10]}")
                self.assertIs(app.opacity_scale, orig_opacity)
                self.assertIs(app.exclude_capture_toggle, orig_excl)
                self.assertIs(app.streamer_mode_toggle, orig_streamer)
                self.assertIs(app.row3_toggle, orig_row3)
                self.assertIs(app.status_auto_hide_combo, orig_combo)
                self.assertIs(app.orders_add_btn, orig_orders_btn)
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_orders_tab_quick_create_segmented_tabs_and_zero_destroy_live_progress(self) -> None:
        self._require_tk()
        import tkinter as tk
        from unittest.mock import patch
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
                app.window.lower()
                app.notebook.select(3)
                app.root.update()

                # 1) 2-click inline Quick-Create: enable Bug alongside Fish, preset 200, Create & Start
                app.quick_toggle_order_category("bug")
                app.quick_apply_preset(200)
                self.assertTrue(app.submit_quick_order(start_now=True))
                self.assertIsNotNone(app.order_manager.active_order)
                self.assertEqual(app.order_manager.active_order.targets, {"fish": 200, "bug": 200})

                # Add a queued order directly via Quick-Create
                app.quick_apply_preset(100)
                self.assertTrue(app.submit_quick_order(start_now=False))
                self.assertEqual(len(app.order_manager.queued_orders), 1)
                app.root.update()

                # Capture live progress bar canvas and count label instances
                fish_widgets = app._orders_active_widgets["cat_rows"]["fish"]
                orig_bar = fish_widgets["bar"]
                orig_cnt_lbl = fish_widgets["cnt_lbl"]
                self.assertEqual(orig_cnt_lbl.cget("text"), "0/200")

                destroyed_widgets: list[str] = []
                orig_destroy = tk.Misc.destroy

                def _tracking_destroy(widget_self):
                    destroyed_widgets.append(str(widget_self))
                    return orig_destroy(widget_self)

                with patch.object(tk.Misc, "destroy", _tracking_destroy):
                    # 2) Unchanged refresh performs 0 widget destructions
                    app.refresh_orders(reload_disk=False)
                    app.refresh_orders(reload_disk=False)

                    # 3) Live catch increments update progress bar & count IN-PLACE with 0 destructions!
                    app.order_manager.adjust_active_count("fish", 48)
                    app.refresh_orders(reload_disk=False)
                    self.assertIs(app._orders_active_widgets["cat_rows"]["fish"]["bar"], orig_bar)
                    self.assertIs(app._orders_active_widgets["cat_rows"]["fish"]["cnt_lbl"], orig_cnt_lbl)
                    self.assertEqual(orig_cnt_lbl.cget("text"), "48/200")

                    # 4) Segmented tabs switch Queue <-> History cleanly with 0 destructions!
                    self.assertEqual(app.select_orders_subtab("history"), "history")
                    self.assertEqual(app._orders_history_pane.winfo_manager(), "pack")
                    self.assertEqual(app._orders_queue_pane.winfo_manager(), "")
                    self.assertEqual(app.select_orders_subtab("queue"), "queue")
                    self.assertEqual(app._orders_queue_pane.winfo_manager(), "pack")
                    self.assertEqual(app._orders_history_pane.winfo_manager(), "")

                self.assertEqual(destroyed_widgets, [], f"Expected 0 widget destructions in OrdersTab, got: {destroyed_widgets}")
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_concise_settings_copy_and_full_15_locale_parity(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        concise_keys = (
            "settings.subtitle_general",
            "settings.subtitle_hud_overlay",
            "settings.subtitle_farm_goal",
            "settings.subtitle_system",
            "settings.subtitle_cleanup",
            "settings.subtitle_updates",
            "settings.subtitle_error_log",
            "settings.subtitle_about",
            "settings.exclude_from_capture_hint",
            "settings.streamer_mode_hint",
            "settings.game_language_hint",
            "settings.backup_reset_hint",
            "settings.auto_install_updates_hint",
            "settings.diagnostics_hint",
            "settings.error_log_privacy_hint",
            "cleanup.files_hint",
            "cleanup.retention_hint",
        )
        forbidden_jargon = ("WGC", "Win10 2004", "SHA256SUMS.txt", "PetitPlanet.exe")
        for lang in ("vi", "en"):
            strings = load_locale_strings(lang)
            for key in concise_keys:
                val = strings[key].strip()
                self.assertTrue(val, f"Empty {key} in {lang}")
                words = val.split()
                self.assertLessEqual(len(words), 14, f"Too wordy ({len(words)} words) {lang}.{key}: {val!r}")
                for jargon in forbidden_jargon:
                    self.assertNotIn(jargon, val, f"Technical jargon {jargon!r} found in {lang}.{key}: {val!r}")


if __name__ == "__main__":
    unittest.main()
