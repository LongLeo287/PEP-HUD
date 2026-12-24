# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Narrow, read-only presentation projections for planet snapshots.

Raw provider snapshots deliberately retain every quality and colour field for
provenance.  This module only selects the small set that the overlay is
allowed to present; it never rewrites the source rows or infers quality from a
colour swatch.
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from .catalog_terms import creature_tier


PRESENTATION_DOMAINS = frozenset({
    "fish", "bug", "bugs", "insect", "insects",
    "shore", "shore_creature", "shore_creatures", "sea_creature",
    "sea_creatures", "shellfish",
})
PRESENTATION_QUALITY_ALIASES = {
    "gold": "gold",
    "stellar": "gold",
    "purple": "purple",
    "rare": "purple",
    "vivid": "vivid",
    "radiant": "vivid",
    "đặc biệt": "gold",
    "hiếm": "purple",
}
_DOMAIN_ALIASES = {
    "bug": "bugs", "insect": "bugs", "insects": "bugs",
    "shore_creature": "shore", "shore_creatures": "shore",
    "sea_creature": "shore", "sea_creatures": "shore", "shellfish": "shore",
}
_QUALITY_FIELDS = ("tag", "label", "name", "tier", "rarity", "quality", "raw")


def presentation_domain(value: Any) -> str | None:
    """Return the canonical presentation domain, or ``None`` if excluded."""

    if not isinstance(value, str):
        return None
    token = "_".join(value.casefold().strip().replace("-", "_").split())
    if token not in PRESENTATION_DOMAINS:
        return None
    return _DOMAIN_ALIASES.get(token, token)


def _quality_values(value: Any):
    if isinstance(value, Mapping):
        for key in _QUALITY_FIELDS:
            if key in value:
                yield from _quality_values(value[key])
    elif isinstance(value, str):
        yield value


def presentation_quality_token(value: Any) -> str | None:
    """Map an explicit raw quality token to its presentation class.

    Only quality/tag/name fields are inspected.  In particular, a ``color``
    field can never make an otherwise lower-tier row eligible.
    """

    for value in _quality_values(value):
        token = " ".join(value.casefold().strip().replace("_", " ").split())
        if token in PRESENTATION_QUALITY_ALIASES:
            return PRESENTATION_QUALITY_ALIASES[token]
        if (tier := creature_tier(token)) in {"q-gold", "q-purple"}:
            return tier.removeprefix("q-")
        # Catalog quality classes contain an explicit radiant suffix.  This
        # is still a quality fact, unlike a colour swatch, so preserve it as
        # the vivid/radiant presentation class.
        if token == "gold exclusive":
            return "gold"
        if token in {"gold radiant", "gold radiant exclusive"}:
            return "vivid"
    return None


def _entry_quality(entry: Mapping[str, Any]) -> str | None:
    quality = presentation_quality_token(entry.get("quality_raw"))
    if quality is not None:
        return quality
    return presentation_quality_token(entry.get("quality_tag"))


def filter_presentation_entries(entries) -> tuple[Mapping[str, Any], ...]:
    """Select fish/bug/shore rows with an explicit supported raw quality."""

    selected = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        if presentation_domain(entry.get("domain")) is None or _entry_quality(entry) is None:
            continue
        selected.append(deepcopy(entry))
    return tuple(selected)


def filter_presentation_contents(contents: Mapping[str, Any]) -> dict[str, tuple[Mapping[str, Any], ...]]:
    """Return a detached domain projection while leaving ``contents`` raw."""

    result: dict[str, list[Mapping[str, Any]]] = {}
    for source_domain, rows in contents.items():
        domain = presentation_domain(source_domain)
        if domain is None or not isinstance(rows, (list, tuple)):
            continue
        for entry in filter_presentation_entries(rows):
            result.setdefault(domain, []).append(entry)
    return {domain: tuple(rows) for domain, rows in result.items()}


def filter_presentation_tiers(
    tiers: Mapping[str, Mapping[str, Any]], *, preserve_unrelated: bool = False,
) -> dict[str, dict[str, int]]:
    """Filter overlay tier breakdowns without changing event/count totals.

    ``preserve_unrelated`` supports the existing local activity strip, which
    has established non-planet chips (for example wood and flowers).  Planet
    snapshot projections use the strict default.
    """

    result: dict[str, dict[str, int]] = {}
    for source_domain, values in tiers.items():
        if not isinstance(values, Mapping):
            continue
        if presentation_domain(source_domain) is None:
            if preserve_unrelated:
                result[str(source_domain)] = {
                    str(raw_quality): count for raw_quality, count in values.items()
                    if type(count) is int and count > 0
                }
            continue
        selected: dict[str, int] = {}
        for raw_quality, count in values.items():
            quality = presentation_quality_token(raw_quality)
            if quality is None or type(count) is not int or count <= 0:
                continue
            selected[quality] = selected.get(quality, 0) + count
        if selected:
            # Keep the source key so the existing status-chip labels remain
            # compatible (insect and shellfish are established local keys).
            result[str(source_domain)] = selected
    return result
