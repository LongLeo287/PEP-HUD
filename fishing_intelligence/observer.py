# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only capture, vision, OCR, and observation boundaries.

The core remains host-agnostic; :mod:`fishing_intelligence.live` supplies an
optional Windows pixel adapter while tests and offline review use
:class:`FixtureCaptureProvider`. None of these interfaces can send input to,
or inspect the memory of, the game.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Iterable, Mapping, Protocol, Sequence


class ObserverStatus(str, Enum):
    """High-level state suitable for an overlay."""

    WAITING = "waiting"
    READY = "ready"
    DEGRADED = "degraded"


def _validate_timestamp(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")


def _validate_confidence(value: float, field_name: str = "confidence") -> None:
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{field_name} must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class CaptureFrame:
    """Metadata for one captured frame.

    ``payload`` is deliberately opaque.  A provider may keep pixels in it, but
    this package never decodes or writes them.  Fixture frames use ``None``.
    """

    frame_id: str
    captured_at: datetime
    width: int
    height: int
    payload: bytes | None = None
    pixel_format: str = "opaque"
    stride: int | None = None
    scene_rect: tuple[int, int, int, int] | None = None
    captured_monotonic: float | None = None
    # Ratio applied by a provider that packs an ultrawide image into a
    # narrower buffer. Native WGC has no squeeze, even with letterboxing.
    horizontal_scale: float = 1.0
    # Read-only display HDR telemetry propagated to ROI-only Reinhard SDR LUT.
    hdr_active: bool = False
    sdr_white_nits: float = 203.0

    def __post_init__(self) -> None:
        if not self.frame_id.strip():
            raise ValueError("frame_id must not be empty")
        _validate_timestamp(self.captured_at, "captured_at")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("frame dimensions must be positive")
        if not 0 < self.horizontal_scale <= 1:
            raise ValueError("horizontal_scale must be in (0, 1]")
        if not self.pixel_format.strip():
            raise ValueError("pixel_format must not be empty")
        if self.stride is not None and self.stride < self.width:
            raise ValueError("stride must be at least the frame width")
        if self.payload is not None and not isinstance(self.payload, bytes):
            raise ValueError("payload must be bytes or None")


@dataclass(frozen=True, slots=True)
class VisionResult:
    """UI detection result returned by a vision implementation."""

    ui_visible: bool
    confidence: float
    regions: Mapping[str, tuple[int, int, int, int]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_confidence(self.confidence)
        for name, region in self.regions.items():
            if len(region) != 4 or any(value < 0 for value in region):
                raise ValueError(f"invalid region for {name!r}")


@dataclass(frozen=True, slots=True)
class OcrResult:
    """Text recognized from a frame, keyed by semantic field name.

    The semantic keys are intentionally small and game-agnostic:
    ``current_fish``, ``catch_count``, ``stamina_before``, ``stamina_after``,
    ``food_item``, and ``food_count``.  A real OCR adapter owns the mapping
    from pixels to these keys; this core package does not ship an OCR engine.
    """

    texts: Mapping[str, str]
    confidence: float
    field_confidence: Mapping[str, float] = field(default_factory=dict)
    diagnostic: str | None = None
    lines: Mapping[str, tuple[tuple[str, float], ...]] = field(default_factory=dict)
    # Preserve which lines actually coexisted in one reading. Flattened OCR
    # alternatives must not turn parts of the item name into player labels.
    line_groups: Mapping[str, tuple[tuple[tuple[str, float], ...], ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_confidence(self.confidence)
        for score in self.field_confidence.values():
            _validate_confidence(score, "OCR field confidence")
        for key, value in self.texts.items():
            if not key.strip():
                raise ValueError("OCR field names must not be empty")
            if not isinstance(value, str):
                raise ValueError("OCR values must be strings")

    def get(self, key: str) -> str | None:
        value = self.texts.get(key)
        return value.strip() if value is not None and value.strip() else None


@dataclass(frozen=True, slots=True)
class FishingObservation:
    """One poll result consumed by the overlay or a session recorder."""

    captured_at: datetime
    status: ObserverStatus
    current_fish: str | None = None
    catch_count: int | None = None
    stamina_before: int | None = None
    stamina_after: int | None = None
    food_item: str | None = None
    food_count: int | None = None
    confidence: float = 0.0
    message: str = ""
    frame_id: str | None = None
    regions: Mapping[str, tuple[int, int, int, int]] = field(default_factory=dict)
    frame_width: int | None = None
    frame_height: int | None = None

    def __post_init__(self) -> None:
        _validate_timestamp(self.captured_at, "captured_at")
        _validate_confidence(self.confidence)
        for field_name in ("catch_count", "stamina_before", "stamina_after", "food_count"):
            value = getattr(self, field_name)
            if value is not None and value < 0:
                raise ValueError(f"{field_name} must be non-negative")
        if self.food_count and not self.food_item:
            raise ValueError("food_item is required when food_count is non-zero")
        if (self.frame_width is None) != (self.frame_height is None):
            raise ValueError("frame_width and frame_height must be provided together")
        if self.frame_width is not None and (self.frame_width <= 0 or self.frame_height <= 0):
            raise ValueError("frame dimensions must be positive")
        for name, region in self.regions.items():
            if not name.strip() or len(region) != 4 or any(value < 0 for value in region):
                raise ValueError(f"invalid region for {name!r}")

    @property
    def stamina_delta(self) -> int | None:
        if self.stamina_before is None or self.stamina_after is None:
            return None
        return self.stamina_after - self.stamina_before


class CaptureProvider(Protocol):
    """Read-only source of frames.  Implementations must not send input."""

    def capture(self) -> CaptureFrame:
        ...


class VisionProvider(Protocol):
    """Detect relevant UI regions in a captured frame."""

    def analyze(self, frame: CaptureFrame) -> VisionResult:
        ...


class OcrProvider(Protocol):
    """Read text from a captured frame and vision-selected regions."""

    def read(self, frame: CaptureFrame, vision: VisionResult) -> OcrResult:
        ...


class FixtureExhausted(RuntimeError):
    """Raised when a non-looping fixture has no frame left."""


class FixtureCaptureProvider:
    """Deterministic frame source for tests and offline overlay review."""

    def __init__(self, frames: Iterable[CaptureFrame], *, repeat_last: bool = False) -> None:
        self._frames = tuple(frames)
        if not self._frames:
            raise ValueError("at least one fixture frame is required")
        self._repeat_last = repeat_last
        self._index = 0

    def capture(self) -> CaptureFrame:
        if self._index >= len(self._frames):
            if not self._repeat_last:
                raise FixtureExhausted("fixture frames exhausted")
            return self._frames[-1]
        frame = self._frames[self._index]
        self._index += 1
        return frame


class FixtureVisionProvider:
    """Deterministic vision results keyed by frame id."""

    def __init__(self, results: Mapping[str, VisionResult]) -> None:
        self._results = dict(results)

    def analyze(self, frame: CaptureFrame) -> VisionResult:
        try:
            return self._results[frame.frame_id]
        except KeyError as exc:
            raise FixtureExhausted(f"no vision fixture for {frame.frame_id!r}") from exc


class FixtureOcrProvider:
    """Deterministic OCR results keyed by frame id."""

    def __init__(self, results: Mapping[str, OcrResult]) -> None:
        self._results = dict(results)

    def read(self, frame: CaptureFrame, vision: VisionResult) -> OcrResult:
        del vision
        try:
            return self._results[frame.frame_id]
        except KeyError as exc:
            raise FixtureExhausted(f"no OCR fixture for {frame.frame_id!r}") from exc


@dataclass(frozen=True, slots=True)
class FixtureProviders:
    """Three provider implementations loaded from one JSON fixture."""

    capture: FixtureCaptureProvider
    vision: FixtureVisionProvider
    ocr: FixtureOcrProvider

    @classmethod
    def from_json(cls, path: str | Path) -> "FixtureProviders":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        raw_frames = data.get("frames")
        if not raw_frames:
            raw_frames = _legacy_frame_from_fixture(data)

        frames: list[CaptureFrame] = []
        vision: dict[str, VisionResult] = {}
        ocr: dict[str, OcrResult] = {}
        for raw in raw_frames:
            frame_id = str(raw["frame_id"])
            frame_time = _parse_timestamp(raw["captured_at"])
            frames.append(
                CaptureFrame(
                    frame_id=frame_id,
                    captured_at=frame_time,
                    width=int(raw.get("width", 1280)),
                    height=int(raw.get("height", 720)),
                )
            )
            raw_vision = raw.get("vision", {})
            vision[frame_id] = VisionResult(
                ui_visible=bool(raw_vision.get("ui_visible", True)),
                confidence=float(raw_vision.get("confidence", 1.0)),
                regions=raw_vision.get("regions", {}),
            )
            raw_ocr = raw.get("ocr", {})
            ocr[frame_id] = OcrResult(
                texts={str(key): str(value) for key, value in raw_ocr.items()},
                confidence=float(raw.get("ocr_confidence", 1.0)),
            )
        return cls(
            capture=FixtureCaptureProvider(frames),
            vision=FixtureVisionProvider(vision),
            ocr=FixtureOcrProvider(ocr),
        )


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _validate_timestamp(parsed, "fixture timestamp")
    return parsed


def _legacy_frame_from_fixture(data: Mapping[str, object]) -> list[dict[str, object]]:
    events = data.get("events")
    if not isinstance(events, list) or not events:
        raise ValueError("fixture must contain frames or at least one event")
    event = events[0]
    if not isinstance(event, Mapping):
        raise ValueError("fixture event must be an object")
    timestamp = str(event["timestamp"])
    ocr = {
        key: event[key]
        for key in (
            "catch_name",
            "catch_count",
            "stamina_before",
            "stamina_after",
            "food_item",
            "food_count",
        )
        if key in event
    }
    return [
        {
            "frame_id": "legacy-frame-001",
            "captured_at": timestamp,
            "width": 1280,
            "height": 720,
            "vision": {"ui_visible": True, "confidence": 1.0},
            "ocr": {
                "current_fish": ocr.pop("catch_name"),
                **ocr,
            },
        }
    ]


def _non_negative_int(value: str | None, field_name: str) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"OCR field {field_name!r} is not an integer") from exc
    if parsed < 0:
        raise ValueError(f"OCR field {field_name!r} must be non-negative")
    return parsed


class FishingObserver:
    """Poll capture, vision, and OCR providers without controlling the game."""

    def __init__(
        self,
        capture: CaptureProvider,
        vision: VisionProvider,
        ocr: OcrProvider,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._capture = capture
        self._vision = vision
        self._ocr = ocr
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._last_timestamp: datetime | None = None
        self.last_frame: CaptureFrame | None = None

    def observe(self) -> FishingObservation:
        self.last_frame = None
        try:
            frame = self._capture.capture()
        except Exception as exc:  # provider boundary: isolate live failures
            return FishingObservation(
                captured_at=self._timestamp(),
                status=ObserverStatus.DEGRADED,
                confidence=0.0,
                message=f"capture unavailable: {exc}",
                frame_id=None,
            )

        self._last_timestamp = frame.captured_at
        self.last_frame = frame
        vision: VisionResult | None = None
        try:
            vision = self._vision.analyze(frame)
            if not vision.ui_visible:
                return FishingObservation(
                    captured_at=frame.captured_at,
                    status=ObserverStatus.WAITING,
                    confidence=vision.confidence,
                    message="fishing HUD not visible",
                    frame_id=frame.frame_id,
                    regions=vision.regions,
                    frame_width=frame.width,
                    frame_height=frame.height,
                )
            result = self._ocr.read(frame, vision)
        except Exception as exc:  # provider boundary: degrade, never control game
            return FishingObservation(
                captured_at=frame.captured_at,
                status=ObserverStatus.DEGRADED,
                confidence=0.0,
                message=f"observation unavailable: {exc}",
                frame_id=frame.frame_id,
                regions=vision.regions if vision is not None else {},
                frame_width=frame.width,
                frame_height=frame.height,
            )

        fish = result.get("current_fish")
        if not fish:
            return FishingObservation(
                captured_at=frame.captured_at,
                status=ObserverStatus.WAITING,
                confidence=min(vision.confidence, result.confidence),
                message="waiting for a fishing result",
                frame_id=frame.frame_id,
                regions=vision.regions,
                frame_width=frame.width,
                frame_height=frame.height,
            )
        try:
            return FishingObservation(
                captured_at=frame.captured_at,
                status=ObserverStatus.READY,
                current_fish=fish,
                catch_count=_non_negative_int(result.get("catch_count"), "catch_count"),
                stamina_before=_non_negative_int(result.get("stamina_before"), "stamina_before"),
                stamina_after=_non_negative_int(result.get("stamina_after"), "stamina_after"),
                food_item=result.get("food_item"),
                food_count=_non_negative_int(result.get("food_count"), "food_count"),
                confidence=min(vision.confidence, result.confidence),
                message="observation ready",
                frame_id=frame.frame_id,
                regions=vision.regions,
                frame_width=frame.width,
                frame_height=frame.height,
            )
        except ValueError as exc:
            return FishingObservation(
                captured_at=frame.captured_at,
                status=ObserverStatus.DEGRADED,
                confidence=min(vision.confidence, result.confidence),
                message=f"invalid OCR result: {exc}",
                frame_id=frame.frame_id,
                regions=vision.regions,
                frame_width=frame.width,
                frame_height=frame.height,
            )

    poll = observe

    def _timestamp(self) -> datetime:
        timestamp = self._last_timestamp or self._clock()
        _validate_timestamp(timestamp, "clock timestamp")
        return timestamp


# Upper-case acronym spellings are convenient for integrations while the
# canonical Python names remain PEP 8 compatible.
OCRProvider = OcrProvider
OCRResult = OcrResult
LiveObserver = FishingObserver


__all__ = [
    "CaptureFrame",
    "CaptureProvider",
    "FixtureCaptureProvider",
    "FixtureExhausted",
    "FixtureOcrProvider",
    "FixtureProviders",
    "FixtureVisionProvider",
    "FishingObservation",
    "FishingObserver",
    "LiveObserver",
    "OCRProvider",
    "OCRResult",
    "OcrProvider",
    "OcrResult",
    "ObserverStatus",
    "VisionProvider",
    "VisionResult",
]
