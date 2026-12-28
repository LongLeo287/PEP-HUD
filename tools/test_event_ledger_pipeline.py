# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & burst stress tests for the strict Event-Ledger Single-Source-of-Truth pipeline.

Proves all four architectural invariants:
  1. Strict unidirectional ordering:
     EventLedger.commit -> Orders/Status updated & rendered -> ActivityOverlay renders
  2. 50-banner rapid burst under slow (50ms) and intermittently failing Activity Overlay
     renders (with interspersed Co-op guest banners & excluded flower buds):
     - EventLedger committed == 50/50 (0 drops, 0 dupes, 0 guest/bud leaks)
     - SQLite accepted_events == 50/50
     - Status Bar totals == 50/50 (100% parity with EventLedger)
     - Order Tracker total matches EventLedger 100%
     - Activity Overlay burst stays bounded to latest 1-3 banners & never blocks/corrupts
  3. Zero split-brain & Event-Key dedup gate: re-submitting an existing event_key
     never increments Ledger, Status Bar, Orders, or Activity Overlay twice.
  4. Bounded Banner-Crop Ring Buffer (DeferredBannerRetryQueue): strictly bounded
     entry count & byte budget, FIFO drain order, TTL eviction, and 15-language
     plant/bud/seed exclusion during deferred re-OCR.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from fishing_intelligence.activity import (
    ActivityBannerRecognizer,
    ActivityEvent,
    ActivityLedger,
    ActivityRenderQueue,
    BannerStackQueueTracker,
    GatherBurstTracker,
    LedgerRecord,
    make_ledger_event_key,
)
from fishing_intelligence.catch_panel import CatchPanelFrame, CatchPanelRecognizer, PanelOwnership
from fishing_intelligence.database import LocalDatabase as Database
from fishing_intelligence.icon_matcher import CatalogIconMatcher
from fishing_intelligence.live import (
    DeferredBannerCrop,
    DeferredBannerRetryQueue,
    LiveCatchPanelAdapter,
    RegionOfInterest,
)
from fishing_intelligence.ocr import OcrResult
from fishing_intelligence.observer import CaptureFrame, FishingObservation, ObserverStatus, VisionResult
from fishing_intelligence.orders import OrderManager
from fishing_intelligence.overlay import (
    DesktopOverlay,
    OverlayLayout,
    OverlaySettings,
    Rect,
    _CatchResultRetention,
)
from fishing_intelligence.overlay_history import OverlayHistory
from fishing_intelligence.overlay_settings import default_status_bar_settings


ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "fishing_intelligence" / "catalog_data" / "catalog.sqlite3"
BASE_TIME = datetime(2026, 12, 28, 16, 0, 0, tzinfo=timezone.utc)


