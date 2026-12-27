# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Safe, allowlisted, confirmation-gated local cleanup for PEP HUD portable storage.

Guarantees:
- Never deletes anything automatically by default (default retention = ``0`` /
  "Do not delete").
- Every deletion action requires explicit ``confirmed=True``; otherwise it is a
  guaranteed no-op.
- Strictly stays inside the active portable data directory, rejecting ``..``
  segments, symlinks, and Windows reparse points/junctions.
- Only targets explicit allowlisted cache/temp/log artifacts and ended
  ``process_sessions`` / orphaned ended ``status_sessions`` rows older than the
  selected retention period.
- Records only redacted local diagnostic summaries (no UIDs, player names,
  local/UNC paths, or raw DB contents).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import fnmatch
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
from typing import Any, Final, Mapping

from .app_paths import (
    CLEANUP_DIAGNOSTIC_LOG_NAME,
    CLEANUP_SETTINGS_NAME,
    HISTORY_DB_NAME,
)
from .error_log import redact_log_text

CLEANUP_SCHEMA_VERSION: Final[int] = 1
RETENTION_CHOICES: Final[tuple[int, ...]] = (0, 7, 15, 30)
DEFAULT_RETENTION_DAYS: Final[int] = 0

CACHE_DIR_ALLOWLIST: Final[tuple[str, ...]] = (
    "cache",
    "icon-cache",
    "preview-cache",
    "__pycache__",
)
TEMP_DIR_ALLOWLIST: Final[tuple[str, ...]] = (
    "tmp",
    "temp",
    "staging",
    "downloads",
)
TEMP_ROOT_FILE_PATTERNS: Final[tuple[str, ...]] = (
    "*.tmp",
    "*.part",
    "*.partial",
    ".pep_hud_probe_*",
)
_PROTECTED_SUFFIXES: Final[frozenset[str]] = frozenset({
    ".sqlite3",
    ".sqlite3-wal",
    ".sqlite3-shm",
    ".db",
    ".bak",
    ".json",
    ".zip",
})
_FILE_ATTRIBUTE_REPARSE_POINT: Final[int] = 0x0400


@dataclass(frozen=True, slots=True)
class CleanupSettings:
    """User-configured retention choice (default ``0`` = Do not delete)."""

    retention_days: int = DEFAULT_RETENTION_DAYS

    def to_mapping(self) -> dict[str, Any]:
        return {
            "version": CLEANUP_SCHEMA_VERSION,
            "retention_days": normalize_retention_days(self.retention_days),
        }

    @classmethod
    def from_mapping(cls, raw: object) -> "CleanupSettings":
        if not isinstance(raw, Mapping):
            return cls()
        return cls(retention_days=normalize_retention_days(raw.get("retention_days", DEFAULT_RETENTION_DAYS)))


@dataclass(frozen=True, slots=True)
class CleanupPreview:
    """Read-only estimate of allowlisted artifacts eligible for cleanup."""

    cache_files: int = 0
    cache_bytes: int = 0
    temp_files: int = 0
    temp_bytes: int = 0
    expired_log_files: int = 0
    expired_log_bytes: int = 0
    expired_history_sessions: int = 0
    retention_days: int = DEFAULT_RETENTION_DAYS


@dataclass(frozen=True, slots=True)
class CleanupResult:
    """Outcome of a local cleanup operation (safe to serialize in diagnostics)."""

    action: str
    confirmed: bool
    retention_days: int = DEFAULT_RETENTION_DAYS
    files_deleted: int = 0
    bytes_freed: int = 0
    history_sessions_deleted: int = 0
    history_events_deleted: int = 0
    skipped_count: int = 0
    skipped_reason: str | None = None
    diagnostic_recorded: bool = False

    def to_diagnostic_mapping(self, *, timestamp_utc: str) -> dict[str, Any]:
        return {
            "timestamp_utc": timestamp_utc,
            "action": self.action,
            "confirmed": bool(self.confirmed),
            "retention_days": int(self.retention_days),
            "files_deleted": int(self.files_deleted),
            "bytes_freed": int(self.bytes_freed),
            "history_sessions_deleted": int(self.history_sessions_deleted),
            "history_events_deleted": int(self.history_events_deleted),
            "skipped_count": int(self.skipped_count),
            "skipped_reason": redact_log_text(self.skipped_reason) if self.skipped_reason else None,
        }


