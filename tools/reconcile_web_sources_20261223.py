# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apply the 2026-12-23 multi-source web reconciliation to the bundled catalog."""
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
from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase
from tools.build_catalog_snapshot import CatalogBuild, ROOT, digest, write_json

EVIDENCE_PATH = ROOT / "receipts" / "catalog-reconciliation-evidence-20261223.json"
SNAPSHOT_VERSION = "2026-12-23.1"

UPDATED_GAPS = {
    "fish": (
        "reconcile23-starseatools-en-json",
        "139 cá active có ID. Đã phân xử 8 xung đột sinh cảnh và 3 xung đột mùa bằng đối chiếu đa nguồn "
        "(Gameta, StarSeaTools, PetitPlanet.life). Còn 11 loài thiếu tên khoa học đồng thuận và chưa có hệ số giá Vàng rực rỡ xác minh.",
    ),
    "shore_creatures": (
        "reconcile23-gameta-shore-vi",
        "82 sinh vật active có ID. Đã phân xử toàn bộ 50 xung đột sinh cảnh (Vùng ven biển / Vùng Triều) và 6 xung đột mùa "
        "bằng đối chiếu đa nguồn (Gameta, PetitPlanet.life, StarSeaTools). Còn 3 loài thiếu tên khoa học đồng thuận và chưa có hệ số giá Vàng rực rỡ xác minh.",
    ),
}


def register_reconciliation_sources(engine: CatalogBuild, evidence: dict) -> dict:
    """Register or reuse the pinned 2026-12-23 web snapshots cleanly."""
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
            raise ValueError(f"Conflicting reconciliation source snapshot: {key}")
    return {key: engine.source_index[key] for key in evidence["sources"]}


