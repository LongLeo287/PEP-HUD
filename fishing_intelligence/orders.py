# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure-data backend and atomic portable persistence for PEP HUD Orders (Don hang).

This module deliberately has zero UI, Tkinter, or Win32 dependencies. It models
local customer farming orders across the three Petit Planet fauna categories
(``fish``, ``shore_creature``, ``bug``), enforces the strict no-carryover and
manual-next lifecycle, provides idempotent Event Ledger ingestion, masks
sensitive customer identifiers in Streamer Mode, and persists atomically under
the portable runtime ``data_dir`` with ``.bak`` recovery and a schema version
guard.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone, tzinfo
from enum import Enum
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Callable, Final, Iterable, Mapping
from uuid import uuid4


ORDERS_SCHEMA_VERSION: Final[int] = 1
ORDERS_FILE_NAME: Final[str] = "orders.json"

FAUNA_CATEGORY_KEYS: Final[tuple[str, ...]] = ("fish", "shore_creature", "bug")
FAUNA_CATEGORIES: Final[frozenset[str]] = frozenset(FAUNA_CATEGORY_KEYS)

MIN_TARGET_COUNT: Final[int] = 1
QUICK_TARGET_MIN: Final[int] = 10
QUICK_TARGET_MAX: Final[int] = 1000
QUICK_TARGET_PRESETS: Final[tuple[int, ...]] = (10, 25, 50, 100, 200, 300, 500, 1000)

DEFAULT_MAX_SEEN_EVENT_IDS: Final[int] = 10_000
DEFAULT_MAX_HISTORY_ITEMS: Final[int] = 1_000

_UNSET: Final[object] = object()
_ORDER_CODE_RE: Final[re.Pattern[str]] = re.compile(r"^#?(\d+)$")


def format_order_code(seq: int) -> str:
    """Format a positive integer sequence number as a human-readable code like ``#001``."""
    num = _require_positive_int(seq, "seq")
    return f"#{num:03d}"


def _parse_order_code_seq(code: str | None) -> int | None:
    if not isinstance(code, str):
        return None
    match = _ORDER_CODE_RE.match(code.strip())
    if not match:
        return None
    val = int(match.group(1))
    return val if val >= 1 else None

# Canonical repo aliases mapped to the 3 order fauna categories.
_FAUNA_CATEGORY_ALIASES: Final[dict[str, str]] = {
    # Fish
    "fish": "fish",
    "fishes": "fish",
    # Shore / sea creatures
    "shore_creature": "shore_creature",
    "shore_creatures": "shore_creature",
    "sea_creature": "shore_creature",
    "sea_creatures": "shore_creature",
    "shore": "shore_creature",
    "shellfish": "shore_creature",
    "mollusk": "shore_creature",
    "crustacean": "shore_creature",
    "shrimp": "shore_creature",
    "crab": "shore_creature",
    "aquatic_other": "shore_creature",
    "shore_other": "shore_creature",
    # Bugs / insects
    "bug": "bug",
    "bugs": "bug",
    "insect": "bug",
    "insects": "bug",
}

_EVENT_TYPE_TO_FAUNA: Final[dict[str, str]] = {
    "catch": "fish",
    "shellfish_pickup": "shore_creature",
    "insect_catch": "bug",
}

_NON_FAUNA_EVENT_TYPES: Final[frozenset[str]] = frozenset({
    "gather",
    "coin_pickup",
    "flower_water",
    "tree_water",
    "tree_chop",
    "flower_plant",
    "flower_harvest",
    "fruit_harvest",
    "crop_harvest",
    "tree_plant",
    "tree_harvest",
    "session_start",
})


class OrderError(ValueError):
    """Base validation/domain error for the Orders backend."""


class OrderStateError(OrderError):
    """Raised when an operation is illegal for the current order lifecycle state."""


class OrderNotFoundError(KeyError):
    """Raised when an order ID cannot be found."""


class UnsupportedOrderSchemaError(OrderError):
    """Raised when persisted orders use a newer schema version than supported."""


class OrderStatus(str, Enum):
    """Lifecycle states for a single farming order."""

    QUEUED = "queued"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


def utcnow() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def _utc_iso(value: datetime | None = None) -> str:
    stamp = value if value is not None else utcnow()
    if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
        raise OrderError("timestamp must be a timezone-aware datetime")
    return stamp.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clean_optional_text(value: Any, *, field_name: str, max_length: int = 256) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise OrderError(f"{field_name} must be a string or None")
    cleaned = " ".join(value.replace("\r", " ").replace("\n", " ").split()).strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip()
    return cleaned or None


