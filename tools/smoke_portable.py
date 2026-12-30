# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Smoke-test the unified PEP-HUD portable ZIP and all on-demand language pack ZIPs."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fishing_intelligence.i18n import APP_VERSION  # noqa: E402
from fishing_intelligence.lang_packs import (  # noqa: E402
    MANIFEST_FILENAME,
    delete_language_pack,
    install_language_pack,
    is_language_installed,
    validate_manifest,
)
from fishing_intelligence.updater import parse_sha256sums  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test unified PEP HUD portable build and language packs")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    args = parser.parse_args(argv)

    dist = args.dist.resolve()
    expected_pe_ver = f"{APP_VERSION}.0"
    sums_text = (dist / "SHA256SUMS.txt").read_text(encoding="utf-8")
    print("=== SHA256SUMS.txt ===")
    print(sums_text.strip())
    sums = parse_sha256sums(sums_text)

    manifest_path = dist / MANIFEST_FILENAME
    assert manifest_path.is_file(), f"missing {manifest_path}"
    manifest_sha = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    assert sums.get(MANIFEST_FILENAME) == manifest_sha, (MANIFEST_FILENAME, sums.get(MANIFEST_FILENAME), manifest_sha)
    manifest = validate_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))
    assert manifest["app_version"] == APP_VERSION, manifest["app_version"]
    assert len(manifest["languages"]) == 15, len(manifest["languages"])
    assert len(manifest["packs"]) == 16, len(manifest["packs"])

    print(f"\n=== VERIFYING {len(manifest['packs'])} LANGUAGE PACK ZIPS ===")
    for pid, pinfo in sorted(manifest["packs"].items()):
        lp_zip = dist / pinfo["archive"]
        assert lp_zip.is_file(), f"missing langpack archive: {lp_zip}"
        actual_sz = lp_zip.stat().st_size
        actual_sha = hashlib.sha256(lp_zip.read_bytes()).hexdigest()
        assert actual_sz == pinfo["size"], (pid, actual_sz, pinfo["size"])
        assert actual_sha == pinfo["sha256"], (pid, actual_sha, pinfo["sha256"])
        assert sums.get(lp_zip.name) == actual_sha, (lp_zip.name, sums.get(lp_zip.name), actual_sha)
        print(f"  PASS {lp_zip.name:44s} {actual_sz:10,d} B  ({actual_sz / (1024 * 1024):.2f} MiB)")

    cat_info = manifest.get("catalog")
    assert isinstance(cat_info, dict), "lang-packs-manifest.json missing 'catalog' block!"
    cat_zip = dist / cat_info["archive"]
    assert cat_zip.is_file(), f"missing OTA catalog archive: {cat_zip}"
    cat_sz = cat_zip.stat().st_size
    cat_sha = hashlib.sha256(cat_zip.read_bytes()).hexdigest()
    assert cat_sz == cat_info["size_bytes"], (cat_sz, cat_info["size_bytes"])
    assert cat_sha == cat_info["sha256"], (cat_sha, cat_info["sha256"])
    assert sums.get(cat_zip.name) == cat_sha, (cat_zip.name, sums.get(cat_zip.name), cat_sha)
    print(f"  PASS {cat_zip.name:44s} {cat_sz:10,d} B  ({cat_sz / (1024 * 1024):.2f} MiB) entities={cat_info['entity_count']}")

    zpath = dist / f"PEP-HUD-v{APP_VERSION}-win64-portable.zip"
    assert zpath.is_file(), f"missing unified portable ZIP: {zpath}"
    size_bytes = zpath.stat().st_size
    sha = hashlib.sha256(zpath.read_bytes()).hexdigest()
    assert sums.get(zpath.name) == sha, (zpath.name, sums.get(zpath.name), sha)
    print(f"\n=== SMOKE TEST: {zpath.name} ({size_bytes:,} bytes / {size_bytes / (1024 * 1024):.2f} MiB) ===")

    with tempfile.TemporaryDirectory(prefix="pep-smoke-unified-") as tmp:
        tmp_path = Path(tmp)
        with zipfile.ZipFile(zpath, "r") as zf:
            zf.extractall(tmp_path)
        exe = next(tmp_path.rglob("PEP-HUD.exe"))
        exe_dir = exe.parent
        unpacked_files = [p for p in exe_dir.rglob("*") if p.is_file()]
        unpacked_bytes = sum(p.stat().st_size for p in unpacked_files)
        print("Extracted EXE:", exe)
        print(
            f"Unpacked size: {unpacked_bytes:,} bytes "
            f"({unpacked_bytes / (1024 * 1024):.2f} MiB, {len(unpacked_files)} files)"
        )

        internal_dir = exe_dir / "_internal"
        if internal_dir.is_dir():
            rel_lower = [p.relative_to(internal_dir).as_posix().lower() for p in internal_dir.rglob("*") if p.is_file()]
            assert not any("opencv_videoio_ffmpeg" in r for r in rel_lower), "opencv_videoio_ffmpeg leaked!"
            assert not any("opencv_videoio_msmf" in r for r in rel_lower), "opencv_videoio_msmf leaked!"
            assert not any(r.startswith("pil/_avif") or "/_avif." in r for r in rel_lower), "PIL/_avif leaked!"
            assert not any(r.startswith("winrt/") or "/winrt/" in r for r in rel_lower), "unused winrt leaked!"
            assert not any(r.startswith("_tcl_data/tzdata/") for r in rel_lower), "unused _tcl_data/tzdata leaked!"
            assert not any(r.endswith("workbench.py") for r in rel_lower), "workbench.py leaked!"
            assert any(r.startswith("tzdata/zoneinfo/") for r in rel_lower), "tzdata IANA zoneinfo missing!"
            assert (internal_dir / MANIFEST_FILENAME).is_file(), "embedded lang-packs-manifest.json missing!"
            assert hashlib.sha256((internal_dir / MANIFEST_FILENAME).read_bytes()).hexdigest() == manifest_sha, (
                "embedded lang-packs-manifest.json does not match dist/lang-packs-manifest.json!"
            )

            loc_dir = internal_dir / "fishing_intelligence" / "locales"
            bundled_locales = sorted(p.name for p in loc_dir.glob("*.json"))
            expected_locales = sorted(
                f"{c}.json"
                for c in ("de", "en", "es", "fr", "id", "it", "ja", "ko", "pt", "ru", "th", "tr", "vi", "zh-CN", "zh-TW")
            )
            assert bundled_locales == expected_locales, f"Unexpected bundled locales: {bundled_locales}"

            ocr_dir = internal_dir / "models" / "ocr"
            bundled_onnx = sorted(p.name for p in ocr_dir.glob("*.onnx"))
            assert bundled_onnx == [
                "ch_PP-OCRv5_det_mobile.onnx",
                "latin_PP-OCRv5_rec_mobile.onnx",
            ], f"Unexpected bundled ONNX models: {bundled_onnx}"

        ps_expr = (
            f"(Get-Item -LiteralPath '{exe}').VersionInfo | "
            "Select-Object FileVersion,ProductVersion,ProductName,CompanyName,LegalCopyright,FileDescription | "
            "ConvertTo-Json -Compress"
        )
        pe_res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_expr],
            capture_output=True,
            text=True,
            check=True,
        )
        pe_info = json.loads(pe_res.stdout.strip())
        print("PE VersionInfo:", json.dumps(pe_info, ensure_ascii=False))
        assert pe_info["FileVersion"] == expected_pe_ver, pe_info
        assert pe_info["ProductVersion"] == expected_pe_ver, pe_info
        assert pe_info["CompanyName"] == "LongLeo", pe_info
        assert pe_info["ProductName"] == "PEP HUD", pe_info
        assert pe_info["LegalCopyright"] == "Copyright (c) 2026 LongLeo", pe_info

        clean_env = {
            k: v for k, v in os.environ.items()
            if k not in ("PEP_HUD_DATA_DIR", "PEP_HUD_EDITION", "PEP_HUD_PACKAGE_FLAVOR", "PETIT_PLANET_OCR_MODEL_DIR", "PETIT_PLANET_ASSET_ROOT")
        }

        ver = subprocess.run([str(exe), "--version"], cwd=tmp_path, env=clean_env, capture_output=True, text=True)
        print("--version rc:", ver.returncode, "stdout:", repr(ver.stdout.strip()))
        assert ver.returncode == 0, ver.stdout + ver.stderr
        assert f"PEP HUD {APP_VERSION} (unified)" in ver.stdout, ver.stdout

        chk = subprocess.run(
            [str(exe), "--self-check", "--verify-runtime"],
            cwd=tmp_path,
            env=clean_env,
            capture_output=True,
            text=True,
        )
        print("--self-check --verify-runtime rc:", chk.returncode)
        assert chk.returncode == 0, chk.stdout + chk.stderr
        report = json.loads(chk.stdout)
        print(json.dumps(report, ensure_ascii=False, indent=2))

        assert report["ok"] is True
        rt = report.get("runtime_checks") or {}
        assert rt.get("ok") is True, rt
        rt_checks = rt.get("checks") or {}
        for key in ("pillow", "cv2", "ocr", "tkinter", "https_updater", "i18n_15_locales"):
            assert rt_checks.get(key, {}).get("ok") is True, (key, rt_checks.get(key))
        i18n_chk = rt_checks["i18n_15_locales"]
        assert i18n_chk.get("count") == 15, i18n_chk
        assert i18n_chk.get("th_sample") and i18n_chk.get("th_sample") != "Daily Tasks", i18n_chk
        assert rt_checks["cv2"].get("opencl") is False, rt_checks["cv2"]
        assert int(rt_checks["cv2"].get("threads") or 0) == 1, rt_checks["cv2"]
        assert int(rt_checks["ocr"].get("inferences") or 0) >= 1, rt_checks["ocr"]
        rec_text = str(rt_checks["ocr"].get("recognized_text") or "").upper()
        assert "PEP" in rec_text and "2026" in rec_text, rt_checks["ocr"]
        assert report["version"] == APP_VERSION
        assert report["edition"] == "unified"
        assert report["frozen"] is True
        assert report["portable_beside_root"] is True
        assert report["uses_localappdata"] is False
        assert (exe_dir / "data").is_dir()
        assert (exe_dir / "data" / "overlay-settings.json").is_file()
        assert report["catalog"]["integrity_ok"] is True
        assert report["catalog"]["entities"] == 3791
        assert report["assets"]["font"] == "BeVietnamPro-Regular.ttf"
        assert report["assets"]["ico"] == "pep-hud.ico"
        assert report["assets"]["logo"] == "pep-hud-logo.png"
        assert report["assets"]["icons"] == 2524
        fonts_dir = exe_dir / "_internal" / "assets" / "fonts"
        if not fonts_dir.is_dir():
            fonts_dir = exe_dir / "assets" / "fonts"
        assert not (fonts_dir / "vi-vn.ttf").exists(), "vi-vn.ttf leaked!"
        assert not (fonts_dir / "NotoSansCJK-Regular.ttc").exists(), "CJK font leaked into unified base ZIP!"
        assert (fonts_dir / "BeVietnamPro-Regular.ttf").is_file()
        assert (fonts_dir / "BeVietnamPro-Medium.ttf").is_file()
        assert (fonts_dir / "NotoSans-Regular.ttf").is_file()
        assert (fonts_dir / "NotoSansThai-Regular.ttf").is_file()
        assert (fonts_dir / "OFL.txt").is_file()
        assert (fonts_dir / "OFL-Noto.txt").is_file()
        assert report["ocr"]["ok"] is True
        assert len(report["selectable_locales"]) == 15
        assert len(report["ocr"]["recognizers"]) == 1
        assert report["lang_packs"]["installed_languages"] == ["vi", "en"]

        portable_data = exe_dir / "data"
        install_language_pack("ja", data_dir=portable_data, manifest=manifest, local_archives_dir=dist)
        assert is_language_installed("ja", data_dir=portable_data, manifest=manifest)
        chk2 = subprocess.run(
            [str(exe), "--self-check"],
            cwd=tmp_path,
            env=clean_env,
            capture_output=True,
            text=True,
        )
        assert chk2.returncode == 0, chk2.stdout + chk2.stderr
        report2 = json.loads(chk2.stdout)
        assert "ja" in report2["lang_packs"]["installed_languages"], report2["lang_packs"]
        assert any(r.startswith("ch:") for r in report2["ocr"]["recognizers"]), report2["ocr"]
        delete_language_pack("ja", data_dir=portable_data, manifest=manifest)
        assert not is_language_installed("ja", data_dir=portable_data, manifest=manifest)

        print("PASS SMOKE TEST (unified portable + 16 language packs + dynamic install/delete)!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
