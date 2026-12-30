# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Local event/session persistence for read-only intelligence observations."""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
import json
import math
import sqlite3
from pathlib import Path
from typing import Any, Mapping


def _iso(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _json(value: Any) -> str:
    if is_dataclass(value):
        value = asdict(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


class IntelligenceStore:
    """Small SQLite ledger that never stores commands or game mutations."""

    def __init__(self, path: str | Path | sqlite3.Connection = ":memory:") -> None:
        self._owned = not isinstance(path, sqlite3.Connection)
        self.connection = sqlite3.connect(str(path)) if self._owned else path
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS intelligence_sessions (
                id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, ended_at TEXT,
                initial_state TEXT NOT NULL, provenance_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS intelligence_events (
                id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES intelligence_sessions(id),
                event_type TEXT NOT NULL, observed_at TEXT NOT NULL, state TEXT,
                confidence REAL, roi_json TEXT, provider TEXT, diagnostics_json TEXT,
                raw_evidence_json TEXT, provenance_json TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_intelligence_events_session ON intelligence_events(session_id, observed_at, id);
        """)
        self.connection.commit()

    def close(self) -> None:
        if self._owned:
            self.connection.close()

    def __enter__(self) -> "IntelligenceStore":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def start_session(self, started_at: datetime, *, initial_state: str = "session", provenance: Mapping[str, Any] | None = None) -> int:
        cur = self.connection.execute(
            "INSERT INTO intelligence_sessions(started_at, initial_state, provenance_json) VALUES (?, ?, ?)",
            (_iso(started_at), initial_state, _json(provenance or {})),
        )
        self.connection.commit()
        return int(cur.lastrowid)

    def record_event(
        self, session_id: int, *, event_type: str, observed_at: datetime, state: str | None = None,
        confidence: float | None = None, roi: Any = None, provider: str | None = None,
        diagnostics: Any = (), raw_evidence: Any = None, provenance: Mapping[str, Any] | None = None,
    ) -> int:
        if confidence is not None and (
            not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0
        ):
            raise ValueError("confidence must be between 0 and 1")
        cur = self.connection.execute(
            """INSERT INTO intelligence_events
               (session_id, event_type, observed_at, state, confidence, roi_json, provider,
                diagnostics_json, raw_evidence_json, provenance_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (session_id, event_type, _iso(observed_at), state, confidence, _json(roi) if roi is not None else None,
             provider, _json(diagnostics), _json(raw_evidence), _json(provenance or {})),
        )
        self.connection.commit()
        return int(cur.lastrowid)

    def record_detection(self, session_id: int, detection: Any) -> int:
        return self.record_event(
            session_id, event_type=getattr(detection, "kind", "evidence"), observed_at=detection.captured_at,
            confidence=detection.confidence, roi=detection.roi, provider=detection.provider,
            diagnostics=detection.diagnostics, raw_evidence=detection.raw_evidence, provenance=detection.provenance,
        )

    def record_transition(self, session_id: int, transition: Any) -> int:
        evidence = transition.evidence
        return self.record_event(
            session_id, event_type="state_transition", observed_at=transition.occurred_at,
            state=f"{transition.from_state.value}->{transition.to_state.value}", confidence=evidence.confidence,
            diagnostics=(evidence.reason,), raw_evidence=evidence.raw_evidence,
            provider=evidence.source, provenance=evidence.provenance,
        )

    def end_session(self, session_id: int, ended_at: datetime) -> None:
        self.connection.execute("UPDATE intelligence_sessions SET ended_at=? WHERE id=?", (_iso(ended_at), session_id))
        self.connection.commit()

    def events(self, session_id: int) -> list[dict[str, Any]]:
        return [dict(row) for row in self.connection.execute(
            "SELECT * FROM intelligence_events WHERE session_id=? ORDER BY observed_at, id", (session_id,)
        )]


EventStore = IntelligenceStore

__all__ = ["IntelligenceStore", "EventStore"]
