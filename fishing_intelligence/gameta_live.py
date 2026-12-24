# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only Gameta public Star Code provider.

This module intentionally has no dependency on :mod:`database`.  A live
planet is returned as an isolated, provenance-rich snapshot and is never
merged into the offline catalog or the session ledger.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import Request, urlopen


DEFAULT_API_BASE = "https://gameta.gg/petit-planet/api/"
DEFAULT_ENDPOINTS = {
    "open": "planetmaker/open",
    "status": "planetmaker/status",
    "greenmarket": "planets/market",
    "glenns_goods": "planets/glenn",
    "glenns_item": "planets/glenn/item",
}
SERVER_CODES = {"USA": "us", "EUR": "eu", "ASIA": "asia", "THM": "cht"}
SERVER_ALIASES = {
    "USA": "USA", "US": "USA", "AMERICA": "USA", "AMERICAS": "USA",
    "EUR": "EUR", "EU": "EUR", "EUROPE": "EUR",
    "ASIA": "ASIA",
    "THM": "THM", "CHT": "THM", "TW": "THM", "HK": "THM", "MO": "THM",
}
STAR_CODE_RE = re.compile(r"^[A-Z]+-[A-Z0-9]{8}$")
PARSER_VERSION = "gameta-live-v1"


class GametaLiveError(RuntimeError):
    """Base error for fail-closed live provider failures."""


class GametaInvalidCode(GametaLiveError, ValueError):
    pass


class GametaTransportError(GametaLiveError):
    pass


class GametaAuthError(GametaLiveError):
    pass


class GametaSchemaError(GametaLiveError, ValueError):
    pass


