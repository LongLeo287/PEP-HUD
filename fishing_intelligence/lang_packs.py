# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""On-demand Language Pack Manager for PEP HUD v1.0.4+.

Unified Portable Architecture:
- Vietnamese (``vi``) and English (``en``) are built-in and always available
  offline (bundled with ``latin_PP-OCRv5_rec_mobile.onnx`` and ``BeVietnamPro``).
- The remaining 13 official game languages (``es``, ``fr``, ``de``, ``pt``,
  ``it``, ``tr``, ``id``, ``zh-CN``, ``zh-TW``, ``ja``, ``ko``, ``ru``, ``th``)
  are installed on-demand into ``<data_dir>/lang_packs/``, which survives
  auto-updates because ``data/`` is preserved untouched.
- Heavy shared assets (``cjk-font`` = ``NotoSansCJK-Regular.ttc``, ``cjk-ocr``
  = ``ch_PP-OCRv5_rec_mobile.onnx``) are deduplicated into shared resource
  packs with strict reference counting so deleting one CJK language never
  breaks another, and deleting the last referencing language reclaims disk
  space cleanly.
- All downloads stream in 64 KiB chunks to temporary files, verify SHA-256
  strictly before atomic staging extraction, reject path traversal / forbidden
  assets, and roll back cleanly on cancel, network failure, or hash mismatch.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zipfile

from .app_paths import OVERLAY_SETTINGS_NAME, resolve_app_root, resolve_data_dir
from .i18n import (
    APP_VERSION,
    DEFAULT_GAME_LANGUAGE,
    DEFAULT_LANGUAGE,
    GAME_LANGUAGE_AUTO,
    LOCALE_REGISTRY,
    clear_locale_cache,
    normalize_game_language,
    normalize_language,
)


LANG_PACKS_SCHEMA_VERSION = 1
LANG_PACKS_DIR_NAME = "lang_packs"
INSTALLED_STATE_FILENAME = "installed.json"
MANIFEST_FILENAME = "lang-packs-manifest.json"
CATALOG_ARCHIVE_PREFIX = "PEP-HUD-catalog"
OTA_DATA_RELEASE_TAG = "data-latest"

GITHUB_OWNER = "LongLeo287"
GITHUB_REPO = "PEP-HUD"
USER_AGENT = f"PEP-HUD/{APP_VERSION}"

BUILTIN_LANGUAGES: tuple[str, ...] = ("vi", "en")
DOWNLOADABLE_LANGUAGES: tuple[str, ...] = (
    "es",
    "fr",
    "de",
    "pt",
    "it",
    "tr",
    "id",
    "zh-CN",
    "zh-TW",
    "ja",
    "ko",
    "ru",
    "th",
)
ALL_OFFICIAL_LANGUAGES: tuple[str, ...] = (*BUILTIN_LANGUAGES, *DOWNLOADABLE_LANGUAGES)

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_FORBIDDEN_ARCHIVE_FILES: frozenset[str] = frozenset({"vi-vn.ttf"})

LANGUAGE_PACK_DEPS: Mapping[str, tuple[str, ...]] = {
    "vi": (),
    "en": (),
    "es": ("es",),
    "fr": ("fr",),
    "de": ("de",),
    "pt": ("pt",),
    "it": ("it",),
    "tr": ("tr",),
    "id": ("id",),
    "zh-CN": ("zh-CN", "cjk-ocr", "cjk-font"),
    "zh-TW": ("zh-TW", "cjk-ocr", "cjk-font"),
    "ja": ("ja", "cjk-ocr", "cjk-font"),
    "ko": ("ko", "ko-ocr", "cjk-font"),
    "ru": ("ru",),
    "th": ("th",),
}

LANGUAGE_OCR_RECOGNIZER: Mapping[str, str] = {
    "vi": "latin",
    "en": "latin",
    "es": "latin",
    "fr": "latin",
    "de": "latin",
    "pt": "latin",
    "it": "latin",
    "tr": "latin",
    "id": "latin",
    "zh-CN": "ch",
    "zh-TW": "ch",
    "ja": "ch",
    "ko": "korean",
    "ru": "eslav",
    "th": "th",
}

LANGUAGE_FONT_KEY: Mapping[str, str] = {
    "vi": "font_be_vietnam_pro",
    "en": "font_be_vietnam_pro",
    "es": "font_be_vietnam_pro",
    "fr": "font_be_vietnam_pro",
    "de": "font_be_vietnam_pro",
    "pt": "font_be_vietnam_pro",
    "it": "font_be_vietnam_pro",
    "tr": "font_be_vietnam_pro",
    "id": "font_be_vietnam_pro",
    "zh-CN": "font_noto_sans_cjk",
    "zh-TW": "font_noto_sans_cjk",
    "ja": "font_noto_sans_cjk",
    "ko": "font_noto_sans_cjk",
    "ru": "font_noto_sans",
    "th": "font_noto_sans_thai",
}

PACK_FONT_METADATA: Mapping[str, dict[str, Any]] = {
    "font_noto_sans_cjk": {
        "rel_path": "fonts/NotoSansCJK-Regular.ttc",
        "sha256": "b76b0433203017ca80401b2ee0dd69350349871c4b19d504c34dbdd80541690a",
        "license": "OFL-1.1",
        "size": 19484784,
    },
    "font_noto_sans": {
        "rel_path": "fonts/NotoSans-Regular.ttf",
        "sha256": "b85c38ecea8a7cfb39c24e395a4007474fa5a4fc864f6ee33309eb4948d232d5",
        "license": "OFL-1.1",
        "size": 569208,
    },
    "font_noto_sans_thai": {
        "rel_path": "fonts/NotoSansThai-Regular.ttf",
        "sha256": "404ddfb5ed0aaa6b6ec8a85700d682978992062d67da93903967b56cbd9a4acc",
        "license": "OFL-1.1",
        "size": 37752,
    },
}

PACK_SOURCE_SPECS: Mapping[str, tuple[tuple[str, str, str, Mapping[str, str]], ...]] = {
    **{
        code: (
            (f"fishing_intelligence/locales/{code}.json", f"locales/{code}.json", "locale", {"locale": code}),
        )
        for code in ("es", "fr", "de", "pt", "it", "tr", "id", "zh-CN", "zh-TW", "ja", "ko")
    },
    "cjk-ocr": (
        ("models/ocr/ch_PP-OCRv5_rec_mobile.onnx", "ocr/ch_PP-OCRv5_rec_mobile.onnx", "ocr", {"recognizer": "ch"}),
    ),
    "ko-ocr": (
        ("models/ocr/korean_PP-OCRv5_rec_mobile.onnx", "ocr/korean_PP-OCRv5_rec_mobile.onnx", "ocr", {"recognizer": "korean"}),
    ),
    "cjk-font": (
        ("assets/fonts/NotoSansCJK-Regular.ttc", "fonts/NotoSansCJK-Regular.ttc", "font", {"asset_key": "font_noto_sans_cjk", "license": "OFL-1.1"}),
        ("assets/fonts/OFL-Noto-CJK.txt", "fonts/OFL-Noto-CJK.txt", "license", {"license": "OFL-1.1"}),
    ),
    "ru": (
        ("fishing_intelligence/locales/ru.json", "locales/ru.json", "locale", {"locale": "ru"}),
        ("models/ocr/eslav_PP-OCRv5_rec_mobile.onnx", "ocr/eslav_PP-OCRv5_rec_mobile.onnx", "ocr", {"recognizer": "eslav"}),
        ("assets/fonts/NotoSans-Regular.ttf", "fonts/NotoSans-Regular.ttf", "font", {"asset_key": "font_noto_sans", "license": "OFL-1.1"}),
        ("assets/fonts/OFL-Noto.txt", "fonts/OFL-Noto.txt", "license", {"license": "OFL-1.1"}),
    ),
    "th": (
        ("fishing_intelligence/locales/th.json", "locales/th.json", "locale", {"locale": "th"}),
        ("models/ocr/th_PP-OCRv5_rec_mobile.onnx", "ocr/th_PP-OCRv5_rec_mobile.onnx", "ocr", {"recognizer": "th"}),
        ("assets/fonts/NotoSansThai-Regular.ttf", "fonts/NotoSansThai-Regular.ttf", "font", {"asset_key": "font_noto_sans_thai", "license": "OFL-1.1"}),
        ("assets/fonts/OFL-Noto.txt", "fonts/OFL-Noto.txt", "license", {"license": "OFL-1.1"}),
    ),
}

PACK_KIND_BY_ID: Mapping[str, str] = {
    **{code: "locale" for code in ("es", "fr", "de", "pt", "it", "tr", "id", "zh-CN", "zh-TW", "ja", "ko")},
    "cjk-ocr": "ocr",
    "ko-ocr": "ocr",
    "cjk-font": "font",
    "ru": "bundle",
    "th": "bundle",
}


class LanguagePackError(RuntimeError):
    """Base error for language pack operations."""


class LanguagePackChecksumError(LanguagePackError):
    """Raised when a downloaded language pack fails SHA-256 verification."""


class LanguagePackCancelledError(LanguagePackError):
    """Raised when a language pack download/install is cancelled by the user."""


class LanguagePackUnsafeArchiveError(LanguagePackError):
    """Raised when a language pack archive attempts path traversal or forbidden files."""


class LanguagePackActiveError(LanguagePackError):
    """Raised when deleting a language currently active as UI or Game language without switching."""


@dataclass(frozen=True, slots=True)
class LanguagePackStatus:
    """Resolved installation and disk/download size status for one official language."""

    code: str
    native_name: str
    builtin: bool
    installed: bool
    required_packs: tuple[str, ...]
    missing_packs: tuple[str, ...]
    download_bytes: int
    installed_bytes: int
    exclusive_bytes: int
    shared_packs: tuple[str, ...]
    ocr_recognizer: str
    font_key: str


DEFAULT_DOWNLOAD_MAX_ATTEMPTS = 3
DEFAULT_RETRY_BACKOFF_SECONDS: tuple[float, ...] = (1.0, 2.0, 4.0)


@dataclass(frozen=True, slots=True)
class DownloadProgress:
    """Rich streaming download telemetry emitted during language pack install."""

    bytes_downloaded: int
    total_bytes: int
    percent: float
    speed_bps: float = 0.0
    eta_seconds: float | None = None
    attempt: int = 1
    max_attempts: int = DEFAULT_DOWNLOAD_MAX_ATTEMPTS
    stage: str = "downloading"


def format_speed_bps(speed_bps: float) -> str:
    """Format bytes/second as human-readable throughput (e.g. ``3.2 MB/s``)."""
    bps = max(0.0, float(speed_bps or 0.0))
    if bps <= 0.0:
        return ""
    if bps >= 1024.0 * 1024.0:
        return f"{bps / (1024.0 * 1024.0):.1f} MB/s"
    if bps >= 1024.0:
        return f"{bps / 1024.0:.0f} KB/s"
    return f"{int(round(bps))} B/s"


