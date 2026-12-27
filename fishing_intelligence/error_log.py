# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Privacy-safe error logging, redaction, and log viewer helpers for PEP HUD.

All user-visible or copyable log text is strictly redacted:
- 9-digit game UIDs and explicit ``UID: ...`` / ``uid=...`` tokens -> ``UID:[REDACTED]``
- Windows profile user paths ``C:\\Users\\<name>\\`` -> ``C:\\Users\\<USER>\\``
"""

from __future__ import annotations

import atexit
import ctypes
from datetime import datetime, timezone
import faulthandler
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback
from typing import IO, Sequence

MANAGER_ERROR_LOG_NAME = "manager-error.log"
OVERLAY_LOG_NAME = "fishing-overlay.log"
UPDATER_LOG_NAME = "updater.log"
UPDATER_HOST_LOG_NAME = "updater-host.log"
CRASH_FAULTHANDLER_LOG_NAME = "crash.log"

ERROR_LOG_MAX_BYTES = 1_000_000
ERROR_LOG_BACKUP_COUNT = 2
CRASH_LOG_MAX_BYTES = 1_048_576  # 1 MiB
LOG_RETENTION_DAYS = 14
LOG_RETENTION_MAX_BYTES = 20 * 1024 * 1024  # 20 MiB

_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
_FAULTHANDLER_LOCK = threading.Lock()
_FAULTHANDLER_FILE: IO[str] | None = None
_FAULTHANDLER_PATH: Path | None = None
_FAULTHANDLER_ATEXIT_REGISTERED = False

# 1. Explicit UID labels (e.g. "UID: 123456789", "uid=123456789", "uid_locked uid=123456789")
_EXPLICIT_UID_RE = re.compile(
    r"(?i)\b(uid)\s*[:=]\s*['\"]?(\d{6,12})['\"]?"
)
# 2. Standalone 9-digit UIDs (Petit Planet UIDs are 9 digits), avoiding hex/paths/floats/ISO timestamps
_STANDALONE_9DIGIT_UID_RE = re.compile(r"(?<![0-9A-Za-z._:/\\-])\d{9}(?![0-9A-Za-z._-])")
# 3. Windows user profile folder names (supports spaces/dots in usernames, e.g. "Jane Doe.Work")
_WIN_USER_PATH_RE = re.compile(r"(?i)([A-Z]:[\\/]+Users[\\/]+)([^\\/\r\n\"'<>|]+)")
# 4. POSIX home paths and Windows UNC network share paths
_POSIX_HOME_PATH_RE = re.compile(r"(/(?:Users|home)/)([^/\r\n\"'<>|\s]+)")
_UNC_PATH_RE = re.compile(r"\\\\[A-Za-z0-9._-]+\\[^\s\"'<>|\r\n]+")
# 5. Auth tokens & raw image/frame dumps (base64 data URIs or serialized pixel buffers)
_LOG_TOKEN_RE = re.compile(
    r"(?i)\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{10,}\b|\bgithub_pat_[A-Za-z0-9_]{10,}\b|Bearer\s+[A-Za-z0-9._\-]{12,}"
)
_RAW_FRAME_DATA_URI_RE = re.compile(r"(?i)data:image/[a-z0-9.+-]+;base64,[A-Za-z0-9+/=]{16,}")
_RAW_FRAME_FIELD_RE = re.compile(
    r"(?i)\b(raw_frame|frame_payload|bgra_bytes|frame_bytes|screenshot_b64)\s*[:=]\s*[^\s\r\n]{8,}"
)

_ERROR_LINE_RE = re.compile(
    r"(?i)(\b(?:ERROR|CRITICAL|FATAL|WARNING|EXCEPTION|TRACEBACK)\b|Traceback \(most recent call last\):)"
)
_CONTINUATION_RE = re.compile(r'^(\s+|File "|[A-Za-z_][A-Za-z0-9_.]*Error:|[A-Za-z_][A-Za-z0-9_.]*Exception:)')


def redact_log_text(text: str) -> str:
    """Redact game UIDs, profile usernames, UNC/home paths, tokens, and raw frames."""
    if not text:
        return ""
    out = _RAW_FRAME_DATA_URI_RE.sub("[REDACTED_RAW_FRAME]", text)
    out = _RAW_FRAME_FIELD_RE.sub(lambda m: f"{m.group(1)}=[REDACTED_RAW_FRAME]", out)
    out = _LOG_TOKEN_RE.sub("[REDACTED_TOKEN]", out)
    out = _WIN_USER_PATH_RE.sub(lambda m: f"{m.group(1)}<USER>", out)
    out = _POSIX_HOME_PATH_RE.sub(lambda m: f"{m.group(1)}<USER>", out)
    out = _UNC_PATH_RE.sub("<UNC_PATH>", out)
    out = _EXPLICIT_UID_RE.sub("UID:[REDACTED]", out)
    out = _STANDALONE_9DIGIT_UID_RE.sub("UID:[REDACTED]", out)
    return out


class _RedactingFormatter(logging.Formatter):
    """Logging formatter that guarantees UIDs and profile usernames never hit manager-error.log."""

    def format(self, record: logging.LogRecord) -> str:
        return redact_log_text(super().format(record))


def crash_faulthandler_log_path(data_dir: Path) -> Path:
    return Path(data_dir).expanduser().resolve() / "logs" / CRASH_FAULTHANDLER_LOG_NAME


def _is_symlink_or_junction(path: Path) -> bool:
    """Return True if ``path`` is a symlink or Windows NTFS junction/reparse point."""
    try:
        if path.is_symlink() or os.path.islink(path):
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(path):
                return True
        except OSError:
            return True
    if sys.platform == "win32":
        try:
            attrs = int(ctypes.windll.kernel32.GetFileAttributesW(str(path)))
            if attrs != -1 and (attrs & _FILE_ATTRIBUTE_REPARSE_POINT):
                return True
        except Exception:
            pass
    return False


def disable_crash_faulthandler(*, clean_exit: bool = True) -> None:
    """Write optional clean-exit marker, disable faulthandler, and close crash.log cleanly."""
    global _FAULTHANDLER_FILE, _FAULTHANDLER_PATH
    with _FAULTHANDLER_LOCK:
        fh = _FAULTHANDLER_FILE
        _FAULTHANDLER_FILE = None
        _FAULTHANDLER_PATH = None
        if fh is None:
            return
        try:
            if faulthandler.is_enabled():
                faulthandler.disable()
        except Exception:
            pass
        if clean_exit:
            try:
                ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                fh.write(f"[{ts}] clean_exit pid={os.getpid()}\n")
                fh.flush()
            except Exception:
                pass
        try:
            fh.close()
        except Exception:
            pass


def enable_crash_faulthandler(
    data_dir: Path,
    *,
    max_bytes: int = CRASH_LOG_MAX_BYTES,
) -> Path | None:
    """Enable Python ``faulthandler`` writing native crash dumps to ``<data_dir>/logs/crash.log``.

    Rotates ``crash.log`` -> ``crash.log.1`` at ``max_bytes`` (default 1 MiB) and
    registers an ``atexit`` clean-exit marker so unexpected native C/C++/ONNX
    crashes are never silent.
    """
    global _FAULTHANDLER_FILE, _FAULTHANDLER_PATH, _FAULTHANDLER_ATEXIT_REGISTERED
    log_path = crash_faulthandler_log_path(data_dir)
    with _FAULTHANDLER_LOCK:
        if _FAULTHANDLER_FILE is not None and _FAULTHANDLER_PATH == log_path:
            return log_path
    disable_crash_faulthandler(clean_exit=False)
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if _is_symlink_or_junction(log_path.parent) or (log_path.exists() and _is_symlink_or_junction(log_path)):
            return None
        if log_path.is_file() and log_path.stat().st_size >= max(1024, int(max_bytes)):
            rotated = log_path.with_name(f"{CRASH_FAULTHANDLER_LOG_NAME}.1")
            if not _is_symlink_or_junction(rotated):
                try:
                    os.replace(log_path, rotated)
                except OSError:
                    pass
        fh = log_path.open("a", encoding="utf-8", errors="replace")
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        fh.write(f"[{ts}] session_start pid={os.getpid()}\n")
        fh.flush()
        faulthandler.enable(file=fh, all_threads=True)
        with _FAULTHANDLER_LOCK:
            _FAULTHANDLER_FILE = fh
            _FAULTHANDLER_PATH = log_path
            if not _FAULTHANDLER_ATEXIT_REGISTERED:
                atexit.register(disable_crash_faulthandler, clean_exit=True)
                _FAULTHANDLER_ATEXIT_REGISTERED = True
        return log_path
    except Exception:
        return None


def prune_old_logs(
    data_dir: Path,
    *,
    max_age_days: int = LOG_RETENTION_DAYS,
    max_total_bytes: int = LOG_RETENTION_MAX_BYTES,
    now_ts: float | None = None,
) -> list[Path]:
    """Prune aged or oversized logs in ``<data_dir>/logs/`` safely without touching symlinks/junctions.

    Always protects:
    - Today's and yesterday's log files (age < 2 days / calendar day >= yesterday).
    - Latest ``crash.log``.
    - Any symlink or Windows NTFS junction (strictly skipped, never followed or unlinked).
    """
    logs_dir = Path(data_dir).expanduser().resolve() / "logs"
    if not logs_dir.is_dir() or _is_symlink_or_junction(logs_dir):
        return []
    now = time.time() if now_ts is None else float(now_ts)
    age_cutoff = now - max(2, int(max_age_days)) * 86400.0
    protected_cutoff = now - 2 * 86400.0  # protect today & yesterday
    budget = max(1024, int(max_total_bytes))

    candidates: list[tuple[float, int, Path, bool]] = []
    total_bytes = 0

    for entry in sorted(logs_dir.iterdir(), key=lambda p: p.name.casefold()):
        if _is_symlink_or_junction(entry):
            continue
        try:
            st = entry.lstat()
        except OSError:
            continue
        # Only prune regular files (never directories or special nodes)
        if not entry.is_file():
            continue
        name_low = entry.name.casefold()
        if not (name_low.endswith(".log") or ".log." in name_low):
            continue
        mtime = float(st.st_mtime)
        size = max(0, int(st.st_size))
        total_bytes += size
        protected = (
            name_low == CRASH_FAULTHANDLER_LOG_NAME
            or mtime >= protected_cutoff
        )
        candidates.append((mtime, size, entry, protected))

    deleted: list[Path] = []
    remaining: list[tuple[float, int, Path, bool]] = []

    # Phase 1: remove non-protected logs older than max_age_days
    for mtime, size, entry, protected in candidates:
        if not protected and mtime < age_cutoff:
            try:
                entry.unlink()
                deleted.append(entry)
                total_bytes = max(0, total_bytes - size)
                continue
            except OSError:
                pass
        remaining.append((mtime, size, entry, protected))

    # Phase 2: if total log size still exceeds budget, prune oldest non-protected logs first
    if total_bytes > budget:
        for mtime, size, entry, protected in sorted(remaining, key=lambda item: item[0]):
            if total_bytes <= budget:
                break
            if protected:
                continue
            try:
                entry.unlink()
                deleted.append(entry)
                total_bytes = max(0, total_bytes - size)
            except OSError:
                pass

    return deleted


def manager_error_log_path(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / "logs" / MANAGER_ERROR_LOG_NAME


def close_manager_error_logging(data_dir: Path | None = None) -> None:
    """Flush, close, and detach manager error log handlers (optionally matching ``data_dir``)."""
    logger = logging.getLogger("fishing_intelligence")
    target = str(manager_error_log_path(data_dir).resolve()) if data_dir is not None else None
    for existing in list(logger.handlers):
        if not getattr(existing, "_pep_hud_error_log_handler", False):
            continue
        if target is not None and getattr(existing, "baseFilename", None) != target:
            continue
        logger.removeHandler(existing)
        try:
            existing.flush()
        except Exception:
            pass
        try:
            existing.close()
        except Exception:
            pass


def configure_manager_error_logging(data_dir: Path) -> Path:
    """Attach a rotating UTF-8 error log handler under ``<data_dir>/logs/manager-error.log``."""
    log_path = manager_error_log_path(data_dir)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("fishing_intelligence")
    resolved_str = str(log_path.resolve())
    for existing in list(logger.handlers):
        if not getattr(existing, "_pep_hud_error_log_handler", False):
            continue
        if getattr(existing, "baseFilename", None) == resolved_str:
            return log_path
        logger.removeHandler(existing)
        try:
            existing.close()
        except Exception:
            pass
    handler = RotatingFileHandler(
        log_path,
        maxBytes=ERROR_LOG_MAX_BYTES,
        backupCount=ERROR_LOG_BACKUP_COUNT,
        encoding="utf-8",
        delay=True,
    )
    handler._pep_hud_error_log_handler = True  # type: ignore[attr-defined]
    handler.setLevel(logging.WARNING)
    handler.setFormatter(_RedactingFormatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.WARNING:
        logger.setLevel(logging.INFO)
    return log_path


def log_unhandled_exception(
    source: str,
    exc_type,
    exc_value,
    exc_tb,
    *,
    data_dir: Path | None = None,
) -> None:
    """Record an unhandled exception (redacted) into ``manager-error.log``."""
    formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb)).strip()
    safe_msg = redact_log_text(f"[{source}] Unhandled exception:\n{formatted}")
    if data_dir is not None:
        try:
            configure_manager_error_logging(data_dir)
        except OSError:
            pass
    logging.getLogger("fishing_intelligence.manager_window").error("%s", safe_msg)


def _extract_relevant_lines(path: Path, *, source_tag: str, include_all_non_empty: bool = False) -> list[str]:
    if not path.is_file():
        return []
    try:
        raw_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    entries: list[str] = []
    in_trace = False
    for raw in raw_lines:
        stripped = raw.strip()
        if not stripped:
            in_trace = False
            continue
        if include_all_non_empty:
            entries.append(f"[{source_tag}] {redact_log_text(raw)}")
            continue
        if _ERROR_LINE_RE.search(raw):
            entries.append(f"[{source_tag}] {redact_log_text(raw)}")
            in_trace = "traceback" in stripped.casefold() or "unhandled exception" in stripped.casefold()
        elif in_trace and _CONTINUATION_RE.match(raw):
            entries.append(f"[{source_tag}] {redact_log_text(raw)}")
        else:
            in_trace = False
    return entries


def collect_error_log_entries(
    data_dir: Path,
    *,
    max_lines: int = 300,
) -> tuple[str, int]:
    """Collect redacted warnings/errors from Manager, Overlay, and Auto-Updater logs.

    Returns ``(formatted_text, entry_count)``. When no errors exist, returns ``("", 0)``.
    """
    logs_dir = Path(data_dir).resolve() / "logs"
    if not logs_dir.is_dir():
        return "", 0

    collected: list[str] = []
    sources: Sequence[tuple[str, str, bool]] = (
        (MANAGER_ERROR_LOG_NAME, "Manager", False),
        (OVERLAY_LOG_NAME, "Overlay", False),
        (UPDATER_LOG_NAME, "Updater", False),
        (UPDATER_HOST_LOG_NAME, "UpdaterHost", True),
    )
    for filename, tag, all_lines in sources:
        collected.extend(_extract_relevant_lines(logs_dir / filename, source_tag=tag, include_all_non_empty=all_lines))

    if not collected:
        return "", 0
    limit = max(20, int(max_lines))
    trimmed = collected[-limit:]
    return "\n".join(trimmed), len(trimmed)


def clear_error_logs(data_dir: Path) -> int:
    """Clear/truncate log files inside ``<data_dir>/logs/`` cleanly (never touches DBs or settings)."""
    logs_dir = Path(data_dir).resolve() / "logs"
    if not logs_dir.is_dir():
        return 0
    cleared = 0
    for item in sorted(logs_dir.iterdir()):
        if not item.is_file():
            continue
        name_low = item.name.casefold()
        if not (name_low.endswith(".log") or ".log." in name_low):
            continue
        try:
            # Truncate in place first so active RotatingFileHandlers stay valid on Windows
            with item.open("w", encoding="utf-8") as fh:
                fh.truncate(0)
            cleared += 1
        except OSError:
            try:
                item.unlink()
                cleared += 1
            except OSError:
                pass
    return cleared


def install_global_exception_hooks(data_dir: Path) -> None:
    """Install safe sys/threading excepthooks forwarding crashes to ``manager-error.log``."""
    prev_sys = sys.excepthook

    def _sys_hook(exc_type, exc_value, exc_tb):
        try:
            log_unhandled_exception("sys", exc_type, exc_value, exc_tb, data_dir=data_dir)
        except Exception:
            pass
        if callable(prev_sys):
            prev_sys(exc_type, exc_value, exc_tb)

    sys.excepthook = _sys_hook
    prev_thread = getattr(threading, "excepthook", None)
    if prev_thread is not None:
        def _thread_hook(args):
            try:
                log_unhandled_exception(
                    f"thread:{getattr(args.thread, 'name', 'worker')}",
                    args.exc_type,
                    args.exc_value,
                    args.exc_traceback,
                    data_dir=data_dir,
                )
            except Exception:
                pass
            prev_thread(args)

        threading.excepthook = _thread_hook


__all__ = [
    "MANAGER_ERROR_LOG_NAME",
    "OVERLAY_LOG_NAME",
    "UPDATER_HOST_LOG_NAME",
    "UPDATER_LOG_NAME",
    "clear_error_logs",
    "close_manager_error_logging",
    "collect_error_log_entries",
    "configure_manager_error_logging",
    "install_global_exception_hooks",
    "log_unhandled_exception",
    "manager_error_log_path",
    "redact_log_text",
]
