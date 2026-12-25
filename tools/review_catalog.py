# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apply the 2026-12-20 community evidence to a copy of a reviewed canonical seed."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from fishing_intelligence.catalog_validation import validate_creature_catalog
from fishing_intelligence.database import LocalDatabase
from tools.build_catalog_snapshot import CatalogBuild, ROOT, SESSION_TABLES, digest, write_json

EVIDENCE = ROOT / "receipts/catalog-review-evidence-20261220.json"
REVIEW_SHA = "6328ca2d3c9ec8e56ba6f327d7f724206d3ea29c14172f92e4605c1a6ab865bc"
BASE_SHA = "4353f76b1e09c9ca74180d372750441b7fdbd69dbdecd79619e8acc3b7353529"
# BIdCfg.type distinguishes objects with identical labels, e.g. ore (8) vs deposit (15).
TYPES = {
    "crop": {75, 204}, "crop_harvest": {75, 204}, "flower": {8}, "flower_seed": {77}, "fruits": {204},
    "tree": {1, 32, 69}, "grass": {3}, "material": {8, 69}, "wood": {6, 8}, "shells": {8, 22},
    "resource_node": {15}, "luca_fruit": {59}, "event_item": {99}, "furniture": {9}, "outfit": {20},
}
CONFLICTS = {
    ("habitat", "Sông", "Dưới Thác Nước"): "Sông và vị trí dưới thác khác độ chi tiết. Chưa có nguồn xác nhận phạm vi.",
    ("habitat", "Đại dương", "Biển Ven Bờ"): "Đại dương và biển ven bờ chưa có ánh xạ tương đương được xác nhận.",
    ("habitat", "Vùng ven biển", "Vùng Triều"): "Vùng ven biển và vùng triều chưa có ánh xạ tương đương được xác nhận.",
    ("season", "Mùa Đông · Mùa Xuân", "Mùa Đông / Mùa Xuân"):
        "Hai nguồn dùng dấu phân cách khác nhau. Chưa xác nhận quy tắc mùa theo khu vực để hợp nhất.",
}
GAPS = {
    "fish": ("BCodexCfg", "139 cá active có ID. Chỉ giữ tên khoa học đầy đủ trùng cả hai ngôn ngữ của Codex. Chưa phân xử sinh cảnh và mùa."),
    "shore_creatures": ("BCodexCfg", "82 sinh vật active có ID. Giữ riêng mô tả vùng ven biển và vùng triều đang tranh chấp."),
    "insects": ("bugs", "96 độ hiếm có nguồn. Common được chuẩn hóa thành Thường. Không quy đổi nhãn Trắng của Mumu thành màu Xám."),
    "crops": ("BCropPlantCfg", "153 sản phẩm của 17 cây có ID quả. 7 dòng họ cây phục vụ lập kế hoạch, không có ID vật phẩm riêng."),
    "flowers": ("BFlowerDropCfg", "93 biến thể có ID hoa đã hái và tên Anh-Việt. 42 hạt tách riêng. 49 công thức lai không có ID vật phẩm. Tên họ không xác định biến thể."),
    "trees": ("BItemCfg", "Chỉ gắn ID vật phẩm cho cây khớp một bản ghi đúng loại. Cây cảnh, giai đoạn và tên trùng chưa có khóa duy nhất."),
    "materials": ("BItemCfg", "Giữ NULL nếu chỉ có bản ghi định danh thiếu bản ghi vật phẩm. Phân biệt quặng với mỏ và vật liệu với vật thể bãi biển."),
    "resource_nodes": ("BIdCfg", "Chỉ lấy mỏ loại 15, tách khỏi quặng. Mỏ Đá có hai mã. Không suy đoán địa điểm, lượng rơi hoặc sản phẩm từ tên mỏ."),
    "shells": ("BBeachShellCfg", "Vỏ Sò có một bản ghi vật phẩm 42016. Vật thể bãi biển 42014–42016 trỏ tới Vỏ Sò Vỡ 30050. Thiếu giá và phẩm chất Vỏ Sò."),
    "wood": ("BItemCfg", "Đủ ID cho 13 loại gỗ và cành đã liệt kê. Chưa xác nhận mọi điều kiện rơi. Tre vật liệu và cây Tre có mã khác nhau."),
    "weeds": ("BIdCfg", "Dạng cây, cụm cỏ không có mã vật phẩm duy nhất. Không dùng mã 50000 của Cỏ Dại để thay thế."),
    "fruits": ("BItemCfg", "5 quả có ID. Danh sách quả theo hành tinh và mùa chưa được xác nhận đầy đủ."),
    "luca_fruits": ("BIdCfg", "23 mục có ID đúng loại. Chưa xác nhận đủ điều kiện mở khóa và phẩm chất."),
    "event_items": ("BIdCfg", "Mầm Luca có nguồn sự kiện chính thức. ID từ cộng đồng. Chưa kiểm kê toàn bộ sự kiện giới hạn."),
    "catalog_assets": (None, "Chưa có ảnh hoặc icon kèm quyền phân phối. Đường dẫn và tên tài nguyên không phải dữ liệu ảnh."),
}


