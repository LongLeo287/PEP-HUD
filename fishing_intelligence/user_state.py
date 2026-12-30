# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Validated local user state, separate from catalog and provenance facts.

The store only writes the ``user_*`` and ``planner_state`` tables created by
the local migration.  It never updates a catalog row, source reference, or
provenance record.  Import/export is JSON-shaped so it is easy to back up and
inspect without granting a web client access to SQLite.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import sqlite3
from typing import Any, Mapping
from uuid import uuid4

from .app_paths import default_user_state_path


USER_STATE_SCHEMA_VERSION = 1
PLANNER_TYPES = frozenset({"crops", "flowers", "recipes"})
PLAN_STATUSES = frozenset({"draft", "active", "done"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _quantity(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite non-negative number")
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{field} must be a finite non-negative number")
    return number


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def validate_user_state(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize an import payload before opening a transaction."""
    if not isinstance(payload, Mapping):
        raise ValueError("user state must be an object")
    version = payload.get("version", USER_STATE_SCHEMA_VERSION)
    if version != USER_STATE_SCHEMA_VERSION:
        raise ValueError(f"unsupported user state version: {version!r}")

    def rows(name: str) -> list[dict[str, Any]]:
        value = payload.get(name, [])
        if not isinstance(value, list):
            raise ValueError(f"{name} must be a list")
        result: list[dict[str, Any]] = []
        for row in value:
            if not isinstance(row, Mapping):
                raise ValueError(f"{name} entries must be objects")
            result.append({"item_id": _text(row.get("item_id"), f"{name}.item_id"),
                           "quantity": _quantity(row.get("quantity"), f"{name}.quantity")})
        return result

    plans_value = payload.get("plans", [])
    if not isinstance(plans_value, list):
        raise ValueError("plans must be a list")
    plans: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in plans_value:
        if not isinstance(row, Mapping):
            raise ValueError("plans entries must be objects")
        plan_id = _text(row.get("plan_id"), "plans.plan_id")
        if plan_id in seen:
            raise ValueError(f"duplicate plan_id: {plan_id}")
        seen.add(plan_id)
        planner_type = _text(row.get("planner_type"), "plans.planner_type").casefold()
        if planner_type not in PLANNER_TYPES:
            raise ValueError("plans.planner_type must be crops, flowers, or recipes")
        title = _text(row.get("title"), "plans.title")
        status = _text(row.get("status", "draft"), "plans.status").casefold()
        if status not in PLAN_STATUSES:
            raise ValueError("plans.status must be draft, active, or done")
        body = row.get("payload", {})
        if not isinstance(body, Mapping):
            raise ValueError("plans.payload must be an object")
        plans.append({"plan_id": plan_id, "planner_type": planner_type, "title": title,
                      "payload": dict(body), "status": status})
    return {"version": USER_STATE_SCHEMA_VERSION, "collection": rows("collection"),
            "inventory": rows("inventory"), "plans": plans}


def _normalize_scope_uid(uid: str | None) -> str | None:
    if uid is None:
        return None
    clean = uid.strip() if isinstance(uid, str) else ""
    if not clean or clean.casefold() == "default":
        return None
    if not clean.isascii() or not clean.isdecimal() or not (1 <= len(clean) <= 32) or not clean.strip("0"):
        raise ValueError("uid must be 1-32 non-zero ASCII digits or None")
    return clean


class UserStateStore:
    """CRUD for local user state; source/catalog tables are not touched.

    When ``uid`` is ``None`` (or ``"default"``), operates on the original
    unscoped tables for full backward compatibility.  When ``uid`` is set to a
    detected/selected account UID, stores collection, inventory, and planner
    state in isolated per-UID tables without touching ``catalog.sqlite3``.
    """

    def __init__(self, database_or_connection: Any, *, uid: str | None = None):
        self.connection: sqlite3.Connection = getattr(database_or_connection, "connection", database_or_connection)
        if not isinstance(self.connection, sqlite3.Connection):
            raise TypeError("database_or_connection must expose a sqlite3 connection")
        self.uid: str | None = _normalize_scope_uid(uid)

    def for_uid(self, uid: str | None) -> "UserStateStore":
        """Return a scoped view sharing the same SQLite connection."""
        return UserStateStore(self.connection, uid=uid)

    def _has_uid_tables(self) -> bool:
        tables = {
            row[0]
            for row in self.connection.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name LIKE 'user_uid_%'"
            )
        }
        return {"user_uid_collection", "user_uid_inventory", "user_uid_planner_state"} <= tables

    def _ensure_uid_tables(self) -> None:
        if self._has_uid_tables():
            return
        with self.connection:
            self.connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS user_uid_collection (
                    uid TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    quantity REAL NOT NULL CHECK (quantity >= 0),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid, item_id)
                );
                CREATE TABLE IF NOT EXISTS user_uid_inventory (
                    uid TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    quantity REAL NOT NULL CHECK (quantity >= 0),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid, item_id)
                );
                CREATE TABLE IF NOT EXISTS user_uid_planner_state (
                    uid TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    planner_type TEXT NOT NULL CHECK (planner_type IN ('crops', 'flowers', 'recipes')),
                    title TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'done')),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (uid, plan_id)
                );
                CREATE INDEX IF NOT EXISTS idx_uid_planner_state ON user_uid_planner_state(uid, planner_type, updated_at);
                """
            )

    def list_uids(self) -> list[str]:
        if not self._has_uid_tables():
            return []
        rows = self.connection.execute(
            """SELECT uid FROM user_uid_collection
               UNION SELECT uid FROM user_uid_inventory
               UNION SELECT uid FROM user_uid_planner_state
               ORDER BY uid"""
        )
        return [str(row[0]) for row in rows]

    def migrate_default_to_uid(self, uid: str, *, clear_default: bool = False) -> dict[str, Any]:
        """Copy unscoped default rows into a UID scope without losing existing rows."""
        target_uid = _normalize_scope_uid(uid)
        if target_uid is None:
            raise ValueError("a concrete UID is required for migration")
        self._ensure_uid_tables()
        stamp = _now()
        with self.connection:
            for bucket in ("collection", "inventory"):
                src = "user_" + bucket
                dst = "user_uid_" + bucket
                self.connection.execute(
                    f"INSERT OR IGNORE INTO {dst}(uid, item_id, quantity, updated_at) "
                    f"SELECT ?, item_id, quantity, updated_at FROM {src}",
                    (target_uid,),
                )
            self.connection.execute(
                "INSERT OR IGNORE INTO user_uid_planner_state(uid, plan_id, planner_type, title, payload_json, status, updated_at) "
                "SELECT ?, plan_id, planner_type, title, payload_json, status, updated_at FROM planner_state",
                (target_uid,),
            )
            if clear_default:
                self.connection.execute("DELETE FROM user_collection")
                self.connection.execute("DELETE FROM user_inventory")
                self.connection.execute("DELETE FROM planner_state")
            self.connection.execute("UPDATE user_state_meta SET updated_at=? WHERE id=1", (stamp,))
        return self.for_uid(target_uid).snapshot()

    def snapshot(self) -> dict[str, Any]:
        if self.uid is not None:
            if not self._has_uid_tables():
                return {"version": USER_STATE_SCHEMA_VERSION, "uid": self.uid,
                        "collection": [], "inventory": [], "plans": []}

            def query_uid(table: str) -> list[dict[str, Any]]:
                return [dict(row) for row in self.connection.execute(
                    f"SELECT item_id, quantity FROM {table} WHERE uid=? ORDER BY item_id", (self.uid,))]

            plans = []
            for row in self.connection.execute(
                "SELECT plan_id, planner_type, title, payload_json, status FROM user_uid_planner_state "
                "WHERE uid=? ORDER BY plan_id", (self.uid,),
            ):
                plans.append({"plan_id": row["plan_id"], "planner_type": row["planner_type"],
                              "title": row["title"], "payload": json.loads(row["payload_json"]),
                              "status": row["status"]})
            return {"version": USER_STATE_SCHEMA_VERSION, "uid": self.uid,
                    "collection": query_uid("user_uid_collection"),
                    "inventory": query_uid("user_uid_inventory"), "plans": plans}

        def query(table: str) -> list[dict[str, Any]]:
            return [dict(row) for row in self.connection.execute(
                f"SELECT item_id, quantity FROM {table} ORDER BY item_id")]
        plans = []
        for row in self.connection.execute(
            "SELECT plan_id, planner_type, title, payload_json, status FROM planner_state ORDER BY plan_id"):
            plans.append({"plan_id": row["plan_id"], "planner_type": row["planner_type"],
                          "title": row["title"], "payload": json.loads(row["payload_json"]),
                          "status": row["status"]})
        return {"version": USER_STATE_SCHEMA_VERSION, "collection": query("user_collection"),
                "inventory": query("user_inventory"), "plans": plans}

    def set_quantity(self, bucket: str, item_id: str, quantity: Any) -> None:
        if bucket not in {"collection", "inventory"}:
            raise ValueError("bucket must be collection or inventory")
        item_id = _text(item_id, "item_id")
        quantity = _quantity(quantity, "quantity")
        if self.uid is not None:
            self._ensure_uid_tables()
            table = "user_uid_" + bucket
            with self.connection:
                self.connection.execute(
                    f"INSERT INTO {table}(uid, item_id, quantity, updated_at) VALUES (?, ?, ?, ?) "
                    f"ON CONFLICT(uid, item_id) DO UPDATE SET quantity=excluded.quantity, updated_at=excluded.updated_at",
                    (self.uid, item_id, quantity, _now()),
                )
            return
        table = "user_" + bucket
        with self.connection:
            self.connection.execute(
                f"INSERT INTO {table}(item_id, quantity, updated_at) VALUES (?, ?, ?) "
                f"ON CONFLICT(item_id) DO UPDATE SET quantity=excluded.quantity, updated_at=excluded.updated_at",
                (item_id, quantity, _now()),
            )

    def save_plan(self, *, plan_id: str | None = None, planner_type: str, title: str,
                  payload: Mapping[str, Any], status: str = "draft") -> str:
        plan_id = plan_id or uuid4().hex
        normalized = validate_user_state({"plans": [{"plan_id": plan_id, "planner_type": planner_type,
                                                       "title": title, "payload": payload, "status": status}]})["plans"][0]
        if self.uid is not None:
            self._ensure_uid_tables()
            with self.connection:
                self.connection.execute(
                    """INSERT INTO user_uid_planner_state(uid, plan_id, planner_type, title, payload_json, status, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(uid, plan_id) DO UPDATE SET planner_type=excluded.planner_type,
                       title=excluded.title, payload_json=excluded.payload_json, status=excluded.status,
                       updated_at=excluded.updated_at""",
                    (self.uid, normalized["plan_id"], normalized["planner_type"], normalized["title"],
                     _json(normalized["payload"]), normalized["status"], _now()),
                )
            return plan_id
        with self.connection:
            self.connection.execute(
                """INSERT INTO planner_state(plan_id, planner_type, title, payload_json, status, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(plan_id) DO UPDATE SET planner_type=excluded.planner_type,
                   title=excluded.title, payload_json=excluded.payload_json, status=excluded.status,
                   updated_at=excluded.updated_at""",
                (normalized["plan_id"], normalized["planner_type"], normalized["title"],
                 _json(normalized["payload"]), normalized["status"], _now()),
            )
        return plan_id

    def reset(self) -> None:
        """Reset only user-owned tables for this scope; source/catalog data remains intact."""
        if self.uid is not None:
            if not self._has_uid_tables():
                return
            with self.connection:
                self.connection.execute("DELETE FROM user_uid_collection WHERE uid=?", (self.uid,))
                self.connection.execute("DELETE FROM user_uid_inventory WHERE uid=?", (self.uid,))
                self.connection.execute("DELETE FROM user_uid_planner_state WHERE uid=?", (self.uid,))
                self.connection.execute("UPDATE user_state_meta SET updated_at=? WHERE id=1", (_now(),))
            return
        with self.connection:
            self.connection.execute("DELETE FROM user_collection")
            self.connection.execute("DELETE FROM user_inventory")
            self.connection.execute("DELETE FROM planner_state")
            self.connection.execute("UPDATE user_state_meta SET updated_at=? WHERE id=1", (_now(),))

    def import_state(self, payload: Mapping[str, Any], *, replace: bool = True) -> dict[str, Any]:
        normalized = validate_user_state(payload)
        if self.uid is not None:
            self._ensure_uid_tables()
            with self.connection:
                if replace:
                    self.connection.execute("DELETE FROM user_uid_collection WHERE uid=?", (self.uid,))
                    self.connection.execute("DELETE FROM user_uid_inventory WHERE uid=?", (self.uid,))
                    self.connection.execute("DELETE FROM user_uid_planner_state WHERE uid=?", (self.uid,))
                stamp = _now()
                for bucket in ("collection", "inventory"):
                    table = "user_uid_" + bucket
                    for row in normalized[bucket]:
                        self.connection.execute(
                            f"INSERT INTO {table}(uid, item_id, quantity, updated_at) VALUES (?, ?, ?, ?) "
                            f"ON CONFLICT(uid, item_id) DO UPDATE SET quantity=excluded.quantity, updated_at=excluded.updated_at",
                            (self.uid, row["item_id"], row["quantity"], stamp),
                        )
                for row in normalized["plans"]:
                    self.connection.execute(
                        "INSERT INTO user_uid_planner_state(uid, plan_id, planner_type, title, payload_json, status, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(uid, plan_id) DO UPDATE SET planner_type=excluded.planner_type, "
                        "title=excluded.title, payload_json=excluded.payload_json, status=excluded.status, "
                        "updated_at=excluded.updated_at",
                        (self.uid, row["plan_id"], row["planner_type"], row["title"],
                         _json(row["payload"]), row["status"], stamp),
                    )
                self.connection.execute("UPDATE user_state_meta SET schema_version=?, updated_at=? WHERE id=1",
                                       (USER_STATE_SCHEMA_VERSION, stamp))
            return self.snapshot()
        with self.connection:
            if replace:
                self.connection.execute("DELETE FROM user_collection")
                self.connection.execute("DELETE FROM user_inventory")
                self.connection.execute("DELETE FROM planner_state")
            stamp = _now()
            for bucket in ("collection", "inventory"):
                table = "user_" + bucket
                for row in normalized[bucket]:
                    self.connection.execute(
                        f"INSERT INTO {table}(item_id, quantity, updated_at) VALUES (?, ?, ?) "
                        f"ON CONFLICT(item_id) DO UPDATE SET quantity=excluded.quantity, updated_at=excluded.updated_at",
                        (row["item_id"], row["quantity"], stamp),
                    )
            for row in normalized["plans"]:
                self.connection.execute(
                    "INSERT INTO planner_state(plan_id, planner_type, title, payload_json, status, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (row["plan_id"], row["planner_type"], row["title"], _json(row["payload"]), row["status"], stamp),
                )
            self.connection.execute("UPDATE user_state_meta SET schema_version=?, updated_at=? WHERE id=1",
                                   (USER_STATE_SCHEMA_VERSION, stamp))
        return self.snapshot()

    def export_json(self) -> str:
        return json.dumps(self.snapshot(), ensure_ascii=False, sort_keys=True, indent=2)


__all__ = ["USER_STATE_SCHEMA_VERSION", "UserStateStore", "default_user_state_path", "validate_user_state"]