def _clean_optional_uid(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise OrderError("customer_uid must be a string or None")
    cleaned = value.strip()
    if not cleaned:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise OrderError("customer_uid must not contain control characters")
    if len(cleaned) > 64:
        raise OrderError("customer_uid must be at most 64 characters")
    return cleaned


def _require_positive_int(value: Any, field_name: str, *, minimum: int = MIN_TARGET_COUNT) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise OrderError(f"{field_name} must be an integer >= {minimum}")
    return value


def _require_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise OrderError(f"{field_name} must be a non-negative integer")
    return value


def _normalize_token(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return "_".join(value.strip().casefold().replace("-", "_").split())


def normalize_fauna_category(value: Any, *, allow_event_type: bool = True) -> str | None:
    """Map a category, domain, or activity event_type token to a canonical fauna key.

    Returns one of ``"fish"``, ``"shore_creature"``, ``"bug"``, or ``None``.
    """
    token = _normalize_token(value)
    if not token:
        return None
    if token in _FAUNA_CATEGORY_ALIASES:
        return _FAUNA_CATEGORY_ALIASES[token]
    if allow_event_type and token in _EVENT_TYPE_TO_FAUNA:
        return _EVENT_TYPE_TO_FAUNA[token]
    return None


def require_fauna_category(value: Any) -> str:
    """Normalize a fauna category key or raise ``OrderError``."""
    category = normalize_fauna_category(value, allow_event_type=True)
    if category is None:
        raise OrderError(
            f"unsupported fauna category {value!r}; expected one of {', '.join(FAUNA_CATEGORY_KEYS)}"
        )
    return category


def normalize_targets(targets: Mapping[str, int]) -> dict[str, int]:
    """Validate and canonicalize per-category targets for 1, 2, or all 3 fauna types.

    Rejects empty target maps, duplicate alias keys, non-fauna categories, and
    non-positive / non-integer targets. Returns keys in canonical order
    ``("fish", "shore_creature", "bug")``.
    """
    if not isinstance(targets, Mapping) or not targets:
        raise OrderError("targets must be a non-empty mapping of fauna category -> positive int")
    resolved: dict[str, int] = {}
    for raw_key, raw_target in targets.items():
        category = require_fauna_category(raw_key)
        if category in resolved:
            raise OrderError(f"duplicate fauna category in targets: {category}")
        resolved[category] = _require_positive_int(raw_target, f"target[{category}]")
    return {key: resolved[key] for key in FAUNA_CATEGORY_KEYS if key in resolved}


def default_orders_path(
    *,
    data_dir: str | os.PathLike[str] | None = None,
    create: bool = False,
) -> Path:
    """Return the portable ``orders.json`` path under ``data_dir``."""
    if data_dir is not None:
        base = Path(data_dir)
        if create:
            base.mkdir(parents=True, exist_ok=True)
        return base / ORDERS_FILE_NAME
    from .app_paths import default_data_dir

    return default_data_dir(create=create) / ORDERS_FILE_NAME


def mask_uid(uid: str | None, *, streamer_mode: bool = True) -> str:
    """Safely mask a customer UID when ``streamer_mode`` is enabled.

    Never exposes the full UID or its length when masked:
    - ``len >= 6`` -> ``"••••" + uid[-2:]`` (at most last 2 chars)
    - ``1 <= len < 6`` -> ``"••••"``
    - empty/``None`` -> ``""``
    """
    if uid is None:
        return ""
    cleaned = str(uid).strip()
    if not cleaned:
        return ""
    if not streamer_mode:
        return cleaned
    if len(cleaned) < 6:
        return "••••"
    return f"••••{cleaned[-2:]}"


def mask_customer_name(
    name: str | None,
    *,
    streamer_mode: bool = True,
    mask_name: bool = True,
) -> str:
    """Optionally mask a customer display name in Streamer Mode."""
    if name is None:
        return ""
    cleaned = str(name).strip()
    if not cleaned:
        return ""
    if not streamer_mode or not mask_name:
        return cleaned
    if len(cleaned) == 1:
        return "•"
    if len(cleaned) == 2:
        return f"{cleaned[0]}•"
    return f"{cleaned[0]}•••"


@dataclass(slots=True)
class CategoryProgress:
    """Independent per-category progress inside a single order.

    ``count`` is strictly clamped to ``[0, target]``. ``actual_count`` records
    total observed catches for this category while this order was active (for
    example, extra fish caught while still finishing bugs in a multi-type
    order), and is never carried over to any subsequent order.
    """

    category: str
    target: int
    count: int = 0
    actual_count: int = 0
    completed: bool = False
    completed_at: str | None = None

    def __post_init__(self) -> None:
        self.category = require_fauna_category(self.category)
        self.target = _require_positive_int(self.target, f"target[{self.category}]")
        self.actual_count = _require_non_negative_int(self.actual_count, "actual_count")
        self.count = _require_non_negative_int(self.count, "count")
        if self.actual_count < self.count:
            self.actual_count = self.count
        if self.count > self.target:
            self.count = self.target
        if self.count >= self.target:
            self.completed = True
        else:
            self.completed = False
            self.completed_at = None

    @property
    def remaining(self) -> int:
        return max(0, self.target - self.count)

    @property
    def overflow(self) -> int:
        return max(0, self.actual_count - self.target)

    @property
    def progress_ratio(self) -> float:
        return min(1.0, self.count / self.target)

    def apply_catch(self, delta: int, *, at: str) -> None:
        delta = _require_positive_int(delta, "delta")
        self.actual_count += delta
        self.count = min(self.target, self.actual_count)
        if self.count >= self.target and not self.completed:
            self.completed = True
            self.completed_at = at

    def reset(self) -> None:
        self.count = 0
        self.actual_count = 0
        self.completed = False
        self.completed_at = None

    def copy(self) -> "CategoryProgress":
        return CategoryProgress(
            category=self.category,
            target=self.target,
            count=self.count,
            actual_count=self.actual_count,
            completed=self.completed,
            completed_at=self.completed_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "target": self.target,
            "count": self.count,
            "actual_count": self.actual_count,
            "completed": self.completed,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "CategoryProgress":
        if not isinstance(raw, Mapping):
            raise OrderError("category progress entry must be an object")
        return cls(
            category=raw.get("category"),
            target=raw.get("target"),
            count=raw.get("count", 0),
            actual_count=raw.get("actual_count", raw.get("count", 0)),
            completed=bool(raw.get("completed", False)),
            completed_at=raw.get("completed_at") if isinstance(raw.get("completed_at"), str) else None,
        )


@dataclass(frozen=True, slots=True)
class OrderUndoEntry:
    """Reversible catch increment entry recorded on the active order."""

    category: str
    delta: int
    prev_count: int
    prev_actual_count: int
    prev_completed: bool
    prev_completed_at: str | None
    event_key: str | None
    recorded_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "delta": self.delta,
            "prev_count": self.prev_count,
            "prev_actual_count": self.prev_actual_count,
            "prev_completed": self.prev_completed,
            "prev_completed_at": self.prev_completed_at,
            "event_key": self.event_key,
            "recorded_at": self.recorded_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "OrderUndoEntry":
        if not isinstance(raw, Mapping):
            raise OrderError("undo entry must be an object")
        category = require_fauna_category(raw.get("category"))
        delta = raw.get("delta")
        if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
            raise OrderError("undo entry delta must be a non-zero integer")
        return cls(
            category=category,
            delta=delta,
            prev_count=_require_non_negative_int(raw.get("prev_count", 0), "prev_count"),
            prev_actual_count=_require_non_negative_int(raw.get("prev_actual_count", 0), "prev_actual_count"),
            prev_completed=bool(raw.get("prev_completed", False)),
            prev_completed_at=raw.get("prev_completed_at") if isinstance(raw.get("prev_completed_at"), str) else None,
            event_key=raw.get("event_key") if isinstance(raw.get("event_key"), str) else None,
            recorded_at=raw.get("recorded_at") if isinstance(raw.get("recorded_at"), str) else _utc_iso(),
        )


@dataclass(slots=True)
class Order:
    """Single customer farming order with independent per-category targets."""

    order_id: str
    categories: dict[str, CategoryProgress]
    status: OrderStatus = OrderStatus.QUEUED
    order_code: str = "#001"
    customer_name: str | None = None
    customer_uid: str | None = None
    assignee: str | None = None
    note: str | None = None
    batch_id: str | None = None
    batch_index: int = 1
    batch_total: int = 1
    created_at: str = field(default_factory=_utc_iso)
    updated_at: str = field(default_factory=_utc_iso)
    started_at: str | None = None
    paused_at: str | None = None
    paused_seconds: float = 0.0
    elapsed_seconds: float = 0.0
    active_segment_started_at: str | None = None
    last_heartbeat_at: str | None = None
    completed_at: str | None = None
    completion_reason: str | None = None
    cancelled_at: str | None = None
    cancel_reason: str | None = None
    undo_stack: list[OrderUndoEntry] = field(default_factory=list)
    change_log: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.order_id, str) or not self.order_id.strip():
            raise OrderError("order_id must be a non-empty string")
        self.order_id = self.order_id.strip()
        if not isinstance(self.order_code, str) or not self.order_code.strip():
            raise OrderError("order_code must be a non-empty string")
        cleaned_code = self.order_code.strip()
        seq = _parse_order_code_seq(cleaned_code)
        self.order_code = format_order_code(seq) if seq is not None else cleaned_code
        if not isinstance(self.categories, Mapping) or not self.categories:
            raise OrderError("order must have at least one fauna category")
        ordered: dict[str, CategoryProgress] = {}
        for raw_key, progress in self.categories.items():
            key = require_fauna_category(raw_key)
            if not isinstance(progress, CategoryProgress):
                raise OrderError("category values must be CategoryProgress instances")
            if progress.category != key:
                raise OrderError(f"mismatched category key {key!r} != {progress.category!r}")
            ordered[key] = progress
        self.categories = {key: ordered[key] for key in FAUNA_CATEGORY_KEYS if key in ordered}
        self.status = OrderStatus(self.status)
        self.customer_name = _clean_optional_text(self.customer_name, field_name="customer_name", max_length=120)
        self.customer_uid = _clean_optional_uid(self.customer_uid)
        self.assignee = _clean_optional_text(self.assignee, field_name="assignee", max_length=120)
        self.note = _clean_optional_text(self.note, field_name="note", max_length=500)
        self.batch_id = _clean_optional_text(self.batch_id, field_name="batch_id", max_length=64)
        self.batch_index = _require_positive_int(self.batch_index, "batch_index")
        self.batch_total = _require_positive_int(self.batch_total, "batch_total")
        if self.batch_index > self.batch_total:
            raise OrderError("batch_index cannot exceed batch_total")
        if isinstance(self.paused_seconds, bool) or not isinstance(self.paused_seconds, (int, float)) or self.paused_seconds < 0:
            raise OrderError("paused_seconds must be a non-negative number")
        self.paused_seconds = float(self.paused_seconds)
        if isinstance(self.elapsed_seconds, bool) or not isinstance(self.elapsed_seconds, (int, float)) or self.elapsed_seconds < 0:
            raise OrderError("elapsed_seconds must be a non-negative number")
        self.elapsed_seconds = float(self.elapsed_seconds)
        if not isinstance(self.change_log, list):
            raise OrderError("change_log must be a list")

    def current_elapsed_seconds(self, *, now: datetime | None = None) -> float:
        """Return active farming duration in seconds (excludes paused and app-closed time)."""
        total = self.elapsed_seconds
        if self.status == OrderStatus.ACTIVE and self.active_segment_started_at is not None:
            seg_start = _parse_iso(self.active_segment_started_at)
            if seg_start is not None:
                ref = now.astimezone(timezone.utc) if now is not None else utcnow()
                total += max(0.0, (ref - seg_start).total_seconds())
        return round(total, 3)

    @property
    def selected_categories(self) -> tuple[str, ...]:
        return tuple(self.categories.keys())

    @property
    def targets(self) -> dict[str, int]:
        return {key: prog.target for key, prog in self.categories.items()}

    @property
    def counts(self) -> dict[str, int]:
        return {key: prog.count for key, prog in self.categories.items()}

    @property
    def actual_counts(self) -> dict[str, int]:
        return {key: prog.actual_count for key, prog in self.categories.items()}

    @property
    def all_targets_reached(self) -> bool:
        return all(prog.completed for prog in self.categories.values())

    @property
    def total_target(self) -> int:
        return sum(prog.target for prog in self.categories.values())

    @property
    def total_count(self) -> int:
        return sum(prog.count for prog in self.categories.values())

    @property
    def total_actual_count(self) -> int:
        return sum(prog.actual_count for prog in self.categories.values())

    @property
    def overall_progress_ratio(self) -> float:
        total = self.total_target
        return min(1.0, self.total_count / total) if total > 0 else 0.0

    def display(
        self,
        *,
        streamer_mode: bool = False,
        mask_customer_name_in_streamer_mode: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        return format_order_display(
            self,
            streamer_mode=streamer_mode,
            mask_customer_name_in_streamer_mode=mask_customer_name_in_streamer_mode,
            now=now,
        )

    def copy(self) -> "Order":
        return Order(
            order_id=self.order_id,
            categories={key: prog.copy() for key, prog in self.categories.items()},
            status=self.status,
            order_code=self.order_code,
            customer_name=self.customer_name,
            customer_uid=self.customer_uid,
            assignee=self.assignee,
            note=self.note,
            batch_id=self.batch_id,
            batch_index=self.batch_index,
            batch_total=self.batch_total,
            created_at=self.created_at,
            updated_at=self.updated_at,
            started_at=self.started_at,
            paused_at=self.paused_at,
            paused_seconds=self.paused_seconds,
            elapsed_seconds=self.elapsed_seconds,
            active_segment_started_at=self.active_segment_started_at,
            last_heartbeat_at=self.last_heartbeat_at,
            completed_at=self.completed_at,
            completion_reason=self.completion_reason,
            cancelled_at=self.cancelled_at,
            cancel_reason=self.cancel_reason,
            undo_stack=list(self.undo_stack),
            change_log=[dict(entry) for entry in self.change_log],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "order_code": self.order_code,
            "status": self.status.value,
            "categories": {key: prog.to_dict() for key, prog in self.categories.items()},
            "customer_name": self.customer_name,
            "customer_uid": self.customer_uid,
            "assignee": self.assignee,
            "note": self.note,
            "batch_id": self.batch_id,
            "batch_index": self.batch_index,
            "batch_total": self.batch_total,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "started_at": self.started_at,
            "paused_at": self.paused_at,
            "paused_seconds": round(self.paused_seconds, 3),
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "active_segment_started_at": self.active_segment_started_at,
            "last_heartbeat_at": self.last_heartbeat_at,
            "completed_at": self.completed_at,
            "completion_reason": self.completion_reason,
            "cancelled_at": self.cancelled_at,
            "cancel_reason": self.cancel_reason,
            "undo_stack": [entry.to_dict() for entry in self.undo_stack],
            "change_log": [dict(entry) for entry in self.change_log],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "Order":
        if not isinstance(raw, Mapping):
            raise OrderError("order entry must be an object")
        raw_categories = raw.get("categories")
        if not isinstance(raw_categories, Mapping) or not raw_categories:
            raise OrderError("order.categories must be a non-empty object")
        categories: dict[str, CategoryProgress] = {}
        for key, item in raw_categories.items():
            if not isinstance(item, Mapping):
                raise OrderError("category entry must be an object")
            merged = {"category": key, **item}
            prog = CategoryProgress.from_dict(merged)
            categories[prog.category] = prog
        raw_undo = raw.get("undo_stack", [])
        if not isinstance(raw_undo, list):
            raise OrderError("order.undo_stack must be a list")
        undo_stack = [OrderUndoEntry.from_dict(entry) for entry in raw_undo]
        raw_changelog = raw.get("change_log", [])
        if not isinstance(raw_changelog, list):
            raise OrderError("order.change_log must be a list")
        change_log = [dict(entry) for entry in raw_changelog if isinstance(entry, Mapping)]
        raw_code = raw.get("order_code")
        order_code = raw_code.strip() if isinstance(raw_code, str) and raw_code.strip() else "#001"
        return cls(
            order_id=raw.get("order_id"),
            categories=categories,
            status=OrderStatus(raw.get("status", OrderStatus.QUEUED.value)),
            order_code=order_code,
            customer_name=raw.get("customer_name"),
            customer_uid=raw.get("customer_uid"),
            assignee=raw.get("assignee"),
            note=raw.get("note"),
            batch_id=raw.get("batch_id"),
            batch_index=raw.get("batch_index", 1),
            batch_total=raw.get("batch_total", 1),
            created_at=raw.get("created_at") if isinstance(raw.get("created_at"), str) else _utc_iso(),
            updated_at=raw.get("updated_at") if isinstance(raw.get("updated_at"), str) else _utc_iso(),
            started_at=raw.get("started_at") if isinstance(raw.get("started_at"), str) else None,
            paused_at=raw.get("paused_at") if isinstance(raw.get("paused_at"), str) else None,
            paused_seconds=raw.get("paused_seconds", 0.0),
            elapsed_seconds=raw.get("elapsed_seconds", 0.0),
            active_segment_started_at=(
                raw.get("active_segment_started_at")
                if isinstance(raw.get("active_segment_started_at"), str)
                else None
            ),
            last_heartbeat_at=(
                raw.get("last_heartbeat_at")
                if isinstance(raw.get("last_heartbeat_at"), str)
                else None
            ),
            completed_at=raw.get("completed_at") if isinstance(raw.get("completed_at"), str) else None,
            completion_reason=raw.get("completion_reason") if isinstance(raw.get("completion_reason"), str) else None,
            cancelled_at=raw.get("cancelled_at") if isinstance(raw.get("cancelled_at"), str) else None,
            cancel_reason=raw.get("cancel_reason") if isinstance(raw.get("cancel_reason"), str) else None,
            undo_stack=undo_stack,
            change_log=change_log,
        )


@dataclass(frozen=True, slots=True)
class CompletedOrderSnapshot:
    """Immutable frozen snapshot stored in completed order history."""

    order_id: str
    order_code: str
    categories: tuple[CategoryProgress, ...]
    customer_name: str | None
    customer_uid: str | None
    note: str | None
    batch_id: str | None
    batch_index: int
    batch_total: int
    created_at: str
    started_at: str | None
    completed_at: str
    completion_reason: str
    paused_seconds: float
    duration_seconds: float | None
    elapsed_seconds: float = 0.0
    change_log: tuple[dict[str, Any], ...] = ()
    assignee: str | None = None

    @property
    def status(self) -> OrderStatus:
        return OrderStatus.COMPLETED

    @property
    def categories_map(self) -> dict[str, CategoryProgress]:
        return {prog.category: prog.copy() for prog in self.categories}

    @property
    def targets(self) -> dict[str, int]:
        return {prog.category: prog.target for prog in self.categories}

    @property
    def counts(self) -> dict[str, int]:
        return {prog.category: prog.count for prog in self.categories}

    @property
    def actual_counts(self) -> dict[str, int]:
        return {prog.category: prog.actual_count for prog in self.categories}

    @property
    def total_target(self) -> int:
        return sum(prog.target for prog in self.categories)

    @property
    def total_count(self) -> int:
        return sum(prog.count for prog in self.categories)

    @property
    def total_actual_count(self) -> int:
        return sum(prog.actual_count for prog in self.categories)

    @property
    def overall_progress_ratio(self) -> float:
        total = self.total_target
        return min(1.0, self.total_count / total) if total > 0 else 0.0

    def display(
        self,
        *,
        streamer_mode: bool = False,
        mask_customer_name_in_streamer_mode: bool = False,
    ) -> dict[str, Any]:
        return format_order_display(
            self,
            streamer_mode=streamer_mode,
            mask_customer_name_in_streamer_mode=mask_customer_name_in_streamer_mode,
        )

    @classmethod
    def from_order(cls, order: Order) -> "CompletedOrderSnapshot":
        if not order.completed_at:
            raise OrderError("completed order must have a frozen completed_at timestamp")
        elapsed = round(max(0.0, order.elapsed_seconds), 3)
        duration: float | None = elapsed if order.started_at is not None else None
        return cls(
            order_id=order.order_id,
            order_code=order.order_code,
            categories=tuple(order.categories[key].copy() for key in FAUNA_CATEGORY_KEYS if key in order.categories),
            customer_name=order.customer_name,
            customer_uid=order.customer_uid,
            assignee=order.assignee,
            note=order.note,
            batch_id=order.batch_id,
            batch_index=order.batch_index,
            batch_total=order.batch_total,
            created_at=order.created_at,
            started_at=order.started_at,
            completed_at=order.completed_at,
            completion_reason=order.completion_reason or "auto_target_reached",
            paused_seconds=round(order.paused_seconds, 3),
            duration_seconds=duration,
            elapsed_seconds=elapsed,
            change_log=tuple(dict(entry) for entry in order.change_log),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "order_code": self.order_code,
            "status": OrderStatus.COMPLETED.value,
            "categories": {prog.category: prog.to_dict() for prog in self.categories},
            "customer_name": self.customer_name,
            "customer_uid": self.customer_uid,
            "assignee": self.assignee,
            "note": self.note,
            "batch_id": self.batch_id,
            "batch_index": self.batch_index,
            "batch_total": self.batch_total,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "completion_reason": self.completion_reason,
            "paused_seconds": round(self.paused_seconds, 3),
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "duration_seconds": self.duration_seconds,
            "change_log": [dict(entry) for entry in self.change_log],
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "CompletedOrderSnapshot":
        if not isinstance(raw, Mapping):
            raise OrderError("completed snapshot entry must be an object")
        raw_categories = raw.get("categories")
        if not isinstance(raw_categories, Mapping) or not raw_categories:
            raise OrderError("snapshot.categories must be a non-empty object")
        parsed: dict[str, CategoryProgress] = {}
        for key, item in raw_categories.items():
            if not isinstance(item, Mapping):
                raise OrderError("snapshot category must be an object")
            prog = CategoryProgress.from_dict({"category": key, **item})
            parsed[prog.category] = prog
        completed_at = raw.get("completed_at")
        if not isinstance(completed_at, str) or not completed_at.strip():
            raise OrderError("snapshot.completed_at must be a non-empty string")
        order_id = raw.get("order_id")
        if not isinstance(order_id, str) or not order_id.strip():
            raise OrderError("snapshot.order_id must be a non-empty string")
        raw_code = raw.get("order_code")
        order_code = raw_code.strip() if isinstance(raw_code, str) and raw_code.strip() else "#001"
        seq = _parse_order_code_seq(order_code)
        if seq is not None:
            order_code = format_order_code(seq)
        batch_index = _require_positive_int(raw.get("batch_index", 1), "batch_index")
        batch_total = _require_positive_int(raw.get("batch_total", 1), "batch_total")
        if batch_index > batch_total:
            raise OrderError("batch_index cannot exceed batch_total")
        paused_seconds = raw.get("paused_seconds", 0.0)
        if isinstance(paused_seconds, bool) or not isinstance(paused_seconds, (int, float)) or paused_seconds < 0:
            raise OrderError("snapshot.paused_seconds must be non-negative")
        duration = raw.get("duration_seconds")
        if duration is not None and (isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration < 0):
            raise OrderError("snapshot.duration_seconds must be non-negative or None")
        elapsed = raw.get("elapsed_seconds", duration if duration is not None else 0.0)
        if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)) or elapsed < 0:
            raise OrderError("snapshot.elapsed_seconds must be non-negative")
        raw_changelog = raw.get("change_log", [])
        if not isinstance(raw_changelog, list):
            raise OrderError("snapshot.change_log must be a list")
        change_log = tuple(dict(entry) for entry in raw_changelog if isinstance(entry, Mapping))
        return cls(
            order_id=order_id.strip(),
            order_code=order_code,
            categories=tuple(parsed[key] for key in FAUNA_CATEGORY_KEYS if key in parsed),
            customer_name=_clean_optional_text(raw.get("customer_name"), field_name="customer_name", max_length=120),
            customer_uid=_clean_optional_uid(raw.get("customer_uid")),
            assignee=_clean_optional_text(raw.get("assignee"), field_name="assignee", max_length=120),
            note=_clean_optional_text(raw.get("note"), field_name="note", max_length=500),
            batch_id=_clean_optional_text(raw.get("batch_id"), field_name="batch_id", max_length=64),
            batch_index=batch_index,
            batch_total=batch_total,
            created_at=raw.get("created_at") if isinstance(raw.get("created_at"), str) else completed_at,
            started_at=raw.get("started_at") if isinstance(raw.get("started_at"), str) else None,
            completed_at=completed_at.strip(),
            completion_reason=(
                raw.get("completion_reason").strip()
                if isinstance(raw.get("completion_reason"), str) and raw.get("completion_reason").strip()
                else "auto_target_reached"
            ),
            paused_seconds=float(paused_seconds),
            duration_seconds=None if duration is None else float(duration),
            elapsed_seconds=float(elapsed),
            change_log=change_log,
        )


def format_order_display(
    order: Order | CompletedOrderSnapshot,
    *,
    streamer_mode: bool = False,
    mask_customer_name_in_streamer_mode: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build a UI/Overlay-safe display dictionary with Streamer Mode masking."""
    safe_uid = mask_uid(order.customer_uid, streamer_mode=streamer_mode)
    safe_name = mask_customer_name(
        order.customer_name,
        streamer_mode=streamer_mode,
        mask_name=mask_customer_name_in_streamer_mode,
    )
    safe_note = order.note or ""
    if streamer_mode and order.customer_uid and safe_note:
        safe_note = safe_note.replace(order.customer_uid, safe_uid)
    safe_assignee = order.assignee or ""
    if streamer_mode and order.customer_uid and safe_assignee:
        safe_assignee = safe_assignee.replace(order.customer_uid, safe_uid)

    if safe_name and safe_uid:
        customer_label = f"{safe_name} ({safe_uid})"
    elif safe_name:
        customer_label = safe_name
    elif safe_uid:
        customer_label = f"UID {safe_uid}"
    else:
        customer_label = ""

    if isinstance(order, CompletedOrderSnapshot):
        cat_items = order.categories
        paused_at = None
        cancelled_at = None
        elapsed_seconds = round(order.elapsed_seconds, 3)
        change_log = [dict(entry) for entry in order.change_log]
    else:
        cat_items = tuple(order.categories[key] for key in FAUNA_CATEGORY_KEYS if key in order.categories)
        paused_at = order.paused_at
        cancelled_at = order.cancelled_at
        elapsed_seconds = order.current_elapsed_seconds(now=now)
        change_log = [dict(entry) for entry in order.change_log]

    categories_list = [
        {
            "category": prog.category,
            "count": prog.count,
            "target": prog.target,
            "actual_count": prog.actual_count,
            "remaining": prog.remaining,
            "overflow": prog.overflow,
            "completed": prog.completed,
            "completed_at": prog.completed_at,
            "progress_ratio": round(prog.progress_ratio, 4),
            "progress_text": f"{prog.count}/{prog.target}",
        }
        for prog in cat_items
    ]
    completed_categories = sum(1 for prog in cat_items if prog.completed)
    batch_label = f"{order.batch_index}/{order.batch_total}" if order.batch_total > 1 else None
    return {
        "order_id": order.order_id,
        "order_code": order.order_code,
        "status": order.status.value,
        "streamer_mode": bool(streamer_mode),
        "customer_name": safe_name or None,
        "customer_uid": safe_uid or None,
        "customer_label": customer_label,
        "assignee": safe_assignee or None,
        "note": safe_note or None,
        "batch_id": order.batch_id,
        "batch_index": order.batch_index,
        "batch_total": order.batch_total,
        "batch_label": batch_label,
        "categories": categories_list,
        "categories_by_key": {item["category"]: item for item in categories_list},
        "completed_categories": completed_categories,
        "total_categories": len(categories_list),
        "total_count": order.total_count,
        "total_target": order.total_target,
        "total_actual_count": order.total_actual_count,
        "overall_progress_ratio": round(order.overall_progress_ratio, 4),
        "elapsed_seconds": elapsed_seconds,
        "paused_seconds": round(order.paused_seconds, 3),
        "change_log": change_log,
        "created_at": order.created_at,
        "started_at": order.started_at,
        "paused_at": paused_at,
        "completed_at": order.completed_at,
        "cancelled_at": cancelled_at,
    }


@dataclass(frozen=True, slots=True)
class EventIngestionResult:
    """Structured outcome of ingesting one Event Ledger row or ActivityEvent."""

    event_key: str
    category: str | None
    delta: int
    applied: bool
    duplicate: bool
    reason: str
    order_id: str | None = None
    order_completed: bool = False
    completed_snapshot: CompletedOrderSnapshot | None = None


def _event_field(event: Any, name: str, default: Any = None) -> Any:
    if isinstance(event, Mapping):
        return event.get(name, default)
    return getattr(event, name, default)


def resolve_event_category(event: Any) -> str | None:
    """Resolve an ``ActivityEvent``, Event Ledger dict, or category token to a fauna category.

    Non-fauna activity types (``gather``, ``coin_pickup``, ``tree_chop``, etc.)
    always return ``None`` even if their subtype contains words like ``shell``.
    """
    if isinstance(event, str):
        return normalize_fauna_category(event, allow_event_type=True)

    raw_type = _normalize_token(_event_field(event, "event_type"))
    raw_category = _event_field(event, "category")
    raw_domain = _event_field(event, "domain")

    if raw_type:
        if raw_type in _NON_FAUNA_EVENT_TYPES:
            return None
        if raw_type == "shellfish_pickup":
            return "shore_creature"
        if raw_type == "insect_catch":
            return "bug"
        if raw_type == "catch":
            cat = normalize_fauna_category(raw_category, allow_event_type=False)
            if cat is not None:
                return cat
            dom = normalize_fauna_category(raw_domain, allow_event_type=False)
            if dom is not None:
                return dom
            return "fish"
        # Unknown event_type -> check if it directly names a fauna alias.
        return normalize_fauna_category(raw_type, allow_event_type=False)

    cat = normalize_fauna_category(raw_category, allow_event_type=True)
    if cat is not None:
        return cat
    return normalize_fauna_category(raw_domain, allow_event_type=True)


def resolve_event_key(event: Any, *, explicit_key: str | None = None) -> str:
    """Return a deterministic idempotency key for an Event Ledger row or ActivityEvent."""
    if explicit_key is not None:
        key = str(explicit_key).strip()
        if not key:
            raise OrderError("explicit_key must not be empty")
        return key

    event_id = _event_field(event, "event_id")
    if isinstance(event_id, str) and event_id.strip():
        return f"eid:{event_id.strip()}"
    if isinstance(event_id, int) and not isinstance(event_id, bool):
        return f"eid:{event_id}"

    occurred = _event_field(event, "occurred_at")
    if isinstance(occurred, datetime):
        occurred_text = _utc_iso(occurred)
    elif occurred is None:
        occurred_text = ""
    else:
        occurred_text = str(occurred).strip()

    parts = (
        str(_event_field(event, "session_id") or "").strip(),
        str(_event_field(event, "banner_id") or "").strip(),
        str(_event_field(event, "frame_id") or "").strip(),
        str(_event_field(event, "event_type") or "").strip(),
        str(_event_field(event, "category") or "").strip(),
        str(_event_field(event, "canonical_id") or "").strip(),
        str(_event_field(event, "name") or "").strip(),
        occurred_text,
    )
    if any(parts):
        digest = hashlib.sha256(
            json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return f"fp:{digest}"

    raise OrderError("event must provide event_id, explicit_key, or identifying fields")


def _resolve_event_quantity(event: Any) -> int | None:
    raw_qty = _event_field(event, "quantity")
    if raw_qty is None:
        raw_qty = _event_field(event, "catch_count")
    if raw_qty is None:
        return 1
    if isinstance(raw_qty, bool) or not isinstance(raw_qty, int) or raw_qty <= 0:
        return None
    return raw_qty


@dataclass(slots=True)
class OrdersState:
    """Full persisted state for the Orders backend."""

    schema_version: int = ORDERS_SCHEMA_VERSION
    next_order_seq: int = 1
    active_order: Order | None = None
    paused_orders: list[Order] = field(default_factory=list)
    queued_orders: list[Order] = field(default_factory=list)
    completed_history: list[CompletedOrderSnapshot] = field(default_factory=list)
    cancelled_orders: list[Order] = field(default_factory=list)
    seen_event_ids: list[str] = field(default_factory=list)
    last_seen_event_id: str | None = None
    updated_at: str = field(default_factory=_utc_iso)

    @property
    def processed_event_ids(self) -> list[str]:
        return self.seen_event_ids

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "next_order_seq": self.next_order_seq,
            "active_order_id": self.active_order.order_id if self.active_order is not None else None,
            "active_order": self.active_order.to_dict() if self.active_order is not None else None,
            "paused_orders": [order.to_dict() for order in self.paused_orders],
            "queued_orders": [order.to_dict() for order in self.queued_orders],
            "completed_history": [snap.to_dict() for snap in self.completed_history],
            "cancelled_orders": [order.to_dict() for order in self.cancelled_orders],
            "processed_event_ids": list(self.seen_event_ids),
            "seen_event_ids": list(self.seen_event_ids),
            "last_seen_event_id": self.last_seen_event_id,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "OrdersState":
        if not isinstance(raw, Mapping):
            raise OrderError("orders state root must be a JSON object")

        version = raw.get("schema_version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise OrderError(f"invalid or missing schema_version: {version!r}")
        if version > ORDERS_SCHEMA_VERSION:
            raise UnsupportedOrderSchemaError(
                f"orders.json schema_version={version} is newer than supported version {ORDERS_SCHEMA_VERSION}"
            )
        if version < 1:
            raise OrderError(f"invalid schema_version: {version!r}")

        raw_active = raw.get("active_order")
        active_order: Order | None = None
        if raw_active is not None:
            active_order = Order.from_dict(raw_active)
            if active_order.status not in (OrderStatus.ACTIVE, OrderStatus.PAUSED):
                raise OrderError(f"active_order has invalid status {active_order.status.value!r}")

        raw_paused = raw.get("paused_orders", [])
        if not isinstance(raw_paused, list):
            raise OrderError("paused_orders must be a list")
        paused_orders = [Order.from_dict(item) for item in raw_paused]
        for item in paused_orders:
            if item.status != OrderStatus.PAUSED:
                raise OrderError(f"paused order {item.order_id!r} has non-paused status {item.status.value!r}")

        raw_queued = raw.get("queued_orders", [])
        if not isinstance(raw_queued, list):
            raise OrderError("queued_orders must be a list")
        queued_orders = [Order.from_dict(item) for item in raw_queued]
        for item in queued_orders:
            if item.status != OrderStatus.QUEUED:
                raise OrderError(f"queued order {item.order_id!r} has non-queued status {item.status.value!r}")

        raw_history = raw.get("completed_history", [])
        if not isinstance(raw_history, list):
            raise OrderError("completed_history must be a list")
        completed_history = [CompletedOrderSnapshot.from_dict(item) for item in raw_history]

        raw_cancelled = raw.get("cancelled_orders", [])
        if not isinstance(raw_cancelled, list):
            raise OrderError("cancelled_orders must be a list")
        cancelled_orders = [Order.from_dict(item) for item in raw_cancelled]
        for item in cancelled_orders:
            if item.status != OrderStatus.CANCELLED:
                raise OrderError(f"cancelled order {item.order_id!r} has non-cancelled status {item.status.value!r}")

        raw_seen = raw.get("processed_event_ids", raw.get("seen_event_ids", []))
        if not isinstance(raw_seen, list):
            raise OrderError("processed_event_ids must be a list")
        seen_dedup: list[str] = list(dict.fromkeys(str(item) for item in raw_seen if isinstance(item, str) and item))

        last_seen = raw.get("last_seen_event_id")
        if last_seen is not None and not isinstance(last_seen, str):
            raise OrderError("last_seen_event_id must be a string or None")

        updated_at = raw.get("updated_at") if isinstance(raw.get("updated_at"), str) else _utc_iso()

        # Verify no duplicate active/paused/queued order IDs.
        live_ids: set[str] = set()
        if active_order is not None:
            live_ids.add(active_order.order_id)
        for item in paused_orders:
            if item.order_id in live_ids:
                raise OrderError(f"duplicate order_id in live state: {item.order_id!r}")
            live_ids.add(item.order_id)
        for item in queued_orders:
            if item.order_id in live_ids:
                raise OrderError(f"duplicate order_id in live state: {item.order_id!r}")
            live_ids.add(item.order_id)

        max_seq = 0
        all_records: list[Order | CompletedOrderSnapshot] = []
        if active_order is not None:
            all_records.append(active_order)
        all_records.extend(paused_orders)
        all_records.extend(queued_orders)
        all_records.extend(completed_history)
        all_records.extend(cancelled_orders)
        for rec in all_records:
            parsed_seq = _parse_order_code_seq(rec.order_code)
            if parsed_seq is not None and parsed_seq > max_seq:
                max_seq = parsed_seq

        raw_next_seq = raw.get("next_order_seq")
        if raw_next_seq is None:
            next_order_seq = max(1, max_seq + 1)
        else:
            next_order_seq = max(_require_positive_int(raw_next_seq, "next_order_seq"), max_seq + 1)

        return cls(
            schema_version=version,
            next_order_seq=next_order_seq,
            active_order=active_order,
            paused_orders=paused_orders,
            queued_orders=queued_orders,
            completed_history=completed_history,
            cancelled_orders=cancelled_orders,
            seen_event_ids=seen_dedup,
            last_seen_event_id=last_seen,
            updated_at=updated_at,
        )


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_and_parse_state(path: Path) -> OrdersState:
    text = path.read_text(encoding="utf-8")
    raw = json.loads(text)
    return OrdersState.from_dict(raw)


class OrderStore:
    """Atomic JSON persistence for ``orders.json`` with ``.bak`` recovery and schema guard."""

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        data_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        if path is not None:
            self.path = Path(path)
        else:
            self.path = default_orders_path(data_dir=data_dir)
        self.backup_path = self.path.with_name(f"{self.path.name}.bak")
        self.last_recovery_info: dict[str, Any] = {
            "source": "unloaded",
            "recovered_from_backup": False,
            "error": None,
        }

    def load(self, *, raise_on_unsupported_schema: bool = True) -> OrdersState:
        """Load orders state from ``orders.json``, falling back to ``orders.json.bak`` on corruption."""
        primary_exists = self.path.is_file()
        backup_exists = self.backup_path.is_file()

        primary_error: str | None = None
        if primary_exists:
            try:
                state = _read_and_parse_state(self.path)
                self.last_recovery_info = {
                    "source": "primary",
                    "recovered_from_backup": False,
                    "error": None,
                }
                return state
            except UnsupportedOrderSchemaError:
                if raise_on_unsupported_schema:
                    raise
                primary_error = "unsupported schema version"
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                if isinstance(exc, (ValueError, TypeError, json.JSONDecodeError)):
                    from .app_paths import preserve_corrupt_json

                    preserve_corrupt_json(self.path)
                primary_error = str(exc)

        backup_error: str | None = None
        if backup_exists:
            try:
                state = _read_and_parse_state(self.backup_path)
                self.last_recovery_info = {
                    "source": "backup",
                    "recovered_from_backup": True,
                    "error": primary_error,
                }
                return state
            except UnsupportedOrderSchemaError:
                if raise_on_unsupported_schema:
                    raise
                backup_error = "unsupported schema version"
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                backup_error = str(exc)

        if primary_exists or backup_exists:
            self.last_recovery_info = {
                "source": "corrupt_fallback",
                "recovered_from_backup": False,
                "error": primary_error or backup_error,
            }
        else:
            self.last_recovery_info = {
                "source": "empty",
                "recovered_from_backup": False,
                "error": None,
            }
        return OrdersState()

    def save(self, state: OrdersState) -> Path:
        """Atomically persist ``state`` to ``orders.json`` and maintain a valid ``.bak`` copy."""
        payload = json.dumps(state.to_dict(), ensure_ascii=False, indent=2) + "\n"
        encoded = payload.encode("utf-8")

        # Snapshot prior valid primary file to .bak before replacing it.
        if self.path.is_file():
            try:
                existing_bytes = self.path.read_bytes()
                # Validate existing file is well-formed JSON before promoting it to .bak.
                OrdersState.from_dict(json.loads(existing_bytes.decode("utf-8")))
                _atomic_write_bytes(self.backup_path, existing_bytes)
            except Exception:
                # Never overwrite a good .bak with a corrupted primary file.
                pass

        _atomic_write_bytes(self.path, encoded)

        # Ensure an initial .bak exists after the very first valid save.
        if not self.backup_path.is_file():
            try:
                _atomic_write_bytes(self.backup_path, encoded)
            except OSError:
                pass
        return self.path


class OrderManager:
    """Stateful pure-data controller for customer farming orders.

    Enforces:
    - Per-category independent targets and counts (1, 2, or all 3 fauna types).
    - Strict NO-CARRYOVER & MANUAL-NEXT: reaching all targets freezes the order,
      snapshots it to ``completed_history``, stops counting, and requires an
      explicit ``start_next_order()`` / ``start_order(order_id)`` to begin the
      next order from 0.
    - Idempotent Event Ledger ingestion so replaying rows never double-counts.
    - Atomic portable persistence via :class:`OrderStore`.
    """

    def __init__(
        self,
        store: OrderStore | None = None,
        *,
        path: str | os.PathLike[str] | None = None,
        data_dir: str | os.PathLike[str] | None = None,
        auto_save: bool = True,
        clock: Callable[[], datetime] = utcnow,
        max_seen_event_ids: int = DEFAULT_MAX_SEEN_EVENT_IDS,
        max_history_items: int = DEFAULT_MAX_HISTORY_ITEMS,
    ) -> None:
        self.store = store if store is not None else OrderStore(path=path, data_dir=data_dir)
        self.auto_save = bool(auto_save)
        self._clock = clock
        self._max_seen_event_ids = _require_positive_int(max_seen_event_ids, "max_seen_event_ids")
        self._max_history_items = _require_positive_int(max_history_items, "max_history_items")
        self._state: OrdersState = self.store.load()
        self._seen_set: dict[str, None] = dict.fromkeys(self._state.seen_event_ids)
        self._trim_seen_events()
        self._recover_active_timing_on_load()

    def _recover_active_timing_on_load(self) -> None:
        """Resume active-only elapsed timer after an app restart without counting closed time.

        Orders NEVER auto-reset on game close or daily 06:00 server reset. When
        reopening the app with a persisted ``ACTIVE`` order, any prior unbanked
        segment is banked at most up to ``last_heartbeat_at`` (never across
        closed/overnight downtime), and a fresh running segment begins now.
        """
        order = self._state.active_order
        if order is None or order.status != OrderStatus.ACTIVE:
            return
        now_dt = self._now()
        now_iso = _utc_iso(now_dt)
        if order.active_segment_started_at is not None:
            seg_start = _parse_iso(order.active_segment_started_at)
            hb_dt = _parse_iso(order.last_heartbeat_at) or seg_start
            if seg_start is not None and hb_dt is not None:
                bank_end = min(hb_dt, now_dt)
                if bank_end > seg_start:
                    order.elapsed_seconds = round(
                        order.elapsed_seconds + (bank_end - seg_start).total_seconds(),
                        3,
                    )
        order.active_segment_started_at = now_iso
        order.last_heartbeat_at = now_iso

    def _bank_active_elapsed(
        self,
        order: Order,
        now_dt: datetime,
        *,
        keep_running: bool,
    ) -> None:
        stamp = _utc_iso(now_dt)
        if order.status == OrderStatus.ACTIVE and order.active_segment_started_at is not None:
            seg_start = _parse_iso(order.active_segment_started_at)
            if seg_start is not None and now_dt > seg_start:
                order.elapsed_seconds = round(
                    order.elapsed_seconds + (now_dt - seg_start).total_seconds(),
                    3,
                )
        if keep_running:
            order.active_segment_started_at = stamp
            order.last_heartbeat_at = stamp
        else:
            order.active_segment_started_at = None
            order.last_heartbeat_at = stamp

    def _now(self, override: datetime | None = None) -> datetime:
        stamp = override if override is not None else self._clock()
        if not isinstance(stamp, datetime) or stamp.tzinfo is None or stamp.utcoffset() is None:
            raise OrderError("clock timestamp must be timezone-aware")
        return stamp.astimezone(timezone.utc)

    def _now_iso(self, override: datetime | None = None) -> str:
        return _utc_iso(self._now(override))

    def _new_id(self, prefix: str) -> str:
        return f"{prefix}_{uuid4().hex[:12]}"

    def _next_order_code(self) -> str:
        code = format_order_code(self._state.next_order_seq)
        self._state.next_order_seq += 1
        return code

    @staticmethod
    def _date_key_for_iso(stamp: str | None, tz: tzinfo | None = None) -> str | None:
        dt = _parse_iso(stamp)
        if dt is None:
            return None
        target_tz = tz if tz is not None else timezone.utc
        return dt.astimezone(target_tz).date().isoformat()

    def _record_date_key(
        self,
        record: Order | CompletedOrderSnapshot,
        tz: tzinfo | None = None,
    ) -> str | None:
        if isinstance(record, CompletedOrderSnapshot):
            return self._date_key_for_iso(record.completed_at, tz)
        if record.status == OrderStatus.CANCELLED:
            return self._date_key_for_iso(record.cancelled_at or record.updated_at, tz)
        if record.status in (OrderStatus.ACTIVE, OrderStatus.PAUSED):
            return self._date_key_for_iso(record.started_at or record.created_at, tz)
        return self._date_key_for_iso(record.created_at, tz)

    def _all_records(self) -> list[Order | CompletedOrderSnapshot]:
        records: list[Order | CompletedOrderSnapshot] = []
        if self._state.active_order is not None:
            records.append(self._state.active_order)
        records.extend(self._state.paused_orders)
        records.extend(self._state.queued_orders)
        records.extend(reversed(self._state.completed_history))
        records.extend(reversed(self._state.cancelled_orders))
        return records

    def _trim_seen_events(self) -> None:
        while len(self._seen_set) > self._max_seen_event_ids:
            oldest = next(iter(self._seen_set))
            self._seen_set.pop(oldest, None)
        self._state.seen_event_ids = list(self._seen_set.keys())

    def _mark_event_seen(self, event_key: str) -> None:
        self._seen_set[event_key] = None
        self._state.last_seen_event_id = event_key
        self._trim_seen_events()

    def _touch_and_maybe_save(self, *, now: datetime | None = None, force_save: bool | None = None) -> None:
        self._state.updated_at = self._now_iso(now)
        should_save = self.auto_save if force_save is None else bool(force_save)
        if should_save:
            self.store.save(self._state)

    # ------------------------------------------------------------------
    # Read-only properties & display views
    # ------------------------------------------------------------------

    @property
    def state(self) -> OrdersState:
        return self._state

    @property
    def active_order(self) -> Order | None:
        return self._state.active_order

    @property
    def paused_orders(self) -> tuple[Order, ...]:
        """All paused in-progress orders (most recently paused first)."""
        items: list[Order] = []
        if self._state.active_order is not None and self._state.active_order.status == OrderStatus.PAUSED:
            items.append(self._state.active_order)
        items.extend(self._state.paused_orders)
        return tuple(items)

    @property
    def in_progress_orders(self) -> tuple[Order, ...]:
        """All in-progress orders (running first, then paused newest-first)."""
        items: list[Order] = []
        if self._state.active_order is not None:
            items.append(self._state.active_order)
        items.extend(self._state.paused_orders)
        return tuple(items)

    @property
    def queued_orders(self) -> tuple[Order, ...]:
        return tuple(self._state.queued_orders)

    @property
    def completed_history(self) -> tuple[CompletedOrderSnapshot, ...]:
        return tuple(self._state.completed_history)

    @property
    def cancelled_orders(self) -> tuple[Order, ...]:
        return tuple(self._state.cancelled_orders)

    @property
    def history_orders(self) -> tuple[Order | CompletedOrderSnapshot, ...]:
        """All finished orders strictly in History (completed + cancelled)."""
        return tuple(
            rec for rec in (
                *reversed(self._state.completed_history),
                *reversed(self._state.cancelled_orders),
            )
        )

    @property
    def last_seen_event_id(self) -> str | None:
        return self._state.last_seen_event_id

    @property
    def processed_event_ids(self) -> tuple[str, ...]:
        return tuple(self._state.seen_event_ids)

    @property
    def seen_event_count(self) -> int:
        return len(self._seen_set)

    def current_elapsed_seconds(self, *, now: datetime | None = None) -> float:
        """Return live active farming seconds for the current order, or 0.0 if idle."""
        order = self._state.active_order
        if order is None:
            return 0.0
        return order.current_elapsed_seconds(now=self._now(now))

    def heartbeat(self, *, now: datetime | None = None, save: bool | None = None) -> float:
        """Bank active farming duration up to ``now`` while keeping the order running."""
        order = self._state.active_order
        if order is None:
            return 0.0
        now_dt = self._now(now)
        if order.status == OrderStatus.ACTIVE:
            self._bank_active_elapsed(order, now_dt, keep_running=True)
            order.updated_at = _utc_iso(now_dt)
            self._touch_and_maybe_save(now=now_dt, force_save=save)
        return order.elapsed_seconds

    def suspend_for_shutdown(
        self,
        *,
        now: datetime | None = None,
        pause: bool = False,
    ) -> Order | None:
        """Bank active farming duration on clean app/game exit without resetting the order."""
        order = self._state.active_order
        if order is None:
            return None
        now_dt = self._now(now)
        stamp = _utc_iso(now_dt)
        if order.status == OrderStatus.ACTIVE:
            self._bank_active_elapsed(order, now_dt, keep_running=False)
            if pause:
                order.status = OrderStatus.PAUSED
                order.paused_at = stamp
            order.updated_at = stamp
            self._touch_and_maybe_save(now=now_dt, force_save=True)
        return order

    def has_seen_event(self, event_key: str) -> bool:
        return event_key in self._seen_set

    def get_order(self, order_id: str) -> Order | None:
        if self._state.active_order is not None and self._state.active_order.order_id == order_id:
            return self._state.active_order
        for item in self._state.paused_orders:
            if item.order_id == order_id:
                return item
        for item in self._state.queued_orders:
            if item.order_id == order_id:
                return item
        for item in self._state.cancelled_orders:
            if item.order_id == order_id:
                return item
        return None

    def active_display(
        self,
        *,
        streamer_mode: bool = False,
        mask_customer_name_in_streamer_mode: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        if self._state.active_order is None:
            return None
        return format_order_display(
            self._state.active_order,
            streamer_mode=streamer_mode,
            mask_customer_name_in_streamer_mode=mask_customer_name_in_streamer_mode,
            now=self._now(now),
        )

    def queue_display(
        self,
        *,
        streamer_mode: bool = False,
        mask_customer_name_in_streamer_mode: bool = False,
    ) -> list[dict[str, Any]]:
        return [
            format_order_display(
                order,
                streamer_mode=streamer_mode,
                mask_customer_name_in_streamer_mode=mask_customer_name_in_streamer_mode,
            )
            for order in self._state.queued_orders
        ]

    def history_display(
        self,
        *,
        streamer_mode: bool = False,
        mask_customer_name_in_streamer_mode: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        items = list(reversed(self._state.completed_history))
        if limit is not None:
            items = items[: max(0, int(limit))]
        return [
            format_order_display(
                snap,
                streamer_mode=streamer_mode,
                mask_customer_name_in_streamer_mode=mask_customer_name_in_streamer_mode,
            )
            for snap in items
        ]

    def summary(
        self,
        *,
        streamer_mode: bool = False,
        mask_customer_name_in_streamer_mode: bool = False,
    ) -> dict[str, Any]:
        return {
            "schema_version": self._state.schema_version,
            "next_order_seq": self._state.next_order_seq,
            "active_order": self.active_display(
                streamer_mode=streamer_mode,
                mask_customer_name_in_streamer_mode=mask_customer_name_in_streamer_mode,
            ),
            "queued_count": len(self._state.queued_orders),
            "completed_count": len(self._state.completed_history),
            "cancelled_count": len(self._state.cancelled_orders),
            "categories": self.category_totals(include_active=True, include_completed=True),
            "last_seen_event_id": self._state.last_seen_event_id,
            "seen_event_count": len(self._seen_set),
            "updated_at": self._state.updated_at,
        }

    def filter_orders(
        self,
        *,
        status: str | OrderStatus | Iterable[str | OrderStatus] | None = None,
        query: str | None = None,
        category: str | None = None,
        batch_id: str | None = None,
        date_key: str | None = None,
        tz: tzinfo | None = None,
    ) -> list[Order | CompletedOrderSnapshot]:
        """Pure filter/search helper over active, queued, completed, and cancelled orders.

        ``status`` accepts ``None``/``"all"``, group aliases (``"current"``,
        ``"open"``, ``"history"``), a single :class:`OrderStatus`/string, or an
        iterable of statuses. ``query`` matches case-insensitively against
        ``order_code``, ``order_id``, ``customer_name``, ``customer_uid``,
        ``batch_id``, and ``note``.
        """
        allowed_statuses: set[OrderStatus] | None = None
        if status is not None:
            raw_tokens: list[str | OrderStatus] = (
                [status] if isinstance(status, (str, OrderStatus)) else list(status)
            )
            allowed_statuses = set()
            for token in raw_tokens:
                if isinstance(token, OrderStatus):
                    allowed_statuses.add(token)
                    continue
                norm = _normalize_token(token)
                if norm == "all":
                    allowed_statuses = None
                    break
                if norm in ("current", "in_progress"):
                    allowed_statuses.update((OrderStatus.ACTIVE, OrderStatus.PAUSED))
                elif norm == "open":
                    allowed_statuses.update((OrderStatus.ACTIVE, OrderStatus.PAUSED, OrderStatus.QUEUED))
                elif norm == "history":
                    allowed_statuses.update((OrderStatus.COMPLETED, OrderStatus.CANCELLED))
                else:
                    try:
                        allowed_statuses.add(OrderStatus(norm))
                    except ValueError as exc:
                        raise OrderError(f"unsupported order status filter: {token!r}") from exc

        cat_filter = require_fauna_category(category) if category is not None else None
        batch_filter = batch_id.strip() if isinstance(batch_id, str) and batch_id.strip() else None
        date_filter = date_key.strip() if isinstance(date_key, str) and date_key.strip() else None
        q = query.strip().casefold() if isinstance(query, str) and query.strip() else None
        q_code = format_order_code(_parse_order_code_seq(q)) if q is not None and _parse_order_code_seq(q) is not None else None

        matched: list[Order | CompletedOrderSnapshot] = []
        for rec in self._all_records():
            if allowed_statuses is not None and rec.status not in allowed_statuses:
                continue
            if cat_filter is not None and cat_filter not in rec.targets:
                continue
            if batch_filter is not None and rec.batch_id != batch_filter:
                continue
            if date_filter is not None and self._record_date_key(rec, tz) != date_filter:
                continue
            if q is not None:
                if q.startswith("#") and q_code is not None:
                    hit = rec.order_code == q_code
                else:
                    haystacks = (
                        rec.order_code,
                        rec.order_id,
                        rec.customer_name or "",
                        rec.customer_uid or "",
                        rec.assignee or "",
                        rec.batch_id or "",
                        rec.note or "",
                    )
                    hit = (q_code is not None and rec.order_code == q_code) or any(
                        q in field.casefold() for field in haystacks if field
                    )
                if not hit:
                    continue
            matched.append(rec)
        return matched

    def search_orders(
        self,
        query: str,
        *,
        status: str | OrderStatus | Iterable[str | OrderStatus] | None = None,
    ) -> list[Order | CompletedOrderSnapshot]:
        """Search orders by ``customer_name``, ``customer_uid``, ``order_code``, ``order_id``, or ``note``."""
        return self.filter_orders(status=status, query=query)

    def list_orders_display(
        self,
        *,
        status: str | OrderStatus | Iterable[str | OrderStatus] | None = None,
        query: str | None = None,
        category: str | None = None,
        batch_id: str | None = None,
        date_key: str | None = None,
        tz: tzinfo | None = None,
        streamer_mode: bool = False,
        mask_customer_name_in_streamer_mode: bool = False,
    ) -> list[dict[str, Any]]:
        """Filter/search orders and project them into Streamer-Mode-safe display dicts."""
        return [
            format_order_display(
                rec,
                streamer_mode=streamer_mode,
                mask_customer_name_in_streamer_mode=mask_customer_name_in_streamer_mode,
            )
            for rec in self.filter_orders(
                status=status,
                query=query,
                category=category,
                batch_id=batch_id,
                date_key=date_key,
                tz=tz,
            )
        ]

    def category_totals(
        self,
        *,
        include_active: bool = True,
        include_queued: bool = False,
        include_completed: bool = True,
        include_cancelled: bool = False,
        date_key: str | None = None,
        tz: tzinfo | None = None,
    ) -> dict[str, dict[str, int]]:
        """Aggregate per-category order/target/count/actual_count totals."""
        totals: dict[str, dict[str, int]] = {
            cat: {
                "orders": 0,
                "completed_categories": 0,
                "target": 0,
                "count": 0,
                "actual_count": 0,
                "overflow": 0,
            }
            for cat in FAUNA_CATEGORY_KEYS
        }
        records: list[Order | CompletedOrderSnapshot] = []
        if include_active and self._state.active_order is not None:
            records.append(self._state.active_order)
        if include_queued:
            records.extend(self._state.queued_orders)
        if include_completed:
            records.extend(self._state.completed_history)
        if include_cancelled:
            records.extend(self._state.cancelled_orders)

        date_filter = date_key.strip() if isinstance(date_key, str) and date_key.strip() else None
        for rec in records:
            if date_filter is not None and self._record_date_key(rec, tz) != date_filter:
                continue
            progs = rec.categories if isinstance(rec, CompletedOrderSnapshot) else tuple(rec.categories.values())
            for prog in progs:
                bucket = totals[prog.category]
                bucket["orders"] += 1
                if prog.completed:
                    bucket["completed_categories"] += 1
                bucket["target"] += prog.target
                bucket["count"] += prog.count
                bucket["actual_count"] += prog.actual_count
                bucket["overflow"] += prog.overflow
        return totals

    def daily_summary(
        self,
        *,
        date_key: str | None = None,
        now: datetime | None = None,
        tz: tzinfo | None = None,
    ) -> dict[str, Any]:
        """Compute daily order & per-category catch totals for a ``YYYY-MM-DD`` date."""
        target_tz = tz if tz is not None else timezone.utc
        day = (
            date_key.strip()
            if isinstance(date_key, str) and date_key.strip()
            else self._now(now).astimezone(target_tz).date().isoformat()
        )
        completed_today = [
            snap for snap in self._state.completed_history
            if self._date_key_for_iso(snap.completed_at, target_tz) == day
        ]
        cancelled_today = [
            order for order in self._state.cancelled_orders
            if self._date_key_for_iso(order.cancelled_at or order.updated_at, target_tz) == day
        ]
        created_today = sum(
            1
            for rec in self._all_records()
            if self._date_key_for_iso(rec.created_at, target_tz) == day
        )
        active_today = (
            self._state.active_order is not None
            and self._record_date_key(self._state.active_order, target_tz) == day
        )
        per_category = self.category_totals(
            include_active=active_today,
            include_queued=False,
            include_completed=True,
            include_cancelled=False,
            date_key=day,
            tz=target_tz,
        )
        return {
            "date_key": day,
            "created_orders": created_today,
            "completed_orders": len(completed_today),
            "cancelled_orders": len(cancelled_today),
            "active_order_included": active_today,
            "queued_count": len(self._state.queued_orders),
            "categories": per_category,
            "totals": {
                "target": sum(bucket["target"] for bucket in per_category.values()),
                "count": sum(bucket["count"] for bucket in per_category.values()),
                "actual_count": sum(bucket["actual_count"] for bucket in per_category.values()),
                "overflow": sum(bucket["overflow"] for bucket in per_category.values()),
            },
        }

    # ------------------------------------------------------------------
    # Persistence control
    # ------------------------------------------------------------------

    def save(self) -> Path:
        return self.store.save(self._state)

    def reload(self) -> OrdersState:
        self._state = self.store.load()
        self._seen_set = dict.fromkeys(self._state.seen_event_ids)
        self._trim_seen_events()
        self._recover_active_timing_on_load()
        return self._state

    # ------------------------------------------------------------------
    # Order creation & queue management
    # ------------------------------------------------------------------

    def create_order_batch(
        self,
        targets: Mapping[str, int],
        *,
        order_count: int = 1,
        customer_name: str | None = None,
        customer_uid: str | None = None,
        assignee: str | None = None,
        note: str | None = None,
        start_immediately: bool = False,
        now: datetime | None = None,
    ) -> list[Order]:
        """Create a batch of ``order_count`` queued orders with independent targets."""
        canonical_targets = normalize_targets(targets)
        count = _require_positive_int(order_count, "order_count")
        now_dt = self._now(now)
        if start_immediately and self._state.active_order is not None:
            self._park_active_order_as_paused(now_dt=now_dt)

        stamp = _utc_iso(now_dt)
        batch_id = self._new_id("batch") if count > 1 else None
        created: list[Order] = []
        for idx in range(1, count + 1):
            categories = {
                cat: CategoryProgress(category=cat, target=target)
                for cat, target in canonical_targets.items()
            }
            order = Order(
                order_id=self._new_id("ord"),
                order_code=self._next_order_code(),
                categories=categories,
                status=OrderStatus.QUEUED,
                customer_name=customer_name,
                customer_uid=customer_uid,
                assignee=assignee,
                note=note,
                batch_id=batch_id,
                batch_index=idx,
                batch_total=count,
                created_at=stamp,
                updated_at=stamp,
            )
            self._state.queued_orders.append(order)
            created.append(order)

        if start_immediately:
            first_new_index = len(self._state.queued_orders) - len(created)
            self._activate_queued_index(first_new_index, now=now)

        self._touch_and_maybe_save(now=now)
        return created

    def create_order(
        self,
        targets: Mapping[str, int],
        *,
        customer_name: str | None = None,
        customer_uid: str | None = None,
        assignee: str | None = None,
        note: str | None = None,
        start_immediately: bool = False,
        now: datetime | None = None,
    ) -> Order:
        """Create a single queued farming order."""
        return self.create_order_batch(
            targets,
            order_count=1,
            customer_name=customer_name,
            customer_uid=customer_uid,
            assignee=assignee,
            note=note,
            start_immediately=start_immediately,
            now=now,
        )[0]

    def _activate_queued_index(self, index: int, *, now: datetime | None = None) -> Order:
        if self._state.active_order is not None:
            raise OrderStateError("an order is already active or paused; finish or cancel it first")
        order = self._state.queued_orders.pop(index)
        stamp = self._now_iso(now)
        # Strict no-carryover guarantee: every started order always begins at 0.
        for prog in order.categories.values():
            prog.reset()
        order.undo_stack.clear()
        order.status = OrderStatus.ACTIVE
        order.started_at = stamp
        order.paused_at = None
        order.paused_seconds = 0.0
        order.elapsed_seconds = 0.0
        order.active_segment_started_at = stamp
        order.last_heartbeat_at = stamp
        order.completed_at = None
        order.completion_reason = None
        order.cancelled_at = None
        order.cancel_reason = None
        order.updated_at = stamp
        self._state.active_order = order
        return order

    def _park_active_order_as_paused(self, *, now_dt: datetime) -> Order | None:
        """Auto-pause any currently running/paused active_order and move it into ``paused_orders``."""
        cur = self._state.active_order
        if cur is None:
            return None
        stamp = _utc_iso(now_dt)
        if cur.status == OrderStatus.ACTIVE:
            self._bank_active_elapsed(cur, now_dt, keep_running=False)
            cur.status = OrderStatus.PAUSED
            cur.paused_at = stamp
            cur.updated_at = stamp
        self._state.active_order = None
        self._state.paused_orders.insert(0, cur)
        return cur

    def start_next_order(self, *, now: datetime | None = None) -> Order | None:
        """Explicitly start the next queued order from 0 (manual-next rule)."""
        if self._state.active_order is not None:
            raise OrderStateError("an order is already active or paused; finish or cancel it first")
        if not self._state.queued_orders:
            return None
        order = self._activate_queued_index(0, now=now)
        self._touch_and_maybe_save(now=now)
        return order

    def start_order(self, order_id: str, *, now: datetime | None = None) -> Order:
        """Start a queued order or resume a paused order, auto-pausing any currently running order."""
        now_dt = self._now(now)
        # If target is already active/paused in active_order slot:
        if self._state.active_order is not None and self._state.active_order.order_id == order_id:
            if self._state.active_order.status == OrderStatus.PAUSED:
                return self.resume_active_order(now=now_dt)
            return self._state.active_order
        # If target is in paused_orders: auto-pause current active_order and resume target
        for idx, paused in enumerate(self._state.paused_orders):
            if paused.order_id == order_id:
                return self.resume_order(order_id, now=now_dt)
        # If target is in queued_orders: auto-pause current active_order and start target from 0
        for idx, order in enumerate(self._state.queued_orders):
            if order.order_id == order_id:
                self._park_active_order_as_paused(now_dt=now_dt)
                started = self._activate_queued_index(idx, now=now_dt)
                self._touch_and_maybe_save(now=now_dt)
                return started
        if self.get_order(order_id) is not None or any(
            s.order_id == order_id for s in self._state.completed_history
        ):
            raise OrderStateError(f"order {order_id!r} cannot be started")
        raise OrderNotFoundError(order_id)

    def pause_order(self, order_id: str, *, now: datetime | None = None) -> Order:
        """Pause a specific running order by ``order_id``."""
        if self._state.active_order is not None and self._state.active_order.order_id == order_id:
            return self.pause_active_order(now=now)
        if any(o.order_id == order_id for o in self._state.paused_orders):
            raise OrderStateError(f"order {order_id!r} is already paused")
        if self.get_order(order_id) is not None or any(
            s.order_id == order_id for s in self._state.completed_history
        ):
            raise OrderStateError(f"order {order_id!r} is not running and cannot be paused")
        raise OrderNotFoundError(order_id)

    def resume_order(self, order_id: str, *, now: datetime | None = None) -> Order:
        """Resume any paused order by ``order_id``, auto-pausing any currently running order."""
        now_dt = self._now(now)
        if self._state.active_order is not None and self._state.active_order.order_id == order_id:
            return self.resume_active_order(now=now_dt)
        for idx, paused in enumerate(self._state.paused_orders):
            if paused.order_id == order_id:
                target = self._state.paused_orders.pop(idx)
                self._park_active_order_as_paused(now_dt=now_dt)
                self._settle_pause_duration(target, now_dt)
                stamp = _utc_iso(now_dt)
                target.status = OrderStatus.ACTIVE
                target.active_segment_started_at = stamp
                target.last_heartbeat_at = stamp
                target.updated_at = stamp
                self._state.active_order = target
                self._touch_and_maybe_save(now=now_dt)
                return target
        if self.get_order(order_id) is not None or any(
            s.order_id == order_id for s in self._state.completed_history
        ):
            raise OrderStateError(f"order {order_id!r} is not paused and cannot be resumed")
        raise OrderNotFoundError(order_id)

    def _require_active(self) -> Order:
        if self._state.active_order is None:
            raise OrderStateError("no active or paused order")
        return self._state.active_order

    def _settle_pause_duration(self, order: Order, now_dt: datetime) -> None:
        if order.paused_at is not None:
            paused_dt = _parse_iso(order.paused_at)
            if paused_dt is not None:
                order.paused_seconds = round(
                    order.paused_seconds + max(0.0, (now_dt - paused_dt).total_seconds()),
                    3,
                )
            order.paused_at = None

    def pause_active_order(self, *, now: datetime | None = None) -> Order:
        """Pause the currently active order so incoming catches and elapsed time pause."""
        order = self._require_active()
        if order.status != OrderStatus.ACTIVE:
            raise OrderStateError("active order is already paused")
        now_dt = self._now(now)
        self._bank_active_elapsed(order, now_dt, keep_running=False)
        stamp = _utc_iso(now_dt)
        order.status = OrderStatus.PAUSED
        order.paused_at = stamp
        order.updated_at = stamp
        self._touch_and_maybe_save(now=now_dt)
        return order

    def resume_active_order(self, *, now: datetime | None = None) -> Order:
        """Resume a paused order and begin a fresh active timing segment."""
        order = self._require_active()
        if order.status != OrderStatus.PAUSED:
            raise OrderStateError("active order is not paused")
        now_dt = self._now(now)
        self._settle_pause_duration(order, now_dt)
        stamp = _utc_iso(now_dt)
        order.status = OrderStatus.ACTIVE
        order.active_segment_started_at = stamp
        order.last_heartbeat_at = stamp
        order.updated_at = stamp
        self._touch_and_maybe_save(now=now_dt)
        return order

    def _finalize_active_as_completed(
        self,
        *,
        now_dt: datetime,
        reason: str,
    ) -> CompletedOrderSnapshot:
        order = self._require_active()
        if order.status == OrderStatus.ACTIVE:
            self._bank_active_elapsed(order, now_dt, keep_running=False)
        else:
            self._settle_pause_duration(order, now_dt)
        stamp = _utc_iso(now_dt)
        order.status = OrderStatus.COMPLETED
        order.completed_at = stamp
        order.completion_reason = reason
        order.updated_at = stamp
        snapshot = CompletedOrderSnapshot.from_order(order)
        self._state.completed_history.append(snapshot)
        if len(self._state.completed_history) > self._max_history_items:
            del self._state.completed_history[:-self._max_history_items]
        # Strict manual-next rule: STOP counting and leave active_order=None.
        self._state.active_order = None
        return snapshot

    def complete_active_order(
        self,
        *,
        now: datetime | None = None,
        reason: str = "manual",
    ) -> CompletedOrderSnapshot:
        """Manually complete the active/paused order and snapshot it to history."""
        now_dt = self._now(now)
        snapshot = self._finalize_active_as_completed(now_dt=now_dt, reason=reason)
        self._touch_and_maybe_save(now=now_dt)
        return snapshot

    def complete_order(
        self,
        order_id: str,
        *,
        now: datetime | None = None,
        reason: str = "manual",
    ) -> CompletedOrderSnapshot:
        """Manually complete any non-terminal order (active, paused, OR queued) by ``order_id``."""
        now_dt = self._now(now)
        if self._state.active_order is not None and self._state.active_order.order_id == order_id:
            return self.complete_active_order(now=now_dt, reason=reason)
        for idx, paused in enumerate(self._state.paused_orders):
            if paused.order_id == order_id:
                order = self._state.paused_orders.pop(idx)
                self._settle_pause_duration(order, now_dt)
                stamp = _utc_iso(now_dt)
                order.status = OrderStatus.COMPLETED
                order.completed_at = stamp
                order.completion_reason = reason
                order.updated_at = stamp
                snapshot = CompletedOrderSnapshot.from_order(order)
                self._state.completed_history.append(snapshot)
                if len(self._state.completed_history) > self._max_history_items:
                    del self._state.completed_history[:-self._max_history_items]
                self._touch_and_maybe_save(now=now_dt)
                return snapshot
        for idx, queued in enumerate(self._state.queued_orders):
            if queued.order_id == order_id:
                order = self._state.queued_orders.pop(idx)
                stamp = _utc_iso(now_dt)
                order.status = OrderStatus.COMPLETED
                order.completed_at = stamp
                order.completion_reason = reason
                order.updated_at = stamp
                snapshot = CompletedOrderSnapshot.from_order(order)
                self._state.completed_history.append(snapshot)
                if len(self._state.completed_history) > self._max_history_items:
                    del self._state.completed_history[:-self._max_history_items]
                self._touch_and_maybe_save(now=now_dt)
                return snapshot
        if self.get_order(order_id) is not None or any(
            s.order_id == order_id for s in self._state.completed_history
        ):
            raise OrderStateError(f"order {order_id!r} is already finished and cannot be completed")
        raise OrderNotFoundError(order_id)

    def cancel_order(
        self,
        order_id: str | None = None,
        *,
        now: datetime | None = None,
        reason: str | None = None,
    ) -> Order:
        """Cancel the active/paused order (when ``order_id`` is None), any paused order, or a queued order."""
        now_dt = self._now(now)
        stamp = _utc_iso(now_dt)
        clean_reason = _clean_optional_text(reason, field_name="reason", max_length=200)

        if order_id is None or (
            self._state.active_order is not None and self._state.active_order.order_id == order_id
        ):
            order = self._require_active()
            if order.status == OrderStatus.ACTIVE:
                self._bank_active_elapsed(order, now_dt, keep_running=False)
            else:
                self._settle_pause_duration(order, now_dt)
            order.status = OrderStatus.CANCELLED
            order.cancelled_at = stamp
            order.cancel_reason = clean_reason
            order.updated_at = stamp
            self._state.active_order = None
            self._state.cancelled_orders.append(order)
            self._touch_and_maybe_save(now=now_dt)
            return order

        for idx, paused in enumerate(self._state.paused_orders):
            if paused.order_id == order_id:
                order = self._state.paused_orders.pop(idx)
                self._settle_pause_duration(order, now_dt)
                order.status = OrderStatus.CANCELLED
                order.cancelled_at = stamp
                order.cancel_reason = clean_reason
                order.updated_at = stamp
                self._state.cancelled_orders.append(order)
                self._touch_and_maybe_save(now=now_dt)
                return order

        for idx, queued in enumerate(self._state.queued_orders):
            if queued.order_id == order_id:
                order = self._state.queued_orders.pop(idx)
                order.status = OrderStatus.CANCELLED
                order.cancelled_at = stamp
                order.cancel_reason = clean_reason
                order.updated_at = stamp
                self._state.cancelled_orders.append(order)
                self._touch_and_maybe_save(now=now_dt)
                return order

        if any(o.order_id == order_id for o in self._state.cancelled_orders) or any(
            s.order_id == order_id for s in self._state.completed_history
        ):
            raise OrderStateError(f"order {order_id!r} is already finished and cannot be cancelled")
        raise OrderNotFoundError(order_id)

    def delete_queued_order(self, order_id: str) -> Order:
        """Permanently delete a pending (queued) order."""
        for idx, queued in enumerate(self._state.queued_orders):
            if queued.order_id == order_id:
                removed = self._state.queued_orders.pop(idx)
                self._touch_and_maybe_save()
                return removed
        if (
            (self._state.active_order is not None and self._state.active_order.order_id == order_id)
            or any(o.order_id == order_id for o in self._state.paused_orders)
            or any(o.order_id == order_id for o in self._state.cancelled_orders)
            or any(s.order_id == order_id for s in self._state.completed_history)
        ):
            raise OrderStateError(f"only queued orders can be deleted: {order_id!r}")
        raise OrderNotFoundError(order_id)

    def edit_order(
        self,
        order_id: str,
        *,
        targets: Mapping[str, int] | object = _UNSET,
        customer_name: str | None | object = _UNSET,
        customer_uid: str | None | object = _UNSET,
        assignee: str | None | object = _UNSET,
        note: str | None | object = _UNSET,
        change_note: str | None = None,
        auto_complete_if_reached: bool = True,
        now: datetime | None = None,
    ) -> Order:
        """Edit targets and/or customer metadata on a queued, active, or paused order.

        For active/paused orders:
        - Kept categories preserve their existing ``actual_count`` and update
          clamped ``count = min(new_target, actual_count)`` (e.g. ``64/100`` -> ``64/1000``).
        - Removed categories are dropped cleanly (and their undo entries pruned).
        - Newly enabled categories start strictly at ``0``.
        - A structured audit entry is appended to ``order.change_log``.
        """
        target_order: Order | None = None
        is_active_slot = False
        if self._state.active_order is not None and self._state.active_order.order_id == order_id:
            target_order = self._state.active_order
            is_active_slot = True
        else:
            for paused in self._state.paused_orders:
                if paused.order_id == order_id:
                    target_order = paused
                    break
            if target_order is None:
                for queued in self._state.queued_orders:
                    if queued.order_id == order_id:
                        target_order = queued
                        break
        if target_order is None:
            if any(o.order_id == order_id for o in self._state.cancelled_orders) or any(
                s.order_id == order_id for s in self._state.completed_history
            ):
                raise OrderStateError(f"completed or cancelled orders cannot be edited: {order_id!r}")
            raise OrderNotFoundError(order_id)

        now_dt = self._now(now)
        stamp = _utc_iso(now_dt)
        added: dict[str, int] = {}
        removed: dict[str, dict[str, int]] = {}
        updated: dict[str, dict[str, int]] = {}
        summary_parts: list[str] = []

        if targets is not _UNSET:
            canonical_targets = normalize_targets(targets)  # type: ignore[arg-type]
            old_categories = target_order.categories
            new_categories: dict[str, CategoryProgress] = {}

            for cat, old_prog in old_categories.items():
                if cat not in canonical_targets:
                    removed[cat] = {
                        "target": old_prog.target,
                        "count": old_prog.count,
                        "actual_count": old_prog.actual_count,
                    }
                    summary_parts.append(f"removed {cat} ({old_prog.count}/{old_prog.target})")

            for cat, new_target in canonical_targets.items():
                if cat in old_categories:
                    old_prog = old_categories[cat]
                    kept_actual = old_prog.actual_count
                    kept_count = min(new_target, kept_actual)
                    now_completed = kept_count >= new_target
                    kept_completed_at = (
                        (old_prog.completed_at or stamp) if now_completed else None
                    )
                    new_categories[cat] = CategoryProgress(
                        category=cat,
                        target=new_target,
                        count=kept_count,
                        actual_count=kept_actual,
                        completed=now_completed,
                        completed_at=kept_completed_at,
                    )
                    if old_prog.target != new_target:
                        updated[cat] = {
                            "old_target": old_prog.target,
                            "new_target": new_target,
                            "count": kept_count,
                            "actual_count": kept_actual,
                        }
                        summary_parts.append(f"{cat} {old_prog.target}->{new_target} (kept {kept_count})")
                else:
                    new_categories[cat] = CategoryProgress(category=cat, target=new_target)
                    added[cat] = new_target
                    summary_parts.append(f"added {cat} (0/{new_target})")

            target_order.categories = new_categories
            if removed and target_order.undo_stack:
                target_order.undo_stack = [
                    entry for entry in target_order.undo_stack if entry.category in new_categories
                ]

        if customer_name is not _UNSET:
            target_order.customer_name = _clean_optional_text(
                customer_name, field_name="customer_name", max_length=120
            )
        if customer_uid is not _UNSET:
            target_order.customer_uid = _clean_optional_uid(customer_uid)
        if assignee is not _UNSET:
            target_order.assignee = _clean_optional_text(
                assignee, field_name="assignee", max_length=120
            )
        if note is not _UNSET:
            target_order.note = _clean_optional_text(note, field_name="note", max_length=500)

        clean_change_note = _clean_optional_text(change_note, field_name="change_note", max_length=256)
        if added or removed or updated or clean_change_note:
            target_order.change_log.append({
                "at": stamp,
                "status": target_order.status.value,
                "added": added,
                "removed": removed,
                "updated": updated,
                "summary": clean_change_note or "; ".join(summary_parts),
            })

        target_order.updated_at = stamp
        if (
            is_active_slot
            and auto_complete_if_reached
            and target_order.status == OrderStatus.ACTIVE
            and target_order.all_targets_reached
        ):
            self._finalize_active_as_completed(now_dt=now_dt, reason="auto_target_reached")

        self._touch_and_maybe_save(now=now_dt)
        return target_order

    def edit_pending_order(
        self,
        order_id: str,
        *,
        targets: Mapping[str, int] | object = _UNSET,
        customer_name: str | None | object = _UNSET,
        customer_uid: str | None | object = _UNSET,
        assignee: str | None | object = _UNSET,
        note: str | None | object = _UNSET,
        change_note: str | None = None,
        now: datetime | None = None,
    ) -> Order:
        """Edit targets and/or customer metadata on a strictly queued (pending) order."""
        if not any(q.order_id == order_id for q in self._state.queued_orders):
            if (
                (self._state.active_order is not None and self._state.active_order.order_id == order_id)
                or any(o.order_id == order_id for o in self._state.cancelled_orders)
                or any(s.order_id == order_id for s in self._state.completed_history)
            ):
                raise OrderStateError(f"only queued orders can be edited via edit_pending_order: {order_id!r}")
            raise OrderNotFoundError(order_id)
        return self.edit_order(
            order_id,
            targets=targets,
            customer_name=customer_name,
            customer_uid=customer_uid,
            assignee=assignee,
            note=note,
            change_note=change_note,
            now=now,
        )

    def reorder_queued_order(self, order_id: str, new_index: int) -> list[Order]:
        """Move a queued order to a new zero-based position in the queue."""
        if isinstance(new_index, bool) or not isinstance(new_index, int):
            raise OrderError("new_index must be an integer")
        for idx, queued in enumerate(self._state.queued_orders):
            if queued.order_id == order_id:
                order = self._state.queued_orders.pop(idx)
                bounded = max(0, min(len(self._state.queued_orders), new_index))
                self._state.queued_orders.insert(bounded, order)
                self._touch_and_maybe_save()
                return list(self._state.queued_orders)
        raise OrderNotFoundError(order_id)

    def undo_last_catch(
        self,
        *,
        now: datetime | None = None,
        allow_replay: bool = False,
    ) -> Order:
        """Undo the most recent catch/adjustment on the current active or paused order."""
        order = self._require_active()
        if not order.undo_stack:
            raise OrderStateError("no recorded catch to undo on the active order")
        entry = order.undo_stack.pop()
        prog = order.categories.get(entry.category)
        if prog is None:
            raise OrderStateError(f"undo category {entry.category!r} missing from active order")
        prog.count = entry.prev_count
        prog.actual_count = entry.prev_actual_count
        prog.completed = entry.prev_completed
        prog.completed_at = entry.prev_completed_at
        if allow_replay and entry.event_key:
            self._seen_set.pop(entry.event_key, None)
            self._state.seen_event_ids = list(self._seen_set.keys())
        order.updated_at = self._now_iso(now)
        self._touch_and_maybe_save(now=now)
        return order

    def reset_active_order_counts(self, *, now: datetime | None = None) -> Order:
        """Reset all category counts on the current active or paused order to 0."""
        order = self._require_active()
        for prog in order.categories.values():
            prog.reset()
        order.undo_stack.clear()
        order.updated_at = self._now_iso(now)
        self._touch_and_maybe_save(now=now)
        return order

    def reset_order(self, order_id: str, *, now: datetime | None = None) -> Order:
        """Reset all category counts on any running or paused order by ``order_id``."""
        if self._state.active_order is not None and self._state.active_order.order_id == order_id:
            return self.reset_active_order_counts(now=now)
        for paused in self._state.paused_orders:
            if paused.order_id == order_id:
                for prog in paused.categories.values():
                    prog.reset()
                paused.undo_stack.clear()
                paused.updated_at = self._now_iso(now)
                self._touch_and_maybe_save(now=now)
                return paused
        if self.get_order(order_id) is not None or any(
            s.order_id == order_id for s in self._state.completed_history
        ):
            raise OrderStateError(f"order {order_id!r} is not in progress and cannot be reset")
        raise OrderNotFoundError(order_id)

    def adjust_active_count(
        self,
        category: str,
        delta: int,
        *,
        now: datetime | None = None,
    ) -> tuple[Order, CompletedOrderSnapshot | None]:
        """Manually adjust a category count on the active/paused order by ``delta``.

        Positive adjustments respect clamping and auto-complete if all targets
        are reached (when active); negative adjustments clamp at 0.
        """
        order = self._require_active()
        cat = require_fauna_category(category)
        if isinstance(delta, bool) or not isinstance(delta, int) or delta == 0:
            raise OrderError("delta must be a non-zero integer")
        prog = order.categories.get(cat)
        if prog is None:
            raise OrderError(f"category {cat!r} is not part of active order {order.order_id!r}")

        now_dt = self._now(now)
        if order.status == OrderStatus.ACTIVE:
            self._bank_active_elapsed(order, now_dt, keep_running=True)
        stamp = _utc_iso(now_dt)
        entry = OrderUndoEntry(
            category=cat,
            delta=delta,
            prev_count=prog.count,
            prev_actual_count=prog.actual_count,
            prev_completed=prog.completed,
            prev_completed_at=prog.completed_at,
            event_key=None,
            recorded_at=stamp,
        )
        if delta > 0:
            prog.apply_catch(delta, at=stamp)
        else:
            new_actual = max(0, prog.actual_count + delta)
            prog.actual_count = new_actual
            prog.count = min(prog.target, new_actual)
            if prog.count < prog.target:
                prog.completed = False
                prog.completed_at = None
        order.undo_stack.append(entry)
        order.updated_at = stamp

        snapshot: CompletedOrderSnapshot | None = None
        if order.all_targets_reached:
            snapshot = self._finalize_active_as_completed(now_dt=now_dt, reason="auto_target_reached")
        self._touch_and_maybe_save(now=now_dt)
        return order, snapshot

    # ------------------------------------------------------------------
    # Idempotent Event Ledger ingestion
    # ------------------------------------------------------------------

    def _ingest_one(
        self,
        event: Any,
        *,
        event_key: str | None = None,
        now: datetime | None = None,
    ) -> tuple[EventIngestionResult, bool]:
        verified_local = _event_field(event, "verified_local", True)
        if verified_local is False:
            key = resolve_event_key(event, explicit_key=event_key) if (
                event_key is not None or _event_field(event, "event_id") is not None
            ) else "unverified"
            return (
                EventIngestionResult(
                    event_key=key,
                    category=None,
                    delta=0,
                    applied=False,
                    duplicate=False,
                    reason="unverified",
                ),
                False,
            )

        category = resolve_event_category(event)
        if category is None:
            key = (
                resolve_event_key(event, explicit_key=event_key)
                if (event_key is not None or _event_field(event, "event_id") is not None)
                else "non_fauna"
            )
            return (
                EventIngestionResult(
                    event_key=key,
                    category=None,
                    delta=0,
                    applied=False,
                    duplicate=False,
                    reason="non_fauna",
                ),
                False,
            )

        key = resolve_event_key(event, explicit_key=event_key)
        if key in self._seen_set:
            return (
                EventIngestionResult(
                    event_key=key,
                    category=category,
                    delta=0,
                    applied=False,
                    duplicate=True,
                    reason="duplicate",
                    order_id=self._state.active_order.order_id if self._state.active_order else None,
                ),
                False,
            )

        qty = _resolve_event_quantity(event)
        if qty is None:
            self._mark_event_seen(key)
            return (
                EventIngestionResult(
                    event_key=key,
                    category=category,
                    delta=0,
                    applied=False,
                    duplicate=False,
                    reason="invalid_quantity",
                    order_id=self._state.active_order.order_id if self._state.active_order else None,
                ),
                True,
            )

        # Always mark valid fauna event as seen BEFORE deciding whether an order
        # can count it so that catches occurring while idle/paused/completed or
        # for unselected categories can NEVER bleed into a later order on replay.
        self._mark_event_seen(key)

        order = self._state.active_order
        if order is None:
            return (
                EventIngestionResult(
                    event_key=key,
                    category=category,
                    delta=0,
                    applied=False,
                    duplicate=False,
                    reason="no_active_order",
                ),
                True,
            )

        if order.status == OrderStatus.PAUSED:
            return (
                EventIngestionResult(
                    event_key=key,
                    category=category,
                    delta=0,
                    applied=False,
                    duplicate=False,
                    reason="order_paused",
                    order_id=order.order_id,
                ),
                True,
            )

        prog = order.categories.get(category)
        if prog is None:
            return (
                EventIngestionResult(
                    event_key=key,
                    category=category,
                    delta=0,
                    applied=False,
                    duplicate=False,
                    reason="category_not_in_order",
                    order_id=order.order_id,
                ),
                True,
            )

        now_dt = self._now(now)
        self._bank_active_elapsed(order, now_dt, keep_running=True)
        stamp = _utc_iso(now_dt)
        undo_entry = OrderUndoEntry(
            category=category,
            delta=qty,
            prev_count=prog.count,
            prev_actual_count=prog.actual_count,
            prev_completed=prog.completed,
            prev_completed_at=prog.completed_at,
            event_key=key,
            recorded_at=stamp,
        )
        prog.apply_catch(qty, at=stamp)
        order.undo_stack.append(undo_entry)
        order.updated_at = stamp

        completed_snapshot: CompletedOrderSnapshot | None = None
        order_completed = False
        reason = "counted"
        if order.all_targets_reached:
            completed_snapshot = self._finalize_active_as_completed(
                now_dt=now_dt,
                reason="auto_target_reached",
            )
            order_completed = True
            reason = "order_completed"

        return (
            EventIngestionResult(
                event_key=key,
                category=category,
                delta=qty,
                applied=True,
                duplicate=False,
                reason=reason,
                order_id=order.order_id,
                order_completed=order_completed,
                completed_snapshot=completed_snapshot,
            ),
            True,
        )

    def ingest_event(
        self,
        event: Any,
        *,
        event_key: str | None = None,
        now: datetime | None = None,
        save: bool | None = None,
    ) -> EventIngestionResult:
        """Idempotently ingest a single Event Ledger row or ``ActivityEvent``."""
        result, dirty = self._ingest_one(event, event_key=event_key, now=now)
        if dirty:
            self._touch_and_maybe_save(now=now, force_save=save)
        return result

    def reconcile_refined_event(
        self,
        prev_event: Any,
        new_event: Any,
        *,
        prev_event_key: str | None = None,
        new_event_key: str | None = None,
        now: datetime | None = None,
        save: bool | None = None,
    ) -> EventIngestionResult:
        """Reconcile an in-place prefix-refined event without undercounting or double-counting.

        Handles all category transitions cleanly:
        - non-fauna -> fauna (e.g. ``crops:garlic`` -> ``fish:shadow-bass``): ingests ``new_event`` (+1 once).
        - fauna -> same fauna category (e.g. ``fish:A`` -> ``fish:B``): marks ``new_key`` seen (+0 net).
        - fauna -> non-fauna or different fauna category: reverses ``prev_event``'s undo entry on the
          active/paused order if it was counted, then ingests ``new_event`` if it is fauna.
        """
        old_cat = resolve_event_category(prev_event)
        new_cat = resolve_event_category(new_event)
        old_key = (
            resolve_event_key(prev_event, explicit_key=prev_event_key)
            if (old_cat is not None or prev_event_key is not None or _event_field(prev_event, "event_id") is not None)
            else "non_fauna"
        )
        new_key = (
            resolve_event_key(new_event, explicit_key=new_event_key)
            if (new_cat is not None or new_event_key is not None or _event_field(new_event, "event_id") is not None)
            else "non_fauna"
        )

        # Case 1: non-fauna -> non-fauna
        if old_cat is None and new_cat is None:
            return EventIngestionResult(
                event_key=new_key,
                category=None,
                delta=0,
                applied=False,
                duplicate=False,
                reason="non_fauna",
            )

        # Case 2: non-fauna -> fauna (previously ignored by Orders; ingest cleanly once!)
        if old_cat is None and new_cat is not None:
            return self.ingest_event(new_event, event_key=new_event_key, now=now, save=save)

        # Case 3: same fauna category (e.g. fish A -> fish B) -> never double-count!
        if old_cat == new_cat:
            dirty = False
            if old_key in self._seen_set:
                if new_key not in self._seen_set:
                    self._mark_event_seen(new_key)
                    dirty = True
                if dirty:
                    self._touch_and_maybe_save(now=now, force_save=save)
                return EventIngestionResult(
                    event_key=new_key,
                    category=new_cat,
                    delta=0,
                    applied=False,
                    duplicate=True,
                    reason="refined_same_category",
                    order_id=self._state.active_order.order_id if self._state.active_order else None,
                )
            return self.ingest_event(new_event, event_key=new_event_key, now=now, save=save)

        # Case 4: fauna -> non-fauna OR fauna category X -> fauna category Y
        reversed_dirty = False
        reversed_delta = 0
        order = self._state.active_order
        if order is not None and old_key in self._seen_set:
            for idx in range(len(order.undo_stack) - 1, -1, -1):
                entry = order.undo_stack[idx]
                if entry.event_key == old_key and entry.category == old_cat:
                    prog = order.categories.get(old_cat)
                    if prog is not None:
                        order.undo_stack.pop(idx)
                        new_actual = max(0, prog.actual_count - entry.delta)
                        prog.actual_count = new_actual
                        prog.count = min(prog.target, new_actual)
                        if prog.count < prog.target:
                            prog.completed = False
                            prog.completed_at = None
                        order.updated_at = self._now_iso(now)
                        reversed_dirty = True
                        reversed_delta = -entry.delta
                    break

        if new_cat is None:
            if reversed_dirty:
                self._touch_and_maybe_save(now=now, force_save=save)
            return EventIngestionResult(
                event_key=new_key,
                category=old_cat,
                delta=reversed_delta,
                applied=reversed_dirty,
                duplicate=False,
                reason="refined_reversed_to_non_fauna" if reversed_dirty else "non_fauna",
                order_id=order.order_id if order is not None else None,
            )

        res, ingest_dirty = self._ingest_one(new_event, event_key=new_event_key, now=now)
        if reversed_dirty or ingest_dirty:
            self._touch_and_maybe_save(now=now, force_save=save)
        return res

    def ingest_events(
        self,
        events: Iterable[Any],
        *,
        now: datetime | None = None,
        save: bool | None = None,
    ) -> list[EventIngestionResult]:
        """Idempotently ingest an iterable of Event Ledger rows with a single atomic save."""
        results: list[EventIngestionResult] = []
        any_dirty = False
        for event in events:
            res, dirty = self._ingest_one(event, now=now)
            results.append(res)
            if dirty:
                any_dirty = True
        if any_dirty:
            self._touch_and_maybe_save(now=now, force_save=save)
        return results


__all__ = [
    "ORDERS_SCHEMA_VERSION",
    "ORDERS_FILE_NAME",
    "FAUNA_CATEGORY_KEYS",
    "FAUNA_CATEGORIES",
    "MIN_TARGET_COUNT",
    "QUICK_TARGET_MIN",
    "QUICK_TARGET_MAX",
    "QUICK_TARGET_PRESETS",
    "DEFAULT_MAX_SEEN_EVENT_IDS",
    "DEFAULT_MAX_HISTORY_ITEMS",
    "OrderError",
    "OrderStateError",
    "OrderNotFoundError",
    "UnsupportedOrderSchemaError",
    "OrderStatus",
    "CategoryProgress",
    "OrderUndoEntry",
    "Order",
    "CompletedOrderSnapshot",
    "EventIngestionResult",
    "OrdersState",
    "OrderStore",
    "OrderManager",
    "default_orders_path",
    "format_order_code",
    "normalize_fauna_category",
    "require_fauna_category",
    "normalize_targets",
    "resolve_event_category",
    "resolve_event_key",
    "mask_uid",
    "mask_customer_name",
    "format_order_display",
    "utcnow",
]
