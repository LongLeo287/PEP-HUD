# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused regression tests for smooth Status Bar Row 3 auto-hide & reveal motion."""

from __future__ import annotations

import sys
import unittest
from unittest import mock

from fishing_intelligence import overlay as ov
from fishing_intelligence.hud_render import (
    StatusPillSpec,
    StatusTextRun,
    pil_available,
    render_status_bar_image,
)
from fishing_intelligence.overlay_settings import (
    ROW3_AUTO_HIDE_OPTIONS,
    OverlaySettings,
    StatusSettings,
)
from fishing_intelligence.ui_theme import resolve_theme


class _FakeRoot:
    """Headless deterministic Tk root stub for animation timer verification."""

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


class _FakeToplevel:
    def __init__(self) -> None:
        self.visible = True
        self.geometries: list[str] = []

    def geometry(self, spec: str) -> None:
        self.geometries.append(spec)

    def deiconify(self) -> None:
        self.visible = True

    def withdraw(self) -> None:
        self.visible = False


class _FakeCanvas:
    def __init__(self) -> None:
        self.configured: dict[str, object] = {}
        self.items: dict[int, dict[str, object]] = {}
        self._next_id = 1

    def configure(self, **kwargs) -> None:
        self.configured.update(kwargs)

    def delete(self, tag: str) -> None:
        if tag == "all":
            self.items.clear()
            return
        for item_id in [k for k, v in self.items.items() if tag in v.get("tags", ())]:
            self.items.pop(item_id, None)

    def create_rectangle(self, *args, **kwargs) -> int:
        iid = self._next_id
        self._next_id += 1
        self.items[iid] = {"kind": "rect", "args": args, "tags": kwargs.get("tags", ())}
        return iid

    def create_text(self, *args, **kwargs) -> int:
        iid = self._next_id
        self._next_id += 1
        self.items[iid] = {"kind": "text", "args": args, "tags": kwargs.get("tags", ())}
        return iid

    def create_image(self, *args, **kwargs) -> int:
        iid = self._next_id
        self._next_id += 1
        self.items[iid] = {"kind": "image", "args": args, "tags": kwargs.get("tags", ())}
        return iid

    def itemconfigure(self, _tag: str, **_kwargs) -> None:
        pass


class _FakeFont:
    def __init__(self, **_kwargs) -> None:
        self._px = abs(int(_kwargs.get("size", -12)))

    def measure(self, text: str) -> int:
        return max(1, len(str(text)) * max(6, round(self._px * 0.55)))

    def metrics(self, name: str) -> int:
        if name == "linespace":
            return max(12, self._px + 4)
        return self._px


def _make_view(*, fish: int = 4, wood: int = 3, apple: int = 2) -> ov.OverlayViewModel:
    counts: dict[str, str] = {"fish": str(fish)}
    gather: dict[str, str] = {}
    if wood > 0:
        gather["gather_wood"] = str(wood)
    if apple > 0:
        gather["gather_fruit"] = str(apple)
    counts.update(gather)
    return ov.OverlayViewModel(
        session_state="ACTIVE",
        current_fish="—",
        catch_count="—",
        stamina_before="—",
        stamina_after="—",
        stamina_delta="—",
        food_item="—",
        food_count="—",
        confidence="100%",
        status="active",
        activity_clock="12:34:56",
        activity_playtime="00:10:00",
        activity_counts=counts,
        status_sections=ov.StatusSections(
            clock="12:34:56",
            playtime="00:10:00",
            stamina_current=180,
            stamina_spent_today=20,
            fauna_counts={"fish": str(fish)},
            gather_counts=gather,
        ),
    )


