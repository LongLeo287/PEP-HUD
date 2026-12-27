"""DPI 100%/125%/150% and multi-monitor (including negative rcWork) release gate tests."""
from __future__ import annotations

import pathlib
import tempfile
import unittest
from unittest.mock import patch

from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.orders import OrderManager, OrderStore
from fishing_intelligence.orders_overlay_render import (
    build_orders_overlay_view_state,
    plan_orders_overlay_rect,
    render_orders_overlay_image,
)
from fishing_intelligence.overlay import (
    OverlayLayout,
    Rect,
    STATUS_DOCK_ABOVE_FARM,
    STATUS_DOCK_ABOVE_SHARE,
    STATUS_DOCK_DEFAULT,
    compute_game_scale,
    plan_hud_dock,
    plan_status_watermark_rect,
    plan_uid_mask_rect,
    resolve_theme,
)
from fishing_intelligence.overlay_settings import OverlaySettings


class DpiAndMultiMonitorOverlayGateTests(unittest.TestCase):
    """Verify overlay surfaces never clip across 100%/125%/150% DPI and negative monitors."""

    VIEWPORTS = (
        ("1080p_100pct", 0, 0, 1920, 1080, 1.0),
        ("1440p_125pct", 0, 0, 2560, 1440, 1.25),
        ("1600p_150pct", 0, 0, 2560, 1600, 1.5),
        ("4k_150pct", 0, 0, 3840, 2160, 1.5),
        ("left_monitor_neg_x", -1920, 0, 1920, 1080, 1.0),
        ("top_left_monitor_neg_xy", -2560, -1440, 2560, 1440, 1.25),
    )

    def test_all_overlay_surfaces_fit_inside_monitor_bounds(self) -> None:
        panel_cfg = OverlaySettings()
        status_cfg = OverlaySettings()
        with tempfile.TemporaryDirectory() as td:
            mgr = OrderManager(OrderStore(pathlib.Path(td) / "orders.json"))
            mgr.create_order(
                customer_name="Alex",
                targets={"fish": 50, "shore_creature": 30, "bug": 20},
                start_immediately=True,
            )
            view_state = build_orders_overlay_view_state(mgr, streamer_mode=False)
            tokens = resolve_theme("dark")

            for label, ox, oy, w, h, dpi in self.VIEWPORTS:
                with self.subTest(viewport=label):
                    client = Rect(ox, oy, w, h)
                    work = Rect(ox, oy, w, h)
                    for tier in (STATUS_DOCK_DEFAULT, STATUS_DOCK_ABOVE_SHARE, STATUS_DOCK_ABOVE_FARM):
                        layout = OverlayLayout.fit_window(
                            client,
                            work,
                            dpi,
                            panel_cfg,
                            status_cfg,
                            status_dock_tier=tier,
                        )
                        self.assertGreater(layout.status_bar.width, 0)
                        self.assertGreater(layout.status_bar.height, 0)
                        self.assertGreaterEqual(layout.status_bar.x, 0)
                        self.assertGreaterEqual(layout.status_bar.y, 0)
                        self.assertLessEqual(layout.status_bar.right, w)
                        self.assertLessEqual(layout.status_bar.bottom, h)

                    sc = compute_game_scale(w, h)
                    wm = plan_status_watermark_rect(
                        wm_size=(round(112 * sc), round(22 * sc)),
                        scale=sc,
                        origin_x=ox,
                        origin_y=oy,
                        screen_width=w,
                        screen_height=h,
                    )
                    uid = plan_uid_mask_rect(
                        origin_x=ox,
                        origin_y=oy,
                        screen_width=w,
                        screen_height=h,
                    )
                    self.assertGreaterEqual(wm[0], ox)
                    self.assertLessEqual(wm[0] + wm[2], uid[0])
                    self.assertGreaterEqual(uid[0], ox)
                    self.assertLessEqual(uid[0] + uid[2], ox + w)
                    self.assertLessEqual(uid[1] + uid[3], oy + h)

                    # Orders Overlay Full + Compact + Alt+Hover
                    for compact in (False, True):
                        for alt_hover in (False, True):
                            rendered = render_orders_overlay_image(
                                view_state,
                                tokens=tokens,
                                scale=sc,
                                alt_hover=alt_hover,
                                compact=compact,
                                locale="vi",
                            )
                            self.assertIsNotNone(rendered)
                            img_w, img_h = rendered.image.size
                            ox_r, oy_r, rw, rh = plan_orders_overlay_rect(
                                client_origin=(ox, oy),
                                client_width=w,
                                client_height=h,
                                card_width=img_w,
                                card_height=img_h,
                                scale=sc,
                                work_rect=(ox, oy, w, h),
                            )
                            self.assertGreaterEqual(ox_r, ox)
                            self.assertGreaterEqual(oy_r, oy)
                            self.assertLessEqual(ox_r + rw, ox + w)
                            self.assertLessEqual(oy_r + rh, oy + h)

                    # Farm Timers Dock dimensions (closed & expanded Speed menu) fit comfortably inside viewport
                    for menu_open in (False, True):
                        dw, dh, _specs, _hits = plan_hud_dock(
                            scale=sc,
                            show_speed=True,
                            show_goal=True,
                            speed_menu_open=menu_open,
                        )
                        self.assertGreater(dw, 0)
                        self.assertGreater(dh, 0)
                        self.assertLess(dw, w // 2)
                        self.assertLess(dh, h // 4)


class DpiAndMultiMonitorManagerGateTests(unittest.TestCase):
    """Verify ManagerWindow dialogs and tabs clamp cleanly inside negative/scaled rcWork."""

    def test_manager_tabs_and_cozy_confirm_clamped_on_negative_monitor(self) -> None:
        import tkinter as tk

        with tempfile.TemporaryDirectory() as td:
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
                for tab_idx in range(len(app.notebook.tabs())):
                    app.notebook.select(tab_idx)
                    root.update_idletasks()
                # Split OVERLAY & HUD sections: general (clean page) + hud_overlay (pinned 2-tab bar)
                app.select_settings_section("general")
                root.update_idletasks()
                self.assertEqual(app._active_settings_section, "general")
                app.select_settings_section("hud_overlay")
                for hud_sub in ("status_bar", "noti_orders"):
                    app.select_hud_subtab(hud_sub)
                    root.update_idletasks()
                    self.assertEqual(app._active_hud_subtab, hud_sub)

                # Simulate negative-coordinate secondary monitor work area (-1920, 0, 0, 1040)
                neg_work = (-1920, 0, 0, 1040)
                with patch.object(
                    app._ui["CozyDropdown"],
                    "_popup_work_area",
                    staticmethod(lambda _w: neg_work),
                ):
                    dlg = app._show_cozy_confirm(
                        "Xác nhận",
                        "Kiểm tra căn vị trí trên màn hình phụ âm tọa độ.",
                        wait=False,
                    )
                    dlg.update_idletasks()
                    import re
                    geo = dlg.geometry()
                    m = re.match(r"^(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$", geo)
                    self.assertIsNotNone(m, f"Unexpected geometry string: {geo!r}")
                    w_px = int(m.group(1))
                    h_px = int(m.group(2))
                    px = int(m.group(3).lstrip("+"))
                    py = int(m.group(4).lstrip("+"))
                    self.assertGreaterEqual(px, neg_work[0])
                    self.assertLessEqual(px + w_px, neg_work[2])
                    self.assertGreaterEqual(py, neg_work[1])
                    self.assertLessEqual(py + h_px, neg_work[3])
                    dlg._finish(False)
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


if __name__ == "__main__":
    unittest.main()
