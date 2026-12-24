# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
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
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import zipfile

from .app_paths import BOOTSTRAP_CONFIG_NAME, PORTABLE_DATA_DIR_NAME
from .i18n import APP_VERSION, DEFAULT_EDITION, normalize_edition


GITHUB_OWNER = "LongLeo287"
GITHUB_REPO = "PEP-HUD"
GITHUB_LATEST_RELEASE_URL = f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
USER_AGENT = f"PEP-HUD/{APP_VERSION}"
CHECKSUM_ASSET_NAME = "SHA256SUMS.txt"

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
    """Raised when a downloaded ZIP attempts path traversal (zip-slip)."""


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
        # Per SemVer 2.0.0: a normal release has higher precedence than a pre-release.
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
                return left_num  # numeric identifiers have lower precedence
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

    status: str  # "up_to_date" | "update_available" | "no_matching_asset" | "error"
    current_version: str
    edition: str
    update_available: bool = False
    latest_version: str | None = None
    release_url: str | None = None
    release_notes: str | None = None
    asset: ReleaseAsset | None = None
    checksum_asset: ReleaseAsset | None = None
    error: str | None = None


def match_edition_asset(assets: Sequence[Mapping[str, Any]], edition: str) -> ReleaseAsset | None:
    """Find the portable ZIP asset matching ``edition`` (``latin`` or ``cjk``)."""
    norm_edition = normalize_edition(edition)
    suffix = EDITION_ASSET_SUFFIXES[norm_edition]
    for item in assets:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("browser_download_url") or "").strip()
        if name.casefold().endswith(suffix) and url.startswith("https://"):
            return ReleaseAsset(name=name, download_url=url, size=int(item.get("size") or 0))
    return None


def find_checksum_asset(assets: Sequence[Mapping[str, Any]]) -> ReleaseAsset | None:
    """Find the ``SHA256SUMS.txt`` asset in the release."""
    for item in assets:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("browser_download_url") or "").strip()
        if name.casefold() == CHECKSUM_ASSET_NAME.casefold() and url.startswith("https://"):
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


def _http_get_bytes(
    url: str,
    *,
    accept: str = "application/octet-stream",
    timeout: float = 15.0,
    opener: Callable[[Request], Any] | None = None,
) -> bytes:
    if not isinstance(url, str) or not url.startswith("https://"):
        raise UpdaterError(f"refusing non-HTTPS URL: {url!r}")
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    if opener is not None:
        cm = opener(req)
    else:
        cm = _default_opener(req, timeout)
    with cm as resp:
        return bytes(resp.read())


