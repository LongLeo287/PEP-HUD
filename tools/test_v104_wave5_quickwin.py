# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unit & adversarial tests for PEP HUD v1.0.4 Wave 5 Clean-Room Optimization & Reliability Pack.

Covers all 6 deliverables:
1. ONNX Runtime CPU efficiency (`allow_spinning="0"`, bounded threads, `.optimized.onnx` disk cache,
   read-only fail-open, and 6-model / 8-script OCR accuracy parity).
2. OpenCV CPU-only enforcement (`setUseOpenCL(False)`, `setNumThreads(1)`) + core CV ops.
3. Overlay Win32/PIL `RGBa -> BGRa` C-speed premultiplication & persistent `HBITMAP` +
   `SourceConstantAlpha` zero-upload fade/slide ticks.
4. `faulthandler` crash diagnostics (`crash.log` 1 MiB rotation + clean-exit marker),
   symlink/junction-safe `prune_old_logs` retention, and `.broken-YYYYMMDD_HHMMSS` corrupt JSON preservation.
5. Win32 System Tray `TaskbarCreated` auto-recovery preserving tooltip & red-dot state.
6. Streamer-safe UID capture (`IsHungAppWindow` + `PrintWindow`, zero UID-mask flicker) and
   Co-op return / overflow-bag generic summary toast filter (with normal catch/gather non-regression).
