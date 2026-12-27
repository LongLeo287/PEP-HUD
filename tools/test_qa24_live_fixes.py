# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive regression tests covering all 24 Live QA Fix Pass items (#1-#24)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
import unittest
from unittest import mock

from fishing_intelligence.activity import ActivityEvent, ActivityLedger, server_profile_for_region
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.database import BUNDLED_CATALOG, PetitPlanetDatabase
from fishing_intelligence.i18n import t as i18n_t, validate_all_locale_packs
from fishing_intelligence.issue_reporter import GitHubIssueReporter
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.orders import OrderManager
from fishing_intelligence.orders_overlay_render import (
    OrdersOverlayController,
    build_orders_overlay_view_state,
    format_orders_footer_text,
    plan_orders_overlay_rect,
    resolve_overlay_buttons,
)
from fishing_intelligence.overlay import (
    ActivityPanelRenderer,
    DesktopOverlay,
    OverlayLayout,
    OverlayViewModel,
    Rect,
    StatusBarRenderer,
    _win32_hud_interact_active,
)
from fishing_intelligence.overlay_history import OverlayHistory
from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore, StatusBarSettingsStore
from fishing_intelligence.tray import Win32SystemTray
from fishing_intelligence.updater import ReleaseAsset, UpdateCheckResult


def _make_hidden_manager(data_dir: Path, **kwargs) -> tuple[tk.Tk, PepHudManagerWindow]:
    root = tk.Tk()
    root.withdraw()
    root.geometry("+20000+20000")
    app = PepHudManagerWindow(
        data_dir=data_dir,
        master=root,
        enable_tray=False,
        auto_check_on_startup=False,
        run_onboarding=False,
        **kwargs,
    )
    try:
        app.window.withdraw()
        app.window.geometry("+20000+20000")
    except Exception:
        pass
    return root, app