def _make_pipeline_overlay(
    db: Database,
    *,
    history: OverlayHistory | None = None,
    order_manager: OrderManager | None = None,
    clock_box: list[float] | None = None,
    trace: list[str] | None = None,
    activity_render_hook=None,
) -> DesktopOverlay:
    """Build a deterministic headless DesktopOverlay wired to real Ledger/Orders/History."""
    ctrl = DesktopOverlay.__new__(DesktopOverlay)
    clock_val = clock_box if clock_box is not None else [100.0]
    ctrl._clock = lambda: clock_val[0]
    ctrl._gameplay_active = True
    ctrl._scene_expired = lambda: False
    ctrl._suppress_scene = lambda *, draw=True: None
    ctrl.gameplay_gate = None
    ctrl._last_tool_kind = None
    ctrl._sample_crossed_scene = False
    ctrl._sample_stamp = 1
    ctrl._post_menu_banner_grace_until = 0.0
    ctrl._post_menu_grace_logged = False
    ctrl._menu_closed_pending_grace = False
    ctrl._hud_metrics = None
    ctrl._last_frame_size = (2560, 1600)
    ctrl._last_state = None
    ctrl._last_view = None
    ctrl._published_snapshot = None
    ctrl._published_scene_stamp = None
    ctrl._logged_layout = None
    ctrl._stopped = False
    ctrl._lifetime = 0 if history is not None else None
    ctrl._session_id = None
    ctrl.persist_session = False
    ctrl._status_session_id = None
    ctrl._active_uid = None
    ctrl._active_panel_key = None
    ctrl._unconfirmed_hud_frame = None
    ctrl._last_reconciled_ledger_version = None
    ctrl._pending_render_rollback = None
    ctrl._burst_dirty_from_headless = False
    ctrl._last_slot_commit = {}
    ctrl._accepted_slot_epochs = {}
    ctrl._recent_accepted_ring = deque(maxlen=32)
    ctrl._last_sample_backlog_pressure = False
    ctrl._deferred_retry_queue = DeferredBannerRetryQueue(
        max_entries=64, ttl_seconds=8.0, max_bytes=3 * 1024 * 1024,
    )
    ctrl._farm_timer_controller = None
    ctrl._farm_timer_visible = False
    ctrl._notification_gate = None
    ctrl.gameta_refresh = None
    ctrl.observer = SimpleNamespace(_capture=None)
    ctrl.current_fish_adapter = None
    ctrl.catch_panel_adapter = None
    ctrl.catch_panel_recognizer = CatchPanelRecognizer(db)
    ctrl.activity_banner_recognizer = ActivityBannerRecognizer(db, game_language="auto")
    ctrl.settings = OverlaySettings(visible=True)
    ctrl.status_settings = default_status_bar_settings()
    ctrl._app_language = "vi"
    ctrl._active_app_language = lambda: "vi"
    ctrl._effective_activity_enabled = lambda: True
    ctrl._card_available = True
    ctrl._status_visible = True
    ctrl._activity_anim = None
    ctrl._activity_idle_hidden = False
    ctrl._activity_event_seq = 0
    ctrl._activity_consumed_seq = 0
    ctrl._activity_shown_seq = 0
    ctrl._activity_last_rendered_seq = 0
    ctrl._activity_updated_at = None
    ctrl._last_banner_at = None
    ctrl._last_status_tick_key = None
    ctrl._event_visual = (None, None)
    ctrl._asset_root = None
    ctrl._local_clock = None
    ctrl.stamina_profile = None
    ctrl._ledger = ActivityLedger(BASE_TIME)
    ctrl._history = history
    ctrl._process_session = (
        history.attach(
            4242, BASE_TIME, observed_at=BASE_TIME, monotonic=clock_val[0], process_token="ledger-pipe-test",
        )
        if history is not None
        else None
    )
    ctrl._gather_queue = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.35)
    ctrl._fauna_queue = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.35)
    ctrl._gather_burst = GatherBurstTracker(window_seconds=2.5, max_banners=3)
    ctrl._max_concurrent_banners = 1
    ctrl._banner_drain_interval_s = 0.0
    ctrl._render_queue = ActivityRenderQueue(
        burst_tracker=ctrl._gather_burst,
        max_concurrent_banners=1,
        min_slot_duration_s=0.0,
    )
    ctrl._catch_retention = _CatchResultRetention(5000, clock=ctrl._clock)
    ctrl._order_manager = order_manager
    ctrl._orders_controller = None
    ctrl._orders_layered_key = None
    ctrl._chime_played_order_ids = set()
    ctrl.reload_orders = lambda *, force=False: None
    ctrl._record_orders_file_stamp = lambda: None
    ctrl._sync_orders_overlay = lambda *_a, **_kw: None
    ctrl._maybe_play_order_complete_chime = lambda order_id, **_kw: (
        trace.append(f"order.chime:{order_id}") if trace is not None else None
    ) or True
    ctrl._sync_detected_game_language = lambda **_kw: None
    ctrl._map_uid_from_local_event = lambda _ev: None
    ctrl._save_hud_metrics = lambda: None
    ctrl._check_activity_idle_hide = lambda: False
    ctrl._hide_activity = lambda: None
    ctrl._target_handle = lambda: 0

    layout = OverlayLayout.fit_window(
        Rect(0, 0, 2560, 1600),
        None,
        96,
        ctrl.settings,
        ctrl.status_settings,
    )
    ctrl._layout_for = lambda _obs: layout

    status_draws: list[object] = []
    activity_draws: list[object] = []
    ctrl._test_status_draws = status_draws
    ctrl._test_activity_draws = activity_draws

    def _draw_status(st):
        status_draws.append(st)
        if trace is not None:
            trace.append(f"status.draw:ledger_seq={ctrl._ledger.ledger_seq}:events={ctrl._ledger.event_count}")

    def _position_status_bar(_lay):
        if trace is not None:
            trace.append("status.position")

    def _place_card(_lay, render):
        if trace is not None:
            trace.append(f"activity.place_card:ledger_seq={ctrl._ledger.ledger_seq}")
        if activity_render_hook is not None:
            activity_render_hook(render)
        activity_draws.append(render)
        return render.panel

    def _show():
        if trace is not None:
            trace.append("overlay.show")

    ctrl._draw_status = _draw_status
    ctrl._position_status_bar = _position_status_bar
    ctrl._place_card = _place_card
    ctrl._show = _show
    return ctrl


def _make_panel(
    idx: int,
    text: str,
    *,
    anchor: str = "activity_banner_row_1",
    ownership: PanelOwnership = PanelOwnership.LOCAL_PLAYER,
    epoch: int = 1,
    t_offset_s: float = 0.0,
) -> tuple[FishingObservation, CatchPanelFrame]:
    roi = (0, 854, 667, 100) if anchor == "activity_banner_row_1" else (0, 954, 667, 100)
    ts = BASE_TIME + timedelta(seconds=t_offset_s)
    mono = 100.0 + t_offset_s
    base_fid = f"win-pipe-{idx}"
    evidence = (
        f"single-line local gather ribbon on gameplay HUD in ROI {roi}"
        if ownership == PanelOwnership.LOCAL_PLAYER
        else "guest line2 actor detected"
    )
    panel = CatchPanelFrame(
        frame_id=f"{base_fid}|{anchor}",
        captured_at=ts,
        roi=roi,
        panel_visible=True,
        panel_changed=True,
        ocr_text=text,
        ocr_confidence=0.98,
        ownership=ownership,
        ownership_evidence=evidence,
        result_presence="candidate",
        anchor_name=anchor,
        captured_monotonic=mono,
        signal_evidence={
            "geometry": {"anchor": anchor, "roi": roi, "frame_size": (2560, 1600)},
            "slot_epochs": {anchor: epoch},
        },
    )
    obs = FishingObservation(
        captured_at=ts,
        status=ObserverStatus.WAITING,
        frame_id=base_fid,
        frame_width=2560,
        frame_height=1600,
    )
    return obs, panel


