# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bounded, provenance-preserving importer for the two owner-authorized sites.

The importer is deliberately small and conservative.  It follows only links
under the authorized Petit Planet pages, stores normalized snapshots (never
images or site bundles), and leaves values absent from a page as SQL NULL.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import PurePosixPath
from typing import Any, Callable, Iterable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .database import LocalDatabase, _json
from .importer import CatalogImportReport, CatalogImporter


PARSER_VERSION = "web-catalog-v1"
GAMETA_ROOT = "https://gameta.gg/petit-planet/vi/"
STARSEA_FLOWERS = "https://starseatools.com/flowers"
STARSEA_CATEGORY = {
    "fish": "fish", "shore": "shore_creatures", "bug": "insects",
}
GAMETA_CATEGORIES = {
    "fish": "fish", "shore-creatures": "shore_creatures", "bugs": "insects",
    "crops": "crops", "flowers": "flowers", "recipes": "recipes",
    "furniture": "furniture", "clothes": "outfits", "outfits": "outfit_sets",
    "materials": "materials", "neighbors": "neighbors", "codes": "codes",
    "events": "events", "guides": "guides", "blueprint-codes": "blueprint_codes",
    "trees": "trees",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _text(fragment: str) -> str:
    fragment = re.sub(r"<script\b.*?</script>|<style\b.*?</style>", " ", fragment,
                      flags=re.I | re.S)
    fragment = re.sub(r"<[^>]+>", " ", html.unescape(fragment))
    return " ".join(fragment.split())


def _class_text(fragment: str, class_name: str) -> str | None:
    pattern = rf"<(?:span|div|p|b)[^>]*class=[\"'][^\"']*\b{re.escape(class_name)}\b[^\"']*[\"'][^>]*>(.*?)</(?:span|div|p|b)>"
    match = re.search(pattern, fragment, re.I | re.S)
    return _text(match.group(1)) if match else None


def _canonical_snapshot(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True, slots=True)
class SourceDocument:
    url: str
    body: bytes
    status: int
    content_type: str | None
    retrieved_at: str
    sha256: str


class SourceBlocked(RuntimeError):
    def __init__(self, url: str, reason: str, *, status: int | None = None,
                 retry_after: str | None = None, robots_allowed: bool | None = None) -> None:
        super().__init__(f"{url}: {reason}")
        self.url, self.reason, self.status = url, reason, status
        self.retry_after, self.robots_allowed = retry_after, robots_allowed


class BoundedFetcher:
    """Fetch only an initial allowlist and URLs discovered on allowed pages."""

    def __init__(self, *, delay_seconds: float = 0.15, retries: int = 2,
                 timeout_seconds: float = 30.0,
                 opener: Callable[[Request], Any] | None = None) -> None:
        self.delay_seconds = max(0.0, delay_seconds)
        self.retries = max(0, retries)
        self.timeout_seconds = timeout_seconds
        self._opener = opener or (lambda request: urlopen(request, timeout=timeout_seconds))
        self._last_request = 0.0
        self._discovered: set[str] = set()
        self._robots: dict[str, tuple[bool, list[str]]] = {}

    @staticmethod
    def normalize_url(url: str) -> str:
        p = urlsplit(url)
        return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path or "/", p.query, ""))

    def allow(self, url: str, *, discovered: bool = False) -> bool:
        p = urlsplit(self.normalize_url(url))
        if p.scheme not in {"http", "https"} or p.username or p.password:
            return False
        if p.netloc == "gameta.gg":
            return p.path.startswith("/petit-planet/vi/") or p.path == "/robots.txt"
        if p.netloc == "starseatools.com":
            if p.path == "/robots.txt" or p.path == "/flowers":
                return True
            return discovered and self.normalize_url(url) in self._discovered
        return False

    def discover(self, links: Iterable[str], base_url: str) -> list[str]:
        result: list[str] = []
        for link in links:
            absolute = self.normalize_url(urljoin(base_url, html.unescape(link)))
            # Register before checking so same-domain JSON linked from the
            # StarSea page is allowed while arbitrary unlinked URLs remain
            # rejected by callers.
            self._discovered.add(absolute)
            if self.allow(absolute, discovered=True):
                result.append(absolute)
            else:
                self._discovered.discard(absolute)
        return sorted(set(result))

    def _robots_for(self, url: str) -> tuple[bool, list[str]]:
        host = urlsplit(url).netloc
        if host in self._robots:
            return self._robots[host]
        robots_url = f"https://{host}/robots.txt"
        try:
            document = self._request(robots_url, check_robots=False)
            text_body = document.body.decode("utf-8", "replace")
            disallow: list[str] = []
            active = False
            for line in text_body.splitlines():
                line = line.split("#", 1)[0].strip()
                if not line or ":" not in line:
                    continue
                key, value = (x.strip().casefold() for x in line.split(":", 1))
                if key == "user-agent":
                    active = value in {"*", "petitplanettools"}
                elif key == "disallow" and active and value:
                    disallow.append(value)
            result = (True, disallow)
        except SourceBlocked:
            # An unavailable robots file is not treated as permission to crawl.
            result = (False, [])
        self._robots[host] = result
        return result

    def _request(self, url: str, *, check_robots: bool = True) -> SourceDocument:
        url = self.normalize_url(url)
        if not self.allow(url, discovered=url in self._discovered):
            raise SourceBlocked(url, "URL is outside the source allowlist")
        if check_robots and urlsplit(url).path != "/robots.txt":
            allowed, disallow = self._robots_for(url)
            path = urlsplit(url).path
            if not allowed or any(path.startswith(rule) for rule in disallow):
                raise SourceBlocked(url, "robots policy disallows retrieval", robots_allowed=False)
        elapsed = time.monotonic() - self._last_request
        if elapsed < self.delay_seconds:
            time.sleep(self.delay_seconds - elapsed)
        last_error: SourceBlocked | None = None
        for attempt in range(self.retries + 1):
            try:
                request = Request(url, headers={
                    "User-Agent": "PetitPlanetTools/0.1 (+bounded catalog importer)",
                    "Accept": "text/html,application/json;q=0.9,*/*;q=0.1",
                })
                with self._opener(request) as response:
                    body = response.read()
                    self._last_request = time.monotonic()
                    return SourceDocument(url, body, int(response.status), response.headers.get("Content-Type"), _now(),
                                         hashlib.sha256(body).hexdigest())
            except HTTPError as exc:
                retry_after = exc.headers.get("Retry-After")
                status = int(exc.code)
                last_error = SourceBlocked(url, f"HTTP {status}", status=status,
                                           retry_after=retry_after, robots_allowed=True)
                if status not in {429, 500, 502, 503, 504} or attempt >= self.retries:
                    break
                wait = 0.5 * (2 ** attempt)
                if retry_after:
                    try:
                        wait = max(wait, float(retry_after))
                    except ValueError:
                        try:
                            wait = max(wait, (parsedate_to_datetime(retry_after) - datetime.now(timezone.utc)).total_seconds())
                        except (TypeError, ValueError, OverflowError):
                            pass
                time.sleep(max(0.0, min(wait, 30.0)))
            except (URLError, TimeoutError, OSError) as exc:
                last_error = SourceBlocked(url, f"transport error: {exc}", robots_allowed=True)
                if attempt < self.retries:
                    time.sleep(min(0.5 * (2 ** attempt), 30.0))
                else:
                    break
        assert last_error is not None
        raise last_error

    def fetch(self, url: str) -> SourceDocument:
        return self._request(url)


