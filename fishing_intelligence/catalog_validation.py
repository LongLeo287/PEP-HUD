# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Read-only structural and provenance validation for creature catalog facts."""

from collections import Counter, defaultdict
from datetime import datetime
import json

from .catalog_terms import (
    CONDITION_FIELDS, CREATURE_TIERS, clock_range, clock_value, creature_tier, creature_zone_code,
    same_source_value, term_label, text_key,
)


_FIELDS = (
    "game_item_id", "habitat", "appearance_place", "region", *CONDITION_FIELDS,
    "server_time_start", "server_time_end", "rarity", "quality_label", "tier_color", "special_variant", "scientific_name",
)
_TRUSTED = {"observed", "verified", "community"}
_CREATURES_SQL = "'fish','insects','shore_creatures'"


def validate_creature_catalog(connection) -> dict:
    """Check canonical active rows and report unresolved fields separately."""
    issues = defaultdict(list)
    gaps = defaultdict(Counter)
    counts = defaultdict(Counter)
    integrity = [row[0] for row in connection.execute("PRAGMA quick_check")]
    if integrity != ["ok"]:
        issues["integrity"].extend(integrity)
    issues["foreign_keys"].extend(tuple(row) for row in connection.execute("PRAGMA foreign_key_check"))
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_schema WHERE type='table'")}

    rows = [dict(row) for row in connection.execute(
        f"SELECT * FROM catalog_entities WHERE active=1 AND domain IN ({_CREATURES_SQL}) ORDER BY canonical_id"
    )]
    all_ids = connection.execute("SELECT * FROM catalog_entities WHERE active=1 ORDER BY canonical_id")
    game_ids, source_ids = defaultdict(list), defaultdict(list)
    for row in map(dict, all_ids):
        if row.get("game_item_id") is not None:
            identity = row["game_item_id"]
            game_ids[identity].append(row["canonical_id"])
            if type(identity) is not int or identity <= 0:
                issues["invalid_game_item_id"].append(row["canonical_id"])
        if row.get("source_numeric_id") is not None and row.get("source_reference_id") is not None:
            source_ids[row["domain"], row["source_reference_id"], row["source_numeric_id"]].append(row["canonical_id"])
    issues["duplicate_game_item_id"].extend(
        {"id": key, "entities": items} for key, items in game_ids.items() if len(items) > 1
    )
    repeated_source_numbers = [{"id": key, "entities": items}
                               for key, items in source_ids.items() if len(items) > 1]

    claimed = defaultdict(list)
    claims_by_snapshot = defaultdict(list)
    if "catalog_field_provenance" in tables:
        for claim in connection.execute(
            f"""SELECT p.*, s.source_url AS snapshot_url FROM catalog_field_provenance p
                JOIN catalog_entities e ON e.id=p.entity_id AND p.entity_type='catalog_entity'
                LEFT JOIN source_snapshots s ON s.id=p.source_snapshot_id
                WHERE e.active=1 AND e.domain IN ({_CREATURES_SQL})"""
        ):
            if claim["verification_status"] not in _TRUSTED:
                continue
            if claim["source_snapshot_id"] is not None and claim["snapshot_url"] != claim["source_url"]:
                issues["field_source_mismatch"].append(claim["id"])
                continue
            if (not claim["source_url"] or not claim["source_record_key"]
                or claim["source_record_key"].startswith("zone-normalization:orphan-catch:")):
                continue
            try:
                value = json.loads(claim["value_json"])
            except (ValueError, TypeError):
                issues["invalid_provenance_json"].append(claim["id"])
                continue
            claimed[claim["entity_id"], claim["field_name"]].append(value)
            claims_by_snapshot[claim["entity_id"], claim["field_name"], claim["source_snapshot_id"]].append(value)

    if "catalog_zones" in tables:
        for zone in connection.execute(
            """SELECT z.*,s.source_url AS snapshot_url FROM catalog_zones z
               LEFT JOIN source_snapshots s ON s.id=z.source_snapshot_id"""
        ):
            if not zone["source_record_key"] or zone["source_url"] != zone["snapshot_url"]:
                issues["zone_registry_provenance"].append(zone["zone_code"])
            try:
                bounds = [datetime.fromisoformat(zone[key]) for key in ("active_from", "active_to") if zone[key]]
                if any(value.utcoffset() is None for value in bounds) or bounds != sorted(bounds):
                    raise ValueError
            except (TypeError, ValueError):
                issues["invalid_zone_dates"].append(zone["zone_code"])

    if "catalog_entity_availability" in tables:
        for row in connection.execute(
            """SELECT e.canonical_id, e.region, e.season AS entity_season, e.weather AS entity_weather,
                      e.time_reference AS entity_time, a.*, s.source_url AS snapshot_url
               FROM catalog_entity_availability a JOIN catalog_entities e ON e.id=a.catalog_entity_id
               LEFT JOIN source_snapshots s ON s.id=a.source_snapshot_id WHERE e.active=1"""
        ):
            location_claims = claims_by_snapshot[row["catalog_entity_id"], "region", row["source_snapshot_id"]]
            if (not row["source_record_key"] or row["source_url"] != row["snapshot_url"]
                or not any(same_source_value("region", row["region"], item) for item in location_claims)):
                issues["zone_provenance"].append(row["canonical_id"])
            if creature_zone_code(row["region"]) != row["zone_code"]:
                issues["zone_region_mismatch"].append(row["canonical_id"])
            for field, source in (("season", "entity_season"), ("weather", "entity_weather"),
                                  ("time_reference", "entity_time")):
                if not same_source_value(field, row[field], row[source]):
                    issues["zone_condition_mismatch"].append((row["canonical_id"], field))

    source_aliases = {row[0] for row in connection.execute(
        """SELECT DISTINCT a.catalog_entity_id FROM catalog_entity_aliases a JOIN catalog_entities e
           ON e.id=a.catalog_entity_id WHERE a.locale='vi' AND a.alias=e.canonical_name
            AND a.source_reference_id IS NOT NULL AND a.verification_status IN ('observed','verified','community')"""
    )}
    unresolved_quality = []
    for row in rows:
        domain, identity = row["domain"], row["canonical_id"]
        counts[domain]["active"] += 1
        for field in _FIELDS:
            if row.get(field) is None:
                gaps[domain][f"null:{field}"] += 1
            elif not any(same_source_value(field, row[field], raw) for raw in claimed[row["id"], field]):
                gaps[domain][f"provenance:{field}"] += 1
        if row["id"] not in source_aliases:
            gaps[domain]["provenance:vi_name"] += 1
        tier, label, color = (row.get(field) for field in ("rarity", "quality_label", "tier_color"))
        if tier is None and label is None and color is None:
            unresolved_quality.append(identity)
            counts[domain]["unresolved_quality"] += 1
        elif (key := creature_tier(tier)) is None or any(
            item is not None and text_key(item) != text_key(expected)
            for item, expected in zip((label, color), CREATURE_TIERS[key])
        ):
            issues["tier_quality_enum"].append(identity)
        else:
            counts[domain]["known_quality"] += 1
        for field in ("habitat", "appearance_place", *CONDITION_FIELDS):
            if row.get(field) is not None and term_label(field, row[field]) is None:
                issues["unmapped_dimension"].append((identity, field, row[field]))
        start, end = row.get("server_time_start"), row.get("server_time_end")
        if (start is None) != (end is None) or (
            start is not None and (clock_value(start) is None or clock_value(end) is None)
        ):
            issues["invalid_time_window"].append(identity)
        if (bounds := clock_range(row.get("time_reference"))) and start and end:
            if bounds != (clock_value(start), clock_value(end)):
                issues["invalid_time_window"].append(identity)

    return {
        "integrity": integrity, "issues": {key: items for key, items in sorted(issues.items()) if items},
        "domains": {key: dict(value) for key, value in sorted(counts.items())},
        "gaps": {key: dict(value) for key, value in sorted(gaps.items())},
        "unresolved_quality": unresolved_quality,
        "repeated_source_numbers": repeated_source_numbers,
    }
