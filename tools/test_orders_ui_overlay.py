# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive unit tests for v1.0.3 Orders Overlay and ManagerWindow Orders tab."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from fishing_intelligence import overlay as ov
from fishing_intelligence.activity import ActivityEvent, ActivityLedger
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.i18n import (
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    t as i18n_t,
    validate_all_locale_packs,
)
from fishing_intelligence.orders import (
    ORDERS_FILE_NAME,
    OrderManager,
    OrderStatus,
)
from fishing_intelligence.orders_overlay_render import (
    CONFIRM_TIMEOUT_SECONDS,
    OrdersOverlayController,
    build_orders_overlay_view_state,
    format_orders_footer_text,
    plan_orders_overlay_rect,
    render_orders_overlay_image,
    resolve_overlay_buttons,
    screen_pos_to_orders_rel,
)
from fishing_intelligence.orders_ui import build_orders_history_rows
from fishing_intelligence.overlay_settings import (
    OverlaySettings,
    StatusBarSettingsStore,
    StatusSettings,
    normalize_orders_overlay_rel_coord,
    reset_orders_overlay_position,
)
from fishing_intelligence.ui_theme import resolve_theme


class _FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, seconds: int = 10) -> datetime:
        self.current = self.current + timedelta(seconds=seconds)
        return self.current


class _FakeWinFunc:
    def __init__(self, fn) -> None:
        self._fn = fn
        self.argtypes = None
        self.restype = None

    def __call__(self, *args, **kwargs):
        return self._fn(*args, **kwargs)


class _FakeUser32:
    def __init__(self, *, alt_down: bool = False) -> None:
        self.alt_down = alt_down
        self.lbutton_down = False
        self.cursor_pos: tuple[int, int] | None = None
        self.tme_calls: int = 0
        self.set_capture_calls: int = 0
        self.release_capture_calls: int = 0
        self.affinity_calls: list[tuple[int, int]] = []
        self.exstyle: int = ov._EX_LAYERED | ov._EX_TOOLWINDOW | ov._EX_NOACTIVATE | ov._EX_TOPMOST
        self.GetAsyncKeyState = _FakeWinFunc(self._get_key)
        self.GetKeyState = _FakeWinFunc(self._get_key)
        self.GetWindowLongW = _FakeWinFunc(lambda _h, _i: self.exstyle)
        self.SetWindowLongPtrW = _FakeWinFunc(lambda _h, _i, _v: 54321)
        self.SetWindowLongW = _FakeWinFunc(self._set_window_long)
        self.CallWindowProcW = _FakeWinFunc(lambda _p, _h, _m, _w, _l: 0)
        self.ScreenToClient = _FakeWinFunc(self._screen_to_client)
        self.ClientToScreen = _FakeWinFunc(self._client_to_screen)
        self.TrackMouseEvent = _FakeWinFunc(self._track_mouse)
        self.SetCapture = _FakeWinFunc(self._set_capture)
        self.ReleaseCapture = _FakeWinFunc(self._release_capture)
        self.GetCursorPos = _FakeWinFunc(self._get_cursor_pos)
        self.IsWindow = _FakeWinFunc(lambda _h: 1)
        self.SetWindowDisplayAffinity = _FakeWinFunc(self._set_affinity)
        self.win_origin: tuple[int, int] = (0, 0)

    def _get_key(self, vk: int) -> int:
        if int(vk) == ov._VK_MENU and self.alt_down:
            return -32768
        if int(vk) == ov._VK_LBUTTON and self.lbutton_down:
            return -32768
        return 0

    def _set_window_long(self, _h, idx, val) -> int:
        if int(idx) == ov._GWL_EXSTYLE:
            prev = self.exstyle
            self.exstyle = int(val)
            return prev
        return 54321

    def _screen_to_client(self, _h, pt_ref) -> int:
        pt = pt_ref._obj
        pt.x = int(pt.x) - int(self.win_origin[0])
        pt.y = int(pt.y) - int(self.win_origin[1])
        return 1

    def _client_to_screen(self, _h, pt_ref) -> int:
        pt = pt_ref._obj
        pt.x = int(pt.x) + int(self.win_origin[0])
        pt.y = int(pt.y) + int(self.win_origin[1])
        return 1

    def _get_cursor_pos(self, pt_ref) -> int:
        if self.cursor_pos is None:
            return 0
        pt = pt_ref._obj
        pt.x, pt.y = int(self.cursor_pos[0]), int(self.cursor_pos[1])
        return 1

    def _set_capture(self, _h) -> int:
        self.set_capture_calls += 1
        return 1

    def _release_capture(self) -> int:
        self.release_capture_calls += 1
        return 1

    def _track_mouse(self, _ptr) -> int:
        self.tme_calls += 1
        return 1

    def _set_affinity(self, hwnd, val) -> int:
        self.affinity_calls.append((int(hwnd.value if hasattr(hwnd, "value") else hwnd), int(val.value if hasattr(val, "value") else val)))
        return 1


class _FakeRoot:
    def __init__(self) -> None:
        self.next_id = 1
        self.timers: dict[int, tuple[int, object]] = {}
        self.cancelled: list[int] = []

    def after(self, ms: int, cb):
        tid = self.next_id
        self.next_id += 1
        self.timers[tid] = (int(ms), cb)
        return tid

    def after_cancel(self, tid) -> None:
        self.cancelled.append(tid)
        self.timers.pop(tid, None)

    def fire(self, tid: int) -> None:
        entry = self.timers.pop(tid, None)
        if entry is not None:
            entry[1]()


class _FakeToplevel:
    def __init__(self) -> None:
        self.visible = False
        self.geometries: list[str] = []

    def geometry(self, spec: str) -> None:
        self.geometries.append(spec)

    def deiconify(self) -> None:
        self.visible = True

    def withdraw(self) -> None:
        self.visible = False


class _FakeCanvas:
    def __init__(self) -> None:
        self.configured = {}

    def configure(self, **kwargs) -> None:
        self.configured.update(kwargs)


def _pack_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _fauna_event(
    frame_id: str,
    *,
    event_type: str = "catch",
    category: str = "fish",
    canonical_id: str = "fish:carp",
    name: str = "Carp",
    quantity: int | None = 1,
    occurred_at: datetime | None = None,
) -> ActivityEvent:
    return ActivityEvent(
        event_type=event_type,
        category=category,
        canonical_id=canonical_id,
        name=name,
        occurred_at=occurred_at or datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc),
        frame_id=frame_id,
        confidence=0.96,
        ownership=PanelOwnership.LOCAL_PLAYER,
        ownership_evidence="local_banner",
        source="Banner",
        quantity=quantity,
        banner_id=f"banner:{frame_id}",
    )


def _make_stub_overlay(
    tmp_dir: Path,
    *,
    status_cfg: StatusSettings | None = None,
    clock_dt: _FakeClock | None = None,
    mono_ref: list[float] | None = None,
):
    mono = mono_ref if mono_ref is not None else [100.0]
    dt_clock = clock_dt or _FakeClock()
    root = _FakeRoot()
    store = StatusBarSettingsStore(tmp_dir / "status-bar-settings.json")
    cfg = status_cfg or StatusSettings()
    store.save(cfg)
    mgr = OrderManager(path=tmp_dir / ORDERS_FILE_NAME, clock=dt_clock)

    overlay = ov.DesktopOverlay.__new__(ov.DesktopOverlay)
    overlay.root = root
    overlay._stopped = False
    overlay._clock = lambda: mono[0]
    overlay._now_monotonic = lambda: mono[0]
    overlay.status_settings = cfg
    overlay.settings = OverlaySettings(streamer_mode=cfg.streamer_mode)
    overlay._status_settings_store = store
    overlay._settings_store = None
    overlay._last_settings_stamp = {}
    overlay._order_manager = mgr
    overlay._orders_controller = OrdersOverlayController()
    overlay._orders_root = _FakeToplevel()
    overlay._orders_canvas = _FakeCanvas()
    overlay._orders_layered_surface = None
    overlay._orders_layered_image = None
    overlay._orders_layered_key = None
    overlay._orders_native_hwnd = None
    overlay._orders_native_rect = None
    overlay._orders_visible = False
    overlay._orders_per_pixel_active = False
    overlay._orders_header_rect = (0, 0, 260, 32)
    overlay._orders_button_rects = {}
    overlay._orders_last_tick_sec = None
    overlay._orders_committed_state = None
    overlay._orders_confirm_after_id = None
    overlay._orders_leave_after_id = None
    overlay._pending_orders_events = []
    overlay._last_orders_file_stamp = None
    overlay._gameplay_active = True
    overlay._focus_cutoff = None
    overlay._discard = False
    overlay._last_state = None
    overlay._status_fade_anim = None
    overlay.status_root = _FakeToplevel()
    overlay._watermark_visible = False
    overlay.target_validator = None
    overlay._validated_target = None
    overlay._card_scale = 1.0
    overlay._asset_root = None
    overlay._farm_timer_controller = ov.FarmTimerController()
    overlay._farm_timer_visible = False
    overlay.gameta_refresh = None
    overlay._ledger = ActivityLedger(dt_clock())
    overlay._status_idle_last_activity_at = None
    overlay._status_idle_collapsed = False
    overlay._status_visible = True
    overlay._visible = False
    overlay._uid_mask_visible = False
    layout = ov.OverlayLayout.fit_window(
        ov.Rect(0, 0, 1920, 1080),
        ov.Rect(0, 0, 1920, 1040),
        1.0,
        overlay.settings,
        cfg,
    )
    overlay._last_view = (layout, None)
    overlay._record_orders_file_stamp()
    return overlay, mgr, store, root, mono


