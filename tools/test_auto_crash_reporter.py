# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused tests for player-friendly Issue Reporter polish and automatic crash recovery.

Covers:
1. Default category ``general`` ("Không rõ / Lỗi chung" / "Not sure / General issue"),
   all 6 player-friendly categories, legacy alias normalization, localized ``BẬT``/``TẮT``
   (VI) and ``ON``/``OFF`` (EN) toggle labels, and strict OS window title ``"PEP HUD"``.
2. 15/15 locale JSON key parity with verified VI, crisp EN, and exact EN fallback.
3. Global exception hooks (``sys.excepthook`` / ``threading.excepthook``) writing
   atomically redacted ``pending-crash-report.json`` with zero UID/path/token leaks.
4. Stale ``crash-sentinel.json`` (dead PID, ``clean_exit=False``) auto-opening Issue
   Reporter ONCE on next startup, consuming marker so second startup does not nag.
5. Clean exit (``clean_exit=True``) never triggers auto-open.
6. Deferred crash prompt when ``start_minimized=True`` opens only after ``show_window()``.
7. Unexpected Overlay subprocess exit / flash-exit triggers auto-open ONCE (no stacked
   duplicate dialogs); user-clicked Stop never triggers crash prompt.
8. Startup fatal crash in ``app_main.main()`` and standalone fallback Tk dialog safety.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from fishing_intelligence import app_main, crash_guard, overlay as overlay_mod
from fishing_intelligence.crash_guard import (
    CrashReportRecord,
    clear_pending_crash_report,
    consume_pending_crash_report,
    crash_sentinel_path,
    install_crash_hooks,
    mark_clean_exit,
    mark_process_started,
    pending_crash_report_path,
    record_exception_crash,
    show_standalone_crash_dialog,
)
from fishing_intelligence.error_log import close_manager_error_logging
from fishing_intelligence.i18n import (
    APP_VERSION,
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    t,
    validate_all_locale_packs,
)
from fishing_intelligence.issue_reporter import (
    DEFAULT_ISSUE_CATEGORY,
    ISSUE_CATEGORIES,
    GitHubIssueReporter,
    build_redacted_diagnostic_preview,
    normalize_issue_category,
)
from fishing_intelligence.launcher_profiles import ProfileStore
from fishing_intelligence.onboarding import complete_onboarding
from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore


class _FakeExitedPopen:
    def __init__(self, returncode: int | None, pid: int = 44444) -> None:
        self.returncode = returncode
        self.pid = pid

    def poll(self) -> int | None:
        return self.returncode


class _MemoryTokenStore:
    def __init__(self, token: str | None = None) -> None:
        self._token = token

    def has_token(self) -> bool:
        return bool(self._token)

    def load(self) -> str | None:
        return self._token

    def save(self, token: str) -> None:
        self._token = token.strip() or None

    def clear(self) -> None:
        self._token = None


