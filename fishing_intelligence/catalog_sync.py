# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Synchronize the bundled catalog into a writable runtime database.

The runtime database also contains session and overlay state, so a catalog
refresh is deliberately an additive/upsert operation.  It never deletes
runtime rows and never replaces the database file in place.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from pathlib import Path
import shutil
import sqlite3
from typing import Any, Iterable

from .database import BUNDLED_CATALOG, LocalDatabase


CATALOG_TABLES = (
    "source_references",
    "source_snapshots",
    "catalog_zones",
    "catalog_quality_tiers",
    "catalog_entities",
    "fish",
    "aliases",
    "catch_entities",
    "catalog_gaps",
    "catalog_conflicts",
    "catalog_entity_aliases",
    "catch_entity_aliases",
    "catalog_visual_evidence",
    "catalog_entity_availability",
    "catalog_field_provenance",
)


def _columns(connection: sqlite3.Connection, table: str) -> list[tuple[str, int]]:
    return [(row[1], int(row[5])) for row in connection.execute(f"PRAGMA table_info({table})")]


def _has_table(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _unique_indexes(connection: sqlite3.Connection, table: str) -> list[tuple[str, ...]]:
    result: list[tuple[str, ...]] = []
    for index in connection.execute(f"PRAGMA index_list({table})"):
        if not int(index[2]):
            continue
        columns = tuple(row[2] for row in connection.execute(f"PRAGMA index_info({index[1]})"))
        if columns:
            result.append(columns)
    return result


def _find_existing(
    target: sqlite3.Connection,
    table: str,
    row: sqlite3.Row,
    primary_key: tuple[str, ...],
    unique_indexes: Iterable[tuple[str, ...]],
) -> tuple[Any, ...] | None:
    if primary_key and all(row[column] is not None for column in primary_key):
        where = " AND ".join(f"{column}=?" for column in primary_key)
        found = target.execute(
            f"SELECT {', '.join(primary_key)} FROM {table} WHERE {where}",
            tuple(row[column] for column in primary_key),
        ).fetchone()
        if found is not None:
            return tuple(found[column] for column in primary_key)
    for index_columns in unique_indexes:
        if any(column not in row.keys() or row[column] is None for column in index_columns):
            continue
        where = " AND ".join(f"{column}=?" for column in index_columns)
        found = target.execute(
            f"SELECT {', '.join(primary_key)} FROM {table} WHERE {where}",
            tuple(row[column] for column in index_columns),
        ).fetchone()
        if found is not None:
            return tuple(found[column] for column in primary_key)
    return None


def _upsert_table(target: sqlite3.Connection, source: sqlite3.Connection, table: str) -> int:
    target_info = _columns(target, table)
    source_info = _columns(source, table)
    target_columns = [name for name, _ in target_info]
    source_columns = {name for name, _ in source_info}
    common = [name for name in target_columns if name in source_columns]
    primary_key = tuple(name for name, key_order in target_info if key_order)
    if not primary_key or not common:
        raise ValueError(f"Unsupported catalog table without a primary key: {table}")
    unique_indexes = _unique_indexes(target, table)
    rows = source.execute(f"SELECT {', '.join(common)} FROM {table}").fetchall()
    if table == "catalog_zones":
        rows = sorted(rows, key=lambda row: (row["parent_zone_code"] is not None, row["zone_code"]))
    changed = 0
    update_columns = [column for column in common if column not in primary_key]
    for row in rows:
        existing_key = _find_existing(target, table, row, primary_key, unique_indexes)
        if existing_key is None:
            placeholders = ", ".join("?" for _ in common)
            target.execute(
                f"INSERT INTO {table} ({', '.join(common)}) VALUES ({placeholders})",
                tuple(row[column] for column in common),
            )
        elif update_columns:
            assignments = ", ".join(f"{column}=?" for column in update_columns)
            where = " AND ".join(f"{column}=?" for column in primary_key)
            target.execute(
                f"UPDATE {table} SET {assignments} WHERE {where}",
                tuple(row[column] for column in update_columns) + existing_key,
            )
        changed += 1
    return changed


def _backup_database(path: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = path.with_name(f"{path.name}.pre-catalog-sync-{stamp}.bak")
    source = sqlite3.connect(str(path))
    destination = sqlite3.connect(str(backup))
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()
    return backup


def _integrity(connection: sqlite3.Connection) -> tuple[str, list[tuple[Any, ...]]]:
    return (
        str(connection.execute("PRAGMA integrity_check").fetchone()[0]),
        [tuple(row) for row in connection.execute("PRAGMA foreign_key_check")],
    )


def sync_runtime_catalog(
    runtime_path: str | Path,
    source_path: str | Path = BUNDLED_CATALOG,
    *,
    backup: bool = True,
) -> dict[str, Any]:
    """Upsert the canonical catalog and return an auditable sync report."""

    runtime = Path(runtime_path).resolve()
    source_file = Path(source_path).resolve()
    if runtime == source_file:
        raise ValueError("runtime database must be different from the bundled catalog")
    if not runtime.is_file():
        raise FileNotFoundError(runtime)
    if not source_file.is_file():
        raise FileNotFoundError(source_file)

    source_digest = hashlib.sha256(source_file.read_bytes()).hexdigest()
    if source_file == BUNDLED_CATALOG:
        manifest = BUNDLED_CATALOG.with_name("source-manifest.json")
        if manifest.is_file():
            import json

            expected = json.loads(manifest.read_text(encoding="utf-8")).get("catalog_sha256")
            if expected and expected != source_digest:
                raise ValueError("bundled catalog hash does not match source-manifest.json")

    source = sqlite3.connect(str(source_file))
    source.row_factory = sqlite3.Row
    source.execute("PRAGMA foreign_keys=ON")
    source_integrity, source_foreign_keys = _integrity(source)
    if source_integrity != "ok" or source_foreign_keys:
        source.close()
        raise ValueError("source catalog failed SQLite integrity checks")

    backup_path = _backup_database(runtime) if backup else None
    report: dict[str, Any] = {
        "runtime": str(runtime),
        "source": str(source_file),
        "source_sha256": source_digest,
        "backup": str(backup_path) if backup_path else None,
        "tables": {},
    }
    try:
        with LocalDatabase(runtime) as database:
            target = database.connection
            target.execute("PRAGMA defer_foreign_keys=ON")
            target.execute("BEGIN")
            try:
                for table in CATALOG_TABLES:
                    if not _has_table(source, table) or not _has_table(target, table):
                        continue
                    report["tables"][table] = _upsert_table(target, source, table)
                target.commit()
            except Exception:
                target.rollback()
                raise
            integrity, foreign_keys = _integrity(target)
            report["integrity_check"] = integrity
            report["foreign_key_errors"] = foreign_keys
            if integrity != "ok" or foreign_keys:
                raise ValueError("runtime catalog failed SQLite integrity checks after sync")
            report["schema_version"] = database.schema_version
            report["inventory"] = database.catalog_inventory()
            report["quality_tiers"] = database.catalog_quality_tiers()
            report["unverified_insect_quality"] = int(target.execute(
                """SELECT COUNT(*) FROM catalog_entities
                   WHERE domain='insects' AND entity_kind='insect' AND active=1
                     AND (rarity IS NULL OR quality_label IS NULL)"""
            ).fetchone()[0])
            report["missing_insect_tier_color"] = int(target.execute(
                """SELECT COUNT(*) FROM catalog_entities
                   WHERE domain='insects' AND entity_kind='insect' AND active=1 AND tier_color IS NULL"""
            ).fetchone()[0])
    finally:
        source.close()
    return report
