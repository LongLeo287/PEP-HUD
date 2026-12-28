# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless unit tests for PEP HUD v1.0.4 Wave 2 mechanisms.

Covers:
1. Global Hotkeys parser/formatter, bare-key protection, duplicate & mock OS
   RegisterHotKey conflicts, hot re-registration, and OverlaySettings persistence.
2. Atomic SQLite backup_manager (`sqlite3.Connection.backup()`), 3-backup rotation,
   full restore with safety auto-backup, corrupt/tampered/zip-slip rejection, and
   pre-update / pre-schema-migration auto-backup hooks.
3. Resilient language pack downloader: 3x retry with 1s->2s->4s backoff, HTTP 206
   Range resume, HTTP 200 full restart fallback, cancel during retry backoff,
   live speed_bps & eta_seconds calculation.
4. 15/15 locale parity & zero Vietnamese leaks across all Wave 2 keys.
"""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError, URLError
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fishing_intelligence.backup_manager import (
    BACKUP_MANIFEST_NAME,
    BackupValidationError,
    create_auto_backup,
    export_full_backup,
    list_auto_backups,
    restore_full_backup,
)
from fishing_intelligence.hotkeys import (
    DEFAULT_HOTKEY_BINDINGS,
    GlobalHotkeyManager,
    HOTKEY_ACTION_RESCAN_UID_LANG,
    HOTKEY_ACTION_TOGGLE_OVERLAY,
    HOTKEY_ACTION_TOGGLE_STREAMER,
    detect_duplicate_bindings,
    format_tk_keypress_to_combo,
    parse_hotkey_combo,
)
from fishing_intelligence.i18n import (
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    validate_all_locale_packs,
)
from fishing_intelligence.lang_packs import (
    DownloadProgress,
    LanguagePackCancelledError,
    LanguagePackError,
    build_lang_packs_manifest,
    format_download_progress_meta,
    install_language_pack,
    is_language_installed,
)
from fishing_intelligence.launcher_profiles import ProfileStore
from fishing_intelligence.overlay_history import OverlayHistory
from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore
from fishing_intelligence.updater import apply_staged_update_files


class _MockHttpResponse:
    def __init__(self, payload: bytes, *, status: int = 200, fail_after: int | None = None) -> None:
        self._buf = io.BytesIO(payload)
        self.status = status
        self._fail_after = fail_after
        self._sent = 0

    def read(self, n: int = -1) -> bytes:
        if self._fail_after is not None and self._sent >= self._fail_after:
            raise URLError("simulated dropped connection mid-stream")
        if self._fail_after is not None and n > 0:
            allowed = max(0, self._fail_after - self._sent)
            n = min(n, allowed)
        chunk = self._buf.read(n)
        self._sent += len(chunk)
        return chunk

    def __enter__(self) -> "_MockHttpResponse":
        return self

    def __exit__(self, *args) -> None:
        return None


class TestV104Wave2Hotkeys(unittest.TestCase):
    def test_parser_formatter_bare_key_rejection_and_fkeys(self) -> None:
        # Valid combos
        p1, e1 = parse_hotkey_combo("shift+ctrl+h")
        self.assertIsNone(e1)
        self.assertIsNotNone(p1)
        self.assertEqual(p1.canonical, "Ctrl+Shift+H")

        # Standalone F1-F12 permitted
        p_f9, e_f9 = parse_hotkey_combo("f9")
        self.assertIsNone(e_f9)
        self.assertIsNotNone(p_f9)
        self.assertEqual(p_f9.canonical, "F9")

        # Bare game-control keys MUST be rejected
        for bare in ("W", "A", "S", "D", "E", "1", "Space", "Left"):
            parsed, err = parse_hotkey_combo(bare)
            self.assertIsNone(parsed, f"bare key {bare} should be rejected")
            self.assertEqual(err, "require_modifier", f"bare key {bare} wrong err={err}")

        # Tk keypress conversion
        c_ok, err_ok = format_tk_keypress_to_combo("r", 0x0004 | 0x0001)
        self.assertIsNone(err_ok)
        self.assertEqual(c_ok, "Ctrl+Shift+R")
        c_esc, err_esc = format_tk_keypress_to_combo("Escape", 0)
        self.assertIsNone(c_esc)
        self.assertEqual(err_esc, "cancel")
        c_bare, err_bare = format_tk_keypress_to_combo("w", 0)
        self.assertIsNone(c_bare)
        self.assertEqual(err_bare, "require_modifier")

    def test_duplicate_conflict_mock_os_conflict_hot_reregister_and_persistence(self) -> None:
        dups = detect_duplicate_bindings({
            HOTKEY_ACTION_TOGGLE_OVERLAY: "Ctrl+Shift+H",
            HOTKEY_ACTION_TOGGLE_STREAMER: "ctrl+shift+h",
            HOTKEY_ACTION_RESCAN_UID_LANG: "Ctrl+Shift+R",
        })
        self.assertIn(HOTKEY_ACTION_TOGGLE_OVERLAY, dups)
        self.assertIn(HOTKEY_ACTION_TOGGLE_STREAMER, dups)
        self.assertNotIn(HOTKEY_ACTION_RESCAN_UID_LANG, dups)

        # Mock OS RegisterHotKey failing specifically for Ctrl+Shift+S (vk=ord('S'))
        active_ids: dict[int, tuple[int, int]] = {}
        unregistered_ids: list[int] = []
        triggered: list[str] = []

        def fake_reg(hid: int, mods: int, vk: int) -> bool:
            if vk == ord("S"):
                return False  # simulate OS conflict with another app
            active_ids[hid] = (mods, vk)
            return True

        def fake_unreg(hid: int) -> bool:
            unregistered_ids.append(hid)
            active_ids.pop(hid, None)
            return True

        mgr = GlobalHotkeyManager(
            on_trigger=triggered.append,
            register_fn=fake_reg,
            unregister_fn=fake_unreg,
            enabled=True,
            bindings=DEFAULT_HOTKEY_BINDINGS,
        )
        rep = mgr.start()
        self.assertIn(HOTKEY_ACTION_TOGGLE_OVERLAY, rep.registered)
        self.assertIn(HOTKEY_ACTION_RESCAN_UID_LANG, rep.registered)
        self.assertEqual(rep.conflicts.get(HOTKEY_ACTION_TOGGLE_STREAMER), "os_conflict")

        # Trigger registered hotkey id
        first_id = next(iter(active_ids.keys()))
        self.assertTrue(mgr.simulate_hotkey_id(first_id))
        self.assertEqual(len(triggered), 1)

        # Hot re-register streamer mode to Alt+F8 -> resolves OS conflict and unregisters old IDs
        prev_count = len(unregistered_ids)
        rep2 = mgr.update(bindings={
            HOTKEY_ACTION_TOGGLE_OVERLAY: "Ctrl+Shift+H",
            HOTKEY_ACTION_TOGGLE_STREAMER: "Alt+F8",
            HOTKEY_ACTION_RESCAN_UID_LANG: "",
        })
        self.assertGreater(len(unregistered_ids), prev_count)
        self.assertEqual(rep2.conflicts, {})
        self.assertEqual(rep2.registered[HOTKEY_ACTION_TOGGLE_STREAMER], "Alt+F8")
        self.assertNotIn(HOTKEY_ACTION_RESCAN_UID_LANG, rep2.registered)

        mgr.stop()
        self.assertEqual(active_ids, {})

        # OverlaySettingsStore persistence round-trip
        with tempfile.TemporaryDirectory() as tmp:
            store = OverlaySettingsStore(Path(tmp) / "overlay-settings.json")
            saved = store.save(OverlaySettings(
                hotkeys_enabled=False,
                hotkey_bindings={
                    HOTKEY_ACTION_TOGGLE_OVERLAY: "F10",
                    HOTKEY_ACTION_TOGGLE_STREAMER: "Alt+F8",
                    HOTKEY_ACTION_RESCAN_UID_LANG: "",
                },
            ))
            raw = json.loads((Path(tmp) / "overlay-settings.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["hotkeys"]["enabled"], False)
            self.assertEqual(raw["hotkeys"]["bindings"][HOTKEY_ACTION_TOGGLE_OVERLAY], "F10")
            self.assertEqual(raw["hotkeys"]["bindings"][HOTKEY_ACTION_RESCAN_UID_LANG], "")
            loaded = store.load()
            self.assertFalse(loaded.hotkeys_enabled)
            self.assertEqual(loaded.hotkey_bindings, saved.hotkey_bindings)


class TestV104Wave2BackupManager(unittest.TestCase):
    def _seed_data_dir(self, data_dir: Path, *, marker: str = "v1") -> None:
        data_dir.mkdir(parents=True, exist_ok=True)
        # SQLite DB 1: overlay-history.sqlite3
        with closing(sqlite3.connect(data_dir / "overlay-history.sqlite3")) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('marker', ?)", (marker,))
            conn.commit()
        # SQLite DB 2: profiles.sqlite3
        with closing(sqlite3.connect(data_dir / "profiles.sqlite3")) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT OR REPLACE INTO meta (k, v) VALUES ('marker', ?)", (marker,))
            conn.commit()
        (data_dir / "overlay-settings.json").write_text(
            json.dumps({"version": 1, "theme": "dark", "marker": marker}), encoding="utf-8"
        )
        (data_dir / "orders.json").write_text(
            json.dumps({"marker": marker, "orders": []}), encoding="utf-8"
        )
        # Excluded directories / transient files MUST NEVER enter backup ZIP
        logs_dir = data_dir / "logs"
        logs_dir.mkdir(exist_ok=True)
        (logs_dir / "manager-error.log").write_text("sensitive log\n", encoding="utf-8")
        cache_dir = data_dir / "cache"
        cache_dir.mkdir(exist_ok=True)
        (cache_dir / "junk.tmp").write_text("temp\n", encoding="utf-8")

    def test_atomic_backup_rotation_restore_and_corrupt_zip_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "data"
            self._seed_data_dir(data_dir, marker="original")

            # Keep a live open SQLite connection while backing up to prove lock-safe Connection.backup()
            live_conn = sqlite3.connect(data_dir / "overlay-history.sqlite3")
            try:
                live_conn.execute("SELECT * FROM kv").fetchall()
                export_zip = root / "manual-backup.zip"
                res = export_full_backup(data_dir, export_zip)
                self.assertTrue(export_zip.is_file())
                self.assertIn("overlay-history.sqlite3", res.sqlite_files)
                self.assertIn("profiles.sqlite3", res.sqlite_files)
                self.assertIn("overlay-settings.json", res.config_files)
                with zipfile.ZipFile(export_zip, "r") as zf:
                    names = set(zf.namelist())
                    self.assertIn(BACKUP_MANIFEST_NAME, names)
                    self.assertNotIn("logs/manager-error.log", names)
                    self.assertNotIn("cache/junk.tmp", names)

                # Test 3-backup auto-rotation (create 5 backups -> strictly keeps 3 newest)
                base_dt = datetime(2026, 12, 28, 1, 0, 0)
                for idx in range(5):
                    create_auto_backup(data_dir, reason=f"auto_{idx}", max_keep=3, now_dt=base_dt + timedelta(seconds=idx * 5))
                kept = list_auto_backups(data_dir)
                self.assertEqual(len(kept), 3)
            finally:
                live_conn.close()

            # Mutate live data, then restore from manual-backup.zip
            self._seed_data_dir(data_dir, marker="mutated")
            restore_res = restore_full_backup(data_dir, export_zip, create_safety_backup=True)
            self.assertIsNotNone(restore_res.safety_backup_path)
            self.assertTrue(restore_res.safety_backup_path.is_file())
            with closing(sqlite3.connect(data_dir / "overlay-history.sqlite3")) as conn:
                val = conn.execute("SELECT v FROM kv WHERE k='marker'").fetchone()[0]
                self.assertEqual(val, "original")
            cfg = json.loads((data_dir / "overlay-settings.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg["marker"], "original")

            # Tampered / corrupt SQLite ZIP MUST fail closed and preserve live DB untouched
            corrupt_zip = root / "corrupt.zip"
            with zipfile.ZipFile(corrupt_zip, "w") as zf:
                zf.writestr("overlay-history.sqlite3", b"NOT A REAL SQLITE FILE AT ALL!!!")
            with self.assertRaises(BackupValidationError):
                restore_full_backup(data_dir, corrupt_zip, create_safety_backup=False)
            # Zip-slip archive MUST fail closed
            slip_zip = root / "slip.zip"
            with zipfile.ZipFile(slip_zip, "w") as zf:
                zf.writestr("../escape.json", b'{"evil": true}')
            with self.assertRaises(BackupValidationError):
                restore_full_backup(data_dir, slip_zip, create_safety_backup=False)
            # Tampered SHA-256 in manifest MUST fail closed
            tampered_zip = root / "tampered.zip"
            with zipfile.ZipFile(export_zip, "r") as zin, zipfile.ZipFile(tampered_zip, "w") as zout:
                for info in zin.infolist():
                    payload = zin.read(info.filename)
                    if info.filename == "overlay-settings.json":
                        payload = b'{"version": 1, "marker": "hacked"}'
                    zout.writestr(info.filename, payload)
            with self.assertRaises(BackupValidationError):
                restore_full_backup(data_dir, tampered_zip, create_safety_backup=False)

            # Live DB still holds exact "original" state
            with closing(sqlite3.connect(data_dir / "overlay-history.sqlite3")) as conn:
                val_after = conn.execute("SELECT v FROM kv WHERE k='marker'").fetchone()[0]
                self.assertEqual(val_after, "original")

    def test_auto_backup_triggers_on_updater_and_schema_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "app"
            data_dir = app_root / "data"
            self._seed_data_dir(data_dir, marker="pre-upd")
            staging = root / "staging"
            staging.mkdir()
            (staging / "README.txt").write_text("v1.0.4", encoding="utf-8")

            apply_staged_update_files(staging, app_root)
            backups = list_auto_backups(data_dir)
            self.assertGreaterEqual(len(backups), 1)
            self.assertEqual(backups[0].reason, "pre_update")

            # Pre-schema-migration auto-backup in ProfileStore (v1 -> v3)
            mig_dir = root / "mig_data"
            mig_dir.mkdir()
            prof_db = mig_dir / "profiles.sqlite3"
            with closing(sqlite3.connect(prof_db)) as conn:
                conn.execute("CREATE TABLE profiles (id TEXT PRIMARY KEY, label TEXT NOT NULL, uid TEXT NOT NULL UNIQUE)")
                conn.execute("CREATE TABLE launcher_state (singleton INTEGER PRIMARY KEY CHECK (singleton=1), profile_id TEXT)")
                conn.execute("INSERT INTO profiles (id, label, uid) VALUES ('p1', 'Main', '123456789')")
                conn.execute("PRAGMA user_version=1")
                conn.commit()
            store = ProfileStore(prof_db)
            profiles = store.list()
            self.assertEqual(len(profiles), 1)
            mig_backups = list_auto_backups(mig_dir)
            self.assertGreaterEqual(len(mig_backups), 1)
            self.assertIn("pre_schema_migration", mig_backups[0].reason)

            # Pre-schema-migration auto-backup in OverlayHistory (legacy schema missing new columns)
            hist_dir = root / "hist_mig"
            hist_dir.mkdir()
            hist_db = hist_dir / "overlay-history.sqlite3"
            with closing(sqlite3.connect(hist_db)) as conn:
                conn.execute("CREATE TABLE process_sessions (session_id TEXT PRIMARY KEY, pid INTEGER NOT NULL, started_at TEXT NOT NULL, start_source TEXT NOT NULL, monotonic_origin REAL NOT NULL)")
                conn.commit()
            with OverlayHistory(hist_db):
                pass
            hist_backups = list_auto_backups(hist_dir)
            self.assertGreaterEqual(len(hist_backups), 1)
            self.assertIn("pre_schema_migration", hist_backups[0].reason)


class TestV104Wave2ResilientDownloader(unittest.TestCase):
    def _build_es_manifest_and_bytes(self, work_dir: Path) -> tuple[dict, bytes]:
        dist_dir = work_dir / "dist"
        dist_dir.mkdir(parents=True, exist_ok=True)
        mf = build_lang_packs_manifest(ROOT, output_dir=dist_dir, version="1.0.4", build_zips=True)
        archive_name = mf["packs"]["es"]["archive"]
        return mf, (dist_dir / archive_name).read_bytes()

    def test_retry_with_206_range_resume_and_speed_eta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mf, zip_bytes = self._build_es_manifest_and_bytes(work)
            data_dir = work / "data"
            split = max(128, len(zip_bytes) // 2)

            requests_seen: list[dict[str, str]] = []
            sleep_calls: list[float] = []
            progress_events: list[DownloadProgress] = []
            fake_now = [100.0]

            def fake_clock() -> float:
                fake_now[0] += 0.25
                return fake_now[0]

            def fake_opener(req):
                hdrs = {k.lower(): v for k, v in req.header_items()}
                requests_seen.append(hdrs)
                if len(requests_seen) == 1:
                    # Drop stream halfway on attempt 1
                    return _MockHttpResponse(zip_bytes, status=200, fail_after=split)
                # Attempt 2 receives Range header -> return 206 Partial Content
                rng = hdrs.get("range", "")
                self.assertEqual(rng, f"bytes={split}-")
                return _MockHttpResponse(zip_bytes[split:], status=206)

            st = install_language_pack(
                "es",
                data_dir=data_dir,
                manifest=mf,
                opener=fake_opener,
                progress_detail_callback=progress_events.append,
                sleep_fn=sleep_calls.append,
                clock_fn=fake_clock,
                chunk_size=4096,
            )
            self.assertTrue(st.installed)
            self.assertTrue(is_language_installed("es", data_dir=data_dir, manifest=mf))
            self.assertEqual(len(requests_seen), 2)
            self.assertEqual(sleep_calls, [1.0])
            stages = [e.stage for e in progress_events]
            self.assertIn("downloading", stages)
            self.assertIn("retrying", stages)
            self.assertIn("verifying", stages)
            self.assertIn("extracting", stages)
            self.assertIn("done", stages)
            dl_events = [e for e in progress_events if e.stage == "downloading" and e.speed_bps > 0]
            self.assertTrue(dl_events, "expected positive speed_bps telemetry")
            self.assertIsNotNone(dl_events[0].eta_seconds)
            meta_str = format_download_progress_meta(dl_events[0])
            self.assertIn("/s", meta_str)
            self.assertIn("~", meta_str)

    def test_retry_200_full_restart_fallback_and_cancel_during_backoff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mf, zip_bytes = self._build_es_manifest_and_bytes(work)
            split = max(128, len(zip_bytes) // 3)

            # 1) Server ignores Range and returns 200 OK full payload on attempt 3
            data_dir_a = work / "data_a"
            attempts = [0]
            sleeps: list[float] = []

            def opener_200_fallback(req):
                attempts[0] += 1
                if attempts[0] == 1:
                    return _MockHttpResponse(zip_bytes, status=200, fail_after=split)
                if attempts[0] == 2:
                    raise HTTPError(req.full_url, 503, "Service Unavailable", {}, None)
                # Attempt 3: return full 200 OK ignoring Range -> must restart cleanly from 0
                return _MockHttpResponse(zip_bytes, status=200)

            st = install_language_pack(
                "es",
                data_dir=data_dir_a,
                manifest=mf,
                opener=opener_200_fallback,
                sleep_fn=sleeps.append,
                chunk_size=4096,
            )
            self.assertTrue(st.installed)
            self.assertEqual(attempts[0], 3)
            self.assertEqual(sleeps, [1.0, 2.0])

            # 2) Cancel during retry backoff aborts immediately without proceeding to attempt 2
            data_dir_b = work / "data_b"
            cancel_ev = threading.Event()
            seen_calls = [0]

            def opener_always_fail(req):
                seen_calls[0] += 1
                raise URLError("offline")

            def cancel_on_sleep(_delay: float) -> None:
                cancel_ev.set()

            with self.assertRaises(LanguagePackCancelledError):
                install_language_pack(
                    "es",
                    data_dir=data_dir_b,
                    manifest=mf,
                    opener=opener_always_fail,
                    cancel_event=cancel_ev,
                    sleep_fn=cancel_on_sleep,
                )
            self.assertEqual(seen_calls[0], 1)
            self.assertFalse(is_language_installed("es", data_dir=data_dir_b, manifest=mf))

            # 3) Non-retryable 404 fails fast on attempt 1 (zero retry backoff; isolates from dev dist/)
            data_dir_c = work / "data_c"
            seen_404_urls: list[str] = []
            sleeps_404: list[float] = []

            def opener_404(req):
                seen_404_urls.append(req.full_url)
                raise HTTPError(req.full_url, 404, "Not Found", {}, None)

            with mock.patch("fishing_intelligence.lang_packs._unfrozen_dev_dist_dir", return_value=None):
                with self.assertRaises(LanguagePackError):
                    install_language_pack(
                        "es",
                        data_dir=data_dir_c,
                        manifest=mf,
                        opener=opener_404,
                        sleep_fn=sleeps_404.append,
                    )
            self.assertEqual(sleeps_404, [])
            self.assertEqual(len(seen_404_urls), len(set(seen_404_urls)))
            self.assertLessEqual(len(seen_404_urls), 2)


class TestV104Wave2LocaleParity(unittest.TestCase):
    def test_15_locale_parity_and_zero_vietnamese_leaks_for_wave2_keys(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        vi_markers = ("Phím tắt toàn cục", "Sao lưu ngay", "Khôi phục sao lưu", "Phát hiện game đang chạy")
        wave2_keys = (
            "settings.tab_hotkeys",
            "lang_packs.phase_retrying",
            "lang_packs.phase_extracting",
            "lang_packs.retry_badge",
            "lang_packs.autoprompt_banner",
            "lang_packs.autoprompt_download_btn",
            "lang_packs.autoprompt_later_btn",
            "hotkeys.section_title",
            "hotkeys.action_toggle_overlay",
            "hotkeys.action_toggle_streamer_mode",
            "hotkeys.action_rescan_uid_language",
            "hotkeys.reset_defaults",
            "backup.section_title",
            "backup.export_btn",
            "backup.restore_btn",
        )
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            for key in wave2_keys:
                val = strings.get(key, "")
                self.assertTrue(val and val != key, f"missing {key} in {code}")
                if code != "vi":
                    for vm in vi_markers:
                        self.assertNotIn(vm, val, f"Vietnamese leak {vm!r} in {code}.{key}")
            if code == "vi":
                for key, val in strings.items():
                    low = val.casefold()
                    self.assertNotIn("đọc-only", low, f"mechanical term in vi.{key}")
                    self.assertNotIn("chỉ đọc", low, f"mechanical term in vi.{key}")


if __name__ == "__main__":
    unittest.main()
