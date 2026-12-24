# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""SQLite schema migrations for the local Petit Planet knowledge base.

Migrations are intentionally local and deterministic.  Nothing in this module
opens a URL, invokes a scraper, or assumes that a value exists when it was not
provided by an owner-supplied source.
"""

from __future__ import annotations

import sqlite3


CURRENT_SCHEMA_VERSION = 3


MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY,
        applied_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS observers (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        provider TEXT,
        metadata_json TEXT,
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS source_references (
        id INTEGER PRIMARY KEY,
        kind TEXT NOT NULL CHECK (kind IN ('manual', 'csv', 'json', 'website_reference', 'screenshot', 'observer')),
        url TEXT,
        title TEXT,
        publisher TEXT,
        captured_at TEXT,
        owner_provided INTEGER NOT NULL DEFAULT 0 CHECK (owner_provided IN (0, 1)),
        notes TEXT,
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS provenance (
        id INTEGER PRIMARY KEY,
        entity_type TEXT NOT NULL,
        entity_id INTEGER NOT NULL,
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        verification_status TEXT NOT NULL CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        evidence_note TEXT,
        observed_at TEXT,
        created_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS fish (
        id INTEGER PRIMARY KEY,
        canonical_name TEXT NOT NULL UNIQUE,
        habitat TEXT,
        server_time_start TEXT,
        server_time_end TEXT,
        weather TEXT,
        rarity TEXT,
        sell_value REAL,
        buy_value REAL,
        currency TEXT,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        verification_status TEXT NOT NULL DEFAULT 'inferred' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        CHECK (server_time_start IS NULL OR server_time_start GLOB '[0-2][0-9]:[0-5][0-9]'),
        CHECK (server_time_end IS NULL OR server_time_end GLOB '[0-2][0-9]:[0-5][0-9]')
    );

    CREATE TABLE IF NOT EXISTS aliases (
        id INTEGER PRIMARY KEY,
        entity_type TEXT NOT NULL CHECK (entity_type IN ('fish', 'food', 'recipe')),
        entity_id INTEGER NOT NULL,
        alias TEXT NOT NULL,
        locale TEXT,
        is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
        verification_status TEXT NOT NULL DEFAULT 'inferred' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        UNIQUE (entity_type, entity_id, alias, locale)
    );

    CREATE TABLE IF NOT EXISTS foods (
        id INTEGER PRIMARY KEY,
        canonical_name TEXT NOT NULL UNIQUE,
        stamina_restore REAL,
        quantity REAL,
        value REAL,
        currency TEXT,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        verification_status TEXT NOT NULL DEFAULT 'inferred' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS recipes (
        id INTEGER PRIMARY KEY,
        canonical_name TEXT NOT NULL UNIQUE,
        output_food_id INTEGER REFERENCES foods(id) ON DELETE SET NULL,
        output_quantity REAL,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        verification_status TEXT NOT NULL DEFAULT 'inferred' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS recipe_ingredients (
        recipe_id INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
        food_id INTEGER REFERENCES foods(id) ON DELETE SET NULL,
        ingredient_name TEXT NOT NULL,
        quantity REAL,
        PRIMARY KEY (recipe_id, ingredient_name)
    );

    CREATE TABLE IF NOT EXISTS stamina_effects (
        id INTEGER PRIMARY KEY,
        food_id INTEGER REFERENCES foods(id) ON DELETE CASCADE,
        recipe_id INTEGER REFERENCES recipes(id) ON DELETE CASCADE,
        effect_type TEXT NOT NULL CHECK (effect_type IN ('restore', 'cost', 'modifier', 'unknown')),
        stamina_delta REAL,
        duration_seconds REAL,
        verification_status TEXT NOT NULL DEFAULT 'inferred' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        notes TEXT,
        CHECK ((food_id IS NOT NULL) OR (recipe_id IS NOT NULL))
    );

    CREATE TABLE IF NOT EXISTS fishing_sessions (
        id INTEGER PRIMARY KEY,
        observer_id INTEGER REFERENCES observers(id) ON DELETE SET NULL,
        started_at TEXT NOT NULL,
        ended_at TEXT,
        notes TEXT
    );

    CREATE TABLE IF NOT EXISTS catch_observations (
        id INTEGER PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES fishing_sessions(id) ON DELETE CASCADE,
        observer_id INTEGER REFERENCES observers(id) ON DELETE SET NULL,
        fish_id INTEGER REFERENCES fish(id) ON DELETE SET NULL,
        catch_name TEXT NOT NULL,
        catch_count INTEGER,
        observed_at TEXT NOT NULL,
        stamina_before REAL,
        stamina_after REAL,
        food_id INTEGER REFERENCES foods(id) ON DELETE SET NULL,
        food_name TEXT,
        food_count REAL,
        confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
        verification_status TEXT NOT NULL DEFAULT 'observed' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        frame_id TEXT,
        raw_observation_json TEXT,
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        CHECK (catch_count IS NULL OR catch_count >= 0),
        CHECK (food_count IS NULL OR food_count >= 0)
    );

    CREATE INDEX IF NOT EXISTS idx_fish_active ON fish(active, canonical_name);
    CREATE INDEX IF NOT EXISTS idx_fish_habitat ON fish(habitat);
    CREATE INDEX IF NOT EXISTS idx_alias_lookup ON aliases(entity_type, alias, locale);
    CREATE INDEX IF NOT EXISTS idx_catch_observed_at ON catch_observations(observed_at);
    CREATE INDEX IF NOT EXISTS idx_catch_session ON catch_observations(session_id, observed_at);
    CREATE INDEX IF NOT EXISTS idx_provenance_entity ON provenance(entity_type, entity_id);
    """,
    """
    CREATE TABLE IF NOT EXISTS catch_entities (
        id INTEGER PRIMARY KEY,
        canonical_id TEXT NOT NULL UNIQUE,
        canonical_name TEXT NOT NULL UNIQUE,
        category TEXT NOT NULL CHECK (category IN ('fish', 'mollusk', 'crustacean', 'shellfish', 'shrimp', 'crab', 'aquatic_other', 'shore_other')),
        rank TEXT,
        type TEXT,
        icon_key TEXT,
        icon_hash TEXT,
        habitat TEXT,
        server_time_start TEXT,
        server_time_end TEXT,
        weather TEXT,
        rarity TEXT,
        sell_value REAL,
        buy_value REAL,
        currency TEXT,
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        verification_status TEXT NOT NULL DEFAULT 'inferred' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        notes TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE IF NOT EXISTS catch_entity_aliases (
        id INTEGER PRIMARY KEY,
        catch_entity_id INTEGER NOT NULL REFERENCES catch_entities(id) ON DELETE CASCADE,
        alias TEXT NOT NULL,
        locale TEXT,
        is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
        verification_status TEXT NOT NULL DEFAULT 'inferred' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
        source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
        UNIQUE (catch_entity_id, alias, locale)
    );

    INSERT OR IGNORE INTO catch_entities
        (canonical_id, canonical_name, category, rank, type, icon_key, icon_hash, habitat, server_time_start, server_time_end, weather, rarity,
         sell_value, buy_value, currency, active, verification_status, source_reference_id, notes, created_at, updated_at)
    SELECT 'fish:' || lower(replace(canonical_name, ' ', '-')), canonical_name, 'fish', NULL, NULL, NULL, NULL, habitat, server_time_start, server_time_end, weather, rarity,
           sell_value, buy_value, currency, active, verification_status, source_reference_id, notes, created_at, updated_at
    FROM fish;

    CREATE TABLE IF NOT EXISTS activity_events (
        id INTEGER PRIMARY KEY,
        session_id INTEGER NOT NULL REFERENCES fishing_sessions(id) ON DELETE CASCADE,
        event_type TEXT NOT NULL CHECK (event_type IN ('session_start', 'catch', 'shellfish_pickup', 'insect_catch', 'tree_chop', 'gather', 'flower_water', 'flower_plant', 'flower_harvest', 'tree_plant', 'tree_water', 'tree_harvest')),
        category TEXT,
        occurred_at TEXT NOT NULL,
        confidence REAL CHECK (confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
        payload_json TEXT,
        verification_status TEXT NOT NULL DEFAULT 'observed' CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale'))
    );

    ALTER TABLE catch_observations ADD COLUMN category TEXT NOT NULL DEFAULT 'fish'
        CHECK (category IN ('fish', 'mollusk', 'crustacean', 'shellfish', 'shrimp', 'crab', 'aquatic_other', 'shore_other'));
    ALTER TABLE catch_observations ADD COLUMN catch_entity_id INTEGER REFERENCES catch_entities(id) ON DELETE SET NULL;
    ALTER TABLE catch_observations ADD COLUMN activity_event_id INTEGER REFERENCES activity_events(id) ON DELETE SET NULL;

    UPDATE catch_observations
       SET catch_entity_id = (SELECT id FROM catch_entities WHERE catch_entities.canonical_name = catch_observations.catch_name)
     WHERE catch_entity_id IS NULL;

    CREATE INDEX IF NOT EXISTS idx_catch_entities_active ON catch_entities(active, category, canonical_name);
    CREATE INDEX IF NOT EXISTS idx_activity_events_session ON activity_events(session_id, occurred_at, id);
    """,
    """
    ALTER TABLE fish ADD COLUMN rank TEXT;
    ALTER TABLE fish ADD COLUMN type TEXT;
    ALTER TABLE fish ADD COLUMN icon_key TEXT;
    ALTER TABLE fish ADD COLUMN icon_hash TEXT;
    """,
)


