# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical, tool-owned history for process sessions and accepted activities."""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Mapping, Sequence
import unicodedata

from .activity import (
    ACTIVE_ACTIVITY_TYPES, DEFAULT_SERVER_REGION, GATHER_ALLOWED_CATEGORIES, GATHER_EVENT_TYPES,
    ActivityEvent, StaminaServerProfile, activity_domain, activity_tier_token,
    normalize_server_region, server_reset_day_key, stamina_summary,
)
from .app_paths import default_history_path as _app_default_history_path
from .catalog_audit import rarity_label, visual_hex
from .catch_panel import CatchPanelEvent
from .error_log import redact_log_text


_UNSET = object()
UNCERTAIN_EVENT_STATUSES: frozenset[str] = frozenset({"pending", "promoted", "dismissed", "expired"})


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class _SystemTime(ctypes.Structure):
    _fields_ = [(name, wintypes.WORD) for name in
                ("year", "month", "day_of_week", "day", "hour", "minute", "second", "millisecond")]


_WIN32_DLL_CACHE: dict[tuple[int, str], object] = {}


def _private_win32_dll(name: str):
    """Return a module-private ``ctypes.WinDLL`` instance isolated from ``ctypes.windll``."""
    factory = getattr(ctypes, "WinDLL", None)
    if factory is None:
        raise OSError(f"ctypes.WinDLL is unavailable for {name}")
    if isinstance(factory, type) and issubclass(factory, ctypes.CDLL):
        key = (id(factory), name)
        dll = _WIN32_DLL_CACHE.get(key)
        if dll is None:
            dll = factory(name, use_last_error=True)
            _WIN32_DLL_CACHE[key] = dll
        return dll
    return factory(name, use_last_error=True)


