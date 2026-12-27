# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Atomic, lock-safe local Auto-Backup & 1-Click Backup/Restore for PEP HUD data/.

Safety invariants:
- 100% local-only: never transmits any data over the network.
- Uses ``sqlite3.Connection.backup()`` for atomic, lock-safe SQLite snapshots
  (never raw-copies live SQLite files while connections may be open).
- Archives ONLY user databases (``*.sqlite3``) and settings/orders JSON configs;
  explicitly excludes ``logs/``, ``cache/``, ``temp/``, ``backups/``,
  ``lang_packs/``, ``*.tmp``, ``*.bak``, ``*.wal``, ``*.shm``, and crash markers.
- Auto-backup keeps the 3 newest snapshots inside ``<data_dir>/backups/``
  (``pep-hud-backup-YYYYMMDD-HHMMSS.zip``) and prunes older auto-backups.
- Restore validates ZIP structure, rejects zip-slip/path traversal, verifies
  manifest SHA-256 digests and SQLite ``PRAGMA integrity_check == 'ok'`` in a
  temporary directory, creates a safety auto-backup of live data first, and
  restores cleanly without corrupting live databases on failure.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from typing import Any
import zipfile

from .i18n import APP_VERSION


_LOG = logging.getLogger(__name__)

BACKUP_SCHEMA_VERSION = 1
BACKUPS_DIR_NAME = "backups"
BACKUP_MANIFEST_NAME = "backup-manifest.json"
BACKUP_PREFIX = "pep-hud-backup-"
DEFAULT_AUTO_BACKUP_KEEP = 3

# Allowlisted top-level SQLite database filenames inside <data_dir>/
ALLOWED_SQLITE_NAMES: frozenset[str] = frozenset({
    "overlay-history.sqlite3",
    "profiles.sqlite3",
    "user-state.sqlite3",
    "pep_hud.sqlite3",
})

# Allowlisted top-level JSON settings/config filenames inside <data_dir>/
ALLOWED_CONFIG_JSON_NAMES: frozenset[str] = frozenset({
    "overlay-settings.json",
    "status-bar-settings.json",
    "orders.json",
    "manager-preferences.json",
    "cleanup-settings.json",
    "onboarding-state.json",
})


class BackupError(RuntimeError):
    """Base error for backup and restore operations."""


class BackupValidationError(BackupError):
    """Raised when a backup archive fails structural, hash, or SQLite integrity checks."""


@dataclass(frozen=True, slots=True)
class BackupEntry:
    """Metadata describing one existing backup archive on disk."""

    path: Path
    filename: str
    size_bytes: int
    created_at_utc: str
    reason: str = "auto"


@dataclass(frozen=True, slots=True)
class BackupResult:
    """Result returned by creating an auto-backup or manual export."""

    zip_path: Path
    created_at_utc: str
    reason: str
    sqlite_files: tuple[str, ...]
    config_files: tuple[str, ...]
    size_bytes: int
    pruned_paths: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """Result returned by restoring a validated backup archive."""

    source_zip: Path
    safety_backup_path: Path | None
    restored_sqlite_files: tuple[str, ...]
    restored_config_files: tuple[str, ...]
    restored_at_utc: str


def backups_dir(data_dir: Path, *, create: bool = False) -> Path:
    """Return ``<data_dir>/backups`` directory path."""
    target = Path(data_dir).expanduser().resolve() / BACKUPS_DIR_NAME
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def _snapshot_sqlite_atomic(src_db: Path, dst_db: Path) -> None:
    """Create a lock-safe atomic SQLite snapshot using ``sqlite3.Connection.backup()``."""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    if dst_db.exists():
        dst_db.unlink()
    uri = f"{src_db.resolve().as_uri()}?mode=ro"
    try:
        src_conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    except sqlite3.Error:
        src_conn = sqlite3.connect(str(src_db), timeout=10.0)
    with closing(src_conn) as src:
        src.execute("PRAGMA busy_timeout=10000")
        with closing(sqlite3.connect(str(dst_db), timeout=10.0)) as dst:
            src.backup(dst)
            dst.commit()


