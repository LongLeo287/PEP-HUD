# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interactive Tk UI tests for PEP HUD v1.0.4 Wave 3 (Presets + Order Complete Chime)."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fishing_intelligence.hud_presets import (
    HUD_PRESET_CUSTOM,
    HUD_PRESET_FULL,
    HUD_PRESET_LIVESTREAM,
    HUD_PRESET_MINIMAL,
    HUD_PRESET_ORDERS_GRIND,
    detect_active_hud_preset,
)
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.settings_ia import build_section_search_corpus, filter_settings_sections


def _tk_available() -> bool:
    try:
        import tkinter as tk

        r = tk.Tk()
        r.withdraw()
        r.destroy()
        return True
    except Exception:
        return False


def _pump(root, *, seconds: float = 0.15) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            root.update()
        except Exception:
            break
        time.sleep(0.015)


@unittest.skipUnless(_tk_available(), "Tk display unavailable")
class TestV104Wave3Ui(unittest.TestCase):
    def test_hud_presets_and_order_chime_settings_ui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            app = PepHudManagerWindow(
                data_dir=data_dir,
                app_root=ROOT,
                edition="unified",
                enable_tray=False,
                enable_hotkeys=False,
                run_onboarding=False,
                auto_check_on_startup=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
                startup_getter=lambda: False,
                startup_setter=lambda _v: True,
            )
            try:
                # Search discovers Presets and Order Chime
                corpus_vi = build_section_search_corpus(lambda k: app._t(k))
                self.assertIn("hud_overlay", filter_settings_sections("Livestream", corpus_vi).matched_sections)
                self.assertIn("hud_overlay", filter_settings_sections("Âm báo", corpus_vi).matched_sections)

                app.notebook.select(2)
                app.select_settings_section("hud_overlay")
                _pump(app.root, seconds=0.1)

                # Apply all 4 presets atomically via UI
                self.assertEqual(app.apply_hud_preset_from_ui(HUD_PRESET_MINIMAL), HUD_PRESET_MINIMAL)
                self.assertFalse(bool(app._show_row3_var.get()))
                self.assertFalse(bool(app._show_orders_overlay_var.get()))

                self.assertEqual(app.apply_hud_preset_from_ui(HUD_PRESET_ORDERS_GRIND), HUD_PRESET_ORDERS_GRIND)
                self.assertTrue(bool(app._show_orders_overlay_var.get()))
                self.assertTrue(bool(app._order_chime_enabled_var.get()))

                self.assertEqual(app.apply_hud_preset_from_ui(HUD_PRESET_LIVESTREAM), HUD_PRESET_LIVESTREAM)
                self.assertTrue(bool(app._streamer_mode_var.get()))

                self.assertEqual(app.apply_hud_preset_from_ui(HUD_PRESET_FULL), HUD_PRESET_FULL)
                self.assertFalse(bool(app._streamer_mode_var.get()))
                self.assertTrue(bool(app._show_row3_var.get()))

                # Manual tweak flips indicator to 'custom'
                app._activity_auto_hide_seconds = 8
                app._persist_overlay_and_status_settings()
                self.assertEqual(detect_active_hud_preset(app.overlay_settings), HUD_PRESET_CUSTOM)

                # Order Complete Chime UI controls + Test Sound preview
                app.select_hud_subtab("noti_orders")
                _pump(app.root, seconds=0.1)
                app._order_chime_tone_code = "cozy_chime"
                app._order_chime_volume_val = 75
                app._persist_overlay_and_status_settings()
                self.assertEqual(app.overlay_settings.order_complete_sound_tone, "cozy_chime")
                self.assertEqual(app.overlay_settings.order_complete_sound_volume, 75)

                played: list[bytes] = []
                self.assertTrue(app.preview_order_complete_chime(play_fn=played.append))
                self.assertEqual(len(played), 1)
                self.assertTrue(played[0].startswith(b"RIFF"))
            finally:
                app.exit_application(stop_running_overlay=False)


if __name__ == "__main__":
    unittest.main()
