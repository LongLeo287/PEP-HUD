# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure-Native Tk/PIL/Win32 Management Window for PEP HUD v1.0.0.

Single lightweight entry point for ``PEP-HUD.exe`` (ZERO WebView2, ZERO
Electron, 0% GPU bloat):
- Warm cozy Petit Planet colors & bundled game PNG icons blended with
  HoYoPlay's modern rounded-card layout, pill toggle switches, gold-ring
  radios, capsule CTAs, left sub-navigation, and custom floating tray menu.
- Live Dark & Light mode switching with zero white-box hover glare.
- Win32 single-instance mutex + wake event: launching a second instance brings
  the existing Management Window (even when hidden to System Tray) to the
  foreground instead of spawning a duplicate process.
- 3 focused tabs: ``Profiles`` (active account pill, UIDs, 06:00 server reset
  region, Star Code, rescan, delete), ``History`` (session list + compact KPI
  pill strip + interactive search/group/tier filter & sortable 100%-localized
  item table, zero CSV), ``Settings`` (HoYoPlay left sub-nav: General & Theme,
  Row 3 10-icon pills, Data & System, SemVer GitHub Releases 1-click updater).
- Native Win32 ``Shell_NotifyIconW`` System Tray with custom rounded popup.
"""

from __future__ import annotations

import argparse
import atexit
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
from datetime import datetime
import gc
from hashlib import sha256
import inspect
import json
import logging
import math
import os
from pathlib import Path
import queue
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence
import webbrowser

from .activity import (
    DEFAULT_SERVER_REGION,
    GATHER_CATEGORIES,
    SERVER_REGION_SPECS,
    SUPPORTED_SERVER_REGIONS,
    activity_tier_token,
    local_reset_hhmm_for_region,
    server_reset_day_key,
    valid_coin_value,
)
from .app_paths import (
    HISTORY_DB_NAME,
    OVERLAY_SETTINGS_NAME,
    PROFILES_DB_NAME,
    STATUS_BAR_SETTINGS_NAME,
    USER_STATE_DB_NAME,
    _copy_file_atomic,
    _copy_sqlite_safe,
    bootstrap_config_path,
    is_directory_writable,
    resolve_app_root,
    resolve_data_dir,
    write_data_dir_override,
)
from .assets import (
    resolve_asset_root,
    resolve_branding_icon,
    resolve_branding_logo,
    resolve_donate_qr,
    resolve_entity_icon,
)
from .hud_render import (
    _draw_cozy_sprite,
    _load_cached_pil_icon,
    pil_available,
    register_private_font,
    render_language_flag_icon,
    resolve_status_category_icon,
)
from .database import BUNDLED_CATALOG, LocalDatabase
from .i18n import (
    APP_VERSION,
    DEFAULT_EDITION,
    DEFAULT_GAME_LANGUAGE,
    DEFAULT_LANGUAGE,
    GAME_LANGUAGE_AUTO,
    LocaleInfo,
    get_active_edition,
    get_locale_info,
    list_selectable_locales,
    normalize_edition,
    normalize_game_language,
    normalize_language,
    resolve_localized_entity_name,
    t,
)
from .lang_packs import (
    BUILTIN_LANGUAGES,
    DOWNLOADABLE_LANGUAGES,
    DownloadProgress,
    LanguagePackActiveError,
    LanguagePackCancelledError,
    LanguagePackChecksumError,
    LanguagePackError,
    LanguagePackStatus,
    clear_pending_migration_language,
    delete_language_pack,
    fetch_remote_manifest,
    format_download_progress_meta,
    format_pack_size,
    get_language_pack_status,
    install_language_pack,
    is_language_installed,
    list_all_language_statuses,
    load_manifest as load_lang_packs_manifest,
    migrate_from_v103,
    total_installed_disk_bytes,
)
from .backup_manager import (
    BackupError,
    BackupResult,
    RestoreResult,
    create_auto_backup,
    export_full_backup,
    list_auto_backups,
    restore_full_backup,
)
from .hotkeys import (
    DEFAULT_HOTKEYS_ENABLED,
    DEFAULT_HOTKEY_BINDINGS,
    GlobalHotkeyManager,
    HOTKEY_ACTIONS,
    HOTKEY_ACTION_RESCAN_UID_LANG,
    HOTKEY_ACTION_TOGGLE_OVERLAY,
    HOTKEY_ACTION_TOGGLE_STREAMER,
    HotkeyRegistrationReport,
    default_hotkey_bindings,
    detect_duplicate_bindings,
    format_tk_keypress_to_combo,
    normalize_hotkey_bindings,
    parse_hotkey_combo,
)
from .hud_presets import (
    HUD_PRESETS,
    HUD_PRESET_CUSTOM,
    HUD_PRESET_KEYS,
    apply_hud_preset,
    detect_active_hud_preset,
)
from .sound import (
    DEFAULT_ORDER_SOUND_ENABLED,
    DEFAULT_ORDER_SOUND_TONE,
    DEFAULT_ORDER_SOUND_VOLUME,
    ORDER_SOUND_TONES,
    ORDER_SOUND_VOLUMES,
    normalize_order_sound_tone,
    normalize_order_sound_volume,
    play_order_complete_chime,
)
from .launcher_profiles import (
    LauncherProfile,
    ProfileReadOnlyError,
    ProfileStore,
    ProfileValidationError,
    validate_star_code,
    validate_uid,
)
from .cleanup import (
    CleanupPreview,
    CleanupResult,
    CleanupSettings,
    RETENTION_CHOICES,
    apply_retention_cleanup,
    clean_cache,
    clean_temp_files,
    format_bytes_compact,
    load_cleanup_settings,
    normalize_retention_days,
    preview_cleanup_targets,
    save_cleanup_settings,
)
from .onboarding import (
    OnboardingState,
    OnboardingWizardDialog,
    ShortcutResult,
    load_onboarding_state,
    reset_onboarding_state,
    should_show_onboarding,
)
from .error_log import (
    clear_error_logs,
    close_manager_error_logging,
    collect_error_log_entries,
    configure_manager_error_logging,
    disable_crash_faulthandler,
    install_global_exception_hooks,
    log_unhandled_exception,
    redact_log_text,
)
from .crash_guard import (
    CrashReportRecord,
    OVERLAY_FLASH_EXIT_WINDOW_SECONDS,
    clear_pending_crash_report,
    consume_pending_crash_report,
    install_crash_hooks,
    mark_clean_exit,
    mark_process_started,
    record_exception_crash,
    record_overlay_exit_crash,
)
from .issue_reporter import (
    AuthRequiredError,
    DEFAULT_ISSUE_CATEGORY,
    DeviceAuthChallenge,
    DiagnosticPreview,
    DuplicateSubmissionError,
    FEEDBACK_TYPES,
    GitHubApiError,
    GitHubIssueReporter,
    ISSUE_CATEGORIES,
    IssueRelayError,
    IssueSubmitResult,
    build_feedback_fallback_url,
    build_feedback_preview,
    build_redacted_diagnostic_preview,
    normalize_issue_category,
)
from .settings_ia import (
    LocalDiagnosticExportResult,
    SETTINGS_GROUPS,
    SETTINGS_SECTIONS,
    SETTINGS_SECTION_BY_KEY,
    SettingsBackupResult,
    SettingsDiagnosticsSnapshot,
    SettingsResetResult,
    SettingsRestoreResult,
    SettingsSearchResult,
    build_row_search_corpus,
    build_section_search_corpus,
    collect_settings_diagnostics,
    export_local_diagnostic_bundle,
    export_settings_backup,
    filter_settings_sections,
    format_diagnostics_text,
    match_settings_rows,
    reset_settings_to_defaults,
    restore_settings_backup,
)
from .overlay_control import (
    OverlayChildJob,
    find_running_game_pid,
    is_game_running,
    is_overlay_running,
    request_overlay_stop,
    request_overlay_uid_rescan,
    request_overlay_visibility_toggle,
)
from .overlay_history import OverlayHistory, os_local_time
from .orders import (
    FAUNA_CATEGORY_KEYS,
    ORDERS_FILE_NAME,
    Order,
    OrderError,
    OrderManager,
    OrderStatus,
    format_order_display,
)
from .orders_overlay_render import format_elapsed_hms
from .orders_ui import (
    FAUNA_CATEGORY_ICON_KEYS,
    QUICK_ORDER_PRESETS,
    OrderFormDialog,
    build_orders_history_rows,
    build_orders_tab_state_signatures,
    format_order_items_detail,
    localize_order_category,
    localize_order_status,
    order_progress_milestones,
    order_progress_stage_color,
)
from .overlay_settings import (
    ACTIVITY_AUTO_HIDE_OPTIONS,
    DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS,
    DEFAULT_FARM_GOAL_TARGET,
    DEFAULT_FARM_TIMER_SIDE,
    DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS,
    DEFAULT_HUD_TRANSITION_MS,
    DEFAULT_MASTER_AUTO_HIDE_SECONDS,
    DEFAULT_ORDERS_AUTO_HIDE_SECONDS,
    DEFAULT_ROW2_AUTO_HIDE_SECONDS,
    DEFAULT_ROW3_AUTO_HIDE_SECONDS,
    DEFAULT_STATUS_AUTO_HIDE_SECONDS,
    FARM_GOAL_CATEGORIES,
    FARM_TIMER_SIDES,
    HUD_TRANSITION_MS_OPTIONS,
    MASTER_AUTO_HIDE_OPTIONS,
    ORDERS_AUTO_HIDE_OPTIONS,
    OverlaySettings,
    OverlaySettingsStore,
    ROW2_AUTO_HIDE_OPTIONS,
    ROW3_AUTO_HIDE_DURATION_OPTIONS,
    ROW3_AUTO_HIDE_OPTIONS,
    STATUS_AUTO_HIDE_OPTIONS,
    STATUS_GATHER_CATEGORY_KEYS,
    StatusBarSettingsStore,
    reset_orders_overlay_position,
    settings_file_signature,
    normalize_activity_auto_hide_seconds,
    normalize_farm_goals,
    normalize_farm_timer_side,
    normalize_gather_row_auto_hide_seconds,
    normalize_hud_transition_ms,
    normalize_master_auto_hide_seconds,
    normalize_orders_auto_hide_seconds,
    normalize_row2_auto_hide_seconds,
    normalize_row3_auto_hide_seconds,
    normalize_session_goal_target,
    normalize_status_auto_hide_seconds,
)
from .tray import (
    CMD_CHECK_UPDATES,
    CMD_EXIT_APP,
    CMD_OPEN_DATA_FOLDER,
    CMD_OPEN_MANAGER,
    CMD_RESCAN_UID,
    CMD_TOGGLE_OVERLAY,
    CMD_TOGGLE_THEME,
    TrayFloatingMenu,
    Win32SystemTray,
)
from .ui_theme import (
    ManagerPalette,
    normalize_theme,
    resolve_live_status,
    resolve_manager_palette,
)
from .updater import (
    StagedUpdate,
    UpdateCancelledError,
    UpdateCheckResult,
    UpdateProgress,
    check_for_update,
    cleanup_stale_update_artifacts,
    download_and_verify_update,
    launch_update_helper,
    sha256_file,
    stage_portable_update,
)


_LOG = logging.getLogger(__name__)
_RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_REG_VALUE = "PEPHUD"
_ERROR_ALREADY_EXISTS = 183
_EVENT_MODIFY_STATE = 0x0002
_SYNCHRONIZE = 0x00100000
_GWL_STYLE = -16
_GWLP_WNDPROC = -4
_WM_SETREDRAW = 0x000B
_WM_QUERYENDSESSION = 0x0011
_WM_ERASEBKGND = 0x0014
_WM_ENDSESSION = 0x0016
_WM_NCDESTROY = 0x0082
_WM_NCCALCSIZE = 0x0083
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000
_WS_SYSMENU = 0x00080000
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020
_RDW_INVALIDATE = 0x0001
_RDW_ERASE = 0x0004
_RDW_NOERASE = 0x0020
_RDW_ALLCHILDREN = 0x0080
_RDW_UPDATENOW = 0x0100
_RDW_FRAME = 0x0400
_DWMWA_USE_IMMERSIVE_DARK_MODE = 20
_DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19
_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWA_BORDER_COLOR = 34
_DWMWA_CAPTION_COLOR = 35
_DWMWA_TEXT_COLOR = 36
_DWMWCP_ROUND = 2
_SPI_GETWORKAREA = 0x0030

# Official project & support links (clickable from Settings -> About & Legal)
GITHUB_REPO_URL = "https://github.com/LongLeo287/PEP-HUD"
GITHUB_RELEASES_URL = f"{GITHUB_REPO_URL}/releases"
GITHUB_ISSUES_URL = f"{GITHUB_REPO_URL}/issues"
DONATE_URL = f"{GITHUB_REPO_URL}#support"

_SERVER_REGION_SHORT_LABELS: dict[str, tuple[str, str]] = {
    "asia": ("Asia", "UTC+8"),
    "america": ("America", "UTC-5"),
    "europe": ("Europe", "UTC+1"),
    "tw_hk_mo": ("TW, HK, MO", "UTC+8"),
}

# Ordered canonical item group keys for History filter dropdown
HISTORY_ITEM_GROUP_KEYS: tuple[str, ...] = (
    "fish",
    "shellfish",
    "insect",
    "coin",
    *GATHER_CATEGORIES,
)


# ---------------------------------------------------------------------------
# Single-Instance Win32 Mutex + Wake Event Guard
# ---------------------------------------------------------------------------


class SingleInstanceGuard:
    """Named Win32 mutex + auto-reset wake event for single-instance PEP HUD."""

    def __init__(self, scope_id: str | None = None) -> None:
        if scope_id is None:
            # Global per-session lock prevents running duplicate Managers even
            # when launched accidentally from two different portable folders.
            self.mutex_name = "Local\\PEPHUD.ManagerInstance.Global"
            self.wake_event_name = "Local\\PEPHUD.ManagerWake.Global"
        else:
            digest = sha256(str(scope_id).encode("utf-8")).hexdigest()[:24]
            self.mutex_name = f"Local\\PEPHUD.ManagerInstance.{digest}"
            self.wake_event_name = f"Local\\PEPHUD.ManagerWake.{digest}"
        self._mutex_handle: int = 0
        self._wake_handle: int = 0
        self._kernel32 = None
        self.acquired: bool = False

    def _k32(self):
        if self._kernel32 is None:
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
            self._kernel32 = k32
        return self._kernel32

    def acquire(self) -> bool:
        """Acquire primary instance lock; returns False if another instance owns it."""
        if sys.platform != "win32":
            self.acquired = True
            return True
        k32 = self._k32()
        ctypes.set_last_error(0)
        handle = k32.CreateMutexW(None, False, self.mutex_name)
        err = ctypes.get_last_error()
        if not handle:
            return False
        if err == _ERROR_ALREADY_EXISTS:
            k32.CloseHandle(handle)
            self.acquired = False
            return False
        self._mutex_handle = int(handle)
        wake = k32.CreateEventW(None, False, False, self.wake_event_name)
        self._wake_handle = int(wake or 0)
        self.acquired = True
        return True

    def signal_existing(self) -> bool:
        """Wake the already-running Management Window and ask it to come to foreground."""
        if sys.platform != "win32":
            return False
        k32 = self._k32()
        handle = k32.OpenEventW(_EVENT_MODIFY_STATE | _SYNCHRONIZE, False, self.wake_event_name)
        if handle:
            try:
                return bool(k32.SetEvent(handle))
            finally:
                k32.CloseHandle(handle)
        return False

    def poll_wake_requested(self) -> bool:
        """Consume a pending wake signal from a second launch attempt."""
        if sys.platform != "win32" or not self._wake_handle:
            return False
        return self._k32().WaitForSingleObject(wintypes.HANDLE(self._wake_handle), 0) == 0

    def release(self) -> None:
        """Release mutex and wake event handles (idempotent)."""
        if sys.platform == "win32" and self._kernel32 is not None:
            for attr in ("_wake_handle", "_mutex_handle"):
                h = getattr(self, attr, 0)
                if h:
                    try:
                        self._kernel32.CloseHandle(wintypes.HANDLE(h))
                    except Exception:
                        pass
                    setattr(self, attr, 0)
        self.acquired = False


# ---------------------------------------------------------------------------
# HKCU Windows Startup Helper (Zero Admin Required)
# ---------------------------------------------------------------------------


def default_startup_command() -> str:
    """Return the command line registered under HKCU Run when enabled."""
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}" --minimized'
    pythonw = Path(sys.executable).resolve().with_name("pythonw.exe")
    exe = pythonw if pythonw.is_file() else Path(sys.executable).resolve()
    return f'"{exe}" -X utf8 -m fishing_intelligence.manager_window --minimized'


def get_start_with_windows(*, value_name: str = _RUN_REG_VALUE, winreg_mod=None) -> bool:
    """Read-only check whether ``PEPHUD`` is registered under HKCU Run."""
    if sys.platform != "win32" and winreg_mod is None:
        return False
    if winreg_mod is None:
        try:
            import winreg as winreg_mod  # type: ignore[no-redef]
        except ImportError:
            return False
    try:
        with winreg_mod.OpenKey(winreg_mod.HKEY_CURRENT_USER, _RUN_REG_PATH, 0, winreg_mod.KEY_READ) as key:
            val, _kind = winreg_mod.QueryValueEx(key, value_name)
            return bool(isinstance(val, str) and val.strip())
    except OSError:
        return False


def set_start_with_windows(
    enabled: bool,
    *,
    command: str | None = None,
    value_name: str = _RUN_REG_VALUE,
    winreg_mod=None,
) -> bool:
    """Enable or disable ``HKCU\\...\\Run\\PEPHUD`` cleanly without admin privileges."""
    if sys.platform != "win32" and winreg_mod is None:
        return False
    if winreg_mod is None:
        try:
            import winreg as winreg_mod  # type: ignore[no-redef]
        except ImportError:
            return False
    try:
        with winreg_mod.CreateKeyEx(
            winreg_mod.HKEY_CURRENT_USER, _RUN_REG_PATH, 0, winreg_mod.KEY_SET_VALUE,
        ) as key:
            if enabled:
                cmd = command or default_startup_command()
                winreg_mod.SetValueEx(key, value_name, 0, winreg_mod.REG_SZ, cmd)
            else:
                try:
                    winreg_mod.DeleteValue(key, value_name)
                except FileNotFoundError:
                    pass
        return True
    except OSError as exc:
        _LOG.warning("Unable to update HKCU Run key: %s", exc)
        return False


# ---------------------------------------------------------------------------
# Portable Data Folder Migration Helper
# ---------------------------------------------------------------------------


def relocate_data_folder(
    current_dir: Path,
    target_dir: Path,
    *,
    bootstrap_path: Path | None = None,
) -> Path:
    """Safely copy active portable DBs & settings to ``target_dir`` and persist override."""
    src = Path(current_dir).resolve()
    dst = Path(target_dir).expanduser().resolve()
    if not is_directory_writable(dst):
        raise PermissionError(f"Directory is not writable: {dst}")
    dst.mkdir(parents=True, exist_ok=True)
    if src != dst and src.is_dir():
        for db_name in (HISTORY_DB_NAME, PROFILES_DB_NAME, USER_STATE_DB_NAME):
            src_db = src / db_name
            dst_db = dst / db_name
            if src_db.is_file() and not dst_db.exists():
                _copy_sqlite_safe(src_db, dst_db)
        for cfg_name in (OVERLAY_SETTINGS_NAME, STATUS_BAR_SETTINGS_NAME):
            src_cfg = src / cfg_name
            dst_cfg = dst / cfg_name
            if src_cfg.is_file() and not dst_cfg.exists():
                _copy_file_atomic(src_cfg, dst_cfg)
    write_data_dir_override(dst, bootstrap_path=bootstrap_path)
    return dst


# ---------------------------------------------------------------------------
# Session History Projection, Localization, Filtering & Sorting Helpers
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SessionSummaryRow:
    """Aggregated view of one recorded session for the History tab."""

    session_id: str
    uid: str | None
    server_day_key: str
    time_range: str
    duration_text: str
    stamina_spent: int | None
    coins_total: int
    fauna_counts: Mapping[str, int]
    fauna_purple: int
    fauna_gold: int
    gather_counts: Mapping[str, int]
    items: tuple[dict[str, Any], ...]
    ended_at: str | None = None
    duration_seconds: float | None = None
    farm_timer_runs: tuple[dict[str, Any], ...] = ()


_GROUP_ALIAS_MAP: dict[str, str] = {
    "catch": "fish",
    "fish": "fish",
    "shellfish_pickup": "shellfish",
    "shellfish": "shellfish",
    "shore": "shellfish",
    "shore_creature": "shellfish",
    "shore_creatures": "shellfish",
    "shore_other": "shellfish",
    "sea_creature": "shellfish",
    "sea_creatures": "shellfish",
    "mollusk": "shellfish",
    "crustacean": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "aquatic_other": "shellfish",
    "insect_catch": "insect",
    "insect": "insect",
    "insects": "insect",
    "bug": "insect",
    "bugs": "insect",
    "coin_pickup": "coin",
    "coin": "coin",
    "coins": "coin",
    "dough": "coin",
    "currency": "coin",
    "gather": "gather",
    "forage": "gather",
    "foraging": "gather",
    "material": "gather",
    "materials": "gather",
    "resource": "gather",
    "resources": "gather",
    "wood": "wood",
    "gather_wood": "wood",
    "sap": "sap",
    "gather_sap": "sap",
    "ore": "ore",
    "gather_ore": "ore",
    "fruit": "fruit",
    "fruits": "fruit",
    "fruit_harvest": "fruit",
    "gather_fruit": "fruit",
    "flower": "flower",
    "flowers": "flower",
    "flower_harvest": "flower",
    "gather_flower": "flower",
    "shell": "shell",
    "shells": "shell",
    "gather_shell": "shell",
    "coral": "coral",
    "coral_branch": "coral",
    "gather_coral": "coral",
    "gather_coral_branch": "coral",
    "mushroom": "mushroom",
    "mushrooms": "mushroom",
    "gather_mushroom": "mushroom",
    "weed": "weed",
    "weeds": "weed",
    "gather_weed": "weed",
    "crop": "crop",
    "crops": "crop",
    "crop_harvest": "crop",
    "gather_crop": "crop",
}


def normalize_item_group_key(raw_category: str | None) -> str:
    """Normalize a raw DB event/category token into a canonical History group key."""
    token = str(raw_category or "").strip().casefold()
    if not token:
        return ""
    mapped = _GROUP_ALIAS_MAP.get(token)
    if mapped is not None:
        return mapped
    if "insect" in token or "bug" in token:
        return "insect"
    if any(part in token for part in ("shore", "shellfish", "sea_creature", "crustacean", "mollusk", "aquatic")):
        return "shellfish"
    if "fish" in token:
        return "fish"
    if "gather" in token or "harvest" in token:
        return "gather"
    return token


def localize_item_group(raw_category: str | None, locale: str = DEFAULT_LANGUAGE) -> str:
    """Return the 100% localized display label for a session item group (zero raw snake_case leaks)."""
    lang = normalize_language(locale)
    key = normalize_item_group_key(raw_category)
    if key in ("fish", "shellfish", "insect"):
        return t(f"fauna.{key}", lang)
    if key == "coin":
        return t("status_bar.coins", lang)
    if key in GATHER_CATEGORIES:
        return t(f"gather.{key}", lang)
    if key == "gather":
        return t("history.col_gather", lang)
    if not key or "_" in key:
        return "—"
    return key


def localize_item_tier(raw_tier: str | None, locale: str = DEFAULT_LANGUAGE) -> str:
    """Return the 100% localized display label for an item quality/rarity tier."""
    lang = normalize_language(locale)
    token = str(raw_tier or "").strip().casefold()
    if not token:
        return "—"
    if token == "gold":
        return t("tiers.gold", lang)
    if token == "purple":
        return t("tiers.purple", lang)
    if token in ("white", "grey", "gray", "common"):
        return t("tiers.white", lang)
    return "—"


def _tier_sort_rank(raw_tier: str | None) -> int:
    token = str(raw_tier or "").strip().casefold()
    if token == "gold":
        return 3
    if token == "purple":
        return 2
    if token in ("white", "grey", "gray", "common"):
        return 1
    return 0


def filter_and_sort_session_items(
    items: Sequence[Mapping[str, Any]],
    *,
    query: str = "",
    group_key: str = "all",
    tier_key: str = "all",
    sort_column: str = "qty",
    sort_descending: bool = True,
    locale: str = DEFAULT_LANGUAGE,
) -> list[dict[str, Any]]:
    """Filter session detail items by search text/group/tier and sort cleanly."""
    q = str(query or "").strip().casefold()
    gfilter = str(group_key or "all").strip().casefold()
    tfilter = str(tier_key or "all").strip().casefold()

    filtered: list[dict[str, Any]] = []
    for raw in items:
        item = dict(raw)
        name = str(item.get("name") or "")
        gkey = normalize_item_group_key(item.get("category"))
        raw_tier = str(item.get("tier") or "").strip().casefold() or None
        if q and q not in name.casefold():
            continue
        if gfilter and gfilter != "all" and gkey != gfilter:
            continue
        if tfilter == "gold" and raw_tier != "gold":
            continue
        elif tfilter == "purple" and raw_tier != "purple":
            continue
        elif tfilter == "common" and raw_tier in ("gold", "purple"):
            continue
        item["_group_key"] = gkey
        item["_group_label"] = localize_item_group(gkey, locale)
        item["_tier_label"] = localize_item_tier(raw_tier, locale)
        filtered.append(item)

    col = sort_column if sort_column in ("name", "category", "tier", "qty") else "qty"
    # Stable two-pass sort so ties always order cleanly by name ascending
    filtered.sort(key=lambda x: str(x.get("name") or "").casefold())
    if col == "name":
        filtered.sort(key=lambda x: str(x.get("name") or "").casefold(), reverse=sort_descending)
    elif col == "category":
        filtered.sort(key=lambda x: str(x.get("_group_label") or "").casefold(), reverse=sort_descending)
    elif col == "tier":
        filtered.sort(key=lambda x: _tier_sort_rank(x.get("tier")), reverse=sort_descending)
    else:
        filtered.sort(key=lambda x: int(x.get("quantity") or 0), reverse=sort_descending)
    return filtered


def _format_duration(seconds: float | None, *, ongoing_label: str | None = None) -> str:
    if seconds is None:
        return ongoing_label if ongoing_label is not None else t("history.ongoing", DEFAULT_LANGUAGE)
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _format_time_range(started_iso: str, ended_iso: str | None, *, ongoing_label: str) -> str:
    try:
        start_dt = os_local_time(datetime.fromisoformat(started_iso))
        start_text = start_dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        start_text = str(started_iso)[:16]
    if not ended_iso:
        return f"{start_text} – {ongoing_label}"
    try:
        end_dt = os_local_time(datetime.fromisoformat(ended_iso))
        end_text = end_dt.strftime("%H:%M")
    except ValueError:
        end_text = str(ended_iso)[11:16]
    return f"{start_text} – {end_text}"


def load_session_summaries(
    history_path: Path,
    *,
    uid: str | None = None,
    server_day: str | None = None,
    locale: str = DEFAULT_LANGUAGE,
    limit: int = 100,
    catalog_db: Any = None,
    overlay_running: bool | None = None,
) -> tuple[list[SessionSummaryRow], list[str]]:
    """Read recorded process sessions + breakdowns read-only from ``overlay-history.sqlite3``."""
    path = Path(history_path)
    if not path.is_file():
        return [], []
    ongoing_label = t("history.ongoing", locale)
    preserved_label = t("history.preserved", locale)
    summaries: list[SessionSummaryRow] = []
    all_dates: set[str] = set()
    owned_catalog = None
    active_catalog = catalog_db
    if active_catalog is None and Path(BUNDLED_CATALOG).is_file():
        try:
            owned_catalog = LocalDatabase(BUNDLED_CATALOG, read_only=True)
            active_catalog = owned_catalog
        except (OSError, sqlite3.Error):
            owned_catalog = None
    name_cache: dict[str, str] = {}
    try:
        with OverlayHistory(path, read_only=True) as hist:
            sessions = hist.sessions(recent_limit=limit, uid=uid)
            status_by_proc: dict[str, list[dict[str, Any]]] = {}
            for srow in hist.status_sessions():
                pid_key = str(srow.get("process_session_id") or "")
                status_by_proc.setdefault(pid_key, []).append(srow)
            for row in sessions:
                sid = str(row["session_id"])
                row_uid = row.get("uid")
                proc_statuses = status_by_proc.get(sid, [])

                # Group status_sessions by server_day_key so a single continuous
                # game run spanning the 06:00 server reset splits cleanly into
                # separate per-server-day sessions at the exact reset boundary.
                day_groups: list[tuple[str, list[dict[str, Any]]]] = []
                day_index: dict[str, list[dict[str, Any]]] = {}
                for st_row in proc_statuses:
                    dk = str(st_row.get("server_day_key") or "").strip()
                    if not dk:
                        continue
                    if dk not in day_index:
                        bucket_list: list[dict[str, Any]] = []
                        day_index[dk] = bucket_list
                        day_groups.append((dk, bucket_list))
                    day_index[dk].append(st_row)

                if not day_groups:
                    try:
                        started_dt = datetime.fromisoformat(str(row["started_at"]))
                        fallback_dk = server_reset_day_key(started_dt, DEFAULT_SERVER_REGION)
                    except ValueError:
                        fallback_dk = str(row["started_at"])[:10]
                    day_groups = [(fallback_dk, [])]

                multi_day = len(day_groups) > 1
                all_proc_events = hist.history(sid, uid=uid)
                raw_status_by_event: dict[str, str | None] = {}
                if multi_day:
                    for erow in hist.connection.execute(
                        "SELECT event_id, status_session_id FROM accepted_events WHERE session_id=?",
                        (sid,),
                    ).fetchall():
                        raw_status_by_event[str(erow["event_id"])] = (
                            str(erow["status_session_id"]) if erow["status_session_id"] else None
                        )

                row_closed = bool(row.get("ended_at") or row.get("end_source"))

                # Iterate newest server day first within a multi-day process session
                for grp_pos in range(len(day_groups) - 1, -1, -1):
                    day_key, grp_statuses = day_groups[grp_pos]
                    is_first_day = grp_pos == 0
                    is_last_day = grp_pos == len(day_groups) - 1
                    all_dates.add(day_key)
                    if server_day and day_key != server_day:
                        continue

                    if multi_day:
                        grp_sids = {str(s["status_session_id"]) for s in grp_statuses}
                        events = [
                            ev for ev in all_proc_events
                            if (raw_status_by_event.get(str(ev.get("event_id") or "")) in grp_sids)
                            or (is_first_day and raw_status_by_event.get(str(ev.get("event_id") or "")) is None)
                        ]
                        seg_started = str(row["started_at"]) if is_first_day else str(grp_statuses[0]["started_at"])
                        if not is_last_day:
                            next_statuses = day_groups[grp_pos + 1][1]
                            seg_ended = (
                                str(grp_statuses[-1]["ended_at"])
                                if grp_statuses[-1].get("ended_at")
                                else str(next_statuses[0]["started_at"])
                            )
                        else:
                            seg_ended = str(row["ended_at"]) if row.get("ended_at") else (
                                str(grp_statuses[-1]["ended_at"]) if grp_statuses[-1].get("ended_at") else None
                            )
                        seg_closed = (not is_last_day) or row_closed
                    else:
                        events = all_proc_events
                        seg_started = str(row["started_at"])
                        seg_ended = str(row["ended_at"]) if row.get("ended_at") else None
                        seg_closed = row_closed

                    # Never display "Ongoing" for closed/orphan sessions even on read-only DBs
                    if seg_closed and not seg_ended:
                        cand_iso = [seg_started]
                        for ev in events:
                            occ = ev.get("occurred_at")
                            if isinstance(occ, str) and occ:
                                cand_iso.append(occ)
                        for st_r in grp_statuses:
                            for k in ("ended_at", "started_at"):
                                v = st_r.get(k)
                                if isinstance(v, str) and v:
                                    cand_iso.append(v)
                        seg_ended = max(cand_iso)

                    seg_duration: float | None
                    row_acc = (
                        float(row["accumulated_seconds"])
                        if isinstance(row.get("accumulated_seconds"), (int, float))
                        and float(row["accumulated_seconds"]) > 0
                        else None
                    )
                    row_dur = (
                        float(row["duration_seconds"])
                        if isinstance(row.get("duration_seconds"), (int, float))
                        else None
                    )
                    if seg_ended:
                        if not multi_day and row_acc is not None and row_acc > 0:
                            seg_duration = max(row_acc, row_dur or 0.0)
                        elif not multi_day and row_dur is not None and row_dur > 0:
                            seg_duration = row_dur
                        else:
                            try:
                                sdt = datetime.fromisoformat(seg_started)
                                edt = datetime.fromisoformat(seg_ended)
                                seg_duration = max(0.0, (edt - sdt).total_seconds())
                            except ValueError:
                                seg_duration = row_dur if (not multi_day and row_dur is not None) else 0.0
                    elif not multi_day and (row_acc is not None or row_dur is not None):
                        seg_duration = max(row_acc or 0.0, row_dur or 0.0)
                    else:
                        seg_duration = None
                    is_preserved_open = bool((not seg_closed) and (seg_ended is None) and (overlay_running is False))
                    open_status_label = preserved_label if is_preserved_open else ongoing_label

                    fauna_counts = {"fish": 0, "shellfish": 0, "insect": 0}
                    fauna_purple = 0
                    fauna_gold = 0
                    gather_counts = {cat: 0 for cat in GATHER_CATEGORIES}
                    coins_total = 0
                    stamina_spent: int | None = None
                    for st_row in grp_statuses:
                        st_metrics = hist.status_metrics(str(st_row["status_session_id"]))
                        spent_val = st_metrics.get("stamina_spent_today", st_metrics.get("stamina_spent"))
                        if isinstance(spent_val, int) and spent_val >= 0:
                            stamina_spent = (stamina_spent or 0) + spent_val
                    if stamina_spent is None and not multi_day:
                        sm = hist.session_metrics(sid)
                        if isinstance(sm.get("stamina_spent"), int):
                            stamina_spent = sm["stamina_spent"]

                    grouped_items: dict[tuple[str, str, str | None], dict[str, Any]] = {}
                    event_stamina_sum = 0
                    has_event_stamina = False
                    for ev in events:
                        etype = str(ev.get("event_type") or "")
                        cat = str(ev.get("category") or "").strip().casefold()
                        if cat == "coral_branch":
                            cat = "coral"
                        qty = ev.get("quantity")
                        qty_int = int(qty) if isinstance(qty, int) and qty > 0 else 1
                        ev_stam = ev.get("stamina_spent")
                        if isinstance(ev_stam, int) and ev_stam > 0:
                            event_stamina_sum += ev_stam
                            has_event_stamina = True
                        if etype == "coin_pickup":
                            coins_total += qty_int
                        elif etype in {"catch", "shellfish_pickup", "insect_catch"}:
                            fkey = "fish" if etype == "catch" else ("shellfish" if etype == "shellfish_pickup" else "insect")
                            fauna_counts[fkey] += 1
                            tier = activity_tier_token(ev.get("tier"))
                            if tier == "purple":
                                fauna_purple += 1
                            elif tier == "gold":
                                fauna_gold += 1
                            sell = valid_coin_value(ev.get("sell_value"))
                            if sell is not None:
                                coins_total += sell * qty_int
                        elif etype in {"gather", "flower_harvest", "fruit_harvest", "crop_harvest"}:
                            gcat = cat
                            if etype == "flower_harvest":
                                gcat = "flower"
                            elif etype == "fruit_harvest":
                                gcat = "fruit"
                            elif etype == "crop_harvest":
                                gcat = "crop"
                            if gcat in gather_counts:
                                gather_counts[gcat] += qty_int

                        raw_cid = str(ev.get("canonical_id") or "").strip()
                        fallback_name = str(ev.get("name") or raw_cid or "—")
                        if etype == "coin_pickup" or raw_cid == "currency:xu":
                            item_name = t("status_bar.coins", locale)
                        elif active_catalog is not None:
                            cache_key = raw_cid or f"name:{fallback_name}"
                            cached_loc_name = name_cache.get(cache_key)
                            if cached_loc_name is None:
                                resolved_loc = resolve_localized_entity_name(
                                    active_catalog, raw_cid or None, locale, fallback=fallback_name,
                                )
                                cached_loc_name = resolved_loc or fallback_name
                                name_cache[cache_key] = cached_loc_name
                            item_name = cached_loc_name
                        else:
                            item_name = fallback_name
                        item_tier = activity_tier_token(ev.get("tier")) if etype in {"catch", "shellfish_pickup", "insect_catch"} else None
                        if etype == "catch":
                            item_cat = "fish"
                        elif etype == "shellfish_pickup":
                            item_cat = "shellfish"
                        elif etype == "insect_catch":
                            item_cat = "insect"
                        elif etype == "coin_pickup":
                            item_cat = "coin"
                        elif etype in {"flower_harvest", "fruit_harvest", "crop_harvest"}:
                            item_cat = normalize_item_group_key(etype)
                        else:
                            item_cat = normalize_item_group_key(cat or etype)
                        gkey = (item_name, item_cat, item_tier)
                        bucket = grouped_items.setdefault(
                            gkey,
                            {"name": item_name, "category": item_cat, "tier": item_tier, "quantity": 0},
                        )
                        bucket["quantity"] += qty_int

                    if stamina_spent is None and has_event_stamina:
                        stamina_spent = event_stamina_sum

                    timer_runs: tuple[dict[str, Any], ...] = ()
                    if hasattr(hist, "farm_timer_runs"):
                        try:
                            raw_runs = hist.farm_timer_runs(sid)
                            if multi_day:
                                filtered_runs = []
                                for tr in raw_runs:
                                    r_start = str(tr.get("started_at") or "")
                                    if r_start and r_start >= seg_started and (not seg_ended or r_start <= seg_ended):
                                        filtered_runs.append(tr)
                                timer_runs = tuple(filtered_runs)
                            else:
                                timer_runs = tuple(raw_runs)
                        except Exception:
                            timer_runs = ()

                    summary_sid = f"{sid}:{day_key}" if multi_day else sid
                    summaries.append(
                        SessionSummaryRow(
                            session_id=summary_sid,
                            uid=str(row_uid) if row_uid else None,
                            server_day_key=day_key,
                            time_range=_format_time_range(seg_started, seg_ended, ongoing_label=open_status_label),
                            duration_text=_format_duration(seg_duration, ongoing_label=open_status_label),
                            stamina_spent=stamina_spent,
                            coins_total=coins_total,
                            fauna_counts=fauna_counts,
                            fauna_purple=fauna_purple,
                            fauna_gold=fauna_gold,
                            gather_counts=gather_counts,
                            items=tuple(sorted(grouped_items.values(), key=lambda x: (-x["quantity"], x["name"]))),
                            ended_at=seg_ended,
                            duration_seconds=seg_duration,
                            farm_timer_runs=timer_runs,
                        )
                    )
    except (OSError, sqlite3.Error) as exc:
        _LOG.debug("load_session_summaries read failed: %s", exc)
        return [], []
    finally:
        if owned_catalog is not None:
            try:
                owned_catalog.close()
            except Exception:
                pass
    return summaries, sorted(all_dates, reverse=True)


# ---------------------------------------------------------------------------
# Pure-Native Cozy PIL / Canvas Widget Primitives (Zero Hover Glare)
# ---------------------------------------------------------------------------


APP_USER_MODEL_ID = "LongLeo.PEPHUD.Desktop"
_WM_SETICON = 0x0080
_ICON_SMALL = 0
_ICON_BIG = 1
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x0010
_GA_ROOT = 2


def set_windows_app_user_model_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    """Bind the process to PEP HUD's own Windows 10/11 Taskbar AppUserModelID.

    Must be called BEFORE creating any Tk root window so Windows Taskbar displays
    PEP HUD's Logo A1 icon instead of grouping under python.exe's default icon.
    """
    if sys.platform != "win32":
        return False
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        fn = getattr(shell32, "SetCurrentProcessExplicitAppUserModelID", None)
        if fn is None:
            return False
        fn.argtypes = (wintypes.LPCWSTR,)
        fn.restype = ctypes.c_long
        return int(fn(str(app_id))) == 0
    except Exception:
        return False


def _destroy_win32_hicons(handles: Sequence[int]) -> None:
    if sys.platform != "win32" or not handles:
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.DestroyIcon.argtypes = (wintypes.HICON,)
        user32.DestroyIcon.restype = wintypes.BOOL
        for h in handles:
            if isinstance(h, int) and h > 0:
                user32.DestroyIcon(wintypes.HICON(h))
    except Exception:
        pass


def _apply_win32_window_icons(
    window,
    ico_path: Path | None,
    logo_png_path: Path | None = None,
) -> tuple[int, int, object | None]:
    """Apply Logo A1 to both Titlebar (ICON_SMALL) and Windows Taskbar (ICON_BIG)."""
    photo = None
    if logo_png_path is not None and logo_png_path.is_file():
        try:
            from PIL import Image, ImageTk

            with Image.open(logo_png_path) as raw:
                icon_img = raw.convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(icon_img, master=window)
            window.iconphoto(True, photo)
        except Exception:
            photo = None
    if sys.platform != "win32" or ico_path is None or not ico_path.is_file():
        return 0, 0, photo
    try:
        try:
            window.iconbitmap(default=str(ico_path))
        except Exception:
            try:
                window.iconbitmap(str(ico_path))
            except Exception:
                pass
        window.update_idletasks()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.LoadImageW.argtypes = (
            wintypes.HINSTANCE,
            wintypes.LPCWSTR,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        )
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND

        ico_str = str(ico_path.resolve())
        h_big = int(user32.LoadImageW(None, ico_str, _IMAGE_ICON, 48, 48, _LR_LOADFROMFILE) or 0)
        if not h_big:
            h_big = int(user32.LoadImageW(None, ico_str, _IMAGE_ICON, 32, 32, _LR_LOADFROMFILE) or 0)
        h_small = int(user32.LoadImageW(None, ico_str, _IMAGE_ICON, 16, 16, _LR_LOADFROMFILE) or 0)

        target_hwnds: list[int] = []
        try:
            frame_hwnd = int(window.wm_frame(), 16)
            if frame_hwnd > 0:
                target_hwnds.append(frame_hwnd)
        except Exception:
            pass
        try:
            inner_hwnd = int(window.winfo_id())
            if inner_hwnd > 0:
                root_hwnd = int(user32.GetAncestor(wintypes.HWND(inner_hwnd), _GA_ROOT) or 0)
                if root_hwnd > 0 and root_hwnd not in target_hwnds:
                    target_hwnds.append(root_hwnd)
                if inner_hwnd not in target_hwnds:
                    target_hwnds.append(inner_hwnd)
        except Exception:
            pass

        for hwnd in target_hwnds:
            if h_big:
                user32.SendMessageW(wintypes.HWND(hwnd), _WM_SETICON, _ICON_BIG, h_big)
            if h_small:
                user32.SendMessageW(wintypes.HWND(hwnd), _WM_SETICON, _ICON_SMALL, h_small)
        return h_big, h_small, photo
    except Exception:
        return 0, 0, photo


def _resolve_win32_frame_hwnd(window, user32=None) -> int:
    """Resolve the outer Win32 top-level frame HWND for a Tk window."""
    if sys.platform != "win32":
        return 0
    try:
        hwnd = int(window.wm_frame(), 16)
        if hwnd > 0:
            return hwnd
    except Exception:
        pass
    try:
        inner = int(window.winfo_id())
        if inner <= 0:
            return 0
        u32 = user32 or ctypes.WinDLL("user32", use_last_error=True)
        u32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        u32.GetAncestor.restype = wintypes.HWND
        return int(u32.GetAncestor(wintypes.HWND(inner), _GA_ROOT) or inner)
    except Exception:
        return 0


def _get_win32_window_origin(window) -> tuple[int, int] | None:
    """Return the outer Win32 ``(left, top)`` screen position of ``window``."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = _resolve_win32_frame_hwnd(window, user32)
        if hwnd <= 0:
            return None
        user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        user32.GetWindowRect.restype = wintypes.BOOL
        rect = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
        return (int(rect.left), int(rect.top))
    except Exception:
        return None


def _move_win32_window_nosize(window, x: int, y: int) -> bool:
    """Move a Tk top-level HWND directly via Win32 ``SetWindowPos(SWP_NOSIZE)``.

    Avoids Tk's ``wm geometry +x+y`` idle ``UpdateGeometryInfo``/resize pipeline
    so DWM translates the composited window surface directly without starving
    ``WM_PAINT``, flashing white ``WM_ERASEBKGND`` strips, or leaving stale
    child-window tiles during rapid dragging.
    """
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = _resolve_win32_frame_hwnd(window, user32)
        if hwnd <= 0:
            return False
        user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        )
        user32.SetWindowPos.restype = wintypes.BOOL
        return bool(
            user32.SetWindowPos(
                wintypes.HWND(hwnd),
                None,
                int(x),
                int(y),
                0,
                0,
                _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE,
            )
        )
    except Exception:
        return False


class _Win32SnapshotCurtain:
    """Ephemeral opaque Win32 layered snapshot over a window during theme swaps.

    Captures the window's pre-switch pixels via ``GetWindowDC`` + ``BitBlt`` into
    a 32-bit DIB and displays an owned ``WS_POPUP | WS_EX_LAYERED | WS_EX_NOACTIVATE
    | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW`` curtain via ``UpdateLayeredWindow(..., ULW_OPAQUE)``
    at the exact screen rect. While all ~150 Tk child HWNDs repaint behind the
    curtain, the user sees 100% steady pre-switch pixels; after ``RedrawWindow``
    and ``DwmFlush()``, destroying the curtain reveals the finished new theme in
    a single vsync frame (0 split-palette frames, 0 focus steal, 0 desktop flash).
    """

    def __init__(self, frame_hwnd: int) -> None:
        self._frame_hwnd = int(frame_hwnd)
        self._hwnd: int = 0

    def show(self) -> bool:
        if sys.platform != "win32" or self._frame_hwnd <= 0:
            return False
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        g32 = ctypes.WinDLL("gdi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        rc = wintypes.RECT()
        u32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        u32.GetWindowRect.restype = wintypes.BOOL
        if not u32.GetWindowRect(wintypes.HWND(self._frame_hwnd), ctypes.byref(rc)):
            return False
        x, y = int(rc.left), int(rc.top)
        w, h = int(rc.right - rc.left), int(rc.bottom - rc.top)
        if w <= 0 or h <= 0:
            return False

        class _BMIH(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class _PT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        class _SZ(ctypes.Structure):
            _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

        src_dc = mem_dc = dib = old_bmp = None
        try:
            u32.GetWindowDC.argtypes = (wintypes.HWND,)
            u32.GetWindowDC.restype = wintypes.HDC
            u32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
            u32.ReleaseDC.restype = ctypes.c_int
            g32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
            g32.CreateCompatibleDC.restype = wintypes.HDC
            g32.DeleteDC.argtypes = (wintypes.HDC,)
            g32.DeleteDC.restype = wintypes.BOOL
            g32.CreateDIBSection.argtypes = (
                wintypes.HDC, ctypes.c_void_p, wintypes.UINT,
                ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD,
            )
            g32.CreateDIBSection.restype = wintypes.HBITMAP
            g32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
            g32.SelectObject.restype = wintypes.HGDIOBJ
            g32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
            g32.DeleteObject.restype = wintypes.BOOL
            g32.BitBlt.argtypes = (
                wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
            )
            g32.BitBlt.restype = wintypes.BOOL

            src_dc = u32.GetWindowDC(wintypes.HWND(self._frame_hwnd))
            if not src_dc:
                return False
            mem_dc = g32.CreateCompatibleDC(src_dc)
            if not mem_dc:
                return False
            bmi = _BMIH()
            bmi.biSize = ctypes.sizeof(_BMIH)
            bmi.biWidth = w
            bmi.biHeight = -h
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bits = ctypes.c_void_p()
            dib = g32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
            if not dib:
                return False
            old_bmp = g32.SelectObject(mem_dc, dib)
            if not g32.BitBlt(mem_dc, 0, 0, w, h, src_dc, 0, 0, 0x00CC0020):  # SRCCOPY
                return False

            k32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
            k32.GetModuleHandleW.restype = wintypes.HMODULE
            hinst = k32.GetModuleHandleW(None)
            u32.CreateWindowExW.argtypes = (
                wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
            )
            u32.CreateWindowExW.restype = wintypes.HWND
            ex_style = 0x080800A0  # WS_EX_NOACTIVATE | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT
            u32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
            u32.GetWindowLongW.restype = wintypes.LONG
            if int(u32.GetWindowLongW(wintypes.HWND(self._frame_hwnd), -20)) & 0x00000008:
                ex_style |= 0x00000008  # Match WS_EX_TOPMOST when owner is topmost
            style = 0x80000000     # WS_POPUP
            ch = u32.CreateWindowExW(
                ex_style, "STATIC", "", style, x, y, w, h,
                wintypes.HWND(self._frame_hwnd), None, hinst, None,
            )
            if not ch:
                return False
            self._hwnd = int(ch)
            u32.UpdateLayeredWindow.argtypes = (
                wintypes.HWND, wintypes.HDC, ctypes.c_void_p, ctypes.c_void_p,
                wintypes.HDC, ctypes.c_void_p, wintypes.COLORREF, ctypes.c_void_p, wintypes.DWORD,
            )
            u32.UpdateLayeredWindow.restype = wintypes.BOOL
            pt_dst = _PT(x, y)
            sz = _SZ(w, h)
            pt_src = _PT(0, 0)
            ok = bool(u32.UpdateLayeredWindow(
                wintypes.HWND(self._hwnd), None, ctypes.byref(pt_dst), ctypes.byref(sz),
                mem_dc, ctypes.byref(pt_src), 0, None, 0x00000004,  # ULW_OPAQUE
            ))
            if not ok:
                self.close()
                return False
            u32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
            u32.ShowWindow.restype = wintypes.BOOL
            u32.ShowWindow(wintypes.HWND(self._hwnd), 4)  # SW_SHOWNOACTIVATE
            return True
        except Exception:
            self.close()
            return False
        finally:
            if mem_dc and old_bmp:
                try:
                    g32.SelectObject(mem_dc, old_bmp)
                except Exception:
                    pass
            if dib:
                try:
                    g32.DeleteObject(dib)
                except Exception:
                    pass
            if mem_dc:
                try:
                    g32.DeleteDC(mem_dc)
                except Exception:
                    pass
            if src_dc:
                try:
                    u32.ReleaseDC(wintypes.HWND(self._frame_hwnd), src_dc)
                except Exception:
                    pass

    def close(self) -> None:
        hwnd, self._hwnd = self._hwnd, 0
        if not hwnd or sys.platform != "win32":
            return
        try:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            u32.DestroyWindow.argtypes = (wintypes.HWND,)
            u32.DestroyWindow.restype = wintypes.BOOL
            u32.DestroyWindow(wintypes.HWND(hwnd))
        except Exception:
            pass


def _dwm_flush() -> None:
    if sys.platform != "win32":
        return
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        fn = getattr(dwmapi, "DwmFlush", None)
        if fn is not None:
            fn.argtypes = ()
            fn.restype = ctypes.c_long
            fn()
    except Exception:
        pass


def _freeze_win32_child_redraw(window) -> list[int]:
    """Freeze Win32 redraw on the always-mapped Tk client HWND without touching child visibility.

    Sending ``WM_SETREDRAW(FALSE/TRUE)`` to descendant child HWNDs (such as tab
    panes) breaks ``pack_forget()`` because Win32 ``WM_SETREDRAW(TRUE)``
    unconditionally restores ``WS_VISIBLE`` on previously-visible child HWNDs.
    Freezing ONLY the always-mapped inner Tk client HWND keeps the top-level
    DWM frame intact and never resurrects unmapped tab/section panes on thaw.
    """
    if sys.platform != "win32":
        return []
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        client_hwnd = int(window.winfo_id())
        if client_hwnd <= 0:
            return []
        user32.IsWindowVisible.argtypes = (wintypes.HWND,)
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = ctypes.c_ssize_t
        if not user32.IsWindowVisible(wintypes.HWND(client_hwnd)):
            return []
        user32.SendMessageW(wintypes.HWND(client_hwnd), _WM_SETREDRAW, 0, 0)
        return [client_hwnd]
    except Exception:
        return []


def _thaw_win32_child_redraw(hwnds: Sequence[int]) -> bool:
    """Restore Win32 ``WM_SETREDRAW(TRUE)`` on the exact child HWNDs frozen earlier."""
    if sys.platform != "win32" or not hwnds:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.IsWindow.argtypes = (wintypes.HWND,)
        user32.IsWindow.restype = wintypes.BOOL
        user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = ctypes.c_ssize_t
        # Thaw deepest descendants before parent containers so the container
        # never exposes unfrozen/frozen mismatches.
        for h in reversed(hwnds):
            if h > 0 and user32.IsWindow(wintypes.HWND(h)):
                user32.SendMessageW(wintypes.HWND(h), _WM_SETREDRAW, 1, 0)
        return True
    except Exception:
        return False


def _set_win32_redraw(window, enabled: bool) -> bool:
    """Toggle Win32 ``WM_SETREDRAW`` on ``window`` for flicker-free atomic swaps."""
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = _resolve_win32_frame_hwnd(window, user32)
        if hwnd <= 0:
            return False
        user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.SendMessageW(wintypes.HWND(hwnd), _WM_SETREDRAW, 1 if enabled else 0, 0)
        return True
    except Exception:
        return False


def _lift_all_rounded_cards(root_widget, *, redraw_cards: bool = False) -> None:
    """Recursively keep every RoundedCard's body strictly above its background Canvas."""
    if root_widget is None:
        return
    try:
        if not root_widget.winfo_exists():
            return
    except Exception:
        return
    stack = [root_widget]
    while stack:
        w = stack.pop()
        try:
            if not w.winfo_exists():
                continue
        except Exception:
            continue
        bg_canvas = getattr(w, "_bg_canvas", None)
        body = getattr(w, "body", None)
        if bg_canvas is not None and body is not None:
            try:
                if redraw_cards and callable(getattr(w, "_redraw", None)):
                    w._redraw(force=True, allow_pil=True)
                if bg_canvas.winfo_exists():
                    bg_canvas.lower()
                if body.winfo_exists():
                    body.lift()
            except Exception:
                pass
        try:
            stack.extend(w.winfo_children())
        except Exception:
            pass


def _redraw_win32_window_tree(window, *, erase: bool = False, include_frame: bool = False) -> bool:
    """Force ONE clean Win32 repaint across the outer frame and all TkChild descendants.

    Defaults to ``erase=False`` so child backgrounds are not blanked before
    painting (eliminating white/black reload flashes).
    """
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = _resolve_win32_frame_hwnd(window, user32)
        if hwnd <= 0:
            return False
        user32.RedrawWindow.argtypes = (wintypes.HWND, ctypes.c_void_p, wintypes.HRGN, wintypes.UINT)
        user32.RedrawWindow.restype = wintypes.BOOL
        flags_root = _RDW_INVALIDATE | _RDW_ALLCHILDREN | _RDW_UPDATENOW
        if erase:
            flags_root |= _RDW_ERASE
        else:
            flags_root |= _RDW_NOERASE
        if include_frame:
            flags_root |= _RDW_FRAME
        return bool(user32.RedrawWindow(wintypes.HWND(hwnd), None, None, flags_root))
    except Exception:
        return False


if sys.platform == "win32":
    class _NCCALCSIZE_PARAMS(ctypes.Structure):
        _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.c_void_p)]

    _WNDPROC_TYPE = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
    )
else:
    _NCCALCSIZE_PARAMS = None
    _WNDPROC_TYPE = None

_FRAMELESS_WNDPROC_HOOKS: dict[int, tuple[Any, int]] = {}
_FRAMELESS_SESSION_END_CALLBACKS: dict[int, Callable[[], None]] = {}


def _uninstall_win32_frameless_chrome(window) -> None:
    """Restore original Win32 WndProc before destroying a frameless Tk window."""
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = _resolve_win32_frame_hwnd(window, user32)
        _FRAMELESS_SESSION_END_CALLBACKS.pop(hwnd, None)
        entry = _FRAMELESS_WNDPROC_HOOKS.pop(hwnd, None)
        if hwnd > 0 and entry is not None:
            _cb, prev_proc = entry
            set_ptr = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
            set_ptr.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
            set_ptr.restype = ctypes.c_ssize_t
            set_ptr(wintypes.HWND(hwnd), _GWLP_WNDPROC, prev_proc)
    except Exception:
        pass


def _apply_win32_frameless_chrome(
    window,
    *,
    on_session_end: Callable[[], None] | None = None,
) -> bool:
    """Remove native OS caption height while keeping Win11 DWM chrome, resize, Taskbar & rounded corners.

    Keeping ``WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX | WS_THICKFRAME`` and
    returning ``0`` from ``WM_NCCALCSIZE`` (with ``rgrc[0].top`` preserved at
    ``orig_top``) eliminates the ~7px Windows 11 pale silver/gray non-client
    top strip while preserving native rounded corners, drop shadow, Aero Snap,
    and clean DWM composition across minimize/hide restore cycles.
    """
    if sys.platform != "win32":
        return False
    try:
        window.update_idletasks()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        get_ptr = getattr(user32, "GetWindowLongPtrW", None) or user32.GetWindowLongW
        set_ptr = getattr(user32, "SetWindowLongPtrW", None) or user32.SetWindowLongW
        get_ptr.argtypes = (wintypes.HWND, ctypes.c_int)
        get_ptr.restype = ctypes.c_ssize_t
        set_ptr.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
        set_ptr.restype = ctypes.c_ssize_t
        user32.CallWindowProcW.argtypes = (
            ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
        )
        user32.CallWindowProcW.restype = ctypes.c_ssize_t
        user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        )
        user32.SetWindowPos.restype = wintypes.BOOL
        hwnd = _resolve_win32_frame_hwnd(window, user32)
        if hwnd <= 0:
            return False
        cur = int(get_ptr(wintypes.HWND(hwnd), _GWL_STYLE))
        nxt = cur | _WS_CAPTION | _WS_SYSMENU | _WS_MINIMIZEBOX | _WS_THICKFRAME
        style_changed = nxt != cur
        if style_changed:
            set_ptr(wintypes.HWND(hwnd), _GWL_STYLE, nxt)

        if on_session_end is not None:
            _FRAMELESS_SESSION_END_CALLBACKS[hwnd] = on_session_end
        hook_installed = hwnd in _FRAMELESS_WNDPROC_HOOKS
        newly_installed = False
        if not hook_installed and _WNDPROC_TYPE is not None and _NCCALCSIZE_PARAMS is not None:
            call_prev = user32.CallWindowProcW
            is_zoomed = getattr(user32, "IsZoomed", None)
            if is_zoomed is not None:
                is_zoomed.argtypes = (wintypes.HWND,)
                is_zoomed.restype = wintypes.BOOL
            get_win_rect = user32.GetWindowRect
            get_win_rect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
            get_win_rect.restype = wintypes.BOOL
            get_dpi_fn = getattr(user32, "GetDpiForWindow", None)
            if get_dpi_fn is not None:
                get_dpi_fn.argtypes = (wintypes.HWND,)
                get_dpi_fn.restype = wintypes.UINT
            _WM_NCHITTEST = 0x0084
            _HTNOWHERE = 0
            _HTLEFT = 10
            _HTRIGHT = 11
            _HTTOP = 12
            _HTTOPLEFT = 13
            _HTTOPRIGHT = 14
            _HTBOTTOM = 15
            _HTBOTTOMLEFT = 16
            _HTBOTTOMRIGHT = 17
            prev_box = [0]

            def _frameless_wndproc(h, msg, wp, lp):
                prev = prev_box[0]
                if msg == _WM_NCCALCSIZE and wp:
                    if is_zoomed is not None and is_zoomed(h):
                        params_ptr = ctypes.cast(lp, ctypes.POINTER(_NCCALCSIZE_PARAMS))
                        orig_top = int(params_ptr.contents.rgrc[0].top)
                        call_prev(prev, h, msg, wp, lp)
                        params_ptr.contents.rgrc[0].top = orig_top
                        return 0
                    # Non-maximized: preserve exact rgrc[0] on ALL 4 sides so DWM
                    # creates 0px invisible outer ghost resize border outside the frame.
                    return 0
                if msg == _WM_NCHITTEST:
                    if is_zoomed is not None and is_zoomed(h):
                        return call_prev(prev, h, msg, wp, lp)
                    rc = wintypes.RECT()
                    if get_win_rect(h, ctypes.byref(rc)):
                        sx = ctypes.c_short(int(lp) & 0xFFFF).value
                        sy = ctypes.c_short((int(lp) >> 16) & 0xFFFF).value
                        if sx < rc.left or sx >= rc.right or sy < rc.top or sy >= rc.bottom:
                            return _HTNOWHERE
                        dpi = int(get_dpi_fn(h)) if get_dpi_fn is not None else 96
                        if dpi < 72 or dpi > 480:
                            dpi = 96
                        border = max(5, round(5.0 * dpi / 96.0))
                        top_border = max(4, round(4.0 * dpi / 96.0))
                        on_left = sx < rc.left + border
                        on_right = sx >= rc.right - border
                        on_top = sy < rc.top + top_border
                        on_bottom = sy >= rc.bottom - border
                        if on_top and on_left:
                            return _HTTOPLEFT
                        if on_top and on_right:
                            return _HTTOPRIGHT
                        if on_bottom and on_left:
                            return _HTBOTTOMLEFT
                        if on_bottom and on_right:
                            return _HTBOTTOMRIGHT
                        if on_left:
                            return _HTLEFT
                        if on_right:
                            return _HTRIGHT
                        if on_top:
                            return _HTTOP
                        if on_bottom:
                            return _HTBOTTOM
                    return call_prev(prev, h, msg, wp, lp)
                if msg == _WM_QUERYENDSESSION:
                    cb_end = _FRAMELESS_SESSION_END_CALLBACKS.get(int(h))
                    if callable(cb_end):
                        try:
                            cb_end()
                        except Exception:
                            pass
                    return 1
                if msg == _WM_ENDSESSION:
                    if wp:
                        cb_end = _FRAMELESS_SESSION_END_CALLBACKS.get(int(h))
                        if callable(cb_end):
                            try:
                                cb_end()
                            except Exception:
                                pass
                    return 0
                if msg == _WM_ERASEBKGND:
                    return 1
                if msg == _WM_NCDESTROY:
                    _FRAMELESS_SESSION_END_CALLBACKS.pop(int(h), None)
                    _FRAMELESS_WNDPROC_HOOKS.pop(int(h), None)
                    try:
                        set_ptr(h, _GWLP_WNDPROC, prev)
                    except Exception:
                        pass
                    return call_prev(prev, h, msg, wp, lp)
                return call_prev(prev, h, msg, wp, lp)

            cb = _WNDPROC_TYPE(_frameless_wndproc)
            cb_addr = ctypes.cast(cb, ctypes.c_void_p).value
            prev_proc = int(set_ptr(wintypes.HWND(hwnd), _GWLP_WNDPROC, cb_addr))
            prev_box[0] = prev_proc
            _FRAMELESS_WNDPROC_HOOKS[hwnd] = (cb, prev_proc)
            newly_installed = True

        if style_changed or newly_installed:
            user32.SetWindowPos(
                wintypes.HWND(hwnd), None, 0, 0, 0, 0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
            )
        return True
    except Exception:
        return False


def _hex_to_colorref(color_hex: str | None) -> ctypes.c_uint32 | None:
    """Convert ``#RRGGBB`` into a Win32 ``COLORREF`` (``0x00BBGGRR``)."""
    if not color_hex:
        return None
    raw = str(color_hex).strip().lstrip("#")
    if len(raw) != 6:
        return None
    try:
        red, green, blue = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return None
    return ctypes.c_uint32(red | (green << 8) | (blue << 16))


def _apply_win32_dark_titlebar(
    window,
    is_dark: bool,
    border_hex: str | None = None,
    *,
    caption_hex: str | None = None,
    text_hex: str | None = None,
    flush: bool = True,
) -> None:
    """Sync Win11 DWM chrome (dark mode, rounded corners, border, caption & text color).

    Setting ``DWMWA_CAPTION_COLOR`` (35) to ``header_bg`` eliminates the ~6px
    Windows 11 accent-color strip that DWM otherwise paints across the top
    non-client frame of ``WS_THICKFRAME & ~WS_CAPTION`` frameless windows, and
    also styles native dialog titlebars without harsh Windows accent colors.
    """
    if sys.platform != "win32":
        return
    try:
        if flush:
            window.update_idletasks()
        hwnd = _resolve_win32_frame_hwnd(window)
        if not hwnd:
            return
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        fn = getattr(dwmapi, "DwmSetWindowAttribute", None)
        if fn is None:
            return
        fn.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        fn.restype = ctypes.c_long
        val = ctypes.c_int(1 if is_dark else 0)
        for attr in (_DWMWA_USE_IMMERSIVE_DARK_MODE, _DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
            res = fn(
                wintypes.HWND(hwnd),
                wintypes.DWORD(attr),
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
            if res == 0:
                break
        corner_pref = ctypes.c_int(_DWMWCP_ROUND)
        fn(
            wintypes.HWND(hwnd),
            wintypes.DWORD(_DWMWA_WINDOW_CORNER_PREFERENCE),
            ctypes.byref(corner_pref),
            ctypes.sizeof(corner_pref),
        )
        border_ref = _hex_to_colorref(border_hex)
        if border_ref is not None:
            fn(
                wintypes.HWND(hwnd),
                wintypes.DWORD(_DWMWA_BORDER_COLOR),
                ctypes.byref(border_ref),
                ctypes.sizeof(border_ref),
            )
        caption_ref = _hex_to_colorref(caption_hex)
        if caption_ref is not None:
            fn(
                wintypes.HWND(hwnd),
                wintypes.DWORD(_DWMWA_CAPTION_COLOR),
                ctypes.byref(caption_ref),
                ctypes.sizeof(caption_ref),
            )
        text_ref = _hex_to_colorref(text_hex)
        if text_ref is not None:
            fn(
                wintypes.HWND(hwnd),
                wintypes.DWORD(_DWMWA_TEXT_COLOR),
                ctypes.byref(text_ref),
                ctypes.sizeof(text_ref),
            )
    except Exception:
        pass


def _apply_win32_dialog_chrome(window, *, hide_minmax: bool = True) -> None:
    """Strip maximize/minimize boxes from fixed native dialogs while keeping close X."""
    if sys.platform != "win32" or not hide_minmax:
        return
    try:
        window.update_idletasks()
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = _resolve_win32_frame_hwnd(window, user32=user32)
        if not hwnd:
            return
        user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_long)
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        )
        user32.SetWindowPos.restype = wintypes.BOOL
        style = int(user32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_STYLE))
        new_style = (style & ~(_WS_MAXIMIZEBOX | _WS_MINIMIZEBOX)) | _WS_SYSMENU
        if new_style != style:
            user32.SetWindowLongW(wintypes.HWND(hwnd), _GWL_STYLE, new_style)
            user32.SetWindowPos(
                wintypes.HWND(hwnd),
                None,
                0,
                0,
                0,
                0,
                _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED,
            )
    except Exception:
        pass


def _hex_to_rgba(color_hex: str, alpha: int = 255) -> tuple[int, int, int, int]:
    raw = str(color_hex or "#000000").strip().lstrip("#")
    if len(raw) != 6:
        return (255, 255, 255, max(0, min(255, int(alpha))))
    return (
        int(raw[0:2], 16),
        int(raw[2:4], 16),
        int(raw[4:6], 16),
        max(0, min(255, int(alpha))),
    )


def _draw_round_stroke_polyline(
    draw,
    pts: Sequence[tuple[float, float]],
    stroke_w: float,
    fill_rgba: tuple[int, int, int, int],
) -> None:
    """Draw an anti-aliased rounded-cap/rounded-join stroke on a supersampled PIL canvas."""
    if len(pts) < 2:
        return
    r = stroke_w / 2.0
    w_int = max(1, int(round(stroke_w)))
    for i in range(len(pts) - 1):
        x1, y1 = pts[i]
        x2, y2 = pts[i + 1]
        draw.line((x1, y1, x2, y2), fill=fill_rgba, width=w_int)
    for x, y in pts:
        draw.ellipse((x - r, y - r, x + r, y + r), fill=fill_rgba)


def _render_shell_vector_icon_rgba(
    kind: str,
    size_px: int,
    color_hex: str,
    *,
    scale: int = 4,
):
    """Render a crisp 4x-supersampled PIL RGBA vector icon on a 24x24 viewBox."""
    if not pil_available() or size_px <= 2:
        return None
    from PIL import Image, ImageDraw

    s = max(2, int(scale))
    side = size_px * s
    u = side / 24.0
    rgba = _hex_to_rgba(color_hex, 255)
    img = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if kind == "minimize":
        _draw_round_stroke_polyline(
            draw,
            [(4.5 * u, 12.0 * u), (19.5 * u, 12.0 * u)],
            2.3 * u,
            rgba,
        )
    elif kind == "close":
        _draw_round_stroke_polyline(
            draw,
            [(5.5 * u, 5.5 * u), (18.5 * u, 18.5 * u)],
            2.3 * u,
            rgba,
        )
        _draw_round_stroke_polyline(
            draw,
            [(18.5 * u, 5.5 * u), (5.5 * u, 18.5 * u)],
            2.3 * u,
            rgba,
        )
    elif kind == "nav_history":
        # Clean HoYoPlay / Lucide history clock: smooth 305-deg ring + subtle
        # counterclockwise arrow at top-left + crisp clock hands.
        cx, cy = 12.3 * u, 12.0 * u
        radius = 8.1 * u
        stroke = 2.05 * u
        arc_pts: list[tuple[float, float]] = []
        # Sweep clockwise from 205 deg (left-upper) around 360 -> 0 -> 148 deg
        steps = 64
        start_deg = 212.0
        sweep_deg = 308.0
        for i in range(steps + 1):
            ang = math.radians(start_deg + sweep_deg * (i / steps))
            arc_pts.append((cx + radius * math.cos(ang), cy + radius * math.sin(ang)))
        _draw_round_stroke_polyline(draw, arc_pts, stroke, rgba)
        # Arrowhead anchored at the start of the arc (top-left)
        ax, ay = arc_pts[0]
        _draw_round_stroke_polyline(
            draw,
            [(ax - 0.3 * u, ay - 3.3 * u), (ax, ay), (ax + 3.4 * u, ay + 0.5 * u)],
            2.0 * u,
            rgba,
        )
        # Clock hands (12 o'clock and ~4 o'clock)
        _draw_round_stroke_polyline(
            draw,
            [(cx, cy - 4.4 * u), (cx, cy), (cx + 3.4 * u, cy + 2.0 * u)],
            2.0 * u,
            rgba,
        )
    elif kind == "nav_profile":
        # Clean modern person / account silhouette: circular head + smooth shoulder arch.
        stroke = 2.1 * u
        hx, hy, hr = 12.0 * u, 7.6 * u, 3.7 * u
        head_pts: list[tuple[float, float]] = []
        for i in range(49):
            ang = math.radians(i * (360.0 / 48.0))
            head_pts.append((hx + hr * math.cos(ang), hy + hr * math.sin(ang)))
        _draw_round_stroke_polyline(draw, head_pts, stroke, rgba)
        # Smooth shoulder dome arch from left to right
        sh_pts: list[tuple[float, float]] = []
        sx, sy = 12.0 * u, 20.1 * u
        rx, ry = 7.4 * u, 5.6 * u
        for i in range(33):
            ang = math.radians(188.0 + 164.0 * (i / 32.0))
            sh_pts.append((sx + rx * math.cos(ang), sy + ry * math.sin(ang)))
        _draw_round_stroke_polyline(draw, sh_pts, stroke, rgba)
    elif kind == "nav_settings":
        # Precision-computed 8-tooth geometric gear with crisp inner bore.
        cx, cy = 12.0 * u, 12.0 * u
        r_root = 6.7 * u
        r_tip = 9.35 * u
        poly: list[tuple[float, float]] = []
        teeth = 8
        step = 360.0 / teeth
        for k in range(teeth):
            base = k * step - 90.0
            for deg_off, rad in (
                (-14.5, r_root),
                (-8.5, r_tip),
                (8.5, r_tip),
                (14.5, r_root),
            ):
                ang = math.radians(base + deg_off)
                poly.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        draw.polygon(poly, fill=rgba)
        # Smooth circular shoulder connecting the tooth roots cleanly
        draw.ellipse((cx - r_root, cy - r_root, cx + r_root, cy + r_root), fill=rgba)
        # Punch crisp center hole cleanly to alpha=0
        r_hole = 3.35 * u
        hole_mask = Image.new("L", (side, side), 255)
        hole_draw = ImageDraw.Draw(hole_mask)
        hole_draw.ellipse((cx - r_hole, cy - r_hole, cx + r_hole, cy + r_hole), fill=0)
        alpha_band = img.getchannel("A")
        from PIL import ImageChops

        img.putalpha(ImageChops.multiply(alpha_band, hole_mask))
    elif kind == "nav_orders":
        # Clean HoYoPlay / Lucide clipboard checklist icon for Orders tab.
        stroke = 1.95 * u
        draw.rounded_rectangle(
            (5.2 * u, 4.6 * u, 18.8 * u, 20.6 * u),
            radius=max(2, round(2.4 * u)),
            outline=rgba,
            width=max(1, round(stroke)),
        )
        draw.rounded_rectangle(
            (8.6 * u, 2.8 * u, 15.4 * u, 6.2 * u),
            radius=max(1, round(1.3 * u)),
            fill=rgba,
        )
        for ry in (9.6, 13.0, 16.4):
            _draw_round_stroke_polyline(
                draw,
                [(8.3 * u, ry * u), (9.3 * u, ry * u)],
                2.0 * u,
                rgba,
            )
            _draw_round_stroke_polyline(
                draw,
                [(11.4 * u, ry * u), (15.8 * u, ry * u)],
                1.85 * u,
                rgba,
            )

    return img.resize((size_px, size_px), Image.Resampling.LANCZOS)


def _render_window_chrome_btn_photo(
    master,
    kind: str,
    width: int,
    height: int,
    *,
    bg_hex: str,
    tile_fill: str | None,
    icon_hex: str,
    radius: int = 7,
):
    """Render a HoYoPlay window control button (minimize/close) at 2x/4x supersampling."""
    if not pil_available() or width <= 2 or height <= 2:
        return None
    try:
        from PIL import Image, ImageDraw, ImageTk

        s = 2
        w2, h2 = width * s, height * s
        base = Image.new("RGBA", (w2, h2), _hex_to_rgba(bg_hex, 255))
        if tile_fill:
            draw = ImageDraw.Draw(base)
            draw.rounded_rectangle(
                (0, 0, w2 - 1, h2 - 1),
                radius=min(radius * s, w2 // 2, h2 // 2),
                fill=_hex_to_rgba(tile_fill, 255),
            )
        icon_size = 13 * s
        icon_img = _render_shell_vector_icon_rgba(kind, icon_size, icon_hex, scale=2)
        if icon_img is not None:
            ox = (w2 - icon_img.width) // 2
            oy = (h2 - icon_img.height) // 2
            base.alpha_composite(icon_img, (ox, oy))
        out = base.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(out, master=master)
    except Exception:
        return None


def _render_nav_rail_tile_photo(
    master,
    kind: str,
    width: int,
    height: int,
    *,
    bg_hex: str,
    tile_fill: str | None,
    tile_border: str | None,
    icon_hex: str,
    indicator_hex: str | None,
    badge_hex: str | None,
):
    """Render one complete HoYoPlay Left Rail tile (indicator + rounded tile + 4x icon)."""
    if not pil_available() or width <= 2 or height <= 2:
        return None
    try:
        from PIL import Image, ImageDraw, ImageTk

        s = 2
        w2, h2 = width * s, height * s
        base = Image.new("RGBA", (w2, h2), _hex_to_rgba(bg_hex, 255))
        draw = ImageDraw.Draw(base)

        # Rounded 42x42 icon tile centered inside the 64x48 rail slot
        tile_side = min(42, width - 16, height - 6) * s
        tx1 = (w2 - tile_side) // 2
        ty1 = (h2 - tile_side) // 2
        tx2 = tx1 + tile_side - 1
        ty2 = ty1 + tile_side - 1
        if tile_fill:
            draw.rounded_rectangle(
                (tx1, ty1, tx2, ty2),
                radius=11 * s,
                fill=_hex_to_rgba(tile_fill, 255),
                outline=_hex_to_rgba(tile_border, 255) if tile_border else None,
                width=s if tile_border else 0,
            )

        # Honey-gold active vertical indicator pill anchored cleanly on the left edge
        if indicator_hex:
            bar_w = 3 * s
            bar_h = 20 * s
            bx1 = 3 * s
            by1 = (h2 - bar_h) // 2
            draw.rounded_rectangle(
                (bx1, by1, bx1 + bar_w, by1 + bar_h),
                radius=bar_w // 2,
                fill=_hex_to_rgba(indicator_hex, 255),
            )

        # 22px crisp vector glyph rendered at 4x (2x canvas * 2x icon scale)
        icon_img = _render_shell_vector_icon_rgba(kind, 22 * s, icon_hex, scale=2)
        if icon_img is not None:
            ox = (w2 - icon_img.width) // 2
            oy = (h2 - icon_img.height) // 2
            base.alpha_composite(icon_img, (ox, oy))

        # Optional red update notification dot on top-right of tile
        if badge_hex:
            dx = tx2 - 7 * s
            dy = ty1 + 7 * s
            r_ring = 5 * s
            r_dot = 3.5 * s
            ring_bg = tile_fill or bg_hex
            draw.ellipse((dx - r_ring, dy - r_ring, dx + r_ring, dy + r_ring), fill=_hex_to_rgba(ring_bg, 255))
            draw.ellipse((dx - r_dot, dy - r_dot, dx + r_dot, dy + r_dot), fill=_hex_to_rgba(badge_hex, 255))

        out = base.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(out, master=master)
    except Exception:
        return None


def _render_live_status_pill_photo(
    master,
    width: int,
    height: int,
    *,
    bg_hex: str,
    fill_hex: str,
    border_hex: str,
    dot_hex: str,
):
    """Render an anti-aliased status pill with a crisp circular status dot & subtle halo."""
    if not pil_available() or width <= 2 or height <= 2:
        return None
    try:
        from PIL import Image, ImageDraw, ImageTk

        s = 2
        w2, h2 = width * s, height * s
        base = Image.new("RGBA", (w2, h2), _hex_to_rgba(bg_hex, 255))
        draw = ImageDraw.Draw(base)
        draw.rounded_rectangle(
            (0, 0, w2 - 1, h2 - 1),
            radius=h2 // 2,
            fill=_hex_to_rgba(fill_hex, 255),
            outline=_hex_to_rgba(border_hex, 255),
            width=s,
        )
        # Soft halo + sharp circular dot
        cx = 15 * s
        cy = h2 // 2
        overlay = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)
        r_halo = int(round(6.2 * s))
        r_dot = int(round(3.8 * s))
        odraw.ellipse((cx - r_halo, cy - r_halo, cx + r_halo, cy + r_halo), fill=_hex_to_rgba(dot_hex, 58))
        odraw.ellipse((cx - r_dot, cy - r_dot, cx + r_dot, cy + r_dot), fill=_hex_to_rgba(dot_hex, 255))
        base.alpha_composite(overlay)
        out = base.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(out, master=master)
    except Exception:
        return None


def _render_rounded_photo(
    master,
    width: int,
    height: int,
    radius: int,
    *,
    fill: str,
    outline: str | None,
    bg_fill: str,
    outline_width: int = 1,
):
    """Render an anti-aliased supersampled rounded rectangle onto ``bg_fill``."""
    if not pil_available() or width <= 2 or height <= 2:
        return None
    try:
        from PIL import Image, ImageDraw, ImageTk

        s = 4 if (width <= 560 and height <= 420) else 2
        w2, h2 = width * s, height * s
        r2 = min(radius * s, w2 // 2, h2 // 2)
        base = Image.new("RGBA", (w2, h2), bg_fill)
        draw = ImageDraw.Draw(base)
        ow = max(1, outline_width * s) if outline else 0
        draw.rounded_rectangle(
            (0, 0, w2 - 1, h2 - 1),
            radius=r2,
            fill=fill,
            outline=outline if outline else None,
            width=ow,
        )
        out = base.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(out, master=master)
    except Exception:
        return None


def _render_button_lead_icon_photo(widget, kind: str, fg_hex: str, *, size_px: int = 15):
    """Render a crisp 4x-supersampled antialiased PIL icon for CozyCapsuleButton."""
    try:
        from PIL import Image, ImageDraw, ImageTk
    except Exception:
        return None
    s_hex = str(fg_hex or "").strip().lstrip("#")
    if len(s_hex) == 6:
        try:
            r, g, b = int(s_hex[0:2], 16), int(s_hex[2:4], 16), int(s_hex[4:6], 16)
        except ValueError:
            r, g, b = (240, 246, 252)
    else:
        r, g, b = (240, 246, 252)
    sz = max(12, int(size_px))
    s = 4
    w = h = sz * s
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    col = (r, g, b, 255)
    clr = (0, 0, 0, 0)

    def _p(nx: float, ny: float) -> tuple[float, float]:
        return (nx * w, ny * h)

    if kind == "github":
        # Crisp GitHub Invertocat (circle badge with carved Octocat silhouette)
        pad = 0.04
        d.ellipse((_p(pad, pad), _p(1.0 - pad, 1.0 - pad)), fill=col)
        # Carve classic Octocat head, ears, cheeks, shoulders, and left tentacle
        # Head dome
        d.ellipse((_p(0.24, 0.27), _p(0.76, 0.69)), fill=clr)
        # Left & right cat ears
        d.polygon([_p(0.29, 0.40), _p(0.27, 0.19), _p(0.43, 0.30)], fill=clr)
        d.polygon([_p(0.71, 0.40), _p(0.73, 0.19), _p(0.57, 0.30)], fill=clr)
        # Body / torso reaching bottom edge
        d.rounded_rectangle((_p(0.36, 0.62), _p(0.64, 1.00)), radius=round(0.10 * w), fill=clr)
        # Left curling tail/arm cutout
        d.line(
            [_p(0.38, 0.78), _p(0.29, 0.78), _p(0.24, 0.72), _p(0.19, 0.69)],
            fill=clr,
            width=max(2, round(0.075 * w)),
            joint="curve",
        )
        # Subtle chin bridge so head merges naturally into shoulders
        d.rectangle((_p(0.38, 0.60), _p(0.62, 0.72)), fill=clr)
    elif kind == "releases":
        # Crisp angled release tag icon with circular hole
        poly = [
            _p(0.14, 0.14),
            _p(0.54, 0.14),
            _p(0.88, 0.48),
            _p(0.52, 0.86),
            _p(0.14, 0.48),
        ]
        d.polygon(poly, fill=col)
        d.ellipse((_p(0.26, 0.26), _p(0.41, 0.41)), fill=clr)
        # Tag outline crispness via soft bottom-right highlight line
        d.line([_p(0.47, 0.56), _p(0.63, 0.40)], fill=clr, width=max(2, round(0.055 * w)))
    elif kind == "bug":
        # Crisp beetle / bug icon (head, body, center seam, antennae, 6 legs)
        lw = max(2, round(0.068 * w))
        # Head
        d.ellipse((_p(0.37, 0.17), _p(0.63, 0.37)), fill=col)
        # Antennae
        d.line([_p(0.44, 0.21), _p(0.33, 0.08)], fill=col, width=lw)
        d.line([_p(0.56, 0.21), _p(0.67, 0.08)], fill=col, width=lw)
        # Thorax + abdomen
        d.ellipse((_p(0.28, 0.31), _p(0.72, 0.87)), fill=col)
        # Subtle wing split line
        d.line([_p(0.50, 0.42), _p(0.50, 0.84)], fill=clr, width=max(2, round(0.05 * w)))
        d.line([_p(0.32, 0.41), _p(0.68, 0.41)], fill=clr, width=max(2, round(0.05 * w)))
        # 6 crisp legs (3 left, 3 right)
        for y_in, y_out in ((0.44, 0.36), (0.58, 0.58), (0.72, 0.82)):
            d.line([_p(0.30, y_in), _p(0.11, y_out)], fill=col, width=lw)
            d.line([_p(0.70, y_in), _p(0.89, y_out)], fill=col, width=lw)
    elif kind == "download":
        # Crisp downward arrow + tray bar for 1-click update notification button
        lw = max(2, round(0.105 * w))
        # Vertical shaft
        d.line([_p(0.50, 0.14), _p(0.50, 0.62)], fill=col, width=lw)
        # Arrow head
        d.polygon(
            [_p(0.25, 0.44), _p(0.75, 0.44), _p(0.50, 0.72)],
            fill=col,
        )
        # Bottom tray line with subtle side lips
        d.line(
            [_p(0.18, 0.72), _p(0.18, 0.85), _p(0.82, 0.85), _p(0.82, 0.72)],
            fill=col,
            width=lw,
            joint="curve",
        )
    elif kind == "feedback":
        # Crisp lightbulb idea icon (bulb dome, neck, screw base, subtle spark rays)
        lw = max(2, round(0.08 * w))
        # Bulb globe
        d.ellipse((_p(0.24, 0.14), _p(0.76, 0.64)), fill=col)
        # Inner filament cutout for crisp silhouette
        d.ellipse((_p(0.38, 0.27), _p(0.62, 0.50)), fill=clr)
        # Neck tapering into screw base
        d.polygon([_p(0.35, 0.56), _p(0.65, 0.56), _p(0.60, 0.73), _p(0.40, 0.73)], fill=col)
        # Screw base bars
        d.line([_p(0.39, 0.78), _p(0.61, 0.78)], fill=col, width=lw)
        d.line([_p(0.43, 0.88), _p(0.57, 0.88)], fill=col, width=lw)
        # Top & side sparkle rays
        rlw = max(2, round(0.065 * w))
        d.line([_p(0.50, 0.03), _p(0.50, 0.10)], fill=col, width=rlw)
        d.line([_p(0.10, 0.36), _p(0.18, 0.38)], fill=col, width=rlw)
        d.line([_p(0.90, 0.36), _p(0.82, 0.38)], fill=col, width=rlw)
    elif kind == "heart":
        # Crisp symmetric heart icon for Donate / Support button
        d.ellipse((_p(0.12, 0.18), _p(0.52, 0.58)), fill=col)
        d.ellipse((_p(0.48, 0.18), _p(0.88, 0.58)), fill=col)
        d.polygon(
            [_p(0.14, 0.44), _p(0.86, 0.44), _p(0.50, 0.86)],
            fill=col,
        )
    else:
        return None

    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
    out = img.resize((sz, sz), resampling)
    return ImageTk.PhotoImage(out, master=widget)


def _draw_canvas_rounded_box(
    canvas,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    *,
    fill: str,
    outline: str = "",
    width: float = 1.0,
) -> None:
    """Fallback pure-Tk Canvas rounded rectangle when Pillow is absent."""
    r = max(1.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    pts = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    canvas.create_polygon(pts, smooth=True, fill=fill, outline=outline, width=width if outline else 0)


def _measure_text_px(widget, text: str, family: str, size: int, *, bold: bool = False) -> int:
    """Measure exact pixel width of ``text`` at the active Windows DPI."""
    if not text:
        return 0
    try:
        import tkinter.font as tkfont

        f = tkfont.Font(root=widget, family=family, size=size, weight="bold" if bold else "normal")
        return int(f.measure(text))
    except Exception:
        return int(round(len(text) * (size * 0.95)))


def _elide_text_px(
    widget,
    text: str,
    family: str,
    size: int,
    max_px: int,
    *,
    bold: bool = False,
) -> str:
    """Truncate ``text`` cleanly with ``…`` so its rendered width stays ``<= max_px``."""
    if not text or max_px <= 0:
        return ""
    if _measure_text_px(widget, text, family, size, bold=bold) <= max_px:
        return text
    ell = "…"
    lo, hi = 0, len(text)
    best = ell
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = text[:mid].rstrip() + ell
        if _measure_text_px(widget, cand, family, size, bold=bold) <= max_px:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _primary_monitor_work_area(window) -> tuple[int, int, int, int]:
    """Return ``(left, top, right, bottom)`` of the usable monitor work area."""
    sw = max(800, int(window.winfo_screenwidth()))
    sh = max(600, int(window.winfo_screenheight()))
    if sys.platform == "win32":
        try:
            rect = wintypes.RECT()
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            if user32.SystemParametersInfoW(_SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
                wa_w = int(rect.right - rect.left)
                wa_h = int(rect.bottom - rect.top)
                # Guard against coordinate-space mismatch when process is DPI-unaware vs physical work area
                if 640 <= wa_w <= sw + 64 and 480 <= wa_h <= sh + 64:
                    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        except Exception:
            pass
    return (0, 0, sw, max(540, sh - 44))


def _monitor_work_area_for_window(window) -> tuple[int, int, int, int]:
    """Return ``(left, top, right, bottom)`` work area for the monitor hosting ``window``.

    Multi-monitor and negative-coordinate safe via Win32 ``MonitorFromWindow`` /
    ``GetMonitorInfoW``; falls back cleanly to ``_primary_monitor_work_area``.
    """
    if sys.platform == "win32" and window is not None:
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            hwnd = _resolve_win32_frame_hwnd(window, user32)
            if hwnd > 0:
                class _MONITORINFO(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", wintypes.DWORD),
                        ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT),
                        ("dwFlags", wintypes.DWORD),
                    ]

                user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
                user32.MonitorFromWindow.restype = wintypes.HANDLE
                user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_MONITORINFO))
                user32.GetMonitorInfoW.restype = wintypes.BOOL
                hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)  # MONITOR_DEFAULTTONEAREST
                if hmon:
                    info = _MONITORINFO()
                    info.cbSize = ctypes.sizeof(_MONITORINFO)
                    if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                        rc = info.rcWork
                        wa_w = int(rc.right - rc.left)
                        wa_h = int(rc.bottom - rc.top)
                        if wa_w >= 480 and wa_h >= 360:
                            return (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
        except Exception:
            pass
    return _primary_monitor_work_area(window)


def _center_geometry_over_parent(
    dialog,
    parent,
    min_width: int,
    min_height: int,
    *,
    pad_w: int = 0,
    pad_h: int = 0,
) -> tuple[int, int, int, int]:
    """Compute ``(w, h, x, y)`` centered over ``parent`` and clamped to its monitor work area."""
    dialog.update_idletasks()
    wa_l, wa_t, wa_r, wa_b = _monitor_work_area_for_window(parent if parent is not None else dialog)
    max_w = max(280, (wa_r - wa_l) - 24)
    max_h = max(220, (wa_b - wa_t) - 24)
    dw = min(max_w, max(int(min_width), int(dialog.winfo_reqwidth()) + int(pad_w)))
    dh = min(max_h, max(int(min_height), int(dialog.winfo_reqheight()) + int(pad_h)))
    cx = wa_l + (wa_r - wa_l - dw) // 2
    cy = wa_t + (wa_b - wa_t - dh) // 2
    if parent is not None:
        try:
            if parent.winfo_exists() and parent.state() != "withdrawn":
                pw = int(parent.winfo_width())
                ph = int(parent.winfo_height())
                if pw > 1 and ph > 1:
                    cx = int(parent.winfo_rootx()) + (pw - dw) // 2
                    cy = int(parent.winfo_rooty()) + (ph - dh) // 2
        except Exception:
            pass
    margin = 8
    x = max(wa_l + margin, min(cx, wa_r - dw - margin))
    y = max(wa_t + margin, min(cy, wa_b - dh - margin))
    return (dw, dh, x, y)


def _create_icon_photo(
    master,
    icon_key: str,
    size_px: int,
    *,
    is_dark: bool,
    asset_root: Path | None,
):
    """Load a crisp bundled Petit Planet PNG icon or render a matching mini-sprite."""
    if not pil_available():
        return None
    try:
        from PIL import Image, ImageDraw, ImageTk

        if icon_key in ("stamina", "coins"):
            s = 2
            img = Image.new("RGBA", (size_px * s, size_px * s), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)
            _draw_cozy_sprite(
                img,
                draw,
                icon_key,
                size_px * s / 2.0,
                size_px * s / 2.0,
                size_px * s * 0.86,
                is_dark=is_dark,
                asset_root=asset_root,
            )
            final = img.resize((size_px, size_px), Image.Resampling.LANCZOS)
            return ImageTk.PhotoImage(final, master=master)

        if icon_key.startswith("entity:"):
            icon_path = resolve_entity_icon(
                asset_root,
                asset_key=icon_key.removeprefix("entity:"),
            )
        else:
            icon_path = resolve_status_category_icon(icon_key, asset_root)
        if icon_path is None:
            return None
        sprite = _load_cached_pil_icon(icon_path, size_px, normalize_bbox=True)
        if sprite is None:
            return None
        canvas_img = Image.new("RGBA", (size_px, size_px), (0, 0, 0, 0))
        ox = (size_px - sprite.width) // 2
        oy = (size_px - sprite.height) // 2
        canvas_img.alpha_composite(sprite, (ox, oy))
        return ImageTk.PhotoImage(canvas_img, master=master)
    except Exception:
        return None


def _build_ui_primitives(tk_mod):
    """Build pure-Tk custom widget classes bound cleanly to the active tkinter module."""

    def _resolve_live_parent_bg(widget, explicit_bg: str | None, fallback_bg: str) -> str:
        """Resolve an up-to-date parent background hex (never freezing a stale theme hex)."""
        if explicit_bg is not None:
            return explicit_bg
        try:
            master = getattr(widget, "master", None)
            if master is not None:
                mbg = str(master.cget("bg") or "").strip()
                if mbg.startswith("#") and len(mbg) in (4, 7):
                    return mbg
        except Exception:
            pass
        return fallback_bg

    class RoundedCard(tk_mod.Frame):
        """Elevated HoYoPlay x Petit Planet rounded container with crisp anti-aliased border."""

        def __init__(
            self,
            master,
            *,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            radius: int = 12,
            padx: int = 14,
            pady: int = 11,
            use_alt: bool = False,
        ) -> None:
            self._palette = palette
            self._parent_bg = parent_bg
            self._radius = radius
            self._use_alt = use_alt
            self._bg_photo = None
            self._last_size: tuple[int, int] = (0, 0)
            self._pil_redraw_job: str | None = None
            outer_bg = parent_bg or palette.window_bg
            super().__init__(master, bg=outer_bg, bd=0, highlightthickness=0)
            self._bg_canvas = tk_mod.Canvas(self, bg=outer_bg, bd=0, highlightthickness=0)
            self._bg_canvas.place(x=0, y=0, relwidth=1.0, relheight=1.0)
            fill = palette.card_alt if use_alt else palette.card_bg
            self.body = tk_mod.Frame(self, bg=fill, bd=0, highlightthickness=0)
            self.body.pack(fill="both", expand=True, padx=padx, pady=pady)
            tk_mod.Misc.lower(self._bg_canvas)
            tk_mod.Misc.lift(self.body)
            self.bind("<Configure>", self._on_resize)
            self.bind("<Destroy>", self._on_destroy)

        def _cancel_pil_redraw(self) -> None:
            job = self._pil_redraw_job
            self._pil_redraw_job = None
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass

        def _on_destroy(self, _event=None) -> None:
            self._cancel_pil_redraw()

        def _on_resize(self, _event=None) -> None:
            w = max(int(self.winfo_width()), 20)
            h = max(int(self.winfo_height()), 20)
            if (w, h) == self._last_size:
                return
            is_first_draw = self._last_size == (0, 0)
            self._redraw(force=True, allow_pil=is_first_draw)
            if not is_first_draw:
                self._cancel_pil_redraw()
                try:
                    self._pil_redraw_job = self.after(45, self._finish_pil_redraw)
                except Exception:
                    self._pil_redraw_job = None

        def _finish_pil_redraw(self) -> None:
            self._pil_redraw_job = None
            try:
                if self.winfo_exists():
                    self._redraw(force=True, allow_pil=True)
            except Exception:
                pass

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._cancel_pil_redraw()
            self._palette = palette
            outer_bg = _resolve_live_parent_bg(self, parent_bg, palette.window_bg)
            self._parent_bg = outer_bg
            fill = palette.card_alt if self._use_alt else palette.card_bg
            self.configure(bg=outer_bg)
            self._bg_canvas.configure(bg=outer_bg)
            self.body.configure(bg=fill)
            self._redraw(force=True, allow_pil=True)

        apply_theme = apply_palette

        def _redraw(self, *, force: bool = True, allow_pil: bool = True) -> None:
            w = max(int(self.winfo_width()), 20)
            h = max(int(self.winfo_height()), 20)
            if not force and (w, h) == self._last_size:
                return
            self._last_size = (w, h)
            p = self._palette
            outer_bg = self._parent_bg or p.window_bg
            fill = p.card_alt if self._use_alt else p.card_bg
            self._bg_canvas.delete("all")
            self._bg_photo = (
                _render_rounded_photo(
                    self, w, h, self._radius,
                    fill=fill, outline=p.card_border, bg_fill=outer_bg, outline_width=1,
                )
                if allow_pil
                else None
            )
            if self._bg_photo is not None:
                self._bg_canvas.create_image(0, 0, anchor="nw", image=self._bg_photo)
            else:
                _draw_canvas_rounded_box(
                    self._bg_canvas, 1, 1, w - 1, h - 1, self._radius,
                    fill=fill, outline=p.card_border, width=1.0,
                )
            try:
                tk_mod.Misc.lower(self._bg_canvas)
                tk_mod.Misc.lift(self.body)
            except Exception:
                pass

    class CozyCapsuleButton(tk_mod.Canvas):
        """Rounded HoYoPlay capsule button with zero white-box hover glare."""

        def __init__(
            self,
            master,
            *,
            text: str,
            command: Callable[[], None] | None = None,
            palette: ManagerPalette,
            variant: str = "secondary",
            parent_bg: str | None = None,
            height: int = 34,
            min_width: int = 84,
            padx: int = 16,
            radius: int | None = None,
            lead_icon: str | None = None,
            state: str = "normal",
            badge_dot: bool = False,
            font_size: int = 9,
            bold: bool | None = None,
        ) -> None:
            self._text = text
            self._command = command
            self._palette = palette
            self._variant = variant
            self._parent_bg = parent_bg
            self._height = height
            self._min_width = min_width
            self._padx = padx
            self._radius = radius if radius is not None else height // 2
            self._lead_icon = lead_icon
            self._state = "disabled" if str(state) == "disabled" else "normal"
            self._badge_dot = bool(badge_dot)
            self._font_size = font_size
            self._bold = (variant == "primary") if bold is None else bool(bold)
            self._hovered = False
            self._pressed = False
            self._focused = False
            self._photo = None
            self._photo_cache: dict[tuple[int, int, str, str | None, str], Any] = {}
            self._lead_icon_photo = None
            self._lead_icon_cache: dict[tuple[str, str, int], Any] = {}
            bg = parent_bg or palette.card_bg
            w = self._compute_width(master)
            self._last_size: tuple[int, int] = (w, height)
            super().__init__(
                master, width=w, height=height, bg=bg, bd=0, highlightthickness=0,
                takefocus=1 if self._state == "normal" else 0,
                cursor="hand2" if self._state == "normal" else "",
            )
            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<ButtonRelease-1>", self._on_release)
            self.bind("<FocusIn>", self._on_focus_in)
            self.bind("<FocusOut>", self._on_focus_out)
            self.bind("<space>", self._on_key_activate)
            self.bind("<Return>", self._on_key_activate)
            self.bind("<Configure>", self._on_configure)
            self._redraw()

        def _on_configure(self, event) -> None:
            size = (int(getattr(event, "width", 0)), int(getattr(event, "height", 0)))
            if size == self._last_size and self._photo is not None:
                return
            self._last_size = size
            self._redraw()

        def _compute_width(self, host=None) -> int:
            if not self._text and self._lead_icon:
                return max(self._min_width, self._height + 4)
            tw = _measure_text_px(
                host or self.master,
                self._text,
                self._palette.font_family,
                self._font_size,
                bold=self._bold,
            )
            icon_extra = 28 if self._lead_icon == "play" else (22 if self._lead_icon in ("github", "releases", "bug", "download", "feedback", "heart") else (18 if self._lead_icon else 0))
            dot_extra = 12 if self._badge_dot else 0
            est = tw + self._padx * 2 + icon_extra + dot_extra + 4
            return max(self._min_width, est)

        def cget(self, key: str):
            if key == "state":
                return self._state
            if key == "text":
                return self._text
            return super().cget(key)

        def configure(self, cnf=None, **kw):
            changed = False
            if "text" in kw:
                self._text = str(kw.pop("text"))
                changed = True
            if "state" in kw:
                self._state = "disabled" if str(kw.pop("state")) == "disabled" else "normal"
                if self._state == "disabled":
                    self._focused = False
                changed = True
            if "variant" in kw:
                self._variant = str(kw.pop("variant"))
                changed = True
            if "lead_icon" in kw:
                self._lead_icon = kw.pop("lead_icon")
                changed = True
            if "bold" in kw:
                self._bold = bool(kw.pop("bold"))
                changed = True
            if "style" in kw:
                # Backward-compatible mapping from ttk style names if ever called
                st = str(kw.pop("style"))
                self._variant = "primary" if "Accent" in st else "secondary"
                changed = True
            if "badge_dot" in kw:
                self._badge_dot = bool(kw.pop("badge_dot"))
                changed = True
            if "command" in kw:
                self._command = kw.pop("command")
            if kw or cnf:
                super().configure(cnf, **kw)
            if changed:
                super().configure(
                    width=self._compute_width(),
                    takefocus=1 if self._state == "normal" else 0,
                    cursor="hand2" if self._state == "normal" else "",
                )
                self._redraw()

        config = configure

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = bg
            self._photo_cache.clear()
            super().configure(bg=bg)
            self._redraw()

        apply_theme = apply_palette

        def _colors(self) -> tuple[str, str | None, str]:
            p = self._palette
            disabled = self._state == "disabled"
            if self._variant == "primary":
                if disabled:
                    return (p.pill_bg, p.card_border, p.muted)
                if self._pressed:
                    return (p.accent_gold_pressed, p.accent_gold_pressed, p.accent_gold_fg)
                if self._hovered:
                    return (p.accent_gold_hover, p.accent_gold_hover, p.accent_gold_fg)
                return (p.accent_gold, p.accent_gold, p.accent_gold_fg)
            if self._variant == "danger":
                if disabled:
                    return (p.pill_bg, p.card_border, p.muted)
                if self._pressed:
                    return ("#4B1E1E" if p.is_dark else "#F4C9C9", p.danger_border, p.danger_fg)
                if self._hovered:
                    return (p.danger_hover, p.danger_border, p.danger_fg)
                return (p.danger_bg, p.danger_border, p.danger_fg)
            if self._variant == "success":
                if disabled:
                    return (p.pill_bg, p.card_border, p.muted)
                if self._pressed:
                    return ("#1F3828" if p.is_dark else "#BFE6CD", p.status_green_border, p.status_green_fg)
                if self._hovered:
                    return (
                        "#284532" if p.is_dark else "#D5F1DF",
                        p.status_green_border,
                        p.status_green_fg,
                    )
                return (p.status_green_bg, p.status_green_border, p.status_green_fg)
            if self._variant == "github":
                if disabled:
                    return (p.pill_bg, p.card_border, p.muted)
                if self._pressed:
                    return ("#1B1F23", "#484F58", "#F0F6FC")
                if self._hovered:
                    return ("#30363D", "#6E7681", "#FFFFFF")
                return ("#24292F", "#484F58", "#F0F6FC")
            if self._variant == "amber":
                if disabled:
                    return (p.pill_bg, p.card_border, p.muted)
                if self._pressed:
                    return ("#3C2E19" if p.is_dark else "#F5DBA6", p.status_amber_border, p.status_amber_fg)
                if self._hovered:
                    return (
                        "#4B3A21" if p.is_dark else "#FCEAC5",
                        p.status_amber_border,
                        p.status_amber_fg,
                    )
                return (p.status_amber_bg, p.status_amber_border, p.status_amber_fg)
            # secondary / default
            if disabled:
                return (p.input_readonly_bg, p.card_border, p.muted)
            if self._pressed:
                return (p.card_alt if p.is_dark else p.card_hover, p.accent_gold if p.is_dark else p.input_focus, p.fg)
            if self._hovered:
                return (p.pill_hover, p.input_focus if not p.is_dark else p.pill_border, p.fg)
            return (p.pill_bg, p.pill_border, p.fg)

        def _redraw(self) -> None:
            actual_w = int(self.winfo_width())
            w = max(self._compute_width(), actual_w if actual_w > 1 else 0)
            h = self._height
            p = self._palette
            parent_bg = self._parent_bg or p.card_bg
            fill, outline, fg = self._colors()
            cache_key = (w, h, fill, outline, parent_bg)
            photo = self._photo_cache.get(cache_key)
            if photo is None:
                photo = _render_rounded_photo(
                    self, w, h, self._radius,
                    fill=fill, outline=outline, bg_fill=parent_bg, outline_width=1,
                )
                if photo is not None:
                    if len(self._photo_cache) > 8:
                        self._photo_cache.clear()
                    self._photo_cache[cache_key] = photo
            self._photo = photo
            self.delete("all")
            if self._photo is not None:
                self.create_image(0, 0, anchor="nw", image=self._photo)
            else:
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, self._radius, fill=fill, outline=outline or "")

            cy = h / 2.0
            font_spec = (p.font_family, self._font_size, "bold") if self._bold else (p.font_family, self._font_size)
            tw = _measure_text_px(self, self._text, p.font_family, self._font_size, bold=self._bold)
            if self._lead_icon == "play":
                # HoYoPlay-inspired dark circle play emblem centered cleanly with label
                r = 10.5
                gap = 8.0
                content_w = (2.0 * r) + gap + tw
                x0 = max(10.0, (w - content_w) / 2.0)
                cx = x0 + r
                circle_bg = p.accent_gold_fg if self._state != "disabled" else p.muted
                tri_fg = p.accent_gold if self._state != "disabled" else p.pill_bg
                self.create_oval(cx - r, cy - r, cx + r, cy + r, fill=circle_bg, outline="")
                self.create_polygon(cx - 2.6, cy - 4.4, cx - 2.6, cy + 4.4, cx + 4.8, cy, fill=tri_fg, outline="")
                self.create_text(cx + r + gap, cy, text=self._text, anchor="w", fill=fg, font=font_spec)
            elif self._lead_icon == "stop":
                sq = 4.2
                gap = 8.0
                content_w = (2.0 * sq) + gap + tw
                x0 = max(12.0, (w - content_w) / 2.0)
                cx = x0 + sq
                self.create_rectangle(cx - sq, cy - sq, cx + sq, cy + sq, fill=fg, outline="")
                self.create_text(cx + sq + gap, cy, text=self._text, anchor="w", fill=fg, font=font_spec)
            elif self._lead_icon in ("github", "releases", "bug", "download", "feedback", "heart"):
                icon_sz = 15 if self._height >= 32 else 14
                gap = 7.0 if self._text else 0.0
                icon_key = (str(self._lead_icon), str(fg), icon_sz)
                icon_photo = self._lead_icon_cache.get(icon_key)
                if icon_photo is None:
                    icon_photo = _render_button_lead_icon_photo(self, str(self._lead_icon), str(fg), size_px=icon_sz)
                    if icon_photo is not None:
                        if len(self._lead_icon_cache) > 8:
                            self._lead_icon_cache.clear()
                        self._lead_icon_cache[icon_key] = icon_photo
                self._lead_icon_photo = icon_photo
                if icon_photo is not None:
                    if self._text:
                        content_w = icon_sz + gap + tw
                        x0 = max(10.0, (w - content_w) / 2.0)
                        self.create_image(x0 + icon_sz / 2.0, cy, anchor="center", image=icon_photo)
                        self.create_text(x0 + icon_sz + gap, cy, text=self._text, anchor="w", fill=fg, font=font_spec)
                    else:
                        self.create_image(w / 2.0, cy, anchor="center", image=icon_photo)
                else:
                    fallback_lbl = self._text or ("↓" if self._lead_icon == "download" else "")
                    self.create_text(w / 2.0, cy, text=fallback_lbl, anchor="center", fill=fg, font=font_spec)
            else:
                tx = (w / 2.0) - (4 if self._badge_dot else 0)
                self.create_text(tx, cy, text=self._text, anchor="center", fill=fg, font=font_spec)

            if self._badge_dot and self._state != "disabled":
                dx, dy = (w - 7, 7) if (not self._text and self._lead_icon) else (w - 11, 10)
                r_dot = 3.5 if (not self._text and self._lead_icon) else 4.0
                self.create_oval(dx - r_dot, dy - r_dot, dx + r_dot, dy + r_dot, fill=p.status_red_dot, outline=fill, width=1.2)
            if self._focused and self._state == "normal":
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, self._radius, fill="", outline=p.accent_gold, width=1.6)

        def _on_focus_in(self, _e=None) -> None:
            self._focused = True
            self._redraw()

        def _on_focus_out(self, _e=None) -> None:
            self._focused = False
            self._redraw()

        def _on_key_activate(self, _e=None) -> str:
            if self._state == "normal" and self._command is not None:
                self._command()
            return "break"

        def _on_enter(self, _e) -> None:
            if self._state == "normal":
                self._hovered = True
                self._redraw()

        def _on_leave(self, _e) -> None:
            self._hovered = False
            self._redraw()

        def _on_press(self, _e) -> None:
            if self._state == "normal":
                self._pressed = True
                self._redraw()

        def _on_release(self, event) -> None:
            was_pressed = self._pressed
            self._pressed = False
            self._redraw()
            if was_pressed and self._state == "normal" and self._command is not None:
                if event is None:
                    self._command()
                    return
                eff_w = max(int(self.winfo_width()), self._compute_width())
                eff_h = max(int(self.winfo_height()), self._height)
                tol = 12
                if -tol <= event.x <= eff_w + tol and -tol <= event.y <= eff_h + tol:
                    self._command()

    class CozyToggleSwitch(tk_mod.Canvas):
        """HoYoPlay-style smooth pill toggle switch with explicit ON/OFF text & keyboard focus."""

        def __init__(
            self,
            master,
            *,
            variable,
            command: Callable[[], None] | None = None,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            on_text: str = "ON",
            off_text: str = "OFF",
        ) -> None:
            self._var = variable
            self._command = command
            self._palette = palette
            self._parent_bg = parent_bg
            self._on_text = str(on_text or "ON")
            self._off_text = str(off_text or "OFF")
            self._hovered = False
            self._focused = False
            self._disabled = False
            self._photo = None
            self._photo_cache: dict[tuple[bool, bool, str, bool, bool], Any] = {}
            self._img_item_id: int | None = None
            self._txt_item_id: int | None = None
            self._box_w, self._box_h = 62, 26
            bg = parent_bg or palette.card_bg
            super().__init__(
                master, width=self._box_w, height=self._box_h, bg=bg, bd=0,
                highlightthickness=0, takefocus=1, cursor="hand2",
            )
            self.bind("<Enter>", lambda _e: self._set_hover(True))
            self.bind("<Leave>", lambda _e: self._set_hover(False))
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<ButtonRelease-1>", self._toggle)
            self._pressed = False
            self.bind("<FocusIn>", lambda _e: self._set_focus(True))
            self.bind("<FocusOut>", lambda _e: self._set_focus(False))
            self.bind("<space>", self._on_key_toggle)
            self.bind("<Return>", self._on_key_toggle)
            self._trace_id = self._var.trace_add("write", lambda *_: self._safe_redraw())
            self.bind("<Destroy>", self._on_destroy)
            self._redraw()

        def is_on(self) -> bool:
            return bool(self._var.get())

        def set_checked(self, value: bool) -> None:
            flag = bool(value)
            if bool(self._var.get()) != flag:
                self._var.set(flag)
            else:
                self._safe_redraw()

        def state_label(self) -> str:
            return self._on_text if self.is_on() else self._off_text

        def _on_destroy(self, _e) -> None:
            try:
                self._var.trace_remove("write", self._trace_id)
            except Exception:
                pass

        def _safe_redraw(self) -> None:
            try:
                if self.winfo_exists():
                    self._redraw()
            except Exception:
                pass

        def is_disabled(self) -> bool:
            return bool(self._disabled)

        def set_disabled(self, disabled: bool) -> None:
            flag = bool(disabled)
            if self._disabled == flag:
                return
            self._disabled = flag
            self._hovered = False
            try:
                super().configure(cursor="arrow" if flag else "hand2", takefocus=0 if flag else 1)
            except Exception:
                pass
            self._safe_redraw()

        def _set_hover(self, val: bool) -> None:
            if self._disabled:
                return
            self._hovered = val
            self._redraw()

        def _set_focus(self, val: bool) -> None:
            if self._disabled:
                self._focused = False
                return
            self._focused = val
            self._redraw()

        def _on_key_toggle(self, _e=None) -> str:
            if self._disabled:
                return "break"
            self._toggle()
            return "break"

        def _on_press(self, _e=None) -> None:
            if not self._disabled:
                self._pressed = True

        def _toggle(self, event=None) -> None:
            was_pressed = getattr(self, "_pressed", True)
            self._pressed = False
            if self._disabled:
                return
            if event is not None:
                if not was_pressed:
                    return
                eff_w = max(int(self.winfo_width()), self._box_w)
                eff_h = max(int(self.winfo_height()), self._box_h)
                tol = 12
                if not (-tol <= event.x <= eff_w + tol and -tol <= event.y <= eff_h + tol):
                    return
            self._var.set(not bool(self._var.get()))
            if self._command is not None:
                self._command()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = bg
            self._photo_cache.clear()
            self._img_item_id = None
            self._txt_item_id = None
            super().configure(bg=bg)
            self._redraw()

        apply_theme = apply_palette

        def _redraw(self) -> None:
            p = self._palette
            on = bool(self._var.get())
            dis = bool(self._disabled)
            parent_bg = self._parent_bg or p.card_bg
            if dis:
                track_col = p.pill_bg if on else p.input_bg
                thumb_col = p.muted
                label_fg = p.muted
            else:
                track_col = (p.toggle_on_hover if self._hovered else p.toggle_on_bg) if on else (
                    p.toggle_off_hover if self._hovered else p.toggle_off_bg
                )
                thumb_col = p.toggle_thumb_on if on else p.toggle_thumb_off
                label_fg = p.accent_gold_fg if on else p.fg_secondary
            label_txt = self._on_text if on else self._off_text
            label_x = 21 if on else (self._box_w - 21)

            if pil_available():
                cache_key = (on, self._hovered, parent_bg, p.is_dark, dis)
                photo = self._photo_cache.get(cache_key)
                if photo is None:
                    from PIL import Image, ImageDraw, ImageTk

                    s = 4
                    w2, h2 = self._box_w * s, self._box_h * s
                    img = Image.new("RGBA", (w2, h2), parent_bg)
                    draw = ImageDraw.Draw(img)
                    draw.rounded_rectangle((0, 0, w2 - 1, h2 - 1), radius=h2 // 2, fill=track_col)
                    pad = 4 * s
                    d = h2 - 2 * pad
                    tx = (w2 - pad - d) if on else pad
                    draw.ellipse((tx, pad, tx + d, pad + d), fill=thumb_col)
                    out = img.convert("RGB").resize((self._box_w, self._box_h), Image.Resampling.LANCZOS)
                    photo = ImageTk.PhotoImage(out, master=self)
                    self._photo_cache[cache_key] = photo
                self._photo = photo
                if self._img_item_id is not None and self._txt_item_id is not None and not self._focused:
                    self.delete("focus_ring")
                    self.itemconfigure(self._img_item_id, image=self._photo)
                    self.coords(self._txt_item_id, label_x, self._box_h / 2.0)
                    self.itemconfigure(self._txt_item_id, text=label_txt, fill=label_fg)
                    return
                self.delete("all")
                self._img_item_id = self.create_image(0, 0, anchor="nw", image=self._photo)
                self._txt_item_id = self.create_text(
                    label_x, self._box_h / 2.0, text=label_txt, fill=label_fg,
                    font=(p.font_family, 7, "bold"), anchor="center",
                )
            else:
                self._img_item_id = None
                self._txt_item_id = None
                self.delete("all")
                _draw_canvas_rounded_box(self, 1, 1, self._box_w - 1, self._box_h - 1, self._box_h / 2, fill=track_col)
                tx1 = (self._box_w - 22) if on else 4
                self.create_oval(tx1, 4, tx1 + 18, 22, fill=thumb_col, outline="")
                self.create_text(
                    label_x, self._box_h / 2.0, text=label_txt, fill=label_fg,
                    font=(p.font_family, 7, "bold"), anchor="center",
                )
            if self._focused:
                _draw_canvas_rounded_box(
                    self, 1, 1, self._box_w - 1, self._box_h - 1, self._box_h / 2,
                    fill="", outline=p.accent_gold, width=1.6,
                )
                for item in self.find_all():
                    if item not in (self._img_item_id, self._txt_item_id):
                        self.addtag_withtag("focus_ring", item)

    class CozyRadioOption(tk_mod.Frame):
        """HoYoPlay-style gold-ring radio control with optional ``Đề xuất`` pill badge."""

        def __init__(
            self,
            master,
            *,
            text: str,
            value: str,
            variable,
            command: Callable[[], None] | None = None,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            badge_text: str | None = None,
        ) -> None:
            self._text = text
            self._value = value
            self._var = variable
            self._command = command
            self._palette = palette
            self._parent_bg = parent_bg
            self._badge_text = badge_text
            self._hovered = False
            self._focused = False
            bg = parent_bg or palette.card_bg
            super().__init__(master, bg=bg, bd=0, highlightthickness=0, takefocus=1, cursor="hand2")
            self.bind("<FocusIn>", lambda _e: self._set_focus(True))
            self.bind("<FocusOut>", lambda _e: self._set_focus(False))
            self.bind("<space>", self._on_key_select)
            self.bind("<Return>", self._on_key_select)

            self._ring = tk_mod.Canvas(self, width=20, height=20, bg=bg, bd=0, highlightthickness=0, cursor="hand2")
            self._ring.pack(side="left", padx=(0, 7))
            self._lbl = tk_mod.Label(
                self, text=text, bg=bg, fg=palette.fg,
                font=(palette.font_family, 10), cursor="hand2",
            )
            self._lbl.pack(side="left")
            self._badge_lbl = None
            if badge_text:
                self._badge_lbl = tk_mod.Label(
                    self,
                    text=f" {badge_text} ",
                    bg=palette.badge_bg,
                    fg=palette.badge_fg,
                    font=(palette.font_family, 8, "bold"),
                    padx=5,
                    pady=1,
                    cursor="hand2",
                )
                self._badge_lbl.pack(side="left", padx=(8, 0))

            for w in [self, self._ring, self._lbl] + ([self._badge_lbl] if self._badge_lbl else []):
                w.bind("<Enter>", lambda _e: self._set_hover(True))
                w.bind("<Leave>", lambda _e: self._set_hover(False))
                w.bind("<ButtonRelease-1>", self._select)

            self._trace_id = self._var.trace_add("write", lambda *_: self._safe_redraw())
            self.bind("<Destroy>", self._on_destroy)
            self._redraw()

        def cget(self, key: str):
            if key == "text":
                return self._text
            return super().cget(key)

        def _on_destroy(self, _e) -> None:
            try:
                self._var.trace_remove("write", self._trace_id)
            except Exception:
                pass

        def _safe_redraw(self) -> None:
            try:
                if self.winfo_exists():
                    self._redraw()
            except Exception:
                pass

        def _set_hover(self, val: bool) -> None:
            self._hovered = val
            self._redraw()

        def _set_focus(self, val: bool) -> None:
            self._focused = val
            self._redraw()

        def _on_key_select(self, _e=None) -> str:
            self._select()
            return "break"

        def _select(self, _e=None) -> None:
            if str(self._var.get()) == str(self._value):
                return
            self._var.set(self._value)
            if self._command is not None:
                self._command()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = bg
            self.configure(bg=bg)
            self._ring.configure(bg=bg)
            self._lbl.configure(bg=bg, fg=palette.fg, font=(palette.font_family, 10))
            if self._badge_lbl is not None:
                self._badge_lbl.configure(bg=palette.badge_bg, fg=palette.badge_fg)
            self._redraw()

        apply_theme = apply_palette

        def _redraw(self) -> None:
            p = self._palette
            selected = str(self._var.get()) == self._value
            self._ring.delete("all")
            if selected:
                self._ring.create_oval(2, 2, 18, 18, outline=p.accent_gold, width=2.0)
                self._ring.create_oval(6, 6, 14, 14, fill=p.accent_gold, outline="")
                self._lbl.configure(fg=p.fg, font=(p.font_family, 10, "bold"))
            else:
                ring_col = p.accent_gold if (self._hovered or self._focused) else p.input_border
                self._ring.create_oval(2, 2, 18, 18, outline=ring_col, width=1.8 if self._focused else 1.6)
                self._lbl.configure(fg=p.fg if (self._hovered or self._focused) else p.fg_secondary, font=(p.font_family, 10))
            if self._focused:
                self.configure(highlightthickness=1, highlightbackground=p.accent_gold, highlightcolor=p.accent_gold)
            else:
                self.configure(highlightthickness=0)

    class CozyGatherPill(tk_mod.Canvas):
        """Row-3 gather category pill with real bundled game PNG icon & toggle state."""

        def __init__(
            self,
            master,
            *,
            category: str,
            text: str,
            variable,
            icon_photo=None,
            command: Callable[[], None] | None = None,
            palette: ManagerPalette,
            parent_bg: str | None = None,
        ) -> None:
            self._category = category
            self._text = text
            self._var = variable
            self._icon_photo = icon_photo
            self._command = command
            self._palette = palette
            self._parent_bg = parent_bg
            self._hovered = False
            self._focused = False
            self._disabled = False
            self._bg_photo = None
            self._photo_cache: dict[tuple[int, int, str, str, str], Any] = {}
            self._box_w, self._box_h = 104, 40
            self._last_size: tuple[int, int] = (0, 0)
            bg = parent_bg or palette.card_bg
            super().__init__(
                master, width=self._box_w, height=self._box_h, bg=bg, bd=0,
                highlightthickness=0, takefocus=1, cursor="hand2",
            )
            self.bind("<Enter>", lambda _e: self._set_hover(True))
            self.bind("<Leave>", lambda _e: self._set_hover(False))
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<ButtonRelease-1>", self._toggle)
            self._pressed = False
            self.bind("<FocusIn>", lambda _e: self._set_focus(True))
            self.bind("<FocusOut>", lambda _e: self._set_focus(False))
            self.bind("<space>", self._on_key_toggle)
            self.bind("<Return>", self._on_key_toggle)
            self.bind("<Configure>", self._on_configure)
            self._trace_id = self._var.trace_add("write", lambda *_: self._safe_redraw())
            self.bind("<Destroy>", self._on_destroy)
            self._redraw()

        def _on_configure(self, event) -> None:
            size = (int(getattr(event, "width", 0)), int(getattr(event, "height", 0)))
            if size == self._last_size:
                return
            self._last_size = size
            self._redraw()

        def cget(self, key: str):
            if key == "text":
                return self._text
            return super().cget(key)

        def _on_destroy(self, _e) -> None:
            try:
                self._var.trace_remove("write", self._trace_id)
            except Exception:
                pass

        def _safe_redraw(self) -> None:
            try:
                if self.winfo_exists():
                    self._redraw()
            except Exception:
                pass

        def is_disabled(self) -> bool:
            return bool(self._disabled)

        def set_disabled(self, disabled: bool) -> None:
            flag = bool(disabled)
            if self._disabled == flag:
                return
            self._disabled = flag
            self._hovered = False
            try:
                super().configure(cursor="arrow" if flag else "hand2", takefocus=0 if flag else 1)
            except Exception:
                pass
            self._safe_redraw()

        def _set_hover(self, val: bool) -> None:
            if self._disabled:
                return
            self._hovered = val
            self._redraw()

        def _set_focus(self, val: bool) -> None:
            if self._disabled:
                self._focused = False
                return
            self._focused = val
            self._redraw()

        def _on_key_toggle(self, _e=None) -> str:
            if self._disabled:
                return "break"
            self._toggle()
            return "break"

        def _on_press(self, _e=None) -> None:
            if not self._disabled:
                self._pressed = True

        def _toggle(self, event=None) -> None:
            was_pressed = getattr(self, "_pressed", True)
            self._pressed = False
            if self._disabled:
                return
            if event is not None:
                if not was_pressed:
                    return
                eff_w = max(int(self.winfo_width()), self._box_w)
                eff_h = max(int(self.winfo_height()), self._box_h)
                tol = 12
                if not (-tol <= event.x <= eff_w + tol and -tol <= event.y <= eff_h + tol):
                    return
            self._var.set(not bool(self._var.get()))
            if self._command is not None:
                self._command()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = bg
            self._photo_cache.clear()
            super().configure(bg=bg)
            self._redraw()

        apply_theme = apply_palette

        def _redraw(self) -> None:
            p = self._palette
            actual_w = int(self.winfo_width())
            w = actual_w if actual_w > 1 else self._box_w
            h = self._box_h
            on = bool(self._var.get())
            parent_bg = self._parent_bg or p.card_bg
            if on:
                fill = p.card_hover if self._hovered else p.card_alt
                outline = p.accent_gold
                fg = p.fg
            else:
                fill = p.pill_bg if self._hovered else p.input_bg
                outline = p.pill_border if self._hovered else p.card_border
                fg = p.muted

            ckey = (w, h, fill, outline, parent_bg)
            photo = self._photo_cache.get(ckey)
            if photo is None:
                photo = _render_rounded_photo(
                    self, w, h, 10, fill=fill, outline=outline, bg_fill=parent_bg, outline_width=1,
                )
                if photo is not None:
                    if len(self._photo_cache) > 8:
                        self._photo_cache.clear()
                    self._photo_cache[ckey] = photo
            self._bg_photo = photo
            self.delete("all")
            if self._bg_photo is not None:
                self.create_image(0, 0, anchor="nw", image=self._bg_photo)
            else:
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, 10, fill=fill, outline=outline)

            cy = h / 2.0
            tx = 10
            if self._icon_photo is not None:
                self.create_image(16, cy, image=self._icon_photo, anchor="center")
                tx = 28
            font_spec = (p.font_family, 9, "bold") if on else (p.font_family, 9)
            max_text_px = max(18, w - tx - 22)
            shown = _elide_text_px(self, self._text, p.font_family, 9, max_text_px, bold=on)
            self.create_text(tx, cy, text=shown, anchor="w", fill=fg, font=font_spec)

            # Right check indicator dot (strictly inside allocated width)
            cx = w - 12
            if on:
                self.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill=p.accent_gold, outline="")
                self.create_line(cx - 2.4, cy + 0.2, cx - 0.5, cy + 2.2, cx + 2.7, cy - 2.0, fill=p.accent_gold_fg, width=1.6)
            else:
                self.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, outline=p.input_border, width=1.3)
            if self._focused:
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, 10, fill="", outline=p.accent_gold, width=1.8)

    class CozyEntry(tk_mod.Frame):
        """Rounded border input field with optional placeholder and zero grey glare."""

        def __init__(
            self,
            master,
            *,
            textvariable,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            readonly: bool = False,
            placeholder: str = "",
            width: int = 20,
            height: int = 34,
            pixel_width: int | None = None,
        ) -> None:
            self._var = textvariable
            self._palette = palette
            self._parent_bg = parent_bg
            self._readonly = readonly
            self._placeholder = placeholder
            self._focused = False
            self._showing_placeholder = False
            self._syncing_var = False
            self._height = height
            self._bg_photo = None
            self._last_size: tuple[int, int] = (0, 0)
            self._pil_redraw_job: str | None = None
            self._var_trace_id: str | None = None
            outer_bg = parent_bg or palette.card_bg
            outer_px_w = (
                max(56, int(pixel_width))
                if pixel_width is not None
                else max(76, int(width) * 8 + 24)
            )
            super().__init__(
                master, bg=outer_bg, width=outer_px_w, height=height, bd=0, highlightthickness=0,
            )
            self.pack_propagate(False)
            self._canvas = tk_mod.Canvas(self, bg=outer_bg, height=height, bd=0, highlightthickness=0)
            self._canvas.place(x=0, y=0, relwidth=1.0, relheight=1.0)
            fill = palette.input_readonly_bg if readonly else palette.input_bg
            self.entry = tk_mod.Entry(
                self,
                textvariable=None if placeholder else textvariable,
                width=width,
                bd=0,
                highlightthickness=0,
                bg=fill,
                fg=palette.muted if readonly else palette.fg,
                readonlybackground=fill,
                disabledbackground=fill,
                disabledforeground=palette.muted,
                insertbackground=palette.accent_gold,
                selectbackground=palette.tree_sel_bg,
                selectforeground=palette.tree_sel_fg,
                font=(palette.font_family, 9),
                state="readonly" if readonly else "normal",
            )
            self.entry.pack(fill="both", expand=True, padx=10, pady=5)
            tk_mod.Misc.lower(self._canvas)
            self.bind("<Configure>", self._on_configure)
            self.bind("<Destroy>", self._on_destroy)
            self.bind("<Button-1>", self._focus_entry)
            self._canvas.bind("<Button-1>", self._focus_entry)
            self.entry.bind("<FocusIn>", self._on_focus_in)
            self.entry.bind("<FocusOut>", self._on_focus_out)
            if placeholder and not readonly:
                self.entry.bind("<KeyRelease>", self._sync_var_from_entry)
                self.entry.bind("<<Paste>>", lambda _e: self.after_idle(self._sync_var_from_entry))
                self.entry.bind("<<Cut>>", lambda _e: self.after_idle(self._sync_var_from_entry))
                self._var_trace_id = self._var.trace_add("write", self._on_var_external_write)
                self._sync_entry_from_var()
            self._redraw(allow_pil=True)

        def _focus_entry(self, _e=None) -> None:
            if not self._readonly:
                try:
                    self.entry.focus_set()
                except Exception:
                    pass

        def _cancel_pil_redraw(self) -> None:
            job = self._pil_redraw_job
            self._pil_redraw_job = None
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass

        def _on_destroy(self, _e=None) -> None:
            self._cancel_pil_redraw()
            if self._var_trace_id is not None:
                try:
                    self._var.trace_remove("write", self._var_trace_id)
                except Exception:
                    pass
                self._var_trace_id = None

        def _on_var_external_write(self, *_args) -> None:
            if self._syncing_var or not self._placeholder or self._readonly:
                return
            try:
                if not self.winfo_exists():
                    return
                val = self._var.get()
                cur = "" if self._showing_placeholder else self.entry.get()
                if val != cur:
                    self._sync_entry_from_var()
            except Exception:
                pass

        def sync_to_var(self) -> str:
            """Flush live Entry text into its backing StringVar and return the value."""
            if self._placeholder and not self._readonly:
                if not self._showing_placeholder:
                    self._sync_var_from_entry()
                return str(self._var.get())
            return str(self._var.get())

        def get_text(self) -> str:
            """Return current live user text (never placeholder text)."""
            return self.sync_to_var()

        def _on_configure(self, event) -> None:
            actual_w = int(getattr(event, "width", 0)) or int(self.winfo_width())
            w = actual_w if actual_w > 1 else 40
            h = max(int(getattr(event, "height", 0)) or int(self.winfo_height()), self._height)
            if (w, h) == self._last_size:
                return
            is_first = self._last_size == (0, 0)
            self._last_size = (w, h)
            self._redraw(allow_pil=is_first)
            if not is_first:
                self._cancel_pil_redraw()
                try:
                    self._pil_redraw_job = self.after(45, self._finish_pil_redraw)
                except Exception:
                    self._pil_redraw_job = None

        def _finish_pil_redraw(self) -> None:
            self._pil_redraw_job = None
            try:
                if self.winfo_exists():
                    self._redraw(allow_pil=True)
            except Exception:
                pass

        def sync_from_var(self) -> None:
            """Synchronize the inner Entry widget with its backing StringVar (including placeholder)."""
            if self._placeholder and not self._readonly:
                self._sync_entry_from_var()

        def _sync_entry_from_var(self) -> None:
            val = self._var.get()
            self.entry.delete(0, "end")
            if val:
                self._showing_placeholder = False
                self.entry.configure(fg=self._palette.fg)
                self.entry.insert(0, val)
            elif not self._focused and self._placeholder:
                self._showing_placeholder = True
                self.entry.configure(fg=self._palette.muted)
                self.entry.insert(0, self._placeholder)

        def _sync_var_from_entry(self, _e=None) -> None:
            if not self._showing_placeholder:
                self._syncing_var = True
                try:
                    self._var.set(self.entry.get())
                finally:
                    self._syncing_var = False

        def _on_focus_in(self, _e=None) -> None:
            self._focused = True
            if self._showing_placeholder:
                self._showing_placeholder = False
                self.entry.delete(0, "end")
                self.entry.configure(fg=self._palette.fg)
            self._redraw()

        def _on_focus_out(self, _e=None) -> None:
            self._focused = False
            if self._placeholder and not self._readonly:
                cur = self.entry.get()
                self._syncing_var = True
                try:
                    self._var.set(cur)
                finally:
                    self._syncing_var = False
                if not cur:
                    self._showing_placeholder = True
                    self.entry.configure(fg=self._palette.muted)
                    self.entry.insert(0, self._placeholder)
            self._redraw()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._cancel_pil_redraw()
            self._palette = palette
            outer_bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = outer_bg
            fill = palette.input_readonly_bg if self._readonly else palette.input_bg
            fg = palette.muted if (self._readonly or self._showing_placeholder) else palette.fg
            self.configure(bg=outer_bg)
            self._canvas.configure(bg=outer_bg)
            self.entry.configure(
                bg=fill, fg=fg,
                readonlybackground=fill, disabledbackground=fill,
                disabledforeground=palette.muted,
                insertbackground=palette.accent_gold,
                selectbackground=palette.tree_sel_bg, selectforeground=palette.tree_sel_fg,
            )
            self._redraw(allow_pil=True)

        apply_theme = apply_palette

        def _redraw(self, *, allow_pil: bool = True) -> None:
            actual_w = int(self.winfo_width())
            w = actual_w if actual_w > 1 else 40
            h = max(int(self.winfo_height()), self._height)
            p = self._palette
            outer_bg = self._parent_bg or p.card_bg
            fill = p.input_readonly_bg if self._readonly else p.input_bg
            outline = p.input_focus if (self._focused and not self._readonly) else p.input_border
            self._canvas.delete("all")
            self._bg_photo = (
                _render_rounded_photo(
                    self, w, h, 9, fill=fill, outline=outline, bg_fill=outer_bg, outline_width=1,
                )
                if allow_pil
                else None
            )
            if self._bg_photo is not None:
                self._canvas.create_image(0, 0, anchor="nw", image=self._bg_photo)
            else:
                _draw_canvas_rounded_box(self._canvas, 1, 1, w - 1, h - 1, 9, fill=fill, outline=outline)

    class CozyDropdown(tk_mod.Canvas):
        """Modern dark/light rounded dropdown replacing ugly grey Windows ttk.Combobox."""

        def __init__(
            self,
            master,
            *,
            textvariable,
            values: Sequence[str] = (),
            palette: ManagerPalette,
            parent_bg: str | None = None,
            width: int = 210,
            height: int = 34,
            on_select: Callable[[], None] | None = None,
            option_icons: Mapping[str, Any] | None = None,
            option_icon_codes: Mapping[str, str] | None = None,
            option_dimmed: Mapping[str, bool] | None = None,
            option_right_hints: Mapping[str, str] | None = None,
            on_dimmed_click: Callable[[str], None] | None = None,
        ) -> None:
            self._var = textvariable
            self._values: tuple[str, ...] = tuple(values)
            self._palette = palette
            self._parent_bg = parent_bg
            self._width = width
            self._height = height
            self._on_select = on_select
            self._on_dimmed_click = on_dimmed_click
            self._option_icons: dict[str, Any] = dict(option_icons) if option_icons else {}
            self._option_icon_codes: dict[str, str] = dict(option_icon_codes) if option_icon_codes else {}
            self._option_dimmed: dict[str, bool] = dict(option_dimmed) if option_dimmed else {}
            self._option_right_hints: dict[str, str] = dict(option_right_hints) if option_right_hints else {}
            self._flag_photo_cache: dict[tuple[str, bool, int, int, bool], Any] = {}
            self._popup_icon_refs: list[Any] = []
            self._callbacks: list[Callable[..., Any]] = []
            self._hovered = False
            self._focused = False
            self._disabled = False
            self._open = False
            self._popup = None
            self._closed_at_mono: float = 0.0
            self._suppress_next_release: bool = False
            self._bg_photo = None
            self._last_size: tuple[int, int] = (0, 0)
            self._pil_redraw_job: str | None = None
            bg = parent_bg or palette.card_bg
            super().__init__(
                master, width=width, height=height, bg=bg, bd=0,
                highlightthickness=0, takefocus=1, cursor="hand2",
            )
            self.bind("<Enter>", lambda _e: self._set_hover(True))
            self.bind("<Leave>", lambda _e: self._set_hover(False))
            self.bind("<ButtonPress-1>", self._on_trigger_press)
            self.bind("<ButtonRelease-1>", self._toggle_popup)
            self.bind("<FocusIn>", lambda _e: self._set_focus(True))
            self.bind("<FocusOut>", lambda _e: self._set_focus(False))
            self.bind("<space>", self._on_key_open)
            self.bind("<Return>", self._on_key_open)
            self.bind("<Down>", lambda _e: self._step_value(1))
            self.bind("<Up>", lambda _e: self._step_value(-1))
            self.bind("<Configure>", self._on_configure)
            self._trace_id = self._var.trace_add("write", lambda *_: self._safe_redraw())
            self.bind("<Destroy>", self._on_destroy)
            self._redraw(allow_pil=True)

        def _flag_dimensions(self) -> tuple[int, int]:
            try:
                dpi = float(self.winfo_fpixels("1i")) / 96.0
                scale = max(1.0, min(2.0, dpi))
            except Exception:
                scale = 1.0
            return max(18, round(20 * scale)), max(12, round(14 * scale))

        def _get_option_icon(self, value: str, *, master=None, dimmed: bool = False) -> Any:
            if value in self._option_icons:
                return self._option_icons[value]
            code = self._option_icon_codes.get(value)
            if not code or not pil_available():
                return None
            fw, fh = self._flag_dimensions()
            is_dark = bool(self._palette.is_dark)
            target_master = master if master is not None else self
            if target_master is self:
                ck = (code, is_dark, fw, fh, bool(dimmed))
                cached = self._flag_photo_cache.get(ck)
                if cached is not None:
                    return cached
            try:
                from PIL import Image, ImageEnhance, ImageTk

                img = render_language_flag_icon(code, width=fw, height=fh, is_dark=is_dark)
                if img is None:
                    return None
                if dimmed:
                    rgba = img.convert("RGBA")
                    rgb = ImageEnhance.Color(rgba.convert("RGB")).enhance(0.45)
                    r, g, b = rgb.split()
                    a = rgba.split()[3].point(lambda v: int(v * 0.55))
                    img = Image.merge("RGBA", (r, g, b, a))
                photo = ImageTk.PhotoImage(img, master=target_master)
                if target_master is self:
                    self._flag_photo_cache[(code, is_dark, fw, fh, bool(dimmed))] = photo
                return photo
            except Exception:
                return None

        @staticmethod
        def _render_download_icon(master, *, size: int = 14, color_hex: str = "#A8957E") -> Any:
            if not pil_available():
                return None
            try:
                from PIL import Image, ImageDraw, ImageTk

                s = 4
                w4 = size * s
                im = Image.new("RGBA", (w4, w4), (0, 0, 0, 0))
                draw = ImageDraw.Draw(im)
                col = _hex_to_rgba(color_hex, 255)
                lw = max(2, round(1.6 * s))
                cx = w4 * 0.5
                # Downward arrow shaft + arrowhead
                draw.line([(cx, w4 * 0.14), (cx, w4 * 0.64)], fill=col, width=lw)
                _draw_round_stroke_polyline(
                    draw,
                    [(cx - w4 * 0.22, w4 * 0.44), (cx, w4 * 0.66), (cx + w4 * 0.22, w4 * 0.44)],
                    lw,
                    col,
                )
                # Bottom tray
                _draw_round_stroke_polyline(
                    draw,
                    [
                        (w4 * 0.16, w4 * 0.72),
                        (w4 * 0.16, w4 * 0.86),
                        (w4 * 0.84, w4 * 0.86),
                        (w4 * 0.84, w4 * 0.72),
                    ],
                    lw,
                    col,
                )
                out = im.resize((size, size), Image.Resampling.LANCZOS)
                return ImageTk.PhotoImage(out, master=master)
            except Exception:
                return None

        def _cancel_pil_redraw(self) -> None:
            job = self._pil_redraw_job
            self._pil_redraw_job = None
            if job is not None:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass

        def _on_configure(self, event) -> None:
            actual_w = int(getattr(event, "width", 0)) or int(self.winfo_width())
            w = actual_w if actual_w > 1 else self._width
            h = self._height
            if (w, h) == self._last_size:
                return
            is_first = self._last_size == (0, 0)
            self._last_size = (w, h)
            self._redraw(allow_pil=is_first)
            if not is_first:
                self._cancel_pil_redraw()
                try:
                    self._pil_redraw_job = self.after(45, self._finish_pil_redraw)
                except Exception:
                    self._pil_redraw_job = None

        def _finish_pil_redraw(self) -> None:
            self._pil_redraw_job = None
            try:
                if self.winfo_exists():
                    self._redraw(allow_pil=True)
            except Exception:
                pass

        def _on_destroy(self, _e) -> None:
            self._cancel_pil_redraw()
            self._close_popup()
            try:
                self._var.trace_remove("write", self._trace_id)
            except Exception:
                pass

        def _safe_redraw(self) -> None:
            try:
                if self.winfo_exists():
                    self._redraw()
            except Exception:
                pass

        def configure(self, cnf=None, **kw):
            if "values" in kw:
                self._values = tuple(kw.pop("values"))
            if "option_icons" in kw:
                icons = kw.pop("option_icons")
                self._option_icons = dict(icons) if icons else {}
            if "option_icon_codes" in kw:
                codes = kw.pop("option_icon_codes")
                self._option_icon_codes = dict(codes) if codes else {}
                self._flag_photo_cache.clear()
            if "option_dimmed" in kw:
                dimmed = kw.pop("option_dimmed")
                self._option_dimmed = dict(dimmed) if dimmed else {}
            if "option_right_hints" in kw:
                hints = kw.pop("option_right_hints")
                self._option_right_hints = dict(hints) if hints else {}
            if "on_dimmed_click" in kw:
                self._on_dimmed_click = kw.pop("on_dimmed_click")
            if "width" in kw:
                self._width = int(kw["width"])
            if kw or cnf:
                super().configure(cnf, **kw)
            self._redraw()

        config = configure

        def cget(self, key: str):
            if key == "values":
                return self._values
            if key == "text":
                return str(self._var.get())
            return super().cget(key)

        def bind(self, sequence=None, func=None, add=None):
            if sequence == "<<ComboboxSelected>>" and func is not None:
                self._callbacks.append(func)
                return ""
            return super().bind(sequence, func, add)

        def get(self) -> str:
            return str(self._var.get())

        def set(self, value: str) -> None:
            self._var.set(value)

        def is_disabled(self) -> bool:
            return bool(self._disabled)

        def set_disabled(self, disabled: bool) -> None:
            flag = bool(disabled)
            if self._disabled == flag:
                return
            self._disabled = flag
            self._hovered = False
            if flag:
                self._close_popup(redraw=False)
            try:
                super().configure(cursor="arrow" if flag else "hand2", takefocus=0 if flag else 1)
            except Exception:
                pass
            self._safe_redraw()

        def _set_hover(self, val: bool) -> None:
            if self._disabled:
                return
            self._hovered = val
            self._redraw()

        def _set_focus(self, val: bool) -> None:
            if self._disabled:
                self._focused = False
                return
            self._focused = val
            self._redraw()

        def _on_key_open(self, _e=None) -> str:
            if self._disabled:
                return "break"
            self._toggle_popup()
            return "break"

        def _step_value(self, delta: int) -> str:
            if self._disabled or not self._values:
                return "break"
            cur = str(self._var.get() or "")
            try:
                idx = self._values.index(cur)
                nxt = self._values[(idx + delta) % len(self._values)]
            except ValueError:
                nxt = self._values[0]
            self._choose(nxt)
            return "break"

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._cancel_pil_redraw()
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = bg
            self._close_popup()
            super().configure(bg=bg)
            self._redraw(allow_pil=True)

        apply_theme = apply_palette

        def _redraw(self, *, allow_pil: bool = True) -> None:
            actual_w = int(self.winfo_width())
            w = actual_w if actual_w > 1 else self._width
            h = self._height
            p = self._palette
            dis = bool(getattr(self, "_disabled", False))
            parent_bg = self._parent_bg or p.card_bg
            if dis:
                fill = p.card_bg
                outline = p.card_border
                fg_col = p.muted
                chev_col = p.card_border
            else:
                fill = p.pill_hover if self._hovered else p.input_bg
                outline = p.input_focus if (self._open or self._hovered or self._focused) else p.input_border
                fg_col = p.fg
                chev_col = p.muted
            self.delete("all")
            drew_pil_chevron = False
            self._bg_photo = None
            if allow_pil and pil_available() and w > 2 and h > 2:
                try:
                    from PIL import Image, ImageDraw, ImageTk

                    s = 4
                    w4, h4 = w * s, h * s
                    r4 = min(9 * s, w4 // 2, h4 // 2)
                    base = Image.new("RGBA", (w4, h4), parent_bg)
                    draw = ImageDraw.Draw(base)
                    draw.rounded_rectangle(
                        (0, 0, w4 - 1, h4 - 1),
                        radius=r4,
                        fill=fill,
                        outline=outline,
                        width=s,
                    )
                    cx4 = (w - 15) * s
                    cy4 = h4 / 2.0
                    _draw_round_stroke_polyline(
                        draw,
                        [
                            (cx4 - 4.0 * s, cy4 - 1.9 * s),
                            (cx4, cy4 + 2.2 * s),
                            (cx4 + 4.0 * s, cy4 - 1.9 * s),
                        ],
                        1.65 * s,
                        _hex_to_rgba(chev_col, 255),
                    )
                    out = base.convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
                    self._bg_photo = ImageTk.PhotoImage(out, master=self)
                    drew_pil_chevron = True
                except Exception:
                    self._bg_photo = None
            if self._bg_photo is not None:
                self.create_image(0, 0, anchor="nw", image=self._bg_photo)
            else:
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, 9, fill=fill, outline=outline)

            val = str(self._var.get() or "")
            cy = h / 2.0
            icon_photo = self._get_option_icon(val, master=self)
            text_x = 12
            if icon_photo is not None:
                try:
                    iw = int(icon_photo.width())
                except Exception:
                    iw = 20
                self._active_icon_photo = icon_photo
                self.create_image(10, cy, anchor="w", image=icon_photo)
                text_x = 10 + iw + 8
            else:
                self._active_icon_photo = None
            shown = _elide_text_px(self, val, p.font_family, 9, max(24, w - text_x - 22))
            self.create_text(text_x, cy, text=shown, anchor="w", fill=fg_col, font=(p.font_family, 9))
            if not drew_pil_chevron:
                cx = w - 15
                self.create_line(cx - 4, cy - 2, cx, cy + 2.5, cx + 4, cy - 2, fill=chev_col, width=1.6)
            if self._focused and not dis:
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, 9, fill="", outline=p.accent_gold, width=1.6)

        def _close_popup(self, *, redraw: bool = True) -> None:
            pop = self._popup
            was_open = pop is not None or self._open
            self._popup = None
            self._open = False
            if was_open:
                self._closed_at_mono = time.monotonic()
            if pop is not None:
                try:
                    pop.destroy()
                except Exception:
                    pass
            if redraw:
                self._safe_redraw()

        def _on_trigger_press(self, _e=None) -> None:
            if getattr(self, "_disabled", False):
                self._suppress_next_release = False
                return
            if self._popup is not None or (time.monotonic() - float(getattr(self, "_closed_at_mono", 0.0))) < 0.22:
                self._suppress_next_release = True
                if self._popup is not None:
                    self._close_popup()
            else:
                self._suppress_next_release = False

        def _choose(self, value: str) -> None:
            if self._option_dimmed.get(value, False) and self._on_dimmed_click is not None:
                self._close_popup(redraw=True)
                self._on_dimmed_click(value)
                return
            changed = str(self._var.get()) != str(value)
            self._close_popup(redraw=not changed)
            if not changed:
                return
            self._var.set(value)
            if self._on_select is not None:
                self._on_select()
            for cb in list(self._callbacks):
                cb(None)

        _MAX_VISIBLE_ROWS = 6

        @staticmethod
        def _popup_work_area(widget) -> tuple[int, int, int, int]:
            """Return usable monitor work-area ``(left, top, right, bottom)`` containing ``widget``."""
            if sys.platform == "win32":
                try:
                    class _RECT(ctypes.Structure):
                        _fields_ = [
                            ("left", wintypes.LONG),
                            ("top", wintypes.LONG),
                            ("right", wintypes.LONG),
                            ("bottom", wintypes.LONG),
                        ]

                    class _MONITORINFO(ctypes.Structure):
                        _fields_ = [
                            ("cbSize", wintypes.DWORD),
                            ("rcMonitor", _RECT),
                            ("rcWork", _RECT),
                            ("dwFlags", wintypes.DWORD),
                        ]

                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    hwnd = int(widget.winfo_id())
                    mon = user32.MonitorFromWindow(wintypes.HWND(hwnd), 2)
                    if mon:
                        mi = _MONITORINFO()
                        mi.cbSize = ctypes.sizeof(_MONITORINFO)
                        if user32.GetMonitorInfoW(wintypes.HMONITOR(mon), ctypes.byref(mi)):
                            return (
                                int(mi.rcWork.left),
                                int(mi.rcWork.top),
                                int(mi.rcWork.right),
                                int(mi.rcWork.bottom),
                            )
                except Exception:
                    pass
            return (0, 0, int(widget.winfo_screenwidth()), int(widget.winfo_screenheight()))

        def _toggle_popup(self, _e=None) -> None:
            if getattr(self, "_disabled", False):
                return
            if _e is not None and getattr(self, "_suppress_next_release", False):
                self._suppress_next_release = False
                return
            self._suppress_next_release = False
            if self._popup is not None:
                self._close_popup()
                return
            if not self._values:
                return
            from tkinter import ttk as _ttk

            p = self._palette
            self._open = True
            self._redraw()

            pop = tk_mod.Toplevel(self.winfo_toplevel())
            self._popup = pop
            pop.withdraw()
            pop.overrideredirect(True)
            pop.attributes("-topmost", True)
            border_col = p.accent_gold if p.is_dark else p.popup_border
            pop.configure(bg=border_col)

            border_px = 2
            list_pad_y = 4
            inner = tk_mod.Frame(pop, bg=p.popup_bg, bd=0, highlightthickness=0)
            inner.pack(fill="both", expand=True, padx=border_px, pady=border_px)

            has_any_icons = bool(self._option_icons or self._option_icon_codes)
            has_any_dimmed = any(bool(v) for v in self._option_dimmed.values())
            w = max(self.winfo_width(), self._width, 160)
            extra_icon_w = 34 if has_any_icons else 0
            extra_hint_w = 88 if has_any_dimmed else 0
            max_val_w = max((len(v) * 7 + 36 + extra_icon_w + extra_hint_w for v in self._values), default=w)
            w = min(max(w, max_val_w), 440)

            list_holder = tk_mod.Frame(inner, bg=p.popup_bg, bd=0, highlightthickness=0)
            list_holder.pack(fill="both", expand=True, padx=2, pady=list_pad_y)

            scroll_canvas = tk_mod.Canvas(
                list_holder, width=w, height=120, bg=p.popup_bg, bd=0, highlightthickness=0,
            )
            scroll_canvas.pack(side="left", fill="both", expand=True)
            items_frame = tk_mod.Frame(scroll_canvas, bg=p.popup_bg, bd=0, highlightthickness=0)
            win_id = scroll_canvas.create_window((0, 0), window=items_frame, anchor="nw", width=w)

            cur_val = str(self._var.get())
            selected_idx = 0
            row_widgets: list[Any] = []
            row_bind_targets: list[Any] = []
            row_meta: list[dict[str, Any]] = []
            self._popup_icon_refs = []
            dl_icon_photo = (
                self._render_download_icon(pop, size=14, color_hex=p.muted)
                if has_any_dimmed
                else None
            )
            if dl_icon_photo is not None:
                self._popup_icon_refs.append(dl_icon_photo)
            for idx, val in enumerate(self._values):
                is_cur = val == cur_val
                is_dimmed = bool(self._option_dimmed.get(val, False)) and not is_cur
                hint_txt = str(self._option_right_hints.get(val, "") or "") if is_dimmed else ""
                if is_cur:
                    selected_idx = idx
                row_icon = self._get_option_icon(val, master=pop, dimmed=is_dimmed) if has_any_icons else None
                if row_icon is not None:
                    self._popup_icon_refs.append(row_icon)
                    row_kw = {
                        "image": row_icon,
                        "compound": "left",
                        "text": f"  {val}",
                        "padx": 10,
                    }
                else:
                    row_kw = {
                        "text": f"  {val}",
                        "padx": 6,
                    }
                base_bg = p.tree_sel_bg if is_cur else p.popup_bg
                hover_bg = p.tree_sel_bg if is_cur else p.popup_hover
                if is_cur:
                    row_fg = p.accent_gold if p.is_dark else p.tree_sel_fg
                    row_font = (p.font_family, 9, "bold")
                elif is_dimmed:
                    row_fg = p.muted
                    row_font = (p.font_family, 9)
                else:
                    row_fg = p.fg
                    row_font = (p.font_family, 9)

                if has_any_dimmed:
                    row_frame = tk_mod.Frame(
                        items_frame,
                        bg=base_bg,
                        bd=0,
                        highlightthickness=0,
                        cursor="hand2",
                        height=30,
                    )
                    row_frame.pack(fill="x", padx=3, pady=1)
                    row_frame.pack_propagate(False)
                    left_lbl = tk_mod.Label(
                        row_frame,
                        anchor="w",
                        bg=base_bg,
                        fg=row_fg,
                        font=row_font,
                        cursor="hand2",
                        **row_kw,
                    )
                    left_lbl.pack(side="left", fill="both", expand=True)
                    child_widgets: list[Any] = [row_frame, left_lbl]
                    if is_dimmed:
                        if dl_icon_photo is not None:
                            dl_lbl = tk_mod.Label(
                                row_frame,
                                image=dl_icon_photo,
                                bg=base_bg,
                                bd=0,
                                padx=4,
                                cursor="hand2",
                            )
                        else:
                            dl_lbl = tk_mod.Label(
                                row_frame,
                                text="↓",
                                bg=base_bg,
                                fg=p.muted,
                                font=(p.font_family, 9, "bold"),
                                padx=4,
                                cursor="hand2",
                            )
                        dl_lbl.pack(side="right", padx=(2, 8))
                        child_widgets.append(dl_lbl)
                        if hint_txt:
                            hint_lbl = tk_mod.Label(
                                row_frame,
                                text=hint_txt,
                                bg=base_bg,
                                fg=p.muted,
                                font=(p.font_family, 8),
                                cursor="hand2",
                            )
                            hint_lbl.pack(side="right", padx=(4, 2))
                            child_widgets.append(hint_lbl)

                    def _apply_row_bg(widgets, col: str) -> None:
                        for w_item in widgets:
                            try:
                                w_item.configure(bg=col)
                            except Exception:
                                pass

                    for w_item in child_widgets:
                        w_item.bind("<Enter>", lambda _e, ws=child_widgets, c=hover_bg: _apply_row_bg(ws, c))
                        w_item.bind("<Leave>", lambda _e, ws=child_widgets, c=base_bg: _apply_row_bg(ws, c))
                        w_item.bind("<ButtonRelease-1>", lambda _e, v=val: self._choose(v))
                        row_bind_targets.append(w_item)
                    row_widgets.append(row_frame)
                else:
                    row = tk_mod.Label(
                        items_frame,
                        anchor="w",
                        bg=base_bg,
                        fg=row_fg,
                        font=row_font,
                        pady=5,
                        cursor="hand2",
                        **row_kw,
                    )
                    row.pack(fill="x", padx=3, pady=1)
                    row.bind("<Enter>", lambda _e, r=row, c=is_cur: r.configure(bg=p.tree_sel_bg if c else p.popup_hover))
                    row.bind("<Leave>", lambda _e, r=row, c=is_cur: r.configure(bg=p.tree_sel_bg if c else p.popup_bg))
                    row.bind("<ButtonRelease-1>", lambda _e, v=val: self._choose(v))
                    row_widgets.append(row)
                    row_bind_targets.append(row)
                row_meta.append({
                    "value": val,
                    "dimmed": is_dimmed,
                    "has_download_icon": is_dimmed,
                    "hint": hint_txt,
                })

            # Measure exact per-row height so visible viewport is ALWAYS an exact integer
            # multiple of row height (NEVER slices the last visible item in half!).
            items_frame.update_idletasks()
            measured_row_h = max(
                28,
                max((int(rw.winfo_reqheight()) + 2 for rw in row_widgets), default=30),
            )
            # Lock every row to uniform height so scroll steps & height math are 100% exact.
            # NOTE: On Tk Labels with an image, height= is in PIXELS (not text lines!).
            for rw in row_widgets:
                try:
                    if has_any_dimmed:
                        rw.configure(height=max(28, measured_row_h - 2))
                    elif has_any_icons:
                        rw.configure(height=max(26, measured_row_h - 4))
                    else:
                        rw.configure(height=1)
                except Exception:
                    pass
            items_frame.update_idletasks()
            total_items_h = max(measured_row_h * len(row_widgets), int(items_frame.winfo_reqheight()))
            actual_row_h = max(24, round(total_items_h / max(1, len(row_widgets))))

            work_left, work_top, work_right, work_bottom = self._popup_work_area(self)

            chrome_h = (border_px + list_pad_y) * 2
            anchor_x = int(self.winfo_rootx())
            anchor_top = int(self.winfo_rooty())
            anchor_bot = anchor_top + int(self.winfo_height())
            gap_y = 4
            # Always evaluate against the full monitor work area (rcWork), NEVER the
            # parent dialog height, so dropdowns inside short dialogs (e.g. Onboarding)
            # open cleanly DOWNWARD instead of flipping over the dialog titlebar/logo.
            avail_below_scr = max(0, (work_bottom - 8) - (anchor_bot + gap_y) - chrome_h)
            avail_above_scr = max(0, (anchor_top - gap_y) - (work_top + 8) - chrome_h)

            desired_rows = min(len(self._values), self._MAX_VISIBLE_ROWS)
            needed_h = desired_rows * actual_row_h
            open_upward = False
            if avail_below_scr >= needed_h:
                visible_rows = desired_rows
            elif avail_above_scr > avail_below_scr:
                open_upward = True
                max_fit = max(1, avail_above_scr // actual_row_h)
                visible_rows = min(desired_rows, max_fit)
            else:
                max_fit = max(1, avail_below_scr // actual_row_h)
                visible_rows = min(desired_rows, max_fit)

            # Exact integer multiple of actual_row_h -> zero half-sliced row at bottom edge!
            list_h = visible_rows * actual_row_h
            scrollable = len(self._values) > visible_rows
            scrollbar_w = 0
            popup_sb = None
            if scrollable:
                # Slim arrowless theme-styled Canvas scrollbar (never classic Win95 gray
                # ttk.Scrollbar arrows, even before ManagerWindow ttk.Style is configured).
                sb_w = 10
                trough_col = p.popup_bg
                thumb_col = "#5E5245" if p.is_dark else "#C6BCB0"
                thumb_hover_col = p.accent_gold if p.is_dark else "#9E9284"

                class _CozyPopupScrollbar(tk_mod.Canvas):
                    def __init__(self, parent_widget):
                        super().__init__(
                            parent_widget,
                            width=sb_w,
                            height=list_h,
                            bg=trough_col,
                            bd=0,
                            highlightthickness=0,
                            cursor="hand2",
                        )
                        self._lo = 0.0
                        self._hi = 1.0
                        self._hover = False
                        self._dragging = False
                        self._drag_offset = 0.0
                        self.bind("<Enter>", self._on_enter)
                        self.bind("<Leave>", self._on_leave)
                        self.bind("<ButtonPress-1>", self._on_press)
                        self.bind("<B1-Motion>", self._on_drag)
                        self.bind("<ButtonRelease-1>", self._on_release)
                        self.bind("<Configure>", lambda _e: self._draw())

                    def set(self, lo, hi) -> None:
                        try:
                            self._lo = max(0.0, min(1.0, float(lo)))
                            self._hi = max(self._lo, min(1.0, float(hi)))
                        except (TypeError, ValueError):
                            self._lo, self._hi = 0.0, 1.0
                        self._draw()

                    def _thumb_bounds(self) -> tuple[float, float, float]:
                        h = max(24.0, float(self.winfo_height() or list_h))
                        pad = 2.0
                        usable = max(12.0, h - pad * 2.0)
                        frac = max(0.12, self._hi - self._lo)
                        th = max(22.0, min(usable, usable * frac))
                        span = max(1.0, usable - th)
                        ratio = self._lo / max(1e-6, 1.0 - (self._hi - self._lo)) if (self._hi - self._lo) < 0.999 else 0.0
                        y0 = pad + span * max(0.0, min(1.0, ratio))
                        return y0, y0 + th, usable

                    def _draw(self) -> None:
                        self.delete("all")
                        if (self._hi - self._lo) >= 0.999:
                            return
                        y0, y1, _usable = self._thumb_bounds()
                        col = thumb_hover_col if (self._hover or self._dragging) else thumb_col
                        x0, x1 = 2.0, float(sb_w - 2)
                        r = max(2.0, (x1 - x0) / 2.0)
                        # Pill-shaped slim thumb
                        self.create_oval(x0, y0, x1, y0 + r * 2, fill=col, outline="")
                        self.create_oval(x0, y1 - r * 2, x1, y1, fill=col, outline="")
                        if y1 - y0 > r * 2:
                            self.create_rectangle(x0, y0 + r, x1, y1 - r, fill=col, outline="")

                    def _on_enter(self, _e) -> None:
                        self._hover = True
                        self._draw()

                    def _on_leave(self, _e) -> None:
                        self._hover = False
                        self._draw()

                    def _on_press(self, e) -> None:
                        y0, y1, usable = self._thumb_bounds()
                        y = float(e.y)
                        th = y1 - y0
                        if y0 <= y <= y1:
                            self._dragging = True
                            self._drag_offset = y - y0
                        else:
                            self._dragging = True
                            self._drag_offset = th / 2.0
                            self._scroll_to_y(y - self._drag_offset, th, usable)
                        self._draw()

                    def _on_drag(self, e) -> None:
                        if not self._dragging:
                            return
                        y0, y1, usable = self._thumb_bounds()
                        self._scroll_to_y(float(e.y) - self._drag_offset, y1 - y0, usable)

                    def _on_release(self, _e) -> None:
                        self._dragging = False
                        self._draw()

                    def _scroll_to_y(self, top_y: float, th: float, usable: float) -> None:
                        span = max(1.0, usable - th)
                        ratio = max(0.0, min(1.0, (top_y - 2.0) / span))
                        visible_frac = max(0.01, min(1.0, self._hi - self._lo))
                        target_lo = ratio * max(0.0, 1.0 - visible_frac)
                        try:
                            scroll_canvas.yview_moveto(target_lo)
                        except Exception:
                            pass

                popup_sb = _CozyPopupScrollbar(list_holder)
                popup_sb.pack(side="right", fill="y", padx=(2, 1))
                scroll_canvas.configure(yscrollcommand=popup_sb.set)
                scrollbar_w = sb_w + 3

            canvas_w = max(120, w - scrollbar_w)
            scroll_canvas.configure(width=canvas_w, height=list_h)
            scroll_canvas.itemconfigure(win_id, width=canvas_w)
            items_frame.update_idletasks()
            scroll_canvas.configure(scrollregion=(0, 0, canvas_w, total_items_h))

            if scrollable and selected_idx > 0:
                max_top = max(0, len(self._values) - visible_rows)
                start_row = min(max_top, max(0, selected_idx - visible_rows // 2))
                scroll_canvas.yview_moveto(start_row / float(max(1, len(self._values))))

            pop._is_dropdown_popup = True
            pop._dropdown_scroll_canvas = scroll_canvas
            pop._dropdown_scrollable = scrollable
            pop._dropdown_scrollbar = popup_sb
            pop._dropdown_visible_rows = visible_rows
            pop._dropdown_row_height = actual_row_h
            pop._dropdown_opened_upward = open_upward
            pop._dropdown_row_meta = row_meta

            if scrollable:
                _popup_accum = [0.0]

                def _on_popup_wheel(e, _c=scroll_canvas, _acc=_popup_accum):
                    try:
                        d = int(getattr(e, "delta", 0))
                    except (TypeError, ValueError):
                        d = 0
                    if d == 0:
                        rn = getattr(e, "num", None)
                        d = 120 if rn in (4, "4") else (-120 if rn in (5, "5") else 0)
                    if d == 0:
                        return "break"
                    if _acc[0] * d > 0:
                        _acc[0] = 0.0
                    _acc[0] += -d / 40.0
                    steps = int(_acc[0])
                    if steps != 0:
                        _acc[0] -= steps
                        _c.yview_scroll(steps, "units")
                    return "break"

                wheel_targets = [pop, inner, list_holder, scroll_canvas, items_frame, *row_bind_targets]
                if popup_sb is not None:
                    wheel_targets.append(popup_sb)
                for _w in wheel_targets:
                    _w.bind("<MouseWheel>", _on_popup_wheel, add="+")
                    _w.bind("<Button-4>", _on_popup_wheel, add="+")
                    _w.bind("<Button-5>", _on_popup_wheel, add="+")

            pop_w = canvas_w + scrollbar_w + border_px * 2 + 4
            pop_h = list_h + chrome_h
            rx = anchor_x
            if open_upward:
                ry = max(work_top + 8, anchor_top - pop_h - gap_y)
            else:
                ry = min(work_bottom - pop_h - 8, anchor_bot + gap_y)
                ry = max(work_top + 8, ry)
            if rx + pop_w + 8 > work_right:
                rx = max(work_left + 8, work_right - pop_w - 8)
            if rx < work_left + 8:
                rx = work_left + 8

            pop.geometry(f"{pop_w}x{pop_h}+{rx}+{ry}")
            pop.deiconify()
            pop.update_idletasks()
            if sys.platform == "win32":
                try:
                    apply_rounded_window_region(int(pop.winfo_id()), pop_w, pop_h, 10)
                except Exception:
                    pass
            pop.lift()
            pop.focus_force()
            def _close_and_refocus(_e=None) -> str:
                self._close_popup()
                try:
                    self.focus_set()
                except Exception:
                    pass
                return "break"

            pop.bind("<Escape>", _close_and_refocus)
            pop.bind("<Down>", lambda _e: self._step_value(1))
            pop.bind("<Up>", lambda _e: self._step_value(-1))
            pop.bind("<Return>", _close_and_refocus)
            pop.bind("<FocusOut>", lambda _e: self.after(20, self._check_focus_close))

        def _check_focus_close(self) -> None:
            pop = self._popup
            if pop is None:
                return
            try:
                focused = pop.focus_get()
                if focused is None or focused.winfo_toplevel() != pop:
                    self._close_popup()
            except Exception:
                self._close_popup()

    class CozySlider(tk_mod.Canvas):
        """HoYoPlay-style smooth honey-gold horizontal slider bound to ``tk.DoubleVar``."""

        def __init__(
            self,
            master,
            *,
            variable,
            from_: float = 20.0,
            to: float = 100.0,
            command: Callable[[], None] | None = None,
            on_release: Callable[[], None] | None = None,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            width: int = 260,
            height: int = 26,
            step: float = 1.0,
        ) -> None:
            self._var = variable
            self._from = float(from_)
            self._to = float(to)
            self._step = max(1.0, float(step))
            self._command = command
            self._on_release_cb = on_release
            self._palette = palette
            self._parent_bg = parent_bg
            self._width = width
            self._height = height
            self._hovered = False
            self._focused = False
            self._dragging = False
            self._last_size: tuple[int, int] = (0, 0)
            bg = parent_bg or palette.card_bg
            super().__init__(
                master, width=width, height=height, bg=bg, bd=0,
                highlightthickness=0, takefocus=1, cursor="hand2",
            )
            self.bind("<Enter>", lambda _e: self._set_hover(True))
            self.bind("<Leave>", lambda _e: self._set_hover(False))
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<B1-Motion>", self._on_drag)
            self.bind("<ButtonRelease-1>", self._on_release)
            self.bind("<FocusIn>", lambda _e: self._set_focus(True))
            self.bind("<FocusOut>", lambda _e: self._set_focus(False))
            key_step = self._step if self._step > 1.0 else 5.0
            self.bind("<Left>", lambda _e, s=key_step: self._step_by(-s))
            self.bind("<Down>", lambda _e, s=key_step: self._step_by(-s))
            self.bind("<Right>", lambda _e, s=key_step: self._step_by(s))
            self.bind("<Up>", lambda _e, s=key_step: self._step_by(s))
            self.bind("<Home>", lambda _e: self._set_exact(self._from))
            self.bind("<End>", lambda _e: self._set_exact(self._to))
            self.bind("<Configure>", self._on_configure)
            self._trace_id = self._var.trace_add("write", lambda *_: self._safe_redraw())
            self.bind("<Destroy>", self._on_destroy)
            self._redraw()

        def _on_configure(self, event) -> None:
            size = (int(getattr(event, "width", 0)), int(getattr(event, "height", 0)))
            if size == self._last_size:
                return
            self._last_size = size
            self._redraw()

        def _on_destroy(self, _e) -> None:
            try:
                self._var.trace_remove("write", self._trace_id)
            except Exception:
                pass

        def _safe_redraw(self) -> None:
            try:
                if self.winfo_exists():
                    self._redraw()
            except Exception:
                pass

        def _set_hover(self, val: bool) -> None:
            self._hovered = val
            self._redraw()

        def _set_focus(self, val: bool) -> None:
            self._focused = val
            self._redraw()

        def _snap(self, value: float) -> float:
            clamped = max(self._from, min(self._to, float(value)))
            if self._step > 1.0:
                snapped = self._from + round((clamped - self._from) / self._step) * self._step
                return float(round(max(self._from, min(self._to, snapped))))
            return float(round(clamped))

        def _write_var(self, value: float) -> None:
            if isinstance(self._var, tk_mod.IntVar):
                self._var.set(int(round(value)))
            else:
                self._var.set(float(value))

        def _set_exact(self, value: float) -> str:
            self._write_var(self._snap(value))
            if self._command is not None:
                self._command()
            return "break"

        def _step_by(self, delta: float) -> str:
            return self._set_exact(float(self._var.get()) + float(delta))

        def _set_from_x(self, x: float) -> None:
            actual_w = int(self.winfo_width())
            w = actual_w if actual_w > 1 else self._width
            pad = 12.0
            span = max(1.0, w - 2 * pad)
            ratio = max(0.0, min(1.0, (x - pad) / span))
            val = self._snap(self._from + ratio * (self._to - self._from))
            self._write_var(val)
            if self._command is not None:
                self._command()

        def _on_press(self, event) -> None:
            self._dragging = True
            self._set_from_x(event.x)

        def _on_drag(self, event) -> None:
            if self._dragging:
                self._set_from_x(event.x)

        def _on_release(self, _event) -> None:
            was_dragging = self._dragging
            self._dragging = False
            self._redraw()
            if was_dragging and self._on_release_cb is not None:
                self._on_release_cb()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = bg
            super().configure(bg=bg)
            self._redraw()

        apply_theme = apply_palette

        def _redraw(self) -> None:
            p = self._palette
            actual_w = int(self.winfo_width())
            w = actual_w if actual_w > 1 else self._width
            h = self._height
            cy = h / 2.0
            pad = 12.0
            span = max(1.0, w - 2 * pad)
            val = max(self._from, min(self._to, float(self._var.get())))
            ratio = (val - self._from) / max(1e-6, (self._to - self._from))
            tx = pad + ratio * span

            self.delete("all")
            # Background track
            self.create_line(pad, cy, w - pad, cy, fill=p.toggle_off_bg, width=6, capstyle="round")
            # Active gold fill
            if tx > pad + 1:
                self.create_line(pad, cy, tx, cy, fill=p.accent_gold, width=6, capstyle="round")
            # Hover / focus halo
            if self._hovered or self._dragging or self._focused:
                self.create_oval(tx - 11, cy - 11, tx + 11, cy + 11, fill=p.badge_bg, outline="")
            # Thumb
            self.create_oval(tx - 7.5, cy - 7.5, tx + 7.5, cy + 7.5, fill=p.accent_gold, outline=p.accent_gold_fg, width=1.6)
            self.create_oval(tx - 3, cy - 3, tx + 3, cy + 3, fill=p.accent_gold_fg, outline="")
            if self._focused:
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, 8, fill="", outline=p.accent_gold, width=1.5)

    class LiveStatusPill(tk_mod.Canvas):
        """Top-right single HoYoPlay rounded pill badge with anti-aliased live status dot."""

        def __init__(
            self,
            master,
            *,
            palette: ManagerPalette,
            parent_bg: str | None = None,
        ) -> None:
            self._palette = palette
            self._parent_bg = parent_bg
            self._state_key = "not_found"
            self._dot_hex = palette.status_red_dot
            self._text = ""
            self._photo = None
            self._box_h = 28
            self._box_w = 148
            bg = parent_bg or palette.header_bg
            super().__init__(master, width=self._box_w, height=self._box_h, bg=bg, bd=0, highlightthickness=0)

        def set_status(self, state_key: str, dot_hex: str, text: str) -> None:
            if (
                state_key == self._state_key
                and dot_hex == self._dot_hex
                and text == self._text
                and self._photo is not None
            ):
                return
            self._state_key = state_key
            self._dot_hex = dot_hex
            self._text = text
            tw = _measure_text_px(self, text, self._palette.font_family, 9, bold=True)
            self._box_w = max(124, tw + 40)
            super().configure(width=self._box_w, height=self._box_h)
            self._redraw()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.header_bg)
            self._parent_bg = bg
            super().configure(bg=bg)
            self._redraw()

        apply_theme = apply_palette

        def _redraw(self) -> None:
            p = self._palette
            w, h = self._box_w, self._box_h
            parent_bg = self._parent_bg or p.header_bg
            if self._state_key == "connected":
                fill, border, fg = p.status_green_bg, p.status_green_border, p.status_green_fg
            elif self._state_key in ("waiting_overlay", "connecting"):
                fill, border, fg = p.status_amber_bg, p.status_amber_border, p.status_amber_fg
            else:
                fill, border, fg = p.status_red_bg, p.status_red_border, p.status_red_fg

            self.delete("all")
            self._photo = _render_live_status_pill_photo(
                self, w, h, bg_hex=parent_bg, fill_hex=fill, border_hex=border, dot_hex=self._dot_hex,
            )
            if self._photo is not None:
                self.create_image(0, 0, anchor="nw", image=self._photo)
            else:
                _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, h / 2, fill=fill, outline=border)
                cy = h / 2.0
                self.create_oval(11, cy - 4.0, 19, cy + 4.0, fill=self._dot_hex, outline="")

            self.create_text(27, h / 2.0, text=self._text, anchor="w", fill=fg, font=(p.font_family, 9, "bold"))

    class WindowChromeButton(tk_mod.Canvas):
        """HoYoPlay frameless window control button (minimize / close) with supersampled icon."""

        def __init__(
            self,
            master,
            *,
            kind: str,
            command: Callable[[], None] | None = None,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            width: int = 36,
            height: int = 28,
        ) -> None:
            self._kind = kind
            self._command = command
            self._palette = palette
            self._parent_bg = parent_bg
            self._width = width
            self._height = height
            self._hovered = False
            self._pressed = False
            self._photo = None
            bg = parent_bg or palette.header_bg
            super().__init__(
                master, width=width, height=height, bg=bg, bd=0, highlightthickness=0, cursor="hand2",
            )
            self.bind("<Enter>", self._on_enter)
            self.bind("<Leave>", self._on_leave)
            self.bind("<ButtonPress-1>", self._on_press)
            self.bind("<ButtonRelease-1>", self._on_release)
            self._redraw()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.header_bg)
            self._parent_bg = bg
            super().configure(bg=bg)
            self._redraw()

        apply_theme = apply_palette

        def _colors(self) -> tuple[str | None, str]:
            p = self._palette
            if self._kind == "close":
                if self._pressed:
                    return ("#A63A3A", "#FFFFFF")
                if self._hovered:
                    return ("#C94A4A" if p.is_dark else "#DC4C4C", "#FFFFFF")
                return (None, p.fg_secondary)
            if self._pressed:
                return (p.card_alt, p.fg)
            if self._hovered:
                return (p.pill_hover, p.fg)
            return (None, p.fg_secondary)

        def _redraw(self) -> None:
            p = self._palette
            w, h = self._width, self._height
            bg = self._parent_bg or p.header_bg
            tile_fill, icon_hex = self._colors()
            self.delete("all")
            self._photo = _render_window_chrome_btn_photo(
                self, self._kind, w, h, bg_hex=bg, tile_fill=tile_fill, icon_hex=icon_hex, radius=7,
            )
            if self._photo is not None:
                self.create_image(0, 0, anchor="nw", image=self._photo)
            else:
                if tile_fill:
                    _draw_canvas_rounded_box(self, 1, 1, w - 1, h - 1, 7, fill=tile_fill)
                cx, cy = w / 2.0, h / 2.0
                if self._kind == "close":
                    self.create_line(cx - 4.5, cy - 4.5, cx + 4.5, cy + 4.5, fill=icon_hex, width=1.6)
                    self.create_line(cx + 4.5, cy - 4.5, cx - 4.5, cy + 4.5, fill=icon_hex, width=1.6)
                else:
                    self.create_line(cx - 5.0, cy, cx + 5.0, cy, fill=icon_hex, width=1.6)

        def _on_enter(self, _e=None) -> None:
            self._hovered = True
            self._redraw()

        def _on_leave(self, _e=None) -> None:
            self._hovered = False
            self._redraw()

        def _on_press(self, _e=None) -> None:
            self._pressed = True
            self._redraw()

        def _on_release(self, event=None) -> None:
            was_pressed = self._pressed
            self._pressed = False
            self._redraw()
            if not was_pressed or self._command is None:
                return
            eff_w = max(int(self.winfo_width()), self._width)
            eff_h = max(int(self.winfo_height()), self._height)
            tol = 12
            if event is None or (-tol <= event.x <= eff_w + tol and -tol <= event.y <= eff_h + tol):
                self._command()

    class NavRailButton(tk_mod.Canvas):
        """HoYoPlay Left Navigation Rail rounded icon tile with active gold indicator."""

        def __init__(
            self,
            master,
            *,
            icon_kind: str,
            label: str,
            command: Callable[[], None] | None = None,
            on_hover: Callable[[bool], None] | None = None,
            palette: ManagerPalette,
            width: int = 64,
            height: int = 48,
        ) -> None:
            self._icon_kind = icon_kind
            self._label = label
            self._command = command
            self._on_hover = on_hover
            self._palette = palette
            self._width = width
            self._height = height
            self._active = False
            self._hovered = False
            self._badge = False
            self._photo = None
            super().__init__(
                master,
                width=width,
                height=height,
                bg=palette.rail_bg,
                bd=0,
                highlightthickness=0,
                cursor="hand2",
                takefocus=True,
            )
            self.bind("<Enter>", self._handle_enter)
            self.bind("<Leave>", self._handle_leave)
            self.bind("<ButtonPress-1>", self._handle_press)
            self.bind("<ButtonRelease-1>", self._handle_release)
            self.bind("<Return>", self._handle_activate)
            self.bind("<space>", self._handle_activate)
            self._redraw()

        @property
        def label(self) -> str:
            return self._label

        def set_active(self, active: bool) -> None:
            flag = bool(active)
            if flag != self._active:
                self._active = flag
                self._redraw()

        def set_badge(self, visible: bool) -> None:
            flag = bool(visible)
            if flag != self._badge:
                self._badge = flag
                self._redraw()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            super().configure(bg=_resolve_live_parent_bg(self, parent_bg, palette.rail_bg))
            self._redraw()

        apply_theme = apply_palette

        def _redraw(self) -> None:
            p = self._palette
            w, h = self._width, self._height
            if self._active:
                tile_fill = p.rail_active_bg
                tile_border = p.rail_active_border
                icon_hex = p.rail_active_fg
                indicator_hex = p.accent_gold
            elif self._hovered:
                tile_fill = p.rail_hover_bg
                tile_border = None
                icon_hex = p.fg
                indicator_hex = None
            else:
                tile_fill = None
                tile_border = None
                icon_hex = p.rail_icon_fg
                indicator_hex = None

            badge_hex = p.status_red_dot if self._badge else None
            self.delete("all")
            self._photo = _render_nav_rail_tile_photo(
                self,
                self._icon_kind,
                w,
                h,
                bg_hex=p.rail_bg,
                tile_fill=tile_fill,
                tile_border=tile_border,
                icon_hex=icon_hex,
                indicator_hex=indicator_hex,
                badge_hex=badge_hex,
            )
            if self._photo is not None:
                self.create_image(0, 0, anchor="nw", image=self._photo)
            else:
                if tile_fill:
                    _draw_canvas_rounded_box(self, 11, 3, w - 11, h - 3, 11, fill=tile_fill, outline=tile_border or "")
                if indicator_hex:
                    self.create_rectangle(3, 14, 6, h - 14, fill=indicator_hex, outline="")
                fallback_glyph = {"nav_history": "H", "nav_orders": "O", "nav_profile": "P", "nav_settings": "S"}.get(self._icon_kind, "•")
                self.create_text(w / 2.0, h / 2.0, text=fallback_glyph, fill=icon_hex, font=(p.font_family, 11, "bold"))

        def _handle_enter(self, _e=None) -> None:
            self._hovered = True
            self._redraw()
            if self._on_hover is not None:
                self._on_hover(True)

        def _handle_leave(self, _e=None) -> None:
            self._hovered = False
            self._redraw()
            if self._on_hover is not None:
                self._on_hover(False)

        def _handle_press(self, _e=None) -> None:
            self._pressed = True
            if self._on_hover is not None:
                self._on_hover(False)

        def _handle_release(self, event=None) -> None:
            self._pressed = False
            if event is not None:
                eff_w = max(int(self.winfo_width()), self._width)
                eff_h = max(int(self.winfo_height()), self._height)
                tol = 12
                if not (-tol <= event.x <= eff_w + tol and -tol <= event.y <= eff_h + tol):
                    return
            if self._command is not None:
                self._command()

        def _handle_activate(self, _e=None) -> None:
            if self._command is not None:
                self._command()

    class SegmentedTabBar(tk_mod.Frame):
        """Cozy segmented pill tab bar + stacked content container (ttk.Notebook-compatible API)."""

        def __init__(
            self,
            master,
            *,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            on_change: Callable[[int], None] | None = None,
            freeze_ctx: Callable[[], Any] | None = None,
        ) -> None:
            self._palette = palette
            self._parent_bg = parent_bg
            self._on_change = on_change
            self._freeze_ctx = freeze_ctx
            self._tabs: list[tuple[str, Any]] = []
            self._labels: list[str] = []
            self._tab_btns: list[tk_mod.Canvas] = []
            self._tab_photos: list[object] = []
            self._tab_badges: dict[int, bool] = {}
            self._hovered_idx: int | None = None
            self._active_idx: int = 0
            bg = parent_bg or palette.window_bg
            super().__init__(master, bg=bg, bd=0, highlightthickness=0)

            self._bar_host = tk_mod.Frame(self, bg=bg, bd=0, highlightthickness=0)
            self._bar_host.pack(fill="x", pady=(0, 10))
            self._track = tk_mod.Canvas(self._bar_host, height=40, bg=bg, bd=0, highlightthickness=0)
            self._track.pack(side="left")
            self._track_photo = None
            self._tab_rects: list[tuple[int, float, float, float, float]] = []
            self._track.bind("<Motion>", self._on_motion)
            self._track.bind("<Leave>", self._on_leave)
            self._track.bind("<ButtonRelease-1>", self._on_click)

            self._content = tk_mod.Frame(self, bg=bg, bd=0, highlightthickness=0)
            self._content.pack(fill="both", expand=True)

        @property
        def content_parent(self):
            return self._content

        def add(self, frame, *, text: str) -> None:
            idx = len(self._tabs)
            tab_id = f"tab_{idx}"
            self._tabs.append((tab_id, frame))
            self._labels.append(text.strip())
            if idx == self._active_idx:
                frame.pack(in_=self._content, fill="both", expand=True)
            self._redraw_track()

        def tabs(self) -> tuple[str, ...]:
            return tuple(tid for tid, _ in self._tabs)

        def index(self, tab_id: Any) -> int:
            if isinstance(tab_id, int):
                return tab_id
            for idx, (tid, frame) in enumerate(self._tabs):
                if tab_id is frame or tab_id == tid or str(tab_id) == str(frame):
                    return idx
            return self._active_idx

        def select(self, tab_id: str | int | None = None):
            if tab_id is None:
                return self._tabs[self._active_idx][0] if self._tabs else ""
            target = self.index(tab_id)
            if not (0 <= target < len(self._tabs)):
                return self._tabs[self._active_idx][0] if self._tabs else ""
            if target != self._active_idx:
                ctx = self._freeze_ctx() if self._freeze_ctx is not None else None
                if ctx is not None:
                    ctx.__enter__()
                try:
                    for _tid, frame in self._tabs:
                        frame.pack_forget()
                    self._active_idx = target
                    self._tabs[target][1].pack(in_=self._content, fill="both", expand=True)
                    self._redraw_track()
                    if self._on_change is not None:
                        self._on_change(target)
                finally:
                    if ctx is not None:
                        ctx.__exit__(None, None, None)
            else:
                # Ensure visible
                if not self._tabs[target][1].winfo_ismapped():
                    self._tabs[target][1].pack(in_=self._content, fill="both", expand=True)
            return self._tabs[self._active_idx][0]

        def set_tab_badge(self, tab_index: int, show_dot: bool) -> None:
            flag = bool(show_dot)
            if self._tab_badges.get(tab_index, False) != flag:
                self._tab_badges[tab_index] = flag
                self._redraw_track()

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.window_bg)
            self._parent_bg = bg
            self.configure(bg=bg)
            self._bar_host.configure(bg=bg)
            self._track.configure(bg=bg)
            self._content.configure(bg=bg)
            for _tid, frame in self._tabs:
                frame.configure(bg=bg)
            self._redraw_track()

        apply_theme = apply_palette

        def _redraw_track(self) -> None:
            p = self._palette
            parent_bg = self._parent_bg or p.window_bg
            self._track.delete("all")
            self._tab_rects.clear()
            self._tab_photos.clear()
            if not self._labels:
                return

            pad = 4
            gap = 4
            pill_h = 32
            track_h = 40
            widths = [
                max(106, _measure_text_px(self._track, lbl, p.font_family, 10, bold=True) + 34)
                for lbl in self._labels
            ]
            total_w = pad * 2 + sum(widths) + gap * max(0, len(widths) - 1)
            self._track.configure(width=total_w, height=track_h)

            self._track_photo = _render_rounded_photo(
                self._track, total_w, track_h, 12,
                fill=p.card_bg, outline=p.card_border, bg_fill=parent_bg, outline_width=1,
            )
            if self._track_photo is not None:
                self._track.create_image(0, 0, anchor="nw", image=self._track_photo)
            else:
                _draw_canvas_rounded_box(self._track, 1, 1, total_w - 1, track_h - 1, 12, fill=p.card_bg, outline=p.card_border)

            x = pad
            for idx, (lbl, pw) in enumerate(zip(self._labels, widths)):
                x1, y1, x2, y2 = x, pad, x + pw, pad + pill_h
                active = idx == self._active_idx
                hovered = idx == self._hovered_idx
                if active:
                    photo = _render_rounded_photo(
                        self._track, pw, pill_h, 9,
                        fill=p.pill_active_bg, outline=p.pill_active_bg, bg_fill=p.card_bg, outline_width=0,
                    )
                    if photo is not None:
                        self._tab_photos.append(photo)
                        self._track.create_image(x1, y1, anchor="nw", image=photo)
                    else:
                        _draw_canvas_rounded_box(self._track, x1, y1, x2, y2, 9, fill=p.pill_active_bg)
                    fg = p.pill_active_fg
                    font_spec = (p.font_family, 10, "bold")
                elif hovered:
                    photo = _render_rounded_photo(
                        self._track, pw, pill_h, 9,
                        fill=p.pill_hover, outline=p.pill_hover, bg_fill=p.card_bg, outline_width=0,
                    )
                    if photo is not None:
                        self._tab_photos.append(photo)
                        self._track.create_image(x1, y1, anchor="nw", image=photo)
                    else:
                        _draw_canvas_rounded_box(self._track, x1, y1, x2, y2, 9, fill=p.pill_hover)
                    fg = p.fg
                    font_spec = (p.font_family, 10, "bold")
                else:
                    fg = p.muted
                    font_spec = (p.font_family, 10, "bold")
                self._track.create_text((x1 + x2) / 2.0, (y1 + y2) / 2.0, text=lbl, fill=fg, font=font_spec)
                if self._tab_badges.get(idx, False):
                    dx, dy = x2 - 10, y1 + 9
                    self._track.create_oval(dx - 4, dy - 4, dx + 4, dy + 4, fill=p.status_red_dot, outline=p.card_bg, width=1.2)
                self._tab_rects.append((idx, x1, y1, x2, y2))
                x += pw + gap

        def _hit(self, mx: float, my: float) -> int | None:
            for idx, x1, y1, x2, y2 in self._tab_rects:
                if x1 <= mx <= x2 and y1 <= my <= y2:
                    return idx
            return None

        def _on_motion(self, event) -> None:
            hit = self._hit(event.x, event.y)
            if hit != self._hovered_idx:
                self._hovered_idx = hit
                self._track.configure(cursor="hand2" if hit is not None else "")
                self._redraw_track()

        def _on_leave(self, _e) -> None:
            if self._hovered_idx is not None:
                self._hovered_idx = None
                self._track.configure(cursor="")
                self._redraw_track()

        def _on_click(self, event) -> None:
            hit = self._hit(event.x, event.y)
            if hit is not None:
                self.select(hit)

    class CozyProgressBar(tk_mod.Canvas):
        """Petit Planet cozy rounded capsule progress bar (determinate & indeterminate)."""

        def __init__(
            self,
            master,
            *,
            palette: ManagerPalette,
            parent_bg: str | None = None,
            height: int = 12,
        ) -> None:
            self._palette = palette
            self._parent_bg = parent_bg
            self._height = max(8, int(height))
            self._fraction: float = 0.0
            self._indeterminate: bool = False
            self._pulse_pos: float = 0.0
            self._pulse_job: str | None = None
            bg = parent_bg or palette.card_bg
            super().__init__(master, height=self._height, bg=bg, bd=0, highlightthickness=0)
            self.bind("<Configure>", lambda _e: self._redraw())
            self.bind("<Destroy>", self._on_destroy)
            self._redraw()

        def _on_destroy(self, _e=None) -> None:
            self._stop_pulse()

        def _stop_pulse(self) -> None:
            if self._pulse_job is not None:
                try:
                    self.after_cancel(self._pulse_job)
                except Exception:
                    pass
                self._pulse_job = None

        def set_progress(self, fraction: float, *, indeterminate: bool = False) -> None:
            self._fraction = max(0.0, min(1.0, float(fraction)))
            self._indeterminate = bool(indeterminate)
            if self._indeterminate:
                if self._pulse_job is None:
                    self._tick_pulse()
            else:
                self._stop_pulse()
            self._redraw()

        def _tick_pulse(self) -> None:
            self._pulse_job = None
            try:
                if not self.winfo_exists() or not self._indeterminate:
                    return
            except Exception:
                return
            self._pulse_pos = (self._pulse_pos + 0.045) % 1.35
            self._redraw()
            try:
                self._pulse_job = self.after(45, self._tick_pulse)
            except Exception:
                self._pulse_job = None

        def apply_palette(self, palette: ManagerPalette, *, parent_bg: str | None = None) -> None:
            self._palette = palette
            bg = _resolve_live_parent_bg(self, parent_bg, palette.card_bg)
            self._parent_bg = bg
            super().configure(bg=bg)
            self._redraw()

        apply_theme = apply_palette

        def _redraw(self) -> None:
            p = self._palette
            actual_w = int(self.winfo_width())
            w = actual_w if actual_w > 2 else 460
            h = self._height
            cy = h / 2.0
            pad = cy
            span = max(1.0, w - 2.0 * pad)
            self.delete("all")
            # Background rounded capsule track
            self.create_line(pad, cy, w - pad, cy, fill=p.card_border, width=h, capstyle="round")
            inner_h = max(4.0, h - 2.0)
            self.create_line(pad, cy, w - pad, cy, fill=p.toggle_off_bg, width=inner_h, capstyle="round")
            if self._indeterminate:
                bar_w = max(h * 2.0, span * 0.28)
                x1 = pad + (self._pulse_pos - 0.30) * span
                x2 = x1 + bar_w
                cx1 = max(pad, x1)
                cx2 = min(w - pad, x2)
                if cx2 > cx1:
                    self.create_line(cx1, cy, cx2, cy, fill=p.accent_gold, width=inner_h, capstyle="round")
                return
            if self._fraction > 0.0:
                tx = pad + span * self._fraction
                self.create_line(pad, cy, max(pad + 0.5, tx), cy, fill=p.accent_gold, width=inner_h, capstyle="round")

    return {
        "RoundedCard": RoundedCard,
        "CozyCapsuleButton": CozyCapsuleButton,
        "CozyToggleSwitch": CozyToggleSwitch,
        "CozyRadioOption": CozyRadioOption,
        "CozyGatherPill": CozyGatherPill,
        "CozyEntry": CozyEntry,
        "CozyDropdown": CozyDropdown,
        "CozySlider": CozySlider,
        "CozyProgressBar": CozyProgressBar,
        "LiveStatusPill": LiveStatusPill,
        "WindowChromeButton": WindowChromeButton,
        "NavRailButton": NavRailButton,
        "SegmentedTabBar": SegmentedTabBar,
    }


# ---------------------------------------------------------------------------
# Pure-Native Management Window (Petit Planet x HoYoPlay)
# ---------------------------------------------------------------------------


class PepHudManagerWindow:
    """Cozy pure-Native Tk/PIL/Win32 Management Window for PEP HUD v1.0.0."""

    def __init__(
        self,
        *,
        data_dir: Path | None = None,
        app_root: Path | None = None,
        edition: str | None = None,
        enable_tray: bool = True,
        single_instance_guard: SingleInstanceGuard | None = None,
        start_minimized: bool = False,
        master=None,
        check_updates_fn: Callable[..., UpdateCheckResult] | None = None,
        download_update_fn: Callable[..., Path] | None = None,
        apply_update_fn: Callable[..., tuple[Path, Path]] | None = None,
        confirm_update_fn: Callable[[UpdateCheckResult], bool] | None = None,
        game_running_fn: Callable[[], bool] | None = None,
        overlay_running_fn: Callable[[], bool] | None = None,
        rescan_uid_fn: Callable[[], bool] | None = None,
        stop_overlay_fn: Callable[[], bool] | None = None,
        start_overlay_fn: Callable[[], int | None] | None = None,
        startup_getter: Callable[[], bool] | None = None,
        startup_setter: Callable[[bool], bool] | None = None,
        auto_check_on_startup: bool | None = None,
        open_url_fn: Callable[[str], bool] | None = None,
        open_folder_fn: Callable[[Path], None] | None = None,
        run_onboarding: bool = True,
        shortcut_creator: Callable[..., ShortcutResult] | None = None,
        show_onboarding_fn: Callable[..., OnboardingState] | None = None,
        cleanup_confirm_fn: Callable[[str, str], bool] | None = None,
        orders_confirm_fn: Callable[[str, str], bool] | None = None,
        lang_pack_manifest: Mapping[str, Any] | None = None,
        lang_pack_installer: Callable[..., Any] | None = None,
        lang_pack_confirm_fn: Callable[[str, str], bool] | None = None,
        toggle_overlay_visibility_fn: Callable[[], bool] | None = None,
        enable_hotkeys: bool = True,
        hotkey_manager: GlobalHotkeyManager | None = None,
        pid_alive_fn: Callable[[int], bool] | None = None,
        crash_prompt_delay_ms: int = 400,
    ) -> None:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk

        self._tk = tk
        self._ttk = ttk
        self._filedialog = filedialog
        self._messagebox = messagebox
        self._ui = _build_ui_primitives(tk)

        self.app_root = Path(app_root).resolve() if app_root is not None else resolve_app_root()
        self.data_dir = Path(data_dir).resolve() if data_dir is not None else resolve_data_dir(
            app_root=self.app_root, create=True,
        )
        self._explicit_edition = edition is not None or bool(
            os.environ.get("PEP_HUD_PACKAGE_FLAVOR", "").strip()
            or os.environ.get("PEP_HUD_EDITION", "").strip()
        )
        self.edition = normalize_edition(edition or get_active_edition(), default=DEFAULT_EDITION)
        # Strictly filter language pickers to the installed package flavor (Latin 9 / CJK 6).
        self._language_filter_edition: str | None = self.edition
        self._guard = single_instance_guard
        self._check_updates_fn = check_updates_fn or check_for_update
        self._download_update_fn = download_update_fn or download_and_verify_update
        self._apply_update_fn = apply_update_fn
        self._confirm_update_fn = confirm_update_fn
        self._game_running_fn = game_running_fn or is_game_running
        self._overlay_running_fn = overlay_running_fn or is_overlay_running
        self._rescan_uid_fn = rescan_uid_fn or request_overlay_uid_rescan
        self._toggle_overlay_visibility_fn = toggle_overlay_visibility_fn or request_overlay_visibility_toggle
        self._stop_overlay_fn = stop_overlay_fn or request_overlay_stop
        self._start_overlay_fn = start_overlay_fn
        self._startup_getter = startup_getter or get_start_with_windows
        self._startup_setter = startup_setter or set_start_with_windows
        self._auto_check_on_startup = (
            bool(getattr(sys, "frozen", False)) if auto_check_on_startup is None else bool(auto_check_on_startup)
        )
        self._open_url_fn = open_url_fn or (lambda url: bool(webbrowser.open(url)))
        self._open_folder_fn = open_folder_fn
        self._shortcut_creator = shortcut_creator
        self._show_onboarding_fn = show_onboarding_fn
        self._run_onboarding = bool(run_onboarding)
        self._onboarding_deferred = False
        self._onboarding_in_progress = False
        self._cleanup_confirm_fn = cleanup_confirm_fn
        self._orders_confirm_fn = orders_confirm_fn
        self._lang_pack_confirm_fn = lang_pack_confirm_fn
        self._lang_pack_installer = lang_pack_installer or install_language_pack
        self._lang_pack_manifest: dict[str, Any] = (
            dict(lang_pack_manifest)
            if lang_pack_manifest is not None
            else load_lang_packs_manifest(app_root=self.app_root, data_dir=self.data_dir)
        )
        self._lang_pack_dl_in_progress: bool = False
        self._lang_pack_dl_code: str | None = None
        self._lang_pack_dl_target_slot: str | None = None  # "ui" | "game" | "manager"
        self._lang_pack_dl_cancel_event: threading.Event | None = None
        self._lang_pack_dl_retry_code: str | None = None
        self._lang_pack_dl_retry_slot: str | None = None
        self._lang_pack_dl_phase: str = ""
        self._lang_pack_dl_pct: float = 0.0
        self._lang_pack_dl_downloaded: int = 0
        self._lang_pack_dl_total: int = 0
        self._lang_pack_dl_error: str = ""
        self._lang_pack_row_widgets: dict[str, dict[str, Any]] = {}
        self._lang_pack_flag_refs: list[Any] = []
        self._lang_autoprompt_code: str | None = None
        self._lang_autoprompt_dismissed: set[str] = set()
        self._lang_autoprompt_tray_notified: set[str] = set()
        self._enable_hotkeys = bool(enable_hotkeys)
        self._injected_hotkey_manager = hotkey_manager
        self._hotkey_recording_action: str | None = None
        self._hotkey_keypress_bind_id: str | None = None
        self._hotkey_inline_errors: dict[str, str] = {}
        self._hotkey_row_widgets: dict[str, dict[str, Any]] = {}
        self._hotkey_report: HotkeyRegistrationReport = HotkeyRegistrationReport(
            enabled=DEFAULT_HOTKEYS_ENABLED, registered={}, conflicts={},
        )
        self._hotkey_manager: GlobalHotkeyManager | None = None
        self._pending_migration_ui_language: str | None = None
        self._pending_migration_game_language: str | None = None
        self._migration_report = migrate_from_v103(
            self.data_dir,
            app_root=self.app_root,
            manifest=self._lang_pack_manifest,
        )
        self._orders_form_dialog: OrderFormDialog | None = None
        self._orders_file_stamp: tuple[int, int] | None = None
        self._settings_file_stamps: dict[Path, tuple[int, int, str]] = {}
        self._opacity_save_job: str | None = None
        self._pending_opacity_save: bool = False
        self._orders_icon_refs: list[Any] = []
        self._orders_history_filter: str = "all"
        self._orders_active_subtab: str = "in_progress"
        self._orders_active_struct_sig: tuple[Any, ...] | None = None
        self._orders_active_values_sig: tuple[Any, ...] | None = None
        self._orders_in_progress_sig: tuple[Any, ...] | None = None
        self._orders_in_progress_struct_sig: tuple[Any, ...] | None = None
        self._orders_in_progress_widgets: dict[str, dict[str, Any]] = {}
        self._orders_queue_sig: tuple[Any, ...] | None = None
        self._orders_history_sig: tuple[Any, ...] | None = None
        self._orders_daily_sig: tuple[Any, ...] | None = None
        self._orders_active_widgets: dict[str, Any] = {}
        self._orders_daily_widgets: dict[str, Any] = {}
        self._orders_dynamic_controls: list[Any] = []
        self._onboarding_state: OnboardingState = load_onboarding_state(self.data_dir)
        self._cleanup_settings: CleanupSettings = load_cleanup_settings(self.data_dir)
        self._overlay_job = OverlayChildJob()
        self._overlay_proc: subprocess.Popen | None = None
        self._started_mono: float = time.monotonic()
        self._pid_alive_fn = pid_alive_fn
        self._crash_prompt_delay_ms: int = max(0, int(crash_prompt_delay_ms))
        self._crash_prompt_job: str | None = None
        self._pending_crash_record: CrashReportRecord | None = None
        self._last_auto_crash_mono: float = -1e9
        self._last_auto_crash_id: str | None = None
        self._auto_crash_cooldown_seconds: float = 30.0
        self._overlay_started_mono: float | None = None
        self._overlay_stop_requested: bool = False
        self._overlay_crash_backoff_until: float = 0.0
        try:
            configure_manager_error_logging(self.data_dir)
        except OSError:
            pass

        self._bind_stores(self.data_dir)
        try:
            self._pending_crash_record = consume_pending_crash_report(
                self.data_dir,
                current_pid=os.getpid(),
                pid_alive_fn=self._pid_alive_fn,
            )
        except Exception:
            self._pending_crash_record = None
        try:
            cleanup_stale_update_artifacts(self.app_root)
        except Exception:
            pass
        try:
            mark_process_started(self.data_dir, component="manager")
        except OSError:
            pass
        self._clean_exit_recorded: bool = False
        self._unhandled_crash_recorded: bool = False

        def _atexit_mark_clean() -> None:
            if not getattr(self, "_clean_exit_recorded", False) and not getattr(self, "_unhandled_crash_recorded", False):
                try:
                    mark_clean_exit(self.data_dir, component="manager")
                    self._clean_exit_recorded = True
                except OSError:
                    pass

        self._atexit_clean_exit_cb = _atexit_mark_clean
        atexit.register(_atexit_mark_clean)
        self.overlay_settings = self._overlay_store.load()
        self.status_settings = self._status_store.load()
        stored_language = normalize_language(self.overlay_settings.language, default=DEFAULT_LANGUAGE)
        stored_game_language = normalize_game_language(
            getattr(self.overlay_settings, "game_language", DEFAULT_GAME_LANGUAGE),
            default=DEFAULT_GAME_LANGUAGE,
        )
        if self._migration_report.fallback_ui_language:
            self._pending_migration_ui_language = stored_language
        if self._migration_report.fallback_game_language:
            self._pending_migration_game_language = stored_game_language
        self.language = self._coerce_language_for_build(stored_language)
        self.game_language = self._coerce_game_language_for_build(stored_game_language)
        # Never persist a transient migration fallback over the user's intent if
        # we only fell back while waiting for a background pack download.
        if (
            not self._pending_migration_ui_language
            and not self._pending_migration_game_language
            and (self.language != stored_language or self.game_language != stored_game_language)
        ):
            self.overlay_settings = self._overlay_store.save(
                replace(
                    self.overlay_settings,
                    locale=self.language,
                    language=self.language,
                    game_language=self.game_language,
                    edition=self.edition,
                )
            )
            self.status_settings = self._status_store.save(
                replace(
                    self.status_settings,
                    locale=self.language,
                    language=self.language,
                    game_language=self.game_language,
                    edition=self.edition,
                )
            )
            self._record_settings_file_stamps()
        self.theme = normalize_theme(self.overlay_settings.theme)
        self._palette: ManagerPalette = resolve_manager_palette(self.theme)
        self.close_to_tray = bool(self.overlay_settings.close_to_tray)
        self._manager_preferences_path = self.data_dir / "manager-preferences.json"
        self._close_choice_remembered = self._read_manager_preference("remember_close_choice")
        self.start_with_windows = bool(self._startup_getter())

        self._owns_root = master is None
        if self._owns_root:
            set_windows_app_user_model_id()
        self.root = master or tk.Tk()
        try:
            self.root.report_callback_exception = self._handle_tk_exception
        except Exception:
            pass
        self.window = self.root if self._owns_root else tk.Toplevel(self.root)
        self.window.title(t("app.name", self.language))
        wa_l, wa_t, wa_r, wa_b = _primary_monitor_work_area(self.window)
        work_w = max(860, wa_r - wa_l)
        work_h = max(600, wa_b - wa_t)
        try:
            dpi_scale = max(1.0, min(1.75, float(self.window.winfo_fpixels("1i")) / 96.0))
        except Exception:
            dpi_scale = 1.0
        target_w = int(round(1020 * (1.0 + (dpi_scale - 1.0) * 0.45)))
        target_h = int(round(750 * (1.0 + (dpi_scale - 1.0) * 0.55)))
        init_w = min(work_w - 48, max(920, target_w))
        init_h = min(work_h - 60, max(680, target_h))
        self._work_area = (wa_l, wa_t, wa_r, wa_b)
        self._init_w = init_w
        self._init_h = init_h
        self.window.geometry(f"{init_w}x{init_h}")
        self.window.minsize(min(840, work_w - 40), min(600, work_h - 60))
        self.window.protocol("WM_DELETE_WINDOW", self.handle_close_button)
        self._asset_root = resolve_asset_root()
        try:
            register_private_font(self._asset_root, locale=self.language, data_dir=self.data_dir)
        except Exception:
            pass
        self._branding_ico = resolve_branding_icon(self._asset_root)
        self._branding_logo = resolve_branding_logo(self._asset_root)
        self._win32_hicons: list[int] = []
        self._window_icon_photo = None
        self._apply_window_icons()

        self._closed = False
        self._hidden_to_tray = False
        self._poll_job: str | None = None
        self._queue_job: str | None = None
        self._startup_update_job: str | None = None
        self._kpi_reflow_job: str | None = None
        self._resize_repaint_job: str | None = None
        self._last_window_size: tuple[int, int] = (0, 0)
        self._last_resize_mono: float = 0.0
        self._flushing_repaint: bool = False
        self._repaint_pending: bool = False
        self._redraw_freeze_depth: int = 0
        self._suppress_map_until: float = 0.0
        self._last_dwm_palette_sig: tuple[Any, ...] | None = None
        self._last_overlay_toggle_state: tuple[Any, ...] | None = None
        self._last_account_pill_sig: tuple[Any, ...] | None = None
        self._smooth_scroll_targets: dict[int, float] = {}
        self._smooth_scroll_jobs: dict[int, str] = {}
        self._kpi_last_avail_w: int = 0
        self._row3_grid_cols: int = 0
        self._ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self.tray: Win32SystemTray | None = None
        self._tray_popup = TrayFloatingMenu(self.window, on_command=self._handle_tray_command)
        self._emblem_photo = None
        self._donate_dialog = None
        self._close_confirm_dialog = None
        self._report_issue_dialog = None
        self._feedback_dialog = None
        self._issue_reporter = GitHubIssueReporter(data_dir=self.data_dir)
        self._overlay_start_without_game: bool = False
        self._donate_qr_photos: list[object] = []
        self._icon_photo_cache: dict[tuple[str, int, bool], object] = {}
        self._profiles_cache: list[LauncherProfile] = []
        self._sessions_cache: list[SessionSummaryRow] = []
        self._selected_session: SessionSummaryRow | None = None
        self._last_update_result: UpdateCheckResult | None = None
        self._update_in_progress = False
        self._update_cancel_event: threading.Event | None = None
        self._staged_update: StagedUpdate | None = None
        self._pending_apply_payload: tuple[UpdateCheckResult, Path, Path, str] | None = None
        self._update_confirm_dialog = None
        self._update_available_dialog = None
        self._changelog_dialog = None
        self._pending_install_confirm_result: UpdateCheckResult | None = None
        self._overlay_had_live_game: bool = False
        self._overlay_last_game_pid: int | None = None
        self._overlay_game_absent_since: float | None = None
        self._auto_stop_debounce_seconds: float = 2.0
        self._notified_update_versions: set[str] = set()
        self._shown_update_popup_versions: set[str] = set()
        self._dismissed_update_popup_versions: set[str] = set()
        self._pending_update_popup_result: UpdateCheckResult | None = None
        self._update_progress_visible = False
        self._update_error_visible = False
        self._update_last_error: str = ""
        self._selected_uid: str | None = None
        self._active_live_uid: str | None = None
        self._detected_game_language: str | None = None
        self._detected_game_language_source: str | None = None
        self._live_status_error: bool = False
        self._live_status_state: str = "not_found"
        self._live_status_dot: str = self._palette.status_red_dot
        self._suppress_settings_events = False
        self._active_settings_section: str = "general"
        self._active_hud_subtab: str = "status_bar"

        # History item filter & sort state
        self._hist_sort_col: str = "qty"
        self._hist_sort_desc: bool = True

        # Observable state vars
        self._status_bar_var = tk.StringVar(value="")
        self._status_bar_clear_job: str | None = None
        self._status_bar_var.trace_add("write", self._on_status_bar_text_written)
        self._tk_exc_dedup: dict[tuple[str, str, str], float] = {}
        self._game_pill_var = tk.StringVar(value="")
        self._overlay_pill_var = tk.StringVar(value="")
        self._active_uid_var = tk.StringVar(value="")
        self._account_pill_var = tk.StringVar(value="")

        # Profile editor vars
        self._prof_uid_var = tk.StringVar(value="")
        self._prof_name_var = tk.StringVar(value="")
        self._prof_server_var = tk.StringVar(value=DEFAULT_SERVER_REGION)
        self._prof_reset_info_var = tk.StringVar(value="")
        self._prof_star_code_var = tk.StringVar(value="")

        # History filter vars
        self._hist_uid_var = tk.StringVar(value="")
        self._hist_date_var = tk.StringVar(value="")
        self._hist_fauna_summary_var = tk.StringVar(value="—")
        self._hist_gather_summary_var = tk.StringVar(value="—")
        self._hist_search_var = tk.StringVar(value="")
        self._hist_group_var = tk.StringVar(value="")
        self._hist_tier_var = tk.StringVar(value="")
        self._hist_items_count_var = tk.StringVar(value="")
        self._hist_search_var.trace_add("write", lambda *_: self._apply_history_item_filters())

        # Settings vars
        self._lang_choice_var = tk.StringVar(value="")
        self._game_lang_choice_var = tk.StringVar(value="")
        self._lang_pending_note_var = tk.StringVar(value="")
        self._lang_dl_status_var = tk.StringVar(value="")
        self._lang_dl_meta_var = tk.StringVar(value="")
        self._lang_dl_error_var = tk.StringVar(value="")
        self._lang_packs_storage_var = tk.StringVar(value="")
        self._lang_packs_status_var = tk.StringVar(value="")
        self._theme_var = tk.StringVar(value=self.theme)
        self._opacity_var = tk.DoubleVar(value=round(self.overlay_settings.opacity * 100))
        self._opacity_label_var = tk.StringVar(value=f"{round(self.overlay_settings.opacity * 100)}%")
        self._streamer_mode_var = tk.BooleanVar(
            value=bool(getattr(self.overlay_settings, "streamer_mode", False)),
        )
        self._exclude_capture_var = tk.BooleanVar(
            value=bool(getattr(self.overlay_settings, "streamer_mode", False)),
        )
        self._hist_selected_uid: str | None = None
        self._tray_memory_trimmed: bool = False
        self._history_live_signature: tuple[Any, ...] | None = None
        self._show_row3_var = tk.BooleanVar(value=bool(self.status_settings.show_status_gather_row))
        self._row3_auto_hide_seconds: int = normalize_row3_auto_hide_seconds(
            getattr(self.status_settings, "row3_auto_hide_seconds", DEFAULT_ROW3_AUTO_HIDE_SECONDS),
        )
        self._row3_auto_hide_var = tk.StringVar(value="")
        self._status_auto_hide_seconds: int = normalize_status_auto_hide_seconds(
            getattr(self.status_settings, "status_auto_hide_seconds", DEFAULT_STATUS_AUTO_HIDE_SECONDS),
        )
        self._status_auto_hide_var = tk.StringVar(value="")
        # Item #8 expanded HUD & Overlay customization vars
        self._master_auto_hide_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "master_auto_hide_enabled", False)),
        )
        self._master_auto_hide_seconds: int = normalize_master_auto_hide_seconds(
            getattr(self.status_settings, "master_auto_hide_seconds", DEFAULT_MASTER_AUTO_HIDE_SECONDS),
        )
        self._hud_transition_ms: int = normalize_hud_transition_ms(
            getattr(self.status_settings, "hud_transition_ms", DEFAULT_HUD_TRANSITION_MS),
        )
        self._hud_motion_enabled_var = tk.BooleanVar(value=bool(self._hud_transition_ms > 0))
        self._row1_compact_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row1_compact", False)),
        )
        self._row1_show_clock_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row1_show_clock", True)),
        )
        self._row1_show_playtime_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row1_show_playtime", True)),
        )
        self._row1_show_stamina_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row1_show_stamina", True)),
        )
        self._row1_show_coins_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row1_show_coins", True)),
        )
        self._row2_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row2_enabled", True)),
        )
        self._row2_compact_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row2_compact", False)),
        )
        self._row2_show_fish_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row2_show_fish", True)),
        )
        self._row2_show_shore_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row2_show_shore", True)),
        )
        self._row2_show_bug_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row2_show_bug", True)),
        )
        self._row2_auto_hide_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row2_auto_hide_enabled", False)),
        )
        self._row2_auto_hide_seconds: int = normalize_row2_auto_hide_seconds(
            getattr(self.status_settings, "row2_auto_hide_seconds", DEFAULT_ROW2_AUTO_HIDE_SECONDS),
        )
        self._row2_auto_hide_var = tk.StringVar(value="")
        self._row3_compact_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row3_compact", False)),
        )
        self._row3_auto_hide_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "row3_auto_hide_enabled", False)),
        )
        self._gather_row_auto_hide_seconds: int = normalize_gather_row_auto_hide_seconds(
            getattr(self.status_settings, "gather_row_auto_hide_seconds", DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS),
        )
        self._activity_overlay_enabled_var = tk.BooleanVar(
            value=bool(
                getattr(self.overlay_settings, "activity_overlay_enabled", True)
                and getattr(self.overlay_settings, "visible", True)
            ),
        )
        self._activity_auto_hide_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "activity_auto_hide_enabled", True)),
        )
        self._activity_auto_hide_seconds: int = normalize_activity_auto_hide_seconds(
            getattr(self.status_settings, "activity_auto_hide_seconds", DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS),
        )
        self._activity_auto_hide_var = tk.StringVar(value="")
        self._orders_overlay_compact_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "orders_overlay_compact", False)),
        )
        self._orders_auto_hide_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "orders_auto_hide_enabled", False)),
        )
        self._orders_auto_hide_seconds: int = normalize_orders_auto_hide_seconds(
            getattr(self.status_settings, "orders_auto_hide_seconds", DEFAULT_ORDERS_AUTO_HIDE_SECONDS),
        )
        self._orders_auto_hide_var = tk.StringVar(value="")
        self._gather_vars = {
            cat: tk.BooleanVar(value=bool(self.status_settings.status_gather_categories.get(cat, True)))
            for cat in STATUS_GATHER_CATEGORY_KEYS
        }
        self._show_farm_rate_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "show_farm_rate_on_status", False)),
        )
        self._show_farm_goal_btn_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "show_farm_goal_button", False)),
        )
        self._show_orders_overlay_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "show_orders_overlay", True)),
        )
        self._order_chime_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.status_settings, "order_complete_sound_enabled", DEFAULT_ORDER_SOUND_ENABLED)),
        )
        self._order_chime_tone_code: str = normalize_order_sound_tone(
            getattr(self.status_settings, "order_complete_sound_tone", DEFAULT_ORDER_SOUND_TONE)
        )
        self._order_chime_volume_val: int = normalize_order_sound_volume(
            getattr(self.status_settings, "order_complete_sound_volume", DEFAULT_ORDER_SOUND_VOLUME)
        )
        self._order_chime_tone_var = tk.StringVar(value="")
        self._order_chime_volume_var = tk.StringVar(value=f"{self._order_chime_volume_val}%")
        self._hud_preset_btns: dict[str, Any] = {}
        self._hud_preset_custom_badge: Any = None
        self._orders_search_var = tk.StringVar(value="")
        self._orders_search_var.trace_add("write", lambda *_a: self._refresh_orders_history_table())
        self._farm_timer_side_code: str = normalize_farm_timer_side(
            getattr(self.status_settings, "farm_timer_side", DEFAULT_FARM_TIMER_SIDE),
        )
        self._farm_timer_side_var = tk.StringVar(value="")
        init_farm_goals = normalize_farm_goals(getattr(self.status_settings, "farm_goals", None))
        self._farm_goal_enabled_vars: dict[str, Any] = {
            cat: tk.BooleanVar(value=bool(init_farm_goals[cat]["enabled"]))
            for cat in FARM_GOAL_CATEGORIES
        }
        self._farm_goal_target_vars: dict[str, Any] = {
            cat: tk.StringVar(value=str(normalize_session_goal_target(init_farm_goals[cat]["target"])))
            for cat in FARM_GOAL_CATEGORIES
        }
        self._farm_goal_entries: dict[str, Any] = {}
        self._farm_goal_toggles: dict[str, Any] = {}
        self._data_dir_var = tk.StringVar(value=str(self.data_dir))
        self._close_behavior_var = tk.StringVar(value="tray" if self.close_to_tray else "exit")
        self._start_windows_var = tk.BooleanVar(value=self.start_with_windows)
        self._auto_start_game_var = tk.BooleanVar(
            value=bool(getattr(self.overlay_settings, "auto_start_overlay_with_game", False)),
        )
        self._tracking_uid_override: str | None = getattr(self.overlay_settings, "tracking_uid_override", None)
        self._manual_stopped_game_pid: int | None = None
        self._drag_origin: tuple[int, int] | None = None
        self._drag_last_pos: tuple[int, int] | None = None
        self._auto_check_updates_var = tk.BooleanVar(value=bool(self.overlay_settings.auto_check_updates))
        self._auto_install_updates_var = tk.BooleanVar(value=bool(self.overlay_settings.auto_install_updates))
        self._update_status_var = tk.StringVar(value="")
        self._update_stage_var = tk.StringVar(value="")
        self._update_pct_var = tk.StringVar(value="")
        self._update_progress_meta_var = tk.StringVar(value="")
        self._error_log_status_var = tk.StringVar(value="")
        self._error_log_raw_text: str = ""
        self._settings_backup_status_var = tk.StringVar(value="")
        self._data_backup_summary_var = tk.StringVar(value="")
        self._data_backup_status_var = tk.StringVar(value="")
        self._hotkeys_enabled_var = tk.BooleanVar(
            value=bool(getattr(self.overlay_settings, "hotkeys_enabled", DEFAULT_HOTKEYS_ENABLED)),
        )
        self._hotkey_bindings: dict[str, str] = normalize_hotkey_bindings(
            getattr(self.overlay_settings, "hotkey_bindings", None)
        )
        self._hotkeys_status_var = tk.StringVar(value="")
        self._settings_search_status_var = tk.StringVar(value="")
        self._diagnostics_status_var = tk.StringVar(value="")
        self._diag_app_var = tk.StringVar(value="—")
        self._diag_lang_var = tk.StringVar(value="—")
        self._diag_db_var = tk.StringVar(value="—")
        self._diag_runtime_var = tk.StringVar(value="—")
        self._last_diagnostics_snapshot: SettingsDiagnosticsSnapshot | None = None
        self._cleanup_retention_var = tk.StringVar(value="")
        self._cleanup_retention_display_to_days: dict[str, int] = {}
        self._cleanup_retention_days_to_display: dict[int, str] = {}
        self._cleanup_cache_summary_var = tk.StringVar(value="")
        self._cleanup_temp_summary_var = tk.StringVar(value="")
        self._cleanup_retention_summary_var = tk.StringVar(value="")
        self._cleanup_status_var = tk.StringVar(value="")

        self._style = ttk.Style(self.window)
        try:
            self._style.theme_use("clam")
        except tk.TclError:
            pass

        if self._run_onboarding and should_show_onboarding(self.data_dir):
            if start_minimized:
                self._onboarding_deferred = True
            else:
                self._run_first_run_onboarding(start_minimized=False)

        self._build_ui()
        self._init_global_hotkeys()
        self._apply_theme_styles()
        self._refresh_status_indicators()
        self.refresh_profiles()
        self.refresh_history()
        self.refresh_orders()
        _apply_win32_frameless_chrome(self.window, on_session_end=self.handle_windows_session_end)
        self._fit_initial_window_geometry()
        _apply_win32_dark_titlebar(
            self.window,
            self._palette.is_dark,
            self._palette.window_border,
            caption_hex=self._palette.header_bg,
        )
        self._apply_window_icons()
        self._restore_repaint_jobs: list[str] = []
        try:
            self._last_window_size = (int(self.window.winfo_width()), int(self.window.winfo_height()))
            self.window.bind("<Configure>", self._on_window_configure, add="+")
            self.window.bind("<Map>", self._on_window_map, add="+")
        except Exception:
            pass

        # System Tray
        if enable_tray and sys.platform == "win32":
            icon_path = self._branding_ico or resolve_branding_icon(self._asset_root) or resolve_entity_icon(
                self._asset_root, asset_key="icon:fish:41001"
            )
            self.tray = Win32SystemTray(
                on_open_manager=self.show_window,
                on_toggle_overlay=self.toggle_overlay,
                on_toggle_theme=self.toggle_theme,
                on_rescan_uid=self.trigger_uid_rescan,
                on_open_data_folder=self.open_data_folder,
                on_check_updates=self.open_updates_from_tray,
                on_exit=self.exit_application,
                on_show_popup=self.show_tray_popup,
                dispatch=self._dispatch_to_ui,
                icon_path=icon_path,
                locale=self.language,
                attached=bool(self._game_running_fn()),
                overlay_running=bool(self._overlay_running_fn()),
                status_error=self._live_status_error,
                update_available=self._has_newer_version(self._last_update_result),
                version=APP_VERSION,
            )
            self.tray.start()

        if start_minimized and self.close_to_tray:
            self.hide_to_tray(notify=False)

        self._schedule_poll()
        self._schedule_ui_queue_pump()
        if (
            self._pending_crash_record is not None
            and not start_minimized
            and not self._hidden_to_tray
            and not self._onboarding_deferred
        ):
            self._schedule_pending_crash_prompt()
        if self._auto_check_on_startup and bool(self._auto_check_updates_var.get()):
            try:
                self._startup_update_job = self.root.after(400, self._run_startup_update_check)
            except Exception:
                pass
        if (
            (self._pending_migration_ui_language or self._pending_migration_game_language)
            and self._auto_check_on_startup
        ):
            try:
                self.root.after(650, self._run_pending_migration_download)
            except Exception:
                pass

    def _apply_window_icons(self) -> None:
        """Set Logo A1 on titlebar and Windows Taskbar (WM_SETICON ICON_BIG + ICON_SMALL)."""
        old_handles = list(getattr(self, "_win32_hicons", []))
        h_big, h_small, photo = _apply_win32_window_icons(
            self.window,
            getattr(self, "_branding_ico", None),
            getattr(self, "_branding_logo", None),
        )
        self._win32_hicons = [h for h in (h_big, h_small) if h]
        if photo is not None:
            self._window_icon_photo = photo
        if old_handles:
            _destroy_win32_hicons(old_handles)
        self._apply_manager_display_affinity()

    def _apply_manager_display_affinity(self, target_widget=None) -> bool:
        """Apply Win32 ``SetWindowDisplayAffinity`` strictly from ``streamer_mode``.

        When Streamer Mode is OFF (default), explicitly sets ``WDA_NONE (0x0)``
        so OBS, livestreams, and screenshots capture PEP HUD normally.
        When Streamer Mode is ON, applies ``WDA_EXCLUDEFROMCAPTURE (0x11)``.
        """
        if sys.platform != "win32":
            return False
        w = target_widget if target_widget is not None else getattr(self, "window", None)
        if w is None:
            return False
        try:
            if not w.winfo_exists():
                return False
            w.update_idletasks()
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            hwnd = 0
            try:
                frame_str = w.wm_frame()
                if frame_str:
                    hwnd = int(frame_str, 0)
            except Exception:
                hwnd = 0
            if not hwnd:
                child = int(w.winfo_id())
                user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
                user32.GetAncestor.restype = wintypes.HWND
                hwnd = int(user32.GetAncestor(wintypes.HWND(child), 2) or child)
            if hwnd <= 0:
                return False
            exclude = self._is_streamer_mode()
            affinity = 0x00000011 if exclude else 0x00000000
            fn = getattr(user32, "SetWindowDisplayAffinity", None)
            if fn is None:
                return False
            fn.argtypes = (wintypes.HWND, wintypes.DWORD)
            fn.restype = wintypes.BOOL
            return bool(fn(wintypes.HWND(hwnd), wintypes.DWORD(affinity)))
        except Exception:
            return False

    def _on_status_bar_text_written(self, *_args) -> None:
        """Auto-clear transient footer feedback messages after 3.5s so stale text never sticks."""
        job = getattr(self, "_status_bar_clear_job", None)
        if job is not None:
            self._status_bar_clear_job = None
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        if getattr(self, "_closed", False):
            return
        try:
            text = str(self._status_bar_var.get() or "").strip()
        except Exception:
            return
        if not text:
            lbl = getattr(self, "_footer_status_lbl", None)
            if lbl is not None:
                try:
                    lbl.configure(fg=self._palette.muted)
                except Exception:
                    pass
            return
        lbl = getattr(self, "_footer_status_lbl", None)
        if lbl is not None:
            try:
                p = self._palette
                lbl.configure(fg=p.accent_gold if p.is_dark else p.badge_fg)
            except Exception:
                pass
        try:
            self._status_bar_clear_job = self.root.after(4200, self._clear_transient_status_bar)
        except Exception:
            self._status_bar_clear_job = None

    def _clear_transient_status_bar(self) -> None:
        self._status_bar_clear_job = None
        if getattr(self, "_closed", False):
            return
        try:
            self._status_bar_var.set("")
        except Exception:
            pass

    def _show_cozy_confirm(
        self,
        title: str,
        body: str,
        *,
        confirm_text: str | None = None,
        cancel_text: str | None = None,
        danger: bool = False,
        wait: bool = True,
    ) -> bool | Any:
        """Themed Dark/Light PEP HUD modal confirmation dialog (replaces native white messagebox)."""
        tk = self._tk
        p = self._palette
        dlg = tk.Toplevel(self.window)
        dlg.withdraw()
        dlg.title(t("app.name", self.language))
        dlg.configure(bg=p.window_bg)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        self._apply_dialog_chrome_and_icons(dlg, hide_minmax=True)
        self._apply_manager_display_affinity(dlg)

        result = {"ok": False}

        def _finish(val: bool) -> None:
            result["ok"] = bool(val)
            try:
                dlg.grab_release()
            except Exception:
                pass
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True, padx=18, pady=16)

        card = self._ui["RoundedCard"](outer, palette=p, parent_bg=p.window_bg, padx=18, pady=16)
        card.pack(fill="both", expand=True)

        hdr = tk.Frame(card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        hdr.pack(fill="x", pady=(0, 10))
        logo_photo = None
        if self._branding_logo is not None and pil_available():
            try:
                from PIL import Image, ImageTk

                with Image.open(self._branding_logo) as raw_img:
                    im = raw_img.convert("RGBA").resize((28, 28), Image.Resampling.LANCZOS)
                    logo_photo = ImageTk.PhotoImage(im, master=dlg)
            except Exception:
                logo_photo = None
        if logo_photo is not None:
            ico_lbl = tk.Label(hdr, image=logo_photo, bg=p.card_bg, bd=0, highlightthickness=0)
            ico_lbl._photo = logo_photo
            ico_lbl.pack(side="left", padx=(0, 10))
        tk.Label(
            hdr,
            text=str(title or t("app.name", self.language)),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
            anchor="w",
            justify="left",
            wraplength=340,
        ).pack(side="left", fill="x", expand=True)

        tk.Label(
            card.body,
            text=str(body or ""),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
            anchor="w",
            justify="left",
            wraplength=390,
        ).pack(fill="x", pady=(0, 16))

        btn_row = tk.Frame(card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        btn_row.pack(fill="x")

        ok_label = confirm_text or self._t("dialog.confirm")
        cancel_label = cancel_text or self._t("dialog.cancel")

        confirm_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=ok_label,
            command=lambda: _finish(True),
            palette=p,
            variant="danger" if danger else "primary",
            parent_bg=p.card_bg,
            height=34,
            min_width=104,
            padx=16,
            font_size=9,
            bold=True,
        )
        confirm_btn.pack(side="right", padx=(8, 0))

        cancel_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=cancel_label,
            command=lambda: _finish(False),
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=92,
            padx=14,
            font_size=9,
        )
        cancel_btn.pack(side="right")

        dlg.protocol("WM_DELETE_WINDOW", lambda: _finish(False))
        dlg.bind("<Escape>", lambda _e: _finish(False))
        dlg.bind("<Return>", lambda _e: _finish(True))

        dlg._confirm_btn = confirm_btn
        dlg._cancel_btn = cancel_btn
        dlg._result_box = result
        dlg._finish = _finish
        self._active_confirm_dialog = dlg

        dlg.update_idletasks()
        dw = max(420, int(dlg.winfo_reqwidth()))
        dh = max(172, int(dlg.winfo_reqheight()))
        try:
            wx = int(self.window.winfo_rootx())
            wy = int(self.window.winfo_rooty())
            ww = int(self.window.winfo_width())
            wh = int(self.window.winfo_height())
            px = wx + max(0, (ww - dw) // 2)
            py = wy + max(0, (wh - dh) // 2)
            wa_l, wa_t, wa_r, wa_b = self._ui["CozyDropdown"]._popup_work_area(self.window)
            px = max(wa_l + 8, min(px, wa_r - dw - 8))
            py = max(wa_t + 8, min(py, wa_b - dh - 8))
        except Exception:
            px, py = 200, 200
        dlg.geometry(f"{dw}x{dh}+{px}+{py}")
        _lift_all_rounded_cards(dlg, redraw_cards=True)
        if not wait:
            return dlg
        dlg.deiconify()
        dlg.update_idletasks()
        _lift_all_rounded_cards(dlg, redraw_cards=True)
        _redraw_win32_window_tree(dlg, erase=True)
        dlg.after(65, lambda: _lift_all_rounded_cards(dlg, redraw_cards=False))
        try:
            dlg.grab_set()
            dlg.focus_force()
        except Exception:
            pass
        try:
            self.window.wait_window(dlg)
        except Exception:
            pass
        self._active_confirm_dialog = None
        return bool(result["ok"])

    def _fit_initial_window_geometry(self) -> None:
        """Ensure initial window height fits every card comfortably inside the monitor work area."""
        try:
            self.window.update_idletasks()
            wa_l, wa_t, wa_r, wa_b = self._work_area
            work_w = max(860, wa_r - wa_l)
            work_h = max(600, wa_b - wa_t)
            req_w = int(self.window.winfo_reqwidth())
            req_h = int(self.window.winfo_reqheight())
            final_w = min(work_w - 40, max(self._init_w, req_w + 16))
            final_h = min(work_h - 48, max(self._init_h, req_h + 24))
            pos_x = wa_l + max(0, (work_w - final_w) // 2)
            pos_y = wa_t + max(0, (work_h - final_h) // 2)
            self.window.geometry(f"{final_w}x{final_h}+{pos_x}+{pos_y}")
        except Exception:
            pass

    def _run_startup_update_check(self) -> None:
        self._startup_update_job = None
        if self._closed or not bool(self._auto_check_updates_var.get()):
            return
        self.check_updates_async(silent_on_error=True, auto_apply_if_enabled=True)

    def _bind_stores(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.profiles_db_path = self.data_dir / PROFILES_DB_NAME
        self.history_db_path = self.data_dir / HISTORY_DB_NAME
        self.overlay_settings_path = self.data_dir / OVERLAY_SETTINGS_NAME
        self.status_settings_path = self.data_dir / STATUS_BAR_SETTINGS_NAME
        self.orders_path = self.data_dir / ORDERS_FILE_NAME
        self.profile_store = ProfileStore(self.profiles_db_path)
        self._overlay_store = OverlaySettingsStore(self.overlay_settings_path)
        self._status_store = StatusBarSettingsStore(self.status_settings_path)
        self.order_manager = OrderManager(path=self.orders_path)
        self._record_orders_file_stamp()
        self._record_settings_file_stamps()

    def _record_settings_file_stamps(self) -> None:
        stamps = getattr(self, "_settings_file_stamps", None)
        if not isinstance(stamps, dict):
            stamps = self._settings_file_stamps = {}
        for store in (getattr(self, "_overlay_store", None), getattr(self, "_status_store", None)):
            if store is None:
                continue
            sig = settings_file_signature(store.path)
            if sig is not None:
                stamps[store.path] = sig
            else:
                stamps.pop(store.path, None)

    def _dispatch_to_ui(self, fn: Callable[[], None]) -> None:
        if self._closed:
            return
        self._ui_queue.put(fn)

    def _drain_ui_queue(self) -> None:
        while not self._closed:
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                _LOG.exception("UI callback failed")

    def _schedule_ui_queue_pump(self) -> None:
        if self._closed:
            return
        self._drain_ui_queue()
        if self._closed:
            return
        try:
            self._queue_job = self.root.after(50, self._schedule_ui_queue_pump)
        except Exception:
            pass

    def _t(self, key: str, **kwargs: object) -> str:
        return t(key, self.language, **kwargs)

    def _coerce_language_for_build(self, value: object) -> str:
        """Keep app language valid for the active build and installed language packs."""
        normalized = normalize_language(value, default=DEFAULT_LANGUAGE)
        if self._language_filter_edition in ("latin", "cjk"):
            selectable = tuple(list_selectable_locales(edition=self._language_filter_edition))
            allowed = {item.code for item in selectable}
            if normalized in allowed:
                return normalized
            return selectable[0].code if selectable else "en"
        # Unified v1.0.4+: vi/en built-in; downloadable languages require pack installed
        if is_language_installed(normalized, data_dir=self.data_dir, manifest=self._lang_pack_manifest):
            return normalized
        return "en"

    def _coerce_game_language_for_build(self, value: object) -> str:
        """Keep explicit OCR game language valid for installed language packs."""
        normalized = normalize_game_language(value, default=DEFAULT_GAME_LANGUAGE)
        if normalized == GAME_LANGUAGE_AUTO:
            return normalized
        if self._language_filter_edition in ("latin", "cjk"):
            allowed = {item.code for item in list_selectable_locales(edition=self._language_filter_edition)}
            return normalized if normalized in allowed else GAME_LANGUAGE_AUTO
        if is_language_installed(normalized, data_dir=self.data_dir, manifest=self._lang_pack_manifest):
            return normalized
        return GAME_LANGUAGE_AUTO

    def _get_icon_photo(self, icon_key: str, size_px: int = 18):
        key = (icon_key, size_px, self._palette.is_dark)
        if key not in self._icon_photo_cache:
            self._icon_photo_cache[key] = _create_icon_photo(
                self.window,
                icon_key,
                size_px,
                is_dark=self._palette.is_dark,
                asset_root=self._asset_root,
            )
        return self._icon_photo_cache[key]

    # ------------------------------------------------------------------
    # UI Construction & Live Theme / Language Refresh
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        tk = self._tk
        p = self._palette = resolve_manager_palette(self.theme)
        self._hide_main_nav_tooltip()

        for child in list(self.window.winfo_children()):
            # Keep floating tray popup alive only if destroyed/rebuilt cleanly
            if self._tray_popup._top is not None and child == self._tray_popup._top:
                continue
            child.destroy()

        self._themed_cards: list[Any] = []
        self._themed_controls: list[Any] = []
        self._scrollable_canvases: dict[Any, tuple[Any, int]] = {}
        self._scrollbar_targets: dict[Any, Any] = {}
        self._wheel_accum: dict[int, float] = {}
        self._cancel_all_smooth_scrolls()
        self._last_overlay_toggle_state = None
        self._last_account_pill_sig = None
        self._kpi_render_sig = None
        self._kpi_empty_lbl = None
        self._orders_active_struct_sig = None
        self._orders_active_values_sig = None
        self._orders_in_progress_sig = None
        self._orders_in_progress_struct_sig = None
        self._orders_in_progress_widgets = {}
        self._orders_queue_sig = None
        self._orders_history_sig = None
        self._orders_daily_sig = None
        self._orders_active_widgets = {}
        self._orders_daily_widgets = {}
        self._orders_dynamic_controls = []
        self._settings_nav_rows: dict[str, tuple[Any, Any, Any, Any]] = {}
        self._settings_nav_labels: dict[str, str] = {}
        self._hovered_settings_nav_key: str | None = None
        self._settings_nav_group_headers: dict[str, Any] = {}
        self._settings_search_corpus: dict[str, str] = {}
        self._settings_visible_sections: list[str] = []
        self._settings_search_rows: dict[str, list[tuple[str, Any, tuple[str, ...], tuple[str, ...]]]] = {}
        self._settings_row_corpus: dict[str, dict[str, str]] = {}
        self._highlighted_settings_rows: tuple[str, ...] = ()
        self._settings_panels: dict[str, Any] = {}
        self._gather_pills: dict[str, Any] = {}
        self._about_wrap_labels: list[Any] = []
        self._row3_grid_cols = 0
        self._kpi_last_avail_w = 0
        self._last_built_language = self.language

        self.window.title(self._t("app.name"))
        self.window.configure(bg=p.window_bg)

        # Top HoYoPlay Titlebar: [Logo A1] PEP HUD left; crisp Minimize / Close
        # vector icon buttons right (status badge lives cleanly in Footer).
        # With WM_NCCALCSIZE top=0, client y=0 is flush against the Win11 border.
        self._header_bar = tk.Frame(self.window, bg=p.header_bg, bd=0, highlightthickness=0)
        self._header_bar.pack(side="top", fill="x")
        self._header_inner = tk.Frame(self._header_bar, bg=p.header_bg, bd=0, highlightthickness=0)
        self._header_inner.pack(fill="x", padx=(14, 10), pady=(8, 8))

        # Brand left: crisp Logo A1 (26x26) + "PEP HUD" (never show version in title/header)
        self._brand_row = tk.Frame(self._header_inner, bg=p.header_bg, bd=0, highlightthickness=0)
        self._brand_row.pack(side="left", anchor="center")

        emblem_path = resolve_branding_logo(self._asset_root) or resolve_entity_icon(
            self._asset_root, asset_key="icon:fish:41001"
        )
        if emblem_path is not None and self._emblem_photo is None:
            try:
                from PIL import Image, ImageTk

                with Image.open(emblem_path) as raw_logo:
                    resized_logo = raw_logo.convert("RGBA").resize((26, 26), Image.Resampling.LANCZOS)
                    self._emblem_photo = ImageTk.PhotoImage(resized_logo, master=self.window)
            except Exception:
                try:
                    img = tk.PhotoImage(master=self.window, file=str(emblem_path))
                    if max(img.width(), img.height()) > 26:
                        img = img.subsample(max(1, (max(img.width(), img.height()) + 25) // 26))
                    self._emblem_photo = img
                except (tk.TclError, OSError):
                    self._emblem_photo = None
        self._brand_emblem_lbl = None
        if self._emblem_photo is not None:
            self._brand_emblem_lbl = tk.Label(
                self._brand_row, image=self._emblem_photo, bg=p.header_bg, bd=0, highlightthickness=0,
            )
            self._brand_emblem_lbl.pack(side="left", padx=(0, 9), anchor="center")

        self._brand_title_lbl = tk.Label(
            self._brand_row,
            text=self._t("app.name"),
            bg=p.header_bg,
            fg=p.fg,
            font=(p.font_family, 12, "bold"),
        )
        self._brand_title_lbl.pack(side="left", anchor="center")

        # Top-Right: Clean HoYoPlay Minimize / Close buttons only
        self._right_chrome = tk.Frame(self._header_inner, bg=p.header_bg, bd=0, highlightthickness=0)
        self._right_chrome.pack(side="right", anchor="center")

        self._win_ctrl_row = tk.Frame(self._right_chrome, bg=p.header_bg, bd=0, highlightthickness=0)
        self._win_ctrl_row.pack(side="right", anchor="center")

        self.minimize_btn = self._ui["WindowChromeButton"](
            self._win_ctrl_row,
            kind="minimize",
            command=self.minimize_window,
            palette=p,
            parent_bg=p.header_bg,
            width=36,
            height=28,
        )
        self.minimize_btn.pack(side="left", padx=(0, 4))
        self._themed_controls.append(self.minimize_btn)

        self.close_btn = self._ui["WindowChromeButton"](
            self._win_ctrl_row,
            kind="close",
            command=self.handle_close_button,
            palette=p,
            parent_bg=p.header_bg,
            width=36,
            height=28,
        )
        self.close_btn.pack(side="left")
        self._themed_controls.append(self.close_btn)

        # Bind smooth Win32 SetWindowPos(SWP_NOSIZE) click-drag onto header chrome
        drag_targets = [
            self._header_bar, self._header_inner, self._brand_row, self._brand_title_lbl,
            self._right_chrome,
        ]
        if self._brand_emblem_lbl is not None:
            drag_targets.append(self._brand_emblem_lbl)
        for drag_w in drag_targets:
            drag_w.bind("<ButtonPress-1>", self._on_header_drag_start)
            drag_w.bind("<B1-Motion>", self._on_header_drag_move)
            drag_w.bind("<ButtonRelease-1>", self._on_header_drag_end)

        # Hairline 1px header divider spanning edge-to-edge
        self._header_divider = tk.Frame(self.window, bg=p.divider, height=1, bd=0, highlightthickness=0)
        self._header_divider.pack(side="top", fill="x")

        # Edge-to-edge body shell: Left Navigation Rail (full height from Header
        # down to bottom window edge) + 1px hairline divider + Right Main Column.
        self._body_shell = tk.Frame(self.window, bg=p.window_bg, bd=0, highlightthickness=0)
        self._body_shell.pack(side="top", fill="both", expand=True)

        self._main_nav_items: dict[int, Any] = {}
        self._main_nav_badges: dict[int, bool] = {}
        self._main_nav_tooltip = None
        self._main_nav_rail = tk.Frame(
            self._body_shell, bg=p.rail_bg, width=64, bd=0, highlightthickness=0,
        )
        self._main_nav_rail.pack(side="left", fill="y")
        self._main_nav_rail.pack_propagate(False)

        self._rail_top = tk.Frame(self._main_nav_rail, bg=p.rail_bg, bd=0, highlightthickness=0)
        self._rail_top.pack(side="top", fill="x", pady=(12, 0))
        self._rail_spacer = tk.Frame(self._main_nav_rail, bg=p.rail_bg, bd=0, highlightthickness=0)
        self._rail_spacer.pack(side="top", fill="both", expand=True)
        self._rail_bottom = tk.Frame(self._main_nav_rail, bg=p.rail_bg, bd=0, highlightthickness=0)
        self._rail_bottom.pack(side="bottom", fill="x", pady=(0, 12))

        def _add_main_nav(parent, index: int, icon_kind: str, label: str) -> None:
            btn = self._ui["NavRailButton"](
                parent,
                icon_kind=icon_kind,
                label=label,
                command=lambda i=index: self.notebook.select(i),
                on_hover=lambda entering, i=index: self._set_main_nav_hover(i, entering),
                palette=p,
                width=64,
                height=48,
            )
            btn.pack(fill="x", pady=3)
            self._main_nav_items[index] = btn
            self._themed_controls.append(btn)

        # Primary work surfaces (History + Orders) at top; Profiles & Settings at bottom.
        _add_main_nav(self._rail_top, 1, "nav_history", self._t("tabs.history"))
        _add_main_nav(self._rail_top, 3, "nav_orders", self._t("tabs.orders"))
        _add_main_nav(self._rail_bottom, 0, "nav_profile", self._t("tabs.profiles"))
        _add_main_nav(self._rail_bottom, 2, "nav_settings", self._t("tabs.settings"))

        # Crisp 1px vertical hairline separating Left Rail from main workspace
        self._rail_divider = tk.Frame(self._body_shell, bg=p.divider, width=1, bd=0, highlightthickness=0)
        self._rail_divider.pack(side="left", fill="y")

        # Right main column: Footer anchored at bottom + tabbed workspace filling top
        self._main_column = tk.Frame(self._body_shell, bg=p.window_bg, bd=0, highlightthickness=0)
        self._main_column.pack(side="left", fill="both", expand=True)

        # Footer CTA bar packed FIRST at side="bottom" so it is NEVER clipped by tables
        self._footer = tk.Frame(self._main_column, bg=p.header_bg, bd=0, highlightthickness=0)
        self._footer.pack(side="bottom", fill="x")
        self._footer_divider = tk.Frame(self._main_column, bg=p.divider, height=1, bd=0, highlightthickness=0)
        self._footer_divider.pack(side="bottom", fill="x")
        self._footer_inner = tk.Frame(self._footer, bg=p.header_bg, bd=0, highlightthickness=0)
        self._footer_inner.pack(fill="x", padx=18, pady=10)

        overlay_on = bool(self._overlay_running_fn())
        self.overlay_toggle_btn = self._ui["CozyCapsuleButton"](
            self._footer_inner,
            text=self._t("controls.stop_overlay" if overlay_on else "controls.start_overlay"),
            command=self.stop_overlay if overlay_on else self.start_overlay,
            palette=p,
            variant="danger" if overlay_on else "primary",
            parent_bg=p.header_bg,
            height=40,
            min_width=192,
            padx=18,
            lead_icon="stop" if overlay_on else "play",
            font_size=10,
            bold=True,
        )
        self.overlay_toggle_btn.pack(side="left", padx=(0, 10))
        self._themed_controls.append(self.overlay_toggle_btn)

        self.live_status_pill = self._ui["LiveStatusPill"](
            self._footer_inner, palette=p, parent_bg=p.header_bg,
        )
        self.live_status_pill.pack(side="left", anchor="center", padx=(0, 10))
        self._themed_controls.append(self.live_status_pill)

        self._footer_watermark_lbl = tk.Label(
            self._footer_inner,
            text=f"v{APP_VERSION} · © 2026 LongLeo",
            bg=p.header_bg,
            fg=p.muted,
            anchor="e",
            font=(p.font_family, 8),
        )
        self._footer_watermark_lbl.pack(side="right", padx=(10, 0))

        # Unified Footer right cluster (right-to-left pack -> left-to-right visual order):
        # [↓ vX.Y.Z ●]  [💡 Góp ý]  [🪲 Gửi báo lỗi]  v1.0.4 · © 2026 LongLeo
        self.report_issue_btn = self._ui["CozyCapsuleButton"](
            self._footer_inner,
            text=self._t("report_issue.button"),
            command=self.open_report_issue_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.header_bg,
            height=28,
            min_width=102,
            padx=11,
            radius=14,
            lead_icon="bug",
            font_size=8,
            bold=False,
        )
        self.report_issue_btn.pack(side="right", padx=(6, 0))
        self._themed_controls.append(self.report_issue_btn)

        self.footer_feedback_btn = self._ui["CozyCapsuleButton"](
            self._footer_inner,
            text=self._t("feedback.button"),
            command=self.open_feedback_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.header_bg,
            height=28,
            min_width=76,
            padx=11,
            radius=14,
            lead_icon="feedback",
            font_size=8,
            bold=False,
        )
        self.footer_feedback_btn.pack(side="right", padx=(6, 0))
        self._themed_controls.append(self.footer_feedback_btn)

        # Clean compact [↓ vX.Y.Z ●] Download update pill right beside Feedback & Bug Report
        # (hidden when up-to-date; appears immediately when a newer version is available/staged).
        has_footer_upd = self._has_newer_version(self._last_update_result) or self._has_ready_staged_update()
        footer_upd_ver = self._footer_update_version_label()
        self.footer_update_btn = self._ui["CozyCapsuleButton"](
            self._footer_inner,
            text=footer_upd_ver,
            command=self.on_footer_update_click,
            palette=p,
            variant="primary",
            parent_bg=p.header_bg,
            height=28,
            min_width=72,
            padx=10,
            radius=14,
            lead_icon="download",
            font_size=8,
            bold=True,
            badge_dot=True,
        )
        self._attach_hover_tooltip(self.footer_update_btn, self._footer_update_tooltip_text)
        self._themed_controls.append(self.footer_update_btn)
        if has_footer_upd:
            self.footer_update_btn.pack(side="right", padx=(6, 0))

        self._footer_status_lbl = tk.Label(
            self._footer_inner,
            textvariable=self._status_bar_var,
            bg=p.header_bg,
            fg=p.muted,
            anchor="w",
            font=(p.font_family, 9),
        )
        self._footer_status_lbl.pack(side="left", fill="x", expand=True)

        # Dismissible Auto-Prompt Banner for detected uninstalled game language (hidden by default)
        self._lang_autoprompt_host = tk.Frame(self._main_column, bg=p.window_bg, bd=0, highlightthickness=0)
        self._build_lang_autoprompt_banner()

        # Main workspace area fills exact remaining space inside main column
        self._container = tk.Frame(self._main_column, bg=p.window_bg, bd=0, highlightthickness=0)
        self._container.pack(side="top", fill="both", expand=True, padx=18, pady=(14, 12))

        def _on_main_tab_changed(_idx: int) -> None:
            self._refresh_main_nav_styles()
            if _idx == 2:
                self._refresh_settings_scrollregion(reset_top=False)
            elif _idx == 3:
                self._refresh_canvas_scrollregion(
                    getattr(self, "_orders_scroll_canvas", None),
                    getattr(self, "_orders_body", None),
                    getattr(self, "_orders_canvas_win", None),
                    reset_top=False,
                )

        # Keep the existing notebook API for internal navigation and tests, but
        # hide its horizontal tab strip; the edge-to-edge rail is the single main nav.
        self.notebook = self._ui["SegmentedTabBar"](
            self._container, palette=p, parent_bg=p.window_bg,
            on_change=_on_main_tab_changed,
            freeze_ctx=self._atomic_redraw,
        )
        self.notebook._bar_host.pack_forget()
        self.notebook.pack(side="left", fill="both", expand=True)
        self._themed_controls.append(self.notebook)

        self.tab_profiles = tk.Frame(self.notebook.content_parent, bg=p.window_bg, bd=0, highlightthickness=0)
        self.tab_history = tk.Frame(self.notebook.content_parent, bg=p.window_bg, bd=0, highlightthickness=0)
        self.tab_settings = tk.Frame(self.notebook.content_parent, bg=p.window_bg, bd=0, highlightthickness=0)
        self.tab_orders = tk.Frame(self.notebook.content_parent, bg=p.window_bg, bd=0, highlightthickness=0)

        self.notebook.add(self.tab_profiles, text=self._t("tabs.profiles"))
        self.notebook.add(self.tab_history, text=self._t("tabs.history"))
        self.notebook.add(self.tab_settings, text=self._t("tabs.settings"))
        self.notebook.add(self.tab_orders, text=self._t("tabs.orders"))

        self._build_profiles_tab()
        self._build_history_tab()
        self._build_settings_tab()
        self._build_orders_tab()
        self._refresh_main_nav_styles()

    def _show_main_nav_tooltip(self, index: int) -> None:
        self._hide_main_nav_tooltip()
        if self._closed or self._hidden_to_tray:
            return
        btn = getattr(self, "_main_nav_items", {}).get(index)
        if btn is None:
            return
        try:
            if not btn.winfo_exists() or not btn.winfo_ismapped():
                return
            label_text = str(btn.label or "").strip()
            if not label_text:
                return
            p = self._palette
            tk = self._tk
            tip = tk.Toplevel(self.window)
            tip.withdraw()
            tip.overrideredirect(True)
            tip.attributes("-topmost", True)
            tip.configure(bg=p.popup_border)
            inner = tk.Frame(tip, bg=p.popup_bg, bd=0, highlightthickness=0)
            inner.pack(padx=1, pady=1)
            lbl = tk.Label(
                inner,
                text=label_text,
                bg=p.popup_bg,
                fg=p.fg,
                font=(p.font_family, 9, "bold"),
                padx=10,
                pady=5,
            )
            lbl.pack()
            tip.update_idletasks()
            tw = max(40, int(tip.winfo_reqwidth()))
            th = max(24, int(tip.winfo_reqheight()))
            rx = int(btn.winfo_rootx()) + int(btn.winfo_width()) + 6
            ry = int(btn.winfo_rooty()) + (int(btn.winfo_height()) - th) // 2
            tip.geometry(f"{tw}x{th}+{rx}+{ry}")
            tip.deiconify()
            self._main_nav_tooltip = tip
        except Exception:
            self._hide_main_nav_tooltip()

    def _hide_main_nav_tooltip(self) -> None:
        tip = getattr(self, "_main_nav_tooltip", None)
        self._main_nav_tooltip = None
        if tip is not None:
            try:
                tip.destroy()
            except Exception:
                pass

    def _attach_hover_tooltip(self, widget, text: str | Callable[[], str]) -> None:
        """Attach a crisp themed hover tooltip to compact icon buttons (supports dynamic text)."""
        tip_box: dict[str, Any] = {"win": None}

        def _hide(_e=None) -> None:
            w = tip_box.get("win")
            tip_box["win"] = None
            if w is not None:
                try:
                    if w.winfo_exists():
                        w.destroy()
                except Exception:
                    pass

        def _show(_e=None) -> None:
            _hide()
            resolved = text() if callable(text) else str(text or "")
            if getattr(self, "_closed", False) or not resolved:
                return
            try:
                if not widget.winfo_exists():
                    return
                p = self._palette
                tip = self._tk.Toplevel(self.window)
                tip.withdraw()
                tip.overrideredirect(True)
                tip.attributes("-topmost", True)
                tip.configure(bg=p.card_border)
                lbl = self._tk.Label(
                    tip,
                    text=resolved,
                    bg=p.popup_bg,
                    fg=p.fg,
                    font=(p.font_family, 8),
                    padx=8,
                    pady=4,
                )
                lbl.pack(padx=1, pady=1)
                tip.update_idletasks()
                tw = max(40, int(tip.winfo_reqwidth()))
                th = max(22, int(tip.winfo_reqheight()))
                rx = int(widget.winfo_rootx()) + max(0, (int(widget.winfo_width()) - tw) // 2)
                scr_w = int(self.window.winfo_screenwidth() or 1920)
                rx = max(8, min(rx, scr_w - tw - 8))
                ry_below = int(widget.winfo_rooty()) + int(widget.winfo_height()) + 6
                scr_h = int(self.window.winfo_screenheight() or 1080)
                if ry_below + th + 8 > scr_h:
                    ry = max(8, int(widget.winfo_rooty()) - th - 6)
                else:
                    ry = ry_below
                tip.geometry(f"+{rx}+{ry}")
                tip.deiconify()
                tip_box["win"] = tip
            except Exception:
                _hide()

        widget.bind("<Enter>", _show, add="+")
        widget.bind("<Leave>", _hide, add="+")
        widget.bind("<ButtonPress-1>", _hide, add="+")
        widget.bind("<Destroy>", _hide, add="+")

    def _set_main_nav_hover(self, index: int, entering: bool) -> None:
        if entering:
            self._show_main_nav_tooltip(index)
        else:
            self._hide_main_nav_tooltip()

    def _refresh_main_nav_styles(self) -> None:
        active = self.notebook.index(self.notebook.select()) if hasattr(self, "notebook") else 0
        for index, btn in getattr(self, "_main_nav_items", {}).items():
            try:
                btn.set_active(index == active)
                btn.set_badge(bool(self._main_nav_badges.get(index, False)))
            except Exception:
                pass

    def _set_main_nav_badge(self, index: int, visible: bool) -> None:
        flag = bool(visible)
        self._main_nav_badges[index] = flag
        btn = getattr(self, "_main_nav_items", {}).get(index)
        if btn is not None:
            try:
                btn.set_badge(flag)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Tab 1 — Profiles
    # ------------------------------------------------------------------

    def _format_server_display(self, code: str) -> str:
        region_name, utc_short = _SERVER_REGION_SHORT_LABELS.get(code, (code, ""))
        local_hhmm = local_reset_hhmm_for_region(code)
        return self._t(
            "servers.option_local_reset",
            region_name=region_name,
            utc_short=utc_short,
            local_hhmm=local_hhmm,
        )

    def _build_profiles_tab(self) -> None:
        tk = self._tk
        ttk = self._ttk
        p = self._palette
        root = self.tab_profiles

        # Card 1: Current Active Account Pill + Refresh / Rescan UID (anchored top)
        live_card = self._ui["RoundedCard"](root, palette=p, parent_bg=p.window_bg, padx=14, pady=10)
        live_card.pack(side="top", fill="x", pady=(0, 10))
        self._themed_cards.append(live_card)

        live_left = tk.Frame(live_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        live_left.pack(side="left", fill="x", expand=True)

        tk.Label(
            live_left,
            text=self._t("profiles.current_account"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 9, "bold"),
        ).pack(side="left", padx=(0, 10))

        self._account_pill_canvas = tk.Canvas(
            live_left, width=220, height=30, bg=p.card_bg, bd=0, highlightthickness=0,
        )
        self._account_pill_canvas.pack(side="left")
        self._account_pill_photo = None

        live_right = tk.Frame(live_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        live_right.pack(side="right")

        refresh_btn = self._ui["CozyCapsuleButton"](
            live_right,
            text="↻",
            command=lambda: self.refresh_profiles(announce=True),
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=34,
            padx=8,
            font_size=12,
            bold=True,
        )
        refresh_btn.pack(side="left", padx=(0, 8))
        self._attach_hover_tooltip(refresh_btn, self._t("profiles.refresh"))
        self.profiles_refresh_btn = refresh_btn
        self._themed_controls.append(refresh_btn)

        rescan_btn = self._ui["CozyCapsuleButton"](
            live_right,
            text=self._t("profiles.rescan_uid"),
            command=self.trigger_uid_rescan,
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=32,
            min_width=112,
        )
        rescan_btn.pack(side="left")
        self._themed_controls.append(rescan_btn)

        # Card 3: Edit Selected Profile packed side="bottom" BEFORE list_card so it NEVER clips!
        edit_card = self._ui["RoundedCard"](root, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        edit_card.pack(side="bottom", fill="x")
        self._profiles_edit_card = edit_card
        self._themed_cards.append(edit_card)

        tk.Label(
            edit_card.body,
            text=self._t("profiles.section_editor"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        grid = tk.Frame(edit_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)
        grid.columnconfigure(3, weight=1)

        tk.Label(grid, text=self._t("profiles.field_uid"), bg=p.card_bg, fg=p.fg_secondary, font=(p.font_family, 9)).grid(
            row=0, column=0, sticky="w", padx=(0, 10), pady=4,
        )
        uid_entry = self._ui["CozyEntry"](
            grid, textvariable=self._prof_uid_var, palette=p, parent_bg=p.card_bg, readonly=False, width=18,
        )
        uid_entry.grid(row=0, column=1, sticky="ew", padx=(0, 18), pady=4)
        self._prof_uid_entry = uid_entry
        self._themed_controls.append(uid_entry)

        tk.Label(grid, text=self._t("profiles.field_display_name"), bg=p.card_bg, fg=p.fg_secondary, font=(p.font_family, 9)).grid(
            row=0, column=2, sticky="w", padx=(0, 10), pady=4,
        )
        name_entry = self._ui["CozyEntry"](
            grid, textvariable=self._prof_name_var, palette=p, parent_bg=p.card_bg, width=20,
        )
        name_entry.grid(row=0, column=3, sticky="ew", pady=4)
        self._prof_name_entry = name_entry
        self._themed_controls.append(name_entry)

        tk.Label(grid, text=self._t("profiles.field_server"), bg=p.card_bg, fg=p.fg_secondary, font=(p.font_family, 9)).grid(
            row=1, column=0, sticky="w", padx=(0, 10), pady=4,
        )
        self._server_display_to_code = {self._format_server_display(code): code for code in SUPPORTED_SERVER_REGIONS}
        self._server_code_to_display = {v: k for k, v in self._server_display_to_code.items()}
        self.prof_server_combo = self._ui["CozyDropdown"](
            grid,
            textvariable=self._prof_server_var,
            values=tuple(self._server_display_to_code.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=260,
            on_select=self._update_server_reset_hint,
        )
        self.prof_server_combo.grid(row=1, column=1, sticky="ew", padx=(0, 18), pady=4)
        self._themed_controls.append(self.prof_server_combo)

        tk.Label(grid, text=self._t("profiles.field_star_code"), bg=p.card_bg, fg=p.fg_secondary, font=(p.font_family, 9)).grid(
            row=1, column=2, sticky="w", padx=(0, 10), pady=4,
        )
        star_row = tk.Frame(grid, bg=p.card_bg, bd=0, highlightthickness=0)
        star_row.grid(row=1, column=3, sticky="ew", pady=4)
        star_entry = self._ui["CozyEntry"](
            star_row, textvariable=self._prof_star_code_var, palette=p, parent_bg=p.card_bg, width=14,
        )
        star_entry.pack(side="left", fill="x", expand=True)
        self._themed_controls.append(star_entry)

        copy_btn = self._ui["CozyCapsuleButton"](
            star_row,
            text=self._t("profiles.copy_star_code"),
            command=self.copy_selected_star_code,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=78,
            padx=12,
        )
        copy_btn.pack(side="left", padx=(8, 0))
        self._themed_controls.append(copy_btn)

        # Bottom editor action row
        act_row = tk.Frame(edit_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        act_row.pack(fill="x", pady=(10, 0))

        self._prof_reset_lbl = tk.Label(
            act_row,
            textvariable=self._prof_reset_info_var,
            bg=p.card_bg,
            fg=p.muted,
            anchor="w",
            font=(p.font_family, 9),
        )
        self._prof_reset_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))

        btn_group = tk.Frame(act_row, bg=p.card_bg, bd=0, highlightthickness=0)
        btn_group.pack(side="right")

        self.set_tracking_uid_btn = self._ui["CozyCapsuleButton"](
            btn_group,
            text=self._t("profiles.set_tracking_uid"),
            command=self.set_selected_profile_as_tracking_uid,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=126,
            padx=12,
        )
        self.set_tracking_uid_btn.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.set_tracking_uid_btn)

        self.delete_profile_btn = self._ui["CozyCapsuleButton"](
            btn_group,
            text=self._t("profiles.delete_profile"),
            command=self.delete_selected_profile,
            palette=p,
            variant="danger",
            parent_bg=p.card_bg,
            height=34,
            min_width=102,
        )
        self.delete_profile_btn.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.delete_profile_btn)

        self.save_profile_btn = self._ui["CozyCapsuleButton"](
            btn_group,
            text=self._t("profiles.save_profile"),
            command=self.save_selected_profile,
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=34,
            min_width=108,
        )
        self.save_profile_btn.pack(side="left")
        self._themed_controls.append(self.save_profile_btn)

        # Card 2: Discovered UID Profiles Table packed LAST so it scales smoothly between live_card & edit_card
        list_card = self._ui["RoundedCard"](root, palette=p, parent_bg=p.window_bg, padx=14, pady=11)
        list_card.pack(side="top", fill="both", expand=True, pady=(0, 10))
        self._profiles_list_card = list_card
        self._themed_cards.append(list_card)

        list_hdr = tk.Frame(list_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        list_hdr.pack(fill="x", pady=(0, 8))
        tk.Label(
            list_hdr,
            text=self._t("profiles.section_list"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
        ).pack(side="left")
        self._prof_count_lbl = tk.Label(
            list_hdr,
            text="0",
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 8, "bold"),
            padx=7,
            pady=1,
        )
        self._prof_count_lbl.pack(side="left", padx=(8, 0))

        table_wrap = tk.Frame(list_card.body, bg=p.tree_bg, bd=0, highlightthickness=0)
        table_wrap.pack(fill="both", expand=True)
        cols = ("uid", "name", "server", "star_code")
        self.profiles_tree = ttk.Treeview(table_wrap, columns=cols, show="headings", height=3, style="PEP.Treeview")
        self.profiles_tree.heading("uid", text=self._t("profiles.col_uid"))
        self.profiles_tree.heading("name", text=self._t("profiles.col_name"))
        self.profiles_tree.heading("server", text=self._t("profiles.col_server"))
        self.profiles_tree.heading("star_code", text=self._t("profiles.col_star_code"))
        self.profiles_tree.column("uid", width=130, minwidth=95, anchor="w", stretch=False)
        self.profiles_tree.column("name", width=170, minwidth=110, anchor="w", stretch=True)
        self.profiles_tree.column("server", width=250, minwidth=165, anchor="w", stretch=True)
        self.profiles_tree.column("star_code", width=155, minwidth=105, anchor="w", stretch=False)
        self.profiles_tree.pack(side="left", fill="both", expand=True)
        self.profiles_tree.bind("<<TreeviewSelect>>", self._on_profile_selected)
        self._create_auto_hide_scrollbar(table_wrap, target=self.profiles_tree)

    def _create_auto_hide_scrollbar(
        self,
        parent: Any,
        *,
        target: Any,
        padx: tuple[int, int] | int = (0, 0),
        slot_bg: str | None = None,
    ) -> Any:
        """Create a themed vertical scrollbar that auto-hides when content fits viewport.

        Mounts inside a fixed-width 10px slot frame so toggling scrollbar visibility
        never causes horizontal layout jitter.
        """
        tk = self._tk
        ttk = self._ttk
        if slot_bg is None:
            try:
                slot_bg = str(parent.cget("bg"))
            except Exception:
                slot_bg = self._palette.window_bg
        slot = tk.Frame(parent, width=10, bg=slot_bg, bd=0, highlightthickness=0)
        slot.pack_propagate(False)
        slot.pack(side="right", fill="y", padx=padx)
        sb = ttk.Scrollbar(
            slot,
            orient="vertical",
            command=target.yview,
            style="PEP.Vertical.TScrollbar",
        )

        def _on_yscroll(first: str, last: str) -> None:
            try:
                sb.set(first, last)
            except Exception:
                return
            try:
                f_val = float(first)
                l_val = float(last)
            except (TypeError, ValueError):
                return
            needs_scroll = not (f_val <= 0.001 and l_val >= 0.999)
            try:
                if needs_scroll:
                    if not sb.winfo_manager():
                        sb.pack(fill="both", expand=True)
                else:
                    if sb.winfo_manager():
                        sb.pack_forget()
            except Exception:
                pass

        target.configure(yscrollcommand=_on_yscroll)
        self._scrollbar_targets[sb] = target
        self._scrollbar_targets[slot] = target
        sb._auto_hide_slot = slot
        return sb

    def _is_streamer_mode(self) -> bool:
        var = getattr(self, "_streamer_mode_var", None)
        if var is not None:
            try:
                return bool(var.get())
            except Exception:
                pass
        return bool(getattr(self.overlay_settings, "streamer_mode", False))

    def _format_uid_for_ui(self, uid: str | None) -> str:
        text = str(uid or "").strip()
        if not text:
            return ""
        if self._is_streamer_mode():
            return "••••••••"
        return text

    def _mask_label_for_ui(self, label: str | None, uid: str | None) -> str:
        clean_label = str(label or "").strip()
        clean_uid = str(uid or "").strip()
        if not self._is_streamer_mode() or not clean_label:
            return clean_label
        if clean_uid and clean_uid in clean_label:
            return clean_label.replace(clean_uid, "••••••••")
        return clean_label

    def _draw_account_pill(self) -> None:
        if not hasattr(self, "_account_pill_canvas"):
            return
        p = self._palette
        c = self._account_pill_canvas
        uid = self._active_live_uid
        if uid:
            disp_uid = self._format_uid_for_ui(uid)
            prof = next((item for item in self._profiles_cache if item.uid == uid), None)
            if prof is not None and prof.label and prof.label not in (uid, f"UID {uid}"):
                disp_label = self._mask_label_for_ui(prof.label, uid)
                text = f"{disp_label} · {disp_uid}"
            else:
                text = f"UID · {disp_uid}"
            locked = True
            dot_col = p.status_green_dot if self._live_status_state == "connected" else p.status_amber_dot
            fill, border, fg = p.card_alt, p.accent_gold, p.fg
        else:
            text = self._t("profiles.uid_unidentified")
            locked = False
            dot_col = p.muted
            fill, border, fg = p.input_readonly_bg, p.card_border, p.muted

        self._account_pill_var.set(text)
        sig = (text, locked, dot_col, fill, border, fg, p.card_bg)
        if sig == getattr(self, "_last_account_pill_sig", None) and getattr(self, "_account_pill_photo", None) is not None:
            return
        self._last_account_pill_sig = sig
        tw = _measure_text_px(c, text, p.font_family, 9, bold=locked)
        w = max(156, min(420, tw + 44))
        h = 30
        c.configure(width=w, height=h, bg=p.card_bg)
        c.delete("all")
        self._account_pill_photo = _render_rounded_photo(
            c, w, h, h // 2, fill=fill, outline=border, bg_fill=p.card_bg, outline_width=1,
        )
        if self._account_pill_photo is not None:
            c.create_image(0, 0, anchor="nw", image=self._account_pill_photo)
        else:
            _draw_canvas_rounded_box(c, 1, 1, w - 1, h - 1, h / 2, fill=fill, outline=border)
        cy = h / 2.0
        c.create_oval(12, cy - 4, 20, cy + 4, fill=dot_col, outline="")
        c.create_text(
            27, cy, text=text, anchor="w", fill=fg,
            font=(p.font_family, 9, "bold") if locked else (p.font_family, 9),
        )

    # ------------------------------------------------------------------
    # Tab 2 — Session History (Compact KPI Strip + Filter & Sort Table)
    # ------------------------------------------------------------------

    def _build_history_tab(self) -> None:
        tk = self._tk
        ttk = self._ttk
        p = self._palette
        root = self.tab_history

        # Top compact filter bar (ZERO CSV / Excel buttons)
        filters = tk.Frame(root, bg=p.window_bg, bd=0, highlightthickness=0)
        filters.pack(fill="x", pady=(0, 8))

        tk.Label(filters, text=self._t("history.filter_uid"), bg=p.window_bg, fg=p.fg_secondary, font=(p.font_family, 9, "bold")).pack(
            side="left", padx=(0, 6),
        )
        self.hist_uid_combo = self._ui["CozyDropdown"](
            filters, textvariable=self._hist_uid_var, values=(),
            palette=p, parent_bg=p.window_bg, width=196, height=32,
            on_select=self.refresh_history,
        )
        self.hist_uid_combo.pack(side="left", padx=(0, 12))
        self._themed_controls.append(self.hist_uid_combo)

        tk.Label(filters, text=self._t("history.filter_date"), bg=p.window_bg, fg=p.fg_secondary, font=(p.font_family, 9, "bold")).pack(
            side="left", padx=(0, 6),
        )
        self.hist_date_combo = self._ui["CozyDropdown"](
            filters, textvariable=self._hist_date_var, values=(),
            palette=p, parent_bg=p.window_bg, width=146, height=32,
            on_select=self.refresh_history,
        )
        self.hist_date_combo.pack(side="left", padx=(0, 12))
        self._themed_controls.append(self.hist_date_combo)

        hist_refresh = self._ui["CozyCapsuleButton"](
            filters,
            text="↻",
            command=lambda: self.refresh_history(announce=True),
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=32,
            min_width=34,
            padx=8,
            font_size=12,
            bold=True,
        )
        hist_refresh.pack(side="right")
        self._attach_hover_tooltip(hist_refresh, self._t("history.refresh"))
        self.history_refresh_btn = hist_refresh
        self._themed_controls.append(hist_refresh)

        # Resizable vertical splitter between Sessions table (top) and Session Detail (bottom) (Item #16)
        # opaqueresize=False glides a crisp divider line with zero mid-drag Treeview/RoundedCard smear.
        hist_paned = tk.PanedWindow(
            root,
            orient="vertical",
            bg=p.window_bg,
            bd=0,
            sashwidth=8,
            sashpad=2,
            sashrelief="flat",
            showhandle=False,
            opaqueresize=False,
            sashcursor="sb_v_double_arrow",
        )
        hist_paned.pack(side="top", fill="both", expand=True)
        self._history_splitter = hist_paned

        top_pane = tk.Frame(hist_paned, bg=p.window_bg, bd=0, highlightthickness=0)
        bot_pane = tk.Frame(hist_paned, bg=p.window_bg, bd=0, highlightthickness=0)

        # Card 1: Sessions Table (responsive minwidths so narrow & stretched widths never overflow)
        sess_card = self._ui["RoundedCard"](top_pane, palette=p, parent_bg=p.window_bg, padx=12, pady=9)
        sess_card.pack(fill="both", expand=True, pady=(0, 2))
        self._themed_cards.append(sess_card)

        sess_wrap = tk.Frame(sess_card.body, bg=p.tree_bg, bd=0, highlightthickness=0)
        sess_wrap.pack(fill="both", expand=True)
        cols = ("time", "duration", "stamina", "coins", "fauna", "gather")
        self.history_tree = ttk.Treeview(sess_wrap, columns=cols, show="headings", height=4, style="PEP.Treeview")
        col_specs = (
            ("time", 214, 155, "w", True),
            ("duration", 132, 114, "center", False),
            ("stamina", 106, 90, "center", False),
            ("coins", 92, 72, "center", False),
            ("fauna", 242, 150, "w", True),
            ("gather", 84, 68, "center", False),
        )
        for key, col_w, min_w, anchor, stretch in col_specs:
            self.history_tree.heading(key, text=self._t(f"history.col_{key}"))
            self.history_tree.column(key, width=col_w, minwidth=min_w, anchor=anchor, stretch=stretch)
        self.history_tree.pack(side="left", fill="both", expand=True)
        self.history_tree.bind("<<TreeviewSelect>>", self._on_session_selected)
        self._create_auto_hide_scrollbar(sess_wrap, target=self.history_tree)

        # Card 2: Redesigned Selected Session Detail (KPI Strip + Filter/Sort Bar + Localized Table)
        detail_card = self._ui["RoundedCard"](bot_pane, palette=p, parent_bg=p.window_bg, padx=12, pady=10)
        detail_card.pack(fill="both", expand=True, pady=(2, 0))
        self._themed_cards.append(detail_card)

        hist_paned.add(top_pane, minsize=128, height=168, stretch="first")
        hist_paned.add(bot_pane, minsize=220, stretch="always")

        def _on_hist_splitter_release(_ev=None) -> None:
            def _clean_repaint() -> None:
                try:
                    hist_paned.update_idletasks()
                    for card in (sess_card, detail_card):
                        redraw = getattr(card, "_redraw", None)
                        if callable(redraw):
                            redraw()
                    if sys.platform == "win32":
                        hwnd = int(hist_paned.winfo_id())
                        if hwnd > 0:
                            # RDW_INVALIDATE | RDW_ERASE | RDW_UPDATENOW | RDW_ALLCHILDREN (0x0185)
                            ctypes.windll.user32.RedrawWindow(hwnd, None, None, 0x0185)
                except Exception:
                    pass
            try:
                self.root.after_idle(_clean_repaint)
            except Exception:
                _clean_repaint()

        hist_paned.bind("<ButtonRelease-1>", _on_hist_splitter_release, add="+")

        det_hdr = tk.Frame(detail_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        det_hdr.pack(fill="x", pady=(0, 6))
        tk.Label(
            det_hdr,
            text=self._t("history.detail_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
        ).pack(side="left")
        self._detail_session_meta_lbl = tk.Label(
            det_hdr,
            text="",
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
        )
        self._detail_session_meta_lbl.pack(side="right")

        # Compact KPI pill strip (non-zero metrics + bundled PNG icons; reflows live on resize!)
        self._kpi_strip_host = tk.Frame(detail_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        self._kpi_strip_host.pack(fill="x", pady=(0, 8))
        self._kpi_strip_host.bind("<Configure>", self._on_kpi_host_configure)
        self._kpi_pill_photos: list[object] = []

        # Interactive Search + Group Filter + Tier Filter bar
        bar = tk.Frame(detail_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        bar.pack(fill="x", pady=(0, 7))

        self.hist_search_entry = self._ui["CozyEntry"](
            bar,
            textvariable=self._hist_search_var,
            palette=p,
            parent_bg=p.card_bg,
            placeholder=self._t("history.search_placeholder"),
            width=18,
            height=30,
        )
        self.hist_search_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._themed_controls.append(self.hist_search_entry)

        all_lbl = self._t("history.filter_all")
        self._group_display_to_key: dict[str, str] = {all_lbl: "all"}
        for gkey in HISTORY_ITEM_GROUP_KEYS:
            self._group_display_to_key[localize_item_group(gkey, self.language)] = gkey
        if self._hist_group_var.get() not in self._group_display_to_key:
            self._hist_group_var.set(all_lbl)

        tk.Label(bar, text=self._t("history.filter_group"), bg=p.card_bg, fg=p.muted, font=(p.font_family, 8, "bold")).pack(
            side="left", padx=(0, 4),
        )
        self.hist_group_combo = self._ui["CozyDropdown"](
            bar,
            textvariable=self._hist_group_var,
            values=tuple(self._group_display_to_key.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=158,
            height=30,
            on_select=self._apply_history_item_filters,
        )
        self.hist_group_combo.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.hist_group_combo)

        self._tier_display_to_key: dict[str, str] = {
            all_lbl: "all",
            self._t("tiers.gold"): "gold",
            self._t("tiers.purple"): "purple",
            self._t("tiers.white"): "common",
        }
        if self._hist_tier_var.get() not in self._tier_display_to_key:
            self._hist_tier_var.set(all_lbl)

        tk.Label(bar, text=self._t("history.filter_tier"), bg=p.card_bg, fg=p.muted, font=(p.font_family, 8, "bold")).pack(
            side="left", padx=(0, 4),
        )
        self.hist_tier_combo = self._ui["CozyDropdown"](
            bar,
            textvariable=self._hist_tier_var,
            values=tuple(self._tier_display_to_key.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=102,
            height=30,
            on_select=self._apply_history_item_filters,
        )
        self.hist_tier_combo.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.hist_tier_combo)

        self._hist_count_lbl = tk.Label(
            bar,
            textvariable=self._hist_items_count_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8, "bold"),
        )
        self._hist_count_lbl.pack(side="right")

        # Sortable, 100% localized item list table
        items_wrap = tk.Frame(detail_card.body, bg=p.tree_bg, bd=0, highlightthickness=0)
        items_wrap.pack(fill="both", expand=True)
        icols = ("name", "category", "tier", "qty")
        self.items_tree = ttk.Treeview(items_wrap, columns=icols, show="headings", height=4, style="PEP.Treeview")
        self.items_tree.column("name", width=270, minwidth=140, anchor="w", stretch=True)
        self.items_tree.column("category", width=178, minwidth=125, anchor="w", stretch=False)
        self.items_tree.column("tier", width=124, minwidth=96, anchor="center", stretch=False)
        self.items_tree.column("qty", width=118, minwidth=102, anchor="center", stretch=False)
        for col_id in icols:
            self.items_tree.heading(col_id, command=lambda c=col_id: self.toggle_history_sort(c))
        self._update_items_tree_headings()
        self.items_tree.pack(side="left", fill="both", expand=True)
        self._create_auto_hide_scrollbar(items_wrap, target=self.items_tree)

    # ------------------------------------------------------------------
    # Tab 4 — Orders (Standalone Product-Management 3-Block Layout)
    # ------------------------------------------------------------------

    def _record_orders_file_stamp(self) -> None:
        try:
            st = self.orders_path.stat()
            self._orders_file_stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._orders_file_stamp = None

    def _orders_tab_selected(self) -> bool:
        try:
            return int(self.notebook.index(self.notebook.select())) == 3
        except Exception:
            return False

    def _confirm_orders_action(self, title: str, body: str) -> bool:
        if self._orders_confirm_fn is not None:
            return bool(self._orders_confirm_fn(title, body))
        return bool(self._show_cozy_confirm(title, body, danger=True))

    def _build_orders_tab(self) -> None:
        tk = self._tk
        ttk = self._ttk
        p = self._palette
        root = self.tab_orders

        # Top toolbar: Title + Orders Overlay toggle + Reset Position + [+ Add Order]
        top_bar = tk.Frame(root, bg=p.window_bg, bd=0, highlightthickness=0)
        top_bar.pack(side="top", fill="x", pady=(0, 8))

        tk.Label(
            top_bar,
            text=self._t("orders.tab_title"),
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 15, "bold"),
        ).pack(side="left")

        self.orders_add_btn = self._ui["CozyCapsuleButton"](
            top_bar,
            text=self._t("orders.btn_add_order"),
            command=self.open_add_order_dialog,
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=30,
            min_width=108,
            padx=13,
            font_size=8,
            bold=True,
        )
        self.orders_add_btn.pack(side="right", padx=(6, 0))
        self._themed_controls.append(self.orders_add_btn)

        self.orders_reset_pos_btn = self._ui["CozyCapsuleButton"](
            top_bar,
            text=self._t("orders.btn_reset_overlay_pos"),
            command=self.reset_orders_overlay_pos,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=30,
            min_width=102,
            padx=10,
            font_size=8,
        )
        self.orders_reset_pos_btn.pack(side="right", padx=(6, 0))
        self._themed_controls.append(self.orders_reset_pos_btn)

        ov_toggle_wrap = tk.Frame(top_bar, bg=p.window_bg, bd=0, highlightthickness=0)
        ov_toggle_wrap.pack(side="right", padx=(0, 8))
        tk.Label(
            ov_toggle_wrap,
            text=self._t("orders.overlay_toggle_label"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 8, "bold"),
        ).pack(side="left", padx=(0, 6))
        self.orders_overlay_toggle = self._ui["CozyToggleSwitch"](
            ov_toggle_wrap,
            variable=self._show_orders_overlay_var,
            command=self._on_orders_overlay_toggle_changed,
            palette=p,
            parent_bg=p.window_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.orders_overlay_toggle.pack(side="left")
        self._themed_controls.append(self.orders_overlay_toggle)

        # Initialize headless quick-create vars (keeps helper APIs compatible without cluttering the page)
        if not hasattr(self, "_quick_cat_enabled_vars"):
            self._quick_cat_enabled_vars = {
                "fish": tk.BooleanVar(value=True),
                "shore_creature": tk.BooleanVar(value=False),
                "bug": tk.BooleanVar(value=False),
            }
            self._quick_cat_target_vars = {
                cat: tk.StringVar(value="100") for cat in FAUNA_CATEGORY_KEYS
            }
            self._quick_batch_var = tk.StringVar(value="1")
            self._quick_customer_var = tk.StringVar(value="")
            self._quick_uid_var = tk.StringVar(value="")
            self._quick_error_var = tk.StringVar(value="")

        # Row 2: Pinned 3-tab switcher bar (Đang làm | Hàng đợi | Lịch sử) + right-aligned Today summary
        pinned_bar = tk.Frame(root, bg=p.window_bg, bd=0, highlightthickness=0)
        pinned_bar.pack(side="top", fill="x", pady=(0, 10))

        seg_box = tk.Frame(pinned_bar, bg=p.window_bg, bd=0, highlightthickness=0)
        seg_box.pack(side="left")

        cur_subtab = self._orders_active_subtab if self._orders_active_subtab in ("in_progress", "queue", "history") else "in_progress"
        self._orders_active_subtab = cur_subtab

        self.orders_tab_in_progress_btn = self._ui["CozyCapsuleButton"](
            seg_box,
            text=self._t("orders.tab_in_progress_fmt", count=0),
            command=lambda: self.select_orders_subtab("in_progress"),
            palette=p,
            variant="primary" if cur_subtab == "in_progress" else "secondary",
            parent_bg=p.window_bg,
            height=30,
            min_width=112,
            padx=12,
            font_size=9,
            bold=(cur_subtab == "in_progress"),
        )
        self.orders_tab_in_progress_btn.pack(side="left", padx=(0, 6))
        self._themed_controls.append(self.orders_tab_in_progress_btn)

        self.orders_tab_queue_btn = self._ui["CozyCapsuleButton"](
            seg_box,
            text=self._t("orders.tab_queue_fmt", count=0),
            command=lambda: self.select_orders_subtab("queue"),
            palette=p,
            variant="primary" if cur_subtab == "queue" else "secondary",
            parent_bg=p.window_bg,
            height=30,
            min_width=108,
            padx=12,
            font_size=9,
            bold=(cur_subtab == "queue"),
        )
        self.orders_tab_queue_btn.pack(side="left", padx=(0, 6))
        self._themed_controls.append(self.orders_tab_queue_btn)

        self.orders_tab_history_btn = self._ui["CozyCapsuleButton"](
            seg_box,
            text=self._t("orders.tab_history_fmt", count=0),
            command=lambda: self.select_orders_subtab("history"),
            palette=p,
            variant="primary" if cur_subtab == "history" else "secondary",
            parent_bg=p.window_bg,
            height=30,
            min_width=102,
            padx=12,
            font_size=9,
            bold=(cur_subtab == "history"),
        )
        self.orders_tab_history_btn.pack(side="left")
        self._themed_controls.append(self.orders_tab_history_btn)

        # Persistent Today's category totals strip (updated IN-PLACE, 0 widget destructions)
        self._orders_daily_strip = tk.Frame(
            pinned_bar, bg=p.card_alt, bd=0, highlightthickness=0, padx=10, pady=5,
        )
        self._orders_daily_strip.pack(side="right")
        self._build_orders_daily_strip_widgets()

        # Spacious dedicated tab body below pinned header + 3-tab bar
        self._orders_subtab_host = tk.Frame(root, bg=p.window_bg, bd=0, highlightthickness=0)
        self._orders_subtab_host.pack(side="top", fill="both", expand=True)

        # ---- Sub-pane 1: Đang làm (Active Order Hero Card + Other Paused Orders ONLY) ----
        self._orders_in_progress_pane = tk.Frame(self._orders_subtab_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._orders_scroll_canvas = tk.Canvas(
            self._orders_in_progress_pane, bg=p.window_bg, bd=0, highlightthickness=0,
        )
        self._orders_scroll_canvas.pack(side="left", fill="both", expand=True)
        self._create_auto_hide_scrollbar(self._orders_in_progress_pane, target=self._orders_scroll_canvas, padx=(6, 0))

        self._orders_body = tk.Frame(self._orders_scroll_canvas, bg=p.window_bg, bd=0, highlightthickness=0)
        self._orders_canvas_win = self._orders_scroll_canvas.create_window(
            (0, 0), window=self._orders_body, anchor="nw",
        )
        self._scrollable_canvases[self._orders_scroll_canvas] = (self._orders_body, self._orders_canvas_win)
        self._orders_body.bind(
            "<Configure>",
            lambda _e: self._refresh_canvas_scrollregion(
                self._orders_scroll_canvas, self._orders_body, self._orders_canvas_win, reset_top=False,
            ),
        )
        self._orders_scroll_canvas.bind(
            "<Configure>",
            lambda _e: self._refresh_canvas_scrollregion(
                self._orders_scroll_canvas, self._orders_body, self._orders_canvas_win, reset_top=False,
            ),
        )

        self._orders_active_card = self._ui["RoundedCard"](
            self._orders_body, palette=p, parent_bg=p.window_bg, padx=16, pady=14,
        )
        self._orders_active_card.pack(side="top", fill="x", pady=(0, 10))
        self._themed_cards.append(self._orders_active_card)
        self._orders_active_host = tk.Frame(
            self._orders_active_card.body, bg=p.card_bg, bd=0, highlightthickness=0,
        )
        self._orders_active_host.pack(fill="x")
        self._orders_elapsed_lbl = None

        # Other paused orders card (auto-hidden when only the Hero order exists -> ZERO duplicate Hero!)
        self._orders_in_progress_other_card = self._ui["RoundedCard"](
            self._orders_body, palette=p, parent_bg=p.window_bg, padx=14, pady=12,
        )
        self._themed_cards.append(self._orders_in_progress_other_card)
        self._orders_in_progress_rows_host = tk.Frame(
            self._orders_in_progress_other_card.body, bg=p.card_bg, bd=0, highlightthickness=0,
        )
        self._orders_in_progress_rows_host.pack(fill="both", expand=True)

        # ---- Sub-pane 2: Hàng đợi (Full body height dedicated to queued orders) ----
        self._orders_queue_pane = tk.Frame(self._orders_subtab_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._orders_queue_card = self._ui["RoundedCard"](
            self._orders_queue_pane, palette=p, parent_bg=p.window_bg, padx=14, pady=12,
        )
        self._orders_queue_card.pack(fill="both", expand=True)
        self._themed_cards.append(self._orders_queue_card)

        q_scroll_wrap = tk.Frame(self._orders_queue_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        q_scroll_wrap.pack(fill="both", expand=True)
        self._orders_queue_canvas = tk.Canvas(q_scroll_wrap, bg=p.card_bg, bd=0, highlightthickness=0)
        self._orders_queue_canvas.pack(side="left", fill="both", expand=True)
        self._create_auto_hide_scrollbar(q_scroll_wrap, target=self._orders_queue_canvas, padx=(6, 0))
        self._orders_queue_rows_host = tk.Frame(self._orders_queue_canvas, bg=p.card_bg, bd=0, highlightthickness=0)
        self._orders_queue_win = self._orders_queue_canvas.create_window(
            (0, 0), window=self._orders_queue_rows_host, anchor="nw",
        )
        self._scrollable_canvases[self._orders_queue_canvas] = (self._orders_queue_rows_host, self._orders_queue_win)
        self._orders_queue_rows_host.bind(
            "<Configure>",
            lambda _e: self._refresh_canvas_scrollregion(
                self._orders_queue_canvas, self._orders_queue_rows_host, self._orders_queue_win, reset_top=False,
            ),
        )
        self._orders_queue_canvas.bind(
            "<Configure>",
            lambda _e: self._refresh_canvas_scrollregion(
                self._orders_queue_canvas, self._orders_queue_rows_host, self._orders_queue_win, reset_top=False,
            ),
        )

        # ---- Sub-pane 3: Lịch sử (Full body height for Filter/Search + 10+ visible History rows!) ----
        self._orders_history_pane = tk.Frame(self._orders_subtab_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._orders_board_card = self._ui["RoundedCard"](
            self._orders_history_pane, palette=p, parent_bg=p.window_bg, padx=14, pady=12,
        )
        self._orders_board_card.pack(fill="both", expand=True)
        self._themed_cards.append(self._orders_board_card)

        f_bar = tk.Frame(self._orders_board_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        f_bar.pack(fill="x", pady=(0, 8))

        if self._orders_history_filter not in ("all", "completed", "cancelled"):
            self._orders_history_filter = "all"
        self._orders_filter_btns: dict[str, Any] = {}
        for fkey, i18n_key in (
            ("all", "orders.filter_all"),
            ("completed", "orders.filter_completed"),
            ("cancelled", "orders.filter_cancelled"),
        ):
            btn = self._ui["CozyCapsuleButton"](
                f_bar,
                text=self._t(i18n_key),
                command=lambda k=fkey: self.set_orders_history_filter(k),
                palette=p,
                variant="primary" if self._orders_history_filter == fkey else "secondary",
                parent_bg=p.card_bg,
                height=28,
                min_width=64,
                padx=10,
                font_size=8,
                bold=(self._orders_history_filter == fkey),
            )
            btn.pack(side="left", padx=(0, 5))
            self._orders_filter_btns[fkey] = btn
            self._themed_controls.append(btn)

        self.orders_search_entry = self._ui["CozyEntry"](
            f_bar,
            textvariable=self._orders_search_var,
            palette=p,
            parent_bg=p.card_bg,
            placeholder=self._t("orders.search_placeholder"),
            width=22,
            height=28,
        )
        self.orders_search_entry.pack(side="right", fill="x", expand=True, padx=(10, 0))
        self._themed_controls.append(self.orders_search_entry)

        h_wrap = tk.Frame(self._orders_board_card.body, bg=p.tree_bg, bd=0, highlightthickness=0)
        h_wrap.pack(fill="both", expand=True)
        hcols = ("code", "completed_at", "customer", "uid", "items", "actual_target", "elapsed", "status")
        self.orders_history_tree = ttk.Treeview(
            h_wrap, columns=hcols, show="headings", height=14, style="PEP.Treeview",
        )
        col_specs = (
            ("code", 64, 56, "center", False),
            ("completed_at", 128, 114, "center", False),
            ("customer", 96, 72, "w", True),
            ("uid", 88, 70, "center", False),
            ("items", 220, 140, "w", True),
            ("actual_target", 116, 102, "center", False),
            ("elapsed", 104, 92, "center", False),
            ("status", 92, 82, "center", False),
        )
        for col_id, col_w, min_w, anchor, stretch in col_specs:
            self.orders_history_tree.heading(col_id, text=self._t(f"orders.col_{col_id}"))
            self.orders_history_tree.column(col_id, width=col_w, minwidth=min_w, anchor=anchor, stretch=stretch)
        self.orders_history_tree.pack(side="left", fill="both", expand=True)
        self._create_auto_hide_scrollbar(h_wrap, target=self.orders_history_tree)

        self._apply_orders_subtab_visibility()

    def _build_orders_quick_create_strip(self, parent) -> None:
        """Build the effortless inline 2-click order composer inside the Orders tab."""
        tk = self._tk
        p = self._palette

        if not hasattr(self, "_quick_cat_enabled_vars"):
            self._quick_cat_enabled_vars = {
                "fish": tk.BooleanVar(value=True),
                "shore_creature": tk.BooleanVar(value=False),
                "bug": tk.BooleanVar(value=False),
            }
            self._quick_cat_target_vars = {
                cat: tk.StringVar(value="100") for cat in FAUNA_CATEGORY_KEYS
            }
            self._quick_batch_var = tk.StringVar(value="1")
            self._quick_customer_var = tk.StringVar(value="")
            self._quick_uid_var = tk.StringVar(value="")
            self._quick_error_var = tk.StringVar(value="")

        # Row 1: Title + Preset Chips (50 / 100 / 200 / 500 / 1000) + [All 3]
        hdr = tk.Frame(parent, bg=p.card_bg, bd=0, highlightthickness=0)
        hdr.pack(fill="x", pady=(0, 8))

        tk.Label(
            hdr,
            text=self._t("orders.quick_create_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
        ).pack(side="left", padx=(0, 12))

        self._quick_preset_btns: dict[int, Any] = {}
        for val in QUICK_ORDER_PRESETS:
            pbtn = self._ui["CozyCapsuleButton"](
                hdr,
                text=str(val),
                command=lambda v=val: self.quick_apply_preset(v),
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=24,
                min_width=42,
                padx=8,
                font_size=8,
            )
            pbtn.pack(side="left", padx=2)
            self._quick_preset_btns[val] = pbtn
            self._themed_controls.append(pbtn)

        all_on = all(self._quick_cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        self.orders_quick_all3_btn = self._ui["CozyCapsuleButton"](
            hdr,
            text=self._t("orders.btn_all_three"),
            command=self.quick_toggle_all_three,
            palette=p,
            variant="primary" if all_on else "secondary",
            parent_bg=p.card_bg,
            height=24,
            min_width=70,
            padx=10,
            font_size=8,
            bold=all_on,
        )
        self.orders_quick_all3_btn.pack(side="right")
        self._themed_controls.append(self.orders_quick_all3_btn)

        # Row 2: 3 Category Pills + inline per-category target inputs
        cats_row = tk.Frame(parent, bg=p.card_bg, bd=0, highlightthickness=0)
        cats_row.pack(fill="x", pady=(0, 8))
        self._quick_cat_pills: dict[str, Any] = {}
        self._quick_cat_entries: dict[str, Any] = {}
        for idx, cat in enumerate(FAUNA_CATEGORY_KEYS):
            cats_row.columnconfigure(idx, weight=1, uniform="qcat")
            cell = tk.Frame(cats_row, bg=p.card_bg, bd=0, highlightthickness=0)
            cell.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 8, 0))

            icon_photo = self._get_icon_photo(FAUNA_CATEGORY_ICON_KEYS[cat], 18)
            pill = self._ui["CozyGatherPill"](
                cell,
                category=cat,
                text=localize_order_category(cat, self.language),
                variable=self._quick_cat_enabled_vars[cat],
                icon_photo=icon_photo,
                command=self._sync_quick_all3_btn,
                palette=p,
                parent_bg=p.card_bg,
            )
            pill.pack(side="left", fill="x", expand=True, padx=(0, 6))
            self._quick_cat_pills[cat] = pill
            self._themed_controls.append(pill)

            ent = self._ui["CozyEntry"](
                cell,
                textvariable=self._quick_cat_target_vars[cat],
                palette=p,
                parent_bg=p.card_bg,
                width=5,
                height=34,
                pixel_width=64,
            )
            ent.entry.configure(justify="center", font=(p.font_family, 9, "bold"))
            ent.entry.bind("<KeyPress>", lambda ev, c=cat: self._on_quick_cat_keypress(c, ev), add="+")
            ent.entry.bind("<Return>", lambda _e: self.submit_quick_order(start_now=self.order_manager.active_order is None))
            ent.pack(side="right")
            self._quick_cat_entries[cat] = ent
            self._themed_controls.append(ent)

        # Row 3: Qty + Optional Customer/UID + [+ Queue] & [+ Create & Start]
        meta_row = tk.Frame(parent, bg=p.card_bg, bd=0, highlightthickness=0)
        meta_row.pack(fill="x")

        tk.Label(
            meta_row,
            text=self._t("orders.quick_count_label"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8, "bold"),
        ).pack(side="left", padx=(0, 5))

        self.orders_quick_batch_entry = self._ui["CozyEntry"](
            meta_row,
            textvariable=self._quick_batch_var,
            palette=p,
            parent_bg=p.card_bg,
            width=4,
            height=30,
            pixel_width=46,
        )
        self.orders_quick_batch_entry.entry.configure(justify="center", font=(p.font_family, 9, "bold"))
        self.orders_quick_batch_entry.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.orders_quick_batch_entry)

        self.orders_quick_customer_entry = self._ui["CozyEntry"](
            meta_row,
            textvariable=self._quick_customer_var,
            palette=p,
            parent_bg=p.card_bg,
            placeholder=self._t("orders.quick_customer_placeholder"),
            width=14,
            height=30,
            pixel_width=138,
        )
        self.orders_quick_customer_entry.pack(side="left", padx=(0, 6))
        self._themed_controls.append(self.orders_quick_customer_entry)

        self.orders_quick_uid_entry = self._ui["CozyEntry"](
            meta_row,
            textvariable=self._quick_uid_var,
            palette=p,
            parent_bg=p.card_bg,
            placeholder=self._t("orders.quick_uid_placeholder"),
            width=11,
            height=30,
            pixel_width=112,
        )
        self.orders_quick_uid_entry.pack(side="left", padx=(0, 10))
        self._themed_controls.append(self.orders_quick_uid_entry)

        self.orders_quick_start_btn = self._ui["CozyCapsuleButton"](
            meta_row,
            text=self._t("orders.btn_create_start_short"),
            command=lambda: self.submit_quick_order(start_now=True),
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=30,
            min_width=118,
            padx=12,
            font_size=8,
            bold=True,
        )
        self.orders_quick_start_btn.pack(side="right", padx=(6, 0))
        self._themed_controls.append(self.orders_quick_start_btn)

        self.orders_quick_queue_btn = self._ui["CozyCapsuleButton"](
            meta_row,
            text=self._t("orders.btn_queue_short"),
            command=lambda: self.submit_quick_order(start_now=False),
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=30,
            min_width=92,
            padx=10,
            font_size=8,
        )
        self.orders_quick_queue_btn.pack(side="right")
        self._themed_controls.append(self.orders_quick_queue_btn)

        self._quick_error_lbl = tk.Label(
            parent,
            textvariable=self._quick_error_var,
            bg=p.card_bg,
            fg=p.danger_fg,
            font=(p.font_family, 8, "bold"),
            anchor="w",
        )

    def _sync_quick_all3_btn(self) -> None:
        if not hasattr(self, "orders_quick_all3_btn"):
            return
        all_on = all(self._quick_cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        self.orders_quick_all3_btn.configure(variant="primary" if all_on else "secondary", bold=all_on)

    def _on_quick_cat_keypress(self, cat: str, event=None) -> None:
        ch = getattr(event, "char", "") or ""
        if ch.isdigit() and not self._quick_cat_enabled_vars[cat].get():
            self._quick_cat_enabled_vars[cat].set(True)
            self._sync_quick_all3_btn()

    def quick_toggle_order_category(self, category: str) -> bool:
        """Toggle one fauna category pill in the inline Quick-Create Strip."""
        if category not in getattr(self, "_quick_cat_enabled_vars", {}):
            return False
        nxt = not bool(self._quick_cat_enabled_vars[category].get())
        self._quick_cat_enabled_vars[category].set(nxt)
        self._sync_quick_all3_btn()
        return nxt

    def quick_toggle_all_three(self) -> bool:
        """Toggle all 3 fauna categories on or off together in Quick-Create."""
        all_on = all(self._quick_cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        nxt = not all_on
        for cat in FAUNA_CATEGORY_KEYS:
            self._quick_cat_enabled_vars[cat].set(nxt)
        self._sync_quick_all3_btn()
        return nxt

    def quick_apply_preset(self, value: int) -> None:
        """Apply a quick preset value (50/100/200/500/1000) to all enabled categories."""
        clamped = max(1, int(value))
        any_enabled = any(self._quick_cat_enabled_vars[c].get() for c in FAUNA_CATEGORY_KEYS)
        if not any_enabled:
            self._quick_cat_enabled_vars["fish"].set(True)
            self._sync_quick_all3_btn()
        for cat in FAUNA_CATEGORY_KEYS:
            if self._quick_cat_enabled_vars[cat].get():
                self._quick_cat_target_vars[cat].set(str(clamped))

    def _set_quick_error(self, message: str) -> None:
        msg = str(message or "").strip()
        self._quick_error_var.set(msg)
        lbl = getattr(self, "_quick_error_lbl", None)
        if lbl is not None:
            try:
                if msg:
                    if not lbl.winfo_manager():
                        lbl.pack(anchor="w", pady=(6, 0))
                else:
                    lbl.pack_forget()
            except Exception:
                pass

    def submit_quick_order(self, *, start_now: bool = False) -> bool:
        """Validate and create order(s) directly from the inline Quick-Create Strip."""
        self._set_quick_error("")
        for ent in (
            *getattr(self, "_quick_cat_entries", {}).values(),
            getattr(self, "orders_quick_batch_entry", None),
            getattr(self, "orders_quick_customer_entry", None),
            getattr(self, "orders_quick_uid_entry", None),
        ):
            if ent is not None and hasattr(ent, "sync_to_var"):
                try:
                    ent.sync_to_var()
                except Exception:
                    pass

        targets: dict[str, int] = {}
        for cat in FAUNA_CATEGORY_KEYS:
            if not self._quick_cat_enabled_vars[cat].get():
                continue
            raw = self._quick_cat_target_vars[cat].get().strip()
            try:
                val = int(raw)
            except (TypeError, ValueError):
                self._set_quick_error(self._t("orders.error_invalid_target"))
                return False
            if val < 1:
                self._set_quick_error(self._t("orders.error_invalid_target"))
                return False
            targets[cat] = val
        if not targets:
            self._set_quick_error(self._t("orders.error_select_category"))
            return False

        try:
            batch_count = int(self._quick_batch_var.get().strip() or "1")
        except (TypeError, ValueError):
            self._set_quick_error(self._t("orders.error_invalid_batch"))
            return False
        if batch_count < 1 or batch_count > 100:
            self._set_quick_error(self._t("orders.error_invalid_batch"))
            return False

        raw_name = self._quick_customer_var.get().strip() or None
        raw_uid = self._quick_uid_var.get().strip() or None
        self._sync_orders_from_disk_if_changed()
        effective_start = bool(start_now)
        try:
            self.order_manager.create_order_batch(
                targets,
                order_count=batch_count,
                customer_name=raw_name,
                customer_uid=raw_uid,
                start_immediately=effective_start,
            )
        except OrderError as exc:
            self._set_quick_error(str(exc))
            return False

        self._quick_batch_var.set("1")
        self._quick_customer_var.set("")
        self._quick_uid_var.set("")
        for attr in ("orders_quick_customer_entry", "orders_quick_uid_entry"):
            ent = getattr(self, attr, None)
            if ent is not None and hasattr(ent, "sync_from_var"):
                try:
                    ent.sync_from_var()
                except Exception:
                    pass
        self._on_orders_mutated("quick_start" if effective_start else "quick_queue")
        return True

    def _apply_orders_subtab_visibility(self) -> None:
        tab = self._orders_active_subtab
        if tab not in ("in_progress", "queue", "history"):
            tab = "in_progress"
            self._orders_active_subtab = tab
        ip_pane = getattr(self, "_orders_in_progress_pane", None)
        q_pane = getattr(self, "_orders_queue_pane", None)
        h_pane = getattr(self, "_orders_history_pane", None)
        if ip_pane is None or q_pane is None or h_pane is None:
            return
        panes = {"in_progress": ip_pane, "queue": q_pane, "history": h_pane}
        for key, pane in panes.items():
            if key != tab:
                pane.pack_forget()
        target_pane = panes[tab]
        if not target_pane.winfo_manager():
            target_pane.pack(fill="both", expand=True)
        for key, attr in (
            ("in_progress", "orders_tab_in_progress_btn"),
            ("queue", "orders_tab_queue_btn"),
            ("history", "orders_tab_history_btn"),
        ):
            btn = getattr(self, attr, None)
            if btn is not None:
                active = key == tab
                btn.configure(
                    variant="primary" if active else "secondary",
                    bold=active,
                )

    def select_orders_subtab(self, subtab: str) -> str:
        """Switch between the 3 segmented Orders tabs (In Progress / Queue / History) without flicker."""
        norm = str(subtab or "").strip().casefold()
        target = norm if norm in ("in_progress", "queue", "history") else "in_progress"
        if target == self._orders_active_subtab:
            return target
        self._orders_active_subtab = target
        with self._atomic_redraw():
            self._apply_orders_subtab_visibility()
            self._refresh_orders_scrollregion(reset_top=False)
        return target

    def _build_orders_daily_strip_widgets(self) -> None:
        """Create persistent Today's category summary widgets once (updated in-place forever)."""
        tk = self._tk
        p = self._palette
        strip = self._orders_daily_strip
        for child in list(strip.winfo_children()):
            child.destroy()
        prefix_lbl = tk.Label(
            strip,
            text=self._t("orders.today_short", completed=0),
            bg=p.card_alt,
            fg=p.fg,
            font=(p.font_family, 8, "bold"),
        )
        prefix_lbl.pack(side="left", padx=(0, 10))
        cat_lbls: dict[str, Any] = {}
        for cat in FAUNA_CATEGORY_KEYS:
            item_box = tk.Frame(strip, bg=p.card_alt, bd=0, highlightthickness=0)
            item_box.pack(side="left", padx=(0, 8))
            photo = self._get_icon_photo(FAUNA_CATEGORY_ICON_KEYS[cat], 15)
            if photo is not None:
                icon_lbl = tk.Label(item_box, image=photo, bg=p.card_alt, bd=0)
                icon_lbl._icon_photo = photo
                icon_lbl.pack(side="left", padx=(0, 3))
            val_lbl = tk.Label(
                item_box,
                text="0",
                bg=p.card_alt,
                fg=p.fg_secondary,
                font=(p.font_family, 8, "bold"),
            )
            val_lbl.pack(side="left")
            cat_lbls[cat] = val_lbl
        self._orders_daily_widgets = {"prefix": prefix_lbl, "cats": cat_lbls}
        self._orders_daily_sig = None

    def _on_orders_overlay_toggle_changed(self) -> None:
        if self._suppress_settings_events:
            return
        self._persist_overlay_and_status_settings()

    def reset_orders_overlay_pos(self) -> None:
        """Reset custom Alt+Drag Orders Overlay coordinates back to the default safe anchor."""
        self._flush_pending_settings_saves()
        self._sync_external_settings_from_disk(apply_ui=True)
        disk_st = self._status_store.load()
        disk_ov = self._overlay_store.load()
        self.status_settings = self._status_store.save(
            reset_orders_overlay_position(disk_st)
        )
        self.overlay_settings = self._overlay_store.save(
            reset_orders_overlay_position(disk_ov)
        )
        self._record_settings_file_stamps()
        self._status_bar_var.set(self._t("orders.overlay_pos_reset"))

    def set_orders_history_filter(self, status_key: str) -> None:
        filt = str(status_key or "all").strip().casefold()
        if filt not in ("completed", "cancelled", "all"):
            filt = "all"
        self._orders_history_filter = filt
        for key, btn in getattr(self, "_orders_filter_btns", {}).items():
            active = key == filt
            btn.configure(variant="primary" if active else "secondary", bold=active)
        self._refresh_orders_history_table()

    def _sync_orders_from_disk_if_changed(self) -> bool:
        try:
            st = self.orders_path.stat()
            stamp: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if stamp == self._orders_file_stamp:
            return False
        self._orders_file_stamp = stamp
        try:
            self.order_manager.reload()
            return True
        except Exception:
            return False

    def _maybe_auto_refresh_orders(self) -> None:
        if self._closed or self._hidden_to_tray:
            return
        changed = self._sync_orders_from_disk_if_changed()
        if changed:
            self.refresh_orders(reload_disk=False)
        elif (
            self._orders_tab_selected()
            and self.order_manager.active_order is not None
            and self.order_manager.active_order.status == OrderStatus.ACTIVE
            and self._orders_elapsed_lbl is not None
        ):
            try:
                if self._orders_elapsed_lbl.winfo_exists():
                    self._orders_elapsed_lbl.configure(
                        text=format_elapsed_hms(self.order_manager.current_elapsed_seconds())
                    )
            except Exception:
                pass

    def open_add_order_dialog(self, *, show: bool = True) -> OrderFormDialog:
        self._close_orders_form_dialog()
        self._sync_orders_from_disk_if_changed()
        dlg = OrderFormDialog(
            self.window,
            manager=self.order_manager,
            palette=self._palette,
            ui_primitives=self._ui,
            get_icon_photo=self._get_icon_photo,
            locale=self.language,
            edit_order=None,
            on_saved=self._on_orders_mutated,
            ico_path=self._branding_ico,
            logo_path=self._branding_logo,
        )
        self._orders_form_dialog = dlg
        if show:
            dlg.show()
        return dlg

    def open_edit_order_dialog(self, order_id: str, *, show: bool = True) -> OrderFormDialog | None:
        self._close_orders_form_dialog()
        self._sync_orders_from_disk_if_changed()
        order = self.order_manager.get_order(order_id)
        if order is None or order.status not in (OrderStatus.QUEUED, OrderStatus.ACTIVE, OrderStatus.PAUSED):
            return None
        dlg = OrderFormDialog(
            self.window,
            manager=self.order_manager,
            palette=self._palette,
            ui_primitives=self._ui,
            get_icon_photo=self._get_icon_photo,
            locale=self.language,
            edit_order=order,
            on_saved=self._on_orders_mutated,
            ico_path=self._branding_ico,
            logo_path=self._branding_logo,
        )
        self._orders_form_dialog = dlg
        if show:
            dlg.show()
        return dlg

    def _close_orders_form_dialog(self) -> None:
        dlg = getattr(self, "_orders_form_dialog", None)
        self._orders_form_dialog = None
        if dlg is not None:
            dlg.close()

    def _on_orders_mutated(self, action: str = "") -> None:
        self._record_orders_file_stamp()
        self.refresh_orders(reload_disk=False)
        if action:
            self._status_bar_var.set(self._t("settings.saved_live"))

    def start_next_order_action(self) -> bool:
        self._sync_orders_from_disk_if_changed()
        try:
            started = self.order_manager.start_next_order()
        except OrderError as exc:
            self._status_bar_var.set(str(exc))
            return False
        if started is None:
            return False
        self._on_orders_mutated("start_next")
        return True

    def start_queued_order_action(self, order_id: str) -> bool:
        self._sync_orders_from_disk_if_changed()
        try:
            self.order_manager.start_order(order_id)
        except (OrderError, KeyError) as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("start")
        return True

    def pause_active_order_action(self) -> bool:
        self._sync_orders_from_disk_if_changed()
        try:
            self.order_manager.pause_active_order()
        except OrderError as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("pause")
        return True

    def resume_active_order_action(self) -> bool:
        self._sync_orders_from_disk_if_changed()
        try:
            self.order_manager.resume_active_order()
        except OrderError as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("resume")
        return True

    def complete_active_order_action(self, *, confirm: bool = False) -> bool:
        self._sync_orders_from_disk_if_changed()
        active = self.order_manager.active_order
        if active is None:
            return False
        if confirm and not self._confirm_orders_action(
            self._t("orders.confirm_complete_title", code=active.order_code),
            self._t("orders.confirm_complete_body", code=active.order_code),
        ):
            return False
        try:
            self.order_manager.complete_active_order(reason="manual_early")
        except OrderError as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("complete")
        return True

    def reset_active_order_action(self) -> bool:
        self._sync_orders_from_disk_if_changed()
        if self.order_manager.active_order is None:
            return False
        if not self._confirm_orders_action(
            self._t("orders.confirm_reset_title"),
            self._t("orders.confirm_reset_body", code=self.order_manager.active_order.order_code),
        ):
            return False
        try:
            self.order_manager.reset_active_order_counts()
        except OrderError as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("reset")
        return True

    def cancel_active_order_action(self) -> bool:
        self._sync_orders_from_disk_if_changed()
        if self.order_manager.active_order is None:
            return False
        if not self._confirm_orders_action(
            self._t("orders.confirm_cancel_title"),
            self._t("orders.confirm_cancel_body", code=self.order_manager.active_order.order_code),
        ):
            return False
        try:
            self.order_manager.cancel_order()
        except OrderError as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("cancel")
        return True

    def pause_order_action(self, order_id: str) -> bool:
        self._sync_orders_from_disk_if_changed()
        try:
            self.order_manager.pause_order(order_id)
        except (OrderError, KeyError) as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("pause")
        return True

    def resume_order_action(self, order_id: str) -> bool:
        self._sync_orders_from_disk_if_changed()
        try:
            self.order_manager.resume_order(order_id)
        except (OrderError, KeyError) as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("resume")
        return True

    def complete_order_action(self, order_id: str, *, confirm: bool = False) -> bool:
        self._sync_orders_from_disk_if_changed()
        target = self.order_manager.get_order(order_id)
        if target is None:
            return False
        if confirm and not self._confirm_orders_action(
            self._t("orders.confirm_complete_title", code=target.order_code),
            self._t("orders.confirm_complete_body", code=target.order_code),
        ):
            return False
        try:
            self.order_manager.complete_order(order_id, reason="manual_early")
        except (OrderError, KeyError) as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("complete")
        return True

    def cancel_order_action(self, order_id: str) -> bool:
        self._sync_orders_from_disk_if_changed()
        target = self.order_manager.get_order(order_id)
        if target is None:
            return False
        if not self._confirm_orders_action(
            self._t("orders.confirm_cancel_title"),
            self._t("orders.confirm_cancel_body", code=target.order_code),
        ):
            return False
        try:
            self.order_manager.cancel_order(order_id)
        except (OrderError, KeyError) as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("cancel")
        return True

    def delete_queued_order_action(self, order_id: str) -> bool:
        self._sync_orders_from_disk_if_changed()
        try:
            self.order_manager.delete_queued_order(order_id)
        except (OrderError, KeyError) as exc:
            self._status_bar_var.set(str(exc))
            return False
        self._on_orders_mutated("delete")
        return True

    def refresh_orders(self, *, reload_disk: bool = True) -> None:
        """Diff-update Active Hero Card, Quick-Create state, Queue rows, Today strip, and History table.

        Unchanged sections perform ZERO widget destructions; live progress
        increments mutate progress bars and counters strictly in-place.
        """
        if not hasattr(self, "_orders_active_host"):
            return
        if reload_disk:
            self._sync_orders_from_disk_if_changed()

        streamer = bool(self._streamer_mode_var.get())
        sigs = build_orders_tab_state_signatures(
            self.order_manager,
            streamer_mode=streamer,
            status_filter=self._orders_history_filter,
            query=self._orders_search_var.get(),
            locale=self.language,
            is_dark=self._palette.is_dark,
        )

        # Update 3 segmented tab badges in-place
        ip_count = len(self.order_manager.in_progress_orders)
        q_count = len(self.order_manager.queued_orders)
        h_count = len(self.order_manager.completed_history) + len(self.order_manager.cancelled_orders)
        if hasattr(self, "orders_tab_in_progress_btn"):
            ip_lbl = self._t("orders.tab_in_progress_fmt", count=ip_count)
            if self.orders_tab_in_progress_btn.cget("text") != ip_lbl:
                self.orders_tab_in_progress_btn.configure(text=ip_lbl)
        if hasattr(self, "orders_tab_queue_btn"):
            q_lbl = self._t("orders.tab_queue_fmt", count=q_count)
            if self.orders_tab_queue_btn.cget("text") != q_lbl:
                self.orders_tab_queue_btn.configure(text=q_lbl)
        if hasattr(self, "orders_tab_history_btn"):
            h_lbl = self._t("orders.tab_history_fmt", count=h_count)
            if self.orders_tab_history_btn.cget("text") != h_lbl:
                self.orders_tab_history_btn.configure(text=h_lbl)
        if hasattr(self, "orders_quick_start_btn"):
            if self.orders_quick_start_btn.cget("state") != "normal":
                self.orders_quick_start_btn.configure(state="normal")

        active_rebuilt = self._render_orders_active_card(
            struct_sig=sigs["active_struct"],
            values_sig=sigs["active_values"],
        )
        ip_rebuilt = self._render_orders_in_progress_rows(in_progress_sig=sigs["in_progress_sig"])
        queue_rebuilt = self._render_orders_queue_rows(queue_sig=sigs["queue_sig"])
        self._render_orders_daily_strip()
        self._refresh_orders_history_table(
            precomputed_rows=sigs["history_rows"],
            history_sig=sigs["history_sig"],
        )
        if active_rebuilt or ip_rebuilt or queue_rebuilt:
            self._refresh_orders_scrollregion(reset_top=False)

    def _draw_orders_progress_bar(
        self,
        canvas: Any,
        ratio: float,
        done: bool,
        *,
        width: int | None = None,
        target: int = 100,
        count: int | None = None,
    ) -> None:
        p = self._palette
        w = max(48, int(width or canvas.winfo_width() or 220))
        h = 16
        canvas.delete("all")
        track_fill = "#4D3F33" if p.is_dark else "#DDD0BA"
        track_rim = "#6E5A49" if p.is_dark else p.card_border
        _draw_canvas_rounded_box(
            canvas, 0, 1, w, h - 1, 7, fill=track_fill, outline=track_rim, width=1,
        )
        clamped_ratio = max(0.0, min(1.0, float(ratio)))
        eff_target = max(1, int(target or 100))
        eff_count = int(count) if count is not None else round(clamped_ratio * eff_target)
        if clamped_ratio > 0:
            fw = max(6, round((w - 2) * clamped_ratio))
            fill_col = order_progress_stage_color(eff_count, eff_target, p.is_dark, completed=done)
            fx2 = min(w - 1, 1 + fw)
            r_fill = min(6, max(2, fw // 2))
            _draw_canvas_rounded_box(canvas, 1, 2, fx2, h - 2, r_fill, fill=fill_col)
            if fx2 - 4 > 8:
                # Subtle cozy top highlight sheen inside the filled bar
                sheen_hex = "#FFFFFF" if not p.is_dark else "#F6EFE2"
                canvas.create_line(
                    5, 4, max(6, fx2 - 4), 4,
                    fill=sheen_hex, width=1, stipple="gray25",
                )
        major_ticks, minor_ticks = order_progress_milestones(eff_target, include_minor=True)
        major_col = "#18130F" if p.is_dark else "#FAF5EC"
        minor_col = "#2A211B" if p.is_dark else "#ECE2D0"
        span = w - 2
        for frac in minor_ticks:
            tx = 1 + round(span * frac)
            if 6 < tx < w - 6:
                canvas.create_line(tx, h - 6, tx, h - 2, fill=minor_col, width=1)
        for frac in major_ticks:
            tx = 1 + round(span * frac)
            if 6 < tx < w - 6:
                canvas.create_line(tx, 1, tx, h - 1, fill=major_col, width=3)

    def _retheme_orders_in_place(
        self,
        _old_p: ManagerPalette,
        new_p: ManagerPalette,
        *,
        already_themed: set[Any] | None = None,
    ) -> None:
        """Update dynamic Orders cards/buttons/progress canvases in-place on theme switch."""
        for ctrl in list(getattr(self, "_orders_dynamic_controls", ())):
            if already_themed is not None and ctrl in already_themed:
                continue
            try:
                if ctrl.winfo_exists():
                    ctrl.apply_theme(new_p)
            except Exception:
                pass
        aw = getattr(self, "_orders_active_widgets", {})
        for entry in aw.get("cat_rows", {}).values():
            try:
                bar = entry["bar"]
                if bar.winfo_exists():
                    bar.configure(bg=new_p.card_bg)
                    self._draw_orders_progress_bar(
                        bar, entry["ratio"], entry["done"],
                        target=entry.get("target", 100), count=entry.get("count"),
                    )
            except Exception:
                pass

    def _render_orders_active_card(
        self,
        *,
        struct_sig: tuple[Any, ...] | None = None,
        values_sig: tuple[Any, ...] | None = None,
    ) -> bool:
        """Render or update Active Order Hero Card in-place; returns True if structure rebuilt."""
        tk = self._tk
        p = self._palette
        host = self._orders_active_host
        streamer = bool(self._streamer_mode_var.get())
        active = self.order_manager.active_order
        queued = self.order_manager.queued_orders
        q_count = len(queued)
        q_badge_txt = (
            self._t("orders.queue_remaining_badge", count=q_count)
            if q_count > 0
            else self._t("orders.queue_empty_badge")
        )

        # Fast path: structure unchanged -> mutate ONLY changed labels & progress bars IN-PLACE!
        if struct_sig is not None and struct_sig == self._orders_active_struct_sig:
            aw = self._orders_active_widgets
            if active is None:
                if values_sig != self._orders_active_values_sig:
                    self._orders_active_values_sig = values_sig
                    sub_lbl = aw.get("idle_sub")
                    if sub_lbl is not None and sub_lbl.winfo_exists():
                        sub = (
                            self._t("orders.active_empty_with_queue", count=q_count)
                            if q_count
                            else self._t("orders.active_empty_hint")
                        )
                        sub_lbl.configure(text=sub)
                    qb_lbl = aw.get("queue_badge")
                    if qb_lbl is not None and qb_lbl.winfo_exists():
                        qb_lbl.configure(text=q_badge_txt)
                return False

            disp = format_order_display(
                active,
                streamer_mode=streamer,
                mask_customer_name_in_streamer_mode=True,
            )
            if self._orders_elapsed_lbl is not None and self._orders_elapsed_lbl.winfo_exists():
                self._orders_elapsed_lbl.configure(text=format_elapsed_hms(disp["elapsed_seconds"]))
            if values_sig == self._orders_active_values_sig:
                return False
            self._orders_active_values_sig = values_sig

            qb_lbl = aw.get("queue_badge")
            if qb_lbl is not None and qb_lbl.winfo_exists():
                qb_lbl.configure(text=q_badge_txt)
            cust_lbl = aw.get("customer_lbl")
            if cust_lbl is not None and cust_lbl.winfo_exists():
                cust_txt = f" · {disp['customer_label']}" if disp["customer_label"] else ""
                cust_lbl.configure(text=cust_txt)
            note_lbl = aw.get("note_lbl")
            if note_lbl is not None and note_lbl.winfo_exists():
                note_lbl.configure(text=disp["note"] or "")

            cat_rows = aw.get("cat_rows", {})
            for item in disp["categories"]:
                entry = cat_rows.get(item["category"])
                if entry is None:
                    continue
                ratio = max(0.0, min(1.0, float(item["progress_ratio"])))
                done = bool(item["completed"])
                entry["ratio"] = ratio
                entry["done"] = done
                entry["target"] = int(item.get("target", 100))
                entry["count"] = int(item.get("count", 0))
                bar = entry["bar"]
                if bar.winfo_exists():
                    self._draw_orders_progress_bar(
                        bar, ratio, done,
                        target=entry["target"], count=entry["count"],
                    )
                cnt_txt = f"{item['count']}/{item['target']}"
                if int(item.get("overflow", 0)) > 0:
                    cnt_txt += f" (+{item['overflow']})"
                if done:
                    cnt_txt += " ✓"
                cnt_lbl = entry["cnt_lbl"]
                if cnt_lbl.winfo_exists():
                    cnt_lbl.configure(text=cnt_txt, fg=p.status_green_fg if done else p.fg)
                pct_lbl = entry["pct_lbl"]
                if pct_lbl.winfo_exists():
                    pct_lbl.configure(
                        text=f"{int(round(ratio * 100))}%",
                        fg=p.status_green_fg if done else p.muted,
                    )
            return False

        # Structural change: rebuild Active Hero Card cleanly inside atomic redraw
        self._orders_active_struct_sig = struct_sig
        self._orders_active_values_sig = values_sig
        self._orders_active_widgets = {}
        self._orders_dynamic_controls = [
            c for c in self._orders_dynamic_controls
            if getattr(c, "_orders_scope", "") != "active"
        ]
        with self._atomic_redraw():
            for child in list(host.winfo_children()):
                child.destroy()
            self._orders_elapsed_lbl = None

            if active is None:
                empty_row = tk.Frame(host, bg=p.card_bg, bd=0, highlightthickness=0)
                empty_row.pack(fill="x")
                left = tk.Frame(empty_row, bg=p.card_bg, bd=0, highlightthickness=0)
                left.pack(side="left", fill="x", expand=True)

                title_row = tk.Frame(left, bg=p.card_bg, bd=0, highlightthickness=0)
                title_row.pack(anchor="w")
                tk.Label(
                    title_row,
                    text=self._t("orders.active_empty_title"),
                    bg=p.card_bg,
                    fg=p.fg,
                    font=(p.font_family, 11, "bold"),
                ).pack(side="left")
                qb_lbl = tk.Label(
                    title_row,
                    text=q_badge_txt,
                    bg=p.badge_bg if q_count else p.card_alt,
                    fg=p.badge_fg if q_count else p.muted,
                    font=(p.font_family, 8, "bold"),
                    padx=7,
                    pady=1,
                )
                qb_lbl.pack(side="left", padx=(8, 0))

                sub = (
                    self._t("orders.active_empty_with_queue", count=q_count)
                    if q_count
                    else self._t("orders.active_empty_hint")
                )
                sub_lbl = tk.Label(
                    left,
                    text=sub,
                    bg=p.card_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                )
                sub_lbl.pack(anchor="w", pady=(3, 0))
                self._orders_active_widgets = {"idle_sub": sub_lbl, "queue_badge": qb_lbl}
                if q_count:
                    start_next_btn = self._ui["CozyCapsuleButton"](
                        empty_row,
                        text=f"▶ {self._t('orders.btn_next_order')}",
                        command=self.start_next_order_action,
                        palette=p,
                        variant="primary",
                        parent_bg=p.card_bg,
                        height=34,
                        min_width=136,
                        padx=14,
                        bold=True,
                    )
                    start_next_btn._orders_scope = "active"
                    start_next_btn.pack(side="right")
                    self._orders_dynamic_controls.append(start_next_btn)
                else:
                    cta_btn = self._ui["CozyCapsuleButton"](
                        empty_row,
                        text=self._t("orders.btn_add_order"),
                        command=self.open_add_order_dialog,
                        palette=p,
                        variant="primary",
                        parent_bg=p.card_bg,
                        height=34,
                        min_width=124,
                        padx=14,
                        bold=True,
                    )
                    cta_btn._orders_scope = "active"
                    cta_btn.pack(side="right")
                    self._orders_dynamic_controls.append(cta_btn)
                return True

            disp = format_order_display(
                active,
                streamer_mode=streamer,
                mask_customer_name_in_streamer_mode=True,
            )
            is_paused = active.status == OrderStatus.PAUSED

            # Header row: #code · Customer (UID) · Batch  |  Remaining Queue + Elapsed + Status Pill
            hdr = tk.Frame(host, bg=p.card_bg, bd=0, highlightthickness=0)
            hdr.pack(fill="x", pady=(0, 8))

            tk.Label(
                hdr,
                text=disp["order_code"],
                bg=p.badge_bg,
                fg=p.accent_gold,
                font=(p.font_family, 11, "bold"),
                padx=8,
                pady=2,
            ).pack(side="left")

            cust_lbl = tk.Label(
                hdr,
                text=f" · {disp['customer_label']}" if disp["customer_label"] else "",
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 10, "bold"),
            )
            cust_lbl.pack(side="left")

            if disp["batch_label"]:
                tk.Label(
                    hdr,
                    text=disp["batch_label"],
                    bg=p.card_alt,
                    fg=p.fg_secondary,
                    font=(p.font_family, 8, "bold"),
                    padx=6,
                    pady=2,
                ).pack(side="left", padx=(8, 0))

            if disp.get("assignee"):
                tk.Label(
                    hdr,
                    text=self._t("orders.assignee_chip_fmt", assignee=disp["assignee"]),
                    bg=p.card_alt,
                    fg=p.fg_secondary,
                    font=(p.font_family, 8, "bold"),
                    padx=7,
                    pady=2,
                ).pack(side="left", padx=(8, 0))

            # Right side: Status badge pill + Elapsed timer + Remaining Queue pill
            st_bg = p.status_amber_bg if is_paused else p.status_green_bg
            st_fg = p.status_amber_fg if is_paused else p.status_green_fg
            tk.Label(
                hdr,
                text=f"● {localize_order_status(active.status, self.language)}",
                bg=st_bg,
                fg=st_fg,
                font=(p.font_family, 8, "bold"),
                padx=9,
                pady=2,
            ).pack(side="right")

            elapsed_lbl = tk.Label(
                hdr,
                text=format_elapsed_hms(disp["elapsed_seconds"]),
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 10, "bold"),
            )
            elapsed_lbl.pack(side="right", padx=(0, 10))
            self._orders_elapsed_lbl = elapsed_lbl

            qb_lbl = tk.Label(
                hdr,
                text=q_badge_txt,
                bg=p.badge_bg if q_count else p.card_alt,
                fg=p.badge_fg if q_count else p.muted,
                font=(p.font_family, 8, "bold"),
                padx=7,
                pady=2,
            )
            qb_lbl.pack(side="right", padx=(0, 10))

            note_lbl = None
            if disp["note"]:
                note_lbl = tk.Label(
                    host,
                    text=disp["note"],
                    bg=p.card_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                    anchor="w",
                )
                note_lbl.pack(fill="x", pady=(0, 6))

            # Large legible per-category progress bars with real 22px PNG icons
            cat_rows_map: dict[str, dict[str, Any]] = {}
            for item in disp["categories"]:
                cat = item["category"]
                row = tk.Frame(host, bg=p.card_bg, bd=0, highlightthickness=0)
                row.pack(fill="x", pady=4)

                photo = self._get_icon_photo(FAUNA_CATEGORY_ICON_KEYS[cat], 22)
                if photo is not None:
                    ic_lbl = tk.Label(row, image=photo, bg=p.card_bg, bd=0)
                    ic_lbl._icon_photo = photo
                    ic_lbl.pack(side="left", padx=(0, 8))

                tk.Label(
                    row,
                    text=localize_order_category(cat, self.language),
                    bg=p.card_bg,
                    fg=p.fg,
                    font=(p.font_family, 10, "bold"),
                    width=13,
                    anchor="w",
                ).pack(side="left")

                bar = tk.Canvas(row, height=16, bg=p.card_bg, bd=0, highlightthickness=0)
                bar.pack(side="left", fill="x", expand=True, padx=(4, 10))
                ratio = max(0.0, min(1.0, float(item["progress_ratio"])))
                done = bool(item["completed"])
                tgt_i = int(item.get("target", 100))
                cnt_i = int(item.get("count", 0))

                entry_ref: dict[str, Any] = {
                    "bar": bar, "ratio": ratio, "done": done, "target": tgt_i, "count": cnt_i,
                }
                bar.bind(
                    "<Configure>",
                    lambda ev, er=entry_ref: self._draw_orders_progress_bar(
                        er["bar"], er["ratio"], er["done"],
                        width=getattr(ev, "width", None),
                        target=er["target"], count=er["count"],
                    ),
                )
                self._draw_orders_progress_bar(bar, ratio, done, target=tgt_i, count=cnt_i)

                pct_lbl = tk.Label(
                    row,
                    text=f"{int(round(ratio * 100))}%",
                    bg=p.card_bg,
                    fg=p.status_green_fg if done else p.muted,
                    font=(p.font_family, 8, "bold"),
                    width=5,
                    anchor="e",
                )
                pct_lbl.pack(side="right")

                cnt_txt = f"{item['count']}/{item['target']}"
                if int(item.get("overflow", 0)) > 0:
                    cnt_txt += f" (+{item['overflow']})"
                if done:
                    cnt_txt += " ✓"
                cnt_lbl = tk.Label(
                    row,
                    text=cnt_txt,
                    bg=p.card_bg,
                    fg=p.status_green_fg if done else p.fg,
                    font=(p.font_family, 10, "bold"),
                    width=13,
                    anchor="e",
                )
                cnt_lbl.pack(side="right", padx=(0, 6))
                entry_ref["cnt_lbl"] = cnt_lbl
                entry_ref["pct_lbl"] = pct_lbl
                cat_rows_map[cat] = entry_ref

            self._orders_active_widgets = {
                "customer_lbl": cust_lbl,
                "queue_badge": qb_lbl,
                "note_lbl": note_lbl,
                "cat_rows": cat_rows_map,
            }

            # Action button row
            tk.Frame(host, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=(10, 8))
            act_row = tk.Frame(host, bg=p.card_bg, bd=0, highlightthickness=0)
            act_row.pack(fill="x")

            if is_paused:
                pr_btn = self._ui["CozyCapsuleButton"](
                    act_row,
                    text=f"▶ {self._t('orders.btn_resume')}",
                    command=self.resume_active_order_action,
                    palette=p,
                    variant="primary",
                    parent_bg=p.card_bg,
                    height=30,
                    min_width=94,
                    padx=12,
                    bold=True,
                )
            else:
                pr_btn = self._ui["CozyCapsuleButton"](
                    act_row,
                    text=self._t("orders.btn_pause"),
                    command=self.pause_active_order_action,
                    palette=p,
                    variant="amber",
                    parent_bg=p.card_bg,
                    height=30,
                    min_width=90,
                    padx=12,
                )
            pr_btn.pack(side="left", padx=(0, 6))

            edit_btn = self._ui["CozyCapsuleButton"](
                act_row,
                text=self._t("orders.btn_edit"),
                command=lambda oid=active.order_id: self.open_edit_order_dialog(oid),
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=30,
                min_width=68,
                padx=10,
            )
            edit_btn.pack(side="left", padx=(0, 6))

            reset_btn = self._ui["CozyCapsuleButton"](
                act_row,
                text=self._t("orders.btn_reset"),
                command=self.reset_active_order_action,
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=30,
                min_width=74,
                padx=10,
            )
            reset_btn.pack(side="left", padx=(0, 6))

            comp_btn = self._ui["CozyCapsuleButton"](
                act_row,
                text=self._t("orders.btn_complete_short"),
                command=lambda: self.complete_active_order_action(confirm=True),
                palette=p,
                variant="success",
                parent_bg=p.card_bg,
                height=30,
                min_width=102,
                padx=12,
            )
            comp_btn.pack(side="left", padx=(0, 6))

            cancel_btn = self._ui["CozyCapsuleButton"](
                act_row,
                text=self._t("orders.btn_cancel"),
                command=self.cancel_active_order_action,
                palette=p,
                variant="danger",
                parent_bg=p.card_bg,
                height=30,
                min_width=72,
                padx=10,
            )
            cancel_btn.pack(side="right")

            for b in (pr_btn, edit_btn, reset_btn, comp_btn, cancel_btn):
                b._orders_scope = "active"
                self._orders_dynamic_controls.append(b)
        return True

    def _render_orders_in_progress_rows(self, *, in_progress_sig: tuple[Any, ...] | None = None) -> bool:
        """Render OTHER paused orders below the Active Hero Card (ZERO duplicate of Hero card!)."""
        if in_progress_sig is not None and in_progress_sig == self._orders_in_progress_sig:
            return False
        tk = self._tk
        p = self._palette
        host = getattr(self, "_orders_in_progress_rows_host", None)
        other_card = getattr(self, "_orders_in_progress_other_card", None)
        if host is None:
            return False
        active_order = self.order_manager.active_order
        active_oid = active_order.order_id if active_order is not None else None
        # Strictly exclude the order already displayed in the Hero Card above!
        orders_list = [o for o in self.order_manager.in_progress_orders if o.order_id != active_oid]
        streamer = bool(self._streamer_mode_var.get())
        struct_sig = (
            self.language,
            tuple((o.order_id, o.status.value) for o in orders_list),
        )
        # Fast path: same order IDs & statuses -> mutate labels strictly IN-PLACE (0 widget destructions!)
        if (
            orders_list
            and struct_sig == getattr(self, "_orders_in_progress_struct_sig", None)
            and getattr(self, "_orders_in_progress_widgets", None)
        ):
            self._orders_in_progress_sig = in_progress_sig
            ip_map = self._orders_in_progress_widgets
            for order in orders_list:
                refs = ip_map.get(order.order_id)
                if not refs:
                    continue
                disp = format_order_display(
                    order,
                    streamer_mode=streamer,
                    mask_customer_name_in_streamer_mode=True,
                )
                items_txt = format_order_items_detail(disp["categories"], locale=self.language)
                stage_fg = order_progress_stage_color(
                    disp["total_count"], max(1, disp["total_target"]), p.is_dark,
                    completed=bool(disp["total_count"] >= disp["total_target"] and disp["total_target"] > 0),
                )
                for key, val, fg in (
                    ("customer", disp["customer_name"] or "—", None),
                    ("uid", disp["customer_uid"] or "—", None),
                    ("items", items_txt, stage_fg if disp["total_count"] > 0 else p.fg_secondary),
                    ("elapsed", format_elapsed_hms(disp.get("elapsed_seconds", 0.0)), None),
                ):
                    lbl = refs.get(key)
                    if lbl is not None and lbl.winfo_exists():
                        if fg is not None:
                            lbl.configure(text=val, fg=fg)
                        else:
                            lbl.configure(text=val)
            return False

        self._orders_in_progress_sig = in_progress_sig
        self._orders_in_progress_struct_sig = struct_sig
        self._orders_in_progress_widgets = {}
        self._orders_dynamic_controls = [
            c for c in self._orders_dynamic_controls
            if getattr(c, "_orders_scope", "") != "in_progress"
        ]
        with self._atomic_redraw():
            for child in list(host.winfo_children()):
                child.destroy()

            if not orders_list:
                if other_card is not None:
                    other_card.pack_forget()
                return True

            if other_card is not None and not other_card.winfo_manager():
                other_card.pack(side="top", fill="x", pady=(0, 6))

            hdr = tk.Frame(host, bg=p.card_alt, bd=0, highlightthickness=0, padx=8, pady=5)
            hdr.pack(fill="x", pady=(0, 4))
            # Pack fixed right-hand columns FIRST so headers & row actions never clip on 3-category orders
            for text, width, anchor in (
                (self._t("orders.col_actions"), 31, "e"),
                (self._t("orders.col_status"), 10, "center"),
                (self._t("orders.col_elapsed"), 12, "center"),
            ):
                tk.Label(
                    hdr, text=text, bg=p.card_alt, fg=p.muted,
                    font=(p.font_family, 8, "bold"), anchor=anchor, width=width,
                ).pack(side="right", padx=2)
            for text, width, anchor, expand in (
                (self._t("orders.col_code"), 6, "w", False),
                (self._t("orders.col_customer"), 10, "w", False),
                (self._t("orders.col_uid"), 9, "w", False),
                (self._t("orders.col_items"), 0, "w", True),
            ):
                lbl = tk.Label(
                    hdr,
                    text=text,
                    bg=p.card_alt,
                    fg=p.muted,
                    font=(p.font_family, 8, "bold"),
                    anchor=anchor,
                    **({"width": width} if width else {}),
                )
                lbl.pack(side="left", fill="x" if expand else "none", expand=expand, padx=2)

            for idx, order in enumerate(orders_list):
                disp = format_order_display(
                    order,
                    streamer_mode=streamer,
                    mask_customer_name_in_streamer_mode=True,
                )
                is_running = order.status == OrderStatus.ACTIVE
                row_bg = p.card_bg if idx % 2 == 0 else p.card_alt
                row = tk.Frame(host, bg=row_bg, bd=0, highlightthickness=0, padx=8, pady=6)
                row.pack(fill="x", pady=1)

                # Pack right-side action buttons, status badge, and elapsed time FIRST so they NEVER clip
                btns = tk.Frame(row, bg=row_bg, bd=0, highlightthickness=0)
                btns.pack(side="right", padx=(4, 0))

                if is_running:
                    toggle_b = self._ui["CozyCapsuleButton"](
                        btns,
                        text=f"⏸ {self._t('orders.btn_pause')}",
                        command=lambda oid=order.order_id: self.pause_order_action(oid),
                        palette=p,
                        variant="amber",
                        parent_bg=row_bg,
                        height=26,
                        min_width=76,
                        padx=8,
                        font_size=8,
                    )
                else:
                    toggle_b = self._ui["CozyCapsuleButton"](
                        btns,
                        text=f"▶ {self._t('orders.btn_resume')}",
                        command=lambda oid=order.order_id: self.resume_order_action(oid),
                        palette=p,
                        variant="primary",
                        parent_bg=row_bg,
                        height=26,
                        min_width=76,
                        padx=8,
                        font_size=8,
                        bold=True,
                    )
                toggle_b.pack(side="left", padx=(0, 4))

                edit_b = self._ui["CozyCapsuleButton"](
                    btns,
                    text=self._t("orders.btn_edit"),
                    command=lambda oid=order.order_id: self.open_edit_order_dialog(oid),
                    palette=p,
                    variant="secondary",
                    parent_bg=row_bg,
                    height=26,
                    min_width=44,
                    padx=7,
                    font_size=8,
                )
                edit_b.pack(side="left", padx=(0, 4))

                done_b = self._ui["CozyCapsuleButton"](
                    btns,
                    text=self._t("orders.btn_complete_short"),
                    command=lambda oid=order.order_id: self.complete_order_action(oid, confirm=True),
                    palette=p,
                    variant="success",
                    parent_bg=row_bg,
                    height=26,
                    min_width=86,
                    padx=8,
                    font_size=8,
                )
                done_b.pack(side="left", padx=(0, 4))

                cancel_b = self._ui["CozyCapsuleButton"](
                    btns,
                    text=self._t("orders.btn_cancel"),
                    command=lambda oid=order.order_id: self.cancel_order_action(oid),
                    palette=p,
                    variant="danger",
                    parent_bg=row_bg,
                    height=26,
                    min_width=44,
                    padx=7,
                    font_size=8,
                )
                cancel_b.pack(side="left")

                st_bg = p.status_green_bg if is_running else p.status_amber_bg
                st_fg = p.status_green_fg if is_running else p.status_amber_fg
                tk.Label(
                    row,
                    text=localize_order_status(order.status, self.language),
                    bg=st_bg,
                    fg=st_fg,
                    font=(p.font_family, 8, "bold"),
                    width=10,
                    anchor="center",
                    pady=1,
                ).pack(side="right", padx=3)

                elapsed_lbl = tk.Label(
                    row,
                    text=format_elapsed_hms(disp.get("elapsed_seconds", 0.0)),
                    bg=row_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                    width=9,
                    anchor="center",
                )
                elapsed_lbl.pack(side="right", padx=3)

                tk.Label(
                    row,
                    text=disp["order_code"],
                    bg=row_bg,
                    fg=p.accent_gold,
                    font=(p.font_family, 9, "bold"),
                    width=6,
                    anchor="w",
                ).pack(side="left", padx=2)

                cust_txt = disp["customer_name"] or "—"
                if disp.get("assignee"):
                    cust_txt = f"{cust_txt} · {self._t('orders.assignee_chip_fmt', assignee=disp['assignee'])}"
                cust_lbl = tk.Label(
                    row,
                    text=cust_txt,
                    bg=row_bg,
                    fg=p.fg,
                    font=(p.font_family, 9),
                    width=14,
                    anchor="w",
                )
                cust_lbl.pack(side="left", padx=2)

                uid_lbl = tk.Label(
                    row,
                    text=disp["customer_uid"] or "—",
                    bg=row_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                    width=9,
                    anchor="w",
                )
                uid_lbl.pack(side="left", padx=2)

                items_txt = format_order_items_detail(disp["categories"], locale=self.language)
                stage_fg = order_progress_stage_color(
                    disp["total_count"], max(1, disp["total_target"]), p.is_dark,
                    completed=bool(disp["total_count"] >= disp["total_target"] and disp["total_target"] > 0),
                )
                items_lbl = tk.Label(
                    row,
                    text=items_txt,
                    bg=row_bg,
                    fg=stage_fg if disp["total_count"] > 0 else p.fg_secondary,
                    font=(p.font_family, 8, "bold" if is_running else "normal"),
                    anchor="w",
                    justify="left",
                    wraplength=260,
                )
                items_lbl.pack(side="left", fill="x", expand=True, padx=2)

                self._orders_in_progress_widgets[order.order_id] = {
                    "customer": cust_lbl,
                    "uid": uid_lbl,
                    "items": items_lbl,
                    "elapsed": elapsed_lbl,
                }

                for b in (toggle_b, edit_b, done_b, cancel_b):
                    b._orders_scope = "in_progress"
                    self._orders_dynamic_controls.append(b)
        return True

    def _render_orders_queue_rows(self, *, queue_sig: tuple[Any, ...] | None = None) -> bool:
        """Render Queue rows only when queue state signature changes (0 destructions when unchanged)."""
        if queue_sig is not None and queue_sig == self._orders_queue_sig:
            return False
        self._orders_queue_sig = queue_sig
        tk = self._tk
        p = self._palette
        host = self._orders_queue_rows_host
        self._orders_dynamic_controls = [
            c for c in self._orders_dynamic_controls
            if getattr(c, "_orders_scope", "") != "queue"
        ]
        with self._atomic_redraw():
            for child in list(host.winfo_children()):
                child.destroy()

            queued = self.order_manager.queued_orders
            if not queued:
                tk.Label(
                    host,
                    text=self._t("orders.queue_empty"),
                    bg=p.card_bg,
                    fg=p.muted,
                    font=(p.font_family, 9),
                    anchor="w",
                    pady=8,
                ).pack(fill="x")
                return True

            streamer = bool(self._streamer_mode_var.get())
            has_active = self.order_manager.active_order is not None

            hdr = tk.Frame(host, bg=p.card_alt, bd=0, highlightthickness=0, padx=8, pady=5)
            hdr.pack(fill="x", pady=(0, 4))
            for text, width, anchor, expand in (
                (self._t("orders.col_code"), 7, "w", False),
                (self._t("orders.col_customer"), 16, "w", False),
                (self._t("orders.col_items"), 0, "w", True),
                (self._t("orders.col_actions"), 36, "e", False),
            ):
                lbl = tk.Label(
                    hdr,
                    text=text,
                    bg=p.card_alt,
                    fg=p.muted,
                    font=(p.font_family, 8, "bold"),
                    anchor=anchor,
                    **({"width": width} if width else {}),
                )
                lbl.pack(side="left", fill="x" if expand else "none", expand=expand, padx=2)

            for idx, order in enumerate(queued):
                disp = format_order_display(
                    order,
                    streamer_mode=streamer,
                    mask_customer_name_in_streamer_mode=True,
                )
                row_bg = p.card_bg if idx % 2 == 0 else p.card_alt
                row = tk.Frame(host, bg=row_bg, bd=0, highlightthickness=0, padx=8, pady=6)
                row.pack(fill="x", pady=1)

                tk.Label(
                    row,
                    text=disp["order_code"],
                    bg=row_bg,
                    fg=p.accent_gold,
                    font=(p.font_family, 9, "bold"),
                    width=7,
                    anchor="w",
                ).pack(side="left", padx=2)

                q_cust = disp["customer_name"] or "—"
                if disp.get("assignee"):
                    q_cust = f"{q_cust} · {self._t('orders.assignee_chip_fmt', assignee=disp['assignee'])}"
                tk.Label(
                    row,
                    text=q_cust,
                    bg=row_bg,
                    fg=p.fg,
                    font=(p.font_family, 9),
                    width=16,
                    anchor="w",
                ).pack(side="left", padx=2)

                items_txt = format_order_items_detail(disp["categories"], locale=self.language)
                tk.Label(
                    row,
                    text=items_txt,
                    bg=row_bg,
                    fg=p.fg_secondary,
                    font=(p.font_family, 9),
                    anchor="w",
                ).pack(side="left", fill="x", expand=True, padx=2)

                btns = tk.Frame(row, bg=row_bg, bd=0, highlightthickness=0)
                btns.pack(side="right")

                start_b = self._ui["CozyCapsuleButton"](
                    btns,
                    text=f"▶ {self._t('orders.btn_start')}",
                    command=lambda oid=order.order_id: self.start_queued_order_action(oid),
                    palette=p,
                    variant="amber",
                    parent_bg=row_bg,
                    height=26,
                    min_width=68,
                    padx=8,
                    font_size=8,
                    bold=not has_active,
                )
                start_b.pack(side="left", padx=(0, 4))

                done_q_b = self._ui["CozyCapsuleButton"](
                    btns,
                    text=self._t("orders.btn_complete_short"),
                    command=lambda oid=order.order_id: self.complete_order_action(oid, confirm=True),
                    palette=p,
                    variant="success",
                    parent_bg=row_bg,
                    height=26,
                    min_width=86,
                    padx=8,
                    font_size=8,
                )
                done_q_b.pack(side="left", padx=(0, 4))

                edit_b = self._ui["CozyCapsuleButton"](
                    btns,
                    text=self._t("orders.btn_edit"),
                    command=lambda oid=order.order_id: self.open_edit_order_dialog(oid),
                    palette=p,
                    variant="secondary",
                    parent_bg=row_bg,
                    height=26,
                    min_width=48,
                    padx=8,
                    font_size=8,
                )
                edit_b.pack(side="left", padx=(0, 4))

                del_b = self._ui["CozyCapsuleButton"](
                    btns,
                    text=self._t("orders.btn_delete"),
                    command=lambda oid=order.order_id: self.delete_queued_order_action(oid),
                    palette=p,
                    variant="danger",
                    parent_bg=row_bg,
                    height=26,
                    min_width=52,
                    padx=8,
                    font_size=8,
                )
                del_b.pack(side="left")

                for b in (start_b, done_q_b, edit_b, del_b):
                    b._orders_scope = "queue"
                    self._orders_dynamic_controls.append(b)
        return True

    def _render_orders_daily_strip(self) -> None:
        """Update persistent Today's summary labels strictly in-place (0 widget destructions)."""
        widgets = getattr(self, "_orders_daily_widgets", None)
        if not widgets:
            return
        local_tz = datetime.now().astimezone().tzinfo
        summary = self.order_manager.daily_summary(tz=local_tz)
        sig = (
            summary["date_key"],
            summary["completed_orders"],
            tuple((c, summary["categories"][c]["count"], summary["categories"][c]["target"]) for c in FAUNA_CATEGORY_KEYS),
            self.language,
        )
        if sig == self._orders_daily_sig:
            return
        self._orders_daily_sig = sig
        prefix_lbl = widgets.get("prefix")
        if prefix_lbl is not None and prefix_lbl.winfo_exists():
            prefix_lbl.configure(text=self._t("orders.today_short", completed=summary["completed_orders"]))
        cat_lbls = widgets.get("cats", {})
        for cat in FAUNA_CATEGORY_KEYS:
            lbl = cat_lbls.get(cat)
            if lbl is not None and lbl.winfo_exists():
                bucket = summary["categories"][cat]
                lbl.configure(text=f"{bucket['count']}/{bucket['target']}")

    def _refresh_orders_history_table(
        self,
        *,
        precomputed_rows: list[dict[str, Any]] | None = None,
        history_sig: tuple[Any, ...] | None = None,
    ) -> list[dict[str, Any]]:
        if not hasattr(self, "orders_history_tree"):
            return []
        rows = (
            precomputed_rows
            if precomputed_rows is not None
            else build_orders_history_rows(
                self.order_manager,
                status_filter=self._orders_history_filter,
                query=self._orders_search_var.get(),
                streamer_mode=bool(self._streamer_mode_var.get()),
                locale=self.language,
            )
        )
        if history_sig is None:
            history_sig = (
                str(self._orders_history_filter),
                str(self._orders_search_var.get() or ""),
                bool(self._streamer_mode_var.get()),
                self.language,
                tuple(
                    (
                        r["order_id"],
                        r["status_key"],
                        r["customer"],
                        r["uid"],
                        r["items_detail"],
                        r["actual_target"],
                        r["elapsed"],
                        r["completed_at"],
                    )
                    for r in rows
                ),
            )
        if history_sig == self._orders_history_sig:
            return rows
        self._orders_history_sig = history_sig
        for iid in self.orders_history_tree.get_children():
            self.orders_history_tree.delete(iid)
        for idx, row in enumerate(rows):
            zebra = "even" if idx % 2 == 0 else "odd"
            st_key = str(row.get("status_key") or "").casefold()
            row_tags = (
                ("order_completed", zebra)
                if st_key == "completed"
                else (("order_cancelled", zebra) if st_key == "cancelled" else (zebra,))
            )
            self.orders_history_tree.insert(
                "",
                "end",
                values=(
                    row["order_code"],
                    row["completed_at"],
                    row["customer"],
                    row["uid"],
                    row["items_detail"],
                    row["actual_target"],
                    row["elapsed"],
                    row["status_label"],
                ),
                tags=row_tags,
            )
        return rows

    def _update_items_tree_headings(self) -> None:
        if not hasattr(self, "items_tree"):
            return
        labels = {
            "name": self._t("history.col_item_name"),
            "category": self._t("history.col_item_category"),
            "tier": self._t("history.col_item_tier"),
            "qty": self._t("history.col_item_qty"),
        }
        arrow = " ▾" if self._hist_sort_desc else " ▴"
        for col_id, base in labels.items():
            suffix = arrow if col_id == self._hist_sort_col else ""
            self.items_tree.heading(col_id, text=base + suffix)

    def toggle_history_sort(self, column: str) -> None:
        """Toggle ascending/descending sort on one of the session detail item columns."""
        if column not in ("name", "category", "tier", "qty"):
            return
        if self._hist_sort_col == column:
            self._hist_sort_desc = not self._hist_sort_desc
        else:
            self._hist_sort_col = column
            self._hist_sort_desc = column in ("qty", "tier")
        self._update_items_tree_headings()
        self._apply_history_item_filters()

    def _on_kpi_host_configure(self, event=None) -> None:
        if self._closed or not hasattr(self, "_kpi_strip_host"):
            return
        w = int(getattr(event, "width", 0) or self._kpi_strip_host.winfo_width())
        if w <= 1:
            return
        avail = max(220, w - 6)
        if abs(avail - self._kpi_last_avail_w) < 4:
            return
        if self._kpi_reflow_job is not None:
            try:
                self.root.after_cancel(self._kpi_reflow_job)
            except Exception:
                pass
        try:
            self._kpi_reflow_job = self.root.after(25, self._reflow_kpi_pills_now)
        except Exception:
            self._reflow_kpi_pills_now()

    def _reflow_kpi_pills_now(self) -> None:
        self._kpi_reflow_job = None
        if not self._closed and hasattr(self, "_kpi_strip_host"):
            self._build_kpi_pills(self._selected_session)

    def _build_kpi_pills(self, row: SessionSummaryRow | None) -> None:
        tk = self._tk
        p = self._palette
        host = self._kpi_strip_host

        if row is None:
            empty_txt = self._t("history.empty_sessions")
            existing_empty = getattr(self, "_kpi_empty_lbl", None)
            if (
                existing_empty is not None
                and existing_empty.winfo_exists()
                and len(host.winfo_children()) == 1
                and host.winfo_children()[0] == existing_empty
            ):
                existing_empty.configure(text=empty_txt, bg=p.card_bg, fg=p.muted)
                self._kpi_render_sig = ("empty", self.language, p.is_dark)
                return
            for child in list(host.winfo_children()):
                child.destroy()
            self._kpi_pill_photos.clear()
            self._kpi_empty_lbl = tk.Label(
                host,
                text=empty_txt,
                bg=p.card_bg,
                fg=p.muted,
                font=(p.font_family, 9),
            )
            self._kpi_empty_lbl.pack(anchor="w")
            self._kpi_render_sig = ("empty", self.language, p.is_dark)
            return

        host_w = int(host.winfo_width())
        if host_w <= 1:
            win_w = int(self.window.winfo_width())
            if win_w <= 1:
                win_w = getattr(self, "_init_w", 920)
            host_w = max(260, win_w - 72)
        avail_w = max(220, host_w - 6)
        kpi_sig = (
            row.session_id,
            row.stamina_spent,
            row.coins_total,
            tuple(sorted(row.fauna_counts.items())),
            row.fauna_gold,
            row.fauna_purple,
            sum(int(row.gather_counts.get(gcat, 0)) for gcat in GATHER_CATEGORIES),
            len(row.farm_timer_runs or ()),
            avail_w,
            self.language,
            p.is_dark,
        )
        if kpi_sig == getattr(self, "_kpi_render_sig", None) and host.winfo_children():
            return
        self._kpi_render_sig = kpi_sig
        self._kpi_empty_lbl = None
        for child in list(host.winfo_children()):
            child.destroy()
        self._kpi_pill_photos.clear()

        # Build compact non-zero KPI pill specs: (kind, icon_key, text, accent_dot_hex)
        specs: list[tuple[str, str | None, str, str | None]] = []
        if row.stamina_spent is not None and row.stamina_spent > 0:
            specs.append(("metric", "stamina", f"{self._t('history.col_stamina')} {row.stamina_spent}", None))
        if row.coins_total > 0:
            specs.append(("metric", "coins", f"{row.coins_total:,} {self._t('status_bar.coins')}", None))
        # Persisted fauna stopwatch speed runs (Fish / Shore / Insects — seconds or min/sec per catch)
        if row.farm_timer_runs:
            from .overlay import format_pace_per_catch, format_timer_elapsed
            agg: dict[str, list[float]] = {}
            for trun in row.farm_timer_runs:
                cat = str(trun.get("category") or "").strip().casefold()
                if cat not in {"fish", "shore_creatures", "insects"}:
                    continue
                bucket = agg.setdefault(cat, [0.0, 0.0])
                bucket[0] += max(0.0, float(trun.get("duration_seconds") or 0.0))
                bucket[1] += max(0.0, float(trun.get("caught_count") or 0.0))
            cat_meta = (
                ("fish", "fish", self._t("fauna.fish")),
                ("shore_creatures", "shellfish", self._t("fauna.shellfish_short")),
                ("insects", "insect", self._t("fauna.insect")),
            )
            for cat_key, icon_key, cat_label in cat_meta:
                if cat_key not in agg:
                    continue
                tot_dur, tot_cnt_f = agg[cat_key]
                tot_cnt = int(round(tot_cnt_f))
                cnt_txt = self._t("farm_rate.count_unit", count=tot_cnt)
                dur_txt = format_timer_elapsed(tot_dur)
                pace_txt = (
                    format_pace_per_catch(tot_dur / float(tot_cnt), locale=self.language)
                    if (tot_cnt > 0 and tot_dur > 0.0)
                    else None
                ) or "—"
                specs.append(("metric", icon_key, f"{cat_label}: {cnt_txt} · {dur_txt} · {pace_txt}", None))
        for fkey in ("fish", "shellfish", "insect"):
            cnt = int(row.fauna_counts.get(fkey, 0))
            if cnt > 0:
                specs.append(("fauna", fkey, f"{self._t(f'fauna.{fkey}')} {cnt}", None))
        if row.fauna_gold > 0:
            specs.append(("tier", None, f"◆ {self._t('tiers.gold')} {row.fauna_gold}", p.tier_gold_fg))
        if row.fauna_purple > 0:
            specs.append(("tier", None, f"◆ {self._t('tiers.purple')} {row.fauna_purple}", p.tier_purple_fg))
        # Keep the overview calm: the complete per-category breakdown already
        # lives in the table below, so do not repeat eight gather pills here.
        gather_total = sum(int(row.gather_counts.get(gcat, 0)) for gcat in GATHER_CATEGORIES)
        if gather_total > 0:
            specs.append(("metric", None, f"{self._t('history.col_gather')} {gather_total}", None))

        if not specs:
            tk.Label(
                host,
                text=self._t("history.kpi_empty"),
                bg=p.card_bg,
                fg=p.muted,
                font=(p.font_family, 9),
            ).pack(anchor="w")
            return

        # Measure real visible host width (NEVER clamp upward past actual width!)
        host_w = int(host.winfo_width())
        if host_w <= 1:
            win_w = int(self.window.winfo_width())
            if win_w <= 1:
                win_w = getattr(self, "_init_w", 920)
            host_w = max(260, win_w - 72)
        avail_w = max(220, host_w - 6)
        self._kpi_last_avail_w = avail_w

        # Wrap cleanly into horizontal rows strictly inside avail_w
        row_frame = tk.Frame(host, bg=p.card_bg, bd=0, highlightthickness=0)
        row_frame.pack(fill="x", pady=(0, 3))
        used_w = 0
        pill_gap = 6

        for kind, icon_key, label_txt, special_fg in specs:
            icon_photo = self._get_icon_photo(icon_key, 16) if icon_key else None
            tw = _measure_text_px(host, label_txt, p.font_family, 8, bold=True)
            pill_w = min(avail_w, max(60, tw + (36 if icon_photo is not None else 22)))
            pill_h = 26
            if used_w > 0 and used_w + pill_w > avail_w:
                row_frame = tk.Frame(host, bg=p.card_bg, bd=0, highlightthickness=0)
                row_frame.pack(fill="x", pady=(0, 3))
                used_w = 0

            c = tk.Canvas(row_frame, width=pill_w, height=pill_h, bg=p.card_bg, bd=0, highlightthickness=0)
            c.pack(side="left", padx=(0, pill_gap))
            fill = p.badge_bg if kind == "metric" else p.card_alt
            border = p.badge_border if kind == "metric" else p.card_border
            bg_photo = _render_rounded_photo(
                c, pill_w, pill_h, pill_h // 2, fill=fill, outline=border, bg_fill=p.card_bg, outline_width=1,
            )
            if bg_photo is not None:
                self._kpi_pill_photos.append(bg_photo)
                c.create_image(0, 0, anchor="nw", image=bg_photo)
            else:
                _draw_canvas_rounded_box(c, 1, 1, pill_w - 1, pill_h - 1, pill_h / 2, fill=fill, outline=border)

            cy = pill_h / 2.0
            tx = 10
            if icon_photo is not None:
                c.create_image(14, cy, image=icon_photo, anchor="center")
                tx = 25
            fg = special_fg if special_fg else (p.badge_fg if kind == "metric" else p.fg)
            shown_txt = _elide_text_px(c, label_txt, p.font_family, 8, max(20, pill_w - tx - 8), bold=True)
            c.create_text(tx, cy, text=shown_txt, anchor="w", fill=fg, font=(p.font_family, 8, "bold"))
            used_w += pill_w + pill_gap

    # ------------------------------------------------------------------
    # Tab 3 — Settings (HoYoPlay Left Sub-Nav + Zero Clipping / Dead Lines)
    # ------------------------------------------------------------------

    def _build_settings_tab(self) -> None:
        tk = self._tk
        p = self._palette
        root = self.tab_settings

        # HoYoPlay-style Settings shell: a stable title/search header shared by
        # every section, while the existing native panels keep their logic.
        heading = tk.Frame(root, bg=p.window_bg, bd=0, highlightthickness=0)
        heading.pack(fill="x", pady=(0, 12))

        heading_left = tk.Frame(heading, bg=p.window_bg, width=238, bd=0, highlightthickness=0)
        heading_left.pack(side="left", fill="y", padx=(0, 14))
        heading_left.pack_propagate(False)
        tk.Label(
            heading_left,
            text=self._t("settings.settings_title"),
            bg=p.window_bg,
            fg=p.fg,
            anchor="w",
            font=(p.font_family, 17, "bold"),
        ).pack(anchor="w")

        heading_right = tk.Frame(heading, bg=p.window_bg, bd=0, highlightthickness=0)
        heading_right.pack(side="left", fill="x", expand=True)
        title_col = tk.Frame(heading_right, bg=p.window_bg, bd=0, highlightthickness=0)
        title_col.pack(side="left", fill="x", expand=True)
        self._settings_page_title_lbl = tk.Label(
            title_col,
            text=self._t("settings.nav_appearance_hud"),
            bg=p.window_bg,
            fg=p.fg,
            anchor="w",
            font=(p.font_family, 15, "bold"),
        )
        self._settings_page_title_lbl.pack(anchor="w")
        self._settings_page_subtitle_lbl = tk.Label(
            title_col,
            text=self._t("settings.settings_subtitle"),
            bg=p.window_bg,
            fg=p.muted,
            anchor="w",
            font=(p.font_family, 8),
        )
        self._settings_page_subtitle_lbl.pack(anchor="w", pady=(2, 0))

        self._settings_search_var = tk.StringVar(value="")
        search_col = tk.Frame(heading_right, bg=p.window_bg, bd=0, highlightthickness=0)
        search_col.pack(side="right", padx=(12, 0), anchor="center")
        self.settings_search_entry = self._ui["CozyEntry"](
            search_col,
            textvariable=self._settings_search_var,
            palette=p,
            parent_bg=p.window_bg,
            placeholder=self._t("settings.settings_search_placeholder"),
            width=24,
            height=32,
        )
        self.settings_search_entry.configure(width=216)
        self.settings_search_entry.pack(anchor="e")
        self.settings_search_entry.entry.bind("<KeyRelease>", self._on_settings_search_changed, add="+")
        self.settings_search_entry.entry.bind("<Escape>", self._on_settings_search_clear, add="+")
        self.settings_search_entry.entry.bind("<Return>", self._on_settings_search_submit, add="+")
        self._themed_controls.append(self.settings_search_entry)
        self._settings_search_status_lbl = tk.Label(
            search_col,
            textvariable=self._settings_search_status_var,
            bg=p.window_bg,
            fg=p.muted,
            anchor="e",
            font=(p.font_family, 7),
        )
        self._settings_search_status_lbl.pack(anchor="e", pady=(2, 0))
        if not getattr(self, "_settings_ctrl_f_bound", False):
            try:
                self.window.bind("<Control-f>", self._on_settings_ctrl_f, add="+")
                self.window.bind("<Control-F>", self._on_settings_ctrl_f, add="+")
                self._settings_ctrl_f_bound = True
            except Exception:
                pass

        split = tk.Frame(root, bg=p.window_bg, bd=0, highlightthickness=0)
        split.pack(fill="both", expand=True)

        # Left HoYoPlay Sub-Nav Card (238px fixed, grouped clearly by Settings IA)
        nav_card = self._ui["RoundedCard"](split, palette=p, parent_bg=p.window_bg, padx=8, pady=10)
        nav_card.pack(side="left", fill="y", padx=(0, 14))
        nav_card.configure(width=238)
        nav_card.pack_propagate(False)
        self._themed_cards.append(nav_card)
        self._settings_nav_card = nav_card
        self._settings_nav_body = nav_card.body
        nav_card.bind("<Leave>", lambda _e: self._maybe_clear_settings_nav_hover_on_leave())
        if not getattr(self, "_settings_nav_deactivate_bound", False):
            try:
                self.window.bind("<Deactivate>", lambda _e: self._clear_settings_nav_hover(), add="+")
                self._settings_nav_deactivate_bound = True
            except Exception:
                pass

        self._settings_search_corpus = build_section_search_corpus(self._t)
        self._settings_visible_sections = [spec.key for spec in SETTINGS_SECTIONS]
        group_title_map = {grp.key: self._t(grp.title_key) for grp in SETTINGS_GROUPS}
        seen_groups: set[str] = set()
        for spec in SETTINGS_SECTIONS:
            if spec.group not in seen_groups:
                seen_groups.add(spec.group)
                g_lbl = tk.Label(
                    nav_card.body,
                    text=group_title_map.get(spec.group, spec.group).upper(),
                    bg=p.card_bg,
                    fg=p.muted,
                    anchor="w",
                    padx=10,
                    font=(p.font_family, 7, "bold"),
                )
                g_lbl.pack(fill="x", pady=(8 if len(seen_groups) > 1 else 2, 2))
                self._settings_nav_group_headers[spec.group] = g_lbl
            sec_key = spec.key
            sec_title = self._t(spec.title_key)
            row = tk.Frame(
                nav_card.body, bg=p.card_bg, height=38, bd=0,
                highlightthickness=0, takefocus=1, cursor="hand2",
            )
            row.pack(fill="x", pady=1)
            row.pack_propagate(False)
            bar = tk.Frame(row, bg=p.card_bg, width=4, bd=0, highlightthickness=0)
            bar.pack(side="left", fill="y", pady=6)
            icon_photo = self._get_icon_photo(spec.icon, 19)
            lbl = tk.Label(
                row,
                text=sec_title,
                image=icon_photo,
                compound="left" if icon_photo is not None else None,
                bg=p.card_bg,
                fg=p.fg_secondary,
                anchor="w",
                padx=8,
                font=(p.font_family, 9, "bold"),
                cursor="hand2",
            )
            lbl._icon_photo = icon_photo
            lbl.pack(side="left", fill="both", expand=True)
            dot = tk.Canvas(row, width=10, height=10, bg=p.card_bg, bd=0, highlightthickness=0, cursor="hand2")
            dot.pack(side="right", padx=(0, 4))
            self._settings_nav_rows[sec_key] = (row, bar, lbl, dot)
            self._settings_nav_labels[sec_key] = sec_title
            row.bind("<FocusIn>", lambda _e, k=sec_key: self._on_settings_nav_focus(k, True))
            row.bind("<FocusOut>", lambda _e, k=sec_key: self._on_settings_nav_focus(k, False))
            row.bind("<Return>", lambda _e, k=sec_key: (self.select_settings_section(k), "break")[1])
            row.bind("<space>", lambda _e, k=sec_key: (self.select_settings_section(k), "break")[1])
            row.bind("<Up>", lambda _e, k=sec_key: self._step_settings_nav(k, -1))
            row.bind("<Down>", lambda _e, k=sec_key: self._step_settings_nav(k, 1))
            row.bind("<Home>", lambda _e: self._jump_settings_nav(0))
            row.bind("<End>", lambda _e: self._jump_settings_nav(-1))
            for w in (row, bar, lbl, dot):
                w.bind("<ButtonRelease-1>", lambda _e, k=sec_key: self.select_settings_section(k))
                w.bind("<Enter>", lambda _e, k=sec_key: self._on_settings_nav_hover(k, True))
                w.bind("<Leave>", lambda _e, k=sec_key: self._on_settings_nav_hover(k, False))

        self._settings_search_empty_lbl = tk.Label(
            nav_card.body,
            text=self._t("settings.settings_search_empty"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=200,
            justify="left",
            anchor="w",
            padx=10,
            pady=10,
        )

        # Right panel host with a pinned top strip (for sticky inner tabs such as
        # Giao diện & HUD's 3-tab bar) above its independent scroll surface.
        ttk = self._ttk
        right_view = tk.Frame(split, bg=p.window_bg, bd=0, highlightthickness=0)
        right_view.pack(side="left", fill="both", expand=True)
        self._settings_right_view = right_view

        self._settings_pinned_bar_host = tk.Frame(right_view, bg=p.window_bg, bd=0, highlightthickness=0)
        # Keep _settings_pinned_bar_host unpacked when inactive so Tcl/Tk never retains stale height.

        right_scroll_row = tk.Frame(right_view, bg=p.window_bg, bd=0, highlightthickness=0)
        right_scroll_row.pack(side="top", fill="both", expand=True)
        self._settings_right_scroll_row = right_scroll_row

        self._settings_right_canvas = tk.Canvas(
            right_scroll_row, bg=p.window_bg, bd=0, highlightthickness=0,
        )
        self._settings_right_canvas.pack(side="left", fill="both", expand=True)
        self._create_auto_hide_scrollbar(right_scroll_row, target=self._settings_right_canvas, padx=(8, 0))
        self._settings_right_host = tk.Frame(self._settings_right_canvas, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_window_id = self._settings_right_canvas.create_window(
            (0, 0), window=self._settings_right_host, anchor="nw",
        )
        self._scrollable_canvases[self._settings_right_canvas] = (
            self._settings_right_host,
            self._settings_window_id,
        )
        self._settings_right_host.bind(
            "<Configure>",
            lambda _e: self._refresh_settings_scrollregion(reset_top=False),
        )
        self._settings_right_canvas.bind(
            "<Configure>",
            lambda _e: self._refresh_settings_scrollregion(reset_top=False),
        )
        self._settings_right_host.bind("<Configure>", self._on_settings_right_resize, add="+")

        if not getattr(self, "_settings_wheel_bound", False):
            try:
                self._global_wheel_bind_id = self.window.bind_all(
                    "<MouseWheel>", self._on_global_mousewheel, add="+",
                )
                self._global_b4_bind_id = self.window.bind_all(
                    "<Button-4>", self._on_global_mousewheel, add="+",
                )
                self._global_b5_bind_id = self.window.bind_all(
                    "<Button-5>", self._on_global_mousewheel, add="+",
                )
                self.window.bind("<Prior>", lambda _e: self._on_page_scroll(-1), add="+")
                self.window.bind("<Next>", lambda _e: self._on_page_scroll(1), add="+")
                self._settings_wheel_bound = True
            except Exception:
                pass

        # Build all settings panels upfront so programmatic vars/buttons always exist
        self._build_settings_hud_overlay_panel()
        self._build_settings_lang_packs_panel()
        self._build_settings_system_panel()
        self._build_settings_cleanup_panel()
        self._build_settings_updates_panel()
        self._build_settings_error_log_panel()
        self._build_settings_about_panel()

        self.select_settings_section(self._active_settings_section)

    def _is_settings_tab_active(self) -> bool:
        try:
            tab = getattr(self, "tab_settings", None)
            if tab is None or not tab.winfo_exists():
                return False
            if tab.winfo_ismapped():
                return True
            nb = getattr(self, "notebook", None)
            if nb is not None:
                return int(nb.index("current")) == int(nb.index(tab))
            return False
        except Exception:
            return False

    def _refresh_canvas_scrollregion(
        self,
        canvas: Any,
        host: Any,
        win_id: Any,
        *,
        reset_top: bool = False,
    ) -> None:
        """Anchor a scrollable Canvas host at (0, 0), sync scrollregion >= viewport, and clamp yview."""
        if canvas is None or host is None or win_id is None:
            return
        try:
            if not canvas.winfo_exists() or not host.winfo_exists():
                return
            canvas.update_idletasks()
            view_w = max(1, int(canvas.winfo_width()))
            view_h = max(1, int(canvas.winfo_height()))
            canvas.coords(win_id, 0, 0)
            if view_w > 1:
                canvas.itemconfigure(win_id, width=view_w)
            host.update_idletasks()
            view_w = max(view_w, int(canvas.winfo_width()))
            view_h = max(view_h, int(canvas.winfo_height()))
            content_h = max(1, int(host.winfo_reqheight()))
            scroll_h = max(content_h, view_h)
            canvas.configure(scrollregion=(0, 0, view_w, scroll_h))
            if reset_top or content_h <= view_h:
                self._cancel_smooth_scroll(canvas)
                canvas.yview_moveto(0.0)
            else:
                top_frac = float(canvas.yview()[0])
                max_top = max(0.0, (content_h - view_h) / float(content_h))
                clamped = max(0.0, min(max_top, top_frac))
                if abs(clamped - top_frac) > 1e-6:
                    canvas.yview_moveto(clamped)
        except Exception:
            pass

    def _cancel_smooth_scroll(self, canvas: Any) -> None:
        cid = id(canvas)
        self._smooth_scroll_targets.pop(cid, None)
        job = self._smooth_scroll_jobs.pop(cid, None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _cancel_all_smooth_scrolls(self) -> None:
        jobs = list(getattr(self, "_smooth_scroll_jobs", {}).values())
        self._smooth_scroll_jobs = {}
        self._smooth_scroll_targets = {}
        for job in jobs:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _refresh_settings_scrollregion(self, *, reset_top: bool = False) -> None:
        """Anchor the Settings viewport at (0, 0), size scrollregion accurately, and clamp yview."""
        self._refresh_canvas_scrollregion(
            getattr(self, "_settings_right_canvas", None),
            getattr(self, "_settings_right_host", None),
            getattr(self, "_settings_window_id", None),
            reset_top=reset_top,
        )

    def _refresh_orders_scrollregion(self, *, reset_top: bool = False) -> None:
        """Anchor the Orders viewport at (0, 0), size scrollregion accurately, and clamp yview."""
        self._refresh_canvas_scrollregion(
            getattr(self, "_orders_scroll_canvas", None),
            getattr(self, "_orders_body", None),
            getattr(self, "_orders_canvas_win", None),
            reset_top=reset_top,
        )

    def _widget_is_descendant(self, widget: Any, ancestor: Any) -> bool:
        if widget is None or ancestor is None:
            return False
        cur = widget
        for _ in range(48):
            if cur is None:
                return False
            if cur == ancestor:
                return True
            cur = getattr(cur, "master", None)
        return False

    @staticmethod
    def _parse_wheel_delta(event: Any) -> float:
        """Safely extract signed wheel delta (120 = 1 notch up, -120 = 1 notch down).

        Handles real Tk events where ``event.num`` is ``'??'`` on Windows as well
        as fractional precision-touchpad deltas (``abs(delta) < 120``) and X11
        ``Button-4`` / ``Button-5`` events.
        """
        raw_delta = getattr(event, "delta", 0)
        try:
            delta_val = int(raw_delta)
        except (TypeError, ValueError):
            delta_val = 0
        if delta_val != 0:
            return float(delta_val)
        raw_num = getattr(event, "num", None)
        if raw_num in (4, "4"):
            return 120.0
        if raw_num in (5, "5"):
            return -120.0
        return 0.0

    @staticmethod
    def _hit_test_widget_at(widget: Any, x_root: int, y_root: int) -> Any:
        """Recursively find the deepest mapped widget whose screen rect contains (x_root, y_root)."""
        try:
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return None
            wx = int(widget.winfo_rootx())
            wy = int(widget.winfo_rooty())
            ww = int(widget.winfo_width())
            wh = int(widget.winfo_height())
            if ww <= 0 or wh <= 0 or not (wx <= x_root < wx + ww and wy <= y_root < wy + wh):
                return None
        except Exception:
            return None
        try:
            children = list(widget.winfo_children())
        except Exception:
            children = []
        for child in reversed(children):
            try:
                if str(child.winfo_class() or "") == "Toplevel":
                    continue
            except Exception:
                continue
            hit = PepHudManagerWindow._hit_test_widget_at(child, x_root, y_root)
            if hit is not None:
                return hit
        return widget

    def _hit_test_app_windows(self, x_root: int, y_root: int) -> Any:
        """Hit-test open popups/dialogs first, then the main window at screen coordinates."""
        try:
            children = list(self.window.winfo_children())
        except Exception:
            children = []
        # Check open dropdown popups & modal dialogs first (they float above main window).
        for child in reversed(children):
            try:
                if str(child.winfo_class() or "") != "Toplevel":
                    continue
                if not child.winfo_exists() or not child.winfo_ismapped():
                    continue
            except Exception:
                continue
            hit = self._hit_test_widget_at(child, x_root, y_root)
            if hit is not None:
                return hit
        try:
            hit = self.window.winfo_containing(x_root, y_root)
            if hit is not None:
                return hit
        except Exception:
            pass
        return self._hit_test_widget_at(self.window, x_root, y_root)

    def _resolve_wheel_target_widget(self, event: Any) -> Any:
        """Find the deepest widget directly under the mouse cursor (independent of keyboard focus)."""
        # 1) Prefer event.x_root/y_root when valid integers (set from Win32 WM_MOUSEWHEEL lParam)
        rx = getattr(event, "x_root", None)
        ry = getattr(event, "y_root", None)
        has_event_coords = False
        try:
            if rx is not None and ry is not None:
                rx_i = int(rx)
                ry_i = int(ry)
                if rx_i > -32000 and ry_i > -32000:
                    has_event_coords = True
                    hit = self._hit_test_app_windows(rx_i, ry_i)
                    if hit is not None:
                        return hit
        except Exception:
            pass
        if has_event_coords:
            # Explicit screen coords were outside all our Tk windows; do not hijack unrelated scrolls.
            return None
        # 2) Synthetic event without screen coords: honor explicit event.widget first.
        ev_widget = getattr(event, "widget", None)
        if ev_widget is not None:
            return ev_widget
        # 3) Fallback to live pointer screen coordinates.
        try:
            px, py = self.window.winfo_pointerxy()
            if isinstance(px, int) and isinstance(py, int) and px > -32000 and py > -32000:
                return self._hit_test_app_windows(px, py)
        except Exception:
            pass
        return None

    def _scroll_canvas_by_delta(self, canvas: Any, host: Any, win_id: Any, delta: float) -> bool:
        """Scroll a registered Canvas smoothly with eased micro-steps, clamping strictly inside [0, max]."""
        self._refresh_canvas_scrollregion(canvas, host, win_id, reset_top=False)
        content_h = max(1, int(host.winfo_reqheight()))
        view_h = max(1, int(canvas.winfo_height()))
        if content_h <= view_h:
            self._cancel_smooth_scroll(canvas)
            canvas.yview_moveto(0.0)
            return True
        step_px = -(float(delta) / 120.0) * 52.0
        cur_top_px = float(canvas.yview()[0]) * float(content_h)
        max_top_px = max(0.0, float(content_h - view_h))
        cid = id(canvas)
        base_target = self._smooth_scroll_targets.get(cid, cur_top_px)
        # If direction reversed mid-glide, restart cleanly from live position
        if (base_target - cur_top_px) * step_px < 0.0:
            base_target = cur_top_px
        target_px = max(0.0, min(max_top_px, base_target + step_px))

        # Large jumps or strong boundary overshoots settle cleanly right away;
        # regular mouse-wheel ticks move immediately on frame 0 and ease-out smoothly.
        raw_next = base_target + step_px
        overshoot_edge = (raw_next <= -20.0 and target_px == 0.0) or (
            raw_next >= max_top_px + 20.0 and target_px == max_top_px
        )
        if abs(delta) >= 480.0 or overshoot_edge or abs(target_px - cur_top_px) <= 6.0:
            self._cancel_smooth_scroll(canvas)
            canvas.yview_moveto(target_px / float(content_h))
            return True

        self._smooth_scroll_targets[cid] = target_px
        first_px = cur_top_px + (target_px - cur_top_px) * 0.42
        canvas.yview_moveto(max(0.0, min(max_top_px, first_px)) / float(content_h))

        if cid not in self._smooth_scroll_jobs:
            def _step_smooth(_c=canvas, _h=host, _cid=cid) -> None:
                self._smooth_scroll_jobs.pop(_cid, None)
                if self._closed or self._hidden_to_tray:
                    self._smooth_scroll_targets.pop(_cid, None)
                    return
                try:
                    if not _c.winfo_exists() or not _h.winfo_exists():
                        self._smooth_scroll_targets.pop(_cid, None)
                        return
                    ch = max(1, int(_h.winfo_reqheight()))
                    vh = max(1, int(_c.winfo_height()))
                    if ch <= vh:
                        self._smooth_scroll_targets.pop(_cid, None)
                        _c.yview_moveto(0.0)
                        return
                    max_p = max(0.0, float(ch - vh))
                    tgt = max(0.0, min(max_p, float(self._smooth_scroll_targets.get(_cid, 0.0))))
                    cur = float(_c.yview()[0]) * float(ch)
                    rem = tgt - cur
                    if abs(rem) <= 1.25:
                        self._smooth_scroll_targets.pop(_cid, None)
                        _c.yview_moveto(tgt / float(ch))
                        return
                    nxt = cur + rem * 0.38
                    _c.yview_moveto(max(0.0, min(max_p, nxt)) / float(ch))
                    self._smooth_scroll_jobs[_cid] = self.root.after(16, _step_smooth)
                except Exception:
                    self._smooth_scroll_targets.pop(_cid, None)

            try:
                self._smooth_scroll_jobs[cid] = self.root.after(16, _step_smooth)
            except Exception:
                self._smooth_scroll_targets.pop(cid, None)
                canvas.yview_moveto(target_px / float(content_h))
        return True

    def _scroll_unit_widget_by_delta(self, widget: Any, delta: float, *, allow_bubble_at_edge: bool = False) -> bool:
        """Scroll a Treeview/Text/Listbox with fractional touchpad accumulation."""
        lo, hi = widget.yview()
        if (hi - lo) >= 0.9999:
            return not allow_bubble_at_edge
        scrolling_down = delta < 0
        if allow_bubble_at_edge:
            if scrolling_down and hi >= 0.9999:
                return False
            if (not scrolling_down) and lo <= 0.0001:
                return False
        key = id(widget)
        acc = float(self._wheel_accum.get(key, 0.0))
        if acc * delta > 0:
            acc = 0.0
        acc += -(float(delta) / 40.0)
        units = int(acc)
        self._wheel_accum[key] = acc - units
        if units != 0:
            widget.yview_scroll(units, "units")
        return True

    def _on_global_mousewheel(self, event=None) -> str | None:
        """App-wide cursor-first mouse-wheel router for all tabs, tables, editors, and popups."""
        if event is None or self._closed or self._hidden_to_tray:
            return None
        delta = self._parse_wheel_delta(event)
        if delta == 0.0:
            return None
        try:
            target = self._resolve_wheel_target_widget(event)
            if target is None:
                return None
            # Map hovering directly over a ttk.Scrollbar to its paired scrollable widget.
            mapped_target = getattr(self, "_scrollbar_targets", {}).get(target)
            if mapped_target is not None:
                target = mapped_target

            # 1) Open CozyDropdown popup always captures scrolling (never scrolls page underneath).
            try:
                top = target.winfo_toplevel()
            except Exception:
                top = None
            if top is not None and getattr(top, "_is_dropdown_popup", False):
                if getattr(top, "_dropdown_scrollable", False):
                    pop_canvas = getattr(top, "_dropdown_scroll_canvas", None)
                    if pop_canvas is not None and pop_canvas.winfo_exists():
                        self._scroll_unit_widget_by_delta(pop_canvas, delta, allow_bubble_at_edge=False)
                return "break"

            # 2) Walk ancestor chain from cursor widget to first scrollable surface.
            canvases = getattr(self, "_scrollable_canvases", {})
            ancestors: list[Any] = []
            cur = target
            for _ in range(48):
                if cur is None:
                    break
                ancestors.append(cur)
                if cur == top:
                    break
                cur = getattr(cur, "master", None)

            has_outer_canvas = any(w in canvases for w in ancestors)
            for w in ancestors:
                if w in canvases:
                    host, win_id = canvases[w]
                    self._scroll_canvas_by_delta(w, host, win_id, delta)
                    return "break"
                try:
                    w_cls = str(w.winfo_class() or "")
                except Exception:
                    w_cls = ""
                if w_cls in ("Treeview", "Text", "Listbox"):
                    if self._scroll_unit_widget_by_delta(w, delta, allow_bubble_at_edge=has_outer_canvas):
                        return "break"
            return None
        except Exception:
            return None

    def _on_settings_mousewheel(self, event=None) -> str | None:
        """Backwards-compatible entry point delegating to the unified global mouse-wheel router."""
        return self._on_global_mousewheel(event)

    def _on_page_scroll(self, direction: int) -> str | None:
        """Scroll active Canvas tab by PageUp/PageDown when focus is not in an editable/list widget."""
        if self._closed or self._hidden_to_tray:
            return None
        try:
            focus_w = self.window.focus_get()
            if focus_w is not None:
                f_cls = str(focus_w.winfo_class() or "")
                if f_cls in ("Entry", "TEntry", "Text", "Treeview", "Listbox", "TCombobox"):
                    return None
            for canvas, (host, win_id) in getattr(self, "_scrollable_canvases", {}).items():
                if canvas.winfo_exists() and canvas.winfo_ismapped():
                    view_h = max(1, int(canvas.winfo_height()))
                    delta = -direction * (view_h / 52.0) * 120.0 * 0.85
                    self._scroll_canvas_by_delta(canvas, host, win_id, delta)
                    return "break"
        except Exception:
            pass
        return None

    def _on_settings_right_resize(self, event=None) -> None:
        w = int(getattr(event, "width", 0) or (
            self._settings_right_host.winfo_width() if hasattr(self, "_settings_right_host") else 0
        ))
        if w <= 1:
            return
        wrap_w = max(260, w - 52)
        for lbl in list(getattr(self, "_about_wrap_labels", ())):
            try:
                if lbl.winfo_exists():
                    lbl.configure(wraplength=wrap_w)
            except Exception:
                pass
        for attr in (
            "_update_status_lbl", "_auto_install_hint_lbl", "_row3_hint_lbl",
            "_edition_note_lbl", "_session_goal_hint_lbl",
        ):
            lbl = getattr(self, attr, None)
            if lbl is not None:
                try:
                    if lbl.winfo_exists():
                        lbl.configure(wraplength=max(220, wrap_w - 60))
                except Exception:
                    pass
        # Side-by-side rows with right-hand dropdowns/toggles need tighter wraplength
        # so hint labels wrap cleanly without ever squishing right-side controls.
        for attr, reserve_px in (
            ("_app_lang_hint_lbl", 320),
            ("_game_lang_hint_lbl", 55),
            ("_theme_hint_lbl", 405),
            ("_status_auto_hide_hint_lbl", 275),
            ("_master_auto_hide_hint_lbl", 225),
            ("_hud_motion_hint_lbl", 130),
            ("_row3_auto_hide_hint_lbl", 255),
            ("_exclude_capture_hint_lbl", 130),
            ("_streamer_mode_hint_lbl", 130),
            ("_farm_rate_hint_lbl", 130),
            ("_farm_goal_btn_hint_lbl", 130),
            ("_opacity_hint_lbl", 340),
        ):
            lbl = getattr(self, attr, None)
            if lbl is not None:
                try:
                    if lbl.winfo_exists():
                        lbl.configure(wraplength=max(180, w - reserve_px))
                except Exception:
                    pass

    def _format_duration_option(self, seconds: int) -> str:
        """Format an auto-hide timeout option cleanly (e.g. ``15s``, ``30s``, ``1p``/``1m``, ``3p``/``3m``, ``5p``/``5m``)."""
        sec = int(seconds)
        if sec <= 0:
            return self._t("settings.status_auto_hide_off")
        if sec < 60:
            return f"{sec}s"
        mins = sec // 60
        unit = self._t("settings.unit_minute_short")
        if not unit or unit == "settings.unit_minute_short":
            unit = "p" if self.language == "vi" else "m"
        return f"{mins}{unit}"

    def _build_mode_segmented_pills(
        self,
        parent: Any,
        *,
        compact_var: Any,
        full_text: str,
        compact_text: str,
        on_change: Callable[[], None],
        parent_bg: str,
    ) -> tuple[Any, Any]:
        """Build a 2-option Full / Compact pill selector using CozyCapsuleButton."""
        tk = self._tk
        p = self._palette
        holder = tk.Frame(parent, bg=parent_bg, bd=0, highlightthickness=0)
        is_compact = bool(compact_var.get())

        def _choose(compact_flag: bool) -> None:
            if bool(compact_var.get()) == compact_flag:
                return
            compact_var.set(compact_flag)
            full_btn.configure(variant="secondary" if compact_flag else "primary", bold=(not compact_flag))
            comp_btn.configure(variant="primary" if compact_flag else "secondary", bold=compact_flag)
            on_change()

        full_btn = self._ui["CozyCapsuleButton"](
            holder,
            text=full_text,
            command=lambda: _choose(False),
            palette=p,
            variant="secondary" if is_compact else "primary",
            parent_bg=parent_bg,
            height=28,
            min_width=92,
            padx=11,
            font_size=8,
            bold=(not is_compact),
        )
        full_btn.pack(side="left", padx=(0, 6))
        self._themed_controls.append(full_btn)

        comp_btn = self._ui["CozyCapsuleButton"](
            holder,
            text=compact_text,
            command=lambda: _choose(True),
            palette=p,
            variant="primary" if is_compact else "secondary",
            parent_bg=parent_bg,
            height=28,
            min_width=92,
            padx=11,
            font_size=8,
            bold=is_compact,
        )
        comp_btn.pack(side="left")
        self._themed_controls.append(comp_btn)
        return holder, (full_btn, comp_btn)

    def _build_per_item_auto_hide_row(
        self,
        parent: Any,
        *,
        toggle_var: Any,
        combo_var: Any,
        options: tuple[int, ...],
        current_seconds: int,
        on_toggle: Callable[[], None],
        on_select: Callable[[], None],
    ) -> tuple[Any, Any, Any, Any, dict[str, int], dict[int, str]]:
        """Build a uniform per-item Auto-Hide row (Toggle + Time Dropdown + Master override note)."""
        tk = self._tk
        p = self._palette
        wrap = tk.Frame(parent, bg=p.card_bg, bd=0, highlightthickness=0)
        top_row = tk.Frame(wrap, bg=p.card_bg, bd=0, highlightthickness=0)
        top_row.pack(fill="x")

        disp_to_val: dict[str, int] = {}
        val_to_disp: dict[int, str] = {}
        for sec in options:
            disp = self._format_duration_option(sec)
            disp_to_val[disp] = sec
            val_to_disp[sec] = disp
        self._suppress_settings_events = True
        try:
            combo_var.set(val_to_disp.get(current_seconds, val_to_disp[options[0]]))
        finally:
            self._suppress_settings_events = False

        combo = self._ui["CozyDropdown"](
            top_row,
            textvariable=combo_var,
            values=tuple(disp_to_val.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=112,
            height=30,
            on_select=on_select,
        )
        combo.pack(side="right", anchor="center")
        self._themed_controls.append(combo)

        toggle = self._ui["CozyToggleSwitch"](
            top_row,
            variable=toggle_var,
            command=on_toggle,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        toggle.pack(side="right", anchor="center", padx=(0, 10))
        self._themed_controls.append(toggle)

        lbl = tk.Label(
            top_row,
            text=self._t("settings.per_item_auto_hide"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        )
        lbl.pack(side="left", anchor="center", padx=(0, 12))

        note_lbl = tk.Label(
            wrap,
            text=self._t("settings.master_auto_hide_override_note"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
            justify="left",
        )
        return wrap, toggle, combo, (lbl, note_lbl), disp_to_val, val_to_disp

    def _sync_lang_note_visibility(self) -> None:
        if not hasattr(self, "_lang_note_lbl"):
            return
        if self._lang_pending_note_var.get().strip():
            self._lang_note_lbl.pack(anchor="w", pady=(6, 0))
        else:
            self._lang_note_lbl.pack_forget()

    def _sync_master_auto_hide_lock_ui(self) -> None:
        """Visually dim & lock per-item auto-hide controls when Master Auto-Hide is ON (non-destructive)."""
        master_on = bool(self._master_auto_hide_enabled_var.get())
        p = self._palette
        # Master time dropdown itself is enabled only when Master Auto-Hide is ON
        if hasattr(self, "status_auto_hide_combo"):
            try:
                self.status_auto_hide_combo.set_disabled(not master_on)
            except Exception:
                pass
        for toggle, combo, lbl, note_lbl in getattr(self, "_per_item_auto_hide_rows", ()):
            try:
                toggle.set_disabled(master_on)
                combo.set_disabled(master_on)
                lbl.configure(fg=p.muted if master_on else p.fg)
                if master_on:
                    note_lbl.pack(anchor="w", pady=(4, 0))
                else:
                    note_lbl.pack_forget()
            except Exception:
                pass

    def select_hud_subtab(self, tab_key: str) -> None:
        """Switch inner tab inside ``HUD & Overlay`` atomically (Thanh trạng thái | Noti & Đơn hàng | Phím tắt)."""
        self._flush_pending_settings_saves()
        if tab_key == "general":
            self.select_settings_section("general")
            return
        if tab_key not in ("status_bar", "noti_orders", "hotkeys"):
            tab_key = "status_bar"
        self._active_hud_subtab = tab_key
        panes = getattr(self, "_hud_subtab_panes", {})
        btns = getattr(self, "_hud_subtab_btns", {})
        for key, pane in panes.items():
            if key == tab_key:
                pane.pack(fill="x", anchor="n")
            else:
                pane.pack_forget()
        for key, btn in btns.items():
            active = key == tab_key
            try:
                btn.configure(variant="primary" if active else "secondary", bold=active)
            except Exception:
                pass
        if tab_key == "status_bar":
            self._reflow_row3_grid()
        elif tab_key == "hotkeys":
            self._sync_hotkey_ui()
        self._refresh_settings_scrollregion(reset_top=True)

    def _build_settings_hud_overlay_panel(self) -> None:
        """Build the two clean OVERLAY & HUD sections:
        (1) ``general`` (Chung & Giao diện — single clean page, no inner tabs)
        (2) ``hud_overlay`` (HUD & Overlay — pinned 3-tab bar: Thanh trạng thái | Noti & Đơn hàng | Phím tắt).
        """
        tk = self._tk
        p = self._palette
        pane_general = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["general"] = pane_general

        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["hud_overlay"] = panel
        self._per_item_auto_hide_rows: list[tuple[Any, Any, Any, Any]] = []
        self._hud_mode_pill_groups: dict[str, tuple[Any, Any]] = {}
        self._hud_transition_btns: dict[int, Any] = {}

        # Top pinned HUD & Overlay header: 1-Click 4-Preset Bar + 3-tab horizontal pill bar
        pinned_parent = getattr(self, "_settings_pinned_bar_host", panel)
        tab_bar = tk.Frame(pinned_parent, bg=p.window_bg, bd=0, highlightthickness=0)
        self._hud_pinned_tab_bar = tab_bar

        preset_card = self._ui["RoundedCard"](tab_bar, palette=p, parent_bg=p.window_bg, radius=12, padx=12, pady=8)
        preset_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(preset_card)

        preset_top = tk.Frame(preset_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        preset_top.pack(fill="x", pady=(0, 6))
        tk.Label(
            preset_top,
            text=self._t("presets.bar_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 9, "bold"),
            anchor="w",
        ).pack(side="left")
        self._hud_preset_custom_badge = tk.Label(
            preset_top,
            text=self._t("presets.custom_badge"),
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 8, "bold"),
            padx=8,
            pady=2,
        )
        preset_btn_row = tk.Frame(preset_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        preset_btn_row.pack(fill="x")
        self._hud_preset_btns = {}
        active_preset = detect_active_hud_preset(self.overlay_settings)
        for pkey in HUD_PRESET_KEYS:
            spec = HUD_PRESETS[pkey]
            is_p_act = active_preset == pkey
            pbtn = self._ui["CozyCapsuleButton"](
                preset_btn_row,
                text=self._t(spec.label_key),
                command=lambda k=pkey: self.apply_hud_preset_from_ui(k),
                palette=p,
                variant="primary" if is_p_act else "secondary",
                parent_bg=p.card_bg,
                height=28,
                min_width=98,
                padx=12,
                font_size=8,
                bold=is_p_act,
            )
            pbtn.pack(side="left", padx=(0, 6))
            self._hud_preset_btns[pkey] = pbtn
            self._themed_controls.append(pbtn)
        self._sync_hud_preset_bar()
        self._register_settings_row(
            "hud_overlay",
            "hud_presets",
            preset_card,
            ("presets.bar_title", "presets.full", "presets.minimal", "presets.orders_grind", "presets.livestream"),
            ("preset", "presets", "livestream", "minimal", "full", "orders", "cau hinh nhanh"),
            inner_tab="status_bar",
        )

        subtab_pills_row = tk.Frame(tab_bar, bg=p.window_bg, bd=0, highlightthickness=0)
        subtab_pills_row.pack(fill="x")
        cur_tab = self._active_hud_subtab if self._active_hud_subtab in ("status_bar", "noti_orders", "hotkeys") else "status_bar"
        self._active_hud_subtab = cur_tab
        self._hud_subtab_btns: dict[str, Any] = {}
        for tkey, i18n_key, min_w in (
            ("status_bar", "settings.tab_status_bar", 132),
            ("noti_orders", "settings.tab_noti_orders", 136),
            ("hotkeys", "settings.tab_hotkeys", 106),
        ):
            is_act = cur_tab == tkey
            btn = self._ui["CozyCapsuleButton"](
                subtab_pills_row,
                text=self._t(i18n_key),
                command=lambda k=tkey: self.select_hud_subtab(k),
                palette=p,
                variant="primary" if is_act else "secondary",
                parent_bg=p.window_bg,
                height=32,
                min_width=min_w,
                padx=14,
                font_size=9,
                bold=is_act,
            )
            btn.pack(side="left", padx=(0, 8))
            self._hud_subtab_btns[tkey] = btn
            self._themed_controls.append(btn)

        subtab_host = tk.Frame(panel, bg=p.window_bg, bd=0, highlightthickness=0)
        subtab_host.pack(fill="x")
        pane_status = tk.Frame(subtab_host, bg=p.window_bg, bd=0, highlightthickness=0)
        pane_noti = tk.Frame(subtab_host, bg=p.window_bg, bd=0, highlightthickness=0)
        pane_hotkeys = tk.Frame(subtab_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._hud_subtab_panes: dict[str, Any] = {
            "status_bar": pane_status,
            "noti_orders": pane_noti,
            "hotkeys": pane_hotkeys,
        }

        # =====================================================================
        # SECTION 1 — CHUNG & GIAO DIỆN (single clean page, zero scroll at default height)
        # =====================================================================
        lang_card = self._ui["RoundedCard"](pane_general, palette=p, parent_bg=p.window_bg, padx=16, pady=9)
        lang_card.pack(fill="x", pady=(0, 6))
        self._themed_cards.append(lang_card)

        tk.Label(
            lang_card.body,
            text=self._t("settings.section_appearance"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        # App Language Row (VI/EN built-in; 13 downloadable languages dimmed with download icon + size hint)
        lang_row = tk.Frame(lang_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        lang_row.pack(fill="x", pady=1)
        self._lang_display_to_info: dict[str, LocaleInfo] = {}
        self._lang_code_to_display: dict[str, str] = {}
        self._lang_display_to_code: dict[str, str] = {}
        selectable = list(list_selectable_locales(edition=self._language_filter_edition))
        if self._language_filter_edition is None and not any(item.code == self.language for item in selectable):
            selectable.insert(0, get_locale_info(self.language))
        for info in selectable:
            disp = info.native_name
            self._lang_display_to_info[disp] = info
            self._lang_code_to_display[info.code] = disp
            self._lang_display_to_code[disp] = info.code
        app_dimmed, app_hints = self._compute_lang_dropdown_meta(self._lang_display_to_code)
        self._suppress_settings_events = True
        try:
            self._lang_choice_var.set(self._lang_code_to_display.get(self.language, next(iter(self._lang_display_to_info))))
        finally:
            self._suppress_settings_events = False
        self._lang_pending_note_var.set("")

        self.language_combo = self._ui["CozyDropdown"](
            lang_row,
            textvariable=self._lang_choice_var,
            values=tuple(self._lang_display_to_info.keys()),
            option_icon_codes=self._lang_display_to_code,
            option_dimmed=app_dimmed,
            option_right_hints=app_hints,
            palette=p,
            parent_bg=p.card_bg,
            width=250,
            height=30,
            on_select=self._on_language_changed,
            on_dimmed_click=lambda disp: self._on_uninstalled_dropdown_lang_clicked(disp, slot="ui"),
        )
        self.language_combo.pack(side="right", anchor="center")
        self._themed_controls.append(self.language_combo)
        tk.Label(
            lang_row,
            text=self._t("settings.app_language"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))
        self._register_settings_row(
            "general",
            "app_language",
            lang_row,
            ("settings.app_language", "settings.app_language_hint", "settings.language"),
            ("language", "app language", "locale"),
        )

        # In-Game Language Row (auto-detect + all 15 official languages, dimmed if uninstalled)
        game_lang_row = tk.Frame(lang_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        game_lang_row.pack(fill="x", pady=(4, 1))
        self._game_lang_display_to_code: dict[str, str] = {}
        self._game_lang_code_to_display: dict[str, str] = {}
        auto_disp = self._t("settings.game_language_auto")
        self._game_lang_display_to_code[auto_disp] = GAME_LANGUAGE_AUTO
        self._game_lang_code_to_display[GAME_LANGUAGE_AUTO] = auto_disp
        game_selectable = list(list_selectable_locales(edition=self._language_filter_edition))
        if self._language_filter_edition is None and self.game_language != GAME_LANGUAGE_AUTO and not any(item.code == self.game_language for item in game_selectable):
            game_selectable.insert(0, get_locale_info(self.game_language))
        for info in game_selectable:
            disp = info.native_name
            self._game_lang_display_to_code[disp] = info.code
            self._game_lang_code_to_display[info.code] = disp
        game_dimmed, game_hints = self._compute_lang_dropdown_meta(self._game_lang_display_to_code)
        self._suppress_settings_events = True
        try:
            self._game_lang_choice_var.set(self._game_lang_code_to_display.get(self.game_language, auto_disp))
        finally:
            self._suppress_settings_events = False

        self.game_language_combo = self._ui["CozyDropdown"](
            game_lang_row,
            textvariable=self._game_lang_choice_var,
            values=tuple(self._game_lang_display_to_code.keys()),
            option_icon_codes=self._game_lang_display_to_code,
            option_dimmed=game_dimmed,
            option_right_hints=game_hints,
            palette=p,
            parent_bg=p.card_bg,
            width=250,
            height=30,
            on_select=self._on_game_language_changed,
            on_dimmed_click=lambda disp: self._on_uninstalled_dropdown_lang_clicked(disp, slot="game"),
        )
        self.game_language_combo.pack(side="right", anchor="center")
        self._themed_controls.append(self.game_language_combo)
        tk.Label(game_lang_row, text=self._t("settings.game_language"), bg=p.card_bg, fg=p.fg, font=(p.font_family, 10)).pack(
            side="left", anchor="center",
        )
        self._register_settings_row(
            "general",
            "game_language",
            game_lang_row,
            ("settings.game_language", "settings.game_language_hint", "settings.game_language_auto"),
            ("game language", "hud language", "ocr", "auto-detect"),
        )

        # Collapsible inline Language Pack download progress box inside General (hidden when idle)
        self._general_lang_dl_box = tk.Frame(
            lang_card.body, bg=p.card_alt, bd=0, highlightthickness=1, highlightbackground=p.card_border,
        )
        dl_inner = tk.Frame(self._general_lang_dl_box, bg=p.card_alt, padx=10, pady=8)
        dl_inner.pack(fill="x")
        dl_top = tk.Frame(dl_inner, bg=p.card_alt)
        dl_top.pack(fill="x", pady=(0, 5))
        tk.Label(
            dl_top,
            textvariable=self._lang_dl_status_var,
            bg=p.card_alt,
            fg=p.fg,
            font=(p.font_family, 8, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        self._general_lang_dl_cancel_btn = self._ui["CozyCapsuleButton"](
            dl_top,
            text=self._t("lang_packs.cancel_btn"),
            command=self.cancel_lang_pack_download,
            palette=p,
            variant="secondary",
            parent_bg=p.card_alt,
            height=24,
            min_width=64,
            padx=10,
            font_size=8,
        )
        self._general_lang_dl_cancel_btn.pack(side="right", padx=(8, 0))
        self._themed_controls.append(self._general_lang_dl_cancel_btn)
        self._general_lang_dl_bar = self._ui["CozyProgressBar"](
            dl_inner, palette=p, parent_bg=p.card_alt, height=10,
        )
        self._general_lang_dl_bar.pack(fill="x", pady=(0, 4))
        self._themed_controls.append(self._general_lang_dl_bar)
        tk.Label(
            dl_inner,
            textvariable=self._lang_dl_meta_var,
            bg=p.card_alt,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
        ).pack(anchor="w")

        # Collapsible inline Language Pack error + Retry row inside General
        self._general_lang_dl_err_box = tk.Frame(lang_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        tk.Label(
            self._general_lang_dl_err_box,
            textvariable=self._lang_dl_error_var,
            bg=p.card_bg,
            fg=p.danger_fg,
            font=(p.font_family, 8),
            wraplength=420,
            justify="left",
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        self._general_lang_dl_retry_btn = self._ui["CozyCapsuleButton"](
            self._general_lang_dl_err_box,
            text=self._t("lang_packs.retry_btn"),
            command=self._retry_lang_pack_download,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=26,
            min_width=74,
            padx=10,
            font_size=8,
        )
        self._general_lang_dl_retry_btn.pack(side="right", padx=(8, 0))
        self._themed_controls.append(self._general_lang_dl_retry_btn)

        hint_and_link = tk.Frame(lang_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        hint_and_link.pack(fill="x", pady=(2, 0))
        self._general_lang_hint_anchor = hint_and_link
        self._game_lang_hint_lbl = tk.Label(
            hint_and_link,
            text=self._t("settings.game_language_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=420,
            justify="left",
            anchor="w",
        )
        self._game_lang_hint_lbl.pack(side="left", fill="x", expand=True)
        self.manage_lang_packs_link_btn = self._ui["CozyCapsuleButton"](
            hint_and_link,
            text=f"{self._t('settings.nav_lang_packs')} ›",
            command=lambda: self.select_settings_section("lang_packs"),
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=26,
            min_width=136,
            padx=10,
            font_size=8,
        )
        self.manage_lang_packs_link_btn.pack(side="right", padx=(8, 0))
        self._themed_controls.append(self.manage_lang_packs_link_btn)

        self._lang_note_lbl = tk.Label(
            lang_card.body,
            textvariable=self._lang_pending_note_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=560,
            justify="left",
        )
        self._sync_lang_note_visibility()
        self._sync_general_lang_dl_visibility()

        tk.Frame(lang_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=6)

        # Theme Row (Tối | Sáng | Theo hệ thống)
        theme_row = tk.Frame(lang_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        theme_row.pack(fill="x", pady=1)
        radio_group = tk.Frame(theme_row, bg=p.card_bg, bd=0, highlightthickness=0)
        radio_group.pack(side="right", anchor="center")
        for val, key in (("dark", "settings.theme_dark"), ("light", "settings.theme_light"), ("system", "settings.theme_system")):
            rb = self._ui["CozyRadioOption"](
                radio_group,
                text=self._t(key),
                value=val,
                variable=self._theme_var,
                command=self._on_appearance_changed,
                palette=p,
                parent_bg=p.card_bg,
            )
            rb.pack(side="left", padx=(14, 0))
            self._themed_controls.append(rb)
        tk.Label(
            theme_row,
            text=self._t("settings.theme"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))
        self._register_settings_row(
            "general",
            "theme",
            theme_row,
            ("settings.theme", "settings.theme_hint", "settings.theme_dark", "settings.theme_light", "settings.theme_system"),
            ("theme", "dark", "light", "system"),
        )

        # Card 2: Hiển thị & Quyền riêng tư (Opacity, Streamer, Master Auto-Hide, Transition Motion)
        hud_card = self._ui["RoundedCard"](pane_general, palette=p, parent_bg=p.window_bg, padx=16, pady=9)
        hud_card.pack(fill="x", pady=(0, 4))
        self._themed_cards.append(hud_card)

        tk.Label(
            hud_card.body,
            text=self._t("settings.section_display_privacy"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        # Opacity Slider Row
        op_row = tk.Frame(hud_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        op_row.pack(fill="x", pady=1)
        op_right = tk.Frame(op_row, bg=p.card_bg, bd=0, highlightthickness=0)
        op_right.pack(side="right", anchor="center")
        self.opacity_scale = self._ui["CozySlider"](
            op_right,
            variable=self._opacity_var,
            from_=20,
            to=100,
            command=self._on_opacity_changed,
            on_release=self._flush_pending_settings_saves,
            palette=p,
            parent_bg=p.card_bg,
            width=230,
        )
        self.opacity_scale.pack(side="left", padx=(0, 10))
        self._themed_controls.append(self.opacity_scale)

        self._opacity_badge = tk.Label(
            op_right,
            textvariable=self._opacity_label_var,
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 9, "bold"),
            width=5,
            pady=3,
        )
        self._opacity_badge.pack(side="left")

        tk.Label(
            op_row,
            text=self._t("settings.opacity"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))
        self._register_settings_row(
            "general",
            "opacity",
            op_row,
            ("settings.opacity", "settings.opacity_hint"),
            ("opacity", "transparency", "alpha"),
        )

        # Unified Streamer Mode (merges OBS/screenshot capture exclusion + UID masking into 1 toggle)
        tk.Frame(hud_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=6)
        streamer_row = tk.Frame(hud_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        streamer_row.pack(fill="x", pady=1)
        self.streamer_mode_toggle = self._ui["CozyToggleSwitch"](
            streamer_row,
            variable=self._streamer_mode_var,
            command=self._on_streamer_mode_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.streamer_mode_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.streamer_mode_toggle)
        streamer_text_col = tk.Frame(streamer_row, bg=p.card_bg, bd=0, highlightthickness=0)
        streamer_text_col.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            streamer_text_col,
            text=self._t("settings.streamer_mode"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(anchor="w")
        self._streamer_mode_hint_lbl = tk.Label(
            streamer_text_col,
            text=self._t("settings.streamer_mode_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=480,
            justify="left",
            anchor="w",
        )
        self._streamer_mode_hint_lbl.pack(anchor="w", pady=(1, 0))
        self._register_settings_row(
            "general",
            "streamer_mode",
            streamer_row,
            ("settings.streamer_mode", "settings.streamer_mode_hint"),
            ("streamer", "obs", "privacy", "uid", "mask"),
        )

        # Master Auto-Hide Toggle + Time Dropdown (15s / 30s / 1p / 3p / 5p)
        tk.Frame(hud_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=6)
        idle_row = tk.Frame(hud_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        idle_row.pack(fill="x", pady=1)
        self._status_auto_hide_display_to_val: dict[str, int] = {}
        self._status_auto_hide_val_to_display: dict[int, str] = {}
        for sec in MASTER_AUTO_HIDE_OPTIONS:
            disp = self._format_duration_option(sec)
            self._status_auto_hide_display_to_val[disp] = sec
            self._status_auto_hide_val_to_display[sec] = disp
        self._suppress_settings_events = True
        try:
            self._status_auto_hide_var.set(
                self._status_auto_hide_val_to_display.get(
                    self._master_auto_hide_seconds,
                    self._status_auto_hide_val_to_display[DEFAULT_MASTER_AUTO_HIDE_SECONDS],
                )
            )
        finally:
            self._suppress_settings_events = False

        self.status_auto_hide_combo = self._ui["CozyDropdown"](
            idle_row,
            textvariable=self._status_auto_hide_var,
            values=tuple(self._status_auto_hide_display_to_val.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=116,
            height=30,
            on_select=self._on_status_auto_hide_changed,
        )
        self.status_auto_hide_combo.pack(side="right", anchor="center")
        self._themed_controls.append(self.status_auto_hide_combo)

        self.master_auto_hide_toggle = self._ui["CozyToggleSwitch"](
            idle_row,
            variable=self._master_auto_hide_enabled_var,
            command=self._on_master_auto_hide_toggled,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.master_auto_hide_toggle.pack(side="right", anchor="center", padx=(0, 10))
        self._themed_controls.append(self.master_auto_hide_toggle)

        idle_text_col = tk.Frame(idle_row, bg=p.card_bg, bd=0, highlightthickness=0)
        idle_text_col.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            idle_text_col,
            text=self._t("settings.master_auto_hide"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(anchor="w")
        self._master_auto_hide_hint_lbl = tk.Label(
            idle_text_col,
            text=self._t("settings.master_auto_hide_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=440,
            justify="left",
            anchor="w",
        )
        self._master_auto_hide_hint_lbl.pack(anchor="w", pady=(1, 0))
        self._register_settings_row(
            "general",
            "status_auto_hide",
            idle_row,
            ("settings.master_auto_hide", "settings.status_auto_hide"),
            ("master", "idle", "auto-hide", "collapse", "status bar"),
        )

        # Simplified single toggle: Hiệu ứng chuyển động (ON = 250ms smooth, OFF = 0ms instant)
        tk.Frame(hud_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=6)
        trans_row = tk.Frame(hud_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        trans_row.pack(fill="x", pady=1)
        self.hud_motion_toggle = self._ui["CozyToggleSwitch"](
            trans_row,
            variable=self._hud_motion_enabled_var,
            command=self._on_hud_motion_toggled,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.hud_motion_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.hud_motion_toggle)
        trans_text_col = tk.Frame(trans_row, bg=p.card_bg, bd=0, highlightthickness=0)
        trans_text_col.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            trans_text_col,
            text=self._t("settings.hud_motion_toggle"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(anchor="w")
        self._hud_motion_hint_lbl = tk.Label(
            trans_text_col,
            text=self._t("settings.hud_motion_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=480,
            justify="left",
            anchor="w",
        )
        self._hud_motion_hint_lbl.pack(anchor="w", pady=(1, 0))
        self._register_settings_row(
            "general",
            "hud_transition_speed",
            trans_row,
            ("settings.hud_motion_toggle", "settings.hud_motion_hint", "settings.hud_transition_speed"),
            ("transition", "animation", "motion", "speed", "ms", "smooth", "fade"),
        )

        # =====================================================================
        # TAB 2 — THANH TRẠNG THÁI (Hàng 1 + Hàng 2 + Hàng 3)
        # =====================================================================

        # Card 1: Hàng 1 — Thông số phiên (always visible base bar)
        row1_card = self._ui["RoundedCard"](pane_status, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        row1_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(row1_card)

        r1_hdr = tk.Frame(row1_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        r1_hdr.pack(fill="x")
        tk.Label(
            r1_hdr,
            text=self._t("settings.row1_card_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(side="left", anchor="center")
        tk.Label(
            r1_hdr,
            text=self._t("settings.row1_always_visible_badge"),
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side="right", anchor="center")

        r1_mode_row = tk.Frame(row1_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        r1_mode_row.pack(fill="x", pady=(8, 2))
        tk.Label(
            r1_mode_row,
            text=self._t("settings.display_style"),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
        ).pack(side="left", anchor="center", padx=(0, 10))
        r1_pills_holder, self._hud_mode_pill_groups["row1"] = self._build_mode_segmented_pills(
            r1_mode_row,
            compact_var=self._row1_compact_var,
            full_text=self._t("settings.mode_full_icons"),
            compact_text=self._t("settings.mode_compact_no_icons"),
            on_change=self._on_hud_customization_changed,
            parent_bg=p.card_bg,
        )
        r1_pills_holder.pack(side="right", anchor="center")
        self._row1_metric_pills: dict[str, Any] = {}
        self._register_settings_row(
            "hud_overlay",
            "row1_card",
            row1_card,
            ("settings.row1_card_title", "status_bar.clock", "status_bar.playtime", "status_bar.stamina_spent", "status_bar.coins"),
            ("row 1", "clock", "playtime", "stamina", "coins", "compact", "icon"),
            inner_tab="status_bar",
        )

        # Card 2: Hàng 2 — Sinh vật đã bắt
        row2_card = self._ui["RoundedCard"](pane_status, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        row2_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(row2_card)

        r2_hdr = tk.Frame(row2_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        r2_hdr.pack(fill="x")
        self.row2_toggle = self._ui["CozyToggleSwitch"](
            r2_hdr,
            variable=self._row2_enabled_var,
            command=self._on_hud_customization_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.row2_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.row2_toggle)
        tk.Label(
            r2_hdr,
            text=self._t("settings.row2_card_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(side="left", anchor="center", padx=(0, 12))

        r2_mode_row = tk.Frame(row2_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        r2_mode_row.pack(fill="x", pady=(8, 8))
        tk.Label(
            r2_mode_row,
            text=self._t("settings.display_style"),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
        ).pack(side="left", anchor="center", padx=(0, 10))
        r2_pills_holder, self._hud_mode_pill_groups["row2"] = self._build_mode_segmented_pills(
            r2_mode_row,
            compact_var=self._row2_compact_var,
            full_text=self._t("settings.mode_full_icons"),
            compact_text=self._t("settings.mode_compact_no_icons"),
            on_change=self._on_hud_customization_changed,
            parent_bg=p.card_bg,
        )
        r2_pills_holder.pack(side="right", anchor="center")

        r2_chips = tk.Frame(row2_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        r2_chips.pack(fill="x", pady=(2, 0))
        self._row2_fauna_pills: dict[str, Any] = {}
        for idx, (fkey, fvar, i18n_key, icon_key) in enumerate((
            ("fish", self._row2_show_fish_var, "fauna.fish", "fish"),
            ("shore", self._row2_show_shore_var, "fauna.shellfish", "shellfish"),
            ("bug", self._row2_show_bug_var, "fauna.insect", "insect"),
        )):
            r2_chips.columnconfigure(idx, weight=1, uniform="r2chip")
            fpill = self._ui["CozyGatherPill"](
                r2_chips,
                category=f"row2_{fkey}",
                text=self._t(i18n_key),
                variable=fvar,
                icon_photo=self._get_icon_photo(icon_key, 18),
                command=self._on_hud_customization_changed,
                palette=p,
                parent_bg=p.card_bg,
            )
            fpill.grid(row=0, column=idx, sticky="ew", padx=(0 if idx == 0 else 6, 0), pady=2)
            self._row2_fauna_pills[fkey] = fpill
            self._themed_controls.append(fpill)

        tk.Frame(row2_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=9)

        (
            r2_ah_wrap,
            self.row2_auto_hide_toggle,
            self.row2_auto_hide_combo,
            (r2_ah_lbl, r2_ah_note),
            self._row2_auto_hide_display_to_val,
            self._row2_auto_hide_val_to_display,
        ) = self._build_per_item_auto_hide_row(
            row2_card.body,
            toggle_var=self._row2_auto_hide_enabled_var,
            combo_var=self._row2_auto_hide_var,
            options=ROW2_AUTO_HIDE_OPTIONS,
            current_seconds=self._row2_auto_hide_seconds,
            on_toggle=self._on_hud_customization_changed,
            on_select=self._on_row2_auto_hide_changed,
        )
        r2_ah_wrap.pack(fill="x")
        self._per_item_auto_hide_rows.append((self.row2_auto_hide_toggle, self.row2_auto_hide_combo, r2_ah_lbl, r2_ah_note))
        self._register_settings_row(
            "hud_overlay",
            "row2_card",
            row2_card,
            ("settings.row2_card_title", "fauna.fish", "fauna.shellfish", "fauna.insect", "settings.per_item_auto_hide"),
            ("row 2", "fauna", "fish", "shore", "insect", "bug", "compact", "auto-hide"),
            inner_tab="status_bar",
        )

        # Card 3: Hàng 3 — Phần nhặt (10 Gather Categories) + Mode + Auto-Hide
        row3_card = self._ui["RoundedCard"](pane_status, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        row3_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(row3_card)

        hdr = tk.Frame(row3_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        hdr.pack(fill="x")
        self.row3_toggle = self._ui["CozyToggleSwitch"](
            hdr,
            variable=self._show_row3_var,
            command=self._on_gather_toggles_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.row3_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.row3_toggle)
        tk.Label(
            hdr,
            text=self._t("settings.row3_card_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(side="left", anchor="center", padx=(0, 12))
        self._register_settings_row(
            "hud_overlay",
            "show_row3",
            hdr,
            ("settings.row3_card_title", "settings.show_row3", "settings.row3_hint"),
            ("row 3", "gather"),
            inner_tab="status_bar",
        )

        r3_mode_row = tk.Frame(row3_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        r3_mode_row.pack(fill="x", pady=(8, 8))
        tk.Label(
            r3_mode_row,
            text=self._t("settings.display_style"),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
        ).pack(side="left", anchor="center", padx=(0, 10))
        r3_pills_holder, self._hud_mode_pill_groups["row3"] = self._build_mode_segmented_pills(
            r3_mode_row,
            compact_var=self._row3_compact_var,
            full_text=self._t("settings.mode_full_icons"),
            compact_text=self._t("settings.mode_compact_no_icons"),
            on_change=self._on_hud_customization_changed,
            parent_bg=p.card_bg,
        )
        r3_pills_holder.pack(side="right", anchor="center")

        # 10-chip 2x5 Row 3 icon grid
        grid = tk.Frame(row3_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        grid.pack(fill="x")
        self._row3_grid_host = grid
        for cat in STATUS_GATHER_CATEGORY_KEYS:
            icon_photo = self._get_icon_photo(f"gather_{cat}", 18)
            pill = self._ui["CozyGatherPill"](
                grid,
                category=cat,
                text=self._t(f"gather.{cat}"),
                variable=self._gather_vars[cat],
                icon_photo=icon_photo,
                command=self._on_gather_toggles_changed,
                palette=p,
                parent_bg=p.card_bg,
            )
            self._gather_pills[cat] = pill
            self._themed_controls.append(pill)
        grid.bind("<Configure>", self._on_row3_grid_configure)
        self._reflow_row3_grid()
        self._register_settings_row(
            "hud_overlay",
            "gather_categories",
            grid,
            tuple(f"gather.{cat}" for cat in STATUS_GATHER_CATEGORY_KEYS),
            ("gather", "wood", "sap", "ore", "fruit", "flower", "shell", "coral", "mushroom", "weed", "crop"),
            inner_tab="status_bar",
        )

        tk.Frame(row3_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=9)

        (
            r3_ah_wrap,
            self.row3_auto_hide_toggle,
            self.row3_auto_hide_combo,
            (r3_ah_lbl, r3_ah_note),
            self._row3_auto_hide_display_to_val,
            self._row3_auto_hide_val_to_display,
        ) = self._build_per_item_auto_hide_row(
            row3_card.body,
            toggle_var=self._row3_auto_hide_enabled_var,
            combo_var=self._row3_auto_hide_var,
            options=ROW3_AUTO_HIDE_DURATION_OPTIONS,
            current_seconds=self._gather_row_auto_hide_seconds,
            on_toggle=self._on_hud_customization_changed,
            on_select=self._on_row3_auto_hide_changed,
        )
        r3_ah_wrap.pack(fill="x")
        self._per_item_auto_hide_rows.append((self.row3_auto_hide_toggle, self.row3_auto_hide_combo, r3_ah_lbl, r3_ah_note))
        self._register_settings_row(
            "hud_overlay",
            "row3_auto_hide",
            r3_ah_wrap,
            ("settings.row3_auto_hide", "settings.row3_auto_hide_hint", "settings.per_item_auto_hide"),
            ("auto-hide", "idle", "row 3"),
            inner_tab="status_bar",
        )

        # =====================================================================
        # TAB 3 — NOTI & ĐƠN HÀNG
        # =====================================================================

        # Card 1: Thông báo hoạt động (Noti / Activity Overlay)
        act_card = self._ui["RoundedCard"](pane_noti, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        act_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(act_card)

        act_hdr = tk.Frame(act_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        act_hdr.pack(fill="x")
        self.activity_overlay_toggle = self._ui["CozyToggleSwitch"](
            act_hdr,
            variable=self._activity_overlay_enabled_var,
            command=self._on_hud_customization_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.activity_overlay_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.activity_overlay_toggle)
        tk.Label(
            act_hdr,
            text=self._t("settings.activity_card_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(side="left", anchor="center", padx=(0, 12))

        tk.Label(
            act_card.body,
            text=self._t("settings.activity_card_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=520,
            justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(4, 0))

        tk.Frame(act_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=9)

        (
            act_ah_wrap,
            self.activity_auto_hide_toggle,
            self.activity_auto_hide_combo,
            (act_ah_lbl, act_ah_note),
            self._activity_auto_hide_display_to_val,
            self._activity_auto_hide_val_to_display,
        ) = self._build_per_item_auto_hide_row(
            act_card.body,
            toggle_var=self._activity_auto_hide_enabled_var,
            combo_var=self._activity_auto_hide_var,
            options=ACTIVITY_AUTO_HIDE_OPTIONS,
            current_seconds=self._activity_auto_hide_seconds,
            on_toggle=self._on_hud_customization_changed,
            on_select=self._on_activity_auto_hide_changed,
        )
        act_ah_wrap.pack(fill="x")
        self._per_item_auto_hide_rows.append((self.activity_auto_hide_toggle, self.activity_auto_hide_combo, act_ah_lbl, act_ah_note))
        self._register_settings_row(
            "hud_overlay",
            "activity_overlay",
            act_card,
            ("settings.activity_card_title", "settings.activity_card_hint", "settings.per_item_auto_hide"),
            ("noti", "notification", "activity", "banner", "auto-hide"),
            inner_tab="noti_orders",
        )

        # Card 2: Overlay Đơn hàng (2-way synced with Tab Đơn hàng!)
        ord_card = self._ui["RoundedCard"](pane_noti, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        ord_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(ord_card)

        ord_hdr = tk.Frame(ord_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        ord_hdr.pack(fill="x")
        self.orders_overlay_settings_toggle = self._ui["CozyToggleSwitch"](
            ord_hdr,
            variable=self._show_orders_overlay_var,
            command=self._on_hud_customization_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.orders_overlay_settings_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.orders_overlay_settings_toggle)
        tk.Label(
            ord_hdr,
            text=self._t("settings.orders_overlay_card_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(side="left", anchor="center", padx=(0, 12))

        ord_mode_row = tk.Frame(ord_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        ord_mode_row.pack(fill="x", pady=(8, 4))
        tk.Label(
            ord_mode_row,
            text=self._t("settings.display_style"),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
        ).pack(side="left", anchor="center", padx=(0, 10))
        ord_pills_holder, self._hud_mode_pill_groups["orders"] = self._build_mode_segmented_pills(
            ord_mode_row,
            compact_var=self._orders_overlay_compact_var,
            full_text=self._t("settings.mode_full"),
            compact_text=self._t("settings.mode_compact"),
            on_change=self._on_hud_customization_changed,
            parent_bg=p.card_bg,
        )
        ord_pills_holder.pack(side="right", anchor="center")

        tk.Frame(ord_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=9)

        (
            ord_ah_wrap,
            self.orders_auto_hide_toggle,
            self.orders_auto_hide_combo,
            (ord_ah_lbl, ord_ah_note),
            self._orders_auto_hide_display_to_val,
            self._orders_auto_hide_val_to_display,
        ) = self._build_per_item_auto_hide_row(
            ord_card.body,
            toggle_var=self._orders_auto_hide_enabled_var,
            combo_var=self._orders_auto_hide_var,
            options=ORDERS_AUTO_HIDE_OPTIONS,
            current_seconds=self._orders_auto_hide_seconds,
            on_toggle=self._on_hud_customization_changed,
            on_select=self._on_orders_auto_hide_changed,
        )
        ord_ah_wrap.pack(fill="x")
        self._per_item_auto_hide_rows.append((self.orders_auto_hide_toggle, self.orders_auto_hide_combo, ord_ah_lbl, ord_ah_note))
        self._register_settings_row(
            "hud_overlay",
            "orders_overlay",
            ord_card,
            ("settings.orders_overlay_card_title", "settings.mode_full", "settings.mode_compact", "settings.per_item_auto_hide"),
            ("orders", "order", "overlay", "compact", "full", "auto-hide"),
            inner_tab="noti_orders",
        )

        # Card 3: Order Complete Chime (gentle synthesized cozy notification on 100% order completion)
        chime_card = self._ui["RoundedCard"](pane_noti, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        chime_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(chime_card)

        chime_hdr = tk.Frame(chime_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        chime_hdr.pack(fill="x")
        self.order_chime_toggle = self._ui["CozyToggleSwitch"](
            chime_hdr,
            variable=self._order_chime_enabled_var,
            command=self._on_order_chime_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.order_chime_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.order_chime_toggle)
        tk.Label(
            chime_hdr,
            text=self._t("orders.chime_section_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(side="left", anchor="center", padx=(0, 12))

        tk.Label(
            chime_card.body,
            text=self._t("orders.chime_section_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=520,
            justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(4, 0))

        tk.Frame(chime_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=9)

        chime_ctrl_row = tk.Frame(chime_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        chime_ctrl_row.pack(fill="x")

        self._order_chime_tone_disp_to_code: dict[str, str] = {}
        self._order_chime_tone_code_to_disp: dict[str, str] = {}
        for tcode in ORDER_SOUND_TONES:
            tdisp = self._t(f"orders.chime_tone_{tcode}")
            self._order_chime_tone_disp_to_code[tdisp] = tcode
            self._order_chime_tone_code_to_disp[tcode] = tdisp

        self._order_chime_vol_disp_to_val: dict[str, int] = {}
        self._order_chime_vol_val_to_disp: dict[int, str] = {}
        for vol in ORDER_SOUND_VOLUMES:
            vdisp = f"{vol}%"
            self._order_chime_vol_disp_to_val[vdisp] = vol
            self._order_chime_vol_val_to_disp[vol] = vdisp

        self._suppress_settings_events = True
        try:
            self._order_chime_tone_var.set(
                self._order_chime_tone_code_to_disp.get(
                    self._order_chime_tone_code,
                    self._order_chime_tone_code_to_disp[DEFAULT_ORDER_SOUND_TONE],
                )
            )
            self._order_chime_volume_var.set(
                self._order_chime_vol_val_to_disp.get(
                    self._order_chime_volume_val,
                    f"{self._order_chime_volume_val}%",
                )
            )
        finally:
            self._suppress_settings_events = False

        tk.Label(
            chime_ctrl_row,
            text=self._t("orders.chime_tone_label"),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
        ).pack(side="left", padx=(0, 8), anchor="center")

        self.order_chime_tone_combo = self._ui["CozyDropdown"](
            chime_ctrl_row,
            textvariable=self._order_chime_tone_var,
            values=tuple(self._order_chime_tone_disp_to_code.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=148,
            height=30,
            on_select=self._on_order_chime_tone_selected,
        )
        self.order_chime_tone_combo.pack(side="left", padx=(0, 12), anchor="center")
        self._themed_controls.append(self.order_chime_tone_combo)

        tk.Label(
            chime_ctrl_row,
            text=self._t("orders.chime_volume_label"),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
        ).pack(side="left", padx=(0, 8), anchor="center")

        self.order_chime_volume_combo = self._ui["CozyDropdown"](
            chime_ctrl_row,
            textvariable=self._order_chime_volume_var,
            values=tuple(self._order_chime_vol_disp_to_val.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=82,
            height=30,
            on_select=self._on_order_chime_volume_selected,
        )
        self.order_chime_volume_combo.pack(side="left", padx=(0, 10), anchor="center")
        self._themed_controls.append(self.order_chime_volume_combo)

        self.order_chime_preview_btn = self._ui["CozyCapsuleButton"](
            chime_ctrl_row,
            text=self._t("orders.chime_preview_btn"),
            command=self.preview_order_complete_chime,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=30,
            min_width=86,
            padx=12,
            font_size=8,
            bold=True,
        )
        self.order_chime_preview_btn.pack(side="right", anchor="center")
        self._themed_controls.append(self.order_chime_preview_btn)
        self._sync_order_chime_controls()

        self._register_settings_row(
            "hud_overlay",
            "order_complete_chime",
            chime_card,
            (
                "orders.chime_section_title",
                "orders.chime_section_hint",
                "orders.chime_tone_label",
                "orders.chime_volume_label",
                "orders.chime_preview_btn",
            ),
            ("chime", "sound", "audio", "bell", "volume", "am bao", "chuong", "am luong"),
            inner_tab="noti_orders",
        )

        # =====================================================================
        # SUBTAB 3 — PHÍM TẮT TOÀN CỤC (Global Hotkeys — Win32 RegisterHotKey)
        # =====================================================================
        self._build_hotkeys_subtab(pane_hotkeys)

        # Apply initial subtab & Master Auto-Hide lock state
        self._sync_master_auto_hide_lock_ui()
        self.select_hud_subtab(cur_tab)

    def _build_hotkeys_subtab(self, parent) -> None:
        """Build the Settings -> HUD & Overlay -> Phím tắt (Global Hotkeys) card."""
        tk = self._tk
        p = self._palette
        self._hotkey_row_widgets = {}

        hk_card = self._ui["RoundedCard"](parent, palette=p, parent_bg=p.window_bg, padx=16, pady=14)
        hk_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(hk_card)

        hdr = tk.Frame(hk_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        hdr.pack(fill="x", pady=(0, 4))
        hdr_left = tk.Frame(hdr, bg=p.card_bg, bd=0, highlightthickness=0)
        hdr_left.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            hdr_left,
            text=self._t("hotkeys.section_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
            anchor="w",
        ).pack(anchor="w")
        self._hotkeys_hint_lbl = tk.Label(
            hdr_left,
            text=self._t("hotkeys.section_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=460,
            justify="left",
            anchor="w",
        )
        self._hotkeys_hint_lbl.pack(anchor="w", pady=(2, 0))
        self._about_wrap_labels.append(self._hotkeys_hint_lbl)

        self.hotkeys_enabled_toggle = self._ui["CozyToggleSwitch"](
            hdr,
            variable=self._hotkeys_enabled_var,
            command=self._on_hotkeys_master_toggled,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.hotkeys_enabled_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.hotkeys_enabled_toggle)
        self._register_settings_row(
            "hud_overlay",
            "hotkeys_master",
            hdr,
            ("hotkeys.section_title", "hotkeys.section_hint", "hotkeys.master_enable"),
            ("hotkey", "hotkeys", "shortcut", "phim tat"),
            inner_tab="hotkeys",
        )

        action_specs = (
            (HOTKEY_ACTION_TOGGLE_OVERLAY, "hotkeys.action_toggle_overlay", "hotkeys.desc_toggle_overlay"),
            (HOTKEY_ACTION_TOGGLE_STREAMER, "hotkeys.action_toggle_streamer_mode", "hotkeys.desc_toggle_streamer_mode"),
            (HOTKEY_ACTION_RESCAN_UID_LANG, "hotkeys.action_rescan_uid_language", "hotkeys.desc_rescan_uid_language"),
        )
        for action, title_key, desc_key in action_specs:
            tk.Frame(hk_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=8)
            row_wrap = tk.Frame(hk_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            row_wrap.pack(fill="x")

            top_row = tk.Frame(row_wrap, bg=p.card_bg, bd=0, highlightthickness=0)
            top_row.pack(fill="x")

            text_col = tk.Frame(top_row, bg=p.card_bg, bd=0, highlightthickness=0)
            text_col.pack(side="left", fill="x", expand=True, padx=(0, 12))
            title_lbl = tk.Label(
                text_col,
                text=self._t(title_key),
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 10, "bold"),
                anchor="w",
            )
            title_lbl.pack(anchor="w")
            desc_lbl = tk.Label(
                text_col,
                text=self._t(desc_key),
                bg=p.card_bg,
                fg=p.muted,
                font=(p.font_family, 8),
                wraplength=330,
                justify="left",
                anchor="w",
            )
            desc_lbl.pack(anchor="w", pady=(1, 0))
            self._about_wrap_labels.append(desc_lbl)

            ctrl_col = tk.Frame(top_row, bg=p.card_bg, bd=0, highlightthickness=0)
            ctrl_col.pack(side="right", anchor="center")

            cur_combo = str(self._hotkey_bindings.get(action, "") or "").strip()
            pill_btn = self._ui["CozyCapsuleButton"](
                ctrl_col,
                text=cur_combo or self._t("hotkeys.unbound"),
                command=lambda a=action: self._begin_hotkey_recording(a),
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=30,
                min_width=136,
                padx=12,
                font_size=9,
                bold=bool(cur_combo),
            )
            pill_btn.pack(side="left", padx=(0, 6))
            self._themed_controls.append(pill_btn)

            clear_btn = self._ui["CozyCapsuleButton"](
                ctrl_col,
                text="×",
                command=lambda a=action: self.clear_hotkey_binding(a),
                palette=p,
                variant="secondary",
                parent_bg=p.card_bg,
                height=30,
                min_width=30,
                padx=8,
                font_size=10,
                bold=True,
            )
            clear_btn.pack(side="left")
            self._themed_controls.append(clear_btn)

            err_lbl = tk.Label(
                row_wrap,
                text="",
                bg=p.card_bg,
                fg=p.danger_fg,
                font=(p.font_family, 8),
                wraplength=500,
                justify="left",
                anchor="w",
            )
            self._hotkey_row_widgets[action] = {
                "pill": pill_btn,
                "clear": clear_btn,
                "error": err_lbl,
                "title": title_lbl,
                "desc": desc_lbl,
            }
            self._register_settings_row(
                "hud_overlay",
                f"hotkey_{action}",
                row_wrap,
                (title_key, desc_key),
                ("hotkey", "shortcut", "keybind", "phim tat", action),
                inner_tab="hotkeys",
            )

        tk.Frame(hk_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=(10, 8))
        footer = tk.Frame(hk_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x")
        self._hotkeys_status_lbl = tk.Label(
            footer,
            textvariable=self._hotkeys_status_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
            wraplength=360,
            justify="left",
        )
        self._hotkeys_status_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.hotkeys_reset_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("hotkeys.reset_defaults"),
            command=self.reset_hotkeys_to_defaults,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=30,
            min_width=136,
            padx=12,
            font_size=8,
        )
        self.hotkeys_reset_btn.pack(side="right")
        self._themed_controls.append(self.hotkeys_reset_btn)
        self._sync_hotkey_ui()

    def _init_global_hotkeys(self) -> None:
        if not self._enable_hotkeys:
            return
        if self._hotkey_manager is not None:
            self._hotkey_report = self._hotkey_manager.update(
                enabled=bool(self._hotkeys_enabled_var.get()),
                bindings=self._hotkey_bindings,
            )
            self._sync_hotkey_ui()
            return
        if self._injected_hotkey_manager is not None:
            self._hotkey_manager = self._injected_hotkey_manager
            self._hotkey_manager._on_trigger = self._on_global_hotkey_triggered
            self._hotkey_report = self._hotkey_manager.update(
                enabled=bool(self._hotkeys_enabled_var.get()),
                bindings=self._hotkey_bindings,
            )
        else:
            self._hotkey_manager = GlobalHotkeyManager(
                on_trigger=self._on_global_hotkey_triggered,
                enabled=bool(self._hotkeys_enabled_var.get()),
                bindings=self._hotkey_bindings,
            )
            self._hotkey_report = self._hotkey_manager.start()
        self._sync_hotkey_ui()

    def _on_global_hotkey_triggered(self, action: str) -> None:
        """Handle a Win32 ``WM_HOTKEY`` callback safely on the Tk UI thread."""
        def _run() -> None:
            if self._closed:
                return
            if action == HOTKEY_ACTION_TOGGLE_OVERLAY:
                try:
                    self._toggle_overlay_visibility_fn()
                except Exception:
                    pass
                self._status_bar_var.set(self._t("hotkeys.toast_toggle_overlay"))
            elif action == HOTKEY_ACTION_TOGGLE_STREAMER:
                new_val = not bool(self._streamer_mode_var.get())
                self._streamer_mode_var.set(new_val)
                self._on_streamer_mode_changed()
                self._status_bar_var.set(
                    self._t("hotkeys.toast_streamer_on" if new_val else "hotkeys.toast_streamer_off")
                )
            elif action == HOTKEY_ACTION_RESCAN_UID_LANG:
                self.trigger_uid_rescan()
                self._status_bar_var.set(self._t("hotkeys.toast_rescan"))

        self._dispatch_to_ui(_run)

    def _on_hotkeys_master_toggled(self) -> None:
        self._cancel_hotkey_recording()
        self._hotkey_inline_errors.clear()
        self._apply_and_persist_hotkeys()

    def _begin_hotkey_recording(self, action: str) -> None:
        if action not in HOTKEY_ACTIONS:
            return
        self._cancel_hotkey_recording()
        self._hotkey_recording_action = action
        self._hotkey_inline_errors.pop(action, None)
        self._sync_hotkey_ui()
        try:
            self.window.focus_force()
            self._hotkey_keypress_bind_id = self.window.bind("<KeyPress>", self._on_hotkey_keypress, add="+")
        except Exception:
            self._hotkey_keypress_bind_id = None

    def _cancel_hotkey_recording(self) -> None:
        self._hotkey_recording_action = None
        bid = getattr(self, "_hotkey_keypress_bind_id", None)
        if bid:
            try:
                self.window.unbind("<KeyPress>", bid)
            except Exception:
                pass
            self._hotkey_keypress_bind_id = None
        self._sync_hotkey_ui()

    def _on_hotkey_keypress(self, event=None) -> str | None:
        action = self._hotkey_recording_action
        if not action or event is None:
            return None
        combo, err = format_tk_keypress_to_combo(
            str(getattr(event, "keysym", "") or ""),
            int(getattr(event, "state", 0) or 0),
        )
        if err == "cancel":
            self._cancel_hotkey_recording()
            return "break"
        if err == "modifier_only":
            return "break"
        if err is not None or combo is None:
            err_key_map = {
                "require_modifier": "hotkeys.err_require_modifier",
                "altgr_conflict": "hotkeys.err_altgr_conflict",
                "shift_symbol_conflict": "hotkeys.err_shift_symbol_conflict",
            }
            self._hotkey_inline_errors[action] = self._t(err_key_map.get(err, "hotkeys.err_unsupported_key"))
            self._cancel_hotkey_recording()
            return "break"
        self.set_hotkey_binding(action, combo)
        return "break"

    def set_hotkey_binding(self, action: str, combo: str) -> bool:
        """Validate, assign, persist, and hot-apply a single hotkey binding."""
        if action not in HOTKEY_ACTIONS:
            return False
        self._hotkey_recording_action = None
        bid = getattr(self, "_hotkey_keypress_bind_id", None)
        if bid:
            try:
                self.window.unbind("<KeyPress>", bid)
            except Exception:
                pass
            self._hotkey_keypress_bind_id = None

        clean = str(combo or "").strip()
        if clean:
            parsed, err = parse_hotkey_combo(clean)
            if err is not None or parsed is None:
                err_key_map = {
                    "require_modifier": "hotkeys.err_require_modifier",
                    "altgr_conflict": "hotkeys.err_altgr_conflict",
                    "shift_symbol_conflict": "hotkeys.err_shift_symbol_conflict",
                }
                self._hotkey_inline_errors[action] = self._t(
                    err_key_map.get(err, "hotkeys.err_unsupported_key")
                )
                self._sync_hotkey_ui()
                return False
            candidate = dict(self._hotkey_bindings)
            candidate[action] = parsed.canonical
            dups = detect_duplicate_bindings(candidate)
            if action in dups:
                other = dups[action]
                other_lbl = self._t(f"hotkeys.action_{other}")
                self._hotkey_inline_errors[action] = self._t("hotkeys.err_duplicate", other=other_lbl)
                self._sync_hotkey_ui()
                return False
            self._hotkey_bindings[action] = parsed.canonical
        else:
            self._hotkey_bindings[action] = ""

        self._hotkey_inline_errors.pop(action, None)
        self._apply_and_persist_hotkeys()
        return True

    def clear_hotkey_binding(self, action: str) -> None:
        """Unbind (disable) an individual hotkey action."""
        if self.set_hotkey_binding(action, ""):
            msg = self._t("hotkeys.cleared_toast")
            self._hotkeys_status_var.set(msg)
            self._status_bar_var.set(msg)

    def reset_hotkeys_to_defaults(self) -> None:
        """Restore default global hotkeys (Ctrl+Shift+H / S / R) and hot-apply immediately."""
        self._cancel_hotkey_recording()
        self._hotkey_inline_errors.clear()
        self._hotkey_bindings = default_hotkey_bindings()
        self._hotkeys_enabled_var.set(True)
        self._apply_and_persist_hotkeys()
        self._hotkeys_status_var.set(self._t("hotkeys.reset_done"))
        self._status_bar_var.set(self._t("hotkeys.reset_done"))

    def _apply_and_persist_hotkeys(self) -> None:
        enabled = bool(self._hotkeys_enabled_var.get())
        if self._hotkey_manager is not None:
            self._hotkey_report = self._hotkey_manager.update(
                enabled=enabled,
                bindings=self._hotkey_bindings,
            )
        else:
            self._hotkey_report = HotkeyRegistrationReport(
                enabled=enabled,
                registered=dict(self._hotkey_bindings) if enabled else {},
                conflicts={},
            )
        self._persist_overlay_and_status_settings()
        self._sync_hotkey_ui()

    def _sync_hotkey_ui(self) -> None:
        rows = getattr(self, "_hotkey_row_widgets", {})
        if not rows:
            return
        enabled = bool(self._hotkeys_enabled_var.get())
        conflicts = getattr(self._hotkey_report, "conflicts", {}) or {}
        p = self._palette
        for action, widgets in rows.items():
            pill = widgets.get("pill")
            clear_btn = widgets.get("clear")
            err_lbl = widgets.get("error")
            title_lbl = widgets.get("title")
            combo = str(self._hotkey_bindings.get(action, "") or "").strip()
            is_rec = self._hotkey_recording_action == action
            try:
                if title_lbl is not None and title_lbl.winfo_exists():
                    title_lbl.configure(fg=p.fg if enabled else p.muted)
                if pill is not None and pill.winfo_exists():
                    if is_rec:
                        pill.configure(
                            text=self._t("hotkeys.recording_prompt"),
                            variant="primary",
                            bold=True,
                            state="normal",
                        )
                    else:
                        pill.configure(
                            text=combo or self._t("hotkeys.unbound"),
                            variant="secondary",
                            bold=bool(combo),
                            state="normal" if enabled else "disabled",
                        )
                if clear_btn is not None and clear_btn.winfo_exists():
                    clear_btn.configure(state=("normal" if (enabled and bool(combo)) else "disabled"))
                if err_lbl is not None and err_lbl.winfo_exists():
                    msg = self._hotkey_inline_errors.get(action, "")
                    if not msg and enabled and action in conflicts:
                        code = conflicts[action]
                        if code == "os_conflict":
                            msg = self._t("hotkeys.err_os_conflict", combo=combo)
                        elif code.startswith("duplicate:"):
                            other = code.split(":", 1)[1]
                            msg = self._t("hotkeys.err_duplicate", other=self._t(f"hotkeys.action_{other}"))
                        else:
                            msg = self._t("hotkeys.err_unsupported_key")
                    if msg:
                        err_lbl.configure(text=msg, fg=p.danger_fg)
                        if not err_lbl.winfo_manager():
                            err_lbl.pack(anchor="w", pady=(4, 0))
                    else:
                        err_lbl.configure(text="")
                        if err_lbl.winfo_manager():
                            err_lbl.pack_forget()
            except Exception:
                pass
        if not self._hotkeys_status_var.get().strip():
            self._hotkeys_status_var.set(
                self._t("hotkeys.status_enabled" if enabled else "hotkeys.status_disabled")
            )

    def _build_settings_farm_goal_panel(self) -> None:
        tk = self._tk
        p = self._palette
        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["farm_goal"] = panel

        # Card 1: Vertical 2-Circular-Icon Dock beside Status Bar (Speed top + Goal bottom)
        timer_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        timer_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(timer_card)

        rate_row = tk.Frame(timer_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        rate_row.pack(fill="x")
        self.farm_rate_toggle = self._ui["CozyToggleSwitch"](
            rate_row,
            variable=self._show_farm_rate_var,
            command=self._on_status_extras_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.farm_rate_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.farm_rate_toggle)
        tk.Label(
            rate_row,
            text=self._t("settings.show_farm_rate"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))
        self._register_settings_row(
            "farm_goal",
            "show_farm_rate",
            rate_row,
            ("settings.show_farm_rate", "settings.show_farm_rate_hint"),
            ("speed", "timer", "rate", "dock"),
        )

        tk.Frame(timer_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=8)

        goal_btn_row = tk.Frame(timer_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        goal_btn_row.pack(fill="x")
        self.farm_goal_btn_toggle = self._ui["CozyToggleSwitch"](
            goal_btn_row,
            variable=self._show_farm_goal_btn_var,
            command=self._on_status_extras_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.farm_goal_btn_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.farm_goal_btn_toggle)
        tk.Label(
            goal_btn_row,
            text=self._t("settings.show_farm_goal_button"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))
        self._register_settings_row(
            "farm_goal",
            "show_farm_goal_button",
            goal_btn_row,
            ("settings.show_farm_goal_button", "settings.show_farm_goal_button_hint"),
            ("goal", "button", "dock"),
        )

        tk.Frame(timer_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=8)

        side_row = tk.Frame(timer_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        side_row.pack(fill="x")
        self._farm_timer_side_display_to_code: dict[str, str] = {}
        self._farm_timer_side_code_to_display: dict[str, str] = {}
        for s_code in FARM_TIMER_SIDES:
            s_disp = self._t(f"settings.farm_timer_side_{s_code}")
            self._farm_timer_side_display_to_code[s_disp] = s_code
            self._farm_timer_side_code_to_display[s_code] = s_disp
        self._suppress_settings_events = True
        try:
            self._farm_timer_side_var.set(
                self._farm_timer_side_code_to_display.get(
                    self._farm_timer_side_code,
                    self._farm_timer_side_code_to_display[DEFAULT_FARM_TIMER_SIDE],
                )
            )
        finally:
            self._suppress_settings_events = False
        tk.Label(
            side_row,
            text=self._t("settings.farm_timer_side"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 9),
        ).pack(side="left", padx=(0, 8))
        self.farm_timer_side_combo = self._ui["CozyDropdown"](
            side_row,
            textvariable=self._farm_timer_side_var,
            values=tuple(self._farm_timer_side_display_to_code.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=155,
            height=32,
            on_select=self._on_farm_timer_side_changed,
        )
        self.farm_timer_side_combo.pack(side="right")
        self._themed_controls.append(self.farm_timer_side_combo)
        self._register_settings_row(
            "farm_goal",
            "farm_timer_side",
            side_row,
            ("settings.farm_timer_side", "settings.farm_timer_side_left", "settings.farm_timer_side_right"),
            ("side", "left", "right", "dock", "timer"),
        )

        # Card 2: Multi-Select Session Goals (3 independent rows: Fish / Shore / Insects)
        goal_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=14)
        goal_card.pack(fill="x")
        self._themed_cards.append(goal_card)

        goal_hdr = tk.Frame(goal_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        goal_hdr.pack(fill="x")
        tk.Label(
            goal_hdr,
            text=self._t("settings.session_goal_enabled"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w")

        tk.Frame(goal_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=10)

        self._farm_goal_entries = {}
        self._farm_goal_toggles = {}
        cat_rows = (
            ("fish", "fish", "fauna.fish"),
            ("shore_creatures", "shellfish", "fauna.shellfish"),
            ("insects", "insect", "fauna.insect"),
        )
        for idx, (cat_key, icon_key, label_key) in enumerate(cat_rows):
            if idx > 0:
                tk.Frame(goal_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=7)
            row = tk.Frame(goal_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            row.pack(fill="x", pady=2)

            left_box = tk.Frame(row, bg=p.card_bg, bd=0, highlightthickness=0)
            left_box.pack(side="left", fill="x", expand=True, padx=(0, 10))
            icon_photo = self._get_icon_photo(icon_key, 20)
            cat_lbl = tk.Label(
                left_box,
                text=self._t(label_key),
                image=icon_photo,
                compound="left" if icon_photo is not None else None,
                padx=6 if icon_photo is not None else 0,
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 10, "bold"),
            )
            cat_lbl._icon_photo = icon_photo
            cat_lbl.pack(side="left", anchor="w")

            right_box = tk.Frame(row, bg=p.card_bg, bd=0, highlightthickness=0)
            right_box.pack(side="right")

            tk.Label(
                right_box,
                text=self._t("settings.session_goal_target"),
                bg=p.card_bg,
                fg=p.muted,
                font=(p.font_family, 8),
            ).pack(side="left", padx=(0, 6))

            entry = self._ui["CozyEntry"](
                right_box,
                textvariable=self._farm_goal_target_vars[cat_key],
                palette=p,
                parent_bg=p.card_bg,
                width=8,
                height=30,
            )
            entry.configure(width=86)
            entry.pack(side="left", padx=(0, 12))
            entry.entry.bind("<Return>", lambda _e, c=cat_key: self._on_farm_goal_target_commit(c))
            entry.entry.bind("<FocusOut>", lambda _e, c=cat_key: self._on_farm_goal_target_commit(c))
            self._farm_goal_entries[cat_key] = entry
            self._themed_controls.append(entry)

            toggle = self._ui["CozyToggleSwitch"](
                right_box,
                variable=self._farm_goal_enabled_vars[cat_key],
                command=self._on_farm_goal_changed,
                palette=p,
                parent_bg=p.card_bg,
                on_text=self._t("settings.toggle_on"),
                off_text=self._t("settings.toggle_off"),
            )
            toggle.pack(side="left", anchor="center")
            self._farm_goal_toggles[cat_key] = toggle
            self._themed_controls.append(toggle)
            self._register_settings_row(
                "farm_goal",
                f"goal_{cat_key}",
                row,
                (label_key, "settings.session_goal_enabled", "settings.session_goal_hint", "settings.session_goal_target"),
                ("goal", "target", cat_key, "fish" if cat_key == "fish" else ("shellfish" if cat_key == "shore_creatures" else "insect")),
            )

        footer = tk.Frame(goal_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x", pady=(10, 0))
        self.goal_apply_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.session_goal_apply"),
            command=self._on_farm_goal_apply_all,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=30,
            min_width=88,
            padx=14,
        )
        self.goal_apply_btn.pack(side="right")
        self._themed_controls.append(self.goal_apply_btn)

    def _on_row3_grid_configure(self, event=None) -> None:
        w = int(getattr(event, "width", 0) or (
            self._row3_grid_host.winfo_width() if hasattr(self, "_row3_grid_host") else 0
        ))
        if w > 1:
            self._reflow_row3_grid(avail_w=w)

    def _reflow_row3_grid(self, *, avail_w: int | None = None) -> None:
        if not hasattr(self, "_row3_grid_host") or not self._gather_pills:
            return
        grid = self._row3_grid_host
        if avail_w is None or avail_w <= 1:
            actual = int(grid.winfo_width())
            if actual > 1:
                avail_w = actual
            else:
                win_w = int(self.window.winfo_width())
                if win_w <= 1:
                    win_w = getattr(self, "_init_w", 960)
                avail_w = max(360, win_w - 300)
        if avail_w >= 610:
            cols = 5
        elif avail_w >= 480:
            cols = 4
        elif avail_w >= 350:
            cols = 3
        else:
            cols = 2
        if cols == self._row3_grid_cols:
            return
        self._row3_grid_cols = cols
        for c in range(5):
            grid.columnconfigure(c, weight=1 if c < cols else 0, uniform="gcol" if c < cols else "")
        for idx, cat in enumerate(STATUS_GATHER_CATEGORY_KEYS):
            pill = self._gather_pills.get(cat)
            if pill is not None:
                pill.grid_forget()
                pill.grid(row=idx // cols, column=idx % cols, sticky="ew", padx=4, pady=5)

    def _build_settings_lang_packs_panel(self) -> None:
        tk = self._tk
        p = self._palette
        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["lang_packs"] = panel

        # Summary & Storage Card
        summary_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        summary_card.pack(fill="x", pady=(0, 10))
        self._themed_cards.append(summary_card)

        hdr = tk.Frame(summary_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        hdr.pack(fill="x")
        hdr_left = tk.Frame(hdr, bg=p.card_bg, bd=0, highlightthickness=0)
        hdr_left.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            hdr_left,
            text=self._t("lang_packs.manager_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            hdr_left,
            text=self._t("lang_packs.manager_subtitle"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=420,
            justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        self.lang_packs_refresh_btn = self._ui["CozyCapsuleButton"](
            hdr,
            text=f"↻  {self._t('lang_packs.refresh_btn')}",
            command=self.refresh_lang_pack_manifest_async,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=30,
            min_width=102,
            padx=12,
            font_size=8,
        )
        self.lang_packs_refresh_btn.pack(side="right", anchor="n")
        self._themed_controls.append(self.lang_packs_refresh_btn)

        meta_row = tk.Frame(summary_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        meta_row.pack(fill="x", pady=(10, 0))
        self._lang_packs_storage_badge = tk.Label(
            meta_row,
            textvariable=self._lang_packs_storage_var,
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 8, "bold"),
            padx=10,
            pady=4,
        )
        self._lang_packs_storage_badge.pack(side="left")
        self._lang_packs_status_lbl = tk.Label(
            meta_row,
            textvariable=self._lang_packs_status_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
            wraplength=360,
            justify="left",
        )
        self._lang_packs_status_lbl.pack(side="left", padx=(10, 0), fill="x", expand=True)

        # Dynamic list container (Built-in / Installed / Available)
        self._lang_packs_lists_host = tk.Frame(panel, bg=p.window_bg, bd=0, highlightthickness=0)
        self._lang_packs_lists_host.pack(fill="x")
        self._refresh_lang_packs_panel()

    def _render_lang_flag_photo(self, code: str, *, dimmed: bool = False):
        if not pil_available():
            return None
        try:
            from PIL import Image, ImageEnhance, ImageTk

            img = render_language_flag_icon(code, width=22, height=15, is_dark=bool(self._palette.is_dark))
            if img is None:
                return None
            if dimmed:
                rgba = img.convert("RGBA")
                rgb = ImageEnhance.Color(rgba.convert("RGB")).enhance(0.55)
                r, g, b = rgb.split()
                a = rgba.split()[3].point(lambda v: int(v * 0.72))
                img = Image.merge("RGBA", (r, g, b, a))
            photo = ImageTk.PhotoImage(img, master=self.window)
            self._lang_pack_flag_refs.append(photo)
            return photo
        except Exception:
            return None

    def _refresh_lang_packs_panel(self) -> None:
        host = getattr(self, "_lang_packs_lists_host", None)
        if host is None:
            return
        try:
            if not host.winfo_exists():
                return
        except Exception:
            return
        tk = self._tk
        p = self._palette

        for child in list(host.winfo_children()):
            child.destroy()
        self._themed_cards = [
            c for c in self._themed_cards
            if c is not None and hasattr(c, "winfo_exists") and c.winfo_exists()
        ]
        self._lang_pack_row_widgets = {}
        self._lang_pack_flag_refs = []

        total_bytes = total_installed_disk_bytes(self.data_dir)
        self._lang_packs_storage_var.set(
            self._t("lang_packs.storage_used", size=format_pack_size(total_bytes))
        )

        statuses = list_all_language_statuses(data_dir=self.data_dir, manifest=self._lang_pack_manifest)
        builtin_items = [s for s in statuses if s.builtin]
        installed_items = [s for s in statuses if not s.builtin and s.installed]
        available_items = [s for s in statuses if not s.builtin and not s.installed]

        # 1. Built-in card (vi, en — no Delete button)
        bi_card = self._ui["RoundedCard"](host, palette=p, parent_bg=p.window_bg, padx=16, pady=10)
        bi_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(bi_card)
        tk.Label(
            bi_card.body,
            text=self._t("lang_packs.section_builtin"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 6))
        for idx, st in enumerate(builtin_items):
            if idx > 0:
                tk.Frame(bi_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=4)
            row = tk.Frame(bi_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            row.pack(fill="x")
            flag = self._render_lang_flag_photo(st.code, dimmed=False)
            left = tk.Frame(row, bg=p.card_bg, bd=0, highlightthickness=0)
            left.pack(side="left", fill="x", expand=True)
            lbl_kw = {"image": flag, "compound": "left"} if flag is not None else {}
            tk.Label(
                left,
                text=f"  {st.native_name}" if flag is not None else st.native_name,
                bg=p.card_bg,
                fg=p.fg,
                font=(p.font_family, 10, "bold"),
                anchor="w",
                **lbl_kw,
            ).pack(side="left")
            if st.code == self.language or (self.game_language != GAME_LANGUAGE_AUTO and st.code == self.game_language):
                tk.Label(
                    left,
                    text=self._t("lang_packs.badge_active"),
                    bg=p.status_green_bg,
                    fg=p.status_green_fg,
                    font=(p.font_family, 7, "bold"),
                    padx=7,
                    pady=2,
                ).pack(side="left", padx=(8, 0))
            tk.Label(
                row,
                text=self._t("lang_packs.badge_builtin"),
                bg=p.badge_bg,
                fg=p.badge_fg,
                font=(p.font_family, 8, "bold"),
                padx=10,
                pady=3,
            ).pack(side="right")

        # 2. Installed card (with exact disk usage + Delete button)
        inst_card = self._ui["RoundedCard"](host, palette=p, parent_bg=p.window_bg, padx=16, pady=10)
        inst_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(inst_card)
        tk.Label(
            inst_card.body,
            text=f"{self._t('lang_packs.section_installed')} ({len(installed_items)})",
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 6))
        if not installed_items:
            tk.Label(
                inst_card.body,
                text=self._t("lang_packs.none_installed"),
                bg=p.card_bg,
                fg=p.muted,
                font=(p.font_family, 9),
                anchor="w",
            ).pack(anchor="w")
        else:
            for idx, st in enumerate(installed_items):
                if idx > 0:
                    tk.Frame(inst_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=4)
                row = tk.Frame(inst_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
                row.pack(fill="x")
                flag = self._render_lang_flag_photo(st.code, dimmed=False)
                left = tk.Frame(row, bg=p.card_bg, bd=0, highlightthickness=0)
                left.pack(side="left", fill="x", expand=True, padx=(0, 10))
                top_line = tk.Frame(left, bg=p.card_bg, bd=0, highlightthickness=0)
                top_line.pack(anchor="w", fill="x")
                lbl_kw = {"image": flag, "compound": "left"} if flag is not None else {}
                tk.Label(
                    top_line,
                    text=f"  {st.native_name}" if flag is not None else st.native_name,
                    bg=p.card_bg,
                    fg=p.fg,
                    font=(p.font_family, 10, "bold"),
                    anchor="w",
                    **lbl_kw,
                ).pack(side="left")
                is_active = (
                    st.code == self.language
                    or (self.game_language != GAME_LANGUAGE_AUTO and st.code == self.game_language)
                )
                if is_active:
                    tk.Label(
                        top_line,
                        text=self._t("lang_packs.badge_active"),
                        bg=p.status_green_bg,
                        fg=p.status_green_fg,
                        font=(p.font_family, 7, "bold"),
                        padx=7,
                        pady=2,
                    ).pack(side="left", padx=(8, 0))
                size_note = format_pack_size(st.installed_bytes)
                if st.shared_packs:
                    size_note = f"{size_note} · {self._t('lang_packs.shared_assets_note')}"
                tk.Label(
                    left,
                    text=size_note,
                    bg=p.card_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                    anchor="w",
                ).pack(anchor="w", pady=(2, 0))

                del_btn = self._ui["CozyCapsuleButton"](
                    row,
                    text=self._t("lang_packs.delete_btn"),
                    command=lambda c=st.code: self.delete_lang_pack_from_ui(c),
                    palette=p,
                    variant="danger",
                    parent_bg=p.card_bg,
                    height=28,
                    min_width=78,
                    padx=12,
                    font_size=8,
                    state="disabled" if self._lang_pack_dl_in_progress else "normal",
                )
                del_btn.pack(side="right", anchor="center")
                self._lang_pack_row_widgets[st.code] = {"delete_btn": del_btn}

        # 3. Available to Download card (with download size, Download button, and inline Progress Bar)
        avail_card = self._ui["RoundedCard"](host, palette=p, parent_bg=p.window_bg, padx=16, pady=10)
        avail_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(avail_card)
        tk.Label(
            avail_card.body,
            text=f"{self._t('lang_packs.section_available')} ({len(available_items)})",
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 6))
        if not available_items:
            tk.Label(
                avail_card.body,
                text=self._t("lang_packs.all_installed"),
                bg=p.card_bg,
                fg=p.muted,
                font=(p.font_family, 9),
                anchor="w",
            ).pack(anchor="w")
        else:
            for idx, st in enumerate(available_items):
                if idx > 0:
                    tk.Frame(avail_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=6)
                item_wrap = tk.Frame(avail_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
                item_wrap.pack(fill="x")
                row = tk.Frame(item_wrap, bg=p.card_bg, bd=0, highlightthickness=0)
                row.pack(fill="x")
                flag = self._render_lang_flag_photo(st.code, dimmed=True)
                left = tk.Frame(row, bg=p.card_bg, bd=0, highlightthickness=0)
                left.pack(side="left", fill="x", expand=True, padx=(0, 10))
                lbl_kw = {"image": flag, "compound": "left"} if flag is not None else {}
                tk.Label(
                    left,
                    text=f"  {st.native_name}" if flag is not None else st.native_name,
                    bg=p.card_bg,
                    fg=p.fg_secondary,
                    font=(p.font_family, 10),
                    anchor="w",
                    **lbl_kw,
                ).pack(anchor="w")
                tk.Label(
                    left,
                    text=self._t("lang_packs.download_size_hint", size=format_pack_size(st.download_bytes)),
                    bg=p.card_bg,
                    fg=p.muted,
                    font=(p.font_family, 8),
                    anchor="w",
                ).pack(anchor="w", pady=(1, 0))

                is_this_downloading = self._lang_pack_dl_in_progress and self._lang_pack_dl_code == st.code
                dl_btn = self._ui["CozyCapsuleButton"](
                    row,
                    text=f"↓  {self._t('lang_packs.download_btn')}",
                    command=lambda c=st.code: self.start_lang_pack_download(c, target_slot="manager"),
                    palette=p,
                    variant="secondary",
                    parent_bg=p.card_bg,
                    height=28,
                    min_width=96,
                    padx=12,
                    font_size=8,
                    state="disabled" if self._lang_pack_dl_in_progress else "normal",
                )
                if not is_this_downloading:
                    dl_btn.pack(side="right", anchor="center")

                # Per-row inline progress box (packed when this language is downloading)
                prog_box = tk.Frame(
                    item_wrap, bg=p.card_alt, bd=0, highlightthickness=1, highlightbackground=p.card_border,
                )
                p_inner = tk.Frame(prog_box, bg=p.card_alt, padx=10, pady=7)
                p_inner.pack(fill="x")
                p_top = tk.Frame(p_inner, bg=p.card_alt)
                p_top.pack(fill="x", pady=(0, 4))
                p_status = tk.Label(
                    p_top,
                    textvariable=self._lang_dl_status_var,
                    bg=p.card_alt,
                    fg=p.fg,
                    font=(p.font_family, 8, "bold"),
                    anchor="w",
                )
                p_status.pack(side="left", fill="x", expand=True)
                p_cancel = self._ui["CozyCapsuleButton"](
                    p_top,
                    text=self._t("lang_packs.cancel_btn"),
                    command=self.cancel_lang_pack_download,
                    palette=p,
                    variant="secondary",
                    parent_bg=p.card_alt,
                    height=22,
                    min_width=60,
                    padx=8,
                    font_size=8,
                )
                p_cancel.pack(side="right", padx=(8, 0))
                p_bar = self._ui["CozyProgressBar"](p_inner, palette=p, parent_bg=p.card_alt, height=10)
                p_bar.pack(fill="x", pady=(0, 3))
                p_meta = tk.Label(
                    p_inner,
                    textvariable=self._lang_dl_meta_var,
                    bg=p.card_alt,
                    fg=p.muted,
                    font=(p.font_family, 8),
                    anchor="w",
                )
                p_meta.pack(anchor="w")

                # Per-row inline error + Retry
                err_box = tk.Frame(item_wrap, bg=p.card_bg, bd=0, highlightthickness=0)
                tk.Label(
                    err_box,
                    textvariable=self._lang_dl_error_var,
                    bg=p.card_bg,
                    fg=p.danger_fg,
                    font=(p.font_family, 8),
                    wraplength=380,
                    justify="left",
                    anchor="w",
                ).pack(side="left", fill="x", expand=True)
                retry_btn = self._ui["CozyCapsuleButton"](
                    err_box,
                    text=self._t("lang_packs.retry_btn"),
                    command=lambda c=st.code: self.start_lang_pack_download(c, target_slot="manager"),
                    palette=p,
                    variant="secondary",
                    parent_bg=p.card_bg,
                    height=24,
                    min_width=70,
                    padx=8,
                    font_size=8,
                )
                retry_btn.pack(side="right", padx=(8, 0))

                if is_this_downloading:
                    prog_box.pack(fill="x", pady=(6, 2))
                    p_bar.set_progress(
                        max(0.0, min(1.0, self._lang_pack_dl_pct / 100.0)),
                        indeterminate=self._lang_pack_dl_phase in ("verifying", "installing"),
                    )
                elif self._lang_pack_dl_error and self._lang_pack_dl_retry_code == st.code:
                    err_box.pack(fill="x", pady=(4, 0))

                self._lang_pack_row_widgets[st.code] = {
                    "download_btn": dl_btn,
                    "progress_box": prog_box,
                    "progress_bar": p_bar,
                    "error_box": err_box,
                }

        try:
            self._refresh_settings_scrollregion(reset_top=False)
        except Exception:
            pass

    def _compute_lang_dropdown_meta(
        self,
        display_to_code: Mapping[str, str],
    ) -> tuple[dict[str, bool], dict[str, str]]:
        dimmed: dict[str, bool] = {}
        hints: dict[str, str] = {}
        for disp, code in display_to_code.items():
            if code == GAME_LANGUAGE_AUTO:
                dimmed[disp] = False
                continue
            st = get_language_pack_status(code, data_dir=self.data_dir, manifest=self._lang_pack_manifest)
            if not st.installed:
                dimmed[disp] = True
                hints[disp] = f"~{format_pack_size(st.download_bytes)}"
            else:
                dimmed[disp] = False
        return dimmed, hints

    def _refresh_language_dropdowns_meta(self) -> None:
        if hasattr(self, "language_combo") and hasattr(self, "_lang_display_to_code"):
            d, h = self._compute_lang_dropdown_meta(self._lang_display_to_code)
            try:
                self.language_combo.configure(option_dimmed=d, option_right_hints=h)
            except Exception:
                pass
        if hasattr(self, "game_language_combo") and hasattr(self, "_game_lang_display_to_code"):
            d, h = self._compute_lang_dropdown_meta(self._game_lang_display_to_code)
            try:
                self.game_language_combo.configure(option_dimmed=d, option_right_hints=h)
            except Exception:
                pass

    def _sync_general_lang_dl_visibility(self) -> None:
        dl_box = getattr(self, "_general_lang_dl_box", None)
        err_box = getattr(self, "_general_lang_dl_err_box", None)
        anchor = getattr(self, "_general_lang_hint_anchor", None)
        if dl_box is None or err_box is None or anchor is None:
            return
        try:
            show_dl = bool(self._lang_pack_dl_in_progress)
            if show_dl:
                if not dl_box.winfo_manager():
                    dl_box.pack(fill="x", pady=(6, 4), before=anchor)
                if err_box.winfo_manager():
                    err_box.pack_forget()
                bar = getattr(self, "_general_lang_dl_bar", None)
                if bar is not None:
                    bar.set_progress(
                        max(0.0, min(1.0, self._lang_pack_dl_pct / 100.0)),
                        indeterminate=self._lang_pack_dl_phase in ("verifying", "installing"),
                    )
            else:
                if dl_box.winfo_manager():
                    dl_box.pack_forget()
                if self._lang_pack_dl_error:
                    if not err_box.winfo_manager():
                        err_box.pack(fill="x", pady=(4, 2), before=anchor)
                elif err_box.winfo_manager():
                    err_box.pack_forget()
        except Exception:
            pass

    def _on_uninstalled_dropdown_lang_clicked(self, display_val: str, *, slot: str) -> None:
        if slot == "ui":
            info = self._lang_display_to_info.get(display_val)
            if info is None:
                return
            self.start_lang_pack_download(info.code, target_slot="ui")
        else:
            code = self._game_lang_display_to_code.get(display_val)
            if not code or code == GAME_LANGUAGE_AUTO:
                return
            self.start_lang_pack_download(code, target_slot="game")

    def _build_lang_autoprompt_banner(self) -> None:
        """Build the non-intrusive dismissible banner for detected uninstalled game languages."""
        host = getattr(self, "_lang_autoprompt_host", None)
        if host is None:
            return
        tk = self._tk
        p = self._palette
        for child in list(host.winfo_children()):
            child.destroy()

        card = self._ui["RoundedCard"](host, palette=p, parent_bg=p.window_bg, radius=12, padx=14, pady=9)
        card.pack(fill="x", padx=18, pady=(10, 0))
        self._themed_cards.append(card)
        self._autoprompt_card = card

        top_row = tk.Frame(card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        top_row.pack(fill="x")
        self._autoprompt_top_row = top_row

        self._autoprompt_flag_photo = None
        self._autoprompt_badge = tk.Label(
            top_row,
            text="",
            bg=p.card_bg,
            fg=p.badge_fg,
            font=(p.font_family, 9, "bold"),
            bd=0,
            highlightthickness=0,
        )
        self._autoprompt_badge.pack(side="left", padx=(0, 10), anchor="center")

        self._autoprompt_msg_var = tk.StringVar(value="")
        self._autoprompt_msg_lbl = tk.Label(
            top_row,
            textvariable=self._autoprompt_msg_var,
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 9, "bold"),
            anchor="w",
            justify="left",
            wraplength=420,
        )
        self._autoprompt_msg_lbl.pack(side="left", fill="x", expand=True, padx=(0, 10))

        self._autoprompt_later_btn = self._ui["CozyCapsuleButton"](
            top_row,
            text=self._t("lang_packs.autoprompt_later_btn"),
            command=self.dismiss_detected_language_prompt,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=28,
            min_width=76,
            padx=12,
            font_size=8,
        )
        self._autoprompt_later_btn.pack(side="right", anchor="center")
        self._themed_controls.append(self._autoprompt_later_btn)

        self._autoprompt_download_btn = self._ui["CozyCapsuleButton"](
            top_row,
            text=self._t("lang_packs.autoprompt_download_btn", size=""),
            command=self.accept_detected_language_prompt,
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=28,
            min_width=142,
            padx=12,
            font_size=8,
            bold=True,
        )
        self._autoprompt_download_btn.pack(side="right", padx=(0, 6), anchor="center")
        self._themed_controls.append(self._autoprompt_download_btn)

        # Inline progress sub-row shown when downloading from the auto-prompt banner
        prog_box = tk.Frame(card.body, bg=p.card_alt, bd=0, highlightthickness=1, highlightbackground=p.card_border)
        p_in = tk.Frame(prog_box, bg=p.card_alt, padx=10, pady=7)
        p_in.pack(fill="x")
        p_hdr = tk.Frame(p_in, bg=p.card_alt)
        p_hdr.pack(fill="x", pady=(0, 4))
        tk.Label(
            p_hdr,
            textvariable=self._lang_dl_status_var,
            bg=p.card_alt,
            fg=p.fg,
            font=(p.font_family, 8, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        cancel_btn = self._ui["CozyCapsuleButton"](
            p_hdr,
            text=self._t("lang_packs.cancel_btn"),
            command=self.cancel_lang_pack_download,
            palette=p,
            variant="secondary",
            parent_bg=p.card_alt,
            height=22,
            min_width=58,
            padx=8,
            font_size=8,
        )
        cancel_btn.pack(side="right", padx=(8, 0))
        self._themed_controls.append(cancel_btn)
        self._autoprompt_progress_bar = self._ui["CozyProgressBar"](p_in, palette=p, parent_bg=p.card_alt, height=10)
        self._autoprompt_progress_bar.pack(fill="x", pady=(0, 3))
        tk.Label(
            p_in,
            textvariable=self._lang_dl_meta_var,
            bg=p.card_alt,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
        ).pack(anchor="w")
        self._autoprompt_progress_box = prog_box
        self._sync_autoprompt_banner()

    def _sync_autoprompt_banner(self) -> None:
        host = getattr(self, "_lang_autoprompt_host", None)
        if host is None:
            return
        try:
            if not host.winfo_exists():
                return
        except Exception:
            return
        code = self._lang_autoprompt_code
        if not code or is_language_installed(code, data_dir=self.data_dir, manifest=self._lang_pack_manifest):
            self._lang_autoprompt_code = None
            if host.winfo_manager():
                host.pack_forget()
            return

        info = get_locale_info(code)
        status = get_language_pack_status(code, data_dir=self.data_dir, manifest=self._lang_pack_manifest)
        size_txt = format_pack_size(status.download_bytes)
        flag_photo = self._render_lang_flag_photo(code, dimmed=False)
        if flag_photo is not None:
            self._autoprompt_flag_photo = flag_photo
            try:
                self._autoprompt_badge.configure(image=flag_photo, text="", bg=self._palette.card_bg, padx=0, pady=0)
            except Exception:
                pass
        else:
            try:
                self._autoprompt_badge.configure(
                    image="",
                    text=code.upper(),
                    bg=self._palette.badge_bg,
                    fg=self._palette.badge_fg,
                    padx=7,
                    pady=3,
                )
            except Exception:
                pass
        self._autoprompt_msg_var.set(
            self._t("lang_packs.autoprompt_banner", language=info.native_name, size=size_txt)
        )
        is_dl = self._lang_pack_dl_in_progress and self._lang_pack_dl_code == code
        try:
            self._autoprompt_download_btn.configure(
                text=self._t("lang_packs.autoprompt_download_btn", size=size_txt),
                state="disabled" if self._lang_pack_dl_in_progress else "normal",
            )
            self._autoprompt_later_btn.configure(
                state="disabled" if is_dl else "normal",
            )
        except Exception:
            pass
        pbox = getattr(self, "_autoprompt_progress_box", None)
        if pbox is not None:
            if is_dl:
                if not pbox.winfo_manager():
                    pbox.pack(fill="x", pady=(8, 0))
            elif pbox.winfo_manager():
                pbox.pack_forget()
        if not host.winfo_manager():
            try:
                host.pack(side="top", fill="x", before=self._container)
            except Exception:
                host.pack(side="top", fill="x")

    def evaluate_detected_game_language_prompt(self, detected_code: str | None = None) -> bool:
        """Evaluate 1-shot detected game language and prompt download if uninstalled.

        Returns True when the auto-prompt banner is active for an uninstalled language.
        Rate-limits gentle tray notification to at most once per language per session.
        """
        raw = detected_code if detected_code is not None else getattr(self, "_detected_game_language", None)
        norm = normalize_language(raw, default="") if raw else ""
        if not norm or norm not in DOWNLOADABLE_LANGUAGES:
            if self._lang_autoprompt_code is not None and not self._lang_pack_dl_in_progress:
                self._lang_autoprompt_code = None
                self._sync_autoprompt_banner()
            return False
        if is_language_installed(norm, data_dir=self.data_dir, manifest=self._lang_pack_manifest):
            if self._lang_autoprompt_code == norm:
                self._lang_autoprompt_code = None
                self._sync_autoprompt_banner()
            return False
        if norm in self._lang_autoprompt_dismissed:
            return False

        self._lang_autoprompt_code = norm
        self._sync_autoprompt_banner()

        # If ManagerWindow is hidden in tray, emit at most 1 gentle notification per language per session
        if (
            self._hidden_to_tray
            and norm not in self._lang_autoprompt_tray_notified
            and self.tray is not None
            and hasattr(self.tray, "show_balloon")
        ):
            self._lang_autoprompt_tray_notified.add(norm)
            info = get_locale_info(norm)
            status = get_language_pack_status(norm, data_dir=self.data_dir, manifest=self._lang_pack_manifest)
            try:
                self.tray.show_balloon(
                    self._t("lang_packs.autoprompt_tray_title"),
                    self._t(
                        "lang_packs.autoprompt_tray_body",
                        language=info.native_name,
                        size=format_pack_size(status.download_bytes),
                    ),
                    silent=True,
                )
            except Exception:
                pass
        return True

    def accept_detected_language_prompt(self) -> bool:
        """Start downloading the detected uninstalled game language pack and switch game_language on finish."""
        code = self._lang_autoprompt_code
        if not code or self._lang_pack_dl_in_progress:
            return False
        self.start_lang_pack_download(code, target_slot="game")
        self._sync_autoprompt_banner()
        return True

    def dismiss_detected_language_prompt(self) -> None:
        """Dismiss the auto-prompt banner for the detected language in the current session."""
        code = self._lang_autoprompt_code
        if code:
            self._lang_autoprompt_dismissed.add(code)
        self._lang_autoprompt_code = None
        self._sync_autoprompt_banner()

    def start_lang_pack_download(self, code: str, *, target_slot: str = "manager") -> None:
        """Start an async, SHA-256-verified on-demand language pack download with inline progress."""
        if self._lang_pack_dl_in_progress:
            return
        norm = normalize_language(code, default="")
        if not norm:
            return
        info = get_locale_info(norm)
        self._lang_pack_dl_in_progress = True
        self._lang_pack_dl_code = norm
        self._lang_pack_dl_target_slot = target_slot
        self._lang_pack_dl_cancel_event = threading.Event()
        self._lang_pack_dl_error = ""
        self._lang_pack_dl_retry_code = None
        self._lang_pack_dl_retry_slot = None
        self._lang_pack_dl_phase = "downloading"
        self._lang_pack_dl_pct = 0.0
        self._lang_pack_dl_downloaded = 0
        self._lang_pack_dl_total = 0
        self._lang_dl_status_var.set(self._t("lang_packs.phase_downloading", language=info.native_name))
        self._lang_dl_meta_var.set("0%")
        self._lang_dl_error_var.set("")
        self._sync_general_lang_dl_visibility()
        self._sync_autoprompt_banner()
        self._refresh_lang_packs_panel()

        cancel_ev = self._lang_pack_dl_cancel_event

        def _apply_progress(
            phase: str,
            downloaded: int,
            total: int,
            pct: float,
            detail: DownloadProgress | None = None,
        ) -> None:
            def _ui_tick() -> None:
                if self._closed:
                    return
                self._lang_pack_dl_phase = phase
                self._lang_pack_dl_downloaded = downloaded
                self._lang_pack_dl_total = total
                self._lang_pack_dl_pct = pct
                if detail is not None and detail.stage == "retrying":
                    status_txt = self._t(
                        "lang_packs.phase_retrying",
                        language=info.native_name,
                        attempt=detail.attempt,
                        max_attempts=detail.max_attempts,
                    )
                else:
                    phase_key = {
                        "downloading": "lang_packs.phase_downloading",
                        "retrying": "lang_packs.phase_retrying",
                        "verifying": "lang_packs.phase_verifying",
                        "extracting": "lang_packs.phase_extracting",
                        "installing": "lang_packs.phase_installing",
                        "done": "lang_packs.phase_done",
                    }.get(phase, "lang_packs.phase_downloading")
                    status_txt = self._t(
                        phase_key,
                        language=info.native_name,
                        attempt=(detail.attempt if detail is not None else 1),
                        max_attempts=(detail.max_attempts if detail is not None else 3),
                    )
                self._lang_dl_status_var.set(status_txt)
                if detail is not None:
                    meta_txt = format_download_progress_meta(detail)
                    if detail.stage == "retrying":
                        meta_txt = f"{meta_txt} · {self._t('lang_packs.retry_badge', attempt=detail.attempt, max_attempts=detail.max_attempts)}"
                    self._lang_dl_meta_var.set(meta_txt)
                elif total > 0:
                    self._lang_dl_meta_var.set(
                        f"{int(round(pct))}% · {format_pack_size(downloaded)} / {format_pack_size(total)}"
                    )
                else:
                    self._lang_dl_meta_var.set(f"{int(round(pct))}%")
                indet = phase in ("verifying", "extracting", "installing", "retrying")
                frac = max(0.0, min(1.0, pct / 100.0))
                for bar in (
                    getattr(self, "_general_lang_dl_bar", None),
                    getattr(self, "_autoprompt_progress_bar", None),
                ):
                    if bar is not None:
                        try:
                            bar.set_progress(frac, indeterminate=indet)
                        except Exception:
                            pass
                row_w = self._lang_pack_row_widgets.get(norm)
                if row_w and row_w.get("progress_bar") is not None:
                    try:
                        row_w["progress_bar"].set_progress(frac, indeterminate=indet)
                    except Exception:
                        pass

            self._dispatch_to_ui(_ui_tick)

        def _on_progress(phase: str, downloaded: int, total: int, pct: float) -> None:
            _apply_progress(phase, downloaded, total, pct, detail=None)

        def _on_progress_detail(detail: DownloadProgress) -> None:
            _apply_progress(
                detail.stage,
                detail.bytes_downloaded,
                detail.total_bytes,
                detail.percent,
                detail=detail,
            )

        def _worker() -> None:
            err_msg: str | None = None
            cancelled = False

            def _finish() -> None:
                self._lang_pack_dl_in_progress = False
                self._lang_pack_dl_cancel_event = None
                self._lang_pack_dl_code = None
                if self._closed:
                    return
                if cancelled:
                    self._lang_pack_dl_error = self._t("lang_packs.error_cancelled")
                    self._lang_pack_dl_retry_code = norm
                    self._lang_pack_dl_retry_slot = target_slot
                    self._lang_dl_error_var.set(self._lang_pack_dl_error)
                    self._lang_packs_status_var.set(self._lang_pack_dl_error)
                    self._status_bar_var.set(self._lang_pack_dl_error)
                    self._sync_general_lang_dl_visibility()
                    self._sync_autoprompt_banner()
                    self._refresh_language_dropdowns_meta()
                    self._refresh_lang_packs_panel()
                    return
                if err_msg is not None:
                    self._lang_pack_dl_error = err_msg
                    self._lang_pack_dl_retry_code = norm
                    self._lang_pack_dl_retry_slot = target_slot
                    self._lang_dl_error_var.set(err_msg)
                    self._lang_packs_status_var.set(err_msg)
                    self._status_bar_var.set(err_msg)
                    self._sync_general_lang_dl_visibility()
                    self._sync_autoprompt_banner()
                    self._refresh_language_dropdowns_meta()
                    self._refresh_lang_packs_panel()
                    return

                # Success: reload cached manifest if updated, hot-register font, update dropdowns, live-switch language if requested
                self._lang_pack_dl_error = ""
                self._lang_dl_error_var.set("")
                try:
                    refreshed_mf = load_lang_packs_manifest(app_root=self.app_root, data_dir=self.data_dir)
                    if isinstance(refreshed_mf, dict) and refreshed_mf.get("packs"):
                        self._lang_pack_manifest = refreshed_mf
                except Exception:
                    pass
                try:
                    register_private_font(self._asset_root, locale=norm, data_dir=self.data_dir)
                except Exception:
                    pass
                self._sync_general_lang_dl_visibility()
                self._sync_autoprompt_banner()
                self._refresh_language_dropdowns_meta()
                installed_msg = self._t("lang_packs.installed_toast", language=info.native_name)
                self._lang_packs_status_var.set(installed_msg)

                if target_slot == "ui":
                    self.language = norm
                    self._hist_group_var.set("")
                    self._hist_tier_var.set("")
                    self._persist_overlay_and_status_settings()
                    self._rebuild_preserving_state()
                    self._lang_packs_status_var.set(
                        self._t("lang_packs.installed_toast", language=info.native_name)
                    )
                elif target_slot == "game":
                    self.game_language = norm
                    self._suppress_settings_events = True
                    try:
                        disp = self._game_lang_code_to_display.get(norm)
                        if disp:
                            self._game_lang_choice_var.set(disp)
                    finally:
                        self._suppress_settings_events = False
                    self._persist_overlay_and_status_settings()
                    self._refresh_lang_packs_panel()
                elif target_slot == "migration":
                    need_rebuild = False
                    if self._pending_migration_ui_language == norm:
                        self.language = norm
                        self._pending_migration_ui_language = None
                        need_rebuild = True
                    if self._pending_migration_game_language == norm:
                        self.game_language = norm
                        self._pending_migration_game_language = None
                    clear_pending_migration_language(norm, data_dir=self.data_dir)
                    self._persist_overlay_and_status_settings()
                    if need_rebuild:
                        self._rebuild_preserving_state()
                    else:
                        self._refresh_lang_packs_panel()
                    self._run_pending_migration_download()
                else:
                    self._refresh_lang_packs_panel()
                    self._status_bar_var.set(
                        self._t("lang_packs.installed_toast", language=info.native_name)
                    )

            try:
                kwargs: dict[str, Any] = {
                    "data_dir": self.data_dir,
                    "manifest": self._lang_pack_manifest,
                    "cancel_event": cancel_ev,
                }
                supports_detail = False
                try:
                    sig = inspect.signature(self._lang_pack_installer)
                    supports_detail = (
                        "progress_detail_callback" in sig.parameters
                        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
                    )
                except (TypeError, ValueError):
                    supports_detail = False
                if supports_detail:
                    kwargs["progress_detail_callback"] = _on_progress_detail
                else:
                    kwargs["progress_callback"] = _on_progress
                self._lang_pack_installer(norm, **kwargs)
            except LanguagePackCancelledError:
                cancelled = True
            except LanguagePackChecksumError:
                err_msg = self._t("lang_packs.error_checksum")
            except LanguagePackError as exc:
                err_msg = self._t("lang_packs.error_download", error=redact_log_text(str(exc)))
            except Exception as exc:
                err_msg = self._t(
                    "lang_packs.error_download",
                    error=redact_log_text(str(exc)) or type(exc).__name__,
                )
            finally:
                self._dispatch_to_ui(_finish)

        threading.Thread(target=_worker, name=f"pep-langpack-dl-{norm}", daemon=True).start()

    def cancel_lang_pack_download(self) -> None:
        ev = self._lang_pack_dl_cancel_event
        if ev is not None:
            ev.set()

    def _retry_lang_pack_download(self) -> None:
        code = self._lang_pack_dl_retry_code
        slot = self._lang_pack_dl_retry_slot or "ui"
        if code:
            self.start_lang_pack_download(code, target_slot=slot)

    def delete_lang_pack_from_ui(self, code: str) -> bool:
        """Delete an installed language pack with active-language protection and ref-counted cleanup."""
        if self._lang_pack_dl_in_progress:
            return False
        norm = normalize_language(code, default="")
        if not norm or norm in BUILTIN_LANGUAGES:
            return False
        info = get_locale_info(norm)
        is_active_ui = norm == self.language
        is_active_game = self.game_language != GAME_LANGUAGE_AUTO and norm == self.game_language
        confirm_fn = self._lang_pack_confirm_fn
        if is_active_ui or is_active_game:
            title = self._t("lang_packs.delete_active_title")
            body = self._t("lang_packs.delete_active_body", language=info.native_name)
            ok = (
                bool(confirm_fn(title, body))
                if callable(confirm_fn)
                else bool(
                    self._show_cozy_confirm(
                        title,
                        body,
                        confirm_text=self._t("lang_packs.delete_switch_btn"),
                        cancel_text=self._t("lang_packs.cancel_btn"),
                        danger=True,
                    )
                )
            )
            if not ok:
                return False
            # Switch active UI / Game language safely to built-in 'en' / 'auto' before deleting
            if is_active_ui:
                self.language = "en"
            if is_active_game:
                self.game_language = GAME_LANGUAGE_AUTO
            delete_language_pack(
                norm,
                data_dir=self.data_dir,
                active_ui_language=self.language,
                active_game_language=self.game_language,
                force_switch=True,
                manifest=self._lang_pack_manifest,
            )
            self._persist_overlay_and_status_settings()
            if is_active_ui:
                self._rebuild_preserving_state()
            else:
                if is_active_game:
                    self._suppress_settings_events = True
                    try:
                        auto_disp = getattr(self, "_game_lang_code_to_display", {}).get(GAME_LANGUAGE_AUTO)
                        if auto_disp:
                            self._game_lang_choice_var.set(auto_disp)
                    finally:
                        self._suppress_settings_events = False
                self._refresh_language_dropdowns_meta()
                self._refresh_lang_packs_panel()
            self._status_bar_var.set(self._t("lang_packs.deleted_toast", language=info.native_name))
            return True

        try:
            delete_language_pack(
                norm,
                data_dir=self.data_dir,
                active_ui_language=self.language,
                active_game_language=self.game_language,
                force_switch=False,
                manifest=self._lang_pack_manifest,
            )
        except LanguagePackActiveError:
            return False
        self._refresh_language_dropdowns_meta()
        self._refresh_lang_packs_panel()
        self._status_bar_var.set(self._t("lang_packs.deleted_toast", language=info.native_name))
        return True

    def refresh_lang_pack_manifest_async(self) -> None:
        """Refresh ``lang-packs-manifest.json`` from GitHub Releases in a background thread."""
        msg_start = self._t("lang_packs.refreshing")
        self._lang_packs_status_var.set(msg_start)
        self._status_bar_var.set(msg_start)

        def _worker() -> None:
            remote = fetch_remote_manifest(version=APP_VERSION, cache_data_dir=self.data_dir)

            def _apply() -> None:
                if self._closed:
                    return
                if remote is not None:
                    self._lang_pack_manifest = remote
                    msg_ok = self._t("lang_packs.refreshed_ok")
                    self._lang_packs_status_var.set(msg_ok)
                    self._status_bar_var.set(msg_ok)
                    self._refresh_language_dropdowns_meta()
                    self._refresh_lang_packs_panel()
                else:
                    msg_fb = self._t("lang_packs.refresh_offline_fallback")
                    self._lang_packs_status_var.set(msg_fb)
                    self._status_bar_var.set(msg_fb)

            self._dispatch_to_ui(_apply)

        threading.Thread(target=_worker, name="pep-langpack-manifest", daemon=True).start()

    def _run_pending_migration_download(self) -> None:
        """Non-blocking background restore for an active v1.0.3 language after upgrade."""
        if self._closed or self._lang_pack_dl_in_progress:
            return
        next_code = self._pending_migration_ui_language or self._pending_migration_game_language
        if not next_code:
            return
        if is_language_installed(next_code, data_dir=self.data_dir, manifest=self._lang_pack_manifest):
            if self._pending_migration_ui_language == next_code:
                self.language = next_code
                self._pending_migration_ui_language = None
            if self._pending_migration_game_language == next_code:
                self.game_language = next_code
                self._pending_migration_game_language = None
            clear_pending_migration_language(next_code, data_dir=self.data_dir)
            return
        self.start_lang_pack_download(next_code, target_slot="migration")

    def _build_settings_system_panel(self) -> None:
        tk = self._tk
        p = self._palette
        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["system"] = panel

        # Card 1: Portable Data Folder
        storage_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=14)
        storage_card.pack(fill="x", pady=(0, 10))
        self._themed_cards.append(storage_card)

        tk.Label(
            storage_card.body,
            text=self._t("settings.section_storage"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        path_row = tk.Frame(storage_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        path_row.pack(fill="x")
        dir_entry = self._ui["CozyEntry"](
            path_row, textvariable=self._data_dir_var, palette=p, parent_bg=p.card_bg, readonly=True, width=32,
        )
        dir_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._themed_controls.append(dir_entry)

        choose_btn = self._ui["CozyCapsuleButton"](
            path_row,
            text=self._t("settings.choose_folder"),
            command=self.choose_data_folder,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=116,
        )
        choose_btn.pack(side="left", padx=(0, 6))
        self._themed_controls.append(choose_btn)

        open_btn = self._ui["CozyCapsuleButton"](
            path_row,
            text=self._t("settings.open_folder"),
            command=self.open_data_folder,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=96,
        )
        open_btn.pack(side="left")
        self._themed_controls.append(open_btn)
        self._register_settings_row(
            "system",
            "data_folder",
            storage_card.body,
            ("settings.section_storage", "settings.data_folder", "settings.data_folder_hint", "settings.choose_folder", "settings.open_folder"),
            ("folder", "portable", "data", "storage"),
        )

        # Card 2: App Behavior (Close-to-tray gold radios + Start with Windows pill toggle)
        beh_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=14)
        beh_card.pack(fill="x")
        self._themed_cards.append(beh_card)

        tk.Label(
            beh_card.body,
            text=self._t("settings.section_behavior"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 10))

        close_beh_row = tk.Frame(beh_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        close_beh_row.pack(fill="x")
        tk.Label(
            close_beh_row,
            text=self._t("settings.close_behavior"),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9, "bold"),
        ).pack(anchor="w", pady=(0, 6))

        rb_tray = self._ui["CozyRadioOption"](
            close_beh_row,
            text=self._t("settings.close_to_tray"),
            value="tray",
            variable=self._close_behavior_var,
            command=self._on_behavior_changed,
            palette=p,
            parent_bg=p.card_bg,
            badge_text=self._t("settings.recommended_badge"),
        )
        rb_tray.pack(anchor="w", pady=(0, 6))
        self._themed_controls.append(rb_tray)

        rb_exit = self._ui["CozyRadioOption"](
            close_beh_row,
            text=self._t("settings.close_exit"),
            value="exit",
            variable=self._close_behavior_var,
            command=self._on_behavior_changed,
            palette=p,
            parent_bg=p.card_bg,
        )
        rb_exit.pack(anchor="w")
        self._themed_controls.append(rb_exit)
        self._register_settings_row(
            "system",
            "close_behavior",
            close_beh_row,
            ("settings.close_behavior", "settings.close_to_tray", "settings.close_exit", "settings.section_behavior"),
            ("close", "tray", "exit"),
        )

        tk.Frame(beh_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=12)

        win_row = tk.Frame(beh_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        win_row.pack(fill="x")
        tk.Label(
            win_row,
            text=self._t("settings.start_with_windows"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))

        self.start_windows_toggle = self._ui["CozyToggleSwitch"](
            win_row,
            variable=self._start_windows_var,
            command=self._on_start_with_windows_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.start_windows_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.start_windows_toggle)
        self._register_settings_row(
            "system",
            "start_with_windows",
            win_row,
            ("settings.start_with_windows", "settings.start_with_windows_hint"),
            ("windows", "startup", "boot", "tray"),
        )

        tk.Frame(beh_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=10)

        auto_game_row = tk.Frame(beh_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        auto_game_row.pack(fill="x")
        tk.Label(
            auto_game_row,
            text=self._t("settings.auto_start_with_game"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))
        self.auto_start_game_toggle = self._ui["CozyToggleSwitch"](
            auto_game_row,
            variable=self._auto_start_game_var,
            command=self._on_auto_start_game_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.auto_start_game_toggle.pack(side="right", anchor="center")
        self._themed_controls.append(self.auto_start_game_toggle)
        self._register_settings_row(
            "system",
            "auto_start_with_game",
            auto_game_row,
            ("settings.auto_start_with_game", "settings.auto_start_with_game_hint"),
            ("auto-start", "game", "overlay"),
        )

        # Card 3: 1-Click Full Data Backup & Restore (SQLite + Config ZIP + Auto-Backup rotation)
        data_bak_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=14)
        data_bak_card.pack(fill="x", pady=(10, 0))
        self._themed_cards.append(data_bak_card)

        tk.Label(
            data_bak_card.body,
            text=self._t("backup.section_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 4))

        self._data_backup_hint_lbl = tk.Label(
            data_bak_card.body,
            text=self._t("backup.section_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=540,
            justify="left",
            anchor="w",
        )
        self._data_backup_hint_lbl.pack(anchor="w", pady=(0, 8))
        self._about_wrap_labels.append(self._data_backup_hint_lbl)

        self._data_backup_auto_lbl = tk.Label(
            data_bak_card.body,
            textvariable=self._data_backup_summary_var,
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 8, "bold"),
            padx=10,
            pady=4,
            anchor="w",
            justify="left",
        )
        self._data_backup_auto_lbl.pack(anchor="w", pady=(0, 10))

        data_bak_btn_row = tk.Frame(data_bak_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        data_bak_btn_row.pack(fill="x")

        self.data_backup_export_btn = self._ui["CozyCapsuleButton"](
            data_bak_btn_row,
            text=self._t("backup.export_btn"),
            command=self.export_full_data_backup_dialog,
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=32,
            min_width=126,
            padx=14,
            bold=True,
        )
        self.data_backup_export_btn.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.data_backup_export_btn)

        self.data_backup_restore_btn = self._ui["CozyCapsuleButton"](
            data_bak_btn_row,
            text=self._t("backup.restore_btn"),
            command=self.restore_full_data_backup_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=136,
            padx=14,
        )
        self.data_backup_restore_btn.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.data_backup_restore_btn)

        self.data_backup_open_folder_btn = self._ui["CozyCapsuleButton"](
            data_bak_btn_row,
            text=self._t("backup.open_folder_btn"),
            command=self.open_backups_folder,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=136,
            padx=12,
        )
        self.data_backup_open_folder_btn.pack(side="left")
        self._themed_controls.append(self.data_backup_open_folder_btn)

        self._data_backup_status_lbl = tk.Label(
            data_bak_card.body,
            textvariable=self._data_backup_status_var,
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 8),
            wraplength=540,
            justify="left",
            anchor="w",
        )
        self._about_wrap_labels.append(self._data_backup_status_lbl)

        def _sync_data_backup_status_lbl(*_args) -> None:
            try:
                if not self._data_backup_status_lbl.winfo_exists():
                    return
                if self._data_backup_status_var.get().strip():
                    if not self._data_backup_status_lbl.winfo_manager():
                        self._data_backup_status_lbl.pack(anchor="w", pady=(6, 0))
                else:
                    self._data_backup_status_lbl.pack_forget()
                self._refresh_settings_scrollregion(reset_top=False)
            except Exception:
                pass

        self._data_backup_status_var.trace_add("write", _sync_data_backup_status_lbl)
        _sync_data_backup_status_lbl()
        self._refresh_data_backup_summary()
        self._register_settings_row(
            "system",
            "full_data_backup",
            data_bak_card.body,
            ("backup.section_title", "backup.section_hint", "backup.export_btn", "backup.restore_btn", "backup.auto_status_label"),
            ("backup", "restore", "export", "zip", "sqlite", "sao luu", "khoi phuc", "auto-backup"),
        )

        # Card 4: Privacy-Safe Settings Backup, Restore & Reset to Defaults
        backup_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=14)
        backup_card.pack(fill="x", pady=(10, 0))
        self._themed_cards.append(backup_card)

        tk.Label(
            backup_card.body,
            text=self._t("settings.section_backup_reset"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 4))

        self._backup_reset_hint_lbl = tk.Label(
            backup_card.body,
            text=self._t("settings.backup_reset_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=540,
            justify="left",
            anchor="w",
        )
        self._backup_reset_hint_lbl.pack(anchor="w", pady=(0, 10))
        self._about_wrap_labels.append(self._backup_reset_hint_lbl)

        backup_btn_row = tk.Frame(backup_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        backup_btn_row.pack(fill="x")

        self.settings_backup_export_btn = self._ui["CozyCapsuleButton"](
            backup_btn_row,
            text=self._t("settings.backup_export_btn"),
            command=self.export_settings_backup_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=108,
            padx=12,
        )
        self.settings_backup_export_btn.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.settings_backup_export_btn)

        self.settings_backup_restore_btn = self._ui["CozyCapsuleButton"](
            backup_btn_row,
            text=self._t("settings.backup_restore_btn"),
            command=self.restore_settings_backup_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=108,
            padx=12,
        )
        self.settings_backup_restore_btn.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.settings_backup_restore_btn)

        self.settings_reset_defaults_btn = self._ui["CozyCapsuleButton"](
            backup_btn_row,
            text=self._t("settings.reset_defaults_btn"),
            command=self.reset_settings_confirm_dialog,
            palette=p,
            variant="danger",
            parent_bg=p.card_bg,
            height=32,
            min_width=112,
            padx=12,
        )
        self.settings_reset_defaults_btn.pack(side="right")
        self._themed_controls.append(self.settings_reset_defaults_btn)

        self._settings_backup_status_lbl = tk.Label(
            backup_card.body,
            textvariable=self._settings_backup_status_var,
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 8),
            wraplength=540,
            justify="left",
            anchor="w",
        )
        self._about_wrap_labels.append(self._settings_backup_status_lbl)

        def _sync_backup_status_lbl(*_args) -> None:
            try:
                if not self._settings_backup_status_lbl.winfo_exists():
                    return
                if self._settings_backup_status_var.get().strip():
                    if not self._settings_backup_status_lbl.winfo_manager():
                        self._settings_backup_status_lbl.pack(anchor="w", pady=(6, 0))
                else:
                    self._settings_backup_status_lbl.pack_forget()
                self._refresh_settings_scrollregion(reset_top=False)
            except Exception:
                pass

        self._settings_backup_status_var.trace_add("write", _sync_backup_status_lbl)
        _sync_backup_status_lbl()
        self._register_settings_row(
            "system",
            "backup_reset",
            backup_card.body,
            (
                "settings.section_backup_reset",
                "settings.backup_reset_hint",
                "settings.backup_export_btn",
                "settings.backup_restore_btn",
                "settings.reset_defaults_btn",
            ),
            ("backup", "export", "restore", "import", "reset", "default"),
        )

    def _build_settings_cleanup_panel(self) -> None:
        tk = self._tk
        p = self._palette
        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["cleanup"] = panel

        # Card 1: Cache & Temporary Files (explicit buttons + mandatory confirmation)
        files_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        files_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(files_card)

        tk.Label(
            files_card.body,
            text=self._t("cleanup.section_files"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 3))

        self._cleanup_files_hint_lbl = tk.Label(
            files_card.body,
            text=self._t("cleanup.files_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=540,
            justify="left",
            anchor="w",
        )
        self._cleanup_files_hint_lbl.pack(anchor="w", pady=(0, 8))
        self._about_wrap_labels.append(self._cleanup_files_hint_lbl)

        cache_row = tk.Frame(files_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        cache_row.pack(fill="x", pady=(0, 6))
        self.cleanup_cache_btn = self._ui["CozyCapsuleButton"](
            cache_row,
            text=self._t("cleanup.clear_cache_btn"),
            command=self.clean_cache_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=126,
            padx=12,
        )
        self.cleanup_cache_btn.pack(side="right", anchor="center")
        self._themed_controls.append(self.cleanup_cache_btn)
        cache_left = tk.Frame(cache_row, bg=p.card_bg, bd=0, highlightthickness=0)
        cache_left.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            cache_left,
            text=self._t("cleanup.cache_label"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(anchor="w")
        tk.Label(
            cache_left,
            textvariable=self._cleanup_cache_summary_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
        ).pack(anchor="w", pady=(2, 0))

        tk.Frame(files_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=6)

        temp_row = tk.Frame(files_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        temp_row.pack(fill="x", pady=(2, 0))
        self.cleanup_temp_btn = self._ui["CozyCapsuleButton"](
            temp_row,
            text=self._t("cleanup.clear_temp_btn"),
            command=self.clean_temp_files_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=126,
            padx=12,
        )
        self.cleanup_temp_btn.pack(side="right", anchor="center")
        self._themed_controls.append(self.cleanup_temp_btn)
        temp_left = tk.Frame(temp_row, bg=p.card_bg, bd=0, highlightthickness=0)
        temp_left.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            temp_left,
            text=self._t("cleanup.temp_label"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(anchor="w")
        tk.Label(
            temp_left,
            textvariable=self._cleanup_temp_summary_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
        ).pack(anchor="w", pady=(2, 0))

        self._register_settings_row(
            "cleanup",
            "cleanup_files",
            files_card.body,
            (
                "cleanup.section_files",
                "cleanup.files_hint",
                "cleanup.cache_label",
                "cleanup.clear_cache_btn",
                "cleanup.temp_label",
                "cleanup.clear_temp_btn",
            ),
            ("cleanup", "cache", "temp", "temporary", "files"),
        )

        # Card 2: Logs & History Retention (compact balanced padding; status shown only when non-empty)
        ret_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        ret_card.pack(fill="x", pady=(0, 8))
        self._themed_cards.append(ret_card)

        tk.Label(
            ret_card.body,
            text=self._t("cleanup.section_retention"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 3))

        self._cleanup_retention_hint_lbl = tk.Label(
            ret_card.body,
            text=self._t("cleanup.retention_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=540,
            justify="left",
            anchor="w",
        )
        self._cleanup_retention_hint_lbl.pack(anchor="w", pady=(0, 8))
        self._about_wrap_labels.append(self._cleanup_retention_hint_lbl)

        ret_row = tk.Frame(ret_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        ret_row.pack(fill="x")
        self._cleanup_retention_display_to_days = {}
        self._cleanup_retention_days_to_display = {}
        for days in RETENTION_CHOICES:
            label = self._cleanup_retention_label(days)
            self._cleanup_retention_display_to_days[label] = days
            self._cleanup_retention_days_to_display[days] = label

        cur_days = normalize_retention_days(self._cleanup_settings.retention_days)
        self._suppress_settings_events = True
        try:
            self._cleanup_retention_var.set(
                self._cleanup_retention_days_to_display.get(cur_days, self._cleanup_retention_label(0))
            )
        finally:
            self._suppress_settings_events = False

        self.cleanup_retention_combo = self._ui["CozyDropdown"](
            ret_row,
            textvariable=self._cleanup_retention_var,
            values=tuple(self._cleanup_retention_display_to_days.keys()),
            palette=p,
            parent_bg=p.card_bg,
            width=210,
            height=32,
            on_select=self._on_cleanup_retention_changed,
        )
        self.cleanup_retention_combo.pack(side="right", anchor="center")
        self._themed_controls.append(self.cleanup_retention_combo)
        tk.Label(
            ret_row,
            text=self._t("cleanup.retention_label"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left", anchor="center", padx=(0, 12))

        tk.Frame(ret_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=8)

        ret_action_row = tk.Frame(ret_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        ret_action_row.pack(fill="x")
        self.cleanup_apply_retention_btn = self._ui["CozyCapsuleButton"](
            ret_action_row,
            text=self._t("cleanup.apply_retention_btn"),
            command=self.apply_retention_cleanup_dialog,
            palette=p,
            variant="danger",
            parent_bg=p.card_bg,
            height=32,
            min_width=142,
            padx=12,
        )
        self.cleanup_apply_retention_btn.pack(side="right", anchor="center")
        self._themed_controls.append(self.cleanup_apply_retention_btn)
        tk.Label(
            ret_action_row,
            textvariable=self._cleanup_retention_summary_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
            justify="left",
            wraplength=360,
        ).pack(side="left", fill="x", expand=True, padx=(0, 12))

        self._cleanup_status_lbl = tk.Label(
            ret_card.body,
            textvariable=self._cleanup_status_var,
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 8),
            wraplength=540,
            justify="left",
            anchor="w",
        )
        self._about_wrap_labels.append(self._cleanup_status_lbl)

        def _sync_cleanup_status_lbl(*_args) -> None:
            try:
                if not self._cleanup_status_lbl.winfo_exists():
                    return
                if self._cleanup_status_var.get().strip():
                    if not self._cleanup_status_lbl.winfo_manager():
                        self._cleanup_status_lbl.pack(anchor="w", pady=(6, 0))
                else:
                    self._cleanup_status_lbl.pack_forget()
                self._refresh_settings_scrollregion(reset_top=False)
            except Exception:
                pass

        self._cleanup_status_var.trace_add("write", _sync_cleanup_status_lbl)
        _sync_cleanup_status_lbl()

        self._register_settings_row(
            "cleanup",
            "cleanup_retention",
            ret_card.body,
            (
                "cleanup.section_retention",
                "cleanup.retention_hint",
                "cleanup.retention_label",
                "cleanup.retention_never",
                "cleanup.retention_7",
                "cleanup.retention_15",
                "cleanup.retention_30",
                "cleanup.apply_retention_btn",
            ),
            ("retention", "logs", "history", "7", "15", "30", "delete", "prune"),
        )

        self.refresh_cleanup_preview()

    def _render_cozy_hero_banner_bg(
        self,
        canvas: Any,
        w: int,
        h: int,
        *,
        photo_attr: str,
        sprite_specs: tuple[tuple[str, float, float, int, int], ...] | None = None,
    ) -> None:
        """Render the shared warm Petit Planet hero banner background (gradient, orbital arcs, stars, sprites, Logo A1)."""
        p = self._palette
        canvas.configure(bg=p.card_bg, height=h)
        canvas.delete("all")
        if pil_available():
            try:
                from PIL import Image, ImageDraw, ImageTk

                s = 2
                W, H = w * s, h * s
                r = 14 * s
                base = Image.new("RGBA", (W, H), _hex_to_rgba(p.card_bg, 255))
                grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                gd = ImageDraw.Draw(grad)
                if p.is_dark:
                    c_left = (34, 27, 22)
                    c_mid = (49, 38, 28)
                    c_right = (66, 48, 28)
                    glow_col = (232, 185, 86)
                    arc_col = (242, 204, 118)
                    border_col = (108, 86, 58, 220)
                    sheen_col = (255, 232, 184, 34)
                    star_col = (248, 214, 134)
                else:
                    c_left = (255, 250, 240)
                    c_mid = (252, 241, 220)
                    c_right = (246, 226, 188)
                    glow_col = (218, 162, 58)
                    arc_col = (196, 146, 52)
                    border_col = (218, 194, 152, 235)
                    sheen_col = (255, 255, 255, 160)
                    star_col = (196, 138, 36)

                for x in range(W):
                    t_x = x / max(1, W - 1)
                    if t_x < 0.55:
                        u = t_x / 0.55
                        rr = round(c_left[0] + (c_mid[0] - c_left[0]) * u)
                        gg = round(c_left[1] + (c_mid[1] - c_left[1]) * u)
                        bb = round(c_left[2] + (c_mid[2] - c_left[2]) * u)
                    else:
                        u = (t_x - 0.55) / 0.45
                        rr = round(c_mid[0] + (c_right[0] - c_mid[0]) * u)
                        gg = round(c_mid[1] + (c_right[1] - c_mid[1]) * u)
                        bb = round(c_mid[2] + (c_right[2] - c_mid[2]) * u)
                    gd.line([(x, 0), (x, H - 1)], fill=(rr, gg, bb, 255))

                # Soft celestial radial honey-gold glow + concentric orbital arcs on right shoulder
                glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
                gdraw = ImageDraw.Draw(glow)
                gx, gy = int(W * 0.85), int(H * 0.36)
                for rad_mul, alpha_v in ((1.0, 14), (0.72, 22), (0.46, 30), (0.24, 36)):
                    rx_g = int(170 * s * rad_mul)
                    ry_g = int(95 * s * rad_mul)
                    gdraw.ellipse((gx - rx_g, gy - ry_g, gx + rx_g, gy + ry_g), fill=(*glow_col, alpha_v))
                for arc_r, arc_a in ((64, 42 if p.is_dark else 52), (104, 28 if p.is_dark else 36), (144, 18 if p.is_dark else 24)):
                    rr_a = int(arc_r * s)
                    gdraw.ellipse(
                        (gx - rr_a, gy - rr_a, gx + rr_a, gy + rr_a),
                        outline=(*arc_col, arc_a),
                        width=max(1, s),
                    )
                grad.alpha_composite(glow)

                # Subtle twinkling 4-point starlight sparkles (pure vector geometry)
                sdraw = ImageDraw.Draw(grad)
                star_specs = (
                    (0.75, 0.22, 6.5, 150),
                    (0.83, 0.68, 5.0, 120),
                    (0.91, 0.28, 8.0, 175),
                    (0.77, 0.78, 4.0, 95),
                    (0.95, 0.70, 4.5, 110),
                    (0.80, 0.16, 3.2, 100),
                )
                for fx, fy, sr, sa in star_specs:
                    sx_p, sy_p = int(W * fx), int(H * fy)
                    sr2 = sr * s
                    ir = max(1.4, sr2 * 0.24)
                    pts = [
                        (sx_p, sy_p - sr2),
                        (sx_p + ir, sy_p - ir),
                        (sx_p + sr2, sy_p),
                        (sx_p + ir, sy_p + ir),
                        (sx_p, sy_p + sr2),
                        (sx_p - ir, sy_p + ir),
                        (sx_p - sr2, sy_p),
                        (sx_p - ir, sy_p - ir),
                    ]
                    sdraw.polygon(pts, fill=(*star_col, sa))

                # Soft low-opacity floating bundled PEP HUD sprites on right side
                specs = sprite_specs or (
                    ("fish", 0.88, 0.52, 34, 42 if p.is_dark else 52),
                    ("gather_flower", 0.78, 0.42, 26, 34 if p.is_dark else 44),
                    ("shellfish", 0.94, 0.46, 22, 28 if p.is_dark else 36),
                )
                for skey, fx, fy, sz, op_a in specs:
                    try:
                        icon_path = resolve_status_category_icon(skey, self._asset_root)
                        if icon_path is None:
                            continue
                        with Image.open(icon_path) as sp_raw:
                            sp = sp_raw.convert("RGBA").resize((sz * s, sz * s), Image.Resampling.LANCZOS)
                        a_ch = sp.getchannel("A").point(lambda v, f=op_a / 255.0: int(v * f))
                        sp.putalpha(a_ch)
                        grad.alpha_composite(sp, (int(W * fx) - sp.width // 2, int(H * fy) - sp.height // 2))
                    except Exception:
                        pass

                # Rounded card mask & crisp top sheen + border
                mask = Image.new("L", (W, H), 0)
                ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), radius=r, fill=255)
                base.paste(grad, (0, 0), mask)
                bdraw = ImageDraw.Draw(base)
                bdraw.rounded_rectangle((s, s, W - 1 - s, H - 1 - s), radius=max(2, r - s), outline=sheen_col, width=s)
                bdraw.rounded_rectangle((0, 0, W - 1, H - 1), radius=r, outline=border_col, width=s)

                # Crisp 58x58 Logo A1 rounded square badge on left
                badge_sz = 58 * s
                bx, by = 18 * s, (H - badge_sz) // 2
                badge_bg = (48, 39, 32, 240) if p.is_dark else (255, 252, 246, 245)
                badge_rim = (212, 168, 78, 195) if p.is_dark else (210, 172, 104, 215)
                bdraw.rounded_rectangle(
                    (bx, by, bx + badge_sz, by + badge_sz),
                    radius=14 * s,
                    fill=badge_bg,
                    outline=badge_rim,
                    width=max(2, int(1.4 * s)),
                )
                if self._branding_logo is not None:
                    try:
                        with Image.open(self._branding_logo) as raw_logo:
                            lg = raw_logo.convert("RGBA").resize((46 * s, 46 * s), Image.Resampling.LANCZOS)
                        base.alpha_composite(lg, (bx + 6 * s, by + 6 * s))
                    except Exception:
                        pass

                out = base.convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(out, master=canvas)
                setattr(self, photo_attr, photo)
                canvas.create_image(0, 0, anchor="nw", image=photo)
            except Exception:
                setattr(self, photo_attr, None)
                _draw_canvas_rounded_box(canvas, 1, 1, w - 1, h - 1, 14, fill=p.card_alt, outline=p.card_border)
        else:
            _draw_canvas_rounded_box(canvas, 1, 1, w - 1, h - 1, 14, fill=p.card_alt, outline=p.card_border)

    def _render_updates_hero_banner(self, *, width: int | None = None) -> None:
        """Render the warm cozy Petit Planet horizontal Hero Banner canvas (Dark & Light)."""
        canvas = getattr(self, "_updates_hero_canvas", None)
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
        except Exception:
            return
        p = self._palette
        w = int(width or canvas.winfo_width() or 620)
        if w < 180:
            w = 620
        h = 126
        ed_key = self.edition if self.edition in ("unified", "latin", "cjk") else "unified"
        ed_name = self._t(f"app.edition_{ed_key}")
        tagline = self._t("settings.updates_hero_tagline")
        meta_line = self._t("settings.updates_hero_meta", edition=ed_name)
        has_upd = self._has_newer_version(self._last_update_result)
        latest_clean = (
            str(self._last_update_result.latest_version or "").strip().lstrip("vV")
            if (has_upd and self._last_update_result is not None)
            else ""
        )
        badge_new_txt = (
            f"{self._t('settings.update_badge_new')} v{latest_clean}"
            if (has_upd and latest_clean)
            else (self._t("settings.update_badge_new") if has_upd else "")
        )

        self._render_cozy_hero_banner_bg(canvas, w, h, photo_attr="_updates_hero_bg_photo")

        # Crisp native canvas typography layered cleanly over the gradient banner
        tx = 92
        title_id = canvas.create_text(
            tx, 34,
            text=t("app.name", self.language),
            anchor="w",
            fill=p.fg,
            font=(p.font_family, 15, "bold"),
        )
        t_bbox = canvas.bbox(title_id) or (tx, 20, tx + 96, 48)
        ver_x = t_bbox[2] + 10
        ver_text = f"v{APP_VERSION}"
        ver_w = max(56, len(ver_text) * 8 + 18)
        _draw_canvas_rounded_box(
            canvas, ver_x, 22, ver_x + ver_w, 44, 11,
            fill=p.badge_bg, outline=p.accent_gold if p.is_dark else p.card_border,
        )
        canvas.create_text(
            ver_x + ver_w / 2, 33,
            text=ver_text,
            anchor="center",
            fill=p.badge_fg,
            font=(p.font_family, 8, "bold"),
        )
        if has_upd and badge_new_txt:
            nx = ver_x + ver_w + 8
            nw = max(108, _measure_text_px(canvas, f"● {badge_new_txt}", p.font_family, 8, bold=True) + 20)
            _draw_canvas_rounded_box(
                canvas, nx, 22, nx + nw, 44, 11,
                fill=p.accent_gold, outline=p.accent_gold,
            )
            canvas.create_text(
                nx + nw / 2, 33,
                text=f"● {badge_new_txt}",
                anchor="center",
                fill=p.accent_gold_fg,
                font=(p.font_family, 8, "bold"),
            )

        canvas.create_text(
            tx, 64,
            text=tagline,
            anchor="w",
            fill=p.fg_secondary,
            width=max(240, w - tx - 28),
            font=(p.font_family, 9),
        )
        canvas.create_text(
            tx, 96,
            text=meta_line,
            anchor="w",
            fill=p.muted,
            width=max(240, w - tx - 28),
            font=(p.font_family, 8),
        )

    def _render_about_hero_banner(self, *, width: int | None = None) -> None:
        """Render the matching cozy Petit Planet Hero Banner for the About (Giới thiệu) tab."""
        canvas = getattr(self, "_about_hero_canvas", None)
        if canvas is None:
            return
        try:
            if not canvas.winfo_exists():
                return
        except Exception:
            return
        from tkinter import font as tkfont

        p = self._palette
        w = int(width or canvas.winfo_width() or 620)
        if w < 180:
            w = 620
        h = 114
        sprite_specs = (
            ("fish", 0.89, 0.56, 32, 42 if p.is_dark else 52),
            ("insect", 0.80, 0.42, 24, 34 if p.is_dark else 44),
            ("gather_flower", 0.94, 0.42, 22, 28 if p.is_dark else 36),
        )
        self._render_cozy_hero_banner_bg(
            canvas, w, h, photo_attr="_about_hero_bg_photo", sprite_specs=sprite_specs,
        )

        tx = 92
        title_id = canvas.create_text(
            tx, 36,
            text=t("app.name", self.language),
            anchor="w",
            fill=p.fg,
            font=(p.font_family, 15, "bold"),
        )
        t_bbox = canvas.bbox(title_id) or (tx, 22, tx + 96, 50)
        badge_font = tkfont.Font(root=canvas, family=p.font_family, size=8, weight="bold")

        ver_x = t_bbox[2] + 10
        ver_text = f"v{APP_VERSION}"
        ver_w = max(56, badge_font.measure(ver_text) + 20)
        _draw_canvas_rounded_box(
            canvas, ver_x, 24, ver_x + ver_w, 46, 11,
            fill=p.badge_bg, outline=p.accent_gold if p.is_dark else p.card_border,
        )
        canvas.create_text(
            ver_x + ver_w / 2, 35,
            text=ver_text,
            anchor="center",
            fill=p.badge_fg,
            font=(p.font_family, 8, "bold"),
        )

        # Rounded capsule license badge (replaces sharp-cornered flat rectangle)
        lic_text = self._t("settings.about_license_badge")
        lic_x = ver_x + ver_w + 8
        lic_w = min(max(120, badge_font.measure(lic_text) + 24), max(120, w - lic_x - 16))
        lic_fill = p.card_alt if p.is_dark else p.badge_bg
        lic_outline = p.card_border if not p.is_dark else "#7D664B"
        _draw_canvas_rounded_box(
            canvas, lic_x, 24, lic_x + lic_w, 46, 11,
            fill=lic_fill, outline=lic_outline,
        )
        canvas.create_text(
            lic_x + lic_w / 2, 35,
            text=lic_text,
            anchor="center",
            fill=p.fg_secondary if p.is_dark else p.badge_fg,
            font=(p.font_family, 8, "bold"),
        )

        subtitle = self._t("settings.about_hero_subtitle")
        canvas.create_text(
            tx, 74,
            text=subtitle,
            anchor="w",
            fill=p.fg_secondary,
            width=max(240, w - tx - 28),
            font=(p.font_family, 9),
        )

    def _build_settings_updates_panel(self) -> None:
        tk = self._tk
        p = self._palette
        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["updates"] = panel

        # Card 1: Cozy Petit Planet Horizontal Hero Banner + Inline Action Row (Items #8, #9, #11)
        hero_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        hero_card.pack(fill="x", pady=(0, 10))
        self._themed_cards.append(hero_card)

        self._updates_hero_bg_photo = None
        self._updates_hero_canvas = tk.Canvas(
            hero_card.body,
            height=126,
            bg=p.card_bg,
            bd=0,
            highlightthickness=0,
        )
        self._updates_hero_canvas.pack(fill="x", pady=(0, 12))
        self._updates_hero_canvas.bind(
            "<Configure>",
            lambda e: self._render_updates_hero_banner(width=int(getattr(e, "width", 0))),
        )
        self._render_updates_hero_banner(width=620)

        can_apply = self._can_apply_update(self._last_update_result)
        btn_row = tk.Frame(hero_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        btn_row.pack(fill="x")
        self._updates_btn_row = btn_row

        self.check_updates_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=f"↻  {self._t('settings.check_updates')}",
            command=self.check_updates_async,
            palette=p,
            variant="secondary" if can_apply else "primary",
            parent_bg=p.card_bg,
            height=34,
            min_width=152,
            padx=14,
            font_size=9,
            bold=(not can_apply),
            state="disabled" if self._update_in_progress else "normal",
        )
        self.check_updates_btn.pack(side="left", padx=(0, 8))
        self._themed_controls.append(self.check_updates_btn)

        staged_ver = self._staged_update_version()
        apply_label = (
            self._t("settings.install_staged_ready_btn", latest=staged_ver)
            if (self._has_ready_staged_update() and staged_ver)
            else (
                self._t("settings.install_restart_now")
                if self._has_ready_staged_update()
                else self._t("settings.apply_update")
            )
        )
        self.apply_update_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=apply_label,
            command=self.apply_update_async,
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=34,
            min_width=132,
            padx=14,
            font_size=9,
            bold=True,
            state="normal" if (can_apply and not self._update_in_progress) else "disabled",
            badge_dot=can_apply,
        )
        self._themed_controls.append(self.apply_update_btn)
        # Item #11: Hide 'Cập nhật ngay' completely when already on the latest version!
        if can_apply:
            self.apply_update_btn.pack(side="left", padx=(0, 8))

        self.cancel_update_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=self._t("settings.cancel_update"),
            command=self.cancel_update,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=82,
            padx=10,
            font_size=9,
            state="normal" if self._update_in_progress else "disabled",
        )
        self._themed_controls.append(self.cancel_update_btn)
        if self._update_in_progress and self._update_cancel_event is not None:
            self.cancel_update_btn.pack(side="left", padx=(0, 8))

        self.retry_update_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=self._t("settings.retry_update"),
            command=self.apply_update_async,
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=34,
            min_width=92,
            padx=12,
            font_size=9,
            bold=True,
            state="normal" if (can_apply and not self._update_in_progress) else "disabled",
        )
        self._themed_controls.append(self.retry_update_btn)
        if self._update_error_visible and can_apply and not self._update_in_progress:
            self.retry_update_btn.pack(side="left", padx=(0, 8))

        self.updates_changelog_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=f"{self._t('settings.updates_changelog_btn')} ›",
            command=self.open_changelog_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=126,
            padx=12,
            font_size=8,
        )
        self.updates_changelog_btn.pack(side="right")
        self._themed_controls.append(self.updates_changelog_btn)

        self.updates_homepage_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=self._t("settings.updates_homepage_btn"),
            command=lambda: self.open_external_url(GITHUB_REPO_URL),
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=34,
            min_width=118,
            padx=12,
            font_size=8,
        )
        self.updates_homepage_btn.pack(side="right", padx=(0, 8))
        self._themed_controls.append(self.updates_homepage_btn)

        # Collapsible warm Download Progress Card (stage label, % badge, honey-gold bar, MB/MB · speed · ETA)
        self._update_progress_frame = tk.Frame(
            hero_card.body,
            bg=p.card_alt,
            bd=0,
            highlightthickness=1,
            highlightbackground=p.card_border,
        )
        prog_inner = tk.Frame(self._update_progress_frame, bg=p.card_alt, bd=0, highlightthickness=0)
        prog_inner.pack(fill="x", padx=12, pady=10)
        prog_top = tk.Frame(prog_inner, bg=p.card_alt, bd=0, highlightthickness=0)
        prog_top.pack(fill="x", pady=(0, 6))
        self._update_stage_lbl = tk.Label(
            prog_top,
            textvariable=self._update_stage_var,
            bg=p.card_alt,
            fg=p.fg,
            font=(p.font_family, 9, "bold"),
            anchor="w",
            justify="left",
        )
        self._update_stage_lbl.pack(side="left", fill="x", expand=True)
        self._update_pct_lbl = tk.Label(
            prog_top,
            textvariable=self._update_pct_var,
            bg=p.card_alt,
            fg=p.accent_gold if p.is_dark else p.badge_fg,
            font=(p.font_family, 9, "bold"),
            anchor="e",
        )
        self._update_pct_lbl.pack(side="right", padx=(8, 0))
        self._update_progress_bar = self._ui["CozyProgressBar"](
            prog_inner,
            palette=p,
            parent_bg=p.card_alt,
            height=14,
        )
        self._update_progress_bar.pack(fill="x", pady=(0, 6))
        self._themed_controls.append(self._update_progress_bar)
        self._update_progress_meta_lbl = tk.Label(
            prog_inner,
            textvariable=self._update_progress_meta_var,
            bg=p.card_alt,
            fg=p.fg_secondary,
            font=(p.font_family, 8),
            anchor="w",
            justify="left",
            wraplength=520,
        )
        self._update_progress_meta_lbl.pack(anchor="w")
        if self._update_progress_visible:
            self._update_progress_frame.pack(fill="x", pady=(10, 0))

        # Collapsible update status row — hidden when empty (ZERO blank dead line!)
        self._update_status_lbl = tk.Label(
            hero_card.body,
            textvariable=self._update_status_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 9),
            wraplength=540,
            justify="left",
        )
        self._update_divider = None
        self._sync_update_status_visibility()

        # Card 2: Clean Auto-Check & Auto-Install Toggles Card
        card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        card.pack(fill="x")
        self._themed_cards.append(card)

        auto_chk_row = tk.Frame(card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        auto_chk_row.pack(fill="x", pady=(0, 10))
        tk.Label(
            auto_chk_row,
            text=self._t("settings.auto_check_updates"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(side="left")
        self.auto_check_updates_toggle = self._ui["CozyToggleSwitch"](
            auto_chk_row,
            variable=self._auto_check_updates_var,
            command=self._on_auto_update_prefs_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.auto_check_updates_toggle.pack(side="right")
        self._themed_controls.append(self.auto_check_updates_toggle)
        self._register_settings_row(
            "updates",
            "updates_actions",
            btn_row,
            ("settings.section_updates", "settings.check_updates", "settings.current_version", "settings.apply_update"),
            ("update", "release", "version", "edition", "download", "github", "changelog"),
        )
        self._register_settings_row(
            "updates",
            "auto_check_updates",
            auto_chk_row,
            ("settings.auto_check_updates",),
            ("auto", "check", "update"),
        )

        tk.Frame(card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=(0, 10))

        auto_inst_row = tk.Frame(card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        auto_inst_row.pack(fill="x")
        auto_inst_left = tk.Frame(auto_inst_row, bg=p.card_bg, bd=0, highlightthickness=0)
        auto_inst_left.pack(side="left", fill="x", expand=True, padx=(0, 12))
        tk.Label(
            auto_inst_left,
            text=self._t("settings.auto_install_updates"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10),
        ).pack(anchor="w")
        self._auto_install_hint_lbl = tk.Label(
            auto_inst_left,
            text=self._t("settings.auto_install_updates_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=480,
            justify="left",
        )
        self._auto_install_hint_lbl.pack(anchor="w", pady=(2, 0))
        self.auto_install_updates_toggle = self._ui["CozyToggleSwitch"](
            auto_inst_row,
            variable=self._auto_install_updates_var,
            command=self._on_auto_update_prefs_changed,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.auto_install_updates_toggle.pack(side="right", pady=4)
        self._themed_controls.append(self.auto_install_updates_toggle)
        self._register_settings_row(
            "updates",
            "auto_install_updates",
            auto_inst_row,
            ("settings.auto_install_updates", "settings.auto_install_updates_hint"),
            ("auto", "install", "update", "download"),
        )

    def _build_settings_error_log_panel(self) -> None:
        tk = self._tk
        ttk = self._ttk
        p = self._palette
        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["error_log"] = panel

        # Card 1: Read-Only, Zero-PII Runtime Diagnostics Summary
        diag_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        diag_card.pack(fill="x", pady=(0, 10))
        self._themed_cards.append(diag_card)

        diag_hdr = tk.Frame(diag_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        diag_hdr.pack(fill="x", pady=(0, 4))
        tk.Label(
            diag_hdr,
            text=self._t("settings.section_diagnostics"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(side="left")

        self.diagnostics_copy_btn = self._ui["CozyCapsuleButton"](
            diag_hdr,
            text=self._t("settings.diagnostics_copy"),
            command=self.copy_diagnostics,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=28,
            min_width=108,
            padx=10,
            font_size=8,
        )
        self.diagnostics_copy_btn.pack(side="right")
        self._themed_controls.append(self.diagnostics_copy_btn)

        self.diagnostics_export_btn = self._ui["CozyCapsuleButton"](
            diag_hdr,
            text=self._t("settings.diagnostics_export"),
            command=self.export_local_diagnostics_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=28,
            min_width=104,
            padx=10,
            font_size=8,
        )
        self.diagnostics_export_btn.pack(side="right", padx=(0, 6))
        self._themed_controls.append(self.diagnostics_export_btn)

        self.diagnostics_refresh_btn = self._ui["CozyCapsuleButton"](
            diag_hdr,
            text="↻",
            command=lambda: self.refresh_diagnostics(announce=True),
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=28,
            min_width=32,
            padx=6,
            font_size=11,
            bold=True,
        )
        self.diagnostics_refresh_btn.pack(side="right", padx=(0, 6))
        self._attach_hover_tooltip(self.diagnostics_refresh_btn, self._t("settings.diagnostics_refresh"))
        self._themed_controls.append(self.diagnostics_refresh_btn)

        self._diagnostics_hint_lbl = tk.Label(
            diag_card.body,
            text=self._t("settings.diagnostics_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            justify="left",
            anchor="w",
            wraplength=540,
        )
        self._diagnostics_hint_lbl.pack(anchor="w", pady=(0, 8))
        self._about_wrap_labels.append(self._diagnostics_hint_lbl)

        diag_grid = tk.Frame(diag_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        diag_grid.pack(fill="x")
        diag_grid.columnconfigure(1, weight=1)
        for row_idx, (lbl_key, val_var) in enumerate((
            ("settings.diag_app_label", self._diag_app_var),
            ("settings.diag_lang_label", self._diag_lang_var),
            ("settings.diag_db_label", self._diag_db_var),
            ("settings.diag_runtime_label", self._diag_runtime_var),
        )):
            tk.Label(
                diag_grid,
                text=f"{self._t(lbl_key)}:",
                bg=p.card_bg,
                fg=p.muted,
                font=(p.font_family, 8, "bold"),
                anchor="w",
            ).grid(row=row_idx, column=0, sticky="w", padx=(0, 12), pady=2)
            v_lbl = tk.Label(
                diag_grid,
                textvariable=val_var,
                bg=p.card_bg,
                fg=p.fg_secondary,
                font=("Consolas", 8),
                anchor="w",
                justify="left",
                wraplength=420,
            )
            v_lbl.grid(row=row_idx, column=1, sticky="ew", pady=2)
            self._about_wrap_labels.append(v_lbl)

        self._diagnostics_status_lbl = tk.Label(
            diag_card.body,
            textvariable=self._diagnostics_status_var,
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
        )
        self._diagnostics_status_lbl.pack(anchor="w", pady=(6, 0))

        diag_footer = tk.Frame(diag_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        diag_footer.pack(fill="x", pady=(8, 0))
        self.diagnostics_reset_onboarding_btn = self._ui["CozyCapsuleButton"](
            diag_footer,
            text=self._t("settings.diagnostics_reset_onboarding"),
            command=self.reset_onboarding_confirm_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=28,
            min_width=148,
            padx=10,
            font_size=8,
        )
        self.diagnostics_reset_onboarding_btn.pack(side="left")
        self._themed_controls.append(self.diagnostics_reset_onboarding_btn)

        self._register_settings_row(
            "error_log",
            "diagnostics",
            diag_card.body,
            (
                "settings.section_diagnostics",
                "settings.diagnostics_hint",
                "settings.diagnostics_refresh",
                "settings.diagnostics_export",
                "settings.diagnostics_copy",
                "settings.diag_app_label",
                "settings.diag_lang_label",
                "settings.diag_db_label",
                "settings.diag_runtime_label",
            ),
            ("diagnostic", "diagnostics", "health", "database", "runtime", "oauth", "ocr"),
        )

        # Card 2: Privacy-Redacted Error Log Viewer
        card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=14)
        card.pack(fill="both", expand=True)
        self._themed_cards.append(card)

        tk.Label(
            card.body,
            text=self._t("settings.section_error_log"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
        ).pack(anchor="w", pady=(0, 4))

        self._error_log_hint_lbl = tk.Label(
            card.body,
            text=self._t("settings.error_log_privacy_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            justify="left",
            anchor="w",
            wraplength=540,
        )
        self._error_log_hint_lbl.pack(anchor="w", pady=(0, 10))
        if not hasattr(self, "_about_wrap_labels"):
            self._about_wrap_labels = []
        self._about_wrap_labels.append(self._error_log_hint_lbl)

        btn_row = tk.Frame(card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        btn_row.pack(fill="x", pady=(0, 8))

        self.error_log_refresh_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text="↻",
            command=lambda: self.refresh_error_log(announce=True),
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=34,
            padx=8,
            font_size=12,
            bold=True,
        )
        self.error_log_refresh_btn.pack(side="left", padx=(0, 6))
        self._attach_hover_tooltip(self.error_log_refresh_btn, self._t("settings.error_log_refresh"))
        self._themed_controls.append(self.error_log_refresh_btn)

        self.error_log_copy_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=self._t("settings.error_log_copy"),
            command=self.copy_error_log,
            palette=p,
            variant="primary",
            parent_bg=p.card_bg,
            height=32,
            min_width=100,
            padx=10,
        )
        self.error_log_copy_btn.pack(side="left", padx=(0, 6))
        self._themed_controls.append(self.error_log_copy_btn)

        self.error_log_open_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=self._t("settings.error_log_open_folder"),
            command=self.open_error_log_folder,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=106,
            padx=10,
        )
        self.error_log_open_btn.pack(side="left", padx=(0, 6))
        self._themed_controls.append(self.error_log_open_btn)

        self.error_log_clear_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=self._t("settings.error_log_clear"),
            command=self.clear_error_log_files,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=84,
            padx=10,
        )
        self.error_log_clear_btn.pack(side="left", padx=(0, 6))
        self._themed_controls.append(self.error_log_clear_btn)

        self.error_log_report_btn = self._ui["CozyCapsuleButton"](
            btn_row,
            text=self._t("report_issue.button"),
            command=self.open_report_issue_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=32,
            min_width=96,
            padx=10,
        )
        self.error_log_report_btn.pack(side="left")
        self._themed_controls.append(self.error_log_report_btn)

        self._error_log_status_lbl = tk.Label(
            card.body,
            textvariable=self._error_log_status_var,
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 8),
            justify="left",
            anchor="w",
            wraplength=540,
        )
        self._error_log_status_lbl.pack(anchor="w", pady=(0, 8))
        self._about_wrap_labels.append(self._error_log_status_lbl)

        text_wrap = tk.Frame(
            card.body,
            bg=p.tree_bg,
            bd=0,
            highlightthickness=1,
            highlightbackground=p.card_border,
        )
        text_wrap.pack(fill="both", expand=True)
        self._error_log_wrap = text_wrap

        self._error_log_text = tk.Text(
            text_wrap,
            bg=p.tree_bg,
            fg=p.fg,
            insertbackground=p.fg,
            selectbackground=p.tree_sel_bg,
            selectforeground=p.tree_sel_fg,
            font=("Consolas", 8),
            wrap="word",
            bd=0,
            highlightthickness=0,
            padx=10,
            pady=8,
            height=12,
            state="disabled",
        )
        self._create_auto_hide_scrollbar(text_wrap, target=self._error_log_text, slot_bg=p.input_bg)
        self._error_log_text.pack(side="left", fill="both", expand=True)
        # Prevent keyboard Tab focus trap inside read-only tk.Text viewer
        self._error_log_text.bind("<Tab>", self._on_readonly_text_tab)
        self._error_log_text.bind("<Shift-Tab>", self._on_readonly_text_shift_tab)
        self._register_settings_row(
            "error_log",
            "error_log",
            card.body,
            (
                "settings.section_error_log",
                "settings.error_log_privacy_hint",
                "settings.error_log_refresh",
                "settings.error_log_copy",
                "settings.error_log_clear",
                "report_issue.button",
            ),
            ("log", "error", "bug", "issue", "report"),
        )

        self.refresh_error_log()

    def _build_settings_about_panel(self) -> None:
        tk = self._tk
        p = self._palette
        panel = tk.Frame(self._settings_right_host, bg=p.window_bg, bd=0, highlightthickness=0)
        self._settings_panels["about"] = panel

        # Card 1: Cozy Petit Planet Hero Banner + Official Clickable Links
        brand_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=14, pady=12)
        brand_card.pack(fill="x", pady=(0, 10))
        self._themed_cards.append(brand_card)

        self._about_hero_bg_photo = None
        self._about_hero_canvas = tk.Canvas(
            brand_card.body,
            height=114,
            bg=p.card_bg,
            bd=0,
            highlightthickness=0,
        )
        self._about_hero_canvas.pack(fill="x", pady=(0, 12))
        self._about_hero_canvas.bind(
            "<Configure>",
            lambda e: self._render_about_hero_banner(width=int(getattr(e, "width", 0))),
        )
        self._render_about_hero_banner(width=620)

        # Retained un-packed label for backward compatibility with watermark metadata assertions
        self._about_watermark_lbl = tk.Label(
            brand_card.body,
            text=self._t("settings.about_watermark", version=APP_VERSION),
            bg=p.card_bg,
            fg=p.fg,
        )

        links_row = tk.Frame(brand_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        links_row.pack(fill="x")
        self._about_link_buttons: dict[str, Any] = {}
        link_specs = (
            ("github", "settings.about_link_github", lambda: self.open_external_url(GITHUB_REPO_URL), "github", "left", "github"),
            ("releases", "settings.about_link_releases", lambda: self.open_external_url(GITHUB_RELEASES_URL), "secondary", "left", "releases"),
            ("feedback", "feedback.button", self.open_feedback_dialog, "secondary", "left", "feedback"),
            ("issues", "report_issue.button", self.open_report_issue_dialog, "secondary", "left", "bug"),
            ("donate", "settings.about_link_donate", self.open_donate_dialog, "primary", "right", "heart"),
        )
        for key, label_key, cmd, variant, pack_side, lead_icon in link_specs:
            btn = self._ui["CozyCapsuleButton"](
                links_row,
                text=self._t(label_key),
                command=cmd,
                palette=p,
                variant=variant,
                parent_bg=p.card_bg,
                height=34,
                min_width=86,
                padx=12,
                radius=17,
                lead_icon=lead_icon,
                font_size=9,
                bold=(variant in ("primary", "github")),
            )
            btn.pack(side=pack_side, padx=(0, 8) if pack_side == "left" else (8, 0))
            self._about_link_buttons[key] = btn
            self._themed_controls.append(btn)
        self._register_settings_row(
            "about",
            "about_links",
            brand_card.body,
            (
                "settings.about_hero_subtitle",
                "settings.about_links_title",
                "settings.about_link_github",
                "settings.about_link_releases",
                "settings.about_link_issues",
                "settings.about_link_donate",
                "settings.about_license_badge",
            ),
            ("about", "license", "agpl", "github", "donate", "version", "credits"),
        )

        # Card 2: Free · Read-Only · Privacy / Local Data · Copyright & DMCA
        legal_card = self._ui["RoundedCard"](panel, palette=p, parent_bg=p.window_bg, padx=16, pady=12)
        legal_card.pack(fill="x")
        self._themed_cards.append(legal_card)

        tk.Label(
            legal_card.body,
            text=self._t("settings.about_commitments_title"),
            bg=p.card_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
        ).pack(anchor="w", pady=(0, 8))

        commitments = (
            ("settings.about_free_title", "settings.about_free_body"),
            ("settings.about_readonly_title", "settings.about_readonly_body"),
            ("settings.about_privacy_title", "settings.about_privacy_body"),
            ("settings.about_dmca_title", "settings.about_dmca_body"),
        )
        for idx, (title_key, body_key) in enumerate(commitments):
            if idx > 0:
                tk.Frame(legal_card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=6)
            item_box = tk.Frame(legal_card.body, bg=p.card_bg, bd=0, highlightthickness=0)
            item_box.pack(fill="x")
            tk.Label(
                item_box,
                text=f"✦  {self._t(title_key)}",
                bg=p.card_bg,
                fg=p.accent_gold if p.is_dark else p.badge_fg,
                font=(p.font_family, 9, "bold"),
                anchor="w",
            ).pack(anchor="w")
            body_lbl = tk.Label(
                item_box,
                text=self._t(body_key),
                bg=p.card_bg,
                fg=p.fg_secondary,
                font=(p.font_family, 8),
                justify="left",
                anchor="w",
                wraplength=560,
            )
            body_lbl.pack(anchor="w", fill="x", padx=(14, 0), pady=(2, 0))
            self._about_wrap_labels.append(body_lbl)

    def open_external_url(self, url: str) -> bool:
        """Open a validated HTTPS project/support URL in the user's default browser."""
        if not isinstance(url, str) or not url.startswith("https://"):
            return False
        try:
            ok = bool(self._open_url_fn(url))
            if ok:
                self._status_bar_var.set(self._t("settings.link_opened"))
            return ok
        except Exception as exc:
            self._status_bar_var.set(redact_log_text(str(exc)))
            return False

    def _apply_dialog_chrome_and_icons(self, dlg, *, hide_minmax: bool = True) -> None:
        """Apply Logo A1 icons, dark espresso DWM caption/border, and dialog chrome."""
        p = self._palette
        _apply_win32_dialog_chrome(dlg, hide_minmax=hide_minmax)
        _apply_win32_dark_titlebar(
            dlg,
            p.is_dark,
            p.window_border,
            caption_hex=p.header_bg,
            text_hex=p.fg,
        )
        ico = self._branding_ico or resolve_branding_icon(self._asset_root)
        logo = self._branding_logo or resolve_branding_logo(self._asset_root)
        old_handles = list(getattr(dlg, "_win32_hicons", ()) or ())
        h_big, h_small, icon_photo = _apply_win32_window_icons(dlg, ico, logo)
        new_handles = [h for h in (h_big, h_small) if h]
        dlg._win32_hicons = new_handles
        if icon_photo is not None:
            dlg._window_icon_photo = icon_photo
        if old_handles:
            _destroy_win32_hicons(old_handles)
        self._apply_manager_display_affinity(dlg)
        if not getattr(dlg, "_win32_hicon_cleanup_bound", False):
            dlg._win32_hicon_cleanup_bound = True

            def _cleanup_hicons(event=None, _d=dlg):
                if event is not None and getattr(event, "widget", None) is not _d:
                    return
                handles = list(getattr(_d, "_win32_hicons", ()) or ())
                _d._win32_hicons = []
                if handles:
                    _destroy_win32_hicons(handles)

            try:
                dlg.bind("<Destroy>", _cleanup_hicons, add="+")
            except Exception:
                pass

    def _present_modal_dialog(
        self,
        dlg,
        *,
        min_width: int,
        min_height: int,
        pad_w: int = 0,
        pad_h: int = 0,
        hide_minmax: bool = True,
        modal: bool = False,
    ) -> tuple[int, int, int, int]:
        """Position, style, and map a withdrawn Toplevel cleanly with zero white flash or jump."""
        dw, dh, wx, wy = _center_geometry_over_parent(
            dlg,
            self.window,
            min_width,
            min_height,
            pad_w=pad_w,
            pad_h=pad_h,
        )
        try:
            dlg.geometry(f"{dw}x{dh}{wx:+d}{wy:+d}")
        except Exception:
            dlg.geometry(f"{dw}x{dh}")
        self._apply_dialog_chrome_and_icons(dlg, hide_minmax=hide_minmax)
        try:
            dlg.update_idletasks()
            _lift_all_rounded_cards(dlg, redraw_cards=True)
            dlg.deiconify()
            dlg.update_idletasks()
            self._apply_dialog_chrome_and_icons(dlg, hide_minmax=hide_minmax)
            _lift_all_rounded_cards(dlg, redraw_cards=True)
            _redraw_win32_window_tree(dlg, erase=True)
            dlg.after(65, lambda: _lift_all_rounded_cards(dlg, redraw_cards=False))
            dlg.lift()
            if modal:
                try:
                    dlg.grab_set()
                except Exception:
                    pass
            try:
                dlg.focus_force()
            except Exception:
                pass
        except Exception:
            pass
        return (dw, dh, wx, wy)

    def _close_donate_dialog(self) -> None:
        dlg = getattr(self, "_donate_dialog", None)
        self._donate_dialog = None
        self._donate_qr_photos.clear()
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    dlg.destroy()
            except Exception:
                pass

    def open_donate_dialog(self):
        """Open a cozy Petit Planet themed modal showing both scannable Donate QR codes only."""
        tk = self._tk
        p = self._palette
        self._close_donate_dialog()

        dlg = tk.Toplevel(self.window)
        dlg.withdraw()
        self._donate_dialog = dlg
        dlg._donate_qr_photos = []
        dlg.title("PEP HUD")
        dlg.configure(bg=p.window_bg)
        try:
            if self.window.state() != "withdrawn":
                dlg.transient(self.window)
        except Exception:
            pass
        dlg.resizable(False, False)
        dlg.protocol("WM_DELETE_WINDOW", self._close_donate_dialog)

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True, padx=18, pady=16)

        tk.Label(
            outer,
            text=f"✦  {self._t('settings.donate_title')}",
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 13, "bold"),
        ).pack(anchor="w")

        tk.Label(
            outer,
            text=self._t("settings.donate_note"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
            wraplength=510,
            justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(5, 14))

        qr_row = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        qr_row.pack(fill="x", pady=(0, 14))
        qr_row.columnconfigure(0, weight=1, uniform="qrcol")
        qr_row.columnconfigure(1, weight=1, uniform="qrcol")

        self._donate_qr_photos.clear()
        qr_target_w, qr_target_h = 216, 243
        missing_qr_hint = self._t("settings.donate_qr_missing")
        for col_i, (provider, title_key) in enumerate((
            ("mbbank", "settings.donate_qr_mbbank"),
            ("momo", "settings.donate_qr_momo"),
        )):
            card = self._ui["RoundedCard"](qr_row, palette=p, parent_bg=p.window_bg, padx=12, pady=12)
            card.grid(row=0, column=col_i, sticky="nsew", padx=(0, 7) if col_i == 0 else (7, 0))
            tk.Label(
                card.body,
                text=self._t(title_key),
                bg=p.card_bg,
                fg=p.accent_gold if p.is_dark else p.badge_fg,
                font=(p.font_family, 10, "bold"),
            ).pack(pady=(0, 8))

            qr_path = resolve_donate_qr(provider, self._asset_root) or resolve_donate_qr(provider, None)
            photo = None
            if qr_path is not None and qr_path.is_file() and pil_available():
                try:
                    from PIL import Image, ImageTk

                    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
                    with Image.open(qr_path) as raw_qr:
                        fitted = raw_qr.convert("RGB").resize((qr_target_w, qr_target_h), resample)
                        photo = ImageTk.PhotoImage(fitted, master=dlg)
                except Exception:
                    photo = None
            frame_white = tk.Frame(card.body, bg="#FFFFFF", bd=0, highlightthickness=1, highlightbackground=p.card_border)
            frame_white.pack()
            if photo is not None:
                self._donate_qr_photos.append(photo)
                dlg._donate_qr_photos.append(photo)
                qr_lbl = tk.Label(frame_white, image=photo, bg="#FFFFFF", bd=0)
                qr_lbl._photo = photo
                qr_lbl.pack(padx=4, pady=4)
            else:
                tk.Label(
                    frame_white,
                    text=f"{self._t(title_key)}\n\n{missing_qr_hint}",
                    bg="#FFFFFF",
                    fg="#2F2319",
                    width=24,
                    height=12,
                    wraplength=196,
                    justify="center",
                    font=(p.font_family, 9),
                ).pack(padx=8, pady=8)

        footer = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x")

        gh_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.donate_open_github"),
            command=lambda: self.open_external_url(DONATE_URL),
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=34,
            min_width=150,
            padx=14,
        )
        gh_btn.pack(side="left")

        close_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.donate_close"),
            command=self._close_donate_dialog,
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=34,
            min_width=92,
            padx=16,
        )
        close_btn.pack(side="right")

        dlg.bind("<Escape>", lambda _e: self._close_donate_dialog())
        self._present_modal_dialog(
            dlg,
            min_width=540,
            min_height=410,
            hide_minmax=True,
            modal=False,
        )
        return dlg

    # ------------------------------------------------------------------
    # 1-Click Cozy Feedback / Feature Suggestion Modal (GitHub Issues Relay)
    # ------------------------------------------------------------------

    def build_feedback_preview_for_ui(
        self,
        *,
        feedback_type: str = "feature",
        summary: str = "",
        details: str = "",
    ) -> DiagnosticPreview:
        """Build a minimal, strictly redacted Feedback payload (no heavy error logs)."""
        return build_feedback_preview(
            feedback_type=feedback_type,
            user_summary=summary,
            user_details=details,
            data_dir=self.data_dir,
            app_root=self.app_root,
            app_version=APP_VERSION,
            ui_language=self.language,
        )

    def _close_feedback_dialog(self) -> None:
        dlg = getattr(self, "_feedback_dialog", None)
        self._feedback_dialog = None
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    try:
                        dlg.grab_release()
                    except Exception:
                        pass
                    dlg.destroy()
            except Exception:
                pass

    def open_feedback_dialog(self, *, show: bool = True):
        """Open a lightweight Cozy Feedback Dialog submitting directly to GitHub Issues."""
        if self._closed:
            return None
        self._close_feedback_dialog()
        tk = self._tk
        p = self._palette

        dlg = tk.Toplevel(self.window)
        self._feedback_dialog = dlg
        dlg.withdraw()
        dlg.title(self._t("feedback.title"))
        dlg.configure(bg=p.window_bg)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        dlg.protocol("WM_DELETE_WINDOW", self._close_feedback_dialog)
        try:
            ico = self._branding_ico or resolve_branding_icon(self._asset_root)
            if ico is not None and ico.is_file():
                dlg.iconbitmap(default=str(ico))
        except Exception:
            pass

        state_box: dict[str, Any] = {
            "type": "feature",
            "busy": False,
            "issue_url": "",
        }
        title_var = tk.StringVar(value="")
        status_var = tk.StringVar(value="")
        issue_link_var = tk.StringVar(value="")

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True, padx=18, pady=16)

        hdr = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        hdr.pack(fill="x", pady=(0, 10))
        tk.Label(
            hdr,
            text=self._t("feedback.title"),
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 12, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            hdr,
            text=self._t("feedback.subtitle"),
            bg=p.window_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=470,
            justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(2, 0))

        # 4 clean type selector pills
        tk.Label(
            outer,
            text=self._t("feedback.type_label"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 5))
        type_row = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        type_row.pack(fill="x", pady=(0, 10))
        type_btns: dict[str, Any] = {}

        def _select_type(tkey: str) -> None:
            state_box["type"] = tkey
            for k, b in type_btns.items():
                act = k == tkey
                try:
                    b.configure(variant="primary" if act else "secondary", bold=act)
                except Exception:
                    pass

        for tkey in FEEDBACK_TYPES:
            act = tkey == state_box["type"]
            tbtn = self._ui["CozyCapsuleButton"](
                type_row,
                text=self._t(f"feedback.type_{tkey}"),
                command=lambda k=tkey: _select_type(k),
                palette=p,
                variant="primary" if act else "secondary",
                parent_bg=p.window_bg,
                height=28,
                min_width=86,
                padx=10,
                font_size=8,
                bold=act,
            )
            tbtn.pack(side="left", padx=(0, 6))
            type_btns[tkey] = tbtn

        # Short title input
        tk.Label(
            outer,
            text=self._t("feedback.summary_label"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 4))
        title_entry = self._ui["CozyEntry"](
            outer,
            textvariable=title_var,
            palette=p,
            parent_bg=p.window_bg,
            placeholder=self._t("feedback.summary_placeholder"),
            width=48,
            height=34,
        )
        title_entry.pack(fill="x", pady=(0, 10))

        # Description textarea
        tk.Label(
            outer,
            text=self._t("feedback.details_label"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 4))
        desc_wrap = tk.Frame(
            outer, bg=p.input_bg, bd=0, highlightthickness=1, highlightbackground=p.input_border,
        )
        desc_wrap.pack(fill="both", expand=True, pady=(0, 8))
        desc_text = tk.Text(
            desc_wrap,
            height=5,
            wrap="word",
            bd=0,
            highlightthickness=0,
            bg=p.input_bg,
            fg=p.fg,
            insertbackground=p.accent_gold,
            selectbackground=p.tree_sel_bg,
            selectforeground=p.tree_sel_fg,
            font=(p.font_family, 9),
            padx=8,
            pady=6,
        )
        desc_text.pack(fill="both", expand=True)

        # Privacy reassurance line (zero logs / zero UID / zero personal paths)
        tk.Label(
            outer,
            text=self._t("feedback.privacy_note"),
            bg=p.window_bg,
            fg=p.status_green_fg,
            font=(p.font_family, 8),
            wraplength=470,
            justify="left",
            anchor="w",
        ).pack(anchor="w", pady=(0, 6))

        status_lbl = tk.Label(
            outer,
            textvariable=status_var,
            bg=p.window_bg,
            fg=p.accent_gold if p.is_dark else p.badge_fg,
            font=(p.font_family, 9),
            wraplength=470,
            justify="left",
            anchor="w",
        )
        status_lbl.pack(fill="x", pady=(0, 2))

        link_lbl = tk.Label(
            outer,
            textvariable=issue_link_var,
            bg=p.window_bg,
            fg=p.accent_gold if p.is_dark else p.badge_fg,
            font=(p.font_family, 9, "underline"),
            cursor="hand2",
            anchor="w",
        )

        def _open_created_link(_e=None) -> None:
            url = str(state_box.get("issue_url") or "").strip()
            if url:
                self.open_external_url(url)

        link_lbl.bind("<Button-1>", _open_created_link)

        def _build_current_preview() -> DiagnosticPreview:
            raw_title = "" if getattr(title_entry, "_showing_placeholder", False) else title_entry.entry.get()
            raw_desc = desc_text.get("1.0", "end-1c")
            return self.build_feedback_preview_for_ui(
                feedback_type=state_box["type"],
                summary=raw_title,
                details=raw_desc,
            )

        def _on_open_github_fallback() -> None:
            prev = _build_current_preview()
            url = build_feedback_fallback_url(prev)
            self.open_external_url(url)
            status_var.set(self._t("feedback.fallback_opened"))

        def _on_submit() -> None:
            if state_box["busy"]:
                return
            raw_title = "" if getattr(title_entry, "_showing_placeholder", False) else title_entry.entry.get().strip()
            raw_desc = desc_text.get("1.0", "end-1c").strip()
            if not raw_title and not raw_desc:
                status_var.set(self._t("feedback.empty_error"))
                return
            preview = self.build_feedback_preview_for_ui(
                feedback_type=state_box["type"],
                summary=raw_title or raw_desc[:80],
                details=raw_desc,
            )
            state_box["busy"] = True
            submit_btn.configure(state="disabled")
            status_var.set(self._t("feedback.submitting"))

            def _worker() -> None:
                try:
                    res = self._issue_reporter.submit_issue_via_relay(
                        preview,
                        consent_confirmed=True,
                        is_crash=False,
                        export_zip_bundle=False,
                        locale=self.language,
                        app_root=self.app_root,
                    )

                    def _done_ok() -> None:
                        state_box["busy"] = False
                        if not dlg.winfo_exists():
                            return
                        submit_btn.configure(state="normal")
                        state_box["issue_url"] = res.issue_url
                        msg = self._t("feedback.submit_success")
                        status_var.set(msg)
                        self._status_bar_var.set(msg)
                        issue_link_var.set(res.issue_url)
                        if not link_lbl.winfo_manager():
                            link_lbl.pack(anchor="w", pady=(0, 6))

                    self._dispatch_to_ui(_done_ok)
                except DuplicateSubmissionError as exc:
                    def _done_dup() -> None:
                        state_box["busy"] = False
                        if not dlg.winfo_exists():
                            return
                        submit_btn.configure(state="normal")
                        status_var.set(self._t("report_issue.duplicate_blocked"))
                        if exc.existing_url:
                            state_box["issue_url"] = exc.existing_url
                            issue_link_var.set(exc.existing_url)
                            if not link_lbl.winfo_manager():
                                link_lbl.pack(anchor="w", pady=(0, 6))

                    self._dispatch_to_ui(_done_dup)
                except Exception as exc:
                    safe_err = redact_log_text(str(exc)) or type(exc).__name__

                    def _done_err() -> None:
                        state_box["busy"] = False
                        if not dlg.winfo_exists():
                            return
                        submit_btn.configure(state="normal")
                        status_var.set(self._t("feedback.submit_failed", error=safe_err))

                    self._dispatch_to_ui(_done_err)

            threading.Thread(target=_worker, name="pep-hud-feedback-submit", daemon=True).start()

        footer = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x", pady=(6, 0))

        fallback_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("feedback.fallback_btn"),
            command=_on_open_github_fallback,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=34,
            min_width=136,
            padx=12,
            lead_icon="github",
            font_size=8,
        )
        fallback_btn.pack(side="left")

        submit_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("feedback.submit_btn"),
            command=_on_submit,
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=34,
            min_width=118,
            padx=16,
            lead_icon="feedback",
            font_size=9,
            bold=True,
        )
        submit_btn.pack(side="right")

        close_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("report_issue.close"),
            command=self._close_feedback_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=34,
            min_width=76,
            padx=12,
            font_size=9,
        )
        close_btn.pack(side="right", padx=(0, 8))

        dlg._feedback_type_btns = type_btns
        dlg._feedback_title_entry = title_entry
        dlg._feedback_desc_text = desc_text
        dlg._feedback_status_var = status_var
        dlg._feedback_state = state_box
        dlg._btn_submit = submit_btn
        dlg._btn_fallback = fallback_btn
        dlg._btn_close = close_btn
        dlg.bind("<Escape>", lambda _e: self._close_feedback_dialog())

        if show:
            self._present_modal_dialog(
                dlg,
                min_width=520,
                min_height=390,
                pad_w=10,
                pad_h=8,
                hide_minmax=True,
                modal=False,
            )
        else:
            dlg.update_idletasks()
            _lift_all_rounded_cards(dlg, redraw_cards=True)
        return dlg

    # ------------------------------------------------------------------
    # Privacy-Redacted GitHub Issue Reporter Modal (OAuth Device Flow + ZIP Fallback)
    # ------------------------------------------------------------------

    def _close_report_issue_dialog(self) -> None:
        stop_ev = getattr(self, "_report_auth_cancel", None)
        if stop_ev is not None:
            stop_ev.set()
            self._report_auth_cancel = None
        dlg = getattr(self, "_report_issue_dialog", None)
        self._report_issue_dialog = None
        was_crash = bool(getattr(dlg, "_is_crash_notice", False)) if dlg is not None else False
        if was_crash:
            self._pending_crash_record = None
            try:
                clear_pending_crash_report(self.data_dir, archive=True)
            except Exception:
                pass
        if dlg is not None:
            try:
                dlg.destroy()
            except Exception:
                pass

    def build_issue_preview(
        self,
        *,
        category: str = DEFAULT_ISSUE_CATEGORY,
        summary: str = "",
        details: str = "",
    ) -> DiagnosticPreview:
        """Build a strictly redacted diagnostic & GitHub Issue preview."""
        return build_redacted_diagnostic_preview(
            category=category,
            user_summary=summary,
            user_details=details,
            data_dir=self.data_dir,
            app_root=self.app_root,
            app_version=APP_VERSION,
            edition=self.edition,
            app_language=self.language,
            game_language=self.game_language,
            detected_game_language=getattr(self, "_detected_game_language", None),
            theme=self.theme,
        )

    def submit_issue_report(
        self,
        preview: DiagnosticPreview,
        *,
        consent_confirmed: bool,
        export_zip_bundle: bool = False,
        is_crash: bool = False,
    ) -> IssueSubmitResult:
        """Submit a previewed, consented issue via the 1-click anonymous PEP HUD relay."""
        return self._issue_reporter.submit_issue_via_relay(
            preview,
            consent_confirmed=consent_confirmed,
            is_crash=is_crash,
            export_zip_bundle=export_zip_bundle,
            locale=self.language,
            app_root=self.app_root,
        )

    def export_issue_fallback(
        self,
        preview: DiagnosticPreview,
        *,
        consent_confirmed: bool,
        open_browser: bool = True,
    ) -> IssueSubmitResult:
        """Offline/fallback path: export redacted ZIP and open pre-filled GitHub Issue URL."""
        result = self._issue_reporter.create_offline_fallback(
            preview,
            consent_confirmed=consent_confirmed,
        )
        if open_browser and result.issue_url:
            self.open_external_url(result.issue_url)
        return result

    def _schedule_pending_crash_prompt(self) -> None:
        if self._closed or self._pending_crash_record is None:
            return
        prev_job = getattr(self, "_crash_prompt_job", None)
        if prev_job is not None:
            try:
                self.root.after_cancel(prev_job)
            except Exception:
                pass
            self._crash_prompt_job = None
        try:
            self._crash_prompt_job = self.root.after(
                self._crash_prompt_delay_ms,
                self._flush_pending_crash_prompt,
            )
        except Exception:
            self._crash_prompt_job = None

    def _flush_pending_crash_prompt(self) -> None:
        self._crash_prompt_job = None
        if (
            self._closed
            or self._hidden_to_tray
            or self._onboarding_in_progress
            or self._onboarding_deferred
        ):
            return
        record = self._pending_crash_record
        self._pending_crash_record = None
        if record is not None:
            self._trigger_auto_crash_report(record)

    def _trigger_auto_crash_report(self, record: CrashReportRecord):
        """Open Issue Reporter for a detected crash with single-dialog & cooldown guards."""
        if self._closed:
            return None
        if self._hidden_to_tray or self._onboarding_in_progress or self._onboarding_deferred:
            self._pending_crash_record = record
            return None
        existing = getattr(self, "_report_issue_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    return None
            except Exception:
                pass
        now = time.monotonic()
        if (
            record.crash_id == getattr(self, "_last_auto_crash_id", None)
            and (now - getattr(self, "_last_auto_crash_mono", -1e9)) < getattr(self, "_auto_crash_cooldown_seconds", 30.0)
        ):
            return None
        if (now - getattr(self, "_last_auto_crash_mono", -1e9)) < 5.0:
            return None
        self._last_auto_crash_mono = now
        self._last_auto_crash_id = record.crash_id
        clear_pending_crash_report(self.data_dir, expected_crash_id=record.crash_id, archive=True)
        prefill_summary, prefill_details = record.format_prefill(self.language)
        return self.open_report_issue_dialog(
            initial_category="crash",
            initial_summary=prefill_summary,
            initial_details=prefill_details,
            crash_notice=True,
        )

    def open_report_issue_dialog(
        self,
        *,
        initial_category: str = DEFAULT_ISSUE_CATEGORY,
        initial_summary: str = "",
        initial_details: str = "",
        crash_notice: bool = False,
    ):
        """Open the privacy-first Report Issue modal (preview -> consent -> GitHub API / ZIP fallback)."""
        tk = self._tk
        ttk = self._ttk
        p = self._palette

        existing = getattr(self, "_report_issue_dialog", None)
        if existing is not None:
            try:
                if existing.winfo_exists():
                    existing.deiconify()
                    existing.lift()
                    existing.focus_force()
                    return existing
            except Exception:
                pass

        dlg = tk.Toplevel(self.window)
        dlg._is_crash_notice = bool(crash_notice)
        self._report_issue_dialog = dlg
        self._report_auth_cancel = None
        dlg.withdraw()
        dlg.title("PEP HUD")
        dlg.configure(bg=p.window_bg)
        dlg.transient(self.window)
        dlg.resizable(True, True)
        dlg.minsize(620, 560)
        dlg.protocol("WM_DELETE_WINDOW", self._close_report_issue_dialog)
        if sys.platform == "win32" and self._branding_ico is not None and self._branding_ico.is_file():
            try:
                dlg.iconbitmap(str(self._branding_ico))
            except Exception:
                pass

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True, padx=18, pady=14)

        tk.Label(
            outer,
            text=self._t("report_issue.crash_dialog_title" if crash_notice else "report_issue.title"),
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 13, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            outer,
            text=self._t("report_issue.subtitle"),
            bg=p.window_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
            justify="left",
            wraplength=600,
        ).pack(fill="x", pady=(2, 8 if crash_notice else 10))

        if crash_notice:
            banner_bg = "#3B2F18" if p.is_dark else "#FEF3C7"
            banner_fg = "#FDE68A" if p.is_dark else "#92400E"
            tk.Label(
                outer,
                text=self._t("report_issue.crash_detected_banner"),
                bg=banner_bg,
                fg=banner_fg,
                font=(p.font_family, 8, "bold"),
                anchor="w",
                justify="left",
                wraplength=590,
                padx=10,
                pady=6,
            ).pack(fill="x", pady=(0, 10))

        # Category + Summary row (6 player-friendly choices, default = "general")
        cat_display_to_key = {
            self._t(f"report_issue.cat_{key}"): key for key, _lbl in ISSUE_CATEGORIES
        }
        cat_key_to_display = {key: disp for disp, key in cat_display_to_key.items()}
        cat_labels = tuple(cat_display_to_key.keys())
        norm_init_cat = normalize_issue_category(initial_category)
        cat_var = tk.StringVar(value=cat_key_to_display.get(norm_init_cat, cat_labels[0]))
        summary_var = tk.StringVar(value=str(initial_summary or ""))
        consent_var = tk.BooleanVar(value=False)
        attach_zip_var = tk.BooleanVar(value=False)
        status_var = tk.StringVar(value="")
        state_box: dict[str, Any] = {"preview": None, "busy": False}

        form_row = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        form_row.pack(fill="x", pady=(0, 8))

        cat_col = tk.Frame(form_row, bg=p.window_bg, bd=0, highlightthickness=0)
        cat_col.pack(side="left", padx=(0, 12))
        tk.Label(
            cat_col, text=self._t("report_issue.category_label"),
            bg=p.window_bg, fg=p.fg_secondary, font=(p.font_family, 9, "bold"), anchor="w",
        ).pack(anchor="w", pady=(0, 3))
        cat_combo = self._ui["CozyDropdown"](
            cat_col,
            textvariable=cat_var,
            values=cat_labels,
            palette=p,
            parent_bg=p.window_bg,
            width=225,
        )
        cat_combo.pack(anchor="w")

        sum_col = tk.Frame(form_row, bg=p.window_bg, bd=0, highlightthickness=0)
        sum_col.pack(side="left", fill="x", expand=True)
        tk.Label(
            sum_col, text=self._t("report_issue.summary_label"),
            bg=p.window_bg, fg=p.fg_secondary, font=(p.font_family, 9, "bold"), anchor="w",
        ).pack(anchor="w", pady=(0, 3))
        summary_entry = self._ui["CozyEntry"](
            sum_col,
            textvariable=summary_var,
            palette=p,
            parent_bg=p.window_bg,
            placeholder=self._t("report_issue.summary_placeholder"),
            width=36,
            height=34,
        )
        summary_entry.pack(fill="x", expand=True)

        # Optional Details text box
        tk.Label(
            outer, text=self._t("report_issue.details_label"),
            bg=p.window_bg, fg=p.fg_secondary, font=(p.font_family, 9, "bold"), anchor="w",
        ).pack(anchor="w", pady=(0, 3))
        details_wrap = tk.Frame(
            outer, bg=p.input_bg, bd=0, highlightthickness=1, highlightbackground=p.input_border,
        )
        details_wrap.pack(fill="x", pady=(0, 10))
        details_text = tk.Text(
            details_wrap,
            height=3,
            wrap="word",
            bd=0,
            highlightthickness=0,
            bg=p.input_bg,
            fg=p.fg,
            insertbackground=p.accent_gold,
            selectbackground=p.tree_sel_bg,
            selectforeground=p.tree_sel_fg,
            font=(p.font_family, 9),
            padx=8,
            pady=6,
        )
        details_text.pack(fill="x", expand=True)
        if initial_details:
            details_text.insert("1.0", str(initial_details))

        # Redacted Preview Header + Read-Only Text
        prev_hdr = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        prev_hdr.pack(fill="x", pady=(0, 4))
        tk.Label(
            prev_hdr,
            text=self._t("report_issue.preview_label"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        prev_wrap = tk.Frame(
            outer, bg=p.tree_bg, bd=0, highlightthickness=1, highlightbackground=p.card_border,
        )
        prev_wrap.pack(fill="both", expand=True, pady=(0, 10))
        preview_text = tk.Text(
            prev_wrap,
            height=11,
            wrap="word",
            bd=0,
            highlightthickness=0,
            bg=p.tree_bg,
            fg=p.fg,
            selectbackground=p.tree_sel_bg,
            selectforeground=p.tree_sel_fg,
            font=("Consolas", 8),
            padx=8,
            pady=6,
            state="disabled",
        )
        self._create_auto_hide_scrollbar(prev_wrap, target=preview_text, slot_bg=p.input_bg)
        preview_text.pack(side="left", fill="both", expand=True)

        def _refresh_preview(_e=None) -> DiagnosticPreview:
            cat_key = cat_display_to_key.get(cat_var.get(), DEFAULT_ISSUE_CATEGORY)
            summary_raw = "" if getattr(summary_entry, "_showing_placeholder", False) else summary_entry.entry.get()
            details_raw = details_text.get("1.0", "end-1c")
            prev = self.build_issue_preview(category=cat_key, summary=summary_raw, details=details_raw)
            state_box["preview"] = prev
            preview_text.configure(state="normal")
            preview_text.delete("1.0", "end")
            preview_text.insert("1.0", f"Title: {prev.title}\nLabels: {', '.join(prev.labels)}\n\n{prev.body_markdown}")
            preview_text.configure(state="disabled")
            return prev

        refresh_prev_btn = self._ui["CozyCapsuleButton"](
            prev_hdr,
            text=self._t("report_issue.refresh_preview"),
            command=_refresh_preview,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=26,
            min_width=104,
            padx=10,
            font_size=8,
        )
        refresh_prev_btn.pack(side="right")

        cat_combo.bind("<<ComboboxSelected>>", _refresh_preview)
        summary_entry.entry.bind("<KeyRelease>", _refresh_preview, add="+")
        details_text.bind("<KeyRelease>", _refresh_preview, add="+")

        # Consent + Optional ZIP checkboxes (localized ON/OFF toggle labels)
        toggle_on_txt = self._t("settings.toggle_on")
        toggle_off_txt = self._t("settings.toggle_off")

        consent_row = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        consent_row.pack(fill="x", pady=(0, 4))
        consent_toggle = self._ui["CozyToggleSwitch"](
            consent_row,
            variable=consent_var,
            palette=p,
            parent_bg=p.window_bg,
            on_text=toggle_on_txt,
            off_text=toggle_off_txt,
        )
        consent_toggle.pack(side="left", padx=(0, 8))
        consent_lbl = tk.Label(
            consent_row, text=self._t("report_issue.consent_label"),
            bg=p.window_bg, fg=p.fg, font=(p.font_family, 9, "bold"), anchor="w", cursor="hand2",
        )
        consent_lbl.pack(side="left", fill="x", expand=True)
        consent_lbl.bind("<ButtonRelease-1>", lambda _e: consent_toggle._toggle())

        zip_row = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        zip_row.pack(fill="x", pady=(0, 8))
        attach_zip_toggle = self._ui["CozyToggleSwitch"](
            zip_row,
            variable=attach_zip_var,
            palette=p,
            parent_bg=p.window_bg,
            on_text=toggle_on_txt,
            off_text=toggle_off_txt,
        )
        attach_zip_toggle.pack(side="left", padx=(0, 8))
        zip_lbl = tk.Label(
            zip_row, text=self._t("report_issue.attach_zip_label"),
            bg=p.window_bg, fg=p.fg_secondary, font=(p.font_family, 9), anchor="w", cursor="hand2",
        )
        zip_lbl.pack(side="left", fill="x", expand=True)
        zip_lbl.bind("<ButtonRelease-1>", lambda _e: attach_zip_toggle._toggle())

        status_lbl = tk.Label(
            outer, textvariable=status_var, bg=p.window_bg, fg=p.accent_gold if p.is_dark else p.badge_fg,
            font=(p.font_family, 9), anchor="w", justify="left", wraplength=600,
        )
        status_lbl.pack(fill="x", pady=(0, 4))

        issue_link_var = tk.StringVar(value="")
        issue_link_box: dict[str, str] = {"url": ""}

        def _open_created_issue(_e=None) -> None:
            if issue_link_box["url"]:
                self.open_external_url(issue_link_box["url"])

        issue_link_lbl = tk.Label(
            outer,
            textvariable=issue_link_var,
            bg=p.window_bg,
            fg=p.accent_gold if p.is_dark else "#1D4ED8",
            cursor="hand2",
            font=(p.font_family, 9, "underline"),
            anchor="w",
            justify="left",
            wraplength=600,
        )
        issue_link_lbl.bind("<Button-1>", _open_created_issue)
        issue_link_lbl.pack(fill="x", pady=(0, 8))

        def _on_submit() -> None:
            if state_box["busy"]:
                return
            prev = _refresh_preview()
            if not bool(consent_var.get()):
                status_var.set(self._t("report_issue.consent_required"))
                return
            state_box["busy"] = True
            submit_btn.configure(state="disabled")
            status_var.set(self._t("report_issue.submitting"))
            want_zip = bool(attach_zip_var.get())

            def _submit_worker() -> None:
                try:
                    res = self.submit_issue_report(
                        prev,
                        consent_confirmed=True,
                        export_zip_bundle=want_zip,
                        is_crash=bool(crash_notice),
                    )

                    def _ok() -> None:
                        state_box["busy"] = False
                        submit_btn.configure(state="normal")
                        msg = self._t("report_issue.submit_success", number=res.issue_number or "?", url=res.issue_url)
                        status_var.set(msg)
                        issue_link_box["url"] = res.issue_url
                        issue_link_var.set(
                            f"#{res.issue_number} — {res.issue_url}" if res.issue_number else res.issue_url
                        )
                        dlg._issue_link_url = res.issue_url
                        if crash_notice:
                            self._pending_crash_record = None
                            try:
                                clear_pending_crash_report(self.data_dir, archive=True)
                            except Exception:
                                pass
                        self._status_bar_var.set(msg)
                        if not getattr(self, "_closed", False):
                            try:
                                dlg.after(1100, _close)
                            except Exception:
                                pass

                    self._dispatch_to_ui(_ok)
                except DuplicateSubmissionError as exc:
                    url = exc.existing_url or ""
                    self._dispatch_to_ui(lambda u=url: (
                        state_box.__setitem__("busy", False),
                        submit_btn.configure(state="normal"),
                        status_var.set(self._t("report_issue.duplicate_blocked", url=u)),
                    ))
                except IssueRelayError as exc:
                    err_txt = str(exc)
                    self._dispatch_to_ui(lambda m=err_txt: (
                        state_box.__setitem__("busy", False),
                        submit_btn.configure(state="normal"),
                        status_var.set(m),
                    ))
                except GitHubApiError as exc:
                    err_txt = str(exc)
                    self._dispatch_to_ui(lambda m=err_txt: (
                        state_box.__setitem__("busy", False),
                        submit_btn.configure(state="normal"),
                        status_var.set(self._t("report_issue.api_failed_fallback", error=m)),
                    ))

            threading.Thread(target=_submit_worker, name="pep-issue-relay-submit", daemon=True).start()

        def _on_fallback() -> None:
            prev = _refresh_preview()
            if not bool(consent_var.get()):
                status_var.set(self._t("report_issue.consent_required"))
                return
            res = self.export_issue_fallback(prev, consent_confirmed=True, open_browser=True)
            fname = res.zip_path.name if res.zip_path is not None else "report.zip"
            msg = self._t("report_issue.fallback_success", filename=fname)
            status_var.set(msg)
            self._status_bar_var.set(msg)

        # Action footer
        footer = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x")

        fallback_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("report_issue.fallback_btn"),
            command=_on_fallback,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=34,
            min_width=152,
            padx=12,
        )
        fallback_btn.pack(side="left")

        close_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("report_issue.close"),
            command=self._close_report_issue_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=34,
            min_width=84,
            padx=12,
        )
        close_btn.pack(side="right", padx=(8, 0))

        submit_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("report_issue.submit_btn"),
            command=_on_submit,
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=34,
            min_width=148,
            padx=14,
        )
        submit_btn.pack(side="right")

        # Expose dialog handles cleanly for automated UI tests
        dlg._cat_var = cat_var
        dlg._cat_display_to_key = cat_display_to_key
        dlg._summary_var = summary_var
        dlg._details_text = details_text
        dlg._consent_var = consent_var
        dlg._attach_zip_var = attach_zip_var
        dlg._consent_toggle = consent_toggle
        dlg._attach_zip_toggle = attach_zip_toggle
        dlg._status_var = status_var
        dlg._issue_link_var = issue_link_var
        dlg._issue_link_lbl = issue_link_lbl
        dlg._issue_link_url = ""
        dlg._preview_text = preview_text
        dlg._refresh_preview = _refresh_preview
        dlg._on_submit = _on_submit
        dlg._on_fallback = _on_fallback
        dlg._crash_notice = bool(crash_notice)

        _refresh_preview()
        dlg.bind("<Escape>", lambda _e: self._close_report_issue_dialog())
        self._present_modal_dialog(
            dlg,
            min_width=650,
            min_height=600,
            hide_minmax=False,
            modal=False,
        )
        return dlg

    def _sync_update_status_visibility(self) -> None:
        divider = getattr(self, "_update_divider", None)
        use_before = False
        if divider is not None:
            try:
                use_before = bool(divider.winfo_exists())
            except Exception:
                use_before = False
        pack_before = {"before": divider} if use_before else {}
        if hasattr(self, "_update_progress_frame"):
            if self._update_progress_visible:
                self._update_progress_frame.pack(fill="x", pady=(10, 0), **pack_before)
            else:
                self._update_progress_frame.pack_forget()
        if not hasattr(self, "_update_status_lbl"):
            return
        try:
            p = self._palette
            if self._update_error_visible:
                self._update_status_lbl.configure(fg=p.danger_fg)
            elif self._has_ready_staged_update():
                self._update_status_lbl.configure(fg=p.status_green_fg)
            else:
                self._update_status_lbl.configure(fg=p.muted)
        except Exception:
            pass
        if self._update_status_var.get().strip() and not self._update_progress_visible:
            self._update_status_lbl.pack(anchor="w", pady=(8, 0), **pack_before)
        else:
            self._update_status_lbl.pack_forget()

    def select_settings_section(self, section: str) -> None:
        """Switch active panel inside the HoYoPlay Settings left sub-nav atomically."""
        self._flush_pending_settings_saves()
        requested_subtab: str | None = None
        if section in ("hud", "hud_overlay"):
            section = "hud_overlay"
        elif section in ("row3", "status_bar"):
            section = "hud_overlay"
            requested_subtab = "status_bar"
        elif section == "noti_orders":
            section = "hud_overlay"
            requested_subtab = "noti_orders"
        elif section == "hotkeys":
            section = "hud_overlay"
            requested_subtab = "hotkeys"
        if section not in self._settings_panels:
            section = "general"
        prev_section = getattr(self, "_active_settings_section", None)
        already_mapped = (
            prev_section == section
            and section in self._settings_panels
            and bool(self._settings_panels[section].winfo_manager())
        )
        self._active_settings_section = section
        with self._atomic_redraw():
            title_lbl = getattr(self, "_settings_page_title_lbl", None)
            if title_lbl is not None:
                title_lbl.configure(text=self._settings_section_title(section))
            subtitle_lbl = getattr(self, "_settings_page_subtitle_lbl", None)
            if subtitle_lbl is not None:
                spec = SETTINGS_SECTION_BY_KEY.get(section)
                subtitle_txt = self._t(spec.subtitle_key) if spec is not None else self._t("settings.settings_subtitle")
                subtitle_lbl.configure(text=subtitle_txt)
            if not already_mapped:
                for key, panel in self._settings_panels.items():
                    if key == section:
                        panel.pack(fill="x", anchor="n")
                    else:
                        panel.pack_forget()
            pinned_host = getattr(self, "_settings_pinned_bar_host", None)
            pinned_bar = getattr(self, "_hud_pinned_tab_bar", None)
            scroll_row = getattr(self, "_settings_right_scroll_row", None)
            if pinned_bar is not None:
                try:
                    if section == "hud_overlay":
                        if pinned_host is not None and not pinned_host.winfo_manager():
                            if scroll_row is not None and scroll_row.winfo_manager():
                                pinned_host.pack(side="top", fill="x", before=scroll_row)
                            else:
                                pinned_host.pack(side="top", fill="x")
                        if not pinned_bar.winfo_manager():
                            pinned_bar.pack(fill="x", pady=(0, 10))
                    else:
                        if pinned_bar.winfo_manager():
                            pinned_bar.pack_forget()
                        if pinned_host is not None and pinned_host.winfo_manager():
                            pinned_host.pack_forget()
                except Exception:
                    pass
            if section == "hud_overlay":
                if requested_subtab is not None:
                    self.select_hud_subtab(requested_subtab)
                elif self._active_hud_subtab == "status_bar":
                    self._reflow_row3_grid()
            elif section == "error_log":
                self.refresh_diagnostics()
                self.refresh_error_log()
            elif section == "cleanup":
                self.refresh_cleanup_preview()
            elif section == "system":
                self._refresh_data_backup_summary()
            self._refresh_settings_scrollregion(reset_top=True)
            self._refresh_settings_nav_styles()
            self._apply_settings_search_highlights(scroll_to_first=True)

    def _apply_settings_nav_row_style(self, key: str, *, hovered: bool = False) -> None:
        if key not in self._settings_nav_rows:
            return
        p = self._palette
        row, bar, lbl, dot = self._settings_nav_rows[key]
        active = key == self._active_settings_section
        if active:
            bg = p.card_alt
            bar_bg = p.accent_gold
            fg = p.accent_gold if p.is_dark else p.fg
        elif hovered:
            bg = p.card_hover
            bar_bg = bg
            fg = p.fg
        else:
            bg = p.card_bg
            bar_bg = bg
            fg = p.fg_secondary
        try:
            row.configure(bg=bg)
            bar.configure(bg=bar_bg)
            lbl.configure(bg=bg, fg=fg)
            dot.configure(bg=bg)
        except Exception:
            pass

    def _clear_settings_nav_hover(self) -> None:
        prev = getattr(self, "_hovered_settings_nav_key", None)
        self._hovered_settings_nav_key = None
        if prev and prev in self._settings_nav_rows:
            self._apply_settings_nav_row_style(prev, hovered=False)
        for key in list(self._settings_nav_rows.keys()):
            if key != self._active_settings_section:
                self._apply_settings_nav_row_style(key, hovered=False)

    def _maybe_clear_settings_nav_hover_on_leave(self) -> None:
        nav_card = getattr(self, "_settings_nav_card", None)
        if nav_card is None:
            self._clear_settings_nav_hover()
            return
        try:
            px = self.window.winfo_pointerx()
            py = self.window.winfo_pointery()
            under = self.window.winfo_containing(px, py)
            cur = under
            while cur is not None:
                if cur == nav_card:
                    return
                cur = getattr(cur, "master", None)
        except Exception:
            pass
        self._clear_settings_nav_hover()

    def _on_settings_nav_hover(self, key: str, entering: bool) -> None:
        if key not in self._settings_nav_rows:
            return
        prev = getattr(self, "_hovered_settings_nav_key", None)
        if entering:
            if prev and prev != key:
                self._apply_settings_nav_row_style(prev, hovered=False)
            if key == self._active_settings_section:
                self._hovered_settings_nav_key = None
                return
            self._hovered_settings_nav_key = key
            self._apply_settings_nav_row_style(key, hovered=True)
            return

        # Leaving one widget inside the nav row: keep hover only if pointer stays inside the same row
        row, bar, lbl, dot = self._settings_nav_rows[key]
        row_widgets = {row, bar, lbl, dot}
        try:
            under = self.window.winfo_containing(
                self.window.winfo_pointerx(),
                self.window.winfo_pointery(),
            )
            if under in row_widgets:
                return
        except Exception:
            pass
        if prev == key:
            self._hovered_settings_nav_key = None
        self._apply_settings_nav_row_style(key, hovered=False)

    def _on_settings_nav_focus(self, key: str, focused: bool) -> None:
        if key not in self._settings_nav_rows:
            return
        p = self._palette
        row, _bar, _lbl, _dot = self._settings_nav_rows[key]
        if focused:
            row.configure(highlightthickness=1, highlightbackground=p.accent_gold, highlightcolor=p.accent_gold)
        else:
            row.configure(highlightthickness=0)

    def _step_settings_nav(self, current_key: str, delta: int) -> str:
        visible = list(getattr(self, "_settings_visible_sections", ()) or self._settings_nav_rows.keys())
        if not visible or current_key not in visible:
            return "break"
        nxt = visible[(visible.index(current_key) + delta) % len(visible)]
        self.select_settings_section(nxt)
        row_tuple = self._settings_nav_rows.get(nxt)
        if row_tuple is not None:
            try:
                row_tuple[0].focus_set()
            except Exception:
                pass
        return "break"

    def _register_settings_row(
        self,
        section: str,
        row_id: str,
        widget: Any,
        keys: tuple[str, ...],
        fallback: tuple[str, ...] = (),
        *,
        inner_tab: str | None = None,
    ) -> None:
        bucket = self._settings_search_rows.setdefault(section, [])
        bucket.append((row_id, widget, keys, fallback))
        if inner_tab is not None:
            if not hasattr(self, "_settings_row_inner_tabs"):
                self._settings_row_inner_tabs: dict[tuple[str, str], str] = {}
            self._settings_row_inner_tabs[(section, row_id)] = inner_tab
        sec_corpus = self._settings_row_corpus.setdefault(section, {})
        sec_corpus.update(build_row_search_corpus(((row_id, keys, fallback),), self._t))

    def _scroll_settings_widget_into_view(self, widget: Any) -> None:
        canvas = getattr(self, "_settings_right_canvas", None)
        host = getattr(self, "_settings_right_host", None)
        if canvas is None or host is None or widget is None:
            return
        try:
            self.window.update_idletasks()
            total_h = max(1, int(host.winfo_reqheight()))
            view_h = max(1, int(canvas.winfo_height()))
            if total_h <= view_h:
                canvas.yview_moveto(0.0)
                return
            rel_y = max(0, int(widget.winfo_rooty()) - int(host.winfo_rooty()) - 12)
            max_scroll = max(1, total_h - view_h)
            frac = max(0.0, min(1.0, rel_y / float(max_scroll)))
            canvas.yview_moveto(frac)
        except Exception:
            pass

    def _apply_settings_search_highlights(self, *, scroll_to_first: bool = False) -> tuple[str, ...]:
        """Highlight matched in-panel setting rows for the active search query."""
        all_rows = getattr(self, "_settings_search_rows", {})
        for entries in all_rows.values():
            for _row_id, widget, _keys, _fb in entries:
                try:
                    if widget.winfo_exists():
                        widget.configure(highlightthickness=0)
                except Exception:
                    pass
        search_var = getattr(self, "_settings_search_var", None)
        query = str(search_var.get() if search_var is not None else "").strip()
        if not query:
            self._highlighted_settings_rows = ()
            return ()
        active = getattr(self, "_active_settings_section", "hud_overlay")
        sec_corpus = getattr(self, "_settings_row_corpus", {}).get(active, {})
        matched = match_settings_rows(query, sec_corpus)
        matched_set = set(matched)
        # Auto-jump straight to the matching inner tab inside consolidated Giao diện & HUD!
        if active == "hud_overlay" and matched:
            inner_map = getattr(self, "_settings_row_inner_tabs", {})
            cur_sub = getattr(self, "_active_hud_subtab", "general")
            matched_tabs = [inner_map.get((active, rid)) for rid in matched if (active, rid) in inner_map]
            if matched_tabs and cur_sub not in matched_tabs:
                self.select_hud_subtab(matched_tabs[0])
        p = self._palette
        first_widget = None
        for row_id, widget, _keys, _fb in all_rows.get(active, ()):
            if row_id in matched_set:
                try:
                    if widget.winfo_exists():
                        widget.configure(
                            highlightthickness=2,
                            highlightbackground=p.accent_gold,
                            highlightcolor=p.accent_gold,
                        )
                        if first_widget is None:
                            first_widget = widget
                except Exception:
                    pass
        self._highlighted_settings_rows = matched
        if scroll_to_first and first_widget is not None:
            self._scroll_settings_widget_into_view(first_widget)
        return matched

    @staticmethod
    def _on_readonly_text_tab(event) -> str:
        try:
            nxt = event.widget.tk_focusNext()
            if nxt is not None:
                nxt.focus_set()
        except Exception:
            pass
        return "break"

    @staticmethod
    def _on_readonly_text_shift_tab(event) -> str:
        try:
            prev = event.widget.tk_focusPrev()
            if prev is not None:
                prev.focus_set()
        except Exception:
            pass
        return "break"

    def _jump_settings_nav(self, index: int) -> str:
        visible = list(getattr(self, "_settings_visible_sections", ()) or self._settings_nav_rows.keys())
        if not visible:
            return "break"
        target = visible[index]
        self.select_settings_section(target)
        row_tuple = self._settings_nav_rows.get(target)
        if row_tuple is not None:
            try:
                row_tuple[0].focus_set()
            except Exception:
                pass
        return "break"

    def _on_settings_search_submit(self, _event=None) -> str:
        self._on_settings_search_changed()
        visible = list(getattr(self, "_settings_visible_sections", ()) or ())
        if visible:
            target = self._active_settings_section if self._active_settings_section in visible else visible[0]
            self.select_settings_section(target)
            row_tuple = self._settings_nav_rows.get(target)
            if row_tuple is not None:
                try:
                    row_tuple[0].focus_set()
                except Exception:
                    pass
        return "break"

    def _on_settings_search_clear(self, _event=None) -> str:
        search_var = getattr(self, "_settings_search_var", None)
        if search_var is not None:
            search_var.set("")
        if hasattr(self, "settings_search_entry"):
            try:
                self.settings_search_entry.sync_from_var()
            except Exception:
                pass
        self._on_settings_search_changed()
        return "break"

    def _on_settings_ctrl_f(self, _event=None) -> str | None:
        try:
            if hasattr(self, "notebook") and int(self.notebook.index(self.notebook.select())) == 2:
                if hasattr(self, "settings_search_entry"):
                    self.settings_search_entry.entry.focus_set()
                    self.settings_search_entry.entry.select_range(0, "end")
                    return "break"
        except Exception:
            pass
        return None

    def _on_settings_search_changed(self, _event=None) -> SettingsSearchResult | None:
        """Filter Settings groups & sections by titles, descriptions, and keywords."""
        search_var = getattr(self, "_settings_search_var", None)
        query = str(search_var.get() if search_var is not None else "")
        rows = getattr(self, "_settings_nav_rows", {})
        if not rows:
            return None
        corpus = getattr(self, "_settings_search_corpus", None) or build_section_search_corpus(self._t)
        result = filter_settings_sections(query, corpus)
        matched_set = set(result.matched_sections)
        group_headers = getattr(self, "_settings_nav_group_headers", {})

        for hdr in group_headers.values():
            hdr.pack_forget()
        for row, _bar, _lbl, _dot in rows.values():
            row.pack_forget()
        empty_lbl = getattr(self, "_settings_search_empty_lbl", None)
        if empty_lbl is not None:
            empty_lbl.pack_forget()

        shown_groups: set[str] = set()
        visible_order: list[str] = []
        for spec in SETTINGS_SECTIONS:
            if spec.key not in matched_set or spec.key not in rows:
                continue
            if spec.group not in shown_groups and spec.group in group_headers:
                shown_groups.add(spec.group)
                group_headers[spec.group].pack(fill="x", pady=(8 if len(shown_groups) > 1 else 2, 2))
            row, _bar, _lbl, _dot = rows[spec.key]
            row.pack(fill="x", pady=1)
            visible_order.append(spec.key)

        self._settings_visible_sections = visible_order
        if not result.query:
            self._settings_search_status_var.set("")
        elif visible_order:
            self._settings_search_status_var.set(self._t("settings.settings_search_count", count=len(visible_order)))
            if self._active_settings_section not in matched_set:
                self.select_settings_section(visible_order[0])
        else:
            self._settings_search_status_var.set(self._t("settings.settings_search_empty"))
            if empty_lbl is not None:
                empty_lbl.pack(fill="x", pady=(8, 4))
        self._apply_settings_search_highlights(scroll_to_first=bool(result.query and visible_order))
        return result

    def _settings_section_title(self, section: str) -> str:
        return self._settings_nav_labels.get(section, self._t("settings.nav_appearance_hud"))

    def _refresh_settings_nav_styles(self) -> None:
        p = self._palette
        self._hovered_settings_nav_key = None
        has_upd = self._has_newer_version(self._last_update_result)
        for hdr in getattr(self, "_settings_nav_group_headers", {}).values():
            try:
                hdr.configure(bg=p.card_bg, fg=p.muted)
            except Exception:
                pass
        empty_lbl = getattr(self, "_settings_search_empty_lbl", None)
        if empty_lbl is not None:
            try:
                empty_lbl.configure(bg=p.card_bg, fg=p.muted)
            except Exception:
                pass
        for key, (_row, _bar, _lbl, dot) in self._settings_nav_rows.items():
            self._apply_settings_nav_row_style(key, hovered=False)
            dot.delete("all")
            if key == "updates" and has_upd:
                dot.create_oval(2, 2, 8, 8, fill=p.status_red_dot, outline="")

    # ------------------------------------------------------------------
    # Live Theme Styling & Atomic Win32 Redraw (Zero Reload / Flicker)
    # ------------------------------------------------------------------

    @contextmanager
    def _atomic_redraw(self, *, full_frame: bool = False, curtain: bool = False):
        """Freeze Win32 painting for bulk swaps, then flush ONE crisp atomic frame."""
        if self._closed or self._hidden_to_tray or not hasattr(self, "window"):
            yield
            return
        self._redraw_freeze_depth = getattr(self, "_redraw_freeze_depth", 0) + 1
        frozen_children: list[int] = []
        snap_curtain: _Win32SnapshotCurtain | None = None
        if self._redraw_freeze_depth == 1:
            try:
                if self.window.winfo_exists() and self.window.winfo_ismapped():
                    if curtain and sys.platform == "win32":
                        frame_hwnd = _resolve_win32_frame_hwnd(self.window)
                        if frame_hwnd > 0:
                            c_obj = _Win32SnapshotCurtain(frame_hwnd)
                            if c_obj.show():
                                snap_curtain = c_obj
                    if snap_curtain is None:
                        frozen_children = _freeze_win32_child_redraw(self.window)
            except Exception:
                frozen_children = []
        try:
            yield
        finally:
            self._redraw_freeze_depth = max(0, getattr(self, "_redraw_freeze_depth", 1) - 1)
            if self._redraw_freeze_depth == 0:
                try:
                    if not self._closed and self.window.winfo_exists():
                        if frozen_children:
                            _thaw_win32_child_redraw(frozen_children)
                        if snap_curtain is not None or frozen_children:
                            # Execute ALL deferred Tk Label/Frame/Canvas idle repaints
                            # while the snapshot curtain covers the window so zero
                            # half-recolored frames can ever reach the screen.
                            self.window.update_idletasks()
                            _redraw_win32_window_tree(
                                self.window, erase=False, include_frame=full_frame,
                            )
                    if snap_curtain is not None:
                        _dwm_flush()
                except Exception:
                    try:
                        if frozen_children:
                            _thaw_win32_child_redraw(frozen_children)
                    except Exception:
                        pass
                finally:
                    if snap_curtain is not None:
                        snap_curtain.close()

    def _build_palette_color_maps(
        self,
        old_p: ManagerPalette,
        new_p: ManagerPalette,
    ) -> tuple[dict[str, str], dict[str, str]]:
        """Build role-aware case-insensitive hex remaps ``(bg_map, fg_map)``."""
        bg_priority = (
            "window_bg", "header_bg", "card_bg", "card_alt", "card_hover",
            "card_border", "divider", "input_bg", "input_readonly_bg",
            "input_border", "tree_bg", "tree_alt", "tree_head_bg", "tree_sel_bg",
            "rail_bg", "rail_hover_bg", "rail_active_bg", "rail_active_border",
            "pill_bg", "pill_hover", "pill_border", "pill_active_bg",
            "toggle_off_bg", "toggle_off_hover", "toggle_on_bg", "toggle_on_hover",
            "accent_gold", "accent_gold_hover", "accent_gold_pressed",
            "badge_bg", "badge_border", "danger_bg", "danger_hover", "danger_border",
            "status_green_bg", "status_green_border", "status_amber_bg", "status_amber_border",
            "status_red_bg", "status_red_border", "scroll_trough", "scroll_thumb",
            "scroll_thumb_hover", "popup_bg", "popup_border", "popup_hover", "window_border",
        )
        fg_priority = (
            "fg", "fg_secondary", "muted", "badge_fg", "tier_gold_fg", "tier_purple_fg",
            "tree_head_fg", "tree_sel_fg", "rail_active_fg", "rail_icon_fg",
            "status_green_fg", "status_amber_fg", "status_red_fg", "danger_fg",
            "pill_active_fg", "accent_gold_fg", "input_focus",
        )
        all_fields = tuple(getattr(ManagerPalette, "__dataclass_fields__", ()))
        bg_map: dict[str, str] = {}
        for name in (*bg_priority, *all_fields):
            ov = getattr(old_p, name, None)
            nv = getattr(new_p, name, None)
            if isinstance(ov, str) and ov.startswith("#") and isinstance(nv, str) and nv.startswith("#"):
                bg_map.setdefault(ov.casefold(), nv)
        fg_map: dict[str, str] = {}
        for name in (*fg_priority, *all_fields):
            ov = getattr(old_p, name, None)
            nv = getattr(new_p, name, None)
            if isinstance(ov, str) and ov.startswith("#") and isinstance(nv, str) and nv.startswith("#"):
                fg_map.setdefault(ov.casefold(), nv)
        return bg_map, fg_map

    def _build_palette_color_map(
        self,
        old_p: ManagerPalette,
        new_p: ManagerPalette,
    ) -> dict[str, str]:
        """Build a case-insensitive hex color remap from ``old_p`` to ``new_p``."""
        bg_map, _fg_map = self._build_palette_color_maps(old_p, new_p)
        return bg_map

    def _apply_theme_recursively(
        self,
        root_widget: Any,
        old_p: ManagerPalette,
        new_p: ManagerPalette,
    ) -> set[Any]:
        """Walk EVERY widget top-down (mapped & unmapped tabs) and retheme in-place with 0 destructions."""
        themed_custom: set[Any] = set()
        if root_widget is None:
            return themed_custom
        bg_map, fg_map = self._build_palette_color_maps(old_p, new_p)
        ui_map = getattr(self, "_ui", {})
        rounded_card_cls = ui_map.get("RoundedCard")
        tab_bar_cls = ui_map.get("SegmentedTabBar")
        leaf_custom_classes = tuple(
            cls for name, cls in ui_map.items()
            if name not in ("RoundedCard", "SegmentedTabBar") and isinstance(cls, type)
        )
        bg_opts = (
            "bg",
            "activebackground",
            "selectcolor",
            "highlightbackground",
            "highlightcolor",
            "selectbackground",
            "troughcolor",
            "readonlybackground",
            "disabledbackground",
        )
        fg_opts = (
            "fg",
            "activeforeground",
            "insertbackground",
            "selectforeground",
            "disabledforeground",
        )

        def _live_parent_bg(widget: Any, fallback: str) -> str:
            try:
                master = getattr(widget, "master", None)
                if master is not None:
                    mbg = str(master.cget("bg") or "").strip()
                    if mbg.startswith("#") and len(mbg) in (4, 7):
                        return mbg
            except Exception:
                pass
            prev_pbg = getattr(widget, "_parent_bg", None)
            if isinstance(prev_pbg, str) and prev_pbg.casefold() in bg_map:
                return bg_map[prev_pbg.casefold()]
            return fallback

        def _walk(w: Any) -> None:
            try:
                if not w.winfo_exists():
                    return
                cls_name = str(w.winfo_class() or "")
            except Exception:
                return
            if w is not root_widget and cls_name == "Toplevel":
                return

            if rounded_card_cls is not None and isinstance(w, rounded_card_cls):
                pbg = _live_parent_bg(w, new_p.window_bg)
                try:
                    w.apply_theme(new_p, parent_bg=pbg)
                    themed_custom.add(w)
                except Exception:
                    pass
                body = getattr(w, "body", None)
                if body is not None:
                    try:
                        for child in body.winfo_children():
                            _walk(child)
                    except Exception:
                        pass
                return

            if tab_bar_cls is not None and isinstance(w, tab_bar_cls):
                pbg = _live_parent_bg(w, new_p.window_bg)
                try:
                    w.apply_theme(new_p, parent_bg=pbg)
                    themed_custom.add(w)
                except Exception:
                    pass
                seen_tabs: set[Any] = set()
                content_parent = getattr(w, "content_parent", None)
                if content_parent is not None:
                    try:
                        for child in content_parent.winfo_children():
                            seen_tabs.add(child)
                            _walk(child)
                    except Exception:
                        pass
                for _tid, tab_frame in getattr(w, "_tabs", ()):
                    if tab_frame not in seen_tabs:
                        seen_tabs.add(tab_frame)
                        _walk(tab_frame)
                return

            if leaf_custom_classes and isinstance(w, leaf_custom_classes):
                fallback_bg = (
                    new_p.rail_bg
                    if getattr(w, "__class__", None) is ui_map.get("NavRailButton")
                    else (
                        new_p.header_bg
                        if getattr(w, "__class__", None) in (ui_map.get("WindowChromeButton"), ui_map.get("LiveStatusPill"))
                        else new_p.card_bg
                    )
                )
                pbg = _live_parent_bg(w, fallback_bg)
                try:
                    w.apply_theme(new_p, parent_bg=pbg)
                    themed_custom.add(w)
                except Exception:
                    pass
                return

            if cls_name in (
                "Tk", "Toplevel", "Frame", "Label", "Canvas",
                "Checkbutton", "Text", "Entry", "Listbox", "Scrollbar", "Spinbox", "Scale",
            ):
                updates: dict[str, str] = {}
                for opt in bg_opts:
                    try:
                        cur = str(w.cget(opt) or "").casefold()
                    except Exception:
                        continue
                    nxt = bg_map.get(cur)
                    if nxt is not None and nxt.casefold() != cur:
                        updates[opt] = nxt
                for opt in fg_opts:
                    try:
                        cur = str(w.cget(opt) or "").casefold()
                    except Exception:
                        continue
                    nxt = fg_map.get(cur)
                    if nxt is not None and nxt.casefold() != cur:
                        updates[opt] = nxt
                if updates:
                    try:
                        w.configure(**updates)
                    except Exception:
                        pass

            try:
                for child in w.winfo_children():
                    _walk(child)
            except Exception:
                pass

        _walk(root_widget)
        return themed_custom

    def _apply_theme_in_place(self, old_p: ManagerPalette, new_p: ManagerPalette) -> None:
        """Switch Dark/Light/System theme completely in-place with ZERO widget destructions or split-frame flash."""
        if old_p == new_p:
            return
        with self._atomic_redraw(full_frame=False, curtain=True):
            self._palette = new_p
            self._last_account_pill_sig = None
            self._last_overlay_toggle_state = None
            themed_custom = self._apply_theme_recursively(self.window, old_p, new_p)
            self._apply_theme_styles(reapply_primitives=False, flush_dwm=False)
            if hasattr(self, "_retheme_orders_in_place"):
                try:
                    self._retheme_orders_in_place(old_p, new_p, already_themed=themed_custom)
                except Exception:
                    pass
            if hasattr(self, "_updates_hero_canvas"):
                try:
                    self._render_updates_hero_banner()
                except Exception:
                    pass
            if hasattr(self, "_about_hero_canvas"):
                try:
                    self._render_about_hero_banner()
                except Exception:
                    pass
            if hasattr(self, "_history_splitter"):
                try:
                    self._history_splitter.configure(bg=new_p.window_bg)
                except Exception:
                    pass
            self._refresh_status_indicators()
            for dlg_attr in ("_report_issue_dialog", "_donate_dialog"):
                dlg = getattr(self, dlg_attr, None)
                if dlg is not None:
                    try:
                        if dlg.winfo_exists():
                            self._apply_theme_recursively(dlg, old_p, new_p)
                    except Exception:
                        pass

    def _apply_theme_styles(self, *, reapply_primitives: bool = True, flush_dwm: bool = True) -> None:
        p = self._palette = resolve_manager_palette(self.theme)
        s = self._style
        dwm_sig = (p.is_dark, p.window_border, p.header_bg)
        if dwm_sig != getattr(self, "_last_dwm_palette_sig", None):
            _apply_win32_dark_titlebar(
                self.window,
                p.is_dark,
                p.window_border,
                caption_hex=p.header_bg,
                flush=flush_dwm,
            )
            self._last_dwm_palette_sig = dwm_sig
        self.window.configure(bg=p.window_bg)

        # Configure ttk.Treeview + slim arrowless dark/light scrollbar
        s.configure(
            "PEP.Treeview",
            background=p.tree_bg,
            fieldbackground=p.tree_bg,
            foreground=p.fg,
            bordercolor=p.tree_bg,
            lightcolor=p.tree_bg,
            darkcolor=p.tree_bg,
            borderwidth=0,
            relief="flat",
            rowheight=27,
            font=(p.font_family, 9),
        )
        s.layout("PEP.Treeview", [("PEP.Treeview.treearea", {"sticky": "nswe"})])
        s.configure(
            "PEP.Treeview.Heading",
            background=p.tree_head_bg,
            foreground=p.tree_head_fg,
            bordercolor=p.divider,
            relief="flat",
            padding=(8, 6),
            font=(p.font_family, 9, "bold"),
        )
        s.map(
            "PEP.Treeview.Heading",
            background=[("active", p.card_hover)],
            foreground=[("active", p.fg)],
        )
        s.map(
            "PEP.Treeview",
            background=[("selected", p.tree_sel_bg)],
            foreground=[("selected", p.tree_sel_fg)],
        )
        s.configure(
            "PEP.Vertical.TScrollbar",
            background=p.scroll_thumb,
            troughcolor=p.scroll_trough,
            bordercolor=p.scroll_trough,
            lightcolor=p.scroll_thumb,
            darkcolor=p.scroll_thumb,
            arrowcolor=p.scroll_trough,
            gripcount=0,
            borderwidth=0,
            width=10,
        )
        s.map(
            "PEP.Vertical.TScrollbar",
            background=[("active", p.scroll_thumb_hover), ("pressed", p.accent_gold)],
        )
        try:
            s.layout(
                "PEP.Vertical.TScrollbar",
                [
                    (
                        "Vertical.Scrollbar.trough",
                        {
                            "sticky": "ns",
                            "children": [("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})],
                        },
                    )
                ],
            )
        except Exception:
            pass

        # Apply zebra & tier tags on Treeviews (and keep wrapper bg matched to tree_bg)
        for tree in (
            getattr(self, "profiles_tree", None),
            getattr(self, "history_tree", None),
            getattr(self, "items_tree", None),
            getattr(self, "orders_history_tree", None),
        ):
            if tree is not None:
                tree.tag_configure("even", background=p.tree_bg, foreground="")
                tree.tag_configure("odd", background=p.tree_alt, foreground="")
                try:
                    if getattr(tree, "master", None) is not None:
                        tree.master.configure(bg=p.tree_bg)
                except Exception:
                    pass
        if hasattr(self, "items_tree"):
            self.items_tree.tag_configure("tier_gold", foreground=p.tier_gold_fg)
            self.items_tree.tag_configure("tier_purple", foreground=p.tier_purple_fg)
        if hasattr(self, "orders_history_tree"):
            self.orders_history_tree.tag_configure(
                "order_completed",
                foreground="#7BD88F" if p.is_dark else "#1F7A3E",
            )
            self.orders_history_tree.tag_configure(
                "order_cancelled",
                foreground="#E58B84" if p.is_dark else "#B6423A",
            )

        # Re-theme top-level chrome & custom widgets
        if hasattr(self, "_header_bar"):
            self._header_bar.configure(bg=p.header_bg)
            if hasattr(self, "_header_inner"):
                self._header_inner.configure(bg=p.header_bg)
            if hasattr(self, "_brand_row"):
                self._brand_row.configure(bg=p.header_bg)
            if hasattr(self, "_right_chrome"):
                self._right_chrome.configure(bg=p.header_bg)
            if hasattr(self, "_header_ctrl_sep"):
                self._header_ctrl_sep.configure(bg=p.divider)
            if hasattr(self, "_win_ctrl_row"):
                self._win_ctrl_row.configure(bg=p.header_bg)
            self._header_divider.configure(bg=p.divider)
            self._footer_divider.configure(bg=p.divider)
            self._footer.configure(bg=p.header_bg)
            if hasattr(self, "_footer_inner"):
                self._footer_inner.configure(bg=p.header_bg)
            if hasattr(self, "_body_shell"):
                self._body_shell.configure(bg=p.window_bg)
            if hasattr(self, "_main_column"):
                self._main_column.configure(bg=p.window_bg)
            if hasattr(self, "_rail_divider"):
                self._rail_divider.configure(bg=p.divider)
            self._container.configure(bg=p.window_bg)
            self._brand_title_lbl.configure(bg=p.header_bg, fg=p.fg)
            if getattr(self, "_brand_emblem_lbl", None) is not None:
                self._brand_emblem_lbl.configure(bg=p.header_bg)
            self._footer_status_lbl.configure(bg=p.header_bg, fg=p.muted)
            if hasattr(self, "_footer_watermark_lbl"):
                self._footer_watermark_lbl.configure(bg=p.header_bg, fg=p.muted)

        if hasattr(self, "_main_nav_rail"):
            self._main_nav_rail.configure(bg=p.rail_bg)
            for part_name in ("_rail_top", "_rail_spacer", "_rail_bottom"):
                part = getattr(self, part_name, None)
                if part is not None:
                    part.configure(bg=p.rail_bg)
            self._refresh_main_nav_styles()

        if reapply_primitives:
            for card in getattr(self, "_themed_cards", ()):
                try:
                    card.apply_palette(p)
                except Exception:
                    pass
            for ctrl in getattr(self, "_themed_controls", ()):
                try:
                    ctrl.apply_palette(p)
                except Exception:
                    pass

        if hasattr(self, "_error_log_text"):
            try:
                self._error_log_text.configure(
                    bg=p.tree_bg,
                    fg=p.fg,
                    insertbackground=p.fg,
                    selectbackground=p.tree_sel_bg,
                    selectforeground=p.tree_sel_fg,
                )
            except Exception:
                pass
        if hasattr(self, "_error_log_wrap"):
            try:
                self._error_log_wrap.configure(bg=p.tree_bg, highlightbackground=p.card_border)
            except Exception:
                pass
        self._refresh_settings_nav_styles()
        self._sync_master_auto_hide_lock_ui()
        self._apply_settings_search_highlights(scroll_to_first=False)
        self._draw_account_pill()
        if hasattr(self, "_kpi_strip_host"):
            self._build_kpi_pills(self._selected_session)

    # ------------------------------------------------------------------
    # Tab 1 — Profiles Actions
    # ------------------------------------------------------------------

    def _sync_detected_uids_from_history(self) -> str | None:
        if not self.history_db_path.is_file():
            return None
        try:
            with OverlayHistory(self.history_db_path, read_only=True) as hist:
                active_uid = hist.active_uid()
                detected = hist.uid_profiles()
        except (OSError, sqlite3.Error):
            return None
        for entry in detected:
            uid = entry.get("uid")
            if isinstance(uid, str) and uid:
                raw_name = entry.get("display_name")
                entry_source = str(entry.get("name_source") or "").strip() or None
                # Fail-closed: never import speculative center_nameplate_ocr text (e.g. "Lam") into profiles.
                clean_name = (
                    raw_name.strip()
                    if (
                        entry_source != "center_nameplate_ocr"
                        and isinstance(raw_name, str)
                        and raw_name.strip() not in {"", uid, f"UID {uid}"}
                    )
                    else None
                )
                try:
                    stored = self.profile_store.upsert_detected(
                        uid,
                        display_name=clean_name,
                        name_source=entry_source,
                        server_region=entry.get("server_region"),
                    )
                    # If profiles.sqlite3 holds a manual user_setting name while
                    # overlay-history still shows an older/OCR name, heal history
                    # so restarting Overlay/Manager never reverts the display name.
                    if (
                        getattr(stored, "name_source", None) == "user_setting"
                        and stored.label
                        and (entry_source != "user_setting" or (raw_name or "").strip() != stored.label)
                    ):
                        try:
                            with OverlayHistory(self.history_db_path) as wh:
                                wh.update_uid_profile(
                                    uid,
                                    display_name=stored.label,
                                    server_region=stored.server_region,
                                    star_code=stored.star_code,
                                )
                        except (OSError, sqlite3.Error):
                            pass
                except (ValueError, OSError, sqlite3.Error):
                    continue
        return active_uid

    def refresh_profiles(self, *, announce: bool = False) -> list[LauncherProfile]:
        active_uid = self._sync_detected_uids_from_history()
        self._active_live_uid = active_uid
        self._active_uid_var.set(
            self._t("status.uid_locked", uid=self._format_uid_for_ui(active_uid)) if active_uid else self._t("status.uid_waiting")
        )
        self._profiles_cache = self.profile_store.list()
        if hasattr(self, "_prof_count_lbl"):
            self._prof_count_lbl.configure(text=str(len(self._profiles_cache)))
        self._draw_account_pill()

        for iid in self.profiles_tree.get_children():
            self.profiles_tree.delete(iid)
        for idx, prof in enumerate(self._profiles_cache):
            server_disp = self._server_code_to_display.get(prof.server_region, prof.server_region)
            masked_code = prof.star_code or "—"
            tag = "even" if idx % 2 == 0 else "odd"
            disp_uid = self._format_uid_for_ui(prof.uid)
            disp_label = self._mask_label_for_ui(prof.label, prof.uid)
            self.profiles_tree.insert("", "end", iid=prof.uid, values=(disp_uid, disp_label, server_disp, masked_code), tags=(tag,))
        if self._profiles_cache:
            target_uid = self._selected_uid if any(p.uid == self._selected_uid for p in self._profiles_cache) else (
                active_uid if any(p.uid == active_uid for p in self._profiles_cache) else self._profiles_cache[0].uid
            )
            self.profiles_tree.selection_set(target_uid)
            self._load_profile_into_editor(target_uid)
        else:
            self._selected_uid = None
            self._prof_uid_var.set("")
            self._prof_name_var.set("")
            self._prof_star_code_var.set("")
            self._prof_server_var.set(self._server_code_to_display[DEFAULT_SERVER_REGION])
            self._update_server_reset_hint()
        if announce:
            self._status_bar_var.set(self._t("settings.refreshed_toast"))
        return list(self._profiles_cache)

    def _on_profile_selected(self, _event=None) -> None:
        sel = self.profiles_tree.selection()
        if sel:
            self._load_profile_into_editor(sel[0])

    def _load_profile_into_editor(self, uid: str) -> None:
        prof = next((p for p in self._profiles_cache if p.uid == uid), None)
        if prof is None:
            return
        self._selected_uid = prof.uid
        self._prof_uid_var.set(self._format_uid_for_ui(prof.uid))
        self._prof_name_var.set(self._mask_label_for_ui(prof.label, prof.uid))
        self._prof_server_var.set(self._server_code_to_display.get(prof.server_region, self._server_code_to_display[DEFAULT_SERVER_REGION]))
        self._prof_star_code_var.set(prof.star_code or "")
        self._update_server_reset_hint()

    def _update_server_reset_hint(self, _event=None) -> None:
        code = self._server_display_to_code.get(self._prof_server_var.get(), DEFAULT_SERVER_REGION)
        tz_label, _offset, reset_hour = SERVER_REGION_SPECS[code]
        local_hhmm = local_reset_hhmm_for_region(code)
        self._prof_reset_info_var.set(
            self._t(
                "servers.reset_info_local",
                local_hhmm=local_hhmm,
                hour=reset_hour,
                timezone=tz_label,
            )
        )

    def set_selected_profile_as_tracking_uid(self) -> str | None:
        """Persist the selected profile's UID as the manual active tracking override."""
        raw_uid_field = self._prof_uid_var.get().strip()
        uid = self._selected_uid or ("" if raw_uid_field == "••••••••" else raw_uid_field)
        if not uid:
            self._status_bar_var.set(self._t("profiles.select_prompt"))
            return None
        try:
            clean_uid = validate_uid(uid)
        except ProfileValidationError as exc:
            self._status_bar_var.set(self._t(exc.code))
            return None
        except ValueError as exc:
            self._status_bar_var.set(str(exc))
            return None
        self._tracking_uid_override = clean_uid
        self._persist_overlay_and_status_settings()
        self._status_bar_var.set(self._t("profiles.tracking_uid_set", uid=self._format_uid_for_ui(clean_uid)))
        return clean_uid

    def save_selected_profile(self) -> LauncherProfile | None:
        uid_widget = getattr(self, "_prof_uid_entry", None)
        if uid_widget is not None:
            try:
                if uid_widget.entry.winfo_exists():
                    live_uid_txt = uid_widget.entry.get()
                    if live_uid_txt != self._prof_uid_var.get():
                        self._prof_uid_var.set(live_uid_txt)
            except Exception:
                pass
        name_widget = getattr(self, "_prof_name_entry", None)
        if name_widget is not None:
            try:
                if name_widget.entry.winfo_exists():
                    live_name_txt = name_widget.entry.get()
                    if live_name_txt != self._prof_name_var.get():
                        self._prof_name_var.set(live_name_txt)
            except Exception:
                pass
        raw_uid_field = self._prof_uid_var.get().strip()
        old_uid = self._selected_uid
        edited_uid = "" if raw_uid_field == "••••••••" else raw_uid_field
        uid = edited_uid or old_uid or ""
        if not uid:
            self._status_bar_var.set(self._t("profiles.select_prompt"))
            return None
        display_name = self._prof_name_var.get().strip()
        if self._is_streamer_mode() and display_name in {"••••••••", "UID ••••••••"}:
            display_name = ""
        server_code = self._server_display_to_code.get(self._prof_server_var.get(), DEFAULT_SERVER_REGION)
        star_code_raw = self._prof_star_code_var.get().strip()
        try:
            clean_uid = validate_uid(uid)
            clean_code = validate_star_code(star_code_raw)
            if old_uid and edited_uid and edited_uid != old_uid:
                updated = self.profile_store.rename_uid(
                    old_uid,
                    clean_uid,
                    display_name=display_name or f"UID {clean_uid}",
                    server_region=server_code,
                    star_code=clean_code,
                )
                if self.history_db_path.is_file():
                    try:
                        with OverlayHistory(self.history_db_path) as hist:
                            hist.rename_uid_profile(old_uid, clean_uid, display_name=updated.label)
                            hist.update_uid_profile(
                                clean_uid,
                                display_name=updated.label,
                                server_region=updated.server_region,
                                star_code=updated.star_code,
                            )
                    except (OSError, sqlite3.Error) as exc:
                        _LOG.warning("save_selected_profile history sync deferred: %s", exc)
                if self._tracking_uid_override == old_uid:
                    self._tracking_uid_override = clean_uid
                    self._persist_overlay_and_status_settings()
                self._selected_uid = clean_uid
            else:
                updated = self.profile_store.update_profile_settings(
                    clean_uid,
                    display_name=display_name or f"UID {clean_uid}",
                    server_region=server_code,
                    star_code=clean_code,
                )
                if self.history_db_path.is_file():
                    try:
                        with OverlayHistory(self.history_db_path) as hist:
                            hist.update_uid_profile(
                                clean_uid,
                                display_name=updated.label,
                                server_region=updated.server_region,
                                star_code=updated.star_code,
                            )
                    except (OSError, sqlite3.Error) as exc:
                        _LOG.warning("save_selected_profile history sync deferred: %s", exc)
            self._status_bar_var.set(self._t("profiles.saved_profile", uid=self._format_uid_for_ui(clean_uid)))
            self.refresh_profiles()
            self.refresh_history()
            return updated
        except ProfileValidationError as exc:
            self._status_bar_var.set(self._t(exc.code))
            return None
        except ValueError as exc:
            self._status_bar_var.set(str(exc))
            return None

    def delete_selected_profile(self, *, confirm: bool = True) -> bool:
        raw_uid_field = self._prof_uid_var.get().strip()
        uid = self._selected_uid or ("" if raw_uid_field == "••••••••" else raw_uid_field)
        if not uid:
            self._status_bar_var.set(self._t("profiles.select_prompt"))
            return False
        live_uid = self._active_live_uid
        disp_uid = self._format_uid_for_ui(uid)
        if self._overlay_running_fn() and live_uid and uid == live_uid:
            self._status_bar_var.set(self._t("profiles.delete_active_blocked", uid=disp_uid))
            return False
        if confirm:
            approved = bool(self._show_cozy_confirm(
                self._t("profiles.delete_confirm_title"),
                self._t("profiles.delete_confirm_body", uid=disp_uid),
                danger=True,
            ))
            if not approved:
                return False
        try:
            self.profile_store.delete(uid)
            if self.history_db_path.is_file():
                try:
                    with OverlayHistory(self.history_db_path) as hist:
                        hist.delete_uid_profile(
                            uid,
                            active_uid=live_uid if self._overlay_running_fn() else None,
                        )
                except (OSError, sqlite3.Error) as exc:
                    _LOG.debug("delete_uid_profile history cleanup failed: %s", exc)
            if self._selected_uid == uid:
                self._selected_uid = None
            self._status_bar_var.set(self._t("profiles.deleted_profile", uid=disp_uid))
            self.refresh_profiles()
            self.refresh_history()
            return True
        except (ProfileValidationError, ProfileReadOnlyError) as exc:
            self._status_bar_var.set(self._t(exc.code))
            return False
        except ValueError as exc:
            self._status_bar_var.set(str(exc))
            return False

    def copy_selected_star_code(self) -> bool:
        code = self._prof_star_code_var.get().strip()
        if not code:
            self._status_bar_var.set(self._t("profiles.empty_star_code"))
            return False
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(code)
            self.window.update_idletasks()
            self._status_bar_var.set(self._t("profiles.copied_star_code"))
            return True
        except Exception:
            return False

    def trigger_uid_rescan(self) -> bool:
        sent = False
        try:
            sent = bool(self._rescan_uid_fn())
        except OSError:
            sent = False
        self._status_bar_var.set(self._t("profiles.rescan_sent" if sent else "profiles.rescan_not_running"))
        return sent

    # ------------------------------------------------------------------
    # Tab 2 — Session History Actions
    # ------------------------------------------------------------------

    def _reconcile_orphan_history_sessions(self) -> int:
        """Auto-close only expired previous-day or duplicate sessions, preserving same-day Bảo lưu."""
        if not self.history_db_path.is_file():
            return 0
        try:
            with OverlayHistory(self.history_db_path) as hist:
                if hasattr(hist, "reconcile_expired_sessions"):
                    return hist.reconcile_expired_sessions()
                return 0
        except (OSError, sqlite3.Error) as exc:
            _LOG.debug("reconcile_expired_sessions skipped: %s", exc)
            return 0

    def _history_db_signature(self) -> tuple[Any, ...] | None:
        """Cheap read-only SQLite signature so realtime History polling skips unchanged redraws."""
        path = Path(self.history_db_path)
        if not path.is_file():
            return None
        try:
            with OverlayHistory(path, read_only=True) as hist:
                conn = hist.connection
                ev = conn.execute("SELECT COUNT(*), COALESCE(MAX(rowid), 0) FROM accepted_events").fetchone()
                ps = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(ended_at), ''), "
                    "ROUND(COALESCE(SUM(CASE WHEN ended_at IS NULL THEN duration_seconds ELSE 0 END), 0), 0), "
                    "SUM(CASE WHEN ended_at IS NULL THEN 1 ELSE 0 END) "
                    "FROM process_sessions"
                ).fetchone()
                ss = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(ended_at), '') FROM status_sessions"
                ).fetchone()
                sm = conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(LENGTH(metrics_json)), 0), COALESCE(MAX(rowid), 0) FROM status_metrics"
                ).fetchone()
                sm_tail = conn.execute(
                    "SELECT COALESCE(metrics_json, '') FROM status_metrics ORDER BY rowid DESC LIMIT 1"
                ).fetchone()
                ft = conn.execute("SELECT COUNT(*) FROM farm_timer_runs").fetchone()
                # Also advance every ~2s while a live session is open so Thời lượng stays live.
                has_open = int((ps[3] if ps else 0) or 0) > 0
                st = path.stat()
                return (
                    int(ev[0]), int(ev[1]),
                    int(ps[0]), str(ps[1]), float(ps[2]), int(ps[3] or 0),
                    int(ss[0]), str(ss[1]),
                    int(sm[0]), int(sm[1]), int(sm[2]),
                    str(sm_tail[0])[:1024] if sm_tail else "",
                    int(ft[0]),
                    int(st.st_mtime_ns),
                    int(datetime.now().timestamp() // 2) if has_open else 0,
                )
        except (OSError, sqlite3.Error):
            return None

    def _is_history_tab_active(self) -> bool:
        if self._closed or getattr(self, "_hidden_to_tray", False):
            return False
        if not hasattr(self, "notebook"):
            return False
        try:
            return int(self.notebook.index(self.notebook.select())) == 1
        except Exception:
            return False

    def _maybe_auto_refresh_history(self) -> bool:
        """Refresh the History tab read-only when visible and DB/duration changed."""
        if not self._is_history_tab_active():
            return False
        sig = self._history_db_signature()
        if sig is None or sig == self._history_live_signature:
            return False
        self.refresh_history()
        return True

    def refresh_history(self, *, announce: bool = False) -> list[SessionSummaryRow]:
        self._reconcile_orphan_history_sessions()
        prev_selected = getattr(self, "_selected_session", None)
        prev_key = (
            (prev_selected.session_id, prev_selected.server_day_key)
            if prev_selected is not None else None
        )
        try:
            prev_hist_yview = self.history_tree.yview()
        except Exception:
            prev_hist_yview = None
        try:
            prev_items_yview = self.items_tree.yview() if hasattr(self, "items_tree") else None
        except Exception:
            prev_items_yview = None

        all_uids_label = self._t("history.all_uids")
        all_dates_label = self._t("history.all_dates")

        uid_choices = [all_uids_label]
        uid_map: dict[str, str] = {}
        uid_to_choice: dict[str, str] = {}
        for idx, p in enumerate(self._profiles_cache, start=1):
            disp_label = self._mask_label_for_ui(p.label, p.uid)
            disp_uid = self._format_uid_for_ui(p.uid)
            choice = f"{disp_label} ({disp_uid})"
            if choice in uid_map:
                choice = f"{disp_label} #{idx} ({disp_uid})"
            uid_choices.append(choice)
            uid_map[choice] = p.uid
            uid_to_choice[p.uid] = choice
        self.hist_uid_combo.configure(values=tuple(uid_choices))
        cur_uid_val = self._hist_uid_var.get()
        if cur_uid_val in uid_choices:
            selected_uid = uid_map.get(cur_uid_val)
            self._hist_selected_uid = selected_uid
        elif self._hist_selected_uid and self._hist_selected_uid in uid_to_choice:
            self._hist_uid_var.set(uid_to_choice[self._hist_selected_uid])
            selected_uid = self._hist_selected_uid
        else:
            self._hist_uid_var.set(all_uids_label)
            selected_uid = None
            self._hist_selected_uid = None

        cur_date_sel = self._hist_date_var.get()
        date_filter = None if cur_date_sel in ("", all_dates_label) else cur_date_sel
        overlay_live = bool(self._overlay_running_fn() or self._is_owned_overlay_alive())
        summaries, available_dates = load_session_summaries(
            self.history_db_path,
            uid=selected_uid,
            server_day=date_filter,
            locale=self.language,
            overlay_running=overlay_live,
        )
        date_choices = [all_dates_label, *available_dates]
        self.hist_date_combo.configure(values=tuple(date_choices))
        if self._hist_date_var.get() not in date_choices:
            self._hist_date_var.set(all_dates_label)

        self._sessions_cache = summaries
        shore_short = self._t("history.fauna_shore_short")
        tree_rows: list[tuple[tuple[str, ...], str]] = []
        for idx, row in enumerate(summaries):
            stamina_txt = str(row.stamina_spent) if row.stamina_spent is not None else "—"
            fauna_txt = (
                f"{self._t('fauna.fish')} {row.fauna_counts['fish']} · "
                f"{shore_short} {row.fauna_counts['shellfish']} · "
                f"{self._t('fauna.insect')} {row.fauna_counts['insect']}"
            )
            if row.fauna_purple or row.fauna_gold:
                parts = []
                if row.fauna_gold:
                    parts.append(f"◆{row.fauna_gold}")
                if row.fauna_purple:
                    parts.append(f"◇{row.fauna_purple}")
                fauna_txt += f"  ({' '.join(parts)})"
            gather_total = sum(row.gather_counts.values())
            tag = "even" if idx % 2 == 0 else "odd"
            tree_rows.append((
                (row.time_range, row.duration_text, stamina_txt, f"{row.coins_total:,}", fauna_txt, str(gather_total)),
                tag,
            ))

        # Update existing rows in place. Rebuilding every item on the live poll
        # causes visible flashing and resets the native selection/paint pass.
        existing = list(self.history_tree.get_children())
        for idx, (values, tag) in enumerate(tree_rows):
            iid = str(idx)
            if iid in existing:
                old_values = tuple(str(v) for v in self.history_tree.item(iid, "values"))
                old_tags = tuple(self.history_tree.item(iid, "tags"))
                if old_values != values or old_tags != (tag,):
                    self.history_tree.item(iid, values=values, tags=(tag,))
            else:
                self.history_tree.insert("", "end", iid=iid, values=values, tags=(tag,))
        for iid in existing[len(tree_rows):]:
            self.history_tree.delete(iid)
        if summaries:
            target_idx = 0
            if prev_key is not None:
                for idx, row in enumerate(summaries):
                    if (row.session_id, row.server_day_key) == prev_key:
                        target_idx = idx
                        break
            target_iid = str(target_idx)
            if tuple(self.history_tree.selection()) != (target_iid,):
                self.history_tree.selection_set(target_iid)
            selected_row = summaries[target_idx]
            if self._selected_session != selected_row:
                self._show_session_detail(selected_row)
            if prev_hist_yview is not None and len(prev_hist_yview) == 2:
                try:
                    self.history_tree.yview_moveto(prev_hist_yview[0])
                except Exception:
                    pass
            if prev_items_yview is not None and len(prev_items_yview) == 2 and hasattr(self, "items_tree"):
                try:
                    self.items_tree.yview_moveto(prev_items_yview[0])
                except Exception:
                    pass
        else:
            self._selected_session = None
            self._hist_fauna_summary_var.set(self._t("history.empty_sessions"))
            self._hist_gather_summary_var.set("—")
            if hasattr(self, "_detail_session_meta_lbl"):
                self._detail_session_meta_lbl.configure(text="")
            self._build_kpi_pills(None)
            self._apply_history_item_filters()
        self._history_live_signature = self._history_db_signature()
        if announce:
            self._status_bar_var.set(self._t("settings.refreshed_toast"))
        return summaries

    def _on_session_selected(self, _event=None) -> None:
        sel = self.history_tree.selection()
        if not sel:
            return
        try:
            idx = int(sel[0])
            self._show_session_detail(self._sessions_cache[idx])
        except (ValueError, IndexError):
            pass

    def _show_session_detail(self, row: SessionSummaryRow) -> None:
        self._selected_session = row
        fauna_str = (
            f"{self._t('fauna.fish')}: {row.fauna_counts['fish']}  ·  "
            f"{self._t('fauna.shellfish')}: {row.fauna_counts['shellfish']}  ·  "
            f"{self._t('fauna.insect')}: {row.fauna_counts['insect']}  |  "
            f"{self._t('tiers.purple')}: {row.fauna_purple}  ·  {self._t('tiers.gold')}: {row.fauna_gold}"
        )
        self._hist_fauna_summary_var.set(fauna_str)
        gather_parts = [f"{self._t(f'gather.{cat}')}: {row.gather_counts.get(cat, 0)}" for cat in GATHER_CATEGORIES]
        self._hist_gather_summary_var.set("  ·  ".join(gather_parts))
        if hasattr(self, "_detail_session_meta_lbl"):
            if (
                not row.duration_text
                or row.time_range == row.duration_text
                or row.time_range.endswith(row.duration_text)
            ):
                meta_txt = row.time_range
            else:
                meta_txt = f"{row.time_range}  ·  {row.duration_text}"
            self._detail_session_meta_lbl.configure(text=meta_txt)
        self._build_kpi_pills(row)
        self._apply_history_item_filters()

    def _apply_history_item_filters(self) -> list[dict[str, Any]]:
        if not hasattr(self, "items_tree"):
            return []
        for iid in self.items_tree.get_children():
            self.items_tree.delete(iid)
        row = self._selected_session
        if row is None:
            self._hist_items_count_var.set("")
            return []

        group_key = self._group_display_to_key.get(self._hist_group_var.get(), "all")
        tier_key = self._tier_display_to_key.get(self._hist_tier_var.get(), "all")
        filtered = filter_and_sort_session_items(
            row.items,
            query=self._hist_search_var.get(),
            group_key=group_key,
            tier_key=tier_key,
            sort_column=self._hist_sort_col,
            sort_descending=self._hist_sort_desc,
            locale=self.language,
        )
        total_cnt = len(row.items)
        shown_cnt = len(filtered)
        self._hist_items_count_var.set(f"{shown_cnt}/{total_cnt}" if shown_cnt != total_cnt else f"{total_cnt}")

        for idx, item in enumerate(filtered):
            zebra = "even" if idx % 2 == 0 else "odd"
            tags = [zebra]
            tier_raw = str(item.get("tier") or "").strip().casefold()
            if tier_raw == "gold":
                tags.append("tier_gold")
            elif tier_raw == "purple":
                tags.append("tier_purple")
            self.items_tree.insert(
                "", "end",
                values=(item["name"], item["_group_label"], item["_tier_label"], str(item["quantity"])),
                tags=tuple(tags),
            )
        return filtered

    # ------------------------------------------------------------------
    # Tab 3 — Settings Actions (Live-Applied to Overlay & Status Bar)
    # ------------------------------------------------------------------

    def _cancel_pending_opacity_save(self) -> None:
        job = getattr(self, "_opacity_save_job", None)
        self._opacity_save_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _flush_pending_settings_saves(self) -> bool:
        """Synchronously flush any debounced slider/settings edit so quick close/tab-switch never drops changes."""
        self._cancel_pending_opacity_save()
        if not getattr(self, "_pending_opacity_save", False):
            return False
        self._pending_opacity_save = False
        if not getattr(self, "_closed", False):
            self._persist_overlay_and_status_settings()
            return True
        return False

    def _sync_external_settings_from_disk(self, *, apply_ui: bool = True) -> bool:
        """3-way merge external changes to ``overlay-settings.json`` / ``status-bar-settings.json``.

        Prevents read-modify-write clobbering when an external hotkey,
        ``DesktopOverlay`` (e.g. Alt+Drag Orders position or dock hint), or
        another tool modifies settings on disk while ``ManagerWindow`` is open:
        - Fields the user did NOT edit in ManagerWindow adopt the new disk value.
        - Fields the user IS currently editing in ManagerWindow keep the user's edit.
        """
        ov_store = getattr(self, "_overlay_store", None)
        st_store = getattr(self, "_status_store", None)
        if ov_store is None or st_store is None:
            return False
        stamps = getattr(self, "_settings_file_stamps", None)
        if not isinstance(stamps, dict):
            stamps = self._settings_file_stamps = {}

        ov_sig = settings_file_signature(ov_store.path)
        st_sig = settings_file_signature(st_store.path)
        ov_changed = ov_sig is not None and stamps.get(ov_store.path) != ov_sig
        st_changed = st_sig is not None and stamps.get(st_store.path) != st_sig
        if not ov_changed and not st_changed:
            return False

        disk_ov = ov_store.load()
        disk_st = st_store.load()
        if ov_sig is not None:
            stamps[ov_store.path] = ov_sig
        if st_sig is not None:
            stamps[st_store.path] = st_sig

        base_ov = getattr(self, "overlay_settings", disk_ov)
        base_st = getattr(self, "status_settings", disk_st)

        def _pick_disk(attr: str, *, prefer_status: bool = False):
            b_ov = getattr(base_ov, attr, None)
            b_st = getattr(base_st, attr, None)
            d_ov = getattr(disk_ov, attr, None)
            d_st = getattr(disk_st, attr, None)
            if prefer_status:
                if st_changed and d_st != b_st:
                    return d_st, b_st, True
                if ov_changed and d_ov != b_ov:
                    return d_ov, b_ov, True
                return (d_st if st_changed else d_ov), (b_st if prefer_status else b_ov), False
            if ov_changed and d_ov != b_ov:
                return d_ov, b_ov, True
            if st_changed and d_st != b_st:
                return d_st, b_st, True
            return (d_ov if ov_changed else d_st), b_ov, False

        merged_any = False
        theme_changed = False
        lang_changed = False
        streamer_changed = False
        hotkeys_changed = False
        master_hide_changed = False
        chime_changed = False
        mode_pills_changed = False

        # Preserve non-UI overlay geometry / Alt+Drag / hint fields from disk unconditionally.
        self.overlay_settings = replace(
            self.overlay_settings,
            x=disk_ov.x,
            y=disk_ov.y,
            width=disk_ov.width,
            height=disk_ov.height,
            position_mode=disk_ov.position_mode,
            retention_ms=disk_ov.retention_ms,
            farm_dock_hint_seen=bool(disk_ov.farm_dock_hint_seen or self.overlay_settings.farm_dock_hint_seen),
            orders_overlay_rel_x=disk_ov.orders_overlay_rel_x if ov_changed else self.overlay_settings.orders_overlay_rel_x,
            orders_overlay_rel_y=disk_ov.orders_overlay_rel_y if ov_changed else self.overlay_settings.orders_overlay_rel_y,
        )
        self.status_settings = replace(
            self.status_settings,
            x=disk_st.x,
            y=disk_st.y,
            width=disk_st.width,
            height=disk_st.height,
            position_mode=disk_st.position_mode,
            retention_ms=disk_st.retention_ms,
            farm_dock_hint_seen=bool(disk_st.farm_dock_hint_seen or self.status_settings.farm_dock_hint_seen),
            orders_overlay_rel_x=disk_st.orders_overlay_rel_x if st_changed else self.status_settings.orders_overlay_rel_x,
            orders_overlay_rel_y=disk_st.orders_overlay_rel_y if st_changed else self.status_settings.orders_overlay_rel_y,
        )

        self._suppress_settings_events = True
        try:
            # Theme
            ext_theme, base_theme, chg = _pick_disk("theme")
            if chg and normalize_theme(self._theme_var.get()) == normalize_theme(base_theme):
                norm_t = normalize_theme(ext_theme)
                if norm_t != self.theme:
                    self.theme = norm_t
                    self._theme_var.set(norm_t)
                    theme_changed = True
                    merged_any = True

            # Opacity
            ext_op, base_op, chg = _pick_disk("opacity")
            if chg and int(round(float(self._opacity_var.get()))) == int(round(float(base_op) * 100)):
                pct = max(20, min(100, int(round(float(ext_op) * 100))))
                self._opacity_var.set(pct)
                self._opacity_label_var.set(f"{pct}%")
                merged_any = True

            # UI Language
            ext_lang, base_lang, chg = _pick_disk("language")
            if chg and self.language == self._coerce_language_for_build(base_lang):
                coerced = self._coerce_language_for_build(ext_lang)
                if coerced != self.language:
                    self.language = coerced
                    lang_changed = True
                    merged_any = True

            # Game Language
            ext_gl, base_gl, chg = _pick_disk("game_language")
            if chg and self.game_language == self._coerce_game_language_for_build(base_gl):
                coerced_gl = self._coerce_game_language_for_build(ext_gl)
                if coerced_gl != self.game_language:
                    self.game_language = coerced_gl
                    disp_gl = getattr(self, "_game_lang_code_to_display", {}).get(coerced_gl)
                    if disp_gl:
                        self._game_lang_choice_var.set(disp_gl)
                    merged_any = True

            # Streamer Mode (and legacy exclude_from_capture alias)
            ext_sm, base_sm, chg = _pick_disk("streamer_mode")
            if chg and bool(self._streamer_mode_var.get()) == bool(base_sm):
                self._streamer_mode_var.set(bool(ext_sm))
                self._exclude_capture_var.set(bool(ext_sm))
                streamer_changed = True
                merged_any = True

            # Tracking UID override
            ext_uid, base_uid, chg = _pick_disk("tracking_uid_override")
            if chg and getattr(self, "_tracking_uid_override", None) == base_uid:
                self._tracking_uid_override = ext_uid
                merged_any = True

            # Close-to-tray / Startup / Auto-start / Auto-updates
            ext_ct, base_ct, chg = _pick_disk("close_to_tray")
            if chg and (self._close_behavior_var.get() != "exit") == bool(base_ct):
                self.close_to_tray = bool(ext_ct)
                self._close_behavior_var.set("tray" if self.close_to_tray else "exit")
                merged_any = True

            ext_asg, base_asg, chg = _pick_disk("auto_start_overlay_with_game")
            if chg and hasattr(self, "_auto_start_game_var") and bool(self._auto_start_game_var.get()) == bool(base_asg):
                self._auto_start_game_var.set(bool(ext_asg))
                merged_any = True

            ext_acu, base_acu, chg = _pick_disk("auto_check_updates")
            if chg and bool(self._auto_check_updates_var.get()) == bool(base_acu):
                self._auto_check_updates_var.set(bool(ext_acu))
                merged_any = True

            ext_aiu, base_aiu, chg = _pick_disk("auto_install_updates")
            if chg and bool(self._auto_install_updates_var.get()) == bool(base_aiu):
                self._auto_install_updates_var.set(bool(ext_aiu))
                merged_any = True

            # Simple boolean HUD/Overlay vars
            bool_var_specs = (
                ("master_auto_hide_enabled", "_master_auto_hide_enabled_var", True),
                ("row1_compact", "_row1_compact_var", True),
                ("row1_show_clock", "_row1_show_clock_var", True),
                ("row1_show_playtime", "_row1_show_playtime_var", True),
                ("row1_show_stamina", "_row1_show_stamina_var", True),
                ("row1_show_coins", "_row1_show_coins_var", True),
                ("row2_enabled", "_row2_enabled_var", True),
                ("row2_compact", "_row2_compact_var", True),
                ("row2_show_fish", "_row2_show_fish_var", True),
                ("row2_show_shore", "_row2_show_shore_var", True),
                ("row2_show_bug", "_row2_show_bug_var", True),
                ("row2_auto_hide_enabled", "_row2_auto_hide_enabled_var", True),
                ("show_status_gather_row", "_show_row3_var", True),
                ("row3_compact", "_row3_compact_var", True),
                ("row3_auto_hide_enabled", "_row3_auto_hide_enabled_var", True),
                ("activity_overlay_enabled", "_activity_overlay_enabled_var", False),
                ("activity_auto_hide_enabled", "_activity_auto_hide_enabled_var", True),
                ("show_orders_overlay", "_show_orders_overlay_var", True),
                ("orders_overlay_compact", "_orders_overlay_compact_var", True),
                ("orders_auto_hide_enabled", "_orders_auto_hide_enabled_var", True),
                ("order_complete_sound_enabled", "_order_chime_enabled_var", True),
                ("hotkeys_enabled", "_hotkeys_enabled_var", False),
            )
            for field_name, var_attr, pref_st in bool_var_specs:
                var = getattr(self, var_attr, None)
                if var is None:
                    continue
                ext_v, base_v, chg = _pick_disk(field_name, prefer_status=pref_st)
                if chg and bool(var.get()) == bool(base_v):
                    var.set(bool(ext_v))
                    merged_any = True
                    if field_name == "master_auto_hide_enabled":
                        master_hide_changed = True
                    elif field_name in ("row1_compact", "row2_compact", "row3_compact", "orders_overlay_compact"):
                        mode_pills_changed = True
                    elif field_name == "order_complete_sound_enabled":
                        chime_changed = True
                    elif field_name == "hotkeys_enabled":
                        hotkeys_changed = True

            # Gather categories per-key 3-way merge
            ext_gcats, base_gcats, chg = _pick_disk("status_gather_categories", prefer_status=True)
            if chg and isinstance(ext_gcats, dict) and isinstance(base_gcats, dict):
                for cat, var in getattr(self, "_gather_vars", {}).items():
                    b_cat = bool(base_gcats.get(cat, True))
                    e_cat = bool(ext_gcats.get(cat, True))
                    if e_cat != b_cat and bool(var.get()) == b_cat:
                        var.set(e_cat)
                        merged_any = True

            # Duration & numeric settings
            dur_specs = (
                ("master_auto_hide_seconds", "_master_auto_hide_seconds", "_status_auto_hide_var", "_status_auto_hide_val_to_display", normalize_master_auto_hide_seconds),
                ("row2_auto_hide_seconds", "_row2_auto_hide_seconds", "_row2_auto_hide_var", "_row2_auto_hide_val_to_display", normalize_row2_auto_hide_seconds),
                ("gather_row_auto_hide_seconds", "_gather_row_auto_hide_seconds", "_row3_auto_hide_var", "_row3_auto_hide_val_to_display", normalize_gather_row_auto_hide_seconds),
                ("activity_auto_hide_seconds", "_activity_auto_hide_seconds", "_activity_auto_hide_var", "_activity_auto_hide_val_to_display", normalize_activity_auto_hide_seconds),
                ("orders_auto_hide_seconds", "_orders_auto_hide_seconds", "_orders_auto_hide_var", "_orders_auto_hide_val_to_display", normalize_orders_auto_hide_seconds),
            )
            for field_name, attr_name, disp_var_attr, map_attr, norm_fn in dur_specs:
                ext_s, base_s, chg = _pick_disk(field_name, prefer_status=True)
                if chg and getattr(self, attr_name, None) == norm_fn(base_s):
                    norm_s = norm_fn(ext_s)
                    setattr(self, attr_name, norm_s)
                    disp = getattr(self, map_attr, {}).get(norm_s)
                    disp_var = getattr(self, disp_var_attr, None)
                    if disp and disp_var is not None:
                        disp_var.set(disp)
                    merged_any = True

            # Transition ms
            ext_tr, base_tr, chg = _pick_disk("hud_transition_ms", prefer_status=True)
            if chg and getattr(self, "_hud_transition_ms", DEFAULT_HUD_TRANSITION_MS) == normalize_hud_transition_ms(base_tr):
                norm_tr = normalize_hud_transition_ms(ext_tr)
                self._hud_transition_ms = norm_tr
                if hasattr(self, "_hud_motion_enabled_var"):
                    self._hud_motion_enabled_var.set(norm_tr > 0)
                merged_any = True

            # Order Chime tone & volume
            ext_tone, base_tone, chg = _pick_disk("order_complete_sound_tone", prefer_status=True)
            if chg and getattr(self, "_order_chime_tone_code", None) == normalize_order_sound_tone(base_tone):
                self._order_chime_tone_code = normalize_order_sound_tone(ext_tone)
                t_disp = getattr(self, "_order_chime_tone_code_to_disp", {}).get(self._order_chime_tone_code)
                if t_disp:
                    self._order_chime_tone_var.set(t_disp)
                chime_changed = True
                merged_any = True

            ext_vol, base_vol, chg = _pick_disk("order_complete_sound_volume", prefer_status=True)
            if chg and getattr(self, "_order_chime_volume_val", None) == normalize_order_sound_volume(base_vol):
                self._order_chime_volume_val = normalize_order_sound_volume(ext_vol)
                self._order_chime_volume_var.set(f"{self._order_chime_volume_val}%")
                chime_changed = True
                merged_any = True

            # Hotkey bindings per-action 3-way merge
            ext_hk, base_hk, chg = _pick_disk("hotkey_bindings")
            if chg and isinstance(ext_hk, dict) and isinstance(base_hk, dict):
                cur_hk = getattr(self, "_hotkey_bindings", {})
                for act in HOTKEY_ACTIONS:
                    b_val = str(base_hk.get(act, "") or "")
                    e_val = str(ext_hk.get(act, "") or "")
                    if e_val != b_val and str(cur_hk.get(act, "") or "") == b_val:
                        cur_hk[act] = e_val
                        hotkeys_changed = True
                        merged_any = True
        finally:
            self._suppress_settings_events = False

        if merged_any and apply_ui:
            self.overlay_settings = disk_ov if ov_changed else self.overlay_settings
            self.status_settings = disk_st if st_changed else self.status_settings
            if hotkeys_changed:
                if self._hotkey_manager is not None:
                    self._hotkey_report = self._hotkey_manager.update(
                        enabled=bool(self._hotkeys_enabled_var.get()),
                        bindings=self._hotkey_bindings,
                    )
                self._sync_hotkey_ui()
            if master_hide_changed:
                self._sync_master_auto_hide_lock_ui()
            if mode_pills_changed:
                self._sync_hud_mode_pills_from_vars()
            if chime_changed:
                self._sync_order_chime_controls()
            if streamer_changed:
                self._apply_manager_display_affinity()
                try:
                    self.refresh_profiles()
                    self.refresh_history()
                    self.refresh_orders()
                except Exception:
                    pass
            if theme_changed and hasattr(self, "_palette"):
                old_p = self._palette
                new_p = resolve_manager_palette(self.theme)
                self._apply_theme_in_place(old_p, new_p)
            if lang_changed:
                self._rebuild_preserving_state()
            self._sync_hud_preset_bar()
        return merged_any

    def _persist_overlay_and_status_settings(self) -> None:
        self._cancel_pending_opacity_save()
        self._pending_opacity_save = False
        external_merged = self._sync_external_settings_from_disk(apply_ui=False)
        opacity_val = max(0.20, min(1.0, float(self._opacity_var.get()) / 100.0))
        gather_map = {cat: bool(var.get()) for cat, var in self._gather_vars.items()}
        show_row3 = bool(self._show_row3_var.get())
        master_hide_on = bool(self._master_auto_hide_enabled_var.get())
        master_hide_s = normalize_master_auto_hide_seconds(
            getattr(self, "_master_auto_hide_seconds", DEFAULT_MASTER_AUTO_HIDE_SECONDS)
        )
        status_auto_hide_s = master_hide_s if master_hide_on else 0
        self._status_auto_hide_seconds = status_auto_hide_s
        hud_transition_ms = normalize_hud_transition_ms(
            getattr(self, "_hud_transition_ms", DEFAULT_HUD_TRANSITION_MS)
        )
        row1_compact = bool(self._row1_compact_var.get())
        row1_show_clock = bool(self._row1_show_clock_var.get())
        row1_show_playtime = bool(self._row1_show_playtime_var.get())
        row1_show_stamina = bool(self._row1_show_stamina_var.get())
        row1_show_coins = bool(self._row1_show_coins_var.get())
        row2_enabled = bool(self._row2_enabled_var.get())
        row2_compact = bool(self._row2_compact_var.get())
        row2_show_fish = bool(self._row2_show_fish_var.get())
        row2_show_shore = bool(self._row2_show_shore_var.get())
        row2_show_bug = bool(self._row2_show_bug_var.get())
        row2_auto_hide_enabled = bool(self._row2_auto_hide_enabled_var.get())
        row2_auto_hide_seconds = normalize_row2_auto_hide_seconds(
            getattr(self, "_row2_auto_hide_seconds", DEFAULT_ROW2_AUTO_HIDE_SECONDS)
        )
        row3_compact = bool(self._row3_compact_var.get())
        row3_auto_hide_enabled = bool(self._row3_auto_hide_enabled_var.get())
        gather_row_auto_hide_s = normalize_gather_row_auto_hide_seconds(
            getattr(self, "_gather_row_auto_hide_seconds", DEFAULT_GATHER_ROW_AUTO_HIDE_SECONDS)
        )
        row3_auto_hide_s = gather_row_auto_hide_s if row3_auto_hide_enabled else 0
        self._row3_auto_hide_seconds = row3_auto_hide_s
        activity_overlay_enabled = bool(self._activity_overlay_enabled_var.get())
        activity_auto_hide_enabled = bool(self._activity_auto_hide_enabled_var.get())
        activity_auto_hide_seconds = normalize_activity_auto_hide_seconds(
            getattr(self, "_activity_auto_hide_seconds", DEFAULT_ACTIVITY_AUTO_HIDE_SECONDS)
        )
        orders_overlay_compact = bool(self._orders_overlay_compact_var.get())
        orders_auto_hide_enabled = bool(self._orders_auto_hide_enabled_var.get())
        orders_auto_hide_seconds = normalize_orders_auto_hide_seconds(
            getattr(self, "_orders_auto_hide_seconds", DEFAULT_ORDERS_AUTO_HIDE_SECONDS)
        )
        # Farm Speed / Session Goal dock & strip removed (covered by Status Bar & Orders);
        # persist disabled flags while keeping legacy JSON schema fields compatible.
        show_farm_rate = False
        show_farm_goal_btn = False
        farm_timer_side = normalize_farm_timer_side(self._farm_timer_side_code)
        farm_goals_map = {
            cat: {
                "enabled": False,
                "target": normalize_session_goal_target(self._farm_goal_target_vars[cat].get()),
            }
            for cat in FARM_GOAL_CATEGORIES
        }
        goal_enabled = False
        first_enabled_cat = "fish"
        goal_target = int(farm_goals_map[first_enabled_cat]["target"])
        close_tray = self._close_behavior_var.get() != "exit"
        start_win = bool(self._start_windows_var.get())
        auto_game = bool(self._auto_start_game_var.get()) if hasattr(self, "_auto_start_game_var") else False
        tracking_override = getattr(self, "_tracking_uid_override", None)
        auto_check = bool(self._auto_check_updates_var.get())
        auto_install = bool(self._auto_install_updates_var.get())
        streamer_mode = bool(self._streamer_mode_var.get())
        exclude_cap = streamer_mode
        try:
            self._exclude_capture_var.set(streamer_mode)
        except Exception:
            pass
        show_orders_overlay = bool(self._show_orders_overlay_var.get())
        # Preserve any Alt+Drag Orders Overlay coordinates written on disk by DesktopOverlay.
        disk_status = self._status_store.load()
        orders_rel_x = getattr(disk_status, "orders_overlay_rel_x", self.status_settings.orders_overlay_rel_x)
        orders_rel_y = getattr(disk_status, "orders_overlay_rel_y", self.status_settings.orders_overlay_rel_y)

        shared_fields = dict(
            theme=self.theme,
            opacity=opacity_val,
            locale=self.language,
            language=self.language,
            game_language=self.game_language,
            close_to_tray=close_tray,
            start_with_windows=start_win,
            auto_start_overlay_with_game=auto_game,
            tracking_uid_override=tracking_override,
            auto_check_updates=auto_check,
            auto_install_updates=auto_install,
            exclude_from_capture=exclude_cap,
            streamer_mode=streamer_mode,
            edition=self.edition,
            show_status_gather_row=show_row3,
            status_gather_categories=gather_map,
            row3_auto_hide_seconds=row3_auto_hide_s,
            status_auto_hide_seconds=status_auto_hide_s,
            master_auto_hide_enabled=master_hide_on,
            master_auto_hide_seconds=master_hide_s,
            hud_transition_ms=hud_transition_ms,
            row1_compact=row1_compact,
            row1_show_clock=row1_show_clock,
            row1_show_playtime=row1_show_playtime,
            row1_show_stamina=row1_show_stamina,
            row1_show_coins=row1_show_coins,
            row2_enabled=row2_enabled,
            row2_compact=row2_compact,
            row2_show_fish=row2_show_fish,
            row2_show_shore=row2_show_shore,
            row2_show_bug=row2_show_bug,
            row2_auto_hide_enabled=row2_auto_hide_enabled,
            row2_auto_hide_seconds=row2_auto_hide_seconds,
            row3_compact=row3_compact,
            row3_auto_hide_enabled=row3_auto_hide_enabled,
            gather_row_auto_hide_seconds=gather_row_auto_hide_s,
            activity_overlay_enabled=activity_overlay_enabled,
            activity_auto_hide_enabled=activity_auto_hide_enabled,
            activity_auto_hide_seconds=activity_auto_hide_seconds,
            show_farm_rate_on_status=show_farm_rate,
            show_farm_goal_button=show_farm_goal_btn,
            farm_timer_side=farm_timer_side,
            farm_goals=farm_goals_map,
            session_goal_enabled=goal_enabled,
            session_goal_target=goal_target,
            show_orders_overlay=show_orders_overlay,
            orders_overlay_compact=orders_overlay_compact,
            orders_auto_hide_enabled=orders_auto_hide_enabled,
            orders_auto_hide_seconds=orders_auto_hide_seconds,
            orders_overlay_rel_x=orders_rel_x,
            orders_overlay_rel_y=orders_rel_y,
            order_complete_sound_enabled=bool(self._order_chime_enabled_var.get()),
            order_complete_sound_tone=normalize_order_sound_tone(self._order_chime_tone_code),
            order_complete_sound_volume=normalize_order_sound_volume(self._order_chime_volume_val),
            hotkeys_enabled=bool(self._hotkeys_enabled_var.get()),
            hotkey_bindings=dict(self._hotkey_bindings),
        )
        self.close_to_tray = close_tray
        self.start_with_windows = start_win
        self.overlay_settings = self._overlay_store.save(
            replace(self.overlay_settings, visible=activity_overlay_enabled, **shared_fields)
        )
        self.status_settings = self._status_store.save(
            replace(self.status_settings, **shared_fields)
        )
        self._record_settings_file_stamps()
        if external_merged:
            self._sync_master_auto_hide_lock_ui()
            self._sync_hud_mode_pills_from_vars()
            self._sync_order_chime_controls()
            self._sync_hotkey_ui()
            self._apply_manager_display_affinity()
        self._sync_hud_preset_bar()
        if self.tray is not None:
            self.tray.update_status(locale=self.language)
        self._status_bar_var.set(self._t("settings.saved_live"))

    def _sync_hud_preset_bar(self) -> None:
        btns = getattr(self, "_hud_preset_btns", None)
        if not btns:
            return
        active_key = detect_active_hud_preset(self.overlay_settings)
        for pkey, btn in btns.items():
            is_act = active_key == pkey
            try:
                if btn.winfo_exists():
                    btn.configure(variant="primary" if is_act else "secondary", bold=is_act)
            except Exception:
                pass
        badge = getattr(self, "_hud_preset_custom_badge", None)
        if badge is not None:
            try:
                if badge.winfo_exists():
                    if active_key == HUD_PRESET_CUSTOM:
                        if not badge.winfo_manager():
                            badge.pack(side="right")
                    elif badge.winfo_manager():
                        badge.pack_forget()
            except Exception:
                pass

    def _sync_hud_mode_pills_from_vars(self) -> None:
        groups = getattr(self, "_hud_mode_pill_groups", {})
        var_map = {
            "row1": self._row1_compact_var,
            "row2": self._row2_compact_var,
            "row3": self._row3_compact_var,
            "orders": self._orders_overlay_compact_var,
        }
        for key, pair in groups.items():
            var = var_map.get(key)
            if var is None or not isinstance(pair, tuple) or len(pair) != 2:
                continue
            compact_flag = bool(var.get())
            full_btn, comp_btn = pair
            try:
                if full_btn.winfo_exists():
                    full_btn.configure(variant="secondary" if compact_flag else "primary", bold=(not compact_flag))
                if comp_btn.winfo_exists():
                    comp_btn.configure(variant="primary" if compact_flag else "secondary", bold=compact_flag)
            except Exception:
                pass

    def apply_hud_preset_from_ui(self, preset_key: str) -> str:
        """Atomically apply one of the 4 HUD Presets, sync all Settings widgets & running Overlay."""
        new_ov = apply_hud_preset(self.overlay_settings, preset_key)
        new_st = apply_hud_preset(self.status_settings, preset_key)
        self._suppress_settings_events = True
        try:
            self._row1_compact_var.set(bool(new_st.row1_compact))
            self._row2_enabled_var.set(bool(new_st.row2_enabled))
            self._row2_compact_var.set(bool(new_st.row2_compact))
            self._show_row3_var.set(bool(new_st.show_status_gather_row))
            self._row3_compact_var.set(bool(new_st.row3_compact))
            self._activity_overlay_enabled_var.set(bool(new_ov.activity_overlay_enabled and new_ov.visible))
            self._activity_auto_hide_enabled_var.set(bool(new_st.activity_auto_hide_enabled))
            self._activity_auto_hide_seconds = normalize_activity_auto_hide_seconds(new_st.activity_auto_hide_seconds)
            act_disp = getattr(self, "_activity_auto_hide_val_to_display", {}).get(self._activity_auto_hide_seconds)
            if act_disp:
                self._activity_auto_hide_var.set(act_disp)
            self._show_orders_overlay_var.set(bool(new_st.show_orders_overlay))
            self._orders_overlay_compact_var.set(bool(new_st.orders_overlay_compact))
            self._order_chime_enabled_var.set(bool(new_st.order_complete_sound_enabled))
            self._streamer_mode_var.set(bool(new_ov.streamer_mode))
            self._exclude_capture_var.set(bool(new_ov.streamer_mode))
        finally:
            self._suppress_settings_events = False

        self._sync_hud_mode_pills_from_vars()
        self._sync_order_chime_controls()
        self._apply_manager_display_affinity()
        self._persist_overlay_and_status_settings()
        self.refresh_profiles()
        self.refresh_history()
        self.refresh_orders()
        spec = HUD_PRESETS[preset_key]
        self._status_bar_var.set(self._t("presets.applied_toast", preset=self._t(spec.label_key)))
        return detect_active_hud_preset(self.overlay_settings)

    def _sync_order_chime_controls(self) -> None:
        enabled = bool(self._order_chime_enabled_var.get())
        for attr in ("order_chime_tone_combo", "order_chime_volume_combo"):
            widget = getattr(self, attr, None)
            if widget is not None:
                try:
                    widget.set_disabled(not enabled)
                except Exception:
                    pass

    def _on_order_chime_changed(self) -> None:
        if self._suppress_settings_events:
            return
        self._sync_order_chime_controls()
        self._persist_overlay_and_status_settings()

    def _on_order_chime_tone_selected(self) -> None:
        if self._suppress_settings_events:
            return
        code = getattr(self, "_order_chime_tone_disp_to_code", {}).get(self._order_chime_tone_var.get())
        if not code:
            return
        self._order_chime_tone_code = normalize_order_sound_tone(code)
        self._persist_overlay_and_status_settings()

    def _on_order_chime_volume_selected(self) -> None:
        if self._suppress_settings_events:
            return
        val = getattr(self, "_order_chime_vol_disp_to_val", {}).get(self._order_chime_volume_var.get())
        if val is None:
            return
        self._order_chime_volume_val = normalize_order_sound_volume(val)
        self._persist_overlay_and_status_settings()

    def preview_order_complete_chime(self, *, play_fn=None) -> bool:
        """Play a non-blocking preview of the selected Order Complete Chime tone & volume."""
        ok = play_order_complete_chime(
            tone=self._order_chime_tone_code,
            volume=self._order_chime_volume_val,
            enabled=True,
            play_fn=play_fn,
        )
        self._status_bar_var.set(
            self._t("orders.chime_preview_toast", volume=self._order_chime_volume_val)
        )
        return ok

    def _rebuild_preserving_state(self) -> None:
        selected_tab = self.notebook.index(self.notebook.select()) if hasattr(self, "notebook") else 0
        lang_changed = getattr(self, "_last_built_language", None) != self.language
        if lang_changed:
            for var_name in (
                "_lang_pending_note_var",
                "_lang_dl_status_var",
                "_lang_packs_status_var",
                "_update_status_var",
                "_error_log_status_var",
                "_settings_backup_status_var",
                "_data_backup_status_var",
                "_hotkeys_status_var",
                "_settings_search_status_var",
                "_diagnostics_status_var",
                "_cleanup_status_var",
                "_hist_group_var",
                "_hist_tier_var",
            ):
                var = getattr(self, var_name, None)
                if var is not None:
                    try:
                        var.set("")
                    except Exception:
                        pass
        with self._atomic_redraw(full_frame=True):
            self._build_ui()
            self._apply_theme_styles()
            self._apply_window_icons()
            self._refresh_status_indicators()
            self._set_update_buttons_state(busy=self._update_in_progress)
            self.refresh_profiles()
            self.refresh_history()
            self.refresh_orders()
            try:
                self.notebook.select(selected_tab)
            except Exception:
                pass

    def _on_language_changed(self) -> None:
        if self._suppress_settings_events:
            return
        info = self._lang_display_to_info.get(self._lang_choice_var.get())
        if info is None or info.code == self.language:
            return
        if not is_language_installed(info.code, data_dir=self.data_dir, manifest=self._lang_pack_manifest):
            self._suppress_settings_events = True
            try:
                self._lang_choice_var.set(self._lang_code_to_display.get(self.language, self._lang_choice_var.get()))
            finally:
                self._suppress_settings_events = False
            self.start_lang_pack_download(info.code, target_slot="ui")
            return
        self.language = info.code
        try:
            register_private_font(self._asset_root, locale=self.language, data_dir=self.data_dir)
        except Exception:
            pass
        self._lang_pending_note_var.set("")
        # Reset localized History dropdown display labels cleanly on language switch
        self._hist_group_var.set("")
        self._hist_tier_var.set("")
        self._persist_overlay_and_status_settings()
        self._rebuild_preserving_state()
        self._sync_lang_note_visibility()

    def _on_game_language_changed(self) -> None:
        if self._suppress_settings_events:
            return
        code = self._game_lang_display_to_code.get(self._game_lang_choice_var.get())
        if not code:
            return
        norm_game = normalize_game_language(code, default=DEFAULT_GAME_LANGUAGE)
        if norm_game != GAME_LANGUAGE_AUTO and not is_language_installed(
            norm_game, data_dir=self.data_dir, manifest=self._lang_pack_manifest,
        ):
            self._suppress_settings_events = True
            try:
                self._game_lang_choice_var.set(
                    self._game_lang_code_to_display.get(self.game_language, self._game_lang_choice_var.get())
                )
            finally:
                self._suppress_settings_events = False
            self.start_lang_pack_download(norm_game, target_slot="game")
            return
        self.game_language = norm_game
        self._persist_overlay_and_status_settings()
        self._refresh_lang_packs_panel()

    def _on_status_extras_changed(self) -> None:
        if self._suppress_settings_events:
            return
        self._persist_overlay_and_status_settings()

    def _on_farm_timer_side_changed(self) -> None:
        if self._suppress_settings_events:
            return
        code = self._farm_timer_side_display_to_code.get(self._farm_timer_side_var.get())
        if not code:
            return
        self._farm_timer_side_code = normalize_farm_timer_side(code)
        self._persist_overlay_and_status_settings()

    def _on_farm_goal_changed(self) -> None:
        if self._suppress_settings_events:
            return
        self._persist_overlay_and_status_settings()

    def _on_farm_goal_target_commit(self, category: str) -> None:
        if self._suppress_settings_events or category not in self._farm_goal_target_vars:
            return
        clamped = normalize_session_goal_target(self._farm_goal_target_vars[category].get())
        self._farm_goal_target_vars[category].set(str(clamped))
        self._persist_overlay_and_status_settings()

    def _on_farm_goal_apply_all(self) -> None:
        if self._suppress_settings_events:
            return
        for cat in FARM_GOAL_CATEGORIES:
            clamped = normalize_session_goal_target(self._farm_goal_target_vars[cat].get())
            self._farm_goal_target_vars[cat].set(str(clamped))
        self._persist_overlay_and_status_settings()

    def _on_master_auto_hide_toggled(self) -> None:
        if self._suppress_settings_events:
            return
        self._sync_master_auto_hide_lock_ui()
        self._persist_overlay_and_status_settings()

    def _on_status_auto_hide_changed(self) -> None:
        if self._suppress_settings_events:
            return
        val = self._status_auto_hide_display_to_val.get(self._status_auto_hide_var.get())
        if val is None:
            return
        self._master_auto_hide_seconds = normalize_master_auto_hide_seconds(val)
        self._status_auto_hide_seconds = self._master_auto_hide_seconds if bool(self._master_auto_hide_enabled_var.get()) else 0
        self._persist_overlay_and_status_settings()

    def _on_hud_motion_toggled(self) -> None:
        if self._suppress_settings_events:
            return
        enabled = bool(self._hud_motion_enabled_var.get())
        self._hud_transition_ms = 250 if enabled else 0
        self._persist_overlay_and_status_settings()

    def _on_hud_transition_changed(self, ms_val: int) -> None:
        if self._suppress_settings_events:
            return
        norm = normalize_hud_transition_ms(ms_val)
        self._hud_transition_ms = norm
        try:
            self._hud_motion_enabled_var.set(norm > 0)
        except Exception:
            pass
        for v, btn in getattr(self, "_hud_transition_btns", {}).items():
            try:
                btn.configure(variant="primary" if v == norm else "secondary", bold=(v == norm))
            except Exception:
                pass
        self._persist_overlay_and_status_settings()

    def _on_row1_metric_toggled(self, metric_key: str) -> None:
        if self._suppress_settings_events:
            return
        vars_map = {
            "clock": self._row1_show_clock_var,
            "playtime": self._row1_show_playtime_var,
            "stamina": self._row1_show_stamina_var,
            "coins": self._row1_show_coins_var,
        }
        # Safety guard: prevent disabling all 4 Row 1 metric chips simultaneously!
        if not any(bool(v.get()) for v in vars_map.values()):
            vars_map[metric_key].set(True)
            return
        self._persist_overlay_and_status_settings()

    def _on_hud_customization_changed(self) -> None:
        if self._suppress_settings_events:
            return
        self._persist_overlay_and_status_settings()

    def _on_row2_auto_hide_changed(self) -> None:
        if self._suppress_settings_events:
            return
        val = self._row2_auto_hide_display_to_val.get(self._row2_auto_hide_var.get())
        if val is None:
            return
        self._row2_auto_hide_seconds = normalize_row2_auto_hide_seconds(val)
        self._persist_overlay_and_status_settings()

    def _on_activity_auto_hide_changed(self) -> None:
        if self._suppress_settings_events:
            return
        val = self._activity_auto_hide_display_to_val.get(self._activity_auto_hide_var.get())
        if val is None:
            return
        self._activity_auto_hide_seconds = normalize_activity_auto_hide_seconds(val)
        self._persist_overlay_and_status_settings()

    def _on_orders_auto_hide_changed(self) -> None:
        if self._suppress_settings_events:
            return
        val = self._orders_auto_hide_display_to_val.get(self._orders_auto_hide_var.get())
        if val is None:
            return
        self._orders_auto_hide_seconds = normalize_orders_auto_hide_seconds(val)
        self._persist_overlay_and_status_settings()

    def _on_appearance_changed(self) -> None:
        if self._suppress_settings_events:
            return
        new_theme = normalize_theme(self._theme_var.get())
        if new_theme == self.theme:
            return
        old_p = self._palette
        self.theme = new_theme
        new_p = resolve_manager_palette(self.theme)
        self._apply_theme_in_place(old_p, new_p)
        self._persist_overlay_and_status_settings()

    def _on_opacity_changed(self) -> None:
        if self._suppress_settings_events:
            return
        pct = max(20, min(100, int(round(float(self._opacity_var.get())))))
        self._opacity_label_var.set(f"{pct}%")
        slider = getattr(self, "opacity_scale", None)
        if slider is not None and bool(getattr(slider, "_dragging", False)):
            self._pending_opacity_save = True
            self._cancel_pending_opacity_save()
            try:
                self._opacity_save_job = self.root.after(80, self._flush_pending_settings_saves)
                return
            except Exception:
                self._opacity_save_job = None
        self._pending_opacity_save = False
        self._persist_overlay_and_status_settings()

    def _on_gather_toggles_changed(self) -> None:
        self._persist_overlay_and_status_settings()

    def _on_row3_auto_hide_changed(self) -> None:
        if self._suppress_settings_events:
            return
        val = self._row3_auto_hide_display_to_val.get(self._row3_auto_hide_var.get())
        if val is None:
            return
        self._gather_row_auto_hide_seconds = normalize_gather_row_auto_hide_seconds(val)
        self._row3_auto_hide_seconds = self._gather_row_auto_hide_seconds if bool(self._row3_auto_hide_enabled_var.get()) else 0
        self._persist_overlay_and_status_settings()

    def _on_behavior_changed(self, *, remember: bool = True) -> None:
        # An explicit choice in Settings keeps the legacy direct-X behavior.
        # The close modal passes remember=False when it should ask again next time.
        if remember:
            self._close_choice_remembered = True
            self._write_manager_preference("remember_close_choice", True)
        self._persist_overlay_and_status_settings()

    def _on_auto_start_game_changed(self) -> None:
        if self._suppress_settings_events:
            return
        if bool(self._auto_start_game_var.get()):
            self._manual_stopped_game_pid = None
        self._persist_overlay_and_status_settings()

    def _on_auto_update_prefs_changed(self) -> None:
        self._persist_overlay_and_status_settings()

    def _on_exclude_capture_changed(self) -> None:
        val = bool(self._exclude_capture_var.get())
        self._streamer_mode_var.set(val)
        self._on_streamer_mode_changed()

    def _on_streamer_mode_changed(self) -> None:
        val = bool(self._streamer_mode_var.get())
        self._exclude_capture_var.set(val)
        self._apply_manager_display_affinity()
        self._persist_overlay_and_status_settings()
        self.refresh_profiles()
        self.refresh_history()
        self.refresh_orders()

    def _on_start_with_windows_changed(self) -> None:
        enabled = bool(self._start_windows_var.get())
        ok = self._startup_setter(enabled)
        if not ok:
            self._start_windows_var.set(not enabled)
            return
        self._persist_overlay_and_status_settings()
        self._status_bar_var.set(self._t("settings.start_with_windows_saved"))

    def toggle_theme(self) -> str:
        """Toggle between Dark and Light mode live in-place (0 widget destructions)."""
        old_p = self._palette
        self.theme = "light" if self.theme == "dark" else "dark"
        self._suppress_settings_events = True
        try:
            self._theme_var.set(self.theme)
        finally:
            self._suppress_settings_events = False
        new_p = resolve_manager_palette(self.theme)
        self._apply_theme_in_place(old_p, new_p)
        self._persist_overlay_and_status_settings()
        return self.theme

    def choose_data_folder(self, selected_dir: str | Path | None = None) -> Path | None:
        chosen = str(selected_dir) if selected_dir is not None else self._filedialog.askdirectory(
            parent=self.window,
            initialdir=str(self.data_dir),
            title=self._t("settings.section_storage"),
        )
        if not chosen:
            return None
        try:
            new_dir = relocate_data_folder(
                self.data_dir,
                Path(chosen),
                bootstrap_path=bootstrap_config_path(self.app_root),
            )
            self._bind_stores(new_dir)
            self._data_dir_var.set(str(new_dir))
            self.refresh_profiles()
            self.refresh_history()
            self.refresh_orders()
            self._status_bar_var.set(self._t("settings.folder_updated", path=str(new_dir)))
            return new_dir
        except PermissionError:
            self._status_bar_var.set(self._t("settings.folder_not_writable", path=str(chosen)))
            return None
        except OSError as exc:
            self._status_bar_var.set(self._t("settings.folder_error", error=str(exc)))
            return None

    def open_data_folder(self) -> bool:
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            if self._open_folder_fn is not None:
                self._open_folder_fn(self.data_dir)
                self._status_bar_var.set(self._t("settings.folder_opened"))
                return True
            if hasattr(os, "startfile"):
                os.startfile(str(self.data_dir))
                self._status_bar_var.set(self._t("settings.folder_opened"))
                return True
        except OSError as exc:
            self._status_bar_var.set(redact_log_text(str(exc)))
        return False

    def open_backups_folder(self) -> Path:
        """Open ``<data_dir>/backups/`` in Windows Explorer (creating it if needed)."""
        backups_dir = self.data_dir / "backups"
        backups_dir.mkdir(parents=True, exist_ok=True)
        try:
            if self._open_folder_fn is not None:
                self._open_folder_fn(backups_dir)
            elif sys.platform == "win32" and hasattr(os, "startfile"):
                os.startfile(str(backups_dir))
            msg = self._t("backup.folder_opened")
            self._data_backup_status_var.set(msg)
            self._status_bar_var.set(msg)
        except OSError as exc:
            err = redact_log_text(str(exc))
            self._data_backup_status_var.set(err)
            self._status_bar_var.set(err)
        return backups_dir

    def _apply_loaded_settings_to_ui(self, ov: OverlaySettings, st: OverlaySettings) -> None:
        """Synchronize all ManagerWindow settings variables and UI chrome after restore/reset."""
        self.overlay_settings = ov
        self.status_settings = st
        self.language = self._coerce_language_for_build(ov.language)
        self.game_language = normalize_game_language(ov.game_language, default=DEFAULT_GAME_LANGUAGE)
        self.game_language = self._coerce_game_language_for_build(self.game_language)
        self.theme = normalize_theme(ov.theme)
        self.close_to_tray = bool(ov.close_to_tray)
        self._tracking_uid_override = ov.tracking_uid_override
        self._row3_auto_hide_seconds = normalize_row3_auto_hide_seconds(st.row3_auto_hide_seconds)
        self._status_auto_hide_seconds = normalize_status_auto_hide_seconds(st.status_auto_hide_seconds)
        self._master_auto_hide_seconds = normalize_master_auto_hide_seconds(st.master_auto_hide_seconds)
        self._hud_transition_ms = normalize_hud_transition_ms(st.hud_transition_ms)
        self._row2_auto_hide_seconds = normalize_row2_auto_hide_seconds(st.row2_auto_hide_seconds)
        self._gather_row_auto_hide_seconds = normalize_gather_row_auto_hide_seconds(st.gather_row_auto_hide_seconds)
        self._activity_auto_hide_seconds = normalize_activity_auto_hide_seconds(st.activity_auto_hide_seconds)
        self._orders_auto_hide_seconds = normalize_orders_auto_hide_seconds(st.orders_auto_hide_seconds)
        self._farm_timer_side_code = normalize_farm_timer_side(st.farm_timer_side)

        self._suppress_settings_events = True
        try:
            self._theme_var.set(self.theme)
            self._opacity_var.set(round(ov.opacity * 100))
            self._opacity_label_var.set(f"{round(ov.opacity * 100)}%")
            self._exclude_capture_var.set(bool(ov.streamer_mode))
            self._streamer_mode_var.set(bool(ov.streamer_mode))
            self._hud_motion_enabled_var.set(bool(self._hud_transition_ms > 0))
            self._master_auto_hide_enabled_var.set(bool(st.master_auto_hide_enabled))
            self._row1_compact_var.set(bool(st.row1_compact))
            self._row1_show_clock_var.set(bool(st.row1_show_clock))
            self._row1_show_playtime_var.set(bool(st.row1_show_playtime))
            self._row1_show_stamina_var.set(bool(st.row1_show_stamina))
            self._row1_show_coins_var.set(bool(st.row1_show_coins))
            self._row2_enabled_var.set(bool(st.row2_enabled))
            self._row2_compact_var.set(bool(st.row2_compact))
            self._row2_show_fish_var.set(bool(st.row2_show_fish))
            self._row2_show_shore_var.set(bool(st.row2_show_shore))
            self._row2_show_bug_var.set(bool(st.row2_show_bug))
            self._row2_auto_hide_enabled_var.set(bool(st.row2_auto_hide_enabled))
            self._row3_compact_var.set(bool(st.row3_compact))
            self._row3_auto_hide_enabled_var.set(bool(st.row3_auto_hide_enabled))
            self._activity_overlay_enabled_var.set(bool(ov.activity_overlay_enabled and ov.visible))
            self._activity_auto_hide_enabled_var.set(bool(st.activity_auto_hide_enabled))
            self._orders_overlay_compact_var.set(bool(st.orders_overlay_compact))
            self._orders_auto_hide_enabled_var.set(bool(st.orders_auto_hide_enabled))
            self._show_row3_var.set(bool(st.show_status_gather_row))
            for cat in STATUS_GATHER_CATEGORY_KEYS:
                self._gather_vars[cat].set(bool(st.status_gather_categories.get(cat, True)))
            self._show_farm_rate_var.set(bool(st.show_farm_rate_on_status))
            self._show_farm_goal_btn_var.set(bool(st.show_farm_goal_button))
            self._show_orders_overlay_var.set(bool(getattr(st, "show_orders_overlay", True)))
            self._order_chime_enabled_var.set(
                bool(getattr(st, "order_complete_sound_enabled", DEFAULT_ORDER_SOUND_ENABLED))
            )
            self._order_chime_tone_code = normalize_order_sound_tone(
                getattr(st, "order_complete_sound_tone", DEFAULT_ORDER_SOUND_TONE)
            )
            self._order_chime_volume_val = normalize_order_sound_volume(
                getattr(st, "order_complete_sound_volume", DEFAULT_ORDER_SOUND_VOLUME)
            )
            goals = normalize_farm_goals(st.farm_goals)
            for cat in FARM_GOAL_CATEGORIES:
                self._farm_goal_enabled_vars[cat].set(bool(goals[cat]["enabled"]))
                self._farm_goal_target_vars[cat].set(str(normalize_session_goal_target(goals[cat]["target"])))
            self._close_behavior_var.set("tray" if self.close_to_tray else "exit")
            self._auto_start_game_var.set(bool(ov.auto_start_overlay_with_game))
            self._auto_check_updates_var.set(bool(ov.auto_check_updates))
            self._auto_install_updates_var.set(bool(ov.auto_install_updates))
            self._hotkeys_enabled_var.set(bool(getattr(ov, "hotkeys_enabled", DEFAULT_HOTKEYS_ENABLED)))
            self._hotkey_bindings = normalize_hotkey_bindings(getattr(ov, "hotkey_bindings", None))
        finally:
            self._suppress_settings_events = False

        if self._hotkey_manager is not None:
            self._hotkey_report = self._hotkey_manager.update(
                enabled=bool(self._hotkeys_enabled_var.get()),
                bindings=self._hotkey_bindings,
            )
        self._apply_manager_display_affinity()
        self._record_settings_file_stamps()
        self._rebuild_preserving_state()
        self.select_settings_section(self._active_settings_section)
        self._refresh_status_indicators()

    def _refresh_data_backup_summary(self) -> None:
        """Refresh the Auto-Backup count & latest timestamp badge in Settings -> Data & System."""
        entries = list_auto_backups(self.data_dir)
        if not entries:
            self._data_backup_summary_var.set(self._t("backup.auto_status_empty"))
            return
        latest = entries[0]
        ts = latest.created_at_utc.replace("T", " ").rstrip("Z")
        self._data_backup_summary_var.set(
            self._t("backup.auto_status_label", count=len(entries), latest=ts)
        )

    def export_full_data_backup_to(self, target_path: str | Path) -> BackupResult:
        """Export an atomic full data backup ZIP directly to ``target_path``."""
        res = export_full_backup(self.data_dir, Path(target_path))
        self._refresh_data_backup_summary()
        msg = self._t("backup.export_success", filename=res.zip_path.name)
        self._data_backup_status_var.set(msg)
        self._status_bar_var.set(msg)
        return res

    def export_full_data_backup_dialog(self) -> BackupResult | None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        chosen = self._filedialog.asksaveasfilename(
            parent=self.window,
            initialdir=str(self.data_dir),
            initialfile=f"pep-hud-backup-{stamp}.zip",
            defaultextension=".zip",
            filetypes=[("ZIP archives", "*.zip")],
            title=self._t("backup.export_btn"),
        )
        if not chosen:
            return None
        try:
            return self.export_full_data_backup_to(chosen)
        except (OSError, BackupError, ValueError) as exc:
            err = self._t("backup.error", error=redact_log_text(str(exc)))
            self._data_backup_status_var.set(err)
            self._status_bar_var.set(err)
            return None

    def restore_full_data_backup_from(self, source_path: str | Path) -> RestoreResult:
        """Validate, safely backup live data, restore ZIP into ``data_dir``, and reload all UI state."""
        res = restore_full_backup(self.data_dir, Path(source_path), create_safety_backup=True)
        self._bind_stores(self.data_dir)
        ov = self._overlay_store.load()
        st = self._status_store.load()
        self._apply_loaded_settings_to_ui(ov, st)
        self.refresh_profiles()
        self.refresh_history()
        self.refresh_orders()
        self._refresh_data_backup_summary()
        msg = self._t("backup.restore_success", filename=Path(source_path).name)
        self._data_backup_status_var.set(msg)
        self._status_bar_var.set(msg)
        return res

    def restore_full_data_backup_dialog(self) -> RestoreResult | None:
        chosen = self._filedialog.askopenfilename(
            parent=self.window,
            initialdir=str(self.data_dir),
            filetypes=[("ZIP archives", "*.zip")],
            title=self._t("backup.restore_btn"),
        )
        if not chosen:
            return None
        ok = bool(self._show_cozy_confirm(
            self._t("backup.restore_confirm_title"),
            self._t("backup.restore_confirm_body", filename=Path(chosen).name),
            confirm_text=self._t("backup.restore_btn"),
            danger=False,
        ))
        if not ok:
            return None
        try:
            return self.restore_full_data_backup_from(chosen)
        except (OSError, BackupError, ValueError) as exc:
            err = self._t("backup.error", error=redact_log_text(str(exc)))
            self._data_backup_status_var.set(err)
            self._status_bar_var.set(err)
            return None

    def export_settings_backup_to(self, target_path: str | Path) -> SettingsBackupResult:
        """Export privacy-safe settings JSON backup directly to ``target_path``."""
        res = export_settings_backup(self.data_dir, Path(target_path), app_version=APP_VERSION)
        msg = self._t("settings.backup_exported")
        self._settings_backup_status_var.set(msg)
        self._status_bar_var.set(msg)
        return res

    def export_settings_backup_dialog(self) -> SettingsBackupResult | None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        chosen = self._filedialog.asksaveasfilename(
            parent=self.window,
            initialdir=str(self.data_dir),
            initialfile=f"pep-hud-settings-backup-{stamp}.json",
            defaultextension=".json",
            filetypes=[("JSON files", "*.json")],
            title=self._t("settings.backup_export_btn"),
        )
        if not chosen:
            return None
        try:
            return self.export_settings_backup_to(chosen)
        except (OSError, ValueError) as exc:
            err = self._t("settings.backup_error", error=str(exc))
            self._settings_backup_status_var.set(err)
            self._status_bar_var.set(err)
            return None

    def restore_settings_backup_from(self, source_path: str | Path) -> SettingsRestoreResult:
        """Validate and restore settings from ``source_path`` and refresh UI cleanly."""
        res = restore_settings_backup(self.data_dir, Path(source_path), preserve_tracking_uid=True)
        self._apply_loaded_settings_to_ui(res.overlay_settings, res.status_settings)
        msg = self._t("settings.backup_restored")
        self._settings_backup_status_var.set(msg)
        self._status_bar_var.set(msg)
        return res

    def restore_settings_backup_dialog(self) -> SettingsRestoreResult | None:
        chosen = self._filedialog.askopenfilename(
            parent=self.window,
            initialdir=str(self.data_dir),
            filetypes=[("JSON files", "*.json")],
            title=self._t("settings.backup_restore_btn"),
        )
        if not chosen:
            return None
        try:
            return self.restore_settings_backup_from(chosen)
        except (OSError, ValueError) as exc:
            err = self._t("settings.backup_error", error=str(exc))
            self._settings_backup_status_var.set(err)
            self._status_bar_var.set(err)
            return None

    def reset_settings_to_defaults(self, *, preserve_tracking_uid: bool = True) -> SettingsResetResult:
        """Reset overlay & status-bar settings to defaults (creating ``.bak`` snapshots)."""
        res = reset_settings_to_defaults(self.data_dir, preserve_tracking_uid=preserve_tracking_uid)
        self._apply_loaded_settings_to_ui(res.overlay_settings, res.status_settings)
        msg = self._t("settings.reset_done")
        self._settings_backup_status_var.set(msg)
        self._status_bar_var.set(msg)
        return res

    def reset_settings_confirm_dialog(self) -> SettingsResetResult | None:
        ok = bool(self._show_cozy_confirm(
            self._t("settings.reset_confirm_title"),
            self._t("settings.reset_confirm_body"),
            danger=True,
        ))
        if not ok:
            return None
        return self.reset_settings_to_defaults(preserve_tracking_uid=True)

    def refresh_diagnostics(self, *, announce: bool = False) -> SettingsDiagnosticsSnapshot:
        """Refresh the strictly read-only, zero-PII Diagnostics card inside Settings."""
        snap = collect_settings_diagnostics(
            data_dir=self.data_dir,
            app_version=APP_VERSION,
            edition=self.edition,
            app_language=self.language,
            game_language=self.game_language,
            detected_game_language=getattr(self, "_detected_game_language", None),
            detected_game_language_source=getattr(self, "_detected_game_language_source", None),
            theme=self.theme,
            game_running=bool(self._game_running_fn()),
            overlay_running=bool(self._overlay_running_fn()),
        )
        self._last_diagnostics_snapshot = snap
        det_txt = snap.detected_game_language or "—"
        if snap.detected_game_language and snap.detected_game_language_source:
            det_txt = f"{snap.detected_game_language} ({snap.detected_game_language_source})"
        self._diag_app_var.set(f"v{snap.app_version} ({snap.edition}) · {snap.os_label} · Python {snap.python_version}")
        self._diag_lang_var.set(f"app={snap.app_language} · game={snap.game_language} · detected={det_txt} · theme={snap.theme}")
        self._diag_db_var.set(
            f"catalog={snap.catalog_db_status} · profiles={snap.profiles_db_status} ({snap.profiles_count}) · "
            f"history={snap.history_db_status} ({snap.history_sessions_count}s / {snap.history_events_count}ev)"
        )
        self._diag_runtime_var.set(
            f"game={'ON' if snap.game_running else 'OFF'} · overlay={'ON' if snap.overlay_running else 'OFF'} · "
            f"outbox={snap.pending_render_outbox_count} · uncertain={snap.pending_uncertain_count} · "
            f"oauth={'OK' if snap.oauth_client_configured else 'fallback-only'} · errors={snap.error_log_lines}"
        )
        if announce:
            msg = self._t("settings.refreshed_toast")
            self._diagnostics_status_var.set(msg)
            self._status_bar_var.set(msg)
        return snap

    def copy_diagnostics(self) -> str:
        """Copy the strictly redacted plain-text diagnostic summary to clipboard."""
        snap = self.refresh_diagnostics()
        payload = format_diagnostics_text(snap)
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(payload)
            self.window.update_idletasks()
        except Exception:
            pass
        msg = self._t("settings.diagnostics_copied")
        self._diagnostics_status_var.set(msg)
        self._status_bar_var.set(msg)
        return payload

    def export_local_diagnostics_to(
        self,
        target_path: str | Path,
        *,
        opt_in: bool = False,
    ) -> LocalDiagnosticExportResult:
        """Export a local-first, opt-in, redacted diagnostic ZIP (never sends over network)."""
        res = export_local_diagnostic_bundle(
            data_dir=self.data_dir,
            target_path=Path(target_path),
            opt_in=opt_in,
            app_root=self.app_root,
            app_version=APP_VERSION,
            edition=self.edition,
            app_language=self.language,
            game_language=self.game_language,
            detected_game_language=getattr(self, "_detected_game_language", None),
            detected_game_language_source=getattr(self, "_detected_game_language_source", None),
            theme=self.theme,
            game_running=bool(self._game_running_fn()),
            overlay_running=bool(self._overlay_running_fn()),
        )
        msg = self._t("settings.diagnostics_exported").format(name=res.zip_path.name)
        self._diagnostics_status_var.set(msg)
        self._status_bar_var.set(msg)
        return res

    def export_local_diagnostics_dialog(self) -> LocalDiagnosticExportResult | None:
        """Prompt for explicit opt-in consent and save a local redacted diagnostic ZIP."""
        ok = bool(self._show_cozy_confirm(
            self._t("settings.diagnostics_export_confirm_title"),
            self._t("settings.diagnostics_export_confirm_body"),
        ))
        if not ok:
            return None
        from tkinter import filedialog
        default_dir = self.data_dir / "reports"
        default_dir.mkdir(parents=True, exist_ok=True)
        chosen = filedialog.asksaveasfilename(
            parent=self.window,
            title=self._t("settings.diagnostics_export"),
            initialdir=str(default_dir),
            initialfile=f"pep-hud-diagnostics-v{APP_VERSION}.zip",
            defaultextension=".zip",
            filetypes=[("ZIP Archive", "*.zip"), ("All files", "*.*")],
        )
        if not chosen:
            return None
        return self.export_local_diagnostics_to(chosen, opt_in=True)

    # -----------------------------------------------------------------------
    # First-Run Onboarding & Local Cleanup Controls
    # -----------------------------------------------------------------------

    def _run_first_run_onboarding(self, *, start_minimized: bool = False) -> OnboardingState:
        """Show the native first-run setup screen once per portable data directory."""
        try:
            self.window.withdraw()
        except Exception:
            pass
        try:
            if callable(self._show_onboarding_fn):
                state = self._show_onboarding_fn(
                    data_dir=self.data_dir,
                    app_root=self.app_root,
                    initial_language=self.language,
                    edition_filter=self._language_filter_edition,
                )
            else:
                logo_photo = None
                if self._branding_logo is not None:
                    try:
                        from PIL import Image, ImageTk

                        with Image.open(self._branding_logo) as raw_logo:
                            resized_logo = raw_logo.convert("RGBA").resize((48, 48), Image.Resampling.LANCZOS)
                            logo_photo = ImageTk.PhotoImage(resized_logo, master=self.window)
                    except Exception:
                        logo_photo = None
                first_run_auto_start = (
                    True
                    if not self.overlay_settings_path.is_file()
                    else bool(getattr(self.overlay_settings, "auto_start_overlay_with_game", False))
                )
                wizard = OnboardingWizardDialog(
                    self.window,
                    data_dir=self.data_dir,
                    app_root=self.app_root,
                    initial_language=self.language,
                    edition_filter=self._language_filter_edition,
                    palette=self._palette,
                    ui_primitives=self._ui,
                    shortcut_creator=self._shortcut_creator,
                    logo_photo=logo_photo,
                    ico_path=self._branding_ico,
                    logo_path=self._branding_logo,
                    initial_auto_start_with_game=first_run_auto_start,
                    lang_pack_manifest=self._lang_pack_manifest,
                    lang_pack_installer=self._lang_pack_installer,
                )
                state = wizard.wait()
            self._onboarding_state = state
            chosen_lang = self._coerce_language_for_build(state.language or self.language)
            chosen_auto_game = bool(getattr(state, "auto_start_overlay_with_game", False))
            lang_changed = chosen_lang != self.language
            auto_changed = chosen_auto_game != bool(
                getattr(self.overlay_settings, "auto_start_overlay_with_game", False)
            )
            if lang_changed or auto_changed:
                self.language = chosen_lang
                self.overlay_settings = self._overlay_store.save(
                    replace(
                        self.overlay_settings,
                        locale=self.language,
                        language=self.language,
                        edition=self.edition,
                        auto_start_overlay_with_game=chosen_auto_game,
                    )
                )
                self.status_settings = self._status_store.save(
                    replace(
                        self.status_settings,
                        locale=self.language,
                        language=self.language,
                        edition=self.edition,
                        auto_start_overlay_with_game=chosen_auto_game,
                    )
                )
                if hasattr(self, "_auto_start_game_var"):
                    self._suppress_settings_events = True
                    try:
                        self._auto_start_game_var.set(chosen_auto_game)
                    finally:
                        self._suppress_settings_events = False
            self.window.title(t("app.name", self.language))
            return state
        finally:
            if not (start_minimized and self.close_to_tray):
                try:
                    self.window.deiconify()
                    self.window.update_idletasks()
                    self.window.lift()
                except Exception:
                    pass

    def _maybe_run_deferred_onboarding(self) -> OnboardingState | None:
        """Run deferred first-run onboarding once when a minimized window is first shown."""
        if (
            self._closed
            or self._onboarding_in_progress
            or not self._onboarding_deferred
            or not self._run_onboarding
        ):
            return None
        self._onboarding_deferred = False
        if not should_show_onboarding(self.data_dir):
            return None
        prev_lang = self.language
        self._onboarding_in_progress = True
        try:
            state = self._run_first_run_onboarding(start_minimized=False)
        finally:
            self._onboarding_in_progress = False
        if self._closed:
            return state
        if state is not None and self.language != prev_lang and hasattr(self, "notebook"):
            self._hist_group_var.set("")
            self._hist_tier_var.set("")
            self._rebuild_preserving_state()
            if self.tray is not None:
                self.tray.update_status(locale=self.language)
        return state

    def reset_onboarding_marker(self) -> bool:
        """Explicit diagnostic/reset path clearing the first-run completion marker."""
        removed = reset_onboarding_state(self.data_dir)
        self._onboarding_state = load_onboarding_state(self.data_dir)
        msg = self._t("settings.diagnostics_reset_onboarding_done")
        self._diagnostics_status_var.set(msg)
        self._status_bar_var.set(msg)
        return removed

    def reset_onboarding_confirm_dialog(self) -> bool:
        """Prompt for confirmation before resetting the first-run onboarding marker."""
        ok = self._confirm_cleanup_action(
            self._t("settings.diagnostics_reset_onboarding_confirm_title"),
            self._t("settings.diagnostics_reset_onboarding_confirm_body"),
        )
        if not ok:
            return False
        return self.reset_onboarding_marker()

    def _cleanup_retention_label(self, days: int) -> str:
        norm = normalize_retention_days(days)
        if norm == 7:
            return self._t("cleanup.retention_7")
        if norm == 15:
            return self._t("cleanup.retention_15")
        if norm == 30:
            return self._t("cleanup.retention_30")
        return self._t("cleanup.retention_never")

    def _confirm_cleanup_action(self, title: str, body: str) -> bool:
        if callable(self._cleanup_confirm_fn):
            return bool(self._cleanup_confirm_fn(title, body))
        return bool(self._show_cozy_confirm(title, body, danger=True))

    def refresh_cleanup_preview(self) -> CleanupPreview:
        """Refresh read-only counts for allowlisted cleanup targets."""
        preview = preview_cleanup_targets(
            self.data_dir,
            retention_days=self._cleanup_settings.retention_days,
        )
        self._cleanup_cache_summary_var.set(
            self._t(
                "cleanup.summary_files",
                count=preview.cache_files,
                size=format_bytes_compact(preview.cache_bytes),
            )
        )
        self._cleanup_temp_summary_var.set(
            self._t(
                "cleanup.summary_files",
                count=preview.temp_files,
                size=format_bytes_compact(preview.temp_bytes),
            )
        )
        if preview.retention_days == 0:
            self._cleanup_retention_summary_var.set(self._t("cleanup.retention_disabled_summary"))
        else:
            self._cleanup_retention_summary_var.set(
                self._t(
                    "cleanup.retention_summary",
                    days=preview.retention_days,
                    logs=preview.expired_log_files,
                    sessions=preview.expired_history_sessions,
                )
            )
        return preview

    def _on_cleanup_retention_changed(self) -> None:
        if self._suppress_settings_events:
            return
        days = self._cleanup_retention_display_to_days.get(self._cleanup_retention_var.get())
        if days is None:
            return
        self._cleanup_settings = save_cleanup_settings(
            self.data_dir,
            CleanupSettings(retention_days=days),
        )
        self.refresh_cleanup_preview()
        msg = self._t("cleanup.retention_saved", choice=self._cleanup_retention_label(days))
        self._cleanup_status_var.set(msg)
        self._status_bar_var.set(msg)

    def clean_cache_dialog(self) -> CleanupResult:
        """Confirm explicitly and delete allowlisted cache directories inside data_dir."""
        preview = self.refresh_cleanup_preview()
        ok = self._confirm_cleanup_action(
            self._t("cleanup.confirm_cache_title"),
            self._t(
                "cleanup.confirm_cache_body",
                count=preview.cache_files,
                size=format_bytes_compact(preview.cache_bytes),
            ),
        )
        res = clean_cache(self.data_dir, confirmed=ok)
        if ok:
            self.refresh_cleanup_preview()
            msg = self._t(
                "cleanup.done_files",
                count=res.files_deleted,
                size=format_bytes_compact(res.bytes_freed),
            )
            self._cleanup_status_var.set(msg)
            self._status_bar_var.set(msg)
        else:
            msg = self._t("cleanup.cancelled")
            self._cleanup_status_var.set(msg)
        return res

    def clean_temp_files_dialog(self) -> CleanupResult:
        """Confirm explicitly and delete allowlisted temp files inside data_dir."""
        preview = self.refresh_cleanup_preview()
        ok = self._confirm_cleanup_action(
            self._t("cleanup.confirm_temp_title"),
            self._t(
                "cleanup.confirm_temp_body",
                count=preview.temp_files,
                size=format_bytes_compact(preview.temp_bytes),
            ),
        )
        res = clean_temp_files(self.data_dir, confirmed=ok)
        if ok:
            self.refresh_cleanup_preview()
            msg = self._t(
                "cleanup.done_files",
                count=res.files_deleted,
                size=format_bytes_compact(res.bytes_freed),
            )
            self._cleanup_status_var.set(msg)
            self._status_bar_var.set(msg)
        else:
            msg = self._t("cleanup.cancelled")
            self._cleanup_status_var.set(msg)
        return res

    def apply_retention_cleanup_dialog(self) -> CleanupResult:
        """Confirm explicitly and prune expired logs/ended history sessions if enabled."""
        days = normalize_retention_days(self._cleanup_settings.retention_days)
        if days == 0:
            msg = self._t("cleanup.retention_disabled_summary")
            self._cleanup_status_var.set(msg)
            self._status_bar_var.set(msg)
            return apply_retention_cleanup(self.data_dir, retention_days=0, confirmed=False)
        preview = self.refresh_cleanup_preview()
        ok = self._confirm_cleanup_action(
            self._t("cleanup.confirm_retention_title"),
            self._t(
                "cleanup.confirm_retention_body",
                days=days,
                logs=preview.expired_log_files,
                sessions=preview.expired_history_sessions,
            ),
        )
        res = apply_retention_cleanup(self.data_dir, retention_days=days, confirmed=ok)
        if ok:
            self.refresh_cleanup_preview()
            self.refresh_history()
            if hasattr(self, "_error_log_text"):
                self.refresh_error_log()
            msg = self._t(
                "cleanup.done_retention",
                logs=res.files_deleted,
                sessions=res.history_sessions_deleted,
            )
            self._cleanup_status_var.set(msg)
            self._status_bar_var.set(msg)
        else:
            msg = self._t("cleanup.cancelled")
            self._cleanup_status_var.set(msg)
        return res

    @staticmethod
    def _has_newer_version(result: UpdateCheckResult | None) -> bool:
        return bool(
            result is not None
            and result.update_available
            and str(result.latest_version or "").strip()
        )

    @staticmethod
    def _can_apply_update(result: UpdateCheckResult | None) -> bool:
        return bool(
            result is not None
            and result.status == "update_available"
            and result.update_available
            and result.asset is not None
            and result.checksum_asset is not None
        )

    @staticmethod
    def _format_update_notes_preview(notes: str | None, *, fallback: str, max_lines: int = 4) -> str:
        raw = str(notes or "").replace("\r\n", "\n").strip()
        if not raw:
            return fallback
        import re as _re

        lines: list[str] = []
        for line in raw.splitlines():
            clean = line.strip()
            if not clean:
                continue
            if clean in ("---", "***", "___") or clean.startswith("<!--"):
                continue
            if clean.startswith("#"):
                clean = clean.lstrip("#").strip()
                if not clean:
                    continue
            elif clean.startswith(("- ", "* ")):
                clean = f"• {clean[2:].strip()}"
            clean = _re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", clean)
            clean = _re.sub(r"<[^>]+>", "", clean)
            clean = clean.replace("**", "").replace("`", "").strip()
            if not clean:
                continue
            lines.append(clean)
            if len(lines) >= max(2, int(max_lines)):
                break
        if not lines:
            return fallback
        preview = "\n".join(lines)
        if len(preview) > 300:
            preview = preview[:297].rstrip() + "…"
        return preview

    @staticmethod
    def _is_auto_update_popup_suppressed() -> bool:
        """Suppress automatic startup popups in headless/CI test mode unless explicitly opened."""
        raw = str(os.environ.get("PEP_HUD_TEST_MODE", "") or "").strip().lower()
        return raw in ("1", "true", "yes", "on")

    def _staged_update_version(self) -> str:
        staged = getattr(self, "_staged_update", None)
        if staged is not None and staged.version:
            return str(staged.version).strip().lstrip("vV")
        pending = getattr(self, "_pending_apply_payload", None)
        if pending is not None and pending[0].latest_version:
            return str(pending[0].latest_version).strip().lstrip("vV")
        return ""

    def _footer_update_version_label(self) -> str:
        staged_ver = self._staged_update_version()
        if self._has_ready_staged_update() and staged_ver:
            return f"v{staged_ver}"
        res = getattr(self, "_last_update_result", None)
        if self._has_newer_version(res) and res is not None:
            ver = str(res.latest_version or "").strip().lstrip("vV")
            if ver:
                return f"v{ver}"
        return ""

    def _footer_update_tooltip_text(self) -> str:
        staged_ver = self._staged_update_version()
        if self._has_ready_staged_update() and staged_ver:
            return self._t("update_popup.footer_btn_tooltip_staged", latest=staged_ver)
        res = getattr(self, "_last_update_result", None)
        if self._has_newer_version(res) and res is not None:
            ver = str(res.latest_version or "").strip().lstrip("vV")
            if ver:
                return self._t("update_popup.footer_btn_tooltip", latest=ver)
        return self._t("settings.check_updates")

    def on_footer_update_click(self) -> bool:
        """Direct 1-click update from the footer [↓ vX.Y.Z ●] notification pill."""
        res = getattr(self, "_last_update_result", None)
        if not self._has_newer_version(res) and not self._has_ready_staged_update():
            return False
        self._close_update_available_dialog()
        try:
            self.notebook.select(self.tab_settings)
        except Exception:
            pass
        self.select_settings_section("updates")
        try:
            self._refresh_settings_scrollregion(reset_top=True)
        except Exception:
            pass
        if self._has_ready_staged_update() and res is not None:
            self._prompt_install_staged_update(res)
            return True
        if self._update_in_progress:
            return True
        if self._can_apply_update(res):
            started = self.apply_update_async()
            if started:
                return True
            if res is not None:
                self.open_update_available_dialog(res, show=True)
            return False
        if res is not None:
            self.open_update_available_dialog(res, show=True)
            return True
        return False

    def _close_update_available_dialog(self) -> None:
        dlg = getattr(self, "_update_available_dialog", None)
        self._update_available_dialog = None
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    try:
                        dlg.grab_release()
                    except Exception:
                        pass
                    dlg.destroy()
            except Exception:
                pass

    def _is_manager_visible_for_popup(self) -> bool:
        if self._closed or self._hidden_to_tray:
            return False
        try:
            if not self.window.winfo_exists():
                return False
            if str(self.window.state()) != "normal":
                return False
            return bool(self.window.winfo_viewable())
        except Exception:
            return False

    def open_update_available_dialog(
        self,
        result: UpdateCheckResult,
        *,
        show: bool = True,
    ):
        """Show a compact cozy Dark/Light notification popup announcing a newer PEP HUD version."""
        if self._closed or not self._has_newer_version(result):
            return None
        self._close_update_available_dialog()
        tk = self._tk
        p = self._palette
        clean_latest = str(result.latest_version or "").strip().lstrip("vV")
        clean_current = str(result.current_version or APP_VERSION).strip().lstrip("vV")
        if clean_latest:
            self._shown_update_popup_versions.add(clean_latest)
        notes_preview = self._format_update_notes_preview(
            result.release_notes,
            fallback=self._t("update_popup.notes_fallback"),
            max_lines=4,
        )
        size_bytes = int(result.asset.size or 0) if result.asset is not None else 0
        size_badge_txt = self._format_transfer_mb(size_bytes) if size_bytes > 0 else ""

        dlg = tk.Toplevel(self.window)
        self._update_available_dialog = dlg
        dlg.withdraw()
        dlg.title(self._t("update_popup.title", latest=clean_latest))
        dlg.configure(bg=p.window_bg)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        try:
            ico = self._branding_ico or resolve_branding_icon(self._asset_root)
            if ico is not None and ico.is_file():
                dlg.iconbitmap(default=str(ico))
        except Exception:
            pass

        def _dismiss_later() -> None:
            if clean_latest:
                self._dismissed_update_popup_versions.add(clean_latest)
            self._close_update_available_dialog()

        def _view_details() -> None:
            if clean_latest:
                self._dismissed_update_popup_versions.add(clean_latest)
            self._close_update_available_dialog()
            try:
                self.notebook.select(self.tab_settings)
            except Exception:
                pass
            self.select_settings_section("updates")
            try:
                self._refresh_settings_scrollregion(reset_top=True)
            except Exception:
                pass

        def _update_now() -> None:
            if clean_latest:
                self._dismissed_update_popup_versions.add(clean_latest)
            self._last_update_result = result
            self._close_update_available_dialog()
            try:
                self.notebook.select(self.tab_settings)
            except Exception:
                pass
            self.select_settings_section("updates")
            try:
                self._refresh_settings_scrollregion(reset_top=True)
            except Exception:
                pass
            if self._can_apply_update(result):
                self.apply_update_async()
            elif result.release_url:
                self.open_external_url(result.release_url)

        dlg.protocol("WM_DELETE_WINDOW", _dismiss_later)

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True, padx=16, pady=14)

        header = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        header.pack(fill="x", pady=(0, 10))

        logo_photo = None
        if self._branding_logo is not None and pil_available():
            try:
                from PIL import Image, ImageTk

                with Image.open(self._branding_logo) as raw_img:
                    im = raw_img.convert("RGBA").resize((36, 36), Image.Resampling.LANCZOS)
                    logo_photo = ImageTk.PhotoImage(im, master=dlg)
            except Exception:
                logo_photo = None
        if logo_photo is not None:
            ico_lbl = tk.Label(header, image=logo_photo, bg=p.window_bg, bd=0, highlightthickness=0)
            ico_lbl._photo = logo_photo
            ico_lbl.pack(side="left", padx=(0, 10), anchor="center")

        title_col = tk.Frame(header, bg=p.window_bg, bd=0, highlightthickness=0)
        title_col.pack(side="left", fill="x", expand=True)
        tk.Label(
            title_col,
            text=self._t("update_popup.title", latest=clean_latest),
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
            anchor="w",
            justify="left",
        ).pack(anchor="w")
        badge_wrap = tk.Frame(title_col, bg=p.window_bg, bd=0, highlightthickness=0)
        badge_wrap.pack(anchor="w", pady=(3, 0))
        tk.Label(
            badge_wrap,
            text=self._t("update_popup.subtitle", current=clean_current, latest=clean_latest),
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side="left")
        if size_badge_txt:
            tk.Label(
                badge_wrap,
                text=size_badge_txt,
                bg=p.card_alt,
                fg=p.fg_secondary,
                font=(p.font_family, 8),
                padx=7,
                pady=2,
            ).pack(side="left", padx=(6, 0))

        card = self._ui["RoundedCard"](outer, palette=p, parent_bg=p.window_bg, padx=14, pady=10)
        card.pack(fill="both", expand=True, pady=(0, 8))
        tk.Label(
            card.body,
            text=self._t("update_popup.notes_label"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 4))
        tk.Label(
            card.body,
            text=notes_preview,
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
            wraplength=390,
            justify="left",
            anchor="w",
        ).pack(anchor="w", fill="x")

        # Concise safety reassurance line
        tk.Label(
            outer,
            text=self._t("update_popup.safety_note"),
            bg=p.window_bg,
            fg=p.status_green_fg,
            font=(p.font_family, 8),
            wraplength=410,
            justify="left",
            anchor="w",
        ).pack(anchor="w", fill="x", pady=(0, 10))

        footer = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x")

        later_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("update_popup.btn_later"),
            command=_dismiss_later,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=32,
            min_width=84,
            padx=12,
            font_size=9,
        )
        later_btn.pack(side="left")

        update_now_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("update_popup.btn_update_now"),
            command=_update_now,
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=32,
            min_width=126,
            padx=14,
            font_size=9,
            bold=True,
        )
        update_now_btn.pack(side="right")

        details_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("update_popup.btn_view_details"),
            command=_view_details,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=32,
            min_width=96,
            padx=11,
            font_size=8,
        )
        details_btn.pack(side="right", padx=(0, 6))

        dlg._btn_later = later_btn
        dlg._btn_view_details = details_btn
        dlg._btn_update_now = update_now_btn
        dlg._latest_version = clean_latest
        dlg.bind("<Escape>", lambda _e: _dismiss_later())

        if show:
            self._present_modal_dialog(
                dlg,
                min_width=430,
                min_height=230,
                pad_w=10,
                pad_h=8,
                hide_minmax=True,
                modal=False,
            )
        else:
            dlg.update_idletasks()
            _lift_all_rounded_cards(dlg, redraw_cards=True)
        return dlg

    @staticmethod
    def _format_transfer_mb(num_bytes: int) -> str:
        return f"{max(0, int(num_bytes)) / (1024.0 * 1024.0):.1f} MB"

    @staticmethod
    def _format_eta(seconds: float | None) -> str:
        if seconds is None or seconds < 0:
            return ""
        secs = int(round(seconds))
        if secs < 60:
            return f"{secs}s"
        mins, rem = divmod(secs, 60)
        return f"{mins}m {rem:02d}s"

    def _has_ready_staged_update(self) -> bool:
        staged = getattr(self, "_staged_update", None)
        if staged is not None:
            return staged.helper_script.is_file() and staged.content_root.is_dir()
        pending = getattr(self, "_pending_apply_payload", None)
        return pending is not None and pending[1].is_file()

    def _cleanup_staged_update(self) -> None:
        staged = getattr(self, "_staged_update", None)
        self._staged_update = None
        if staged is not None:
            shutil.rmtree(staged.work_dir, ignore_errors=True)
        pending = getattr(self, "_pending_apply_payload", None)
        self._pending_apply_payload = None
        if pending is not None:
            shutil.rmtree(pending[2], ignore_errors=True)

    def _close_update_confirm_dialog(self) -> None:
        dlg = getattr(self, "_update_confirm_dialog", None)
        self._update_confirm_dialog = None
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    dlg.grab_release()
                    dlg.destroy()
            except Exception:
                pass

    def _set_update_progress(
        self,
        *,
        visible: bool,
        fraction: float = 0.0,
        indeterminate: bool = False,
        meta_text: str = "",
        stage_text: str | None = None,
        pct_text: str | None = None,
    ) -> None:
        self._update_progress_visible = bool(visible)
        self._update_progress_meta_var.set(meta_text)
        if stage_text is not None:
            self._update_stage_var.set(stage_text)
        elif not visible:
            self._update_stage_var.set("")
        if pct_text is not None:
            self._update_pct_var.set(pct_text)
        elif not visible:
            self._update_pct_var.set("")
        elif not indeterminate:
            self._update_pct_var.set(f"{int(round(max(0.0, min(1.0, float(fraction))) * 100))}%")
        if hasattr(self, "_update_progress_bar"):
            try:
                self._update_progress_bar.set_progress(fraction, indeterminate=indeterminate)
            except Exception:
                pass
        self._sync_update_status_visibility()

    def _set_update_buttons_state(self, *, busy: bool) -> None:
        has_upd = self._has_newer_version(self._last_update_result)
        can_apply = self._can_apply_update(self._last_update_result)
        has_staged = self._has_ready_staged_update()
        staged_ver = self._staged_update_version()
        latest_ver = (
            self._last_update_result.latest_version
            if (has_upd and self._last_update_result is not None)
            else None
        )
        if hasattr(self, "check_updates_btn"):
            try:
                self.check_updates_btn.configure(
                    state="disabled" if busy else "normal",
                    variant="secondary" if can_apply else "primary",
                )
            except Exception:
                pass
        if hasattr(self, "apply_update_btn"):
            try:
                apply_txt = (
                    self._t("settings.install_staged_ready_btn", latest=staged_ver)
                    if (has_staged and staged_ver)
                    else (
                        self._t("settings.install_restart_now")
                        if has_staged
                        else self._t("settings.apply_update")
                    )
                )
                self.apply_update_btn.configure(
                    text=apply_txt,
                    state="normal" if ((can_apply or has_staged) and not busy) else "disabled",
                    badge_dot=(can_apply or has_staged),
                )
                if can_apply or has_staged:
                    if not self.apply_update_btn.winfo_manager():
                        if hasattr(self, "check_updates_btn") and self.check_updates_btn.winfo_manager():
                            self.apply_update_btn.pack(side="left", padx=(0, 8), after=self.check_updates_btn)
                        else:
                            self.apply_update_btn.pack(side="left", padx=(0, 8))
                else:
                    self.apply_update_btn.pack_forget()
            except Exception:
                pass
        if hasattr(self, "cancel_update_btn"):
            try:
                show_cancel = bool(busy and self._update_cancel_event is not None)
                self.cancel_update_btn.configure(state="normal" if show_cancel else "disabled")
                if show_cancel:
                    if not self.cancel_update_btn.winfo_manager():
                        anchor_w = (
                            self.apply_update_btn
                            if (hasattr(self, "apply_update_btn") and self.apply_update_btn.winfo_manager())
                            else getattr(self, "check_updates_btn", None)
                        )
                        if anchor_w is not None and anchor_w.winfo_manager():
                            self.cancel_update_btn.pack(side="left", padx=(0, 8), after=anchor_w)
                        else:
                            self.cancel_update_btn.pack(side="left", padx=(0, 8))
                else:
                    self.cancel_update_btn.pack_forget()
            except Exception:
                pass
        if hasattr(self, "retry_update_btn"):
            try:
                show_retry = bool(self._update_error_visible and can_apply and not busy)
                self.retry_update_btn.configure(state="normal" if show_retry else "disabled")
                if show_retry:
                    if not self.retry_update_btn.winfo_manager():
                        anchor_w = (
                            self.apply_update_btn
                            if (hasattr(self, "apply_update_btn") and self.apply_update_btn.winfo_manager())
                            else getattr(self, "check_updates_btn", None)
                        )
                        if anchor_w is not None and anchor_w.winfo_manager():
                            self.retry_update_btn.pack(side="left", padx=(0, 8), after=anchor_w)
                        else:
                            self.retry_update_btn.pack(side="left", padx=(0, 8))
                else:
                    self.retry_update_btn.pack_forget()
            except Exception:
                pass
        if hasattr(self, "footer_update_btn"):
            try:
                show_footer_btn = bool(has_upd or has_staged)
                if show_footer_btn:
                    ver_lbl = self._footer_update_version_label()
                    self.footer_update_btn.configure(
                        text=ver_lbl,
                        state="normal",
                        badge_dot=True,
                    )
                    if not self.footer_update_btn.winfo_manager():
                        if hasattr(self, "footer_feedback_btn") and self.footer_feedback_btn.winfo_manager():
                            self.footer_update_btn.pack(side="right", padx=(6, 0), after=self.footer_feedback_btn)
                        elif hasattr(self, "_footer_watermark_lbl") and self._footer_watermark_lbl.winfo_manager():
                            self.footer_update_btn.pack(side="right", padx=(6, 0), after=self._footer_watermark_lbl)
                        else:
                            self.footer_update_btn.pack(side="right", padx=(6, 0))
                else:
                    self.footer_update_btn.pack_forget()
            except Exception:
                pass
        if hasattr(self, "_updates_hero_canvas"):
            try:
                self._render_updates_hero_banner()
            except Exception:
                pass
        self._refresh_settings_nav_styles()
        if hasattr(self, "notebook") and hasattr(self.notebook, "set_tab_badge"):
            try:
                self.notebook.set_tab_badge(2, has_upd)
            except Exception:
                pass
        self._set_main_nav_badge(2, has_upd)
        self._sync_update_status_visibility()
        if self.tray is not None:
            self.tray.update_status(update_available=has_upd, latest_version=latest_ver)

    def check_updates_async(
        self,
        *,
        silent_on_error: bool = False,
        auto_apply_if_enabled: bool = False,
    ) -> None:
        if self._update_in_progress:
            return
        self._update_in_progress = True
        self._update_error_visible = False
        self._update_last_error = ""
        if not silent_on_error:
            msg = self._t("settings.checking_updates")
            self._update_status_var.set(msg)
            self._status_bar_var.set(msg)
            self._set_update_buttons_state(busy=True)

        def _worker():
            try:
                result = self._check_updates_fn(current_version=APP_VERSION, edition=self.edition)
            except Exception as exc:
                result = UpdateCheckResult(
                    status="error",
                    current_version=APP_VERSION,
                    edition=self.edition,
                    error=str(exc),
                )
            self._dispatch_to_ui(
                lambda r=result: self._apply_update_result(
                    r,
                    silent_on_error=silent_on_error,
                    auto_apply_if_enabled=auto_apply_if_enabled,
                )
            )

        threading.Thread(target=_worker, name="pep-hud-update-check", daemon=True).start()

    def _apply_update_result(
        self,
        result: UpdateCheckResult,
        *,
        silent_on_error: bool = False,
        auto_apply_if_enabled: bool = False,
    ) -> None:
        self._update_in_progress = False
        self._update_error_visible = False
        self._update_last_error = ""
        self._last_update_result = result
        has_upd = self._has_newer_version(result)
        can_apply = self._can_apply_update(result)
        if result.status == "up_to_date":
            self._pending_update_popup_result = None
            if not silent_on_error:
                msg = self._t("settings.up_to_date", version=result.current_version)
                self._update_status_var.set(msg)
                self._status_bar_var.set(msg)
        elif can_apply and result.asset is not None:
            msg = self._t("settings.update_available", latest=result.latest_version, asset=result.asset.name)
            self._update_status_var.set(msg)
            if not silent_on_error:
                self._status_bar_var.set(msg)
        elif has_upd:
            clean_latest = str(result.latest_version or "").strip().lstrip("vV")
            msg = self._t("update_popup.title", latest=clean_latest)
            self._update_status_var.set(msg)
            if not silent_on_error:
                self._status_bar_var.set(msg)
        else:
            self._pending_update_popup_result = None
            if not silent_on_error:
                msg = self._t("settings.update_error")
                self._update_status_var.set(msg)
                self._status_bar_var.set(msg)
        self._set_update_buttons_state(busy=False)

        will_auto_apply = bool(
            can_apply
            and auto_apply_if_enabled
            and bool(self._auto_install_updates_var.get())
            and (getattr(sys, "frozen", False) or self._apply_update_fn is not None)
            and is_directory_writable(self.app_root)
        )
        if has_upd:
            ver_key = str(result.latest_version or "").strip().lstrip("vV")
            if ver_key and ver_key not in self._notified_update_versions:
                self._notified_update_versions.add(ver_key)
                if self.tray is not None and hasattr(self.tray, "show_balloon"):
                    try:
                        self.tray.show_balloon(
                            self._t("tray.update_balloon_title", latest=ver_key),
                            self._t("tray.update_balloon_body"),
                            silent=False,
                        )
                    except Exception:
                        pass
                if (
                    not will_auto_apply
                    and not self._is_auto_update_popup_suppressed()
                    and ver_key not in self._dismissed_update_popup_versions
                    and ver_key not in self._shown_update_popup_versions
                ):
                    if self._is_manager_visible_for_popup():
                        self.open_update_available_dialog(result, show=True)
                    else:
                        self._pending_update_popup_result = result
        if will_auto_apply:
            self.apply_update_async(silent_background=True)

    def _on_update_failed(self, error: str) -> None:
        self._update_in_progress = False
        self._update_cancel_event = None
        safe_err = redact_log_text(str(error or "")).strip() or "unknown error"
        self._update_error_visible = True
        self._update_last_error = safe_err
        self._set_update_progress(visible=False)
        msg = self._t("settings.update_apply_error", error=safe_err)
        self._update_status_var.set(msg)
        self._status_bar_var.set(msg)
        self._set_update_buttons_state(busy=False)

    def _on_update_cancelled(self) -> None:
        self._update_in_progress = False
        self._update_cancel_event = None
        self._update_error_visible = False
        self._update_last_error = ""
        self._set_update_progress(visible=False)
        msg = self._t("settings.update_cancelled")
        self._update_status_var.set(msg)
        self._status_bar_var.set(msg)
        self._set_update_buttons_state(busy=False)

    def cancel_update(self) -> bool:
        """Cancel an in-progress update download or extraction cleanly."""
        ev = self._update_cancel_event
        if not self._update_in_progress or ev is None:
            return False
        ev.set()
        msg = self._t("settings.update_cancelled")
        self._update_status_var.set(msg)
        self._status_bar_var.set(msg)
        self._sync_update_status_visibility()
        return True

    def _on_download_progress_ui(
        self,
        latest: str,
        downloaded: int,
        total: int,
        speed_bps: float,
        eta_seconds: float | None,
    ) -> None:
        if self._closed or not self._update_in_progress:
            return
        stage_msg = self._t("settings.downloading_update", latest=latest)
        self._update_status_var.set(stage_msg)
        speed_mb = speed_bps / (1024.0 * 1024.0)
        parts: list[str] = []
        if total > 0:
            frac = max(0.0, min(1.0, downloaded / total))
            pct = int(round(frac * 100))
            parts.append(f"{self._format_transfer_mb(downloaded)} / {self._format_transfer_mb(total)}")
            if speed_mb >= 0.05:
                parts.append(f"{speed_mb:.1f} MB/s")
            eta_str = self._format_eta(eta_seconds)
            if eta_str:
                parts.append(self._t("settings.update_eta_remaining", eta=eta_str))
            self._set_update_progress(
                visible=True,
                fraction=frac,
                indeterminate=False,
                meta_text=" · ".join(parts),
                stage_text=stage_msg,
                pct_text=f"{pct}%",
            )
        else:
            parts.append(self._format_transfer_mb(downloaded))
            if speed_mb >= 0.05:
                parts.append(f"{speed_mb:.1f} MB/s")
            self._set_update_progress(
                visible=True,
                fraction=0.0,
                indeterminate=True,
                meta_text=" · ".join(parts),
                stage_text=stage_msg,
                pct_text="…",
            )

    def _on_extract_progress_ui(self, latest: str, extracted: int, total: int) -> None:
        if self._closed or not self._update_in_progress:
            return
        stage_msg = self._t("settings.extracting_update", latest=latest)
        self._update_status_var.set(stage_msg)
        if total > 0:
            frac = max(0.0, min(1.0, extracted / total))
            pct = int(round(frac * 100))
            meta = f"{extracted:,} / {total:,}"
            self._set_update_progress(
                visible=True,
                fraction=frac,
                indeterminate=False,
                meta_text=meta,
                stage_text=stage_msg,
                pct_text=f"{pct}%",
            )
        else:
            self._set_update_progress(
                visible=True,
                fraction=0.0,
                indeterminate=True,
                meta_text="",
                stage_text=stage_msg,
                pct_text="…",
            )

    def _on_update_phase_ui(self, latest: str, phase: str) -> None:
        if self._closed or not self._update_in_progress:
            return
        if phase == "downloading":
            stage_msg = self._t("settings.downloading_update", latest=latest)
            self._update_status_var.set(stage_msg)
            self._set_update_progress(
                visible=True,
                fraction=0.0,
                indeterminate=False,
                meta_text="0.0 MB",
                stage_text=stage_msg,
                pct_text="0%",
            )
        elif phase == "verifying":
            stage_msg = self._t("settings.verifying_update", latest=latest)
            self._update_status_var.set(stage_msg)
            self._set_update_progress(
                visible=True,
                fraction=1.0,
                indeterminate=True,
                meta_text="SHA-256",
                stage_text=stage_msg,
                pct_text="SHA-256",
            )
        elif phase == "extracting":
            stage_msg = self._t("settings.extracting_update", latest=latest)
            self._update_status_var.set(stage_msg)
            self._set_update_progress(
                visible=True,
                fraction=0.0,
                indeterminate=False,
                meta_text="0%",
                stage_text=stage_msg,
                pct_text="0%",
            )

    def apply_update_async(self, *, silent_background: bool = False) -> bool:
        """Download, SHA-256 verify, and extract off the UI thread, then prompt user to install."""
        if self._update_in_progress:
            return False
        result = self._last_update_result
        if not self._can_apply_update(result):
            return False
        assert result is not None and result.asset is not None

        if self._apply_update_fn is None and not getattr(sys, "frozen", False):
            msg = self._t("settings.update_readonly_error")
            self._update_status_var.set(msg)
            self._status_bar_var.set(msg)
            self._sync_update_status_visibility()
            return False
        if not is_directory_writable(self.app_root):
            msg = self._t("settings.update_readonly_error")
            self._update_status_var.set(msg)
            self._status_bar_var.set(msg)
            self._sync_update_status_visibility()
            return False

        # If this exact version is already staged & verified ("Later" clicked earlier),
        # open the confirmation prompt immediately without re-downloading.
        latest_ver = str(result.latest_version or "").strip().lstrip("vV")
        if self._has_ready_staged_update():
            staged_ver = self._staged_update_version()
            if staged_ver == latest_ver:
                self._prompt_install_staged_update(result, silent_background=silent_background)
                return True
            self._cleanup_staged_update()

        self._update_silent_background = bool(silent_background)

        cancel_event = threading.Event()
        self._update_cancel_event = cancel_event
        self._update_in_progress = True
        self._update_error_visible = False
        self._update_last_error = ""
        dl_msg = self._t("settings.downloading_update", latest=latest_ver)
        self._update_status_var.set(dl_msg)
        self._set_update_progress(
            visible=True,
            fraction=0.0,
            indeterminate=False,
            meta_text="0.0 MB",
            stage_text=dl_msg,
            pct_text="0%",
        )
        self._set_update_buttons_state(busy=True)

        relaunch_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
        log_file = self.data_dir / "logs" / "updater.log"
        custom_apply = self._apply_update_fn
        download_fn = self._download_update_fn
        app_root = self.app_root
        current_pid = os.getpid()

        def _invoke_download_fn(res_obj, target_dir, on_dl_prog, on_ph, on_stage_prog):
            kwargs: dict[str, Any] = {}
            try:
                sig = inspect.signature(download_fn)
                params = sig.parameters
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                if has_var_kw or "progress_callback" in params:
                    kwargs["progress_callback"] = on_dl_prog
                if has_var_kw or "phase_callback" in params:
                    kwargs["phase_callback"] = on_ph
                if has_var_kw or "stage_progress_callback" in params:
                    kwargs["stage_progress_callback"] = on_stage_prog
                if has_var_kw or "cancel_event" in params:
                    kwargs["cancel_event"] = cancel_event
            except (TypeError, ValueError):
                if download_fn is download_and_verify_update:
                    kwargs = {
                        "progress_callback": on_dl_prog,
                        "phase_callback": on_ph,
                        "stage_progress_callback": on_stage_prog,
                        "cancel_event": cancel_event,
                    }
            return download_fn(res_obj, target_dir, **kwargs)

        def _worker() -> None:
            dl_dir = Path(tempfile.mkdtemp(prefix="pep-hud-dl-"))
            keep_dl_dir = False
            terminal_dispatched = False
            try:
                def _on_dl_progress(dl_bytes: int, tot_bytes: int, spd: float, eta: float | None) -> None:
                    self._dispatch_to_ui(
                        lambda d=dl_bytes, tot=tot_bytes, s=spd, e=eta: self._on_download_progress_ui(
                            latest_ver, d, tot, s, e,
                        )
                    )

                def _on_phase(ph: str) -> None:
                    self._dispatch_to_ui(lambda p=ph: self._on_update_phase_ui(latest_ver, p))

                def _on_stage_progress(prog: UpdateProgress) -> None:
                    if prog.stage == "verifying":
                        _on_phase("verifying")
                    elif prog.stage == "extracting":
                        self._dispatch_to_ui(
                            lambda dn=prog.downloaded_bytes, tt=prog.total_bytes: self._on_extract_progress_ui(
                                latest_ver, dn, tt,
                            )
                        )

                zip_path = Path(_invoke_download_fn(result, dl_dir, _on_dl_progress, _on_phase, _on_stage_progress))
                if cancel_event.is_set():
                    raise UpdateCancelledError("update cancelled by user")
                _on_phase("verifying")
                expected_sha = sha256_file(zip_path)
                if cancel_event.is_set():
                    raise UpdateCancelledError("update cancelled by user")

                if custom_apply is not None:
                    # Custom apply hook injected (e.g. unit tests); stage payload and prompt UI.
                    keep_dl_dir = True
                    terminal_dispatched = True
                    self._dispatch_to_ui(
                        lambda zp=zip_path, dd=dl_dir, sha=expected_sha: self._on_update_ready_custom(
                            result, zp, dd, sha,
                        )
                    )
                    return

                _on_phase("extracting")

                def _on_ext_progress(done: int, total_items: int) -> None:
                    self._dispatch_to_ui(
                        lambda dn=done, tt=total_items: self._on_extract_progress_ui(latest_ver, dn, tt)
                    )

                content_root, helper_script = stage_portable_update(
                    zip_path,
                    app_root,
                    expected_sha256=expected_sha,
                    current_pid=current_pid,
                    relaunch_exe=relaunch_exe,
                    launch_helper=False,
                    progress_callback=_on_ext_progress,
                    phase_callback=_on_phase,
                    cancel_event=cancel_event,
                    log_file=log_file,
                )
                staged = StagedUpdate(
                    version=latest_ver,
                    asset_name=result.asset.name,
                    sha256=expected_sha,
                    work_dir=helper_script.parent,
                    content_root=content_root,
                    helper_script=helper_script,
                    app_root=app_root,
                    relaunch_exe=relaunch_exe,
                    log_file=log_file,
                )
                terminal_dispatched = True
                self._dispatch_to_ui(lambda st=staged: self._on_update_staged(result, st))
            except UpdateCancelledError:
                terminal_dispatched = True
                self._dispatch_to_ui(self._on_update_cancelled)
            except Exception as exc:
                terminal_dispatched = True
                err_msg = redact_log_text(str(exc)) or type(exc).__name__
                self._dispatch_to_ui(lambda err=err_msg: self._on_update_failed(err))
            finally:
                if not keep_dl_dir:
                    shutil.rmtree(dl_dir, ignore_errors=True)
                if not terminal_dispatched:
                    self._dispatch_to_ui(lambda: self._on_update_failed("unexpected updater worker exit"))

        threading.Thread(target=_worker, name="pep-hud-update-download", daemon=True).start()
        return True

    def _on_update_staged(self, result: UpdateCheckResult, staged: StagedUpdate) -> None:
        self._update_in_progress = False
        self._update_cancel_event = None
        self._update_error_visible = False
        self._update_last_error = ""
        if self._closed:
            shutil.rmtree(staged.work_dir, ignore_errors=True)
            return
        self._cleanup_staged_update()
        self._staged_update = staged
        ready_msg = self._t("settings.update_ready_status", latest=staged.version)
        self._set_update_progress(
            visible=True,
            fraction=1.0,
            indeterminate=False,
            meta_text=self._t("settings.update_verified_badge"),
            stage_text=ready_msg,
            pct_text="100%",
        )
        self._update_status_var.set(ready_msg)
        self._status_bar_var.set(ready_msg)
        self._set_update_buttons_state(busy=False)
        self._prompt_install_staged_update(
            result,
            silent_background=bool(getattr(self, "_update_silent_background", False)),
        )

    def _on_update_ready_custom(
        self,
        result: UpdateCheckResult,
        zip_path: Path,
        download_dir: Path,
        expected_sha: str,
    ) -> None:
        self._update_in_progress = False
        self._update_cancel_event = None
        self._update_error_visible = False
        self._update_last_error = ""
        if self._closed:
            shutil.rmtree(download_dir, ignore_errors=True)
            return
        self._cleanup_staged_update()
        self._pending_apply_payload = (result, zip_path, download_dir, expected_sha)
        latest_clean = str(result.latest_version or "").strip().lstrip("vV")
        ready_msg = self._t("settings.update_ready_status", latest=latest_clean)
        self._set_update_progress(
            visible=True,
            fraction=1.0,
            indeterminate=False,
            meta_text=self._t("settings.update_verified_badge"),
            stage_text=ready_msg,
            pct_text="100%",
        )
        self._update_status_var.set(ready_msg)
        self._status_bar_var.set(ready_msg)
        self._set_update_buttons_state(busy=False)
        self._prompt_install_staged_update(
            result,
            silent_background=bool(getattr(self, "_update_silent_background", False)),
        )

    def _prompt_install_staged_update(
        self,
        result: UpdateCheckResult,
        *,
        silent_background: bool = False,
    ) -> None:
        """Ask the user to confirm installing the verified, staged update (never abrupt-exit)."""
        self._update_silent_background = False
        if self._closed or not self._has_ready_staged_update():
            return
        if self._confirm_update_fn is not None:
            if bool(self._confirm_update_fn(result)):
                self.confirm_install_staged_update()
            else:
                self.defer_staged_update()
            return
        if silent_background and not self._is_manager_visible_for_popup():
            # Silent background download finished while minimized in tray during gameplay:
            # NEVER interrupt gameplay — defer the Install Confirmation Popup until restore!
            self._pending_install_confirm_result = result
            return
        self._pending_install_confirm_result = None
        self._open_update_confirm_dialog(result, show=True)

    @staticmethod
    def _clean_changelog_markdown(text: str) -> str:
        """Strip raw Markdown formatting cleanly for native in-app Changelog display."""
        import re as _re

        s = str(text or "").strip()
        s = _re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
        s = _re.sub(r"<[^>]+>", "", s)
        s = s.replace("**", "").replace("__", "").replace("`", "")
        return " ".join(s.split())

    @classmethod
    def parse_changelog_entries(cls, text: str) -> list[dict[str, Any]]:
        """Parse Keep-a-Changelog Markdown into newest-first structured version entries."""
        import re as _re

        entries: list[dict[str, Any]] = []
        cur_entry: dict[str, Any] | None = None
        cur_section: tuple[str, list[str]] | None = None
        ver_re = _re.compile(r"^##\s+\[?v?([0-9]+\.[0-9]+\.[0-9]+[^\]]*)\]?(?:\s*[-–—]\s*([0-9]{4}-[0-9]{2}-[0-9]{2}))?")
        sec_re = _re.compile(r"^###\s+(.+?)\s*$")

        for raw_line in str(text or "").replace("\r\n", "\n").splitlines():
            line = raw_line.strip()
            if not line or line in ("---", "***", "___"):
                continue
            vm = ver_re.match(line)
            if vm:
                cur_entry = {
                    "version": vm.group(1).strip().lstrip("vV"),
                    "date": (vm.group(2) or "").strip(),
                    "sections": [],
                }
                entries.append(cur_entry)
                cur_section = None
                continue
            if cur_entry is None:
                continue
            sm = sec_re.match(line)
            if sm:
                sec_name = cls._clean_changelog_markdown(sm.group(1))
                cur_section = (sec_name, [])
                cur_entry["sections"].append(cur_section)
                continue
            if line.startswith(("- ", "* ")):
                bullet = cls._clean_changelog_markdown(line[2:])
                if not bullet:
                    continue
                if cur_section is None:
                    cur_section = ("Highlights", [])
                    cur_entry["sections"].append(cur_section)
                cur_section[1].append(bullet)
        return entries

    def _localize_changelog_section(self, raw_section: str) -> str:
        low = str(raw_section or "").strip().casefold()
        if "add" in low or "new" in low or "highlight" in low:
            return self._t("changelog.sec_added")
        if "change" in low or "improv" in low or "optim" in low:
            return self._t("changelog.sec_changed")
        if "fix" in low:
            return self._t("changelog.sec_fixed")
        if "secur" in low or "harden" in low:
            return self._t("changelog.sec_security")
        if "remov" in low:
            return self._t("changelog.sec_removed")
        return raw_section

    def _find_changelog_path(self) -> Path | None:
        candidates: list[Path] = [
            self.app_root / "CHANGELOG.md",
            Path(__file__).resolve().parent.parent / "CHANGELOG.md",
        ]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.insert(0, Path(meipass) / "CHANGELOG.md")
        for cand in candidates:
            try:
                if cand.is_file():
                    return cand
            except OSError:
                continue
        return None

    def _collect_changelog_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        path = self._find_changelog_path()
        if path is not None:
            try:
                entries = self.parse_changelog_entries(path.read_text(encoding="utf-8"))
            except OSError:
                entries = []
        res = getattr(self, "_last_update_result", None)
        if self._has_newer_version(res) and res is not None:
            remote_ver = str(res.latest_version or "").strip().lstrip("vV")
            if remote_ver and not any(e.get("version") == remote_ver for e in entries):
                remote_notes = str(res.release_notes or "").strip()
                parsed_remote = self.parse_changelog_entries(f"## [{remote_ver}]\n{remote_notes}") if remote_notes else []
                if parsed_remote and parsed_remote[0]["sections"]:
                    remote_entry = parsed_remote[0]
                    if not remote_entry.get("date"):
                        remote_entry["date"] = self._t("changelog.latest_badge")
                else:
                    bullets = [
                        self._clean_changelog_markdown(ln.lstrip("-*#• "))
                        for ln in remote_notes.splitlines()
                        if ln.strip() and not ln.strip().startswith("---")
                    ]
                    bullets = [b for b in bullets if b] or [self._t("update_popup.notes_fallback")]
                    remote_entry = {
                        "version": remote_ver,
                        "date": self._t("changelog.latest_badge"),
                        "sections": [("Added", bullets)],
                    }
                remote_entry["is_remote_new"] = True
                entries.insert(0, remote_entry)
        if not entries:
            entries = [{
                "version": APP_VERSION,
                "date": "",
                "sections": [("Added", [self._t("changelog.empty_fallback")])],
            }]
        return entries

    def _close_changelog_dialog(self) -> None:
        dlg = getattr(self, "_changelog_dialog", None)
        self._changelog_dialog = None
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    try:
                        dlg.grab_release()
                    except Exception:
                        pass
                    dlg.destroy()
            except Exception:
                pass

    def open_changelog_dialog(self, *, show: bool = True):
        """Open a HoYoPlay-style 2-column in-app Changelog modal (100% offline, Dark & Light)."""
        if self._closed:
            return None
        self._close_changelog_dialog()
        tk = self._tk
        p = self._palette
        entries = self._collect_changelog_entries()

        dlg = tk.Toplevel(self.window)
        self._changelog_dialog = dlg
        dlg.withdraw()
        dlg.title(self._t("changelog.title"))
        dlg.configure(bg=p.window_bg)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        dlg.protocol("WM_DELETE_WINDOW", self._close_changelog_dialog)
        try:
            ico = self._branding_ico or resolve_branding_icon(self._asset_root)
            if ico is not None and ico.is_file():
                dlg.iconbitmap(default=str(ico))
        except Exception:
            pass

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True)

        # 2-column split body: left version list (~148px) + right scrollable release notes
        split = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        split.pack(fill="both", expand=True)

        left_col = tk.Frame(split, bg=p.rail_bg, width=152, bd=0, highlightthickness=0)
        left_col.pack(side="left", fill="y")
        left_col.pack_propagate(False)

        left_canvas = tk.Canvas(left_col, bg=p.rail_bg, bd=0, highlightthickness=0)
        left_canvas.pack(side="left", fill="both", expand=True, padx=(10, 6), pady=12)
        left_list = tk.Frame(left_canvas, bg=p.rail_bg, bd=0, highlightthickness=0)
        left_win = left_canvas.create_window((0, 0), window=left_list, anchor="nw", width=134)
        left_list.bind(
            "<Configure>",
            lambda _e: left_canvas.configure(scrollregion=left_canvas.bbox("all")),
        )

        tk.Frame(split, bg=p.divider, width=1, bd=0, highlightthickness=0).pack(side="left", fill="y")

        right_col = tk.Frame(split, bg=p.window_bg, bd=0, highlightthickness=0)
        right_col.pack(side="left", fill="both", expand=True, padx=(16, 14), pady=14)

        date_row = tk.Frame(right_col, bg=p.window_bg, bd=0, highlightthickness=0)
        date_row.pack(fill="x", pady=(0, 8))
        tk.Label(
            date_row,
            text=self._t("changelog.updated_at_label"),
            bg=p.window_bg,
            fg=p.muted,
            font=(p.font_family, 9, "bold"),
        ).pack(side="left")
        date_val_lbl = tk.Label(
            date_row,
            text="",
            bg=p.badge_bg,
            fg=p.badge_fg,
            font=(p.font_family, 8, "bold"),
            padx=8,
            pady=2,
        )
        date_val_lbl.pack(side="left", padx=(8, 0))
        close_btn = self._ui["CozyCapsuleButton"](
            date_row,
            text=self._t("report_issue.close"),
            command=self._close_changelog_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=26,
            min_width=64,
            padx=10,
            font_size=8,
        )
        close_btn.pack(side="right")

        tk.Label(
            right_col,
            text=self._t("changelog.content_label"),
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 10, "bold"),
            anchor="w",
        ).pack(anchor="w", pady=(0, 6))

        body_wrap = tk.Frame(right_col, bg=p.card_bg, bd=0, highlightthickness=1, highlightbackground=p.card_border)
        body_wrap.pack(fill="both", expand=True)
        body_text = tk.Text(
            body_wrap,
            height=15,
            width=56,
            wrap="word",
            bd=0,
            highlightthickness=0,
            bg=p.card_bg,
            fg=p.fg_secondary,
            selectbackground=p.tree_sel_bg,
            selectforeground=p.tree_sel_fg,
            font=(p.font_family, 9),
            padx=14,
            pady=12,
            spacing1=2,
            spacing3=4,
            cursor="arrow",
            state="disabled",
        )
        self._create_auto_hide_scrollbar(body_wrap, target=body_text, slot_bg=p.card_bg)
        body_text.pack(side="left", fill="both", expand=True)
        body_text.tag_configure("sec_hdr", foreground=p.accent_gold if p.is_dark else p.badge_fg, font=(p.font_family, 9, "bold"), spacing1=8, spacing3=3)
        body_text.tag_configure("bullet", foreground=p.fg_secondary, font=(p.font_family, 9), lmargin1=8, lmargin2=18, spacing3=5)

        version_btns: dict[str, Any] = {}
        selected_state: dict[str, str] = {"version": ""}

        def _select_version(ver: str) -> None:
            entry = next((e for e in entries if e["version"] == ver), entries[0])
            selected_state["version"] = entry["version"]
            for vkey, vbtn in version_btns.items():
                is_sel = vkey == entry["version"]
                try:
                    vbtn.configure(
                        variant="primary" if is_sel else "secondary",
                        bold=is_sel,
                    )
                except Exception:
                    pass
            dtxt = str(entry.get("date") or "—")
            date_val_lbl.configure(text=dtxt)
            body_text.configure(state="normal")
            body_text.delete("1.0", "end")
            for idx_s, (sec_name, bullets) in enumerate(entry.get("sections") or ()):
                loc_sec = self._localize_changelog_section(sec_name)
                prefix = "" if idx_s == 0 else "\n"
                body_text.insert("end", f"{prefix}{loc_sec}\n", "sec_hdr")
                for item in bullets:
                    body_text.insert("end", f"· {item}\n", "bullet")
            body_text.yview_moveto(0.0)
            body_text.configure(state="disabled")

        for entry in entries:
            ver = str(entry["version"])
            lbl = f"v{ver}"
            btn = self._ui["CozyCapsuleButton"](
                left_list,
                text=lbl,
                command=lambda v=ver: _select_version(v),
                palette=p,
                variant="secondary",
                parent_bg=p.rail_bg,
                height=32,
                min_width=126,
                padx=12,
                radius=10,
                font_size=9,
                badge_dot=bool(entry.get("is_remote_new", False)),
            )
            btn.pack(fill="x", pady=(0, 6))
            version_btns[ver] = btn

        _select_version(entries[0]["version"])

        dlg._changelog_entries = entries
        dlg._changelog_version_btns = version_btns
        dlg._changelog_select_version = _select_version
        dlg._changelog_selected_state = selected_state
        dlg._changelog_body_text = body_text
        dlg._changelog_date_lbl = date_val_lbl
        dlg._btn_close = close_btn
        dlg.bind("<Escape>", lambda _e: self._close_changelog_dialog())

        if show:
            self._present_modal_dialog(
                dlg,
                min_width=660,
                min_height=450,
                pad_w=0,
                pad_h=0,
                hide_minmax=True,
                modal=False,
            )
        else:
            dlg.update_idletasks()
            _lift_all_rounded_cards(dlg, redraw_cards=True)
        return dlg

    def _open_update_confirm_dialog(self, result: UpdateCheckResult, *, show: bool = True):
        """Show a cozy Petit Planet confirmation dialog to Install & Restart Now or Later."""
        self._close_update_confirm_dialog()
        self._close_update_available_dialog()
        self._close_changelog_dialog()
        tk = self._tk
        p = self._palette
        latest = str(result.latest_version or "").strip().lstrip("vV")
        asset_name = result.asset.name if result.asset is not None else ""

        dlg = tk.Toplevel(self.window)
        self._update_confirm_dialog = dlg
        dlg.withdraw()
        dlg.title(self._t("settings.update_confirm_title", latest=latest))
        dlg.configure(bg=p.window_bg)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        dlg.protocol("WM_DELETE_WINDOW", self.defer_staged_update)
        try:
            ico = self._branding_ico or resolve_branding_icon(self._asset_root)
            if ico is not None and ico.is_file():
                dlg.iconbitmap(default=str(ico))
        except Exception:
            pass

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True, padx=18, pady=16)

        header = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        header.pack(fill="x", pady=(0, 10))
        logo_photo = None
        if self._branding_logo is not None and pil_available():
            try:
                from PIL import Image, ImageTk

                with Image.open(self._branding_logo) as raw_img:
                    im = raw_img.convert("RGBA").resize((38, 38), Image.Resampling.LANCZOS)
                    logo_photo = ImageTk.PhotoImage(im, master=dlg)
            except Exception:
                logo_photo = None
        if logo_photo is not None:
            ico_lbl = tk.Label(header, image=logo_photo, bg=p.window_bg, bd=0, highlightthickness=0)
            ico_lbl._photo = logo_photo
            ico_lbl.pack(side="left", padx=(0, 10), anchor="center")

        title_col = tk.Frame(header, bg=p.window_bg, bd=0, highlightthickness=0)
        title_col.pack(side="left", fill="x", expand=True)
        tk.Label(
            title_col,
            text=self._t("settings.update_confirm_title", latest=latest),
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 11, "bold"),
            anchor="w",
            justify="left",
        ).pack(anchor="w")
        tk.Label(
            title_col,
            text=self._t("settings.update_verified_badge"),
            bg=p.status_green_bg,
            fg=p.status_green_fg,
            font=(p.font_family, 8, "bold"),
            padx=8,
            pady=2,
        ).pack(anchor="w", pady=(3, 0))

        card = self._ui["RoundedCard"](outer, palette=p, parent_bg=p.window_bg, padx=15, pady=12)
        card.pack(fill="x", pady=(0, 14))
        tk.Label(
            card.body,
            text=self._t(
                "settings.update_confirm_body",
                latest=latest,
                asset=asset_name,
                app_root=str(self.app_root),
            ),
            bg=p.card_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
            wraplength=430,
            justify="left",
            anchor="w",
        ).pack(anchor="w")

        footer = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x")

        later_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.update_later"),
            command=self.defer_staged_update,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=34,
            min_width=96,
            padx=14,
        )
        later_btn.pack(side="left")

        install_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.install_restart_now"),
            command=self.confirm_install_staged_update,
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=34,
            min_width=184,
            padx=16,
            bold=True,
        )
        install_btn.pack(side="right")

        dlg._btn_later = later_btn
        dlg._btn_install_now = install_btn
        dlg._latest_version = latest
        dlg.bind("<Escape>", lambda _e: self.defer_staged_update())
        if show:
            self._present_modal_dialog(
                dlg,
                min_width=470,
                min_height=225,
                pad_w=10,
                pad_h=8,
                hide_minmax=True,
                modal=True,
            )
        else:
            dlg.update_idletasks()
            _lift_all_rounded_cards(dlg, redraw_cards=True)
        return dlg

    def defer_staged_update(self) -> None:
        """Close the install prompt while keeping the verified staged update ready for later."""
        self._close_update_confirm_dialog()
        self._close_update_available_dialog()
        self._close_changelog_dialog()
        self._set_update_buttons_state(busy=False)

    def _handle_tk_exception(self, exc_type, exc_value, exc_tb) -> None:
        """Persist any unhandled Tkinter callback exception and prompt redacted crash report.

        Rate-limits and deduplicates identical exception signatures so a repeated UI
        hover/event error can never spam crash popups in a loop.
        """
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            return
        try:
            exc_name = getattr(exc_type, "__name__", None) or type(exc_value).__name__
            exc_msg = str(exc_value or "").strip()[:160]
            last_frame = ""
            tb_cur = exc_tb
            while tb_cur is not None and tb_cur.tb_next is not None:
                tb_cur = tb_cur.tb_next
            if tb_cur is not None and getattr(tb_cur, "tb_frame", None) is not None:
                code = tb_cur.tb_frame.f_code
                last_frame = f"{Path(code.co_filename).name}:{tb_cur.tb_lineno}:{code.co_name}"
            sig = (str(exc_name), exc_msg, last_frame)
            now_mono = time.monotonic()
            dedup_map = getattr(self, "_tk_exc_dedup", None)
            if not isinstance(dedup_map, dict):
                dedup_map = {}
                self._tk_exc_dedup = dedup_map
            prev_ts = dedup_map.get(sig)
            if prev_ts is not None and (now_mono - prev_ts) < 60.0:
                return
            dedup_map[sig] = now_mono
            if len(dedup_map) > 64:
                cutoff = now_mono - 60.0
                for k in [key for key, ts in dedup_map.items() if ts < cutoff]:
                    dedup_map.pop(k, None)
            existing_dlg = getattr(self, "_report_issue_dialog", None)
            if existing_dlg is not None:
                try:
                    if existing_dlg.winfo_exists():
                        log_unhandled_exception("tk", exc_type, exc_value, exc_tb, data_dir=self.data_dir)
                        return
                except Exception:
                    pass
            record = record_exception_crash(
                self.data_dir,
                source="tk",
                exc_type=exc_type,
                exc_value=exc_value,
                exc_tb=exc_tb,
                component="manager",
                app_root=self.app_root,
                started_monotonic=getattr(self, "_started_mono", None),
            )
            self._dispatch_to_ui(lambda r=record: self._trigger_auto_crash_report(r))
        except Exception:
            try:
                log_unhandled_exception("tk", exc_type, exc_value, exc_tb, data_dir=self.data_dir)
            except Exception:
                pass

    def refresh_error_log(self, *, announce: bool = False) -> str:
        """Reload and display redacted error/warning lines from Manager, Overlay, and Updater."""
        text, count = collect_error_log_entries(self.data_dir, max_lines=300)
        self._error_log_raw_text = text
        display = text if count > 0 else self._t("settings.error_log_empty")
        if count > 0:
            self._error_log_status_var.set(self._t("settings.error_log_count", count=count))
        else:
            self._error_log_status_var.set(self._t("settings.error_log_empty"))
        if hasattr(self, "_error_log_text"):
            try:
                self._error_log_text.configure(state="normal")
                self._error_log_text.delete("1.0", "end")
                self._error_log_text.insert("1.0", display)
                self._error_log_text.see("end")
                self._error_log_text.configure(state="disabled")
            except Exception:
                pass
        if announce:
            self._status_bar_var.set(self._t("settings.refreshed_toast"))
        return text

    def copy_error_log(self) -> str:
        """Copy the 100%-redacted Health Snapshot Header + error log text to the clipboard."""
        text = self.refresh_error_log()
        snap = self.refresh_diagnostics()
        header = format_diagnostics_text(snap)
        body = text if text else self._t("settings.error_log_empty")
        payload = f"{header}\n\n=== Recent Error Logs ===\n{body}"
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(payload)
            self.window.update_idletasks()
        except Exception:
            pass
        self._error_log_status_var.set(self._t("settings.error_log_copied"))
        self._status_bar_var.set(self._t("settings.error_log_copied"))
        return payload

    def open_error_log_folder(self) -> Path:
        """Open ``<data_dir>/logs/`` in Windows Explorer (creating it if needed)."""
        logs_dir = self.data_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        try:
            if self._open_folder_fn is not None:
                self._open_folder_fn(logs_dir)
            elif sys.platform == "win32":
                os.startfile(str(logs_dir))
            msg = self._t("settings.folder_opened")
            self._error_log_status_var.set(msg)
            self._status_bar_var.set(msg)
        except OSError as exc:
            err = redact_log_text(str(exc))
            self._error_log_status_var.set(err)
            self._status_bar_var.set(err)
        return logs_dir

    def clear_error_log_files(self) -> int:
        """Clear old log files inside ``<data_dir>/logs/`` and refresh the viewer."""
        cleared = clear_error_logs(self.data_dir)
        self.refresh_error_log()
        self._error_log_status_var.set(self._t("settings.error_log_cleared"))
        self._status_bar_var.set(self._t("settings.error_log_cleared"))
        return cleared

    def _terminate_owned_overlay(self, *, timeout: float = 2.5) -> bool:
        """Gracefully stop overlay and force-terminate owned child process if it hangs."""
        self._overlay_stop_requested = True
        stopped = False
        try:
            stopped = bool(self._stop_overlay_fn())
        except OSError:
            stopped = False
        proc = getattr(self, "_overlay_proc", None)
        if proc is not None:
            try:
                if proc.poll() is None:
                    try:
                        proc.wait(timeout=max(0.2, float(timeout)))
                        stopped = True
                    except subprocess.TimeoutExpired:
                        proc.terminate()
                        try:
                            proc.wait(timeout=1.5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=1.0)
                        stopped = True
            except OSError:
                pass
            finally:
                self._overlay_proc = None
                self._overlay_started_mono = None
        return stopped

    def confirm_install_staged_update(self) -> bool:
        """Stop children, flush logs/clean-exit sentinel, launch updater helper, and exit cleanly."""
        self._close_update_confirm_dialog()
        self._close_update_available_dialog()
        self._close_changelog_dialog()
        if self._closed or not self._has_ready_staged_update():
            return False
        if not is_directory_writable(self.app_root):
            self._on_update_failed(self._t("settings.update_readonly_error"))
            return False

        staged = self._staged_update
        pending = self._pending_apply_payload
        try:
            was_overlay_running = bool(self._overlay_running_fn()) or (
                self._overlay_proc is not None and self._overlay_proc.poll() is None
            )
            self._update_status_var.set(self._t("settings.applying_update"))
            self._sync_update_status_visibility()
            if was_overlay_running:
                self._terminate_owned_overlay(timeout=3.0)
            self._overlay_job.close()
            if self._hotkey_manager is not None:
                try:
                    self._hotkey_manager.stop()
                except Exception:
                    pass
                self._hotkey_manager = None
            if self.tray is not None:
                try:
                    self.tray.stop()
                except Exception:
                    pass
                self.tray = None
            if hasattr(self, "order_manager") and not was_overlay_running:
                try:
                    self._sync_orders_from_disk_if_changed()
                    self.order_manager.suspend_for_shutdown()
                except Exception:
                    pass
            if self._guard is not None:
                self._guard.release()
            # Persist clean-exit sentinel and release log handles BEFORE launching the
            # detached updater so a failed/interrupted swap NEVER triggers a false
            # `unclean_prior_exit` crash dialog on next launch and ZERO log/DB handles
            # remain open during `_internal` swap.
            try:
                mark_clean_exit(self.data_dir, component="manager")
                self._clean_exit_recorded = True
            except OSError:
                pass
            close_manager_error_logging(self.data_dir)
            disable_crash_faulthandler(clean_exit=True)
            if pending is not None and self._apply_update_fn is not None:
                _res, zip_path, download_dir, expected_sha = pending
                relaunch_exe = Path(sys.executable).resolve() if getattr(sys, "frozen", False) else None
                try:
                    self._apply_update_fn(
                        zip_path,
                        self.app_root,
                        expected_sha256=expected_sha,
                        current_pid=os.getpid(),
                        relaunch_exe=relaunch_exe,
                        launch_helper=True,
                    )
                finally:
                    shutil.rmtree(download_dir, ignore_errors=True)
                    self._pending_apply_payload = None
            elif staged is not None:
                launch_update_helper(staged.helper_script, log_file=staged.log_file)
                # Leave staged.work_dir intact so the detached helper script can copy & clean it up.
                self._staged_update = None
            else:
                return False
        except Exception as exc:
            # Update handoff failed before exit: restore active sentinel & logging.
            self._clean_exit_recorded = False
            try:
                configure_manager_error_logging(self.data_dir)
            except OSError:
                pass
            try:
                mark_process_started(self.data_dir, component="manager")
            except OSError:
                pass
            self._on_update_failed(str(exc))
            return False

        self._update_in_progress = False
        self.exit_application(stop_running_overlay=False, cleanup_staged_update=False)
        return True

    def _finalize_verified_update(
        self,
        result: UpdateCheckResult,
        zip_path: Path,
        download_dir: Path,
        expected_sha: str,
    ) -> None:
        """Legacy helper preserved for direct callers: stages update and prompts for confirmation."""
        self._on_update_ready_custom(result, zip_path, download_dir, expected_sha)

    # ------------------------------------------------------------------
    # Overlay Process Lifecycle + Custom Tray Popup & Window Visibility
    # ------------------------------------------------------------------

    def _is_owned_overlay_alive(self) -> bool:
        """Return True if our spawned Overlay child process is still alive (including startup)."""
        proc = getattr(self, "_overlay_proc", None)
        if proc is None:
            return False
        try:
            return proc.poll() is None
        except Exception:
            return False

    def start_overlay(self) -> int | None:
        if self._overlay_running_fn() or self._is_owned_overlay_alive():
            self._status_bar_var.set(self._t("controls.overlay_already_running"))
            return None
        game_open = bool(self._game_running_fn())
        self._overlay_start_without_game = not game_open
        self._overlay_had_live_game = game_open
        self._overlay_last_game_pid = (
            find_running_game_pid()
            if (game_open and self._game_running_fn is is_game_running)
            else (-1 if game_open else None)
        )
        self._overlay_game_absent_since = None
        self._overlay_stop_requested = False
        self._overlay_crash_backoff_until = 0.0
        try:
            if self._start_overlay_fn is not None:
                pid = self._start_overlay_fn()
                if pid is not None:
                    self._live_status_error = False
                    self._overlay_started_mono = time.monotonic()
                    self._status_bar_var.set(self._t("controls.overlay_started_ok"))
                self._refresh_status_indicators()
                return pid
            if getattr(sys, "frozen", False):
                args = [
                    str(Path(sys.executable).resolve()),
                    "--overlay-only", "--record-session", "--log-level", "INFO",
                    "--history-file", str(self.history_db_path),
                    "--settings-file", str(self.overlay_settings_path),
                    "--status-settings-file", str(self.status_settings_path),
                ]
            else:
                args = [
                    sys.executable, "-X", "utf8", "-m", "fishing_intelligence.overlay",
                    "--run", "--record-session", "--log-level", "INFO",
                    "--history-file", str(self.history_db_path),
                    "--settings-file", str(self.overlay_settings_path),
                    "--status-settings-file", str(self.status_settings_path),
                ]
            kwargs: dict[str, Any] = {"cwd": str(self.app_root), "stdin": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = (
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                    | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
                    | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000)
                )
            proc = subprocess.Popen(args, **kwargs)
            self._overlay_proc = proc
            self._overlay_started_mono = time.monotonic()
            self._overlay_job.assign(proc)
            self._live_status_error = False
            self._status_bar_var.set(self._t("controls.overlay_started_ok"))
            self._refresh_status_indicators()
            return int(proc.pid)
        except OSError as exc:
            self._live_status_error = True
            self._status_bar_var.set(redact_log_text(str(exc)))
            self._refresh_status_indicators()
            return None

    def stop_overlay(self) -> bool:
        self._overlay_start_without_game = False
        self._overlay_had_live_game = False
        self._overlay_last_game_pid = None
        self._overlay_game_absent_since = None
        self._overlay_stop_requested = True
        stopped_game_pid: int | None = None
        if self._game_running_fn is is_game_running:
            stopped_game_pid = find_running_game_pid()
            self._manual_stopped_game_pid = stopped_game_pid
        else:
            self._manual_stopped_game_pid = -1 if self._game_running_fn() else None
        stopped = self._terminate_owned_overlay(timeout=3.5)
        # Guaranteed manual_stop safety net: if overlay hung and was force-killed (or
        # stopped without flushing), ensure any open session is still finalized cleanly.
        if self.history_db_path.is_file():
            try:
                with OverlayHistory(self.history_db_path) as hist:
                    if hasattr(hist, "finish_manual_stop_fallback"):
                        hist.finish_manual_stop_fallback(active_pid=stopped_game_pid)
            except (OSError, sqlite3.Error) as exc:
                _LOG.debug("finish_manual_stop_fallback skipped: %s", exc)
        self._status_bar_var.set(self._t("controls.overlay_stopped_ok" if stopped else "controls.overlay_not_running"))
        self._refresh_status_indicators()
        try:
            self.refresh_history()
        except Exception:
            pass
        return stopped

    def _maybe_auto_stop_overlay_on_game_exit(self, *, now: float | None = None) -> bool:
        """Auto-stop Overlay & save session cleanly after PetitPlanet.exe exits (with debounce).

        Important guards:
        - If the user manually started Overlay BEFORE launching PetitPlanet.exe
          (``_overlay_had_live_game == False``), keep waiting cleanly without self-terminating.
        - Once a live game was observed and then disappears for ``>= _auto_stop_debounce_seconds``,
          finalize any open SQLite session, cleanly stop the Overlay subprocess (freeing OCR/PIL RAM),
          flip the CTA button back to Start Overlay, and leave ``_manual_stopped_game_pid = None``
          so the next game launch can auto-start cleanly when enabled.
        """
        overlay_active = bool(self._overlay_running_fn() or self._is_owned_overlay_alive())
        if not overlay_active:
            self._overlay_had_live_game = False
            self._overlay_last_game_pid = None
            self._overlay_game_absent_since = None
            return False
        game_open = bool(self._game_running_fn())
        if game_open:
            self._overlay_had_live_game = True
            self._overlay_last_game_pid = (
                find_running_game_pid()
                if self._game_running_fn is is_game_running
                else -1
            )
            self._overlay_game_absent_since = None
            return False
        if not self._overlay_had_live_game:
            return False
        ts = time.monotonic() if now is None else float(now)
        if self._overlay_game_absent_since is None:
            self._overlay_game_absent_since = ts
            return False
        if (ts - self._overlay_game_absent_since) < float(getattr(self, "_auto_stop_debounce_seconds", 2.0)):
            return False

        last_pid = self._overlay_last_game_pid
        stopped_game_pid = int(last_pid) if (last_pid is not None and int(last_pid) > 0) else None
        self._overlay_had_live_game = False
        self._overlay_last_game_pid = None
        self._overlay_game_absent_since = None
        self._overlay_start_without_game = False
        # Do NOT block future auto-start when user relaunches PetitPlanet.exe
        self._manual_stopped_game_pid = None
        self._terminate_owned_overlay(timeout=3.5)
        if self.history_db_path.is_file():
            try:
                with OverlayHistory(self.history_db_path) as hist:
                    if hasattr(hist, "finish_manual_stop_fallback"):
                        hist.finish_manual_stop_fallback(active_pid=stopped_game_pid)
            except (OSError, sqlite3.Error) as exc:
                _LOG.debug("auto-stop finish_manual_stop_fallback skipped: %s", exc)
        self._status_bar_var.set(self._t("controls.overlay_auto_stopped_game_exit"))
        self._refresh_status_indicators()
        try:
            self.refresh_history()
        except Exception:
            pass
        return True

    def _check_overlay_process_health(self) -> CrashReportRecord | None:
        """Detect unexpected Overlay subprocess exits (non-zero or flash-exit within 15s)."""
        proc = getattr(self, "_overlay_proc", None)
        if proc is None:
            return None
        try:
            rc = proc.poll()
        except Exception:
            return None
        if rc is None:
            return None
        started_mono = getattr(self, "_overlay_started_mono", None)
        user_stopped = bool(getattr(self, "_overlay_stop_requested", False))
        self._overlay_proc = None
        self._overlay_started_mono = None
        if user_stopped or self._closed:
            return None
        uptime = max(0.0, time.monotonic() - started_mono) if started_mono is not None else None
        record: CrashReportRecord | None = None
        try:
            pending = consume_pending_crash_report(
                self.data_dir,
                current_pid=os.getpid(),
                pid_alive_fn=self._pid_alive_fn,
            )
            if pending is not None and pending.component == "overlay":
                record = pending
        except Exception:
            record = None
        if record is None:
            if self._overlay_running_fn():
                return None
            is_flash_exit = bool(
                uptime is not None
                and uptime <= OVERLAY_FLASH_EXIT_WINDOW_SECONDS
            )
            if rc != 0 or is_flash_exit:
                record = record_overlay_exit_crash(
                    self.data_dir,
                    returncode=int(rc),
                    uptime_seconds=uptime,
                    app_root=self.app_root,
                )
        if record is None:
            return None
        self._overlay_crash_backoff_until = time.monotonic() + 60.0
        self._live_status_error = True
        self._refresh_status_indicators()
        self._trigger_auto_crash_report(record)
        return record

    def _maybe_auto_start_overlay_with_game(self) -> bool:
        """Read-only auto-launch Overlay when PetitPlanet.exe appears, honoring manual Stop."""
        if not bool(getattr(self, "_auto_start_game_var", None) and self._auto_start_game_var.get()):
            return False
        if time.monotonic() < getattr(self, "_overlay_crash_backoff_until", 0.0):
            return False
        if not self._game_running_fn():
            self._manual_stopped_game_pid = None
            return False
        if self._overlay_running_fn() or self._is_owned_overlay_alive():
            return False
        current_pid = find_running_game_pid() if self._game_running_fn is is_game_running else -1
        if current_pid is not None and self._manual_stopped_game_pid == current_pid:
            return False
        return self.start_overlay() is not None

    def _on_header_drag_start(self, event) -> None:
        try:
            win_origin = _get_win32_window_origin(self.window)
            if win_origin is not None:
                wx, wy = win_origin
            else:
                wx, wy = int(self.window.winfo_x()), int(self.window.winfo_y())
            self._drag_origin = (int(event.x_root) - wx, int(event.y_root) - wy)
            self._drag_last_pos = (wx, wy)
        except Exception:
            self._drag_origin = None
            self._drag_last_pos = None

    def _on_header_drag_move(self, event) -> None:
        origin = getattr(self, "_drag_origin", None)
        if origin is None:
            return
        try:
            nx = int(event.x_root) - origin[0]
            ny = int(event.y_root) - origin[1]
            if (nx, ny) == getattr(self, "_drag_last_pos", None):
                return
            self._drag_last_pos = (nx, ny)
            if not _move_win32_window_nosize(self.window, nx, ny):
                self.window.geometry(f"+{nx}+{ny}")
        except Exception:
            pass

    def _on_header_drag_end(self, _event=None) -> None:
        self._drag_origin = None
        self._drag_last_pos = None

    def _on_window_configure(self, event=None) -> None:
        """Schedule a clean Win32/Tk settle repaint after interactive window resizes.

        Pure moves (unchanged width/height) return immediately so dragging never
        incurs resize repaint work.
        """
        if self._closed or self._hidden_to_tray:
            return
        if event is not None and getattr(event, "widget", None) is not self.window:
            return
        try:
            w = int(getattr(event, "width", 0)) or int(self.window.winfo_width())
            h = int(getattr(event, "height", 0)) or int(self.window.winfo_height())
        except Exception:
            return
        if w <= 1 or h <= 1 or (w, h) == getattr(self, "_last_window_size", (0, 0)):
            return
        self._last_window_size = (w, h)
        self._last_resize_mono = time.monotonic()
        if getattr(self, "_flushing_repaint", False):
            self._repaint_pending = True
            return
        job = getattr(self, "_resize_repaint_job", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        try:
            self._resize_repaint_job = self.root.after(110, self._flush_window_repaint)
        except Exception:
            self._resize_repaint_job = None

    def _flush_window_repaint(self, *, force: bool = False) -> None:
        """Invalidate all Win32 TkChild descendants and drain pending Expose events.

        Drains only ``WINDOW_EVENTS | IDLE_EVENTS | DONT_WAIT`` via Tcl's
        ``dooneevent`` so timer callbacks (``after``) are never re-entered.
        """
        job = getattr(self, "_resize_repaint_job", None)
        self._resize_repaint_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        if self._closed or self._hidden_to_tray:
            return
        if getattr(self, "_flushing_repaint", False):
            self._repaint_pending = True
            return
        if not force and (time.monotonic() - getattr(self, "_last_resize_mono", 0.0)) < 0.095:
            try:
                self._resize_repaint_job = self.root.after(110, self._flush_window_repaint)
            except Exception:
                self._resize_repaint_job = None
            return
        self._flushing_repaint = True
        self._repaint_pending = False
        try:
            self.window.update_idletasks()
            if _redraw_win32_window_tree(self.window):
                tk_interp = getattr(self.root, "tk", None)
                dooneevent = getattr(tk_interp, "dooneevent", None)
                if callable(dooneevent):
                    import _tkinter

                    flags = _tkinter.WINDOW_EVENTS | _tkinter.IDLE_EVENTS | _tkinter.DONT_WAIT
                    for _ in range(512):
                        if not dooneevent(flags):
                            break
                else:
                    self.window.update_idletasks()
        except Exception:
            pass
        finally:
            self._flushing_repaint = False
        if getattr(self, "_repaint_pending", False) and not self._closed and not self._hidden_to_tray:
            self._repaint_pending = False
            try:
                self._resize_repaint_job = self.root.after(110, self._flush_window_repaint)
            except Exception:
                self._resize_repaint_job = None

    def _cancel_restore_repaint_jobs(self) -> None:
        jobs = list(getattr(self, "_restore_repaint_jobs", ()))
        self._restore_repaint_jobs = []
        for job in jobs:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _force_redraw_visible_surfaces(self) -> None:
        """Repaint mapped cards/controls cleanly in one pass with zero erase flash."""
        if self._closed or self._hidden_to_tray:
            return
        try:
            self.window.update_idletasks()
            for card in list(getattr(self, "_themed_cards", ())):
                try:
                    if card.winfo_exists() and card.winfo_ismapped() and card._bg_photo is None:
                        card._redraw(force=True, allow_pil=True)
                except Exception:
                    pass
            self._flush_window_repaint(force=True)
        except Exception:
            pass

    def _schedule_restore_repaint(self) -> None:
        """Run ONE coalesced post-restore repaint (no triple-flash RDW_ERASE storm)."""
        if self._closed or self._hidden_to_tray:
            return
        self._cancel_restore_repaint_jobs()
        try:
            job = self.root.after(20, self._run_restore_repaint_once)
            self._restore_repaint_jobs.append(job)
        except Exception:
            self._force_redraw_visible_surfaces()

    def _run_restore_repaint_once(self) -> None:
        self._restore_repaint_jobs = []
        self._force_redraw_visible_surfaces()

    def _on_window_map(self, event=None) -> None:
        """Ensure crisp repaint when restored from Taskbar minimize (deduped against show_window)."""
        if self._closed or self._hidden_to_tray:
            return
        if event is not None and getattr(event, "widget", None) is not self.window:
            return
        if time.monotonic() < getattr(self, "_suppress_map_until", 0.0):
            return
        try:
            if self.window.state() != "normal":
                return
        except Exception:
            pass
        try:
            _apply_win32_frameless_chrome(self.window, on_session_end=self.handle_windows_session_end)
            dwm_sig = (self._palette.is_dark, self._palette.window_border, self._palette.header_bg)
            if dwm_sig != getattr(self, "_last_dwm_palette_sig", None):
                _apply_win32_dark_titlebar(
                    self.window,
                    self._palette.is_dark,
                    self._palette.window_border,
                    caption_hex=self._palette.header_bg,
                )
                self._last_dwm_palette_sig = dwm_sig
            self._schedule_restore_repaint()
        except Exception:
            pass

    def minimize_window(self) -> None:
        """Minimize the frameless ManagerWindow cleanly to the Windows Taskbar."""
        try:
            self.window.iconify()
        except Exception:
            pass

    def toggle_overlay(self) -> bool:
        """Start overlay if stopped, or stop it if running (wired to System Tray)."""
        if self._overlay_running_fn():
            return self.stop_overlay()
        return self.start_overlay() is not None

    def open_updates_from_tray(self) -> None:
        """Bring manager to front on Settings -> Updates and trigger update check."""
        self._pending_update_popup_result = None
        self.show_window()
        try:
            self.notebook.select(self.tab_settings)
        except Exception:
            pass
        self.select_settings_section("updates")
        self.check_updates_async()

    def _handle_tray_command(self, command_id: int) -> None:
        if self.tray is not None:
            self.tray.handle_command(command_id)
            return
        dispatch_map: dict[int, Callable[[], Any]] = {
            CMD_OPEN_MANAGER: self.show_window,
            CMD_TOGGLE_OVERLAY: self.toggle_overlay,
            CMD_TOGGLE_THEME: self.toggle_theme,
            CMD_RESCAN_UID: self.trigger_uid_rescan,
            CMD_OPEN_DATA_FOLDER: self.open_data_folder,
            CMD_CHECK_UPDATES: self.open_updates_from_tray,
            CMD_EXIT_APP: self.exit_application,
        }
        cb = dispatch_map.get(command_id)
        if cb is not None:
            cb()

    def show_tray_popup(self, x: int, y: int) -> tuple[int, int, int, int]:
        """Open the custom dark/light rounded floating tray popup near ``(x, y)``."""
        from .tray import build_tray_menu_items

        attached = bool(self._game_running_fn())
        overlay_on = bool(self._overlay_running_fn())
        items = build_tray_menu_items(
            attached=attached,
            overlay_running=overlay_on,
            status_error=self._live_status_error,
            locale=self.language,
            version=APP_VERSION,
            update_available=self._has_newer_version(self._last_update_result),
        )
        return self._tray_popup.show(x, y, items=items, theme=self.theme)

    def _sync_overlay_toggle_button(self, overlay_on: bool) -> None:
        if not hasattr(self, "overlay_toggle_btn"):
            return
        state_sig = (bool(overlay_on), self.language, self._palette.is_dark)
        if state_sig == getattr(self, "_last_overlay_toggle_state", None):
            return
        self._last_overlay_toggle_state = state_sig
        try:
            self.overlay_toggle_btn.configure(
                text=self._t("controls.stop_overlay" if overlay_on else "controls.start_overlay"),
                command=self.stop_overlay if overlay_on else self.start_overlay,
                variant="danger" if overlay_on else "primary",
                lead_icon="stop" if overlay_on else "play",
                bold=True,
            )
        except Exception:
            pass

    def _refresh_detected_game_language(self) -> str | None:
        """Read-only sync of Overlay's runtime detected game language so Manager shares the same source of truth."""
        detected: str | None = None
        source: str | None = None
        if self.history_db_path.is_file():
            try:
                with OverlayHistory(self.history_db_path, read_only=True) as hist:
                    detected, source = hist.latest_detected_game_language()
            except (OSError, sqlite3.Error):
                detected, source = None, None
        norm = normalize_language(detected, default="") if detected else ""
        self._detected_game_language = norm or None
        self._detected_game_language_source = source if norm else None
        if hasattr(self, "_game_lang_hint_lbl"):
            base_hint = self._t("settings.game_language_hint")
            if self.game_language == GAME_LANGUAGE_AUTO and self._detected_game_language:
                info = get_locale_info(self._detected_game_language)
                hint_txt = f"{base_hint}  [{info.native_name}]"
            else:
                hint_txt = base_hint
            try:
                if self._game_lang_hint_lbl.cget("text") != hint_txt:
                    self._game_lang_hint_lbl.configure(text=hint_txt)
            except Exception:
                pass
        self.evaluate_detected_game_language_prompt(self._detected_game_language)
        return self._detected_game_language

    def _refresh_status_indicators(self) -> None:
        self._refresh_detected_game_language()
        attached = bool(self._game_running_fn())
        overlay_on = bool(self._overlay_running_fn())
        if attached:
            self._overlay_start_without_game = False
        if self._live_status_error:
            state_key = "error"
            dot_hex = self._palette.status_red_dot
            pill_text = self._t("status.live_error")
        elif attached and overlay_on:
            state_key = "connected"
            dot_hex = self._palette.status_green_dot
            pill_text = self._t("status.overlay_running")
        elif not attached and (overlay_on or self._overlay_start_without_game):
            # User started Overlay while PetitPlanet.exe is NOT open -> prominent red alert!
            state_key = "not_found"
            dot_hex = self._palette.status_red_dot
            pill_text = self._t("status.live_game_not_open")
        elif attached and not overlay_on:
            state_key = "waiting_overlay"
            dot_hex = self._palette.status_amber_dot
            pill_text = self._t("status.live_waiting_overlay")
        else:
            state_key = "not_found"
            dot_hex = self._palette.status_red_dot
            pill_text = self._t("status.live_not_found")
        self._live_status_state = state_key
        self._live_status_dot = dot_hex
        self._game_pill_var.set(pill_text)
        self._overlay_pill_var.set(self._t("status.overlay_running" if overlay_on else "status.overlay_stopped"))
        if hasattr(self, "live_status_pill"):
            self.live_status_pill.set_status(state_key, dot_hex, pill_text)
        self._sync_overlay_toggle_button(overlay_on)
        self._draw_account_pill()
        if self.tray is not None:
            has_upd = self._has_newer_version(self._last_update_result)
            self.tray.update_status(
                attached=attached,
                overlay_running=overlay_on,
                status_error=self._live_status_error,
                locale=self.language,
                update_available=has_upd,
                latest_version=(
                    self._last_update_result.latest_version
                    if (has_upd and self._last_update_result is not None)
                    else None
                ),
            )

    def _schedule_poll(self) -> None:
        if self._closed:
            return
        try:
            if self._guard is not None and self._guard.poll_wake_requested():
                self.show_window()
            self._check_overlay_process_health()
            self._sync_external_settings_from_disk(apply_ui=True)
            self._refresh_status_indicators()
            self._maybe_auto_stop_overlay_on_game_exit()
            self._maybe_auto_start_overlay_with_game()
            self._maybe_auto_refresh_history()
            self._maybe_auto_refresh_orders()
            self._poll_job = self.root.after(1500, self._schedule_poll)
        except Exception:
            pass

    def trim_memory_for_tray(self) -> dict[str, int]:
        """Release transient image & list caches while minimized to System Tray."""
        cleared = {
            "icon_photos": len(self._icon_photo_cache),
            "donate_qr_photos": len(self._donate_qr_photos),
            "sessions_cache": len(self._sessions_cache),
            "profiles_cache": len(self._profiles_cache),
        }
        self._close_donate_dialog()
        self._icon_photo_cache.clear()
        self._donate_qr_photos.clear()
        self._orders_icon_refs.clear()
        self._sessions_cache.clear()
        self._profiles_cache.clear()
        self._tray_memory_trimmed = True
        gc.collect()
        return cleared

    def hide_to_tray(self, *, notify: bool = True) -> None:
        self._flush_pending_settings_saves()
        self._hidden_to_tray = True
        self._hide_main_nav_tooltip()
        self._cancel_restore_repaint_jobs()
        self._cancel_all_smooth_scrolls()
        job = getattr(self, "_resize_repaint_job", None)
        self._resize_repaint_job = None
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._tray_popup.close()
        try:
            self.window.withdraw()
        except Exception:
            pass
        if notify and self.tray is not None and hasattr(self.tray, "show_balloon"):
            try:
                self.tray.show_balloon(
                    self._t("app.name"),
                    self._t("tray.minimized_notice"),
                )
            except Exception:
                pass
        self.trim_memory_for_tray()

    def _read_manager_preference(self, key: str) -> bool:
        """Read a small Manager-only preference without changing game data."""
        try:
            raw = json.loads(self._manager_preferences_path.read_text(encoding="utf-8"))
            return bool(raw.get(key, False)) if isinstance(raw, dict) else False
        except (OSError, ValueError, TypeError) as exc:
            if isinstance(exc, (ValueError, TypeError, json.JSONDecodeError)) and self._manager_preferences_path.is_file():
                from .overlay_settings import preserve_corrupt_json

                preserve_corrupt_json(self._manager_preferences_path)
            return False

    def _write_manager_preference(self, key: str, value: bool) -> None:
        """Persist a Manager UI preference in the portable data directory."""
        try:
            current: dict[str, object] = {}
            if self._manager_preferences_path.is_file():
                raw = json.loads(self._manager_preferences_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    current.update(raw)
            current[key] = bool(value)
            self._manager_preferences_path.write_text(
                json.dumps(current, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except (OSError, TypeError, ValueError):
            _LOG.warning("Could not persist Manager preference %s", key)

    def _close_close_confirm_dialog(self) -> None:
        dlg = getattr(self, "_close_confirm_dialog", None)
        self._close_confirm_dialog = None
        if dlg is not None:
            try:
                if dlg.winfo_exists():
                    dlg.grab_release()
                    dlg.destroy()
            except Exception:
                pass

    def _finish_close_choice(self, choice: str, remember: bool = False) -> None:
        self._close_behavior_var.set(choice)
        self._on_behavior_changed(remember=remember)
        self._close_close_confirm_dialog()
        if choice == "tray":
            self.hide_to_tray()
        else:
            self.exit_application()

    def _open_close_confirm_dialog(self) -> None:
        """Ask whether X should hide Manager or stop the complete PEP HUD runtime."""
        self._close_close_confirm_dialog()
        tk = self._tk
        p = self._palette
        dlg = tk.Toplevel(self.window)
        self._close_confirm_dialog = dlg
        dlg.withdraw()
        dlg.title(self._t("settings.close_confirm_title"))
        dlg.configure(bg=p.window_bg)
        dlg.resizable(False, False)
        dlg.transient(self.window)
        dlg.protocol("WM_DELETE_WINDOW", self._close_close_confirm_dialog)
        try:
            if self._branding_ico is not None and self._branding_ico.is_file():
                dlg.iconbitmap(default=str(self._branding_ico))
        except Exception:
            pass

        outer = tk.Frame(dlg, bg=p.window_bg, bd=0, highlightthickness=0)
        outer.pack(fill="both", expand=True, padx=20, pady=18)
        tk.Label(
            outer,
            text=self._t("settings.close_confirm_title"),
            bg=p.window_bg,
            fg=p.fg,
            font=(p.font_family, 13, "bold"),
            anchor="w",
        ).pack(anchor="w")
        tk.Label(
            outer,
            text=self._t("settings.close_confirm_body"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 10),
            anchor="w",
        ).pack(anchor="w", pady=(6, 12))

        remember_var = tk.BooleanVar(value=False)
        rem_row = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        rem_row.pack(anchor="w", pady=(0, 14))
        rem_sz = 18
        rem_chk = tk.Canvas(
            rem_row,
            width=rem_sz,
            height=rem_sz,
            bg=p.window_bg,
            bd=0,
            highlightthickness=0,
            takefocus=1,
            cursor="hand2",
        )
        rem_chk.pack(side="left", padx=(0, 8))
        rem_state: dict[str, Any] = {"hovered": False, "photo": None}

        def _rem_rgba(hx: str) -> tuple[int, int, int, int]:
            s = str(hx or "").strip().lstrip("#")
            if len(s) == 6:
                return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16), 255)
            return (245, 196, 81, 255)

        def _redraw_rem(*_args) -> None:
            if not rem_chk.winfo_exists():
                return
            checked = bool(remember_var.get())
            hov = bool(rem_state["hovered"])
            fill_hx = (p.accent_gold_hover if hov else p.accent_gold) if checked else (p.card_hover if hov else p.input_bg)
            bdr_hx = fill_hx if checked else (p.input_focus if hov else p.input_border)
            rem_chk.delete("all")
            try:
                from PIL import Image, ImageDraw, ImageTk

                sc = 4
                w = h = rem_sz * sc
                im = Image.new("RGBA", (w, h), _rem_rgba(p.window_bg))
                dr = ImageDraw.Draw(im)
                dr.rounded_rectangle(
                    (sc, sc, w - sc - 1, h - sc - 1),
                    radius=4 * sc,
                    fill=_rem_rgba(fill_hx),
                    outline=_rem_rgba(bdr_hx),
                    width=max(2, round(1.5 * sc)),
                )
                if checked:
                    dr.line(
                        [(round(0.24 * w), round(0.52 * h)), (round(0.43 * w), round(0.70 * h)), (round(0.76 * w), round(0.32 * h))],
                        fill=_rem_rgba(p.accent_gold_fg),
                        width=max(3, round(2.2 * sc)),
                        joint="curve",
                    )
                resamp = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
                ph = ImageTk.PhotoImage(im.resize((rem_sz, rem_sz), resamp), master=rem_chk)
                rem_state["photo"] = ph
                rem_chk.create_image(0, 0, anchor="nw", image=ph)
            except Exception:
                rem_chk.create_rectangle(2, 2, rem_sz - 2, rem_sz - 2, fill=fill_hx, outline=bdr_hx, width=1.5)
                if checked:
                    rem_chk.create_line(4, 9, 8, 13, 14, 5, fill=p.accent_gold_fg, width=2.0)

        def _toggle_rem(_e=None):
            remember_var.set(not bool(remember_var.get()))
            _redraw_rem()
            return "break"

        rem_chk.bind("<Button-1>", _toggle_rem)
        rem_chk.bind("<space>", _toggle_rem)
        rem_chk.bind("<Return>", _toggle_rem)
        rem_chk.bind("<Enter>", lambda _e: (rem_state.__setitem__("hovered", True), _redraw_rem()))
        rem_chk.bind("<Leave>", lambda _e: (rem_state.__setitem__("hovered", False), _redraw_rem()))
        rem_lbl = tk.Label(
            rem_row,
            text=self._t("settings.close_confirm_remember"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
            anchor="w",
            cursor="hand2",
        )
        rem_lbl.pack(side="left")
        rem_lbl.bind("<Button-1>", _toggle_rem)
        _redraw_rem()

        footer = tk.Frame(outer, bg=p.window_bg, bd=0, highlightthickness=0)
        footer.pack(fill="x")
        cancel_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.close_confirm_cancel"),
            command=self._close_close_confirm_dialog,
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=36,
            min_width=90,
            padx=14,
        )
        cancel_btn.pack(side="left")
        exit_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.close_exit"),
            command=lambda: self._finish_close_choice("exit", bool(remember_var.get())),
            palette=p,
            variant="secondary",
            parent_bg=p.window_bg,
            height=36,
            min_width=150,
            padx=14,
        )
        exit_btn.pack(side="right", padx=(8, 0))
        tray_btn = self._ui["CozyCapsuleButton"](
            footer,
            text=self._t("settings.close_to_tray"),
            command=lambda: self._finish_close_choice("tray", bool(remember_var.get())),
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=36,
            min_width=170,
            padx=14,
        )
        tray_btn.pack(side="right")
        dlg.bind("<Escape>", lambda _e: self._close_close_confirm_dialog())
        self._present_modal_dialog(
            dlg,
            min_width=500,
            min_height=220,
            pad_w=12,
            pad_h=8,
            hide_minmax=True,
            modal=True,
        )

    def show_window(self) -> None:
        self._hidden_to_tray = False
        self._tray_popup.close()
        if getattr(self, "_tray_memory_trimmed", False):
            self._tray_memory_trimmed = False
            try:
                self.refresh_profiles()
                self.refresh_history()
                self.refresh_orders(reload_disk=True)
            except Exception:
                pass
        if getattr(self, "_onboarding_deferred", False):
            self._maybe_run_deferred_onboarding()
        if self._closed:
            return
        try:
            # Suppress duplicate <Map> storm triggered immediately by deiconify()
            self._suppress_map_until = time.monotonic() + 0.35
            self.window.deiconify()
            self.window.state("normal")
            _apply_win32_frameless_chrome(self.window, on_session_end=self.handle_windows_session_end)
            dwm_sig = (self._palette.is_dark, self._palette.window_border, self._palette.header_bg)
            if dwm_sig != getattr(self, "_last_dwm_palette_sig", None):
                _apply_win32_dark_titlebar(
                    self.window,
                    self._palette.is_dark,
                    self._palette.window_border,
                    caption_hex=self._palette.header_bg,
                )
                self._last_dwm_palette_sig = dwm_sig
            self.window.lift()
            self.window.focus_force()
            self._schedule_restore_repaint()
        except Exception:
            pass
        if not self._closed and getattr(self, "_pending_crash_record", None) is not None:
            self._schedule_pending_crash_prompt()
        pending_inst = getattr(self, "_pending_install_confirm_result", None)
        if not self._closed and pending_inst is not None and self._has_ready_staged_update():
            def _show_deferred_install_confirm(r=pending_inst) -> None:
                if self._closed or not self._has_ready_staged_update():
                    self._pending_install_confirm_result = None
                    return
                if self._is_manager_visible_for_popup():
                    self._pending_install_confirm_result = None
                    self._open_update_confirm_dialog(r, show=True)

            try:
                self.window.after(200, _show_deferred_install_confirm)
            except Exception:
                pass
        pending_upd = getattr(self, "_pending_update_popup_result", None)
        if not self._closed and self._has_newer_version(pending_upd) and not self._is_auto_update_popup_suppressed():
            ver_key = str(pending_upd.latest_version or "").strip().lstrip("vV")
            if (
                ver_key
                and ver_key not in self._dismissed_update_popup_versions
                and ver_key not in self._shown_update_popup_versions
            ):
                def _show_deferred_update_popup(r=pending_upd, vk=ver_key) -> None:
                    if self._closed or self._is_auto_update_popup_suppressed():
                        return
                    if vk in self._dismissed_update_popup_versions or vk in self._shown_update_popup_versions:
                        self._pending_update_popup_result = None
                        return
                    if self._is_manager_visible_for_popup():
                        self._pending_update_popup_result = None
                        self.open_update_available_dialog(r, show=True)

                try:
                    self.window.after(180, _show_deferred_update_popup)
                except Exception:
                    pass
            else:
                self._pending_update_popup_result = None

    def handle_close_button(self) -> None:
        """Show the close choice once, then honor the remembered action."""
        self._flush_pending_settings_saves()
        if getattr(self, "_close_choice_remembered", False):
            if self.close_to_tray:
                self.hide_to_tray()
            else:
                self.exit_application()
            return
        self._open_close_confirm_dialog()

    def handle_windows_session_end(self) -> None:
        """Persist clean-exit sentinel synchronously on OS shutdown/logoff/restart (WM_QUERYENDSESSION/WM_ENDSESSION)."""
        try:
            self._flush_pending_settings_saves()
        except Exception:
            pass
        try:
            mark_clean_exit(self.data_dir, component="manager")
            self._clean_exit_recorded = True
        except OSError:
            pass
        try:
            disable_crash_faulthandler(clean_exit=True)
        except Exception:
            pass
        try:
            close_manager_error_logging(self.data_dir)
        except Exception:
            pass

    def exit_application(
        self,
        *,
        stop_running_overlay: bool = True,
        cleanup_staged_update: bool = True,
    ) -> None:
        """Cleanly shut down overlay, System Tray, single-instance guard, and Tk window."""
        if self._closed:
            return
        try:
            self._flush_pending_settings_saves()
        except Exception:
            pass
        self._closed = True
        if self._update_cancel_event is not None:
            self._update_cancel_event.set()
            self._update_cancel_event = None
        if self._lang_pack_dl_cancel_event is not None:
            self._lang_pack_dl_cancel_event.set()
            self._lang_pack_dl_cancel_event = None
        self._cancel_hotkey_recording()
        if self._hotkey_manager is not None:
            try:
                self._hotkey_manager.stop()
            except Exception:
                pass
            self._hotkey_manager = None
        self._close_update_confirm_dialog()
        self._close_update_available_dialog()
        self._close_changelog_dialog()
        if cleanup_staged_update:
            self._cleanup_staged_update()
        self._close_donate_dialog()
        self._close_report_issue_dialog()
        self._close_feedback_dialog()
        self._close_orders_form_dialog()
        self._hide_main_nav_tooltip()
        self._tray_popup.close()
        self._cancel_restore_repaint_jobs()
        self._cancel_all_smooth_scrolls()
        for seq, attr in (
            ("<MouseWheel>", "_global_wheel_bind_id"),
            ("<Button-4>", "_global_b4_bind_id"),
            ("<Button-5>", "_global_b5_bind_id"),
        ):
            bid = getattr(self, attr, None)
            if bid:
                try:
                    self.window.unbind_all(seq)
                except Exception:
                    pass
                setattr(self, attr, None)
        for attr in ("_poll_job", "_queue_job", "_startup_update_job", "_crash_prompt_job", "_kpi_reflow_job", "_resize_repaint_job", "_status_bar_clear_job"):
            job = getattr(self, attr, None)
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._overlay_stop_requested = True
        overlay_was_running = bool(self._overlay_running_fn() or self._is_owned_overlay_alive())
        stopped_game_pid: int | None = None
        if stop_running_overlay and overlay_was_running and self._game_running_fn is is_game_running:
            stopped_game_pid = find_running_game_pid()
        if stop_running_overlay:
            self._terminate_owned_overlay(timeout=3.5)
            self._overlay_job.close()
            if overlay_was_running and self.history_db_path.is_file():
                try:
                    with OverlayHistory(self.history_db_path) as hist:
                        if hasattr(hist, "finish_manual_stop_fallback"):
                            hist.finish_manual_stop_fallback(active_pid=stopped_game_pid)
                except (OSError, sqlite3.Error) as exc:
                    _LOG.debug("finish_manual_stop_fallback on exit skipped: %s", exc)
        if hasattr(self, "order_manager") and not overlay_was_running:
            try:
                self._sync_orders_from_disk_if_changed()
                self.order_manager.suspend_for_shutdown()
            except Exception:
                pass
        if self.tray is not None:
            try:
                self.tray.stop()
            except Exception:
                pass
            self.tray = None
        if self._guard is not None:
            self._guard.release()
        _destroy_win32_hicons(getattr(self, "_win32_hicons", ()))
        self._win32_hicons = []
        _uninstall_win32_frameless_chrome(self.window)
        atexit_cb = getattr(self, "_atexit_clean_exit_cb", None)
        if callable(atexit_cb):
            try:
                atexit.unregister(atexit_cb)
            except Exception:
                pass
            self._atexit_clean_exit_cb = None
        try:
            mark_clean_exit(self.data_dir, component="manager")
            self._clean_exit_recorded = True
        except OSError:
            pass
        close_manager_error_logging(self.data_dir)
        disable_crash_faulthandler(clean_exit=True)
        try:
            if self._owns_root:
                self.root.destroy()
            else:
                self.window.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pep-hud",
        description=f"PEP HUD v{APP_VERSION} — Pure-Native Petit Planet Management Window & System Tray",
    )
    parser.add_argument("--data-dir", type=Path, help="override portable data directory")
    parser.add_argument("--edition", choices=("unified", "latin", "cjk"), default=None, help="release edition badge (unified, latin, or cjk)")
    parser.add_argument("--minimized", action="store_true", help="start minimized to System Tray")
    parser.add_argument("--no-tray", action="store_true", help="disable Win32 System Tray icon")
    return parser


def main(argv: list[str] | None = None) -> int:
    set_windows_app_user_model_id()
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    guard = SingleInstanceGuard()
    if not guard.acquire():
        guard.signal_existing()
        return 0
    try:
        app = PepHudManagerWindow(
            data_dir=args.data_dir,
            edition=args.edition,
            enable_tray=not args.no_tray,
            single_instance_guard=guard,
            start_minimized=args.minimized,
            auto_check_on_startup=True,
        )
        install_crash_hooks(
            app.data_dir,
            component="manager",
            app_root=app.app_root,
            started_monotonic=app._started_mono,
            on_crash_callback=lambda rec: app._dispatch_to_ui(lambda r=rec: app._trigger_auto_crash_report(r)),
        )
        app.run()
        return 0
    finally:
        guard.release()


__all__ = [
    "APP_USER_MODEL_ID",
    "DONATE_URL",
    "GITHUB_ISSUES_URL",
    "GITHUB_RELEASES_URL",
    "GITHUB_REPO_URL",
    "HISTORY_ITEM_GROUP_KEYS",
    "PepHudManagerWindow",
    "SessionSummaryRow",
    "SingleInstanceGuard",
    "build_parser",
    "default_startup_command",
    "filter_and_sort_session_items",
    "get_start_with_windows",
    "load_session_summaries",
    "localize_item_group",
    "localize_item_tier",
    "main",
    "normalize_item_group_key",
    "relocate_data_folder",
    "set_start_with_windows",
    "set_windows_app_user_model_id",
]


if __name__ == "__main__":
    raise SystemExit(main())
