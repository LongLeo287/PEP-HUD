# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression tests for 02:07 Mảnh Gỗ Vỡ burst recovery and 02:11 Adonis burst/ping-pong fixes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import MagicMock

import numpy as np

from fishing_intelligence.activity import (
    ActivityEvent,
    ActivityRenderQueue,
    BannerStackQueueTracker,
    GatherBurstTracker,
)
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.live import CaptureFrame, LiveCatchPanelAdapter

BASE_NOW = datetime(2026, 12, 26, 19, 7, 11, tzinfo=timezone.utc)


def _gather_event(
    cid: str,
    name: str,
    *,
    category: str = "wood",
    offset_s: float = 0.0,
    frame_id: str = "f1",
    banner_id: str = "b1",
    quantity: int | None = None,
) -> ActivityEvent:
    return ActivityEvent(
        event_type="gather",
        category=category,
        canonical_id=cid,
        name=name,
        occurred_at=BASE_NOW + timedelta(seconds=offset_s),
        frame_id=frame_id,
        confidence=0.92,
        ownership="local_player",
        ownership_evidence="single-line local gather ribbon on gameplay HUD in ROI (0, 854, 667, 100)",
        source="Banner · OCR tên vật phẩm",
        catalog_status="community",
        quantity=quantity,
        banner_id=banner_id,
    )


def _dummy_adapter() -> LiveCatchPanelAdapter:
    adapter = LiveCatchPanelAdapter.__new__(LiveCatchPanelAdapter)
    adapter.ownership = PanelOwnership.UNKNOWN
    adapter.ownership_evidence = None
    adapter.ownership_resolver = None
    adapter.local_name = "LocalHero"
    adapter.foreign_names = {"Choco", "GuestTwo"}
    adapter._primary_actor = MagicMock()
    adapter._cached_primary_actor = lambda _f, _r: (
        PanelOwnership.UNKNOWN,
        "ownership anchor below 80% confidence",
    )
    adapter._slot_ink_telemetry = {}
    adapter._slot_epochs = {}
    adapter._slot_shifted_from_saturated = {}
    adapter._prev_local_ribbons = {}
    return adapter


def _dummy_frame(fid: str = "f-1277") -> CaptureFrame:
    return CaptureFrame(
        frame_id=fid,
        captured_at=BASE_NOW,
        width=2560,
        height=1600,
        captured_monotonic=100.0,
    )


