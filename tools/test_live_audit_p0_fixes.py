# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused regression tests for P0-P3 live pipeline audit fixes."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock

import numpy as np

from fishing_intelligence.activity import ActivityEvent
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.icon_matcher import CatalogIconMatcher
from fishing_intelligence.live import (
    CaptureFrame,
    LiveCatchPanelAdapter,
    RegionOfInterest,
    WgcFallbackRequired,
    WindowCaptureError,
    WindowsWindowCaptureProvider,
)
from fishing_intelligence.ocr import OcrResult
from fishing_intelligence.orders import OrderManager, OrderStore
from fishing_intelligence.overlay import DesktopOverlay, FarmTimerController
from fishing_intelligence.overlay_history import OverlayHistory

BASE_NOW = datetime(2026, 12, 26, 21, 23, 25, tzinfo=timezone.utc)


def _bgra_bytes(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    arr = np.zeros((height, width, 4), dtype=np.uint8)
    arr[:, :, 0] = rgb[2]
    arr[:, :, 1] = rgb[1]
    arr[:, :, 2] = rgb[0]
    arr[:, :, 3] = 255
    return arr.tobytes()


class _FakeWgcStream:
    def __init__(self, backend: "_FakeCaptureBackend", *, rgb: tuple[int, int, int] = (40, 120, 180)) -> None:
        self._backend = backend
        self.rgb = rgb
        self.capture_tier = "wgc_win11_24h2"
        self.closed = False
        self.client_pixels = True

    def drain_frames(self):
        if self._backend.wgc_fail:
            raise WgcFallbackRequired("wgc_win11_24h2 returned no frames within 2.5 seconds")
        return ((64, 64, _bgra_bytes(64, 64, self.rgb)),)

    def close(self) -> None:
        self.closed = True


class _FakeGdiFallbackStream:
    def __init__(self, *, rgb: tuple[int, int, int] = (0, 0, 0)) -> None:
        self.rgb = rgb
        self.capture_tier = "gdi_printwindow"
        self.closed = False
        self.client_pixels = True

    def drain_frames(self):
        return ((64, 64, _bgra_bytes(64, 64, self.rgb)),)

    def close(self) -> None:
        self.closed = True


class _FakeCaptureBackend:
    def __init__(self) -> None:
        self.wgc_fail = False
        self.gdi_rgb = (0, 0, 0)
        self.wgc_starts = 0
        self.fallback_starts = 0
        self.fallback_reasons: list[str] = []

    def start_stream(self, _handle: int):
        self.wgc_starts += 1
        return _FakeWgcStream(self)

    def start_fallback_stream(self, _handle: int, *, reason: str = ""):
        self.fallback_starts += 1
        self.fallback_reasons.append(reason)
        return _FakeGdiFallbackStream(rgb=self.gdi_rgb)


def _make_event(
    *,
    frame_id: str,
    event_type: str,
    canonical_id: str,
    name: str,
    category: str,
    offset_s: float = 0.0,
    banner_id: str | None = None,
    quantity: int | None = None,
) -> ActivityEvent:
    return ActivityEvent(
        frame_id=frame_id,
        occurred_at=BASE_NOW + timedelta(seconds=offset_s),
        event_type=event_type,
        canonical_id=canonical_id,
        name=name,
        category=category,
        confidence=0.96,
        ownership=PanelOwnership.LOCAL_PLAYER,
        ownership_evidence="local_single_line",
        source="Banner",
        source_roi=(0, 854, 667, 100),
        banner_id=banner_id or f"activity_banner_row_1:{canonical_id}",
        quantity=quantity,
    )


class TestP0WgcStickyFallbackRecovery(unittest.TestCase):
    def test_wgc_transient_timeout_recovers_on_refocus_handle_change_and_cooldown(self) -> None:
        backend = _FakeCaptureBackend()
        now_box = [100.0]
        provider = WindowsWindowCaptureProvider(backend=backend, window_handle=111)
        provider._monotonic = lambda: now_box[0]

        # 1) Transient WGC timeout -> falls back temporarily to GDI (non-black here)
        backend.wgc_fail = True
        backend.gdi_rgb = (25, 35, 45)
        frame1 = provider.capture()
        self.assertIsNotNone(frame1)
        self.assertEqual(backend.wgc_starts, 1)
        self.assertEqual(backend.fallback_starts, 1)
        self.assertTrue(provider.capture_diagnostics["gdi_fallback_active"])
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 1)

        # 2) During cooldown, subsequent captures stay on fallback (no spin-loop)
        now_box[0] = 102.0
        provider.capture()
        self.assertEqual(backend.wgc_starts, 1)

        # 3) Cooldown expires (5s on strike 1) -> retries WGC and recovers!
        # A single brief WGC frame does NOT immediately clear strike history (prevents Win11 thrash);
        # sustained healthy WGC delivery (>= 30s) resets wgc_fallback_strikes cleanly to 0.
        backend.wgc_fail = False
        now_box[0] = 106.0
        provider.capture()
        self.assertEqual(backend.wgc_starts, 2)
        self.assertFalse(provider.capture_diagnostics["gdi_fallback_active"])
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 1)
        now_box[0] = 136.5
        provider.capture()
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 0)

        # 4) Another transient timeout -> notify_target_refocus immediately retries WGC!
        backend.wgc_fail = True
        now_box[0] = 150.0
        provider.capture()
        self.assertTrue(provider.capture_diagnostics["gdi_fallback_active"])
        backend.wgc_fail = False
        self.assertTrue(provider.notify_target_refocus(reason="alt_tab_return"))
        now_box[0] = 150.2
        provider.capture()
        self.assertEqual(backend.wgc_starts, 3)
        self.assertFalse(provider.capture_diagnostics["gdi_fallback_active"])

        # 5) Target HWND change clears fallback immediately too
        backend.wgc_fail = True
        now_box[0] = 160.0
        provider.capture()
        self.assertTrue(provider.capture_diagnostics["gdi_fallback_active"])
        backend.wgc_fail = False
        provider.window_handle = 222
        now_box[0] = 160.5
        provider.capture()
        self.assertEqual(backend.wgc_starts, 4)
        self.assertFalse(provider.capture_diagnostics["gdi_fallback_active"])

    def test_consecutive_black_gdi_frames_force_wgc_retry_with_bounded_backoff(self) -> None:
        backend = _FakeCaptureBackend()
        now_box = [200.0]
        provider = WindowsWindowCaptureProvider(backend=backend, window_handle=333)
        provider._monotonic = lambda: now_box[0]

        # Strike 1: WGC times out -> PrintWindow yields all-black frames (GPU game)
        backend.wgc_fail = True
        backend.gdi_rgb = (0, 0, 0)
        provider.capture()  # black #1
        self.assertTrue(provider.capture_diagnostics["gdi_fallback_active"])
        now_box[0] = 200.2
        provider.capture()  # black #2
        now_box[0] = 200.4
        provider.capture()  # black #3 -> clears fallback immediately on strike 1!
        self.assertFalse(provider.capture_diagnostics["gdi_fallback_active"])

        # Next capture immediately retries WGC; sustained healthy WGC resets strikes to 0!
        backend.wgc_fail = False
        now_box[0] = 200.6
        provider.capture()
        self.assertEqual(backend.wgc_starts, 2)
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 1)
        now_box[0] = 231.0
        provider.capture()
        self.assertEqual(provider.capture_diagnostics["wgc_fallback_strikes"], 0)

        # Repeated genuine WGC failures + black GDI frames apply bounded backoff (15s -> 30s -> 60s max)
        backend.wgc_fail = True
        now_box[0] = 300.0
        for expected_retry_backoff in (0.0, 15.0, 30.0, 60.0, 60.0):
            # 3 black frames trigger fallback clear
            provider.capture()
            provider.capture()
            provider.capture()
            self.assertFalse(provider.capture_diagnostics["gdi_fallback_active"])
            if expected_retry_backoff > 0.0:
                with self.assertRaises(WindowCaptureError):
                    provider.capture()  # cooling down — zero CPU spin!
                now_box[0] += expected_retry_backoff + 0.1