class IssueReporterPolishAndLocaleTests(unittest.TestCase):
    def test_six_player_friendly_categories_default_general_and_legacy_aliases(self) -> None:
        self.assertEqual(DEFAULT_ISSUE_CATEGORY, "general")
        keys = [k for k, _lbl in ISSUE_CATEGORIES]
        self.assertEqual(
            keys,
            ["general", "recognition", "overlay", "orders", "crash", "feature"],
        )
        self.assertEqual(t("report_issue.cat_general", "vi"), "Không rõ / Lỗi chung")
        self.assertEqual(t("report_issue.cat_general", "en"), "Not sure / General issue")
        self.assertEqual(t("report_issue.cat_recognition", "vi"), "Không nhận diện / Đếm sai")
        self.assertEqual(t("report_issue.cat_recognition", "en"), "Detection / Wrong count")
        self.assertEqual(t("report_issue.cat_overlay", "vi"), "Overlay hiển thị / Vị trí")
        self.assertEqual(t("report_issue.cat_overlay", "en"), "Overlay display / Position")
        self.assertEqual(t("report_issue.cat_orders", "vi"), "Đơn hàng")
        self.assertEqual(t("report_issue.cat_orders", "en"), "Orders")
        self.assertEqual(t("report_issue.cat_crash", "vi"), "Treo / Đóng bất ngờ")
        self.assertEqual(t("report_issue.cat_crash", "en"), "Crash / Unexpected exit")
        self.assertEqual(t("report_issue.cat_feature", "vi"), "Góp ý / Tính năng")
        self.assertEqual(t("report_issue.cat_feature", "en"), "Feedback / Feature request")

        # Legacy aliases map cleanly without losing expected labels
        self.assertEqual(normalize_issue_category("bug"), "general")
        self.assertEqual(normalize_issue_category("other"), "general")
        self.assertEqual(normalize_issue_category("updater"), "general")
        self.assertEqual(normalize_issue_category("performance"), "general")
        self.assertEqual(normalize_issue_category("ocr"), "recognition")
        self.assertEqual(normalize_issue_category("overlay_ui"), "overlay")
        self.assertEqual(normalize_issue_category("unknown_xyz"), "general")
        self.assertEqual(normalize_issue_category(None), "general")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            prev_default = build_redacted_diagnostic_preview(
                user_summary="Something feels off",
                user_details="",
                data_dir=data_dir,
            )
            self.assertEqual(prev_default.category, "general")
            self.assertEqual(prev_default.labels, ("user-report", f"v{APP_VERSION}", "bug"))

            prev_legacy_ocr = build_redacted_diagnostic_preview(
                category="ocr",
                user_summary="Wrong fish count",
                user_details="",
                data_dir=data_dir,
            )
            self.assertEqual(prev_legacy_ocr.category, "recognition")
            self.assertIn("ocr", prev_legacy_ocr.labels)

    def test_all_15_locales_have_zero_diff_parity_and_en_fallback(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        en = load_locale_strings("en")
        required_keys = (
            "report_issue.cat_general",
            "report_issue.cat_recognition",
            "report_issue.cat_overlay",
            "report_issue.cat_orders",
            "report_issue.cat_crash",
            "report_issue.cat_feature",
            "report_issue.crash_dialog_title",
            "report_issue.crash_detected_banner",
            "report_issue.crash_summary_prior",
            "report_issue.crash_summary_startup",
            "report_issue.crash_summary_overlay",
            "report_issue.crash_summary_runtime",
        )
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            self.assertEqual(len(strings), len(en), f"Key count mismatch in {code}")
            for key in required_keys:
                self.assertIn(key, strings, f"Missing {key} in {code}")
                self.assertTrue(strings[key].strip(), f"Blank {key} in {code}")
                if code != "vi":
                    self.assertEqual(strings[key], en[key], f"Non-EN fallback mismatch for {key} in {code}")


class CrashGuardUnitTests(unittest.TestCase):
    def test_unhandled_exception_hook_writes_redacted_pending_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            ProfileStore(data_dir / "profiles.sqlite3").save(
                "SecretPlayer",
                "987654321",
                star_code="STAR-PRIVATE-99",
            )

            captured_records: list[CrashReportRecord] = []
            restore = install_crash_hooks(
                data_dir,
                component="manager",
                app_root=Path(tmp),
                started_monotonic=time.monotonic(),
                on_crash_callback=captured_records.append,
            )
            try:
                try:
                    raise RuntimeError(
                        r'Crash for UID=987654321 user=SecretPlayer star=STAR-PRIVATE-99 '
                        r'path="C:\Users\Demo Person\Private Folder\secret.py" '
                        r'tok=ghp_SyntheticFakeToken9988776655 '
                        r'frame=data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUA'
                    )
                except RuntimeError:
                    exc_type, exc_val, exc_tb = sys.exc_info()
                    with mock.patch.object(crash_guard, "_BASE_SYS_EXCEPTHOOK", lambda *_a: None):
                        sys.excepthook(exc_type, exc_val, exc_tb)
            finally:
                restore()
                close_manager_error_logging(data_dir)

            pending_file = pending_crash_report_path(data_dir)
            self.assertTrue(pending_file.is_file())
            raw_text = pending_file.read_text(encoding="utf-8")
            for forbidden in (
                "987654321",
                "SecretPlayer",
                "STAR-PRIVATE-99",
                "Demo Person",
                "Private Folder",
                "ghp_SyntheticFakeToken9988776655",
                "iVBORw0KGgo",
            ):
                self.assertNotIn(forbidden, raw_text, f"Leaked sensitive string: {forbidden}")
            payload = json.loads(raw_text)
            self.assertEqual(payload["component"], "manager")
            self.assertTrue(payload["startup_crash"])
            self.assertEqual(payload["exception_type"], "RuntimeError")
            self.assertEqual(len(captured_records), 1)

            # Consuming returns record once and deletes pending file
            rec1 = consume_pending_crash_report(data_dir, current_pid=os.getpid())
            self.assertIsNotNone(rec1)
            self.assertFalse(pending_file.exists())
            rec2 = consume_pending_crash_report(data_dir, current_pid=os.getpid())
            self.assertIsNone(rec2)

    def test_stale_sentinel_triggers_once_and_clean_exit_never_triggers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)

            # 1. Clean exit -> never triggers
            mark_process_started(data_dir, component="manager", pid=777777)
            mark_clean_exit(data_dir, component="manager", pid=777777)
            self.assertIsNone(
                consume_pending_crash_report(data_dir, current_pid=os.getpid(), pid_alive_fn=lambda _p: False)
            )

            # 2. Stale unclean sentinel (dead PID, clean_exit=False) -> triggers ONCE
            mark_process_started(data_dir, component="manager", pid=888888)
            first = consume_pending_crash_report(
                data_dir,
                current_pid=os.getpid(),
                pid_alive_fn=lambda _p: False,
            )
            self.assertIsNotNone(first)
            assert first is not None
            self.assertEqual(first.reason, "unclean_prior_exit")
            self.assertEqual(first.component, "manager")

            # Second check on same sentinel does NOT re-trigger (consumed=True)
            second = consume_pending_crash_report(
                data_dir,
                current_pid=os.getpid(),
                pid_alive_fn=lambda _p: False,
            )
            self.assertIsNone(second)

    def test_app_main_startup_fatal_crash_invokes_standalone_fallback_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            shown: list[CrashReportRecord] = []

            def _boom(_argv):
                raise RuntimeError(r"Fatal boot error at C:\Users\FakeUser\secret.py UID=123456789")

            try:
                with (
                    mock.patch("fishing_intelligence.manager_window.main", side_effect=_boom),
                    mock.patch("fishing_intelligence.crash_guard.is_interactive_desktop", return_value=True),
                    mock.patch(
                        "fishing_intelligence.crash_guard.show_standalone_crash_dialog",
                        side_effect=lambda rec, **_kw: shown.append(rec),
                    ),
                ):
                    rc = app_main.main(["--data-dir", str(data_dir), "--no-tray"])

                self.assertEqual(rc, 1)
                self.assertEqual(len(shown), 1)
                self.assertTrue(shown[0].startup_crash)
                self.assertNotIn("FakeUser", shown[0].summary)
                self.assertNotIn("123456789", shown[0].summary)
                pending_file = pending_crash_report_path(data_dir)
                self.assertTrue(pending_file.is_file())
                raw = pending_file.read_text(encoding="utf-8")
                self.assertNotIn("FakeUser", raw)
                self.assertNotIn("123456789", raw)
            finally:
                close_manager_error_logging(data_dir)

    def test_overlay_main_unhandled_crash_writes_redacted_report_and_respects_manager_sentinel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            # Mark a live manager sentinel -> overlay should write pending marker, NOT open duplicate standalone dialog
            mark_process_started(data_dir, component="manager", pid=os.getpid())
            standalone_calls: list[CrashReportRecord] = []

            try:
                with (
                    mock.patch.object(
                        overlay_mod,
                        "run_overlay",
                        side_effect=RuntimeError(r"Overlay GPU fail UID=987654321 C:\Users\OverlayUser\x.py"),
                    ),
                    mock.patch("fishing_intelligence.crash_guard.is_interactive_desktop", return_value=True),
                    mock.patch(
                        "fishing_intelligence.crash_guard.show_standalone_crash_dialog",
                        side_effect=lambda rec, **_kw: standalone_calls.append(rec),
                    ),
                ):
                    rc = overlay_mod.main([
                        "--run",
                        "--settings-file",
                        str(data_dir / "overlay-settings.json"),
                        "--status-settings-file",
                        str(data_dir / "status-bar-settings.json"),
                    ])

                self.assertEqual(rc, 1)
                self.assertEqual(standalone_calls, [])
                pending_file = pending_crash_report_path(data_dir)
                self.assertTrue(pending_file.is_file())
                raw = pending_file.read_text(encoding="utf-8")
                self.assertNotIn("987654321", raw)
                self.assertNotIn("OverlayUser", raw)
                payload = json.loads(raw)
                self.assertEqual(payload["component"], "overlay")
                self.assertTrue(payload["startup_crash"])
            finally:
                close_manager_error_logging(data_dir)


