# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused unit tests for v1.0.3 first-run onboarding and local cleanup controls."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from fishing_intelligence.app_paths import (
    CLEANUP_DIAGNOSTIC_LOG_NAME,
    CLEANUP_SETTINGS_NAME,
    HISTORY_DB_NAME,
    ONBOARDING_STATE_NAME,
)
from fishing_intelligence.cleanup import (
    CleanupSettings,
    DEFAULT_RETENTION_DAYS,
    RETENTION_CHOICES,
    _is_safe_child,
    apply_retention_cleanup,
    clean_cache,
    clean_temp_files,
    load_cleanup_settings,
    normalize_retention_days,
    preview_cleanup_targets,
    save_cleanup_settings,
)
from fishing_intelligence.i18n import (
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    t,
    validate_all_locale_packs,
)
from fishing_intelligence.onboarding import (
    OnboardingState,
    ShortcutResult,
    complete_onboarding,
    create_launch_shortcut,
    load_onboarding_state,
    onboarding_state_path,
    reset_onboarding_state,
    should_show_onboarding,
)
from fishing_intelligence.overlay_history import OverlayHistory
from fishing_intelligence.settings_ia import SETTINGS_SECTION_BY_KEY


class TestOnboardingState(unittest.TestCase):
    def test_first_run_idempotency_and_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            d1, d2 = Path(tmp1), Path(tmp2)
            self.assertTrue(should_show_onboarding(d1))
            self.assertTrue(should_show_onboarding(d2))

            state = complete_onboarding(
                d1,
                language="en",
                shortcut_requested=True,
                shortcut_created=True,
                shortcut_path="C:\\Users\\Alice\\Desktop\\PEP HUD.lnk",
            )
            self.assertTrue(state.completed)
            self.assertEqual(state.language, "en")
            self.assertTrue(state.shortcut_requested)
            self.assertTrue(state.shortcut_created)

            # No leftover temp files; isolated per portable data directory
            self.assertFalse(list(d1.glob("*.tmp")))
            self.assertTrue(onboarding_state_path(d1).is_file())
            self.assertFalse(should_show_onboarding(d1))
            self.assertTrue(should_show_onboarding(d2))

            # Explicit reset restores first-run state
            self.assertTrue(reset_onboarding_state(d1))
            self.assertFalse(reset_onboarding_state(d1))
            self.assertTrue(should_show_onboarding(d1))

    def test_corrupt_or_wrong_version_marker_fails_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            marker = d / ONBOARDING_STATE_NAME
            marker.write_text("{not-json", encoding="utf-8")
            self.assertTrue(should_show_onboarding(d))

            marker.write_text(json.dumps({"version": 999, "completed": True}), encoding="utf-8")
            self.assertTrue(should_show_onboarding(d))

    def test_shortcut_persistence_and_redacted_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            def _boom(*_args):
                raise PermissionError(r"Access denied for C:\Users\SecretName\Desktop UID: 123456789")

            res = create_launch_shortcut(desktop_dir=d, shortcut_backend=_boom)
            self.assertFalse(res.ok)
            self.assertIsNone(res.path)
            self.assertIsNotNone(res.error)
            self.assertNotIn("SecretName", res.error or "")
            self.assertNotIn("123456789", res.error or "")

            state = complete_onboarding(
                d,
                language="vi",
                shortcut_requested=True,
                shortcut_created=False,
                shortcut_error=res.error,
            )
            reloaded = load_onboarding_state(d)
            self.assertTrue(reloaded.completed)
            self.assertEqual(reloaded.language, "vi")
            self.assertTrue(reloaded.shortcut_requested)
            self.assertFalse(reloaded.shortcut_created)
            self.assertEqual(reloaded.shortcut_error, state.shortcut_error)
            self.assertNotIn("SecretName", reloaded.shortcut_error or "")

    def test_shortcut_creation_success_without_admin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            desktop = Path(tmp)
            seen = {}

            def _fake_backend(lnk_path, target_path, arguments, working_dir, icon_path):
                seen["lnk_path"] = lnk_path
                seen["target_path"] = target_path
                seen["arguments"] = arguments
                seen["working_dir"] = working_dir
                lnk_path.write_bytes(b"lnk")
                return lnk_path

            res = create_launch_shortcut(desktop_dir=desktop, shortcut_backend=_fake_backend)
            self.assertTrue(res.ok)
            self.assertEqual(res.path, desktop / "PEP HUD.lnk")
            self.assertTrue(res.path.is_file())


