# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless unit & integration tests for PEP HUD v1.0.4 Unified Portable & On-Demand Language Packs."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock
import zipfile

ROOT = Path(__file__).resolve().parent.parent

from fishing_intelligence.assets import resolve_font_asset
from fishing_intelligence.i18n import (
    APP_VERSION,
    DEFAULT_EDITION,
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    t,
    validate_all_locale_packs,
)
from fishing_intelligence.lang_packs import (
    ALL_OFFICIAL_LANGUAGES,
    BUILTIN_LANGUAGES,
    DOWNLOADABLE_LANGUAGES,
    DownloadProgress,
    LanguagePackActiveError,
    LanguagePackCancelledError,
    LanguagePackChecksumError,
    LanguagePackError,
    LanguagePackUnsafeArchiveError,
    build_lang_packs_manifest,
    delete_language_pack,
    fetch_remote_manifest,
    get_language_pack_status,
    install_language_pack,
    is_language_installed,
    lang_packs_dir,
    list_installed_languages,
    migrate_from_v103,
    release_download_base_url,
    release_latest_download_base_url,
    total_installed_disk_bytes,
    validate_lang_pack_url,
    validate_manifest,
)
from fishing_intelligence.ocr import OcrUnavailable, _verified_models
from fishing_intelligence.updater import apply_staged_update_files, match_edition_asset


