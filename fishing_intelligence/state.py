# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Explicit, read-only fishing session state machine.

The machine only consumes observations.  Its transition ledger is useful for
auditing why a state was selected, but it has no input or game-control path.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import math
from typing import Any, Mapping


class FishingState(str, Enum):
    SESSION = "session"
    IDLE = "idle"
    CASTING = "casting"
    WAITING = "waiting"
    BITE = "bite"
    REELING = "reeling"
    RESULT = "result"
    FAILURE = "failure"
    DEGRADED = "degraded"


def _timestamp(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


def _confidence(value: float) -> None:
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError("confidence must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class TransitionEvidence:
    """Evidence attached to a state transition, including raw provenance."""

    source: str
    reason: str
    confidence: float = 0.0
    raw_evidence: Any = None
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.source.strip() or not self.reason.strip():
            raise ValueError("transition source and reason must not be empty")
        _confidence(self.confidence)


@dataclass(frozen=True, slots=True)
class StateTransition:
    from_state: FishingState
    to_state: FishingState
    occurred_at: datetime
    evidence: TransitionEvidence

    def __post_init__(self) -> None:
        _timestamp(self.occurred_at, "occurred_at")


@dataclass(frozen=True, slots=True)
class StateSnapshot:
    state: FishingState
    state_since: datetime
    transitions: tuple[StateTransition, ...]


_ALLOWED: dict[FishingState, frozenset[FishingState]] = {
    FishingState.SESSION: frozenset({FishingState.IDLE, FishingState.DEGRADED, FishingState.FAILURE}),
    FishingState.IDLE: frozenset({FishingState.CASTING, FishingState.DEGRADED, FishingState.FAILURE}),
    FishingState.CASTING: frozenset({FishingState.WAITING, FishingState.FAILURE, FishingState.DEGRADED}),
    FishingState.WAITING: frozenset({FishingState.BITE, FishingState.IDLE, FishingState.FAILURE, FishingState.DEGRADED}),
    FishingState.BITE: frozenset({FishingState.REELING, FishingState.FAILURE, FishingState.DEGRADED}),
    FishingState.REELING: frozenset({FishingState.RESULT, FishingState.FAILURE, FishingState.DEGRADED}),
    FishingState.RESULT: frozenset({FishingState.IDLE, FishingState.FAILURE, FishingState.DEGRADED}),
    FishingState.FAILURE: frozenset({FishingState.IDLE, FishingState.DEGRADED}),
    FishingState.DEGRADED: frozenset({FishingState.SESSION, FishingState.IDLE, FishingState.WAITING, FishingState.FAILURE}),
}


class InvalidTransition(ValueError):
    """Raised when an observed transition is not part of the state graph."""


class FishingStateMachine:
    """Monotonic, evidence-backed state machine for one observation session."""

    def __init__(self, started_at: datetime, *, initial: FishingState = FishingState.SESSION) -> None:
        _timestamp(started_at, "started_at")
        self._state = initial
        self._state_since = started_at
        self._transitions: list[StateTransition] = []

    @property
    def state(self) -> FishingState:
        return self._state

    @property
    def state_since(self) -> datetime:
        return self._state_since

    @property
    def transitions(self) -> tuple[StateTransition, ...]:
        return tuple(self._transitions)

    def transition(self, to_state: FishingState, occurred_at: datetime, evidence: TransitionEvidence) -> StateTransition:
        _timestamp(occurred_at, "occurred_at")
        if occurred_at < self._state_since:
            raise ValueError("transition timestamp cannot move backwards")
        if not isinstance(to_state, FishingState):
            to_state = FishingState(to_state)
        if to_state == self._state:
            raise InvalidTransition(f"already in {self._state.value}")
        if to_state not in _ALLOWED[self._state]:
            raise InvalidTransition(f"cannot transition {self._state.value} -> {to_state.value}")
        transition = StateTransition(self._state, to_state, occurred_at, evidence)
        self._transitions.append(transition)
        self._state = to_state
        self._state_since = occurred_at
        return transition

    def snapshot(self) -> StateSnapshot:
        return StateSnapshot(self._state, self._state_since, self.transitions)


__all__ = [
    "FishingState", "TransitionEvidence", "StateTransition", "StateSnapshot",
    "FishingStateMachine", "InvalidTransition",
]