def format_eta_seconds(eta_seconds: float | None) -> str:
    """Format remaining download ETA cleanly (e.g. ``~2s`` or ``~1m 15s``)."""
    if eta_seconds is None:
        return ""
    secs = max(0, int(round(float(eta_seconds))))
    if secs < 60:
        return f"~{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"~{mins}m {rem:02d}s"
    hrs, rem_m = divmod(mins, 60)
    return f"~{hrs}h {rem_m:02d}m"


def format_download_progress_meta(progress: DownloadProgress) -> str:
    """Format crisp inline progress metadata (``64% · 9.4 / 14.8 MB · 3.2 MB/s · ~2s``)."""
    parts: list[str] = [f"{int(round(max(0.0, min(100.0, progress.percent))))}%"]
    if progress.total_bytes > 0:
        parts.append(
            f"{format_pack_size(progress.bytes_downloaded)} / {format_pack_size(progress.total_bytes)}"
        )
    elif progress.bytes_downloaded > 0:
        parts.append(format_pack_size(progress.bytes_downloaded))
    if progress.stage == "downloading" and progress.speed_bps > 0.0:
        speed_txt = format_speed_bps(progress.speed_bps)
        if speed_txt:
            parts.append(speed_txt)
        eta_txt = format_eta_seconds(progress.eta_seconds)
        if eta_txt:
            parts.append(eta_txt)
    return " · ".join(parts)


@dataclass(frozen=True, slots=True)
class MigrationReport:
    """Structured result of migrating v1.0.3 settings/assets to v1.0.4 lang_packs."""

    migrated_locally: tuple[str, ...] = ()
    pending_download: tuple[str, ...] = ()
    already_ready: tuple[str, ...] = ()
    previous_edition: str | None = None
    fallback_ui_language: str | None = None
    fallback_game_language: str | None = None
    notes: tuple[str, ...] = ()


def lang_pack_archive_name(pack_id: str, version: str = APP_VERSION) -> str:
    """Return canonical GitHub Releases archive filename for ``pack_id``."""
    return f"PEP-HUD-langpack-{pack_id}-v{version}.zip"


def catalog_archive_name(version: str = APP_VERSION) -> str:
    """Return canonical GitHub Releases archive filename for the OTA game catalog."""
    clean_ver = str(version or APP_VERSION).strip().lstrip("v")
    return f"{CATALOG_ARCHIVE_PREFIX}-v{clean_ver}.zip"


def release_download_base_url(version: str = APP_VERSION) -> str:
    """Return canonical HTTPS GitHub Releases download base URL for ``version``."""
    clean_ver = str(version or APP_VERSION).strip().lstrip("v")
    return f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/v{clean_ver}"


def release_ota_data_download_base_url() -> str:
    """Return canonical HTTPS GitHub Releases URL for lightweight ``data-latest`` OTA releases."""
    return f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/{OTA_DATA_RELEASE_TAG}"


def release_latest_download_base_url() -> str:
    """Return canonical HTTPS GitHub Releases ``latest`` download base URL (Tier 2 fallback)."""
    return f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest/download"


def validate_lang_pack_url(url: object) -> str:
    """Enforce OWASP ASVS V15.3.2 strict HTTPS allowlist for language pack manifest & archive URLs."""
    if not isinstance(url, str):
        raise LanguagePackError(f"invalid language pack URL type: {url!r}")
    clean = url.strip()
    parsed = urlsplit(clean)
    if parsed.scheme.lower() != "https":
        raise LanguagePackError(f"refusing non-HTTPS language pack URL: {clean!r}")
    if parsed.username is not None or parsed.password is not None:
        raise LanguagePackError(f"refusing language pack URL with embedded credentials: {clean!r}")
    host = (parsed.hostname or "").lower()
    if parsed.port not in (None, 443):
        raise LanguagePackError(f"refusing non-standard HTTPS port in language pack URL: {clean!r}")
    path = parsed.path or ""
    if ".." in path.split("/") or "\\" in path:
        raise LanguagePackError(f"refusing path traversal in language pack URL: {clean!r}")
    allowed_gh_prefixes = (
        f"/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/",
        f"/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest/download/",
    )
    if host == "github.com":
        if not any(path.startswith(pref) and len(path) > len(pref) for pref in allowed_gh_prefixes):
            raise LanguagePackError(
                f"GitHub language pack URL outside allowed repository releases path: {clean!r}"
            )
        return clean
    if host in ("objects.githubusercontent.com", "release-assets.githubusercontent.com"):
        if not path or path == "/":
            raise LanguagePackError(f"empty path on {host}: {clean!r}")
        return clean
    raise LanguagePackError(f"untrusted language pack download host {host!r} in URL: {clean!r}")


def _unfrozen_dev_dist_dir() -> Path | None:
    """Return dynamic local ``<repo_root>/dist`` ONLY in unfrozen source dev runs (NEVER frozen EXEs)."""
    if getattr(sys, "frozen", False):
        return None
    cand = Path(__file__).resolve().parent.parent / "dist"
    try:
        if (cand / MANIFEST_FILENAME).is_file():
            return cand
    except OSError:
        pass
    return None


def lang_packs_dir(data_dir: Path | None = None, *, create: bool = False) -> Path:
    """Return ``<data_dir>/lang_packs`` inside the active portable data directory."""
    base = Path(data_dir).expanduser().resolve() if data_dir is not None else resolve_data_dir(create=create)
    target = base / LANG_PACKS_DIR_NAME
    if create:
        target.mkdir(parents=True, exist_ok=True)
    return target


def is_builtin_language(code: object) -> bool:
    """Return True iff ``code`` is one of the built-in languages (``vi``, ``en``)."""
    norm = normalize_language(code, default="")
    return norm in BUILTIN_LANGUAGES


