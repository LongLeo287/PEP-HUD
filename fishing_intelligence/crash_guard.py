# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Automatic crash / unexpected-exit / startup-crash detection & privacy-safe recovery.

Design guarantees:
- Strictly read-only toward Petit Planet (zero game interaction or DB writes).
- Atomic JSON persistence (``tmp + fsync + os.replace``) inside portable ``data/``:
  - ``crash-sentinel.json`` tracks process lifecycle (``clean_exit: false -> true``).
  - ``pending-crash-report.json`` holds at most one strictly redacted crash record.
- Every crash marker passes through ``issue_reporter.redact_issue_text`` with local
  profile sensitive terms so UIDs, usernames, personal paths, tokens, and raw frames
  are never written to disk or displayed in dialogs.
- Zero infinite nag loops: pending markers & stale sentinels are consumed/archived
  immediately on pickup.
- 100% consent-gated: never submits or exports anything without explicit user consent.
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
import queue
import sys
import tempfile
import threading
import time
import traceback
from typing import Any, Callable, Final, Mapping
import webbrowser

from .app_paths import (
    CRASH_SENTINEL_NAME,
    OVERLAY_SETTINGS_NAME,
    PENDING_CRASH_REPORT_NAME,
    resolve_app_root,
)
from .error_log import (
    collect_error_log_entries,
    log_unhandled_exception,
)
from .i18n import APP_VERSION, DEFAULT_LANGUAGE, get_active_edition, normalize_language, t
from .issue_reporter import (
    AuthRequiredError,
    DiagnosticPreview,
    DuplicateSubmissionError,
    GitHubApiError,
    GitHubIssueReporter,
    IssueRelayError,
    build_redacted_diagnostic_preview,
    collect_sensitive_terms,
    redact_issue_text,
)

_LOG = logging.getLogger(__name__)

CRASH_SCHEMA_VERSION: Final[int] = 1
STARTUP_CRASH_WINDOW_SECONDS: Final[float] = 15.0
OVERLAY_FLASH_EXIT_WINDOW_SECONDS: Final[float] = 15.0

_PROCESS_QUERY_LIMITED_INFORMATION: Final[int] = 0x1000
_STILL_ACTIVE: Final[int] = 259
_ERROR_ACCESS_DENIED: Final[int] = 5

# Active global hook state (prevents duplicate hook stacking)
_HOOK_LOCK = threading.Lock()
_BASE_SYS_EXCEPTHOOK: Any = None
_BASE_THREADING_EXCEPTHOOK: Any = None
_ACTIVE_HOOK_STATE: dict[str, Any] = {}


