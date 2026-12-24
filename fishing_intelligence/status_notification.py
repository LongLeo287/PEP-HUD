# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Evidence-gated, presentation-only status-bar notifications."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from threading import RLock
from typing import Any, Mapping

from .catalog_terms import term_label
from .presentation_filter import presentation_domain, presentation_quality_token


_CATEGORY_PRESENTATION = {
    "fish": ("Cá", "\U0001f41f"),
    "bugs": ("Côn trùng", "\U0001f997"),
    "shore": ("Sinh vật biển", "\U0001f30a"),
}
_QUALITY_PRESENTATION = {
    "gold": ("Vàng / Stellar", "#FFD477", "◆"),
    "purple": ("Tím / Rare", "#D1AAFF", "◆"),
    "vivid": ("Rực rỡ / Radiant", "#FFE14A", "★"),
}


@dataclass(frozen=True, slots=True)
class StatusNotification:
    """Detached status-bar data; no persistence or game integration."""

    canonical_name: str
    domain: str
    category_label: str
    category_icon: str
    quality: str
    quality_label: str
    quality_color: str
    quality_icon: str
    habitat: str | None = None
    occurrence_key: str = ""
    source: str = "local_event"
    catalog_icon: str | None = None
    zone: str | None = None
    provenance: Mapping[str, Any] = field(default_factory=dict)
    asset_path: str | None = None

    @property
    def location_text(self) -> str | None:
        return self.habitat.strip() if isinstance(self.habitat, str) and self.habitat.strip() else None

    @property
    def value_text(self) -> str:
        value = f"{self.canonical_name} · {self.quality_badge}"
        if self.location_text:
            value += f" · Nơi: {self.location_text}"
        if isinstance(self.zone, str) and self.zone.strip() and self.zone.strip() != self.location_text:
            value += f" · Khu vực: {self.zone.strip()}"
        return value

    @property
    def display_icon(self) -> str:
        icon = self.catalog_icon.strip() if isinstance(self.catalog_icon, str) and self.catalog_icon.strip() else self.category_icon
        return f"{icon} {self.quality_icon}"

    @property
    def quality_badge(self) -> str:
        """Text/icon fallback for hosts that cannot draw the coloured chip."""
        return f"{self.quality_label} {self.quality_icon}"


def _category(event_type: Any, category: Any) -> str | None:
    if event_type == "catch" or category == "fish":
        return "fish"
    if event_type == "insect_catch" or category in {"bug", "bugs", "insect", "insects"}:
        return "bugs"
    if event_type == "shellfish_pickup" or category in {
        "shore", "shore_creature", "shore_creatures", "sea_creature", "sea_creatures", "shellfish",
    }:
        return "shore"
    return presentation_domain(category)


def _build(*, name: Any, domain: Any, quality: Any, habitat: Any, occurrence_key: Any,
           source: str, quality_color: Any = None) -> StatusNotification | None:
    if not isinstance(name, str) or not name.strip():
        return None
    canonical_domain = presentation_domain(domain)
    quality_token = presentation_quality_token(quality)
    if canonical_domain is None or quality_token is None:
        return None
    category_label, category_icon = _CATEGORY_PRESENTATION[canonical_domain]
    quality_label, default_color, quality_icon = _QUALITY_PRESENTATION[quality_token]
    color = quality_color if isinstance(quality_color, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", quality_color) else default_color
    return StatusNotification(
        canonical_name=name.strip(), domain=canonical_domain, category_label=category_label,
        category_icon=category_icon, quality=quality_token, quality_label=quality_label,
        quality_color=color, quality_icon=quality_icon,
        habitat=(term_label("habitat", habitat) or habitat.strip())
        if isinstance(habitat, str) and habitat.strip() else None,
        occurrence_key=str(occurrence_key or ""), source=source,
    )


def notification_from_event(event: Any) -> StatusNotification | None:
    """Build only from a verified local event, never from HUD candidates."""

    if event is None or not getattr(event, "verified_local", False):
        return None
    domain = _category(getattr(event, "event_type", None), getattr(event, "category", None))
    if domain is None:
        return None
    quality = (
        getattr(event, "quality_class", None)
        or getattr(event, "tier", None)
        or getattr(event, "tier_source_value", None)
    )
    catch = getattr(event, "catch", None)
    habitat = getattr(event, "habitat", None)
    if not habitat and catch is not None:
        habitat = getattr(catch, "habitat", None)
    occurrence = f"event:{getattr(event, 'frame_id', '')}:{getattr(event, 'occurred_at', '')}"
    return _build(name=getattr(event, "name", None), domain=domain, quality=quality,
                  habitat=habitat, occurrence_key=occurrence, source="local_event",
                  quality_color=getattr(event, "tier_color", None))


def notification_from_snapshot_entry(entry: Mapping[str, Any], *, snapshot_key: str | None = None) -> StatusNotification | None:
    """Build only from a normalized, hash-verified snapshot row."""

    if not isinstance(entry, Mapping):
        return None
    # Normalized Gameta rows carry both a content hash and snapshot version;
    # an arbitrary HUD/catalog row is not sufficient evidence for this path.
    if not entry.get("source_sha256") or not entry.get("snapshot_version"):
        return None
    quality = entry.get("quality_raw")
    if presentation_quality_token(quality) is None:
        quality = entry.get("quality_tag")
    location = entry.get("habitat") or entry.get("location") or entry.get("position")
    if location is not None and not isinstance(location, str):
        location = str(location)
    identity = entry.get("id") or entry.get("slug") or entry.get("name")
    key = snapshot_key or entry.get("snapshot_sha256") or entry.get("source_sha256") or "snapshot"
    return _build(name=entry.get("name") or entry.get("canonical_name") or entry.get("title"),
                  domain=entry.get("domain"), quality=quality, habitat=location,
                  occurrence_key=f"snapshot:{key}:{identity}", source="verified_snapshot",
                  quality_color=entry.get("quality_color"))


class StatusNotificationGate:
    """Deduplicate an occurrence while retaining the last notification."""

    def __init__(self) -> None:
        self._seen: set[str] = set()
        self._last: StatusNotification | None = None
        self._lock = RLock()

    @property
    def last(self) -> StatusNotification | None:
        with self._lock:
            return self._last

    def accept(self, notification: StatusNotification | None) -> bool:
        if notification is None:
            return False
        key = notification.occurrence_key
        with self._lock:
            if key and key in self._seen:
                return False
            if key:
                self._seen.add(key)
            self._last = notification
            return True

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()
            self._last = None


__all__ = ["StatusNotification", "StatusNotificationGate", "notification_from_event", "notification_from_snapshot_entry"]
