# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tk GUI integration tests for PEP HUD v1.0.4 Dimmed Dropdowns, Inline Progress & Language Pack Manager."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
from types import SimpleNamespace
import unittest
from unittest import mock
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parent.parent

from fishing_intelligence.i18n import APP_VERSION
from fishing_intelligence.lang_packs import (
    build_lang_packs_manifest,
    install_language_pack,
    is_language_installed,
)
from fishing_intelligence.manager_window import (
    PepHudManagerWindow,
    _build_ui_primitives,
    resolve_manager_palette,
)
from fishing_intelligence.onboarding import OnboardingWizardDialog, complete_onboarding


class TestLangPacksUiV104(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._packs_tmp = tempfile.TemporaryDirectory(prefix="pep-v104-ui-packs-")
        cls.packs_dir = Path(cls._packs_tmp.name)
        cls.manifest = build_lang_packs_manifest(
            ROOT,
            output_dir=cls.packs_dir,
            version=APP_VERSION,
            build_zips=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._packs_tmp.cleanup()

    def _pump_until(self, root: tk.Misc, predicate, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            root.update()
            if predicate():
                return True
            time.sleep(0.02)
        return bool(predicate())

    def test_onboarding_dimmed_dropdown_and_inline_install_live_switch(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-ob-v104-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            root = tk.Tk()
            root.withdraw()
            try:
                ui = _build_ui_primitives(tk)
                pal = resolve_manager_palette("dark")

                def _local_installer(code, *, data_dir, manifest, progress_callback=None, cancel_event=None):
                    return install_language_pack(
                        code,
                        data_dir=data_dir,
                        manifest=manifest,
                        progress_callback=progress_callback,
                        cancel_event=cancel_event,
                        local_archives_dir=self.packs_dir,
                    )

                dlg = OnboardingWizardDialog(
                    root,
                    data_dir=data_dir,
                    app_root=ROOT,
                    initial_language="vi",
                    edition_filter="unified",
                    palette=pal,
                    ui_primitives=ui,
                    lang_pack_manifest=self.manifest,
                    lang_pack_installer=_local_installer,
                )
                try:
                    dlg.dialog.withdraw()
                    vals = dlg.language_combo.cget("values")
                    self.assertEqual(len(vals), 15)

                    # Open popup and verify 2 built-in active + 13 dimmed with download icon + size hint
                    dlg.language_combo._toggle_popup()
                    pop = dlg.language_combo._popup
                    self.assertIsNotNone(pop)
                    meta = getattr(pop, "_dropdown_row_meta", [])
                    self.assertEqual(len(meta), 15)
                    dimmed_rows = [m for m in meta if m["dimmed"]]
                    normal_rows = [m for m in meta if not m["dimmed"]]
                    self.assertEqual(len(normal_rows), 2)
                    self.assertEqual(len(dimmed_rows), 13)
                    self.assertTrue(all(m["has_download_icon"] and m["hint"].startswith("~") for m in dimmed_rows))
                    dlg.language_combo._close_popup()

                    # Clicking uninstalled Japanese triggers inline download and live switches Onboarding to 'ja'
                    dlg._on_uninstalled_language_clicked("日本語")
                    ok = self._pump_until(root, lambda: (not dlg._dl_in_progress) and dlg._language == "ja")
                    self.assertTrue(ok)
                    self.assertTrue(is_language_installed("ja", data_dir=data_dir, manifest=self.manifest))
                    self.assertFalse(dlg._lang_option_dimmed["日本語"])
                finally:
                    dlg._destroy()
            finally:
                root.destroy()

    def test_settings_dropdown_and_language_pack_manager_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-mgr-v104-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)

            def _local_installer(code, *, data_dir, manifest, progress_callback=None, cancel_event=None):
                return install_language_pack(
                    code,
                    data_dir=data_dir,
                    manifest=manifest,
                    progress_callback=progress_callback,
                    cancel_event=cancel_event,
                    local_archives_dir=self.packs_dir,
                )

            app = PepHudManagerWindow(
                data_dir=data_dir,
                app_root=ROOT,
                edition="unified",
                enable_tray=False,
                run_onboarding=False,
                auto_check_on_startup=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
                lang_pack_manifest=self.manifest,
                lang_pack_installer=_local_installer,
                lang_pack_confirm_fn=lambda _t, _b: True,
            )
            try:
                app.window.withdraw()
                self.assertEqual(len(app.language_combo.cget("values")), 15)
                self.assertEqual(len(app.game_language_combo.cget("values")), 16)

                # Switch to Language Pack Manager section
                app.select_settings_section("lang_packs")
                app.root.update()
                self.assertIn("es", app._lang_pack_row_widgets)
                self.assertIn("download_btn", app._lang_pack_row_widgets["es"])

                # Download 'es' via UI dropdown (target_slot='ui') -> live switches UI language to 'es'
                app._on_uninstalled_dropdown_lang_clicked("Español", slot="ui")
                ok = self._pump_until(app.root, lambda: (not app._lang_pack_dl_in_progress) and app.language == "es")
                self.assertTrue(ok)
                self.assertTrue(is_language_installed("es", data_dir=data_dir, manifest=self.manifest))
                self.assertIn("delete_btn", app._lang_pack_row_widgets["es"])

                # Delete active 'es' -> confirm_fn returns True -> switches to 'en' & deletes pack cleanly
                deleted = app.delete_lang_pack_from_ui("es")
                self.assertTrue(deleted)
                self.assertEqual(app.language, "en")
                self.assertFalse(is_language_installed("es", data_dir=data_dir, manifest=self.manifest))
            finally:
                try:
                    app.exit_application(cleanup_staged_update=True)
                except Exception:
                    try:
                        app.root.destroy()
                    except Exception:
                        pass

    def test_live_download_button_click_dev_fallback_and_frozen_404_error_ui(self) -> None:
        """Clicking Download button in Manager & dimmed dropdown works via dev dist/ fallback and handles frozen 404 cleanly."""
        def _always_404(req, timeout=None):
            raise HTTPError(req.full_url, 404, "Not Found", {}, None)

        # 1. Unfrozen dev: real Download button click -> inline progress -> local dist/ fallback -> Installed -> Delete
        with tempfile.TemporaryDirectory(prefix="pep-mgr-devdl-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)

            with (
                mock.patch("fishing_intelligence.lang_packs.urlopen", side_effect=_always_404),
                mock.patch("fishing_intelligence.lang_packs._unfrozen_dev_dist_dir", return_value=self.packs_dir),
            ):
                app = PepHudManagerWindow(
                    data_dir=data_dir,
                    app_root=ROOT,
                    edition="unified",
                    enable_tray=False,
                    run_onboarding=False,
                    auto_check_on_startup=False,
                    game_running_fn=lambda: False,
                    overlay_running_fn=lambda: False,
                    lang_pack_confirm_fn=lambda _t, _b: True,
                )
                try:
                    app.window.withdraw()
                    app.select_settings_section("lang_packs")
                    app.root.update()
                    dl_btn = app._lang_pack_row_widgets["fr"]["download_btn"]
                    self.assertEqual(dl_btn.cget("state"), "normal")
                    # Simulate genuine pointer click press+release on Download CozyCapsuleButton
                    dl_btn._on_press(SimpleNamespace(x=10, y=10))
                    dl_btn._on_release(SimpleNamespace(x=10, y=10))
                    ok = self._pump_until(
                        app.root,
                        lambda: (not app._lang_pack_dl_in_progress)
                        and is_language_installed("fr", data_dir=data_dir, manifest=self.manifest),
                        timeout=8.0,
                    )
                    self.assertTrue(ok, f"Download did not finish; err={app._lang_pack_dl_error!r}")
                    self.assertIn("delete_btn", app._lang_pack_row_widgets["fr"])
                    self.assertEqual(app._lang_pack_dl_error, "")
                    self.assertTrue(app.delete_lang_pack_from_ui("fr"))
                    self.assertFalse(is_language_installed("fr", data_dir=data_dir, manifest=self.manifest))
                finally:
                    try:
                        app.exit_application(cleanup_staged_update=True)
                    except Exception:
                        try:
                            app.root.destroy()
                        except Exception:
                            pass

        # 2. Frozen production: GitHub 404 NEVER touches dist/, shows localized error & re-enables buttons cleanly
        with tempfile.TemporaryDirectory(prefix="pep-mgr-frozendl-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)

            with (
                mock.patch.object(sys, "frozen", True, create=True),
                mock.patch("fishing_intelligence.lang_packs.urlopen", side_effect=_always_404),
            ):
                app = PepHudManagerWindow(
                    data_dir=data_dir,
                    app_root=ROOT,
                    edition="unified",
                    enable_tray=False,
                    run_onboarding=False,
                    auto_check_on_startup=False,
                    game_running_fn=lambda: False,
                    overlay_running_fn=lambda: False,
                    lang_pack_manifest=self.manifest,
                )
                try:
                    app.window.withdraw()
                    app.language_combo._choose("Français")
                    ok = self._pump_until(
                        app.root,
                        lambda: (not app._lang_pack_dl_in_progress) and bool(app._lang_pack_dl_error),
                        timeout=8.0,
                    )
                    self.assertTrue(ok, "Expected clear localized error on frozen 404")
                    self.assertFalse(is_language_installed("fr", data_dir=data_dir, manifest=self.manifest))
                    self.assertIn("404", app._lang_dl_error_var.get())
                    self.assertEqual(app._status_bar_var.get(), app._lang_dl_error_var.get())
                    self.assertEqual(app._lang_pack_row_widgets["fr"]["download_btn"].cget("state"), "normal")
                finally:
                    try:
                        app.exit_application(cleanup_staged_update=True)
                    except Exception:
                        try:
                            app.root.destroy()
                        except Exception:
                            pass


if __name__ == "__main__":
    unittest.main()
