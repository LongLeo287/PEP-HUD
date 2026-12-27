# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hardened ZIP extraction utility following OWASP ASVS V5.2–V5.3 invariants.

Clean-room pure-Python safe archive extractor used across Language Packs,
Backup/Restore, and Auto-Updater:
- Never calls ``ZipFile.extractall()`` or ``ZipFile.extract()``.
- Enforces per-entry path canonicalization with ``resolve()`` + ``is_relative_to()``.
- Rejects ``..`` traversal, leading ``/`` or ``\\``, drive letters (``C:``),
  UNC paths, NUL bytes, ADS colons, and Windows reserved device names
  (``CON``, ``PRN``, ``AUX``, ``NUL``, ``COM1..9``, ``LPT1..9``).
- Rejects Unix symlink entries (``((external_attr >> 16) & 0o170000) == 0o120000``).
- Streams decompression in bounded chunks while counting actual written bytes
  (never trusts spoofed ``ZipInfo.file_size``), aborting and wiping the temporary
  staging directory immediately on zip-bomb / count / ratio / extension violations.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import stat
import tempfile
import time
from typing import Any, Callable, Collection
import zipfile


WINDOWS_RESERVED_DEVICE_NAMES: frozenset[str] = frozenset({
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})

# Verified extensions used across all 16 PEP HUD language packs + optional UI assets.
LANG_PACK_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({
    ".onnx",
    ".txt",
    ".json",
    ".dict",
    ".ttf",
    ".ttc",
    ".otf",
    ".png",
    ".webp",
})

BACKUP_ALLOWED_EXTENSIONS: frozenset[str] = frozenset({
    ".sqlite3",
    ".json",
})

_UNIX_SYMLINK_MASK = 0o170000
_UNIX_SYMLINK_TYPE = stat.S_IFLNK  # 0o120000
_CHUNK_SIZE = 65536
_ENTRY_RATIO_MIN_BYTES = 1024 * 1024  # 1 MiB threshold to avoid small-JSON false positives
_ARCHIVE_RATIO_MIN_BYTES = 4 * 1024 * 1024  # 4 MiB threshold for aggregate ratio check


class SafeArchiveError(RuntimeError):
    """Base error raised when a ZIP archive violates extraction safety invariants."""


class ArchivePathTraversalError(SafeArchiveError):
    """Raised when an entry attempts path traversal, drive/UNC escape, or reserved device name."""


class ArchiveSymlinkError(SafeArchiveError):
    """Raised when a ZIP entry encodes a Unix symbolic link."""


class ArchiveBombError(SafeArchiveError):
    """Raised when an archive exceeds file count, decompressed byte, or compression ratio limits."""


class ArchiveExtensionError(SafeArchiveError):
    """Raised when an archive file entry has a disallowed extension."""


class ArchiveCancelledError(SafeArchiveError):
    """Raised when extraction is cancelled via ``cancel_event``."""


def is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    """Return True iff ``info`` carries Unix symlink file-type bits (``0o120000``)."""
    mode = (int(getattr(info, "external_attr", 0) or 0) >> 16) & _UNIX_SYMLINK_MASK
    return mode == _UNIX_SYMLINK_TYPE


def _normalize_extensions(allowed_extensions: Collection[str] | None) -> frozenset[str] | None:
    if allowed_extensions is None:
        return None
    norm: set[str] = set()
    for ext in allowed_extensions:
        clean = str(ext or "").strip().lower()
        if not clean:
            continue
        if not clean.startswith("."):
            clean = "." + clean
        norm.add(clean)
    return frozenset(norm)


