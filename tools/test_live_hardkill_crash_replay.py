# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Isolated real hard-kill (TerminateProcess / SIGKILL) crash-replay verification.

Spawns real child Python processes writing into an isolated temporary ``data/``
directory (never touching the repository's live ``data/`` or running PEP HUD
processes), hard-kills the writer mid-run via ``Popen.kill()``, and verifies in
a fresh second process that SQLite integrity, orphan session reconciliation,
accepted_events, FIFO overlay_render_outbox replay, OrderManager idempotency,
ActivityLedger reconciliation, and JSON ``.bak`` recovery all succeed with zero
data loss and zero double-counting.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]


_WRITER_CHILD_CODE = textwrap.dedent(
    """
    from datetime import datetime, timedelta, timezone
    import json
    import os
    from pathlib import Path
    import sys
    import time

    sys.path.insert(0, sys.argv[1])
    tmp_dir = Path(sys.argv[2])

    from fishing_intelligence.activity import ActivityEvent
    from fishing_intelligence.catch_panel import PanelOwnership
    from fishing_intelligence.orders import OrderManager, OrderStore
    from fishing_intelligence.overlay_history import OverlayHistory
    from fishing_intelligence.overlay_settings import StatusBarSettingsStore, StatusSettings

    base_now = datetime(2026, 12, 27, 0, 50, 0, tzinfo=timezone.utc)
    hist_path = tmp_dir / "overlay-history.sqlite3"
    orders_path = tmp_dir / "orders.json"
    settings_path = tmp_dir / "status-bar-settings.json"
    ready_path = tmp_dir / "ready.json"

    settings_store = StatusBarSettingsStore(settings_path)
    settings_store.save(StatusSettings(x=120, y=640, width=780, height=72, opacity=0.92, language="vi"))
    settings_store.save(StatusSettings(x=140, y=660, width=820, height=74, opacity=0.88, language="vi"))

    order_mgr = OrderManager(OrderStore(orders_path))
    order_mgr.create_order_batch({"fish": 50, "insect": 20}, order_count=1, start_immediately=True)

    history = OverlayHistory(hist_path)
    sess = history.attach(
        os.getpid(),
        base_now,
        observed_at=base_now,
        monotonic=100.0,
        process_token="hardkill-child-session",
    )

    # Commit 12 baseline events (8 fish + 4 wood) BEFORE signaling ready.
    fish_committed = 0
    wood_committed = 0
    for i in range(12):
        is_fish = (i < 8)
        ev = ActivityEvent(
            event_type="catch" if is_fish else "gather",
            category="fish" if is_fish else "wood",
            canonical_id=f"fish:demo-{i}" if is_fish else "wood:manh-go-vo",
            name=f"Cá Demo {i}" if is_fish else "Mảnh Gỗ Vỡ",
            occurred_at=base_now + timedelta(seconds=i + 1),
            frame_id=f"hk-base-{i}|activity_banner_row_1",
            confidence=0.96,
            ownership=PanelOwnership.LOCAL_PLAYER,
            ownership_evidence="single-line local ribbon",
            source="Banner · OCR tên vật phẩm",
            banner_id=f"queue:{i + 1}:{'fish' if is_fish else 'wood'}:{i}",
        )
        assert history.record(sess, ev), f"failed to commit baseline event {i}"
        if is_fish:
            res = order_mgr.ingest_event(ev)
            assert res.applied, f"failed to ingest baseline fish {i}: {res}"
            fish_committed += 1
        else:
            wood_committed += 1

    # Ack first 4 outbox entries; leave 8 strictly pending prior to hard-kill.
    pending = history.pending_render_events(sess.session_id)
    assert len(pending) == 12, f"expected 12 pending outbox rows, got {len(pending)}"
    acked = history.ack_render_events(pending[:4], session_id=sess.session_id, render_mode="banner")
    assert acked == 4

    ready_path.write_text(
        json.dumps({
            "session_id": sess.session_id,
            "child_pid": os.getpid(),
            "baseline_events": 12,
            "baseline_fish": fish_committed,
            "baseline_wood": wood_committed,
            "baseline_acked": 4,
            "baseline_pending": 8,
        }),
        encoding="utf-8",
    )

    # Keep actively writing events & settings until TerminateProcess / SIGKILL hits!
    seq = 12
    while True:
        ev = ActivityEvent(
            event_type="catch" if (seq % 2 == 0) else "gather",
            category="fish" if (seq % 2 == 0) else "wood",
            canonical_id=f"fish:live-{seq}" if (seq % 2 == 0) else "wood:manh-go-vo",
            name=f"Cá Live {seq}" if (seq % 2 == 0) else "Mảnh Gỗ Vỡ",
            occurred_at=base_now + timedelta(seconds=seq + 1),
            frame_id=f"hk-live-{seq}|activity_banner_row_1",
            confidence=0.95,
            ownership=PanelOwnership.LOCAL_PLAYER,
            ownership_evidence="single-line local ribbon",
            source="Banner · OCR tên vật phẩm",
            banner_id=f"queue:{seq + 1}:live:{seq}",
        )
        history.record(sess, ev)
        if seq % 2 == 0:
            order_mgr.ingest_event(ev)
        if seq % 3 == 0:
            settings_store.save(
                StatusSettings(x=140 + (seq % 10), y=660, width=820, height=74, opacity=0.88, language="vi")
            )
        seq += 1
        time.sleep(0.015)
    """
).strip()


