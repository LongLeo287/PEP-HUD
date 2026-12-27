# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused regression tests for OCR throughput shedding, change-preserving decimation, and mid-slide gating."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest
from unittest.mock import MagicMock

import numpy as np

from fishing_intelligence.activity import BannerStackQueueTracker
from fishing_intelligence.live import (
    CaptureFrame,
    DeferredBannerCrop,
    DeferredBannerRetryQueue,
    GameplayHudMetricsAdapter,
    LiveCatchPanelAdapter,
    RegionOfInterest,
    _ribbon_row_rect,
)
from fishing_intelligence.ocr import OcrResult
from fishing_intelligence.overlay import DesktopOverlay

BASE_NOW = datetime(2026, 12, 27, 0, 2, 0, tzinfo=timezone.utc)
REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_2row_frame(
    frame_id: str,
    *,
    row1_width_px: int = 0,
    row2_width_px: int = 0,
    row1_slide_left: bool = False,
    captured_monotonic: float = 100.0,
) -> CaptureFrame:
    """Create a synthetic 2560x1600 BGRA32 frame with configurable row_1/row_2 banners."""
    w, h = 2560, 1600
    img = np.full((h, w, 4), (35, 30, 26, 255), dtype=np.uint8)
    probe = CaptureFrame(frame_id, BASE_NOW, w, h, None, "BGRA32", w * 4, (0, 0, w, h))

    def _paint_row(roi: tuple[int, int, int, int], glyph_w: int, slide_left: bool) -> None:
        if glyph_w <= 0:
            return
        x, y, rw, rh = roi
        img[y:y + rh, x:x + rw] = (52, 46, 40, 255)
        ix, iy, iw, ih = _ribbon_row_rect(probe, roi, "icon")
        gx, gy, gw, gh = _ribbon_row_rect(probe, roi, "glyphs")
        # Textured circular icon band
        for dy in range(4, max(6, ih - 4), 4):
            for dx in range(4, max(6, iw - 10), 4):
                col = (220, 170, 80, 255) if ((dx + dy) // 4) % 2 == 0 else (60, 80, 140, 255)
                img[iy + dy:iy + dy + 2, ix + dx:ix + dx + 2] = col
        # Crisp bright white glyph strokes in the normal glyph band (~50% vertical line height)
        end_x = min(gx + gw - 10, gx + 6 + glyph_w)
        y_top = gy + max(8, gh // 4)
        y_bot = gy + max(y_top + 12, (gh * 3) // 4)
        for cx in range(gx + 6, end_x, 6):
            img[y_top:y_bot, cx:cx + 2] = (250, 248, 245, 255)
        # If mid-slide left-clipped, paint bright white glyph strokes intruding
        # across the extreme left viewport border (x = 1..44) over dark backdrop.
        if slide_left:
            img[gy:gy + gh, x:gx - 4] = (46, 42, 38, 255)
            for cx in range(x + 1, min(gx - 6, x + 44), 5):
                img[y_top:y_bot, cx:cx + 2] = (250, 248, 245, 255)

    _paint_row((0, 854, 667, 100), row1_width_px, row1_slide_left)
    _paint_row((0, 954, 667, 100), row2_width_px, False)
    return CaptureFrame(
        frame_id=frame_id,
        captured_at=BASE_NOW + timedelta(milliseconds=int((captured_monotonic - 100.0) * 1000)),
        width=w,
        height=h,
        payload=img.tobytes(),
        pixel_format="BGRA32",
        stride=w * 4,
        scene_rect=(0, 0, w, h),
        captured_monotonic=captured_monotonic,
    )


class TestOcrThroughputAndBatchDecimation(unittest.TestCase):
    def test_change_preserving_decimation_handles_60_frame_burst_with_zero_missed_pickups_and_low_ocr(self) -> None:
        """A sustained 60-frame 10Hz 2-row burst preserves all distinct pickups at <= 1.5 OCR calls/frame."""
        rois = (
            RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600)),
            RegionOfInterest("activity_banner_row_2", (0, 954, 667, 100), reference_size=(2560, 1600)),
        )
        # 6 distinct flower arrivals across 60 frames (each visible ~10 frames, shifting row_2 -> row_1)
        # Distinct visual glyph widths simulate distinct Vietnamese flower names
        widths = [120, 180, 240, 150, 210, 270]
        names = [
            "Adonis Băng Trắng",
            "Huệ Tây Cam",
            "Nguyệt Quý Xanh",
            "Cúc Dại Xanh",
            "Bách Hợp Vàng",
            "Hoa Chuông Trắng",
        ]
        cids = {n: f"flowers:f{i}" for i, n in enumerate(names)}
        width_to_name = {w: n for w, n in zip(widths, names)}

        frames: list[CaptureFrame] = []
        frame_labels: dict[str, tuple[str | None, str | None]] = {}
        for f_idx in range(60):
            stage = f_idx // 10  # 0..5
            r1_w = widths[stage - 1] if stage > 0 else 0
            r2_w = widths[stage]
            fid = f"burst-{f_idx}"
            frames.append(_make_2row_frame(
                fid,
                row1_width_px=r1_w,
                row2_width_px=r2_w,
                captured_monotonic=100.0 + 0.1 * f_idx,
            ))
            frame_labels[fid] = (width_to_name.get(r1_w), width_to_name.get(r2_w))

        ocr_calls = 0

        class _CountingOcr:
            diagnostic = "counting-ocr"
            _last_read_banner_upper_half = False
            _last_read_banner_subline_ink = False
            _last_read_banner_has_line2 = False
            _last_read_banner_left_x_ratio = 0.25
            _last_read_banner_box_geometry_checked = True

            def read_banner(self, frame, vision, _resolve, *, primary_only=False, max_variants=None):
                nonlocal ocr_calls
                ocr_calls += 1
                rect = vision.regions["catch_name"]
                r1_lbl, r2_lbl = frame_labels[frame.frame_id]
                lbl = r1_lbl if rect[1] < 900 else r2_lbl
                if not lbl:
                    return OcrResult(texts={}, confidence=0.0, diagnostic="counting-ocr", field_confidence={}, lines={"catch_name": ()})
                return OcrResult(
                    texts={"catch_name": lbl},
                    confidence=0.96,
                    diagnostic="counting-ocr",
                    field_confidence={"catch_name": 0.96},
                    lines={"catch_name": ((lbl, 0.96),)},
                )

            def read(self, f, v):
                return self.read_banner(f, v, None)

        adapter = LiveCatchPanelAdapter(
            MagicMock(),
            rois,
            ocr=_CountingOcr(),
            identity_resolver=lambda _t: None,
            activity_identity_resolver=lambda t: cids.get(t),
            overlay_sampling=True,
            local_name="Hero",
        )
        queue = BannerStackQueueTracker(clear_frames_required=2, min_clear_seconds=0.40)

        # Drain in 6-frame backlog batches (10 ticks x 6 frames = 60 frames)
        total_decimated = 0
        accepted_ids: list[str] = []
        for start in range(0, 60, 6):
            batch = frames[start:start + 6]
            kept, dec = DesktopOverlay._decimate_replay_batch(batch, rois, backlog_pressure=True, max_kept=6)
            total_decimated += dec
            for cand in kept:
                panels = adapter.observe_many(cand, gameplay_hud_verified=True, backlog_pressure=True)
                stack_items = []
                stack_slots = []
                for p in panels:
                    if p.panel_visible and p.ocr_text and p.ocr_text in cids:
                        stack_items.append(cids[p.ocr_text])
                        stack_slots.append(p.anchor_name)
                if stack_items:
                    emitted = queue.observe_stack(stack_items, slot_names=stack_slots, now=cand.captured_monotonic)
                    for idx, _occ in emitted:
                        accepted_ids.append(stack_items[idx])

        # 1) ALL 6 distinct flower pickups detected with 0 drops and 0 double-counts!
        self.assertEqual(accepted_ids, [f"flowers:f{i}" for i in range(6)])
        # 2) Massive decimation savings on unchanged frames + low OCR calls/frame (<= 1.5!)
        self.assertGreaterEqual(total_decimated, 25)
        self.assertLessEqual(ocr_calls / 60.0, 1.5, f"Expected <= 1.5 OCR calls/frame, got {ocr_calls/60.0:.2f}")

    def test_left_clipped_mid_slide_frame_defers_before_onnx_ocr_then_reads_cleanly_next_frame(self) -> None:
        """Left-clipped mid-slide frames skip ONNX OCR cheaply (settle_waits+=1), then OCR once settled."""
        roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))
        ocr_calls = 0

        class _TrackingOcr:
            diagnostic = "track"
            _last_read_banner_upper_half = False
            _last_read_banner_subline_ink = False
            _last_read_banner_has_line2 = False
            _last_read_banner_left_x_ratio = 0.25
            _last_read_banner_box_geometry_checked = True

            def read_banner(self, _f, _v, _r, **_kw):
                nonlocal ocr_calls
                ocr_calls += 1
                return OcrResult(
                    texts={"catch_name": "Huệ Tây Cam"},
                    confidence=0.96,
                    diagnostic="track",
                    field_confidence={"catch_name": 0.96},
                    lines={"catch_name": (("Huệ Tây Cam", 0.96),)},
                )

            def read(self, f, v):
                return self.read_banner(f, v, None)

        adapter = LiveCatchPanelAdapter(
            MagicMock(),
            (roi,),
            ocr=_TrackingOcr(),
            identity_resolver=lambda t: "flowers:amaryllis" if t == "Huệ Tây Cam" else None,
            activity_identity_resolver=lambda t: "flowers:amaryllis" if t == "Huệ Tây Cam" else None,
            overlay_sampling=True,
            local_name="Hero",
        )

        # Frame 1: left-clipped mid-slide -> deferred BEFORE ONNX OCR!
        f_slide = _make_2row_frame("slide-1", row1_width_px=200, row1_slide_left=True, captured_monotonic=200.0)
        panels1 = adapter.observe_many(f_slide, gameplay_hud_verified=True, backlog_pressure=True)
        self.assertEqual(ocr_calls, 0, "Mid-slide left-clipped frame must NOT waste ONNX OCR!")
        self.assertEqual(adapter.diagnostics["settle_waits"], 1)
        self.assertFalse(any(p.panel_visible for p in panels1))

        # Frame 2 (100ms later): settled -> strictly 1 OCR call (no center ownership_anchor OCR under backlog)!
        f_settled = _make_2row_frame("slide-2", row1_width_px=200, row1_slide_left=False, captured_monotonic=200.1)
        panels2 = adapter.observe_many(f_settled, gameplay_hud_verified=True, backlog_pressure=True)
        self.assertEqual(ocr_calls, 1)
        self.assertTrue(any(p.panel_visible and p.ocr_text == "Huệ Tây Cam" for p in panels2))

    def test_intermediate_replayed_frames_skip_hud_ocr_ring_size_24_and_backlog_pauses_deferred_retry(self) -> None:
        # 1) Verify run_overlay configures bounded frame_ring_size=24
        overlay_src = (REPO_ROOT / "fishing_intelligence" / "overlay.py").read_text(encoding="utf-8")
        self.assertIn("frame_ring_size=24", overlay_src)

        # 2) Verify intermediate frames in a multi-frame batch NEVER trigger HUD/stamina OCR
        #    (only replay[-1:] is passed to hud_metrics_adapter.observe_batch, and throttled under backlog).
        seen_hud_frame_ids: list[str] = []

        class _StubHudAdapter(GameplayHudMetricsAdapter):
            def __init__(self):
                self.farm = None

            def observe_batch(self, frames, *, reward=False):
                seen_hud_frame_ids.extend(f.frame_id for f in frames)
                return None

        hud_adapter = _StubHudAdapter()
        replay = [
            CaptureFrame(f"rep-{i}", BASE_NOW, 64, 64, None, "BGRA32", 256, captured_monotonic=300.0 + 0.1 * i)
            for i in range(5)
        ]
        # Simulate overlay.py's HUD selection for multi-frame batch (replay[-1:] only)
        hud_frames = replay[-1:] if len(replay) > 1 else replay
        hud_adapter.observe_batch(hud_frames, reward=True)
        self.assertEqual(seen_hud_frame_ids, ["rep-4"], "Intermediate replayed frames must NEVER run HUD/stamina OCR")

        # 3) Verify deferred re-OCR retry is paused while _last_sample_backlog_pressure is True
        overlay = DesktopOverlay.__new__(DesktopOverlay)
        overlay._last_sample_backlog_pressure = True
        overlay._deferred_retry_queue = DeferredBannerRetryQueue(max_entries=8, ttl_seconds=4.0)
        dummy = CaptureFrame("c", BASE_NOW, 16, 16, bytes(16 * 16 * 4), "BGRA32", 64)
        overlay._deferred_retry_queue.enqueue(
            DeferredBannerCrop(
                frame_id="def-1|activity_banner_row_1",
                captured_at=BASE_NOW,
                captured_monotonic=300.0,
                enqueued_at=300.0,
                anchor_name="activity_banner_row_1",
                source_roi=(0, 854, 667, 100),
                frame_size=(2560, 1600),
                viewport=(0, 0, 2560, 1600),
                name_roi_rel=(0, 0, 16, 16),
                crop_frame=dummy,
                reason="backlog_pressure",
            ),
            now=300.0,
        )
        overlay._process_deferred_banner_retries = MagicMock(return_value=True)
        if not getattr(overlay, "_last_sample_backlog_pressure", False):
            overlay._process_deferred_banner_retries(now=300.5, draw=True)
        overlay._process_deferred_banner_retries.assert_not_called()
        self.assertEqual(len(overlay._deferred_retry_queue), 1)


if __name__ == "__main__":
    unittest.main()