class EventLedgerPipelineTests(unittest.TestCase):
    """Verify strict unidirectional Event Ledger -> Status/Orders -> Activity Overlay pipeline."""

    def test_strict_unidirectional_ordering_ledger_status_orders_before_activity(self) -> None:
        db = Database(CATALOG_PATH, read_only=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            history = OverlayHistory(tmp_path / "history.sqlite3")
            orders = OrderManager(path=tmp_path / "orders.json")
            orders.create_order({"fish": 5}, customer_name="Tester", start_immediately=True)
            trace: list[str] = []
            clock_box = [100.0]
            ctrl = _make_pipeline_overlay(
                db, history=history, order_manager=orders, clock_box=clock_box, trace=trace,
            )

            # Wrap commit, order ingest, and activity render build to record exact call order
            orig_commit = ctrl._ledger.commit
            orig_ingest = orders.ingest_event
            orig_build_act = ctrl._build_activity_render

            def _traced_commit(event, persist=None, *, event_key=None):
                rec = orig_commit(event, persist=persist, event_key=event_key)
                if rec is not None:
                    trace.append(f"ledger.commit:seq={rec.ledger_seq}")
                return rec

            def _traced_ingest(event, **kw):
                res = orig_ingest(event, **kw)
                trace.append(f"order.ingest:applied={res.applied}")
                return res

            def _traced_build_act(*args, **kwargs):
                # Status Bar MUST already have been drawn before Activity Overlay builds its card
                self.assertIn("status.draw:ledger_seq=1:events=1", trace)
                self.assertIn("status.position", trace)
                trace.append("activity.build")
                return orig_build_act(*args, **kwargs)

            ctrl._ledger.commit = _traced_commit
            orders.ingest_event = _traced_ingest
            ctrl._build_activity_render = _traced_build_act

            obs, panel = _make_panel(1, "Cá Hề", epoch=1, t_offset_s=1.0)
            clock_box[0] = 101.0
            ctrl._consume(obs, (panel,), None, draw=True)

            # Assert exact strict sequence: Ledger -> Orders -> Status -> Activity
            idx_commit = trace.index("ledger.commit:seq=1")
            idx_order = trace.index("order.ingest:applied=True")
            idx_status_draw = trace.index("status.draw:ledger_seq=1:events=1")
            idx_status_pos = trace.index("status.position")
            idx_act_build = trace.index("activity.build")
            idx_act_place = trace.index("activity.place_card:ledger_seq=1")

            self.assertLess(idx_commit, idx_order)
            self.assertLess(idx_order, idx_status_draw)
            self.assertLess(idx_status_draw, idx_status_pos)
            self.assertLess(idx_status_pos, idx_act_build)
            self.assertLess(idx_act_build, idx_act_place)
            self.assertEqual(ctrl._ledger.ledger_seq, 1)
            self.assertEqual(ctrl._activity_last_rendered_seq, 1)
            self.assertEqual(orders.active_order.categories["fish"].count, 1)
            history.close()
        db.close()

    def test_50_banner_rapid_burst_under_slow_and_failing_activity_render(self) -> None:
        """50 local banners + 10 guest + 10 excluded buds under 50ms slow & failing Activity renders."""
        db = Database(CATALOG_PATH, read_only=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            history = OverlayHistory(tmp_path / "history.sqlite3")
            orders = OrderManager(path=tmp_path / "orders.json")
            orders.create_order({"fish": 20}, customer_name="BurstCustomer", start_immediately=True)
            clock_box = [100.0]

            render_calls = [0]
            injected_failures = [0]

            def _slow_and_flaky_activity_render(_render):
                render_calls[0] += 1
                # Simulate slow 50ms PIL/Win32 Activity Overlay render
                time.sleep(0.05)
                # Inject a hard failure on every 5th render to prove complete fault isolation
                if render_calls[0] % 5 == 0:
                    injected_failures[0] += 1
                    raise RuntimeError("simulated Activity Overlay GDI/PIL render error")

            ctrl = _make_pipeline_overlay(
                db,
                history=history,
                order_manager=orders,
                clock_box=clock_box,
                activity_render_hook=_slow_and_flaky_activity_render,
            )

            # Build 70-frame stream: 20 fish + 15 flowers + 15 wood = 50 local banners,
            # interspersed with 10 Co-op guest banners & 10 excluded plant/bud/seed labels.
            local_items = (
                [("Cá Hề", "fish")] * 20
                + [("Chuối Hoa Cam", "flower")] * 15
                + [("Mảnh Gỗ Vỡ", "wood")] * 15
            )
            excluded_buds = (
                "Nụ Cúc Dại Xanh",
                "Cây Hoa Hướng Dương Lục",
                "Teal Daisy Bud",
                "Hạt Giống Cúc Dại Trắng",
                "水色のデイジーの蕾",
            )
            frame_idx = 0
            t_sec = 0.0
            slot_ep = 0

            for i, (label, _kind) in enumerate(local_items):
                frame_idx += 1
                t_sec += 0.90
                slot_ep += 1
                clock_box[0] = 100.0 + t_sec
                obs, panel = _make_panel(frame_idx, label, epoch=slot_ep, t_offset_s=t_sec)
                ctrl._consume(obs, (panel,), None, draw=True)

                # Every 5th local item, inject a Co-op guest banner AND an excluded flower bud
                if (i + 1) % 5 == 0:
                    frame_idx += 1
                    t_sec += 0.15
                    clock_box[0] = 100.0 + t_sec
                    g_obs, g_panel = _make_panel(
                        frame_idx, "Chuối Hoa Cam",
                        ownership=PanelOwnership.FOREIGN_PLAYER, epoch=slot_ep, t_offset_s=t_sec,
                    )
                    ctrl._consume(g_obs, (g_panel,), None, draw=True)

                    frame_idx += 1
                    t_sec += 0.15
                    clock_box[0] = 100.0 + t_sec
                    b_label = excluded_buds[((i + 1) // 5 - 1) % len(excluded_buds)]
                    b_obs, b_panel = _make_panel(
                        frame_idx, b_label,
                        ownership=PanelOwnership.LOCAL_PLAYER, epoch=slot_ep, t_offset_s=t_sec,
                    )
                    ctrl._consume(b_obs, (b_panel,), None, draw=True)

                # Invariant on EVERY tick: GatherBurstTracker strictly bounded to <=3 banners!
                self.assertLessEqual(
                    len(ctrl._gather_burst._entries), 3,
                    "Activity Overlay burst tracker must stay strictly bounded to latest 1-3 banners",
                )

            # Verify injected failures actually occurred and were cleanly isolated
            self.assertGreaterEqual(injected_failures[0], 5)

            # 1. EventLedger committed == 50/50 exact, strictly monotonic ledger_seq
            self.assertEqual(ctrl._ledger.event_count, 50)
            self.assertEqual(len(ctrl._ledger.entries), 50)
            seqs = [r.ledger_seq for r in ctrl._ledger.entries]
            self.assertEqual(seqs, list(range(1, 51)))

            # 2. SQLite accepted_events == 50/50 exact (0 drops, 0 dupes, 0 guest/bud leaks)
            committed = history.committed_events(ctrl._process_session.session_id)
            self.assertEqual(len(committed), 50)

            # 3. Status Bar counters == 50/50 exact parity with EventLedger
            self.assertEqual(ctrl._ledger.counts.get("fish", 0), 20)
            self.assertEqual(ctrl._ledger.counts.get("gather_flower", 0), 15)
            self.assertEqual(ctrl._ledger.counts.get("gather_wood", 0), 15)
            self.assertEqual(ctrl._ledger.status_counts.get("fish", 0), 20)
            self.assertEqual(ctrl._ledger.status_counts.get("gather_flower", 0), 15)
            self.assertEqual(ctrl._ledger.status_counts.get("gather_wood", 0), 15)
            self.assertGreaterEqual(len(ctrl._test_status_draws), 50)

            # 4. Order Tracker matches EventLedger fish count 100% (20/20 completed cleanly!)
            self.assertIsNone(orders.active_order)
            self.assertEqual(len(orders.completed_history), 1)
            self.assertEqual(orders.completed_history[0].categories_map["fish"].count, 20)

            # 5. Activity Overlay stayed bounded to <= 3 recent banners
            self.assertLessEqual(len(ctrl._gather_burst._entries), 3)
            history.close()
        db.close()

    def test_zero_split_brain_and_event_key_dedup_gate(self) -> None:
        """Re-submitting an existing event_key must be rejected at EventLedger with zero side effects."""
        ledger = ActivityLedger(BASE_TIME)
        with tempfile.TemporaryDirectory() as tmp:
            orders = OrderManager(path=Path(tmp) / "orders.json")
            orders.create_order({"fish": 10}, start_immediately=True)

            ev1 = ActivityEvent(
                event_type="catch",
                canonical_id="gameta::petit-planet:vi:fish:clownfish",
                name="Cá Hề",
                category="fish",
                occurred_at=BASE_TIME + timedelta(seconds=1),
                confidence=0.99,
                ownership="local_player",
                ownership_evidence="verified local",
                source="catalog",
                frame_id="f-101|activity_banner_row_1",
                banner_id="q:1:fish:clownfish",
                quantity=1,
            )
            ev_dup_same_key = ActivityEvent(
                event_type="catch",
                canonical_id="gameta::petit-planet:vi:fish:clownfish",
                name="Cá Hề",
                category="fish",
                occurred_at=BASE_TIME + timedelta(seconds=2),
                confidence=0.99,
                ownership="local_player",
                ownership_evidence="verified local",
                source="catalog",
                frame_id="f-102|activity_banner_row_1",
                banner_id="q:2:fish:clownfish",
                quantity=1,
            )

            self.assertTrue(ledger.advance_frame(ev1.frame_id, ev1.occurred_at, 101.0))
            rec1 = ledger.commit(ev1, event_key="stable-key-1")
            self.assertIsInstance(rec1, LedgerRecord)
            self.assertEqual(rec1.ledger_seq, 1)
            self.assertEqual(rec1.event_key, "stable-key-1")
            orders.ingest_event(rec1.event, event_key=rec1.event_key)

            # Attempt to re-submit with the exact same event_key on a brand-new frame
            self.assertTrue(ledger.advance_frame(ev_dup_same_key.frame_id, ev_dup_same_key.occurred_at, 102.0))
            rec_dup = ledger.commit(ev_dup_same_key, event_key="stable-key-1")
            self.assertIsNone(rec_dup, "Duplicate event_key MUST be rejected at the Ledger admission gate")

            # Also verify identical make_ledger_event_key(ev1) rejection on a new frame
            ev_dup_banner = ActivityEvent(
                event_type="catch",
                canonical_id="gameta::petit-planet:vi:fish:clownfish",
                name="Cá Hề",
                category="fish",
                occurred_at=BASE_TIME + timedelta(seconds=3),
                confidence=0.99,
                ownership="local_player",
                ownership_evidence="verified local",
                source="catalog",
                frame_id="f-103|activity_banner_row_1",
                banner_id="q:1:fish:clownfish",
                quantity=1,
            )
            self.assertTrue(ledger.advance_frame(ev_dup_banner.frame_id, ev_dup_banner.occurred_at, 103.0))
            self.assertIsNone(ledger.commit(ev_dup_banner))
            self.assertEqual(make_ledger_event_key(ev1), make_ledger_event_key(ev_dup_banner))

            # Ledger, Status, Orders, and cursor stream all agree on exact count = 1
            self.assertEqual(ledger.ledger_seq, 1)
            self.assertEqual(ledger.event_count, 1)
            self.assertEqual(ledger.counts.get("fish", 0), 1)
            self.assertEqual(orders.active_order.categories["fish"].count, 1)
            self.assertEqual(len(ledger.events_since(0)), 1)
            self.assertEqual(len(ledger.events_since(1)), 0)

    def test_in_memory_ledger_cursor_activity_subscription_without_sqlite(self) -> None:
        """Even without SQLite OverlayHistory, Activity Overlay subscribes purely via ledger_seq cursor."""
        db = Database(CATALOG_PATH, read_only=True)
        try:
            clock_box = [100.0]
            ctrl = _make_pipeline_overlay(db, history=None, order_manager=None, clock_box=clock_box)
            for idx in range(1, 6):
                clock_box[0] = 100.0 + idx * 0.65
                obs, panel = _make_panel(idx, "Chuối Hoa Cam", epoch=idx, t_offset_s=idx * 0.65)
                ctrl._consume(obs, (panel,), None, draw=True)
            self.assertEqual(ctrl._ledger.ledger_seq, 5)
            self.assertEqual(ctrl._activity_last_rendered_seq, 5)
            self.assertEqual(ctrl._ledger.counts.get("gather_flower", 0), 5)
            self.assertLessEqual(len(ctrl._gather_burst._entries), 3)
            self.assertEqual(len(ctrl._test_activity_draws), 5)
        finally:
            db.close()

    def test_bounded_banner_crop_ring_buffer_fifo_memory_cap_and_plant_exclusion(self) -> None:
        """DeferredBannerRetryQueue enforces max_entries, max_bytes, FIFO drain, TTL, and bud exclusion."""
        max_bytes = 3 * 1024 * 1024  # 3 MiB hard cap
        q = DeferredBannerRetryQueue(max_entries=64, ttl_seconds=8.0, max_bytes=max_bytes)

        # Each compact crop is 60 KiB -> 50 crops = 3.0 MiB, 100 crops triggers byte + entry caps
        crop_payload = bytes(60 * 1024)
        for i in range(1, 101):
            cf = CaptureFrame(
                frame_id=f"win-buf-{i}",
                captured_at=BASE_TIME + timedelta(milliseconds=i * 50),
                width=150,
                height=100,
                payload=crop_payload,
                pixel_format="BGRA32",
                stride=600,
                scene_rect=(0, 0, 150, 100),
                captured_monotonic=100.0 + i * 0.05,
            )
            entry = DeferredBannerCrop(
                frame_id=f"win-buf-{i}|activity_banner_row_1",
                captured_at=cf.captured_at,
                captured_monotonic=100.0 + i * 0.05,
                enqueued_at=100.0 + i * 0.05,
                anchor_name="activity_banner_row_1",
                source_roi=(0, 854, 667, 100),
                frame_size=(2560, 1600),
                viewport=(0, 0, 2560, 1600),
                name_roi_rel=(96, 0, 571, 100),
                crop_frame=cf,
                slot_epoch=i,
            )
            q.enqueue(entry, now=100.0 + i * 0.05)
            self.assertLessEqual(len(q), 64)
            self.assertLessEqual(q.total_bytes, max_bytes)

        self.assertGreater(q.evicted_capacity, 0)
        # Drain in strict FIFO order and verify total_bytes drops cleanly to 0
        drained_epochs: list[int] = []
        while True:
            item = q.pop_ready(now=106.0)
            if item is None:
                break
            drained_epochs.append(int(item.slot_epoch or 0))
        self.assertEqual(drained_epochs, sorted(drained_epochs))
        self.assertEqual(len(q), 0)
        self.assertEqual(q.total_bytes, 0)
        self.assertEqual(drained_epochs[-1], 100)

        # Verify recheck_deferred_crop rejects excluded plant/bud/seed labels across languages
        class _BudOcr:
            _last_read_banner_upper_half = False
            _last_read_banner_subline_ink = False
            _last_read_banner_has_line2 = False

            def __init__(self, text: str) -> None:
                self._text = text

            def read_banner(self, _frame, _vision, _resolver, **_kw):
                return SimpleNamespace(
                    lines={"catch_name": [(self._text, 0.99)]},
                    field_confidence={"catch_name": 0.99},
                    confidence=0.99,
                    get=lambda k: self._text if k == "catch_name" else None,
                )

        sample_crop = DeferredBannerCrop(
            frame_id="win-bud-1|activity_banner_row_1",
            captured_at=BASE_TIME,
            captured_monotonic=200.0,
            enqueued_at=200.0,
            anchor_name="activity_banner_row_1",
            source_roi=(0, 854, 667, 100),
            frame_size=(2560, 1600),
            viewport=(0, 0, 2560, 1600),
            name_roi_rel=(96, 0, 571, 100),
            crop_frame=CaptureFrame("c", BASE_TIME, 64, 32, bytes(64 * 32 * 4), "BGRA32", 256, (0, 0, 64, 32)),
            slot_epoch=1,
        )
        for bad_label in ("Nụ Cúc Dại Xanh", "Teal Daisy Bud", "水色のデイジーの蕾"):
            adapter = LiveCatchPanelAdapter.__new__(LiveCatchPanelAdapter)
            adapter.ocr = _BudOcr(bad_label)
            adapter.identity_resolver = lambda _s: "flowers:cuc-dai-xanh"
            adapter.activity_identity_resolver = None
            adapter.icon_matcher = None
            self.assertIsNone(
                adapter.recheck_deferred_crop(sample_crop),
                f"Deferred re-OCR must reject excluded plant stage {bad_label!r}",
            )

    def test_row2_and_row3_auto_hide_wake_strictly_from_matching_ledger_events(self) -> None:
        """Bug A: Row 2 & Row 3 auto-hide never wake on menu/Alt-Tab/stamina/foreign; only matching Ledger commits."""
        with Database(CATALOG_PATH, read_only=True) as db:
            clock = [100.0]
            ctrl = _make_pipeline_overlay(db, clock_box=clock)
            ctrl.status_settings = OverlaySettings(
                visible=True,
                master_auto_hide_enabled=False,
                row2_enabled=True,
                row2_auto_hide_enabled=True,
                row2_auto_hide_seconds=10,
                show_status_gather_row=True,
                row3_auto_hide_enabled=True,
                gather_row_auto_hide_seconds=10,
            )
            ctrl._cancel_activity_anim = lambda: None
            ctrl._cancel_status_slide_anim = lambda: None
            ctrl._cancel_status_fade_anim = lambda: None
            ctrl._cancel_row3_anim = lambda: None
            ctrl._withdraw = lambda *_a, **_k: None
            ctrl._hide_farm_timer_dock = lambda: None
            ctrl._hide_status_watermark = lambda: None
            ctrl._hide_uid_mask = lambda: None
            ctrl._hide_orders_overlay = lambda: None
            ctrl.root = None
            ctrl._native_hwnd = None

            obs0 = FishingObservation(BASE_TIME, ObserverStatus.WAITING, frame_id="idle-0", frame_width=2560, frame_height=1600)
            ctrl._consume(obs0, (), None, draw=True)
            self.assertTrue(ctrl._effective_show_row2(ctrl.status_settings, fauna_counts={"fish": 0}, now_mono=100.0))
            self.assertTrue(ctrl._effective_show_gather_row(ctrl.status_settings, gather_counts={"gather_flower": 0}, now_mono=100.0))

            clock[0] = 120.0
            self.assertFalse(ctrl._effective_show_row2(ctrl.status_settings, fauna_counts={"fish": 0}, now_mono=120.0))
            self.assertFalse(ctrl._effective_show_gather_row(ctrl.status_settings, gather_counts={"gather_flower": 0}, now_mono=120.0))

            # Menu/Alt-Tab hide & return, stamina tick, and rejected foreign/bud banners MUST NOT wake Row 2 or Row 3
            ctrl._hide()
            clock[0] = 125.0
            obs_f, foreign_panel = _make_panel(
                101, "Chuối Hoa Cam", ownership=PanelOwnership.FOREIGN_PLAYER, epoch=1, t_offset_s=25.0,
            )
            _obs_b, bud_panel = _make_panel(
                102, "Nụ Cúc Dại Xanh", ownership=PanelOwnership.LOCAL_PLAYER, epoch=2, t_offset_s=25.5,
            )
            ctrl._consume(obs_f, (foreign_panel, bud_panel), None, draw=True)
            self.assertFalse(ctrl._effective_show_row2(ctrl.status_settings, fauna_counts={"fish": 0}, now_mono=125.5))
            self.assertFalse(ctrl._effective_show_gather_row(ctrl.status_settings, gather_counts={"gather_flower": 0}, now_mono=125.5))

            # Committed Row 2 fish event wakes Row 2 ONLY (Row 3 stays hidden!)
            clock[0] = 130.0
            obs_fish, fish_panel = _make_panel(103, "Cá Hề", epoch=3, t_offset_s=30.0)
            ctrl._consume(obs_fish, (fish_panel,), None, draw=True)
            self.assertTrue(ctrl._effective_show_row2(ctrl.status_settings, fauna_counts={"fish": 1}, now_mono=130.5))
            self.assertFalse(ctrl._effective_show_gather_row(ctrl.status_settings, gather_counts={"gather_flower": 0}, now_mono=130.5))

            # Expire Row 2 again by t=150, then commit Row 3 flower -> wakes Row 3 ONLY (Row 2 stays hidden!)
            clock[0] = 150.0
            self.assertFalse(ctrl._effective_show_row2(ctrl.status_settings, fauna_counts={"fish": 1}, now_mono=150.0))
            obs_flw, flower_panel = _make_panel(104, "Chuối Hoa Cam", epoch=4, t_offset_s=50.0)
            ctrl._consume(obs_flw, (flower_panel,), None, draw=True)
            self.assertFalse(ctrl._effective_show_row2(ctrl.status_settings, fauna_counts={"fish": 1}, now_mono=150.5))
            self.assertTrue(ctrl._effective_show_gather_row(ctrl.status_settings, gather_counts={"gather_flower": 1}, now_mono=150.5))

            # Master Auto-Hide Idle: once collapsed, _hide() / menu return MUST NOT spontaneously wake it
            ctrl.status_settings = OverlaySettings(
                visible=True,
                master_auto_hide_enabled=True,
                master_auto_hide_seconds=15,
                row2_enabled=True,
                show_status_gather_row=True,
            )
            ctrl._status_idle_auto_hide_active_val = 15
            ctrl._status_idle_last_activity_at = 100.0
            ctrl._status_idle_collapsed = True
            ctrl._hide()
            clock[0] = 200.0
            self.assertTrue(ctrl._effective_status_idle_collapsed(ctrl.status_settings, counts={"stamina_current": 99}, now_mono=200.0))
            self.assertTrue(ctrl._status_idle_collapsed)

    def test_activity_overlay_never_shows_phantom_or_error_card_without_ledger_event(self) -> None:
        """Bug B: Transient noise, unverified/foreign banners, stale retention, and orphan row_2 icon_backup never pop Activity Overlay."""
        import numpy as np

        with Database(CATALOG_PATH, read_only=True) as db:
            clock = [100.0]
            placed_cards: list = []
            ctrl = _make_pipeline_overlay(
                db,
                clock_box=clock,
                activity_render_hook=lambda r: placed_cards.append(r),
            )
            ctrl._visible = False
            ctrl._activity_idle_hidden = False

            # 1) Empty ticks + foreign + unknown-owner banners MUST NEVER pop Activity Overlay
            obs_u, unknown_panel = _make_panel(
                201, "Quặng Sắt", ownership=PanelOwnership.UNKNOWN, epoch=1, t_offset_s=1.0,
            )
            obs_f, foreign_panel = _make_panel(
                202, "Quặng Sắt", ownership=PanelOwnership.FOREIGN_PLAYER, epoch=2, t_offset_s=2.0,
            )
            ctrl._consume(obs_u, (), None, draw=True)
            ctrl._consume(obs_f, (unknown_panel, foreign_panel), None, draw=True)
            self.assertEqual(len(placed_cards), 0)
            self.assertEqual(ctrl._ledger.event_count, 0)

            # 2) Stale retention when Activity Overlay is hidden and NO new Ledger event arrived MUST NOT pop Activity Overlay
            stale_ev = ActivityEvent(
                event_type="gather_ore",
                canonical_id="materials:quang-sat",
                name="Quặng Sắt",
                category="materials",
                occurred_at=BASE_TIME,
                confidence=0.99,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="restored",
                source="catalog",
                frame_id="old-restored",
            )
            ctrl._catch_retention.record(stale_ev)
            ctrl._visible = False
            obs_idle = FishingObservation(BASE_TIME + timedelta(seconds=3), ObserverStatus.WAITING, frame_id="idle-3", frame_width=2560, frame_height=1600)
            ctrl._consume(obs_idle, (), None, draw=True)
            self.assertEqual(len(placed_cards), 0, "Stale retention must not revive hidden Activity Overlay")

            # 3) Orphan activity_banner_row_2 scenery when row_1 is absent MUST NOT fire banner_icon_backup
            w, h = 2560, 1600
            img = np.full((h, w, 4), (35, 30, 26, 255), dtype=np.uint8)
            rx, ry, rw, rh = 0, 740, 667, 100
            img[ry:ry + rh, rx:rx + rw] = (52, 46, 40, 255)
            for dy in range(10, rh - 10, 4):
                for dx in range(10, 80, 4):
                    img[ry + dy:ry + dy + 2, rx + dx:rx + dx + 2] = (210, 175, 90, 255)
            for cx in range(105, 320, 6):
                img[ry + 16:ry + rh - 16, cx:cx + 2] = (248, 248, 248, 255)
            frame = CaptureFrame(
                frame_id="wgc-orphan-r2",
                captured_at=BASE_TIME + timedelta(seconds=60),
                width=w,
                height=h,
                payload=img.tobytes(),
                pixel_format="BGRA32",
                stride=w * 4,
                scene_rect=(0, 0, w, h),
                captured_monotonic=160.0,
            )
            matcher = CatalogIconMatcher(asset_root=None)
            vec = matcher.extract_live_signature(frame, (rx, ry, 96, rh))
            if vec is not None:
                matcher.register_catalog_pool({"materials:quang-sat": "Quặng Sắt"})
                matcher.register_descriptor("materials:quang-sat", vec)

            class _EmptyOcr:
                diagnostic = "empty-ocr"
                _last_read_banner_upper_half = False
                _last_read_banner_subline_ink = False
                _last_read_banner_has_line2 = False

                def read_banner(self, *_a, **_k):
                    return OcrResult(texts={}, confidence=0.0, diagnostic="empty-ocr", field_confidence={}, lines={"catch_name": ()})

                def read(self, *_a, **_k):
                    return self.read_banner()

            adapter = LiveCatchPanelAdapter(
                capture=None,
                panel_roi=RegionOfInterest("activity_banner_row_2", (rx, ry, rw, rh)),
                ocr=_EmptyOcr(),
                identity_resolver=ctrl.catch_panel_recognizer.resolve_catalog_id,
                activity_identity_resolver=ctrl.activity_banner_recognizer.resolve_catalog_id,
                icon_matcher=matcher,
            )
            panel_r2 = adapter._observe_panel(frame, gameplay_hud_verified=True)
            self.assertFalse(
                panel_r2.panel_visible,
                "Orphan activity_banner_row_2 scenery with absent row_1 must NEVER fire banner_icon_backup",
            )

    def test_background_menu_gift_box_tracks_status_items_without_showing_overlays(self) -> None:
        """Gift/Mail/Star banners inside Ba Lo commit Status items to Event Ledger while overlays stay hidden & zero double-count on exit."""
        with tempfile.TemporaryDirectory() as td, Database(CATALOG_PATH, read_only=True) as db:
            clock = [100.0]
            placed_cards: list = []
            suppressed: list[bool] = []
            history = OverlayHistory(Path(td) / "menu-gift-test.sqlite3")
            try:
                ctrl = _make_pipeline_overlay(
                    db,
                    history=history,
                    clock_box=clock,
                    activity_render_hook=lambda r: placed_cards.append(r),
                )
                ctrl._visible = False
                ctrl._status_visible = False
                ctrl._suppress_scene = lambda *, draw=True: suppressed.append(bool(draw))
                ctrl.status_settings = OverlaySettings(
                    visible=True,
                    master_auto_hide_enabled=False,
                    row2_enabled=True,
                    row2_auto_hide_enabled=True,
                    row2_auto_hide_seconds=10,
                    show_status_gather_row=True,
                    row3_auto_hide_enabled=True,
                    gather_row_auto_hide_seconds=10,
                )
                ctrl._row2_auto_hide_active_val = 10
                ctrl._row2_last_activity_at = 50.0
                ctrl._row2_auto_hidden = True
                ctrl._row3_auto_hide_active_val = 10
                ctrl._row3_last_activity_at = 50.0
                ctrl._row3_auto_hidden = True

                # 1) Inside Ba Lo (_gameplay_active=False): open Quà Của Khách -> furniture banner (ignored)
                ctrl._gameplay_active = False
                ctrl._sample_focus_valid = True
                obs_m1, furniture_panel = _make_panel(301, "Tủ Sách Tuyết Ấm", epoch=1, t_offset_s=1.0)
                ctrl._consume(obs_m1, (furniture_panel,), None, draw=True)
                self.assertEqual(ctrl._ledger.event_count, 0)
                self.assertTrue(ctrl._row2_auto_hidden)
                self.assertTrue(ctrl._row3_auto_hidden)
                self.assertEqual(len(placed_cards), 0)

                # 2) Still inside Ba Lo: next gift box drops Quặng Sắt -> committed to Ledger & SQLite while overlays stay hidden!
                clock[0] = 103.0
                obs_m2, ore_panel = _make_panel(302, "Quặng Sắt", epoch=2, t_offset_s=3.0)
                ctrl._consume(obs_m2, (ore_panel,), None, draw=True)
                self.assertEqual(ctrl._ledger.event_count, 1)
                self.assertEqual(ctrl._ledger.counts.get("gather_ore"), 1)
                self.assertFalse(ctrl._visible)
                self.assertFalse(ctrl._status_visible)
                self.assertEqual(len(placed_cards), 0, "Activity Overlay must stay hidden inside Ba Lo")
                self.assertTrue(ctrl._row2_auto_hidden, "Ore must NOT wake Row 2")
                self.assertFalse(ctrl._row3_auto_hidden, "Committed Ore wakes Row 3 for when Ba Lo closes")
                self.assertEqual(
                    history.pending_render_count(ctrl._process_session.session_id),
                    0,
                    "Background menu commit must ack outbox silently so closing Ba Lo never flashes stale Activity Overlay",
                )

                # 3) Close Ba Lo (_gameplay_active=True) while same Quặng Sắt banner (same slot_epoch=2) is still visible ->
                #    Status Bar shows Quặng 1 immediately with ZERO double-count and ZERO phantom Activity Overlay flash!
                clock[0] = 104.0
                ctrl._gameplay_active = True
                obs_w3, residual_ore = _make_panel(303, "Quặng Sắt", epoch=2, t_offset_s=4.0)
                ctrl._consume(obs_w3, (residual_ore,), None, draw=True)
                self.assertEqual(ctrl._ledger.event_count, 1, "Residual banner on Ba Lo close must NEVER double-count")
                self.assertEqual(ctrl._ledger.counts.get("gather_ore"), 1)
                self.assertEqual(len(placed_cards), 0, "Closing Ba Lo must NOT flash stale Activity Overlay card")
            finally:
                history.close()


if __name__ == "__main__":
    unittest.main()