def _make_status_stub(*, auto_hide_s: int = 10, mono_ref: list[float] | None = None):
    mono = mono_ref if mono_ref is not None else [100.0]
    root = _FakeRoot()
    cfg = StatusSettings(
        visible=True,
        show_status_gather_row=True,
        row3_auto_hide_seconds=auto_hide_s,
        language="vi",
    )
    overlay = ov.DesktopOverlay.__new__(ov.DesktopOverlay)
    overlay.root = root
    overlay.status_root = _FakeToplevel()
    overlay._status_canvas = _FakeCanvas()
    overlay._stopped = False
    overlay._clock = lambda: mono[0]
    overlay._now_monotonic = lambda: mono[0]
    overlay.status_settings = cfg
    overlay.settings = OverlaySettings(language="vi")
    overlay._status_visible = True
    overlay._status_per_pixel_active = False
    overlay._status_native_hwnd = None
    overlay._status_native_rect = None
    overlay._status_geometry = None
    overlay._status_draw_key = None
    overlay._status_layered_image = None
    overlay._status_layered_key = None
    overlay._status_layered_surface = None
    overlay._status_content_size = (0, 0)
    overlay._status_rect = None
    overlay._status_bar_radius = None
    overlay._status_bar_box = None
    overlay._status_applied_region = None
    overlay._status_anim_bottom_y = None
    overlay._status_slide_anim = None
    overlay._status_slide_after_id = None
    overlay._status_fade_anim = None
    overlay._status_fade_after_id = None
    overlay._status_current_alpha = 0.80
    overlay._status_viewport_sig = None
    overlay._row3_last_gather_snapshot = None
    overlay._row3_last_activity_at = None
    overlay._row3_auto_hide_active_val = 0
    overlay._row3_auto_hidden = False
    overlay._row3_anim = None
    overlay._row3_anim_after_id = None
    overlay._row3_anim_progress = 1.0
    overlay._row3_target_progress = 1.0
    overlay._row3_motion_initialized = False
    overlay._status_row3_last_alpha = 1.0
    overlay._status_idle_last_counts_snapshot = None
    overlay._status_idle_last_activity_at = None
    overlay._status_idle_auto_hide_active_val = 0
    overlay._status_idle_collapsed = False
    overlay._ui_font_family = "Segoe UI"
    overlay._asset_root = None
    overlay._card_scale = 1.0
    overlay._watermark_visible = False
    overlay._farm_timer_visible = False
    overlay._sync_status_watermark = lambda *_a, **_k: None
    overlay._sync_farm_timer_dock = lambda *_a, **_k: None

    layout = ov.OverlayLayout.fit_window(
        ov.Rect(0, 0, 1920, 1080),
        ov.Rect(0, 0, 1920, 1040),
        1.0,
        overlay.settings,
        cfg,
    )
    return overlay, layout, root, mono


