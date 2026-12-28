# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 9 regression tests for real-user GitHub Issues #9 & #10 root-cause fixes.

Covers:
1. [P0] Updater `_internal` file-lock retry backoff, unique backup/staging dirs
   (zero `already exists` collisions), stale artifact cleanup on update & startup,
   and clean-exit sentinel written BEFORE update handoff.
2. [P0] Windows 11 Build 26300 WGC 2.5s timeout / stream-closed fallback escalation
   (`5s -> 30s -> 120s -> sticky gdi_printwindow`), no premature strike reset on
   brief WGC frame or fallback success, safe bounded WGC disposal, no false WGC
   failures when minimized/unfocused/paused, and rate-limited warning logs.
3. [P1] Clean-exit sentinel on updater handoff, Windows `WM_QUERYENDSESSION` /
   `WM_ENDSESSION`, and `atexit`, plus zero `CozyGatherPill._disabled` /
   `ManagerPalette.btn_sec_hover` regressions.
4. [P1] 1-shot Backpack HUD language probe skipping black/loading/invalid frames,
   bounded retry budget (max 5 in-world attempts), 0 periodic OCR once locked,
   and flicker-free Streamer Mode startup UID capture waiting for valid non-black
   frames with valid `game_client_size`.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

from fishing_intelligence.crash_guard import (
    consume_pending_crash_report,
    crash_sentinel_path,
    mark_process_started,
)
from fishing_intelligence.live import (
    CaptureFrame,
    GameplaySurfaceEvidence,
    LiveUidAdapter,
    WgcFallbackRequired,
    WindowCaptureError,
    WindowsWindowCaptureProvider,
    _GraphicsCaptureStream,
    _log_capture_warning_rate_limited,
    _reset_capture_warning_rate_limits,
    detect_game_language_from_hud_frame,
)
from fishing_intelligence.manager_window import (
    PepHudManagerWindow,
    _WM_ENDSESSION,
    _WM_QUERYENDSESSION,
)
from fishing_intelligence.ocr import OcrResult
from fishing_intelligence.overlay import BannerStackQueueTracker, DesktopOverlay, WindowIdentity
from fishing_intelligence.overlay_settings import OverlaySettings
from fishing_intelligence.updater import (
    StagedUpdate,
    cleanup_stale_update_artifacts,
    write_update_helper_script,
)


REPO_ROOT = Path(__file__).resolve().parent.parent