def inventory(db):
    return {r["domain"]: dict(r) for r in db.execute(
        """SELECT domain, COUNT(*) AS total, sum(active) AS active, sum(1-active) AS reference_only,
                  sum(active AND game_item_id IS NULL) AS missing_id,
                  sum(active AND rarity IS NULL) AS missing_rarity,
                  sum(active AND tier_color IS NULL) AS missing_tier_color,
                  sum(active AND scientific_name IS NULL AND domain IN ('fish','insects','shore_creatures'))
                    AS missing_creature_scientific_name
           FROM catalog_entities GROUP BY domain ORDER BY domain"""
    )}


def register(engine, evidence):
    """Reuse the same metadata envelope when an offline review is replayed."""
    for key, meta in sorted(evidence["sources"].items()):
        prior = engine.db.execute("SELECT * FROM source_snapshots WHERE page_identity=?", (key,)).fetchall()
        if not prior:
            engine.register_sources({key: meta})
        elif (len(prior) == 1 and prior[0]["source_url"] == meta["url"]
              and json.loads(prior[0]["snapshot_json"]).get("response_sha256") == meta["sha256"]):
            engine.source_index[key] = prior[0]
        else:
            raise ValueError(f"Conflicting source revision {key}")
    return {name.removeprefix("review20-"): engine.source_index[name] for name in evidence["sources"]}


