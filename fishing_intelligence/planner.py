# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Read-only target planning from observed context and an owner catalog."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Any, Iterable, Mapping, Sequence

from .context import WaterContext
from .evidence import EvidenceDetection


NPK_FIELDS = ("N", "P", "K")


def _finite_number(value: Any) -> float | None:
    """Return an explicit finite number, never a guessed default."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def extract_npk(record: Mapping[str, Any] | None) -> dict[str, float | None] | None:
    """Extract an explicit N/P/K mapping from an owner payload.

    The importer preserves unknown planner fields in ``source_payload_json``.
    This helper only reads well-known nutrient keys and never supplies a zero
    for a missing nutrient, so a partial payload remains visibly incomplete.
    """

    if not isinstance(record, Mapping):
        return None
    candidates: list[Mapping[str, Any]] = [record]
    for key in ("npk", "NPK", "compost_npk", "compostNpk", "nutrients", "nutrient"):
        value = record.get(key)
        if isinstance(value, Mapping):
            candidates.insert(0, value)
    aliases = {
        "N": ("N", "n", "nitrogen"),
        "P": ("P", "p", "phosphorus"),
        "K": ("K", "k", "potassium"),
    }
    for candidate in candidates:
        values = {field: next((_finite_number(candidate.get(key)) for key in keys
                               if _finite_number(candidate.get(key)) is not None), None)
                  for field, keys in aliases.items()}
        if any(value is not None for value in values.values()):
            return values
    return None


def calculate_npk(contributions: Iterable[Mapping[str, Any]], *, target: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Calculate only from explicit compost quantities and nutrient values.

    ``contributions`` rows must provide both an explicit ``quantity`` and a
    complete N/P/K mapping (under ``npk`` or a supported payload key). Missing
    values are reported instead of being treated as zero. ``target`` is an
    optional caller-supplied requirement; it is never read from unrelated crop
    rows.
    """

    rows = [dict(row) for row in contributions]
    totals: dict[str, float | None] = {field: None for field in NPK_FIELDS}
    invalid: list[dict[str, Any]] = []
    used: list[dict[str, Any]] = []
    for index, row in enumerate(rows):
        quantity = _finite_number(row.get("quantity", row.get("amount")))
        npk = extract_npk(row)
        nutrient_values = {field: _finite_number(npk.get(field)) if isinstance(npk, Mapping) else None
                           for field in NPK_FIELDS}
        missing = [field for field, value in nutrient_values.items() if value is None]
        if quantity is None or quantity < 0 or missing:
            invalid.append({
                "index": index,
                "canonical_id": row.get("canonical_id"),
                "name": row.get("canonical_name", row.get("name")),
                "missing_fields": (["quantity"] if quantity is None or quantity < 0 else []) + missing,
            })
            continue
        for field, value in nutrient_values.items():
            totals[field] = (totals[field] or 0.0) + value * quantity
        used.append({"canonical_id": row.get("canonical_id"), "name": row.get("canonical_name", row.get("name")),
                     "quantity": quantity, "npk": nutrient_values})

    target_values = None
    if target is not None:
        target_values = {field: _finite_number(target.get(field)) for field in NPK_FIELDS}
        if any(value is None or value < 0 for value in target_values.values()):
            target_values = None
            invalid.append({"index": None, "missing_fields": ["target.N", "target.P", "target.K"]})
    deficits = None
    if target_values is not None and all(value is not None for value in totals.values()):
        deficits = {field: max(0.0, target_values[field] - totals[field]) for field in NPK_FIELDS}
    if not rows:
        status, reason = "empty", "no explicit compost contribution"
    elif invalid or not used:
        status, reason = "missing", "explicit quantity and complete N/P/K evidence required"
    else:
        status, reason = "verified", "calculated from explicit owner-supplied N/P/K values"
    return {"status": status, "reason": reason, "totals": totals, "target": target_values,
            "deficits": deficits, "used": used, "invalid": invalid}