def _bgra_frame(
    width: int,
    height: int,
    rgb: tuple[int, int, int],
    *,
    frame_id: str = "wave9-frame",
    mono: float = 10.0,
) -> CaptureFrame:
    arr = np.zeros((height, width, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[2]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[0]
    arr[:, :, 3] = 255
    return CaptureFrame(
        frame_id=frame_id,
        captured_at=datetime(2026, 12, 28, 12, 0, 0, tzinfo=timezone.utc),
        width=width,
        height=height,
        payload=arr.tobytes(),
        pixel_format="BGRA32",
        stride=width * 4,
        captured_monotonic=mono,
    )


class TestWave9UpdaterLockAndCollisionFixes(unittest.TestCase):
    """[P0] Updater `_internal` backup collision, transient lock retry, and startup sweep."""

    def test_cleanup_stale_update_artifacts_sweeps_remnants_and_preserves_data(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_root = Path(tmp) / "app"
            (app_root / "data").mkdir(parents=True)
            (app_root / "data" / "fishing-overlay.sqlite3").write_bytes(b"SQLITE")
            (app_root / "pep-hud-bootstrap.json").write_text('{"data_dir": "./data"}\n', encoding="utf-8")
            (app_root / "_internal").mkdir()
            (app_root / "_internal" / "active.dll").write_bytes(b"ACTIVE")

            # Stale remnants from older or interrupted updates
            (app_root / "_internal.pep-hud-old").mkdir()
            (app_root / "_internal.pep-hud-old" / "old.dll").write_bytes(b"OLD")
            (app_root / "_internal.pep-hud-new").mkdir()
            (app_root / "_internal.bak.20261228100000-4242").mkdir()
            (app_root / "_internal.bak.20261228100000-4242" / "stale.pyd").write_bytes(b"STALE")
            (app_root / "_internal.new.20261228100000-4242").mkdir()
            (app_root / "PEP-HUD.exe.old.1234").write_bytes(b"OLDEXE")

            removed = cleanup_stale_update_artifacts(app_root)
            self.assertIn("_internal.pep-hud-old", removed)
            self.assertIn("_internal.pep-hud-new", removed)
            self.assertIn("_internal.bak.20261228100000-4242", removed)
            self.assertIn("_internal.new.20261228100000-4242", removed)
            self.assertIn("PEP-HUD.exe.old.1234", removed)

            # Preserved active & user entries remain untouched
            self.assertTrue((app_root / "data" / "fishing-overlay.sqlite3").is_file())
            self.assertTrue((app_root / "pep-hud-bootstrap.json").is_file())
            self.assertTrue((app_root / "_internal" / "active.dll").is_file())

    def test_helper_script_uses_unique_backup_dirs_and_survives_stale_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "app"
            staging = root / "staging"
            (app_root / "data").mkdir(parents=True)
            (app_root / "data" / "overlay-settings.json").write_text('{"keep": true}\n', encoding="utf-8")
            (app_root / "pep-hud-bootstrap.json").write_text('{"mode": "portable"}\n', encoding="utf-8")
            (app_root / "_internal").mkdir()
            (app_root / "_internal" / "old_mod.txt").write_text("v1.0.3", encoding="utf-8")
            (app_root / "PEP-HUD.exe").write_bytes(b"OLD_EXE")

            # Seed colliding stale dirs from a previous failed update attempt
            (app_root / "_internal.pep-hud-old").mkdir()
            (app_root / "_internal.pep-hud-old" / "leftover.dll").write_bytes(b"LEFTOVER")
            (app_root / "_internal.bak.20261228000000-99").mkdir()

            (staging / "_internal").mkdir(parents=True)
            (staging / "_internal" / "new_mod.txt").write_text("v1.0.4", encoding="utf-8")
            (staging / "PEP-HUD.exe").write_bytes(b"NEW_EXE")
            # Ensure staged archive's data/ is never copied over user data/
            (staging / "data").mkdir()
            (staging / "data" / "overlay-settings.json").write_text('{"overwrite": true}\n', encoding="utf-8")

            log_file = app_root / "data" / "logs" / "updater.log"
            script_path = write_update_helper_script(
                staging,
                app_root,
                current_pid=0,
                relaunch_exe=None,
                script_dir=root / "work",
                cleanup_dir=None,
                log_file=log_file,
                wait_timeout_seconds=1.0,
            )
            script_text = script_path.read_text(encoding="utf-8-sig")
            self.assertIn("$retryAttempts = 40", script_text)
            self.assertIn("_internal.bak.$uniq", script_text)
            self.assertIn("_internal.new.$uniq", script_text)
            self.assertIn("Win32_Process", script_text)
            self.assertIn("Remove-StaleUpdateArtifacts", script_text)

            if sys.platform == "win32":
                proc = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                self.assertEqual(proc.returncode, 0, f"updater failed: {proc.stdout}\n{proc.stderr}\n{log_file.read_text(encoding='utf-8') if log_file.is_file() else ''}")
                self.assertEqual((app_root / "_internal" / "new_mod.txt").read_text(encoding="utf-8"), "v1.0.4")
                self.assertFalse((app_root / "_internal" / "old_mod.txt").exists())
                self.assertEqual((app_root / "PEP-HUD.exe").read_bytes(), b"NEW_EXE")
                self.assertEqual((app_root / "data" / "overlay-settings.json").read_text(encoding="utf-8"), '{"keep": true}\n')
                self.assertEqual((app_root / "pep-hud-bootstrap.json").read_text(encoding="utf-8"), '{"mode": "portable"}\n')
                # Stale backup dirs swept cleanly after swap
                self.assertEqual([p.name for p in app_root.glob("_internal.*")], [])

    @unittest.skipUnless(sys.platform == "win32", "Windows file lock retry test")
    def test_helper_script_retries_through_transient_internal_file_lock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_root = root / "app"
            staging = root / "staging"
            (app_root / "_internal").mkdir(parents=True)
            locked_file = app_root / "_internal" / "locked.bin"
            locked_file.write_bytes(b"LOCKED_OLD")
            (staging / "_internal").mkdir(parents=True)
            (staging / "_internal" / "fresh.bin").write_bytes(b"FRESH_NEW")
            log_file = app_root / "data" / "logs" / "updater.log"

            script_path = write_update_helper_script(
                staging,
                app_root,
                current_pid=0,
                relaunch_exe=None,
                script_dir=root / "work",
                cleanup_dir=None,
                log_file=log_file,
                wait_timeout_seconds=0.5,
                retry_attempts=40,
                retry_base_delay_ms=150,
                retry_max_delay_ms=300,
            )

            # Hold an exclusive Windows file handle inside _internal for ~1.1s so
            # Move-Item _internal -> _internal.bak.<ts> hits transient sharing violation
            # and MUST recover via retry backoff.
            lock_acquired = threading.Event()
            release_lock = threading.Event()

            def _hold_lock() -> None:
                fh = locked_file.open("r+b")
                try:
                    lock_acquired.set()
                    release_lock.wait(timeout=3.0)
                finally:
                    fh.close()

            locker = threading.Thread(target=_hold_lock, daemon=True)
            locker.start()
            self.assertTrue(lock_acquired.wait(timeout=2.0))
            timer = threading.Timer(1.1, release_lock.set)
            timer.start()
            try:
                proc = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
            finally:
                timer.cancel()
                release_lock.set()
                locker.join(timeout=2.0)

            log_text = log_file.read_text(encoding="utf-8") if log_file.is_file() else ""
            self.assertEqual(proc.returncode, 0, f"Transient lock retry failed:\n{log_text}")
            self.assertIn("finished successfully", log_text)
            self.assertEqual((app_root / "_internal" / "fresh.bin").read_bytes(), b"FRESH_NEW")
            self.assertFalse((app_root / "_internal" / "locked.bin").exists())


class TestWave9WgcEscalationAndStickyFallback(unittest.TestCase):
    """[P0] Win11 Build 26300 WGC 2.5s timeout/close escalation & anti-thrash."""

    def test_wgc_strike_escalates_5s_30s_120s_to_sticky_gdi_and_does_not_reset_on_brief_open(self) -> None:
        _reset_capture_warning_rate_limits()
        now_box = [100.0]

        class _FlakyWgcStream:
            def __init__(self, fail_after_frames: int) -> None:
                self.remaining_ok = fail_after_frames
                self.capture_tier = "wgc_win11_24h2"
                self.client_pixels = True
                self.closed = False

            def drain_frames(self):
                if self.remaining_ok > 0:
                    self.remaining_ok -= 1
                    arr = np.full((64, 64, 4), 110, dtype=np.uint8)
                    return ((64, 64, arr.tobytes()),)
                raise WgcFallbackRequired("wgc_win11_24h2 returned no frames within 2.5 seconds (os_build=26300)")

            def close(self) -> None:
                self.closed = True

        class _HealthyGdiStream:
            def __init__(self) -> None:
                self.capture_tier = "gdi_printwindow"
                self.client_pixels = True
                self.closed = False

            def drain_frames(self):
                arr = np.full((64, 64, 4), 95, dtype=np.uint8)
                return ((64, 64, arr.tobytes()),)

            def close(self) -> None:
                self.closed = True

        class _FlakyBackend:
            def __init__(self) -> None:
                self.wgc_streams: list[_FlakyWgcStream] = []
                self.gdi_starts = 0
                self.wgc_starts = 0
                self.fail_after_frames = 1  # WGC opens briefly (1 frame) then stalls!

            def start_stream(self, _handle: int):
                self.wgc_starts += 1
                s = _FlakyWgcStream(self.fail_after_frames)
                self.wgc_streams.append(s)
                return s

            def start_fallback_stream(self, _handle: int, *, reason: str = ""):
                self.gdi_starts += 1
                return _HealthyGdiStream()

        backend = _FlakyBackend()
        # WGC stays Primary #1 on ALL builds (including Win11 Build 26300); only genuine
        # repeated WGC failures escalate 5s -> 30s -> 120s -> sticky GDI PrintWindow!
        provider = WindowsWindowCaptureProvider(backend=backend, window_handle=1001, windows_build=26300)
        provider._monotonic = lambda: now_box[0]

        # Strike 1: WGC succeeds for 1 frame, then stalls -> fallback for 5.0s
        provider.capture()
        now_box[0] += 2.5
        provider.capture()
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 1)
        self.assertTrue(provider.capture_diagnostics["gdi_fallback_active"])
        self.assertFalse(provider.capture_diagnostics["gdi_sticky_fallback"])
        self.assertTrue(backend.wgc_streams[-1].closed, "Timed-out WGC stream must be disposed immediately")

        # Healthy GDI frames during 5s cooldown must NEVER reset strikes
        now_box[0] += 3.0
        provider.capture()
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 1)
        self.assertEqual(backend.wgc_starts, 1)

        # Strike 2: after 5s cooldown expires, WGC opens briefly (1 frame) then stalls -> MUST escalate to strike=2 (30s)!
        now_box[0] += 3.0  # > 5s
        provider.capture()  # 1 brief WGC frame — MUST NOT reset strikes to 0!
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 1)
        now_box[0] += 2.5
        provider.capture()  # WGC stalls again -> strike=2 (30s cooldown)
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 2)
        self.assertTrue(provider.capture_diagnostics["gdi_fallback_active"])
        self.assertEqual(backend.wgc_starts, 2)

        # At +20s (< 30s): still safely on GDI, zero WGC retry!
        now_box[0] += 20.0
        provider.capture()
        self.assertEqual(backend.wgc_starts, 2)

        # Strike 3: after 30s cooldown expires -> brief WGC open -> stall -> strike=3 (120s cooldown)
        now_box[0] += 15.0  # total 35s > 30s
        provider.capture()  # 1 brief WGC frame
        now_box[0] += 2.5
        provider.capture()  # stalls -> strike=3 (120s)
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 3)
        self.assertFalse(provider.capture_diagnostics["gdi_sticky_fallback"])

        # At +90s (< 120s): still safely on GDI!
        now_box[0] += 90.0
        provider.capture()
        self.assertEqual(backend.wgc_starts, 3)

        # Strike 4: after 120s cooldown -> brief WGC open -> stall -> STICKY GDI PrintWindow!
        now_box[0] += 35.0  # total 125s > 120s
        provider.capture()  # 1 brief WGC frame
        now_box[0] += 2.5
        provider.capture()  # stalls -> promoted to sticky GDI!
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 4)
        self.assertTrue(provider.capture_diagnostics["gdi_fallback_active"])
        self.assertTrue(provider.capture_diagnostics["gdi_sticky_fallback"])
        self.assertEqual(backend.wgc_starts, 4)

        # Even hours later AND after notify_target_refocus, sticky healthy GDI stays active (0 WGC restarts!)
        now_box[0] += 3600.0
        self.assertFalse(provider.notify_target_refocus(reason="alt_tab_return"))
        provider.capture()
        self.assertEqual(backend.wgc_starts, 4)
        self.assertTrue(provider.capture_diagnostics["gdi_sticky_fallback"])

        # New game window HWND resets sticky fallback & strikes cleanly to 0
        provider.window_handle = 2002
        now_box[0] += 1.0
        provider.capture()
        self.assertEqual(backend.wgc_starts, 5)
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 0)
        self.assertFalse(provider.capture_diagnostics["gdi_sticky_fallback"])

    def test_win11_26300_wgc_primary_reuses_static_frames_and_self_heals_before_fallback(self) -> None:
        _reset_capture_warning_rate_limits()

        def _make_wgc_stream(*, valid_frames: int = 1375, with_last_frame: bool = True) -> _GraphicsCaptureStream:
            s = _GraphicsCaptureStream.__new__(_GraphicsCaptureStream)
            s.window_handle = 26300
            s._win_build = 26300
            s.capture_tier = "wgc_win11_24h2"
            s._closed_by_user = False
            s._paused = False
            s._reconfiguring = False
            s._error = None
            s._frames = deque()
            s._condition = threading.Condition()
            s._lifecycle_lock = threading.Lock()
            s._closed = threading.Event()
            s._ready = threading.Event()
            s._control = SimpleNamespace(stop=lambda: None, wait=lambda: None, is_finished=lambda: False)
            s._capture = SimpleNamespace(close=lambda: None)
            s._wgc_valid_frames = valid_frames
            s.frames_copied = valid_frames
            s._desired_interval_ms = 100
            s._current_interval_ms = 100
            s.reconfigure_count = 0
            s._last_rows = 0
            s._has_pending_reward = False
            s._consecutive_quiet_reuses = 0
            s._wgc_recreate_attempts = 0
            s._prefer_no_interval_tier = False
            s._last_delivered_item = (
                (64, 64, b"\x40\x60\x80\xff" * (64 * 64), datetime.now(timezone.utc), time.monotonic(), 0, 0.0, None, None)
                if with_last_frame
                else None
            )
            s._backend = SimpleNamespace(
                foreground_only=True,
                user32=SimpleNamespace(IsWindow=lambda _h: 1, IsWindowVisible=lambda _h: 1),
                _is_iconic=lambda _h: False,
                is_foreground_or_owned=lambda _h: True,
            )
            return s

        # Case A (Static scene / no repaint on Win11 26300 after 1,375 frames):
        # Must reuse last valid frame WITHOUT tearing down WGC, WITHOUT fallback, and WITHOUT WARNING!
        s_static = _make_wgc_stream(valid_frames=1375, with_last_frame=True)
        for expected_reuse in range(1, s_static.MAX_QUIET_STATIC_REUSES + 1):
            frames = s_static.drain_frames(timeout=0.02)
            self.assertEqual(len(frames), 1)
            self.assertEqual(frames[0][:2], (64, 64))
            self.assertEqual(s_static._consecutive_quiet_reuses, expected_reuse)
            self.assertEqual(s_static._wgc_recreate_attempts, 0, "Static quiet gap must NOT tear down WGC!")

        # Case C (Real WGC stream closed / sustained wedge on Win11 26300):
        # Must dispose & cleanly recreate native WGC WITHOUT minimum_update_interval (keeping WGC Primary #1!)
        s_heal = _make_wgc_stream(valid_frames=1375, with_last_frame=True)
        s_heal._on_closed()
        self.assertIsInstance(s_heal._error, WgcFallbackRequired)

        recreated_intervals: list[int | None] = []

        def _fake_start_locked(interval_ms: int | None) -> None:
            recreated_intervals.append(interval_ms)
            s_heal.capture_tier = "wgc_win11_21h2"
            s_heal._control = SimpleNamespace(stop=lambda: None, wait=lambda: None, is_finished=lambda: False)
            # Deliver fresh WGC frame on recreated session!
            item = (64, 64, b"\x50\x70\x90\xff" * (64 * 64), datetime.now(timezone.utc), time.monotonic(), 0, 0.0, None, None)
            with s_heal._condition:
                s_heal._frames.append(item)
                s_heal._last_delivered_item = item
                s_heal._condition.notify_all()

        s_heal._start_capture_locked = _fake_start_locked
        healed_frames = s_heal.drain_frames(timeout=0.1)
        self.assertEqual(len(healed_frames), 1)
        self.assertEqual(recreated_intervals, [None], "Self-healed Win11 26300 WGC must drop minimum_update_interval!")
        self.assertEqual(s_heal.capture_tier, "wgc_win11_21h2", "Stays on native WGC Primary #1!")
        self.assertEqual(s_heal._wgc_recreate_attempts, 1)

        # If recreation ALSO fails (genuinely broken WGC/driver), THEN raise WgcFallbackRequired for safety net
        s_broken = _make_wgc_stream(valid_frames=1375, with_last_frame=True)
        s_broken._on_closed()
        s_broken._start_capture_locked = mock.MagicMock(side_effect=WindowCaptureError("WGC init failed"))
        with self.assertRaises(WgcFallbackRequired):
            s_broken.drain_frames(timeout=0.05)

    def test_wgc_minimized_or_unfocused_does_not_trigger_fallback_and_mid_session_stall_does(self) -> None:
        _reset_capture_warning_rate_limits()

        def _make_stream(*, iconic: bool = False, fg: bool = True, valid_frames: int = 1375) -> _GraphicsCaptureStream:
            s = _GraphicsCaptureStream.__new__(_GraphicsCaptureStream)
            s.window_handle = 777
            s._win_build = 26300
            s.capture_tier = "wgc_win11_24h2"
            s._closed_by_user = False
            s._paused = False
            s._reconfiguring = False
            s._error = None
            s._frames = deque()
            s._condition = threading.Condition()
            s._lifecycle_lock = threading.Lock()
            s._closed = threading.Event()
            s._ready = threading.Event()
            s._control = None
            s._capture = None
            s._wgc_valid_frames = valid_frames
            s.frames_copied = valid_frames
            s._desired_interval_ms = None
            s._current_interval_ms = None
            s._last_delivered_item = None
            s._consecutive_quiet_reuses = 0
            s._wgc_recreate_attempts = 1
            s._prefer_no_interval_tier = False
            s._backend = SimpleNamespace(
                foreground_only=True,
                user32=SimpleNamespace(IsWindow=lambda _h: 1, IsWindowVisible=lambda _h: 1),
                _is_iconic=lambda _h: iconic,
                is_foreground_or_owned=lambda _h: fg,
            )
            return s

        # 1. Minimized window -> plain WindowCaptureError (NOT WgcFallbackRequired!) and 0 warnings
        s_min = _make_stream(iconic=True, fg=True)
        with self.assertLogs("fishing_intelligence.live", level="WARNING") as _:
            logging.getLogger("fishing_intelligence.live").warning("sentinel")
            with self.assertRaises(WindowCaptureError) as ctx_min:
                s_min.drain_frames(timeout=0.05)
            self.assertNotIsInstance(ctx_min.exception, WgcFallbackRequired)
            self.assertIn("minimized", str(ctx_min.exception))

        # 2. Unfocused window -> plain WindowCaptureError (NOT WgcFallbackRequired!)
        s_bg = _make_stream(iconic=False, fg=False)
        with self.assertRaises(WindowCaptureError) as ctx_bg:
            s_bg.drain_frames(timeout=0.05)
        self.assertNotIsInstance(ctx_bg.exception, WgcFallbackRequired)
        self.assertIn("not foreground", str(ctx_bg.exception))

        # 3. Foreground active window AFTER 1,375 valid frames stalls -> MUST raise WgcFallbackRequired!
        s_stall = _make_stream(iconic=False, fg=True, valid_frames=1375)
        with self.assertRaises(WgcFallbackRequired):
            s_stall.drain_frames(timeout=0.05)

        # 4. Unexpected _on_closed while foreground & alive -> MUST set WgcFallbackRequired!
        s_closed = _make_stream(iconic=False, fg=True, valid_frames=1375)
        s_closed._on_closed()
        self.assertIsInstance(s_closed._error, WgcFallbackRequired)

        # 5. _stop_capture_locked disposes wedged control safely with bounded join (never deadlocks)
        stopped_flag = [False]
        closed_flag = [False]

        class _WedgedControl:
            def stop(self) -> None:
                stopped_flag[0] = True

            def wait(self) -> None:
                time.sleep(10.0)  # simulate wedged WinRT thread

            def close(self) -> None:
                closed_flag[0] = True

        s_disp = _make_stream(iconic=False, fg=True)
        s_disp._control = _WedgedControl()
        s_disp._capture = SimpleNamespace(close=lambda: None)
        t0 = time.monotonic()
        s_disp._stop_capture_locked()
        elapsed = time.monotonic() - t0
        self.assertTrue(stopped_flag[0])
        self.assertTrue(closed_flag[0])
        self.assertIsNone(s_disp._control)
        self.assertIsNone(s_disp._capture)
        self.assertLess(elapsed, 3.0, "WGC disposal must never deadlock on a wedged WinRT thread")

        # 6. Duplicate warning rate-limiting
        _reset_capture_warning_rate_limits()
        self.assertTrue(_log_capture_warning_rate_limited("CAPTURE_WGC_FAILED", "same msg", cooldown_s=30.0, now=100.0))
        self.assertFalse(_log_capture_warning_rate_limited("CAPTURE_WGC_FAILED", "same msg", cooldown_s=30.0, now=105.0))
        self.assertTrue(_log_capture_warning_rate_limited("CAPTURE_WGC_FAILED", "new state", cooldown_s=30.0, now=106.0))
        self.assertTrue(_log_capture_warning_rate_limited("CAPTURE_WGC_FAILED", "new state", cooldown_s=30.0, now=140.0))


