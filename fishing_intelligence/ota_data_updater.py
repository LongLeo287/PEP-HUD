# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Silent background OTA updater for installed language packs and game catalog DB.

Design goals:
- Keep the core PEP-HUD app lean (only ``vi`` and ``en`` bundled offline).
- Silently update ONLY packs the user actually installed (plus optional ``vi``/``en``
  locale overrides when published in a remote OTA manifest) and the read-only
  game catalog database (``<data_dir>/catalog/catalog.sqlite3``).
- Support a lightweight ``data-latest`` GitHub Release tag (404-safe) alongside
  the app's ``latest`` release, using HTTP ETag / ``If-None-Match`` (``304 Not
  Modified``) so repeat checks use near-zero bandwidth.
- Enforce strict OWASP HTTPS host allowlisting, SHA-256 integrity verification,
  ``safe_extract_zip`` path-traversal/zip-bomb guards, SQLite ``PRAGMA quick_check``
  validation, atomic staging + Windows lock-retry swaps, and fail-closed rollback.
- Never show modal dialogs, never block UI, and never emit ``WARNING``/``ERROR``
  noise when offline.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import http.client
import json
import logging
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .app_paths import resolve_data_dir
from .database import (
    BUNDLED_CATALOG,
    OTA_CATALOG_FILENAME,
    OTA_CATALOG_META_FILENAME,
    clear_active_catalog_cache,
    ota_catalog_dir,
    read_ota_catalog_meta,
    resolve_active_catalog_path,
    validate_catalog_sqlite,
)
from .i18n import APP_VERSION, LOCALES_DIR, clear_locale_cache
from .lang_packs import (
    BUILTIN_LANGUAGES,
    LANG_PACKS_SCHEMA_VERSION,
    MANIFEST_FILENAME,
    USER_AGENT,
    LanguagePackError,
    _atomic_write_json,
    _extract_pack_zip_safely,
    _sha256_file,
    _stream_download_file,
    lang_packs_dir,
    load_installed_state,
    release_latest_download_base_url,
    release_ota_data_download_base_url,
    save_installed_state,
    validate_lang_pack_url,
    validate_manifest,
)
from .migrations import CURRENT_SCHEMA_VERSION
from .safe_archive import BACKUP_ALLOWED_EXTENSIONS, SafeArchiveError, safe_extract_zip


_LOG = logging.getLogger(__name__)

OTA_ETAG_CACHE_FILENAME = ".ota_etag_cache.json"
OTA_SYNC_STATE_FILENAME = ".ota_sync_state.json"
OTA_STAGING_DIR_NAME = ".ota_staging"
DEFAULT_OTA_CHECK_INTERVAL_SECONDS = 6 * 3600
DEFAULT_OTA_STARTUP_DELAY_MS = 4000
_CATALOG_MAX_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_OTA_LOCK = threading.Lock()


