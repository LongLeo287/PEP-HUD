# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apply the 2026-12-23 gather/materials multi-source reconciliation to catalog.sqlite3."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from fishing_intelligence.catalog_validation import validate_creature_catalog
from fishing_intelligence.catch_panel import _comparison_keys
from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase, canonical_id_for
from tools.build_catalog_snapshot import CatalogBuild, ROOT, digest, write_json

EVIDENCE_PATH = ROOT / "receipts" / "gather-catalog-evidence-20261223.json"
SNAPSHOT_VERSION = "2026-12-23.2"


def register_gather_sources(engine: CatalogBuild, evidence: dict) -> dict:
    """Register or reuse pinned 2026-12-23 gather web snapshots cleanly."""
    for key, meta in sorted(evidence["sources"].items()):
        prior = engine.db.execute(
            "SELECT * FROM source_snapshots WHERE page_identity=?", (key,)
        ).fetchall()
        if not prior:
            engine.register_sources({key: meta})
        elif (
            len(prior) == 1
            and prior[0]["source_url"] == meta["url"]
            and json.loads(prior[0]["snapshot_json"]).get("response_sha256") == meta["sha256"]
        ):
            engine.source_index[key] = prior[0]
        else:
            raise ValueError(f"Conflicting gather source snapshot: {key}")
    return {key: engine.source_index[key] for key in evidence["sources"]}


def apply_gather_reconciliation(db, evidence: dict) -> dict:
    """Idempotently add verified gatherable materials, aliases, prices, and provenance."""
    engine = CatalogBuild(db, evidence)
    engine.timestamp = evidence["timestamp"]
    sources = register_gather_sources(engine, evidence)

    # Also expose pre-existing pinned snapshots by page_identity
    for key in ("reconcile23-starseatools-handbook-json", "review20-BItemCfg", "review20-TextMapVI", "review20-TextMapEN"):
        row = db.execute("SELECT * FROM source_snapshots WHERE page_identity=?", (key,)).fetchone()
        if row is not None:
            sources[key] = row

    counts = Counter()

    def load_entity(canonical_id: str) -> dict | None:
        row = db.execute("SELECT * FROM catalog_entities WHERE canonical_id=? AND active=1", (canonical_id,)).fetchone()
        return dict(row) if row else None

    def ensure_alias(entity: dict, alias_value: str, locale: str, snapshot, record_key: str, *, primary: bool = False) -> None:
        exists = db.execute(
            """SELECT 1 FROM catalog_entity_aliases
               WHERE catalog_entity_id=? AND alias=? AND locale=?""",
            (entity["id"], alias_value, locale),
        ).fetchone()
        if not exists:
            db.execute(
                """INSERT INTO catalog_entity_aliases
                   (catalog_entity_id, alias, locale, is_primary, verification_status, source_reference_id)
                   VALUES (?, ?, ?, ?, 'community', ?)""",
                (entity["id"], alias_value, locale, int(primary), snapshot["source_reference_id"]),
            )
            counts[f"{entity['domain']}.alias:{locale}"] += 1
        engine.provenance(entity, "name" if primary else f"alias:{locale}:{alias_value}", alias_value, snapshot, record_key)

    def set_if_null(entity: dict, field: str, value, snapshot, record_key: str) -> None:
        if value is None:
            return
        current = entity[field]
        if current is None:
            db.execute(
                f"UPDATE catalog_entities SET {field}=?, updated_at=? WHERE id=?",
                (value, engine.timestamp, entity["id"]),
            )
            entity[field] = value
            counts[f"{entity['domain']}.{field}"] += 1
        elif current != value:
            raise ValueError(
                f"Existing {entity['canonical_id']}.{field}={current!r} disagrees with {value!r}"
            )
        engine.provenance(entity, field, value, snapshot, record_key)

    # 1. Add missing verified gatherable entities
    for item in evidence["new_entities"]:
        cid = item.get("canonical_id") or canonical_id_for(item["canonical_name"], item["domain"])
        snap = sources[item["primary_source"]]
        entity = load_entity(cid)
        if entity is None:
            db.execute(
                """INSERT INTO catalog_entities
                   (canonical_id, canonical_name, domain, entity_kind, category,
                    game_item_id, sell_value, verification_status, source_reference_id,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'community', ?, ?, ?)""",
                (
                    cid, item["canonical_name"], item["domain"], item["entity_kind"], item["category"],
                    item.get("game_item_id"), item.get("sell_value"),
                    snap["source_reference_id"], engine.timestamp, engine.timestamp,
                ),
            )
            entity = load_entity(cid)
            counts[f"{item['domain']}.new_entity"] += 1
        ensure_alias(entity, item["canonical_name"], "vi", snap, item["record_key"], primary=True)
        for alias_info in item.get("aliases", ()):
            asnap = sources[alias_info["source"]]
            ensure_alias(entity, alias_info["alias"], alias_info["locale"], asnap, alias_info["record_key"])
        if item.get("game_item_id") is not None:
            id_snap = sources[item.get("id_source", "reconcile23-starseatools-handbook-json")]
            # Clean up any prior review20-TextMapVI claim on game_item_id so review20 ID provenance stays exact
            db.execute(
                """DELETE FROM catalog_field_provenance
                   WHERE entity_type='catalog_entity' AND entity_id=? AND field_name='game_item_id'
                     AND source_snapshot_id IN (SELECT id FROM source_snapshots WHERE page_identity='review20-TextMapVI')""",
                (entity["id"],),
            )
            engine.provenance(entity, "game_item_id", item["game_item_id"], id_snap, item["record_key"])
        if item.get("sell_value") is not None:
            price_snap = sources[item.get("price_source", item["primary_source"])]
            engine.provenance(entity, "sell_value", item["sell_value"], price_snap, item["record_key"])

    # 2. Enrich existing gatherable entities (missing sell_value, clean aliases, multi-source provenance)
    for item in evidence["enrichments"]:
        entity = load_entity(item["canonical_id"])
        if entity is None:
            raise ValueError(f"Missing gather entity for enrichment: {item['canonical_id']}")
        if "sell_value" in item:
            snap = sources[item["sell_value_source"]]
            set_if_null(entity, "sell_value", item["sell_value"], snap, item["sell_value_record_key"])
        for alias_info in item.get("aliases", ()):
            asnap = sources[alias_info["source"]]
            ensure_alias(entity, alias_info["alias"], alias_info["locale"], asnap, alias_info["record_key"])
        for prov in item.get("provenance", ()):
            psnap = sources[prov["source"]]
            engine.provenance(entity, prov["field"], prov["value"], psnap, prov["record_key"])

    return dict(sorted(counts.items()))


