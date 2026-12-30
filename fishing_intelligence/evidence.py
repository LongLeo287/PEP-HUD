# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Read-only visual evidence detector contracts and temporal stabilization."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
import math
from typing import Any, Callable, Iterable, Mapping, Protocol


@dataclass(frozen=True, slots=True)
class ROI:
    """Reference-frame ROI scaled to each captured frame."""

    name: str
    x: int
    y: int
    width: int
    height: int
    reference_width: int = 1280
    reference_height: int = 720

    def __post_init__(self) -> None:
        if not self.name.strip() or min(self.x, self.y) < 0 or min(self.width, self.height) <= 0:
            raise ValueError("ROI must have a name and positive coordinates")
        if self.reference_width <= 0 or self.reference_height <= 0:
            raise ValueError("ROI reference dimensions must be positive")

    def scale_to(self, frame_width: int, frame_height: int) -> tuple[int, int, int, int]:
        if frame_width <= 0 or frame_height <= 0:
            raise ValueError("frame dimensions must be positive")
        sx, sy = frame_width / self.reference_width, frame_height / self.reference_height
        x = min(frame_width - 1, round(self.x * sx))
        y = min(frame_height - 1, round(self.y * sy))
        right = min(frame_width, round((self.x + self.width) * sx))
        bottom = min(frame_height, round((self.y + self.height) * sy))
        return x, y, max(1, right - x), max(1, bottom - y)


@dataclass(frozen=True, slots=True)
class VisualFrame:
    frame_id: str
    captured_at: datetime
    width: int
    height: int
    payload: Any = None
    provenance: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.frame_id.strip() or self.width <= 0 or self.height <= 0:
            raise ValueError("frame id and dimensions are required")
        if self.captured_at.tzinfo is None or self.captured_at.utcoffset() is None:
            raise ValueError("captured_at must be timezone-aware")


@dataclass(frozen=True, slots=True)
class EvidenceDetection:
    kind: str
    detected: bool
    confidence: float
    roi: tuple[int, int, int, int]
    frame_id: str
    captured_at: datetime
    provider: str
    diagnostics: tuple[str, ...] = ()
    raw_evidence: Any = None
    provenance: Mapping[str, Any] = field(default_factory=dict)
    stable: bool = False

    def __post_init__(self) -> None:
        if not self.kind.strip() or not self.provider.strip():
            raise ValueError("detection kind and provider must not be empty")
        if not math.isfinite(self.confidence) or not 0.0 <= self.confidence <= 1.0:
            raise ValueError("confidence must be between 0 and 1")
        if self.captured_at.tzinfo is None or self.captured_at.utcoffset() is None:
            raise ValueError("captured_at must be timezone-aware")
        if len(self.roi) != 4 or any(int(value) < 0 for value in self.roi):
            raise ValueError("detection ROI must be a non-negative four-tuple")


class EvidenceProvider(Protocol):
    name: str

    def detect(self, frame: VisualFrame, rois: Mapping[str, tuple[int, int, int, int]]) -> Iterable[EvidenceDetection]:
        ...


class FixtureEvidenceProvider:
    """Provider for deterministic JSON-like fixture results."""

    name = "fixture"

    def __init__(self, results: Mapping[str, Iterable[Mapping[str, Any]]]) -> None:
        self._results = {key: tuple(value) for key, value in results.items()}

    def detect(self, frame: VisualFrame, rois: Mapping[str, tuple[int, int, int, int]]) -> tuple[EvidenceDetection, ...]:
        items = self._results.get(frame.frame_id, ())
        return tuple(EvidenceDetection(
            kind=str(item["kind"]), detected=bool(item.get("detected", True)),
            confidence=float(item.get("confidence", 0.0)), roi=tuple(item.get("roi", rois.get(str(item["kind"]), (0, 0, 1, 1)))),
            frame_id=frame.frame_id, captured_at=frame.captured_at, provider=self.name,
            diagnostics=tuple(str(v) for v in item.get("diagnostics", ())), raw_evidence=item.get("raw_evidence", item),
            provenance=item.get("provenance", frame.provenance),
        ) for item in items)


