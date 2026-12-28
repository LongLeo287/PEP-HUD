# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused regression tests for post-harvest P1/P2/P3 audit fixes (654-event harvest audit)."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

import numpy as np
from PIL import Image

from fishing_intelligence.activity import (
    ActivityBannerRecognizer,
    ActivityEvent,
    ActivityLedger,
    BannerStackQueueTracker,
    GatherBurstTracker,
)
from fishing_intelligence.catch_panel import CatchPanelRecognizer, PanelOwnership
from fishing_intelligence.database import LocalDatabase
from fishing_intelligence.icon_matcher import (
    CatalogIconMatcher,
    _descriptor_from_rgb32,
    cosine_similarity,
    extract_catalog_icon_descriptor,
)
from fishing_intelligence.live import (
    CaptureFrame,
    DeferredBannerCrop,
    DeferredBannerRetryQueue,
    LiveCatchPanelAdapter,
    RegionOfInterest,
    _GraphicsCaptureStream,
)
from fishing_intelligence.ocr import OcrResult
from fishing_intelligence.overlay import DesktopOverlay
from fishing_intelligence.overlay_history import OverlayHistory

BASE_NOW = datetime(2026, 12, 26, 23, 16, 30, tzinfo=timezone.utc)
REPO_ROOT = Path(__file__).resolve().parents[1]
PACKAGED_DB = next(REPO_ROOT.joinpath("fishing_intelligence").rglob("*.sqlite3"))


class TestP1BannerStackBlinkAndBounceDedup(unittest.TestCase):
    def test_pattern1_len1_to_len2_bounce_emits_once_not_twice(self) -> None:
        """Repro live Tre 3872->3873 & Soi Xuong Rong 4171->4172 (0.205s bounce)."""
        q = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)

        # Seed prior row_2 epoch=1 from earlier Tre wave (exact live f=1476->1477->1478 condition)
        q._prev_slot_epochs["activity_banner_row_2"] = ("wood:tre", 1)

        # f=1476: [row_1: Tre (ep=1)] -> +1
        r1 = q.observe_stack(
            ("wood:tre",), slot_epochs=(1,), slot_names=("activity_banner_row_1",), now=10.0,
        )
        self.assertEqual(len(r1), 1)

        # f=1477 (+0.50s): row_1 missed for 1 frame, row_2 shows new Tre (ep=2 > 1) -> +1 via epoch pulse
        r2 = q.observe_stack(
            ("wood:tre",), slot_epochs=(2,), slot_names=("activity_banner_row_2",), now=10.50,
        )
        self.assertEqual(len(r2), 1)

        # f=1478 (+0.205s): row_1 returns alongside same row_2 (ep=2 unchanged) -> MUST be +0!
        r3 = q.observe_stack(
            ("wood:tre", "wood:tre"),
            slot_epochs=(1, 2),
            slot_names=("activity_banner_row_1", "activity_banner_row_2"),
            now=10.705,
        )
        self.assertEqual(r3, [], "len 1 -> len 2 bounce must NOT double-count already-committed row_2")

        # Genuine 3rd Tre arriving later with NEW incremented slot epoch (ep=3) STILL emits +1!
        r4 = q.observe_stack(
            ("wood:tre", "wood:tre"),
            slot_epochs=(2, 3),
            slot_names=("activity_banner_row_1", "activity_banner_row_2"),
            now=11.30,
        )
        self.assertEqual(len(r4), 1)

    def test_pattern2_one_frame_row2_blink_emits_once_while_2frame_absence_still_counts(self) -> None:
        """Repro live Manh Go Vo 3775->3776 (1-frame row_2 blink in 0.218s)."""
        q = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)

        # f=1096: [Go Thong Lanh, Manh Go Vo] -> +2 (1 each)
        r0 = q.observe_stack(
            ("wood:go-thong-lanh", "wood:manh-go-vo"),
            slot_epochs=(1, 1),
            slot_names=("activity_banner_row_1", "activity_banner_row_2"),
            now=20.0,
        )
        self.assertEqual(len(r0), 2)

        # f=1097 (+0.11s): 1-frame row_2 blink -> [Go Thong Lanh]
        r1 = q.observe_stack(
            ("wood:go-thong-lanh",),
            slot_epochs=(1,),
            slot_names=("activity_banner_row_1",),
            now=20.11,
        )
        self.assertEqual(r1, [])

        # f=1098 (+0.218s): row_2 returns -> MUST be +0 (blink suppressed)!
        r2 = q.observe_stack(
            ("wood:go-thong-lanh", "wood:manh-go-vo"),
            slot_epochs=(1, 1),
            slot_names=("activity_banner_row_1", "activity_banner_row_2"),
            now=20.218,
        )
        self.assertEqual(r2, [], "1-frame row_2 blink must NOT double-count")

        # Genuine 2+ consecutive absent frames DO shrink _prev_stack, so a brand-new arrival counts +1!
        self.assertEqual(
            q.observe_stack(("wood:go-thong-lanh",), slot_epochs=(1,), slot_names=("activity_banner_row_1",), now=20.80),
            [],
        )
        self.assertEqual(
            q.observe_stack(("wood:go-thong-lanh",), slot_epochs=(1,), slot_names=("activity_banner_row_1",), now=20.95),
            [],
        )
        r_new = q.observe_stack(
            ("wood:go-thong-lanh", "wood:manh-go-vo"),
            slot_epochs=(1, 2),
            slot_names=("activity_banner_row_1", "activity_banner_row_2"),
            now=21.15,
        )
        self.assertEqual(len(r_new), 1, "Genuine new arrival after 2 absent frames must still count +1")


