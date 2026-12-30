# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Data model for manually captured fishing observations.

This module deliberately contains no game automation or device integration. A
caller supplies observations (for example, from a screenshot) and the tracker
keeps them together as one session.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Iterable


class ObservationConfidence(str, Enum):
    """How directly an observation is supported by the source evidence."""

    OBSERVED = "observed"
    INFERRED = "inferred"


def _validate_timestamp(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


def _validate_non_negative(value: int, field_name: str) -> None:
    if value < 0:
        raise ValueError(f"{field_name} must be non-negative")


@dataclass(frozen=True, slots=True)
class FishingEvent:
    """One manually captured fishing observation.

    ``stamina_delta`` is derived from before/after values, rather than accepted
    as an independent input, so the three stamina fields cannot drift apart.
    ``confidence`` applies to this observation as a whole; use ``INFERRED``
    when any value was reconstructed rather than directly visible.
    """

    timestamp: datetime
    catch_name: str
    catch_count: int
    stamina_before: int
    stamina_after: int
    food_item: str | None = None
    food_count: int = 0
    confidence: ObservationConfidence = ObservationConfidence.OBSERVED

    def __post_init__(self) -> None:
        _validate_timestamp(self.timestamp, "timestamp")
        if not self.catch_name.strip():
            raise ValueError("catch_name must not be empty")
        if not isinstance(self.confidence, ObservationConfidence):
            raise ValueError("confidence must be an ObservationConfidence")
        _validate_non_negative(self.catch_count, "catch_count")
        _validate_non_negative(self.stamina_before, "stamina_before")
        _validate_non_negative(self.stamina_after, "stamina_after")
        _validate_non_negative(self.food_count, "food_count")
        if self.food_count and not self.food_item:
            raise ValueError("food_item is required when food_count is non-zero")

    @property
    def stamina_delta(self) -> int:
        """Change in stamina; negative means stamina was spent."""

        return self.stamina_after - self.stamina_before


@dataclass(slots=True)
class FishingSession:
    """Ordered collection of manually captured fishing events."""

    started_at: datetime
    ended_at: datetime | None = None
    _events: list[FishingEvent] = field(default_factory=list, repr=False)

    def __post_init__(self) -> None:
        _validate_timestamp(self.started_at, "started_at")
        if self.ended_at is not None:
            self.close(self.ended_at)

    @property
    def events(self) -> tuple[FishingEvent, ...]:
        """Return a read-only snapshot of the recorded events."""

        return tuple(self._events)

    def record(self, event: FishingEvent) -> None:
        """Append an event, enforcing session ordering and lifecycle."""

        if self.ended_at is not None:
            raise ValueError("cannot record an event after session is closed")
        if event.timestamp < self.started_at:
            raise ValueError("event timestamp cannot precede started_at")
        if self._events and event.timestamp < self._events[-1].timestamp:
            raise ValueError("events must be recorded in timestamp order")
        self._events.append(event)

    def record_many(self, events: Iterable[FishingEvent]) -> None:
        """Record multiple events using the same validation as ``record``."""

        for event in events:
            self.record(event)

    def close(self, ended_at: datetime | None = None) -> None:
        """Close the session at an explicit or current UTC timestamp."""

        close_time = ended_at or datetime.now(timezone.utc)
        _validate_timestamp(close_time, "ended_at")
        if close_time < self.started_at:
            raise ValueError("ended_at cannot precede started_at")
        if self._events and close_time < self._events[-1].timestamp:
            raise ValueError("ended_at cannot precede the last event")
        self.ended_at = close_time

