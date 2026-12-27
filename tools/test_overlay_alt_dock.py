# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused unit tests for the Speed/Goal side dock Alt+Click, auto-collapse, and hint UX."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fishing_intelligence import overlay as ov
from fishing_intelligence.i18n import list_locales, load_locale_strings, t as i18n_t
from fishing_intelligence.overlay_settings import (
    OverlaySettings,
    StatusBarSettingsStore,
    StatusSettings,
)
from fishing_intelligence.ui_theme import resolve_theme


class _FakeWinFunc:
    """Callable wrapper matching ctypes Win32 function objects (accepts argtypes/restype)."""

    def __init__(self, fn) -> None:
        self._fn = fn
        self.argtypes = None
        self.restype = None

    def __call__(self, *args, **kwargs):
        return self._fn(*args, **kwargs)


class _FakeRoot:
    """Minimal headless Tk root stub with deterministic manual timer control."""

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


class _FakeCanvas:
    def __init__(self) -> None:
        self.configured = {}
        self.items = []

    def configure(self, **kwargs) -> None:
        self.configured.update(kwargs)

    def delete(self, _tag: str) -> None:
        self.items.clear()

    def create_rectangle(self, *args, **kwargs) -> None:
        self.items.append(("rect", args, kwargs))

    def create_text(self, *args, **kwargs) -> None:
        self.items.append(("text", args, kwargs))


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


class _FakeUser32:
    """Fake Win32 user32 DLL tracking extended style bits and Alt state."""

    def __init__(self, *, exstyle: int = 0, alt_down: bool = False, use_async: bool = True) -> None:
        self.exstyle = exstyle
        self.alt_down = alt_down
        self.set_style_calls: list[int] = []
        self.installed_wndproc = None
        if use_async:
            self.GetAsyncKeyState = _FakeWinFunc(self._get_alt)
        self.GetKeyState = _FakeWinFunc(self._get_alt)
        self.GetWindowLongW = _FakeWinFunc(self._get_window_long)
        self.SetWindowLongW = _FakeWinFunc(self._set_window_long)
        self.SetWindowLongPtrW = _FakeWinFunc(self._set_window_long_ptr)
        self.CallWindowProcW = _FakeWinFunc(lambda _prev, _hwnd, _msg, _wp, _lp: 0)
        self.ScreenToClient = _FakeWinFunc(lambda _hwnd, _pt_ref: 1)
        self.IsWindow = _FakeWinFunc(lambda _hwnd: 1)

    def _get_alt(self, vk: int) -> int:
        if int(vk) == ov._VK_MENU and self.alt_down:
            return -32768  # 0x8000 bit set
        return 0

    def _get_window_long(self, _hwnd, _idx) -> int:
        return self.exstyle

    def _set_window_long(self, _hwnd, _idx, value: int) -> int:
        prev = self.exstyle
        self.exstyle = int(value)
        self.set_style_calls.append(self.exstyle)
        return prev

    def _set_window_long_ptr(self, _hwnd, idx, value: int) -> int:
        if idx == ov._GWLP_WNDPROC:
            self.installed_wndproc = value
            return 12345
        return self._set_window_long(_hwnd, idx, value)