def normalize_retention_days(value: object) -> int:
    """Normalize retention choice to one of ``0`` (never), ``7``, ``15``, or ``30``."""
    if value is None or isinstance(value, bool):
        return DEFAULT_RETENTION_DAYS
    token = str(value).strip().casefold()
    if token in {"", "0", "none", "never", "off", "keep", "do_not_delete", "do not delete"}:
        return 0
    try:
        parsed = int(token)
    except ValueError:
        return DEFAULT_RETENTION_DAYS
    return parsed if parsed in RETENTION_CHOICES else DEFAULT_RETENTION_DAYS


def cleanup_settings_path(data_dir: Path) -> Path:
    return Path(data_dir).resolve() / CLEANUP_SETTINGS_NAME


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


def load_cleanup_settings(data_dir: Path) -> CleanupSettings:
    """Load persisted retention settings safely (defaults to ``Do not delete``)."""
    path = cleanup_settings_path(data_dir)
    if not path.is_file():
        return CleanupSettings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        if isinstance(exc, (ValueError, TypeError, json.JSONDecodeError)):
            from .app_paths import preserve_corrupt_json

            preserve_corrupt_json(path)
        return CleanupSettings()
    return CleanupSettings.from_mapping(raw)


def save_cleanup_settings(data_dir: Path, settings: CleanupSettings) -> CleanupSettings:
    """Persist retention choice atomically without deleting any files."""
    normalized = CleanupSettings(retention_days=normalize_retention_days(settings.retention_days))
    _atomic_write_json(cleanup_settings_path(data_dir), normalized.to_mapping())
    return normalized


# ---------------------------------------------------------------------------
# Strict Containment & Symlink / Reparse-Point Guard
# ---------------------------------------------------------------------------


def _is_link_or_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & _FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    return False


def _is_safe_child(candidate: Path, root: Path) -> bool:
    """Verify ``candidate`` strictly resides inside ``root`` without symlinks/junctions."""
    try:
        resolved_root = Path(root).resolve(strict=True)
    except OSError:
        return False

    # Reject explicit traversal tokens on relative expressions.
    if not candidate.is_absolute() and ".." in candidate.parts:
        return False

    check_path = candidate if candidate.is_absolute() else (resolved_root / candidate)
    # Check symlink/reparse on target and every intermediate parent up to root.
    cur = check_path
    while True:
        try:
            if cur.resolve(strict=False) == resolved_root:
                break
        except OSError:
            return False
        if cur.exists() or cur.is_symlink():
            if _is_link_or_reparse(cur):
                return False
        parent = cur.parent
        if parent == cur:
            return False
        cur = parent

    try:
        resolved_target = check_path.resolve(strict=False)
    except OSError:
        return False
    return resolved_target != resolved_root and resolved_target.is_relative_to(resolved_root)


def _is_protected_filename(name: str) -> bool:
    low = name.casefold()
    return any(low.endswith(suf) for suf in _PROTECTED_SUFFIXES)


def _is_allowlisted_temp_root_file(name: str) -> bool:
    low = name.casefold()
    if _is_protected_filename(low):
        return False
    return any(fnmatch.fnmatchcase(low, pat.casefold()) for pat in TEMP_ROOT_FILE_PATTERNS)


def _is_log_filename(name: str) -> bool:
    low = name.casefold()
    if low == CLEANUP_DIAGNOSTIC_LOG_NAME.casefold():
        return False
    return low.endswith(".log") or ".log." in low