def recipe_inventory_state(ingredients: Iterable[Mapping[str, Any]], inventory: Mapping[str, Any] | None) -> dict[str, Any]:
    """Join explicit recipe quantities with user inventory without guessing slots."""

    available = {str(key).casefold(): _finite_number(value) for key, value in (inventory or {}).items()}
    rows: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    for ingredient in ingredients:
        name = ingredient.get("ingredient_name", ingredient.get("name"))
        quantity = _finite_number(ingredient.get("quantity"))
        options = ingredient.get("options")
        if not isinstance(name, str) or not name.strip():
            unresolved.append({"ingredient": ingredient, "reason": "ingredient identity is NULL"})
            continue
        if quantity is None or quantity < 0:
            unresolved.append({"ingredient_name": name, "options": options, "reason": "ingredient quantity is NULL"})
            continue
        have = available.get(name.casefold()) or 0.0
        row = {"ingredient_name": name, "required": quantity, "available": have,
               "missing": max(0.0, quantity - have)}
        rows.append(row)
        if row["missing"] > 0:
            missing.append(row)
    if unresolved:
        status, reason = "missing", "ingredient identity or quantity is NULL"
    elif not rows:
        status, reason = "empty", "no explicit ingredient rows"
    elif missing:
        status, reason = "missing", "inventory is below explicit ingredient quantities"
    else:
        status, reason = "verified", "all explicit ingredient quantities are in inventory"
    return {"status": status, "reason": reason, "ingredients": rows, "missing": missing,
            "unresolved": unresolved, "inventory_known": inventory is not None}


def plan_flower_layout(relations: Sequence[Mapping[str, Any]], *, quantity: Any = None,
                       columns: Any = None, rows: Any = None, spacing: Any = None) -> dict[str, Any]:
    """Create deterministic row-major placements from evidence-backed relations.

    Geometry is a planning primitive, not a game fact. Relation identities must
    already be explicit; quantity and columns are required caller inputs.
    """

    clean_relations: list[dict[str, Any]] = []
    invalid_relations: list[dict[str, Any]] = []
    for item in relations:
        if not isinstance(item, Mapping):
            invalid_relations.append({"reason": "relation is not a mapping"})
            continue
        relation = dict(item)
        if not all(isinstance(relation.get(field), str) and relation[field].strip()
                   for field in ("parent_a", "parent_b", "result")):
            invalid_relations.append({"relation": relation, "reason": "parent/result identity is NULL"})
            continue
        clean_relations.append(relation)
    if not clean_relations:
        return {"status": "missing" if invalid_relations else "empty", "placements": [],
                "missing_fields": ["relations"], "invalid_relations": invalid_relations,
                "reason": "no evidence-backed flower relation supplied"}
    count = _finite_number(quantity)
    column_count = _finite_number(columns)
    row_limit = _finite_number(rows) if rows is not None else None
    gap = _finite_number(spacing) if spacing is not None else None
    missing_fields = []
    if count is None or count <= 0 or int(count) != count:
        missing_fields.append("quantity")
    if column_count is None or column_count <= 0 or int(column_count) != column_count:
        missing_fields.append("columns")
    if row_limit is not None and (row_limit <= 0 or int(row_limit) != row_limit):
        missing_fields.append("rows")
    if gap is not None and gap < 0:
        missing_fields.append("spacing")
    if missing_fields:
        return {"status": "missing", "placements": [], "missing_fields": missing_fields,
                "invalid_relations": invalid_relations,
                "reason": "explicit quantity and positive grid dimensions are required"}
    quantity_int, columns_int = int(count), int(column_count)
    capacity = int(row_limit) * columns_int if row_limit is not None else None
    if capacity is not None and quantity_int > capacity:
        return {"status": "missing", "placements": [], "missing_fields": ["capacity"],
                "invalid_relations": invalid_relations,
                "reason": "requested quantity exceeds explicit grid capacity", "capacity": capacity}
    relation_count = len(clean_relations)
    base, remainder = divmod(quantity_int, relation_count)
    relation_quantities = [base + (1 if index < remainder else 0) for index in range(relation_count)]
    placements: list[dict[str, Any]] = []
    slot = 0
    for relation_index, (relation, relation_quantity) in enumerate(zip(clean_relations, relation_quantities)):
        for _ in range(relation_quantity):
            placement = {"slot": slot, "relation_index": relation_index,
                         "row": slot // columns_int, "column": slot % columns_int,
                         "parent_a": relation.get("parent_a"), "parent_b": relation.get("parent_b"),
                         "result": relation.get("result"), "quantity": 1}
            if gap is not None:
                placement["x"] = placement["column"] * gap
                placement["y"] = placement["row"] * gap
            placements.append(placement)
            slot += 1
    return {"status": "planned", "placements": placements, "quantity": quantity_int,
            "columns": columns_int, "rows": (placements[-1]["row"] + 1 if placements else 0),
            "spacing": gap, "allocation_policy": "round_robin",
            "relation_quantities": relation_quantities, "invalid_relations": invalid_relations}


def _clock(value: Any) -> time | None:
    if value is None or value == "":
        return None
    if isinstance(value, time):
        return value
    return time.fromisoformat(str(value))