def _verify_sqlite_integrity(db_path: Path) -> bool:
    """Run ``PRAGMA integrity_check`` on ``db_path`` and return True iff ``'ok'``."""
    if not db_path.is_file() or db_path.stat().st_size < 16:
        return False
    # Verify SQLite header magic before opening
    try:
        with db_path.open("rb") as f:
            magic = f.read(16)
        if magic != b"SQLite format 3\x00":
            return False
    except OSError:
        return False
    try:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=5.0)) as conn:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            return len(rows) == 1 and str(rows[0][0]).strip().casefold() == "ok"
    except sqlite3.Error:
        return False


def _restore_sqlite_atomic(validated_src_db: Path, live_dst_db: Path) -> None:
    """Atomically restore ``validated_src_db`` into ``live_dst_db`` via ``Connection.backup()``."""
    live_dst_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(str(validated_src_db), timeout=10.0)) as src:
        with closing(sqlite3.connect(str(live_dst_db), timeout=10.0)) as dst:
            dst.execute("PRAGMA busy_timeout=10000")
            src.backup(dst)
            dst.commit()


def _sanitize_archive_member(raw_name: str) -> str:
    """Reject zip-slip, absolute paths, drive letters, and nested directory escapes."""
    norm = str(raw_name or "").replace("\\", "/")
    if not norm or norm.startswith("/") or ":" in norm:
        raise BackupValidationError(f"unsafe archive member path: {raw_name!r}")
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise BackupValidationError(f"path traversal in archive member: {raw_name!r}")
    # Only flat top-level files are allowed in PEP HUD data backups
    if len(parts) != 1:
        raise BackupValidationError(f"unexpected nested path in backup archive: {raw_name!r}")
    return parts[0]


def _collect_backup_sources(data_dir: Path) -> tuple[list[Path], list[Path]]:
    """Return ``(sqlite_paths, config_json_paths)`` eligible for backup inside ``data_dir``."""
    base = Path(data_dir).expanduser().resolve()
    sqlite_files: list[Path] = []
    config_files: list[Path] = []
    if not base.is_dir():
        return (sqlite_files, config_files)
    for item in sorted(base.iterdir(), key=lambda p: p.name.casefold()):
        if not item.is_file() or item.is_symlink():
            continue
        name = item.name
        if name in ALLOWED_SQLITE_NAMES or (name.endswith(".sqlite3") and not name.startswith(".")):
            sqlite_files.append(item)
        elif name in ALLOWED_CONFIG_JSON_NAMES:
            config_files.append(item)
    return (sqlite_files, config_files)