class TestOrdersOverlaySettings(unittest.TestCase):
    def test_defaults_clamping_reset_and_legacy_migration(self) -> None:
        self.assertIsNone(normalize_orders_overlay_rel_coord(None))
        self.assertIsNone(normalize_orders_overlay_rel_coord(""))
        self.assertIsNone(normalize_orders_overlay_rel_coord(True))
        self.assertIsNone(normalize_orders_overlay_rel_coord(float("nan")))
        self.assertEqual(normalize_orders_overlay_rel_coord(-0.5), 0.0)
        self.assertEqual(normalize_orders_overlay_rel_coord(2.5), 1.0)
        self.assertAlmostEqual(normalize_orders_overlay_rel_coord("0.42"), 0.42)

        default = StatusSettings()
        self.assertTrue(default.show_orders_overlay)
        self.assertIsNone(default.orders_overlay_rel_x)
        self.assertIsNone(default.orders_overlay_rel_y)

        # Legacy v0/v1 JSON without new Orders Overlay fields loads backwards-compatibly
        legacy = StatusSettings.from_mapping({"version": 1, "x": 100, "y": 200, "opacity": 0.8})
        self.assertTrue(legacy.show_orders_overlay)
        self.assertIsNone(legacy.orders_overlay_rel_x)
        self.assertIsNone(legacy.orders_overlay_rel_y)

        # Clamping & round-trip persistence via StatusBarSettingsStore
        with tempfile.TemporaryDirectory() as tmp:
            store = StatusBarSettingsStore(Path(tmp) / "status-bar-settings.json")
            saved = store.save(
                StatusSettings(
                    show_orders_overlay=False,
                    orders_overlay_rel_x=-0.25,
                    orders_overlay_rel_y=1.75,
                )
            )
            self.assertFalse(saved.show_orders_overlay)
            self.assertEqual(saved.orders_overlay_rel_x, 0.0)
            self.assertEqual(saved.orders_overlay_rel_y, 1.0)

            reloaded = store.load()
            self.assertFalse(reloaded.show_orders_overlay)
            self.assertEqual(reloaded.orders_overlay_rel_x, 0.0)
            self.assertEqual(reloaded.orders_overlay_rel_y, 1.0)

            reset = reset_orders_overlay_position(reloaded)
            self.assertIsNone(reset.orders_overlay_rel_x)
            self.assertIsNone(reset.orders_overlay_rel_y)
            self.assertFalse(reset.show_orders_overlay)


