# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused unit tests for fishing_intelligence.orders pure-data backend."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from fishing_intelligence.activity import ActivityEvent
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.orders import (
    FAUNA_CATEGORY_KEYS,
    ORDERS_FILE_NAME,
    ORDERS_SCHEMA_VERSION,
    QUICK_TARGET_MAX,
    QUICK_TARGET_MIN,
    CompletedOrderSnapshot,
    OrderError,
    OrderManager,
    OrderNotFoundError,
    OrdersState,
    OrderStateError,
    OrderStatus,
    OrderStore,
    UnsupportedOrderSchemaError,
    default_orders_path,
    format_order_code,
    format_order_display,
    mask_customer_name,
    mask_uid,
    normalize_fauna_category,
    normalize_targets,
    resolve_event_category,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
ORDERS_MODULE_PATH = REPO_ROOT / "fishing_intelligence" / "orders.py"


class _FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int = 10) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


def _ledger_event(
    event_id: str,
    *,
    event_type: str = "catch",
    category: str | None = "fish",
    canonical_id: str = "fish:test",
    name: str = "Test Fish",
    quantity: int | None = None,
    occurred_at: datetime | None = None,
) -> dict[str, object]:
    stamp = (occurred_at or datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)).isoformat()
    return {
        "event_id": event_id,
        "event_type": event_type,
        "category": category,
        "canonical_id": canonical_id,
        "name": name,
        "quantity": quantity,
        "occurred_at": stamp,
    }


def _activity_event(
    frame_id: str,
    *,
    event_type: str = "catch",
    category: str = "fish",
    canonical_id: str = "fish:carp",
    name: str = "Carp",
    quantity: int | None = None,
    occurred_at: datetime | None = None,
    ownership: PanelOwnership = PanelOwnership.LOCAL_PLAYER,
) -> ActivityEvent:
    return ActivityEvent(
        event_type=event_type,
        category=category,
        canonical_id=canonical_id,
        name=name,
        occurred_at=occurred_at or datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc),
        frame_id=frame_id,
        confidence=0.95,
        ownership=ownership,
        ownership_evidence="local_banner",
        source="Banner",
        quantity=quantity,
        banner_id=f"banner:{frame_id}",
    )


class TestOrdersPureModuleIsolation(unittest.TestCase):
    def test_header_and_zero_tk_or_win32_imports(self) -> None:
        source = ORDERS_MODULE_PATH.read_text(encoding="utf-8")
        lines = source.splitlines()
        self.assertIn("PEP HUD", lines[0])
        self.assertIn("Copyright (c) 2026 LongLeo", lines[0])
        self.assertIn("SPDX-License-Identifier: AGPL-3.0-or-later", lines[1])

        tree = ast.parse(source)
        forbidden = {
            "tkinter",
            "_tkinter",
            "ctypes",
            "win32api",
            "win32con",
            "win32gui",
            "win32process",
            "overlay",
            "manager_window",
            "overlay_settings",
        }
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported.add(node.module.split(".")[0])
                    imported.add(node.module.split(".")[-1])
        self.assertEqual(imported & forbidden, set())


class TestFaunaCategoryAndTargets(unittest.TestCase):
    def test_canonical_keys_and_aliases(self) -> None:
        self.assertEqual(FAUNA_CATEGORY_KEYS, ("fish", "shore_creature", "bug"))
        self.assertEqual(QUICK_TARGET_MIN, 10)
        self.assertEqual(QUICK_TARGET_MAX, 1000)

        self.assertEqual(normalize_fauna_category("fish"), "fish")
        self.assertEqual(normalize_fauna_category("catch"), "fish")
        self.assertEqual(normalize_fauna_category("shore_creature"), "shore_creature")
        self.assertEqual(normalize_fauna_category("shore_creatures"), "shore_creature")
        self.assertEqual(normalize_fauna_category("sea_creatures"), "shore_creature")
        self.assertEqual(normalize_fauna_category("shellfish_pickup"), "shore_creature")
        self.assertEqual(normalize_fauna_category("bug"), "bug")
        self.assertEqual(normalize_fauna_category("insects"), "bug")
        self.assertEqual(normalize_fauna_category("insect_catch"), "bug")
        self.assertIsNone(normalize_fauna_category("wood"))
        self.assertIsNone(normalize_fauna_category("gather"))

    def test_resolve_event_category_distinguishes_gather_shells_from_fauna(self) -> None:
        self.assertEqual(resolve_event_category({"event_type": "catch", "category": "fish"}), "fish")
        self.assertEqual(resolve_event_category({"event_type": "catch", "category": "crab"}), "shore_creature")
        self.assertEqual(resolve_event_category({"event_type": "shellfish_pickup", "category": "shore_creatures"}), "shore_creature")
        self.assertEqual(resolve_event_category({"event_type": "insect_catch", "category": "insects"}), "bug")
        # Beach shell gathering must NOT count as shore_creature fauna!
        self.assertIsNone(resolve_event_category({"event_type": "gather", "category": "shell"}))
        self.assertIsNone(resolve_event_category({"event_type": "coin_pickup", "category": "coin"}))
        self.assertIsNone(resolve_event_category({"event_type": "tree_chop", "category": "wood"}))

    def test_targets_validation_1_2_and_3_types(self) -> None:
        self.assertEqual(normalize_targets({"fish": 1}), {"fish": 1})
        self.assertEqual(normalize_targets({"bug": 100, "fish": 100}), {"fish": 100, "bug": 100})
        self.assertEqual(
            normalize_targets({"insects": 50, "sea_creatures": 2500, "fish": 100}),
            {"fish": 100, "shore_creature": 2500, "bug": 50},
        )
        for bad in (
            {},
            {"fish": 0},
            {"fish": -5},
            {"fish": True},
            {"fish": 10.5},
            {"wood": 10},
            {"bug": 10, "insects": 20},
        ):
            with self.assertRaises(OrderError):
                normalize_targets(bad)  # type: ignore[arg-type]