def check_for_update(
    *,
    current_version: str = APP_VERSION,
    edition: str = DEFAULT_EDITION,
    release_url: str = GITHUB_LATEST_RELEASE_URL,
    timeout: float = 10.0,
    opener: Callable[[Request], Any] | None = None,
) -> UpdateCheckResult:
    """Query GitHub Releases latest endpoint (read-only HTTPS, fail-closed)."""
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
    try:
        raw_bytes = _http_get_bytes(
            release_url,
            accept="application/vnd.github+json",
            timeout=timeout,
            opener=opener,
        )
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (HTTPError, URLError, OSError, TimeoutError, ValueError, json.JSONDecodeError, UpdaterError) as exc:
        return UpdateCheckResult(
            status="error",
            current_version=str(current),
            edition=norm_edition,
            error=str(exc),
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


def download_and_verify_update(
    result: UpdateCheckResult,
    dest_dir: Path,
    *,
    timeout: float = 30.0,
    opener: Callable[[Request], Any] | None = None,
) -> Path:
    """Download the matched edition ZIP and fail closed unless ``SHA256SUMS.txt`` matches."""
    if not result.update_available or result.asset is None or result.checksum_asset is None:
        raise UpdaterError("no verified downloadable update asset available")
    dest = Path(dest_dir)
    dest.mkdir(parents=True, exist_ok=True)
    sums_raw = _http_get_bytes(
        result.checksum_asset.download_url,
        accept="text/plain",
        timeout=timeout,
        opener=opener,
    ).decode("utf-8", errors="strict")
    checksums = parse_sha256sums(sums_raw)
    expected_sha = checksums.get(result.asset.name)
    if not expected_sha:
        raise ChecksumMismatchError(f"SHA256SUMS.txt does not contain an entry for {result.asset.name!r}")

    zip_bytes = _http_get_bytes(
        result.asset.download_url,
        accept="application/octet-stream",
        timeout=timeout,
        opener=opener,
    )
    fd, tmp_name = tempfile.mkstemp(prefix=".pep_update_", suffix=".zip.part", dir=dest)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(zip_bytes)
            handle.flush()
        if not verify_file_sha256(tmp_path, expected_sha):
            raise ChecksumMismatchError(f"SHA-256 verification failed for {result.asset.name}")
        final_path = dest / result.asset.name
        os.replace(tmp_path, final_path)
        return final_path
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def extract_zip_safely(zip_path: Path, staging_dir: Path) -> Path:
    """Extract a portable release ZIP into ``staging_dir`` while rejecting path traversal."""
    staging = Path(staging_dir).resolve()
    staging.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as archive:
        for info in archive.infolist():
            member_path = (staging / info.filename).resolve()
            if member_path != staging and staging not in member_path.parents:
                raise UnsafeArchiveError(f"archive member escapes staging directory: {info.filename!r}")
        archive.extractall(staging)
    # If the archive wraps everything in a single top-level folder (e.g. PEP-HUD-v1.0.1/),
    # unwrap that single root directory cleanly.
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

    ``./data/`` and ``pep-hud-bootstrap.json`` are NEVER overwritten, modified,
    or deleted even if a staged archive contains entries with those names.
    """
    src_root = Path(staging_root).resolve()
    dst_root = Path(app_root).resolve()
    dst_root.mkdir(parents=True, exist_ok=True)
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


def write_update_helper_script(
    staging_root: Path,
    app_root: Path,
    *,
    current_pid: int,
    relaunch_exe: Path | None = None,
    script_dir: Path | None = None,
    cleanup_dir: Path | None = None,
) -> Path:
    """Write a detached PowerShell helper script that waits, updates binaries, and relaunches.

    Strictly preserves ``./data/`` and ``pep-hud-bootstrap.json`` untouched.
    """
    out_dir = Path(script_dir) if script_dir is not None else Path(staging_root).parent
    out_dir.mkdir(parents=True, exist_ok=True)
    script_path = out_dir / "apply-pep-hud-update.ps1"
    src = str(Path(staging_root).resolve()).replace("'", "''")
    dst = str(Path(app_root).resolve()).replace("'", "''")
    exe = str(Path(relaunch_exe).resolve()).replace("'", "''") if relaunch_exe is not None else ""
    cleanup = str(Path(cleanup_dir).resolve()).replace("'", "''") if cleanup_dir is not None else ""
    script = f"""# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
$ErrorActionPreference = 'Stop'
$targetPid = {int(current_pid)}
$srcRoot = '{src}'
$dstRoot = '{dst}'
$relaunchExe = '{exe}'
$cleanupDir = '{cleanup}'
$preserved = @('{PORTABLE_DATA_DIR_NAME.lower()}', '{BOOTSTRAP_CONFIG_NAME.lower()}')
$dstPrefix = ([System.IO.Path]::GetFullPath($dstRoot)).TrimEnd('\\') + '\\'

# Wait for the exiting manager PID and any remaining PEP-HUD.exe running from $dstRoot
for ($i = 0; $i -lt 120; $i++) {{
    $pidAlive = $false
    if ($targetPid -gt 0) {{
        $pidAlive = [bool](Get-Process -Id $targetPid -ErrorAction SilentlyContinue)
    }}
    $dirProcs = @(Get-Process -Name 'PEP-HUD' -ErrorAction SilentlyContinue | Where-Object {{
        try {{
            $p = $_.Path
            $p -and $p.StartsWith($dstPrefix, [System.StringComparison]::OrdinalIgnoreCase)
        }} catch {{
            $false
        }}
    }})
    if (-not $pidAlive -and $dirProcs.Count -eq 0) {{ break }}
    Start-Sleep -Milliseconds 250
}}

function Invoke-WithRetry {{
    param(
        [Parameter(Mandatory = $true)][scriptblock]$Action,
        [int]$Attempts = 20,
        [int]$DelayMs = 250
    )
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {{
        try {{
            & $Action
            return
        }} catch {{
            if ($attempt -ge $Attempts) {{ throw }}
            Start-Sleep -Milliseconds $DelayMs
        }}
    }}
}}

if (-not (Test-Path -LiteralPath $dstRoot)) {{
    New-Item -ItemType Directory -Path $dstRoot -Force | Out-Null
}}

# Replace application files cleanly while strictly preserving data/ and pep-hud-bootstrap.json.
# For PyInstaller's _internal directory, stage-and-swap prevents stale .pyd/.dll/.pyc leftovers
# and keeps the old _internal intact if copying fails mid-way.
Get-ChildItem -LiteralPath $srcRoot -Force | ForEach-Object {{
    $itemPath = $_.FullName
    $itemName = $_.Name
    $isDir = $_.PSIsContainer
    $nameLower = $itemName.ToLowerInvariant()
    if ($preserved -contains $nameLower) {{ return }}
    $destPath = Join-Path $dstRoot $itemName
    if ($isDir -and $nameLower -eq '_internal') {{
        $stagedInternal = Join-Path $dstRoot '_internal.pep-hud-new'
        $backupInternal = Join-Path $dstRoot '_internal.pep-hud-old'
        if (Test-Path -LiteralPath $stagedInternal) {{
            Invoke-WithRetry {{ Remove-Item -LiteralPath $stagedInternal -Recurse -Force }}
        }}
        if (Test-Path -LiteralPath $backupInternal) {{
            Invoke-WithRetry {{ Remove-Item -LiteralPath $backupInternal -Recurse -Force }}
        }}
        Invoke-WithRetry {{ Copy-Item -LiteralPath $itemPath -Destination $stagedInternal -Recurse -Force }}
        $hadOld = Test-Path -LiteralPath $destPath
        if ($hadOld) {{
            Invoke-WithRetry {{ Move-Item -LiteralPath $destPath -Destination $backupInternal -Force }}
        }}
        try {{
            Invoke-WithRetry {{ Move-Item -LiteralPath $stagedInternal -Destination $destPath -Force }}
        }} catch {{
            if ($hadOld -and (Test-Path -LiteralPath $backupInternal) -and -not (Test-Path -LiteralPath $destPath)) {{
                Move-Item -LiteralPath $backupInternal -Destination $destPath -Force -ErrorAction SilentlyContinue
            }}
            throw
        }}
        if (Test-Path -LiteralPath $backupInternal) {{
            Remove-Item -LiteralPath $backupInternal -Recurse -Force -ErrorAction SilentlyContinue
        }}
    }} elseif ($isDir) {{
        Invoke-WithRetry {{ Copy-Item -LiteralPath $itemPath -Destination $dstRoot -Recurse -Force }}
    }} else {{
        Invoke-WithRetry {{ Copy-Item -LiteralPath $itemPath -Destination $destPath -Force }}
    }}
}}

if ($relaunchExe -ne '' -and (Test-Path -LiteralPath $relaunchExe)) {{
    Start-Process -FilePath $relaunchExe -WorkingDirectory $dstRoot
}}

if ($cleanupDir -ne '' -and (Test-Path -LiteralPath $cleanupDir)) {{
    $cleanFull = [System.IO.Path]::GetFullPath($cleanupDir).TrimEnd('\\')
    $dstFull = [System.IO.Path]::GetFullPath($dstRoot).TrimEnd('\\')
    if (-not $cleanFull.Equals($dstFull, [System.StringComparison]::OrdinalIgnoreCase)) {{
        Remove-Item -LiteralPath $cleanupDir -Recurse -Force -ErrorAction SilentlyContinue
    }}
}}
"""
    script_path.write_text(script, encoding="utf-8-sig", newline="\n")
    return script_path


def stage_portable_update(
    zip_path: Path,
    app_root: Path,
    *,
    expected_sha256: str,
    current_pid: int | None = None,
    relaunch_exe: Path | None = None,
    launch_helper: bool = False,
) -> tuple[Path, Path]:
    """Verify SHA-256, extract into a clean staging folder, and prepare the detached helper.

    Returns ``(staging_content_root, helper_script_path)``.
    """
    if not verify_file_sha256(zip_path, expected_sha256):
        raise ChecksumMismatchError(f"SHA-256 mismatch for {zip_path}")
    work_dir = Path(tempfile.mkdtemp(prefix="pep-hud-update-"))
    content_root = extract_zip_safely(zip_path, work_dir / "extracted")
    pid = os.getpid() if current_pid is None else int(current_pid)
    script_path = write_update_helper_script(
        content_root,
        app_root,
        current_pid=pid,
        relaunch_exe=relaunch_exe,
        script_dir=work_dir,
        cleanup_dir=work_dir if launch_helper else None,
    )
    if launch_helper and sys.platform == "win32":
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        )
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
    return content_root, script_path


__all__ = [
    "APP_VERSION",
    "CHECKSUM_ASSET_NAME",
    "ChecksumMismatchError",
    "EDITION_ASSET_SUFFIXES",
    "GITHUB_LATEST_RELEASE_URL",
    "GITHUB_OWNER",
    "GITHUB_REPO",
    "PRESERVED_ROOT_ENTRIES",
    "ReleaseAsset",
    "SemVer",
    "USER_AGENT",
    "UnsafeArchiveError",
    "UpdateCheckResult",
    "UpdaterError",
    "apply_staged_update_files",
    "check_for_update",
    "compare_semver",
    "download_and_verify_update",
    "extract_zip_safely",
    "find_checksum_asset",
    "is_newer_version",
    "match_edition_asset",
    "parse_sha256sums",
    "sha256_file",
    "stage_portable_update",
    "verify_file_sha256",
    "write_update_helper_script",
]
