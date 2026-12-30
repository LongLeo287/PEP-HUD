# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Deterministic full-app responsiveness, hover contrast, and MouseWheel UX test suite."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from fishing_intelligence.manager_window import (
    PepHudManagerWindow,
    _rounded_surface_cache,
)
from fishing_intelligence.onboarding import complete_onboarding
from fishing_intelligence.updater import ReleaseAsset, UpdateCheckResult


def _hex_rgb(hx: str) -> tuple[int, int, int]:
    s = str(hx or "").strip().lstrip("#")
    if len(s) == 6:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    return (0, 0, 0)


def _rel_luminance(hx: str) -> float:
    def _ch(v: int) -> float:
        x = v / 255.0
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    r, g, b = _hex_rgb(hx)
    return 0.2126 * _ch(r) + 0.7152 * _ch(g) + 0.0722 * _ch(b)


def _contrast_ratio(c1: str, c2: str) -> float:
    l1 = _rel_luminance(c1)
    l2 = _rel_luminance(c2)
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def _walk_widgets(root_widget):
    yield root_widget
    try:
        children = list(root_widget.winfo_children())
    except Exception:
        children = []
    for ch in children:
        yield from _walk_widgets(ch)


class TestFullAppResponsivenessAndUX(unittest.TestCase):
    def _require_tk(self) -> None:
        try:
            import tkinter as tk

            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

    def _make_app(self, data_dir: Path) -> PepHudManagerWindow:
        complete_onboarding(data_dir, language="vi", shortcut_requested=False)
        app = PepHudManagerWindow(
            data_dir=data_dir,
            enable_tray=False,
            auto_check_on_startup=False,
            run_onboarding=False,
            enable_hotkeys=False,
            game_running_fn=lambda: False,
            overlay_running_fn=lambda: False,
            orders_confirm_fn=lambda _t, _b: True,
        )
        app.window.geometry("1120x700+-2400+40")
        app.window.deiconify()
        app.root.update()
        return app

    def test_warm_tab_switching_and_o1_inplace_toggles_across_all_5_tabs(self) -> None:
        self._require_tk()
        is_ci = bool(os.environ.get("CI"))
        tab_budget_ms = 220.0 if is_ci else 100.0
        toggle_budget_ms = 120.0 if is_ci else 50.0

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app = self._make_app(Path(tmp))
            try:
                app.profile_store.update_profile_settings(
                    "100000001", display_name="LongLeo", server_region="asia", star_code="STAR1234",
                )
                app.profile_store.update_profile_settings(
                    "100000002", display_name="AltAcc", server_region="europe", star_code="STAR5678",
                )
                app.refresh_profiles()
                app.order_manager.create_order({"fish": 100, "bug": 50}, customer_name="GuestA", start_immediately=True)
                app.order_manager.create_order({"shore_creature": 80}, customer_name="GuestB", start_immediately=False)
                app.refresh_orders(reload_disk=False)

                tab_frames = (
                    app.tab_profiles,
                    app.tab_history,
                    app.tab_settings,
                    app.tab_orders,
                    app.tab_checklist,
                )
                for idx in range(5):
                    app.notebook.select(idx)
                    app.root.update()

                app.notebook.select(2)
                for sec in ("general", "hud_overlay", "lang_packs", "system", "cleanup", "updates", "error_log", "about"):
                    app.select_settings_section(sec)
                    app.root.update()
                app.select_settings_section("hud_overlay")
                for st in ("status_bar", "noti_orders", "hotkeys"):
                    app.select_hud_subtab(st)
                    app.root.update()

                for idx in (1, 3, 4, 0, 2):
                    t0 = time.perf_counter()
                    app.notebook.select(idx)
                    app.root.update_idletasks()
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    mapped = [i for i, fr in enumerate(tab_frames) if fr.winfo_manager() == "pack"]
                    self.assertEqual(mapped, [idx], f"Tab {idx} must be exclusively mapped, got {mapped}")
                    self.assertLess(dt_ms, tab_budget_ms, f"Warm tab switch to {idx} took {dt_ms:.1f}ms")

                self.assertGreater(len(_rounded_surface_cache), 0)

                app.notebook.select(2)
                app.select_settings_section("general")
                app.root.update()
                app.master_auto_hide_toggle._toggle()
                app.root.update()
                orig_master_id = app.master_auto_hide_toggle.winfo_id()
                t0 = time.perf_counter()
                app.master_auto_hide_toggle._toggle()
                app.root.update_idletasks()
                dt_master = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(app.master_auto_hide_toggle.winfo_id(), orig_master_id)
                self.assertLess(dt_master, toggle_budget_ms, f"Master auto-hide toggle took {dt_master:.1f}ms")

                orig_streamer_id = app.streamer_mode_toggle.winfo_id()
                t0 = time.perf_counter()
                app.streamer_mode_toggle._toggle()
                app.root.update_idletasks()
                dt_streamer = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(app.streamer_mode_toggle.winfo_id(), orig_streamer_id)
                self.assertLess(dt_streamer, toggle_budget_ms, f"Streamer toggle took {dt_streamer:.1f}ms")

                app.select_settings_section("hud_overlay")
                app.select_hud_subtab("status_bar")
                app.root.update()
                orig_r3_id = app.row3_toggle.winfo_id()
                t0 = time.perf_counter()
                app.row3_toggle._toggle()
                app.root.update_idletasks()
                dt_r3 = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(app.row3_toggle.winfo_id(), orig_r3_id)
                self.assertLess(dt_r3, toggle_budget_ms, f"Row 3 toggle took {dt_r3:.1f}ms")

                full_btn, comp_btn = app._hud_mode_pill_groups["row1"]
                orig_comp_id = comp_btn.winfo_id()
                t0 = time.perf_counter()
                comp_btn._command()
                app.root.update_idletasks()
                dt_seg = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(comp_btn.winfo_id(), orig_comp_id)
                self.assertLess(dt_seg, toggle_budget_ms, f"HUD segmented pill took {dt_seg:.1f}ms")
                full_btn._command()

                app.notebook.select(3)
                app.select_orders_subtab("in_progress")
                app.root.update()
                pre_ids = [w.winfo_id() for w in app._orders_active_host.winfo_children()]
                t0 = time.perf_counter()
                self.assertTrue(app.pause_active_order_action())
                app.root.update_idletasks()
                dt_pause = (time.perf_counter() - t0) * 1000.0
                post_ids = [w.winfo_id() for w in app._orders_active_host.winfo_children()]
                self.assertEqual(pre_ids, post_ids, "Orders Pause must update active card in-place")
                self.assertLess(dt_pause, toggle_budget_ms, f"Orders Pause took {dt_pause:.1f}ms")

                t0 = time.perf_counter()
                self.assertTrue(app.resume_active_order_action())
                app.root.update_idletasks()
                dt_resume = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(pre_ids, [w.winfo_id() for w in app._orders_active_host.winfo_children()])
                self.assertLess(dt_resume, toggle_budget_ms, f"Orders Resume took {dt_resume:.1f}ms")

                t0 = time.perf_counter()
                app.orders_overlay_toggle._toggle()
                app.root.update_idletasks()
                dt_ov = (time.perf_counter() - t0) * 1000.0
                self.assertLess(dt_ov, toggle_budget_ms, f"Orders overlay toggle took {dt_ov:.1f}ms")

                dlg = app.open_add_order_dialog(show=False)
                try:
                    dlg.window.update_idletasks()
                    btn_200 = dlg.preset_buttons[200]
                    orig_p_id = btn_200.winfo_id()
                    t0 = time.perf_counter()
                    dlg.apply_quick_target(200)
                    dlg.window.update_idletasks()
                    dt_preset = (time.perf_counter() - t0) * 1000.0
                    self.assertEqual(btn_200.winfo_id(), orig_p_id)
                    self.assertEqual(btn_200._variant, "primary")
                    self.assertLess(dt_preset, toggle_budget_ms, f"Order preset chip took {dt_preset:.1f}ms")
                finally:
                    dlg.close()

                app.notebook.select(0)
                app.root.update()
                srv_ids_before = {k: v.winfo_id() for k, v in app._prof_server_pills.items()}
                t0 = time.perf_counter()
                app.select_profile_server("america")
                app.root.update_idletasks()
                dt_srv = (time.perf_counter() - t0) * 1000.0
                srv_ids_after = {k: v.winfo_id() for k, v in app._prof_server_pills.items()}
                self.assertEqual(srv_ids_before, srv_ids_after, "Profiles server pills must update in-place")
                self.assertLess(dt_srv, toggle_budget_ms, f"Profiles server pill took {dt_srv:.1f}ms")

                app.notebook.select(4)
                app.root.update()
                first_tid, first_entry = next(iter(app._chk_task_cards.items()))
                card_id_before = first_entry["card"].winfo_id()
                chk_btn = first_entry.get("check_btn") or next(iter(first_entry["step_btns"].values()))
                t0 = time.perf_counter()
                chk_btn._command()
                app.root.update_idletasks()
                dt_chk = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(app._chk_task_cards[first_tid]["card"].winfo_id(), card_id_before)
                self.assertLess(dt_chk, toggle_budget_ms, f"Checklist toggle took {dt_chk:.1f}ms")
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_hover_contrast_and_hand2_cursor_in_dark_and_light_across_app_and_modals(self) -> None:
        self._require_tk()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app = self._make_app(Path(tmp))
            try:
                app.order_manager.create_order({"fish": 100}, customer_name="GuestH", start_immediately=True)
                app.refresh_orders(reload_disk=False)

                for theme_name in ("dark", "light"):
                    if app.theme != theme_name:
                        app.toggle_theme()
                        app.root.update()

                    checked_capsule = 0
                    checked_pills = 0
                    for w in _walk_widgets(app.window):
                        cls = type(w).__name__
                        if cls == "CozyCapsuleButton":
                            if w.cget("state") == "normal":
                                self.assertEqual(str(w.cget("cursor")), "hand2", f"Missing hand2 on {w.cget('text')} ({theme_name})")
                            w._on_enter(None)
                            fill, _outline, fg = w._colors()
                            w._on_leave(None)
                            self.assertNotEqual(str(fill).casefold(), str(fg).casefold(), f"Zero hover contrast on {w.cget('text')} ({theme_name})")
                            if w.cget("state") == "normal":
                                self.assertGreaterEqual(_contrast_ratio(fill, fg), 2.5, f"Low hover contrast on {w.cget('text')} ({theme_name}): {fg} on {fill}")
                            checked_capsule += 1
                        elif hasattr(w, "_pill_state") and callable(getattr(w, "_command", None)):
                            self.assertEqual(str(w.cget("cursor")), "hand2")
                            st = w._pill_state
                            hf = str(st["hover_fill"])
                            hfg = str(st["hover_fg"])
                            self.assertNotEqual(hf.casefold(), hfg.casefold(), f"Pill hover fg==bg ({theme_name})")
                            self.assertGreaterEqual(_contrast_ratio(hf, hfg), 2.5, f"Low pill hover contrast ({theme_name}): {hfg} on {hf}")
                            checked_pills += 1
                    self.assertGreaterEqual(checked_capsule, 20)
                    self.assertGreaterEqual(checked_pills, 4)

                    order_dlg = app.open_add_order_dialog(show=False)
                    fb_dlg = app.open_feedback_dialog(show=False)
                    rep_dlg = app.open_report_issue_dialog(initial_tab="new")
                    rep_dlg.withdraw()
                    close_dlg = app._open_close_confirm_dialog(show=False)
                    upd_res = UpdateCheckResult(
                        status="update_available",
                        current_version="1.0.5",
                        edition="unified",
                        update_available=True,
                        latest_version="1.0.6",
                        asset=ReleaseAsset(
                            name="PEP-HUD-v1.0.6-win64-portable.zip",
                            download_url="https://example.invalid/pep.zip",
                            size=1024,
                        ),
                    )
                    upd_dlg = app._open_update_confirm_dialog(upd_res, show=False)
                    chk_dlg = app.open_checklist_edit_modal(initial_tab="tasks", show=False)
                    try:
                        for modal in (order_dlg.window, fb_dlg, rep_dlg, close_dlg, upd_dlg, chk_dlg):
                            for mw in _walk_widgets(modal):
                                if type(mw).__name__ == "CozyCapsuleButton" and mw.cget("state") == "normal":
                                    self.assertEqual(str(mw.cget("cursor")), "hand2")
                                    mw._on_enter(None)
                                    mfill, _mo, mfg = mw._colors()
                                    mw._on_leave(None)
                                    self.assertNotEqual(str(mfill).casefold(), str(mfg).casefold())
                                    self.assertGreaterEqual(_contrast_ratio(mfill, mfg), 2.5)
                    finally:
                        order_dlg.close()
                        app._close_feedback_dialog()
                        app._close_report_issue_dialog()
                        app._close_close_confirm_dialog()
                        app._close_update_confirm_dialog()
                        app._close_checklist_dialogs()
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_mousewheel_scrolling_across_all_5_tabs_and_orders_modal(self) -> None:
        self._require_tk()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app = self._make_app(Path(tmp))
            try:
                app.window.geometry("980x560+40+40")
                app.root.update()

                app.notebook.select(2)
                app.select_settings_section("hud_overlay")
                app.select_hud_subtab("status_bar")
                app.root.update()
                sc = app._settings_right_canvas
                self.assertEqual(sc.yview()[0], 0.0)
                sx = app.row2_toggle.winfo_rootx() + 10
                sy = app.row2_toggle.winfo_rooty() + 10
                res = app._on_global_mousewheel(
                    SimpleNamespace(widget=app.row2_toggle, delta=-120, num="??", x_root=sx, y_root=sy),
                )
                self.assertEqual(res, "break")
                self.assertGreater(sc.yview()[0], 0.0)

                for q_i in range(10):
                    o_sc = app.order_manager.create_order(
                        targets={"fish": 50 + q_i * 10, "bug": 40},
                        customer_name=f"ScrollGuest {q_i}",
                        start_immediately=(q_i < 8),
                    )
                    if 0 < q_i < 8:
                        app.order_manager.pause_order(o_sc.order_id)
                app.notebook.select(3)
                app.select_orders_subtab("in_progress")
                app.refresh_orders(reload_disk=False)
                app.root.update()
                oc = app._orders_scroll_canvas
                ox = app._orders_active_card.winfo_rootx() + 40
                oy = app._orders_active_card.winfo_rooty() + 40
                self.assertEqual(oc.yview()[0], 0.0)
                app._on_global_mousewheel(
                    SimpleNamespace(widget=app._orders_active_card, delta=-120, num="??", x_root=ox, y_root=oy),
                )
                self.assertGreater(oc.yview()[0], 0.0)

                app.notebook.select(4)
                app.root.update()
                cc = app._checklist_scroll_canvas
                cx = cc.winfo_rootx() + 60
                cy = cc.winfo_rooty() + 60
                self.assertEqual(cc.yview()[0], 0.0)
                app._on_global_mousewheel(
                    SimpleNamespace(widget=app._checklist_body, delta=-120, num="??", x_root=cx, y_root=cy),
                )
                self.assertGreater(cc.yview()[0], 0.0)

                app.notebook.select(1)
                app.root.update()
                for i in range(30):
                    app.history_tree.insert("", "end", values=(f"2026-12-30 10:{i:02d}", "5m", "10", "100", "Fish 5", "2"))
                    app.items_tree.insert("", "end", values=(f"Fish {i}", "Fish", "Gold", str(i + 1)))
                app.root.update()
                hx = app.history_tree.winfo_rootx() + 40
                hy = app.history_tree.winfo_rooty() + 40
                app._on_global_mousewheel(SimpleNamespace(widget=app.history_tree, delta=-120, num="??", x_root=hx, y_root=hy))
                self.assertGreater(app.history_tree.yview()[0], 0.0)
                ix = app.items_tree.winfo_rootx() + 40
                iy = app.items_tree.winfo_rooty() + 40
                app._on_global_mousewheel(SimpleNamespace(widget=app.items_tree, delta=-120, num="??", x_root=ix, y_root=iy))
                self.assertGreater(app.items_tree.yview()[0], 0.0)

                app.notebook.select(0)
                app.root.update()
                for i in range(30):
                    app.profiles_tree.insert("", "end", values=(f"10000{i:04d}", f"Player {i}", "Asia", f"SC{i}"))
                app.root.update()
                px = app.profiles_tree.winfo_rootx() + 40
                py = app.profiles_tree.winfo_rooty() + 40
                app._on_global_mousewheel(SimpleNamespace(widget=app.profiles_tree, delta=-120, num="??", x_root=px, y_root=py))
                self.assertGreater(app.profiles_tree.yview()[0], 0.0)

                app.notebook.select(3)
                app.root.update()
                y_orders_before = oc.yview()[0]
                odlg = app.open_add_order_dialog(show=False)
                try:
                    odlg.window.geometry("560x320+100+100")
                    odlg.window.deiconify()
                    odlg.window.update()
                    odlg._sync_modal_scroll()
                    odlg.window.update()
                    mcv = odlg._scroll_canvas
                    self.assertIsNotNone(mcv)
                    self.assertEqual(mcv.yview()[0], 0.0)
                    res_m = odlg._on_modal_wheel(SimpleNamespace(delta=-120, num="??"))
                    self.assertEqual(res_m, "break")
                    self.assertGreater(mcv.yview()[0], 0.0)
                    self.assertEqual(oc.yview()[0], y_orders_before)
                finally:
                    odlg.close()
            finally:
                app.exit_application(stop_running_overlay=False)


if __name__ == "__main__":
    unittest.main()
