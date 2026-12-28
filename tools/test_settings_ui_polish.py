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
        self.assertNotIn("farm_goal", keys)
        self.assertNotIn("row3", keys)
        overlay_keys = [spec.key for spec in SETTINGS_SECTIONS if spec.group == "overlay"]
        self.assertEqual(overlay_keys, ["general", "hud_overlay"])
        self.assertEqual(SETTINGS_SECTION_BY_KEY["hud_overlay"].group, "overlay")

        corpus_vi = build_section_search_corpus(lambda k: t(k, "vi"))
        # General + HUD & Overlay resolve OBS, Row 3, Streamer, and Theme cleanly
        res_obs = filter_settings_sections("OBS", corpus_vi)
        self.assertTrue({"general", "hud_overlay"} & set(res_obs.matched_sections))

        res_row3 = filter_settings_sections("Hàng 3", corpus_vi)
        self.assertIn("hud_overlay", res_row3.matched_sections)

        res_streamer = filter_settings_sections("Streamer", corpus_vi)
        self.assertTrue({"general", "hud_overlay"} & set(res_streamer.matched_sections))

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

                general_panel = app._settings_panels["general"]
                hud_panel = app._settings_panels["hud_overlay"]
                self.assertTrue(app._widget_is_descendant(app.opacity_scale, general_panel))
                self.assertFalse(hasattr(app, "exclude_capture_toggle"))
                self.assertTrue(app._widget_is_descendant(app.streamer_mode_toggle, general_panel))
                self.assertTrue(app._widget_is_descendant(app.status_auto_hide_combo, general_panel))
                self.assertTrue(app._widget_is_descendant(app.row3_toggle, hud_panel))
                self.assertTrue(app._widget_is_descendant(app.row3_auto_hide_combo, hud_panel))
                self.assertEqual(set(app._gather_pills.keys()), set(STATUS_GATHER_CATEGORY_KEYS))

                # 2) Auto-collapse dropdowns are comfortably wide for duration values
                app.select_settings_section("general")
                app.root.update()
                self.assertGreaterEqual(app.status_auto_hide_combo.winfo_width(), 100)
                app.select_settings_section("hud_overlay")
                app.select_hud_subtab("status_bar")
                app.root.update()
                self.assertGreaterEqual(app.row3_auto_hide_combo.winfo_width(), 100)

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

                # 4) Switching to system resets scroll to 0.0 with (0, 0) anchor and zero top gap
                app.select_settings_section("system")
                app.root.update()
                self.assertEqual(app._settings_right_canvas.yview()[0], 0.0)
                self.assertEqual(app._settings_right_canvas.coords(app._settings_window_id), [0.0, 0.0])
                self.assertEqual(app._settings_panels["system"].winfo_y(), 0)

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
                    app.hud_motion_toggle._toggle()
                    app.hud_motion_toggle._toggle()
                    app.row2_toggle._toggle()
                    app.row2_toggle._toggle()
                    app.row3_toggle._toggle()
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

    def test_in_place_dark_light_dark_recursively_rethemes_every_widget_zero_destructions(self) -> None:
        """Audit EVERY widget across all tabs, all 8 Settings sub-tabs, titlebar, and footer."""
        self._require_tk()
        import tkinter as tk
        from unittest.mock import patch
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore
        from fishing_intelligence.ui_theme import MANAGER_PALETTES

        dark_p = MANAGER_PALETTES["dark"]
        light_p = MANAGER_PALETTES["light"]
        bg_fields = (
            "window_bg", "header_bg", "card_bg", "card_alt", "card_hover",
            "input_bg", "input_readonly_bg", "pill_bg", "pill_hover",
            "toggle_off_bg", "status_green_bg", "status_amber_bg", "status_red_bg",
            "danger_bg", "badge_bg", "tree_bg", "tree_alt", "tree_head_bg",
            "scroll_trough", "popup_bg", "rail_bg", "rail_hover_bg", "rail_active_bg",
        )
        dark_only_bgs = {
            getattr(dark_p, f).casefold() for f in bg_fields
        } | {"#1e1712", "#2e251e", "#241c16", "#332922"}
        light_only_bgs = {getattr(light_p, f).casefold() for f in bg_fields}
        dark_only_bgs -= light_only_bgs
        light_only_bgs -= dark_only_bgs

        def _collect_all_widgets(root_w) -> list:
            out = []
            stack = [root_w]
            seen = set()
            while stack:
                w = stack.pop()
                if w in seen:
                    continue
                seen.add(w)
                if not w.winfo_exists():
                    continue
                if w is not root_w and str(w.winfo_class() or "") == "Toplevel":
                    continue
                out.append(w)
                stack.extend(w.winfo_children())
            return out

        def _audit_forbidden_bgs(widgets: list, forbidden: set[str]) -> list[str]:
            leaks: list[str] = []
            for w in widgets:
                cls = str(w.winfo_class() or "")
                try:
                    bg = str(w.cget("bg") or "").casefold()
                except Exception:
                    bg = ""
                if bg in forbidden:
                    leaks.append(f"{type(w).__name__}({cls}) {w} bg={bg}")
                pbg = getattr(w, "_parent_bg", None)
                if isinstance(pbg, str) and pbg.casefold() in forbidden:
                    leaks.append(f"{type(w).__name__}({cls}) {w} _parent_bg={pbg}")
            return leaks

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            complete_onboarding(d, language="vi", shortcut_requested=False)
            OverlaySettingsStore(d / "overlay-settings.json").save(
                OverlaySettings(locale="vi", language="vi", theme="dark")
            )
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
                # Seed an active + queued order so dynamic Orders widgets are audited too
                app.notebook.select(3)
                app.quick_apply_preset(100)
                app.submit_quick_order(start_now=True)
                app.submit_quick_order(start_now=False)
                # Switch to Settings -> General & Theme (the exact screen from the owner's screenshot)
                app.notebook.select(2)
                app.select_settings_section("general")
                app.root.update()

                # Verify all 13 primitive classes expose apply_theme
                for cname, cls in app._ui.items():
                    self.assertTrue(callable(getattr(cls, "apply_theme", None)), f"{cname} missing apply_theme")

                all_before = _collect_all_widgets(app.window)
                self.assertGreater(len(all_before), 150)

                destroyed_widgets: list[str] = []
                orig_destroy = tk.Misc.destroy

                def _tracking_destroy(widget_self):
                    destroyed_widgets.append(str(widget_self))
                    return orig_destroy(widget_self)

                with patch.object(tk.Misc, "destroy", _tracking_destroy):
                    # 1) Switch in-place Dark -> Light
                    app._theme_var.set("light")
                    app._on_appearance_changed()
                    app.root.update()

                    light_widgets = _collect_all_widgets(app.window)
                    dark_leaks = _audit_forbidden_bgs(light_widgets, dark_only_bgs)
                    self.assertEqual(
                        dark_leaks,
                        [],
                        f"Found {len(dark_leaks)} stale DARK widgets after Dark->Light:\n"
                        + "\n".join(dark_leaks[:25]),
                    )
                    # Spot-check the 4 exact reported areas
                    self.assertEqual(app.minimize_btn.cget("bg").casefold(), light_p.header_bg.casefold())
                    self.assertEqual(app.close_btn.cget("bg").casefold(), light_p.header_bg.casefold())
                    self.assertEqual(app._settings_right_canvas.cget("bg").casefold(), light_p.window_bg.casefold())
                    self.assertEqual(app.overlay_toggle_btn.cget("bg").casefold(), light_p.header_bg.casefold())
                    self.assertEqual(app.live_status_pill.cget("bg").casefold(), light_p.header_bg.casefold())
                    self.assertEqual(app.report_issue_btn.cget("bg").casefold(), light_p.header_bg.casefold())

                    # 2) Switch back Light -> Dark
                    app._theme_var.set("dark")
                    app._on_appearance_changed()
                    app.root.update()

                    dark_widgets = _collect_all_widgets(app.window)
                    light_leaks = _audit_forbidden_bgs(dark_widgets, light_only_bgs)
                    self.assertEqual(
                        light_leaks,
                        [],
                        f"Found {len(light_leaks)} stale LIGHT widgets after Light->Dark:\n"
                        + "\n".join(light_leaks[:25]),
                    )

                self.assertEqual(
                    destroyed_widgets,
                    [],
                    f"Expected 0 widget destructions on Dark<->Light roundtrip, got: {destroyed_widgets[:10]}",
                )
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_status_bar_row2_and_farm_dock_wake_on_settings_toggle_and_foreground_return(self) -> None:
        """Verify Row 2 + Speed/Goal dock appear on restored session, settings toggle, and game resume."""
        self._require_tk()
        from datetime import datetime, timezone
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.observer import FishingObservation, ObserverStatus
        from fishing_intelligence.overlay import DesktopOverlay, OverlayLayout, OverlayViewModel
        from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            complete_onboarding(d, language="vi", shortcut_requested=False)
            status_path = d / "status-bar-settings.json"
            OverlaySettingsStore(status_path).save(
                OverlaySettings(
                    locale="vi",
                    language="vi",
                    status_auto_hide_seconds=30,
                    show_farm_rate_on_status=False,
                    show_farm_goal_button=False,
                    farm_timer_side="right",
                )
            )
            now = [100.0]
            overlay = DesktopOverlay(
                None,
                settings_path=d / "overlay-settings.json",
                status_settings_path=status_path,
            )
            self.addCleanup(overlay.stop)
            overlay._clock = lambda: now[0]
            layout = OverlayLayout.compact_default(1920, 1080)
            view = OverlayViewModel.from_observation(
                FishingObservation(datetime(2026, 12, 27, 2, 58, 0, tzinfo=timezone.utc), ObserverStatus.WAITING),
                dashboard={
                    "clock": "09:58:00",
                    "playtime": "08:28:36",
                    "stamina_current": 475,
                    "stamina_spent": 120,
                    "coins": {"total": 2520},
                    "counts": {
                        "fish": "420",
                        "shellfish": "310",
                        "insect": "640",
                        "gather_wood": "50",
                    },
                },
            )
            overlay._last_view = (layout, view)
            overlay._status_visible = True
            overlay._status_native_rect = (700, 960, 520, 96)

            # 1) Simulate idle collapse after 35s (> 30s) -> Row 1 only, dock hidden
            overlay._render_status_model(layout, view)
            now[0] = 135.0
            r_collapsed = overlay._render_status_model(layout, view)
            self.assertEqual(len(r_collapsed.status_rows), 1)
            self.assertTrue(overlay._status_idle_collapsed)

            # 2) Toggle Row 2 ON in ManagerWindow -> persists & wakes Overlay immediately (Farm Timers dock retired)!
            mgr = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                start_minimized=True,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                mgr._row2_enabled_var.set(True)
                mgr._on_hud_customization_changed()
            finally:
                mgr.exit_application(stop_running_overlay=False)

            reloaded_cfg = OverlaySettingsStore(status_path).load()
            self.assertTrue(reloaded_cfg.row2_enabled)
            self.assertFalse(reloaded_cfg.show_farm_rate_on_status)
            self.assertFalse(reloaded_cfg.show_farm_goal_button)

            overlay._status_settings_changed(reloaded_cfg)
            self.assertFalse(overlay._status_idle_collapsed)
            r_woke = overlay._render_status_model(layout, view)
            self.assertGreaterEqual(len(r_woke.status_rows), 2)

            # 3) Hide overlay (alt-tab to desktop/Manager for 120s), then return to game:
            #    auto-hide timer is preserved across menu/Alt-Tab (never spontaneously wakes Row 2/3),
            #    and only a new Event Ledger commit (or explicit click-to-wake) wakes it!
            overlay.status_settings = OverlaySettings(
                locale="vi",
                language="vi",
                master_auto_hide_enabled=True,
                master_auto_hide_seconds=30,
                row2_enabled=True,
                show_status_gather_row=True,
            )
            overlay._status_idle_auto_hide_active_val = 30
            overlay._status_idle_last_activity_at = 135.0
            overlay._status_idle_collapsed = True
            overlay._hide()
            self.assertFalse(overlay._status_visible)
            self.assertFalse(overlay._farm_timer_visible)
            now[0] = 300.0
            r_resume = overlay._render_status_model(layout, view)
            self.assertTrue(overlay._status_idle_collapsed)
            self.assertEqual(len(r_resume.status_rows), 1)
            overlay._note_status_activity(now_mono=now[0])
            r_after_event = overlay._render_status_model(layout, view)
            self.assertGreaterEqual(len(r_after_event.status_rows), 2)
            self.assertFalse(overlay._status_idle_collapsed)
            overlay._status_visible = True
            self.assertFalse(overlay._farm_timer_visible)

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

    def test_theme_switch_short_circuits_unchanged_effective_palette_and_uses_curtain(self) -> None:
        self._require_tk()
        from unittest import mock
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
                # Force dark, then switch to "system" while system resolves to dark -> 0 retheme sweeps!
                app._theme_var.set("dark")
                app._on_appearance_changed()
                dark_pal = app._palette
                with mock.patch("fishing_intelligence.manager_window.resolve_manager_palette", return_value=dark_pal), \
                     mock.patch.object(app, "_apply_theme_recursively", wraps=app._apply_theme_recursively) as spy_rec:
                    app._theme_var.set("system")
                    app._on_appearance_changed()
                    self.assertEqual(spy_rec.call_count, 0)

                # Switch to light -> uses _atomic_redraw(full_frame=False, curtain=True) and recolors cleanly!
                with mock.patch.object(app, "_atomic_redraw", wraps=app._atomic_redraw) as spy_atomic:
                    app._theme_var.set("light")
                    app._on_appearance_changed()
                    spy_atomic.assert_any_call(full_frame=False, curtain=True)
                self.assertFalse(app._palette.is_dark)
                self.assertEqual(str(app.window.cget("bg")).casefold(), app._palette.window_bg.casefold())
            finally:
                app.exit_application(stop_running_overlay=False)


if __name__ == "__main__":
    unittest.main()
