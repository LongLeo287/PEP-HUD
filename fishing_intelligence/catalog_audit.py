# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only catalog inventory and evidence-gated overlay metadata."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from .assets import resolve_asset_path, resolve_entity_icon
from .database import LocalDatabase
from .catalog_validation import validate_creature_catalog


_EXPECTED = frozenset({"fish", "sea_creatures", "insects", "crops", "trees", "flowers", "resources", "recipes",
                       "neighbors", "interior", "foods"})
_FIELDS = ("category", "habitat", "appearance_place", "acquisition_place", "rarity", "rank",
           "quality_label", "tier_color", "item_color", "shadow_size", "game_item_id", "icon_key", "icon_hash",
           "scientific_name", "region", "season", "time_reference", "weather",
           "server_time_start", "server_time_end", "sell_value", "buy_value",
           "source_reference_id")
_TRUSTED = ("observed", "verified", "community")

# Accessible UI swatches for the explicit q-* tokens in the Gameta importer.
_TIER_STYLES = {
    "common": ("Thường", None),
    "uncommon": ("Ít gặp", None),
    "rare": ("Hiếm", None),
    "stellar": ("Cấp Sao", None),
    "gold": ("Vàng", "#FFD477"),
    "purple": ("Tím", "#D1AAFF"),
    "grey": ("Xám", "#C2CBD5"),
    "prismatic": ("Lăng kính", None),
    "yellow": ("Vàng", "#FFEC8A"),
    "inferior": ("Còi cọc", None),
    "unusual": ("Kỳ lạ", None),
    "plump": ("Mập mạp", None),
    "dreamcrop": ("Cây Trồng Vua Mộng Ảo", None),
    "radiant_crop": ("Cây Trồng Vua Rực Rỡ", None),
    "rank_1": ("Bậc 1", None),
}
_TIER_STYLES["vivid"] = ("S\u1eafc s\u1ee1", "#FFE14A")

_TIER_ALIASES = {
    "hiếm": "rare", "cấp sao": "stellar", "thường": "common",
    "còi cọc": "inferior", "kỳ lạ": "unusual", "mập mạp": "plump",
    "cây trồng vua mộng ảo": "dreamcrop", "cây trồng vua rực rỡ": "radiant_crop",
    "1": "rank_1",
}

_QUALITY_DISPLAY_LABELS = {
    "gold_radiant_exclusive": "Vàng rực rỡ độc quyền",
    "gold_radiant": "Vàng rực rỡ",
    "gold_exclusive": "Vàng độc quyền",
    "gold": "Vàng",
    "purple": "Tím",
    "grey": "Xám",
}
_QUALITY_COMPACT_BADGES = {
    "gold_radiant_exclusive": ("VÀNG ✦", "ĐỘC QUYỀN"),
    "gold_radiant": ("VÀNG ✦",),
    "gold_exclusive": ("VÀNG", "ĐỘC QUYỀN"),
    "gold": ("VÀNG",),
    "purple": ("TÍM",),
    "grey": ("XÁM",),
}
_QUALITY_BADGE_STYLES = {
    # label, visual marker, badge background, badge foreground
    "gold_radiant_exclusive": ("VÀNG", "✦ 🔒", "#FFE14A", "#102238"),
    "gold_radiant": ("VÀNG", "✦", "#FFE14A", "#102238"),
    "gold_exclusive": ("VÀNG", "🔒", "#FFB300", "#102238"),
    "gold": ("VÀNG", "◆", "#FFD477", "#102238"),
    "purple": ("TÍM", "◆", "#D1AAFF", "#102238"),
    "grey": ("XÁM", "◆", "#C2CBD5", "#102238"),
}


@dataclass(frozen=True, slots=True)
class QualityBadgeVisual:
    """A real visual badge spec; labels stay in history/accessibility text.

    The activity card must not print a rarity phrase such as ``TÍM ◆``.  The
    card draws this spec as a vector mark, while ``label`` is retained for
    logs, tests and non-visual hosts.
    """

    label: str
    background: str
    foreground: str
    shape: str
    exclusive: bool = False
    radiant: bool = False

    @property
    def accessible_text(self) -> str:
        suffix = " độc quyền" if self.exclusive else ""
        prefix = "Vàng rực rỡ" if self.radiant else self.label.title()
        return f"{prefix}{suffix}"


