# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Deterministic verification suite for synchronized overlay timing, themes, Alt+Click, and dock tiers."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
from unittest.mock import patch

import numpy as np

from fishing_intelligence.checklist_overlay_render import (
    ChecklistOverlayViewState,
    MAX_VISIBLE_CHECKLIST_ROWS,
    compute_right_stack_checklist_bounds,
    plan_checklist_overlay_rect,
    plan_right_stack_activity_y,
    render_checklist_overlay_image,
    resolve_checklist_overlay_state,
    should_show_checklist_overlay,
)
from fishing_intelligence.daily_checklist import ChecklistOverlayItem, DailyChecklistStore
from fishing_intelligence.hud_presets import (
    HUD_PRESET_FULL,
    HUD_PRESET_KEYS,
    HUD_PRESET_LIVESTREAM,
    HUD_PRESET_MINIMAL,
    HUD_PRESET_ORDERS_GRIND,
    apply_hud_preset,
    detect_active_hud_preset,
)
from fishing_intelligence.hud_render import (
    HUD_UNIFIED_SURFACE_ALPHA_DARK,
    HUD_UNIFIED_SURFACE_ALPHA_LIGHT,
    hud_edge_margin_px,
    measure_rgba_horizontal_insets,
    measure_rgba_vertical_insets,
    render_status_bar_image,
    safe_bottom_margin,
    safe_left_margin,
    safe_right_bottom_y,
    safe_right_margin,
    safe_right_top_y,
    stack_gap_px,
)
from fishing_intelligence.live import (
    CaptureFrame,
    GameplaySurfaceGate,
    STATUS_DOCK_ABOVE_CHAT,
    STATUS_DOCK_ABOVE_FARM,
    STATUS_DOCK_ABOVE_SHARE,
    STATUS_DOCK_DEFAULT,
    THREAD_PRIORITY_BELOW_NORMAL,
    StatusDockTierTracker,
    _GraphicsCaptureStream,
    _CHAT_INPUT_CAPSULE,
    _CHAT_INPUT_INTERIOR,
    _CHAT_INPUT_SEND_PILL,
    _CHAT_INPUT_TOP_BORDER,
    _GAMEPLAY_KEYS,
    chat_input_bar_present,
    detect_status_dock_tier,
)
from fishing_intelligence.observer import FishingObservation, ObserverStatus
from fishing_intelligence.orders import OrderManager, OrderStatus, OrderStore
from fishing_intelligence.orders_overlay_render import (
    DRAG_THRESHOLD_PX,
    HOVER_LEAVE_DEBOUNCE_SECONDS,
    OrdersOverlayController,
    build_orders_overlay_view_state,
    clamp_orders_overlay_pos,
    plan_orders_overlay_rect,
    render_orders_overlay_image,
)
from fishing_intelligence.overlay import (
    DesktopOverlay,
    OverlayLayout,
    OverlayViewModel,
    Rect,
    _EX_APPWINDOW,
    _EX_LAYERED,
    _EX_NOACTIVATE,
    _EX_TOOLWINDOW,
    _EX_TRANSPARENT,
    _MA_NOACTIVATE,
    _SWP_FRAMECHANGED,
    _WM_LBUTTONDBLCLK,
    _set_farm_timer_clickthrough,
)
from fishing_intelligence.overlay_settings import (
    OverlaySettings,
    OverlaySettingsStore,
    effective_activity_auto_hide_seconds,
    effective_checklist_auto_hide_seconds,
    effective_master_auto_hide_seconds,
    effective_orders_auto_hide_seconds,
)
from fishing_intelligence.ui_theme import resolve_theme


class _DummyObserver:
    last_frame = None

    def observe(self):
        return FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING)


def _avg_card_luminance(rgba_img) -> float:
    arr = np.asarray(rgba_img.convert("RGBA"))
    h, w, _ = arr.shape
    crop = arr[int(h * 0.25):int(h * 0.75), int(w * 0.15):int(w * 0.85)]
    opaque = crop[crop[:, :, 3] > 200]
    if opaque.size == 0:
        return 0.0
    lum = 0.299 * opaque[:, 0] + 0.587 * opaque[:, 1] + 0.114 * opaque[:, 2]
    return float(lum.mean())


def _make_bgra(width: int, height: int, fill_bgr: tuple[int, int, int]) -> tuple[np.ndarray, CaptureFrame]:
    arr = np.zeros((height, width, 4), dtype=np.uint8)
    arr[:, :, 0] = fill_bgr[0]
    arr[:, :, 1] = fill_bgr[1]
    arr[:, :, 2] = fill_bgr[2]
    arr[:, :, 3] = 255
    frame = CaptureFrame("syn", datetime.now(timezone.utc), width, height, arr.tobytes(), "BGRA32", width * 4)
    return arr, frame


