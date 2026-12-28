# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only discovery of bundled open-source overlay and workbench assets."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys
from typing import Any


_INVALID_LICENSES = frozenset({"", "unknown", "unverified", "none"})
_DEFAULT_IMAGE_SUFFIXES = frozenset({".png", ".gif", ".webp", ".jpg", ".jpeg"})
_FONT_SUFFIXES = frozenset({".ttf", ".ttc", ".otf", ".woff2"})
_DEFAULT_MANIFEST_SUFFIXES = frozenset({".png", ".gif", ".webp", ".jpg", ".jpeg", ".ico", ".ttf", ".ttc", ".otf", ".woff2"})
_MAX_FONT_BYTES = 32_000_000
_FORBIDDEN_FONT_NAMES = frozenset({"vi-vn.ttf"})
_FORBIDDEN_FONT_KEYS = frozenset({"font_vi_vn"})
# Bundled SIL OFL 1.1 font keys per normalized locale (never reads PC/game/system fonts).
_LOCALE_FONT_KEYS: dict[str, tuple[str, ...]] = {
    "zh-cn": ("font_noto_sans_cjk", "font_be_vietnam_pro"),
    "zh-tw": ("font_noto_sans_cjk", "font_be_vietnam_pro"),
    "zh-hk": ("font_noto_sans_cjk", "font_be_vietnam_pro"),
    "ja": ("font_noto_sans_cjk", "font_be_vietnam_pro"),
    "ko": ("font_noto_sans_cjk", "font_be_vietnam_pro"),
    "ru": ("font_noto_sans", "font_be_vietnam_pro"),
    "th": ("font_noto_sans_thai", "font_be_vietnam_pro"),
}
# Face indices inside NotoSansCJK-Regular.ttc (Super OTC, SIL OFL 1.1).
_CJK_TTC_FACE_INDEX: dict[str, int] = {
    "ja": 0,
    "ko": 1,
    "zh-cn": 2,
    "zh-tw": 3,
    "zh-hk": 4,
}
_CJK_TTC_FAMILY: dict[str, str] = {
    "ja": "Noto Sans CJK JP",
    "ko": "Noto Sans CJK KR",
    "zh-cn": "Noto Sans CJK SC",
    "zh-tw": "Noto Sans CJK TC",
    "zh-hk": "Noto Sans CJK HK",
}
_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}
_MANIFEST_CACHE: dict[tuple[Path, int, int], tuple[dict[str, Any], dict[str, str]]] = {}


def resolve_asset_root(database_path: str | Path | None = None) -> Path | None:
    """Return the first existing asset directory without creating or fetching it."""

    candidates: list[Path] = []
    configured = os.environ.get("PETIT_PLANET_ASSET_ROOT", "").strip()
    if configured:
        candidates.append(Path(configured).expanduser())
    if database_path not in (None, ":memory:"):
        candidates.append(Path(database_path).resolve().parent / "assets")
    package_dir = Path(__file__).resolve().parent
    project_root = package_dir.parent
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        candidates.append(Path(bundle_root) / "assets")
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / "assets")
    candidates.extend((
        project_root / "assets",
        Path(sys.prefix) / "assets",
        package_dir / "catalog_data" / "assets",
        package_dir / "assets",
    ))
    seen: set[Path] = set()
    for candidate in candidates:
        path = candidate.resolve()
        if path in seen:
            continue
        seen.add(path)
        if path.is_dir():
            return path
    return None


def resolve_asset_path(
    asset_root: str | Path | None,
    filename: Any,
    digest: Any,
    license_id: Any,
    *,
    max_bytes: int = 2_000_000,
    allowed_suffixes: frozenset[str] = _DEFAULT_IMAGE_SUFFIXES,
) -> Path | None:
    """Resolve a packaged asset only after provenance and hash validation."""
    if asset_root is None or not isinstance(filename, str) or not filename.strip():
        return None
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        return None
    if not isinstance(license_id, str) or license_id.strip().casefold() in _INVALID_LICENSES:
        return None
    try:
        root = Path(asset_root).resolve()
        path = (root / filename).resolve()
        if (not path.is_relative_to(root) or not path.is_file()
                or path.suffix.casefold() not in allowed_suffixes
                or path.stat().st_size > max_bytes
                or hashlib.sha256(path.read_bytes()).hexdigest() != digest.casefold()):
            return None
    except (OSError, ValueError):
        return None
    return path