class _FakeHttpResponse:
    def __init__(self, data: bytes) -> None:
        self._buf = io.BytesIO(data)

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestLangPacksV104Core(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._packs_tmp = tempfile.TemporaryDirectory(prefix="pep-v104-packs-")
        cls.packs_dir = Path(cls._packs_tmp.name)
        cls.manifest = build_lang_packs_manifest(
            ROOT,
            output_dir=cls.packs_dir,
            version=APP_VERSION,
            build_zips=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls._packs_tmp.cleanup()

    def test_manifest_schema_and_deduplication(self) -> None:
        self.assertEqual(APP_VERSION, "1.0.5")
        self.assertEqual(DEFAULT_EDITION, "unified")
        validated = validate_manifest(self.manifest)
        self.assertEqual(validated["schema_version"], 1)
        self.assertEqual(validated["app_version"], "1.0.5")
        self.assertEqual(tuple(validated["builtin_languages"]), ("vi", "en"))
        self.assertEqual(len(validated["languages"]), 15)
        self.assertEqual(len(validated["packs"]), 16)
        # Shared CJK OCR + font packs are referenced by zh-CN, zh-TW, ja (and ko shares cjk-font)
        for code in ("zh-CN", "zh-TW", "ja"):
            self.assertEqual(validated["languages"][code]["packs"], [code, "cjk-ocr", "cjk-font"])
        self.assertEqual(validated["languages"]["ko"]["packs"], ["ko", "ko-ocr", "cjk-font"])
        for pid, pinfo in validated["packs"].items():
            archive_path = self.packs_dir / pinfo["archive"]
            self.assertTrue(archive_path.is_file(), pid)
            self.assertEqual(archive_path.name, f"PEP-HUD-langpack-{pid}-v{APP_VERSION}.zip")
            self.assertEqual(archive_path.stat().st_size, pinfo["size"])
            actual_sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
            self.assertEqual(actual_sha, pinfo["sha256"])

    def test_install_progress_sha256_tamper_and_cancel_rollback(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-lp-inst-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            self.assertTrue(is_language_installed("vi", data_dir=data_dir, manifest=self.manifest))
            self.assertTrue(is_language_installed("en", data_dir=data_dir, manifest=self.manifest))
            self.assertFalse(is_language_installed("es", data_dir=data_dir, manifest=self.manifest))

            # 1. Tampered archive must fail closed with LanguagePackChecksumError and leave clean state
            bad_bytes = b"not-a-valid-pack-zip-tampered"

            def _tampered_opener(req):
                return _FakeHttpResponse(bad_bytes)

            with self.assertRaises(LanguagePackChecksumError):
                install_language_pack(
                    "es",
                    data_dir=data_dir,
                    manifest=self.manifest,
                    opener=_tampered_opener,
                )
            self.assertFalse(is_language_installed("es", data_dir=data_dir, manifest=self.manifest))
            lp_root = lang_packs_dir(data_dir)
            self.assertFalse(any(p.name.startswith(".staging-") for p in lp_root.glob("*")))

            # 2. Mid-download cancel rolls back cleanly
            es_zip_bytes = (self.packs_dir / self.manifest["packs"]["es"]["archive"]).read_bytes()
            cancel_ev = threading.Event()

            def _cancelling_opener(req):
                cancel_ev.set()
                return _FakeHttpResponse(es_zip_bytes)

            with self.assertRaises(LanguagePackCancelledError):
                install_language_pack(
                    "es",
                    data_dir=data_dir,
                    manifest=self.manifest,
                    opener=_cancelling_opener,
                    cancel_event=cancel_ev,
                )
            self.assertFalse(is_language_installed("es", data_dir=data_dir, manifest=self.manifest))
            self.assertFalse(any(p.name.startswith(".staging-") for p in lp_root.glob("*")))

            # 3. Valid HTTPS install emits downloading -> verifying -> installing -> done
            phases: list[str] = []

            def _valid_opener(req):
                fname = req.full_url.rsplit("/", 1)[-1]
                return _FakeHttpResponse((self.packs_dir / fname).read_bytes())

            st = install_language_pack(
                "es",
                data_dir=data_dir,
                manifest=self.manifest,
                opener=_valid_opener,
                progress_callback=lambda ph, dl, tot, pct: phases.append(ph),
            )
            self.assertTrue(st.installed)
            self.assertIn("downloading", phases)
            self.assertIn("verifying", phases)
            self.assertIn("installing", phases)
            self.assertEqual(phases[-1], "done")
            self.assertTrue((lp_root / "locales" / "es.json").is_file())
            self.assertFalse(any(p.name.startswith(".staging-") for p in lp_root.glob("*")))

    def test_zip_slip_and_forbidden_font_rejected(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-lp-slip-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            evil_zip = Path(tmp) / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../escape.txt", "pwned")
            evil_bytes = evil_zip.read_bytes()
            evil_sha = hashlib.sha256(evil_bytes).hexdigest()
            evil_manifest = json.loads(json.dumps(self.manifest))
            evil_manifest["packs"]["es"]["sha256"] = evil_sha
            evil_manifest["packs"]["es"]["size"] = len(evil_bytes)

            with self.assertRaises(LanguagePackUnsafeArchiveError):
                install_language_pack(
                    "es",
                    data_dir=data_dir,
                    manifest=evil_manifest,
                    opener=lambda _req: _FakeHttpResponse(evil_bytes),
                )
            self.assertFalse((data_dir / "escape.txt").exists())

    def test_reference_counted_shared_cjk_delete_and_active_protection(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-lp-ref-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()

            # Install ja (pulls ja + cjk-ocr + cjk-font)
            st_ja_before = get_language_pack_status("ja", data_dir=data_dir, manifest=self.manifest)
            self.assertGreater(st_ja_before.download_bytes, 20_000_000)
            install_language_pack("ja", data_dir=data_dir, manifest=self.manifest, local_archives_dir=self.packs_dir)
            self.assertTrue(is_language_installed("ja", data_dir=data_dir, manifest=self.manifest))

            # Now zh-CN only needs the tiny locale pack (~18 KB), NOT 22 MB!
            st_zh_before = get_language_pack_status("zh-CN", data_dir=data_dir, manifest=self.manifest)
            self.assertEqual(st_zh_before.missing_packs, ("zh-CN",))
            self.assertLess(st_zh_before.download_bytes, 100_000)
            install_language_pack("zh-CN", data_dir=data_dir, manifest=self.manifest, local_archives_dir=self.packs_dir)
            self.assertTrue(is_language_installed("zh-CN", data_dir=data_dir, manifest=self.manifest))

            lp_root = lang_packs_dir(data_dir)
            cjk_font_file = lp_root / "fonts" / "NotoSansCJK-Regular.ttc"
            cjk_ocr_file = lp_root / "ocr" / "ch_PP-OCRv5_rec_mobile.onnx"
            self.assertTrue(cjk_font_file.is_file())
            self.assertTrue(cjk_ocr_file.is_file())

            # Built-in vi/en cannot be deleted
            with self.assertRaises(Exception):
                delete_language_pack("vi", data_dir=data_dir, manifest=self.manifest)
            with self.assertRaises(Exception):
                delete_language_pack("en", data_dir=data_dir, manifest=self.manifest)

            # Active UI or Game language is protected unless force_switch=True
            with self.assertRaises(LanguagePackActiveError):
                delete_language_pack("ja", data_dir=data_dir, active_ui_language="ja", manifest=self.manifest)
            with self.assertRaises(LanguagePackActiveError):
                delete_language_pack("ja", data_dir=data_dir, active_game_language="ja", manifest=self.manifest)

            # Deleting ja retains shared cjk-ocr & cjk-font because zh-CN still references them!
            res1 = delete_language_pack("ja", data_dir=data_dir, active_ui_language="en", manifest=self.manifest)
            self.assertEqual(res1["removed_packs"], ["ja"])
            self.assertFalse((lp_root / "locales" / "ja.json").exists())
            self.assertTrue(cjk_font_file.is_file())
            self.assertTrue(cjk_ocr_file.is_file())
            self.assertTrue(is_language_installed("zh-CN", data_dir=data_dir, manifest=self.manifest))

            # Deleting zh-CN drops refcount to 0 and removes shared cjk-ocr & cjk-font cleanly!
            res2 = delete_language_pack("zh-CN", data_dir=data_dir, active_ui_language="en", manifest=self.manifest)
            self.assertCountEqual(res2["removed_packs"], ["zh-CN", "cjk-ocr", "cjk-font"])
            self.assertFalse(cjk_font_file.exists())
            self.assertFalse(cjk_ocr_file.exists())
            self.assertEqual(total_installed_disk_bytes(data_dir), 0)
            self.assertEqual(list_installed_languages(data_dir=data_dir, manifest=self.manifest), ("vi", "en"))

    def test_v103_latin_and_cjk_migration_local_and_pending_fallback(self) -> None:
        # Case A: v1.0.3 CJK app dir still has ja locale + ch OCR + NotoSansCJK font -> local migration!
        with tempfile.TemporaryDirectory(prefix="pep-mig-local-") as tmp:
            old_app = Path(tmp) / "v103_cjk"
            data_dir = old_app / "data"
            (old_app / "_internal" / "fishing_intelligence" / "locales").mkdir(parents=True)
            (old_app / "_internal" / "models" / "ocr").mkdir(parents=True)
            (old_app / "_internal" / "assets" / "fonts").mkdir(parents=True)
            data_dir.mkdir(parents=True)

            shutil.copy2(ROOT / "fishing_intelligence" / "locales" / "ja.json",
                         old_app / "_internal" / "fishing_intelligence" / "locales" / "ja.json")
            shutil.copy2(ROOT / "models" / "ocr" / "ch_PP-OCRv5_rec_mobile.onnx",
                         old_app / "_internal" / "models" / "ocr" / "ch_PP-OCRv5_rec_mobile.onnx")
            shutil.copy2(ROOT / "assets" / "fonts" / "NotoSansCJK-Regular.ttc",
                         old_app / "_internal" / "assets" / "fonts" / "NotoSansCJK-Regular.ttc")
            shutil.copy2(ROOT / "assets" / "fonts" / "OFL-Noto-CJK.txt",
                         old_app / "_internal" / "assets" / "fonts" / "OFL-Noto-CJK.txt")

            (data_dir / "overlay-settings.json").write_text(
                json.dumps({"language": "ja", "locale": "ja", "game_language": "ja", "edition": "cjk"}),
                encoding="utf-8",
            )

            report = migrate_from_v103(data_dir, old_app_root=old_app, manifest=self.manifest)
            self.assertEqual(report.migrated_locally, ("ja",))
            self.assertEqual(report.pending_download, ())
            self.assertIsNone(report.fallback_ui_language)
            self.assertTrue(is_language_installed("ja", data_dir=data_dir, manifest=self.manifest))

        # Case B: v1.0.3 Latin user with 'es' upgraded after _internal was already replaced -> queued + safe fallback
        with tempfile.TemporaryDirectory(prefix="pep-mig-pending-") as tmp:
            app_dir = Path(tmp) / "v104_unified"
            data_dir = app_dir / "data"
            data_dir.mkdir(parents=True)
            (data_dir / "overlay-settings.json").write_text(
                json.dumps({"language": "es", "locale": "es", "game_language": "es", "edition": "latin"}),
                encoding="utf-8",
            )
            report = migrate_from_v103(data_dir, old_app_root=app_dir, app_root=app_dir, manifest=self.manifest)
            self.assertEqual(report.migrated_locally, ())
            self.assertEqual(report.pending_download, ("es",))
            self.assertEqual(report.fallback_ui_language, "en")
            self.assertEqual(report.fallback_game_language, "auto")

        # Case C: updater.apply_staged_update_files pre-migrates before replacing files
        with tempfile.TemporaryDirectory(prefix="pep-mig-updater-") as tmp:
            old_app = Path(tmp) / "app"
            staged = Path(tmp) / "staged"
            (old_app / "_internal" / "fishing_intelligence" / "locales").mkdir(parents=True)
            (old_app / "data").mkdir(parents=True)
            staged.mkdir(parents=True)
            shutil.copy2(ROOT / "fishing_intelligence" / "locales" / "es.json",
                         old_app / "_internal" / "fishing_intelligence" / "locales" / "es.json")
            (old_app / "data" / "overlay-settings.json").write_text(
                json.dumps({"language": "es", "locale": "es", "edition": "latin"}),
                encoding="utf-8",
            )
            (staged / "PEP-HUD.exe").write_bytes(b"new-v104-exe")
            apply_staged_update_files(staged, old_app)
            self.assertTrue(is_language_installed("es", data_dir=old_app / "data", manifest=self.manifest))

    def test_dynamic_ocr_and_font_resolution_and_overlay_hot_reload(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-dyn-res-") as tmp:
            tmp_path = Path(tmp)
            data_dir = tmp_path / "data"
            data_dir.mkdir()
            # Minimal unified asset_root (BeVietnamPro ONLY, no CJK TTC)
            asset_root = tmp_path / "assets"
            (asset_root / "fonts").mkdir(parents=True)
            shutil.copy2(ROOT / "assets" / "manifest.json", asset_root / "manifest.json")
            shutil.copy2(ROOT / "assets" / "fonts" / "BeVietnamPro-Regular.ttf", asset_root / "fonts" / "BeVietnamPro-Regular.ttf")

            # Minimal unified model_dir (det + latin ONLY, full manifest)
            model_dir = tmp_path / "models_ocr"
            model_dir.mkdir()
            shutil.copy2(ROOT / "models" / "ocr" / "manifest.json", model_dir / "manifest.json")
            shutil.copy2(ROOT / "models" / "ocr" / "ch_PP-OCRv5_det_mobile.onnx", model_dir / "ch_PP-OCRv5_det_mobile.onnx")
            shutil.copy2(ROOT / "models" / "ocr" / "latin_PP-OCRv5_rec_mobile.onnx", model_dir / "latin_PP-OCRv5_rec_mobile.onnx")

            # Before installing 'ja': font falls back to BeVietnamPro; OCR for 'ja' raises OcrUnavailable
            font_before = resolve_font_asset(asset_root, locale="ja", data_dir=data_dir)
            self.assertIsNotNone(font_before)
            self.assertEqual(font_before.name, "BeVietnamPro-Regular.ttf")
            with self.assertRaises(OcrUnavailable):
                _verified_models(model_dir, "ja", data_dir=data_dir)

            # Install 'ja' into <data_dir>/lang_packs/
            install_language_pack("ja", data_dir=data_dir, manifest=self.manifest, local_archives_dir=self.packs_dir)

            # After installing 'ja': font dynamically resolves NotoSansCJK-Regular.ttc from lang_packs!
            font_after = resolve_font_asset(asset_root, locale="ja", data_dir=data_dir)
            self.assertIsNotNone(font_after)
            self.assertEqual(font_after.name, "NotoSansCJK-Regular.ttc")
            self.assertTrue(font_after.is_relative_to(lang_packs_dir(data_dir)))

            # And OCR dynamically verifies & resolves ch_PP-OCRv5_rec_mobile.onnx from lang_packs!
            paths, rec_lang = _verified_models(model_dir, "ja", data_dir=data_dir)
            self.assertEqual(rec_lang, "ch")
            self.assertEqual(paths["recognizer"].name, "ch_PP-OCRv5_rec_mobile.onnx")
            self.assertTrue(paths["recognizer"].is_relative_to(lang_packs_dir(data_dir)))

            # Verify DesktopOverlay._hot_reload_ocr_for_language swaps OCR provider live
            from fishing_intelligence.overlay import DesktopOverlay

            fake_old = SimpleNamespace(recognizer_language="latin")
            fake_new = SimpleNamespace(recognizer_language="ch", diagnostic="mock-ch")
            dummy_overlay = SimpleNamespace(
                observer=SimpleNamespace(_ocr=fake_old),
                catch_panel=SimpleNamespace(_ocr=fake_old),
                hud_metrics=SimpleNamespace(_ocr=fake_old),
                ownership_resolver=SimpleNamespace(_ocr=fake_old),
            )
            with mock.patch("fishing_intelligence.ocr.catch_panel_ocr_provider", return_value=fake_new) as m_prov:
                reloaded = DesktopOverlay._hot_reload_ocr_for_language(dummy_overlay, "ja", data_dir=data_dir)
            self.assertTrue(reloaded)
            m_prov.assert_called_once()
            self.assertIs(dummy_overlay.observer._ocr, fake_new)
            self.assertIs(dummy_overlay.catch_panel._ocr, fake_new)
            self.assertIs(dummy_overlay.hud_metrics._ocr, fake_new)
            self.assertIs(dummy_overlay.ownership_resolver._ocr, fake_new)

    def test_updater_matches_unified_v104_and_excludes_langpacks(self) -> None:
        assets = [
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/SHA256SUMS.txt",
                "size": 1024,
            },
            {
                "name": "lang-packs-manifest.json",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/lang-packs-manifest.json",
                "size": 8192,
            },
            {
                "name": "PEP-HUD-langpack-cjk-font-v1.0.4.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/PEP-HUD-langpack-cjk-font-v1.0.4.zip",
                "size": 15_000_000,
            },
            {
                "name": "PEP-HUD-langpack-ja-v1.0.4.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/PEP-HUD-langpack-ja-v1.0.4.zip",
                "size": 18_000,
            },
            {
                "name": "PEP-HUD-v1.0.4-win64-portable.zip",
                "browser_download_url": "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/PEP-HUD-v1.0.4-win64-portable.zip",
                "size": 95_000_000,
            },
        ]
        for ed in ("unified", "latin", "cjk"):
            matched = match_edition_asset(assets, ed)
            self.assertIsNotNone(matched, ed)
            self.assertEqual(matched.name, "PEP-HUD-v1.0.4-win64-portable.zip")

    def test_locale_parity_and_zero_vietnamese_leaks_across_15_locales(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        vi_markers = ("Quản lý gói ngôn ngữ", "Tích hợp sẵn", "Dung lượng đã dùng", "Chuyển & Xóa")
        new_keys = (
            "app.edition_unified",
            "settings.nav_lang_packs",
            "settings.subtitle_lang_packs",
            "lang_packs.manager_title",
            "lang_packs.section_builtin",
            "lang_packs.section_installed",
            "lang_packs.section_available",
            "lang_packs.download_btn",
            "lang_packs.delete_btn",
        )
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            for key in new_keys:
                val = strings.get(key, "")
                self.assertTrue(val and val != key, f"missing {key} in {code}")
                if code != "vi":
                    for vm in vi_markers:
                        self.assertNotIn(vm, val, f"Vietnamese leak {vm!r} in {code}.{key}")

    def test_multitier_fallback_owasp_allowlist_and_frozen_guard(self) -> None:
        from urllib.error import HTTPError

        # 1. OWASP HTTPS allowlist checks
        self.assertEqual(
            validate_lang_pack_url(f"{release_download_base_url(APP_VERSION)}/lang-packs-manifest.json"),
            f"{release_download_base_url(APP_VERSION)}/lang-packs-manifest.json",
        )
        self.assertEqual(
            validate_lang_pack_url(f"{release_latest_download_base_url()}/lang-packs-manifest.json"),
            f"{release_latest_download_base_url()}/lang-packs-manifest.json",
        )
        self.assertTrue(validate_lang_pack_url("https://objects.githubusercontent.com/github-production-release-asset/foo.zip"))
        for bad_url in (
            "http://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/es.zip",
            "https://evil.example.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/es.zip",
            "https://user:pass@github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/es.zip",
            "https://github.com/OtherOwner/PEP-HUD/releases/download/v1.0.4/es.zip",
            "https://github.com/LongLeo287/PEP-HUD/releases/download/v1.0.4/../secret.zip",
        ):
            with self.assertRaises(LanguagePackError):
                validate_lang_pack_url(bad_url)

        # 2. Tier 1 (404) -> Tier 2 (/releases/latest/download/) succeeds for manifest + pack
        requested_urls: list[str] = []

        def _tier2_opener(req):
            url = req.full_url
            requested_urls.append(url)
            if "/releases/download/" in url:
                raise HTTPError(url, 404, "Not Found", {}, None)
            fname = url.rsplit("/", 1)[-1]
            if fname == "lang-packs-manifest.json":
                return _FakeHttpResponse(json.dumps(self.manifest).encode("utf-8"))
            return _FakeHttpResponse((self.packs_dir / fname).read_bytes())

        with tempfile.TemporaryDirectory(prefix="pep-lp-tier2-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            mf_t2 = fetch_remote_manifest(opener=_tier2_opener, cache_data_dir=data_dir)
            self.assertIsNotNone(mf_t2)
            self.assertTrue(any("/releases/download/" in u for u in requested_urls))
            self.assertTrue(any("/releases/latest/download/" in u for u in requested_urls))
            st_t2 = install_language_pack("fr", data_dir=data_dir, manifest=mf_t2, opener=_tier2_opener)
            self.assertTrue(st_t2.installed)

        # 3. Tier 1 & Tier 2 return 404 -> Unfrozen dev falls back to local dist/ (with full SHA-256 + SafeArchive + progress)
        def _always_404_opener(req):
            raise HTTPError(req.full_url, 404, "Not Found", {}, None)

        hashless_manifest = build_lang_packs_manifest(ROOT, version=APP_VERSION, build_zips=False)
        self.assertEqual(hashless_manifest["packs"]["de"]["sha256"], "")

        with tempfile.TemporaryDirectory(prefix="pep-lp-tier3-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            details: list[DownloadProgress] = []
            with mock.patch("fishing_intelligence.lang_packs._unfrozen_dev_dist_dir", return_value=self.packs_dir):
                st_dev = install_language_pack(
                    "de",
                    data_dir=data_dir,
                    manifest=hashless_manifest,
                    opener=_always_404_opener,
                    progress_detail_callback=details.append,
                )
            self.assertTrue(st_dev.installed)
            self.assertTrue(any(d.stage == "downloading" for d in details))
            self.assertEqual(details[-1].stage, "done")
            res = delete_language_pack("de", data_dir=data_dir)
            self.assertEqual(res["deleted_language"], "de")
            self.assertFalse(is_language_installed("de", data_dir=data_dir, manifest=self.manifest))

        # 4. Frozen production build (sys.frozen = True) NEVER falls back to local dist/
        with tempfile.TemporaryDirectory(prefix="pep-lp-frozen-") as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            with mock.patch.object(sys, "frozen", True, create=True):
                with self.assertRaises(LanguagePackError):
                    install_language_pack(
                        "it",
                        data_dir=data_dir,
                        manifest=self.manifest,
                        opener=_always_404_opener,
                    )
            self.assertFalse(is_language_installed("it", data_dir=data_dir, manifest=self.manifest))


if __name__ == "__main__":
    unittest.main()
