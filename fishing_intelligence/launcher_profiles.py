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


def validate_uid(value: str) -> str:
    """Validate the local UID format without assuming a server or UID length."""
    uid = value.strip() if isinstance(value, str) else ""
    if re.fullmatch(r"[0-9]{1,32}", uid) is None or not uid.strip("0"):
        raise ValueError("UID phải gồm từ 1 đến 32 chữ số ASCII và khác 0.")
    return uid


def validate_star_code(value: str | None) -> str | None:
    """Validate optional Star Code (Mã Trời Sao); returns None when empty."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Mã Trời Sao phải là chuỗi ký tự.")
    code = value.strip()
    if not code:
        return None
    if len(code) > 64 or any(category(c).startswith("C") for c in code):
        raise ValueError("Mã Trời Sao tối đa 64 ký tự và không chứa ký tự điều khiển.")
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
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else default_profiles_path()

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5.0)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3):
                raise ValueError("Phiên bản cơ sở dữ liệu hồ sơ chưa được hỗ trợ.")
            if version == 0:
                db.executescript(f"""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS profiles (
                        id TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        uid TEXT NOT NULL UNIQUE,
                        server_region TEXT NOT NULL DEFAULT '{DEFAULT_SERVER_REGION}',
                        star_code TEXT,
                        name_source TEXT NOT NULL DEFAULT 'detected'
                    );
                    CREATE TABLE IF NOT EXISTS launcher_state (
                        singleton INTEGER PRIMARY KEY CHECK (singleton=1),
                        profile_id TEXT REFERENCES profiles(id)
                    );
                    PRAGMA user_version=3;
                    COMMIT;
                """)
            elif version in (1, 2):
                cols = {row[1] for row in db.execute("PRAGMA table_info(profiles)")}
                if "server_region" not in cols:
                    db.execute(
                        f"ALTER TABLE profiles ADD COLUMN server_region TEXT NOT NULL DEFAULT '{DEFAULT_SERVER_REGION}'"
                    )
                if "star_code" not in cols:
                    db.execute("ALTER TABLE profiles ADD COLUMN star_code TEXT")
                if "name_source" not in cols:
                    db.execute("ALTER TABLE profiles ADD COLUMN name_source TEXT NOT NULL DEFAULT 'detected'")
                db.execute("PRAGMA user_version=3")
            yield db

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
        with self._connect() as db:
            return [self._row_to_profile(row) for row in db.execute(
                "SELECT id, label, uid, server_region, star_code, name_source FROM profiles ORDER BY label COLLATE NOCASE, uid"
            )]

    def active_id(self) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT profile_id FROM launcher_state WHERE singleton=1").fetchone()
            return row[0] if row else None

    @staticmethod
    def _select(db: sqlite3.Connection, profile_id: str | None) -> None:
        db.execute(
            "INSERT INTO launcher_state VALUES (1,?) ON CONFLICT(singleton) "
            "DO UPDATE SET profile_id=excluded.profile_id", (profile_id,),
        )

    def select(self, profile_id: str | None) -> None:
        with self._connect() as db:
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
            raise ValueError("Tên hồ sơ phải dài 1–60 ký tự và không chứa ký tự điều khiển.")
        try:
            with self._connect() as db:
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
                        raise ValueError("Không tìm thấy hồ sơ tương ứng với UID này.")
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
            raise ValueError("UID này đã có hồ sơ.") from exc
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
        with self._connect() as db:
            row = db.execute(
                "SELECT id, label, uid, server_region, star_code, name_source FROM profiles WHERE uid=?", (uid,),
            ).fetchone()
            if row is None:
                clean_label = (display_name or f"UID {uid}").strip()
                if not 1 <= len(clean_label) <= 60 or any(category(c).startswith("C") for c in clean_label):
                    raise ValueError("Tên hồ sơ phải dài 1–60 ký tự và không chứa ký tự điều khiển.")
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
                    raise ValueError("Tên hồ sơ phải dài 1–60 ký tự và không chứa ký tự điều khiển.")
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
        with self._connect() as db:
            row = db.execute(
                "SELECT id, label, uid, server_region, star_code, name_source FROM profiles WHERE uid=?", (uid,),
            ).fetchone()
            return self._row_to_profile(row) if row else None

    def is_truncated_prefix(self, uid: str) -> bool:
        """Return True if ``uid`` is a shorter prefix of an already-confirmed stored UID."""
        clean = validate_uid(uid)
        with self._connect() as db:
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
            with self._connect() as db:
                row = db.execute(
                    "SELECT id, label, uid, server_region, star_code, name_source FROM profiles WHERE uid=?", (src,),
                ).fetchone()
                if row is None:
                    raise ValueError("Không tìm thấy hồ sơ nguồn để đổi UID.")
                conflict = db.execute("SELECT 1 FROM profiles WHERE uid=?", (dst,)).fetchone()
                if conflict is not None:
                    raise ValueError("UID mới đã tồn tại trong danh sách hồ sơ.")
                current = self._row_to_profile(row)
                new_label = current.label
                new_source = current.name_source
                if display_name is not None:
                    candidate = display_name.strip()
                    if not 1 <= len(candidate) <= 60 or any(category(c).startswith("C") for c in candidate):
                        raise ValueError("Tên hồ sơ phải dài 1–60 ký tự và không chứa ký tự điều khiển.")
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
            raise ValueError("UID mới đã tồn tại trong danh sách hồ sơ.") from exc

    def delete(self, uid: str) -> bool:
        """Delete a stored launcher profile by UID, clearing launcher_state if active."""
        uid = validate_uid(uid)
        with self._connect() as db:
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
        with self._connect() as db:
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
                    raise ValueError("Từ chối tạo hồ sơ mới: UID là tiền tố cắt cụt của UID đã xác nhận.")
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
    "ProfileStore",
    "SUPPORTED_SERVER_REGIONS",
    "redact_star_code",
    "validate_star_code",
    "validate_uid",
]