def _links(body: str) -> list[str]:
    return [m.group(1) for m in re.finditer(r"<a\b[^>]*\bhref=[\"']([^\"']+)", body, re.I)]


def _cards(body: str) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for match in re.finditer(r"<a\b(?=[^>]*\bclass=[\"'][^\"']*\b(?:ctil|card)\b)[^>]*>(.*?)</a>", body, re.I | re.S):
        fragment = match.group(0)
        href = re.search(r"\bhref=[\"']([^\"']+)", fragment, re.I)
        if not href:
            continue
        name = _class_text(fragment, "fname") or _class_text(fragment, "name") or _class_text(fragment, "cn")
        if not name:
            # Cards used by furniture/materials have an explicit alt/title;
            # do not turn arbitrary prose into a record.
            image = re.search(r"\b(?:alt|title)=[\"']([^\"']+)", fragment, re.I)
            name = html.unescape(image.group(1)).strip() if image and image.group(1).strip() else None
        if not name:
            continue
        number = _class_text(fragment, "fno")
        # Read the card's explicit quality class on its label or wrapper.
        # Icon tags and their classes are not evidence of item quality.
        class_values = re.findall(
            r"""<(?:a|span|div)\b[^>]*\sclass\s*=\s*["']([^"']+)["']""", fragment, re.I,
        )
        rarity_classes = {"q-gold", "q-purple", "q-grey", "q-prismatic"}
        tiers = {token[2:] for value in class_values for token in value.casefold().split()
                 if token in rarity_classes}
        result.append({"href": href.group(1), "name": name, "source_numeric_id": int(number) if number and number.isdigit() else None,
                       "rarity": next(iter(tiers)) if len(tiers) == 1 else None,
                       "card_text": _text(fragment)})
    return result


