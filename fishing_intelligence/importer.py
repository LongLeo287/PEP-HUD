# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Validated, offline owner-catalog importer.

The importer accepts local JSON/CSV/TSV (including a Google Sheets CSV export
saved locally by the owner).  It is intentionally conservative: malformed
rows are reported, non-catch rows are kept in the domain-neutral catalog,
null/missing values do not replace existing facts, and contradictory facts
are written to the ``catalog_conflicts`` ledger instead of being silently
overwritten.
"""

from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .catalog_terms import clock_range, same_source_value
from .catalog_validation import validate_creature_catalog
from .database import CHANGE_CATEGORIES, LocalDatabase, VERIFICATION_STATUSES, _json, _status


_INSECT_WORDS = {"insect", "insects", "bug", "bugs", "insect_catch"}
_KNOWN_KEYS = {
    "name", "canonical_name", "display_name", "english_name", "name_vi", "aliases", "aliases_vi",
    "localized_names", "locale", "entity_kind", "category", "source_id", "numeric_source_id",
    "source_numeric_id", "id", "canonical_id", "rank", "type", "icon_key", "icon_hash", "visual_key",
    "visual_hash", "visual_evidence", "habitat", "time", "time_start", "time_end", "server_time_start",
    "server_time_end", "weather", "season", "rarity", "sell_price", "sell_value", "buy_price", "buy_value",
    "currency", "region", "scientific_name", "special_variant", "aquarium", "aquarium_data", "active",
    "verification_status", "status", "effective_at", "effective_from", "effective_to", "observed_at", "notes",
    "entity_type", "section", "domain", "game_domain",
    "game_item_id", "appearance_place", "quality_label", "tier_color", "item_color",
}
_EXTRA_FACTS = ("game_item_id", "appearance_place", "quality_label", "tier_color", "item_color")


@dataclass(frozen=True, slots=True)
class ImportIssue:
    row_number: int
    message: str
    severity: str = "error"


@dataclass(frozen=True, slots=True)
class CatalogCompletenessReport:
    total: int
    complete: int
    missing_required: Mapping[str, int]
    warnings: tuple[str, ...] = ()
    catalog_checks: Mapping[str, Any] | None = None

    @property
    def incomplete(self) -> int:
        return self.total - self.complete

    def as_dict(self) -> dict[str, Any]:
        report = {
            "total": self.total, "complete": self.complete, "incomplete": self.incomplete,
            "missing_required": dict(self.missing_required), "warnings": list(self.warnings),
        }
        if self.catalog_checks is not None:
            report["catalog_checks"] = self.catalog_checks
        return report


@dataclass(slots=True)
class CatalogImportReport:
    source_reference_id: int | None = None
    imported: int = 0
    updated: int = 0
    aliases: int = 0
    visual_evidence: int = 0
    skipped_insects: int = 0
    generic_imported: int = 0
    conflicts: int = 0
    duplicates: int = 0
    rejected: int = 0
    issues: list[ImportIssue] = field(default_factory=list)
    completeness: CatalogCompletenessReport | None = None

    @property
    def imported_total(self) -> int:
        return self.imported + self.generic_imported

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_reference_id": self.source_reference_id, "imported": self.imported,
            "updated": self.updated, "aliases": self.aliases, "visual_evidence": self.visual_evidence,
            "skipped_insects": self.skipped_insects, "conflicts": self.conflicts, "rejected": self.rejected,
            "generic_imported": self.generic_imported, "imported_total": self.imported + self.generic_imported,
            "duplicates": self.duplicates,
            "issues": [{"row_number": i.row_number, "message": i.message, "severity": i.severity} for i in self.issues],
            "completeness": self.completeness.as_dict() if self.completeness else None,
        }

    def __getitem__(self, key: str) -> Any:
        return self.as_dict()[key]


def _nonempty(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip() or None
    return value


def _first(row: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        value = _nonempty(row.get(name))
        if value is not None:
            return value
    return None


def _as_number(value: Any, field: str, row_number: int) -> float | int | None:
    value = _nonempty(value)
    if value is None:
        return None
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be numeric") from exc
    return int(number) if number.is_integer() else number


def _as_bool(value: Any) -> bool | None:
    value = _nonempty(value)
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if str(value).casefold() in {"1", "true", "yes", "y", "active"}:
        return True
    if str(value).casefold() in {"0", "false", "no", "n", "inactive"}:
        return False
    raise ValueError("active must be a boolean")


def _as_time(value: Any, field: str) -> str | None:
    value = _nonempty(value)
    if value is None:
        return None
    text = str(value).strip()
    # Owner sheets often use labels such as "Cả ngày" or "Ban đêm".  These
    # are preserved in source_payload_json but are not converted into guessed
    # clock times.
    if ":" not in text:
        return None
    if re.fullmatch(r"\d{1,2}:\d{2}", text):
        hour, minute = (int(part) for part in text.split(":", 1))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return f"{hour:02d}:{minute:02d}"
    raise ValueError(f"{field} must be HH:MM")


def _as_timestamp(value: Any, field: str) -> str | None:
    value = _nonempty(value)
    if value is None:
        return None
    text = str(value).strip()
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field} must be ISO-8601") from exc
    return text


def _json_text(value: Any) -> str | None:
    value = _nonempty(value)
    if value is None:
        return None
    if isinstance(value, str):
        try:
            json.loads(value)
            return value
        except json.JSONDecodeError:
            return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _rows_from_payload(payload: Any, fmt: str | None) -> tuple[list[dict[str, Any]], str]:
    if isinstance(payload, (str, Path)):
        value = str(payload)
        if value.lower().startswith(("http://", "https://", "ftp://")):
            raise ValueError("network URLs are not accepted; provide a local owner export")
        path = Path(value)
        if path.exists() and path.is_file():
            fmt = fmt or path.suffix.lower().lstrip(".")
            text = path.read_text(encoding="utf-8-sig")
        else:
            text = value
        if (fmt or "").casefold() in {"json", "js"} or text.lstrip().startswith(("{", "[")):
            payload = json.loads(text)
        else:
            payload = text
    if isinstance(payload, bytes):
        return _rows_from_payload(payload.decode("utf-8-sig"), fmt)
    if isinstance(payload, str):
        dialect = "excel-tab" if (fmt or "").casefold() in {"tsv", "tab"} else "excel"
        if dialect == "excel" and "\t" in payload and "," not in payload.splitlines()[0]:
            dialect = "excel-tab"
        return [dict(row) for row in csv.DictReader(io.StringIO(payload), dialect=dialect)], (fmt or "csv")
    if isinstance(payload, Mapping):
        if isinstance(payload.get("entities"), Sequence):
            return [dict(row) for row in payload["entities"]], "json"
        rows: list[dict[str, Any]] = []
        for key in ("fish", "shore_creatures", "shore", "catch_entities", "catalog", "entities", "insects", "trees", "flowers", "activities", "foods", "food", "recipes", "ingredients"):
            section = payload.get(key)
            if isinstance(section, Sequence) and not isinstance(section, (str, bytes, bytearray)):
                for raw in section:
                    row = dict(raw)
                    row.setdefault("section", key)
                    rows.append(row)
        if rows:
            return rows, "json"
        return [dict(payload)], "json"
    if isinstance(payload, Sequence):
        return [dict(row) for row in payload], "json"
    raise TypeError("catalog payload must be a local path, delimited text, JSON, or row sequence")


def _normalise_row(raw: Mapping[str, Any], row_number: int) -> dict[str, Any]:
    # The public owner sheet is Vietnamese; keep this adapter explicit and
    # deterministic so arbitrary columns are never guessed.
    aliases = {
        "Tên Việt": "name", "Tên": "name", "Môi trường": "habitat",
        "Thời gian tham khảo": "time", "Giá xu tham khảo": "sell_price",
        "Giới hạn dữ liệu": "notes", "Nguồn": "source_url",
    }
    name_locale = "vi" if "Tên Việt" in raw else None
    original_raw = dict(raw)
    raw = {aliases.get(str(key), key): value for key, value in raw.items()}
    name = _first(raw, "canonical_name", "name", "display_name", "english_name")
    if not isinstance(name, str):
        raise ValueError("name/canonical_name is required")
    section = str(_first(raw, "section", "entity_type", "domain", "game_domain") or "").casefold()
    explicit_category = _first(raw, "category")
    category = str(explicit_category or ("fish" if section == "fish" else "shore_other" if "shore" in section else section or "unknown")).casefold()
    entity_kind = str(_first(raw, "entity_kind") or ("shore_creature" if "shore" in section else category)).casefold()
    domain = str(_first(raw, "domain", "game_domain") or section or entity_kind).casefold()
    is_non_catch = category not in CHANGE_CATEGORIES or category in _INSECT_WORDS or entity_kind in _INSECT_WORDS or section in _INSECT_WORDS
    source_id = _first(raw, "source_numeric_id", "numeric_source_id", "source_id", "id")
    if source_id is not None:
        try:
            source_id = int(str(source_id).strip())
        except ValueError as exc:
            raise ValueError("source_id must be an integer when provided") from exc
    time_value = _first(raw, "time", "time_reference")
    time_start = _first(raw, "server_time_start", "time_start")
    time_end = _first(raw, "server_time_end", "time_end")
    if isinstance(time_value, str) and (bounds := clock_range(time_value)):
        time_start, time_end = time_start or bounds[0], time_end or bounds[1]
    item_id = _first(raw, "game_item_id")
    if item_id is not None:
        if not re.fullmatch(r"[1-9][0-9]*", str(item_id)):
            raise ValueError("game_item_id must be a positive integer")
        item_id = int(item_id)
    normalized = {
        "name": name.strip(), "category": category, "domain": domain, "entity_kind": entity_kind,
        "_generic": is_non_catch,
        "source_numeric_id": source_id, "canonical_id": _first(raw, "canonical_id"),
        "rank": _first(raw, "rank"), "type": _first(raw, "type"),
        "icon_key": _first(raw, "icon_key", "visual_key"), "icon_hash": _first(raw, "icon_hash", "visual_hash"),
        "habitat": _first(raw, "habitat"), "time_reference": time_value,
        "server_time_start": _as_time(time_start, "time_start"),
        "server_time_end": _as_time(time_end, "time_end"), "weather": _first(raw, "weather"),
        "season": _first(raw, "season"), "rarity": _first(raw, "rarity"),
        "sell_value": _as_number(_first(raw, "sell_value", "sell_price"), "sell_price", row_number),
        "buy_value": _as_number(_first(raw, "buy_value", "buy_price"), "buy_price", row_number),
        "currency": _first(raw, "currency"), "region": _first(raw, "region"),
        "scientific_name": _first(raw, "scientific_name"), "special_variant": _first(raw, "special_variant"),
        "aquarium_data_json": _json_text(_first(raw, "aquarium_data", "aquarium")),
        "active": _as_bool(raw.get("active")), "verification_status": _first(raw, "verification_status", "status") or ("community" if "unverified" in str(_first(raw, "notes") or "").casefold() or "chưa xác minh" in str(_first(raw, "notes") or "").casefold() else "inferred"),
        "effective_from": _as_timestamp(_first(raw, "effective_from", "effective_at"), "effective_from"),
        "effective_to": _as_timestamp(_first(raw, "effective_to"), "effective_to"),
        "observed_at": _as_timestamp(_first(raw, "observed_at", "effective_at"), "observed_at"),
        "notes": _first(raw, "notes"),
        "source_record_key": str(_first(raw, "source_record_key") or (str(source_id) if source_id is not None else f"row:{row_number}")),
        "source_url": _first(raw, "source_url"),
        "aliases": raw.get("aliases", ()), "aliases_vi": raw.get("aliases_vi", ()),
        "name_vi": _first(raw, "name_vi"), "localized_names": raw.get("localized_names", {}),
        "name_locale": name_locale,
        "visual_evidence": raw.get("visual_evidence", ()), "raw": original_raw,
    }
    normalized.update({key: _first(raw, key) for key in _EXTRA_FACTS})
    normalized["game_item_id"] = item_id
    _status(normalized["verification_status"])
    return normalized


def _completeness(rows: Iterable[Mapping[str, Any]]) -> CatalogCompletenessReport:
    total = complete = 0
    missing: dict[str, int] = {}
    warnings: list[str] = []
    for row in rows:
        total += 1
        missing_fields = [field for field in ("habitat", "weather", "region", "sell_value") if row.get(field) is None]
        if row.get("server_time_start") is None and row.get("server_time_end") is None and row.get("time_reference") is None:
            missing_fields.extend(("server_time_start", "server_time_end"))
        if not missing_fields:
            complete += 1
        for field in missing_fields:
            missing[field] = missing.get(field, 0) + 1
    if missing:
        warnings.append("missing optional owner fields remain NULL; no values were inferred")
    return CatalogCompletenessReport(total, complete, missing, tuple(warnings))


class CatalogImporter:
    """Deterministic importer for all owner-provided catalog domains."""

    def __init__(self, database: LocalDatabase) -> None:
        self.database = database

    def import_payload(
        self, payload: Any, *, format: str | None = None, source_title: str = "owner catalog export",
        source_kind: str | None = None, default_category: str | None = None,
        default_entity_kind: str | None = None,
    ) -> CatalogImportReport:
        rows, detected_format = _rows_from_payload(payload, format)
        kind = source_kind or ("json" if detected_format == "json" else "csv")
        if kind not in {"manual", "csv", "json"}:
            raise ValueError("source_kind must be manual, csv, or json")
        report = CatalogImportReport()
        report.source_reference_id = self.database.add_source_reference(kind=kind, title=source_title, owner_provided=True)
        normalized: list[dict[str, Any]] = []
        for row_number, raw in enumerate(rows, 1):
            try:
                raw = dict(raw)
                if default_category:
                    raw.setdefault("category", default_category)
                if default_entity_kind:
                    raw.setdefault("entity_kind", default_entity_kind)
                row = _normalise_row(raw, row_number)
                row["_row_number"] = row_number
                normalized.append(row)
            except (TypeError, ValueError) as exc:
                report.rejected += 1
                report.issues.append(ImportIssue(row_number, str(exc)))
        names: dict[str, int] = {}
        for row in normalized:
            names[row["name"]] = names.get(row["name"], 0) + 1
        for name, count in names.items():
            if count > 1:
                report.duplicates += count - 1
                report.issues.append(ImportIssue(0, f"duplicate canonical name {name!r} appears {count} times", "warning"))
        report.completeness = _completeness(normalized)
        source_url = next((row.get("source_url") for row in normalized if row.get("source_url")), None)
        if source_url:
            self.database.connection.execute(
                "UPDATE source_references SET url=?, publisher=? WHERE id=?",
                (source_url, "owner-provided public sheet", report.source_reference_id),
            )
            self.database.connection.commit()
        for row in normalized:
            try:
                if row.get("_generic"):
                    self._import_generic_row(row, report)
                else:
                    self._import_row(row, report)
            except AmbiguousCatalogIdentity as exc:
                report.rejected += 1
                report.issues.append(ImportIssue(row["_row_number"], str(exc)))
        return report

    def _unique_identity(self, sql, params):
        matches = self.database.connection.execute(sql, params).fetchmany(2)
        if len(matches) > 1:
            raise AmbiguousCatalogIdentity("canonical name or ID matches multiple catalog entities")
        return matches[0] if matches else None

    def _record_field_evidence(self, entity_id, row, incoming, source_reference_id):
        """Capture every owner assertion, including rejected field values."""
        source_url = row["source_url"] or f"urn:pep:owner-catalog:{source_reference_id}"
        raw = _json(row["raw"])
        digest = sha256(raw.encode("utf-8")).hexdigest()
        connection = self.database.connection
        with connection:
            connection.execute(
                """INSERT OR IGNORE INTO source_snapshots
                   (source_reference_id,source_url,page_identity,retrieved_at,snapshot_json,sha256,
                    parser_version,verification_status) VALUES (?,?,?,datetime('now'),?,?,'owner-import-v1',?)""",
                (source_reference_id, source_url, row["source_record_key"], raw, digest, row["verification_status"]),
            )
            snapshot = connection.execute(
                "SELECT id FROM source_snapshots WHERE source_url=? AND sha256=? AND parser_version='owner-import-v1'",
                (source_url, digest),
            ).fetchone()[0]
            claims = {"name": row["name"], **incoming}
            # Planner domains carry source facts that do not have a stable
            # column in catalog_entities (for example a recipe formula or
            # slot groups).  Keep those claims queryable without flattening a
            # slot option into a concrete ingredient or inventing quantities.
            planner_keys = {
                "formula", "slotGroups", "ingredients", "appliance", "strength", "tier",
                "sellPrice", "stamina_restore", "quantity", "value", "output_food_id",
                "output_quantity", "effect_type", "stamina_delta", "duration_seconds",
            }
            payloads = [row["raw"]]
            nested = row["raw"].get("source_payload") if isinstance(row["raw"], Mapping) else None
            if isinstance(nested, Mapping):
                payloads.append(nested)
            for payload in payloads:
                if not isinstance(payload, Mapping):
                    continue
                for key in planner_keys:
                    if key in payload and payload[key] is not None:
                        claims[f"planner:{key}"] = payload[key]
            connection.executemany(
                """INSERT OR IGNORE INTO catalog_field_provenance
                   (entity_type,entity_id,field_name,value_json,source_snapshot_id,source_url,source_record_key,
                    verification_status,recorded_at) VALUES ('catalog_entity',?,?,?,?,?,?,?,datetime('now'))""",
                ((entity_id, key, _json(value), snapshot, source_url, row["source_record_key"],
                  row["verification_status"]) for key, value in claims.items()
                 if value is not None),
            )

    def import_google_sheets_export(self, payload: Any, *, source_title: str = "owner Google Sheets CSV export",
                                    category: str = "fish", entity_kind: str | None = None) -> CatalogImportReport:
        """Import a CSV/TSV file exported locally from Google Sheets.

        The adapter never calls Google APIs; the caller supplies the saved
        export bytes/path and the same documented columns as CSV/TSV.
        """
        return self.import_payload(payload, format="csv", source_title=source_title, source_kind="csv",
                                   default_category=category, default_entity_kind=entity_kind)

    def _import_row(self, row: dict[str, Any], report: CatalogImportReport) -> None:
        db = self.database
        name, category = row["name"], row["category"]
        # Preserve an owner-supplied canonical identity even when the row has
        # no numeric source id.  The previous conditional expression evaluated
        # the ``else`` branch before the explicit id could be used, silently
        # replacing ``fish:owner-id`` with a name-derived id.
        canonical_id = row.get("canonical_id")
        if not canonical_id and row.get("source_numeric_id") is not None:
            canonical_id = f"{category}:{row['source_record_key']}"
        if not canonical_id:
            from .database import canonical_id_for
            canonical_id = canonical_id_for(name, category)
        lookup_sql = "SELECT * FROM catch_entities WHERE canonical_id=? OR canonical_name=?"
        lookup_params: list[Any] = [canonical_id, name]
        # Web sources use different canonical slugs, but their reviewed game
        # item id is stable.  Join on it only inside the same catch category;
        # this enriches the existing row instead of creating a duplicate while
        # avoiding cross-domain merges.  NULL ids are never join keys.
        if row.get("source_numeric_id") is not None and row.get("game_item_id") is None:
            lookup_sql += " OR (category=? AND source_numeric_id=? AND game_item_id IS NULL)"
            lookup_params.extend((category, row["source_numeric_id"]))
        if row["game_item_id"] is not None:
            lookup_sql += " OR (category=? AND game_item_id=?)"
            lookup_params.extend((category, row["game_item_id"]))
        lookup = self._unique_identity(lookup_sql, lookup_params)
        if lookup is not None:
            canonical_id, name = lookup["canonical_id"], lookup["canonical_name"]
        conflicts = 0
        incoming = {
            "category": category, "entity_kind": row["entity_kind"], "source_numeric_id": row["source_numeric_id"],
            "rank": row["rank"], "type": row["type"], "icon_key": row["icon_key"], "icon_hash": row["icon_hash"],
            "habitat": row["habitat"], "time_reference": row["time_reference"], "server_time_start": row["server_time_start"], "server_time_end": row["server_time_end"],
            "weather": row["weather"], "rarity": row["rarity"], "sell_value": row["sell_value"], "buy_value": row["buy_value"],
            "currency": row["currency"], "region": row["region"], "scientific_name": row["scientific_name"],
            "special_variant": row["special_variant"], "season": row["season"], "aquarium_data_json": row["aquarium_data_json"],
            "effective_from": row["effective_from"], "effective_to": row["effective_to"],
        }
        incoming.update({key: row[key] for key in _EXTRA_FACTS})
        if lookup is None:
            fields = {key: value for key, value in incoming.items() if value is not None}
            fields.pop("category", None)
            fields.update({"canonical_id": canonical_id, "source_reference_id": report.source_reference_id,
                           "verification_status": row["verification_status"], "notes": row["notes"]})
            entity_id = db.add_catch_entity(name, category=category, **fields)
            if category == "fish":
                db.add_fish(name, **{key: value for key, value in fields.items() if key not in _EXTRA_FACTS})
            report.imported += 1
        else:
            entity_id = int(lookup["id"])
            conflicts = self._record_conflicts(lookup, incoming, canonical_id, row, report)
            report.conflicts += conflicts
            changed = self._fill_missing(entity_id, lookup, incoming, row, report.source_reference_id)
            report.updated += int(changed or conflicts == 0)
        self._preserve_raw(entity_id, row)
        status = "conflict" if lookup is not None and conflicts else row["verification_status"]
        db.add_provenance(
            entity_type="catch_entity", entity_id=entity_id, source_reference_id=report.source_reference_id,
            verification_status=status, evidence_note=row["notes"], observed_at=row["observed_at"],
            source_record_key=row["source_record_key"], effective_from=row["effective_from"], effective_to=row["effective_to"],
        )
        aliases = self._aliases(row)
        for alias, locale, primary in aliases:
            db.add_alias("catch_entity", entity_id, alias, locale=locale, is_primary=primary,
                         verification_status=row["verification_status"], source_reference_id=report.source_reference_id)
            report.aliases += 1
        evidence = row["visual_evidence"]
        if isinstance(evidence, Mapping):
            evidence = [evidence]
        evidence = list(evidence or [])
        if row["icon_key"] or row["icon_hash"]:
            evidence.insert(0, {"type": "icon", "key": row["icon_key"], "hash": row["icon_hash"]})
        for item in evidence:
            if isinstance(item, str):
                item = {"key": item}
            if not isinstance(item, Mapping):
                continue
            db.add_visual_evidence(entity_id, evidence_type=str(item.get("type", "visual")), evidence_key=item.get("key"),
                                   evidence_hash=item.get("hash"), evidence=dict(item), locale=item.get("locale"),
                                   verification_status=row["verification_status"], source_reference_id=report.source_reference_id,
                                   effective_at=row["effective_from"])
            report.visual_evidence += 1
        # Keep one domain-neutral canonical record for queries/inventory while
        # retaining the legacy catch projection used by the live recognizer.
        catch = db.connection.execute("SELECT * FROM catch_entities WHERE id=?", (entity_id,)).fetchone()
        existing = db.connection.execute("SELECT * FROM catalog_entities WHERE canonical_id=?", (canonical_id,)).fetchone()
        catalog_fields = {key: catch[key] for key in incoming if key not in {"category", "entity_kind"}
                          and key in catch.keys() and (existing is None or existing[key] is None)}
        catalog_id = db.add_catalog_entity(
            name, domain=existing["domain"] if existing else ("fish" if category == "fish" else "shore_creatures"),
            entity_kind=catch["entity_kind"], category=catch["category"], canonical_id=canonical_id,
            source_reference_id=existing["source_reference_id"] if existing else report.source_reference_id,
            verification_status=existing["verification_status"] if existing else row["verification_status"],
            active=bool(catch["active"]), notes=row["notes"],
            source_payload_json=existing["source_payload_json"] if existing else _json(row["raw"]),
            **catalog_fields,
        )
        self._record_field_evidence(catalog_id, row, incoming, report.source_reference_id)
        for alias, locale, primary in aliases:
            db.add_catalog_alias(catalog_id, alias, locale=locale, is_primary=primary,
                                 verification_status=row["verification_status"], source_reference_id=report.source_reference_id)

    def _import_generic_row(self, row: dict[str, Any], report: CatalogImportReport) -> None:
        """Persist a supplied non-catch domain without making it OCR-catchable."""
        domain = row["domain"]
        name = row["name"]
        if row["category"] in _INSECT_WORDS or row["entity_kind"] in _INSECT_WORDS or domain in _INSECT_WORDS:
            # Compatibility counter: this row is skipped from the historical
            # fish/shore catch projection, but is still imported below.
            report.skipped_insects += 1
        canonical_id = row.get("canonical_id") or f"{domain}:{row['source_record_key']}"
        lookup_sql = "SELECT * FROM catalog_entities WHERE canonical_id=? OR (domain=? AND canonical_name=?)"
        lookup_params: list[Any] = [canonical_id, domain, name]
        # Stable numeric ids are the safe bridge between a source-specific
        # slug and the normalized catalog identity.  Keep the domain in the
        # predicate so a fish and an insect can legitimately share a number.
        if row.get("source_numeric_id") is not None and row.get("game_item_id") is None:
            lookup_sql += " OR (domain=? AND source_numeric_id=? AND game_item_id IS NULL)"
            lookup_params.extend((domain, row["source_numeric_id"]))
        if row["game_item_id"] is not None:
            lookup_sql += " OR (domain=? AND game_item_id=?)"
            lookup_params.extend((domain, row["game_item_id"]))
        lookup = self._unique_identity(lookup_sql, lookup_params)
        if lookup is not None and str(lookup["canonical_id"]) != str(canonical_id):
            # The same display label can be present in two authorized sources.
            # Keep the first deterministic local identity and ledger any
            # differing source fields; never violate the domain/name key or
            # silently create a second row that SQLite cannot represent.
            canonical_id = str(lookup["canonical_id"])
            row["canonical_id"] = canonical_id
        incoming = {
            "domain": domain, "entity_kind": row["entity_kind"], "category": row["category"],
            "source_numeric_id": row["source_numeric_id"], "rank": row["rank"], "type": row["type"],
            "icon_key": row["icon_key"], "icon_hash": row["icon_hash"], "habitat": row["habitat"],
            "time_reference": row["time_reference"], "server_time_start": row["server_time_start"],
            "server_time_end": row["server_time_end"], "weather": row["weather"], "season": row["season"],
            "rarity": row["rarity"], "sell_value": row["sell_value"], "buy_value": row["buy_value"],
            "currency": row["currency"], "region": row["region"], "scientific_name": row["scientific_name"],
            "special_variant": row["special_variant"], "aquarium_data_json": row["aquarium_data_json"],
            "effective_from": row["effective_from"], "effective_to": row["effective_to"],
        }
        incoming.update({key: row[key] for key in _EXTRA_FACTS})
        if lookup is None:
            fields = {key: value for key, value in incoming.items() if value is not None}
            fields.update({"canonical_id": canonical_id, "source_reference_id": report.source_reference_id,
                           "verification_status": row["verification_status"], "notes": row["notes"],
                           "source_payload": row["raw"]})
            entity_id = self.database.add_catalog_entity(name, **fields)
            report.generic_imported += 1
        else:
            entity_id = int(lookup["id"])
            conflicts = self._record_conflicts(lookup, incoming, canonical_id, row, report, catch=False)
            missing = {key: value for key, value in incoming.items()
                       if key not in {"domain", "entity_kind", "category"} and value is not None and lookup[key] is None}
            self.database.add_catalog_entity(
                lookup["canonical_name"], domain=lookup["domain"], entity_kind=lookup["entity_kind"],
                category=lookup["category"], canonical_id=canonical_id, active=bool(lookup["active"]),
                source_reference_id=lookup["source_reference_id"], verification_status=lookup["verification_status"],
                **missing,
            )
            report.updated += int(bool(missing) or not conflicts)
            if conflicts:
                report.conflicts += conflicts
        self.database.connection.execute(
            "UPDATE catalog_entities SET source_payload_json=COALESCE(source_payload_json, ?) WHERE id=?",
            (_json(row["raw"]), entity_id),
        )
        self.database.connection.commit()
        self.database.add_provenance(
            entity_type="catalog_entity", entity_id=entity_id, source_reference_id=report.source_reference_id,
            verification_status=row["verification_status"], evidence_note=row["notes"], observed_at=row["observed_at"],
            source_record_key=row["source_record_key"], effective_from=row["effective_from"], effective_to=row["effective_to"],
        )
        self._record_field_evidence(entity_id, row, incoming, report.source_reference_id)
        for alias, locale, primary in self._aliases(row):
            self.database.add_catalog_alias(entity_id, alias, locale=locale, is_primary=primary,
                                            verification_status=row["verification_status"], source_reference_id=report.source_reference_id)
            report.aliases += 1
        evidence = row["visual_evidence"]
        if isinstance(evidence, Mapping):
            evidence = [evidence]
        evidence = list(evidence or [])
        if row["icon_key"] or row["icon_hash"]:
            evidence.insert(0, {"type": "icon", "key": row["icon_key"], "hash": row["icon_hash"]})
        for item in evidence:
            if isinstance(item, str):
                item = {"key": item}
            if isinstance(item, Mapping):
                self.database.add_catalog_visual_evidence(entity_id, evidence_type=str(item.get("type", "visual")),
                                                          evidence_key=item.get("key"), evidence_hash=item.get("hash"),
                                                          evidence=dict(item), locale=item.get("locale"),
                                                          verification_status=row["verification_status"], source_reference_id=report.source_reference_id,
                                                          effective_at=row["effective_from"])
                report.visual_evidence += 1

    def _record_conflicts(self, existing: Mapping[str, Any], incoming: Mapping[str, Any], canonical_id: str,
                          row: Mapping[str, Any], report: CatalogImportReport, *, catch: bool = True) -> int:
        count = 0
        for field, value in incoming.items():
            if value is None:
                continue
            old = existing[field] if field in existing.keys() else None
            if old is not None and not same_source_value(field, old, value):
                self.database.connection.execute(
                    """INSERT INTO catalog_conflicts
                       (catch_entity_id, canonical_id, field_name, existing_value, incoming_value,
                        source_reference_id, source_record_key, detected_at, resolution_reason)
                       VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now'), ?)""",
                    (existing["id"] if catch else None, canonical_id, field, str(old), str(value),
                     report.source_reference_id, row["source_record_key"],
                     f"Giá trị mới của {field} khác dữ liệu đã lưu. Chưa có bằng chứng để ưu tiên một giá trị."),
                )
                count += 1
        if catch and count:
            self.database.connection.execute("UPDATE catch_entities SET verification_status='conflict' WHERE id=?", (existing["id"],))
        self.database.connection.commit()
        return count

    def _fill_missing(
        self,
        entity_id: int,
        existing: Mapping[str, Any],
        incoming: Mapping[str, Any],
        row: Mapping[str, Any],
        source_reference_id: int | None,
    ) -> bool:
        assignments: list[str] = []
        values: list[Any] = []
        for field, value in incoming.items():
            if value is not None and field in existing.keys() and existing[field] is None:
                assignments.append(f"{field}=?")
                values.append(value)
        if assignments:
            values.append(entity_id)
            self.database.connection.execute(f"UPDATE catch_entities SET {', '.join(assignments)}, updated_at=datetime('now') WHERE id=?", values)
            self.database.connection.commit()
        changed = bool(assignments)

        # ``fish`` is a legacy projection retained for compatibility with the
        # original query API.  Keep it lossless with the canonical
        # ``catch_entities`` row when a later owner export fills a nullable
        # field, and repair a missing projection created by older imports.
        if row.get("category") == "fish":
            canonical_name = str(existing["canonical_name"] or row["name"])
            fish = self.database.connection.execute(
                "SELECT * FROM fish WHERE lower(canonical_name)=lower(?)", (canonical_name,)
            ).fetchone()
            if fish is None:
                fields = {key: value for key, value in incoming.items() if value is not None}
                fields.update({
                    "canonical_id": existing["canonical_id"],
                    "source_reference_id": source_reference_id,
                    "verification_status": row.get("verification_status"),
                    "notes": row.get("notes"),
                })
                self.database.add_fish(canonical_name, **fields)
                changed = True
            else:
                fish_columns = {item[1] for item in self.database.connection.execute("PRAGMA table_info(fish)")}
                fish_updates = [
                    (field, value) for field, value in incoming.items()
                    if value is not None and field in fish_columns and fish[field] is None
                ]
                if fish_updates:
                    fish_values = [value for _, value in fish_updates]
                    fish_values.append(int(fish["id"]))
                    self.database.connection.execute(
                        f"UPDATE fish SET {', '.join(f'{field}=?' for field, _ in fish_updates)}, updated_at=datetime('now') WHERE id=?",
                        fish_values,
                    )
                    self.database.connection.commit()
                    changed = True
        return changed

    def _preserve_raw(self, entity_id: int, row: Mapping[str, Any]) -> None:
        payload = _json(row["raw"])
        self.database.connection.execute(
            "UPDATE catch_entities SET source_payload_json=COALESCE(source_payload_json, ?) WHERE id=?",
            (payload, entity_id),
        )
        if row.get("category") == "fish":
            self.database.connection.execute(
                """UPDATE fish SET source_payload_json=COALESCE(source_payload_json, ?)
                   WHERE canonical_name=(SELECT canonical_name FROM catch_entities WHERE id=?)""",
                (payload, entity_id),
            )
        self.database.connection.commit()

    @staticmethod
    def _aliases(row: Mapping[str, Any]) -> list[tuple[str, str | None, bool]]:
        result: list[tuple[str, str | None, bool]] = []
        if row.get("name_locale"):
            result.append((str(row["name"]), str(row["name_locale"]), True))
        if row.get("name_vi"):
            result.append((str(row["name_vi"]), "vi", True))
        for key, locale in (("aliases", row.get("locale")), ("aliases_vi", "vi")):
            values = row.get(key) or ()
            if isinstance(values, (str, Mapping)):
                values = [values]
            for value in values:
                if isinstance(value, Mapping):
                    alias = _nonempty(value.get("alias") or value.get("name") or value.get("value"))
                    alias_locale = value.get("locale") or locale
                    primary = bool(value.get("is_primary", False))
                else:
                    alias, alias_locale, primary = _nonempty(value), locale, False
                if alias:
                    result.append((str(alias), alias_locale, primary))
        localized = row.get("localized_names") or {}
        if isinstance(localized, Mapping):
            for locale, value in localized.items():
                if _nonempty(value):
                    result.append((str(value), str(locale), False))
        return result


class AmbiguousCatalogIdentity(ValueError):
    """A source row matched more than one existing canonical identity."""


def validate_catalog(database: LocalDatabase) -> CatalogCompletenessReport:
    """Return a deterministic completeness report across every catalog domain."""
    rows = [dict(row) for row in database.connection.execute("SELECT * FROM catch_entities ORDER BY id")]
    # Fish/shore rows are mirrored into the domain-neutral table for querying;
    # deduplicate by canonical_id so completeness remains a source-row count.
    seen = {row.get("canonical_id") for row in rows}
    rows.extend(
        dict(row) for row in database.connection.execute("SELECT * FROM catalog_entities ORDER BY id")
        if row["canonical_id"] not in seen
    )
    report = _completeness(rows)
    return CatalogCompletenessReport(report.total, report.complete, report.missing_required,
                                     report.warnings, validate_creature_catalog(database.connection))


__all__ = ["CatalogCompletenessReport", "CatalogImportReport", "CatalogImporter", "ImportIssue", "validate_catalog"]