class TestRow3SmoothMotion(unittest.TestCase):
    def test_row3_collapse_and_reveal_monotonic_easing_bottom_anchor_and_zero_idle_renders(self) -> None:
        mono = [100.0]
        overlay, layout, root, _mono = _make_status_stub(auto_hide_s=10, mono_ref=mono)
        view = _make_view(fish=5, wood=3, apple=2)
        overlay._last_view = (layout, view)

        # Timing parameters match 220-280ms @ 30-40 FPS spec
        self.assertGreaterEqual(overlay._ROW3_MOTION_ANIM_S, 0.22)
        self.assertLessEqual(overlay._ROW3_MOTION_ANIM_S, 0.28)
        fps = 1000.0 / overlay._ROW3_ANIM_TICK_MS
        self.assertGreaterEqual(fps, 30.0)
        self.assertLessEqual(fps, 40.0)

        with (
            mock.patch.object(sys, "platform", "linux"),
            mock.patch("tkinter.font.Font", _FakeFont),
        ):
            # Initial steady state: Row 3 fully visible
            r_init = overlay._render_status_model(layout, view)
            overlay._draw_status(r_init)
            overlay._position_status_bar(layout)
            self.assertFalse(overlay._row3_auto_hidden)
            self.assertAlmostEqual(overlay._row3_anim_progress, 1.0, places=4)
            self.assertIsNone(overlay._row3_anim)
            full_rect = overlay._status_native_rect
            self.assertIsNotNone(full_rect)
            anchor_bottom = full_rect[1] + full_rect[3]
            full_h = full_rect[3]

            # 1) Advance past 10s auto-hide timeout -> starts smooth collapse animation (1.0 -> 0.0)
            mono[0] = 110.5
            r_start_hide = overlay._render_status_model(layout, view)
            overlay._draw_status(r_start_hide)
            overlay._position_status_bar(layout)
            self.assertTrue(overlay._row3_auto_hidden)
            self.assertIsNotNone(overlay._row3_anim)
            self.assertIsNotNone(overlay._row3_anim_after_id)
            self.assertEqual(root.timers[overlay._row3_anim_after_id][0], overlay._ROW3_ANIM_TICK_MS)

            collapse_heights: list[int] = [full_h]
            collapse_alphas: list[float] = [overlay._status_row3_last_alpha]
            for dt in (0.04, 0.08, 0.12, 0.16, 0.20, 0.25):
                mono[0] = 110.5 + dt
                overlay._step_row3_anim(now=mono[0])
                rect = overlay._status_native_rect
                self.assertIsNotNone(rect)
                # Bottom edge stays anchored rock-solid (0px drift!) on every single frame
                self.assertEqual(rect[1] + rect[3], anchor_bottom)
                self.assertIsNone(overlay._status_slide_anim)
                collapse_heights.append(rect[3])
                collapse_alphas.append(overlay._status_row3_last_alpha)

            base_h = collapse_heights[-1]
            self.assertLess(base_h, full_h)
            # Strictly intermediate frames exist (no abrupt 1-frame snap)
            self.assertTrue(any(base_h < h < full_h for h in collapse_heights[1:-1]))
            # Monotonic non-increasing height & Row 3 alpha during collapse
            for a, b in zip(collapse_heights, collapse_heights[1:]):
                self.assertGreaterEqual(a, b)
            for a, b in zip(collapse_alphas, collapse_alphas[1:]):
                self.assertGreaterEqual(a + 1e-6, b)
            self.assertAlmostEqual(collapse_alphas[-1], 0.0, places=4)

            # Settled -> animation stopped, zero scheduled timers, zero extra draws when idle
            self.assertIsNone(overlay._row3_anim)
            self.assertIsNone(overlay._row3_anim_after_id)
            self.assertAlmostEqual(overlay._row3_anim_progress, 0.0, places=4)
            with mock.patch.object(overlay._status_canvas, "delete", wraps=overlay._status_canvas.delete) as spy_del:
                for _ in range(5):
                    mono[0] += 0.25
                    overlay._draw_status(overlay._render_status_model(layout, view))
                self.assertEqual(spy_del.call_count, 0)

            # 2) Live gather pickup resets auto-hide timer and smoothly reveals Row 3 (0.0 -> 1.0)
            mono[0] = 115.0
            view_pickup = _make_view(fish=5, wood=4, apple=2)
            overlay._last_view = (layout, view_pickup)
            r_reveal = overlay._render_status_model(layout, view_pickup)
            overlay._draw_status(r_reveal)
            overlay._position_status_bar(layout)
            self.assertFalse(overlay._row3_auto_hidden)
            self.assertIsNotNone(overlay._row3_anim)
            self.assertAlmostEqual(overlay._row3_target_progress, 1.0, places=4)

            reveal_heights: list[int] = [base_h]
            reveal_alphas: list[float] = [overlay._status_row3_last_alpha]
            for dt in (0.04, 0.08, 0.12, 0.16, 0.20, 0.25):
                mono[0] = 115.0 + dt
                overlay._step_row3_anim(now=mono[0])
                rect = overlay._status_native_rect
                self.assertIsNotNone(rect)
                self.assertEqual(rect[1] + rect[3], anchor_bottom)
                reveal_heights.append(rect[3])
                reveal_alphas.append(overlay._status_row3_last_alpha)

            self.assertEqual(reveal_heights[-1], full_h)
            self.assertTrue(any(base_h < h < full_h for h in reveal_heights[1:-1]))
            for a, b in zip(reveal_heights, reveal_heights[1:]):
                self.assertLessEqual(a, b)
            for a, b in zip(reveal_alphas, reveal_alphas[1:]):
                self.assertLessEqual(a, b + 1e-6)
            self.assertAlmostEqual(reveal_alphas[-1], 1.0, places=4)
            self.assertIsNone(overlay._row3_anim)
            self.assertIsNone(overlay._row3_anim_after_id)

            # 3) Mid-flight reversal: pickup arrives mid-collapse -> reverses cleanly from current progress
            mono[0] = 126.0
            overlay._draw_status(overlay._render_status_model(layout, view_pickup))
            self.assertTrue(overlay._row3_auto_hidden)
            self.assertIsNotNone(overlay._row3_anim)
            mono[0] = 126.10
            overlay._step_row3_anim(now=mono[0])
            mid_p = overlay._row3_anim_progress
            self.assertGreater(mid_p, 0.0)
            self.assertLess(mid_p, 1.0)

            view_pickup2 = _make_view(fish=5, wood=5, apple=2)
            overlay._last_view = (layout, view_pickup2)
            overlay._draw_status(overlay._render_status_model(layout, view_pickup2))
            self.assertFalse(overlay._row3_auto_hidden)
            self.assertIsNotNone(overlay._row3_anim)
            self.assertAlmostEqual(overlay._row3_anim["start_progress"], mid_p, places=4)
            self.assertAlmostEqual(overlay._row3_anim["target_progress"], 1.0, places=4)

    def test_auto_hide_timer_presets_and_pickup_reset_preserved(self) -> None:
        self.assertEqual(ROW3_AUTO_HIDE_OPTIONS, (0, 10, 15, 30, 45, 60))
        for seconds in ROW3_AUTO_HIDE_OPTIONS:
            mono = [50.0]
            overlay, _layout, _root, _mono = _make_status_stub(auto_hide_s=seconds, mono_ref=mono)
            cfg = overlay.status_settings
            self.assertTrue(overlay._effective_show_gather_row(cfg, gather_counts={"gather_wood": 1}, now_mono=mono[0]))
            if seconds == 0:
                mono[0] += 600.0
                self.assertTrue(overlay._effective_show_gather_row(cfg, gather_counts={"gather_wood": 1}, now_mono=mono[0]))
            else:
                mono[0] += float(seconds) - 0.5
                self.assertTrue(overlay._effective_show_gather_row(cfg, gather_counts={"gather_wood": 1}, now_mono=mono[0]))
                mono[0] += 1.0
                self.assertFalse(overlay._effective_show_gather_row(cfg, gather_counts={"gather_wood": 1}, now_mono=mono[0]))
                # Live pickup resets timer and reveals immediately
                self.assertTrue(overlay._effective_show_gather_row(cfg, gather_counts={"gather_wood": 2}, now_mono=mono[0]))

    def test_pil_row3_layer_alpha_and_clip_preserve_row1_crispness(self) -> None:
        if not pil_available():
            self.skipTest("Pillow unavailable")
        tokens = resolve_theme("dark")
        base_pills = (
            StatusPillSpec(key="system", left=10, top=8, width=220, height=22),
        )
        base_runs = (
            StatusTextRun(x=22, cy=19.0, text="12:34:56", color_role="foreground"),
        )
        r3_pills = (
            StatusPillSpec(key="gather_wood", left=24, top=40, width=84, height=22),
            StatusPillSpec(key="gather_fruit", left=118, top=40, width=84, height=22),
        )
        r3_runs = (
            StatusTextRun(x=44, cy=51.0, text="Wood 3", color_role="foreground"),
            StatusTextRun(x=138, cy=51.0, text="Fruit 2", color_role="foreground"),
        )

        # Render full capsule with Row 3 at progressive alphas and assert Row 1 stays identical
        # while Row 3 brightness/presence increases monotonically.
        row1_crops = []
        r3_luma_sums = []
        for alpha in (0.0, 0.35, 0.70, 1.0):
            img = render_status_bar_image(
                240,
                72,
                base_pills,
                tokens,
                scale=1.0,
                transparent_outer=True,
                bar_capsule=(0, 0, 240, 72, 14),
                text_runs=base_runs,
                text_px=12,
                locale="en",
                row3_pills=r3_pills,
                row3_text_runs=r3_runs,
                row3_divider_y=35,
                row3_alpha=alpha,
                row3_clip_bottom=64,
            )
            self.assertIsNotNone(img)
            self.assertEqual(img.size, (240, 72))
            row1_crops.append(img.crop((16, 10, 224, 28)).tobytes())
            r3_band = img.crop((24, 40, 202, 62)).convert("RGB")
            r3_luma_sums.append(sum(r3_band.tobytes()))

        # Row 1 pixels are 100% untouched across all Row 3 fade steps (zero dimming/jitter!)
        for crop_bytes in row1_crops[1:]:
            self.assertEqual(crop_bytes, row1_crops[0])
        # Row 3 band visibly brightens monotonically as row3_alpha rises 0.0 -> 1.0
        for a, b in zip(r3_luma_sums, r3_luma_sums[1:]):
            self.assertLess(a, b)


if __name__ == "__main__":
    unittest.main()