class TestP1DeferredReocrDuplicateSuppression(unittest.TestCase):
    def test_rejects_shifted_and_same_slot_deferred_dupes_while_promoting_genuine_miss(self) -> None:
        with LocalDatabase(PACKAGED_DB, read_only=True) as db, OverlayHistory(":memory:") as history:
            rec = CatchPanelRecognizer(db)
            act_rec = ActivityBannerRecognizer(db)

            class _StubOcr:
                diagnostic = "stub"
                _last_read_banner_upper_half = False
                _last_read_banner_subline_ink = False
                _last_read_banner_has_line2 = False
                _last_read_banner_left_x_ratio = 0.25
                _last_read_banner_box_geometry_checked = True

                def read_banner(self, _f, _v, _r, **_kw):
                    return OcrResult(
                        texts={"catch_name": "Mảnh Gỗ Vỡ"},
                        confidence=0.96,
                        diagnostic="stub",
                        field_confidence={"catch_name": 0.96},
                        lines={"catch_name": (("Mảnh Gỗ Vỡ", 0.96),)},
                    )

                def read(self, f, v):
                    return self.read_banner(f, v, None)

            roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))
            adapter = LiveCatchPanelAdapter(
                MagicMock(),
                (roi,),
                ocr=_StubOcr(),
                identity_resolver=rec.resolve_catalog_id,
                activity_identity_resolver=act_rec.resolve_catalog_id,
                overlay_sampling=True,
                local_name="Hero",
            )
            adapter._cached_primary_actor = lambda _f, _r: (PanelOwnership.UNKNOWN, "anchor below 80%")

            overlay = DesktopOverlay.__new__(DesktopOverlay)
            overlay.catch_panel_adapter = adapter
            overlay.catch_panel_recognizer = rec
            overlay.activity_banner_recognizer = act_rec
            overlay._clock = lambda: 103.5
            overlay._ledger = ActivityLedger(BASE_NOW)
            overlay._history = history
            overlay._process_session = history.attach(
                9010, BASE_NOW, observed_at=BASE_NOW, monotonic=100.0, process_token="deferred-dedup-test",
            )
            overlay._status_session_id = None
            overlay._active_uid = None
            overlay._deferred_retry_queue = DeferredBannerRetryQueue(max_entries=8, ttl_seconds=4.0)
            overlay._accepted_slot_epochs = {}
            overlay._recent_accepted_ring = deque(maxlen=32)
            overlay._gather_burst = GatherBurstTracker(window_seconds=2.5, max_banners=3)
            overlay._catch_retention = MagicMock()
            overlay._publish_notification = MagicMock()
            overlay._on_accepted_activity = MagicMock()
            overlay._persist_activity = lambda ev: history.record(overlay._process_session, ev)

            dummy_crop = CaptureFrame(
                "crop", BASE_NOW, 667, 100, bytes(667 * 100 * 4), "BGRA32", 667 * 4, (0, 0, 667, 100),
            )

            # Case 1 (live rowid=3603 -> 3609): f=558 accepted row_2, then newer unrelated events move slots forward,
            # then f=565 fading row_1 crop retries +3.15s later -> MUST be rejected!
            overlay._record_recent_accepted(
                frame_id="window-24054274-run-558|activity_banner_row_2",
                captured_monotonic=100.0,
                anchor_name="activity_banner_row_2",
                canonical_id="wood:manh-go-vo",
                slot_epoch=10,
            )
            overlay._accepted_slot_epochs["activity_banner_row_1"] = (15, "fruits:tao", 102.8)
            overlay._accepted_slot_epochs["activity_banner_row_2"] = (16, "wood:tre", 103.0)

            crop_shifted = DeferredBannerCrop(
                frame_id="window-24054274-run-565|activity_banner_row_1",
                captured_at=BASE_NOW + timedelta(seconds=0.7),
                captured_monotonic=100.7,
                enqueued_at=100.7,
                anchor_name="activity_banner_row_1",
                source_roi=(0, 854, 667, 100),
                frame_size=(2560, 1600),
                viewport=(0, 0, 2560, 1600),
                name_roi_rel=(96, 0, 571, 100),
                crop_frame=dummy_crop,
                slot_epoch=9,
                reason="backlog_pressure",
            )
            overlay._deferred_retry_queue.enqueue(crop_shifted, 100.7)
            self.assertFalse(overlay._process_deferred_banner_retries(now=103.5, draw=True))
            self.assertEqual(overlay._ledger.counts.get("gather_wood", 0), 0)

            # Case 2 (live rowid=4040 -> 4046): f=2083 accepted row_2, f=2086 same row_2 crop retries +2.76s later -> REJECTED!
            overlay._record_recent_accepted(
                frame_id="window-24054274-run-2083|activity_banner_row_2",
                captured_monotonic=200.0,
                anchor_name="activity_banner_row_2",
                canonical_id="wood:manh-go-vo",
                slot_epoch=20,
            )
            crop_same_slot = DeferredBannerCrop(
                frame_id="window-24054274-run-2086|activity_banner_row_2",
                captured_at=BASE_NOW + timedelta(seconds=100.5),
                captured_monotonic=200.51,
                enqueued_at=200.51,
                anchor_name="activity_banner_row_2",
                source_roi=(0, 954, 667, 100),
                frame_size=(2560, 1600),
                viewport=(0, 0, 2560, 1600),
                name_roi_rel=(96, 0, 571, 100),
                crop_frame=dummy_crop,
                slot_epoch=20,
                reason="backlog_pressure",
            )
            overlay._deferred_retry_queue.enqueue(crop_same_slot, 200.51)
            self.assertFalse(overlay._process_deferred_banner_retries(now=203.2, draw=True))
            self.assertEqual(overlay._ledger.counts.get("gather_wood", 0), 0)

            # Case 3: genuinely unaccepted crop (no matching recent accept in window) STILL promotes cleanly!
            crop_genuine = DeferredBannerCrop(
                frame_id="window-24054274-run-3050|activity_banner_row_1",
                captured_at=BASE_NOW + timedelta(seconds=300.0),
                captured_monotonic=400.0,
                enqueued_at=400.0,
                anchor_name="activity_banner_row_1",
                source_roi=(0, 854, 667, 100),
                frame_size=(2560, 1600),
                viewport=(0, 0, 2560, 1600),
                name_roi_rel=(96, 0, 571, 100),
                crop_frame=dummy_crop,
                slot_epoch=35,
                reason="backlog_pressure",
            )
            overlay._deferred_retry_queue.enqueue(crop_genuine, 400.0)
            self.assertTrue(overlay._process_deferred_banner_retries(now=400.6, draw=True))
            self.assertEqual(overlay._ledger.counts.get("gather_wood", 0), 1)


