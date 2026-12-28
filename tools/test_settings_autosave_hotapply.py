# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""End-to-end regression suite for instant auto-save & live hot-apply of EVERY setting control."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fishing_intelligence.hotkeys import (
    DEFAULT_HOTKEY_BINDINGS,
    GlobalHotkeyManager,
    HOTKEY_ACTION_RESCAN_UID_LANG,
    HOTKEY_ACTION_TOGGLE_OVERLAY,
    HOTKEY_ACTION_TOGGLE_STREAMER,
)
from fishing_intelligence.hud_presets import (
    HUD_PRESET_FULL,
    HUD_PRESET_LIVESTREAM,
    HUD_PRESET_MINIMAL,
    HUD_PRESET_ORDERS_GRIND,
)
from fishing_intelligence.hud_render import Win32LayeredSurface
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.overlay import (
    DesktopOverlay,
    OverlayLayout,
    OverlayViewModel,
    Rect,
)
from fishing_intelligence.overlay_settings import (
    OverlaySettings,
    OverlaySettingsStore,
    StatusBarSettingsStore,
    _atomic_write_bytes,
    settings_file_signature,
)
from fishing_intelligence.observer import FishingObservation, ObserverStatus


class _StubCanvas:
    def __init__(self) -> None:
        self.configured: list[dict] = []
        self.deleted: list[str] = []

    def configure(self, **kw) -> None:
        self.configured.append(kw)

    def delete(self, tag: str) -> None:
        self.deleted.append(tag)


class _StubRoot:
    def __init__(self) -> None:
        self.withdrawn = 0
        self.deiconified = 0
        self.geometries: list[str] = []
        self.alphas: list[float] = []
        self._after_seq = 0
        self.cancelled: list[int] = []

    def withdraw(self) -> None:
        self.withdrawn += 1

    def deiconify(self) -> None:
        self.deiconified += 1

    def winfo_ismapped(self) -> bool:
        return self.deiconified > self.withdrawn

    def geometry(self, spec: str) -> None:
        self.geometries.append(spec)

    def attributes(self, name: str, value=None):
        if name == "-alpha" and value is not None:
            self.alphas.append(float(value))
        return value

    def after(self, _ms: int, _cb):
        self._after_seq += 1
        return self._after_seq

    def after_cancel(self, aid) -> None:
        self.cancelled.append(aid)


class _StubLayeredSurface:
    def __init__(self) -> None:
        self.ready = True
        self.size = (320, 48)
        self._content_key: object = "initial_key"
        self.invalidations = 0
        self.commits: list[tuple[int, int, int, float, object]] = []
        self.transforms: list[tuple[int, int, int, float]] = []

    def invalidate(self) -> None:
        self._content_key = None
        self.invalidations += 1

    def commit(self, hwnd, image, x, y, *, alpha=1.0, content_key=None) -> bool:
        self._content_key = content_key
        self.commits.append((int(hwnd), int(x), int(y), float(alpha), content_key))
        return True

    def update_transform(self, hwnd, x, y, *, alpha=1.0) -> bool:
        self.transforms.append((int(hwnd), int(x), int(y), float(alpha)))
        return True