def _pack_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def _make_stub_overlay(*, status_cfg: StatusSettings, store=None, now_ref: list[float] | None = None):
    clock = now_ref if now_ref is not None else [100.0]
    root = _FakeRoot()
    overlay = ov.DesktopOverlay.__new__(ov.DesktopOverlay)
    overlay.root = root
    overlay._stopped = False
    overlay._clock = lambda: clock[0]
    overlay._now_monotonic = lambda: clock[0]
    overlay.status_settings = status_cfg
    overlay.settings = OverlaySettings(
        show_farm_rate_on_status=status_cfg.show_farm_rate_on_status,
        show_farm_goal_button=status_cfg.show_farm_goal_button,
        farm_dock_hint_seen=status_cfg.farm_dock_hint_seen,
    )
    overlay._status_settings_store = store
    overlay._settings_store = None
    overlay._last_settings_stamp = {}
    overlay._status_visible = True
    overlay._status_idle_collapsed = False
    overlay._status_native_rect = (500, 900, 320, 48)
    overlay._status_anim_bottom_y = None
    overlay._status_draw_key = None
    overlay._activity_draw_key = None
    overlay._published_snapshot = None
    overlay._last_status_tick_key = None
    overlay._status_canvas = _FakeCanvas()
    overlay._farm_timer_root = _FakeToplevel()
    overlay._farm_timer_canvas = _FakeCanvas()
    overlay._farm_timer_hint_root = _FakeToplevel()
    overlay._farm_timer_hint_canvas = _FakeCanvas()
    overlay._farm_timer_hint_layered_surface = None
    overlay._farm_timer_hint_layered_image = None
    overlay._farm_timer_hint_layered_key = None
    overlay._farm_timer_hint_native_hwnd = None
    overlay._farm_timer_hint_native_rect = None
    overlay._farm_timer_hint_after_id = None
    overlay._farm_timer_hint_requested = False
    overlay._farm_timer_hint_seen_session = False
    overlay._farm_timer_hint_checked_init = False
    overlay._farm_timer_hint_visible = False
    overlay._farm_timer_hint_until = 0.0
    overlay._farm_timer_menu_after_id = None
    overlay._farm_timer_alt_clickthrough_state = None
    overlay._farm_timer_controller = ov.FarmTimerController()
    overlay._farm_timer_layered_surface = None
    overlay._farm_timer_layered_image = None
    overlay._farm_timer_layered_key = None
    overlay._farm_timer_native_hwnd = None
    overlay._farm_timer_native_rect = None
    overlay._farm_timer_visible = False
    overlay._farm_timer_hit_rects = {}
    overlay._farm_timer_last_tick_sec = None
    overlay._speed_menu_open = False
    overlay._goal_menu_open = False
    overlay._last_view = None
    overlay._card_scale = 1.0
    overlay._asset_root = None
    overlay._ui_font_family = "Segoe UI"
    overlay._row3_auto_hide_active_val = 0
    overlay._row3_last_activity_at = None
    overlay._row3_auto_hidden = False
    overlay._status_idle_auto_hide_active_val = 0
    overlay._status_idle_last_activity_at = None
    overlay._status_idle_last_counts_snapshot = None
    overlay._rerender_visible_surfaces_for_settings = lambda: None
    overlay._sync_recognizer_game_language = lambda: None
    overlay._refresh_ui_font_for_language = lambda _lang: None
    overlay._on_display_change = lambda: None
    overlay._pending_farm_clicks = []
    overlay._pending_fg_hide = False
    overlay._pending_fg_return = False
    overlay._pending_display_change = False
    overlay._pending_status_wake = False
    overlay._win32_pump_after_id = None
    return overlay, root, clock