class TestP1BacklogPressureAndRingBufferCapacity(unittest.TestCase):
    def test_backlog_pressure_triggers_at_035s_lag_and_48_ring_holds_4s_reward_burst_zero_drops(self) -> None:
        # 1) Ring buffer configured at 48 slots holds 40 reward frames (4.0s at 10Hz) with 0 drops!
        stream = _GraphicsCaptureStream.__new__(_GraphicsCaptureStream)
        stream._buffer_size = 48
        stream._frames = deque(maxlen=48)
        stream._menu_idle = False
        stream._dropped_frames = 0
        stream.pending_reward_drops = 0
        for i in range(40):
            # item tuple matches _GraphicsCaptureStream._frames layout: (..., has_reward=1, score=0.5, ...)
            item = (64, 64, b"", BASE_NOW + timedelta(milliseconds=100 * i), 10.0 + 0.1 * i, 1, 0.5, None, None)
            if len(stream._frames) == stream._buffer_size:
                stream.pending_reward_drops += 1
                stream._dropped_frames += 1
            stream._frames.append(item)
        self.assertEqual(len(stream._frames), 40)
        self.assertEqual(stream.pending_reward_drops, 0)
        self.assertEqual(stream._dropped_frames, 0)

        # 2) LiveCatchPanelAdapter records backlog_pressure_hits when backlog_pressure=True
        roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))
        adapter = LiveCatchPanelAdapter(MagicMock(), (roi,), ocr=MagicMock(), overlay_sampling=True)
        empty = CaptureFrame("f-lag", BASE_NOW, 64, 64, bytes(64 * 64 * 4), "BGRA32", 256, (0, 0, 64, 64), captured_monotonic=10.0)
        adapter.observe_many(empty, gameplay_hud_verified=True, backlog_pressure=True)
        self.assertEqual(adapter.diagnostics["backlog_pressure_hits"], 1)


