# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Small, dependency-free presentation tokens for offline desktop surfaces.

These tokens match Petit Planet's real in-game HUD language: warm translucent
espresso/cocoa capsules with crisp warm-ivory text and honey-butter gold
accents in Dark Mode, and warm sunlit cream/ivory capsules with espresso-brown
ink in Light Mode.  They are UI surface tokens only and are intentionally kept
separate from creature quality tiers (gold / purple / grey / vivid).  No purple
chrome token is defined.
"""

from __future__ import annotations

from dataclasses import dataclass


SUPPORTED_THEMES = ("system", "dark", "light")
SUPPORTED_LOCALES = ("vi", "en")


@dataclass(frozen=True, slots=True)
class ThemeTokens:
    background: str
    surface: str
    surface_alt: str
    foreground: str
    muted: str
    accent: str
    border: str
    notification_foreground: str = "#35271c"
    highlight: str = "#f6d469"
    highlight_foreground: str = "#35271c"
    font_family: str = "Segoe UI"
    display_font_family: str = "PetitPlanetVN"
    surface_top: str = "#42352a"
    sheen: str = "#8a7562"
    pill_border: str = "#635141"
    icon_tile_bg: str = "#faf3e3"
    icon_tile_border: str = "#5c4636"
    highlight_border: str = "#cfa338"
    chip_tint_fauna: str = "#493b2f"
    chip_tint_gather: str = "#43372c"


THEME_TOKENS = {
    "dark": ThemeTokens(
        background="#2c221a",
        surface="#362b22",
        surface_alt="#4a3c30",
        foreground="#fffdf7",
        muted="#e4d6c1",
        accent="#f4ce6a",
        border="#725f4e",
        notification_foreground="#35271c",
        highlight="#f6d469",
        highlight_foreground="#35271c",
        surface_top="#413429",
        sheen="#8a7562",
        pill_border="#635141",
        icon_tile_bg="#faf3e3",
        icon_tile_border="#5c4636",
        highlight_border="#cfa338",
        chip_tint_fauna="#493b2f",
        chip_tint_gather="#43372c",
    ),
    "light": ThemeTokens(
        background="#efe6d5",
        surface="#faf4e6",
        surface_alt="#f1e7d3",
        foreground="#3b2d22",
        muted="#7a634f",
        accent="#c88a2b",
        border="#d5c3a8",
        notification_foreground="#35271c",
        highlight="#f8dc7d",
        highlight_foreground="#35271c",
        surface_top="#fffdf7",
        sheen="#fffefb",
        pill_border="#cbb79b",
        icon_tile_bg="#fffaf0",
        icon_tile_border="#5c4636",
        highlight_border="#c99b34",
        chip_tint_fauna="#f1e6d0",
        chip_tint_gather="#ece2cc",
    ),
}


@dataclass(frozen=True, slots=True)
class ActivityTierStyle:
    """Cozy Petit Planet card styling strictly for fauna Activity Overlay tiers.

    Isolated from :class:`ThemeTokens` so Status Bar chrome remains strictly
    zero-purple while fauna Activity cards unmistakably reflect Trắng (white),
    Tím (purple), and Vàng (gold) creature quality tiers.
    """

    surface_top: str
    surface_bottom: str
    border: str
    emblem_ring: str
    title: str
    metadata: str
    sheen: str
    sparkle_primary: str | None = None
    sparkle_secondary: str | None = None
    border_width: float = 1.5


ACTIVITY_TIER_STYLES: dict[tuple[str, bool], ActivityTierStyle] = {
    # Trắng (Common / Xám fauna): luminous frosted warm-ivory translucent
    # white ribbon with crisp regular-weight espresso ink for airy legibility
    # on both dark water and bright snow, separating cleanly from Purple & Gold.
    ("white", True): ActivityTierStyle(
        surface_top="#f4f0e8",
        surface_bottom="#e5ded2",
        border="#d6cec0",
        emblem_ring="#bfb5a4",
        title="#362b22",
        metadata="#5c4d40",
        sheen="#ffffff",
        sparkle_primary=None,
        sparkle_secondary=None,
        border_width=0.0,
    ),
    ("white", False): ActivityTierStyle(
        surface_top="#faf7f0",
        surface_bottom="#ece4d6",
        border="#d5cbbd",
        emblem_ring="#c7bcaa",
        title="#352a21",
        metadata="#5d4e41",
        sheen="#ffffff",
        sparkle_primary=None,
        sparkle_secondary=None,
        border_width=0.0,
    ),
    # Tím (Purple / Rare fauna — ONLY on Activity Overlay, NEVER on Status Bar):
    # unmistakably rich translucent violet-purple banner ribbon fading smoothly to 0%.
    ("purple", True): ActivityTierStyle(
        surface_top="#6d41a6",
        surface_bottom="#4d2a7d",
        border="#dcbdff",
        emblem_ring="#e6d0ff",
        title="#ffffff",
        metadata="#efe2ff",
        sheen="#f0e0ff",
        sparkle_primary="#f0dcff",
        sparkle_secondary=None,
        border_width=0.0,
    ),
    ("purple", False): ActivityTierStyle(
        surface_top="#ead7ff",
        surface_bottom="#d6b8fb",
        border="#9b66db",
        emblem_ring="#b88ae6",
        title="#3e1e68",
        metadata="#603d8a",
        sheen="#ffffff",
        sparkle_primary="#8f54d6",
        sparkle_secondary=None,
        border_width=0.0,
    ),
    # Vàng (Gold / Exclusive / Vivid fauna):
    # unmistakably luminous warm honey-amber-gold banner ribbon fading smoothly to 0%,
    # rich enough for crisp regular-weight warm-ivory text on bright snow and dark water.
    ("gold", True): ActivityTierStyle(
        surface_top="#ad720e",
        surface_bottom="#835207",
        border="#ffe070",
        emblem_ring="#f5d576",
        title="#fffdf0",
        metadata="#fceec2",
        sheen="#fff6c7",
        sparkle_primary="#ffec8a",
        sparkle_secondary="#fff9d9",
        border_width=0.0,
    ),
    ("gold", False): ActivityTierStyle(
        surface_top="#fde798",
        surface_bottom="#f4cd5c",
        border="#d4a32c",
        emblem_ring="#d4a32c",
        title="#4e3206",
        metadata="#744f12",
        sheen="#ffffff",
        sparkle_primary="#c98b10",
        sparkle_secondary="#ebb938",
        border_width=0.0,
    ),
}


def normalize_activity_tier(value: object) -> str | None:
    """Normalize a verified creature tier into ``white``, ``purple``, or ``gold``."""
    if not isinstance(value, str):
        return None
    token = " ".join(value.casefold().strip().replace("_", " ").split())
    if token.startswith("q-"):
        token = token[2:]
    if token in {"gold", "gold exclusive", "gold radiant", "gold radiant exclusive",
                 "vivid", "radiant", "stellar", "vàng", "vàng độc quyền",
                 "vàng rực rỡ", "vàng rực rỡ độc quyền", "sặc sỡ", "cấp sao"}:
        return "gold"
    if token in {"purple", "rare", "tím", "hiếm"}:
        return "purple"
    if token in {"white", "grey", "gray", "common", "xám", "trắng", "thường"}:
        return "white"
    return None


def resolve_activity_tier_style(tier: object, *, is_dark: bool) -> ActivityTierStyle | None:
    """Return the cozy Activity Overlay tier palette, or ``None`` for neutral gather cards."""
    normalized = normalize_activity_tier(tier)
    if normalized is None:
        return None
    return ACTIVITY_TIER_STYLES.get((normalized, bool(is_dark)))


def normalize_theme(value: object) -> str:
    value = str(value or "system").strip().casefold()
    return value if value in SUPPORTED_THEMES else "system"


@dataclass(frozen=True, slots=True)
class ManagerPalette:
    """Cozy Petit Planet x HoYoPlay desktop palette for Manager Window & Tray Popup.

    Kept strictly separate from :class:`ThemeTokens` (HUD Status Bar overlay)
    so overlay chrome remains untouched while desktop cards, toggles, pills,
    and floating menus have crisp elevated surfaces in Dark and Light modes.
    """

    is_dark: bool
    window_bg: str
    header_bg: str
    card_bg: str
    card_alt: str
    card_hover: str
    card_border: str
    divider: str
    input_bg: str
    input_readonly_bg: str
    input_border: str
    input_focus: str
    fg: str
    fg_secondary: str
    muted: str
    accent_gold: str
    accent_gold_hover: str
    accent_gold_pressed: str
    accent_gold_fg: str
    pill_bg: str
    pill_hover: str
    pill_border: str
    pill_active_bg: str
    pill_active_fg: str
    toggle_off_bg: str
    toggle_off_hover: str
    toggle_on_bg: str
    toggle_on_hover: str
    toggle_thumb_off: str
    toggle_thumb_on: str
    status_green_dot: str
    status_green_bg: str
    status_green_border: str
    status_green_fg: str
    status_amber_dot: str
    status_amber_bg: str
    status_amber_border: str
    status_amber_fg: str
    status_red_dot: str
    status_red_bg: str
    status_red_border: str
    status_red_fg: str
    danger_bg: str
    danger_hover: str
    danger_fg: str
    danger_border: str
    badge_bg: str
    badge_fg: str
    badge_border: str
    tree_bg: str
    tree_alt: str
    tree_head_bg: str
    tree_head_fg: str
    tree_sel_bg: str
    tree_sel_fg: str
    scroll_trough: str
    scroll_thumb: str
    scroll_thumb_hover: str
    popup_bg: str
    popup_border: str
    popup_hover: str
    tier_gold_fg: str
    tier_purple_fg: str
    font_family: str = "Segoe UI"
    rail_bg: str = "#19130F"
    rail_hover_bg: str = "#2A211A"
    rail_active_bg: str = "#342920"
    rail_active_border: str = "#5A4632"
    rail_active_fg: str = "#F5C451"
    rail_icon_fg: str = "#B5A490"
    window_border: str = "#45372C"


LIVE_STATUS_COLORS: dict[str, str] = {
    "connected": "#4ADE80",
    "waiting_overlay": "#F59E0B",
    "connecting": "#F59E0B",
    "not_found": "#EF4444",
    "error": "#EF4444",
}


def resolve_live_status(
    *,
    game_running: bool,
    overlay_running: bool,
    error: bool = False,
) -> tuple[str, str, str]:
    """Return ``(state_key, dot_hex, i18n_label_key)`` for live status badges."""
    if error:
        return ("error", LIVE_STATUS_COLORS["error"], "status.live_error")
    if game_running and overlay_running:
        return ("connected", LIVE_STATUS_COLORS["connected"], "status.live_connected")
    if game_running and not overlay_running:
        return ("waiting_overlay", LIVE_STATUS_COLORS["waiting_overlay"], "status.live_waiting_overlay")
    if not game_running and overlay_running:
        return ("connecting", LIVE_STATUS_COLORS["connecting"], "status.live_connecting")
    return ("not_found", LIVE_STATUS_COLORS["not_found"], "status.live_not_found")


MANAGER_PALETTES: dict[str, ManagerPalette] = {
    "dark": ManagerPalette(
        is_dark=True,
        window_bg="#1F1813",
        header_bg="#261E18",
        card_bg="#2D241D",
        card_alt="#372C24",
        card_hover="#43352B",
        card_border="#4B3C30",
        divider="#3F3228",
        input_bg="#221B15",
        input_readonly_bg="#261E18",
        input_border="#544336",
        input_focus="#F5C451",
        fg="#FAF4EA",
        fg_secondary="#D8C8B4",
        muted="#A8957E",
        accent_gold="#F5C451",
        accent_gold_hover="#FAD373",
        accent_gold_pressed="#DDA936",
        accent_gold_fg="#261A0E",
        pill_bg="#382D24",
        pill_hover="#47392E",
        pill_border="#554437",
        pill_active_bg="#F5C451",
        pill_active_fg="#261A0E",
        toggle_off_bg="#4C3E32",
        toggle_off_hover="#5C4B3D",
        toggle_on_bg="#F5C451",
        toggle_on_hover="#FAD373",
        toggle_thumb_off="#EDE2D0",
        toggle_thumb_on="#261A0E",
        status_green_dot="#4ADE80",
        status_green_bg="#1F3326",
        status_green_border="#2F593D",
        status_green_fg="#B6F4CA",
        status_amber_dot="#F59E0B",
        status_amber_bg="#3A2D19",
        status_amber_border="#6A4E21",
        status_amber_fg="#FDE09A",
        status_red_dot="#EF4444",
        status_red_bg="#3A2121",
        status_red_border="#6B3333",
        status_red_fg="#FECACA",
        danger_bg="#3B2220",
        danger_hover="#512E2B",
        danger_fg="#FCA5A5",
        danger_border="#6E3935",
        badge_bg="#3E3224",
        badge_fg="#F5C451",
        badge_border="#6C5532",
        tree_bg="#261E18",
        tree_alt="#2B221B",
        tree_head_bg="#211A14",
        tree_head_fg="#EBC974",
        tree_sel_bg="#4D3B23",
        tree_sel_fg="#FFF8E8",
        scroll_trough="#231B16",
        scroll_thumb="#554437",
        scroll_thumb_hover="#6E5A49",
        popup_bg="#251D17",
        popup_border="#584638",
        popup_hover="#3A2F26",
        tier_gold_fg="#F5C451",
        tier_purple_fg="#C89BFF",
        rail_bg="#18120E",
        rail_hover_bg="#2B221B",
        rail_active_bg="#352920",
        rail_active_border="#5D4833",
        rail_active_fg="#F5C451",
        rail_icon_fg="#B8A793",
        window_border="#45372C",
    ),
    "light": ManagerPalette(
        is_dark=False,
        window_bg="#F2EADF",
        header_bg="#F8F3E9",
        card_bg="#FFFDF8",
        card_alt="#F4EDE0",
        card_hover="#EAE0CE",
        card_border="#DFD2BC",
        divider="#E6DAC5",
        input_bg="#FAF6EE",
        input_readonly_bg="#F3ECE0",
        input_border="#CFC0A6",
        input_focus="#C98A1C",
        fg="#2F2319",
        fg_secondary="#594738",
        muted="#7D6957",
        accent_gold="#F5C451",
        accent_gold_hover="#F8CE6C",
        accent_gold_pressed="#DFA830",
        accent_gold_fg="#261A0E",
        pill_bg="#EFE6D6",
        pill_hover="#E4D7C0",
        pill_border="#D4C4A9",
        pill_active_bg="#F5C451",
        pill_active_fg="#261A0E",
        toggle_off_bg="#D4C5AE",
        toggle_off_hover="#C6B59B",
        toggle_on_bg="#F5C451",
        toggle_on_hover="#E9B439",
        toggle_thumb_off="#FFFDF8",
        toggle_thumb_on="#261A0E",
        status_green_dot="#4ADE80",
        status_green_bg="#E8F8EE",
        status_green_border="#9CE0B5",
        status_green_fg="#156936",
        status_amber_dot="#F59E0B",
        status_amber_bg="#FEF5E3",
        status_amber_border="#EFC97D",
        status_amber_fg="#9A5B04",
        status_red_dot="#EF4444",
        status_red_bg="#FDECEC",
        status_red_border="#F2B2B2",
        status_red_fg="#B42318",
        danger_bg="#FDF0EE",
        danger_hover="#FADCD8",
        danger_fg="#B42318",
        danger_border="#E8B2AB",
        badge_bg="#FDF1D0",
        badge_fg="#8C5D0E",
        badge_border="#E5C374",
        tree_bg="#FFFDF8",
        tree_alt="#F8F2E7",
        tree_head_bg="#F2E9D9",
        tree_head_fg="#6F4C16",
        tree_sel_bg="#FBE7AE",
        tree_sel_fg="#2A1D12",
        scroll_trough="#EFE7D8",
        scroll_thumb="#CBB79A",
        scroll_thumb_hover="#B49D7C",
        popup_bg="#FFFDF8",
        popup_border="#D5C5AA",
        popup_hover="#F2E9D8",
        tier_gold_fg="#B47608",
        tier_purple_fg="#7C3AED",
        rail_bg="#EAE0D0",
        rail_hover_bg="#DDD1BD",
        rail_active_bg="#FFFDF8",
        rail_active_border="#DFC482",
        rail_active_fg="#B87812",
        rail_icon_fg="#6C5948",
        window_border="#D5C6AE",
    ),
}


def resolve_manager_palette(value: object, *, system_dark: bool = True) -> ManagerPalette:
    """Resolve Dark/Light/System into a :class:`ManagerPalette`."""
    theme = normalize_theme(value)
    if theme == "system":
        theme = "dark" if system_dark else "light"
    return MANAGER_PALETTES[theme]


def resolve_theme(value: object, *, system_dark: bool = True) -> ThemeTokens:
    theme = normalize_theme(value)
    if theme == "system":
        theme = "dark" if system_dark else "light"
    return THEME_TOKENS[theme]


def normalize_locale(value: object) -> str:
    value = str(value or "vi").strip().casefold().replace("_", "-")
    return "en" if value.startswith("en") else "vi"


LABELS = {
    "vi": {
        "theme": "Chủ đề",
        "system": "Theo hệ thống",
        "dark": "Tối",
        "light": "Sáng",
        "telemetry_unavailable": "Chưa có dữ liệu hệ thống",
    },
    "en": {
        "theme": "Theme",
        "system": "System",
        "dark": "Dark",
        "light": "Light",
        "telemetry_unavailable": "System data unavailable",
    },
}


def label(key: str, locale: object = "vi") -> str:
    return LABELS[normalize_locale(locale)].get(key, key)


__all__ = [
    "ACTIVITY_TIER_STYLES", "ActivityTierStyle",
    "LABELS", "LIVE_STATUS_COLORS", "MANAGER_PALETTES", "ManagerPalette",
    "SUPPORTED_LOCALES", "SUPPORTED_THEMES", "THEME_TOKENS", "ThemeTokens",
    "label", "normalize_activity_tier", "normalize_locale", "normalize_theme",
    "resolve_activity_tier_style", "resolve_live_status", "resolve_manager_palette",
    "resolve_theme",
]
