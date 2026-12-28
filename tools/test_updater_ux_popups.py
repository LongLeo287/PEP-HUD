# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for v1.0.4 Updater UX Popups, Live Download Progress, Footer Pill,
In-App 2-Column Changelog Modal, Auto-Stop Overlay on Game Exit, Tray Tooltip & Feedback."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest import mock
import zipfile

from fishing_intelligence.issue_reporter import (
    FEEDBACK_TYPES,
    build_feedback_fallback_url,
    build_feedback_preview,
    submit_issue_via_relay,
)
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.tray import (
    TrayFloatingMenu,
    build_tray_menu_items,
    build_tray_tooltip,
)
from fishing_intelligence.updater import (
    ReleaseAsset,
    UpdateCheckResult,
    UpdateProgress,
    download_and_verify_update,
)


def _sample_update_result(latest: str = "1.0.5") -> UpdateCheckResult:
    return UpdateCheckResult(
        status="update_available",
        current_version="1.0.4",
        edition="unified",
        update_available=True,
        latest_version=latest,
        release_url=f"https://github.com/LongLeo287/PEP-HUD/releases/tag/v{latest}",
        release_notes=(
            "## Highlights\n"
            "- Live download progress bar with speed & ETA\n"
            "- Cozy install confirmation popup\n"
            "- Native 2-column in-app changelog\n"
        ),
        asset=ReleaseAsset(
            name=f"PEP-HUD-v{latest}-win64-portable.zip",
            download_url=f"https://github.com/LongLeo287/PEP-HUD/releases/download/v{latest}/PEP-HUD-v{latest}-win64-portable.zip",
            size=95_000_000,
        ),
        checksum_asset=ReleaseAsset(
            name="SHA256SUMS.txt",
            download_url=f"https://github.com/LongLeo287/PEP-HUD/releases/download/v{latest}/SHA256SUMS.txt",
            size=256,
        ),
    )


