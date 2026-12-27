# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive 12-scenario verification matrix for all 3 Session Lifecycle Mechanisms (Mục #11)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest import mock

from fishing_intelligence import app_main
from fishing_intelligence.activity import ActivityEvent, ActivityLedger, server_profile_for_region
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.manager_window import PepHudManagerWindow, load_session_summaries
from fishing_intelligence.overlay import DesktopOverlay, FarmTimerController
from fishing_intelligence.overlay_history import OverlayHistory, ProcessSession, utc_text
from fishing_intelligence.process_session import WindowsProcess


def _fish_event(frame_id: str, at: datetime, *, name: str = "Cá Diếc", cid: str = "fish:ca-diec") -> ActivityEvent:
    return ActivityEvent(
        event_type="catch",
        category="fish",
        canonical_id=cid,
        name=name,
        occurred_at=at,
        frame_id=frame_id,
        confidence=0.98,
        ownership=PanelOwnership.LOCAL_PLAYER,
        ownership_evidence="local",
        source="live_ocr",
        catalog_status="verified",
        sell_value=120,
    )


class _FakeProcess:
    def __init__(self, pid: int, started_at: datetime, *, exit_at: datetime | None = None, code: int | None = 0):
        self.pid = pid
        self.started_at = started_at
        self._exit_at = exit_at
        self._exit_code = code
        self.closed = False

    @property
    def identity(self) -> tuple[datetime, str]:
        return self.started_at, f"tok-{self.pid}"

    def exit_time(self, *, wait: bool = False) -> datetime | None:
        return self._exit_at

    def exit_code(self) -> int | None:
        return self._exit_code if self._exit_at is not None else None

    def close(self) -> None:
        self.closed = True


class _FakeValidator:
    def __init__(self, discovered=None):
        self._discovered = discovered

    def discover(self):
        return self._discovered


def _make_hidden_manager(data_dir: Path, **kwargs) -> PepHudManagerWindow:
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
    return app


def _make_bare_overlay(
    history: OverlayHistory,
    session: ProcessSession,
    status_id: str,
    *,
    profile,
    clock_box: list[float],
    process: _FakeProcess | None = None,
) -> DesktopOverlay:
    ov = DesktopOverlay.__new__(DesktopOverlay)
    ov._stopped = False
    ov._history = history
    ov._process = process
    ov._process_session = session
    ov._status_session_id = status_id
    ov._status_session_uid = None
    ov._status_session_started_monotonic = clock_box[0]
    ov._clock = lambda: clock_box[0]
    ov._now_monotonic = lambda: clock_box[0]
    ov.stamina_profile = profile
    ov._ledger = ActivityLedger(
        session.started_at,
        stamina_profile=profile,
        process_session_id=session.session_id,
    )
    ov._ledger.status_session_id = status_id
    ov._ledger.ensure_server_day(session.started_at)
    ov._farm_timer_controller = FarmTimerController()
    ov._farm_timer_last_tick_sec = None
    ov._orders_manager = None
    ov._orders_store = None
    ov._detected_game_language = None
    ov._detected_game_language_source = None
    ov.target_validator = _FakeValidator()
    ov._next_discovery = 9e9
    ov._clear_current_status = lambda: None
    return ov