@dataclass(frozen=True, slots=True)
class OtaSyncResult:
    """Structured result from one silent OTA sync pass."""

    status: str
    updated_packs: tuple[str, ...] = ()
    catalog_updated: bool = False
    catalog_version: str | None = None
    checked_at_utc: str = ""
    manifest_source: str | None = None
    manifest: dict[str, Any] | None = None
    error: str | None = None

    @property
    def any_updated(self) -> bool:
        return bool(self.updated_packs or self.catalog_updated)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_replace_with_retry(src: Path, dst: Path, *, attempts: int = 12, delay_s: float = 0.08) -> None:
    """Atomically replace ``dst`` with ``src``, retrying transient Windows sharing locks."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    last_exc: OSError | None = None
    for attempt in range(max(1, int(attempts))):
        try:
            os.replace(src, dst)
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(delay_s * (attempt + 1))
        except OSError as exc:
            last_exc = exc
            if getattr(exc, "winerror", None) in (5, 32, 33) and attempt + 1 < attempts:
                time.sleep(delay_s * (attempt + 1))
            else:
                raise
    if last_exc is not None:
        raise last_exc


def _cleanup_stale_staging(base_dir: Path) -> None:
    """Best-effort cleanup of leftover ``.ota_staging`` directories."""
    staging = base_dir / OTA_STAGING_DIR_NAME
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)


def _etag_cache_path(data_dir: Path) -> Path:
    return lang_packs_dir(data_dir, create=False) / OTA_ETAG_CACHE_FILENAME


def _sync_state_path(data_dir: Path) -> Path:
    return lang_packs_dir(data_dir, create=False) / OTA_SYNC_STATE_FILENAME


def load_ota_sync_state(data_dir: Path | None = None) -> dict[str, Any]:
    """Load persisted OTA sync summary state safely."""
    base = Path(data_dir).resolve() if data_dir is not None else resolve_data_dir(create=False)
    path = _sync_state_path(base)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _save_ota_sync_state(data_dir: Path, payload: Mapping[str, Any]) -> None:
    try:
        _atomic_write_json(_sync_state_path(data_dir), payload)
    except OSError:
        pass


def _load_etag_cache(data_dir: Path) -> dict[str, Any]:
    path = _etag_cache_path(data_dir)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError, json.JSONDecodeError):
        return {}


def _save_etag_cache(data_dir: Path, cache: Mapping[str, Any]) -> None:
    try:
        _atomic_write_json(_etag_cache_path(data_dir), cache)
    except OSError:
        pass


def _manifest_sort_key(manifest: Mapping[str, Any], source_priority: int) -> tuple[int, str, int]:
    """Compare two manifests by (manifest_revision, generated_at, source_priority)."""
    rev_raw = manifest.get("manifest_revision")
    rev = int(rev_raw) if isinstance(rev_raw, int) and not isinstance(rev_raw, bool) else 0
    gen = str(manifest.get("generated_at") or "").strip()
    return (rev, gen, int(source_priority))


def _default_ota_manifest_sources() -> tuple[tuple[str, str, int], ...]:
    """Return ordered ``(source_label, manifest_url, tie_priority)`` candidates."""
    return (
        ("data-latest", f"{release_ota_data_download_base_url()}/{MANIFEST_FILENAME}", 2),
        ("latest", f"{release_latest_download_base_url()}/{MANIFEST_FILENAME}", 1),
    )


def _base_url_from_manifest_url(manifest_url: str) -> str:
    return manifest_url.rsplit("/", 1)[0]


def fetch_best_ota_manifest(
    *,
    data_dir: Path,
    manifest_urls: Sequence[tuple[str, str]] | None = None,
    timeout: float = 10.0,
    opener: Callable[[Request], Any] | None = None,
    url_validator: Callable[[object], str] = validate_lang_pack_url,
) -> tuple[dict[str, Any] | None, str | None, bool, str | None]:
    """Fetch remote OTA manifest(s) with ETag / ``If-None-Match`` ``304`` caching.

    Returns ``(manifest, source_label, all_not_modified, error_message)``:
    - Checks ``data-latest`` first (404-safe) AND ``latest``, selecting whichever
      valid manifest has the newest ``(manifest_revision, generated_at)`` (preferring
      ``data-latest`` on tie).
    - Sends cached ``If-None-Match`` per URL and handles ``304 Not Modified``
      with zero payload download.
    """
    if manifest_urls is not None:
        sources: list[tuple[str, str, int]] = [
            (str(label), str(url), len(manifest_urls) - idx)
            for idx, (label, url) in enumerate(manifest_urls)
        ]
    else:
        sources = list(_default_ota_manifest_sources())

    etag_cache = _load_etag_cache(data_dir)
    cache_dirty = False
    candidates: list[tuple[tuple[int, str, int], dict[str, Any], str, bool]] = []
    saw_network_error: str | None = None
    saw_304_count = 0
    saw_200_count = 0

    for label, url, priority in sources:
        try:
            validated_url = url_validator(url)
        except LanguagePackError as exc:
            saw_network_error = str(exc)
            _LOG.debug("OTA manifest URL rejected (%s): %s", label, exc)
            continue

        cached_entry = etag_cache.get(validated_url)
        cached_etag = (
            str(cached_entry.get("etag") or "").strip()
            if isinstance(cached_entry, Mapping)
            else ""
        )
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
        if cached_etag:
            headers["If-None-Match"] = cached_etag

        req = Request(validated_url, headers=headers)
        try:
            cm = opener(req) if opener is not None else urlopen(req, timeout=timeout)
            with cm as resp:
                status_code = int(getattr(resp, "status", None) or getattr(resp, "code", 200) or 200)
                if status_code == 304:
                    saw_304_count += 1
                    cached_manifest = (
                        cached_entry.get("manifest")
                        if isinstance(cached_entry, Mapping)
                        else None
                    )
                    if isinstance(cached_manifest, Mapping):
                        try:
                            valid_cached = validate_manifest(cached_manifest)
                            valid_cached["release_base_url"] = _base_url_from_manifest_url(validated_url)
                            candidates.append((_manifest_sort_key(valid_cached, priority), valid_cached, label, True))
                        except ValueError:
                            pass
                    continue
                raw_bytes = bytes(resp.read())
                resp_headers = getattr(resp, "headers", None)
                new_etag = ""
                if resp_headers is not None:
                    new_etag = str(resp_headers.get("ETag") or resp_headers.get("etag") or "").strip()
            parsed = json.loads(raw_bytes.decode("utf-8"))
            valid = validate_manifest(parsed)
            valid["release_base_url"] = _base_url_from_manifest_url(validated_url)
            saw_200_count += 1
            if new_etag:
                etag_cache[validated_url] = {
                    "etag": new_etag,
                    "manifest": valid,
                    "cached_at_utc": _utc_now_iso(),
                }
                cache_dirty = True
            candidates.append((_manifest_sort_key(valid, priority), valid, label, False))
        except HTTPError as exc:
            code = int(getattr(exc, "code", 0) or 0)
            if code == 304:
                saw_304_count += 1
                cached_manifest = (
                    cached_entry.get("manifest")
                    if isinstance(cached_entry, Mapping)
                    else None
                )
                if isinstance(cached_manifest, Mapping):
                    try:
                        valid_cached = validate_manifest(cached_manifest)
                        valid_cached["release_base_url"] = _base_url_from_manifest_url(validated_url)
                        candidates.append((_manifest_sort_key(valid_cached, priority), valid_cached, label, True))
                    except ValueError:
                        pass
                continue
            if code == 404:
                _LOG.debug("OTA manifest endpoint returned 404 (%s): %s", label, validated_url)
                continue
            saw_network_error = f"HTTP {code}"
            _LOG.debug("OTA manifest fetch HTTP %d (%s)", code, label)
        except (URLError, OSError, TimeoutError, http.client.HTTPException, ValueError, json.JSONDecodeError) as exc:
            saw_network_error = str(exc)
            _LOG.debug("OTA manifest fetch skipped (%s): %s", label, exc)

    if cache_dirty:
        _save_etag_cache(data_dir, etag_cache)

    if not candidates:
        if saw_304_count > 0 and saw_200_count == 0:
            return None, None, True, None
        return None, None, False, saw_network_error

    candidates.sort(key=lambda item: item[0], reverse=True)
    _best_key, best_manifest, best_label, best_was_304 = candidates[0]
    all_not_modified = best_was_304 and saw_200_count == 0 and saw_304_count > 0
    return best_manifest, best_label, all_not_modified, None


def _resolve_archive_url(
    base_url: str,
    entry: Mapping[str, Any],
    *,
    url_validator: Callable[[object], str],
) -> str:
    explicit = str(entry.get("url") or "").strip()
    archive = str(entry.get("archive") or "").strip()
    candidate = explicit if explicit else f"{base_url.rstrip('/')}/{archive}"
    return url_validator(candidate)


def _download_and_verify_zip(
    url: str,
    dest_zip: Path,
    *,
    expected_sha256: str,
    expected_size: int = 0,
    timeout: float = 20.0,
    opener: Callable[[Request], Any] | None = None,
    url_validator: Callable[[object], str] = validate_lang_pack_url,
) -> tuple[str, int]:
    """Stream-download a ZIP archive and strictly verify its SHA-256 digest."""
    validated_url = url_validator(url)
    clean_expected = str(expected_sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(clean_expected):
        raise LanguagePackError(f"missing or invalid expected sha256 for {dest_zip.name}")

    if validated_url.lower().startswith("https://"):
        actual_sha, size_bytes = _stream_download_file(
            validated_url,
            dest_zip,
            timeout=timeout,
            opener=opener,
            cancel_event=None,
            on_chunk=None,
            expected_size=max(0, int(expected_size or 0)),
            max_attempts=2,
            retry_delays=(0.5,),
        )
    else:
        req = Request(validated_url, headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"})
        dest_zip.parent.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        written = 0
        cm = opener(req) if opener is not None else urlopen(req, timeout=timeout)
        with cm as resp, dest_zip.open("wb") as handle:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                handle.write(chunk)
                hasher.update(chunk)
                written += len(chunk)
        actual_sha = hasher.hexdigest().lower()
        size_bytes = written

    if not hmac.compare_digest(actual_sha.lower(), clean_expected):
        try:
            dest_zip.unlink()
        except OSError:
            pass
        raise LanguagePackError(
            f"SHA-256 mismatch for {dest_zip.name}: expected {clean_expected[:12]}, got {actual_sha[:12]}"
        )
    return actual_sha.lower(), int(size_bytes)


def _current_active_catalog_hashes(data_dir: Path) -> tuple[str, str]:
    """Return ``(active_db_sha256, active_archive_sha256)`` for the currently active catalog."""
    active_path = resolve_active_catalog_path(data_dir)
    if active_path != BUNDLED_CATALOG:
        meta = read_ota_catalog_meta(data_dir) or {}
        db_sha = str(meta.get("db_sha256") or meta.get("sha256") or "").strip().lower()
        arc_sha = str(meta.get("archive_sha256") or "").strip().lower()
        if _SHA256_RE.fullmatch(db_sha):
            return db_sha, arc_sha
    if BUNDLED_CATALOG.is_file():
        return _sha256_file(BUNDLED_CATALOG), ""
    return "", ""


def _builtin_locale_needs_ota(code: str, pack_meta: Mapping[str, Any], data_dir: Path) -> bool:
    """Return True if an optional remote ``vi``/``en`` override pack differs from active locale file."""
    files = pack_meta.get("files") or ()
    target_sha = ""
    for fentry in files:
        if isinstance(fentry, Mapping) and str(fentry.get("path") or "").endswith(f"locales/{code}.json"):
            target_sha = str(fentry.get("sha256") or "").strip().lower()
            break
    if not _SHA256_RE.fullmatch(target_sha):
        return False
    override_file = lang_packs_dir(data_dir, create=False) / "locales" / f"{code}.json"
    if override_file.is_file():
        return not hmac.compare_digest(_sha256_file(override_file), target_sha)
    bundled_file = LOCALES_DIR / f"{code}.json"
    if bundled_file.is_file():
        return not hmac.compare_digest(_sha256_file(bundled_file), target_sha)
    return True


def _apply_pack_ota_update(
    pack_id: str,
    pack_meta: Mapping[str, Any],
    *,
    base_url: str,
    data_dir: Path,
    manifest_version: str,
    staging_root: Path,
    timeout: float,
    opener: Callable[[Request], Any] | None,
    url_validator: Callable[[object], str],
) -> tuple[list[str], str, int]:
    """Download, verify, extract, and atomically swap one language pack."""
    archive_name = str(pack_meta.get("archive") or "").strip()
    expected_sha = str(pack_meta.get("sha256") or "").strip().lower()
    expected_size = int(pack_meta.get("size") or 0)
    if not archive_name or not _SHA256_RE.fullmatch(expected_sha):
        raise LanguagePackError(f"pack {pack_id!r} missing archive or sha256")

    url = _resolve_archive_url(base_url, pack_meta, url_validator=url_validator)
    tmp_zip = staging_root / f"{pack_id}.zip"
    actual_sha, zip_bytes = _download_and_verify_zip(
        url,
        tmp_zip,
        expected_sha256=expected_sha,
        expected_size=expected_size,
        timeout=timeout,
        opener=opener,
        url_validator=url_validator,
    )
    extract_dir = staging_root / f"extract-{pack_id}"
    rel_files = _extract_pack_zip_safely(
        tmp_zip,
        extract_dir,
        expected_files=pack_meta.get("files") or (),
    )

    lp_dir = lang_packs_dir(data_dir, create=True)
    backup_dir = staging_root / f"rollback-{pack_id}"
    replaced_backups: list[tuple[Path, Path]] = []
    newly_created: list[Path] = []
    try:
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
                newly_created.append(dst_file)
            _atomic_replace_with_retry(src_file, dst_file)
        return rel_files, actual_sha, zip_bytes
    except Exception:
        for dst_file, bak in replaced_backups:
            try:
                shutil.copy2(bak, dst_file)
            except OSError:
                pass
        for created in newly_created:
            try:
                if created.is_file():
                    created.unlink()
            except OSError:
                pass
        raise


def _apply_catalog_ota_update(
    catalog_meta: Mapping[str, Any],
    *,
    base_url: str,
    data_dir: Path,
    staging_root: Path,
    timeout: float,
    opener: Callable[[Request], Any] | None,
    url_validator: Callable[[object], str],
) -> tuple[bool, str | None]:
    """Download, verify, SQLite-check, and atomically swap ``<data_dir>/catalog/catalog.sqlite3``."""
    remote_schema = int(catalog_meta.get("schema_version") or 1)
    if remote_schema < 1 or remote_schema > CURRENT_SCHEMA_VERSION:
        _LOG.debug(
            "Skipping OTA catalog update: schema_version=%s incompatible with app max=%s",
            remote_schema,
            CURRENT_SCHEMA_VERSION,
        )
        return False, None

    remote_archive_sha = str(catalog_meta.get("sha256") or "").strip().lower()
    remote_db_sha = str(catalog_meta.get("db_sha256") or "").strip().lower()
    if not _SHA256_RE.fullmatch(remote_archive_sha):
        return False, None

    active_db_sha, active_arc_sha = _current_active_catalog_hashes(data_dir)
    if remote_db_sha and active_db_sha and hmac.compare_digest(remote_db_sha, active_db_sha):
        return False, None
    if not remote_db_sha and active_arc_sha and hmac.compare_digest(remote_archive_sha, active_arc_sha):
        return False, None

    url = _resolve_archive_url(base_url, catalog_meta, url_validator=url_validator)
    tmp_zip = staging_root / "catalog.zip"
    actual_arc_sha, _zip_bytes = _download_and_verify_zip(
        url,
        tmp_zip,
        expected_sha256=remote_archive_sha,
        expected_size=int(catalog_meta.get("size_bytes") or catalog_meta.get("size") or 0),
        timeout=timeout,
        opener=opener,
        url_validator=url_validator,
    )

    extract_dir = staging_root / "extract-catalog"
    try:
        extracted = safe_extract_zip(
            tmp_zip,
            extract_dir,
            allowed_extensions=BACKUP_ALLOWED_EXTENSIONS,
            max_files=8,
            max_total_bytes=_CATALOG_MAX_UNCOMPRESSED_BYTES,
        )
    except SafeArchiveError as exc:
        raise LanguagePackError(f"unsafe catalog archive rejected: {exc}") from exc

    extracted_db = extract_dir / OTA_CATALOG_FILENAME
    if not extracted_db.is_file():
        found_dbs = [p for p in extracted if p.name == OTA_CATALOG_FILENAME]
        if len(found_dbs) != 1:
            raise LanguagePackError("catalog archive missing catalog.sqlite3")
        extracted_db = found_dbs[0]

    actual_db_sha = _sha256_file(extracted_db)
    if remote_db_sha and not hmac.compare_digest(actual_db_sha, remote_db_sha):
        raise LanguagePackError("extracted catalog.sqlite3 SHA-256 mismatch")

    stats = validate_catalog_sqlite(
        extracted_db,
        min_entities=1,
        max_schema_version=CURRENT_SCHEMA_VERSION,
    )

    cat_dir = ota_catalog_dir(data_dir, create=True)
    dst_db = cat_dir / OTA_CATALOG_FILENAME
    dst_meta = cat_dir / OTA_CATALOG_META_FILENAME
    cat_version = str(catalog_meta.get("catalog_version") or APP_VERSION).strip()
    meta_payload = {
        "catalog_version": cat_version,
        "schema_version": int(stats["schema_version"]),
        "entity_count": int(stats["entity_count"]),
        "i18n_count": int(stats["i18n_count"]),
        "sha256": actual_db_sha,
        "db_sha256": actual_db_sha,
        "archive_sha256": actual_arc_sha,
        "size_bytes": int(extracted_db.stat().st_size),
        "updated_at_utc": _utc_now_iso(),
    }

    backup_db = staging_root / "catalog.sqlite3.bak"
    had_existing = dst_db.is_file()
    if had_existing:
        shutil.copy2(dst_db, backup_db)
    try:
        _atomic_replace_with_retry(extracted_db, dst_db)
        _atomic_write_json(dst_meta, meta_payload)
        clear_active_catalog_cache()
        return True, cat_version
    except Exception:
        if had_existing and backup_db.is_file():
            try:
                shutil.copy2(backup_db, dst_db)
            except OSError:
                pass
        raise


def run_silent_ota_sync(
    *,
    data_dir: Path | None = None,
    auto_update_enabled: bool = True,
    manual: bool = False,
    manifest_urls: Sequence[tuple[str, str]] | None = None,
    timeout: float = 10.0,
    opener: Callable[[Request], Any] | None = None,
    url_validator: Callable[[object], str] = validate_lang_pack_url,
) -> OtaSyncResult:
    """Run one silent, fail-closed OTA sync for installed language packs and game catalog DB.

    Never raises network/IO/validation errors to callers; returns a structured
    :class:`OtaSyncResult` and logs offline/transient issues at ``DEBUG``/``INFO`` only.
    """
    checked_at = _utc_now_iso()
    if not auto_update_enabled and not manual:
        return OtaSyncResult(status="disabled", checked_at_utc=checked_at)

    base_dir = Path(data_dir).expanduser().resolve() if data_dir is not None else resolve_data_dir(create=True)
    lp_dir = lang_packs_dir(base_dir, create=True)

    with _OTA_LOCK:
        _cleanup_stale_staging(lp_dir)
        manifest, source_label, all_not_modified, fetch_err = fetch_best_ota_manifest(
            data_dir=base_dir,
            manifest_urls=manifest_urls,
            timeout=timeout,
            opener=opener,
            url_validator=url_validator,
        )
        if manifest is None:
            if all_not_modified:
                res = OtaSyncResult(status="not_modified", checked_at_utc=checked_at, manifest_source=source_label)
                _save_ota_sync_state(base_dir, {
                    "status": res.status,
                    "checked_at_utc": checked_at,
                    "updated_packs": [],
                    "catalog_updated": False,
                })
                return res
            res = OtaSyncResult(
                status="offline",
                checked_at_utc=checked_at,
                error=fetch_err or "offline",
            )
            _LOG.debug("Silent OTA sync skipped (offline/unreachable): %s", res.error)
            return res

        try:
            _atomic_write_json(lp_dir / MANIFEST_FILENAME, manifest)
        except OSError:
            pass

        remote_packs = manifest.get("packs") if isinstance(manifest.get("packs"), Mapping) else {}
        base_url = str(manifest.get("release_base_url") or release_latest_download_base_url()).strip()
        manifest_ver = str(manifest.get("app_version") or APP_VERSION).strip()

        state = load_installed_state(base_dir)
        inst_packs = dict(state.get("installed_packs") or {})
        inst_langs = list(state.get("installed_languages") or [])

        packs_to_update: list[str] = []
        for pid, installed_meta in sorted(inst_packs.items()):
            remote_meta = remote_packs.get(pid)
            if not isinstance(remote_meta, Mapping):
                continue
            remote_sha = str(remote_meta.get("sha256") or "").strip().lower()
            local_sha = str((installed_meta or {}).get("sha256") or "").strip().lower()
            if not _SHA256_RE.fullmatch(remote_sha):
                continue
            if not hmac.compare_digest(remote_sha, local_sha):
                packs_to_update.append(pid)

        for builtin_code in BUILTIN_LANGUAGES:
            if builtin_code in packs_to_update or builtin_code in inst_packs:
                continue
            remote_meta = remote_packs.get(builtin_code)
            if isinstance(remote_meta, Mapping) and _builtin_locale_needs_ota(builtin_code, remote_meta, base_dir):
                packs_to_update.append(builtin_code)

        remote_catalog = manifest.get("catalog") if isinstance(manifest.get("catalog"), Mapping) else None
        updated_packs: list[str] = []
        catalog_updated = False
        catalog_version: str | None = None
        last_error: str | None = None

        staging_parent = lp_dir / OTA_STAGING_DIR_NAME
        staging_parent.mkdir(parents=True, exist_ok=True)
        staging_root = Path(tempfile.mkdtemp(prefix="sync-", dir=staging_parent))
        try:
            for pid in packs_to_update:
                remote_meta = remote_packs.get(pid)
                if not isinstance(remote_meta, Mapping):
                    continue
                try:
                    rel_files, new_sha, new_size = _apply_pack_ota_update(
                        pid,
                        remote_meta,
                        base_url=base_url,
                        data_dir=base_dir,
                        manifest_version=manifest_ver,
                        staging_root=staging_root,
                        timeout=timeout,
                        opener=opener,
                        url_validator=url_validator,
                    )
                    prev_entry = inst_packs.get(pid) if isinstance(inst_packs.get(pid), Mapping) else {}
                    refs = list(prev_entry.get("ref_languages") or [])
                    if pid in BUILTIN_LANGUAGES and pid not in refs:
                        refs.append(pid)
                    inst_packs[pid] = {
                        "version": manifest_ver,
                        "sha256": new_sha,
                        "size": int(new_size),
                        "installed_at_utc": _utc_now_iso(),
                        "files": rel_files,
                        "ref_languages": refs,
                    }
                    updated_packs.append(pid)
                except Exception as exc:
                    last_error = str(exc)
                    _LOG.info("Silent OTA skipped pack %s: %s", pid, exc)

            if updated_packs:
                new_state = {
                    "schema_version": LANG_PACKS_SCHEMA_VERSION,
                    "installed_languages": inst_langs,
                    "installed_packs": inst_packs,
                    "pending_migration_languages": list(state.get("pending_migration_languages") or []),
                }
                save_installed_state(new_state, data_dir=base_dir)
                clear_locale_cache()
                try:
                    from .hud_render import clear_font_caches

                    clear_font_caches()
                except Exception:
                    pass

            if remote_catalog is not None:
                try:
                    catalog_updated, catalog_version = _apply_catalog_ota_update(
                        remote_catalog,
                        base_url=base_url,
                        data_dir=base_dir,
                        staging_root=staging_root,
                        timeout=timeout,
                        opener=opener,
                        url_validator=url_validator,
                    )
                except Exception as exc:
                    last_error = str(exc)
                    _LOG.info("Silent OTA skipped catalog update: %s", exc)
        finally:
            shutil.rmtree(staging_root, ignore_errors=True)
            _cleanup_stale_staging(lp_dir)

        if updated_packs or catalog_updated:
            final_status = "updated"
        elif last_error:
            final_status = "error"
        elif all_not_modified:
            final_status = "not_modified"
        else:
            final_status = "up_to_date"

        result = OtaSyncResult(
            status=final_status,
            updated_packs=tuple(updated_packs),
            catalog_updated=catalog_updated,
            catalog_version=catalog_version,
            checked_at_utc=checked_at,
            manifest_source=source_label,
            manifest=manifest,
            error=last_error,
        )
        _save_ota_sync_state(base_dir, {
            "status": result.status,
            "checked_at_utc": checked_at,
            "manifest_source": source_label,
            "updated_packs": list(updated_packs),
            "catalog_updated": catalog_updated,
            "catalog_version": catalog_version,
        })
        return result


__all__ = [
    "DEFAULT_OTA_CHECK_INTERVAL_SECONDS",
    "DEFAULT_OTA_STARTUP_DELAY_MS",
    "OTA_ETAG_CACHE_FILENAME",
    "OTA_SYNC_STATE_FILENAME",
    "OtaSyncResult",
    "fetch_best_ota_manifest",
    "load_ota_sync_state",
    "run_silent_ota_sync",
]
