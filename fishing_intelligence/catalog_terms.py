# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Vietnamese display terms and stable keys for the creature catalog."""

import re
import unicodedata


CREATURE_DOMAINS = frozenset({"fish", "insects", "shore_creatures"})
CREATURE_TIERS = {
    "q-grey": ("Thường", "Xám"),
    "q-purple": ("Hiếm", "Tím"),
    "q-gold": ("Đặc Biệt", "Vàng"),
}
CONDITION_FIELDS = ("season", "time_reference", "weather")
ANY_LABELS = {"season": "Quanh năm", "time_reference": "Cả ngày", "weather": "Mọi thời tiết"}
_ZONE_CODES = {
    "đặc sản đảo sao mùa tuyết phủ": "H84",
    "đặc sản đảo sao khu h83 hexia": "H83",
    "đặc sản đảo sao khu t31 taffeh": "T31",
    "hexia": "HEXIA",
    "taffeh": "TAFFEH",
}
_TERMS = {
    "season": {
        "Quanh năm": ("cả năm", "toàn mùa"),
        "Mùa xuân": ("xuân",), "Mùa hè": ("hè", "hạ", "mùa hạ"),
        "Mùa thu": ("thu",), "Mùa đông": ("đông",),
        "Mùa Tuyết Phủ": (),
    },
    "weather": {"Mọi thời tiết": ("thời tiết bất kỳ", "bất kỳ"), "Mưa": ("trời mưa",),
                "Tuyết": ("trời tuyết",)},
    "time_reference": {"Cả ngày": ("toàn thời gian",), "Ban ngày": (), "Ban đêm": ()},
    "habitat": {
        name: () for name in (
            "Đại dương", "Sông", "Hồ núi", "Hồ đồng bằng", "Vùng ven biển", "Trên không",
            "Cây cối", "Mặt đất", "Đá", "Khóm hoa", "Bụi cây", "Vách núi", "Cây trồng",
        )
    },
    "appearance_place": {
        name: () for name in (
            "Biển ven bờ", "Sông", "Hồ núi", "Hồ đồng bằng", "Dưới thác nước", "Vùng triều",
            "Trên không", "Trên cành cây", "Bãi cỏ", "Gần hoa", "Quặng", "Gần bụi cây",
            "Vách đá", "Gần cây trồng",
        )
    },
}
_LOOKUP = {
    field: {key: label for label, aliases in labels.items() for key in (label.casefold(), *aliases)}
    for field, labels in _TERMS.items()
}
_CLOCK = r"(?:[01]?[0-9]|2[0-3]):[0-5][0-9]"


def text_key(value: str | None) -> str:
    return " ".join(unicodedata.normalize("NFC", str(value or "")).casefold().split())


def clock_value(value: str | None) -> str | None:
    if not isinstance(value, str) or re.fullmatch(_CLOCK, value.strip()) is None:
        return None
    return value.strip().zfill(5)


def clock_range(value: str | None) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    match = re.fullmatch(fr"\s*({_CLOCK})\s*[-–—]\s*({_CLOCK})\s*", value)
    return (match[1].zfill(5), match[2].zfill(5)) if match else None


def term_labels(field: str, value: str | None) -> tuple[str, ...] | None:
    if not isinstance(value, str) or not value.strip():
        return None
    if field == "time_reference" and (bounds := clock_range(value)):
        return ("–".join(bounds),)
    parts = re.split(r"\s*[·,/&]\s*", value.strip()) if field == "season" else [value]
    labels = _LOOKUP[field]
    normalized = [labels.get(text_key(part)) for part in parts]
    if None in normalized or (len(normalized) > 1 and ANY_LABELS.get(field) in normalized):
        return None
    return tuple(dict.fromkeys(normalized))


def term_label(field: str, value: str | None) -> str | None:
    labels = term_labels(field, value)
    return " · ".join(labels) if labels else None


def condition_display(value: str) -> str:
    for field in CONDITION_FIELDS:
        if normalized := term_label(field, value):
            return normalized
    return value.strip()


def same_source_value(field: str, old, new) -> bool:
    if str(old) == str(new):
        return True
    if field == "rarity":
        return (tier := creature_tier(old)) is not None and tier == creature_tier(new)
    if field in _LOOKUP:
        lhs, rhs = term_labels(field, old), term_labels(field, new)
        return lhs is not None and rhs is not None and set(lhs) == set(rhs)
    return False


def creature_tier(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    key = "q-" + text_key(value).removeprefix("q-")
    return key if key in CREATURE_TIERS else None


def creature_zone_code(region: str | None) -> str | None:
    return _ZONE_CODES.get(text_key(region))