def _create_backup_archive(
    data_dir: Path,
    dest_zip: Path,
    *,
    reason: str = "manual",
) -> BackupResult:
    """Build an atomic backup ZIP of ``data_dir`` at ``dest_zip``."""
    base = Path(data_dir).expanduser().resolve()
    target_zip = Path(dest_zip).expanduser().resolve()
    target_zip.parent.mkdir(parents=True, exist_ok=True)
    sqlite_sources, config_sources = _collect_backup_sources(base)
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    staging_root = Path(tempfile.mkdtemp(prefix=".pep-backup-stage-", dir=target_zip.parent))
    tmp_zip = target_zip.with_name(f".{target_zip.name}.tmp")
    archived_sqlite: list[str] = []
    archived_configs: list[str] = []
    file_hashes: dict[str, dict[str, Any]] = {}

    try:
        # 1. Atomic SQLite snapshots via sqlite3.Connection.backup()
        for db_src in sqlite_sources:
            snap_dst = staging_root / db_src.name
            _snapshot_sqlite_atomic(db_src, snap_dst)
            if not _verify_sqlite_integrity(snap_dst):
                raise BackupError(f"SQLite integrity check failed for snapshot {db_src.name}")
            archived_sqlite.append(db_src.name)
            file_hashes[db_src.name] = {
                "kind": "sqlite",
                "sha256": _sha256_file(snap_dst),
                "size": snap_dst.stat().st_size,
            }

        # 2. Copy settings/config JSON files cleanly
        for cfg_src in config_sources:
            cfg_dst = staging_root / cfg_src.name
            shutil.copy2(cfg_src, cfg_dst)
            archived_configs.append(cfg_src.name)
            file_hashes[cfg_src.name] = {
                "kind": "config_json",
                "sha256": _sha256_file(cfg_dst),
                "size": cfg_dst.stat().st_size,
            }

        manifest = {
            "schema_version": BACKUP_SCHEMA_VERSION,
            "app": "PEP HUD",
            "app_version": APP_VERSION,
            "created_at_utc": now_utc,
            "reason": str(reason or "manual"),
            "sqlite_files": archived_sqlite,
            "config_files": archived_configs,
            "files": file_hashes,
        }
        manifest_path = staging_root / BACKUP_MANIFEST_NAME
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # 3. Package ZIP atomically via temp + os.replace
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.write(manifest_path, BACKUP_MANIFEST_NAME)
            for fname in sorted((*archived_sqlite, *archived_configs)):
                zf.write(staging_root / fname, fname)

        os.replace(tmp_zip, target_zip)
        return BackupResult(
            zip_path=target_zip,
            created_at_utc=now_utc,
            reason=str(reason or "manual"),
            sqlite_files=tuple(archived_sqlite),
            config_files=tuple(archived_configs),
            size_bytes=target_zip.stat().st_size,
        )
    except Exception:
        try:
            if tmp_zip.exists():
                tmp_zip.unlink()
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def list_auto_backups(data_dir: Path) -> list[BackupEntry]:
    """Return auto-backup ZIP entries in ``<data_dir>/backups/`` sorted newest-first."""
    bdir = backups_dir(data_dir, create=False)
    if not bdir.is_dir():
        return []
    entries: list[BackupEntry] = []
    for item in bdir.iterdir():
        if not item.is_file() or not item.name.startswith(BACKUP_PREFIX) or not item.name.endswith(".zip"):
            continue
        created_utc = ""
        reason = "auto"
        try:
            with zipfile.ZipFile(item, "r") as zf:
                if BACKUP_MANIFEST_NAME in zf.namelist():
                    mf = json.loads(zf.read(BACKUP_MANIFEST_NAME).decode("utf-8"))
                    if isinstance(mf, dict):
                        created_utc = str(mf.get("created_at_utc") or "")
                        reason = str(mf.get("reason") or "auto")
        except Exception:
            pass
        try:
            stat = item.stat()
            if not created_utc:
                created_utc = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            entries.append(
                BackupEntry(
                    path=item.resolve(),
                    filename=item.name,
                    size_bytes=stat.st_size,
                    created_at_utc=created_utc,
                    reason=reason,
                )
            )
        except OSError:
            continue
    entries.sort(key=lambda e: (e.created_at_utc, e.filename), reverse=True)
    return entries


def prune_auto_backups(data_dir: Path, *, keep: int = DEFAULT_AUTO_BACKUP_KEEP) -> tuple[Path, ...]:
    """Keep only the ``keep`` newest auto-backups in ``<data_dir>/backups/``."""
    keep_n = max(1, int(keep))
    existing = list_auto_backups(data_dir)
    pruned: list[Path] = []
    for entry in existing[keep_n:]:
        try:
            entry.path.unlink()
            pruned.append(entry.path)
        except OSError:
            pass
    return tuple(pruned)