def _make_stub_overlay(tmp_dir: Path, *, clock_val: list[float] | None = None) -> tuple[DesktopOverlay, dict]:
    """Create a headless DesktopOverlay stub wired to real OverlaySettingsStore & StatusBarSettingsStore."""
    ov_path = tmp_dir / "overlay-settings.json"
    st_path = tmp_dir / "status-bar-settings.json"
    ov_store = OverlaySettingsStore(ov_path)
    st_store = StatusBarSettingsStore(st_path)
    ov_cfg = ov_store.save(OverlaySettings())
    st_cfg = st_store.save(st_store.load())

    now_ref = clock_val if clock_val is not None else [1000.0]

    overlay = object.__new__(DesktopOverlay)
    overlay._clock = lambda: now_ref[0]
    overlay._stopped = False
    overlay.settings = ov_cfg
    overlay.status_settings = st_cfg
    overlay._settings_store = ov_store
    overlay._status_settings_store = st_store
    overlay._next_settings_check = 0.0
    overlay._last_settings_stamp = {
        ov_path: settings_file_signature(ov_path),
        st_path: settings_file_signature(st_path),
    }
    overlay.root = _StubRoot()
    overlay.status_root = _StubRoot()
    overlay._canvas = _StubCanvas()
    overlay._status_canvas = _StubCanvas()
    overlay._uid_mask_root = _StubRoot()
    overlay._orders_root = _StubRoot()
    overlay._watermark_root = _StubRoot()
    overlay._native_hwnd = 0x1001
    overlay._status_native_hwnd = 0x1002
    overlay._farm_timer_native_hwnd = 0x1003
    overlay._farm_timer_hint_native_hwnd = 0x1004
    overlay._watermark_native_hwnd = 0x1005
    overlay._orders_native_hwnd = 0x1006
    overlay._uid_mask_native_hwnd = 0x1007
    overlay._visible = True
    overlay._status_visible = True
    overlay._status_content_size = (320, 48)
    overlay._card_available = True
    overlay._card_native_rect = (1200, 200, 260, 64)
    overlay._status_native_rect = (700, 980, 320, 48)
    overlay._status_per_pixel_active = True
    overlay._activity_per_pixel_active = True
    overlay._status_layered_surface = _StubLayeredSurface()
    overlay._activity_layered_surface = _StubLayeredSurface()
    overlay._orders_layered_surface = _StubLayeredSurface()
    overlay._watermark_layered_surface = _StubLayeredSurface()
    overlay._uid_mask_layered_surface = _StubLayeredSurface()
    overlay._farm_timer_layered_surface = _StubLayeredSurface()
    overlay._farm_timer_hint_layered_surface = _StubLayeredSurface()
    overlay._hotkey_overlay_hidden = False
    overlay._activity_idle_hidden = False
    overlay._activity_anim = None
    overlay._activity_anim_after_id = None
    overlay._status_fade_anim = None
    overlay._status_fade_after_id = None
    overlay._status_slide_anim = None
    overlay._status_slide_after_id = None
    overlay._row3_anim = None
    overlay._row3_anim_after_id = None
    overlay._row3_anim_progress = 1.0
    overlay._row3_target_progress = 1.0
    overlay._row3_motion_initialized = True
    overlay._row2_auto_hidden = False
    overlay._row2_auto_hide_active_val = 0
    overlay._row2_last_activity_at = None
    overlay._row3_auto_hidden = False
    overlay._row3_auto_hide_active_val = 0
    overlay._row3_last_activity_at = None
    overlay._status_idle_collapsed = False
    overlay._status_idle_auto_hide_active_val = 0
    overlay._status_idle_last_activity_at = None
    overlay._orders_idle_hidden = False
    overlay._orders_idle_active_val = 0
    overlay._orders_last_activity_at = None
    overlay._last_banner_at = now_ref[0]
    overlay._gameplay_active = True
    overlay._focus_cutoff = None
    overlay._discard = False
    overlay.target_validator = None
    overlay.gameplay_gate = None
    overlay._last_state = "idle"
    overlay._active_uid = "100000001"
    overlay._detected_game_language = None
    overlay._detected_game_language_source = None
    overlay._farm_timer_hint_checked_init = True
    overlay._farm_timer_hint_seen_session = True
    overlay.catch_hold_ms = None
    overlay._order_manager = None
    overlay._orders_controller = None
    overlay._orders_file_stamp = None
    overlay._chime_played_order_ids = set()

    layout = OverlayLayout.compact_default(1920, 1080)
    obs = FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING, frame_width=1920, frame_height=1080)
    view = OverlayViewModel.from_observation(
        obs,
        dashboard={
            "clock": "12:00:00",
            "playtime": "00:10:00",
            "counts": {"fish": "3", "gather_wood": "2", "gather_flower": "4"},
            "tiers": {},
            "stamina": {},
            "coins": {},
            "provenance": {},
        },
    )
    overlay._last_view = (layout, view)

    trace: dict[str, object] = {
        "draw_status_calls": 0,
        "position_status_calls": 0,
        "place_card_calls": 0,
        "show_calls": 0,
        "uid_mask_calls": [],
        "orders_sync_calls": [],
        "watermark_calls": 0,
        "affinity_calls": [],
        "ocr_reloads": [],
        "applied_uids": [],
    }

    def _draw_status_spy(render, **_kw):
        trace["draw_status_calls"] = int(trace["draw_status_calls"]) + 1
        trace["last_status_render"] = render
        overlay._status_content_size = (320, 48)

    def _position_status_spy(_layout):
        trace["position_status_calls"] = int(trace["position_status_calls"]) + 1

    def _place_card_spy(_layout, render):
        trace["place_card_calls"] = int(trace["place_card_calls"]) + 1
        trace["last_activity_render"] = render

    def _show_spy():
        trace["show_calls"] = int(trace["show_calls"]) + 1
        if overlay.status_settings.visible:
            overlay._status_visible = True
        if overlay._effective_activity_enabled() and not overlay._activity_idle_hidden:
            overlay._visible = True

    def _uid_mask_spy(_layout=None):
        trace["uid_mask_calls"].append(overlay._streamer_mode_active())
        overlay._uid_mask_visible = overlay._streamer_mode_active()

    def _orders_sync_spy(_layout=None, **_kw):
        trace["orders_sync_calls"].append(
            (
                bool(overlay.status_settings.show_orders_overlay),
                bool(overlay.status_settings.orders_overlay_compact),
                overlay._streamer_mode_active(),
            )
        )
        overlay._orders_visible = bool(overlay.status_settings.show_orders_overlay and overlay._status_visible)

    def _watermark_spy(_layout=None):
        trace["watermark_calls"] = int(trace["watermark_calls"]) + 1

    def _ocr_reload_spy(game_lang, **_kw):
        trace["ocr_reloads"].append(game_lang)
        return True

    def _apply_uid_spy(uid_obs, _name, *, observed_at):
        overlay._active_uid = str(uid_obs.uid)
        trace["applied_uids"].append(str(uid_obs.uid))

    overlay._draw_status = _draw_status_spy
    overlay._position_status_bar = _position_status_spy
    overlay._place_card = _place_card_spy
    overlay._show = _show_spy
    overlay._sync_uid_mask = _uid_mask_spy
    overlay._sync_orders_overlay = _orders_sync_spy
    overlay._sync_status_watermark = _watermark_spy
    overlay._sync_farm_timer_dock = lambda _l=None, **_kw: None
    overlay._hide_farm_timer_dock = lambda: None
    overlay._hide_farm_timer_hint = lambda: None
    overlay._hide_status_watermark = lambda: None
    overlay._hide_orders_overlay = lambda: setattr(overlay, "_orders_visible", False)
    overlay._hot_reload_ocr_for_language = _ocr_reload_spy
    overlay._apply_detected_uid = _apply_uid_spy
    overlay._refresh_ui_font_for_language = lambda _lang: None
    overlay._sync_recognizer_game_language = lambda: None
    overlay.reload_orders = lambda force=False: False
    return overlay, trace


class SettingsAutoSaveAndHotApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self._tk_root = tk.Tk()
        self._tk_root.withdraw()

    def tearDown(self) -> None:
        try:
            self._tk_root.destroy()
        except Exception:
            pass
        self._tmp.cleanup()

    def _make_manager(self) -> tuple[PepHudManagerWindow, list[tuple[int, int, int]], list[int]]:
        reg_log: list[tuple[int, int, int]] = []
        unreg_log: list[int] = []
        hk_mgr = GlobalHotkeyManager(
            register_fn=lambda hid, mod, vk: (reg_log.append((hid, mod, vk)) or True),
            unregister_fn=lambda hid: (unreg_log.append(hid) or True),
        )
        win_startup = [False]
        mgr = PepHudManagerWindow(
            master=self._tk_root,
            data_dir=self.tmp_dir,
            enable_tray=False,
            enable_hotkeys=True,
            hotkey_manager=hk_mgr,
            run_onboarding=False,
            auto_check_on_startup=False,
            game_running_fn=lambda: False,
            overlay_running_fn=lambda: False,
            startup_getter=lambda: win_startup[0],
            startup_setter=lambda enabled: (win_startup.__setitem__(0, bool(enabled)) or True),
        )
        mgr._test_win_startup = win_startup
        self.addCleanup(lambda: mgr.exit_application(stop_running_overlay=False, cleanup_staged_update=False))
        return mgr, reg_log, unreg_log

    def test_01_rapid_same_tick_same_size_toggles_never_skipped(self) -> None:
        """Back-to-back toggles with identical mtime_ns and byte length MUST still reload."""
        overlay, trace = _make_stub_overlay(self.tmp_dir)
        ov_store = overlay._settings_store
        st_store = overlay._status_settings_store

        # Write opacity 0.80 -> 0.90 (exact same JSON byte size!) and pin identical mtime_ns!
        s1 = replace(overlay.settings, opacity=0.80)
        ov_store.save(s1)
        st_store.save(replace(overlay.status_settings, opacity=0.80))
        overlay._next_settings_check = 0.0
        self.assertTrue(overlay._reload_settings())
        st_before = ov_store.path.stat()
        mtime_ns = st_before.st_mtime_ns
        size_before = st_before.st_size

        # Now change 0.80 -> 0.90 and forcibly stamp the EXACT same mtime_ns back onto disk.
        ov_store.save(replace(s1, opacity=0.90))
        st_store.save(replace(overlay.status_settings, opacity=0.90))
        os.utime(ov_store.path, ns=(mtime_ns, mtime_ns))
        os.utime(st_store.path, ns=(mtime_ns, mtime_ns))
        self.assertEqual(ov_store.path.stat().st_mtime_ns, mtime_ns)
        self.assertEqual(ov_store.path.stat().st_size, size_before)

        overlay._next_settings_check = 0.0
        reloaded = overlay._reload_settings()
        self.assertTrue(reloaded, "Same-tick, same-byte-length edit was skipped!")
        self.assertAlmostEqual(overlay.settings.opacity, 0.90, places=3)
        self.assertAlmostEqual(overlay.status_settings.opacity, 0.90, places=3)
        self.assertGreaterEqual(overlay._status_layered_surface.invalidations, 1)

    def test_02_opacity_slider_linear_alpha_and_debounce_flush(self) -> None:
        """Opacity 20%..100% is strictly monotonic (no dead 80%-100% zone) and flushes on release/close."""
        mgr, _, _ = self._make_manager()
        overlay, _ = _make_stub_overlay(self.tmp_dir)

        # Verify strictly monotonic master alpha across 20% -> 80% -> 90% -> 100%
        alphas = [overlay._status_master_alpha(v) for v in (0.20, 0.50, 0.80, 0.90, 1.00)]
        self.assertEqual(alphas, sorted(alphas))
        self.assertLess(overlay._status_master_alpha(0.80), overlay._status_master_alpha(0.90))
        self.assertLess(overlay._status_master_alpha(0.90), overlay._status_master_alpha(1.00))
        self.assertLess(overlay._activity_master_alpha(0.80), overlay._activity_master_alpha(1.00))

        # Simulate active drag -> debounced pending save -> immediate flush on release
        mgr.opacity_scale._dragging = True
        mgr._opacity_var.set(65.0)
        mgr._on_opacity_changed()
        self.assertEqual(mgr._opacity_label_var.get(), "65%")
        self.assertTrue(mgr._pending_opacity_save)

        # Release flushes synchronously so final value is NEVER lost
        mgr.opacity_scale._on_release(None)
        self.assertFalse(mgr._pending_opacity_save)
        self.assertAlmostEqual(OverlaySettingsStore(mgr.overlay_settings_path).load().opacity, 0.65, places=3)
        self.assertAlmostEqual(StatusBarSettingsStore(mgr.status_settings_path).load().opacity, 0.65, places=3)

        # Simulate drag followed by instant section switch (no release event) -> still flushes!
        mgr.opacity_scale._dragging = True
        mgr._opacity_var.set(95.0)
        mgr._on_opacity_changed()
        mgr.opacity_scale._dragging = False
        mgr.select_settings_section("hud_overlay")
        self.assertAlmostEqual(OverlaySettingsStore(mgr.overlay_settings_path).load().opacity, 0.95, places=3)

    def test_03_presets_autosave_and_live_hotapply(self) -> None:
        """All 4 HUD presets atomically save to disk and hot-apply live in DesktopOverlay."""
        mgr, _, _ = self._make_manager()
        overlay, trace = _make_stub_overlay(self.tmp_dir)
        overlay._settings_store = OverlaySettingsStore(mgr.overlay_settings_path)
        overlay._status_settings_store = StatusBarSettingsStore(mgr.status_settings_path)

        with mock.patch("fishing_intelligence.overlay._apply_display_affinity") as mock_wda:
            for preset_key, expect_streamer, expect_orders, expect_r3 in (
                (HUD_PRESET_LIVESTREAM, True, True, False),
                (HUD_PRESET_MINIMAL, False, False, False),
                (HUD_PRESET_ORDERS_GRIND, False, True, False),
                (HUD_PRESET_FULL, False, True, True),
            ):
                applied = mgr.apply_hud_preset_from_ui(preset_key)
                self.assertEqual(applied, preset_key)
                disk_ov = OverlaySettingsStore(mgr.overlay_settings_path).load()
                disk_st = StatusBarSettingsStore(mgr.status_settings_path).load()
                self.assertEqual(disk_ov.streamer_mode, expect_streamer)
                self.assertEqual(disk_st.show_orders_overlay, expect_orders)
                self.assertEqual(disk_st.show_status_gather_row, expect_r3)

                overlay._next_settings_check = 0.0
                self.assertTrue(overlay._reload_settings())
                self.assertEqual(overlay._streamer_mode_active(), expect_streamer)
                self.assertEqual(overlay._uid_mask_visible, expect_streamer)
                self.assertEqual(overlay.status_settings.show_orders_overlay, expect_orders)
                self.assertEqual(overlay.status_settings.show_status_gather_row, expect_r3)
                if sys.platform == "win32":
                    self.assertTrue(any(call.args[1] is expect_streamer for call in mock_wda.call_args_list))
                    mock_wda.reset_mock()

    def test_04_master_autohide_preserves_per_section_and_uncollapses_live(self) -> None:
        """Master Auto-Hide locks/preserves per-section timers on disk and un-collapses live when OFF."""
        mgr, _, _ = self._make_manager()
        now_ref = [2000.0]
        overlay, _ = _make_stub_overlay(self.tmp_dir, clock_val=now_ref)
        overlay._settings_store = OverlaySettingsStore(mgr.overlay_settings_path)
        overlay._status_settings_store = StatusBarSettingsStore(mgr.status_settings_path)

        # Configure distinct per-section timers with Master OFF
        mgr._row2_auto_hide_enabled_var.set(True)
        mgr._row2_auto_hide_seconds = 20
        mgr._row3_auto_hide_enabled_var.set(True)
        mgr._gather_row_auto_hide_seconds = 60
        mgr._orders_auto_hide_enabled_var.set(True)
        mgr._orders_auto_hide_seconds = 180
        mgr._activity_auto_hide_enabled_var.set(True)
        mgr._activity_auto_hide_seconds = 8
        mgr._persist_overlay_and_status_settings()

        # Enable Master Auto-Hide (30s)
        mgr._master_auto_hide_enabled_var.set(True)
        mgr._master_auto_hide_seconds = 30
        mgr._on_master_auto_hide_toggled()

        # Per-section toggles are locked in UI AND preserved on disk
        self.assertTrue(mgr.row2_auto_hide_toggle.is_disabled())
        self.assertTrue(mgr.row3_auto_hide_toggle.is_disabled())
        disk_st = StatusBarSettingsStore(mgr.status_settings_path).load()
        self.assertTrue(disk_st.master_auto_hide_enabled)
        self.assertEqual(disk_st.master_auto_hide_seconds, 30)
        self.assertTrue(disk_st.row2_auto_hide_enabled)
        self.assertEqual(disk_st.row2_auto_hide_seconds, 20)
        self.assertTrue(disk_st.row3_auto_hide_enabled)
        self.assertEqual(disk_st.gather_row_auto_hide_seconds, 60)
        self.assertEqual(disk_st.activity_auto_hide_seconds, 8)
        self.assertEqual(disk_st.orders_auto_hide_seconds, 180)

        # Reload into overlay and advance clock so Master collapses Status Bar
        overlay._next_settings_check = 0.0
        overlay._reload_settings()
        now_ref[0] += 35.0
        self.assertTrue(overlay._effective_status_idle_collapsed(overlay.status_settings, now_mono=now_ref[0]))

        # Turn Master Auto-Hide OFF -> UI unlocks with preserved values & Overlay un-collapses live!
        mgr._master_auto_hide_enabled_var.set(False)
        mgr._on_master_auto_hide_toggled()
        self.assertFalse(mgr.row2_auto_hide_toggle.is_disabled())
        self.assertTrue(mgr._row2_auto_hide_enabled_var.get())
        self.assertEqual(mgr._row2_auto_hide_seconds, 20)

        overlay._next_settings_check = 0.0
        overlay._reload_settings()
        self.assertFalse(overlay._status_idle_collapsed)
        self.assertFalse(overlay._row2_auto_hidden)
        self.assertFalse(overlay._row3_auto_hidden)

    def test_05_row2_row3_autohide_gather_pills_compact_hotapply(self) -> None:
        """Row 2/3 auto-hide ON/OFF, 10 gather pills, and Full/Compact modes persist & redraw immediately."""
        mgr, _, _ = self._make_manager()
        now_ref = [3000.0]
        overlay, trace = _make_stub_overlay(self.tmp_dir, clock_val=now_ref)
        overlay._settings_store = OverlaySettingsStore(mgr.overlay_settings_path)
        overlay._status_settings_store = StatusBarSettingsStore(mgr.status_settings_path)

        # Turn Row 2 & Row 3 auto-hide ON (10s) with Master OFF
        mgr._master_auto_hide_enabled_var.set(False)
        mgr._row2_auto_hide_enabled_var.set(True)
        mgr._row2_auto_hide_seconds = 10
        mgr._row3_auto_hide_enabled_var.set(True)
        mgr._gather_row_auto_hide_seconds = 10
        mgr._persist_overlay_and_status_settings()
        overlay._next_settings_check = 0.0
        overlay._reload_settings()

        # Advance 15s -> both Row 2 and Row 3 auto-hide
        now_ref[0] += 15.0
        self.assertFalse(overlay._effective_show_row2(overlay.status_settings, now_mono=now_ref[0]))
        self.assertFalse(overlay._effective_show_gather_row(overlay.status_settings, now_mono=now_ref[0]))

        # Turn Row 2 & Row 3 auto-hide OFF -> immediately un-hides both rows live!
        mgr._row2_auto_hide_enabled_var.set(False)
        mgr._row3_auto_hide_enabled_var.set(False)
        mgr._on_hud_customization_changed()
        overlay._next_settings_check = 0.0
        overlay._reload_settings()
        self.assertFalse(overlay._row2_auto_hidden)
        self.assertFalse(overlay._row3_auto_hidden)
        self.assertTrue(overlay._effective_show_row2(overlay.status_settings, now_mono=now_ref[0]))
        self.assertTrue(overlay._effective_show_gather_row(overlay.status_settings, now_mono=now_ref[0]))

        # Toggle Row 3 gather pills & Compact mode -> persisted + layered surface invalidated + redrawn
        prev_draws = int(trace["draw_status_calls"])
        mgr._gather_vars["wood"].set(False)
        mgr._gather_vars["flower"].set(False)
        mgr._row1_compact_var.set(True)
        mgr._row2_compact_var.set(True)
        mgr._row3_compact_var.set(True)
        mgr._on_gather_toggles_changed()

        disk_st = StatusBarSettingsStore(mgr.status_settings_path).load()
        self.assertFalse(disk_st.status_gather_categories["wood"])
        self.assertFalse(disk_st.status_gather_categories["flower"])
        self.assertTrue(disk_st.row1_compact and disk_st.row2_compact and disk_st.row3_compact)

        overlay._next_settings_check = 0.0
        self.assertTrue(overlay._reload_settings())
        self.assertGreater(int(trace["draw_status_calls"]), prev_draws)
        self.assertFalse(overlay.status_settings.status_gather_categories["wood"])
        self.assertTrue(overlay.status_settings.row1_compact)

    def test_06_streamer_mode_on_off_wda_and_uid_mask_no_stale_peer(self) -> None:
        """Streamer Mode ON -> OFF immediately clears WDA_EXCLUDEFROMCAPTURE and hides UID Mask."""
        mgr, _, _ = self._make_manager()
        overlay, _ = _make_stub_overlay(self.tmp_dir)
        overlay._settings_store = OverlaySettingsStore(mgr.overlay_settings_path)
        overlay._status_settings_store = StatusBarSettingsStore(mgr.status_settings_path)

        with mock.patch("fishing_intelligence.overlay._apply_display_affinity") as mock_wda:
            mgr._streamer_mode_var.set(True)
            mgr._on_streamer_mode_changed()
            overlay._next_settings_check = 0.0
            overlay._reload_settings()
            self.assertTrue(overlay._streamer_mode_active())
            self.assertTrue(overlay._uid_mask_visible)
            if sys.platform == "win32":
                self.assertTrue(all(c.args[1] is True for c in mock_wda.call_args_list))

            mock_wda.reset_mock()
            mgr._streamer_mode_var.set(False)
            mgr._on_streamer_mode_changed()
            overlay._next_settings_check = 0.0
            overlay._reload_settings()
            self.assertFalse(overlay._streamer_mode_active())
            self.assertFalse(overlay._uid_mask_visible)
            if sys.platform == "win32":
                # Every single WDA call during OFF transition must be False (never stale True!)
                self.assertGreater(len(mock_wda.call_args_list), 0)
                self.assertTrue(all(c.args[1] is False for c in mock_wda.call_args_list))

    def test_07_orders_overlay_chime_and_hotkeys_rebind_and_visibility_toggle(self) -> None:
        """Orders Overlay/Chime settings hot-apply, hotkeys rebind live, and Ctrl+Shift+H restores HUD."""
        mgr, reg_log, unreg_log = self._make_manager()
        overlay, trace = _make_stub_overlay(self.tmp_dir)
        overlay._settings_store = OverlaySettingsStore(mgr.overlay_settings_path)
        overlay._status_settings_store = StatusBarSettingsStore(mgr.status_settings_path)

        # Orders Overlay + Compact + Chime tone/volume
        mgr._show_orders_overlay_var.set(True)
        mgr._orders_overlay_compact_var.set(True)
        mgr._order_chime_enabled_var.set(True)
        mgr._order_chime_tone_code = "cozy_chime"
        mgr._order_chime_volume_val = 75
        mgr._on_order_chime_changed()

        overlay._next_settings_check = 0.0
        overlay._reload_settings()
        self.assertTrue(overlay.status_settings.show_orders_overlay)
        self.assertTrue(overlay.status_settings.orders_overlay_compact)
        played: list[tuple] = []
        with mock.patch(
            "fishing_intelligence.sound.play_order_complete_chime",
            side_effect=lambda **kw: (played.append((kw["tone"], kw["volume"], kw["enabled"])) or True),
        ):
            self.assertTrue(overlay._maybe_play_order_complete_chime("ord-1"))
        self.assertEqual(played, [("cozy_chime", 75, True)])

        # Hotkey rebind -> immediately unregisters old and registers new + saves to disk
        reg_before = len(reg_log)
        unreg_before = len(unreg_log)
        self.assertTrue(mgr.set_hotkey_binding(HOTKEY_ACTION_TOGGLE_OVERLAY, "F9"))
        self.assertGreater(len(reg_log), reg_before)
        self.assertGreater(len(unreg_log), unreg_before)
        disk_ov = OverlaySettingsStore(mgr.overlay_settings_path).load()
        self.assertEqual(disk_ov.hotkey_bindings[HOTKEY_ACTION_TOGGLE_OVERLAY], "F9")

        # Unbind & reset to defaults
        mgr.clear_hotkey_binding(HOTKEY_ACTION_RESCAN_UID_LANG)
        self.assertEqual(OverlaySettingsStore(mgr.overlay_settings_path).load().hotkey_bindings[HOTKEY_ACTION_RESCAN_UID_LANG], "")
        mgr.reset_hotkeys_to_defaults()
        self.assertEqual(
            OverlaySettingsStore(mgr.overlay_settings_path).load().hotkey_bindings,
            DEFAULT_HOTKEY_BINDINGS,
        )

        # Ctrl+Shift+H Hide -> Show must actually restore Status Bar & Orders visibility!
        self.assertFalse(overlay.toggle_overlay_visibility())
        self.assertFalse(overlay._status_visible)
        self.assertFalse(overlay._orders_visible)
        self.assertTrue(overlay.toggle_overlay_visibility())
        self.assertTrue(overlay._status_visible)
        self.assertTrue(overlay._orders_visible)

    def test_08_anticlobber_3way_merge_preserves_external_updates(self) -> None:
        """External disk change (e.g. hotkey toggling streamer_mode or overlay Alt+Drag) is NOT clobbered."""
        mgr, _, _ = self._make_manager()
        self.assertFalse(mgr._streamer_mode_var.get())
        self.assertTrue(mgr._row2_enabled_var.get())

        # Simulate external writer (hotkey / overlay) changing streamer_mode=True & orders_overlay_rel_x/y on disk
        ext_ov = OverlaySettingsStore(mgr.overlay_settings_path).load()
        OverlaySettingsStore(mgr.overlay_settings_path).save(
            replace(ext_ov, streamer_mode=True, exclude_from_capture=True, opacity=0.55)
        )
        ext_st = StatusBarSettingsStore(mgr.status_settings_path).load()
        StatusBarSettingsStore(mgr.status_settings_path).save(
            replace(ext_st, streamer_mode=True, exclude_from_capture=True, opacity=0.55, orders_overlay_rel_x=0.75, orders_overlay_rel_y=0.25)
        )

        # User clicks an UNRELATED toggle (row2_enabled -> False) BEFORE ManagerWindow polls disk
        mgr._row2_enabled_var.set(False)
        mgr._on_hud_customization_changed()

        # Verify BOTH edits survived: user's row2_enabled=False AND external streamer_mode=True, opacity=0.55, rel_x/y!
        final_ov = OverlaySettingsStore(mgr.overlay_settings_path).load()
        final_st = StatusBarSettingsStore(mgr.status_settings_path).load()
        self.assertFalse(final_st.row2_enabled)
        self.assertTrue(final_ov.streamer_mode)
        self.assertTrue(final_st.streamer_mode)
        self.assertAlmostEqual(final_ov.opacity, 0.55, places=3)
        self.assertAlmostEqual(final_st.orders_overlay_rel_x, 0.75, places=3)
        self.assertAlmostEqual(final_st.orders_overlay_rel_y, 0.25, places=3)
        # And ManagerWindow's UI vars synced to reflect external streamer_mode=True!
        self.assertTrue(mgr._streamer_mode_var.get())
        self.assertEqual(int(round(mgr._opacity_var.get())), 55)

        # Also verify reset_orders_overlay_pos does NOT clobber external hotkeys change
        ext_ov2 = OverlaySettingsStore(mgr.overlay_settings_path).load()
        OverlaySettingsStore(mgr.overlay_settings_path).save(replace(ext_ov2, hotkeys_enabled=False))
        mgr.reset_orders_overlay_pos()
        after_reset_ov = OverlaySettingsStore(mgr.overlay_settings_path).load()
        after_reset_st = StatusBarSettingsStore(mgr.status_settings_path).load()
        self.assertIsNone(after_reset_st.orders_overlay_rel_x)
        self.assertIsNone(after_reset_st.orders_overlay_rel_y)
        self.assertFalse(after_reset_ov.hotkeys_enabled)

    def test_09_activity_overlay_toggle_and_language_and_tracking_uid_hotapply(self) -> None:
        """Activity Overlay ON/OFF cancels running hide/show anims; language & tracking UID hot-apply."""
        mgr, _, _ = self._make_manager()
        overlay, trace = _make_stub_overlay(self.tmp_dir)
        overlay._settings_store = OverlaySettingsStore(mgr.overlay_settings_path)
        overlay._status_settings_store = StatusBarSettingsStore(mgr.status_settings_path)

        # Active show animation gets cleanly cancelled when Activity Overlay is toggled OFF
        overlay._activity_anim = {"mode": "show", "target_alpha": 0.8}
        overlay._activity_anim_after_id = 42
        mgr._activity_overlay_enabled_var.set(False)
        mgr._on_hud_customization_changed()
        overlay._next_settings_check = 0.0
        overlay._reload_settings()
        self.assertIsNone(overlay._activity_anim)
        self.assertFalse(overlay._visible)
        self.assertIn(42, overlay.root.cancelled)

        # Switching game_language & tracking_uid_override hot-applies in overlay
        mgr.game_language = "en"
        mgr._tracking_uid_override = "100000002"
        mgr._persist_overlay_and_status_settings()
        overlay._next_settings_check = 0.0
        overlay._reload_settings()
        self.assertIn("en", trace["ocr_reloads"])
        self.assertIn("100000002", trace["applied_uids"])

        # Auto-start with game toggle clears manual stop lock & persists immediately
        mgr._manual_stopped_game_pid = 99999
        mgr._auto_start_game_var.set(True)
        mgr._on_auto_start_game_changed()
        self.assertIsNone(mgr._manual_stopped_game_pid)
        self.assertTrue(OverlaySettingsStore(mgr.overlay_settings_path).load().auto_start_overlay_with_game)

    def test_10_atomic_write_retries_transient_windows_permission_error(self) -> None:
        """_atomic_write_bytes retries transient os.replace PermissionError without losing the save."""
        target = self.tmp_dir / "retry-test.json"
        real_replace = os.replace
        attempts = [0]

        def _flaky_replace(src, dst):
            attempts[0] += 1
            if attempts[0] <= 2:
                raise PermissionError("simulated reader lock")
            return real_replace(src, dst)

        with mock.patch("fishing_intelligence.overlay_settings.os.replace", side_effect=_flaky_replace):
            _atomic_write_bytes(target, b'{"ok": true}\n')
        self.assertEqual(attempts[0], 3)
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})

        # Also verify Win32LayeredSurface.invalidate() resets _content_key cleanly
        surf = Win32LayeredSurface()
        surf._content_key = ("old_key", 1)
        surf.invalidate()
        self.assertIsNone(surf._content_key)


if __name__ == "__main__":
    unittest.main(verbosity=2)