class TestWave9CleanExitAndManagerRegressions(unittest.TestCase):
    """[P1] Clean-exit sentinel before updater handoff, WM_QUERYENDSESSION/WM_ENDSESSION, zero regressions."""

    def test_confirm_install_staged_update_writes_clean_exit_before_helper_launch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            app_root = Path(tmp) / "app"
            data_dir.mkdir(parents=True)
            app_root.mkdir(parents=True)
            mark_process_started(data_dir, component="manager", pid=424242)

            win = PepHudManagerWindow.__new__(PepHudManagerWindow)
            win.data_dir = data_dir
            win.app_root = app_root
            win._closed = False
            win._clean_exit_recorded = False
            win._update_in_progress = True
            win._pending_apply_payload = None
            win._apply_update_fn = None
            win._overlay_proc = None
            win._overlay_running_fn = lambda: False
            win._overlay_job = SimpleNamespace(close=lambda: None)
            win._hotkey_manager = None
            win.tray = None
            win._guard = SimpleNamespace(release=lambda: None)
            win._update_status_var = SimpleNamespace(set=lambda _v: None)
            win._t = lambda k, **_kw: k
            win._close_update_confirm_dialog = lambda: None
            win._close_update_available_dialog = lambda: None
            win._sync_update_status_visibility = lambda: None
            win._has_ready_staged_update = lambda: True
            win.exit_application = mock.MagicMock()

            helper_path = app_root / "apply-pep-hud-update.ps1"
            helper_path.write_text("# noop\n", encoding="utf-8")
            win._staged_update = StagedUpdate(
                version="1.0.5",
                asset_name="PEP-HUD-v1.0.5-win64-portable.zip",
                sha256="0" * 64,
                work_dir=app_root,
                content_root=app_root,
                helper_script=helper_path,
                app_root=app_root,
                relaunch_exe=None,
                log_file=data_dir / "logs" / "updater.log",
            )

            sentinel_at_launch: list[bool] = []

            def _fake_launch(_script, *, log_file=None):
                import json
                raw = json.loads(crash_sentinel_path(data_dir).read_text(encoding="utf-8"))
                sentinel_at_launch.append(bool(raw.get("clean_exit")))
                return None

            with mock.patch("fishing_intelligence.manager_window.launch_update_helper", side_effect=_fake_launch):
                ok = win.confirm_install_staged_update()

            self.assertTrue(ok)
            self.assertEqual(sentinel_at_launch, [True], "clean_exit MUST be persisted BEFORE launching updater helper!")
            # Even if external updater fails and user restarts later -> ZERO false unclean_prior_exit!
            rec = consume_pending_crash_report(data_dir, current_pid=999999, pid_alive_fn=lambda _p: False)
            self.assertIsNone(rec)

    def test_windows_session_end_marks_clean_exit_and_zero_palette_or_pill_regressions(self) -> None:
        self.assertEqual(_WM_QUERYENDSESSION, 0x0011)
        self.assertEqual(_WM_ENDSESSION, 0x0016)
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir(parents=True)
            mark_process_started(data_dir, component="manager", pid=515151)

            win = PepHudManagerWindow.__new__(PepHudManagerWindow)
            win.data_dir = data_dir
            win._clean_exit_recorded = False
            win.handle_windows_session_end()

            self.assertTrue(win._clean_exit_recorded)
            rec = consume_pending_crash_report(data_dir, current_pid=999999, pid_alive_fn=lambda _p: False)
            self.assertIsNone(rec, "OS shutdown/logoff must NEVER trigger false unclean_prior_exit!")

        # Zero occurrences of legacy broken `btn_sec_hover` anywhere in fishing_intelligence/
        pkg_dir = REPO_ROOT / "fishing_intelligence"
        for py_file in pkg_dir.glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            self.assertNotIn("btn_sec_hover", src, f"Legacy btn_sec_hover found in {py_file.name}")

        # Verify CozyGatherPill initializes `_disabled = False` cleanly before super().__init__
        mw_src = (pkg_dir / "manager_window.py").read_text(encoding="utf-8")
        pill_idx = mw_src.index("class CozyGatherPill(")
        pill_init = mw_src[pill_idx : pill_idx + 1200]
        self.assertIn("self._disabled = False", pill_init)
        self.assertLess(pill_init.index("self._disabled = False"), pill_init.index("super().__init__"))