@dataclass(frozen=True, slots=True)
class CrashReportRecord:
    """Strictly redacted crash / unexpected-exit record persisted across restarts."""

    crash_id: str
    component: str
    reason: str
    timestamp_utc: str
    app_version: str
    startup_crash: bool
    exception_type: str
    summary: str
    traceback_redacted: str
    exit_code: int | None = None
    uptime_seconds: float | None = None
    version: int = CRASH_SCHEMA_VERSION

    def to_mapping(self) -> dict[str, Any]:
        return {
            "version": CRASH_SCHEMA_VERSION,
            "crash_id": self.crash_id,
            "component": self.component,
            "reason": self.reason,
            "timestamp_utc": self.timestamp_utc,
            "app_version": self.app_version,
            "startup_crash": bool(self.startup_crash),
            "exception_type": self.exception_type,
            "summary": self.summary,
            "traceback_redacted": self.traceback_redacted,
            "exit_code": self.exit_code,
            "uptime_seconds": self.uptime_seconds,
        }

    @classmethod
    def from_mapping(cls, raw: object) -> "CrashReportRecord | None":
        if not isinstance(raw, Mapping):
            return None
        crash_id = str(raw.get("crash_id") or "").strip()
        component = str(raw.get("component") or "manager").strip() or "manager"
        reason = str(raw.get("reason") or "unhandled_exception").strip() or "unhandled_exception"
        ts = str(raw.get("timestamp_utc") or _utc_now_iso()).strip()
        ver = str(raw.get("app_version") or APP_VERSION).strip() or APP_VERSION
        exc_type = str(raw.get("exception_type") or "Crash").strip() or "Crash"
        summary = str(raw.get("summary") or "").strip()
        tb_text = str(raw.get("traceback_redacted") or "").strip()
        exit_raw = raw.get("exit_code")
        exit_code = int(exit_raw) if isinstance(exit_raw, int) and not isinstance(exit_raw, bool) else None
        up_raw = raw.get("uptime_seconds")
        uptime_seconds = (
            round(float(up_raw), 1)
            if isinstance(up_raw, (int, float)) and not isinstance(up_raw, bool)
            else None
        )
        if not crash_id:
            crash_id = _compute_crash_id(component, reason, exc_type, summary, tb_text)
        return cls(
            crash_id=crash_id,
            component=component,
            reason=reason,
            timestamp_utc=ts,
            app_version=ver,
            startup_crash=bool(raw.get("startup_crash", False)),
            exception_type=exc_type,
            summary=summary,
            traceback_redacted=tb_text,
            exit_code=exit_code,
            uptime_seconds=uptime_seconds,
        )

    def format_prefill(self, language: str = DEFAULT_LANGUAGE) -> tuple[str, str]:
        """Build localized, redacted (summary, details) strings for the Issue Reporter."""
        lang = normalize_language(language, default=DEFAULT_LANGUAGE)
        if self.reason == "unclean_prior_exit":
            base_summary = t("report_issue.crash_summary_prior", lang)
        elif self.reason in ("overlay_unexpected_exit", "overlay_flash_exit") or self.component == "overlay":
            base_summary = t("report_issue.crash_summary_overlay", lang)
        elif self.startup_crash or self.reason == "startup_crash":
            base_summary = t("report_issue.crash_summary_startup", lang)
        else:
            base_summary = t("report_issue.crash_summary_runtime", lang)

        short_summary = base_summary
        if self.exception_type and self.exception_type not in ("UncleanExit", "OverlayExitError", "Crash"):
            short_summary = f"{base_summary} ({self.exception_type})"
        elif self.exit_code is not None:
            short_summary = f"{base_summary} (exit {self.exit_code})"
        short_summary = short_summary[:110]

        detail_lines = [
            f"Component: {self.component}",
            f"Reason: {self.reason}",
            f"Timestamp (UTC): {self.timestamp_utc}",
            f"Startup crash: {'yes' if self.startup_crash else 'no'}",
        ]
        if self.exit_code is not None:
            detail_lines.append(f"Exit code: {self.exit_code}")
        if self.uptime_seconds is not None:
            detail_lines.append(f"Uptime: {self.uptime_seconds:.1f}s")
        if self.summary:
            detail_lines.extend(["", f"Error: {self.summary}"])
        if self.traceback_redacted:
            tb_trimmed = self.traceback_redacted.strip()
            if len(tb_trimmed) > 2200:
                tb_trimmed = "...(truncated)...\n" + tb_trimmed[-2150:]
            detail_lines.extend(["", "Traceback (redacted):", tb_trimmed])
        return short_summary, "\n".join(detail_lines)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _compute_crash_id(
    component: str,
    reason: str,
    exception_type: str,
    summary: str,
    tb_text: str,
) -> str:
    tail_line = ""
    for line in reversed((tb_text or "").splitlines()):
        stripped = line.strip()
        if stripped:
            tail_line = stripped[:160]
            break
    basis = f"{component}|{reason}|{exception_type}|{summary[:160]}|{tail_line}"
    return sha256(basis.encode("utf-8", errors="replace")).hexdigest()[:16]


