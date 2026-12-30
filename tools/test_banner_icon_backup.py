# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Focused regression tests for high-confidence icon-only banner backup and bounded backlog re-OCR promotion."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

import numpy as np

from fishing_intelligence.activity import (
    ActivityBannerRecognizer,
    ActivityEvent,
    ActivityLedger,
    ActivityRenderQueue,
    BannerStackQueueTracker,
    GatherBurstTracker,
)
from fishing_intelligence.catch_panel import CatchPanelFrame, CatchPanelRecognizer, PanelOwnership
from fishing_intelligence.database import LocalDatabase
from fishing_intelligence.icon_matcher import (
    CatalogIconMatcher,
    DEFAULT_ICON_ONLY_MIN_MARGIN,
    DEFAULT_ICON_ONLY_MIN_SIMILARITY,
)
from fishing_intelligence.live import (
    CaptureFrame,
    DeferredBannerCrop,
    DeferredBannerRetryQueue,
    LiveCatchPanelAdapter,
    RegionOfInterest,
)
from fishing_intelligence.ocr import OcrResult
from fishing_intelligence.orders import OrderManager, OrderStore
from fishing_intelligence.overlay import DesktopOverlay
from fishing_intelligence.overlay_history import OverlayHistory

BASE_NOW = datetime(2026, 12, 26, 19, 30, 0, tzinfo=timezone.utc)
PACKAGED_DB = next(Path(__file__).resolve().parents[1].joinpath("fishing_intelligence").rglob("*.sqlite3"))


def _unit_vec(idx: int, dim: int = 56) -> np.ndarray:
    v = np.zeros(dim, dtype=np.float32)
    v[idx % dim] = 1.0
    return v


