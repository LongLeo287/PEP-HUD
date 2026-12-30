# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Asynchronous Gameta enrichment for already accepted local banner events.

Realtime truth remains the local capture/OCR/vision/banner pipeline.  Gameta is
only a read-only enrichment and isolated snapshot source; it never creates an
activity event, writes the catalog/history, or controls the game.
"""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Mapping

from .gameta_live import GametaLiveProvider, GametaPlanetSnapshot, normalize_star_code


_REFRESH_EVENT_TYPES = frozenset({"catch", "shellfish_pickup", "insect_catch", "gather"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _redact(value: object, star_code: str) -> str:
    text = str(value)
    if star_code:
        text = text.replace(star_code, "<redacted-star-code>")
    text = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1<redacted>", text)
    return text[:500]


@dataclass(frozen=True, slots=True)
class GametaRefreshDiagnostics:
    last_attempt: str | None = None
    status: str = "idle"
    version: str | None = None
    error: str | None = None
    snapshot_path: str | None = None
    coalesced: int = 0

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _fingerprint(snapshot: GametaPlanetSnapshot) -> tuple[str, str, tuple[tuple[str, str], ...]]:
    hashes = tuple(sorted((str(key), str(value)) for key, value in snapshot.source_hashes.items()))
    return snapshot.snapshot_version, snapshot.snapshot_sha256, hashes


class GametaRefreshManager:
    """Coalesced, bounded background refreshes after accepted local events."""

    def __init__(
        self,
        star_code: str,
        *,
        provider: GametaLiveProvider | None = None,
        snapshot_dir: str | Path | None = Path("receipts") / "gameta-refresh",
        executor: ThreadPoolExecutor | None = None,
        clock: Callable[[], float] | None = None,
        initial_backoff_seconds: float = 2.0,
        max_backoff_seconds: float = 60.0,
    ) -> None:
        normalized, _server, _region = normalize_star_code(star_code)
        if initial_backoff_seconds < 0 or max_backoff_seconds < initial_backoff_seconds:
            raise ValueError("invalid Gameta refresh backoff bounds")
        self.star_code = normalized
        self.provider = provider or GametaLiveProvider(
            timeout_seconds=15.0,
            status_poll_attempts=8,
            status_poll_interval_seconds=1.0,
        )
        self.snapshot_dir = Path(snapshot_dir) if snapshot_dir is not None else None
        self._executor = executor or ThreadPoolExecutor(max_workers=1, thread_name_prefix="gameta-refresh")
        self._owns_executor = executor is None
        self._clock = clock or time.monotonic
        self._initial_backoff = initial_backoff_seconds
        self._max_backoff = max_backoff_seconds
        self._backoff = initial_backoff_seconds
        self._next_allowed = 0.0
        self._future: Future[None] | None = None
        self._closed = False
        self._lock = threading.RLock()
        self._fingerprint: tuple[str, str, tuple[tuple[str, str], ...]] | None = None
        self._diagnostics = GametaRefreshDiagnostics()
        if self.snapshot_dir is not None:
            self._load_existing_fingerprint()

    def _load_existing_fingerprint(self) -> None:
        """Reuse the newest isolated receipt to avoid duplicate writes after restart."""
        try:
            candidates = sorted(self.snapshot_dir.glob(f"gameta-{self.star_code}-*.json"), key=lambda p: p.stat().st_mtime)
        except OSError:
            return
        for path in reversed(candidates):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                version = payload.get("snapshot_version")
                snapshot_hash = payload.get("snapshot_sha256")
                source_hashes = payload.get("source_hashes")
                if version and snapshot_hash and isinstance(source_hashes, Mapping):
                    self._fingerprint = (str(version), str(snapshot_hash), tuple(sorted(
                        (str(key), str(value)) for key, value in source_hashes.items()
                    )))
                    self._diagnostics = GametaRefreshDiagnostics(
                        status="unchanged", version=str(version), snapshot_path=str(path),
                    )
                    return
            except (OSError, ValueError, TypeError):
                continue

    @property
    def diagnostics(self) -> dict[str, Any]:
        with self._lock:
            return self._diagnostics.as_dict()

    def _accepted_event(self, event: object | None) -> bool:
        if event is None:
            return True
        return bool(getattr(event, "verified_local", False)) and getattr(event, "event_type", None) in _REFRESH_EVENT_TYPES

    def trigger(self, event: object | None = None) -> bool:
        """Schedule one refresh; return immediately when rejected/coalesced/backed off."""
        if not self._accepted_event(event):
            return False
        with self._lock:
            if self._closed:
                return False
            if self._future is not None and not self._future.done():
                self._diagnostics = GametaRefreshDiagnostics(**{
                    **self._diagnostics.as_dict(), "status": "coalesced",
                    "coalesced": self._diagnostics.coalesced + 1,
                })
                return False
            now = self._clock()
            if now < self._next_allowed:
                self._diagnostics = GametaRefreshDiagnostics(**{
                    **self._diagnostics.as_dict(), "status": "backoff",
                })
                return False
            self._diagnostics = GametaRefreshDiagnostics(
                last_attempt=_utc_now(), status="scheduled", version=self._diagnostics.version,
                snapshot_path=self._diagnostics.snapshot_path, coalesced=self._diagnostics.coalesced,
            )
            self._future = self._executor.submit(self._refresh)
            return True

    def _refresh(self) -> None:
        try:
            snapshot = self.provider.fetch(self.star_code)
            fingerprint = _fingerprint(snapshot)
            with self._lock:
                previous = self._fingerprint
            if previous == fingerprint:
                with self._lock:
                    self._backoff = self._initial_backoff
                    self._next_allowed = 0.0
                    self._diagnostics = GametaRefreshDiagnostics(
                        last_attempt=self._diagnostics.last_attempt, status="unchanged",
                        version=snapshot.snapshot_version, snapshot_path=self._diagnostics.snapshot_path,
                        coalesced=self._diagnostics.coalesced,
                    )
                return
            filename = f"gameta-{self.star_code}-{snapshot.snapshot_sha256[:16]}.json"
            path = (GametaLiveProvider.write_snapshot(snapshot, self.snapshot_dir / filename)
                    if self.snapshot_dir is not None else None)
            with self._lock:
                self._fingerprint = fingerprint
                self._backoff = self._initial_backoff
                self._next_allowed = 0.0
                self._diagnostics = GametaRefreshDiagnostics(
                    last_attempt=self._diagnostics.last_attempt, status="updated",
                    version=snapshot.snapshot_version, snapshot_path=str(path) if path else None,
                    coalesced=self._diagnostics.coalesced,
                )
        except Exception as exc:
            with self._lock:
                self._next_allowed = self._clock() + self._backoff
                self._backoff = min(self._max_backoff, max(self._initial_backoff, self._backoff * 2 or self._initial_backoff))
                self._diagnostics = GametaRefreshDiagnostics(
                    last_attempt=self._diagnostics.last_attempt, status="error",
                    version=self._diagnostics.version, snapshot_path=self._diagnostics.snapshot_path,
                    error=_redact(exc, self.star_code), coalesced=self._diagnostics.coalesced,
                )

    def close(self) -> None:
        with self._lock:
            self._closed = True
        if self._owns_executor:
            self._executor.shutdown(wait=True, cancel_futures=True)


__all__ = ["GametaRefreshDiagnostics", "GametaRefreshManager"]