class TestAltGating(unittest.TestCase):
    def test_win32_alt_is_down_prefers_async_and_falls_back(self) -> None:
        u32_async = _FakeUser32(alt_down=True, use_async=True)
        u32_sync = _FakeUser32(alt_down=True, use_async=False)
        with mock.patch.object(sys, "platform", "win32"):
            self.assertTrue(ov._win32_alt_is_down(u32_async))
            u32_async.alt_down = False
            self.assertFalse(ov._win32_alt_is_down(u32_async))
            # Toggle-bit only (0x0001) must NOT count as Alt held.
            u32_async.GetAsyncKeyState = _FakeWinFunc(lambda _vk: 0x0001)
            self.assertFalse(ov._win32_alt_is_down(u32_async))
            # Fallback to GetKeyState when GetAsyncKeyState is absent.
            self.assertTrue(ov._win32_alt_is_down(u32_sync))

    def test_tk_alt_is_down_bits(self) -> None:
        self.assertFalse(ov._tk_alt_is_down(SimpleNamespace(state=0)))
        self.assertTrue(ov._tk_alt_is_down(SimpleNamespace(state=0x0008)))
        self.assertTrue(ov._tk_alt_is_down(SimpleNamespace(state=0x20000)))
        self.assertFalse(ov._tk_alt_is_down(SimpleNamespace(state="bad")))

    def test_clickthrough_toggle_preserves_noactivate(self) -> None:
        base = ov._EX_LAYERED | ov._EX_TOOLWINDOW | ov._EX_NOACTIVATE | ov._EX_TOPMOST
        u32 = _FakeUser32(exstyle=base, alt_down=False)
        with mock.patch.object(sys, "platform", "win32"):
            self.assertTrue(ov._set_farm_timer_clickthrough(101, clickthrough=True, user32=u32))
            self.assertTrue(u32.exstyle & ov._EX_TRANSPARENT)
            self.assertEqual(u32.exstyle & base, base)
            self.assertEqual(len(u32.set_style_calls), 1)
            # Redundant call must not write SetWindowLongW again.
            self.assertTrue(ov._set_farm_timer_clickthrough(101, clickthrough=True, user32=u32))
            self.assertEqual(len(u32.set_style_calls), 1)
            # Holding Alt clears WS_EX_TRANSPARENT while preserving WS_EX_NOACTIVATE.
            self.assertTrue(ov._set_farm_timer_clickthrough(101, clickthrough=False, user32=u32))
            self.assertFalse(u32.exstyle & ov._EX_TRANSPARENT)
            self.assertTrue(u32.exstyle & ov._EX_NOACTIVATE)
            self.assertEqual(u32.exstyle & base, base)

    def test_wndproc_gates_dock_by_alt_and_leaves_non_alt_handlers_untouched(self) -> None:
        dock_hwnd = 999991
        status_hwnd = 999992
        u32 = _FakeUser32(alt_down=False)
        dock_clicks: list[tuple[int, int]] = []
        status_clicks: list[tuple[int, int]] = []
        hit_fn = lambda cx, cy: 10 <= cx <= 40 and 10 <= cy <= 40
        cb_refs: list[object] = []

        def _fake_cast(fn, _t):
            cb_refs.append(fn)
            return SimpleNamespace(value=len(cb_refs))

        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(ov.ctypes, "cast", side_effect=_fake_cast),
        ):
            self.assertTrue(
                ov._install_noactivate_wndproc(
                    dock_hwnd,
                    u32,
                    hit_test_client=hit_fn,
                    on_client_click=lambda x, y: dock_clicks.append((x, y)),
                    require_alt=True,
                )
            )
            self.assertTrue(
                ov._install_noactivate_wndproc(
                    status_hwnd,
                    u32,
                    hit_test_client=hit_fn,
                    on_client_click=lambda x, y: status_clicks.append((x, y)),
                    require_alt=False,
                )
            )
            try:
                dock_wndproc, status_wndproc = cb_refs[0], cb_refs[1]
                # WM_MOUSEACTIVATE always returns MA_NOACTIVATE
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_MOUSEACTIVATE, 0, 0), ov._MA_NOACTIVATE)
                # Without Alt: dock is click-through even directly over control
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(20, 20)), ov._HTTRANSPARENT)
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_LBUTTONDOWN, 0, _pack_lparam(20, 20)), 0)
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(20, 20)), 0)
                self.assertEqual(dock_clicks, [])
                # Non-Alt handler (e.g. Status Bar idle click-to-wake) still works without Alt
                self.assertEqual(status_wndproc(status_hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(20, 20)), ov._HTCLIENT)
                self.assertEqual(status_wndproc(status_hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(20, 20)), 0)
                self.assertEqual(status_clicks, [(20, 20)])
                # With Alt held: outside dock control stays HTTRANSPARENT and ignored
                u32.alt_down = True
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(2, 2)), ov._HTTRANSPARENT)
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(2, 2)), 0)
                self.assertEqual(dock_clicks, [])
                # With Alt held over dock control: HTCLIENT + click accepted + MA_NOACTIVATE preserved
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_MOUSEACTIVATE, 0, 0), ov._MA_NOACTIVATE)
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_NCHITTEST, 0, _pack_lparam(20, 20)), ov._HTCLIENT)
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_LBUTTONDOWN, 0, _pack_lparam(20, 20)), 0)
                self.assertEqual(dock_wndproc(dock_hwnd, ov._WM_LBUTTONUP, 0, _pack_lparam(20, 20)), 0)
                self.assertEqual(dock_clicks, [(20, 20)])
            finally:
                ov._remove_noactivate_wndproc(dock_hwnd, u32)
                ov._remove_noactivate_wndproc(status_hwnd, u32)

    def test_sync_farm_timer_alt_state_transitions_and_arms_collapse_on_release(self) -> None:
        cfg = StatusSettings(show_farm_rate_on_status=True, farm_dock_hint_seen=True)
        overlay, root, _clock = _make_stub_overlay(status_cfg=cfg)
        overlay._farm_timer_visible = True
        overlay._farm_timer_native_hwnd = 777
        base = ov._EX_LAYERED | ov._EX_TOOLWINDOW | ov._EX_NOACTIVATE | ov._EX_TOPMOST
        u32 = _FakeUser32(exstyle=base | ov._EX_TRANSPARENT, alt_down=False)

        with mock.patch.object(sys, "platform", "win32"):
            # Initial sync with Alt up keeps click-through with zero SetWindowLongW writes
            self.assertIs(overlay._sync_farm_timer_alt_state(u32), True)
            self.assertEqual(len(u32.set_style_calls), 0)
            # Holding Alt clears WS_EX_TRANSPARENT once
            u32.alt_down = True
            self.assertIs(overlay._sync_farm_timer_alt_state(u32), False)
            self.assertFalse(u32.exstyle & ov._EX_TRANSPARENT)
            self.assertTrue(u32.exstyle & ov._EX_NOACTIVATE)
            self.assertEqual(len(u32.set_style_calls), 1)
            # Redundant poll while Alt stays held does zero Win32 style writes
            self.assertIs(overlay._sync_farm_timer_alt_state(u32), False)
            self.assertEqual(len(u32.set_style_calls), 1)
            # Releasing Alt restores WS_EX_TRANSPARENT and immediately collapses any open menu (Item #5)
            overlay._speed_menu_open = True
            overlay._farm_timer_menu_after_id = None
            overlay._sync_farm_timer_dock = mock.Mock(side_effect=lambda *a, **k: None)
            u32.alt_down = False
            self.assertIs(overlay._sync_farm_timer_alt_state(u32), True)
            self.assertTrue(u32.exstyle & ov._EX_TRANSPARENT)
            self.assertFalse(overlay._speed_menu_open)
            self.assertIsNone(overlay._farm_timer_menu_after_id)


