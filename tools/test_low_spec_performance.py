# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Low-spec and full-load CPU, RAM, slot cache, and high-DPI OCR performance benchmarks."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gc
import os
from pathlib import Path
import sys
import tempfile
import time
import tracemalloc
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from fishing_intelligence.activity import ActivityBannerRecognizer
from fishing_intelligence.database import BUNDLED_CATALOG, LocalDatabase
from fishing_intelligence.live import (
    DEFAULT_CAPTURE_RING_SIZE,
    LiveCatchPanelAdapter,
    RegionOfInterest,
    THREAD_PRIORITY_BELOW_NORMAL,
    WindowsWindowCaptureProvider,
    _ribbon_row_rect,
    extract_slot_foreground_signature,
    same_slot_foreground_signature,
    set_current_thread_below_normal_priority,
    trim_idle_working_set,
)
from fishing_intelligence.observer import CaptureFrame, OcrResult, VisionResult
from fishing_intelligence.ocr import (
    BANNER_CROP_MAX_HEIGHT,
    BANNER_CROP_TARGET_HEIGHT,
    LIVE_OCR_INTER_OP_THREADS,
    LIVE_OCR_INTRA_OP_THREADS,
    OnnxOcrProvider,
    build_ort_session_options,
    downscale_high_dpi_banner_crop,
)
from fishing_intelligence.overlay import (
    BELOW_NORMAL_PRIORITY_CLASS,
    DesktopOverlay,
    OverlayRender,
    OverlaySettings,
    Rect,
    set_process_below_normal_priority,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
BASE_NOW = datetime(2026, 12, 29, 6, 0, 0, tzinfo=timezone.utc)


def _load_font(candidates: list[Path], size: int) -> ImageFont.FreeTypeFont:
    for cand in candidates:
        if cand.is_file():
            try:
                return ImageFont.truetype(str(cand), size)
            except OSError:
                continue
    raise AssertionError(f"No font available from {candidates}")


def _render_translucent_banner_frame(
    frame_id: str,
    *,
    text: str,
    icon_rgb: tuple[int, int, int],
    bg_seed: int,
    captured_monotonic: float,
    font: ImageFont.FreeTypeFont,
) -> CaptureFrame:
    w, h = 2560, 1600
    rng = np.random.default_rng(bg_seed)
    img = np.zeros((h, w, 4), dtype=np.uint8)
    img[:, :, 3] = 255
    roi = (0, 854, 667, 100)
    x, y, rw, rh = roi

    patch_h, patch_w = 12, 48
    foliage_small = np.zeros((patch_h, patch_w, 3), dtype=np.uint8)
    palette = (
        (45, 130, 55),
        (75, 165, 65),
        (110, 155, 80),
        (95, 125, 160),
        (150, 130, 75),
        (40, 105, 120),
    )
    for py in range(patch_h):
        for px in range(patch_w):
            base = palette[int(rng.integers(0, len(palette)))]
            jitter = rng.integers(-18, 19, size=3)
            foliage_small[py, px] = np.clip(np.array(base) + jitter, 15, 220)
    foliage = np.asarray(
        Image.fromarray(foliage_small, mode="RGB").resize((rw, rh), Image.Resampling.BILINEAR),
        dtype=np.float32,
    )
    ribbon_tint = np.array([34.0, 38.0, 44.0], dtype=np.float32)
    blended = np.clip(0.55 * ribbon_tint + 0.45 * foliage, 0, 255).astype(np.uint8)

    pil_row = Image.fromarray(blended, mode="RGB")
    draw = ImageDraw.Draw(pil_row)
    probe = CaptureFrame(frame_id, BASE_NOW, w, h, None, "BGRA32", w * 4, (0, 0, w, h))
    ix, iy, iw, ih = _ribbon_row_rect(probe, roi, "icon")
    gx, gy, gw, gh = _ribbon_row_rect(probe, roi, "glyphs")

    cx0 = ix - x + 10
    cy0 = iy - y + 6
    cx1 = ix - x + iw - 10
    cy1 = iy - y + ih - 6
    draw.ellipse((cx0, cy0, cx1, cy1), fill=icon_rgb, outline=(235, 235, 235), width=2)
    mid_x = (cx0 + cx1) // 2
    mid_y = (cy0 + cy1) // 2
    accent = (
        max(0, min(255, icon_rgb[0] + 40)),
        max(0, min(255, icon_rgb[1] - 35)),
        max(0, min(255, icon_rgb[2] + 30)),
    )
    draw.rectangle((mid_x - 10, mid_y - 10, mid_x + 10, mid_y + 10), fill=accent)

    text_x = gx - x + 6
    text_y = gy - y + 6
    draw.text((text_x, text_y), text, fill=(248, 248, 248), font=font)

    row_rgb = np.asarray(pil_row, dtype=np.uint8)
    img[y:y + rh, x:x + rw, 0] = row_rgb[:, :, 2]
    img[y:y + rh, x:x + rw, 1] = row_rgb[:, :, 1]
    img[y:y + rh, x:x + rw, 2] = row_rgb[:, :, 0]
    img[y:y + rh, x:x + rw, 3] = 255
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


class TestLowSpecAndFullLoadPerformance(unittest.TestCase):
    def test_priority_helper_and_strict_single_thread_onnx(self) -> None:
        self.assertEqual(BELOW_NORMAL_PRIORITY_CLASS, 0x00004000)
        self.assertEqual(THREAD_PRIORITY_BELOW_NORMAL, -1)
        self.assertEqual(LIVE_OCR_INTRA_OP_THREADS, 1)
        self.assertEqual(LIVE_OCR_INTER_OP_THREADS, 1)

        if sys.platform == "win32":
            mock_k32 = MagicMock()
            mock_k32.GetCurrentProcess.return_value = 1234
            mock_k32.SetPriorityClass.return_value = 1
            with patch("fishing_intelligence.overlay._private_win32_dll", return_value=mock_k32):
                self.assertTrue(set_process_below_normal_priority())
            mock_k32.SetPriorityClass.assert_called_once_with(1234, BELOW_NORMAL_PRIORITY_CLASS)

            mock_k32_fail = MagicMock()
            mock_k32_fail.GetCurrentProcess.side_effect = OSError("denied")
            with patch("fishing_intelligence.overlay._private_win32_dll", return_value=mock_k32_fail):
                self.assertFalse(set_process_below_normal_priority())

            mock_tk32 = MagicMock()
            mock_tk32.GetCurrentThread.return_value = 5678
            mock_tk32.SetThreadPriority.return_value = 1
            with patch("fishing_intelligence.live.ctypes.WinDLL", return_value=mock_tk32):
                self.assertTrue(set_current_thread_below_normal_priority())
            mock_tk32.SetThreadPriority.assert_called_once_with(5678, THREAD_PRIORITY_BELOW_NORMAL)
        else:
            self.assertFalse(set_process_below_normal_priority())
            self.assertFalse(set_current_thread_below_normal_priority())

        overlay_src = (REPO_ROOT / "fishing_intelligence" / "overlay.py").read_text(encoding="utf-8")
        self.assertIn("initializer=set_current_thread_below_normal_priority", overlay_src)
        self.assertNotIn("_set_process_below_normal_priority()", overlay_src)
        mgr_src = (REPO_ROOT / "fishing_intelligence" / "manager_window.py").read_text(encoding="utf-8")
        self.assertNotIn("BELOW_NORMAL_PRIORITY_CLASS", mgr_src)

        import onnxruntime

        opts = build_ort_session_options()
        self.assertEqual(opts.intra_op_num_threads, 1)
        self.assertEqual(opts.inter_op_num_threads, 1)
        self.assertEqual(opts.execution_mode, onnxruntime.ExecutionMode.ORT_SEQUENTIAL)
        self.assertFalse(opts.enable_cpu_mem_arena)
        self.assertEqual(opts.get_session_config_entry("session.intra_op.allow_spinning"), "0")
        self.assertEqual(opts.get_session_config_entry("session.inter_op.allow_spinning"), "0")

        with tempfile.TemporaryDirectory() as tmp:
            provider = OnnxOcrProvider(language="vi-VN", data_dir=Path(tmp))
            self.assertEqual(provider.intra_op_num_threads, 1)
            self.assertEqual(provider.inter_op_num_threads, 1)
            for sess in (provider._det_session, provider._rec_session):
                so = sess.get_session_options()
                self.assertEqual(so.intra_op_num_threads, 1)
                self.assertEqual(so.inter_op_num_threads, 1)
                self.assertEqual(so.execution_mode, onnxruntime.ExecutionMode.ORT_SEQUENTIAL)
                self.assertFalse(so.enable_cpu_mem_arena)
                self.assertEqual(sess.get_providers(), ["CPUExecutionProvider"])

    def test_capture_ring_buffer_diet_and_bounded_memory_200_frames(self) -> None:
        self.assertLessEqual(DEFAULT_CAPTURE_RING_SIZE, 4)
        self.assertEqual(DEFAULT_CAPTURE_RING_SIZE, 4)

        overlay_src = (REPO_ROOT / "fishing_intelligence" / "overlay.py").read_text(encoding="utf-8")
        self.assertIn("frame_ring_size=4", overlay_src)

        w, h = 2560, 1600
        frame_bytes = w * h * 4

        class _Synthetic2560Backend:
            def __init__(self) -> None:
                self.seq = 0

            def find_window(self, _title: str) -> int:
                return 4242

            def capture(self, _hwnd: int) -> tuple[int, int, bytes]:
                self.seq += 1
                buf = bytearray(frame_bytes)
                buf[0] = self.seq & 0xFF
                buf[1] = 80
                buf[2] = 120
                return w, h, bytes(buf)

        provider = WindowsWindowCaptureProvider(
            window_handle=4242,
            backend=_Synthetic2560Backend(),
            frame_ring_size=DEFAULT_CAPTURE_RING_SIZE,
            diagnostic_ring_size=1,
        )
        self.assertLessEqual(provider.capture_diagnostics["ring_buffer_size"], 4)

        gc.collect()
        tracemalloc.start()
        try:
            snap0 = tracemalloc.take_snapshot()
            for idx in range(200):
                fr = provider.capture()
                self.assertEqual(fr.width, w)
                self.assertEqual(fr.height, h)
                self.assertLessEqual(len(provider.frame_ring_buffer), 4)
                provider.release_frame_buffers()
                self.assertEqual(len(provider.frame_ring_buffer), 0)
                self.assertEqual(provider.last_captured_frames, ())
                del fr
            gc.collect()
            current_bytes, _peak_bytes = tracemalloc.get_traced_memory()
            snap1 = tracemalloc.take_snapshot()
            diff_bytes = sum(stat.size_diff for stat in snap1.compare_to(snap0, "filename"))
        finally:
            tracemalloc.stop()

        self.assertLess(current_bytes, 64 * 1024 * 1024)
        self.assertLess(diff_bytes, 64 * 1024 * 1024)
        self.assertEqual(provider.capture_diagnostics["capture_count"], 200)
        self.assertEqual(provider.capture_diagnostics["frames_last_capture"], 1)

        self.assertIsInstance(trim_idle_working_set(), bool)
        self.assertFalse(provider.note_target_idle(now=10.0, reason="minimized"))
        self.assertTrue(provider.note_target_idle(now=13.0, reason="minimized"))
        self.assertTrue(provider.capture_diagnostics["idle_released"])

    def test_moving_background_foreground_slot_cache_skip_rate_and_instant_new_item(self) -> None:
        vi_font = _load_font(
            [
                REPO_ROOT / "assets" / "fonts" / "BeVietnamPro-Regular.ttf",
                Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf",
            ],
            38,
        )
        roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))
        cids = {
            "Mảnh Gỗ Vỡ": "wood:manh-go-vo",
            "Gỗ Tuyết Tùng": "wood:go-tuyet-tung",
            "Nguyệt Quý Xanh": "flowers:nguyet-quy-xanh",
            "Nguyệt Quý Đỏ": "flowers:nguyet-quy-do",
        }

        banner_ocr_calls: list[str] = []

        class _SlotCachedCountingOcr:
            diagnostic = "slot-cached-counting-ocr"
            _enable_slot_cache = True
            _last_read_banner_upper_half = False
            _last_read_banner_subline_ink = False
            _last_read_banner_has_line2 = False
            _last_read_banner_left_x_ratio = 0.16
            _last_read_banner_box_geometry_checked = True

            def __init__(self) -> None:
                self.cache_hits = 0
                self.active_label = "Mảnh Gỗ Vỡ"

            def read_banner(self, frame, _vision, _resolve, *, primary_only=False, max_variants=None):
                banner_ocr_calls.append(frame.frame_id)
                lbl = self.active_label
                return OcrResult(
                    texts={"catch_name": lbl},
                    confidence=0.97,
                    diagnostic=self.diagnostic,
                    field_confidence={"catch_name": 0.97},
                    lines={"catch_name": ((lbl, 0.97),)},
                )

            def read(self, _frame, _vision):
                return OcrResult(texts={}, confidence=0.0, diagnostic=self.diagnostic, field_confidence={})

        ocr = _SlotCachedCountingOcr()
        adapter = LiveCatchPanelAdapter(
            MagicMock(),
            (roi,),
            ocr=ocr,
            identity_resolver=lambda _t: None,
            activity_identity_resolver=lambda t: cids.get(t),
            overlay_sampling=True,
            local_name="Hero",
        )

        wood_frames = [
            _render_translucent_banner_frame(
                f"foliage-{i}",
                text="Mảnh Gỗ Vỡ",
                icon_rgb=(176, 118, 66),
                bg_seed=1000 + i * 37,
                captured_monotonic=100.0 + 0.1 * i,
                font=vi_font,
            )
            for i in range(20)
        ]

        t0 = time.perf_counter()
        from fishing_intelligence.live import _bgr

        rect0 = roi.for_frame(wood_frames[0])
        nrect0 = _ribbon_row_rect(wood_frames[0], rect0, "name")
        irect0 = _ribbon_row_rect(wood_frames[0], rect0, "icon")
        sig0 = extract_slot_foreground_signature(_bgr(wood_frames[0], nrect0), _bgr(wood_frames[0], irect0))
        sig_ms = (time.perf_counter() - t0) * 1000.0
        self.assertIsNotNone(sig0)
        self.assertLess(sig_ms, 15.0)

        for fr in wood_frames:
            adapter.observe_many(fr, gameplay_hud_verified=True, backlog_pressure=False)

        skips = int(adapter.diagnostics["slot_cache_skips"])
        skip_rate = skips / 20.0
        self.assertGreaterEqual(skip_rate, 0.80, f"Expected >=80% OCR skip rate, got {skip_rate:.2%} (calls={len(banner_ocr_calls)})")
        self.assertEqual(len(banner_ocr_calls), 1)
        self.assertGreaterEqual(ocr.cache_hits, 16)

        ocr.active_label = "Gỗ Tuyết Tùng"
        frame_21 = _render_translucent_banner_frame(
            "new-item-21",
            text="Gỗ Tuyết Tùng",
            icon_rgb=(88, 145, 78),
            bg_seed=9999,
            captured_monotonic=102.0,
            font=vi_font,
        )
        calls_before_21 = len(banner_ocr_calls)
        panels_21 = adapter.observe_many(frame_21, gameplay_hud_verified=True, backlog_pressure=False)
        self.assertEqual(len(banner_ocr_calls), calls_before_21 + 1, "New item on frame 21 must trigger OCR in 1 frame")
        self.assertTrue(
            any(p.panel_visible and p.ocr_text == "Gỗ Tuyết Tùng" for p in panels_21),
            f"Expected instant detection of Gỗ Tuyết Tùng on frame 21, got {panels_21}",
        )

        f_blue = _render_translucent_banner_frame(
            "flower-blue",
            text="Nguyệt Quý Xanh",
            icon_rgb=(65, 130, 235),
            bg_seed=201,
            captured_monotonic=103.0,
            font=vi_font,
        )
        f_red = _render_translucent_banner_frame(
            "flower-red",
            text="Nguyệt Quý Đỏ",
            icon_rgb=(220, 62, 74),
            bg_seed=202,
            captured_monotonic=103.1,
            font=vi_font,
        )
        sig_blue = extract_slot_foreground_signature(_bgr(f_blue, nrect0), _bgr(f_blue, irect0))
        sig_red = extract_slot_foreground_signature(_bgr(f_red, nrect0), _bgr(f_red, irect0))
        self.assertFalse(same_slot_foreground_signature(sig_blue, sig_red))

    def test_high_dpi_667x100_downscale_100pct_real_onnx_accuracy(self) -> None:
        vi_font_path = REPO_ROOT / "assets" / "fonts" / "BeVietnamPro-Regular.ttf"
        cjk_font_path = REPO_ROOT / "assets" / "fonts" / "NotoSansCJK-Regular.ttc"
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

        sample_667 = Image.new("RGB", (667, 100), (42, 46, 52))
        scaled = downscale_high_dpi_banner_crop(sample_667)
        self.assertEqual(scaled.height, BANNER_CROP_TARGET_HEIGHT)
        self.assertLess(scaled.width, sample_667.width)

        sample_68 = Image.new("RGB", (500, BANNER_CROP_MAX_HEIGHT), (42, 46, 52))
        self.assertIs(downscale_high_dpi_banner_crop(sample_68), sample_68)

        vi_cases: list[tuple[str, str]] = [
            ("Mảnh Gỗ Vỡ", "wood:manh-go-vo"),
            ("Gỗ Tuyết Tùng", "wood:go-tuyet-tung"),
            ("Nguyệt Quý Xanh", "flowers:nguyet-quy-xanh"),
        ]
        script_cases: list[tuple[str, str, list[Path], str]] = [
            ("en-US", "Golden Carp", [vi_font_path, win_fonts / "arial.ttf"], "Golden Carp"),
            ("th-TH", "ปลาทอง", [win_fonts / "tahoma.ttf", win_fonts / "LeelawUI.ttf"], "ปลาทอง"),
            ("ja-JP", "タイのさかな", [cjk_font_path, win_fonts / "meiryo.ttc", win_fonts / "msgothic.ttc"], "さかな"),
            ("zh-CN", "金色鲤鱼", [cjk_font_path, win_fonts / "msyh.ttc"], "金色鲤鱼"),
            ("ko-KR", "황금 잉어", [win_fonts / "malgun.ttf", cjk_font_path], "황금"),
            ("ru-RU", "Золотой карп", [win_fonts / "arial.ttf", win_fonts / "segoeui.ttf"], "Золотой"),
        ]

        providers: dict[str, OnnxOcrProvider] = {}
        with tempfile.TemporaryDirectory() as tmp, LocalDatabase(BUNDLED_CATALOG, read_only=True) as db:
            td = Path(tmp)
            vi_rec = ActivityBannerRecognizer(db, game_language="vi")
            vi_prov = OnnxOcrProvider(language="vi-VN", data_dir=td)
            providers["vi-VN"] = vi_prov
            vi_font = _load_font([vi_font_path, win_fonts / "arial.ttf"], 42)
            for vi_text, expected_cid in vi_cases:
                crop = Image.new("RGB", (667, 100), (42, 46, 52))
                ImageDraw.Draw(crop).text((28, 24), vi_text, fill=(248, 248, 248), font=vi_font)
                arr = np.asarray(crop, dtype=np.uint8)
                bgra = np.dstack([arr[:, :, 2], arr[:, :, 1], arr[:, :, 0], np.full((100, 667), 255, dtype=np.uint8)])
                fr = CaptureFrame("vi-hd", BASE_NOW, 667, 100, bgra.tobytes(), "BGRA32", 667 * 4)
                res = vi_prov.read_banner(
                    fr,
                    VisionResult(True, 1.0, {"catch_name": (0, 0, 667, 100)}),
                    vi_rec.resolve_catalog_id,
                )
                matched_cids = {
                    vi_rec.resolve_catalog_id(lbl)
                    for lbl, _sc in res.lines.get("catch_name", ())
                    if vi_rec.resolve_catalog_id(lbl)
                }
                self.assertIn(
                    expected_cid,
                    matched_cids,
                    f"High-DPI 667x100 downscale failed for vi-VN {vi_text!r}: lines={res.lines.get('catch_name')!r}",
                )

            for lang, text, font_cands, expected_sub in script_cases:
                if lang not in providers:
                    providers[lang] = OnnxOcrProvider(language=lang, data_dir=td)
                prov = providers[lang]
                crop = Image.new("RGB", (667, 100), (42, 46, 52))
                draw = ImageDraw.Draw(crop)
                font = _load_font(font_cands, 42)
                draw.text((28, 24), text, fill=(248, 248, 248), font=font)

                prov._current_banner_variant = "crop"
                try:
                    lines = prov._read_banner_lines(crop, lambda s, exp=expected_sub: exp in s)
                finally:
                    prov._current_banner_variant = None
                joined = " ".join(lbl for lbl, _sc in lines)
                self.assertIn(
                    expected_sub,
                    joined,
                    f"High-DPI 667x100 downscale failed for {lang} {text!r}: got {lines!r}",
                )

    def test_backpressure_coalescing_and_zero_idle_pil_redraws(self) -> None:
        vi_font = _load_font(
            [
                REPO_ROOT / "assets" / "fonts" / "BeVietnamPro-Regular.ttf",
                Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "arial.ttf",
            ],
            38,
        )
        rois = (
            RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600)),
            RegionOfInterest("activity_banner_row_2", (0, 954, 667, 100), reference_size=(2560, 1600)),
        )
        batch = [
            _render_translucent_banner_frame(
                f"bp-{i}",
                text="Mảnh Gỗ Vỡ" if i < 4 else "Gỗ Tuyết Tùng",
                icon_rgb=(176, 118, 66) if i < 4 else (88, 145, 78),
                bg_seed=500 + i * 19,
                captured_monotonic=200.0 + 0.1 * i,
                font=vi_font,
            )
            for i in range(6)
        ]
        kept, decimated = DesktopOverlay._decimate_replay_batch(
            batch, rois, backlog_pressure=True, max_kept=4,
        )
        self.assertGreaterEqual(decimated, 2)
        self.assertLessEqual(len(kept), 4)
        self.assertEqual(kept[-1].frame_id, "bp-5")
        self.assertTrue(any(f.frame_id == "bp-4" for f in kept))

        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov._status_canvas = SimpleNamespace(delete=lambda *_a, **_k: None)
        ov._status_draw_key = None
        ov._status_layered_key = None
        ov._status_layered_image = None
        ov.status_settings = OverlaySettings()
        ov._ui_font_family = "Segoe UI"
        ov._active_app_language = lambda: "vi"

        render_a = OverlayRender(
            surface="status",
            panel=Rect(0, 0, 420, 40),
            reserved_regions=(),
            scale=1.0,
            lines=("Wood 10",),
            accent="#2F6FED",
            status_chips=(),
            status_rows=(),
        )
        ov._draw_status(render_a)
        first_key = ov._status_draw_key
        self.assertIsNotNone(first_key)

        delete_calls = 0

        def _count_delete(*_a, **_k) -> None:
            nonlocal delete_calls
            delete_calls += 1

        ov._status_canvas = SimpleNamespace(delete=_count_delete)
        for _ in range(10):
            ov._draw_status(render_a)
        self.assertEqual(delete_calls, 0, "Idle repeated _draw_status calls must perform 0 redraws")

        render_b = OverlayRender(
            surface="status",
            panel=Rect(0, 0, 460, 40),
            reserved_regions=(),
            scale=1.0,
            lines=("Wood 11",),
            accent="#2F6FED",
            status_chips=(),
            status_rows=(),
        )
        ov._draw_status(render_b)
        self.assertEqual(delete_calls, 1)

    def test_fast_overlay_renders_2560x1600_gate_and_zero_block_ui_ticks(self) -> None:
        import statistics
        from fishing_intelligence.checklist_overlay_render import (
            ChecklistOverlayViewState,
            render_checklist_overlay_image,
        )
        from fishing_intelligence.daily_checklist import ChecklistOverlayItem
        from fishing_intelligence.hud_render import (
            StatusPillSpec,
            StatusTextRun,
            render_activity_layered_image,
            render_status_bar_image,
        )
        from fishing_intelligence.live import (
            GameplaySurfaceGate,
            _ESC_KEY,
            _GAMEPLAY_KEYS,
            _pending_reward_rows,
            detect_status_dock_tier,
        )
        from fishing_intelligence.orders_overlay_render import (
            OrdersOverlayViewState,
            render_orders_overlay_image,
        )
        from fishing_intelligence.ui_theme import resolve_theme

        tok = resolve_theme("dark")
        pills = [
            StatusPillSpec("system", 10, 8, 520, 28, inline_charms=(("clock", 26, 22, 16), ("stamina", 260, 22, 16), ("coins", 390, 22, 16))),
            StatusPillSpec("fish", 10, 44, 175, 28, sprite_box=(16, 48, 38, 70), tier_gems=(("purple", 110, 58, 12), ("gold", 145, 58, 12))),
            StatusPillSpec("shellfish", 195, 44, 165, 28, sprite_box=(201, 48, 223, 70)),
            StatusPillSpec("insect", 370, 44, 160, 28, sprite_box=(376, 48, 398, 70)),
        ]
        runs = [
            StatusTextRun(40, 22, "12:58", "foreground"),
            StatusTextRun(120, 22, "01:23:45", "foreground"),
            StatusTextRun(278, 22, "142", "stamina"),
            StatusTextRun(408, 22, "12.450 xu", "coins"),
            StatusTextRun(44, 58, "Cá 48", "foreground"),
            StatusTextRun(122, 58, "12", "tier_purple"),
            StatusTextRun(156, 58, "3", "tier_gold"),
            StatusTextRun(229, 58, "Biển 29", "foreground"),
            StatusTextRun(404, 58, "Côn trùng 18", "foreground"),
        ]
        render_status_bar_image(560, 84, pills, tok, scale=1.33, transparent_outer=True, row_dividers=(40,), text_runs=runs, text_px=15, locale="vi")
        st_times = []
        for _ in range(10):
            t0 = time.perf_counter()
            img = render_status_bar_image(560, 84, pills, tok, scale=1.33, transparent_outer=True, row_dividers=(40,), text_runs=runs, text_px=15, locale="vi")
            st_times.append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual(img.size, (560, 84))
        self.assertLess(statistics.median(st_times), 15.0)

        ord_state = OrdersOverlayViewState(
            mode="active",
            order_id="ord-1",
            order_code="#001",
            customer_name="Demo",
            categories=(
                {"category": "fish", "count": 42, "target": 100, "progress_ratio": 0.42, "progress_text": "42/100", "completed": False},
                {"category": "shore_creature", "count": 88, "target": 100, "progress_ratio": 0.88, "progress_text": "88/100", "completed": False},
                {"category": "bug", "count": 50, "target": 50, "progress_ratio": 1.0, "progress_text": "50/50", "completed": True},
            ),
            elapsed_seconds=900.0,
            queued_count=1,
        )
        render_orders_overlay_image(ord_state, tok, scale=1.33, alt_hover=True, hovered_button="pause", locale="vi")
        ord_times = []
        for _ in range(10):
            t0 = time.perf_counter()
            render_orders_overlay_image(ord_state, tok, scale=1.33, alt_hover=True, hovered_button="pause", locale="vi")
            ord_times.append((time.perf_counter() - t0) * 1000.0)
        self.assertLess(statistics.median(ord_times), 18.0)

        chk_items = tuple(
            ChecklistOverlayItem(
                item_key=f"task:t{i}",
                title=f"Daily Task {i}",
                stage="phone",
                kind="checkbox",
                count=0,
                target=1,
                completed=False,
                completed_at=None,
                fading=False,
                grace_remaining_s=0.0,
            )
            for i in range(6)
        )
        blur_st = ChecklistOverlayViewState(
            mode="pre_reset_blur",
            items=chk_items[:4],
            seconds_to_reset=180,
            daily_period_key="2026-12-30",
            compact_blur=True,
            show_countdown=True,
            remaining_count=4,
            total_pinned_count=6,
        )
        render_checklist_overlay_image(blur_st, tok, scale=1.33, locale="vi")
        blur_times = []
        for sec in range(179, 169, -1):
            st_tick = ChecklistOverlayViewState(
                mode="pre_reset_blur",
                items=chk_items[:4],
                seconds_to_reset=sec,
                daily_period_key="2026-12-30",
                compact_blur=True,
                show_countdown=True,
                remaining_count=4,
                total_pinned_count=6,
            )
            t0 = time.perf_counter()
            render_checklist_overlay_image(st_tick, tok, scale=1.33, locale="vi")
            blur_times.append((time.perf_counter() - t0) * 1000.0)
        self.assertLess(statistics.median(blur_times), 12.0)

        render_activity_layered_image(
            320, 74, tok,
            title="Cá Hồi Vân ×1",
            meta_lines=("Tím · 420 xu", "Sông · Cả ngày"),
            title_px=15, detail_px=12, header_left=82, icon_tile=(0, 0, 74, 74),
            fallback_sprite_key="fish", scale=1.33, tier="purple", locale="vi",
        )
        act_times = []
        for _ in range(10):
            t0 = time.perf_counter()
            img_a, _ = render_activity_layered_image(
                320, 74, tok,
                title="Cá Hồi Vân ×1",
                meta_lines=("Tím · 420 xu", "Sông · Cả ngày"),
                title_px=15, detail_px=12, header_left=82, icon_tile=(0, 0, 74, 74),
                fallback_sprite_key="fish", scale=1.33, tier="purple", locale="vi",
            )
            act_times.append((time.perf_counter() - t0) * 1000.0)
            self.assertEqual(img_a.size, (320, 74))
        self.assertLess(statistics.median(act_times), 15.0)

        arr = np.full((1600, 2560, 4), 120, dtype=np.uint8)
        nf = CaptureFrame("nf-bench", BASE_NOW, 2560, 1600, arr.tobytes(), "BGRA32", 2560 * 4)
        gate = GameplaySurfaceGate(hysteresis_frames=3)
        gate.inspect(nf)
        detect_status_dock_tier(nf)
        _pending_reward_rows(nf)
        gate_times = []
        for _ in range(10):
            t0 = time.perf_counter()
            gate.inspect(nf)
            detect_status_dock_tier(nf)
            _pending_reward_rows(nf)
            gate_times.append((time.perf_counter() - t0) * 1000.0)
        self.assertLess(statistics.median(gate_times), 35.0)

        arr_gp = arr.copy()
        for roi in (_ESC_KEY, *_GAMEPLAY_KEYS):
            rx, ry, rw, rh = roi.map_to(2560, 1600)
            arr_gp[ry:ry + rh, rx:rx + rw, 0:3] = (60, 75, 90)
            arr_gp[ry + rh // 3:ry + rh // 3 + max(2, rh // 4), rx + rw // 4:rx + 3 * rw // 4, 0:3] = (190, 220, 235)
        gp = CaptureFrame("gp-bench", BASE_NOW, 2560, 1600, arr_gp.tobytes(), "BGRA32", 2560 * 4)
        gate.inspect(gp)
        gp_times = []
        for _ in range(10):
            t0 = time.perf_counter()
            ev = gate.inspect(gp)
            gp_times.append((time.perf_counter() - t0) * 1000.0)
            self.assertTrue(ev.active)
        self.assertLess(statistics.median(gp_times), 12.0)

        ov_rf = DesktopOverlay.__new__(DesktopOverlay)
        ov_rf._stopped = False
        ov_rf._executor = SimpleNamespace()
        ov_rf._pending = SimpleNamespace(done=lambda: False)
        ov_rf._gameplay_active = True
        ov_rf._published_scene_stamp = None
        ov_rf.target_validator = None
        ov_rf._scene_expired = lambda: False
        ov_rf._scene_blocked_since = lambda _s: False
        tick_calls = 0

        def _fail_tick() -> None:
            nonlocal tick_calls
            tick_calls += 1

        ov_rf._tick_status = _fail_tick
        ov_rf._reload_settings = _fail_tick
        scheduled = 0

        def _count_sched() -> None:
            nonlocal scheduled
            scheduled += 1

        ov_rf._schedule_refresh = _count_sched
        t0 = time.perf_counter()
        for _ in range(100):
            ov_rf.refresh()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(tick_calls, 0)
        self.assertEqual(scheduled, 100)
        self.assertLess(elapsed_ms, 20.0)


if __name__ == "__main__":
    unittest.main()
