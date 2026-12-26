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
import json
import os
from pathlib import Path
import platform
import sqlite3
import sys
from typing import Any, Callable, Mapping, Sequence
import unicodedata

from .database import BUNDLED_CATALOG
from .error_log import collect_error_log_entries, redact_log_text
from .i18n import APP_VERSION
from .issue_reporter import GITHUB_OAUTH_CLIENT_ID_ENV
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
        icon="entity:icon:fish:41001",
        title_key="settings.nav_general",
        subtitle_key="settings.subtitle_general",
        search_keys=(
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
            "settings.opacity",
            "settings.opacity_hint",
            "settings.exclude_from_capture",
            "settings.exclude_from_capture_hint",
            "settings.streamer_mode",
            "settings.streamer_mode_hint",
            "settings.status_auto_hide",
            "settings.status_auto_hide_hint",
        ),
        fallback_keywords=("language", "theme", "dark", "light", "opacity", "obs", "streamer", "privacy", "idle", "auto-hide"),
    ),
    SettingsSectionSpec(
        key="row3",
        group="overlay",
        icon="entity:icon:wood:30104",
        title_key="settings.nav_row3",
        subtitle_key="settings.subtitle_row3",
        search_keys=(
            "settings.show_row3",
            "settings.row3_hint",
            "settings.row3_auto_hide",
            "settings.row3_auto_hide_hint",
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
        fallback_keywords=("row 3", "gather", "wood", "ore", "coral", "shell", "mushroom", "crop", "auto-hide"),
    ),
    SettingsSectionSpec(
        key="farm_goal",
        group="overlay",
        icon="entity:icon:crops:120007",
        title_key="settings.nav_farm_goal",
        subtitle_key="settings.subtitle_farm_goal",
        search_keys=(
            "settings.show_farm_rate",
            "settings.show_farm_rate_hint",
            "settings.show_farm_goal_button",
            "settings.show_farm_goal_button_hint",
            "settings.farm_timer_side",
            "settings.session_goal_enabled",
            "settings.session_goal_hint",
            "settings.session_goal_target",
            "fauna.fish",
            "fauna.shellfish",
            "fauna.insect",
        ),
        fallback_keywords=("speed", "timer", "rate", "goal", "target", "fish", "insect", "shellfish", "dock"),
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
        ),
        fallback_keywords=("folder", "portable", "tray", "startup", "windows", "backup", "export", "restore", "import", "reset", "default"),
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
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(dict(payload), ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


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
    hist_health = _probe_sqlite_health_ro(
        base / "overlay-history.sqlite3", ("process_sessions", "accepted_events"),
    )
    cat_file = Path(catalog_path) if catalog_path is not None else Path(BUNDLED_CATALOG)
    cat_health = _probe_sqlite_health_ro(cat_file)

    err_count = 0
    if base.is_dir():
        try:
            _text, err_count = collect_error_log_entries(base, max_lines=200)
        except Exception:
            err_count = 0

    oauth_ready = bool(os.environ.get(GITHUB_OAUTH_CLIENT_ID_ENV, "").strip())
    return SettingsDiagnosticsSnapshot(
        app_version=str(app_version),
        edition=str(edition),
        os_label=f"{platform.system()} {platform.release()} ({platform.machine()})",
        python_version=platform.python_version(),
        frozen=bool(getattr(sys, "frozen", False)),
        app_language=str(app_language),
        game_language=str(game_language),
        detected_game_language=str(detected_game_language) if detected_game_language else None,
        detected_game_language_source=str(detected_game_language_source) if detected_game_language_source else None,
        theme=str(theme),
        game_running=bool(game_running),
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
    )


def format_diagnostics_text(snap: SettingsDiagnosticsSnapshot) -> str:
    """Format a strictly non-PII plain-text diagnostic summary suitable for clipboard copy."""
    det = snap.detected_game_language or "none"
    if snap.detected_game_language and snap.detected_game_language_source:
        det = f"{snap.detected_game_language} ({snap.detected_game_language_source})"
    lines = [
        f"PEP HUD v{snap.app_version} ({snap.edition}) | frozen={snap.frozen}",
        f"OS: {snap.os_label} | Python: {snap.python_version}",
        f"Languages: app={snap.app_language}, game={snap.game_language}, detected={det} | theme={snap.theme}",
        f"Runtime: game_running={snap.game_running}, overlay_running={snap.overlay_running}",
        (
            f"Databases: catalog={snap.catalog_db_status}, "
            f"profiles={snap.profiles_db_status} ({snap.profiles_count}), "
            f"history={snap.history_db_status} ({snap.history_sessions_count} sessions / {snap.history_events_count} events)"
        ),
        f"Issue Reporter OAuth client configured: {snap.oauth_client_configured} | Recent error log lines: {snap.error_log_lines}",
        f"Generated UTC: {snap.generated_at_utc}",
    ]
    return redact_log_text("\n".join(lines))


__all__ = [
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
    "export_settings_backup",
    "filter_settings_sections",
    "fold_search_text",
    "format_diagnostics_text",
    "match_settings_rows",
    "reset_settings_to_defaults",
    "restore_settings_backup",
]