class TestMenuAutoCollapse(unittest.TestCase):
    def test_speed_and_goal_menus_auto_collapse_in_7s(self) -> None:
        cfg = StatusSettings(show_farm_rate_on_status=True, show_farm_goal_button=True, farm_dock_hint_seen=True)
        overlay, root, _clock = _make_stub_overlay(status_cfg=cfg)
        overlay._sync_farm_timer_dock = mock.Mock(side_effect=lambda *a, **k: None)
        overlay._farm_timer_hit_rects = {
            "speed_trigger": (0, 0, 30, 30),
            "goal_trigger": (0, 40, 30, 70),
            "goal_cat:fish": (40, 40, 80, 70),
            "speed_cat:fish": (40, 0, 80, 30),
        }

        # Open Speed menu -> schedules 7s auto-collapse
        self.assertEqual(overlay._handle_farm_timer_client_click(10, 10), "speed_trigger")
        self.assertTrue(overlay._speed_menu_open)
        tid = overlay._farm_timer_menu_after_id
        self.assertIsNotNone(tid)
        delay_ms, _cb = root.timers[tid]
        self.assertGreaterEqual(delay_ms, 5000)
        self.assertLessEqual(delay_ms, 10000)
        self.assertEqual(delay_ms, 7000)

        # Switch to Goal menu -> cancels old timer, schedules fresh 7s timer
        self.assertEqual(overlay._handle_farm_timer_client_click(10, 50), "goal_trigger")
        self.assertFalse(overlay._speed_menu_open)
        self.assertTrue(overlay._goal_menu_open)
        self.assertIn(tid, root.cancelled)
        goal_tid = overlay._farm_timer_menu_after_id
        self.assertNotEqual(goal_tid, tid)

        # Clicking a goal category completes toggle and refreshes auto-collapse timer
        self.assertEqual(overlay._handle_farm_timer_client_click(50, 50), "goal_cat:fish")
        self.assertTrue(overlay.status_settings.farm_goals["fish"]["enabled"])
        self.assertIn(goal_tid, root.cancelled)
        refreshed_tid = overlay._farm_timer_menu_after_id
        self.assertTrue(overlay._goal_menu_open)

        # Firing the 7s timer collapses the menu cleanly
        sync_calls = overlay._sync_farm_timer_dock.call_count
        root.fire(refreshed_tid)
        self.assertFalse(overlay._goal_menu_open)
        self.assertFalse(overlay._speed_menu_open)
        self.assertEqual(overlay._sync_farm_timer_dock.call_count, sync_calls + 1)

        # Selecting a speed category closes menu, cancels timer, starts stopwatch
        overlay._handle_farm_timer_client_click(10, 10)
        cat_tid = overlay._farm_timer_menu_after_id
        self.assertEqual(overlay._handle_farm_timer_client_click(50, 10), "fish")
        self.assertFalse(overlay._speed_menu_open)
        self.assertIn(cat_tid, root.cancelled)
        self.assertEqual(overlay._farm_timer_controller.active_category, "fish")


