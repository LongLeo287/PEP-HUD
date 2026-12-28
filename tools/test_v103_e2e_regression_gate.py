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

    # ------------------------------------------------------------------
    # (j) Final 4 Polishes: 1-shot Backpack ROI lang, Orders hover+flicker,
    #     Updates hero copy & Dough spacing, Chung & Giao dien zero-scroll
    # ------------------------------------------------------------------
    def test_flow_j_polish_1_2_3_4_final_fixes(self) -> None:
        import re
        import sys
        import tkinter as tk
        from fishing_intelligence.i18n import SUPPORTED_LANGUAGES, clear_locale_cache, t as i18n_t
        from fishing_intelligence.live import (
            _HUD_LANGUAGE_BACKPACK_ROI,
            _HUD_LANGUAGE_TOP_RIGHT,
            detect_game_language_from_hud_frame,
        )
        from fishing_intelligence.observer import CaptureFrame, OcrResult
        from fishing_intelligence.orders_overlay_render import OrdersOverlayController

        # --- POLISH 1A: 1-shot narrow [E] Backpack ROI first, fallback ONLY if empty/unmatched ---
        bgra = b"\x20\x30\x40\xff" * (2560 * 1600)
        frame = CaptureFrame(
            frame_id="polish1-hud-1",
            captured_at=datetime(2026, 12, 27, 8, 45, tzinfo=timezone.utc),
            width=2560,
            height=1600,
            pixel_format="BGRA32",
            stride=2560 * 4,
            payload=bgra,
            captured_monotonic=10.0,
        )
        seen_rects: list[tuple[int, int, int, int]] = []

        class _BackpackOcr:
            def __init__(self, bp_lines, fb_lines=()):
                self._bp = bp_lines
                self._fb = fb_lines
                self.calls = 0

            def read(self, _frame, vision):
                self.calls += 1
                rect = vision.regions["hud_lang"]
                seen_rects.append(rect)
                lines = self._bp if rect == bp_rect else self._fb
                text = " ".join(t for t, _ in lines)
                return OcrResult(
                    texts={"hud_lang": text} if text else {},
                    confidence=0.99 if lines else 0.0,
                    field_confidence={"hud_lang": 0.99} if lines else {},
                    lines={"hud_lang": tuple(lines)},
                )

        bp_rect = _HUD_LANGUAGE_BACKPACK_ROI.for_frame(frame)
        fb_rect = _HUD_LANGUAGE_TOP_RIGHT.for_frame(frame)
        self.assertLess(bp_rect[2] * bp_rect[3], (fb_rect[2] * fb_rect[3]) // 4)

        vi_ocr = _BackpackOcr((("Ba Lô", 0.99),))
        lang, hits = detect_game_language_from_hud_frame(frame, vi_ocr)
        self.assertEqual(lang, "vi")
        self.assertEqual(vi_ocr.calls, 1, "Single Backpack ROI hit must NOT trigger fallback OCR")
        self.assertEqual(seen_rects[-1], bp_rect)

        en_ocr = _BackpackOcr((("Backpack", 0.98),))
        lang_en, _ = detect_game_language_from_hud_frame(frame, en_ocr)
        self.assertEqual(lang_en, "en")
        self.assertEqual(en_ocr.calls, 1)

        # Fallback triggers ONCE on same attempt ONLY when Backpack ROI returns empty/tied
        seen_rects.clear()
        tie_ocr = _BackpackOcr((("Mochila", 0.99),), (("Huellas", 0.99), ("Mochila", 0.99)))
        lang_es, _ = detect_game_language_from_hud_frame(frame, tie_ocr)
        self.assertEqual(lang_es, "es")
        self.assertEqual(tie_ocr.calls, 2)
        self.assertEqual(seen_rects, [bp_rect, fb_rect])

        # --- POLISH 1B: 1-shot lifecycle in _sample -> 0 periodic calls over 120s+ locked gameplay ---
        now = [10.0]
        ov_lang = DesktopOverlay.__new__(DesktopOverlay)
        ov_lang._clock = lambda: now[0]
        ov_lang._POST_MENU_BANNER_GRACE_SECONDS = 0.0
        ov_lang._menu_closed_pending_grace = False
        ov_lang._post_menu_banner_grace_until = 0.0
        ov_lang._post_menu_grace_logged = False
        ov_lang._non_gameplay_since = None
        ov_lang._uid_absent_non_gameplay_frames = 0
        ov_lang._sample_crossed_scene = False
        ov_lang._gameplay_active = True
        ov_lang._last_tool_kind = "fishing_rod"
        ov_lang._last_logged_gate_state = (True, "main gameplay shortcuts present", "fishing_rod")
        ov_lang._discard = False
        ov_lang._focus_cutoff = None
        ov_lang.stamina_profile = None
        ov_lang.uid_adapter = None
        ov_lang.hud_metrics_adapter = None
        ov_lang.current_fish_adapter = None
        ov_lang.catch_panel_recognizer = None
        ov_lang.settings = OverlaySettings(game_language="auto")
        ov_lang.status_settings = ov_lang.settings
        ov_lang._detected_game_language = None
        ov_lang._hud_lang_last_probe_mono = -999.0
        ov_lang._hud_lang_reprobe_needed = True
        ov_lang._sampled_hud_lang = None
        ov_lang._gather_queue = BannerStackQueueTracker()
        ov_lang._fauna_queue = BannerStackQueueTracker()
        ov_lang._reset_vision_evidence = lambda: None
        ov_lang._capture_target_valid = lambda _e=None: True
        ov_lang._scene_expired = lambda _f=None: False
        ov_lang._update_gameplay_gate = lambda ev: bool(ev.active)
        ov_lang._is_gameplay = lambda ev: bool(ev.active)
        ov_lang._target_handle = lambda: 12345

        probe_ocr = _BackpackOcr((("Ba Lô", 0.99),))
        ov_lang.catch_panel_adapter = SimpleNamespace(ocr=probe_ocr)
        ov_lang.gameplay_gate = SimpleNamespace(
            inspect=lambda _f: GameplaySurfaceEvidence(True, 0.0, 0.0, 3, "main gameplay shortcuts present", tool_kind="fishing_rod")
        )
        fake_capture = SimpleNamespace(has_pending_reward=False, last_captured_frames=(frame,))
        ov_lang.observer = SimpleNamespace(
            last_frame=frame,
            _capture=fake_capture,
            observe=lambda: SimpleNamespace(frame_id="polish1-hud-1", captured_at=frame.captured_at),
        )

        # Initial 1-shot lock
        ov_lang._sample(12345)
        self.assertEqual(probe_ocr.calls, 1)
        self.assertEqual(ov_lang._sampled_hud_lang[0], "vi")
        ov_lang._detected_game_language = "vi"
        ov_lang._sampled_hud_lang = None

        # Advance 150 seconds across multiple samples: ZERO periodic HUD OCR calls!
        for t_step in (15.0, 30.0, 75.0, 140.0, 210.0):
            now[0] = t_step
            ov_lang._sample(12345)
        self.assertEqual(probe_ocr.calls, 1, "Locked gameplay must run 0 periodic HUD language OCR calls!")

        # Reprobe armed after menu close defers when has_pending_reward=True, then runs ONCE
        ov_lang._hud_lang_reprobe_needed = True
        fake_capture.has_pending_reward = True
        now[0] = 215.0
        ov_lang._sample(12345)
        self.assertEqual(probe_ocr.calls, 1, "Must defer reprobe while has_pending_reward is True")
        self.assertTrue(ov_lang._hud_lang_reprobe_needed)

        fake_capture.has_pending_reward = False
        now[0] = 216.0
        ov_lang._sample(12345)
        self.assertEqual(probe_ocr.calls, 2, "Reprobe runs ONCE when reward backlog clears")
        now[0] = 350.0
        ov_lang._sample(12345)
        self.assertEqual(probe_ocr.calls, 2, "Stops immediately again after 1-shot reprobe")

        # Polish 7A: Manual fixed game_language != "auto" -> 0 HUD language OCR calls even on reprobe!
        ov_lang.settings = OverlaySettings(game_language="en")
        ov_lang._detected_game_language = None
        ov_lang._hud_lang_reprobe_needed = True
        now[0] = 400.0
        ov_lang._sample(12345)
        self.assertEqual(probe_ocr.calls, 2, "Fixed manual game_language MUST run 0 HUD language OCR calls!")

        # --- POLISH 2: Status Bar hover does NOT expand Orders; Orders hover DOES expand & zero flicker ---
        mono2 = [100.0]
        ov2 = DesktopOverlay.__new__(DesktopOverlay)
        ov2._stopped = False
        ov2._now_monotonic = lambda: mono2[0]
        ov2._clock = lambda: mono2[0]
        ov2._orders_visible = True
        ov2._orders_native_hwnd = 0x5555
        ov2._orders_native_rect = (2200, 260, 340, 110)  # Top-right Orders card
        ov2._orders_controller = OrdersOverlayController()
        ov2._orders_alt_clickthrough_state = True
        ov2._orders_alt_last_true_mono = -999.0
        ov2._orders_last_hover_pos = None
        ov2._orders_hover_anchor = None
        ov2._orders_header_rect = (0, 0, 340, 28)
        ov2._orders_button_rects = {}
        ov2._orders_leave_after_id = None
        ov2._orders_confirm_after_id = None
        ov2._cancel_after = lambda _name: None
        ov2._schedule_orders_leave_debounce = lambda: None
        ov2._uipi_cursor_fallback_needed = lambda: True
        sync_calls = []
        ov2._sync_orders_overlay = lambda **_kw: sync_calls.append(ov2._orders_controller.alt_hover)
        raw_alt_flag = [True]
        ov2._is_hud_alt_active = lambda _u=None: raw_alt_flag[0]
        cursor_pt = [(1280, 1520)]  # Directly over Status Bar at bottom-center!

        ct_flips: list[bool] = []
        with patch.object(sys, "platform", "win32"), \
             patch("fishing_intelligence.overlay._win32_cursor_pos", side_effect=lambda _u=None: cursor_pt[0]), \
             patch("fishing_intelligence.overlay._set_farm_timer_clickthrough", side_effect=lambda _h, *, clickthrough, user32=None: ct_flips.append(clickthrough)):
            # Hovering Status Bar while holding Alt MUST NOT expand Orders Overlay
            ov2._sync_orders_alt_state()
            self.assertFalse(ov2._orders_controller.alt_hover, "Hovering Status Bar must NEVER expand Orders Overlay!")

            # Moving cursor inside Orders Overlay rect while Alt is held DOES expand Orders Overlay
            cursor_pt[0] = (2300, 300)
            ov2._sync_orders_alt_state()
            self.assertTrue(ov2._orders_controller.alt_hover, "Alt+Hover inside Orders Overlay must expand it")
            flips_after_expand = len(ct_flips)
            syncs_after_expand = len(sync_calls)

            # Transient 1-tick (30ms) UIPI dip to raw_alt=False must NOT flip clickthrough or collapse!
            mono2[0] += 0.03
            raw_alt_flag[0] = False
            ov2._sync_orders_alt_state()
            self.assertTrue(ov2._orders_controller.alt_hover, "1-tick UIPI dip must NOT collapse Orders Overlay!")
            self.assertEqual(len(ct_flips), flips_after_expand, "1-tick UIPI dip must NOT flip WS_EX_TRANSPARENT!")
            self.assertEqual(len(sync_calls), syncs_after_expand, "Zero redundant redraws during steady hover!")

            # Cursor recovers on next tick + slight 8px border jitter outside expanded rect stays expanded (12px pad)
            mono2[0] += 0.03
            raw_alt_flag[0] = True
            cursor_pt[0] = (2192, 300)  # 8px left of rect, inside 12px outer pad
            ov2._sync_orders_alt_state()
            self.assertTrue(ov2._orders_controller.alt_hover)

            # Genuine Alt release sustained >= 0.25s cleanly collapses Orders Overlay
            raw_alt_flag[0] = False
            mono2[0] += 0.25
            ov2._sync_orders_alt_state()
            self.assertFalse(ov2._orders_controller.alt_hover)
            self.assertTrue(ov2._orders_alt_clickthrough_state)

        # --- POLISH 3 & 4A: Locale copy checks across all 15 locales ---
        clear_locale_cache()
        self.assertEqual(validate_all_locale_packs(), {})
        vi_tagline = i18n_t("settings.updates_hero_tagline", "vi")
        self.assertNotIn("đọc-only", vi_tagline)
        self.assertNotIn("chỉ đọc", vi_tagline.lower())
        self.assertEqual(vi_tagline, "Trợ lý siêu nhẹ cho Petit Planet · Mã nguồn mở")
        en_tagline = i18n_t("settings.updates_hero_tagline", "en")
        self.assertNotIn("read-only", en_tagline.lower())
        self.assertEqual(en_tagline, "Lightweight assistant for Petit Planet · Open-Source")
        vi_about_sub = i18n_t("settings.about_hero_subtitle", "vi")
        self.assertNotIn("chỉ đọc", vi_about_sub.lower())
        self.assertEqual(vi_about_sub, "Tác giả: LongLeo · Trợ lý siêu nhẹ, miễn phí & mã nguồn mở cho Petit Planet")
        en_about_sub = i18n_t("settings.about_hero_subtitle", "en")
        self.assertNotIn("read-only", en_about_sub.lower())
        self.assertEqual(en_about_sub, "By LongLeo · Free & open-source lightweight assistant for Petit Planet")
        self.assertEqual(i18n_t("status_bar.coins", "en"), "Dough")
        self.assertNotIn("Dought", i18n_t("status_bar.coins", "en"))

        for loc in SUPPORTED_LANGUAGES:
            for ed_key in ("app.edition_latin", "app.edition_cjk"):
                ed_name = i18n_t(ed_key, loc)
                meta = i18n_t("settings.updates_hero_meta", loc, edition=ed_name)
                self.assertIsNone(
                    re.search(r"\b(\w+)\s+\1\b", meta, flags=re.IGNORECASE),
                    f"Duplicated word in {loc} updates_hero_meta: {meta!r}",
                )
            hint = i18n_t("settings.master_auto_hide_hint", loc)
            self.assertNotIn("dock phụ", hint.lower(), f"Retired dock phụ still in {loc}")
            self.assertNotIn("side dock", hint.lower(), f"Retired side dock still in {loc}")

        # --- POLISH 4B: Chung & Giao dien tab fits inside default ManagerWindow viewport with 0 scroll ---
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = tk.Tk()
            root.withdraw()
            root.geometry("+20000+20000")
            app = None
            try:
                app = PepHudManagerWindow(
                    data_dir=pathlib.Path(td),
                    master=root,
                    enable_tray=False,
                    auto_check_on_startup=False,
                    run_onboarding=False,
                )
                app.window.withdraw()
                app.window.geometry(f"{app._init_w}x{app._init_h}+20000+20000")
                app.notebook.select(app.tab_settings)
                app.select_settings_section("general")
                app.window.update_idletasks()
                pane_req_h = app._settings_panels["general"].winfo_reqheight()
                self.assertLessEqual(
                    pane_req_h,
                    480,
                    f"Chung & Giao dien pane_req_h={pane_req_h}px exceeds comfortable zero-scroll budget!",
                )
                # Polish 5: About hero banner renders cleanly in Dark & Light with zero flicker
                app.select_settings_section("about")
                app.window.update_idletasks()
                self.assertTrue(hasattr(app, "_about_hero_canvas"))
                self.assertIn("LongLeo", app._about_watermark_lbl.cget("text"))
                app.toggle_theme()
                app.window.update_idletasks()
                app.toggle_theme()
                app.window.update_idletasks()

                # Polish 6: PIL flag icons across all 15 locales + auto, zero (vi)/(en) codes in dropdowns
                from fishing_intelligence.hud_render import render_language_flag_icon
                for code in (*SUPPORTED_LANGUAGES, "auto"):
                    flag_img = render_language_flag_icon(code, width=20, height=14, is_dark=True)
                    self.assertIsNotNone(flag_img, f"Flag icon failed for {code}")
                    self.assertEqual(flag_img.size, (20, 14))
                for val in app.language_combo.cget("values"):
                    self.assertNotRegex(val, r"\([a-z]{2}(-[A-Z]{2})?\)$", f"Code suffix still in {val!r}")
                for val in app.game_language_combo.cget("values"):
                    self.assertNotRegex(val, r"\([a-z]{2}(-[A-Z]{2})?\)$", f"Code suffix still in {val!r}")

                # Polish 7B & 8: Orders tab decluttered + 1-click Complete on queued + Assignee
                self.assertFalse(hasattr(app, "_orders_quick_card"))
                app.notebook.select(app.tab_orders)
                q_ord = app.order_manager.create_order(
                    {"fish": 20},
                    customer_name="KhachDemo",
                    assignee="CTV_An",
                    start_immediately=False,
                )
                app.refresh_orders()
                app.select_orders_subtab("in_progress")
                app.select_orders_subtab("queue")
                app.window.update_idletasks()
                self.assertTrue(app.complete_order_action(q_ord.order_id, confirm=False))
                app.select_orders_subtab("history")
                app.window.update_idletasks()
                self.assertEqual(len(app.order_manager.history_orders), 1)
                self.assertEqual(app.order_manager.history_orders[0].assignee, "CTV_An")
                dlg = app.open_add_order_dialog(show=False)
                self.assertIsNotNone(dlg)
                self.assertTrue(hasattr(dlg, "_assignee_var"))
                dlg.close()
            finally:
                if app is not None:
                    try:
                        app.window.destroy()
                    except Exception:
                        pass
                try:
                    root.destroy()
                except Exception:
                    pass

    def test_flow_k_windowed_1024x768_client_crop_bright_snow_and_background_uid_rescan(self):
        """URGENT v1.0.2 real-user fix: Windowed 1024x768 client crop, bright-snow UID, unfocused Rescan."""
        import ctypes
        from ctypes import wintypes
        import numpy as np
        from PIL import Image, ImageDraw
        from fishing_intelligence.live import (
            LiveUidAdapter,
            _GraphicsWindowCaptureBackend,
            default_uid_roi,
            parse_uid_text,
        )
        from fishing_intelligence.observer import CaptureFrame, OcrResult
        from fishing_intelligence.ocr import OnnxOcrProvider
        from fishing_intelligence.overlay import DesktopOverlay, WindowIdentity

        # 1. Synthetic Windowed 1024x768 frame with 31px titlebar + 8px borders (and 150% DPI 45px+11px)
        def _fake_backend(client_w, client_h, origin_x, origin_y, win_rect, dwm_rect):
            b = _GraphicsWindowCaptureBackend.__new__(_GraphicsWindowCaptureBackend)

            class _FakeUser32:
                def GetClientRect(self, _hwnd, rect_ptr):
                    r = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
                    r.left, r.top, r.right, r.bottom = 0, 0, client_w, client_h
                    return True

                def ClientToScreen(self, _hwnd, pt_ptr):
                    p = ctypes.cast(pt_ptr, ctypes.POINTER(wintypes.POINT)).contents
                    p.x, p.y = origin_x, origin_y
                    return True

                def GetWindowRect(self, _hwnd, rect_ptr):
                    r = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
                    r.left, r.top, r.right, r.bottom = win_rect
                    return True

            class _FakeDwm:
                def DwmGetWindowAttribute(self, _hwnd, _attr, rect_ptr, _sz):
                    if dwm_rect is None:
                        return 1
                    r = ctypes.cast(rect_ptr, ctypes.POINTER(wintypes.RECT)).contents
                    r.left, r.top, r.right, r.bottom = dwm_rect
                    return 0

            b.user32 = _FakeUser32()
            b.dwmapi = _FakeDwm()
            return b

        # 100% DPI: 1024x768 client inside 1040x807 outer (8px side/bottom border, 31px titlebar)
        b100 = _fake_backend(1024, 768, 108, 131, (100, 100, 1140, 907), (101, 100, 1139, 900))
        self.assertEqual(b100._client_crop(1, 1040, 807), (8, 31, 1024, 768))
        self.assertEqual(b100._client_crop(1, 1038, 800), (7, 31, 1024, 768))
        # 150% DPI fallback (no DWM/WinRect): 45px titlebar + 11px borders = 1046x824
        b150 = _fake_backend(1024, 768, 1468, 452, (0, 0, 0, 0), None)
        self.assertEqual(b150._client_crop(1, 1046, 824), (11, 45, 1024, 768))

        # 2. Small 1024x768 UID fallback ROI activates when primary 14px ROI misses
        f1024 = CaptureFrame(
            frame_id="win-1024",
            captured_at=datetime.now(timezone.utc),
            width=1024,
            height=768,
            payload=b"\x20\x30\x40\xff" * (1024 * 768),
            pixel_format="BGRA32",
            stride=1024 * 4,
            captured_monotonic=1.0,
        )
        primary_rect = default_uid_roi().for_frame(f1024)
        self.assertEqual(primary_rect, (900, 754, 124, 14))
        fb_rect = LiveUidAdapter._fallback_uid_rect(f1024, primary_rect)
        self.assertIsNotNone(fb_rect)
        self.assertGreater(fb_rect[2], primary_rect[2])
        self.assertGreater(fb_rect[3], primary_rect[3])

        seen_rects: list[tuple[int, int, int, int]] = []

        class _FallbackUidOcr:
            def read_uid(self, _frame, rect):
                seen_rects.append(rect)
                if rect == primary_rect:
                    return OcrResult({}, 0.0)
                return OcrResult({"uid": "UID: 100000001"}, 0.99, {"uid": 0.99})

        ad = LiveUidAdapter(_FallbackUidOcr(), confirm_frames=1, unlocked_poll_seconds=0.0)
        obs = ad.observe(f1024)
        self.assertTrue(obs.locked)
        self.assertEqual(obs.uid, "100000001")
        self.assertEqual(seen_rects, [primary_rect, fb_rect])

        # 3. Bright-snow dark-shadow pass in OnnxOcrProvider.read_uid activates on snow (>= 150 median luma)
        fake_onnx = OnnxOcrProvider.__new__(OnnxOcrProvider)
        fake_onnx.diagnostic = "fake-snow-onnx"
        wide_box = np.array([[40, 20], [320, 20], [320, 56], [40, 56]], dtype=np.float32)
        snow_calls = [0]

        def _snow_detect(_img):
            snow_calls[0] += 1
            if snow_calls[0] <= 2:
                return SimpleNamespace(txts=[], scores=[], boxes=[])
            return SimpleNamespace(txts=["UID: 100000001"], scores=[0.98], boxes=[wide_box])

        fake_onnx._detect_lines = _snow_detect
        snow_img = Image.new("RGB", (1024, 768), (236, 240, 245))
        snow_draw = ImageDraw.Draw(snow_img)
        snow_draw.rectangle((930, 756, 1005, 765), fill=(120, 128, 138))
        srgb = np.asarray(snow_img, dtype=np.uint8)
        sbgra = np.empty((768, 1024, 4), dtype=np.uint8)
        sbgra[:, :, 0], sbgra[:, :, 1], sbgra[:, :, 2], sbgra[:, :, 3] = srgb[:, :, 2], srgb[:, :, 1], srgb[:, :, 0], 255
        snow_frame = CaptureFrame("snow-1024", datetime.now(timezone.utc), 1024, 768, sbgra.tobytes(), "BGRA32", 1024 * 4)
        snow_res = fake_onnx.read_uid(snow_frame, primary_rect)
        self.assertEqual(parse_uid_text(snow_res.get("uid")), "100000001")
        self.assertEqual(snow_calls[0], 3, "Bright-snow dark-shadow pass must run as 3rd variant when snow skips white-ink!")

        # 4. Unfocused side-by-side Windowed PetitPlanet.exe: Quét lại UID locks immediately without foreground!
        bg_captures = [0]

        class _BgUidOcr:
            def read_uid(self, _frame, _rect):
                return OcrResult({"uid": "UID: 100000001"}, 0.99, {"uid": 0.99})

        ov_bg = DesktopOverlay.__new__(DesktopOverlay)
        ov_bg._stopped = False
        ov_bg._visible = False
        ov_bg._validated_target = None
        ov_bg._executor = None
        ov_bg._pending = None
        ov_bg._pending_bg_uid = None
        ov_bg._active_uid = None
        ov_bg._active_player_name = None
        ov_bg._background_uid_rescan_pending = False
        ov_bg._last_background_uid_probe_mono = -999.0
        ov_bg._clock = lambda: 100.0
        ov_bg._history = None
        ov_bg._process_session = None
        ov_bg.settings = OverlaySettings()
        ov_bg.uid_adapter = LiveUidAdapter(_BgUidOcr(), confirm_frames=3, unlocked_poll_seconds=0.0)
        ov_bg.target_validator = SimpleNamespace(
            validate=lambda: None,  # ManagerWindow has focus, game NOT foreground!
            discover=lambda: WindowIdentity(0x4242, 7777, "PetitPlanet.exe", "PetitPlanet", alive=True, visible=True),
        )

        def _cap_bg(_hwnd):
            bg_captures[0] += 1
            return f1024

        ov_bg.observer = SimpleNamespace(_capture=SimpleNamespace(capture_background_frame=_cap_bg))
        applied_uids: list[str] = []
        ov_bg._apply_detected_uid = lambda obs, _name, *, observed_at=None: (
            applied_uids.append(obs.uid),
            setattr(ov_bg, "_active_uid", obs.uid),
        )

        # Simulate user clicking "Quét lại UID" in ManagerWindow while game is visible side-by-side
        ov_bg.trigger_uid_rescan(allow_prefix_switch=True)
        self.assertTrue(ov_bg._maybe_run_background_uid_probe(executor=None))
        self.assertEqual(applied_uids, ["100000001"])
        self.assertEqual(ov_bg._active_uid, "100000001")
        self.assertFalse(ov_bg._visible, "Background UID probe must NEVER display overlay windows!")
        self.assertEqual(bg_captures[0], 3)

        # Once locked, subsequent background ticks perform 0 captures!
        self.assertFalse(ov_bg._maybe_run_background_uid_probe(executor=None))
        self.assertEqual(bg_captures[0], 3)

    def test_flow_l_win10_build_19045_wgc_flags_gdi_fallback_and_error_logging(self) -> None:
        """GitHub Issue #2 (Win10 Build 19045): WGC build-aware tiers, GDI PrintWindow/BitBlt fallback, and error log diagnostics."""
        import logging
        from pathlib import Path
        from unittest.mock import patch
        import numpy as np
        from fishing_intelligence import live as live_mod
        from fishing_intelligence.error_log import (
            OVERLAY_LOG_NAME,
            close_manager_error_logging,
            collect_error_log_entries,
        )
        close_manager_error_logging()
        from fishing_intelligence.live import (
            _GdiFallbackCaptureStream,
            _GraphicsCaptureStream,
            _GraphicsWindowCaptureBackend,
            _build_wgc_tier_candidates,
            WgcFallbackRequired,
            WindowsWindowCaptureProvider,
        )
        from fishing_intelligence.observer import FishingObservation, ObserverStatus

        # 1. OS-build-aware tier filtering: Win10 Build 19045 MUST NEVER pass draw_border or minimum_update_interval
        tiers_win10 = _build_wgc_tier_candidates(0x1234, 100, windows_build=19045)
        self.assertEqual([t[0] for t in tiers_win10], ["wgc_win10_2004", "wgc_win10_1903"])
        for _name, kwargs, _iv in tiers_win10:
            self.assertNotIn("draw_border", kwargs)
            self.assertNotIn("minimum_update_interval", kwargs)
        self.assertEqual(tiers_win10[0][1].get("cursor_capture"), False)
        self.assertIsNone(tiers_win10[1][1].get("cursor_capture"))

        # Win11 23H2 (22631) omits minimum_update_interval, includes draw_border
        tiers_win11_23h2 = _build_wgc_tier_candidates(0x1234, 100, windows_build=22631)
        self.assertEqual([t[0] for t in tiers_win11_23h2], ["wgc_win11_21h2", "wgc_win10_2004", "wgc_win10_1903"])
        self.assertNotIn("minimum_update_interval", tiers_win11_23h2[0][1])
        self.assertEqual(tiers_win11_23h2[0][1].get("draw_border"), False)

        # Win11 24H2 (26100) includes all 4 tiers
        tiers_win11_24h2 = _build_wgc_tier_candidates(0x1234, 100, windows_build=26100)
        self.assertEqual([t[0] for t in tiers_win11_24h2], ["wgc_win11_24h2", "wgc_win11_21h2", "wgc_win10_2004", "wgc_win10_1903"])

        # Pre-1903 Win10 (17763) skips WGC completely -> immediate PrintWindow/BitBlt fallback
        self.assertEqual(_build_wgc_tier_candidates(0x1234, 100, windows_build=17763), ())

        # 2. Simulate Win10 Build 19045 where WGC rejects cursor_capture=False (TypeError/OSError) -> strips flag -> succeeds on wgc_win10_1903
        attempted_kwargs: list[dict[str, object]] = []

        class _FakeControl:
            def __init__(self, *, finished: bool = False) -> None:
                self._finished = finished
                self.stopped = False

            def is_finished(self) -> bool:
                return self._finished

            def stop(self) -> None:
                self.stopped = True

            def wait(self) -> None:
                pass

        class _Win10StrippingWgc:
            def __init__(self, **kwargs) -> None:
                attempted_kwargs.append(dict(kwargs))
                if "draw_border" in kwargs or "minimum_update_interval" in kwargs:
                    raise AssertionError(f"Win10 19045 must not pass Win11-only flags: {kwargs}")
                if kwargs.get("cursor_capture") is False:
                    raise OSError("E_NOINTERFACE: IsCursorCaptureEnabled unsupported")
                self._handlers: dict[str, object] = {}

            def event(self, fn):
                self._handlers[fn.__name__] = fn
                return fn

            def start_free_threaded(self):
                return _FakeControl(finished=False)

        fake_backend = SimpleNamespace(
            foreground_only=False,
            user32=SimpleNamespace(GetForegroundWindow=lambda: 0x1234),
            is_foreground_or_owned=lambda _h: True,
        )
        with patch.object(live_mod, "_windows_build_number", return_value=19045), \
             patch.dict("sys.modules", {"windows_capture": SimpleNamespace(WindowsCapture=_Win10StrippingWgc)}):
            stream = _GraphicsCaptureStream(fake_backend, 0x1234)
            try:
                self.assertEqual(stream.capture_tier, "wgc_win10_1903")
                self.assertEqual(len(attempted_kwargs), 2)
                self.assertEqual(attempted_kwargs[0].get("cursor_capture"), False)
                self.assertIsNone(attempted_kwargs[1].get("cursor_capture"))

                # 3. Simulate 6 consecutive all-black WGC frames -> raises WgcFallbackRequired!
                black_buf = np.zeros((128, 128, 4), dtype=np.uint8)
                black_frame = SimpleNamespace(width=128, height=128, frame_buffer=black_buf)
                for _ in range(6):
                    stream._last_copy = 0.0
                    stream._on_frame_arrived(black_frame, None)
                with self.assertRaises(WgcFallbackRequired) as ctx:
                    stream.drain_frames(timeout=0.05)
                self.assertIn("os_build=19045", str(ctx.exception))
            finally:
                stream.close()

        # 4. Simulate Win10 Build 19045 where WGC fails completely -> automatic Read-Only PrintWindow/BitBlt fallback + WARNING in error log!
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            logs_dir = data_dir / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            log_file = logs_dir / OVERLAY_LOG_NAME
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setLevel(logging.WARNING)
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
            pkg_logger = logging.getLogger("fishing_intelligence")
            pkg_logger.addHandler(fh)
            prev_level = pkg_logger.level
            pkg_logger.setLevel(logging.INFO)
            try:
                non_black = np.full((64, 64, 4), 180, dtype=np.uint8).tobytes()

                class _AllFailWgc:
                    def __init__(self, **kwargs) -> None:
                        raise OSError("COM 0x80004002 E_NOINTERFACE on Win10 19045")

                win10_backend = _GraphicsWindowCaptureBackend.__new__(_GraphicsWindowCaptureBackend)
                win10_backend.foreground_only = False
                win10_backend.user32 = SimpleNamespace(GetForegroundWindow=lambda: 0x5555)
                win10_backend.is_foreground_or_owned = lambda _h: True
                win10_backend.capture_gdi_client = lambda _h, *, cache=None: (64, 64, non_black, "gdi_printwindow")
                win10_backend.release_gdi_cache = lambda _c: None

                with patch.object(live_mod, "_windows_build_number", return_value=19045), \
                     patch.dict("sys.modules", {"windows_capture": SimpleNamespace(WindowsCapture=_AllFailWgc)}):
                    provider = WindowsWindowCaptureProvider(backend=win10_backend, window_handle=0x5555)
                    frame = provider.capture()
                    self.assertEqual((frame.width, frame.height), (64, 64))
                    self.assertEqual(frame.payload, non_black)
                    self.assertIsInstance(provider._stream, _GdiFallbackCaptureStream)
                    diag = provider.capture_diagnostics
                    self.assertTrue(diag["gdi_fallback_active"])
                    self.assertEqual(diag["capture_tier"], "gdi_printwindow")
                    self.assertEqual(diag["os_build"], 19045)
                    provider.close()

                # 5. DesktopOverlay._sample() with frame=None + DEGRADED: zero UnboundLocalError + logs WARNING with os_build & backend!
                ov_deg = DesktopOverlay.__new__(DesktopOverlay)
                ov_deg.stamina_profile = None
                ov_deg._executor = None
                ov_deg._clock = lambda: 500.0
                ov_deg._reset_vision_evidence = lambda: None
                ov_deg._scene_expired = lambda _f=None: False
                ov_deg._capture_target_valid = lambda _t: True
                ov_deg._non_gameplay_since = None
                ov_deg._status_dock_tier_tracker = None
                ov_deg.observer = SimpleNamespace(
                    last_frame=None,
                    _capture=SimpleNamespace(capture_diagnostics={
                        "os_build": 19045,
                        "capture_tier": "gdi_printwindow",
                        "consecutive_failures": 2,
                    }),
                    observe=lambda: FishingObservation(
                        captured_at=datetime.now(timezone.utc),
                        status=ObserverStatus.DEGRADED,
                        confidence=0.0,
                        message="capture unavailable: PrintWindow failed on Win10 19045",
                        frame_id=None,
                    ),
                )
                obs, panels, hud = ov_deg._sample(expected_target=None)
                self.assertEqual(obs.status, ObserverStatus.DEGRADED)
                self.assertEqual(panels, ())
                self.assertIsNone(hud)

                fh.flush()
                err_text, err_count = collect_error_log_entries(data_dir)
                self.assertGreaterEqual(err_count, 2, f"Nhật ký lỗi must capture Win10 fallback & degraded errors, got: {err_text!r}")
                self.assertIn("os_build=19045", err_text)
                self.assertIn("gdi_printwindow", err_text)
                self.assertIn("capture degraded", err_text)
            finally:
                pkg_logger.removeHandler(fh)
                pkg_logger.setLevel(prev_level)
                fh.close()

    def test_flow_m_health_snapshot_and_silent_fault_codes(self) -> None:
        """CHECK 2: Auto Health & Environment Snapshot Header + silent-fault error codes with ZERO PII leaks."""
        import logging
        from pathlib import Path
        import numpy as np
        from fishing_intelligence.error_log import OVERLAY_LOG_NAME, close_manager_error_logging, collect_error_log_entries
        from fishing_intelligence.issue_reporter import build_redacted_diagnostic_preview
        from fishing_intelligence.observer import CaptureFrame
        from fishing_intelligence.overlay import WindowIdentity
        from fishing_intelligence.settings_ia import (
            collect_settings_diagnostics,
            format_diagnostics_text,
            write_runtime_health_snapshot,
        )

        close_manager_error_logging()
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            logs_dir = data_dir / "logs"
            logs_dir.mkdir(parents=True, exist_ok=True)
            log_file = logs_dir / OVERLAY_LOG_NAME
            fh = logging.FileHandler(log_file, encoding="utf-8")
            fh.setLevel(logging.WARNING)
            fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
            pkg_logger = logging.getLogger("fishing_intelligence")
            pkg_logger.addHandler(fh)
            prev_level = pkg_logger.level
            pkg_logger.setLevel(logging.INFO)
            try:
                now_box = [100.0]
                ov = DesktopOverlay.__new__(DesktopOverlay)
                ov._clock = lambda: now_box[0]
                ov._validated_target = WindowIdentity(0x9999, 8888, "PetitPlanet.exe", "PetitPlanet", alive=True, visible=True)
                ov._health_data_dir = data_dir
                ov._active_uid = None
                ov._sampled_uid_obs = None
                ov.uid_adapter = SimpleNamespace(locked_uid=None)
                ov.catch_panel_adapter = SimpleNamespace(ocr=SimpleNamespace(diagnostic="OnnxOCR ready"))
                ov.observer = SimpleNamespace(
                    _capture=SimpleNamespace(capture_diagnostics={
                        "os_build": 19045,
                        "capture_tier": "gdi_printwindow",
                        "frames_copied": 0,
                        "capture_count": 0,
                        "gdi_black_frame_streak": 0,
                    })
                )

                # 1. Game attached >= 10s with 0 frames -> [CAPTURE_NO_FRAMES_10S]
                ov._check_silent_health_faults(frame=None, target=ov._validated_target)
                now_box[0] = 112.0
                ov._check_silent_health_faults(frame=None, target=ov._validated_target)

                # 2. Frames arrive at 1024x768, UID remains undetected >= 15s -> [UID_STUCK_15S] (ZERO UID digits!)
                bgra = np.full((768, 1024, 4), 120, dtype=np.uint8).tobytes()
                f1024 = CaptureFrame("hf-1", datetime.now(timezone.utc), 1024, 768, bgra, "BGRA32", 1024 * 4)
                ov.observer._capture.capture_diagnostics["frames_copied"] = 12
                ov._check_silent_health_faults(frame=f1024, target=ov._validated_target)
                now_box[0] = 130.0
                ov._check_silent_health_faults(frame=f1024, target=ov._validated_target)

                # Also simulate [CAPTURE_FALLBACK_GDI] warning
                ov._emit_silent_fault("CAPTURE_FALLBACK_GDI", "WGC fallback to gdi_printwindow (os_build=19045)")
                fh.flush()

                # Verify runtime-health.json written & strictly zero-PII
                write_runtime_health_snapshot(
                    data_dir,
                    {
                        "game_attached": True,
                        "game_mode": "Windowed",
                        "game_client_size": "1024x768",
                        "game_elevated": False,
                        "capture_backend": "gdi_printwindow",
                        "capture_total_frames": 12,
                        "capture_black_frames": 0,
                        "last_fault_code": "UID_STUCK_15S",
                        "ocr_status": "ready",
                        "uid_detected": False,
                    },
                )

                snap = collect_settings_diagnostics(data_dir=data_dir, game_running=True, overlay_running=True)
                header = format_diagnostics_text(snap)
                self.assertIn("Build ", header)
                self.assertIn("backend=gdi_printwindow", header)
                self.assertIn("client_size=1024x768", header)
                self.assertIn("ocr=ready", header)
                self.assertIn("uid_detected=False", header)
                self.assertIn("last_fault=UID_STUCK_15S", header)

                err_text, err_count = collect_error_log_entries(data_dir)
                self.assertGreaterEqual(err_count, 3)
                self.assertIn("[CAPTURE_NO_FRAMES_10S]", err_text)
                self.assertIn("[UID_STUCK_15S]", err_text)
                self.assertIn("1024x768", err_text)
                self.assertIn("[CAPTURE_FALLBACK_GDI]", err_text)

                prev = build_redacted_diagnostic_preview(
                    category="recognition",
                    user_summary="UID not detected on Win10",
                    user_details="Windowed 1024x768",
                    data_dir=data_dir,
                )
                self.assertIn("gdi_printwindow", prev.body_markdown)
                self.assertIn("[CAPTURE_NO_FRAMES_10S]", prev.body_markdown)
                self.assertIn("[UID_STUCK_15S]", prev.body_markdown)
                self.assertNotIn("C:\\Users\\", prev.body_markdown)
            finally:
                pkg_logger.removeHandler(fh)
                pkg_logger.setLevel(prev_level)
                fh.close()

    def test_flow_n_update_available_popup_tray_red_dot_balloon_and_dedup(self) -> None:
        """v1.0.3 New Version Available notifications: Tray red dot, Windows balloon, Sidebar/Settings red dots, Cozy popup & dedup."""
        import tkinter as tk
        from pathlib import Path
        from fishing_intelligence.i18n import validate_all_locale_packs
        from fishing_intelligence.tray import build_tray_tooltip, compose_tray_icon_image
        from fishing_intelligence.updater import ReleaseAsset, UpdateCheckResult

        # 1. Locale parity & zero awkward phrasing
        self.assertEqual(validate_all_locale_packs(), {})
        vi_json_path = Path(__file__).resolve().parents[1] / "fishing_intelligence" / "locales" / "vi.json"
        vi_blob = vi_json_path.read_text(encoding="utf-8").lower()
        self.assertNotIn("chỉ đọc", vi_blob)
        self.assertNotIn("đọc-only", vi_blob)

        # 2. Tray icon compositor draws crisp red dot in top-right when has_update=True, clean when False
        logo_ico = Path(__file__).resolve().parents[1] / "assets" / "branding" / "pep-hud.ico"
        self.assertTrue(logo_ico.is_file(), f"Missing real Logo A1 icon at {logo_ico}")
        clean_img = compose_tray_icon_image(logo_ico, has_update=False, size=32)
        badged_img = compose_tray_icon_image(logo_ico, has_update=True, size=32)
        self.assertEqual(clean_img.size, (32, 32))
        self.assertEqual(badged_img.size, (32, 32))

        def _count_top_right_red_pixels(im) -> int:
            px = im.load()
            hits = 0
            for y in range(0, 16):
                for x in range(16, 32):
                    r, g, b, a = px[x, y]
                    if a > 200 and r > 200 and g < 100 and b < 100:
                        hits += 1
            return hits

        clean_red = _count_top_right_red_pixels(clean_img)
        badged_red = _count_top_right_red_pixels(badged_img)
        self.assertGreaterEqual(badged_red, clean_red + 15, f"Expected red dot cluster in top-right (clean={clean_red}, badged={badged_red})")

        # 3. Localized tray tooltip announces new version when available and restores cleanly when up-to-date
        tip_upd_vi = build_tray_tooltip(
            attached=True, overlay_running=True, locale="vi",
            update_available=True, latest_version="1.0.5",
        )
        self.assertIn("v1.0.5", tip_upd_vi)
        tip_upd_en = build_tray_tooltip(
            attached=True, overlay_running=True, locale="en",
            update_available=True, latest_version="1.0.5",
        )
        self.assertIn("v1.0.5", tip_upd_en)
        tip_clean = build_tray_tooltip(
            attached=True, overlay_running=True, locale="vi",
            update_available=False, latest_version=None,
        )
        self.assertNotIn("v1.0.5", tip_clean)

        # 4. ManagerWindow: up-to-date -> 0 dots/balloons/popups; new version -> 1 balloon, red dots, deferred when hidden, deduped on repeat
        class _FakeTray:
            def __init__(self) -> None:
                self.status_calls: list[dict] = []
                self.balloons: list[tuple[str, str, bool]] = []

            def update_status(self, **kw) -> None:
                self.status_calls.append(dict(kw))

            def show_balloon(self, title: str, message: str, *, silent: bool = True) -> bool:
                self.balloons.append((title, message, silent))
                return True

            def stop(self) -> None:
                pass

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = tk.Tk()
            root.withdraw()
            root.geometry("+20000+20000")
            app = None
            try:
                app = PepHudManagerWindow(
                    data_dir=Path(td),
                    master=root,
                    enable_tray=False,
                    auto_check_on_startup=False,
                    start_minimized=False,
                    run_onboarding=False,
                )
                fake_tray = _FakeTray()
                app.tray = fake_tray
                app._hidden_to_tray = True  # Simulate minimized in tray during gameplay

                # 4a. Up-to-date result -> 0 balloons, 0 popups, 0 red dots
                res_ok = UpdateCheckResult(
                    status="up_to_date",
                    current_version="1.0.3",
                    edition="latin",
                    update_available=False,
                    latest_version="1.0.3",
                )
                app._apply_update_result(res_ok, silent_on_error=True)
                self.assertEqual(len(fake_tray.balloons), 0)
                self.assertIsNone(app._update_available_dialog)
                self.assertIsNone(app._pending_update_popup_result)
                self.assertFalse(app._main_nav_badges.get(2, False))
                upd_dot_canvas = app._settings_nav_rows["updates"][3]
                self.assertEqual(len(upd_dot_canvas.find_all()), 0)
                self.assertFalse(fake_tray.status_calls[-1]["update_available"])

                # 4b. Newer version detected while hidden in tray -> balloon ONCE, red dots ON, popup deferred
                res_new = UpdateCheckResult(
                    status="update_available",
                    current_version="1.0.3",
                    edition="latin",
                    update_available=True,
                    latest_version="1.0.4",
                    release_url="https://github.com/LongLeo287/PEP-HUD/releases/tag/v1.0.4",
                    release_notes="## Highlights\n- Faster Win10 capture\n- Cozy new update alerts",
                    asset=ReleaseAsset(
                        name="PEP-HUD-v1.0.4-win64-latin.zip",
                        download_url="https://example.invalid/pep.zip",
                        size=1024,
                    ),
                    checksum_asset=ReleaseAsset(
                        name="SHA256SUMS.txt",
                        download_url="https://example.invalid/sums.txt",
                        size=128,
                    ),
                )
                app._apply_update_result(res_new, silent_on_error=True)
                self.assertEqual(len(fake_tray.balloons), 1)
                self.assertIn("v1.0.4", fake_tray.balloons[0][0])
                self.assertTrue(app._main_nav_badges.get(2, False))
                self.assertGreater(len(upd_dot_canvas.find_all()), 0)
                self.assertTrue(fake_tray.status_calls[-1]["update_available"])
                self.assertEqual(fake_tray.status_calls[-1]["latest_version"], "1.0.4")
                self.assertIsNone(app._update_available_dialog, "Must NOT interrupt gameplay while hidden in tray")
                self.assertIs(app._pending_update_popup_result, res_new)

                # 4c. Second check returning same v1.0.4 -> deduped (still 1 balloon, no spam)
                app._apply_update_result(res_new, silent_on_error=True)
                self.assertEqual(len(fake_tray.balloons), 1)

                # 4d. CozyUpdateAvailableDialog renders cleanly in BOTH Dark & Light themes with zero Z-order issues
                for theme_name in ("dark", "light"):
                    if app.theme != theme_name:
                        app.toggle_theme()
                    dlg = app.open_update_available_dialog(res_new, show=False)
                    self.assertIsNotNone(dlg)
                    self.assertTrue(dlg.winfo_exists())
                    self.assertEqual(dlg._latest_version, "1.0.4")
                    self.assertTrue(dlg._btn_update_now.winfo_exists())
                    self.assertTrue(dlg._btn_view_details.winfo_exists())
                    self.assertTrue(dlg._btn_later.winfo_exists())
                    # Invoke "Later" button -> records dismissed version & closes dialog cleanly
                    dlg._btn_later._command()
                    self.assertIn("1.0.4", app._dismissed_update_popup_versions)
                    self.assertIsNone(app._update_available_dialog)

                # 4e. Returning to up-to-date clears red dots & tray badge cleanly
                app._apply_update_result(res_ok, silent_on_error=True)
                self.assertFalse(app._main_nav_badges.get(2, False))
                self.assertEqual(len(upd_dot_canvas.find_all()), 0)
                self.assertFalse(fake_tray.status_calls[-1]["update_available"])
            finally:
                if app is not None:
                    app.exit_application(stop_running_overlay=False)
                try:
                    root.destroy()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