class TestP1PrefixRefinedOrdersAndFarmTimer(unittest.TestCase):
    def test_prefix_refined_crop_to_fish_feeds_orders_and_farm_timer_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = OrderManager(OrderStore(Path(tmp) / "orders.json"))
            mgr.create_order_batch({"fish": 5, "shore_creature": 5}, order_count=1, start_immediately=True)
            farm = FarmTimerController()
            farm.toggle("fish", now_wall=BASE_NOW, now_monotonic=10.0)

            crop_ev = _make_event(
                frame_id="f-9120|activity_banner_row_1",
                event_type="crop_harvest",
                canonical_id="gameta::petit-planet:vi:crops:garlic",
                name="Tỏi",
                category="crop",
                banner_id="queue:22:gameta::petit-planet:vi:crops:garlic",
            )
            fish_ev = _make_event(
                frame_id="f-9120|activity_banner_row_1",
                event_type="catch",
                canonical_id="gameta::petit-planet:vi:fish:shadow-bass",
                name="Cá Vược Bóng Tối",
                category="fish",
                banner_id="queue:22:gameta::petit-planet:vi:crops:garlic",
            )

            # Frame 1: crop accepted -> ignored by Orders & FarmTimer
            mgr.ingest_event(crop_ev)
            farm.record_event(crop_ev)
            self.assertEqual(mgr.active_order.counts["fish"], 0)
            self.assertEqual(farm.caught_count, 0)

            # Frame 2: prefix refined crop -> fish -> counts +1 in both!
            res = mgr.reconcile_refined_event(crop_ev, fish_ev)
            self.assertTrue(res.applied)
            self.assertTrue(farm.reconcile_refined_event(crop_ev, fish_ev))
            self.assertEqual(mgr.active_order.counts["fish"], 1)
            self.assertEqual(farm.caught_count, 1)

            # Replaying exact same refined event is idempotent (stays 1, never 2!)
            res_dup = mgr.reconcile_refined_event(crop_ev, fish_ev)
            self.assertTrue(res_dup.duplicate)
            self.assertEqual(mgr.active_order.counts["fish"], 1)

    def test_prefix_refined_same_fauna_no_double_count_and_fauna_to_crop_rolls_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = OrderManager(OrderStore(Path(tmp) / "orders.json"))
            mgr.create_order_batch({"fish": 5, "shore_creature": 5}, order_count=1, start_immediately=True)
            farm = FarmTimerController()
            farm.toggle("fish", now_wall=BASE_NOW, now_monotonic=10.0)

            fish_a = _make_event(
                frame_id="f-100|activity_banner_row_1",
                event_type="catch",
                canonical_id="fish:a",
                name="Cá Mòi",
                category="fish",
            )
            fish_b = _make_event(
                frame_id="f-100|activity_banner_row_1",
                event_type="catch",
                canonical_id="fish:b",
                name="Cá Mòi Xanh",
                category="fish",
            )
            mgr.ingest_event(fish_a)
            farm.record_event(fish_a)
            self.assertEqual(mgr.active_order.counts["fish"], 1)
            self.assertEqual(farm.caught_count, 1)

            # Fish A -> Fish B: MUST stay 1 total (ZERO double-count)
            res_same = mgr.reconcile_refined_event(fish_a, fish_b)
            self.assertFalse(res_same.applied)
            self.assertFalse(farm.reconcile_refined_event(fish_a, fish_b))
            self.assertEqual(mgr.active_order.counts["fish"], 1)
            self.assertEqual(farm.caught_count, 1)

            # Fish -> Crop: cleanly reverses the ingested fish count back to 0!
            fish_c = _make_event(
                frame_id="f-200|activity_banner_row_1",
                event_type="catch",
                canonical_id="fish:c",
                name="Cá Giả",
                category="fish",
            )
            crop_c = _make_event(
                frame_id="f-200|activity_banner_row_1",
                event_type="crop_harvest",
                canonical_id="crops:c",
                name="Cà Rốt",
                category="crop",
            )
            mgr.ingest_event(fish_c)
            farm.record_event(fish_c)
            self.assertEqual(mgr.active_order.counts["fish"], 2)
            self.assertEqual(farm.caught_count, 2)

            res_rev = mgr.reconcile_refined_event(fish_c, crop_c)
            self.assertTrue(res_rev.applied)
            self.assertEqual(res_rev.delta, -1)
            self.assertTrue(farm.reconcile_refined_event(fish_c, crop_c))
            self.assertEqual(mgr.active_order.counts["fish"], 1)
            self.assertEqual(farm.caught_count, 1)

            # DesktopOverlay._on_refined_activity wires both together cleanly
            overlay = DesktopOverlay.__new__(DesktopOverlay)
            overlay._order_manager = mgr
            overlay._farm_timer_controller = farm
            overlay._farm_timer_visible = False
            overlay._orders_controller = None
            overlay._orders_layered_key = "cached"
            overlay._stopped = True
            overlay.gameta_refresh = None
            overlay._note_status_activity = MagicMock()
            overlay.reload_orders = MagicMock()
            overlay._record_orders_file_stamp = MagicMock()
            overlay._sync_orders_overlay = MagicMock()

            shore_ev = _make_event(
                frame_id="f-300|activity_banner_row_1",
                event_type="shellfish_pickup",
                canonical_id="shore:crab",
                name="Cua Dâu Tây",
                category="shore_creature",
            )
            fruit_ev = _make_event(
                frame_id="f-300|activity_banner_row_1",
                event_type="fruit_harvest",
                canonical_id="fruits:strawberry",
                name="Dâu Tây",
                category="fruit",
            )
            overlay._on_refined_activity(fruit_ev, shore_ev)
            self.assertEqual(mgr.active_order.counts["shore_creature"], 1)
            overlay._sync_orders_overlay.assert_called_once()