_QUALITY_BADGE_VISUALS = {
    "gold_radiant_exclusive": QualityBadgeVisual("Vàng", "#FFE14A", "#102238", "star", True, True),
    "gold_radiant": QualityBadgeVisual("Vàng", "#FFE14A", "#102238", "star", False, True),
    "gold_exclusive": QualityBadgeVisual("Vàng", "#FFB300", "#102238", "diamond", True, False),
    "gold": QualityBadgeVisual("Vàng", "#FFD477", "#102238", "diamond"),
    "purple": QualityBadgeVisual("Tím", "#D1AAFF", "#102238", "diamond"),
    "grey": QualityBadgeVisual("Xám", "#C2CBD5", "#102238", "diamond"),
}
_RADIANT_VARIANTS = frozenset({"radiant", "prismatic", "q-prismatic", "vàng rực rỡ", "gold radiant"})


def rarity_label(tier: str) -> str:
    if tier in _QUALITY_DISPLAY_LABELS:
        return _QUALITY_DISPLAY_LABELS[tier]
    return _TIER_STYLES.get(tier, (tier[:1].upper() + tier[1:], None))[0]


def quality_compact_badges(quality_class: str | None) -> tuple[str, ...]:
    """Return short UI badges; keep base quality and Radiant/scope separate."""
    if not isinstance(quality_class, str):
        return ()
    return _QUALITY_COMPACT_BADGES.get(quality_class, ())


def quality_badge_style(quality_class: str | None) -> tuple[str, str, str, str] | None:
    """Return the compact visual badge without spelling out the full tier name."""
    if not isinstance(quality_class, str):
        return None
    return _QUALITY_BADGE_STYLES.get(quality_class)


def quality_badge_visual(quality_class: str | None) -> QualityBadgeVisual | None:
    """Return the vector badge used by the activity card renderer."""

    if not isinstance(quality_class, str):
        return None
    return _QUALITY_BADGE_VISUALS.get(quality_class)


def rarity_token(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    token = " ".join(value.casefold().split())
    if token.startswith("q-") and token[2:] in _TIER_STYLES:
        return token[2:]
    return token if token in _TIER_STYLES else _TIER_ALIASES.get(token)


def quality_class_key(base_rarity: str | None, special_variant: str | None = None,
                      exclusive_state: bool | int | None = False) -> str | None:
    """Map explicit catalog facts to a mutually exclusive display class.

    Missing rarity stays unavailable (not a guessed tier).  A q-gold entity
    without a normalized exclusive-zone row is the ordinary gold display
    class; this is a catalog projection rule, not a claim that every possible
    zone has been exhaustively enumerated.  Radiant is never inferred from an
    item color or a gold shadow.
    """
    base = rarity_token(base_rarity)
    if base in {"purple", "grey"}:
        return base
    if base != "gold":
        return None
    variant = " ".join(str(special_variant or "").casefold().split())
    radiant = variant in _RADIANT_VARIANTS
    exclusive = bool(exclusive_state)
    if radiant and exclusive:
        return "gold_radiant_exclusive"
    if radiant:
        return "gold_radiant"
    return "gold_exclusive" if exclusive else "gold"


@dataclass(frozen=True, slots=True)
class EntityVisual:
    habitat: str | None = None
    category: str | None = None
    quality: str | None = None
    color: str | None = None
    asset_path: str | None = None
    source_ids: tuple[int, ...] = ()
    quality_field: str | None = None
    tier_color: str | None = None
    shadow_size: str | None = None
    sell_value: int | float | None = None


def visual_hex(value) -> str | None:
    return value.upper() if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value) else None