def create_auto_backup(
    data_dir: Path,
    *,
    reason: str = "auto",
    max_keep: int = DEFAULT_AUTO_BACKUP_KEEP,
    now_dt: datetime | None = None,
) -> BackupResult:
    """Create a timestamped auto-backup in ``<data_dir>/backups/`` and prune older snapshots."""
    bdir = backups_dir(data_dir, create=True)
    dt = now_dt or datetime.now()
    base_stamp = dt.strftime("%Y%m%d-%H%M%S")
    candidate = bdir / f"{BACKUP_PREFIX}{base_stamp}.zip"
    suffix = 1
    while candidate.exists():
        candidate = bdir / f"{BACKUP_PREFIX}{base_stamp}-{suffix:02d}.zip"
        suffix += 1
    res = _create_backup_archive(data_dir, candidate, reason=reason)
    pruned = prune_auto_backups(data_dir, keep=max_keep)
    return BackupResult(
        zip_path=res.zip_path,
        created_at_utc=res.created_at_utc,
        reason=res.reason,
        sqlite_files=res.sqlite_files,
        config_files=res.config_files,
        size_bytes=res.size_bytes,
        pruned_paths=pruned,
    )


def export_full_backup(data_dir: Path, dest_zip: str | Path) -> BackupResult:
    """Export a 1-click full portable data backup ZIP to ``dest_zip``."""
    return _create_backup_archive(data_dir, Path(dest_zip), reason="manual_export")


