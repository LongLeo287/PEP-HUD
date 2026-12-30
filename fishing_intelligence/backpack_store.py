# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Per-UID SQLite persistence for read-only backpack inventory snapshots.

Stored strictly inside ``./data/backpack-inventory.sqlite3`` (never mutates
the packaged ``catalog.sqlite3``). Supports atomic per-tab updates so scanning
one tab (e.g. Creatures) preserves the other two tabs for that UID and never
touches any other UID's inventory.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any, Mapping, Sequence
from uuid import uuid4

from .app_paths import resolve_data_dir

BACKPACK_DB_NAME = "backpack-inventory.sqlite3"
BACKPACK_TABS: tuple[str, ...] = ("consumables", "farming_materials", "creatures")

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS backpack_scans (
    scan_id TEXT PRIMARY KEY,
    uid TEXT NOT NULL,
    tab TEXT NOT NULL,
    scanned_at TEXT NOT NULL,
    page_count INTEGER NOT NULL DEFAULT 1,
    total_slots INTEGER NOT NULL DEFAULT 0,
    matched_slots INTEGER NOT NULL DEFAULT 0,
    needs_review_slots INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_backpack_scans_uid_tab
    ON backpack_scans(uid, tab, scanned_at DESC);

CREATE TABLE IF NOT EXISTS backpack_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT NOT NULL,
    tab TEXT NOT NULL,
    slot_index INTEGER NOT NULL DEFAULT 0,
    canonical_id TEXT,
    display_name TEXT,
    quantity INTEGER NOT NULL DEFAULT 1,
    badge_stars INTEGER NOT NULL DEFAULT 0,
    disc_tier TEXT,
    confidence REAL NOT NULL DEFAULT 0.0,
    needs_review INTEGER NOT NULL DEFAULT 0,
    top_candidates_json TEXT,
    scan_id TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_backpack_items_uid_tab
    ON backpack_items(uid, tab);

CREATE INDEX IF NOT EXISTS idx_backpack_items_uid_cid
    ON backpack_items(uid, canonical_id);
"""


def default_backpack_store_path(*, data_dir: str | Path | None = None) -> Path:
    """Return ``<data_dir>/backpack-inventory.sqlite3`` isolated from the catalog."""
    base = Path(data_dir) if data_dir is not None else resolve_data_dir(create=True)
    return base / BACKPACK_DB_NAME


def _utcnow_iso(dt: datetime | None = None) -> str:
    stamp = dt if dt is not None else datetime.now(timezone.utc)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc).isoformat()


def _normalize_uid(uid: str) -> str:
    cleaned = str(uid or "").strip()
    if not cleaned:
        raise ValueError("uid must be a non-empty string")
    return cleaned


def _normalize_tab(tab: str) -> str:
    cleaned = str(tab or "").strip().casefold()
    if cleaned not in BACKPACK_TABS:
        raise ValueError(f"unsupported backpack tab: {tab!r}; expected one of {BACKPACK_TABS}")
    return cleaned


@dataclass(frozen=True, slots=True)
class StoredBackpackItem:
    """One persisted item slot/stack inside a UID's backpack tab."""

    uid: str
    tab: str
    slot_index: int
    canonical_id: str | None
    display_name: str | None
    quantity: int
    badge_stars: int
    disc_tier: str | None
    confidence: float
    needs_review: bool
    scan_id: str
    updated_at: str
    top_candidates: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class BackpackScanRecord:
    """Audit metadata for one completed tab scan saved to SQLite."""

    scan_id: str
    uid: str
    tab: str
    scanned_at: str
    page_count: int
    total_slots: int
    matched_slots: int
    needs_review_slots: int
    summary: Mapping[str, Any]


class BackpackStore:
    """Per-UID SQLite store with atomic per-tab snapshot updates."""

    def __init__(self, path: str | os.PathLike[str] | None = None, *, read_only: bool = False) -> None:
        self.read_only = bool(read_only)
        if path == ":memory:":
            self.path: Path | str = ":memory:"
            self.connection = sqlite3.connect(":memory:")
        else:
            resolved = Path(path) if path is not None else default_backpack_store_path()
            self.path = resolved
            if not self.read_only:
                resolved.parent.mkdir(parents=True, exist_ok=True)
                self.connection = sqlite3.connect(str(resolved))
            else:
                uri = f"file:{resolved.as_posix()}?mode=ro"
                self.connection = sqlite3.connect(uri, uri=True)
        self.connection.row_factory = sqlite3.Row
        if not self.read_only:
            self.connection.execute("PRAGMA journal_mode=WAL")
            self.connection.execute("PRAGMA synchronous=NORMAL")
            self.connection.executescript(_SCHEMA_SQL)
            self.connection.commit()

    def close(self) -> None:
        try:
            self.connection.close()
        except Exception:
            pass

    def __enter__(self) -> "BackpackStore":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def save_tab_snapshot(
        self,
        uid: str,
        tab: str,
        items: Sequence[Mapping[str, Any] | Any],
        *,
        page_count: int = 1,
        scanned_at: datetime | None = None,
        summary: Mapping[str, Any] | None = None,
    ) -> BackpackScanRecord:
        """Atomically replace stored items for ``(uid, tab)`` without touching other tabs or UIDs."""
        if self.read_only:
            raise sqlite3.OperationalError("BackpackStore is open read-only")
        norm_uid = _normalize_uid(uid)
        norm_tab = _normalize_tab(tab)
        stamp = _utcnow_iso(scanned_at)
        scan_id = f"bp-{uuid4().hex[:12]}"

        rows_to_insert: list[tuple[Any, ...]] = []
        matched_slots = 0
        needs_review_slots = 0

        for idx, raw in enumerate(items):
            if isinstance(raw, Mapping):
                cid = raw.get("canonical_id")
                dname = raw.get("display_name")
                qty = max(1, int(raw.get("quantity") or 1))
                stars = max(0, min(3, int(raw.get("badge_stars") or 0)))
                disc_tier = raw.get("disc_tier")
                conf = float(raw.get("confidence") or 0.0)
                needs_rev = bool(raw.get("needs_review", cid is None))
                top_cands = raw.get("top_candidates") or ()
            else:
                cid = getattr(raw, "canonical_id", None)
                dname = getattr(raw, "display_name", None)
                qty = max(1, int(getattr(raw, "quantity", 1) or 1))
                stars = max(0, min(3, int(getattr(raw, "badge_stars", 0) or 0)))
                disc_tier = getattr(raw, "disc_tier", None)
                conf = float(getattr(raw, "confidence", 0.0) or 0.0)
                needs_rev = bool(getattr(raw, "needs_review", cid is None))
                top_cands = getattr(raw, "top_candidates", ()) or ()
            if needs_rev or not cid:
                needs_review_slots += 1
            else:
                matched_slots += 1
            cands_json = json.dumps(
                [[str(c[0]), round(float(c[1]), 4)] for c in list(top_cands)[:3]],
                ensure_ascii=False,
            )
            rows_to_insert.append((
                norm_uid,
                norm_tab,
                idx,
                str(cid) if cid else None,
                str(dname) if dname else None,
                qty,
                stars,
                str(disc_tier) if disc_tier else None,
                round(max(0.0, min(1.0, conf)), 4),
                1 if (needs_rev or not cid) else 0,
                cands_json,
                scan_id,
                stamp,
            ))

        summary_payload = dict(summary or {})
        with self.connection:
            self.connection.execute(
                "DELETE FROM backpack_items WHERE uid=? AND tab=?",
                (norm_uid, norm_tab),
            )
            if rows_to_insert:
                self.connection.executemany(
                    """INSERT INTO backpack_items (
                        uid, tab, slot_index, canonical_id, display_name, quantity,
                        badge_stars, disc_tier, confidence, needs_review,
                        top_candidates_json, scan_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    rows_to_insert,
                )
            self.connection.execute(
                """INSERT INTO backpack_scans (
                    scan_id, uid, tab, scanned_at, page_count, total_slots,
                    matched_slots, needs_review_slots, summary_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    scan_id,
                    norm_uid,
                    norm_tab,
                    stamp,
                    max(1, int(page_count)),
                    len(rows_to_insert),
                    matched_slots,
                    needs_review_slots,
                    json.dumps(summary_payload, ensure_ascii=False),
                ),
            )
        return BackpackScanRecord(
            scan_id=scan_id,
            uid=norm_uid,
            tab=norm_tab,
            scanned_at=stamp,
            page_count=max(1, int(page_count)),
            total_slots=len(rows_to_insert),
            matched_slots=matched_slots,
            needs_review_slots=needs_review_slots,
            summary=summary_payload,
        )

    def load_inventory(
        self,
        uid: str,
        *,
        tab: str | None = None,
        include_needs_review: bool = True,
    ) -> list[StoredBackpackItem]:
        """Return stored items for ``uid`` (all tabs or one specific tab)."""
        norm_uid = _normalize_uid(uid)
        clauses = ["uid=?"]
        params: list[Any] = [norm_uid]
        if tab is not None:
            clauses.append("tab=?")
            params.append(_normalize_tab(tab))
        if not include_needs_review:
            clauses.append("needs_review=0 AND canonical_id IS NOT NULL")
        rows = self.connection.execute(
            f"""SELECT uid, tab, slot_index, canonical_id, display_name, quantity,
                       badge_stars, disc_tier, confidence, needs_review,
                       top_candidates_json, scan_id, updated_at
                FROM backpack_items
                WHERE {' AND '.join(clauses)}
                ORDER BY tab, slot_index, id""",
            params,
        ).fetchall()
        out: list[StoredBackpackItem] = []
        for r in rows:
            cands: list[tuple[str, float]] = []
            if r["top_candidates_json"]:
                try:
                    parsed = json.loads(r["top_candidates_json"])
                    if isinstance(parsed, list):
                        cands = [(str(item[0]), float(item[1])) for item in parsed if isinstance(item, list) and len(item) == 2]
                except (ValueError, TypeError):
                    pass
            out.append(StoredBackpackItem(
                uid=str(r["uid"]),
                tab=str(r["tab"]),
                slot_index=int(r["slot_index"]),
                canonical_id=str(r["canonical_id"]) if r["canonical_id"] else None,
                display_name=str(r["display_name"]) if r["display_name"] else None,
                quantity=int(r["quantity"]),
                badge_stars=int(r["badge_stars"]),
                disc_tier=str(r["disc_tier"]) if r["disc_tier"] else None,
                confidence=float(r["confidence"]),
                needs_review=bool(r["needs_review"]),
                scan_id=str(r["scan_id"]),
                updated_at=str(r["updated_at"]),
                top_candidates=tuple(cands),
            ))
        return out

    def load_aggregated_quantities(self, uid: str, *, tab: str | None = None) -> dict[str, int]:
        """Aggregate verified (non-``needs_review``) item quantities by ``canonical_id``."""
        totals: dict[str, int] = {}
        for item in self.load_inventory(uid, tab=tab, include_needs_review=False):
            if item.canonical_id:
                totals[item.canonical_id] = totals.get(item.canonical_id, 0) + max(1, item.quantity)
        return totals

    def latest_tab_scans(self, uid: str) -> dict[str, BackpackScanRecord]:
        """Return the most recent scan record per tab for ``uid``."""
        norm_uid = _normalize_uid(uid)
        result: dict[str, BackpackScanRecord] = {}
        for tab in BACKPACK_TABS:
            row = self.connection.execute(
                """SELECT scan_id, uid, tab, scanned_at, page_count, total_slots,
                          matched_slots, needs_review_slots, summary_json
                   FROM backpack_scans
                   WHERE uid=? AND tab=?
                   ORDER BY scanned_at DESC, rowid DESC
                   LIMIT 1""",
                (norm_uid, tab),
            ).fetchone()
            if row is not None:
                try:
                    summary = json.loads(row["summary_json"]) if row["summary_json"] else {}
                except (ValueError, TypeError):
                    summary = {}
                result[tab] = BackpackScanRecord(
                    scan_id=str(row["scan_id"]),
                    uid=str(row["uid"]),
                    tab=str(row["tab"]),
                    scanned_at=str(row["scanned_at"]),
                    page_count=int(row["page_count"]),
                    total_slots=int(row["total_slots"]),
                    matched_slots=int(row["matched_slots"]),
                    needs_review_slots=int(row["needs_review_slots"]),
                    summary=summary if isinstance(summary, dict) else {},
                )
        return result

    def delete_uid_inventory(self, uid: str) -> int:
        """Delete all backpack items and scan logs for ``uid`` (leaves other UIDs untouched)."""
        if self.read_only:
            raise sqlite3.OperationalError("BackpackStore is open read-only")
        norm_uid = _normalize_uid(uid)
        with self.connection:
            cur = self.connection.execute("DELETE FROM backpack_items WHERE uid=?", (norm_uid,))
            self.connection.execute("DELETE FROM backpack_scans WHERE uid=?", (norm_uid,))
            return int(cur.rowcount)


__all__ = [
    "BACKPACK_DB_NAME",
    "BACKPACK_TABS",
    "BackpackScanRecord",
    "BackpackStore",
    "StoredBackpackItem",
    "default_backpack_store_path",
]