def _visual_data(row, asset_root: Path | None) -> tuple[dict, str | None]:
    try:
        evidence = json.loads(row["evidence_json"] or "{}")
    except (ValueError, TypeError):
        return {}, None
    if not isinstance(evidence, dict):
        return {}, None
    filename = evidence.get("asset_path")
    digest = row["evidence_hash"]
    license_id = evidence.get("license")
    if (asset_root is None or not isinstance(filename, str) or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
            or not isinstance(license_id, str) or license_id.strip().casefold() in {"", "unknown", "unverified", "none"}):
        return evidence, None
    path = resolve_asset_path(asset_root, filename, digest, license_id)
    return evidence, str(path) if path is not None else None


def entity_visual(database: LocalDatabase, canonical_id: str, asset_root: Path | None = None) -> EntityVisual:
    visual = EntityVisual()
    disputed = database.catalog_disputed_fields(canonical_id)
    tiers: dict[str, dict[str, str]] = {"rarity": {}, "rank": {}}
    tier_colors: set[tuple[str | None, str]] = set()
    game_item_id = None
    shadow_size = None
    sell_value = None
    for table, evidence_table, foreign_key in (
        ("catalog_entities", "catalog_visual_evidence", "catalog_entity_id"),
        ("catch_entities", "visual_evidence", "catch_entity_id"),
    ):
        entity = database.connection.execute(
            f"SELECT * FROM {table} WHERE canonical_id=? AND active=1", (canonical_id,),
        ).fetchone()
        if not entity:
            continue
        keys = entity.keys()
        if game_item_id is None and "game_item_id" in keys and entity["game_item_id"] is not None:
            game_item_id = entity["game_item_id"]
        color = asset = None
        sources = set()
        verified = entity["verification_status"] in _TRUSTED and entity["source_reference_id"] is not None
        if verified:
            if shadow_size is None and "shadow_size" in keys and "shadow_size" not in disputed:
                raw_shadow = entity["shadow_size"]
                if isinstance(raw_shadow, str) and raw_shadow.strip():
                    shadow_size = raw_shadow.strip()
            if sell_value is None and "sell_value" in keys and "sell_value" not in disputed:
                raw_sell = entity["sell_value"]
                if isinstance(raw_sell, (int, float)) and not isinstance(raw_sell, bool) and raw_sell > 0:
                    sell_value = int(raw_sell) if float(raw_sell).is_integer() else raw_sell
            sources.add(entity["source_reference_id"])
            for field_name in tiers:
                if token := rarity_token(entity[field_name]):
                    tiers[field_name].setdefault(token, entity[field_name].strip())
            if table == "catalog_entities":
                sources.update(row[0] for row in database.connection.execute(
                    """SELECT DISTINCT s.source_reference_id FROM catalog_field_provenance p
                       JOIN source_snapshots s ON s.id=p.source_snapshot_id
                       WHERE p.entity_type='catalog_entity' AND p.entity_id=?
                       AND p.field_name IN ('rarity','rank') AND p.verification_status IN ('community','verified','observed')""",
                    (entity["id"],),
                ) if row[0] is not None)
        for candidate in database.connection.execute(
            f"SELECT * FROM {evidence_table} WHERE {foreign_key}=? AND source_reference_id IS NOT NULL "
            "AND verification_status IN ('verified','observed','community') "
            "ORDER BY CASE verification_status WHEN 'verified' THEN 0 WHEN 'observed' THEN 1 ELSE 2 END, id DESC",
            (entity["id"],),
        ):
            evidence, image = _visual_data(candidate, asset_root)
            shade = visual_hex(evidence.get("color"))
            tier_shade = visual_hex(evidence.get("tier_color") or evidence.get("rarity_color"))
            if tier_shade or candidate["evidence_type"] in {"tier_color", "rarity_color"}:
                source_tier = evidence.get("tier") or evidence.get("rarity")
                swatch = tier_shade or shade
                if swatch and (source_tier is None or rarity_token(source_tier)):
                    tier_colors.add((rarity_token(source_tier), swatch))
                    sources.add(candidate["source_reference_id"])
            if (not asset and image) or (not color and shade):
                sources.add(candidate["source_reference_id"])
            color = color or shade
            asset = asset or image
        visual = EntityVisual(
            visual.habitat or (entity["habitat"] if verified and "habitat" not in disputed else None),
            visual.category or (entity["category"] if verified else None),
            color=visual.color or color, asset_path=visual.asset_path or asset,
            source_ids=tuple(sorted(set(visual.source_ids) | sources)),
        )
    resolved_asset = visual.asset_path
    if resolved_asset is None and asset_root is not None:
        manifest_icon = resolve_entity_icon(
            asset_root,
            canonical_id=canonical_id,
            game_item_id=game_item_id,
        )
        if manifest_icon is not None:
            resolved_asset = str(manifest_icon)
    field_name = next((field for field, values in tiers.items() if values or field in disputed), None)
    quality_disputed = {"rarity", "quality_label", "tier_color", "rarity_color"} & disputed
    tier = (next(iter(tiers[field_name])) if field_name and field_name not in disputed
            and not quality_disputed and len(tiers[field_name]) == 1 else None)
    colors = {shade for swatch_tier, shade in tier_colors if swatch_tier in {None, tier}}
    swatch = None
    if tier and not ({"tier_color", "rarity_color"} & disputed) and len(colors) < 2:
        swatch = next(iter(colors), _TIER_STYLES.get(tier, (None, None))[1])
    quality = tiers[field_name][tier] if tier else None
    return EntityVisual(visual.habitat, visual.category, quality, visual.color, resolved_asset, visual.source_ids,
                        field_name if tier else None, swatch, shadow_size=shadow_size, sell_value=sell_value)