def _iter_safe_dir_files(target_dir: Path, root: Path) -> tuple[list[Path], list[Path], int]:
    """Walk ``target_dir`` without following links; returns ``(files, dirs_bottom_up, skipped)``."""
    if not target_dir.exists() and not target_dir.is_symlink():
        return [], [], 0
    if not _is_safe_child(target_dir, root) or _is_link_or_reparse(target_dir) or not target_dir.is_dir():
        return [], [], 1

    files: list[Path] = []
    dirs: list[Path] = []
    skipped = 0
    stack: list[Path] = [target_dir]
    visited: list[Path] = []
    while stack:
        cur = stack.pop()
        if not _is_safe_child(cur, root) or _is_link_or_reparse(cur):
            skipped += 1
            continue
        visited.append(cur)
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    p = Path(entry.path)
                    if not _is_safe_child(p, root) or _is_link_or_reparse(p):
                        skipped += 1
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(p)
                        elif entry.is_file(follow_symlinks=False):
                            files.append(p)
                    except OSError:
                        skipped += 1
        except OSError:
            skipped += 1
    dirs = list(reversed(visited))
    return files, dirs, skipped


def _delete_files_and_empty_dirs(
    files: list[Path],
    dirs_bottom_up: list[Path],
    root: Path,
) -> tuple[int, int, int]:
    deleted = 0
    freed = 0
    skipped = 0
    for file_path in files:
        if not _is_safe_child(file_path, root) or _is_link_or_reparse(file_path):
            skipped += 1
            continue
        try:
            size = int(os.lstat(file_path).st_size)
            file_path.unlink()
            deleted += 1
            freed += max(0, size)
        except OSError:
            skipped += 1
    for dir_path in dirs_bottom_up:
        if not _is_safe_child(dir_path, root) or _is_link_or_reparse(dir_path):
            continue
        try:
            dir_path.rmdir()
        except OSError:
            pass
    return deleted, freed, skipped


def _record_cleanup_diagnostic(data_dir: Path, result: CleanupResult) -> bool:
    """Append a strictly redacted local diagnostic entry under ``<data_dir>/logs/``."""
    base = Path(data_dir).resolve()
    if not base.is_dir():
        return False
    logs_dir = base / "logs"
    try:
        if logs_dir.exists() and (not _is_safe_child(logs_dir, base) or _is_link_or_reparse(logs_dir)):
            return False
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = logs_dir / CLEANUP_DIAGNOSTIC_LOG_NAME
        if not _is_safe_child(log_path, base):
            return False
        if log_path.exists() and _is_link_or_reparse(log_path):
            return False
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        line = redact_log_text(json.dumps(result.to_diagnostic_mapping(timestamp_utc=stamp), ensure_ascii=False))
        with log_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
        return True
    except OSError:
        return False


def _with_diagnostic(data_dir: Path, result: CleanupResult) -> CleanupResult:
    recorded = _record_cleanup_diagnostic(data_dir, result)
    return CleanupResult(
        action=result.action,
        confirmed=result.confirmed,
        retention_days=result.retention_days,
        files_deleted=result.files_deleted,
        bytes_freed=result.bytes_freed,
        history_sessions_deleted=result.history_sessions_deleted,
        history_events_deleted=result.history_events_deleted,
        skipped_count=result.skipped_count,
        skipped_reason=result.skipped_reason,
        diagnostic_recorded=recorded,
    )


# ---------------------------------------------------------------------------
# History DB Retention Helpers (FK-Safe, Ended Sessions Only)
# ---------------------------------------------------------------------------


def _count_expired_history_sessions(db_path: Path, cutoff_iso: str) -> int:
    if not db_path.is_file():
        return 0
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=2.0)
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "process_sessions" not in tables:
            return 0
        row = con.execute(
            "SELECT COUNT(*) FROM process_sessions WHERE ended_at IS NOT NULL AND ended_at < ?",
            (cutoff_iso,),
        ).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


