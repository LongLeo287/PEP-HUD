# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recover explicitly sourced quality fields from the tool's catalog snapshots."""

from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
from urllib.parse import urlsplit

from .catalog_audit import rarity_token
from .database import LocalDatabase, _now, canonical_id_for


_GAMETA = "https://gameta.gg/petit-planet/vi/"
_LISTINGS = {"fish": "fish", "shore-creatures": "shore_creatures", "flowers": "flowers", "trees": "trees"}
_COLORS = {"grey", "purple", "gold", "prismatic"}
_HARVEST_LABELS = (
    "Cây Trồng Vua Rực Rỡ", "Cây Trồng Vua Mộng Ảo", "Còi cọc", "Kỳ lạ", "Mập mạp", "Thường",
)


def _crop_variants(record):
    rows = (record.get("source_payload") or {}).get("table_rows", ())
    for row in rows:
        if len(row) != 4 or row[0] or not row[2].isdecimal():
            continue
        for label in _HARVEST_LABELS:
            if row[1].endswith(" " + label):
                name = row[1][:-(len(label) + 1)].strip()
                if name:
                    yield name, label
                break


def _record_field(connection, entity_id, field, value, snapshot, record_key):
    connection.execute(
        """INSERT OR IGNORE INTO catalog_field_provenance
           (entity_type, entity_id, field_name, value_json, source_snapshot_id, source_url,
            source_record_key, verification_status, recorded_at)
           VALUES ('catalog_entity', ?, ?, ?, ?, ?, ?, 'community', ?)""",
        (entity_id, field, json.dumps(value, ensure_ascii=False), snapshot["id"], snapshot["source_url"],
         record_key, _now()),
    )


def reconcile_snapshot_tiers(database: LocalDatabase) -> dict[str, int]:
    """Fill missing tiers by exact source record, never by icon or numeric tile position."""
    connection = database.connection
    sources = connection.execute(
        """SELECT * FROM source_snapshots WHERE source_url LIKE ? AND http_status=200
           AND verification_status IN ('observed','verified','community')""",
        (_GAMETA + "%",),
    ).fetchall()
    candidates = defaultdict(list)
    variants = defaultdict(list)
    for snapshot in sources:
        url = snapshot["source_url"]
        path = url.removeprefix(_GAMETA).strip("/")
        if path not in _LISTINGS and not (path.startswith("crops/") and path.count("/") == 1):
            continue
        raw = snapshot["snapshot_json"]
        if hashlib.sha256(raw.encode("utf-8")).hexdigest() != snapshot["sha256"]:
            continue
        for record in json.loads(raw).get("records", ()):
            record_key = record.get("canonical_id") or record.get("source_url")
            if path in _LISTINGS:
                card = (record.get("source_payload") or {}).get("listing", {})
                color = card.get("rarity")
                if (color in _COLORS and record.get("domain") == _LISTINGS[path]
                        and record.get("source_url", "").startswith(url)
                        and (path != "trees" or record["source_url"] == url + "wildgrass/")):
                    name = record.get("name")
                    if record_key and name:
                        candidates[record_key, name, _LISTINGS[path]].append(
                            (f"q-{color}", snapshot, record["source_url"]),
                        )
            elif record.get("domain") == "crops" and record.get("source_url") == url:
                for name, label in _crop_variants(record):
                    variants[name].append((label, snapshot, record_key))
    counts = Counter()
    with connection:
        for (key, name, domain), evidence in candidates.items():
            if len({value for value, _, _ in evidence}) != 1:
                continue
            if domain == "flowers":
                # A species URL covers several named cultivars with different
                # tiers. Match exact names, or give each new cultivar its own ID.
                flowers = connection.execute(
                    """SELECT canonical_id FROM catalog_entities WHERE domain='flowers'
                       AND canonical_name=? AND active=1""", (name,),
                ).fetchall()
                if len(flowers) > 1:
                    continue
                if flowers:
                    key = flowers[0]["canonical_id"]
                else:
                    now = _now()
                    key = canonical_id_for(name, "flowers")
                    connection.execute(
                        """INSERT OR IGNORE INTO catalog_entities
                           (canonical_id, canonical_name, domain, entity_kind, category,
                            verification_status, source_reference_id, created_at, updated_at)
                           VALUES (?, ?, 'flowers', 'flower', 'flowers', 'community', ?, ?, ?)""",
                        (key, name, evidence[0][1]["source_reference_id"], now, now),
                    )
            entity = connection.execute(
                """SELECT id, domain, rarity, canonical_name FROM catalog_entities
                   WHERE canonical_id=? AND canonical_name=? AND domain=? AND active=1
                   AND verification_status IN ('community','verified','observed')""",
                (key, name, domain),
            ).fetchone()
            if not entity:
                continue
            value = evidence[0][0]
            if entity["rarity"] is None:
                connection.execute("UPDATE catalog_entities SET rarity=?, updated_at=? WHERE id=?",
                                   (value, _now(), entity["id"]))
                connection.execute("UPDATE catch_entities SET rarity=?, updated_at=? WHERE canonical_id=? AND rarity IS NULL",
                                   (value, _now(), key))
                if entity["domain"] == "fish":
                    connection.execute("UPDATE fish SET rarity=?, updated_at=? WHERE canonical_name=? AND rarity IS NULL",
                                       (value, _now(), entity["canonical_name"]))
                counts[entity["domain"]] += 1
            if entity["rarity"] is None or rarity_token(entity["rarity"]) == rarity_token(value):
                for _, snapshot, source_key in evidence:
                    _record_field(connection, entity["id"], "rarity", value, snapshot, f"{source_key}#{name}")
        for name, evidence in variants.items():
            if len({label for label, _, _ in evidence}) != 1:
                continue
            label, snapshot, _ = evidence[0]
            matches = connection.execute(
                "SELECT id, rank FROM catalog_entities WHERE domain='crops' AND canonical_name=? AND active=1",
                (name,),
            ).fetchall()
            if len(matches) > 1 or (matches and matches[0]["rank"] not in (None, label)):
                continue
            if matches:
                entity_id = matches[0]["id"]
                cursor = connection.execute(
                    "UPDATE catalog_entities SET rank=?, updated_at=? WHERE id=? AND rank IS NULL",
                    (label, _now(), entity_id),
                )
            else:
                now = _now()
                cursor = connection.execute(
                    """INSERT OR IGNORE INTO catalog_entities
                       (canonical_id, canonical_name, domain, entity_kind, category, rank,
                        verification_status, source_reference_id, created_at, updated_at)
                       VALUES (?, ?, 'crops', 'crop_harvest', 'crops', ?, 'community', ?, ?, ?)""",
                    (canonical_id_for(name, "crops"), name, label, snapshot["source_reference_id"], now, now),
                )
                if not cursor.rowcount:
                    continue
                entity_id = cursor.lastrowid
            if cursor.rowcount:
                counts["crops"] += cursor.rowcount
            for _, snapshot, source_key in evidence:
                _record_field(connection, entity_id, "rank", label, snapshot, source_key)
    return dict(counts)