def apply_review(db, evidence):
    """Run inside the caller's transaction. Conflicting identity evidence aborts the review."""
    engine = CatalogBuild(db, evidence)
    sources = register(engine, evidence)
    entities = {r["canonical_id"]: dict(r) for r in db.execute("SELECT * FROM catalog_entities ORDER BY id")}
    labels = defaultdict(set)
    for row in db.execute("SELECT * FROM catalog_entity_aliases WHERE verification_status IN ('verified','observed','community')"):
        labels[row["catalog_entity_id"]].add((row["locale"], row["alias"]))
    by_name = defaultdict(set)
    identities = {int(i): value for i, value in evidence["identities"].items()}
    for item, row in identities.items():
        for lang in ("vi", "en"):
            if row[lang]:
                by_name[lang, row[lang]].add(item)
    crops = {item: seed for seed, fruits in evidence["crops"].items() for item in fruits}
    if (len(crops) != 153 or sum(map(len, evidence["crops"].values())) != len(crops)
            or evidence["common_term"] != {"textid": "1713561980", "en": "Common", "vi": "Thường"}):
        raise ValueError("Unexpected crop or quality vocabulary")
    references = {row["source_numeric_id"]: row for row in entities.values()
                  if row["canonical_id"].startswith("starseatools:flowers:picked:")}
    occupied = {}
    for cid, entity in entities.items():
        item = entity["game_item_id"]
        if entity["active"] and item is not None and occupied.setdefault(item, cid) != cid:
            raise ValueError(f"Duplicate game item {item} for {cid}")
    disputed = {r[0] for r in db.execute(
        """SELECT canonical_id FROM catalog_conflicts WHERE resolution='unresolved'
           AND field_name IN ('canonical_name','game_item_id','canonical_id','domain')""")}
    pending = {}
    scientific_pending = {}
    mapped = {}

    def claim(entity, field, value, source, key):
        if entity[field] not in (None, value):
            raise ValueError(f"Existing {field} disagrees with evidence for {entity['canonical_id']}")
        engine.claim(entity, field, value, sources[source], key)

    for cid, entity in entities.items():
        kind = entity["entity_kind"]
        names = labels[entity["id"]]
        if not entity["active"] or cid.startswith("starseatools:flowers:picked:"):
            continue
        if entity["domain"] in ("fish", "insects", "shore_creatures"):
            item = entity["game_item_id"]
            row = identities[item]
            if row["vi"] != entity["canonical_name"] or row["item_rows"] != 1 or cid in disputed:
                raise ValueError(f"Creature identity mismatch {cid}")
            for source in ("BIdCfg", "BItemCfg"):
                claim(entity, "game_item_id", item, source, f"id={item}")
            label = evidence["scientific"][str(item)]
            value = label["vi"]
            if not value or not label["en"] or value != label["en"] or len(value.split()) < 2:
                reason = ("missing_translation" if not value or not label["en"] else
                          "different_labels" if value != label["en"] else "genus_only")
                scientific_pending[cid] = dict(label, reason=reason)
            else:
                key = label["textid"]
                claim(entity, "scientific_name", value, "BCodexCfg", f"id={item}#textid_scientificname={key}")
                for source in ("TextMapVI", "TextMapEN"):
                    claim(entity, "scientific_name", value, source, key)
            if entity["domain"] != "insects":
                continue
            if ("en", row["en"]) not in names:
                raise ValueError(f"Insect identity mismatch {cid}")
            bug = evidence["insects"][row["en"]]
            tier = {"Common": "q-grey", "Rare": "q-purple", "Stellar": "q-gold"}[bug["quality"]]
            key = "data-oid=" + bug["key"]
            engine.provenance(entity, "reference_rarity", bug["quality"], sources["bugs"], key)
            claim(entity, "rarity", tier, "bugs", key)
            if tier == "q-grey":
                claim(entity, "quality_label", evidence["common_term"]["vi"], "TextMapVI", "1713561980")
                engine.provenance(entity, "reference_rarity", "Common", sources["TextMapEN"], "1713561980")
            continue
        if entity["game_item_id"] is not None and kind not in TYPES:
            continue
        if kind not in TYPES:
            pending[cid] = {"reason": "non_item_or_unsupported_kind", "kind": kind}
            continue

        # The historical tree entry for Wildgrass is a material, unlike the ten independent weed clumps.
        types = {8} if kind == "tree" and entity["game_item_id"] == 50000 else TYPES[kind]
        matches = {i for label in names for i in by_name[label] if identities[i]["type"] in types}
        candidates = {i for i in matches if identities[i]["item_rows"] == 1 and i not in evidence["duplicate_items"]}
        if kind in {"crop", "crop_harvest"}:
            candidates.intersection_update(crops)
        if kind == "flower_seed":
            candidates.intersection_update({entity["source_numeric_id"]})
        if entity["game_item_id"] and entity["game_item_id"] not in candidates:
            # Post-review reconciliations (e.g. gather_materials_revision,
            # backpack_catalog_sync_20261225) may add verified items whose IDs
            # postdate the 2026-12-20 review dump.
            post_review_proven = db.execute(
                """SELECT 1 FROM catalog_field_provenance p
                   JOIN source_snapshots s ON s.id=p.source_snapshot_id
                   WHERE p.entity_type='catalog_entity' AND p.entity_id=?
                     AND p.field_name='game_item_id' AND s.page_identity NOT LIKE 'review20-%'""",
                (entity["id"],),
            ).fetchone()
            if not post_review_proven and entity["source_reference_id"] is not None:
                post_review_proven = db.execute(
                    """SELECT 1 FROM source_snapshots s
                       WHERE s.source_reference_id=? AND s.page_identity NOT LIKE 'review20-%'
                         AND s.retrieved_at > '2026-12-21'""",
                    (entity["source_reference_id"],),
                ).fetchone()
            if post_review_proven and not matches:
                occupied.setdefault(entity["game_item_id"], cid)
                continue
            raise ValueError(f"Existing ID not supported for {cid}")
        if len(candidates) != 1 or cid in disputed:
            reason = ("disputed" if cid in disputed else "ambiguous" if candidates else
                      "no_unique_item_row" if matches else "no_exact_typed_match")
            pending[cid] = {"reason": reason, "candidates": sorted(matches)}
            continue
        item, = candidates
        if occupied.setdefault(item, cid) != cid:
            raise ValueError(f"Duplicate game item {item} for {cid}")
        mapped[cid] = item
        row = identities[item]
        key = f"id={item}"
        claim(entity, "game_item_id", item, "BIdCfg", key)
        claim(entity, "game_item_id", item, "BItemCfg", key)
        if kind in {"crop", "crop_harvest"}:
            plant = evidence["crop_plants"][str(item)]
            claim(entity, "game_item_id", item, "BCropPlantCfg", f"seedid={crops[item]}#fruitidlist:{item}")
            claim(entity, "game_item_id", item, "BCropFruitCfg", f"fruitplantid={plant}#fruititemid={item}")
        if str(item) in evidence["gamewith"]:
            if evidence["gamewith"][str(item)] != row["vi"]:
                raise ValueError(f"GameWith name mismatch {item}")
            claim(entity, "game_item_id", item, "gwitems", f"/petitplanet/vi/items/{item}")
        for locale, source in (("vi", "TextMapVI"), ("en", "TextMapEN")):
            name = row[locale]
            if (locale, name) in names:
                field = "name" if name == entity["canonical_name"] else f"alias:{locale}:{name}"
                engine.provenance(entity, field, name, sources[source], row["textid_name"])
        if kind == "flower":
            ref = references.get(item)
            plant = evidence["flower_plants"][str(item)]
            if (not ref or ref["canonical_name"] != row["en"] or entity["canonical_name"] != row["vi"]
                    or identities[plant]["type"] != 27 or identities[plant]["item_rows"] != 1):
                raise ValueError(f"Unmatched bilingual flower {item}")
            claim(entity, "game_item_id", item, "BFlowerDropCfg", f"id={plant}#dropid={item}")
            engine.alias(entity, row["en"], "en", sources["TextMapEN"], row["textid_name"])
            engine.provenance(ref, "reference_to", cid, sources["BIdCfg"], key)
            db.execute("UPDATE catalog_entities SET active=0,updated_at=? WHERE id=? AND active=1",
                       (engine.timestamp, ref["id"]))
        elif kind == "flower_seed" and row["vi"]:
            engine.alias(entity, row["vi"], "vi", sources["TextMapVI"], row["textid_name"])

    # The legacy catch mirror only covers fish and shore creatures with the same canonical and game IDs.
    db.execute("""UPDATE catch_entities AS c SET scientific_name=e.scientific_name,updated_at=?
                  FROM catalog_entities AS e WHERE e.active=1 AND c.active=1 AND e.canonical_id=c.canonical_id
                  AND e.game_item_id=c.game_item_id AND e.scientific_name IS NOT NULL AND c.scientific_name IS NULL""",
               (engine.timestamp,))
    db.execute("""INSERT OR IGNORE INTO catalog_field_provenance
                    (entity_type,entity_id,field_name,value_json,source_snapshot_id,source_url,source_record_key,
                     verification_status,recorded_at)
                  SELECT 'catch_entity',c.id,p.field_name,p.value_json,p.source_snapshot_id,p.source_url,
                         p.source_record_key,p.verification_status,p.recorded_at
                  FROM catalog_entities e JOIN catch_entities c ON c.canonical_id=e.canonical_id
                    AND c.game_item_id=e.game_item_id AND c.scientific_name=e.scientific_name
                  JOIN catalog_field_provenance p ON p.entity_id=e.id AND p.entity_type='catalog_entity'
                  WHERE c.active=1 AND e.active=1 AND p.field_name='scientific_name' ORDER BY p.id""")
    for beach_id, material in evidence["beach"].items():
        entity = entities[occupied[material]]
        engine.provenance(entity, f"beach_object:{beach_id}", {"id": int(beach_id), "materialid": material},
                          sources["BBeachShellCfg"], f"id={beach_id}")
    for conflict in db.execute("SELECT * FROM catalog_conflicts WHERE resolution='unresolved'"):
        signature = (conflict["field_name"], json.loads(conflict["existing_value"]), json.loads(conflict["incoming_value"]))
        if signature in CONFLICTS:
            db.execute("UPDATE catalog_conflicts SET resolution_reason=? WHERE id=? AND resolution_reason IS NULL",
                       (CONFLICTS[signature], conflict["id"]))
    for domain, (source, note) in GAPS.items():
        ref = sources[source]["source_reference_id"] if source else None
        db.execute("""UPDATE catalog_gaps SET reason=?,source_reference_id=?,updated_at=?
                      WHERE domain=? AND (reason!=? OR source_reference_id IS NOT ?)""",
                   (note, ref, engine.timestamp, domain, note, ref))
    return {"pending": dict(sorted(pending.items())), "scientific_pending": scientific_pending, "matched": len(mapped),
            "added": dict(sorted(engine.counters.items()))}