def apply_reconciliation(db, evidence: dict) -> dict:
    """Apply all verified conflict resolutions and non-fauna enrichments idempotently."""
    engine = CatalogBuild(db, evidence)
    engine.timestamp = evidence["timestamp"]
    sources = register_reconciliation_sources(engine, evidence)
    entities = {
        row["canonical_id"]: dict(row)
        for row in db.execute("SELECT * FROM catalog_entities ORDER BY id")
    }
    counts = Counter()

    def ensure_alias(entity: dict, alias_value: str, locale: str, snapshot, record_key: str) -> None:
        exists = db.execute(
            """SELECT 1 FROM catalog_entity_aliases
               WHERE catalog_entity_id=? AND alias=? AND locale=?""",
            (entity["id"], alias_value, locale),
        ).fetchone()
        if not exists:
            db.execute(
                """INSERT INTO catalog_entity_aliases
                   (catalog_entity_id, alias, locale, is_primary, verification_status, source_reference_id)
                   VALUES (?, ?, ?, 0, 'community', ?)""",
                (entity["id"], alias_value, locale, snapshot["source_reference_id"]),
            )
            counts[f"{entity['domain']}.alias:{locale}"] += 1
        engine.provenance(entity, f"alias:{locale}:{alias_value}", alias_value, snapshot, record_key)

    def set_if_null(entity: dict, field: str, value, snapshot, record_key: str) -> None:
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

    # 1. Resolve all 67 fauna habitat/season conflicts
    for item in evidence["conflict_resolutions"]:
        conflict = db.execute(
            "SELECT * FROM catalog_conflicts WHERE id=?", (item["conflict_id"],)
        ).fetchone()
        if conflict is None:
            raise ValueError(f"Missing conflict id={item['conflict_id']}")
        if (
            conflict["canonical_id"] != item["canonical_id"]
            or conflict["field_name"] != item["field_name"]
        ):
            raise ValueError(f"Conflict mismatch for id={item['conflict_id']}")
        entity = entities[item["canonical_id"]]
        if entity[item["field_name"]] != item["resolved_value"]:
            raise ValueError(
                f"Entity value mismatch for {item['canonical_id']}.{item['field_name']}: "
                f"{entity[item['field_name']]!r} != {item['resolved_value']!r}"
            )
        if conflict["resolution"] != item["resolution"] or conflict["resolution_reason"] != item["resolution_reason"]:
            db.execute(
                """UPDATE catalog_conflicts
                   SET resolution=?, resolution_reason=?
                   WHERE id=?""",
                (item["resolution"], item["resolution_reason"], item["conflict_id"]),
            )
            counts[f"resolved:{item['domain']}:{item['field_name']}"] += 1
        for src_key in item["supporting_sources"]:
            snap = sources[src_key]
            record_key = f"{item['canonical_id']}#reconcile23:{item['field_name']}:sha256={item['gameta_detail_sha256'][:16]}"
            engine.provenance(entity, item["field_name"], item["resolved_value"], snap, record_key)

    # 2. Update catalog_gaps notes for fish & shore_creatures
    for domain, (src_key, note) in UPDATED_GAPS.items():
        ref_id = sources[src_key]["source_reference_id"]
        cur = db.execute(
            "SELECT reason, source_reference_id FROM catalog_gaps WHERE domain=?", (domain,)
        ).fetchone()
        if cur and (cur["reason"] != note or cur["source_reference_id"] != ref_id):
            db.execute(
                """UPDATE catalog_gaps SET reason=?, source_reference_id=?, updated_at=?
                   WHERE domain=?""",
                (note, ref_id, engine.timestamp, domain),
            )
            counts["gaps_updated"] += 1

    # 3. Crops: 153 EN aliases + 4 crop_family buy_value (seedCost)
    crops_en_snap = sources["reconcile23-gameta-crops-en"]
    textmap_en_snap = db.execute(
        "SELECT * FROM source_snapshots WHERE page_identity='review20-TextMapEN'"
    ).fetchone()
    review_evidence_path = ROOT / "receipts" / "catalog-review-evidence-20261220.json"
    review_identities = (
        json.loads(review_evidence_path.read_bytes()).get("identities", {})
        if review_evidence_path.exists()
        else {}
    )
    for cid, info in sorted(evidence["crop_en_aliases"].items()):
        entity = entities[cid]
        ensure_alias(entity, info["en_alias"], "en", crops_en_snap, info["record_key"])
        gid = entity.get("game_item_id")
        if textmap_en_snap is not None and gid is not None:
            ident = review_identities.get(str(gid))
            if ident and ident.get("en") == info["en_alias"] and ident.get("textid_name"):
                engine.provenance(
                    entity,
                    f"alias:en:{info['en_alias']}",
                    info["en_alias"],
                    textmap_en_snap,
                    ident["textid_name"],
                )

    sst_en_snap = sources["reconcile23-starseatools-en-json"]
    for cid, info in sorted(evidence["crop_family_seed_costs"].items()):
        set_if_null(entities[cid], "buy_value", info["buy_value"], sst_en_snap, info["record_key"])

    # 4. Flowers: 42 flower_seed sell_value + 21 buy_value
    sst_hb_snap = sources["reconcile23-starseatools-handbook-json"]
    for cid, info in sorted(evidence["flower_seed_prices"].items()):
        entity = entities[cid]
        set_if_null(entity, "sell_value", info["sell_value"], sst_hb_snap, info["record_key"])
        if "buy_value" in info:
            set_if_null(entity, "buy_value", info["buy_value"], sst_hb_snap, info["buy_record_key"])

    # 5. Recipes: 167 EN aliases + 308 sell_value
    recipes_en_snap = sources["reconcile23-gameta-recipes-en"]
    for cid, info in sorted(evidence["recipe_en_aliases"].items()):
        ensure_alias(entities[cid], info["en_alias"], "en", recipes_en_snap, info["record_key"])

    for cid, info in sorted(evidence["recipe_sell_values"].items()):
        set_if_null(entities[cid], "sell_value", info["sell_value"], sst_en_snap, info["record_key"])

    # 6. Neighbors: Frostia VI alias
    for cid, info in sorted(evidence["neighbor_aliases"].items()):
        ensure_alias(entities[cid], info["alias"], info["locale"], sources[info["source"]], info["record_key"])

    return dict(sorted(counts.items()))