def migrate(connection: sqlite3.Connection) -> int:
    """Apply all known migrations and return the resulting schema version."""

    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    current = connection.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
    for version, sql in enumerate(MIGRATIONS, start=1):
        if version <= current:
            continue
        # Version 3 was originally a pair of bare ALTER TABLE statements.
        # A process crash after one ALTER but before the migration ledger
        # insert would make the retry fail with "duplicate column".  Apply
        # that historical migration idempotently so old local catalogs can be
        # recovered without being rebuilt or guessed at.
        if version == 3:
            _apply_fish_extension_migration(connection)
        else:
            connection.executescript(sql)
        connection.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (?, datetime('now'))",
            (version,),
        )
        connection.commit()
    # Catalog extensions are deliberately applied idempotently outside the
    # numbered MVP migrations.  This keeps existing version-3 databases
    # readable while adding only nullable owner-data fields and new ledgers.
    _apply_catalog_extensions(connection)
    # Do not report a downgrade when a newer local schema marker is present.
    # Unknown future migrations are left untouched for a newer package.
    return max(len(MIGRATIONS), int(current))


def _apply_fish_extension_migration(connection: sqlite3.Connection) -> None:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(fish)")}
    for name, declaration in (
        ("rank", "TEXT"),
        ("type", "TEXT"),
        ("icon_key", "TEXT"),
        ("icon_hash", "TEXT"),
    ):
        if name not in columns:
            connection.execute(f"ALTER TABLE fish ADD COLUMN {name} {declaration}")


