# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Modular Settings IA helpers for ManagerWindow (Item 166).

Provides pure, UI-independent building blocks:
- Clear Settings navigation groups and section metadata with search keywords.
- Diacritic-folded full-content Settings search filtering.
- Privacy-safe JSON Settings Backup & Restore (never exports UIDs, player names,
  star codes, tokens, or SQLite databases; validates schema fail-closed).
- Recoverable Reset to Defaults (creates ``.bak`` snapshots, preserves profiles
  and session history).
- Read-only, zero-PII Environment & Health Diagnostic snapshot for Settings UI.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import platform
import sqlite3
import sys
import tempfile
from typing import Any, Callable, Mapping, Sequence
import unicodedata
import zipfile

from .database import BUNDLED_CATALOG
from .error_log import collect_error_log_entries, redact_log_text
from .i18n import APP_VERSION
from .issue_reporter import (
    collect_sensitive_terms,
    redact_issue_text,
    resolve_github_oauth_client_id,
)
from .overlay_history import OverlayHistory
from .overlay_settings import OverlaySettings, OverlaySettingsStore, StatusBarSettingsStore, StatusSettings

SETTINGS_BACKUP_SCHEMA_VERSION = 1

# Privacy fields stripped from exported Settings backups so backups are safe to share.
_SENSITIVE_SETTING_KEYS: frozenset[str] = frozenset({"tracking_uid_override"})


@dataclass(frozen=True, slots=True)
class SettingsGroupSpec:
    key: str
    title_key: str


@dataclass(frozen=True, slots=True)
class SettingsSectionSpec:
    key: str
    group: str
    icon: str
    title_key: str
    subtitle_key: str
    search_keys: tuple[str, ...]
    fallback_keywords: tuple[str, ...] = ()


SETTINGS_GROUPS: tuple[SettingsGroupSpec, ...] = (
    SettingsGroupSpec("overlay", "settings.group_overlay"),
    SettingsGroupSpec("system", "settings.group_system"),
    SettingsGroupSpec("diagnostics", "settings.group_diagnostics"),
)


