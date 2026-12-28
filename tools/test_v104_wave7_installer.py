# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Wave 7 tests: Official Inno Setup 6 Installer, LastDataDir pointer & fresh seed."""

from __future__ import annotations

import json
import os
import pathlib
import re
import tempfile
import unittest
from unittest import mock

from fishing_intelligence.app_paths import (
    INSTALLER_SEED_SETTINGS_NAME,
    REGISTRY_APP_KEY,
    load_installer_seed_settings,
    record_last_paths_in_registry,
)
from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore


REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent


class _FakeRegKey:
    def __init__(self, store: dict[tuple[str, str], str], subkey: str) -> None:
        self._store = store
        self._subkey = subkey

    def __enter__(self) -> "_FakeRegKey":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class _FakeWinReg:
    HKEY_CURRENT_USER = 0x80000001
    REG_SZ = 1

    def __init__(self) -> None:
        self.values: dict[tuple[str, str], str] = {}
        self.raise_on_create = False

    def CreateKey(self, root: int, subkey: str):
        if self.raise_on_create:
            raise OSError("simulated access denied")
        return _FakeRegKey(self.values, subkey)

    def SetValueEx(self, key: _FakeRegKey, name: str, reserved: int, reg_type: int, value: str):
        self.values[(key._subkey, name)] = value


class Wave7InstallerScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.iss_path = REPO_ROOT / "packaging" / "pep_hud_setup.iss"
        self.isl_path = REPO_ROOT / "packaging" / "Vietnamese.isl"
        self.iss_raw = self.iss_path.read_bytes()
        self.isl_raw = self.isl_path.read_bytes()
        self.iss_text = self.iss_raw.decode("utf-8-sig")
        self.isl_text = self.isl_raw.decode("utf-8-sig")

    def test_utf8_bom_present_for_inno_unicode(self) -> None:
        self.assertTrue(
            self.iss_raw.startswith(b"\xef\xbb\xbf"),
            "pep_hud_setup.iss must use UTF-8 with BOM so Inno Setup 6 preserves Vietnamese accents",
        )
        self.assertTrue(
            self.isl_raw.startswith(b"\xef\xbb\xbf"),
            "Vietnamese.isl must use UTF-8 with BOM so Inno Setup 6 preserves Vietnamese accents",
        )

    def test_zero_hardcoded_personal_paths_or_drive_letters(self) -> None:
        # Strip comments/URLs before scanning for drive-letter paths
        for label, text in (("pep_hud_setup.iss", self.iss_text), ("Vietnamese.isl", self.isl_text)):
            self.assertNotRegex(
                text,
                r"(?<![A-Za-z0-9_])[A-Za-z]:\\",
                f"{label} must never hardcode a Windows drive-letter path",
            )
            self.assertNotIn("Users\\", text, f"{label} must never hardcode a user profile path")
            self.assertNotRegex(
                text,
                r"(?i)\\games\\|\\petit planet tools",
                f"{label} must never hardcode personal workspace or game folders",
            )

    def test_required_inno_directives_and_zero_upx(self) -> None:
        required = [
            "PrivilegesRequired=lowest",
            "ArchitecturesAllowed=x64compatible",
            "ArchitecturesInstallIn64BitMode=x64compatible",
            "Compression=lzma2/ultra64",
            "SolidCompression=yes",
            "DisableDirPage=no",
            "DefaultDirName={code:GetDefaultInstallDir}",
            'Name: "vi"; MessagesFile: "compiler:Default.isl,Vietnamese.isl"',
            'Name: "en"; MessagesFile: "compiler:Default.isl"',
            "GetLogicalDrives@kernel32.dll",
            "GetDriveTypeW@kernel32.dll",
            "ExtractFileDrive(ExpandConstant('{win}'))",
            "{localappdata}\\Programs\\PEP HUD",
            'Name: "desktopicon"',
            'Name: "startmenu"',
            'Name: "autostart_win"',
            'Name: "autostart_game"',
            'ValueName: "PEPHUD"',
            'Subkey: "Software\\PEP HUD"',
            'Excludes: "data,data\\*"',
            "UninstallKeepDataPrompt",
            "WriteInstallerSeedSettings",
            "CopyPortableDataSafely",
        ]
        for needle in required:
            self.assertIn(needle, self.iss_text, f"Missing expected Inno Setup directive: {needle}")
        non_comment_iss = "\n".join(
            line for line in self.iss_text.splitlines() if not line.lstrip().startswith(";")
        )
        self.assertNotIn("upx", non_comment_iss.lower())
        # Ensure natural Vietnamese copy without mechanical phrasing
        self.assertNotIn("chỉ đọc", self.iss_text.lower())
        self.assertNotIn("đọc-only", self.iss_text.lower())
        self.assertNotIn("chỉ đọc", self.isl_text.lower())
        self.assertNotIn("đọc-only", self.isl_text.lower())

    def test_ci_release_and_signpath_dual_distribution_wiring(self) -> None:
        build_installer = (REPO_ROOT / "tools" / "build_installer.ps1").read_text(encoding="utf-8")
        self.assertIn("pep_hud_setup.iss", build_installer)
        self.assertIn("PEP-HUD-v$Version-win64-Setup.exe", build_installer)

        build_portable = (REPO_ROOT / "tools" / "build_portable.ps1").read_text(encoding="utf-8")
        self.assertIn("PEP-HUD-v$version-win64-Setup.exe", build_portable)

        signpath_inst = (
            REPO_ROOT / "packaging" / "signpath-installer-artifact-config.xml"
        ).read_text(encoding="utf-8")
        self.assertIn('path="installer/PEP-HUD-Setup.exe"', signpath_inst)

        release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("tools\\build_installer.ps1", release_yml)
        self.assertIn("dist/PEP-HUD-*-win64-Setup.exe", release_yml)
        self.assertIn("installer-executable", release_yml)


