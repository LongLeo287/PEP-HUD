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
        self.tme_calls: int = 0
        self.affinity_calls: list[tuple[int, int]] = []
        self.GetAsyncKeyState = _FakeWinFunc(self._get_alt)
        self.GetKeyState = _FakeWinFunc(self._get_alt)
        self.SetWindowLongPtrW = _FakeWinFunc(lambda _h, _i, _v: 54321)
        self.SetWindowLongW = _FakeWinFunc(lambda _h, _i, _v: 54321)
        self.CallWindowProcW = _FakeWinFunc(lambda _p, _h, _m, _w, _l: 0)
        self.ScreenToClient = _FakeWinFunc(lambda _h, _pt: 1)
        self.ClientToScreen = _FakeWinFunc(lambda _h, _pt: 1)
        self.TrackMouseEvent = _FakeWinFunc(self._track_mouse)
        self.IsWindow = _FakeWinFunc(lambda _h: 1)
        self.SetWindowDisplayAffinity = _FakeWinFunc(self._set_affinity)

    def _get_alt(self, vk: int) -> int:
        if int(vk) == ov._VK_MENU and self.alt_down:
            return -32768
        return 0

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
    overlay._orders_confirm_after_id = None
    overlay._pending_orders_events = []
    overlay._last_orders_file_stamp = None
    overlay._gameplay_active = True
    overlay._focus_cutoff = None
    overlay._discard = False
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
    def test_default_placement_below_top_left_menu_and_above_activity_overlay(self) -> None:
        for w, h in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            scale = ov.compute_game_scale(w, h)
            top_menu_bottom = min(round(108 * scale), h // 4)
            activity_top = round(h * 0.47)
            card_w = round(250 * scale)
            card_h = round(120 * scale)
            x, y, rw, rh = plan_orders_overlay_rect(
                client_origin=(0, 0),
                client_width=w,
                client_height=h,
                card_width=card_w,
                card_height=card_h,
                scale=scale,
                top_left_menu_bottom=top_menu_bottom,
                activity_area_top=activity_top,
            )
            self.assertEqual((rw, rh), (card_w, card_h))
            self.assertGreaterEqual(x, 4)
            self.assertGreater(y, top_menu_bottom, f"Overlaps top-left menu at {w}x{h}")
            self.assertLess(y + rh, activity_top, f"Overlaps Activity Overlay at {w}x{h}")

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
                self.assertEqual(wndproc(hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(25, 25)), 0)
                self.assertEqual(wndproc(hwnd, ov._WM_MOUSELEAVE, 0, 0), 0)
                self.assertEqual([e[0] for e in events], ["move", "move", "down", "up", "leave"])
            finally:
                ov._remove_noactivate_wndproc(hwnd, u32)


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

                # Filter pills & search
                win.set_orders_history_filter("completed")
                self.assertEqual(len(win.orders_history_tree.get_children()), 1)
                win.set_orders_history_filter("cancelled")
                self.assertEqual(len(win.orders_history_tree.get_children()), 1)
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
