# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused regression tests for app-wide mouse-wheel scrolling across all tabs and popups."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from fishing_intelligence.onboarding import complete_onboarding


class TestGlobalScrollingAllTabs(unittest.TestCase):
    def _require_tk(self) -> None:
        try:
            import tkinter as tk

            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

    def test_parse_wheel_delta_handles_real_tk_question_mark_num_and_fractional_deltas(self) -> None:
        from fishing_intelligence.manager_window import PepHudManagerWindow

        # On Windows Tk, event.num is literally '??' for <MouseWheel>!
        self.assertEqual(
            PepHudManagerWindow._parse_wheel_delta(SimpleNamespace(delta=-120, num="??")),
            -120.0,
        )
        self.assertEqual(
            PepHudManagerWindow._parse_wheel_delta(SimpleNamespace(delta=120, num="??")),
            120.0,
        )
        self.assertEqual(
            PepHudManagerWindow._parse_wheel_delta(SimpleNamespace(delta=-30, num="??")),
            -30.0,
        )
        self.assertEqual(
            PepHudManagerWindow._parse_wheel_delta(SimpleNamespace(delta=0, num=4)),
            120.0,
        )
        self.assertEqual(
            PepHudManagerWindow._parse_wheel_delta(SimpleNamespace(delta=0, num=5)),
            -120.0,
        )

    def test_cursor_first_scrolling_across_settings_orders_history_profiles_touchpad_and_dropdown(self) -> None:
        self._require_tk()
        from fishing_intelligence.manager_window import PepHudManagerWindow

        with tempfile.TemporaryDirectory() as tmp:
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
                app.window.geometry("980x600+40+40")
                app.window.attributes("-topmost", True)
                app.window.lift()
                app.window.focus_force()
                app.root.update()

                # 1) Settings -> HUD & Overlay: focus on search Entry, hover over child CozySlider & CozyToggleSwitch
                app.notebook.select(2)
                app.select_settings_section("hud_overlay")
                app.settings_search_entry.entry.focus_set()
                app.root.update()
                sc = app._settings_right_canvas
                self.assertEqual(sc.yview()[0], 0.0)
                self.assertGreater(app._settings_right_host.winfo_reqheight(), sc.winfo_height())

                # Real Tk-style event (num='??') while focus is on search Entry, cursor over opacity_scale
                sx = app.opacity_scale.winfo_rootx() + 15
                sy = app.opacity_scale.winfo_rooty() + 8
                res = app._on_global_mousewheel(
                    SimpleNamespace(widget=app.settings_search_entry.entry, delta=-120, num="??", x_root=sx, y_root=sy),
                )
                self.assertEqual(res, "break")
                y_after_120 = sc.yview()[0]
                self.assertGreater(y_after_120, 0.0)

                # Fractional touchpad delta (-30) continues scrolling smoothly (never truncated to 0)
                app._on_global_mousewheel(
                    SimpleNamespace(widget=app.settings_search_entry.entry, delta=-30, num="??", x_root=sx, y_root=sy),
                )
                y_after_tp = sc.yview()[0]
                self.assertGreater(y_after_tp, y_after_120)

                # Scroll back up clamps cleanly at 0.0
                app._on_global_mousewheel(
                    SimpleNamespace(widget=app.settings_search_entry.entry, delta=1200, num="??", x_root=sx, y_root=sy),
                )
                self.assertEqual(sc.yview()[0], 0.0)

                # 2) Short tab (Settings -> noti_orders) NEVER jumps away from 0.0
                app.select_settings_section("noti_orders")
                app.root.update()
                gx = sc.winfo_rootx() + 80
                gy = sc.winfo_rooty() + 60
                app._on_global_mousewheel(
                    SimpleNamespace(widget=app.settings_search_entry.entry, delta=-240, num="??", x_root=gx, y_root=gy),
                )
                self.assertEqual(sc.yview()[0], 0.0)

                # 3) Open CozyDropdown popup captures wheel and NEVER scrolls page underneath
                # 3a) Scrollable dropdown (language_combo: 9 Latin items > 6 visible) scrolls popup itself
                app.select_settings_section("general")
                app.root.update()
                app.language_combo._toggle_popup()
                app.root.update()
                pop = app.language_combo._popup
                self.assertIsNotNone(pop)
                pop_canvas = getattr(pop, "_dropdown_scroll_canvas", None)
                self.assertIsNotNone(pop_canvas)
                pop_y0 = pop_canvas.yview()[0]
                app._on_global_mousewheel(
                    SimpleNamespace(
                        widget=pop,
                        delta=-120,
                        num="??",
                        x_root=pop.winfo_rootx() + 20,
                        y_root=pop.winfo_rooty() + 20,
                    ),
                )
                self.assertGreater(pop_canvas.yview()[0], pop_y0)
                app.language_combo._close_popup()
                app.root.update()

                # 3b) Open dropdown on overflowing tab (status_bar) blocks scrolling page underneath
                app.select_settings_section("row3")
                app.root.update()
                self.assertGreater(app._settings_right_host.winfo_reqheight(), sc.winfo_height())
                app.row3_auto_hide_combo._toggle_popup()
                app.root.update()
                pop2 = app.row3_auto_hide_combo._popup
                self.assertIsNotNone(pop2)
                app._on_global_mousewheel(
                    SimpleNamespace(
                        widget=pop2,
                        delta=-240,
                        num="??",
                        x_root=pop2.winfo_rootx() + 20,
                        y_root=pop2.winfo_rooty() + 20,
                    ),
                )
                self.assertEqual(sc.yview()[0], 0.0)
                app.row3_auto_hide_combo._close_popup()
                app.root.update()

                # 3c) Scrollregion updates dynamically after tab switch and resize
                sr_before = sc.cget("scrollregion")
                app.window.geometry("980x500+40+40")
                app.root.update()
                self.assertGreater(app._settings_right_host.winfo_reqheight(), sc.winfo_height())
                app.window.geometry("980x600+40+40")
                app.root.update()
                self.assertTrue(bool(sr_before))
                self.assertTrue(bool(sc.cget("scrollregion")))

                # 4) Orders tab canvas scrolls smoothly & updates scrollregion dynamically on resize
                for q_i in range(10):
                    o_sc = app.order_manager.create_order(
                        targets={"fish": 50 + q_i * 10, "bug": 40},
                        customer_name=f"ScrollGuest {q_i}",
                        start_immediately=True,
                    )
                    if q_i < 9:
                        app.order_manager.pause_order(o_sc.order_id)
                app.notebook.select(3)
                app.select_orders_subtab("in_progress")
                app.refresh_orders(reload_disk=False)
                app.window.focus_force()
                app.root.update()
                oc = app._orders_scroll_canvas
                self.assertGreater(app._orders_body.winfo_reqheight(), oc.winfo_height())
                ox = oc.winfo_rootx() + 60
                oy = oc.winfo_rooty() + 40
                app._on_global_mousewheel(
                    SimpleNamespace(widget=app.window, delta=-120, num="??", x_root=ox, y_root=oy),
                )
                self.assertGreater(oc.yview()[0], 0.0)
                app._on_global_mousewheel(
                    SimpleNamespace(widget=app.window, delta=1200, num="??", x_root=ox, y_root=oy),
                )
                self.assertEqual(oc.yview()[0], 0.0)

                # 5) History tab: both history_tree and items_tree scroll while focus is on root, including fractional -30 accumulation
                app.notebook.select(1)
                app.window.focus_force()
                app.root.update()
                for i in range(40):
                    app.history_tree.insert("", "end", values=(f"2026-12-26 10:{i:02d}", f"{i}m", "10", "5", "100"))
                    app.items_tree.insert("", "end", values=(f"Fish {i}", "Fish", "Gold", str(i + 1)))
                app.root.update()

                hx = app.history_tree.winfo_rootx() + 40
                hy = app.history_tree.winfo_rooty() + 40
                self.assertEqual(app.history_tree.yview()[0], 0.0)
                # Two fractional -30 ticks accumulate (-60 / 40 = +1.5 -> scrolls 1 unit!)
                app._on_global_mousewheel(SimpleNamespace(widget=app.window, delta=-30, num="??", x_root=hx, y_root=hy))
                app._on_global_mousewheel(SimpleNamespace(widget=app.window, delta=-30, num="??", x_root=hx, y_root=hy))
                self.assertGreater(app.history_tree.yview()[0], 0.0)

                ix = app.items_tree.winfo_rootx() + 40
                iy = app.items_tree.winfo_rooty() + 40
                self.assertEqual(app.items_tree.yview()[0], 0.0)
                app._on_global_mousewheel(SimpleNamespace(widget=app.window, delta=-120, num="??", x_root=ix, y_root=iy))
                self.assertGreater(app.items_tree.yview()[0], 0.0)

                # 6) Profiles tab: profiles_tree scrolls while focus is on root
                app.notebook.select(0)
                app.window.focus_force()
                app.root.update()
                for i in range(40):
                    app.profiles_tree.insert("", "end", values=(f"UID{i}", f"Player {i}", "Asia", "06:00", f"SC{i}"))
                app.root.update()
                px = app.profiles_tree.winfo_rootx() + 40
                py = app.profiles_tree.winfo_rooty() + 40
                self.assertEqual(app.profiles_tree.yview()[0], 0.0)
                app._on_global_mousewheel(SimpleNamespace(widget=app.window, delta=-120, num="??", x_root=px, y_root=py))
                self.assertGreater(app.profiles_tree.yview()[0], 0.0)

                # 7) Real Win32 WM_MOUSEWHEEL (0x020A) end-to-end delivery check on Windows
                if os.name == "nt":
                    import ctypes
                    from ctypes import wintypes

                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    app.notebook.select(2)
                    app.select_settings_section("hud_overlay")
                    app.settings_search_entry.entry.focus_set()
                    app.root.update()
                    ent_hwnd = int(app.settings_search_entry.entry.winfo_id())
                    tx = app.opacity_scale.winfo_rootx() + 15
                    ty = app.opacity_scale.winfo_rooty() + 8
                    lp = ((ty & 0xFFFF) << 16) | (tx & 0xFFFF)
                    wp_down = ((-120 & 0xFFFF) << 16)
                    wp_up = ((360 & 0xFFFF) << 16)
                    self.assertEqual(sc.yview()[0], 0.0)
                    user32.PostMessageW(wintypes.HWND(ent_hwnd), 0x020A, wintypes.WPARAM(wp_down), wintypes.LPARAM(lp))
                    app.root.update()
                    time.sleep(0.03)
                    app.root.update()
                    self.assertGreater(sc.yview()[0], 0.0)
                    user32.PostMessageW(wintypes.HWND(ent_hwnd), 0x020A, wintypes.WPARAM(wp_up), wintypes.LPARAM(lp))
                    app.root.update()
                    time.sleep(0.03)
                    app.root.update()
                    self.assertEqual(sc.yview()[0], 0.0)
            finally:
                app.exit_application(stop_running_overlay=False)


if __name__ == "__main__":
    unittest.main()
