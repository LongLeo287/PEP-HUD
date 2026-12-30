# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Canonical local SQLite database for owner-provided Petit Planet data.

This module is deliberately an offline boundary.  Importers read a local path
or in-memory JSON/CSV only; they never fetch URLs or scrape a website.  Missing
game values stay ``NULL`` and every fact can retain a source and verification
status.
"""

from __future__ import annotations

from .catalog_terms import (
    CONDITION_FIELDS, CREATURE_DOMAINS, CREATURE_TIERS, creature_tier, creature_zone_code, term_label, text_key,
)

import csv
import hashlib
import hmac
import json
import os
import re
import unicodedata
import sqlite3
from datetime import datetime, time, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .migrations import CURRENT_SCHEMA_VERSION, migrate


VERIFICATION_STATUSES = frozenset(
    {"observed", "verified", "community", "inferred", "conflict", "stale"}
)
CHANGE_CATEGORIES = frozenset(
    {"fish", "mollusk", "crustacean", "shellfish", "shrimp", "crab", "aquatic_other", "shore_other"}
)
CATALOG_DOMAINS = frozenset({"fish", "shore_creatures", "shore", "insects", "trees", "flowers", "foods", "recipes"})
ACTIVITY_EVENT_TYPES = frozenset(
    {
        "session_start", "catch", "shellfish_pickup", "insect_catch", "tree_chop", "gather",
        "flower_water", "flower_plant", "flower_harvest", "tree_plant", "tree_water", "tree_harvest",
    }
)
CATALOG_DATA_DIR = Path(__file__).resolve().with_name("catalog_data")
BUNDLED_CATALOG = CATALOG_DATA_DIR / "catalog.sqlite3"
SOURCE_MANIFEST = CATALOG_DATA_DIR / "source-manifest.json"
OTA_CATALOG_DIR_NAME = "catalog"
OTA_CATALOG_FILENAME = "catalog.sqlite3"
OTA_CATALOG_META_FILENAME = "catalog_meta.json"
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_OTA_CATALOG_VALID_CACHE: dict[tuple[str, int, int, int, int], bool] = {}


def clear_active_catalog_cache() -> None:
    """Clear the cached OTA catalog validation state."""
    _OTA_CATALOG_VALID_CACHE.clear()


def ota_catalog_dir(data_dir: str | Path | None = None, *, create: bool = False) -> Path:
    """Return ``<data_dir>/catalog`` for read-only OTA game catalog overrides."""
    if data_dir is not None:
        base = Path(data_dir).expanduser().resolve()
    else:
        from .app_paths import resolve_data_dir

        base = resolve_data_dir(create=create)
    target = base / OTA_CATALOG_DIR_NAME
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def ota_catalog_path(data_dir: str | Path | None = None) -> Path:
    """Return ``<data_dir>/catalog/catalog.sqlite3``."""
    return ota_catalog_dir(data_dir, create=False) / OTA_CATALOG_FILENAME


def ota_catalog_meta_path(data_dir: str | Path | None = None) -> Path:
    """Return ``<data_dir>/catalog/catalog_meta.json``."""
    return ota_catalog_dir(data_dir, create=False) / OTA_CATALOG_META_FILENAME


def _catalog_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def validate_catalog_sqlite(
    db_path: str | Path,
    *,
    min_entities: int = 1,
    max_schema_version: int = CURRENT_SCHEMA_VERSION,
) -> dict[str, int]:
    """Validate an SQLite catalog file read-only; raises ValueError/sqlite3.Error if invalid."""
    target = Path(db_path).resolve()
    if not target.is_file() or target.stat().st_size <= 0:
        raise ValueError(f"catalog sqlite missing or empty: {target}")
    conn = sqlite3.connect(target.as_uri() + "?mode=ro", uri=True, timeout=2.0)
    try:
        qc = conn.execute("PRAGMA quick_check").fetchone()
        if not qc or str(qc[0]).strip().lower() != "ok":
            raise ValueError(f"PRAGMA quick_check failed: {qc!r}")
        tables = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }
        required_tables = {"schema_migrations", "catalog_entities", "catch_entities", "entity_i18n"}
        missing_tables = required_tables - tables
        if missing_tables:
            raise ValueError(f"catalog missing required tables: {sorted(missing_tables)}")
        ver_row = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
        schema_ver = int(ver_row[0]) if ver_row and ver_row[0] is not None else 0
        if schema_ver < 1 or schema_ver > int(max_schema_version):
            raise ValueError(
                f"incompatible catalog schema_version={schema_ver} (expected 1..{max_schema_version})"
            )
        entity_count = int(conn.execute("SELECT COUNT(*) FROM catalog_entities").fetchone()[0])
        i18n_count = int(conn.execute("SELECT COUNT(*) FROM entity_i18n").fetchone()[0])
        if entity_count < max(1, int(min_entities)):
            raise ValueError(f"catalog_entities count too small: {entity_count}")
        if i18n_count <= 0:
            raise ValueError(f"entity_i18n count must be > 0, got {i18n_count}")
        return {
            "schema_version": schema_ver,
            "entity_count": entity_count,
            "i18n_count": i18n_count,
        }
    finally:
        conn.close()


def read_ota_catalog_meta(data_dir: str | Path | None = None) -> dict[str, Any] | None:
    """Safely read ``<data_dir>/catalog/catalog_meta.json``; returns None if missing/invalid."""
    try:
        meta_path = ota_catalog_meta_path(data_dir)
        if not meta_path.is_file():
            return None
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except Exception:
        return None


def resolve_active_catalog_path(data_dir: str | Path | None = None) -> Path:
    """Return validated OTA ``<data_dir>/catalog/catalog.sqlite3``, failing closed to bundled catalog.

    Requires BOTH ``catalog.sqlite3`` and ``catalog_meta.json`` to exist, match
    the recorded SHA-256 digest, declare a compatible ``schema_version``, and
    pass read-only SQLite integrity/table checks. Any mismatch or corruption
    silently falls back to ``BUNDLED_CATALOG`` without raising.
    """
    try:
        cat_dir = ota_catalog_dir(data_dir, create=False)
        db_file = cat_dir / OTA_CATALOG_FILENAME
        meta_file = cat_dir / OTA_CATALOG_META_FILENAME
        if not db_file.is_file() or not meta_file.is_file():
            return BUNDLED_CATALOG
        db_stat = db_file.stat()
        meta_stat = meta_file.stat()
        if db_stat.st_size <= 0 or meta_stat.st_size <= 0:
            return BUNDLED_CATALOG
        cache_key = (
            str(db_file.resolve()),
            int(meta_stat.st_mtime_ns),
            int(meta_stat.st_size),
            int(db_stat.st_mtime_ns),
            int(db_stat.st_size),
        )
        cached = _OTA_CATALOG_VALID_CACHE.get(cache_key)
        if cached is not None:
            return db_file if cached else BUNDLED_CATALOG

        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        if not isinstance(meta, Mapping):
            _OTA_CATALOG_VALID_CACHE[cache_key] = False
            return BUNDLED_CATALOG
        expected_sha = str(meta.get("sha256") or meta.get("db_sha256") or "").strip().lower()
        if not _SHA256_HEX_RE.fullmatch(expected_sha):
            _OTA_CATALOG_VALID_CACHE[cache_key] = False
            return BUNDLED_CATALOG
        meta_schema = meta.get("schema_version")
        if (
            isinstance(meta_schema, bool)
            or not isinstance(meta_schema, int)
            or meta_schema < 1
            or meta_schema > CURRENT_SCHEMA_VERSION
        ):
            _OTA_CATALOG_VALID_CACHE[cache_key] = False
            return BUNDLED_CATALOG
        actual_sha = _catalog_file_sha256(db_file)
        if not hmac.compare_digest(actual_sha, expected_sha):
            _OTA_CATALOG_VALID_CACHE[cache_key] = False
            return BUNDLED_CATALOG
        validate_catalog_sqlite(db_file, min_entities=1, max_schema_version=CURRENT_SCHEMA_VERSION)
        if len(_OTA_CATALOG_VALID_CACHE) > 32:
            _OTA_CATALOG_VALID_CACHE.clear()
        _OTA_CATALOG_VALID_CACHE[cache_key] = True
        return db_file
    except Exception:
        return BUNDLED_CATALOG

_SOURCE_KINDS = frozenset(
    {"manual", "csv", "json", "website_reference", "screenshot", "observer"}
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _timestamp(value: datetime | str, field: str) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(f"{field} must be timezone-aware")
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty ISO timestamp")
    return value.strip()


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must not be empty")
    return value.strip()


def canonical_id_for(name: str, category: str = "fish") -> str:
    """Create a stable local id; it is an identifier, never a game-value guess."""
    normalized = unicodedata.normalize("NFKD", _required_text(name, "name"))
    ascii_name = normalized.encode("ascii", "ignore").decode("ascii").casefold()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-") or "unidentified"
    return f"{category}:{slug}"


def _status(value: str | None) -> str:
    result = value or "inferred"
    if result not in VERIFICATION_STATUSES:
        raise ValueError(f"unknown verification status: {result!r}")
    return result


def _json(value: Any) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _read_local_payload(payload: str | Path | Mapping[str, Any] | Sequence[Any]) -> Any:
    if isinstance(payload, Mapping) or (
        isinstance(payload, Sequence) and not isinstance(payload, (str, bytes, bytearray))
    ):
        return payload
    if isinstance(payload, bytes):
        return json.loads(payload.decode("utf-8"))
    if not isinstance(payload, (str, Path)):
        raise TypeError("payload must be an in-memory value or a local file path")
    value = str(payload)
    if value.lower().startswith(("http://", "https://", "ftp://")):
        raise ValueError("network URLs are not accepted; provide an owner-supplied local export")
    return json.loads(Path(value).read_text(encoding="utf-8"))


def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class LocalDatabase:
    """Small transaction-aware wrapper around the canonical local database."""

    def __init__(self, path: str | Path | sqlite3.Connection = ":memory:", *, read_only: bool = False) -> None:
        self._owned_connection = not isinstance(path, sqlite3.Connection)
        bundled = self._owned_connection and Path(path).resolve() == BUNDLED_CATALOG
        self._supplemental_connection: sqlite3.Connection | None = None
        if bundled and not read_only:
            raise ValueError("The bundled catalog is read-only; use a separate database for writes.")
        if read_only:
            if not self._owned_connection:
                raise ValueError("read_only requires a catalog path")
            self.connection = sqlite3.connect(
                Path(path).resolve().as_uri() + ("?mode=ro&immutable=1" if bundled else "?mode=ro"),
                uri=True, check_same_thread=False
            )
        elif self._owned_connection:
            self.connection = sqlite3.connect(str(path), check_same_thread=False)
        else:
            self.connection = path
        self.connection.row_factory = sqlite3.Row
        self.connection.create_function("casefold", 1, str.casefold, deterministic=True)
        self.connection.create_function("catalog_text_key", 1, text_key, deterministic=True)
        self.connection.execute("PRAGMA foreign_keys = ON")
        if read_only and not bundled and self._owned_connection:
            local_path = Path(path).resolve()
            if local_path != BUNDLED_CATALOG:
                try:
                    supplemental = sqlite3.connect(
                        BUNDLED_CATALOG.resolve().as_uri() + "?mode=ro&immutable=1",
                        uri=True, check_same_thread=False,
                    )
                    supplemental.row_factory = sqlite3.Row
                    has_extensions = all(
                        supplemental.execute(
                            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
                        ).fetchone() is not None
                        for table in ("catalog_zones", "catalog_entity_availability", "catalog_quality_tiers")
                    )
                    if has_extensions:
                        self._supplemental_connection = supplemental
                    else:
                        supplemental.close()
                except sqlite3.Error:
                    self._supplemental_connection = None
        if not read_only:
            migrate(self.connection)

    @classmethod
    def open_catalog(cls, path: str | Path | None = None, *, data_dir: str | Path | None = None) -> LocalDatabase:
        """Open the active catalog (validated OTA override or bundled wheel catalog) or an explicit DB."""
        target = resolve_active_catalog_path(data_dir) if path is None else path
        return cls(target, read_only=True)

    @property
    def schema_version(self) -> int:
        return int(self.connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0])

    def close(self) -> None:
        if self._owned_connection:
            self.connection.close()
        if self._supplemental_connection is not None:
            self._supplemental_connection.close()
            self._supplemental_connection = None

    def _has_table(self, table_name: str) -> bool:
        """Check optional catalog extensions without mutating a read-only DB."""
        row = self.connection.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
            (table_name,),
        ).fetchone()
        return row is not None

    def __enter__(self) -> "LocalDatabase":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def add_source_reference(
        self,
        *,
        kind: str,
        url: str | None = None,
        title: str | None = None,
        publisher: str | None = None,
        captured_at: datetime | str | None = None,
        owner_provided: bool = False,
        notes: str | None = None,
    ) -> int:
        if kind not in _SOURCE_KINDS:
            raise ValueError(f"unknown source kind: {kind!r}")
        cursor = self.connection.execute(
            """INSERT INTO source_references
               (kind, url, title, publisher, captured_at, owner_provided, notes, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (kind, url, title, publisher, _timestamp(captured_at, "captured_at") if captured_at else None,
             int(owner_provided), notes, _now()),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def add_provenance(
        self,
        *,
        entity_type: str,
        entity_id: int,
        verification_status: str,
        source_reference_id: int | None = None,
        evidence_note: str | None = None,
        observed_at: datetime | str | None = None,
        source_record_key: str | None = None,
        effective_from: datetime | str | None = None,
        effective_to: datetime | str | None = None,
    ) -> int:
        cursor = self.connection.execute(
            """INSERT INTO provenance
               (entity_type, entity_id, source_reference_id, verification_status,
                evidence_note, observed_at, source_record_key, effective_from, effective_to, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (entity_type, entity_id, source_reference_id, _status(verification_status), evidence_note,
             _timestamp(observed_at, "observed_at") if observed_at else None, source_record_key,
             _timestamp(effective_from, "effective_from") if effective_from else None,
             _timestamp(effective_to, "effective_to") if effective_to else None, _now()),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def add_visual_evidence(
        self, catch_entity_id: int, *, evidence_type: str = "icon", evidence_key: str | None = None,
        evidence_hash: str | None = None, evidence: Any = None, locale: str | None = None,
        verification_status: str = "inferred", source_reference_id: int | None = None,
        effective_at: datetime | str | None = None,
    ) -> int:
        """Store explicit visual evidence without interpreting pixels."""
        existing = self.connection.execute(
            """SELECT id FROM visual_evidence
               WHERE catch_entity_id=? AND evidence_type=?
                 AND evidence_key IS ? AND evidence_hash IS ?""",
            (catch_entity_id, evidence_type, evidence_key, evidence_hash),
        ).fetchone()
        if existing is not None:
            self.connection.execute(
                """UPDATE visual_evidence SET
                     evidence_json=COALESCE(?, evidence_json),
                     locale=COALESCE(?, locale),
                     verification_status=?,
                     source_reference_id=COALESCE(?, source_reference_id),
                     effective_at=COALESCE(?, effective_at)
                   WHERE id=?""",
                (_json(evidence), locale, _status(verification_status), source_reference_id,
                 _timestamp(effective_at, "effective_at") if effective_at else None, int(existing[0])),
            )
            self.connection.commit()
            return int(existing[0])
        self.connection.execute(
            """INSERT INTO visual_evidence
               (catch_entity_id, evidence_type, evidence_key, evidence_hash, evidence_json, locale,
                verification_status, source_reference_id, effective_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(catch_entity_id, evidence_type, evidence_key, evidence_hash) DO UPDATE SET
                 evidence_json=COALESCE(excluded.evidence_json, visual_evidence.evidence_json),
                 locale=COALESCE(excluded.locale, visual_evidence.locale),
                 verification_status=excluded.verification_status,
                 source_reference_id=COALESCE(excluded.source_reference_id, visual_evidence.source_reference_id),
                 effective_at=COALESCE(excluded.effective_at, visual_evidence.effective_at)""",
            (catch_entity_id, _required_text(evidence_type, "evidence_type"), evidence_key, evidence_hash,
             _json(evidence), locale, _status(verification_status), source_reference_id,
             _timestamp(effective_at, "effective_at") if effective_at else None),
        )
        self.connection.commit()
        row = self.connection.execute(
            """SELECT id FROM visual_evidence
               WHERE catch_entity_id=? AND evidence_type=? AND evidence_key IS ? AND evidence_hash IS ?""",
            (catch_entity_id, evidence_type, evidence_key, evidence_hash),
        ).fetchone()
        return int(row[0])

    def ensure_observer(self, name: str, *, provider: str | None = None, metadata: Any = None) -> int:
        name = _required_text(name, "observer name")
        self.connection.execute(
            """INSERT INTO observers(name, provider, metadata_json, created_at)
               VALUES (?, ?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET provider=COALESCE(excluded.provider, observers.provider),
               metadata_json=COALESCE(excluded.metadata_json, observers.metadata_json)""",
            (name, provider, _json(metadata), _now()),
        )
        self.connection.commit()
        return int(self.connection.execute("SELECT id FROM observers WHERE name = ?", (name,)).fetchone()[0])

    def add_fish(self, name: str, **fields: Any) -> int:
        name = _required_text(name, "fish name")
        status = _status(fields.get("verification_status"))
        values = (
            name, fields.get("habitat"), fields.get("server_time_start"), fields.get("server_time_end"),
            fields.get("weather"), fields.get("rarity"), fields.get("sell_value"), fields.get("buy_value"),
            fields.get("currency"), int(fields.get("active", True)), status, fields.get("source_reference_id"),
            fields.get("notes"), _now(), _now(),
        )
        self.connection.execute(
            """INSERT INTO fish(canonical_name, habitat, server_time_start, server_time_end, weather, rarity,
               sell_value, buy_value, currency, active, verification_status, source_reference_id, notes,
               created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(canonical_name) DO UPDATE SET habitat=COALESCE(excluded.habitat, fish.habitat),
               server_time_start=COALESCE(excluded.server_time_start, fish.server_time_start),
               server_time_end=COALESCE(excluded.server_time_end, fish.server_time_end),
               weather=COALESCE(excluded.weather, fish.weather), rarity=COALESCE(excluded.rarity, fish.rarity),
               sell_value=COALESCE(excluded.sell_value, fish.sell_value), buy_value=COALESCE(excluded.buy_value, fish.buy_value),
               currency=COALESCE(excluded.currency, fish.currency), active=excluded.active,
               verification_status=excluded.verification_status,
               source_reference_id=COALESCE(excluded.source_reference_id, fish.source_reference_id),
               notes=COALESCE(excluded.notes, fish.notes), updated_at=excluded.updated_at""",
            values,
        )
        self.connection.commit()
        fish_id = int(self.connection.execute("SELECT id FROM fish WHERE canonical_name = ?", (name,)).fetchone()[0])
        self.connection.execute(
            "UPDATE fish SET rank=COALESCE(?, rank), type=COALESCE(?, type), icon_key=COALESCE(?, icon_key), icon_hash=COALESCE(?, icon_hash) WHERE id=?",
            (fields.get("rank"), fields.get("type"), fields.get("icon_key"), fields.get("icon_hash"), fish_id),
        )
        self.connection.execute(
            """INSERT INTO catch_entities(canonical_id, canonical_name, category, rank, type, icon_key, icon_hash,
               habitat, server_time_start, server_time_end, weather, rarity, sell_value, buy_value, currency, active,
               verification_status, source_reference_id, notes, created_at, updated_at)
               SELECT 'fish:' || lower(replace(canonical_name, ' ', '-')), canonical_name, 'fish', rank, type, icon_key, icon_hash,
               habitat, server_time_start, server_time_end, weather, rarity, sell_value, buy_value, currency, active, verification_status,
               source_reference_id, notes, created_at, updated_at FROM fish WHERE id=?
               ON CONFLICT(canonical_name) DO UPDATE SET habitat=excluded.habitat, server_time_start=excluded.server_time_start,
               canonical_id=excluded.canonical_id,
               rank=excluded.rank, type=excluded.type, icon_key=excluded.icon_key, icon_hash=excluded.icon_hash,
               server_time_end=excluded.server_time_end, weather=excluded.weather, rarity=excluded.rarity,
               sell_value=excluded.sell_value, buy_value=excluded.buy_value, currency=excluded.currency,
               active=excluded.active, verification_status=excluded.verification_status,
               source_reference_id=COALESCE(excluded.source_reference_id, catch_entities.source_reference_id),
               notes=COALESCE(excluded.notes, catch_entities.notes), updated_at=excluded.updated_at""",
            (fish_id,),
        )
        self.connection.execute(
            """UPDATE fish SET entity_kind=COALESCE(?, entity_kind), source_numeric_id=COALESCE(?, source_numeric_id),
               scientific_name=COALESCE(?, scientific_name), special_variant=COALESCE(?, special_variant),
               time_reference=COALESCE(?, time_reference), season=COALESCE(?, season), region=COALESCE(?, region), aquarium_data_json=COALESCE(?, aquarium_data_json),
               source_payload_json=COALESCE(?, source_payload_json), effective_from=COALESCE(?, effective_from),
               effective_to=COALESCE(?, effective_to) WHERE id=?""",
            (fields.get("entity_kind"), fields.get("source_numeric_id"), fields.get("scientific_name"),
             fields.get("special_variant"), fields.get("time_reference"), fields.get("season"), fields.get("region"),
             _json(fields.get("aquarium_data")) if fields.get("aquarium_data") is not None else fields.get("aquarium_data_json"),
             _json(fields.get("source_payload")) if fields.get("source_payload") is not None else fields.get("source_payload_json"),
             fields.get("effective_from"), fields.get("effective_to"), fish_id),
        )
        self.connection.execute(
            """UPDATE catch_entities SET
                 canonical_id=COALESCE(?, canonical_id),
                 entity_kind=COALESCE((SELECT entity_kind FROM fish WHERE id=?), entity_kind),
                 source_numeric_id=COALESCE((SELECT source_numeric_id FROM fish WHERE id=?), source_numeric_id),
                 scientific_name=COALESCE((SELECT scientific_name FROM fish WHERE id=?), scientific_name),
                 special_variant=COALESCE((SELECT special_variant FROM fish WHERE id=?), special_variant),
                 time_reference=COALESCE((SELECT time_reference FROM fish WHERE id=?), time_reference),
                 season=COALESCE((SELECT season FROM fish WHERE id=?), season),
                 region=COALESCE((SELECT region FROM fish WHERE id=?), region),
                 aquarium_data_json=COALESCE((SELECT aquarium_data_json FROM fish WHERE id=?), aquarium_data_json),
                 source_payload_json=COALESCE((SELECT source_payload_json FROM fish WHERE id=?), source_payload_json),
                 effective_from=COALESCE((SELECT effective_from FROM fish WHERE id=?), effective_from),
                 effective_to=COALESCE((SELECT effective_to FROM fish WHERE id=?), effective_to)
               WHERE canonical_name=?""",
            (fields.get("canonical_id"), fish_id, fish_id, fish_id, fish_id, fish_id, fish_id,
             fish_id, fish_id, fish_id, fish_id, fish_id, name),
        )
        self.connection.commit()
        return fish_id

    def add_catch_entity(self, name: str, *, category: str = "fish", **fields: Any) -> int:
        """Add a non-insect aquatic/shore catch entity with nullable game values."""
        name = _required_text(name, "catch entity name")
        if category not in CHANGE_CATEGORIES:
            raise ValueError("category must be an aquatic or shore catch category")
        values = (
            fields.get("canonical_id") or canonical_id_for(name, category), name, category, fields.get("rank"), fields.get("type"),
            fields.get("icon_key"), fields.get("icon_hash"), fields.get("habitat"), fields.get("server_time_start"), fields.get("server_time_end"),
            fields.get("weather"), fields.get("rarity"), fields.get("sell_value"), fields.get("buy_value"),
            fields.get("currency"), int(fields.get("active", True)), _status(fields.get("verification_status")),
            fields.get("source_reference_id"), fields.get("notes"), _now(), _now(),
        )
        self.connection.execute(
            """INSERT INTO catch_entities(canonical_id, canonical_name, category, rank, type, icon_key, icon_hash,
               habitat, server_time_start, server_time_end, weather, rarity, sell_value, buy_value, currency, active,
               verification_status, source_reference_id, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(canonical_name) DO UPDATE SET category=excluded.category,
               canonical_id=excluded.canonical_id, rank=COALESCE(excluded.rank, catch_entities.rank), type=COALESCE(excluded.type, catch_entities.type),
               icon_key=COALESCE(excluded.icon_key, catch_entities.icon_key), icon_hash=COALESCE(excluded.icon_hash, catch_entities.icon_hash),
               habitat=COALESCE(excluded.habitat, catch_entities.habitat), server_time_start=COALESCE(excluded.server_time_start, catch_entities.server_time_start),
               server_time_end=COALESCE(excluded.server_time_end, catch_entities.server_time_end), weather=COALESCE(excluded.weather, catch_entities.weather),
               rarity=COALESCE(excluded.rarity, catch_entities.rarity), sell_value=COALESCE(excluded.sell_value, catch_entities.sell_value),
               buy_value=COALESCE(excluded.buy_value, catch_entities.buy_value), currency=COALESCE(excluded.currency, catch_entities.currency),
               active=excluded.active, verification_status=excluded.verification_status,
               source_reference_id=COALESCE(excluded.source_reference_id, catch_entities.source_reference_id),
               notes=COALESCE(excluded.notes, catch_entities.notes), updated_at=excluded.updated_at""", values)
        self.connection.execute(
            """UPDATE catch_entities SET entity_kind=COALESCE(?, entity_kind), source_numeric_id=COALESCE(?, source_numeric_id),
               scientific_name=COALESCE(?, scientific_name), special_variant=COALESCE(?, special_variant),
               time_reference=COALESCE(?, time_reference), season=COALESCE(?, season), region=COALESCE(?, region), aquarium_data_json=COALESCE(?, aquarium_data_json),
               source_payload_json=COALESCE(?, source_payload_json), effective_from=COALESCE(?, effective_from),
               effective_to=COALESCE(?, effective_to) WHERE canonical_name=?""",
            (fields.get("entity_kind"), fields.get("source_numeric_id"), fields.get("scientific_name"),
             fields.get("special_variant"), fields.get("time_reference"), fields.get("season"), fields.get("region"),
             _json(fields.get("aquarium_data")) if fields.get("aquarium_data") is not None else fields.get("aquarium_data_json"),
             _json(fields.get("source_payload")) if fields.get("source_payload") is not None else fields.get("source_payload_json"),
             fields.get("effective_from"), fields.get("effective_to"), name),
        )
        self._add_catalog_attributes("catch_entities", "canonical_name", name, fields)
        self.connection.commit()
        return int(self.connection.execute("SELECT id FROM catch_entities WHERE canonical_name=?", (name,)).fetchone()[0])

    def add_catalog_entity(self, name: str, *, domain: str, entity_kind: str | None = None,
                           category: str | None = None, **fields: Any) -> int:
        """Upsert a domain-neutral owner record without making it catchable.

        This is the extension point for supplied insect/tree/flower/etc.
        catalogs.  The catch-specific projection is intentionally untouched,
        so OCR/overlay code cannot accidentally treat a non-catch row as a
        fish result.
        """
        name = _required_text(name, "catalog entity name")
        domain = _required_text(domain, "catalog domain").casefold()
        entity_kind = _required_text(entity_kind or domain, "entity_kind").casefold()
        canonical_id = fields.get("canonical_id") or canonical_id_for(name, domain)
        values = (
            canonical_id, name, domain, entity_kind, category, fields.get("rank"), fields.get("type"),
            fields.get("icon_key"), fields.get("icon_hash"), fields.get("habitat"), fields.get("server_time_start"),
            fields.get("server_time_end"), fields.get("weather"), fields.get("season"), fields.get("rarity"),
            fields.get("sell_value"), fields.get("buy_value"), fields.get("currency"), fields.get("region"),
            fields.get("scientific_name"), fields.get("special_variant"), fields.get("time_reference"),
            _json(fields.get("aquarium_data")) if fields.get("aquarium_data") is not None else fields.get("aquarium_data_json"),
            fields.get("source_numeric_id"),
            _json(fields.get("source_payload")) if fields.get("source_payload") is not None else fields.get("source_payload_json"),
            fields.get("effective_from"), fields.get("effective_to"), int(fields.get("active", True)),
            _status(fields.get("verification_status")), fields.get("source_reference_id"), fields.get("notes"), _now(), _now(),
        )
        self.connection.execute(
            """INSERT INTO catalog_entities(
               canonical_id, canonical_name, domain, entity_kind, category, rank, type, icon_key, icon_hash,
               habitat, server_time_start, server_time_end, weather, season, rarity, sell_value, buy_value,
               currency, region, scientific_name, special_variant, time_reference, aquarium_data_json,
               source_numeric_id, source_payload_json, effective_from, effective_to, active, verification_status,
               source_reference_id, notes, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(canonical_id) DO UPDATE SET
                 canonical_name=excluded.canonical_name, domain=excluded.domain, entity_kind=excluded.entity_kind,
                 category=COALESCE(excluded.category, catalog_entities.category), rank=COALESCE(excluded.rank, catalog_entities.rank),
                 type=COALESCE(excluded.type, catalog_entities.type), icon_key=COALESCE(excluded.icon_key, catalog_entities.icon_key),
                 icon_hash=COALESCE(excluded.icon_hash, catalog_entities.icon_hash), habitat=COALESCE(excluded.habitat, catalog_entities.habitat),
                 server_time_start=COALESCE(excluded.server_time_start, catalog_entities.server_time_start),
                 server_time_end=COALESCE(excluded.server_time_end, catalog_entities.server_time_end),
                 weather=COALESCE(excluded.weather, catalog_entities.weather), season=COALESCE(excluded.season, catalog_entities.season),
                 rarity=COALESCE(excluded.rarity, catalog_entities.rarity), sell_value=COALESCE(excluded.sell_value, catalog_entities.sell_value),
                 buy_value=COALESCE(excluded.buy_value, catalog_entities.buy_value), currency=COALESCE(excluded.currency, catalog_entities.currency),
                 region=COALESCE(excluded.region, catalog_entities.region), scientific_name=COALESCE(excluded.scientific_name, catalog_entities.scientific_name),
                 special_variant=COALESCE(excluded.special_variant, catalog_entities.special_variant),
                 time_reference=COALESCE(excluded.time_reference, catalog_entities.time_reference),
                 aquarium_data_json=COALESCE(excluded.aquarium_data_json, catalog_entities.aquarium_data_json),
                 source_numeric_id=COALESCE(excluded.source_numeric_id, catalog_entities.source_numeric_id),
                 source_payload_json=COALESCE(excluded.source_payload_json, catalog_entities.source_payload_json),
                 effective_from=COALESCE(excluded.effective_from, catalog_entities.effective_from),
                 effective_to=COALESCE(excluded.effective_to, catalog_entities.effective_to), active=excluded.active,
                 verification_status=excluded.verification_status,
                 source_reference_id=COALESCE(excluded.source_reference_id, catalog_entities.source_reference_id),
                 notes=COALESCE(excluded.notes, catalog_entities.notes), updated_at=excluded.updated_at""",
            values,
        )
        self._add_catalog_attributes("catalog_entities", "canonical_id", canonical_id, fields)
        self.connection.commit()
        return int(self.connection.execute("SELECT id FROM catalog_entities WHERE canonical_id=?", (canonical_id,)).fetchone()[0])

    def _add_catalog_attributes(self, table: str, key: str, identity: str, fields: dict) -> None:
        supplied = {field: fields[field] for field in
                    ("game_item_id", "appearance_place", "quality_label", "tier_color", "item_color")
                    if fields.get(field) is not None}
        if supplied:
            assignments = ", ".join(f"{field}=?" for field in supplied)
            self.connection.execute(f"UPDATE {table} SET {assignments} WHERE {key}=?",
                                    (*supplied.values(), identity))

    def catalog_entities(self, *, domain: str | None = None, entity_kind: str | None = None,
                         category: str | None = None, active_only: bool = True,
                         query: str | None = None, limit: int | None = None,
                         normalized: bool = False, offset: int = 0) -> list[dict[str, Any]]:
        """Query all owner-supplied domains, including alias matches."""
        if offset < 0:
            raise ValueError("offset must be non-negative")
        sql = "SELECT DISTINCT e.* FROM catalog_entities e"
        params: list[Any] = []
        if query:
            sql += " LEFT JOIN catalog_entity_aliases a ON a.catalog_entity_id=e.id"
        clauses: list[str] = []
        if active_only:
            clauses.append("e.active=1")
        if domain:
            clauses.append("e.domain=?"); params.append(domain.casefold())
        if entity_kind:
            clauses.append("e.entity_kind=?"); params.append(entity_kind.casefold())
        if category:
            clauses.append("e.category=?"); params.append(category.casefold())
        if query:
            clauses.append("(instr(catalog_text_key(e.canonical_name), ?) > 0 OR "
                           "instr(catalog_text_key(a.alias), ?) > 0)")
            params.extend((text_key(query), text_key(query)))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY e.domain, e.canonical_name"
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must be non-negative")
            sql += " LIMIT ?"; params.append(limit)
            if offset:
                sql += " OFFSET ?"; params.append(offset)
        elif offset:
            sql += " LIMIT -1 OFFSET ?"; params.append(offset)
        rows = [dict(row) for row in self.connection.execute(sql, params)]
        if normalized:
            for row in rows:
                if row["domain"] in CREATURE_DOMAINS and row["active"]:
                    row["normalized"] = self.catalog_creature_facts(row)
        return rows

    def ambiguous_catalog_ids(self) -> frozenset[str]:
        """Reject conflicting active identities, allowing a mirrored catch row for the same ID."""
        connection = self.connection
        version = connection.total_changes, connection.execute("PRAGMA data_version").fetchone()[0]
        if getattr(self, "_identity_version", None) == version:
            return self._ambiguous_ids
        by_item = {}
        by_id = {}
        ambiguous = set()
        for table in ("catalog_entities", "catch_entities"):
            if not any(r[1] == "game_item_id" for r in connection.execute(f"PRAGMA table_info({table})")):
                continue
            for cid, item in connection.execute(
                f"SELECT canonical_id,game_item_id FROM {table} WHERE active=1 AND game_item_id IS NOT NULL"
            ):
                previous = by_item.setdefault(item, cid)
                if previous != cid:
                    ambiguous.update((previous, cid))
                if by_id.setdefault(cid, item) != item:
                    ambiguous.add(cid)
        if self._has_table("catalog_conflicts"):
            ambiguous.update(row[0] for row in connection.execute(
                """SELECT canonical_id FROM catalog_conflicts WHERE resolution='unresolved'
                   AND field_name IN ('canonical_id','canonical_name','game_item_id','domain')"""
            ))
        self._ambiguous_ids = frozenset(ambiguous)
        self._identity_version = version
        return self._ambiguous_ids

    def _unresolved_conflicts(self, canonical_id: str) -> list[sqlite3.Row]:
        if not self._has_table("catalog_conflicts"):
            return []
        return self.connection.execute(
            "SELECT * FROM catalog_conflicts WHERE canonical_id=? AND resolution='unresolved' ORDER BY id",
            (canonical_id,),
        ).fetchall()

    def catalog_disputed_fields(self, canonical_id: str) -> frozenset[str]:
        return frozenset(row["field_name"] for row in self._unresolved_conflicts(canonical_id))

    def catalog_creature_facts(self, row: dict[str, Any]) -> dict[str, Any]:
        """Normalize a canonical creature row without replacing raw fields."""
        conflicts = self._unresolved_conflicts(row["canonical_id"])
        disputes = {conflict["field_name"] for conflict in conflicts}
        trusted = (row["verification_status"] in {"verified", "observed", "community"}
                   and row.get("source_reference_id") is not None
                   and row["canonical_id"] not in self.ambiguous_catalog_ids())
        facts = {field: term_label(field, row.get(field)) if trusted and field not in disputes else None
                 for field in ("habitat", "appearance_place", *CONDITION_FIELDS)}
        if disputes & {"server_time_start", "server_time_end"}:
            facts["time_reference"] = None
        quality_fields = {"rarity", "quality_label", "tier_color", "rarity_color"}
        tier = creature_tier(row.get("rarity"))
        if not trusted or disputes & quality_fields:
            tier = None
        if tier:
            supplied = (row.get("quality_label"), row.get("tier_color"))
            if any(value is not None and text_key(value) != text_key(expected)
                   for value, expected in zip(supplied, CREATURE_TIERS[tier])):
                tier = None
        facts["quality_state"] = "known" if tier else "unresolved"
        facts["rarity"] = tier
        zone = self._creature_zone(row) if trusted and "region" not in disputes else None
        facts["zones"] = [zone["zone_code"]] if zone else []
        facts["exclusive_zones"] = [zone["zone_name_vi"]] if zone and zone["exclusive"] else []
        facts["disputed_fields"] = sorted(disputes)
        reasons: dict[str, list[str]] = {}
        for conflict in conflicts:
            if reason := dict(conflict).get("resolution_reason"):
                reasons.setdefault(conflict["field_name"], []).append(reason)
        facts["dispute_reasons"] = reasons
        return facts

    def _creature_zone(self, row: dict[str, Any]) -> dict[str, Any] | None:
        code = creature_zone_code(row.get("region"))
        if code is None:
            return None
        for zone in self.catalog_entity_availability(canonical_id=row["canonical_id"], zone_code=code):
            key = zone["source_record_key"]
            if (zone["verification_status"] in {"verified", "observed", "community"}
                and zone["source_url"] and key and not key.startswith("zone-normalization:orphan-catch:")):
                return zone
        if self._supplemental_connection is None:
            return None
        match = self._supplemental_connection.execute(
            """SELECT a.zone_code,a.exclusive,z.zone_name_vi FROM catalog_entity_availability a
               JOIN catalog_entities e ON e.id=a.catalog_entity_id
               JOIN catalog_zones z ON z.zone_code=a.zone_code
               WHERE e.active=1 AND a.zone_code=? AND e.canonical_id=? AND e.domain=?
                 AND (? IS NULL OR e.game_item_id=?)
                 AND a.verification_status IN ('verified','observed','community')
                 AND a.source_url IS NOT NULL AND a.source_record_key IS NOT NULL
                 AND a.source_record_key NOT LIKE 'zone-normalization:orphan-catch:%'""",
            (code, row["canonical_id"], row["domain"], row.get("game_item_id"), row.get("game_item_id")),
        ).fetchone()
        return dict(match) if match else None

    def catalog_inventory(self) -> list[dict[str, Any]]:
        """Return deterministic owner-data counts by domain and kind."""
        rows = [dict(row) for row in self.connection.execute(
            """SELECT domain, entity_kind, COUNT(*) AS count
               FROM catalog_entities GROUP BY domain, entity_kind ORDER BY domain, entity_kind"""
        )]
        for table, domain, kind in (("foods", "foods", "food"), ("recipes", "recipes", "recipe")):
            count = int(self.connection.execute(
                f"""SELECT COUNT(*) FROM {table} AS legacy
                    WHERE NOT EXISTS (
                        SELECT 1 FROM catalog_entities AS catalog
                        WHERE catalog.domain=? AND catalog.canonical_name=legacy.canonical_name
                    )""", (domain,)
            ).fetchone()[0])
            if count:
                rows.append({"domain": domain, "entity_kind": kind, "count": count})
        return sorted(rows, key=lambda row: (row["domain"], row["entity_kind"]))

    def catalog_zones(self, *, zone_code: str | None = None,
                      seasonal_only: bool = False) -> list[dict[str, Any]]:
        """Return normalized zone metadata for read-only consumers."""
        clauses: list[str] = []
        params: list[Any] = []
        if zone_code:
            clauses.append("zone_code=?")
            params.append(zone_code.upper())
        if seasonal_only:
            clauses.append("seasonal=1")
        sql = "SELECT * FROM catalog_zones"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY zone_code"
        return [dict(row) for row in self.connection.execute(sql, params)]

    def catalog_entity_availability(self, *, canonical_id: str | None = None,
                                    zone_code: str | None = None,
                                    domain: str | None = None) -> list[dict[str, Any]]:
        """Return provenance-backed zone/condition rows for activity display."""
        if not self._has_table("catalog_entity_availability"):
            supplemental = self._supplemental_connection
            if supplemental is None:
                return []
            clauses = ["e.active=1"]
            params = []
            if canonical_id:
                clauses.append("e.canonical_id=?")
                params.append(canonical_id)
            if zone_code:
                clauses.append("a.zone_code=?")
                params.append(zone_code.upper())
            if domain:
                clauses.append("e.domain=?")
                params.append(domain.casefold())
            sql = """SELECT a.*, e.canonical_id, e.canonical_name, e.domain,
                            z.zone_name_vi, z.zone_kind, z.seasonal AS zone_seasonal
                       FROM catalog_entity_availability a
                       JOIN catalog_entities e ON e.id=a.catalog_entity_id
                       JOIN catalog_zones z ON z.zone_code=a.zone_code
                      WHERE """ + " AND ".join(clauses) + " ORDER BY e.domain, e.canonical_name, a.zone_code"
            return [dict(row) for row in supplemental.execute(sql, params)]
        clauses: list[str] = ["e.active=1"]
        params: list[Any] = []
        if canonical_id:
            clauses.append("e.canonical_id=?")
            params.append(canonical_id)
        if zone_code:
            clauses.append("a.zone_code=?")
            params.append(zone_code.upper())
        if domain:
            clauses.append("e.domain=?")
            params.append(domain.casefold())
        sql = """SELECT a.*, e.canonical_id, e.canonical_name, e.domain,
                        z.zone_name_vi, z.zone_kind, z.seasonal AS zone_seasonal
                   FROM catalog_entity_availability a
                   JOIN catalog_entities e ON e.id=a.catalog_entity_id
                   JOIN catalog_zones z ON z.zone_code=a.zone_code
                  WHERE """ + " AND ".join(clauses) + " ORDER BY e.domain, e.canonical_name, a.zone_code"
        return [dict(row) for row in self.connection.execute(sql, params)]

    def catalog_quality_tiers(self) -> list[dict[str, Any]]:
        """Return the normalized display taxonomy without inventing entity facts."""
        if not self._has_table("catalog_quality_tiers"):
            if self._supplemental_connection is None:
                return []
            return [dict(row) for row in self._supplemental_connection.execute(
                "SELECT * FROM catalog_quality_tiers ORDER BY sort_order"
            )]
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM catalog_quality_tiers ORDER BY sort_order"
        )]

    def catalog_entity_quality(self, *, canonical_id: str) -> dict[str, Any] | None:
        """Return rarity plus the exclusive-zone projection for one active entity."""
        if not self._has_table("catalog_entity_availability"):
            row = self.connection.execute(
                "SELECT canonical_id, rarity, special_variant, 0 AS exclusive_state "
                "FROM catalog_entities WHERE canonical_id=? AND active=1",
                (canonical_id,),
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            supplemental = self._supplemental_connection
            if supplemental is not None:
                matching = supplemental.execute(
                    """SELECT 1 FROM catalog_entity_availability a
                       JOIN catalog_entities e ON e.id=a.catalog_entity_id
                      WHERE e.canonical_id=? AND a.exclusive=1 LIMIT 1""",
                    (canonical_id,),
                ).fetchone()
                result["exclusive_state"] = 1 if matching is not None else 0
            return result
        row = self.connection.execute(
            """SELECT e.canonical_id, e.rarity, e.special_variant,
                      CASE WHEN EXISTS (
                          SELECT 1 FROM catalog_entity_availability a
                          WHERE a.catalog_entity_id=e.id AND a.exclusive=1
                      ) THEN 1 ELSE 0 END AS exclusive_state
                 FROM catalog_entities e
                WHERE e.canonical_id=? AND e.active=1""",
            (canonical_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def mark_catalog_gap(self, domain: str, reason: str, *, status: str = "not_supplied",
                         source_reference_id: int | None = None) -> None:
        domain = _required_text(domain, "domain").casefold()
        reason = _required_text(reason, "reason")
        if status not in {"not_supplied", "partial", "supplied"}:
            raise ValueError("status must be not_supplied, partial, or supplied")
        self.connection.execute(
            """INSERT INTO catalog_gaps(domain, status, reason, source_reference_id, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(domain) DO UPDATE SET status=excluded.status, reason=excluded.reason,
               source_reference_id=COALESCE(excluded.source_reference_id, catalog_gaps.source_reference_id),
               updated_at=excluded.updated_at""",
            (domain, status, reason, source_reference_id, _now()),
        )
        self.connection.commit()

    def catalog_gaps(self) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute("SELECT * FROM catalog_gaps ORDER BY domain")]

    def add_alias(
        self, entity_type: str, entity_id: int, alias: str, *, locale: str | None = None,
        is_primary: bool = False, verification_status: str = "inferred", source_reference_id: int | None = None,
    ) -> int:
        if entity_type == "catch_entity":
            alias = _required_text(alias, "alias")
            existing = self.connection.execute(
                """SELECT id FROM catch_entity_aliases
                   WHERE catch_entity_id=? AND alias=? AND locale IS ?""",
                (entity_id, alias, locale),
            ).fetchone()
            if existing is not None:
                self.connection.execute(
                    """UPDATE catch_entity_aliases SET is_primary=?, verification_status=?,
                           source_reference_id=COALESCE(?, source_reference_id) WHERE id=?""",
                    (int(is_primary), _status(verification_status), source_reference_id, int(existing[0])),
                )
                self.connection.commit()
                return int(existing[0])
            self.connection.execute(
                """INSERT INTO catch_entity_aliases(catch_entity_id, alias, locale, is_primary, verification_status, source_reference_id)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(catch_entity_id, alias, locale) DO UPDATE SET is_primary=excluded.is_primary,
                   verification_status=excluded.verification_status,
                   source_reference_id=COALESCE(excluded.source_reference_id, catch_entity_aliases.source_reference_id)""",
                (entity_id, alias, locale, int(is_primary), _status(verification_status), source_reference_id),
            )
            self.connection.commit()
            return int(self.connection.execute(
                "SELECT id FROM catch_entity_aliases WHERE catch_entity_id=? AND alias=? AND locale IS ?",
                (entity_id, alias, locale),
            ).fetchone()[0])
        if entity_type not in {"fish", "food", "recipe"}:
            raise ValueError("entity_type must be fish, food, recipe, or catch_entity")
        alias = _required_text(alias, "alias")
        existing = self.connection.execute(
            """SELECT id FROM aliases
               WHERE entity_type=? AND entity_id=? AND alias=? AND locale IS ?""",
            (entity_type, entity_id, alias, locale),
        ).fetchone()
        if existing is not None:
            self.connection.execute(
                """UPDATE aliases SET is_primary=?, verification_status=?,
                       source_reference_id=COALESCE(?, source_reference_id) WHERE id=?""",
                (int(is_primary), _status(verification_status), source_reference_id, int(existing[0])),
            )
            self.connection.commit()
            return int(existing[0])
        cursor = self.connection.execute(
            """INSERT INTO aliases(entity_type, entity_id, alias, locale, is_primary, verification_status, source_reference_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(entity_type, entity_id, alias, locale) DO UPDATE SET is_primary=excluded.is_primary,
               verification_status=excluded.verification_status,
               source_reference_id=COALESCE(excluded.source_reference_id, aliases.source_reference_id)""",
            (entity_type, entity_id, alias, locale, int(is_primary), _status(verification_status), source_reference_id),
        )
        self.connection.commit()
        return int(self.connection.execute(
            "SELECT id FROM aliases WHERE entity_type=? AND entity_id=? AND alias=? AND locale IS ?",
            (entity_type, entity_id, alias, locale),
        ).fetchone()[0])

    def add_catalog_alias(self, catalog_entity_id: int, alias: str, *, locale: str | None = None,
                          is_primary: bool = False, verification_status: str = "inferred",
                          source_reference_id: int | None = None) -> int:
        alias = _required_text(alias, "alias")
        existing = self.connection.execute(
            "SELECT id FROM catalog_entity_aliases WHERE catalog_entity_id=? AND alias=? AND locale IS ?",
            (catalog_entity_id, alias, locale),
        ).fetchone()
        if existing is not None:
            self.connection.execute(
                """UPDATE catalog_entity_aliases SET is_primary=?, verification_status=?,
                   source_reference_id=COALESCE(?, source_reference_id) WHERE id=?""",
                (int(is_primary), _status(verification_status), source_reference_id, int(existing[0])),
            )
            self.connection.commit()
            return int(existing[0])
        cursor = self.connection.execute(
            """INSERT INTO catalog_entity_aliases(catalog_entity_id, alias, locale, is_primary, verification_status, source_reference_id)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (catalog_entity_id, alias, locale, int(is_primary), _status(verification_status), source_reference_id),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def localized_entity_name(self, canonical_id: str, locale: str = "vi") -> str | None:
        """Resolve a verified localized display name for ``canonical_id`` without modifying the catalog.

        Lookup order (read-only safe, zero fabrication):
        1. Requested ``locale`` in ``entity_i18n`` then ``catalog_entity_aliases``.
        2. Automatic English (``en``) fallback in ``entity_i18n`` then
           ``catalog_entity_aliases`` whenever a non-VI/non-EN locale lacks an entry
           (e.g. the 21 non-Gameta gather items).
        3. ``catalog_entities.canonical_name`` (never blank, never raw key).
        """
        cid = str(canonical_id or "").strip()
        if not cid:
            return None
        lang = str(locale or "vi").strip()
        lang_lower = lang.casefold()

        has_i18n = self._has_table("entity_i18n")
        i18n_cols = (
            {row[1] for row in self.connection.execute("PRAGMA table_info(entity_i18n)")}
            if has_i18n else set()
        )
        has_entities = self._has_table("catalog_entities")
        has_aliases = self._has_table("catalog_entity_aliases")
        entity_cols = (
            {row[1] for row in self.connection.execute("PRAGMA table_info(catalog_entities)")}
            if has_entities else set()
        )
        has_game_item_id = {"game_item_id", "active"} <= entity_cols

        candidate_cids: list[str] = [cid]
        if has_game_item_id:
            sib_row = self.connection.execute(
                """SELECT s.canonical_id
                   FROM catalog_entities e
                   JOIN catalog_entities s
                     ON s.game_item_id = e.game_item_id AND s.active = 1
                   WHERE e.canonical_id = ? AND e.game_item_id IS NOT NULL
                     AND s.canonical_id != e.canonical_id
                   ORDER BY s.id ASC
                   LIMIT 1""",
                (cid,),
            ).fetchone()
            if sib_row and sib_row[0]:
                candidate_cids.append(str(sib_row[0]).strip())

        def _lookup_exact(target_lang: str) -> str | None:
            for lookup_cid in candidate_cids:
                if has_i18n:
                    if {"entity_id", "lang", "name"} <= i18n_cols and has_entities:
                        row = self.connection.execute(
                            """SELECT i.name
                                 FROM entity_i18n i
                                 JOIN catalog_entities e ON e.id = i.entity_id
                                WHERE e.canonical_id=? AND lower(i.lang)=lower(?)
                                  AND i.name IS NOT NULL AND trim(i.name) != ''
                                LIMIT 1""",
                            (lookup_cid, target_lang),
                        ).fetchone()
                        if row and row[0]:
                            return str(row[0]).strip()
                    elif {"canonical_id", "locale", "display_name"} <= i18n_cols:
                        row = self.connection.execute(
                            """SELECT display_name FROM entity_i18n
                               WHERE canonical_id=? AND lower(locale)=lower(?)
                                 AND display_name IS NOT NULL AND trim(display_name) != ''
                               LIMIT 1""",
                            (lookup_cid, target_lang),
                        ).fetchone()
                        if row and row[0]:
                            return str(row[0]).strip()
                if has_entities and has_aliases:
                    row = self.connection.execute(
                        """SELECT a.alias
                           FROM catalog_entities e
                           JOIN catalog_entity_aliases a ON a.catalog_entity_id = e.id
                           WHERE e.canonical_id=? AND lower(a.locale)=lower(?)
                             AND a.alias IS NOT NULL AND trim(a.alias) != ''
                           ORDER BY a.is_primary DESC, a.id ASC
                           LIMIT 1""",
                        (lookup_cid, target_lang),
                    ).fetchone()
                    if row and row[0]:
                        return str(row[0]).strip()
            return None

        direct = _lookup_exact(lang)
        if direct:
            return direct
        if lang_lower not in ("vi", "en"):
            en_fallback = _lookup_exact("en")
            if en_fallback:
                return en_fallback
        if has_entities:
            fallback = self.connection.execute(
                "SELECT canonical_name FROM catalog_entities WHERE canonical_id=? LIMIT 1",
                (cid,),
            ).fetchone()
            if fallback and fallback[0]:
                return str(fallback[0]).strip()
        if lang_lower == "vi":
            en_last = _lookup_exact("en")
            if en_last:
                return en_last
        return None

    def add_catalog_visual_evidence(self, catalog_entity_id: int, *, evidence_type: str = "visual",
                                    evidence_key: str | None = None, evidence_hash: str | None = None,
                                    evidence: Any = None, locale: str | None = None,
                                    verification_status: str = "inferred", source_reference_id: int | None = None,
                                    effective_at: datetime | str | None = None) -> int:
        existing = self.connection.execute(
            """SELECT id FROM catalog_visual_evidence
               WHERE catalog_entity_id=? AND evidence_type=? AND evidence_key IS ? AND evidence_hash IS ?""",
            (catalog_entity_id, evidence_type, evidence_key, evidence_hash),
        ).fetchone()
        if existing:
            self.connection.execute(
                """UPDATE catalog_visual_evidence SET evidence_json=COALESCE(?, evidence_json),
                   locale=COALESCE(?, locale), verification_status=?, source_reference_id=COALESCE(?, source_reference_id),
                   effective_at=COALESCE(?, effective_at) WHERE id=?""",
                (_json(evidence), locale, _status(verification_status), source_reference_id,
                 _timestamp(effective_at, "effective_at") if effective_at else None, int(existing[0])),
            )
            self.connection.commit()
            return int(existing[0])
        cursor = self.connection.execute(
            """INSERT INTO catalog_visual_evidence(
               catalog_entity_id, evidence_type, evidence_key, evidence_hash, evidence_json, locale,
               verification_status, source_reference_id, effective_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (catalog_entity_id, _required_text(evidence_type, "evidence_type"), evidence_key, evidence_hash,
             _json(evidence), locale, _status(verification_status), source_reference_id,
             _timestamp(effective_at, "effective_at") if effective_at else None),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def add_food(self, name: str, **fields: Any) -> int:
        name = _required_text(name, "food name")
        values = (name, fields.get("stamina_restore"), fields.get("quantity"), fields.get("value"),
                  fields.get("currency"), int(fields.get("active", True)), _status(fields.get("verification_status")),
                  fields.get("source_reference_id"), fields.get("notes"), _now(), _now())
        self.connection.execute(
            """INSERT INTO foods(canonical_name, stamina_restore, quantity, value, currency, active,
               verification_status, source_reference_id, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(canonical_name) DO UPDATE SET stamina_restore=COALESCE(excluded.stamina_restore, foods.stamina_restore),
               quantity=COALESCE(excluded.quantity, foods.quantity), value=COALESCE(excluded.value, foods.value),
               currency=COALESCE(excluded.currency, foods.currency), active=excluded.active,
               verification_status=excluded.verification_status,
               source_reference_id=COALESCE(excluded.source_reference_id, foods.source_reference_id),
               notes=COALESCE(excluded.notes, foods.notes), updated_at=excluded.updated_at""", values)
        self.connection.commit()
        return int(self.connection.execute("SELECT id FROM foods WHERE canonical_name = ?", (name,)).fetchone()[0])

    def add_recipe(self, name: str, *, output_food_id: int | None = None, output_quantity: float | None = None,
                   ingredients: Iterable[Mapping[str, Any]] = (), **fields: Any) -> int:
        name = _required_text(name, "recipe name")
        self.connection.execute(
            """INSERT INTO recipes(canonical_name, output_food_id, output_quantity, active, verification_status,
               source_reference_id, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(canonical_name) DO UPDATE SET output_food_id=COALESCE(excluded.output_food_id, recipes.output_food_id),
               output_quantity=COALESCE(excluded.output_quantity, recipes.output_quantity), active=excluded.active,
               verification_status=excluded.verification_status, source_reference_id=COALESCE(excluded.source_reference_id, recipes.source_reference_id),
               notes=COALESCE(excluded.notes, recipes.notes), updated_at=excluded.updated_at""",
            (name, output_food_id, output_quantity, int(fields.get("active", True)), _status(fields.get("verification_status")),
             fields.get("source_reference_id"), fields.get("notes"), _now(), _now()),
        )
        recipe_id = int(self.connection.execute("SELECT id FROM recipes WHERE canonical_name = ?", (name,)).fetchone()[0])
        for ingredient in ingredients:
            ingredient_name = _required_text(ingredient.get("ingredient_name") or ingredient.get("name"), "ingredient_name")
            self.connection.execute(
                """INSERT INTO recipe_ingredients(recipe_id, food_id, ingredient_name, quantity) VALUES (?, ?, ?, ?)
                   ON CONFLICT(recipe_id, ingredient_name) DO UPDATE SET food_id=excluded.food_id, quantity=excluded.quantity""",
                (recipe_id, ingredient.get("food_id"), ingredient_name, ingredient.get("quantity")),
            )
        self.connection.commit()
        return recipe_id

    def add_stamina_effect(self, *, effect_type: str, food_id: int | None = None, recipe_id: int | None = None,
                           stamina_delta: float | None = None, duration_seconds: float | None = None,
                           verification_status: str = "inferred", source_reference_id: int | None = None,
                           notes: str | None = None) -> int:
        if not food_id and not recipe_id:
            raise ValueError("food_id or recipe_id is required")
        if effect_type not in {"restore", "cost", "modifier", "unknown"}:
            raise ValueError("invalid stamina effect type")
        cursor = self.connection.execute(
            """INSERT INTO stamina_effects(food_id, recipe_id, effect_type, stamina_delta, duration_seconds,
               verification_status, source_reference_id, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (food_id, recipe_id, effect_type, stamina_delta, duration_seconds, _status(verification_status), source_reference_id, notes),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def start_session(self, started_at: datetime | str, *, observer_id: int | None = None, notes: str | None = None) -> int:
        started_text = _timestamp(started_at, "started_at")
        cursor = self.connection.execute(
            "INSERT INTO fishing_sessions(observer_id, started_at, notes) VALUES (?, ?, ?)",
            (observer_id, started_text, notes),
        )
        session_id = int(cursor.lastrowid)
        self.record_activity_event(session_id, "session_start", occurred_at=started_text, verification_status="observed")
        return session_id

    def _session_bounds(self, session_id: int) -> sqlite3.Row:
        row = self.connection.execute(
            "SELECT started_at, ended_at FROM fishing_sessions WHERE id=?", (session_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown fishing session: {session_id}")
        return row

    def _assert_session_open(self, session_id: int, occurred_at: str) -> None:
        row = self._session_bounds(session_id)
        if row["ended_at"] is not None:
            raise ValueError("cannot record an event after session is closed")
        if occurred_at < row["started_at"]:
            raise ValueError("event timestamp cannot precede session start")

    def record_activity_event(self, session_id: int, event_type: str, *, occurred_at: datetime | str,
                              category: str | None = None, confidence: float | None = None,
                              payload: Any = None, verification_status: str = "observed",
                              ownership: str = "unknown", ownership_evidence: str | None = None) -> int:
        if event_type not in ACTIVITY_EVENT_TYPES:
            raise ValueError(f"unknown activity event type: {event_type!r}")
        if category == "insect" and event_type != "insect_catch":
            raise ValueError("insect category is reserved for the future insect_catch event")
        occurred_text = _timestamp(occurred_at, "occurred_at")
        self._assert_session_open(session_id, occurred_text)
        if confidence is not None and not 0.0 <= float(confidence) <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        if ownership == "local_player" and not (ownership_evidence or "").strip():
            raise ValueError("local activity requires ownership evidence")
        with self.connection:
            cursor = self.connection.execute(
                """INSERT INTO activity_events(session_id, event_type, category, occurred_at, confidence,
                   payload_json, verification_status, ownership, ownership_evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, event_type, category, occurred_text, confidence, _json(payload), _status(verification_status),
                 ownership, ownership_evidence),
            )
        return int(cursor.lastrowid)

    def record_catch_panel_event(self, session_id: int | None, event: Any, *, raw_observation: Any = None) -> int:
        """Persist every panel status and its raw evidence without merging conflicts."""
        status = str(getattr(event, "observation_status", ""))
        allowed = {"recognized", "unreadable_panel", "low_confidence", "catalog_mismatch", "not_observed"}
        if status not in allowed:
            raise ValueError(f"unknown catch-panel observation status: {status!r}")
        cursor = self.connection.execute(
            """INSERT INTO catch_panel_events(
                session_id, frame_id, captured_at, roi_json, display_name, normalized_name,
                canonical_id, category, icon_key, icon_hash, color, confidence,
                observation_status, catalog_status, diagnostics, catch_count,
                stamina_before, stamina_after, food_item, food_count, habitat,
                ownership, ownership_evidence, raw_observation_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                session_id, event.frame_id, _timestamp(event.captured_at, "captured_at"), _json(event.roi),
                event.display_name, event.normalized_name, event.canonical_id, event.category,
                event.icon_key, event.icon_hash, event.color, float(event.confidence), status,
                event.catalog_status, event.diagnostics, event.catch_count, event.stamina_before,
                event.stamina_after, event.food_item, event.food_count, getattr(event, "habitat", None),
                getattr(event, "ownership", "unknown"), getattr(event, "ownership_evidence", None),
                _json(raw_observation), _now(),
            ),
        )
        self.connection.commit()
        return int(cursor.lastrowid)

    def end_session(self, session_id: int, ended_at: datetime | str) -> None:
        ended_text = _timestamp(ended_at, "ended_at")
        row = self._session_bounds(session_id)
        if ended_text < row["started_at"]:
            raise ValueError("ended_at cannot precede session start")
        latest = self.connection.execute(
            "SELECT MAX(observed_at) FROM catch_observations WHERE session_id=?", (session_id,)
        ).fetchone()[0]
        if latest is not None and ended_text < latest:
            raise ValueError("ended_at cannot precede the last catch")
        self.connection.execute("UPDATE fishing_sessions SET ended_at=? WHERE id=?", (ended_text, session_id))
        self.connection.commit()

    def record_catch(self, session_id: int, *, catch_name: str, observed_at: datetime | str,
                     observer_id: int | None = None, fish_id: int | None = None, catch_count: int | None = None,
                     category: str = "fish", catch_entity_id: int | None = None,
                     stamina_before: float | None = None, stamina_after: float | None = None,
                     food_id: int | None = None, food_name: str | None = None, food_count: float | None = None,
                     habitat: str | None = None,
                     confidence: float | None = None, verification_status: str = "observed", frame_id: str | None = None,
                     raw_observation: Any = None, source_reference_id: int | None = None,
                     ownership: str = "unknown", ownership_evidence: str | None = None) -> int:
        catch_name = _required_text(catch_name, "catch_name")
        if category not in CHANGE_CATEGORIES:
            raise ValueError("category must be an aquatic or shore catch category")
        if catch_count is not None and catch_count < 0:
            raise ValueError("catch_count must be non-negative")
        if food_count is not None and food_count < 0:
            raise ValueError("food_count must be non-negative")
        observed_text = _timestamp(observed_at, "observed_at")
        self._assert_session_open(session_id, observed_text)
        if confidence is not None and not 0.0 <= float(confidence) <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        existing = self.catch_observation_for_frame(session_id, frame_id)
        if existing is not None:
            return int(existing["id"])
        catch_entity_id = catch_entity_id or self._lookup_catch_entity(catch_name)
        if fish_id is None and category == "fish":
            fish_id = self._lookup_id("fish", catch_name)
        event_type = "catch" if category == "fish" else "shellfish_pickup"
        with self.connection:
            event_cursor = self.connection.execute(
                """INSERT INTO activity_events(session_id, event_type, category, occurred_at, confidence,
                   payload_json, verification_status, ownership, ownership_evidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, event_type, category, observed_text, confidence,
                 _json({"catch_name": catch_name, "catch_count": catch_count,
                        "ownership": ownership, "ownership_evidence": ownership_evidence}),
                 _status(verification_status), ownership, ownership_evidence),
            )
            event_id = int(event_cursor.lastrowid)
            cursor = self.connection.execute(
                """INSERT INTO catch_observations(session_id, observer_id, fish_id, catch_name, catch_count, observed_at,
                   category, catch_entity_id, activity_event_id,
                   stamina_before, stamina_after, food_id, food_name, food_count, habitat, confidence, verification_status,
                    frame_id, raw_observation_json, source_reference_id, ownership, ownership_evidence)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session_id, observer_id, fish_id, catch_name, catch_count, observed_text, category,
                 catch_entity_id, event_id,
                 stamina_before, stamina_after, food_id, food_name, food_count, habitat, confidence, _status(verification_status),
                  frame_id, _json(raw_observation), source_reference_id, ownership, ownership_evidence),
            )
        return int(cursor.lastrowid)

    def catch_observation_for_frame(self, session_id: int | None, frame_id: str | None) -> dict[str, Any] | None:
        """Return the persisted catch for one capture frame, when present."""
        if session_id is None or not frame_id:
            return None
        return _row(self.connection.execute(
            "SELECT * FROM catch_observations WHERE session_id=? AND frame_id=? ORDER BY id LIMIT 1",
            (session_id, frame_id),
        ).fetchone())

    def session_summary(self, session_id: int) -> dict[str, Any]:
        """Recompute session aggregates from persisted catch observations."""
        row = self.connection.execute(
            """SELECT COUNT(*) AS catch_count,
                      SUM(catch_count) AS total_items,
                      MIN(stamina_before) AS stamina_first,
                      MAX(stamina_after) AS stamina_last,
                      SUM(CASE WHEN stamina_before IS NOT NULL AND stamina_after IS NOT NULL
                               THEN stamina_after - stamina_before END) AS stamina_delta,
                      SUM(food_count) AS food_count
               FROM catch_observations WHERE session_id=?""", (session_id,)
        ).fetchone()
        result = dict(row)
        return result

    def record_observation(self, session_id: int, observation: Any, *, observer_id: int | None = None,
                           source_reference_id: int | None = None) -> int:
        """Persist an existing ``FishingObservation`` without changing it."""
        if not getattr(observation, "current_fish", None):
            raise ValueError("observation has no catch; waiting/degraded observations are not catches")
        fish_id = self._lookup_id("fish", observation.current_fish)
        food_id = self._lookup_id("food", observation.food_item) if observation.food_item else None
        observation_status = getattr(getattr(observation, "status", None), "value", getattr(observation, "status", None))
        status = "observed" if observation_status == "ready" else "inferred"
        return self.record_catch(
            session_id, observer_id=observer_id, fish_id=fish_id, catch_name=observation.current_fish,
            catch_entity_id=self._lookup_catch_entity(observation.current_fish),
            catch_count=observation.catch_count, observed_at=observation.captured_at,
            stamina_before=observation.stamina_before, stamina_after=observation.stamina_after,
            food_id=food_id, food_name=observation.food_item, food_count=observation.food_count,
            confidence=observation.confidence, verification_status=status, frame_id=observation.frame_id,
            raw_observation={"message": observation.message, "regions": dict(observation.regions)},
            source_reference_id=source_reference_id,
        )

    def _lookup_id(self, entity_type: str, value: str | None) -> int | None:
        if not value:
            return None
        table = "fish" if entity_type == "fish" else "foods"
        row = self.connection.execute(f"SELECT id FROM {table} WHERE lower(canonical_name) = lower(?)", (value,)).fetchone()
        if row:
            return int(row[0])
        row = self.connection.execute(
            "SELECT entity_id FROM aliases WHERE entity_type=? AND lower(alias)=lower(?) ORDER BY id LIMIT 1",
            (entity_type, value),
        ).fetchone()
        return int(row[0]) if row else None

    def _lookup_catch_entity(self, value: str | None) -> int | None:
        if not value:
            return None
        row = self.connection.execute(
            """SELECT id FROM catch_entities
               WHERE lower(canonical_name)=lower(?) OR id IN
                 (SELECT catch_entity_id FROM catch_entity_aliases WHERE lower(alias)=lower(?) ORDER BY id)""",
            (value, value),
        ).fetchone()
        return int(row[0]) if row else None

    def active_fish(self, *, habitat: str | None = None, weather: str | None = None,
                    server_time: str | time | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM fish WHERE active=1"
        params: list[Any] = []
        if habitat is not None:
            sql += " AND habitat = ?"
            params.append(habitat)
        if weather is not None:
            sql += " AND weather = ?"
            params.append(weather)
        rows = [dict(row) for row in self.connection.execute(sql + " ORDER BY canonical_name", params)]
        if server_time is None:
            return rows
        current = server_time if isinstance(server_time, time) else time.fromisoformat(server_time)
        result = []
        for row in rows:
            start, end = row["server_time_start"], row["server_time_end"]
            if not start or not end:
                result.append(row)
                continue
            start_t, end_t = time.fromisoformat(start), time.fromisoformat(end)
            in_window = start_t <= current <= end_t if start_t <= end_t else current >= start_t or current <= end_t
            if in_window:
                result.append(row)
        return result

    def active_catch_entities(self, *, category: str | None = None) -> list[dict[str, Any]]:
        """Return active non-insect aquatic/shore entities for the result panel."""
        if category is not None and category not in CHANGE_CATEGORIES:
            raise ValueError("category must be an aquatic or shore catch category")
        sql = "SELECT * FROM catch_entities WHERE active=1"
        params: list[Any] = []
        if category is not None:
            sql += " AND category=?"
            params.append(category)
        return [dict(row) for row in self.connection.execute(sql + " ORDER BY canonical_name", params)]

    def catch_history(self, *, fish_id: int | None = None, since: datetime | str | None = None,
                      until: datetime | str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        sql = """SELECT c.*, c.stamina_after - c.stamina_before AS stamina_delta,
                         f.canonical_name AS fish_canonical_name, s.started_at AS session_started_at
                 FROM catch_observations c LEFT JOIN fish f ON f.id=c.fish_id
                 JOIN fishing_sessions s ON s.id=c.session_id WHERE 1=1"""
        params: list[Any] = []
        if fish_id is not None:
            sql += " AND c.fish_id=?"
            params.append(fish_id)
        if since is not None:
            sql += " AND c.observed_at >= ?"
            params.append(_timestamp(since, "since"))
        if until is not None:
            sql += " AND c.observed_at <= ?"
            params.append(_timestamp(until, "until"))
        sql += " ORDER BY c.observed_at, c.id"
        if limit is not None:
            if limit < 0:
                raise ValueError("limit must be non-negative")
            sql += " LIMIT ?"
            params.append(limit)
        return [dict(row) for row in self.connection.execute(sql, params)]

    def stamina_food_roi(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            """SELECT c.food_id, COALESCE(c.food_name, f.canonical_name, 'Unspecified') AS food_name,
                      COALESCE(SUM(c.food_count), 0) AS food_count,
                      COALESCE(SUM(c.stamina_before - c.stamina_after), 0) AS stamina_spent,
                      MAX(f.value) AS food_value
               FROM catch_observations c LEFT JOIN foods f ON f.id=c.food_id
               WHERE c.food_count IS NOT NULL GROUP BY c.food_id, food_name ORDER BY food_name"""
        )
        result = []
        for row in rows:
            item = dict(row)
            count = item["food_count"]
            value = item["food_value"]
            item["stamina_per_food"] = item["stamina_spent"] / count if count else None
            item["stamina_per_value"] = item["stamina_spent"] / (value * count) if value and count else None
            result.append(item)
        return result

    def import_owner_data(self, data: Mapping[str, Any] | Sequence[Mapping[str, Any]], *, kind: str = "manual",
                          source_reference_id: int | None = None) -> dict[str, int]:
        """Import a bounded owner export; unprovided values remain absent/NULL."""
        if kind not in {"manual", "csv", "json"}:
            raise ValueError("owner data kind must be manual, csv, or json")
        if not isinstance(data, Mapping):
            data = {"fish": list(data)}
        counts = {"fish": 0, "catch_entities": 0, "catalog_entities": 0, "foods": 0, "recipes": 0, "aliases": 0, "stamina_effects": 0}
        for item in data.get("fish", ()):
            item = dict(item)
            name = item.pop("canonical_name", item.pop("name", None))
            aliases = item.pop("aliases", ())
            fish_id = self.add_fish(name, source_reference_id=source_reference_id, **item)
            counts["fish"] += 1
            self.add_provenance(
                entity_type="fish", entity_id=fish_id,
                verification_status=item.get("verification_status", "inferred"),
                source_reference_id=source_reference_id, source_record_key=f"fish:{fish_id}",
            )
            catch_entity = self.connection.execute(
                "SELECT id FROM catch_entities WHERE canonical_name=?", (name,)
            ).fetchone()
            if catch_entity is not None:
                counts["catch_entities"] += 1
                self.add_provenance(
                    entity_type="catch_entity", entity_id=int(catch_entity[0]),
                    verification_status=item.get("verification_status", "inferred"),
                    source_reference_id=source_reference_id, source_record_key=f"catch_entity:{catch_entity[0]}",
                )
            for alias in aliases:
                if isinstance(alias, Mapping):
                    alias_data = dict(alias)
                    self.add_alias("fish", fish_id, alias_data.pop("alias"), source_reference_id=source_reference_id, **alias_data)
                else:
                    self.add_alias("fish", fish_id, str(alias), source_reference_id=source_reference_id)
                counts["aliases"] += 1
        for item in data.get("catch_entities", ()):
            item = dict(item)
            name = item.pop("canonical_name", item.pop("name", None))
            entity_id = self.add_catch_entity(name, source_reference_id=source_reference_id, **item)
            counts["catch_entities"] += 1
            if item.get("category", "fish") == "fish":
                counts["fish"] += 1
            self.add_provenance(
                entity_type="catch_entity", entity_id=entity_id,
                verification_status=item.get("verification_status", "inferred"),
                source_reference_id=source_reference_id, source_record_key=f"catch_entity:{entity_id}",
            )
        for item in data.get("foods", data.get("food", ())):
            item = dict(item)
            name = item.pop("canonical_name", item.pop("name", None))
            item_source_id = item.pop("source_reference_id", source_reference_id)
            food_id = self.add_food(name, source_reference_id=item_source_id, **item)
            counts["foods"] += 1
            self.add_provenance(
                entity_type="food", entity_id=food_id,
                verification_status=item.get("verification_status", "inferred"),
                source_reference_id=item_source_id,
                source_record_key=str(item.get("source_record_key") or f"food:{food_id}"),
                evidence_note=item.get("notes"),
            )
        for item in data.get("recipes", ()):
            item = dict(item)
            name = item.pop("canonical_name", item.pop("name", None))
            ingredients = item.pop("ingredients", ())
            item_source_id = item.pop("source_reference_id", source_reference_id)
            recipe_id = self.add_recipe(name, ingredients=ingredients, source_reference_id=item_source_id, **item)
            counts["recipes"] += 1
            self.add_provenance(
                entity_type="recipe", entity_id=recipe_id,
                verification_status=item.get("verification_status", "inferred"),
                source_reference_id=item_source_id,
                source_record_key=str(item.get("source_record_key") or f"recipe:{recipe_id}"),
                evidence_note=item.get("notes"),
            )
        for item in data.get("aliases", ()):
            item = dict(item)
            self.add_alias(item.pop("entity_type"), int(item.pop("entity_id")), item.pop("alias"), source_reference_id=source_reference_id, **item)
            counts["aliases"] += 1
        for item in data.get("stamina_effects", ()):
            self.add_stamina_effect(source_reference_id=source_reference_id, **dict(item))
            counts["stamina_effects"] += 1
        known_sections = {"fish", "catch_entities", "foods", "food", "recipes", "aliases", "stamina_effects"}
        for section, rows in data.items():
            if section in known_sections or not isinstance(rows, Sequence) or isinstance(rows, (str, bytes, bytearray)):
                continue
            for raw in rows:
                item = dict(raw)
                name = item.pop("canonical_name", item.pop("name", None))
                if not name:
                    continue
                domain = str(item.pop("domain", section)).casefold()
                entity_kind = item.pop("entity_kind", domain)
                category = item.pop("category", None)
                aliases = item.pop("aliases", ())
                item.pop("source_payload", None)
                item.pop("source_reference_id", None)
                entity_id = self.add_catalog_entity(
                    name, domain=domain, entity_kind=entity_kind, category=category,
                    source_reference_id=source_reference_id, source_payload=dict(raw), **item,
                )
                self.add_provenance(
                    entity_type="catalog_entity", entity_id=entity_id,
                    verification_status=item.get("verification_status", "inferred"),
                    source_reference_id=source_reference_id, source_record_key=f"{domain}:{entity_id}",
                )
                for alias in aliases if isinstance(aliases, Sequence) and not isinstance(aliases, (str, bytes, bytearray)) else (aliases,):
                    if isinstance(alias, Mapping):
                        alias_data = dict(alias)
                        alias_value = alias_data.pop("alias", alias_data.pop("name", None))
                        if not alias_value:
                            continue
                        self.add_catalog_alias(entity_id, alias_value, source_reference_id=source_reference_id, **alias_data)
                    elif alias:
                        self.add_catalog_alias(entity_id, str(alias), source_reference_id=source_reference_id)
                    counts["aliases"] += 1
                counts["catalog_entities"] += 1
        return counts

    def import_json(self, payload: str | Path | Mapping[str, Any], *, source_title: str = "owner JSON export") -> dict[str, int]:
        source_id = self.add_source_reference(kind="json", title=source_title, owner_provided=True)
        return self.import_owner_data(_read_local_payload(payload), kind="json", source_reference_id=source_id)

    def import_csv(self, payload: str | Path, *, entity_type: str, source_title: str = "owner CSV export") -> dict[str, int]:
        value = str(payload)
        if value.lower().startswith(("http://", "https://", "ftp://")):
            raise ValueError("network URLs are not accepted; provide a local CSV export")
        try:
            local_path = Path(value)
            is_file = local_path.exists() and local_path.is_file()
        except OSError:
            is_file = False
        text = local_path.read_text(encoding="utf-8") if is_file else value
        rows = list(csv.DictReader(text.splitlines()))
        source_id = self.add_source_reference(kind="csv", title=source_title, owner_provided=True)
        return self.import_owner_data({entity_type: rows}, kind="csv", source_reference_id=source_id)


Database = LocalDatabase
PetitPlanetDatabase = LocalDatabase


def open_database(path: str | Path = ":memory:") -> LocalDatabase:
    return LocalDatabase(path)


def initialize_database(path: str | Path = ":memory:") -> LocalDatabase:
    return LocalDatabase(path)


def active_fish(database: LocalDatabase, **filters: Any) -> list[dict[str, Any]]:
    return database.active_fish(**filters)


def active_catch_entities(database: LocalDatabase, **filters: Any) -> list[dict[str, Any]]:
    return database.active_catch_entities(**filters)


def catch_history(database: LocalDatabase, **filters: Any) -> list[dict[str, Any]]:
    return database.catch_history(**filters)


def stamina_food_roi(database: LocalDatabase) -> list[dict[str, Any]]:
    return database.stamina_food_roi()


def catalog_entities(database: LocalDatabase, **filters: Any) -> list[dict[str, Any]]:
    return database.catalog_entities(**filters)


def catalog_inventory(database: LocalDatabase) -> list[dict[str, Any]]:
    return database.catalog_inventory()


def catalog_zones(database: LocalDatabase, **filters: Any) -> list[dict[str, Any]]:
    return database.catalog_zones(**filters)


def catalog_entity_availability(database: LocalDatabase, **filters: Any) -> list[dict[str, Any]]:
    return database.catalog_entity_availability(**filters)


def catalog_quality_tiers(database: LocalDatabase) -> list[dict[str, Any]]:
    return database.catalog_quality_tiers()


def catalog_entity_quality(database: LocalDatabase, **filters: Any) -> dict[str, Any] | None:
    return database.catalog_entity_quality(**filters)


__all__ = [
    "CURRENT_SCHEMA_VERSION", "VERIFICATION_STATUSES", "CATALOG_DOMAINS", "LocalDatabase", "Database", "PetitPlanetDatabase",
    "open_database", "initialize_database", "active_fish", "active_catch_entities", "catalog_entities",
    "catalog_inventory", "catch_history", "stamina_food_roi",
]