class TestOrdersLifecycleAndStrictNoCarryover(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.clock = _FakeClock()
        self.manager = OrderManager(data_dir=self.data_dir, clock=self.clock)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_single_two_and_all_three_types_with_independent_targets(self) -> None:
        o1 = self.manager.create_order({"fish": 100}, customer_name="SoloFish")
        o2 = self.manager.create_order({"fish": 100, "bug": 50}, customer_name="FishAndBug")
        o3 = self.manager.create_order(
            {"fish": 100, "shore_creature": 100, "bug": 100},
            customer_name="AllThree",
            customer_uid="100000001",
            note="Priority",
        )
        self.assertEqual([o1.order_code, o2.order_code, o3.order_code], ["#001", "#002", "#003"])
        self.assertEqual(o1.targets, {"fish": 100})
        self.assertEqual(o2.targets, {"fish": 100, "bug": 50})
        self.assertEqual(o3.targets, {"fish": 100, "shore_creature": 100, "bug": 100})
        self.assertEqual(o3.counts, {"fish": 0, "shore_creature": 0, "bug": 0})
        self.assertEqual(o3.total_target, 300)

    def test_batch_n_orders_and_manual_next_no_carryover(self) -> None:
        batch = self.manager.create_order_batch(
            {"fish": 2, "bug": 2},
            order_count=3,
            customer_name="VIP Customer",
            customer_uid="100000001",
            note="3x Fish+Bug",
        )
        self.assertEqual(len(batch), 3)
        self.assertIsNotNone(batch[0].batch_id)
        self.assertEqual({o.batch_id for o in batch}, {batch[0].batch_id})
        self.assertEqual([(o.order_code, o.batch_index, o.batch_total) for o in batch], [
            ("#001", 1, 3),
            ("#002", 2, 3),
            ("#003", 3, 3),
        ])
        self.assertIsNone(self.manager.active_order)

        # Explicitly start first order from 0.
        active1 = self.manager.start_next_order()
        self.assertIsNotNone(active1)
        assert active1 is not None
        self.assertEqual(active1.order_id, batch[0].order_id)
        self.assertEqual(active1.counts, {"fish": 0, "bug": 0})

        # Cannot start_next_order while one is active (manual-next rule).
        with self.assertRaises(OrderStateError):
            self.manager.start_next_order()

        # Complete fish first (2/2), then catch 2 extra fish while bug is still 0/2.
        self.clock.advance(5)
        r1 = self.manager.ingest_event(_ledger_event("e1", event_type="catch", category="fish"))
        self.assertTrue(r1.applied)
        self.assertFalse(r1.order_completed)

        self.clock.advance(5)
        r2 = self.manager.ingest_event(_ledger_event("e2", event_type="catch", category="fish"))
        self.assertTrue(r2.applied)
        self.assertFalse(r2.order_completed)
        fish_done_at = active1.categories["fish"].completed_at
        self.assertIsNotNone(fish_done_at)
        self.assertTrue(active1.categories["fish"].completed)

        # Extra fish while still finishing bug: count clamps at 2, actual_count=4, completed_at frozen.
        self.clock.advance(5)
        self.manager.ingest_event(_ledger_event("e3", event_type="catch", category="fish", quantity=2))
        self.assertEqual(active1.categories["fish"].count, 2)
        self.assertEqual(active1.categories["fish"].actual_count, 4)
        self.assertEqual(active1.categories["fish"].overflow, 2)
        self.assertEqual(active1.categories["fish"].completed_at, fish_done_at)
        self.assertEqual(active1.status, OrderStatus.ACTIVE)

        # Catch 1 shore creature (not in this order): ignored, marked seen.
        r_shore = self.manager.ingest_event(_ledger_event("e_shore", event_type="shellfish_pickup", category="shore_creatures"))
        self.assertFalse(r_shore.applied)
        self.assertEqual(r_shore.reason, "category_not_in_order")

        # Complete bug with quantity=5 (excess 3 beyond target 2!): order completes & STOPS counting.
        self.clock.advance(5)
        r_done = self.manager.ingest_event(_ledger_event("e4", event_type="insect_catch", category="insects", quantity=5))
        self.assertTrue(r_done.applied)
        self.assertTrue(r_done.order_completed)
        self.assertEqual(r_done.reason, "order_completed")
        self.assertIsNotNone(r_done.completed_snapshot)
        assert r_done.completed_snapshot is not None

        # Active order is now None (strict manual-next: order #002 did NOT auto-start!).
        self.assertIsNone(self.manager.active_order)
        self.assertEqual(len(self.manager.completed_history), 1)
        snap = self.manager.completed_history[0]
        self.assertEqual(snap.order_code, "#001")
        self.assertEqual(snap.counts, {"fish": 2, "bug": 2})
        self.assertEqual(snap.actual_counts, {"fish": 4, "bug": 5})
        frozen_completed_at = snap.completed_at

        # Excess catches arriving AFTER completion must NOT mutate snapshot or bleed into queued #002!
        self.clock.advance(10)
        r_after1 = self.manager.ingest_event(_ledger_event("e5", event_type="catch", category="fish", quantity=3))
        r_after2 = self.manager.ingest_event(_ledger_event("e6", event_type="insect_catch", category="insects", quantity=4))
        self.assertFalse(r_after1.applied)
        self.assertEqual(r_after1.reason, "no_active_order")
        self.assertFalse(r_after2.applied)
        self.assertEqual(r_after2.reason, "no_active_order")
        self.assertEqual(self.manager.completed_history[0].completed_at, frozen_completed_at)
        self.assertEqual(self.manager.completed_history[0].actual_counts, {"fish": 4, "bug": 5})
        self.assertEqual(self.manager.queued_orders[0].counts, {"fish": 0, "bug": 0})
        self.assertEqual(self.manager.queued_orders[0].actual_counts, {"fish": 0, "bug": 0})

        # Explicitly start #002 -> starts strictly at 0!
        self.clock.advance(5)
        active2 = self.manager.start_next_order()
        self.assertIsNotNone(active2)
        assert active2 is not None
        self.assertEqual(active2.order_code, "#002")
        self.assertEqual(active2.counts, {"fish": 0, "bug": 0})
        self.assertEqual(active2.actual_counts, {"fish": 0, "bug": 0})

        # Replaying ALL earlier events (e1..e6 + e_shore) must NEVER count into #002!
        replay = self.manager.ingest_events([
            _ledger_event("e1", event_type="catch", category="fish"),
            _ledger_event("e2", event_type="catch", category="fish"),
            _ledger_event("e3", event_type="catch", category="fish", quantity=2),
            _ledger_event("e_shore", event_type="shellfish_pickup", category="shore_creatures"),
            _ledger_event("e4", event_type="insect_catch", category="insects", quantity=5),
            _ledger_event("e5", event_type="catch", category="fish", quantity=3),
            _ledger_event("e6", event_type="insect_catch", category="insects", quantity=4),
        ])
        self.assertTrue(all(item.duplicate and not item.applied for item in replay))
        self.assertEqual(active2.counts, {"fish": 0, "bug": 0})

    def test_pause_resume_cancel_manual_complete_edit_delete_undo_reset(self) -> None:
        o1 = self.manager.create_order({"fish": 5, "bug": 3}, customer_name="Alice", customer_uid="100000001")
        o2 = self.manager.create_order({"shore_creature": 10}, customer_name="Bob", customer_uid="100000002")
        o3 = self.manager.create_order({"fish": 20}, customer_name="Charlie")

        # Edit pending o2
        edited = self.manager.edit_pending_order(
            o2.order_id,
            targets={"shore_creature": 15, "bug": 5},
            customer_name="Bob Updated",
            note="Evening run",
        )
        self.assertEqual(edited.targets, {"shore_creature": 15, "bug": 5})
        self.assertEqual(edited.customer_name, "Bob Updated")
        self.assertEqual(edited.note, "Evening run")

        # Delete pending o3 (o1 and o2 remain queued)
        deleted = self.manager.delete_queued_order(o3.order_id)
        self.assertEqual(deleted.order_id, o3.order_id)
        self.assertEqual(len(self.manager.queued_orders), 2)

        # Start o1
        active = self.manager.start_order(o1.order_id)
        self.assertEqual(active.status, OrderStatus.ACTIVE)

        # Cannot edit or delete active order
        with self.assertRaises(OrderStateError):
            self.manager.edit_pending_order(o1.order_id, note="nope")
        with self.assertRaises(OrderStateError):
            self.manager.delete_queued_order(o1.order_id)

        # Ingest 2 catches, undo last one, verify count reverts cleanly
        self.manager.ingest_event(_ledger_event("c1", event_type="catch", category="fish"))
        self.manager.ingest_event(_ledger_event("c2", event_type="insect_catch", category="insects"))
        self.assertEqual(active.counts, {"fish": 1, "bug": 1})

        self.manager.undo_last_catch()
        self.assertEqual(active.counts, {"fish": 1, "bug": 0})
        # Replaying undone event c2 does not re-add it unless allow_replay=True
        replay_c2 = self.manager.ingest_event(_ledger_event("c2", event_type="insect_catch", category="insects"))
        self.assertTrue(replay_c2.duplicate)
        self.assertEqual(active.counts, {"fish": 1, "bug": 0})

        # Pause active order -> catches ignored & marked seen
        self.clock.advance(30)
        self.manager.pause_active_order()
        self.assertEqual(active.status, OrderStatus.PAUSED)
        res_paused = self.manager.ingest_event(_ledger_event("c_paused", event_type="catch", category="fish"))
        self.assertFalse(res_paused.applied)
        self.assertEqual(res_paused.reason, "order_paused")

        # Resume after 45s -> paused_seconds tracked, replay of c_paused still skipped
        self.clock.advance(45)
        self.manager.resume_active_order()
        self.assertEqual(active.status, OrderStatus.ACTIVE)
        self.assertAlmostEqual(active.paused_seconds, 45.0, places=2)
        res_paused_replay = self.manager.ingest_event(_ledger_event("c_paused", event_type="catch", category="fish"))
        self.assertTrue(res_paused_replay.duplicate)
        self.assertEqual(active.counts, {"fish": 1, "bug": 0})

        # Manual adjustment +1 and reset
        self.manager.adjust_active_count("fish", 2)
        self.assertEqual(active.counts, {"fish": 3, "bug": 0})
        self.manager.reset_active_order_counts()
        self.assertEqual(active.counts, {"fish": 0, "bug": 0})
        self.assertEqual(active.actual_counts, {"fish": 0, "bug": 0})
        with self.assertRaises(OrderStateError):
            self.manager.undo_last_catch()

        # Manual complete o1 -> snapshot stored, active becomes None, o2 stays queued
        self.manager.ingest_event(_ledger_event("c3", event_type="catch", category="fish"))
        self.clock.advance(15)
        snap = self.manager.complete_active_order(reason="manual_early")
        self.assertEqual(snap.completion_reason, "manual_early")
        self.assertEqual(snap.counts, {"fish": 1, "bug": 0})
        self.assertIsNone(self.manager.active_order)
        self.assertEqual(len(self.manager.queued_orders), 1)

        # Start o2, then cancel it
        self.manager.start_next_order()
        cancelled = self.manager.cancel_order(reason="customer_changed_mind")
        self.assertEqual(cancelled.status, OrderStatus.CANCELLED)
        self.assertEqual(cancelled.cancel_reason, "customer_changed_mind")
        self.assertIsNotNone(cancelled.cancelled_at)
        self.assertIsNone(self.manager.active_order)
        self.assertEqual(len(self.manager.cancelled_orders), 1)

        # Cancelling already finished/unknown orders raises proper errors
        with self.assertRaises(OrderStateError):
            self.manager.cancel_order(cancelled.order_id)
        with self.assertRaises(OrderNotFoundError):
            self.manager.cancel_order("ord_does_not_exist")

    def test_start_immediately_activates_newly_created_order_not_older_queue(self) -> None:
        older = self.manager.create_order({"fish": 10}, customer_name="Older")
        immediate = self.manager.create_order(
            {"bug": 5}, customer_name="Immediate", start_immediately=True
        )
        self.assertIsNotNone(self.manager.active_order)
        assert self.manager.active_order is not None
        self.assertEqual(self.manager.active_order.order_id, immediate.order_id)
        self.assertEqual([o.order_id for o in self.manager.queued_orders], [older.order_id])

    def test_idempotent_replay_with_activity_events_and_reload(self) -> None:
        self.manager.create_order({"fish": 5, "shore_creature": 5, "bug": 5}, start_immediately=True)
        events = [
            _activity_event("f1", event_type="catch", category="fish"),
            _activity_event("f2", event_type="shellfish_pickup", category="shore_creatures"),
            _activity_event("f3", event_type="insect_catch", category="insects"),
            _activity_event("f4", event_type="gather", category="shell"),  # non-fauna -> ignored
            _activity_event(
                "f5",
                event_type="catch",
                category="fish",
                ownership=PanelOwnership.FOREIGN_PLAYER,  # unverified_local -> ignored
            ),
        ]
        results1 = self.manager.ingest_events(events)
        self.assertEqual([r.reason for r in results1], [
            "counted", "counted", "counted", "non_fauna", "unverified",
        ])
        assert self.manager.active_order is not None
        self.assertEqual(self.manager.active_order.counts, {"fish": 1, "shore_creature": 1, "bug": 1})

        # Simulate app restart from disk and replay the exact same events -> ZERO double counting!
        reloaded = OrderManager(data_dir=self.data_dir, clock=self.clock)
        results2 = reloaded.ingest_events(events)
        self.assertEqual([r.reason for r in results2], [
            "duplicate", "duplicate", "duplicate", "non_fauna", "unverified",
        ])
        assert reloaded.active_order is not None
        self.assertEqual(reloaded.active_order.counts, {"fish": 1, "shore_creature": 1, "bug": 1})
        self.assertEqual(reloaded.seen_event_count, 3)


class TestFilteringSearchAndSummaries(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.clock = _FakeClock(datetime(2026, 12, 25, 12, 0, 0, tzinfo=timezone.utc))
        self.manager = OrderManager(data_dir=self.data_dir, clock=self.clock)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_filter_search_and_daily_category_totals(self) -> None:
        # Day 1 (2026-12-25): Complete one Fish(2)+Bug(1) order.
        o1 = self.manager.create_order(
            {"fish": 2, "bug": 1},
            customer_name="Minh",
            customer_uid="100000001",
            note="Day1 order",
            start_immediately=True,
        )
        self.manager.ingest_events([
            _ledger_event("d1_1", event_type="catch", category="fish", quantity=2),
            _ledger_event("d1_2", event_type="insect_catch", category="insects", quantity=1),
        ])

        # Day 2 (2026-12-26): Create batch of 2 for Lan, complete #002, keep #003 active, queue #004, cancel #005.
        self.clock.current = datetime(2026, 12, 26, 9, 0, 0, tzinfo=timezone.utc)
        b_orders = self.manager.create_order_batch(
            {"fish": 1, "shore_creature": 2},
            order_count=2,
            customer_name="Lan",
            customer_uid="100000002",
        )
        o4 = self.manager.create_order({"bug": 10}, customer_name="Hoa", customer_uid="100000003")
        o5 = self.manager.create_order({"fish": 5}, customer_name="CancelMe")
        self.manager.cancel_order(o5.order_id, reason="duplicate")

        self.manager.start_order(b_orders[0].order_id)
        self.manager.ingest_events([
            _ledger_event("d2_1", event_type="catch", category="fish", quantity=1),
            _ledger_event("d2_2", event_type="shellfish_pickup", category="shore_creatures", quantity=2),
        ])
        self.manager.start_order(b_orders[1].order_id)
        self.manager.ingest_event(_ledger_event("d2_3", event_type="shellfish_pickup", category="shore_creatures", quantity=1))

        # Status filters
        self.assertEqual([r.order_code for r in self.manager.filter_orders(status="active")], ["#003"])
        self.assertEqual([r.order_code for r in self.manager.filter_orders(status="queued")], ["#004"])
        self.assertEqual([r.order_code for r in self.manager.filter_orders(status="completed")], ["#002", "#001"])
        self.assertEqual([r.order_code for r in self.manager.filter_orders(status="cancelled")], ["#005"])
        self.assertEqual(len(self.manager.filter_orders(status="history")), 3)
        self.assertEqual(len(self.manager.filter_orders(status="open")), 2)

        # Search by order_code (#001, #1), customer_name, customer_uid, note, batch_id
        self.assertEqual([r.order_id for r in self.manager.search_orders("#001")], [o1.order_id])
        self.assertEqual([r.order_id for r in self.manager.search_orders("#1")], [o1.order_id])
        self.assertEqual([r.order_id for r in self.manager.search_orders("hoa")], [o4.order_id])
        self.assertEqual(len(self.manager.search_orders("100000002")), 2)
        self.assertEqual(len(self.manager.filter_orders(batch_id=b_orders[0].batch_id)), 2)
        self.assertEqual(len(self.manager.filter_orders(category="bug")), 2)

        # Streamer-safe filtered display masks UID
        disp = self.manager.list_orders_display(query="100000002", streamer_mode=True)
        self.assertEqual(len(disp), 2)
        for row in disp:
            self.assertEqual(row["customer_uid"], "••••02")
            self.assertNotIn("100000002", json.dumps(row))

        # Daily summary for Day 1 vs Day 2
        day1 = self.manager.daily_summary(date_key="2026-12-25")
        self.assertEqual(day1["completed_orders"], 1)
        self.assertEqual(day1["categories"]["fish"]["count"], 2)
        self.assertEqual(day1["categories"]["bug"]["count"], 1)
        self.assertEqual(day1["categories"]["shore_creature"]["count"], 0)

        day2 = self.manager.daily_summary(date_key="2026-12-26")
        self.assertEqual(day2["completed_orders"], 1)
        self.assertEqual(day2["cancelled_orders"], 1)
        self.assertTrue(day2["active_order_included"])
        # Day 2 includes completed #002 (fish 1/1, shore 2/2) + active #003 (fish 0/1, shore 1/2)
        self.assertEqual(day2["categories"]["fish"]["target"], 2)
        self.assertEqual(day2["categories"]["fish"]["count"], 1)
        self.assertEqual(day2["categories"]["shore_creature"]["target"], 4)
        self.assertEqual(day2["categories"]["shore_creature"]["count"], 3)
        self.assertEqual(day2["totals"]["count"], 4)


class TestStreamerModeMasking(unittest.TestCase):
    def test_mask_uid_and_name_and_display(self) -> None:
        self.assertEqual(mask_uid("100000001", streamer_mode=True), "••••01")
        self.assertEqual(mask_uid("100000001", streamer_mode=False), "100000001")
        self.assertEqual(mask_uid("1234", streamer_mode=True), "••••")
        self.assertEqual(mask_uid(None, streamer_mode=True), "")

        self.assertEqual(mask_customer_name("LongLeo", streamer_mode=True, mask_name=True), "L•••")
        self.assertEqual(mask_customer_name("LongLeo", streamer_mode=True, mask_name=False), "LongLeo")
        self.assertEqual(mask_customer_name("An", streamer_mode=True, mask_name=True), "A•")
        self.assertEqual(mask_customer_name("X", streamer_mode=True, mask_name=True), "•")

        with tempfile.TemporaryDirectory() as td:
            mgr = OrderManager(data_dir=td)
            order = mgr.create_order(
                {"fish": 100},
                customer_name="Alice",
                customer_uid="100000001",
                note="Account 100000001 fast farm",
                start_immediately=True,
            )
            normal = format_order_display(order, streamer_mode=False)
            self.assertEqual(normal["customer_uid"], "100000001")
            self.assertEqual(normal["customer_name"], "Alice")
            self.assertIn("100000001", normal["customer_label"])

            safe = format_order_display(
                order,
                streamer_mode=True,
                mask_customer_name_in_streamer_mode=True,
            )
            self.assertEqual(safe["customer_uid"], "••••01")
            self.assertEqual(safe["customer_name"], "A•••")
            self.assertEqual(safe["customer_label"], "A••• (••••01)")
            self.assertEqual(safe["note"], "Account ••••01 fast farm")
            self.assertNotIn("100000001", json.dumps(safe, ensure_ascii=False))
            self.assertNotIn("Alice", json.dumps(safe, ensure_ascii=False))


class TestAtomicPersistenceAndRecovery(unittest.TestCase):
    def test_atomic_save_bak_recovery_corrupt_and_schema_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            orders_path = default_orders_path(data_dir=data_dir)
            self.assertEqual(orders_path, data_dir / ORDERS_FILE_NAME)

            mgr = OrderManager(data_dir=data_dir)
            o1 = mgr.create_order({"fish": 10}, customer_name="First", customer_uid="100000001", start_immediately=True)
            mgr.ingest_event(_ledger_event("ev1", event_type="catch", category="fish"))

            # No leftover temp files after atomic save.
            self.assertEqual(list(data_dir.glob("*.tmp")), [])
            self.assertTrue(orders_path.is_file())
            self.assertTrue(mgr.store.backup_path.is_file())

            # Second save promotes state with ev1 to .bak and writes state with ev2 to primary.
            mgr.ingest_event(_ledger_event("ev2", event_type="catch", category="fish"))
            primary_json = json.loads(orders_path.read_text(encoding="utf-8"))
            bak_json = json.loads(mgr.store.backup_path.read_text(encoding="utf-8"))
            self.assertEqual(primary_json["schema_version"], ORDERS_SCHEMA_VERSION)
            self.assertEqual(primary_json["active_order"]["categories"]["fish"]["count"], 2)
            self.assertEqual(bak_json["active_order"]["categories"]["fish"]["count"], 1)

            # Corrupt primary file -> reload recovers cleanly from .bak!
            orders_path.write_text("{corrupt truncated json", encoding="utf-8")
            store = OrderStore(data_dir=data_dir)
            recovered = store.load()
            self.assertTrue(store.last_recovery_info["recovered_from_backup"])
            self.assertEqual(store.last_recovery_info["source"], "backup")
            self.assertIsNotNone(recovered.active_order)
            assert recovered.active_order is not None
            self.assertEqual(recovered.active_order.order_id, o1.order_id)
            self.assertEqual(recovered.active_order.counts["fish"], 1)

            # Saving while primary is corrupt must NOT clobber .bak with corrupt data.
            store.save(recovered)
            self.assertEqual(json.loads(orders_path.read_text(encoding="utf-8"))["active_order"]["categories"]["fish"]["count"], 1)
            self.assertEqual(json.loads(store.backup_path.read_text(encoding="utf-8"))["active_order"]["categories"]["fish"]["count"], 1)

            # Missing primary file with valid .bak -> recovers from .bak!
            orders_path.unlink()
            recovered2 = store.load()
            self.assertTrue(store.last_recovery_info["recovered_from_backup"])
            self.assertIsNotNone(recovered2.active_order)

            # Corrupt BOTH primary and .bak -> safe empty fallback without crashing!
            orders_path.write_text("not-json", encoding="utf-8")
            store.backup_path.write_text('{"schema_version": 1, "queued_orders": "invalid"}', encoding="utf-8")
            fallback = store.load()
            self.assertEqual(store.last_recovery_info["source"], "corrupt_fallback")
            self.assertIsNone(fallback.active_order)
            self.assertEqual(fallback.queued_orders, [])

            # Schema version guard: newer schema_version raises UnsupportedOrderSchemaError.
            orders_path.write_text(
                json.dumps({"schema_version": ORDERS_SCHEMA_VERSION + 99, "queued_orders": []}),
                encoding="utf-8",
            )
            with self.assertRaises(UnsupportedOrderSchemaError):
                store.load()

    def test_edit_active_and_paused_order_mid_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            clock = _FakeClock(datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc))
            mgr = OrderManager(data_dir=td, clock=clock)
            order = mgr.create_order(
                {"fish": 100, "bug": 100},
                customer_name="MidEditCustomer",
                customer_uid="100000001",
                start_immediately=True,
            )
            queued_next = mgr.create_order({"fish": 50}, customer_name="NextInQueue")

            # Catch 64 fish and 18 bugs
            clock.advance(60)
            mgr.ingest_event(_ledger_event("m1", event_type="catch", category="fish", quantity=64))
            clock.advance(30)
            mgr.ingest_event(_ledger_event("m2", event_type="insect_catch", category="insects", quantity=18))
            self.assertEqual(order.counts, {"fish": 64, "bug": 18})

            # Customer cancels 100 bugs, raises fish to 1000, and adds 50 shore_creature mid-order!
            clock.advance(15)
            edited = mgr.edit_order(
                order.order_id,
                targets={"fish": 1000, "shore_creature": 50},
                note="Switched from bugs to 1000 fish + 50 shore",
            )
            self.assertEqual(edited.status, OrderStatus.ACTIVE)
            self.assertEqual(edited.targets, {"fish": 1000, "shore_creature": 50})
            self.assertEqual(edited.counts, {"fish": 64, "shore_creature": 0})
            self.assertEqual(edited.actual_counts, {"fish": 64, "shore_creature": 0})
            self.assertNotIn("bug", edited.categories)
            self.assertEqual(len(edited.change_log), 1)
            entry = edited.change_log[0]
            self.assertEqual(entry["removed"]["bug"]["count"], 18)
            self.assertEqual(entry["updated"]["fish"]["old_target"], 100)
            self.assertEqual(entry["updated"]["fish"]["new_target"], 1000)
            self.assertEqual(entry["updated"]["fish"]["count"], 64)
            self.assertEqual(entry["added"], {"shore_creature": 50})

            # Undo stack pruned dropped bug entry, so undo_last_catch cleanly reverts fish catch!
            mgr.undo_last_catch()
            self.assertEqual(edited.counts["fish"], 0)
            mgr.adjust_active_count("fish", 64)
            self.assertEqual(edited.counts["fish"], 64)

            # Pause and edit paused order (drop shore_creature, keep fish=1000)
            mgr.pause_active_order()
            edited_paused = mgr.edit_order(order.order_id, targets={"fish": 1000})
            self.assertEqual(edited_paused.status, OrderStatus.PAUSED)
            self.assertEqual(edited_paused.counts, {"fish": 64})
            self.assertEqual(len(edited_paused.change_log), 2)

            # Resume and lower fish target to 60 (already at 64) -> auto-completes without starting queued_next!
            mgr.resume_active_order()
            completed = mgr.edit_order(order.order_id, targets={"fish": 60})
            self.assertEqual(completed.status, OrderStatus.COMPLETED)
            self.assertIsNone(mgr.active_order)
            self.assertEqual(len(mgr.completed_history), 1)
            snap = mgr.completed_history[0]
            self.assertEqual(snap.counts, {"fish": 60})
            self.assertEqual(snap.actual_counts, {"fish": 64})
            self.assertEqual(len(snap.change_log), 3)
            self.assertEqual(mgr.queued_orders[0].order_id, queued_next.order_id)
            self.assertEqual(mgr.queued_orders[0].counts, {"fish": 0})

            # Completed orders still cannot be edited.
            with self.assertRaises(OrderStateError):
                mgr.edit_order(order.order_id, note="immutable")

    def test_multiday_order_restarts_server_reset_and_active_only_elapsed_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            # Day 1 10:00 UTC: start 1000-fish order
            clock = _FakeClock(datetime(2026, 12, 25, 10, 0, 0, tzinfo=timezone.utc))
            mgr1 = OrderManager(data_dir=td, clock=clock)
            order = mgr1.create_order(
                {"fish": 1000},
                customer_name="MarathonCustomer",
                customer_uid="100000002",
                start_immediately=True,
            )
            self.assertEqual(mgr1.current_elapsed_seconds(), 0.0)

            # Day 1 10:30 (+1800s): catch 200 fish
            clock.advance(1800)
            mgr1.ingest_event(_ledger_event("md_1", event_type="catch", category="fish", quantity=200))
            self.assertEqual(order.counts["fish"], 200)
            self.assertAlmostEqual(mgr1.current_elapsed_seconds(), 1800.0, places=2)

            # Day 1 10:45 (+900s): catch 112 fish -> 312/1000, elapsed 2700s
            clock.advance(900)
            mgr1.ingest_event(_ledger_event("md_2", event_type="catch", category="fish", quantity=112))
            self.assertEqual(order.counts["fish"], 312)
            self.assertAlmostEqual(mgr1.current_elapsed_seconds(), 2700.0, places=2)

            # Day 1 10:50 (+300s): clean app close -> elapsed banked at 3000s, NOT reset!
            clock.advance(300)
            mgr1.suspend_for_shutdown()
            self.assertAlmostEqual(order.elapsed_seconds, 3000.0, places=2)
            raw_disk = json.loads(default_orders_path(data_dir=td).read_text(encoding="utf-8"))
            self.assertEqual(raw_disk["processed_event_ids"], ["eid:md_1", "eid:md_2"])

            # Day 2 09:00 UTC (22+ hours later, across daily 06:00 server reset!): reopen app
            clock.current = datetime(2026, 12, 26, 9, 0, 0, tzinfo=timezone.utc)
            mgr2 = OrderManager(data_dir=td, clock=clock)
            self.assertIsNotNone(mgr2.active_order)
            assert mgr2.active_order is not None
            self.assertEqual(mgr2.active_order.status, OrderStatus.ACTIVE)
            self.assertEqual(mgr2.active_order.counts["fish"], 312)
            # Closed overnight duration must NOT be counted!
            self.assertAlmostEqual(mgr2.current_elapsed_seconds(), 3000.0, places=2)
            self.assertEqual(mgr2.processed_event_ids, ("eid:md_1", "eid:md_2"))

            # Replaying Day 1 ledger rows on Day 2 must NOT double-count!
            replay = mgr2.ingest_events([
                _ledger_event("md_1", event_type="catch", category="fish", quantity=200),
                _ledger_event("md_2", event_type="catch", category="fish", quantity=112),
            ])
            self.assertTrue(all(r.duplicate for r in replay))
            self.assertEqual(mgr2.active_order.counts["fish"], 312)

            # Day 2 09:20 (+1200s): pause order -> elapsed 4200s
            clock.advance(1200)
            mgr2.pause_active_order()
            self.assertAlmostEqual(mgr2.active_order.elapsed_seconds, 4200.0, places=2)

            # Day 3 14:00 UTC (28+ hours later, across another 06:00 reset + app restart while PAUSED)
            clock.current = datetime(2026, 12, 27, 14, 0, 0, tzinfo=timezone.utc)
            mgr3 = OrderManager(data_dir=td, clock=clock)
            assert mgr3.active_order is not None
            self.assertEqual(mgr3.active_order.status, OrderStatus.PAUSED)
            self.assertEqual(mgr3.active_order.counts["fish"], 312)
            self.assertAlmostEqual(mgr3.current_elapsed_seconds(), 4200.0, places=2)

            # Resume at Day 3 14:00, farm 30m (+1800s) -> 812/1000, elapsed 6000s, then abrupt crash (no suspend!)
            mgr3.resume_active_order()
            clock.advance(1800)
            mgr3.ingest_event(_ledger_event("md_3", event_type="catch", category="fish", quantity=500))
            self.assertEqual(mgr3.active_order.counts["fish"], 812)
            self.assertAlmostEqual(mgr3.current_elapsed_seconds(), 6000.0, places=2)

            # Day 4 08:00 UTC (abrupt crash recovery across another 06:00 reset): zero overnight phantom time!
            clock.current = datetime(2026, 12, 28, 8, 0, 0, tzinfo=timezone.utc)
            mgr4 = OrderManager(data_dir=td, clock=clock)
            assert mgr4.active_order is not None
            self.assertEqual(mgr4.active_order.counts["fish"], 812)
            self.assertAlmostEqual(mgr4.current_elapsed_seconds(), 6000.0, places=2)

            # Finish remaining 188 fish after 10m (+600s) -> completed with exact 6600s active duration!
            clock.advance(600)
            done = mgr4.ingest_event(_ledger_event("md_4", event_type="catch", category="fish", quantity=188))
            self.assertTrue(done.order_completed)
            self.assertIsNone(mgr4.active_order)
            assert done.completed_snapshot is not None
            self.assertEqual(done.completed_snapshot.counts["fish"], 1000)
            self.assertAlmostEqual(done.completed_snapshot.elapsed_seconds, 6600.0, places=2)
            self.assertAlmostEqual(done.completed_snapshot.duration_seconds or 0.0, 6600.0, places=2)

    def test_multi_paused_switching_direct_edit_cancel_complete_and_tab_partition(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            clock = _FakeClock(datetime(2026, 12, 27, 3, 0, 0, tzinfo=timezone.utc))
            mgr = OrderManager(data_dir=td, clock=clock)
            o_a = mgr.create_order({"fish": 100}, customer_name="OrderA", start_immediately=True)
            clock.advance(60)
            mgr.ingest_event(_ledger_event("mp_1", event_type="catch", category="fish", quantity=40))
            self.assertEqual(mgr.active_order.counts["fish"], 40)

            o_b = mgr.create_order({"bug": 50}, customer_name="OrderB")
            o_c = mgr.create_order({"shore_creature": 30}, customer_name="OrderC")

            # Starting B from queue auto-pauses A preserving 40/100 and 60s elapsed
            started_b = mgr.start_order(o_b.order_id)
            self.assertEqual(started_b.order_id, o_b.order_id)
            self.assertEqual(mgr.active_order.order_id, o_b.order_id)
            self.assertEqual(len(mgr.paused_orders), 1)
            self.assertEqual(mgr.paused_orders[0].order_id, o_a.order_id)
            self.assertEqual(mgr.paused_orders[0].counts["fish"], 40)
            self.assertAlmostEqual(mgr.paused_orders[0].elapsed_seconds, 60.0, places=2)

            clock.advance(30)
            mgr.ingest_event(_ledger_event("mp_2", event_type="insect_catch", category="insect", quantity=12))
            self.assertEqual(mgr.active_order.counts["bug"], 12)

            # Resuming paused A auto-pauses B (preserving 12/50) and resumes A at 40/100
            resumed_a = mgr.resume_order(o_a.order_id)
            self.assertEqual(resumed_a.order_id, o_a.order_id)
            self.assertEqual(mgr.active_order.counts["fish"], 40)
            self.assertEqual(mgr.paused_orders[0].order_id, o_b.order_id)
            self.assertEqual(mgr.paused_orders[0].counts["bug"], 12)

            # Reload from orders.json preserves active + paused + queued seamlessly
            mgr2 = OrderManager(data_dir=td, clock=clock)
            self.assertEqual([o.order_id for o in mgr2.in_progress_orders], [o_a.order_id, o_b.order_id])
            self.assertEqual([o.order_id for o in mgr2.queued_orders], [o_c.order_id])
            self.assertEqual(len(mgr2.history_orders), 0)

            # Direct edit and cancel on paused non-active order B by order_id
            mgr2.edit_order(o_b.order_id, targets={"bug": 80}, customer_name="OrderB-Edited")
            b_now = mgr2.get_order(o_b.order_id)
            assert b_now is not None
            self.assertEqual(b_now.targets["bug"], 80)
            self.assertEqual(b_now.counts["bug"], 12)
            self.assertEqual(b_now.customer_name, "OrderB-Edited")

            mgr2.cancel_order(o_b.order_id)
            self.assertEqual([o.order_id for o in mgr2.in_progress_orders], [o_a.order_id])
            self.assertEqual([o.order_id for o in mgr2.queued_orders], [o_c.order_id])
            self.assertEqual([o.order_id for o in mgr2.history_orders], [o_b.order_id])

    def test_complete_queued_order_directly_and_assignee_field_roundtrip_and_search(self) -> None:
        clock = _FakeClock(datetime(2026, 12, 27, 15, 0, 0, tzinfo=timezone.utc))
        with tempfile.TemporaryDirectory() as td:
            mgr = OrderManager(data_dir=td, clock=clock)
            o_active = mgr.create_order(
                {"fish": 50},
                customer_name="KhachA",
                assignee="FarmerNam",
                start_immediately=True,
            )
            o_queued = mgr.create_order(
                {"bug": 30},
                customer_name="KhachB",
                assignee="FarmerLinh",
                start_immediately=False,
            )
            self.assertEqual(o_active.assignee, "FarmerNam")
            self.assertEqual(o_queued.assignee, "FarmerLinh")

            # Direct 1-click complete on a QUEUED order transitions directly to COMPLETED history
            # without touching or activating the current active order!
            clock.advance(45)
            snap = mgr.complete_order(o_queued.order_id)
            self.assertEqual(snap.order_id, o_queued.order_id)
            self.assertEqual(snap.assignee, "FarmerLinh")
            self.assertIsNotNone(snap.completed_at)
            self.assertEqual(mgr.active_order.order_id, o_active.order_id)
            self.assertEqual(list(mgr.queued_orders), [])
            self.assertEqual([o.order_id for o in mgr.history_orders], [o_queued.order_id])
            self.assertEqual(mgr.history_orders[0].assignee, "FarmerLinh")

            # Edit assignee on active order & verify search + JSON reload
            mgr.edit_order(o_active.order_id, assignee="FarmerMinh")
            self.assertEqual(mgr.active_order.assignee, "FarmerMinh")
            self.assertEqual(
                [o.order_id for o in mgr.filter_orders(query="FarmerLinh")],
                [o_queued.order_id],
            )
            self.assertEqual(
                [o.order_id for o in mgr.filter_orders(query="farmerminh")],
                [o_active.order_id],
            )
            reloaded = OrderManager(data_dir=td, clock=clock)
            self.assertEqual(reloaded.active_order.assignee, "FarmerMinh")
            self.assertEqual(reloaded.history_orders[0].assignee, "FarmerLinh")

            # Backward compatibility: legacy orders.json without assignee field loads cleanly as ""
            json_path = Path(td) / "orders.json"
            raw = json.loads(json_path.read_text(encoding="utf-8"))
            if isinstance(raw.get("active_order"), dict):
                raw["active_order"].pop("assignee", None)
            for key in ("paused_orders", "queued_orders", "completed_history", "cancelled_orders"):
                for item in raw.get(key, []) or []:
                    if isinstance(item, dict):
                        item.pop("assignee", None)
            json_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            legacy = OrderManager(data_dir=td, clock=clock)
            self.assertFalse(legacy.active_order.assignee)
            self.assertFalse(legacy.history_orders[0].assignee)

    def test_privacy_check_zero_real_uids_or_personal_paths(self) -> None:
        from tools import privacy_audit

        for target in (ORDERS_MODULE_PATH, Path(__file__).resolve()):
            text = target.read_text(encoding="utf-8")
            for label, pat in privacy_audit.MACHINE_PATH_PATTERNS:
                self.assertIsNone(pat.search(text), f"{target.name} matched {label}")
            for match in privacy_audit.UID_CONTEXT_RE.finditer(text):
                self.assertIn(
                    match.group(1),
                    privacy_audit.ALLOWED_SYNTHETIC_UIDS,
                    f"{target.name} contains non-synthetic UID {match.group(1)}",
                )


if __name__ == "__main__":
    unittest.main()
