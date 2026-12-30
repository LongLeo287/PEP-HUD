# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""SemVer 2.0.0 GitHub Releases auto-updater for portable PEP HUD builds.

Safety & integrity invariants:
- 100% read-only HTTPS GET against ``https://api.github.com/repos/LongLeo287/PEP-HUD/releases/latest``
  with ``User-Agent: PEP-HUD/1.0.0``.
- Fail-closed on network errors, timeouts, malformed JSON, missing edition
  asset, missing ``SHA256SUMS.txt``, or SHA-256 mismatch — never crashes startup
  and never applies an unverified archive.
- Strict SemVer 2.0.0 (``MAJOR.MINOR.PATCH``) ordering.
- Matches the exact edition asset (``*-win64-latin-portable.zip`` vs
  ``*-win64-cjk-portable.zip``).
- Detached update application replaces ONLY application files/binaries and
  strictly preserves portable ``./data/`` and ``pep-hud-bootstrap.json``
  untouched.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import total_ordering
import hashlib
import hmac
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen
import zipfile

from .app_paths import BOOTSTRAP_CONFIG_NAME, PORTABLE_DATA_DIR_NAME
from .i18n import APP_VERSION, DEFAULT_EDITION, normalize_edition


GITHUB_OWNER = "LongLeo287"
GITHUB_REPO = "PEP-HUD"
GITHUB_LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
GITHUB_RELEASE_BY_TAG_API_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/tags/{{tag}}"
GITHUB_RELEASES_LATEST_WEB_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
STARTUP_UPDATE_CHECK_DELAY_MS = 4000
PERIODIC_UPDATE_CHECK_INTERVAL_S = 2 * 60 * 60
PERIODIC_UPDATE_CHECK_JITTER_MAX_S = 15 * 60
TRAY_RESTORE_UPDATE_CHECK_COOLDOWN_S = 30 * 60
ALLOWED_DOWNLOAD_URL_PREFIXES: tuple[str, ...] = (
    f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/",
    "https://objects.githubusercontent.com/",
)
USER_AGENT = f"PEP-HUD/{APP_VERSION}"
CHECKSUM_ASSET_NAME = "SHA256SUMS.txt"

UNIFIED_ASSET_SUFFIX = "-win64-portable.zip"
EDITION_ASSET_SUFFIXES: Mapping[str, str] = {
    "latin": "-win64-latin-portable.zip",
    "cjk": "-win64-cjk-portable.zip",
}

PRESERVED_ROOT_ENTRIES: frozenset[str] = frozenset({
    PORTABLE_DATA_DIR_NAME.casefold(),
    BOOTSTRAP_CONFIG_NAME.casefold(),
})

_SEMVER_RE = re.compile(
    r"^v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
_SHA256_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+[* ]?(.+?)\s*$")


class UpdaterError(RuntimeError):
    """Base error for updater operations."""


class ChecksumMismatchError(UpdaterError):
    """Raised when SHA-256 verification fails (fail-closed)."""


class UnsafeArchiveError(UpdaterError):
    """Raised when a downloaded ZIP attempts path traversal, symlink, or zip-bomb abuse."""


class UntrustedDownloadUrlError(UpdaterError):
    """Raised when a release or checksum download URL violates the HTTPS allowlist."""


class DowngradeRejectedError(UpdaterError):
    """Raised when an auto-update target version is not strictly newer than current."""


class UpdateCancelledError(UpdaterError):
    """Raised when an in-progress update download or extraction is cancelled."""


def validate_download_url(url: object) -> str:
    """Enforce OWASP ASVS V15.3.2 strict HTTPS allowlist for release & checksum URLs."""
    if not isinstance(url, str):
        raise UntrustedDownloadUrlError(f"invalid download URL type: {url!r}")
    clean = url.strip()
    parsed = urlsplit(clean)
    if parsed.scheme.lower() != "https":
        raise UntrustedDownloadUrlError(f"refusing non-HTTPS download URL: {clean!r}")
    if parsed.username is not None or parsed.password is not None:
        raise UntrustedDownloadUrlError(f"refusing URL with embedded credentials: {clean!r}")
    host = (parsed.hostname or "").lower()
    if parsed.port not in (None, 443):
        raise UntrustedDownloadUrlError(f"refusing non-standard HTTPS port in download URL: {clean!r}")
    path = parsed.path or ""
    if ".." in path.split("/") or "\\" in path:
        raise UntrustedDownloadUrlError(f"refusing path traversal in download URL: {clean!r}")
    expected_gh_prefix = f"/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/"
    if host == "github.com":
        if not path.startswith(expected_gh_prefix) or len(path) <= len(expected_gh_prefix):
            raise UntrustedDownloadUrlError(
                f"GitHub download URL outside allowed repository releases path: {clean!r}"
            )
        return clean
    if host == "objects.githubusercontent.com":
        if not path or path == "/":
            raise UntrustedDownloadUrlError(f"empty path on objects.githubusercontent.com: {clean!r}")
        return clean
    raise UntrustedDownloadUrlError(f"untrusted download host {host!r} in URL: {clean!r}")


def _is_allowed_download_url(url: object) -> bool:
    try:
        validate_download_url(url)
        return True
    except UntrustedDownloadUrlError:
        return False


def enforce_no_downgrade(
    current_version: str,
    candidate_version: str,
    *,
    allow_downgrade: bool = False,
) -> None:
    """Reject installing any candidate version ``<= current_version`` unless explicitly forced."""
    if allow_downgrade:
        return
    try:
        newer = is_newer_version(current_version, candidate_version)
    except ValueError as exc:
        raise DowngradeRejectedError(
            f"invalid SemVer during anti-downgrade check ({current_version!r} -> {candidate_version!r}): {exc}"
        ) from exc
    if not newer:
        raise DowngradeRejectedError(
            f"refusing update downgrade or same-version reinstall: {candidate_version} <= {current_version}"
        )


@dataclass(frozen=True, slots=True)
class UpdateProgress:
    """Structured live telemetry emitted during update download, SHA-256 verification, and staging."""

    downloaded_bytes: int
    total_bytes: int
    speed_bps: float
    eta_seconds: float | None
    stage: str


@dataclass(frozen=True, slots=True)
class StagedUpdate:
    """Metadata for a verified, extracted update ready to install on user confirmation."""

    version: str
    asset_name: str
    sha256: str
    work_dir: Path
    content_root: Path
    helper_script: Path
    app_root: Path
    relaunch_exe: Path | None = None
    log_file: Path | None = None


@total_ordering
@dataclass(frozen=True, slots=True)
class SemVer:
    """Strict SemVer 2.0.0 version value."""

    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()

    @classmethod
    def parse(cls, value: str) -> "SemVer":
        if not isinstance(value, str):
            raise ValueError(f"invalid SemVer value: {value!r}")
        match = _SEMVER_RE.fullmatch(value.strip())
        if match is None:
            raise ValueError(f"invalid SemVer 2.0.0 version: {value!r}")
        pre_raw = match.group(4)
        prerelease = tuple(pre_raw.split(".")) if pre_raw else ()
        return cls(int(match.group(1)), int(match.group(2)), int(match.group(3)), prerelease)

    @property
    def core(self) -> tuple[int, int, int]:
        return (self.major, self.minor, self.patch)

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return f"{base}-{'.'.join(self.prerelease)}" if self.prerelease else base

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        return self.core == other.core and self.prerelease == other.prerelease

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, SemVer):
            return NotImplemented
        if self.core != other.core:
            return self.core < other.core
        if not self.prerelease and not other.prerelease:
            return False
        if not self.prerelease:
            return False
        if not other.prerelease:
            return True
        for left, right in zip(self.prerelease, other.prerelease):
            if left == right:
                continue
            left_num, right_num = left.isdigit(), right.isdigit()
            if left_num and right_num:
                return int(left) < int(right)
            if left_num != right_num:
                return left_num
            return left < right
        return len(self.prerelease) < len(other.prerelease)