class TestWave9LanguageProbeAndStreamerUidStartup(unittest.TestCase):
    """[P1] 1-shot language probe timing & Streamer Mode startup UID read."""

    def test_language_probe_skips_black_and_tiny_frames_retries_bounded_and_stops_on_lock(self) -> None:
        now = [10.0]
        faults: list[tuple[str, str]] = []

        class _SeqOcr:
            def __init__(self, responses: list[tuple[tuple[str, float], ...]]) -> None:
                self._responses = list(responses)
                self.calls = 0

            def read(self, _frame, _vision):
                idx = min(self.calls, len(self._responses) - 1)
                self.calls += 1
                lines = self._responses[idx]
                txt = " ".join(t for t, _ in lines)
                return OcrResult(
                    texts={"hud_lang": txt} if txt else {},
                    confidence=0.98 if lines else 0.0,
                    field_confidence={"hud_lang": 0.98} if lines else {},
                    lines={"hud_lang": lines},
                )

        def _make_ov(ocr_obj, initial_frame: CaptureFrame, *, gate_active: bool = True):
            ov = DesktopOverlay.__new__(DesktopOverlay)
            ov._clock = lambda: now[0]
            ov._POST_MENU_BANNER_GRACE_SECONDS = 0.0
            ov._menu_closed_pending_grace = False
            ov._post_menu_banner_grace_until = 0.0
            ov._post_menu_grace_logged = False
            ov._non_gameplay_since = None
            ov._uid_absent_non_gameplay_frames = 0
            ov._sample_crossed_scene = False
            ov._gameplay_active = gate_active
            ov._last_tool_kind = "fishing_rod"
            ov._last_logged_gate_state = (gate_active, "test", "fishing_rod")
            ov._discard = False
            ov._focus_cutoff = None
            ov.stamina_profile = None
            ov.uid_adapter = None
            ov.hud_metrics_adapter = None
            ov.current_fish_adapter = None
            ov.catch_panel_recognizer = None
            ov.settings = OverlaySettings(game_language="auto")
            ov.status_settings = ov.settings
            ov._detected_game_language = None
            ov._hud_lang_last_probe_mono = -999.0
            ov._hud_lang_reprobe_needed = True
            ov._hud_lang_probe_attempts = 0
            ov._sampled_hud_lang = None
            ov._gather_queue = BannerStackQueueTracker()
            ov._fauna_queue = BannerStackQueueTracker()
            ov._reset_vision_evidence = lambda: None
            ov._capture_target_valid = lambda _e=None: True
            ov._scene_expired = lambda _f=None: False
            ov._update_gameplay_gate = lambda ev: bool(ev.active)
            ov._is_gameplay = lambda ev: bool(ev.active)
            ov._target_handle = lambda: 999
            ov._emit_silent_fault = lambda code, detail, *, cooldown_s=30.0: (faults.append((code, detail)) or True)
            ov.catch_panel_adapter = SimpleNamespace(ocr=ocr_obj)
            ov.gameplay_gate = SimpleNamespace(
                inspect=lambda _f: GameplaySurfaceEvidence(gate_active, 0.0, 0.0, 3 if gate_active else 0, "test", tool_kind="fishing_rod")
            )
            fake_cap = SimpleNamespace(has_pending_reward=False, last_captured_frames=(initial_frame,))
            ov.observer = SimpleNamespace(
                last_frame=initial_frame,
                _capture=fake_cap,
                observe=lambda: SimpleNamespace(frame_id=ov.observer.last_frame.frame_id, captured_at=ov.observer.last_frame.captured_at),
            )
            return ov, fake_cap

        # 1. Black 1920x1080 loading frame & tiny 320x240 frame MUST NOT burn the 1-shot probe!
        black_1080 = _bgra_frame(1920, 1080, (0, 0, 0), frame_id="black-1080")
        tiny_frame = _bgra_frame(320, 240, (60, 80, 100), frame_id="tiny-320")
        world_1080 = _bgra_frame(1920, 1080, (60, 120, 160), frame_id="world-1080")

        self.assertEqual(detect_game_language_from_hud_frame(black_1080, _SeqOcr([( ("Backpack", 0.99), )])), (None, ()))
        self.assertEqual(detect_game_language_from_hud_frame(tiny_frame, _SeqOcr([( ("Backpack", 0.99), )])), (None, ()))

        ocr = _SeqOcr([(), (), (("Backpack", 0.98),)])
        ov, fake_cap = _make_ov(ocr, black_1080, gate_active=True)
        ov._sample(999)
        self.assertEqual(ocr.calls, 0, "All-black loading frame must run 0 language probe OCR calls")
        self.assertTrue(ov._hud_lang_reprobe_needed)
        self.assertEqual(faults, [])

        ov.observer.last_frame = tiny_frame
        fake_cap.last_captured_frames = (tiny_frame,)
        ov._sample(999)
        self.assertEqual(ocr.calls, 0, "Tiny <640x480 frame must run 0 language probe OCR calls")
        self.assertEqual(faults, [])

        # 2. First real in-world frame misses (title/fade-in) -> retries cleanly without premature LANG_DETECT_FAILED
        ov.observer.last_frame = world_1080
        fake_cap.last_captured_frames = (world_1080,)
        ov._sample(999)
        self.assertEqual(ocr.calls, 2)  # Backpack + top-right fallback on attempt 1
        self.assertEqual(ov._hud_lang_probe_attempts, 1)
        self.assertEqual(faults, [], "First in-world miss must NOT emit premature LANG_DETECT_FAILED warning")

        # 3. Next retry (+4.5s) matches "Backpack" -> locks EN immediately, resets attempts, 0 periodic OCR after!
        now[0] += 4.5
        ov._sample(999)
        self.assertEqual(ov._sampled_hud_lang[0], "en")
        ov._detected_game_language = "en"
        ov._sampled_hud_lang = None
        calls_after_lock = ocr.calls

        for step in (20.0, 60.0, 180.0, 320.0):
            now[0] = step
            ov._sample(999)
        self.assertEqual(ocr.calls, calls_after_lock, "0 periodic OCR calls allowed once language is locked!")

        # 4. Bounded retry budget: 5 consecutive misses -> emits LANG_DETECT_FAILED ONCE and stops completely!
        faults.clear()
        miss_ocr = _SeqOcr([()])
        ov2, _ = _make_ov(miss_ocr, world_1080, gate_active=True)
        now[0] = 10.0
        for _ in range(10):
            ov2._sample(999)
            now[0] += 5.0
        self.assertEqual(ov2._hud_lang_probe_attempts, 5, "Retry budget must be strictly bounded to 5 attempts")
        self.assertEqual(miss_ocr.calls, 10, "5 attempts * (primary + fallback) = 10 max calls, then stops!")
        lang_faults = [f for f in faults if f[0] == "LANG_DETECT_FAILED"]
        self.assertEqual(len(lang_faults), 1)
        self.assertEqual(lang_faults[0][0], "LANG_DETECT_FAILED")

    def test_streamer_mode_startup_uid_uses_printwindow_and_waits_for_valid_non_black_frame(self) -> None:
        black_1080 = _bgra_frame(1920, 1080, (0, 0, 0), frame_id="startup-black")
        tiny_320 = _bgra_frame(320, 240, (40, 60, 80), frame_id="startup-tiny")
        valid_1080 = _bgra_frame(1920, 1080, (50, 90, 130), frame_id="startup-valid")

        class _UidOcr:
            def __init__(self) -> None:
                self.calls = 0

            def read_uid(self, _frame, _rect):
                self.calls += 1
                return OcrResult({"uid": "UID: 100000001"}, 0.99, {"uid": 0.99})

        uid_ocr = _UidOcr()
        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov._stopped = False
        ov._visible = False
        ov._uid_mask_visible = False  # Startup: mask not visible yet, but streamer_mode=True!
        ov._validated_target = None
        ov._executor = None
        ov._pending = None
        ov._pending_bg_uid = None
        ov._active_uid = None
        ov._active_player_name = None
        ov._background_uid_rescan_pending = False
        ov._last_background_uid_probe_mono = -999.0
        ov._health_last_client_size = None
        ov._health_first_frame_at = None
        now = [50.0]
        ov._clock = lambda: now[0]
        ov._history = None
        ov._process_session = None
        ov.settings = OverlaySettings(streamer_mode=True, exclude_from_capture=True)
        ov.status_settings = ov.settings
        ov.uid_adapter = LiveUidAdapter(uid_ocr, confirm_frames=1, unlocked_poll_seconds=0.0)
        ov.target_validator = SimpleNamespace(
            validate=lambda: None,
            discover=lambda: WindowIdentity(0x9001, 8888, "PetitPlanet.exe", "PetitPlanet", alive=True, visible=True),
        )

        frames_seq = [black_1080, tiny_320, valid_1080]
        streamer_safe_flags: list[bool] = []

        def _cap_bg(_hwnd: int, *, streamer_safe: bool = False):
            streamer_safe_flags.append(bool(streamer_safe))
            return frames_seq.pop(0) if frames_seq else valid_1080

        ov.observer = SimpleNamespace(_capture=SimpleNamespace(capture_background_frame=_cap_bg))
        applied: list[str] = []
        ov._apply_detected_uid = lambda obs, _name, *, observed_at=None: (
            applied.append(obs.uid),
            setattr(ov, "_active_uid", obs.uid),
        )

        # Poll 1: black startup frame -> MUST request streamer_safe=True (PrintWindow), skip OCR, keep waiting
        self.assertFalse(ov._maybe_run_background_uid_probe(executor=None))
        self.assertEqual(streamer_safe_flags, [True])
        self.assertEqual(uid_ocr.calls, 0)
        self.assertIsNone(ov._health_last_client_size)

        # Poll 2: tiny 320x240 splash frame -> MUST skip OCR, keep waiting
        now[0] += 2.0
        self.assertFalse(ov._maybe_run_background_uid_probe(executor=None))
        self.assertEqual(streamer_safe_flags, [True, True])
        self.assertEqual(uid_ocr.calls, 0)

        # Poll 3: valid non-black 1920x1080 frame -> locks UID cleanly & populates game_client_size!
        now[0] += 2.0
        self.assertTrue(ov._maybe_run_background_uid_probe(executor=None))
        self.assertEqual(streamer_safe_flags, [True, True, True])
        self.assertEqual(applied, ["100000001"])
        self.assertEqual(ov._health_last_client_size, "1920x1080")


if __name__ == "__main__":
    unittest.main()