def _load_manifest_and_index(
    asset_root: str | Path | None,
) -> tuple[dict[str, Any], dict[str, str]] | None:
    """Load ``manifest.json`` with an mtime/size-keyed in-memory index."""
    if asset_root is None:
        return None
    try:
        root = Path(asset_root).resolve()
        manifest_path = (root / "manifest.json").resolve()
        if not manifest_path.is_relative_to(root) or not manifest_path.is_file():
            return None
        stat = manifest_path.stat()
        cache_key = (manifest_path, stat.st_mtime_ns, stat.st_size)
        cached = _MANIFEST_CACHE.get(cache_key)
        if cached is not None:
            return cached
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(payload, dict):
        return None
    assets = payload.get("assets")
    by_filename: dict[str, str] = {}
    if isinstance(assets, dict):
        for key, entry in assets.items():
            if isinstance(entry, dict) and isinstance(entry.get("filename"), str):
                by_filename[entry["filename"].replace("\\", "/").lstrip("/")] = key
    if len(_MANIFEST_CACHE) >= 8:
        _MANIFEST_CACHE.clear()
    _MANIFEST_CACHE[cache_key] = (payload, by_filename)
    return payload, by_filename


def load_asset_manifest(asset_root: str | Path | None) -> dict[str, Any] | None:
    """Load and lightly validate ``manifest.json`` from ``asset_root``."""
    loaded = _load_manifest_and_index(asset_root)
    return loaded[0] if loaded is not None else None


def resolve_manifest_asset(
    asset_root: str | Path | None,
    asset_key: str,
    *,
    allowed_suffixes: frozenset[str] = _DEFAULT_MANIFEST_SUFFIXES,
    max_bytes: int = 2_000_000,
) -> Path | None:
    """Resolve a manifest-declared asset after SHA-256 and provenance checks."""
    manifest = load_asset_manifest(asset_root)
    if manifest is None:
        return None
    assets = manifest.get("assets")
    if not isinstance(assets, dict):
        return None
    entry = assets.get(asset_key)
    if not isinstance(entry, dict):
        return None
    return resolve_asset_path(
        asset_root,
        entry.get("filename"),
        entry.get("sha256"),
        entry.get("license"),
        max_bytes=max_bytes,
        allowed_suffixes=allowed_suffixes,
    )


