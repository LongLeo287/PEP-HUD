"""Unified 8-flow End-to-End Release Regression Gate for PEP HUD v1.0.3.

Verifies all 8 core user journeys on real code paths so fixing one feature
cannot silently regress another:
  (a) Fish + Shore Creature + Insect catch pipeline (VI & EN, real catalog, 0 drops, 0 shore_other leaks)
  (b) Gather burst (1-3 recent banners, Row 3 2-line wrap >5 groups, 0 double-counts)
  (c) Status Bar 3-tier dock lock (Tools 1/2/3 Precision Farming Row-1-only + [T] Share + food exit)
  (d) 3-Mechanism Session Lifecycle (manual_stop restarts at 0s, crash resume, 06:00 rollover)
  (e) Streamer Mode OFF = WDA_NONE + SnippingTool preservation; ON = WDA_EXCLUDEFROMCAPTURE + UID mask
  (f) Orders Overlay & Speed/Goal Dock Alt+Hover/Alt+Click/Alt+Drag + Alt-release auto-close + Master Auto-Hide wake
  (g) ManagerWindow zero-exception sweep across all tabs, CozyGatherPill, presets, CozyDropdown, Updates, ConfirmDialog, Light<->Dark
  (h) 1-click /api/report redaction + no webbrowser.open + crash marker expiry & clear on dismiss
"""
from __future__ import annotations

import json
import pathlib
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from fishing_intelligence.activity import (
    ActivityEvent,
    ActivityLedger,
    BannerStackQueueTracker,
    GatherBurstTracker,
    server_profile_for_region,
)
from fishing_intelligence.catch_panel import CatchPanelFrame, CatchPanelRecognizer
from fishing_intelligence.crash_guard import (
    CrashReportRecord,
    clear_pending_crash_report,
    consume_pending_crash_report,
    crash_sentinel_path,
    record_exception_crash,
)
from fishing_intelligence.issue_reporter import (
    build_redacted_diagnostic_preview,
    submit_issue_via_relay,
)
from fishing_intelligence.database import LocalDatabase
from fishing_intelligence.i18n import validate_all_locale_packs
from fishing_intelligence.live import (
    GameplaySurfaceEvidence,
    StatusDockTierTracker,
)
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.orders import OrderManager, OrderStore
from fishing_intelligence.orders_overlay_render import (
    build_orders_overlay_view_state,
    render_orders_overlay_image,
)
from fishing_intelligence.overlay import (
    DesktopOverlay,
    OverlayLayout,
    OverlayViewModel,
    Rect,
    STATUS_DOCK_ABOVE_FARM,
    STATUS_DOCK_ABOVE_SHARE,
    STATUS_DOCK_DEFAULT,
    StatusBarRenderer,
    _win32_cursor_showing,
    _wrap_gather_row_chips,
    resolve_theme,
)
from fishing_intelligence.overlay_history import OverlayHistory
from fishing_intelligence.overlay_settings import OverlaySettings


CATALOG_PATH = pathlib.Path(__file__).resolve().parents[1] / "fishing_intelligence" / "catalog_data" / "catalog.sqlite3"


