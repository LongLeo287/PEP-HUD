# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Centralized portable runtime storage path resolution for PEP HUD.

Resolution priority (strictly portable and isolated):
1. Explicit ``PEP_HUD_DATA_DIR`` environment override (CLI / tests).
2. User-selected custom folder via ``data_dir_override`` in
   ``pep-hud-bootstrap.json`` beside the app root.
3. Portable ``./data/`` directory directly beside the executable (when frozen)
   or repository / app root (when running from source).
4. Safe fallback to ``Documents\\PEP HUD\\data`` ONLY when ``./data/`` is
   read-only or unwritable (e.g. installed under Program Files).

Each portable installation is strictly self-contained and never reads, tracks,
or copies data from external app-data directories.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Final

BOOTSTRAP_CONFIG_NAME: Final[str] = "pep-hud-bootstrap.json"
PORTABLE_DATA_DIR_NAME: Final[str] = "data"
DOCUMENTS_APP_FOLDER: Final[str] = "PEP HUD"

HISTORY_DB_NAME: Final[str] = "overlay-history.sqlite3"
PROFILES_DB_NAME: Final[str] = "profiles.sqlite3"
USER_STATE_DB_NAME: Final[str] = "user-state.sqlite3"
OVERLAY_SETTINGS_NAME: Final[str] = "overlay-settings.json"
STATUS_BAR_SETTINGS_NAME: Final[str] = "status-bar-settings.json"
INSTALLER_SEED_SETTINGS_NAME: Final[str] = "settings.json"
REGISTRY_APP_KEY: Final[str] = r"Software\PEP HUD"
OVERLAY_LOG_NAME: Final[str] = "fishing-overlay.log"
ONBOARDING_STATE_NAME: Final[str] = "onboarding-state.json"
CLEANUP_SETTINGS_NAME: Final[str] = "cleanup-settings.json"
CLEANUP_DIAGNOSTIC_LOG_NAME: Final[str] = "cleanup-diagnostics.log"
CRASH_SENTINEL_NAME: Final[str] = "crash-sentinel.json"
PENDING_CRASH_REPORT_NAME: Final[str] = "pending-crash-report.json"


def record_last_paths_in_registry(
    data_dir: Path,
    app_dir: Path | None = None,
    *,
    winreg_mod=None,
) -> bool:
    """Record local per-user ``LastDataDir`` and ``LastAppDir`` under ``HKCU\\Software\\PEP HUD``.

    Strictly per-user and local-only (never touches any game registry and never
    transmits anywhere). Used by the Inno Setup installer to auto-detect a prior
    Portable ``data/`` directory for optional migration. Automatically skipped in
    headless test runs (``PEP_HUD_NO_REGISTRY=1`` or ``unittest``/``pytest``) unless
    a mock ``winreg_mod`` is explicitly passed.
    """
    if os.environ.get("PEP_HUD_NO_REGISTRY", "").strip() == "1":
        return False
    if winreg_mod is None:
        if sys.platform != "win32":
            return False
        if "unittest" in sys.modules or "pytest" in sys.modules:
            return False
        try:
            import winreg as winreg_mod  # type: ignore[no-redef]
        except ImportError:
            return False
    try:
        resolved_data = str(Path(data_dir).expanduser().resolve())
        resolved_app = str((Path(app_dir) if app_dir is not None else resolve_app_root()).expanduser().resolve())
        with winreg_mod.CreateKey(winreg_mod.HKEY_CURRENT_USER, REGISTRY_APP_KEY) as key:
            winreg_mod.SetValueEx(key, "LastDataDir", 0, winreg_mod.REG_SZ, resolved_data)
            winreg_mod.SetValueEx(key, "LastAppDir", 0, winreg_mod.REG_SZ, resolved_app)
        return True
    except OSError:
        return False