_RECOVERY_CHILD_CODE = textwrap.dedent(
    """
    from datetime import datetime, timezone
    import json
    from pathlib import Path
    import sys

    sys.path.insert(0, sys.argv[1])
    tmp_dir = Path(sys.argv[2])
    ready = json.loads((tmp_dir / "ready.json").read_text(encoding="utf-8"))

    from fishing_intelligence.activity import ActivityLedger
    from fishing_intelligence.orders import OrderManager, OrderStore
    from fishing_intelligence.overlay_history import OverlayHistory
    from fishing_intelligence.overlay_settings import StatusBarSettingsStore

    hist_path = tmp_dir / "overlay-history.sqlite3"
    orders_path = tmp_dir / "orders.json"
    settings_path = tmp_dir / "status-bar-settings.json"
    sid = ready["session_id"]

    with OverlayHistory(hist_path) as history:
        # 1) SQLite integrity_check MUST be 'ok'
        integrity = history.connection.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok", f"PRAGMA integrity_check failed: {integrity!r}"

        # 2) Orphan session reconciliation closes crashed child session cleanly (0 NameError/exceptions)
        reconciled = history.reconcile_orphan_sessions(
            now=datetime(2026, 12, 27, 0, 55, 0, tzinfo=timezone.utc),
        )
        assert reconciled >= 1, f"expected >= 1 reconciled orphan session, got {reconciled}"
        sess_row = history.connection.execute(
            "SELECT ended_at, duration_seconds, end_source FROM process_sessions WHERE session_id=?",
            (sid,),
        ).fetchone()
        assert sess_row is not None and sess_row["ended_at"] is not None, f"orphan not closed: {dict(sess_row or {})}"
        assert float(sess_row["duration_seconds"] or 0.0) >= 0.0

        # 3) 100% of baseline accepted_events survived with zero duplicates
        committed = history.committed_events(sid)
        assert len(committed) >= ready["baseline_events"], (len(committed), ready["baseline_events"])
        committed_events = [row.event for row in committed]
        frame_ids = [ev.frame_id for ev in committed_events]
        assert len(frame_ids) == len(set(frame_ids)), "duplicate frame_ids detected in accepted_events"
        db_counts = history.connection.execute(
            "SELECT COUNT(*), COUNT(DISTINCT event_id), COUNT(DISTINCT frame_id) "
            "FROM accepted_events WHERE session_id=?",
            (sid,),
        ).fetchone()
        assert db_counts[0] == db_counts[1] == db_counts[2] == len(committed)

        # 4) Pending overlay_render_outbox rows replay cleanly in strictly increasing seq order
        pending = history.pending_render_events(sid)
        assert len(pending) >= ready["baseline_pending"], (len(pending), ready["baseline_pending"])
        seqs = [entry.seq for entry in pending]
        assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)), f"outbox seq not strictly ordered: {seqs}"
        drained = history.ack_render_events(pending, session_id=sid, render_mode="banner")
        assert drained == len(pending)
        assert history.pending_render_count(sid) == 0

        # 5) ActivityLedger Status reconciliation is idempotent across repeated rebuilds (0 double-counts)
        ledger = ActivityLedger(datetime(2026, 12, 27, 0, 50, 0, tzinfo=timezone.utc))
        ledger.rebuild_from_events(committed)
        first_counts = dict(ledger.counts)
        ledger.rebuild_from_events(committed)
        second_counts = dict(ledger.counts)
        assert first_counts == second_counts, (first_counts, second_counts)
        expected_fish = sum(1 for ev in committed_events if ev.event_type == "catch")
        expected_wood = sum(1 for ev in committed_events if ev.event_type == "gather" and ev.category == "wood")
        assert first_counts.get("fish", 0) == expected_fish >= ready["baseline_fish"]
        assert first_counts.get("gather_wood", 0) == expected_wood >= ready["baseline_wood"]

        # 6) OrderManager loads cleanly & re-ingesting all committed events produces 0 double-counts
        order_mgr = OrderManager(OrderStore(orders_path))
        assert order_mgr.active_order is not None
        fish_before_replay = order_mgr.active_order.counts["fish"]
        assert fish_before_replay >= ready["baseline_fish"]
        # Re-ingest all committed events (exact replay of previously ingested events must be duplicate=True!)
        # Note: if kill happened between SQLite commit and orders.json save on the very last in-flight
        # event, at most that 1 un-ingested tail event can apply once; a second replay MUST apply 0!
        first_replay = order_mgr.ingest_events(committed_events)
        fish_after_first = order_mgr.active_order.counts["fish"]
        assert fish_after_first == expected_fish, (fish_after_first, expected_fish)
        second_replay = order_mgr.ingest_events(committed_events)
        applied_on_second = sum(1 for r in second_replay if r.applied)
        assert applied_on_second == 0, f"expected 0 applied on idempotent second replay, got {applied_on_second}"
        assert order_mgr.active_order.counts["fish"] == expected_fish

        # 7) StatusBarSettingsStore loads cleanly with no corruption
        loaded_settings = StatusBarSettingsStore(settings_path).load()
        assert loaded_settings.language == "vi"
        assert loaded_settings.width == 820

        print(json.dumps({
            "integrity": integrity,
            "reconciled_orphans": reconciled,
            "committed_events": len(committed),
            "expected_fish": expected_fish,
            "expected_wood": expected_wood,
            "outbox_drained": drained,
            "outbox_remaining": history.pending_render_count(sid),
            "order_fish_before_replay": fish_before_replay,
            "order_fish_after_replay": order_mgr.active_order.counts["fish"],
            "applied_on_second_replay": applied_on_second,
            "settings_width": loaded_settings.width,
        }))
    """
).strip()