class TestFixAIconVerifiedDiacriticAndGuestSafety(unittest.TestCase):
    def test_vowel_repaired_manh_go_vo_with_verified_icon_accepts_at_078(self) -> None:
        adapter = _dummy_adapter()
        frame = _dummy_frame("f-1277")
        rect = (0, 954, 667, 100)

        # With verified real circular icon -> accepts at 0.78 (>= 0.72)
        own_ok, ev_ok = adapter._result_owner(
            frame,
            rect,
            "activity_banner_row_2",
            (),
            ribbon=True,
            action=None,
            gather_row=True,
            catalog_row=True,
            ocr_confidence=0.7819,
            gameplay_hud_verified=True,
            vowel_repaired=True,
            icon_verified=True,
            has_line2_actor=False,
        )
        self.assertEqual(own_ok, PanelOwnership.LOCAL_PLAYER)
        self.assertIn("single-line local gather ribbon", ev_ok or "")

        # Without icon verification -> stays fail-closed (< 0.85)
        own_no, _ev_no = adapter._result_owner(
            frame,
            rect,
            "activity_banner_row_2",
            (),
            ribbon=True,
            action=None,
            gather_row=True,
            catalog_row=True,
            ocr_confidence=0.7819,
            gameplay_hud_verified=True,
            vowel_repaired=True,
            icon_verified=False,
            has_line2_actor=False,
        )
        self.assertEqual(own_no, PanelOwnership.UNKNOWN)

    def test_snow_low_conf_noise_filtered_when_icon_verified_but_real_guests_fail_closed(self) -> None:
        adapter = _dummy_adapter()
        frame = _dummy_frame("f-1280")
        rect = (0, 854, 667, 100)

        # Bright-snow sub-0.80 noise fragment on strictly 1-line icon-verified local ribbon -> accepted
        own_snow, _ = adapter._result_owner(
            frame,
            rect,
            "activity_banner_row_1",
            (("s", 0.54),),
            ribbon=True,
            action=None,
            gather_row=True,
            catalog_row=True,
            ocr_confidence=0.8190,
            gameplay_hud_verified=True,
            vowel_repaired=True,
            icon_verified=True,
            has_line2_actor=False,
        )
        self.assertEqual(own_snow, PanelOwnership.LOCAL_PLAYER)

        # Real guest banner with subline_guest_layout -> STILL FOREIGN_PLAYER even if icon_verified=True
        own_sub, _ = adapter._result_owner(
            frame,
            rect,
            "activity_banner_row_1",
            (),
            ribbon=True,
            action=None,
            gather_row=True,
            catalog_row=True,
            subline_guest_layout=True,
            ocr_confidence=0.95,
            gameplay_hud_verified=True,
            vowel_repaired=False,
            icon_verified=True,
            has_line2_actor=False,
        )
        self.assertEqual(own_sub, PanelOwnership.FOREIGN_PLAYER)

        # Real guest banner with upper_half_guest_layout -> STILL UNKNOWN even if icon_verified=True
        own_up, _ = adapter._result_owner(
            frame,
            rect,
            "activity_banner_row_1",
            (),
            ribbon=True,
            action=None,
            gather_row=True,
            catalog_row=True,
            upper_half_guest_layout=True,
            ocr_confidence=0.95,
            gameplay_hud_verified=True,
            vowel_repaired=False,
            icon_verified=True,
            has_line2_actor=False,
        )
        self.assertEqual(own_up, PanelOwnership.UNKNOWN)

        # Real guest banner with Line-2 low-conf actor -> STILL UNKNOWN (never filtered)
        own_l2, _ = adapter._result_owner(
            frame,
            rect,
            "activity_banner_row_1",
            (("abc", 0.62),),
            ribbon=True,
            action=None,
            gather_row=True,
            catalog_row=True,
            ocr_confidence=0.95,
            gameplay_hud_verified=True,
            vowel_repaired=False,
            icon_verified=True,
            has_line2_actor=True,
        )
        self.assertEqual(own_l2, PanelOwnership.UNKNOWN)

        # Explicit foreign actor -> STILL FOREIGN_PLAYER
        own_for, _ = adapter._result_owner(
            frame,
            rect,
            "activity_banner_row_1",
            (("Choco", 0.91),),
            ribbon=True,
            action=None,
            gather_row=True,
            catalog_row=True,
            ocr_confidence=0.95,
            gameplay_hud_verified=True,
            vowel_repaired=False,
            icon_verified=True,
            has_line2_actor=False,
        )
        self.assertEqual(own_for, PanelOwnership.FOREIGN_PLAYER)


