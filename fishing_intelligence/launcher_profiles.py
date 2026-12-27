# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local launcher profiles and their tool-owned file paths."""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
from unicodedata import category
from uuid import uuid4

from .activity import DEFAULT_SERVER_REGION, SUPPORTED_SERVER_REGIONS, normalize_server_region
from .app_paths import default_profiles_path


_UNSET = object()
PROFILE_SCHEMA_VERSION = 3


class ProfileValidationError(ValueError):
    """Typed profile validation error carrying a locale key (``profiles.err_*``)."""

    def __init__(self, code: str, fallback_message: str) -> None:
        super().__init__(fallback_message)
        self.code = str(code)


class ProfileReadOnlyError(PermissionError):
    """Typed error raised when writing to a read-only ProfileStore."""

    def __init__(self, code: str, fallback_message: str) -> None:
        super().__init__(fallback_message)
        self.code = str(code)


def validate_uid(value: str) -> str:
    """Validate the local UID format without assuming a server or UID length."""
    uid = value.strip() if isinstance(value, str) else ""
    if re.fullmatch(r"[0-9]{1,32}", uid) is None or not uid.strip("0"):
        raise ProfileValidationError("profiles.err_invalid_uid", "UID must be 1 to 32 non-zero ASCII digits.")
    return uid


