# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Composition layer for the read-only fishing intelligence flow."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterable, Mapping

from .context import ContextClassification, ContextClassifier, WaterContext
from .evidence import EvidenceDetection, ShadowShorelineDetector, VisualFrame
from .planner import ObservedFishingContext, TargetPlan, TargetPlanner
from .state import FishingState, FishingStateMachine, StateSnapshot, TransitionEvidence


@dataclass(frozen=True, slots=True)
class AdvisoryObservation:
    kind: str
    value: Any
    confidence: float
    captured_at: datetime
    roi: tuple[int, int, int, int] | None
    provider: str
    diagnostics: tuple[str, ...] = ()
    raw_evidence: Any = None
    provenance: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class IntelligenceSnapshot:
    state: StateSnapshot
    context: ContextClassification
    detections: tuple[EvidenceDetection, ...]
    plan: TargetPlan
    advisories: tuple[AdvisoryObservation, ...]
    degraded_reasons: tuple[str, ...] = ()
    raw_evidence: Mapping[str, Any] = field(default_factory=dict)
    provenance: Mapping[str, Any] = field(default_factory=dict)


class ReadOnlyFishingIntelligence:
    """Capture-to-advice composition with no action interface by design."""

    def __init__(
        self,
        detector: ShadowShorelineDetector,
        context_classifier: ContextClassifier,
        planner: TargetPlanner,
        *,
        started_at: datetime,
        store: Any = None,
    ) -> None:
        self.detector = detector
        self.context_classifier = context_classifier
        self.planner = planner
        self.state_machine = FishingStateMachine(started_at)
        self.store = store
        self.session_id = store.start_session(started_at) if store is not None else None

    def transition(self, state: FishingState, occurred_at: datetime, evidence: TransitionEvidence) -> None:
        transition = self.state_machine.transition(state, occurred_at, evidence)
        if self.store is not None and self.session_id is not None:
            self.store.record_transition(self.session_id, transition)

    def observe(
        self,
        frame: VisualFrame,
        *,
        context_evidence,
        weather: str | None = None,
    ) -> IntelligenceSnapshot:
        # Context is an input to planning, so stale evidence must never be
        # allowed to influence a newer capture.  This is deliberately a hard
        # failure: callers can surface a degraded frame rather than silently
        # mixing observations from different frames.
        if (
            context_evidence.frame_id != frame.frame_id
            or context_evidence.captured_at != frame.captured_at
        ):
            raise ValueError("context evidence must belong to the observed frame")
        detections = self.detector.analyze(frame)
        if any(
            detection.frame_id != frame.frame_id
            or detection.captured_at != frame.captured_at
            for detection in detections
        ):
            raise ValueError("detector evidence must belong to the observed frame")
        context = self.context_classifier.classify(context_evidence)
        observed = ObservedFishingContext(context.context, frame.captured_at, weather, context.confidence, (frame.frame_id,))
        plan = self.planner.plan(observed, detections=detections)
        advisories: list[AdvisoryObservation] = []
        for detection in detections:
            if detection.kind in {"line", "float", "bite", "fish_shadow", "shoreline", "stamina", "food"}:
                advisories.append(AdvisoryObservation(
                    detection.kind, "detected" if detection.detected else "not_observed", detection.confidence,
                    detection.captured_at, detection.roi, detection.provider, detection.diagnostics,
                    detection.raw_evidence, detection.provenance,
                ))
            if self.store is not None and self.session_id is not None:
                self.store.record_detection(self.session_id, detection)
        degraded = list(plan.degraded_reasons)
        for detection in detections:
            degraded.extend(item for item in detection.diagnostics if item.startswith("degraded:"))
        if context.context is WaterContext.UNKNOWN:
            degraded.append("context unknown")
        if self.store is not None and self.session_id is not None:
            self.store.record_event(
                self.session_id, event_type="context", observed_at=frame.captured_at,
                confidence=context.confidence, roi=context.evidence.roi, provider=context.evidence.provider,
                diagnostics=context.reasons, raw_evidence=context.evidence.raw_evidence,
                provenance=context.evidence.provenance,
            )
        return IntelligenceSnapshot(
            self.state_machine.snapshot(), context, detections, plan, tuple(advisories), tuple(dict.fromkeys(degraded)),
            {"frame": frame.payload, "context": context.evidence.raw_evidence},
            {"frame_id": frame.frame_id, **frame.provenance},
        )


__all__ = ["AdvisoryObservation", "IntelligenceSnapshot", "ReadOnlyFishingIntelligence"]