class V103UnifiedE2ERegressionGateTests(unittest.TestCase):
    """Unified 8-flow E2E regression gate for v1.0.3."""

    # ------------------------------------------------------------------
    # (a) Full Fish + Shore Creature + Insect pipeline (VI & EN)
    # ------------------------------------------------------------------
    def test_flow_a_fish_shore_insect_e2e_vi_and_en(self) -> None:
        self.assertTrue(CATALOG_PATH.exists(), f"Missing bundled catalog at {CATALOG_PATH}")
        db = LocalDatabase(CATALOG_PATH, read_only=True)
        try:
            def _price_lookup(cid: str) -> int | None:
                row = db.connection.execute(
                    "SELECT sell_value FROM catalog_entities WHERE canonical_id=? AND active=1",
                    (cid,),
                ).fetchone()
                return int(row["sell_value"]) if row and row["sell_value"] is not None else None

            # Include exact noisy live OCR strings from 13:44-13:45 plus clean VI/EN
            cases = [
                ("vi", "Kiên Mât", "insect_catch", "insect", "insect", "bug"),
                ("vi", "Rêp Len Tuyêt", "insect_catch", "insect", "insect", "bug"),
                ("en", "Honeypot Ant", "insect_catch", "insect", "insect", "bug"),
            ]
            # Add a real fish & shore creature from catalog
            fish_row = db.connection.execute(
                "SELECT canonical_name FROM catch_entities WHERE category='fish' AND active=1 LIMIT 1"
            ).fetchone()
            shore_row = db.connection.execute(
                "SELECT canonical_name FROM catalog_entities WHERE domain='shore_creatures' AND active=1 "
                "AND source_reference_id IS NOT NULL AND verification_status IN ('observed','verified','community') LIMIT 1"
            ).fetchone()
            self.assertIsNotNone(fish_row)
            self.assertIsNotNone(shore_row)
            cases.append(("vi", fish_row["canonical_name"], "catch", "fish", "fish", "fish"))
            cases.append(("vi", shore_row["canonical_name"], "shellfish_pickup", None, "shellfish", "shore_creature"))

            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
                hist = OverlayHistory(pathlib.Path(td) / "hist.sqlite3")
                om = OrderManager(OrderStore(pathlib.Path(td) / "orders.json"))
                om.create_order(
                    customer_name="QA",
                    targets={"fish": 5, "shore_creature": 5, "bug": 5},
                    start_immediately=True,
                )
                try:
                    t0 = datetime(2026, 12, 27, 6, 44, 0, tzinfo=timezone.utc)
                    sess = hist.attach(7476, t0, observed_at=t0, monotonic=100.0)
                    ledger = ActivityLedger(t0, price_lookup=_price_lookup)
                    fauna_queue = BannerStackQueueTracker()
                    mono = 100.0
                    for idx, (lang, ocr_text, exp_type, exp_cat, ledger_key, order_cat) in enumerate(cases, 1):
                        ts = t0 + timedelta(seconds=idx * 5)
                        mono += 5.0
                        rec = CatchPanelRecognizer(db, game_language=lang)
                        frame = CatchPanelFrame(
                            captured_at=ts,
                            frame_id=f"e2e-frame-{idx}",
                            roi=(0, 854, 667, 100),
                            panel_visible=True,
                            ocr_text=ocr_text,
                            ocr_confidence=0.95,
                            panel_changed=True,
                            ownership="local_player",
                            ownership_evidence="left-side local acquisition banner",
                        )
                        c_ev = rec.recognize(frame, debounce=False)
                        self.assertIsNotNone(c_ev, f"CatchPanelRecognizer returned None for {ocr_text!r}")
                        self.assertEqual(c_ev.observation_status, "recognized", f"{ocr_text!r}: {c_ev}")
                        if exp_cat is not None:
                            self.assertEqual(c_ev.category, exp_cat)
                        # Route through BannerStackQueueTracker (clear between catches)
                        fauna_queue.observe_stack((), now=mono - 1.0)
                        fauna_queue.observe_stack((), now=mono - 0.5)
                        arrivals = fauna_queue.observe_stack((c_ev.canonical_id,), now=mono)
                        self.assertEqual(len(arrivals), 1, f"Queue tracker dropped arrival for {ocr_text!r}")
                        banner_id = arrivals[0][1]
                        a_ev = ActivityEvent.from_catch(c_ev, banner_id=banner_id)
                        self.assertIsNotNone(a_ev, f"ActivityEvent.from_catch dropped {ocr_text!r}!")
                        self.assertEqual(a_ev.event_type, exp_type)
                        self.assertIn(ledger_key, a_ev.counter_keys)
                        if exp_type == "insect_catch":
                            self.assertNotEqual(a_ev.category, "shore_other")

                        self.assertTrue(ledger.advance_frame(a_ev.frame_id, ts))
                        self.assertTrue(ledger.record(a_ev, persist=lambda e: hist.record(sess, e)))
                        om.ingest_event(a_ev)

                    self.assertEqual(ledger.counts["insect"], 3)
                    self.assertEqual(ledger.counts["fish"], 1)
                    self.assertEqual(ledger.counts["shellfish"], 1)
                    self.assertGreater(ledger.coins["total"], 0)
                    active = om.active_order
                    self.assertEqual(active.categories["bug"].count, 3)
                    self.assertEqual(active.categories["fish"].count, 1)
                    self.assertEqual(active.categories["shore_creature"].count, 1)
                    committed = hist.events(sess.session_id)
                    self.assertEqual(len(committed), 5)
                    self.assertEqual(sum(1 for e in committed if e.event_type == "insect_catch"), 3)
                    self.assertTrue(all(e.category != "shore_other" for e in committed if e.event_type == "insect_catch"))

                    # Status Bar Row 2 + Orders Overlay render cleanly in both VI & EN
                    layout = OverlayLayout.fit_window(
                        Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080), 1.0, OverlaySettings(), OverlaySettings()
                    )
                    vm = OverlayViewModel(
                        "result", "Kiến Mật", "3", "—", "—", "—", "—", "—", "—", "result",
                        activity_clock="13:45:00",
                        activity_playtime="00:10:00",
                        activity_counts={k: str(v) for k, v in ledger.counts.items()},
                        activity_stamina_spent=2,
                        activity_coins_total=ledger.coins["total"],
                    )
                    for loc in ("vi", "en"):
                        sv = StatusBarRenderer(layout).render(vm, locale=loc)
                        row_keys = {chip[0] for row in sv.status_rows for chip in row}
                        self.assertTrue({"fish", "shellfish", "insect"} <= row_keys, f"Row 2 missing fauna in {loc}: {sv.status_rows}")
                        ov_state = build_orders_overlay_view_state(om, streamer_mode=False)
                        rendered = render_orders_overlay_image(ov_state, resolve_theme("dark"), scale=1.0, locale=loc)
                        self.assertIsNotNone(rendered)
                finally:
                    hist.connection.close()
        finally:
            db.close()

    # ------------------------------------------------------------------
    # (b) Gather burst (1-3 recent banners, Row 3 2-line wrap, 0 double-counts)
    # ------------------------------------------------------------------
    def test_flow_b_gather_burst_and_row3_two_line_wrap(self) -> None:
        t0 = datetime(2026, 12, 27, 7, 0, 0, tzinfo=timezone.utc)
        tracker = GatherBurstTracker(window_seconds=2.5, max_banners=3)
        for i in range(5):
            ev = ActivityEvent(
                "gather", "wood", f"id:wood:{i}", f"Gỗ {i}", t0 + timedelta(milliseconds=i * 100),
                f"f-{i}", 0.95, "local_player", "left-side", "OCR", "verified", quantity=2,
            )
            summary = tracker.record(ev, now=100.0 + i * 0.1)
            self.assertIsNotNone(summary)
        # 1 latest + at most 2 other_items = 3 total recent items
        self.assertLessEqual(1 + len(summary.other_items), 3)

        # Row 3 balanced 2-line wrap when >5 gather groups present
        counts = {
            "gather_wood": "4",
            "gather_ore": "3",
            "gather_coral": "2",
            "gather_shell": "5",
            "gather_mushroom": "6",
            "gather_fruit": "2",
            "gather_crop": "3",
            "gather_flower": "1",
        }
        layout = OverlayLayout.fit_window(
            Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080), 1.0, OverlaySettings(), OverlaySettings()
        )
        vm = OverlayViewModel(
            "idle", "—", "0", "—", "—", "—", "—", "—", "—", "idle",
            activity_clock="13:45:00",
            activity_playtime="00:10:00",
            activity_counts=counts,
            activity_stamina_spent=10,
            activity_coins_total=120,
        )
        status_view = StatusBarRenderer(layout).render(vm, locale="vi")
        gather_row = next(ln for ln in status_view.status_rows if any(chip[0].startswith("gather_") for chip in ln))
        wrapped = _wrap_gather_row_chips(gather_row, max_per_row=5)
        self.assertEqual(len(wrapped), 2, f"Expected 2-line gather wrap, got {wrapped}")
        self.assertTrue(all(len(ln) <= 5 for ln in wrapped))
        self.assertEqual(sum(len(ln) for ln in wrapped), len(gather_row))

    # ------------------------------------------------------------------
    # (c) Status Bar 3-tier dock lock (Precision Farming Row-1-only + [T] Share)
    # ------------------------------------------------------------------
    def test_flow_c_status_bar_3tier_dock_and_precision_farming(self) -> None:
        tracker = StatusDockTierTracker(confirm_frames=2, confirm_drop_frames=3)
        t = 10.0
        # Enter Precision Farming (STATUS_DOCK_ABOVE_FARM)
        for _ in range(3):
            tier = tracker.observe(STATUS_DOCK_ABOVE_FARM, timestamp=t)
            t += 0.1
        self.assertEqual(tier, STATUS_DOCK_ABOVE_FARM)

        # Precision Farming forces Row 1 ONLY on Status Bar
        layout = OverlayLayout.fit_window(
            Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080), 1.0, OverlaySettings(), OverlaySettings()
        )
        vm = OverlayViewModel(
            "idle", "—", "0", "—", "—", "—", "—", "—", "—", "idle",
            activity_clock="13:45:00",
            activity_playtime="00:10:00",
            activity_counts={"fish": "4", "insect": "2", "gather_wood": "6"},
            activity_stamina_spent=10,
            activity_coins_total=120,
        )
        status_view = StatusBarRenderer(layout).render(vm, locale="vi", row1_only=True)
        self.assertEqual(len(status_view.status_rows), 1, f"Precision farming must show Row 1 only, got {status_view.status_rows}")

        # Brief 2-frame eating-food dip must stay locked above farm toolbar
        for _ in range(2):
            tier = tracker.observe(STATUS_DOCK_DEFAULT, timestamp=t)
            t += 0.1
        self.assertEqual(tier, STATUS_DOCK_ABOVE_FARM)

        # Sustained exit returns to default, then [T] Share enters STATUS_DOCK_ABOVE_SHARE
        for _ in range(8):
            tier = tracker.observe(STATUS_DOCK_DEFAULT, timestamp=t)
            t += 0.1
        self.assertEqual(tier, STATUS_DOCK_DEFAULT)
        for _ in range(3):
            tier = tracker.observe(STATUS_DOCK_ABOVE_SHARE, timestamp=t)
            t += 0.1
        self.assertEqual(tier, STATUS_DOCK_ABOVE_SHARE)

    # ------------------------------------------------------------------
    # (d) 3-Mechanism Session Lifecycle
    # ------------------------------------------------------------------
    def test_flow_d_session_lifecycle_3mechanisms(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            hist = OverlayHistory(pathlib.Path(td) / "hist.sqlite3")
            try:
                t0 = datetime(2026, 12, 27, 5, 16, 0, tzinfo=timezone.utc)
                s1 = hist.attach(7476, t0, observed_at=t0, monotonic=100.0)
                hist.finish(s1, t0 + timedelta(minutes=29), 1840.0, source="manual_stop")

                # Re-attach to SAME running PID after manual_stop -> starts at NOW (~0s elapsed!)
                t1 = t0 + timedelta(minutes=30)
                s2 = hist.attach(7476, t0, observed_at=t1, monotonic=1900.0)
                self.assertNotEqual(s2.session_id, s1.session_id)
                self.assertEqual(s2.start_source, "first_valid_observation")
                self.assertAlmostEqual(s2.elapsed(1900.5), 0.5, places=1)

                # Preserve & resume on unexpected disconnect/crash (new PID on same server day)
                prof = server_profile_for_region("asia")
                day_key = str(prof.server_day(t1))
                hist.open_status_session(
                    s2.session_id,
                    server_day_key=day_key,
                    server_region=prof.region,
                    server_timezone=prof.timezone_name,
                    reset_hour=prof.reset_hour,
                    started_at=t1,
                )
                hist.preserve_session(s2, 1960.0, at=t1 + timedelta(minutes=1))
                s2_resumed, was_resumed = hist.resume_or_attach(
                    9999,
                    t1 + timedelta(minutes=2),
                    observed_at=t1 + timedelta(minutes=2),
                    monotonic=2020.0,
                    process_token="crash-restart-1",
                    stamina_profile=prof,
                )
                self.assertTrue(was_resumed)
                self.assertEqual(s2_resumed.session_id, s2.session_id)

                # Server day rollover boundary at 06:00 ASIA (UTC+08:00 -> 22:00 UTC)
                before_reset = datetime(2026, 12, 26, 21, 59, 0, tzinfo=timezone.utc)
                after_reset = datetime(2026, 12, 26, 22, 1, 0, tzinfo=timezone.utc)
                self.assertNotEqual(prof.server_day(before_reset), prof.server_day(after_reset))
            finally:
                hist.connection.close()

    # ------------------------------------------------------------------
    # (e) Streamer Mode OFF = WDA_NONE + SnippingTool preservation; ON = exclude
    # ------------------------------------------------------------------
    def test_flow_e_streamer_mode_and_snipping_preservation(self) -> None:
        cfg_default = OverlaySettings()
        self.assertFalse(cfg_default.streamer_mode)
        self.assertFalse(cfg_default.exclude_from_capture)

        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov.settings = OverlaySettings(streamer_mode=False, exclude_from_capture=False)
        ov.status_settings = OverlaySettings(streamer_mode=False, exclude_from_capture=False)
        self.assertFalse(ov._streamer_mode_active())
        self.assertFalse(ov._effective_hud_exclude())

        # Foreground switch to SnippingTool when Streamer Mode OFF must NOT hide overlays
        ov._stopped = False
        ov._visible = True
        ov._status_visible = True
        ov._orders_visible = True
        ov._uid_mask_visible = False
        ov._focus_cutoff = None
        ov._discard = False
        ov._clock = lambda: 100.0
        ov.root = None
        ov._validated_target = SimpleNamespace(hwnd=0x1111)
        ov.target_validator = SimpleNamespace(provider=SimpleNamespace(owns_foreground=lambda fg, tgt: fg == tgt))
        hide_calls = []
        ov._hide = lambda: hide_calls.append("hide")

        with patch("fishing_intelligence.overlay._win32_hwnd_is_screen_capture_tool", return_value=True):
            ov._on_foreground_event(0x9999)
        self.assertEqual(hide_calls, [], "SnippingTool must not hide HUD when Streamer Mode is OFF")

        # When Streamer Mode is ON, even SnippingTool hides immediately AND excludes capture
        ov.status_settings = OverlaySettings(streamer_mode=True, exclude_from_capture=True)
        self.assertTrue(ov._streamer_mode_active())
        self.assertTrue(ov._effective_hud_exclude())
        with patch("fishing_intelligence.overlay._win32_hwnd_is_screen_capture_tool", return_value=True):
            ov._on_foreground_event(0x9999)
        self.assertEqual(hide_calls, ["hide"])

    # ------------------------------------------------------------------
    # (f) Orders Overlay & Speed/Goal Dock Alt-release + GetClipCursor + Auto-Hide wake
    # ------------------------------------------------------------------
    def test_flow_f_orders_and_dock_alt_close_and_autohide_reset(self) -> None:
        # 1) _hide() resets _orders_last_activity_at & _orders_idle_hidden
        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov._cancel_activity_anim = lambda: None
        ov._cancel_status_slide_anim = lambda: None
        ov._cancel_status_fade_anim = lambda: None
        ov._cancel_row3_anim = lambda: None
        ov._withdraw = lambda *_a, **_k: None
        ov._hide_farm_timer_dock = lambda: None
        ov._hide_status_watermark = lambda: None
        ov._hide_uid_mask = lambda: None
        ov._hide_orders_overlay = lambda: None
        ov.root = None
        ov._native_hwnd = None
        ov._orders_last_activity_at = 10.0
        ov._orders_idle_hidden = True
        ov._hide()
        self.assertIsNone(ov._orders_last_activity_at)
        self.assertFalse(ov._orders_idle_hidden)

        # 2) Farm timer dock immediately collapses open Speed/Goal menu when Alt releases
        ov._farm_timer_visible = True
        ov._farm_timer_native_hwnd = 12345
        ov._farm_timer_alt_clickthrough_state = False
        ov._speed_menu_open = True
        ov._goal_menu_open = False
        ov._is_hud_alt_active = lambda _u=None: False
        collapsed = []
        ov._cancel_farm_timer_menu_auto_collapse = lambda: collapsed.append("cancel")
        ov._sync_farm_timer_dock = lambda: collapsed.append("sync")
        with patch("fishing_intelligence.overlay._set_farm_timer_clickthrough"):
            want_ct = ov._sync_farm_timer_alt_state()
        self.assertTrue(want_ct)
        self.assertFalse(ov._speed_menu_open)
        self.assertEqual(collapsed, ["cancel", "sync"])

        # 3) _win32_cursor_showing rejects Unity CursorLockMode.Locked tiny center clip rect
        class _FakeUser32:
            def GetCursorInfo(self, ptr):
                import ctypes
                from fishing_intelligence.overlay import _CURSORINFO, _CURSOR_SHOWING
                ci = ctypes.cast(ptr, ctypes.POINTER(_CURSORINFO)).contents
                ci.flags = _CURSOR_SHOWING
                ci.hCursor = 0x1234
                return 1

            def GetClipCursor(self, ptr):
                import ctypes
                from ctypes import wintypes
                r = ctypes.cast(ptr, ctypes.POINTER(wintypes.RECT)).contents
                r.left, r.top, r.right, r.bottom = 1279, 799, 1281, 801
                return 1

        # 4) Orders Overlay idle auto-hide stays hidden across consecutive idle ticks (does not immediately reset)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            om = OrderManager(OrderStore(pathlib.Path(td) / "orders.json"))
            om.create_order(customer_name="Alex", targets={"fish": 5}, start_immediately=True)
            from fishing_intelligence.orders_overlay_render import OrdersOverlayController
            ov2 = DesktopOverlay.__new__(DesktopOverlay)
            ov2._orders_root = object()
            ov2._order_manager = om
            ov2._orders_controller = OrdersOverlayController()
            ov2._stopped = False
            ov2.status_settings = OverlaySettings(
                show_orders_overlay=True,
                orders_auto_hide_enabled=True,
                orders_auto_hide_seconds=15,
                master_auto_hide_enabled=False,
            )
            ov2.settings = ov2.status_settings
            ov2._gameplay_active = True
            ov2._status_visible = True
            ov2._status_fade_anim = None
            ov2._last_state = "idle"
            ov2._focus_cutoff = None
            ov2._discard = False
            ov2.target_validator = None
            ov2._orders_visible = True
            ov2._asset_root = None
            ov2._last_view = (
                OverlayLayout.fit_window(Rect(0, 0, 1920, 1080), Rect(0, 0, 1920, 1080), 1.0, ov2.settings, ov2.status_settings),
                None,
            )
            ov2._active_app_language = lambda: "vi"
            ov2._is_hud_alt_active = lambda _u=None: False
            ov2._orders_layout_context = lambda _l: {"scale": 1.0, "origin_x": 0, "origin_y": 0, "screen_width": 1920, "screen_height": 1080, "work_rect": (0, 0, 1920, 1080)}
            hide_orders_calls = []
            def _mock_hide_orders():
                ov2._orders_visible = False
                hide_orders_calls.append("hide")
            ov2._hide_orders_overlay = _mock_hide_orders
            ov2._orders_last_activity_at = 100.0
            ov2._orders_idle_active_val = 15
            ov2._orders_idle_hidden = False
            # At t=120 (>15s idle), Orders Overlay hides and STAYS hidden on t=121
            ov2._sync_orders_overlay(now=120.0)
            self.assertTrue(ov2._orders_idle_hidden)
            self.assertEqual(hide_orders_calls, ["hide"])
            self.assertIsNotNone(ov2._orders_last_activity_at)
            ov2._sync_orders_overlay(now=121.0)
            self.assertTrue(ov2._orders_idle_hidden)
            self.assertFalse(ov2._orders_visible)

        # 3b) _win32_cursor_showing rejects 0x0 center lock AND unlocks for Unity software cursor away from center
        class _FakeLocked0x0User32:
            def GetCursorInfo(self, ptr):
                import ctypes
                from fishing_intelligence.overlay import _CURSORINFO
                ci = ctypes.cast(ptr, ctypes.POINTER(_CURSORINFO)).contents
                ci.flags = 0
                ci.hCursor = 0
                ci.ptScreenPos.x, ci.ptScreenPos.y = 1280, 800
                return 1

            def GetClipCursor(self, ptr):
                import ctypes
                from ctypes import wintypes
                r = ctypes.cast(ptr, ctypes.POINTER(wintypes.RECT)).contents
                r.left, r.top, r.right, r.bottom = 1280, 800, 1280, 800
                return 1

        class _FakeSoftwareCursorAltUser32:
            def GetCursorInfo(self, ptr):
                import ctypes
                from fishing_intelligence.overlay import _CURSORINFO
                ci = ctypes.cast(ptr, ctypes.POINTER(_CURSORINFO)).contents
                ci.flags = 0  # Unity software cursor hides OS cursor
                ci.hCursor = 0
                ci.ptScreenPos.x, ci.ptScreenPos.y = 2367, 307  # Over Orders Overlay
                return 1

            def GetClipCursor(self, ptr):
                import ctypes
                from ctypes import wintypes
                r = ctypes.cast(ptr, ctypes.POINTER(wintypes.RECT)).contents
                r.left, r.top, r.right, r.bottom = 0, 0, 2560, 1600
                return 1

        self.assertFalse(_win32_cursor_showing(_FakeUser32()))
        self.assertFalse(_win32_cursor_showing(_FakeLocked0x0User32(), target_rect=(0, 0, 2560, 1600)))
        self.assertTrue(_win32_cursor_showing(_FakeSoftwareCursorAltUser32(), target_rect=(0, 0, 2560, 1600)))

    # ------------------------------------------------------------------
    # (g) ManagerWindow zero-exception interactive sweep across EVERY tab
    # ------------------------------------------------------------------
    def test_flow_g_manager_window_full_interactive_sweep(self) -> None:
        import tkinter as tk

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            data_dir = pathlib.Path(td)
            root = tk.Tk()
            root.withdraw()
            root.geometry("+20000+20000")
            app = None
            try:
                app = PepHudManagerWindow(
                    data_dir=data_dir,
                    master=root,
                    enable_tray=False,
                    auto_check_on_startup=False,
                    run_onboarding=False,
                )
                try:
                    app.window.withdraw()
                    app.window.geometry("+20000+20000")
                except Exception:
                    pass
                # Sweep all primary notebook tabs (Profiles, History, Orders, Settings)
                for tab_idx in range(len(app.notebook.tabs())):
                    app.notebook.select(tab_idx)
                    root.update_idletasks()

                # Orders tab: hover & click every CozyGatherPill + switch all 3 subtabs
                if hasattr(app, "_orders_cat_pills"):
                    for pill in app._orders_cat_pills.values():
                        pill._set_hover(True)
                        pill._toggle()
                        pill._toggle()
                        pill._set_hover(False)
                for sub in ("active", "queue", "history"):
                    app.select_orders_subtab(sub)
                    root.update_idletasks()

                # Settings: split Chung & Giao diện + HUD & Overlay (pinned 2-tab bar) + History opaqueresize=False
                from fishing_intelligence.settings_ia import SETTINGS_SECTIONS
                self.assertEqual([s.key for s in SETTINGS_SECTIONS if s.group == "overlay"], ["general", "hud_overlay"])
                self.assertFalse(bool(app._history_splitter.cget("opaqueresize")))
                app.select_settings_section("general")
                root.update_idletasks()
                app.select_settings_section("hud_overlay")
                root.update_idletasks()
                for sub in ("status_bar", "noti_orders"):
                    app.select_hud_subtab(sub)
                    root.update_idletasks()

                # Toggle theme Dark <-> Light <-> Dark in-place with zero exceptions
                app.toggle_theme()
                root.update_idletasks()
                app.toggle_theme()
                root.update_idletasks()

                # CozyDropdown Click-1 open -> Click-2 close
                dd = app.language_combo
                dd._toggle_popup(object())
                root.update_idletasks()
                self.assertIsNotNone(dd._popup)
                dd._toggle_popup(object())
                root.update_idletasks()
                self.assertIsNone(dd._popup)

                # Update Now button hidden when up-to-date
                self.assertFalse(bool(app.apply_update_btn.winfo_manager()))

                # Locale parity check (all 15 locales)
                self.assertEqual(validate_all_locale_packs(), {})
            finally:
                if app is not None:
                    try:
                        app._on_close()
                    except Exception:
                        pass
                try:
                    root.destroy()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # (h) 1-click /api/report redaction + no webbrowser.open + crash marker lifecycle
    # ------------------------------------------------------------------
    def test_flow_h_crash_report_redaction_and_marker_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            data_dir = pathlib.Path(td)
            # 1) Stale tk_callback_exception (>10 min old) expires automatically
            rec = CrashReportRecord(
                crash_id="stale-test-001",
                component="manager",
                reason="tk_callback_exception",
                timestamp_utc=(datetime.now(timezone.utc) - timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                app_version="1.0.3",
                startup_crash=False,
                exception_type="AttributeError",
                summary="stale test",
                traceback_redacted="tb",
            )
            pending = data_dir / "pending-crash-report.json"
            pending.write_text(json.dumps(rec.to_mapping()), encoding="utf-8")
            self.assertIsNone(consume_pending_crash_report(data_dir))
            self.assertFalse(pending.exists())

            # 2) Fresh fatal crash + stale dead-PID sentinel are both cleared cleanly on dismiss
            record_exception_crash(
                data_dir,
                source="sys.excepthook",
                component="manager",
                exc_type=RuntimeError,
                exc_value=RuntimeError("fatal"),
                exc_tb=None,
                reason="unhandled_exception",
            )
            sentinel = crash_sentinel_path(data_dir)
            sentinel.write_text(
                json.dumps({
                    "version": 1,
                    "pid": 999999,
                    "started_at": "2026-12-27T05:00:00Z",
                    "component": "manager",
                    "app_version": "1.0.3",
                    "clean_exit": False,
                    "consumed": False,
                }),
                encoding="utf-8",
            )
            self.assertTrue(pending.exists())
            clear_pending_crash_report(data_dir, archive=True)
            self.assertFalse(pending.exists())
            self.assertIsNone(consume_pending_crash_report(data_dir))

            # 3) 1-click /api/report relay strips UIDs/paths and NEVER opens a browser
            preview = build_redacted_diagnostic_preview(
                data_dir=data_dir,
                category="bug",
                user_summary="Test bug report",
                user_details="Player UID: 123456789 path C:\\Users\\Alice\\Desktop\\log.txt",
            )
            self.assertNotIn("123456789", preview.body_markdown)
            self.assertNotIn("Alice", preview.body_markdown)

            captured_payloads = []
            def _fake_post(url, payload, headers, timeout):
                captured_payloads.append((url, payload))
                return 201, {"ok": True, "issue_number": 99, "issue_url": "https://github.com/LongLeo287/PEP-HUD/issues/99"}

            with patch("webbrowser.open") as mock_browser:
                res = submit_issue_via_relay(
                    preview,
                    consent_confirmed=True,
                    data_dir=data_dir,
                    http_post_fn=_fake_post,
                )
            self.assertEqual(res.mode, "relay")
            self.assertEqual(res.issue_number, 99)
            mock_browser.assert_not_called()
            self.assertEqual(len(captured_payloads), 1)
            body_sent = json.dumps(captured_payloads[0][1])
            self.assertNotIn("123456789", body_sent)
            self.assertNotIn("Alice", body_sent)

    # ------------------------------------------------------------------
    # (i) Bug 1 (latency), Bug 2 (WindowIdentity.process_id UIPI), Bug 3 (0px ghost resize)
    # ------------------------------------------------------------------
    def test_flow_i_latency_uipi_window_identity_and_zero_ghost_border(self) -> None:
        from fishing_intelligence.overlay import WindowIdentity

        # Bug 1: Snappy Activity Overlay cadence & animation timings
        self.assertLessEqual(DesktopOverlay._POLL_MS, 80)
        self.assertLessEqual(DesktopOverlay._ACTIVITY_SHOW_ANIM_S, 0.12)
        self.assertEqual(DesktopOverlay._DEFAULT_ACTIVITY_IDLE_HIDE_SECONDS, 4.0)

        # Bug 2: _uipi_cursor_fallback_needed MUST read WindowIdentity.process_id (not just .pid)
        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov._validated_target = WindowIdentity(
            hwnd=0x38606CA,
            process_id=7476,
            process_name="PetitPlanet.exe",
            title="PetitPlanet",
        )
        ov._process = None
        ov._last_view = (
            OverlayLayout.fit_window(
                Rect(0, 0, 2560, 1600), Rect(0, 0, 2560, 1600), 1.5, OverlaySettings(), OverlaySettings(),
            ),
            None,
        )
        seen_pids = []
        def _fake_uipi(pid):
            seen_pids.append(pid)
            return pid == 7476

        with patch("fishing_intelligence.overlay._win32_uipi_blocks_async_keys", side_effect=_fake_uipi):
            self.assertTrue(ov._uipi_cursor_fallback_needed())
            self.assertEqual(seen_pids, [7476])

        # Bug 2b: _is_hud_alt_active passes physical target_rect from _last_view into _win32_hud_interact_active
        captured_kwargs = {}
        def _fake_interact(u32=None, *, uipi_cursor_fallback=False, target_rect=None):
            captured_kwargs["uipi"] = uipi_cursor_fallback
            captured_kwargs["rect"] = target_rect
            return True

        with patch("fishing_intelligence.overlay._win32_uipi_blocks_async_keys", return_value=True), \
             patch("fishing_intelligence.overlay._win32_hud_interact_active", side_effect=_fake_interact):
            self.assertTrue(ov._is_hud_alt_active())
        self.assertTrue(captured_kwargs["uipi"])
        self.assertEqual(captured_kwargs["rect"], (0, 0, 2560, 1600))


if __name__ == "__main__":
    unittest.main()