class QA24LiveFixesTests(unittest.TestCase):
    """Covers every P0 and P1 item from the 24-item live QA report."""

    def test_01_motion_toggle_replaces_4_speed_pills(self) -> None:
        """Item #1: Single Hiệu ứng chuyển động toggle (ON=250ms, OFF=0ms)."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                self.assertTrue(hasattr(app, "hud_motion_toggle"))
                self.assertEqual(app._hud_transition_btns, {})
                self.assertTrue(app._hud_motion_enabled_var.get())
                app.hud_motion_toggle._toggle()
                self.assertFalse(app._hud_motion_enabled_var.get())
                self.assertEqual(app._hud_transition_ms, 0)
                self.assertEqual(app._status_store.load().hud_transition_ms, 0)
                app.hud_motion_toggle._toggle()
                self.assertTrue(app._hud_motion_enabled_var.get())
                self.assertEqual(app._hud_transition_ms, 250)
                self.assertEqual(app._status_store.load().hud_transition_ms, 250)
            finally:
                root.destroy()

    def test_02_unified_streamer_mode_defaults_wda_none_and_persists_both_keys(self) -> None:
        """Item #2: Merged Chế độ Streamer; OFF -> WDA_NONE (0), ON -> WDA_EXCLUDEFROMCAPTURE (0x11)."""
        cfg_default = OverlaySettings()
        self.assertFalse(cfg_default.streamer_mode)
        self.assertFalse(cfg_default.exclude_from_capture)
        # Legacy JSON with streamer_mode=False & old exclude_from_capture=True migrates to False!
        migrated = OverlaySettings.from_mapping({"streamer_mode": False, "exclude_from_capture": True})
        self.assertFalse(migrated.streamer_mode)
        self.assertFalse(migrated.exclude_from_capture)

        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov.settings = OverlaySettings(streamer_mode=False)
        ov.status_settings = OverlaySettings(streamer_mode=False)
        self.assertFalse(ov._effective_hud_exclude())
        ov.status_settings = OverlaySettings(streamer_mode=True)
        self.assertTrue(ov._effective_hud_exclude())

        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                self.assertFalse(hasattr(app, "exclude_capture_toggle"))
                self.assertTrue(hasattr(app, "streamer_mode_toggle"))
                self.assertFalse(app._streamer_mode_var.get())
                if sys.platform == "win32":
                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    hwnd = int(app.window.wm_frame(), 0)
                    aff = wintypes.DWORD(999)
                    if user32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(aff)):
                        self.assertEqual(aff.value, 0x0, "Streamer Mode OFF must yield WDA_NONE (0)")
                app.streamer_mode_toggle._toggle()
                self.assertTrue(app._streamer_mode_var.get())
                self.assertTrue(app._overlay_store.load().streamer_mode)
                self.assertTrue(app._overlay_store.load().exclude_from_capture)
                app.streamer_mode_toggle._toggle()
                self.assertFalse(app._streamer_mode_var.get())
                self.assertFalse(app._overlay_store.load().streamer_mode)
                self.assertFalse(app._overlay_store.load().exclude_from_capture)
            finally:
                root.destroy()

    def test_03_bug_report_201_does_not_open_browser(self) -> None:
        """Item #3: Bug report HTTP 201 shows in-app confirmation and never calls open_url_fn."""
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            opened: list[str] = []

            def fake_post(url, payload, headers, timeout):
                return 201, {"ok": True, "issue_number": 42, "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/42"}

            root, app = _make_hidden_manager(
                data_dir,
                open_url_fn=lambda u: (opened.append(u), True)[1],
            )
            try:
                app._issue_reporter = GitHubIssueReporter(data_dir=data_dir, http_post_fn=fake_post)
                dlg = app.open_report_issue_dialog(initial_category="overlay", initial_summary="No browser test")
                dlg.withdraw()
                dlg._consent_var.set(True)
                dlg._on_submit()
                deadline = time.monotonic() + 3.0
                while not dlg._issue_link_url and time.monotonic() < deadline:
                    app._drain_ui_queue()
                    root.update()
                    time.sleep(0.02)
                self.assertEqual(dlg._issue_link_url, "https://github.com/LongLeo287/PEP-HUD/issues/42")
                self.assertEqual(opened, [], "Submitting bug report must NOT auto-open browser")
            finally:
                root.destroy()

    def test_04_row1_has_no_metric_toggle_chips(self) -> None:
        """Item #4: Hàng 1 keeps Display Style pills only and removes the 4 metric chips."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                self.assertEqual(app._row1_metric_pills, {})
                self.assertIn("row1", app._hud_mode_pill_groups)
            finally:
                root.destroy()

    def test_05_dock_uipi_cursor_fallback_and_alt_release_immediate_collapse(self) -> None:
        """Item #5: UIPI cursor fallback works when GetAsyncKeyState=0, and Alt-release collapses menus immediately."""
        class _FakeUipiUser32:
            def __init__(self, cursor_showing: bool):
                self.cursor_showing = cursor_showing

            def GetAsyncKeyState(self, vk):
                return 0  # Blocked by Windows UIPI against elevated PetitPlanet.exe

            def GetCursorInfo(self, ptr):
                ci = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_uint32 * 4)).contents
                ci[1] = 0x1 if self.cursor_showing else 0x0
                ci[2] = 12345 if self.cursor_showing else 0
                return 1

        if sys.platform == "win32":
            self.assertTrue(_win32_hud_interact_active(_FakeUipiUser32(True), uipi_cursor_fallback=True))
            self.assertFalse(_win32_hud_interact_active(_FakeUipiUser32(False), uipi_cursor_fallback=True))

        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov._farm_timer_visible = True
        ov._farm_timer_native_hwnd = 99999
        ov._farm_timer_alt_clickthrough_state = False
        ov._speed_menu_open = True
        ov._goal_menu_open = False
        ov._farm_timer_menu_after_id = None
        synced = []
        ov._cancel_farm_timer_menu_auto_collapse = lambda: None
        ov._sync_farm_timer_dock = lambda: synced.append(True)
        ov._is_hud_alt_active = lambda _u=None: False
        with mock.patch("fishing_intelligence.overlay._set_farm_timer_clickthrough", return_value=True):
            if sys.platform == "win32":
                res = ov._sync_farm_timer_alt_state()
                self.assertTrue(res)
                self.assertFalse(ov._speed_menu_open, "Releasing Alt must immediately close Speed menu")
                self.assertFalse(ov._goal_menu_open, "Releasing Alt must immediately close Goal menu")
                self.assertEqual(len(synced), 1)

    def test_06_hud_inner_tabs_pinned_above_scroll_canvas(self) -> None:
        """Item #6: 3-tab bar inside Giao diện & HUD is pinned outside scrollable canvas."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                app.select_settings_section("hud_overlay")
                self.assertIs(app._hud_pinned_tab_bar.master, app._settings_pinned_bar_host)
                self.assertTrue(bool(app._hud_pinned_tab_bar.winfo_manager()))
                self.assertFalse(app._widget_is_descendant(app._hud_pinned_tab_bar, app._settings_right_canvas))
                app.select_settings_section("updates")
                self.assertFalse(bool(app._hud_pinned_tab_bar.winfo_manager()))
            finally:
                root.destroy()

    def test_07_cozy_dropdown_click1_open_click2_close(self) -> None:
        """Item #7: CozyDropdown opens on 1st click and stays closed on 2nd trigger click."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                dd = app.language_combo
                self.assertIsNone(dd._popup)
                # Click 1
                dd._on_trigger_press()
                dd._toggle_popup(object())
                self.assertIsNotNone(dd._popup)
                # Click 2 (even if FocusOut just closed it <220ms ago)
                dd._close_popup()
                dd._on_trigger_press()
                dd._toggle_popup(object())
                self.assertIsNone(dd._popup, "2nd click on trigger must NOT immediately reopen popup")
            finally:
                root.destroy()

    def test_08_09_11_updates_hero_banner_and_hide_apply_when_up_to_date(self) -> None:
        """Items #8, #9, #11: Redesigned hero banner + hide Cập nhật ngay when already latest."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                app.select_settings_section("updates")
                self.assertTrue(hasattr(app, "_updates_hero_canvas"))
                self.assertTrue(hasattr(app, "updates_homepage_btn"))
                self.assertTrue(hasattr(app, "updates_changelog_btn"))
                # Up-to-date -> apply_update_btn must be hidden!
                self.assertFalse(bool(app.apply_update_btn.winfo_manager()))
                # Newer version found -> apply_update_btn becomes visible!
                app._last_update_result = UpdateCheckResult(
                    status="update_available",
                    current_version="1.0.3",
                    edition="latin",
                    update_available=True,
                    latest_version="1.0.4",
                    release_url="https://github.com/LongLeo287/PEP-HUD/releases/tag/v1.0.4",
                    asset=ReleaseAsset(
                        name="PEP-HUD-v1.0.4-Latin-Portable.zip",
                        download_url="https://example.invalid/PEP-HUD-v1.0.4.zip",
                        size=1024,
                    ),
                    checksum_asset=ReleaseAsset(
                        name="SHA256SUMS.txt",
                        download_url="https://example.invalid/SHA256SUMS.txt",
                        size=128,
                    ),
                )
                app._set_update_buttons_state(busy=False)
                self.assertTrue(bool(app.apply_update_btn.winfo_manager()))
            finally:
                root.destroy()

    def test_10_tray_minimize_balloon_notification(self) -> None:
        """Item #10: Minimizing to tray triggers native Shell_NotifyIconW NIF_INFO balloon."""
        sent: list[tuple[int, str, str]] = []

        class _FakeShell32:
            def Shell_NotifyIconW(self, msg, ptr):
                nid = ptr._obj
                sent.append((int(msg), str(nid.szInfoTitle), str(nid.szInfo)))
                return 1

        tray = Win32SystemTray()
        tray._icon_added = True
        tray._hwnd = 12345
        tray._hicon = 0
        tray._shell32 = _FakeShell32()
        if sys.platform == "win32":
            self.assertTrue(tray.show_balloon("PEP HUD", "Chương trình đã được thu nhỏ vào khay hệ thống"))
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0][1], "PEP HUD")
            self.assertIn("khay hệ thống", sent[0][2])

        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                balloons: list[tuple[str, str]] = []
                fake_tray = mock.MagicMock()
                fake_tray.show_balloon.side_effect = lambda title, msg: balloons.append((title, msg)) or True
                app.tray = fake_tray
                app.hide_to_tray(notify=True)
                self.assertEqual(len(balloons), 1)
                self.assertEqual(balloons[0][1], i18n_t("tray.minimized_notice", app.language))
            finally:
                root.destroy()

    def test_12_23_footer_no_pid_noise_and_auto_clears_transient_status(self) -> None:
        """Items #12 & #23: No PID startup noise + transient footer text auto-clears."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(
                Path(td),
                game_running_fn=lambda: True,
                overlay_running_fn=lambda: False,
                start_overlay_fn=lambda: 98765,
            )
            try:
                app.start_overlay()
                self.assertEqual(app._status_bar_var.get(), "")
                app._status_bar_var.set("Đã lưu thời hạn giữ dữ liệu.")
                self.assertIsNotNone(app._status_bar_clear_job)
                app._clear_transient_status_bar()
                self.assertEqual(app._status_bar_var.get(), "")
            finally:
                root.destroy()

    def test_13_14_all_report_issue_buttons_open_in_app_dialog(self) -> None:
        """Items #13 & #14: About 'issues', Error Log, and Footer buttons all open open_report_issue_dialog."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                self.assertEqual(app._about_link_buttons["issues"]._command, app.open_report_issue_dialog)
                self.assertEqual(app.error_log_report_btn._command, app.open_report_issue_dialog)
                self.assertEqual(app.report_issue_btn._command, app.open_report_issue_dialog)
            finally:
                root.destroy()

    def test_15_16_compact_refresh_icons_and_history_vertical_splitter(self) -> None:
        """Items #15 & #16: Compact ↻ refresh icon buttons + vertical PanedWindow splitter in History."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                self.assertEqual(app.profiles_refresh_btn.cget("text"), "↻")
                self.assertEqual(app.history_refresh_btn.cget("text"), "↻")
                self.assertEqual(app.diagnostics_refresh_btn.cget("text"), "↻")
                self.assertEqual(app.error_log_refresh_btn.cget("text"), "↻")
                self.assertTrue(hasattr(app, "_history_splitter"))
                self.assertEqual(len(app._history_splitter.panes()), 2)
            finally:
                root.destroy()

    def test_17_manual_stop_restart_starts_at_now_with_zero_elapsed(self) -> None:
        """Item #17: Restarting overlay after manual_stop on same PID starts at now (~0s elapsed)."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            t0 = datetime(2026, 12, 27, 5, 16, 0, tzinfo=timezone.utc)
            t_stop = t0 + timedelta(minutes=29)
            t_restart = t_stop + timedelta(seconds=10)
            profile = server_profile_for_region("asia")
            with OverlayHistory(hist_path) as hist:
                s1, _ = hist.resume_or_attach(
                    7476, t0, observed_at=t0, monotonic=100.0, process_token="tok-pp", stamina_profile=profile,
                )
                hist.finish(s1, t_stop, 100.0 + 29 * 60, source="manual_stop")

                s2, resumed = hist.resume_or_attach(
                    7476, t0, observed_at=t_restart, monotonic=100.0 + 29 * 60 + 10,
                    process_token="tok-pp", stamina_profile=profile,
                )
                self.assertFalse(resumed)
                self.assertEqual(s2.started_at, t_restart)
                self.assertAlmostEqual(s2.elapsed(100.0 + 29 * 60 + 10), 0.0, delta=0.1)
                self.assertAlmostEqual(s2.elapsed(100.0 + 29 * 60 + 94), 84.0, delta=0.1)

    def test_18_19_orders_default_alignment_and_activity_wake(self) -> None:
        """Items #18 & #19: Balanced default Orders anchor + _note_status_activity wakes Orders Overlay."""
        x, y, w, h = plan_orders_overlay_rect(
            client_origin=(0, 0),
            client_width=2560,
            client_height=1600,
            card_width=320,
            card_height=88,
            scale=1.5,
        )
        self.assertGreaterEqual(y, round(1600 * 0.155))
        self.assertLess(y + h, round(1600 * 0.47))
        self.assertLessEqual(x + w, 2560 - 20)

        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov._clock = lambda: 500.0
        ov._status_idle_collapsed = True
        ov._orders_idle_hidden = True
        ov._orders_last_activity_at = 100.0
        ov._note_status_activity()
        self.assertFalse(ov._orders_idle_hidden)
        self.assertEqual(ov._orders_last_activity_at, 500.0)

    def test_20_22_cozy_gather_pill_disabled_orders_interactions_and_crash_dedup(self) -> None:
        """Items #20 & #22: CozyGatherPill._disabled initialized + Orders tab buttons + crash dedup."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                # Hover & click all CozyGatherPill instances without AttributeError!
                all_pills = list(getattr(app, "_row2_fauna_pills", {}).values()) + list(
                    getattr(app, "_gather_pills", {}).values()
                )
                self.assertTrue(all_pills)
                for pill in all_pills:
                    self.assertFalse(pill._disabled)
                    pill._set_hover(True)
                    pill._set_hover(False)
                    pill._toggle()
                    pill._toggle()
                # Create via OrderFormDialog + start + pause + resume + reset + cancel
                dlg = app.open_add_order_dialog(show=False)
                self.assertTrue(dlg.submit(start_now=True))
                self.assertIsNotNone(app.order_manager.active_order)
                app.order_manager.pause_active_order()
                app.order_manager.resume_active_order()
                app.order_manager.reset_active_order_counts()
                app.order_manager.cancel_order()
                self.assertIsNone(app.order_manager.active_order)

                # Crash dedup: same exception signature twice within 60s triggers popup at most once!
                triggered: list[object] = []
                app._trigger_auto_crash_report = lambda rec: triggered.append(rec)
                try:
                    raise RuntimeError("synthetic repeat loop")
                except RuntimeError:
                    exc_info = sys.exc_info()
                app._handle_tk_exception(*exc_info)
                app._handle_tk_exception(*exc_info)
                app._drain_ui_queue()
                self.assertEqual(len(triggered), 1, "Identical Tk exceptions must be deduplicated")
            finally:
                root.destroy()

    def test_21_cozy_confirm_dialog_replaces_native_messagebox(self) -> None:
        """Item #21: Custom PEP HUD CozyConfirmDialog builds cleanly with localized Confirm/Cancel."""
        with tempfile.TemporaryDirectory() as td:
            root, app = _make_hidden_manager(Path(td))
            try:
                dlg = app._show_cozy_confirm("Hủy đơn hàng", "Bạn có chắc muốn hủy đơn #001?", danger=True, wait=False)
                self.assertEqual(dlg.title(), i18n_t("app.name", app.language))
                self.assertEqual(dlg._confirm_btn.cget("text"), i18n_t("dialog.confirm", app.language))
                self.assertEqual(dlg._cancel_btn.cget("text"), i18n_t("dialog.cancel", app.language))
                dlg._finish(False)
                self.assertFalse(dlg._result_box["ok"])
            finally:
                root.destroy()

    def test_24_app_language_change_hot_reloads_all_4_overlays(self) -> None:
        """Item #24: ManagerWindow vi->en writes keys read by DesktopOverlay and localizes all 4 overlays."""
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            root, app = _make_hidden_manager(data_dir)
            try:
                # Switch ManagerWindow app_language from vi -> en
                en_disp = app._lang_code_to_display["en"]
                app._lang_choice_var.set(en_disp)
                app._on_language_changed()

                ov_loaded = OverlaySettingsStore(data_dir / "overlay-settings.json").load()
                st_loaded = StatusBarSettingsStore(data_dir / "status-bar-settings.json").load()
                self.assertEqual(ov_loaded.app_language, "en")
                self.assertEqual(st_loaded.app_language, "en")

                ov = DesktopOverlay.__new__(DesktopOverlay)
                ov.settings = ov_loaded
                ov.status_settings = st_loaded
                self.assertEqual(ov._active_app_language(), "en")

                layout = OverlayLayout.compact_default(2560, 1600)
                view = OverlayViewModel(
                    session_state="idle",
                    current_fish="—",
                    catch_count="2",
                    stamina_before="—",
                    stamina_after="—",
                    stamina_delta="—",
                    food_item="—",
                    food_count="—",
                    confidence="—",
                    status="idle",
                    activity_clock="12:53:20",
                    activity_playtime="00:05:00",
                    activity_coins_total=47,
                    activity_counts={"fish": "2"},
                )
                # 1) Status Bar in EN
                st_render = StatusBarRenderer(layout).render(view, locale="en")
                st_text = " ".join(str(part) for row in (st_render.status_rows or ()) for chip in row for part in (chip if isinstance(chip, tuple) else (chip,)))
                self.assertIn("Dough", st_text)
                self.assertNotIn(" xu", st_text.casefold())

                # 2) Activity Overlay in EN (White Cloud Minnow / Plains Lake · Hexia)
                db = PetitPlanetDatabase(BUNDLED_CATALOG, read_only=True)
                ev = ActivityEvent(
                    event_type="catch",
                    category="fish",
                    canonical_id="gameta::petit-planet:vi:fish:white-cloud-minnow",
                    name="Cá Kim Tơ",
                    occurred_at=datetime(2026, 12, 27, 5, 53, 18, tzinfo=timezone.utc),
                    frame_id="f-en-1",
                    confidence=0.99,
                    ownership=PanelOwnership.LOCAL_PLAYER,
                    ownership_evidence="local",
                    source="Banner · OCR",
                    catalog_status="community",
                    habitat="Hồ đồng bằng",
                    exclusive_regions=("Hexia",),
                )
                act_render = ActivityPanelRenderer(layout).render(view, ev, locale="en", database=db)
                act_joined = " | ".join(act_render.lines)
                self.assertIn("White Cloud Minnow", act_joined)
                self.assertIn("Plains Lake", act_joined)
                self.assertNotIn("Cá Kim Tơ", act_joined)
                self.assertNotIn("Hồ đồng bằng", act_joined)

                # 3) Orders Overlay in EN
                footer_en = format_orders_footer_text("idle", 2, locale="en")
                self.assertNotIn("đơn", footer_en.casefold())
                btns_en = resolve_overlay_buttons("active", queued_count=2, locale="en")
                btn_labels = " ".join(lbl for _, lbl in btns_en)
                self.assertNotIn("Tạm dừng", btn_labels)

                # 4) Farm Timers hint in EN
                hint_en = i18n_t("farm_rate.dock_alt_click_hint", "en")
                self.assertNotIn("Giữ Alt", hint_en)
            finally:
                root.destroy()

    def test_25_all_15_locales_valid_zero_missing_zero_vi_leaks(self) -> None:
        self.assertEqual(validate_all_locale_packs(), {})


if __name__ == "__main__":
    unittest.main()