def compare_semver(left: str, right: str) -> int:
    """Compare two SemVer 2.0.0 strings; returns ``-1``, ``0``, or ``1``."""
    a, b = SemVer.parse(left), SemVer.parse(right)
    if a < b:
        return -1
    if a > b:
        return 1
    return 0


def is_newer_version(current_version: str, candidate_version: str) -> bool:
    """Return True iff ``candidate_version`` is strictly newer than ``current_version``."""
    return compare_semver(current_version, candidate_version) < 0


@dataclass(frozen=True, slots=True)
class ReleaseAsset:
    """Metadata for a single GitHub Release downloadable asset."""

    name: str
    download_url: str
    size: int = 0


@dataclass(frozen=True, slots=True)
class UpdateCheckResult:
    """Structured result of checking GitHub Releases (never raises on network failure)."""

    status: str
    current_version: str
    edition: str
    update_available: bool = False
    latest_version: str | None = None
    release_url: str | None = None
    release_notes: str | None = None
    asset: ReleaseAsset | None = None
    checksum_asset: ReleaseAsset | None = None
    error: str | None = None


def match_edition_asset(assets: Sequence[Mapping[str, Any]], edition: str = DEFAULT_EDITION) -> ReleaseAsset | None:
    """Find the portable ZIP asset matching ``edition`` (``unified``, ``latin``, or ``cjk``).

    - ``unified`` (v1.0.4+): matches ``*-win64-portable.zip`` directly.
    - Legacy ``latin`` / ``cjk``: matches edition-specific archive first, then
      falls back cleanly to ``*-win64-portable.zip``.
    Strictly excludes add-on language packs (``pep-hud-lang*``),
    ``lang-packs-manifest.json``, and ``SHA256SUMS.txt``.
    """
    norm_edition = normalize_edition(edition, default=DEFAULT_EDITION)
    if norm_edition == "unified":
        suffixes: tuple[str, ...] = (UNIFIED_ASSET_SUFFIX,)
    else:
        suffixes = (EDITION_ASSET_SUFFIXES[norm_edition], UNIFIED_ASSET_SUFFIX)
    for suffix in suffixes:
        for item in assets:
            if not isinstance(item, Mapping):
                continue
            name = str(item.get("name") or "").strip()
            url = str(item.get("browser_download_url") or "").strip()
            lower_name = name.casefold()
            if (
                not lower_name
                or lower_name == CHECKSUM_ASSET_NAME.casefold()
                or lower_name == "lang-packs-manifest.json"
                or lower_name.startswith("pep-hud-lang-")
                or lower_name.startswith("pep-hud-langpack-")
            ):
                continue
            if suffix == UNIFIED_ASSET_SUFFIX and (
                lower_name.endswith("-win64-latin-portable.zip")
                or lower_name.endswith("-win64-cjk-portable.zip")
            ):
                continue
            if lower_name.endswith(suffix) and _is_allowed_download_url(url):
                return ReleaseAsset(name=name, download_url=url, size=int(item.get("size") or 0))
    return None


def find_checksum_asset(assets: Sequence[Mapping[str, Any]]) -> ReleaseAsset | None:
    """Find the ``SHA256SUMS.txt`` asset in the release."""
    for item in assets:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("browser_download_url") or "").strip()
        if name.casefold() == CHECKSUM_ASSET_NAME.casefold() and _is_allowed_download_url(url):
            return ReleaseAsset(name=name, download_url=url, size=int(item.get("size") or 0))
    return None


def parse_sha256sums(text: str) -> dict[str, str]:
    """Parse standard ``sha256sum`` output into ``{filename: lowercase_hex}``."""
    mapping: dict[str, str] = {}
    if not isinstance(text, str):
        return mapping
    for line in text.splitlines():
        match = _SHA256_LINE_RE.match(line)
        if match is None:
            continue
        digest = match.group(1).lower()
        filename = Path(match.group(2).strip()).name
        if filename:
            mapping[filename] = digest
    return mapping


