# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Single unified entry point for PEP HUD v1.0.0 (source & portable EXE).

Supports:
- Default mode: launches the pure-native Tk/Win32 Management Window + System
  Tray (single-instance guarded) with background read-only Overlay controls.
- ``--version``: prints ``PEP HUD 1.0.0 (<edition>)`` and exits ``0``.
- ``--self-check``: runs a fast, 100% read-only headless verification of the
  bundled catalog, OCR manifest & models, SIL OFL font, branding icon/logo,
  edition locales, and portable ``./data/`` storage resolution (never touches
  ``%LOCALAPPDATA%``), prints a JSON report, and exits ``0`` on success.
- ``--overlay-only``: forwards remaining arguments directly to
  ``fishing_intelligence.overlay:main`` (used by frozen portable EXEs to spawn
  the detached BelowNormal read-only overlay subprocess).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Sequence

from .app_paths import (
    OVERLAY_SETTINGS_NAME,
    PORTABLE_DATA_DIR_NAME,
    STATUS_BAR_SETTINGS_NAME,
    load_installer_seed_settings,
    record_last_paths_in_registry,
    resolve_app_root,
    resolve_data_dir,
)
from .assets import (
    asset_icon_summary,
    resolve_asset_root,
    resolve_branding_icon,
    resolve_branding_logo,
    resolve_font_asset,
)
from .database import BUNDLED_CATALOG, LocalDatabase, resolve_active_catalog_path
from .i18n import (
    APP_VERSION,
    get_active_edition,
    list_selectable_locales,
    normalize_edition,
    t,
)
from .ocr import _resolve_model_dir, verified_ocr_summary
from .overlay_settings import OverlaySettingsStore