class TestFixBShiftEpochRecoveryAndPingPongDedup(unittest.TestCase):
    def test_sticky_saturated_pulse_survives_unknown_frames_and_recovers_3rd_wood_on_shrink(self) -> None:
        adapter = _dummy_adapter()
        slot = "activity_banner_row_1"
        # Initialize settled slot at t=10.0 on saturated stack
        mask_settled = np.zeros((40, 200), dtype=bool)
        mask_settled[14:26, 20:140] = True
        adapter._slot_ink_telemetry[slot] = {
            "present": True,
            "resting_x_max": 140,
            "resting_y": 20.0,
            "resting_ink": int(mask_settled.sum()),
            "resting_mask": mask_settled.copy(),
            "pulse_armed": False,
            "pulse_saturated": False,
            "pulse_reasons": set(),
            "last_epoch_at": 10.0,
            "last_committed_cid": "wood:manh-go-vo",
            "last_seen_y": 20.0,
            "last_seen_count": int(mask_settled.sum()),
            "last_seen_mono": 10.0,
        }
        adapter._slot_epochs[slot] = 5
        adapter._prev_local_ribbons = {
            "activity_banner_row_1": "wood:manh-go-vo",
            "activity_banner_row_2": "wood:manh-go-vo",
        }

        # Frame 1277 (t=10.6): 3rd Mảnh Gỗ Vỡ shifts in -> pulse armed while saturated,
        # but ownership is UNKNOWN so _commit_slot_epoch is NOT called.
        mask_slide = np.zeros((40, 200), dtype=bool)
        mask_slide[14:26, 5:110] = True
        armed, _ = adapter._inspect_slot_ink_pulse(
            slot, mask_slide, (0, 854, 667, 100), sliding_edge=True, monotonic=10.6,
        )
        self.assertTrue(armed)
        self.assertTrue(adapter._slot_ink_telemetry[slot]["pulse_saturated"])

        # Frame 1280 (t=11.0): banner has now stabilized, still UNKNOWN ownership ->
        # sticky pulse_armed and pulse_saturated MUST NOT be wiped out!
        armed2, metrics_settled = adapter._inspect_slot_ink_pulse(
            slot, mask_settled, (0, 854, 667, 100), sliding_edge=False, monotonic=11.0,
        )
        self.assertTrue(armed2)
        self.assertTrue(adapter._slot_ink_telemetry[slot]["pulse_saturated"])

        # Frame 1281 (t=11.2): row_2 has faded out (saturated_stack=False now),
        # row_1 finally passes ownership -> _commit_slot_epoch bumps epoch 5 -> 6
        # and records saturated_shift_epochs[slot] == 6!
        adapter._prev_local_ribbons = {"activity_banner_row_1": "wood:manh-go-vo"}
        adapter._commit_slot_epoch(
            slot,
            metrics_settled,
            sliding_edge=False,
            monotonic=11.2,
            canonical_id="wood:manh-go-vo",
            saturated_stack=False,
        )
        self.assertEqual(adapter._slot_epochs[slot], 6)
        self.assertEqual(adapter._slot_shifted_from_saturated.get(slot), 6)

        # Now verify BannerStackQueueTracker emits exact 3/3 (not 2/3), while
        # plain [A, A] -> [A] fade-out with NO shift pulse still emits 0!
        q = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)
        # Pickup #1 + #2
        a1 = q.observe_stack(
            ("wood:manh-go-vo",),
            slot_epochs=(2,),
            slot_names=("activity_banner_row_2",),
            now=10.0,
        )
        a2 = q.observe_stack(
            ("wood:manh-go-vo", "wood:manh-go-vo"),
            slot_epochs=(5, 2),
            slot_names=("activity_banner_row_1", "activity_banner_row_2"),
            now=10.1,
        )
        self.assertEqual(len(a1) + len(a2), 2)

        # Frame 1281 recovery: [A, A] -> [A] WITH saturated_shift_slots={'activity_banner_row_1'}
        a3 = q.observe_stack(
            ("wood:manh-go-vo",),
            slot_epochs=(6,),
            slot_names=("activity_banner_row_1",),
            now=11.2,
            saturated_shift_slots={"activity_banner_row_1"},
        )
        self.assertEqual(len(a3), 1)

        # Control: plain [A, A] -> [A] fade-out with NO saturated_shift_slots MUST emit 0!
        q2 = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)
        q2.observe_stack(
            ("wood:manh-go-vo", "wood:manh-go-vo"),
            slot_epochs=(5, 2),
            slot_names=("activity_banner_row_1", "activity_banner_row_2"),
            now=20.0,
        )
        fade_out = q2.observe_stack(
            ("wood:manh-go-vo",),
            slot_epochs=(6,),
            slot_names=("activity_banner_row_1",),
            now=21.2,
            saturated_shift_slots=None,
        )
        self.assertEqual(fade_out, [])

    def test_slot_alternation_ping_pong_never_double_counts_co_dai_or_adonis(self) -> None:
        """Reproduce live 02:10:54-55 frames 1990->1994->1995->1996 (307ms ping-pong)."""
        q = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)
        emitted: list[str] = []

        # Frame 1990 (t=0.000): row_1 = Cỏ Dại -> +1 Cỏ Dại
        for idx, _occ in q.observe_stack(
            ("weed:wildgrass",),
            slot_epochs=(2,),
            slot_names=("activity_banner_row_1",),
            now=100.000,
        ):
            emitted.append("weed:wildgrass")

        # Frame 1992 (t=0.420): row_1 still Cỏ Dại -> +0
        self.assertEqual(
            q.observe_stack(
                ("weed:wildgrass",),
                slot_epochs=(2,),
                slot_names=("activity_banner_row_1",),
                now=100.420,
            ),
            [],
        )

        # Frame 1994 (t=0.614): row_1 held on settle_wait; only row_2 = Adonis emitted -> +1 Adonis
        for _idx, _occ in q.observe_stack(
            ("flowers:adonis-bang-trang",),
            slot_epochs=(1,),
            slot_names=("activity_banner_row_2",),
            now=100.614,
        ):
            emitted.append("flowers:adonis-bang-trang")

        # Frame 1995 (t=0.824, +210ms): row_1 = Cỏ Dại reappears alone while row_2 scrolls -> MUST be +0!
        r_1995 = q.observe_stack(
            ("weed:wildgrass",),
            slot_epochs=(3,),
            slot_names=("activity_banner_row_1",),
            now=100.824,
        )
        self.assertEqual(r_1995, [])

        # Frame 1996 (t=0.921, +97ms): same Adonis lands in row_1 -> MUST be +0!
        r_1996 = q.observe_stack(
            ("flowers:adonis-bang-trang",),
            slot_epochs=(3,),
            slot_names=("activity_banner_row_1",),
            now=100.921,
        )
        self.assertEqual(r_1996, [])

        self.assertEqual(emitted, ["weed:wildgrass", "flowers:adonis-bang-trang"])