def validate_zip_member_path(
    raw_name: str,
    target_dir: Path,
    *,
    allowed_extensions: frozenset[str] | None = None,
    is_dir: bool = False,
) -> tuple[str, Path]:
    """Validate one ZIP member path and return ``(normalized_posix_rel, resolved_dest_path)``."""
    if not isinstance(raw_name, str) or not raw_name:
        raise ArchivePathTraversalError("archive entry has empty path")
    if "\x00" in raw_name:
        raise ArchivePathTraversalError(f"NUL byte in archive path: {raw_name!r}")
    if raw_name.startswith(("/", "\\")):
        raise ArchivePathTraversalError(f"absolute or UNC archive path rejected: {raw_name!r}")
    if ":" in raw_name:
        raise ArchivePathTraversalError(f"drive letter or ADS colon rejected: {raw_name!r}")

    norm_raw = raw_name.replace("\\", "/")
    if norm_raw.startswith("//"):
        raise ArchivePathTraversalError(f"UNC archive path rejected: {raw_name!r}")

    raw_parts = norm_raw.split("/")
    # Directory entries typically end with a single trailing '/'.
    if is_dir and raw_parts and raw_parts[-1] == "":
        raw_parts = raw_parts[:-1]

    parts: list[str] = []
    for part in raw_parts:
        if not part or part in (".", ".."):
            raise ArchivePathTraversalError(f"path traversal or empty segment rejected: {raw_name!r}")
        # Windows strips trailing dots/spaces when resolving device names & filenames.
        stripped_win = part.rstrip(" .")
        if not stripped_win:
            raise ArchivePathTraversalError(f"invalid Windows filename segment: {raw_name!r}")
        device_stem = stripped_win.split(".", 1)[0].upper()
        if device_stem in WINDOWS_RESERVED_DEVICE_NAMES:
            raise ArchivePathTraversalError(
                f"Windows reserved device name rejected in archive path: {raw_name!r}"
            )
        parts.append(part)

    if not parts:
        raise ArchivePathTraversalError(f"empty normalized archive path: {raw_name!r}")

    rel_posix = "/".join(parts)
    root_resolved = Path(target_dir).resolve()
    dest_resolved = (root_resolved / Path(*parts)).resolve()
    if not dest_resolved.is_relative_to(root_resolved):
        raise ArchivePathTraversalError(f"archive member escapes target directory: {raw_name!r}")
    if not is_dir and dest_resolved == root_resolved:
        raise ArchivePathTraversalError(f"archive file resolves to target root: {raw_name!r}")

    if not is_dir and allowed_extensions is not None:
        suffix = dest_resolved.suffix.lower()
        if suffix not in allowed_extensions:
            raise ArchiveExtensionError(
                f"disallowed file extension {suffix!r} for archive member {rel_posix!r}"
            )

    return rel_posix, dest_resolved


def _check_cancel(cancel_event: Any | None) -> None:
    if cancel_event is not None and callable(getattr(cancel_event, "is_set", None)) and cancel_event.is_set():
        raise ArchiveCancelledError("archive extraction cancelled")