class TestP2UncertainEventsAdjacentSuppression(unittest.TestCase):
    def test_suppresses_post_accept_dupes_auto_dismisses_pre_accept_and_keeps_real_misses(self) -> None:
        with OverlayHistory(":memory:") as history:
            sess = history.attach(9002, BASE_NOW, observed_at=BASE_NOW, monotonic=10.0, process_token="p2-test")

            # 1) Pre-accept slide-in uncertain frame (-0.20s) enters pending, then auto-dismisses when accepted!
            qid_pre = history.record_uncertain(
                sess,
                frame_id="win-644|activity_banner_row_1",
                occurred_at=BASE_NOW,
                reason="unknown_ownership",
                ocr_text="Cá Mòi",
                ocr_confidence=0.91,
                ownership="unknown",
                anchor_name="activity_banner_row_1",
                candidate_ids=("fish:sardine",),
            )
            self.assertIsNotNone(qid_pre)
            self.assertEqual(history.pending_uncertain_count(sess.session_id), 1)

            sardine_ev = _make_event(
                frame_id="win-645|activity_banner_row_1",
                event_type="catch",
                canonical_id="fish:sardine",
                name="Cá Mòi",
                category="fish",
                offset_s=0.20,
            )
            self.assertTrue(history.record(sess, sardine_ev))
            self.assertEqual(history.pending_uncertain_count(sess.session_id), 0)

            # 2) Post-accept fade-out diacritic glitch (+0.36s, e.g. 'Kiën Tho Gt' after 'Kiến Thợ Gặt') is suppressed!
            ant_ev = _make_event(
                frame_id="win-6241|activity_banner_row_1",
                event_type="insect_catch",
                canonical_id="insects:harvester-ant",
                name="Kiến Thợ Gặt",
                category="insect",
                offset_s=10.0,
            )
            self.assertTrue(history.record(sess, ant_ev))
            qid_post = history.record_uncertain(
                sess,
                frame_id="win-6243|activity_banner_row_1",
                occurred_at=BASE_NOW + timedelta(seconds=10.36),
                reason="catalog_mismatch",
                ocr_text="Kiën Tho Gt",
                ocr_confidence=0.83,
                ownership="local_player",
                anchor_name="activity_banner_row_1",
            )
            self.assertIsNone(qid_post)
            self.assertEqual(history.pending_uncertain_count(sess.session_id), 0)

            # 3) Genuine unresolved miss outside window / different item stays pending!
            qid_real = history.record_uncertain(
                sess,
                frame_id="win-9000|activity_banner_row_2",
                occurred_at=BASE_NOW + timedelta(seconds=25.0),
                reason="catalog_mismatch",
                ocr_text="Unknown Rare Item",
                ocr_confidence=0.81,
                ownership="local_player",
                anchor_name="activity_banner_row_2",
            )
            self.assertIsNotNone(qid_real)
            self.assertEqual(history.pending_uncertain_count(sess.session_id), 1)