def _verify_runtime_stack(
    *,
    edition: str,
    model_dir: Path,
    font_path: Path | None,
    ico_path: Path | None,
    logo_path: Path | None,
) -> dict[str, object]:
    """Verify frozen/runtime DLLs with real cv2, Pillow, RapidOCR/OnnxOcrProvider, Tk, and SSL checks."""
    checks: dict[str, dict[str, object]] = {}
    synthetic_img = None

    try:
        from PIL import Image, ImageDraw, ImageFont

        if logo_path is None or ico_path is None or font_path is None:
            raise RuntimeError("required branding or font asset missing")
        with Image.open(logo_path) as logo:
            logo.load()
            logo_size = list(logo.size)
        with Image.open(ico_path) as ico:
            ico.load()
            ico_size = list(ico.size)
        synthetic_img = Image.new("RGB", (440, 100), (255, 255, 255))
        draw = ImageDraw.Draw(synthetic_img)
        font = ImageFont.truetype(str(font_path), 40)
        draw.text((28, 24), "PEP HUD 2026", fill=(20, 20, 20), font=font)
        checks["pillow"] = {
            "ok": True,
            "logo_size": logo_size,
            "ico_size": ico_size,
            "font": font_path.name,
        }
    except Exception as exc:
        checks["pillow"] = {"ok": False, "error": str(exc)}

    try:
        import cv2
        import numpy as np
        from .ocr import configure_opencv_cpu_only

        cv_cfg = configure_opencv_cpu_only()
        sample = np.asarray(synthetic_img) if synthetic_img is not None else np.zeros((32, 64, 3), dtype=np.uint8)
        bgr = cv2.cvtColor(sample, cv2.COLOR_RGB2BGR)
        resized = cv2.resize(bgr, (32, 16), interpolation=cv2.INTER_AREA)
        diff = cv2.absdiff(resized, resized)
        tmpl = resized[:8, :8]
        matched = cv2.matchTemplate(resized, tmpl, cv2.TM_CCOEFF_NORMED)
        ok_enc, enc_buf = cv2.imencode(".png", resized)
        decoded = cv2.imdecode(enc_buf, cv2.IMREAD_COLOR) if ok_enc else None
        checks["cv2"] = {
            "ok": bool(
                bgr.shape == sample.shape
                and diff.shape == resized.shape
                and int(diff.max()) == 0
                and matched.size > 0
                and decoded is not None
                and decoded.shape == resized.shape
                and not cv_cfg.get("opencl", True)
                and int(cv_cfg.get("threads", 0)) == 1
            ),
            "version": str(getattr(cv2, "__version__", "")),
            "opencl": bool(cv_cfg.get("opencl", False)),
            "threads": int(cv_cfg.get("threads", 1)),
        }
    except Exception as exc:
        checks["cv2"] = {"ok": False, "error": str(exc)}

    try:
        from rapidocr import RapidOCR  # noqa: F401
        from .ocr import OnnxOcrProvider

        if synthetic_img is None:
            raise RuntimeError("synthetic image unavailable")
        ocr_lang = "zh-CN" if edition == "cjk" else "vi-VN"
        provider = OnnxOcrProvider(language=ocr_lang, model_dir=model_dir)
        lines = provider._read_lines(synthetic_img)
        joined = " ".join(text.strip() for text, _score in lines if text and text.strip())
        normalized = joined.upper()
        matched = provider.inferences >= 1 and "PEP" in normalized and "2026" in normalized
        checks["ocr"] = {
            "ok": bool(matched),
            "language": ocr_lang,
            "inferences": int(provider.inferences),
            "recognized_text": joined,
            "lines": [[text, score] for text, score in lines],
        }
    except Exception as exc:
        checks["ocr"] = {"ok": False, "error": str(exc)}

    try:
        import tkinter as tk
        from PIL import ImageTk

        root = tk.Tk()
        try:
            root.withdraw()
            photo = ImageTk.PhotoImage(synthetic_img, master=root) if synthetic_img is not None else None
            root.update_idletasks()
            photo_w = int(photo.width()) if photo is not None else 0
        finally:
            root.destroy()
        checks["tkinter"] = {"ok": photo_w == 440, "photo_width": photo_w}
    except Exception as exc:
        checks["tkinter"] = {"ok": False, "error": str(exc)}

    try:
        import ssl
        import urllib.request
        from . import updater

        ssl_ctx = ssl.create_default_context()
        checks["https_updater"] = {
            "ok": bool(
                ssl_ctx is not None
                and callable(urllib.request.urlopen)
                and callable(updater.check_for_update)
            ),
            "openssl_version": str(getattr(ssl, "OPENSSL_VERSION", "")),
        }
    except Exception as exc:
        checks["https_updater"] = {"ok": False, "error": str(exc)}

    try:
        from .i18n import SUPPORTED_LANGUAGES, clear_locale_cache, t as _i18n_t

        clear_locale_cache()
        en_title = _i18n_t("checklist.overlay_title", "en")
        en_orders = _i18n_t("orders.tab_title", "en")
        script_ranges = {
            "th": (0x0E00, 0x0E7F),
            "ru": (0x0400, 0x04FF),
            "ko": (0xAC00, 0xD7AF),
            "ja": (0x3040, 0x9FFF),
            "zh-CN": (0x4E00, 0x9FFF),
            "zh-TW": (0x4E00, 0x9FFF),
        }
        bad_locales: list[str] = []
        samples: dict[str, str] = {}
        for code in SUPPORTED_LANGUAGES:
            ct = _i18n_t("checklist.overlay_title", code)
            ot = _i18n_t("orders.tab_title", code)
            samples[code] = ct
            if not ct or ct == "checklist.overlay_title":
                bad_locales.append(f"{code}:missing")
                continue
            if code != "en" and ct == en_title and ot == en_orders:
                bad_locales.append(f"{code}:english_fallback")
                continue
            rng = script_ranges.get(code)
            if rng is not None and not any(rng[0] <= ord(ch) <= rng[1] for ch in ct):
                bad_locales.append(f"{code}:wrong_script")
        checks["i18n_15_locales"] = {
            "ok": len(bad_locales) == 0 and len(samples) == 15,
            "count": len(samples),
            "bad": bad_locales,
            "th_sample": samples.get("th", ""),
            "ja_sample": samples.get("ja", ""),
            "zh_cn_sample": samples.get("zh-CN", ""),
            "ko_sample": samples.get("ko", ""),
        }
    except Exception as exc:
        checks["i18n_15_locales"] = {"ok": False, "error": str(exc)}

    all_ok = all(bool(item.get("ok")) for item in checks.values())
    return {"ok": all_ok, "checks": checks}