class Wave7RegistryAndSeedTests(unittest.TestCase):
    def test_record_last_paths_writes_with_injected_winreg(self) -> None:
        fake = _FakeWinReg()
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            data_dir = root / "data"
            data_dir.mkdir()
            with mock.patch.dict(os.environ, {"PEP_HUD_NO_REGISTRY": ""}, clear=False):
                ok = record_last_paths_in_registry(data_dir, root, winreg_mod=fake)
            self.assertTrue(ok)
            self.assertEqual(
                fake.values[(REGISTRY_APP_KEY, "LastDataDir")],
                str(data_dir.resolve()),
            )
            self.assertEqual(
                fake.values[(REGISTRY_APP_KEY, "LastAppDir")],
                str(root.resolve()),
            )

    def test_record_last_paths_skips_in_headless_or_no_registry_env(self) -> None:
        fake = _FakeWinReg()
        with tempfile.TemporaryDirectory() as td:
            data_dir = pathlib.Path(td) / "data"
            with mock.patch.dict(os.environ, {"PEP_HUD_NO_REGISTRY": "1"}, clear=False):
                ok = record_last_paths_in_registry(data_dir, pathlib.Path(td), winreg_mod=fake)
            self.assertFalse(ok)
            self.assertEqual(fake.values, {})

        # Without injected winreg_mod, unittest detection must auto-skip touching real HKCU
        with tempfile.TemporaryDirectory() as td:
            ok = record_last_paths_in_registry(pathlib.Path(td) / "data", pathlib.Path(td))
            self.assertFalse(ok)

    def test_record_last_paths_fail_open_on_oserror(self) -> None:
        fake = _FakeWinReg()
        fake.raise_on_create = True
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"PEP_HUD_NO_REGISTRY": ""}, clear=False):
                ok = record_last_paths_in_registry(pathlib.Path(td) / "data", pathlib.Path(td), winreg_mod=fake)
            self.assertFalse(ok)

    def test_installer_seed_applied_on_fresh_install_only(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = pathlib.Path(td)
            seed_path = data_dir / INSTALLER_SEED_SETTINGS_NAME
            seed_path.write_text(
                json.dumps(
                    {
                        "ui_language": "en",
                        "auto_start_with_windows": True,
                        "auto_start_overlay_with_game": True,
                        "seeded_by_installer": True,
                    }
                ),
                encoding="utf-8",
            )
            seed = load_installer_seed_settings(data_dir)
            self.assertEqual(seed.get("ui_language"), "en")
            self.assertTrue(seed.get("auto_start_overlay_with_game"))

            store = OverlaySettingsStore(data_dir / "overlay-settings.json")
            res = store.load_with_status()
            self.assertIsNone(res.source_version)
            self.assertEqual(res.settings.language, "en")
            self.assertTrue(res.settings.auto_start_overlay_with_game)

            # Now persist user customization (upgrade scenario) -> seed must NEVER overwrite!
            custom = OverlaySettings(language="vi", auto_start_overlay_with_game=False)
            store.save(custom)
            res2 = store.load_with_status()
            self.assertIsNotNone(res2.source_version)
            self.assertEqual(res2.settings.language, "vi")
            self.assertFalse(res2.settings.auto_start_overlay_with_game)

    def test_malformed_installer_seed_fails_open(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = pathlib.Path(td)
            (data_dir / INSTALLER_SEED_SETTINGS_NAME).write_text("{not valid json", encoding="utf-8")
            self.assertIsNone(load_installer_seed_settings(data_dir))
            store = OverlaySettingsStore(data_dir / "overlay-settings.json")
            res = store.load_with_status()
            self.assertIsNone(res.source_version)
            self.assertEqual(res.settings.language, "vi")


if __name__ == "__main__":
    unittest.main()