def os_local_time(stamp: datetime) -> datetime:
    if sys.platform == "win32":
        utc = stamp.astimezone(timezone.utc)
        source = _SystemTime(utc.year, utc.month, 0, utc.day, utc.hour, utc.minute, utc.second, utc.microsecond // 1000)
        target = _SystemTime()
        kernel32 = _private_win32_dll("kernel32")
        convert = kernel32.SystemTimeToTzSpecificLocalTimeEx
        convert.argtypes = (wintypes.LPVOID, ctypes.c_void_p, ctypes.c_void_p)
        convert.restype = wintypes.BOOL
        if convert(None, ctypes.byref(source), ctypes.byref(target)):
            local = datetime(target.year, target.month, target.day, target.hour, target.minute, target.second, utc.microsecond)
            return local.replace(tzinfo=timezone(local - utc.replace(tzinfo=None)))
    return stamp.astimezone()


def utc_text(stamp: datetime) -> str:
    if stamp.utcoffset() is None:
        raise ValueError("a timezone-aware timestamp is required")
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def default_history_path(*, create: bool = False) -> Path:
    """Return the portable runtime ``overlay-history.sqlite3`` path under ``./data/``."""
    return _app_default_history_path(create=create)


class LocalClock:
    """Monotonic redraw cadence with fresh OS local-time conversion each tick."""

    def __init__(self, monotonic=time.monotonic, wall=utcnow, to_local=os_local_time):
        self.monotonic = monotonic
        self.wall = wall
        self.to_local = to_local
        self.deadline = float("-inf")
        self.stamp: datetime | None = None
        self.sampled_monotonic: float | None = None

    def tick(self, *, force=False) -> datetime | None:
        now = self.monotonic()
        if not force and now < self.deadline:
            return None
        stamp = self.to_local(self.wall())
        self.stamp = stamp
        self.sampled_monotonic = now
        self.deadline = now + (1_000_000 - stamp.microsecond) / 1_000_000
        return stamp


@dataclass(frozen=True, slots=True)
class ProcessSession:
    session_id: str
    pid: int
    started_at: datetime
    start_source: str
    monotonic_origin: float
    accumulated_seconds: float = 0.0

    def elapsed(self, monotonic: float) -> float:
        return max(0.0, float(self.accumulated_seconds) + max(0.0, monotonic - self.monotonic_origin))


@dataclass(frozen=True, slots=True)
class CommittedLedgerEvent:
    """One canonical committed row from ``accepted_events`` in commit order."""

    rowid: int
    event_id: str
    session_id: str
    status_session_id: str | None
    event: ActivityEvent


@dataclass(frozen=True, slots=True)
class PendingRenderEntry:
    """One FIFO unrendered event in ``overlay_render_outbox`` joined with ``accepted_events``."""

    seq: int
    event_rowid: int
    event_id: str
    session_id: str
    status_session_id: str | None
    enqueued_at: str
    event: ActivityEvent


@dataclass(frozen=True, slots=True)
class UncertainEventEntry:
    """One non-accepted banner candidate queued for optional review/diagnostics.

    Entries in ``uncertain_events`` NEVER increment Status Bar counters, coins,
    or stamina and NEVER enter ``overlay_render_outbox`` unless explicitly
    promoted with verified local evidence through ``OverlayHistory.record``.
    """

    queue_id: int
    session_id: str
    status_session_id: str | None
    uid: str | None
    frame_id: str
    occurred_at: str
    reason: str
    ocr_text: str | None
    ocr_confidence: float | None
    ownership: str
    anchor_name: str | None
    roi: tuple[int, int, int, int]
    candidate_ids: tuple[str, ...]
    status: str
    resolved_event_id: str | None
    created_at: str
    resolved_at: str | None


def _deserialize_activity_event(payload_json: str) -> ActivityEvent:
    data = json.loads(payload_json)
    data.pop("stamina_spent", None)
    data.pop("uid", None)
    data["occurred_at"] = datetime.fromisoformat(data["occurred_at"])
    if data.get("catch"):
        data["catch"]["roi"] = tuple(data["catch"]["roi"])
        data["catch"] = CatchPanelEvent(**data["catch"])
    if data.get("source_roi"):
        data["source_roi"] = tuple(data["source_roi"])
    data["metadata_source_ids"] = tuple(data.get("metadata_source_ids", ()))
    data["exclusive_regions"] = tuple(data.get("exclusive_regions", ()))
    data["availability_constraints"] = tuple(data.get("availability_constraints", ()))
    return ActivityEvent(**data)


def _normalize_uid(value: str | None) -> str | None:
    if value is None:
        return None
    uid = value.strip() if isinstance(value, str) else ""
    if not uid or not uid.isascii() or not uid.isdecimal() or not (1 <= len(uid) <= 32) or not uid.strip("0"):
        raise ValueError("UID must be 1-32 non-zero ASCII digits")
    return uid


class OverlayHistory:
    """Persist only accepted local evidence. The catalog stays read-only."""

    DEFAULT_WAL_BATCH_INTERVAL_S = 0.5
    DEFAULT_WAL_BATCH_MAX_EVENTS = 10

    def __init__(
        self,
        path: Path | str,
        *,
        read_only: bool = False,
        wal_batch_enabled: bool = False,
        wal_batch_interval_s: float = DEFAULT_WAL_BATCH_INTERVAL_S,
        wal_batch_max_events: int = DEFAULT_WAL_BATCH_MAX_EVENTS,
    ):
        self.path = str(path)
        self._read_only = bool(read_only)
        self._wal_batch_enabled = bool(wal_batch_enabled and not read_only and self.path != ":memory:")
        self._wal_batch_interval_s = max(0.05, float(wal_batch_interval_s))
        self._wal_batch_max_events = max(1, int(wal_batch_max_events))
        self._wal_pending_writes = 0
        self._wal_first_pending_at: float | None = None
        if read_only:
            uri = Path(self.path).resolve().as_uri() + "?mode=ro"
            self.connection = sqlite3.connect(uri, uri=True, timeout=5)
            self.connection.row_factory = sqlite3.Row
            tables = {row[0] for row in self.connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            self._scoped_events = "accepted_events" in tables and any(
                r[1] == "status_session_id" for r in self.connection.execute("PRAGMA table_info(accepted_events)")
            )
            self._has_uid_profiles = "uid_profiles" in tables
            self._uid_scoped_processes = "process_sessions" in tables and any(
                r[1] == "uid" for r in self.connection.execute("PRAGMA table_info(process_sessions)")
            )
            proc_ro_cols = (
                {r[1] for r in self.connection.execute("PRAGMA table_info(process_sessions)")}
                if "process_sessions" in tables else set()
            )
            self._has_accumulated_seconds = "accumulated_seconds" in proc_ro_cols
            self._has_last_heartbeat_at = "last_heartbeat_at" in proc_ro_cols
            self._uid_scoped_sessions = "status_sessions" in tables and any(
                r[1] == "uid" for r in self.connection.execute("PRAGMA table_info(status_sessions)")
            )
            self._uid_scoped_events = "accepted_events" in tables and any(
                r[1] == "uid" for r in self.connection.execute("PRAGMA table_info(accepted_events)")
            )
            self._has_farm_timer_runs = "farm_timer_runs" in tables
            self._has_render_outbox = "overlay_render_outbox" in tables
            self._has_render_cursors = "overlay_render_cursors" in tables
            self._has_uncertain_events = "uncertain_events" in tables
            self._mutation_seq = 0
            return
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(self.path, timeout=5)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=5000")
        if self.path != ":memory:":
            try:
                self.connection.execute("PRAGMA journal_mode=WAL")
                self.connection.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error:
                pass
        tables = {row[0] for row in self.connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        if tables - {"process_sessions", "accepted_events", "banner_continuity", "session_metrics",
                     "status_sessions", "status_metrics", "uid_profiles", "farm_timer_runs",
                     "overlay_render_outbox", "overlay_render_cursors", "uncertain_events"}:
            self.connection.close()
            raise ValueError("history path contains a different SQLite database")
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS process_sessions (
                session_id TEXT PRIMARY KEY, pid INTEGER NOT NULL, started_at TEXT NOT NULL,
                start_source TEXT NOT NULL, monotonic_origin REAL NOT NULL, ended_at TEXT,
                duration_seconds REAL, end_source TEXT,
                accumulated_seconds REAL NOT NULL DEFAULT 0.0,
                last_heartbeat_at TEXT
            );
            CREATE TABLE IF NOT EXISTS accepted_events (
                event_id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES process_sessions(session_id),
                frame_id TEXT NOT NULL, banner_id TEXT, event_type TEXT NOT NULL, category TEXT,
                canonical_id TEXT NOT NULL, occurred_at TEXT NOT NULL, payload_json TEXT NOT NULL,
                UNIQUE(session_id, frame_id), UNIQUE(session_id, banner_id)
            );
            CREATE INDEX IF NOT EXISTS idx_overlay_history_session ON accepted_events(session_id);
            CREATE TABLE IF NOT EXISTS banner_continuity (
                session_id TEXT PRIMARY KEY REFERENCES process_sessions(session_id),
                active_event_id TEXT REFERENCES accepted_events(event_id)
            );
            CREATE TABLE IF NOT EXISTS session_metrics (
                session_id TEXT PRIMARY KEY REFERENCES process_sessions(session_id),
                stamina_spent INTEGER,
                stamina_current INTEGER,
                food_used INTEGER,
                food_current_total INTEGER,
                hud_metrics_observed INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS status_sessions (
                status_session_id TEXT PRIMARY KEY, process_session_id TEXT,
                server_day_key TEXT NOT NULL, server_region TEXT,
                server_timezone TEXT, reset_hour INTEGER NOT NULL,
                started_at TEXT NOT NULL, ended_at TEXT
            );
            CREATE TABLE IF NOT EXISTS status_metrics (
                status_session_id TEXT PRIMARY KEY REFERENCES status_sessions(status_session_id),
                metrics_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS uid_profiles (
                uid TEXT PRIMARY KEY,
                display_name TEXT,
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                total_sessions INTEGER NOT NULL DEFAULT 0,
                name_source TEXT,
                updated_at TEXT NOT NULL,
                server_region TEXT NOT NULL DEFAULT 'asia',
                star_code TEXT
            );
            CREATE TABLE IF NOT EXISTS farm_timer_runs (
                run_id INTEGER PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES process_sessions(session_id),
                uid TEXT,
                category TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at TEXT NOT NULL,
                duration_seconds REAL NOT NULL,
                caught_count INTEGER NOT NULL,
                seconds_per_catch REAL
            );
            CREATE INDEX IF NOT EXISTS idx_farm_timer_runs_session ON farm_timer_runs(session_id);
            CREATE INDEX IF NOT EXISTS idx_farm_timer_runs_uid ON farm_timer_runs(uid, session_id);
            CREATE TABLE IF NOT EXISTS overlay_render_outbox (
                seq INTEGER PRIMARY KEY,
                event_id TEXT NOT NULL UNIQUE REFERENCES accepted_events(event_id),
                session_id TEXT NOT NULL REFERENCES process_sessions(session_id),
                status_session_id TEXT REFERENCES status_sessions(status_session_id),
                enqueued_at TEXT NOT NULL,
                rendered_at TEXT,
                render_mode TEXT,
                render_batch_id TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_render_outbox_pending
                ON overlay_render_outbox(session_id, status_session_id, rendered_at, seq);
            CREATE TABLE IF NOT EXISTS overlay_render_cursors (
                consumer_id TEXT NOT NULL,
                session_id TEXT NOT NULL REFERENCES process_sessions(session_id),
                status_session_id TEXT NOT NULL DEFAULT '',
                last_outbox_seq INTEGER NOT NULL DEFAULT 0,
                last_event_rowid INTEGER NOT NULL DEFAULT 0,
                last_event_id TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (consumer_id, session_id, status_session_id)
            );
            CREATE TABLE IF NOT EXISTS uncertain_events (
                queue_id INTEGER PRIMARY KEY,
                session_id TEXT NOT NULL REFERENCES process_sessions(session_id),
                status_session_id TEXT REFERENCES status_sessions(status_session_id),
                uid TEXT,
                frame_id TEXT NOT NULL,
                occurred_at TEXT NOT NULL,
                reason TEXT NOT NULL,
                ocr_text TEXT,
                ocr_confidence REAL,
                ownership TEXT NOT NULL,
                anchor_name TEXT,
                roi_json TEXT NOT NULL,
                candidate_ids_json TEXT NOT NULL DEFAULT '[]',
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'promoted', 'dismissed', 'expired')),
                resolved_event_id TEXT REFERENCES accepted_events(event_id),
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                UNIQUE(session_id, frame_id)
            );
            CREATE INDEX IF NOT EXISTS idx_uncertain_events_pending
                ON uncertain_events(session_id, status, queue_id);
        """)
        # Old receipts remain readable without guessing which day/session/UID owned them.
        event_cols = {r[1] for r in self.connection.execute("PRAGMA table_info(accepted_events)")}
        banner_cols = {r[1] for r in self.connection.execute("PRAGMA table_info(banner_continuity)")}
        proc_cols = {r[1] for r in self.connection.execute("PRAGMA table_info(process_sessions)")}
        status_cols = {r[1] for r in self.connection.execute("PRAGMA table_info(status_sessions)")}
        uid_profile_cols = {r[1] for r in self.connection.execute("PRAGMA table_info(uid_profiles)")}
        needs_col_migration = (
            "status_session_id" not in event_cols
            or "uid" not in event_cols
            or "active_banners" not in banner_cols
            or "uid" not in proc_cols
            or "accumulated_seconds" not in proc_cols
            or "last_heartbeat_at" not in proc_cols
            or "uid" not in status_cols
            or "server_region" not in uid_profile_cols
            or "star_code" not in uid_profile_cols
        )
        if needs_col_migration and tables and self.path != ":memory:":
            try:
                from .backup_manager import create_auto_backup

                create_auto_backup(Path(self.path).parent, reason="pre_schema_migration_history")
            except Exception:
                pass
        with self.connection:
            if "status_session_id" not in event_cols:
                self.connection.execute(
                    "ALTER TABLE accepted_events ADD COLUMN status_session_id TEXT REFERENCES status_sessions"
                )
            if "uid" not in event_cols:
                self.connection.execute("ALTER TABLE accepted_events ADD COLUMN uid TEXT")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_status ON accepted_events(session_id, status_session_id)"
            )
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_uid ON accepted_events(uid, session_id, status_session_id)"
            )
            if "active_banners" not in banner_cols:
                self.connection.execute("ALTER TABLE banner_continuity ADD COLUMN active_banners TEXT")
            if "uid" not in proc_cols:
                self.connection.execute("ALTER TABLE process_sessions ADD COLUMN uid TEXT")
            if "accumulated_seconds" not in proc_cols:
                self.connection.execute(
                    "ALTER TABLE process_sessions ADD COLUMN accumulated_seconds REAL NOT NULL DEFAULT 0.0"
                )
            if "last_heartbeat_at" not in proc_cols:
                self.connection.execute("ALTER TABLE process_sessions ADD COLUMN last_heartbeat_at TEXT")
            if "uid" not in status_cols:
                self.connection.execute("ALTER TABLE status_sessions ADD COLUMN uid TEXT")
            if "server_region" not in uid_profile_cols:
                self.connection.execute(
                    f"ALTER TABLE uid_profiles ADD COLUMN server_region TEXT NOT NULL DEFAULT '{DEFAULT_SERVER_REGION}'"
                )
            if "star_code" not in uid_profile_cols:
                self.connection.execute("ALTER TABLE uid_profiles ADD COLUMN star_code TEXT")
            self.connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_status_uid ON status_sessions(process_session_id, uid, server_day_key)"
            )
        self._scoped_events = True
        self._has_uid_profiles = True
        self._uid_scoped_processes = True
        self._uid_scoped_sessions = True
        self._uid_scoped_events = True
        self._has_farm_timer_runs = True
        self._has_render_outbox = True
        self._has_render_cursors = True
        self._has_uncertain_events = True
        self._has_accumulated_seconds = True
        self._has_last_heartbeat_at = True
        self._mutation_seq = 0

    @property
    def pending_batched_writes(self) -> int:
        return int(self._wal_pending_writes)

    def flush(self, *, checkpoint: bool = False) -> int:
        """Synchronously commit any pending WAL write batch (0 data loss on close/backup)."""
        flushed = int(self._wal_pending_writes)
        if self._read_only:
            return 0
        try:
            if getattr(self.connection, "in_transaction", False):
                self.connection.commit()
        finally:
            self._wal_pending_writes = 0
            self._wal_first_pending_at = None
        if checkpoint and self.path != ":memory:":
            try:
                self.connection.execute("PRAGMA wal_checkpoint(PASSIVE)")
            except sqlite3.Error:
                pass
        return flushed

    def flush_if_due(self, *, now: float | None = None) -> int:
        """Commit buffered WAL writes once the batch time window or count threshold is reached."""
        if not self._wal_batch_enabled or self._wal_pending_writes <= 0:
            return 0
        cur = time.monotonic() if now is None else float(now)
        first = self._wal_first_pending_at
        if (
            self._wal_pending_writes >= self._wal_batch_max_events
            or (first is not None and (cur - first) >= self._wal_batch_interval_s)
        ):
            return self.flush(checkpoint=False)
        return 0

    def close(self) -> None:
        """Flush any buffered WAL writes and close the SQLite connection cleanly."""
        if not self._read_only:
            try:
                self.flush(checkpoint=True)
            except sqlite3.Error:
                pass
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def attach(self, pid: int, created_at: datetime | None, *, observed_at: datetime,
               monotonic: float, process_token: str | None = None) -> ProcessSession:
        source = "win32_process_creation" if created_at else "first_valid_observation"
        started_at = created_at or observed_at
        started = utc_text(started_at)
        prefix = f"{pid}:{process_token or started}"
        session_id = prefix
        origin = monotonic - max(0, (observed_at - started_at).total_seconds())
        with self.connection:
            suffix = 0
            while previous := self.connection.execute(
                "SELECT * FROM process_sessions WHERE session_id=?", (session_id,),
            ).fetchone():
                if (created_at is not None and previous["pid"] == pid and previous["started_at"] == started
                        and previous["start_source"] == source and previous["end_source"] is None
                        and previous["ended_at"] is None):
                    acc = float(previous["accumulated_seconds"] or 0.0) if "accumulated_seconds" in previous.keys() else 0.0
                    prev_origin = float(previous["monotonic_origin"])
                    return ProcessSession(session_id, pid, created_at, source, prev_origin, acc)
                suffix += 1
                session_id = f"{prefix}:{suffix}"
            # When opening a fresh suffixed session on an already-running process
            # (e.g., restarting Overlay after a manual_stop), anchor the new
            # session at ``observed_at`` / ``monotonic`` so playtime counts ONLY
            # the new session instead of double-counting prior segments.
            if suffix > 0:
                started_at = observed_at
                started = utc_text(started_at)
                source = "first_valid_observation"
                origin = monotonic
            self.connection.execute(
                "INSERT INTO process_sessions(session_id, pid, started_at, start_source, monotonic_origin, "
                "ended_at, duration_seconds, end_source, accumulated_seconds, last_heartbeat_at) "
                "VALUES (?, ?, ?, ?, ?, NULL, NULL, NULL, 0.0, ?)",
                (session_id, pid, started, source, origin, utc_text(observed_at)),
            )
            row = self.connection.execute("SELECT * FROM process_sessions WHERE session_id=?", (session_id,)).fetchone()
        return ProcessSession(
            row["session_id"], row["pid"], datetime.fromisoformat(row["started_at"]),
            row["start_source"], row["monotonic_origin"], float(row["accumulated_seconds"] or 0.0),
        )

    def _session_server_day_and_profile(
        self,
        row: sqlite3.Row,
        *,
        default_server_region: str = DEFAULT_SERVER_REGION,
    ) -> tuple[str, StaminaServerProfile]:
        """Resolve ``(server_day_key, StaminaServerProfile)`` for a ``process_sessions`` row."""
        sid = str(row["session_id"])
        st = self.connection.execute(
            "SELECT server_day_key, server_region, server_timezone, reset_hour "
            "FROM status_sessions WHERE process_session_id=? ORDER BY rowid DESC LIMIT 1",
            (sid,),
        ).fetchone()
        if st is not None and st["server_day_key"]:
            region = normalize_server_region(st["server_region"], default=default_server_region)
            profile = StaminaServerProfile(region, st["server_timezone"], int(st["reset_hour"] or 6))
            return str(st["server_day_key"]), profile
        region = normalize_server_region(default_server_region, default=DEFAULT_SERVER_REGION)
        row_uid = row["uid"] if "uid" in row.keys() else None
        if row_uid and getattr(self, "_has_uid_profiles", False):
            prof_row = self.connection.execute(
                "SELECT server_region FROM uid_profiles WHERE uid=?",
                (str(row_uid),),
            ).fetchone()
            if prof_row and prof_row["server_region"]:
                region = normalize_server_region(prof_row["server_region"], default=region)
        from .activity import server_profile_for_region
        profile = server_profile_for_region(region)
        try:
            started_dt = datetime.fromisoformat(str(row["started_at"]))
            day_key = str(profile.server_day(started_dt))
        except Exception:
            day_key = str(row["started_at"])[:10]
        return day_key, profile

    def resume_or_attach(
        self,
        pid: int,
        created_at: datetime | None,
        *,
        observed_at: datetime,
        monotonic: float,
        process_token: str | None = None,
        uid: str | None = None,
        server_day_key: str | None = None,
        stamina_profile: StaminaServerProfile | None = None,
        default_server_region: str = DEFAULT_SERVER_REGION,
        allow_unscoped_fallback: bool = True,
    ) -> tuple[ProcessSession, bool]:
        """Resume an open same-day session (same PID or crash-preserved new PID) or open fresh.

        Returns ``(session, resumed_existing)``.
        - Expired previous-day open sessions are auto-closed via ``reconcile_expired_sessions``
          first so a stale crash from yesterday never leaks into today.
        - Sessions closed with ``manual_stop``, ``win32_process_exit``, ``server_reset``,
          or ``expired_previous_day`` are NEVER resumed.
        - Multi-UID isolation: when ``uid`` is specified, an open session belonging to a
          different UID is NEVER resumed.
        """
        norm_uid = _normalize_uid(uid)
        self.reconcile_expired_sessions(
            now=observed_at,
            default_server_region=default_server_region,
        )
        source = "win32_process_creation" if created_at else "first_valid_observation"
        started_at = created_at or observed_at
        started = utc_text(started_at)
        prefix = f"{pid}:{process_token or started}"

        # 1. Exact same (pid, created_at) still open (overlay crashed/restarted while game stayed open)
        if created_at is not None:
            same_rows = self.connection.execute(
                "SELECT * FROM process_sessions "
                "WHERE pid=? AND started_at=? AND start_source=? "
                "AND ended_at IS NULL AND end_source IS NULL "
                "ORDER BY rowid DESC",
                (pid, started, source),
            ).fetchall()
            for row in same_rows:
                row_uid = row["uid"] if "uid" in row.keys() else None
                if norm_uid is not None and row_uid is not None and str(row_uid) != norm_uid:
                    continue
                acc = float(row["accumulated_seconds"] or 0.0) if "accumulated_seconds" in row.keys() else 0.0
                prev_origin = float(row["monotonic_origin"])
                # If a reboot or fake test clock reset monotonic below prev_origin, re-anchor safely.
                if monotonic < prev_origin:
                    acc = max(acc, float(row["duration_seconds"] or 0.0))
                    prev_origin = monotonic
                    with self.connection:
                        self.connection.execute(
                            "UPDATE process_sessions SET monotonic_origin=?, accumulated_seconds=?, "
                            "last_heartbeat_at=? WHERE session_id=?",
                            (prev_origin, acc, utc_text(observed_at), row["session_id"]),
                        )
                return (
                    ProcessSession(
                        row["session_id"], pid, created_at, source, prev_origin, acc,
                    ),
                    True,
                )

        # 2. Same-server-day preserved session (Bảo lưu after game/app crash or network drop, new PID)
        target_day = server_day_key
        if not target_day and stamina_profile is not None and stamina_profile.configured:
            try:
                target_day = str(stamina_profile.server_day(observed_at))
            except Exception:
                target_day = None
        if not target_day:
            target_day = server_reset_day_key(observed_at, default_server_region)

        open_rows = self.connection.execute(
            "SELECT * FROM process_sessions WHERE ended_at IS NULL AND end_source IS NULL "
            "ORDER BY started_at DESC, rowid DESC",
        ).fetchall()

        candidate: sqlite3.Row | None = None
        fallback_candidate: sqlite3.Row | None = None
        for row in open_rows:
            row_day, _prof = self._session_server_day_and_profile(
                row, default_server_region=default_server_region,
            )
            if row_day != target_day:
                continue
            row_uid = str(row["uid"]) if ("uid" in row.keys() and row["uid"]) else None
            if norm_uid is not None:
                if row_uid == norm_uid:
                    candidate = row
                    break
                if row_uid is None and fallback_candidate is None:
                    fallback_candidate = row
                # NEVER resume another UID's preserved session!
            else:
                if row_uid is None:
                    candidate = row
                    break
                if allow_unscoped_fallback and fallback_candidate is None:
                    fallback_candidate = row

        chosen = candidate or fallback_candidate
        if chosen is not None:
            prev_acc = max(
                float(chosen["accumulated_seconds"] or 0.0) if "accumulated_seconds" in chosen.keys() else 0.0,
                float(chosen["duration_seconds"] or 0.0),
            )
            # If no prior heartbeat was recorded before a hard kill, infer elapsed up to last activity
            if prev_acc <= 0.0:
                try:
                    c_start = datetime.fromisoformat(str(chosen["started_at"]))
                    _inferred_end, inferred_dur = self._infer_session_end(
                        str(chosen["session_id"]), c_start, chosen["duration_seconds"], now=observed_at,
                    )
                    prev_acc = max(prev_acc, inferred_dur)
                except Exception:
                    pass
            with self.connection:
                self.connection.execute(
                    "UPDATE process_sessions SET pid=?, monotonic_origin=?, accumulated_seconds=?, "
                    "duration_seconds=?, last_heartbeat_at=? "
                    "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                    (pid, monotonic, prev_acc, prev_acc, utc_text(observed_at), chosen["session_id"]),
                )
                if norm_uid is not None and not (chosen["uid"] if "uid" in chosen.keys() else None):
                    self.connection.execute(
                        "UPDATE process_sessions SET uid=? WHERE session_id=? AND uid IS NULL",
                        (norm_uid, chosen["session_id"]),
                    )
            return (
                ProcessSession(
                    str(chosen["session_id"]),
                    pid,
                    datetime.fromisoformat(str(chosen["started_at"])),
                    str(chosen["start_source"]),
                    monotonic,
                    prev_acc,
                ),
                True,
            )

        # 3. No open same-day session to resume -> open a brand-new session
        session = self.attach(
            pid, created_at, observed_at=observed_at, monotonic=monotonic, process_token=process_token,
        )
        if norm_uid is not None:
            self.bind_session_uid(session.session_id, norm_uid)
        return session, False

    def heartbeat(self, session: ProcessSession, monotonic: float, *, at: datetime | None = None) -> float:
        """Persist elapsed playtime for an open process session without closing it.

        Called periodically (every ~45s) and before shutdown/crash detach so
        accumulated PlayTime survives sudden crashes or power loss while keeping
        ``ended_at`` and ``end_source`` strictly ``NULL`` until real close.
        Note: ``accumulated_seconds`` stores playtime from *prior completed segments*
        before ``monotonic_origin``, so ``heartbeat`` only updates ``duration_seconds``
        and ``last_heartbeat_at`` (never mutating ``accumulated_seconds`` without
        advancing ``monotonic_origin``, which would double-count on same-PID resume).
        """
        duration = session.elapsed(monotonic)
        stamp = utc_text(at or utcnow())
        with self.connection:
            self.connection.execute(
                "UPDATE process_sessions "
                "SET duration_seconds=?, "
                "    last_heartbeat_at=? "
                "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                (duration, stamp, session.session_id),
            )
        return duration

    def preserve_session(self, session: ProcessSession, monotonic: float, *, at: datetime | None = None) -> float:
        """Seal an interrupted segment's playtime and keep the session open for same-day Bảo lưu resume."""
        self.flush(checkpoint=False)
        duration = session.elapsed(monotonic)
        stamp = utc_text(at or utcnow())
        with self.connection:
            self.connection.execute(
                "UPDATE process_sessions "
                "SET duration_seconds=?, "
                "    accumulated_seconds=MAX(COALESCE(accumulated_seconds, 0.0), ?), "
                "    monotonic_origin=?, "
                "    last_heartbeat_at=? "
                "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                (duration, duration, float(monotonic), stamp, session.session_id),
            )
        self.flush(checkpoint=True)
        return duration

    def preserve_session_by_id(self, session_id: str, *, at: datetime | None = None) -> None:
        """Preserve an open session by ID (used when game process exits abnormally)."""
        row = self.connection.execute(
            "SELECT started_at, duration_seconds, accumulated_seconds, ended_at, end_source "
            "FROM process_sessions WHERE session_id=?",
            (session_id,),
        ).fetchone()
        if row is None or row["ended_at"] is not None or row["end_source"] is not None:
            return
        now_dt = at or utcnow()
        try:
            started_dt = datetime.fromisoformat(str(row["started_at"]))
        except ValueError:
            started_dt = now_dt
        prev_acc = max(
            float(row["accumulated_seconds"] or 0.0) if "accumulated_seconds" in row.keys() else 0.0,
            float(row["duration_seconds"] or 0.0),
        )
        _end_dt, inferred = self._infer_session_end(session_id, started_dt, prev_acc, now=now_dt)
        wall_elapsed = max(0.0, (now_dt - started_dt).total_seconds())
        duration = max(prev_acc, inferred) if prev_acc > 0 else max(inferred, wall_elapsed)
        with self.connection:
            self.connection.execute(
                "UPDATE process_sessions "
                "SET duration_seconds=?, "
                "    accumulated_seconds=MAX(COALESCE(accumulated_seconds, 0.0), ?), "
                "    last_heartbeat_at=? "
                "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                (duration, duration, utc_text(now_dt), session_id),
            )

    def finish(self, session: ProcessSession, ended_at: datetime | None, monotonic: float | None,
               *, source: str) -> None:
        duration = session.elapsed(monotonic) if monotonic is not None else None
        if (
            source == "win32_process_exit"
            and ended_at is not None
            and session.start_source == "win32_process_creation"
            and float(session.accumulated_seconds) <= 0.0
        ):
            # Use the process exit timestamp even if the UI or watcher wakes late.
            duration = max(0.0, (ended_at - session.started_at).total_seconds())
        elif duration is None and ended_at is not None:
            duration = max(float(session.accumulated_seconds), max(0.0, (ended_at - session.started_at).total_seconds()))
        ended_txt = utc_text(ended_at) if ended_at else None
        self.flush(checkpoint=False)
        with self.connection:
            self.connection.execute(
                "UPDATE process_sessions "
                "SET ended_at=?, duration_seconds=?, "
                "    accumulated_seconds=COALESCE(?, accumulated_seconds), "
                "    last_heartbeat_at=COALESCE(?, last_heartbeat_at), "
                "    end_source=? "
                "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                (ended_txt, duration, duration, ended_txt, source, session.session_id),
            )
            if ended_txt is not None:
                self.connection.execute(
                    "UPDATE status_sessions SET ended_at=? WHERE process_session_id=? AND ended_at IS NULL",
                    (ended_txt, session.session_id),
                )
        self.flush(checkpoint=True)

    def finish_manual_stop_fallback(
        self,
        *,
        active_pid: int | None = None,
        session_id: str | None = None,
        now: datetime | None = None,
    ) -> int:
        """ManagerWindow safety net: finalize open session(s) as ``manual_stop`` if Overlay hung."""
        stop_dt = now or utcnow()
        stop_txt = utc_text(stop_dt)
        clauses = ["ended_at IS NULL", "end_source IS NULL"]
        params: list[object] = []
        if session_id:
            clauses.append("session_id=?")
            params.append(str(session_id))
        elif active_pid is not None and active_pid > 0:
            clauses.append("pid=?")
            params.append(int(active_pid))
        rows = self.connection.execute(
            f"SELECT session_id, started_at, duration_seconds, accumulated_seconds, last_heartbeat_at "
            f"FROM process_sessions WHERE {' AND '.join(clauses)} "
            f"ORDER BY started_at DESC, rowid DESC",
            params,
        ).fetchall()
        if not rows and active_pid is not None and not session_id:
            rows = self.connection.execute(
                "SELECT session_id, started_at, duration_seconds, accumulated_seconds, last_heartbeat_at "
                "FROM process_sessions WHERE ended_at IS NULL AND end_source IS NULL "
                "ORDER BY started_at DESC, rowid DESC LIMIT 1",
            ).fetchall()
        closed = 0
        for row in rows:
            sid = str(row["session_id"])
            try:
                started_dt = datetime.fromisoformat(str(row["started_at"]))
            except ValueError:
                started_dt = stop_dt
            prev_acc = max(
                float(row["accumulated_seconds"] or 0.0) if "accumulated_seconds" in row.keys() else 0.0,
                float(row["duration_seconds"] or 0.0),
            )
            _inferred_end, inferred_dur = self._infer_session_end(sid, started_dt, prev_acc, now=stop_dt)
            wall_dur = max(0.0, (stop_dt - started_dt).total_seconds())
            duration = max(prev_acc, inferred_dur) if prev_acc > 0 else max(inferred_dur, wall_dur)
            with self.connection:
                self.connection.execute(
                    "UPDATE process_sessions "
                    "SET ended_at=?, duration_seconds=?, "
                    "    accumulated_seconds=MAX(COALESCE(accumulated_seconds, 0.0), ?), "
                    "    last_heartbeat_at=?, end_source='manual_stop' "
                    "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                    (stop_txt, duration, duration, stop_txt, sid),
                )
                self.connection.execute(
                    "UPDATE status_sessions SET ended_at=? WHERE process_session_id=? AND ended_at IS NULL",
                    (stop_txt, sid),
                )
            closed += 1
        return closed

    def _infer_session_end(
        self,
        session_id: str,
        started_at: datetime,
        existing_duration: float | None,
        *,
        now: datetime | None = None,
    ) -> tuple[datetime, float]:
        """Infer a truthful non-null ``(ended_at, duration_seconds)`` from recorded activity."""
        candidates: list[datetime] = []

        def _add_iso(raw: object) -> None:
            if not isinstance(raw, str) or not raw.strip():
                return
            try:
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                candidates.append(dt.astimezone(timezone.utc))
            except ValueError:
                pass

        ev_row = self.connection.execute(
            "SELECT max(occurred_at) AS ts FROM accepted_events WHERE session_id=?",
            (session_id,),
        ).fetchone()
        if ev_row:
            _add_iso(ev_row["ts"])

        st_row = self.connection.execute(
            "SELECT max(coalesce(ended_at, started_at)) AS ts FROM status_sessions WHERE process_session_id=?",
            (session_id,),
        ).fetchone()
        if st_row:
            _add_iso(st_row["ts"])

        if getattr(self, "_has_farm_timer_runs", False):
            ft_row = self.connection.execute(
                "SELECT max(ended_at) AS ts FROM farm_timer_runs WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if ft_row:
                _add_iso(ft_row["ts"])

        sm_row = self.connection.execute(
            "SELECT updated_at AS ts FROM session_metrics WHERE session_id=?",
            (session_id,),
        ).fetchone()
        if sm_row:
            _add_iso(sm_row["ts"])

        if getattr(self, "_has_last_heartbeat_at", False):
            hb_row = self.connection.execute(
                "SELECT last_heartbeat_at AS ts, accumulated_seconds FROM process_sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            if hb_row:
                _add_iso(hb_row["ts"])
                if isinstance(hb_row["accumulated_seconds"], (int, float)) and float(hb_row["accumulated_seconds"]) > 0:
                    if existing_duration is None or float(hb_row["accumulated_seconds"]) > float(existing_duration):
                        existing_duration = float(hb_row["accumulated_seconds"])

        start_utc = (
            started_at.replace(tzinfo=timezone.utc)
            if started_at.tzinfo is None
            else started_at.astimezone(timezone.utc)
        )
        if isinstance(existing_duration, (int, float)) and existing_duration > 0:
            candidates.append(start_utc + timedelta(seconds=float(existing_duration)))

        upper = None
        if now is not None:
            upper = (
                now.replace(tzinfo=timezone.utc)
                if now.tzinfo is None
                else now.astimezone(timezone.utc)
            )
        valid = [dt for dt in candidates if dt >= start_utc and (upper is None or dt <= upper)]
        ended_at = max(valid) if valid else start_utc
        elapsed = max(0.0, (ended_at - start_utc).total_seconds())
        if isinstance(existing_duration, (int, float)) and existing_duration > elapsed:
            elapsed = float(existing_duration)
        return ended_at, elapsed

    def finish_untracked(self, session_id: str, *, now: datetime | None = None) -> None:
        row = self.connection.execute(
            "SELECT started_at, ended_at, duration_seconds, end_source FROM process_sessions WHERE session_id=?",
            (session_id,),
        ).fetchone()
        if row is None:
            return
        if row["ended_at"] is not None:
            return
        try:
            started_at = datetime.fromisoformat(str(row["started_at"]))
        except ValueError:
            started_at = now or utcnow()
        ended_at, duration = self._infer_session_end(
            session_id, started_at, row["duration_seconds"], now=now,
        )
        ended_txt = utc_text(ended_at)
        with self.connection:
            self.connection.execute(
                "UPDATE process_sessions SET ended_at=?, duration_seconds=?, "
                "end_source=coalesce(end_source, 'exit_unavailable') "
                "WHERE session_id=? AND ended_at IS NULL",
                (ended_txt, duration, session_id),
            )
            self.connection.execute(
                "UPDATE status_sessions SET ended_at=? WHERE process_session_id=? AND ended_at IS NULL",
                (ended_txt, session_id),
            )

    def reconcile_orphan_sessions(
        self,
        *,
        active_session_id: str | None = None,
        active_pid: int | None = None,
        keep_newest_open: bool = False,
        now: datetime | None = None,
    ) -> int:
        """Close all orphaned ``ended_at IS NULL`` sessions safely, preserving 100% of events.

        Enforces the single-live-session invariant: at most ONE session may
        remain open (the session matching ``active_session_id``, or the newest
        ``end_source IS NULL`` session matching ``active_pid``, or when
        ``keep_newest_open=True`` the newest ``end_source IS NULL`` session).
        All older or untracked ``exit_unavailable`` rows are closed using their
        last observed activity timestamp so History never displays ``Ongoing``
        on past sessions.
        """
        rows = self.connection.execute(
            "SELECT session_id, pid, started_at, duration_seconds, end_source "
            "FROM process_sessions WHERE ended_at IS NULL "
            "ORDER BY started_at DESC, rowid DESC",
        ).fetchall()
        keep_id: str | None = None
        if active_session_id:
            keep_id = str(active_session_id)
        elif active_pid is not None and active_pid > 0:
            for row in rows:
                if int(row["pid"]) == int(active_pid) and row["end_source"] is None:
                    keep_id = str(row["session_id"])
                    break
        elif keep_newest_open:
            for row in rows:
                if row["end_source"] is None:
                    keep_id = str(row["session_id"])
                    break

        reconciled = 0
        for row in rows:
            sid = str(row["session_id"])
            if keep_id is not None and sid == keep_id:
                continue
            try:
                started_at = datetime.fromisoformat(str(row["started_at"]))
            except ValueError:
                started_at = now or utcnow()
            ended_at, duration = self._infer_session_end(
                sid, started_at, row["duration_seconds"], now=now,
            )
            ended_txt = utc_text(ended_at)
            with self.connection:
                self.connection.execute(
                    "UPDATE process_sessions SET ended_at=?, duration_seconds=?, "
                    "end_source=coalesce(end_source, 'reconciled_orphan') "
                    "WHERE session_id=? AND ended_at IS NULL",
                    (ended_txt, duration, sid),
                )
                self.connection.execute(
                    "UPDATE status_sessions SET ended_at=? WHERE process_session_id=? AND ended_at IS NULL",
                    (ended_txt, sid),
                )
            reconciled += 1

        # Also close any stray open status_sessions whose parent process is already closed.
        stray_rows = self.connection.execute(
            """SELECT s.status_session_id, p.ended_at AS p_ended
               FROM status_sessions s
               JOIN process_sessions p ON p.session_id = s.process_session_id
               WHERE s.ended_at IS NULL AND p.ended_at IS NOT NULL""",
        ).fetchall()
        if stray_rows:
            with self.connection:
                for sr in stray_rows:
                    self.connection.execute(
                        "UPDATE status_sessions SET ended_at=? WHERE status_session_id=? AND ended_at IS NULL",
                        (sr["p_ended"], sr["status_session_id"]),
                    )
        return reconciled

    def reconcile_expired_sessions(
        self,
        *,
        active_session_id: str | None = None,
        now: datetime | None = None,
        default_server_region: str = DEFAULT_SERVER_REGION,
    ) -> int:
        """Server-day-aware reconciliation that preserves same-day interrupted sessions (Bảo lưu).

        - NEVER closes an open session (``ended_at IS NULL AND end_source IS NULL``)
          whose ``server_day_key == current_server_day`` (keeping at most 1 open per
          ``(uid, server_day_key)``, preferring ``active_session_id`` or newest).
        - Auto-closes any open session from a PREVIOUS server day
          (``server_day_key < today``) with ``end_source='expired_previous_day'``
          at ``min(reset_dt, last_seen)``.
        - Closes any open row that already has a non-null ``end_source`` or any stray
          open ``status_sessions`` whose parent ``process_sessions`` is already closed.
        """
        from datetime import date as _date

        check_now = now or utcnow()
        rows = self.connection.execute(
            "SELECT * FROM process_sessions WHERE ended_at IS NULL "
            "ORDER BY started_at DESC, rowid DESC",
        ).fetchall()

        kept_keys: set[tuple[str | None, str]] = set()
        if active_session_id:
            for row in rows:
                if str(row["session_id"]) == str(active_session_id) and row["end_source"] is None:
                    r_day, _prof = self._session_server_day_and_profile(
                        row, default_server_region=default_server_region,
                    )
                    r_uid = str(row["uid"]) if ("uid" in row.keys() and row["uid"]) else None
                    kept_keys.add((r_uid, r_day))
                    break

        reconciled = 0
        for row in rows:
            sid = str(row["session_id"])
            if active_session_id and sid == str(active_session_id) and row["end_source"] is None:
                continue
            try:
                started_at = datetime.fromisoformat(str(row["started_at"]))
            except ValueError:
                started_at = check_now

            row_day, profile = self._session_server_day_and_profile(
                row, default_server_region=default_server_region,
            )
            today_key = str(profile.server_day(check_now))
            row_uid = str(row["uid"]) if ("uid" in row.keys() and row["uid"]) else None
            acc = float(row["accumulated_seconds"] or 0.0) if "accumulated_seconds" in row.keys() else 0.0
            base_dur = max(acc, float(row["duration_seconds"] or 0.0))

            if row["end_source"] is not None:
                ended_at, duration = self._infer_session_end(sid, started_at, base_dur, now=check_now)
                ended_txt = utc_text(ended_at)
                with self.connection:
                    self.connection.execute(
                        "UPDATE process_sessions SET ended_at=?, duration_seconds=? "
                        "WHERE session_id=? AND ended_at IS NULL",
                        (ended_txt, duration, sid),
                    )
                    self.connection.execute(
                        "UPDATE status_sessions SET ended_at=? WHERE process_session_id=? AND ended_at IS NULL",
                        (ended_txt, sid),
                    )
                reconciled += 1
                continue

            if row_day < today_key:
                try:
                    next_day = _date.fromisoformat(row_day) + timedelta(days=1)
                    reset_dt = profile.day_start(next_day)
                except Exception:
                    reset_dt = check_now
                clamp_upper = min(check_now, reset_dt)
                ended_at, duration = self._infer_session_end(sid, started_at, base_dur, now=clamp_upper)
                if ended_at > reset_dt and started_at <= reset_dt:
                    ended_at = reset_dt
                duration = max(base_dur, duration)
                ended_txt = utc_text(ended_at)
                with self.connection:
                    self.connection.execute(
                        "UPDATE process_sessions SET ended_at=?, duration_seconds=?, "
                        "accumulated_seconds=MAX(COALESCE(accumulated_seconds, 0.0), ?), "
                        "end_source='expired_previous_day' "
                        "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                        (ended_txt, duration, duration, sid),
                    )
                    self.connection.execute(
                        "UPDATE status_sessions SET ended_at=? WHERE process_session_id=? AND ended_at IS NULL",
                        (ended_txt, sid),
                    )
                reconciled += 1
                continue

            # Same server day: preserve the newest open session per (uid, server_day_key)!
            scope_key = (row_uid, row_day)
            if scope_key not in kept_keys:
                kept_keys.add(scope_key)
                continue

            # Duplicate open session for the exact same (uid, server_day_key) -> close older extra
            ended_at, duration = self._infer_session_end(sid, started_at, base_dur, now=check_now)
            ended_txt = utc_text(ended_at)
            with self.connection:
                self.connection.execute(
                    "UPDATE process_sessions SET ended_at=?, duration_seconds=?, "
                    "end_source='reconciled_orphan' "
                    "WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
                    (ended_txt, duration, sid),
                )
                self.connection.execute(
                    "UPDATE status_sessions SET ended_at=? WHERE process_session_id=? AND ended_at IS NULL",
                    (ended_txt, sid),
                )
            reconciled += 1

        stray_rows = self.connection.execute(
            """SELECT s.status_session_id, p.ended_at AS p_ended
               FROM status_sessions s
               JOIN process_sessions p ON p.session_id = s.process_session_id
               WHERE s.ended_at IS NULL AND p.ended_at IS NOT NULL""",
        ).fetchall()
        if stray_rows:
            with self.connection:
                for sr in stray_rows:
                    self.connection.execute(
                        "UPDATE status_sessions SET ended_at=? WHERE status_session_id=? AND ended_at IS NULL",
                        (sr["p_ended"], sr["status_session_id"]),
                    )
        return reconciled

    def record_farm_timer(
        self,
        session: ProcessSession | str,
        *,
        category: str,
        started_at: datetime,
        ended_at: datetime,
        duration_seconds: float,
        caught_count: int,
        uid: str | None = None,
    ) -> dict:
        """Persist one completed fauna stopwatch run scoped to ``session_id`` and optional ``uid``."""
        valid_categories = {"fish", "shore_creatures", "insects"}
        norm_cat = str(category or "").strip().casefold()
        if norm_cat not in valid_categories:
            raise ValueError(f"unsupported farm timer category: {category!r}")
        session_id = session.session_id if isinstance(session, ProcessSession) else str(session)
        norm_uid = _normalize_uid(uid) if uid is not None else None
        dur = max(0.0, float(duration_seconds))
        cnt = max(0, int(caught_count))
        spc = round(dur / cnt, 2) if (cnt > 0 and dur > 0.0) else None
        s_txt = utc_text(started_at)
        e_txt = utc_text(ended_at)
        with self.connection:
            cur = self.connection.execute(
                "INSERT INTO farm_timer_runs(session_id, uid, category, started_at, ended_at, "
                "duration_seconds, caught_count, seconds_per_catch) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (session_id, norm_uid, norm_cat, s_txt, e_txt, round(dur, 2), cnt, spc),
            )
            run_id = int(cur.lastrowid or 0)
        return {
            "run_id": run_id,
            "session_id": session_id,
            "uid": norm_uid,
            "category": norm_cat,
            "started_at": s_txt,
            "ended_at": e_txt,
            "duration_seconds": round(dur, 2),
            "caught_count": cnt,
            "seconds_per_catch": spc,
        }

    def farm_timer_runs(
        self,
        session_id: str | None = None,
        *,
        uid: str | None = None,
    ) -> list[dict]:
        """Return persisted fauna stopwatch runs filtered by ``session_id`` and/or ``uid``."""
        if not getattr(self, "_has_farm_timer_runs", False):
            return []
        clauses: list[str] = []
        params: list[object] = []
        if session_id is not None:
            clauses.append("session_id=?")
            params.append(str(session_id))
        if uid is not None:
            clauses.append("uid=?")
            params.append(_normalize_uid(uid))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.connection.execute(
            f"SELECT * FROM farm_timer_runs{where} ORDER BY started_at, run_id",
            params,
        )
        return [dict(row) for row in rows]

    def sessions(self, *, recent_limit: int | None = None, uid: str | None = None) -> list[dict]:
        uid = _normalize_uid(uid)
        if uid is not None and not self._uid_scoped_processes:
            return []
        where = ""
        params: list[object] = []
        if uid is not None:
            where = (
                " WHERE uid=? OR EXISTS (SELECT 1 FROM status_sessions s "
                "WHERE s.process_session_id=process_sessions.session_id AND s.uid=?) "
            )
            params.extend((uid, uid))
        if recent_limit is None:
            rows = self.connection.execute(
                f"SELECT * FROM process_sessions{where} ORDER BY started_at", params,
            )
        else:
            rows = self.connection.execute(
                f"SELECT * FROM process_sessions{where} ORDER BY started_at DESC, session_id DESC LIMIT ?",
                (*params, recent_limit),
            )
        return [dict(row) for row in rows]

    def record_uid_seen(
        self,
        uid: str,
        *,
        display_name: str | None = None,
        name_source: str | None = None,
        seen_at: datetime | None = None,
        increment_session: bool = False,
        server_region: str | None = None,
        star_code: str | None | object = _UNSET,
    ) -> dict:
        uid = _normalize_uid(uid)
        assert uid is not None
        clean_name = display_name.strip() if isinstance(display_name, str) and display_name.strip() else None
        if clean_name in {f"UID {uid}", uid} and name_source != "user_setting":
            clean_name = None
        region_insert = normalize_server_region(server_region, default=DEFAULT_SERVER_REGION)
        region_update = normalize_server_region(server_region) if server_region is not None else None
        clean_code = (
            None
            if star_code is _UNSET or star_code is None or not str(star_code).strip()
            else str(star_code).strip()
        )
        update_code_flag = 0 if star_code is _UNSET else 1
        stamp = utc_text(seen_at or utcnow())
        inc = 1 if increment_session else 0
        with self.connection:
            self.connection.execute(
                """INSERT INTO uid_profiles(
                       uid, display_name, first_seen_at, last_seen_at, total_sessions,
                       name_source, updated_at, server_region, star_code
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(uid) DO UPDATE SET
                       display_name=CASE
                           WHEN uid_profiles.name_source='user_setting'
                                AND COALESCE(excluded.name_source, '') != 'user_setting'
                                AND uid_profiles.display_name IS NOT NULL
                                AND TRIM(uid_profiles.display_name) != ''
                           THEN uid_profiles.display_name
                           ELSE COALESCE(excluded.display_name, uid_profiles.display_name)
                       END,
                       name_source=CASE
                           WHEN uid_profiles.name_source='user_setting'
                                AND COALESCE(excluded.name_source, '') != 'user_setting'
                           THEN uid_profiles.name_source
                           WHEN excluded.display_name IS NOT NULL THEN excluded.name_source
                           ELSE uid_profiles.name_source
                       END,
                       last_seen_at=excluded.last_seen_at,
                       total_sessions=uid_profiles.total_sessions + ?,
                       updated_at=excluded.updated_at,
                       server_region=COALESCE(?, uid_profiles.server_region),
                       star_code=CASE WHEN ? = 1 THEN ? ELSE uid_profiles.star_code END""",
                (
                    uid, clean_name, stamp, stamp, inc, name_source if clean_name else None,
                    stamp, region_insert, clean_code, inc, region_update, update_code_flag, clean_code,
                ),
            )
            row = self.connection.execute("SELECT * FROM uid_profiles WHERE uid=?", (uid,)).fetchone()
        return dict(row)

    def update_uid_profile(
        self,
        uid: str,
        *,
        display_name: str | None = None,
        server_region: str | None = None,
        star_code: str | None | object = _UNSET,
    ) -> dict:
        """Persist explicit per-UID ``server_region``, ``star_code``, and/or ``display_name``."""
        return self.record_uid_seen(
            uid,
            display_name=display_name,
            name_source="user_setting" if display_name is not None else None,
            server_region=server_region,
            star_code=star_code,
        )

    def uid_profile(self, uid: str) -> dict | None:
        uid = _normalize_uid(uid)
        if uid is None or not self._has_uid_profiles:
            return None
        row = self.connection.execute("SELECT * FROM uid_profiles WHERE uid=?", (uid,)).fetchone()
        if not row:
            return None
        data = dict(row)
        data.setdefault("server_region", DEFAULT_SERVER_REGION)
        data.setdefault("star_code", None)
        return data

    def uid_profiles(self) -> list[dict]:
        if not self._has_uid_profiles:
            return []
        cols = {r[1] for r in self.connection.execute("PRAGMA table_info(uid_profiles)")}
        extra = ""
        if "server_region" in cols:
            extra += ", server_region"
        if "star_code" in cols:
            extra += ", star_code"
        rows = self.connection.execute(
            f"SELECT uid, display_name, first_seen_at, last_seen_at, total_sessions, name_source, updated_at{extra} "
            "FROM uid_profiles ORDER BY last_seen_at DESC, uid ASC",
        ).fetchall()
        counts: dict[str, int] = {}
        if self._uid_scoped_events:
            for crow in self.connection.execute(
                "SELECT uid, count(*) AS cnt FROM accepted_events WHERE uid IS NOT NULL GROUP BY uid"
            ):
                counts[crow["uid"]] = int(crow["cnt"])
        result: list[dict] = []
        for row in rows:
            item = dict(row)
            raw_code = item.pop("star_code", None)
            item["server_region"] = normalize_server_region(
                item.get("server_region"), default=DEFAULT_SERVER_REGION,
            )
            item["has_star_code"] = bool(isinstance(raw_code, str) and raw_code.strip())
            item["event_count"] = counts.get(item["uid"], 0)
            result.append(item)
        return result

    def rename_uid_profile(self, old_uid: str, new_uid: str, *, display_name: str | None = None) -> dict[str, object]:
        """Safely migrate a UID profile and all scoped history rows to ``new_uid``."""
        src = _normalize_uid(old_uid)
        dst = _normalize_uid(new_uid)
        if src is None or dst is None:
            raise ValueError("Invalid UID.")
        if src == dst:
            return {"old_uid": src, "new_uid": dst, "migrated": False, "events_updated": 0, "sessions_updated": 0}
        events_updated = 0
        sessions_updated = 0
        with self.connection:
            if self._has_uid_profiles:
                existing_dst = self.connection.execute("SELECT 1 FROM uid_profiles WHERE uid=?", (dst,)).fetchone()
                src_row = self.connection.execute("SELECT * FROM uid_profiles WHERE uid=?", (src,)).fetchone()
                if existing_dst is not None:
                    if src_row is not None:
                        self.connection.execute("DELETE FROM uid_profiles WHERE uid=?", (src,))
                elif src_row is not None:
                    new_name = (
                        display_name.strip()
                        if isinstance(display_name, str) and display_name.strip()
                        else src_row["display_name"]
                    )
                    new_source = "user_setting" if (isinstance(display_name, str) and display_name.strip()) else src_row["name_source"]
                    self.connection.execute(
                        "UPDATE uid_profiles SET uid=?, display_name=?, name_source=?, updated_at=? WHERE uid=?",
                        (dst, new_name, new_source, utc_text(utcnow()), src),
                    )
            if self._uid_scoped_events:
                rows = self.connection.execute(
                    "SELECT event_id, payload_json FROM accepted_events WHERE uid=?",
                    (src,),
                ).fetchall()
                for row in rows:
                    try:
                        payload = json.loads(row["payload_json"])
                    except (TypeError, ValueError):
                        payload = None
                    if isinstance(payload, dict):
                        payload["uid"] = dst
                        self.connection.execute(
                            "UPDATE accepted_events SET uid=?, payload_json=? WHERE event_id=?",
                            (dst, json.dumps(payload, ensure_ascii=False), row["event_id"]),
                        )
                    else:
                        self.connection.execute(
                            "UPDATE accepted_events SET uid=? WHERE event_id=?",
                            (dst, row["event_id"]),
                        )
                events_updated = len(rows)
            if self._uid_scoped_sessions:
                cur_s = self.connection.execute("UPDATE status_sessions SET uid=? WHERE uid=?", (dst, src))
                sessions_updated += max(0, cur_s.rowcount)
            if self._uid_scoped_processes:
                cur_p = self.connection.execute("UPDATE process_sessions SET uid=? WHERE uid=?", (dst, src))
                sessions_updated += max(0, cur_p.rowcount)
            if getattr(self, "_has_farm_timer_runs", False):
                self.connection.execute("UPDATE farm_timer_runs SET uid=? WHERE uid=?", (dst, src))
        return {
            "old_uid": src,
            "new_uid": dst,
            "migrated": True,
            "events_updated": events_updated,
            "sessions_updated": sessions_updated,
        }

    def delete_uid_profile(
        self,
        uid: str,
        *,
        reassign_to_uid: str | None = None,
        active_uid: str | None = None,
    ) -> dict[str, object]:
        """Remove a UID profile cleanly while preserving accepted events.

        Refuses to delete ``active_uid`` when supplied.  When ``reassign_to_uid``
        is provided, any events/sessions referencing ``uid`` are re-attributed
        to ``reassign_to_uid``; otherwise their ``uid`` column is cleared to
        ``NULL`` so accepted history stays intact with zero broken links.
        """
        uid = _normalize_uid(uid)
        assert uid is not None
        if active_uid is not None and _normalize_uid(active_uid) == uid:
            raise ValueError(f"Cannot delete active live UID {uid}.")
        target_uid = _normalize_uid(reassign_to_uid) if reassign_to_uid is not None else None
        if target_uid is not None and target_uid == uid:
            raise ValueError("reassign_to_uid must differ from uid")
        events_updated = 0
        sessions_updated = 0
        deleted = False
        with self.connection:
            if self._uid_scoped_events:
                rows = self.connection.execute(
                    "SELECT event_id, payload_json FROM accepted_events WHERE uid=?",
                    (uid,),
                ).fetchall()
                for row in rows:
                    try:
                        payload = json.loads(row["payload_json"])
                    except (TypeError, ValueError):
                        payload = None
                    if isinstance(payload, dict):
                        if target_uid is not None:
                            payload["uid"] = target_uid
                        else:
                            payload.pop("uid", None)
                        new_json = json.dumps(payload, ensure_ascii=False)
                        self.connection.execute(
                            "UPDATE accepted_events SET uid=?, payload_json=? WHERE event_id=?",
                            (target_uid, new_json, row["event_id"]),
                        )
                    else:
                        self.connection.execute(
                            "UPDATE accepted_events SET uid=? WHERE event_id=?",
                            (target_uid, row["event_id"]),
                        )
                events_updated = len(rows)
            if self._uid_scoped_sessions:
                cur_s = self.connection.execute(
                    "UPDATE status_sessions SET uid=? WHERE uid=?",
                    (target_uid, uid),
                )
                sessions_updated += max(0, cur_s.rowcount)
            if self._uid_scoped_processes:
                cur_p = self.connection.execute(
                    "UPDATE process_sessions SET uid=? WHERE uid=?",
                    (target_uid, uid),
                )
                sessions_updated += max(0, cur_p.rowcount)
            if self._has_uid_profiles:
                cur_u = self.connection.execute("DELETE FROM uid_profiles WHERE uid=?", (uid,))
                deleted = cur_u.rowcount > 0
        return {
            "deleted": deleted,
            "uid": uid,
            "reassigned_to": target_uid,
            "events_updated": events_updated,
            "sessions_updated": sessions_updated,
        }

    def active_uid(self) -> str | None:
        if self._uid_scoped_sessions:
            row = self.connection.execute(
                """SELECT s.uid FROM status_sessions s
                   JOIN process_sessions p ON p.session_id=s.process_session_id
                   WHERE p.ended_at IS NULL AND p.end_source IS NULL
                   AND s.ended_at IS NULL AND s.uid IS NOT NULL
                   ORDER BY s.rowid DESC LIMIT 1""",
            ).fetchone()
            if row and row["uid"]:
                return str(row["uid"])
        if self._uid_scoped_processes:
            row = self.connection.execute(
                """SELECT uid FROM process_sessions
                   WHERE ended_at IS NULL AND end_source IS NULL AND uid IS NOT NULL
                   ORDER BY started_at DESC, rowid DESC LIMIT 1""",
            ).fetchone()
            if row and row["uid"]:
                return str(row["uid"])
        if self._has_uid_profiles:
            row = self.connection.execute(
                "SELECT uid FROM uid_profiles ORDER BY last_seen_at DESC, rowid DESC LIMIT 1",
            ).fetchone()
            if row and row["uid"]:
                return str(row["uid"])
        return None

    def bind_session_uid(
        self,
        session_id: str,
        uid: str,
        *,
        status_session_id: str | None = None,
        claim_unscoped: bool = False,
    ) -> None:
        uid = _normalize_uid(uid)
        assert uid is not None
        with self.connection:
            self.connection.execute(
                "UPDATE process_sessions SET uid=? WHERE session_id=? AND uid IS NULL",
                (uid, session_id),
            )
            if status_session_id is not None:
                self.connection.execute(
                    "UPDATE status_sessions SET uid=? WHERE status_session_id=? AND uid IS NULL",
                    (uid, status_session_id),
                )
            if claim_unscoped:
                if status_session_id is not None:
                    self.connection.execute(
                        "UPDATE accepted_events SET uid=? WHERE session_id=? AND status_session_id=? AND uid IS NULL",
                        (uid, session_id, status_session_id),
                    )
                else:
                    self.connection.execute(
                        "UPDATE accepted_events SET uid=? WHERE session_id=? AND uid IS NULL",
                        (uid, session_id),
                    )

    def event_count(self) -> int:
        return self.connection.execute("SELECT count(*) FROM accepted_events").fetchone()[0]

    def session_metrics(self, session_id: str) -> dict:
        row = self.connection.execute(
            "SELECT stamina_spent, stamina_current, food_used, food_current_total, "
            "hud_metrics_observed FROM session_metrics WHERE session_id=?", (session_id,),
        ).fetchone()
        return dict(row) if row else {}

    def save_session_metrics(self, session_id: str, metrics: Mapping[str, object]) -> None:
        """Persist the fixed-HUD counters without creating a fake activity event."""
        now = utc_text(utcnow())
        with self.connection:
            if not self.connection.execute(
                """SELECT 1 FROM process_sessions WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL
                   AND NOT EXISTS (SELECT 1 FROM status_sessions WHERE process_session_id=?)""",
                (session_id, session_id),
            ).fetchone():
                return
            self.connection.execute(
                """INSERT INTO session_metrics(
                       session_id, stamina_spent, stamina_current, food_used,
                       food_current_total, hud_metrics_observed, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(session_id) DO UPDATE SET
                       stamina_spent=excluded.stamina_spent,
                       stamina_current=excluded.stamina_current,
                       food_used=excluded.food_used,
                       food_current_total=excluded.food_current_total,
                       hud_metrics_observed=excluded.hud_metrics_observed,
                       updated_at=excluded.updated_at""",
                (session_id, metrics.get("stamina_spent"), metrics.get("stamina_current"),
                 metrics.get("food_used"), metrics.get("food_current_total"),
                 int(bool(metrics.get("hud_metrics_observed"))), now),
            )

    def open_status_session(self, process_session_id: str | None, *, server_day_key: str,
                            server_region: str | None, server_timezone: str | None,
                            reset_hour: int, started_at: datetime, uid: str | None = None,
                            close_previous_at: datetime | None = None) -> str:
        """Resume this day (and optional UID) or close/open in one transaction, leaving closed rows intact."""
        uid = _normalize_uid(uid)
        stamp = utc_text(started_at)
        close_stamp = utc_text(close_previous_at) if close_previous_at is not None else stamp
        with self.connection:
            if self.connection.execute(
                "SELECT 1 FROM process_sessions WHERE session_id=? AND (ended_at IS NOT NULL OR end_source IS NOT NULL)",
                (process_session_id,),
            ).fetchone():
                raise ValueError("cannot open status for a closed process")
            if uid is None:
                active = self.connection.execute(
                    "SELECT status_session_id, reset_hour FROM status_sessions WHERE process_session_id IS ? "
                    "AND server_day_key=? AND server_region IS ? AND server_timezone IS ? "
                    "AND ended_at IS NULL ORDER BY rowid DESC LIMIT 1",
                    (process_session_id, server_day_key, server_region, server_timezone),
                ).fetchone()
                if active:
                    if active["reset_hour"] == reset_hour:
                        return active["status_session_id"]
                    if active["reset_hour"] == 4 and reset_hour == 6:
                        self.connection.execute(
                            "UPDATE status_sessions SET reset_hour=? WHERE status_session_id=?",
                            (reset_hour, active["status_session_id"]),
                        )
                        return active["status_session_id"]
            else:
                existing = self.connection.execute(
                    "SELECT status_session_id, ended_at, reset_hour FROM status_sessions WHERE process_session_id IS ? "
                    "AND server_day_key=? AND server_region IS ? AND server_timezone IS ? "
                    "AND reset_hour=? AND uid=? ORDER BY rowid DESC LIMIT 1",
                    (process_session_id, server_day_key, server_region, server_timezone, reset_hour, uid),
                ).fetchone()
                if existing is None and reset_hour == 6:
                    existing = self.connection.execute(
                        "SELECT status_session_id, ended_at, reset_hour FROM status_sessions WHERE process_session_id IS ? "
                        "AND server_day_key=? AND server_region IS ? AND server_timezone IS ? "
                        "AND reset_hour=4 AND uid=? AND ended_at IS NULL ORDER BY rowid DESC LIMIT 1",
                        (process_session_id, server_day_key, server_region, server_timezone, uid),
                    ).fetchone()
                    if existing is not None:
                        self.connection.execute(
                            "UPDATE status_sessions SET reset_hour=? WHERE status_session_id=?",
                            (reset_hour, existing["status_session_id"]),
                        )
                if existing:
                    status_id = existing["status_session_id"]
                    self.connection.execute(
                        "UPDATE status_sessions SET ended_at=? WHERE process_session_id IS ? "
                        "AND ended_at IS NULL AND status_session_id != ?",
                        (stamp, process_session_id, status_id),
                    )
                    if existing["ended_at"] is not None:
                        self.connection.execute(
                            "UPDATE status_sessions SET ended_at=NULL WHERE status_session_id=?",
                            (status_id,),
                        )
                    return status_id
            self.connection.execute(
                "UPDATE status_sessions SET ended_at=? WHERE process_session_id IS ? AND ended_at IS NULL",
                (close_stamp, process_session_id),
            )
            base = f"{process_session_id or 'standalone'}:{server_day_key}"
            prefix = f"{base}:uid:{uid}" if uid else base
            status_id = prefix
            suffix = 0
            while self.connection.execute(
                "SELECT 1 FROM status_sessions WHERE status_session_id=?", (status_id,),
            ).fetchone():
                suffix += 1
                status_id = f"{prefix}:{suffix}"
            self.connection.execute(
                "INSERT INTO status_sessions(status_session_id, process_session_id, server_day_key, "
                "server_region, server_timezone, reset_hour, started_at, ended_at, uid) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                (status_id, process_session_id, server_day_key, server_region,
                 server_timezone, reset_hour, stamp, uid),
            )
        return status_id

    def status_started_at(self, status_session_id: str) -> datetime:
        row = self.connection.execute(
            "SELECT started_at FROM status_sessions WHERE status_session_id=?", (status_session_id,),
        ).fetchone()
        return datetime.fromisoformat(row[0])

    def status_session_uid(self, status_session_id: str | None) -> str | None:
        if not status_session_id or not self._uid_scoped_sessions:
            return None
        row = self.connection.execute(
            "SELECT uid FROM status_sessions WHERE status_session_id=?", (status_session_id,),
        ).fetchone()
        return str(row["uid"]) if row and row["uid"] else None

    def status_metrics(self, status_session_id: str) -> dict:
        row = self.connection.execute(
            "SELECT metrics_json FROM status_metrics WHERE status_session_id=?", (status_session_id,),
        ).fetchone()
        return json.loads(row[0]) if row else {}

    def latest_detected_game_language(self) -> tuple[str | None, str | None]:
        """Return ``(locale, source)`` from the newest recorded runtime metrics snapshot, or ``(None, None)``."""
        try:
            row = self.connection.execute(
                """SELECT sm.metrics_json
                   FROM status_metrics sm
                   JOIN status_sessions ss ON ss.status_session_id = sm.status_session_id
                   ORDER BY ss.started_at DESC, sm.rowid DESC
                   LIMIT 1"""
            ).fetchone()
            if row and row[0]:
                data = json.loads(row[0])
                lang = data.get("detected_game_language")
                src = data.get("detected_game_language_source")
                if isinstance(lang, str) and lang.strip():
                    return lang.strip(), (str(src).strip() if isinstance(src, str) and src.strip() else None)
        except (sqlite3.Error, ValueError, TypeError):
            pass
        return None, None

    def save_status_metrics(self, status_session_id: str, metrics: Mapping[str, object]) -> None:
        """A stale HUD handoff must never replace a closed day's snapshot."""
        if metrics.get("status_session_id") != status_session_id:
            return
        with self.connection:
            self.connection.execute(
                """INSERT INTO status_metrics(status_session_id, metrics_json)
                   SELECT status_session_id, ? FROM status_sessions
                   WHERE status_session_id=? AND server_day_key=? AND process_session_id IS ? AND ended_at IS NULL
                   AND NOT EXISTS (SELECT 1 FROM process_sessions WHERE session_id=process_session_id
                                   AND (ended_at IS NOT NULL OR end_source IS NOT NULL))
                   ON CONFLICT(status_session_id) DO UPDATE SET metrics_json=excluded.metrics_json""",
                (json.dumps(dict(metrics)), status_session_id, metrics.get("server_day_key"),
                 metrics.get("process_session_id")),
            )

    def close_status_session(self, status_session_id: str | None, *, ended_at: datetime) -> None:
        if not status_session_id:
            return
        self.flush(checkpoint=False)
        with self.connection:
            self.connection.execute(
                "UPDATE status_sessions SET ended_at=? WHERE status_session_id=? AND ended_at IS NULL",
                (utc_text(ended_at), status_session_id),
            )
        self.flush(checkpoint=True)

    def status_sessions(self, process_session_id: str | None = None) -> list[dict]:
        if process_session_id is None:
            rows = self.connection.execute("SELECT * FROM status_sessions ORDER BY started_at")
        else:
            rows = self.connection.execute(
                "SELECT * FROM status_sessions WHERE process_session_id=? ORDER BY started_at",
                (process_session_id,),
            )
        return [dict(row) for row in rows]

    def _current_scope(self, *, uid: str | None = None) -> tuple[str | None, str | None]:
        """Never substitute an older process or closed day for the latest one."""
        uid = _normalize_uid(uid)
        if not self._scoped_events:
            # An unmigrated, read-only file only has lifetime and explicit history.
            return None, None
        if uid is not None and not self._uid_scoped_sessions:
            return None, None
        process = self.connection.execute(
            "SELECT * FROM process_sessions ORDER BY started_at DESC, rowid DESC LIMIT 1",
        ).fetchone()
        if not process or process["end_source"] is not None or process["ended_at"] is not None:
            return None, None
        session_id = process["session_id"]
        if uid is not None:
            status = self.connection.execute(
                "SELECT * FROM status_sessions WHERE process_session_id=? AND uid=? ORDER BY rowid DESC LIMIT 1",
                (session_id, uid),
            ).fetchone()
            if status is None:
                return None, None
            profile = StaminaServerProfile(status["server_region"], status["server_timezone"], status["reset_hour"])
            if str(profile.server_day(utcnow())) != status["server_day_key"]:
                return None, None
            return session_id, status["status_session_id"]
        status = self.connection.execute(
            "SELECT * FROM status_sessions WHERE process_session_id=? ORDER BY rowid DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        if status is None:
            return None, None
        profile = StaminaServerProfile(status["server_region"], status["server_timezone"], status["reset_hour"])
        if status["ended_at"] is not None or str(profile.server_day(utcnow())) != status["server_day_key"]:
            return None, None
        return session_id, status["status_session_id"]

    def activity_summary(self, *, uid: str | None = None) -> dict:
        """Current server-day receipts and all-time accepted events are separate."""
        uid = _normalize_uid(uid)
        if uid is not None and not self._uid_scoped_events:
            return {"lifetime_events": 0, "session_events": 0}
        session_id, status_id = self._current_scope(uid=uid)
        scope = "AND status_session_id=?" if status_id else ""
        keys = (session_id, status_id) if status_id else (session_id,)
        active = sorted(ACTIVE_ACTIVITY_TYPES)
        placeholders = ", ".join("?" for _ in active)
        groups = sorted(GATHER_ALLOWED_CATEGORIES)
        gather_keys = ", ".join("?" for _ in groups)
        uid_clause = "AND uid=?" if uid is not None else ""
        uid_params = (uid,) if uid is not None else ()
        row = self.connection.execute(f"""
            SELECT count(*) AS lifetime_events,
                   count(CASE WHEN session_id=? {scope}
                              AND (event_type!='gather' OR category IN ({gather_keys})) THEN 1 END) AS session_events
            FROM accepted_events WHERE event_type IN ({placeholders}) {uid_clause}
        """, (*keys, *groups, *active, *uid_params)).fetchone()
        return dict(row)

    def tier_summary(self, session_id: str | None = None, *, uid: str | None = None) -> dict:
        """Default to the current projection. Explicit IDs select complete process history."""
        uid = _normalize_uid(uid)
        if uid is not None and not self._uid_scoped_events:
            return {"session_id": session_id, "domains": [], "items": [], "stamina": stamina_summary(0, 0, 0)}
        status_id = None
        if session_id is None:
            session_id, status_id = self._current_scope(uid=uid)
        scope = "AND status_session_id=?" if status_id else ""
        keys = (session_id, status_id) if status_id else (session_id,)
        uid_clause = "AND uid=?" if uid is not None else ""
        uid_params = (uid,) if uid is not None else ()
        active = sorted(ACTIVE_ACTIVITY_TYPES)
        placeholders = ", ".join("?" for _ in active)
        rows = self.connection.execute(f"""
            SELECT event_type, category, canonical_id, max(json_extract(payload_json, '$.name')) AS name,
                   json_extract(payload_json, '$.tier') AS tier,
                   json_extract(payload_json, '$.tier_color') AS color, count(*) AS count,
                   sum(json_extract(payload_json, '$.quantity')) AS quantity,
                   count(json_extract(payload_json, '$.stamina_spent')) AS verified_stamina,
                   sum(json_extract(payload_json, '$.stamina_spent')) AS spent
            FROM accepted_events WHERE session_id=? {scope} {uid_clause} AND event_type IN ({placeholders})
            GROUP BY event_type, category, canonical_id, tier, color
            ORDER BY event_type, category, canonical_id, tier, color
        """, (*keys, *uid_params, *active))
        items = {}
        domains = {}
        event_count = verified_stamina = spent = 0
        for row in rows:
            if row["event_type"] == "gather" and row["category"] not in GATHER_ALLOWED_CATEGORIES:
                continue
            domain = activity_domain(row["event_type"], row["category"])
            gather = row["event_type"] in GATHER_EVENT_TYPES or row["event_type"] == "coin_pickup"
            tier = None if gather else activity_tier_token(row["tier"])
            label = rarity_label(tier) if tier else None
            item = items.setdefault((domain, row["canonical_id"], tier), {
                "domain": domain, "canonical_id": row["canonical_id"], "name": row["name"],
                "tier": tier, "tier_label": label, "count": 0, "colors": {},
            })
            group = domains.setdefault(domain, {"domain": domain, "count": 0, "tiers": {}})
            for bucket in (item, group):
                bucket["count"] += row["count"]
                if gather:
                    bucket.setdefault("quantity", None)
                    if row["quantity"] is not None:
                        bucket["quantity"] = (bucket["quantity"] or 0) + row["quantity"]
            event_count += row["count"]
            verified_stamina += row["verified_stamina"]
            spent += row["spent"] or 0
            if gather:
                continue
            tally = group["tiers"].setdefault(tier, {"tier": tier, "tier_label": label, "count": 0, "colors": {}})
            tally["count"] += row["count"]
            color = visual_hex(row["color"]) if tier else None
            for bucket in (item, tally):
                bucket["colors"][color] = bucket["colors"].get(color, 0) + row["count"]

        def with_color(row: dict) -> dict:
            colors = row.pop("colors")
            if not colors:
                return {**row, "color": None}
            if len(colors) == 1:
                return {**row, "color": next(iter(colors))}
            return {**row, "color": None,
                    "colors": [{"color": color, "count": count} for color, count in colors.items()]}

        return {
            "session_id": session_id,
            "domains": [{**group, "tiers": [with_color(tally) for tally in group["tiers"].values()]}
                        for group in domains.values()],
            "items": [with_color(item) for item in items.values()],
            "stamina": stamina_summary(spent, verified_stamina, event_count),
        }

    def history(self, session_id: str | None = None, *, uid: str | None = None) -> list[dict]:
        """Match tier_summary's default day scope and explicit process history."""
        uid = _normalize_uid(uid)
        if uid is not None and not self._uid_scoped_events:
            return []
        status_id = None
        if session_id is None:
            session_id, status_id = self._current_scope(uid=uid)
            if status_id is None:
                return []
        scope = "AND status_session_id=?" if status_id else ""
        keys = (session_id, status_id) if status_id else (session_id,)
        uid_clause = "AND uid=?" if uid is not None else ""
        uid_params = (uid,) if uid is not None else ()
        rows = self.connection.execute(
            f"SELECT event_id, payload_json FROM accepted_events WHERE session_id=? {scope} {uid_clause} ORDER BY rowid",
            (*keys, *uid_params),
        )
        return [{"event_id": row["event_id"], **json.loads(row["payload_json"])} for row in rows]

    def active_banner_ids(self, session: ProcessSession) -> set[str]:
        """Only visible occurrences suppress new receipts after restart."""
        row = self.connection.execute(
            """SELECT b.active_banners, e.banner_id FROM banner_continuity b
               JOIN accepted_events e ON e.event_id=b.active_event_id WHERE b.session_id=?""",
            (session.session_id,),
        ).fetchone()
        if not row:
            return set()
        if row["active_banners"] is not None:
            return set(json.loads(row["active_banners"]))
        return {row["banner_id"].split("#occurrence:", 1)[0]} if row["banner_id"] else set()

    def record(self, session: ProcessSession, event: ActivityEvent, *, status_session_id: str | None = None,
               uid: str | None = None, exclude_uncertain_queue_id: int | None = None) -> bool:
        if not event.verified_local:
            return False
        uid = _normalize_uid(uid)
        scope = self.connection.execute(
            """SELECT s.* FROM process_sessions p LEFT JOIN status_sessions s
               ON s.process_session_id=p.session_id AND s.ended_at IS NULL
               WHERE p.session_id=? AND p.pid=? AND p.started_at=?
               AND p.ended_at IS NULL AND p.end_source IS NULL
               AND (s.status_session_id IS NOT NULL OR NOT EXISTS
                    (SELECT 1 FROM status_sessions WHERE process_session_id=p.session_id))""",
            (session.session_id, session.pid, utc_text(session.started_at)),
        ).fetchone()
        if scope is None or scope["status_session_id"] != status_session_id:
            return False
        if status_session_id is not None:
            profile = StaminaServerProfile(scope["server_region"], scope["server_timezone"], scope["reset_hour"])
            if str(profile.server_day(event.occurred_at)) != scope["server_day_key"]:
                return False
        effective_uid = uid or (scope["uid"] if self._uid_scoped_sessions and scope["uid"] else None)
        active_banners = self.active_banner_ids(session)
        stored_banner_id = event.banner_id
        if stored_banner_id:
            if stored_banner_id in active_banners:
                return False
            active_banners.add(stored_banner_id)
            if self.connection.execute(
                "SELECT 1 FROM accepted_events WHERE session_id=? AND banner_id=?",
                (session.session_id, stored_banner_id),
            ).fetchone():
                stored_banner_id = f"{stored_banner_id}#occurrence:{event.frame_id}"
        identity = stored_banner_id or event.frame_id
        dedupe_key = json.dumps((session.session_id, bool(event.banner_id), identity, event.identity),
                                ensure_ascii=False, separators=(",", ":"))
        event_id = hashlib.sha256(dedupe_key.encode("utf-8")).hexdigest()
        payload = {**asdict(event), "banner_id": stored_banner_id, "stamina_spent": event.stamina_cost}
        if effective_uid is not None:
            payload["uid"] = effective_uid
        if self._wal_batch_enabled:
            self.connection.execute("SAVEPOINT pep_record_ev")
            try:
                cursor = self.connection.execute(
                    """INSERT OR IGNORE INTO accepted_events
                       (event_id,session_id,frame_id,banner_id,event_type,category,canonical_id,occurred_at,
                        payload_json,status_session_id,uid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (event_id, session.session_id, event.frame_id, stored_banner_id, event.event_type,
                     event.category, event.canonical_id, utc_text(event.occurred_at),
                     json.dumps(payload, default=lambda value: value.isoformat(), ensure_ascii=False),
                     status_session_id, effective_uid),
                )
                if cursor.rowcount:
                    self.connection.execute(
                        """INSERT INTO banner_continuity(session_id,active_event_id,active_banners) VALUES (?, ?, ?)
                           ON CONFLICT(session_id) DO UPDATE SET active_event_id=excluded.active_event_id,
                           active_banners=excluded.active_banners""", (session.session_id, event_id, json.dumps(sorted(active_banners))),
                    )
                    if self._has_render_outbox:
                        self.connection.execute(
                            """INSERT OR IGNORE INTO overlay_render_outbox
                               (event_id, session_id, status_session_id, enqueued_at, rendered_at, render_mode, render_batch_id)
                               VALUES (?, ?, ?, ?, NULL, NULL, NULL)""",
                            (event_id, session.session_id, status_session_id, utc_text(utcnow())),
                        )
                    if getattr(self, "_has_uncertain_events", False):
                        self._resolve_adjacent_uncertain_events_locked(
                            session.session_id,
                            event,
                            event_id=event_id,
                            window_seconds=2.0,
                            exclude_queue_id=exclude_uncertain_queue_id,
                        )
                    self._mutation_seq += 1
                    self._wal_pending_writes += 1
                    if self._wal_first_pending_at is None:
                        self._wal_first_pending_at = time.monotonic()
                self.connection.execute("RELEASE SAVEPOINT pep_record_ev")
            except Exception:
                try:
                    self.connection.execute("ROLLBACK TO SAVEPOINT pep_record_ev")
                    self.connection.execute("RELEASE SAVEPOINT pep_record_ev")
                except sqlite3.Error:
                    pass
                raise
            self.flush_if_due()
            return cursor.rowcount == 1
        with self.connection:
            cursor = self.connection.execute(
                """INSERT OR IGNORE INTO accepted_events
                   (event_id,session_id,frame_id,banner_id,event_type,category,canonical_id,occurred_at,
                    payload_json,status_session_id,uid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (event_id, session.session_id, event.frame_id, stored_banner_id, event.event_type,
                 event.category, event.canonical_id, utc_text(event.occurred_at),
                 json.dumps(payload, default=lambda value: value.isoformat(), ensure_ascii=False),
                 status_session_id, effective_uid),
            )
            if cursor.rowcount:
                self.connection.execute(
                    """INSERT INTO banner_continuity(session_id,active_event_id,active_banners) VALUES (?, ?, ?)
                       ON CONFLICT(session_id) DO UPDATE SET active_event_id=excluded.active_event_id,
                       active_banners=excluded.active_banners""", (session.session_id, event_id, json.dumps(sorted(active_banners))),
                )
                if self._has_render_outbox:
                    self.connection.execute(
                        """INSERT OR IGNORE INTO overlay_render_outbox
                           (event_id, session_id, status_session_id, enqueued_at, rendered_at, render_mode, render_batch_id)
                           VALUES (?, ?, ?, ?, NULL, NULL, NULL)""",
                        (event_id, session.session_id, status_session_id, utc_text(utcnow())),
                    )
                if getattr(self, "_has_uncertain_events", False):
                    self._resolve_adjacent_uncertain_events_locked(
                        session.session_id,
                        event,
                        event_id=event_id,
                        window_seconds=2.0,
                        exclude_queue_id=exclude_uncertain_queue_id,
                    )
                self._mutation_seq += 1
        return cursor.rowcount == 1

    def update_event_quantity(self, session: ProcessSession, frame_id: str, quantity: int) -> bool:
        """Update an already-recorded gather/coin event's quantity in-place when ``×N`` resolves later."""
        if not frame_id or not isinstance(quantity, int) or quantity <= 1:
            return False
        row = self.connection.execute(
            "SELECT event_id, payload_json FROM accepted_events WHERE session_id=? AND frame_id=?",
            (session.session_id, frame_id),
        ).fetchone()
        if row is None:
            return False
        try:
            payload = json.loads(row["payload_json"])
        except Exception:
            return False
        old_qty = payload.get("quantity")
        if isinstance(old_qty, int) and old_qty >= quantity:
            return False
        payload["quantity"] = int(quantity)
        with self.connection:
            self.connection.execute(
                "UPDATE accepted_events SET payload_json=? WHERE event_id=?",
                (json.dumps(payload, ensure_ascii=False), row["event_id"]),
            )
            self._mutation_seq += 1
        return True

    def update_event_metadata(self, session: ProcessSession, frame_id: str, upgraded: ActivityEvent) -> bool:
        """Persist upgraded fauna tier/quality/New Codex metadata in-place on ``accepted_events``."""
        if not frame_id or not upgraded.verified_local:
            return False
        row = self.connection.execute(
            "SELECT event_id, banner_id, payload_json, uid FROM accepted_events WHERE session_id=? AND frame_id=?",
            (session.session_id, frame_id),
        ).fetchone()
        if row is None:
            return False
        payload = {**asdict(upgraded), "banner_id": row["banner_id"], "stamina_spent": upgraded.stamina_cost}
        if row["uid"] is not None:
            payload["uid"] = row["uid"]
        with self.connection:
            self.connection.execute(
                "UPDATE accepted_events SET payload_json=? WHERE event_id=?",
                (json.dumps(payload, default=lambda value: value.isoformat(), ensure_ascii=False), row["event_id"]),
            )
            self._mutation_seq += 1
        return True

    def replace_event_identity(
        self,
        session: ProcessSession,
        original_frame_id: str,
        refined: ActivityEvent,
    ) -> bool:
        """Update an already-recorded single banner row in-place after prefix slide-in refinement."""
        if not original_frame_id or not refined.verified_local:
            return False
        row = self.connection.execute(
            "SELECT event_id, banner_id, payload_json, uid FROM accepted_events WHERE session_id=? AND frame_id=?",
            (session.session_id, original_frame_id),
        ).fetchone()
        if row is None:
            return False
        stored_banner_id = row["banner_id"]
        payload = {**asdict(refined), "banner_id": stored_banner_id, "stamina_spent": refined.stamina_cost}
        if row["uid"] is not None:
            payload["uid"] = row["uid"]
        with self.connection:
            self.connection.execute(
                "UPDATE accepted_events SET event_type=?, category=?, canonical_id=?, payload_json=? "
                "WHERE event_id=?",
                (
                    refined.event_type,
                    refined.category,
                    refined.canonical_id,
                    json.dumps(payload, default=lambda value: value.isoformat(), ensure_ascii=False),
                    row["event_id"],
                ),
            )
            self._mutation_seq += 1
        return True

    def clear_banner(self, session: ProcessSession) -> None:
        with self.connection:
            self.connection.execute(
                "UPDATE banner_continuity SET active_event_id=NULL, active_banners=NULL "
                "WHERE session_id=? AND active_event_id IS NOT NULL",
                (session.session_id,),
            )

    def banner_active(self, session: ProcessSession) -> bool:
        row = self.connection.execute(
            "SELECT active_event_id FROM banner_continuity WHERE session_id=?", (session.session_id,),
        ).fetchone()
        return row is None or row["active_event_id"] is not None

    def ledger_version(
        self,
        session_id: str | None = None,
        *,
        status_session_id: str | None = None,
    ) -> tuple[int, int, str | None, str | None]:
        """Cheap monotonic revision key covering both same-connection and cross-connection commits."""
        row = self.connection.execute("PRAGMA data_version").fetchone()
        data_version = int(row[0]) if row else 0
        return (data_version, int(getattr(self, "_mutation_seq", 0)), session_id, status_session_id)

    def committed_events(
        self,
        session_id: str | None = None,
        *,
        status_session_id: str | None = None,
        unscoped_only: bool = False,
    ) -> list[CommittedLedgerEvent]:
        """Return canonical committed events from ``accepted_events`` ordered by commit rowid."""
        if status_session_id is not None:
            if not self._scoped_events:
                return []
            rows = self.connection.execute(
                """SELECT e.rowid AS event_rowid, e.event_id, e.session_id, e.status_session_id, e.payload_json
                   FROM accepted_events e
                   JOIN status_sessions s ON e.status_session_id=s.status_session_id
                   WHERE e.session_id=? AND e.status_session_id=? AND s.process_session_id=e.session_id
                   AND s.ended_at IS NULL ORDER BY e.rowid""",
                (session_id, status_session_id),
            )
        else:
            scope = "AND status_session_id IS NULL" if unscoped_only and self._scoped_events else ""
            status_col = "status_session_id" if self._scoped_events else "NULL AS status_session_id"
            rows = self.connection.execute(
                f"SELECT rowid AS event_rowid, event_id, session_id, {status_col}, payload_json "
                f"FROM accepted_events WHERE (? IS NULL OR session_id=?) {scope} ORDER BY rowid",
                (session_id, session_id),
            )
        return [
            CommittedLedgerEvent(
                rowid=int(row["event_rowid"]),
                event_id=str(row["event_id"]),
                session_id=str(row["session_id"]),
                status_session_id=str(row["status_session_id"]) if row["status_session_id"] is not None else None,
                event=_deserialize_activity_event(row["payload_json"]),
            )
            for row in rows
        ]

    def events(self, session_id: str | None = None, *, status_session_id: str | None = None,
               unscoped_only: bool = False) -> list[ActivityEvent]:
        return [
            entry.event
            for entry in self.committed_events(
                session_id, status_session_id=status_session_id, unscoped_only=unscoped_only,
            )
        ]

    def pending_render_count(
        self,
        session_id: str,
        *,
        status_session_id: str | None = None,
    ) -> int:
        """Count unrendered outbox entries for the active session/status scope."""
        if not getattr(self, "_has_render_outbox", False) or not session_id:
            return 0
        if status_session_id is not None:
            row = self.connection.execute(
                "SELECT count(*) FROM overlay_render_outbox "
                "WHERE session_id=? AND status_session_id=? AND rendered_at IS NULL",
                (session_id, status_session_id),
            ).fetchone()
        else:
            row = self.connection.execute(
                "SELECT count(*) FROM overlay_render_outbox "
                "WHERE session_id=? AND status_session_id IS NULL AND rendered_at IS NULL",
                (session_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def is_event_pending(self, session_id: str, frame_id: str) -> bool:
        """Return True when ``(session_id, frame_id)`` is still unrendered in the durable outbox."""
        if not getattr(self, "_has_render_outbox", False) or not session_id or not frame_id:
            return False
        row = self.connection.execute(
            """SELECT 1 FROM overlay_render_outbox o
               JOIN accepted_events e ON e.event_id=o.event_id
               WHERE o.session_id=? AND e.frame_id=? AND o.rendered_at IS NULL LIMIT 1""",
            (session_id, frame_id),
        ).fetchone()
        return row is not None

    def pending_render_events(
        self,
        session_id: str,
        *,
        status_session_id: str | None = None,
        limit: int | None = None,
    ) -> list[PendingRenderEntry]:
        """Return FIFO pending events from ``overlay_render_outbox`` joined with live ``accepted_events``."""
        if not getattr(self, "_has_render_outbox", False) or not session_id:
            return []
        limit_clause = ""
        params: list[object] = [session_id]
        if status_session_id is not None:
            scope_clause = "AND o.status_session_id=?"
            params.append(status_session_id)
        else:
            scope_clause = "AND o.status_session_id IS NULL"
        if limit is not None:
            limit_clause = " LIMIT ?"
            params.append(max(0, int(limit)))
        rows = self.connection.execute(
            f"""SELECT o.seq, e.rowid AS event_rowid, o.event_id, o.session_id,
                       o.status_session_id, o.enqueued_at, e.payload_json
                FROM overlay_render_outbox o
                JOIN accepted_events e ON e.event_id=o.event_id
                WHERE o.session_id=? {scope_clause} AND o.rendered_at IS NULL
                ORDER BY o.seq ASC{limit_clause}""",
            params,
        )
        return [
            PendingRenderEntry(
                seq=int(row["seq"]),
                event_rowid=int(row["event_rowid"]),
                event_id=str(row["event_id"]),
                session_id=str(row["session_id"]),
                status_session_id=str(row["status_session_id"]) if row["status_session_id"] is not None else None,
                enqueued_at=str(row["enqueued_at"]),
                event=_deserialize_activity_event(row["payload_json"]),
            )
            for row in rows
        ]

    def ack_render_events(
        self,
        entries: Sequence[PendingRenderEntry | str],
        *,
        session_id: str | None = None,
        status_session_id: str | None = None,
        consumer_id: str = "activity_overlay",
        render_mode: str = "banner",
        render_batch_id: str | None = None,
    ) -> int:
        """Mark outbox entries as rendered and durably advance ``overlay_render_cursors``."""
        if not getattr(self, "_has_render_outbox", False) or not entries:
            return 0
        now_text = utc_text(utcnow())
        acked = 0
        max_seq = 0
        max_rowid = 0
        last_event_id: str | None = None
        eff_session = session_id
        eff_status = status_session_id
        with self.connection:
            for item in entries:
                if isinstance(item, PendingRenderEntry):
                    event_id = item.event_id
                    seq = item.seq
                    event_rowid = item.event_rowid
                    if eff_session is None:
                        eff_session = item.session_id
                    if eff_status is None and item.status_session_id is not None:
                        eff_status = item.status_session_id
                else:
                    event_id = str(item)
                    row = self.connection.execute(
                        """SELECT o.seq, e.rowid AS event_rowid, o.session_id, o.status_session_id
                           FROM overlay_render_outbox o
                           JOIN accepted_events e ON e.event_id=o.event_id
                           WHERE o.event_id=?""",
                        (event_id,),
                    ).fetchone()
                    if row is None:
                        continue
                    seq = int(row["seq"])
                    event_rowid = int(row["event_rowid"])
                    if eff_session is None:
                        eff_session = str(row["session_id"])
                    if eff_status is None and row["status_session_id"] is not None:
                        eff_status = str(row["status_session_id"])
                cur = self.connection.execute(
                    """UPDATE overlay_render_outbox
                       SET rendered_at=?, render_mode=?, render_batch_id=?
                       WHERE event_id=? AND rendered_at IS NULL""",
                    (now_text, str(render_mode), render_batch_id, event_id),
                )
                if cur.rowcount:
                    acked += 1
                if seq >= max_seq:
                    max_seq = seq
                    max_rowid = max(max_rowid, event_rowid)
                    last_event_id = event_id
            if getattr(self, "_has_render_cursors", False) and eff_session and max_seq > 0:
                status_key = eff_status or ""
                self.connection.execute(
                    """INSERT INTO overlay_render_cursors(
                           consumer_id, session_id, status_session_id,
                           last_outbox_seq, last_event_rowid, last_event_id, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(consumer_id, session_id, status_session_id) DO UPDATE SET
                           last_outbox_seq=CASE
                               WHEN excluded.last_outbox_seq > overlay_render_cursors.last_outbox_seq
                               THEN excluded.last_outbox_seq
                               ELSE overlay_render_cursors.last_outbox_seq
                           END,
                           last_event_rowid=CASE
                               WHEN excluded.last_event_rowid > overlay_render_cursors.last_event_rowid
                               THEN excluded.last_event_rowid
                               ELSE overlay_render_cursors.last_event_rowid
                           END,
                           last_event_id=CASE
                               WHEN excluded.last_outbox_seq >= overlay_render_cursors.last_outbox_seq
                               THEN excluded.last_event_id
                               ELSE overlay_render_cursors.last_event_id
                           END,
                           updated_at=excluded.updated_at""",
                    (str(consumer_id), eff_session, status_key, max_seq, max_rowid, last_event_id, now_text),
                )
        return acked

    def render_cursor(
        self,
        session_id: str,
        *,
        status_session_id: str | None = None,
        consumer_id: str = "activity_overlay",
    ) -> dict | None:
        """Return durable render cursor state for ``(consumer_id, session_id, status_session_id)``."""
        if not getattr(self, "_has_render_cursors", False) or not session_id:
            return None
        row = self.connection.execute(
            """SELECT consumer_id, session_id, status_session_id,
                      last_outbox_seq, last_event_rowid, last_event_id, updated_at
               FROM overlay_render_cursors
               WHERE consumer_id=? AND session_id=? AND status_session_id=?""",
            (str(consumer_id), session_id, status_session_id or ""),
        ).fetchone()
        return dict(row) if row else None

    def outbox_records(
        self,
        session_id: str,
        *,
        status_session_id: str | None = None,
    ) -> list[dict]:
        """Inspect all outbox rows (pending + rendered) in FIFO order."""
        if not getattr(self, "_has_render_outbox", False) or not session_id:
            return []
        if status_session_id is not None:
            rows = self.connection.execute(
                """SELECT o.seq, o.event_id, o.session_id, o.status_session_id,
                          o.enqueued_at, o.rendered_at, o.render_mode, o.render_batch_id,
                          e.event_type, e.category, e.canonical_id,
                          json_extract(e.payload_json, '$.quantity') AS quantity
                   FROM overlay_render_outbox o
                   JOIN accepted_events e ON e.event_id=o.event_id
                   WHERE o.session_id=? AND o.status_session_id=?
                   ORDER BY o.seq ASC""",
                (session_id, status_session_id),
            )
        else:
            rows = self.connection.execute(
                """SELECT o.seq, o.event_id, o.session_id, o.status_session_id,
                          o.enqueued_at, o.rendered_at, o.render_mode, o.render_batch_id,
                          e.event_type, e.category, e.canonical_id,
                          json_extract(e.payload_json, '$.quantity') AS quantity
                   FROM overlay_render_outbox o
                   JOIN accepted_events e ON e.event_id=o.event_id
                   WHERE o.session_id=? AND o.status_session_id IS NULL
                   ORDER BY o.seq ASC""",
                (session_id,),
            )
        return [dict(row) for row in rows]

    @staticmethod
    def _fold_match_text(text: str | None) -> str:
        if not text:
            return ""
        decomposed = unicodedata.normalize("NFKD", str(text).replace("đ", "d").replace("Đ", "D"))
        stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
        return " ".join(stripped.casefold().split())

    @classmethod
    def _uncertain_matches_accepted(
        cls,
        *,
        unc_ocr: str | None,
        unc_anchor: str | None,
        unc_candidates: Sequence[str],
        acc_canonical_id: str | None,
        acc_name: str | None,
        acc_frame_id: str | None,
        acc_banner_id: str | None,
    ) -> bool:
        if acc_canonical_id and acc_canonical_id in unc_candidates:
            return True
        if unc_anchor:
            if (acc_frame_id and unc_anchor in acc_frame_id) or (acc_banner_id and unc_anchor in acc_banner_id):
                return True
        f_unc = cls._fold_match_text(unc_ocr)
        f_acc = cls._fold_match_text(acc_name)
        if f_unc and f_acc:
            if f_unc == f_acc or f_unc in f_acc or f_acc in f_unc:
                return True
            u_tokens = set(f_unc.split())
            a_tokens = set(f_acc.split())
            if u_tokens and a_tokens:
                overlap = len(u_tokens & a_tokens)
                if overlap >= max(1, min(len(u_tokens), len(a_tokens))):
                    return True
            if SequenceMatcher(None, f_unc, f_acc).ratio() >= 0.72:
                return True
        return False

    def _resolve_adjacent_uncertain_events_locked(
        self,
        session_id: str,
        event: ActivityEvent,
        *,
        event_id: str,
        window_seconds: float = 2.0,
        exclude_queue_id: int | None = None,
    ) -> int:
        """Auto-dismiss transient pending uncertain_events matching a newly accepted event within ±window_seconds."""
        if not getattr(self, "_has_uncertain_events", False) or window_seconds <= 0.0:
            return 0
        occ = event.occurred_at
        occ_dt = occ if occ.tzinfo is not None else occ.replace(tzinfo=timezone.utc)
        rows = self.connection.execute(
            """SELECT queue_id, occurred_at, ocr_text, anchor_name, candidate_ids_json
               FROM uncertain_events
               WHERE session_id=? AND status='pending'
               ORDER BY queue_id DESC LIMIT 32""",
            (session_id,),
        ).fetchall()
        matched_ids: list[int] = []
        for row in rows:
            qid = int(row["queue_id"])
            if exclude_queue_id is not None and qid == int(exclude_queue_id):
                continue
            try:
                u_dt = datetime.fromisoformat(str(row["occurred_at"]))
                if u_dt.tzinfo is None:
                    u_dt = u_dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if abs((occ_dt.astimezone(timezone.utc) - u_dt.astimezone(timezone.utc)).total_seconds()) > window_seconds:
                continue
            try:
                cands = tuple(str(c) for c in json.loads(row["candidate_ids_json"]) if isinstance(c, str))
            except Exception:
                cands = ()
            if self._uncertain_matches_accepted(
                unc_ocr=row["ocr_text"],
                unc_anchor=row["anchor_name"],
                unc_candidates=cands,
                acc_canonical_id=event.canonical_id,
                acc_name=event.name,
                acc_frame_id=event.frame_id,
                acc_banner_id=event.banner_id,
            ):
                matched_ids.append(qid)
        if not matched_ids:
            return 0
        now_txt = utc_text(utcnow())
        resolved = 0
        for qid in matched_ids:
            cur = self.connection.execute(
                """UPDATE uncertain_events
                   SET status='dismissed', resolved_event_id=?, resolved_at=?
                   WHERE queue_id=? AND status='pending'""",
                (event_id, now_txt, qid),
            )
            resolved += int(cur.rowcount or 0)
        return resolved

    def record_uncertain(
        self,
        session: ProcessSession,
        *,
        frame_id: str,
        occurred_at: datetime | str,
        reason: str,
        ocr_text: str | None = None,
        ocr_confidence: float | None = None,
        ownership: str = "unknown",
        anchor_name: str | None = None,
        roi: Sequence[int] = (0, 0, 0, 0),
        candidate_ids: Sequence[str] = (),
        status_session_id: str | None = None,
        uid: str | None = None,
        coalesce_seconds: float = 3.0,
        suppress_accepted_window_seconds: float = 1.5,
    ) -> int | None:
        """Queue a non-foreign uncertain/unmatched banner without polluting ``accepted_events``.

        Strict safety invariants:
        - ``foreign_player`` banners are never queued (strict guest isolation).
        - Already-accepted ``(session_id, frame_id)`` rows are never queued.
        - Duplicate consecutive pending noise (same reason + normalized redacted
          OCR text + anchor within ``coalesce_seconds``) is coalesced to prevent
          unbounded growth.
        - Stores only redacted metadata (never raw frames or screenshots).
        """
        if not getattr(self, "_has_uncertain_events", False) or not frame_id:
            return None
        own_str = str(getattr(ownership, "value", ownership) or "unknown").strip().casefold()
        if own_str == "foreign_player":
            return None
        clean_reason = str(reason or "uncertain").strip()[:64] or "uncertain"
        norm_uid = _normalize_uid(uid) if uid is not None else None
        if isinstance(occurred_at, datetime):
            occ_dt = occurred_at if occurred_at.tzinfo is not None else occurred_at.replace(tzinfo=timezone.utc)
            occ_text = utc_text(occ_dt)
        else:
            try:
                parsed_dt = datetime.fromisoformat(str(occurred_at))
                occ_dt = parsed_dt if parsed_dt.tzinfo is not None else parsed_dt.replace(tzinfo=timezone.utc)
                occ_text = utc_text(occ_dt)
            except ValueError:
                occ_dt = utcnow()
                occ_text = utc_text(occ_dt)

        # Ensure session is open and frame was not already accepted.
        open_sess = self.connection.execute(
            "SELECT 1 FROM process_sessions WHERE session_id=? AND ended_at IS NULL AND end_source IS NULL",
            (session.session_id,),
        ).fetchone()
        if open_sess is None:
            return None
        if self.connection.execute(
            "SELECT 1 FROM accepted_events WHERE session_id=? AND frame_id=?",
            (session.session_id, frame_id),
        ).fetchone():
            return None

        redacted_ocr = redact_log_text(ocr_text.strip())[:160] if isinstance(ocr_text, str) and ocr_text.strip() else None
        clean_anchor = str(anchor_name).strip()[:64] if isinstance(anchor_name, str) and anchor_name.strip() else None
        roi_vals = tuple(int(v) for v in roi)[:4]
        if len(roi_vals) != 4:
            roi_vals = (0, 0, 0, 0)
        clean_candidates = tuple(dict.fromkeys(str(c).strip() for c in candidate_ids if isinstance(c, str) and c.strip()))[:8]
        conf_val = float(ocr_confidence) if isinstance(ocr_confidence, (int, float)) and not isinstance(ocr_confidence, bool) else None

        # Suppress transient slide-in/fade-out duplicate pollution when an
        # accepted event for the same candidate/slot/item already exists within ±1.5s.
        if suppress_accepted_window_seconds > 0.0:
            recent_accepted = self.connection.execute(
                """SELECT frame_id, banner_id, canonical_id, occurred_at, payload_json
                   FROM accepted_events
                   WHERE session_id=?
                   ORDER BY rowid DESC LIMIT 16""",
                (session.session_id,),
            ).fetchall()
            for acc in recent_accepted:
                try:
                    a_dt = datetime.fromisoformat(str(acc["occurred_at"]))
                    if a_dt.tzinfo is None:
                        a_dt = a_dt.replace(tzinfo=timezone.utc)
                except ValueError:
                    continue
                if abs((occ_dt.astimezone(timezone.utc) - a_dt.astimezone(timezone.utc)).total_seconds()) > suppress_accepted_window_seconds:
                    continue
                acc_name = None
                try:
                    acc_payload = json.loads(acc["payload_json"])
                    if isinstance(acc_payload, dict):
                        acc_name = acc_payload.get("name")
                except Exception:
                    pass
                if self._uncertain_matches_accepted(
                    unc_ocr=redacted_ocr,
                    unc_anchor=clean_anchor,
                    unc_candidates=clean_candidates,
                    acc_canonical_id=str(acc["canonical_id"] or ""),
                    acc_name=str(acc_name) if acc_name else None,
                    acc_frame_id=str(acc["frame_id"] or ""),
                    acc_banner_id=str(acc["banner_id"] or ""),
                ):
                    return None

        # Coalesce identical consecutive pending noise within coalesce_seconds.
        if coalesce_seconds > 0.0:
            prev = self.connection.execute(
                """SELECT queue_id, occurred_at FROM uncertain_events
                   WHERE session_id=? AND status='pending' AND reason=?
                     AND COALESCE(ocr_text, '')=? AND COALESCE(anchor_name, '')=?
                   ORDER BY queue_id DESC LIMIT 1""",
                (session.session_id, clean_reason, redacted_ocr or "", clean_anchor or ""),
            ).fetchone()
            if prev is not None:
                try:
                    prev_dt = datetime.fromisoformat(str(prev["occurred_at"]))
                    if prev_dt.tzinfo is None:
                        prev_dt = prev_dt.replace(tzinfo=timezone.utc)
                    if abs((occ_dt.astimezone(timezone.utc) - prev_dt.astimezone(timezone.utc)).total_seconds()) <= coalesce_seconds:
                        return None
                except ValueError:
                    pass

        now_txt = utc_text(utcnow())
        with self.connection:
            cur = self.connection.execute(
                """INSERT OR IGNORE INTO uncertain_events(
                       session_id, status_session_id, uid, frame_id, occurred_at,
                       reason, ocr_text, ocr_confidence, ownership, anchor_name,
                       roi_json, candidate_ids_json, status, resolved_event_id,
                       created_at, resolved_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, NULL)""",
                (
                    session.session_id,
                    status_session_id,
                    norm_uid,
                    frame_id,
                    occ_text,
                    clean_reason,
                    redacted_ocr,
                    conf_val,
                    own_str,
                    clean_anchor,
                    json.dumps(list(roi_vals)),
                    json.dumps(list(clean_candidates), ensure_ascii=False),
                    now_txt,
                ),
            )
            if cur.rowcount == 1:
                return int(cur.lastrowid or 0)
        return None

    @staticmethod
    def _row_to_uncertain_entry(row: sqlite3.Row) -> UncertainEventEntry:
        try:
            roi_raw = json.loads(row["roi_json"])
            roi = tuple(int(v) for v in roi_raw)[:4]
            if len(roi) != 4:
                roi = (0, 0, 0, 0)
        except Exception:
            roi = (0, 0, 0, 0)
        try:
            cands = tuple(str(c) for c in json.loads(row["candidate_ids_json"]) if isinstance(c, str))
        except Exception:
            cands = ()
        return UncertainEventEntry(
            queue_id=int(row["queue_id"]),
            session_id=str(row["session_id"]),
            status_session_id=str(row["status_session_id"]) if row["status_session_id"] is not None else None,
            uid=str(row["uid"]) if row["uid"] is not None else None,
            frame_id=str(row["frame_id"]),
            occurred_at=str(row["occurred_at"]),
            reason=str(row["reason"]),
            ocr_text=str(row["ocr_text"]) if row["ocr_text"] is not None else None,
            ocr_confidence=float(row["ocr_confidence"]) if row["ocr_confidence"] is not None else None,
            ownership=str(row["ownership"]),
            anchor_name=str(row["anchor_name"]) if row["anchor_name"] is not None else None,
            roi=roi,
            candidate_ids=cands,
            status=str(row["status"]),
            resolved_event_id=str(row["resolved_event_id"]) if row["resolved_event_id"] is not None else None,
            created_at=str(row["created_at"]),
            resolved_at=str(row["resolved_at"]) if row["resolved_at"] is not None else None,
        )

    def pending_uncertain_count(
        self,
        session_id: str | None = None,
        *,
        status_session_id: str | None = None,
    ) -> int:
        if not getattr(self, "_has_uncertain_events", False):
            return 0
        clauses = ["status='pending'"]
        params: list[object] = []
        if session_id is not None:
            clauses.append("session_id=?")
            params.append(session_id)
        if status_session_id is not None:
            clauses.append("status_session_id=?")
            params.append(status_session_id)
        row = self.connection.execute(
            f"SELECT count(*) FROM uncertain_events WHERE {' AND '.join(clauses)}",
            params,
        ).fetchone()
        return int(row[0]) if row else 0

    def pending_uncertain_events(
        self,
        session_id: str | None = None,
        *,
        status_session_id: str | None = None,
        limit: int | None = None,
    ) -> list[UncertainEventEntry]:
        if not getattr(self, "_has_uncertain_events", False):
            return []
        clauses = ["status='pending'"]
        params: list[object] = []
        if session_id is not None:
            clauses.append("session_id=?")
            params.append(session_id)
        if status_session_id is not None:
            clauses.append("status_session_id=?")
            params.append(status_session_id)
        limit_sql = ""
        if limit is not None:
            limit_sql = " LIMIT ?"
            params.append(max(0, int(limit)))
        rows = self.connection.execute(
            f"SELECT * FROM uncertain_events WHERE {' AND '.join(clauses)} ORDER BY queue_id ASC{limit_sql}",
            params,
        )
        return [self._row_to_uncertain_entry(row) for row in rows]

    def dismiss_uncertain_event(self, queue_id: int, *, status: str = "dismissed") -> bool:
        """Mark a pending uncertain item as ``dismissed`` or ``expired``."""
        if not getattr(self, "_has_uncertain_events", False):
            return False
        if status not in {"dismissed", "expired"}:
            raise ValueError("status must be 'dismissed' or 'expired'")
        with self.connection:
            cur = self.connection.execute(
                "UPDATE uncertain_events SET status=?, resolved_at=? WHERE queue_id=? AND status='pending'",
                (status, utc_text(utcnow()), int(queue_id)),
            )
            return cur.rowcount == 1

    def promote_uncertain_event(
        self,
        queue_id: int,
        session: ProcessSession,
        event: ActivityEvent,
        *,
        status_session_id: str | None = None,
        uid: str | None = None,
    ) -> bool:
        """Promote a pending uncertain entry into the canonical ``accepted_events`` Event Ledger.

        Requires a verified local ``ActivityEvent``; commits strictly via
        ``self.record(...)`` so ``accepted_events`` + ``overlay_render_outbox``
        stay the single canonical source of truth for Status Bar & Activity Overlay.
        """
        if not getattr(self, "_has_uncertain_events", False) or not event.verified_local:
            return False
        row = self.connection.execute(
            "SELECT queue_id, session_id, status_session_id, uid, status FROM uncertain_events WHERE queue_id=?",
            (int(queue_id),),
        ).fetchone()
        if row is None or row["status"] != "pending" or str(row["session_id"]) != session.session_id:
            return False
        eff_status = status_session_id if status_session_id is not None else row["status_session_id"]
        eff_uid = uid if uid is not None else row["uid"]
        if not self.record(
            session,
            event,
            status_session_id=eff_status,
            uid=eff_uid,
            exclude_uncertain_queue_id=int(queue_id),
        ):
            return False
        ev_row = self.connection.execute(
            "SELECT event_id FROM accepted_events WHERE session_id=? AND frame_id=?",
            (session.session_id, event.frame_id),
        ).fetchone()
        resolved_id = str(ev_row["event_id"]) if ev_row is not None else None
        with self.connection:
            self.connection.execute(
                "UPDATE uncertain_events SET status='promoted', resolved_event_id=?, resolved_at=? "
                "WHERE queue_id=? AND status='pending'",
                (resolved_id, utc_text(utcnow()), int(queue_id)),
            )
        return True

    def _aggregate_rows(self, rows) -> dict:
        items = {}
        domains = {}
        event_count = verified_stamina = spent = total_quantity = 0
        for row in rows:
            if row["event_type"] == "gather" and row["category"] not in GATHER_ALLOWED_CATEGORIES:
                continue
            domain = activity_domain(row["event_type"], row["category"])
            gather = row["event_type"] in GATHER_EVENT_TYPES or row["event_type"] == "coin_pickup"
            tier = None if gather else activity_tier_token(row["tier"])
            label = rarity_label(tier) if tier else None
            item = items.setdefault((domain, row["canonical_id"], tier), {
                "domain": domain, "canonical_id": row["canonical_id"], "name": row["name"],
                "tier": tier, "tier_label": label, "count": 0, "colors": {},
            })
            group = domains.setdefault(domain, {"domain": domain, "count": 0, "tiers": {}})
            qty = row["quantity"]
            for bucket in (item, group):
                bucket["count"] += row["count"]
                if gather:
                    bucket.setdefault("quantity", None)
                    if qty is not None:
                        bucket["quantity"] = (bucket["quantity"] or 0) + qty
            event_count += row["count"]
            total_quantity += int(qty) if qty is not None else int(row["count"])
            verified_stamina += row["verified_stamina"]
            spent += row["spent"] or 0
            if gather:
                continue
            tally = group["tiers"].setdefault(tier, {"tier": tier, "tier_label": label, "count": 0, "colors": {}})
            tally["count"] += row["count"]
            color = visual_hex(row["color"]) if tier else None
            for bucket in (item, tally):
                bucket["colors"][color] = bucket["colors"].get(color, 0) + row["count"]

        def with_color(entry: dict) -> dict:
            colors = entry.pop("colors")
            if not colors:
                return {**entry, "color": None}
            if len(colors) == 1:
                return {**entry, "color": next(iter(colors))}
            return {
                **entry, "color": None,
                "colors": [{"color": c, "count": cnt} for c, cnt in colors.items()],
            }

        return {
            "event_count": event_count,
            "total_quantity": total_quantity,
            "domains": [
                {**group, "tiers": [with_color(tally) for tally in group["tiers"].values()]}
                for group in domains.values()
            ],
            "items": [with_color(item) for item in items.values()],
            "stamina": stamina_summary(spent, verified_stamina, event_count),
        }

    def _resolve_today_day_key(self, *, uid: str | None = None, server_day_key: str | None = None) -> str:
        if server_day_key:
            return str(server_day_key)
        uid = _normalize_uid(uid)
        now = utcnow()
        if self._scoped_events:
            if uid is not None and self._uid_scoped_sessions:
                row = self.connection.execute(
                    "SELECT server_day_key, server_region, server_timezone, reset_hour "
                    "FROM status_sessions WHERE uid=? ORDER BY rowid DESC LIMIT 1",
                    (uid,),
                ).fetchone()
            else:
                row = self.connection.execute(
                    "SELECT server_day_key, server_region, server_timezone, reset_hour "
                    "FROM status_sessions ORDER BY rowid DESC LIMIT 1",
                ).fetchone()
            if row is not None:
                profile = StaminaServerProfile(row["server_region"], row["server_timezone"], row["reset_hour"])
                day = profile.server_day(now)
                if day is not None:
                    return str(day)
        uid_region = DEFAULT_SERVER_REGION
        if uid is not None:
            prof = self.uid_profile(uid)
            if prof and prof.get("server_region"):
                uid_region = normalize_server_region(prof["server_region"], default=DEFAULT_SERVER_REGION)
        return server_reset_day_key(now, uid_region)

    def _scope_filter_sql(
        self,
        scope: str,
        *,
        uid: str | None = None,
        session_id: str | None = None,
        server_day_key: str | None = None,
    ) -> tuple[str, list[object], str | None, str | None]:
        scope_key = (scope or "session").strip().casefold()
        if scope_key not in {"session", "today", "all_time"}:
            raise ValueError("scope must be 'session', 'today', or 'all_time'")
        uid = _normalize_uid(uid)
        active = sorted(ACTIVE_ACTIVITY_TYPES)
        placeholders = ", ".join("?" for _ in active)
        clauses = [f"e.event_type IN ({placeholders})"]
        params: list[object] = list(active)
        if uid is not None:
            if not self._uid_scoped_events:
                return "1=0", [], None, None
            clauses.append("e.uid = ?")
            params.append(uid)

        resolved_session: str | None = session_id
        resolved_day: str | None = None
        if scope_key == "session":
            status_id = None
            if resolved_session is None:
                resolved_session, status_id = self._current_scope(uid=uid)
            if resolved_session is None:
                return "1=0", [], None, None
            clauses.append("e.session_id = ?")
            params.append(resolved_session)
            if status_id is not None:
                clauses.append("e.status_session_id = ?")
                params.append(status_id)
        elif scope_key == "today":
            resolved_day = self._resolve_today_day_key(uid=uid, server_day_key=server_day_key)
            if self._scoped_events:
                clauses.append(
                    "(EXISTS (SELECT 1 FROM status_sessions s "
                    "WHERE s.status_session_id = e.status_session_id AND s.server_day_key = ?) "
                    "OR (e.status_session_id IS NULL AND substr(e.occurred_at, 1, 10) = ?))"
                )
                params.extend((resolved_day, resolved_day))
            else:
                clauses.append("substr(e.occurred_at, 1, 10) = ?")
                params.append(resolved_day)
        return " AND ".join(clauses), params, resolved_session, resolved_day

    def scoped_summary(
        self,
        *,
        uid: str | None = None,
        session_id: str | None = None,
        server_day_key: str | None = None,
    ) -> dict:
        """Return 3-scope stats (Phiên / Hôm nay / Tổng cộng) strictly scoped per UID."""
        uid = _normalize_uid(uid)
        labels = {"session": "Phiên", "today": "Hôm nay", "all_time": "Tổng cộng"}
        scopes: dict[str, dict] = {}
        resolved_session = session_id
        resolved_day = server_day_key
        for scope_key in ("session", "today", "all_time"):
            where, params, sid, dkey = self._scope_filter_sql(
                scope_key, uid=uid, session_id=session_id, server_day_key=server_day_key,
            )
            if scope_key == "session":
                resolved_session = sid
            elif scope_key == "today":
                resolved_day = dkey
            if where == "1=0":
                agg = self._aggregate_rows(())
            else:
                rows = self.connection.execute(
                    f"""SELECT e.event_type, e.category, e.canonical_id,
                               max(json_extract(e.payload_json, '$.name')) AS name,
                               json_extract(e.payload_json, '$.tier') AS tier,
                               json_extract(e.payload_json, '$.tier_color') AS color,
                               count(*) AS count,
                               sum(json_extract(e.payload_json, '$.quantity')) AS quantity,
                               count(json_extract(e.payload_json, '$.stamina_spent')) AS verified_stamina,
                               sum(json_extract(e.payload_json, '$.stamina_spent')) AS spent
                        FROM accepted_events e
                        WHERE {where}
                        GROUP BY e.event_type, e.category, e.canonical_id, tier, color
                        ORDER BY e.event_type, e.category, e.canonical_id, tier, color""",
                    params,
                )
                agg = self._aggregate_rows(rows)
            scopes[scope_key] = {"scope": scope_key, "label_vi": labels[scope_key], **agg}
        return {
            "uid": uid,
            "session_id": resolved_session,
            "server_day_key": resolved_day,
            "scopes": scopes,
        }

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Inspect 3-scope overlay history")
    parser.add_argument("--history", type=Path, default=default_history_path(), help="path to overlay-history.sqlite3")
    parser.add_argument("--uid", default=None, help="optional numeric player UID filter")
    parser.add_argument("--session-id", default=None, help="optional explicit process session ID")
    parser.add_argument("--day", default=None, help="optional server day key YYYY-MM-DD for 'today' scope")
    args = parser.parse_args(argv)
    with OverlayHistory(args.history, read_only=True) as store:
        summary = store.scoped_summary(uid=args.uid, session_id=args.session_id, server_day_key=args.day)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