def _make_bgra_banner_frame(
    frame_id: str,
    *,
    width: int = 2560,
    height: int = 1600,
    roi: tuple[int, int, int, int] = (0, 854, 667, 100),
    captured_monotonic: float = 100.0,
    offset_s: float = 0.0,
) -> CaptureFrame:
    """Create a synthetic BGRA32 gameplay frame passing _ribbon_score() with crisp icon + glyph strokes."""
    from fishing_intelligence.live import _ribbon_row_rect

    img = np.full((height, width, 4), (35, 30, 26, 255), dtype=np.uint8)
    x, y, w, h = roi
    img[y:y + h, x:x + w] = (52, 46, 40, 255)
    probe = CaptureFrame(frame_id, BASE_NOW, width, height, None, "BGRA32", width * 4, (0, 0, width, height))
    ix, iy, iw, ih = _ribbon_row_rect(probe, roi, "icon")
    gx, gy, gw, gh = _ribbon_row_rect(probe, roi, "glyphs")
    for dy in range(4, max(6, ih - 4), 4):
        for dx in range(4, max(6, iw - 10), 4):
            col = (220, 170, 80, 255) if ((dx + dy) // 4) % 2 == 0 else (60, 80, 140, 255)
            img[iy + dy:iy + dy + 2, ix + dx:ix + dx + 2] = col
    for cx in range(gx + 6, min(gx + gw - 10, gx + 220), 6):
        img[gy + 6:gy + max(8, gh - 6), cx:cx + 2] = (250, 248, 245, 255)
    return CaptureFrame(
        frame_id=frame_id,
        captured_at=BASE_NOW + timedelta(seconds=offset_s),
        width=width,
        height=height,
        payload=img.tobytes(),
        pixel_format="BGRA32",
        stride=width * 4,
        scene_rect=(0, 0, width, height),
        captured_monotonic=captured_monotonic,
    )


class _StubBannerOcr:
    """Configurable OCR stub simulating garbled/empty text, guest flags, and backlog vs full-variant retries."""

    def __init__(self) -> None:
        self.diagnostic = "stub-ocr"
        self.lines_on_primary: tuple[tuple[str, float], ...] = ()
        self.lines_on_full: tuple[tuple[str, float], ...] = ()
        self.upper_half = False
        self.subline_ink = False
        self.has_line2 = False
        self.calls: list[tuple[bool, int | None]] = []
        self._last_read_banner_upper_half = False
        self._last_read_banner_subline_ink = False
        self._last_read_banner_has_line2 = False
        self._last_read_banner_left_x_ratio = 0.25
        self._last_read_banner_box_geometry_checked = True

    def read_banner(self, _frame, _vision, _resolve, *, primary_only=False, max_variants=None):
        self.calls.append((bool(primary_only), max_variants))
        self._last_read_banner_upper_half = self.upper_half
        self._last_read_banner_subline_ink = self.subline_ink
        self._last_read_banner_has_line2 = self.has_line2
        lines = self.lines_on_primary if primary_only else self.lines_on_full
        top_text = lines[0][0] if lines else ""
        top_conf = lines[0][1] if lines else 0.0
        return OcrResult(
            texts={"catch_name": top_text} if top_text else {},
            confidence=top_conf,
            diagnostic="stub-ocr",
            field_confidence={"catch_name": top_conf} if top_text else {},
            lines={"catch_name": lines},
        )

    def read(self, frame, vision):
        return self.read_banner(frame, vision, None, primary_only=False, max_variants=3)


def _build_overlay_harness(
    db: LocalDatabase,
    history: OverlayHistory,
    adapter: LiveCatchPanelAdapter,
    *,
    orders_path: Path,
    clock_box: list[float],
) -> tuple[DesktopOverlay, OrderManager]:
    rec = CatchPanelRecognizer(db)
    act_rec = ActivityBannerRecognizer(db)
    adapter.identity_resolver = rec.resolve_catalog_id
    adapter.activity_identity_resolver = act_rec.resolve_catalog_id

    overlay = DesktopOverlay.__new__(DesktopOverlay)
    overlay.catch_panel_adapter = adapter
    overlay.catch_panel_recognizer = rec
    overlay.activity_banner_recognizer = act_rec
    overlay._clock = lambda: clock_box[0]
    overlay._ledger = ActivityLedger(BASE_NOW)
    overlay._history = history
    overlay._process_session = history.attach(
        9001, BASE_NOW, observed_at=BASE_NOW, monotonic=clock_box[0], process_token="icon-backup-test",
    )
    overlay._status_session_id = None
    overlay._active_uid = None
    overlay._gather_queue = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)
    overlay._fauna_queue = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)
    overlay._gather_burst = GatherBurstTracker(window_seconds=2.5, max_banners=3)
    overlay._render_queue = ActivityRenderQueue(burst_tracker=overlay._gather_burst, max_concurrent_banners=1)
    overlay._deferred_retry_queue = DeferredBannerRetryQueue(max_entries=8, ttl_seconds=4.0)
    overlay._accepted_slot_epochs = {}
    overlay._last_slot_commit = {}
    overlay._active_panel_key = None
    overlay._last_reconciled_ledger_version = None
    overlay._last_sample_backlog_pressure = False
    overlay._catch_retention = MagicMock()
    overlay._publish_notification = MagicMock()
    overlay._sync_detected_game_language = MagicMock()
    overlay._map_uid_from_local_event = MagicMock()
    overlay._save_hud_metrics = MagicMock()
    overlay._burst_dirty_from_headless = False

    order_mgr = OrderManager(OrderStore(orders_path))
    order_mgr.create_order_batch({"fish": 5}, order_count=1, start_immediately=True)
    overlay._order_manager = order_mgr
    overlay._on_accepted_activity = lambda ev: order_mgr.ingest_event(ev)

    def _persist(ev: ActivityEvent) -> bool:
        return history.record(
            overlay._process_session,
            ev,
            status_session_id=overlay._status_session_id,
            uid=overlay._active_uid,
        )

    overlay._persist_activity = _persist
    return overlay, order_mgr


