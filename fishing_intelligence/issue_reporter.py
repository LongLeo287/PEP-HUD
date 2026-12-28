# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Privacy-first GitHub Issue Reporter for PEP HUD v1.0.3.

Allows players to report bugs from ``ManagerWindow`` without knowing Git:
- Strict redaction of UIDs, player names, star codes, local paths, and tokens
  (never includes raw frames, screenshots, or SQLite databases).
- Transparent preview & explicit user consent before submission or bundle export.
- Official GitHub OAuth Device Flow (zero embedded PAT/secret in source or exe),
  minimum scope (``public_repo`` for public issue creation), and Windows DPAPI
  encrypted current-user token persistence.
- Automatic duplicate-submit protection (in-flight lock + content hash dedupe).
- Guaranteed offline / GitHub-unavailable fallback: export redacted ZIP bundle
  and open a pre-filled GitHub new-issue URL in the browser.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import platform
import re
import sqlite3
import sys
import time
from typing import Any, Callable, Mapping, Sequence
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request
import zipfile

from .error_log import collect_error_log_entries, redact_log_text
from .i18n import APP_VERSION, t as i18n_t
from .launcher_profiles import ProfileStore
from .overlay_history import OverlayHistory
from .overlay_settings import OverlaySettingsStore, StatusBarSettingsStore

_LOG = logging.getLogger(__name__)

GITHUB_OWNER = "LongLeo287"
GITHUB_REPO = "PEP-HUD"
GITHUB_API_BASE = "https://api.github.com"
GITHUB_OAUTH_BASE = "https://github.com"
GITHUB_ISSUES_NEW_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/issues/new"
# Hardened anonymous 1-click issue relay (zero GitHub account / device code needed).
# May be overridden via PEP_HUD_ISSUE_RELAY_URL for local testing.
DEFAULT_ISSUE_RELAY_URL = "https://pep-hud.vercel.app/api/report"
ISSUE_RELAY_URL_ENV = "PEP_HUD_ISSUE_RELAY_URL"
# Official public non-secret GitHub OAuth App Client ID for Device Flow.
# May be overridden via PEP_HUD_GITHUB_OAUTH_CLIENT_ID; NO PAT or client secret
# is ever embedded in source or packaged binaries.
DEFAULT_GITHUB_OAUTH_CLIENT_ID = "Ov23lioAM0zvadFhE1qw"
GITHUB_OAUTH_CLIENT_ID_ENV = "PEP_HUD_GITHUB_OAUTH_CLIENT_ID"
GITHUB_OAUTH_SCOPE = "public_repo"


def resolve_issue_relay_url(relay_url: str | None = None) -> str:
    """Resolve the 1-click anonymous issue relay endpoint URL."""
    if relay_url is not None:
        return str(relay_url).strip()
    env_url = os.environ.get(ISSUE_RELAY_URL_ENV, "").strip()
    return env_url or DEFAULT_ISSUE_RELAY_URL


def resolve_github_oauth_client_id(oauth_client_id: str | None = None) -> str:
    """Resolve the public GitHub OAuth Device Flow client_id (never a secret).

    Precedence:
    1. Explicit ``oauth_client_id`` argument (including ``""`` to fail closed).
    2. Non-empty ``PEP_HUD_GITHUB_OAUTH_CLIENT_ID`` environment variable override.
    3. Built-in public ``DEFAULT_GITHUB_OAUTH_CLIENT_ID``.
    """
    if oauth_client_id is not None:
        return str(oauth_client_id).strip()
    env_cid = os.environ.get(GITHUB_OAUTH_CLIENT_ID_ENV, "").strip()
    return env_cid or DEFAULT_GITHUB_OAUTH_CLIENT_ID

DPAPI_TOKEN_FILENAME = "github-oauth-token.dpapi"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01

DEFAULT_ISSUE_CATEGORY = "general"

ISSUE_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("general", "bug"),
    ("recognition", "ocr"),
    ("overlay", "ui"),
    ("orders", "orders"),
    ("crash", "crash"),
    ("feature", "enhancement"),
)

LEGACY_ISSUE_CATEGORY_ALIASES: Mapping[str, str] = {
    "bug": "general",
    "other": "general",
    "question": "general",
    "updater": "general",
    "performance": "general",
    "ocr": "recognition",
    "banner": "recognition",
    "detection": "recognition",
    "overlay_ui": "overlay",
    "ui": "overlay",
    "order": "orders",
    "freeze": "crash",
    "hang": "crash",
    "exit": "crash",
    "enhancement": "feature",
    "suggestion": "feature",
    "feedback": "feature",
}


def normalize_issue_category(category: str | None) -> str:
    """Normalize current or legacy issue category keys into one of the 6 canonical keys."""
    key = str(category or "").strip().lower()
    cat_keys = {k for k, _ in ISSUE_CATEGORIES}
    if key in cat_keys:
        return key
    mapped = LEGACY_ISSUE_CATEGORY_ALIASES.get(key)
    if mapped in cat_keys:
        return mapped
    return DEFAULT_ISSUE_CATEGORY

_TOKEN_SECRET_RE = re.compile(
    r"(?i)\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{10,}\b|\bgithub_pat_[A-Za-z0-9_]{10,}\b|Bearer\s+[A-Za-z0-9._\-]{12,}"
)
_QUOTED_ABS_PATH_RE = re.compile(r"(?i)([\"'])([A-Z]:[\\/][^\"'\r\n]+)\1")
_LOCAL_ABS_PATH_RE = re.compile(r"(?i)\b[A-Z]:[\\/][^\s\"'<>|)\]]+")
_GENERIC_UID_DIGITS_RE = re.compile(r"(?<![0-9A-Za-z._:/\\-])\d{7,12}(?![0-9A-Za-z._-])")
_RAW_FRAME_URI_RE = re.compile(r"(?i)data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=]{16,}")
_RAW_FRAME_KV_RE = re.compile(
    r"(?i)\b(raw_frame|frame_payload|bgra_bytes|frame_bytes|screenshot_b64)\s*[:=]\s*[^\s\r\n]{8,}"
)