class TestCleanupSafetyAndRetention(unittest.TestCase):
    def _seed_data_dir(self, data_dir: Path) -> dict[str, Path]:
        (data_dir / "cache" / "sub").mkdir(parents=True)
        (data_dir / "icon-cache").mkdir(parents=True)
        (data_dir / "tmp" / "nested").mkdir(parents=True)
        (data_dir / "staging").mkdir(parents=True)
        (data_dir / "logs").mkdir(parents=True)
        (data_dir / "reports").mkdir(parents=True)

        cache_a = data_dir / "cache" / "sub" / "a.bin"
        cache_a.write_bytes(b"123456")
        cache_b = data_dir / "icon-cache" / "b.png"
        cache_b.write_bytes(b"abcd")

        temp_dir_file = data_dir / "tmp" / "nested" / "scratch.dat"
        temp_dir_file.write_bytes(b"xyz")
        temp_staging_file = data_dir / "staging" / "dl.bin"
        temp_staging_file.write_bytes(b"1234")
        temp_root_file = data_dir / "partial-download.tmp"
        temp_root_file.write_bytes(b"99")
        temp_part_file = data_dir / "archive.part"
        temp_part_file.write_bytes(b"88")

        # Protected files that must NEVER be deleted by cache/temp cleanup
        protected = {
            "profiles": data_dir / "profiles.sqlite3",
            "settings": data_dir / "overlay-settings.json",
            "status_settings": data_dir / "status-bar-settings.json",
            "settings_bak": data_dir / "overlay-settings.json.bak",
            "onboarding": data_dir / ONBOARDING_STATE_NAME,
            "report": data_dir / "reports" / "export.zip",
            "user_note": data_dir / "my-notes.txt",
        }
        for path in protected.values():
            path.write_text("KEEP", encoding="utf-8")

        return {
            "cache_a": cache_a,
            "cache_b": cache_b,
            "temp_dir_file": temp_dir_file,
            "temp_staging_file": temp_staging_file,
            "temp_root_file": temp_root_file,
            "temp_part_file": temp_part_file,
            **protected,
        }

    def test_confirmation_required_no_op_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            paths = self._seed_data_dir(d)
            self.assertEqual(DEFAULT_RETENTION_DAYS, 0)
            self.assertEqual(RETENTION_CHOICES, (0, 7, 15, 30))
            self.assertEqual(load_cleanup_settings(d).retention_days, 0)

            res_cache = clean_cache(d, confirmed=False)
            self.assertFalse(res_cache.confirmed)
            self.assertEqual(res_cache.skipped_reason, "not_confirmed")
            self.assertEqual(res_cache.files_deleted, 0)
            self.assertTrue(paths["cache_a"].is_file())

            res_temp = clean_temp_files(d, confirmed=False)
            self.assertFalse(res_temp.confirmed)
            self.assertEqual(res_temp.skipped_reason, "not_confirmed")
            self.assertTrue(paths["temp_root_file"].is_file())

            res_ret_off = apply_retention_cleanup(d, retention_days=0, confirmed=True)
            self.assertEqual(res_ret_off.skipped_reason, "retention_disabled")

            res_ret_unconfirmed = apply_retention_cleanup(d, retention_days=7, confirmed=False)
            self.assertEqual(res_ret_unconfirmed.skipped_reason, "not_confirmed")

    def test_allowlist_and_protected_files_preserved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            paths = self._seed_data_dir(d)

            preview = preview_cleanup_targets(d)
            self.assertEqual(preview.cache_files, 2)
            self.assertEqual(preview.cache_bytes, 10)
            self.assertEqual(preview.temp_files, 4)
            self.assertEqual(preview.temp_bytes, 11)

            rc = clean_cache(d, confirmed=True)
            self.assertEqual(rc.files_deleted, 2)
            self.assertTrue(rc.diagnostic_recorded)
            self.assertFalse(paths["cache_a"].exists())
            self.assertFalse(paths["cache_b"].exists())
            self.assertTrue(paths["temp_dir_file"].exists())

            rt = clean_temp_files(d, confirmed=True)
            self.assertEqual(rt.files_deleted, 4)
            self.assertTrue(rt.diagnostic_recorded)
            self.assertFalse(paths["temp_dir_file"].exists())
            self.assertFalse(paths["temp_staging_file"].exists())
            self.assertFalse(paths["temp_root_file"].exists())
            self.assertFalse(paths["temp_part_file"].exists())

            for key in ("profiles", "settings", "status_settings", "settings_bak", "onboarding", "report", "user_note"):
                self.assertTrue(paths[key].is_file(), f"Protected file deleted: {key}")

            # Verify diagnostic entry is local and strictly redacted
            diag_log = d / "logs" / CLEANUP_DIAGNOSTIC_LOG_NAME
            self.assertTrue(diag_log.is_file())
            content = diag_log.read_text(encoding="utf-8")
            self.assertNotIn(str(d), content)
            lines = [json.loads(line) for line in content.splitlines() if line.strip()]
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0]["action"], "clean_cache")
            self.assertEqual(lines[1]["action"], "clean_temp_files")

    def test_path_containment_and_symlink_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as root_tmp, tempfile.TemporaryDirectory() as outside_tmp:
            root = Path(root_tmp)
            outside = Path(outside_tmp)
            secret = outside / "do-not-delete.txt"
            secret.write_text("SAFE", encoding="utf-8")

            self.assertFalse(_is_safe_child(root, root))
            self.assertFalse(_is_safe_child(Path("..") / "escape.tmp", root))
            self.assertFalse(_is_safe_child(secret, root))

            cache_dir = root / "cache"
            cache_dir.mkdir(parents=True)
            link_path = cache_dir / "linked.tmp"
            try:
                os.symlink(secret, link_path)
            except (OSError, NotImplementedError):
                # Fallback: verify our symlink/reparse guard logic directly with mocked lstat
                fake_file = cache_dir / "fake-link.bin"
                fake_file.write_bytes(b"123")
                with mock.patch("fishing_intelligence.cleanup._is_link_or_reparse", return_value=True):
                    res = clean_cache(root, confirmed=True)
                self.assertEqual(res.files_deleted, 0)
                self.assertGreaterEqual(res.skipped_count, 1)
                self.assertTrue(fake_file.is_file())
                self.assertTrue(secret.is_file())
                return

            self.assertFalse(_is_safe_child(link_path, root))
            res = clean_cache(root, confirmed=True)
            self.assertEqual(res.files_deleted, 0)
            self.assertGreaterEqual(res.skipped_count, 1)
            self.assertTrue(secret.is_file())

    def test_retention_normalization_and_persistence(self) -> None:
        self.assertEqual(normalize_retention_days(None), 0)
        self.assertEqual(normalize_retention_days("never"), 0)
        self.assertEqual(normalize_retention_days(12), 0)
        self.assertEqual(normalize_retention_days(True), 0)
        self.assertEqual(normalize_retention_days(7), 7)
        self.assertEqual(normalize_retention_days("15"), 15)
        self.assertEqual(normalize_retention_days(30), 30)

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            saved = save_cleanup_settings(d, CleanupSettings(retention_days=15))
            self.assertEqual(saved.retention_days, 15)
            self.assertTrue((d / CLEANUP_SETTINGS_NAME).is_file())
            self.assertEqual(load_cleanup_settings(d).retention_days, 15)

    def test_retention_prunes_only_old_logs_and_ended_sessions(self) -> None:
        now = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)
        old_dt = now - timedelta(days=20)
        recent_dt = now - timedelta(days=3)

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            logs_dir = d / "logs"
            logs_dir.mkdir(parents=True)
            old_log = logs_dir / "fishing-overlay.log.1"
            old_log.write_text("old log", encoding="utf-8")
            os.utime(old_log, (old_dt.timestamp(), old_dt.timestamp()))
            new_log = logs_dir / "fishing-overlay.log"
            new_log.write_text("new log", encoding="utf-8")
            os.utime(new_log, (recent_dt.timestamp(), recent_dt.timestamp()))
            diag_log = logs_dir / CLEANUP_DIAGNOSTIC_LOG_NAME
            diag_log.write_text("{}\n", encoding="utf-8")
            os.utime(diag_log, (old_dt.timestamp(), old_dt.timestamp()))

            hist_path = d / HISTORY_DB_NAME
            with OverlayHistory(hist_path) as hist:
                con = hist.connection
                with con:
                    con.execute(
                        "INSERT INTO process_sessions(session_id, pid, started_at, start_source, monotonic_origin, ended_at, duration_seconds, end_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        ("old_ended", 101, old_dt.isoformat(), "test", 0.0, old_dt.isoformat(), 10.0, "test"),
                    )
                    con.execute(
                        "INSERT INTO process_sessions(session_id, pid, started_at, start_source, monotonic_origin, ended_at, duration_seconds, end_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        ("recent_ended", 102, recent_dt.isoformat(), "test", 0.0, recent_dt.isoformat(), 10.0, "test"),
                    )
                    con.execute(
                        "INSERT INTO process_sessions(session_id, pid, started_at, start_source, monotonic_origin, ended_at, duration_seconds, end_source) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        ("old_active", 103, old_dt.isoformat(), "test", 0.0, None, None, None),
                    )
                    con.execute(
                        "INSERT INTO accepted_events(event_id, session_id, frame_id, banner_id, event_type, category, canonical_id, occurred_at, payload_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        ("ev_old", "old_ended", "f1", "b1", "catch", "fish", "fish:1", old_dt.isoformat(), "{}"),
                    )
                    con.execute(
                        "INSERT INTO session_metrics(session_id, stamina_spent, updated_at) VALUES (?, ?, ?)",
                        ("old_ended", 5, old_dt.isoformat()),
                    )
                    con.execute(
                        "INSERT INTO status_sessions(status_session_id, process_session_id, server_day_key, reset_hour, started_at, ended_at) VALUES (?, ?, ?, ?, ?, ?)",
                        ("st_old", "old_ended", "2026-12-06", 5, old_dt.isoformat(), old_dt.isoformat()),
                    )
                    con.execute(
                        "INSERT INTO status_metrics(status_session_id, metrics_json) VALUES (?, ?)",
                        ("st_old", "{}"),
                    )
                    con.execute(
                        "INSERT INTO uid_profiles(uid, display_name, first_seen_at, last_seen_at, total_sessions, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                        ("123456789", "Player", old_dt.isoformat(), recent_dt.isoformat(), 2, recent_dt.isoformat()),
                    )

            # Preview with 30 days should find 0 expired items
            self.assertEqual(preview_cleanup_targets(d, retention_days=30, now=now).expired_history_sessions, 0)
            # Preview with 15 days should find 1 old log & 1 old ended session
            p15 = preview_cleanup_targets(d, retention_days=15, now=now)
            self.assertEqual(p15.expired_log_files, 1)
            self.assertEqual(p15.expired_history_sessions, 1)

            # Unconfirmed 15-day cleanup is a no-op
            noop = apply_retention_cleanup(d, retention_days=15, confirmed=False, now=now)
            self.assertEqual(noop.skipped_reason, "not_confirmed")
            self.assertTrue(old_log.is_file())

            # Confirmed 15-day cleanup deletes only old_log & old_ended (+ dependent rows + orphaned st_old)
            done = apply_retention_cleanup(d, retention_days=15, confirmed=True, now=now)
            self.assertEqual(done.files_deleted, 1)
            self.assertEqual(done.history_sessions_deleted, 1)
            self.assertEqual(done.history_events_deleted, 1)
            self.assertTrue(done.diagnostic_recorded)
            self.assertFalse(old_log.exists())
            self.assertTrue(new_log.exists())
            self.assertTrue(diag_log.exists())

            con = sqlite3.connect(str(hist_path))
            try:
                sids = {r[0] for r in con.execute("SELECT session_id FROM process_sessions").fetchall()}
                st_ids = {r[0] for r in con.execute("SELECT status_session_id FROM status_sessions").fetchall()}
                uids = {r[0] for r in con.execute("SELECT uid FROM uid_profiles").fetchall()}
            finally:
                con.close()
            self.assertEqual(sids, {"recent_ended", "old_active"})
            self.assertEqual(st_ids, set())
            self.assertEqual(uids, {"123456789"})


