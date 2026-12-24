# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Build the wheel's catalog from the approved local database and reviewed facts.

Usage: python -m tools.build_catalog_snapshot
This build performs no network access and opens the owner database read-only.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import tempfile
from urllib.parse import urlsplit

from fishing_intelligence.catalog_audit import audit_catalog, rarity_token
from fishing_intelligence.catalog_tiers import _crop_variants
from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase, canonical_id_for
from fishing_intelligence.catalog_terms import creature_zone_code
from tools.reconcile_catalog_provenance import restore_creature_claims


ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "receipts" / "offline-catalog-source-evidence.json"
EXPANSION = ROOT / "receipts" / "catalog-expansion-source-evidence.json"
AUDIT = ROOT / "receipts" / "catalog-expansion-audit.json"
HABITAT_CORRECTIONS = ROOT / "receipts" / "catalog-habitat-corrections.json"
ZONE_REGISTRY = ROOT / "receipts" / "catalog-zone-registry.json"
GAMETA = "https://gameta.gg/petit-planet/vi/"
PARSER = "offline-reviewed-facts-v1"
LOCAL_SNAPSHOT_SHA256 = "669d373062aa7f98a203816d7724150518059cf92d9ff11566d4d15747d19923"
SESSION_TABLES = (
    "catch_panel_events", "activity_events", "catch_observations", "fishing_sessions",
    "observers", "user_collection", "user_inventory", "planner_state",
)
PLANNER_FACTS = frozenset({
    "an", "bn", "rn", "a", "b", "r", "appliance", "slotGroups", "strength", "sellPrice", "tier",
    "id", "p", "g", "col", "n", "formula", "seedCost", "variants", "grade",
    "cross_links", "crosses", "hybrid_relations", "hybrids",
})
VI_KINDS = {"fish": "fish", "shore_creatures": "shore_creature", "flowers": "flower",
            "materials": "material", "wood": "wood", "shells": "shells", "luca_fruits": "luca_fruit",
            "event_items": "event_item", "trees": "tree", "weeds": "grass", "resource_nodes": "resource_node"}
EXPANSION_FIELDS = frozenset({
    "game_item_id", "habitat", "appearance_place", "acquisition_place", "region", "time_reference",
    "season", "weather", "rarity", "quality_label", "tier_color", "sell_value",
})


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8", newline="\n")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def compare(value):
    if isinstance(value, str):
        word = " ".join(value.casefold().split())
        return {"cả năm": "quanh năm"}.get(word, word)
    return value


def expansion_comparison(field, value):
    word = compare(value)
    if not isinstance(word, str):
        return word
    if field == "weather":
        return {"thời tiết bất kỳ": "bất kỳ"}.get(word, word)
    if field == "season":
        parts = re.split(r"\s*[·,/&]\s*", word)
        seasons = {"xuân": "xuân", "hè": "hè", "hạ": "hè", "thu": "thu", "đông": "đông"}
        tokens = [part.removeprefix("mùa ") for part in parts]
        if all(token in seasons for token in tokens):
            return frozenset(seasons[token] for token in tokens)
    return word