"""

from __future__ import annotations

import ctypes
from datetime import datetime, timezone
import faulthandler
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from fishing_intelligence.activity import ActivityBannerRecognizer
from fishing_intelligence.catch_panel import (
    CatchPanelFrame,
    CatchPanelRecognizer,
    PanelOwnership,
    is_coop_overflow_bag_toast,
)
from fishing_intelligence.cleanup import load_cleanup_settings
from fishing_intelligence.database import BUNDLED_CATALOG, LocalDatabase
from fishing_intelligence.error_log import (
    CRASH_FAULTHANDLER_LOG_NAME,
    disable_crash_faulthandler,
    enable_crash_faulthandler,
    prune_old_logs,
)
from fishing_intelligence.hud_render import Win32LayeredSurface, premultiply_rgba_to_bgra
from fishing_intelligence.live import WindowCaptureError, _GraphicsWindowCaptureBackend
from fishing_intelligence.ocr import (
    OnnxOcrProvider,
    build_ort_session_options,
    configure_opencv_cpu_only,
    ort_optimized_model_cache_path,
    recommended_ort_intra_threads,
)
from fishing_intelligence.orders import OrderStore
from fishing_intelligence.overlay import DesktopOverlay
from fishing_intelligence.overlay_settings import OverlaySettingsStore, preserve_corrupt_json
from fishing_intelligence.tray import Win32SystemTray


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestWave5OnnxAndOpenCv(unittest.TestCase):
    """Deliverables 1 & 2: ONNX Runtime CPU efficiency + OpenCV CPU-only enforcement."""

    def test_ort_thread_cap_and_allow_spinning_disabled(self) -> None:
        self.assertEqual(recommended_ort_intra_threads(2), 2)
        self.assertEqual(recommended_ort_intra_threads(4), 2)
        self.assertEqual(recommended_ort_intra_threads(6), 3)
        self.assertEqual(recommended_ort_intra_threads(8), 4)
        self.assertEqual(recommended_ort_intra_threads(16), 4)

        opts = build_ort_session_options(intra_op_num_threads=3, inter_op_num_threads=1)
        self.assertEqual(opts.intra_op_num_threads, 3)
        self.assertEqual(opts.inter_op_num_threads, 1)
        self.assertFalse(opts.enable_cpu_mem_arena)
        self.assertEqual(opts.get_session_config_entry("session.intra_op.allow_spinning"), "0")

    def test_ort_optimized_disk_cache_and_6_model_8_script_accuracy_parity(self) -> None:
        vi_font_path = REPO_ROOT / "assets" / "fonts" / "BeVietnamPro-Regular.ttf"
        cjk_font_path = REPO_ROOT / "assets" / "fonts" / "NotoSansCJK-Regular.ttc"
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"

        def _render_sample(text: str, font_candidates: list[Path]) -> Image.Image:
            img = Image.new("RGB", (560, 100), (255, 255, 255))
            draw = ImageDraw.Draw(img)
            font = None
            for cand in font_candidates:
                if cand.is_file():
                    try:
                        font = ImageFont.truetype(str(cand), 40)
                        break
                    except OSError:
                        continue
            self.assertIsNotNone(font, f"No font available for {text!r}")
            draw.text((28, 22), text, fill=(20, 20, 20), font=font)
            return img

        # Verify all 6 models (det + 5 recognizers: latin, cjk, ko, eslav/ru, th) across 8 scripts
        samples: list[tuple[str, str, list[Path], str]] = [
            ("vi-VN", "Cá Chép Vàng", [vi_font_path, win_fonts / "arial.ttf"], "Cá Chép"),
            ("en-US", "Golden Carp 2026", [vi_font_path, win_fonts / "arial.ttf"], "Golden Carp"),
            ("zh-CN", "金色鲤鱼", [cjk_font_path, win_fonts / "msyh.ttc"], "鲤"),
            ("zh-TW", "金色鯉魚", [cjk_font_path, win_fonts / "msjh.ttc"], "鯉"),
            ("ja-JP", "タイのさかな", [cjk_font_path, win_fonts / "meiryo.ttc", win_fonts / "msgothic.ttc"], "さかな"),
            ("ko-KR", "황금 잉어", [win_fonts / "malgun.ttf", cjk_font_path], "황금"),
            ("ru-RU", "Золотой карп", [win_fonts / "arial.ttf", win_fonts / "segoeui.ttf"], "Золотой"),
            ("th-TH", "ปลาทอง", [win_fonts / "tahoma.ttf", win_fonts / "LeelawUI.ttf"], "ปลา"),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            # Cold + warm cache verification on vi-VN
            p_cold = OnnxOcrProvider(language="vi-VN", data_dir=td)
            self.assertEqual(
                p_cold._engine.text_det.session.session.get_session_options().get_session_config_entry(
                    "session.intra_op.allow_spinning"
                ),
                "0",
            )
            self.assertEqual(
                p_cold._engine.text_rec.session.session.get_session_options().get_session_config_entry(
                    "session.intra_op.allow_spinning"
                ),
                "0",
            )
            ort_cache_dir = td / "cache" / "ort"
            cached = list(ort_cache_dir.glob("*.optimized.onnx"))
            self.assertEqual(len(cached), 2)

            p_warm = OnnxOcrProvider(language="vi-VN", data_dir=td)
            vi_img = _render_sample("Cá Chép Vàng", [vi_font_path])
            cold_txt = " ".join(t for t, _ in p_cold._read_lines(vi_img))
            warm_txt = " ".join(t for t, _ in p_warm._read_lines(vi_img))
            self.assertEqual(cold_txt, warm_txt)
            self.assertIn("Cá", warm_txt)

            # Verify all 8 scripts across all 6 ONNX models
            for lang, text, fonts, expected_sub in samples:
                prov = p_warm if lang == "vi-VN" else OnnxOcrProvider(language=lang, data_dir=td)
                self.assertEqual(
                    prov._rec_session.get_session_options().get_session_config_entry(
                        "session.intra_op.allow_spinning"
                    ),
                    "0",
                )
                img = _render_sample(text, fonts)
                recognized = " ".join(t for t, _ in prov._read_lines(img))
                self.assertIn(
                    expected_sub.casefold(),
                    recognized.casefold(),
                    f"OCR parity mismatch for {lang}: expected {expected_sub!r} in {recognized!r}",
                )

            # All 6 unique ONNX models (1 det + 5 recs) cached cleanly under cache/ort/
            self.assertGreaterEqual(len(list(ort_cache_dir.glob("*.optimized.onnx"))), 6)

            # Fail-open check: unwritable cache path returns None cleanly without crashing
            with mock.patch("pathlib.Path.mkdir", side_effect=PermissionError("read-only")):
                self.assertIsNone(
                    ort_optimized_model_cache_path(
                        REPO_ROOT / "models" / "ocr" / "ch_PP-OCRv5_det_mobile.onnx",
                        data_dir=td,
                    )
                )

    def test_opencv_cpu_only_enforcement_and_core_ops(self) -> None:
        import cv2

        info = configure_opencv_cpu_only()
        self.assertTrue(info["available"])
        self.assertFalse(info["opencl"])
        self.assertEqual(info["threads"], 1)
        self.assertFalse(bool(cv2.ocl.useOpenCL()))
        self.assertEqual(int(cv2.getNumThreads()), 1)

        # Verify core OpenCV operations used by PEP HUD work cleanly without videoio DLLs
        sample = np.full((48, 64, 3), 128, dtype=np.uint8)
        sample[12:24, 16:32] = (20, 180, 240)
        bgr = cv2.cvtColor(sample, cv2.COLOR_RGB2BGR)
        resized = cv2.resize(bgr, (32, 24), interpolation=cv2.INTER_AREA)
        diff = cv2.absdiff(resized, resized)
        self.assertEqual(int(diff.max()), 0)
        res = cv2.matchTemplate(resized, resized[6:12, 8:16], cv2.TM_CCOEFF_NORMED)
        self.assertGreater(float(res.max()), 0.99)
        ok_enc, buf = cv2.imencode(".png", resized)
        self.assertTrue(ok_enc)
        dec = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        self.assertIsNotNone(dec)
        self.assertEqual(dec.shape, resized.shape)


class TestWave5OverlayFastPath(unittest.TestCase):
    """Deliverable 3: Pillow RGBa -> BGRa C-speed premultiply + persistent HBITMAP fade/slide."""

    def test_premultiply_rgba_to_bgra_pixel_exact_and_zero_halo(self) -> None:
        pixels = np.array(
            [[
                [255, 128, 64, 0],     # transparent -> MUST be exact (0, 0, 0, 0) (zero dark halo)
                [255, 255, 255, 0],    # white transparent -> exact (0, 0, 0, 0)
                [255, 128, 64, 1],     # near-transparent
                [255, 128, 64, 127],   # mid-low alpha
                [255, 128, 64, 128],   # half alpha
                [200, 100, 50, 254],   # near-opaque
                [12, 34, 56, 255],     # opaque -> exact (B=56, G=34, R=12, A=255)
            ]],
            dtype=np.uint8,
        )
        img = Image.fromarray(pixels, mode="RGBA")
        out = premultiply_rgba_to_bgra(img)
        self.assertEqual(len(out), pixels.shape[1] * 4)

        arr = np.frombuffer(out, dtype=np.uint8).reshape(1, pixels.shape[1], 4)
        # Exact zero-halo invariant for all alpha == 0 pixels
        self.assertEqual(tuple(arr[0, 0]), (0, 0, 0, 0))
        self.assertEqual(tuple(arr[0, 1]), (0, 0, 0, 0))
        # Opaque pixel exact BGRA channel order
        self.assertEqual(tuple(arr[0, 6]), (56, 34, 12, 255))
        # Every premultiplied channel <= alpha and within ±1 of exact integer rounding
        for idx in range(pixels.shape[1]):
            r, g, b, a = [int(v) for v in pixels[0, idx]]
            ob, og, or_, oa = [int(v) for v in arr[0, idx]]
            self.assertEqual(oa, a)
            self.assertLessEqual(ob, a)
            self.assertLessEqual(og, a)
            self.assertLessEqual(or_, a)
            self.assertLessEqual(abs(ob - ((b * a + 127) // 255)), 1)
            self.assertLessEqual(abs(og - ((g * a + 127) // 255)), 1)
            self.assertLessEqual(abs(or_ - ((r * a + 127) // 255)), 1)

    def test_persistent_hbitmap_cached_fade_and_slide_zero_reupload(self) -> None:
        surface = Win32LayeredSurface()
        img = Image.new("RGBA", (64, 32), (240, 200, 80, 220))
        ulw_calls: list[tuple[int, int, int, int, int]] = []
        dib_allocs = {"count": 0}
        backing_buf = ctypes.create_string_buffer(64 * 32 * 4)

        class _FakeUser32:
            GetDC = mock.MagicMock(return_value=111)
            ReleaseDC = mock.MagicMock(return_value=1)
            GetWindowLongW = mock.MagicMock(return_value=0)
            SetWindowLongW = mock.MagicMock(return_value=0)
            SetWindowPos = mock.MagicMock(return_value=1)
            SetWindowRgn = mock.MagicMock(return_value=1)

            def UpdateLayeredWindow(self, hwnd, _hdc_s, pt_dst, sz, _hdc_m, _pt_src, _ck, blend, _flags):
                ulw_calls.append((
                    int(pt_dst._obj.x),
                    int(pt_dst._obj.y),
                    int(sz._obj.cx),
                    int(sz._obj.cy),
                    int(blend._obj.SourceConstantAlpha),
                ))
                return 1

        class _FakeGdi32:
            CreateCompatibleDC = mock.MagicMock(return_value=222)
            SelectObject = mock.MagicMock(return_value=333)
            DeleteObject = mock.MagicMock(return_value=1)
            DeleteDC = mock.MagicMock(return_value=1)

            def CreateDIBSection(self, _hdc, _bmi, _usage, bits_ptr_ref, _sec, _off):
                dib_allocs["count"] += 1
                bits_ptr_ref._obj.value = ctypes.addressof(backing_buf)
                return 444

        fake_u32 = _FakeUser32()
        fake_g32 = _FakeGdi32()
        with (
            mock.patch("fishing_intelligence.hud_render._private_win32_dll", side_effect=lambda n: fake_u32 if n == "user32" else fake_g32),
            mock.patch.object(Win32LayeredSurface, "_configure_win32", return_value=None),
        ):
            # Initial commit allocates 1 DIB and uploads once
            self.assertTrue(surface.commit(9999, img, 100, 200, alpha=0.0, content_key=("v1",)))
            self.assertEqual(dib_allocs["count"], 1)
            self.assertEqual(surface.upload_count, 1)

            # 5 fade/slide ticks via update_transform: ZERO DIB reallocations, ZERO pixel uploads!
            for step in range(1, 6):
                self.assertTrue(surface.update_transform(9999, 100 + step * 4, 200, alpha=step * 0.2))
            self.assertEqual(dib_allocs["count"], 1)
            self.assertEqual(surface.upload_count, 1)
            self.assertEqual(surface.transform_count, 5)
            # Same content_key commit also reuses cached HBITMAP (0 re-uploads)
            self.assertTrue(surface.commit(9999, img, 120, 200, alpha=1.0, content_key=("v1",)))
            self.assertEqual(dib_allocs["count"], 1)
            self.assertEqual(surface.upload_count, 1)
            # Verify SourceConstantAlpha & pptDst progressed smoothly
            self.assertEqual(ulw_calls[0], (100, 200, 64, 32, 0))
            self.assertEqual(ulw_calls[-1], (120, 200, 64, 32, 255))


class TestWave5CrashLogsAndCorruptJson(unittest.TestCase):
    """Deliverable 4: faulthandler crash.log, symlink-safe log retention, and .broken- JSON backup."""

    def test_faulthandler_rotation_and_clean_exit_marker(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            logs_dir = td / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            crash_log = logs_dir / CRASH_FAULTHANDLER_LOG_NAME
            # Seed oversized crash.log (> max_bytes) to test 1 MiB rotation
            crash_log.write_bytes(b"X" * 2048)

            try:
                out_path = enable_crash_faulthandler(td, max_bytes=1024)
                self.assertEqual(out_path, crash_log.resolve())
                self.assertTrue(faulthandler.is_enabled())
                self.assertTrue((logs_dir / f"{CRASH_FAULTHANDLER_LOG_NAME}.1").is_file())
            finally:
                disable_crash_faulthandler(clean_exit=True)

            self.assertFalse(faulthandler.is_enabled())
            content = crash_log.read_text(encoding="utf-8")
            self.assertIn("session_start", content)
            self.assertIn("clean_exit", content)

    def test_log_retention_age_size_protection_and_symlink_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            logs_dir = td / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            outside = td / "outside-secret.log"
            outside.write_text("DO NOT DELETE", encoding="utf-8")

            now = time.time()
            # 1. Protected: today's log, yesterday's log, and aged crash.log
            today_log = logs_dir / "today.log"
            today_log.write_bytes(b"A" * 5000)
            os.utime(today_log, (now - 3600, now - 3600))

            yest_log = logs_dir / "yesterday.log"
            yest_log.write_bytes(b"B" * 5000)
            os.utime(yest_log, (now - 30 * 3600, now - 30 * 3600))

            crash_log = logs_dir / CRASH_FAULTHANDLER_LOG_NAME
            crash_log.write_bytes(b"C" * 5000)
            os.utime(crash_log, (now - 30 * 86400, now - 30 * 86400))

            # 2. Expired (>14d) log -> must be deleted
            expired_log = logs_dir / "old-20d.log"
            expired_log.write_bytes(b"D" * 4000)
            os.utime(expired_log, (now - 20 * 86400, now - 20 * 86400))

            # 3. Medium-age logs (5d & 4d) exceeding small byte budget -> oldest pruned first
            med_old = logs_dir / "med-5d.log"
            med_old.write_bytes(b"E" * 20_000)
            os.utime(med_old, (now - 5 * 86400, now - 5 * 86400))

            med_new = logs_dir / "med-4d.log"
            med_new.write_bytes(b"F" * 6_000)
            os.utime(med_new, (now - 4 * 86400, now - 4 * 86400))

            # 4. Adversarial symlink/reparse point -> MUST NOT be followed or unlinked
            fake_link = logs_dir / "link-old.log"
            fake_link.write_bytes(b"L" * 50_000)
            os.utime(fake_link, (now - 40 * 86400, now - 40 * 86400))

            real_is_sym = __import__("fishing_intelligence.error_log", fromlist=["_is_symlink_or_junction"])._is_symlink_or_junction

            def _mock_sym(p: Path) -> bool:
                if Path(p).name == "link-old.log":
                    return True
                return real_is_sym(p)

            with mock.patch("fishing_intelligence.error_log._is_symlink_or_junction", side_effect=_mock_sym):
                deleted = prune_old_logs(td, max_age_days=14, max_total_bytes=25_000, now_ts=now)

            deleted_names = {p.name for p in deleted}
            self.assertIn("old-20d.log", deleted_names)
            self.assertIn("med-5d.log", deleted_names)
            # Protected & symlink entries survive completely untouched
            self.assertTrue(today_log.is_file())
            self.assertTrue(yest_log.is_file())
            self.assertTrue(crash_log.is_file())
            self.assertTrue(med_new.is_file())
            self.assertTrue(fake_link.is_file())
            self.assertTrue(outside.is_file())

    def test_corrupt_json_preserved_as_broken_timestamp_before_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            # 1. OverlaySettingsStore preserves corrupt settings JSON before falling back to defaults
            settings_p = td / "overlay-settings.json"
            settings_p.write_text("{corrupt power-loss json", encoding="utf-8")
            res = OverlaySettingsStore(settings_p).load_with_status()
            self.assertIsNotNone(res.settings)
            broken_settings = list(td.glob("overlay-settings.json.broken-*"))
            self.assertEqual(len(broken_settings), 1)
            self.assertEqual(broken_settings[0].read_text(encoding="utf-8"), "{corrupt power-loss json")

            # 2. OrderStore preserves corrupt orders.json
            orders_p = td / "orders.json"
            orders_p.write_text("{truncated orders", encoding="utf-8")
            OrderStore(orders_p).load()
            broken_orders = list(td.glob("orders.json.broken-*"))
            self.assertEqual(len(broken_orders), 1)
            self.assertEqual(broken_orders[0].read_text(encoding="utf-8"), "{truncated orders")

            # 3. Cleanup settings preserves corrupt cleanup-settings.json
            cleanup_p = td / "cleanup-settings.json"
            cleanup_p.write_text("[not an object", encoding="utf-8")
            load_cleanup_settings(td)
            broken_cleanup = list(td.glob("cleanup-settings.json.broken-*"))
            self.assertEqual(len(broken_cleanup), 1)

            # 4. Direct helper deterministic timestamp format
            fixed = datetime(2026, 12, 28, 6, 15, 30)
            p = td / "profiles.json"
            p.write_text("{bad", encoding="utf-8")
            saved = preserve_corrupt_json(p, now=fixed)
            self.assertIsNotNone(saved)
            self.assertEqual(saved.name, "profiles.json.broken-20261228_061530")


class TestWave5TrayStreamerAndCoopFilter(unittest.TestCase):
    """Deliverables 5 & 6: TaskbarCreated tray recovery, Streamer UID PrintWindow, Co-op toast filter."""

    def test_tray_taskbar_created_readds_icon_with_red_dot_and_tooltip(self) -> None:
        tray = Win32SystemTray(version="1.0.4", locale="vi")
        tray._hwnd = 12345
        tray._hicon = 77
        tray._owns_hicon = False
        tray._icon_path = REPO_ROOT / "assets" / "branding" / "pep-hud.ico"
        tray._update_available = True
        tray._latest_version = "1.0.5"

        calls: list[tuple[int, str, int]] = []

        class _FakeShell32:
            def Shell_NotifyIconW(self, msg: int, nid_ref) -> int:
                nid = nid_ref._obj
                calls.append((int(msg), str(nid.szTip), int(nid.hIcon)))
                return 1

        tray._shell32 = _FakeShell32()
        tray._user32 = mock.MagicMock()

        with mock.patch("fishing_intelligence.tray._load_tray_hicon", return_value=(888, True)) as mock_load:
            ok = tray.handle_taskbar_created()
            self.assertTrue(ok)
            mock_load.assert_called_once()
            self.assertTrue(mock_load.call_args.kwargs.get("has_update"))
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], 0x00000000)  # NIM_ADD
            self.assertIn("1.0.5", calls[0][1])
            self.assertEqual(calls[0][2], 888)

    def test_streamer_safe_uid_capture_checks_is_hung_and_never_flickers_uid_mask(self) -> None:
        class _FakeUser32:
            def __init__(self, hung: bool) -> None:
                self.hung = hung
                self.hung_checks = 0

            def IsWindow(self, _hwnd) -> int:
                return 1

            def IsIconic(self, _hwnd) -> int:
                return 0

            def IsHungAppWindow(self, _hwnd) -> int:
                self.hung_checks += 1
                return 1 if self.hung else 0

        # 1. Hung target -> skips PrintWindow immediately without stalling
        backend_hung = object.__new__(_GraphicsWindowCaptureBackend)
        backend_hung.user32 = _FakeUser32(hung=True)
        with mock.patch.object(backend_hung, "capture_gdi_client") as mock_gdi:
            with self.assertRaises(WindowCaptureError) as ctx:
                backend_hung.capture_streamer_safe_uid(555)
            self.assertIn("IsHungAppWindow", str(ctx.exception))
            mock_gdi.assert_not_called()
            self.assertGreaterEqual(backend_hung.user32.hung_checks, 1)

        # 2. Responsive target -> captures directly via capture_gdi_client (PrintWindow)
        backend_ok = object.__new__(_GraphicsWindowCaptureBackend)
        backend_ok.user32 = _FakeUser32(hung=False)
        with mock.patch.object(
            backend_ok,
            "capture_gdi_client",
            return_value=(320, 180, b"\x00" * (320 * 180 * 4), "gdi_printwindow"),
        ) as mock_gdi:
            w, h, raw = backend_ok.capture_streamer_safe_uid(555)
            self.assertEqual((w, h), (320, 180))
            self.assertEqual(len(raw), 320 * 180 * 4)
            mock_gdi.assert_called_once_with(555)

        # 3. DesktopOverlay.trigger_uid_rescan keeps _uid_mask_visible True (ZERO shield flicker!)
        fake_ov = object.__new__(DesktopOverlay)
        fake_ov.uid_adapter = mock.MagicMock()
        fake_ov._uid_mask_visible = True
        fake_ov._stopped = False
        fake_ov._validated_target = object()
        fake_ov._executor = object()
        fake_ov._pending = None
        fake_ov._pending_bg_uid = None
        fake_ov._hide_uid_mask = mock.MagicMock()
        fake_ov._maybe_run_background_uid_probe = mock.MagicMock()

        fake_ov.trigger_uid_rescan(allow_prefix_switch=True)
        fake_ov._hide_uid_mask.assert_not_called()
        self.assertTrue(fake_ov._uid_mask_visible)
        fake_ov._maybe_run_background_uid_probe.assert_called_once()

    def test_coop_return_overflow_bag_toast_filter_and_normal_catch_non_regression(self) -> None:
        # Generic Co-op return / overflow-bag summary toasts MUST be filtered fail-closed
        blocked_toasts = [
            "Obtained",
            "Obtained: 12 items",
            "Items returned to bag",
            "Backpack is full — items sent to mail",
            "Đã nhận vật phẩm từ đảo bạn",
            "Túi đầy — đã gửi qua thư",
            "获得了 8 个物品",
            "背包已满，已发送至邮箱",
            "獲得しました",
            "획득했습니다",
        ]
        for text in blocked_toasts:
            self.assertTrue(
                is_coop_overflow_bag_toast(text),
                f"Expected Co-op/overflow toast to be filtered: {text!r}",
            )

        # Legitimate normal catches & gathers (including ×2/×3 bursts) MUST NOT be filtered
        normal_banners = [
            "Cá Chép",
            "Cá Thu ×3",
            "Cành Cây ×2",
            "Golden Carp",
            "Sea Bream x2",
            "Tôm Hùm",
            "Gỗ Cứng ×3",
        ]
        for text in normal_banners:
            self.assertFalse(
                is_coop_overflow_bag_toast(text, anchor_name="activity_banner_row_1"),
                f"Normal catch/gather must NOT be filtered: {text!r}",
            )

        # Verify integration inside CatchPanelRecognizer & ActivityBannerRecognizer with real catalog
        now = datetime.now(timezone.utc)
        with LocalDatabase(BUNDLED_CATALOG, read_only=True) as db:
            catch_rec = CatchPanelRecognizer(db)
            act_rec = ActivityBannerRecognizer(db)

            toast_panel = CatchPanelFrame(
                frame_id="coop-toast-1",
                captured_at=now,
                roi=(0, 0, 200, 40),
                panel_visible=True,
                panel_changed=True,
                ocr_text="Đã nhận — trả về túi",
                ocr_confidence=0.98,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="single-line local",
                result_presence="candidate",
                anchor_name="activity_banner_row_1",
            )
            ev_catch = catch_rec.recognize(toast_panel)
            self.assertEqual(ev_catch.observation_status, "not_observed")
            self.assertIn("co-op", (ev_catch.diagnostics or "").casefold())
            self.assertIsNone(act_rec.recognize(toast_panel))

            # Pick a real verified fish from the catalog and confirm normal catch still recognizes cleanly
            fish_row = db.connection.execute(
                "SELECT canonical_id, canonical_name FROM catalog_entities WHERE category='fish' LIMIT 1"
            ).fetchone()
            self.assertIsNotNone(fish_row)
            normal_panel = CatchPanelFrame(
                frame_id="normal-catch-1",
                captured_at=now,
                roi=(0, 0, 200, 40),
                panel_visible=True,
                panel_changed=True,
                ocr_text=str(fish_row["canonical_name"]),
                ocr_confidence=0.97,
                catch_count=2,
                ownership=PanelOwnership.LOCAL_PLAYER,
                ownership_evidence="single-line local",
                result_presence="candidate",
                anchor_name="activity_banner_row_1",
            )
            ev_normal = catch_rec.recognize(normal_panel)
            self.assertEqual(ev_normal.observation_status, "recognized")
            self.assertEqual(ev_normal.canonical_id, fish_row["canonical_id"])
            self.assertEqual(ev_normal.catch_count, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