def safe_extract_zip(
    zip_path: str | Path,
    target_dir: str | Path,
    *,
    allowed_extensions: Collection[str] | None = None,
    max_files: int = 5000,
    max_total_bytes: int = 512 * 1024 * 1024,
    max_compression_ratio: float | None = 120.0,
    progress_callback: Callable[[int, int], None] | None = None,
    cancel_event: Any | None = None,
) -> list[str]:
    """Safely extract ``zip_path`` into ``target_dir`` via isolated staging with full OWASP guards.

    Returns the list of extracted normalized POSIX relative file paths.
    If ANY security, integrity, or resource limit check fails (or ``cancel_event``
    fires), the temporary staging directory is immediately wiped and ``target_dir``
    is left unmodified.
    """
    src = Path(zip_path).expanduser().resolve()
    if not src.is_file():
        raise SafeArchiveError(f"ZIP archive not found: {src}")

    dest_root = Path(target_dir).expanduser().resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    norm_exts = _normalize_extensions(allowed_extensions)
    limit_files = max(1, int(max_files))
    limit_bytes = max(1, int(max_total_bytes))
    limit_ratio = float(max_compression_ratio) if max_compression_ratio is not None else None

    stage_parent = dest_root.parent if dest_root.parent.is_dir() else dest_root
    staging_dir = Path(tempfile.mkdtemp(prefix=".pep-safe-zip-", dir=stage_parent)).resolve()
    extracted_rels: list[str] = []
    created_dirs: list[str] = []

    try:
        with zipfile.ZipFile(src, "r") as zf:
            infos = zf.infolist()
            total_entries = len(infos)
            file_count = 0
            total_written = 0
            total_compressed = 0
            last_report = 0.0

            if progress_callback is not None:
                progress_callback(0, total_entries)

            # Pass 1: fail-fast structural/path/symlink/count validation before writing bytes.
            validated_entries: list[tuple[zipfile.ZipInfo, str, Path, bool]] = []
            for info in infos:
                _check_cancel(cancel_event)
                if is_zip_symlink(info):
                    raise ArchiveSymlinkError(f"symbolic link rejected in archive: {info.filename!r}")
                is_dir = info.is_dir()
                if not is_dir:
                    file_count += 1
                    if file_count > limit_files:
                        raise ArchiveBombError(
                            f"archive exceeds max_files limit ({file_count} > {limit_files})"
                        )
                rel_posix, staged_path = validate_zip_member_path(
                    info.filename,
                    staging_dir,
                    allowed_extensions=norm_exts,
                    is_dir=is_dir,
                )
                validated_entries.append((info, rel_posix, staged_path, is_dir))

            # Pass 2: streaming byte-counted extraction into isolated staging directory.
            for idx, (info, rel_posix, staged_path, is_dir) in enumerate(validated_entries, start=1):
                _check_cancel(cancel_event)
                if is_dir:
                    staged_path.mkdir(parents=True, exist_ok=True)
                    created_dirs.append(rel_posix)
                else:
                    staged_path.parent.mkdir(parents=True, exist_ok=True)
                    entry_written = 0
                    comp_size = max(1, int(getattr(info, "compress_size", 0) or 0))
                    total_compressed += comp_size
                    with zf.open(info, "r") as src_h, staged_path.open("wb") as dst_h:
                        while True:
                            _check_cancel(cancel_event)
                            chunk = src_h.read(_CHUNK_SIZE)
                            if not chunk:
                                break
                            n = len(chunk)
                            entry_written += n
                            total_written += n
                            if total_written > limit_bytes:
                                raise ArchiveBombError(
                                    f"archive decompressed size exceeded max_total_bytes ({total_written} > {limit_bytes})"
                                )
                            if (
                                limit_ratio is not None
                                and entry_written >= _ENTRY_RATIO_MIN_BYTES
                                and (entry_written / comp_size) > limit_ratio
                            ):
                                raise ArchiveBombError(
                                    f"archive entry {rel_posix!r} exceeded compression ratio limit "
                                    f"({entry_written / comp_size:.1f}x > {limit_ratio:.1f}x)"
                                )
                            if (
                                limit_ratio is not None
                                and total_written >= _ARCHIVE_RATIO_MIN_BYTES
                                and (total_written / max(1, total_compressed)) > limit_ratio
                            ):
                                raise ArchiveBombError(
                                    f"archive aggregate compression ratio exceeded limit "
                                    f"({total_written / max(1, total_compressed):.1f}x > {limit_ratio:.1f}x)"
                                )
                            dst_h.write(chunk)
                    extracted_rels.append(rel_posix)

                if progress_callback is not None:
                    now = time.monotonic()
                    if idx == total_entries or (now - last_report) >= 0.06:
                        last_report = now
                        progress_callback(idx, total_entries)

        # Pass 3: commit validated staging files into target_dir cleanly.
        for rel_dir in created_dirs:
            final_dir = (dest_root / Path(*rel_dir.split("/"))).resolve()
            if not final_dir.is_relative_to(dest_root):
                raise ArchivePathTraversalError(f"directory escapes target root: {rel_dir!r}")
            final_dir.mkdir(parents=True, exist_ok=True)

        for rel_posix in extracted_rels:
            staged_file = staging_dir / Path(*rel_posix.split("/"))
            final_file = (dest_root / Path(*rel_posix.split("/"))).resolve()
            if not final_file.is_relative_to(dest_root):
                raise ArchivePathTraversalError(f"file escapes target root: {rel_posix!r}")
            final_file.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged_file, final_file)

        return extracted_rels
    except zipfile.BadZipFile as exc:
        raise SafeArchiveError(f"corrupt or invalid ZIP archive: {exc}") from exc
    finally:
        shutil.rmtree(staging_dir, ignore_errors=True)


__all__ = [
    "ArchiveBombError",
    "ArchiveCancelledError",
    "ArchiveExtensionError",
    "ArchivePathTraversalError",
    "ArchiveSymlinkError",
    "BACKUP_ALLOWED_EXTENSIONS",
    "LANG_PACK_ALLOWED_EXTENSIONS",
    "SafeArchiveError",
    "WINDOWS_RESERVED_DEVICE_NAMES",
    "is_zip_symlink",
    "safe_extract_zip",
    "validate_zip_member_path",
]
