# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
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
            app._hidden_to_tray = True
            app._apply_update_result(res, silent_on_error=True)
            self.assertIsNone(app._update_available_dialog)
            self.assertIs(app._pending_update_popup_result, res)
            self.assertTrue(bool(app.footer_update_btn.winfo_manager()))
            self.assertEqual(app.footer_update_btn.cget("text"), "v1.0.5")

            app._apply_update_result(res, silent_on_error=True)
            self.assertIsNone(app._update_available_dialog)

            app.show_window()
            opened = _pump_until(root, lambda: app._update_available_dialog is not None, timeout=2.0)
            self.assertTrue(opened, "Deferred Update Available popup must open after show_window()")
            dlg = app._update_available_dialog
            self.assertIsNotNone(dlg)
            self.assertEqual(dlg._latest_version, "1.0.5")

            dlg._btn_later._command()
            root.update()
            self.assertIsNone(app._update_available_dialog)
            self.assertIn("1.0.5", app._dismissed_update_popup_versions)
            self.assertTrue(bool(app.footer_update_btn.winfo_manager()))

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
                if progress_callback:
                    progress_callback(25_000_000, 100_000_000, 10_000_000.0, 7.5)
                download_gate.wait(timeout=3.0)
                if cancel_event is not None and cancel_event.is_set():
                    from fishing_intelligence.updater import UpdateCancelledError
                    raise UpdateCancelledError("cancelled")
            if n == 2:
                raise RuntimeError(r"network timeout at C:\Users\TestUser\secret\pep.zip UID:123456789")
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

            top_packed = [w for w in app._updates_btn_row.winfo_children() if w.winfo_manager()]
            self.assertEqual(len(top_packed), 3)
            self.assertIn("1.0.5", app.check_updates_btn.cget("text"))
            self.assertFalse(bool(app.apply_update_btn.winfo_manager()))

            self.assertTrue(app.apply_update_async())
            got_prog = _pump_until(
                root,
                lambda: "MB/s" in app._update_progress_meta_var.get() and app._update_pct_var.get() == "25%",
                timeout=3.0,
            )
            self.assertTrue(got_prog, f"Expected live progress telemetry, got meta={app._update_progress_meta_var.get()!r} pct={app._update_pct_var.get()!r}")
            progress_seen.append(app._update_progress_meta_var.get())
            self.assertEqual(len([w for w in app._updates_btn_row.winfo_children() if w.winfo_manager()]), 3)
            self.assertEqual(app.check_updates_btn.cget("state"), "disabled")
            self.assertFalse(bool(app.apply_update_btn.winfo_manager()))
            self.assertIs(app.cancel_update_btn.master, app._update_progress_bottom)
            self.assertTrue(bool(app.cancel_update_btn.winfo_manager()))

            self.assertTrue(app.cancel_update())
            download_gate.set()
            cancelled = _pump_until(root, lambda: not app._update_in_progress, timeout=3.0)
            self.assertTrue(cancelled)
            self.assertEqual(app.apply_update_btn.cget("state"), "normal")
            self.assertFalse(app._update_progress_visible)

            self.assertTrue(app.apply_update_async())
            failed = _pump_until(root, lambda: not app._update_in_progress and app._update_error_visible, timeout=3.0)
            self.assertTrue(failed)
            self.assertTrue(bool(app.retry_update_btn.winfo_manager()))
            self.assertNotIn("TestUser", app._update_status_var.get())
            self.assertNotIn("123456789", app._update_status_var.get())
            self.assertEqual(app.apply_update_btn.cget("state"), "normal")

            app.retry_update_btn._command()
            staged_ok = _pump_until(
                root,
                lambda: app._has_ready_staged_update() and app._update_confirm_dialog is not None,
                timeout=4.0,
            )
            self.assertTrue(staged_ok, "Install Confirmation Popup must open after SHA-256 staging")
            self.assertFalse(confirm_applied["called"], "Must NEVER auto-install before user confirms")
            self.assertFalse(app._closed)

            cdlg = app._update_confirm_dialog
            self.assertIsNotNone(cdlg)
            cdlg._btn_later._command()
            root.update()
            self.assertIsNone(app._update_confirm_dialog)
            self.assertFalse(app._closed)
            self.assertTrue(app._has_ready_staged_update())
            self.assertIn("1.0.5", app.apply_update_btn.cget("text"))
            self.assertIs(app.apply_update_btn.master, app._update_progress_bottom)
            self.assertTrue(bool(app.apply_update_btn.winfo_manager()))
            self.assertEqual(len([w for w in app._updates_btn_row.winfo_children() if w.winfo_manager()]), 3)
            self.assertEqual(app.check_updates_btn.cget("state"), "normal")

            self.assertTrue(app.on_footer_update_click())
            root.update()
            self.assertIsNotNone(app._update_confirm_dialog)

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
            app.updates_changelog_btn._command()
            root.update()
            self.assertEqual(opened_urls, [], "Changelog button must NOT open external browser")
            dlg = app._changelog_dialog
            self.assertIsNotNone(dlg)
            self.assertTrue(dlg.winfo_exists())
            vers = [e["version"] for e in dlg._changelog_entries]
            self.assertIn("1.0.4", vers)
            self.assertIn("1.0.3", vers)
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
            app.start_overlay()
            self.assertTrue(state["overlay"])
            self.assertFalse(app._overlay_had_live_game)
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=100.0))
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=110.0))
            self.assertTrue(state["overlay"], "Must wait cleanly when started before PetitPlanet.exe")

            state["game"] = True
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=120.0))
            self.assertTrue(app._overlay_had_live_game)

            state["game"] = False
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=125.0))
            self.assertTrue(state["overlay"])
            self.assertFalse(app._maybe_auto_stop_overlay_on_game_exit(now=126.5))
            self.assertTrue(state["overlay"])
            self.assertTrue(app._maybe_auto_stop_overlay_on_game_exit(now=127.2))
            self.assertFalse(state["overlay"])
            self.assertEqual(state["stops"], 1)
            self.assertIsNone(app._manual_stopped_game_pid)
            self.assertEqual(app.overlay_toggle_btn.cget("text"), app._t("controls.start_overlay"))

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
            clock_val[0] = 115.0
            ov._check_silent_health_faults(frame=None, target=ov._validated_target, focus_valid=False)
            self.assertEqual(emitted, [], "Alt-Tab must NOT trigger CAPTURE_NO_FRAMES_10S warning")

            clock_val[0] = 120.0
            ov._check_silent_health_faults(frame=None, target=ov._validated_target, focus_valid=True)
            self.assertEqual(emitted, [])

            clock_val[0] = 126.0
            ov._check_silent_health_faults(frame=None, target=ov._validated_target, focus_valid=True)
            self.assertEqual(len(emitted), 1)
            self.assertIn("CAPTURE_NO_FRAMES_10S", emitted[0].getMessage())
        finally:
            overlay_logger.removeHandler(handler)

    def test_cdn_head_probe_zero_api_when_up_to_date_and_403_falls_back_to_cdn_sha256sums(self) -> None:
        import io
        import json
        from urllib.error import HTTPError
        from fishing_intelligence.updater import (
            GITHUB_RELEASES_LATEST_WEB_URL,
            GITHUB_RELEASE_BY_TAG_API_URL,
            PERIODIC_UPDATE_CHECK_INTERVAL_S,
            PERIODIC_UPDATE_CHECK_JITTER_MAX_S,
            STARTUP_UPDATE_CHECK_DELAY_MS,
            TRAY_RESTORE_UPDATE_CHECK_COOLDOWN_S,
            check_for_update,
            compute_periodic_update_delay_ms,
        )

        self.assertEqual(STARTUP_UPDATE_CHECK_DELAY_MS, 4000)
        self.assertEqual(PERIODIC_UPDATE_CHECK_INTERVAL_S, 7200)
        self.assertEqual(PERIODIC_UPDATE_CHECK_JITTER_MAX_S, 900)
        self.assertEqual(TRAY_RESTORE_UPDATE_CHECK_COOLDOWN_S, 1800)
        self.assertEqual(compute_periodic_update_delay_ms(rng=lambda a, b: a), 7_200_000)
        self.assertEqual(compute_periodic_update_delay_ms(rng=lambda a, b: b), 8_100_000)

        class _FakeResp:
            def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
                self.status = status
                self._body = body
                self.headers = headers

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        uptodate_calls: list[tuple[str, str]] = []

        def opener_uptodate(req):
            uptodate_calls.append((req.get_method(), req.full_url))
            if req.full_url == GITHUB_RELEASES_LATEST_WEB_URL:
                raise HTTPError(
                    req.full_url, 302, "Found",
                    {"Location": "https://github.com/LongLeo287/PEP-HUD/releases/tag/v1.0.5"},
                    io.BytesIO(b""),
                )
            raise AssertionError(f"Up-to-date probe must NOT call {req.full_url}")

        r_same = check_for_update(
            current_version="1.0.5",
            use_cdn_probe=True,
            cache_path=self.data_dir / "cache-same.json",
            opener=opener_uptodate,
        )
        self.assertEqual(r_same.status, "up_to_date")
        self.assertFalse(r_same.update_available)
        self.assertEqual(r_same.latest_version, "1.0.5")
        self.assertEqual(uptodate_calls, [("HEAD", GITHUB_RELEASES_LATEST_WEB_URL)])

        fb_calls: list[tuple[str, str]] = []
        fake_sha = "a" * 64
        sums_body = (
            f"{fake_sha}  PEP-HUD-v1.0.6-win64-portable.zip\n"
            f"{'b' * 64}  PEP-HUD-v1.0.6-win64-Setup.exe\n"
        ).encode("utf-8")
        expected_tag_api = GITHUB_RELEASE_BY_TAG_API_URL.format(tag="v1.0.6")
        expected_sums_url = "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.6/SHA256SUMS.txt"

        def opener_403_cdn_fallback(req):
            fb_calls.append((req.get_method(), req.full_url))
            self.assertNotIn("vercel.app", req.full_url)
            if req.full_url == GITHUB_RELEASES_LATEST_WEB_URL:
                raise HTTPError(
                    req.full_url, 302, "Found",
                    {"Location": "https://github.com/LongLeo287/PEP-HUD/releases/tag/v1.0.6"},
                    io.BytesIO(b""),
                )
            if req.full_url == expected_tag_api:
                raise HTTPError(req.full_url, 403, "API rate limit exceeded", {}, io.BytesIO(b"rate limit"))
            if req.full_url == expected_sums_url:
                return _FakeResp(200, sums_body, {})
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        r_fb = check_for_update(
            current_version="1.0.5",
            use_cdn_probe=True,
            cache_path=self.data_dir / "cache-fb.json",
            opener=opener_403_cdn_fallback,
        )
        self.assertEqual(r_fb.status, "update_available")
        self.assertTrue(r_fb.update_available)
        self.assertEqual(r_fb.latest_version, "1.0.6")
        self.assertIsNotNone(r_fb.asset)
        self.assertEqual(r_fb.asset.name, "PEP-HUD-v1.0.6-win64-portable.zip")
        self.assertIsNotNone(r_fb.checksum_asset)
        self.assertEqual(r_fb.checksum_asset.download_url, expected_sums_url)
        self.assertEqual(
            fb_calls,
            [
                ("HEAD", GITHUB_RELEASES_LATEST_WEB_URL),
                ("GET", expected_tag_api),
                ("GET", expected_sums_url),
            ],
        )

        cache_etag = self.data_dir / "cache-etag.json"
        gh_payload = {
            "tag_name": "v1.0.6",
            "html_url": "https://github.com/LongLeo287/PEP-HUD/releases/tag/v1.0.6",
            "body": "## Highlights\n- Daily Checklist v2",
            "assets": [
                {
                    "name": "PEP-HUD-v1.0.6-win64-portable.zip",
                    "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.6/PEP-HUD-v1.0.6-win64-portable.zip",
                    "size": 98_000_000,
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": expected_sums_url,
                    "size": 256,
                },
            ],
        }
        etag_inm_seen: list[str | None] = []

        def opener_etag(req):
            if req.full_url == GITHUB_RELEASES_LATEST_WEB_URL:
                raise HTTPError(
                    req.full_url, 302, "Found",
                    {"Location": "https://github.com/LongLeo287/PEP-HUD/releases/tag/v1.0.6"},
                    io.BytesIO(b""),
                )
            inm = req.get_header("If-none-match")
            etag_inm_seen.append(inm)
            if inm == 'W/"etag-v106"':
                raise HTTPError(req.full_url, 304, "Not Modified", {"ETag": 'W/"etag-v106"'}, io.BytesIO(b""))
            return _FakeResp(200, json.dumps(gh_payload).encode("utf-8"), {"ETag": 'W/"etag-v106"'})

        r_e1 = check_for_update(current_version="1.0.5", use_cdn_probe=True, cache_path=cache_etag, opener=opener_etag)
        r_e2 = check_for_update(current_version="1.0.5", use_cdn_probe=True, cache_path=cache_etag, opener=opener_etag)
        self.assertEqual(r_e1.status, "update_available")
        self.assertEqual(r_e2.status, "update_available")
        self.assertEqual(r_e2.latest_version, "1.0.6")
        self.assertEqual(etag_inm_seen, [None, 'W/"etag-v106"'])

    def test_periodic_recheck_tray_restore_recheck_and_silent_error_preserves_pill(self) -> None:
        from fishing_intelligence.updater import TRAY_RESTORE_UPDATE_CHECK_COOLDOWN_S

        check_calls: list[int] = []
        responses: list[UpdateCheckResult] = [
            UpdateCheckResult(status="up_to_date", current_version="1.0.4", edition="unified", update_available=False, latest_version="1.0.4"),
            _sample_update_result("1.0.5"),
            UpdateCheckResult(status="error", current_version="1.0.4", edition="unified", error="transient timeout"),
        ]

        def fake_check(*, current_version: str, edition: str):
            idx = len(check_calls)
            check_calls.append(idx)
            return responses[min(idx, len(responses) - 1)]

        root, app, errs = self._make_app(
            auto_check_on_startup=True,
            check_updates_fn=fake_check,
        )
        try:
            self.assertIsNotNone(app._periodic_update_job)
            if app._startup_update_job is not None:
                root.after_cancel(app._startup_update_job)
                app._startup_update_job = None
            app._run_startup_update_check()
            self.assertTrue(_pump_until(root, lambda: len(check_calls) == 1 and not app._update_in_progress, timeout=2.0))
            self.assertFalse(bool(app.footer_update_btn.winfo_manager()))

            app._hidden_to_tray = True
            app._run_periodic_update_check()
            self.assertTrue(
                _pump_until(
                    root,
                    lambda: len(check_calls) == 2 and bool(app.footer_update_btn.winfo_manager()),
                    timeout=2.0,
                )
            )
            self.assertEqual(app.footer_update_btn.cget("text"), "v1.0.5")
            self.assertIsNone(app._update_available_dialog)
            self.assertIsNotNone(app._pending_update_popup_result)
            self.assertIsNotNone(app._periodic_update_job)

            app._last_update_check_monotonic = time.monotonic() - (TRAY_RESTORE_UPDATE_CHECK_COOLDOWN_S + 30.0)
            app.show_window()
            self.assertTrue(
                _pump_until(
                    root,
                    lambda: len(check_calls) == 3 and not app._update_in_progress and app._update_available_dialog is not None,
                    timeout=3.0,
                )
            )
            self.assertTrue(bool(app.footer_update_btn.winfo_manager()))
            self.assertEqual(app.footer_update_btn.cget("text"), "v1.0.5")
            self.assertEqual(errs, [])
        finally:
            app.exit_application(stop_running_overlay=False)
            root.destroy()


if __name__ == "__main__":
    unittest.main()
