# -*- mode: python ; coding: utf-8 -*-
# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""PyInstaller spec for PEP HUD v1.0.5 Unified Portable Edition."""

from __future__ import annotations

import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
EDITION = os.environ.get("PEP_HUD_EDITION", "unified").strip().lower()
VERSION = os.environ.get("PEP_HUD_VERSION", "1.0.5").strip()
STAGE_DIR = Path(os.environ["PEP_HUD_STAGE_DIR"]).resolve()

datas: list[tuple[str, str]] = [
    (str(STAGE_DIR / "edition.json"), "."),
    (str(STAGE_DIR / "lang-packs-manifest.json"), "."),
    (str(STAGE_DIR / "CHANGELOG.md"), "."),
    (str(STAGE_DIR / "catalog_data"), "fishing_intelligence/catalog_data"),
    (str(STAGE_DIR / "locales"), "fishing_intelligence/locales"),
    (str(STAGE_DIR / "models" / "ocr"), "models/ocr"),
    (str(STAGE_DIR / "assets"), "assets"),
]

# Include RapidOCR config/yaml files (excluding any bundled extra models)
for src, dst in collect_data_files("rapidocr"):
    if not src.lower().endswith(".onnx"):
        datas.append((src, dst))

# Include IANA timezone database so Windows DST server-reset conversions work offline
datas.extend(collect_data_files("tzdata"))

binaries: list[tuple[str, str]] = []
binaries.extend(collect_dynamic_libs("onnxruntime"))

hiddenimports: list[str] = [
    "fishing_intelligence",
    "fishing_intelligence.app_main",
    "fishing_intelligence.error_log",
    "fishing_intelligence.manager_window",
    "fishing_intelligence.overlay",
    "fishing_intelligence.overlay_control",
    "fishing_intelligence.process_session",
    "fishing_intelligence.tray",
    "fishing_intelligence.ocr",
    "fishing_intelligence.live",
    "fishing_intelligence.hud_render",
    "fishing_intelligence.icon_matcher",
    "fishing_intelligence.ocr_corrections",
    "fishing_intelligence.ui_theme",
    "fishing_intelligence.updater",
    "fishing_intelligence.i18n",
    "fishing_intelligence.lang_packs",
    "fishing_intelligence.safe_archive",
    "fishing_intelligence.display_hdr",
    "fishing_intelligence.backup_manager",
    "fishing_intelligence.hotkeys",
    "fishing_intelligence.hud_presets",
    "fishing_intelligence.sound",
    "PIL._tkinter_finder",
    "tkinter",
    "tkinter.ttk",
    "tkinter.filedialog",
    "tkinter.messagebox",
    "onnxruntime.capi._pybind_state",
    "tzdata",
    "windows_capture",
]
hiddenimports.extend(collect_submodules("rapidocr"))

excludes = [
    "PIL._avif",
    "winrt",
    "webview",
    "pywebview",
    "bottle",
    "pythonnet",
    "clr_loader",
    "pytesseract",
    "pytest",
    "unittest",
    "matplotlib",
    "scipy",
    "pandas",
    "torch",
    "torchvision",
    "tensorflow",
    "IPython",
    "jupyter",
]

a = Analysis(
    [str(ROOT / "packaging" / "pep_hud_entry.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)


def _is_unused_standalone_codec(dest: str) -> bool:
    """Strictly exclude only verified on-demand unused video/image codecs.

    NEVER exclude _tcl_data, _tk_data, numpy, libcrypto/libssl, Shapely,
    cv2.pyd, onnxruntime, PIL._imaging*, or PIL._webp (used by WebP icons).
    """
    norm = dest.replace("\\", "/").lower()
    name = norm.rsplit("/", 1)[-1]
    if (name.startswith("opencv_videoio_ffmpeg") or name.startswith("opencv_videoio_msmf")) and name.endswith(".dll"):
        return True
    if ("pil/_avif" in norm or name.startswith("_avif.")) and name.endswith(".pyd"):
        return True
    if norm.startswith("winrt/") or "/winrt/" in norm:
        return True
    return False


def _is_unused_runtime_data(dest: str) -> bool:
    """Exclude verified unused Tcl/Tk tzdata/demos/msgs/images and dev stubs.

    Strictly preserves ``_tcl_data/encoding/`` (UTF-8 / 15-language text safety)
    and Python's ``tzdata/`` (IANA server-reset DST database).
    """
    norm = dest.replace("\\", "/").lower()
    if (
        norm.startswith("_tcl_data/tzdata/")
        or norm.startswith("_tcl_data/msgs/")
        or norm.startswith("_tk_data/demos/")
        or norm.startswith("_tk_data/images/")
        or norm.startswith("_tk_data/msgs/")
    ):
        return True
    if "/tests/" in norm or "/test/" in norm:
        return True
    if norm.endswith((".pyi", ".pxd", ".h", ".hpp", ".c", ".cpp", ".lib")):
        return True
    return False


a.binaries = [item for item in a.binaries if not _is_unused_standalone_codec(item[0])]
a.datas = [item for item in a.datas if not _is_unused_runtime_data(item[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PEP-HUD",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "branding" / "pep-hud.ico"),
    version=str(ROOT / "packaging" / "version_info.txt"),
)

bundle_name = f"PEP-HUD-v{VERSION}-win64" if EDITION == "unified" else f"PEP-HUD-v{VERSION}-win64-{EDITION}"

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=bundle_name,
)