def check_ocr_fauna_collisions(db) -> dict[str, list[str]]:
    """Verify zero accent-stripped OCR comparison-key collisions across active fauna."""
    by_key: dict[str, set[str]] = defaultdict(set)
    rows = db.execute(
        """SELECT id, canonical_id, canonical_name FROM catalog_entities
           WHERE active=1 AND domain IN ('fish', 'shore_creatures', 'insects')"""
    ).fetchall()
    for row in rows:
        for key in _comparison_keys(row["canonical_name"]):
            by_key[key].add(row["canonical_id"])
        for alias_row in db.execute(
            "SELECT alias FROM catalog_entity_aliases WHERE catalog_entity_id=?", (row["id"],)
        ):
            for key in _comparison_keys(alias_row["alias"]):
                by_key[key].add(row["canonical_id"])
    return {key: sorted(cids) for key, cids in by_key.items() if len(cids) > 1}


def verify_reconciled_database(db_path: Path) -> dict:
    """Run all read-only integrity, validation, conflict, and OCR checks."""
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
        collisions = check_ocr_fauna_collisions(conn)
        if collisions:
            raise ValueError(f"OCR fauna collisions found: {collisions}")
        unresolved = conn.execute(
            "SELECT count(*) FROM catalog_conflicts WHERE resolution='unresolved'"
        ).fetchone()[0]
        if unresolved != 0:
            raise ValueError(f"Expected 0 unresolved conflicts, found {unresolved}")

        # Verify every active fauna has non-null habitat, appearance_place, season in catalog_creature_facts
        suppressed = []
        for row in conn.execute(
            """SELECT * FROM catalog_entities
               WHERE active=1 AND domain IN ('fish', 'shore_creatures', 'insects')"""
        ):
            facts = database.catalog_creature_facts(dict(row))
            for field in ("habitat", "appearance_place", "season"):
                if facts[field] is None:
                    suppressed.append((row["canonical_id"], field))
        if suppressed:
            raise ValueError(f"Suppressed fauna facts remain: {suppressed[:10]}")

        return {
            "integrity": integrity,
            "foreign_keys": len(fks),
            "unresolved_conflicts": unresolved,
            "ocr_fauna_collisions": len(collisions),
            "ambiguous_catalog_ids": len(ambiguous),
            "suppressed_fauna_facts": len(suppressed),
            "domains": checks["domains"],
        }


def run_reconciliation(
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
            f"Catalog SHA-256 mismatch before reconciliation: {before_sha} != {manifest['catalog_sha256']}"
        )

    with TemporaryDirectory(prefix="catalog-reconcile23-", dir=catalog_path.parent) as tmp:
        staged = Path(tmp) / "catalog.sqlite3"
        shutil.copyfile(catalog_path, staged)
        with LocalDatabase(staged) as database, database.connection:
            first_counts = apply_reconciliation(database.connection, evidence)
            start_changes = database.connection.total_changes
            replay_counts = apply_reconciliation(database.connection, evidence)
            if replay_counts or database.connection.total_changes != start_changes:
                raise ValueError(
                    f"Reconciliation is not idempotent: replay={replay_counts}, "
                    f"changes={database.connection.total_changes - start_changes}"
                )
        verification = verify_reconciled_database(staged)
        staged.replace(catalog_path)

    after_sha = digest(catalog_path.read_bytes())
    manifest["snapshot_version"] = SNAPSHOT_VERSION
    manifest["catalog_sha256"] = after_sha
    manifest["sources"].update(evidence["sources"])
    prior_rev = manifest.get("reconciliation_revision") or {}
    merged_counts = dict(prior_rev.get("counts") or {})
    for k, v in first_counts.items():
        merged_counts[k] = merged_counts.get(k, 0) + v
    manifest["reconciliation_revision"] = {
        "date": evidence["reconciliation_date"],
        "evidence_path": "receipts/catalog-reconciliation-evidence-20261223.json",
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
    summary = run_reconciliation(args.catalog, args.manifest, args.evidence)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