def _draw_shortcuts(arr: np.ndarray, ref: CaptureFrame) -> None:
    for roi in _GAMEPLAY_KEYS:
        x, y, w, h = roi.for_frame(ref)
        arr[y:y + h, x:x + w, :3] = (55, 62, 72)
        arr[y + h // 3:y + 2 * h // 3, x + w // 3:x + 2 * w // 3, :3] = (200, 225, 235)


def _draw_chat_bar(arr: np.ndarray, ref: CaptureFrame) -> None:
    cx, cy, cw, ch = _CHAT_INPUT_CAPSULE.for_frame(ref)
    arr[cy:cy + ch, cx:cx + cw, :3] = (32, 38, 48)
    tx, ty, tw, th = _CHAT_INPUT_TOP_BORDER.for_frame(ref)
    arr[ty + th // 2 - 2:ty + th // 2 + 2, tx:tx + tw, :3] = (76, 201, 242)
    ix, iy, iw, ih = _CHAT_INPUT_INTERIOR.for_frame(ref)
    arr[iy:iy + ih, ix:ix + iw, :3] = (36, 44, 54)
    sx, sy, sw, sh = _CHAT_INPUT_SEND_PILL.for_frame(ref)
    arr[sy:sy + sh, sx:sx + sw, :3] = (76, 201, 242)
    arr[sy + sh // 3:sy + 2 * sh // 3, sx + sw // 3:sx + 2 * sw // 3, :3] = (32, 42, 54)


class TestOverlaySynchronizationAndInteractions(unittest.TestCase):
    def test_unified_fade_ms_and_synchronized_scene_hide_across_all_4_overlays(self) -> None:
        now_t = [100.0]
        overlay = DesktopOverlay(
            _DummyObserver(),
            clock=lambda: now_t[0],
            settings_path=None,
            status_settings_path=None,
        )
        try:
            overlay.root.withdraw()
            overlay.status_root.withdraw()
            for ms, expected_s in ((0, 0.0), (150, 0.15), (250, 0.25), (400, 0.40)):
                cfg = OverlaySettings(hud_transition_ms=ms, opacity=0.85)
                overlay.settings = cfg
                overlay.status_settings = cfg
                self.assertAlmostEqual(overlay._overlay_fade_seconds(), expected_s, places=5)

            cfg = OverlaySettings(hud_transition_ms=250, opacity=0.85)
            overlay.settings = cfg
            overlay.status_settings = cfg
            class _DummyExec:
                def shutdown(self, **_kw):
                    return None

            overlay._executor = _DummyExec()
            overlay._visible = True
            overlay._status_visible = True
            overlay._orders_visible = True
            overlay._checklist_visible = True
            overlay._card_native_rect = (1500, 600, 320, 120)
            overlay._status_native_hwnd = 111
            overlay._orders_native_hwnd = 222
            overlay._checklist_native_hwnd = 333
            overlay._activity_current_alpha = 0.85
            overlay._status_current_alpha = 0.85
            overlay._orders_current_alpha = 0.85
            overlay._checklist_current_alpha = 0.85

            with patch("fishing_intelligence.overlay.sys.platform", "win32"):
                overlay._suppress_scene(draw=True)

            anims = (
                overlay._activity_anim,
                overlay._status_fade_anim,
                overlay._orders_fade_anim,
                overlay._checklist_fade_anim,
            )
            for anim in anims:
                self.assertIsInstance(anim, dict)
                self.assertAlmostEqual(float(anim["duration"]), 0.25, places=4)
                self.assertAlmostEqual(float(anim["started_at"]), 100.0, places=4)
            self.assertEqual(overlay._activity_anim["mode"], "hide")
            self.assertTrue(overlay._status_fade_anim["hide_on_complete"])
            self.assertTrue(overlay._orders_fade_anim["hide_on_complete"])
            self.assertTrue(overlay._checklist_fade_anim["hide_on_complete"])
        finally:
            overlay.stop()

    def test_master_auto_hide_zero_drift_across_status_orders_checklist_and_activity_cap(self) -> None:
        cfg_master = OverlaySettings(
            master_auto_hide_enabled=True,
            master_auto_hide_seconds=30,
            orders_auto_hide_enabled=False,
            orders_auto_hide_seconds=180,
            checklist_auto_hide_enabled=False,
            checklist_auto_hide_seconds=180,
            activity_auto_hide_enabled=False,
            activity_auto_hide_seconds=4,
            hud_transition_ms=250,
        )
        self.assertEqual(effective_master_auto_hide_seconds(cfg_master), 30)
        self.assertEqual(effective_orders_auto_hide_seconds(cfg_master), 30)
        self.assertEqual(effective_checklist_auto_hide_seconds(cfg_master), 30)
        self.assertEqual(effective_activity_auto_hide_seconds(cfg_master), 4)

        cfg_off = OverlaySettings(
            master_auto_hide_enabled=False,
            master_auto_hide_seconds=30,
            orders_auto_hide_enabled=True,
            orders_auto_hide_seconds=60,
            checklist_auto_hide_enabled=True,
            checklist_auto_hide_seconds=180,
            activity_auto_hide_enabled=True,
            activity_auto_hide_seconds=5,
        )
        self.assertEqual(effective_master_auto_hide_seconds(cfg_off), 0)
        self.assertEqual(effective_orders_auto_hide_seconds(cfg_off), 60)
        self.assertEqual(effective_checklist_auto_hide_seconds(cfg_off), 180)
        self.assertEqual(effective_activity_auto_hide_seconds(cfg_off), 5)

        now_t = [200.0]
        with tempfile.TemporaryDirectory(prefix="pep-sync-idle-") as tmp:
            tmp_dir = Path(tmp)
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: now_t[0],
                settings_path=None,
                status_settings_path=None,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay.settings = cfg_master
                overlay.status_settings = cfg_master
                overlay._order_manager = OrderManager(OrderStore(tmp_dir / "orders.json"))
                overlay._checklist_store = DailyChecklistStore(data_dir=tmp_dir)
                overlay._status_visible = True
                overlay._orders_visible = True
                overlay._checklist_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                layout = OverlayLayout.fit_window(
                    Rect(0, 0, 1920, 1080), None, 96.0, cfg_master, cfg_master,
                )
                vm = OverlayViewModel.from_observation(
                    FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                    dashboard={"counts": {"fish": 1}},
                )
                overlay._last_view = (layout, vm)
                overlay._note_status_activity(now_mono=200.0)
                self.assertEqual(overlay._shared_hud_last_activity_at, 200.0)

                now_t[0] = 229.9
                self.assertFalse(overlay._effective_status_idle_collapsed(cfg_master, now_mono=229.9))
                overlay._sync_orders_overlay(layout, now=229.9)
                overlay._sync_checklist_overlay(layout, now=229.9, now_utc=datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc))
                self.assertFalse(overlay._orders_idle_hidden)
                self.assertFalse(overlay._checklist_idle_hidden)

                now_t[0] = 230.0
                self.assertTrue(overlay._effective_status_idle_collapsed(cfg_master, now_mono=230.0))
                overlay._sync_orders_overlay(layout, now=230.0)
                overlay._sync_checklist_overlay(layout, now=230.0, now_utc=datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc))
                self.assertTrue(overlay._orders_idle_hidden)
                self.assertTrue(overlay._checklist_idle_hidden)
                self.assertEqual(overlay._orders_last_activity_at, 200.0)
                self.assertEqual(overlay._checklist_last_activity_at, 200.0)

                now_t[0] = 235.0
                overlay._note_status_activity(now_mono=235.0)
                self.assertFalse(overlay._effective_status_idle_collapsed(cfg_master, now_mono=235.0))
                self.assertFalse(overlay._orders_idle_hidden)
                self.assertFalse(overlay._checklist_idle_hidden)
                self.assertEqual(overlay._orders_last_activity_at, 235.0)
                self.assertEqual(overlay._checklist_last_activity_at, 235.0)
            finally:
                overlay.stop()

    def test_checklist_overlay_light_and_dark_themes_and_pre_reset_blur(self) -> None:
        sample_items = (
            ChecklistOverlayItem(
                item_key="task:phone_star_anchors",
                title="Mua 3 Mỏ Neo Sao",
                stage="phone",
                kind="checkbox",
                count=0,
                target=1,
                completed=False,
                completed_at=None,
                fading=False,
                grace_remaining_s=0.0,
            ),
            ChecklistOverlayItem(
                item_key="task:phone_stardash",
                title="Giao Đơn Hàng Sao",
                stage="phone",
                kind="counter",
                count=2,
                target=3,
                completed=False,
                completed_at=None,
                fading=False,
                grace_remaining_s=0.0,
            ),
        )
        active_st = ChecklistOverlayViewState(
            mode="active",
            items=sample_items,
            seconds_to_reset=40000,
            daily_period_key="2026-04-15",
            remaining_count=2,
            total_pinned_count=2,
        )
        blur_st = ChecklistOverlayViewState(
            mode="pre_reset_blur",
            items=sample_items,
            seconds_to_reset=180,
            daily_period_key="2026-04-15",
            reveal_progress=0.0,
            compact_blur=True,
            show_countdown=True,
            remaining_count=2,
            total_pinned_count=2,
        )

        res_light_tok = render_checklist_overlay_image(active_st, resolve_theme("light"), scale=1.25, locale="vi")
        res_light_flag = render_checklist_overlay_image(active_st, is_dark=False, scale=1.25, locale="vi")
        res_dark_tok = render_checklist_overlay_image(active_st, resolve_theme("dark"), scale=1.25, locale="vi")
        res_dark_flag = render_checklist_overlay_image(active_st, is_dark=True, scale=1.25, locale="vi")

        self.assertGreater(_avg_card_luminance(res_light_tok.image), 200.0)
        self.assertGreater(_avg_card_luminance(res_light_flag.image), 200.0)
        self.assertLess(_avg_card_luminance(res_dark_tok.image), 60.0)
        self.assertLess(_avg_card_luminance(res_dark_flag.image), 60.0)

        blur_light = render_checklist_overlay_image(blur_st, resolve_theme("light"), scale=1.25, locale="vi")
        blur_dark = render_checklist_overlay_image(blur_st, resolve_theme("dark"), scale=1.25, locale="vi")
        self.assertGreater(_avg_card_luminance(blur_light.image), 200.0)
        self.assertLess(_avg_card_luminance(blur_dark.image), 75.0)

        res_hi = render_checklist_overlay_image(active_st, resolve_theme("light"), scale=1.5, locale="vi")
        for key, (rx, ry, rw, rh) in res_hi.item_rects.items():
            self.assertEqual(rx, 0, f"{key} hitbox must start at left card edge")
            self.assertEqual(rw, res_hi.width, f"{key} hitbox must span full card width")
            self.assertGreater(rh, 20)

    def test_alt_click_dblclk_drag_deadzone_and_capture_preservation(self) -> None:
        self.assertEqual(_MA_NOACTIVATE, 3)
        self.assertEqual(_WM_LBUTTONDBLCLK, 0x0203)
        self.assertGreaterEqual(DRAG_THRESHOLD_PX, 7)

        ctrl = OrdersOverlayController()
        btn_rects = {"pause": (10, 40, 90, 70)}
        hdr_rect = (0, 0, 220, 32)
        ctrl.on_mouse_down(
            40, 55, 1040, 255,
            win_x=1000, win_y=200,
            header_rect=hdr_rect, button_rects=btn_rects,
            alt_down=True, now=1.0, card_rect=(0, 0, 220, 90),
        )
        self.assertIsNone(ctrl.maybe_promote_button_drag(1043, 257, alt_down=True))
        ctrl.cancel_drag(preserve_pressed=True)
        outcome, action = ctrl.on_mouse_up(
            43, 57, button_rects=btn_rects, alt_down=True, now=1.05, sx=1043, sy=257,
        )
        self.assertEqual((outcome, action), ("execute", "pause"))

        ctrl2 = OrdersOverlayController()
        ctrl2.on_mouse_down(
            40, 55, 1040, 255,
            win_x=1000, win_y=200,
            header_rect=hdr_rect, button_rects=btn_rects,
            alt_down=True, now=2.0, card_rect=(0, 0, 220, 90),
        )
        promoted = ctrl2.maybe_promote_button_drag(1052, 265, alt_down=True)
        self.assertIsNotNone(promoted)
        self.assertTrue(ctrl2.dragging)

        with tempfile.TemporaryDirectory(prefix="pep-chk-click-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: 50.0,
                settings_path=None,
                status_settings_path=None,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._checklist_store = store
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                lay_c = OverlayLayout.fit_window(
                    Rect(0, 0, 1920, 1080), None, 96.0, OverlaySettings(), OverlaySettings(),
                )
                overlay._last_view = (
                    lay_c,
                    OverlayViewModel.from_observation(
                        FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                    ),
                )
                overlay._checklist_visible = True
                overlay._checklist_native_rect = (1500, 300, 280, 240)
                overlay._checklist_header_rect = (0, 0, 280, 36)
                overlay._checklist_item_rects = {"task:phone_stardash": (0, 42, 280, 34)}
                for expected_cnt in (1, 2, 3):
                    overlay._handle_checklist_event("down", 12, 55, 1512, 355)
                    overlay._handle_checklist_event("up", 12, 55, 1512, 355)
                    tasks = {t.task_id: t for t in store.list_tasks("default", server_region="asia", locale="vi")}
                    self.assertEqual(tasks["phone_stardash"].count, expected_cnt)
                    overlay._checklist_item_rects = {"task:phone_stardash": (0, 42, 280, 34)}

                overlay._checklist_header_rect = (0, 0, 280, 36)
                overlay._checklist_native_rect = (1500, 300, 280, 240)
                overlay._handle_checklist_event("down", 100, 15, 1600, 315)
                overlay._handle_checklist_event("move", 103, 17, 1603, 317)
                self.assertFalse(overlay._checklist_dragging)
                overlay._handle_checklist_event("move", 112, 25, 1612, 325)
                self.assertTrue(overlay._checklist_dragging)
                overlay._handle_checklist_event("up", 112, 25, 1612, 325)
                self.assertFalse(overlay._checklist_dragging)
            finally:
                overlay.stop()

    def test_settings_ui_master_override_locks_and_preserves_checklist_and_orders(self) -> None:
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            d = Path(tmp)
            complete_onboarding(d, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app._orders_auto_hide_enabled_var.set(True)
                app._orders_auto_hide_seconds = 60
                app._checklist_auto_hide_enabled_var.set(True)
                app._checklist_auto_hide_seconds = 180
                app._master_auto_hide_enabled_var.set(True)
                app._on_master_auto_hide_toggled()
                app.root.update_idletasks()
                self.assertTrue(app.orders_auto_hide_toggle._disabled)
                self.assertTrue(app.checklist_auto_hide_toggle._disabled)
                self.assertTrue(app.activity_auto_hide_toggle._disabled)

                app._master_auto_hide_enabled_var.set(False)
                app._on_master_auto_hide_toggled()
                app.root.update_idletasks()
                self.assertFalse(app.orders_auto_hide_toggle._disabled)
                self.assertFalse(app.checklist_auto_hide_toggle._disabled)
                self.assertTrue(bool(app._orders_auto_hide_enabled_var.get()))
                self.assertEqual(app._orders_auto_hide_seconds, 60)
                self.assertTrue(bool(app._checklist_auto_hide_enabled_var.get()))
                self.assertEqual(app._checklist_auto_hide_seconds, 180)
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_flower_field_no_false_lift_and_instant_chat_bar_clearance(self) -> None:
        arr_f, ref_f = _make_bgra(2560, 1600, fill_bgr=(190, 150, 95))
        arr_f[850:, :, :3] = (72, 64, 78)
        for fx in range(400, 2100, 90):
            arr_f[1380:1470, fx:fx + 40, :3] = (65, 195, 225)
        _draw_shortcuts(arr_f, ref_f)
        flower_frame = CaptureFrame("flower", ref_f.captured_at, 2560, 1600, arr_f.tobytes(), "BGRA32", 2560 * 4)
        self.assertFalse(chat_input_bar_present(flower_frame))
        self.assertEqual(detect_status_dock_tier(flower_frame), STATUS_DOCK_DEFAULT)

        arr_c, ref_c = _make_bgra(2560, 1600, fill_bgr=(80, 72, 85))
        _draw_chat_bar(arr_c, ref_c)
        chat_frame = CaptureFrame("chat", ref_c.captured_at, 2560, 1600, arr_c.tobytes(), "BGRA32", 2560 * 4)
        self.assertTrue(chat_input_bar_present(chat_frame))
        self.assertEqual(detect_status_dock_tier(chat_frame), STATUS_DOCK_ABOVE_CHAT)

        tracker = StatusDockTierTracker(
            confirm_frames=2, confirm_drop_frames=3, chat_confirm_frames=1, chat_drop_frames=1,
        )
        self.assertEqual(tracker.observe(STATUS_DOCK_DEFAULT, timestamp=1.0), STATUS_DOCK_DEFAULT)
        self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_CHAT, timestamp=1.1), STATUS_DOCK_ABOVE_CHAT)
        self.assertEqual(tracker.observe(STATUS_DOCK_DEFAULT, timestamp=1.2), STATUS_DOCK_DEFAULT)

        lay_chat = OverlayLayout.fit_window(
            Rect(0, 0, 2560, 1600), Rect(0, 0, 2560, 1600), 96.0,
            OverlaySettings(), OverlaySettings(),
            status_dock_tier=STATUS_DOCK_ABOVE_CHAT,
        )
        chat_rect = lay_chat.reserved["bottom_center_chat_input"]
        self.assertGreaterEqual(chat_rect.y - lay_chat.status_bar.bottom, 10)
        self.assertFalse(lay_chat.status_bar.intersects(chat_rect))

    def test_clickthrough_toggle_flushes_dwm_swp_framechanged(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Win32-only test")
        base_style = _EX_LAYERED | _EX_TOOLWINDOW | _EX_NOACTIVATE
        state = {"ex": base_style | _EX_TRANSPARENT}
        pos_calls: list[int] = []

        class _FakeUser32:
            def GetWindowLongW(self, _hwnd, _idx):
                return state["ex"]

            def SetWindowLongW(self, _hwnd, _idx, val):
                prev = state["ex"]
                state["ex"] = int(val)
                return prev

            def SetWindowPos(self, _hwnd, _after, _x, _y, _cx, _cy, flags):
                pos_calls.append(int(flags))
                return 1

        u32 = _FakeUser32()
        self.assertTrue(_set_farm_timer_clickthrough(12345, clickthrough=False, user32=u32))
        self.assertEqual(len(pos_calls), 1)
        self.assertTrue(bool(pos_calls[-1] & _SWP_FRAMECHANGED))
        self.assertFalse(bool(state["ex"] & _EX_TRANSPARENT))
        self.assertFalse(bool(state["ex"] & _EX_APPWINDOW))

        self.assertTrue(_set_farm_timer_clickthrough(12345, clickthrough=True, user32=u32))
        self.assertEqual(len(pos_calls), 2)
        self.assertTrue(bool(pos_calls[-1] & _SWP_FRAMECHANGED))
        self.assertTrue(bool(state["ex"] & _EX_TRANSPARENT))

    def test_async_lbutton_fallback_single_fire_and_sync_repaint_latency(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Win32-only test")
        self.assertGreaterEqual(HOVER_LEAVE_DEBOUNCE_SECONDS, 0.35)
        with tempfile.TemporaryDirectory(prefix="pep-click-fallback-") as tmp:
            td = Path(tmp)
            store = DailyChecklistStore(data_dir=td)
            mgr = OrderManager(data_dir=td)
            mgr.create_order(
                {"fish": 100, "shore_creature": 50, "bug": 20},
                customer_name="Alice",
                start_immediately=True,
            )
            now_box = [100.0]
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: now_box[0],
                settings_path=None,
                status_settings_path=None,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._checklist_store = store
                overlay._order_manager = mgr
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                lay = OverlayLayout.fit_window(
                    Rect(0, 0, 2560, 1600), None, 96.0, OverlaySettings(), OverlaySettings(),
                )
                overlay._last_view = (
                    lay,
                    OverlayViewModel.from_observation(
                        FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                    ),
                )
                ord_commits: list[float] = []
                chk_commits: list[float] = []
                overlay._orders_layered_surface = SimpleNamespace(
                    ready=True,
                    size=(0, 0),
                    commit=lambda *_a, **_k: (ord_commits.append(time.perf_counter()), True)[1],
                    update_transform=lambda *_a, **_k: True,
                    close=lambda: None,
                )
                overlay._checklist_layered_surface = SimpleNamespace(
                    ready=True,
                    size=(0, 0),
                    commit=lambda *_a, **_k: (chk_commits.append(time.perf_counter()), True)[1],
                    update_transform=lambda *_a, **_k: True,
                    close=lambda: None,
                )
                overlay.status_settings = OverlaySettings(checklist_pre_reset_alert_enabled=False)
                overlay._orders_visible = True
                overlay._orders_native_hwnd = 9001
                overlay._checklist_visible = True
                overlay._checklist_native_hwnd = 9002
                overlay._orders_controller.alt_hover = True
                overlay._sync_orders_overlay(lay, now=now_box[0])
                overlay._record_orders_file_stamp()
                overlay._sync_checklist_overlay(lay, now=now_box[0])
                ord_commits.clear()
                chk_commits.clear()

                ord_rect = overlay._orders_native_rect
                self.assertIsNotNone(ord_rect)
                pause_r = overlay._orders_button_rects["pause"]
                px = ord_rect[0] + (pause_r[0] + pause_r[2]) // 2
                py = ord_rect[1] + (pause_r[1] + pause_r[3]) // 2

                with (
                    mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                    mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(px, py)),
                    mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=True),
                ):
                    self.assertEqual(overlay._poll_alt_lbutton_fallback(now=now_box[0]), "orders_down")
                t_ord0 = time.perf_counter()
                with (
                    mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                    mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(px, py)),
                    mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=False),
                ):
                    self.assertEqual(overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.02), "orders_up")
                self.assertEqual(mgr.active_order.status, OrderStatus.PAUSED)
                self.assertGreaterEqual(len(ord_commits), 1)
                repaint_ord_ms = (ord_commits[0] - t_ord0) * 1000.0
                self.assertLess(repaint_ord_ms, 120.0)

                reset_r = overlay._orders_button_rects["reset"]
                rx = ord_rect[0] + (reset_r[0] + reset_r[2]) // 2
                ry = ord_rect[1] + (reset_r[1] + reset_r[3]) // 2
                for step_idx in range(2):
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(rx, ry)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=True),
                    ):
                        overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.1 * (step_idx + 1))
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(rx, ry)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=False),
                    ):
                        overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.1 * (step_idx + 1) + 0.02)
                self.assertIsNone(overlay._orders_controller.confirm_action)

                cancel_r = overlay._orders_button_rects["cancel"]
                cx_b = ord_rect[0] + (cancel_r[0] + cancel_r[2]) // 2
                cy_b = ord_rect[1] + (cancel_r[1] + cancel_r[3]) // 2
                for step_idx in range(2):
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(cx_b, cy_b)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=True),
                    ):
                        overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.5 + 0.1 * step_idx)
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(cx_b, cy_b)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=False),
                    ):
                        overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.5 + 0.1 * step_idx + 0.02)
                self.assertIsNone(mgr.active_order)

                chk_rect = overlay._checklist_native_rect
                self.assertIsNotNone(chk_rect)
                item_key = next(iter(overlay._checklist_item_rects))
                ir = overlay._checklist_item_rects[item_key]
                ix = chk_rect[0] + ir[0] + ir[2] // 2
                iy = chk_rect[1] + ir[1] + ir[3] // 2

                t_chk0 = time.perf_counter()
                with (
                    mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                    mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(ix, iy)),
                    mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=True),
                ):
                    self.assertEqual(overlay._poll_alt_lbutton_fallback(now=now_box[0] + 1.0), "checklist_down")
                    overlay._drain_checklist_wndproc_event("down", ix - chk_rect[0], iy - chk_rect[1], ix, iy)
                elapsed_chk_ms = (time.perf_counter() - t_chk0) * 1000.0
                with (
                    mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                    mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(ix, iy)),
                    mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=False),
                ):
                    overlay._drain_checklist_wndproc_event("up", ix - chk_rect[0], iy - chk_rect[1], ix, iy)
                    self.assertIsNone(overlay._poll_alt_lbutton_fallback(now=now_box[0] + 1.02))
                self.assertGreaterEqual(len(chk_commits), 1)
                repaint_chk_ms = (chk_commits[0] - t_chk0) * 1000.0
                self.assertLess(repaint_chk_ms, 120.0)
                tid = item_key.split(":", 1)[1]
                tasks_after = {t.task_id: t for t in store.list_tasks("default", server_region="asia", locale="vi")}
                self.assertEqual(tasks_after[tid].count, 1)
            finally:
                overlay.stop()

    def test_orders_top_right_safe_zone_auto_heal_and_checklist_pushdown(self) -> None:
        for w, h in ((1280, 720), (1920, 1080), (2560, 1600)):
            safe_min_y = max(120, int(h * 0.145))
            x, y, rw, rh = plan_orders_overlay_rect(
                client_origin=(0, 0),
                client_width=w,
                client_height=h,
                card_width=320,
                card_height=220,
                scale=1.25,
                rel_x=0.98,
                rel_y=0.01,
            )
            self.assertGreaterEqual(y, safe_min_y, f"Saved top-right y leaked into F1..E at {w}x{h}: y={y}")
            cx, cy = clamp_orders_overlay_pos(
                w - 320,
                10,
                client_origin=(0, 0),
                client_width=w,
                client_height=h,
                card_width=320,
                card_height=220,
                scale=1.25,
            )
            self.assertGreaterEqual(cy, safe_min_y, f"Clamped top-right y leaked into F1..E at {w}x{h}: cy={cy}")

        with tempfile.TemporaryDirectory(prefix="pep-orders-heal-") as tmp, mock.patch.object(sys, "platform", "linux"):
            td = Path(tmp)
            st_path = td / "status-bar-settings.json"
            st_store = OverlaySettingsStore(st_path)
            st_store.save(OverlaySettings(orders_overlay_rel_x=0.98, orders_overlay_rel_y=0.01))
            mgr = OrderManager(data_dir=td)
            mgr.create_order(
                {"fish": 100, "shore_creature": 100, "bug": 100},
                customer_name="a",
                start_immediately=True,
            )
            chk_store = DailyChecklistStore(data_dir=td)
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: 10.0,
                settings_path=None,
                status_settings_path=st_path,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._order_manager = mgr
                overlay._checklist_store = chk_store
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                lay = OverlayLayout.fit_window(
                    Rect(0, 0, 2560, 1600), None, 96.0, overlay.settings, overlay.status_settings,
                )
                overlay._last_view = (
                    lay,
                    OverlayViewModel.from_observation(
                        FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                    ),
                )
                overlay._sync_orders_overlay(lay, now=10.0)
                overlay._sync_checklist_overlay(lay, now=10.0)
                min_rect = overlay._orders_native_rect
                chk_before = overlay._checklist_native_rect
                self.assertIsNotNone(min_rect)
                self.assertIsNotNone(chk_before)
                self.assertGreaterEqual(min_rect[1], max(120, int(1600 * 0.145)))
                self.assertGreaterEqual(chk_before[1], min_rect[1] + min_rect[3])
                reloaded_st = st_store.load()
                self.assertGreater(float(reloaded_st.orders_overlay_rel_y or 0.0), 0.10)

                overlay._handle_orders_event(
                    "move", 40, 20, min_rect[0] + 40, min_rect[1] + 20, alt_down=True, now=10.1,
                )
                exp_rect = overlay._orders_native_rect
                chk_after = overlay._checklist_native_rect
                self.assertEqual(exp_rect[1], min_rect[1])
                self.assertGreater(exp_rect[3], min_rect[3])
                self.assertGreaterEqual(exp_rect[1], max(120, int(1600 * 0.145)))
                self.assertGreaterEqual(chk_after[1], exp_rect[1] + exp_rect[3])
                self.assertGreater(chk_after[1], chk_before[1])
            finally:
                overlay.stop()

    def test_thread_scoped_below_normal_priority_on_capture_worker(self) -> None:
        self.assertEqual(THREAD_PRIORITY_BELOW_NORMAL, -1)
        stream = _GraphicsCaptureStream.__new__(_GraphicsCaptureStream)
        stream._capture_thread_priority_tid = None
        stream._backend = SimpleNamespace(foreground_only=False)
        stream._closed_by_user = True
        stream._paused = False
        stream._reconfiguring = False
        stream.skipped = 0
        with mock.patch("fishing_intelligence.live.set_current_thread_below_normal_priority", return_value=True) as mock_prio:
            stream._on_frame_arrived(None, None)
            stream._on_frame_arrived(None, None)
            mock_prio.assert_called_once()

    def test_unified_card_alpha_parity_across_status_orders_checklist_at_all_opacities(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-alpha-parity-") as tmp:
            mgr = OrderManager(data_dir=Path(tmp))
            mgr.create_order(
                {"fish": 100, "shore_creature": 50, "bug": 20},
                customer_name="Alice",
                start_immediately=True,
            )
            ord_st = build_orders_overlay_view_state(mgr)
            chk_st = ChecklistOverlayViewState(
                mode="active",
                items=(
                    ChecklistOverlayItem("task:a", "Mua 3 Mo Neo Sao", "daily_quick", "checkbox", 0, 1, False, None, False, 0.0),
                    ChecklistOverlayItem("task:b", "Giao Don Hang Sao", "daily_quick", "counter", 1, 3, False, None, False, 0.0),
                ),
                seconds_to_reset=3600,
                daily_period_key="2026-12-29",
                remaining_count=2,
                total_pinned_count=2,
            )
            for theme_name, expected_body_a in (
                ("dark", HUD_UNIFIED_SURFACE_ALPHA_DARK),
                ("light", HUD_UNIFIED_SURFACE_ALPHA_LIGHT),
            ):
                tok = resolve_theme(theme_name)
                st_img = render_status_bar_image(360, 44, (), tok, scale=1.25, transparent_outer=True)
                ord_res = render_orders_overlay_image(ord_st, tok, scale=1.25, alt_hover=False, locale="vi")
                chk_res = render_checklist_overlay_image(chk_st, tok, scale=1.25, alt_hover=False, locale="vi")

                st_a = int(np.asarray(st_img, dtype=np.uint8)[st_img.height // 2, st_img.width // 2, 3])
                ord_a = int(np.asarray(ord_res.image, dtype=np.uint8)[ord_res.height - 8, ord_res.width // 2, 3])
                chk_a = int(np.asarray(chk_res.image, dtype=np.uint8)[chk_res.height - 8, chk_res.width // 2, 3])
                self.assertLessEqual(abs(ord_a - chk_a), 2, f"{theme_name}: orders={ord_a} chk={chk_a}")
                self.assertLessEqual(abs(st_a - chk_a), 2, f"{theme_name}: status={st_a} chk={chk_a}")
                self.assertLessEqual(abs(st_a - expected_body_a), 2)

                for op in (0.60, 0.78, 1.00):
                    sca = round(255.0 * op)
                    eff_st = round(st_a * sca / 255.0)
                    eff_ord = round(ord_a * sca / 255.0)
                    eff_chk = round(chk_a * sca / 255.0)
                    self.assertLessEqual(abs(eff_ord - eff_chk), 2, f"{theme_name}@{op}: {eff_ord} vs {eff_chk}")
                    self.assertLessEqual(abs(eff_st - eff_chk), 2, f"{theme_name}@{op}: {eff_st} vs {eff_chk}")

    def test_bidirectional_toggles_reset_buttons_and_presets_sync_all_4_overlays(self) -> None:
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        base = OverlaySettings()
        for pkey in HUD_PRESET_KEYS:
            applied = apply_hud_preset(base, pkey)
            self.assertEqual(detect_active_hud_preset(applied), pkey)
        self.assertTrue(apply_hud_preset(base, HUD_PRESET_FULL).show_checklist_overlay)
        self.assertFalse(apply_hud_preset(base, HUD_PRESET_FULL).checklist_overlay_compact)
        self.assertFalse(apply_hud_preset(base, HUD_PRESET_MINIMAL).show_checklist_overlay)
        self.assertFalse(apply_hud_preset(base, HUD_PRESET_ORDERS_GRIND).show_checklist_overlay)
        self.assertTrue(apply_hud_preset(base, HUD_PRESET_LIVESTREAM).show_checklist_overlay)
        self.assertTrue(apply_hud_preset(base, HUD_PRESET_LIVESTREAM).checklist_overlay_compact)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            d = Path(tmp)
            complete_onboarding(d, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.checklist_overlay_toggle._toggle()
                app.root.update_idletasks()
                self.assertFalse(bool(app.checklist_overlay_settings_toggle._var.get()))
                self.assertFalse(bool(app._status_store.load().show_checklist_overlay))

                app.checklist_overlay_settings_toggle._toggle()
                app.root.update_idletasks()
                self.assertTrue(bool(app.checklist_overlay_toggle._var.get()))
                self.assertTrue(bool(app._status_store.load().show_checklist_overlay))

                app.orders_overlay_toggle._toggle()
                app.root.update_idletasks()
                self.assertFalse(bool(app.orders_overlay_settings_toggle._var.get()))
                self.assertFalse(bool(app._status_store.load().show_orders_overlay))

                app.orders_overlay_settings_toggle._toggle()
                app.root.update_idletasks()
                self.assertTrue(bool(app.orders_overlay_toggle._var.get()))
                self.assertTrue(bool(app._status_store.load().show_orders_overlay))

                self.assertTrue(hasattr(app, "orders_settings_reset_pos_btn"))
                self.assertTrue(hasattr(app, "checklist_settings_reset_pos_btn"))
                app._status_store.save(
                    OverlaySettings(
                        orders_overlay_rel_x=0.4,
                        orders_overlay_rel_y=0.4,
                        checklist_overlay_rel_x=0.3,
                        checklist_overlay_rel_y=0.3,
                    )
                )
                app.reset_orders_overlay_pos()
                app.reset_checklist_overlay_pos()
                reloaded = app._status_store.load()
                self.assertIsNone(reloaded.orders_overlay_rel_x)
                self.assertIsNone(reloaded.orders_overlay_rel_y)
                self.assertIsNone(reloaded.checklist_overlay_rel_x)
                self.assertIsNone(reloaded.checklist_overlay_rel_y)

                self.assertEqual(app.apply_hud_preset_from_ui(HUD_PRESET_MINIMAL), HUD_PRESET_MINIMAL)
                self.assertFalse(bool(app._show_checklist_overlay_var.get()))
                self.assertFalse(bool(app._show_orders_overlay_var.get()))
                self.assertEqual(app.apply_hud_preset_from_ui(HUD_PRESET_FULL), HUD_PRESET_FULL)
                self.assertTrue(bool(app._show_checklist_overlay_var.get()))
                self.assertTrue(bool(app._show_orders_overlay_var.get()))
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_live_propagation_language_theme_opacity_streamer_transition_server_and_master(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-live-prop-") as tmp:
            td = Path(tmp)
            ov_path = td / "overlay-settings.json"
            st_path = td / "status-bar-settings.json"
            ov_store = OverlaySettingsStore(ov_path)
            st_store = OverlaySettingsStore(st_path)
            init_cfg = OverlaySettings(
                language="vi",
                theme="dark",
                opacity=0.80,
                streamer_mode=False,
                hud_transition_ms=250,
                master_auto_hide_enabled=False,
            )
            ov_store.save(init_cfg)
            st_store.save(init_cfg)
            chk_store = DailyChecklistStore(data_dir=td)
            mgr = OrderManager(data_dir=td)
            mgr.create_order({"fish": 50}, customer_name="Bob", start_immediately=True)
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: 200.0,
                settings_path=ov_path,
                status_settings_path=st_path,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._checklist_store = chk_store
                overlay._order_manager = mgr
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                overlay._native_hwnd = 101
                overlay._status_native_hwnd = 102
                overlay._orders_native_hwnd = 103
                overlay._checklist_native_hwnd = 104
                overlay._watermark_native_hwnd = 105
                lay = OverlayLayout.fit_window(
                    Rect(0, 0, 1920, 1080), None, 96.0, overlay.settings, overlay.status_settings,
                )
                overlay._last_view = (
                    lay,
                    OverlayViewModel.from_observation(
                        FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                    ),
                )
                overlay._orders_visible = True
                overlay._checklist_visible = True
                overlay._orders_layered_surface = SimpleNamespace(
                    ready=True, size=(0, 0), commit=lambda *_a, **_k: True, update_transform=lambda *_a, **_k: True, close=lambda: None,
                )
                overlay._checklist_layered_surface = SimpleNamespace(
                    ready=True, size=(0, 0), commit=lambda *_a, **_k: True, update_transform=lambda *_a, **_k: True, close=lambda: None,
                )
                overlay._reload_settings(force=True)

                updated_cfg = OverlaySettings(
                    language="en",
                    theme="light",
                    opacity=0.60,
                    streamer_mode=True,
                    exclude_from_capture=True,
                    hud_transition_ms=400,
                    master_auto_hide_enabled=True,
                    master_auto_hide_seconds=60,
                )
                ov_store.save(updated_cfg)
                st_store.save(updated_cfg)
                chk_store.set_meta("default", "server_region", "europe")

                affinity_calls: list[tuple[int, bool]] = []
                with mock.patch(
                    "fishing_intelligence.overlay._apply_display_affinity",
                    side_effect=lambda h, ex, _u=None: (affinity_calls.append((int(h), bool(ex))), True)[1],
                ):
                    self.assertTrue(overlay._reload_settings(force=True))

                self.assertEqual(overlay._active_app_language(), "en")
                self.assertEqual(overlay.settings.theme, "light")
                self.assertEqual(overlay.status_settings.theme, "light")
                self.assertAlmostEqual(overlay.status_settings.opacity, 0.60, places=3)
                self.assertEqual(overlay.settings.hud_transition_ms, 400)
                self.assertEqual(overlay.status_settings.hud_transition_ms, 400)
                self.assertTrue(overlay.settings.master_auto_hide_enabled)
                self.assertEqual(overlay._active_checklist_server_region(), "europe")
                self.assertEqual(overlay.stamina_profile.region, "europe")
                if sys.platform == "win32":
                    wm_hwnd = overlay._watermark_native_hwnd
                    uid_hwnd = overlay._uid_mask_native_hwnd
                    for expected_hwnd in (101, 102, 103, 104, wm_hwnd):
                        self.assertIn((expected_hwnd, True), affinity_calls)
                    if isinstance(uid_hwnd, int) and uid_hwnd > 0:
                        self.assertIn((uid_hwnd, False), affinity_calls)
            finally:
                overlay.stop()

    def test_checklist_overlay_rolling_overflow_promotion_until_all_done_hides(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-chk-roll-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            t0 = datetime(2026, 12, 29, 8, 0, 0, tzinfo=timezone.utc)
            tok = resolve_theme("dark")
            all_tasks = store.list_tasks("default", server_region="asia", now_utc=t0, locale="vi", include_disabled=True)
            disabled_task = next(tk for tk in all_tasks if not tk.enabled)
            vis_init, _ = store.build_overlay_items_pair(
                "default", server_region="asia", now_utc=t0, grace_seconds=4.0, locale="vi",
            )
            self.assertNotIn(f"task:{disabled_task.task_id}", [it.item_key for it in vis_init])

            store.set_task_config("default", disabled_task.task_id, enabled=True, show_on_overlay=False)
            vis_enabled, _ = store.build_overlay_items_pair(
                "default", server_region="asia", now_utc=t0, grace_seconds=4.0, locale="vi",
            )
            self.assertIn(f"task:{disabled_task.task_id}", [it.item_key for it in vis_enabled])

            store.set_task_config("default", disabled_task.task_id, enabled=False)
            vis0, all0 = store.build_overlay_items_pair(
                "default", server_region="asia", now_utc=t0, grace_seconds=4.0, locale="vi",
            )
            self.assertNotIn(f"task:{disabled_task.task_id}", [it.item_key for it in vis0])
            self.assertGreaterEqual(len(vis0), 6)
            st0 = resolve_checklist_overlay_state(
                visible_items=vis0, all_pinned_items=all0, seconds_to_reset=7200, daily_period_key="2026-12-29",
            )
            res0 = render_checklist_overlay_image(
                st0, tok, scale=1.0, alt_hover=False, locale="vi", max_width=250, max_height=155,
            )
            visible_cap = len(res0.item_rects)
            self.assertGreaterEqual(visible_cap, 2)
            self.assertLess(visible_cap, len(vis0))
            overflow0 = len(vis0) - visible_cap
            self.assertTrue(any(f"+{overflow0}" in s for s in res0.rendered_strings))

            first_key = vis0[0].item_key
            promoted_key = vis0[visible_cap].item_key
            self.assertIn(first_key, res0.item_rects)
            self.assertNotIn(promoted_key, res0.item_rects)

            first_tid = first_key.split(":", 1)[1]
            store.set_task_progress("default", first_tid, completed=True, server_region="asia", now_utc=t0)

            t_grace = t0 + timedelta(seconds=1.5)
            vis_g, all_g = store.build_overlay_items_pair(
                "default", server_region="asia", now_utc=t_grace, grace_seconds=4.0, locale="vi",
            )
            self.assertTrue(any(it.item_key == first_key and it.fading for it in vis_g))

            t_after = t0 + timedelta(seconds=5.0)
            vis1, all1 = store.build_overlay_items_pair(
                "default", server_region="asia", now_utc=t_after, grace_seconds=4.0, locale="vi",
            )
            self.assertFalse(any(it.item_key == first_key for it in vis1))
            st1 = resolve_checklist_overlay_state(
                visible_items=vis1, all_pinned_items=all1, seconds_to_reset=7200, daily_period_key="2026-12-29",
            )
            res1 = render_checklist_overlay_image(
                st1, tok, scale=1.0, alt_hover=False, locale="vi", max_width=250, max_height=155,
            )
            self.assertNotIn(first_key, res1.item_rects)
            self.assertIn(promoted_key, res1.item_rects)
            overflow1 = len(vis1) - len(res1.item_rects)
            self.assertEqual(overflow1, overflow0 - 1)
            if overflow1 > 0:
                self.assertTrue(any(f"+{overflow1}" in s for s in res1.rendered_strings))

            for it in list(all1):
                if it.item_key.startswith("task:"):
                    store.set_task_progress(
                        "default", it.item_key.split(":", 1)[1], completed=True, server_region="asia", now_utc=t_after,
                    )
                elif it.item_key.startswith("nb_game:"):
                    nb_id = it.item_key.split(":", 1)[1]
                    for _ in range(max(1, it.target)):
                        store.overlay_click_item("default", it.item_key, server_region="asia", now_utc=t_after)

            t_done = t_after + timedelta(seconds=5.0)
            vis_done, all_done = store.build_overlay_items_pair(
                "default", server_region="asia", now_utc=t_done, grace_seconds=4.0, locale="vi",
            )
            self.assertEqual(vis_done, [])
            st_done = resolve_checklist_overlay_state(
                visible_items=vis_done, all_pinned_items=all_done, seconds_to_reset=7200, daily_period_key="2026-12-29",
            )
            self.assertEqual(st_done.mode, "hidden")
            self.assertFalse(should_show_checklist_overlay(st_done))

    def test_zero_sqlite_idle_ticks_and_pure_alpha_fade_transform(self) -> None:
        now_t = [500.0]
        with tempfile.TemporaryDirectory(prefix="pep-zero-block-") as tmp:
            tmp_dir = Path(tmp)
            store = DailyChecklistStore(data_dir=tmp_dir)
            ov_store = OverlaySettingsStore(tmp_dir / "overlay-settings.json")
            st_store = OverlaySettingsStore(tmp_dir / "status-bar-settings.json")
            ov_store.save(OverlaySettings())
            st_store.save(OverlaySettings())
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: now_t[0],
                settings_path=ov_store.path,
                status_settings_path=st_store.path,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._checklist_store = store
                overlay._gameplay_active = True
                overlay._status_visible = True
                overlay._last_state = "idle"
                lay = OverlayLayout.fit_window(
                    Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080), 96.0, overlay.settings, overlay.status_settings,
                )
                vm = OverlayViewModel.from_observation(
                    FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                    dashboard={"counts": {"fish": 1}},
                )
                overlay._last_view = (lay, vm)
                fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
                with patch("fishing_intelligence.overlay.utcnow", return_value=fixed_utc):
                    overlay._reload_settings(force=True)
                    overlay._tick_status()
                    overlay._sync_checklist_overlay(lay, now=500.0, now_utc=fixed_utc)

                    with patch.object(store, "build_overlay_items_pair", wraps=store.build_overlay_items_pair) as spy_items, \
                            patch.object(store, "get_meta", wraps=store.get_meta) as spy_meta:
                        for step in range(20):
                            now_t[0] = 500.0 + step * 0.01
                            overlay._tick_status()
                            overlay._sync_checklist_overlay(lay, now=now_t[0], now_utc=fixed_utc)
                        self.assertEqual(spy_items.call_count, 0)
                        self.assertEqual(spy_meta.call_count, 0)

                commit_calls = 0
                transform_calls = 0

                class _FakeSurface:
                    ready = True
                    size = (300, 60)

                    def commit(self, *_a, **_k) -> bool:
                        nonlocal commit_calls
                        commit_calls += 1
                        return True

                    def update_transform(self, *_a, **_k) -> bool:
                        nonlocal transform_calls
                        transform_calls += 1
                        return True

                    def close(self) -> None:
                        return None

                from PIL import Image as _PilImg
                overlay._status_layered_image = _PilImg.new("RGBA", (300, 60), (0, 0, 0, 0))
                overlay._status_layered_surface = _FakeSurface()
                overlay._status_native_hwnd = 9001
                overlay._status_native_rect = (100, 900, 300, 60)
                overlay._status_per_pixel_active = True
                overlay._status_fade_anim = {
                    "start_alpha": 0.0,
                    "target_alpha": 0.80,
                    "started_at": 600.0,
                    "duration": 0.25,
                    "hide_on_complete": False,
                }
                with patch("fishing_intelligence.overlay.sys.platform", "win32"):
                    now_t[0] = 600.08
                    overlay._step_status_fade()
                    now_t[0] = 600.16
                    overlay._step_status_fade()
                    now_t[0] = 600.26
                    overlay._step_status_fade()
                self.assertEqual(commit_calls, 0)
                self.assertEqual(transform_calls, 3)
            finally:
                overlay.stop()

    def test_rebella_overlay_item_renders_clean_checkbox_without_counter(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-reb-ov-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            t0 = datetime(2026, 12, 29, 8, 0, 0, tzinfo=timezone.utc)
            vis, all_pin = store.build_overlay_items_pair(
                "uid_reb_ov", server_region="asia", now_utc=t0, grace_seconds=4.0, locale="vi",
            )
            reb_items = [it for it in vis if it.item_key == "nb_game:rebella"]
            self.assertEqual(len(reb_items), 1)
            reb_it = reb_items[0]
            self.assertEqual(reb_it.kind, "checkbox")
            self.assertEqual(reb_it.target, 1)
            self.assertEqual(reb_it.count, 0)
            self.assertFalse(reb_it.completed)

            st = resolve_checklist_overlay_state(
                visible_items=(reb_it,),
                all_pinned_items=(reb_it,),
                seconds_to_reset=7200,
                daily_period_key="2026-12-29",
            )
            res = render_checklist_overlay_image(st, resolve_theme("dark"), scale=1.25, locale="vi")
            self.assertIn("nb_game:rebella", res.item_rects)
            self.assertTrue(any("Rebella" in s for s in res.rendered_strings))
            self.assertFalse(any("0/3" in s or "1/3" in s for s in res.rendered_strings))
            row_strings = [s for s in res.rendered_strings if s != "0/1"]
            self.assertEqual(len(res.rendered_strings) - len(row_strings), 1)

            click_done = store.overlay_click_item("uid_reb_ov", "nb_game:rebella", server_region="asia", now_utc=t0)
            self.assertTrue(click_done["changed"])
            self.assertTrue(click_done["completed"])
            self.assertEqual(click_done["count"], 1)
            self.assertFalse(click_done["undone"])

            click_undo = store.overlay_click_item(
                "uid_reb_ov", "nb_game:rebella", server_region="asia", now_utc=t0 + timedelta(seconds=1.0),
            )
            self.assertTrue(click_undo["changed"])
            self.assertFalse(click_undo["completed"])
            self.assertEqual(click_undo["count"], 0)
            self.assertTrue(click_undo["undone"])

    def test_checklist_alt_drag_wndproc_and_async_fallback_from_header_and_row_with_zero_snapback(self) -> None:
        from fishing_intelligence.overlay_settings import reset_checklist_overlay_position

        now_box = [200.0]
        with tempfile.TemporaryDirectory(prefix="pep-chk-drag-") as tmp:
            tmp_dir = Path(tmp)
            ov_store = OverlaySettingsStore(tmp_dir / "overlay-settings.json")
            st_store = OverlaySettingsStore(tmp_dir / "status-bar-settings.json")
            ov_store.save(OverlaySettings())
            st_store.save(OverlaySettings())
            store = DailyChecklistStore(data_dir=tmp_dir)
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: now_box[0],
                settings_path=ov_store.path,
                status_settings_path=st_store.path,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._checklist_store = store
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                lay = OverlayLayout.fit_window(
                    Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080), 96.0, overlay.settings, overlay.status_settings,
                )
                overlay._last_view = (
                    lay,
                    OverlayViewModel.from_observation(
                        FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                    ),
                )
                fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
                with mock.patch("fishing_intelligence.overlay.utcnow", return_value=fixed_utc):
                    overlay._sync_checklist_overlay(lay, now=now_box[0], now_utc=fixed_utc)
                    now_box[0] += 0.5
                    overlay._sync_checklist_overlay(lay, now=now_box[0], now_utc=fixed_utc)
                    default_rect = overlay._checklist_native_rect
                    self.assertIsNotNone(default_rect)
                    self.assertGreater(default_rect[0], 1200)

                    hdr = overlay._checklist_header_rect
                    sx0 = default_rect[0] + hdr[0] + hdr[2] // 2
                    sy0 = default_rect[1] + hdr[1] + hdr[3] // 2
                    overlay._drain_checklist_wndproc_event("down", sx0 - default_rect[0], sy0 - default_rect[1], sx0, sy0)
                    self.assertTrue(overlay._checklist_drag_pending)
                    self.assertFalse(overlay._checklist_dragging)
                    overlay._drain_checklist_wndproc_event("move", sx0 - 400 - default_rect[0], sy0 + 110 - default_rect[1], sx0 - 400, sy0 + 110)
                    self.assertTrue(overlay._checklist_dragging)
                    mid_rect = overlay._checklist_native_rect
                    self.assertLess(mid_rect[0], default_rect[0] - 350)
                    self.assertGreater(mid_rect[1], default_rect[1] + 80)
                    overlay._drain_checklist_wndproc_event("up", sx0 - 400 - mid_rect[0], sy0 + 110 - mid_rect[1], sx0 - 400, sy0 + 110)
                    self.assertFalse(overlay._checklist_dragging)
                    after_hdr_drag = overlay._checklist_native_rect
                    self.assertIsNotNone(overlay.status_settings.checklist_overlay_rel_x)
                    self.assertIsNotNone(overlay.status_settings.checklist_overlay_rel_y)
                    disk_saved = st_store.load()
                    self.assertEqual(disk_saved.checklist_overlay_rel_x, overlay.status_settings.checklist_overlay_rel_x)
                    self.assertEqual(disk_saved.checklist_overlay_rel_y, overlay.status_settings.checklist_overlay_rel_y)

                    for tick in range(5):
                        now_box[0] += 0.25
                        overlay._reload_settings(force=(tick == 2))
                        overlay._sync_checklist_overlay(lay, now=now_box[0], now_utc=fixed_utc)
                    self.assertEqual(overlay._checklist_native_rect[:2], after_hdr_drag[:2])

                    item_key = next(iter(overlay._checklist_item_rects))
                    ir = overlay._checklist_item_rects[item_key]
                    tid = item_key.split(":", 1)[1]
                    before_cnt = {t.task_id: t.count for t in store.list_tasks("default", server_region="asia", now_utc=fixed_utc)}.get(tid, 0)
                    rx0 = after_hdr_drag[0] + ir[0] + ir[2] // 2
                    ry0 = after_hdr_drag[1] + ir[1] + ir[3] // 2
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(rx0, ry0)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=True),
                    ):
                        self.assertEqual(overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.1), "checklist_down")
                    self.assertTrue(overlay._checklist_drag_pending)
                    self.assertFalse(overlay._checklist_dragging)
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(rx0 - 320, ry0 + 95)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=True),
                    ):
                        overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.12)
                    self.assertTrue(overlay._checklist_dragging)
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(rx0 - 320, ry0 + 95)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=False),
                    ):
                        self.assertEqual(overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.14), "checklist_up")
                    self.assertFalse(overlay._checklist_dragging)
                    after_row_drag = overlay._checklist_native_rect
                    self.assertLess(after_row_drag[0], after_hdr_drag[0] - 280)
                    self.assertGreater(after_row_drag[1], after_hdr_drag[1] + 70)
                    after_drag_cnt = {t.task_id: t.count for t in store.list_tasks("default", server_region="asia", now_utc=fixed_utc)}.get(tid, 0)
                    self.assertEqual(after_drag_cnt, before_cnt)

                    for _ in range(3):
                        now_box[0] += 0.3
                        overlay._sync_checklist_overlay(lay, now=now_box[0], now_utc=fixed_utc)
                    self.assertEqual(overlay._checklist_native_rect[:2], after_row_drag[:2])

                    ir2 = overlay._checklist_item_rects[item_key]
                    cx_click = after_row_drag[0] + ir2[0] + ir2[2] // 2
                    cy_click = after_row_drag[1] + ir2[1] + ir2[3] // 2
                    t_click0 = time.perf_counter()
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(cx_click, cy_click)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=True),
                    ):
                        self.assertEqual(overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.5), "checklist_down")
                    with (
                        mock.patch.object(overlay, "_effective_orders_alt_active", return_value=True),
                        mock.patch("fishing_intelligence.overlay._win32_cursor_pos", return_value=(cx_click + 2, cy_click + 2)),
                        mock.patch("fishing_intelligence.overlay._win32_lbutton_is_down", return_value=False),
                    ):
                        self.assertEqual(overlay._poll_alt_lbutton_fallback(now=now_box[0] + 0.52), "checklist_up")
                    click_ms = (time.perf_counter() - t_click0) * 1000.0
                    self.assertLess(click_ms, 120.0)
                    after_click_cnt = {t.task_id: t.count for t in store.list_tasks("default", server_region="asia", now_utc=fixed_utc)}.get(tid, 0)
                    self.assertEqual(after_click_cnt, before_cnt + 1)

                    reset_st = reset_checklist_overlay_position(overlay.status_settings)
                    st_store.save(reset_st)
                    ov_store.save(reset_checklist_overlay_position(overlay.settings))
                    overlay._reload_settings(force=True)
                    overlay._sync_checklist_overlay(lay, now=now_box[0] + 1.0, now_utc=fixed_utc)
                    self.assertIsNone(overlay.status_settings.checklist_overlay_rel_x)
                    self.assertIsNone(overlay.status_settings.checklist_overlay_rel_y)
                    self.assertGreater(overlay._checklist_native_rect[0], 1500)
                    self.assertLessEqual(abs(overlay._checklist_native_rect[0] - default_rect[0]), 8)
                    self.assertGreaterEqual(overlay._checklist_native_rect[1], default_rect[1])
                    self.assertLess(overlay._checklist_native_rect[1], after_row_drag[1])
            finally:
                overlay.stop()

    def test_safe_zone_layout_5row_compact_checklist_and_orders_reflow_all_resolutions(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-sz-all-") as tmp:
            td = Path(tmp)
            store = DailyChecklistStore(data_dir=td)
            mgr = OrderManager(data_dir=td)
            mgr.create_order({"fish": 100, "shore_creature": 100, "bug": 100}, customer_name="a", start_immediately=True)
            fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
            tok = resolve_theme("dark")
            vis_all, all_pin = store.build_overlay_items_pair(
                "uid_sz", server_region="asia", now_utc=fixed_utc, grace_seconds=4.0, locale="vi",
            )
            self.assertGreater(len(vis_all), MAX_VISIBLE_CHECKLIST_ROWS)
            chk_state = resolve_checklist_overlay_state(
                visible_items=vis_all, all_pinned_items=all_pin, seconds_to_reset=7200, daily_period_key="2026-04-15",
            )
            ord_state = build_orders_overlay_view_state(mgr)

            for sw, sh in ((1024, 768), (1920, 1080), (2560, 1600)):
                lay = OverlayLayout.fit_window(Rect(0, 0, sw, sh), None, 96.0, OverlaySettings(), OverlaySettings())
                sc = lay.scale
                r_margin = hud_edge_margin_px(sh)
                self.assertEqual(r_margin, safe_bottom_margin(sh))
                gap = stack_gap_px(sc)
                top_y = safe_right_top_y(sh)
                bot_y = safe_right_bottom_y(sh)

                self.assertEqual(sw - lay.panel.right, 0)
                self.assertEqual(sh - lay.status_bar.bottom, r_margin)

                for alt_h in (False, True):
                    ord_img = render_orders_overlay_image(ord_state, tok, scale=sc, alt_hover=alt_h, locale="vi")
                    ox, oy, ow, oh = plan_orders_overlay_rect(
                        client_origin=(0, 0),
                        client_width=sw,
                        client_height=sh,
                        card_width=ord_img.width,
                        card_height=ord_img.height,
                        scale=sc,
                        activity_area_top=lay.panel.y,
                        activity_area_right=lay.panel.right,
                    )
                    self.assertEqual(sw - (ox + ow), r_margin)
                    self.assertGreaterEqual(oy, top_y)

                    max_w, _ry, max_h = compute_right_stack_checklist_bounds(
                        sw, sh, scale=sc, orders_bottom=oy + oh, tab_wheel_top=min(lay.reserved["gauge"].y, bot_y),
                        activity_reserve_height=lay.panel.height,
                    )
                    chk_img = render_checklist_overlay_image(
                        chk_state, tok, scale=sc, alt_hover=False, locale="vi", max_width=max_w, max_height=max_h,
                    )
                    self.assertLessEqual(len(chk_img.item_rects), MAX_VISIBLE_CHECKLIST_ROWS)
                    cx, cy, cw, ch = plan_checklist_overlay_rect(
                        client_origin=(0, 0),
                        client_width=sw,
                        client_height=sh,
                        card_width=chk_img.width,
                        card_height=chk_img.height,
                        scale=sc,
                        dock_mode="right",
                        orders_bottom=oy + oh,
                        right_edge_x=ox + ow,
                        tab_wheel_top=min(lay.reserved["gauge"].y, bot_y),
                    )
                    self.assertEqual(sw - (cx + cw), r_margin)
                    self.assertGreaterEqual(cy, oy + oh + gap)
                    act_y = plan_right_stack_activity_y(
                        default_y=lay.panel.y,
                        panel_height=lay.panel.height,
                        client_height=sh,
                        scale=sc,
                        orders_bottom=oy + oh,
                        checklist_bottom=cy + ch,
                        tab_wheel_top=min(lay.reserved["gauge"].y, bot_y),
                    )
                    self.assertGreaterEqual(act_y, cy + ch + gap)
                    self.assertLessEqual(act_y + lay.panel.height, lay.reserved["gauge"].y)

            overlay = DesktopOverlay(_DummyObserver(), clock=lambda: 100.0, settings_path=None, status_settings_path=None)
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._order_manager = mgr
                overlay._checklist_store = store
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                lay1080 = OverlayLayout.fit_window(Rect(0, 0, 1920, 1080), None, 96.0, overlay.settings, overlay.status_settings)
                overlay._last_view = (
                    lay1080,
                    OverlayViewModel.from_observation(FishingObservation(fixed_utc, ObserverStatus.WAITING)),
                )
                with mock.patch("fishing_intelligence.overlay.utcnow", return_value=fixed_utc):
                    overlay._sync_orders_overlay(lay1080, now=100.0)
                    overlay._sync_checklist_overlay(lay1080, now=100.0, now_utc=fixed_utc)
                    ord_r = overlay._orders_native_rect
                    chk_r = overlay._checklist_native_rect
                    self.assertGreaterEqual(chk_r[1], ord_r[1] + ord_r[3] + stack_gap_px(lay1080.scale))

                    overlay.status_settings = replace(overlay.status_settings, orders_overlay_rel_x=0.05, orders_overlay_rel_y=0.20)
                    overlay._sync_orders_overlay(lay1080, now=100.5)
                    overlay._sync_checklist_overlay(lay1080, now=100.5, now_utc=fixed_utc)
                    chk_reflow = overlay._checklist_native_rect
                    self.assertLessEqual(abs(chk_reflow[1] - safe_right_top_y(1080)), 2)
                    self.assertEqual(1920 - (chk_reflow[0] + chk_reflow[2]), hud_edge_margin_px(1080))
            finally:
                overlay.stop()

    def test_precision_farming_mode_hides_orders_checklist_activity_and_1frame_fast_transition(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-farm-strict-") as tmp:
            td = Path(tmp)
            store = DailyChecklistStore(data_dir=td)
            mgr = OrderManager(data_dir=td)
            mgr.create_order({"fish": 50}, customer_name="a", start_immediately=True)
            fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
            overlay = DesktopOverlay(_DummyObserver(), clock=lambda: 50.0, settings_path=None, status_settings_path=None)
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._order_manager = mgr
                overlay._checklist_store = store
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                overlay._card_available = True
                overlay._visible = True

                tracker = overlay._status_dock_tier_tracker
                self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_SHARE, timestamp=1.0), STATUS_DOCK_ABOVE_SHARE)
                self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_FARM, timestamp=1.06), STATUS_DOCK_ABOVE_FARM)
                self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_SHARE, timestamp=1.12), STATUS_DOCK_ABOVE_SHARE)
                self.assertEqual(tracker.observe(STATUS_DOCK_ABOVE_FARM, timestamp=1.18), STATUS_DOCK_ABOVE_FARM)
                self.assertEqual(tracker.observe(STATUS_DOCK_DEFAULT, timestamp=1.24), STATUS_DOCK_DEFAULT)
                self.assertLessEqual(overlay._STATUS_SLIDE_ANIM_S, 0.14)

                lay_norm = OverlayLayout.fit_window(
                    Rect(0, 0, 1920, 1080), None, 96.0, overlay.settings, overlay.status_settings,
                    status_dock_tier=STATUS_DOCK_ABOVE_SHARE,
                )
                lay_farm = OverlayLayout.fit_window(
                    Rect(0, 0, 1920, 1080), None, 96.0, overlay.settings, overlay.status_settings,
                    status_dock_tier=STATUS_DOCK_ABOVE_FARM,
                )
                vm = OverlayViewModel.from_observation(
                    FishingObservation(fixed_utc, ObserverStatus.WAITING),
                    dashboard={"counts": {"fish": 2, "gather_wood": 15}},
                )
                overlay._last_view = (lay_norm, vm)
                with mock.patch("fishing_intelligence.overlay.utcnow", return_value=fixed_utc):
                    overlay._draw_status(overlay._render_status_model(lay_norm, vm))
                    overlay._position_status_bar(lay_norm)
                    overlay._sync_orders_overlay(lay_norm, now=50.0)
                    overlay._sync_checklist_overlay(lay_norm, now=50.0, now_utc=fixed_utc)
                    self.assertTrue(overlay._orders_visible)
                    self.assertTrue(overlay._checklist_visible)

                    overlay._last_view = (lay_farm, vm)
                    overlay._status_dock_tier = STATUS_DOCK_ABOVE_FARM
                    overlay._farm_toolbar_visible = True
                    farm_render = overlay._render_status_model(lay_farm, vm)
                    overlay._draw_status(farm_render)
                    overlay._position_status_bar(lay_farm)
                    overlay._show()
                    overlay._sync_orders_overlay(lay_farm, now=50.1)
                    overlay._sync_checklist_overlay(lay_farm, now=50.1, now_utc=fixed_utc)
                    self.assertEqual(len(farm_render.status_rows), 1)
                    self.assertTrue(overlay._status_visible)
                    self.assertFalse(overlay._orders_visible)
                    self.assertFalse(overlay._checklist_visible)
                    self.assertFalse(overlay._visible)

                    overlay._last_view = (lay_norm, vm)
                    overlay._status_dock_tier = STATUS_DOCK_ABOVE_SHARE
                    overlay._farm_toolbar_visible = False
                    overlay._sync_orders_overlay(lay_norm, now=50.2)
                    overlay._sync_checklist_overlay(lay_norm, now=50.2, now_utc=fixed_utc)
                    self.assertTrue(overlay._orders_visible)
                    self.assertTrue(overlay._checklist_visible)
            finally:
                overlay.stop()

    def test_row2_and_row3_auto_hide_when_idle_and_wake_only_on_matching_banner(self) -> None:
        now_t = [100.0]
        fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
        cfg = OverlaySettings(
            master_auto_hide_enabled=False,
            row2_enabled=True,
            row2_auto_hide_enabled=True,
            row2_auto_hide_seconds=30,
            show_status_gather_row=True,
            row3_auto_hide_enabled=True,
            gather_row_auto_hide_seconds=30,
            row3_auto_hide_seconds=30,
            hud_transition_ms=0,
        )
        overlay = DesktopOverlay(_DummyObserver(), clock=lambda: now_t[0], settings_path=None, status_settings_path=None)
        try:
            overlay.root.withdraw()
            overlay.status_root.withdraw()
            overlay.status_settings = cfg
            overlay.settings = cfg
            overlay._status_visible = True
            overlay._gameplay_active = True
            overlay._last_state = "idle"
            lay_norm = OverlayLayout.fit_window(Rect(0, 0, 1920, 1080), None, 96.0, cfg, cfg)
            lay_farm = OverlayLayout.fit_window(
                Rect(0, 0, 1920, 1080), None, 96.0, cfg, cfg, status_dock_tier=STATUS_DOCK_ABOVE_FARM,
            )
            vm_counts = OverlayViewModel.from_observation(
                FishingObservation(fixed_utc, ObserverStatus.WAITING),
                dashboard={"counts": {"fish": 2, "gather_wood": 53, "gather_ore": 5}},
            )
            vm_empty = OverlayViewModel.from_observation(
                FishingObservation(fixed_utc, ObserverStatus.WAITING),
                dashboard={"counts": {}},
            )
            r0 = overlay._render_status_model(lay_norm, vm_counts)
            self.assertEqual(len(r0.status_rows), 3)

            now_t[0] = 110.0
            r10 = overlay._render_status_model(lay_norm, vm_counts)
            self.assertEqual(len(r10.status_rows), 3)

            now_t[0] = 115.0
            overlay._render_status_model(lay_farm, vm_empty)
            now_t[0] = 120.0
            overlay._render_status_model(lay_norm, vm_counts)

            now_t[0] = 131.0
            r31 = overlay._render_status_model(lay_norm, vm_counts)
            self.assertEqual(len(r31.status_rows), 1)
            self.assertTrue(overlay._row2_auto_hidden)
            self.assertTrue(overlay._row3_auto_hidden)

            now_t[0] = 140.0
            gather_ev = SimpleNamespace(event_type="gather")
            overlay._note_status_activity(event=gather_ev, now_mono=now_t[0])
            vm_wood2 = OverlayViewModel.from_observation(
                FishingObservation(fixed_utc + timedelta(seconds=40), ObserverStatus.WAITING),
                dashboard={"counts": {"fish": 2, "gather_wood": 54, "gather_ore": 5}},
            )
            r_wake = overlay._render_status_model(lay_norm, vm_wood2)
            self.assertTrue(overlay._row2_auto_hidden)
            self.assertFalse(overlay._row3_auto_hidden)
            self.assertEqual(len(r_wake.status_rows), 2)

            now_t[0] = 171.0
            r_hide2 = overlay._render_status_model(lay_norm, vm_wood2)
            self.assertTrue(overlay._row2_auto_hidden)
            self.assertTrue(overlay._row3_auto_hidden)
            self.assertEqual(len(r_hide2.status_rows), 1)
        finally:
            overlay.stop()

    def test_visible_pixel_alpha_border_to_border_gap_orders_checklist_activity_10_to_18px(self) -> None:
        from fishing_intelligence.hud_render import measure_rgba_vertical_insets, render_activity_layered_image

        fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
        for sw, sh in ((1920, 1080), (2560, 1600)):
            with tempfile.TemporaryDirectory(prefix="pep-gap-alpha-") as tmp:
                td = Path(tmp)
                store = DailyChecklistStore(data_dir=td)
                mgr = OrderManager(data_dir=td)
                mgr.create_order({"fish": 100, "shore_creature": 100, "bug": 100}, customer_name="a", start_immediately=True)
                cfg = OverlaySettings(
                    orders_overlay_rel_x=0.9925,
                    orders_overlay_rel_y=0.179,
                    checklist_overlay_rel_x=0.9921,
                    checklist_overlay_rel_y=0.4036,
                )
                overlay = DesktopOverlay(_DummyObserver(), clock=lambda: 100.0, settings_path=None, status_settings_path=None)
                try:
                    overlay.root.withdraw()
                    overlay.status_root.withdraw()
                    overlay.settings = cfg
                    overlay.status_settings = cfg
                    overlay._order_manager = mgr
                    overlay._checklist_store = store
                    overlay._status_visible = True
                    overlay._gameplay_active = True
                    overlay._last_state = "idle"
                    lay = OverlayLayout.fit_window(Rect(0, 0, sw, sh), None, 96.0, cfg, cfg)
                    vm = OverlayViewModel.from_observation(FishingObservation(fixed_utc, ObserverStatus.WAITING))
                    overlay._last_view = (lay, vm)
                    act_img, _act_pad = render_activity_layered_image(
                        lay.panel.width, lay.panel.height, resolve_theme("dark"), title="Cá Trắm Cỏ", scale=lay.scale,
                    )
                    overlay._activity_layered_image = act_img
                    overlay._activity_visual_insets = measure_rgba_vertical_insets(act_img)

                    with mock.patch("fishing_intelligence.overlay.utcnow", return_value=fixed_utc):
                        overlay._sync_orders_overlay(lay, now=100.0)
                        overlay._sync_checklist_overlay(lay, now=100.0, now_utc=fixed_utc)
                        overlay._position(lay)

                        def _measure_gaps() -> tuple[int, int]:
                            ord_r = overlay._orders_native_rect
                            chk_r = overlay._checklist_native_rect
                            act_r = overlay._card_native_rect
                            _ot, ob = measure_rgba_vertical_insets(overlay._orders_layered_image)
                            ct, cb = measure_rgba_vertical_insets(overlay._checklist_layered_image)
                            at, _ab = measure_rgba_vertical_insets(overlay._activity_layered_image)
                            ord_chk_gap = (chk_r[1] + ct) - (ord_r[1] + ord_r[3] - ob)
                            chk_act_gap = (act_r[1] + at) - (chk_r[1] + chk_r[3] - cb)
                            return ord_chk_gap, chk_act_gap

                        g_oc_collapsed, g_ca_collapsed = _measure_gaps()
                        self.assertGreaterEqual(g_oc_collapsed, 10, f"{sw}x{sh} collapsed ord->chk gap={g_oc_collapsed}")
                        self.assertLessEqual(g_oc_collapsed, 18, f"{sw}x{sh} collapsed ord->chk gap={g_oc_collapsed}")
                        self.assertGreaterEqual(g_ca_collapsed, 10, f"{sw}x{sh} collapsed chk->act gap={g_ca_collapsed}")
                        self.assertLessEqual(g_ca_collapsed, 18, f"{sw}x{sh} collapsed chk->act gap={g_ca_collapsed}")
                        y_chk_collapsed = overlay._checklist_native_rect[1]

                        ord_r0 = overlay._orders_native_rect
                        overlay._handle_orders_event(
                            "move", 20, 20, ord_r0[0] + 20, ord_r0[1] + 20, alt_down=True, now=100.1,
                        )
                        overlay._position(lay)
                        g_oc_expanded, g_ca_expanded = _measure_gaps()
                        self.assertGreaterEqual(g_oc_expanded, 10, f"{sw}x{sh} expanded ord->chk gap={g_oc_expanded}")
                        self.assertLessEqual(g_oc_expanded, 18, f"{sw}x{sh} expanded ord->chk gap={g_oc_expanded}")
                        self.assertGreaterEqual(g_ca_expanded, 10, f"{sw}x{sh} expanded chk->act gap={g_ca_expanded}")
                        self.assertLessEqual(g_ca_expanded, 18, f"{sw}x{sh} expanded chk->act gap={g_ca_expanded}")
                        self.assertGreater(overlay._checklist_native_rect[1], y_chk_collapsed)

                        overlay._orders_controller.on_hover_leave(100.5)
                        overlay._orders_hover_anchor = None
                        overlay._sync_orders_overlay(lay, now=100.5)
                        overlay._position(lay)
                        g_oc_restored, _ = _measure_gaps()
                        self.assertEqual(overlay._checklist_native_rect[1], y_chk_collapsed)
                        self.assertGreaterEqual(g_oc_restored, 10)
                        self.assertLessEqual(g_oc_restored, 18)
                finally:
                    overlay.stop()

    def test_exact_right_edge_alignment_matches_status_bottom_and_activity_flush(self) -> None:
        from fishing_intelligence.overlay import OverlayRender

        fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
        for sw, sh, expected_m, expected_gap in (
            (1920, 1080, 14, 12),
            (2560, 1600, 19, 16),
        ):
            for preset_name, cfg in (
                ("default_none", OverlaySettings()),
                (
                    "stale_persisted_right_col",
                    OverlaySettings(
                        orders_overlay_rel_x=0.9925,
                        orders_overlay_rel_y=0.179,
                        checklist_overlay_rel_x=0.9921,
                        checklist_overlay_rel_y=0.4036,
                    ),
                ),
            ):
                with tempfile.TemporaryDirectory(prefix="pep-align-") as tmp:
                    td = Path(tmp)
                    store = DailyChecklistStore(data_dir=td)
                    mgr = OrderManager(data_dir=td)
                    mgr.create_order(
                        {"fish": 100, "shore_creature": 100, "bug": 100},
                        customer_name="a",
                        start_immediately=True,
                    )
                    overlay = DesktopOverlay(
                        _DummyObserver(),
                        clock=lambda: 100.0,
                        settings_path=None,
                        status_settings_path=None,
                    )
                    try:
                        overlay.root.withdraw()
                        overlay.status_root.withdraw()
                        overlay.settings = cfg
                        overlay.status_settings = cfg
                        overlay._order_manager = mgr
                        overlay._checklist_store = store
                        overlay._status_visible = True
                        overlay._gameplay_active = True
                        overlay._last_state = "idle"
                        lay = OverlayLayout.fit_window(Rect(0, 0, sw, sh), None, 96.0, cfg, cfg)
                        vm = OverlayViewModel.from_observation(
                            FishingObservation(fixed_utc, ObserverStatus.WAITING),
                            dashboard={"counts": {"fish": 2, "shore_creature": 1, "gather_wood": 53}},
                        )
                        overlay._last_view = (lay, vm)
                        with mock.patch("fishing_intelligence.overlay.utcnow", return_value=fixed_utc):
                            overlay._draw_status(overlay._render_status_model(lay, vm))
                            overlay._position_status_bar(lay)
                            overlay._sync_orders_overlay(lay, now=100.0)
                            overlay._sync_checklist_overlay(lay, now=100.0, now_utc=fixed_utc)
                            act_render = OverlayRender(
                                surface="activity",
                                panel=lay.panel,
                                reserved_regions=(),
                                scale=lay.scale,
                                lines=("🐟 Cá Trắm Cỏ", "Vùng ven biển · Đảo Sao H84"),
                                compact_activity=True,
                                activity_icon="🐟",
                                activity_tier="common",
                            )
                            overlay._place_card(lay, act_render)

                            st_r = overlay._status_native_rect
                            ord_r = overlay._orders_native_rect
                            chk_r = overlay._checklist_native_rect
                            act_r = overlay._card_native_rect
                            _st_t, st_b = measure_rgba_vertical_insets(overlay._status_layered_image)
                            _ord_l, ord_right_pad = measure_rgba_horizontal_insets(overlay._orders_layered_image)
                            _chk_l, chk_right_pad = measure_rgba_horizontal_insets(overlay._checklist_layered_image)
                            _ord_t, ord_b = measure_rgba_vertical_insets(overlay._orders_layered_image)
                            chk_t, chk_b = measure_rgba_vertical_insets(overlay._checklist_layered_image)
                            act_t, _act_b = measure_rgba_vertical_insets(overlay._activity_layered_image)

                            vis_st_bottom_m = sh - (st_r[1] + st_r[3] - st_b)
                            vis_ord_right_edge = ord_r[0] + ord_r[2] - ord_right_pad
                            vis_chk_right_edge = chk_r[0] + chk_r[2] - chk_right_pad
                            vis_ord_right_m = sw - vis_ord_right_edge
                            vis_chk_right_m = sw - vis_chk_right_edge
                            act_right_m = sw - (act_r[0] + act_r[2])

                            tag = f"{sw}x{sh}/{preset_name}"
                            self.assertEqual(vis_st_bottom_m, expected_m, tag)
                            self.assertLessEqual(abs(vis_ord_right_m - vis_st_bottom_m), 1, tag)
                            self.assertLessEqual(abs(vis_chk_right_m - vis_st_bottom_m), 1, tag)
                            self.assertEqual(vis_ord_right_edge, vis_chk_right_edge, tag)
                            self.assertEqual(act_right_m, 0, tag)

                            ord_chk_gap = (chk_r[1] + chk_t) - (ord_r[1] + ord_r[3] - ord_b)
                            chk_act_gap = (act_r[1] + act_t) - (chk_r[1] + chk_r[3] - chk_b)
                            self.assertEqual(ord_chk_gap, expected_gap, tag)
                            self.assertEqual(chk_act_gap, expected_gap, tag)

                            custom_left = replace(
                                cfg,
                                orders_overlay_rel_x=0.25,
                                orders_overlay_rel_y=0.22,
                                checklist_overlay_rel_x=0.25,
                                checklist_overlay_rel_y=0.45,
                            )
                            overlay.settings = custom_left
                            overlay.status_settings = custom_left
                            overlay._sync_orders_overlay(lay, now=100.5)
                            overlay._sync_checklist_overlay(lay, now=100.5, now_utc=fixed_utc)
                            self.assertLess(overlay._orders_native_rect[0], sw // 2, tag)
                            self.assertLess(overlay._checklist_native_rect[0], sw // 2, tag)
                    finally:
                        overlay.stop()

    def test_live_language_switch_updates_overlay_checklist_immediately_vi_th_ja_vi(self) -> None:
        from fishing_intelligence.i18n import t as i18n_t

        fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory(prefix="pep-ov-lang-sync-") as tmp:
            td = Path(tmp)
            store = DailyChecklistStore(data_dir=td)
            overlay = DesktopOverlay(
                _DummyObserver(),
                clock=lambda: 100.0,
                settings_path=None,
                status_settings_path=None,
            )
            try:
                overlay.root.withdraw()
                overlay.status_root.withdraw()
                overlay._checklist_store = store
                overlay._status_visible = True
                overlay._gameplay_active = True
                overlay._last_state = "idle"
                lay = OverlayLayout.fit_window(Rect(0, 0, 1920, 1080), None, 96.0, overlay.settings, overlay.status_settings)
                vm = OverlayViewModel.from_observation(FishingObservation(fixed_utc, ObserverStatus.WAITING))
                overlay._last_view = (lay, vm)
                with mock.patch("fishing_intelligence.overlay.utcnow", return_value=fixed_utc):
                    for lang in ("vi", "th", "ja", "zh-CN", "ko", "vi"):
                        new_cfg = replace(overlay.settings, language=lang, game_language="auto")
                        overlay._settings_changed(new_cfg, _rerender=False)
                        overlay.status_settings = replace(overlay.status_settings, language=lang, game_language="auto")
                        self.assertEqual(overlay._active_app_language(), lang)
                        overlay._sync_checklist_overlay(lay, now=100.0, now_utc=fixed_utc)
                        cached = overlay._checklist_items_cache
                        self.assertIsNotNone(cached)
                        self.assertEqual(cached[0][4], lang)
                        expected_first = i18n_t("checklist.task.phone_star_anchors", lang)
                        titles = [it.title for it in cached[1]]
                        self.assertIn(expected_first, titles, f"{lang}: missing localized task {expected_first!r}")
            finally:
                overlay.stop()

    def test_transient_foreground_blips_never_blink_overlays_while_real_alttab_hides_immediately(self) -> None:
        from fishing_intelligence.live import is_hwnd_owned_by, is_transient_non_app_foreground

        target_hwnd = 0x1111
        target_pid = 4242
        real_app_hwnd = 0x2222
        dead_ephemeral_hwnd = 0x3333
        tool_hwnd = 0x4444
        ime_hwnd = 0x5555
        same_pid_helper_hwnd = 0x6666

        class _FakeUser32:
            def __init__(self) -> None:
                self.fg = target_hwnd
                self.target_iconic = False
                self.windows = {
                    target_hwnd: {"valid": True, "visible": True, "pid": target_pid, "ex": 0, "rect": (0, 0, 2560, 1600), "cls": "UnityWndClass"},
                    real_app_hwnd: {"valid": True, "visible": True, "pid": 9001, "ex": 0x40000, "rect": (100, 100, 1200, 800), "cls": "Chrome_WidgetWin_1"},
                    dead_ephemeral_hwnd: {"valid": False, "visible": False, "pid": 9002, "ex": 0, "rect": (0, 0, 0, 0), "cls": ""},
                    tool_hwnd: {"valid": True, "visible": True, "pid": 9003, "ex": 0x80, "rect": (0, 0, 200, 60), "cls": "ToastWnd"},
                    ime_hwnd: {"valid": True, "visible": True, "pid": 9004, "ex": 0, "rect": (0, 0, 120, 40), "cls": "MSCTFIME UI"},
                    same_pid_helper_hwnd: {"valid": True, "visible": True, "pid": target_pid, "ex": 0, "rect": (0, 0, 400, 300), "cls": "UnityHelperWnd"},
                }

            def GetForegroundWindow(self):
                return self.fg

            def IsWindow(self, h):
                return bool(self.windows.get(int(h.value), {}).get("valid", False))

            def IsWindowVisible(self, h):
                return bool(self.windows.get(int(h.value), {}).get("visible", False))

            def IsIconic(self, h):
                return bool(int(h.value) == target_hwnd and self.target_iconic)

            def GetWindow(self, _h, _cmd):
                return 0

            def GetWindowThreadProcessId(self, h, pid_ptr):
                pid_ptr._obj.value = int(self.windows.get(int(h.value), {}).get("pid", 0))
                return 1

            def GetWindowLongW(self, h, _idx):
                return int(self.windows.get(int(h.value), {}).get("ex", 0))

            def GetWindowRect(self, h, rect_ptr):
                r = self.windows.get(int(h.value), {}).get("rect", (0, 0, 0, 0))
                rect_ptr._obj.left, rect_ptr._obj.top, rect_ptr._obj.right, rect_ptr._obj.bottom = r
                return 1

            def GetClassNameW(self, h, buf, _max_len):
                cls = str(self.windows.get(int(h.value), {}).get("cls", ""))
                buf.value = cls
                return len(cls)

        u32 = _FakeUser32()
        self.assertTrue(is_hwnd_owned_by(u32, same_pid_helper_hwnd, target_hwnd))
        self.assertTrue(is_transient_non_app_foreground(u32, 0, target_hwnd))
        self.assertTrue(is_transient_non_app_foreground(u32, dead_ephemeral_hwnd, target_hwnd))
        self.assertTrue(is_transient_non_app_foreground(u32, tool_hwnd, target_hwnd))
        self.assertTrue(is_transient_non_app_foreground(u32, ime_hwnd, target_hwnd))
        self.assertFalse(is_transient_non_app_foreground(u32, real_app_hwnd, target_hwnd))

        u32.target_iconic = True
        self.assertFalse(is_transient_non_app_foreground(u32, 0, target_hwnd))
        self.assertFalse(is_transient_non_app_foreground(u32, tool_hwnd, target_hwnd))
        u32.target_iconic = False

        now_box = [100.0]
        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov.settings = OverlaySettings(streamer_mode=False)
        ov.status_settings = OverlaySettings(streamer_mode=False)
        ov._stopped = False
        ov._visible = True
        ov._status_visible = True
        ov._orders_visible = True
        ov._checklist_visible = True
        ov._uid_mask_visible = False
        ov._focus_cutoff = None
        ov._discard = False
        ov._clock = lambda: now_box[0]
        ov.root = None
        validated_id = SimpleNamespace(hwnd=target_hwnd, process_id=target_pid)
        ov._validated_target = validated_id
        provider = SimpleNamespace(
            user32=u32,
            owns_foreground=lambda fg, tgt: is_hwnd_owned_by(u32, fg, tgt),
            foreground_hwnd=lambda: u32.fg,
        )
        ov.target_validator = SimpleNamespace(
            provider=provider,
            validate=lambda: validated_id if is_hwnd_owned_by(u32, u32.fg, target_hwnd) else None,
        )
        hide_calls: list[str] = []
        ov._hide = lambda: hide_calls.append("hide")
        ov._process_orders_events = lambda: None
        ov._sync_orders_alt_state = lambda: None
        ov._poll_alt_lbutton_fallback = lambda: None
        ov._sync_farm_timer_alt_state = lambda: None
        ov._poll_fast_dock_tier = lambda: False

        u32.fg = target_hwnd
        ov._on_foreground_event(dead_ephemeral_hwnd)
        self.assertEqual(hide_calls, [])
        self.assertFalse(ov._discard)

        u32.fg = tool_hwnd
        ov._on_foreground_event(tool_hwnd)
        self.assertEqual(hide_calls, [])
        self.assertIsNotNone(getattr(ov, "_pending_fg_verify_deadline", None))

        u32.fg = target_hwnd
        now_box[0] = 100.05
        ov._pump_win32_callbacks()
        self.assertEqual(hide_calls, [])
        self.assertIsNone(getattr(ov, "_pending_fg_verify_deadline", None))

        u32.fg = real_app_hwnd
        with mock.patch("fishing_intelligence.overlay._win32_hwnd_is_screen_capture_tool", return_value=False):
            ov._on_foreground_event(real_app_hwnd)
        self.assertEqual(hide_calls, ["hide"])
        self.assertTrue(ov._discard)

    def test_blocking_menu_hysteresis_and_wgc_runtime_black_frame_skip(self) -> None:
        from collections import deque
        import threading
        from fishing_intelligence.live import _GraphicsCaptureStream

        w, h = 640, 360
        non_black = bytes([40, 80, 120, 255]) * (w * h)
        fr = CaptureFrame("f1", datetime.now(timezone.utc), w, h, non_black, "BGRA32", w * 4)

        gate_live = GameplaySurfaceGate(hysteresis_frames=3)
        gate_live._was_active = True
        gate_live._last_active_tool = "axe"
        with mock.patch("fishing_intelligence.live._blocking_menu", return_value="menu"):
            ev1 = gate_live.inspect(fr)
            self.assertTrue(ev1.active)
            self.assertEqual(ev1.reason, "gameplay menu hysteresis")
            ev2 = gate_live.inspect(fr)
            self.assertFalse(ev2.active)
            self.assertEqual(ev2.reason, "menu controls visible")

        gate_stateless = GameplaySurfaceGate(hysteresis_frames=0)
        with mock.patch("fishing_intelligence.live._blocking_menu", return_value="menu"):
            ev_s = gate_stateless.inspect(fr)
            self.assertFalse(ev_s.active)

        import numpy as np
        sess = _GraphicsCaptureStream.__new__(_GraphicsCaptureStream)
        sess._closed_by_user = False
        sess._paused = False
        sess._reconfiguring = False
        sess.skipped = 0
        sess.background_skipped = 0
        sess.frames_copied = 0
        sess._last_copy = 0.0
        sess._menu_idle = False
        sess._menu_idle_streak = 0
        sess._last_rows = 0
        sess.window_handle = 0x1111
        sess.client_pixels = False
        sess._wgc_valid_frames = 10
        sess._wgc_black_streak = 0
        sess._wgc_runtime_black_streak = 0
        sess._gate = GameplaySurfaceGate(hysteresis_frames=3)
        sess._gate._was_active = True
        sess.gameplay_blocked_at = None
        sess._stack_digest = None
        sess.latest_dock_tier = None
        sess.latest_dock_monotonic = None
        sess._backend = SimpleNamespace(
            foreground_only=True,
            is_foreground_or_owned=lambda _h: True,
            user32=None,
            dwmapi=None,
        )
        sess._condition = threading.Condition()
        sess._frames = deque(maxlen=4)
        sess._ready = threading.Event()
        sess._hdr_warned = True
        sess.hdr_status = SimpleNamespace(hdr_active=False, sdr_white_nits=203.0)
        sess._reset_fast_stamina_locked = lambda: None
        sess._sample_fast_stamina = lambda _f: None
        sess._capture_thread_priority_tid = threading.get_ident()

        black_buf = np.zeros((100, 100, 4), dtype=np.uint8)
        black_frame = SimpleNamespace(width=100, height=100, frame_buffer=black_buf)
        sess._on_frame_arrived(black_frame, None)
        sess._last_copy = 0.0
        sess._on_frame_arrived(black_frame, None)
        self.assertEqual(sess._wgc_runtime_black_streak, 2)
        self.assertIsNone(sess.gameplay_blocked_at)
        self.assertEqual(sess.skipped, 2)

    def test_ensure_overlays_topmost_reasserts_only_when_slipped_behind_game(self) -> None:
        if sys.platform != "win32":
            return
        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov._stopped = False
        ov._clock = lambda: 50.0
        ov._last_topmost_check_mono = -999.0
        ov._validated_target = SimpleNamespace(hwnd=0x9000)
        ov._status_visible = True
        ov._status_native_hwnd = 0xA001
        ov._orders_visible = True
        ov._orders_native_hwnd = 0xA002
        ov._checklist_visible = False
        ov._checklist_native_hwnd = None
        ov._visible = False
        ov._native_hwnd = None
        ov._farm_timer_visible = False
        ov._watermark_visible = False
        ov._uid_mask_visible = False

        calls: list[int] = []

        def _make_fake_u32(slipped: bool):
            def _get_long(hwnd, _idx):
                if slipped and int(hwnd.value) == 0xA001:
                    return 0
                return 0x00000008

            def _get_win(hwnd, _cmd):
                if slipped and int(hwnd.value) == 0xA002:
                    return 0x9000
                return 0

            def _set_pos(hwnd, _after, _x, _y, _cx, _cy, _flags):
                calls.append(int(hwnd.value))
                return 1

            return SimpleNamespace(
                GetWindowLongW=_get_long,
                GetWindow=_get_win,
                SetWindowPos=_set_pos,
            )

        with mock.patch("fishing_intelligence.overlay._private_win32_dll", return_value=_make_fake_u32(slipped=False)):
            self.assertEqual(ov._ensure_overlays_topmost(force=True), 0)
            self.assertEqual(calls, [])

        with mock.patch("fishing_intelligence.overlay._private_win32_dll", return_value=_make_fake_u32(slipped=True)):
            self.assertEqual(ov._ensure_overlays_topmost(force=True), 2)
            self.assertEqual(calls, [0xA001, 0xA002])


if __name__ == "__main__":
    unittest.main()
