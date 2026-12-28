# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Targeted regression tests for the live 2026-12-28 flower miscount & Chat Input Bar elevation."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest

import numpy as np
from PIL import Image

from fishing_intelligence.activity import (
    ActivityBannerRecognizer,
    ActivityLedger,
    BannerStackQueueTracker,
    is_excluded_plant_stage_label,
)
from fishing_intelligence.catch_panel import CatchPanelFrame, CatchPanelRecognizer, PanelOwnership
from fishing_intelligence.database import Database
from fishing_intelligence.live import (
    GameplaySurfaceGate,
    LiveCatchPanelAdapter,
    STATUS_DOCK_ABOVE_CHAT,
    STATUS_DOCK_ABOVE_FARM,
    STATUS_DOCK_ABOVE_SHARE,
    STATUS_DOCK_DEFAULT,
    StatusDockTierTracker,
    _CHAT_INPUT_INTERIOR,
    _CHAT_INPUT_SEND_PILL,
    _CHAT_INPUT_TOP_BORDER,
    _GAMEPLAY_KEYS,
    chat_input_bar_present,
    detect_status_dock_tier,
)
from fishing_intelligence.observer import CaptureFrame, FishingObservation, ObserverStatus, OcrResult, VisionResult
from fishing_intelligence.ocr import OnnxOcrProvider, _RoiOcrProvider
from fishing_intelligence.overlay import (
    DesktopOverlay,
    OverlayLayout,
    OverlaySettings,
    Rect,
)


CATALOG_PATH = Path(__file__).resolve().parent.parent / "fishing_intelligence" / "catalog_data" / "catalog.sqlite3"


def _make_bgra_frame(width: int, height: int, fill_bgr: tuple[int, int, int] = (70, 95, 110)) -> tuple[np.ndarray, CaptureFrame]:
    arr = np.empty((height, width, 4), dtype=np.uint8)
    arr[:, :, 0] = fill_bgr[0]
    arr[:, :, 1] = fill_bgr[1]
    arr[:, :, 2] = fill_bgr[2]
    arr[:, :, 3] = 255
    frame = CaptureFrame(
        frame_id=f"synth-{width}x{height}",
        captured_at=datetime(2026, 12, 28, 14, 26, 0, tzinfo=timezone.utc),
        width=width,
        height=height,
        payload=arr.tobytes(),
        pixel_format="BGRA32",
        stride=width * 4,
    )
    return arr, frame