def table_counts(db):
    tables = ("catalog_entities", "catalog_entity_aliases", "catalog_field_provenance", "catalog_gaps",
              "catalog_conflicts", "source_references", "source_snapshots", "catalog_visual_evidence")
    return {table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables}


def build(source: Path, manifest_path: Path, output: Path, out_manifest: Path, ledger: Path):
    """Rebuild using the pinned pre-review snapshot. Never run migrations on the original."""
    if len({p.resolve() for p in (source, manifest_path, output, out_manifest, ledger, EVIDENCE)}) != 6:
        raise ValueError("Use distinct paths for reviewed inputs and outputs")
    if any(p.exists() for p in (output, out_manifest, ledger)):
        raise FileExistsError("Review outputs must be new files")
    manifest = json.loads(manifest_path.read_bytes())
    raw = EVIDENCE.read_bytes()
    if digest(raw) != REVIEW_SHA or manifest["catalog_sha256"] != BASE_SHA:
        raise ValueError("Unexpected reviewed evidence or parent manifest")
    evidence = json.loads(raw)
    if evidence["schema"] != 1:
        raise ValueError("Unexpected evidence schema")
    with TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / "catalog.sqlite3"
        shutil.copyfile(source, staged)
        if digest(staged.read_bytes()) != BASE_SHA:
            raise ValueError("Unexpected pre-review catalog")
        with LocalDatabase(staged) as database, database.connection as db:
            before = inventory(db)
            tables = table_counts(db)
            old_gaps = [dict(row) for row in db.execute("SELECT * FROM catalog_gaps ORDER BY id")]
            result = apply_review(db, evidence)
            after = inventory(db)
            changes = db.total_changes
            replay = apply_review(db, evidence)
            if db.total_changes != changes or replay["added"] or replay["pending"] != result["pending"]:
                raise ValueError("Catalog import is not idempotent")
            if database.ambiguous_catalog_ids() or validate_creature_catalog(db)["issues"]:
                raise ValueError("Identity, condition or provenance validation failed")
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or db.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("Catalog integrity check failed")
            if any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() for table in SESSION_TABLES):
                raise ValueError("Catalog must not contain owner state")
            gaps = [dict(row) for row in db.execute("SELECT * FROM catalog_gaps ORDER BY id")]
            unresolved = [dict(row) for row in db.execute(
                "SELECT * FROM catalog_conflicts WHERE resolution='unresolved' ORDER BY id"
            )]
            if ({row["domain"] for row in gaps} != set(GAPS) or len(unresolved) != 67
                    or any(not row["resolution_reason"] for row in unresolved)):
                raise ValueError("Incomplete gap or conflict classification")
            missing = {row["canonical_id"]: dict(row) for row in db.execute(
                """SELECT domain,entity_kind,canonical_id,canonical_name FROM catalog_entities
                   WHERE active AND game_item_id IS NULL"""
            )}
            if missing.keys() != result["pending"].keys():
                raise ValueError("Unclassified missing item IDs")
            for cid, reason in result["pending"].items():
                reason.update(missing[cid])
            sources = {r["page_identity"]: dict(r) for r in db.execute(
                """SELECT page_identity,id AS source_snapshot_id,source_reference_id,source_url
                   FROM source_snapshots WHERE page_identity LIKE 'review20-%' ORDER BY id"""
            )}
            result.update(before=before, after=after, tables_before=tables, tables_after=table_counts(db),
                          gaps_before=old_gaps, gaps=gaps, conflicts=unresolved, sources=sources,
                          pending_counts=dict(Counter(r["reason"] for r in result["pending"].values())))
        sha = digest(staged.read_bytes())
        revision = {"input_catalog_sha256": BASE_SHA, "evidence_sha256": REVIEW_SHA, "added": result["added"]}
        result.update(catalog_sha256=sha, **revision)
        manifest.update(snapshot_version="2026-12-20.1", catalog_sha256=sha, review_revision=revision)
        manifest["sources"].update(evidence["sources"])
        manifest["source_counts"].update(review20_insects=len(evidence["insects"]),
                                         review20_gamewith_exact=len(evidence["gamewith"]),
                                         review20_codex=len(evidence["scientific"]))
        write_json(ledger, result)
        write_json(out_manifest, manifest)
        staged.replace(output)
    return sha


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "manifest", "output", "out-manifest", "ledger"):
        parser.add_argument("--" + arg, required=True, type=Path)
    args = parser.parse_args()
    print(build(args.source, args.manifest, args.output, args.out_manifest, args.ledger))