def _prune_expired_history_sessions(db_path: Path, cutoff_iso: str) -> tuple[int, int]:
    """Delete only ended sessions older than ``cutoff_iso`` in FK-safe order."""
    if not db_path.is_file():
        return 0, 0
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(str(db_path), timeout=5.0)
        con.execute("PRAGMA foreign_keys=ON")
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if "process_sessions" not in tables:
            return 0, 0
        target_sids = [
            str(r[0])
            for r in con.execute(
                "SELECT session_id FROM process_sessions WHERE ended_at IS NOT NULL AND ended_at < ?",
                (cutoff_iso,),
            ).fetchall()
        ]
        target_status_ids: list[str] = []
        if "status_sessions" in tables:
            target_status_ids = [
                str(r[0])
                for r in con.execute(
                    "SELECT status_session_id FROM status_sessions WHERE ended_at IS NOT NULL AND ended_at < ?",
                    (cutoff_iso,),
                ).fetchall()
            ]
        if not target_sids and not target_status_ids:
            return 0, 0

        events_deleted = 0
        with con:
            if target_sids:
                ph = ",".join("?" for _ in target_sids)
                if "overlay_render_cursors" in tables:
                    con.execute(f"DELETE FROM overlay_render_cursors WHERE session_id IN ({ph})", target_sids)
                if "overlay_render_outbox" in tables:
                    con.execute(f"DELETE FROM overlay_render_outbox WHERE session_id IN ({ph})", target_sids)
                if "uncertain_events" in tables:
                    con.execute(f"DELETE FROM uncertain_events WHERE session_id IN ({ph})", target_sids)
                if "banner_continuity" in tables:
                    con.execute(f"DELETE FROM banner_continuity WHERE session_id IN ({ph})", target_sids)
                if "farm_timer_runs" in tables:
                    con.execute(f"DELETE FROM farm_timer_runs WHERE session_id IN ({ph})", target_sids)
                if "session_metrics" in tables:
                    con.execute(f"DELETE FROM session_metrics WHERE session_id IN ({ph})", target_sids)
                if "accepted_events" in tables:
                    cur = con.execute(f"DELETE FROM accepted_events WHERE session_id IN ({ph})", target_sids)
                    events_deleted = max(0, int(cur.rowcount or 0))
                con.execute(f"DELETE FROM process_sessions WHERE session_id IN ({ph})", target_sids)

            if target_status_ids and "status_sessions" in tables:
                safe_status_ids: list[str] = []
                for status_id in target_status_ids:
                    referenced = False
                    for tbl in ("accepted_events", "overlay_render_outbox", "uncertain_events"):
                        if tbl in tables:
                            cnt_row = con.execute(
                                f"SELECT 1 FROM {tbl} WHERE status_session_id=? LIMIT 1",
                                (status_id,),
                            ).fetchone()
                            if cnt_row is not None:
                                referenced = True
                                break
                    if not referenced:
                        safe_status_ids.append(status_id)
                if safe_status_ids:
                    sph = ",".join("?" for _ in safe_status_ids)
                    if "status_metrics" in tables:
                        con.execute(
                            f"DELETE FROM status_metrics WHERE status_session_id IN ({sph})",
                            safe_status_ids,
                        )
                    con.execute(
                        f"DELETE FROM status_sessions WHERE status_session_id IN ({sph})",
                        safe_status_ids,
                    )
        return len(target_sids), events_deleted
    except sqlite3.Error:
        return 0, 0
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


# ---------------------------------------------------------------------------
# Public Preview & Confirmation-Gated Cleanup API
# ---------------------------------------------------------------------------


def _collect_cache_targets(base: Path) -> tuple[list[Path], list[Path], int]:
    files: list[Path] = []
    dirs: list[Path] = []
    skipped = 0
    for dirname in CACHE_DIR_ALLOWLIST:
        f, d, s = _iter_safe_dir_files(base / dirname, base)
        files.extend(f)
        dirs.extend(d)
        skipped += s
    return files, dirs, skipped


