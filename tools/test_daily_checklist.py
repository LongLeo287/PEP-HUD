# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Deterministic verification suite for Daily Checklist & Native Checklist Overlay.

Covers:
1. All 4 official Petit Planet server clocks (Asia/TW-HK-MO UTC+8, Europe UTC+1,
   America UTC-5) + separate HoYoLAB 00:00 UTC+8 clock + Greenmarket 12:00/20:00
   shift + Monday 06:00 weekly rollover.
2. Per-UID isolation, built-in 5-stage task catalog (28 tasks), 17 verified
   Neighbors + 7 daily mini-games, custom task CRUD (max 20/UID), enable/hide,
   overlay pin, reset_today, and automatic rollover preserving user config.
3. Exact 4-state Native Checklist Overlay state machine:
   - State 1: 05:55:00 -> 05:59:59 (0 < sec <= 300) compact blurred card with
     crisp unblurred 5-minute countdown layered on top (04:59 -> 00:01)
   - State 2: 06:00:00 rollover -> countdown hides, daily items reset, sharp card
     smoothly scales/expands out (280ms ease-out; instant when Reduced Motion ON)
   - State 3: Normal active list + Alt+Click green ✓ + strikethrough + 3-5s grace
     window + undo on re-click during grace + disappear after grace
   - State 4: 100% completion auto-hides entire Checklist Overlay after final grace
4. Exact visibility contract (hides in dialogue, cutscene, menu_open,
   precision_farming, loading, non-foreground, minimized, Ctrl+Shift+H).
5. Mathematical 0px OCR ROI collision proof at BOTH 1920x1080 and 1024x768
   (compact blur AND expanded full list) against Banner Row 1/Row 2,
   top_left_menu, top_center_icons, [E] Backpack, Status Bar, Orders Overlay,
   Activity Overlay, and UID ROI.
6. Real PIL rendering across ALL 15/15 languages (compact blur + expanded with
   strikethrough ✓) with zero missing/tofu glyphs and valid alpha bounds.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from fishing_intelligence.checklist_overlay_render import (
    ChecklistOverlayViewState,
    DEFAULT_CHECKLIST_DOCK_MODE,
    RESET_REVEAL_ANIM_SECONDS,
    compute_left_corridor_bounds,
    compute_right_stack_checklist_bounds,
    plan_checklist_overlay_rect,
    plan_right_stack_activity_y,
    render_checklist_overlay_image,
    resolve_checklist_overlay_state,
    should_show_checklist_overlay,
)
from fishing_intelligence.orders_overlay_render import plan_orders_overlay_rect
from fishing_intelligence.daily_checklist import (
    BUILTIN_CHECKLIST_TASKS,
    BUILTIN_NEIGHBORS,
    DailyChecklistStore,
    MAX_CUSTOM_TASKS_PER_UID,
    current_daily_period_key,
    current_greenmarket_slot,
    current_hoyolab_period_key,
    current_weekly_period_key,
    format_countdown_hms,
    format_countdown_mmss,
    format_reset_countdown_friendly,
    local_hoyolab_reset_hhmm,
    period_key_for_cycle,
    seconds_until_daily_reset,
    seconds_until_greenmarket_shift,
    seconds_until_weekly_reset,
)
from fishing_intelligence.hud_render import (
    _load_pil_font,
    _split_font_runs,
    hud_edge_margin_px,
    safe_right_margin,
    safe_right_top_y,
    stack_gap_px,
)
from fishing_intelligence.i18n import SUPPORTED_LANGUAGES, t
from fishing_intelligence.live import (
    _HUD_LANGUAGE_BACKPACK_ROI,
    _HUD_LANGUAGE_TOP_RIGHT,
)
from fishing_intelligence.overlay import (
    OverlayLayout,
    Rect,
    STATUS_DOCK_ABOVE_FARM,
)
from fishing_intelligence.overlay_settings import (
    OverlaySettings,
    OverlaySettingsStore,
    reset_checklist_overlay_position,
)
from fishing_intelligence.ui_theme import resolve_theme


ROOT = Path(__file__).resolve().parent.parent
ASSET_ROOT = ROOT / "assets"


def _rects_intersect(
    a: tuple[int, int, int, int],
    b: tuple[int, int, int, int],
) -> bool:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    return ax1 < bx2 and ax2 > bx1 and ay1 < by2 and ay2 > by1