_BAK_RECOVERY_CHILD_CODE = textwrap.dedent(
    """
    import json
    from pathlib import Path
    import sys

    sys.path.insert(0, sys.argv[1])
    tmp_dir = Path(sys.argv[2])

    from fishing_intelligence.orders import OrderManager, OrderStore
    from fishing_intelligence.overlay_settings import StatusBarSettingsStore

    orders_store = OrderStore(tmp_dir / "orders.json")
    mgr = OrderManager(orders_store)
    assert orders_store.last_recovery_info.get("recovered_from_backup") is True, orders_store.last_recovery_info
    assert mgr.active_order is not None
    assert mgr.active_order.counts["fish"] >= 1

    settings_store = StatusBarSettingsStore(tmp_dir / "status-bar-settings.json")
    settings_res = settings_store.load_with_status()
    assert settings_res.recovered_from_backup is True, settings_res
    assert settings_res.settings.width == 812, settings_res
    assert settings_res.settings.language == "en", settings_res
    print(json.dumps({
        "orders_recovered_from_backup": bool(orders_store.last_recovery_info.get("recovered_from_backup")),
        "orders_fish_count": mgr.active_order.counts["fish"],
        "settings_recovered_from_backup": bool(settings_res.recovered_from_backup),
        "settings_width": settings_res.settings.width,
        "settings_language": settings_res.settings.language,
    }))
    """
).strip()