class OptionalOnnxEvidenceProvider:
    """Adapter contract for an optional local ONNX provider.

    The callable is injected by the owner and receives only frame/ROI data;
    this package never downloads or bundles a model.
    """

    name = "onnx-optional"

    def __init__(self, infer: Callable[[VisualFrame, Mapping[str, tuple[int, int, int, int]]], Iterable[Mapping[str, Any]]], *, model_id: str = "owner-supplied") -> None:
        self._infer = infer
        self._model_id = model_id

    def detect(self, frame: VisualFrame, rois: Mapping[str, tuple[int, int, int, int]]) -> tuple[EvidenceDetection, ...]:
        raw = self._infer(frame, rois)
        return tuple(EvidenceDetection(
            kind=str(item["kind"]), detected=bool(item.get("detected", True)), confidence=float(item.get("confidence", 0.0)),
            roi=tuple(item.get("roi", rois.get(str(item["kind"]), (0, 0, 1, 1)))), frame_id=frame.frame_id,
            captured_at=frame.captured_at, provider=self.name, diagnostics=tuple(item.get("diagnostics", ())),
            raw_evidence=item, provenance={**frame.provenance, "model_id": self._model_id},
        ) for item in raw)


@dataclass(frozen=True, slots=True)
class StabilizerConfig:
    required_frames: int = 2
    minimum_confidence: float = 0.60

    def __post_init__(self) -> None:
        if (
            self.required_frames < 1
            or not math.isfinite(self.minimum_confidence)
            or not 0.0 <= self.minimum_confidence <= 1.0
        ):
            raise ValueError("invalid stabilizer configuration")


class TemporalStabilizer:
    """Debounce evidence without retaining or mutating game state."""

    def __init__(self, config: StabilizerConfig | None = None) -> None:
        self.config = config or StabilizerConfig()
        self._counts: dict[str, int] = {}

    def apply(self, detections: Iterable[EvidenceDetection]) -> tuple[EvidenceDetection, ...]:
        output: list[EvidenceDetection] = []
        seen: set[str] = set()
        for detection in detections:
            seen.add(detection.kind)
            if not detection.detected or detection.confidence < self.config.minimum_confidence:
                self._counts[detection.kind] = 0
                diagnostics = detection.diagnostics + ("false_positive: below confidence threshold",)
                output.append(replace(detection, stable=False, diagnostics=diagnostics))
                continue
            self._counts[detection.kind] = self._counts.get(detection.kind, 0) + 1
            count = self._counts[detection.kind]
            stable = count >= self.config.required_frames
            diagnostics = detection.diagnostics
            if not stable:
                diagnostics = diagnostics + (f"debounce_pending: {count}/{self.config.required_frames}",)
            output.append(replace(detection, stable=stable, diagnostics=diagnostics))
        for kind in set(self._counts) - seen:
            self._counts[kind] = 0
        return tuple(output)


class ShadowShorelineDetector:
    """Boundary for fish-shadow, shoreline, and advisory visual signals."""

    DEFAULT_ROIS = {
        "fish_shadow": ROI("fish_shadow", 360, 300, 560, 260),
        "shoreline": ROI("shoreline", 0, 220, 1280, 300),
        "line": ROI("line", 500, 180, 260, 400),
        "float": ROI("float", 500, 250, 260, 300),
        "bite": ROI("bite", 500, 250, 260, 300),
        "stamina": ROI("stamina", 1040, 610, 220, 100),
        "food": ROI("food", 1040, 610, 220, 100),
    }

    def __init__(self, provider: EvidenceProvider, *, rois: Mapping[str, ROI] | None = None, stabilizer: TemporalStabilizer | None = None) -> None:
        self.provider = provider
        self.rois = dict(rois or self.DEFAULT_ROIS)
        self.stabilizer = stabilizer or TemporalStabilizer()

    def analyze(self, frame: VisualFrame) -> tuple[EvidenceDetection, ...]:
        scaled = {name: roi.scale_to(frame.width, frame.height) for name, roi in self.rois.items()}
        try:
            detections = tuple(self.provider.detect(frame, scaled))
        except Exception as exc:
            return (EvidenceDetection(
                kind="detector", detected=False, confidence=0.0, roi=(0, 0, frame.width, frame.height),
                frame_id=frame.frame_id, captured_at=frame.captured_at, provider=getattr(self.provider, "name", "unknown"),
                diagnostics=(f"degraded: {exc}",), raw_evidence=None, provenance=frame.provenance,
            ),)
        return self.stabilizer.apply(detections)


__all__ = [
    "ROI", "VisualFrame", "EvidenceDetection", "EvidenceProvider", "FixtureEvidenceProvider",
    "OptionalOnnxEvidenceProvider", "StabilizerConfig", "TemporalStabilizer", "ShadowShorelineDetector",
]