class IssueReporterError(RuntimeError):
    """Base error raised by the GitHub Issue Reporter."""


class AuthRequiredError(IssueReporterError):
    """Raised when user has not authorized GitHub OAuth yet."""


class DuplicateSubmissionError(IssueReporterError):
    """Raised when an identical report is already in flight or was just submitted."""

    def __init__(self, message: str, *, existing_url: str | None = None) -> None:
        super().__init__(message)
        self.existing_url = existing_url


class GitHubApiError(IssueReporterError):
    """Raised when the GitHub API or issue relay is unreachable or rejects a request."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class IssueRelayError(GitHubApiError):
    """Raised when the 1-click anonymous issue relay rejects or cannot process a report."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        code: str = "relay_error",
    ) -> None:
        super().__init__(message, status_code=status_code)
        self.code = str(code)


@dataclass(frozen=True, slots=True)
class DeviceAuthChallenge:
    """GitHub OAuth Device Flow challenge returned to display to the user."""

    device_code: str
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int


@dataclass(frozen=True, slots=True)
class DiagnosticPreview:
    """Strictly redacted diagnostic payload & rendered GitHub Issue preview."""

    category: str
    title: str
    labels: tuple[str, ...]
    body_markdown: str
    diagnostic_json: str
    redacted_logs: str
    content_hash: str
    redaction_counts: Mapping[str, int]


@dataclass(frozen=True, slots=True)
class IssueSubmitResult:
    """Result returned by either automatic GitHub API creation or offline ZIP fallback."""

    mode: str  # "github_api" | "offline_fallback"
    issue_url: str
    issue_number: int | None = None
    zip_path: Path | None = None
    duplicate_reused: bool = False


def collect_sensitive_terms(data_dir: Path | None) -> tuple[str, ...]:
    """Read local profile names, star codes, and UIDs read-only strictly to redact them."""
    if data_dir is None:
        return ()
    base = Path(data_dir)
    if not base.is_dir():
        return ()
    terms: set[str] = set()
    prof_db = base / "profiles.sqlite3"
    if prof_db.is_file():
        try:
            store = ProfileStore(prof_db, read_only=True)
            for prof in store.list():
                for val in (prof.uid, prof.label, prof.star_code):
                    if isinstance(val, str) and len(val.strip()) >= 2:
                        terms.add(val.strip())
        except (OSError, sqlite3.Error, ValueError):
            pass
    hist_db = base / "overlay-history.sqlite3"
    if hist_db.is_file():
        try:
            with OverlayHistory(hist_db, read_only=True) as hist:
                for entry in hist.uid_profiles():
                    for key in ("uid", "display_name", "star_code"):
                        val = entry.get(key)
                        if isinstance(val, str) and len(val.strip()) >= 2:
                            terms.add(val.strip())
        except (OSError, sqlite3.Error, ValueError):
            pass
    # Sort longest-first so compound names redact before short substrings
    return tuple(sorted(terms, key=len, reverse=True))


def redact_issue_text(
    text: str,
    *,
    sensitive_terms: Sequence[str] = (),
    app_root: Path | None = None,
    data_dir: Path | None = None,
) -> tuple[str, dict[str, int]]:
    """Aggressively redact UIDs, names, paths, tokens, and raw frames from text."""
    counts = {"tokens": 0, "paths": 0, "uids": 0, "sensitive_terms": 0, "raw_frames": 0}
    if not text:
        return "", counts

    # 0. Count and strip raw frames / base64 images and secret tokens BEFORE generic log redaction
    out, n_rf1 = _RAW_FRAME_URI_RE.subn("[REDACTED_RAW_FRAME]", text)
    out, n_rf2 = _RAW_FRAME_KV_RE.subn(lambda m: f"{m.group(1)}=[REDACTED_RAW_FRAME]", out)
    counts["raw_frames"] += n_rf1 + n_rf2

    # 1. Strip any secret/token patterns
    out, n_tok = _TOKEN_SECRET_RE.subn("[REDACTED_TOKEN]", out)
    counts["tokens"] += n_tok

    out = redact_log_text(out)

    # 2. Replace explicit app_root / data_dir paths before generic drive paths
    for label, path_obj in (("<DATA_DIR>", data_dir), ("<APP_DIR>", app_root)):
        if path_obj is None:
            continue
        raw_p = str(Path(path_obj).resolve())
        for variant in {raw_p, raw_p.replace("\\", "/")}:
            if variant and variant.casefold() in out.casefold():
                pat = re.compile(re.escape(variant), re.IGNORECASE)
                out, n_p = pat.subn(label, out)
                counts["paths"] += n_p

    # 3. Redact any remaining Windows drive paths (quoted paths with spaces first, then unquoted)
    def _mask_raw_path(raw: str) -> str:
        counts["paths"] += 1
        leaf = raw.replace("\\", "/").rsplit("/", 1)[-1]
        if leaf and "." in leaf and not re.search(r"\d{7,}", leaf):
            return f"<LOCAL_PATH>/{leaf}"
        return "<LOCAL_PATH>"

    def _mask_quoted_abs_path(match: re.Match[str]) -> str:
        quote = match.group(1)
        return f"{quote}{_mask_raw_path(match.group(2))}{quote}"

    def _mask_abs_path(match: re.Match[str]) -> str:
        return _mask_raw_path(match.group(0))

    out = _QUOTED_ABS_PATH_RE.sub(_mask_quoted_abs_path, out)
    out = _LOCAL_ABS_PATH_RE.sub(_mask_abs_path, out)

    # 4. Redact known profile names, star codes, and UIDs from local DBs
    for term in sensitive_terms:
        clean = str(term or "").strip()
        if len(clean) < 2:
            continue
        if clean.isdigit():
            pat = re.compile(rf"(?<!\d){re.escape(clean)}(?!\d)")
            out, n = pat.subn("UID:[REDACTED]", out)
            counts["uids"] += n
        else:
            pat = re.compile(rf"(?<!\w){re.escape(clean)}(?!\w)", re.IGNORECASE)
            out, n = pat.subn("[REDACTED_PROFILE]", out)
            counts["sensitive_terms"] += n

    # 5. Final sweep for any remaining standalone 7-12 digit numeric IDs
    out, n_uid = _GENERIC_UID_DIGITS_RE.subn("UID:[REDACTED]", out)
    counts["uids"] += n_uid

    return out, counts