def _table_rows(body: str) -> list[list[str]]:
    result: list[list[str]] = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", body, re.I | re.S):
        values = [_text(cell) for cell in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row, re.I | re.S)]
        if values:
            result.append(values)
    return result


def _frows(body: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for row in re.findall(r"<div\b[^>]*class=[\"'][^\"']*\bfrow\b[^\"']*[\"'][^>]*>(.*?)</div>\s*", body, re.I | re.S):
        key = _class_text(row, "fk")
        value = _class_text(row, "fv")
        if key and value:
            result[key] = value
    return result


def _item_record(url: str, body: str, domain: str, card: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    h1 = re.search(r"<h1\b[^>]*>(.*?)</h1>", body, re.I | re.S)
    name = _text(h1.group(1)) if h1 else (str(card["name"]) if card else None)
    if not name:
        return None
    fields = _frows(body)
    values: dict[str, Any] = {}
    labels = {k.casefold(): v for k, v in fields.items()}
    for source_label, destination in (("nơi sinh sống", "habitat"), ("vị trí", "region"), ("khu vực", "region"),
                                      ("thời gian xuất hiện", "time_reference"), ("thời tiết", "weather"),
                                      ("mùa", "season"), ("mùa kỳ diệu", "season"), ("giá bán", "sell_value"), ("giá", "sell_value")):
        value = labels.get(source_label)
        if value:
            if destination == "sell_value":
                numeric = re.search(r"-?\d+(?:[.,]\d+)?", value.replace(",", ""))
                values[destination] = float(numeric.group()) if numeric and "." in numeric.group() else int(numeric.group()) if numeric else None
            else:
                values[destination] = value
    source_numeric_id = card.get("source_numeric_id") if card else None
    if source_numeric_id is None:
        first = re.search(r"\b(\d{3,6})\b", _text(h1.group(1)) if h1 else "")
        source_numeric_id = int(first.group(1)) if first else None
    return {
        "name": name, "domain": domain, "entity_kind": domain.rstrip("s"),
        "category": domain, "source_numeric_id": source_numeric_id,
        "canonical_id": f"gameta:{urlsplit(url).path.rstrip('/').replace('/',' : ').replace(' ', '')}",
        "aliases": [{"alias": name, "locale": "vi", "is_primary": True}],
        "localized_names": {"vi": name}, "source_url": url, "verification_status": "community",
        "raw_page_fields": fields, "source_payload": {"url": url, "h1": name, "fields": fields,
                                                          "table_rows": _table_rows(body), "card": dict(card or {})},
        **values,
    }


def parse_gameta_page(url: str, body: str, *, domain: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Extract only cards, explicit item headings, and table rows."""
    path_parts = [part for part in urlsplit(url).path.split("/") if part]
    # An item page also contains recommendation cards.  Its h1 and explicit
    # ``frow`` fields are the authoritative record; never mistake a related
    # card for the page being fetched.
    if len(path_parts) >= 4:
        item = _item_record(url, body, domain)
        return ([item] if item else []), _links(body)
    cards = _cards(body)
    by_href = {str(card["href"]): card for card in cards}
    records: list[dict[str, Any]] = []
    for card in cards:
        path = urlsplit(urljoin(url, str(card["href"]))).path
        item = _item_record(urljoin(url, str(card["href"])), body if path.rstrip("/") == urlsplit(url).path.rstrip("/") else "", domain, card)
        if item:
            # Category tiles contain useful structured fields even before the
            # item page is retrieved; keep them as a deterministic fallback.
            item["name"] = str(card["name"])
            item["source_url"] = urljoin(url, str(card["href"]))
            item["source_payload"] = {"listing": dict(card), "source_url": url}
            records.append(item)
    if not records:
        h1 = re.search(r"<h1\b[^>]*>(.*?)</h1>", body, re.I | re.S)
        rows = _table_rows(body)
        if h1 and rows:
            name = _text(h1.group(1))
            records.append({"name": name, "domain": domain, "entity_kind": domain.rstrip("s"),
                            "category": domain, "canonical_id": f"gameta:{urlsplit(url).path.rstrip('/').replace('/',' : ').replace(' ', '')}",
                            "aliases": [{"alias": name, "locale": "vi", "is_primary": True}],
                            "localized_names": {"vi": name}, "source_url": url,
                            "verification_status": "community", "source_payload": {"table_rows": rows}})
    return records, _links(body)


def _starsea_rows(url: str, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(payload, Mapping):
        raise ValueError("StarSeaTools payload must be an object")
    rows: list[dict[str, Any]] = []
    def add(name: str, domain: str, kind: str, record: Mapping[str, Any], key: str) -> None:
        normalized_name = str(name).strip().casefold()
        normalized_key = str(key).strip().casefold()
        if (not normalized_name or normalized_name == "none" or not normalized_key
                or normalized_key == "none" or normalized_key.endswith(":none")
                or not isinstance(record, Mapping)):
            raise ValueError(f"StarSeaTools {kind} record is missing a name or stable id")
        rows.append({"name": name, "domain": domain, "entity_kind": kind, "category": domain,
                     "canonical_id": f"starseatools:{domain}:{key}", "source_numeric_id": record.get("id") if isinstance(record.get("id"), int) else None,
                     "aliases": [{"alias": name, "locale": str(payload.get("locale", "en")), "is_primary": True}],
                     "localized_names": {str(payload.get("locale", "en")): name}, "source_url": url,
                     "source_record_key": key, "verification_status": "community", "source_payload": dict(record)})
    if "flowers" in payload:
        flowers = payload["flowers"]
        if not isinstance(flowers, Mapping):
            raise ValueError("StarSeaTools flowers section must be an object")
        for item in flowers.get("picked", []):
            if not isinstance(item, Mapping):
                raise ValueError("StarSeaTools flowers.picked contains a non-object")
            add(str(item["n"]), "flowers", "flower", item, f"picked:{item.get('id')}")
        for item in flowers.get("seeds", []):
            if not isinstance(item, Mapping):
                raise ValueError("StarSeaTools flowers.seeds contains a non-object")
            add(str(item["n"]), "flowers", "flower_seed", item, f"seed:{item.get('id')}")
        for item in flowers.get("breeding", []):
            if not isinstance(item, Mapping):
                raise ValueError("StarSeaTools flowers.breeding contains a non-object")
            name = f"{item.get('an')} + {item.get('bn')} → {item.get('rn')}"
            if not isinstance(item, Mapping):
                raise ValueError("StarSeaTools flowers.breeding contains a non-object")
            add(name, "flowers", "flower_breeding", item, f"breeding:{item.get('a')}:{item.get('b')}:{item.get('res')}")
    for item in payload.get("ingredients", []):
        if not isinstance(item, Mapping):
            raise ValueError("StarSeaTools ingredients contains a non-object")
        add(str(item.get("name")), "ingredients", "ingredient", item, str(item.get("id")))
    for item in payload.get("recipes", []):
        if not isinstance(item, Mapping):
            raise ValueError("StarSeaTools recipes contains a non-object")
        add(str(item.get("name")), "recipes", "recipe", item, str(item.get("id")))
    for item in payload.get("creatures", []):
        if not isinstance(item, Mapping):
            raise ValueError("StarSeaTools creatures contains a non-object")
        kind = str(item.get("kind", "creature")); domain = STARSEA_CATEGORY.get(kind, "creatures")
        add(str(item.get("name")), domain, kind, item, str(item.get("id")))
    for item in payload.get("neighbors", []):
        if not isinstance(item, Mapping):
            raise ValueError("StarSeaTools neighbors contains a non-object")
        add(str(item.get("name")), "neighbors", "neighbor", item, str(item.get("id")))
    for item in payload.get("cropFamilies", []):
        if not isinstance(item, Mapping):
            raise ValueError("StarSeaTools cropFamilies contains a non-object")
        add(str(item.get("name")), "crops", "crop_family", item, str(item.get("id")))
    for item in payload.get("codes", []):
        if not isinstance(item, Mapping):
            raise ValueError("StarSeaTools codes contains a non-object")
        add(str(item.get("code")), "codes", "code", item, str(item.get("code")))
    for item in payload.get("banners", []):
        if not isinstance(item, Mapping):
            raise ValueError("StarSeaTools banners contains a non-object")
        add(str(item.get("name")), "outfit_sets", "outfit_set", item, str(item.get("bannerId")))
    return rows


@dataclass(slots=True)
class WebImportReport:
    source_reference_ids: list[int] = field(default_factory=list)
    pages_retrieved: int = 0
    pages_skipped_snapshot: int = 0
    pages_rejected: int = 0
    inaccessible: int = 0
    snapshot_hashes: list[str] = field(default_factory=list)
    domain_counts: dict[str, int] = field(default_factory=dict)
    catalog: CatalogImportReport = field(default_factory=CatalogImportReport)
    errors: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"source_reference_ids": self.source_reference_ids, "pages_retrieved": self.pages_retrieved,
                "pages_skipped_snapshot": self.pages_skipped_snapshot, "pages_rejected": self.pages_rejected,
                "inaccessible": self.inaccessible, "snapshot_hashes": sorted(self.snapshot_hashes),
                "domain_counts": dict(sorted(self.domain_counts.items())), "catalog": self.catalog.as_dict(),
                "errors": self.errors}


class WebCatalogImporter:
    """Import Gameta Vietnamese pages and StarSeaTools flowers/datasets."""

    def __init__(self, database: LocalDatabase, *, fetcher: BoundedFetcher | None = None,
                 parser_version: str = PARSER_VERSION) -> None:
        self.database, self.fetcher, self.parser_version = database, fetcher or BoundedFetcher(), parser_version

    def _reference(self, url: str, title: str) -> int:
        return self.database.add_source_reference(kind="website_reference", url=url, title=title,
                                                  publisher=urlsplit(url).netloc, captured_at=_now(), owner_provided=True,
                                                  notes="Owner-authorized bounded source; normalized snapshots only")

    def _snapshot(self, document: SourceDocument, reference_id: int, normalized: Any) -> tuple[int, bool]:
        blob = _canonical_snapshot(normalized)
        digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
        existing = self.database.connection.execute(
            "SELECT id FROM source_snapshots WHERE source_url=? AND sha256=? AND parser_version=?",
            (document.url, digest, self.parser_version)).fetchone()
        if existing:
            return int(existing[0]), False
        self.database.connection.execute(
            """INSERT INTO source_snapshots(source_reference_id, source_url, page_identity, retrieved_at,
               snapshot_json, sha256, parser_version, verification_status, http_status, content_type)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'observed', ?, ?)""",
            (reference_id, document.url, urlsplit(document.url).path, document.retrieved_at, blob, digest,
             self.parser_version, document.status, document.content_type),
        )
        self.database.connection.commit()
        return int(self.database.connection.execute("SELECT last_insert_rowid()").fetchone()[0]), True

    def _inaccessible(self, reference_id: int, error: SourceBlocked) -> None:
        self.database.connection.execute(
            """INSERT INTO inaccessible_sources(source_url, source_reference_id, attempted_at, http_status,
               reason, retry_after, robots_allowed, details_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (error.url, reference_id, _now(), error.status, error.reason, error.retry_after,
             None if error.robots_allowed is None else int(error.robots_allowed), _json({"error": str(error)})),
        )
        self.database.connection.commit()

    def _record_field_provenance(self, rows: Iterable[Mapping[str, Any]], reference_id: int,
                                 snapshot_id_by_url: Mapping[str, int]) -> None:
        for row in rows:
            source_url = str(row.get("source_url") or "")
            if not source_url:
                continue
            # SQLite ids are only unique within a table.  Include the table
            # identity in the lookup instead of inferring it from the integer
            # id, otherwise a catalog row can be mislabeled as a catch row
            # whenever both tables happen to contain id=1.
            entity = self.database.connection.execute(
                "SELECT 'catalog_entity' AS entity_type, id FROM catalog_entities WHERE canonical_id=? "
                "UNION ALL SELECT 'catch_entity' AS entity_type, id FROM catch_entities WHERE canonical_id=? LIMIT 1",
                (row.get("canonical_id"), row.get("canonical_id"))).fetchone()
            if entity is None:
                continue
            entity_type = str(entity["entity_type"])
            snapshot_id = snapshot_id_by_url.get(source_url)
            for field_name, value in row.items():
                if field_name.startswith("_") or field_name in {"raw", "source_payload", "aliases", "localized_names"} or value is None:
                    continue
                self.database.connection.execute(
                    """INSERT OR IGNORE INTO catalog_field_provenance(entity_type, entity_id, field_name, value_json,
                       source_snapshot_id, source_url, source_record_key, verification_status, recorded_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (entity_type, int(entity["id"]), field_name, _json(value), snapshot_id, source_url,
                     row.get("source_record_key"), row.get("verification_status", "community"), _now()),
                )
            # Make both URLs explicit on conflicts.  The existing URL comes
            # from the first field provenance row for the entity/field.
            conflicts = self.database.connection.execute(
                "SELECT id, field_name FROM catalog_conflicts WHERE canonical_id=? AND source_record_key=? AND incoming_source_url IS NULL",
                (row.get("canonical_id"), row.get("source_record_key"))).fetchall()
            for conflict in conflicts:
                previous = self.database.connection.execute(
                    "SELECT source_url FROM catalog_field_provenance WHERE entity_id=? AND entity_type=? AND field_name=? AND source_url<>? ORDER BY id LIMIT 1",
                    (int(entity["id"]), entity_type, conflict["field_name"], source_url)).fetchone()
                self.database.connection.execute(
                    "UPDATE catalog_conflicts SET incoming_source_url=?, existing_source_url=? WHERE id=?",
                    (source_url, previous[0] if previous else None, int(conflict["id"])),
                )
        self.database.connection.commit()

    def import_all(self, *, include_gameta: bool = True, include_starsea: bool = True,
                   max_pages: int = 5000) -> WebImportReport:
        if max_pages <= 0:
            raise ValueError("max_pages must be positive")
        report = WebImportReport()
        rows: list[dict[str, Any]] = []
        snapshot_ids: dict[str, int] = {}
        references: list[tuple[int, str]] = []
        if include_gameta:
            references.append((self._reference(GAMETA_ROOT, "Gameta Petit Planet Vietnamese wiki"), "gameta"))
            try:
                root = self.fetcher.fetch(GAMETA_ROOT)
                report.pages_retrieved += 1
                doc_rows, links = parse_gameta_page(GAMETA_ROOT, root.body.decode("utf-8", "replace"), domain="guides")
                snap_id, fresh = self._snapshot(root, references[-1][0], {"page": GAMETA_ROOT, "links": sorted(links)})
                snapshot_ids[root.url] = snap_id
                if not fresh:
                    report.pages_skipped_snapshot += 1
                category_urls = [u for u in self.fetcher.discover(links, GAMETA_ROOT)
                                 if urlsplit(u).path.rstrip("/").split("/")[-1] in GAMETA_CATEGORIES]
                for category_url in sorted(set(category_urls)):
                    if report.pages_retrieved >= max_pages:
                        break
                    domain_key = urlsplit(category_url).path.rstrip("/").split("/")[-1]
                    domain = GAMETA_CATEGORIES[domain_key]
                    try:
                        category_doc = self.fetcher.fetch(category_url)
                    except SourceBlocked as exc:
                        report.inaccessible += 1; self._inaccessible(references[-1][0], exc)
                        report.errors.append({"url": exc.url, "reason": exc.reason})
                        continue
                    report.pages_retrieved += 1
                    parsed, category_links = parse_gameta_page(category_url, category_doc.body.decode("utf-8", "replace"), domain=domain)
                    snap_id, fresh = self._snapshot(category_doc, references[-1][0], {"page": category_url, "records": parsed, "links": sorted(category_links)})
                    snapshot_ids[category_doc.url] = snap_id
                    if not fresh:
                        report.pages_skipped_snapshot += 1
                    if fresh:
                        rows.extend(dict(row) for row in parsed)
                    listing_by_url = {str(row.get("source_url")): row for row in parsed}
                    item_urls = [u for u in self.fetcher.discover(category_links, category_url)
                                 if urlsplit(u).path.rstrip("/").startswith(urlsplit(category_url).path.rstrip("/") + "/")
                                 and urlsplit(u).path.rstrip("/").split("/")[-1] not in {"breeding", "hair-dye"}]
                    for item_url in sorted(set(item_urls)):
                        if report.pages_retrieved >= max_pages:
                            break
                        try:
                            item_doc = self.fetcher.fetch(item_url)
                        except SourceBlocked as exc:
                            report.inaccessible += 1; self._inaccessible(references[-1][0], exc)
                            report.errors.append({"url": exc.url, "reason": exc.reason})
                            continue
                        report.pages_retrieved += 1
                        item_rows, item_links = parse_gameta_page(item_url, item_doc.body.decode("utf-8", "replace"), domain=domain)
                        if not item_rows:
                            continue
                        listing = listing_by_url.get(item_url)
                        if listing:
                            for item_row in item_rows:
                                if item_row.get("source_numeric_id") is None and listing.get("source_numeric_id") is not None:
                                    item_row["source_numeric_id"] = listing["source_numeric_id"]
                                if item_row.get("rarity") is None and listing.get("rarity") is not None:
                                    item_row["rarity"] = listing["rarity"]
                        snap_id, fresh = self._snapshot(item_doc, references[-1][0], {"page": item_url, "records": item_rows})
                        snapshot_ids[item_doc.url] = snap_id
                        if not fresh:
                            report.pages_skipped_snapshot += 1
                        if fresh:
                            rows.extend(item_rows)
            except SourceBlocked as exc:
                report.inaccessible += 1; self._inaccessible(references[-1][0], exc)
                report.errors.append({"url": exc.url, "reason": exc.reason})
        if include_starsea:
            reference = self._reference(STARSEA_FLOWERS, "StarSeaTools Petit Planet flowers and linked datasets")
            references.append((reference, "starsea"))
            try:
                flowers = self.fetcher.fetch(STARSEA_FLOWERS)
                report.pages_retrieved += 1
                body = flowers.body.decode("utf-8", "replace")
                linked = self.fetcher.discover(re.findall(r"(?:data-book|data-dataset)=[\"']([^\"']+)", body, re.I), STARSEA_FLOWERS)
                # The page's data-book is the authoritative flower payload;
                # dataset is linked from the same page and contains the other
                # structured domains without requiring image/CDN requests.
                snap_id, fresh = self._snapshot(flowers, reference, {"page": STARSEA_FLOWERS, "linked": linked})
                snapshot_ids[flowers.url] = snap_id
                if not fresh:
                    report.pages_skipped_snapshot += 1
                for linked_url in linked:
                    try:
                        document = self.fetcher.fetch(linked_url)
                        report.pages_retrieved += 1
                        payload = json.loads(document.body.decode("utf-8"))
                        star_rows = _starsea_rows(linked_url, payload)
                        snap_id, fresh = self._snapshot(document, reference, {"url": linked_url, "payload": payload})
                        snapshot_ids[linked_url] = snap_id
                        if not fresh:
                            report.pages_skipped_snapshot += 1
                        if fresh:
                            rows.extend(star_rows)
                    except (SourceBlocked, json.JSONDecodeError, TypeError, KeyError, ValueError) as exc:
                        if isinstance(exc, SourceBlocked):
                            report.inaccessible += 1; self._inaccessible(reference, exc)
                            report.errors.append({"url": exc.url, "reason": exc.reason})
                        else:
                            report.pages_rejected += 1
                            report.errors.append({"url": linked_url, "reason": f"invalid normalized payload: {exc}"})
            except SourceBlocked as exc:
                report.inaccessible += 1; self._inaccessible(reference, exc)
                report.errors.append({"url": exc.url, "reason": exc.reason})
        # Deduplicate exact source records before the normalizer.  Conflicting
        # records with the same display name but different source keys remain.
        unique: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            key = (str(row.get("canonical_id")), str(row.get("source_url")))
            existing = unique.get(key)
            if existing is None:
                unique[key] = row
                continue
            # A category tile and its linked item page share identity.  Keep
            # the tile's source ID/rarity while filling explicit item fields;
            # never replace a non-null value with an absent one.
            for field_name, value in row.items():
                if value is not None and (existing.get(field_name) is None or field_name in {"raw_page_fields", "source_payload"}):
                    existing[field_name] = value
        rows = list(unique.values())
        if rows:
            report.catalog = CatalogImporter(self.database).import_payload(
                {"entities": rows}, source_title="Gameta + StarSeaTools normalized web snapshots", source_kind="json"
            )
            self._record_field_provenance(rows, report.catalog.source_reference_id or references[0][0], snapshot_ids)
            for row in rows:
                domain = str(row.get("domain", "unknown")); report.domain_counts[domain] = report.domain_counts.get(domain, 0) + 1
        report.source_reference_ids = [reference for reference, _ in references]
        report.snapshot_hashes = [str(item[0]) for item in self.database.connection.execute(
            "SELECT sha256 FROM source_snapshots ORDER BY id"
        ).fetchall()]
        return report


__all__ = ["PARSER_VERSION", "GAMETA_ROOT", "STARSEA_FLOWERS", "BoundedFetcher", "SourceBlocked",
           "WebCatalogImporter", "WebImportReport", "parse_gameta_page"]