class TestFixCGatherBurstBoundedWindowAndCap(unittest.TestCase):
    def test_burst_evicts_older_than_window_and_caps_strictly_to_3_recent_banners(self) -> None:
        tracker = GatherBurstTracker(window_seconds=2.5, max_banners=3)

        # Replicate live 02:10:52-55 timeline: Vỏ Sò Vỡ at t=0.0, Cỏ Dại at t=1.955,
        # Adonis at t=2.57 (Vỏ Sò Vỡ is now 2.57s > 2.5s old -> MUST be evicted!).
        e1 = _gather_event("shells:vo-so-vo", "Vỏ Sò Vỡ", category="shell", offset_s=0.0, frame_id="f1", banner_id="b1")
        e2 = _gather_event("weed:wildgrass", "Cỏ Dại", category="weed", offset_s=1.955, frame_id="f2", banner_id="b2")
        e3 = _gather_event("flowers:adonis-bang-trang", "Adonis Băng Trắng", category="flower", offset_s=2.570, frame_id="f3", banner_id="b3")

        s1 = tracker.record(e1, 100.000)
        self.assertEqual(s1.latest_count, 1)
        s2 = tracker.record(e2, 101.955)
        self.assertEqual(s2.other_items, (("Vỏ Sò Vỡ", 1),))
        s3 = tracker.record(e3, 102.570)
        # Vỏ Sò Vỡ aged past 2.5s -> strictly evicted!
        self.assertEqual(s3.latest_name, "Adonis Băng Trắng")
        self.assertEqual(s3.latest_count, 1)
        self.assertEqual(s3.other_items, (("Cỏ Dại", 1),))
        self.assertNotIn("Vỏ Sò Vỡ", s3.summary_line or "")

        # 5 rapid banners within 1.0s -> strictly capped to the 3 most recent banners!
        tracker2 = GatherBurstTracker(window_seconds=2.5, max_banners=3)
        seq = [
            _gather_event("shells:vo-so-vo", "Vỏ Sò Vỡ", category="shell", frame_id="g1", banner_id="gb1"),
            _gather_event("weed:wildgrass", "Cỏ Dại", category="weed", frame_id="g2", banner_id="gb2"),
            _gather_event("wood:manh-go-vo", "Mảnh Gỗ Vỡ", category="wood", frame_id="g3", banner_id="gb3"),
            _gather_event("wood:manh-go-vo", "Mảnh Gỗ Vỡ", category="wood", frame_id="g4", banner_id="gb4"),
            _gather_event("wood:manh-go-vo", "Mảnh Gỗ Vỡ", category="wood", frame_id="g5", banner_id="gb5"),
        ]
        last = None
        for idx, ev in enumerate(seq):
            last = tracker2.record(ev, 200.0 + idx * 0.2)
        self.assertIsNotNone(last)
        # Only the 3 most recent banners (all Mảnh Gỗ Vỡ) remain -> ×3, zero older items!
        self.assertEqual(last.latest_name, "Mảnh Gỗ Vỡ")
        self.assertEqual(last.latest_count, 3)
        self.assertEqual(last.other_items, ())
        self.assertIsNone(last.summary_line)

        # 4th consecutive same item still caps Activity Overlay burst display at ×3 (1-3 recent banners)
        ev6 = _gather_event("wood:manh-go-vo", "Mảnh Gỗ Vỡ", category="wood", frame_id="g6", banner_id="gb6")
        s6 = tracker2.record(ev6, 201.0)
        self.assertEqual(s6.latest_count, 3)

    def test_clear_resets_burst_so_vanished_banner_never_bleeds_into_next_pickup(self) -> None:
        tracker = GatherBurstTracker(window_seconds=2.5, max_banners=3)
        e1 = _gather_event("shells:vo-so-vo", "Vỏ Sò Vỡ", category="shell", frame_id="v1", banner_id="vb1")
        tracker.record(e1, 300.0)
        # Banners vanish off-screen -> overlay calls clear()
        tracker.clear()
        e2 = _gather_event("weed:wildgrass", "Cỏ Dại", category="weed", frame_id="v2", banner_id="vb2")
        s2 = tracker.record(e2, 301.2)
        self.assertEqual(s2.latest_name, "Cỏ Dại")
        self.assertEqual(s2.latest_count, 1)
        self.assertEqual(s2.other_items, ())
        self.assertIsNone(s2.summary_line)


if __name__ == "__main__":
    unittest.main()