class ManagerWindowAutoCrashDialogTests(unittest.TestCase):
    def _require_tk(self) -> None:
        try:
            import tkinter as tk

            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

    def test_dialog_defaults_localized_toggles_and_strict_pep_hud_title(self) -> None:
        self._require_tk()
        from fishing_intelligence.manager_window import PepHudManagerWindow

        for lang, expected_default, expected_on, expected_off in (
            ("vi", "Không rõ / Lỗi chung", "BẬT", "TẮT"),
            ("en", "Not sure / General issue", "ON", "OFF"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                data_dir = Path(tmp) / "data"
                data_dir.mkdir(parents=True, exist_ok=True)
                complete_onboarding(data_dir, language=lang, shortcut_requested=False)
                OverlaySettingsStore(data_dir / "overlay-settings.json").save(
                    OverlaySettings(locale=lang, language=lang)
                )
                mgr = PepHudManagerWindow(
                    data_dir=data_dir,
                    edition="latin",
                    enable_tray=False,
                    start_minimized=True,
                    auto_check_on_startup=False,
                    run_onboarding=False,
                    game_running_fn=lambda: False,
                    overlay_running_fn=lambda: False,
                )
                try:
                    dlg = mgr.open_report_issue_dialog()
                    dlg.withdraw()
                    mgr.root.update_idletasks()

                    self.assertEqual(dlg.title(), "PEP HUD")
                    self.assertEqual(dlg._cat_var.get(), expected_default)
                    self.assertEqual(len(dlg._cat_display_to_key), 6)
                    self.assertEqual(dlg._consent_toggle._on_text, expected_on)
                    self.assertEqual(dlg._consent_toggle._off_text, expected_off)
                    self.assertEqual(dlg._attach_zip_toggle._on_text, expected_on)
                    self.assertEqual(dlg._attach_zip_toggle._off_text, expected_off)
                    self.assertFalse(bool(dlg._consent_var.get()))
                finally:
                    mgr.exit_application(stop_running_overlay=False)

    def test_stale_sentinel_auto_opens_issue_reporter_once_and_clean_exit_does_not(self) -> None:
        self._require_tk()
        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)

            # Seed stale sentinel (dead PID, clean_exit=False)
            mark_process_started(data_dir, component="manager", pid=912345)

            mgr1 = PepHudManagerWindow(
                data_dir=data_dir,
                edition="latin",
                enable_tray=False,
                start_minimized=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
                pid_alive_fn=lambda _p: False,
                crash_prompt_delay_ms=10,
            )
            try:
                mgr1.window.withdraw()
                deadline = time.monotonic() + 2.0
                while mgr1._report_issue_dialog is None and time.monotonic() < deadline:
                    mgr1.root.update()
                    time.sleep(0.01)
                dlg = mgr1._report_issue_dialog
                self.assertIsNotNone(dlg, "Expected stale sentinel to auto-open Issue Reporter")
                assert dlg is not None
                dlg.withdraw()
                self.assertEqual(dlg.title(), "PEP HUD")
                self.assertEqual(dlg._cat_var.get(), "Treo / Đóng bất ngờ")
                self.assertTrue(dlg._crash_notice)
                self.assertFalse(bool(dlg._consent_var.get()))
                self.assertIn("lần chạy trước", dlg._summary_var.get())
            finally:
                # Clean shutdown writes clean_exit=True
                mgr1.exit_application(stop_running_overlay=False)

            sent_data = json.loads(crash_sentinel_path(data_dir).read_text(encoding="utf-8"))
            self.assertTrue(sent_data["clean_exit"])

            # Second startup after clean exit must NOT trigger auto-open
            mgr2 = PepHudManagerWindow(
                data_dir=data_dir,
                edition="latin",
                enable_tray=False,
                start_minimized=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
                pid_alive_fn=lambda _p: False,
                crash_prompt_delay_ms=10,
            )
            try:
                mgr2.window.withdraw()
                for _ in range(8):
                    mgr2.root.update()
                    time.sleep(0.01)
                self.assertIsNone(mgr2._report_issue_dialog)
            finally:
                mgr2.exit_application(stop_running_overlay=False)

    def test_unexpected_overlay_crash_auto_opens_once_without_stacking_and_stop_is_clean(self) -> None:
        self._require_tk()
        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)

            mgr = PepHudManagerWindow(
                data_dir=data_dir,
                edition="latin",
                enable_tray=False,
                start_minimized=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: True,
                overlay_running_fn=lambda: False,
                stop_overlay_fn=lambda: True,
            )
            try:
                mgr.window.withdraw()
                # 1. User-requested Stop with exited process must NOT trigger crash dialog
                mgr._overlay_proc = _FakeExitedPopen(returncode=0)
                mgr._overlay_started_mono = time.monotonic() - 1.0
                mgr._overlay_stop_requested = True
                self.assertIsNone(mgr._check_overlay_process_health())
                self.assertIsNone(mgr._report_issue_dialog)

                # 2. Unexpected non-zero exit triggers crash dialog ONCE
                mgr._overlay_proc = _FakeExitedPopen(returncode=1)
                mgr._overlay_started_mono = time.monotonic() - 2.0
                mgr._overlay_stop_requested = False
                rec = mgr._check_overlay_process_health()
                self.assertIsNotNone(rec)
                assert rec is not None
                self.assertEqual(rec.component, "overlay")
                self.assertEqual(rec.reason, "overlay_flash_exit")
                dlg1 = mgr._report_issue_dialog
                self.assertIsNotNone(dlg1)
                assert dlg1 is not None
                dlg1.withdraw()
                self.assertEqual(dlg1.title(), "PEP HUD")
                self.assertEqual(dlg1._cat_var.get(), "Treo / Đóng bất ngờ")
                self.assertFalse(bool(dlg1._consent_var.get()))

                # 3. Second rapid overlay crash does NOT open a second stacked dialog
                mgr._overlay_proc = _FakeExitedPopen(returncode=2)
                mgr._overlay_started_mono = time.monotonic() - 1.0
                mgr._overlay_stop_requested = False
                mgr._check_overlay_process_health()
                self.assertIs(mgr._report_issue_dialog, dlg1)
            finally:
                mgr.exit_application(stop_running_overlay=False)

    def test_auto_start_does_not_spawn_duplicate_overlay_during_startup_warmup(self) -> None:
        self._require_tk()
        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)
            OverlaySettingsStore(data_dir / "overlay-settings.json").save(
                OverlaySettings(auto_start_overlay_with_game=True)
            )
            starts: list[int] = []
            mgr = PepHudManagerWindow(
                data_dir=data_dir,
                edition="latin",
                enable_tray=False,
                start_minimized=True,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: True,
                overlay_running_fn=lambda: False,
                start_overlay_fn=lambda: (starts.append(1) or 55555),
            )
            try:
                # Initial poll in __init__ may have started once; now simulate an owned child still warming up
                starts.clear()
                mgr._overlay_proc = _FakeExitedPopen(returncode=None, pid=55555)
                self.assertFalse(mgr._maybe_auto_start_overlay_with_game())
                self.assertIsNone(mgr.start_overlay())
                self.assertEqual(starts, [], "Must not spawn duplicate overlay while child proc is still alive")

                # If an extra child exits while another healthy Overlay IS running, do not pop crash dialog
                mgr._overlay_running_fn = lambda: True
                mgr._overlay_proc = _FakeExitedPopen(returncode=1, pid=55556)
                mgr._overlay_started_mono = time.monotonic() - 1.5
                mgr._overlay_stop_requested = False
                self.assertIsNone(mgr._check_overlay_process_health())
                self.assertIsNone(mgr._report_issue_dialog)
            finally:
                mgr.exit_application(stop_running_overlay=False)

    def test_deferred_crash_prompt_waits_for_show_window_when_start_minimized(self) -> None:
        self._require_tk()
        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)
            mark_process_started(data_dir, component="manager", pid=912346)

            mgr = PepHudManagerWindow(
                data_dir=data_dir,
                edition="latin",
                enable_tray=False,
                start_minimized=True,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
                pid_alive_fn=lambda _p: False,
                crash_prompt_delay_ms=10,
            )
            try:
                for _ in range(6):
                    mgr.root.update()
                    time.sleep(0.01)
                self.assertIsNone(mgr._report_issue_dialog, "Must not auto-open while start_minimized")
                self.assertIsNotNone(mgr._pending_crash_record)

                mgr.show_window()
                mgr.window.withdraw()
                deadline = time.monotonic() + 2.0
                while mgr._report_issue_dialog is None and time.monotonic() < deadline:
                    mgr.root.update()
                    time.sleep(0.01)
                self.assertIsNotNone(mgr._report_issue_dialog)
                assert mgr._report_issue_dialog is not None
                mgr._report_issue_dialog.withdraw()
                self.assertEqual(mgr._report_issue_dialog._cat_var.get(), "Treo / Đóng bất ngờ")
            finally:
                mgr.exit_application(stop_running_overlay=False)

    def test_standalone_crash_dialog_renders_redacted_and_requires_consent(self) -> None:
        self._require_tk()
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            opened_urls: list[str] = []
            try:
                try:
                    raise ValueError(r"Startup failure for UID=987654321 at C:\Users\DemoPerson\boot.py")
                except ValueError:
                    et, ev, tb = sys.exc_info()
                    rec = record_exception_crash(
                        data_dir,
                        source="app_main",
                        exc_type=et,
                        exc_value=ev,
                        exc_tb=tb,
                        component="manager",
                        app_root=Path(tmp),
                        started_monotonic=time.monotonic(),
                    )

                reporter = GitHubIssueReporter(
                    data_dir=data_dir,
                    token_store=_MemoryTokenStore(),
                    oauth_client_id="",
                )
                dlg = show_standalone_crash_dialog(
                    rec,
                    data_dir=data_dir,
                    app_root=Path(tmp),
                    language="vi",
                    open_url_fn=lambda url: (opened_urls.append(url) or True),
                    reporter=reporter,
                    run_mainloop=False,
                )
                try:
                    dlg.withdraw()
                    dlg.update_idletasks()
                    self.assertEqual(dlg.title(), "PEP HUD")
                    preview_content = dlg._preview_text.get("1.0", "end")
                    self.assertNotIn("987654321", preview_content)
                    self.assertNotIn("DemoPerson", preview_content)
                    self.assertFalse(pending_crash_report_path(data_dir).exists())

                    # Without consent -> blocked
                    dlg._on_fallback()
                    self.assertEqual(opened_urls, [])
                    self.assertTrue(bool(dlg._status_var.get()))

                    # With consent -> exports ZIP + opens prefilled GitHub URL
                    dlg._consent_var.set(True)
                    dlg._on_fallback()
                    self.assertEqual(len(opened_urls), 1)
                    self.assertIn("github.com/LongLeo287/PEP-HUD/issues/new", opened_urls[0])
                finally:
                    dlg._close()
            finally:
                close_manager_error_logging(data_dir)


if __name__ == "__main__":
    unittest.main()