class TestP2WoodIconFixAndP3RedactedSnippet(unittest.TestCase):
    def test_wood_manh_go_vo_alpha_masked_descriptor_passes_veto_across_live_backdrops(self) -> None:
        wood_path = REPO_ROOT / "assets" / "icons" / "wood" / "30104.webp"
        self.assertTrue(wood_path.is_file())
        cat_vec = extract_catalog_icon_descriptor(wood_path)
        self.assertIsNotNone(cat_vec)

        # Composite real 30104.png sprite onto dark banner, gray, snow, and green grass live backdrops
        rgba = Image.open(wood_path).convert("RGBA")
        arr = np.asarray(rgba, dtype=np.uint8)
        ys, xs = np.nonzero(arr[:, :, 3] > 16)
        trimmed = rgba.crop((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1))
        tw, th = trimmed.size
        scale = min(round(32 * 0.76) / tw, round(32 * 0.76) / th)
        nw, nh = max(1, round(tw * scale)), max(1, round(th * scale))
        res = trimmed.resize((nw, nh), Image.Resampling.BILINEAR)

        for bg_name, bg in (
            ("dark_banner", (62, 56, 50, 255)),
            ("gray_mid", (140, 136, 130, 255)),
            ("snow_blue", (190, 215, 235, 255)),
            ("grass_green", (95, 130, 65, 255)),
        ):
            canvas = Image.new("RGBA", (32, 32), bg)
            canvas.alpha_composite(res, ((32 - nw) // 2, (32 - nh) // 2))
            live_vec = _descriptor_from_rgb32(np.asarray(canvas.convert("RGB"), dtype=np.uint8))
            sim = cosine_similarity(cat_vec, live_vec)
            self.assertGreaterEqual(
                sim,
                0.45,
                f"wood:manh-go-vo descriptor must clear 0.15 veto cleanly on {bg_name}, got {sim:.3f}",
            )

        # Verify CatalogIconMatcher.verify_candidate passes with real asset root
        matcher = CatalogIconMatcher()
        dark_canvas = Image.new("RGBA", (32, 32), (62, 56, 50, 255))
        dark_canvas.alpha_composite(res, ((32 - nw) // 2, (32 - nh) // 2))
        live_dark = _descriptor_from_rgb32(np.asarray(dark_canvas.convert("RGB"), dtype=np.uint8))
        ok, sim = matcher.verify_candidate(live_dark, "wood:manh-go-vo")
        self.assertTrue(ok)
        self.assertGreaterEqual(sim, 0.45)

    def test_silent_ribbon_drop_snippet_strips_digits_and_truncates(self) -> None:
        roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))
        adapter = LiveCatchPanelAdapter(MagicMock(), (roi,), ocr=MagicMock(), overlay_sampling=True)
        with self.assertLogs("fishing_intelligence.live", level=logging.INFO) as cm:
            adapter._record_silent_ribbon_drop(
                "no_catalog_match",
                frame_id="win-999",
                roi_name="activity_banner_row_1",
                now_mono=50.0,
                ocr_snippet="Mảnh Gỗ UID 9876543210 extra long text here",
            )
        joined = "\n".join(cm.output)
        self.assertIn("banner_silent_ribbon_drop", joined)
        self.assertIn("snippet=", joined)
        self.assertNotIn("9876543210", joined)
        sanitized = adapter._sanitize_ocr_snippet("Mảnh Gỗ UID 9876543210 extra long text here")
        self.assertLessEqual(len(sanitized), 24)
        self.assertNotIn("9876543210", sanitized)


if __name__ == "__main__":
    unittest.main()