def _collect_temp_targets(base: Path) -> tuple[list[Path], list[Path], int]:
    files: list[Path] = []
    dirs: list[Path] = []
    skipped = 0
    for dirname in TEMP_DIR_ALLOWLIST:
        f, d, s = _iter_safe_dir_files(base / dirname, base)
        files.extend(f)
        dirs.extend(d)
        skipped += s
    try:
        with os.scandir(base) as it:
            for entry in it:
                p = Path(entry.path)
                if not _is_allowlisted_temp_root_file(entry.name):
                    continue
                if not _is_safe_child(p, base) or _is_link_or_reparse(p):
                    skipped += 1
                    continue
                try:
                    if entry.is_file(follow_symlinks=False):
                        files.append(p)
                except OSError:
                    skipped += 1
    except OSError:
        skipped += 1
    return files, dirs, skipped


def _collect_expired_log_targets(base: Path, cutoff_ts: float) -> tuple[list[Path], int]:
    logs_dir = base / "logs"
    if not logs_dir.exists() and not logs_dir.is_symlink():
        return [], 0
    if not _is_safe_child(logs_dir, base) or _is_link_or_reparse(logs_dir) or not logs_dir.is_dir():
        return [], 1
    expired: list[Path] = []
    skipped = 0
    try:
        with os.scandir(logs_dir) as it:
            for entry in it:
                p = Path(entry.path)
                if not _is_log_filename(entry.name):
                    continue
                if not _is_safe_child(p, base) or _is_link_or_reparse(p):
                    skipped += 1
                    continue
                try:
                    st = os.lstat(p)
                    if stat.S_ISREG(st.st_mode) and st.st_mtime < cutoff_ts:
                        expired.append(p)
                except OSError:
                    skipped += 1
    except OSError:
        skipped += 1
    return expired, skipped


def _sum_sizes(paths: list[Path]) -> int:
    total = 0
    for p in paths:
        try:
            total += max(0, int(os.lstat(p).st_size))
        except OSError:
            pass
    return total


