# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Optional, read-only system telemetry boundary.

No OS probing is performed here.  Runtime callers must inject an already
approved provider; absence, exceptions, malformed values and unsupported
metrics stay explicitly unavailable rather than being estimated.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Callable, Mapping


METRIC_NAMES = ("cpu_percent", "gpu_percent", "ram_bytes", "network_bytes_per_sec")


@dataclass(frozen=True, slots=True)
class TelemetrySnapshot:
    cpu_percent: float | None = None
    gpu_percent: float | None = None
    ram_bytes: int | None = None
    network_bytes_per_sec: float | None = None
    provenance: str = "unavailable"
    unavailable: tuple[str, ...] = field(default_factory=tuple)

    @classmethod
    def unavailable_snapshot(cls, reason: str = "provider unavailable") -> "TelemetrySnapshot":
        reason = str(reason).strip() or "provider unavailable"
        return cls(unavailable=METRIC_NAMES, provenance=f"unavailable: {reason}")

    def as_mapping(self) -> dict[str, Any]:
        return {
            "cpu_percent": self.cpu_percent,
            "gpu_percent": self.gpu_percent,
            "ram_bytes": self.ram_bytes,
            "network_bytes_per_sec": self.network_bytes_per_sec,
            "provenance": self.provenance,
            "unavailable": tuple(self.unavailable),
        }


def _finite_number(value: Any, *, minimum: float = 0.0, maximum: float | None = None) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < minimum or (maximum is not None and number > maximum):
        return None
    return number


def _snapshot_from(value: Any) -> TelemetrySnapshot:
    if isinstance(value, TelemetrySnapshot):
        return value
    if not isinstance(value, Mapping):
        return TelemetrySnapshot.unavailable_snapshot("provider returned no mapping")
    cpu = _finite_number(value.get("cpu_percent"), maximum=100)
    gpu = _finite_number(value.get("gpu_percent"), maximum=100)
    ram = _finite_number(value.get("ram_bytes"))
    net = _finite_number(value.get("network_bytes_per_sec"))
    unavailable = tuple(name for name, metric in (("cpu_percent", cpu), ("gpu_percent", gpu),
                                                   ("ram_bytes", ram), ("network_bytes_per_sec", net))
                        if metric is None)
    return TelemetrySnapshot(
        cpu_percent=cpu,
        gpu_percent=gpu,
        ram_bytes=round(ram) if ram is not None else None,
        network_bytes_per_sec=net,
        provenance=str(value.get("provenance") or "provider"),
        unavailable=unavailable,
    )


def read_telemetry(provider: Any = None) -> TelemetrySnapshot:
    """Read one optional provider sample and fail closed on every provider error."""

    if provider is None:
        return TelemetrySnapshot.unavailable_snapshot("no safe provider configured")
    try:
        value = provider() if callable(provider) else provider.snapshot()
    except Exception as exc:
        return TelemetrySnapshot.unavailable_snapshot(f"{type(exc).__name__}: {exc}")
    return _snapshot_from(value)


__all__ = ["METRIC_NAMES", "TelemetrySnapshot", "read_telemetry"]