class SessionLifecycle3MechanismsTests(unittest.TestCase):
    """Covers all 12 verification matrix scenarios from Part B.4 of the forensic audit."""

    def test_01_manual_stop_overlay_finalizes_and_refreshes_manager_history(self) -> None:
        """Scenario #1: Click 'Dừng Overlay' in ManagerWindow while game is running."""
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            hist_path = data_dir / "overlay-history.sqlite3"
            t0 = datetime(2026, 12, 27, 3, 0, 0, tzinfo=timezone.utc)
            profile = server_profile_for_region("asia")
            clock = [100.0]

            with OverlayHistory(hist_path) as hist:
                session, _ = hist.resume_or_attach(
                    4242, t0, observed_at=t0, monotonic=clock[0], process_token="t1", stamina_profile=profile,
                )
                day_key = str(profile.server_day(t0))
                sid = hist.open_status_session(
                    session.session_id,
                    server_day_key=day_key,
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t0,
                )
                ev = _fish_event("f-1", t0 + timedelta(seconds=15))
                self.assertTrue(hist.record(session, ev, status_session_id=sid))
                ov = _make_bare_overlay(hist, session, sid, profile=profile, clock_box=clock)
                ov._ledger.project(ev)
                ov._ledger.stamina_spent = 12
                clock[0] = 285.0  # 185s played
                ov._finalize_active_session_on_stop(manual_stop=True)

                row = hist.sessions()[0]
                self.assertIsNotNone(row["ended_at"])
                self.assertEqual(row["end_source"], "manual_stop")
                self.assertAlmostEqual(row["duration_seconds"], 185.0, delta=0.5)
                st_rows = hist.status_sessions(session.session_id)
                self.assertIsNotNone(st_rows[0]["ended_at"])
                metrics = hist.status_metrics(sid)
                self.assertEqual(metrics.get("status_session_id"), sid)

            app = _make_hidden_manager(
                data_dir,
                game_running_fn=lambda: True,
                overlay_running_fn=lambda: False,
                stop_overlay_fn=lambda: True,
            )
            try:
                app.stop_overlay()
                self.assertEqual(len(app._sessions_cache), 1)
                self.assertNotIn("Đang chạy", app._sessions_cache[0].time_range)
                self.assertEqual(app._sessions_cache[0].duration_text, "00:03:05")
            finally:
                app.root.destroy()

    def test_02_tray_toggle_stop_overlay_finalizes_identically(self) -> None:
        """Scenario #2: Toggle Overlay (Stop) from System Tray finalizes & refreshes History."""
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            hist_path = data_dir / "overlay-history.sqlite3"
            t0 = datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc)
            profile = server_profile_for_region("asia")
            with OverlayHistory(hist_path) as hist:
                session, _ = hist.resume_or_attach(
                    5001, t0, observed_at=t0, monotonic=50.0, process_token="t2", stamina_profile=profile,
                )
                hist.heartbeat(session, 170.0, at=t0 + timedelta(seconds=120))

            running_flag = [True]

            def fake_stop() -> bool:
                running_flag[0] = False
                return True

            app = _make_hidden_manager(
                data_dir,
                game_running_fn=lambda: True,
                overlay_running_fn=lambda: running_flag[0],
                stop_overlay_fn=fake_stop,
            )
            try:
                self.assertTrue(app.toggle_overlay())
                with OverlayHistory(hist_path, read_only=True) as ro:
                    row = ro.sessions()[0]
                    self.assertEqual(row["end_source"], "manual_stop")
                    self.assertIsNotNone(row["ended_at"])
                    self.assertGreaterEqual(row["duration_seconds"], 120.0)
                self.assertEqual(len(app._sessions_cache), 1)
                self.assertNotIn("Đang chạy", app._sessions_cache[0].time_range)
            finally:
                app.root.destroy()

    def test_03_restart_after_manual_stop_opens_brand_new_session_on_same_pid(self) -> None:
        """Scenario #3: Start Overlay again after manual stop on same PID opens fresh session."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            t0 = datetime(2026, 12, 27, 3, 0, 0, tzinfo=timezone.utc)
            t1 = t0 + timedelta(minutes=5)
            profile = server_profile_for_region("asia")

            with OverlayHistory(hist_path) as hist:
                s1, resumed1 = hist.resume_or_attach(
                    7777, t0, observed_at=t0, monotonic=10.0, process_token="same-tok", stamina_profile=profile,
                )
                self.assertFalse(resumed1)
                hist.finish(s1, t1, 310.0, source="manual_stop")

                s2, resumed2 = hist.resume_or_attach(
                    7777, t0, observed_at=t1 + timedelta(seconds=5), monotonic=315.0,
                    process_token="same-tok", stamina_profile=profile,
                )
                self.assertFalse(resumed2)
                self.assertNotEqual(s2.session_id, s1.session_id)
                self.assertTrue(s2.session_id.endswith(":1"))
                self.assertEqual(len(hist.sessions()), 2)
                rows = {r["session_id"]: r for r in hist.sessions()}
                self.assertEqual(rows[s1.session_id]["end_source"], "manual_stop")
                self.assertIsNone(rows[s2.session_id]["ended_at"])

    def test_04_normal_game_exit_code_0_finalizes_and_next_launch_is_fresh(self) -> None:
        """Scenario #4: Closing PetitPlanet.exe normally (exit_code == 0) finalizes as win32_process_exit."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            t0 = datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc)
            t_exit = t0 + timedelta(minutes=10)
            profile = server_profile_for_region("asia")
            clock = [100.0]

            with OverlayHistory(hist_path) as hist:
                s1, _ = hist.resume_or_attach(
                    8100, t0, observed_at=t0, monotonic=clock[0], process_token="p1", stamina_profile=profile,
                )
                sid = hist.open_status_session(
                    s1.session_id,
                    server_day_key=str(profile.server_day(t0)),
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t0,
                )
                proc = _FakeProcess(8100, t0, exit_at=t_exit, code=0)
                ov = _make_bare_overlay(hist, s1, sid, profile=profile, clock_box=clock, process=proc)
                ov._farm_timer_controller.toggle("fish", now_wall=t0, now_monotonic=100.0)
                clock[0] = 700.0
                ov._sync_process()

                row1 = hist.sessions()[0]
                self.assertEqual(row1["end_source"], "win32_process_exit")
                self.assertIsNotNone(row1["ended_at"])
                self.assertEqual(len(hist.farm_timer_runs(s1.session_id)), 1)

                # Next launch (new PID, same day) must start a brand-new session
                t_next = t_exit + timedelta(minutes=2)
                s2, resumed2 = hist.resume_or_attach(
                    8200, t_next, observed_at=t_next, monotonic=820.0, process_token="p2", stamina_profile=profile,
                )
                self.assertFalse(resumed2)
                self.assertNotEqual(s2.session_id, s1.session_id)

    def test_05_overlay_hardkill_same_game_pid_resumes_with_zero_double_count(self) -> None:
        """Scenario #5: Hard-kill Overlay while game stays open -> restart resumes exact session."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            t0 = datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc)
            profile = server_profile_for_region("asia")

            with OverlayHistory(hist_path) as hist:
                s1, _ = hist.resume_or_attach(
                    9001, t0, observed_at=t0, monotonic=10.0, process_token="g9001", stamina_profile=profile,
                )
                sid1 = hist.open_status_session(
                    s1.session_id,
                    server_day_key=str(profile.server_day(t0)),
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t0,
                )
                ev = _fish_event("f-keep-1", t0 + timedelta(seconds=30))
                self.assertTrue(hist.record(s1, ev, status_session_id=sid1))
                hist.heartbeat(s1, 90.0, at=t0 + timedelta(seconds=80))

            # Overlay hard-killed (no finish called), then reopened while same game PID runs
            with OverlayHistory(hist_path) as hist:
                s2, resumed = hist.resume_or_attach(
                    9001, t0, observed_at=t0 + timedelta(seconds=100), monotonic=110.0,
                    process_token="g9001", stamina_profile=profile,
                )
                self.assertTrue(resumed)
                self.assertEqual(s2.session_id, s1.session_id)
                # Elapsed time must be 100s (110 - 10), NEVER double-counted as 180s!
                self.assertAlmostEqual(s2.elapsed(110.0), 100.0, delta=0.5)
                sid2 = hist.open_status_session(
                    s2.session_id,
                    server_day_key=str(profile.server_day(t0)),
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t0 + timedelta(seconds=100),
                )
                self.assertEqual(sid2, sid1)
                # Duplicate frame must NOT double-count
                self.assertFalse(hist.record(s2, ev, status_session_id=sid2))
                self.assertEqual(len(hist.committed_events(s2.session_id, status_session_id=sid2)), 1)

    def test_06_manager_and_overlay_hardkill_reopen_manager_before_game_preserves_and_resumes(self) -> None:
        """Scenario #6: Hard-kill Manager+Overlay -> reopen Manager first (Preserved badge) -> reopen game resumes."""
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            hist_path = data_dir / "overlay-history.sqlite3"
            now_utc = datetime.now(timezone.utc)
            t0 = now_utc - timedelta(minutes=15)
            profile = server_profile_for_region("asia")
            day_key = str(profile.server_day(now_utc))

            with OverlayHistory(hist_path) as hist:
                s1, _ = hist.resume_or_attach(
                    3001, t0, observed_at=t0, monotonic=10.0, process_token="oldpid", stamina_profile=profile,
                )
                sid1 = hist.open_status_session(
                    s1.session_id,
                    server_day_key=day_key,
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t0,
                )
                self.assertTrue(hist.record(s1, _fish_event("f-crash-1", t0 + timedelta(minutes=2)), status_session_id=sid1))
                # 5 minutes played before hard-kill (10 minutes offline downtime follows)
                hist.heartbeat(s1, 310.0, at=t0 + timedelta(minutes=5))

            # Reopen ManagerWindow BEFORE game is running
            app = _make_hidden_manager(
                data_dir,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.refresh_history()
                # Manager MUST NOT close same-day preserved session!
                with OverlayHistory(hist_path, read_only=True) as ro:
                    row = ro.sessions()[0]
                    self.assertIsNone(row["ended_at"])
                    self.assertIsNone(row["end_source"])
                # UI shows Preserved badge instead of Ongoing
                self.assertEqual(len(app._sessions_cache), 1)
                self.assertIn("Bảo lưu", app._sessions_cache[0].time_range)
                self.assertEqual(app._sessions_cache[0].duration_text, "00:05:00")
            finally:
                app.root.destroy()

            # Now user reopens game (NEW PID 3099) on the same server day -> resumes exact session!
            with OverlayHistory(hist_path) as hist:
                s2, resumed = hist.resume_or_attach(
                    3099, now_utc, observed_at=now_utc, monotonic=50.0,
                    process_token="newpid", stamina_profile=profile,
                )
                self.assertTrue(resumed)
                self.assertEqual(s2.session_id, s1.session_id)
                self.assertEqual(s2.pid, 3099)
                # Play 60 more seconds -> total playtime is 360s (NOT 15+ minutes with crash downtime!)
                self.assertAlmostEqual(s2.elapsed(110.0), 360.0, delta=0.5)
                sid2 = hist.open_status_session(
                    s2.session_id,
                    server_day_key=day_key,
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=now_utc,
                )
                self.assertEqual(sid2, sid1)
                self.assertTrue(hist.record(s2, _fish_event("f-after-resume", now_utc + timedelta(seconds=10)), status_session_id=sid2))
                self.assertEqual(len(hist.committed_events(s2.session_id, status_session_id=sid2)), 2)

    def test_07_game_crash_nonzero_exit_code_preserves_and_resumes_on_relaunch(self) -> None:
        """Scenario #7: Game crashes (exit_code != 0) -> preserved open; relaunching game resumes."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            t0 = datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc)
            t_crash = t0 + timedelta(minutes=4)
            profile = server_profile_for_region("asia")
            clock = [100.0]

            with OverlayHistory(hist_path) as hist:
                s1, _ = hist.resume_or_attach(
                    6001, t0, observed_at=t0, monotonic=clock[0], process_token="c1", stamina_profile=profile,
                )
                sid = hist.open_status_session(
                    s1.session_id,
                    server_day_key=str(profile.server_day(t0)),
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t0,
                )
                proc = _FakeProcess(6001, t0, exit_at=t_crash, code=0xC0000005)
                ov = _make_bare_overlay(hist, s1, sid, profile=profile, clock_box=clock, process=proc)
                clock[0] = 340.0  # 240s played before crash
                ov._sync_process()

                row = hist.sessions()[0]
                self.assertIsNone(row["ended_at"])
                self.assertIsNone(row["end_source"])
                self.assertAlmostEqual(row["accumulated_seconds"], 240.0, delta=0.5)

                # Game relaunches 10 minutes later (new PID 6002, same day)
                t_relaunch = t_crash + timedelta(minutes=10)
                s2, resumed = hist.resume_or_attach(
                    6002, t_relaunch, observed_at=t_relaunch, monotonic=1000.0,
                    process_token="c2", stamina_profile=profile,
                )
                self.assertTrue(resumed)
                self.assertEqual(s2.session_id, s1.session_id)
                self.assertAlmostEqual(s2.elapsed(1060.0), 300.0, delta=0.5)

    def test_08_crash_previous_day_reopen_after_0600_auto_closes_expired_previous_day(self) -> None:
        """Scenario #8: Crash at 23:00 Day 1; reopen at 07:00 Day 2 -> auto-closes Day 1 & opens fresh Day 2."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            profile = server_profile_for_region("asia")  # UTC+8, reset 06:00 -> 22:00 UTC
            # Day 1 23:00 Asia (15:00 UTC on Dec 26)
            t_day1 = datetime(2026, 12, 26, 15, 0, 0, tzinfo=timezone.utc)
            # Day 2 07:00 Asia (23:00 UTC on Dec 26, past 22:00 UTC = 06:00 Asia reset)
            t_day2 = datetime(2026, 12, 26, 23, 0, 0, tzinfo=timezone.utc)

            with OverlayHistory(hist_path) as hist:
                s1, _ = hist.resume_or_attach(
                    1111, t_day1, observed_at=t_day1, monotonic=10.0, process_token="d1", stamina_profile=profile,
                )
                hist.open_status_session(
                    s1.session_id,
                    server_day_key=str(profile.server_day(t_day1)),
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t_day1,
                )
                hist.heartbeat(s1, 610.0, at=t_day1 + timedelta(minutes=10))

                s2, resumed = hist.resume_or_attach(
                    2222, t_day2, observed_at=t_day2, monotonic=50.0, process_token="d2", stamina_profile=profile,
                )
                self.assertFalse(resumed)
                self.assertNotEqual(s2.session_id, s1.session_id)
                rows = {r["session_id"]: r for r in hist.sessions()}
                self.assertEqual(rows[s1.session_id]["end_source"], "expired_previous_day")
                self.assertIsNotNone(rows[s1.session_id]["ended_at"])
                reset_utc = datetime(2026, 12, 26, 22, 0, 0, tzinfo=timezone.utc)
                self.assertLessEqual(datetime.fromisoformat(rows[s1.session_id]["ended_at"]), reset_utc)
                self.assertIsNone(rows[s2.session_id]["ended_at"])

    def test_09_live_0600_server_reset_flushes_metrics_and_farm_timer_cleanly(self) -> None:
        """Scenario #9: Continuous play across 06:00 server reset splits cleanly with zero data loss."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            profile = server_profile_for_region("asia")
            # 05:55 Asia = 21:55 UTC
            t_before = datetime(2026, 12, 26, 21, 55, 0, tzinfo=timezone.utc)
            # 06:01 Asia = 22:01 UTC (1 minute after reset boundary 22:00 UTC)
            t_after = datetime(2026, 12, 26, 22, 1, 0, tzinfo=timezone.utc)
            reset_boundary = datetime(2026, 12, 26, 22, 0, 0, tzinfo=timezone.utc)
            clock = [100.0]

            with OverlayHistory(hist_path) as hist:
                session, _ = hist.resume_or_attach(
                    4444, t_before, observed_at=t_before, monotonic=clock[0], process_token="r1", stamina_profile=profile,
                )
                sid1 = hist.open_status_session(
                    session.session_id,
                    server_day_key=str(profile.server_day(t_before)),
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t_before,
                )
                ov = _make_bare_overlay(hist, session, sid1, profile=profile, clock_box=clock)
                ev1 = _fish_event("f-day1", t_before + timedelta(minutes=2))
                self.assertTrue(hist.record(session, ev1, status_session_id=sid1))
                ov._ledger.project(ev1)
                ov._ledger.stamina_spent = 30
                ov._farm_timer_controller.toggle("fish", now_wall=t_before + timedelta(minutes=1), now_monotonic=160.0)
                ov._farm_timer_controller.record_event(ev1)

                clock[0] = 460.0  # 6 minutes after t_before -> 1 min after 06:00
                rolled = ov._roll_status_session(t_after)
                self.assertTrue(rolled)

                # Old day metrics flushed BEFORE close
                old_metrics = hist.status_metrics(sid1)
                self.assertEqual(old_metrics.get("status_session_id"), sid1)
                # Farm timer finalized right at 06:00:00 rollover boundary
                runs = hist.farm_timer_runs(session.session_id)
                self.assertEqual(len(runs), 1)
                self.assertEqual(datetime.fromisoformat(runs[0]["ended_at"]), reset_boundary)
                # Status session origin anchored accurately to 06:00:00 (60s elapsed at 06:01)
                self.assertAlmostEqual(clock[0] - ov._status_session_started_monotonic, 60.0, delta=0.5)
                # Record Day 2 event and verify History splits cleanly into 2 per-day sessions
                ev2 = _fish_event("f-day2", t_after + timedelta(seconds=10))
                self.assertTrue(hist.record(session, ev2, status_session_id=ov._status_session_id))

            summaries, _dates = load_session_summaries(hist_path, locale="en")
            self.assertEqual(len(summaries), 2)
            self.assertEqual(summaries[0].fauna_counts["fish"], 1)
            self.assertEqual(summaries[1].fauna_counts["fish"], 1)

    def test_10_overlay_hang_force_kill_fallback_still_saves_manual_stop(self) -> None:
        """Scenario #10: Overlay hangs on Stop -> ManagerWindow fallback finalizes manual_stop."""
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            hist_path = data_dir / "overlay-history.sqlite3"
            t0 = datetime(2026, 12, 27, 5, 0, 0, tzinfo=timezone.utc)
            profile = server_profile_for_region("asia")

            with OverlayHistory(hist_path) as hist:
                s1, _ = hist.resume_or_attach(
                    5555, t0, observed_at=t0, monotonic=10.0, process_token="hang", stamina_profile=profile,
                )
                hist.open_status_session(
                    s1.session_id,
                    server_day_key=str(profile.server_day(t0)),
                    server_region=profile.region,
                    server_timezone=profile.timezone_name,
                    reset_hour=profile.reset_hour,
                    started_at=t0,
                )
                hist.heartbeat(s1, 130.0, at=t0 + timedelta(seconds=120))

            # Simulate overlay process that never responded to IPC stop (force-killed without flushing)
            app = _make_hidden_manager(
                data_dir,
                game_running_fn=lambda: True,
                overlay_running_fn=lambda: False,
                stop_overlay_fn=lambda: False,
            )
            try:
                app.stop_overlay()
                with OverlayHistory(hist_path, read_only=True) as ro:
                    row = ro.sessions()[0]
                    self.assertEqual(row["end_source"], "manual_stop")
                    self.assertIsNotNone(row["ended_at"])
                    self.assertGreaterEqual(row["duration_seconds"], 120.0)
                    st = ro.status_sessions(s1.session_id)[0]
                    self.assertIsNotNone(st["ended_at"])
            finally:
                app.root.destroy()

    def test_11_multi_uid_isolation_prevents_cross_uid_session_resume(self) -> None:
        """Scenario #11: UID A's preserved session resumes ONLY for UID A; UID B NEVER inherits it."""
        with tempfile.TemporaryDirectory() as td:
            hist_path = Path(td) / "history.sqlite3"
            t0 = datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc)
            profile = server_profile_for_region("asia")

            with OverlayHistory(hist_path) as hist:
                s_a, _ = hist.resume_or_attach(
                    7001, t0, observed_at=t0, monotonic=10.0, process_token="uid-a",
                    uid="10000001", stamina_profile=profile,
                )
                hist.heartbeat(s_a, 110.0, at=t0 + timedelta(seconds=100))

                # UID B attaches on same server day -> MUST get a fresh session, NEVER UID A's!
                s_b, resumed_b = hist.resume_or_attach(
                    7002, t0 + timedelta(minutes=5), observed_at=t0 + timedelta(minutes=5),
                    monotonic=310.0, process_token="uid-b", uid="10000002", stamina_profile=profile,
                )
                self.assertFalse(resumed_b)
                self.assertNotEqual(s_b.session_id, s_a.session_id)

                # UID A reconnects later on same day -> MUST resume UID A's exact preserved session!
                s_a2, resumed_a2 = hist.resume_or_attach(
                    7003, t0 + timedelta(minutes=10), observed_at=t0 + timedelta(minutes=10),
                    monotonic=610.0, process_token="uid-a2", uid="10000001", stamina_profile=profile,
                )
                self.assertTrue(resumed_a2)
                self.assertEqual(s_a2.session_id, s_a.session_id)

    def test_12_frozen_exe_exit_watcher_uses_flag_not_dash_m(self) -> None:
        """Scenario #12: Frozen PEP-HUD.exe spawns --exit-watcher (never -m) and app_main routes it."""
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            sys, "executable", r"C:\Apps\PEP-HUD\PEP-HUD.exe"
        ):
            cmd = WindowsProcess.build_exit_watch_command("data/overlay-history.sqlite3", "sess-1", 1234)
        self.assertEqual(cmd[0], r"C:\Apps\PEP-HUD\PEP-HUD.exe")
        self.assertEqual(cmd[1], "--exit-watcher")
        self.assertNotIn("-m", cmd)
        self.assertEqual(cmd[-2:], ["sess-1", "1234"])
        # app_main routes --exit-watcher --help cleanly with exit code 0
        self.assertEqual(app_main.main(["--exit-watcher", "--help"]), 0)


if __name__ == "__main__":
    unittest.main()