def preview_cleanup_targets(
    data_dir: Path,
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> CleanupPreview:
    """Inspect allowlisted cleanup targets read-only without deleting anything."""
    base = Path(data_dir).resolve()
    eff_days = (
        load_cleanup_settings(base).retention_days
        if retention_days is None
        else normalize_retention_days(retention_days)
    )
    if not base.is_dir():
        return CleanupPreview(retention_days=eff_days)

    cache_files, _cd, _cs = _collect_cache_targets(base)
    temp_files, _td, _ts = _collect_temp_targets(base)

    exp_log_files: list[Path] = []
    exp_sessions = 0
    if eff_days > 0:
        ref_now = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
        cutoff = ref_now - timedelta(days=eff_days)
        exp_log_files, _ls = _collect_expired_log_targets(base, cutoff.timestamp())
        hist_path = base / HISTORY_DB_NAME
        if hist_path.exists() and _is_safe_child(hist_path, base) and not _is_link_or_reparse(hist_path):
            exp_sessions = _count_expired_history_sessions(hist_path, cutoff.isoformat(timespec="microseconds"))

    return CleanupPreview(
        cache_files=len(cache_files),
        cache_bytes=_sum_sizes(cache_files),
        temp_files=len(temp_files),
        temp_bytes=_sum_sizes(temp_files),
        expired_log_files=len(exp_log_files),
        expired_log_bytes=_sum_sizes(exp_log_files),
        expired_history_sessions=exp_sessions,
        retention_days=eff_days,
    )


def clean_cache(data_dir: Path, *, confirmed: bool = False) -> CleanupResult:
    """Delete allowlisted cache directories inside ``data_dir`` only when confirmed."""
    base = Path(data_dir).resolve()
    if confirmed is not True:
        return CleanupResult(action="clean_cache", confirmed=False, skipped_reason="not_confirmed")
    if not base.is_dir():
        return CleanupResult(action="clean_cache", confirmed=True, skipped_reason="data_dir_missing")
    files, dirs, scan_skipped = _collect_cache_targets(base)
    deleted, freed, del_skipped = _delete_files_and_empty_dirs(files, dirs, base)
    return _with_diagnostic(
        base,
        CleanupResult(
            action="clean_cache",
            confirmed=True,
            files_deleted=deleted,
            bytes_freed=freed,
            skipped_count=scan_skipped + del_skipped,
        ),
    )


def clean_temp_files(data_dir: Path, *, confirmed: bool = False) -> CleanupResult:
    """Delete allowlisted temporary directories/files inside ``data_dir`` only when confirmed."""
    base = Path(data_dir).resolve()
    if confirmed is not True:
        return CleanupResult(action="clean_temp_files", confirmed=False, skipped_reason="not_confirmed")
    if not base.is_dir():
        return CleanupResult(action="clean_temp_files", confirmed=True, skipped_reason="data_dir_missing")
    files, dirs, scan_skipped = _collect_temp_targets(base)
    deleted, freed, del_skipped = _delete_files_and_empty_dirs(files, dirs, base)
    return _with_diagnostic(
        base,
        CleanupResult(
            action="clean_temp_files",
            confirmed=True,
            files_deleted=deleted,
            bytes_freed=freed,
            skipped_count=scan_skipped + del_skipped,
        ),
    )


def apply_retention_cleanup(
    data_dir: Path,
    *,
    retention_days: int | None = None,
    confirmed: bool = False,
    now: datetime | None = None,
) -> CleanupResult:
    """Prune expired logs and ended history sessions only when enabled and confirmed."""
    base = Path(data_dir).resolve()
    eff_days = (
        load_cleanup_settings(base).retention_days
        if retention_days is None
        else normalize_retention_days(retention_days)
    )
    if eff_days == 0:
        return CleanupResult(
            action="apply_retention",
            confirmed=bool(confirmed),
            retention_days=0,
            skipped_reason="retention_disabled",
        )
    if confirmed is not True:
        return CleanupResult(
            action="apply_retention",
            confirmed=False,
            retention_days=eff_days,
            skipped_reason="not_confirmed",
        )
    if not base.is_dir():
        return CleanupResult(
            action="apply_retention",
            confirmed=True,
            retention_days=eff_days,
            skipped_reason="data_dir_missing",
        )

    ref_now = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    cutoff = ref_now - timedelta(days=eff_days)

    log_files, scan_skipped = _collect_expired_log_targets(base, cutoff.timestamp())
    deleted, freed, del_skipped = _delete_files_and_empty_dirs(log_files, [], base)

    sessions_deleted = 0
    events_deleted = 0
    hist_path = base / HISTORY_DB_NAME
    if hist_path.exists():
        if _is_safe_child(hist_path, base) and not _is_link_or_reparse(hist_path):
            sessions_deleted, events_deleted = _prune_expired_history_sessions(
                hist_path,
                cutoff.isoformat(timespec="microseconds"),
            )
        else:
            scan_skipped += 1

    return _with_diagnostic(
        base,
        CleanupResult(
            action="apply_retention",
            confirmed=True,
            retention_days=eff_days,
            files_deleted=deleted,
            bytes_freed=freed,
            history_sessions_deleted=sessions_deleted,
            history_events_deleted=events_deleted,
            skipped_count=scan_skipped + del_skipped,
        ),
    )


def format_bytes_compact(num_bytes: int) -> str:
    val = max(0, int(num_bytes))
    if val < 1024:
        return f"{val} B"
    if val < 1024 * 1024:
        return f"{val / 1024.0:.1f} KB"
    return f"{val / (1024.0 * 1024.0):.2f} MB"


__all__ = [
    "CACHE_DIR_ALLOWLIST",
    "CLEANUP_DIAGNOSTIC_LOG_NAME",
    "CLEANUP_SCHEMA_VERSION",
    "CLEANUP_SETTINGS_NAME",
    "CleanupPreview",
    "CleanupResult",
    "CleanupSettings",
    "DEFAULT_RETENTION_DAYS",
    "RETENTION_CHOICES",
    "TEMP_DIR_ALLOWLIST",
    "TEMP_ROOT_FILE_PATTERNS",
    "apply_retention_cleanup",
    "clean_cache",
    "clean_temp_files",
    "cleanup_settings_path",
    "format_bytes_compact",
    "load_cleanup_settings",
    "normalize_retention_days",
    "preview_cleanup_targets",
    "save_cleanup_settings",
]