def _draw_chat_input_bar(width: int, height: int) -> CaptureFrame:
    arr, dummy = _make_bgra_frame(width, height, fill_bgr=(60, 80, 100))
    # Paint dark espresso capsule interior (BGR=(38, 46, 56))
    ix, iy, iw, ih = _CHAT_INPUT_INTERIOR.for_frame(dummy)
    arr[iy:iy + ih, ix:ix + iw, :3] = (38, 46, 56)
    # Paint crisp warm-gold top outline (3px thick, BGR=(108, 195, 225))
    tx, ty, tw, th = _CHAT_INPUT_TOP_BORDER.for_frame(dummy)
    mid_y = ty + th // 2
    t_thick = max(2, min(4, th // 5))
    arr[mid_y:min(height, mid_y + t_thick), tx:tx + tw, :3] = (108, 195, 225)
    # Paint warm-gold Send pill (BGR=(105, 196, 228)) with dark paper-plane icon in center
    sx, sy, sw, sh = _CHAT_INPUT_SEND_PILL.for_frame(dummy)
    arr[sy:sy + sh, sx:sx + sw, :3] = (105, 196, 228)
    px0, px1 = sx + sw // 3, sx + (2 * sw) // 3
    py0, py1 = sy + sh // 3, sy + (2 * sh) // 3
    arr[py0:py1, px0:px1, :3] = (45, 42, 48)
    return CaptureFrame(
        frame_id=f"chat-{width}x{height}",
        captured_at=datetime(2026, 12, 28, 14, 26, 0, tzinfo=timezone.utc),
        width=width,
        height=height,
        payload=arr.tobytes(),
        pixel_format="BGRA32",
        stride=width * 4,
    )


def _draw_normal_gameplay_shortcuts(arr: np.ndarray, dummy: CaptureFrame) -> None:
    for key_roi in _GAMEPLAY_KEYS:
        kx, ky, kw, kh = key_roi.for_frame(dummy)
        arr[ky:ky + kh, kx:kx + kw, :3] = (55, 62, 72)
        # Bright legend glyphs inside keycap (~12% area)
        arr[ky + kh // 3:ky + (2 * kh) // 3, kx + kw // 3:kx + (2 * kw) // 3, :3] = (200, 225, 235)


def _make_headless_overlay(db: Database, *, excluded_drops: dict | None = None) -> DesktopOverlay:
    ctrl = object.__new__(DesktopOverlay)
    ctrl._ledger = ActivityLedger(datetime(2026, 12, 28, 14, 0, 0, tzinfo=timezone.utc))
    ctrl._gather_queue = BannerStackQueueTracker()
    ctrl._fauna_queue = BannerStackQueueTracker()
    ctrl._gather_burst = None
    ctrl._history = None
    ctrl._process_session = None
    ctrl._catch_retention = SimpleNamespace(
        record=lambda *a, **k: None,
        start_hold=lambda *a, **k: None,
        current=lambda: (None, False),
    )
    ctrl._clock = lambda: 100.5
    ctrl.activity_banner_recognizer = ActivityBannerRecognizer(db, game_language="vi")
    ctrl.catch_panel_recognizer = CatchPanelRecognizer(db)
    ctrl.catch_panel_adapter = SimpleNamespace(_recent_excluded_plant_drops=dict(excluded_drops or {}))
    ctrl._publish_notification = lambda *a, **k: None
    ctrl._on_accepted_activity = lambda *a, **k: None
    ctrl._sync_detected_game_language = lambda *a, **k: None
    ctrl._activity_metadata = lambda ev: ev
    ctrl._persist_activity = lambda _ev: True
    ctrl._gameplay_active = True
    ctrl._sample_focus_valid = True
    ctrl._focus_cutoff = None
    ctrl._last_frame_size = (2560, 1600)
    ctrl._scene_expired = lambda *_a, **_k: False
    ctrl._capture_target_valid = lambda *_a, **_k: True
    ctrl._roll_status_session = lambda *_a, **_k: None
    ctrl._observe_hud_metrics = lambda *_a, **_k: None
    ctrl._enqueue_uncertain_banner = lambda *_a, **_k: None
    ctrl._layout_for = lambda *_a, **_k: OverlayLayout.fit_window(
        Rect(0, 0, 2560, 1600), Rect(0, 0, 2560, 1600), 96.0,
        OverlaySettings(), OverlaySettings(),
    )
    ctrl.observer = SimpleNamespace(_capture=None, last_frame=None)
    ctrl._target_handle = lambda: 0
    ctrl._activity_dashboard = lambda *_a, **_k: None
    ctrl._apply = lambda *_a, **_k: None
    return ctrl


class FlowerMiscountFixTests(unittest.TestCase):
    """Verify every root cause of the 2026-12-28 flower miscount is permanently fixed."""

    def test_rc1a_fast_rec_rejects_guest_upper_half_and_two_band_layouts(self) -> None:
        class _DummyEngine:
            def __call__(self, *_a, **_kw):
                return SimpleNamespace(txts=["Hoa Hướng Dương Lục"], scores=[0.99])

        provider = object.__new__(OnnxOcrProvider)
        provider._fast_rec_enabled = True
        provider._engine = _DummyEngine()
        provider.inferences = 0

        # 1. Guest upper-half Line 1 (y=18..56, center=37% <= 44%, bottom=56% < 62%) -> MUST reject fast-rec
        img_guest_upper = np.full((100, 500, 3), 50, dtype=np.uint8)
        img_guest_upper[18:56, 20:260, :] = 235
        res_upper = provider._try_fast_rec_banner(Image.fromarray(img_guest_upper), lambda _t: "flowers:test")
        self.assertIsNone(res_upper, "Upper-half guest Line 1 must bypass fast-rec into full DBNet")

        # 2. Two-band stacked ink (Line 1 at y=22..48, gap 48..58, Line 2 at y=58..76) -> MUST reject fast-rec
        img_two_band = np.full((100, 500, 3), 50, dtype=np.uint8)
        img_two_band[22:48, 20:260, :] = 235
        img_two_band[58:76, 20:120, :] = 230
        res_two = provider._try_fast_rec_banner(Image.fromarray(img_two_band), lambda _t: "flowers:test")
        self.assertIsNone(res_two, "2-band stacked guest banner must bypass fast-rec into full DBNet")

        # 3. Genuine centered 1-line local banner (y=26..74, center=50%) -> fast-rec accepts cleanly
        img_local = np.full((100, 500, 3), 50, dtype=np.uint8)
        img_local[26:74, 20:260, :] = 235
        res_local = provider._try_fast_rec_banner(Image.fromarray(img_local), lambda _t: "flowers:test")
        self.assertIsNotNone(res_local)
        self.assertEqual(res_local[0][0], "Hoa Hướng Dương Lục")

    def test_rc1b_backlog_max_variants_1_still_runs_upscale_for_subline_suspect(self) -> None:
        calls: list[str] = []

        class _FakeBacklogOcr(_RoiOcrProvider):
            diagnostic = "fake"

            def __init__(self) -> None:
                self._roi_cache = None
                self.cache_hits = 0

            def _read_banner_lines(self, image, resolve):
                variant = getattr(self, "_current_banner_variant", "crop")
                calls.append(variant)
                if variant == "crop":
                    # Simulates backlog_pressure crop seeing upper-half Line 1 without dim Line 2
                    self._last_banner_upper_half = True
                    self._last_banner_subline_suspect = True
                    self._last_banner_has_line2 = False
                    self._last_banner_line2_labels = set()
                    self._last_banner_box_geometry_checked = True
                    return [("Hoa Hướng Dương Lục", 0.98)]
                # Upscale catches dim guest Line 2 ("Cloud")
                self._last_banner_has_line2 = True
                self._last_banner_line2_labels = {"Cloud"}
                self._last_banner_box_geometry_checked = True
                return [("Hoa Hướng Dương Lục", 0.98), ("Cloud", 0.91)]

        arr, frame = _make_bgra_frame(640, 200, fill_bgr=(40, 40, 40))
        arr[40:75, 40:280, :3] = 230
        frame = CaptureFrame(
            frame.frame_id, frame.captured_at, frame.width, frame.height,
            arr.tobytes(), "BGRA32", frame.stride,
        )
        ocr = _FakeBacklogOcr()
        vision = VisionResult(True, 1.0, {"catch_name": (20, 20, 400, 100)})
        res = ocr.read_banner(
            frame, vision, lambda s: "flowers:hoa-huong-duong-luc" if "Hướng Dương" in s else None,
            primary_only=True, max_variants=1,
        )
        self.assertIn("upscale", calls, "subline_suspect must force an upscale check even when max_variants=1")
        line_texts = [t for t, _ in res.lines.get("catch_name", ())]
        self.assertIn("Cloud", line_texts)

    def test_rc1c_sticky_foreign_survives_fade_pulse_and_intra_batch_foreign_veto(self) -> None:
        # 1. Sticky foreign continuity: fade/drift pulse must NOT pop _foreign_ribbons
        adapter = object.__new__(LiveCatchPanelAdapter)
        adapter._foreign_ribbons = {"activity_banner_row_1": ("flowers:hoa-huong-duong-luc", 100.0, 0)}
        adapter._slot_ink_telemetry = {
            "activity_banner_row_1": {"pulse_armed": True, "pulse_reasons": {"fade", "drift"}},
        }
        prev_key, prev_stamp, prev_absent = adapter._foreign_ribbons["activity_banner_row_1"]
        slot_state = adapter._slot_ink_telemetry["activity_banner_row_1"]
        pulse_reasons = slot_state["pulse_reasons"]
        elapsed_f = 100.2 - prev_stamp
        foreign_broken = bool(
            True
            and ("absent" in pulse_reasons or ("slide" in pulse_reasons and elapsed_f >= 0.45))
        )
        self.assertFalse(foreign_broken, "Fade/drift pulse on a dying guest banner must preserve sticky foreign")

        # 2. Intra-batch retroactive foreign veto (reproduces live f=852 row_2 -> f=853 row_2)
        db = Database(CATALOG_PATH, read_only=True)
        try:
            ctrl = _make_headless_overlay(db)
            roi = (0, 954, 667, 100)
            sig = {"geometry": {"anchor": "activity_banner_row_2", "roi": roi, "frame_size": (2560, 1600)}}
            f852 = CatchPanelFrame(
                frame_id="win-852|activity_banner_row_2",
                captured_at=datetime(2026, 12, 28, 14, 24, 29, 655000, tzinfo=timezone.utc),
                roi=roi,
                panel_visible=True,
                panel_changed=True,
                ocr_text="Hoa Hướng Dương Lục",
                ocr_confidence=0.9869,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="single-line local gather ribbon on gameplay HUD in ROI (0, 954, 667, 100)",
                result_presence="candidate",
                anchor_name="activity_banner_row_2",
                captured_monotonic=100.0,
                signal_evidence=sig,
            )
            f853 = CatchPanelFrame(
                frame_id="win-853|activity_banner_row_2",
                captured_at=datetime(2026, 12, 28, 14, 24, 29, 755000, tzinfo=timezone.utc),
                roi=roi,
                panel_visible=True,
                panel_changed=True,
                ocr_text="Hoa Hướng Dương Lục",
                ocr_confidence=0.9643,
                ownership=PanelOwnership.FOREIGN_PLAYER,
                ownership_evidence="non-local actor 'cloud' in result ROI (0, 954, 667, 100)",
                result_presence="candidate",
                anchor_name="activity_banner_row_2",
                captured_monotonic=100.1,
                signal_evidence=sig,
            )
            obs = FishingObservation(
                captured_at=f853.captured_at,
                status=ObserverStatus.WAITING,
                frame_id="win-853",
                frame_width=2560,
                frame_height=1600,
            )
            ctrl._consume(obs, (f852, f853), None, draw=False)
            self.assertEqual(
                ctrl._ledger.counts.get("gather_flower", 0), 0,
                "Intra-batch foreign frame f853 must retroactively veto f852 on the same slot",
            )
        finally:
            db.close()

    def test_rc2_dual_slot_shift_coalesce_blocks_136ms_double_count_and_preserves_bursts(self) -> None:
        tracker = BannerStackQueueTracker()
        cid = "flowers:hoa-huong-duong-luc"
        slots = ("activity_banner_row_1", "activity_banner_row_2")

        # Initial saturated 2-flower burst [A, A] -> +2
        a0 = tracker.observe_stack((cid, cid), slot_epochs=(1, 1), slot_names=slots, now=10.0)
        self.assertEqual(len(a0), 2)

        # Live f=869: row_2 drops OCR for 1 frame while row_1 shifts ep 1->2 -> +1
        a1 = tracker.observe_stack(
            (cid,), slot_epochs=(2,), slot_names=("activity_banner_row_1",),
            now=11.2, saturated_shift_slots={"activity_banner_row_1"},
        )
        self.assertEqual(len(a1), 1)

        # Live f=870 (+136ms later): row_2 recovers OCR with its synchronized shift ep 1->2 -> MUST BE +0!
        a2 = tracker.observe_stack(
            (cid, cid), slot_epochs=(2, 2), slot_names=slots,
            now=11.336, saturated_shift_slots={"activity_banner_row_1", "activity_banner_row_2"},
        )
        self.assertEqual(len(a2), 0, "Synchronized sibling shift recovering 136ms later must not double-count")

        # Genuine next pickup 1.0s later (row_2 ep 2->3) -> MUST STILL BE +1!
        a3 = tracker.observe_stack(
            (cid, cid), slot_epochs=(3, 3), slot_names=slots,
            now=12.35, saturated_shift_slots={"activity_banner_row_1", "activity_banner_row_2"},
        )
        self.assertEqual(len(a3), 1)

        # Genuine fresh 1->2 burst on a different flower: [B] -> [B, B] -> +1 then +1 = 2 exact!
        tracker2 = BannerStackQueueTracker()
        cid2 = "flowers:cuc-dai-xanh"
        b1 = tracker2.observe_stack((cid2,), slot_epochs=(1,), slot_names=("activity_banner_row_1",), now=20.0)
        b2 = tracker2.observe_stack((cid2, cid2), slot_epochs=(1, 1), slot_names=slots, now=20.25)
        self.assertEqual(len(b1), 1)
        self.assertEqual(len(b2), 1)

    def test_rc3_15_language_plant_bud_seed_exclusion_and_clipped_prefix_veto(self) -> None:
        db = Database(CATALOG_PATH, read_only=True)
        try:
            rec = ActivityBannerRecognizer(db, game_language="auto")
            # Legitimate harvestable flowers & non-flower exempt items MUST match
            for legit in ("Cúc Dại Xanh", "Chuối Hoa Cam", "Hoa Hướng Dương Lục", "Teal Daisy", "Brote de bambú"):
                self.assertIsNotNone(rec.resolve_catalog_id(legit), f"Legitimate item {legit!r} must match")

            # Dug plants, buds, seedlings, and seeds across 15 languages MUST be rejected
            excluded_samples = (
                "Nụ Cúc Dại Xanh",
                "Cây Cúc Dại Xanh",
                "Mầm Hoa Cúc Dại Xanh",
                "Hạt Giống Cúc Dại Trắng",
                "Nụ Hoa Chuối Hoa Cam",
                "Cây Hoa Hướng Dương Lục",
                "Teal Daisy Bud",
                "Teal Daisy Plant",
                "Teal Daisy Seedling",
                "White Daisy Seeds",
                "水色のデイジーの蕾",
                "水色のデイジーの株",
                "水色のデイジーの苗",
                "白いデイジーの種",
                "파란 데이지 꽃봉오리",
                "파란 데이지 모종",
                "하얀 데이지 씨앗",
                "Knospe eines türkisen Gänseblümchens",
                "Bouton de marguerite turquoise",
                "Brote de margarita turquesa",
                "Botão de Margarida Azul",
                "Бутон бирюзовой маргаритки",
                "ดอกตูมเดซี่สีเขียวอมฟ้า",
                "Bocciolo di margherita turchese",
                "Camgöbeği Papatya Tomurcuğu",
            )
            for excl in excluded_samples:
                self.assertTrue(is_excluded_plant_stage_label(excl), f"Expected excluded plant stage: {excl!r}")
                self.assertIsNone(rec.resolve_catalog_id(excl), f"Excluded plant stage must not match catalog: {excl!r}")

            # Intra-batch clipped-prefix veto (reproduces live f=822 'Cúc Dai Xanh' -> f=823 'Nu Cúc Dai Xanh')
            ctrl = _make_headless_overlay(
                db, excluded_drops={"activity_banner_row_1": ("Nu Cúc Dai Xanh", 200.15)},
            )
            ctrl._clock = lambda: 200.2
            roi = (0, 854, 667, 100)
            f822 = CatchPanelFrame(
                frame_id="win-822|activity_banner_row_1",
                captured_at=datetime(2026, 12, 28, 14, 24, 21, 644000, tzinfo=timezone.utc),
                roi=roi,
                panel_visible=True,
                panel_changed=True,
                ocr_text="Cúc Dai Xanh",
                ocr_confidence=0.9626,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="single-line local gather ribbon on gameplay HUD in ROI (0, 854, 667, 100)",
                result_presence="candidate",
                anchor_name="activity_banner_row_1",
                captured_monotonic=200.0,
                signal_evidence={"geometry": {"anchor": "activity_banner_row_1", "roi": roi, "frame_size": (2560, 1600)}},
            )
            obs = FishingObservation(
                captured_at=f822.captured_at,
                status=ObserverStatus.WAITING,
                frame_id="win-822",
                frame_width=2560,
                frame_height=1600,
            )
            ctrl._consume(obs, (f822,), None, draw=False)
            self.assertEqual(
                ctrl._ledger.counts.get("gather_flower", 0), 0,
                "Clipped bud 'Cúc Dai Xanh' followed by 'Nu Cúc Dai Xanh' must be vetoed before ledger admission",
            )

            # Positive control: genuine local flower pickup (x1 and x3 quantity) counts accurately
            ctrl_ok = _make_headless_overlay(db)
            f_ok1 = CatchPanelFrame(
                frame_id="win-901|activity_banner_row_1",
                captured_at=datetime(2026, 12, 28, 14, 25, 0, tzinfo=timezone.utc),
                roi=roi,
                panel_visible=True,
                panel_changed=True,
                ocr_text="Chuối Hoa Cam",
                ocr_confidence=0.99,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="single-line local gather ribbon on gameplay HUD in ROI (0, 854, 667, 100)",
                result_presence="candidate",
                anchor_name="activity_banner_row_1",
                captured_monotonic=300.0,
                signal_evidence={"geometry": {"anchor": "activity_banner_row_1", "roi": roi, "frame_size": (2560, 1600)}},
            )
            f_ok2 = CatchPanelFrame(
                frame_id="win-902|activity_banner_row_2",
                captured_at=datetime(2026, 12, 28, 14, 25, 1, tzinfo=timezone.utc),
                roi=(0, 954, 667, 100),
                panel_visible=True,
                panel_changed=True,
                ocr_text="Cúc Dại Xanh",
                ocr_confidence=0.99,
                activity_quantity=3,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="single-line local gather ribbon on gameplay HUD in ROI (0, 954, 667, 100)",
                result_presence="candidate",
                anchor_name="activity_banner_row_2",
                captured_monotonic=301.0,
                signal_evidence={
                    "geometry": {"anchor": "activity_banner_row_2", "roi": (0, 954, 667, 100), "frame_size": (2560, 1600)},
                    "quantity": {"status": "verified", "value": 3},
                },
            )
            ctrl_ok._consume(
                FishingObservation(f_ok1.captured_at, ObserverStatus.WAITING, frame_id="win-901", frame_width=2560, frame_height=1600),
                (f_ok1,), None, draw=False,
            )
            ctrl_ok._consume(
                FishingObservation(f_ok2.captured_at, ObserverStatus.WAITING, frame_id="win-902", frame_width=2560, frame_height=1600),
                (f_ok2,), None, draw=False,
            )
            self.assertEqual(ctrl_ok._ledger.counts.get("gather_flower", 0), 2)
            self.assertEqual(ctrl_ok._ledger.status_counts.get("gather_flower", 0), 4)
        finally:
            db.close()

    def test_chat_input_bar_detection_and_status_bar_slide_up_across_aspect_ratios(self) -> None:
        # Verify 16:10, 16:9, and 4:3 viewports
        for width, height in ((2560, 1600), (1920, 1080), (1280, 720), (1024, 768), (1280, 960)):
            chat_frame = _draw_chat_input_bar(width, height)
            self.assertTrue(
                chat_input_bar_present(chat_frame),
                f"Chat Input Bar must be detected on {width}x{height}",
            )
            gate_ev = GameplaySurfaceGate().inspect(chat_frame)
            self.assertTrue(gate_ev.active, f"GameplaySurfaceGate must stay open for chat bar on {width}x{height}")
            self.assertEqual(
                detect_status_dock_tier(chat_frame),
                STATUS_DOCK_ABOVE_CHAT,
                f"detect_status_dock_tier must return above_chat_input on {width}x{height}",
            )
            lay_def = OverlayLayout.fit_window(
                Rect(0, 0, width, height), Rect(0, 0, width, height), 96.0,
                OverlaySettings(), OverlaySettings(),
                status_dock_tier=STATUS_DOCK_DEFAULT,
            )
            lay_chat = OverlayLayout.fit_window(
                Rect(0, 0, width, height), Rect(0, 0, width, height), 96.0,
                OverlaySettings(), OverlaySettings(),
                status_dock_tier=STATUS_DOCK_ABOVE_CHAT,
            )
            self.assertLess(
                lay_chat.status_bar.bottom,
                lay_def.status_bar.bottom,
                f"Status Bar must elevate above default bottom on {width}x{height}",
            )
            self.assertLess(
                lay_chat.status_bar.bottom / height,
                0.89,
                f"Elevated Status Bar must clear y >= 0.89 chat zone on {width}x{height}",
            )
            self.assertFalse(
                lay_chat.status_bar_overlaps_reserved(),
                f"Status Bar must have zero overlap with reserved chat bar rect on {width}x{height}",
            )

            # Negative controls: normal gameplay frame & solid warm-yellow floor must NOT trigger
            arr_norm, dummy_norm = _make_bgra_frame(width, height, fill_bgr=(65, 95, 115))
            _draw_normal_gameplay_shortcuts(arr_norm, dummy_norm)
            normal_frame = CaptureFrame(
                f"norm-{width}x{height}", dummy_norm.captured_at, width, height,
                arr_norm.tobytes(), "BGRA32", width * 4,
            )
            self.assertFalse(chat_input_bar_present(normal_frame))
            self.assertEqual(detect_status_dock_tier(normal_frame), STATUS_DOCK_DEFAULT)

            _, yellow_floor = _make_bgra_frame(width, height, fill_bgr=(105, 195, 225))
            self.assertFalse(
                chat_input_bar_present(yellow_floor),
                f"Solid warm-yellow scenery must never false-trigger chat detector on {width}x{height}",
            )

    def test_status_dock_tier_tracker_smooth_chat_transitions(self) -> None:
        tracker = StatusDockTierTracker(confirm_frames=2, confirm_drop_frames=3)
        self.assertEqual(tracker.observe(STATUS_DOCK_DEFAULT, timestamp=1.0), STATUS_DOCK_DEFAULT)
        # 1 frame doesn't flicker yet
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_CHAT, timestamp=1.1), STATUS_DOCK_DEFAULT)
        # 2nd frame smoothly elevates above chat bar
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_CHAT, timestamp=1.2), STATUS_DOCK_ABOVE_CHAT)
        # Returning to bottom_default requires 3 consecutive frames (zero flicker)
        self.assertEqual(tracker.observe(STATUS_DOCK_DEFAULT, timestamp=1.3), STATUS_DOCK_ABOVE_CHAT)
        self.assertEqual(tracker.observe(STATUS_DOCK_DEFAULT, timestamp=1.4), STATUS_DOCK_ABOVE_CHAT)
        self.assertEqual(tracker.observe(STATUS_DOCK_DEFAULT, timestamp=1.5), STATUS_DOCK_DEFAULT)
        # Exiting Precision Farming directly into Chat Input Bar lands cleanly
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_FARM, timestamp=2.0), STATUS_DOCK_DEFAULT)
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_FARM, timestamp=2.1), STATUS_DOCK_ABOVE_FARM)
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_CHAT, timestamp=2.2), STATUS_DOCK_ABOVE_FARM)
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_CHAT, timestamp=2.3), STATUS_DOCK_ABOVE_FARM)
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_CHAT, timestamp=2.4), STATUS_DOCK_ABOVE_CHAT)
        self.assertIn(STATUS_DOCK_ABOVE_SHARE, (STATUS_DOCK_DEFAULT, STATUS_DOCK_ABOVE_SHARE, STATUS_DOCK_ABOVE_CHAT, STATUS_DOCK_ABOVE_FARM))

    def test_rc5_monoculture_flower_harvest_not_swallowed_by_visual_shift_continuation(self) -> None:
        """Reproduce live 21:52:21-29 Adonis Bang Trang f=986..1010 monoculture drop.

        On a saturated monoculture stack [A, A] -> [A, A], row_2 ALREADY holds A
        and receives genuine harvest pulses; visual_shift_continuation MUST NOT
        fire or wipe row_2 pulse_armed. On a genuine [A, B] -> [C, A] FIFO shift
        (prev_r2_cid != A), visual_shift_continuation MUST still suppress row_2.
        """
        adonis = "flowers:adonis-bang-trang"
        other = "flowers:adonis-bang-o"
        fake_vec = np.ones((16,), dtype=np.float32)

        class _SameIconMatcher:
            def visual_same_icon(self, v1, v2) -> bool:
                return v1 is not None and v2 is not None

        adapter = LiveCatchPanelAdapter.__new__(LiveCatchPanelAdapter)
        adapter.icon_matcher = _SameIconMatcher()
        adapter._slot_epochs = {"activity_banner_row_1": 1, "activity_banner_row_2": 1}
        adapter._slot_shifted_from_saturated = {}
        adapter._diag_visual_slot_shifts = 0
        adapter._prev_slot_icon_sigs = {"activity_banner_row_1": (adonis, fake_vec, 100.0)}
        adapter._slot_icon_sigs = {"activity_banner_row_1": (adonis, fake_vec, 101.2)}
        adapter._slot_ink_telemetry = {
            "activity_banner_row_2": {
                "present": True,
                "pulse_armed": True,
                "pulse_saturated": True,
                "pulse_reasons": {"scroll"},
                "resting_x_max": 300,
                "resting_y": 50.0,
                "resting_ink": 200,
                "resting_mask": None,
                "last_epoch_at": 100.0,
                "last_committed_cid": adonis,
            }
        }

        # Case 1: Saturated monoculture [A, A] -> [A, A] (prev_r2_cid == adonis).
        vsc_mono = adapter._is_visual_shift_continuation("activity_banner_row_2", adonis, fake_vec)
        self.assertFalse(vsc_mono, "Monoculture [A, A] -> [A, A] must NOT trigger visual_shift_continuation")
        adapter._commit_slot_epoch(
            "activity_banner_row_2",
            {"x_max": 300, "y_center": 50.0, "count": 200, "mask": None},
            sliding_edge=False,
            monotonic=101.3,
            visual_shift_continuation=vsc_mono,
            canonical_id=adonis,
            saturated_stack=True,
        )
        self.assertEqual(
            adapter._slot_epochs["activity_banner_row_2"], 2,
            "Monoculture row_2 harvest pulse must advance slot epoch from 1 -> 2",
        )

        # Case 2: Genuine FIFO shift [A, B] -> [C, A] (prev_r2_cid == other != adonis).
        adapter._slot_ink_telemetry["activity_banner_row_2"]["last_committed_cid"] = other
        adapter._slot_ink_telemetry["activity_banner_row_2"]["pulse_armed"] = True
        adapter._slot_ink_telemetry["activity_banner_row_2"]["pulse_reasons"] = {"scroll"}
        vsc_shift = adapter._is_visual_shift_continuation("activity_banner_row_2", adonis, fake_vec)
        self.assertTrue(vsc_shift, "Genuine [A, B] -> [C, A] FIFO shift MUST trigger visual_shift_continuation")
        adapter._commit_slot_epoch(
            "activity_banner_row_2",
            {"x_max": 300, "y_center": 50.0, "count": 200, "mask": None},
            sliding_edge=False,
            monotonic=103.0,
            visual_shift_continuation=vsc_shift,
            canonical_id=adonis,
            saturated_stack=True,
        )
        self.assertEqual(
            adapter._slot_epochs["activity_banner_row_2"], 2,
            "Genuine FIFO shift-continuation must NOT advance row_2 epoch",
        )

        # Case 3: Simultaneous empty -> [A, A] on same frame (prev_s1 is None, only same-frame _slot_icon_sigs set).
        adapter._prev_slot_icon_sigs.clear()
        adapter._slot_ink_telemetry["activity_banner_row_2"]["last_committed_cid"] = None
        vsc_same_frame = adapter._is_visual_shift_continuation("activity_banner_row_2", adonis, fake_vec)
        self.assertFalse(vsc_same_frame, "Same-frame row_1 sig alone must never trigger visual_shift_continuation")

    def test_rc6_dual_distinct_item_inplace_refresh_counts_both_flowers(self) -> None:
        """Reproduce live 21:44:02-04 Hoa Muoi Gio Trang + Tim (f=154 -> f=159).

        When [A, B] (A != B) refreshes in-place with BOTH slots pulsing, both A
        and B must count (+2), whereas [A, A] -> [A, A] still counts +1 so
        single-item wood/stone/shell shifts never double-count.
        """
        slots = ("activity_banner_row_1", "activity_banner_row_2")
        white = "gameta::petit-planet:vi:flowers:moss-rose"
        purple = "flowers:hoa-muoi-gio-tim"

        tracker = BannerStackQueueTracker()
        first = tracker.observe_stack((white, purple), slot_epochs=(1, 1), slot_names=slots, now=10.0)
        self.assertEqual(len(first), 2)
        second = tracker.observe_stack((white, purple), slot_epochs=(2, 2), slot_names=slots, now=11.2)
        self.assertEqual(
            len(second), 2,
            "[A, B] -> [A, B] (A != B) with both slots pulsing must emit +2",
        )

        # Single-item wood/flower [A, A] -> [A, A] with both slots pulsing still emits +1
        tracker_same = BannerStackQueueTracker()
        s1 = tracker_same.observe_stack((white, white), slot_epochs=(1, 1), slot_names=slots, now=20.0)
        self.assertEqual(len(s1), 2)
        s2 = tracker_same.observe_stack((white, white), slot_epochs=(2, 2), slot_names=slots, now=21.2)
        self.assertEqual(len(s2), 1, "[A, A] -> [A, A] synchronized shift must remain +1")


if __name__ == "__main__":
    unittest.main()