class TestP3SilentRibbonDropDiagnostics(unittest.TestCase):
    def test_silent_ribbon_drop_reasons_recorded_accurately(self) -> None:
        from fishing_intelligence.live import _ribbon_row_rect

        def _make_ribbon_frame(fid: str, mono: float) -> CaptureFrame:
            w, h = 2560, 1600
            roi = (0, 854, 667, 100)
            img = np.full((h, w, 4), (35, 30, 26, 255), dtype=np.uint8)
            x, y, rw, rh = roi
            img[y:y + rh, x:x + rw] = (52, 46, 40, 255)
            probe = CaptureFrame(fid, BASE_NOW, w, h, None, "BGRA32", w * 4, (0, 0, w, h))
            ix, iy, iw, ih = _ribbon_row_rect(probe, roi, "icon")
            gx, gy, gw, gh = _ribbon_row_rect(probe, roi, "glyphs")
            for dy in range(4, max(6, ih - 4), 4):
                for dx in range(4, max(6, iw - 10), 4):
                    col = (220, 170, 80, 255) if ((dx + dy) // 4) % 2 == 0 else (60, 80, 140, 255)
                    img[iy + dy:iy + dy + 2, ix + dx:ix + dx + 2] = col
            for cx in range(gx + 6, min(gx + gw - 10, gx + 220), 6):
                img[gy + 6:gy + max(8, gh - 6), cx:cx + 2] = (250, 248, 245, 255)
            return CaptureFrame(fid, BASE_NOW, w, h, img.tobytes(), "BGRA32", w * 4, (0, 0, w, h), captured_monotonic=mono)

        class _ConfigurableOcr:
            diagnostic = "stub"
            _last_read_banner_upper_half = False
            _last_read_banner_subline_ink = False
            _last_read_banner_has_line2 = False
            _last_read_banner_left_x_ratio = 0.25
            _last_read_banner_box_geometry_checked = True

            def __init__(self, lines):
                self._lines = lines

            def read_banner(self, _f, _v, _r, **_kw):
                txt = self._lines[0][0] if self._lines else ""
                conf = self._lines[0][1] if self._lines else 0.0
                return OcrResult(
                    texts={"catch_name": txt} if txt else {},
                    confidence=conf,
                    diagnostic="stub",
                    field_confidence={"catch_name": conf} if txt else {},
                    lines={"catch_name": self._lines},
                )

            def read(self, f, v):
                return self.read_banner(f, v, None)

        roi = RegionOfInterest("activity_banner_row_1", (0, 854, 667, 100), reference_size=(2560, 1600))

        # 1) empty_ocr
        ad1 = LiveCatchPanelAdapter(MagicMock(), (roi,), ocr=_ConfigurableOcr(()), identity_resolver=lambda _t: None, overlay_sampling=True)
        ad1.observe_many(_make_ribbon_frame("f1", 10.0), gameplay_hud_verified=True)
        self.assertEqual(ad1.diagnostics["silent_ribbon_drop_reasons"].get("empty_ocr"), 1)

        # 2) low_conf
        ad2 = LiveCatchPanelAdapter(MagicMock(), (roi,), ocr=_ConfigurableOcr((("???", 0.41),)), identity_resolver=lambda _t: None, overlay_sampling=True)
        ad2.observe_many(_make_ribbon_frame("f2", 20.0), gameplay_hud_verified=True)
        self.assertEqual(ad2.diagnostics["silent_ribbon_drop_reasons"].get("low_conf"), 1)

        # 3) no_catalog_match
        ad3 = LiveCatchPanelAdapter(MagicMock(), (roi,), ocr=_ConfigurableOcr((("Random UI Banner", 0.92),)), identity_resolver=lambda _t: None, overlay_sampling=True)
        ad3.observe_many(_make_ribbon_frame("f3", 30.0), gameplay_hud_verified=True)
        self.assertEqual(ad3.diagnostics["silent_ribbon_drop_reasons"].get("no_catalog_match"), 1)

        # 4) icon_no_match
        matcher = CatalogIconMatcher(asset_root=None)
        v0 = np.zeros(56, dtype=np.float32)
        v0[0] = 1.0
        v1 = np.zeros(56, dtype=np.float32)
        v1[1] = 1.0
        matcher.register_catalog_pool({"wood:a": "Gỗ A"})
        matcher.register_descriptor("wood:a", v0)
        matcher.extract_live_signature = lambda _f, _r: v1  # orthogonal -> sim=0.0 -> icon_no_match
        ad4 = LiveCatchPanelAdapter(
            MagicMock(), (roi,), ocr=_ConfigurableOcr(()), icon_matcher=matcher,
            identity_resolver=lambda _t: None, overlay_sampling=True,
        )
        ad4._icon_pool_registered = True
        ad4.observe_many(_make_ribbon_frame("f4", 40.0), gameplay_hud_verified=True)
        self.assertEqual(ad4.diagnostics["silent_ribbon_drop_reasons"].get("icon_no_match"), 1)


if __name__ == "__main__":
    unittest.main()
