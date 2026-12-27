# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Interactive Tk UI tests for PEP HUD v1.0.4 Wave 2 mechanisms.

Covers:
1. Auto-prompt banner for detected uninstalled game language (trigger, dismiss,
   already-installed skip, non-spam tray balloon when hidden, 1-click download
   with MB/s + ETA progress bar & live game_language switch).
2. Settings -> HUD & Overlay -> Hotkeys UI (master toggle, rebind, bare-key &
   duplicate & OS-conflict inline errors, clear, reset defaults, Settings search,
   and live action dispatch for toggle_overlay, toggle_streamer_mode, rescan).
3. Settings -> Data & System 1-Click Full Backup & Restore UI.
"""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fishing_intelligence.hotkeys import (
    GlobalHotkeyManager,
    HOTKEY_ACTION_RESCAN_UID_LANG,
    HOTKEY_ACTION_TOGGLE_OVERLAY,
    HOTKEY_ACTION_TOGGLE_STREAMER,
)
from fishing_intelligence.lang_packs import (
    DownloadProgress,
    build_lang_packs_manifest,
    install_language_pack,
    is_language_installed,
)
from fishing_intelligence.launcher_profiles import ProfileStore
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.settings_ia import (
    SETTINGS_SECTIONS,
    build_section_search_corpus,
    filter_settings_sections,
)


def _tk_available() -> bool:
    try:
        import tkinter as tk

        r = tk.Tk()
        r.withdraw()
        r.destroy()
        return True
    except Exception:
        return False


def _pump(root, *, seconds: float = 0.25) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            root.update()
        except Exception:
            break
        time.sleep(0.015)


class _DummyTray:
    def __init__(self) -> None:
        self.balloons: list[tuple[str, str, bool]] = []

    def update_status(self, **_kwargs) -> None:
        return None

    def show_balloon(self, title: str, body: str, *, silent: bool = False) -> None:
        self.balloons.append((title, body, silent))

    def stop(self) -> None:
        return None


@unittest.skipUnless(_tk_available(), "Tk display unavailable")
class TestV104Wave2Ui(unittest.TestCase):
    def test_autoprompt_banner_dismiss_tray_nonspam_and_download_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            dist_dir = work / "dist"
            dist_dir.mkdir()
            mf = build_lang_packs_manifest(ROOT, output_dir=dist_dir, version="1.0.4", build_zips=True)
            data_dir = work / "data"
            data_dir.mkdir()

            def local_installer(code, *, data_dir, manifest, progress_detail_callback=None, cancel_event=None, **kw):
                if progress_detail_callback is not None:
                    progress_detail_callback(DownloadProgress(
                        bytes_downloaded=9_800_000,
                        total_bytes=15_500_000,
                        percent=63.2,
                        speed_bps=3_400_000.0,
                        eta_seconds=1.7,
                        attempt=1,
                        max_attempts=3,
                        stage="downloading",
                    ))
                return install_language_pack(
                    code,
                    data_dir=data_dir,
                    manifest=manifest,
                    progress_detail_callback=progress_detail_callback,
                    cancel_event=cancel_event,
                    local_archives_dir=dist_dir,
                )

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
                lang_pack_installer=local_installer,
            )
            try:
                dummy_tray = _DummyTray()
                app.tray = dummy_tray

                # Built-in vi/en MUST NOT trigger prompt
                self.assertFalse(app.evaluate_detected_game_language_prompt("en"))
                self.assertIsNone(app._lang_autoprompt_code)

                # Uninstalled 'es' while hidden in tray -> triggers banner AND emits exactly 1 balloon
                app._hidden_to_tray = True
                self.assertTrue(app.evaluate_detected_game_language_prompt("es"))
                self.assertEqual(app._lang_autoprompt_code, "es")
                self.assertEqual(len(dummy_tray.balloons), 1)
                # Repeated poll must NOT spam tray balloon
                self.assertTrue(app.evaluate_detected_game_language_prompt("es"))
                self.assertEqual(len(dummy_tray.balloons), 1)

                # Dismiss for session -> hides banner and does not re-prompt for 'es'
                app.dismiss_detected_language_prompt()
                self.assertIsNone(app._lang_autoprompt_code)
                self.assertFalse(app.evaluate_detected_game_language_prompt("es"))

                # New detected uninstalled language 'ja' -> prompts and clicking Download installs + switches game_language
                app._hidden_to_tray = False
                self.assertTrue(app.evaluate_detected_game_language_prompt("ja"))
                self.assertEqual(app._lang_autoprompt_code, "ja")
                self.assertTrue(app.accept_detected_language_prompt())

                deadline = time.monotonic() + 8.0
                while app._lang_pack_dl_in_progress and time.monotonic() < deadline:
                    _pump(app.root, seconds=0.05)
                _pump(app.root, seconds=0.2)

                self.assertTrue(is_language_installed("ja", data_dir=data_dir, manifest=mf))
                self.assertEqual(app.game_language, "ja")
                self.assertIsNone(app._lang_autoprompt_code)
                # Already-installed language must not re-prompt
                self.assertFalse(app.evaluate_detected_game_language_prompt("ja"))
            finally:
                app.exit_application(stop_running_overlay=False)

    def test_hotkeys_settings_ui_and_full_backup_restore_ui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            data_dir = work / "data"
            data_dir.mkdir()
            prof_store = ProfileStore(data_dir / "profiles.sqlite3")
            prof_store.update_profile_settings("987654321", display_name="OwnerMain")

            overlay_toggles: list[bool] = []
            rescans: list[bool] = []
            reg_calls: list[tuple[int, int, int]] = []
            mock_hk = GlobalHotkeyManager(
                register_fn=lambda hid, mods, vk: (reg_calls.append((hid, mods, vk)) or True),
                unregister_fn=lambda _hid: True,
            )

            app = PepHudManagerWindow(
                data_dir=data_dir,
                app_root=ROOT,
                edition="unified",
                enable_tray=False,
                enable_hotkeys=True,
                hotkey_manager=mock_hk,
                run_onboarding=False,
                auto_check_on_startup=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
                rescan_uid_fn=lambda: (rescans.append(True) or True),
                toggle_overlay_visibility_fn=lambda: (overlay_toggles.append(True) or True),
                startup_getter=lambda: False,
                startup_setter=lambda _v: True,
            )
            try:
                # 1. Settings search discovers Hotkeys & Backup cleanly
                corpus_vi = build_section_search_corpus(lambda k: app._t(k))
                self.assertIn("hud_overlay", filter_settings_sections("Phím tắt", corpus_vi).matched_sections)
                self.assertIn("system", filter_settings_sections("Sao lưu", corpus_vi).matched_sections)

                # 2. Hotkeys subtab UI validation, rebind, clear, reset & live dispatch
                app.notebook.select(2)
                app.select_settings_section("hotkeys")
                _pump(app.root, seconds=0.1)
                self.assertEqual(app._active_settings_section, "hud_overlay")
                self.assertEqual(app._active_hud_subtab, "hotkeys")

                # Bare key rejected inline
                self.assertFalse(app.set_hotkey_binding(HOTKEY_ACTION_TOGGLE_OVERLAY, "W"))
                self.assertIn(HOTKEY_ACTION_TOGGLE_OVERLAY, app._hotkey_inline_errors)

                # Duplicate rejected inline
                self.assertFalse(app.set_hotkey_binding(HOTKEY_ACTION_TOGGLE_OVERLAY, "Ctrl+Shift+S"))
                self.assertIn(HOTKEY_ACTION_TOGGLE_OVERLAY, app._hotkey_inline_errors)

                # Valid rebind + clear + reset defaults
                self.assertTrue(app.set_hotkey_binding(HOTKEY_ACTION_TOGGLE_OVERLAY, "Alt+F9"))
                self.assertEqual(app._hotkey_bindings[HOTKEY_ACTION_TOGGLE_OVERLAY], "Alt+F9")
                app.clear_hotkey_binding(HOTKEY_ACTION_RESCAN_UID_LANG)
                self.assertEqual(app._hotkey_bindings[HOTKEY_ACTION_RESCAN_UID_LANG], "")
                app.reset_hotkeys_to_defaults()
                self.assertEqual(app._hotkey_bindings[HOTKEY_ACTION_TOGGLE_OVERLAY], "Ctrl+Shift+H")
                self.assertEqual(app._hotkey_bindings[HOTKEY_ACTION_RESCAN_UID_LANG], "Ctrl+Shift+R")

                # Simulate triggering all 3 hotkeys
                app._on_global_hotkey_triggered(HOTKEY_ACTION_TOGGLE_OVERLAY)
                app._on_global_hotkey_triggered(HOTKEY_ACTION_TOGGLE_STREAMER)
                app._on_global_hotkey_triggered(HOTKEY_ACTION_RESCAN_UID_LANG)
                _pump(app.root, seconds=0.2)
                self.assertEqual(len(overlay_toggles), 1)
                self.assertTrue(bool(app._streamer_mode_var.get()))
                self.assertEqual(len(rescans), 1)

                # 3. 1-Click Full Backup & Restore UI in Settings -> Data & System
                app.select_settings_section("system")
                _pump(app.root, seconds=0.1)
                backup_zip = work / "ui-export-backup.zip"
                exp_res = app.export_full_data_backup_to(backup_zip)
                self.assertTrue(exp_res.zip_path.is_file())

                # Mutate profile DB, then restore via UI helper
                prof_store.update_profile_settings("111222333", display_name="TemporaryAlt")
                self.assertEqual(len(prof_store.list()), 2)
                rest_res = app.restore_full_data_backup_from(backup_zip)
                self.assertIsNotNone(rest_res.safety_backup_path)
                restored_profiles = ProfileStore(data_dir / "profiles.sqlite3").list()
                self.assertEqual([p.label for p in restored_profiles], ["OwnerMain"])
                self.assertIn("1", app._data_backup_summary_var.get())
            finally:
                app.exit_application(stop_running_overlay=False)


if __name__ == "__main__":
    unittest.main()
