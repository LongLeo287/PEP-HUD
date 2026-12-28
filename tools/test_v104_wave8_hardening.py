# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 8 tests: Group 1 stability/UX quick-wins & Group 4 supply-chain/privacy hardening."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import io
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest
from unittest import mock
import uuid
from urllib.error import HTTPError

import numpy as np

from fishing_intelligence.app_main import SingleInstanceWakeGuard
from fishing_intelligence.display_hdr import _format_aspect_ratio, collect_fast_env_snapshot
from fishing_intelligence.issue_reporter import (
    build_redacted_diagnostic_preview,
    fetch_and_solve_relay_pow,
    solve_pow_challenge,
    submit_issue_via_relay,
)
from fishing_intelligence.live import (
    _NPC_DIALOG_BUBBLE,
    _RIGHT_CREAM_DRAWER,
    CaptureFrame,
    WindowsWindowCaptureProvider,
    _blocking_menu,
    is_bright_snow_or_sand_scene,
)
from fishing_intelligence.ocr import detect_cpu_topology, recommended_ort_intra_threads
from fishing_intelligence.overlay import DesktopOverlay
from fishing_intelligence.overlay_settings import OverlaySettings
from fishing_intelligence.updater import check_for_update


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _make_bgra_frame(width: int, height: int, bgr: tuple[int, int, int]) -> tuple[np.ndarray, CaptureFrame]:
    arr = np.empty((height, width, 4), dtype=np.uint8)
    arr[:, :, 0] = bgr[0]
    arr[:, :, 1] = bgr[1]
    arr[:, :, 2] = bgr[2]
    arr[:, :, 3] = 255
    frame = CaptureFrame(
        frame_id="synthetic",
        captured_at=datetime.now(timezone.utc),
        width=width,
        height=height,
        payload=arr.tobytes(),
        pixel_format="BGRA32",
        stride=width * 4,
    )
    return arr, frame


