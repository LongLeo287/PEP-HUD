# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Visual-only water context classification.

No window title, coordinates, saved location, or memory value is consulted.
The classifier receives a feature vector from a capture/vision provider and
keeps that vector with its result for later review.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
import math
from typing import Any, Mapping


class WaterContext(str, Enum):
    INLAND_FRESHWATER = "inland_freshwater"
    COAST = "coast"
    STAR_MARKET_CANAL = "star_market_canal"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class ContextClassifierConfig:
    minimum_score: float = 0.55
    minimum_margin: float = 0.10
    weights: Mapping[str, Mapping[str, float]] = field(default_factory=lambda: {
        WaterContext.INLAND_FRESHWATER.value: {"freshwater": 0.60, "vegetation": 0.20, "enclosed_shore": 0.20},
        WaterContext.COAST.value: {"open_horizon": 0.50, "saltwater": 0.30, "sand_or_rock": 0.20},
        WaterContext.STAR_MARKET_CANAL.value: {"canal": 0.55, "urban_edge": 0.25, "market_marker": 0.20},
    })

    def __post_init__(self) -> None:
        if (
            not math.isfinite(self.minimum_score)
            or not math.isfinite(self.minimum_margin)
            or not 0.0 <= self.minimum_score <= 1.0
            or not 0.0 <= self.minimum_margin <= 1.0
        ):
            raise ValueError("context thresholds must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class VisualContextEvidence:
    frame_id: str
    captured_at: datetime
    features: Mapping[str, float]
    roi: tuple[int, int, int, int] | None = None
    provider: str = "unknown"
    raw_evidence: Any = None
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.frame_id.strip() or not self.provider.strip():
            raise ValueError("frame_id and provider must not be empty")
        if self.captured_at.tzinfo is None or self.captured_at.utcoffset() is None:
            raise ValueError("captured_at must be timezone-aware")
        for name, value in self.features.items():
            numeric = float(value)
            if not math.isfinite(numeric) or not 0.0 <= numeric <= 1.0:
                raise ValueError(f"visual feature {name!r} must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class ContextClassification:
    context: WaterContext
    confidence: float
    scores: Mapping[str, float]
    reasons: tuple[str, ...]
    evidence: VisualContextEvidence


class ContextClassifier:
    """Classify a frame from visual evidence and configurable thresholds."""

    def __init__(self, config: ContextClassifierConfig | None = None) -> None:
        self.config = config or ContextClassifierConfig()

    def classify(self, evidence: VisualContextEvidence) -> ContextClassification:
        scores: dict[str, float] = {}
        for context_name, weights in self.config.weights.items():
            total_weight = sum(weights.values()) or 1.0
            scores[context_name] = min(
                1.0,
                sum(float(evidence.features.get(feature, 0.0)) * weight for feature, weight in weights.items()) / total_weight,
            )
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        best_name, best_score = ranked[0]
        second_score = ranked[1][1] if len(ranked) > 1 else 0.0
        margin = best_score - second_score
        if best_score < self.config.minimum_score or margin < self.config.minimum_margin:
            context = WaterContext.UNKNOWN
            confidence = min(best_score, max(0.0, margin))
            reasons = ("visual score below threshold or ambiguous", f"best={best_score:.3f}", f"margin={margin:.3f}")
        else:
            context = WaterContext(best_name)
            confidence = min(1.0, best_score * (0.5 + margin / 2.0))
            reasons = (f"visual evidence selected {best_name}", f"score={best_score:.3f}", f"margin={margin:.3f}")
        return ContextClassification(context, confidence, scores, reasons, evidence)

    def classify_features(
        self,
        features: Mapping[str, float],
        *,
        frame_id: str = "fixture",
        captured_at: datetime,
        roi: tuple[int, int, int, int] | None = None,
        provider: str = "feature-vector",
        raw_evidence: Any = None,
        provenance: Mapping[str, Any] | None = None,
    ) -> ContextClassification:
        return self.classify(VisualContextEvidence(
            frame_id, captured_at, features, roi, provider, raw_evidence, provenance or {},
        ))


__all__ = [
    "WaterContext", "ContextClassifierConfig", "VisualContextEvidence",
    "ContextClassification", "ContextClassifier",
]
