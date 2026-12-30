# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Deterministic E2E & security tests for v1.0.6 Silent Background OTA Updater.

Covers:
1. Real HTTP ETag / If-None-Match (304 Not Modified) caching & data-latest priority.
2. Silent language pack OTA updating ONLY installed packs + immediate i18n refresh.
3. Silent game catalog DB OTA update + PRAGMA quick_check + atomic swap + CatchPanelRecognizer resolution.
4. Security & fail-closed invariants (host allowlist, SHA-256 mismatch, corrupt SQLite,
   offline/HTTP 500 silence with 0 WARNING/ERROR logs, auto_update_lang_packs=False guard).
5. Running DesktopOverlay live hot-reload when installed.json / catalog_meta.json change.
6. OverlaySettings auto_update_lang_packs persistence & 15-locale OTA key completeness.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
import zipfile

from fishing_intelligence.activity import ActivityBannerRecognizer
from fishing_intelligence.catch_panel import CatchPanelFrame, CatchPanelRecognizer, PanelOwnership
from fishing_intelligence.database import (
    BUNDLED_CATALOG,
    LocalDatabase,
    clear_active_catalog_cache,
    ota_catalog_meta_path,
    ota_catalog_path,
    resolve_active_catalog_path,
)
from fishing_intelligence.i18n import (
    APP_VERSION,
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    t,
)
from fishing_intelligence.lang_packs import (
    build_lang_packs_manifest,
    install_language_pack,
    lang_packs_dir,
    load_installed_state,
    save_installed_state,
)
from fishing_intelligence.ota_data_updater import run_silent_ota_sync
from fishing_intelligence.overlay import DesktopOverlay
from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore


ROOT = Path(__file__).resolve().parent.parent


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    with tempfile.TemporaryDirectory(prefix="pep-ota-zip-") as td:
        zpath = Path(td) / "out.zip"
        with zipfile.ZipFile(zpath, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for arcname, payload in entries.items():
                zinfo = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
                zinfo.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zinfo, payload)
        return zpath.read_bytes()


def _build_event_catalog_bytes(new_canonical_id: str, vi_name: str, en_name: str, th_name: str) -> bytes:
    """Clone bundled catalog.sqlite3 and insert one new event creature cleanly."""
    with tempfile.TemporaryDirectory(prefix="pep-ota-cat-") as td:
        dst = Path(td) / "catalog.sqlite3"
        shutil.copy2(BUNDLED_CATALOG, dst)
        conn = sqlite3.connect(str(dst))
        try:
            now_iso = "2026-12-29T00:00:00Z"
            cur = conn.execute(
                """INSERT INTO catalog_entities
                   (canonical_id, canonical_name, domain, entity_kind, category, active,
                    verification_status, created_at, updated_at)
                   VALUES (?, ?, 'fish', 'fish', 'fish', 1, 'verified', ?, ?)""",
                (new_canonical_id, vi_name, now_iso, now_iso),
            )
            eid = int(cur.lastrowid)
            cur_catch = conn.execute(
                """INSERT INTO catch_entities
                   (canonical_id, canonical_name, category, entity_kind, active,
                    verification_status, created_at, updated_at)
                   VALUES (?, ?, 'fish', 'fish', 1, 'verified', ?, ?)""",
                (new_canonical_id, vi_name, now_iso, now_iso),
            )
            ceid = int(cur_catch.lastrowid)
            for lang, loc_name in (("vi", vi_name), ("en", en_name), ("th", th_name)):
                conn.execute(
                    """INSERT OR REPLACE INTO entity_i18n
                       (entity_id, lang, name, aliases, source_url, fetched_at, sha256)
                       VALUES (?, ?, ?, '[]', 'https://example.invalid/ota', ?, ?)""",
                    (eid, lang, loc_name, now_iso, _sha256_bytes(loc_name.encode("utf-8"))),
                )
                conn.execute(
                    """INSERT INTO catalog_entity_aliases
                       (catalog_entity_id, alias, locale, is_primary, verification_status)
                       VALUES (?, ?, ?, 1, 'verified')""",
                    (eid, loc_name, lang),
                )
                conn.execute(
                    """INSERT INTO catch_entity_aliases
                       (catch_entity_id, alias, locale, is_primary, verification_status)
                       VALUES (?, ?, ?, 1, 'verified')""",
                    (ceid, loc_name, lang),
                )
            conn.commit()
        finally:
            conn.close()
        return dst.read_bytes()