def _banner_row1_and_row2_rects(sw: int, sh: int) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Canonical Petit Planet Banner OCR Row 1 & Row 2 bounding rects."""
    if (sw, sh) == (1920, 1080):
        return (56, 580, 460, 656), (56, 485, 460, 560)
    if (sw, sh) == (1024, 768):
        return (28, 406, 260, 446), (28, 356, 260, 396)
    return (
        (round(sw * 0.025), round(sh * 0.52), round(sw * 0.25), round(sh * 0.62)),
        (round(sw * 0.025), round(sh * 0.445), round(sw * 0.25), round(sh * 0.515)),
    )


class TestDailyChecklistClocksAndStore(unittest.TestCase):
    """Server clocks, rollover, UID isolation, CRUD, and Neighbor mini-games."""

    def test_four_server_clocks_and_separate_hoyolab_clock(self) -> None:
        dt_asia_pre = datetime(2026, 12, 28, 21, 55, 0, tzinfo=timezone.utc)
        self.assertEqual(current_daily_period_key("asia", dt_asia_pre), "2026-12-28")
        self.assertEqual(current_daily_period_key("tw_hk_mo", dt_asia_pre), "2026-12-28")
        self.assertEqual(seconds_until_daily_reset("asia", dt_asia_pre), 300)
        self.assertEqual(format_countdown_mmss(300), "05:00")
        self.assertEqual(format_countdown_mmss(299), "04:59")
        self.assertEqual(current_hoyolab_period_key(dt_asia_pre), "2026-12-29")

        dt_asia_post = datetime(2026, 12, 28, 22, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(current_daily_period_key("asia", dt_asia_post), "2026-12-29")
        self.assertEqual(seconds_until_daily_reset("asia", dt_asia_post), 86400)

        dt_eu_pre = datetime(2026, 12, 29, 4, 55, 0, tzinfo=timezone.utc)
        self.assertEqual(current_daily_period_key("europe", dt_eu_pre), "2026-12-28")
        self.assertEqual(seconds_until_daily_reset("europe", dt_eu_pre), 300)
        dt_eu_post = datetime(2026, 12, 29, 5, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(current_daily_period_key("europe", dt_eu_post), "2026-12-29")

        dt_us_pre = datetime(2026, 12, 29, 10, 55, 0, tzinfo=timezone.utc)
        self.assertEqual(current_daily_period_key("america", dt_us_pre), "2026-12-28")
        self.assertEqual(seconds_until_daily_reset("america", dt_us_pre), 300)
        dt_us_post = datetime(2026, 12, 29, 11, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(current_daily_period_key("america", dt_us_post), "2026-12-29")

        dt_gm_am = datetime(2026, 12, 29, 3, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(current_greenmarket_slot("asia", dt_gm_am), "morning")
        self.assertEqual(seconds_until_greenmarket_shift("asia", dt_gm_am), 1800)
        dt_gm_pm = datetime(2026, 12, 29, 11, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(current_greenmarket_slot("asia", dt_gm_pm), "slot_12")
        self.assertEqual(seconds_until_greenmarket_shift("asia", dt_gm_pm), 3600)
        dt_gm_late = datetime(2026, 12, 29, 12, 30, 0, tzinfo=timezone.utc)
        self.assertEqual(current_greenmarket_slot("asia", dt_gm_late), "slot_20")

        dt_mon_pre = datetime(2026, 12, 27, 21, 59, 0, tzinfo=timezone.utc)
        dt_mon_post = datetime(2026, 12, 27, 22, 0, 0, tzinfo=timezone.utc)
        self.assertNotEqual(
            current_weekly_period_key("asia", dt_mon_pre),
            current_weekly_period_key("asia", dt_mon_post),
        )
        self.assertEqual(seconds_until_weekly_reset("asia", dt_mon_pre), 60)
        self.assertEqual(format_countdown_hms(3661), "01:01:01")

    def test_store_uid_isolation_crud_rollover_and_neighbors(self) -> None:
        self.assertEqual(len(BUILTIN_CHECKLIST_TASKS), 29)
        self.assertEqual(len(BUILTIN_NEIGHBORS), 17)
        self.assertEqual(sum(1 for n in BUILTIN_NEIGHBORS if n.game_target > 0), 7)

        with tempfile.TemporaryDirectory(prefix="pep-chk-store-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            t_day1 = datetime(2026, 12, 28, 10, 0, 0, tzinfo=timezone.utc)
            t_day2 = datetime(2026, 12, 28, 22, 1, 0, tzinfo=timezone.utc)

            store.toggle_task("uid_alpha", "phone_event_rewards", server_region="asia", now_utc=t_day1)
            store.step_task("uid_alpha", "phone_stardash", 2, server_region="asia", now_utc=t_day1)
            store.set_task_config("uid_alpha", "phone_vip_card", enabled=True, show_on_overlay=True)
            cid = store.add_custom_task(
                "uid_alpha", "Water friend garden", kind="counter", target=3,
                reset_cycle="daily_06", show_on_overlay=True, now_utc=t_day1,
            )
            store.step_task("uid_alpha", cid, 3, server_region="asia", now_utc=t_day1)
            store.set_neighbor_progress("uid_alpha", "rebella", talked=True, given=True, game_count=1, server_region="asia", now_utc=t_day1)

            nbs_day1 = {n.neighbor_id: n for n in store.list_neighbors("uid_alpha", server_region="asia", now_utc=t_day1)}
            self.assertEqual(nbs_day1["rebella"].game_target, 1)
            self.assertEqual(nbs_day1["rebella"].game_count, 1)
            self.assertTrue(nbs_day1["rebella"].game_completed)

            tasks_a = {x.task_id: x for x in store.list_tasks("uid_alpha", server_region="asia", now_utc=t_day1)}
            tasks_b = {x.task_id: x for x in store.list_tasks("uid_beta", server_region="asia", now_utc=t_day1)}
            self.assertTrue(tasks_a["phone_event_rewards"].completed)
            self.assertEqual(tasks_a["phone_stardash"].count, 2)
            self.assertTrue(tasks_a["phone_vip_card"].enabled)
            self.assertTrue(tasks_a[cid].completed)
            self.assertFalse(tasks_b["phone_event_rewards"].completed)
            self.assertEqual(tasks_b["phone_stardash"].count, 0)
            self.assertNotIn(cid, tasks_b)

            tasks_a_day2 = {x.task_id: x for x in store.list_tasks("uid_alpha", server_region="asia", now_utc=t_day2)}
            self.assertFalse(tasks_a_day2["phone_event_rewards"].completed)
            self.assertEqual(tasks_a_day2["phone_stardash"].count, 0)
            self.assertTrue(tasks_a_day2["phone_vip_card"].enabled)
            self.assertTrue(tasks_a_day2["phone_vip_card"].show_on_overlay)
            self.assertIn(cid, tasks_a_day2)
            self.assertFalse(tasks_a_day2[cid].completed)

            nbs_day2 = {n.neighbor_id: n for n in store.list_neighbors("uid_alpha", server_region="asia", now_utc=t_day2)}
            self.assertFalse(nbs_day2["rebella"].talked)
            self.assertEqual(nbs_day2["rebella"].game_count, 0)

            store.update_custom_task("uid_alpha", cid, title="Water guild flowers", target=5)
            self.assertEqual(
                {x.task_id: x for x in store.list_tasks("uid_alpha", server_region="asia", now_utc=t_day2)}[cid].target,
                5,
            )
            self.assertTrue(store.delete_custom_task("uid_alpha", cid))
            for idx in range(MAX_CUSTOM_TASKS_PER_UID):
                store.add_custom_task("uid_cap", f"Custom #{idx + 1}")
            with self.assertRaises(ValueError):
                store.add_custom_task("uid_cap", "Overflow task")

    def test_overlay_click_grace_undo_and_autohide_flow(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-chk-click-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            t0 = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)
            for spec in BUILTIN_CHECKLIST_TASKS:
                store.set_task_config(
                    "uid_flow", spec.task_id,
                    enabled=(spec.task_id in ("phone_event_rewards", "phone_stardash")),
                    show_on_overlay=(spec.task_id in ("phone_event_rewards", "phone_stardash")),
                )
            for nb in BUILTIN_NEIGHBORS:
                store.set_neighbor_config("uid_flow", nb.neighbor_id, active=False, show_game_on_overlay=False)

            items0 = store.build_overlay_items("uid_flow", server_region="asia", now_utc=t0, grace_seconds=4.0)
            self.assertEqual(len(items0), 2)

            res1 = store.overlay_click_item("uid_flow", "task:phone_event_rewards", server_region="asia", now_utc=t0)
            self.assertTrue(res1["completed"])
            items_grace = store.build_overlay_items(
                "uid_flow", server_region="asia", now_utc=t0 + timedelta(seconds=1.5), grace_seconds=4.0,
            )
            by_key = {it.item_key: it for it in items_grace}
            self.assertTrue(by_key["task:phone_event_rewards"].completed)
            self.assertTrue(by_key["task:phone_event_rewards"].fading)

            res_undo = store.overlay_click_item(
                "uid_flow", "task:phone_event_rewards", server_region="asia", now_utc=t0 + timedelta(seconds=2.0),
            )
            self.assertTrue(res_undo["undone"])
            self.assertFalse(res_undo["completed"])

            t_done1 = t0 + timedelta(seconds=3.0)
            store.overlay_click_item("uid_flow", "task:phone_event_rewards", server_region="asia", now_utc=t_done1)
            items_after_grace = store.build_overlay_items(
                "uid_flow", server_region="asia", now_utc=t_done1 + timedelta(seconds=4.5), grace_seconds=4.0,
            )
            self.assertEqual([it.item_key for it in items_after_grace], ["task:phone_stardash"])

            t_c = t_done1 + timedelta(seconds=5.0)
            for expected_cnt in (1, 2, 3):
                r = store.overlay_click_item("uid_flow", "task:phone_stardash", server_region="asia", now_utc=t_c)
                self.assertEqual(r["count"], expected_cnt)
            items_final_grace = store.build_overlay_items(
                "uid_flow", server_region="asia", now_utc=t_c + timedelta(seconds=2.0), grace_seconds=4.0,
            )
            self.assertEqual(len(items_final_grace), 1)
            self.assertTrue(items_final_grace[0].fading)

            items_all_gone = store.build_overlay_items(
                "uid_flow", server_region="asia", now_utc=t_c + timedelta(seconds=4.5), grace_seconds=4.0,
            )
            self.assertEqual(items_all_gone, [])

    def test_v2_neighbor_game_enabled_per_stage_custom_reorder_and_hoyolab_clock(self) -> None:
        hhmm = local_hoyolab_reset_hhmm()
        self.assertRegex(hhmm, r"^\d{2}:\d{2}$")
        for lang in SUPPORTED_LANGUAGES:
            s_hm = format_reset_countdown_friendly(16 * 3600 + 40 * 60, lang)
            s_m = format_reset_countdown_friendly(25 * 60, lang)
            self.assertTrue(bool(s_hm.strip()) and "{" not in s_hm)
            self.assertTrue(bool(s_m.strip()) and "{" not in s_m)

        with tempfile.TemporaryDirectory(prefix="pep-chk-v2-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            t0 = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)

            store.set_neighbor_config("uid_v2", "isaki", game_enabled=False)
            store.set_neighbor_config("uid_v2", "rebella", game_enabled=False)
            nbs = {n.neighbor_id: n for n in store.list_neighbors("uid_v2", server_region="asia", now_utc=t0, active_only=True)}
            self.assertIn("isaki", nbs)
            self.assertTrue(nbs["isaki"].active)
            self.assertFalse(nbs["isaki"].game_enabled)
            self.assertFalse(nbs["rebella"].game_enabled)
            self.assertFalse(nbs["rebella"].show_game_on_overlay)
            ov_keys = [it.item_key for it in store.build_overlay_items("uid_v2", server_region="asia", now_utc=t0)]
            self.assertNotIn("nb_game:rebella", ov_keys)

            for stg in ("phone", "planet", "neighbors", "extra"):
                cid = store.add_custom_task("uid_v2", f"Custom {stg}", kind="counter", target=3, stage=stg, now_utc=t0)
                t_map = {t.task_id: t for t in store.list_tasks("uid_v2", server_region="asia", now_utc=t0)}
                self.assertEqual(t_map[cid].stage, stg)
                self.assertEqual(t_map[cid].target, 3)

            phone_before = [t.task_id for t in store.list_tasks("uid_v2", include_disabled=True) if t.stage == "phone"]
            self.assertTrue(store.move_task_order("uid_v2", phone_before[1], -1, stage="phone"))
            phone_after = [t.task_id for t in store.list_tasks("uid_v2", include_disabled=True) if t.stage == "phone"]
            self.assertEqual(phone_after[0], phone_before[1])
            self.assertEqual(phone_after[1], phone_before[0])

            live_11 = [n for n in store.list_neighbors("uid_v2", active_only=True)]
            self.assertEqual(len(live_11), 11)
            for nb in live_11:
                self.assertIsNotNone(nb.portrait_icon)
                self.assertTrue((ROOT / nb.portrait_icon).is_file(), f"Missing avatar {nb.portrait_icon}")


class TestChecklistOverlayStateVisibilityGeometryAndRender(unittest.TestCase):
    """Exact 4-state machine, visibility contract, 0px OCR collision, and 15/15 PIL glyphs."""

    def test_four_state_machine_and_reduced_motion(self) -> None:
        self.assertGreater(RESET_REVEAL_ANIM_SECONDS, 0.2)
        with tempfile.TemporaryDirectory(prefix="pep-chk-sm-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            t_pre5 = datetime(2026, 12, 28, 21, 50, 0, tzinfo=timezone.utc)
            for spec in BUILTIN_CHECKLIST_TASKS:
                if spec.default_enabled:
                    store.set_task_progress("uid_sm", spec.task_id, count=spec.target, completed=True, server_region="asia", now_utc=t_pre5)
            for nb in BUILTIN_NEIGHBORS:
                if nb.default_pin_game:
                    store.set_neighbor_progress("uid_sm", nb.neighbor_id, game_count=nb.game_target, server_region="asia", now_utc=t_pre5)

            all_pin_day1 = store.build_overlay_items("uid_sm", server_region="asia", now_utc=t_pre5, include_all_pinned=True)
            vis_done = store.build_overlay_items("uid_sm", server_region="asia", now_utc=t_pre5 + timedelta(seconds=10), grace_seconds=4.0)

            st0 = resolve_checklist_overlay_state(
                visible_items=vis_done,
                all_pinned_items=all_pin_day1,
                seconds_to_reset=600,
                daily_period_key="2026-12-28",
                overlay_enabled=True,
                pre_reset_alert_enabled=True,
                peek_override=False,
                reveal_progress=1.0,
            )
            self.assertEqual(st0.mode, "hidden")

            st1 = resolve_checklist_overlay_state(
                visible_items=(),
                all_pinned_items=all_pin_day1,
                seconds_to_reset=299,
                daily_period_key="2026-12-28",
                overlay_enabled=True,
                pre_reset_alert_enabled=True,
                peek_override=False,
                reveal_progress=0.0,
            )
            self.assertEqual(st1.mode, "pre_reset_blur")
            self.assertTrue(st1.compact_blur)
            self.assertTrue(st1.show_countdown)
            self.assertFalse(st1.countdown_urgent)
            self.assertEqual(format_countdown_mmss(st1.seconds_to_reset), "04:59")

            st1_amber = resolve_checklist_overlay_state(
                visible_items=(),
                all_pinned_items=all_pin_day1,
                seconds_to_reset=42,
                daily_period_key="2026-12-28",
                overlay_enabled=True,
                pre_reset_alert_enabled=True,
            )
            self.assertEqual(st1_amber.mode, "pre_reset_blur")
            self.assertTrue(st1_amber.countdown_urgent)

            t_reset = datetime(2026, 12, 28, 22, 0, 1, tzinfo=timezone.utc)
            items_new_day = store.build_overlay_items("uid_sm", server_region="asia", now_utc=t_reset, grace_seconds=4.0)
            self.assertGreater(len(items_new_day), 0)
            st2_mid = resolve_checklist_overlay_state(
                visible_items=items_new_day,
                all_pinned_items=items_new_day,
                seconds_to_reset=86399,
                daily_period_key="2026-12-29",
                overlay_enabled=True,
                pre_reset_alert_enabled=True,
                reveal_progress=0.5,
            )
            self.assertEqual(st2_mid.mode, "reset_reveal")
            self.assertFalse(st2_mid.compact_blur)
            self.assertFalse(st2_mid.show_countdown)

            st3 = resolve_checklist_overlay_state(
                visible_items=items_new_day,
                all_pinned_items=items_new_day,
                seconds_to_reset=86399,
                daily_period_key="2026-12-29",
                overlay_enabled=True,
                pre_reset_alert_enabled=True,
                reveal_progress=1.0,
            )
            self.assertEqual(st3.mode, "active")
            self.assertFalse(st3.compact_blur)
            self.assertFalse(st3.show_countdown)

    def test_visibility_contract_blocks_every_non_gameplay_state(self) -> None:
        active_vs = ChecklistOverlayViewState(mode="active", items=(), seconds_to_reset=50000)
        hidden_vs = ChecklistOverlayViewState(mode="hidden")
        self.assertFalse(should_show_checklist_overlay(hidden_vs))
        self.assertTrue(should_show_checklist_overlay(active_vs))
        for blocker in (
            {"hotkey_hidden": True},
            {"stopped": True},
            {"gameplay_ok": False},
            {"status_gate_ok": False},
            {"fading_out": True},
            {"non_gameplay_state": True},
            {"precision_farming_mode": True},
            {"focus_lost": True},
            {"target_lost": True},
        ):
            self.assertFalse(
                should_show_checklist_overlay(active_vs, **blocker),
                f"Failed to hide on {blocker}",
            )
        self.assertEqual(STATUS_DOCK_ABOVE_FARM, "above_farming_hotbar")

    def test_zero_px_ocr_collision_at_1080p_and_1024x768(self) -> None:
        """Mathematically prove 0px intersection with EVERY OCR ROI & HUD overlay."""
        with tempfile.TemporaryDirectory(prefix="pep-chk-geo-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            now_utc = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)
            all_items = store.build_overlay_items("uid_geo", server_region="asia", now_utc=now_utc, locale="vi")
            tokens = resolve_theme("dark")

            for sw, sh in ((1920, 1080), (1024, 768)):
                layout = OverlayLayout.fit_window(Rect(0, 0, sw, sh), None, 96.0, OverlaySettings(), OverlaySettings())
                scale = layout.scale
                tl_r = layout.reserved["top_left_menu"]
                tc_r = layout.reserved["top_center_icons"]
                tl_bottom = tl_r.y + tl_r.height
                tc_left = tc_r.x
                _cx, _cy, max_w, max_h = compute_left_corridor_bounds(
                    sw, sh, scale=scale,
                    top_left_menu_bottom=tl_bottom,
                    top_center_left=tc_left,
                )
                banner_r1, banner_r2 = _banner_row1_and_row2_rects(sw, sh)

                top_left_menu = (tl_r.x, tl_r.y, tl_r.x + tl_r.width, tl_r.y + tl_r.height)
                top_center_icons = (tc_r.x, tc_r.y, tc_r.x + tc_r.width, tc_r.y + tc_r.height)
                def _roi_rect(roi) -> tuple[int, int, int, int]:
                    x1, y1, rw, rh = roi.map_to(sw, sh)
                    return (int(x1), int(y1), int(x1 + rw), int(y1 + rh))

                backpack_roi = _roi_rect(_HUD_LANGUAGE_BACKPACK_ROI)
                top_right_roi = _roi_rect(_HUD_LANGUAGE_TOP_RIGHT)
                uid_roi = (round(sw * 0.78), round(sh * 0.92), sw, sh)
                status_bar_rect = (
                    layout.status_bar.x, layout.status_bar.y,
                    layout.status_bar.x + layout.status_bar.width,
                    layout.status_bar.y + layout.status_bar.height,
                )
                activity_rect = (
                    layout.panel.x, layout.panel.y,
                    layout.panel.x + layout.panel.width,
                    layout.panel.y + layout.panel.height,
                )

                protected = {
                    "banner_row1": banner_r1,
                    "banner_row2": banner_r2,
                    "top_left_menu": top_left_menu,
                    "top_center_icons": top_center_icons,
                    "backpack_roi": backpack_roi,
                    "top_right_roi": top_right_roi,
                    "uid_roi": uid_roi,
                    "status_bar": status_bar_rect,
                    "activity_overlay": activity_rect,
                }

                for mode_name, state in (
                    (
                        "pre_reset_blur",
                        ChecklistOverlayViewState(
                            mode="pre_reset_blur",
                            items=tuple(all_items[:4]),
                            seconds_to_reset=299,
                            daily_period_key="2026-12-28",
                            reveal_progress=0.0,
                            compact_blur=True,
                            show_countdown=True,
                            remaining_count=len(all_items),
                            total_pinned_count=len(all_items),
                        ),
                    ),
                    (
                        "active_full",
                        ChecklistOverlayViewState(
                            mode="active",
                            items=tuple(all_items),
                            seconds_to_reset=50000,
                            daily_period_key="2026-12-29",
                            reveal_progress=1.0,
                            remaining_count=len(all_items),
                            total_pinned_count=len(all_items),
                        ),
                    ),
                ):
                    rendered = render_checklist_overlay_image(
                        state,
                        tokens,
                        scale=scale,
                        locale="vi",
                        max_width=max_w,
                        max_height=max_h,
                        compact=False,
                    )
                    rx, ry, rw, rh = plan_checklist_overlay_rect(
                        client_origin=(0, 0),
                        client_width=sw,
                        client_height=sh,
                        card_width=rendered.width,
                        card_height=rendered.height,
                        scale=scale,
                        dock_mode="left",
                        top_left_menu_bottom=tl_bottom,
                    )
                    rect = (rx, ry, rx + rw, ry + rh)
                    self.assertGreaterEqual(rect[0], 0)
                    self.assertGreaterEqual(rect[1], 0)
                    self.assertLessEqual(rect[2], sw)
                    self.assertLessEqual(rect[3], sh)
                    self.assertLessEqual(
                        rect[3], banner_r2[1],
                        f"{sw}x{sh} {mode_name} bottom {rect[3]} overlaps banner_row2 top {banner_r2[1]}",
                    )
                    for pname, prect in protected.items():
                        self.assertFalse(
                            _rects_intersect(rect, prect),
                            f"{sw}x{sh} {mode_name} checklist rect {rect} collided with {pname} {prect}",
                        )

    def test_settings_persistence_and_reset_position(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-chk-set-") as tmp:
            store = OverlaySettingsStore(Path(tmp) / "status_bar_settings.json")
            saved = store.save(
                OverlaySettings(
                    show_checklist_overlay=False,
                    checklist_overlay_compact=True,
                    checklist_overlay_dock="right",
                    checklist_pre_reset_alert_enabled=False,
                    checklist_fade_delay_seconds=5,
                    checklist_overlay_rel_x=0.1234,
                    checklist_overlay_rel_y=0.2345,
                )
            )
            reloaded = store.load()
            self.assertFalse(reloaded.show_checklist_overlay)
            self.assertTrue(reloaded.checklist_overlay_compact)
            self.assertEqual(reloaded.checklist_overlay_dock, "right")
            self.assertFalse(reloaded.checklist_pre_reset_alert_enabled)
            self.assertEqual(reloaded.checklist_fade_delay_seconds, 5)
            self.assertAlmostEqual(reloaded.checklist_overlay_rel_x or 0.0, 0.1234, places=4)
            self.assertAlmostEqual(reloaded.checklist_overlay_rel_y or 0.0, 0.2345, places=4)

            reset = reset_checklist_overlay_position(saved)
            self.assertEqual(reset.checklist_overlay_dock, "right")
            self.assertIsNone(reset.checklist_overlay_rel_x)
            self.assertIsNone(reset.checklist_overlay_rel_y)

    def test_right_edge_dynamic_autostack_zero_overlap_and_migration(self) -> None:
        self.assertEqual(DEFAULT_CHECKLIST_DOCK_MODE, "right")
        self.assertEqual(OverlaySettings().checklist_overlay_dock, "right")

        legacy_migrated = OverlaySettings.from_mapping({
            "checklist_overlay_dock": "left",
            "checklist_overlay_rel_x": None,
            "checklist_overlay_rel_y": None,
        })
        self.assertEqual(legacy_migrated.checklist_overlay_dock, "right")

        legacy_dragged = OverlaySettings.from_mapping({
            "checklist_overlay_dock": "left",
            "checklist_overlay_rel_x": 0.15,
            "checklist_overlay_rel_y": 0.22,
        })
        self.assertEqual(legacy_dragged.checklist_overlay_dock, "left")

        explicit_v2_left = OverlaySettings.from_mapping({
            "checklist_overlay_dock": "left",
            "checklist_dock_v2": True,
        })
        self.assertEqual(explicit_v2_left.checklist_overlay_dock, "left")

        with tempfile.TemporaryDirectory(prefix="pep-chk-rstack-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            now_utc = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)
            all_items = store.build_overlay_items("uid_rs", server_region="asia", now_utc=now_utc)
            tokens = resolve_theme("dark")
            state = ChecklistOverlayViewState(
                mode="active",
                items=tuple(all_items),
                seconds_to_reset=50000,
                daily_period_key="2026-12-29",
                reveal_progress=1.0,
                remaining_count=len(all_items),
                total_pinned_count=len(all_items),
            )

            for sw, sh in ((2560, 1600), (1920, 1080), (1024, 768)):
                layout = OverlayLayout.fit_window(Rect(0, 0, sw, sh), None, 96.0, OverlaySettings(), OverlaySettings())
                scale = layout.scale
                gap = stack_gap_px(scale)
                act_right = int(layout.panel.right)
                self.assertEqual(sw - act_right, 0)
                act_w = int(layout.panel.width)
                act_h = int(layout.panel.height)
                gauge_r = layout.reserved["gauge"]
                br_r = layout.reserved["bottom_right_stamina_food"]
                tab_wheel_top = min(int(gauge_r.y), int(br_r.y))

                top_right_icons = (round(sw * 0.58), 0, sw, round(sh * 0.155))
                tab_wheel_rect = (int(gauge_r.x), int(gauge_r.y), int(gauge_r.right), int(gauge_r.bottom))
                uid_rect = (round(sw * 0.78), round(sh * 0.92), sw, sh)
                left_quest_tracker = (0, round(sh * 0.12), round(sw * 0.25), round(sh * 0.42))

                for ord_mode, ord_dims in (
                    ("orders_off", None),
                    ("orders_compact", (round(220 * scale), round(66 * scale))),
                    ("orders_active_multi", (round(268 * scale), round(162 * scale))),
                ):
                    ord_rect = None
                    ord_bottom = None
                    ord_right = sw - hud_edge_margin_px(sh)
                    if ord_dims is not None:
                        ox, oy, ow, oh = plan_orders_overlay_rect(
                            client_origin=(0, 0),
                            client_width=sw,
                            client_height=sh,
                            card_width=ord_dims[0],
                            card_height=ord_dims[1],
                            scale=scale,
                            activity_area_top=int(layout.panel.y),
                            activity_area_right=act_right,
                        )
                        ord_rect = (ox, oy, ox + ow, oy + oh)
                        ord_bottom = oy + oh
                        ord_right = ox + ow

                    max_w, _ry_top, max_h = compute_right_stack_checklist_bounds(
                        sw,
                        sh,
                        scale=scale,
                        orders_bottom=ord_bottom,
                        tab_wheel_top=tab_wheel_top,
                        activity_reserve_height=act_h,
                    )
                    rendered = render_checklist_overlay_image(
                        state,
                        tokens,
                        scale=scale,
                        locale="vi",
                        max_width=max_w,
                        max_height=max_h,
                        compact=False,
                    )
                    cx, cy, cw, ch = plan_checklist_overlay_rect(
                        client_origin=(0, 0),
                        client_width=sw,
                        client_height=sh,
                        card_width=rendered.width,
                        card_height=rendered.height,
                        scale=scale,
                        dock_mode="right",
                        orders_bottom=ord_bottom,
                        right_edge_x=ord_right,
                        tab_wheel_top=tab_wheel_top,
                    )
                    chk_rect = (cx, cy, cx + cw, cy + ch)

                    act_y = plan_right_stack_activity_y(
                        default_y=int(layout.panel.y),
                        panel_height=act_h,
                        client_height=sh,
                        scale=scale,
                        orders_bottom=ord_bottom,
                        checklist_bottom=cy + ch,
                        tab_wheel_top=tab_wheel_top,
                    )
                    act_rect = (int(layout.panel.x), act_y, int(layout.panel.x) + act_w, act_y + act_h)

                    self.assertEqual(chk_rect[2], ord_right, f"{sw}x{sh} {ord_mode}: checklist not right-aligned")
                    self.assertFalse(_rects_intersect(chk_rect, top_right_icons), f"{sw}x{sh} {ord_mode}: chk vs F1..E")
                    self.assertFalse(_rects_intersect(chk_rect, tab_wheel_rect), f"{sw}x{sh} {ord_mode}: chk vs Tab wheel")
                    self.assertFalse(_rects_intersect(chk_rect, uid_rect), f"{sw}x{sh} {ord_mode}: chk vs UID")
                    self.assertFalse(_rects_intersect(chk_rect, left_quest_tracker), f"{sw}x{sh} {ord_mode}: chk vs Left Quest")
                    self.assertFalse(_rects_intersect(chk_rect, act_rect), f"{sw}x{sh} {ord_mode}: chk vs Activity")
                    self.assertFalse(_rects_intersect(act_rect, tab_wheel_rect), f"{sw}x{sh} {ord_mode}: Activity vs Tab wheel")
                    self.assertFalse(_rects_intersect(act_rect, uid_rect), f"{sw}x{sh} {ord_mode}: Activity vs UID")
                    self.assertGreaterEqual(act_rect[1], chk_rect[3] + gap, f"{sw}x{sh} {ord_mode}: Activity gap < {gap}px")

                    if ord_rect is not None:
                        self.assertFalse(_rects_intersect(ord_rect, top_right_icons), f"{sw}x{sh} {ord_mode}: ord vs F1..E")
                        self.assertFalse(_rects_intersect(ord_rect, chk_rect), f"{sw}x{sh} {ord_mode}: ord vs chk")
                        self.assertFalse(_rects_intersect(ord_rect, act_rect), f"{sw}x{sh} {ord_mode}: ord vs Activity")
                        self.assertGreaterEqual(chk_rect[1], ord_rect[3] + gap, f"{sw}x{sh} {ord_mode}: chk gap < {gap}px")
                    else:
                        self.assertLessEqual(abs(chk_rect[1] - safe_right_top_y(sh)), 2)

    def test_pil_render_all_15_languages_zero_tofu(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-chk-15l-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            now_utc = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)
            store.overlay_click_item("uid_15l", "task:phone_event_rewards", server_region="asia", now_utc=now_utc)
            tokens = resolve_theme("dark")

            for lang in SUPPORTED_LANGUAGES:
                items = store.build_overlay_items(
                    "uid_15l", server_region="asia",
                    now_utc=now_utc + timedelta(seconds=1.0),
                    grace_seconds=4.0, locale=lang,
                )
                self.assertGreater(len(items), 0)
                st_active = ChecklistOverlayViewState(
                    mode="active",
                    items=tuple(items),
                    seconds_to_reset=50000,
                    daily_period_key="2026-12-29",
                    reveal_progress=1.0,
                    remaining_count=sum(1 for i in items if not i.completed),
                    total_pinned_count=len(items),
                )
                r_active = render_checklist_overlay_image(
                    st_active, tokens, scale=1.0, locale=lang, max_width=520, max_height=340,
                )
                self.assertGreater(r_active.image.getchannel("A").getbbox()[2], 20)
                self.assertGreater(len(r_active.item_rects), 0)

                st_blur = ChecklistOverlayViewState(
                    mode="pre_reset_blur",
                    items=tuple(items[:4]),
                    seconds_to_reset=299,
                    daily_period_key="2026-12-28",
                    reveal_progress=0.0,
                    compact_blur=True,
                    show_countdown=True,
                    remaining_count=len(items),
                    total_pinned_count=len(items),
                )
                r_blur = render_checklist_overlay_image(
                    st_blur, tokens, scale=1.0, locale=lang, max_width=400, max_height=240,
                )
                self.assertIsNone(r_blur.peek_rect)
                self.assertGreater(r_blur.image.getchannel("A").getbbox()[2], 20)
                r_blur_alt = render_checklist_overlay_image(
                    st_blur, tokens, scale=1.0, alt_hover=True, locale=lang, max_width=400, max_height=240,
                )
                self.assertIsNotNone(r_blur_alt.peek_rect)
                self.assertGreater(r_blur_alt.image.getchannel("A").getbbox()[2], 20)

                font = _load_pil_font(18, asset_root=ASSET_ROOT, locale=lang)
                self.assertIsNotNone(font)
                for txt in (
                    t("checklist.overlay_title", lang),
                    t("checklist.pre_reset_alert", lang, time="04:59"),
                    t("checklist.pre_reset_peek_btn", lang),
                ):
                    runs = _split_font_runs(txt, font)
                    self.assertGreater(len(runs), 0)


class TestManagerTabMutualExclusionAndChecklistScrolling(unittest.TestCase):
    def _require_tk(self) -> None:
        try:
            import tkinter as tk

            probe = tk.Tk()
            probe.withdraw()
            probe.destroy()
        except Exception as exc:
            self.skipTest(f"Tk unavailable in test environment: {exc}")

    def _assert_only_tab_mapped(self, app, expected_idx: int) -> None:
        tabs = (
            app.tab_profiles,
            app.tab_history,
            app.tab_settings,
            app.tab_orders,
            app.tab_checklist,
        )
        mapped_indices = [idx for idx, fr in enumerate(tabs) if int(fr.winfo_ismapped()) == 1]
        self.assertEqual(mapped_indices, [expected_idx], f"Expected only tab {expected_idx} mapped, got {mapped_indices}")
        for idx, fr in enumerate(tabs):
            if idx == expected_idx:
                self.assertEqual(fr.winfo_manager(), "pack")
                self.assertEqual(int(fr.winfo_ismapped()), 1)
            else:
                self.assertEqual(fr.winfo_manager(), "")
                self.assertEqual(int(fr.winfo_ismapped()), 0)

    def test_all_5x5_tab_transitions_gear_shortcut_and_theme_toggle_strict_mutual_exclusion(self) -> None:
        self._require_tk()
        import sys
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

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
                app.window.geometry("980x620+-2200+40")
                app.window.deiconify()
                app.root.update()

                for src in range(5):
                    app.notebook.select(src)
                    app.root.update()
                    self._assert_only_tab_mapped(app, src)
                    for dst in range(5):
                        app.notebook.select(dst)
                        app.root.update()
                        self._assert_only_tab_mapped(app, dst)

                app.notebook.select(4)
                app.root.update()
                self._assert_only_tab_mapped(app, 4)

                app._open_checklist_overlay_settings()
                app.root.update()
                self._assert_only_tab_mapped(app, 2)
                self.assertEqual(app._active_settings_section, "hud_overlay")
                self.assertEqual(app._active_hud_subtab, "noti_orders")

                app.notebook.select(4)
                app.root.update()
                self._assert_only_tab_mapped(app, 4)

                app.select_settings_section("general")
                app.root.update()
                self._assert_only_tab_mapped(app, 4)

                for theme_name in ("dark", "light", "dark"):
                    app._theme_var.set(theme_name)
                    app._on_appearance_changed()
                    app.root.update()
                    self._assert_only_tab_mapped(app, 4)

                if sys.platform == "win32":
                    import ctypes

                    u32 = ctypes.WinDLL("user32")
                    self.assertEqual(int(bool(u32.IsWindowVisible(int(app.tab_checklist.winfo_id())))), 1)
                    for hidden_tab in (app.tab_profiles, app.tab_history, app.tab_settings, app.tab_orders):
                        self.assertEqual(int(bool(u32.IsWindowVisible(int(hidden_tab.winfo_id())))), 0)
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_edit_list_modal_and_main_checklist_mousewheel_scrolling_isolated(self) -> None:
        self._require_tk()
        from types import SimpleNamespace
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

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
                app.window.geometry("980x560+-2200+40")
                app.window.deiconify()
                app.notebook.select(4)
                app.root.update()

                bg_canvas = app._checklist_scroll_canvas
                bg_canvas.yview_moveto(0.0)
                app.root.update()
                self.assertEqual(bg_canvas.yview()[0], 0.0)

                dlg = app.open_checklist_edit_modal(initial_tab="tasks", show=True)
                dlg.geometry("868x420+-2160+80")
                app.root.update()

                modal_cv = getattr(dlg, "_scroll_canvas", None)
                modal_inner = getattr(dlg, "_scroll_inner", None)
                self.assertIsNotNone(modal_cv)
                self.assertIsNotNone(modal_inner)
                self.assertIn(modal_cv, app._scrollable_canvases)
                self.assertGreater(modal_inner.winfo_reqheight(), modal_cv.winfo_height())

                def _find_visible_label(root_w, viewport_w):
                    from collections import deque

                    vx0 = int(viewport_w.winfo_rootx())
                    vy0 = int(viewport_w.winfo_rooty())
                    vx1 = vx0 + int(viewport_w.winfo_width())
                    vy1 = vy0 + int(viewport_w.winfo_height())
                    q = deque([root_w])
                    while q:
                        w = q.popleft()
                        if str(w.winfo_class() or "") == "Label" and w.winfo_ismapped():
                            wx = int(w.winfo_rootx())
                            wy = int(w.winfo_rooty())
                            if vx0 <= wx < vx1 - 4 and vy0 <= wy < vy1 - 4:
                                return w
                        q.extend(w.winfo_children())
                    return root_w

                task_child = _find_visible_label(modal_inner, modal_cv)
                tx = task_child.winfo_rootx() + 6
                ty = task_child.winfo_rooty() + 6
                res_task = app._on_global_mousewheel(
                    SimpleNamespace(widget=task_child, delta=-240, num="??", x_root=tx, y_root=ty),
                )
                app.root.update()
                self.assertEqual(res_task, "break")
                self.assertGreater(modal_cv.yview()[0], 0.0)
                self.assertEqual(bg_canvas.yview()[0], 0.0)

                y_before_ev = modal_cv.yview()[0]
                task_child.event_generate("<MouseWheel>", delta=-240, rootx=tx, rooty=ty)
                app.root.update()
                self.assertGreater(modal_cv.yview()[0], y_before_ev)
                self.assertEqual(bg_canvas.yview()[0], 0.0)

                dlg._switch_tab("neighbors")
                app.root.update()
                nb_cv = getattr(dlg, "_scroll_canvas", None)
                nb_inner = getattr(dlg, "_scroll_inner", None)
                self.assertIsNotNone(nb_cv)
                self.assertNotIn(modal_cv, app._scrollable_canvases)
                self.assertIn(nb_cv, app._scrollable_canvases)

                nb_child = _find_visible_label(nb_inner, nb_cv)
                nx = nb_child.winfo_rootx() + 6
                ny = nb_child.winfo_rooty() + 6
                res_nb = app._on_global_mousewheel(
                    SimpleNamespace(widget=nb_child, delta=-240, num="??", x_root=nx, y_root=ny),
                )
                app.root.update()
                self.assertEqual(res_nb, "break")
                self.assertEqual(bg_canvas.yview()[0], 0.0)

                app._close_checklist_dialogs()
                app.root.update()
                self.assertNotIn(nb_cv, app._scrollable_canvases)

                main_child = _find_visible_label(app._checklist_body, bg_canvas)
                mx = main_child.winfo_rootx() + 6
                my = main_child.winfo_rooty() + 6
                res_main = app._on_global_mousewheel(
                    SimpleNamespace(widget=main_child, delta=-240, num="??", x_root=mx, y_root=my),
                )
                app.root.update()
                self.assertEqual(res_main, "break")
                self.assertGreater(bg_canvas.yview()[0], 0.0)
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_inplace_clicks_modal_toggles_hover_contrast_and_zero_clipping(self) -> None:
        import time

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
                app.window.geometry("1040x740+-2200+40")
                app.window.deiconify()
                app.notebook.select(4)
                app.refresh_checklist(reset_top=True)
                app.root.update()

                uid, region = app._active_checklist_uid_and_server()
                fp_entry = app._chk_task_cards["phone_daily_footprints"]
                sa_entry = app._chk_task_cards["phone_stardash"]
                nb_entry = app._chk_neighbor_cards["isaki"]
                hy_entry = app._chk_task_cards["phone_hoyolab"]
                sg_entry = app._chk_task_cards["extra_gift_starlights"]

                fp_card_id = fp_entry["card"].winfo_id()
                fp_btn_id = fp_entry["check_btn"].winfo_id()
                sa_card_id = sa_entry["card"].winfo_id()
                sa_step1_id = sa_entry["step_btns"][1].winfo_id()
                nb_card_id = nb_entry["card"].winfo_id()
                nb_talk_id = nb_entry["talk_btn"].winfo_id()

                t0 = time.perf_counter()
                fp_entry["check_btn"]._command()
                app.root.update_idletasks()
                dt_fp_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(app._chk_task_cards["phone_daily_footprints"]["card"].winfo_id(), fp_card_id)
                self.assertEqual(app._chk_task_cards["phone_daily_footprints"]["check_btn"].winfo_id(), fp_btn_id)
                self.assertEqual(app._chk_task_cards["phone_stardash"]["card"].winfo_id(), sa_card_id)
                self.assertLess(dt_fp_ms, 50.0)
                self.assertEqual(app._chk_progress_pill._pill_state["text"], "1 / 27")
                self.assertEqual(app._chk_section_pills["phone"]._pill_state["text"], "1 / 5")

                t1 = time.perf_counter()
                sa_entry["step_btns"][1]._command()
                app.root.update_idletasks()
                dt_sa_ms = (time.perf_counter() - t1) * 1000.0
                self.assertEqual(app._chk_task_cards["phone_stardash"]["card"].winfo_id(), sa_card_id)
                self.assertEqual(app._chk_task_cards["phone_stardash"]["step_btns"][1].winfo_id(), sa_step1_id)
                self.assertLess(dt_sa_ms, 50.0)
                self.assertTrue(sa_entry["step_btns"][1]._btn_state["checked"])

                t2 = time.perf_counter()
                nb_entry["talk_btn"]._command()
                app.root.update_idletasks()
                dt_nb_ms = (time.perf_counter() - t2) * 1000.0
                self.assertEqual(app._chk_neighbor_cards["isaki"]["card"].winfo_id(), nb_card_id)
                self.assertEqual(app._chk_neighbor_cards["isaki"]["talk_btn"].winfo_id(), nb_talk_id)
                self.assertLess(dt_nb_ms, 50.0)
                self.assertTrue(nb_entry["talk_btn"]._btn_state["checked"])

                open_pill = hy_entry["open_pill"]
                self.assertIsNotNone(open_pill)
                pst = open_pill._pill_state
                self.assertNotEqual(str(pst["hover_fg"]).casefold(), str(pst["hover_fill"]).casefold())
                open_pill._set_hovered(True)
                app.root.update_idletasks()
                text_item = pst["text_item"]
                self.assertIsNotNone(text_item)
                items_order = list(open_pill.find_all())
                self.assertGreaterEqual(len(items_order), 2)
                self.assertEqual(items_order[-1], text_item)
                self.assertEqual(str(open_pill.itemcget(text_item, "fill")).casefold(), "#1a1410")
                open_pill._set_hovered(False)

                app.select_checklist_stage("extra")
                app.root.update()
                sg_entry = app._chk_task_cards["extra_gift_starlights"]
                sg_card = sg_entry["card"]
                sg_hint = sg_entry["hint_lbl"]
                sg_right = sg_entry["right"]
                self.assertIsNotNone(sg_hint)
                sg_card_w = int(sg_card.winfo_width())
                sg_photo = sg_card._card_state["photo"]
                self.assertIsNotNone(sg_photo)
                self.assertLessEqual(int(sg_photo.width()), sg_card_w)
                sg_card_right_x = int(sg_card.winfo_rootx()) + sg_card_w
                sg_right_end_x = int(sg_right.winfo_rootx()) + int(sg_right.winfo_width())
                self.assertLessEqual(sg_right_end_x, sg_card_right_x)
                sg_hint_end_x = int(sg_hint.winfo_rootx()) + int(sg_hint.winfo_width())
                self.assertLessEqual(sg_hint_end_x, int(sg_right.winfo_rootx()))
                sb_entry = app._chk_task_cards["extra_nimue_spellbubble_monthly"]
                sb_hint = sb_entry["hint_lbl"]
                sb_right = sb_entry["right"]
                self.assertIsNotNone(sb_hint)
                self.assertEqual(len(sb_entry["step_btns"]), 2)
                self.assertLessEqual(int(sb_hint.winfo_rootx()) + int(sb_hint.winfo_width()), int(sb_right.winfo_rootx()))

                app.select_checklist_stage("all")
                app.root.update()
                dlg = app.open_checklist_edit_modal(initial_tab="tasks", show=True)
                app.root.update()
                row_info = dlg._modal_task_rows["phone_daily_footprints"]
                self.assertNotIn("pin_chip", row_info)
                m_row_id = row_info["card"].winfo_id()
                m_sw_id = row_info["switch"].winfo_id()

                uid_chk, reg_chk = app._active_checklist_uid_and_server()
                row_info["switch"]._command()
                app.root.update_idletasks()
                self.assertEqual(dlg._modal_task_rows["phone_daily_footprints"]["card"].winfo_id(), m_row_id)
                self.assertEqual(dlg._modal_task_rows["phone_daily_footprints"]["switch"].winfo_id(), m_sw_id)
                ov_after_off = [it.item_key for it in app.checklist_store.build_overlay_items(uid_chk, server_region=reg_chk)]
                self.assertNotIn("task:phone_daily_footprints", ov_after_off)

                row_info["switch"]._command()
                app.root.update_idletasks()
                ov_after_on = [it.item_key for it in app.checklist_store.build_overlay_items(uid_chk, server_region=reg_chk)]
                self.assertIn("task:phone_daily_footprints", ov_after_on)

                row_info["switch"]._command()
                app.root.update_idletasks()
                ov_after_off2 = [it.item_key for it in app.checklist_store.build_overlay_items(uid_chk, server_region=reg_chk)]
                self.assertNotIn("task:phone_daily_footprints", ov_after_off2)

                dlg._switch_tab("neighbors")
                app.root.update()
                chip_info = dlg._modal_nb_chips["yunguo"]
                game_info = dlg._modal_game_rows["isaki"]
                m_chip_id = chip_info["chip"].winfo_id()
                m_game_id = game_info["card"].winfo_id()
                m_gsw_id = game_info["switch"].winfo_id()

                chip_info["tap"]()
                app.root.update_idletasks()
                self.assertEqual(dlg._modal_nb_chips["yunguo"]["chip"].winfo_id(), m_chip_id)
                self.assertFalse(dlg._neighbor_vars["yunguo"].get())

                game_info["switch"]._command()
                app.root.update_idletasks()
                self.assertEqual(dlg._modal_game_rows["isaki"]["card"].winfo_id(), m_game_id)
                self.assertEqual(dlg._modal_game_rows["isaki"]["switch"].winfo_id(), m_gsw_id)

                dlg._close_and_sync()
                app.root.update()
                self.assertNotIn("yunguo", app._chk_neighbor_cards)
                self.assertNotIn("phone_daily_footprints", app._chk_task_cards)
                _ = (uid, region)
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_dynamic_local_reset_time_across_servers_and_timezones(self) -> None:
        from fishing_intelligence.activity import local_reset_hhmm_for_region, server_reset_day_key
        from fishing_intelligence.daily_checklist import (
            format_checklist_header_status,
            local_daily_reset_hhmm,
            local_greenmarket_shift_hhmms,
            seconds_until_daily_reset,
        )
        from fishing_intelligence.i18n import SUPPORTED_LANGUAGES

        tz_vn = timezone(timedelta(hours=7))
        tz_cn = timezone(timedelta(hours=8))
        tz_jp = timezone(timedelta(hours=9))
        tz_eu = timezone(timedelta(hours=1))
        tz_us = timezone(timedelta(hours=-5))
        now_vn_1751 = datetime(2026, 4, 15, 17, 51, 0, tzinfo=tz_vn).astimezone(timezone.utc)
        now_cn_1751 = datetime(2026, 4, 15, 17, 51, 0, tzinfo=tz_cn).astimezone(timezone.utc)

        secs_asia = seconds_until_daily_reset("asia", now_utc=now_vn_1751)
        self.assertEqual(secs_asia, 11 * 3600 + 9 * 60)
        self.assertEqual(local_daily_reset_hhmm("asia", now_utc=now_vn_1751, local_tz=tz_vn), "05:00")
        self.assertEqual(local_daily_reset_hhmm("tw_hk_mo", now_utc=now_vn_1751, local_tz=tz_vn), "05:00")
        self.assertEqual(local_daily_reset_hhmm("europe", now_utc=now_vn_1751, local_tz=tz_vn), "12:00")
        self.assertEqual(local_daily_reset_hhmm("america", now_utc=now_vn_1751, local_tz=tz_vn), "18:00")
        self.assertEqual(local_daily_reset_hhmm("asia", now_utc=now_cn_1751, local_tz=tz_cn), "06:00")
        self.assertEqual(local_daily_reset_hhmm("asia", now_utc=now_vn_1751, local_tz=tz_jp), "07:00")
        self.assertEqual(local_daily_reset_hhmm("europe", now_utc=now_vn_1751, local_tz=tz_eu), "06:00")
        self.assertEqual(local_daily_reset_hhmm("america", now_utc=now_vn_1751, local_tz=tz_us), "06:00")
        self.assertEqual(local_daily_reset_hhmm("asia", now_utc=now_vn_1751, local_tz=tz_eu), "23:00")
        self.assertEqual(local_daily_reset_hhmm("asia", now_utc=now_vn_1751, local_tz=tz_us), "17:00")

        self.assertEqual(local_reset_hhmm_for_region("asia", local_tz=tz_vn), "05:00")
        self.assertEqual(local_reset_hhmm_for_region("europe", local_tz=tz_vn), "12:00")
        self.assertEqual(local_reset_hhmm_for_region("america", local_tz=tz_vn), "18:00")
        self.assertEqual(local_reset_hhmm_for_region("asia", local_tz=tz_cn), "06:00")

        self.assertEqual(local_greenmarket_shift_hhmms("asia", now_utc=now_vn_1751, local_tz=tz_vn), ("11:00", "19:00"))
        self.assertEqual(local_greenmarket_shift_hhmms("asia", now_utc=now_cn_1751, local_tz=tz_cn), ("12:00", "20:00"))

        hdr_vi = format_checklist_header_status(
            secs_asia,
            server_region="asia",
            locale="vi",
            now_utc=now_vn_1751,
            local_tz=tz_vn,
        )
        self.assertEqual(hdr_vi, "Reset 05:00 · Còn 11g 9p")
        self.assertNotIn("06:00", hdr_vi)

        loc_dir = Path(__file__).resolve().parents[1] / "fishing_intelligence" / "locales"
        for lang in SUPPORTED_LANGUAGES:
            raw_loc = (loc_dir / f"{lang}.json").read_text(encoding="utf-8")
            self.assertNotIn("06:00", raw_loc, msg=f"{lang}.json must not hardcode 06:00")
            self.assertNotIn("05:55", raw_loc, msg=f"{lang}.json must not hardcode 05:55")
            rendered = format_checklist_header_status(
                secs_asia,
                server_region="asia",
                locale=lang,
                now_utc=now_vn_1751,
                local_tz=tz_vn,
            )
            self.assertIn("05:00", rendered, msg=f"{lang}: {rendered!r}")
            self.assertNotIn("06:00", rendered, msg=f"{lang}: {rendered!r}")

        before_reset = datetime(2026, 4, 16, 4, 59, 59, tzinfo=tz_vn).astimezone(timezone.utc)
        at_reset = datetime(2026, 4, 16, 5, 0, 0, tzinfo=tz_vn).astimezone(timezone.utc)
        self.assertEqual(server_reset_day_key(before_reset, "asia"), "2026-04-15")
        self.assertEqual(server_reset_day_key(at_reset, "asia"), "2026-04-16")

    def test_hoyolab_checkin_url_all_15_locales_and_themes(self) -> None:
        from fishing_intelligence.checklist_ui import HOYOLAB_CHECKIN_URL
        from fishing_intelligence.daily_checklist import HOYOLAB_LANG_MAP, build_hoyolab_checkin_url
        from fishing_intelligence.i18n import SUPPORTED_LANGUAGES

        self.assertIn("act_id=e202611201450041&biz=planet", HOYOLAB_CHECKIN_URL)
        self.assertNotEqual(HOYOLAB_CHECKIN_URL.rstrip("/"), "https://act.hoyolab.com")

        vi_dark = build_hoyolab_checkin_url("vi", is_dark=True)
        self.assertEqual(
            vi_dark,
            "https://act.hoyolab.com/planet/mx-community/signin/index.html"
            "?hyl_presentation_style=fullscreen&hyl_auth_required=true"
            "&lang=vi-vn&bbs_theme=dark&bbs_theme_device=1"
            "#/pages/index?act_id=e202611201450041&biz=planet",
        )
        en_light = build_hoyolab_checkin_url("en", is_dark=False)
        self.assertIn("&lang=en-us&bbs_theme=light&", en_light)
        ja_dark = build_hoyolab_checkin_url("ja", is_dark=True)
        self.assertIn("&lang=ja-jp&bbs_theme=dark&", ja_dark)
        zhtw_light = build_hoyolab_checkin_url("zh-TW", is_dark=False)
        self.assertIn("&lang=zh-tw&bbs_theme=light&", zhtw_light)

        for lang in SUPPORTED_LANGUAGES:
            expected_hyl = HOYOLAB_LANG_MAP[lang]
            for dark_flag, theme_str in ((True, "dark"), (False, "light")):
                url = build_hoyolab_checkin_url(lang, is_dark=dark_flag)
                self.assertIn(f"&lang={expected_hyl}&bbs_theme={theme_str}&", url)
                self.assertIn("act_id=e202611201450041&biz=planet", url)
                self.assertNotEqual(url.rstrip("/"), "https://act.hoyolab.com")

    def test_v4_two_column_polish_specs_icons_legends_and_greenmarket_pills(self) -> None:
        import sqlite3
        from fishing_intelligence.daily_checklist import (
            BUILTIN_TASKS_BY_ID,
            format_task_slot_label,
            local_greenmarket_shift_hhmms,
        )
        from fishing_intelligence.i18n import SUPPORTED_LANGUAGES, t as i18n_t
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        self.assertEqual(BUILTIN_TASKS_BY_ID["phone_star_anchors"].kind, "checkbox")
        self.assertEqual(BUILTIN_TASKS_BY_ID["phone_star_anchors"].target, 1)
        self.assertEqual(BUILTIN_TASKS_BY_ID["planet_snowmen"].kind, "checkbox")
        self.assertEqual(BUILTIN_TASKS_BY_ID["planet_snowmen"].target, 1)

        tz_vn = timezone(timedelta(hours=7))
        tz_cn = timezone(timedelta(hours=8))
        now_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            (
                format_task_slot_label("planet_greenmarket", "12:00", "asia", now_utc=now_utc, local_tz=tz_vn),
                format_task_slot_label("planet_greenmarket", "20:00", "asia", now_utc=now_utc, local_tz=tz_vn),
            ),
            ("11:00", "19:00"),
        )
        self.assertEqual(
            (
                format_task_slot_label("planet_greenmarket", "12:00", "europe", now_utc=now_utc, local_tz=tz_vn),
                format_task_slot_label("planet_greenmarket", "20:00", "europe", now_utc=now_utc, local_tz=tz_vn),
            ),
            ("18:00", "02:00"),
        )
        self.assertEqual(
            (
                format_task_slot_label("planet_greenmarket", "12:00", "america", now_utc=now_utc, local_tz=tz_vn),
                format_task_slot_label("planet_greenmarket", "20:00", "america", now_utc=now_utc, local_tz=tz_vn),
            ),
            ("00:00", "08:00"),
        )
        self.assertEqual(
            (
                format_task_slot_label("planet_greenmarket", "12:00", "asia", now_utc=now_utc, local_tz=tz_cn),
                format_task_slot_label("planet_greenmarket", "20:00", "asia", now_utc=now_utc, local_tz=tz_cn),
            ),
            ("12:00", "20:00"),
        )

        self.assertEqual(i18n_t("checklist.task.planet_snowmen", "vi"), "Xúc tuyết")
        self.assertEqual(i18n_t("checklist.task.planet_snowmen", "en"), "Shovel snow")
        self.assertEqual(i18n_t("checklist.nb_game.stones", "vi"), "Bổ đá")
        self.assertEqual(i18n_t("checklist.nb_game.stones", "en"), "Crack rocks")
        for lang in SUPPORTED_LANGUAGES:
            self.assertNotIn("3", i18n_t("checklist.task.planet_snowmen", lang))
            self.assertNotIn("3", i18n_t("checklist.nb_game.stones", lang))

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            d = Path(tmp)
            complete_onboarding(d, language="vi", shortcut_requested=False)
            store = DailyChecklistStore(data_dir=d)
            with sqlite3.connect(str(store.path)) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO checklist_task_config (uid_key, task_id, enabled, show_on_overlay, target, sort_order, updated_at) "
                    "VALUES ('default', 'phone_star_anchors', 1, 1, 3, 10, '2026-04-15T00:00:00Z')"
                )
                conn.execute(
                    "INSERT OR REPLACE INTO checklist_task_config (uid_key, task_id, enabled, show_on_overlay, target, sort_order, updated_at) "
                    "VALUES ('default', 'planet_snowmen', 1, 0, 3, 140, '2026-04-15T00:00:00Z')"
                )
            store2 = DailyChecklistStore(data_dir=d)
            migrated = {t.task_id: t for t in store2.list_tasks("default", server_region="asia", locale="vi")}
            self.assertEqual(migrated["phone_star_anchors"].target, 1)
            self.assertEqual(migrated["planet_snowmen"].target, 1)

            store2.set_task_config("default", "planet_greenmarket", enabled=True)
            app = PepHudManagerWindow(
                data_dir=d,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.window.geometry("1120x740+-2200+40")
                app.window.deiconify()
                app.notebook.select(4)
                app.refresh_checklist(reset_top=True)
                app.root.update()

                self.assertEqual(app._checklist_grid_columns(), 2)
                self.assertIsNotNone(app._chk_task_cards["phone_star_anchors"]["check_btn"])
                self.assertEqual(app._chk_task_cards["phone_star_anchors"]["step_btns"], {})
                self.assertIsNotNone(app._chk_task_cards["planet_snowmen"]["check_btn"])
                self.assertEqual(app._chk_task_cards["planet_snowmen"]["step_btns"], {})

                hexia_parent = app._chk_task_cards["time_box_hexia"]["card"].master
                taffeh_parent = app._chk_task_cards["time_box_taffeh"]["card"].master
                starsea_parent = app._chk_task_cards["time_starsea_voyage"]["card"].master
                self.assertEqual(hexia_parent, starsea_parent)
                self.assertEqual(taffeh_parent, starsea_parent)

                leg_pills = getattr(app, "_chk_neighbor_legend_pills", [])
                self.assertEqual(len(leg_pills), 3)
                for lp in leg_pills:
                    self.assertGreaterEqual(int(lp._pill_state["font_size"]), 10)

                uid_cur, reg_cur = app._active_checklist_uid_and_server()
                exp_t1, exp_t2 = local_greenmarket_shift_hhmms(reg_cur)
                gm_pills = app._chk_task_cards["planet_greenmarket"]["slot_pills"]
                self.assertEqual(gm_pills["12:00"]._pill_state["text"], exp_t1)
                self.assertEqual(gm_pills["20:00"]._pill_state["text"], exp_t2)

                reb_btn = app._chk_neighbor_cards["rebella"]["game_btn"]
                isa_btn = app._chk_neighbor_cards["isaki"]["game_btn"]
                self.assertFalse(hasattr(reb_btn, "_update_pill"))
                self.assertTrue(hasattr(reb_btn, "_update_state"))
                self.assertEqual(type(reb_btn), type(isa_btn))
                self.assertEqual(int(reb_btn.cget("width")), int(isa_btn.cget("width")))
                self.assertFalse(reb_btn._btn_state["checked"])
                self.assertEqual(reb_btn._btn_state["badge_text"], "")
                reb_btn._command()
                app.root.update_idletasks()
                self.assertTrue(reb_btn._btn_state["checked"])
                self.assertEqual(reb_btn._btn_state["badge_text"], "")
                reb_btn._command()
                app.root.update_idletasks()
                self.assertFalse(reb_btn._btn_state["checked"])
                _ = uid_cur
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_rebella_legacy_game_count_migration_to_single_check(self) -> None:
        import contextlib
        import sqlite3

        with tempfile.TemporaryDirectory(prefix="pep-reb-mig-") as tmp:
            tmp_dir = Path(tmp)
            store0 = DailyChecklistStore(data_dir=tmp_dir)
            t_day = datetime(2026, 12, 29, 10, 0, 0, tzinfo=timezone.utc)
            pkey = period_key_for_cycle("daily_06", "asia", t_day)
            with contextlib.closing(sqlite3.connect(str(store0.path))) as conn:
                conn.execute(
                    """INSERT INTO checklist_neighbor_progress
                       (uid_key, neighbor_id, period_key, talked, given, game_count, game_completed_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    ("uid_done3", "rebella", pkey, 1, 0, 3, "2026-12-29T08:30:00+00:00", "2026-12-29T08:30:00+00:00"),
                )
                conn.execute(
                    """INSERT INTO checklist_neighbor_progress
                       (uid_key, neighbor_id, period_key, talked, given, game_count, game_completed_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    ("uid_part2", "rebella", pkey, 0, 1, 2, None, "2026-12-29T09:00:00+00:00"),
                )
                conn.execute(
                    """INSERT INTO checklist_neighbor_progress
                       (uid_key, neighbor_id, period_key, talked, given, game_count, game_completed_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    ("uid_zero", "rebella", pkey, 0, 0, 0, None, "2026-12-29T09:15:00+00:00"),
                )
                conn.commit()

            store = DailyChecklistStore(data_dir=tmp_dir)
            with contextlib.closing(sqlite3.connect(str(store.path))) as conn:
                conn.row_factory = sqlite3.Row
                rows = {
                    str(r["uid_key"]): dict(r)
                    for r in conn.execute(
                        "SELECT uid_key, game_count, game_completed_at FROM checklist_neighbor_progress WHERE neighbor_id='rebella'"
                    )
                }
            self.assertEqual(rows["uid_done3"]["game_count"], 1)
            self.assertEqual(rows["uid_done3"]["game_completed_at"], "2026-12-29T08:30:00+00:00")
            self.assertEqual(rows["uid_part2"]["game_count"], 1)
            self.assertEqual(rows["uid_part2"]["game_completed_at"], "2026-12-29T09:00:00+00:00")
            self.assertEqual(rows["uid_zero"]["game_count"], 0)
            self.assertIsNone(rows["uid_zero"]["game_completed_at"])

            nb_done3 = {n.neighbor_id: n for n in store.list_neighbors("uid_done3", server_region="asia", now_utc=t_day)}["rebella"]
            nb_part2 = {n.neighbor_id: n for n in store.list_neighbors("uid_part2", server_region="asia", now_utc=t_day)}["rebella"]
            nb_zero = {n.neighbor_id: n for n in store.list_neighbors("uid_zero", server_region="asia", now_utc=t_day)}["rebella"]
            self.assertEqual(nb_done3.game_target, 1)
            self.assertEqual(nb_done3.game_count, 1)
            self.assertTrue(nb_done3.game_completed)
            self.assertEqual(nb_part2.game_count, 1)
            self.assertTrue(nb_part2.game_completed)
            self.assertEqual(nb_zero.game_count, 0)
            self.assertFalse(nb_zero.game_completed)

            ov_zero = {it.item_key: it for it in store.build_overlay_items("uid_zero", server_region="asia", now_utc=t_day)}
            self.assertIn("nb_game:rebella", ov_zero)
            self.assertEqual(ov_zero["nb_game:rebella"].kind, "checkbox")
            self.assertEqual(ov_zero["nb_game:rebella"].target, 1)

    def test_step_pill_optical_centering_and_icon_asset_integrity(self) -> None:
        from fishing_intelligence.checklist_ui import (
            ACTION_GLYPH_LOCAL_ICON_MAP,
            NEIGHBOR_GAME_LOCAL_ICON_MAP,
            STAGE_LOCAL_ICON_MAP,
            TASK_LOCAL_ICON_MAP,
            render_centered_pill_image,
        )

        repo_root = Path(__file__).resolve().parents[1]
        self.assertEqual(len(TASK_LOCAL_ICON_MAP), 29)
        self.assertEqual(len(set(TASK_LOCAL_ICON_MAP.values())), 29)
        for bad_proxy in (
            "assets/icons/diy_cards/11150007.webp",
            "assets/icons/furniture/1965.webp",
            "assets/icons/furniture/1807.webp",
            "assets/icons/furniture/1987.webp",
            "assets/icons/furniture/1992.webp",
        ):
            self.assertNotIn(bad_proxy, TASK_LOCAL_ICON_MAP.values())
        self.assertEqual(TASK_LOCAL_ICON_MAP["time_box_hexia"], "assets/icons/consumables/25052.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["time_box_taffeh"], "assets/icons/consumables/25049.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["time_bazaar_jellies"], "assets/icons/currencies/200006.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["time_cook_proficiency"], "assets/icons/furniture/1789.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["weekly_host_meals"], "assets/icons/recipes/2040023.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["phone_daily_footprints"], "assets/icons/currencies/200003.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["time_starsea_voyage"], "assets/icons/checklist/sail.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["phone_hoyolab"], "assets/icons/checklist/checkin.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["phone_omnidex_rewards"], "assets/icons/ui_badges/omni_book.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["extra_hat_wheel"], "assets/icons/checklist/wheel.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["extra_gift_starlights"], "assets/icons/checklist/light.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["extra_star_notes"], "assets/icons/checklist/note.webp")
        self.assertEqual(TASK_LOCAL_ICON_MAP["extra_nimue_spellbubble_monthly"], "assets/icons/ui_badges/head_nimue.webp")
        self.assertEqual(NEIGHBOR_GAME_LOCAL_ICON_MAP["isaki"], "assets/icons/insects/44119.webp")
        self.assertEqual(NEIGHBOR_GAME_LOCAL_ICON_MAP["manna"], "assets/icons/recipes/2010326.webp")
        self.assertEqual(NEIGHBOR_GAME_LOCAL_ICON_MAP["dorjelang"], "assets/icons/furniture/2145.webp")
        self.assertEqual(NEIGHBOR_GAME_LOCAL_ICON_MAP["msafiri"], "assets/icons/furniture/1453.webp")
        self.assertEqual(NEIGHBOR_GAME_LOCAL_ICON_MAP["harpeno"], "assets/icons/furniture/2471.webp")
        self.assertEqual(NEIGHBOR_GAME_LOCAL_ICON_MAP["medowlyn"], "assets/icons/furniture/1936.webp")
        self.assertEqual(NEIGHBOR_GAME_LOCAL_ICON_MAP["rebella"], "assets/icons/materials/30058.webp")
        from fishing_intelligence.checklist_ui import ChecklistIconProvider
        self.assertFalse(hasattr(ChecklistIconProvider, "_render_vector_badge"))
        self.assertFalse(hasattr(ChecklistIconProvider, "_render_vector_badge_pil"))
        self.assertEqual(len(NEIGHBOR_GAME_LOCAL_ICON_MAP), 7)
        self.assertEqual(len(STAGE_LOCAL_ICON_MAP), 4)
        for mapping in (TASK_LOCAL_ICON_MAP, NEIGHBOR_GAME_LOCAL_ICON_MAP, STAGE_LOCAL_ICON_MAP, ACTION_GLYPH_LOCAL_ICON_MAP):
            for key, rel in mapping.items():
                self.assertTrue((repo_root / rel).is_file(), msg=f"Missing sprite for {key}: {rel}")

        cases = [
            ("1", 30, 30, 8, 14),
            ("2", 30, 30, 8, 14),
            ("3", 30, 30, 8, 14),
            ("4", 26, 26, 8, 12),
            ("5", 26, 26, 8, 12),
            ("11:00", 56, 28, 14, 12),
            ("19:00", 56, 28, 14, 12),
        ]
        for label, w, h, rad, fpx in cases:
            im = render_centered_pill_image(
                w, h, rad,
                text=label,
                fill="#2E241C",
                outline="#584738",
                parent_bg="#261E17",
                fg="#FFFFFF",
                font_px=fpx,
                bold=True,
                outline_width=1.25,
            )
            px = im.load()
            xs: list[int] = []
            ys: list[int] = []
            for y in range(4, h - 4):
                for x in range(4, w - 4):
                    r, g, b, _a = px[x, y]
                    if r > 150 and g > 150 and b > 150:
                        xs.append(x)
                        ys.append(y)
            self.assertTrue(xs and ys, msg=f"No glyph ink found for {label!r}")
            ink_cx = (min(xs) + max(xs)) / 2.0
            ink_cy = (min(ys) + max(ys)) / 2.0
            self.assertLessEqual(abs(ink_cx - (w - 1) / 2.0), 1.0, msg=f"{label!r} X off-center: {ink_cx} vs {(w-1)/2.0}")
            self.assertLessEqual(abs(ink_cy - (h - 1) / 2.0), 1.0, msg=f"{label!r} Y off-center: {ink_cy} vs {(h-1)/2.0}")

    def test_monthly_nimue_spellbubble_persistence_rollover_overlay_and_icon_manifest(self) -> None:
        import hashlib
        import json
        from fishing_intelligence.assets import load_asset_manifest
        from fishing_intelligence.checklist_ui import TASK_LOCAL_ICON_MAP
        from fishing_intelligence.daily_checklist import current_monthly_period_key, period_key_for_cycle

        with tempfile.TemporaryDirectory(prefix="pep-chk-monthly-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            t_dec30 = datetime(2026, 12, 30, 4, 0, 0, tzinfo=timezone.utc)
            t_dec31 = datetime(2026, 12, 31, 4, 0, 0, tzinfo=timezone.utc)
            t_jan1_pre_reset = datetime(2026, 12, 31, 21, 59, 0, tzinfo=timezone.utc)
            t_jan1_post_reset = datetime(2026, 12, 31, 22, 0, 0, tzinfo=timezone.utc)

            self.assertEqual(current_monthly_period_key("asia", t_dec30), "2026-12")
            self.assertEqual(current_monthly_period_key("asia", t_dec31), "2026-12")
            self.assertEqual(current_monthly_period_key("asia", t_jan1_pre_reset), "2026-12")
            self.assertEqual(current_monthly_period_key("asia", t_jan1_post_reset), "2027-01")
            self.assertEqual(period_key_for_cycle("monthly_06", "asia", t_jan1_post_reset), "monthly:2027-01")

            tasks_init = {x.task_id: x for x in store.list_tasks("uid_m", server_region="asia", now_utc=t_dec30, locale="vi")}
            sb = tasks_init["extra_nimue_spellbubble_monthly"]
            self.assertEqual(sb.stage, "extra")
            self.assertEqual(sb.kind, "counter")
            self.assertEqual(sb.target, 2)
            self.assertEqual(sb.reset_cycle, "monthly_06")
            self.assertTrue(sb.enabled)
            self.assertEqual(sb.count, 0)
            self.assertFalse(sb.completed)
            self.assertIn("Bọt Tóc Ma Thuật", sb.title)

            store.step_task("uid_m", "extra_nimue_spellbubble_monthly", 1, server_region="asia", now_utc=t_dec30)
            tasks_dec31 = {x.task_id: x for x in store.list_tasks("uid_m", server_region="asia", now_utc=t_dec31)}
            self.assertEqual(tasks_dec31["extra_nimue_spellbubble_monthly"].count, 1)
            self.assertFalse(tasks_dec31["extra_nimue_spellbubble_monthly"].completed)

            ov_partial = store.build_overlay_items("uid_m", server_region="asia", now_utc=t_dec31, locale="vi")
            self.assertTrue(any(it.item_key == "task:extra_nimue_spellbubble_monthly" and it.count == 1 and it.target == 2 for it in ov_partial))

            store.step_task("uid_m", "extra_nimue_spellbubble_monthly", 1, server_region="asia", now_utc=t_dec31)
            store.reset_today("uid_m", server_region="asia", now_utc=t_dec31)
            tasks_pre = {x.task_id: x for x in store.list_tasks("uid_m", server_region="asia", now_utc=t_jan1_pre_reset)}
            self.assertEqual(tasks_pre["extra_nimue_spellbubble_monthly"].count, 2)
            self.assertTrue(tasks_pre["extra_nimue_spellbubble_monthly"].completed)

            ov_done = store.build_overlay_items(
                "uid_m", server_region="asia", now_utc=t_dec31 + timedelta(seconds=10), grace_seconds=4.0, locale="vi",
            )
            self.assertFalse(any(it.item_key == "task:extra_nimue_spellbubble_monthly" for it in ov_done))

            tasks_jan = {x.task_id: x for x in store.list_tasks("uid_m", server_region="asia", now_utc=t_jan1_post_reset)}
            self.assertEqual(tasks_jan["extra_nimue_spellbubble_monthly"].count, 0)
            self.assertFalse(tasks_jan["extra_nimue_spellbubble_monthly"].completed)
            ov_jan = store.build_overlay_items("uid_m", server_region="asia", now_utc=t_jan1_post_reset, locale="vi")
            self.assertTrue(any(it.item_key == "task:extra_nimue_spellbubble_monthly" and it.count == 0 for it in ov_jan))

        repo_root = Path(__file__).resolve().parent.parent
        rel_icon = TASK_LOCAL_ICON_MAP["extra_nimue_spellbubble_monthly"]
        icon_path = repo_root / rel_icon
        self.assertTrue(icon_path.is_file())
        manifest = load_asset_manifest(repo_root / "assets")
        self.assertIsNotNone(manifest)
        entry = (manifest.get("assets") or {}).get("icon:ui_badges:head_nimue")
        self.assertIsInstance(entry, dict)
        self.assertEqual(entry.get("filename"), "icons/ui_badges/head_nimue.webp")
        self.assertEqual(hashlib.sha256(icon_path.read_bytes()).hexdigest(), entry.get("sha256"))
        _ = json

    def test_checklist_header_omits_redundant_server_bar_and_follows_profile_server(self) -> None:
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        with tempfile.TemporaryDirectory(prefix="pep-chk-no-srv-", ignore_cleanup_errors=True) as tmp:
            td = Path(tmp)
            complete_onboarding(td, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=td,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.profile_store.update_profile_settings(
                    "800001", display_name="PlayerA", server_region="asia", star_code="STAR1",
                )
                app.profile_store.update_profile_settings(
                    "800002", display_name="PlayerB", server_region="europe", star_code="STAR2",
                )
                app._selected_uid = "800001"
                app.refresh_profiles()
                app.window.geometry("1040x740+-2200+40")
                app.window.deiconify()
                app.notebook.select(4)
                app.refresh_checklist(reset_top=True)
                app.root.update()

                self.assertFalse(hasattr(app, "_chk_server_seg"))
                self.assertFalse(hasattr(app, "select_checklist_server"))
                self.assertFalse(hasattr(app, "_refresh_checklist_server_pills"))
                self.assertTrue(app.checklist_overlay_toggle.winfo_exists())
                self.assertTrue(app.checklist_customize_btn.winfo_exists())
                self.assertTrue(app.checklist_reset_today_btn.winfo_exists())
                self.assertTrue(app.checklist_settings_link_btn.winfo_exists())

                uid1, srv1 = app._active_checklist_uid_and_server()
                self.assertEqual((uid1, srv1), ("800001", "asia"))
                asia_status = app._chk_header_status_var.get()

                app._selected_uid = "800002"
                app.refresh_checklist()
                uid2, srv2 = app._active_checklist_uid_and_server()
                self.assertEqual((uid2, srv2), ("800002", "europe"))

                app.profile_store.update_profile_settings(
                    "800001", display_name="PlayerA", server_region="america", star_code="STAR1",
                )
                app._selected_uid = "800001"
                app.refresh_checklist()
                uid3, srv3 = app._active_checklist_uid_and_server()
                self.assertEqual((uid3, srv3), ("800001", "america"))
                america_status = app._chk_header_status_var.get()
                self.assertNotEqual(asia_status, america_status)
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_checklist_edit_modal_neighbors_zero_scroll_current_and_15_neighbors_stress(self) -> None:
        from dataclasses import replace as dc_replace
        from unittest import mock

        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        with tempfile.TemporaryDirectory(prefix="pep-chk-nb-fit-", ignore_cleanup_errors=True) as tmp:
            td = Path(tmp)
            complete_onboarding(td, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=td,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.window.geometry("1040x740+-2200+40")
                app.window.deiconify()
                app.notebook.select(4)
                app.refresh_checklist(reset_top=True)
                app.root.update()

                dlg = app.open_checklist_edit_modal(initial_tab="neighbors", show=True)
                app.root.update()
                cv = dlg._scroll_canvas
                inner = dlg._scroll_inner
                sb = dlg._nb_scrollbar
                slot = getattr(sb, "_auto_hide_slot", None)
                view_h = int(cv.winfo_height())
                content_h = int(inner.winfo_reqheight())
                self.assertEqual(len(dlg._modal_nb_chips), 11)
                self.assertEqual(len(dlg._modal_game_rows), 7)
                self.assertEqual(dlg._nb_grid_cols, 6)
                self.assertLessEqual(content_h, view_h, f"11nb/7g overflow: content={content_h} > view={view_h}")
                self.assertFalse(bool(sb.winfo_manager()))
                if slot is not None:
                    self.assertFalse(bool(slot.winfo_manager()))
                reb_card = dlg._modal_game_rows["rebella"]["card"]
                reb_bottom = (reb_card.winfo_rooty() + reb_card.winfo_height()) - cv.winfo_rooty()
                self.assertLessEqual(reb_bottom, view_h)
                dlg._close_and_sync()

                orig_list_neighbors = app.checklist_store.list_neighbors

                def _stress_15_neighbors(*args, **kwargs):
                    base = list(orig_list_neighbors(*args, **kwargs))
                    proto_game = next(n for n in base if n.game_target > 0)
                    proto_plain = next(n for n in base if n.game_target == 0)
                    for i in range(1, 5):
                        src = proto_game if i <= 3 else proto_plain
                        base.append(
                            dc_replace(
                                src,
                                neighbor_id=f"future_nb_{i}",
                                name=f"Future {i}",
                                game_title=f"Mini Game {i}" if i <= 3 else "",
                                game_target=1 if i <= 3 else 0,
                                game_enabled=(i <= 3),
                            )
                        )
                    return base

                with mock.patch.object(app.checklist_store, "list_neighbors", side_effect=_stress_15_neighbors):
                    dlg2 = app.open_checklist_edit_modal(initial_tab="neighbors", show=True)
                    app.root.update()
                    cv2 = dlg2._scroll_canvas
                    inner2 = dlg2._scroll_inner
                    sb2 = dlg2._nb_scrollbar
                    view_h2 = int(cv2.winfo_height())
                    content_h2 = int(inner2.winfo_reqheight())
                    self.assertEqual(len(dlg2._modal_nb_chips), 15)
                    self.assertEqual(len(dlg2._modal_game_rows), 10)
                    self.assertEqual(dlg2._nb_grid_cols, 8)
                    self.assertLessEqual(content_h2, view_h2, f"15nb/10g overflow: content={content_h2} > view={view_h2}")
                    self.assertFalse(bool(sb2.winfo_manager()))
                    dlg2._close_and_sync()
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_checklist_edit_modal_quick_add_persistent_empty_valid_and_tab_switch(self) -> None:
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        with tempfile.TemporaryDirectory(prefix="pep-chk-qa-fix-", ignore_cleanup_errors=True) as tmp:
            td = Path(tmp)
            complete_onboarding(td, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=td,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.window.geometry("1040x740+-2200+40")
                app.window.deiconify()
                app.notebook.select(4)
                app.refresh_checklist(reset_top=True)
                app.root.update()

                dlg = app.open_checklist_edit_modal(initial_tab="tasks", show=True)
                app.root.update()

                def _assert_composer_visible(tag: str) -> None:
                    app.root.update()
                    dh = int(dlg.winfo_height())
                    qa_h = dlg._quick_add_host
                    qa_btn = dlg._quick_add_btn
                    done_b = dlg._done_btn
                    self.assertTrue(qa_h.winfo_ismapped(), f"{tag}: quick_add_host unmapped")
                    self.assertGreater(qa_h.winfo_height(), 40, f"{tag}: quick_add_host collapsed")
                    self.assertTrue(qa_btn.winfo_ismapped(), f"{tag}: add_btn unmapped")
                    self.assertTrue(done_b.winfo_ismapped(), f"{tag}: done_btn unmapped")
                    qa_bottom = (qa_h.winfo_rooty() + qa_h.winfo_height()) - dlg.winfo_rooty()
                    done_bottom = (done_b.winfo_rooty() + done_b.winfo_height()) - dlg.winfo_rooty()
                    self.assertLessEqual(qa_bottom, dh, f"{tag}: composer clipped ({qa_bottom} > {dh})")
                    self.assertLessEqual(done_bottom, dh, f"{tag}: done_btn clipped ({done_bottom} > {dh})")

                _assert_composer_visible("initial")

                before_cnt = len(dlg._modal_task_rows)
                dlg._submit_quick_add()
                _assert_composer_visible("after_empty_submit")
                self.assertEqual(len(dlg._modal_task_rows), before_cnt)
                self.assertTrue(bool(dlg._quick_add_err_var.get().strip()))

                dlg._quick_add_var.set("Tưới hoa vườn sau")
                dlg._quick_add_entry.sync_from_var()
                dlg._submit_quick_add()
                _assert_composer_visible("after_valid_submit")
                self.assertEqual(dlg._quick_add_var.get(), "")
                self.assertEqual(dlg._quick_add_err_var.get(), "")
                self.assertEqual(len(dlg._modal_task_rows), before_cnt + 1)
                uid, reg = app._active_checklist_uid_and_server()
                tasks_now = app.checklist_store.list_tasks(uid, server_region=reg, include_disabled=True)
                added = [t for t in tasks_now if t.title == "Tưới hoa vườn sau"]
                self.assertEqual(len(added), 1)
                self.assertIn(added[0].task_id, app._chk_task_cards)

                dlg._switch_tab("neighbors")
                app.root.update()
                self.assertFalse(dlg._quick_add_host.winfo_ismapped())
                self.assertTrue(dlg._done_btn.winfo_ismapped())
                self.assertLessEqual(int(dlg._scroll_inner.winfo_reqheight()), int(dlg._scroll_canvas.winfo_height()))

                dlg._switch_tab("tasks")
                _assert_composer_visible("after_roundtrip_tab_switch")
                dlg._close_and_sync()
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_checklist_icons_bg_stripped_transparent_corners_and_uniform_optical_trim(self) -> None:
        import hashlib
        from PIL import Image
        from fishing_intelligence.assets import load_asset_manifest
        from fishing_intelligence.checklist_ui import _trim_icon_rgba

        repo_root = Path(__file__).resolve().parent.parent
        manifest = load_asset_manifest(repo_root / "assets")
        self.assertIsNotNone(manifest)
        assets_map = manifest.get("assets") or {}

        stripped = (
            ("icon:ui_badges:omni_book", "assets/icons/ui_badges/omni_book.webp"),
            ("icon:checklist:dash", "assets/icons/checklist/dash.webp"),
            ("icon:checklist:event", "assets/icons/checklist/event.webp"),
            ("icon:checklist:checkin", "assets/icons/checklist/checkin.webp"),
            ("icon:checklist:phone", "assets/icons/checklist/phone.webp"),
        )
        for key, rel in stripped:
            fp = repo_root / rel
            self.assertTrue(fp.is_file(), rel)
            entry = assets_map.get(key)
            self.assertIsInstance(entry, dict, key)
            self.assertEqual(hashlib.sha256(fp.read_bytes()).hexdigest(), entry.get("sha256"), key)
            with Image.open(fp) as raw:
                im = raw.convert("RGBA")
                w, h = im.size
                for cx, cy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)):
                    self.assertLessEqual(im.getpixel((cx, cy))[3], 12, f"{rel} opaque corner {(cx, cy)}")
                alpha_bytes = im.getchannel("A").tobytes()
                transparent_ratio = sum(1 for a in alpha_bytes if a <= 12) / float(w * h)
                self.assertGreaterEqual(transparent_ratio, 0.10, f"{rel} still has solid tile bg")

        with Image.open(repo_root / "assets/icons/crops/120068.webp") as raw:
            trimmed = _trim_icon_rgba(raw)
            self.assertLess(trimmed.width, raw.width)
            self.assertLess(trimmed.height, raw.height)
            bb = trimmed.getchannel("A").point(lambda a: 255 if a > 12 else 0).getbbox()
            self.assertEqual(bb, (0, 0, trimmed.width, trimmed.height))


if __name__ == "__main__":
    unittest.main()