def lookup_icon_entry(
    asset_root: str | Path | None = None,
    *,
    canonical_id: str | None = None,
    game_item_id: int | str | None = None,
    asset_key: str | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Return ``(asset_key, entry)`` for an offline catalog icon, or ``None``."""
    root = resolve_asset_root() if asset_root is None else asset_root
    manifest = load_asset_manifest(root)
    if manifest is None:
        return None
    assets = manifest.get("assets")
    if not isinstance(assets, dict):
        return None
    key: str | None = asset_key if isinstance(asset_key, str) and asset_key else None
    if key is None and isinstance(canonical_id, str) and canonical_id:
        entity_icons = manifest.get("entity_icons")
        if isinstance(entity_icons, dict):
            mapped = entity_icons.get(canonical_id)
            if isinstance(mapped, str):
                key = mapped
    if key is None and game_item_id is not None and not isinstance(game_item_id, bool):
        gid_icons = manifest.get("game_item_icons")
        if isinstance(gid_icons, dict):
            mapped = gid_icons.get(str(game_item_id))
            if isinstance(mapped, str):
                key = mapped
    if not key:
        return None
    entry = assets.get(key)
    if not isinstance(entry, dict) or entry.get("kind") != "icon":
        return None
    return key, entry


def resolve_entity_icon(
    asset_root: str | Path | None = None,
    *,
    canonical_id: str | None = None,
    game_item_id: int | str | None = None,
    asset_key: str | None = None,
) -> Path | None:
    """Resolve and SHA-256-verify an offline icon for a catalog entity."""
    root = resolve_asset_root() if asset_root is None else asset_root
    found = lookup_icon_entry(
        root,
        canonical_id=canonical_id,
        game_item_id=game_item_id,
        asset_key=asset_key,
    )
    if found is None:
        return None
    _key, entry = found
    return resolve_asset_path(
        root,
        entry.get("filename"),
        entry.get("sha256"),
        entry.get("license"),
        max_bytes=512_000,
        allowed_suffixes=_DEFAULT_IMAGE_SUFFIXES,
    )


def resolve_icon_by_relative_path(
    asset_root: str | Path | None,
    relative_path: str,
) -> tuple[Path, str] | None:
    """Resolve a manifest-pinned icon by its relative path (e.g. ``icons/fish/41001.png``)."""
    if asset_root is None or not isinstance(relative_path, str):
        return None
    cleaned = relative_path.replace("\\", "/").lstrip("/")
    if not cleaned.startswith("icons/") or ".." in cleaned.split("/"):
        return None
    loaded = _load_manifest_and_index(asset_root)
    if loaded is None:
        return None
    manifest, by_filename = loaded
    key = by_filename.get(cleaned)
    if key is None and cleaned.lower().endswith(".png"):
        key = by_filename.get(cleaned[:-4] + ".webp")
    if key is None:
        return None
    assets = manifest.get("assets")
    if not isinstance(assets, dict):
        return None
    entry = assets.get(key)
    if not isinstance(entry, dict) or entry.get("kind") != "icon":
        return None
    path = resolve_asset_path(
        asset_root,
        entry.get("filename"),
        entry.get("sha256"),
        entry.get("license"),
        max_bytes=512_000,
        allowed_suffixes=_DEFAULT_IMAGE_SUFFIXES,
    )
    if path is None:
        return None
    mime = entry.get("mime_type")
    if not isinstance(mime, str) or not mime.startswith("image/"):
        mime = _IMAGE_MIME_TYPES.get(path.suffix.casefold(), "application/octet-stream")
    return path, mime


def entity_icon_url(
    asset_root: str | Path | None,
    *,
    canonical_id: str | None = None,
    game_item_id: int | str | None = None,
) -> str | None:
    """Return the local ``/assets/...`` URL for a declared offline icon, or ``None``.

    This avoids hashing hundreds of files while building JSON listings; the HTTP
    icon handler still performs full SHA-256 verification before serving bytes.
    """
    if asset_root is None:
        return None
    found = lookup_icon_entry(
        asset_root,
        canonical_id=canonical_id,
        game_item_id=game_item_id,
    )
    if found is None:
        return None
    _key, entry = found
    filename = entry.get("filename")
    digest = entry.get("sha256")
    license_id = entry.get("license")
    if (
        not isinstance(filename, str)
        or not isinstance(digest, str)
        or not re.fullmatch(r"[0-9a-fA-F]{64}", digest)
        or not isinstance(license_id, str)
        or license_id.strip().casefold() in _INVALID_LICENSES
    ):
        return None
    cleaned = filename.replace("\\", "/").lstrip("/")
    if not cleaned.startswith("icons/") or ".." in cleaned.split("/"):
        return None
    try:
        root = Path(asset_root).resolve()
        candidate = (root / cleaned).resolve()
        if not candidate.is_relative_to(root) or not candidate.is_file():
            return None
    except (OSError, ValueError):
        return None
    return "/assets/" + cleaned


def asset_icon_summary(asset_root: str | Path | None = None) -> dict[str, Any]:
    """Return lightweight metadata about locally available offline icons."""
    root = resolve_asset_root() if asset_root is None else asset_root
    manifest = load_asset_manifest(root)
    if manifest is None:
        return {"available": False, "unique_icon_files": 0, "mapped_catalog_entities": 0}
    summary = manifest.get("community_icons")
    if isinstance(summary, dict):
        return {"available": bool(summary.get("unique_icon_files")), **summary}
    assets = manifest.get("assets")
    count = sum(
        1 for entry in (assets.values() if isinstance(assets, dict) else ())
        if isinstance(entry, dict) and entry.get("kind") == "icon"
    )
    return {
        "available": count > 0,
        "unique_icon_files": count,
        "mapped_catalog_entities": len(manifest.get("entity_icons", {}) or {}),
    }


def _normalize_font_locale(locale: str | None) -> str:
    return str(locale or "").strip().replace("_", "-").casefold()


def resolve_font_face_index(font_path: Path | None, locale: str | None = None) -> int:
    """Return the TTC face index for a bundled font matching ``locale``."""
    if font_path is None:
        return 0
    if "notosanscjk" in font_path.name.casefold() and font_path.suffix.casefold() == ".ttc":
        return _CJK_TTC_FACE_INDEX.get(_normalize_font_locale(locale), 2)
    return 0


def resolve_font_family(font_path: Path | None, locale: str | None = None) -> str:
    """Return the TrueType/OpenType family name for a bundled open-source font."""
    if font_path is None:
        return "Segoe UI"
    lower = font_path.name.casefold()
    if "bevietnampro" in lower:
        return "Be Vietnam Pro"
    if "notosansthai" in lower:
        return "Noto Sans Thai"
    if "notosanscjk" in lower:
        return _CJK_TTC_FAMILY.get(_normalize_font_locale(locale), "Noto Sans CJK SC")
    if "notosans" in lower:
        return "Noto Sans"
    return "Segoe UI"


def resolve_branding_icon(asset_root: str | Path | None = None) -> Path | None:
    """Resolve the PEP HUD multi-resolution Windows ``.ico`` file."""
    root = resolve_asset_root() if asset_root is None else Path(asset_root)
    if root is None:
        return None
    resolved = resolve_manifest_asset(
        root,
        "branding_ico",
        allowed_suffixes=frozenset({".ico"}),
        max_bytes=2_000_000,
    )
    if resolved is not None:
        return resolved
    direct = Path(root) / "branding" / "pep-hud.ico"
    return direct.resolve() if direct.is_file() else None


def resolve_branding_logo(asset_root: str | Path | None = None) -> Path | None:
    """Resolve the PEP HUD 512x512 PNG application logo."""
    root = resolve_asset_root() if asset_root is None else Path(asset_root)
    if root is None:
        return None
    resolved = resolve_manifest_asset(
        root,
        "branding_logo",
        allowed_suffixes=frozenset({".png"}),
        max_bytes=2_000_000,
    )
    if resolved is not None:
        return resolved
    direct = Path(root) / "branding" / "pep-hud-logo.png"
    return direct.resolve() if direct.is_file() else None


def resolve_donate_qr(provider: str, asset_root: str | Path | None = None) -> Path | None:
    """Resolve a manifest-verified voluntary support QR PNG (``mbbank`` or ``momo``)."""
    key_map = {
        "mbbank": ("donate_qr_mbbank", "donate-mb-bank-qr.png"),
        "mb_bank": ("donate_qr_mbbank", "donate-mb-bank-qr.png"),
        "momo": ("donate_qr_momo", "donate-momo-qr.png"),
    }
    entry = key_map.get(str(provider or "").strip().casefold())
    if entry is None:
        return None
    asset_key, filename = entry
    root = resolve_asset_root() if asset_root is None else Path(asset_root)
    if root is None:
        return None
    resolved = resolve_manifest_asset(
        root,
        asset_key,
        allowed_suffixes=frozenset({".png"}),
        max_bytes=2_000_000,
    )
    if resolved is not None:
        return resolved
    direct = Path(root) / "branding" / filename
    return direct.resolve() if direct.is_file() else None


def resolve_font_asset(
    asset_root: str | Path | None = None,
    *,
    asset_key: str | None = None,
    locale: str | None = None,
    data_dir: str | Path | None = None,
) -> Path | None:
    """Resolve ONLY a verified SIL OFL 1.1 font from ``<data_dir>/lang_packs/fonts/`` or ``assets/fonts/``.

    Never reads fonts from the user's PC, game installation directory,
    ``PETIT_PLANET_GAME_DIR``, or ``C:\\Windows\\Fonts``. Rejects ``vi-vn.ttf``
    and ``font_vi_vn`` unconditionally.
    """
    def _resolve_from_lang_packs(key: str) -> Path | None:
        try:
            from .lang_packs import resolve_installed_font_path

            resolved_lp = resolve_installed_font_path(
                key,
                data_dir=Path(data_dir) if data_dir is not None else None,
            )
            if resolved_lp is not None and resolved_lp.name.casefold() not in _FORBIDDEN_FONT_NAMES:
                return resolved_lp
        except Exception:
            pass
        return None

    root = resolve_asset_root() if asset_root is None else asset_root
    if asset_key is not None:
        if asset_key.casefold() in _FORBIDDEN_FONT_KEYS:
            return None
        lp_hit = _resolve_from_lang_packs(asset_key)
        if lp_hit is not None:
            return lp_hit
        if root is None:
            return None
        resolved = resolve_manifest_asset(
            root,
            asset_key,
            allowed_suffixes=_FONT_SUFFIXES,
            max_bytes=_MAX_FONT_BYTES,
        )
        if resolved is not None and resolved.name.casefold() in _FORBIDDEN_FONT_NAMES:
            return None
        return resolved
    norm_locale = _normalize_font_locale(locale)
    candidate_keys = _LOCALE_FONT_KEYS.get(norm_locale, ("font_be_vietnam_pro",))
    for key in candidate_keys:
        if key in _FORBIDDEN_FONT_KEYS:
            continue
        lp_hit = _resolve_from_lang_packs(key)
        if lp_hit is not None:
            return lp_hit
        if root is None:
            continue
        resolved = resolve_manifest_asset(
            root,
            key,
            allowed_suffixes=_FONT_SUFFIXES,
            max_bytes=_MAX_FONT_BYTES,
        )
        if resolved is not None and resolved.name.casefold() not in _FORBIDDEN_FONT_NAMES:
            return resolved
    return None


__all__ = [
    "asset_icon_summary",
    "entity_icon_url",
    "load_asset_manifest",
    "lookup_icon_entry",
    "resolve_asset_path",
    "resolve_asset_root",
    "resolve_branding_icon",
    "resolve_branding_logo",
    "resolve_donate_qr",
    "resolve_entity_icon",
    "resolve_font_asset",
    "resolve_font_face_index",
    "resolve_font_family",
    "resolve_icon_by_relative_path",
    "resolve_manifest_asset",
]