SETTINGS_SECTIONS: tuple[SettingsSectionSpec, ...] = (
    SettingsSectionSpec(
        key="general",
        group="overlay",
        icon="entity:icon:materials:30025",
        title_key="settings.nav_general",
        subtitle_key="settings.subtitle_general",
        search_keys=(
            "settings.tab_general",
            "settings.section_appearance",
            "settings.app_language",
            "settings.app_language_hint",
            "settings.game_language",
            "settings.game_language_hint",
            "settings.theme",
            "settings.theme_hint",
            "settings.theme_dark",
            "settings.theme_light",
            "settings.theme_system",
            "settings.section_display_privacy",
            "settings.opacity",
            "settings.opacity_hint",
            "settings.streamer_mode",
            "settings.streamer_mode_hint",
            "settings.master_auto_hide",
            "settings.master_auto_hide_hint",
            "settings.hud_motion_toggle",
            "settings.hud_transition_speed",
            "settings.status_auto_hide",
            "settings.status_auto_hide_hint",
        ),
        fallback_keywords=(
            "general", "language", "locale", "theme", "dark", "light", "system",
            "opacity", "obs", "streamer", "privacy", "idle", "auto-hide",
            "master", "transition", "animation", "motion", "speed",
        ),
    ),
    SettingsSectionSpec(
        key="hud_overlay",
        group="overlay",
        icon="entity:icon:fish:41001",
        title_key="settings.nav_hud_overlay",
        subtitle_key="settings.subtitle_hud_overlay",
        search_keys=(
            "settings.tab_status_bar",
            "settings.tab_noti_orders",
            "settings.tab_hotkeys",
            "settings.section_hud_overlay",
            "presets.bar_title",
            "presets.full",
            "presets.minimal",
            "presets.orders_grind",
            "presets.livestream",
            "orders.chime_section_title",
            "orders.chime_section_hint",
            "orders.chime_tone_label",
            "orders.chime_volume_label",
            "orders.chime_preview_btn",
            "hotkeys.section_title",
            "hotkeys.section_hint",
            "hotkeys.master_enable",
            "hotkeys.action_toggle_overlay",
            "hotkeys.action_toggle_streamer_mode",
            "hotkeys.action_rescan_uid_language",
            "hotkeys.reset_defaults",
            "settings.row1_card_title",
            "settings.row2_card_title",
            "settings.row3_card_title",
            "settings.mode_full",
            "settings.mode_compact",
            "settings.show_row3",
            "settings.row3_hint",
            "settings.row3_auto_hide",
            "settings.row3_auto_hide_hint",
            "settings.activity_card_title",
            "settings.orders_overlay_card_title",
            "settings.per_item_auto_hide",
            "status_bar.clock",
            "status_bar.playtime",
            "status_bar.stamina_spent",
            "status_bar.coins",
            "fauna.fish",
            "fauna.shellfish",
            "fauna.insect",
            "gather.wood",
            "gather.sap",
            "gather.ore",
            "gather.fruit",
            "gather.flower",
            "gather.shell",
            "gather.coral",
            "gather.mushroom",
            "gather.weed",
            "gather.crop",
        ),
        fallback_keywords=(
            "hud", "overlay", "compact", "full", "icon",
            "row 1", "row 2", "row 3", "status bar", "clock", "playtime", "stamina", "coins",
            "fish", "shore", "insect", "gather", "wood", "ore", "coral", "shell", "mushroom", "crop",
            "noti", "notification", "activity", "orders",
            "hotkey", "hotkeys", "shortcut", "shortcuts", "keybind", "rebind",
            "phim tat", "ctrl", "shift", "alt", "streamer", "rescan",
            "preset", "presets", "cau hinh nhanh", "livestream", "cay don", "toi gian",
            "chime", "sound", "audio", "bell", "am bao", "chuong", "am luong",
        ),
    ),
    SettingsSectionSpec(
        key="lang_packs",
        group="system",
        icon="entity:icon:flowers:50195",
        title_key="settings.nav_lang_packs",
        subtitle_key="settings.subtitle_lang_packs",
        search_keys=(
            "lang_packs.manager_title",
            "lang_packs.manager_subtitle",
            "lang_packs.section_builtin",
            "lang_packs.section_installed",
            "lang_packs.section_available",
            "lang_packs.badge_builtin",
            "lang_packs.download_btn",
            "lang_packs.delete_btn",
            "lang_packs.storage_used",
        ),
        fallback_keywords=(
            "language", "languages", "lang pack", "lang packs", "pack", "packs",
            "ocr", "font", "fonts", "download", "delete", "storage", "cjk",
            "japanese", "korean", "chinese", "russian", "thai", "spanish", "french", "german",
            "ngon ngu", "goi ngon ngu", "tai xuong",
        ),
    ),
    SettingsSectionSpec(
        key="system",
        group="system",
        icon="entity:icon:trees:50000",
        title_key="settings.nav_system",
        subtitle_key="settings.subtitle_system",
        search_keys=(
            "settings.section_storage",
            "settings.data_folder",
            "settings.data_folder_hint",
            "settings.section_behavior",
            "settings.close_behavior",
            "settings.close_to_tray",
            "settings.close_exit",
            "settings.start_with_windows",
            "settings.start_with_windows_hint",
            "settings.auto_start_with_game",
            "settings.auto_start_with_game_hint",
            "settings.section_backup_reset",
            "settings.backup_reset_hint",
            "settings.backup_export_btn",
            "settings.backup_restore_btn",
            "settings.reset_defaults_btn",
            "backup.section_title",
            "backup.section_hint",
            "backup.export_btn",
            "backup.restore_btn",
            "backup.auto_status_label",
        ),
        fallback_keywords=("folder", "portable", "tray", "startup", "windows", "backup", "export", "restore", "import", "reset", "default", "zip", "sqlite", "sao luu", "khoi phuc"),
    ),
    SettingsSectionSpec(
        key="cleanup",
        group="system",
        icon="entity:icon:materials:30031",
        title_key="settings.nav_cleanup",
        subtitle_key="settings.subtitle_cleanup",
        search_keys=(
            "cleanup.section_files",
            "cleanup.files_hint",
            "cleanup.clear_cache_btn",
            "cleanup.clear_temp_btn",
            "cleanup.section_retention",
            "cleanup.retention_hint",
            "cleanup.retention_label",
            "cleanup.retention_never",
            "cleanup.retention_7",
            "cleanup.retention_15",
            "cleanup.retention_30",
            "cleanup.apply_retention_btn",
        ),
        fallback_keywords=("cleanup", "clean", "cache", "temp", "temporary", "retention", "logs", "history", "delete", "prune"),
    ),
    SettingsSectionSpec(
        key="updates",
        group="system",
        icon="entity:icon:plants:120012",
        title_key="settings.nav_updates",
        subtitle_key="settings.subtitle_updates",
        search_keys=(
            "settings.section_updates",
            "settings.check_updates",
            "settings.auto_check_updates",
            "settings.auto_install_updates",
            "settings.auto_install_updates_hint",
            "settings.edition_label",
        ),
        fallback_keywords=("update", "release", "version", "edition", "download", "github"),
    ),
    SettingsSectionSpec(
        key="error_log",
        group="diagnostics",
        icon="entity:icon:recipes:2010024",
        title_key="settings.nav_error_log",
        subtitle_key="settings.subtitle_error_log",
        search_keys=(
            "settings.section_diagnostics",
            "settings.diagnostics_hint",
            "settings.diagnostics_export",
            "settings.diagnostics_reset_onboarding",
            "settings.section_error_log",
            "settings.error_log_privacy_hint",
            "settings.error_log_copy",
            "settings.error_log_clear",
            "report_issue.button",
        ),
        fallback_keywords=("diagnostic", "diagnostics", "health", "ocr", "database", "log", "error", "bug", "issue", "report", "oauth"),
    ),
    SettingsSectionSpec(
        key="about",
        group="diagnostics",
        icon="entity:icon:insects:44052",
        title_key="settings.nav_about",
        subtitle_key="settings.subtitle_about",
        search_keys=(
            "settings.about_links_title",
            "settings.about_link_github",
            "settings.about_link_releases",
            "settings.about_link_issues",
            "settings.about_link_donate",
            "settings.about_license_badge",
        ),
        fallback_keywords=("about", "license", "agpl", "github", "donate", "version", "credits"),
    ),
)

SETTINGS_SECTION_BY_KEY: Mapping[str, SettingsSectionSpec] = {
    spec.key: spec for spec in SETTINGS_SECTIONS
}