def sha256_file(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of a file."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def verify_file_sha256(path: Path, expected_hex: str) -> bool:
    """Verify a file's SHA-256 against ``expected_hex`` using constant-time comparison."""
    if not isinstance(expected_hex, str) or re.fullmatch(r"[0-9a-fA-F]{64}", expected_hex.strip()) is None:
        return False
    target = Path(path)
    if not target.is_file():
        return False
    actual = sha256_file(target)
    return hmac.compare_digest(actual, expected_hex.strip().lower())


def _default_opener(request: Request, timeout: float):
    return urlopen(request, timeout=timeout)


GITHUB_RELEASES_LIST_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases?per_page=5"
UPDATE_CHECK_CACHE_FILENAME = "update-check-cache.json"
DEFAULT_UPDATE_CHECK_CACHE_TTL_S = 900.0


def _load_update_check_cache(cache_path: Path | None) -> dict[str, Any]:
    if cache_path is None:
        return {}
    try:
        p = Path(cache_path)
        if not p.is_file() or p.is_symlink():
            return {}
        raw = json.loads(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _save_update_check_cache(cache_path: Path | None, entry: Mapping[str, Any]) -> None:
    if cache_path is None:
        return
    try:
        p = Path(cache_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(dict(entry), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        pass


def _http_get_bytes_with_headers(
    url: str,
    *,
    accept: str = "application/octet-stream",
    timeout: float = 15.0,
    opener: Callable[[Request], Any] | None = None,
    extra_headers: Mapping[str, str] | None = None,
) -> tuple[int, bytes, Mapping[str, str]]:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise UpdaterError(f"refusing non-HTTPS URL: {url!r}")
    hdrs = {"User-Agent": USER_AGENT, "Accept": accept}
    if extra_headers:
        for k, v in extra_headers.items():
            if v:
                hdrs[str(k)] = str(v)
    req = Request(url, headers=hdrs)
    try:
        cm = opener(req) if opener is not None else _default_opener(req, timeout)
        with cm as resp:
            status = int(getattr(resp, "status", 200) or 200)
            resp_headers = getattr(resp, "headers", None) or {}
            normalized_hdrs = {str(k).lower(): str(v) for k, v in resp_headers.items()} if hasattr(resp_headers, "items") else {}
            return status, bytes(resp.read()), normalized_hdrs
    except HTTPError as exc:
        if int(getattr(exc, "code", 0) or 0) == 304:
            hdr_obj = getattr(exc, "headers", None) or {}
            normalized_hdrs = {str(k).lower(): str(v) for k, v in hdr_obj.items()} if hasattr(hdr_obj, "items") else {}
            return 304, b"", normalized_hdrs
        raise


def _http_get_bytes(
    url: str,
    *,
    accept: str = "application/octet-stream",
    timeout: float = 15.0,
    opener: Callable[[Request], Any] | None = None,
) -> bytes:
    _status, body, _hdrs = _http_get_bytes_with_headers(
        url,
        accept=accept,
        timeout=timeout,
        opener=opener,
    )
    return body


class _NoRedirectHandler(HTTPRedirectHandler):
    """Stop at HTTP 301/302/303/307/308 so HEAD /releases/latest reads Location directly."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def compute_periodic_update_delay_ms(
    *,
    base_interval_s: float = PERIODIC_UPDATE_CHECK_INTERVAL_S,
    jitter_max_s: float = PERIODIC_UPDATE_CHECK_JITTER_MAX_S,
    rng: Callable[[int, int], int] | None = None,
) -> int:
    """Return periodic update check delay in milliseconds with random anti-thundering-herd jitter."""
    j_max = max(0, int(jitter_max_s))
    chooser = rng if rng is not None else random.randint
    jitter_s = chooser(0, j_max) if j_max > 0 else 0
    return max(1000, int((max(1.0, float(base_interval_s)) + float(jitter_s)) * 1000.0))


def probe_latest_release_tag(
    *,
    latest_web_url: str = GITHUB_RELEASES_LATEST_WEB_URL,
    timeout: float = 8.0,
    opener: Callable[[Request], Any] | None = None,
) -> str | None:
    """Issue a zero-rate-limit non-redirecting ``HEAD /releases/latest`` CDN probe.

    Reads only the ``Location`` redirect header (``.../releases/tag/vX.Y.Z``)
    from GitHub's Fastly web CDN (~200 bytes, zero GitHub REST API quota, zero
    Vercel calls).  Returns the validated tag string (e.g. ``'v1.0.5'``) or
    ``None`` when the probe fails or no valid SemVer tag is found.
    """
    if not isinstance(latest_web_url, str) or not latest_web_url.startswith("https://"):
        raise UpdaterError(f"refusing non-HTTPS probe URL: {latest_web_url!r}")
    req = Request(
        latest_web_url,
        method="HEAD",
        headers={"User-Agent": USER_AGENT, "Accept": "text/html"},
    )
    location = ""
    try:
        if opener is not None:
            cm = opener(req)
        else:
            no_redir = build_opener(_NoRedirectHandler)
            cm = no_redir.open(req, timeout=timeout)
        with cm as resp:
            hdrs = getattr(resp, "headers", None) or {}
            location = str(hdrs.get("Location") or hdrs.get("location") or "").strip()
            if not location and hasattr(resp, "geturl"):
                location = str(resp.geturl() or "").strip()
    except HTTPError as exc:
        if int(getattr(exc, "code", 0) or 0) in (301, 302, 303, 307, 308):
            hdrs = getattr(exc, "headers", None) or {}
            location = str(hdrs.get("Location") or hdrs.get("location") or "").strip()
        else:
            return None
    except (URLError, OSError, TimeoutError, ValueError):
        return None
    if not location:
        return None
    parsed = urlsplit(location)
    marker = f"/{GITHUB_OWNER}/{GITHUB_REPO}/releases/tag/"
    idx = parsed.path.casefold().find(marker.casefold())
    if idx < 0:
        return None
    tag_candidate = parsed.path[idx + len(marker):].strip().strip("/")
    if not tag_candidate or "/" in tag_candidate:
        return None
    try:
        SemVer.parse(tag_candidate)
    except ValueError:
        return None
    return tag_candidate


def _build_cdn_fallback_release_payload(
    tag: str,
    *,
    timeout: float = 10.0,
    opener: Callable[[Request], Any] | None = None,
) -> dict[str, Any] | None:
    """Resolve verified release assets directly from GitHub's web CDN ``SHA256SUMS.txt``.

    Used automatically when ``api.github.com`` returns HTTP 403/429 (shared IP
    rate limit) after ``HEAD /releases/latest`` confirmed a newer tag exists.
    Zero GitHub API calls and zero Vercel calls!
    """
    clean_tag = str(tag or "").strip()
    if not clean_tag:
        return None
    try:
        SemVer.parse(clean_tag)
    except ValueError:
        return None
    tag_with_v = clean_tag if clean_tag.startswith(("v", "V")) else f"v{clean_tag}"
    base_dl = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/download/{tag_with_v}"
    sums_url = f"{base_dl}/{CHECKSUM_ASSET_NAME}"
    try:
        validate_download_url(sums_url)
        raw_sums = _http_get_bytes(
            sums_url,
            accept="text/plain",
            timeout=timeout,
            opener=opener,
        ).decode("utf-8", errors="strict")
    except (HTTPError, URLError, OSError, TimeoutError, ValueError, UpdaterError):
        return None
    checksums = parse_sha256sums(raw_sums)
    if not checksums:
        return None
    assets: list[dict[str, Any]] = []
    for fname in checksums.keys():
        dl_url = f"{base_dl}/{fname}"
        if _is_allowed_download_url(dl_url):
            assets.append({
                "name": fname,
                "browser_download_url": dl_url,
                "size": 0,
            })
    assets.append({
        "name": CHECKSUM_ASSET_NAME,
        "browser_download_url": sums_url,
        "size": len(raw_sums.encode("utf-8")),
    })
    return {
        "tag_name": tag_with_v,
        "html_url": f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/tag/{tag_with_v}",
        "body": "",
        "assets": assets,
    }


def check_for_update(
    *,
    current_version: str = APP_VERSION,
    edition: str = DEFAULT_EDITION,
    release_url: str = GITHUB_LATEST_RELEASE_URL,
    latest_web_url: str = GITHUB_RELEASES_LATEST_WEB_URL,
    use_cdn_probe: bool = False,
    timeout: float = 10.0,
    opener: Callable[[Request], Any] | None = None,
    cache_path: Path | None = None,
    min_check_interval_s: float = 0.0,
    force: bool = False,
    now_epoch: float | None = None,
) -> UpdateCheckResult:
    """Check for PEP HUD updates (zero-quota CDN ``HEAD`` probe when ``use_cdn_probe=True``)."""
    norm_edition = normalize_edition(edition)
    try:
        current = SemVer.parse(current_version)
    except ValueError as exc:
        return UpdateCheckResult(
            status="error",
            current_version=str(current_version),
            edition=norm_edition,
            error=f"invalid current version: {exc}",
        )

    now_ts = float(time.time() if now_epoch is None else now_epoch)

    probed_tag: str | None = None
    effective_api_url = str(release_url)
    if use_cdn_probe and str(release_url) == GITHUB_LATEST_RELEASE_URL:
        probed_tag = probe_latest_release_tag(
            latest_web_url=latest_web_url,
            timeout=min(timeout, 8.0),
            opener=opener,
        )
        if probed_tag is not None:
            probed_ver = SemVer.parse(probed_tag)
            tag_with_v = probed_tag if probed_tag.startswith(("v", "V")) else f"v{probed_tag}"
            if probed_ver <= current:
                return UpdateCheckResult(
                    status="up_to_date",
                    current_version=str(current),
                    edition=norm_edition,
                    update_available=False,
                    latest_version=str(probed_ver),
                    release_url=f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases/tag/{tag_with_v}",
                )
            effective_api_url = GITHUB_RELEASE_BY_TAG_API_URL.format(tag=tag_with_v)

    cached = _load_update_check_cache(cache_path)
    cache_matches_url = isinstance(cached, dict) and str(cached.get("url") or "") == effective_api_url
    cached_payload = cached.get("payload") if cache_matches_url and isinstance(cached.get("payload"), Mapping) else None
    cached_etag = str(cached.get("etag") or "").strip() if cache_matches_url else ""
    cached_at = float(cached.get("checked_at") or 0.0) if cache_matches_url else 0.0

    payload: Any = None
    if (
        not force
        and cached_payload is not None
        and float(min_check_interval_s) > 0.0
        and (now_ts - cached_at) < float(min_check_interval_s)
    ):
        payload = cached_payload
    else:
        extra_headers: dict[str, str] = {}
        if cached_etag and cached_payload is not None:
            extra_headers["If-None-Match"] = cached_etag
        primary_err: Exception | None = None
        try:
            status, raw_bytes, resp_headers = _http_get_bytes_with_headers(
                effective_api_url,
                accept="application/vnd.github+json",
                timeout=timeout,
                opener=opener,
                extra_headers=extra_headers or None,
            )
            if status == 304 and cached_payload is not None:
                payload = cached_payload
                _save_update_check_cache(
                    cache_path,
                    {
                        "url": effective_api_url,
                        "etag": resp_headers.get("etag", cached_etag),
                        "checked_at": now_ts,
                        "payload": dict(cached_payload),
                    },
                )
            else:
                payload = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(payload, Mapping) and cache_path is not None:
                    _save_update_check_cache(
                        cache_path,
                        {
                            "url": effective_api_url,
                            "etag": resp_headers.get("etag", ""),
                            "checked_at": now_ts,
                            "payload": dict(payload),
                        },
                    )
        except (HTTPError, URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError, UpdaterError) as exc:
            primary_err = exc

        if payload is None and primary_err is not None and probed_tag is not None:
            cdn_payload = _build_cdn_fallback_release_payload(
                probed_tag,
                timeout=timeout,
                opener=opener,
            )
            if cdn_payload is not None:
                payload = cdn_payload
                if cache_path is not None:
                    _save_update_check_cache(
                        cache_path,
                        {
                            "url": effective_api_url,
                            "etag": "",
                            "checked_at": now_ts,
                            "payload": dict(cdn_payload),
                        },
                    )

        if payload is None and primary_err is not None and cached_payload is not None:
            try:
                cached_tag = str(cached_payload.get("tag_name") or "").strip()
                if cached_tag and SemVer.parse(cached_tag) > current:
                    payload = cached_payload
            except ValueError:
                pass

        if payload is None and primary_err is not None:
            return UpdateCheckResult(
                status="error",
                current_version=str(current),
                edition=norm_edition,
                error=str(primary_err),
            )
    if not isinstance(payload, Mapping):
        return UpdateCheckResult(
            status="error",
            current_version=str(current),
            edition=norm_edition,
            error="malformed release response payload",
        )
    tag = str(payload.get("tag_name") or "").strip()
    try:
        latest = SemVer.parse(tag)
    except ValueError as exc:
        return UpdateCheckResult(
            status="error",
            current_version=str(current),
            edition=norm_edition,
            error=f"invalid release tag_name: {exc}",
        )
    assets = payload.get("assets")
    asset_list = assets if isinstance(assets, list) else []
    matched_asset = match_edition_asset(asset_list, norm_edition)
    checksum_asset = find_checksum_asset(asset_list)
    html_url = str(payload.get("html_url") or "").strip() or None
    notes = str(payload.get("body") or "").strip() or None

    if latest <= current:
        return UpdateCheckResult(
            status="up_to_date",
            current_version=str(current),
            edition=norm_edition,
            update_available=False,
            latest_version=str(latest),
            release_url=html_url,
            release_notes=notes,
            asset=matched_asset,
            checksum_asset=checksum_asset,
        )
    if matched_asset is None or checksum_asset is None:
        return UpdateCheckResult(
            status="no_matching_asset",
            current_version=str(current),
            edition=norm_edition,
            update_available=False,
            latest_version=str(latest),
            release_url=html_url,
            release_notes=notes,
            asset=matched_asset,
            checksum_asset=checksum_asset,
            error="matching edition archive or SHA256SUMS.txt missing in release",
        )
    return UpdateCheckResult(
        status="update_available",
        current_version=str(current),
        edition=norm_edition,
        update_available=True,
        latest_version=str(latest),
        release_url=html_url,
        release_notes=notes,
        asset=matched_asset,
        checksum_asset=checksum_asset,
    )


def _check_cancelled(cancel_event: Any | None) -> None:
    if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
        raise UpdateCancelledError("update cancelled by user")


def download_and_verify_update(
    result: UpdateCheckResult,
    dest_dir: Path,
    *,
    timeout: float = 60.0,
    opener: Callable[[Request], Any] | None = None,
    progress_callback: Callable[[int, int, float, float | None], None] | None = None,
    phase_callback: Callable[[str], None] | None = None,
    stage_progress_callback: Callable[[UpdateProgress], None] | None = None,
    cancel_event: Any | None = None,
    chunk_size: int = 65536,
    allow_downgrade: bool = False,
) -> Path:
    """Stream the matched edition ZIP in 64 KB chunks to disk and fail closed unless SHA-256 matches.

    Enforces strict HTTPS release-host allowlist and SemVer anti-downgrade guard
    before any network transfer. Computes SHA-256 incrementally while streaming so
    large archives never buffer in RAM and never block the Tk UI thread.
    """
    if result.asset is None or result.checksum_asset is None:
        raise UpdaterError("no verified downloadable update asset available")
    if result.latest_version is not None:
        enforce_no_downgrade(
            result.current_version,
            result.latest_version,
            allow_downgrade=allow_downgrade,
        )
    if not result.update_available and not allow_downgrade:
        raise UpdaterError("no verified downloadable update asset available")
    checksum_url = validate_download_url(result.checksum_asset.download_url)
    url = validate_download_url(result.asset.download_url)
    _check_cancelled(cancel_event)
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    if phase_callback is not None:
        phase_callback("downloading")
    sums_raw = _http_get_bytes(
        checksum_url,
        accept="text/plain",
        timeout=min(timeout, 30.0),
        opener=opener,
    ).decode("utf-8", errors="strict")
    checksums = parse_sha256sums(sums_raw)
    expected_sha = checksums.get(result.asset.name)
    if not expected_sha:
        raise ChecksumMismatchError(f"SHA256SUMS.txt does not contain an entry for {result.asset.name!r}")
    _check_cancelled(cancel_event)

    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/octet-stream"})
    cm = opener(req) if opener is not None else _default_opener(req, timeout)

    read_chunk_size = max(4096, int(chunk_size))
    fd, tmp_name = tempfile.mkstemp(prefix=".pep_update_", suffix=".zip.part", dir=dest)
    tmp_path = Path(tmp_name)
    hasher = hashlib.sha256()
    downloaded = 0
    total_bytes = max(0, int(result.asset.size or 0))
    started_at = time.monotonic()
    last_report_at = 0.0
    ema_speed = 0.0
    last_sample_at = started_at
    last_sample_bytes = 0

    def _emit_progress(force: bool = False) -> None:
        nonlocal last_report_at, ema_speed, last_sample_at, last_sample_bytes
        if progress_callback is None and stage_progress_callback is None:
            return
        now = time.monotonic()
        if not force and (now - last_report_at) < 0.06:
            return
        dt_window = now - last_sample_at
        if dt_window >= 0.15:
            inst_speed = max(0.0, (downloaded - last_sample_bytes) / dt_window)
            ema_speed = inst_speed if ema_speed <= 0.0 else (0.35 * inst_speed + 0.65 * ema_speed)
            last_sample_at = now
            last_sample_bytes = downloaded
        elif downloaded > 0:
            elapsed = max(0.001, now - started_at)
            if ema_speed <= 0.0:
                ema_speed = downloaded / elapsed
        speed_bps = ema_speed if ema_speed > 0.0 else (downloaded / max(0.001, now - started_at))
        eta_seconds: float | None = None
        if total_bytes > 0 and downloaded < total_bytes and speed_bps > 1.0:
            eta_seconds = max(0.0, (total_bytes - downloaded) / speed_bps)
        elif total_bytes > 0 and downloaded >= total_bytes:
            eta_seconds = 0.0
        last_report_at = now
        if progress_callback is not None:
            progress_callback(downloaded, total_bytes, speed_bps, eta_seconds)
        if stage_progress_callback is not None:
            stage_progress_callback(
                UpdateProgress(
                    downloaded_bytes=downloaded,
                    total_bytes=total_bytes,
                    speed_bps=speed_bps,
                    eta_seconds=eta_seconds,
                    stage="downloading",
                )
            )

    try:
        with cm as resp:
            headers = getattr(resp, "headers", None)
            if headers is not None and hasattr(headers, "get"):
                raw_len = headers.get("Content-Length")
                if raw_len is not None:
                    try:
                        parsed_len = int(str(raw_len).strip())
                        if parsed_len > 0:
                            total_bytes = parsed_len
                    except ValueError:
                        pass
            _emit_progress(force=True)
            with os.fdopen(fd, "wb") as handle:
                fd = -1
                supports_chunk_arg = True
                while True:
                    _check_cancelled(cancel_event)
                    if supports_chunk_arg:
                        try:
                            chunk = resp.read(read_chunk_size)
                        except TypeError:
                            supports_chunk_arg = False
                            chunk = resp.read()
                    else:
                        chunk = b""
                    if not chunk:
                        break
                    data = bytes(chunk)
                    handle.write(data)
                    hasher.update(data)
                    downloaded += len(data)
                    _emit_progress(force=False)
                    if not supports_chunk_arg:
                        break
                handle.flush()
            _emit_progress(force=True)

        _check_cancelled(cancel_event)
        if phase_callback is not None:
            phase_callback("verifying")
        if stage_progress_callback is not None:
            stage_progress_callback(
                UpdateProgress(
                    downloaded_bytes=downloaded,
                    total_bytes=total_bytes or downloaded,
                    speed_bps=0.0,
                    eta_seconds=0.0,
                    stage="verifying",
                )
            )
        actual_sha = hasher.hexdigest().lower()
        if not hmac.compare_digest(actual_sha, expected_sha.strip().lower()):
            raise ChecksumMismatchError(f"SHA-256 verification failed for {result.asset.name}")
        final_path = dest / result.asset.name
        os.replace(tmp_path, final_path)
        return final_path
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def extract_zip_safely(
    zip_path: Path,
    staging_dir: Path,
    *,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_event: Any | None = None,
) -> Path:
    """Extract a portable release ZIP into ``staging_dir`` using hardened ``safe_extract_zip``."""
    from .safe_archive import ArchiveCancelledError, SafeArchiveError, safe_extract_zip

    staging = Path(staging_dir).resolve()
    staging.mkdir(parents=True, exist_ok=True)
    try:
        safe_extract_zip(
            zip_path,
            staging,
            allowed_extensions=None,
            max_files=10000,
            max_total_bytes=1024 * 1024 * 1024,
            max_compression_ratio=120.0,
            progress_callback=progress_callback,
            cancel_event=cancel_event,
        )
    except ArchiveCancelledError as exc:
        raise UpdateCancelledError(str(exc)) from exc
    except SafeArchiveError as exc:
        raise UnsafeArchiveError(str(exc)) from exc
    entries = list(staging.iterdir())
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]
    return staging


def _is_preserved_relative(rel_path: Path) -> bool:
    parts = rel_path.parts
    if not parts:
        return False
    return parts[0].casefold() in PRESERVED_ROOT_ENTRIES


def apply_staged_update_files(staging_root: Path, app_root: Path) -> list[str]:
    """Copy staged application files into ``app_root`` while strictly preserving user data.

    Before replacing application files, migrates any active v1.0.3 language pack
    assets found in ``app_root`` into ``<app_root>/data/lang_packs/`` so existing
    users upgrade seamlessly without losing OCR models or script fonts.

    ``./data/`` and ``pep-hud-bootstrap.json`` are NEVER overwritten, modified,
    or deleted even if a staged archive contains entries with those names.
    """
    src_root = Path(staging_root).resolve()
    dst_root = Path(app_root).resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
    data_candidate = dst_root / PORTABLE_DATA_DIR_NAME
    if data_candidate.is_dir():
        try:
            from .backup_manager import create_auto_backup

            create_auto_backup(data_candidate, reason="pre_update")
        except Exception:
            pass
        try:
            from .lang_packs import migrate_from_v103

            migrate_from_v103(data_candidate, old_app_root=dst_root, app_root=src_root)
        except Exception:
            pass
    updated: list[str] = []
    for item in sorted(src_root.rglob("*")):
        rel = item.relative_to(src_root)
        if _is_preserved_relative(rel):
            continue
        target = dst_root / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)
        updated.append(rel.as_posix())
    return updated


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True if ``path`` is a symlink or Windows NTFS junction/reparse point."""
    try:
        if path.is_symlink() or os.path.islink(path):
            return True
    except OSError:
        return True
    is_junc = getattr(os.path, "isjunction", None)
    if callable(is_junc):
        try:
            if is_junc(path):
                return True
        except OSError:
            return True
    if sys.platform == "win32":
        try:
            import ctypes

            attrs = int(ctypes.windll.kernel32.GetFileAttributesW(str(path)))
            if attrs != -1 and (attrs & 0x0400):
                return True
        except Exception:
            pass
    return False


_STALE_UPDATE_ARTIFACT_PATTERNS: tuple[str, ...] = (
    "_internal.bak*",
    "_internal.new*",
    "_internal.pep-hud-old*",
    "_internal.pep-hud-new*",
    "*.pep-hud-old*",
    "*.pep-hud-new*",
    "*.old.*",
)


def cleanup_stale_update_artifacts(app_root: Path) -> list[str]:
    """Best-effort sweep of stale ``_internal.bak*`` / ``*.old*`` updater remnants inside ``app_root``.

    Strictly preserves ``./data/``, ``pep-hud-bootstrap.json``, active ``_internal``,
    and never follows or removes symlinks/junctions. Non-fatal if a remnant is still
    locked by antivirus scanning.
    """
    root = Path(app_root).resolve()
    if not root.is_dir() or _is_reparse_or_symlink(root):
        return []
    removed: list[str] = []
    seen: set[str] = set()
    for pattern in _STALE_UPDATE_ARTIFACT_PATTERNS:
        for candidate in sorted(root.glob(pattern), key=lambda p: p.name.casefold()):
            key = candidate.name.casefold()
            if key in seen or key in PRESERVED_ROOT_ENTRIES or key == "_internal":
                continue
            seen.add(key)
            if _is_reparse_or_symlink(candidate):
                continue
            try:
                if candidate.is_dir():
                    shutil.rmtree(candidate)
                elif candidate.is_file():
                    candidate.unlink()
                else:
                    continue
                removed.append(candidate.name)
            except OSError:
                pass
    return removed


def write_update_helper_script(
    staging_root: Path,
    app_root: Path,
    *,
    current_pid: int,
    relaunch_exe: Path | None = None,
    script_dir: Path | None = None,
    cleanup_dir: Path | None = None,
    log_file: Path | None = None,
    wait_timeout_seconds: float = 15.0,
    retry_attempts: int = 40,
    retry_base_delay_ms: int = 250,
    retry_max_delay_ms: int = 500,
) -> Path:
    """Write a detached PowerShell helper script that logs, waits, updates binaries, and relaunches.

    Hardened against Windows file locks and backup collisions:
    - Waits cleanly for ``current_pid`` and all processes whose executable lives inside
      ``app_root`` (via ``Get-Process`` + ``Win32_Process`` fallback), then force-stops
      ONLY processes strictly inside ``app_root`` after grace timeout.
    - Uses guaranteed-unique timestamp+PID staging/backup folder names
      (``_internal.new.<ts>-<pid>`` / ``_internal.bak.<ts>-<pid>``) so backup renames
      never collide with ``Cannot create a file when that file already exists``.
    - Uses generous stepped retry backoff (default 40 attempts, 250ms-500ms) to survive
      transient Windows Defender/AV scanning locks on ``_internal``.
    - Strictly preserves ``./data/`` and ``pep-hud-bootstrap.json`` untouched.
    """
    out_dir = Path(script_dir) if script_dir is not None else Path(staging_root).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = out_dir / "apply-pep-hud-update.ps1"
    resolved_dst = Path(app_root).resolve()
    resolved_log = (
        Path(log_file).resolve()
        if log_file is not None
        else (resolved_dst / PORTABLE_DATA_DIR_NAME / "logs" / "updater.log")
    )
    wait_iters = max(2, int(round(max(0.5, float(wait_timeout_seconds)) / 0.25)))
    attempts = max(4, int(retry_attempts))
    base_delay = max(25, int(retry_base_delay_ms))
    max_delay = max(base_delay, int(retry_max_delay_ms))
    src = str(Path(staging_root).resolve()).replace("'", "''")
    dst = str(resolved_dst).replace("'", "''")
    exe = str(Path(relaunch_exe).resolve()).replace("'", "''") if relaunch_exe is not None else ""
    cleanup = str(Path(cleanup_dir).resolve()).replace("'", "''") if cleanup_dir is not None else ""
    log_path_ps = str(resolved_log).replace("'", "''")
    script = f"""# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
$ErrorActionPreference = 'Stop'
$targetPid = {int(current_pid)}
$srcRoot = '{src}'
$dstRoot = '{dst}'
$relaunchExe = '{exe}'
$cleanupDir = '{cleanup}'
$logFile = '{log_path_ps}'
$retryAttempts = {attempts}
$retryBaseDelayMs = {base_delay}
$retryMaxDelayMs = {max_delay}
$preserved = @('{PORTABLE_DATA_DIR_NAME.lower()}', '{BOOTSTRAP_CONFIG_NAME.lower()}')
$dstPrefix = ([System.IO.Path]::GetFullPath($dstRoot)).TrimEnd('\\') + '\\'

function Write-UpdaterLog {{
    param([string]$Message)
    $ts = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss.fff')
    $line = "[$ts] $Message"
    try {{
        $logParent = Split-Path -Path $logFile -Parent
        if ($logParent -and -not (Test-Path -LiteralPath $logParent)) {{
            New-Item -ItemType Directory -Path $logParent -Force | Out-Null
        }}
        Add-Content -LiteralPath $logFile -Value $line -Encoding UTF8
    }} catch {{
        try {{
            $fallback = Join-Path $env:TEMP 'pep-hud-updater.log'
            Add-Content -LiteralPath $fallback -Value $line -Encoding UTF8
        }} catch {{
        }}
    }}
}}

function Get-TargetDirProcessIds {{
    $found = New-Object System.Collections.Generic.HashSet[int]
    try {{
        foreach ($proc in @(Get-Process -ErrorAction SilentlyContinue)) {{
            try {{
                if ($proc.Id -eq $PID) {{ continue }}
                $p = $proc.Path
                if ($p -and $p.StartsWith($dstPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {{
                    [void]$found.Add([int]$proc.Id)
                }}
            }} catch {{
            }}
        }}
    }} catch {{
    }}
    try {{
        $wmiProcs = $null
        if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {{
            $wmiProcs = @(Get-CimInstance -ClassName Win32_Process -ErrorAction SilentlyContinue)
        }} elseif (Get-Command Get-WmiObject -ErrorAction SilentlyContinue) {{
            $wmiProcs = @(Get-WmiObject -Class Win32_Process -ErrorAction SilentlyContinue)
        }}
        foreach ($wp in @($wmiProcs)) {{
            try {{
                $wpid = [int]$wp.ProcessId
                if ($wpid -le 0 -or $wpid -eq $PID) {{ continue }}
                $ep = [string]$wp.ExecutablePath
                if ($ep -and $ep.StartsWith($dstPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {{
                    [void]$found.Add($wpid)
                }}
            }} catch {{
            }}
        }}
    }} catch {{
    }}
    @($found | Sort-Object)
}}

function Stop-TargetDirProcesses {{
    param([int]$IncludePid = 0)
    $stuck = New-Object System.Collections.Generic.List[int]
    if ($IncludePid -gt 0 -and $IncludePid -ne $PID) {{
        $tp = Get-Process -Id $IncludePid -ErrorAction SilentlyContinue
        if ($tp) {{
            try {{
                $tpPath = $tp.Path
                if (-not $tpPath -or $tpPath.StartsWith($dstPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {{
                    [void]$stuck.Add([int]$tp.Id)
                }}
            }} catch {{
                [void]$stuck.Add([int]$tp.Id)
            }}
        }}
    }}
    foreach ($dpid in @(Get-TargetDirProcessIds)) {{
        if (-not $stuck.Contains([int]$dpid)) {{ [void]$stuck.Add([int]$dpid) }}
    }}
    if ($stuck.Count -eq 0) {{ return }}
    foreach ($sid in $stuck) {{
        Write-UpdaterLog "FORCE-STOP stuck process pid=$sid strictly inside $dstRoot"
        Stop-Process -Id $sid -Force -ErrorAction SilentlyContinue
    }}
    for ($j = 0; $j -lt 20; $j++) {{
        $rem = @(Get-TargetDirProcessIds)
        $tpStill = ($IncludePid -gt 0 -and $IncludePid -ne $PID -and [bool](Get-Process -Id $IncludePid -ErrorAction SilentlyContinue))
        if ($rem.Count -eq 0 -and -not $tpStill) {{
            Write-UpdaterLog "Confirmed 0 remaining processes in $dstRoot after force-stop"
            break
        }}
        Start-Sleep -Milliseconds 250
    }}
}}

function Remove-StaleUpdateArtifacts {{
    param([string]$RootDir)
    $patterns = @(
        '_internal.bak*',
        '_internal.new*',
        '_internal.pep-hud-old*',
        '_internal.pep-hud-new*',
        '*.pep-hud-old*',
        '*.pep-hud-new*',
        '*.old.*'
    )
    foreach ($pat in $patterns) {{
        foreach ($stale in @(Get-ChildItem -LiteralPath $RootDir -Filter $pat -Force -ErrorAction SilentlyContinue)) {{
            $low = $stale.Name.ToLowerInvariant()
            if ($preserved -contains $low -or $low -eq '_internal') {{ continue }}
            if (($stale.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {{ continue }}
            try {{
                Remove-Item -LiteralPath $stale.FullName -Recurse -Force -ErrorAction Stop
                Write-UpdaterLog "Removed stale updater artifact: $($stale.Name)"
            }} catch {{
                Write-UpdaterLog "Deferred stale updater artifact cleanup ($($stale.Name)): $($_.Exception.Message)"
            }}
        }}
    }}
}}

function Invoke-WithRetry {{
    param(
        [Parameter(Mandatory = $true)][scriptblock]$Action,
        [int]$Attempts = $retryAttempts,
        [int]$BaseDelayMs = $retryBaseDelayMs,
        [int]$MaxDelayMs = $retryMaxDelayMs,
        [string]$Label = 'operation',
        [scriptblock]$OnRetry = $null
    )
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {{
        try {{
            & $Action
            return
        }} catch {{
            if ($attempt -ge $Attempts) {{
                Write-UpdaterLog "ERROR $Label failed after $Attempts attempts: $($_.Exception.Message)"
                throw
            }}
            if ($attempt -eq 1 -or ($attempt % 6 -eq 0)) {{
                Write-UpdaterLog "RETRY $Label attempt $attempt/$Attempts`: $($_.Exception.Message)"
            }}
            if ($OnRetry -ne $null -and ($attempt -eq 2 -or $attempt -eq 8 -or $attempt -eq 16)) {{
                try {{ & $OnRetry }} catch {{}}
            }}
            $step = [int][Math]::Floor(($attempt - 1) / 8)
            $sleepMs = [Math]::Min($MaxDelayMs, $BaseDelayMs + ($step * 100))
            Start-Sleep -Milliseconds $sleepMs
        }}
    }}
}}

try {{
    Write-UpdaterLog "=== PEP HUD Updater started (targetPid=$targetPid) ==="
    Write-UpdaterLog "srcRoot=$srcRoot"
    Write-UpdaterLog "dstRoot=$dstRoot"
    Write-UpdaterLog "relaunchExe=$relaunchExe"

    # Wait up to wait_timeout_seconds for the exiting manager PID and any remaining processes running from $dstRoot
    $stillRunning = $false
    for ($i = 0; $i -lt {wait_iters}; $i++) {{
        $pidAlive = $false
        if ($targetPid -gt 0 -and $targetPid -ne $PID) {{
            $pidAlive = [bool](Get-Process -Id $targetPid -ErrorAction SilentlyContinue)
        }}
        $dirPids = @(Get-TargetDirProcessIds)
        if (-not $pidAlive -and $dirPids.Count -eq 0) {{
            $stillRunning = $false
            Write-UpdaterLog "Target processes exited cleanly after $($i * 250)ms"
            break
        }}
        $stillRunning = $true
        if ($i -eq 0 -or ($i % 8 -eq 0)) {{
            $pids = $dirPids -join ','
            Write-UpdaterLog "Waiting for exit: pidAlive=$pidAlive dirPids=[$pids] (iter=$i)"
        }}
        Start-Sleep -Milliseconds 250
    }}

    # Force-stop any hung/orphaned processes strictly inside $dstRoot
    if ($stillRunning) {{
        Stop-TargetDirProcesses -IncludePid $targetPid
        $leftover = @(Get-TargetDirProcessIds)
        if ($leftover.Count -gt 0) {{
            $leftIds = $leftover -join ','
            Write-UpdaterLog "WARNING: Processes still active after force-stop: [$leftIds]"
        }}
    }}

    # Brief OS file-handle release grace window after target exit
    Start-Sleep -Milliseconds 350

    if (-not (Test-Path -LiteralPath $srcRoot)) {{
        throw "Staging source directory missing: $srcRoot"
    }}
    if (-not (Test-Path -LiteralPath $dstRoot)) {{
        New-Item -ItemType Directory -Path $dstRoot -Force | Out-Null
    }}

    # Best-effort sweep of stale _internal.bak* / *.old* remnants before swap (non-fatal)
    Remove-StaleUpdateArtifacts -RootDir $dstRoot

    $stopStragglers = {{ Stop-TargetDirProcesses -IncludePid $targetPid }}

    # Replace application files cleanly while strictly preserving data/ and pep-hud-bootstrap.json.
    # For PyInstaller's _internal directory, unique timestamp+PID staging & backup directories
    # eliminate backup name collisions ("Cannot create a file when that file already exists")
    # and keep the old _internal intact for rollback if copying/swapping fails mid-way.
    $updatedCount = 0
    Get-ChildItem -LiteralPath $srcRoot -Force | ForEach-Object {{
        $itemPath = $_.FullName
        $itemName = $_.Name
        $isDir = $_.PSIsContainer
        $nameLower = $itemName.ToLowerInvariant()
        if ($preserved -contains $nameLower) {{
            Write-UpdaterLog "Preserved user entry: $itemName"
            return
        }}
        $destPath = Join-Path $dstRoot $itemName
        if ($isDir -and $nameLower -eq '_internal') {{
            $stamp = "$(Get-Date -Format 'yyyyMMddHHmmss')-$PID"
            $suffixIdx = 0
            do {{
                $uniq = if ($suffixIdx -eq 0) {{ $stamp }} else {{ "$stamp-$suffixIdx" }}
                $stagedInternal = Join-Path $dstRoot "_internal.new.$uniq"
                $backupInternal = Join-Path $dstRoot "_internal.bak.$uniq"
                $suffixIdx++
            }} while ((Test-Path -LiteralPath $stagedInternal) -or (Test-Path -LiteralPath $backupInternal))

            Write-UpdaterLog "Copying staged _internal -> $stagedInternal"
            Invoke-WithRetry -Label 'copy staged _internal' -OnRetry $stopStragglers -Action {{
                if (Test-Path -LiteralPath $stagedInternal) {{
                    Remove-Item -LiteralPath $stagedInternal -Recurse -Force -ErrorAction SilentlyContinue
                }}
                Copy-Item -LiteralPath $itemPath -Destination $stagedInternal -Recurse -Force
            }}
            $hadOld = Test-Path -LiteralPath $destPath
            if ($hadOld) {{
                Write-UpdaterLog "Backing up old _internal -> $backupInternal"
                Invoke-WithRetry -Label 'backup old _internal' -OnRetry $stopStragglers -Action {{
                    if (Test-Path -LiteralPath $backupInternal) {{
                        $altSuffix = "$(Get-Date -Format 'yyyyMMddHHmmssfff')-$PID-$(Get-Random -Minimum 100 -Maximum 999)"
                        $script:backupInternal = Join-Path $dstRoot "_internal.bak.$altSuffix"
                    }}
                    Move-Item -LiteralPath $destPath -Destination $backupInternal -Force
                }}
            }}
            try {{
                Write-UpdaterLog "Swapping staged _internal -> $destPath"
                Invoke-WithRetry -Label 'swap new _internal' -OnRetry $stopStragglers -Action {{
                    Move-Item -LiteralPath $stagedInternal -Destination $destPath -Force
                }}
            }} catch {{
                Write-UpdaterLog "Swap failed; rolling back _internal from $backupInternal"
                if ($hadOld -and (Test-Path -LiteralPath $backupInternal) -and -not (Test-Path -LiteralPath $destPath)) {{
                    Move-Item -LiteralPath $backupInternal -Destination $destPath -Force -ErrorAction SilentlyContinue
                }}
                if (Test-Path -LiteralPath $stagedInternal) {{
                    Remove-Item -LiteralPath $stagedInternal -Recurse -Force -ErrorAction SilentlyContinue
                }}
                throw
            }}
            if (Test-Path -LiteralPath $backupInternal) {{
                Remove-Item -LiteralPath $backupInternal -Recurse -Force -ErrorAction SilentlyContinue
            }}
            Remove-StaleUpdateArtifacts -RootDir $dstRoot
            $updatedCount++
            Write-UpdaterLog "Updated directory: _internal"
        }} elseif ($isDir) {{
            Invoke-WithRetry -Label "copy dir $itemName" -OnRetry $stopStragglers -Action {{ Copy-Item -LiteralPath $itemPath -Destination $dstRoot -Recurse -Force }}
            $updatedCount++
            Write-UpdaterLog "Updated directory: $itemName"
        }} else {{
            Invoke-WithRetry -Label "copy file $itemName" -OnRetry $stopStragglers -Action {{ Copy-Item -LiteralPath $itemPath -Destination $destPath -Force }}
            $updatedCount++
            Write-UpdaterLog "Updated file: $itemName"
        }}
    }}

    Write-UpdaterLog "File replacement complete (entries updated: $updatedCount)"

    if ($relaunchExe -ne '' -and (Test-Path -LiteralPath $relaunchExe)) {{
        $existingAfter = @(Get-TargetDirProcessIds)
        if ($existingAfter.Count -gt 0) {{
            $exIds = $existingAfter -join ','
            Write-UpdaterLog "Relaunch skipped: existing process(es) already running in $dstRoot (pids=[$exIds])"
        }} else {{
            $launched = Start-Process -FilePath $relaunchExe -WorkingDirectory $dstRoot -PassThru
            Write-UpdaterLog "Relaunched single instance $relaunchExe (pid=$($launched.Id))"
        }}
    }} else {{
        Write-UpdaterLog "Relaunch skipped (relaunchExe='$relaunchExe')"
    }}

    if ($cleanupDir -ne '' -and (Test-Path -LiteralPath $cleanupDir)) {{
        $cleanFull = [System.IO.Path]::GetFullPath($cleanupDir).TrimEnd('\\')
        $dstFull = [System.IO.Path]::GetFullPath($dstRoot).TrimEnd('\\')
        if (-not $cleanFull.Equals($dstFull, [System.StringComparison]::OrdinalIgnoreCase)) {{
            $extractedSub = Join-Path $cleanupDir 'extracted'
            if (Test-Path -LiteralPath $extractedSub) {{
                Remove-Item -LiteralPath $extractedSub -Recurse -Force -ErrorAction SilentlyContinue
            }}
            Remove-Item -LiteralPath $cleanupDir -Recurse -Force -ErrorAction SilentlyContinue
            Write-UpdaterLog "Cleaned up staging directory: $cleanupDir"
        }}
    }}
    Write-UpdaterLog "=== PEP HUD Updater finished successfully ==="
}} catch {{
    Write-UpdaterLog "FATAL: $($_.Exception.Message)"
    if ($_.ScriptStackTrace) {{
        Write-UpdaterLog "STACK: $($_.ScriptStackTrace)"
    }}
    exit 1
}}
"""
    script_path.write_text(script, encoding="utf-8-sig", newline="\n")
    return script_path


def launch_update_helper(
    script_path: Path,
    *,
    log_file: Path | None = None,
) -> subprocess.Popen | None:
    """Launch the detached PowerShell update helper cleanly without breaking Windows PowerShell 5.1.

    CRITICAL: Never combine ``DETACHED_PROCESS`` with ``powershell.exe`` — Windows
    PowerShell 5.1 ConsoleHost silently exits with code 0 without executing
    ``-File`` when launched under ``DETACHED_PROCESS``. Using
    ``CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW`` runs invisibly (zero console
    flash) and survives parent process exit reliably.
    """
    if sys.platform != "win32":
        return None
    flags = (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    )
    out_stream: Any = subprocess.DEVNULL
    err_stream: Any = subprocess.DEVNULL
    log_handle = None
    if log_file is not None:
        try:
            host_log = Path(log_file).with_name("updater-host.log")
            host_log.parent.mkdir(parents=True, exist_ok=True)
            log_handle = host_log.open("ab")
            out_stream = log_handle
            err_stream = log_handle
        except OSError:
            log_handle = None
            out_stream = subprocess.DEVNULL
            err_stream = subprocess.DEVNULL
    try:
        return subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(Path(script_path).resolve())],
            stdin=subprocess.DEVNULL,
            stdout=out_stream,
            stderr=err_stream,
            creationflags=flags,
            close_fds=True,
        )
    finally:
        if log_handle is not None:
            try:
                log_handle.close()
            except OSError:
                pass


def stage_portable_update(
    zip_path: Path,
    app_root: Path,
    *,
    expected_sha256: str,
    current_pid: int | None = None,
    relaunch_exe: Path | None = None,
    launch_helper: bool = False,
    progress_callback: Callable[[int, int], None] | None = None,
    phase_callback: Callable[[str], None] | None = None,
    stage_progress_callback: Callable[[UpdateProgress], None] | None = None,
    cancel_event: Any | None = None,
    log_file: Path | None = None,
    target_version: str | None = None,
    current_version: str = APP_VERSION,
    allow_downgrade: bool = False,
) -> tuple[Path, Path]:
    """Verify SHA-256, anti-downgrade SemVer, safely extract, and prepare/launch the helper.

    Returns ``(staging_content_root, helper_script_path)``.
    """
    _check_cancelled(cancel_event)
    if target_version is not None:
        enforce_no_downgrade(
            current_version,
            target_version,
            allow_downgrade=allow_downgrade,
        )
    if phase_callback is not None:
        phase_callback("verifying")
    if not verify_file_sha256(zip_path, expected_sha256):
        raise ChecksumMismatchError(f"SHA-256 mismatch for {zip_path}")
    work_dir = Path(tempfile.mkdtemp(prefix="pep-hud-update-"))
    try:
        if phase_callback is not None:
            phase_callback("extracting")

        def _extract_progress(done: int, total_items: int) -> None:
            if progress_callback is not None:
                progress_callback(done, total_items)
            if stage_progress_callback is not None:
                stage_progress_callback(
                    UpdateProgress(
                        downloaded_bytes=done,
                        total_bytes=total_items,
                        speed_bps=0.0,
                        eta_seconds=None,
                        stage="extracting",
                    )
                )

        content_root = extract_zip_safely(
            zip_path,
            work_dir / "extracted",
            progress_callback=_extract_progress if (progress_callback is not None or stage_progress_callback is not None) else None,
            cancel_event=cancel_event,
        )
        data_candidate = Path(app_root).resolve() / PORTABLE_DATA_DIR_NAME
        if data_candidate.is_dir():
            try:
                from .backup_manager import create_auto_backup

                create_auto_backup(data_candidate, reason="pre_update")
            except Exception:
                pass
            try:
                from .lang_packs import migrate_from_v103

                migrate_from_v103(
                    data_candidate,
                    old_app_root=Path(app_root).resolve(),
                    app_root=content_root,
                )
            except Exception:
                pass
        pid = os.getpid() if current_pid is None else int(current_pid)
        resolved_log = (
            Path(log_file).resolve()
            if log_file is not None
            else (Path(app_root).resolve() / PORTABLE_DATA_DIR_NAME / "logs" / "updater.log")
        )
        script_path = write_update_helper_script(
            content_root,
            app_root,
            current_pid=pid,
            relaunch_exe=relaunch_exe,
            script_dir=work_dir,
            cleanup_dir=work_dir,
            log_file=resolved_log,
        )
        if launch_helper:
            launch_update_helper(script_path, log_file=resolved_log)
        return content_root, script_path
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


__all__ = [
    "ALLOWED_DOWNLOAD_URL_PREFIXES",
    "APP_VERSION",
    "CHECKSUM_ASSET_NAME",
    "ChecksumMismatchError",
    "DowngradeRejectedError",
    "EDITION_ASSET_SUFFIXES",
    "GITHUB_LATEST_RELEASE_URL",
    "GITHUB_OWNER",
    "GITHUB_REPO",
    "PRESERVED_ROOT_ENTRIES",
    "ReleaseAsset",
    "SemVer",
    "StagedUpdate",
    "UNIFIED_ASSET_SUFFIX",
    "USER_AGENT",
    "UnsafeArchiveError",
    "UntrustedDownloadUrlError",
    "UpdateCancelledError",
    "UpdateCheckResult",
    "UpdateProgress",
    "UpdaterError",
    "apply_staged_update_files",
    "check_for_update",
    "cleanup_stale_update_artifacts",
    "compare_semver",
    "download_and_verify_update",
    "enforce_no_downgrade",
    "extract_zip_safely",
    "find_checksum_asset",
    "is_newer_version",
    "launch_update_helper",
    "match_edition_asset",
    "parse_sha256sums",
    "sha256_file",
    "stage_portable_update",
    "validate_download_url",
    "verify_file_sha256",
    "write_update_helper_script",
]