def check_ocr_gather_and_fauna_collisions(db) -> dict[str, list[str]]:
    """Verify zero accent-stripped OCR collisions across active fauna and active gather items."""
    from fishing_intelligence.activity import ActivityBannerRecognizer

    by_key: dict[str, set[str]] = defaultdict(set)
    # 1. Active fauna
    for row in db.execute(
        """SELECT id, canonical_id, canonical_name FROM catalog_entities
           WHERE active=1 AND domain IN ('fish', 'shore_creatures', 'insects')"""
    ).fetchall():
        for key in _comparison_keys(row["canonical_name"]):
            by_key[key].add(row["canonical_id"])
        for alias_row in db.execute(
            "SELECT alias FROM catalog_entity_aliases WHERE catalog_entity_id=?", (row["id"],)
        ):
            for key in _comparison_keys(alias_row["alias"]):
                by_key[key].add(row["canonical_id"])

    # 2. Active gatherable rewards (as admitted by ActivityBannerRecognizer)
    gather_rows = db.execute(
        """SELECT id, canonical_id, canonical_name, domain, entity_kind, category
           FROM catalog_entities
           WHERE active=1 AND domain IN ('wood', 'materials', 'shells', 'fruits', 'flowers', 'crops', 'weeds', 'trees')"""
    ).fetchall()
    for row in gather_rows:
        rdict = dict(row)
        aliases = [
            a["alias"] for a in db.execute(
                "SELECT alias FROM catalog_entity_aliases WHERE catalog_entity_id=? AND verification_status NOT IN ('stale','conflict')",
                (row["id"],),
            )
        ]
        names = (row["canonical_name"], *aliases)
        groups = ActivityBannerRecognizer._gather_categories(rdict, names)
        if not groups:
            continue
        for label in names:
            for key in _comparison_keys(label):
                by_key[key].add(row["canonical_id"])
    return {key: sorted(cids) for key, cids in by_key.items() if len(cids) > 1}