def _pump_until(root, predicate, timeout: float = 4.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            root.update()
        except Exception:
            pass
        if predicate():
            return True
        time.sleep(0.02)
    return bool(predicate())


class UpdaterUxPopupsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.data_dir = self.tmp_dir / "data"
        self.app_root = self.tmp_dir / "app"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.app_root.mkdir(parents=True, exist_ok=True)
        self._prev_test_mode = os.environ.pop("PEP_HUD_TEST_MODE", None)

    def tearDown(self) -> None:
        if self._prev_test_mode is not None:
            os.environ["PEP_HUD_TEST_MODE"] = self._prev_test_mode
        else:
            os.environ.pop("PEP_HUD_TEST_MODE", None)
        self._tmp.cleanup()

    def _make_app(self, **kwargs) -> tuple[tk.Tk, PepHudManagerWindow, list[tuple[str, str]]]:
        root = tk.Tk()
        root.withdraw()
        errs: list[tuple[str, str]] = []
        root.report_callback_exception = lambda et, ev, tb: errs.append((et.__name__, str(ev)))
        defaults = dict(
            master=root,
            data_dir=self.data_dir,
            app_root=self.app_root,
            enable_tray=False,
            auto_check_on_startup=False,
            run_onboarding=False,
            enable_hotkeys=False,
            game_running_fn=lambda: False,
            overlay_running_fn=lambda: False,
            open_url_fn=lambda _u: True,
            open_folder_fn=lambda _p: None,
        )
        defaults.update(kwargs)
        app = PepHudManagerWindow(**defaults)
        app.window.update()
        return root, app, errs

    def test_update_popup_once_per_launch_and_defers_while_hidden_to_tray(self) -> None:
        root, app, errs = self._make_app()
        try:
            res = _sample_update_result("1.0.5")
            # 1. Hidden in tray -> must NOT open popup over gameplay, defers cleanly
            app._hidden_to_tray = True
            app._apply_update_result(res, silent_on_error=True)
            self.assertIsNone(app._update_available_dialog)
            self.assertIs(app._pending_update_popup_result, res)
            # Footer [↓ v1.0.5 ●] pill appears with version text
            self.assertTrue(bool(app.footer_update_btn.winfo_manager()))
            self.assertEqual(app.footer_update_btn.cget("text"), "v1.0.5")

            # 2. Second check in same session does NOT spam
            app._apply_update_result(res, silent_on_error=True)
            self.assertIsNone(app._update_available_dialog)

            # 3. Restoring window from tray opens the compact popup ONCE
            app.show_window()
            opened = _pump_until(root, lambda: app._update_available_dialog is not None, timeout=2.0)
            self.assertTrue(opened, "Deferred Update Available popup must open after show_window()")
            dlg = app._update_available_dialog
            self.assertIsNotNone(dlg)
            self.assertEqual(dlg._latest_version, "1.0.5")

            # 4. Clicking "Later" dismisses for this app run while keeping footer pill & red dots
            dlg._btn_later._command()
            root.update()
            self.assertIsNone(app._update_available_dialog)
            self.assertIn("1.0.5", app._dismissed_update_popup_versions)
            self.assertTrue(bool(app.footer_update_btn.winfo_manager()))

            # 5. Re-applying same result in same session does NOT re-open popup
            app._apply_update_result(res, silent_on_error=True)
            root.update()
            self.assertIsNone(app._update_available_dialog)
            self.assertEqual(errs, [])
        finally:
            app.exit_application(stop_running_overlay=False)
            root.destroy()

    def test_pep_hud_test_mode_suppresses_auto_popup_unless_explicitly_opened(self) -> None:
        os.environ["PEP_HUD_TEST_MODE"] = "1"
        root, app, errs = self._make_app()
        try:
            res = _sample_update_result("1.0.5")
            app._apply_update_result(res, silent_on_error=True)
            root.update()
            self.assertIsNone(app._update_available_dialog)
            # Explicit open still works in test mode
            dlg = app.open_update_available_dialog(res, show=False)
            self.assertIsNotNone(dlg)
            self.assertEqual(dlg._latest_version, "1.0.5")
            self.assertEqual(errs, [])
        finally:
            app.exit_application(stop_running_overlay=False)
            root.destroy()

    def test_download_progress_cancel_error_retry_and_install_confirmation_flow(self) -> None:
        res = _sample_update_result("1.0.5")
        attempt_counter = {"n": 0}
        confirm_applied = {"called": False}
        download_gate = threading.Event()
        progress_seen: list[str] = []

        def fake_download(result, dest_dir, *, progress_callback=None, phase_callback=None, cancel_event=None):
            attempt_counter["n"] += 1
            n = attempt_counter["n"]
            if phase_callback:
                phase_callback("downloading")
            if n == 1:
                # Attempt 1: emit live progress then wait for user Cancel
                if progress_callback:
                    progress_callback(25_000_000, 100_000_000, 10_000_000.0, 7.5)
                download_gate.wait(timeout=3.0)
                if cancel_event is not None and cancel_event.is_set():
                    from fishing_intelligence.updater import UpdateCancelledError
                    raise UpdateCancelledError("cancelled")
            if n == 2:
                # Attempt 2: fail with raw local path to verify redaction + Retry button
                raise RuntimeError(r"network timeout at C:\Users\TestUser\secret\pep.zip UID:123456789")
            # Attempt 3: succeed with live chunk progress -> verifying -> staged
            if progress_callback:
                progress_callback(50_000_000, 100_000_000, 12_500_000.0, 4.0)
                progress_callback(100_000_000, 100_000_000, 12_500_000.0, 0.0)
            if phase_callback:
                phase_callback("verifying")
            zp = Path(dest_dir) / result.asset.name
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr("PEP-HUD-v1.0.5/PEP-HUD.exe", b"stub-exe")
            return zp

        def fake_apply(zip_path, app_root, **kw):
            confirm_applied["called"] = True
            return (Path(app_root), Path(zip_path))

        root, app, errs = self._make_app(
            download_update_fn=fake_download,
            apply_update_fn=fake_apply,
        )
        try:
            app._hidden_to_tray = True
            app._apply_update_result(res, silent_on_error=True)
            app.notebook.select(app.tab_settings)
            app.select_settings_section("updates")
            root.update()

            # 1. Start download -> verify live progress bar + MB/MB + MB/s + ETA + Cancel
            self.assertTrue(app.apply_update_async())
            got_prog = _pump_until(
                root,
                lambda: "MB/s" in app._update_progress_meta_var.get() and app._update_pct_var.get() == "25%",
                timeout=3.0,
            )
            self.assertTrue(got_prog, f"Expected live progress telemetry, got meta={app._update_progress_meta_var.get()!r} pct={app._update_pct_var.get()!r}")
            progress_seen.append(app._update_progress_meta_var.get())

            # Cancel mid-download -> resets UI state cleanly (never stuck disabled!)
            self.assertTrue(app.cancel_update())
            download_gate.set()
            cancelled = _pump_until(root, lambda: not app._update_in_progress, timeout=3.0)
            self.assertTrue(cancelled)
            self.assertEqual(app.apply_update_btn.cget("state"), "normal")
            self.assertFalse(app._update_progress_visible)

            # 2. Retry -> Attempt 2 fails -> error sanitized (no raw username/UID) + Retry button visible!
            self.assertTrue(app.apply_update_async())
            failed = _pump_until(root, lambda: not app._update_in_progress and app._update_error_visible, timeout=3.0)
            self.assertTrue(failed)
            self.assertTrue(bool(app.retry_update_btn.winfo_manager()))
            self.assertNotIn("TestUser", app._update_status_var.get())
            self.assertNotIn("123456789", app._update_status_var.get())
            self.assertEqual(app.apply_update_btn.cget("state"), "normal")

            # 3. Click Retry button -> Attempt 3 succeeds -> opens Install Confirmation Popup (NEVER auto-kills!)
            app.retry_update_btn._command()
            staged_ok = _pump_until(
                root,
                lambda: app._has_ready_staged_update() and app._update_confirm_dialog is not None,
                timeout=4.0,
            )
            self.assertTrue(staged_ok, "Install Confirmation Popup must open after SHA-256 staging")
            self.assertFalse(confirm_applied["called"], "Must NEVER auto-install before user confirms")
            self.assertFalse(app._closed)

            # 4. Click "Install Later" -> keeps app open & staged update preserved with clear ready button!
            cdlg = app._update_confirm_dialog
            self.assertIsNotNone(cdlg)
            cdlg._btn_later._command()
            root.update()
            self.assertIsNone(app._update_confirm_dialog)
            self.assertFalse(app._closed)
            self.assertTrue(app._has_ready_staged_update())
            self.assertIn("1.0.5", app.apply_update_btn.cget("text"))

            # 5. Clicking footer [↓ v1.0.5 ●] when already staged opens Install Confirmation Popup immediately!
            self.assertTrue(app.on_footer_update_click())
            root.update()
            self.assertIsNotNone(app._update_confirm_dialog)

            # 6. Click "Install & Restart Now" -> triggers confirm_install_staged_update() cleanly!
            app._update_confirm_dialog._btn_install_now._command()
            root.update()
            self.assertTrue(confirm_applied["called"])
            self.assertTrue(app._closed)
            self.assertEqual(errs, [])
        finally:
            if not app._closed:
                app.exit_application(stop_running_overlay=False)
            root.destroy()

    def test_updater_emits_stage_progress_events(self) -> None:
        payload = b"PK\x03\x04" + b"x" * 131072
        digest = hashlib.sha256(payload).hexdigest()
        res = _sample_update_result("1.0.5")
        events: list[UpdateProgress] = []

        class _FakeResp:
            def __init__(self, data: bytes) -> None:
                self._data = data
                self._pos = 0
                self.headers = {"Content-Length": str(len(data))}

            def read(self, n: int = -1) -> bytes:
                if n is None or n < 0:
                    out = self._data[self._pos:]
                    self._pos = len(self._data)
                    return out
                out = self._data[self._pos:self._pos + n]
                self._pos += len(out)
                return out

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_opener(req):
            if req.full_url.endswith("SHA256SUMS.txt"):
                return _FakeResp(f"{digest}  {res.asset.name}\n".encode("utf-8"))
            return _FakeResp(payload)

        out_path = download_and_verify_update(
            res,
            self.tmp_dir / "dl",
            opener=fake_opener,
            stage_progress_callback=events.append,
            chunk_size=16384,
        )
        self.assertTrue(out_path.is_file())
        stages = [e.stage for e in events]
        self.assertIn("downloading", stages)
        self.assertIn("verifying", stages)
        self.assertEqual(events[-1].stage, "verifying")
        self.assertEqual(events[-1].downloaded_bytes, len(payload))

    def test_in_app_2_column_changelog_modal_does_not_open_browser(self) -> None:
        opened_urls: list[str] = []
        root, app, errs = self._make_app(open_url_fn=lambda u: (opened_urls.append(u), True)[1])
        try:
            app.notebook.select(app.tab_settings)
            app.select_settings_section("updates")
            root.update()
            # Clicking "Nhật ký cập nhật ›" opens native in-app modal and NEVER launches browser
            app.updates_changelog_btn._command()
            root.update()
            self.assertEqual(opened_urls, [], "Changelog button must NOT open external browser")
            dlg = app._changelog_dialog
            self.assertIsNotNone(dlg)
            self.assertTrue(dlg.winfo_exists())
            vers = [e["version"] for e in dlg._changelog_entries]
            self.assertIn("1.0.4", vers)
            self.assertIn("1.0.3", vers)
            # Switch version cleanly on left column
            dlg._changelog_select_version("1.0.3")
            root.update()
            self.assertEqual(dlg._changelog_selected_state["version"], "1.0.3")
            body_txt = dlg._changelog_body_text.get("1.0", "end")
            self.assertNotIn("###", body_txt)
            self.assertNotIn("**", body_txt)
            self.assertIn("· ", body_txt)
            dlg._btn_close._command()
            root.update()
            self.assertIsNone(app._changelog_dialog)
            self.assertEqual(errs, [])
        finally:
            app.exit_application(stop_running_overlay=False)
            root.destroy()

    def test_auto_stop_overlay_on_game_exit_and_prelaunch_guard(self) -> None:
        state = {"game": False, "overlay": False, "starts": 0, "stops": 0}

        def start_fn() -> int:
            state["overlay"] = True
            state["starts"] += 1
            return 4242 + state["starts"]

        def stop_fn() -> bool:
            was = state["overlay"]
            state["overlay"] = False
            state["stops"] += 1
            return was

        root, app, errs = self._make_app(
            game_running_fn=lambda: state["game"],
            overlay_running_fn=lambda: state["overlay"],
            start_overlay_fn=start_fn,
            stop_overlay_fn=stop_fn,
        )
        try:
            app._auto_start_game_var.set(True)
            # 1. Edge case: user manually starts Overlay BEFORE game opens -> must NOT self-terminate!
            app.start_overlay()
            self.assertTrue(state["overlay"])
            self.assertFalse(app._overlay_had_live_game)
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=100.0))
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=110.0))
            self.assertTrue(state["overlay"], "Must wait cleanly when started before PetitPlanet.exe")

            # 2. Game opens -> tracked as live game
            state["game"] = True
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=120.0))
            self.assertTrue(app._overlay_had_live_game)

            # 3. Game exits -> debounce holds before 2.0s, then auto-stops cleanly!
            state["game"] = False
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=125.0))
            self.assertTrue(state["overlay"])
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=126.5))
            self.assertTrue(state["overlay"])
            self.assertTrue(app._maybe_auto_stop_overlay_on_game_exit(now=127.2))
            self.assertFalse(state["overlay"])
            self.assertEqual(state["stops"], 1)
            # Must NOT block future auto-start when user relaunches PetitPlanet.exe!
            self.assertIsNone(app._manual_stopped_game_pid)
            self.assertEqual(app.overlay_toggle_btn.cget("text"), app._t("controls.start_overlay"))

            # 4. New game launches -> auto-starts Overlay cleanly!
            state["game"] = True
            self.assertTrue(app._maybe_auto_start_overlay_with_game())
            self.assertTrue(state["overlay"])
            self.assertEqual(state["starts"], 2)
            self.assertEqual(errs, [])
        finally:
            app.exit_application(stop_running_overlay=False)
            root.destroy()

    def test_tray_tooltip_shortened_and_compact_menu_dimensions(self) -> None:
        tip_vi = build_tray_tooltip(attached=True, overlay_running=True, locale="vi")
        self.assertEqual(tip_vi, "PEP HUD · Đang kết nối")
        self.assertNotIn("v1.0.", tip_vi)

        tip_wait_vi = build_tray_tooltip(attached=False, overlay_running=False, locale="vi")
        self.assertEqual(tip_wait_vi, "PEP HUD · Chờ game")

        tip_stop_vi = build_tray_tooltip(attached=True, overlay_running=False, locale="vi")
        self.assertEqual(tip_stop_vi, "PEP HUD · Đã dừng")

        tip_upd_vi = build_tray_tooltip(
            attached=True, overlay_running=True, locale="vi",
            update_available=True, latest_version="1.0.5",
        )
        self.assertEqual(tip_upd_vi, "PEP HUD · Có bản mới v1.0.5")

        tip_en = build_tray_tooltip(attached=True, overlay_running=True, locale="en")
        self.assertEqual(tip_en, "PEP HUD · Connected")
        self.assertNotIn("v1.0.", tip_en)

        # Verify compact TrayFloatingMenu sizing (~214-268px wide, compact height)
        root = tk.Tk()
        root.withdraw()
        try:
            menu = TrayFloatingMenu(root, on_command=lambda _cid: None)
            items = build_tray_menu_items(attached=True, overlay_running=True, locale="vi", update_available=True)
            w, h = menu._measure_dimensions(items)
            self.assertLessEqual(w, 268)
            self.assertGreaterEqual(w, 214)
            self.assertLessEqual(h, 290)
        finally:
            root.destroy()

    def test_feedback_preview_redaction_and_relay_category(self) -> None:
        self.assertEqual(FEEDBACK_TYPES, ("feature", "ui_ux", "performance", "other"))
        prev = build_feedback_preview(
            feedback_type="ui_ux",
            user_summary="Compact status bar option for UID 123456789",
            user_details=r"Please add slider in C:\Users\MyName\PEP-HUD\data",
            app_version="1.0.4",
            ui_language="vi",
        )
        self.assertEqual(prev.category, "feedback")
        self.assertEqual(prev.redacted_logs, "")
        self.assertIn("enhancement", prev.labels)
        self.assertNotIn("123456789", prev.title)
        self.assertNotIn("MyName", prev.body_markdown)

        fb_url = build_feedback_fallback_url(prev)
        self.assertIn("labels=enhancement", fb_url)

        captured_payload: dict = {}

        def fake_post(url, payload, headers, timeout):
            captured_payload.update(payload)
            return 201, {"ok": True, "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/99", "issue_number": 99}

        res = submit_issue_via_relay(
            prev,
            consent_confirmed=True,
            relay_url="https://pep-hud.vercel.app/api/report",
            http_post_fn=fake_post,
            http_get_fn=lambda _u, _h, _t: (200, {}),
        )
        self.assertEqual(captured_payload.get("category"), "feedback")
        self.assertFalse(captured_payload.get("is_crash"))
        self.assertEqual(res.issue_number, 99)

    def test_benign_alt_tab_and_game_exit_produce_zero_warning_logs(self) -> None:
        import logging
        from fishing_intelligence.overlay import DesktopOverlay

        # 1. Benign capture messages must be recognized so they demote to DEBUG (0 WARNING/ERROR)
        for msg in (
            "capture unavailable: selected window is not foreground",
            "capture unavailable: selected window is no longer valid",
            "window minimized",
            "window closed",
            "idle",
        ):
            self.assertTrue(
                DesktopOverlay._is_benign_capture_degraded_message(msg),
                f"Expected benign classification for: {msg!r}",
            )
        self.assertFalse(
            DesktopOverlay._is_benign_capture_degraded_message("WGC DXGI_ERROR_DEVICE_REMOVED")
        )

        # 2. [CAPTURE_NO_FRAMES_10S] must reset/pause while game is Alt-Tabbed (focus_valid=False)
        ov = object.__new__(DesktopOverlay)
        clock_val = [100.0]
        ov._clock = lambda: clock_val[0]
        ov._validated_target = object()
        ov._health_attached_since = 100.0
        ov._health_first_frame_at = None
        ov._silent_fault_times = {}
        ov._active_uid = None
        ov._sampled_uid_obs = None
        ov.observer = None

        overlay_logger = logging.getLogger("fishing_intelligence.overlay")
        emitted: list[logging.LogRecord] = []

        class _CapHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                if record.levelno >= logging.WARNING:
                    emitted.append(record)

        handler = _CapHandler()
        overlay_logger.addHandler(handler)
        try:
            # 15s elapsed while game is unfocused / Alt-Tabbed -> 0 WARNINGs!
            clock_val[0] = 115.0
            ov._check_silent_health_faults(frame=None, target=ov._validated_target, focus_valid=False)
            self.assertEqual(emitted, [], "Alt-Tab must NOT trigger CAPTURE_NO_FRAMES_10S warning")

            # 5s after returning to foreground -> still < 10s -> 0 WARNINGs!
            clock_val[0] = 120.0
            ov._check_silent_health_faults(frame=None, target=ov._validated_target, focus_valid=True)
            self.assertEqual(emitted, [])

            # 11s of continuous foreground with 0 frames -> genuine CAPTURE_NO_FRAMES_10S WARNING!
            clock_val[0] = 126.0
            ov._check_silent_health_faults(frame=None, target=ov._validated_target, focus_valid=True)
            self.assertEqual(len(emitted), 1)
            self.assertIn("CAPTURE_NO_FRAMES_10S", emitted[0].getMessage())
        finally:
            overlay_logger.removeHandler(handler)


if __name__ == "__main__":
    unittest.main()