def load_installer_seed_settings(data_dir: Path) -> dict[str, object] | None:
    """Read optional installer-seeded ``<data_dir>/settings.json`` written on fresh install."""
    seed_path = Path(data_dir).expanduser().resolve() / INSTALLER_SEED_SETTINGS_NAME
    if not seed_path.is_file() or seed_path.is_symlink():
        return None
    try:
        raw = json.loads(seed_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    return raw if isinstance(raw, dict) else None


def preserve_corrupt_json(path: Path, *, now: datetime | None = None) -> Path | None:
    """Preserve a corrupt JSON file as ``<name>.broken-YYYYMMDD_HHMMSS`` before fallback.

    Never silently destroys user settings/profiles on sudden power loss or
    partial writes. Strictly skips symlinks and returns ``None`` if absent.
    """
    src = Path(path)
    try:
        if not src.is_file() or src.is_symlink():
            return None
        stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
        candidate = src.with_name(f"{src.name}.broken-{stamp}")
        suffix = 1
        while candidate.exists():
            candidate = src.with_name(f"{src.name}.broken-{stamp}-{suffix:02d}")
            suffix += 1
        shutil.copy2(src, candidate)
        return candidate
    except OSError:
        return None

_CSIDL_PERSONAL: Final[int] = 0x0005


def resolve_app_root() -> Path:
    """Return the portable application root directory."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    package_parent = Path(__file__).resolve().parent.parent
    if (package_parent / "pyproject.toml").is_file() or (package_parent / "assets").is_dir():
        return package_parent
    return Path.cwd().resolve()


def bootstrap_config_path(app_root: Path | None = None) -> Path:
    """Return the path to ``pep-hud-bootstrap.json`` beside the app root."""
    root = Path(app_root) if app_root is not None else resolve_app_root()
    return root / BOOTSTRAP_CONFIG_NAME


def read_data_dir_override(bootstrap_path: Path | None = None) -> Path | None:
    """Read custom ``data_dir_override`` from ``pep-hud-bootstrap.json``, if set."""
    cfg_path = Path(bootstrap_path) if bootstrap_path is not None else bootstrap_config_path()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    override = raw.get("data_dir_override")
    if not isinstance(override, str) or not override.strip():
        return None
    candidate = Path(os.path.expandvars(override.strip())).expanduser()
    if not candidate.is_absolute():
        candidate = cfg_path.parent / candidate
    return candidate.resolve()


def write_data_dir_override(
    target_dir: str | Path | None,
    bootstrap_path: Path | None = None,
) -> Path:
    """Atomically save or clear ``data_dir_override`` in ``pep-hud-bootstrap.json``."""
    cfg_path = Path(bootstrap_path) if bootstrap_path is not None else bootstrap_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    value = str(Path(target_dir).expanduser()) if target_dir is not None and str(target_dir).strip() else None
    payload = {"version": 1, "data_dir_override": value}
    fd, tmp_name = tempfile.mkstemp(prefix=f".{cfg_path.name}.", suffix=".tmp", dir=cfg_path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, cfg_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return cfg_path


def _windows_documents_dir() -> Path | None:
    if sys.platform != "win32":
        return None
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        # SHGetFolderPathW(NULL, CSIDL_PERSONAL, NULL, SHGFP_TYPE_CURRENT=0, buf)
        if shell32.SHGetFolderPathW(None, _CSIDL_PERSONAL, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except Exception:
        pass
    return None


def documents_fallback_data_dir() -> Path:
    """Return ``Documents\\PEP HUD\\data`` fallback when ``./data/`` is read-only."""
    docs = _windows_documents_dir() or (Path.home() / "Documents")
    return docs / DOCUMENTS_APP_FOLDER / PORTABLE_DATA_DIR_NAME


def is_directory_writable(path: Path) -> bool:
    """Accurately probe whether ``path`` (or its nearest existing ancestor) is writable."""
    probe_dir = Path(path)
    while not probe_dir.exists():
        parent = probe_dir.parent
        if parent == probe_dir:
            return False
        probe_dir = parent
    if not probe_dir.is_dir():
        return False
    probe_file: Path | None = None
    try:
        fd, name = tempfile.mkstemp(prefix=".pep_hud_probe_", suffix=".tmp", dir=probe_dir)
        os.close(fd)
        probe_file = Path(name)
        return True
    except OSError:
        return False
    finally:
        if probe_file is not None:
            try:
                probe_file.unlink()
            except OSError:
                pass


def _copy_sqlite_safe(src: Path, dst: Path) -> None:
    """Safely snapshot a SQLite DB (even if open elsewhere) into ``dst`` atomically."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        try:
            src_conn = sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
            try:
                dst_conn = sqlite3.connect(str(tmp_path), timeout=5)
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()
        except sqlite3.DatabaseError:
            shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _copy_file_atomic(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=dst.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        os.replace(tmp_path, dst)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def resolve_data_dir(
    *,
    app_root: Path | None = None,
    create: bool = False,
) -> Path:
    """Resolve the active runtime data directory according to portable rules."""
    env_override = os.environ.get("PEP_HUD_DATA_DIR")
    if isinstance(env_override, str) and env_override.strip():
        chosen = Path(os.path.expandvars(env_override.strip())).expanduser().resolve()
        if create:
            chosen.mkdir(parents=True, exist_ok=True)
        return chosen

    root = Path(app_root) if app_root is not None else resolve_app_root()
    custom_override = read_data_dir_override(bootstrap_config_path(root))
    if custom_override is not None and is_directory_writable(custom_override):
        chosen = custom_override
    else:
        portable = root / PORTABLE_DATA_DIR_NAME
        if is_directory_writable(portable):
            chosen = portable
        else:
            chosen = documents_fallback_data_dir()

    if create:
        chosen.mkdir(parents=True, exist_ok=True)
    return chosen


def default_data_dir(*, create: bool = False) -> Path:
    """Return the active portable data directory."""
    return resolve_data_dir(create=create)


def default_history_path(*, create: bool = False) -> Path:
    """Return the path to ``overlay-history.sqlite3`` inside the portable data dir."""
    return resolve_data_dir(create=create) / HISTORY_DB_NAME


def default_profiles_path(*, create: bool = False) -> Path:
    """Return the path to ``profiles.sqlite3`` inside the portable data dir."""
    return resolve_data_dir(create=create) / PROFILES_DB_NAME


def default_user_state_path(*, create: bool = False) -> Path:
    """Return the path to ``user-state.sqlite3`` inside the portable data dir."""
    return resolve_data_dir(create=create) / USER_STATE_DB_NAME


def default_overlay_settings_path(*, create: bool = False) -> Path:
    """Return the path to ``overlay-settings.json`` inside the portable data dir."""
    return resolve_data_dir(create=create) / OVERLAY_SETTINGS_NAME


def default_status_bar_settings_path(*, create: bool = False) -> Path:
    """Return the path to ``status-bar-settings.json`` inside the portable data dir."""
    return resolve_data_dir(create=create) / STATUS_BAR_SETTINGS_NAME


def default_logs_dir(*, create: bool = False) -> Path:
    """Return the ``logs/`` directory inside the portable data dir."""
    logs_dir = resolve_data_dir(create=create) / "logs"
    if create:
        logs_dir.mkdir(parents=True, exist_ok=True)
    return logs_dir


def default_overlay_log_path() -> Path:
    """Return the default rotating overlay log path inside ``<data_dir>/logs/``."""
    return default_logs_dir() / OVERLAY_LOG_NAME


__all__ = [
    "BOOTSTRAP_CONFIG_NAME",
    "CLEANUP_DIAGNOSTIC_LOG_NAME",
    "CLEANUP_SETTINGS_NAME",
    "CRASH_SENTINEL_NAME",
    "DOCUMENTS_APP_FOLDER",
    "HISTORY_DB_NAME",
    "ONBOARDING_STATE_NAME",
    "OVERLAY_LOG_NAME",
    "OVERLAY_SETTINGS_NAME",
    "PENDING_CRASH_REPORT_NAME",
    "PORTABLE_DATA_DIR_NAME",
    "PROFILES_DB_NAME",
    "STATUS_BAR_SETTINGS_NAME",
    "USER_STATE_DB_NAME",
    "bootstrap_config_path",
    "default_data_dir",
    "default_history_path",
    "default_logs_dir",
    "default_overlay_log_path",
    "default_overlay_settings_path",
    "default_profiles_path",
    "default_status_bar_settings_path",
    "default_user_state_path",
    "documents_fallback_data_dir",
    "is_directory_writable",
    "read_data_dir_override",
    "resolve_app_root",
    "resolve_data_dir",
    "write_data_dir_override",
]