class _LocalOtaServer:
    """Real loopback HTTP server supporting ETag / 304 / 404 / 500 & request logging."""

    def __init__(self, routes: dict[str, tuple[int, bytes, str | None]]) -> None:
        self.routes = dict(routes)
        self.requests: list[tuple[str, str | None, int]] = []
        self._lock = threading.Lock()
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                inm = self.headers.get("If-None-Match")
                entry = server_ref.routes.get(self.path)
                if entry is None:
                    with server_ref._lock:
                        server_ref.requests.append((self.path, inm, 404))
                    self.send_response(404)
                    self.end_headers()
                    return
                status, body, etag = entry
                if status == 200 and etag and inm and inm.strip() == etag.strip():
                    with server_ref._lock:
                        server_ref.requests.append((self.path, inm, 304))
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                with server_ref._lock:
                    server_ref.requests.append((self.path, inm, status))
                self.send_response(status)
                if etag:
                    self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if status == 200:
                    self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = int(self._httpd.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> "_LocalOtaServer":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)


def _loopback_validator(url: object) -> str:
    clean = str(url or "").strip()
    if not clean.startswith("http://127.0.0.1:"):
        raise ValueError(f"test validator rejected {clean!r}")
    return clean


class OtaDataUpdaterTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="pep-ota-e2e-")
        self.tmp_root = Path(self._tmp.name)
        self.data_dir = self.tmp_root / "data"
        self.data_dir.mkdir(parents=True)
        self.packs_dir = self.tmp_root / "packs"
        self.packs_dir.mkdir(parents=True)
        self.base_manifest = build_lang_packs_manifest(
            ROOT,
            output_dir=self.packs_dir,
            version=APP_VERSION,
            build_zips=True,
        )
        self._prev_env = os.environ.get("PEP_HUD_DATA_DIR")
        os.environ["PEP_HUD_DATA_DIR"] = str(self.data_dir)
        clear_locale_cache()
        clear_active_catalog_cache()

    def tearDown(self) -> None:
        if self._prev_env is None:
            os.environ.pop("PEP_HUD_DATA_DIR", None)
        else:
            os.environ["PEP_HUD_DATA_DIR"] = self._prev_env
        clear_locale_cache()
        clear_active_catalog_cache()
        self._tmp.cleanup()

    def test_etag_304_caching_and_data_latest_priority(self) -> None:
        older_mf = json.loads(json.dumps(self.base_manifest))
        older_mf["manifest_revision"] = 20261229010000
        older_mf["generated_at"] = "2026-12-29T01:00:00Z"

        newer_mf = json.loads(json.dumps(self.base_manifest))
        newer_mf["manifest_revision"] = 20261229090000
        newer_mf["generated_at"] = "2026-12-29T09:00:00Z"

        routes = {
            "/data-latest/lang-packs-manifest.json": (
                200,
                json.dumps(newer_mf).encode("utf-8"),
                '"etag-data-latest-v1"',
            ),
            "/latest/lang-packs-manifest.json": (
                200,
                json.dumps(older_mf).encode("utf-8"),
                '"etag-latest-v1"',
            ),
        }
        with _LocalOtaServer(routes) as srv:
            urls = (
                ("data-latest", f"{srv.base_url}/data-latest/lang-packs-manifest.json"),
                ("latest", f"{srv.base_url}/latest/lang-packs-manifest.json"),
            )
            r1 = run_silent_ota_sync(
                data_dir=self.data_dir,
                manifest_urls=urls,
                url_validator=_loopback_validator,
            )
            self.assertEqual(r1.status, "up_to_date")
            self.assertEqual(r1.manifest_source, "data-latest")
            self.assertFalse(r1.any_updated)

            r2 = run_silent_ota_sync(
                data_dir=self.data_dir,
                manifest_urls=urls,
                url_validator=_loopback_validator,
            )
            self.assertEqual(r2.status, "not_modified")
            self.assertFalse(r2.any_updated)
            status_304s = [req for req in srv.requests if req[2] == 304 and req[1] == '"etag-data-latest-v1"']
            self.assertGreaterEqual(len(status_304s), 1)

            srv.routes.pop("/data-latest/lang-packs-manifest.json")
            r3 = run_silent_ota_sync(
                data_dir=self.data_dir,
                manifest_urls=urls,
                url_validator=_loopback_validator,
            )
            self.assertEqual(r3.manifest_source, "latest")
            self.assertIn(r3.status, ("up_to_date", "not_modified"))

    def test_silent_language_pack_ota_updates_only_installed_pack_and_refreshes_i18n(self) -> None:
        install_language_pack(
            "th",
            data_dir=self.data_dir,
            manifest=self.base_manifest,
            local_archives_dir=self.packs_dir,
        )
        th_json_path = lang_packs_dir(self.data_dir) / "locales" / "th.json"
        fresh_th_bytes = th_json_path.read_bytes()
        stale_data = json.loads(fresh_th_bytes.decode("utf-8"))
        stale_data["tabs"]["orders"]["value"] = "Orders"
        th_json_path.write_text(json.dumps(stale_data, ensure_ascii=False, indent=2), encoding="utf-8")
        state = load_installed_state(self.data_dir)
        state["installed_packs"]["th"]["sha256"] = "0" * 64
        save_installed_state(state, data_dir=self.data_dir)
        clear_locale_cache()
        self.assertEqual(t("tabs.orders", "th"), "Orders")

        th_archive = self.base_manifest["packs"]["th"]["archive"]
        th_zip_bytes = (self.packs_dir / th_archive).read_bytes()
        ja_archive = self.base_manifest["packs"]["ja"]["archive"]
        ja_zip_bytes = (self.packs_dir / ja_archive).read_bytes()

        remote_mf = json.loads(json.dumps(self.base_manifest))
        remote_mf.pop("catalog", None)
        routes = {
            "/data-latest/lang-packs-manifest.json": (
                200,
                json.dumps(remote_mf).encode("utf-8"),
                '"etag-th-v2"',
            ),
            f"/data-latest/{th_archive}": (200, th_zip_bytes, None),
            f"/data-latest/{ja_archive}": (200, ja_zip_bytes, None),
        }
        with _LocalOtaServer(routes) as srv:
            urls = (("data-latest", f"{srv.base_url}/data-latest/lang-packs-manifest.json"),)
            res = run_silent_ota_sync(
                data_dir=self.data_dir,
                manifest_urls=urls,
                url_validator=_loopback_validator,
            )
            self.assertEqual(res.status, "updated")
            self.assertEqual(res.updated_packs, ("th",))
            self.assertFalse(res.catalog_updated)
            self.assertNotEqual(t("tabs.orders", "th"), "Orders")
            self.assertTrue(any("\u0e00" <= ch <= "\u0e7f" for ch in t("tabs.orders", "th")))
            requested_paths = [r[0] for r in srv.requests]
            self.assertNotIn(f"/data-latest/{ja_archive}", requested_paths)

            srv.requests.clear()
            res2 = run_silent_ota_sync(
                data_dir=self.data_dir,
                manifest_urls=urls,
                url_validator=_loopback_validator,
            )
            self.assertEqual(res2.status, "not_modified")
            self.assertEqual(res2.updated_packs, ())
            self.assertNotIn(f"/data-latest/{th_archive}", [r[0] for r in srv.requests])

    def test_silent_catalog_ota_update_and_catch_panel_resolution(self) -> None:
        new_cid = "fish:star-event-dragonfish"
        vi_name = "Cá Rồng Sao Sự Kiện"
        en_name = "Star Event Dragonfish"
        th_name = "ปลาดาวอีเวนต์"

        self.assertEqual(resolve_active_catalog_path(self.data_dir), BUNDLED_CATALOG)
        with LocalDatabase.open_catalog(data_dir=self.data_dir) as db_before:
            rec_before = CatchPanelRecognizer(db_before, debounce_seconds=0.0, game_language="vi")
            ev_before = rec_before.recognize(
                CatchPanelFrame(
                    captured_at=datetime.now(timezone.utc),
                    frame_id="pre-ota",
                    roi=(0, 0, 200, 50),
                    panel_visible=True,
                    panel_changed=True,
                    ocr_text=vi_name,
                    ocr_confidence=0.98,
                    ownership=PanelOwnership.LOCAL_PLAYER,
                    ownership_evidence="single_line_local",
                ),
                debounce=False,
            )
            self.assertIsNone(ev_before.canonical_id)

        new_db_bytes = _build_event_catalog_bytes(new_cid, vi_name, en_name, th_name)
        new_db_sha = _sha256_bytes(new_db_bytes)
        cat_zip_bytes = _make_zip_bytes({"catalog.sqlite3": new_db_bytes})
        cat_zip_sha = _sha256_bytes(cat_zip_bytes)
        cat_archive = f"PEP-HUD-catalog-v{APP_VERSION}.zip"

        remote_mf = json.loads(json.dumps(self.base_manifest))
        remote_mf["catalog"] = {
            "archive": cat_archive,
            "size": len(cat_zip_bytes),
            "size_bytes": len(cat_zip_bytes),
            "installed_size": len(new_db_bytes),
            "sha256": cat_zip_sha,
            "db_sha256": new_db_sha,
            "catalog_version": f"{APP_VERSION}+event-2026-12-29",
            "schema_version": 3,
            "entity_count": 3780,
        }

        routes = {
            "/data-latest/lang-packs-manifest.json": (
                200,
                json.dumps(remote_mf).encode("utf-8"),
                '"etag-cat-v2"',
            ),
            f"/data-latest/{cat_archive}": (200, cat_zip_bytes, None),
        }
        with _LocalOtaServer(routes) as srv:
            urls = (("data-latest", f"{srv.base_url}/data-latest/lang-packs-manifest.json"),)
            res = run_silent_ota_sync(
                data_dir=self.data_dir,
                manifest_urls=urls,
                url_validator=_loopback_validator,
            )
            self.assertEqual(res.status, "updated")
            self.assertTrue(res.catalog_updated)
            self.assertEqual(res.catalog_version, f"{APP_VERSION}+event-2026-12-29")

            active_path = resolve_active_catalog_path(self.data_dir)
            self.assertEqual(active_path, ota_catalog_path(self.data_dir))
            self.assertTrue(ota_catalog_meta_path(self.data_dir).is_file())

            with LocalDatabase.open_catalog(data_dir=self.data_dir) as db_after:
                rec_after = CatchPanelRecognizer(db_after, debounce_seconds=0.0, game_language="vi")
                ev_after = rec_after.recognize(
                    CatchPanelFrame(
                        captured_at=datetime.now(timezone.utc),
                        frame_id="post-ota",
                        roi=(0, 0, 200, 50),
                        panel_visible=True,
                        panel_changed=True,
                        ocr_text=vi_name,
                        ocr_confidence=0.98,
                        ownership=PanelOwnership.LOCAL_PLAYER,
                        ownership_evidence="single_line_local",
                    ),
                    debounce=False,
                )
                self.assertEqual(ev_after.canonical_id, new_cid)

    def test_security_and_fail_closed_invariants(self) -> None:
        bad_urls = (
            ("evil", "https://evil.example.com/LongLeo287/PEP-HUD/releases/download/data-latest/lang-packs-manifest.json"),
            ("http", "http://github.com/LongLeo287/PEP-HUD/releases/download/data-latest/lang-packs-manifest.json"),
        )
        r_bad_host = run_silent_ota_sync(data_dir=self.data_dir, manifest_urls=bad_urls)
        self.assertEqual(r_bad_host.status, "offline")
        self.assertFalse(r_bad_host.any_updated)

        install_language_pack(
            "th",
            data_dir=self.data_dir,
            manifest=self.base_manifest,
            local_archives_dir=self.packs_dir,
        )
        th_json_path = lang_packs_dir(self.data_dir) / "locales" / "th.json"
        original_th_bytes = th_json_path.read_bytes()
        state = load_installed_state(self.data_dir)
        state["installed_packs"]["th"]["sha256"] = "1" * 64
        save_installed_state(state, data_dir=self.data_dir)

        corrupt_db_bytes = b"THIS IS NOT A VALID SQLITE DATABASE" * 100
        corrupt_cat_zip = _make_zip_bytes({"catalog.sqlite3": corrupt_db_bytes})
        corrupt_cat_sha = _sha256_bytes(corrupt_cat_zip)
        cat_archive = f"PEP-HUD-catalog-v{APP_VERSION}.zip"
        th_archive = self.base_manifest["packs"]["th"]["archive"]

        tampered_mf = json.loads(json.dumps(self.base_manifest))
        tampered_mf["catalog"] = {
            "archive": cat_archive,
            "size": len(corrupt_cat_zip),
            "size_bytes": len(corrupt_cat_zip),
            "installed_size": len(corrupt_db_bytes),
            "sha256": corrupt_cat_sha,
            "db_sha256": _sha256_bytes(corrupt_db_bytes),
            "catalog_version": "corrupt-test",
            "schema_version": 3,
            "entity_count": 3780,
        }
        routes = {
            "/data-latest/lang-packs-manifest.json": (200, json.dumps(tampered_mf).encode("utf-8"), None),
            f"/data-latest/{th_archive}": (200, b"tampered-zip-bytes", None),
            f"/data-latest/{cat_archive}": (200, corrupt_cat_zip, None),
        }
        with _LocalOtaServer(routes) as srv:
            urls = (("data-latest", f"{srv.base_url}/data-latest/lang-packs-manifest.json"),)
            r_sec = run_silent_ota_sync(
                data_dir=self.data_dir,
                manifest_urls=urls,
                url_validator=_loopback_validator,
            )
            self.assertFalse(r_sec.any_updated)
            self.assertEqual(th_json_path.read_bytes(), original_th_bytes)
            self.assertEqual(resolve_active_catalog_path(self.data_dir), BUNDLED_CATALOG)

        cat_dir = ota_catalog_path(self.data_dir).parent
        cat_dir.mkdir(parents=True, exist_ok=True)
        ota_catalog_path(self.data_dir).write_bytes(b"corrupt-on-disk")
        ota_catalog_meta_path(self.data_dir).write_text(
            json.dumps({"sha256": _sha256_bytes(b"corrupt-on-disk"), "schema_version": 3}),
            encoding="utf-8",
        )
        clear_active_catalog_cache()
        self.assertEqual(resolve_active_catalog_path(self.data_dir), BUNDLED_CATALOG)

        records: list[logging.LogRecord] = []

        class _CapHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                records.append(record)

        ota_logger = logging.getLogger("fishing_intelligence.ota_data_updater")
        cap = _CapHandler(level=logging.WARNING)
        ota_logger.addHandler(cap)
        try:
            with _LocalOtaServer({"/data-latest/lang-packs-manifest.json": (500, b"boom", None)}) as srv500:
                r500 = run_silent_ota_sync(
                    data_dir=self.data_dir,
                    manifest_urls=(("data-latest", f"{srv500.base_url}/data-latest/lang-packs-manifest.json"),),
                    url_validator=_loopback_validator,
                )
                self.assertEqual(r500.status, "offline")
                self.assertEqual(records, [], "Offline/HTTP 500 must NOT emit WARNING/ERROR logs")

            mf_no_cat = json.loads(json.dumps(self.base_manifest))
            mf_no_cat.pop("catalog", None)
            th_real_bytes = (self.packs_dir / th_archive).read_bytes()
            with _LocalOtaServer(
                {
                    "/data-latest/lang-packs-manifest.json": (200, json.dumps(mf_no_cat).encode("utf-8"), None),
                    f"/data-latest/{th_archive}": (200, th_real_bytes, None),
                }
            ) as srv_off:
                u_off = (("data-latest", f"{srv_off.base_url}/data-latest/lang-packs-manifest.json"),)
                r_dis = run_silent_ota_sync(
                    data_dir=self.data_dir,
                    auto_update_enabled=False,
                    manual=False,
                    manifest_urls=u_off,
                    url_validator=_loopback_validator,
                )
                self.assertEqual(r_dis.status, "disabled")
                self.assertEqual(srv_off.requests, [])

                r_man = run_silent_ota_sync(
                    data_dir=self.data_dir,
                    auto_update_enabled=False,
                    manual=True,
                    manifest_urls=u_off,
                    url_validator=_loopback_validator,
                )
                self.assertEqual(r_man.status, "updated")
                self.assertEqual(r_man.updated_packs, ("th",))
                self.assertGreaterEqual(len(srv_off.requests), 2)
        finally:
            ota_logger.removeHandler(cap)

    def test_running_overlay_live_hot_reload_on_ota_pack_and_catalog(self) -> None:
        new_cid = "fish:lunar-ota-koi"
        vi_name = "Cá Koi Ánh Trăng OTA"
        en_name = "Lunar OTA Koi"
        th_name = "ปลาคาร์พแสงจันทร์"

        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov.settings = OverlaySettings(language="vi", game_language="vi")
        ov.status_settings = OverlaySettings(language="vi", game_language="vi")
        ov._settings_store = None
        ov._status_settings_store = None
        ov._last_settings_stamp = {}
        ov._next_settings_check = 0.0
        ov._detected_game_language = None
        ov._resolve_data_dir = lambda: self.data_dir
        ov.reload_orders = lambda force=False: False
        ov._hot_reload_ocr_for_language = lambda lang, **kw: False
        ov._invalidate_all_layered_surfaces = lambda: None
        ov._refresh_ui_font_for_language = lambda lang: None
        ov._rerender_visible_surfaces_for_settings = lambda **kw: None
        ov._owned_hot_catalog_db = None

        with LocalDatabase(BUNDLED_CATALOG, read_only=True) as init_db:
            ov.catch_panel_recognizer = CatchPanelRecognizer(init_db, debounce_seconds=0.0, game_language="vi")
            ov.activity_banner_recognizer = ActivityBannerRecognizer(init_db, game_language="vi")

            ov._reload_settings(force=True)

            new_db_bytes = _build_event_catalog_bytes(new_cid, vi_name, en_name, th_name)
            cat_zip_bytes = _make_zip_bytes({"catalog.sqlite3": new_db_bytes})
            cat_archive = f"PEP-HUD-catalog-v{APP_VERSION}.zip"
            remote_mf = json.loads(json.dumps(self.base_manifest))
            remote_mf["catalog"] = {
                "archive": cat_archive,
                "size": len(cat_zip_bytes),
                "size_bytes": len(cat_zip_bytes),
                "installed_size": len(new_db_bytes),
                "sha256": _sha256_bytes(cat_zip_bytes),
                "db_sha256": _sha256_bytes(new_db_bytes),
                "catalog_version": f"{APP_VERSION}+live-hot-test",
                "schema_version": 3,
                "entity_count": 3780,
            }
            routes = {
                "/data-latest/lang-packs-manifest.json": (200, json.dumps(remote_mf).encode("utf-8"), None),
                f"/data-latest/{cat_archive}": (200, cat_zip_bytes, None),
            }
            with _LocalOtaServer(routes) as srv:
                res = run_silent_ota_sync(
                    data_dir=self.data_dir,
                    manifest_urls=(("data-latest", f"{srv.base_url}/data-latest/lang-packs-manifest.json"),),
                    url_validator=_loopback_validator,
                )
                self.assertTrue(res.catalog_updated)

            reloaded = ov._reload_settings(force=True)
            self.assertTrue(reloaded)
            self.assertIsNotNone(ov._owned_hot_catalog_db)
            self.assertIs(ov.catch_panel_recognizer.database, ov._owned_hot_catalog_db)
            self.assertIs(ov.activity_banner_recognizer.database, ov._owned_hot_catalog_db)

            try:
                ev = ov.catch_panel_recognizer.recognize(
                    CatchPanelFrame(
                        captured_at=datetime.now(timezone.utc),
                        frame_id="live-ota-hot",
                        roi=(0, 0, 200, 50),
                        panel_visible=True,
                        panel_changed=True,
                        ocr_text=vi_name,
                        ocr_confidence=0.98,
                        ownership=PanelOwnership.LOCAL_PLAYER,
                        ownership_evidence="single_line_local",
                    ),
                    debounce=False,
                )
                self.assertEqual(ev.canonical_id, new_cid)
            finally:
                if ov._owned_hot_catalog_db is not None:
                    ov._owned_hot_catalog_db.close()

    def test_settings_persistence_and_15_locale_ota_keys(self) -> None:
        store = OverlaySettingsStore(self.data_dir / "overlay-settings.json")
        self.assertTrue(store.load().auto_update_lang_packs)
        store.save(OverlaySettings(auto_update_lang_packs=False))
        self.assertFalse(store.load().auto_update_lang_packs)
        store.save(OverlaySettings(auto_update_lang_packs=True))
        self.assertTrue(store.load().auto_update_lang_packs)

        ota_keys = (
            "lang_packs.ota_auto_toggle",
            "lang_packs.ota_auto_desc",
            "lang_packs.ota_check_btn",
            "lang_packs.ota_checking",
            "lang_packs.ota_up_to_date",
            "lang_packs.ota_updated_packs",
            "lang_packs.ota_updated_catalog",
            "lang_packs.ota_updated_both",
            "lang_packs.ota_offline",
            "lang_packs.ota_disabled",
        )
        en_strings = load_locale_strings("en", locales_dir=ROOT / "fishing_intelligence" / "locales")
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code, locales_dir=ROOT / "fishing_intelligence" / "locales")
            for k in ota_keys:
                val = strings.get(k, "")
                self.assertTrue(val.strip(), f"Empty OTA key {k} in {code}")
                if code != "en":
                    self.assertNotEqual(val, en_strings[k], f"Untranslated English leak {k} in {code}")
                if code == "vi":
                    self.assertNotIn("chỉ đọc", val.casefold())
                    self.assertNotIn("đọc-only", val.casefold())


if __name__ == "__main__":
    unittest.main()