def format_pack_size(num_bytes: int | float) -> str:
    """Format byte count into a concise human-readable label (e.g. ``18 KB``, ``14.5 MB``)."""
    size = max(0, int(num_bytes or 0))
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        kb = max(1, round(size / 1024))
        return f"{kb} KB"
    mb = size / (1024 * 1024)
    return f"{mb:.1f} MB" if mb < 100 else f"{mb:.0f} MB"


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _atomic_write_json(target: Path, payload: Mapping[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(dict(payload), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _sanitize_rel_path(raw: str) -> str:
    cleaned = str(raw or "").replace("\\", "/").lstrip("/")
    if not cleaned or cleaned.endswith("/"):
        raise LanguagePackUnsafeArchiveError(f"invalid relative path in pack: {raw!r}")
    parts = [p for p in cleaned.split("/") if p]
    if any(p in (".", "..") for p in parts) or ":" in parts[0]:
        raise LanguagePackUnsafeArchiveError(f"path traversal rejected: {raw!r}")
    if parts[-1].casefold() in _FORBIDDEN_ARCHIVE_FILES:
        raise LanguagePackUnsafeArchiveError(f"forbidden file rejected: {raw!r}")
    return "/".join(parts)


def validate_manifest(payload: object) -> dict[str, Any]:
    """Strictly validate a ``lang-packs-manifest.json`` mapping; raises ValueError if invalid."""
    if not isinstance(payload, Mapping):
        raise ValueError("manifest must be a JSON object")
    if payload.get("schema_version") != LANG_PACKS_SCHEMA_VERSION:
        raise ValueError(f"unsupported schema_version: {payload.get('schema_version')!r}")
    app_ver = str(payload.get("app_version") or "").strip()
    if not app_ver:
        raise ValueError("manifest missing app_version")
    packs = payload.get("packs")
    languages = payload.get("languages")
    if not isinstance(packs, Mapping) or not isinstance(languages, Mapping):
        raise ValueError("manifest missing packs or languages map")

    for pack_id, entry in packs.items():
        if not isinstance(pack_id, str) or not pack_id.strip():
            raise ValueError("invalid pack_id")
        if not isinstance(entry, Mapping):
            raise ValueError(f"pack {pack_id!r} must be an object")
        archive = str(entry.get("archive") or "").strip()
        if not archive or "/" in archive or "\\" in archive or ".." in archive:
            raise ValueError(f"invalid archive name for pack {pack_id!r}: {archive!r}")
        sha = str(entry.get("sha256") or "").strip()
        if sha and not _SHA256_RE.fullmatch(sha):
            raise ValueError(f"invalid sha256 for pack {pack_id!r}")
        size = entry.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError(f"invalid size for pack {pack_id!r}")
        files = entry.get("files")
        if not isinstance(files, list) or not files:
            raise ValueError(f"pack {pack_id!r} must declare non-empty files list")
        for fentry in files:
            if not isinstance(fentry, Mapping):
                raise ValueError(f"invalid file entry in pack {pack_id!r}")
            _sanitize_rel_path(str(fentry.get("path") or ""))
            fsha = str(fentry.get("sha256") or "").strip()
            if fsha and not _SHA256_RE.fullmatch(fsha):
                raise ValueError(f"invalid file sha256 in pack {pack_id!r}")

    for lang_code, lentry in languages.items():
        if not isinstance(lentry, Mapping):
            raise ValueError(f"language {lang_code!r} entry must be an object")
        req_packs = lentry.get("packs")
        if not isinstance(req_packs, list):
            raise ValueError(f"language {lang_code!r} missing packs list")
        for pid in req_packs:
            if pid not in packs:
                raise ValueError(f"language {lang_code!r} references unknown pack {pid!r}")

    catalog_entry = payload.get("catalog")
    if catalog_entry is not None:
        if not isinstance(catalog_entry, Mapping):
            raise ValueError("manifest catalog entry must be an object")
        cat_archive = str(catalog_entry.get("archive") or "").strip()
        if not cat_archive or "/" in cat_archive or "\\" in cat_archive or ".." in cat_archive:
            raise ValueError(f"invalid catalog archive name: {cat_archive!r}")
        for hash_field in ("sha256", "db_sha256"):
            hval = str(catalog_entry.get(hash_field) or "").strip()
            if hval and not _SHA256_RE.fullmatch(hval):
                raise ValueError(f"invalid catalog {hash_field}")
        cat_size = catalog_entry.get("size_bytes", catalog_entry.get("size", 0))
        if isinstance(cat_size, bool) or not isinstance(cat_size, int) or cat_size < 0:
            raise ValueError("invalid catalog size")
        cat_schema = catalog_entry.get("schema_version", 1)
        if isinstance(cat_schema, bool) or not isinstance(cat_schema, int) or cat_schema < 1:
            raise ValueError("invalid catalog schema_version")
        cat_entities = catalog_entry.get("entity_count", 0)
        if isinstance(cat_entities, bool) or not isinstance(cat_entities, int) or cat_entities < 0:
            raise ValueError("invalid catalog entity_count")

    return json.loads(json.dumps(dict(payload)))


def build_lang_packs_manifest(
    repo_root: Path,
    *,
    output_dir: Path | None = None,
    version: str = APP_VERSION,
    build_zips: bool = False,
) -> dict[str, Any]:
    """Build deterministic language pack ZIPs (optional) and ``lang-packs-manifest.json``.

    When ``build_zips=True``, writes all ``PEP-HUD-langpack-<pack_id>-v<version>.zip``
    archives into ``output_dir`` with deterministic timestamps and records each
    archive's exact byte ``size`` and ``sha256`` in the returned manifest.
    """
    root = Path(repo_root).resolve()
    out_dir = Path(output_dir).resolve() if output_dir is not None else None
    if build_zips:
        if out_dir is None:
            raise ValueError("output_dir is required when build_zips=True")
        out_dir.mkdir(parents=True, exist_ok=True)

    packs_dict: dict[str, Any] = {}
    for pack_id, file_specs in PACK_SOURCE_SPECS.items():
        archive_name = lang_pack_archive_name(pack_id, version=version)
        file_entries: list[dict[str, Any]] = []
        installed_size = 0
        resolved_sources: list[tuple[Path, str]] = []
        for src_rel, dst_rel, kind, extra in file_specs:
            src_path = (root / src_rel).resolve()
            if not src_path.is_file():
                raise FileNotFoundError(f"Missing language pack source asset: {src_path}")
            f_size = src_path.stat().st_size
            f_sha = _sha256_file(src_path)
            installed_size += f_size
            clean_dst = _sanitize_rel_path(dst_rel)
            entry: dict[str, Any] = {
                "path": clean_dst,
                "sha256": f_sha,
                "size": f_size,
                "kind": kind,
            }
            entry.update(extra)
            file_entries.append(entry)
            resolved_sources.append((src_path, clean_dst))

        zip_size = installed_size
        zip_sha = ""
        if build_zips and out_dir is not None:
            zip_path = out_dir / archive_name
            tmp_zip = out_dir / f".{archive_name}.tmp"
            try:
                with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
                    for src_path, arcname in resolved_sources:
                        zinfo = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
                        zinfo.compress_type = zipfile.ZIP_DEFLATED
                        zf.writestr(zinfo, src_path.read_bytes())
                os.replace(tmp_zip, zip_path)
            except Exception:
                try:
                    tmp_zip.unlink()
                except OSError:
                    pass
                raise
            zip_size = zip_path.stat().st_size
            zip_sha = _sha256_file(zip_path)
        else:
            if pack_id in ("es", "fr", "de", "pt", "it", "tr", "id", "zh-CN", "zh-TW", "ja", "ko"):
                zip_size = max(12_000, round(installed_size * 0.28))
            elif pack_id == "cjk-font":
                zip_size = round(installed_size * 0.78)
            else:
                zip_size = round(installed_size * 0.90)

        pack_obj: dict[str, Any] = {
            "pack_id": pack_id,
            "archive": archive_name,
            "size": int(zip_size),
            "installed_size": int(installed_size),
            "sha256": zip_sha,
            "kind": PACK_KIND_BY_ID.get(pack_id, "bundle"),
            "files": file_entries,
        }
        for _src, _dst, kind, extra in file_specs:
            if kind == "ocr" and "recognizer" in extra:
                pack_obj["recognizer"] = extra["recognizer"]
        packs_dict[pack_id] = pack_obj

    languages_dict: dict[str, Any] = {}
    for code in ALL_OFFICIAL_LANGUAGES:
        info = LOCALE_REGISTRY[code]
        languages_dict[code] = {
            "code": code,
            "native_name": info.native_name,
            "builtin": code in BUILTIN_LANGUAGES,
            "packs": list(LANGUAGE_PACK_DEPS[code]),
            "ocr_recognizer": LANGUAGE_OCR_RECOGNIZER[code],
            "font_key": LANGUAGE_FONT_KEY[code],
        }

    catalog_block: dict[str, Any] | None = None
    cat_src = (root / "fishing_intelligence" / "catalog_data" / "catalog.sqlite3").resolve()
    if cat_src.is_file():
        from .database import validate_catalog_sqlite

        cat_stats = validate_catalog_sqlite(cat_src, min_entities=1)
        cat_db_size = cat_src.stat().st_size
        cat_db_sha = _sha256_file(cat_src)
        cat_archive = catalog_archive_name(version=version)
        cat_version = str(version)
        src_manifest_path = cat_src.with_name("source-manifest.json")
        if src_manifest_path.is_file():
            try:
                sm = json.loads(src_manifest_path.read_text(encoding="utf-8"))
                snap_at = str(sm.get("generated_at") or sm.get("updated_at") or "").strip()
                if snap_at:
                    cat_version = f"{version}+{snap_at[:10]}"
            except (OSError, ValueError, json.JSONDecodeError):
                pass
        cat_meta_payload = {
            "catalog_version": cat_version,
            "schema_version": int(cat_stats["schema_version"]),
            "entity_count": int(cat_stats["entity_count"]),
            "i18n_count": int(cat_stats["i18n_count"]),
            "sha256": cat_db_sha,
            "db_sha256": cat_db_sha,
            "size_bytes": int(cat_db_size),
        }
        cat_zip_size = max(1024, round(cat_db_size * 0.35))
        cat_zip_sha = ""
        if build_zips and out_dir is not None:
            cat_zip_path = out_dir / cat_archive
            tmp_cat_zip = out_dir / f".{cat_archive}.tmp"
            try:
                with zipfile.ZipFile(tmp_cat_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
                    zinfo_db = zipfile.ZipInfo("catalog.sqlite3", date_time=(2026, 1, 1, 0, 0, 0))
                    zinfo_db.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(zinfo_db, cat_src.read_bytes())
                    zinfo_meta = zipfile.ZipInfo("catalog_meta.json", date_time=(2026, 1, 1, 0, 0, 0))
                    zinfo_meta.compress_type = zipfile.ZIP_DEFLATED
                    zf.writestr(
                        zinfo_meta,
                        (json.dumps(cat_meta_payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                    )
                os.replace(tmp_cat_zip, cat_zip_path)
            except Exception:
                try:
                    tmp_cat_zip.unlink()
                except OSError:
                    pass
                raise
            cat_zip_size = cat_zip_path.stat().st_size
            cat_zip_sha = _sha256_file(cat_zip_path)
        catalog_block = {
            "archive": cat_archive,
            "url": f"{release_download_base_url(version)}/{cat_archive}",
            "size": int(cat_zip_size),
            "size_bytes": int(cat_zip_size),
            "installed_size": int(cat_db_size),
            "sha256": cat_zip_sha,
            "db_sha256": cat_db_sha,
            "catalog_version": cat_version,
            "schema_version": int(cat_stats["schema_version"]),
            "entity_count": int(cat_stats["entity_count"]),
        }

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = {
        "schema_version": LANG_PACKS_SCHEMA_VERSION,
        "manifest_revision": int(datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")),
        "generated_at": generated_at,
        "app_version": str(version),
        "release_tag": f"v{str(version).lstrip('v')}",
        "release_base_url": release_download_base_url(version),
        "builtin_languages": list(BUILTIN_LANGUAGES),
        "packs": packs_dict,
        "languages": languages_dict,
    }
    if catalog_block is not None:
        manifest["catalog"] = catalog_block
    if build_zips and out_dir is not None:
        _atomic_write_json(out_dir / MANIFEST_FILENAME, manifest)
    return manifest


def _manifest_candidate_paths(
    *,
    app_root: Path | None = None,
    data_dir: Path | None = None,
) -> list[Path]:
    candidates: list[Path] = []
    if data_dir is not None:
        candidates.append(lang_packs_dir(data_dir) / MANIFEST_FILENAME)
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        candidates.append(Path(bundle_root) / MANIFEST_FILENAME)
        candidates.append(Path(bundle_root) / "assets" / MANIFEST_FILENAME)
    root = Path(app_root).resolve() if app_root is not None else resolve_app_root()
    candidates.extend((
        root / MANIFEST_FILENAME,
        root / "_internal" / MANIFEST_FILENAME,
        root / "assets" / MANIFEST_FILENAME,
        Path(__file__).resolve().with_name(MANIFEST_FILENAME),
    ))
    dev_dist = _unfrozen_dev_dist_dir()
    if dev_dist is not None:
        candidates.append(dev_dist / MANIFEST_FILENAME)
    return candidates


def load_manifest(
    *,
    app_root: Path | None = None,
    data_dir: Path | None = None,
) -> dict[str, Any]:
    """Load the best available verified ``lang-packs-manifest.json`` with safe offline fallback."""
    for path in _manifest_candidate_paths(app_root=app_root, data_dir=data_dir):
        if not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return validate_manifest(raw)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
    root = Path(app_root).resolve() if app_root is not None else resolve_app_root()
    try:
        return build_lang_packs_manifest(root, version=APP_VERSION, build_zips=False)
    except FileNotFoundError:
        packs_dict: dict[str, Any] = {}
        for pack_id, file_specs in PACK_SOURCE_SPECS.items():
            packs_dict[pack_id] = {
                "pack_id": pack_id,
                "archive": lang_pack_archive_name(pack_id, version=APP_VERSION),
                "size": 18_000 if pack_id in ("es", "fr", "de", "pt", "it", "tr", "id", "zh-CN", "zh-TW", "ja", "ko") else 4_000_000,
                "installed_size": 70_000 if pack_id in ("es", "fr", "de", "pt", "it", "tr", "id", "zh-CN", "zh-TW", "ja", "ko") else 4_500_000,
                "sha256": "",
                "kind": PACK_KIND_BY_ID.get(pack_id, "bundle"),
                "files": [
                    {"path": dst, "sha256": "", "size": 0, "kind": kind, **extra}
                    for _src, dst, kind, extra in file_specs
                ],
            }
        return {
            "schema_version": LANG_PACKS_SCHEMA_VERSION,
            "app_version": APP_VERSION,
            "release_tag": f"v{APP_VERSION}",
            "release_base_url": release_download_base_url(APP_VERSION),
            "builtin_languages": list(BUILTIN_LANGUAGES),
            "packs": packs_dict,
            "languages": {
                code: {
                    "code": code,
                    "native_name": LOCALE_REGISTRY[code].native_name,
                    "builtin": code in BUILTIN_LANGUAGES,
                    "packs": list(LANGUAGE_PACK_DEPS[code]),
                    "ocr_recognizer": LANGUAGE_OCR_RECOGNIZER[code],
                    "font_key": LANGUAGE_FONT_KEY[code],
                }
                for code in ALL_OFFICIAL_LANGUAGES
            },
        }


def fetch_remote_manifest(
    *,
    version: str = APP_VERSION,
    manifest_url: str | None = None,
    timeout: float = 10.0,
    opener: Callable[[Request], Any] | None = None,
    cache_data_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Fetch and validate ``lang-packs-manifest.json`` with resilient multi-tier fallback.

    Resolution tiers:
    - Tier 1 (Primary): ``https://github.com/LongLeo287/PEP-HUD/releases/download/v<ver>/lang-packs-manifest.json``
    - Tier 2 (Fallback on HTTP 404): ``https://github.com/LongLeo287/PEP-HUD/releases/latest/download/lang-packs-manifest.json``
    - Tier 3 (Unfrozen local dev ONLY, never active in frozen EXEs): dynamic ``<repo_root>/dist/lang-packs-manifest.json``
      when GitHub returns HTTP 404 (e.g. testing unreleased version locally before tag publish).
    """
    urls_to_try: list[str] = []
    if manifest_url is not None:
        if not isinstance(manifest_url, str) or not manifest_url.startswith("https://"):
            return None
        if opener is None:
            try:
                validate_lang_pack_url(manifest_url)
            except LanguagePackError:
                return None
        urls_to_try.append(manifest_url)
    else:
        urls_to_try.append(f"{release_download_base_url(version)}/{MANIFEST_FILENAME}")
        urls_to_try.append(f"{release_latest_download_base_url()}/{MANIFEST_FILENAME}")

    validated: dict[str, Any] | None = None
    saw_404 = False
    for idx, url in enumerate(urls_to_try):
        if opener is None:
            try:
                validate_lang_pack_url(url)
            except LanguagePackError:
                continue
        req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        try:
            cm = opener(req) if opener is not None else urlopen(req, timeout=timeout)
            with cm as resp:
                raw_bytes = bytes(resp.read())
            parsed = json.loads(raw_bytes.decode("utf-8"))
            validated = validate_manifest(parsed)
            if idx == 1 and manifest_url is None:
                validated["release_base_url"] = release_latest_download_base_url()
            break
        except HTTPError as exc:
            if int(getattr(exc, "code", 0) or 0) == 404:
                saw_404 = True
                continue
            return None
        except (URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError):
            if idx == 0 and len(urls_to_try) > 1:
                return None
            return None

    if validated is None and saw_404 and manifest_url is None:
        dev_dist = _unfrozen_dev_dist_dir()
        if dev_dist is not None:
            try:
                raw = json.loads((dev_dist / MANIFEST_FILENAME).read_text(encoding="utf-8"))
                validated = validate_manifest(raw)
            except (OSError, ValueError, json.JSONDecodeError):
                validated = None

    if validated is None:
        return None

    if cache_data_dir is not None:
        try:
            cache_dir = lang_packs_dir(cache_data_dir, create=True)
            _atomic_write_json(cache_dir / MANIFEST_FILENAME, validated)
        except OSError:
            pass
    return validated


def _empty_installed_state() -> dict[str, Any]:
    return {
        "schema_version": LANG_PACKS_SCHEMA_VERSION,
        "installed_languages": [],
        "installed_packs": {},
        "pending_migration_languages": [],
        "migration_completed_from": None,
    }


def load_installed_state(data_dir: Path | None = None) -> dict[str, Any]:
    """Load ``<data_dir>/lang_packs/installed.json`` safely."""
    lp_dir = lang_packs_dir(data_dir, create=False)
    state_path = lp_dir / INSTALLED_STATE_FILENAME
    if not state_path.is_file():
        return _empty_installed_state()
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return _empty_installed_state()
    if not isinstance(raw, dict):
        return _empty_installed_state()
    langs = [
        normalize_language(c, default="")
        for c in (raw.get("installed_languages") or [])
        if isinstance(c, str)
    ]
    clean_langs = list(dict.fromkeys(c for c in langs if c in DOWNLOADABLE_LANGUAGES))
    raw_packs = raw.get("installed_packs")
    clean_packs: dict[str, Any] = {}
    if isinstance(raw_packs, dict):
        for pid, entry in raw_packs.items():
            if not isinstance(pid, str) or not isinstance(entry, dict):
                continue
            files = [str(f) for f in (entry.get("files") or []) if isinstance(f, str)]
            refs = [
                normalize_language(c, default="")
                for c in (entry.get("ref_languages") or [])
                if isinstance(c, str)
            ]
            clean_refs = list(dict.fromkeys(c for c in refs if c in DOWNLOADABLE_LANGUAGES))
            clean_packs[pid] = {
                "version": str(entry.get("version") or APP_VERSION),
                "sha256": str(entry.get("sha256") or ""),
                "size": int(entry.get("size") or 0),
                "installed_at_utc": str(entry.get("installed_at_utc") or ""),
                "files": files,
                "ref_languages": clean_refs,
            }
    pending = [
        normalize_language(c, default="")
        for c in (raw.get("pending_migration_languages") or [])
        if isinstance(c, str)
    ]
    clean_pending = list(dict.fromkeys(c for c in pending if c in DOWNLOADABLE_LANGUAGES))
    return {
        "schema_version": LANG_PACKS_SCHEMA_VERSION,
        "installed_languages": clean_langs,
        "installed_packs": clean_packs,
        "pending_migration_languages": clean_pending,
        "migration_completed_from": raw.get("migration_completed_from"),
    }


def save_installed_state(state: Mapping[str, Any], data_dir: Path | None = None) -> Path:
    """Atomically write ``<data_dir>/lang_packs/installed.json``."""
    lp_dir = lang_packs_dir(data_dir, create=True)
    target = lp_dir / INSTALLED_STATE_FILENAME
    _atomic_write_json(target, state)
    return target


def _pack_files_present(pack_id: str, state: Mapping[str, Any], manifest: Mapping[str, Any], lp_dir: Path) -> bool:
    inst_packs = state.get("installed_packs") or {}
    if pack_id not in inst_packs:
        return False
    pack_meta = (manifest.get("packs") or {}).get(pack_id)
    if isinstance(pack_meta, Mapping) and isinstance(pack_meta.get("files"), list):
        required_files = [str(f.get("path") or "") for f in pack_meta["files"] if isinstance(f, Mapping)]
    else:
        required_files = list(inst_packs[pack_id].get("files") or [])
    if not required_files:
        return False
    for rel in required_files:
        try:
            clean = _sanitize_rel_path(rel)
        except LanguagePackUnsafeArchiveError:
            return False
        if not (lp_dir / clean).is_file():
            return False
    return True


def is_language_installed(
    code: object,
    *,
    data_dir: Path | None = None,
    manifest: Mapping[str, Any] | None = None,
) -> bool:
    """Return True iff ``code`` is built-in (``vi``/``en``) or fully installed in ``<data_dir>/lang_packs/``."""
    norm = normalize_language(code, default="")
    if not norm:
        return False
    if norm in BUILTIN_LANGUAGES:
        return True
    if norm not in DOWNLOADABLE_LANGUAGES:
        return False
    mf = dict(manifest) if manifest is not None else load_manifest(data_dir=data_dir)
    state = load_installed_state(data_dir=data_dir)
    if norm not in state["installed_languages"]:
        return False
    lp_dir = lang_packs_dir(data_dir, create=False)
    lang_entry = (mf.get("languages") or {}).get(norm) or {}
    req_packs = tuple(lang_entry.get("packs") or LANGUAGE_PACK_DEPS.get(norm, ()))
    return all(_pack_files_present(pid, state, mf, lp_dir) for pid in req_packs)


def list_installed_languages(
    *,
    data_dir: Path | None = None,
    manifest: Mapping[str, Any] | None = None,
) -> tuple[str, ...]:
    """Return ordered tuple of all built-in + installed official language codes."""
    mf = dict(manifest) if manifest is not None else load_manifest(data_dir=data_dir)
    return tuple(
        code for code in ALL_OFFICIAL_LANGUAGES
        if is_language_installed(code, data_dir=data_dir, manifest=mf)
    )


def get_language_pack_status(
    code: str,
    *,
    data_dir: Path | None = None,
    manifest: Mapping[str, Any] | None = None,
) -> LanguagePackStatus:
    """Compute exact installation, download size, and disk usage status for one language."""
    norm = normalize_language(code, default=DEFAULT_LANGUAGE)
    mf = dict(manifest) if manifest is not None else load_manifest(data_dir=data_dir)
    state = load_installed_state(data_dir=data_dir)
    lp_dir = lang_packs_dir(data_dir, create=False)
    info = LOCALE_REGISTRY[norm]
    packs_map = mf.get("packs") or {}
    lang_entry = (mf.get("languages") or {}).get(norm) or {}
    builtin = norm in BUILTIN_LANGUAGES
    req_packs = tuple(lang_entry.get("packs") or LANGUAGE_PACK_DEPS.get(norm, ()))

    if builtin:
        return LanguagePackStatus(
            code=norm,
            native_name=info.native_name,
            builtin=True,
            installed=True,
            required_packs=(),
            missing_packs=(),
            download_bytes=0,
            installed_bytes=0,
            exclusive_bytes=0,
            shared_packs=(),
            ocr_recognizer=LANGUAGE_OCR_RECOGNIZER[norm],
            font_key=LANGUAGE_FONT_KEY[norm],
        )

    missing_packs = tuple(pid for pid in req_packs if not _pack_files_present(pid, state, mf, lp_dir))
    installed = (norm in state["installed_languages"]) and (len(missing_packs) == 0)

    download_bytes = sum(int((packs_map.get(pid) or {}).get("size") or 0) for pid in missing_packs)
    if not installed and download_bytes == 0 and req_packs:
        download_bytes = sum(int((packs_map.get(pid) or {}).get("size") or 0) for pid in req_packs)

    installed_bytes = 0
    exclusive_bytes = 0
    shared_packs: list[str] = []
    inst_packs = state.get("installed_packs") or {}
    if installed:
        for pid in req_packs:
            p_entry = inst_packs.get(pid) or {}
            p_files = p_entry.get("files") or [
                str(f.get("path") or "") for f in ((packs_map.get(pid) or {}).get("files") or [])
            ]
            p_bytes = 0
            for rel in p_files:
                fp = lp_dir / rel
                if fp.is_file():
                    try:
                        p_bytes += fp.stat().st_size
                    except OSError:
                        pass
            installed_bytes += p_bytes
            refs = set(p_entry.get("ref_languages") or ())
            other_refs = refs - {norm}
            if other_refs:
                shared_packs.append(pid)
            else:
                exclusive_bytes += p_bytes

    return LanguagePackStatus(
        code=norm,
        native_name=info.native_name,
        builtin=False,
        installed=installed,
        required_packs=req_packs,
        missing_packs=missing_packs,
        download_bytes=download_bytes,
        installed_bytes=installed_bytes,
        exclusive_bytes=exclusive_bytes,
        shared_packs=tuple(shared_packs),
        ocr_recognizer=LANGUAGE_OCR_RECOGNIZER[norm],
        font_key=LANGUAGE_FONT_KEY[norm],
    )


def list_all_language_statuses(
    *,
    data_dir: Path | None = None,
    manifest: Mapping[str, Any] | None = None,
) -> list[LanguagePackStatus]:
    """Return status for all 15 official languages in canonical order."""
    mf = dict(manifest) if manifest is not None else load_manifest(data_dir=data_dir)
    return [
        get_language_pack_status(code, data_dir=data_dir, manifest=mf)
        for code in ALL_OFFICIAL_LANGUAGES
    ]


def total_installed_disk_bytes(data_dir: Path | None = None) -> int:
    """Return exact disk space in bytes occupied by installed files inside ``<data_dir>/lang_packs/``."""
    lp_dir = lang_packs_dir(data_dir, create=False)
    if not lp_dir.is_dir():
        return 0
    total = 0
    for item in lp_dir.rglob("*"):
        if not item.is_file():
            continue
        rel_parts = item.relative_to(lp_dir).parts
        if any(part.startswith(".staging-") or part.endswith(".tmp") for part in rel_parts):
            continue
        if len(rel_parts) == 1 and rel_parts[0] in (INSTALLED_STATE_FILENAME, MANIFEST_FILENAME):
            continue
        try:
            total += item.stat().st_size
        except OSError:
            pass
    return total


def _check_cancelled(cancel_event: Any | None) -> None:
    if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
        raise LanguagePackCancelledError("language pack installation cancelled")


def _extract_pack_zip_safely(zip_path: Path, dest_dir: Path, *, expected_files: Sequence[Mapping[str, Any]] = ()) -> list[str]:
    """Safely extract a verified pack ZIP into ``dest_dir`` via hardened ``safe_extract_zip``."""
    from .safe_archive import LANG_PACK_ALLOWED_EXTENSIONS, SafeArchiveError, safe_extract_zip

    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    try:
        extracted_rels = safe_extract_zip(
            zip_path,
            dest,
            allowed_extensions=LANG_PACK_ALLOWED_EXTENSIONS,
            max_files=2000,
            max_total_bytes=512 * 1024 * 1024,
            max_compression_ratio=120.0,
        )
    except SafeArchiveError as exc:
        raise LanguagePackUnsafeArchiveError(str(exc)) from exc

    sanitized_rels: list[str] = []
    for rel in extracted_rels:
        clean_rel = _sanitize_rel_path(rel)
        sanitized_rels.append(clean_rel)

    for fentry in expected_files:
        clean_rel = _sanitize_rel_path(str(fentry.get("path") or ""))
        expected_fsha = str(fentry.get("sha256") or "").strip().lower()
        target = dest / clean_rel
        if not target.is_file():
            raise LanguagePackChecksumError(f"expected file missing from pack archive: {clean_rel}")
        if expected_fsha:
            actual_fsha = _sha256_file(target)
            if not hmac.compare_digest(actual_fsha, expected_fsha):
                raise LanguagePackChecksumError(f"inner file SHA-256 mismatch for {clean_rel}")
    return sanitized_rels


def _is_retryable_download_error(exc: BaseException) -> bool:
    """Return True when ``exc`` is a transient network/stream error eligible for retry."""
    if isinstance(exc, LanguagePackCancelledError):
        return False
    if isinstance(exc, HTTPError):
        return int(getattr(exc, "code", 0) or 0) in (408, 425, 429, 500, 502, 503, 504)
    return isinstance(exc, (URLError, TimeoutError, OSError, http.client.HTTPException))


def _sleep_cancellable(
    delay: float,
    cancel_event: Any | None,
    sleep_fn: Callable[[float], None] | None = None,
) -> None:
    """Wait ``delay`` seconds while waking immediately if ``cancel_event`` is set."""
    _check_cancelled(cancel_event)
    wait_s = max(0.0, float(delay))
    if wait_s <= 0.0:
        return
    if sleep_fn is not None:
        sleep_fn(wait_s)
        _check_cancelled(cancel_event)
        return
    wait_method = getattr(cancel_event, "wait", None) if cancel_event is not None else None
    if callable(wait_method):
        if wait_method(wait_s):
            raise LanguagePackCancelledError("language pack installation cancelled")
        _check_cancelled(cancel_event)
        return
    deadline = time.monotonic() + wait_s
    while True:
        _check_cancelled(cancel_event)
        rem = deadline - time.monotonic()
        if rem <= 0.0:
            break
        time.sleep(min(0.05, rem))


def _response_status_code(resp: Any) -> int:
    for attr in ("status", "code"):
        val = getattr(resp, attr, None)
        if isinstance(val, int) and val > 0:
            return val
    getcode = getattr(resp, "getcode", None)
    if callable(getcode):
        try:
            code = getcode()
            if isinstance(code, int) and code > 0:
                return code
        except Exception:
            pass
    return 200


def _stream_download_file(
    url: str,
    dest_tmp: Path,
    *,
    timeout: float,
    opener: Callable[[Request], Any] | None,
    cancel_event: Any | None,
    on_chunk: Callable[[int], None] | None,
    on_reset: Callable[[int], None] | None = None,
    on_retry: Callable[[int, int, float], None] | None = None,
    expected_size: int = 0,
    max_attempts: int = DEFAULT_DOWNLOAD_MAX_ATTEMPTS,
    retry_delays: Sequence[float] = DEFAULT_RETRY_BACKOFF_SECONDS,
    sleep_fn: Callable[[float], None] | None = None,
    chunk_size: int = 65536,
) -> tuple[str, int]:
    """Stream an HTTPS archive into ``dest_tmp`` with retry + HTTP Range resume.

    - Retries transient network/stream failures up to ``max_attempts`` times
      with exponential backoff (default ``1s -> 2s -> 4s``).
    - Sends ``Range: bytes=<offset>-`` when partial bytes already exist in
      ``dest_tmp``; appends cleanly on HTTP ``206 Partial Content`` and
      restarts cleanly from byte 0 on HTTP ``200 OK``.
    - Respects ``cancel_event`` immediately both during streaming and during
      retry backoff sleeps.
    """
    if not isinstance(url, str) or not url.startswith("https://"):
        raise LanguagePackError(f"refusing non-HTTPS language pack URL: {url!r}")
    if opener is None:
        validate_lang_pack_url(url)
    attempts = max(1, int(max_attempts))
    delays = tuple(float(d) for d in retry_delays) if retry_delays else DEFAULT_RETRY_BACKOFF_SECONDS
    read_sz = max(4096, int(chunk_size))
    last_exc: Exception | None = None

    for attempt in range(1, attempts + 1):
        _check_cancelled(cancel_event)
        existing_size = dest_tmp.stat().st_size if dest_tmp.is_file() else 0
        headers: dict[str, str] = {
            "User-Agent": USER_AGENT,
            "Accept": "application/octet-stream",
        }
        if existing_size > 0:
            headers["Range"] = f"bytes={existing_size}-"
        req = Request(url, headers=headers)

        try:
            cm = opener(req) if opener is not None else urlopen(req, timeout=timeout)
            with cm as resp:
                status_code = _response_status_code(resp)
                resuming = existing_size > 0 and status_code == 206
                if existing_size > 0 and not resuming:
                    if on_reset is not None:
                        on_reset(existing_size)
                    existing_size = 0
                mode = "ab" if resuming else "wb"
                written = existing_size
                attempt_bytes = 0
                raw_cl = None
                hdrs_obj = getattr(resp, "headers", None)
                if hdrs_obj is not None and hasattr(hdrs_obj, "get"):
                    raw_cl = hdrs_obj.get("Content-Length")
                promised_attempt_bytes = 0
                if raw_cl is not None:
                    try:
                        promised_attempt_bytes = max(0, int(str(raw_cl).strip()))
                    except ValueError:
                        promised_attempt_bytes = 0
                with dest_tmp.open(mode) as handle:
                    supports_chunk = True
                    while True:
                        _check_cancelled(cancel_event)
                        if supports_chunk:
                            try:
                                chunk = resp.read(read_sz)
                            except TypeError:
                                supports_chunk = False
                                chunk = resp.read()
                        else:
                            chunk = b""
                        if not chunk:
                            break
                        data = bytes(chunk)
                        handle.write(data)
                        written += len(data)
                        attempt_bytes += len(data)
                        if on_chunk is not None:
                            on_chunk(len(data))
                        if not supports_chunk:
                            break
                    handle.flush()

            if promised_attempt_bytes > 0 and attempt_bytes < promised_attempt_bytes:
                raise OSError(
                    f"incomplete language pack stream ({attempt_bytes}/{promised_attempt_bytes} bytes)"
                )
            return _sha256_file(dest_tmp), written
        except LanguagePackCancelledError:
            raise
        except Exception as exc:
            last_exc = exc
            if attempt >= attempts or not _is_retryable_download_error(exc):
                raise
            delay = delays[min(attempt - 1, len(delays) - 1)]
            if on_retry is not None:
                on_retry(attempt + 1, attempts, delay)
            _sleep_cancellable(delay, cancel_event, sleep_fn=sleep_fn)

    assert last_exc is not None
    raise last_exc


def _clear_runtime_caches() -> None:
    clear_locale_cache()
    try:
        from . import hud_render
        clear_fn = getattr(hud_render, "clear_font_caches", None)
        if callable(clear_fn):
            clear_fn()
    except Exception:
        pass


def install_language_pack(
    code: str,
    *,
    data_dir: Path | None = None,
    manifest: Mapping[str, Any] | None = None,
    opener: Callable[[Request], Any] | None = None,
    timeout: float = 60.0,
    progress_callback: Callable[[str, int, int, float], None] | None = None,
    progress_detail_callback: Callable[[DownloadProgress], None] | None = None,
    cancel_event: Any | None = None,
    local_archives_dir: Path | None = None,
    chunk_size: int = 65536,
    max_attempts: int = DEFAULT_DOWNLOAD_MAX_ATTEMPTS,
    retry_delays: Sequence[float] = DEFAULT_RETRY_BACKOFF_SECONDS,
    sleep_fn: Callable[[float], None] | None = None,
    clock_fn: Callable[[], float] | None = None,
) -> LanguagePackStatus:
    """Download, verify SHA-256, and atomically install all packs needed for ``code``.

    ``progress_callback(phase, downloaded_bytes, total_bytes, percent)`` receives
    phases ``"downloading"``, ``"retrying"``, ``"verifying"``, ``"extracting"``,
    ``"installing"``, and ``"done"``.
    ``progress_detail_callback(DownloadProgress)`` receives full live telemetry
    including ``speed_bps``, ``eta_seconds``, ``attempt``, ``max_attempts``, and
    ``stage``.
    Rolls back cleanly on cancel, network failure, zip-slip, or SHA-256 mismatch.
    """
    norm = normalize_language(code, default="")
    if not norm or norm not in ALL_OFFICIAL_LANGUAGES:
        raise LanguagePackError(f"unsupported language code: {code!r}")
    eff_attempts = max(1, int(max_attempts))
    if norm in BUILTIN_LANGUAGES:
        if progress_callback is not None:
            progress_callback("done", 0, 0, 100.0)
        if progress_detail_callback is not None:
            progress_detail_callback(
                DownloadProgress(
                    bytes_downloaded=0,
                    total_bytes=0,
                    percent=100.0,
                    speed_bps=0.0,
                    eta_seconds=0.0,
                    attempt=1,
                    max_attempts=eff_attempts,
                    stage="done",
                )
            )
        return get_language_pack_status(norm, data_dir=data_dir, manifest=manifest)

    mf = validate_manifest(manifest) if manifest is not None else load_manifest(data_dir=data_dir)
    lp_dir = lang_packs_dir(data_dir, create=True)
    state = load_installed_state(data_dir=data_dir)
    packs_map = mf["packs"]
    lang_entry = mf["languages"].get(norm)
    if not isinstance(lang_entry, Mapping):
        raise LanguagePackError(f"language {norm!r} missing from manifest")
    req_packs = tuple(lang_entry["packs"])
    missing_packs = tuple(pid for pid in req_packs if not _pack_files_present(pid, state, mf, lp_dir))

    if missing_packs and any(
        not _SHA256_RE.fullmatch(str((packs_map.get(pid) or {}).get("sha256") or "").strip().lower())
        for pid in missing_packs
    ):
        refreshed = fetch_remote_manifest(
            version=str(mf.get("app_version") or APP_VERSION),
            timeout=min(float(timeout), 15.0),
            opener=opener,
            cache_data_dir=data_dir,
        )
        if refreshed is not None:
            mf = refreshed
            packs_map = mf["packs"]
            lang_entry = mf["languages"].get(norm) or lang_entry
            req_packs = tuple(lang_entry["packs"])
            missing_packs = tuple(pid for pid in req_packs if not _pack_files_present(pid, state, mf, lp_dir))

    now_fn = clock_fn or time.monotonic
    dl_start_mono: float | None = None
    stream_bytes_total = 0
    ewma_speed_bps = 0.0
    last_speed_mono: float | None = None
    last_speed_bytes = 0
    current_attempt = 1

    def _compute_speed_and_eta(dl: int, total: int, stage: str) -> tuple[float, float | None]:
        nonlocal dl_start_mono, ewma_speed_bps, last_speed_mono, last_speed_bytes
        if stage != "downloading":
            return (0.0, 0.0 if stage == "done" else None)
        now = float(now_fn())
        if dl_start_mono is None:
            dl_start_mono = now
            last_speed_mono = now
            last_speed_bytes = stream_bytes_total
            return (0.0, None)
        dt_window = now - (last_speed_mono if last_speed_mono is not None else dl_start_mono)
        if dt_window >= 0.15 and stream_bytes_total > last_speed_bytes:
            inst_bps = (stream_bytes_total - last_speed_bytes) / dt_window
            ewma_speed_bps = inst_bps if ewma_speed_bps <= 0.0 else (0.35 * inst_bps + 0.65 * ewma_speed_bps)
            last_speed_mono = now
            last_speed_bytes = stream_bytes_total
        elif ewma_speed_bps <= 0.0 and stream_bytes_total > 0:
            total_dt = now - dl_start_mono
            if total_dt > 1e-4:
                ewma_speed_bps = stream_bytes_total / total_dt
        speed = max(0.0, ewma_speed_bps)
        eta: float | None = None
        if speed > 0.0 and total > 0:
            remaining = max(0, total - dl)
            eta = remaining / speed
        return (speed, eta)

    def _emit(stage: str, dl: int, total: int, *, attempt: int | None = None) -> None:
        pct = 100.0 if (total <= 0 and stage == "done") else (min(100.0, (dl / total) * 100.0) if total > 0 else 0.0)
        if progress_callback is not None:
            progress_callback(stage, dl, total, pct)
        if progress_detail_callback is not None:
            speed_bps, eta_s = _compute_speed_and_eta(dl, total, stage)
            progress_detail_callback(
                DownloadProgress(
                    bytes_downloaded=max(0, int(dl)),
                    total_bytes=max(0, int(total)),
                    percent=pct,
                    speed_bps=speed_bps,
                    eta_seconds=eta_s,
                    attempt=int(attempt if attempt is not None else current_attempt),
                    max_attempts=eff_attempts,
                    stage=stage,
                )
            )

    total_bytes = sum(int(packs_map[pid].get("size") or 0) for pid in missing_packs)
    downloaded_so_far = 0
    _check_cancelled(cancel_event)

    base_url = str(mf.get("release_base_url") or release_download_base_url(mf.get("app_version") or APP_VERSION)).rstrip("/")
    staging_root = Path(tempfile.mkdtemp(prefix=".staging-", dir=lp_dir))
    committed_files: list[Path] = []
    replaced_backups: list[tuple[Path, Path]] = []
    latest_manifest_checked = False
    latest_manifest_cache: dict[str, Any] | None = None

    try:
        staged_packs: list[tuple[str, Path, list[str], str, int]] = []
        last_emit = 0.0
        for pid in missing_packs:
            _check_cancelled(cancel_event)
            pack_meta = packs_map[pid]
            archive_name = str(pack_meta["archive"])
            expected_sha = str(pack_meta.get("sha256") or "").strip().lower()
            expected_pack_size = int(pack_meta.get("size") or 0)
            if not _SHA256_RE.fullmatch(expected_sha):
                raise LanguagePackChecksumError(f"manifest lacks valid SHA-256 for pack {pid!r}")

            tmp_zip = staging_root / f"{pid}.zip.part"
            current_attempt = 1
            if dl_start_mono is None:
                dl_start_mono = float(now_fn())
                last_speed_mono = dl_start_mono
            _emit("downloading", downloaded_so_far, total_bytes, attempt=current_attempt)

            def _stream_local_archive(local_zip: Path) -> tuple[str, int]:
                nonlocal downloaded_so_far, stream_bytes_total, last_emit
                hasher = hashlib.sha256()
                written = 0
                with local_zip.open("rb") as src_h, tmp_zip.open("wb") as dst_h:
                    while True:
                        _check_cancelled(cancel_event)
                        chunk = src_h.read(max(4096, int(chunk_size)))
                        if not chunk:
                            break
                        dst_h.write(chunk)
                        hasher.update(chunk)
                        written += len(chunk)
                        downloaded_so_far += len(chunk)
                        stream_bytes_total += len(chunk)
                        now = float(now_fn())
                        if (now - last_emit) >= 0.05:
                            last_emit = now
                            _emit("downloading", downloaded_so_far, total_bytes, attempt=current_attempt)
                _emit("downloading", downloaded_so_far, total_bytes, attempt=current_attempt)
                return hasher.hexdigest().lower(), written

            if local_archives_dir is not None:
                local_zip = Path(local_archives_dir) / archive_name
                if not local_zip.is_file():
                    raise LanguagePackError(f"local language pack archive missing: {local_zip}")
                actual_sha, zip_bytes = _stream_local_archive(local_zip)
            else:
                explicit_url = pack_meta.get("url")
                pack_url = str(explicit_url or f"{base_url}/{archive_name}")

                def _on_chunk(n: int) -> None:
                    nonlocal downloaded_so_far, stream_bytes_total, last_emit
                    downloaded_so_far += n
                    stream_bytes_total += n
                    now = float(now_fn())
                    if (now - last_emit) >= 0.05:
                        last_emit = now
                        _emit("downloading", downloaded_so_far, total_bytes, attempt=current_attempt)

                def _on_reset(discarded_bytes: int) -> None:
                    nonlocal downloaded_so_far
                    downloaded_so_far = max(0, downloaded_so_far - max(0, int(discarded_bytes)))
                    _emit("downloading", downloaded_so_far, total_bytes, attempt=current_attempt)

                def _on_retry(next_attempt: int, max_att: int, _delay: float) -> None:
                    nonlocal current_attempt
                    current_attempt = next_attempt
                    _emit("retrying", downloaded_so_far, total_bytes, attempt=next_attempt)

                try:
                    actual_sha, zip_bytes = _stream_download_file(
                        pack_url,
                        tmp_zip,
                        timeout=timeout,
                        opener=opener,
                        cancel_event=cancel_event,
                        on_chunk=_on_chunk,
                        on_reset=_on_reset,
                        on_retry=_on_retry,
                        expected_size=expected_pack_size,
                        max_attempts=eff_attempts,
                        retry_delays=retry_delays,
                        sleep_fn=sleep_fn,
                        chunk_size=chunk_size,
                    )
                except LanguagePackCancelledError:
                    raise
                except HTTPError as exc:
                    if int(getattr(exc, "code", 0) or 0) == 404 and not explicit_url:
                        resolved_from_fallback = False
                        latest_base = release_latest_download_base_url()
                        if base_url != latest_base:
                            if not latest_manifest_checked:
                                latest_manifest_checked = True
                                latest_manifest_cache = fetch_remote_manifest(
                                    manifest_url=f"{latest_base}/{MANIFEST_FILENAME}",
                                    timeout=min(float(timeout), 15.0),
                                    opener=opener,
                                    cache_data_dir=data_dir,
                                )
                            latest_pack_meta = (
                                (latest_manifest_cache.get("packs") or {}).get(pid)
                                if isinstance(latest_manifest_cache, Mapping)
                                else None
                            )
                            if isinstance(latest_pack_meta, Mapping):
                                latest_archive = str(latest_pack_meta.get("archive") or "").strip()
                                latest_sha = str(latest_pack_meta.get("sha256") or "").strip().lower()
                                latest_size = int(latest_pack_meta.get("size") or 0)
                                if latest_archive and _SHA256_RE.fullmatch(latest_sha):
                                    latest_url = f"{latest_base}/{latest_archive}"
                                    try:
                                        if tmp_zip.is_file():
                                            tmp_zip.unlink()
                                    except OSError:
                                        pass
                                    try:
                                        actual_sha, zip_bytes = _stream_download_file(
                                            latest_url,
                                            tmp_zip,
                                            timeout=timeout,
                                            opener=opener,
                                            cancel_event=cancel_event,
                                            on_chunk=_on_chunk,
                                            on_reset=_on_reset,
                                            on_retry=_on_retry,
                                            expected_size=latest_size,
                                            max_attempts=eff_attempts,
                                            retry_delays=retry_delays,
                                            sleep_fn=sleep_fn,
                                            chunk_size=chunk_size,
                                        )
                                        expected_sha = latest_sha
                                        pack_meta = latest_pack_meta
                                        archive_name = latest_archive
                                        resolved_from_fallback = True
                                    except LanguagePackCancelledError:
                                        raise
                                    except HTTPError as exc2:
                                        if int(getattr(exc2, "code", 0) or 0) != 404:
                                            raise LanguagePackError(f"failed to download language pack {pid!r}: {exc2}") from exc2
                                    except (URLError, OSError, TimeoutError, http.client.HTTPException) as exc2:
                                        raise LanguagePackError(f"failed to download language pack {pid!r}: {exc2}") from exc2
                        if not resolved_from_fallback:
                            dev_dist = _unfrozen_dev_dist_dir()
                            local_dev_zip = (
                                (dev_dist / archive_name)
                                if (dev_dist is not None and (dev_dist / MANIFEST_FILENAME).is_file())
                                else None
                            )
                            if local_dev_zip is not None and local_dev_zip.is_file():
                                try:
                                    if tmp_zip.is_file():
                                        tmp_zip.unlink()
                                except OSError:
                                    pass
                                actual_sha, zip_bytes = _stream_local_archive(local_dev_zip)
                                resolved_from_fallback = True
                        if not resolved_from_fallback:
                            raise LanguagePackError(f"failed to download language pack {pid!r}: {exc}") from exc
                    else:
                        raise LanguagePackError(f"failed to download language pack {pid!r}: {exc}") from exc
                except (URLError, OSError, TimeoutError, http.client.HTTPException) as exc:
                    raise LanguagePackError(f"failed to download language pack {pid!r}: {exc}") from exc

            _emit("verifying", min(downloaded_so_far, max(downloaded_so_far, total_bytes)), max(downloaded_so_far, total_bytes))
            _check_cancelled(cancel_event)
            if not hmac.compare_digest(actual_sha, expected_sha):
                raise LanguagePackChecksumError(
                    f"SHA-256 verification failed for {archive_name}"
                )

            _emit("extracting", max(downloaded_so_far, total_bytes), max(downloaded_so_far, total_bytes))
            extract_dir = staging_root / f"extract-{pid}"
            rel_files = _extract_pack_zip_safely(
                tmp_zip,
                extract_dir,
                expected_files=pack_meta.get("files") or (),
            )
            staged_packs.append((pid, extract_dir, rel_files, actual_sha, zip_bytes))

        _check_cancelled(cancel_event)
        _emit("installing", max(downloaded_so_far, total_bytes), max(downloaded_so_far, total_bytes))

        backup_dir = staging_root / "rollback-backup"
        for pid, extract_dir, rel_files, _sha, _sz in staged_packs:
            for rel in rel_files:
                src_file = extract_dir / rel
                dst_file = lp_dir / rel
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                if dst_file.is_file():
                    bak = backup_dir / rel
                    bak.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(dst_file, bak)
                    replaced_backups.append((dst_file, bak))
                else:
                    committed_files.append(dst_file)
                os.replace(src_file, dst_file)

        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        inst_packs = dict(state.get("installed_packs") or {})
        staged_by_id = {pid: (rel_files, sha, sz) for pid, _ex, rel_files, sha, sz in staged_packs}
        for pid in req_packs:
            if pid in staged_by_id:
                rel_files, sha, sz = staged_by_id[pid]
                existing_refs = list((inst_packs.get(pid) or {}).get("ref_languages") or [])
                if norm not in existing_refs:
                    existing_refs.append(norm)
                inst_packs[pid] = {
                    "version": str(mf.get("app_version") or APP_VERSION),
                    "sha256": sha,
                    "size": int(sz),
                    "installed_at_utc": stamp,
                    "files": rel_files,
                    "ref_languages": existing_refs,
                }
            elif pid in inst_packs:
                refs = list(inst_packs[pid].get("ref_languages") or [])
                if norm not in refs:
                    refs.append(norm)
                inst_packs[pid]["ref_languages"] = refs

        inst_langs = list(state.get("installed_languages") or [])
        if norm not in inst_langs:
            inst_langs.append(norm)
        pending_mig = [c for c in (state.get("pending_migration_languages") or []) if c != norm]

        new_state = {
            "schema_version": LANG_PACKS_SCHEMA_VERSION,
            "installed_languages": inst_langs,
            "installed_packs": inst_packs,
            "pending_migration_languages": pending_mig,
            "migration_completed_from": state.get("migration_completed_from"),
        }
        save_installed_state(new_state, data_dir=data_dir)
        _clear_runtime_caches()
        _emit("done", max(downloaded_so_far, total_bytes), max(downloaded_so_far, total_bytes))
        return get_language_pack_status(norm, data_dir=data_dir, manifest=mf)
    except Exception:
        for new_file in reversed(committed_files):
            try:
                if new_file.is_file():
                    new_file.unlink()
            except OSError:
                pass
        for dst_file, bak_file in reversed(replaced_backups):
            try:
                if bak_file.is_file():
                    os.replace(bak_file, dst_file)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(staging_root, ignore_errors=True)


def delete_language_pack(
    code: str,
    *,
    data_dir: Path | None = None,
    active_ui_language: str | None = None,
    active_game_language: str | None = None,
    force_switch: bool = False,
    manifest: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Delete an installed language pack with strict reference-counted shared blob cleanup.

    Protects built-in languages (``vi``, ``en``) unconditionally and protects
    the currently active UI or Game language unless ``force_switch=True``.
    """
    norm = normalize_language(code, default="")
    if not norm or norm not in ALL_OFFICIAL_LANGUAGES:
        raise LanguagePackError(f"unsupported language code: {code!r}")
    if norm in BUILTIN_LANGUAGES:
        raise LanguagePackError(f"built-in language {norm!r} cannot be deleted")

    active_ui = normalize_language(active_ui_language, default="") if active_ui_language else ""
    active_game = normalize_game_language(active_game_language, default=GAME_LANGUAGE_AUTO) if active_game_language else GAME_LANGUAGE_AUTO
    is_active = (norm == active_ui) or (active_game != GAME_LANGUAGE_AUTO and norm == active_game)
    if is_active and not force_switch:
        raise LanguagePackActiveError(
            f"language {norm!r} is currently active and cannot be deleted without switching first"
        )

    lp_dir = lang_packs_dir(data_dir, create=False)
    state = load_installed_state(data_dir=data_dir)
    inst_langs = [c for c in (state.get("installed_languages") or []) if c != norm]
    inst_packs = dict(state.get("installed_packs") or {})

    removed_packs: list[str] = []
    retained_shared_packs: list[str] = []
    candidate_remove_files: list[str] = []

    for pid in list(inst_packs.keys()):
        entry = inst_packs[pid]
        refs = [c for c in (entry.get("ref_languages") or []) if c != norm and c in inst_langs]
        if refs:
            entry["ref_languages"] = refs
            if norm in LANGUAGE_PACK_DEPS.get(norm, ()) or pid in LANGUAGE_PACK_DEPS.get(norm, ()):
                retained_shared_packs.append(pid)
        else:
            candidate_remove_files.extend(entry.get("files") or [])
            del inst_packs[pid]
            removed_packs.append(pid)

    still_owned_files: set[str] = set()
    for entry in inst_packs.values():
        for rel in entry.get("files") or ():
            still_owned_files.add(str(rel).replace("\\", "/").lstrip("/"))

    freed_bytes = 0
    deleted_files: list[str] = []
    for rel in dict.fromkeys(str(f).replace("\\", "/").lstrip("/") for f in candidate_remove_files):
        if rel in still_owned_files:
            continue
        try:
            clean = _sanitize_rel_path(rel)
        except LanguagePackUnsafeArchiveError:
            continue
        target = (lp_dir / clean).resolve()
        if not target.is_relative_to(lp_dir.resolve()):
            continue
        if target.is_file():
            try:
                freed_bytes += target.stat().st_size
                target.unlink()
                deleted_files.append(clean)
            except OSError:
                pass

    new_state = {
        "schema_version": LANG_PACKS_SCHEMA_VERSION,
        "installed_languages": inst_langs,
        "installed_packs": inst_packs,
        "pending_migration_languages": [c for c in (state.get("pending_migration_languages") or []) if c != norm],
        "migration_completed_from": state.get("migration_completed_from"),
    }
    if lp_dir.is_dir():
        save_installed_state(new_state, data_dir=data_dir)
    _clear_runtime_caches()
    return {
        "deleted_language": norm,
        "removed_packs": removed_packs,
        "retained_shared_packs": retained_shared_packs,
        "deleted_files": deleted_files,
        "freed_bytes": freed_bytes,
    }


def resolve_installed_locale_path(code: str, *, data_dir: Path | None = None) -> Path | None:
    """Return ``<data_dir>/lang_packs/locales/<code>.json`` if present on disk."""
    norm = normalize_language(code, default="")
    if not norm or norm in BUILTIN_LANGUAGES:
        return None
    lp_dir = lang_packs_dir(data_dir, create=False)
    candidate = lp_dir / "locales" / f"{norm}.json"
    return candidate.resolve() if candidate.is_file() else None


def resolve_installed_ocr_model(
    filename: str,
    expected_sha256: str,
    *,
    data_dir: Path | None = None,
) -> Path | None:
    """Resolve and SHA-256-verify an on-demand OCR ONNX model inside ``<data_dir>/lang_packs/ocr/``."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        return None
    if not _SHA256_RE.fullmatch(str(expected_sha256 or "").strip()):
        return None
    lp_dir = lang_packs_dir(data_dir, create=False)
    ocr_dir = lp_dir / "ocr"
    candidate = (ocr_dir / filename).resolve()
    try:
        if not candidate.is_relative_to(ocr_dir.resolve()) or not candidate.is_file():
            return None
        actual = _sha256_file(candidate)
        if not hmac.compare_digest(actual, expected_sha256.strip().lower()):
            return None
        return candidate
    except OSError:
        return None


def resolve_installed_font_path(
    asset_key: str,
    *,
    data_dir: Path | None = None,
) -> Path | None:
    """Resolve and SHA-256-verify an on-demand SIL OFL 1.1 font in ``<data_dir>/lang_packs/fonts/``."""
    meta = PACK_FONT_METADATA.get(str(asset_key or "").strip())
    if meta is None:
        return None
    lp_dir = lang_packs_dir(data_dir, create=False)
    candidate = (lp_dir / meta["rel_path"]).resolve()
    try:
        if not candidate.is_relative_to(lp_dir.resolve()) or not candidate.is_file():
            return None
        if candidate.name.casefold() in _FORBIDDEN_ARCHIVE_FILES:
            return None
        actual = _sha256_file(candidate)
        if not hmac.compare_digest(actual, str(meta["sha256"]).lower()):
            return None
        return candidate
    except OSError:
        return None


def installed_ocr_recognizers(data_dir: Path | None = None) -> set[str]:
    """Return the set of OCR recognizer keys currently available (built-in ``latin`` + installed packs)."""
    recs: set[str] = {"latin"}
    for code in list_installed_languages(data_dir=data_dir):
        rec = LANGUAGE_OCR_RECOGNIZER.get(code)
        if rec:
            recs.add(rec)
    return recs


def _find_local_file_for_pack_entry(
    rel_dst: str,
    expected_sha: str,
    search_roots: Sequence[Path],
) -> Path | None:
    """Locate a matching v1.0.3 file inside ``search_roots`` and verify its SHA-256 strictly."""
    clean = rel_dst.replace("\\", "/").lstrip("/")
    sub_candidates: list[str] = [clean]
    if clean.startswith("locales/"):
        fname = clean.split("/", 1)[1]
        sub_candidates.extend((
            f"fishing_intelligence/locales/{fname}",
            f"_internal/fishing_intelligence/locales/{fname}",
            f"locales/{fname}",
            f"_internal/locales/{fname}",
        ))
    elif clean.startswith("ocr/"):
        fname = clean.split("/", 1)[1]
        sub_candidates.extend((
            f"models/ocr/{fname}",
            f"_internal/models/ocr/{fname}",
            f"ocr/{fname}",
        ))
    elif clean.startswith("fonts/"):
        fname = clean.split("/", 1)[1]
        sub_candidates.extend((
            f"assets/fonts/{fname}",
            f"_internal/assets/fonts/{fname}",
            f"fonts/{fname}",
        ))

    for root in search_roots:
        if not root or not root.is_dir():
            continue
        for sub in sub_candidates:
            cand = root / sub
            if not cand.is_file():
                continue
            if cand.name.casefold() in _FORBIDDEN_ARCHIVE_FILES:
                continue
            if expected_sha:
                try:
                    if not hmac.compare_digest(_sha256_file(cand), expected_sha.lower()):
                        continue
                except OSError:
                    continue
            return cand.resolve()
    return None


def migrate_from_v103(
    data_dir: Path,
    *,
    old_app_root: Path | None = None,
    app_root: Path | None = None,
    manifest: Mapping[str, Any] | None = None,
) -> MigrationReport:
    """Seamlessly migrate active language pack(s) when upgrading from v1.0.3 (Latin or CJK).

    Behavior:
    1. Inspects ``<data_dir>/overlay-settings.json`` for configured ``language`` /
       ``locale``, explicit ``game_language``, and legacy ``edition``.
    2. For each active non-VI/EN language not yet installed in ``<data_dir>/lang_packs/``:
       - If the required locale/OCR/font files exist locally in ``old_app_root``
         (or ``app_root``) with verified SHA-256 hashes, copies them atomically
         into ``<data_dir>/lang_packs/`` and marks the language installed with
         zero network download required.
       - Otherwise (e.g., when v1.0.3's updater already replaced ``_internal/``
         before launching v1.0.4), records the language in
         ``pending_migration_languages`` so the UI can trigger an automatic
         non-blocking background download while safely falling back to ``en`` /
         ``auto`` until ready.
    """
    base_data = Path(data_dir).expanduser().resolve()
    settings_path = base_data / OVERLAY_SETTINGS_NAME
    if not settings_path.is_file():
        return MigrationReport()

    try:
        raw_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return MigrationReport()
    if not isinstance(raw_settings, dict):
        return MigrationReport()

    prev_edition = str(raw_settings.get("edition") or "").strip().casefold() or None
    ui_lang = normalize_language(
        raw_settings.get("app_language") or raw_settings.get("language") or raw_settings.get("locale"),
        default=DEFAULT_LANGUAGE,
    )
    game_lang = normalize_game_language(
        raw_settings.get("game_language"),
        default=DEFAULT_GAME_LANGUAGE,
    )

    needed: list[str] = []
    for cand in (ui_lang, game_lang):
        if cand != GAME_LANGUAGE_AUTO and cand in DOWNLOADABLE_LANGUAGES and cand not in needed:
            needed.append(cand)

    if not needed:
        return MigrationReport(
            already_ready=tuple(c for c in (ui_lang,) if c in BUILTIN_LANGUAGES),
            previous_edition=prev_edition,
        )

    mf = dict(manifest) if manifest is not None else load_manifest(app_root=app_root, data_dir=base_data)
    state = load_installed_state(data_dir=base_data)
    lp_dir = lang_packs_dir(base_data, create=True)
    packs_map = mf.get("packs") or {}

    search_roots: list[Path] = []
    if old_app_root is not None:
        search_roots.append(Path(old_app_root).resolve())
    if app_root is not None:
        resolved_app = Path(app_root).resolve()
        if resolved_app not in search_roots:
            search_roots.append(resolved_app)
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root:
        bp = Path(bundle_root).resolve()
        if bp not in search_roots:
            search_roots.append(bp)

    migrated_locally: list[str] = []
    pending_download: list[str] = []
    already_ready: list[str] = []
    notes: list[str] = []
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    inst_packs = dict(state.get("installed_packs") or {})
    inst_langs = list(state.get("installed_languages") or [])

    for lang in needed:
        if is_language_installed(lang, data_dir=base_data, manifest=mf):
            already_ready.append(lang)
            continue
        req_packs = tuple((mf.get("languages") or {}).get(lang, {}).get("packs") or LANGUAGE_PACK_DEPS.get(lang, ()))
        pack_plan: list[tuple[str, list[tuple[Path, str]]]] = []
        all_packs_resolvable = True
        for pid in req_packs:
            if _pack_files_present(pid, state, mf, lp_dir):
                pack_plan.append((pid, []))
                continue
            p_meta = packs_map.get(pid) or {}
            p_files = p_meta.get("files") or []
            matched_files: list[tuple[Path, str]] = []
            for fentry in p_files:
                rel_dst = _sanitize_rel_path(str(fentry.get("path") or ""))
                f_sha = str(fentry.get("sha256") or "").strip().lower()
                found = _find_local_file_for_pack_entry(rel_dst, f_sha, search_roots)
                if found is None:
                    all_packs_resolvable = False
                    break
                matched_files.append((found, rel_dst))
            if not all_packs_resolvable:
                break
            pack_plan.append((pid, matched_files))

        if all_packs_resolvable and req_packs:
            for pid, matched_files in pack_plan:
                rel_list: list[str] = []
                total_sz = 0
                for src_file, rel_dst in matched_files:
                    dst_file = lp_dir / rel_dst
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    fd, tmp_name = tempfile.mkstemp(prefix=".mig-", suffix=".tmp", dir=dst_file.parent)
                    os.close(fd)
                    try:
                        shutil.copy2(src_file, tmp_name)
                        os.replace(tmp_name, dst_file)
                    except Exception:
                        try:
                            os.unlink(tmp_name)
                        except OSError:
                            pass
                        raise
                    rel_list.append(rel_dst)
                    total_sz += dst_file.stat().st_size
                if pid not in inst_packs:
                    inst_packs[pid] = {
                        "version": str(mf.get("app_version") or APP_VERSION),
                        "sha256": str((packs_map.get(pid) or {}).get("sha256") or ""),
                        "size": total_sz,
                        "installed_at_utc": stamp,
                        "files": rel_list,
                        "ref_languages": [lang],
                    }
                else:
                    refs = list(inst_packs[pid].get("ref_languages") or [])
                    if lang not in refs:
                        refs.append(lang)
                    inst_packs[pid]["ref_languages"] = refs
            if lang not in inst_langs:
                inst_langs.append(lang)
            migrated_locally.append(lang)
            notes.append(f"Migrated {lang} locally from existing installation")
        else:
            pending_download.append(lang)
            notes.append(f"Queued {lang} for automatic background language pack download")

    existing_pending = [
        c for c in (state.get("pending_migration_languages") or [])
        if c not in inst_langs and c in DOWNLOADABLE_LANGUAGES
    ]
    for lang in pending_download:
        if lang not in existing_pending:
            existing_pending.append(lang)

    if migrated_locally or pending_download or (prev_edition in ("latin", "cjk") and not state.get("migration_completed_from")):
        new_state = {
            "schema_version": LANG_PACKS_SCHEMA_VERSION,
            "installed_languages": inst_langs,
            "installed_packs": inst_packs,
            "pending_migration_languages": existing_pending,
            "migration_completed_from": prev_edition or state.get("migration_completed_from") or "v1.0.3",
        }
        save_installed_state(new_state, data_dir=base_data)
        if migrated_locally:
            _clear_runtime_caches()

    fallback_ui = None
    if ui_lang in pending_download:
        fallback_ui = "en"
    fallback_game = None
    if game_lang != GAME_LANGUAGE_AUTO and game_lang in pending_download:
        fallback_game = GAME_LANGUAGE_AUTO

    return MigrationReport(
        migrated_locally=tuple(migrated_locally),
        pending_download=tuple(pending_download),
        already_ready=tuple(already_ready),
        previous_edition=prev_edition,
        fallback_ui_language=fallback_ui,
        fallback_game_language=fallback_game,
        notes=tuple(notes),
    )


def clear_pending_migration_language(code: str, *, data_dir: Path | None = None) -> None:
    """Remove ``code`` from ``pending_migration_languages`` (e.g., if user dismissed)."""
    norm = normalize_language(code, default="")
    if not norm:
        return
    lp_dir = lang_packs_dir(data_dir, create=False)
    if not (lp_dir / INSTALLED_STATE_FILENAME).is_file():
        return
    state = load_installed_state(data_dir=data_dir)
    remaining = [c for c in (state.get("pending_migration_languages") or []) if c != norm]
    if remaining != list(state.get("pending_migration_languages") or []):
        state["pending_migration_languages"] = remaining
        save_installed_state(state, data_dir=data_dir)


__all__ = [
    "ALL_OFFICIAL_LANGUAGES",
    "BUILTIN_LANGUAGES",
    "DEFAULT_DOWNLOAD_MAX_ATTEMPTS",
    "DEFAULT_RETRY_BACKOFF_SECONDS",
    "DOWNLOADABLE_LANGUAGES",
    "DownloadProgress",
    "INSTALLED_STATE_FILENAME",
    "LANG_PACKS_DIR_NAME",
    "LANG_PACKS_SCHEMA_VERSION",
    "LANGUAGE_FONT_KEY",
    "LANGUAGE_OCR_RECOGNIZER",
    "LANGUAGE_PACK_DEPS",
    "LanguagePackActiveError",
    "LanguagePackCancelledError",
    "LanguagePackChecksumError",
    "LanguagePackError",
    "LanguagePackStatus",
    "LanguagePackUnsafeArchiveError",
    "MANIFEST_FILENAME",
    "MigrationReport",
    "PACK_FONT_METADATA",
    "PACK_SOURCE_SPECS",
    "build_lang_packs_manifest",
    "clear_pending_migration_language",
    "delete_language_pack",
    "fetch_remote_manifest",
    "format_download_progress_meta",
    "format_eta_seconds",
    "format_pack_size",
    "format_speed_bps",
    "get_language_pack_status",
    "install_language_pack",
    "installed_ocr_recognizers",
    "is_builtin_language",
    "is_language_installed",
    "lang_pack_archive_name",
    "lang_packs_dir",
    "list_all_language_statuses",
    "list_installed_languages",
    "load_installed_state",
    "load_manifest",
    "migrate_from_v103",
    "release_download_base_url",
    "release_latest_download_base_url",
    "resolve_installed_font_path",
    "resolve_installed_locale_path",
    "resolve_installed_ocr_model",
    "save_installed_state",
    "total_installed_disk_bytes",
    "validate_lang_pack_url",
    "validate_manifest",
]
