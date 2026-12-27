# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only catch-result panel recognizer contract.

The recognizer consumes panel metadata supplied by an observer/ROI adapter. It
does not capture windows, run OCR, classify silhouettes, or guess missing
identity. OCR and icon adapters remain replaceable; this module only normalizes
their explicit outputs and resolves them against the local catalog.
"""

from __future__ import annotations

import re
import json
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Mapping, Protocol

from .database import CHANGE_CATEGORIES, LocalDatabase
from .i18n import (
    DEFAULT_GAME_LANGUAGE,
    SUPPORTED_LANGUAGES,
    allowed_game_languages,
    normalize_game_language,
    normalize_language,
)
from .ocr_corrections import normalize_banner_ocr_variants

_LOCALE_PRIORITY: dict[str, int] = {code: idx for idx, code in enumerate(SUPPORTED_LANGUAGES)}


_COOP_OVERFLOW_TOAST_PHRASES: tuple[str, ...] = (
    # English Co-op return / overflow-bag / mail dump summary toasts
    "obtained",
    "obtained from",
    "items obtained",
    "returned to bag",
    "returned to backpack",
    "sent to mail",
    "sent to mailbox",
    "bag is full",
    "backpack is full",
    "overflow",
    "co-op reward",
    "coop reward",
    # Vietnamese Co-op return / overflow-bag summary toasts
    "da nhan",
    "nhan duoc",
    "tra ve tui",
    "gui qua thu",
    "tui day",
    "ba lo day",
    "vat pham nhan duoc",
    # CJK / JA / KO / EU generic obtained / bag-full / mail summary toasts
    "获得了",
    "已获得",
    "獲得了",
    "已獲得",
    "背包已满",
    "背包已滿",
    "发送至邮箱",
    "發送至信箱",
    "獲得しました",
    "획득했습니다",
    "obtenido",
    "obtenu",
    "erhalten",
    "получено",
    "ได้รับ",
)

_COOP_OVERFLOW_PREFIX_RE = re.compile(
    r"^(?:obtained|items?\s+obtained|da\s+nhan|nhan\s+duoc|获得了|已获得|獲得了|已獲得|獲得しました|획득했습니다|obtenido|obtenu|erhalten|получено|ได้รับ)(?:\s*[:：\-·]|\s+|$)",
    re.IGNORECASE,
)


def is_coop_overflow_bag_toast(
    ocr_text: str | None,
    *,
    signal_evidence: Mapping[str, Any] | None = None,
    icon_key: str | None = None,
    icon_hash: str | None = None,
    anchor_name: str | None = None,
) -> bool:
    """Return True if a banner looks like a generic Co-op return / overflow-bag summary toast.

    Fail-closed design:
    - Standard single-catch / single-gather reward banners carry a verified
      single-item catalog icon signature (``icon_verified=True`` or ``icon_key``/
      ``icon_hash`` on a standard ``activity_banner_row_*`` / ``catch_result_*``
      slot) and NEVER match bulk Co-op bag-return summary phrases.
    - Generic bulk summary toasts (e.g. ``"Obtained"``, ``"Đã nhận"``,
      ``"获得了"``, ``"Returned to bag"``, ``"Sent to mail"``, ``"背包已满"``)
      without a verified single-item icon signature are filtered cleanly so
      Co-op island returns never double-count items.
    """
    if not isinstance(ocr_text, str) or not ocr_text.strip():
        return False
    sig = signal_evidence if isinstance(signal_evidence, Mapping) else {}
    has_verified_icon = bool(sig.get("icon_verified")) or bool(icon_key or icon_hash)
    is_standard_slot = bool(
        isinstance(anchor_name, str)
        and anchor_name.startswith(("activity_banner_row_", "catch_result_"))
    )
    folded_raw = unicodedata.normalize("NFKC", ocr_text).strip().casefold()
    folded_ascii = "".join(
        ch for ch in unicodedata.normalize("NFD", folded_raw)
        if unicodedata.category(ch) != "Mn"
    ).replace("đ", "d")
    folded_ascii = " ".join(folded_ascii.split())
    folded_raw = " ".join(folded_raw.split())

    is_generic_phrase = False
    if _COOP_OVERFLOW_PREFIX_RE.match(folded_ascii) or _COOP_OVERFLOW_PREFIX_RE.match(folded_raw):
        is_generic_phrase = True
    else:
        for phrase in _COOP_OVERFLOW_TOAST_PHRASES:
            if phrase in folded_ascii or phrase in folded_raw:
                if phrase.isascii():
                    if re.search(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", folded_ascii):
                        is_generic_phrase = True
                        break
                else:
                    is_generic_phrase = True
                    break

    if not is_generic_phrase:
        return False
    explicit_overflow_notice = any(
        tok in folded_ascii or tok in folded_raw
        for tok in (
            "returned to bag", "returned to backpack", "sent to mail", "sent to mailbox",
            "bag is full", "backpack is full", "overflow", "co-op reward", "coop reward",
            "tra ve tui", "gui qua thu", "tui day", "ba lo day",
            "背包已满", "背包已滿", "发送至邮箱", "發送至信箱",
        )
    )
    if explicit_overflow_notice:
        return True
    return not (has_verified_icon and is_standard_slot)


def normalize_ocr_text(value: str | None) -> str:
    """Normalize OCR whitespace/casing while preserving Vietnamese accents."""
    if not value:
        return ""
    normalized = unicodedata.normalize("NFKC", value)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    # OCR commonly leaves a trailing result-banner separator or punctuation;
    # remove only boundary punctuation so catalog names remain provenance-safe.
    normalized = re.sub(r"^[\s\-–—:|]+|[\s\-–—:|.,;!?]+$", "", normalized)
    return normalized.casefold()


def _comparison_keys(value: str | None) -> set[str]:
    """Return conservative Vietnamese/legacy-encoding lookup keys.

    Inputs may arrive with a legacy encoding mismatch. OCR may return either
    repaired text or
    an accentless form, so lookup accepts those equivalent representations while
    the event keeps the exact normalized OCR text for provenance.
    """
    normalized = normalize_ocr_text(value)
    if not normalized:
        return set()
    keys = {normalized}
    try:
        repaired = normalized.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        repaired = ""
    if repaired:
        keys.add(repaired)
    for item in tuple(keys):
        decomposed = unicodedata.normalize("NFKD", item)
        keys.add("".join(char for char in decomposed if not unicodedata.combining(char)).replace("đ", "d"))
    keys.update(
        item.replace("đ", "d").replace("Đ", "d")
        for item in tuple(keys)
    )
    return keys


_VIETNAMESE_FOLDED_VOWELS = frozenset("aeiouy")


def _folded_words(value: str | None) -> list[str]:
    if not value:
        return []
    folded = unicodedata.normalize("NFKD", normalize_ocr_text(value))
    folded = "".join(char for char in folded if not unicodedata.combining(char)).replace("đ", "d")
    tokens = re.findall(r"[^\W_]+", folded, flags=re.UNICODE)
    # Reject non-Latin/non-ASCII alphabetic corruption (e.g. Greek "Bρ") rather
    # than silently stripping the foreign glyph into a false 1-letter match.
    if not tokens or any(not tok.isascii() or not tok.isalnum() for tok in tokens):
        return []
    return tokens


def _token_vowel_drop_match(observed: str, canonical: str, *, allow_single_char: bool = False) -> bool:
    """Return True iff ``observed`` equals ``canonical`` or drops one Vietnamese vowel."""
    if observed == canonical:
        return True
    if not observed or len(canonical) != len(observed) + 1:
        return False
    if len(observed) < (1 if allow_single_char else 2):
        return False
    return any(
        ch in _VIETNAMESE_FOLDED_VOWELS and canonical[:i] + canonical[i + 1:] == observed
        for i, ch in enumerate(canonical)
    )


def _candidate_vowel_drop_matches(
    normalized_name: str,
    entities: Iterable[tuple[str, dict[str, Any], tuple[str, ...]]],
    invalid_ids: set[str] | frozenset[str],
    *,
    max_candidates: int = 6,
) -> list[dict[str, Any]]:
    """Return close multi-word Vietnamese diacritic/1-vowel-drop candidates (for icon CV rescue).

    Strictly requires identical word count (>=2 words) and at most 1 dropped/mismatched
    character/vowel per token. Returns ``[]`` if more than ``max_candidates`` match.
    """
    observed_words = _folded_words(normalized_name)
    if len(observed_words) < 2:
        return []
    allow_single_char = len(observed_words) >= 3
    fuzzy: dict[str, dict[str, Any]] = {}
    for canonical_id, row, canonical_words in entities:
        if canonical_id in invalid_ids or len(canonical_words) != len(observed_words):
            continue
        if all(
            _token_vowel_drop_match(obs, can, allow_single_char=allow_single_char)
            for obs, can in zip(observed_words, canonical_words)
        ):
            fuzzy[canonical_id] = {**row, "_vowel_repaired": True}
            if len(fuzzy) > max_candidates:
                return []
    if len(fuzzy) >= 1:
        return list(fuzzy.values())
    # Fallback for 1-character OCR substitution inside one word (e.g. "Cá Móng" vs "Cá Măng")
    # strictly bounded to multi-word names >= 6 folded chars for icon CV disambiguation only.
    obs_joined = " ".join(observed_words)
    if len(obs_joined) < 6:
        return []
    sub_fuzzy: dict[str, dict[str, Any]] = {}
    for canonical_id, row, canonical_words in entities:
        if canonical_id in invalid_ids or len(canonical_words) != len(observed_words):
            continue
        can_joined = " ".join(canonical_words)
        if len(can_joined) == len(obs_joined) and sum(a != b for a, b in zip(obs_joined, can_joined)) <= 1:
            sub_fuzzy[canonical_id] = {**row, "_vowel_repaired": True}
            if len(sub_fuzzy) > max_candidates:
                return []
    return list(sub_fuzzy.values())


def _unique_vowel_drop_match(
    normalized_name: str,
    entities: Iterable[tuple[str, dict[str, Any], tuple[str, ...]]],
    invalid_ids: set[str] | frozenset[str],
) -> list[dict[str, Any]]:
    """Conservative, fail-closed unique 1-vowel-drop repair for multi-word Vietnamese names.

    Only runs when exact ``_comparison_keys`` lookup returned zero matches.
    Requires ``>= 2`` words, identical word count, at most 1 dropped Vietnamese
    vowel per token, and strictly 1 unique non-ambiguous ``canonical_id``.
    """
    observed_words = _folded_words(normalized_name)
    if len(observed_words) < 2:
        return []
    allow_single_char = len(observed_words) >= 3
    fuzzy: dict[str, dict[str, Any]] = {}
    for canonical_id, row, canonical_words in entities:
        if len(canonical_words) != len(observed_words):
            continue
        if all(
            _token_vowel_drop_match(obs, can, allow_single_char=allow_single_char)
            for obs, can in zip(observed_words, canonical_words)
        ):
            fuzzy[canonical_id] = row
            if len(fuzzy) > 1:
                return []
    if len(fuzzy) != 1 or fuzzy.keys() & invalid_ids:
        return []
    row = next(iter(fuzzy.values()))
    return [{**row, "_vowel_repaired": True}]


class PanelOwnership(str, Enum):
    """Actor ownership for one result banner.

    ``local_player`` is intentionally not inferred from OCR text, position, or
    a shared HUD lane.  A producer must supply explicit ownership evidence.
    """

    LOCAL_PLAYER = "local_player"
    FOREIGN_PLAYER = "foreign_player"
    UNKNOWN = "unknown"


def _panel_ownership(value: PanelOwnership | str | None, evidence: str | None = None) -> PanelOwnership:
    """Normalize ownership and require evidence for the local-player value."""

    try:
        ownership = value if isinstance(value, PanelOwnership) else PanelOwnership(str(value or "unknown"))
    except ValueError:
        ownership = PanelOwnership.UNKNOWN
    if ownership is PanelOwnership.LOCAL_PLAYER and not isinstance(evidence, str):
        return PanelOwnership.UNKNOWN
    if ownership is PanelOwnership.LOCAL_PLAYER and not evidence.strip():
        return PanelOwnership.UNKNOWN
    return ownership


@dataclass(frozen=True, slots=True)
class CatchPanelFrame:
    frame_id: str
    captured_at: datetime | str
    roi: tuple[int, int, int, int]
    panel_visible: bool
    ocr_text: str | None = None
    ocr_confidence: float | None = None
    icon_key: str | None = None
    icon_hash: str | None = None
    icon_confidence: float | None = None
    color: str | None = None
    panel_changed: bool = True
    diagnostic: str | None = None
    stamina_before: float | None = None
    stamina_after: float | None = None
    food_item: str | None = None
    food_count: float | None = None
    catch_count: int | None = None
    ocr_diagnostic: str | None = None
    ownership: PanelOwnership | str = PanelOwnership.UNKNOWN
    ownership_evidence: str | None = None
    signal_evidence: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    activity_action: str | None = None
    activity_action_confidence: float | None = None
    activity_quantity: int | None = None
    banner_id: str | None = None
    captured_monotonic: float | None = None
    result_presence: str | None = None
    shaped_rois: tuple[tuple[int, int, int, int], ...] = ()
    anchor_name: str | None = None
    shaped_anchors: tuple[str, ...] = ()
    stamina_evidence: Mapping[str, Any] | None = None


class IconProvider(Protocol):
    """Optional explicit icon extractor; implementations must not guess."""

    def extract(self, frame: Any, roi: tuple[int, int, int, int]) -> tuple[str | None, str | None, float | None]:
        ...


class UnavailableIconProvider:
    def __init__(self, diagnostic: str = "icon extractor unavailable") -> None:
        self.diagnostic = diagnostic

    def extract(self, frame: Any, roi: tuple[int, int, int, int]) -> tuple[str | None, str | None, float | None]:
        del frame, roi
        return None, None, 0.0


@dataclass(frozen=True, slots=True)
class CatchPanelEvent:
    captured_at: datetime | str
    frame_id: str
    roi: tuple[int, int, int, int]
    display_name: str | None
    normalized_name: str
    canonical_id: str | None
    category: str | None
    rank: str | None
    rarity: str | None
    type: str | None
    icon_key: str | None
    icon_hash: str | None
    color: str | None
    confidence: float
    observation_status: str
    # Exact nullable catalog value; never derived from category/name/region.
    habitat: str | None = None
    catalog_status: str | None = None
    diagnostics: str | None = None
    stamina_before: float | None = None
    stamina_after: float | None = None
    food_item: str | None = None
    food_count: float | None = None
    catch_count: int | None = None
    ocr_confidence: float | None = None
    icon_confidence: float | None = None
    canonical_name: str | None = None
    matched_alias: str | None = None
    ocr_diagnostic: str | None = None
    ownership: PanelOwnership | str = PanelOwnership.UNKNOWN
    ownership_evidence: str | None = None
    signal_evidence: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    # Catalog-backed result domain; insects and sea creatures do not need to
    # be projected into the fish-only catch_entities table.
    activity_type: str | None = None

    @property
    def status(self) -> str:
        return self.observation_status

    @property
    def diagnostic(self) -> str | None:
        return self.diagnostics

    @property
    def stamina_delta(self) -> float | None:
        if self.stamina_before is None or self.stamina_after is None:
            return None
        return self.stamina_after - self.stamina_before


class CatchPanelRecognizer:
    """Resolve one debounced catch-result panel event against local catalog data."""

    def __init__(
        self,
        database: LocalDatabase,
        *,
        debounce_seconds: float = 1.5,
        game_language: str = DEFAULT_GAME_LANGUAGE,
        edition: str | None = None,
    ) -> None:
        if debounce_seconds < 0:
            raise ValueError("debounce_seconds must be non-negative")
        self.database = database
        self.debounce_seconds = debounce_seconds
        self.game_language = normalize_game_language(game_language)
        self.edition = edition
        self.detected_game_language: str | None = None
        self._last_key: str | None = None
        self._last_at: str | datetime | None = None

    def set_game_language(self, game_language: str = DEFAULT_GAME_LANGUAGE, *, edition: str | None = None) -> None:
        """Update active in-game language filter and invalidate the cached lookup index."""
        normalized = normalize_game_language(game_language)
        if normalized != self.game_language or edition != self.edition:
            self.game_language = normalized
            self.edition = edition
            self._catch_lookup_version = None
            self._lookup_version = None

    def recognize(self, panel: CatchPanelFrame, *, debounce: bool = True, visual_only: bool = False) -> CatchPanelEvent | None:
        """Return one event, suppressing duplicate panel frames in the debounce window."""
        ownership = _panel_ownership(panel.ownership, panel.ownership_evidence)
        if ownership is not PanelOwnership.LOCAL_PLAYER and panel.panel_visible and not visual_only:
            return CatchPanelEvent(
                captured_at=panel.captured_at, frame_id=panel.frame_id, roi=panel.roi,
                display_name=None, normalized_name="", canonical_id=None, category=None, rank=None, rarity=None,
                habitat=None, type=None, icon_key=None, icon_hash=None, color=None, confidence=0.0,
                observation_status="not_observed",
                diagnostics=(
                    f"banner ownership={ownership.value}; explicit local-player evidence required"
                ),
                ownership=ownership, ownership_evidence=panel.ownership_evidence,
                signal_evidence=panel.signal_evidence,
            )
        if not panel.panel_visible:
            return CatchPanelEvent(
                captured_at=panel.captured_at, frame_id=panel.frame_id, roi=panel.roi,
                display_name=None, normalized_name="", canonical_id=None, category=None, rank=None, rarity=None,
                habitat=None,
                type=None, icon_key=None, icon_hash=None, color=None, confidence=0.0,
                observation_status="not_observed", diagnostics=panel.diagnostic or "catch-result panel not visible",
                stamina_before=panel.stamina_before, stamina_after=panel.stamina_after,
                food_item=panel.food_item, food_count=panel.food_count, catch_count=panel.catch_count,
                ocr_confidence=panel.ocr_confidence, icon_confidence=panel.icon_confidence,
                ocr_diagnostic=panel.ocr_diagnostic,
                ownership=ownership, ownership_evidence=panel.ownership_evidence,
                signal_evidence=panel.signal_evidence,
            )
        if not panel.panel_changed:
            return CatchPanelEvent(
                captured_at=panel.captured_at, frame_id=panel.frame_id, roi=panel.roi,
                display_name=None, normalized_name="", canonical_id=None, category=None, rank=None, rarity=None,
                habitat=None,
                type=None, icon_key=None, icon_hash=None, color=None, confidence=0.0,
                observation_status="not_observed", diagnostics="catch-result panel unchanged",
                stamina_before=panel.stamina_before, stamina_after=panel.stamina_after,
                food_item=panel.food_item, food_count=panel.food_count, catch_count=panel.catch_count,
                ocr_confidence=panel.ocr_confidence, icon_confidence=panel.icon_confidence,
                ocr_diagnostic=panel.ocr_diagnostic,
                ownership=ownership, ownership_evidence=panel.ownership_evidence,
                signal_evidence=panel.signal_evidence,
            )
        if is_coop_overflow_bag_toast(
            panel.ocr_text,
            signal_evidence=panel.signal_evidence,
            icon_key=panel.icon_key,
            icon_hash=panel.icon_hash,
            anchor_name=panel.anchor_name,
        ):
            return CatchPanelEvent(
                captured_at=panel.captured_at, frame_id=panel.frame_id, roi=panel.roi,
                display_name=None, normalized_name="", canonical_id=None, category=None, rank=None, rarity=None,
                habitat=None,
                type=None, icon_key=None, icon_hash=None, color=None, confidence=0.0,
                observation_status="not_observed",
                diagnostics="filtered co-op return / overflow-bag generic summary toast",
                stamina_before=panel.stamina_before, stamina_after=panel.stamina_after,
                food_item=panel.food_item, food_count=panel.food_count, catch_count=panel.catch_count,
                ocr_confidence=panel.ocr_confidence, icon_confidence=panel.icon_confidence,
                ocr_diagnostic=panel.ocr_diagnostic,
                ownership=ownership, ownership_evidence=panel.ownership_evidence,
                signal_evidence=panel.signal_evidence,
            )
        normalized_name = normalize_ocr_text(panel.ocr_text)
        name_rows = self._rows_for_name(normalized_name) if normalized_name else []
        icon_rows = self._rows_for_icon(panel.icon_key, panel.icon_hash)
        row = None
        reason = None
        observation_status = "recognized"
        if name_rows and icon_rows:
            name_ids = {item["canonical_id"] for item in name_rows}
            icon_ids = {item["canonical_id"] for item in icon_rows}
            if name_ids != icon_ids:
                reason = "OCR and icon identify different catalog entities"
                observation_status = "catalog_mismatch"
            elif len(name_rows) == 1:
                row = name_rows[0]
        elif len(name_rows) == 1 and not (panel.icon_key or panel.icon_hash):
            row = name_rows[0]
        elif len(name_rows) == 1:
            reason = "icon identity does not match the catalog entity"
            observation_status = "catalog_mismatch"
        elif len(icon_rows) == 1:
            row = icon_rows[0]
        elif name_rows or icon_rows:
            reason = "identity is ambiguous in the local catalog"
            observation_status = "catalog_mismatch"
        if row is not None:
            color_signal = panel.signal_evidence.get("color", {})
            comparable_color = panel.color and (not color_signal or color_signal.get("confidence", 0) >= .5)
            colors = self._catalog_colors(row["id"]) if comparable_color and not row.get("generic_shore") else set()
            if colors and panel.color.casefold() not in colors:
                row = None
                reason = "color evidence does not match the catalog entity"
                observation_status = "catalog_mismatch"
        elif reason is None and not normalized_name and not (panel.icon_key or panel.icon_hash):
            reason = panel.diagnostic or "panel has no OCR text or icon identity"
            observation_status = "low_confidence" if panel.diagnostic else "unreadable_panel"
        elif reason is None:
            reason = "OCR/icon identity is not in the local catalog"
            observation_status = "catalog_mismatch"

        confidence_values = [value for value in (panel.ocr_confidence if normalized_name else None, panel.icon_confidence if (panel.icon_key or panel.icon_hash) else None) if value is not None]
        if row is not None and not confidence_values:
            observation_status = "low_confidence"
            reason = "missing identity confidence"
        icon_verified = bool(
            isinstance(panel.signal_evidence, Mapping)
            and panel.signal_evidence.get("icon_verified")
        )
        min_conf = (0.72 if icon_verified else 0.85) if (row is not None and row.get("_vowel_repaired")) else 0.5
        if confidence_values and min(confidence_values) < min_conf:
            observation_status = "low_confidence"
            reason = (
                "vowel-drop repaired banner identity requires >= 85% OCR confidence"
                if min_conf > 0.5
                else "panel identity confidence is below the safe threshold"
            )

        key = f"{row['canonical_id'] if row else normalized_name}:{panel.icon_key or ''}:{panel.icon_hash or ''}"
        if debounce and observation_status == "recognized" and self._is_duplicate(key, panel.captured_at):
            return None
        if debounce and observation_status == "recognized":
            self._last_key, self._last_at = key, panel.captured_at
        if row is None:
            return CatchPanelEvent(
                captured_at=panel.captured_at, frame_id=panel.frame_id, roi=panel.roi,
                display_name=panel.ocr_text.strip() if panel.ocr_text and panel.ocr_text.strip() else None,
                normalized_name=normalized_name, canonical_id=None, category=None, rank=None, rarity=None,
                habitat=None,
                type=None, icon_key=panel.icon_key, icon_hash=panel.icon_hash, color=panel.color,
                confidence=min(confidence_values) if confidence_values else 0.0,
                observation_status=observation_status, diagnostics=reason,
                stamina_before=panel.stamina_before, stamina_after=panel.stamina_after,
                food_item=panel.food_item, food_count=panel.food_count, catch_count=panel.catch_count,
                ocr_confidence=panel.ocr_confidence, icon_confidence=panel.icon_confidence,
                ocr_diagnostic=panel.ocr_diagnostic,
                ownership=ownership, ownership_evidence=panel.ownership_evidence,
                signal_evidence=panel.signal_evidence,
            )
        confidence = min(confidence_values) if confidence_values else 0.0
        confidence = max(0.0, min(1.0, confidence))
        missing_metrics = tuple(
            key for key, value in (
                ("stamina", panel.stamina_before if panel.stamina_before is not None and panel.stamina_after is not None else None),
                ("food", panel.food_item if panel.food_item and panel.food_count is not None else None),
                ("catch_count", panel.catch_count),
            ) if value is None
        )
        metric_diagnostic = (
            "optional metrics unavailable: " + ", ".join(missing_metrics)
            if missing_metrics else None
        )
        disputed = self.database.catalog_disputed_fields(row["canonical_id"])
        if row is not None:
            matched_lang = row.get("_matched_locale")
            if isinstance(matched_lang, str) and matched_lang:
                self.detected_game_language = matched_lang
            elif self.game_language != DEFAULT_GAME_LANGUAGE:
                self.detected_game_language = self.game_language
        return CatchPanelEvent(
            captured_at=panel.captured_at, frame_id=panel.frame_id, roi=panel.roi,
            display_name=panel.ocr_text.strip() if panel.ocr_text else row["canonical_name"],
            normalized_name=normalized_name or normalize_ocr_text(row["canonical_name"]),
            canonical_id=row["canonical_id"], category=row["category"],
            rank=row["rank"] if "rank" not in disputed else None,
            rarity=row["rarity"] if not disputed & {"rarity", "quality_label", "tier_color", "rarity_color"} else None,
            habitat=row.get("habitat") if "habitat" not in disputed else None,
            type=row["type"], icon_key=panel.icon_key or row["icon_key"], icon_hash=panel.icon_hash or row["icon_hash"],
            color=panel.color, confidence=confidence, observation_status=observation_status,
            catalog_status=row["verification_status"],
            diagnostics=reason or panel.diagnostic or metric_diagnostic,
            stamina_before=panel.stamina_before, stamina_after=panel.stamina_after,
            food_item=panel.food_item, food_count=panel.food_count, catch_count=panel.catch_count,
            ocr_confidence=panel.ocr_confidence, icon_confidence=panel.icon_confidence,
            canonical_name=row["canonical_name"],
            matched_alias=next((item.get("matched_alias") for item in name_rows if item["id"] == row["id"]), None),
            ocr_diagnostic=panel.ocr_diagnostic,
            ownership=ownership, ownership_evidence=panel.ownership_evidence,
            signal_evidence=panel.signal_evidence,
            activity_type=row.get("activity_type"),
        )

    process = recognize

    def has_catalog_identity(self, value: str | None) -> bool:
        """Return whether OCR text resolves to an owner catalog entity."""
        return self.resolve_catalog_id(value) is not None

    def is_exact_catalog_match(self, value: str | None) -> bool:
        """Return True only when ``value`` resolves without vowel-drop repair."""
        normalized = normalize_ocr_text(value)
        rows = self._rows_for_name(normalized, allow_vowel_repair=False) if normalized else []
        return len(rows) == 1

    def banner_catalog_names(self) -> dict[str, str]:
        """Return active fauna ``{canonical_id: canonical_name}`` for icon-only backup matching."""
        self._rows_for_name("__init_index__", allow_vowel_repair=False)
        out: dict[str, str] = {}
        for bucket in getattr(self, "_catch_lookup", {}).values():
            for cid, row in bucket.items():
                cname = row.get("canonical_name")
                if isinstance(cid, str) and cid and isinstance(cname, str) and cname.strip():
                    out.setdefault(cid, cname.strip())
        return out

    def resolve_catalog_id(self, value: str | None) -> str | None:
        """Resolve a result label with the exact catch index, never the HUD matcher."""
        normalized = normalize_ocr_text(value)
        rows = self._rows_for_name(normalized) if normalized else []
        return rows[0]["canonical_id"] if len(rows) == 1 else None

    def candidate_catalog_matches(self, value: str | None) -> list[tuple[str, str]]:
        """Return close multi-word catalog ``(canonical_id, canonical_name)`` candidates for icon CV rescue."""
        normalized = normalize_ocr_text(value)
        if not normalized:
            return []
        self._rows_for_name(normalized, allow_vowel_repair=False)
        found: dict[str, str] = {}
        for variant in normalize_banner_ocr_variants(value):
            v_norm = normalize_ocr_text(variant)
            for row in self._rows_for_name(v_norm, allow_vowel_repair=False):
                found.setdefault(str(row["canonical_id"]), str(row["canonical_name"]))
        rows = _candidate_vowel_drop_matches(
            normalized,
            getattr(self, "_catch_vowel_index", ()),
            getattr(self, "_invalid_catch_ids", frozenset()),
        )
        for r in rows:
            found.setdefault(str(r["canonical_id"]), str(r["canonical_name"]))
        return list(found.items())

    def resolve_catalog_name(self, value: str | None) -> str | None:
        """Resolve a read-only observed label to one canonical catalog name.

        This helper is intentionally separate from :meth:`recognize`: HUD
        target text may be catalog-normalized for display, but it must never
        become a catch event or persistence record.
        """
        normalized = normalize_ocr_text(value)
        rows = self._rows_for_current_fish(normalized) if normalized else []
        if len(rows) != 1:
            return None
        name = rows[0].get("canonical_name")
        return str(name).strip() if name and str(name).strip() else None

    def persist(self, session_id: int, event: CatchPanelEvent, *, observer_id: int | None = None) -> int | None:
        """Persist recognized events; diagnostics are not recorded as false catches."""
        ownership = _panel_ownership(event.ownership, event.ownership_evidence)
        # Foreign/unknown banners are deliberately not even diagnostic rows:
        # they must not affect panel history, catch counts, habitat, or session
        # totals, and must not overwrite a previously recognized local event.
        if ownership is not PanelOwnership.LOCAL_PLAYER:
            return None
        payload = {
            "roi": event.roi, "icon_key": event.icon_key, "icon_hash": event.icon_hash,
            "color": event.color, "diagnostics": event.diagnostics,
            "display_name": event.display_name, "normalized_name": event.normalized_name,
            "canonical_name": event.canonical_name, "matched_alias": event.matched_alias,
            "ocr_diagnostic": event.ocr_diagnostic,
            "ocr_confidence": event.ocr_confidence, "icon_confidence": event.icon_confidence,
            "catalog_status": event.catalog_status,
            "habitat": event.habitat,
            "observation_status": event.observation_status, "stamina_delta": event.stamina_delta,
            "panel_evidence": "raw-capture-roi",
            "ownership": ownership.value,
            "ownership_evidence": event.ownership_evidence,
            "signal_evidence": event.signal_evidence,
        }
        if event.observation_status == "recognized":
            if not event.frame_id or not event.canonical_id or not .5 <= event.confidence <= 1:
                return None
            row = self.database.connection.execute(
                "SELECT category, canonical_name FROM catch_entities WHERE canonical_id=?", (event.canonical_id,)
            ).fetchone()
            if (row is None or event.category not in CHANGE_CATEGORIES or row["category"] != event.category
                    or row["canonical_name"] != event.canonical_name):
                return None
        if event.observation_status == "recognized" and event.category in CHANGE_CATEGORIES:
            # A capture frame is the idempotency boundary.  The overlay can be
            # refreshed or a caller can retry persistence after a provider
            # hiccup; neither path may count the same recognized result twice.
            existing = self.database.catch_observation_for_frame(session_id, event.frame_id)
            if existing is not None:
                return int(existing["id"])
            self.database.record_catch_panel_event(session_id, event, raw_observation=payload)
            return self.database.record_catch(
                session_id, observer_id=observer_id, fish_id=None, catch_entity_id=self._entity_id(event.canonical_id),
                catch_name=event.canonical_name or event.display_name or event.normalized_name,
                category=event.category or "aquatic_other",
                # A recognized event is counted as an event, but a missing
                # item count must remain unavailable rather than becoming 1.
                catch_count=event.catch_count, observed_at=event.captured_at, confidence=event.confidence,
                verification_status="observed", frame_id=event.frame_id, raw_observation=payload,
                stamina_before=event.stamina_before, stamina_after=event.stamina_after,
                food_name=event.food_item, food_count=event.food_count, habitat=event.habitat,
                ownership=ownership.value, ownership_evidence=event.ownership_evidence,
            )
        self.database.record_catch_panel_event(session_id, event, raw_observation=payload)
        # Diagnostics are not catches; do not create a false catch record.
        return None

    def _entity_id(self, canonical_id: str | None) -> int | None:
        if not canonical_id:
            return None
        row = self.database.connection.execute("SELECT id FROM catch_entities WHERE canonical_id=?", (canonical_id,)).fetchone()
        return int(row[0]) if row else None

    def _rows_for_name(self, normalized_name: str, *, allow_vowel_repair: bool = True) -> list[dict[str, Any]]:
        connection = self.database.connection
        allowed_langs = allowed_game_languages(self.game_language, edition=self.edition)
        allowed_set = set(allowed_langs)
        version = (
            connection.total_changes,
            connection.execute("PRAGMA data_version").fetchone()[0],
            self.game_language,
            self.edition,
        )
        if getattr(self, "_catch_lookup_version", None) != version:
            lookup: dict[str, dict[str, dict[str, Any]]] = {}
            by_id: dict[str, dict[str, Any]] = {}
            catalog_id_map: dict[int, dict[str, Any]] = {}
            self._invalid_catch_ids = self.database.ambiguous_catalog_ids()

            def _put_lookup(key: str, cid: str, entry: dict[str, Any]) -> None:
                bucket = lookup.setdefault(key, {})
                existing = bucket.get(cid)
                if existing is None:
                    bucket[cid] = entry
                    return
                old_loc = existing.get("_matched_locale")
                new_loc = entry.get("_matched_locale")
                old_pri = _LOCALE_PRIORITY.get(old_loc, 999) if isinstance(old_loc, str) else 999
                new_pri = _LOCALE_PRIORITY.get(new_loc, 999) if isinstance(new_loc, str) else 999
                if new_pri < old_pri:
                    bucket[cid] = entry

            for table, alias_table, foreign_key, predicate in (
                ("catch_entities", "catch_entity_aliases", "catch_entity_id",
                 "active=1 AND verification_status NOT IN ('conflict','stale')"),
                ("catalog_entities", "catalog_entity_aliases", "catalog_entity_id",
                 "active=1 AND domain IN ('fish','shore','shore_creatures','sea_creatures','insects') "
                 "AND source_reference_id IS NOT NULL "
                 "AND verification_status IN ('observed','verified','community')"),
            ):
                indexed = {}
                for record in connection.execute(f"SELECT * FROM {table} WHERE {predicate}"):
                    item = dict(record)
                    if table == "catalog_entities" and item["domain"] == "fish" and item["canonical_id"] not in by_id:
                        # Generic fish without a catch projection are context only.
                        continue
                    if table == "catalog_entities" and item["canonical_id"] not in by_id:
                        item["generic_shore"] = True
                        if item["domain"] == "insects":
                            item["activity_type"] = "insect_catch"
                            item["category"] = "insect"
                        else:
                            item["activity_type"] = "shellfish_pickup"
                            if item["category"] not in CHANGE_CATEGORIES - {"fish"}:
                                item["category"] = "shore_other"
                    # Project aliases from either table onto one canonical receipt.
                    preferred = by_id.setdefault(item["canonical_id"], item)
                    indexed[item["id"]] = preferred
                    if table == "catalog_entities":
                        catalog_id_map[int(item["id"])] = preferred
                    canonical_name_str = str(item["canonical_name"] or "")
                    cid_str = str(item["canonical_id"] or "")
                    canonical_lang = (
                        "en"
                        if cid_str.startswith("starseatools:") and canonical_name_str.isascii()
                        else "vi"
                    )
                    if self.game_language == DEFAULT_GAME_LANGUAGE or canonical_lang in allowed_set:
                        for key in _comparison_keys(canonical_name_str):
                            _put_lookup(key, item["canonical_id"], {**preferred, "_matched_locale": canonical_lang})
                alias_cols = {row[1] for row in connection.execute(f"PRAGMA table_info({alias_table})")}
                has_locale_col = "locale" in alias_cols
                alias_sql = (
                    f"SELECT {foreign_key}, alias, locale FROM {alias_table} "
                    "WHERE verification_status NOT IN ('stale','conflict') ORDER BY alias"
                    if has_locale_col else
                    f"SELECT {foreign_key}, alias, NULL FROM {alias_table} "
                    "WHERE verification_status NOT IN ('stale','conflict') ORDER BY alias"
                )
                for entity_id, alias, raw_loc in connection.execute(alias_sql):
                    item = indexed.get(entity_id)
                    if item is None:
                        continue
                    alias_lang = normalize_language(raw_loc, default="") if raw_loc else ""
                    if alias_lang and alias_lang not in allowed_set:
                        continue
                    effective_lang = alias_lang or (allowed_langs[0] if len(allowed_langs) == 1 else "vi")
                    for key in _comparison_keys(alias):
                        _put_lookup(
                            key,
                            item["canonical_id"],
                            {**item, "matched_alias": alias, "_matched_locale": effective_lang},
                        )

            # Index verified multi-language names from entity_i18n across allowed game languages
            has_i18n = bool(
                connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='entity_i18n'"
                ).fetchone()
            )
            if has_i18n and catalog_id_map:
                i18n_cols = {row[1] for row in connection.execute("PRAGMA table_info(entity_i18n)")}
                if {"entity_id", "lang", "name"} <= i18n_cols:
                    for entity_id, raw_lang, i18n_name in connection.execute(
                        "SELECT entity_id, lang, name FROM entity_i18n "
                        "WHERE name IS NOT NULL AND trim(name) != ''"
                    ):
                        item = catalog_id_map.get(int(entity_id))
                        if item is None:
                            continue
                        norm_lang = normalize_language(raw_lang, default="")
                        if not norm_lang or norm_lang not in allowed_set:
                            continue
                        for key in _comparison_keys(i18n_name):
                            _put_lookup(
                                key,
                                item["canonical_id"],
                                {**item, "matched_alias": str(i18n_name).strip(), "_matched_locale": norm_lang},
                            )

            self._catch_lookup = lookup
            self._catch_vowel_index = tuple(
                (cid, item, tuple(_folded_words(item.get("canonical_name"))))
                for cid, item in by_id.items()
                if len(_folded_words(item.get("canonical_name"))) >= 2
            )
            self._catch_lookup_version = version
        matches = {}
        for key in sorted(_comparison_keys(normalized_name)):
            matches.update(self._catch_lookup.get(key, {}))
        matches.update(self._catch_lookup.get(normalized_name, {}))
        if matches:
            if matches.keys() & self._invalid_catch_ids:
                return []
            values = list(matches.values())
            if len(values) == 1:
                detected = values[0].get("_matched_locale")
                if isinstance(detected, str) and detected:
                    self.detected_game_language = detected
            return values
        if not allow_vowel_repair:
            return []
        # Curated fail-closed OCR glyph/word repair (requires unique verified
        # catalog hit + >=0.85 confidence + Icon CV cross-verification).
        corrected_hits: dict[str, dict[str, Any]] = {}
        for variant in normalize_banner_ocr_variants(normalized_name):
            for key in sorted(_comparison_keys(variant)):
                corrected_hits.update(self._catch_lookup.get(key, {}))
        if len(corrected_hits) == 1 and not (corrected_hits.keys() & self._invalid_catch_ids):
            row = next(iter(corrected_hits.values()))
            detected = row.get("_matched_locale")
            if isinstance(detected, str) and detected:
                self.detected_game_language = detected
            return [{**row, "_vowel_repaired": True, "_ocr_corrected": True}]
        return _unique_vowel_drop_match(
            normalized_name,
            getattr(self, "_catch_vowel_index", ()),
            self._invalid_catch_ids,
        )

    def _rows_for_current_fish(self, normalized_name: str) -> list[dict[str, Any]]:
        """Return exact current-HUD matches across supported catalog domains.

        The HUD lane is a context lane, not a catch receipt.  It uses a strict
        identity gate, but it must not be limited to the legacy ``fish`` table:
        Petit Planet uses the same HUD pattern for shore creatures and other
        catalog-backed activities.  Canonical names are accepted only from the
        local catalog with provenance; aliases still require explicit
        verification.  Comparison keys normalize casing, Unicode/legacy
        encoding, and accents; they never accept a substring.
        """
        keys = _comparison_keys(normalized_name)
        if not keys:
            return []
        connection = self.database.connection
        # One index per recognizer. Include writes on this connection and
        # external commits so a catalog refresh invalidates the exact matches.
        version = connection.total_changes, connection.execute("PRAGMA data_version").fetchone()[0]
        if getattr(self, "_lookup_version", None) != version:
            lookup = {}
            entities: dict[tuple[str, int], dict[str, Any]] = {}
            for table, predicate in (
                ("catch_entities", "active=1 AND category='fish' AND verification_status NOT IN ('stale','conflict')"),
                ("catalog_entities", "active=1 AND source_reference_id IS NOT NULL "
                 "AND verification_status IN ('observed','verified','community')"),
            ):
                for row in connection.execute(f"SELECT * FROM {table} WHERE {predicate}"):
                    entity = dict(row)
                    key = (table, int(entity["id"]))
                    entities[key] = entity
            for _entity_key, entity in entities.items():
                for lookup_key in _comparison_keys(entity["canonical_name"]):
                    lookup.setdefault(lookup_key, {})[entity["canonical_id"]] = entity
            for table, alias_table, foreign_key in (
                ("catch_entities", "catch_entity_aliases", "catch_entity_id"),
                ("catalog_entities", "catalog_entity_aliases", "catalog_entity_id"),
            ):
                aliases = connection.execute(
                    f"SELECT {foreign_key}, alias FROM {alias_table} WHERE verification_status='verified'"
                )
                for entity_id, alias in aliases:
                    entity = entities.get((table, int(entity_id)))
                    if entity is not None:
                        for alias_key in _comparison_keys(alias):
                            lookup.setdefault(alias_key, {})[entity["canonical_id"]] = entity
            self._lookup = lookup
            self._current_entities = tuple(entities.values())
            self._invalid_hud_ids = self.database.ambiguous_catalog_ids()
            self._lookup_version = version
        matches = {}
        for key in keys:
            matches.update(self._lookup.get(key, {}))
        if matches:
            return [] if matches.keys() & self._invalid_hud_ids else list(matches.values())

        # PP-OCRv5 can drop Vietnamese vowel glyphs while retaining the word
        # shape (for example ``Cua Mt Trng`` for ``Cua Mặt Trăng``).  Permit a
        # unique, conservative token-subsequence repair for HUD context only.
        # This path never feeds ``recognize`` or persistence and rejects
        # single-token/substring guesses such as ``Blue`` for ``Blue Minnow``.
        def folded_words(value: str) -> list[str]:
            folded = unicodedata.normalize("NFKD", value.casefold())
            folded = "".join(char for char in folded if not unicodedata.combining(char))
            folded = folded.replace("đ", "d")
            return re.findall(r"[a-z0-9]+", folded)

        observed_words = folded_words(normalized_name)
        if len(observed_words) < 2:
            return []

        def token_is_safe_subsequence(observed: str, canonical: str) -> bool:
            if not observed or len(canonical) < len(observed):
                return False
            if len(canonical) - len(observed) > 1:
                return False
            cursor = 0
            for char in observed:
                cursor = canonical.find(char, cursor)
                if cursor < 0:
                    return False
                cursor += 1
            return True

        fuzzy = {}
        for entity in getattr(self, "_current_entities", ()):
            canonical_words = folded_words(str(entity.get("canonical_name") or ""))
            if len(canonical_words) != len(observed_words):
                continue
            if all(token_is_safe_subsequence(observed, canonical)
                   for observed, canonical in zip(observed_words, canonical_words)):
                fuzzy[entity["canonical_id"]] = entity
        return list(fuzzy.values()) if len(fuzzy) == 1 and not fuzzy.keys() & self._invalid_hud_ids else []

    def _rows_for_icon(self, icon_key: str | None, icon_hash: str | None) -> list[dict[str, Any]]:
        if not icon_key and not icon_hash:
            return []
        conditions, params = [], []
        if icon_key:
            conditions.append("icon_key=?")
            params.append(icon_key)
        if icon_hash:
            conditions.append("icon_hash=?")
            params.append(icon_hash)
        rows = [dict(row) for row in self.database.connection.execute(
            f"SELECT * FROM catch_entities WHERE active=1 AND verification_status NOT IN ('conflict','stale') "
            f"AND ({' OR '.join(conditions)}) ORDER BY id", params
        )]
        invalid = self.database.ambiguous_catalog_ids()
        return [] if any(row["canonical_id"] in invalid for row in rows) else rows

    def _catalog_colors(self, entity_id: int) -> set[str]:
        colors = set()
        for row in self.database.connection.execute(
            "SELECT evidence_json FROM visual_evidence WHERE catch_entity_id=? AND evidence_json IS NOT NULL", (entity_id,),
        ):
            try:
                evidence = json.loads(row["evidence_json"])
            except (TypeError, ValueError):
                continue
            if isinstance(evidence, dict) and evidence.get("color"):
                colors.add(str(evidence["color"]).casefold())
        return colors

    def _is_duplicate(self, key: str, current: datetime | str) -> bool:
        if self._last_key != key or self.debounce_seconds == 0 or self._last_at is None:
            return False
        def as_seconds(value: datetime | str) -> float:
            if isinstance(value, datetime):
                return value.timestamp()
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        return 0 <= as_seconds(current) - as_seconds(self._last_at) <= self.debounce_seconds


__all__ = ["CatchPanelFrame", "CatchPanelEvent", "CatchPanelRecognizer", "IconProvider", "UnavailableIconProvider", "normalize_ocr_text"]