def import_tier_facts(database: LocalDatabase, bundle: dict) -> dict[str, int]:
    """Import reviewed item facts and preserve the cited revision in the snapshot."""
    connection = database.connection
    counts = Counter()
    with connection:
        for source in bundle["sources"]:
            url = source["url"]
            if urlsplit(url).scheme != "https":
                raise ValueError("Tier source requires an HTTPS URL")
            raw = json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            now = _now()
            reference = connection.execute(
                "SELECT id FROM source_references WHERE url=? ORDER BY id LIMIT 1", (url,),
            ).fetchone()
            if reference:
                reference_id = reference["id"]
            else:
                reference_id = connection.execute(
                    """INSERT INTO source_references(kind, url, title, publisher, captured_at,
                       owner_provided, notes, created_at) VALUES ('website_reference', ?, ?, ?, ?, 0, ?, ?)""",
                    (url, source["title"], urlsplit(url).netloc, source["retrieved_at"],
                     f"Community; license: {source['license']}", now),
                ).lastrowid
            connection.execute(
                """INSERT OR IGNORE INTO source_snapshots(source_reference_id, source_url, page_identity, retrieved_at,
                   snapshot_json, sha256, parser_version, verification_status)
                   VALUES (?, ?, ?, ?, ?, ?, 'reviewed-tier-facts-v1', 'community')""",
                (reference_id, url, source.get("revision") or urlsplit(url).path, source["retrieved_at"], raw, digest),
            )
            snapshot = connection.execute(
                "SELECT id, source_url FROM source_snapshots WHERE source_url=? AND sha256=?",
                (url, digest),
            ).fetchone()
            for row in source["items"]:
                domain, name = row["domain"], row["name"]
                if domain not in {"wood", "shells", "fruits"}:
                    raise ValueError(f"Unsupported tier facts domain: {domain}")
                rank = row.get("rank")
                if rank is not None and rarity_token(rank) is None:
                    raise ValueError(f"Unsupported source rank: {rank}")
                key = canonical_id_for(name, domain)
                connection.execute(
                    """INSERT OR IGNORE INTO catalog_entities
                       (canonical_id, canonical_name, domain, entity_kind, category, source_numeric_id, rank,
                        verification_status, source_reference_id, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'community', ?, ?, ?)""",
                    (key, name, domain, domain, domain, row.get("item_id"), rank, reference_id, now, now),
                )
                entity = connection.execute(
                    "SELECT id, rank FROM catalog_entities WHERE canonical_id=? AND active=1", (key,),
                ).fetchone()
                if not entity:
                    continue
                source_key = str(row["item_id"]) if row.get("item_id") is not None else name
                _record_field(connection, entity["id"], "name", name, snapshot, source_key)
                if rank is not None:
                    if entity["rank"] is None:
                        connection.execute("UPDATE catalog_entities SET rank=?, updated_at=? WHERE id=?",
                                           (rank, now, entity["id"]))
                    if entity["rank"] in (None, rank):
                        _record_field(connection, entity["id"], "rank", rank, snapshot, source_key)
                counts[domain] += 1
        for domain, reason in bundle.get("gaps", {}).items():
            connection.execute(
                "INSERT OR IGNORE INTO catalog_gaps(domain,status,reason,updated_at) VALUES (?,'partial',?,?)",
                (domain, reason, _now()),
            )
    return dict(counts)
