# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Offline catalog import and validation CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .database import BUNDLED_CATALOG, LocalDatabase
from .catalog_tiers import import_tier_facts, reconcile_snapshot_tiers
from .catalog_sync import sync_runtime_catalog
from .importer import CatalogImporter, validate_catalog
from .web_importer import BoundedFetcher, WebCatalogImporter


def main(argv=None) -> int:
    # Vietnamese labels are part of the canonical payload; do not let a
    # Windows cp1252 console turn a successful import into a post-import error.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Import and validate an owner-provided Petit Planet catalog")
    parser.add_argument("--database", help="custom SQLite path; read queries default to the packaged catalog")
    parser.add_argument("--migrate", action="store_true", help="apply local schema extensions without importing data")
    parser.add_argument("--sync-runtime-catalog", action="store_true",
                        help="upsert the bundled catalog into a writable runtime database")
    parser.add_argument("--catalog-source", type=Path, default=BUNDLED_CATALOG,
                        help="catalog SQLite source for --sync-runtime-catalog")
    parser.add_argument("--no-backup", action="store_true",
                        help="do not create the recoverable runtime backup before syncing")
    parser.add_argument("--input", help="local JSON/CSV/TSV owner export")
    parser.add_argument("--format", choices=("json", "csv", "tsv"), help="input format override")
    parser.add_argument("--source-title", default="owner catalog export")
    parser.add_argument("--category", default=None, help="catch category; non-catch categories remain domain-neutral")
    parser.add_argument("--entity-kind", default=None, help="extensible entity kind, e.g. shore_creature")
    parser.add_argument("--domain", default=None, help="filter a domain-neutral catalog query")
    parser.add_argument("--query", default=None, help="canonical name or alias substring to query")
    parser.add_argument("--normalized", action="store_true", help="include read-only normalized creature facts")
    parser.add_argument("--limit", type=int, default=None, help="maximum query rows")
    parser.add_argument("--include-inactive", action="store_true", help="include inactive domain-neutral rows")
    parser.add_argument("--gap", action="append", default=[], metavar="DOMAIN=REASON",
                        help="record an explicit not-supplied/partial domain gap")
    parser.add_argument("--validate", action="store_true", help="print completeness after import or on an existing DB")
    parser.add_argument("--web-import", action="store_true",
                        help="fetch the two owner-authorized web sources through the bounded importer")
    parser.add_argument("--reconcile-tiers", action="store_true",
                        help="import explicit quality fields from existing, hash-checked Gameta snapshots")
    parser.add_argument("--tier-facts", type=Path, help="import a reviewed local community tier facts file")
    parser.add_argument("--no-gameta", action="store_true", help="skip Gameta Vietnamese wiki")
    parser.add_argument("--no-starsea", action="store_true", help="skip StarSeaTools flowers and linked JSON")
    parser.add_argument("--max-pages", type=int, default=5000, help="maximum linked pages per web import")
    parser.add_argument("--delay-seconds", type=float, default=0.15, help="minimum delay between source requests")
    args = parser.parse_args(argv)
    if args.limit is not None and args.limit < 0:
        parser.error("--limit must be non-negative")
    if args.max_pages <= 0:
        parser.error("--max-pages must be positive")
    if args.delay_seconds < 0:
        parser.error("--delay-seconds must be non-negative")
    writes = (args.migrate or args.input or args.web_import or args.reconcile_tiers or args.tier_facts
              or args.gap or args.sync_runtime_catalog)
    if writes and not args.database:
        parser.error("catalog imports and updates require a writable --database path")
    if args.sync_runtime_catalog and args.database == ":memory:":
        parser.error("--sync-runtime-catalog requires a file-backed --database")
    runtime_sync = None
    if args.sync_runtime_catalog:
        runtime_sync = sync_runtime_catalog(
            args.database, args.catalog_source, backup=not args.no_backup,
        )
    database = (LocalDatabase(args.database) if writes or args.database == ":memory:"
                else LocalDatabase.open_catalog(args.database))
    with database:
        output = {}
        if runtime_sync is not None:
            output["runtime_sync"] = runtime_sync
        if args.web_import:
            output["web_import"] = WebCatalogImporter(database, fetcher=BoundedFetcher(delay_seconds=args.delay_seconds)).import_all(
                include_gameta=not args.no_gameta, include_starsea=not args.no_starsea,
                max_pages=args.max_pages,
            ).as_dict()
        if args.input:
            report = CatalogImporter(database).import_payload(
                args.input, format=args.format, source_title=args.source_title,
                default_category=args.category, default_entity_kind=args.entity_kind,
            )
            output["import"] = report.as_dict()
        if args.reconcile_tiers or args.web_import:
            output["tier_updates"] = reconcile_snapshot_tiers(database)
        if args.tier_facts:
            output["tier_fact_records"] = import_tier_facts(database, json.loads(args.tier_facts.read_text(encoding="utf-8")))
        for gap in args.gap:
            if "=" not in gap:
                parser.error("--gap must be DOMAIN=REASON")
            domain, reason = gap.split("=", 1)
            database.mark_catalog_gap(domain, reason)
        if args.query or args.domain or args.entity_kind or args.category or args.normalized:
            output["query"] = database.catalog_entities(
                domain=args.domain, entity_kind=args.entity_kind, category=args.category,
                active_only=not args.include_inactive, query=args.query, limit=args.limit, normalized=args.normalized,
            )
        output["inventory"] = database.catalog_inventory()
        output["gaps"] = database.catalog_gaps()
        if args.validate or not args.input:
            output["validation"] = validate_catalog(database).as_dict()
        print(json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
