# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fail-closed Vietnamese/Latin/CJK banner OCR confusion normalization.

PP-OCRv5 occasionally substitutes visually similar glyphs when reading stylized
in-game reward ribbons (e.g. ``Mânh Gδ Vδ`` -> ``Mảnh Gỗ Vỡ``,
``Öc Mugn Hôn`` -> ``Ốc Mượn Hồn``, ``Rp Len Tuyêt`` -> ``Rệp Len Tuyết``,
``Cua Hoàng Dao`` -> ``Cua Hoàng Đạo``).

Every repaired candidate produced here is advisory only: callers MUST still
resolve it to a strictly unique, non-ambiguous verified catalog entity AND
enforce confidence + Icon CV cross-verification. Short/garbled non-Latin
strings (e.g. ``Bρ``) are rejected without guessing.
"""

from __future__ import annotations

import re
import unicodedata

# Multi-character phrase repairs verified directly from Petit Planet banner OCR logs.
# Keys are lowercased and whitespace-collapsed.
BANNER_OCR_PHRASE_CORRECTIONS: dict[str, str] = {
    "cua hoàng dao": "Cua Hoàng Đạo",
    "cua hoang dao": "Cua Hoàng Đạo",
    "cua hoàng dạo": "Cua Hoàng Đạo",
    "mânh gδ vδ": "Mảnh Gỗ Vỡ",
    "manh gδ vδ": "Mảnh Gỗ Vỡ",
    "mảnh gδ vδ": "Mảnh Gỗ Vỡ",
    "mânh gỗ vỡ": "Mảnh Gỗ Vỡ",
    "mânh go vo": "Mảnh Gỗ Vỡ",
    "öc mugn hôn": "Ốc Mượn Hồn",
    "oc mugn hon": "Ốc Mượn Hồn",
    "ốc mugn hồn": "Ốc Mượn Hồn",
    "ốc mugn hôn": "Ốc Mượn Hồn",
    "rp len tuyêt": "Rệp Len Tuyết",
    "rp len tuyet": "Rệp Len Tuyết",
    "rp len tuyết": "Rệp Len Tuyết",
    "nhanh san ho": "Nhánh San Hô",
    "nhánh san ho": "Nhánh San Hô",
}

# Token-level OCR confusion repairs (applied strictly inside multi-word labels
# >= 2 words so short 1-token noise can never hijack a catalog entity).
BANNER_OCR_WORD_CORRECTIONS: dict[str, str] = {
    "rp": "rệp",
    "mugn": "mượn",
    "mưgn": "mượn",
    "muon": "mượn",
    "mânh": "mảnh",
    "gδ": "gỗ",
    "vδ": "vỡ",
    "g0": "gỗ",
    "v0": "vỡ",
    "öc": "ốc",
    "tuyêt": "tuyết",
    "dao": "đạo",
    "dạo": "đạo",
}

# Safe glyph lookalikes observed in PP-OCRv5 Vietnamese outputs (never maps
# Greek rho ``ρ`` so garbled non-Latin strings such as ``Bρ`` fail closed).
_SAFE_GLYPH_TRANSLATION = str.maketrans({
    "δ": "o",
    "Δ": "A",
    "Ö": "Ố",
    "ö": "ố",
    "Ü": "Ư",
    "ü": "ư",
    "Ä": "Ă",
    "ä": "ă",
    "Ð": "Đ",
    "ð": "đ",
    "×": "x",
    "✕": "x",
    "✖": "x",
    "：": ":",
    "\u3000": " ",
})

_QTY_SUFFIX_RE = re.compile(r"\s*[x×✕✖]\s*\d+\s*$", re.IGNORECASE)


def normalize_banner_ocr_variants(text: str | None) -> tuple[str, ...]:
    """Return conservative, fail-closed repaired variants for a banner OCR label.

    Returns an empty tuple when no known OCR confusion rule applies (or when
    the input is empty / single-token noise), ensuring clean exact matches take
    the fast unmodified path.
    """
    if not isinstance(text, str) or not text.strip():
        return ()
    raw = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()
    if not raw:
        return ()

    # Strip trailing quantity suffix (e.g. "Mânh Gδ Vδ ×2" -> "Mânh Gδ Vδ")
    stripped = _QTY_SUFFIX_RE.sub("", raw).strip()
    base = stripped or raw
    low = base.casefold()

    variants: list[str] = []

    def _add(candidate: str) -> None:
        clean = re.sub(r"\s+", " ", candidate).strip()
        if clean and clean.casefold() != low and clean not in variants:
            variants.append(clean)

    # 1. Exact curated phrase table
    phrase_hit = BANNER_OCR_PHRASE_CORRECTIONS.get(low)
    if phrase_hit:
        _add(phrase_hit)

    # 2. Multi-word token + safe glyph repair (strictly >= 2 words)
    words = base.split(" ")
    if len(words) >= 2:
        # Token-level exact confusion replacement
        replaced_words = []
        changed_word = False
        for w in words:
            wl = w.casefold()
            rep = BANNER_OCR_WORD_CORRECTIONS.get(wl)
            if rep is not None:
                replaced_words.append(rep)
                changed_word = True
            else:
                replaced_words.append(w)
        if changed_word:
            rebuilt = " ".join(replaced_words)
            _add(rebuilt)
            p2 = BANNER_OCR_PHRASE_CORRECTIONS.get(rebuilt.casefold())
            if p2:
                _add(p2)

        # Safe glyph translation (δ -> o, Ö -> Ố, ü -> ư, ä -> ă, Ð -> Đ)
        translated = base.translate(_SAFE_GLYPH_TRANSLATION)
        if translated != base:
            _add(translated)
            t_words = translated.split(" ")
            t_rep = [BANNER_OCR_WORD_CORRECTIONS.get(tw.casefold(), tw) for tw in t_words]
            t_rebuilt = " ".join(t_rep)
            if t_rebuilt != translated:
                _add(t_rebuilt)

    return tuple(variants)


__all__ = [
    "BANNER_OCR_PHRASE_CORRECTIONS",
    "BANNER_OCR_WORD_CORRECTIONS",
    "normalize_banner_ocr_variants",
]