def _apply_catalog_extensions(connection: sqlite3.Connection) -> None:
    """Add the validated catalog columns introduced after the MVP schema.

    SQLite has no ``ADD COLUMN IF NOT EXISTS``.  Inspecting the table first
    makes this safe for both a fresh database and an existing v3 database.
    """
    def columns(table: str) -> set[str]:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}

    additions = {
        "catch_entities": {
            "entity_kind": "TEXT NOT NULL DEFAULT 'catch'",
            "source_numeric_id": "INTEGER",
            "scientific_name": "TEXT",
            "special_variant": "TEXT",
            "time_reference": "TEXT",
            "season": "TEXT",
            "region": "TEXT",
            "aquarium_data_json": "TEXT",
            "source_payload_json": "TEXT",
            "effective_from": "TEXT",
            "effective_to": "TEXT",
        },
        "catch_observations": {
            "habitat": "TEXT",
            "ownership": "TEXT NOT NULL DEFAULT 'unknown'",
            "ownership_evidence": "TEXT",
        },
        "activity_events": {
            "ownership": "TEXT NOT NULL DEFAULT 'unknown'",
            "ownership_evidence": "TEXT",
        },
        "fish": {
            "entity_kind": "TEXT NOT NULL DEFAULT 'fish'",
            "source_numeric_id": "INTEGER",
            "scientific_name": "TEXT",
            "special_variant": "TEXT",
            "time_reference": "TEXT",
            "season": "TEXT",
            "region": "TEXT",
            "aquarium_data_json": "TEXT",
            "source_payload_json": "TEXT",
            "effective_from": "TEXT",
            "effective_to": "TEXT",
        },
        "provenance": {
            "source_record_key": "TEXT",
            "effective_from": "TEXT",
            "effective_to": "TEXT",
        },
    }
    for table, table_additions in additions.items():
        existing = columns(table)
        for name, declaration in table_additions.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS catalog_entities (
            id INTEGER PRIMARY KEY,
            canonical_id TEXT NOT NULL UNIQUE,
            canonical_name TEXT NOT NULL,
            domain TEXT NOT NULL,
            entity_kind TEXT NOT NULL,
            category TEXT,
            rank TEXT, type TEXT, icon_key TEXT, icon_hash TEXT,
            habitat TEXT, server_time_start TEXT, server_time_end TEXT,
            weather TEXT, season TEXT, rarity TEXT, sell_value REAL, buy_value REAL,
            currency TEXT, region TEXT, scientific_name TEXT, special_variant TEXT,
            time_reference TEXT, aquarium_data_json TEXT, source_numeric_id INTEGER,
            source_payload_json TEXT, effective_from TEXT, effective_to TEXT,
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            verification_status TEXT NOT NULL DEFAULT 'inferred'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            notes TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE (domain, canonical_name)
        );
        CREATE TABLE IF NOT EXISTS catalog_entity_aliases (
            id INTEGER PRIMARY KEY,
            catalog_entity_id INTEGER NOT NULL REFERENCES catalog_entities(id) ON DELETE CASCADE,
            alias TEXT NOT NULL, locale TEXT,
            is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
            verification_status TEXT NOT NULL DEFAULT 'inferred'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            UNIQUE (catalog_entity_id, alias, locale)
        );
        CREATE TABLE IF NOT EXISTS catalog_visual_evidence (
            id INTEGER PRIMARY KEY,
            catalog_entity_id INTEGER NOT NULL REFERENCES catalog_entities(id) ON DELETE CASCADE,
            evidence_type TEXT NOT NULL, evidence_key TEXT, evidence_hash TEXT,
            evidence_json TEXT, locale TEXT,
            verification_status TEXT NOT NULL DEFAULT 'inferred'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            effective_at TEXT,
            UNIQUE (catalog_entity_id, evidence_type, evidence_key, evidence_hash)
        );
        CREATE TABLE IF NOT EXISTS catalog_gaps (
            id INTEGER PRIMARY KEY, domain TEXT NOT NULL UNIQUE,
            status TEXT NOT NULL DEFAULT 'not_supplied'
                CHECK (status IN ('not_supplied', 'partial', 'supplied')),
            reason TEXT NOT NULL,
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_catalog_entities_domain ON catalog_entities(domain, active, canonical_name);
        CREATE INDEX IF NOT EXISTS idx_catalog_entities_kind ON catalog_entities(entity_kind, canonical_name);
        CREATE INDEX IF NOT EXISTS idx_catalog_alias_lookup ON catalog_entity_aliases(alias, locale);
        CREATE INDEX IF NOT EXISTS idx_catalog_visual_entity ON catalog_visual_evidence(catalog_entity_id);
        CREATE TABLE IF NOT EXISTS visual_evidence (
            id INTEGER PRIMARY KEY,
            catch_entity_id INTEGER NOT NULL REFERENCES catch_entities(id) ON DELETE CASCADE,
            evidence_type TEXT NOT NULL,
            evidence_key TEXT,
            evidence_hash TEXT,
            evidence_json TEXT,
            locale TEXT,
            verification_status TEXT NOT NULL DEFAULT 'inferred'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            effective_at TEXT,
            UNIQUE (catch_entity_id, evidence_type, evidence_key, evidence_hash)
        );
        CREATE TABLE IF NOT EXISTS catalog_conflicts (
            id INTEGER PRIMARY KEY,
            catch_entity_id INTEGER REFERENCES catch_entities(id) ON DELETE SET NULL,
            canonical_id TEXT NOT NULL,
            field_name TEXT NOT NULL,
            existing_value TEXT,
            incoming_value TEXT,
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            source_record_key TEXT,
            detected_at TEXT NOT NULL,
            resolution TEXT NOT NULL DEFAULT 'unresolved'
                CHECK (resolution IN ('unresolved', 'accepted_existing', 'accepted_incoming', 'merged'))
        );
        CREATE INDEX IF NOT EXISTS idx_visual_evidence_entity ON visual_evidence(catch_entity_id);
        CREATE INDEX IF NOT EXISTS idx_catalog_conflicts_entity ON catalog_conflicts(canonical_id, field_name);
        CREATE TABLE IF NOT EXISTS catch_panel_events (
            id INTEGER PRIMARY KEY,
            session_id INTEGER REFERENCES fishing_sessions(id) ON DELETE CASCADE,
            frame_id TEXT NOT NULL,
            captured_at TEXT NOT NULL,
            roi_json TEXT NOT NULL,
            display_name TEXT,
            normalized_name TEXT,
            canonical_id TEXT,
            category TEXT,
            icon_key TEXT,
            icon_hash TEXT,
            color TEXT,
            confidence REAL NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
            observation_status TEXT NOT NULL CHECK (observation_status IN ('recognized', 'unreadable_panel', 'low_confidence', 'catalog_mismatch', 'not_observed')),
            catalog_status TEXT,
            diagnostics TEXT,
            catch_count INTEGER,
            stamina_before REAL,
            stamina_after REAL,
            food_item TEXT,
            food_count REAL,
            habitat TEXT,
            ownership TEXT NOT NULL DEFAULT 'unknown',
            ownership_evidence TEXT,
            raw_observation_json TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_catch_panel_events_session ON catch_panel_events(session_id, captured_at, id);
        """
    )
    # Bounded web-source import ledgers.  These tables intentionally live in
    # the idempotent extension block so existing v3 databases remain readable
    # and migration retries do not require a destructive rebuild.
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS source_snapshots (
            id INTEGER PRIMARY KEY,
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            source_url TEXT NOT NULL,
            page_identity TEXT NOT NULL,
            retrieved_at TEXT NOT NULL,
            snapshot_json TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            parser_version TEXT NOT NULL,
            verification_status TEXT NOT NULL DEFAULT 'observed'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            http_status INTEGER,
            content_type TEXT,
            robots_allowed INTEGER NOT NULL DEFAULT 1 CHECK (robots_allowed IN (0, 1)),
            UNIQUE (source_url, sha256, parser_version)
        );
        CREATE INDEX IF NOT EXISTS idx_source_snapshots_url ON source_snapshots(source_url, retrieved_at);
        CREATE TABLE IF NOT EXISTS inaccessible_sources (
            id INTEGER PRIMARY KEY,
            source_url TEXT NOT NULL,
            source_reference_id INTEGER REFERENCES source_references(id) ON DELETE SET NULL,
            attempted_at TEXT NOT NULL,
            http_status INTEGER,
            reason TEXT NOT NULL,
            retry_after TEXT,
            robots_allowed INTEGER,
            details_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_inaccessible_sources_url ON inaccessible_sources(source_url, attempted_at);
        CREATE TABLE IF NOT EXISTS catalog_field_provenance (
            id INTEGER PRIMARY KEY,
            entity_type TEXT NOT NULL,
            entity_id INTEGER NOT NULL,
            field_name TEXT NOT NULL,
            value_json TEXT,
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            source_url TEXT NOT NULL,
            source_record_key TEXT,
            verification_status TEXT NOT NULL DEFAULT 'observed'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            recorded_at TEXT NOT NULL,
            UNIQUE (entity_type, entity_id, field_name, source_snapshot_id, source_url)
        );
        CREATE INDEX IF NOT EXISTS idx_field_provenance_entity ON catalog_field_provenance(entity_type, entity_id, field_name);
        """
    )
    # Normalized region/availability projections are separate from the legacy
    # free-text fields on catalog_entities.  This keeps source facts intact
    # while allowing the activity overlay to query a stable zone code and
    # carry season/weather/time constraints without guessing.
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS catalog_zones (
            zone_code TEXT PRIMARY KEY,
            zone_name_vi TEXT NOT NULL,
            parent_zone_code TEXT REFERENCES catalog_zones(zone_code) ON DELETE SET NULL,
            zone_kind TEXT NOT NULL,
            seasonal INTEGER NOT NULL DEFAULT 0 CHECK (seasonal IN (0, 1)),
            exclusive INTEGER NOT NULL DEFAULT 0 CHECK (exclusive IN (0, 1)),
            season TEXT,
            weather TEXT,
            time_reference TEXT,
            active_from TEXT,
            active_to TEXT,
            verification_status TEXT NOT NULL DEFAULT 'community'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            source_url TEXT,
            source_record_key TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_catalog_zones_parent ON catalog_zones(parent_zone_code, zone_code);
        CREATE INDEX IF NOT EXISTS idx_catalog_zones_seasonal ON catalog_zones(seasonal, active_from, active_to);

        CREATE TABLE IF NOT EXISTS catalog_entity_availability (
            id INTEGER PRIMARY KEY,
            catalog_entity_id INTEGER NOT NULL REFERENCES catalog_entities(id) ON DELETE CASCADE,
            zone_code TEXT NOT NULL REFERENCES catalog_zones(zone_code) ON DELETE CASCADE,
            availability_scope TEXT NOT NULL CHECK (availability_scope IN ('global', 'region', 'zone', 'seasonal_zone')),
            exclusive INTEGER NOT NULL DEFAULT 0 CHECK (exclusive IN (0, 1)),
            season TEXT,
            weather TEXT,
            time_reference TEXT,
            verification_status TEXT NOT NULL DEFAULT 'community'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            source_url TEXT NOT NULL,
            source_record_key TEXT,
            notes TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (catalog_entity_id, zone_code, source_snapshot_id, source_record_key)
        );
        CREATE INDEX IF NOT EXISTS idx_catalog_availability_entity ON catalog_entity_availability(catalog_entity_id, zone_code);
        CREATE INDEX IF NOT EXISTS idx_catalog_availability_zone ON catalog_entity_availability(zone_code, exclusive, availability_scope);

        CREATE TABLE IF NOT EXISTS catalog_quality_tiers (
            quality_key TEXT PRIMARY KEY,
            display_label_vi TEXT NOT NULL UNIQUE,
            base_rarity TEXT NOT NULL,
            variant_key TEXT,
            exclusive_state INTEGER CHECK (exclusive_state IN (0, 1)),
            sort_order INTEGER NOT NULL,
            verification_status TEXT NOT NULL DEFAULT 'inferred'
                CHECK (verification_status IN ('observed', 'verified', 'community', 'inferred', 'conflict', 'stale')),
            notes TEXT NOT NULL
        );
        INSERT OR IGNORE INTO catalog_quality_tiers
            (quality_key, display_label_vi, base_rarity, variant_key, exclusive_state, sort_order, notes)
        VALUES
            ('gold_radiant_exclusive', 'Vàng rực rỡ độc quyền', 'q-gold', 'radiant', 1, 10,
             'Display tier; assign only with explicit radiant evidence and an exclusive availability record.'),
            ('gold_radiant', 'Vàng rực rỡ', 'q-gold', 'radiant', 0, 20,
             'Display tier; assign only with explicit radiant evidence and known non-exclusive scope.'),
            ('gold_exclusive', 'Vàng độc quyền', 'q-gold', NULL, 1, 30,
             'Derived from q-gold plus an exclusive availability record.'),
            ('gold', 'Vàng', 'q-gold', NULL, 0, 40,
             'Derived from q-gold without an exclusive availability record; not evidence of every possible zone.'),
            ('purple', 'Tím', 'q-purple', NULL, NULL, 50,
             'Base catalog tier.'),
            ('grey', 'Xám', 'q-grey', NULL, NULL, 60,
             'Base catalog tier.');
        CREATE INDEX IF NOT EXISTS idx_catalog_quality_tiers_order ON catalog_quality_tiers(sort_order);
        """
    )
    # Conflict rows created by older imports did not retain both source URLs.
    # Add nullable columns without changing the historical schema version.
    conflict_columns = columns("catalog_conflicts")
    for name, declaration in (("existing_source_url", "TEXT"), ("incoming_source_url", "TEXT"),
                              ("resolution_reason", "TEXT")):
        if name not in conflict_columns:
            connection.execute(f"ALTER TABLE catalog_conflicts ADD COLUMN {name} {declaration}")
    # Optional terms and source IDs were added as nullable, idempotent v3
    # extensions. Existing catalogs keep their original values and session IDs.
    term_columns = {
        "game_item_id": "INTEGER", "quality_label": "TEXT", "tier_color": "TEXT",
        "item_color": "TEXT", "shadow_size": "TEXT", "acquisition_place": "TEXT",
        "appearance_place": "TEXT",
    }
    for table in ("catalog_entities", "catch_entities"):
        existing = columns(table)
        for name, declaration in term_columns.items():
            if name not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
    # The panel ledger is created in the extension script above, so its
    # nullable habitat column must be added after that script for old DBs.
    if "habitat" not in columns("catch_panel_events"):
        connection.execute("ALTER TABLE catch_panel_events ADD COLUMN habitat TEXT")
    panel_columns = columns("catch_panel_events")
    if "ownership" not in panel_columns:
        connection.execute("ALTER TABLE catch_panel_events ADD COLUMN ownership TEXT NOT NULL DEFAULT 'unknown'")
    if "ownership_evidence" not in panel_columns:
        connection.execute("ALTER TABLE catch_panel_events ADD COLUMN ownership_evidence TEXT")
    # User-owned state is deliberately isolated from catalog/provenance tables.
    # It can be reset or imported without changing any source fact.
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS user_state_meta (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            schema_version INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_collection (
            item_id TEXT PRIMARY KEY,
            quantity REAL NOT NULL CHECK (quantity >= 0),
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_inventory (
            item_id TEXT PRIMARY KEY,
            quantity REAL NOT NULL CHECK (quantity >= 0),
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS planner_state (
            plan_id TEXT PRIMARY KEY,
            planner_type TEXT NOT NULL CHECK (planner_type IN ('crops', 'flowers', 'recipes')),
            title TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'done')),
            updated_at TEXT NOT NULL
        );
        INSERT OR IGNORE INTO user_state_meta(id, schema_version, updated_at)
            VALUES (1, 1, datetime('now'));
        CREATE INDEX IF NOT EXISTS idx_planner_state_type ON planner_state(planner_type, updated_at);

        CREATE TABLE IF NOT EXISTS catalog_flower_breeding (
            id INTEGER PRIMARY KEY,
            breeding_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE CASCADE,
            species_key TEXT NOT NULL,
            species_name_vi TEXT NOT NULL,
            parent_a_name_vi TEXT NOT NULL,
            parent_b_name_vi TEXT NOT NULL,
            child_name_vi TEXT NOT NULL,
            parent_a_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE SET NULL,
            parent_b_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE SET NULL,
            child_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE SET NULL,
            child_rarity TEXT,
            source_url TEXT NOT NULL,
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (species_key, parent_a_name_vi, parent_b_name_vi, child_name_vi)
        );
        CREATE INDEX IF NOT EXISTS idx_flower_breeding_child ON catalog_flower_breeding(child_entity_id, species_key);

        CREATE TABLE IF NOT EXISTS catalog_flower_hair_dyes (
            id INTEGER PRIMARY KEY,
            dye_color_vi TEXT NOT NULL,
            dye_hex TEXT,
            shades_json TEXT NOT NULL,
            flower_color_a_vi TEXT NOT NULL,
            flower_color_b_vi TEXT NOT NULL,
            source_url TEXT NOT NULL,
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (dye_color_vi, flower_color_a_vi, flower_color_b_vi)
        );
        CREATE INDEX IF NOT EXISTS idx_flower_hair_dyes_color ON catalog_flower_hair_dyes(dye_color_vi);

        CREATE TABLE IF NOT EXISTS catalog_tree_drops (
            id INTEGER PRIMARY KEY,
            tree_entity_id INTEGER NOT NULL REFERENCES catalog_entities(id) ON DELETE CASCADE,
            drop_kind TEXT NOT NULL CHECK (drop_kind IN ('fruit', 'wood', 'sap', 'forage', 'craft_card')),
            drop_name_vi TEXT NOT NULL,
            drop_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE SET NULL,
            source_url TEXT NOT NULL,
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (tree_entity_id, drop_kind, drop_name_vi)
        );
        CREATE INDEX IF NOT EXISTS idx_tree_drops_tree ON catalog_tree_drops(tree_entity_id, drop_kind);

        CREATE TABLE IF NOT EXISTS catalog_furniture_sets (
            set_slug TEXT PRIMARY KEY,
            name_vi TEXT NOT NULL,
            name_en TEXT,
            piece_count INTEGER,
            source_url TEXT NOT NULL,
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS catalog_market_references (
            id INTEGER PRIMARY KEY,
            market_kind TEXT NOT NULL CHECK (market_kind IN ('greenmarket', 'glenns_goods')),
            item_slug TEXT NOT NULL,
            item_name_vi TEXT NOT NULL,
            catalog_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE SET NULL,
            category TEXT,
            reference_price REAL,
            currency TEXT,
            source_url TEXT NOT NULL,
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL,
            UNIQUE (market_kind, item_slug)
        );
        CREATE INDEX IF NOT EXISTS idx_market_refs_kind ON catalog_market_references(market_kind, category);

        CREATE TABLE IF NOT EXISTS catalog_crafting_recipes (
            id INTEGER PRIMARY KEY,
            diy_game_item_id INTEGER UNIQUE,
            output_game_item_id INTEGER,
            output_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE SET NULL,
            output_canonical_id TEXT,
            output_name_vi TEXT NOT NULL,
            output_name_en TEXT,
            category TEXT,
            rarity TEXT,
            sell_value REAL,
            source_url TEXT NOT NULL,
            source_snapshot_id INTEGER REFERENCES source_snapshots(id) ON DELETE SET NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_crafting_recipes_output ON catalog_crafting_recipes(output_entity_id, output_game_item_id);

        CREATE TABLE IF NOT EXISTS catalog_crafting_ingredients (
            crafting_recipe_id INTEGER NOT NULL REFERENCES catalog_crafting_recipes(id) ON DELETE CASCADE,
            material_game_item_id INTEGER NOT NULL,
            material_entity_id INTEGER REFERENCES catalog_entities(id) ON DELETE SET NULL,
            material_canonical_id TEXT,
            material_name_vi TEXT NOT NULL,
            material_name_en TEXT,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            PRIMARY KEY (crafting_recipe_id, material_game_item_id)
        );
        CREATE INDEX IF NOT EXISTS idx_crafting_ing_mat ON catalog_crafting_ingredients(material_entity_id, material_game_item_id);

        CREATE TABLE IF NOT EXISTS entity_i18n (
            entity_id INTEGER NOT NULL REFERENCES catalog_entities(id) ON DELETE CASCADE,
            lang TEXT NOT NULL,
            name TEXT NOT NULL,
            aliases TEXT,
            source_url TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            PRIMARY KEY (entity_id, lang)
        );
        CREATE INDEX IF NOT EXISTS idx_entity_i18n_lang ON entity_i18n(lang, name);
        """
    )
    connection.commit()