@dataclass(frozen=True, slots=True)
class SettingsSearchResult:
    query: str
    matched_sections: tuple[str, ...]
    matched_groups: tuple[str, ...]
    total_matches: int


def fold_search_text(text: str) -> str:
    """Normalize text for diacritic-insensitive, case-insensitive settings search."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", str(text))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    folded = (
        stripped.replace("đ", "d")
        .replace("Đ", "d")
        .replace("ı", "i")
        .replace("İ", "i")
        .casefold()
    )
    return " ".join(folded.split())


def build_section_search_corpus(
    translate: Callable[[str], str],
    sections: Sequence[SettingsSectionSpec] = SETTINGS_SECTIONS,
) -> dict[str, str]:
    """Build a folded searchable text blob per Settings section using live locale strings."""
    corpus: dict[str, str] = {}
    for spec in sections:
        parts: list[str] = [spec.key]
        for key in (spec.title_key, spec.subtitle_key, *spec.search_keys):
            val = translate(key)
            if isinstance(val, str) and val and val != key:
                parts.append(val)
        parts.extend(spec.fallback_keywords)
        corpus[spec.key] = fold_search_text(" ".join(parts))
    return corpus


def filter_settings_sections(
    query: str,
    section_corpus: Mapping[str, str],
    sections: Sequence[SettingsSectionSpec] = SETTINGS_SECTIONS,
) -> SettingsSearchResult:
    """Filter Settings sections by multi-token query across titles, descriptions, and keywords."""
    folded_q = fold_search_text(query)
    if not folded_q:
        all_keys = tuple(spec.key for spec in sections)
        all_groups = tuple(dict.fromkeys(spec.group for spec in sections))
        return SettingsSearchResult(
            query="",
            matched_sections=all_keys,
            matched_groups=all_groups,
            total_matches=len(all_keys),
        )
    tokens = [tok for tok in folded_q.split(" ") if tok]
    matched_keys: list[str] = []
    matched_groups: list[str] = []
    for spec in sections:
        haystack = section_corpus.get(spec.key, "")
        if all(tok in haystack for tok in tokens):
            matched_keys.append(spec.key)
            if spec.group not in matched_groups:
                matched_groups.append(spec.group)
    return SettingsSearchResult(
        query=folded_q,
        matched_sections=tuple(matched_keys),
        matched_groups=tuple(matched_groups),
        total_matches=len(matched_keys),
    )


def build_row_search_corpus(
    rows: Sequence[tuple[str, Sequence[str], Sequence[str]]],
    translate: Callable[[str], str],
) -> dict[str, str]:
    """Build a folded searchable text blob per row ``(row_id, locale_keys, fallback_keywords)``."""
    corpus: dict[str, str] = {}
    for row_id, keys, fallback_keywords in rows:
        parts: list[str] = [row_id]
        for key in keys:
            val = translate(key)
            if isinstance(val, str) and val and val != key:
                parts.append(val)
        parts.extend(fallback_keywords)
        corpus[row_id] = fold_search_text(" ".join(parts))
    return corpus


def match_settings_rows(
    query: str,
    row_corpus: Mapping[str, str],
) -> tuple[str, ...]:
    """Return ordered row IDs matching all tokens of ``query`` (empty tuple for blank query)."""
    folded_q = fold_search_text(query)
    if not folded_q:
        return ()
    tokens = [tok for tok in folded_q.split(" ") if tok]
    if not tokens:
        return ()
    return tuple(
        row_id
        for row_id, haystack in row_corpus.items()
        if all(tok in haystack for tok in tokens)
    )


# ---------------------------------------------------------------------------
# Privacy-Safe Settings Backup, Restore & Reset
# ---------------------------------------------------------------------------


def _strip_sensitive_settings(data: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k not in _SENSITIVE_SETTING_KEYS}


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    serialized = (json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _snapshot_existing_file(path: Path, stamp: str) -> Path | None:
    if not path.is_file():
        return None
    bak = path.with_name(f"{path.name}.{stamp}.bak")
    bak.write_bytes(path.read_bytes())
    return bak


@dataclass(frozen=True, slots=True)
class SettingsBackupResult:
    path: Path
    schema_version: int
    keys_exported: int


@dataclass(frozen=True, slots=True)
class SettingsRestoreResult:
    source_path: Path
    overlay_settings: OverlaySettings
    status_settings: OverlaySettings
    backup_snapshots: tuple[Path, ...]


@dataclass(frozen=True, slots=True)
class SettingsResetResult:
    overlay_settings: OverlaySettings
    status_settings: OverlaySettings
    backup_snapshots: tuple[Path, ...]


def export_settings_backup(
    data_dir: Path,
    target_path: Path,
    *,
    app_version: str = APP_VERSION,
) -> SettingsBackupResult:
    """Export overlay, status-bar, and manager preferences to a privacy-safe JSON bundle.

    Strictly excludes UIDs (``tracking_uid_override``), player names, star codes,
    tokens, and SQLite databases.
    """
    base = Path(data_dir).resolve()
    ov_store = OverlaySettingsStore(base / "overlay-settings.json")
    st_store = StatusBarSettingsStore(base / "status-bar-settings.json")
    ov_dict = _strip_sensitive_settings(ov_store.load().to_mapping())
    st_dict = _strip_sensitive_settings(st_store.load().to_mapping())

    prefs_path = base / "manager-preferences.json"
    prefs_dict: dict[str, Any] = {}
    if prefs_path.is_file():
        try:
            raw_prefs = json.loads(prefs_path.read_text(encoding="utf-8"))
            if isinstance(raw_prefs, dict):
                prefs_dict = {
                    k: v
                    for k, v in raw_prefs.items()
                    if isinstance(k, str) and k in {"remember_close_choice"} and isinstance(v, bool)
                }
        except (OSError, ValueError):
            prefs_dict = {}

    bundle: dict[str, Any] = {
        "format": "pep-hud-settings-backup",
        "schema_version": SETTINGS_BACKUP_SCHEMA_VERSION,
        "app_version": str(app_version),
        "exported_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overlay_settings": ov_dict,
        "status_bar_settings": st_dict,
        "manager_preferences": prefs_dict,
    }
    out = Path(target_path).resolve()
    _atomic_write_json(out, bundle)
    return SettingsBackupResult(
        path=out,
        schema_version=SETTINGS_BACKUP_SCHEMA_VERSION,
        keys_exported=len(ov_dict) + len(st_dict) + len(prefs_dict),
    )


def restore_settings_backup(
    data_dir: Path,
    source_path: Path,
    *,
    preserve_tracking_uid: bool = True,
) -> SettingsRestoreResult:
    """Validate and restore a JSON settings backup atomically with ``.bak`` safety snapshots."""
    src = Path(source_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Settings backup file not found: {src.name}")
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("Invalid JSON settings backup file.") from exc
    if not isinstance(raw, dict):
        raise ValueError("Settings backup must be a JSON object.")
    if raw.get("format") != "pep-hud-settings-backup":
        raise ValueError("Unrecognized settings backup format.")
    schema_ver = raw.get("schema_version")
    if schema_ver != SETTINGS_BACKUP_SCHEMA_VERSION:
        raise ValueError(f"Unsupported settings backup schema version: {schema_ver!r}")

    ov_raw = raw.get("overlay_settings")
    st_raw = raw.get("status_bar_settings")
    if not isinstance(ov_raw, dict) or not isinstance(st_raw, dict):
        raise ValueError("Settings backup is missing overlay_settings or status_bar_settings.")

    base = Path(data_dir).resolve()
    ov_path = base / "overlay-settings.json"
    st_path = base / "status-bar-settings.json"
    prefs_path = base / "manager-preferences.json"

    ov_store = OverlaySettingsStore(ov_path)
    st_store = StatusBarSettingsStore(st_path)
    existing_uid = ov_store.load().tracking_uid_override if preserve_tracking_uid else None

    ov_clean = _strip_sensitive_settings(ov_raw)
    st_clean = _strip_sensitive_settings(st_raw)
    if preserve_tracking_uid and existing_uid:
        ov_clean["tracking_uid_override"] = existing_uid
        st_clean["tracking_uid_override"] = existing_uid

    restored_ov = OverlaySettings.from_mapping(ov_clean)
    restored_st = StatusSettings.from_mapping(st_clean)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshots: list[Path] = []
    for p in (ov_path, st_path, prefs_path):
        bak = _snapshot_existing_file(p, stamp)
        if bak is not None:
            snapshots.append(bak)

    ov_store.save(restored_ov)
    st_store.save(restored_st)

    prefs_raw = raw.get("manager_preferences")
    if isinstance(prefs_raw, dict):
        clean_prefs = {
            k: v
            for k, v in prefs_raw.items()
            if isinstance(k, str) and k in {"remember_close_choice"} and isinstance(v, bool)
        }
        _atomic_write_json(prefs_path, clean_prefs)

    return SettingsRestoreResult(
        source_path=src,
        overlay_settings=restored_ov,
        status_settings=restored_st,
        backup_snapshots=tuple(snapshots),
    )


def reset_settings_to_defaults(
    data_dir: Path,
    *,
    preserve_tracking_uid: bool = True,
) -> SettingsResetResult:
    """Reset overlay and status-bar settings to clean defaults while preserving profiles & history."""
    base = Path(data_dir).resolve()
    ov_path = base / "overlay-settings.json"
    st_path = base / "status-bar-settings.json"
    ov_store = OverlaySettingsStore(ov_path)
    st_store = StatusBarSettingsStore(st_path)

    existing_uid = ov_store.load().tracking_uid_override if preserve_tracking_uid else None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    snapshots: list[Path] = []
    for p in (ov_path, st_path):
        bak = _snapshot_existing_file(p, stamp)
        if bak is not None:
            snapshots.append(bak)

    default_ov = OverlaySettings(tracking_uid_override=existing_uid)
    default_st = StatusSettings(
        x=24,
        y=24,
        width=1600,
        height=72,
        position_mode="safe",
        tracking_uid_override=existing_uid,
    )
    ov_store.save(default_ov)
    st_store.save(default_st)
    return SettingsResetResult(
        overlay_settings=default_ov,
        status_settings=default_st,
        backup_snapshots=tuple(snapshots),
    )


# ---------------------------------------------------------------------------
# Read-Only, Zero-PII Settings Diagnostic Snapshot
# ---------------------------------------------------------------------------


def _probe_sqlite_health_ro(db_path: Path, count_tables: Sequence[str] = ()) -> dict[str, Any]:
    if not db_path.is_file():
        return {"status": "missing", "counts": {}}
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        ic_row = con.execute("PRAGMA quick_check").fetchone()
        ok = bool(ic_row and str(ic_row[0]).casefold() == "ok")
        counts: dict[str, int] = {}
        for tbl in count_tables:
            try:
                row = con.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()
                if row is not None:
                    counts[tbl] = int(row[0])
            except sqlite3.Error:
                pass
        return {"status": "ok" if ok else "degraded", "counts": counts}
    except sqlite3.Error:
        return {"status": "error", "counts": {}}
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


RUNTIME_HEALTH_FILENAME = "runtime-health.json"

_RUNTIME_HEALTH_ALLOWED_KEYS = frozenset({
    "game_attached",
    "game_mode",
    "game_client_size",
    "game_elevated",
    "capture_backend",
    "capture_total_frames",
    "capture_black_frames",
    "last_fault_code",
    "ocr_status",
    "uid_detected",
    "detected_game_language",
    "updated_at_utc",
})


def _windows_os_version_info() -> tuple[str, int | None]:
    """Return exact OS display label (distinguishing Win10 vs Win11) and numeric build."""
    if sys.platform != "win32":
        return f"{platform.system()} {platform.release()} ({platform.machine()})", None
    build: int | None = None
    try:
        build = int(sys.getwindowsversion().build)
    except Exception:
        build = None
    if build is not None:
        win_name = "Windows 11" if build >= 22000 else "Windows 10"
        return f"{win_name} Build {build} ({platform.machine()})", build
    return f"{platform.system()} {platform.release()} ({platform.machine()})", None


def _probe_display_and_elevation() -> tuple[float | None, int | None, bool | None]:
    """Read-only probe of system DPI scale, monitor count, and current process elevation."""
    if sys.platform != "win32":
        return None, None, None
    dpi_scale: float | None = None
    monitor_count: int | None = None
    elevated: bool | None = None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_dpi = getattr(user32, "GetDpiForSystem", None)
        if get_dpi is not None:
            get_dpi.argtypes = ()
            get_dpi.restype = wintypes.UINT
            dpi = int(get_dpi() or 96)
            if dpi > 0:
                dpi_scale = round(dpi / 96.0, 2)
        user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
        user32.GetSystemMetrics.restype = ctypes.c_int
        mc = int(user32.GetSystemMetrics(80))  # SM_CMONITORS
        if mc > 0:
            monitor_count = mc
    except Exception:
        pass
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        is_admin = getattr(shell32, "IsUserAnAdmin", None)
        if is_admin is not None:
            is_admin.argtypes = ()
            is_admin.restype = wintypes.BOOL
            elevated = bool(is_admin())
    except Exception:
        pass
    return dpi_scale, monitor_count, elevated


def write_runtime_health_snapshot(data_dir: Path, snapshot: Mapping[str, Any]) -> Path | None:
    """Atomically write strictly non-PII overlay runtime health metadata to ``logs/runtime-health.json``."""
    try:
        logs_dir = Path(data_dir).resolve() / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        clean: dict[str, Any] = {}
        for k in _RUNTIME_HEALTH_ALLOWED_KEYS:
            if k not in snapshot:
                continue
            v = snapshot[k]
            if k in ("game_attached", "uid_detected"):
                clean[k] = bool(v)
            elif k == "game_elevated":
                clean[k] = None if v is None else bool(v)
            elif k in ("capture_total_frames", "capture_black_frames"):
                clean[k] = max(0, int(v or 0))
            elif v is None:
                clean[k] = None
            else:
                clean[k] = redact_log_text(str(v))[:64]
        clean["updated_at_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        target = logs_dir / RUNTIME_HEALTH_FILENAME
        tmp = logs_dir / f".{RUNTIME_HEALTH_FILENAME}.tmp"
        tmp.write_text(json.dumps(clean, ensure_ascii=True, indent=2), encoding="utf-8")
        os.replace(tmp, target)
        return target
    except Exception:
        return None


def read_runtime_health_snapshot(data_dir: Path | None) -> dict[str, Any]:
    """Read-only load of ``logs/runtime-health.json`` (returns empty dict on missing/corrupt)."""
    if data_dir is None:
        return {}
    path = Path(data_dir).resolve() / "logs" / RUNTIME_HEALTH_FILENAME
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        if not isinstance(raw, dict):
            return {}
        return {k: raw[k] for k in _RUNTIME_HEALTH_ALLOWED_KEYS if k in raw}
    except Exception:
        return {}


@dataclass(frozen=True, slots=True)
class SettingsDiagnosticsSnapshot:
    app_version: str
    edition: str
    os_label: str
    python_version: str
    frozen: bool
    app_language: str
    game_language: str
    detected_game_language: str | None
    detected_game_language_source: str | None
    theme: str
    game_running: bool
    overlay_running: bool
    oauth_client_configured: bool
    profiles_db_status: str
    profiles_count: int
    history_db_status: str
    history_sessions_count: int
    history_events_count: int
    catalog_db_status: str
    error_log_lines: int
    generated_at_utc: str
    pending_render_outbox_count: int = 0
    pending_uncertain_count: int = 0
    os_build: int | None = None
    dpi_scale: float | None = None
    monitor_count: int | None = None
    app_elevated: bool | None = None
    game_mode: str = "unknown"
    game_client_size: str | None = None
    game_elevated: bool | None = None
    capture_backend: str = "none"
    capture_total_frames: int = 0
    capture_black_frames: int = 0
    last_fault_code: str | None = None
    ocr_status: str = "unknown"
    uid_detected: bool = False


def _own_process_rss_bytes() -> int | None:
    """Read current PEP HUD process Working Set RSS (never reads game memory)."""
    if sys.platform != "win32":
        return None
    try:
        class _PMC(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD)
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        pmc = _PMC(cb=ctypes.sizeof(_PMC))
        if psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
            return int(pmc.WorkingSetSize)
    except Exception:
        return None
    return None


def _probe_history_queue_counts_ro(db_path: Path) -> tuple[int, int]:
    """Read-only probe for pending outbox and pending uncertain queue counts."""
    if not db_path.is_file():
        return 0, 0
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(uri, uri=True, timeout=2.0)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        outbox_pending = 0
        uncertain_pending = 0
        if "overlay_render_outbox" in tables:
            row = con.execute("SELECT COUNT(*) FROM overlay_render_outbox WHERE rendered_at IS NULL").fetchone()
            outbox_pending = int(row[0]) if row else 0
        if "uncertain_events" in tables:
            row = con.execute("SELECT COUNT(*) FROM uncertain_events WHERE status='pending'").fetchone()
            uncertain_pending = int(row[0]) if row else 0
        return outbox_pending, uncertain_pending
    except sqlite3.Error:
        return 0, 0
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


def collect_settings_diagnostics(
    *,
    data_dir: Path,
    app_version: str = APP_VERSION,
    edition: str = "latin",
    app_language: str = "vi",
    game_language: str = "auto",
    detected_game_language: str | None = None,
    detected_game_language_source: str | None = None,
    theme: str = "system",
    game_running: bool = False,
    overlay_running: bool = False,
    catalog_path: Path | None = None,
) -> SettingsDiagnosticsSnapshot:
    """Collect a strictly read-only, zero-PII diagnostic snapshot for Settings UI."""
    base = Path(data_dir).resolve()
    prof_health = _probe_sqlite_health_ro(base / "profiles.sqlite3", ("profiles",))
    hist_path = base / "overlay-history.sqlite3"
    hist_health = _probe_sqlite_health_ro(
        hist_path, ("process_sessions", "accepted_events"),
    )
    outbox_pending, uncertain_pending = _probe_history_queue_counts_ro(hist_path)
    cat_file = Path(catalog_path) if catalog_path is not None else Path(BUNDLED_CATALOG)
    cat_health = _probe_sqlite_health_ro(cat_file)

    err_count = 0
    if base.is_dir():
        try:
            _text, err_count = collect_error_log_entries(base, max_lines=200)
        except Exception:
            err_count = 0

    oauth_ready = bool(resolve_github_oauth_client_id())
    os_label, os_build = _windows_os_version_info()
    dpi_scale, monitor_count, app_elevated = _probe_display_and_elevation()
    rt = read_runtime_health_snapshot(base)
    det_lang = str(detected_game_language) if detected_game_language else (
        str(rt["detected_game_language"]) if rt.get("detected_game_language") else None
    )
    return SettingsDiagnosticsSnapshot(
        app_version=str(app_version),
        edition=str(edition),
        os_label=os_label,
        python_version=platform.python_version(),
        frozen=bool(getattr(sys, "frozen", False)),
        app_language=str(app_language),
        game_language=str(game_language),
        detected_game_language=det_lang,
        detected_game_language_source=str(detected_game_language_source) if detected_game_language_source else None,
        theme=str(theme),
        game_running=bool(game_running or rt.get("game_attached", False)),
        overlay_running=bool(overlay_running),
        oauth_client_configured=oauth_ready,
        profiles_db_status=str(prof_health["status"]),
        profiles_count=int(prof_health["counts"].get("profiles", 0)),
        history_db_status=str(hist_health["status"]),
        history_sessions_count=int(hist_health["counts"].get("process_sessions", 0)),
        history_events_count=int(hist_health["counts"].get("accepted_events", 0)),
        catalog_db_status=str(cat_health["status"]),
        error_log_lines=int(err_count),
        generated_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        pending_render_outbox_count=outbox_pending,
        pending_uncertain_count=uncertain_pending,
        os_build=os_build,
        dpi_scale=dpi_scale,
        monitor_count=monitor_count,
        app_elevated=app_elevated,
        game_mode=str(rt.get("game_mode") or "unknown"),
        game_client_size=str(rt["game_client_size"]) if rt.get("game_client_size") else None,
        game_elevated=rt.get("game_elevated") if isinstance(rt.get("game_elevated"), bool) else None,
        capture_backend=str(rt.get("capture_backend") or "none"),
        capture_total_frames=int(rt.get("capture_total_frames") or 0),
        capture_black_frames=int(rt.get("capture_black_frames") or 0),
        last_fault_code=str(rt["last_fault_code"]) if rt.get("last_fault_code") else None,
        ocr_status=str(rt.get("ocr_status") or "unknown"),
        uid_detected=bool(rt.get("uid_detected", False)),
    )


def format_diagnostics_text(snap: SettingsDiagnosticsSnapshot) -> str:
    """Format a strictly non-PII Auto Health & Environment Snapshot Header for logs/export."""
    det = snap.detected_game_language or "none"
    if snap.detected_game_language and snap.detected_game_language_source:
        det = f"{snap.detected_game_language} ({snap.detected_game_language_source})"
    frozen_lbl = "exe" if snap.frozen else "py"
    dpi_lbl = f"{snap.dpi_scale:.2f}x" if snap.dpi_scale is not None else "unknown"
    mon_lbl = str(snap.monitor_count) if snap.monitor_count is not None else "unknown"
    elev_lbl = str(snap.app_elevated) if snap.app_elevated is not None else "unknown"
    gelev_lbl = str(snap.game_elevated) if snap.game_elevated is not None else "unknown"
    lines = [
        "=== PEP HUD Health & Environment Snapshot (Redacted) ===",
        f"App: v{snap.app_version} | edition={snap.edition} | runtime={frozen_lbl} | python={snap.python_version} | theme={snap.theme}",
        f"OS: {snap.os_label} | dpi={dpi_lbl} | monitors={mon_lbl} | app_elevated={elev_lbl}",
        f"Game: attached={snap.game_running} | overlay={snap.overlay_running} | mode={snap.game_mode} | client_size={snap.game_client_size or 'none'} | game_elevated={gelev_lbl}",
        f"Capture: backend={snap.capture_backend} | frames={snap.capture_total_frames} | black_frames={snap.capture_black_frames} | last_fault={snap.last_fault_code or 'none'}",
        f"OCR & Lang: ocr={snap.ocr_status} | app_lang={snap.app_language} | game_lang={snap.game_language} | detected={det} | uid_detected={bool(snap.uid_detected)}",
        (
            f"DB: catalog={snap.catalog_db_status} | "
            f"profiles={snap.profiles_db_status} ({snap.profiles_count}) | "
            f"history={snap.history_db_status} ({snap.history_sessions_count}s / {snap.history_events_count}ev)"
        ),
        (
            f"Queues: pending_render_outbox={snap.pending_render_outbox_count} | "
            f"pending_uncertain={snap.pending_uncertain_count} | "
            f"error_log_lines={snap.error_log_lines} | oauth={snap.oauth_client_configured}"
        ),
        f"Generated UTC: {snap.generated_at_utc}",
    ]
    return redact_log_text("\n".join(lines))


@dataclass(frozen=True, slots=True)
class LocalDiagnosticExportResult:
    """Outcome of a strictly local-first, opt-in, redacted diagnostic ZIP export."""

    zip_path: Path
    snapshot: SettingsDiagnosticsSnapshot
    redacted_log_lines: int
    uncertain_samples_included: int
    redaction_counts: Mapping[str, int]
    network_sent: bool = False


def export_local_diagnostic_bundle(
    *,
    data_dir: Path,
    target_path: Path,
    opt_in: bool = False,
    app_root: Path | None = None,
    app_version: str = APP_VERSION,
    edition: str = "latin",
    app_language: str = "vi",
    game_language: str = "auto",
    detected_game_language: str | None = None,
    detected_game_language_source: str | None = None,
    theme: str = "system",
    game_running: bool = False,
    overlay_running: bool = False,
    catalog_path: Path | None = None,
    extra_sensitive_terms: Sequence[str] = (),
    max_log_lines: int = 200,
    max_uncertain_samples: int = 25,
) -> LocalDiagnosticExportResult:
    """Export a strictly local-first, opt-in, redacted diagnostic ZIP archive.

    Guarantees:
    - Fails closed with ``PermissionError`` unless ``opt_in=True``.
    - Strictly local-first: zero network calls, zero auto-upload, zero browser launch.
    - Read-only inspection of ``profiles.sqlite3`` and ``overlay-history.sqlite3`` (never mutates DBs).
    - Redacts UIDs, player names, star codes, local/UNC/home paths, tokens, and raw frame payloads.
    - Never bundles raw frames, screenshots, or SQLite database files.
    """
    if opt_in is not True:
        raise PermissionError("Explicit user opt-in is required before exporting local diagnostic bundle.")

    base = Path(data_dir).resolve()
    snap = collect_settings_diagnostics(
        data_dir=base,
        app_version=app_version,
        edition=edition,
        app_language=app_language,
        game_language=game_language,
        detected_game_language=detected_game_language,
        detected_game_language_source=detected_game_language_source,
        theme=theme,
        game_running=game_running,
        overlay_running=overlay_running,
        catalog_path=catalog_path,
    )
    sensitive = tuple(dict.fromkeys((*collect_sensitive_terms(base), *extra_sensitive_terms)))

    raw_logs = ""
    log_count = 0
    if base.is_dir():
        raw_logs, log_count = collect_error_log_entries(base, max_lines=max_log_lines)
    redacted_logs, log_counts = redact_issue_text(
        raw_logs, sensitive_terms=sensitive, app_root=app_root, data_dir=base,
    )

    uncertain_by_reason: dict[str, int] = {}
    uncertain_samples: list[dict[str, Any]] = []
    sample_redaction_totals = dict(log_counts)
    hist_db = base / "overlay-history.sqlite3"
    if hist_db.is_file():
        try:
            with OverlayHistory(hist_db, read_only=True) as ro_hist:
                pending_entries = ro_hist.pending_uncertain_events(limit=max(0, int(max_uncertain_samples)))
                for entry in pending_entries:
                    uncertain_by_reason[entry.reason] = uncertain_by_reason.get(entry.reason, 0) + 1
                    safe_ocr, c_ocr = redact_issue_text(
                        entry.ocr_text or "",
                        sensitive_terms=sensitive,
                        app_root=app_root,
                        data_dir=base,
                    )
                    for k, v in c_ocr.items():
                        sample_redaction_totals[k] = sample_redaction_totals.get(k, 0) + v
                    uncertain_samples.append({
                        "queue_id": entry.queue_id,
                        "reason": entry.reason,
                        "ownership": entry.ownership,
                        "anchor_name": entry.anchor_name,
                        "ocr_text_redacted": safe_ocr or None,
                        "ocr_confidence": entry.ocr_confidence,
                        "candidate_ids": list(entry.candidate_ids),
                        "occurred_at": entry.occurred_at,
                    })
        except (OSError, sqlite3.Error, ValueError):
            pass

    rss_bytes = _own_process_rss_bytes()
    rss_mib = round(rss_bytes / (1024.0 * 1024.0), 2) if rss_bytes is not None else None
    summary_payload: dict[str, Any] = {
        "format": "pep-hud-local-diagnostics",
        "local_only": True,
        "network_sent": False,
        "app_version": snap.app_version,
        "edition": snap.edition,
        "os": snap.os_label,
        "python": snap.python_version,
        "frozen": snap.frozen,
        "app_language": snap.app_language,
        "game_language": snap.game_language,
        "detected_game_language": snap.detected_game_language,
        "detected_game_language_source": snap.detected_game_language_source,
        "theme": snap.theme,
        "game_running": snap.game_running,
        "overlay_running": snap.overlay_running,
        "oauth_client_configured": snap.oauth_client_configured,
        "databases": {
            "catalog": snap.catalog_db_status,
            "profiles": {"status": snap.profiles_db_status, "count": snap.profiles_count},
            "history": {
                "status": snap.history_db_status,
                "sessions": snap.history_sessions_count,
                "accepted_events": snap.history_events_count,
            },
        },
        "queues": {
            "pending_render_outbox": snap.pending_render_outbox_count,
            "pending_uncertain": snap.pending_uncertain_count,
        },
        "own_process_rss_mib": rss_mib,
        "error_log_lines": snap.error_log_lines,
        "generated_at_utc": snap.generated_at_utc,
        "privacy_guarantees": {
            "redacted_fields": ["uids", "player_names", "star_codes", "local_paths", "tokens", "raw_frames"],
            "excluded_artifacts": ["raw_frames", "screenshots", "sqlite_databases", "oauth_tokens"],
        },
    }
    uncertain_payload = {
        "pending_total": snap.pending_uncertain_count,
        "by_reason_in_sample": uncertain_by_reason,
        "samples": uncertain_samples,
    }

    def _redact_json_tree(node: Any) -> Any:
        if isinstance(node, str):
            clean, c_map = redact_issue_text(
                node, sensitive_terms=sensitive, app_root=app_root, data_dir=base,
            )
            for k, v in c_map.items():
                sample_redaction_totals[k] = sample_redaction_totals.get(k, 0) + v
            return clean
        if isinstance(node, dict):
            return {str(k): _redact_json_tree(v) for k, v in node.items()}
        if isinstance(node, list):
            return [_redact_json_tree(item) for item in node]
        return node

    summary_json = json.dumps(_redact_json_tree(summary_payload), ensure_ascii=False, indent=2)
    uncertain_json = json.dumps(_redact_json_tree(uncertain_payload), ensure_ascii=False, indent=2)

    out = Path(target_path).resolve()
    if out.is_dir() or out.suffix.casefold() != ".zip":
        out.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        out = out / f"pep-hud-diagnostics-v{snap.app_version}-{stamp}.zip"
    else:
        out.parent.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("diagnostic-summary.json", (summary_json + "\n").encode("utf-8"))
            zf.writestr(
                "redacted-error-logs.txt",
                ((redacted_logs or "No warning/error entries recorded.") + "\n").encode("utf-8"),
            )
            zf.writestr("uncertain-queue-summary.json", (uncertain_json + "\n").encode("utf-8"))
        os.replace(tmp_path, out)
    except Exception:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return LocalDiagnosticExportResult(
        zip_path=out,
        snapshot=snap,
        redacted_log_lines=log_count,
        uncertain_samples_included=len(uncertain_samples),
        redaction_counts=sample_redaction_totals,
        network_sent=False,
    )


__all__ = [
    "LocalDiagnosticExportResult",
    "SETTINGS_BACKUP_SCHEMA_VERSION",
    "SETTINGS_GROUPS",
    "SETTINGS_SECTIONS",
    "SETTINGS_SECTION_BY_KEY",
    "SettingsBackupResult",
    "SettingsDiagnosticsSnapshot",
    "SettingsGroupSpec",
    "SettingsResetResult",
    "SettingsRestoreResult",
    "SettingsSearchResult",
    "SettingsSectionSpec",
    "build_row_search_corpus",
    "build_section_search_corpus",
    "collect_settings_diagnostics",
    "export_local_diagnostic_bundle",
    "export_settings_backup",
    "filter_settings_sections",
    "fold_search_text",
    "format_diagnostics_text",
    "match_settings_rows",
    "reset_settings_to_defaults",
    "restore_settings_backup",
]
