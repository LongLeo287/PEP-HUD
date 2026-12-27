# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tkinter UI layout & sidebar hover regression tests for PEP HUD v1.0.4.

Verifies:
1. Zero blank gap above Settings cards on every non-hud_overlay section
   (pixel y delta from section subtitle bottom to first card top <= 32px),
   even AFTER visiting ``hud_overlay`` (which expands the pinned Preset + 3-tab bar).
2. Auto-Prompt banner consumes 0px when hidden and collapses cleanly to 0px on dismiss.
3. Settings sidebar hover/active state machine never leaves stale hover highlights
   on inactive items when moving across items, switching sections, or deactivating
   the window — in both Dark and Light themes.
"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fishing_intelligence.lang_packs import build_lang_packs_manifest
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.settings_ia import SETTINGS_SECTIONS


def _tk_available() -> bool:
    try:
        import tkinter as tk

        r = tk.Tk()
        r.withdraw()
        r.destroy()
        return True
    except Exception:
        return False


def _pump(root, *, seconds: float = 0.12) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            root.update()
        except Exception:
            break
        time.sleep(0.012)


@unittest.skipUnless(_tk_available(), "Tk display unavailable")
class TestV104SettingsLayoutAndSidebarHover(unittest.TestCase):
    def test_zero_ghost_gap_and_clean_sidebar_hover_in_dark_and_light(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            mf = build_lang_packs_manifest(ROOT, version="1.0.4", build_zips=False)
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
                lang_pack_manifest=mf,
            )
            try:
                app.window.deiconify()
                app.window.geometry("1048x750+80+60")
                app.notebook.select(2)
                _pump(app.root, seconds=0.18)

                for theme_name in ("dark", "light"):
                    if app.theme != theme_name:
                        app.toggle_theme()
                        _pump(app.root, seconds=0.15)
                    p = app._palette

                    # 1. Visit hud_overlay first so the pinned Preset + 3-tab bar materializes at full height
                    app.select_settings_section("hud_overlay")
                    for subtab in ("status_bar", "noti_orders", "hotkeys"):
                        app.select_hud_subtab(subtab)
                        _pump(app.root, seconds=0.08)
                        self.assertTrue(bool(app._settings_pinned_bar_host.winfo_manager()))
                        self.assertTrue(bool(app._hud_pinned_tab_bar.winfo_manager()))

                    # 2. Switch across ALL 7 non-hud_overlay sections -> pinned host MUST collapse to 0px
                    sub_lbl = app._settings_page_subtitle_lbl
                    non_hud_sections = [s.key for s in SETTINGS_SECTIONS if s.key != "hud_overlay"]
                    for sec in non_hud_sections:
                        app.select_settings_section(sec)
                        _pump(app.root, seconds=0.08)
                        self.assertEqual(
                            app._settings_pinned_bar_host.winfo_manager(),
                            "",
                            f"[{theme_name}] _settings_pinned_bar_host still packed on section={sec}",
                        )
                        self.assertEqual(
                            app._hud_pinned_tab_bar.winfo_manager(),
                            "",
                            f"[{theme_name}] _hud_pinned_tab_bar still packed on section={sec}",
                        )
                        panel = app._settings_panels[sec]
                        children = [c for c in panel.winfo_children() if c.winfo_ismapped()]
                        self.assertTrue(children, f"expected visible first card on section={sec}")
                        first_card = children[0]
                        sub_bottom = sub_lbl.winfo_rooty() + sub_lbl.winfo_height()
                        card_top = first_card.winfo_rooty()
                        delta_px = card_top - sub_bottom
                        self.assertGreaterEqual(
                            delta_px,
                            4,
                            f"[{theme_name}] section={sec} first card overlaps subtitle (delta={delta_px}px)",
                        )
                        self.assertLessEqual(
                            delta_px,
                            32,
                            f"[{theme_name}] section={sec} has ghost blank gap above first card (delta={delta_px}px)",
                        )

                    # 3. Auto-prompt banner consumes 0px when hidden, shows when triggered, collapses to 0px on dismiss
                    self.assertEqual(app._lang_autoprompt_host.winfo_manager(), "")
                    self.assertTrue(app.evaluate_detected_game_language_prompt("ja"))
                    _pump(app.root, seconds=0.08)
                    self.assertTrue(bool(app._lang_autoprompt_host.winfo_manager()))
                    app.dismiss_detected_language_prompt()
                    _pump(app.root, seconds=0.08)
                    self.assertEqual(app._lang_autoprompt_host.winfo_manager(), "")
                    app._lang_autoprompt_dismissed.clear()

                    # 4. Sidebar hover/active state machine: zero stuck hover highlights
                    app.select_settings_section("lang_packs")
                    _pump(app.root, seconds=0.06)

                    # Simulate hovering 'general', then hovering 'system' without firing <Leave> on 'general'
                    app._on_settings_nav_hover("general", True)
                    self.assertEqual(app._settings_nav_rows["general"][0].cget("bg"), p.card_hover)
                    app._on_settings_nav_hover("system", True)
                    # 'general' MUST have reset to default card_bg immediately!
                    self.assertEqual(app._settings_nav_rows["general"][0].cget("bg"), p.card_bg)
                    self.assertEqual(app._settings_nav_rows["general"][2].cget("fg"), p.fg_secondary)
                    self.assertEqual(app._settings_nav_rows["system"][0].cget("bg"), p.card_hover)

                    # Deactivate / clear hover resets ALL inactive items cleanly
                    app._clear_settings_nav_hover()
                    for key, (row, bar, lbl, _dot) in app._settings_nav_rows.items():
                        if key == "lang_packs":
                            self.assertEqual(row.cget("bg"), p.card_alt)
                            self.assertEqual(bar.cget("bg"), p.accent_gold)
                        else:
                            self.assertEqual(
                                row.cget("bg"),
                                p.card_bg,
                                f"[{theme_name}] stale background on inactive nav item {key}",
                            )
                            self.assertEqual(lbl.cget("fg"), p.fg_secondary)

                    # Switching section while another item is hovered clears the hover cleanly
                    app._on_settings_nav_hover("general", True)
                    app.select_settings_section("updates")
                    _pump(app.root, seconds=0.06)
                    for key, (row, bar, lbl, _dot) in app._settings_nav_rows.items():
                        if key == "updates":
                            self.assertEqual(row.cget("bg"), p.card_alt)
                            self.assertEqual(bar.cget("bg"), p.accent_gold)
                        else:
                            self.assertEqual(row.cget("bg"), p.card_bg)
                            self.assertEqual(lbl.cget("fg"), p.fg_secondary)
            finally:
                app.exit_application(stop_running_overlay=False)


if __name__ == "__main__":
    unittest.main()