class Wave8Group1Tests(unittest.TestCase):
    def test_snow_and_bright_sand_scene_do_not_falsely_hide_hud(self) -> None:
        # 1. Bright Winter snowfield (cool/neutral bright white across viewport)
        _arr_snow, snow_frame = _make_bgra_frame(1280, 800, (249, 246, 244))  # BGR
        self.assertTrue(is_bright_snow_or_sand_scene(snow_frame))
        self.assertIsNone(_blocking_menu(snow_frame))

        # 2. Bright sunlit coastal sand (warm pale sand with zero dialog text)
        _arr_sand, sand_frame = _make_bgra_frame(1280, 800, (202, 232, 244))  # BGR
        self.assertTrue(is_bright_snow_or_sand_scene(sand_frame))
        self.assertIsNone(_blocking_menu(sand_frame))

        # 3. Genuine warm-cream NPC dialog bubble WITH dark text strokes on top of bright snow -> MUST hide ("dialog")
        arr_dlg, _ = _make_bgra_frame(1280, 800, (249, 246, 244))
        tmp_frame = CaptureFrame("tmp", datetime.now(timezone.utc), 1280, 800, arr_dlg.tobytes(), "BGRA32", 1280 * 4)
        bx, by, bw, bh = _NPC_DIALOG_BUBBLE.for_frame(tmp_frame)
        # Warm cream bubble fill (R=245, G=238, B=216 -> R-B=29 >= 8)
        arr_dlg[by : by + bh, bx : bx + bw, 0] = 216
        arr_dlg[by : by + bh, bx : bx + bw, 1] = 238
        arr_dlg[by : by + bh, bx : bx + bw, 2] = 245
        # Dark brown dialogue text glyphs (~2% of bubble area)
        arr_dlg[by + 20 : by + 28, bx + 40 : bx + bw - 40, :3] = (55, 65, 82)
        dlg_frame = CaptureFrame("dlg", datetime.now(timezone.utc), 1280, 800, arr_dlg.tobytes(), "BGRA32", 1280 * 4)
        self.assertEqual(_blocking_menu(dlg_frame), "dialog")

        # 4. Genuine right-side warm-cream drawer WITH dark item text on top of snow -> MUST hide ("menu")
        arr_menu, _ = _make_bgra_frame(1280, 800, (249, 246, 244))
        mx, my, mw, mh = _RIGHT_CREAM_DRAWER.for_frame(tmp_frame)
        arr_menu[my : my + mh, mx : mx + mw, 0] = 212
        arr_menu[my : my + mh, mx : mx + mw, 1] = 236
        arr_menu[my : my + mh, mx : mx + mw, 2] = 246
        arr_menu[my + 40 : my + 60, mx + 20 : mx + mw - 20, :3] = (60, 70, 85)
        menu_frame = CaptureFrame("menu", datetime.now(timezone.utc), 1280, 800, arr_menu.tobytes(), "BGRA32", 1280 * 4)
        self.assertEqual(_blocking_menu(menu_frame), "menu")

    def test_idle_release_2000ms_drops_capture_buffers_and_reacquires(self) -> None:
        class _DummyStream:
            def __init__(self) -> None:
                self.closed = False
                self.paused = False

            def pause(self) -> None:
                self.paused = True

            def resume(self) -> None:
                self.paused = False

            def close(self) -> None:
                self.closed = True

        class _DummyBackend:
            def find_window(self, title: str):
                return 12345

            def capture(self, handle: int):
                return (4, 4, b"\x00" * 64)

        now_val = [100.0]
        provider = WindowsWindowCaptureProvider(
            window_handle=12345,
            backend=_DummyBackend(),
        )
        provider._monotonic = lambda: now_val[0]
        stream = _DummyStream()
        provider._stream = stream
        provider._stream_handle = 12345
        _, sample_frame = _make_bgra_frame(16, 16, (10, 20, 30))
        provider._frame_ring.append(sample_frame)
        provider._last_captured_frames = (sample_frame,)

        # First idle tick starts the 2,000ms timer (should not drop yet)
        self.assertFalse(provider.note_target_idle(now=100.0, reason="minimized"))
        self.assertFalse(stream.closed)
        self.assertEqual(len(provider.frame_ring_buffer), 1)

        # At +1.5s (< 2.0s): still retained
        self.assertFalse(provider.note_target_idle(now=101.5, reason="minimized"))
        self.assertFalse(stream.closed)

        # At +2.05s (>= 2.0s): buffers & stream dropped!
        self.assertTrue(provider.note_target_idle(now=102.05, reason="minimized"))
        self.assertTrue(stream.closed)
        self.assertIsNone(provider._stream)
        self.assertEqual(len(provider.frame_ring_buffer), 0)
        self.assertEqual(provider.last_captured_frames, ())
        self.assertTrue(provider.capture_diagnostics["idle_released"])
        self.assertEqual(provider.capture_diagnostics["idle_release_count"], 1)

        # Foreground return clears idle state cleanly for re-acquisition
        provider.note_target_active()
        self.assertFalse(provider.capture_diagnostics["idle_released"])

    def test_pcore_ecore_onnx_thread_calibration_bounds(self) -> None:
        topo = detect_cpu_topology()
        self.assertGreaterEqual(topo["logical_cores"], 1)
        self.assertGreaterEqual(topo["physical_cores"], 1)
        # Default zero-arg call must log cleanly and stay bounded 2..4
        default_threads = recommended_ort_intra_threads()
        self.assertIn(default_threads, (2, 3, 4))

        # Hybrid Intel 13th/14th gen (6 P-cores + 8 E-cores) -> prefers P-cores, bounded 2..4
        hybrid_6p = {"logical_cores": 20, "physical_cores": 14, "p_cores": 6, "e_cores": 8, "hybrid": 1}
        self.assertIn(recommended_ort_intra_threads(topology=hybrid_6p), (2, 3, 4))
        self.assertEqual(recommended_ort_intra_threads(topology=hybrid_6p), 3)

        # Hybrid ultra-portable (2 P-cores + 8 E-cores) -> bounded to 2 (never expands onto E-cores)
        hybrid_2p = {"logical_cores": 12, "physical_cores": 10, "p_cores": 2, "e_cores": 8, "hybrid": 1}
        self.assertEqual(recommended_ort_intra_threads(topology=hybrid_2p), 2)

        # Hybrid high-end (8 P-cores + 16 E-cores) -> capped cleanly at 4
        hybrid_8p = {"logical_cores": 32, "physical_cores": 24, "p_cores": 8, "e_cores": 16, "hybrid": 1}
        self.assertEqual(recommended_ort_intra_threads(topology=hybrid_8p), 4)

        # Explicit cpu_count still preserves exact Wave 5 contract
        self.assertEqual(recommended_ort_intra_threads(8), 4)
        self.assertEqual(recommended_ort_intra_threads(4), 2)

    def test_activity_overlay_hover_pause_and_reduced_motion(self) -> None:
        win = DesktopOverlay.__new__(DesktopOverlay)
        win.settings = OverlaySettings(activity_auto_hide_seconds=4, hud_transition_ms=0, opacity=0.80)
        win.status_settings = win.settings
        win._visible = True
        win._stopped = False
        win._activity_idle_hidden = False
        win._activity_idle_explicit_override = False
        win._activity_anim = None
        win._activity_anim_after_id = None
        win._activity_hovered = False
        win._activity_hover_paused_at = None
        win._card_native_rect = (1000, 400, 320, 80)
        win._card_scale = 1.0
        win._native_hwnd = None
        win._activity_current_alpha = 0.80
        win._activity_current_dx = 0
        win._last_banner_at = 10.0

        hides: list[float] = []
        commits: list[tuple[int, int, float]] = []
        win._start_activity_hide_anim = lambda *, now=None: hides.append(float(now or 0.0))
        win._commit_activity_surface = lambda x, y, a, upload=False: commits.append((x, y, a)) or True
        win._cancel_activity_anim = lambda: None

        # At t=13.0 (3s elapsed < 4s limit), cursor hovers over card -> pauses countdown!
        self.assertFalse(win._check_activity_idle_hide(now=13.0, cursor_pos=(1100, 440)))
        self.assertTrue(win._activity_hovered)
        self.assertEqual(win._activity_hover_paused_at, 13.0)

        # At t=20.0 (would have expired at t=14.0!), still hovering -> MUST NOT hide!
        self.assertFalse(win._check_activity_idle_hide(now=20.0, cursor_pos=(1120, 440)))
        self.assertEqual(hides, [])

        # At t=21.0 cursor leaves -> shifted by 8.0s pause (new _last_banner_at = 18.0, elapsed = 3.0s < 4.0s)
        self.assertFalse(win._check_activity_idle_hide(now=21.0, cursor_pos=(10, 10)))
        self.assertFalse(win._activity_hovered)
        self.assertEqual(hides, [])

        # At t=22.2 (4.2s unpaused elapsed >= 4.0s) -> now triggers hide!
        self.assertTrue(win._check_activity_idle_hide(now=22.2, cursor_pos=(10, 10)))
        self.assertEqual(len(hides), 1)

        # Reduced Motion: _start_activity_update_anim commits immediately with zero animation dict
        win._start_activity_update_anim(0.80, now=25.0)
        self.assertIsNone(win._activity_anim)
        self.assertTrue(len(commits) >= 1)

    def test_single_instance_mutex_and_wake_event_zero_sockets(self) -> None:
        scope = f"wave8-test-{uuid.uuid4().hex}"
        g1 = SingleInstanceWakeGuard(scope_id=scope)
        g2 = SingleInstanceWakeGuard(scope_id=scope)
        try:
            self.assertTrue(g1.acquire())
            self.assertFalse(g1.poll_wake_requested())
            # Second instance cannot acquire primary mutex, signals wake event instead
            self.assertFalse(g2.acquire())
            self.assertTrue(g2.signal_existing())
            self.assertTrue(g1.poll_wake_requested())
            # Auto-reset event consumed cleanly
            self.assertFalse(g1.poll_wake_requested())
        finally:
            g2.release()
            g1.release()

        # After release, a new guard can acquire cleanly
        g3 = SingleInstanceWakeGuard(scope_id=scope)
        try:
            self.assertTrue(g3.acquire())
        finally:
            g3.release()

    def test_updater_etag_304_and_ttl_rate_limit_cache(self) -> None:
        payload = {
            "tag_name": "v1.0.5",
            "html_url": "https://github.com/LongLeo287/PEP-HUD/releases/tag/v1.0.5",
            "body": "Release notes",
            "assets": [
                {
                    "name": "PEP-HUD-v1.0.5-win64-portable.zip",
                    "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/PEP-HUD-v1.0.5-win64-portable.zip",
                    "size": 1024,
                },
                {
                    "name": "SHA256SUMS.txt",
                    "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.5/SHA256SUMS.txt",
                    "size": 64,
                },
            ],
        }
        calls: list[dict[str, str]] = []

        class _Resp:
            def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
                self.status = status
                self._body = body
                self.headers = headers

            def read(self) -> bytes:
                return self._body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_opener(req):
            hdrs = {k.lower(): v for k, v in req.header_items()}
            calls.append(hdrs)
            if hdrs.get("if-none-match") == 'W/"etag-v105"':
                raise HTTPError(req.full_url, 304, "Not Modified", {"ETag": 'W/"etag-v105"'}, io.BytesIO(b""))
            return _Resp(200, json.dumps(payload).encode("utf-8"), {"ETag": 'W/"etag-v105"'})

        with tempfile.TemporaryDirectory() as td:
            cache_file = pathlib.Path(td) / "update-check-cache.json"
            # 1. Cold check -> HTTP 200, saves ETag + payload
            r1 = check_for_update(
                current_version="1.0.4",
                edition="unified",
                opener=fake_opener,
                cache_path=cache_file,
                min_check_interval_s=300.0,
                now_epoch=1000.0,
            )
            self.assertEqual(r1.status, "update_available")
            self.assertEqual(len(calls), 1)
            self.assertTrue(cache_file.is_file())

            # 2. Second check within TTL -> 0 HTTP requests!
            r2 = check_for_update(
                current_version="1.0.4",
                edition="unified",
                opener=fake_opener,
                cache_path=cache_file,
                min_check_interval_s=300.0,
                now_epoch=1120.0,
            )
            self.assertEqual(r2.status, "update_available")
            self.assertEqual(len(calls), 1)

            # 3. Check after TTL -> sends If-None-Match, gets HTTP 304, reuses cached payload!
            r3 = check_for_update(
                current_version="1.0.4",
                edition="unified",
                opener=fake_opener,
                cache_path=cache_file,
                min_check_interval_s=300.0,
                now_epoch=1500.0,
            )
            self.assertEqual(r3.status, "update_available")
            self.assertEqual(r3.latest_version, "1.0.5")
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1].get("if-none-match"), 'W/"etag-v105"')

    def test_fast_win32_env_snapshot_under_50ms_zero_subprocess_zero_pii(self) -> None:
        self.assertEqual(_format_aspect_ratio(1920, 1080), "16:9")
        self.assertEqual(_format_aspect_ratio(2560, 1600), "16:10")
        self.assertEqual(_format_aspect_ratio(1024, 768), "4:3")
        self.assertEqual(_format_aspect_ratio(3440, 1440), "21:9")

        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("must never spawn subprocess")):
            with mock.patch.object(subprocess, "run", side_effect=AssertionError("must never spawn subprocess")):
                t0 = time.perf_counter()
                snap = collect_fast_env_snapshot(client_size=(1920, 1080))
                elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertLess(elapsed_ms, 50.0, f"env_snapshot took {elapsed_ms:.1f}ms (expected <50ms)")
        self.assertEqual(snap["client_aspect_ratio"], "16:9")
        self.assertIsInstance(snap["hdr_active"], bool)
        self.assertGreaterEqual(int(snap["display_count"]), 1)
        self.assertGreater(float(snap["dpi_scale"]), 0.0)
        serialized = json.dumps(snap).lower()
        username = (os.environ.get("USERNAME") or "").lower()
        computer = (os.environ.get("COMPUTERNAME") or "").lower()
        if username and len(username) >= 3:
            self.assertNotIn(username, serialized)
        if computer and len(computer) >= 3:
            self.assertNotIn(computer, serialized)
        self.assertNotIn(":\\", serialized)


