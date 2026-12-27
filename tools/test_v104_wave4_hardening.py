# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Adversarial & unit tests for PEP HUD v1.0.4 Wave 4 Clean-Room Hardening.

Covers:
1. OWASP ASVS V5.2-V5.3 safe ZIP archive extraction (`safe_archive.py` + `lang_packs.py`
   + `backup_manager.py` + `updater.py`): Zip-Slip, absolute/UNC/drive paths, Windows
   reserved device names, Unix symlinks, streaming zip-bomb, extension allowlists,
   and zero raw `extractall()` calls.
2. Win32 CCD HDR/DPI probe (`display_hdr.py`) + pure-NumPy Reinhard HDR->SDR LUT
   + double-`IsIconic` ABA capture guard + atomic `UpdateLayeredWindow` verification.
3. Soft-Edge Chebyshev (`soft_edge=24`) OCR fallback + Two-Phase Commit OCR Gate
   on transient SQLite contention + SQLite WAL write-batching & flush-on-close durability
   + International Hotkey `AltGr` (`Ctrl+Alt+X`) & `Shift+<symbol>` guards across 15 locales.
4. OWASP ASVS V15.3.2 Auto-Updater strict HTTPS host allowlist + SemVer anti-downgrade guard.
"""

from __future__ import annotations

import ast
import ctypes
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile

import numpy as np
from PIL import Image

from fishing_intelligence.activity import ActivityEvent, ActivityLedger
from fishing_intelligence.backup_manager import BackupValidationError, validate_backup_archive
from fishing_intelligence.display_hdr import (
    DisplayHdrDpiInfo,
    query_display_hdr_dpi,
    reinhard_hdr_to_sdr_lut,
    tonemap_roi_hdr_bgra,
)
from fishing_intelligence.hotkeys import format_tk_keypress_to_combo, parse_hotkey_combo
from fishing_intelligence.i18n import SUPPORTED_LANGUAGES, load_locale_strings, t
from fishing_intelligence.lang_packs import LanguagePackUnsafeArchiveError, _extract_pack_zip_safely
from fishing_intelligence.live import WindowCaptureError, _GraphicsWindowCaptureBackend
from fishing_intelligence.observer import CaptureFrame
from fishing_intelligence.ocr import _iter_roi_variants, _ocr_crop, soft_edge_chebyshev_filter
from fishing_intelligence.overlay_history import OverlayHistory
from fishing_intelligence.safe_archive import (
    ArchiveBombError,
    ArchiveExtensionError,
    ArchivePathTraversalError,
    ArchiveSymlinkError,
    LANG_PACK_ALLOWED_EXTENSIONS,
    safe_extract_zip,
)
from fishing_intelligence.updater import (
    DowngradeRejectedError,
    ReleaseAsset,
    UnsafeArchiveError,
    UntrustedDownloadUrlError,
    UpdateCheckResult,
    download_and_verify_update,
    extract_zip_safely,
    find_checksum_asset,
    match_edition_asset,
    stage_portable_update,
    validate_download_url,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_zip(path: Path, entries: list[tuple[str | zipfile.ZipInfo, bytes]], *, compress: int = zipfile.ZIP_DEFLATED) -> Path:
    with zipfile.ZipFile(path, "w", compression=compress) as zf:
        for name_or_info, data in entries:
            zf.writestr(name_or_info, data)
    return path


def _sample_event(frame_id: str, banner_id: str | None, occurred_at: datetime) -> ActivityEvent:
    return ActivityEvent(
        event_type="catch",
        category="fish",
        canonical_id="fish-test-1",
        name="Cá Test",
        frame_id=frame_id,
        occurred_at=occurred_at,
        confidence=0.98,
        ownership="local_player",
        ownership_evidence="verified_local_single_line",
        action_evidence="banner_match",
        source="test",
        catalog_status="verified",
        banner_id=banner_id,
        quantity=1,
    )


class TestWave4SafeArchive(unittest.TestCase):
    """OWASP ASVS V5.2-V5.3 adversarial ZIP extraction tests."""

    def test_zero_raw_extractall_in_archive_consumers(self) -> None:
        for rel in (
            "fishing_intelligence/lang_packs.py",
            "fishing_intelligence/backup_manager.py",
            "fishing_intelligence/updater.py",
            "fishing_intelligence/safe_archive.py",
        ):
            tree = ast.parse((REPO_ROOT / rel).read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(
                        node.func.attr,
                        ("extractall", "extract"),
                        f"Forbidden raw ZipFile.{node.func.attr}() found in {rel}",
                    )

    def test_rejects_zip_slip_absolute_drive_unc_and_reserved_names(self) -> None:
        malicious_names = [
            "../evil.txt",
            "a/../../evil.txt",
            "/etc/passwd",
            "\\Windows\\win.ini",
            "C:evil.txt",
            "C:\\evil.txt",
            "//server/share/evil.txt",
            "CON.txt",
            "nested/NUL.json",
            "COM1.txt",
            "LPT9.onnx",
            "aux.txt",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for idx, bad_name in enumerate(malicious_names):
                zp = _make_zip(tmp_path / f"bad_{idx}.zip", [(bad_name, b"payload")])
                dest = tmp_path / f"out_{idx}"
                with self.assertRaises(ArchivePathTraversalError, msg=f"Failed to reject {bad_name!r}"):
                    safe_extract_zip(zp, dest)
                # Ensure zero partial files leaked into dest or parent
                self.assertEqual(list(dest.rglob("*")), [])

    def test_rejects_unix_symlink_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            info = zipfile.ZipInfo("link.txt")
            info.external_attr = (0o120777 << 16)
            zp = _make_zip(tmp_path / "symlink.zip", [(info, b"/etc/passwd")])
            dest = tmp_path / "out"
            with self.assertRaises(ArchiveSymlinkError):
                safe_extract_zip(zp, dest)
            self.assertEqual(list(dest.rglob("*")), [])

    def test_rejects_streaming_zip_bomb_and_wipes_staging(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 2 MiB of zeros compresses > 1000x; tests both max_total_bytes AND ratio guard.
            bomb_payload = b"\x00" * (2 * 1024 * 1024)
            zp = _make_zip(tmp_path / "bomb.zip", [("good.txt", b"hello"), ("bomb.txt", bomb_payload)])
            dest = tmp_path / "out"
            with self.assertRaises(ArchiveBombError):
                safe_extract_zip(zp, dest, max_total_bytes=512 * 1024)
            # Atomic abort: even 'good.txt' must NOT remain in dest, and no staging folder left behind
            self.assertEqual(list(dest.rglob("*")), [])
            self.assertEqual([p for p in tmp_path.iterdir() if p.name.startswith(".pep-safe-zip-")], [])

            # High-ratio bomb with generous max_total_bytes still caught by compression ratio limit
            dest2 = tmp_path / "out2"
            with self.assertRaises(ArchiveBombError):
                safe_extract_zip(zp, dest2, max_total_bytes=10 * 1024 * 1024, max_compression_ratio=50.0)
            self.assertEqual(list(dest2.rglob("*")), [])

    def test_extension_allowlist_enforced_in_lang_packs_and_backups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # Disallowed .exe inside lang pack ZIP
            bad_lp = _make_zip(tmp_path / "bad_lp.zip", [("evil.exe", b"MZ")])
            with self.assertRaises(ArchiveExtensionError):
                safe_extract_zip(bad_lp, tmp_path / "out_lp_raw", allowed_extensions=LANG_PACK_ALLOWED_EXTENSIONS)
            with self.assertRaises(LanguagePackUnsafeArchiveError):
                _extract_pack_zip_safely(bad_lp, tmp_path / "out_lp")

            # Valid lang pack extensions (.onnx, .ttc, .ttf, .json, .txt) succeed
            good_lp = _make_zip(
                tmp_path / "good_lp.zip",
                [
                    ("locales/ja.json", b"{}"),
                    ("models/cjk.onnx", b"ONNX"),
                    ("fonts/cjk.ttc", b"TTC"),
                    ("models/dict.txt", b"a\n"),
                ],
            )
            rels = _extract_pack_zip_safely(good_lp, tmp_path / "out_lp_ok")
            self.assertEqual(sorted(rels), ["fonts/cjk.ttc", "locales/ja.json", "models/cjk.onnx", "models/dict.txt"])

            # Disallowed .bat inside backup archive fails validation cleanly
            bad_bk = _make_zip(tmp_path / "bad_bk.zip", [("evil.bat", b"echo hi")])
            with self.assertRaises(BackupValidationError):
                validate_backup_archive(bad_bk, extract_dir=tmp_path / "out_bk")

            # Updater extract_zip_safely rejects symlink/traversal via UnsafeArchiveError
            bad_upd = _make_zip(tmp_path / "bad_upd.zip", [("../escape.dll", b"x")])
            with self.assertRaises(UnsafeArchiveError):
                extract_zip_safely(bad_upd, tmp_path / "out_upd")


class TestWave4DisplayHdrAndCaptureAba(unittest.TestCase):
    """Win32 CCD HDR/DPI probe, pure-NumPy Reinhard LUT, double-IsIconic ABA guard, atomic ULW."""

    def test_query_display_hdr_dpi_is_fail_safe(self) -> None:
        info = query_display_hdr_dpi(None)
        self.assertIsInstance(info, DisplayHdrDpiInfo)
        self.assertIsInstance(info.hdr_active, bool)
        self.assertGreaterEqual(info.sdr_white_nits, 80.0)
        self.assertGreaterEqual(info.dpi_x, 72)
        self.assertGreaterEqual(info.dpi_y, 72)
        self.assertGreater(info.dpi_scale, 0.0)

    def test_reinhard_hdr_lut_and_roi_tonemap_behavior(self) -> None:
        lut = np.frombuffer(reinhard_hdr_to_sdr_lut(240.0), dtype=np.uint8)
        self.assertEqual(lut.shape, (256,))
        self.assertEqual(int(lut[0]), 0)
        # Strictly non-decreasing monotonic LUT
        self.assertTrue(bool(np.all(np.diff(lut.astype(np.int16)) >= 0)))
        # Compresses blown-out highlights below 255 while preserving midtones
        self.assertLess(int(lut[255]), 255)
        self.assertGreater(int(lut[128]), 80)

        # SDR path (hdr_active=False): exact O(1) pass-through (zero mutation)
        overexposed = np.full((32, 64, 3), 252, dtype=np.uint8)
        sdr_out = tonemap_roi_hdr_bgra(overexposed, hdr_active=False)
        self.assertIs(sdr_out, overexposed)

        # HDR path (hdr_active=True) on non-clipped normal ROI: untouched
        normal_roi = np.full((32, 64, 3), 120, dtype=np.uint8)
        hdr_normal_out = tonemap_roi_hdr_bgra(normal_roi, hdr_active=True, sdr_white_nits=240.0)
        self.assertIs(hdr_normal_out, normal_roi)

        # HDR path (hdr_active=True) on blown-out ROI: LUT compresses highlights cleanly
        hdr_clipped_out = tonemap_roi_hdr_bgra(overexposed, hdr_active=True, sdr_white_nits=240.0)
        self.assertEqual(hdr_clipped_out.shape, overexposed.shape)
        self.assertEqual(hdr_clipped_out.dtype, np.uint8)
        self.assertLess(int(hdr_clipped_out.max()), 252)

        # Float HDR ROI -> bounded uint8 SDR
        fp_hdr = np.full((16, 16, 4), 4.0, dtype=np.float32)
        fp_out = tonemap_roi_hdr_bgra(fp_hdr, hdr_active=True, sdr_white_nits=203.0)
        self.assertEqual(fp_out.dtype, np.uint8)
        self.assertEqual(fp_out.shape, (16, 16, 4))
        self.assertEqual(int(fp_out[:, :, 3].min()), 255)

        # _ocr_crop applies ROI-only Reinhard LUT when CaptureFrame.hdr_active=True
        bgra = np.full((40, 80, 4), 253, dtype=np.uint8)
        now = datetime.now(timezone.utc)
        frame_sdr = CaptureFrame("f-sdr", now, 80, 40, bgra.tobytes(), "BGRA32", 80 * 4, hdr_active=False)
        frame_hdr = CaptureFrame("f-hdr", now, 80, 40, bgra.tobytes(), "BGRA32", 80 * 4, hdr_active=True, sdr_white_nits=240.0)
        crop_sdr = np.asarray(_ocr_crop(frame_sdr, (0, 0, 80, 40)))
        crop_hdr = np.asarray(_ocr_crop(frame_hdr, (0, 0, 80, 40)))
        self.assertEqual(int(crop_sdr.max()), 253)
        self.assertLess(int(crop_hdr.max()), 253)

    def test_double_is_iconic_aba_guard_rejects_mid_query_minimize(self) -> None:
        class _FakeUser32:
            def __init__(self) -> None:
                self.iconic_calls = 0

            def IsIconic(self, _hwnd) -> int:
                self.iconic_calls += 1
                # First call (pre-query): not minimized. Second call (post-query ABA): minimized!
                return 0 if self.iconic_calls == 1 else 1

            def GetClientRect(self, _hwnd, rect_ptr) -> int:
                rect = ctypes.cast(rect_ptr, ctypes.POINTER(ctypes.wintypes.RECT)).contents
                rect.left, rect.top, rect.right, rect.bottom = 0, 0, 1280, 720
                return 1

            def ClientToScreen(self, _hwnd, pt_ptr) -> int:
                pt = ctypes.cast(pt_ptr, ctypes.POINTER(ctypes.wintypes.POINT)).contents
                pt.x, pt.y = 100, 100
                return 1

        class _FakeDwmapi:
            def DwmGetWindowAttribute(self, *_args) -> int:
                return 1

        backend = object.__new__(_GraphicsWindowCaptureBackend)
        backend.user32 = _FakeUser32()
        backend.dwmapi = _FakeDwmapi()

        with self.assertRaises(WindowCaptureError) as ctx:
            backend._client_crop(12345, 1280, 720)
        self.assertIn("ABA", str(ctx.exception))
        self.assertGreaterEqual(backend.user32.iconic_calls, 2)


class TestWave4OcrTwoPhaseWalAndHotkeys(unittest.TestCase):
    """Soft-Edge Chebyshev filter, 2PC OCR gate, SQLite WAL batching, and AltGr/Shift-symbol hotkeys."""

    def test_soft_edge_chebyshev_preserves_antialiasing_and_runs_only_as_fallback(self) -> None:
        # Build synthetic banner crop with bright white glyph core + anti-aliased edge + colored glare bg
        arr = np.zeros((24, 60, 3), dtype=np.uint8)
        arr[:, :] = (40, 80, 120)  # colored backdrop (far from white)
        arr[8:16, 12:48] = (255, 255, 255)  # crisp white stroke core
        # Anti-aliased halo pixel at Chebyshev distance ~84 (inside [72, 72+24])
        arr[7, 12:48] = (171, 171, 171)
        img = Image.fromarray(arr, mode="RGB")

        out = soft_edge_chebyshev_filter(img, soft_edge=24, threshold=72)
        out_arr = np.asarray(out, dtype=np.uint8)
        self.assertEqual(out_arr.shape, (24, 60, 3))
        # Core stroke -> dark ink (20), backdrop -> light paper (245)
        self.assertEqual(int(out_arr[10, 20, 0]), 20)
        self.assertEqual(int(out_arr[2, 2, 0]), 245)
        # Anti-aliased edge pixel must stay strictly intermediate (neither 20 nor 245!)
        edge_val = int(out_arr[7, 20, 0])
        self.assertGreater(edge_val, 30)
        self.assertLess(edge_val, 235)

        # Verify variant ordering: chebyshev_soft is yielded ONLY for banner=True AFTER crop/clean/upscale/contrast
        bgra = np.zeros((24, 60, 4), dtype=np.uint8)
        bgra[:, :, :3] = arr[:, :, ::-1]
        bgra[:, :, 3] = 255
        frame = CaptureFrame("f1", datetime.now(timezone.utc), 60, 24, bgra.tobytes(), "BGRA32", 60 * 4)
        banner_variants = [name for name, _ in _iter_roi_variants(frame, (0, 0, 60, 24), banner=True)]
        non_banner_variants = [name for name, _ in _iter_roi_variants(frame, (0, 0, 60, 24), banner=False)]
        self.assertIn("chebyshev_soft", banner_variants)
        self.assertNotIn("chebyshev_soft", non_banner_variants)
        self.assertGreater(banner_variants.index("chebyshev_soft"), banner_variants.index("contrast"))

    def test_two_phase_commit_retries_cleanly_after_transient_sqlite_error(self) -> None:
        from fishing_intelligence.overlay import DesktopOverlay

        now = datetime.now(timezone.utc)
        ledger = ActivityLedger(started_at=now)
        ev = _sample_event("frame-2pc-1", "activity_banner_row_1:fish-test-1", now)
        self.assertTrue(ledger.advance_frame(ev.frame_id, ev.occurred_at))

        class _FlakyHistory:
            def __init__(self) -> None:
                self.calls = 0

            def record(self, *_args, **_kwargs) -> bool:
                self.calls += 1
                if self.calls == 1:
                    raise sqlite3.OperationalError("database is locked")
                return True

        fake_win = object.__new__(DesktopOverlay)
        fake_win._history = _FlakyHistory()
        fake_win._process_session = object()
        fake_win._status_session_id = None
        fake_win._active_uid = None
        fake_win._lifetime = 0

        # Phase 1 transient SQLite lock: _persist_activity returns False cleanly,
        # and ActivityLedger does NOT mark frame/banner committed or increment counts.
        self.assertFalse(ledger.record(ev, persist=fake_win._persist_activity))
        self.assertEqual(ledger.event_count, 0)
        self.assertEqual(fake_win._lifetime, 0)
        self.assertNotIn(ev.frame_id, ledger._seen_frames)
        self.assertNotIn(ev.banner_id, ledger._seen_banners)

        # Phase 2 retry succeeds and commits cleanly
        self.assertTrue(ledger.record(ev, persist=fake_win._persist_activity))
        self.assertEqual(ledger.event_count, 1)
        self.assertEqual(fake_win._lifetime, 1)
        self.assertIn(ev.frame_id, ledger._seen_frames)
        self.assertIn(ev.banner_id, ledger._seen_banners)
        # Duplicate after commit is properly deduplicated
        self.assertFalse(ledger.record(ev, persist=fake_win._persist_activity))

    def test_sqlite_wal_write_batching_and_flush_on_close_durability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "overlay-history.sqlite3"
            t0 = datetime.now(timezone.utc)
            with OverlayHistory(db_path, wal_batch_enabled=True, wal_batch_max_events=4, wal_batch_interval_s=10.0) as hist:
                jmode = str(hist.connection.execute("PRAGMA journal_mode").fetchone()[0]).lower()
                sync_val = int(hist.connection.execute("PRAGMA synchronous").fetchone()[0])
                self.assertEqual(jmode, "wal")
                self.assertEqual(sync_val, 1)  # NORMAL == 1

                sess = hist.attach(4242, t0, observed_at=t0, monotonic=10.0)
                # Record 3 events (< batch_max_events=4) -> buffered in open WAL txn
                for i in range(3):
                    ev = _sample_event(f"f-{i}", f"activity_banner_row_1:item-{i}", t0)
                    self.assertTrue(hist.record(sess, ev))
                self.assertEqual(hist.pending_batched_writes, 3)

                # 4th event reaches batch_max_events=4 -> auto-flushes to 0 pending
                ev4 = _sample_event("f-3", "activity_banner_row_1:item-3", t0)
                self.assertTrue(hist.record(sess, ev4))
                self.assertEqual(hist.pending_batched_writes, 0)

                # Record 2 more buffered events and exit context -> close() flushes synchronously (0 data loss)
                for i in range(4, 6):
                    ev = _sample_event(f"f-{i}", f"activity_banner_row_1:item-{i}", t0)
                    self.assertTrue(hist.record(sess, ev))
                self.assertEqual(hist.pending_batched_writes, 2)

            # Re-open fresh read-only connection after close: all 6 events MUST be durable + integrity ok
            with OverlayHistory(db_path, read_only=True) as ro:
                self.assertEqual(ro.event_count(), 6)
                integrity = ro.connection.execute("PRAGMA integrity_check").fetchone()[0]
                self.assertEqual(str(integrity).lower(), "ok")

    def test_hotkey_altgr_and_shift_symbol_guards_and_15_locale_warnings(self) -> None:
        # AltGr conflicts (Ctrl+Alt+<key>) rejected
        for combo in ("Ctrl+Alt+X", "Ctrl+Alt+H", "Ctrl+Alt+Shift+S", "Control+Alt+F5"):
            parsed, err = parse_hotkey_combo(combo)
            self.assertIsNone(parsed, f"Expected rejection for {combo}")
            self.assertEqual(err, "altgr_conflict")

        # Bare Shift+<symbol> rejected (both string parser and Tk keypress formatter)
        for combo in ("Shift+/", "Shift+-", "Shift+=", "Shift+;", "Shift+?", "Shift+!"):
            parsed, err = parse_hotkey_combo(combo)
            self.assertIsNone(parsed, f"Expected rejection for {combo}")
            self.assertEqual(err, "shift_symbol_conflict")

        tk_combo, tk_err = format_tk_keypress_to_combo("question", 0x0001)  # Shift + / on US layout
        self.assertIsNone(tk_combo)
        self.assertEqual(tk_err, "shift_symbol_conflict")

        tk_altgr, tk_altgr_err = format_tk_keypress_to_combo("x", 0x0004 | 0x0008)  # Ctrl+Alt+X
        self.assertIsNone(tk_altgr)
        self.assertEqual(tk_altgr_err, "altgr_conflict")

        # Valid safe combos still accepted
        ok_parsed, ok_err = parse_hotkey_combo("Ctrl+Shift+H")
        self.assertIsNone(ok_err)
        self.assertIsNotNone(ok_parsed)
        self.assertEqual(ok_parsed.canonical, "Ctrl+Shift+H")

        ok_alt, ok_alt_err = parse_hotkey_combo("Alt+H")
        self.assertIsNone(ok_alt_err)
        self.assertIsNotNone(ok_alt)

        # Verify all 15 locale packs include non-empty localized warning strings
        for lang in SUPPORTED_LANGUAGES:
            pack = load_locale_strings(lang)
            self.assertTrue(pack.get("hotkeys.err_altgr_conflict"), f"Missing altgr string in {lang}")
            self.assertTrue(pack.get("hotkeys.err_shift_symbol_conflict"), f"Missing shift_symbol string in {lang}")
            self.assertNotEqual(t("hotkeys.err_altgr_conflict", lang), "hotkeys.err_altgr_conflict")
            self.assertNotEqual(t("hotkeys.err_shift_symbol_conflict", lang), "hotkeys.err_shift_symbol_conflict")


class TestWave4UpdaterHardening(unittest.TestCase):
    """OWASP ASVS V15.3.2 HTTPS allowlist & SemVer anti-downgrade guard tests."""

    def test_download_url_allowlist(self) -> None:
        # Trusted URLs pass
        valid_urls = [
            "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/PEP-HUD-v1.0.5-win64-portable.zip",
            "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/SHA256SUMS.txt",
            "https://objects.githubusercontent.com/github-production-release-asset-2e65be/12345/asset.zip",
        ]
        for u in valid_urls:
            self.assertEqual(validate_download_url(u), u)

        # Untrusted URLs fail closed
        invalid_urls = [
            "http://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/PEP-HUD-v1.0.5-win64-portable.zip",
            "https://evil.example.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/a.zip",
            "https://github.com/evil/PEP-HUD/releases/download/v1.0.5/PEP-HUD-v1.0.5-win64-portable.zip",
            "https://user:pass@github.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/a.zip",
            "https://github.com/LongLeo287/PEP-HUD/releases/download/../evil/a.zip",
            "https://github.com.evil.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/a.zip",
            "https://objects.githubusercontent.com/",
        ]
        for u in invalid_urls:
            with self.assertRaises(UntrustedDownloadUrlError, msg=f"Failed to reject URL {u!r}"):
                validate_download_url(u)

        # match_edition_asset & find_checksum_asset ignore untrusted hosts
        bad_assets = [
            {"name": "PEP-HUD-v1.0.5-win64-portable.zip", "browser_download_url": "https://evil.invalid/a.zip", "size": 100},
            {"name": "SHA256SUMS.txt", "browser_download_url": "https://evil.invalid/SHA256SUMS.txt", "size": 64},
        ]
        self.assertIsNone(match_edition_asset(bad_assets, "unified"))
        self.assertIsNone(find_checksum_asset(bad_assets))

    def test_download_rejects_untrusted_host_before_network(self) -> None:
        called = {"net": 0}

        def fail_opener(_req):
            called["net"] += 1
            raise AssertionError("Network opener should never be called for untrusted URLs")

        res = UpdateCheckResult(
            status="update_available",
            current_version="1.0.4",
            edition="unified",
            update_available=True,
            latest_version="1.0.5",
            asset=ReleaseAsset(
                name="PEP-HUD-v1.0.5-win64-portable.zip",
                download_url="https://evil.example.com/PEP-HUD-v1.0.5-win64-portable.zip",
                size=100,
            ),
            checksum_asset=ReleaseAsset(
                name="SHA256SUMS.txt",
                download_url="https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/SHA256SUMS.txt",
                size=64,
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UntrustedDownloadUrlError):
                download_and_verify_update(res, Path(tmp), opener=fail_opener)
        self.assertEqual(called["net"], 0)

    def test_anti_downgrade_semver_guard_in_download_and_stage(self) -> None:
        for bad_target in ("1.0.3", "1.0.4", "1.0.4-rc.1"):
            res = UpdateCheckResult(
                status="update_available",
                current_version="1.0.4",
                edition="unified",
                update_available=True,
                latest_version=bad_target,
                asset=ReleaseAsset(
                    name=f"PEP-HUD-v{bad_target}-win64-portable.zip",
                    download_url=f"https://github.com/LongLeo287/PEP-HUD/releases/download/v{bad_target}/PEP-HUD-v{bad_target}-win64-portable.zip",
                    size=100,
                ),
                checksum_asset=ReleaseAsset(
                    name="SHA256SUMS.txt",
                    download_url=f"https://github.com/LongLeo287/PEP-HUD/releases/download/v{bad_target}/SHA256SUMS.txt",
                    size=64,
                ),
            )
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(DowngradeRejectedError, msg=f"Failed to reject downgrade to {bad_target}"):
                    download_and_verify_update(res, Path(tmp))

                zp = _make_zip(Path(tmp) / "pkg.zip", [("PEP-HUD/app.txt", b"ok")])
                sha = hashlib.sha256(zp.read_bytes()).hexdigest()
                with self.assertRaises(DowngradeRejectedError):
                    stage_portable_update(
                        zp,
                        Path(tmp) / "app",
                        expected_sha256=sha,
                        target_version=bad_target,
                        current_version="1.0.4",
                    )


if __name__ == "__main__":
    unittest.main(verbosity=2)