def validate_star_code(value: str | None) -> str | None:
    """Validate optional Star Code; returns None when empty."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProfileValidationError("profiles.err_star_code_type", "Star Code must be a text string.")
    code = value.strip()
    if not code:
        return None
    if len(code) > 64 or any(category(c).startswith("C") for c in code):
        raise ProfileValidationError(
            "profiles.err_star_code_length",
            "Star Code must be at most 64 characters and contain no control characters.",
        )
    return code


def redact_star_code(value: str | None) -> str:
    """Privacy-safe representation for logs and receipts (never logs plaintext)."""
    return "<redacted>" if (isinstance(value, str) and value.strip()) else "None"


@dataclass(frozen=True)
class LauncherProfile:
    id: str
    label: str
    uid: str
    server_region: str = DEFAULT_SERVER_REGION
    star_code: str | None = None
    name_source: str = "detected"


class ProfileStore:
    def __init__(self, path: Path | None = None, *, read_only: bool = False):
        self.path = Path(path) if path is not None else default_profiles_path()
        self.read_only = bool(read_only)

    def _snapshot_pre_migrate_backup(self, from_version: int) -> Path | None:
        if self.read_only or str(self.path) == ":memory:" or not self.path.is_file():
            return None
        try:
            if self.path.stat().st_size == 0:
                return None
            try:
                from .backup_manager import create_auto_backup

                create_auto_backup(self.path.parent, reason=f"pre_schema_migration_profiles_v{from_version}")
            except Exception:
                pass
            bak = self.path.with_name(f"{self.path.name}.pre-migrate-v{from_version}.bak")
            if not bak.exists():
                bak.write_bytes(self.path.read_bytes())
            return bak
        except OSError:
            return None

    def _migrate_in_transaction(self, db: sqlite3.Connection) -> None:
        """Atomically create or migrate the profiles schema under ``BEGIN IMMEDIATE``."""
        version = int(db.execute("PRAGMA user_version").fetchone()[0])
        if version not in (0, 1, 2, PROFILE_SCHEMA_VERSION):
            raise ProfileValidationError("profiles.err_schema_unsupported", "Unsupported profile database schema version.")
        if version == PROFILE_SCHEMA_VERSION:
            return
        existing_tables = {
            row[0]
            for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        if existing_tables:
            self._snapshot_pre_migrate_backup(version)
        db.execute("BEGIN IMMEDIATE")
        try:
            # Re-check user_version after acquiring the RESERVED/EXCLUSIVE write lock.
            locked_version = int(db.execute("PRAGMA user_version").fetchone()[0])
            if locked_version == PROFILE_SCHEMA_VERSION:
                db.execute("COMMIT")
                return
            if locked_version not in (0, 1, 2):
                raise ProfileValidationError("profiles.err_schema_unsupported", "Unsupported profile database schema version.")
            db.execute(
                f"""CREATE TABLE IF NOT EXISTS profiles (
                        id TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        uid TEXT NOT NULL UNIQUE,
                        server_region TEXT NOT NULL DEFAULT '{DEFAULT_SERVER_REGION}',
                        star_code TEXT,
                        name_source TEXT NOT NULL DEFAULT 'detected'
                    )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS launcher_state (
                       singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                       profile_id TEXT REFERENCES profiles(id)
                   )"""
            )
            cols = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
            if "server_region" not in cols:
                db.execute(
                    f"ALTER TABLE profiles ADD COLUMN server_region TEXT NOT NULL DEFAULT '{DEFAULT_SERVER_REGION}'"
                )
            if "star_code" not in cols:
                db.execute("ALTER TABLE profiles ADD COLUMN star_code TEXT")
            if "name_source" not in cols:
                db.execute("ALTER TABLE profiles ADD COLUMN name_source TEXT NOT NULL DEFAULT 'detected'")
            db.execute(f"PRAGMA user_version={PROFILE_SCHEMA_VERSION}")
            db.execute("COMMIT")
        except Exception:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise

    @contextmanager
    def _connect(self, *, write: bool = False):
        if self.read_only:
            if write:
                raise ProfileReadOnlyError("profiles.err_read_only", "ProfileStore is opened in read-only mode.")
            uri = f"{self.path.resolve().as_uri()}?mode=ro"
            with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as db:
                db.execute("PRAGMA busy_timeout=5000")
                version = int(db.execute("PRAGMA user_version").fetchone()[0])
                if version not in (0, 1, 2, PROFILE_SCHEMA_VERSION):
                    raise ProfileValidationError("profiles.err_schema_unsupported", "Unsupported profile database schema version.")
                yield db
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Use isolation_level=None so every schema migration and write transaction
        # explicitly acquires BEGIN IMMEDIATE and rolls back atomically on failure.
        with closing(sqlite3.connect(self.path, timeout=5.0, isolation_level=None)) as db:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            self._migrate_in_transaction(db)
            if write:
                db.execute("BEGIN IMMEDIATE")
                try:
                    yield db
                    if db.in_transaction:
                        db.execute("COMMIT")
                except Exception:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
            else:
                yield db

    def schema_version(self) -> int:
        if self.read_only and not self.path.is_file():
            return 0
        with self._connect(write=False) as db:
            return int(db.execute("PRAGMA user_version").fetchone()[0])

    def integrity_ok(self) -> bool:
        if not self.path.is_file():
            return False
        uri = f"{self.path.resolve().as_uri()}?mode=ro"
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as db:
                row = db.execute("PRAGMA integrity_check").fetchone()
                return bool(row and str(row[0]).casefold() == "ok")
        except sqlite3.Error:
            return False

    @staticmethod
    def _select_profiles_sql(db: sqlite3.Connection) -> str:
        cols = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
        if not cols:
            return ""
        region_expr = "server_region" if "server_region" in cols else f"'{DEFAULT_SERVER_REGION}'"
        star_expr = "star_code" if "star_code" in cols else "NULL"
        src_expr = "name_source" if "name_source" in cols else "'detected'"
        return f"SELECT id, label, uid, {region_expr}, {star_expr}, {src_expr} FROM profiles"

    @staticmethod
    def _row_to_profile(row) -> LauncherProfile:
        src = str(row[5]).strip() if len(row) > 5 and row[5] else "detected"
        return LauncherProfile(
            id=row[0],
            label=row[1],
            uid=row[2],
            server_region=normalize_server_region(row[3], default=DEFAULT_SERVER_REGION),
            star_code=row[4],
            name_source=src,
        )

    def list(self) -> list[LauncherProfile]:
        if self.read_only and not self.path.is_file():
            return []
        with self._connect(write=False) as db:
            base = self._select_profiles_sql(db)
            if not base:
                return []
            return [self._row_to_profile(row) for row in db.execute(
                f"{base} ORDER BY label COLLATE NOCASE, uid"
            )]

    def active_id(self) -> str | None:
        if self.read_only and not self.path.is_file():
            return None
        with self._connect(write=False) as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
            if "launcher_state" not in tables:
                return None
            row = db.execute("SELECT profile_id FROM launcher_state WHERE singleton=1").fetchone()
            return row[0] if row else None

    @staticmethod
    def _select(db: sqlite3.Connection, profile_id: str | None) -> None:
        db.execute(
            "INSERT INTO launcher_state VALUES (1,?) ON CONFLICT(singleton) "
            "DO UPDATE SET profile_id=excluded.profile_id", (profile_id,),
        )

    def select(self, profile_id: str | None) -> None:
        with self._connect(write=True) as db:
            self._select(db, profile_id)

    def save(
        self,
        label: str,
        uid: str,
        *,
        profile_id: str | None = None,
        server_region: str | None = None,
        star_code: str | None | object = _UNSET,
    ) -> LauncherProfile:
        label, uid = label.strip(), validate_uid(uid)
        if not 1 <= len(label) <= 60 or any(category(c).startswith("C") for c in label):
            raise ProfileValidationError("profiles.err_invalid_label", "Profile name must be 1-60 characters with no control characters.")
        try:
            with self._connect(write=True) as db:
                if profile_id is None:
                    region = normalize_server_region(server_region, default=DEFAULT_SERVER_REGION)
                    clean_code = None if star_code is _UNSET else validate_star_code(star_code)  # type: ignore[arg-type]
                    profile = LauncherProfile(uuid4().hex, label, uid, region, clean_code, "user_setting")
                    db.execute(
                        "INSERT INTO profiles(id, label, uid, server_region, star_code, name_source) VALUES (?, ?, ?, ?, ?, ?)",
                        (profile.id, profile.label, profile.uid, profile.server_region, profile.star_code, "user_setting"),
                    )
                else:
                    existing = db.execute(
                        "SELECT id, label, uid, server_region, star_code, name_source FROM profiles WHERE id=? AND uid=?",
                        (profile_id, uid),
                    ).fetchone()
                    if existing is None:
                        raise ProfileValidationError("profiles.err_not_found", "Matching profile for this UID was not found.")
                    region = (
                        normalize_server_region(server_region)
                        if server_region is not None
                        else normalize_server_region(existing[3], default=DEFAULT_SERVER_REGION)
                    )
                    clean_code = existing[4] if star_code is _UNSET else validate_star_code(star_code)  # type: ignore[arg-type]
                    db.execute(
                        "UPDATE profiles SET label=?, server_region=?, star_code=?, name_source='user_setting' WHERE id=? AND uid=?",
                        (label, region, clean_code, profile_id, uid),
                    )
                    profile = LauncherProfile(profile_id, label, uid, region, clean_code, "user_setting")
                self._select(db, profile.id)
        except sqlite3.IntegrityError as exc:
            raise ProfileValidationError("profiles.err_uid_exists", "A profile with this UID already exists.") from exc
        return profile

    def update_profile_settings(
        self,
        uid: str,
        *,
        display_name: str | None = None,
        server_region: str | None = None,
        star_code: str | None | object = _UNSET,
    ) -> LauncherProfile:
        """Update per-UID ``server_region``, ``star_code``, and/or ``display_name`` cleanly."""
        uid = validate_uid(uid)
        with self._connect(write=True) as db:
            row = db.execute(
                "SELECT id, label, uid, server_region, star_code, name_source FROM profiles WHERE uid=?", (uid,),
            ).fetchone()
            if row is None:
                clean_label = (display_name or f"UID {uid}").strip()
                if not 1 <= len(clean_label) <= 60 or any(category(c).startswith("C") for c in clean_label):
                    raise ProfileValidationError("profiles.err_invalid_label", "Profile name must be 1-60 characters with no control characters.")
                region = normalize_server_region(server_region, default=DEFAULT_SERVER_REGION)
                clean_code = None if star_code is _UNSET else validate_star_code(star_code)  # type: ignore[arg-type]
                src = "user_setting" if display_name is not None else "detected"
                profile = LauncherProfile(uuid4().hex, clean_label, uid, region, clean_code, src)
                db.execute(
                    "INSERT INTO profiles(id, label, uid, server_region, star_code, name_source) VALUES (?, ?, ?, ?, ?, ?)",
                    (profile.id, profile.label, profile.uid, profile.server_region, profile.star_code, src),
                )
                return profile
            current = self._row_to_profile(row)
            new_label = current.label
            new_source = current.name_source
            if display_name is not None:
                candidate = display_name.strip()
                if not 1 <= len(candidate) <= 60 or any(category(c).startswith("C") for c in candidate):
                    raise ProfileValidationError("profiles.err_invalid_label", "Profile name must be 1-60 characters with no control characters.")
                new_label = candidate
                new_source = "user_setting"
            new_region = (
                normalize_server_region(server_region)
                if server_region is not None
                else current.server_region
            )
            new_code = current.star_code if star_code is _UNSET else validate_star_code(star_code)  # type: ignore[arg-type]
            db.execute(
                "UPDATE profiles SET label=?, server_region=?, star_code=?, name_source=? WHERE id=?",
                (new_label, new_region, new_code, new_source, current.id),
            )
            return LauncherProfile(current.id, new_label, current.uid, new_region, new_code, new_source)

    def find_by_uid(self, uid: str) -> LauncherProfile | None:
        uid = validate_uid(uid)
        if self.read_only and not self.path.is_file():
            return None
        with self._connect(write=False) as db:
            base = self._select_profiles_sql(db)
            if not base:
                return None
            row = db.execute(f"{base} WHERE uid=?", (uid,)).fetchone()
            return self._row_to_profile(row) if row else None

    def is_truncated_prefix(self, uid: str) -> bool:
        """Return True if ``uid`` is a shorter prefix of an already-confirmed stored UID."""
        clean = validate_uid(uid)
        if self.read_only and not self.path.is_file():
            return False
        with self._connect(write=False) as db:
            if not self._select_profiles_sql(db):
                return False
            rows = db.execute("SELECT uid FROM profiles WHERE length(uid) > ?", (len(clean),)).fetchall()
            return any(str(row[0]).startswith(clean) for row in rows)

    def rename_uid(
        self,
        old_uid: str,
        new_uid: str,
        *,
        display_name: str | None = None,
        server_region: str | None = None,
        star_code: str | None | object = _UNSET,
    ) -> LauncherProfile:
        """Safely change a profile's UID (e.g. fixing a misread UID) while preserving its ID."""
        src = validate_uid(old_uid)
        dst = validate_uid(new_uid)
        if src == dst:
            return self.update_profile_settings(
                dst, display_name=display_name, server_region=server_region, star_code=star_code,
            )
        try:
            with self._connect(write=True) as db:
                row = db.execute(
                    "SELECT id, label, uid, server_region, star_code, name_source FROM profiles WHERE uid=?", (src,),
                ).fetchone()
                if row is None:
                    raise ProfileValidationError("profiles.err_source_not_found", "Source profile for UID rename was not found.")
                conflict = db.execute("SELECT 1 FROM profiles WHERE uid=?", (dst,)).fetchone()
                if conflict is not None:
                    raise ProfileValidationError("profiles.err_target_uid_exists", "The new UID already exists in profiles.")
                current = self._row_to_profile(row)
                new_label = current.label
                new_source = current.name_source
                if display_name is not None:
                    candidate = display_name.strip()
                    if not 1 <= len(candidate) <= 60 or any(category(c).startswith("C") for c in candidate):
                        raise ProfileValidationError("profiles.err_invalid_label", "Profile name must be 1-60 characters with no control characters.")
                    new_label = candidate
                    new_source = "user_setting"
                new_region = (
                    normalize_server_region(server_region)
                    if server_region is not None
                    else current.server_region
                )
                new_code = current.star_code if star_code is _UNSET else validate_star_code(star_code)  # type: ignore[arg-type]
                db.execute(
                    "UPDATE profiles SET uid=?, label=?, server_region=?, star_code=?, name_source=? WHERE id=?",
                    (dst, new_label, new_region, new_code, new_source, current.id),
                )
                return LauncherProfile(current.id, new_label, dst, new_region, new_code, new_source)
        except sqlite3.IntegrityError as exc:
            raise ProfileValidationError("profiles.err_target_uid_exists", "The new UID already exists in profiles.") from exc

    def delete(self, uid: str) -> bool:
        """Delete a stored launcher profile by UID, clearing launcher_state if active."""
        uid = validate_uid(uid)
        with self._connect(write=True) as db:
            row = db.execute("SELECT id FROM profiles WHERE uid=?", (uid,)).fetchone()
            if row is None:
                return False
            profile_id = row[0]
            db.execute("UPDATE launcher_state SET profile_id=NULL WHERE profile_id=?", (profile_id,))
            cur = db.execute("DELETE FROM profiles WHERE id=?", (profile_id,))
            return cur.rowcount > 0

    def upsert_detected(
        self,
        uid: str,
        *,
        display_name: str | None = None,
        name_source: str | None = None,
        server_region: str | None = None,
        star_code: str | None | object = _UNSET,
        select_if_none: bool = False,
    ) -> LauncherProfile:
        """Auto-register or refresh a detected UID profile without overwriting user choices."""
        uid = validate_uid(uid)
        clean_name = display_name.strip() if isinstance(display_name, str) and display_name.strip() else None
        if clean_name and (not 1 <= len(clean_name) <= 60 or any(category(c).startswith("C") for c in clean_name)):
            clean_name = None
        default_label = f"UID {uid}"
        if clean_name in {default_label, uid}:
            clean_name = None
        incoming_user_setting = (name_source == "user_setting")
        # Fail-closed against untrusted center-screen nameplate OCR (e.g. stray NPC/UI words like "Lam").
        if name_source == "center_nameplate_ocr":
            clean_name = None
        with self._connect(write=True) as db:
            row = db.execute(
                "SELECT id, label, uid, server_region, star_code, name_source FROM profiles WHERE uid=?", (uid,),
            ).fetchone()
            if row is not None:
                profile = self._row_to_profile(row)
                is_user_locked = (profile.name_source == "user_setting")
                if is_user_locked:
                    new_label = profile.label
                    new_source = "user_setting"
                elif incoming_user_setting and clean_name:
                    new_label = clean_name
                    new_source = "user_setting"
                elif clean_name and profile.label in {default_label, uid}:
                    new_label = clean_name
                    new_source = name_source or "detected"
                else:
                    new_label = profile.label
                    new_source = profile.name_source
                new_region = profile.server_region
                new_code = profile.star_code
                if new_label != profile.label or new_source != profile.name_source:
                    db.execute(
                        "UPDATE profiles SET label=?, name_source=? WHERE id=?",
                        (new_label, new_source, profile.id),
                    )
                    profile = LauncherProfile(profile.id, new_label, profile.uid, new_region, new_code, new_source)
            else:
                longer = db.execute(
                    "SELECT uid FROM profiles WHERE length(uid) > ?", (len(uid),),
                ).fetchall()
                if any(str(r[0]).startswith(uid) for r in longer):
                    raise ProfileValidationError(
                        "profiles.err_truncated_uid",
                        "Refused to create profile: UID is a truncated prefix of an existing confirmed UID.",
                    )
                region = normalize_server_region(server_region, default=DEFAULT_SERVER_REGION)
                clean_code = None if star_code is _UNSET else validate_star_code(star_code)  # type: ignore[arg-type]
                init_source = "user_setting" if (incoming_user_setting and clean_name) else (name_source or "detected")
                profile = LauncherProfile(uuid4().hex, clean_name or default_label, uid, region, clean_code, init_source)
                db.execute(
                    "INSERT INTO profiles(id, label, uid, server_region, star_code, name_source) VALUES (?, ?, ?, ?, ?, ?)",
                    (profile.id, profile.label, profile.uid, profile.server_region, profile.star_code, init_source),
                )
            if select_if_none:
                active = db.execute("SELECT profile_id FROM launcher_state WHERE singleton=1").fetchone()
                if not active or active[0] is None:
                    self._select(db, profile.id)
        return profile

    def data_dir(self, profile: LauncherProfile | None) -> Path:
        return self.path.parent / "profiles" / profile.id if profile else self.path.parent

    def history_path(self, profile: LauncherProfile | None) -> Path:
        return self.data_dir(profile) / "overlay-history.sqlite3"


__all__ = [
    "DEFAULT_SERVER_REGION",
    "LauncherProfile",
    "PROFILE_SCHEMA_VERSION",
    "ProfileReadOnlyError",
    "ProfileStore",
    "ProfileValidationError",
    "SUPPORTED_SERVER_REGIONS",
    "redact_star_code",
    "validate_star_code",
    "validate_uid",
]