def run_self_check(
    *,
    edition: str | None = None,
    data_dir: Path | None = None,
    verify_runtime: bool = False,
) -> dict[str, object]:
    """Perform a fast, read-only self-check of the PEP HUD runtime & portable storage."""
    active_edition = normalize_edition(edition or get_active_edition())
    app_root = resolve_app_root()
    resolved_data = (
        Path(data_dir).expanduser().resolve()
        if data_dir is not None
        else resolve_data_dir(app_root=app_root, create=True)
    )
    resolved_data.mkdir(parents=True, exist_ok=True)
    localappdata = os.environ.get("LOCALAPPDATA", "")
    in_localappdata = False
    if localappdata:
        try:
            in_localappdata = resolved_data.is_relative_to(Path(localappdata).resolve())
        except (OSError, ValueError):
            in_localappdata = False
    settings_path = resolved_data / OVERLAY_SETTINGS_NAME
    if not settings_path.exists():
        OverlaySettingsStore(settings_path).save(OverlaySettingsStore(settings_path).load())

    catalog_ok = False
    entity_count = 0
    i18n_locales: list[str] = []
    active_catalog_path = resolve_active_catalog_path(resolved_data)
    with LocalDatabase.open_catalog(data_dir=resolved_data) as db:
        integrity = db.connection.execute("PRAGMA integrity_check").fetchone()[0]
        catalog_ok = integrity == "ok"
        entity_count = int(db.connection.execute("SELECT COUNT(*) FROM catalog_entities").fetchone()[0])
        i18n_locales = [
            str(row[0])
            for row in db.connection.execute("SELECT DISTINCT lang FROM entity_i18n ORDER BY lang").fetchall()
        ]

    asset_root = resolve_asset_root()
    font_path = resolve_font_asset()
    ico_path = resolve_branding_icon(asset_root)
    logo_path = resolve_branding_logo(asset_root)
    icons = asset_icon_summary(asset_root)

    model_dir = _resolve_model_dir()
    ocr_info = verified_ocr_summary(model_dir, data_dir=resolved_data)

    locales = [info.code for info in list_selectable_locales(edition=active_edition)]
    sample_en = t("tabs.profiles", "en")
    from .lang_packs import BUILTIN_LANGUAGES, list_installed_languages, load_manifest
    lp_manifest = load_manifest(app_root=app_root, data_dir=resolved_data)
    installed_langs = list(list_installed_languages(data_dir=resolved_data, manifest=lp_manifest))

    runtime_checks: dict[str, object] | None = None
    if verify_runtime:
        runtime_checks = _verify_runtime_stack(
            edition=active_edition,
            model_dir=model_dir,
            font_path=font_path,
            ico_path=ico_path,
            logo_path=logo_path,
        )

    report = {
        "ok": bool(
            catalog_ok
            and not in_localappdata
            and resolved_data.is_dir()
            and font_path is not None
            and ico_path is not None
            and logo_path is not None
            and icons.get("available")
            and ocr_info.get("ok")
            and len(locales) in (6, 9, 15)
            and bool(sample_en)
            and bool(lp_manifest.get("packs"))
            and (runtime_checks is None or bool(runtime_checks.get("ok")))
        ),
        "app": "PEP HUD",
        "author": "LongLeo",
        "license": "AGPL-3.0-or-later",
        "version": APP_VERSION,
        "edition": active_edition,
        "frozen": bool(getattr(sys, "frozen", False)),
        "app_root": str(app_root),
        "data_dir": str(resolved_data),
        "portable_beside_root": resolved_data == (app_root / PORTABLE_DATA_DIR_NAME),
        "uses_localappdata": in_localappdata,
        "catalog": {
            "path": str(active_catalog_path),
            "integrity_ok": catalog_ok,
            "entities": entity_count,
            "i18n_locales": len(i18n_locales),
        },
        "assets": {
            "font": font_path.name if font_path is not None else None,
            "ico": ico_path.name if ico_path is not None else None,
            "logo": logo_path.name if logo_path is not None else None,
            "icons": int(icons.get("unique_icon_files") or 0),
        },
        "ocr": ocr_info,
        "selectable_locales": locales,
        "lang_packs": {
            "manifest_schema": lp_manifest.get("schema_version"),
            "manifest_packs": len(lp_manifest.get("packs") or {}),
            "builtin_languages": list(BUILTIN_LANGUAGES),
            "installed_languages": installed_langs,
        },
    }
    if runtime_checks is not None:
        report["runtime_checks"] = runtime_checks
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pep-hud",
        description=f"PEP HUD v{APP_VERSION} — Pure-Native Read-Only Overlay & Manager for Petit Planet",
    )
    parser.add_argument("--version", action="store_true", help="print PEP HUD version and edition, then exit")
    parser.add_argument("--self-check", action="store_true", help="run read-only runtime & portable storage self-check")
    parser.add_argument(
        "--verify-runtime",
        action="store_true",
        help="with --self-check, also execute cv2, Pillow, RapidOCR/OnnxOcrProvider inference, Tkinter, and SSL checks",
    )
    parser.add_argument("--overlay-only", action="store_true", help="run only the read-only overlay subprocess")
    parser.add_argument("--data-dir", type=Path, help="override portable data directory")
    parser.add_argument("--edition", choices=("unified", "latin", "cjk"), default=None, help="override edition (unified, latin, or cjk)")
    parser.add_argument("--minimized", action="store_true", help="start minimized to System Tray")
    parser.add_argument("--no-tray", action="store_true", help="disable Win32 System Tray icon")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if "--exit-watcher" in raw_argv:
        watcher_args = [arg for arg in raw_argv if arg != "--exit-watcher"]
        from .process_session import main as watcher_main
        return int(watcher_main(watcher_args))
    if "--overlay-only" in raw_argv:
        overlay_args = [arg for arg in raw_argv if arg != "--overlay-only"]
        if "--run" not in overlay_args and "--help" not in overlay_args and "-h" not in overlay_args:
            overlay_args.insert(0, "--run")
        from .overlay import main as overlay_main
        return int(overlay_main(overlay_args))

    args = build_parser().parse_args(raw_argv)
    active_edition = normalize_edition(args.edition or get_active_edition())

    if args.version:
        print(f"PEP HUD {APP_VERSION} ({active_edition})")
        return 0

    if args.self_check:
        report = run_self_check(
            edition=args.edition,
            data_dir=args.data_dir,
            verify_runtime=bool(args.verify_runtime),
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    from .crash_guard import (
        is_interactive_desktop,
        mark_clean_exit,
        record_exception_crash,
        show_standalone_crash_dialog,
    )
    from .error_log import disable_crash_faulthandler, enable_crash_faulthandler, prune_old_logs
    from .ocr import configure_opencv_cpu_only
    from .updater import cleanup_stale_update_artifacts

    guard = SingleInstanceWakeGuard()
    if not guard.acquire():
        woke = guard.signal_existing()
        if not woke and is_interactive_desktop():
            show_already_running_messagebox(data_dir=args.data_dir)
        return 0

    started_mono = time.monotonic()
    crash_data_dir = (
        Path(args.data_dir).expanduser().resolve()
        if args.data_dir is not None
        else resolve_data_dir(create=True)
    )
    os.environ["PEP_HUD_DATA_DIR"] = str(crash_data_dir)
    configure_opencv_cpu_only()
    try:
        cleanup_stale_update_artifacts(resolve_app_root())
    except Exception:
        pass
    try:
        record_last_paths_in_registry(crash_data_dir, resolve_app_root())
    except Exception:
        pass
    try:
        ov_path = crash_data_dir / OVERLAY_SETTINGS_NAME
        if not ov_path.is_file():
            seed = load_installer_seed_settings(crash_data_dir)
            if isinstance(seed, dict):
                ov_store = OverlaySettingsStore(ov_path)
                seeded_ov = ov_store.load()
                ov_store.save(seeded_ov)
                sb_path = crash_data_dir / STATUS_BAR_SETTINGS_NAME
                if not sb_path.is_file():
                    from .overlay_settings import StatusSettingsStore

                    sb_store = StatusSettingsStore(sb_path)
                    sb_store.save(sb_store.load())
    except Exception:
        pass
    try:
        prune_old_logs(crash_data_dir)
    except Exception:
        pass
    try:
        enable_crash_faulthandler(crash_data_dir)
    except Exception:
        pass
    clean_exit = False
    try:
        from .manager_window import main as manager_main, set_windows_app_user_model_id

        set_windows_app_user_model_id()
        mgr_argv: list[str] = []
        if args.data_dir is not None:
            mgr_argv.extend(["--data-dir", str(args.data_dir)])
        if args.edition is not None:
            mgr_argv.extend(["--edition", args.edition])
        if args.minimized:
            mgr_argv.append("--minimized")
        if args.no_tray:
            mgr_argv.append("--no-tray")
        rc = int(manager_main(mgr_argv, single_instance_guard=guard))
        clean_exit = True
        return rc
    except Exception as exc:
        record = record_exception_crash(
            crash_data_dir,
            source="app_main",
            exc_type=type(exc),
            exc_value=exc,
            exc_tb=exc.__traceback__,
            component="manager",
            app_root=resolve_app_root(),
            started_monotonic=started_mono,
        )
        if is_interactive_desktop():
            try:
                show_standalone_crash_dialog(
                    record,
                    data_dir=crash_data_dir,
                    app_root=resolve_app_root(),
                )
            except Exception:
                pass
        return 1
    finally:
        guard.release()
        if clean_exit:
            try:
                mark_clean_exit(crash_data_dir, component="manager")
            except OSError:
                pass
        disable_crash_faulthandler(clean_exit=clean_exit)


MANAGER_SINGLE_INSTANCE_MUTEX = "Local\\PEP_HUD_Manager_SingleInstance_v1"
MANAGER_SINGLE_INSTANCE_WAKE = "Local\\PEP_HUD_Manager_Wake_v1"


def show_already_running_messagebox(data_dir: Path | None = None) -> bool:
    """Display a localized Win32 MessageBox when PEP HUD is already running and wake failed."""
    if sys.platform != "win32":
        return False
    lang = "vi"
    try:
        resolved = Path(data_dir).expanduser().resolve() if data_dir is not None else resolve_data_dir(create=False)
        ov_path = resolved / OVERLAY_SETTINGS_NAME
        if ov_path.is_file():
            raw = json.loads(ov_path.read_text(encoding="utf-8"))
            lang = str(raw.get("language") or raw.get("locale") or "vi")
    except Exception:
        pass
    msg = t("app.already_running_notice", lang)
    title = t("app.name", lang)
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.MessageBoxW.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT)
        u32.MessageBoxW.restype = ctypes.c_int
        u32.MessageBoxW(None, msg, title, 0x00000040 | 0x00010000)
        return True
    except Exception:
        return False


