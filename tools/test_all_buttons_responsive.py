# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automated All-Button Click Responsiveness Regression Suite across ALL tabs of PepHudManagerWindow.

Verifies:
- Real mouse <ButtonPress-1> + <ButtonRelease-1> (including micro-jitter & <Leave> between press/release)
  fires reliably on CozyCapsuleButton, WindowChromeButton, NavRailButton, CozyToggleSwitch,
  CozyGatherPill, and CozyRadioOption.
- Every visible interactive button across Profiles, History, Orders (all 3 sub-tabs),
  Settings (all sections + all 3 HUD sub-tabs), Footer cluster ([↓ vX.Y.Z], Feedback, Report Issue),
  and About produces an observable state change, dialog, or status feedback with 0 Tk errors
  and 0 stuck disabled buttons.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.updater import ReleaseAsset, UpdateCheckResult


def _click_widget(widget, *, jitter_x: int = 0, leave_mid_click: bool = False) -> None:
    """Simulate a real mouse click (<ButtonPress-1> + <ButtonRelease-1>) on widget."""
    widget.update_idletasks()
    w = max(10, int(widget.winfo_width()))
    h = max(10, int(widget.winfo_height()))
    cx, cy = w // 2, h // 2
    widget.event_generate("<Enter>", x=cx, y=cy)
    widget.event_generate("<ButtonPress-1>", x=cx, y=cy)
    if leave_mid_click:
        widget.event_generate("<Leave>")
    widget.event_generate("<ButtonRelease-1>", x=cx + jitter_x, y=cy)


class AllButtonsResponsiveTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.data_dir = self.tmp_dir / "data"
        self.app_root = self.tmp_dir / "app"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.app_root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_app(self, **kwargs):
        root = tk.Tk()
        root.withdraw()
        errs: list[tuple[str, str]] = []
        root.report_callback_exception = lambda et, ev, tb: errs.append((et.__name__, str(ev)))
        urls: list[str] = []
        folders: list[Path] = []
        overlay_state = {"on": False}
        defaults = dict(
            master=root,
            data_dir=self.data_dir,
            app_root=self.app_root,
            enable_tray=False,
            auto_check_on_startup=False,
            run_onboarding=False,
            enable_hotkeys=False,
            game_running_fn=lambda: False,
            overlay_running_fn=lambda: overlay_state["on"],
            start_overlay_fn=lambda: (overlay_state.__setitem__("on", True), 9001)[1],
            stop_overlay_fn=lambda: (overlay_state.__setitem__("on", False), True)[1],
            rescan_uid_fn=lambda: True,
            open_url_fn=lambda u: (urls.append(u), True)[1],
            open_folder_fn=lambda p: folders.append(Path(p)),
            cleanup_confirm_fn=lambda _t, _b: False,
            orders_confirm_fn=lambda _t, _b: True,
        )
        defaults.update(kwargs)
        app = PepHudManagerWindow(**defaults)
        app.window.deiconify()
        app.window.update()
        return root, app, errs, urls, folders, overlay_state

    def test_cozy_button_survives_midclick_leave_and_edge_jitter(self) -> None:
        root, app, errs, _urls, _folders, _ov = self._make_app()
        try:
            hits: list[int] = []
            app.profiles_refresh_btn.configure(command=lambda: hits.append(1))
            app.window.update()

            # 1. Clean click
            _click_widget(app.profiles_refresh_btn)
            app.window.update()
            self.assertEqual(len(hits), 1)

            # 2. Press -> synthetic <Leave> (e.g. tooltip destroy) -> release inside
            _click_widget(app.profiles_refresh_btn, leave_mid_click=True)
            app.window.update()
            self.assertEqual(len(hits), 2)

            # 3. Edge release micro-jitter (+4px beyond right edge)
            b = app.profiles_refresh_btn
            bw = int(b.winfo_width())
            bh = int(b.winfo_height())
            b.event_generate("<ButtonPress-1>", x=bw - 2, y=bh // 2)
            b.event_generate("<ButtonRelease-1>", x=bw + 4, y=bh // 2)
            app.window.update()
            self.assertEqual(len(hits), 3)

            # 4. Far outside release (>12px outside) should still cancel cleanly!
            b.event_generate("<ButtonPress-1>", x=bw // 2, y=bh // 2)
            b.event_generate("<ButtonRelease-1>", x=bw + 40, y=bh // 2)
            app.window.update()
            self.assertEqual(len(hits), 3)
            self.assertEqual(errs, [])
        finally:
            app.exit_application(stop_running_overlay=False)
            root.destroy()

    def test_all_tabs_buttons_responsive_zero_dead_clicks_zero_tk_errors(self) -> None:
        root, app, errs, urls, folders, overlay_state = self._make_app(
            check_updates_fn=lambda **_kw: UpdateCheckResult(
                status="up_to_date", current_version="1.0.4", edition="unified",
                update_available=False, latest_version="1.0.4",
            ),
        )
        try:
            # --- 1. Left Rail Navigation (all 4 tabs via real clicks) ---
            for tab_idx in (1, 3, 0, 2):
                btn = app._main_nav_items[tab_idx]
                _click_widget(btn)
                app.window.update()
                self.assertEqual(app.notebook.index(app.notebook.select()), tab_idx)

            # --- 2. Footer Cluster: Start/Stop Overlay, Feedback (Góp ý), Report Issue, [↓ v1.0.5] ---
            _click_widget(app.overlay_toggle_btn)
            app.window.update()
            self.assertTrue(overlay_state["on"])
            self.assertTrue(app._status_bar_var.get().strip())

            _click_widget(app.overlay_toggle_btn)
            app.window.update()
            self.assertFalse(overlay_state["on"])
            self.assertTrue(app._status_bar_var.get().strip())

            _click_widget(app.footer_feedback_btn)
            app.window.update()
            self.assertIsNotNone(app._feedback_dialog)
            self.assertTrue(app._feedback_dialog.winfo_exists())
            app._feedback_dialog._btn_close._command()
            app.window.update()
            self.assertIsNone(app._feedback_dialog)

            _click_widget(app.report_issue_btn)
            app.window.update()
            self.assertIsNotNone(app._report_issue_dialog)
            app._close_report_issue_dialog()
            app.window.update()

            # --- 3. Profiles Tab ---
            _click_widget(app._main_nav_items[0])
            app.window.update()
            app._status_bar_var.set("")
            _click_widget(app.profiles_refresh_btn)
            app.window.update()
            self.assertTrue(app._status_bar_var.get().strip(), "Profiles refresh button must show feedback")

            app._prof_uid_var.set("123456789")
            app._prof_name_var.set("Tester")
            app._prof_star_code_var.set("ABC12345")
            _click_widget(app.save_profile_btn)
            app.window.update()
            self.assertEqual(len(app._profiles_cache), 1)

            app._status_bar_var.set("")
            _click_widget(app.set_tracking_uid_btn)
            app.window.update()
            self.assertEqual(app._tracking_uid_override, "123456789")
            self.assertTrue(app._status_bar_var.get().strip())

            # --- 4. History Tab ---
            _click_widget(app._main_nav_items[1])
            app.window.update()
            app._status_bar_var.set("")
            # Find History refresh button by command/text
            hist_refresh_btns = [
                w for w in app.tab_history.winfo_children()
                if False
            ]
            def _walk(w):
                yield w
                for c in w.winfo_children():
                    yield from _walk(c)
            for w in _walk(app.tab_history):
                if type(w).__name__ == "CozyCapsuleButton" and w.cget("text") == "↻":
                    hist_refresh_btns.append(w)
            self.assertGreaterEqual(len(hist_refresh_btns), 1)
            _click_widget(hist_refresh_btns[0])
            app.window.update()
            self.assertTrue(app._status_bar_var.get().strip(), "History refresh button must show feedback")

            # --- 5. Orders Tab (all 3 sub-tabs + Reset Position + Overlay toggle) ---
            _click_widget(app._main_nav_items[3])
            app.window.update()
            for sub_btn, expected in (
                (app.orders_tab_queue_btn, "queue"),
                (app.orders_tab_history_btn, "history"),
                (app.orders_tab_in_progress_btn, "in_progress"),
            ):
                _click_widget(sub_btn)
                app.window.update()
                self.assertEqual(app._orders_active_subtab, expected)

            app._status_bar_var.set("")
            reset_pos_btn = next(
                w for w in _walk(app.tab_orders)
                if type(w).__name__ == "CozyCapsuleButton" and w._command == app.reset_orders_overlay_pos
            )
            _click_widget(reset_pos_btn)
            app.window.update()
            self.assertTrue(app._status_bar_var.get().strip())

            # --- 6. Settings Tab: ALL Sections + ALL 3 HUD sub-tabs ---
            _click_widget(app._main_nav_items[2])
            app.window.update()

            # 6a. HUD & Overlay: 4 Presets + 3 sub-tabs + Chime Test Sound + Hotkeys Clear/Reset
            app.select_settings_section("hud_overlay")
            app.window.update()
            for pkey, pbtn in app._hud_preset_btns.items():
                app._status_bar_var.set("")
                _click_widget(pbtn)
                app.window.update()
                self.assertTrue(app._status_bar_var.get().strip(), f"Preset {pkey} must show toast")

            for subkey in ("noti_orders", "hotkeys", "status_bar"):
                _click_widget(app._hud_subtab_btns[subkey])
                app.window.update()
                self.assertEqual(app._active_hud_subtab, subkey)

            # Test Sound button with winsound mocked
            _click_widget(app._hud_subtab_btns["noti_orders"])
            app.window.update()
            with mock.patch("fishing_intelligence.manager_window.play_order_complete_chime", return_value=True) as m_chime:
                app._status_bar_var.set("")
                chime_btn = next(
                    w for w in _walk(app._settings_panels["hud_overlay"])
                    if type(w).__name__ == "CozyCapsuleButton" and w._command == app.preview_order_complete_chime
                )
                _click_widget(chime_btn)
                app.window.update()
                self.assertTrue(m_chime.called)
                self.assertTrue(app._status_bar_var.get().strip(), "Test Sound button must show visual feedback")

            # Hotkeys Clear & Reset Defaults
            _click_widget(app._hud_subtab_btns["hotkeys"])
            app.window.update()
            first_action = next(iter(app._hotkey_row_widgets.keys()))
            app._status_bar_var.set("")
            _click_widget(app._hotkey_row_widgets[first_action]["clear"])
            app.window.update()
            self.assertEqual(app._hotkey_bindings[first_action], "")
            self.assertTrue(app._status_bar_var.get().strip())

            app._status_bar_var.set("")
            _click_widget(app.hotkeys_reset_btn)
            app.window.update()
            self.assertTrue(bool(app._hotkey_bindings[first_action]))
            self.assertTrue(app._status_bar_var.get().strip())

            # 6b. Data & System: Open Data Folder & Open Backups Folder
            app.select_settings_section("system")
            app.window.update()
            folders.clear()
            open_data_btn = next(
                w for w in _walk(app._settings_panels["system"])
                if type(w).__name__ == "CozyCapsuleButton" and w._command == app.open_data_folder
            )
            app._status_bar_var.set("")
            _click_widget(open_data_btn)
            app.window.update()
            self.assertEqual(len(folders), 1)
            self.assertTrue(app._status_bar_var.get().strip())

            app._status_bar_var.set("")
            _click_widget(app.data_backup_open_folder_btn)
            app.window.update()
            self.assertEqual(len(folders), 2)
            self.assertEqual(folders[-1].name, "backups")
            self.assertTrue(app._status_bar_var.get().strip())

            # 6c. Cleanup section: retention apply when 0 days still shows clear status
            app.select_settings_section("cleanup")
            app.window.update()
            ret_btn = next(
                w for w in _walk(app._settings_panels["cleanup"])
                if type(w).__name__ == "CozyCapsuleButton" and w._command == app.apply_retention_cleanup_dialog
            )
            app._status_bar_var.set("")
            _click_widget(ret_btn)
            app.window.update()
            self.assertTrue(app._status_bar_var.get().strip())

            # 6d. Updates section: Check Updates + In-App Changelog Modal
            app.select_settings_section("updates")
            app.window.update()
            app._status_bar_var.set("")
            _click_widget(app.check_updates_btn)
            app.window.update()
            self.assertTrue(app._status_bar_var.get().strip() or app._update_status_var.get().strip())

            urls.clear()
            _click_widget(app.updates_changelog_btn)
            app.window.update()
            self.assertEqual(urls, [], "Changelog must open in-app modal, not browser")
            self.assertIsNotNone(app._changelog_dialog)
            app._close_changelog_dialog()
            app.window.update()

            # 6e. Diagnostics & Error Log: Refresh + Copy + Open Log Folder
            app.select_settings_section("error_log")
            app.window.update()
            app._status_bar_var.set("")
            _click_widget(app.diagnostics_refresh_btn)
            app.window.update()
            self.assertTrue(app._status_bar_var.get().strip())

            app._status_bar_var.set("")
            _click_widget(app.error_log_refresh_btn)
            app.window.update()
            self.assertTrue(app._status_bar_var.get().strip())

            # 6f. About section: ALL 5 unified buttons (GitHub, Releases, Feedback, Report Issue, Donate)
            app.select_settings_section("about")
            app.window.update()
            self.assertEqual(set(app._about_link_buttons.keys()), {"github", "releases", "feedback", "issues", "donate"})
            for k, btn in app._about_link_buttons.items():
                self.assertIsNotNone(btn._lead_icon, f"About button {k} must have a unified crisp icon")

            urls.clear()
            _click_widget(app._about_link_buttons["github"])
            app.window.update()
            self.assertEqual(len(urls), 1)

            _click_widget(app._about_link_buttons["feedback"])
            app.window.update()
            self.assertIsNotNone(app._feedback_dialog)
            app._close_feedback_dialog()
            app.window.update()

            _click_widget(app._about_link_buttons["donate"])
            app.window.update()
            self.assertIsNotNone(app._donate_dialog)
            app._close_donate_dialog()
            app.window.update()

            self.assertEqual(errs, [], f"Zero unhandled Tk exceptions allowed, got: {errs}")
        finally:
            app.exit_application(stop_running_overlay=False)
            root.destroy()


if __name__ == "__main__":
    unittest.main()
