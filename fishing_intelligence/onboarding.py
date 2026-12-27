# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""First-run onboarding state, safe non-admin shortcut creation, and native wizard.

Guarantees:
- Persists completion atomically inside the active portable data directory.
- Shows at most once per portable data directory unless explicitly reset via
  :func:`reset_onboarding_state`.
- Never requires administrator elevation to create a launch shortcut.
- Shortcut creation failures are caught, redacted, localized, and never block
  normal app startup.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
import inspect
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
from typing import Any, Callable, Final, Mapping

from .app_paths import ONBOARDING_STATE_NAME
from .error_log import redact_log_text
from .i18n import (
    DEFAULT_LANGUAGE,
    LocaleInfo,
    get_active_edition,
    get_locale_info,
    list_selectable_locales,
    normalize_edition,
    normalize_language,
    t,
)
from .lang_packs import (
    DownloadProgress,
    LanguagePackCancelledError,
    LanguagePackChecksumError,
    LanguagePackError,
    format_download_progress_meta,
    format_pack_size,
    get_language_pack_status,
    install_language_pack,
    is_language_installed,
    load_manifest,
)

ONBOARDING_SCHEMA_VERSION: Final[int] = 1
SHORTCUT_NAME: Final[str] = "PEP HUD.lnk"
_CSIDL_DESKTOPDIRECTORY: Final[int] = 0x0010


@dataclass(frozen=True, slots=True)
class OnboardingState:
    """Persisted per-portable-data-directory first-run onboarding state."""

    version: int = ONBOARDING_SCHEMA_VERSION
    completed: bool = False
    completed_at_utc: str | None = None
    language: str | None = None
    shortcut_requested: bool = False
    shortcut_created: bool = False
    shortcut_path: str | None = None
    shortcut_error: str | None = None
    auto_start_overlay_with_game: bool = False

    def to_mapping(self) -> dict[str, Any]:
        return {
            "version": ONBOARDING_SCHEMA_VERSION,
            "completed": bool(self.completed),
            "completed_at_utc": self.completed_at_utc,
            "language": self.language,
            "shortcut_requested": bool(self.shortcut_requested),
            "shortcut_created": bool(self.shortcut_created),
            "shortcut_path": self.shortcut_path,
            "shortcut_error": redact_log_text(self.shortcut_error) if self.shortcut_error else None,
            "auto_start_overlay_with_game": bool(self.auto_start_overlay_with_game),
        }

    @classmethod
    def from_mapping(cls, raw: object) -> "OnboardingState":
        if not isinstance(raw, Mapping):
            return cls()
        ver = raw.get("version")
        if isinstance(ver, bool) or not isinstance(ver, int) or ver != ONBOARDING_SCHEMA_VERSION:
            return cls()
        lang_raw = raw.get("language")
        lang = normalize_language(lang_raw, default="") if isinstance(lang_raw, str) and lang_raw.strip() else None
        completed_at = raw.get("completed_at_utc")
        shortcut_path = raw.get("shortcut_path")
        shortcut_err = raw.get("shortcut_error")
        return cls(
            version=ONBOARDING_SCHEMA_VERSION,
            completed=raw.get("completed") is True,
            completed_at_utc=str(completed_at) if isinstance(completed_at, str) and completed_at.strip() else None,
            language=lang or None,
            shortcut_requested=raw.get("shortcut_requested") is True,
            shortcut_created=raw.get("shortcut_created") is True,
            shortcut_path=str(shortcut_path) if isinstance(shortcut_path, str) and shortcut_path.strip() else None,
            shortcut_error=redact_log_text(str(shortcut_err)) if isinstance(shortcut_err, str) and shortcut_err.strip() else None,
            auto_start_overlay_with_game=raw.get("auto_start_overlay_with_game") is True,
        )


@dataclass(frozen=True, slots=True)
class ShortcutResult:
    """Outcome of attempting to create a non-admin Desktop launch shortcut."""

    ok: bool
    path: Path | None = None
    error: str | None = None


def onboarding_state_path(data_dir: Path) -> Path:
    """Return ``<data_dir>/onboarding-state.json``."""
    return Path(data_dir).resolve() / ONBOARDING_STATE_NAME