class TestLiveHardKillCrashReplay(unittest.TestCase):
    def test_real_hardkill_terminate_process_crash_and_second_process_recovery(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-hardkill-") as tmp:
            tmp_path = Path(tmp)
            ready_path = tmp_path / "ready.json"

            child = subprocess.Popen(
                [sys.executable, "-c", _WRITER_CHILD_CODE, str(REPO_ROOT), str(tmp_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 15.0
                while not ready_path.is_file():
                    if child.poll() is not None:
                        out, err = child.communicate(timeout=2)
                        self.fail(f"Writer child exited prematurely rc={child.returncode}\nSTDOUT:\n{out}\nSTDERR:\n{err}")
                    if time.monotonic() >= deadline:
                        self.fail("Timed out waiting for writer child ready.json")
                    time.sleep(0.02)

                # Let the child perform active mid-run writes for ~120ms, then hard-kill!
                time.sleep(0.12)
                child.kill()  # Win32 TerminateProcess / POSIX SIGKILL
                child.wait(timeout=5)
                self.assertNotEqual(child.returncode, 0, "Expected hard-killed child to terminate abnormally")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
                if child.stdout is not None:
                    child.stdout.close()
                if child.stderr is not None:
                    child.stderr.close()

            # Spawn a fresh second Python process to open, reconcile, and validate the crashed temp data/
            rec = subprocess.run(
                [sys.executable, "-c", _RECOVERY_CHILD_CODE, str(REPO_ROOT), str(tmp_path)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(rec.returncode, 0, f"Recovery process failed:\nSTDOUT:\n{rec.stdout}\nSTDERR:\n{rec.stderr}")
            receipt = json.loads(rec.stdout.strip().splitlines()[-1])
            self.assertEqual(receipt["integrity"], "ok")
            self.assertGreaterEqual(receipt["reconciled_orphans"], 1)
            self.assertGreaterEqual(receipt["committed_events"], 12)
            self.assertGreaterEqual(receipt["outbox_drained"], 8)
            self.assertEqual(receipt["outbox_remaining"], 0)
            self.assertEqual(receipt["applied_on_second_replay"], 0)
            self.assertEqual(receipt["order_fish_after_replay"], receipt["expected_fish"])
            self.assertEqual(receipt["settings_width"], 820)

    def test_truncated_mid_write_orders_and_settings_recover_from_bak_cleanly(self) -> None:
        from datetime import datetime, timezone
        from fishing_intelligence.activity import ActivityEvent
        from fishing_intelligence.catch_panel import PanelOwnership
        from fishing_intelligence.orders import OrderManager, OrderStore
        from fishing_intelligence.overlay_settings import StatusBarSettingsStore, StatusSettings

        with tempfile.TemporaryDirectory(prefix="pep-bak-recover-") as tmp:
            tmp_path = Path(tmp)
            orders_path = tmp_path / "orders.json"
            settings_path = tmp_path / "status-bar-settings.json"

            # Save two valid snapshots so .bak holds valid committed state
            mgr = OrderManager(OrderStore(orders_path))
            mgr.create_order_batch({"fish": 10}, order_count=1, start_immediately=True)
            ev1 = ActivityEvent(
                event_type="catch",
                category="fish",
                canonical_id="fish:bak-1",
                name="Cá Mòi",
                occurred_at=datetime(2026, 12, 27, 0, 51, 0, tzinfo=timezone.utc),
                frame_id="bak-1|activity_banner_row_1",
                confidence=0.96,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="local",
                source="Banner",
            )
            ev2 = ActivityEvent(
                event_type="catch",
                category="fish",
                canonical_id="fish:bak-2",
                name="Cá Rô Phi",
                occurred_at=datetime(2026, 12, 27, 0, 51, 5, tzinfo=timezone.utc),
                frame_id="bak-2|activity_banner_row_1",
                confidence=0.96,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="local",
                source="Banner",
            )
            self.assertTrue(mgr.ingest_event(ev1).applied)
            self.assertTrue(mgr.ingest_event(ev2).applied)

            s_store = StatusBarSettingsStore(settings_path)
            s_store.save(StatusSettings(x=80, y=620, width=812, height=70, opacity=0.90, language="en"))
            s_store.save(StatusSettings(x=90, y=620, width=840, height=70, opacity=0.90, language="en"))

            # Simulate truncated mid-write corruption on both primary JSON files
            orders_path.write_text('{"schema_version": 1, "active_ord', encoding="utf-8")
            settings_path.write_text('{"x": 90, "width": ', encoding="utf-8")

            rec = subprocess.run(
                [sys.executable, "-c", _BAK_RECOVERY_CHILD_CODE, str(REPO_ROOT), str(tmp_path)],
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(rec.returncode, 0, f"Backup recovery failed:\nSTDOUT:\n{rec.stdout}\nSTDERR:\n{rec.stderr}")
            receipt = json.loads(rec.stdout.strip().splitlines()[-1])
            self.assertTrue(receipt["orders_recovered_from_backup"])
            self.assertGreaterEqual(receipt["orders_fish_count"], 1)
            self.assertEqual(receipt["settings_width"], 812)
            self.assertEqual(receipt["settings_language"], "en")


if __name__ == "__main__":
    unittest.main()
