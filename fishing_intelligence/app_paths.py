# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Centralized portable runtime storage path resolution for PEP HUD.

Resolution priority (never defaults to ``%LOCALAPPDATA%``):
1. Explicit ``PEP_HUD_DATA_DIR`` environment override (CLI / tests).
2. User-selected custom folder via ``data_dir_override`` in
   ``pep-hud-bootstrap.json`` beside the app root.
3. Portable ``./data/`` directory directly beside the executable (when frozen)
   or repository / app root (when running from source).
4. Safe fallback to ``Documents\\PEP HUD\\data`` ONLY when ``./data/`` is
   read-only or unwritable (e.g. installed under Program Files).

Portable instances are strictly isolated: startup never silently copies or
tracks profiles/history from ``%LOCALAPPDATA%``, ``%APPDATA%``, or other
installations. ``migrate_legacy_data`` remains available only for explicit
manual invocation.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
from typing import Final

BOOTSTRAP_CONFIG_NAME: Final[str] = "pep-hud-bootstrap.json"
LEGACY_APP_DIR_NAME: Final[str] = "PetitPlanetTools"
PORTABLE_DATA_DIR_NAME: Final[str] = "data"
DOCUMENTS_APP_FOLDER: Final[str] = "PEP HUD"

HISTORY_DB_NAME: Final[str] = "overlay-history.sqlite3"
PROFILES_DB_NAME: Final[str] = "profiles.sqlite3"
USER_STATE_DB_NAME: Final[str] = "user-state.sqlite3"
OVERLAY_SETTINGS_NAME: Final[str] = "overlay-settings.json"
STATUS_BAR_SETTINGS_NAME: Final[str] = "status-bar-settings.json"
LEGACY_OVERLAY_SETTINGS_NAME: Final[str] = "petit_planet_overlay_settings.json"
LEGACY_STATUS_BAR_SETTINGS_NAME: Final[str] = "petit_planet_status_bar_settings.json"
OVERLAY_LOG_NAME: Final[str] = "fishing-overlay.log"

_SQLITE_MIGRATION_FILES: Final[tuple[str, ...]] = (
    HISTORY_DB_NAME,
    PROFILES_DB_NAME,
    USER_STATE_DB_NAME,
)
_SETTINGS_MIGRATION_PAIRS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (OVERLAY_SETTINGS_NAME, (OVERLAY_SETTINGS_NAME, LEGACY_OVERLAY_SETTINGS_NAME)),
    (STATUS_BAR_SETTINGS_NAME, (STATUS_BAR_SETTINGS_NAME, LEGACY_STATUS_BAR_SETTINGS_NAME)),
)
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
    """Return ``Documents\\PEP HUD\\data`` fallback (never ``%LOCALAPPDATA%``)."""
    docs = _windows_documents_dir() or (Path.home() / "Documents")
    return docs / DOCUMENTS_APP_FOLDER / PORTABLE_DATA_DIR_NAME


def legacy_localappdata_dir() -> Path:
    """Return the legacy ``%LOCALAPPDATA%\\PetitPlanetTools`` directory for migration only."""
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / ".local" / "share"))
    return base / LEGACY_APP_DIR_NAME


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


def migrate_legacy_data(
    target_dir: Path,
    *,
    legacy_dir: Path | None = None,
    app_root: Path | None = None,
) -> list[str]:
    """Non-destructively copy legacy DBs/settings into a fresh portable data dir.

    Runs ONLY when ``target_dir`` has no existing SQLite databases yet so newer
    portable data is never clobbered. Source files in ``%LOCALAPPDATA%`` are
    never modified or removed.
    """
    target = Path(target_dir)
    if any((target / name).exists() for name in _SQLITE_MIGRATION_FILES):
        return []
    src_legacy = Path(legacy_dir) if legacy_dir is not None else legacy_localappdata_dir()
    root = Path(app_root) if app_root is not None else resolve_app_root()
    try:
        if src_legacy.exists() and target.exists() and src_legacy.resolve() == target.resolve():
            return []
    except OSError:
        pass

    migrated: list[str] = []
    if src_legacy.is_dir():
        for db_name in _SQLITE_MIGRATION_FILES:
            src_db = src_legacy / db_name
            dst_db = target / db_name
            if src_db.is_file() and not dst_db.exists():
                _copy_sqlite_safe(src_db, dst_db)
                migrated.append(db_name)

    search_roots = tuple(p for p in (src_legacy, root) if p is not None and p.is_dir())
    for dst_name, candidate_names in _SETTINGS_MIGRATION_PAIRS:
        dst_file = target / dst_name
        if dst_file.exists():
            continue
        for search_dir in search_roots:
            found = next((search_dir / cand for cand in candidate_names if (search_dir / cand).is_file()), None)
            if found is not None:
                _copy_file_atomic(found, dst_file)
                migrated.append(dst_name)
                break
    return migrated


def resolve_data_dir(
    *,
    app_root: Path | None = None,
    create: bool = False,
    migrate: bool = False,
    legacy_dir: Path | None = None,
) -> Path:
    """Resolve the active runtime data directory according to portable rules."""
    env_override = os.environ.get("PEP_HUD_DATA_DIR")
    if isinstance(env_override, str) and env_override.strip():
        chosen = Path(os.path.expandvars(env_override.strip())).expanduser().resolve()
        if create:
            chosen.mkdir(parents=True, exist_ok=True)
        if migrate:
            migrate_legacy_data(chosen, legacy_dir=legacy_dir, app_root=app_root)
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
    if migrate:
        migrate_legacy_data(chosen, legacy_dir=legacy_dir, app_root=root)
    return chosen


def default_data_dir(*, create: bool = False, migrate: bool = False) -> Path:
    """Return the active portable data directory."""
    return resolve_data_dir(create=create, migrate=migrate)


def default_history_path(*, create: bool = False, migrate: bool = False) -> Path:
    """Return the path to ``overlay-history.sqlite3`` inside the portable data dir."""
    return resolve_data_dir(create=create, migrate=migrate) / HISTORY_DB_NAME


def default_profiles_path(*, create: bool = False, migrate: bool = False) -> Path:
    """Return the path to ``profiles.sqlite3`` inside the portable data dir."""
    return resolve_data_dir(create=create, migrate=migrate) / PROFILES_DB_NAME


def default_user_state_path(*, create: bool = False, migrate: bool = False) -> Path:
    """Return the path to ``user-state.sqlite3`` inside the portable data dir."""
    return resolve_data_dir(create=create, migrate=migrate) / USER_STATE_DB_NAME


def default_overlay_settings_path(*, create: bool = False, migrate: bool = False) -> Path:
    """Return the path to ``overlay-settings.json`` inside the portable data dir."""
    return resolve_data_dir(create=create, migrate=migrate) / OVERLAY_SETTINGS_NAME


def default_status_bar_settings_path(*, create: bool = False, migrate: bool = False) -> Path:
    """Return the path to ``status-bar-settings.json`` inside the portable data dir."""
    return resolve_data_dir(create=create, migrate=migrate) / STATUS_BAR_SETTINGS_NAME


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
    "DOCUMENTS_APP_FOLDER",
    "HISTORY_DB_NAME",
    "LEGACY_APP_DIR_NAME",
    "OVERLAY_LOG_NAME",
    "OVERLAY_SETTINGS_NAME",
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
    "legacy_localappdata_dir",
    "migrate_legacy_data",
    "read_data_dir_override",
    "resolve_app_root",
    "resolve_data_dir",
    "write_data_dir_override",
]