def _atomic_write_json(target: Path, payload: Mapping[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_onboarding_state(data_dir: Path) -> OnboardingState:
    """Load onboarding state safely; returns incomplete default if missing or unreadable."""
    path = onboarding_state_path(data_dir)
    if not path.is_file():
        return OnboardingState()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return OnboardingState()
    return OnboardingState.from_mapping(raw)


def should_show_onboarding(data_dir: Path) -> bool:
    """Return True iff onboarding has not been completed for ``data_dir``."""
    return not load_onboarding_state(data_dir).completed


def save_onboarding_state(data_dir: Path, state: OnboardingState) -> OnboardingState:
    """Atomically write ``state`` to ``<data_dir>/onboarding-state.json``."""
    target = onboarding_state_path(data_dir)
    _atomic_write_json(target, state.to_mapping())
    return state


def complete_onboarding(
    data_dir: Path,
    *,
    language: str,
    shortcut_requested: bool = False,
    shortcut_created: bool = False,
    shortcut_path: str | None = None,
    shortcut_error: str | None = None,
    auto_start_overlay_with_game: bool = False,
) -> OnboardingState:
    """Persist onboarding completion atomically in the active portable data directory."""
    normalized_lang = normalize_language(language, default=DEFAULT_LANGUAGE)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    safe_error = redact_log_text(shortcut_error) if shortcut_error else None
    state = OnboardingState(
        version=ONBOARDING_SCHEMA_VERSION,
        completed=True,
        completed_at_utc=stamp,
        language=normalized_lang,
        shortcut_requested=bool(shortcut_requested),
        shortcut_created=bool(shortcut_created),
        shortcut_path=str(shortcut_path) if shortcut_path else None,
        shortcut_error=safe_error,
        auto_start_overlay_with_game=bool(auto_start_overlay_with_game),
    )
    return save_onboarding_state(data_dir, state)


def reset_onboarding_state(data_dir: Path) -> bool:
    """Explicit diagnostic/reset path that clears the completion marker for ``data_dir``."""
    target = onboarding_state_path(data_dir)
    if not target.exists():
        return False
    base = Path(data_dir).resolve()
    resolved = target.resolve()
    if not resolved.is_relative_to(base) or resolved == base:
        raise ValueError("Onboarding state path escapes portable data directory.")
    if target.is_symlink():
        target.unlink()
        return True
    target.unlink()
    return True


def default_desktop_dir() -> Path:
    """Resolve the current user's Desktop folder without admin elevation."""
    if sys.platform == "win32":
        try:
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            if shell32.SHGetFolderPathW(None, _CSIDL_DESKTOPDIRECTORY, None, 0, buf) == 0 and buf.value:
                return Path(buf.value)
        except Exception:
            pass
    return Path.home() / "Desktop"


def default_shortcut_target(app_root: Path | None = None) -> tuple[str, str, str, str | None]:
    """Return ``(target_path, arguments, working_dir, icon_path)`` for launching PEP HUD."""
    root = Path(app_root).resolve() if app_root is not None else Path(__file__).resolve().parent.parent
    if getattr(sys, "frozen", False):
        exe_path = Path(sys.executable).resolve()
        icon_candidate = root / "assets" / "branding" / "pep-hud.ico"
        icon_str = str(icon_candidate) if icon_candidate.is_file() else str(exe_path)
        return str(exe_path), "", str(exe_path.parent), icon_str

    py_exe = Path(sys.executable).resolve()
    pythonw = py_exe.with_name("pythonw.exe")
    target = pythonw if pythonw.is_file() else py_exe
    args = "-X utf8 -m fishing_intelligence.app_main"
    icon_candidate = root / "assets" / "branding" / "pep-hud.ico"
    icon_str = str(icon_candidate) if icon_candidate.is_file() else None
    return str(target), args, str(root), icon_str


def _windows_create_shortcut_via_shell(
    lnk_path: Path,
    target_path: str,
    arguments: str,
    working_dir: str,
    icon_path: str | None,
) -> Path:
    """Create a per-user ``.lnk`` file using WScript.Shell via env-passed PowerShell args."""
    if sys.platform != "win32":
        raise OSError("Windows shortcut creation is only supported on Windows.")
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "$ws = New-Object -ComObject WScript.Shell; "
        "$sc = $ws.CreateShortcut($env:PEP_HUD_LNK_PATH); "
        "$sc.TargetPath = $env:PEP_HUD_LNK_TARGET; "
        "if ($env:PEP_HUD_LNK_ARGS) { $sc.Arguments = $env:PEP_HUD_LNK_ARGS }; "
        "if ($env:PEP_HUD_LNK_WORKDIR) { $sc.WorkingDirectory = $env:PEP_HUD_LNK_WORKDIR }; "
        "if ($env:PEP_HUD_LNK_ICON) { $sc.IconLocation = $env:PEP_HUD_LNK_ICON }; "
        "$sc.Description = 'PEP HUD'; "
        "$sc.Save();"
    )
    env = os.environ.copy()
    env["PEP_HUD_LNK_PATH"] = str(lnk_path)
    env["PEP_HUD_LNK_TARGET"] = str(target_path)
    env["PEP_HUD_LNK_ARGS"] = str(arguments)
    env["PEP_HUD_LNK_WORKDIR"] = str(working_dir)
    env["PEP_HUD_LNK_ICON"] = str(icon_path or "")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        creationflags=creationflags,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip()
        raise OSError(detail)
    if not lnk_path.is_file():
        raise OSError("Shortcut file was not created.")
    return lnk_path


def create_launch_shortcut(
    *,
    desktop_dir: Path | None = None,
    app_root: Path | None = None,
    name: str = SHORTCUT_NAME,
    shortcut_backend: Callable[[Path, str, str, str, str | None], Path] | None = None,
) -> ShortcutResult:
    """Create a per-user launch shortcut without admin elevation; never raises."""
    safe_name = Path(name).name
    if not safe_name.casefold().endswith(".lnk"):
        safe_name = f"{safe_name}.lnk"
    try:
        folder = Path(desktop_dir).expanduser() if desktop_dir is not None else default_desktop_dir()
        lnk_path = folder / safe_name
        target_path, arguments, working_dir, icon_path = default_shortcut_target(app_root=app_root)
        backend = shortcut_backend or _windows_create_shortcut_via_shell
        created_path = backend(lnk_path, target_path, arguments, working_dir, icon_path)
        return ShortcutResult(ok=True, path=Path(created_path), error=None)
    except Exception as exc:
        return ShortcutResult(ok=False, path=None, error=redact_log_text(str(exc)) or type(exc).__name__)


class OnboardingWizardDialog:
    """Pure-native Tk modal first-run setup screen for PEP HUD.

    Lets the user select app language and whether to create a non-admin Desktop
    launch shortcut before entering ManagerWindow.
    """

    def __init__(
        self,
        parent,
        *,
        data_dir: Path,
        app_root: Path | None = None,
        initial_language: str = DEFAULT_LANGUAGE,
        edition_filter: str | None = None,
        palette: Any,
        ui_primitives: Mapping[str, Any],
        shortcut_creator: Callable[..., ShortcutResult] | None = None,
        logo_photo: Any = None,
        ico_path: Path | None = None,
        logo_path: Path | None = None,
        on_shortcut_error: Callable[[str, str], None] | None = None,
        initial_auto_start_with_game: bool = True,
        lang_pack_manifest: Mapping[str, Any] | None = None,
        lang_pack_installer: Callable[..., Any] | None = None,
    ) -> None:
        import tkinter as tk
        from tkinter import font as tkfont, messagebox

        self._tk = tk
        self._messagebox = messagebox
        self._data_dir = Path(data_dir).resolve()
        self._app_root = Path(app_root).resolve() if app_root is not None else None
        self._palette = palette
        self._ui = ui_primitives
        self._shortcut_creator = shortcut_creator or create_launch_shortcut
        self._logo_photo = logo_photo
        self._ico_path = Path(ico_path).resolve() if ico_path is not None else None
        self._logo_path = Path(logo_path).resolve() if logo_path is not None else None
        if self._ico_path is None or self._logo_path is None:
            try:
                from .assets import resolve_asset_root, resolve_branding_icon, resolve_branding_logo

                asset_root = resolve_asset_root()
                if self._ico_path is None:
                    self._ico_path = resolve_branding_icon(asset_root)
                if self._logo_path is None:
                    self._logo_path = resolve_branding_logo(asset_root)
            except Exception:
                pass
        self._win32_hicons: list[int] = []
        self._window_icon_photo: Any = None
        self._on_shortcut_error = on_shortcut_error
        self._language = normalize_language(initial_language, default=DEFAULT_LANGUAGE)
        self._edition_filter = (
            normalize_edition(edition_filter)
            if edition_filter is not None
            else get_active_edition()
        )
        self._lang_pack_manifest: dict[str, Any] = (
            dict(lang_pack_manifest)
            if lang_pack_manifest is not None
            else load_manifest(app_root=self._app_root, data_dir=self._data_dir)
        )
        self._lang_pack_installer = lang_pack_installer or install_language_pack
        self._dl_in_progress = False
        self._dl_cancel_event: threading.Event | None = None
        self._dl_target_code: str | None = None
        self._dl_retry_code: str | None = None
        self._dl_ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._dl_queue_job: str | None = None
        self.result: OnboardingState | None = None
        self._finalized = False
        self._status_packed = False

        self.dialog = tk.Toplevel(parent)
        self.dialog.withdraw()
        self.dialog.title("PEP HUD")
        self.dialog.configure(bg=palette.window_bg)
        self.dialog.resizable(False, False)
        self.dialog.protocol("WM_DELETE_WINDOW", self._on_close)
        if parent is not None:
            try:
                if parent.state() != "withdrawn":
                    self.dialog.transient(parent)
            except (tk.TclError, AttributeError):
                pass

        try:
            avail_families = set(tkfont.families(self.dialog))
        except Exception:
            avail_families = set()
        self._semibold_family = "Segoe UI Semibold" if "Segoe UI Semibold" in avail_families else None

        self._lang_display_to_info: dict[str, LocaleInfo] = {}
        self._lang_code_to_display: dict[str, str] = {}
        self._lang_display_to_code: dict[str, str] = {}
        self._lang_option_dimmed: dict[str, bool] = {}
        self._lang_option_hints: dict[str, str] = {}
        selectable = list(list_selectable_locales(edition=self._edition_filter))
        if self._edition_filter is None and not any(item.code == self._language for item in selectable):
            selectable.insert(0, get_locale_info(self._language))
        for info in selectable:
            disp = info.native_name
            self._lang_display_to_info[disp] = info
            self._lang_code_to_display[info.code] = disp
            self._lang_display_to_code[disp] = info.code
        self._refresh_lang_dropdown_state(update_widget=False)

        self._lang_var = tk.StringVar(
            value=self._lang_code_to_display.get(self._language, next(iter(self._lang_display_to_info))),
        )
        self._shortcut_var = tk.BooleanVar(value=True)
        self._auto_start_game_var = tk.BooleanVar(value=bool(initial_auto_start_with_game))
        self._status_var = tk.StringVar(value="")
        self._dl_status_var = tk.StringVar(value="")
        self._dl_meta_var = tk.StringVar(value="")
        self._dl_error_var = tk.StringVar(value="")

        self._build()
        self._center(parent)
        self._apply_window_chrome()
        try:
            from .manager_window import _lift_all_rounded_cards, _redraw_win32_window_tree

            self.dialog.update_idletasks()
            _lift_all_rounded_cards(self.dialog, redraw_cards=True)
            self.dialog.deiconify()
            self.dialog.update_idletasks()
            self._apply_window_chrome()
            _lift_all_rounded_cards(self.dialog, redraw_cards=True)
            _redraw_win32_window_tree(self.dialog, erase=True)
            self.dialog.after(65, lambda: _lift_all_rounded_cards(self.dialog, redraw_cards=False))
            self.dialog.lift()
        except Exception:
            try:
                self.dialog.deiconify()
                self.dialog.lift()
            except Exception:
                pass
        try:
            self.dialog.attributes("-topmost", True)
            self.dialog.update_idletasks()
            self.dialog.attributes("-topmost", False)
        except Exception:
            pass
        try:
            self.dialog.grab_set()
        except Exception:
            pass
        try:
            self.dialog.focus_force()
        except Exception:
            pass

    def _semibold_font(self, size: int) -> tuple[Any, ...]:
        if self._semibold_family:
            return (self._semibold_family, size)
        return (self._palette.font_family, size, "bold")

    def _apply_window_chrome(self) -> None:
        """Apply Logo A1 icons, dark espresso DWM titlebar/border, and fixed dialog chrome."""
        try:
            from .manager_window import (
                _apply_win32_dark_titlebar,
                _apply_win32_dialog_chrome,
                _apply_win32_window_icons,
                _destroy_win32_hicons,
            )

            _apply_win32_dialog_chrome(self.dialog, hide_minmax=True)
            _apply_win32_dark_titlebar(
                self.dialog,
                bool(self._palette.is_dark),
                self._palette.window_border,
                caption_hex=self._palette.header_bg,
                text_hex=self._palette.fg,
            )
            old_handles = list(self._win32_hicons)
            h_big, h_small, photo = _apply_win32_window_icons(
                self.dialog,
                self._ico_path,
                self._logo_path,
            )
            self._win32_hicons = [h for h in (h_big, h_small) if h]
            if photo is not None:
                self._window_icon_photo = photo
            if old_handles:
                _destroy_win32_hicons(old_handles)
        except Exception:
            pass

    def _t(self, key: str, **kwargs: object) -> str:
        return t(key, self._language, **kwargs)

    def _build(self) -> None:
        tk = self._tk
        p = self._palette
        outer = tk.Frame(self.dialog, bg=p.window_bg, padx=24, pady=20)
        outer.pack(fill="both", expand=True)

        header = tk.Frame(outer, bg=p.window_bg)
        header.pack(fill="x", pady=(0, 16))
        if self._logo_photo is not None:
            logo_lbl = tk.Label(header, image=self._logo_photo, bg=p.window_bg, bd=0)
            logo_lbl.image = self._logo_photo
            logo_lbl.pack(side="left", padx=(0, 14), anchor="center")
        title_col = tk.Frame(header, bg=p.window_bg)
        title_col.pack(side="left", fill="x", expand=True)
        self._title_lbl = tk.Label(
            title_col,
            text=self._t("onboarding.title"),
            bg=p.window_bg,
            fg=p.fg,
            font=self._semibold_font(14),
            anchor="w",
        )
        self._title_lbl.pack(anchor="w")
        self._subtitle_lbl = tk.Label(
            title_col,
            text=self._t("onboarding.subtitle"),
            bg=p.window_bg,
            fg=p.fg_secondary,
            font=(p.font_family, 9),
            wraplength=390,
            justify="left",
            anchor="w",
        )
        self._subtitle_lbl.pack(anchor="w", pady=(3, 0))

        card = self._ui["RoundedCard"](outer, palette=p, parent_bg=p.window_bg, radius=14, padx=18, pady=15)
        card.pack(fill="x", pady=(0, 14))

        # Step 1: App Language (with crisp PIL country flag icons, no (vi)/(en) codes)
        self._lang_lbl = tk.Label(
            card.body,
            text=self._t("onboarding.language_label"),
            bg=p.card_bg,
            fg=p.fg,
            font=self._semibold_font(10),
            anchor="w",
        )
        self._lang_lbl.pack(anchor="w")
        self._lang_hint_lbl = tk.Label(
            card.body,
            text=self._t("onboarding.language_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=420,
            justify="left",
            anchor="w",
        )
        self._lang_hint_lbl.pack(anchor="w", pady=(2, 8))

        self.language_combo = self._ui["CozyDropdown"](
            card.body,
            textvariable=self._lang_var,
            values=tuple(self._lang_display_to_info.keys()),
            option_icon_codes=self._lang_display_to_code,
            option_dimmed=self._lang_option_dimmed,
            option_right_hints=self._lang_option_hints,
            palette=p,
            parent_bg=p.card_bg,
            width=404,
            height=34,
            on_select=self._on_language_selected,
            on_dimmed_click=self._on_uninstalled_language_clicked,
        )
        self.language_combo.pack(fill="x", pady=(0, 8))

        # Collapsible inline Language Pack download progress box (hidden when idle)
        self._dl_box = tk.Frame(card.body, bg=p.card_alt, bd=0, highlightthickness=1, highlightbackground=p.card_border)
        self._dl_inner = tk.Frame(self._dl_box, bg=p.card_alt, padx=10, pady=8)
        self._dl_inner.pack(fill="x")
        dl_top = tk.Frame(self._dl_inner, bg=p.card_alt)
        dl_top.pack(fill="x", pady=(0, 5))
        self._dl_status_lbl = tk.Label(
            dl_top,
            textvariable=self._dl_status_var,
            bg=p.card_alt,
            fg=p.fg,
            font=self._semibold_font(8),
            anchor="w",
        )
        self._dl_status_lbl.pack(side="left", fill="x", expand=True)
        self._dl_cancel_btn = self._ui["CozyCapsuleButton"](
            dl_top,
            text=self._t("lang_packs.cancel_btn"),
            command=self._cancel_lang_download,
            palette=p,
            variant="secondary",
            parent_bg=p.card_alt,
            height=24,
            min_width=64,
            padx=10,
            font_size=8,
        )
        self._dl_cancel_btn.pack(side="right", padx=(8, 0))
        self._dl_progress_bar = self._ui["CozyProgressBar"](
            self._dl_inner,
            palette=p,
            parent_bg=p.card_alt,
            height=10,
        )
        self._dl_progress_bar.pack(fill="x", pady=(0, 4))
        self._dl_meta_lbl = tk.Label(
            self._dl_inner,
            textvariable=self._dl_meta_var,
            bg=p.card_alt,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
        )
        self._dl_meta_lbl.pack(anchor="w")

        # Collapsible inline error + Retry row (hidden when no error)
        self._dl_err_box = tk.Frame(card.body, bg=p.card_bg, bd=0, highlightthickness=0)
        self._dl_err_lbl = tk.Label(
            self._dl_err_box,
            textvariable=self._dl_error_var,
            bg=p.card_bg,
            fg=p.danger_fg if hasattr(p, "danger_fg") else p.muted,
            font=(p.font_family, 8),
            wraplength=310,
            justify="left",
            anchor="w",
        )
        self._dl_err_lbl.pack(side="left", fill="x", expand=True)
        self._dl_retry_btn = self._ui["CozyCapsuleButton"](
            self._dl_err_box,
            text=self._t("lang_packs.retry_btn"),
            command=self._retry_lang_download,
            palette=p,
            variant="secondary",
            parent_bg=p.card_bg,
            height=26,
            min_width=70,
            padx=10,
            font_size=8,
        )
        self._dl_retry_btn.pack(side="right", padx=(8, 0))

        self._lang_divider = tk.Frame(card.body, bg=p.divider, height=1, bd=0, highlightthickness=0)
        self._lang_divider.pack(fill="x", pady=(4, 11))

        # Step 2: Optional non-admin shortcut
        sc_row = tk.Frame(card.body, bg=p.card_bg)
        sc_row.pack(fill="x")
        sc_left = tk.Frame(sc_row, bg=p.card_bg)
        sc_left.pack(side="left", fill="x", expand=True, padx=(0, 16))
        self._sc_lbl = tk.Label(
            sc_left,
            text=self._t("onboarding.shortcut_label"),
            bg=p.card_bg,
            fg=p.fg,
            font=self._semibold_font(10),
            anchor="w",
        )
        self._sc_lbl.pack(anchor="w")
        self._sc_hint_lbl = tk.Label(
            sc_left,
            text=self._t("onboarding.shortcut_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=316,
            justify="left",
            anchor="w",
        )
        self._sc_hint_lbl.pack(anchor="w", pady=(2, 0))

        self.shortcut_toggle = self._ui["CozyToggleSwitch"](
            sc_row,
            variable=self._shortcut_var,
            command=lambda: None,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.shortcut_toggle.pack(side="right", anchor="center")

        tk.Frame(card.body, bg=p.divider, height=1, bd=0, highlightthickness=0).pack(fill="x", pady=11)

        # Step 3: Auto-start Overlay when game launches (syncs 1:1 with Settings)
        as_row = tk.Frame(card.body, bg=p.card_bg)
        as_row.pack(fill="x")
        as_left = tk.Frame(as_row, bg=p.card_bg)
        as_left.pack(side="left", fill="x", expand=True, padx=(0, 16))
        self._auto_start_lbl = tk.Label(
            as_left,
            text=self._t("onboarding.auto_start_game_label"),
            bg=p.card_bg,
            fg=p.fg,
            font=self._semibold_font(10),
            anchor="w",
        )
        self._auto_start_lbl.pack(anchor="w")
        self._auto_start_hint_lbl = tk.Label(
            as_left,
            text=self._t("onboarding.auto_start_game_hint"),
            bg=p.card_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            wraplength=316,
            justify="left",
            anchor="w",
        )
        self._auto_start_hint_lbl.pack(anchor="w", pady=(2, 0))

        self.auto_start_game_toggle = self._ui["CozyToggleSwitch"](
            as_row,
            variable=self._auto_start_game_var,
            command=lambda: None,
            palette=p,
            parent_bg=p.card_bg,
            on_text=self._t("settings.toggle_on"),
            off_text=self._t("settings.toggle_off"),
        )
        self.auto_start_game_toggle.pack(side="right", anchor="center")

        self._status_lbl = tk.Label(
            outer,
            textvariable=self._status_var,
            bg=p.window_bg,
            fg=p.danger_fg if hasattr(p, "danger_fg") else p.muted,
            font=(p.font_family, 8),
            wraplength=440,
            justify="left",
            anchor="w",
        )

        self._btn_row = tk.Frame(outer, bg=p.window_bg)
        self._btn_row.pack(fill="x")
        self._note_lbl = tk.Label(
            self._btn_row,
            text=self._t("onboarding.portable_note"),
            bg=p.window_bg,
            fg=p.muted,
            font=(p.font_family, 8),
            anchor="w",
        )
        self._note_lbl.pack(side="left", anchor="center")

        self.finish_btn = self._ui["CozyCapsuleButton"](
            self._btn_row,
            text=self._t("onboarding.finish_btn"),
            command=self._on_finish,
            palette=p,
            variant="primary",
            parent_bg=p.window_bg,
            height=38,
            min_width=142,
            padx=22,
            font_size=9,
        )
        self.finish_btn.pack(side="right", anchor="center")

    def _center(self, parent) -> None:
        try:
            from .manager_window import _center_geometry_over_parent

            w, h, x, y = _center_geometry_over_parent(self.dialog, parent, 480, 320)
            self.dialog.geometry(f"{w}x{h}{x:+d}{y:+d}")
        except Exception:
            try:
                self.dialog.update_idletasks()
                w = max(480, int(self.dialog.winfo_reqwidth()))
                h = max(320, int(self.dialog.winfo_reqheight()))
                sw = int(self.dialog.winfo_screenwidth())
                sh = int(self.dialog.winfo_screenheight())
                x = max(0, (sw - w) // 2)
                y = max(0, (sh - h) // 2)
                self.dialog.geometry(f"{w}x{h}{x:+d}{y:+d}")
            except Exception:
                pass

    def _refresh_lang_dropdown_state(self, *, update_widget: bool = True) -> None:
        dimmed: dict[str, bool] = {}
        hints: dict[str, str] = {}
        for disp, info in self._lang_display_to_info.items():
            st = get_language_pack_status(
                info.code,
                data_dir=self._data_dir,
                manifest=self._lang_pack_manifest,
            )
            if not st.installed:
                dimmed[disp] = True
                hints[disp] = f"~{format_pack_size(st.download_bytes)}"
            else:
                dimmed[disp] = False
        self._lang_option_dimmed = dimmed
        self._lang_option_hints = hints
        if update_widget and hasattr(self, "language_combo"):
            try:
                self.language_combo.configure(
                    option_dimmed=self._lang_option_dimmed,
                    option_right_hints=self._lang_option_hints,
                )
            except Exception:
                pass

    def _on_language_selected(self) -> None:
        info = self._lang_display_to_info.get(self._lang_var.get())
        if info is None:
            return
        if not is_language_installed(info.code, data_dir=self._data_dir, manifest=self._lang_pack_manifest):
            # Restore current language display and trigger download instead
            self._lang_var.set(self._lang_code_to_display.get(self._language, self._lang_var.get()))
            self._start_lang_download(info.code)
            return
        self._hide_dl_error()
        self._language = info.code
        self._retranslate()

    def _on_uninstalled_language_clicked(self, display_val: str) -> None:
        info = self._lang_display_to_info.get(display_val)
        if info is None:
            return
        self._start_lang_download(info.code)

    def _show_dl_box(self) -> None:
        try:
            self._dl_err_box.pack_forget()
        except Exception:
            pass
        try:
            if not self._dl_box.winfo_manager():
                self._dl_box.pack(fill="x", pady=(0, 8), before=self._lang_divider)
                self._resize_for_content()
        except Exception:
            pass

    def _hide_dl_box(self) -> None:
        try:
            if self._dl_box.winfo_manager():
                self._dl_box.pack_forget()
                self._resize_for_content()
        except Exception:
            pass

    def _show_dl_error(self, message: str, retry_code: str | None = None) -> None:
        self._dl_retry_code = retry_code
        self._dl_error_var.set(message)
        try:
            if not self._dl_err_box.winfo_manager():
                self._dl_err_box.pack(fill="x", pady=(0, 6), before=self._lang_divider)
                self._resize_for_content()
        except Exception:
            pass

    def _hide_dl_error(self) -> None:
        self._dl_retry_code = None
        self._dl_error_var.set("")
        try:
            if self._dl_err_box.winfo_manager():
                self._dl_err_box.pack_forget()
                self._resize_for_content()
        except Exception:
            pass

    def _resize_for_content(self) -> None:
        try:
            self.dialog.update_idletasks()
            req_h = max(320, int(self.dialog.winfo_reqheight()))
            cur_w = max(480, int(self.dialog.winfo_width() or self.dialog.winfo_reqwidth()))
            cur_x = int(self.dialog.winfo_x())
            cur_y = int(self.dialog.winfo_y())
            self.dialog.geometry(f"{cur_w}x{req_h}{cur_x:+d}{cur_y:+d}")
        except Exception:
            pass

    def _start_lang_download(self, code: str) -> None:
        if self._dl_in_progress:
            return
        info = get_locale_info(code)
        self._dl_in_progress = True
        self._dl_target_code = code
        self._dl_cancel_event = threading.Event()
        self._hide_dl_error()
        self._dl_status_var.set(self._t("lang_packs.phase_downloading", language=info.native_name))
        self._dl_meta_var.set("0%")
        self._dl_progress_bar.set_progress(0.0, indeterminate=False)
        self._show_dl_box()
        try:
            self.language_combo.set_disabled(True)
            self.finish_btn.configure(state="disabled")
        except Exception:
            pass

        cancel_ev = self._dl_cancel_event
        self._start_dl_queue_pump()

        def _apply_progress_ui(
            phase: str,
            downloaded: int,
            total: int,
            pct: float,
            detail: DownloadProgress | None = None,
        ) -> None:
            def _apply() -> None:
                try:
                    if not self.dialog.winfo_exists():
                        return
                except Exception:
                    return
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
                self._dl_status_var.set(status_txt)
                indet = phase in ("verifying", "extracting", "installing", "retrying")
                self._dl_progress_bar.set_progress(max(0.0, min(1.0, pct / 100.0)), indeterminate=indet)
                if detail is not None:
                    meta_txt = format_download_progress_meta(detail)
                    if detail.stage == "retrying":
                        meta_txt = f"{meta_txt} · {self._t('lang_packs.retry_badge', attempt=detail.attempt, max_attempts=detail.max_attempts)}"
                    self._dl_meta_var.set(meta_txt)
                elif total > 0:
                    self._dl_meta_var.set(
                        f"{int(round(pct))}% · {format_pack_size(downloaded)} / {format_pack_size(total)}"
                    )
                else:
                    self._dl_meta_var.set(f"{int(round(pct))}%")

            self._dl_ui_queue.put(_apply)

        def _on_progress(phase: str, downloaded: int, total: int, pct: float) -> None:
            _apply_progress_ui(phase, downloaded, total, pct, detail=None)

        def _on_progress_detail(detail: DownloadProgress) -> None:
            _apply_progress_ui(detail.stage, detail.bytes_downloaded, detail.total_bytes, detail.percent, detail=detail)

        def _worker() -> None:
            err_msg: str | None = None
            cancelled = False
            try:
                kwargs: dict[str, Any] = {
                    "data_dir": self._data_dir,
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
                self._lang_pack_installer(code, **kwargs)
            except LanguagePackCancelledError:
                cancelled = True
            except LanguagePackChecksumError:
                err_msg = self._t("lang_packs.error_checksum")
            except LanguagePackError as exc:
                err_msg = self._t("lang_packs.error_download", error=redact_log_text(str(exc)))
            except Exception as exc:
                err_msg = self._t("lang_packs.error_download", error=redact_log_text(str(exc)) or type(exc).__name__)

            def _finish() -> None:
                self._dl_in_progress = False
                self._dl_cancel_event = None
                try:
                    if not self.dialog.winfo_exists():
                        return
                except Exception:
                    return
                self._hide_dl_box()
                try:
                    self.language_combo.set_disabled(False)
                    self.finish_btn.configure(state="normal")
                except Exception:
                    pass
                self._refresh_lang_dropdown_state(update_widget=True)
                if cancelled:
                    self._lang_var.set(self._lang_code_to_display.get(self._language, self._lang_var.get()))
                    self._show_dl_error(self._t("lang_packs.error_cancelled"), retry_code=code)
                    return
                if err_msg is not None:
                    self._lang_var.set(self._lang_code_to_display.get(self._language, self._lang_var.get()))
                    self._show_dl_error(err_msg, retry_code=code)
                    return
                # Switch live to the newly installed language and hot-register its font
                self._language = code
                self._lang_var.set(self._lang_code_to_display.get(code, self._lang_var.get()))
                try:
                    from .hud_render import register_private_font
                    register_private_font(locale=code, data_dir=self._data_dir)
                except Exception:
                    pass
                self._retranslate()

            self._dl_ui_queue.put(_finish)

        threading.Thread(target=_worker, name=f"pep-onboarding-langpack-{code}", daemon=True).start()

    def _start_dl_queue_pump(self) -> None:
        if self._dl_queue_job is not None:
            return
        self._drain_dl_queue()

    def _drain_dl_queue(self) -> None:
        self._dl_queue_job = None
        try:
            if not self.dialog.winfo_exists():
                return
        except Exception:
            return
        while True:
            try:
                fn = self._dl_ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        if self._dl_in_progress or not self._dl_ui_queue.empty():
            try:
                self._dl_queue_job = self.dialog.after(30, self._drain_dl_queue)
            except Exception:
                self._dl_queue_job = None

    def _cancel_lang_download(self) -> None:
        ev = self._dl_cancel_event
        if ev is not None:
            ev.set()

    def _retry_lang_download(self) -> None:
        code = self._dl_retry_code
        if code:
            self._start_lang_download(code)

    def _retranslate(self) -> None:
        self.dialog.title("PEP HUD")
        self._title_lbl.configure(text=self._t("onboarding.title"))
        self._subtitle_lbl.configure(text=self._t("onboarding.subtitle"))
        self._lang_lbl.configure(text=self._t("onboarding.language_label"))
        self._lang_hint_lbl.configure(text=self._t("onboarding.language_hint"))
        self._sc_lbl.configure(text=self._t("onboarding.shortcut_label"))
        self._sc_hint_lbl.configure(text=self._t("onboarding.shortcut_hint"))
        self._auto_start_lbl.configure(text=self._t("onboarding.auto_start_game_label"))
        self._auto_start_hint_lbl.configure(text=self._t("onboarding.auto_start_game_hint"))
        self._note_lbl.configure(text=self._t("onboarding.portable_note"))
        try:
            self._dl_cancel_btn.configure(text=self._t("lang_packs.cancel_btn"))
            self._dl_retry_btn.configure(text=self._t("lang_packs.retry_btn"))
        except Exception:
            pass
        for tog in (self.shortcut_toggle, self.auto_start_game_toggle):
            try:
                tog._on_text = self._t("settings.toggle_on")
                tog._off_text = self._t("settings.toggle_off")
                tog._safe_redraw()
            except Exception:
                pass
        try:
            self.finish_btn.configure(text=self._t("onboarding.finish_btn"))
        except Exception:
            pass

    def _on_finish(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        info = self._lang_display_to_info.get(self._lang_var.get())
        if info is not None:
            self._language = info.code
        shortcut_requested = bool(self._shortcut_var.get())
        shortcut_created = False
        shortcut_path: str | None = None
        shortcut_error: str | None = None

        if shortcut_requested:
            sc_res = self._shortcut_creator(app_root=self._app_root)
            shortcut_created = bool(sc_res.ok)
            shortcut_path = str(sc_res.path) if sc_res.path is not None else None
            shortcut_error = sc_res.error
            if not sc_res.ok:
                localized_title = self._t("onboarding.shortcut_error_title")
                localized_body = self._t(
                    "onboarding.shortcut_error_body",
                    error=redact_log_text(sc_res.error or "unknown error"),
                )
                self._status_var.set(localized_body)
                if not self._status_packed:
                    try:
                        self._status_lbl.pack(anchor="w", pady=(0, 10), before=self._btn_row)
                        self._status_packed = True
                    except Exception:
                        pass
                if callable(self._on_shortcut_error):
                    self._on_shortcut_error(localized_title, localized_body)
                else:
                    try:
                        self._messagebox.showwarning(localized_title, localized_body, parent=self.dialog)
                    except Exception:
                        pass

        self.result = complete_onboarding(
            self._data_dir,
            language=self._language,
            shortcut_requested=shortcut_requested,
            shortcut_created=shortcut_created,
            shortcut_path=shortcut_path,
            shortcut_error=shortcut_error,
            auto_start_overlay_with_game=bool(self._auto_start_game_var.get()),
        )
        self._destroy()

    def _on_close(self) -> None:
        if self._finalized:
            return
        self._finalized = True
        info = self._lang_display_to_info.get(self._lang_var.get())
        if info is not None:
            self._language = info.code
        self.result = complete_onboarding(
            self._data_dir,
            language=self._language,
            shortcut_requested=False,
            shortcut_created=False,
            shortcut_path=None,
            shortcut_error=None,
            auto_start_overlay_with_game=bool(self._auto_start_game_var.get()),
        )
        self._destroy()

    def _destroy(self) -> None:
        if self._dl_cancel_event is not None:
            self._dl_cancel_event.set()
        if self._dl_queue_job is not None:
            try:
                self.dialog.after_cancel(self._dl_queue_job)
            except Exception:
                pass
            self._dl_queue_job = None
        try:
            from .manager_window import _destroy_win32_hicons

            _destroy_win32_hicons(self._win32_hicons)
            self._win32_hicons = []
        except Exception:
            pass
        try:
            self.dialog.grab_release()
        except Exception:
            pass
        try:
            if self.dialog.winfo_exists():
                self.dialog.destroy()
        except Exception:
            pass

    def wait(self) -> OnboardingState:
        """Block until the user finishes or closes the onboarding dialog."""
        try:
            self.dialog.wait_window()
        except Exception:
            pass
        if self.result is None:
            self.result = complete_onboarding(
                self._data_dir,
                language=self._language,
                shortcut_requested=False,
                shortcut_created=False,
            )
        return self.result


__all__ = [
    "ONBOARDING_SCHEMA_VERSION",
    "ONBOARDING_STATE_NAME",
    "OnboardingState",
    "OnboardingWizardDialog",
    "SHORTCUT_NAME",
    "ShortcutResult",
    "complete_onboarding",
    "create_launch_shortcut",
    "default_desktop_dir",
    "default_shortcut_target",
    "load_onboarding_state",
    "onboarding_state_path",
    "reset_onboarding_state",
    "save_onboarding_state",
    "should_show_onboarding",
]