def validate_backup_archive(source_zip: str | Path, *, extract_dir: Path) -> dict[str, Any]:
    """Strictly validate a PEP HUD backup ZIP inside ``extract_dir`` before touching live data.

    Verifies:
    - Valid ZIP container with zero path traversal or disallowed entries.
    - Valid ``backup-manifest.json`` schema & SHA-256 hashes (when present).
    - Every ``.sqlite3`` file passes ``PRAGMA integrity_check == 'ok'``.
    - Every ``.json`` config file parses cleanly as JSON.
    """
    src = Path(source_zip).expanduser().resolve()
    if not src.is_file():
        raise BackupValidationError(f"backup file not found: {src}")
    if not zipfile.is_zipfile(src):
        raise BackupValidationError("selected file is not a valid ZIP archive")

    dest = Path(extract_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    extracted_sqlite: list[str] = []
    extracted_configs: list[str] = []
    manifest: dict[str, Any] | None = None

    try:
        with zipfile.ZipFile(src, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise BackupValidationError(f"corrupted ZIP entry: {bad}")
            members = zf.infolist()
            if not members:
                raise BackupValidationError("backup archive is empty")
            for info in members:
                if info.is_dir():
                    continue
                fname = _sanitize_archive_member(info.filename)
                if fname == BACKUP_MANIFEST_NAME:
                    pass
                elif fname in ALLOWED_SQLITE_NAMES or (fname.endswith(".sqlite3") and not fname.startswith(".")):
                    extracted_sqlite.append(fname)
                elif fname in ALLOWED_CONFIG_JSON_NAMES:
                    extracted_configs.append(fname)
                else:
                    raise BackupValidationError(f"disallowed file in backup archive: {fname}")

                target = (dest / fname).resolve()
                if not target.is_relative_to(dest):
                    raise BackupValidationError(f"archive member escapes staging dir: {fname}")
                with zf.open(info, "r") as src_h, target.open("wb") as dst_h:
                    shutil.copyfileobj(src_h, dst_h, length=65536)
    except BackupValidationError:
        raise
    except (zipfile.BadZipFile, OSError) as exc:
        raise BackupValidationError(f"failed to read backup archive: {exc}") from exc

    manifest_path = dest / BACKUP_MANIFEST_NAME
    if manifest_path.is_file():
        try:
            raw_mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise BackupValidationError(f"invalid backup manifest JSON: {exc}") from exc
        if not isinstance(raw_mf, dict):
            raise BackupValidationError("backup manifest must be a JSON object")
        ver = raw_mf.get("schema_version")
        if not isinstance(ver, int) or isinstance(ver, bool) or ver < 1 or ver > BACKUP_SCHEMA_VERSION:
            raise BackupValidationError(f"unsupported backup schema version: {ver!r}")
        manifest = raw_mf
        files_meta = raw_mf.get("files")
        if isinstance(files_meta, dict):
            for fname, meta in files_meta.items():
                if not isinstance(meta, dict):
                    continue
                clean = _sanitize_archive_member(str(fname))
                fp = dest / clean
                if not fp.is_file():
                    raise BackupValidationError(f"manifest file missing from archive: {clean}")
                expected_sha = str(meta.get("sha256") or "").strip().lower()
                if expected_sha:
                    actual_sha = _sha256_file(fp)
                    if not hmac.compare_digest(actual_sha, expected_sha):
                        raise BackupValidationError(f"SHA-256 mismatch for {clean}")

    if not extracted_sqlite and not extracted_configs:
        raise BackupValidationError("backup archive contains no PEP HUD databases or config files")

    # Verify every SQLite database with PRAGMA integrity_check
    for db_name in extracted_sqlite:
        if not _verify_sqlite_integrity(dest / db_name):
            raise BackupValidationError(f"SQLite integrity check failed for {db_name}")

    # Verify every JSON config parses cleanly
    for cfg_name in extracted_configs:
        try:
            parsed = json.loads((dest / cfg_name).read_text(encoding="utf-8"))
            if not isinstance(parsed, (dict, list)):
                raise BackupValidationError(f"invalid JSON root in {cfg_name}")
        except BackupValidationError:
            raise
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise BackupValidationError(f"corrupt JSON config {cfg_name}: {exc}") from exc

    return {
        "manifest": manifest,
        "sqlite_files": tuple(sorted(extracted_sqlite)),
        "config_files": tuple(sorted(extracted_configs)),
    }


def restore_full_backup(
    data_dir: Path,
    source_zip: str | Path,
    *,
    create_safety_backup: bool = True,
    max_auto_backups: int = DEFAULT_AUTO_BACKUP_KEEP,
) -> RestoreResult:
    """Validate and restore a backup ZIP into ``data_dir`` cleanly.

    Always validates the archive in an isolated temporary directory first (including
    ``PRAGMA integrity_check`` on all SQLite DBs), creates a safety auto-backup of
    the current live ``data_dir`` before mutating any file, and restores atomically.
    """
    base = Path(data_dir).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    src = Path(source_zip).expanduser().resolve()

    staging_root = Path(tempfile.mkdtemp(prefix=".pep-restore-stage-", dir=base))
    try:
        validated = validate_backup_archive(src, extract_dir=staging_root)
        sqlite_names: tuple[str, ...] = validated["sqlite_files"]
        config_names: tuple[str, ...] = validated["config_files"]

        safety_path: Path | None = None
        if create_safety_backup:
            existing_dbs, existing_cfgs = _collect_backup_sources(base)
            if existing_dbs or existing_cfgs:
                safety_res = create_auto_backup(
                    base,
                    reason="pre_restore_safety",
                    max_keep=max_auto_backups,
                )
                safety_path = safety_res.zip_path

        # Restore SQLite DBs atomically via Connection.backup()
        for db_name in sqlite_names:
            _restore_sqlite_atomic(staging_root / db_name, base / db_name)

        # Atomically replace config JSON files
        for cfg_name in config_names:
            dst = base / cfg_name
            fd, tmp_name = tempfile.mkstemp(prefix=f".{cfg_name}.", suffix=".tmp", dir=base)
            os.close(fd)
            try:
                shutil.copy2(staging_root / cfg_name, tmp_name)
                os.replace(tmp_name, dst)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise

        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return RestoreResult(
            source_zip=src,
            safety_backup_path=safety_path,
            restored_sqlite_files=sqlite_names,
            restored_config_files=config_names,
            restored_at_utc=now_utc,
        )
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


__all__ = [
    "ALLOWED_CONFIG_JSON_NAMES",
    "ALLOWED_SQLITE_NAMES",
    "BACKUPS_DIR_NAME",
    "BACKUP_MANIFEST_NAME",
    "BACKUP_PREFIX",
    "BACKUP_SCHEMA_VERSION",
    "BackupEntry",
    "BackupError",
    "BackupResult",
    "BackupValidationError",
    "DEFAULT_AUTO_BACKUP_KEEP",
    "RestoreResult",
    "backups_dir",
    "create_auto_backup",
    "export_full_backup",
    "list_auto_backups",
    "prune_auto_backups",
    "restore_full_backup",
    "validate_backup_archive",
]