class TestOrdersOverlayLayoutAndRendering(unittest.TestCase):
    def test_default_placement_right_side_below_menu_and_above_activity_overlay(self) -> None:
        for w, h in ((1280, 720), (1920, 1080), (2560, 1440), (2560, 1600), (3840, 2160)):
            scale = ov.compute_game_scale(w, h)
            top_menu_min = round(h * 0.13)
            activity_top = round(h * 0.47)
            activity_right = w - max(4, round(4.0 * scale))
            min_w, min_h = round(230 * scale), round(78 * scale)
            exp_w, exp_h = round(290 * scale), round(175 * scale)

            x1, y1, rw1, rh1 = plan_orders_overlay_rect(
                client_origin=(0, 0),
                client_width=w,
                client_height=h,
                card_width=min_w,
                card_height=min_h,
                scale=scale,
                activity_area_top=activity_top,
                activity_area_right=activity_right,
            )
            self.assertEqual((rw1, rh1), (min_w, min_h))
            # Anchored on RIGHT side, aligned with Activity Overlay right margin
            self.assertGreater(x1, w // 2, f"Expected right-side placement at {w}x{h}")
            self.assertEqual(x1 + rw1, activity_right, f"Right edge not aligned at {w}x{h}")
            self.assertGreaterEqual(y1, top_menu_min, f"Overlaps top-right menu at {w}x{h}")
            self.assertLess(y1 + rh1, activity_top, f"Overlaps Activity Overlay at {w}x{h}")

            # Expanded 3-category + Alt+Hover card keeps TOP-RIGHT corner fixed and stays strictly clear
            x2, y2, rw2, rh2 = plan_orders_overlay_rect(
                client_origin=(0, 0),
                client_width=w,
                client_height=h,
                card_width=exp_w,
                card_height=exp_h,
                scale=scale,
                activity_area_top=activity_top,
                activity_area_right=activity_right,
            )
            self.assertEqual((rw2, rh2), (exp_w, exp_h))
            self.assertEqual(x2 + rw2, x1 + rw1, f"Top-right X shifted on expand at {w}x{h}")
            self.assertEqual(y2, y1, f"Top-right Y shifted on expand at {w}x{h}")
            self.assertGreaterEqual(y2, top_menu_min, f"Expanded card overlaps top-right menu at {w}x{h}")
            self.assertLess(y2 + rh2, activity_top, f"Expanded card overlaps Activity Overlay at {w}x{h}")

    def test_alt_hover_zero_flicker_debounce_and_single_render_on_repeated_moves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "platform", "linux"):
            overlay, mgr, _store, _root, mono = _make_stub_overlay(Path(tmp))
            mgr.create_order(
                customer_name="Alice",
                targets={"fish": 10, "shore_creature": 5, "bug": 5},
                start_immediately=True,
            )
            overlay._sync_orders_overlay(now=mono[0])
            self.assertTrue(overlay._orders_visible)
            self.assertIsNotNone(overlay._orders_native_rect)
            min_rect = overlay._orders_native_rect

            # Count real render_orders_overlay_image calls across hover lifecycle
            render_calls = 0
            orig_render = ov.render_orders_overlay_image

            def _counting_render(*args, **kwargs):
                nonlocal render_calls
                render_calls += 1
                return orig_render(*args, **kwargs)

            with mock.patch.object(ov, "render_orders_overlay_image", side_effect=_counting_render):
                # 1) Enter Alt+Hover on header -> exactly 1 render
                res = overlay._handle_orders_event("move", 40, 12, min_rect[0] + 40, min_rect[1] + 12, alt_down=True, now=mono[0])
                self.assertEqual(res, "hover")
                self.assertTrue(overlay._orders_controller.alt_hover)
                self.assertEqual(render_calls, 1)
                exp_rect = overlay._orders_native_rect
                self.assertGreater(exp_rect[3], min_rect[3])
                # Top-right corner stays fixed across minimal -> expanded
                self.assertEqual(exp_rect[0] + exp_rect[2], min_rect[0] + min_rect[2])
                self.assertEqual(exp_rect[1], min_rect[1])

                # 2) Move down from minimal header into expanded button row -> stays hovered, 1 hover-button render
                pause_rect = overlay._orders_button_rects["pause"]
                bx = (pause_rect[0] + pause_rect[2]) // 2
                by = (pause_rect[1] + pause_rect[3]) // 2
                self.assertTrue(overlay._orders_hit_test(bx, by))
                res_btn = overlay._handle_orders_event("move", bx, by, exp_rect[0] + bx, exp_rect[1] + by, alt_down=True, now=mono[0])
                self.assertEqual(res_btn, "hover")
                self.assertEqual(overlay._orders_controller.hovered_button, "pause")
                self.assertEqual(render_calls, 2)

                # 3) Rapid repeated WM_MOUSEMOVE on the SAME button -> ZERO extra renders!
                for dx in range(1, 15):
                    r_rep = overlay._handle_orders_event(
                        "move", bx + (dx % 2), by, exp_rect[0] + bx, exp_rect[1] + by, alt_down=True, now=mono[0],
                    )
                    self.assertIsNone(r_rep)
                self.assertEqual(render_calls, 2)

                # 4) Spurious WM_MOUSELEAVE while cursor is still inside expanded rect -> absorbed, zero collapse
                with mock.patch.object(overlay, "_orders_pointer_in_expanded_rect", return_value=True):
                    r_spur = overlay._handle_orders_event("leave", 0, 0, 0, 0, alt_down=True, now=mono[0])
                    self.assertIsNone(r_spur)
                    self.assertTrue(overlay._orders_controller.alt_hover)
                    self.assertEqual(render_calls, 2)

                # 5) Genuine leave starts 200ms debounce; re-entering at +100ms cancels collapse!
                with mock.patch.object(overlay, "_orders_pointer_in_expanded_rect", return_value=False):
                    r_pend = overlay._handle_orders_event("leave", 0, 0, 0, 0, alt_down=True, now=mono[0])
                    self.assertEqual(r_pend, "leave_pending")
                    self.assertTrue(overlay._orders_controller.alt_hover)
                    self.assertEqual(render_calls, 2)

                mono[0] += 0.10
                self.assertFalse(overlay._orders_controller.poll_hover_leave(mono[0], pointer_inside=True, alt_down=True))
                self.assertTrue(overlay._orders_controller.alt_hover)
                self.assertIsNone(overlay._orders_controller.leave_pending_until)

                # 6) Leave again and stay outside for >200ms -> collapses cleanly once
                with mock.patch.object(overlay, "_orders_pointer_in_expanded_rect", return_value=False):
                    overlay._handle_orders_event("leave", 0, 0, 0, 0, alt_down=True, now=mono[0])
                    mono[0] += 0.25
                    self.assertTrue(overlay._orders_controller.poll_hover_leave(mono[0], pointer_inside=False, alt_down=True))
                self.assertFalse(overlay._orders_controller.alt_hover)

    def test_orders_overlay_auto_hides_during_dialog_cutscene_menu_and_preserves_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sys, "platform", "linux"):
            overlay, mgr, _store, _root, mono = _make_stub_overlay(Path(tmp))
            order = mgr.create_order(customer_name="Bob", targets={"fish": 50}, start_immediately=True)
            overlay._sync_orders_overlay(now=mono[0])
            self.assertTrue(overlay._orders_visible)

            # Hover open so we verify dialog suppression also cancels hover & debounce cleanly
            overlay._handle_orders_event("move", 20, 10, 1700, 200, alt_down=True, now=mono[0])
            self.assertTrue(overlay._orders_controller.alt_hover)

            # Simulate NPC dialog / cutscene / menu hiding Status Bar
            overlay._gameplay_active = False
            overlay._status_visible = False
            overlay._last_state = "non_gameplay_surface"
            overlay._sync_orders_overlay(now=mono[0])
            self.assertFalse(overlay._orders_visible)
            self.assertFalse(overlay._orders_controller.alt_hover)
            self.assertIsNone(overlay._orders_controller.leave_pending_until)
            # Active order MUST remain untouched (never cancelled or reset)
            self.assertIsNotNone(mgr.active_order)
            self.assertEqual(mgr.active_order.order_id, order.order_id)
            self.assertEqual(mgr.active_order.status, OrderStatus.ACTIVE)

            # Even if _gameplay_active is True, Status Bar fade-out hide_on_complete keeps Orders hidden
            overlay._gameplay_active = True
            overlay._status_visible = True
            overlay._last_state = None
            overlay._status_fade_anim = {"hide_on_complete": True}
            overlay._sync_orders_overlay(now=mono[0])
            self.assertFalse(overlay._orders_visible)

            # Gameplay resumes -> Orders Overlay reappears cleanly on the right side
            overlay._status_fade_anim = None
            overlay._sync_orders_overlay(now=mono[0])
            self.assertTrue(overlay._orders_visible)
            self.assertGreater(overlay._orders_native_rect[0], 1920 // 2)

    def test_negative_coordinate_multimonitor_and_alt_drag_roundtrip(self) -> None:
        # Secondary monitor placed left of primary at x=-1920, y=-120
        origin = (-1920, -120)
        work = (-1920, -120, 1920, 1040)
        x, y, rw, rh = plan_orders_overlay_rect(
            client_origin=origin,
            client_width=1920,
            client_height=1080,
            card_width=280,
            card_height=150,
            scale=1.18,
            work_rect=work,
        )
        self.assertGreaterEqual(x, -1920)
        self.assertLessEqual(x + rw, 0)
        self.assertGreaterEqual(y, -120)
        self.assertLessEqual(y + rh, 920)

        # Out-of-bounds drag clamps inside the negative-coordinate monitor
        rel_x, rel_y = screen_pos_to_orders_rel(
            -2500,
            -900,
            client_origin=origin,
            client_width=1920,
            client_height=1080,
            card_width=280,
            card_height=150,
            scale=1.18,
            work_rect=work,
        )
        self.assertEqual((rel_x, rel_y), (0.0, 0.0))

        # Interior drag round-trips accurately
        rx2, ry2 = screen_pos_to_orders_rel(
            -1200,
            240,
            client_origin=origin,
            client_width=1920,
            client_height=1080,
            card_width=280,
            card_height=150,
            scale=1.18,
            work_rect=work,
        )
        px, py, _, _ = plan_orders_overlay_rect(
            client_origin=origin,
            client_width=1920,
            client_height=1080,
            card_width=280,
            card_height=150,
            scale=1.18,
            rel_x=rx2,
            rel_y=ry2,
            work_rect=work,
        )
        self.assertAlmostEqual(px, -1200, delta=2)
        self.assertAlmostEqual(py, 240, delta=2)

    def test_minimal_vs_hover_rendering_and_streamer_masking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = OrderManager(data_dir=tmp)
            mgr.create_order(
                {"fish": 100, "shore_creature": 50, "bug": 20},
                customer_name="Alice",
                customer_uid="100000001",
                start_immediately=True,
            )
            mgr.create_order({"fish": 50}, customer_name="Bob")

            # Normal view
            st_normal = build_orders_overlay_view_state(mgr, streamer_mode=False)
            self.assertEqual(st_normal.customer_name, "Alice")
            res_min = render_orders_overlay_image(st_normal, resolve_theme("dark"), alt_hover=False, locale="en")
            self.assertEqual(res_min.buttons, ())
            self.assertEqual(res_min.button_rects, {})

            res_hov = render_orders_overlay_image(
                st_normal, resolve_theme("dark"), alt_hover=True, hovered_button="pause", locale="en"
            )
            self.assertEqual([b[0] for b in res_hov.buttons], ["pause", "reset", "cancel"])
            self.assertGreater(res_hov.height, res_min.height)
            self.assertEqual(set(res_hov.button_rects), {"pause", "reset", "cancel"})

            # Streamer Mode masks customer name cleanly
            st_safe = build_orders_overlay_view_state(mgr, streamer_mode=True)
            self.assertEqual(st_safe.customer_name, "A•••")
            self.assertNotIn("Alice", str(st_safe))
            self.assertNotIn("100000001", str(st_safe))

            # Streamer Mode applies WDA_EXCLUDEFROMCAPTURE to Orders Overlay HWND
            u32 = _FakeUser32()
            with mock.patch.object(sys, "platform", "win32"):
                self.assertTrue(ov._apply_display_affinity(777001, True, u32))
            self.assertEqual(u32.affinity_calls[-1], (777001, ov._WDA_EXCLUDEFROMCAPTURE))


class TestOrdersOverlayAltHoverConfirmAndWndProc(unittest.TestCase):
    def test_state_machine_alt_hover_and_3s_confirm_reset_cancel(self) -> None:
        ctrl = OrdersOverlayController(confirm_timeout_s=3.0)
        btn_rects = {
            "pause": (10, 120, 80, 144),
            "reset": (90, 120, 160, 144),
            "cancel": (170, 120, 240, 144),
        }
        # Without Alt -> hover stays False, clicks ignored
        self.assertFalse(ctrl.on_alt_hover_move(100, 130, button_rects=btn_rects, alt_down=False, now=10.0))
        self.assertEqual(ctrl.on_mouse_up(100, 130, button_rects=btn_rects, alt_down=False, now=10.0), ("ignored", None))

        # Alt+Hover reveals buttons & tracks hovered button
        self.assertTrue(ctrl.on_alt_hover_move(100, 130, button_rects=btn_rects, alt_down=True, now=10.0))
        self.assertTrue(ctrl.alt_hover)
        self.assertEqual(ctrl.hovered_button, "reset")

        # 1st Alt+Click on Reset -> arms 3s confirm (does NOT execute!)
        self.assertEqual(ctrl.on_mouse_up(100, 130, button_rects=btn_rects, alt_down=True, now=10.0), ("armed", "reset"))
        self.assertEqual(ctrl.active_confirm_action(12.5), "reset")
        btns_armed = dict(resolve_overlay_buttons("active", queued_count=1, confirm_action="reset", locale="en"))
        self.assertEqual(btns_armed["reset"], i18n_t("orders.btn_confirm_reset", "en"))

        # Expiry after 3.0s -> auto-reverts confirm, next click re-arms instead of executing
        self.assertIsNone(ctrl.active_confirm_action(13.05))
        self.assertEqual(ctrl.on_mouse_up(100, 130, button_rects=btn_rects, alt_down=True, now=13.1), ("armed", "reset"))
        # 2nd Alt+Click within 3.0s -> executes Reset!
        self.assertEqual(ctrl.on_mouse_up(100, 130, button_rects=btn_rects, alt_down=True, now=14.5), ("execute", "reset"))
        self.assertIsNone(ctrl.confirm_action)

        # Same 3s inline confirm for Cancel
        self.assertEqual(ctrl.on_mouse_up(190, 130, button_rects=btn_rects, alt_down=True, now=20.0), ("armed", "cancel"))
        self.assertEqual(ctrl.on_mouse_up(190, 130, button_rects=btn_rects, alt_down=True, now=21.2), ("execute", "cancel"))

        # Immediate non-destructive actions (Pause) execute on single Alt+Click
        self.assertEqual(ctrl.on_mouse_up(30, 130, button_rects=btn_rects, alt_down=True, now=25.0), ("execute", "pause"))

    def test_win32_orders_wndproc_alt_gating_and_track_mouse_event(self) -> None:
        hwnd = 888123
        u32 = _FakeUser32(alt_down=False)
        events: list[tuple[str, int, int, int, int]] = []
        cb_refs: list[object] = []

        def _fake_cast(fn, _t):
            cb_refs.append(fn)
            return SimpleNamespace(value=len(cb_refs))

        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(ov.ctypes, "cast", side_effect=_fake_cast),
        ):
            ok = ov._install_orders_wndproc(
                hwnd,
                u32,
                hit_test_client=lambda cx, cy: 0 <= cx < 260 and 0 <= cy < 150,
                on_event=lambda k, cx, cy, sx, sy: events.append((k, cx, cy, sx, sy)),
            )
            self.assertTrue(ok)
            try:
                wndproc = cb_refs[0]
                # Never steals focus
                self.assertEqual(wndproc(hwnd, ov._WM_MOUSEACTIVATE, 0, 0), ov._MA_NOACTIVATE)
                self.assertEqual(wndproc(hwnd, ov._WM_ERASEBKGND, 0, 0), 1)

                # Without Alt: completely transparent to game clicks & hovers
                self.assertEqual(wndproc(hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(20, 20)), ov._HTTRANSPARENT)
                self.assertEqual(wndproc(hwnd, ov._WM_LBUTTONDOWN, 0, _pack_lparam(20, 20)), 0)
                self.assertEqual(u32.tme_calls, 0)

                # With Alt held: HTCLIENT + TrackMouseEvent(TME_LEAVE) once + move/down/up/leave
                u32.alt_down = True
                self.assertEqual(wndproc(hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(20, 20)), ov._HTCLIENT)
                self.assertEqual(wndproc(hwnd, ov._WM_MOUSEMOVE, 0, _pack_lparam(20, 20)), 0)
                self.assertEqual(wndproc(hwnd, ov._WM_MOUSEMOVE, 0, _pack_lparam(25, 25)), 0)
                self.assertEqual(u32.tme_calls, 1)  # Armed once per hover session
                self.assertEqual(wndproc(hwnd, ov._WM_LBUTTONDOWN, 0, _pack_lparam(25, 25)), 0)
                self.assertEqual(u32.set_capture_calls, 1)
                self.assertEqual(wndproc(hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(25, 25)), 0)
                self.assertEqual(u32.release_capture_calls, 1)
                self.assertEqual(wndproc(hwnd, ov._WM_MOUSELEAVE, 0, 0), 0)
                self.assertEqual([e[0] for e in events], ["move", "move", "down", "up", "leave"])
            finally:
                ov._remove_noactivate_wndproc(hwnd, u32)

    def test_orders_wndproc_replaces_generic_noactivate_subclass_zero_flicker_and_alt_drag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            overlay, mgr, store, _root, mono = _make_stub_overlay(Path(tmp))
            mgr.create_order(
                customer_name="Linh",
                targets={"fish": 20, "shore_creature": 10},
                start_immediately=True,
            )
            mgr.create_order(customer_name="Minh", targets={"fish": 15})
            mgr.create_order(customer_name="Nam", targets={"bug": 10})

            hwnd = 888456
            u32 = _FakeUser32(alt_down=False)
            cb_refs: list[object] = []

            def _fake_cast(fn, _t):
                cb_refs.append(fn)
                return SimpleNamespace(value=len(cb_refs))

            class _FakeSurface:
                def __init__(self) -> None:
                    self.ready = False
                    self.size = (0, 0)
                    self.commits: list[tuple[int, int, int, int]] = []
                    self.transforms: list[tuple[int, int]] = []

                def commit(self, _h, img, x, y, *, alpha=1.0, content_key=None):
                    self.ready = True
                    self.size = img.size
                    self.commits.append((x, y, img.width, img.height))
                    u32.win_origin = (x, y)
                    return True

                def update_transform(self, _h, x, y, *, alpha=1.0):
                    self.transforms.append((x, y))
                    u32.win_origin = (x, y)
                    return True

            surface = _FakeSurface()
            overlay._orders_layered_surface = surface
            overlay._orders_native_hwnd = hwnd
            overlay._orders_per_pixel_active = True
            overlay._orders_alt_clickthrough_state = True
            overlay._orders_hover_anchor = None

            with (
                mock.patch.object(sys, "platform", "win32"),
                mock.patch.object(ov.ctypes, "cast", side_effect=_fake_cast),
                mock.patch.object(ov, "_private_win32_dll", return_value=u32),
            ):
                # Regression: even if generic _install_noactivate_wndproc ran first
                # (the exact live Windows root cause!), _install_orders_wndproc MUST
                # replace it with the real Orders WndProc instead of returning early!
                self.assertTrue(ov._install_noactivate_wndproc(hwnd, u32))
                self.assertTrue(
                    ov._install_orders_wndproc(
                        hwnd,
                        u32,
                        hit_test_client=overlay._orders_hit_test,
                        on_event=overlay._enqueue_orders_event,
                        is_dragging=lambda: overlay._orders_drag_active,
                    )
                )
                self.assertEqual(len(cb_refs), 2)
                self.assertIn(hwnd, ov._ORDERS_SUBCLASSES)
                wndproc = cb_refs[1]

                try:
                    # Show initial minimal card on Win32 via _sync_orders_overlay
                    overlay._orders_visible = True
                    overlay._sync_orders_overlay(now=mono[0])
                    min_rect = overlay._orders_native_rect
                    self.assertIsNotNone(min_rect)
                    self.assertEqual(len(surface.commits), 1)
                    u32.win_origin = (min_rect[0], min_rect[1])

                    # 1) Alt+Hover interleaved with WM_NCHITTEST, UpdateLayeredWindow expand,
                    #    spurious WM_MOUSELEAVE, and repeated _sync_orders_overlay ticks -> ZERO flicker!
                    u32.alt_down = True
                    overlay._sync_orders_alt_state(u32)
                    self.assertFalse(u32.exstyle & ov._EX_TRANSPARENT)

                    hover_sx = min_rect[0] + 30
                    hover_sy = min_rect[1] + 14
                    u32.cursor_pos = (hover_sx, hover_sy)
                    self.assertEqual(wndproc(hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(hover_sx, hover_sy)), ov._HTCLIENT)
                    self.assertEqual(wndproc(hwnd, ov._WM_MOUSEMOVE, 0, _pack_lparam(30, 14)), 0)
                    overlay._process_orders_events()
                    self.assertTrue(overlay._orders_controller.alt_hover)
                    exp_rect = overlay._orders_native_rect
                    self.assertGreater(exp_rect[3], min_rect[3])
                    # Top-right stays rock-solid on expand so cursor stays strictly inside!
                    self.assertEqual(exp_rect[0] + exp_rect[2], min_rect[0] + min_rect[2])
                    self.assertEqual(exp_rect[1], min_rect[1])
                    commits_after_expand = len(surface.commits)

                    hover_states: list[bool] = []
                    for tick in range(10):
                        mono[0] += 0.03
                        # Simulate Windows firing spurious WM_MOUSELEAVE after UpdateLayeredWindow resize
                        wndproc(hwnd, ov._WM_MOUSELEAVE, 0, 0)
                        ht = wndproc(hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(hover_sx, hover_sy))
                        self.assertEqual(ht, ov._HTCLIENT)
                        cx = hover_sx - exp_rect[0]
                        cy = hover_sy - exp_rect[1]
                        wndproc(hwnd, ov._WM_MOUSEMOVE, 0, _pack_lparam(cx, cy))
                        overlay._process_orders_events()
                        overlay._sync_orders_overlay(now=mono[0])
                        hover_states.append(bool(overlay._orders_controller.alt_hover))
                    self.assertTrue(all(hover_states), f"Hover oscillated during Win32 ticks: {hover_states}")
                    self.assertEqual(len(surface.commits), commits_after_expand)

                    # 2) Full Alt+Drag starting on card BODY (outside buttons & below header!)
                    #    with interleaved _sync_orders_overlay ticks -> smooth movement, ZERO snap-back!
                    body_cx = 35
                    body_cy = overlay._orders_header_rect[3] + 15
                    start_sx = exp_rect[0] + body_cx
                    start_sy = exp_rect[1] + body_cy
                    u32.lbutton_down = True
                    u32.cursor_pos = (start_sx, start_sy)
                    wndproc(hwnd, ov._WM_LBUTTONDOWN, 0, _pack_lparam(body_cx, body_cy))
                    self.assertEqual(u32.set_capture_calls, 1)
                    overlay._process_orders_events()
                    self.assertTrue(overlay._orders_drag_active)

                    prev_x, prev_y = exp_rect[0], exp_rect[1]
                    for step in range(1, 6):
                        mono[0] += 0.02
                        cur_sx = start_sx - step * 40
                        cur_sy = start_sy + step * 30
                        u32.cursor_pos = (cur_sx, cur_sy)
                        # WM_NCHITTEST stays HTCLIENT even if cursor outruns window
                        self.assertEqual(wndproc(hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(cur_sx, cur_sy)), ov._HTCLIENT)
                        wndproc(hwnd, ov._WM_MOUSEMOVE, 0, _pack_lparam(body_cx, body_cy))
                        overlay._process_orders_events()
                        # Interleaved _sync_orders_overlay MUST NOT snap position back to old anchor!
                        overlay._sync_orders_overlay(now=mono[0])
                        cur_rect = overlay._orders_native_rect
                        self.assertLess(cur_rect[0], prev_x)
                        self.assertGreater(cur_rect[1], prev_y)
                        prev_x, prev_y = cur_rect[0], cur_rect[1]

                    # Release mouse button -> ReleaseCapture + persist rel_x/rel_y atomically
                    dropped_x, dropped_y = overlay._orders_native_rect[0], overlay._orders_native_rect[1]
                    u32.lbutton_down = False
                    wndproc(hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(body_cx, body_cy))
                    self.assertEqual(u32.release_capture_calls, 1)
                    overlay._process_orders_events()
                    self.assertFalse(overlay._orders_drag_active)
                    persisted = store.load()
                    self.assertIsNotNone(persisted.orders_overlay_rel_x)
                    self.assertIsNotNone(persisted.orders_overlay_rel_y)
                    self.assertAlmostEqual(overlay._orders_native_rect[0], dropped_x, delta=2)
                    self.assertAlmostEqual(overlay._orders_native_rect[1], dropped_y, delta=2)
                    # Active order was NEVER paused/reset/cancelled by dragging!
                    self.assertEqual(mgr.active_order.status, OrderStatus.ACTIVE)

                    # 3) Drag >= 4px starting directly ON the Pause button promotes to drag
                    #    and NEVER misfires the Pause button!
                    pause_rect = overlay._orders_button_rects["pause"]
                    pb_cx = (pause_rect[0] + pause_rect[2]) // 2
                    pb_cy = (pause_rect[1] + pause_rect[3]) // 2
                    pb_sx = overlay._orders_native_rect[0] + pb_cx
                    pb_sy = overlay._orders_native_rect[1] + pb_cy
                    u32.lbutton_down = True
                    u32.cursor_pos = (pb_sx, pb_sy)
                    wndproc(hwnd, ov._WM_LBUTTONDOWN, 0, _pack_lparam(pb_cx, pb_cy))
                    overlay._process_orders_events()
                    self.assertFalse(overlay._orders_drag_active)  # Not yet moved >= 4px
                    u32.cursor_pos = (pb_sx - 24, pb_sy + 18)
                    wndproc(hwnd, ov._WM_MOUSEMOVE, 0, _pack_lparam(pb_cx - 24, pb_cy + 18))
                    overlay._process_orders_events()
                    self.assertTrue(overlay._orders_drag_active)  # Promoted to drag!
                    u32.lbutton_down = False
                    wndproc(hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(pb_cx - 24, pb_cy + 18))
                    overlay._process_orders_events()
                    self.assertFalse(overlay._orders_drag_active)
                    self.assertEqual(mgr.active_order.status, OrderStatus.ACTIVE)  # Button did NOT misfire!

                    # 4) Clean click (< 4px jitter) on Pause button DOES pause active order!
                    cur_rect = overlay._orders_native_rect
                    pb_sx2 = cur_rect[0] + pb_cx
                    pb_sy2 = cur_rect[1] + pb_cy
                    u32.lbutton_down = True
                    u32.cursor_pos = (pb_sx2, pb_sy2)
                    wndproc(hwnd, ov._WM_LBUTTONDOWN, 0, _pack_lparam(pb_cx, pb_cy))
                    overlay._process_orders_events()
                    u32.cursor_pos = (pb_sx2 + 1, pb_sy2 + 1)
                    u32.lbutton_down = False
                    wndproc(hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(pb_cx + 1, pb_cy + 1))
                    overlay._process_orders_events()
                    self.assertEqual(mgr.active_order.status, OrderStatus.PAUSED)
                finally:
                    ov._remove_noactivate_wndproc(hwnd, u32)

    def test_orders_overlay_footer_below_buttons_queued_zero_and_empty(self) -> None:
        self.assertEqual(format_orders_footer_text("active", 2, locale="vi"), "Còn 2 đơn chờ")
        self.assertEqual(format_orders_footer_text("active", 2, locale="en"), "2 queued orders")
        self.assertEqual(format_orders_footer_text("active", 1, locale="en"), "1 queued order")
        self.assertEqual(format_orders_footer_text("active", 0, locale="vi"), "Chưa có đơn chờ")
        self.assertEqual(format_orders_footer_text("active", 0, locale="en"), "No queued orders")
        self.assertEqual(format_orders_footer_text("paused", 0, locale="vi"), "Chưa có đơn chờ")
        self.assertEqual(format_orders_footer_text("completed", 0, locale="vi"), "Chưa có đơn chờ")
        self.assertEqual(format_orders_footer_text("idle", 0, locale="vi"), "Chưa có đơn nào")
        self.assertEqual(format_orders_footer_text("idle", 0, locale="en"), "No orders yet")

        with tempfile.TemporaryDirectory() as tmp:
            mgr = OrderManager(data_dir=tmp)
            tokens = resolve_theme("dark")

            # 1) Empty idle card (no active, no queued): shows "Chưa có đơn nào" / "No orders yet"
            st_empty = build_orders_overlay_view_state(mgr)
            res_empty_min_vi = render_orders_overlay_image(st_empty, tokens, alt_hover=False, locale="vi")
            self.assertEqual(res_empty_min_vi.footer_text, "Chưa có đơn nào")
            self.assertIsNotNone(res_empty_min_vi.footer_rect)
            res_empty_hov_en = render_orders_overlay_image(st_empty, tokens, alt_hover=True, locale="en")
            self.assertEqual(res_empty_hov_en.footer_text, "No orders yet")
            self.assertIsNotNone(res_empty_hov_en.footer_rect)

            # 2) Active order with 0 queued -> footer strictly BELOW action buttons says "Chưa có đơn chờ"
            mgr.create_order({"fish": 50}, customer_name="An", start_immediately=True)
            st_active_0 = build_orders_overlay_view_state(mgr)
            res_0 = render_orders_overlay_image(st_active_0, tokens, alt_hover=True, locale="vi")
            self.assertEqual(res_0.footer_text, "Chưa có đơn chờ")
            self.assertIsNotNone(res_0.footer_rect)
            max_btn_y2 = max(r[3] for r in res_0.button_rects.values())
            self.assertGreaterEqual(res_0.footer_rect[1], max_btn_y2)

            # 3) Active order with 2 queued -> footer strictly BELOW action buttons says "Còn 2 đơn chờ"
            mgr.create_order({"fish": 30}, customer_name="Binh")
            mgr.create_order({"bug": 20}, customer_name="Chi")
            st_active_2 = build_orders_overlay_view_state(mgr)
            res_2_vi = render_orders_overlay_image(st_active_2, tokens, alt_hover=True, locale="vi")
            self.assertEqual(res_2_vi.footer_text, "Còn 2 đơn chờ")
            self.assertIsNotNone(res_2_vi.footer_rect)
            max_btn_y2_2 = max(r[3] for r in res_2_vi.button_rects.values())
            self.assertGreaterEqual(res_2_vi.footer_rect[1], max_btn_y2_2)
            res_2_en = render_orders_overlay_image(st_active_2, tokens, alt_hover=True, locale="en")
            self.assertEqual(res_2_en.footer_text, "2 queued orders")


