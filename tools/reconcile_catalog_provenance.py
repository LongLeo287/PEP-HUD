# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Restore field evidence from the exact historical item snapshots offline."""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
import sqlite3
from tempfile import TemporaryDirectory

from fishing_intelligence.catalog_audit import audit_catalog
from fishing_intelligence.database import LocalDatabase


_RAW_FIELDS = ("habitat", "season", "weather", "region", "time_reference")
_DOMAIN_PATHS = {"fish": "fish", "insects": "bugs", "shore_creatures": "shore-creatures"}


def _digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def restore_creature_claims(connection, source_snapshots) -> Counter:
    """Match snapshot hash, URL, canonical ID and concrete field value."""
    archived = {(row["source_url"], row["sha256"]): row for row in source_snapshots}
    anchored = {}
    counts = Counter()
    entities = connection.execute(
        """SELECT * FROM catalog_entities WHERE active=1 AND canonical_id LIKE 'gameta:%'
           AND domain IN ('fish','insects','shore_creatures') ORDER BY canonical_id"""
    ).fetchall()
    for entity in entities:
        identity = entity["canonical_id"]
        slug = identity.rsplit(":", 1)[-1]
        url = f"https://gameta.gg/petit-planet/vi/{_DOMAIN_PATHS[entity['domain']]}/{slug}/"
        for local in connection.execute(
            "SELECT * FROM source_snapshots WHERE source_url=? ORDER BY id", (url,)
        ).fetchall():
            metadata = json.loads(local["snapshot_json"])
            historical_hash = metadata.get("historical_normalized_sha256", local["sha256"])
            original = archived.get((url, historical_hash))
            if original is None:
                continue
            if sha256(original["snapshot_json"].encode("utf-8")).hexdigest() != historical_hash:
                raise ValueError(f"Historical snapshot hash mismatch for {identity}")
            payload = json.loads(original["snapshot_json"])
            records = [row for row in payload.get("records", []) if row.get("canonical_id") == identity]
            if len(records) != 1 or records[0].get("name") != entity["canonical_name"]:
                continue
            record = records[0]
            if record.get("region") == entity["region"]:
                anchored[entity["id"]] = (local["id"], url, identity)
            for field in _RAW_FIELDS:
                value = record.get(field)
                if value is None or value != entity[field]:
                    continue
                # On legacy entries the same source snapshot already has a
                # claim but no record key. Repair only this exact value.
                existing = connection.execute(
                    """SELECT id, value_json, source_record_key FROM catalog_field_provenance
                       WHERE entity_type='catalog_entity' AND entity_id=? AND field_name=?
                         AND source_snapshot_id=? AND source_url=?""",
                    (entity["id"], field, local["id"], url),
                ).fetchone()
                if existing:
                    old_key = existing["source_record_key"]
                    if (not old_key or old_key.startswith("zone-normalization:orphan-catch:")) and existing["value_json"] == _json(value):
                        connection.execute("UPDATE catalog_field_provenance SET source_record_key=? WHERE id=?",
                                           (identity, existing["id"]))
                        counts["field_keys_repaired"] += 1
                    continue
                connection.execute(
                    """INSERT INTO catalog_field_provenance
                       (entity_type, entity_id, field_name, value_json, source_snapshot_id,
                        source_url, source_record_key, verification_status, recorded_at)
                       VALUES ('catalog_entity',?,?,?,?,?,?,?,?)""",
                    (entity["id"], field, _json(value), local["id"], url, identity,
                     local["verification_status"], local["retrieved_at"]),
                )
                counts["field_claims_added"] += 1
            break
        else:
            counts["identities_without_exact_historical_snapshot"] += 1

    for entity_id, (snapshot_id, source_url, record_key) in anchored.items():
        counts["zone_links_repaired"] += connection.execute(
            """UPDATE catalog_entity_availability SET source_snapshot_id=?, source_url=?, source_record_key=?
               WHERE catalog_entity_id=? AND (source_record_key IS NULL
                  OR source_record_key LIKE 'zone-normalization:orphan-catch:%')""",
            (snapshot_id, source_url, record_key, entity_id),
        ).rowcount
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("source", "historical", "manifest", "output", "out-manifest", "audit"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    args = parser.parse_args(argv)
    paths = [path.resolve() for path in vars(args).values()]
    if len(set(paths)) != len(paths):
        parser.error("inputs and outputs must all be different")
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    original_hash = _digest(args.source)
    if original_hash != manifest["catalog_sha256"]:
        parser.error("source catalog does not match its manifest")
    with LocalDatabase.open_catalog(args.historical) as historical:
        archive = historical.connection.execute("SELECT * FROM source_snapshots ORDER BY id").fetchall()
    with TemporaryDirectory(prefix="catalog-provenance-", dir=args.output.parent) as directory:
        staged = Path(directory) / "catalog.sqlite3"
        copyfile(args.source, staged)
        with LocalDatabase(staged) as database, database.connection:
            repairs = restore_creature_claims(database.connection, archive)
            if database.connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Invalid offline SQLite snapshot")
            if database.connection.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("Offline SQLite snapshot has dangling references")
            inventory = audit_catalog(database)
        staged.replace(args.output)
    manifest.update(snapshot_version="2026-12-19.1", catalog_sha256=_digest(args.output),
                    provenance_revision={"input_catalog_sha256": original_hash,
                                         "historical_database_sha256": _digest(args.historical),
                                         "counts": dict(repairs)})
    inventory["catalog_sha256"] = manifest["catalog_sha256"]
    inventory["provenance_revision"] = manifest["provenance_revision"]
    for path, value in ((args.out_manifest, manifest), (args.audit, inventory)):
        path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
    print(_json(manifest["provenance_revision"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