class TestIconOnlyBackupAndBacklogReocr(unittest.TestCase):
    def test_icon_only_matcher_thresholds_and_margin_guards(self) -> None:
        matcher = CatalogIconMatcher(asset_root=None)
        v_wood = _unit_vec(0)
        v_fish = _unit_vec(1)
        v_close = (0.98 * v_wood + np.sqrt(1.0 - 0.98 ** 2) * _unit_vec(2)).astype(np.float32)

        matcher.register_catalog_pool({"wood:manh-go-vo": "Mảnh Gỗ Vỡ", "fish:demo": "Cá Demo"})
        matcher.register_descriptor("wood:manh-go-vo", v_wood)
        matcher.register_descriptor("fish:demo", v_fish)

        q_high = (0.95 * v_wood + np.sqrt(1.0 - 0.95 ** 2) * _unit_vec(3)).astype(np.float32)
        cid, sim, margin = matcher.match_icon_only(q_high)
        self.assertEqual(cid, "wood:manh-go-vo")
        self.assertGreaterEqual(sim, DEFAULT_ICON_ONLY_MIN_SIMILARITY)
        self.assertGreaterEqual(margin, DEFAULT_ICON_ONLY_MIN_MARGIN)

        q_low = (0.75 * v_wood + np.sqrt(1.0 - 0.75 ** 2) * _unit_vec(4)).astype(np.float32)
        cid_low, sim_low, _ = matcher.match_icon_only(q_low)
        self.assertIsNone(cid_low)
        self.assertLess(sim_low, DEFAULT_ICON_ONLY_MIN_SIMILARITY)

        matcher.register_catalog_pool({"wood:similar": "Gỗ Gần Giống"})
        matcher.register_descriptor("wood:similar", v_close)
        cid_amb, sim_amb, margin_amb = matcher.match_icon_only(v_wood)
        self.assertIsNone(cid_amb)
        self.assertGreaterEqual(sim_amb, DEFAULT_ICON_ONLY_MIN_SIMILARITY)
        self.assertLess(margin_amb, DEFAULT_ICON_ONLY_MIN_MARGIN)

    def test_shared_sha_catalog_icons_are_excluded_fail_closed(self) -> None:
        from collections import Counter
        from fishing_intelligence.assets import load_asset_manifest

        with LocalDatabase(PACKAGED_DB, read_only=True) as db:
            rec = CatchPanelRecognizer(db)
            act_rec = ActivityBannerRecognizer(db)
            pool = dict(rec.banner_catalog_names())
            pool.update(act_rec.banner_catalog_names())
            matcher = CatalogIconMatcher()
            matcher.register_catalog_pool(pool)
            unique_cids = set(matcher._unique_sha_pool_cids())

            manifest = load_asset_manifest(matcher._asset_root)
            self.assertIsInstance(manifest, dict)
            entity_icons = manifest.get("entity_icons") or {}
            assets = manifest.get("assets") or {}
            sha_by_cid: dict[str, str] = {}
            for cid in pool:
                ak = entity_icons.get(cid)
                ent = assets.get(ak) if isinstance(ak, str) else None
                if isinstance(ent, dict) and ent.get("kind") == "icon":
                    sha = str(ent.get("sha256") or ent.get("filename") or "")
                    if sha:
                        sha_by_cid[cid] = sha
            sha_counts = Counter(sha_by_cid.values())
            shared_cids = {cid for cid, sha in sha_by_cid.items() if sha_counts[sha] > 1}
            self.assertTrue(unique_cids, "Expected unique-SHA catalog icons in packaged manifest")
            self.assertTrue(
                unique_cids.isdisjoint(shared_cids),
                f"Shared-SHA icons must NEVER enter icon-only pool: {unique_cids & shared_cids}",
            )

    def test_zero_text_unique_icon_backup_flows_through_ledger_outbox_status_and_orders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orders_path = Path(tmp) / "orders.json"
            with LocalDatabase(PACKAGED_DB, read_only=True) as db, OverlayHistory(":memory:") as history:
                rec = CatchPanelRecognizer(db)
                fish_names = rec.banner_catalog_names()
                fish_cid, fish_name = next(iter(fish_names.items()))

                matcher = CatalogIconMatcher(asset_root=None)
                v_target = _unit_vec(5)
                v_other = _unit_vec(6)
                matcher.register_catalog_pool({fish_cid: fish_name, "wood:manh-go-vo": "Mảnh Gỗ Vỡ"})
                matcher.register_descriptor(fish_cid, v_target)
                matcher.register_descriptor("wood:manh-go-vo", v_other)
                matcher.extract_live_signature = lambda _f, _r: v_target

                ocr = _StubBannerOcr()
                ocr.lines_on_primary = (("Ca Chp", 0.42),)
                ocr.lines_on_full = (("Ca Chp", 0.42),)

                roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))
                adapter = LiveCatchPanelAdapter(
                    MagicMock(), (roi,), ocr=ocr, icon_matcher=matcher, overlay_sampling=True, local_name="Hero",
                )
                adapter._icon_pool_registered = True
                adapter._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")

                clock = [100.0]
                overlay, order_mgr = _build_overlay_harness(db, history, adapter, orders_path=orders_path, clock_box=clock)
                frame1 = _make_bgra_banner_frame("win-1", captured_monotonic=100.0, offset_s=0.0)
                panels1 = adapter.observe_many(frame1, gameplay_hud_verified=True, backlog_pressure=False)
                self.assertFalse(any(p.panel_visible for p in panels1))
                self.assertEqual(adapter.diagnostics["icon_backups"], 0)

                frame2 = _make_bgra_banner_frame("win-2", captured_monotonic=100.1, offset_s=0.1)
                panels = adapter.observe_many(frame2, gameplay_hud_verified=True, backlog_pressure=False)
                self.assertEqual(len(panels), 1)
                panel = panels[0]
                self.assertTrue(panel.panel_visible)
                self.assertEqual(panel.ownership, PanelOwnership.LOCAL_PLAYER)
                self.assertEqual(panel.signal_evidence.get("match_source"), "icon_backup")
                self.assertEqual(adapter.diagnostics["icon_backups"], 1)

                ev = overlay._recognize_activity(panel)
                self.assertIsNotNone(ev)
                self.assertEqual(ev.canonical_id, fish_cid)
                self.assertEqual(ev.source, "Banner · Icon Backup")
                self.assertEqual(ev.signal_evidence.get("match_source"), "icon_backup")

                self.assertTrue(
                    overlay._ledger.advance_frame(panel.frame_id, panel.captured_at, panel.captured_monotonic)
                )
                self.assertTrue(overlay._ledger.record(ev, overlay._persist_activity))
                overlay._on_accepted_activity(ev)
                overlay.reconcile_status_from_ledger(force=True)

                self.assertFalse(overlay._ledger.record(ev, overlay._persist_activity))
                self.assertEqual(overlay._ledger.counts["fish"], 1)
                self.assertEqual(history.pending_render_count(overlay._process_session.session_id), 1)
                self.assertEqual(order_mgr.active_order.counts["fish"], 1)

    def test_guest_banners_with_exact_catalog_icon_still_reject_fail_closed(self) -> None:
        with LocalDatabase(PACKAGED_DB, read_only=True) as db:
            rec = CatchPanelRecognizer(db)
            act_rec = ActivityBannerRecognizer(db)
            matcher = CatalogIconMatcher(asset_root=None)
            v_wood = _unit_vec(7)
            matcher.register_catalog_pool({"wood:manh-go-vo": "Mảnh Gỗ Vỡ"})
            matcher.register_descriptor("wood:manh-go-vo", v_wood)
            matcher.extract_live_signature = lambda _f, _r: v_wood

            roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))

            for mode in ("subline", "upper_half", "line2", "foreign_actor"):
                ocr = _StubBannerOcr()
                if mode == "subline":
                    ocr.subline_ink = True
                elif mode == "upper_half":
                    ocr.upper_half = True
                elif mode == "line2":
                    ocr.has_line2 = True
                elif mode == "foreign_actor":
                    ocr.lines_on_full = (("GuestTwo", 0.93),)
                    ocr.lines_on_primary = (("GuestTwo", 0.93),)

                adapter = LiveCatchPanelAdapter(
                    MagicMock(),
                    (roi,),
                    ocr=ocr,
                    icon_matcher=matcher,
                    identity_resolver=rec.resolve_catalog_id,
                    activity_identity_resolver=act_rec.resolve_catalog_id,
                    overlay_sampling=True,
                    local_name="Hero",
                    foreign_names=("GuestTwo",),
                )
                adapter._icon_pool_registered = True
                adapter._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")

                frame = _make_bgra_banner_frame(f"guest-{mode}", captured_monotonic=200.0)
                panels = adapter.observe_many(frame, gameplay_hud_verified=True, backlog_pressure=False)
                for p in panels:
                    self.assertNotEqual(
                        p.ownership,
                        PanelOwnership.LOCAL_PLAYER,
                        f"Guest banner ({mode}) must NEVER be admitted via icon-only backup!",
                    )
                self.assertEqual(adapter.diagnostics["icon_backups"], 0)

    def test_backlog_pressure_miss_buffered_reocr_promotes_once_and_skips_already_accepted_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orders_path = Path(tmp) / "orders.json"
            with LocalDatabase(PACKAGED_DB, read_only=True) as db, OverlayHistory(":memory:") as history:
                ocr = _StubBannerOcr()
                ocr.lines_on_primary = (("...", 0.35),)
                ocr.lines_on_full = (("Mảnh Gỗ Vỡ", 0.96),)

                roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))
                adapter = LiveCatchPanelAdapter(
                    MagicMock(), (roi,), ocr=ocr, icon_matcher=None, overlay_sampling=True, local_name="Hero",
                )
                adapter._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")

                clock = [300.0]
                overlay, _order_mgr = _build_overlay_harness(db, history, adapter, orders_path=orders_path, clock_box=clock)
                overlay._gather_queue.observe_stack(
                    ("flowers:adonis-bang-trang",),
                    slot_epochs=(1,),
                    slot_names=("activity_banner_row_1",),
                    now=299.5,
                )
                prev_stack_before = overlay._gather_queue._prev_stack

                frame = _make_bgra_banner_frame("backlog-1", captured_monotonic=300.0)
                panels = adapter.observe_many(frame, gameplay_hud_verified=True, backlog_pressure=True)
                self.assertFalse(any(p.panel_visible for p in panels))
                staged = adapter.drain_deferred_crops()
                self.assertEqual(len(staged), 1)
                self.assertEqual(staged[0].reason, "backlog_pressure")
                self.assertEqual(staged[0].crop_frame.width, 667)
                self.assertEqual(staged[0].crop_frame.height, 100)

                qid = history.record_uncertain(
                    overlay._process_session,
                    frame_id=staged[0].frame_id,
                    occurred_at=frame.captured_at,
                    reason="backlog_pressure",
                    ocr_text="...",
                    ocr_confidence=0.35,
                    ownership="unknown",
                    anchor_name="activity_banner_row_1",
                    roi=(0, 854, 667, 100),
                    status_session_id=overlay._status_session_id,
                )
                self.assertIsNotNone(qid)
                overlay._deferred_retry_queue.enqueue(staged[0], clock[0])
                self.assertTrue(overlay._deferred_retry_queue.attach_uncertain_queue_id(staged[0].frame_id, qid))

                overlay._ledger.advance_frame(
                    "newer-live-frame",
                    BASE_NOW + timedelta(seconds=0.6),
                    300.6,
                )

                clock[0] = 300.6
                promoted = overlay._process_deferred_banner_retries(now=clock[0], draw=True)
                self.assertTrue(promoted)
                self.assertEqual(overlay._ledger.counts["gather_wood"], 1)
                overlay.reconcile_status_from_ledger(force=True)
                self.assertEqual(overlay._ledger.counts["gather_wood"], 1)
                self.assertEqual(history.pending_uncertain_count(overlay._process_session.session_id), 0)
                self.assertEqual(history.pending_render_count(overlay._process_session.session_id), 1)
                self.assertEqual(adapter.diagnostics["deferred_promotions"], 1)
                self.assertEqual(overlay._gather_queue._prev_stack, prev_stack_before)

                direct_crop = DeferredBannerCrop(
                    frame_id="backlog-2-direct|activity_banner_row_1",
                    captured_at=BASE_NOW + timedelta(seconds=1.0),
                    captured_monotonic=301.5,
                    enqueued_at=301.5,
                    anchor_name="activity_banner_row_1",
                    source_roi=(0, 854, 667, 100),
                    frame_size=(2560, 1600),
                    viewport=(0, 0, 2560, 1600),
                    name_roi_rel=staged[0].name_roi_rel,
                    crop_frame=staged[0].crop_frame,
                    slot_epoch=(staged[0].slot_epoch or 0) + 1,
                    reason="backlog_pressure",
                    uncertain_queue_id=None,
                )
                overlay._ledger.advance_frame(
                    "newer-live-frame-2",
                    BASE_NOW + timedelta(seconds=2.0),
                    302.0,
                )
                overlay._deferred_retry_queue.enqueue(direct_crop, 301.5)
                self.assertTrue(overlay._process_deferred_banner_retries(now=302.0, draw=True))
                self.assertEqual(overlay._ledger.counts["gather_wood"], 2)
                overlay.reconcile_status_from_ledger(force=True)
                self.assertEqual(overlay._ledger.counts["gather_wood"], 2)
                self.assertEqual(history.pending_render_count(overlay._process_session.session_id), 2)

                dup_crop = DeferredBannerCrop(
                    frame_id="backlog-2-dup|activity_banner_row_1",
                    captured_at=BASE_NOW + timedelta(seconds=1.1),
                    captured_monotonic=301.6,
                    enqueued_at=302.0,
                    anchor_name="activity_banner_row_1",
                    source_roi=(0, 854, 667, 100),
                    frame_size=(2560, 1600),
                    viewport=(0, 0, 2560, 1600),
                    name_roi_rel=staged[0].name_roi_rel,
                    crop_frame=staged[0].crop_frame,
                    slot_epoch=(staged[0].slot_epoch or 0) + 1,
                    reason="backlog_pressure",
                )
                overlay._deferred_retry_queue.enqueue(dup_crop, 302.0)
                promoted_dup = overlay._process_deferred_banner_retries(now=302.2, draw=True)
                self.assertFalse(promoted_dup)
                self.assertEqual(overlay._ledger.counts["gather_wood"], 2)
                self.assertGreaterEqual(overlay._deferred_retry_queue.skipped_already_accepted, 1)

    def test_deferred_retry_queue_enforces_hard_capacity_cap_and_ttl_eviction(self) -> None:
        q = DeferredBannerRetryQueue(max_entries=8, ttl_seconds=4.0)
        dummy_crop = CaptureFrame("c", BASE_NOW, 16, 16, bytes(16 * 16 * 4), "BGRA32", 64)
        for i in range(20):
            q.enqueue(
                DeferredBannerCrop(
                    frame_id=f"miss-{i}|activity_banner_row_1",
                    captured_at=BASE_NOW + timedelta(milliseconds=50 * i),
                    captured_monotonic=10.0 + 0.05 * i,
                    enqueued_at=10.0 + 0.05 * i,
                    anchor_name="activity_banner_row_1",
                    source_roi=(0, 854, 667, 100),
                    frame_size=(2560, 1600),
                    viewport=(0, 0, 2560, 1600),
                    name_roi_rel=(0, 0, 16, 16),
                    crop_frame=dummy_crop,
                    slot_epoch=i + 1,
                    reason="backlog_pressure",
                ),
                now=10.0 + 0.05 * i,
            )
        self.assertEqual(len(q), 8)
        self.assertEqual(q.evicted_capacity, 12)

        expired = q.evict_expired(now=16.0)
        self.assertEqual(len(expired), 8)
        self.assertEqual(len(q), 0)
        self.assertEqual(q.evicted_expired, 8)

    def test_false_fiddler_crab_icon_backup_rejected_fail_closed_while_real_local_banner_passes(self) -> None:
        crab_cid = "gameta::petit-planet:vi:shore-creatures:calling-fiddler-crab"
        crab_name = "Dã Tràng Xấu Xí"
        with tempfile.TemporaryDirectory() as tmp:
            orders_path = Path(tmp) / "orders.json"
            with LocalDatabase(PACKAGED_DB, read_only=True) as db, OverlayHistory(":memory:") as history:
                rec = CatchPanelRecognizer(db)
                act_rec = ActivityBannerRecognizer(db)
                v_crab = _unit_vec(11)
                v_other = _unit_vec(12)
                matcher = CatalogIconMatcher(asset_root=None)
                matcher.register_catalog_pool({crab_cid: crab_name, "wood:manh-go-vo": "Mảnh Gỗ Vỡ"})
                matcher.register_descriptor(crab_cid, v_crab)
                matcher.register_descriptor("wood:manh-go-vo", v_other)

                v_borderline = (0.8934 * v_crab + np.sqrt(1.0 - 0.8934 ** 2) * _unit_vec(13)).astype(np.float32)
                cid_b, sim_b, _ = matcher.match_icon_only(v_borderline)
                self.assertIsNone(cid_b)
                self.assertLess(sim_b, DEFAULT_ICON_ONLY_MIN_SIMILARITY)

                matcher.extract_live_signature = lambda _f, _r: v_crab
                roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))

                for bad_lines in ((), (("#", 0.55),), (("=#°", 0.60),)):
                    ocr = _StubBannerOcr()
                    ocr.lines_on_primary = bad_lines
                    ocr.lines_on_full = bad_lines
                    adapter = LiveCatchPanelAdapter(
                        MagicMock(), (roi,), ocr=ocr, icon_matcher=matcher,
                        identity_resolver=rec.resolve_catalog_id,
                        activity_identity_resolver=act_rec.resolve_catalog_id,
                        overlay_sampling=True, local_name="Hero",
                    )
                    adapter._icon_pool_registered = True
                    adapter._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")
                    for idx in range(3):
                        fr = _make_bgra_banner_frame(f"empty-{idx}", captured_monotonic=400.0 + 0.1 * idx, offset_s=0.1 * idx)
                        ps = adapter.observe_many(fr, gameplay_hud_verified=True, backlog_pressure=False)
                        self.assertFalse(any(p.panel_visible for p in ps))
                    self.assertEqual(adapter.diagnostics["icon_backups"], 0)

                ocr_backlog = _StubBannerOcr()
                ocr_backlog.lines_on_primary = (("Da Trng", 0.45),)
                ocr_backlog.lines_on_full = (("Da Trng", 0.45),)
                adapter_bl = LiveCatchPanelAdapter(
                    MagicMock(), (roi,), ocr=ocr_backlog, icon_matcher=matcher,
                    identity_resolver=rec.resolve_catalog_id,
                    activity_identity_resolver=act_rec.resolve_catalog_id,
                    overlay_sampling=True, local_name="Hero",
                )
                adapter_bl._icon_pool_registered = True
                adapter_bl._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")
                for idx in range(3):
                    fr = _make_bgra_banner_frame(f"bl-{idx}", captured_monotonic=450.0 + 0.1 * idx, offset_s=0.1 * idx)
                    ps = adapter_bl.observe_many(fr, gameplay_hud_verified=True, backlog_pressure=True)
                    self.assertFalse(any(p.panel_visible for p in ps))
                self.assertEqual(adapter_bl.diagnostics["icon_backups"], 0)

                bright_img = np.full((1600, 2560, 4), (165, 162, 158, 255), dtype=np.uint8)
                bright_img[854:954, 0:667] = (155, 152, 146, 255)
                for cx in range(104, 320, 6):
                    bright_img[882:930, cx:cx + 2] = (242, 240, 236, 255)
                bright_frame = CaptureFrame(
                    frame_id="bright-snow-tree",
                    captured_at=BASE_NOW,
                    width=2560,
                    height=1600,
                    payload=bright_img.tobytes(),
                    pixel_format="BGRA32",
                    stride=2560 * 4,
                    scene_rect=(0, 0, 2560, 1600),
                    captured_monotonic=460.0,
                )
                ocr_snow = _StubBannerOcr()
                ocr_snow.lines_on_primary = (("Da Trng", 0.45),)
                ocr_snow.lines_on_full = (("Da Trng", 0.45),)
                adapter_snow = LiveCatchPanelAdapter(
                    MagicMock(), (roi,), ocr=ocr_snow, icon_matcher=matcher,
                    identity_resolver=rec.resolve_catalog_id,
                    activity_identity_resolver=act_rec.resolve_catalog_id,
                    overlay_sampling=True, local_name="Hero",
                )
                adapter_snow._icon_pool_registered = True
                adapter_snow._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")
                self.assertFalse(any(p.panel_visible for p in adapter_snow.observe_many(bright_frame, gameplay_hud_verified=True, backlog_pressure=False)))
                self.assertEqual(adapter_snow.diagnostics["icon_backups"], 0)

                ocr_empty_def = _StubBannerOcr()
                adapter_def = LiveCatchPanelAdapter(
                    MagicMock(), (roi,), ocr=ocr_empty_def, icon_matcher=matcher,
                    identity_resolver=rec.resolve_catalog_id,
                    activity_identity_resolver=act_rec.resolve_catalog_id,
                    overlay_sampling=True, local_name="Hero",
                )
                adapter_def._icon_pool_registered = True
                crop_bgra = np.full((100, 667, 4), (52, 46, 40, 255), dtype=np.uint8)
                deferred_empty = DeferredBannerCrop(
                    frame_id="def-empty|activity_banner_row_1",
                    captured_at=BASE_NOW,
                    captured_monotonic=470.0,
                    enqueued_at=470.0,
                    anchor_name="activity_banner_row_1",
                    source_roi=(0, 854, 667, 100),
                    frame_size=(2560, 1600),
                    viewport=(0, 0, 2560, 1600),
                    name_roi_rel=(96, 0, 571, 100),
                    crop_frame=CaptureFrame("c", BASE_NOW, 667, 100, crop_bgra.tobytes(), "BGRA32", 667 * 4),
                    slot_epoch=1,
                    live_icon_vec=v_crab,
                    reason="backlog_pressure",
                )
                self.assertIsNone(adapter_def.recheck_deferred_crop(deferred_empty))

                ocr_real = _StubBannerOcr()
                ocr_real.lines_on_primary = ((crab_name, 0.96),)
                ocr_real.lines_on_full = ((crab_name, 0.96),)
                adapter_real = LiveCatchPanelAdapter(
                    MagicMock(), (roi,), ocr=ocr_real, icon_matcher=matcher, overlay_sampling=True, local_name="Hero",
                )
                adapter_real._icon_pool_registered = True
                adapter_real._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")
                clock = [500.0]
                overlay, _ = _build_overlay_harness(db, history, adapter_real, orders_path=orders_path, clock_box=clock)
                real_frame = _make_bgra_banner_frame("real-crab-1", captured_monotonic=500.0, offset_s=0.0)
                real_panels = adapter_real.observe_many(real_frame, gameplay_hud_verified=True, backlog_pressure=False)
                self.assertEqual(len(real_panels), 1)
                self.assertTrue(real_panels[0].panel_visible)
                self.assertEqual(real_panels[0].ownership, PanelOwnership.LOCAL_PLAYER)
                ev = overlay._recognize_activity(real_panels[0])
                self.assertIsNotNone(ev)
                self.assertEqual(ev.canonical_id, crab_cid)
                self.assertEqual(ev.name, crab_name)


if __name__ == "__main__":
    unittest.main()