class TestLocaleParityAndSettingsIA(unittest.TestCase):
    def test_all_15_locales_have_parity_and_placeholders(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        en = load_locale_strings("en")
        required_prefixes = ("onboarding.", "cleanup.")
        new_keys = [k for k in en if k.startswith(required_prefixes)] + [
            "settings.nav_cleanup",
            "settings.subtitle_cleanup",
            "settings.diagnostics_reset_onboarding",
            "settings.diagnostics_reset_onboarding_confirm_title",
            "settings.diagnostics_reset_onboarding_confirm_body",
            "settings.diagnostics_reset_onboarding_done",
        ]
        self.assertGreater(len(new_keys), 30)
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            for key in new_keys:
                self.assertIn(key, strings, f"Missing {key} in {code}")
                self.assertTrue(strings[key].strip(), f"Blank {key} in {code}")
                if code != "vi":
                    # Pending packs must match verified English fallback exactly
                    self.assertEqual(strings[key], en[key], f"Mismatch for {key} in {code}")
        self.assertNotEqual(t("onboarding.finish_btn", "vi"), t("onboarding.finish_btn", "en"))
        self.assertIn("cleanup", SETTINGS_SECTION_BY_KEY)


class TestManagerWindowIntegration(unittest.TestCase):
    def test_manager_window_onboarding_once_and_cleanup_confirm(self) -> None:
        try:
            import tkinter as tk
            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "cache").mkdir(parents=True)
            cache_file = d / "cache" / "sample.bin"
            cache_file.write_bytes(b"12345")

            calls: list[str] = []
            confirm_answers = {"value": False}

            def _fake_onboarding(*, data_dir, initial_language, **_kw):
                calls.append("onboarding")
                return complete_onboarding(data_dir, language="en", shortcut_requested=False)

            w1 = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=True,
                show_onboarding_fn=_fake_onboarding,
                cleanup_confirm_fn=lambda _title, _body: confirm_answers["value"],
            )
            try:
                self.assertEqual(calls, ["onboarding"])
                self.assertEqual(w1.language, "en")
                self.assertEqual(w1.overlay_settings.language, "en")
                self.assertFalse(should_show_onboarding(d))

                # Changing retention choice never deletes automatically
                w1._cleanup_retention_var.set(w1._cleanup_retention_days_to_display[7])
                w1._on_cleanup_retention_changed()
                self.assertEqual(load_cleanup_settings(d).retention_days, 7)
                self.assertTrue(cache_file.is_file())

                # Cancelled confirmation = no-op
                confirm_answers["value"] = False
                res_cancel = w1.clean_cache_dialog()
                self.assertFalse(res_cancel.confirmed)
                self.assertTrue(cache_file.is_file())

                # Explicit confirmation deletes allowlisted cache
                confirm_answers["value"] = True
                res_ok = w1.clean_cache_dialog()
                self.assertTrue(res_ok.confirmed)
                self.assertEqual(res_ok.files_deleted, 1)
                self.assertFalse(cache_file.exists())

                # Cancelled onboarding reset = marker stays complete
                confirm_answers["value"] = False
                self.assertFalse(w1.reset_onboarding_confirm_dialog())
                self.assertFalse(should_show_onboarding(d))
            finally:
                w1.exit_application(stop_running_overlay=False)

            # Reopening does NOT show onboarding again
            w2 = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=True,
                show_onboarding_fn=_fake_onboarding,
                cleanup_confirm_fn=lambda _title, _body: True,
            )
            try:
                self.assertEqual(calls, ["onboarding"])
                self.assertTrue(w2.reset_onboarding_confirm_dialog())
                self.assertTrue(should_show_onboarding(d))
            finally:
                w2.exit_application(stop_running_overlay=False)

    def test_start_minimized_defers_onboarding_until_window_shown(self) -> None:
        try:
            import tkinter as tk
            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import OnboardingWizardDialog

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # 1) Default OnboardingWizardDialog.wait() must NEVER block during start_minimized=True startup
            with mock.patch.object(
                OnboardingWizardDialog,
                "wait",
                side_effect=AssertionError("OnboardingWizardDialog.wait() must not block start_minimized startup"),
            ) as wait_mock:
                w_no_hook = PepHudManagerWindow(
                    data_dir=d,
                    enable_tray=False,
                    start_minimized=True,
                    auto_check_on_startup=False,
                    game_running_fn=lambda: False,
                    overlay_running_fn=lambda: False,
                )
                try:
                    wait_mock.assert_not_called()
                    self.assertTrue(w_no_hook._onboarding_deferred)
                    self.assertTrue(should_show_onboarding(d))
                finally:
                    w_no_hook.exit_application(stop_running_overlay=False)

            # 2) Restoring/showing a minimized window triggers first-run onboarding once if incomplete
            calls: list[str] = []

            def _fake_deferred_onboarding(*, data_dir, initial_language, **_kw):
                calls.append(initial_language)
                return complete_onboarding(data_dir, language="en", shortcut_requested=False)

            w = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                start_minimized=True,
                auto_check_on_startup=False,
                show_onboarding_fn=_fake_deferred_onboarding,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                self.assertEqual(calls, [])
                self.assertTrue(w._onboarding_deferred)
                self.assertTrue(should_show_onboarding(d))

                # First show/restore from tray triggers onboarding once and applies chosen language
                w.show_window()
                self.assertEqual(len(calls), 1)
                self.assertFalse(w._onboarding_deferred)
                self.assertFalse(should_show_onboarding(d))
                self.assertEqual(w.language, "en")
                self.assertEqual(w.overlay_settings.language, "en")

                # Subsequent hide/show cycles must NOT trigger onboarding again
                w.hide_to_tray()
                w.show_window()
                self.assertEqual(len(calls), 1)
            finally:
                w.exit_application(stop_running_overlay=False)

    def test_onboarding_wizard_dialog_language_and_shortcut_failure_continues(self) -> None:
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

        from fishing_intelligence.manager_window import _build_ui_primitives, resolve_manager_palette
        from fishing_intelligence.onboarding import OnboardingWizardDialog

        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                warnings: list[tuple[str, str]] = []
                wizard = OnboardingWizardDialog(
                    root,
                    data_dir=d,
                    initial_language="vi",
                    palette=resolve_manager_palette("light"),
                    ui_primitives=_build_ui_primitives(tk),
                    shortcut_creator=lambda **_kw: ShortcutResult(ok=False, error="denied"),
                    on_shortcut_error=lambda title, body: warnings.append((title, body)),
                )
                # Switch language to English and verify live retranslation
                en_disp = wizard._lang_code_to_display["en"]
                wizard._lang_var.set(en_disp)
                wizard._on_language_selected()
                self.assertEqual(wizard._language, "en")
                self.assertEqual(wizard.finish_btn.cget("text"), t("onboarding.finish_btn", "en"))

                # Finish with shortcut failing -> localized warning, still completes cleanly
                wizard._shortcut_var.set(True)
                wizard._on_finish()
                self.assertEqual(len(warnings), 1)
                self.assertEqual(warnings[0][0], t("onboarding.shortcut_error_title", "en"))
                self.assertIn("denied", warnings[0][1])

                reloaded = load_onboarding_state(d)
                self.assertTrue(reloaded.completed)
                self.assertEqual(reloaded.language, "en")
                self.assertTrue(reloaded.shortcut_requested)
                self.assertFalse(reloaded.shortcut_created)
                self.assertEqual(reloaded.shortcut_error, "denied")
                self.assertFalse(should_show_onboarding(d))
        finally:
            root.destroy()

    def test_onboarding_wizard_maps_visibly_with_withdrawn_parent_without_deadlock(self) -> None:
        try:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            root.update_idletasks()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

        from fishing_intelligence.manager_window import _build_ui_primitives, resolve_manager_palette
        from fishing_intelligence.onboarding import OnboardingWizardDialog

        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                wizard = OnboardingWizardDialog(
                    root,
                    data_dir=d,
                    initial_language="vi",
                    palette=resolve_manager_palette("light"),
                    ui_primitives=_build_ui_primitives(tk),
                    shortcut_creator=lambda **_kw: ShortcutResult(ok=False, error="skipped"),
                )
                wizard.dialog.update()
                self.assertEqual(wizard.dialog.title(), "PEP HUD")
                self.assertEqual(wizard._title_lbl.cget("text"), t("onboarding.title", "vi"))
                self.assertEqual(wizard.dialog.wm_transient(), "")
                self.assertEqual(wizard.dialog.winfo_ismapped(), 1)
                self.assertGreater(wizard.dialog.winfo_width(), 100)
                self.assertGreater(wizard.dialog.winfo_height(), 100)

                if os.name == "nt":
                    import ctypes
                    from fishing_intelligence.manager_window import (
                        _GWL_STYLE,
                        _WS_MAXIMIZEBOX,
                        _WS_MINIMIZEBOX,
                        _resolve_win32_frame_hwnd,
                    )

                    hwnd = _resolve_win32_frame_hwnd(wizard.dialog)
                    self.assertGreater(hwnd, 0)
                    style = int(ctypes.WinDLL("user32", use_last_error=True).GetWindowLongW(hwnd, _GWL_STYLE))
                    self.assertEqual(style & (_WS_MAXIMIZEBOX | _WS_MINIMIZEBOX), 0)
                    self.assertTrue(wizard._win32_hicons)

                # Switching language keeps OS window title strictly "PEP HUD" while localizing body heading
                en_disp = wizard._lang_code_to_display["en"]
                wizard._lang_var.set(en_disp)
                wizard._on_language_selected()
                self.assertEqual(wizard.dialog.title(), "PEP HUD")
                self.assertEqual(wizard._title_lbl.cget("text"), t("onboarding.title", "en"))

                root.after(40, wizard._on_close)
                state = wizard.wait()
                self.assertTrue(state.completed)
                self.assertEqual(wizard._win32_hicons, [])
                self.assertFalse(wizard.dialog.winfo_exists())
                self.assertFalse(should_show_onboarding(d))

                root.deiconify()
                root.update()
                self.assertEqual(root.state(), "normal")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
