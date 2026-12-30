# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Focused regression tests for OverlayHistory orphan session reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from fishing_intelligence.overlay_history import OverlayHistory


class TestOverlayHistoryOrphanReconciliation(unittest.TestCase):
    def test_infer_session_end_with_existing_duration_uses_timedelta(self) -> None:
        started_at = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
        now = started_at + timedelta(minutes=15)

        with tempfile.TemporaryDirectory() as tmp:
            hist_path = Path(tmp) / "overlay-history.sqlite3"
            with OverlayHistory(hist_path) as hist:
                with hist.connection:
                    hist.connection.execute(
                        "INSERT INTO process_sessions("
                        "session_id, pid, started_at, start_source, monotonic_origin, ended_at, duration_seconds, end_source"
                        ") VALUES (?, ?, ?, ?, ?, NULL, ?, NULL)",
                        ("orphan_dur", 1234, started_at.isoformat(), "test", 0.0, 185.5),
                    )
                ended_at, elapsed = hist._infer_session_end("orphan_dur", started_at, 185.5, now=now)

        self.assertEqual(ended_at, started_at + timedelta(seconds=185.5))
        self.assertAlmostEqual(elapsed, 185.5, places=3)

    def test_reconcile_orphan_sessions_closes_orphan_with_positive_duration_and_preserves_active(self) -> None:
        started_at = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
        active_start = datetime(2026, 12, 26, 11, 0, 0, tzinfo=timezone.utc)
        now = datetime(2026, 12, 26, 11, 5, 0, tzinfo=timezone.utc)

        with tempfile.TemporaryDirectory() as tmp:
            hist_path = Path(tmp) / "overlay-history.sqlite3"
            with OverlayHistory(hist_path) as hist:
                with hist.connection:
                    hist.connection.execute(
                        "INSERT INTO process_sessions("
                        "session_id, pid, started_at, start_source, monotonic_origin, ended_at, duration_seconds, end_source"
                        ") VALUES (?, ?, ?, ?, ?, NULL, ?, NULL)",
                        ("orphan_1", 1001, started_at.isoformat(), "test", 0.0, 240.0),
                    )
                    hist.connection.execute(
                        "INSERT INTO status_sessions("
                        "status_session_id, process_session_id, server_day_key, reset_hour, started_at, ended_at"
                        ") VALUES (?, ?, ?, ?, ?, NULL)",
                        ("st_orphan_1", "orphan_1", "2026-12-26", 5, started_at.isoformat()),
                    )
                    hist.connection.execute(
                        "INSERT INTO process_sessions("
                        "session_id, pid, started_at, start_source, monotonic_origin, ended_at, duration_seconds, end_source"
                        ") VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL)",
                        ("active_1", 2002, active_start.isoformat(), "test", 0.0),
                    )

                reconciled = hist.reconcile_orphan_sessions(active_session_id="active_1", now=now)
                self.assertEqual(reconciled, 1)

                orphan_row = hist.connection.execute(
                    "SELECT ended_at, duration_seconds, end_source FROM process_sessions WHERE session_id=?",
                    ("orphan_1",),
                ).fetchone()
                st_row = hist.connection.execute(
                    "SELECT ended_at FROM status_sessions WHERE status_session_id=?",
                    ("st_orphan_1",),
                ).fetchone()
                active_row = hist.connection.execute(
                    "SELECT ended_at FROM process_sessions WHERE session_id=?",
                    ("active_1",),
                ).fetchone()

        self.assertIsNotNone(orphan_row["ended_at"])
        self.assertEqual(datetime.fromisoformat(orphan_row["ended_at"]), started_at + timedelta(seconds=240.0))
        self.assertAlmostEqual(float(orphan_row["duration_seconds"]), 240.0, places=3)
        self.assertEqual(orphan_row["end_source"], "reconciled_orphan")
        self.assertEqual(st_row["ended_at"], orphan_row["ended_at"])
        self.assertIsNone(active_row["ended_at"])


if __name__ == "__main__":
    unittest.main()