class SingleInstanceWakeGuard:
    """Zero-socket Win32 named ``CreateMutexW`` + ``CreateEventW`` single-instance wake guard."""

    def __init__(self, scope_id: str | None = None) -> None:
        if scope_id is None:
            self.mutex_name = MANAGER_SINGLE_INSTANCE_MUTEX
            self.wake_event_name = MANAGER_SINGLE_INSTANCE_WAKE
        else:
            digest = hashlib.sha256(str(scope_id).encode("utf-8")).hexdigest()[:24]
            self.mutex_name = f"{MANAGER_SINGLE_INSTANCE_MUTEX}_{digest}"
            self.wake_event_name = f"{MANAGER_SINGLE_INSTANCE_WAKE}_{digest}"
        self._mutex_handle: int = 0
        self._wake_handle: int = 0
        self._k32 = None
        self.acquired: bool = False

    def _kernel32(self):
        if self._k32 is None:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
            k32.CreateMutexW.restype = wintypes.HANDLE
            k32.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
            k32.CreateEventW.restype = wintypes.HANDLE
            k32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
            k32.OpenEventW.restype = wintypes.HANDLE
            k32.SetEvent.argtypes = (wintypes.HANDLE,)
            k32.SetEvent.restype = wintypes.BOOL
            k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
            k32.WaitForSingleObject.restype = wintypes.DWORD
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.CloseHandle.restype = wintypes.BOOL
            self._k32 = k32
        return self._k32

    def acquire(self) -> bool:
        if sys.platform != "win32":
            self.acquired = True
            return True
        import ctypes

        k32 = self._kernel32()
        ctypes.set_last_error(0)
        handle = k32.CreateMutexW(None, False, self.mutex_name)
        err = ctypes.get_last_error()
        if not handle:
            return False
        if err == 183:
            k32.CloseHandle(handle)
            self.acquired = False
            return False
        self._mutex_handle = int(handle)
        wake = k32.CreateEventW(None, False, False, self.wake_event_name)
        self._wake_handle = int(wake or 0)
        self.acquired = True
        return True

    def signal_existing(self) -> bool:
        if sys.platform != "win32":
            return False
        k32 = self._kernel32()
        handle = k32.OpenEventW(0x0002 | 0x00100000, False, self.wake_event_name)
        if handle:
            try:
                return bool(k32.SetEvent(handle))
            finally:
                k32.CloseHandle(handle)
        return False

    def poll_wake_requested(self, timeout_ms: int = 0) -> bool:
        if sys.platform != "win32" or not self._wake_handle:
            return False
        from ctypes import wintypes

        return int(self._kernel32().WaitForSingleObject(wintypes.HANDLE(self._wake_handle), int(timeout_ms))) == 0

    def release(self) -> None:
        if sys.platform == "win32" and self._k32 is not None:
            from ctypes import wintypes

            for attr in ("_wake_handle", "_mutex_handle"):
                h = getattr(self, attr, 0)
                if h:
                    try:
                        self._k32.CloseHandle(wintypes.HANDLE(h))
                    except Exception:
                        pass
                    setattr(self, attr, 0)
        self.acquired = False


__all__ = [
    "MANAGER_SINGLE_INSTANCE_MUTEX",
    "MANAGER_SINGLE_INSTANCE_WAKE",
    "SingleInstanceWakeGuard",
    "build_parser",
    "main",
    "run_self_check",
    "show_already_running_messagebox",
]


if __name__ == "__main__":
    raise SystemExit(main())