def _habitat_matches(habitat: str, context: WaterContext) -> bool:
    """Match owner wording without pretending it is a location memory."""
    if not habitat or context is WaterContext.UNKNOWN:
        return True
    normalized = habitat.casefold()
    if context is WaterContext.INLAND_FRESHWATER:
        return any(token in normalized for token in ("fresh", "river", "lake", "pond", "hồ", "sông", "nước ngọt"))
    if context is WaterContext.COAST:
        return any(token in normalized for token in ("coast", "sea", "ocean", "shore", "beach", "biển", "ven biển", "triều"))
    if context is WaterContext.STAR_MARKET_CANAL:
        return any(token in normalized for token in ("canal", "market", "kênh", "star market"))
    return False


@dataclass(frozen=True, slots=True)
class ObservedFishingContext:
    context: WaterContext
    observed_at: datetime
    weather: str | None = None
    confidence: float = 0.0
    evidence_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class TargetCandidate:
    name: str
    confidence: float
    reasons: tuple[str, ...]
    provenance: Mapping[str, Any] = field(default_factory=dict)
    observed_at: datetime | None = None
    roi: tuple[int, int, int, int] | None = None
    provider: str = "catalog-join"
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TargetPlan:
    candidates: tuple[TargetCandidate, ...]
    next_best_advice: tuple[str, ...]
    degraded_reasons: tuple[str, ...] = ()


class TargetPlanner:
    """Join only known owner rows; missing catalog facts remain non-matches."""

    def __init__(self, catalog: Iterable[Mapping[str, Any]]) -> None:
        self.catalog = tuple(dict(row) for row in catalog)

    def plan(
        self,
        observed: ObservedFishingContext,
        *,
        detections: Iterable[EvidenceDetection] = (),
    ) -> TargetPlan:
        candidates: list[TargetCandidate] = []
        detection_tuple = tuple(detections)
        primary_detection = next((item for item in detection_tuple if item.detected), None)
        degraded: list[str] = []
        for row in self.catalog:
            name = str(row.get("name", row.get("canonical_name", ""))).strip()
            if not name:
                degraded.append("catalog row without name")
                continue
            reasons: list[str] = []
            habitat = str(row.get("habitat", row.get("context", ""))).strip().casefold()
            if habitat:
                if not _habitat_matches(habitat, observed.context) and habitat not in {"all", "any"}:
                    continue
                reasons.append(f"context={observed.context.value}")
            weather = row.get("weather")
            if weather and observed.weather and str(weather).casefold() != observed.weather.casefold():
                continue
            if weather and observed.weather:
                reasons.append(f"weather={observed.weather}")
            start, end = _clock(row.get("time_start", row.get("server_time_start"))), _clock(row.get("time_end", row.get("server_time_end")))
            if start and end:
                current = observed.observed_at.timetz().replace(tzinfo=None)
                in_window = start <= current <= end if start <= end else current >= start or current <= end
                if not in_window:
                    continue
                reasons.append(f"time={start.isoformat(timespec='minutes')}-{end.isoformat(timespec='minutes')}")
            elif row.get("time_reference"):
                reasons.append(f"time_reference={row['time_reference']}")
            score = min(1.0, 0.45 + (0.25 if habitat else 0) + (0.15 if weather and observed.weather else 0) + (0.15 if start and end else 0))
            candidates.append(TargetCandidate(
                name, score * max(observed.confidence, 0.5), tuple(reasons) or ("catalog row compatible",), {
                    "catalog_source": row.get("source_reference_id", row.get("source_id")),
                    "verification_status": row.get("verification_status"),
                }, observed.observed_at, primary_detection.roi if primary_detection else None,
                primary_detection.provider if primary_detection else "catalog-join",
                primary_detection.diagnostics if primary_detection else (),
            ))
        candidates.sort(key=lambda item: (-item.confidence, item.name.casefold()))
        advice: list[str] = []
        if observed.context is WaterContext.UNKNOWN:
            advice.append("Context unknown: keep visual context evidence visible before narrowing targets")
        elif candidates:
            advice.append(f"Candidate target: {candidates[0].name}")
        else:
            advice.append("No catalog candidate matches the observed context/time/weather")
        if any(item.kind == "fish_shadow" and item.stable and item.detected for item in detection_tuple):
            advice.append("Fish-shadow evidence stabilized; advisory only")
        if any(item.kind == "bite" and item.stable and item.detected for item in detection_tuple):
            advice.append("Bite evidence stabilized; observe reeling state")
        if any(item.diagnostics and any("degraded" in text for text in item.diagnostics) for item in detection_tuple):
            degraded.append("visual detector degraded")
        return TargetPlan(tuple(candidates), tuple(advice), tuple(degraded))


__all__ = [
    "NPK_FIELDS", "calculate_npk", "extract_npk", "plan_flower_layout",
    "recipe_inventory_state", "ObservedFishingContext", "TargetCandidate",
    "TargetPlan", "TargetPlanner",
]