class TestFirstUseHintAndLocales(unittest.TestCase):
    def test_settings_roundtrip_and_stale_writer_preservation(self) -> None:
        default = StatusSettings()
        self.assertFalse(default.farm_dock_hint_seen)
        raw = default.to_mapping()
        self.assertIs(raw["farm_dock_hint_seen"], False)
        seen = StatusSettings.from_mapping({**raw, "farm_dock_hint_seen": True})
        self.assertTrue(seen.farm_dock_hint_seen)

        # Concurrent stale writer (e.g. ManagerWindow saving another field with old
        # in-memory farm_dock_hint_seen=False) must not regress seen=True on disk,
        # while store.reset() explicitly clears it back to False.
        with tempfile.TemporaryDirectory() as tmp:
            store = StatusBarSettingsStore(Path(tmp) / "status_bar_settings.json")
            store.save(StatusSettings(show_farm_rate_on_status=True, farm_dock_hint_seen=True))
            self.assertTrue(store.load().farm_dock_hint_seen)
            saved = store.save(StatusSettings(show_farm_rate_on_status=True, farm_dock_hint_seen=False, opacity=0.75))
            self.assertTrue(saved.farm_dock_hint_seen)
            self.assertTrue(store.load().farm_dock_hint_seen)
            reset_cfg = store.reset()
            self.assertFalse(reset_cfg.farm_dock_hint_seen)
            self.assertFalse(store.load().farm_dock_hint_seen)

    def test_hint_shows_once_persists_seen_and_auto_hides(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "status_bar_settings.json"
            store = StatusBarSettingsStore(store_path)
            initial = StatusSettings(show_farm_rate_on_status=False, show_farm_goal_button=False, farm_dock_hint_seen=False)
            store.save(initial)
            overlay, root, clock = _make_stub_overlay(status_cfg=initial, store=store)
            # First init with dock disabled does not request hint
            overlay._status_settings_changed(initial)
            self.assertFalse(overlay._farm_timer_hint_requested)

            # Enabling Speed for the first time while status is hidden keeps hint pending
            overlay._status_visible = False
            enabled = StatusSettings(show_farm_rate_on_status=True, show_farm_goal_button=False, farm_dock_hint_seen=False)
            overlay._status_settings_changed(enabled)
            self.assertTrue(overlay._farm_timer_hint_requested)
            overlay._sync_farm_timer_dock()
            self.assertFalse(overlay._farm_timer_hint_visible)
            self.assertFalse(store.load().farm_dock_hint_seen)

            # Once dock becomes visible, hint shows, persists seen=True, schedules 7s hide
            overlay._status_visible = True
            with mock.patch.object(sys, "platform", "linux"):
                overlay._sync_farm_timer_dock()
            self.assertTrue(overlay._farm_timer_hint_visible)
            self.assertTrue(overlay.status_settings.farm_dock_hint_seen)
            self.assertTrue(store.load().farm_dock_hint_seen)
            hint_tid = overlay._farm_timer_hint_after_id
            self.assertIsNotNone(hint_tid)
            delay_ms, _cb = root.timers[hint_tid]
            self.assertGreaterEqual(delay_ms, 5000)
            self.assertLessEqual(delay_ms, 10000)

            # Subsequent frames must not re-save to disk
            with mock.patch.object(store, "save", wraps=store.save) as wrapped_save:
                clock[0] += 0.2
                with mock.patch.object(sys, "platform", "linux"):
                    overlay._sync_farm_timer_dock()
                wrapped_save.assert_not_called()

            # Firing auto-hide withdraws the hint and clears pending flag
            root.fire(hint_tid)
            self.assertFalse(overlay._farm_timer_hint_visible)
            self.assertFalse(overlay._farm_timer_hint_requested)

            # Toggling off and back on does not repeat the hint
            overlay._status_settings_changed(StatusSettings(show_farm_rate_on_status=False, farm_dock_hint_seen=True))
            overlay._status_settings_changed(StatusSettings(show_farm_rate_on_status=True, farm_dock_hint_seen=True))
            self.assertFalse(overlay._farm_timer_hint_requested)

    def test_hint_localization_parity_and_render_for_all_15_locales(self) -> None:
        key = "farm_rate.dock_alt_click_hint"
        locales = list_locales()
        self.assertEqual(len(locales), 15)
        ref_keys = set(load_locale_strings("vi"))
        banned_terms = ("hwnd", "ws_ex", "ma_noactivate", "layered", "wndproc", "win32", "hook")

        for info in locales:
            strings = load_locale_strings(info.code)
            self.assertEqual(set(strings), ref_keys, f"Locale key mismatch in {info.code}")
            text = strings[key]
            self.assertTrue(text.strip(), f"Empty hint in {info.code}")
            lower = text.casefold()
            for term in banned_terms:
                self.assertNotIn(term, lower, f"Technical term {term!r} leaked into {info.code}: {text}")
            # Render check on both dark & light themes if PIL is available
            for theme_name in ("dark", "light"):
                img = ov._render_dock_hint_image(text, resolve_theme(theme_name), scale=1.0, locale=info.code)
                if ov.pil_available():
                    self.assertIsNotNone(img)
                    self.assertGreater(img.width, 80)
                    self.assertLess(img.width, 360)
                    self.assertGreater(img.height, 20)

        self.assertIn("Giữ Alt + click biểu tượng", i18n_t(key, "vi"))

        # English fallback verification when a locale pack omits the key
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            (tmp_dir / "en.json").write_text(
                json.dumps({"farm_rate": {"dock_alt_click_hint": {"value": "EN fallback", "origin": "app_ui"}}}),
                encoding="utf-8",
            )
            (tmp_dir / "ja.json").write_text(json.dumps({"farm_rate": {}}), encoding="utf-8")
            self.assertEqual(i18n_t(key, "ja", locales_dir=tmp_dir), "EN fallback")


if __name__ == "__main__":
    unittest.main()