class CatalogBuild:
    def __init__(self, conn, evidence):
        self.db = conn
        self.evidence = evidence
        self.timestamp = max(x["retrieved_at"] for x in evidence["sources"].values())
        self.counters = Counter()
        self.source_index = {}
        self.legacy_by_url = {}
        self.legacy_snapshots = self.db.execute("SELECT * FROM source_snapshots ORDER BY id").fetchall()
        for row in self.legacy_snapshots:
            if digest(row["snapshot_json"].encode("utf-8")) != row["sha256"]:
                raise ValueError(f"Historical normalized hash mismatch: {row['source_url']}")
            self.legacy_by_url[row["source_url"]] = row

    def register_sources(self, sources):
        for label, meta in sorted(sources.items()):
            url, captured = meta["url"], meta["retrieved_at"]
            if not re.fullmatch(r"[0-9a-f]{64}", meta["sha256"]) or urlsplit(url).scheme != "https":
                raise ValueError(f"Invalid source evidence: {label}")
            payload = encode({"response_sha256": meta["sha256"], "revision": meta["revision"],
                              "authority": meta["authority"], "redistribution": meta["redistribution"]})
            ref = self.db.execute(
                """INSERT INTO source_references
                   (kind,url,title,publisher,captured_at,owner_provided,notes,created_at)
                   VALUES ('website_reference',?,?,?,?,0,?,?)""",
                (url, label, urlsplit(url).netloc, captured, meta["redistribution"], captured),
            ).lastrowid
            snapshot_id = self.db.execute(
                """INSERT INTO source_snapshots
                   (source_reference_id,source_url,page_identity,retrieved_at,snapshot_json,sha256,
                    parser_version,verification_status,http_status,content_type)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (ref, url, label, captured, payload, digest(payload.encode("utf-8")), PARSER,
                 "verified" if meta["authority"] == "official" else "community",
                 meta["http_status"], meta["content_type"]),
            ).lastrowid
            self.source_index[label] = self.db.execute(
                "SELECT * FROM source_snapshots WHERE id=?", (snapshot_id,),
            ).fetchone()

    def find(self, domain, name):
        row = self.db.execute(
            "SELECT * FROM catalog_entities WHERE domain=? AND canonical_name=?", (domain, name),
        ).fetchone()
        return dict(row) if row else None

    def provenance(self, entity, field, value, snapshot, key):
        if value is None or value == "":
            return
        self.db.execute(
            """INSERT OR IGNORE INTO catalog_field_provenance
               (entity_type,entity_id,field_name,value_json,source_snapshot_id,source_url,source_record_key,
                verification_status,recorded_at) VALUES ('catalog_entity',?,?,?,?,?,?,?,?)""",
            (entity["id"], field, encode(value), snapshot["id"], snapshot["source_url"], key,
             self.fact_status(snapshot), self.timestamp),
        )

    @staticmethod
    def fact_status(snapshot):
        official = snapshot["parser_version"] == PARSER and snapshot["verification_status"] == "verified"
        return "verified" if official else "community"

    def alias(self, entity, value, locale, snapshot, key, *, primary=False, preserve_source=False):
        self.db.execute(
            """INSERT INTO catalog_entity_aliases
               (catalog_entity_id,alias,locale,is_primary,verification_status,source_reference_id)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(catalog_entity_id,alias,locale) DO UPDATE SET
                 is_primary=1, source_reference_id=CASE WHEN ? THEN catalog_entity_aliases.source_reference_id
                                                      ELSE excluded.source_reference_id END
               WHERE excluded.is_primary=1 AND catalog_entity_aliases.is_primary=0""",
            (entity["id"], value, locale, int(primary), self.fact_status(snapshot), snapshot["source_reference_id"],
             preserve_source),
        )
        field = "name" if primary else f"alias:{locale}:{value}"
        self.provenance(entity, field, value, snapshot, key)
        catch = self.db.execute(
            "SELECT id FROM catch_entities WHERE canonical_id=?", (entity["canonical_id"],),
        ).fetchone()
        if catch:
            self.db.execute(
                """INSERT OR IGNORE INTO catch_entity_aliases
                   (catch_entity_id,alias,locale,is_primary,verification_status,source_reference_id)
                   VALUES (?,?,?,?,'community',?)""",
                (catch["id"], value, locale, int(primary), snapshot["source_reference_id"]),
            )
            if entity["domain"] == "fish":
                self.db.execute(
                    """INSERT OR IGNORE INTO aliases
                       (entity_type,entity_id,alias,locale,is_primary,verification_status,source_reference_id)
                       SELECT 'fish',id,?,?,?,'community',? FROM fish WHERE canonical_name=?""",
                    (value, locale, int(primary), snapshot["source_reference_id"], entity["canonical_name"]),
                )

    def locate_existing_source(self, entity, field, value):
        original = self.db.execute(
            """SELECT source_url FROM catalog_field_provenance
               WHERE entity_type='catalog_entity' AND entity_id=? AND field_name=? AND value_json=?
               ORDER BY id LIMIT 1""", (entity["id"], field, encode(value)),
        ).fetchone()
        if original is None:
            original = self.db.execute("SELECT url FROM source_references WHERE id=?",
                                       (entity["source_reference_id"],)).fetchone()
        return original[0] if original else None

    def conflict(self, entity, field, old, new, snapshot, key):
        if compare(old) == compare(new):
            return
        if self.db.execute(
            """SELECT 1 FROM catalog_conflicts WHERE canonical_id=? AND field_name=?
               AND existing_value=? AND incoming_value=? AND resolution='unresolved'""",
            (entity["canonical_id"], field, encode(old), encode(new)),
        ).fetchone():
            return
        self.db.execute(
            """INSERT INTO catalog_conflicts
               (canonical_id,field_name,existing_value,incoming_value,source_reference_id,
                source_record_key,detected_at,resolution,existing_source_url,incoming_source_url)
               VALUES (?,?,?,?,?,?,?,'unresolved',?,?)""",
            (entity["canonical_id"], field, encode(old), encode(new), snapshot["source_reference_id"],
             key, self.timestamp, self.locate_existing_source(entity, field, old), snapshot["source_url"]),
        )
        self.counters[f"conflict:{field}"] += 1

    def claim(self, entity, field, value, snapshot, key):
        if value is None or value == "":
            return
        if entity[field] is None:
            self.db.execute(f"UPDATE catalog_entities SET {field}=?, updated_at=? WHERE id=?",
                            (value, self.timestamp, entity["id"]))
            entity[field] = value
            self.counters[f"{entity['domain']}.{field}"] += 1
        else:
            self.conflict(entity, field, entity[field], value, snapshot, key)
        self.provenance(entity, field, value, snapshot, key)

    def new_entity(self, domain, name, snapshot, key):
        self.db.execute(
            """INSERT INTO catalog_entities
               (canonical_id,canonical_name,domain,entity_kind,category,verification_status,
                source_reference_id,created_at,updated_at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (canonical_id_for(name, domain), name, domain, VI_KINDS[domain], domain,
             self.fact_status(snapshot), snapshot["source_reference_id"], self.timestamp, self.timestamp),
        )
        entity = self.find(domain, name)
        self.counters[f"{domain}.new_identity"] += 1
        self.alias(entity, name, "vi", snapshot, key, primary=True)
        return entity

    def listing(self, segment):
        snap = self.legacy_by_url[GAMETA + segment + "/"]
        return snap, json.loads(snap["snapshot_json"])["records"]

    def apply_existing_fields(self):
        snap, records = self.listing("flowers")
        colors = set()
        for record in records:
            name, card = record["name"], record["source_payload"]["listing"]
            key = f"{record['source_url']}#{name}"
            entity = self.find("flowers", name) or self.new_entity("flowers", name, snap, key)
            self.alias(entity, name, "vi", snap, key, primary=True)
            if card["rarity"]:
                self.claim(entity, "rarity", f"q-{card['rarity']}", snap, key)
            # Here the listing displays name, flower color and sell price as
            # separate tokens. The color never feeds rarity.
            card_text = card["card_text"]
            assert card_text.startswith(name + " "), name
            parts = card_text[len(name):].strip().rsplit(" ", 1)
            if len(parts) == 2 and parts[1].isdecimal():
                colors.add(parts[0])
                self.claim(entity, "item_color", parts[0], snap, key)
                self.claim(entity, "sell_value", int(parts[1]), snap, key)
        self.counters["flowers.distinct_item_colors"] = len(colors)

        for segment in ("fish", "shore-creatures", "trees"):
            source, records = self.listing(segment)
            for record in records:
                entity = self.find(record["domain"], record["name"])
                if entity:
                    self.alias(entity, record["name"], "vi", source, record["source_url"], primary=True)

        for url, snapshot in sorted(self.legacy_by_url.items()):
            if not url.startswith((GAMETA + "crops/", GAMETA + "trees/")) or url.count("/") != 7:
                continue
            records = json.loads(snapshot["snapshot_json"]).get("records", [])
            if len(records) != 1:
                continue
            record = records[0]
            if record.get("domain") not in {"crops", "trees"}:
                continue
            entity = self.find(record["domain"], record["name"])
            if entity is None:
                continue
            fields = record["raw_page_fields"]
            record_key = record["canonical_id"]
            if entity["domain"] == "trees":
                self.claim(entity, "habitat", fields.get("Mọc ở"), snapshot, record_key)
                self.claim(entity, "acquisition_place", fields.get("Hái từ"), snapshot, record_key)
                if fields.get("Hạt giống"):
                    self.provenance(entity, "seed_name", fields["Hạt giống"], snapshot, record_key)
                continue
            self.claim(entity, "acquisition_place", fields.get("Nơi nhận hạt giống"), snapshot, record_key)
            table = record["source_payload"]["table_rows"]
            prices = {row[1]: int(row[2]) for row in table if len(row) == 4 and row[2].isdecimal()}
            for name, rank in _crop_variants(record):
                crop = self.find("crops", name)
                if crop is None:
                    continue
                key = f"{record_key}#{name}"
                self.alias(crop, name, "vi", snapshot, key, primary=True)
                self.claim(crop, "rank", rank, snapshot, key)
                self.claim(crop, "sell_value", prices[f"{name} {rank}"], snapshot, key)
                self.claim(crop, "season", record.get("season"), snapshot, key)

        for url, snapshot in sorted(self.legacy_by_url.items()):
            if snapshot["parser_version"] != "reviewed-tier-facts-v1":
                continue
            raw = json.loads(snapshot["snapshot_json"])
            for record in raw["items"]:
                entity = self.find(record["domain"], record["name"])
                if entity:
                    self.alias(entity, record["name"], "vi", snapshot, str(record["item_id"]), primary=True)
                    self.claim(entity, "game_item_id", record["item_id"], snapshot, str(record["item_id"]))

    def apply_ask(self):
        snap = self.source_index["ask"]
        for record in self.evidence["ask"]:
            entity = self.find("fish", record["name"])
            if not entity or not entity["canonical_id"].startswith("gameta:"):
                self.counters["ask.unmatched"] += 1
                continue
            key = record["source_record_key"]
            self.alias(entity, record["name"], "vi", snap, key, primary=True)
            self.provenance(entity, "collection_number", record["number"], snap, key)
            for field in ("game_item_id", "shadow_size", "sell_value", "region", "time_reference"):
                self.claim(entity, field, record[field], snap, key)
            # The wiki's quality and collection-number fields are independent
            # of stars, which in this view identify the reported sell price.
            observed = {"Phẩm chất tím": "purple", "Phẩm chất vàng": "gold", "Thường": "grey"}[record["quality_label"]]
            self.claim(entity, "rarity", f"q-{observed}", snap, key)
            if observed == "grey":
                self.claim(entity, "quality_label", "Thường", snap, key)

    def apply_gamewith(self):
        for source, records in self.evidence["gamewith"].items():
            snap = self.source_index[source]
            for record in records:
                key, name = record["source_record_key"], record["name"]
                if source in {"w-creatures-fish", "w-creatures-shore-dwellers"}:
                    domain = "fish" if source == "w-creatures-fish" else "shore_creatures"
                    entity = self.find(domain, name)
                    if domain == "fish":
                        identity = self.db.execute(
                            "SELECT * FROM catalog_entities WHERE domain='fish' AND game_item_id=? AND active=1",
                            (record["game_item_id"],),
                        ).fetchone()
                        entity = dict(identity) if identity else None
                    if not entity:
                        self.counters[f"{source}.unmatched"] += 1
                        continue
                    self.alias(entity, name, "vi", snap, key, primary=name == entity["canonical_name"])
                    self.conflict(entity, "name", entity["canonical_name"], name, snap, key)
                    self.claim(entity, "game_item_id", record["game_item_id"], snap, key)
                    self.claim(entity, "appearance_place", record["habitat"], snap, key)
                    for field in ("habitat", "region", "time_reference", "weather", "season"):
                        self.claim(entity, field, record[field], snap, key)
                elif source == "w-plants":
                    entity = self.find("crops", name)
                    if entity and entity["entity_kind"] == "crop":
                        self.claim(entity, "acquisition_place", record["acquisition_place"], snap, key)
                        self.provenance(entity, "seed_item_id", record["seed_item_id"], snap, key)
                else:
                    crop = self.find("crops", name)
                    if crop and "Nông sản thu hoạch" in record["kind"]:
                        self.claim(crop, "game_item_id", record["game_item_id"], snap, key)
                        self.provenance(crop, "harvest_method", record["acquisition_place"], snap, key)
                        continue
                    if record["kind"] != "Nguyên liệu chế tạo":
                        continue
                    entity = next((match for domain in ("wood", "shells", "trees", "materials")
                                   if (match := self.find(domain, name))), None)
                    if entity is None:
                        entity = self.new_entity("materials", name, snap, key)
                    self.alias(entity, name, "vi", snap, key, primary=True)
                    self.claim(entity, "game_item_id", record["game_item_id"], snap, key)
                    if entity["acquisition_place"] is None:
                        self.claim(entity, "acquisition_place", record["acquisition_place"], snap, key)
                    else:
                        self.provenance(entity, "acquisition_method", record["acquisition_place"], snap, key)
                    self.provenance(entity, "item_type", record["kind"], snap, key)

        for source, facts in self.evidence["detail_observations"].items():
            entity = self.find(facts["domain"], facts["name"])
            if entity is None or entity["game_item_id"] != facts["game_item_id"]:
                continue
            snap = self.source_index[source]
            key = str(facts["game_item_id"])
            for field in ("habitat", "acquisition_place"):
                self.claim(entity, field, facts.get(field), snap, key)
            self.claim(entity, "appearance_place", facts.get("habitat"), snap, key)

    def quality_terms(self):
        # These are the two actual labels documented by Mumu, applied only to
        # rows with an explicit quality token. No physical hue is read here.
        snap = self.source_index["mumu"]
        for row in self.db.execute(
            """SELECT * FROM catalog_entities
               WHERE domain IN ('fish','shore_creatures','flowers','trees','materials','wood','shells')
               AND rarity IS NOT NULL ORDER BY id""",
        ).fetchall():
            entity = dict(row)
            token = rarity_token(entity["rarity"])
            if self.db.execute(
                """SELECT 1 FROM catalog_conflicts
                   WHERE canonical_id=? AND field_name='rarity' AND resolution='unresolved'""",
                (entity["canonical_id"],),
            ).fetchone():
                continue
            for field, value in self.evidence["tier_terms"].get(token, {}).items():
                self.claim(entity, field, value, snap, f"quality:{token}")

    def catch_projection(self):
        for row in self.db.execute(
            """SELECT * FROM catalog_entities WHERE active=1 AND canonical_id LIKE 'gameta:%'
               AND domain IN ('fish','shore_creatures') ORDER BY id""",
        ).fetchall():
            if row["domain"] == "shore_creatures":
                self.db.execute(
                    """INSERT OR IGNORE INTO catch_entities
                       (canonical_id,canonical_name,category,entity_kind,verification_status,
                        source_reference_id,created_at,updated_at)
                       VALUES (?,?,'shore_other','shore_creature',?,?,?,?)""",
                    (row["canonical_id"], row["canonical_name"], row["verification_status"],
                     row["source_reference_id"], self.timestamp, self.timestamp),
                )
            fields = ("game_item_id", "habitat", "appearance_place", "shadow_size", "rarity", "quality_label",
                      "tier_color", "sell_value", "season", "weather", "region", "time_reference", "source_numeric_id")
            self.db.execute(
                f"UPDATE catch_entities SET {', '.join(f'{field}=?' for field in fields)} WHERE canonical_id=?",
                (*[row[field] for field in fields], row["canonical_id"]),
            )
            self.db.execute(
                """INSERT OR IGNORE INTO catch_entity_aliases
                   (catch_entity_id,alias,locale,is_primary,verification_status,source_reference_id)
                   SELECT c.id,a.alias,a.locale,a.is_primary,a.verification_status,a.source_reference_id
                   FROM catalog_entity_aliases a JOIN catch_entities c ON c.canonical_id=?
                   WHERE a.catalog_entity_id=?""",
                (row["canonical_id"], row["id"]),
            )

    def link_english(self):
        # Link by independently exposed game item ID, never by a collection
        # number. English reference rows remain addressable by their old IDs.
        for legacy in self.db.execute(
            """SELECT * FROM catalog_entities WHERE active=1 AND domain IN ('fish','shore_creatures')
               AND canonical_id NOT LIKE 'gameta:%' ORDER BY id""",
        ).fetchall():
            payload = json.loads(legacy["source_payload_json"] or "{}")
            item = re.fullmatch(r"critter\.(\d+)", str(payload.get("source_payload", {}).get("id")))
            snap = self.legacy_by_url.get(payload.get("source_url"))
            if item is None or snap is None:
                continue
            target = self.db.execute(
                """SELECT * FROM catalog_entities WHERE domain=? AND canonical_id LIKE 'gameta:%'
                   AND game_item_id=? AND active=1""",
                (legacy["domain"], int(item.group(1))),
            ).fetchall()
            if len(target) != 1:
                continue
            self.alias(dict(target[0]), legacy["canonical_name"], "en", snap, item.group())
            self.db.execute("UPDATE catalog_entities SET active=0, game_item_id=? WHERE id=?",
                            (int(item.group(1)), legacy["id"]))
            self.db.execute("UPDATE catch_entities SET active=0, game_item_id=? WHERE canonical_id=?",
                            (int(item.group(1)), legacy["canonical_id"]))
            if legacy["domain"] == "fish":
                self.db.execute("UPDATE fish SET active=0 WHERE canonical_name=?", (legacy["canonical_name"],))
            self.counters[f"{legacy['domain']}.english_reference_linked"] += 1

    def gaps(self):
        reasons = {
            "fish": "139 định danh tiếng Việt, GamesDB có thêm một mục ngoài tập đối chiếu. Thiếu icon, tên khoa học và địa điểm chi tiết ở các dòng chưa có nguồn.",
            "shore_creatures": "82 định danh tiếng Việt. Bản ghi tiếng Anh chưa có ID đối chiếu chắc chắn vẫn được giữ. Thiếu icon và một phần nơi xuất hiện chi tiết.",
            "flowers": "93 tên biến thể tiếng Việt. Màu hoa riêng với phẩm chất. Thiếu phẩm chất hoặc cách nhận khi nguồn chưa ghi và chưa nối toàn bộ ID song ngữ.",
            "crops": "17 loại và 85 mục ở bảng chính; có thêm biến thể Vua Rực Rỡ trong trang chi tiết. Chưa xác minh màu phẩm chất của các hạng thu hoạch.",
            "trees": "Có địa điểm khi mục Mọc ở ghi rõ. Nguồn không ghi nơi mọc ở một số mục cây, nguyên liệu rụng và vật phẩm.",
            "materials": "Chỉ có vật phẩm và cách nhận trong các nguồn đã đối chiếu. Thiếu phẩm chất, nơi rơi, giá hoặc asset ở các dòng chưa có bằng chứng.",
            "catalog_assets": "Chưa xác minh quyền phân phối ảnh hoặc icon danh mục và chưa đưa chúng vào seed ngoại tuyến.",
        }
        for domain, reason in reasons.items():
            status = "not_supplied" if domain == "catalog_assets" else "partial"
            self.db.execute(
                """INSERT INTO catalog_gaps(domain,status,reason,updated_at)
                   VALUES (?,?,?,?) ON CONFLICT(domain) DO UPDATE SET
                   status=excluded.status, reason=excluded.reason, updated_at=excluded.updated_at""",
                (domain, status, reason, self.timestamp),
            )

    def apply_expansion(self, expansion):
        self.timestamp = max(source["retrieved_at"] for source in expansion["sources"].values())
        self.register_sources(expansion["sources"])
        # Load the pre-joined ID facts before attaching English aliases. Existing
        # Vietnamese entities and earlier conflicts retain their canonical IDs.
        for source, records in expansion["records"].items():
            snapshot = self.source_index[source]
            for record in records:
                domain, name, key = record["domain"], record["name"], record["key"]
                entity = self.find(domain, name)
                if entity is None and record.get("create"):
                    entity = self.new_entity(domain, name, snapshot, key)
                if entity is None:
                    raise ValueError(f"Reviewed expansion identity missing: {domain}/{name}")
                self.alias(entity, name, "vi", snapshot, key, primary=True, preserve_source=True)
                for locale, alias in record.get("aliases", {}).items():
                    self.alias(entity, alias, locale, snapshot, key)
                for field, value in record["fields"].items():
                    if field not in EXPANSION_FIELDS:
                        raise ValueError(f"Unknown expansion field: {field}")
                    existing = entity[field]
                    if expansion_comparison(field, existing) == expansion_comparison(field, value):
                        self.provenance(entity, field, value, snapshot, key)
                    elif source == "m-creatures" and field == "region" and existing is not None:
                        # The old region can carry an island code. The source's
                        # regional grouping is still useful as independent evidence.
                        self.provenance(entity, "region_group", value, snapshot, key)
                    elif source == "m-materials" and field == "acquisition_place" and existing is not None:
                        self.provenance(entity, "acquisition_method", value, snapshot, key)
                    else:
                        self.claim(entity, field, value, snapshot, key)
                for field, value in record.get("facts", {}).items():
                    self.provenance(entity, field, value, snapshot, key)

        self.link_expansion_english()
        self.catch_projection()
        reasons = {
            "fish": "139 tên Cẩm Nang khớp Mumu. Tên khoa học và dữ kiện xung đột vẫn cần kiểm chứng. Mục ngoài Cẩm Nang chỉ tham chiếu.",
            "shore_creatures": "82 tên Cẩm Nang khớp Mumu. GamesDB có thêm mục nhiệm vụ và mục trùng tên giữ làm tham chiếu.",
            "insects": "96 tên Cẩm Nang có ID đối chiếu. Mục ngoài Cẩm Nang giữ làm tham chiếu. Banner bắt côn trùng đang ngoài phạm vi nhận diện.",
            "flowers": "93 biến thể lịch sử được giữ. Đối chiếu nguồn hoa theo họ và biến thể. Tên lệch và ID hoa chưa nối khi thiếu khóa chung.",
            "crops": "17 loại, 153 mục tiếng Việt. Số ngày chín và số lần thu hoạch chỉ gắn khi tên khớp. ID nhiều biến thể còn thiếu.",
            "trees": "Đã đối chiếu cách thu thập cây và bụi với Mumu. ID, địa điểm và phần chưa khớp vẫn cần nguồn.",
            "materials": "Đã đối chiếu 171 dòng bảng thu thập và 45 thẻ chi tiết. Dòng chỉ có tên và nhóm vẫn thiếu ID, nơi lấy và phẩm chất.",
            "wood": "Đã đối chiếu giá và nguồn lấy gỗ. Giữ hai tên Gỗ Thông Lạnh và Gỗ Thông Sương Giá dưới cùng định danh.",
            "shells": "Vỏ Sò Vỡ có ID. Vỏ Sò thường chỉ có định danh và nhóm trong bảng nguồn.",
            "weeds": "Cỏ Dại đã có ID 50000 trong miền cây lịch sử. Dạng cây ghi riêng theo bảng nguồn. ID vật phẩm thu hoạch riêng còn thiếu.",
            "resource_nodes": "Danh tính mỏ từ nhóm Quặng. ID, nơi mọc và vật phẩm rơi còn cần đối chiếu trực tiếp.",
            "fruits": "Quả ăn được có miền riêng. Còn thiếu giá và nguồn hái ở các dòng chưa có bằng chứng.",
            "luca_fruits": "23 tên có trang tiếng Việt. ID game, phẩm chất và điều kiện mở khóa còn thiếu ở một số mục.",
            "event_items": "Mầm Luca có nguồn sự kiện chính thức. Chưa kiểm kê hết vật phẩm giới hạn.",
        }
        self.db.executemany(
            """INSERT INTO catalog_gaps(domain,status,reason,updated_at) VALUES (?,'partial',?,?)
               ON CONFLICT(domain) DO UPDATE SET reason=excluded.reason,updated_at=excluded.updated_at""",
            ((domain, reason, self.timestamp) for domain, reason in reasons.items()),
        )

    def apply_habitat_corrections(self, corrections):
        """Apply reviewed semantic corrections without erasing source facts.

        A few Gameta insect pages expose a tool label ("Búa") in the habitat
        field while their item prose says the creature is found on stone.  The
        packaged catalog needs the semantic value for filtering/overlay use,
        but the original field and its provenance must remain auditable.
        """
        if corrections.get("schema") != 1:
            raise ValueError("Unsupported habitat correction format.")
        for correction in corrections.get("corrections", []):
            canonical_id = correction["canonical_id"]
            source_url = correction["source_url"]
            old_value = correction["from"]
            new_value = correction["to"]
            entity_row = self.db.execute(
                "SELECT * FROM catalog_entities WHERE canonical_id=? AND active=1", (canonical_id,)
            ).fetchone()
            if entity_row is None:
                raise ValueError(f"Habitat correction identity missing: {canonical_id}")
            entity = dict(entity_row)
            if entity["domain"] != correction["domain"] or entity["habitat"] != old_value:
                raise ValueError(f"Habitat correction precondition failed: {canonical_id}")
            snapshot = self.legacy_by_url.get(source_url)
            if snapshot is None:
                raise ValueError(f"Habitat correction source missing: {source_url}")
            key = f"{canonical_id}#habitat-correction"
            self.db.execute(
                """UPDATE catalog_entities SET habitat=?, updated_at=? WHERE id=?""",
                (new_value, self.timestamp, entity["id"]),
            )
            self.provenance(entity, "habitat", new_value, snapshot, key)
            self.db.execute(
                """INSERT INTO catalog_conflicts
                   (canonical_id,field_name,existing_value,incoming_value,source_reference_id,
                    source_record_key,detected_at,resolution,existing_source_url,incoming_source_url)
                   SELECT ?, 'habitat', ?, ?, ?, ?, ?, 'accepted_incoming', ?, ?
                   WHERE NOT EXISTS (
                       SELECT 1 FROM catalog_conflicts
                       WHERE canonical_id=? AND field_name='habitat' AND source_record_key=?
                   )""",
                (canonical_id, encode(old_value), encode(new_value), snapshot["source_reference_id"],
                 key, self.timestamp, source_url, source_url, canonical_id, key),
            )
            self.counters["correction:habitat"] += 1

        # Keep the generic catch projection in sync when a correction targets a
        # row that is also represented in the catch table.
        for correction in corrections.get("corrections", []):
            self.db.execute(
                "UPDATE catch_entities SET habitat=? WHERE canonical_id=? AND active=1",
                (correction["to"], correction["canonical_id"]),
            )

    @staticmethod
    def zone_for_region(region):
        """Return only an explicitly encoded zone; leave coarse regions NULL."""
        return creature_zone_code(region)

    def apply_zone_registry(self, registry):
        """Materialize reviewed zone metadata and a provenance-backed projection.

        The free-text ``region`` field remains authoritative for the existing
        catalog.  This table only normalizes unambiguous tokens (Hexia, Taffeh,
        H83, T31 and the Snowfall/H84 label); coarse ``Đặc Sản Đảo Sao`` rows
        are deliberately left unassigned.
        """
        if registry.get("schema") != 1:
            raise ValueError("Unsupported zone registry format.")
        zones = registry.get("zones", [])
        if not zones:
            raise ValueError("Zone registry is empty.")
        self.db.execute("DELETE FROM catalog_entity_availability")
        self.db.execute("DELETE FROM catalog_zones")
        zone_by_code = {}
        for zone in zones:
            source = self.db.execute(
                "SELECT * FROM source_snapshots WHERE source_url=? ORDER BY id DESC LIMIT 1",
                (zone["source_url"],),
            ).fetchone()
            if source is None:
                raise ValueError(f"Zone source snapshot missing: {zone['source_url']}")
            parent = zone.get("parent_zone_code")
            if parent and parent not in zone_by_code:
                raise ValueError(f"Zone parent must precede child: {zone['zone_code']}")
            self.db.execute(
                """INSERT INTO catalog_zones
                   (zone_code,zone_name_vi,parent_zone_code,zone_kind,seasonal,exclusive,
                    season,weather,time_reference,active_from,active_to,verification_status,
                    source_snapshot_id,source_url,source_record_key,notes,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (zone["zone_code"], zone["zone_name_vi"], parent, zone["zone_kind"],
                 int(zone.get("seasonal", False)), int(zone.get("exclusive", False)),
                 zone.get("season"), zone.get("weather"), zone.get("time_reference"),
                 zone.get("active_from"), zone.get("active_to"), zone["verification_status"],
                 source["id"], zone["source_url"], zone["source_record_key"], zone.get("notes"),
                 self.timestamp, self.timestamp),
            )
            zone_by_code[zone["zone_code"]] = zone
            self.counters["zones.registered"] += 1

        for entity in self.db.execute(
            """SELECT * FROM catalog_entities
               WHERE active=1 AND region IS NOT NULL
                 AND domain IN ('fish','insects','shore_creatures')
               ORDER BY id""",
        ).fetchall():
            zone_code = self.zone_for_region(entity["region"])
            if zone_code is None:
                continue
            zone = zone_by_code[zone_code]
            claims = self.db.execute(
                """SELECT * FROM catalog_field_provenance
                   WHERE entity_type='catalog_entity' AND entity_id=? AND field_name='region'
                     AND value_json=? AND source_record_key IS NOT NULL
                   ORDER BY id""",
                (entity["id"], encode(entity["region"])),
            ).fetchall()
            if not claims:
                # A legacy row without a field-level claim is not promoted to a
                # stronger fact.  It remains visible through region, but not in
                # the normalized overlay projection.
                self.counters["zones.unprovenanced_region"] += 1
                continue
            # The projection is one row per entity/zone.  All competing source
            # claims remain in catalog_field_provenance and conflicts; the
            # first claim is only the provenance pointer for this compact view.
            claim = claims[0]
            self.db.execute(
                """INSERT OR IGNORE INTO catalog_entity_availability
                   (catalog_entity_id,zone_code,availability_scope,exclusive,season,weather,
                    time_reference,verification_status,source_snapshot_id,source_url,
                    source_record_key,notes,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (entity["id"], zone_code,
                 "seasonal_zone" if zone["seasonal"] else ("region" if zone["zone_kind"] == "home_region" else "zone"),
                 int(zone["exclusive"]), entity["season"], entity["weather"], entity["time_reference"],
                 claim["verification_status"], claim["source_snapshot_id"], claim["source_url"],
                 claim["source_record_key"],
                 "Normalized from region; season/weather/time remain independently auditable fields.",
                 self.timestamp, self.timestamp),
            )
            self.counters[f"zones.availability:{zone_code}"] += 1

    def link_expansion_english(self):
        for legacy in self.db.execute(
            """SELECT * FROM catalog_entities WHERE active=1
               AND domain IN ('insects','shore_creatures') AND canonical_id LIKE 'starseatools:%'""",
        ).fetchall():
            item = re.search(r":critter\.(\d+)$", legacy["canonical_id"])
            payload = json.loads(legacy["source_payload_json"] or "{}")
            snapshot = self.legacy_by_url.get(payload.get("source_url"))
            if item is None or snapshot is None:
                continue
            targets = self.db.execute(
                """SELECT * FROM catalog_entities WHERE active=1 AND domain=?
                   AND canonical_id LIKE 'gameta:%' AND game_item_id=?""",
                (legacy["domain"], int(item[1])),
            ).fetchall()
            if len(targets) != 1:
                continue
            target = dict(targets[0])
            if self.db.execute(
                """SELECT 1 FROM catalog_conflicts WHERE canonical_id=? AND field_name='game_item_id'
                   AND resolution='unresolved'""", (target["canonical_id"],),
            ).fetchone():
                continue
            self.alias(target, legacy["canonical_name"], "en", snapshot, item[0][1:])
            self.db.execute("UPDATE catalog_entities SET active=0,game_item_id=? WHERE id=?",
                            (int(item[1]), legacy["id"]))
            self.db.execute("UPDATE catch_entities SET active=0,game_item_id=? WHERE canonical_id=?",
                            (int(item[1]), legacy["canonical_id"]))
            self.counters[f"{legacy['domain']}.english_reference_linked"] += 1

    def remove_private_and_raw_content(self):
        for table in SESSION_TABLES:
            self.db.execute(f"DELETE FROM {table}")
        self.db.execute("UPDATE user_state_meta SET updated_at=?", (self.timestamp,))
        self.db.execute("DELETE FROM provenance WHERE entity_type NOT IN ('catalog_entity','catch_entity','fish','food','recipe')")
        self.db.execute("DELETE FROM catalog_field_provenance WHERE field_name='raw_page_fields'")
        for table in ("catalog_entities", "catch_entities", "fish"):
            for row in self.db.execute(f"SELECT id, source_payload_json FROM {table} WHERE source_payload_json IS NOT NULL").fetchall():
                raw = json.loads(row["source_payload_json"])
                nested = raw.get("source_payload", {}) if isinstance(raw, dict) else {}
                payload = {key: value for key, value in nested.items() if key in PLANNER_FACTS} if isinstance(nested, dict) else {}
                self.db.execute(f"UPDATE {table} SET source_payload_json=? WHERE id=?",
                                (encode(payload) if payload else None, row["id"]))
            self.db.execute(f"UPDATE {table} SET icon_key=NULL, icon_hash=NULL, notes=NULL")
        self.db.execute("DELETE FROM catalog_visual_evidence WHERE evidence_type NOT IN ('tier_color','rarity_color')")
        self.db.execute("DELETE FROM visual_evidence WHERE evidence_type NOT IN ('tier_color','rarity_color')")
        for snapshot in self.legacy_snapshots:
            raw = json.loads(snapshot["snapshot_json"])
            retained = {
                "historical_normalized_sha256": snapshot["sha256"],
                "historical_parser_version": snapshot["parser_version"],
            }
            for key in ("sha256", "identity_evidence", "revision", "license"):
                if key in raw:
                    retained[key] = raw[key]
            payload = encode(retained)
            self.db.execute("UPDATE source_snapshots SET snapshot_json=?,sha256=? WHERE id=?",
                            (payload, digest(payload.encode("utf-8")), snapshot["id"]))

    def run(self, expansion, habitat_corrections, zone_registry):
        self.register_sources(self.evidence["sources"])
        self.apply_existing_fields()
        self.apply_ask()
        self.apply_gamewith()
        self.quality_terms()
        self.catch_projection()
        self.link_english()
        self.gaps()
        self.apply_expansion(expansion)
        self.apply_habitat_corrections(habitat_corrections)
        self.counters.update(restore_creature_claims(self.db, self.legacy_snapshots))
        self.apply_zone_registry(zone_registry)
        self.remove_private_and_raw_content()


def build(source, output, manifest_path, audit_path, evidence_path, expansion_path=EXPANSION,
          habitat_corrections_path=HABITAT_CORRECTIONS, zone_registry_path=ZONE_REGISTRY):
    source = source.resolve()
    if source == output.resolve():
        raise ValueError("The catalog output must differ from the owner database.")
    if digest(source.read_bytes()) != LOCAL_SNAPSHOT_SHA256:
        raise ValueError("The owner database does not match the reviewed build input.")
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    expansion = json.loads(expansion_path.read_text(encoding="utf-8"))
    habitat_corrections = json.loads(habitat_corrections_path.read_text(encoding="utf-8"))
    zone_registry = json.loads(zone_registry_path.read_text(encoding="utf-8"))
    if evidence["schema"] != 1 or expansion["schema"] != 1 or zone_registry.get("schema") != 1:
        raise ValueError("Unsupported reviewed evidence format.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="catalog-build-", dir=output.parent) as tmp:
        staged = Path(tmp) / output.name
        with LocalDatabase.open_catalog(source) as origin:
            copied = sqlite3.connect(staged)
            try:
                origin.connection.backup(copied)
            finally:
                copied.close()
        with LocalDatabase(staged) as catalog:
            engine = CatalogBuild(catalog.connection, evidence)
            with catalog.connection:
                engine.run(expansion, habitat_corrections, zone_registry)
            catalog.connection.execute("VACUUM")
            if catalog.connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Invalid offline SQLite snapshot.")
            if catalog.connection.execute("PRAGMA foreign_key_check").fetchall():
                raise ValueError("Offline SQLite snapshot has dangling references.")
            audit = audit_catalog(catalog)
        if digest(source.read_bytes()) != LOCAL_SNAPSHOT_SHA256:
            raise ValueError("The owner database changed during the build.")
        staged.replace(output)
    manifest = {
        "snapshot_version": "2026-12-18.3",
        "schema_version": audit["schema_version"],
        "catalog_sha256": digest(output.read_bytes()),
        "owner_input_sha256": LOCAL_SNAPSHOT_SHA256,
        "reviewed_evidence_sha256": digest(evidence_path.read_bytes()),
        "expansion_evidence_sha256": digest(expansion_path.read_bytes()),
        "habitat_corrections_sha256": digest(habitat_corrections_path.read_bytes()),
        "zone_registry_sha256": digest(zone_registry_path.read_bytes()),
        "catalog_scope": "owner-local factual catalog; public redistribution has not been cleared",
        "source_hashes": "New source sha256 hashes HTTP response bytes. Historical original hashes refer to normalized payloads retained in the owner input. Packaged source_snapshots.sha256 hashes the stored metadata envelope.",
        "source_authority_classes": {
            "official": "Published by the game rights holder; applies only to directly sourced facts.",
            "community": "Independent source or reviewed extraction with a cited origin.",
            "unknown": "Publishing authority or origin could not be established.",
        },
        "assets": {"catalog_images_bundled": False, "ocr": "Existing separately licensed bundle, unchanged"},
        "sources": evidence["sources"] | expansion["sources"],
        "legacy_sources": evidence["legacy_source_policies"],
        "source_counts": evidence["counts"] | expansion["counts"],
        "reference_only_fish": evidence["gamesdb_extra"],
        "additional_reference_only": expansion["reference_only"],
        "build_counts": dict(sorted(engine.counters.items())),
    }
    write_json(manifest_path, manifest)
    audit["catalog_sha256"] = manifest["catalog_sha256"]
    audit["source_counts"] = manifest["source_counts"]
    audit["build_counts"] = manifest["build_counts"]
    write_json(audit_path, audit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=ROOT / "petit_planet.sqlite3")
    parser.add_argument("--output", type=Path, default=BUNDLED_CATALOG)
    parser.add_argument("--manifest", type=Path, default=SOURCE_MANIFEST)
    parser.add_argument("--audit", type=Path, default=AUDIT)
    parser.add_argument("--evidence", type=Path, default=EVIDENCE)
    parser.add_argument("--expansion", type=Path, default=EXPANSION)
    parser.add_argument("--habitat-corrections", type=Path, default=HABITAT_CORRECTIONS)
    parser.add_argument("--zone-registry", type=Path, default=ZONE_REGISTRY)
    args = parser.parse_args()
    build(args.input, args.output, args.manifest, args.audit, args.evidence, args.expansion,
          args.habitat_corrections, args.zone_registry)


if __name__ == "__main__":
    main()