def crash_sentinel_path(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / CRASH_SENTINEL_NAME


def pending_crash_report_path(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / PENDING_CRASH_REPORT_NAME


def last_crash_archive_path(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / "logs" / "last-crash-report.json"


def _atomic_write_json(target: Path, payload: Mapping[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.replace(tmp_name, target)
        except PermissionError:
            time.sleep(0.03)
            os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return dict(raw) if isinstance(raw, dict) else None
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def is_pid_alive(pid: int) -> bool:
    """Read-only check whether an OS process with ``pid`` is currently running."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if sys.platform == "win32":
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
            k32.GetExitCodeProcess.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.CloseHandle.restype = wintypes.BOOL

            handle = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                err = ctypes.get_last_error()
                return err == _ERROR_ACCESS_DENIED
            try:
                exit_code = wintypes.DWORD(0)
                ok = k32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                return bool(ok and exit_code.value == _STILL_ACTIVE)
            finally:
                k32.CloseHandle(handle)
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def is_manager_sentinel_alive(
    data_dir: Path,
    *,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> bool:
    """Return True if ``crash-sentinel.json`` indicates an active ManagerWindow process."""
    raw = _read_json_dict(crash_sentinel_path(data_dir))
    if raw is None:
        return False
    if str(raw.get("component") or "") != "manager":
        return False
    if raw.get("clean_exit") is True:
        return False
    pid = raw.get("pid")
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    alive_fn = pid_alive_fn or is_pid_alive
    return bool(alive_fn(pid))


def mark_process_started(
    data_dir: Path,
    *,
    component: str = "manager",
    pid: int | None = None,
) -> Path:
    """Atomically write ``crash-sentinel.json`` marking an active process run."""
    target = crash_sentinel_path(data_dir)
    payload = {
        "version": CRASH_SCHEMA_VERSION,
        "pid": int(os.getpid() if pid is None else pid),
        "started_at": _utc_now_iso(),
        "component": str(component or "manager"),
        "app_version": APP_VERSION,
        "clean_exit": False,
        "consumed": False,
    }
    _atomic_write_json(target, payload)
    return target


def mark_clean_exit(
    data_dir: Path,
    *,
    component: str = "manager",
    pid: int | None = None,
) -> Path:
    """Atomically update ``crash-sentinel.json`` with ``clean_exit: true``."""
    target = crash_sentinel_path(data_dir)
    my_pid = int(os.getpid() if pid is None else pid)
    existing = _read_json_dict(target)
    if existing is not None:
        existing_pid = existing.get("pid")
        existing_comp = str(existing.get("component") or "")
        if (
            isinstance(existing_pid, int)
            and existing_pid != my_pid
            and existing_comp == str(component or "manager")
            and is_pid_alive(existing_pid)
        ):
            # Another live instance owns this sentinel; do not overwrite it.
            return target
    started_at = (
        str(existing.get("started_at"))
        if isinstance(existing, dict) and existing.get("started_at")
        else _utc_now_iso()
    )
    payload = {
        "version": CRASH_SCHEMA_VERSION,
        "pid": my_pid,
        "started_at": started_at,
        "ended_at": _utc_now_iso(),
        "component": str(component or "manager"),
        "app_version": APP_VERSION,
        "clean_exit": True,
        "consumed": True,
    }
    _atomic_write_json(target, payload)
    return target


def build_redacted_crash_record(
    *,
    data_dir: Path | None,
    component: str,
    reason: str,
    exception_type: str,
    summary: str,
    traceback_text: str,
    startup_crash: bool = False,
    exit_code: int | None = None,
    uptime_seconds: float | None = None,
    app_root: Path | None = None,
) -> CrashReportRecord:
    """Construct a strictly redacted ``CrashReportRecord`` (zero PII/paths/UIDs)."""
    resolved_root = Path(app_root).resolve() if app_root is not None else resolve_app_root()
    resolved_data = Path(data_dir).resolve() if data_dir is not None else None
    sensitive = collect_sensitive_terms(resolved_data)

    safe_exc_type, _ = redact_issue_text(
        str(exception_type or "Crash").strip(),
        sensitive_terms=sensitive,
        app_root=resolved_root,
        data_dir=resolved_data,
    )
    safe_summary, _ = redact_issue_text(
        str(summary or "").strip(),
        sensitive_terms=sensitive,
        app_root=resolved_root,
        data_dir=resolved_data,
    )
    safe_tb, _ = redact_issue_text(
        str(traceback_text or "").strip(),
        sensitive_terms=sensitive,
        app_root=resolved_root,
        data_dir=resolved_data,
    )
    safe_summary = " ".join(safe_summary.splitlines()).strip()[:240]
    if len(safe_tb) > 8000:
        safe_tb = "...(truncated)...\n" + safe_tb[-7900:]
    crash_id = _compute_crash_id(component, reason, safe_exc_type, safe_summary, safe_tb)
    return CrashReportRecord(
        crash_id=crash_id,
        component=str(component or "manager"),
        reason=str(reason or "unhandled_exception"),
        timestamp_utc=_utc_now_iso(),
        app_version=APP_VERSION,
        startup_crash=bool(startup_crash),
        exception_type=safe_exc_type or "Crash",
        summary=safe_summary,
        traceback_redacted=safe_tb,
        exit_code=exit_code,
        uptime_seconds=round(float(uptime_seconds), 1) if uptime_seconds is not None else None,
    )


def write_pending_crash_report(data_dir: Path, record: CrashReportRecord) -> Path:
    """Atomically persist a strictly redacted ``pending-crash-report.json``."""
    target = pending_crash_report_path(data_dir)
    _atomic_write_json(target, record.to_mapping())
    return target


def record_exception_crash(
    data_dir: Path,
    *,
    source: str,
    exc_type,
    exc_value,
    exc_tb,
    component: str = "manager",
    app_root: Path | None = None,
    started_monotonic: float | None = None,
    reason: str | None = None,
) -> CrashReportRecord:
    """Log & atomically persist a redacted pending crash report for an exception."""
    try:
        log_unhandled_exception(source, exc_type, exc_value, exc_tb, data_dir=data_dir)
    except Exception:
        pass
    uptime = (
        max(0.0, time.monotonic() - float(started_monotonic))
        if started_monotonic is not None
        else None
    )
    is_startup = bool(uptime is not None and uptime <= STARTUP_CRASH_WINDOW_SECONDS)
    if reason is None:
        if is_startup:
            resolved_reason = "startup_crash"
        elif source == "tk":
            resolved_reason = "tk_callback_exception"
        elif source.startswith("thread"):
            resolved_reason = "thread_exception"
        else:
            resolved_reason = "unhandled_exception"
    else:
        resolved_reason = reason

    exc_name = getattr(exc_type, "__name__", None) or type(exc_value).__name__
    exc_msg = str(exc_value or "").strip()
    raw_summary = f"{exc_name}: {exc_msg}" if exc_msg else str(exc_name)
    raw_tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb)).strip()

    record = build_redacted_crash_record(
        data_dir=data_dir,
        component=component,
        reason=resolved_reason,
        exception_type=exc_name,
        summary=raw_summary,
        traceback_text=raw_tb,
        startup_crash=is_startup,
        uptime_seconds=uptime,
        app_root=app_root,
    )
    try:
        write_pending_crash_report(data_dir, record)
    except OSError:
        _LOG.warning("Could not write pending-crash-report.json")
    return record


def record_overlay_exit_crash(
    data_dir: Path,
    *,
    returncode: int | None,
    uptime_seconds: float | None,
    app_root: Path | None = None,
) -> CrashReportRecord:
    """Record a redacted crash report when the Overlay subprocess exits unexpectedly."""
    is_flash = bool(uptime_seconds is not None and uptime_seconds <= OVERLAY_FLASH_EXIT_WINDOW_SECONDS)
    reason = "overlay_flash_exit" if is_flash else "overlay_unexpected_exit"
    summary = (
        f"Overlay exited unexpectedly shortly after launch (exit code {returncode})"
        if is_flash
        else f"Overlay process terminated unexpectedly (exit code {returncode})"
    )
    recent_logs = ""
    try:
        logs_text, _cnt = collect_error_log_entries(Path(data_dir), max_lines=30)
        overlay_lines = [ln for ln in logs_text.splitlines() if "[Overlay]" in ln]
        recent_logs = "\n".join(overlay_lines[-20:]) if overlay_lines else logs_text
    except Exception:
        recent_logs = ""

    record = build_redacted_crash_record(
        data_dir=data_dir,
        component="overlay",
        reason=reason,
        exception_type="OverlayExitError",
        summary=summary,
        traceback_text=recent_logs,
        startup_crash=is_flash,
        exit_code=returncode,
        uptime_seconds=uptime_seconds,
        app_root=app_root,
    )
    try:
        write_pending_crash_report(data_dir, record)
    except OSError:
        _LOG.warning("Could not write pending-crash-report.json for overlay exit")
    return record


def _archive_crash_record(data_dir: Path, record: CrashReportRecord) -> None:
    try:
        _atomic_write_json(last_crash_archive_path(data_dir), record.to_mapping())
    except OSError:
        pass


def clear_pending_crash_report(
    data_dir: Path,
    *,
    expected_crash_id: str | None = None,
    archive: bool = True,
) -> bool:
    """Consume (archive + delete) ``pending-crash-report.json`` and stale dead-PID sentinel."""
    resolved_data = Path(data_dir).resolve()
    cleared = False
    pending = pending_crash_report_path(resolved_data)
    if pending.is_file():
        raw = _read_json_dict(pending)
        rec = CrashReportRecord.from_mapping(raw) if raw is not None else None
        if expected_crash_id is None or rec is None or rec.crash_id == expected_crash_id:
            if archive and rec is not None:
                _archive_crash_record(resolved_data, rec)
            try:
                pending.unlink()
                cleared = True
            except OSError:
                pass
    # Also mark any stale dead-PID crash-sentinel as consumed so dismissing a crash
    # dialog can never leave behind a fallback unclean_prior_exit marker.
    sentinel = crash_sentinel_path(resolved_data)
    raw_sent = _read_json_dict(sentinel)
    if (
        raw_sent is not None
        and raw_sent.get("clean_exit") is False
        and not raw_sent.get("consumed")
    ):
        recorded_pid = raw_sent.get("pid")
        my_pid = int(os.getpid())
        if isinstance(recorded_pid, int) and not isinstance(recorded_pid, bool) and recorded_pid != my_pid:
            if not is_pid_alive(recorded_pid):
                raw_sent["consumed"] = True
                try:
                    _atomic_write_json(sentinel, raw_sent)
                    cleared = True
                except OSError:
                    pass
    return cleared


def consume_pending_crash_report(
    data_dir: Path,
    *,
    current_pid: int | None = None,
    pid_alive_fn: Callable[[int], bool] | None = None,
) -> CrashReportRecord | None:
    """Check & immediately consume any pending crash marker or stale unclean sentinel.

    Guarantees a crash marker triggers AT MOST ONCE (prevents infinite nag loops).
    """
    resolved_data = Path(data_dir).resolve()
    my_pid = int(os.getpid() if current_pid is None else current_pid)
    alive_fn = pid_alive_fn or is_pid_alive

    # 1. Explicit pending-crash-report.json takes priority (contains redacted traceback)
    pending = pending_crash_report_path(resolved_data)
    if pending.is_file():
        raw_pending = _read_json_dict(pending)
        rec = CrashReportRecord.from_mapping(raw_pending) if raw_pending is not None else None
        if rec is not None:
            _archive_crash_record(resolved_data, rec)
        try:
            pending.unlink()
        except OSError:
            pass
        # Also mark any stale sentinel consumed so it doesn't fire a second time
        sentinel = crash_sentinel_path(resolved_data)
        raw_sent = _read_json_dict(sentinel)
        if raw_sent is not None and raw_sent.get("clean_exit") is False and not raw_sent.get("consumed"):
            raw_sent["consumed"] = True
            try:
                _atomic_write_json(sentinel, raw_sent)
            except OSError:
                pass
        if rec is not None:
            # Non-fatal live Tk UI callback exceptions from an older session (>10 min)
            # are already archived above; never nag again on a clean launch.
            if rec.reason == "tk_callback_exception" and rec.timestamp_utc:
                try:
                    ts = datetime.fromisoformat(rec.timestamp_utc.replace("Z", "+00:00"))
                    age_s = (datetime.now(timezone.utc) - ts).total_seconds()
                    if age_s > 600.0:
                        return None
                except Exception:
                    pass
            return rec

    # 2. Fallback: stale crash-sentinel.json (clean_exit == false and recorded PID dead)
    sentinel = crash_sentinel_path(resolved_data)
    raw_sent = _read_json_dict(sentinel)
    if raw_sent is None:
        return None
    if raw_sent.get("clean_exit") is not False:
        return None
    if raw_sent.get("consumed") is True:
        return None
    recorded_pid = raw_sent.get("pid")
    if not isinstance(recorded_pid, int) or isinstance(recorded_pid, bool) or recorded_pid <= 0:
        return None
    if recorded_pid == my_pid:
        return None
    if alive_fn(recorded_pid):
        return None

    # Stale unclean sentinel confirmed -> immediately mark consumed before returning
    raw_sent["consumed"] = True
    try:
        _atomic_write_json(sentinel, raw_sent)
    except OSError:
        pass

    comp = str(raw_sent.get("component") or "manager").strip() or "manager"
    started_at = str(raw_sent.get("started_at") or _utc_now_iso()).strip()
    recent_logs = ""
    try:
        recent_logs, _cnt = collect_error_log_entries(resolved_data, max_lines=30)
    except Exception:
        recent_logs = ""
    rec = build_redacted_crash_record(
        data_dir=resolved_data,
        component=comp,
        reason="unclean_prior_exit",
        exception_type="UncleanExit",
        summary=f"Previous {comp} run (started {started_at}) exited without a clean shutdown.",
        traceback_text=recent_logs,
        startup_crash=False,
    )
    _archive_crash_record(resolved_data, rec)
    return rec


def install_crash_hooks(
    data_dir: Path,
    *,
    component: str = "manager",
    app_root: Path | None = None,
    started_monotonic: float | None = None,
    on_crash_callback: Callable[[CrashReportRecord], None] | None = None,
) -> Callable[[], None]:
    """Install ``sys.excepthook`` and ``threading.excepthook`` with redacted crash capture.

    Returns a restore callable (useful for isolated tests). Safe to call repeatedly.
    """
    global _BASE_SYS_EXCEPTHOOK, _BASE_THREADING_EXCEPTHOOK
    resolved_data = Path(data_dir).resolve()
    resolved_root = Path(app_root).resolve() if app_root is not None else resolve_app_root()
    start_mono = float(time.monotonic() if started_monotonic is None else started_monotonic)

    with _HOOK_LOCK:
        if _BASE_SYS_EXCEPTHOOK is None:
            _BASE_SYS_EXCEPTHOOK = sys.excepthook
        if _BASE_THREADING_EXCEPTHOOK is None and hasattr(threading, "excepthook"):
            _BASE_THREADING_EXCEPTHOOK = threading.excepthook

        _ACTIVE_HOOK_STATE.clear()
        _ACTIVE_HOOK_STATE.update({
            "data_dir": resolved_data,
            "component": str(component or "manager"),
            "app_root": resolved_root,
            "started_monotonic": start_mono,
            "on_crash_callback": on_crash_callback,
        })

        def _sys_hook(exc_type, exc_value, exc_tb) -> None:
            if not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
                cfg = dict(_ACTIVE_HOOK_STATE)
                if cfg.get("data_dir") is not None:
                    try:
                        rec = record_exception_crash(
                            cfg["data_dir"],
                            source="sys",
                            exc_type=exc_type,
                            exc_value=exc_value,
                            exc_tb=exc_tb,
                            component=cfg.get("component", "manager"),
                            app_root=cfg.get("app_root"),
                            started_monotonic=cfg.get("started_monotonic"),
                        )
                        cb = cfg.get("on_crash_callback")
                        if callable(cb):
                            cb(rec)
                    except Exception:
                        pass
            if callable(_BASE_SYS_EXCEPTHOOK):
                _BASE_SYS_EXCEPTHOOK(exc_type, exc_value, exc_tb)

        sys.excepthook = _sys_hook

        if hasattr(threading, "excepthook"):
            def _thread_hook(args) -> None:
                exc_type = getattr(args, "exc_type", Exception)
                if not issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
                    cfg = dict(_ACTIVE_HOOK_STATE)
                    if cfg.get("data_dir") is not None:
                        try:
                            thread_name = getattr(getattr(args, "thread", None), "name", "worker")
                            rec = record_exception_crash(
                                cfg["data_dir"],
                                source=f"thread:{thread_name}",
                                exc_type=exc_type,
                                exc_value=getattr(args, "exc_value", None),
                                exc_tb=getattr(args, "exc_traceback", None),
                                component=cfg.get("component", "manager"),
                                app_root=cfg.get("app_root"),
                                started_monotonic=cfg.get("started_monotonic"),
                            )
                            cb = cfg.get("on_crash_callback")
                            if callable(cb):
                                cb(rec)
                        except Exception:
                            pass
                if callable(_BASE_THREADING_EXCEPTHOOK):
                    _BASE_THREADING_EXCEPTHOOK(args)

            threading.excepthook = _thread_hook

    def _restore() -> None:
        with _HOOK_LOCK:
            _ACTIVE_HOOK_STATE.clear()
            if _BASE_SYS_EXCEPTHOOK is not None:
                sys.excepthook = _BASE_SYS_EXCEPTHOOK
            if _BASE_THREADING_EXCEPTHOOK is not None and hasattr(threading, "excepthook"):
                threading.excepthook = _BASE_THREADING_EXCEPTHOOK

    return _restore


def is_interactive_desktop() -> bool:
    """Return True when running interactively on a desktop (not CI / headless / test)."""
    for env_key in (
        "CI",
        "GITHUB_ACTIONS",
        "PYTEST_CURRENT_TEST",
        "PEP_HUD_HEADLESS",
        "PEP_HUD_DISABLE_CRASH_DIALOG",
    ):
        val = os.environ.get(env_key, "").strip().lower()
        if val and val not in ("0", "false", "no"):
            return False
    if sys.platform != "win32" and not os.environ.get("DISPLAY"):
        return False
    return True


def _detect_saved_language(data_dir: Path | None) -> str:
    if data_dir is not None:
        settings_path = Path(data_dir).resolve() / OVERLAY_SETTINGS_NAME
        raw = _read_json_dict(settings_path)
        if raw is not None:
            for key in ("language", "locale"):
                val = raw.get(key)
                if isinstance(val, str) and val.strip():
                    return normalize_language(val, default=DEFAULT_LANGUAGE)
    return DEFAULT_LANGUAGE


def show_standalone_crash_dialog(
    record: CrashReportRecord,
    *,
    data_dir: Path,
    app_root: Path | None = None,
    language: str | None = None,
    open_url_fn: Callable[[str], bool] | None = None,
    reporter: GitHubIssueReporter | None = None,
    run_mainloop: bool = True,
    master=None,
):
    """Lightweight, ManagerWindow-independent Tk crash-report dialog (100% consent-gated).

    Used when PEP HUD hits a fatal startup or top-level crash before ``ManagerWindow``
    can render. Displays the redacted preview, consent toggle, and offers OAuth submit,
    offline ZIP + GitHub fallback, or Close.
    """
    import tkinter as tk
    from tkinter import ttk

    resolved_data = Path(data_dir).resolve()
    resolved_root = Path(app_root).resolve() if app_root is not None else resolve_app_root()
    lang = normalize_language(language or _detect_saved_language(resolved_data), default=DEFAULT_LANGUAGE)
    edition = get_active_edition()
    opener = open_url_fn or (lambda url: bool(webbrowser.open(url)))
    gh_reporter = reporter or GitHubIssueReporter(data_dir=resolved_data)

    owns_root = master is None
    win = tk.Tk() if owns_root else tk.Toplevel(master)
    win.title("PEP HUD")
    win.configure(bg="#FAF8F4")
    win.minsize(620, 520)
    win.geometry("680x580")

    # Once the standalone dialog opens, consume the matching pending marker so the
    # next normal launch will not nag again for this same crash.
    clear_pending_crash_report(resolved_data, expected_crash_id=record.crash_id, archive=True)

    init_summary, init_details = record.format_prefill(lang)
    summary_var = tk.StringVar(value=init_summary)
    consent_var = tk.BooleanVar(value=False)
    status_var = tk.StringVar(value="")
    ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
    state_box: dict[str, Any] = {"preview": None, "busy": False, "closed": False, "auth_cancel": None}

    def _close() -> None:
        if state_box["closed"]:
            return
        state_box["closed"] = True
        cancel_ev = state_box.get("auth_cancel")
        if cancel_ev is not None:
            cancel_ev.set()
        try:
            win.destroy()
        except Exception:
            pass

    win.protocol("WM_DELETE_WINDOW", _close)

    outer = tk.Frame(win, bg="#FAF8F4", bd=0, highlightthickness=0)
    outer.pack(fill="both", expand=True, padx=18, pady=14)

    tk.Label(
        outer,
        text=t("report_issue.crash_dialog_title", lang),
        bg="#FAF8F4",
        fg="#1F2937",
        font=("Segoe UI", 13, "bold"),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        outer,
        text=t("report_issue.crash_detected_banner", lang),
        bg="#FEF3C7",
        fg="#92400E",
        font=("Segoe UI", 9),
        anchor="w",
        justify="left",
        wraplength=620,
        padx=10,
        pady=6,
    ).pack(fill="x", pady=(6, 10))

    tk.Label(
        outer,
        text=t("report_issue.summary_label", lang),
        bg="#FAF8F4",
        fg="#374151",
        font=("Segoe UI", 9, "bold"),
        anchor="w",
    ).pack(fill="x")
    summary_entry = tk.Entry(
        outer,
        textvariable=summary_var,
        bg="#FFFFFF",
        fg="#1F2937",
        relief="solid",
        bd=1,
        font=("Segoe UI", 9),
    )
    summary_entry.pack(fill="x", pady=(3, 8))

    tk.Label(
        outer,
        text=t("report_issue.preview_label", lang),
        bg="#FAF8F4",
        fg="#374151",
        font=("Segoe UI", 9, "bold"),
        anchor="w",
    ).pack(fill="x")

    prev_frame = tk.Frame(outer, bg="#FFFFFF", bd=1, relief="solid")
    prev_frame.pack(fill="both", expand=True, pady=(3, 10))
    preview_text = tk.Text(
        prev_frame,
        height=13,
        wrap="word",
        bd=0,
        bg="#FFFFFF",
        fg="#1F2937",
        font=("Consolas", 8),
        padx=8,
        pady=6,
        state="disabled",
    )
    prev_scroll = ttk.Scrollbar(prev_frame, orient="vertical", command=preview_text.yview)
    preview_text.configure(yscrollcommand=prev_scroll.set)
    preview_text.pack(side="left", fill="both", expand=True)
    prev_scroll.pack(side="right", fill="y")

    def _refresh_preview(_e=None) -> DiagnosticPreview:
        prev = build_redacted_diagnostic_preview(
            category="crash",
            user_summary=summary_var.get(),
            user_details=init_details,
            data_dir=resolved_data,
            app_root=resolved_root,
            app_version=APP_VERSION,
            edition=edition,
            app_language=lang,
        )
        state_box["preview"] = prev
        preview_text.configure(state="normal")
        preview_text.delete("1.0", "end")
        preview_text.insert(
            "1.0",
            f"Title: {prev.title}\nLabels: {', '.join(prev.labels)}\n\n{prev.body_markdown}",
        )
        preview_text.configure(state="disabled")
        return prev

    summary_entry.bind("<KeyRelease>", _refresh_preview, add="+")

    consent_row = tk.Frame(outer, bg="#FAF8F4", bd=0, highlightthickness=0)
    consent_row.pack(fill="x", pady=(0, 6))
    consent_chk = tk.Canvas(
        consent_row,
        width=18,
        height=18,
        bg="#FAF8F4",
        bd=0,
        highlightthickness=0,
        takefocus=1,
        cursor="hand2",
    )
    consent_chk.pack(side="left", padx=(0, 8))

    def _redraw_consent(*_args) -> None:
        if not consent_chk.winfo_exists():
            return
        checked = bool(consent_var.get())
        consent_chk.delete("all")
        fill_hx = "#F5C451" if checked else "#FFFFFF"
        bdr_hx = "#D69A1F" if checked else "#C9B99F"
        consent_chk.create_rectangle(2, 2, 16, 16, fill=fill_hx, outline=bdr_hx, width=1.5)
        if checked:
            consent_chk.create_line(4, 9, 8, 13, 14, 5, fill="#261A0E", width=2.2)

    def _toggle_consent(_e=None):
        consent_var.set(not bool(consent_var.get()))
        _redraw_consent()
        return "break"

    consent_chk.bind("<Button-1>", _toggle_consent)
    consent_chk.bind("<space>", _toggle_consent)
    consent_chk.bind("<Return>", _toggle_consent)
    try:
        consent_var.trace_add("write", _redraw_consent)
    except Exception:
        pass
    consent_lbl = tk.Label(
        consent_row,
        text=t("report_issue.consent_label", lang),
        bg="#FAF8F4",
        fg="#1F2937",
        font=("Segoe UI", 9, "bold"),
        anchor="w",
        cursor="hand2",
    )
    consent_lbl.pack(side="left", fill="x", expand=True)
    consent_lbl.bind("<Button-1>", _toggle_consent)
    _redraw_consent()

    tk.Label(
        outer,
        textvariable=status_var,
        bg="#FAF8F4",
        fg="#B45309",
        font=("Segoe UI", 9),
        anchor="w",
        justify="left",
        wraplength=620,
    ).pack(fill="x", pady=(0, 4))

    issue_link_var = tk.StringVar(value="")
    issue_link_box: dict[str, str] = {"url": ""}

    def _open_created_issue(_e=None) -> None:
        if issue_link_box["url"]:
            opener(issue_link_box["url"])

    issue_link_lbl = tk.Label(
        outer,
        textvariable=issue_link_var,
        bg="#FAF8F4",
        fg="#1D4ED8",
        cursor="hand2",
        font=("Segoe UI", 9, "underline"),
        anchor="w",
        justify="left",
        wraplength=620,
    )
    issue_link_lbl.bind("<Button-1>", _open_created_issue)
    issue_link_lbl.pack(fill="x", pady=(0, 8))

    def _pump_queue() -> None:
        if state_box["closed"]:
            return
        while True:
            try:
                fn = ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception:
                pass
        if not state_box["closed"]:
            try:
                win.after(80, _pump_queue)
            except Exception:
                pass

    def _on_fallback() -> None:
        prev = _refresh_preview()
        if not bool(consent_var.get()):
            status_var.set(t("report_issue.consent_required", lang))
            return
        res = gh_reporter.create_offline_fallback(prev, consent_confirmed=True)
        fname = res.zip_path.name if res.zip_path is not None else "report.zip"
        status_var.set(t("report_issue.fallback_success", lang, filename=fname))
        if res.issue_url:
            opener(res.issue_url)

    def _on_submit() -> None:
        if state_box["busy"]:
            return
        prev = _refresh_preview()
        if not bool(consent_var.get()):
            status_var.set(t("report_issue.consent_required", lang))
            return
        state_box["busy"] = True
        submit_btn.configure(state="disabled")
        status_var.set(t("report_issue.submitting", lang))

        def _worker() -> None:
            try:
                res = gh_reporter.submit_issue_via_relay(
                    prev,
                    consent_confirmed=True,
                    is_crash=True,
                    locale=lang,
                    app_root=resolved_root,
                )

                def _ok(r=res) -> None:
                    state_box["busy"] = False
                    submit_btn.configure(state="normal")
                    status_var.set(
                        t("report_issue.submit_success", lang, number=r.issue_number or "?", url=r.issue_url)
                    )
                    issue_link_box["url"] = r.issue_url
                    issue_link_var.set(
                        f"#{r.issue_number} — {r.issue_url}" if r.issue_number else r.issue_url
                    )
                    win._issue_link_url = r.issue_url

                ui_queue.put(_ok)
            except DuplicateSubmissionError as exc:
                url = exc.existing_url or ""
                ui_queue.put(lambda u=url: (
                    state_box.__setitem__("busy", False),
                    submit_btn.configure(state="normal"),
                    status_var.set(t("report_issue.duplicate_blocked", lang, url=u)),
                ))
            except IssueRelayError as exc:
                msg = str(exc)
                ui_queue.put(lambda m=msg: (
                    state_box.__setitem__("busy", False),
                    submit_btn.configure(state="normal"),
                    status_var.set(m),
                ))
            except GitHubApiError as exc:
                msg = str(exc)
                ui_queue.put(lambda m=msg: (
                    state_box.__setitem__("busy", False),
                    submit_btn.configure(state="normal"),
                    status_var.set(t("report_issue.api_failed_fallback", lang, error=m)),
                ))

        threading.Thread(target=_worker, name="pep-crash-submit", daemon=True).start()

    footer = tk.Frame(outer, bg="#FAF8F4", bd=0, highlightthickness=0)
    footer.pack(fill="x")
    fallback_btn = ttk.Button(footer, text=t("report_issue.fallback_btn", lang), command=_on_fallback)
    fallback_btn.pack(side="left")
    close_btn = ttk.Button(footer, text=t("report_issue.close", lang), command=_close)
    close_btn.pack(side="right", padx=(8, 0))
    submit_btn = ttk.Button(footer, text=t("report_issue.submit_btn", lang), command=_on_submit)
    submit_btn.pack(side="right")

    win._summary_var = summary_var
    win._consent_var = consent_var
    win._status_var = status_var
    win._issue_link_var = issue_link_var
    win._issue_link_lbl = issue_link_lbl
    win._issue_link_url = ""
    win._preview_text = preview_text
    win._refresh_preview = _refresh_preview
    win._on_submit = _on_submit
    win._on_fallback = _on_fallback
    win._close = _close

    _refresh_preview()
    win.bind("<Escape>", lambda _e: _close())
    win.after(80, _pump_queue)
    if run_mainloop:
        win.mainloop()
    return win


__all__ = [
    "CRASH_SCHEMA_VERSION",
    "CRASH_SENTINEL_NAME",
    "CrashReportRecord",
    "OVERLAY_FLASH_EXIT_WINDOW_SECONDS",
    "PENDING_CRASH_REPORT_NAME",
    "STARTUP_CRASH_WINDOW_SECONDS",
    "build_redacted_crash_record",
    "clear_pending_crash_report",
    "consume_pending_crash_report",
    "crash_sentinel_path",
    "install_crash_hooks",
    "is_interactive_desktop",
    "is_manager_sentinel_alive",
    "is_pid_alive",
    "last_crash_archive_path",
    "mark_clean_exit",
    "mark_process_started",
    "pending_crash_report_path",
    "record_exception_crash",
    "record_overlay_exit_crash",
    "show_standalone_crash_dialog",
    "write_pending_crash_report",
]