class TestParallelEventIngestionTwoWaySyncAndShutdown(unittest.TestCase):
    def test_parallel_non_destructive_events_no_carryover_edit_and_multiday_suspend(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            clock = _FakeClock()
            mono = [100.0]
            overlay, mgr, store, _root, _mono = _make_stub_overlay(tmp_dir, clock_dt=clock, mono_ref=mono)

            o1 = mgr.create_order({"fish": 2, "bug": 1}, customer_name="An", start_immediately=True)
            o2 = mgr.create_order({"fish": 5}, customer_name="Binh")
            overlay._record_orders_file_stamp()

            # Simulate accepted fauna events flowing through DesktopOverlay (Status Ledger + Farm Timer + Orders)
            ev1 = _fauna_event("f1", event_type="catch", category="fish", quantity=1, occurred_at=clock())
            overlay._ledger.advance_frame(ev1.frame_id, ev1.occurred_at)
            self.assertTrue(overlay._ledger.record(ev1))
            with mock.patch.object(sys, "platform", "linux"):
                overlay._on_accepted_activity(ev1)
            self.assertEqual(overlay._ledger.counts["fish"], 1)
            self.assertEqual(mgr.active_order.counts["fish"], 1)

            # Idempotent replay of ev1 must NEVER double-count in Orders!
            with mock.patch.object(sys, "platform", "linux"):
                overlay._on_accepted_activity(ev1)
            self.assertEqual(mgr.active_order.counts["fish"], 1)

            # Resetting active order on Overlay MUST NOT affect Status Bar / ActivityLedger!
            with mock.patch.object(sys, "platform", "linux"):
                overlay._execute_orders_action("reset")
            self.assertEqual(mgr.active_order.counts["fish"], 0)
            self.assertEqual(overlay._ledger.counts["fish"], 1)

            # Edit active order externally via orders.json (two-way sync from ManagerWindow)
            ext_mgr = OrderManager(path=tmp_dir / ORDERS_FILE_NAME, clock=clock)
            ext_mgr.adjust_active_count("fish", 1)
            ext_mgr.edit_order(o1.order_id, targets={"fish": 2, "bug": 1, "shore_creature": 1})
            # Overlay picks up external edits automatically via reload_orders()
            with mock.patch.object(sys, "platform", "linux"):
                self.assertTrue(overlay.reload_orders())
            self.assertEqual(mgr.active_order.targets, {"fish": 2, "shore_creature": 1, "bug": 1})
            self.assertEqual(mgr.active_order.counts["fish"], 1)  # Preserved!

            # Complete o1 with excess fish -> strict NO-CARRYOVER to o2!
            clock.advance(60)
            ev2 = _fauna_event("f2", event_type="catch", category="fish", quantity=4, occurred_at=clock())
            ev3 = _fauna_event("f3", event_type="shellfish_pickup", category="shore_creatures", quantity=1, occurred_at=clock())
            ev4 = _fauna_event("f4", event_type="insect_catch", category="insects", quantity=3, occurred_at=clock())
            with mock.patch.object(sys, "platform", "linux"):
                for ev in (ev2, ev3, ev4):
                    overlay._ledger.advance_frame(ev.frame_id, ev.occurred_at)
                    self.assertTrue(overlay._ledger.record(ev))
                    overlay._on_accepted_activity(ev)
            self.assertEqual(overlay._ledger.counts["fish"], 2)
            self.assertEqual(overlay._ledger.counts["shellfish"], 1)
            self.assertEqual(overlay._ledger.counts["insect"], 1)
            self.assertIsNone(mgr.active_order)
            self.assertIsNotNone(overlay._orders_controller.completed_banner)
            self.assertEqual(mgr.queued_orders[0].order_id, o2.order_id)
            self.assertEqual(mgr.queued_orders[0].counts, {"fish": 0})

            # Explicit [Next] starts o2 from 0
            with mock.patch.object(sys, "platform", "linux"):
                overlay._execute_orders_action("next")
            self.assertEqual(mgr.active_order.order_id, o2.order_id)
            self.assertEqual(mgr.active_order.counts, {"fish": 0})
            self.assertIsNone(overlay._orders_controller.completed_banner)

            # Multi-day suspend_for_shutdown freezes elapsed active time without resetting order!
            clock.advance(120)
            overlay._suspend_orders_for_shutdown()
            self.assertAlmostEqual(mgr.active_order.elapsed_seconds, 120.0, places=2)

            # Simulate next day after 06:00 server reset
            clock.advance(24 * 3600)
            reopened = OrderManager(path=tmp_dir / ORDERS_FILE_NAME, clock=clock)
            self.assertEqual(reopened.active_order.order_id, o2.order_id)
            self.assertEqual(reopened.active_order.status, OrderStatus.ACTIVE)
            self.assertAlmostEqual(reopened.current_elapsed_seconds(), 120.0, places=2)

            # Alt+Drag commit persists rel_x / rel_y atomically to status_bar_settings.json
            with mock.patch.object(sys, "platform", "linux"):
                overlay._sync_orders_overlay()
                overlay._handle_orders_event("down", 20, 10, 120, 310, alt_down=True, now=101.0)
                overlay._handle_orders_event("move", 20, 10, 220, 410, alt_down=True, now=101.1)
                overlay._handle_orders_event("up", 20, 10, 220, 410, alt_down=True, now=101.2)
            persisted = store.load()
            self.assertIsNotNone(persisted.orders_overlay_rel_x)
            self.assertIsNotNone(persisted.orders_overlay_rel_y)


class TestManagerWindowOrdersTabSmoke(unittest.TestCase):
    def test_orders_tab_create_edit_lifecycle_filter_search_streamer_and_retranslate(self) -> None:
        try:
            import tkinter as tk
            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            confirm_answer = {"ok": False}
            win = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                orders_confirm_fn=lambda _t, _b: confirm_answer["ok"],
            )
            try:
                # Top-level Orders tab exists at index 3 and left-rail nav button exists
                self.assertIn(3, win._main_nav_items)
                win.notebook.select(3)
                self.assertEqual(win.notebook.index(win.notebook.select()), 3)

                # Create batch of 2 orders using OrderFormDialog (All 3 + preset + batch count)
                dlg = win.open_add_order_dialog(show=False)
                self.assertFalse(hasattr(dlg, "add_start_btn"))
                self.assertEqual(dlg.add_queue_btn._variant, "primary")
                self.assertEqual(dlg.add_queue_btn.cget("text"), i18n_t("orders.btn_create_order", win.language))
                dlg.toggle_all_three()
                dlg.apply_quick_target(200)
                dlg._batch_count_var.set("2")
                dlg._customer_name_var.set("Alice")
                dlg._customer_uid_var.set("100000001")
                dlg._note_var.set("VIP")
                self.assertTrue(dlg.submit(start_now=True))

                self.assertIsNotNone(win.order_manager.active_order)
                self.assertEqual(win.order_manager.active_order.targets, {"fish": 200, "shore_creature": 200, "bug": 200})
                self.assertEqual(len(win.order_manager.queued_orders), 1)

                # Simulate progress on active order, then Edit Active preserving counts
                win.order_manager.adjust_active_count("fish", 64)
                active_id = win.order_manager.active_order.order_id
                ed_dlg = win.open_edit_order_dialog(active_id, show=False)
                self.assertIsNotNone(ed_dlg)
                ed_dlg._cat_enabled_vars["bug"].set(False)
                ed_dlg._cat_target_vars["fish"].set("500")
                self.assertTrue(ed_dlg.submit())
                self.assertEqual(win.order_manager.active_order.targets, {"fish": 500, "shore_creature": 200})
                self.assertEqual(win.order_manager.active_order.counts["fish"], 64)

                # Pause, edit while paused, resume
                self.assertTrue(win.pause_active_order_action())
                self.assertEqual(win.order_manager.active_order.status, OrderStatus.PAUSED)
                ed_paused = win.open_edit_order_dialog(active_id, show=False)
                self.assertIsNotNone(ed_paused)
                ed_paused._note_var.set("Paused edit")
                self.assertTrue(ed_paused.submit())
                self.assertEqual(win.order_manager.active_order.note, "Paused edit")
                self.assertTrue(win.resume_active_order_action())
                self.assertEqual(win.order_manager.active_order.status, OrderStatus.ACTIVE)

                # Reset cancelled by confirm dialog -> keeps count 64; accepted -> resets to 0
                confirm_answer["ok"] = False
                self.assertFalse(win.reset_active_order_action())
                self.assertEqual(win.order_manager.active_order.counts["fish"], 64)
                confirm_answer["ok"] = True
                self.assertTrue(win.reset_active_order_action())
                self.assertEqual(win.order_manager.active_order.counts["fish"], 0)

                # Complete early -> moves to Completed history, queue #002 remains queued
                self.assertTrue(win.complete_active_order_action())
                self.assertIsNone(win.order_manager.active_order)
                self.assertEqual(len(win.order_manager.completed_history), 1)

                # Start #002, then Cancel (confirmed) -> moves to Cancelled history
                self.assertTrue(win.start_next_order_action())
                confirm_answer["ok"] = True
                self.assertTrue(win.cancel_active_order_action())
                self.assertEqual(len(win.order_manager.cancelled_orders), 1)

                # Filter pills & search + cozy semantic status tags on History rows
                win.set_orders_history_filter("completed")
                comp_iids = win.orders_history_tree.get_children()
                self.assertEqual(len(comp_iids), 1)
                self.assertIn("order_completed", win.orders_history_tree.item(comp_iids[0], "tags"))
                win.set_orders_history_filter("cancelled")
                canc_iids = win.orders_history_tree.get_children()
                self.assertEqual(len(canc_iids), 1)
                self.assertIn("order_cancelled", win.orders_history_tree.item(canc_iids[0], "tags"))
                win.set_orders_history_filter("all")
                self.assertEqual(len(win.orders_history_tree.get_children()), 2)

                win._orders_search_var.set("#001")
                self.assertEqual(len(win.orders_history_tree.get_children()), 1)
                win._orders_search_var.set("")

                # Streamer Mode masks UID & customer name in Orders history rows
                win._streamer_mode_var.set(True)
                win._on_streamer_mode_changed()
                rows = build_orders_history_rows(
                    win.order_manager, status_filter="all", streamer_mode=True, locale=win.language
                )
                self.assertTrue(rows)
                for row in rows:
                    self.assertEqual(row["uid"], "••••01")
                    self.assertEqual(row["customer"], "A•••")
                    self.assertNotIn("100000001", json.dumps(row))
                    self.assertNotIn("Alice", json.dumps(row))

                # Overlay quick toggle + Reset Position
                win._show_orders_overlay_var.set(False)
                win._on_orders_overlay_toggle_changed()
                self.assertFalse(win._status_store.load().show_orders_overlay)
                win._status_store.save(
                    StatusSettings(show_orders_overlay=False, orders_overlay_rel_x=0.33, orders_overlay_rel_y=0.44)
                )
                win.status_settings = win._status_store.load()
                win.reset_orders_overlay_pos()
                self.assertIsNone(win._status_store.load().orders_overlay_rel_x)
                self.assertIsNone(win._status_store.load().orders_overlay_rel_y)

                # Live retranslation vi <-> en preserves Orders tab selection and updates headings
                win.language = "en"
                win._rebuild_preserving_state()
                self.assertEqual(win.notebook.index(win.notebook.select()), 3)
                self.assertEqual(win.orders_add_btn.cget("text"), i18n_t("orders.btn_add_order", "en"))
                win.language = "vi"
                win._rebuild_preserving_state()
                self.assertEqual(win.orders_add_btn.cget("text"), i18n_t("orders.btn_add_order", "vi"))
            finally:
                win.exit_application(stop_running_overlay=False)

    def test_order_form_dialog_inputs_geometry_independent_targets_slider_and_edit(self) -> None:
        try:
            import tkinter as tk
            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            complete_onboarding(d, language="vi", shortcut_requested=False)
            win = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                win.notebook.select(3)
                win.root.update()

                # 1) Open Add Order dialog visibly and assert usable input geometry + title
                dlg = win.open_add_order_dialog(show=True)
                win.root.update()
                self.assertEqual(dlg.window.title(), "PEP HUD")
                for cat in ("fish", "shore_creature", "bug"):
                    ce = dlg._cat_entries[cat]
                    self.assertEqual(str(ce.entry.cget("state")), "normal")
                    self.assertGreaterEqual(ce.entry.winfo_width(), 60)
                    self.assertGreaterEqual(ce.entry.winfo_height(), 22)
                for meta_ent in (dlg.batch_entry, dlg.name_entry, dlg.uid_entry, dlg.note_entry):
                    self.assertEqual(str(meta_ent.entry.cget("state")), "normal")
                    self.assertGreaterEqual(meta_ent.entry.winfo_width(), 60)
                    self.assertGreaterEqual(meta_ent.entry.winfo_height(), 20)

                # 2) Slider & preset chip update checked categories + live readout label
                dlg.toggle_all_three()
                dlg.target_slider._set_exact(270)
                self.assertEqual(dlg._slider_readout_var.get(), "270")
                for cat in ("fish", "shore_creature", "bug"):
                    self.assertEqual(dlg._cat_target_vars[cat].get(), "270")
                dlg.apply_quick_target(500)
                self.assertEqual(dlg._slider_readout_var.get(), "500")
                for cat in ("fish", "shore_creature", "bug"):
                    self.assertEqual(dlg._cat_target_vars[cat].get(), "500")

                # 3) Independent per-category targets typed directly into Entry boxes
                for cat, val in (("fish", "100"), ("shore_creature", "50"), ("bug", "200")):
                    ent = dlg._cat_entries[cat].entry
                    ent.delete(0, "end")
                    ent.insert(0, val)
                # Customer Name, UID, Note, Order Count typed directly into inner Entry widgets
                dlg.batch_entry.entry.delete(0, "end")
                dlg.batch_entry.entry.insert(0, "2")
                for ce, txt in (
                    (dlg.name_entry, "CustomerOne"),
                    (dlg.uid_entry, "100000123"),
                    (dlg.note_entry, "Rush order"),
                ):
                    ce._on_focus_in()
                    ce.entry.delete(0, "end")
                    ce.entry.insert(0, txt)
                self.assertTrue(dlg.submit(start_now=True))

                active = win.order_manager.active_order
                self.assertIsNotNone(active)
                self.assertEqual(active.targets, {"fish": 100, "shore_creature": 50, "bug": 200})
                self.assertEqual(active.customer_name, "CustomerOne")
                self.assertEqual(active.customer_uid, "100000123")
                self.assertEqual(active.note, "Rush order")
                self.assertEqual(len(win.order_manager.queued_orders), 1)

                # 4) Edit active order #001 preserves caught count (1/100 -> 1/270 -> 1/500)
                win.order_manager.adjust_active_count("fish", 1)
                ed = win.open_edit_order_dialog(active.order_id, show=True)
                win.root.update()
                self.assertIsNotNone(ed)
                self.assertEqual(ed.window.title(), "PEP HUD")
                ed._cat_entries["fish"].entry.delete(0, "end")
                ed._cat_entries["fish"].entry.insert(0, "270")
                self.assertTrue(ed.submit())
                self.assertEqual(win.order_manager.active_order.targets["fish"], 270)
                self.assertEqual(win.order_manager.active_order.counts["fish"], 1)

                # Edit again while paused (1/270 -> 1/500) via slider + stepper
                self.assertTrue(win.pause_active_order_action())
                ed2 = win.open_edit_order_dialog(active.order_id, show=True)
                win.root.update()
                self.assertIsNotNone(ed2)
                ed2._cat_entries["fish"].entry.delete(0, "end")
                ed2._cat_entries["fish"].entry.insert(0, "490")
                ed2._nudge_cat_target("fish", 10)
                self.assertEqual(ed2._cat_target_vars["fish"].get(), "500")
                self.assertTrue(ed2.submit())
                self.assertEqual(win.order_manager.active_order.targets["fish"], 500)
                self.assertEqual(win.order_manager.active_order.counts["fish"], 1)

                # 5) History strictly excludes queued/active/paused; shows completed/cancelled ONLY
                self.assertNotIn("queued", win._orders_filter_btns)
                self.assertEqual(set(win._orders_filter_btns.keys()), {"all", "completed", "cancelled"})
                win.set_orders_history_filter("all")
                self.assertEqual(len(win.orders_history_tree.get_children()), 0)

                # Complete active order -> appears in History and matches search cleanly
                self.assertTrue(win.complete_active_order_action())
                win.orders_search_entry._on_focus_in()
                win.orders_search_entry.entry.delete(0, "end")
                win.orders_search_entry.entry.insert(0, "#001")
                win.orders_search_entry.sync_to_var()
                win.set_orders_history_filter("all")
                self.assertEqual(len(win.orders_history_tree.get_children()), 1)

                # Verify 3 segmented tabs exist and partition orders accurately
                self.assertTrue(hasattr(win, "orders_tab_in_progress_btn"))
                self.assertTrue(hasattr(win, "orders_tab_queue_btn"))
                self.assertTrue(hasattr(win, "orders_tab_history_btn"))
                self.assertEqual(win.select_orders_subtab("in_progress"), "in_progress")
                self.assertEqual(win.select_orders_subtab("queue"), "queue")
                self.assertEqual(win.select_orders_subtab("history"), "history")
            finally:
                win.exit_application(stop_running_overlay=False)

    def test_order_progress_milestones_and_five_stage_colors(self) -> None:
        from fishing_intelligence.orders_overlay_render import (
            order_progress_milestones,
            order_progress_stage_color,
        )

        # Smart milestone splits for 20, 50, 100, 200, 500, 1000
        self.assertEqual(order_progress_milestones(20), ((0.5,), ()))
        self.assertEqual(order_progress_milestones(50), ((0.25, 0.50, 0.75), ()))
        self.assertEqual(order_progress_milestones(100), ((0.25, 0.50, 0.75), ()))
        self.assertEqual(order_progress_milestones(200), ((0.25, 0.50, 0.75), ()))
        self.assertEqual(order_progress_milestones(500), ((0.20, 0.40, 0.60, 0.80), ()))
        self.assertEqual(order_progress_milestones(1000, include_minor=False), ((0.20, 0.40, 0.60, 0.80), ()))
        self.assertEqual(
            order_progress_milestones(1000, include_minor=True),
            ((0.20, 0.40, 0.60, 0.80), (0.10, 0.30, 0.50, 0.70, 0.90)),
        )

        # All 5 cozy stage colors in Dark and Light modes
        self.assertEqual(order_progress_stage_color(15, 100, True), "#E59A62")
        self.assertEqual(order_progress_stage_color(15, 100, False), "#D97A3A")
        self.assertEqual(order_progress_stage_color(40, 100, True), "#EBB84F")
        self.assertEqual(order_progress_stage_color(40, 100, False), "#D69A1F")
        self.assertEqual(order_progress_stage_color(65, 100, True), "#A8CC54")
        self.assertEqual(order_progress_stage_color(65, 100, False), "#7AA82C")
        self.assertEqual(order_progress_stage_color(95, 100, True), "#4AC79B")
        self.assertEqual(order_progress_stage_color(95, 100, False), "#259B73")
        self.assertEqual(order_progress_stage_color(100, 100, True), "#52D689")
        self.assertEqual(order_progress_stage_color(100, 100, False), "#1F9B54")

    def test_win32_orders_overlay_hides_children_and_routes_alt_hover_and_drag(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Win32-only live HWND test")
        import ctypes
        import ctypes.wintypes as wt
        import tkinter as tk
        from PIL import Image
        import fishing_intelligence.overlay as ov

        u32 = ctypes.WinDLL("user32")
        root = tk.Tk()
        root.withdraw()
        try:
            top = tk.Toplevel(root)
            top.withdraw()
            top.overrideredirect(True)
            top.title("Test Orders Live HWND")
            cv = tk.Canvas(top, width=1, height=1)
            cv.pack(fill="both", expand=True)
            surf = ov.Win32LayeredSurface()
            try:
                img = Image.new("RGBA", (240, 80), (40, 35, 30, 235))
                hwnd, _ = ov._show_windows_overlay(
                    top, u32, None, per_pixel_alpha=True, show_window=False,
                    clickable=True, install_wndproc=False,
                )
                self.assertEqual(int(u32.GetAncestor(hwnd, 2)), hwnd)
                events: list[tuple] = []
                ov._install_orders_wndproc(
                    hwnd, u32,
                    hit_test_client=lambda x, y: 0 <= x < 240 and 0 <= y < 80,
                    on_event=lambda *a: events.append(a),
                )
                surf.commit(hwnd, img, 120, 120, alpha=1.0, content_key="live_orders_test")
                ov._reveal_windows_overlay(top, hwnd, u32, clickable=True)
                hidden_count = ov._hide_layered_child_hwnds(hwnd, u32)
                self.assertGreaterEqual(hidden_count, 1)

                # Toggle WS_EX_TRANSPARENT on true GA_ROOT HWND
                self.assertTrue(ov._set_farm_timer_clickthrough(hwnd, clickthrough=False, user32=u32))
                ex_alt_down = int(u32.GetWindowLongW(hwnd, -20))
                self.assertEqual(ex_alt_down & 0x20, 0)

                top.update()
                with mock.patch.object(ov, "_win32_alt_is_down", return_value=True):
                    hit = int(u32.WindowFromPoint(wt.POINT(170, 150)) or 0)
                    self.assertEqual(hit, hwnd)
                    u32.SendMessageW(hwnd, 0x0200, 0, (30 << 16) | 50)
                self.assertIn("move", [e[0] for e in events])

                self.assertTrue(ov._set_farm_timer_clickthrough(hwnd, clickthrough=True, user32=u32))
                ex_alt_up = int(u32.GetWindowLongW(hwnd, -20))
                self.assertNotEqual(ex_alt_up & 0x20, 0)
            finally:
                surf.close()
                ov._remove_noactivate_wndproc(hwnd, u32)
        finally:
            root.destroy()


class TestOrders15LocaleParity(unittest.TestCase):
    def test_all_15_locales_have_orders_keys_and_verified_fallback(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        vi = load_locale_strings("vi")
        en = load_locale_strings("en")
        order_keys = [k for k in en if k.startswith("orders.")] + ["tabs.orders"]
        self.assertGreaterEqual(len(order_keys), 70)
        self.assertEqual(vi["tabs.orders"], "Đơn hàng")
        self.assertEqual(en["tabs.orders"], "Orders")
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            for key in order_keys:
                self.assertIn(key, strings, f"Missing {key} in {code}")
                self.assertTrue(strings[key].strip(), f"Empty {key} in {code}")
                if code != "vi":
                    self.assertEqual(strings[key], en[key], f"Fallback mismatch for {key} in {code}")


if __name__ == "__main__":
    unittest.main()