class Wave8Group4SupplyChainTests(unittest.TestCase):
    def test_pow_solver_valid_nonce_bounds_and_legacy_fallback(self) -> None:
        nonce = solve_pow_challenge("pep-test-salt", 3)
        self.assertIsNotNone(nonce)
        digest = hashlib.sha256(f"pep-test-salt:{nonce}".encode("utf-8")).hexdigest()
        self.assertTrue(digest.startswith("000"), f"Invalid PoW digest: {digest}")

        # Abusive difficulty (> 6) fails closed immediately
        self.assertIsNone(solve_pow_challenge("pep-test-salt", 9))
        self.assertIsNone(solve_pow_challenge("", 2))

        with tempfile.TemporaryDirectory() as td:
            preview = build_redacted_diagnostic_preview(
                category="general",
                user_summary="Wave 8 PoW test",
                user_details="Details",
                data_dir=pathlib.Path(td),
            )
            # 1. Server supports PoW challenge -> POST includes verified pow {token, nonce}
            posted_payloads: list[dict] = []

            def fake_get(url, headers, timeout):
                self.assertIn("challenge=1", url)
                return 200, {"token": "tok-abc", "salt": "salt-xyz", "difficulty": 2}

            def fake_post(url, payload, headers, timeout):
                posted_payloads.append(dict(payload))
                return 201, {"ok": True, "issue_number": 99, "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/99"}

            res = submit_issue_via_relay(
                preview,
                consent_confirmed=True,
                http_get_fn=fake_get,
                http_post_fn=fake_post,
            )
            self.assertEqual(res.issue_number, 99)
            self.assertIn("pow", posted_payloads[0])
            pow_obj = posted_payloads[0]["pow"]
            self.assertEqual(pow_obj["token"], "tok-abc")
            d = hashlib.sha256(f"salt-xyz:{pow_obj['nonce']}".encode("utf-8")).hexdigest()
            self.assertTrue(d.startswith("00"))

            # 2. Legacy server returning 405 on GET ?challenge=1 -> fails open & POSTs without pow
            posted_legacy: list[dict] = []

            def fake_get_405(url, headers, timeout):
                return 405, {"error": "method_not_allowed"}

            def fake_post_legacy(url, payload, headers, timeout):
                posted_legacy.append(dict(payload))
                return 201, {"ok": True, "issue_number": 100, "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/100"}

            res2 = submit_issue_via_relay(
                preview,
                consent_confirmed=True,
                http_get_fn=fake_get_405,
                http_post_fn=fake_post_legacy,
            )
            self.assertEqual(res2.issue_number, 100)
            self.assertNotIn("pow", posted_legacy[0])

    def test_privacy_md_winget_templates_and_ci_security_wiring(self) -> None:
        privacy_md = (REPO_ROOT / "PRIVACY.md").read_text(encoding="utf-8")
        for needle in (
            "Zero Telemetry",
            "./data/",
            "https://api.github.com/repos/LongLeo287/PEP-HUD/releases/latest",
            "https://github.com/LongLeo287/PEP-HUD/releases/download/",
            "https://pep-hud.vercel.app/api/report",
            "SHA-256",
        ):
            self.assertIn(needle, privacy_md)

        self.assertIn("PRIVACY.md", (REPO_ROOT / "README.md").read_text(encoding="utf-8"))
        self.assertIn("PRIVACY.md", (REPO_ROOT / "README.en.md").read_text(encoding="utf-8"))

        winget_dir = REPO_ROOT / "packaging" / "winget"
        for fname in (
            "LongLeo287.PEPHUD.yaml",
            "LongLeo287.PEPHUD.installer.yaml",
            "LongLeo287.PEPHUD.locale.en-US.yaml",
        ):
            p = winget_dir / fname
            self.assertTrue(p.is_file(), f"Missing WinGet template: {p}")
        inst_yaml = (winget_dir / "LongLeo287.PEPHUD.installer.yaml").read_text(encoding="utf-8")
        self.assertIn("InstallerType: inno", inst_yaml)
        self.assertIn("PEP-HUD-v1.0.4-win64-Setup.exe", inst_yaml)
        self.assertIn("SignPath Foundation", inst_yaml)

        ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertIn("trufflesecurity/trufflehog", ci_yml)
        self.assertIn("aquasecurity/trivy-action", ci_yml)
        self.assertIn("tools/test_v104_wave8_hardening.py", ci_yml)

        rel_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("aquasecurity/trivy-action", rel_yml)
        self.assertIn("cyclonedx", rel_yml)
        self.assertIn("sbom.cdx.json", rel_yml)


if __name__ == "__main__":
    unittest.main()