class GametaHashError(GametaLiveError, ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _as_mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise GametaSchemaError(f"{label} must be an object")
    return value


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        value = mapping.get(key)
        if value is not None and value != "":
            return value
    return None


def _string(mapping: Mapping[str, Any], *keys: str) -> str | None:
    value = _first(mapping, *keys)
    return str(value).strip() if value is not None and str(value).strip() else None


def normalize_star_code(value: str) -> tuple[str, str, str]:
    """Normalize and validate a public Star Code, returning code/server pair."""
    code = re.sub(r"\s+", "", str(value or "")).upper()
    if not STAR_CODE_RE.fullmatch(code):
        raise GametaInvalidCode("invalid Star Code; expected SERVER-XXXXXXXX")
    server = code.split("-", 1)[0]
    if server not in SERVER_CODES:
        raise GametaInvalidCode(f"unsupported Star Code server: {server}")
    return code, server, SERVER_CODES[server]


def normalize_market_server(value: str) -> tuple[str, str]:
    """Normalize a Gameta server code (``ASIA``/``USA``/``EUR``/``THM``) to ``(label, api_slug)``."""
    cleaned = re.sub(r"\s+", "", str(value or "")).upper()
    label = SERVER_ALIASES.get(cleaned)
    if label is None:
        raise GametaInvalidCode(f"unsupported Gameta server: {value!r}; expected USA, EUR, ASIA, or THM")
    return label, SERVER_CODES[label]


@dataclass(frozen=True, slots=True)
class _Document:
    url: str
    payload: Any
    body_sha256: str
    body_size: int
    retrieved_at: str


@dataclass(frozen=True, slots=True)
class GametaPlanetSnapshot:
    """Immutable-by-convention result containing only the remote snapshot."""

    star_code: str
    server: str
    planet_code: str
    planet_hash: str
    status: Mapping[str, Any]
    manifest: Mapping[str, Any]
    planet_metadata: Mapping[str, Any]
    contents: Mapping[str, tuple[Mapping[str, Any], ...]]
    entries: tuple[Mapping[str, Any], ...]
    source_urls: Mapping[str, str]
    source_hashes: Mapping[str, str]
    retrieved_at: str
    snapshot_version: str
    snapshot_sha256: str

    @property
    def presentation_entries(self) -> tuple[Mapping[str, Any], ...]:
        """Filtered view for presentation; ``entries`` remains the raw view."""
        from .presentation_filter import filter_presentation_entries

        return filter_presentation_entries(self.entries)

    @property
    def presentation_contents(self) -> Mapping[str, tuple[Mapping[str, Any], ...]]:
        """Filtered view for presentation; raw contents and provenance stay intact."""
        from .presentation_filter import filter_presentation_contents

        return filter_presentation_contents(self.contents)

    def as_dict(self) -> dict[str, Any]:
        """Return a detached JSON-compatible copy for callers or file output."""
        return deepcopy({
            "provider": "gameta",
            "parser_version": PARSER_VERSION,
            "star_code": self.star_code,
            "server": self.server,
            "planet_code": self.planet_code,
            "planet_hash": self.planet_hash,
            "status": self.status,
            "manifest": self.manifest,
            "planet_metadata": self.planet_metadata,
            "contents": {key: list(rows) for key, rows in self.contents.items()},
            "entries": list(self.entries),
            "source_urls": self.source_urls,
            "source_hashes": self.source_hashes,
            "retrieved_at": self.retrieved_at,
            "snapshot_version": self.snapshot_version,
            "snapshot_sha256": self.snapshot_sha256,
        })


class GametaLiveProvider:
    """Fetch a public planet without writing catalog/history/session state.

    ``opener`` is injectable so tests can exercise the complete HTTP and
    schema path without network access.  It receives a prepared
    :class:`urllib.request.Request` and returns a response context manager.
    """

    def __init__(
        self,
        *,
        api_base: str = DEFAULT_API_BASE,
        timeout_seconds: float = 20.0,
        opener: Callable[[Request], Any] | None = None,
        endpoints: Mapping[str, str] | None = None,
        bearer_token: str | None = None,
        status_poll_attempts: int = 40,
        status_poll_interval_seconds: float = 1.5,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if status_poll_attempts < 0 or status_poll_interval_seconds < 0:
            raise ValueError("status polling bounds must be non-negative")
        parsed = urlsplit(api_base)
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
            raise ValueError("api_base must be an HTTP(S) URL without credentials")
        self.api_base = api_base.rstrip("/") + "/"
        self.timeout_seconds = timeout_seconds
        self._opener = opener or (lambda request: urlopen(request, timeout=timeout_seconds))
        self.endpoints = {**DEFAULT_ENDPOINTS, **dict(endpoints or {})}
        self.bearer_token = bearer_token
        self.status_poll_attempts = status_poll_attempts
        self.status_poll_interval_seconds = status_poll_interval_seconds

    def _url(self, endpoint: str, params: Mapping[str, Any]) -> str:
        path = str(endpoint).lstrip("/")
        base = urljoin(self.api_base, path)
        query = urlencode({key: value for key, value in params.items() if value is not None})
        return f"{base}?{query}" if query else base

    def _request(self, method: str, kind: str, params: Mapping[str, Any] | None = None,
                 body: Mapping[str, Any] | None = None, *, absolute_url: str | None = None) -> _Document:
        if kind not in self.endpoints:
            raise GametaSchemaError(f"missing endpoint mapping: {kind}")
        url = absolute_url or self._url(self.endpoints[kind], params or {})
        base_parts = urlsplit(self.api_base)
        origin = f"{base_parts.scheme}://{base_parts.netloc}"
        headers = {
            "Accept": "application/json",
            "User-Agent": "PetitPlanetTools/0.1 (read-only)",
            # Gameta's public PlanetMaker endpoint rejects non-browser-shaped
            # cross-origin requests before evaluating the public code.  These
            # headers do not carry credentials or enable game control.
            "Origin": origin,
            "Referer": f"{origin}/petit-planet/planet-maker/",
        }
        data = None
        if body is not None:
            data = _canonical_json(body)
            headers["Content-Type"] = "application/json"
        if self.bearer_token:
            headers["Authorization"] = f"Bearer {self.bearer_token}"
        request = Request(url, headers=headers, data=data, method=method)
        try:
            with self._opener(request) as response:
                body = response.read()
                status = int(getattr(response, "status", 200))
                content_type = str(response.headers.get("Content-Type", ""))
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise GametaAuthError(f"Gameta rejected public API access ({exc.code})") from exc
            raise GametaTransportError(f"Gameta HTTP error ({exc.code})") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise GametaTransportError(f"Gameta transport failure: {exc}") from exc
        if status in (401, 403):
            raise GametaAuthError(f"Gameta rejected public API access ({status})")
        if status < 200 or status >= 300:
            raise GametaTransportError(f"Gameta HTTP error ({status})")
        if "json" not in content_type.casefold() and not body.lstrip().startswith((b"{", b"[")):
            raise GametaSchemaError(f"Gameta {kind} response is not JSON")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GametaSchemaError(f"Gameta {kind} response is invalid JSON") from exc
        return _Document(url, payload, _sha256(body), len(body), _now())

    def _get(self, kind: str, params: Mapping[str, Any]) -> _Document:
        return self._request("GET", kind, params)

    def _post(self, kind: str, body: Mapping[str, Any]) -> _Document:
        return self._request("POST", kind, body=body)

    def _get_url(self, url: str) -> _Document:
        return self._request("GET", "status", absolute_url=url)

    @staticmethod
    def _declared_hash(payload: Mapping[str, Any], *keys: str) -> str | None:
        value = _first(payload, *keys)
        if isinstance(value, Mapping):
            value = _first(value, "sha256", "hash", "digest")
        if value is None:
            return None
        value = str(value).strip().lower()
        if re.fullmatch(r"[0-9a-f]{24,64}", value):
            return value
        raise GametaSchemaError("declared SHA/hash must be a 24- or 64-character hex digest")

    @classmethod
    def _verify_hash(cls, document: _Document, declared: str | None, label: str) -> None:
        if not declared:
            return
        # PlanetMaker's manifest uses a 24-hex deployment directory token,
        # not a digest of the JSON body.  It is verified by URL resolution;
        # only a full SHA-256 token can be checked against the body here.
        if len(declared) != 64:
            return
        candidates = {document.body_sha256, _sha256(_canonical_json(document.payload))}
        if declared not in candidates:
            raise GametaHashError(f"{label} SHA/hash does not match response")

    @staticmethod
    def _status_is_public(status: Mapping[str, Any]) -> bool:
        value = _string(status, "status", "state", "access", "visibility")
        if value is None:
            raise GametaSchemaError("status response has no status/access field")
        normalized = value.casefold()
        if normalized in {"closed", "private", "disabled", "blocked", "denied", "offline", "error"}:
            return False
        if normalized not in {"open", "public", "ok", "ready", "available", "active", "live"}:
            raise GametaSchemaError(f"unknown status value: {value}")
        return True

    @staticmethod
    def _resolve_identity(status: Mapping[str, Any], manifest: Mapping[str, Any], star_code: str) -> tuple[str, str]:
        nested_status = status.get("planet") if isinstance(status.get("planet"), Mapping) else {}
        nested_manifest = manifest.get("planet") if isinstance(manifest.get("planet"), Mapping) else {}
        code = _string(manifest, "stable_code", "stableCode", "planet_code", "planetCode", "stable_planet_code", "code", "id")
        code = code or _string(nested_manifest, "stable_code", "stableCode", "planet_code", "planetCode", "stable_planet_code", "code", "id")
        code = code or _string(status, "stable_code", "stableCode", "planet_code", "planetCode", "stable_planet_code")
        code = code or _string(nested_status, "stable_code", "stableCode", "planet_code", "planetCode", "stable_planet_code", "code", "id")
        planet_hash = GametaLiveProvider._declared_hash(
            manifest, "planet_hash", "planetHash", "stable_planet_hash", "snapshot_hash", "sha256", "hash"
        )
        if planet_hash is None:
            planet_hash = GametaLiveProvider._declared_hash(
                nested_manifest, "planet_hash", "planetHash", "stable_planet_hash", "snapshot_hash", "sha256", "hash"
            )
        if planet_hash is None:
            planet_hash = GametaLiveProvider._declared_hash(
                status, "planet_hash", "planetHash", "stable_planet_hash", "snapshot_hash", "sha256", "hash"
            )
        if not code or not planet_hash:
            raise GametaSchemaError("manifest did not resolve stable planet code and hash")
        if code == star_code:
            raise GametaSchemaError("planet code must be distinct from the Star Code")
        return code, planet_hash

    @staticmethod
    def _ready_status(status: Mapping[str, Any]) -> Mapping[str, Any]:
        value = status.get("data") if isinstance(status.get("data"), Mapping) else status
        state = _string(value, "status", "state")
        if state is None:
            raise GametaSchemaError("planetmaker status has no status field")
        if state.casefold() != "ready":
            if state.casefold() in {"closed", "private", "blocked", "denied", "error", "failed"}:
                raise GametaLiveError(f"Gameta Star Code is not ready/public: {state}")
            raise GametaSchemaError(f"unexpected planetmaker status: {state}")
        for field in ("version", "sharedBase", "planetBase"):
            if not _string(value, field):
                raise GametaSchemaError(f"ready status has no {field}")
        return value

    @classmethod
    def _file_entries(cls, files: Any) -> tuple[str, list[dict[str, Any]]]:
        """Normalize Gameta's files manifest while retaining raw entries."""
        manifest_hash: str | None = None
        raw_entries: list[dict[str, Any]] = []
        if isinstance(files, Mapping):
            manifest_hash = cls._declared_hash(files, "hash", "sha256", "directoryHash", "directory_hash")
            source = files.get("manifest", files.get("files", files.get("entries", files)))
            if isinstance(source, Mapping):
                # Current contract: files.planet/shared map relative paths to
                # [uncompressed_size, compressed_size, deployment_directory].
                grouped = all(isinstance(value, Mapping) for value in source.values()) and any(
                    str(key).casefold() in {"planet", "shared"} for key in source
                )
                groups = source.items() if grouped else [(None, source)]
                for group_name, group in groups:
                    if not isinstance(group, Mapping):
                        continue
                    for hint, value in group.items():
                        if group_name is None and str(hint).casefold() in {
                            "hash", "sha256", "directoryhash", "directory_hash"
                        }:
                            continue
                        if isinstance(value, (list, tuple)):
                            if len(value) < 2:
                                continue
                            entry = {"group": group_name, "path": hint,
                                     "size": value[0], "compressed_size": value[1]}
                            if len(value) >= 3 and value[2] is not None:
                                entry["directory_hash"] = value[2]
                            raw_entries.append(entry)
                            continue
                        if isinstance(value, Mapping):
                            entry = dict(value)
                            entry.setdefault("group", group_name)
                            entry.setdefault("kind", hint)
                        elif isinstance(value, str):
                            entry = {"group": group_name, "kind": hint, "path": value}
                        else:
                            continue
                        raw_entries.append(entry)
            elif isinstance(source, list):
                raw_entries = [dict(item) for item in source if isinstance(item, Mapping)]
            else:
                raw_entries = []
        elif isinstance(files, list):
            manifest_hash = None
            raw_entries = [dict(item) for item in files if isinstance(item, Mapping)]
        else:
            raise GametaSchemaError("ready status files manifest must be an object or list")
        if not raw_entries:
            raise GametaSchemaError("ready status files manifest is empty")
        result: list[dict[str, Any]] = []
        for entry in raw_entries:
            hint = str(_first(entry, "kind", "type", "name", "id", "key") or "").casefold()
            path = _string(entry, "path", "file", "filename", "name", "url")
            if not path:
                raise GametaSchemaError("files manifest entry has no path")
            path_lower = path.casefold()
            kind = "metadata" if (
                any(token in hint or token in path_lower for token in ("metadata", "meta", "planet"))
                or (entry.get("group") == "planet" and "/" not in path and "\\" not in path
                    and not any(token in path_lower for token in ("content", "placement")))
            ) else None
            if any(token in hint for token in ("content", "items", "inventory")) or path_lower.endswith("contents.json"):
                kind = "contents"
            if kind is None:
                # The live manifest also lists viewer assets (placements,
                # terrain, lighting, etc.); only metadata and contents are
                # required for this read-only catalog snapshot.
                continue
            file_hash = cls._declared_hash(entry, "hash", "sha256", "digest", "directory_hash")
            # The verified Gameta contract has a per-file deployment directory
            # token in tuple slot 2; legacy manifests may provide SHA-256.
            if not file_hash:
                raise GametaSchemaError(f"files manifest entry has no SHA/hash: {path}")
            result.append({**entry, "kind": kind, "path": path, "sha256": file_hash,
                           "directory_hash": file_hash if len(file_hash) == 24 else None})
        kinds = {entry["kind"] for entry in result}
        if kinds != {"metadata", "contents"}:
            raise GametaSchemaError("files manifest must identify both metadata and contents")
        return manifest_hash or "", result

    @staticmethod
    def _resolve_file_url(entry: Mapping[str, Any], *, shared_base: str, planet_base: str) -> str:
        path = str(entry["path"])
        base_value = _string(entry, "base", "baseUrl", "sourceBase")
        base = base_value or (planet_base if entry.get("group") == "planet" else shared_base if entry["kind"] == "metadata" else planet_base)
        parsed_base = urlsplit(base)
        if parsed_base.scheme not in {"http", "https"} or parsed_base.username or parsed_base.password:
            raise GametaSchemaError("Gameta sharedBase/planetBase must be HTTP(S) URLs without credentials")
        directory_hash = _string(entry, "directory_hash")
        if directory_hash and entry.get("group") == "planet":
            base = base.rstrip("/") + "/" + directory_hash + "/"
        target = urljoin(base.rstrip("/") + "/", path.lstrip("/"))
        target_parts = urlsplit(target)
        allowed = (shared_base, planet_base)
        if target_parts.scheme not in {"http", "https"} or target_parts.username or target_parts.password:
            raise GametaSchemaError("manifest file URL is not a safe HTTP(S) URL")
        for allowed_base in allowed:
            allowed_parts = urlsplit(allowed_base.rstrip("/") + "/")
            prefix = allowed_parts.path
            if (target_parts.scheme, target_parts.netloc) == (allowed_parts.scheme, allowed_parts.netloc) and target_parts.path.startswith(prefix):
                return target
        raise GametaSchemaError("manifest file URL is outside sharedBase/planetBase")

    def _resolve_base(self, value: str) -> str:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and not parsed.username and not parsed.password:
            return value.rstrip("/") + "/"
        if parsed.scheme or parsed.username or parsed.password or not value.startswith("/"):
            raise GametaSchemaError("Gameta sharedBase/planetBase must be an absolute or root-relative URL")
        origin = urlsplit(self.api_base)
        return f"{origin.scheme}://{origin.netloc}{value.rstrip('/')}/"

    @staticmethod
    def _verify_size(document: _Document, entry: Mapping[str, Any], label: str) -> None:
        declared = entry.get("size")
        if declared is None:
            return
        try:
            expected = int(declared)
        except (TypeError, ValueError) as exc:
            raise GametaSchemaError(f"{label} manifest size is invalid") from exc
        if expected != document.body_size:
            raise GametaHashError(f"{label} size does not match manifest")

    @staticmethod
    def _section(payload: Any, label: str) -> Any:
        if isinstance(payload, Mapping):
            value = payload.get(label)
            if value is not None:
                return value
            value = payload.get("contents")
            if isinstance(value, Mapping) and label in value:
                return value[label]
            if label == "contents" and isinstance(payload.get("groups"), Mapping):
                return payload["groups"]
            if label == "metadata" and isinstance(payload.get("planet"), Mapping):
                return payload["planet"]
            if label == "contents" and any(key in payload for key in ("fish", "bugs", "bug", "shore", "shore_creatures")):
                return payload
        return payload if label == "metadata" else None

    @staticmethod
    def _normalize_contents(
        payload: Any, *, source_url: str, source_sha256: str, retrieved_at: str,
        snapshot_version: str, planet_hash: str,
    ) -> tuple[dict[str, tuple[dict[str, Any], ...]], tuple[dict[str, Any], ...]]:
        raw = GametaLiveProvider._section(payload, "contents")
        if raw is None:
            raise GametaSchemaError("contents response has no contents")
        if isinstance(raw, list):
            grouped: dict[str, list[Any]] = {"fish": [], "bugs": [], "shore": []}
            for row in raw:
                if not isinstance(row, Mapping):
                    raise GametaSchemaError("contents list contains a non-object")
                domain = str(_first(row, "domain", "category", "kind", "type") or "").casefold().replace("-", "_")
                domain = {"bug": "bugs", "insect": "bugs", "insects": "bugs", "shore_creatures": "shore", "shore_creature": "shore"}.get(domain, domain)
                if domain not in grouped:
                    raise GametaSchemaError(f"unsupported contents domain: {domain}")
                grouped[domain].append(row)
            raw = grouped
        if not isinstance(raw, Mapping):
            raise GametaSchemaError("contents must be an object or list")
        aliases = {"fish": "fish", "bugs": "bugs", "bug": "bugs", "insects": "bugs", "shore": "shore", "shore_creatures": "shore", "shore-creatures": "shore"}
        grouped: dict[str, tuple[dict[str, Any], ...]] = {"fish": (), "bugs": (), "shore": ()}
        entry_count = 0
        for source_domain, rows in raw.items():
            domain = aliases.get(str(source_domain).casefold())
            if domain is None:
                continue
            if not isinstance(rows, list):
                raise GametaSchemaError(f"contents.{source_domain} must be a list")
            normalized: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, Mapping):
                    raise GametaSchemaError(f"contents.{source_domain} contains a non-object")
                name = _string(row, "name", "canonical_name", "title", "label")
                item_id = _string(row, "id", "code", "key", "item_id", "itemId")
                if not name or not item_id:
                    raise GametaSchemaError(f"contents.{source_domain} row lacks stable id or name")
                quality = _first(row, "quality_raw", "qualityRaw", "quality", "rarity", "tier")
                quality_map = quality if isinstance(quality, Mapping) else {}
                entry = {
                    "id": item_id,
                    "name": name,
                    "slug": _first(row, "slug", "url_slug", "urlSlug"),
                    "domain": domain,
                    "quality_raw": deepcopy(quality),
                    "quality_tag": _first(quality_map, "tag", "label", "name") or (_string(row, "quality_tag", "qualityTag", "rarity_tag", "rarityTag")),
                    "quality_color": _first(quality_map, "color", "colour") or (_string(row, "quality_color", "qualityColor", "tier_color", "tierColor")),
                    "count": _first(row, "count", "quantity", "total", "n"),
                    "position": deepcopy(_first(row, "position", "positions", "location", "coordinates")),
                    "source_url": _string(row, "source_url", "sourceUrl", "url") or source_url,
                    "retrieved_at": retrieved_at,
                    "source_sha256": source_sha256,
                    "snapshot_version": snapshot_version,
                    "planet_hash": planet_hash,
                    "raw": deepcopy(dict(row)),
                }
                normalized.append(entry)
                entry_count += 1
            grouped[domain] = tuple(normalized)
        if not entry_count:
            raise GametaSchemaError("contents has no fish, bugs, or shore rows")
        # Keep the public shape deterministic even when JSON object keys are
        # serialized in a different order by the server or test transport.
        ordered_entries = tuple(row for domain in ("fish", "bugs", "shore") for row in grouped[domain])
        return grouped, ordered_entries

    def fetch(self, star_code: str) -> GametaPlanetSnapshot:
        code, server_label, _server = normalize_star_code(star_code)
        opened = self._post("open", {"code": code})
        status = self._get("status", {"code": code})
        status_payload = _as_mapping(status.payload, "status")
        for _ in range(self.status_poll_attempts + 1):
            state = _string(status_payload.get("data"), "status", "state") if isinstance(status_payload.get("data"), Mapping) else _string(status_payload, "status", "state")
            if state is None or state.casefold() not in {"adding", "building"}:
                break
            if self.status_poll_interval_seconds:
                time.sleep(self.status_poll_interval_seconds)
            status = self._get("status", {"code": code})
            status_payload = _as_mapping(status.payload, "status")
        status_payload = self._ready_status(status_payload)
        manifest_hash, file_entries = self._file_entries(status_payload.get("files"))
        planet_code = _string(status_payload, "code", "stableCode", "stable_code", "planetCode", "planet_code")
        if not planet_code or planet_code == code:
            raise GametaSchemaError("ready status did not resolve a stable planet code")
        shared_raw = _string(status_payload, "sharedBase")
        planet_raw = _string(status_payload, "planetBase")
        assert shared_raw is not None and planet_raw is not None
        shared_base = self._resolve_base(shared_raw)
        planet_base = self._resolve_base(planet_raw)
        # planetBase is the stable planet hash directory; each file's tuple
        # slot 2 is a deployment directory beneath it.
        planet_hash = urlsplit(planet_base).path.rstrip("/").split("/")[-1]
        if not re.fullmatch(r"[0-9a-fA-F]{8,64}", planet_hash):
            # Legacy test/adapter manifests carry the stable hash at the
            # manifest root while using a descriptive planetBase path.
            planet_hash = manifest_hash or ""
        if not planet_hash:
            raise GametaSchemaError("ready status has no stable planet hash directory")
        metadata_entry = next(entry for entry in file_entries if entry["kind"] == "metadata")
        contents_entry = next(entry for entry in file_entries if entry["kind"] == "contents")
        metadata_url = self._resolve_file_url(metadata_entry, shared_base=shared_base, planet_base=planet_base)
        contents_url = self._resolve_file_url(contents_entry, shared_base=shared_base, planet_base=planet_base)
        metadata = self._get_url(metadata_url)
        contents = self._get_url(contents_url)
        self._verify_size(metadata, metadata_entry, "planet metadata")
        self._verify_size(contents, contents_entry, "planet contents")
        self._verify_hash(metadata, metadata_entry["sha256"], "planet metadata")
        self._verify_hash(contents, contents_entry["sha256"], "planet contents")
        metadata_payload = _as_mapping(self._section(metadata.payload, "metadata"), "planet metadata")
        version = _string(status_payload, "version")
        assert version is not None
        grouped, entries = self._normalize_contents(
            contents.payload, source_url=contents.url, source_sha256=contents.body_sha256,
            retrieved_at=contents.retrieved_at, snapshot_version=version, planet_hash=planet_hash,
        )
        snapshot_payload = {
            "star_code": code, "server": server_label, "planet_code": planet_code, "planet_hash": planet_hash,
            "status": status_payload, "manifest": {"files": status_payload.get("files"), "hash": manifest_hash}, "planet_metadata": metadata_payload,
            "contents": {key: list(rows) for key, rows in grouped.items()}, "snapshot_version": version,
            "source_hashes": {"metadata": metadata.body_sha256, "contents": contents.body_sha256},
        }
        return GametaPlanetSnapshot(
            star_code=code, server=server_label, planet_code=planet_code, planet_hash=planet_hash,
            status=deepcopy(dict(status_payload)), manifest=deepcopy({
                "files": status_payload.get("files"), "hash": manifest_hash,
                "directory_hash": planet_hash, "version": version,
                "sharedBase": shared_raw, "planetBase": planet_raw,
            }),
            planet_metadata=deepcopy(dict(metadata_payload)), contents=deepcopy(grouped), entries=deepcopy(entries),
            source_urls={"open": opened.url, "status": status.url, "metadata": metadata.url, "contents": contents.url},
            source_hashes={"metadata": metadata.body_sha256, "contents": contents.body_sha256},
            retrieved_at=contents.retrieved_at, snapshot_version=version,
            snapshot_sha256=_sha256(_canonical_json(snapshot_payload)),
        )

    @staticmethod
    def write_snapshot(snapshot: GametaPlanetSnapshot, path: str | Path) -> Path:
        """Write a standalone JSON snapshot; never mutate a catalog database."""
        destination = Path(path).resolve()
        if destination.suffix.casefold() not in {".json", ".snapshot"}:
            raise ValueError("snapshot output must be a .json or .snapshot file")
        if destination.name.casefold() in {"catalog.sqlite3", "source-manifest.json"} or any(
            part.casefold() == "catalog_data" for part in destination.parts
        ):
            raise ValueError("snapshot output must be outside the canonical catalog directory")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".tmp")
        temporary.write_text(json.dumps(snapshot.as_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        temporary.replace(destination)
        return destination


@dataclass(frozen=True, slots=True)
class GametaMarketSnapshot:
    """Read-only ephemeral snapshot for Gameta Greenmarket or Glenn's Goods.

    Never persisted into ``catalog.sqlite3`` or ``overlay-history.sqlite3``.
    """

    market_kind: str
    server: str
    server_slug: str
    items: tuple[Mapping[str, Any], ...]
    source_url: str
    source_sha256: str
    etag: str | None
    retrieved_at: str
    stale: bool = False
    raw: Mapping[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return deepcopy({
            "provider": "gameta",
            "parser_version": PARSER_VERSION,
            "market_kind": self.market_kind,
            "server": self.server,
            "server_slug": self.server_slug,
            "item_count": len(self.items),
            "items": list(self.items),
            "source_url": self.source_url,
            "source_sha256": self.source_sha256,
            "etag": self.etag,
            "retrieved_at": self.retrieved_at,
            "stale": self.stale,
        })


class GametaMarketProvider:
    """Read-only, ETag/TTL-cached adapter for Gameta Greenmarket & Glenn's Goods.

    Intentionally makes zero automatic/background requests during gameplay and
    never mutates any SQLite database.  Fails closed on HTTP 401/403 or invalid
    JSON unless an explicit unexpired/stale cache entry is allowed.
    """

    def __init__(
        self,
        *,
        api_base: str = DEFAULT_API_BASE,
        timeout_seconds: float = 15.0,
        cache_ttl_seconds: float = 300.0,
        opener: Callable[[Request], Any] | None = None,
        endpoints: Mapping[str, str] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if cache_ttl_seconds < 0:
            raise ValueError("cache_ttl_seconds must be non-negative")
        parsed = urlsplit(api_base)
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
            raise ValueError("api_base must be an HTTP(S) URL without credentials")
        self.api_base = api_base.rstrip("/") + "/"
        self.timeout_seconds = timeout_seconds
        self.cache_ttl_seconds = cache_ttl_seconds
        self._opener = opener or (lambda request: urlopen(request, timeout=timeout_seconds))
        self.endpoints = {**DEFAULT_ENDPOINTS, **dict(endpoints or {})}
        self._clock = clock or time.monotonic
        self._cache: dict[tuple[str, str], tuple[float, GametaMarketSnapshot]] = {}

    def _endpoint_url(self, kind: str, params: Mapping[str, Any]) -> str:
        path = str(self.endpoints[kind]).lstrip("/")
        base = urljoin(self.api_base, path)
        query = urlencode({k: v for k, v in params.items() if v is not None})
        return f"{base}?{query}" if query else base

    def _fetch_market(
        self,
        market_kind: str,
        endpoint_key: str,
        server: str,
        *,
        allow_stale_on_error: bool = True,
        force_refresh: bool = False,
    ) -> GametaMarketSnapshot:
        label, slug = normalize_market_server(server)
        cache_key = (market_kind, slug)
        now = self._clock()
        cached = self._cache.get(cache_key)
        if not force_refresh and cached is not None and (now - cached[0]) < self.cache_ttl_seconds:
            return cached[1]

        url = self._endpoint_url(endpoint_key, {"server": slug, "v": 2})
        base_parts = urlsplit(self.api_base)
        origin = f"{base_parts.scheme}://{base_parts.netloc}"
        referer_slug = "greenmarket" if market_kind == "greenmarket" else "glenns-goods"
        headers = {
            "Accept": "application/json",
            "User-Agent": "PetitPlanetTools/0.1 (read-only)",
            "Origin": origin,
            "Referer": f"{origin}/petit-planet/vi/{referer_slug}/",
        }
        if cached is not None and cached[1].etag:
            headers["If-None-Match"] = cached[1].etag
        request = Request(url, headers=headers, method="GET")
        try:
            with self._opener(request) as response:
                status = int(getattr(response, "status", 200))
                etag = response.headers.get("ETag") if hasattr(response, "headers") and response.headers else None
                body = response.read()
        except HTTPError as exc:
            if exc.code == 304 and cached is not None:
                refreshed = replace(cached[1], retrieved_at=_now(), stale=False)
                self._cache[cache_key] = (now, refreshed)
                return refreshed
            if exc.code in (401, 403):
                raise GametaAuthError(f"Gameta {market_kind} API rejected unauthenticated access ({exc.code})") from exc
            if allow_stale_on_error and cached is not None:
                return replace(cached[1], stale=True)
            raise GametaTransportError(f"Gameta {market_kind} HTTP error ({exc.code})") from exc
        except (URLError, TimeoutError, OSError) as exc:
            if allow_stale_on_error and cached is not None:
                return replace(cached[1], stale=True)
            raise GametaTransportError(f"Gameta {market_kind} transport failure: {exc}") from exc

        if status == 304 and cached is not None:
            refreshed = replace(cached[1], retrieved_at=_now(), stale=False)
            self._cache[cache_key] = (now, refreshed)
            return refreshed
        if status in (401, 403):
            raise GametaAuthError(f"Gameta {market_kind} API rejected unauthenticated access ({status})")
        if status < 200 or status >= 300:
            if allow_stale_on_error and cached is not None:
                return replace(cached[1], stale=True)
            raise GametaTransportError(f"Gameta {market_kind} HTTP error ({status})")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GametaSchemaError(f"Gameta {market_kind} response is invalid JSON") from exc

        raw_items = self._extract_items(market_kind, payload)
        snapshot = GametaMarketSnapshot(
            market_kind=market_kind,
            server=label,
            server_slug=slug,
            items=tuple(raw_items),
            source_url=url,
            source_sha256=_sha256(body),
            etag=str(etag).strip() if etag else None,
            retrieved_at=_now(),
            stale=False,
            raw=deepcopy(payload) if isinstance(payload, Mapping) else {"items": deepcopy(payload)},
        )
        self._cache[cache_key] = (now, snapshot)
        return snapshot

    @staticmethod
    def _extract_items(market_kind: str, payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            rows = payload
        elif isinstance(payload, Mapping):
            container = payload.get("data") if isinstance(payload.get("data"), (Mapping, list)) else payload
            if isinstance(container, list):
                rows = container
            elif isinstance(container, Mapping):
                rows = (
                    container.get("crops")
                    or container.get("items")
                    or container.get("listings")
                    or container.get("goods")
                    or []
                )
            else:
                raise GametaSchemaError(f"Gameta {market_kind} payload has unsupported structure")
        else:
            raise GametaSchemaError(f"Gameta {market_kind} payload must be a JSON object or list")
        if not isinstance(rows, list):
            raise GametaSchemaError(f"Gameta {market_kind} items must be a list")
        normalized: list[dict[str, Any]] = []
        for entry in rows:
            if not isinstance(entry, Mapping):
                raise GametaSchemaError(f"Gameta {market_kind} entry must be an object")
            item_id = _string(entry, "id", "item_id", "itemId", "slug", "crop_id")
            name = _string(entry, "name", "title", "label", "slug") or item_id
            if not item_id and not name:
                raise GametaSchemaError(f"Gameta {market_kind} entry lacks id/name")
            normalized.append({
                "id": item_id or name,
                "name": name,
                "slug": _string(entry, "slug"),
                "price": _first(entry, "price", "buy_price", "sell_price", "max_price"),
                "stock": _first(entry, "stock", "quantity", "count"),
                "star_code": _string(entry, "code", "star_code", "starCode"),
                "category": _string(entry, "category", "type", "group"),
                "raw": deepcopy(dict(entry)),
            })
        return normalized

    def fetch_greenmarket(self, server: str = "ASIA", *, allow_stale_on_error: bool = True,
                          force_refresh: bool = False) -> GametaMarketSnapshot:
        """Fetch read-only live Greenmarket crop buy prices for ``server``."""
        return self._fetch_market(
            "greenmarket", "greenmarket", server,
            allow_stale_on_error=allow_stale_on_error, force_refresh=force_refresh,
        )

    def fetch_glenns_goods(self, server: str = "ASIA", *, allow_stale_on_error: bool = True,
                           force_refresh: bool = False) -> GametaMarketSnapshot:
        """Fetch read-only live Glenn's Goods shop stock for ``server``."""
        return self._fetch_market(
            "glenns_goods", "glenns_goods", server,
            allow_stale_on_error=allow_stale_on_error, force_refresh=force_refresh,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch a public Gameta Petit Planet snapshot (read-only)")
    parser.add_argument("--code", help="public Star Code, e.g. EUR-AB12CD34")
    parser.add_argument("--market", choices=("greenmarket", "glenns-goods"), default=None,
                        help="fetch read-only live Greenmarket or Glenn's Goods snapshot")
    parser.add_argument("--server", default="ASIA", help="Gameta server for --market (USA, EUR, ASIA, THM)")
    parser.add_argument("--api-base", default=DEFAULT_API_BASE)
    parser.add_argument("--output", type=Path, help="standalone .json/.snapshot output file")
    parser.add_argument("--timeout", type=float, default=20.0)
    args = parser.parse_args(argv)
    if args.market:
        provider = GametaMarketProvider(api_base=args.api_base, timeout_seconds=args.timeout)
        snapshot = (
            provider.fetch_greenmarket(args.server)
            if args.market == "greenmarket"
            else provider.fetch_glenns_goods(args.server)
        )
        print(json.dumps(snapshot.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if not args.code:
        parser.error("either --code or --market is required")
    snapshot = GametaLiveProvider(api_base=args.api_base, timeout_seconds=args.timeout).fetch(args.code)
    if args.output:
        print(GametaLiveProvider.write_snapshot(snapshot, args.output))
    else:
        print(json.dumps(snapshot.as_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