def _collect_safe_diagnostic_summary(
    *,
    data_dir: Path | None,
    app_version: str = APP_VERSION,
    edition: str = "latin",
    app_language: str = "vi",
    game_language: str = "auto",
    detected_game_language: str | None = None,
    theme: str = "system",
) -> dict[str, Any]:
    """Build a strictly non-PII technical summary (never reads UIDs, names, or frames)."""
    os_build: int | None = None
    os_label = f"{platform.system()} {platform.release()} ({platform.machine()})"
    if sys.platform == "win32":
        try:
            os_build = int(sys.getwindowsversion().build)
            win_name = "Windows 11" if os_build >= 22000 else "Windows 10"
            os_label = f"{win_name} Build {os_build} ({platform.machine()})"
        except Exception:
            pass
    summary: dict[str, Any] = {
        "app_version": str(app_version),
        "edition": str(edition),
        "os": os_label,
        "os_build": os_build,
        "python": platform.python_version(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "theme": str(theme),
        "app_language": str(app_language),
        "game_language": str(game_language),
        "detected_game_language": str(detected_game_language) if detected_game_language else None,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    try:
        from .display_hdr import collect_fast_env_snapshot

        summary["env_snapshot"] = collect_fast_env_snapshot()
    except Exception:
        pass
    try:
        from .settings_ia import _probe_display_and_elevation, read_runtime_health_snapshot

        dpi_scale, monitor_count, app_elevated = _probe_display_and_elevation()
        summary["dpi_scale"] = dpi_scale
        summary["monitor_count"] = monitor_count
        summary["app_elevated"] = app_elevated
        rt = read_runtime_health_snapshot(data_dir)
        if rt:
            summary["game_attached"] = bool(rt.get("game_attached", False))
            summary["game_mode"] = str(rt.get("game_mode") or "unknown")
            summary["game_client_size"] = rt.get("game_client_size")
            summary["game_elevated"] = rt.get("game_elevated")
            summary["capture_backend"] = str(rt.get("capture_backend") or "none")
            summary["capture_total_frames"] = int(rt.get("capture_total_frames") or 0)
            summary["capture_black_frames"] = int(rt.get("capture_black_frames") or 0)
            summary["last_fault_code"] = rt.get("last_fault_code")
            summary["ocr_status"] = str(rt.get("ocr_status") or "unknown")
            summary["uid_detected"] = bool(rt.get("uid_detected", False))
    except Exception:
        pass
    if data_dir is not None:
        base = Path(data_dir)
        ov_path = base / "overlay-settings.json"
        st_path = base / "status-bar-settings.json"
        if ov_path.is_file():
            try:
                ov = OverlaySettingsStore(ov_path).load()
                summary["overlay_exclude_capture"] = bool(ov.exclude_from_capture)
                summary["streamer_mode"] = bool(ov.streamer_mode)
                summary["auto_start_with_game"] = bool(ov.auto_start_overlay_with_game)
                summary["opacity"] = round(float(ov.opacity), 2)
            except Exception:
                pass
        if st_path.is_file():
            try:
                st = StatusBarSettingsStore(st_path).load()
                summary["show_row3"] = bool(st.show_status_gather_row)
                summary["row3_auto_hide_s"] = int(st.row3_auto_hide_seconds)
                summary["status_auto_hide_s"] = int(st.status_auto_hide_seconds)
                summary["show_farm_rate"] = bool(st.show_farm_rate_on_status)
                summary["show_farm_goal_btn"] = bool(st.show_farm_goal_button)
            except Exception:
                pass
    return summary


def build_redacted_diagnostic_preview(
    *,
    category: str = DEFAULT_ISSUE_CATEGORY,
    user_summary: str,
    user_details: str,
    data_dir: Path | None,
    app_root: Path | None = None,
    app_version: str = APP_VERSION,
    edition: str = "latin",
    app_language: str = "vi",
    game_language: str = "auto",
    detected_game_language: str | None = None,
    theme: str = "system",
    extra_sensitive_terms: Sequence[str] = (),
    max_log_lines: int = 80,
) -> DiagnosticPreview:
    """Build a complete, privacy-redacted GitHub Issue preview ready for user consent."""
    cat_map = dict(ISSUE_CATEGORIES)
    norm_cat = normalize_issue_category(category)
    cat_label = cat_map[norm_cat]

    sensitive = tuple(dict.fromkeys((*collect_sensitive_terms(data_dir), *extra_sensitive_terms)))

    raw_logs = ""
    if data_dir is not None and Path(data_dir).is_dir():
        raw_logs, _cnt = collect_error_log_entries(Path(data_dir), max_lines=max_log_lines)

    redacted_summary, c1 = redact_issue_text(
        (user_summary or "").strip(), sensitive_terms=sensitive, app_root=app_root, data_dir=data_dir,
    )
    redacted_details, c2 = redact_issue_text(
        (user_details or "").strip(), sensitive_terms=sensitive, app_root=app_root, data_dir=data_dir,
    )
    redacted_logs, c3 = redact_issue_text(
        raw_logs, sensitive_terms=sensitive, app_root=app_root, data_dir=data_dir,
    )

    total_counts = {
        k: c1.get(k, 0) + c2.get(k, 0) + c3.get(k, 0)
        for k in ("tokens", "paths", "uids", "sensitive_terms")
    }

    diag_dict = _collect_safe_diagnostic_summary(
        data_dir=data_dir,
        app_version=app_version,
        edition=edition,
        app_language=app_language,
        game_language=game_language,
        detected_game_language=detected_game_language,
        theme=theme,
    )
    diag_dict["category"] = norm_cat
    diag_json = json.dumps(diag_dict, ensure_ascii=False, indent=2)

    clean_title_tail = redacted_summary or f"{norm_cat} report"
    clean_title_tail = " ".join(clean_title_tail.splitlines()).strip()[:110]
    title = f"[{norm_cat.upper()}][v{app_version}] {clean_title_tail}"

    labels = tuple(dict.fromkeys(("user-report", f"v{app_version}", cat_label)))

    log_excerpt = redacted_logs.strip()
    if len(log_excerpt) > 4000:
        log_excerpt = "...(truncated)...\n" + log_excerpt[-3950:]

    body_lines = [
        "## Issue Summary",
        redacted_summary or "_No short summary provided._",
        "",
        "## Details / Steps to Reproduce",
        redacted_details or "_No extra details provided._",
        "",
        "## Environment & Diagnostic Summary (Redacted)",
        "```json",
        diag_json,
        "```",
    ]
    if log_excerpt:
        body_lines.extend([
            "",
            "## Recent Error Logs (Redacted)",
            "```text",
            log_excerpt,
            "```",
        ])
    else:
        body_lines.extend([
            "",
            "## Recent Error Logs (Redacted)",
            "_No warning/error entries recorded._",
        ])
    body_lines.extend([
        "",
        "---",
        "_Submitted via PEP HUD built-in privacy-redacted Issue Reporter (no UID, player name, local path, or game frame included)._",
    ])
    body_md = "\n".join(body_lines)

    # Stable dedupe fingerprint ignores volatile timestamp so duplicate clicks collide cleanly
    dedupe_basis = json.dumps(
        {
            "category": norm_cat,
            "title": title,
            "summary": redacted_summary,
            "details": redacted_details,
            "logs": log_excerpt,
            "version": app_version,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    content_hash = sha256(dedupe_basis.encode("utf-8")).hexdigest()[:24]

    return DiagnosticPreview(
        category=norm_cat,
        title=title,
        labels=labels,
        body_markdown=body_md,
        diagnostic_json=diag_json,
        redacted_logs=redacted_logs,
        content_hash=content_hash,
        redaction_counts=total_counts,
    )


def export_redacted_diagnostic_zip(
    preview: DiagnosticPreview,
    target_dir: Path,
    *,
    consent_confirmed: bool = False,
) -> Path:
    """Export a strictly redacted diagnostic ZIP bundle after explicit user consent."""
    if not consent_confirmed:
        raise PermissionError("Explicit user preview & consent is required before exporting diagnostic bundle.")
    out_dir = Path(target_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    zip_path = out_dir / f"pep-hud-report-v{APP_VERSION}-{stamp}-{preview.content_hash[:8]}.zip"
    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("issue-preview.md", preview.body_markdown.encode("utf-8"))
        zf.writestr("diagnostic-summary.json", preview.diagnostic_json.encode("utf-8"))
        zf.writestr(
            "redacted-error-logs.txt",
            (preview.redacted_logs or "No warning/error entries recorded.\n").encode("utf-8"),
        )
    return zip_path


def build_prefilled_github_issue_url(
    preview: DiagnosticPreview,
    *,
    base_url: str = GITHUB_ISSUES_NEW_URL,
    max_body_chars: int = 3200,
) -> str:
    """Build a browser-safe pre-filled GitHub New Issue URL for offline/unauthenticated fallback."""
    body = preview.body_markdown
    if len(body) > max_body_chars:
        body = body[:max_body_chars].rstrip() + "\n\n...(truncated for URL length; attach exported redacted ZIP if needed)..."
    params = {
        "title": preview.title,
        "labels": ",".join(preview.labels),
        "body": body,
    }
    return f"{base_url}?{urllib_parse.urlencode(params)}"


# ---------------------------------------------------------------------------
# Windows DPAPI Encrypted Token Store (Zero Plaintext Secrets on Disk)
# ---------------------------------------------------------------------------


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_protect(raw: bytes) -> bytes:
    if sys.platform != "win32":
        raise OSError("Windows DPAPI is only available on win32.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = (
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    )
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (wintypes.HLOCAL,)
    kernel32.LocalFree.restype = wintypes.HLOCAL

    buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob), "PEPHUD.GitHubOAuth", None, None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob),
    ):
        raise OSError(f"CryptProtectData failed (err={ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(protected: bytes) -> bytes:
    if sys.platform != "win32":
        raise OSError("Windows DPAPI is only available on win32.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = (
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DATA_BLOB),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    )
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (wintypes.HLOCAL,)
    kernel32.LocalFree.restype = wintypes.HLOCAL

    buf = ctypes.create_string_buffer(protected, len(protected))
    in_blob = _DATA_BLOB(len(protected), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None,
        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob),
    ):
        raise OSError(f"CryptUnprotectData failed (err={ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


class DpapiTokenStore:
    """Stores a user-authorized GitHub OAuth token encrypted via Windows DPAPI."""

    def __init__(self, data_dir: Path) -> None:
        self.path = Path(data_dir).resolve() / DPAPI_TOKEN_FILENAME

    def has_token(self) -> bool:
        return bool(self.load())

    def load(self) -> str | None:
        if not self.path.is_file():
            return None
        try:
            blob = self.path.read_bytes()
            if not blob:
                return None
            raw = _dpapi_unprotect(blob).decode("utf-8").strip()
            return raw or None
        except Exception:
            return None

    def save(self, token: str) -> None:
        clean = str(token or "").strip()
        if not clean:
            self.clear()
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        protected = _dpapi_protect(clean.encode("utf-8"))
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(protected)
        os.replace(tmp, self.path)

    def clear(self) -> None:
        try:
            if self.path.exists():
                self.path.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# GitHub OAuth Device Flow + Issue Submission Client
# ---------------------------------------------------------------------------


def _default_http_post_json(
    url: str,
    payload: Mapping[str, Any],
    headers: Mapping[str, str],
    timeout: float = 15.0,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(dict(payload)).encode("utf-8")
    req_headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
        "User-Agent": f"PEP-HUD/{APP_VERSION}",
        **dict(headers),
    }
    req = urllib_request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            body = resp.read().decode("utf-8", errors="replace")
            return status, (json.loads(body) if body.strip() else {})
    except urllib_error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        parsed: dict[str, Any] = {}
        try:
            parsed = json.loads(body) if body.strip() else {}
        except ValueError:
            parsed = {"message": body[:300]}
        return int(exc.code), parsed
    except (urllib_error.URLError, TimeoutError, OSError) as exc:
        raise GitHubApiError(f"Service unavailable: {exc}") from exc


def _default_http_get_json(
    url: str,
    headers: Mapping[str, str],
    timeout: float,
) -> tuple[int, dict[str, Any]]:
    req_headers = {
        "Accept": "application/json",
        "User-Agent": f"PEP-HUD/{APP_VERSION}",
        **headers,
    }
    req = urllib_request.Request(url, headers=req_headers, method="GET")
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            body = resp.read().decode("utf-8", errors="replace")
            return status, (json.loads(body) if body.strip() else {})
    except urllib_error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
        try:
            parsed = json.loads(body) if body.strip() else {}
        except Exception:
            parsed = {"message": body[:300]}
        return int(exc.code), parsed if isinstance(parsed, dict) else {"message": str(parsed)}


def solve_pow_challenge(
    salt: str,
    difficulty: int,
    *,
    max_attempts: int = 2_000_000,
) -> str | None:
    """Solve a lightweight SHA-256 Proof-of-Work challenge (0 external deps, bounded CPU).

    Finds an integer ``nonce`` string such that
    ``sha256(f"{salt}:{nonce}".encode("utf-8")).hexdigest().startswith("0" * difficulty)``.
    Clamps difficulty to ``1..6`` (fails closed on abusive difficulty values).
    """
    if not isinstance(salt, str) or not salt.strip():
        return None
    try:
        diff = int(difficulty)
    except (TypeError, ValueError):
        return None
    if diff < 1 or diff > 6:
        return None
    prefix = "0" * diff
    salt_prefix = f"{salt.strip()}:".encode("utf-8")
    limit = max(1, min(int(max_attempts), 5_000_000))
    for nonce in range(limit):
        digest = sha256(salt_prefix + str(nonce).encode("ascii")).hexdigest()
        if digest.startswith(prefix):
            return str(nonce)
    return None


def fetch_and_solve_relay_pow(
    endpoint: str,
    *,
    headers: Mapping[str, str],
    timeout: float = 4.0,
    http_get_fn: Callable[[str, Mapping[str, str], float], tuple[int, dict[str, Any]]] | None = None,
    max_attempts: int = 2_000_000,
) -> dict[str, str] | None:
    """Fetch ``GET <endpoint>?challenge=1`` and solve invisible SHA-256 PoW anti-spam token.

    Fails open cleanly (returns ``None``) if the server returns 404/405/501 or is a
    legacy endpoint without PoW support so older deployments keep working.
    """
    sep = "&" if "?" in endpoint else "?"
    challenge_url = f"{endpoint}{sep}challenge=1"
    get_fn = http_get_fn or _default_http_get_json
    try:
        status, data = get_fn(challenge_url, headers, min(4.0, float(timeout)))
    except Exception:
        return None
    if status != 200 or not isinstance(data, Mapping):
        return None
    token = str(data.get("token") or "").strip()
    salt = str(data.get("salt") or "").strip()
    difficulty = data.get("difficulty")
    if not token or not salt or difficulty is None:
        return None
    nonce = solve_pow_challenge(salt, int(difficulty), max_attempts=max_attempts)
    if nonce is None:
        return None
    return {"token": token, "nonce": nonce}


FEEDBACK_TYPES: tuple[str, ...] = (
    "feature",
    "ui_ux",
    "performance",
    "other",
)


def build_feedback_preview(
    *,
    feedback_type: str = "feature",
    user_summary: str = "",
    user_details: str = "",
    data_dir: Path | None = None,
    app_root: Path | None = None,
    app_version: str = APP_VERSION,
    ui_language: str = "vi",
    extra_sensitive_terms: Sequence[str] = (),
) -> DiagnosticPreview:
    """Build a lightweight, strictly redacted Feedback / Suggestion payload (zero heavy logs)."""
    norm_type = str(feedback_type or "feature").strip().lower()
    if norm_type not in FEEDBACK_TYPES:
        norm_type = "other"

    sensitive = tuple(dict.fromkeys((*collect_sensitive_terms(data_dir), *extra_sensitive_terms)))
    counts: dict[str, int] = {}

    def _r(value: str) -> str:
        text_out, delta = redact_issue_text(
            redact_log_text(str(value or "")),
            sensitive_terms=sensitive,
            app_root=app_root,
            data_dir=data_dir,
        )
        for k, v in delta.items():
            counts[k] = counts.get(k, 0) + v
        return text_out

    clean_summary = _r(user_summary).strip() or "PEP HUD user feedback"
    clean_details = _r(user_details).strip()
    os_label = f"{platform.system()} {platform.release()} ({platform.machine() or 'x64'})".strip()
    ver = str(app_version or APP_VERSION).strip() or APP_VERSION
    lang = str(ui_language or "vi").strip() or "vi"
    type_tag = {
        "feature": "Feature Request",
        "ui_ux": "UI/UX Improvement",
        "performance": "Performance & Stability",
        "other": "General Feedback",
    }.get(norm_type, "Feedback")
    title = f"[Feedback · {type_tag}] {clean_summary[:100]}"
    body_lines = [
        f"### {type_tag}",
        clean_details or clean_summary,
        "",
        "### Environment",
        f"- **App Version**: `v{ver}`",
        f"- **OS**: `{os_label}`",
        f"- **UI Language**: `{lang}`",
        "",
        "_Submitted via PEP HUD 1-Click Feedback (strictly redacted; no logs or personal data attached)._",
    ]
    body_md = "\n".join(body_lines)
    diag_json = json.dumps(
        {
            "category": "feedback",
            "feedback_type": norm_type,
            "app_version": ver,
            "os": os_label,
            "ui_language": lang,
        },
        ensure_ascii=False,
        indent=2,
    )
    content_hash = sha256(
        json.dumps(
            {"category": "feedback", "feedback_type": norm_type, "title": title, "body": body_md},
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:16]
    return DiagnosticPreview(
        category="feedback",
        title=title,
        labels=("enhancement", "feedback"),
        body_markdown=body_md,
        diagnostic_json=diag_json,
        redacted_logs="",
        content_hash=content_hash,
        redaction_counts=counts,
    )


def build_feedback_fallback_url(preview: DiagnosticPreview) -> str:
    """Build a pre-filled GitHub New Issue URL labeled ``enhancement`` for offline/fallback feedback."""
    qs = urllib_parse.urlencode(
        {
            "labels": "enhancement",
            "title": preview.title[:160],
            "body": preview.body_markdown[:1800],
        }
    )
    return f"{GITHUB_ISSUES_NEW_URL}?{qs}"


def submit_issue_via_relay(
    preview: DiagnosticPreview,
    *,
    consent_confirmed: bool = True,
    is_crash: bool = False,
    app_version: str = APP_VERSION,
    relay_url: str | None = None,
    data_dir: Path | None = None,
    app_root: Path | None = None,
    extra_sensitive_terms: Sequence[str] = (),
    export_zip_bundle: bool = False,
    locale: str = "en",
    timeout: float = 15.0,
    http_post_fn: Callable[[str, Mapping[str, Any], Mapping[str, str], float], tuple[int, dict[str, Any]]] | None = None,
    http_get_fn: Callable[[str, Mapping[str, str], float], tuple[int, dict[str, Any]]] | None = None,
) -> IssueSubmitResult:
    """Submit a privacy-redacted report via the 1-click anonymous PEP HUD relay.

    Defense-in-depth: re-runs full client-side privacy redaction on title and body
    immediately before POSTing JSON ``{title, body, category, app_version, is_crash}``
    with header ``X-PEP-HUD-Client: pep-hud/<APP_VERSION>``.
    """
    if not consent_confirmed:
        raise PermissionError("Explicit user consent is required after reviewing the redacted preview.")

    endpoint = resolve_issue_relay_url(relay_url)
    if not endpoint:
        raise IssueRelayError(
            i18n_t("report_issue.relay_unavailable", locale),
            status_code=503,
            code="relay_unavailable",
        )

    sensitive = tuple(dict.fromkeys((*collect_sensitive_terms(data_dir), *extra_sensitive_terms)))
    safe_title, _ = redact_issue_text(
        preview.title, sensitive_terms=sensitive, app_root=app_root, data_dir=data_dir,
    )
    safe_body, _ = redact_issue_text(
        preview.body_markdown, sensitive_terms=sensitive, app_root=app_root, data_dir=data_dir,
    )
    raw_cat = str(preview.category or "").strip().lower()
    norm_cat = "feedback" if raw_cat == "feedback" else normalize_issue_category(preview.category)
    ver = str(app_version or APP_VERSION).strip() or APP_VERSION
    crash_flag = bool(is_crash or norm_cat == "crash")

    zip_path = (
        export_redacted_diagnostic_zip(
            preview, Path(data_dir).resolve() / "reports", consent_confirmed=True,
        )
        if (export_zip_bundle and data_dir is not None)
        else None
    )

    post_fn = http_post_fn or _default_http_post_json
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "X-PEP-HUD-Client": f"pep-hud/{ver}",
    }
    pow_solution: dict[str, str] | None = None
    if http_get_fn is not None or http_post_fn is None:
        pow_solution = fetch_and_solve_relay_pow(
            endpoint,
            headers={"X-PEP-HUD-Client": f"pep-hud/{ver}"},
            timeout=min(4.0, float(timeout)),
            http_get_fn=http_get_fn,
        )
    payload: dict[str, Any] = {
        "title": safe_title,
        "body": safe_body,
        "category": norm_cat,
        "app_version": ver,
        "is_crash": crash_flag,
    }
    if pow_solution is not None:
        payload["pow"] = pow_solution

    try:
        status, data = post_fn(endpoint, payload, headers, float(timeout))
    except GitHubApiError as exc:
        raise IssueRelayError(
            i18n_t("report_issue.relay_network_error", locale),
            status_code=exc.status_code,
            code="network_error",
        ) from exc
    except (urllib_error.URLError, TimeoutError, OSError) as exc:
        raise IssueRelayError(
            i18n_t("report_issue.relay_network_error", locale),
            status_code=None,
            code="network_error",
        ) from exc

    if status == 429:
        raise IssueRelayError(
            i18n_t("report_issue.relay_rate_limited", locale),
            status_code=429,
            code="rate_limited",
        )
    if status == 503 or status >= 500:
        raise IssueRelayError(
            i18n_t("report_issue.relay_unavailable", locale),
            status_code=status,
            code="relay_unavailable",
        )
    issue_url = str(data.get("issue_url") or data.get("html_url") or "").strip()
    ok_flag = data.get("ok")
    if status not in (200, 201) or (ok_flag is False) or not issue_url:
        detail = str(data.get("error") or data.get("message") or f"HTTP {status}")
        raise IssueRelayError(
            i18n_t("report_issue.relay_failed", locale, error=detail),
            status_code=status,
            code="rejected",
        )
    raw_num = data.get("issue_number", data.get("number"))
    issue_num = int(raw_num) if isinstance(raw_num, int) and not isinstance(raw_num, bool) else None
    return IssueSubmitResult(
        mode="relay",
        issue_url=issue_url,
        issue_number=issue_num,
        zip_path=zip_path,
    )


class GitHubIssueReporter:
    """Coordinates OAuth Device Flow, duplicate guard, API submit, and offline fallback."""

    def __init__(
        self,
        *,
        data_dir: Path,
        token_store: DpapiTokenStore | None = None,
        oauth_client_id: str | None = None,
        http_post_fn: Callable[[str, Mapping[str, Any], Mapping[str, str], float], tuple[int, dict[str, Any]]] | None = None,
        clock_fn: Callable[[], float] | None = None,
        dedupe_cooldown_seconds: float = 120.0,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.token_store = token_store or DpapiTokenStore(self.data_dir)
        self.oauth_client_id = resolve_github_oauth_client_id(oauth_client_id)
        self._http_post = http_post_fn or _default_http_post_json
        self._clock = clock_fn or time.monotonic
        self._dedupe_cooldown = max(5.0, float(dedupe_cooldown_seconds))
        self._in_flight_hashes: set[str] = set()
        self._submitted_cache: dict[str, tuple[float, str, int | None]] = {}

    def is_authenticated(self) -> bool:
        return bool(self.token_store.load())

    def sign_out(self) -> None:
        self.token_store.clear()

    def start_device_flow(self) -> DeviceAuthChallenge:
        """Initiate GitHub OAuth Device Flow (browser login, minimum issues scope)."""
        if not self.oauth_client_id:
            raise AuthRequiredError(
                "GitHub OAuth Client ID is not configured; use the Export ZIP + Browser Issue fallback."
            )
        status, data = self._http_post(
            f"{GITHUB_OAUTH_BASE}/login/device/code",
            {"client_id": self.oauth_client_id, "scope": GITHUB_OAUTH_SCOPE},
            {},
            15.0,
        )
        if status >= 400 or not data.get("device_code") or not data.get("user_code"):
            msg = str(data.get("error_description") or data.get("message") or f"HTTP {status}")
            raise GitHubApiError(f"Device auth initiation failed: {msg}", status_code=status)
        return DeviceAuthChallenge(
            device_code=str(data["device_code"]),
            user_code=str(data["user_code"]),
            verification_uri=str(data.get("verification_uri") or "https://github.com/login/device"),
            expires_in=max(60, int(data.get("expires_in") or 900)),
            interval=max(1, int(data.get("interval") or 5)),
        )

    def poll_device_token(self, challenge: DeviceAuthChallenge) -> str | None:
        """Single poll step for Device Flow; returns access token when approved, None while pending."""
        if not self.oauth_client_id:
            raise AuthRequiredError("GitHub OAuth Client ID is not configured.")
        status, data = self._http_post(
            f"{GITHUB_OAUTH_BASE}/login/oauth/access_token",
            {
                "client_id": self.oauth_client_id,
                "device_code": challenge.device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            {},
            15.0,
        )
        if status >= 500:
            raise GitHubApiError(f"GitHub auth service error (HTTP {status})", status_code=status)
        token = data.get("access_token")
        if isinstance(token, str) and token.strip():
            self.token_store.save(token.strip())
            return token.strip()
        err = str(data.get("error") or "").strip()
        if err in {"authorization_pending", "slow_down"}:
            return None
        if err in {"expired_token", "access_denied"}:
            raise AuthRequiredError(str(data.get("error_description") or err))
        raise GitHubApiError(str(data.get("error_description") or data.get("message") or f"OAuth error: {err or status}"), status_code=status)

    def submit_issue_via_relay(
        self,
        preview: DiagnosticPreview,
        *,
        consent_confirmed: bool,
        is_crash: bool = False,
        export_zip_bundle: bool = False,
        locale: str = "en",
        relay_url: str | None = None,
        app_root: Path | None = None,
        extra_sensitive_terms: Sequence[str] = (),
    ) -> IssueSubmitResult:
        """1-click anonymous issue submission via PEP HUD relay with duplicate guard."""
        if not consent_confirmed:
            raise PermissionError("Explicit user consent is required after reviewing the redacted preview.")

        now = float(self._clock())
        if preview.content_hash in self._in_flight_hashes:
            raise DuplicateSubmissionError(i18n_t("report_issue.duplicate_in_flight", locale))
        cached = self._submitted_cache.get(preview.content_hash)
        if cached is not None and (now - cached[0]) < self._dedupe_cooldown:
            raise DuplicateSubmissionError(
                i18n_t("report_issue.duplicate_submitted", locale),
                existing_url=cached[1],
            )

        self._in_flight_hashes.add(preview.content_hash)
        try:
            result = submit_issue_via_relay(
                preview,
                consent_confirmed=True,
                is_crash=is_crash,
                app_version=APP_VERSION,
                relay_url=relay_url,
                data_dir=self.data_dir,
                app_root=app_root,
                extra_sensitive_terms=extra_sensitive_terms,
                export_zip_bundle=export_zip_bundle,
                locale=locale,
                http_post_fn=self._http_post,
            )
            self._submitted_cache[preview.content_hash] = (
                float(self._clock()), result.issue_url, result.issue_number,
            )
            return result
        finally:
            self._in_flight_hashes.discard(preview.content_hash)

    def submit_issue(
        self,
        preview: DiagnosticPreview,
        *,
        consent_confirmed: bool,
        export_zip_bundle: bool = False,
        locale: str = "en",
    ) -> IssueSubmitResult:
        """Create a GitHub Issue via user's OAuth token with consent & duplicate-submit guard."""
        if not consent_confirmed:
            raise PermissionError("Explicit user consent is required after reviewing the redacted preview.")

        now = float(self._clock())
        if preview.content_hash in self._in_flight_hashes:
            raise DuplicateSubmissionError(i18n_t("report_issue.duplicate_in_flight", locale))
        cached = self._submitted_cache.get(preview.content_hash)
        if cached is not None and (now - cached[0]) < self._dedupe_cooldown:
            raise DuplicateSubmissionError(
                i18n_t("report_issue.duplicate_submitted", locale),
                existing_url=cached[1],
            )

        token = self.token_store.load()
        if not token:
            raise AuthRequiredError("GitHub OAuth sign-in is required before automatic submission.")

        self._in_flight_hashes.add(preview.content_hash)
        try:
            zip_path = (
                export_redacted_diagnostic_zip(
                    preview, self.data_dir / "reports", consent_confirmed=True,
                )
                if export_zip_bundle
                else None
            )
            status, data = self._http_post(
                f"{GITHUB_API_BASE}/repos/{GITHUB_OWNER}/{GITHUB_REPO}/issues",
                {
                    "title": preview.title,
                    "body": preview.body_markdown,
                    "labels": list(preview.labels),
                },
                {
                    "Authorization": f"Bearer {token}",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                15.0,
            )
            if status in (401, 403):
                # Revoked or insufficient token -> clear stored token and ask user to re-auth
                if status == 401:
                    self.token_store.clear()
                    raise AuthRequiredError("GitHub authorization expired; please sign in again.")
                msg = str(data.get("message") or f"HTTP {status}")
                raise GitHubApiError(f"GitHub rejected issue creation: {msg}", status_code=status)
            if status >= 400 or not data.get("html_url"):
                msg = str(data.get("message") or f"HTTP {status}")
                raise GitHubApiError(f"GitHub API error: {msg}", status_code=status)
            issue_url = str(data["html_url"])
            issue_num = int(data["number"]) if isinstance(data.get("number"), int) else None
            self._submitted_cache[preview.content_hash] = (float(self._clock()), issue_url, issue_num)
            return IssueSubmitResult(
                mode="github_api",
                issue_url=issue_url,
                issue_number=issue_num,
                zip_path=zip_path,
            )
        finally:
            self._in_flight_hashes.discard(preview.content_hash)

    def create_offline_fallback(
        self,
        preview: DiagnosticPreview,
        *,
        consent_confirmed: bool,
    ) -> IssueSubmitResult:
        """Offline / fallback path: export redacted ZIP and build pre-filled GitHub Issue URL."""
        zip_path = export_redacted_diagnostic_zip(
            preview,
            self.data_dir / "reports",
            consent_confirmed=consent_confirmed,
        )
        url = build_prefilled_github_issue_url(preview)
        return IssueSubmitResult(
            mode="offline_fallback",
            issue_url=url,
            issue_number=None,
            zip_path=zip_path,
        )


__all__ = [
    "AuthRequiredError",
    "DEFAULT_GITHUB_OAUTH_CLIENT_ID",
    "DEFAULT_ISSUE_CATEGORY",
    "DEFAULT_ISSUE_RELAY_URL",
    "FEEDBACK_TYPES",
    "build_feedback_fallback_url",
    "build_feedback_preview",
    "DeviceAuthChallenge",
    "DiagnosticPreview",
    "DpapiTokenStore",
    "DuplicateSubmissionError",
    "GITHUB_ISSUES_NEW_URL",
    "GITHUB_OAUTH_CLIENT_ID_ENV",
    "GITHUB_OAUTH_SCOPE",
    "GitHubApiError",
    "GitHubIssueReporter",
    "ISSUE_CATEGORIES",
    "ISSUE_RELAY_URL_ENV",
    "IssueRelayError",
    "IssueReporterError",
    "IssueSubmitResult",
    "LEGACY_ISSUE_CATEGORY_ALIASES",
    "build_prefilled_github_issue_url",
    "build_redacted_diagnostic_preview",
    "collect_sensitive_terms",
    "export_redacted_diagnostic_zip",
    "fetch_and_solve_relay_pow",
    "normalize_issue_category",
    "redact_issue_text",
    "resolve_github_oauth_client_id",
    "resolve_issue_relay_url",
    "solve_pow_challenge",
    "submit_issue_via_relay",
]
