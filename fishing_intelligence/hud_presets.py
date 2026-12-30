# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""1-Click HUD Presets for PEP HUD v1.0.4+ (Full, Minimal, Orders Grind, Livestream).

Applies cohesive HUD configurations atomically and detects whether current
settings match a built-in preset or have been manually customized (``"custom"``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping

from .overlay_settings import OverlaySettings


HUD_PRESET_FULL = "full"
HUD_PRESET_MINIMAL = "minimal"
HUD_PRESET_ORDERS_GRIND = "orders_grind"
HUD_PRESET_LIVESTREAM = "livestream"
HUD_PRESET_CUSTOM = "custom"

HUD_PRESET_KEYS: tuple[str, ...] = (
    HUD_PRESET_FULL,
    HUD_PRESET_MINIMAL,
    HUD_PRESET_ORDERS_GRIND,
    HUD_PRESET_LIVESTREAM,
)


@dataclass(frozen=True, slots=True)
class HudPresetSpec:
    """Declarative definition of one 1-Click HUD Preset."""

    key: str
    label_key: str
    desc_key: str
    fields: Mapping[str, Any]


HUD_PRESETS: Mapping[str, HudPresetSpec] = {
    HUD_PRESET_FULL: HudPresetSpec(
        key=HUD_PRESET_FULL,
        label_key="presets.full",
        desc_key="presets.full_desc",
        fields={
            "row1_compact": False,
            "row2_enabled": True,
            "row2_compact": False,
            "show_status_gather_row": True,
            "row3_compact": False,
            "activity_overlay_enabled": True,
            "visible": True,
            "activity_auto_hide_enabled": True,
            "activity_auto_hide_seconds": 4,
            "show_orders_overlay": True,
            "orders_overlay_compact": False,
            "show_checklist_overlay": True,
            "checklist_overlay_compact": False,
            "streamer_mode": False,
            "exclude_from_capture": False,
        },
    ),
    HUD_PRESET_MINIMAL: HudPresetSpec(
        key=HUD_PRESET_MINIMAL,
        label_key="presets.minimal",
        desc_key="presets.minimal_desc",
        fields={
            "row1_compact": True,
            "row2_enabled": True,
            "row2_compact": True,
            "show_status_gather_row": False,
            "row3_compact": True,
            "activity_overlay_enabled": True,
            "visible": True,
            "activity_auto_hide_enabled": True,
            "activity_auto_hide_seconds": 3,
            "show_orders_overlay": False,
            "orders_overlay_compact": True,
            "show_checklist_overlay": False,
            "checklist_overlay_compact": True,
            "streamer_mode": False,
            "exclude_from_capture": False,
        },
    ),
    HUD_PRESET_ORDERS_GRIND: HudPresetSpec(
        key=HUD_PRESET_ORDERS_GRIND,
        label_key="presets.orders_grind",
        desc_key="presets.orders_grind_desc",
        fields={
            "row1_compact": True,
            "row2_enabled": True,
            "row2_compact": True,
            "show_status_gather_row": False,
            "row3_compact": True,
            "activity_overlay_enabled": True,
            "visible": True,
            "activity_auto_hide_enabled": True,
            "activity_auto_hide_seconds": 3,
            "show_orders_overlay": True,
            "orders_overlay_compact": False,
            "show_checklist_overlay": False,
            "checklist_overlay_compact": True,
            "order_complete_sound_enabled": True,
            "streamer_mode": False,
            "exclude_from_capture": False,
        },
    ),
    HUD_PRESET_LIVESTREAM: HudPresetSpec(
        key=HUD_PRESET_LIVESTREAM,
        label_key="presets.livestream",
        desc_key="presets.livestream_desc",
        fields={
            "streamer_mode": True,
            "exclude_from_capture": True,
            "row1_compact": True,
            "row2_enabled": True,
            "row2_compact": True,
            "show_status_gather_row": False,
            "row3_compact": True,
            "activity_overlay_enabled": True,
            "visible": True,
            "activity_auto_hide_enabled": True,
            "activity_auto_hide_seconds": 4,
            "show_orders_overlay": True,
            "orders_overlay_compact": False,
            "show_checklist_overlay": True,
            "checklist_overlay_compact": True,
        },
    ),
}


def apply_hud_preset(settings: OverlaySettings, preset_key: str) -> OverlaySettings:
    """Return a clamped copy of ``settings`` with all fields of ``preset_key`` applied."""
    key = str(preset_key or "").strip().casefold()
    spec = HUD_PRESETS.get(key)
    if spec is None:
        raise ValueError(f"unknown HUD preset: {preset_key!r}")
    return replace(settings, **dict(spec.fields)).clamped()


def detect_active_hud_preset(settings: OverlaySettings) -> str:
    """Return the matching built-in preset key, or ``'custom'`` if diverged."""
    for key in HUD_PRESET_KEYS:
        spec = HUD_PRESETS[key]
        matched = True
        for field_name, expected in spec.fields.items():
            actual = getattr(settings, field_name, None)
            if isinstance(expected, bool):
                if bool(actual) is not expected:
                    matched = False
                    break
            elif actual != expected:
                matched = False
                break
        if matched:
            return key
    return HUD_PRESET_CUSTOM


__all__ = [
    "HUD_PRESETS",
    "HUD_PRESET_CUSTOM",
    "HUD_PRESET_FULL",
    "HUD_PRESET_KEYS",
    "HUD_PRESET_LIVESTREAM",
    "HUD_PRESET_MINIMAL",
    "HUD_PRESET_ORDERS_GRIND",
    "HudPresetSpec",
    "apply_hud_preset",
    "detect_active_hud_preset",
]