def audit_catalog(database: LocalDatabase, asset_root: Path | None = None) -> dict:
    conn = database.connection
    tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    totals = {name: conn.execute(f'SELECT count(*) FROM "{name.replace(chr(34), chr(34) * 2)}"').fetchone()[0]
              for name in sorted(tables)}
    projected = {}
    for table in ("catalog_entities", "catch_entities"):
        for row in conn.execute(f"SELECT * FROM {table} WHERE active=1"):
            # Generic projections can mirror catch rows with the same canonical ID.
            projected[row["canonical_id"]] = (table, dict(row))
    groups: dict[str, list[dict]] = {domain: [] for domain in sorted(_EXPECTED)}
    for table, row in projected.values():
        domain = ("fish" if row["category"] == "fish" else "sea_creatures") if table == "catch_entities" else row["domain"]
        if domain == "shore_creatures":
            domain = "sea_creatures"
        if domain in {"gather", "gatherables", "materials", "foraging", "wood", "stone", "shells", "weeds", "fruits"}:
            domain = "resources"
        groups.setdefault(domain, []).append(row)
    gaps = database.catalog_gaps()
    primary_vi_ids = {row[0] for row in conn.execute(
        """SELECT DISTINCT e.canonical_id FROM catalog_entities e
           JOIN catalog_entity_aliases a ON a.catalog_entity_id=e.id
           WHERE e.active=1 AND a.locale='vi' AND a.alias=e.canonical_name AND a.source_reference_id IS NOT NULL
             AND a.verification_status IN ('observed','verified','community')""",
    )}
    inventory = {}
    for domain, rows in sorted(groups.items()):
        legacy = totals.get(domain, 0) if domain in {"recipes", "foods"} else 0
        numeric_ids = [row["source_numeric_id"] for row in rows if row.get("source_numeric_id") is not None]
        inventory[domain] = {
            "canonical_rows": len(rows), "legacy_rows": legacy,
            "source_backed_primary_vi": sum(row["canonical_id"] in primary_vi_ids for row in rows),
            "distinct_game_item_ids": len({row["game_item_id"] for row in rows if row.get("game_item_id") is not None}),
            "distinct_numeric_source_ids": len(set(numeric_ids)), "rows_with_numeric_source_id": len(numeric_ids),
            "coverage": "partial_unverified" if rows or legacy else "no_active_data",
            "statuses": {status: sum(row["verification_status"] == status for row in rows)
                         for status in ("observed", "verified", "community", "inferred", "conflict", "stale")},
            "missing": {key: sum(row.get(key) in (None, "") for row in rows) for key in _FIELDS},
            "allowed_local_visual_assets": sum(bool(entity_visual(database, row["canonical_id"], asset_root).asset_path)
                                               for row in rows) if asset_root else 0,
        }
    # Preserve the public rollup and expose crop/flower and resource coverage
    # against the exact generic catalog rows and their Vietnamese subset.
    raw_domains = {}
    for source_row in conn.execute("SELECT * FROM catalog_entities ORDER BY domain,id"):
        row = dict(source_row)
        domain = raw_domains.setdefault(row["domain"], {
            "active": 0, "inactive": 0, "primary_vi": 0, "primary_vi_populated": dict.fromkeys(_FIELDS, 0),
        })
        domain["active" if row["active"] else "inactive"] += 1
        if row["canonical_id"] in primary_vi_ids:
            domain["primary_vi"] += 1
            for key in _FIELDS:
                domain["primary_vi_populated"][key] += row.get(key) not in (None, "")
    for table, sql in (
        ("aliases_by_locale", """SELECT e.domain,a.locale,count(*) FROM catalog_entity_aliases a
                               JOIN catalog_entities e ON a.catalog_entity_id=e.id
                               WHERE e.active=1 GROUP BY e.domain,a.locale"""),
        ("provenance_by_field", """SELECT e.domain,
                                      CASE WHEN p.field_name LIKE 'alias:%' THEN 'alias' ELSE p.field_name END,
                                      count(*) FROM catalog_field_provenance p
                                      JOIN catalog_entities e ON p.entity_type='catalog_entity' AND p.entity_id=e.id
                                      WHERE e.active=1 GROUP BY e.domain,2"""),
        ("unresolved_conflicts_by_field", """SELECT e.domain,c.field_name,count(*) FROM catalog_conflicts c
                                             JOIN catalog_entities e ON c.canonical_id=e.canonical_id
                                             WHERE e.active=1 AND c.resolution='unresolved' GROUP BY e.domain,c.field_name"""),
    ):
        for domain, field, count in conn.execute(sql):
            raw_domains[domain].setdefault(table, {})[field] = count
    return {
        "schema_version": database.schema_version,
        "integrity": conn.execute("PRAGMA quick_check").fetchone()[0],
        "totals": totals, "domains": inventory, "catalog_domains": raw_domains, "gaps": gaps,
        "creature_validation": validate_creature_catalog(conn),
        "zone_projection": {
            row[0]: {"entities": row[1], "exclusive": row[2], "seasonal": row[3]}
            for row in conn.execute(
                """SELECT zone_code, count(DISTINCT catalog_entity_id),
                          max(exclusive), max(CASE WHEN availability_scope='seasonal_zone' THEN 1 ELSE 0 END)
                   FROM catalog_entity_availability GROUP BY zone_code ORDER BY zone_code""",
            )
        },
        "catch_projection_by_category": {row[0]: row[1] for row in conn.execute(
            "SELECT category, count(*) FROM catch_entities WHERE active=1 GROUP BY category")},
        "field_provenance_counts": {row[0]: row[1] for row in conn.execute(
            """SELECT CASE WHEN field_name LIKE 'alias:%' THEN 'alias' ELSE field_name END AS field, count(*)
               FROM catalog_field_provenance GROUP BY field ORDER BY field""")},
        "conflicts_by_field": {row[0]: row[1] for row in conn.execute(
            "SELECT field_name,count(*) FROM catalog_conflicts GROUP BY field_name ORDER BY field_name")},
        "source_snapshots_by_parser": {row[0]: row[1] for row in conn.execute(
            "SELECT parser_version,count(*) FROM source_snapshots GROUP BY parser_version ORDER BY parser_version")},
        "sources": [dict(row) for row in conn.execute(
            "SELECT id, kind, url, title, publisher, owner_provided, notes FROM source_references ORDER BY id")],
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, nargs="?")
    parser.add_argument("--asset-root", type=Path)
    args = parser.parse_args(argv)
    with LocalDatabase.open_catalog(args.database) as database:
        print(json.dumps(audit_catalog(database, args.asset_root), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