def verify_gather_database(db_path: Path) -> dict:
    """Run integrity, FK, creature validation, ambiguity, and OCR collision checks."""
    with LocalDatabase(db_path, read_only=True) as database:
        conn = database.connection
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise ValueError(f"PRAGMA integrity_check failed: {integrity}")
        fks = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fks:
            raise ValueError(f"PRAGMA foreign_key_check failed: {fks}")
        checks = validate_creature_catalog(conn)
        if checks["issues"]:
            raise ValueError(f"validate_creature_catalog issues: {checks['issues']}")
        if checks["unresolved_quality"]:
            raise ValueError(f"Unresolved quality: {checks['unresolved_quality']}")
        ambiguous = database.ambiguous_catalog_ids()
        if ambiguous:
            raise ValueError(f"Ambiguous catalog IDs: {ambiguous}")
        collisions = check_ocr_gather_and_fauna_collisions(conn)
        if collisions:
            raise ValueError(f"OCR gather/fauna collisions found: {collisions}")
        unresolved = conn.execute(
            "SELECT count(*) FROM catalog_conflicts WHERE resolution='unresolved'"
        ).fetchone()[0]
        if unresolved != 0:
            raise ValueError(f"Expected 0 unresolved conflicts, found {unresolved}")
        gather_domain_counts = {
            row["domain"]: row["c"]
            for row in conn.execute(
                """SELECT domain, count(*) c FROM catalog_entities
                   WHERE active=1 AND domain IN ('wood','materials','shells','fruits','crops','flowers')
                   GROUP BY domain ORDER BY domain"""
            )
        }
        return {
            "integrity": integrity,
            "foreign_keys": len(fks),
            "unresolved_conflicts": unresolved,
            "ocr_collisions": len(collisions),
            "ambiguous_catalog_ids": len(ambiguous),
            "gather_domain_counts": gather_domain_counts,
        }


def run_gather_reconciliation(
    catalog_path: Path = BUNDLED_CATALOG,
    manifest_path: Path = SOURCE_MANIFEST,
    evidence_path: Path = EVIDENCE_PATH,
) -> dict:
    evidence_raw = evidence_path.read_bytes()
    evidence = json.loads(evidence_raw)
    evidence_sha = hashlib.sha256(evidence_raw).hexdigest()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    before_sha = digest(catalog_path.read_bytes())
    if before_sha != manifest["catalog_sha256"]:
        raise ValueError(
            f"Catalog SHA-256 mismatch before gather reconciliation: {before_sha} != {manifest['catalog_sha256']}"
        )

    with TemporaryDirectory(prefix="catalog-gather23-", dir=catalog_path.parent) as tmp:
        staged = Path(tmp) / "catalog.sqlite3"
        shutil.copyfile(catalog_path, staged)
        with LocalDatabase(staged) as database, database.connection:
            first_counts = apply_gather_reconciliation(database.connection, evidence)
            start_changes = database.connection.total_changes
            replay_counts = apply_gather_reconciliation(database.connection, evidence)
            if replay_counts or database.connection.total_changes != start_changes:
                raise ValueError(
                    f"Gather reconciliation is not idempotent: replay={replay_counts}, "
                    f"changes={database.connection.total_changes - start_changes}"
                )
        verification = verify_gather_database(staged)
        staged.replace(catalog_path)

    after_sha = digest(catalog_path.read_bytes())
    manifest["snapshot_version"] = SNAPSHOT_VERSION
    manifest["catalog_sha256"] = after_sha
    manifest["sources"].update(evidence["sources"])
    prior_rev = manifest.get("gather_materials_revision") or {}
    merged_counts = dict(prior_rev.get("counts") or {})
    for k, v in first_counts.items():
        merged_counts[k] = merged_counts.get(k, 0) + v
    manifest["gather_materials_revision"] = {
        "date": evidence["reconciliation_date"],
        "evidence_path": "receipts/gather-catalog-evidence-20261223.json",
        "evidence_sha256": evidence_sha,
        "input_catalog_sha256": prior_rev.get("input_catalog_sha256", before_sha),
        "counts": dict(sorted(merged_counts.items())),
        "verification": verification,
    }
    write_json(manifest_path, manifest)
    return {
        "before_sha256": before_sha,
        "after_sha256": after_sha,
        "counts": first_counts,
        "verification": verification,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, default=BUNDLED_CATALOG)
    parser.add_argument("--manifest", type=Path, default=SOURCE_MANIFEST)
    parser.add_argument("--evidence", type=Path, default=EVIDENCE_PATH)
    args = parser.parse_args(argv)
    summary = run_gather_reconciliation(args.catalog, args.manifest, args.evidence)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
