# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Smoke-test both built PEP-HUD portable ZIP editions from isolated temp dirs."""

from __future__ import annotations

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
from fishing_intelligence.updater import parse_sha256sums  # noqa: E402


def main() -> int:
    dist = ROOT / "dist"
    expected_pe_ver = f"{APP_VERSION}.0"
    sums_text = (dist / "SHA256SUMS.txt").read_text(encoding="utf-8")
    print("=== dist/SHA256SUMS.txt ===")
    print(sums_text.strip())
    sums = parse_sha256sums(sums_text)

    for edition in ("latin", "cjk"):
        zpath = dist / f"PEP-HUD-v{APP_VERSION}-win64-{edition}-portable.zip"
        size_bytes = zpath.stat().st_size
        sha = hashlib.sha256(zpath.read_bytes()).hexdigest()
        assert sums.get(zpath.name) == sha, (zpath.name, sums.get(zpath.name), sha)
        print(f"\n=== SMOKE TEST: {zpath.name} ({size_bytes:,} bytes / {size_bytes / (1024 * 1024):.2f} MiB) ===")

        with tempfile.TemporaryDirectory(prefix=f"pep-smoke-{edition}-") as tmp:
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

            # Verify strictly trimmed standalone codecs and dead legacy modules are absent
            internal_dir = exe_dir / "_internal"
            if internal_dir.is_dir():
                rel_lower = [p.relative_to(internal_dir).as_posix().lower() for p in internal_dir.rglob("*") if p.is_file()]
                assert not any("opencv_videoio_ffmpeg" in r for r in rel_lower), "opencv_videoio_ffmpeg leaked!"
                assert not any(r.startswith("pil/_avif") or "/_avif." in r for r in rel_lower), "PIL/_avif leaked!"
                assert not any(r.startswith("pil/_webp") or "/_webp." in r for r in rel_lower), "PIL/_webp leaked!"
                assert not any(r.endswith("workbench.py") for r in rel_lower), "workbench.py leaked!"
                assert any(r.startswith("tzdata/zoneinfo/") for r in rel_lower), "tzdata IANA zoneinfo missing from portable bundle!"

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
                if k not in ("PEP_HUD_DATA_DIR", "PEP_HUD_EDITION", "PETIT_PLANET_OCR_MODEL_DIR", "PETIT_PLANET_ASSET_ROOT")
            }

            ver = subprocess.run([str(exe), "--version"], cwd=tmp_path, env=clean_env, capture_output=True, text=True)
            print("--version rc:", ver.returncode, "stdout:", repr(ver.stdout.strip()))
            assert ver.returncode == 0, ver.stdout + ver.stderr
            assert f"PEP HUD {APP_VERSION} ({edition})" in ver.stdout, ver.stdout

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
            for key in ("pillow", "cv2", "ocr", "tkinter", "https_updater"):
                assert rt_checks.get(key, {}).get("ok") is True, (edition, key, rt_checks.get(key))
            assert int(rt_checks["ocr"].get("inferences") or 0) >= 1, rt_checks["ocr"]
            rec_text = str(rt_checks["ocr"].get("recognized_text") or "").upper()
            assert "PEP" in rec_text and "2026" in rec_text, rt_checks["ocr"]
            assert report["version"] == APP_VERSION
            assert report["edition"] == edition
            assert report["frozen"] is True
            assert report["portable_beside_root"] is True
            assert report["uses_localappdata"] is False
            assert (exe_dir / "data").is_dir()
            assert (exe_dir / "data" / "overlay-settings.json").is_file()
            assert report["catalog"]["integrity_ok"] is True
            assert report["catalog"]["entities"] == 3779
            assert report["assets"]["font"] == "BeVietnamPro-Regular.ttf"
            assert report["assets"]["ico"] == "pep-hud.ico"
            assert report["assets"]["logo"] == "pep-hud-logo.png"
            assert report["assets"]["icons"] == 2474
            fonts_dir = exe_dir / "_internal" / "assets" / "fonts"
            if not fonts_dir.is_dir():
                fonts_dir = exe_dir / "assets" / "fonts"
            assert not (fonts_dir / "vi-vn.ttf").exists(), f"vi-vn.ttf leaked into {edition}!"
            assert (fonts_dir / "BeVietnamPro-Regular.ttf").is_file()
            assert (fonts_dir / "OFL.txt").is_file()
            assert report["ocr"]["ok"] is True
            if edition == "latin":
                assert len(report["selectable_locales"]) == 9
                assert len(report["ocr"]["recognizers"]) == 1
                assert not (fonts_dir / "NotoSansCJK-Regular.ttc").exists(), "CJK font leaked into Latin!"
            else:
                assert len(report["selectable_locales"]) == 6
                assert len(report["ocr"]["recognizers"]) == 4
                for req_font in ("NotoSans-Regular.ttf", "NotoSansThai-Regular.ttf", "NotoSansCJK-Regular.ttc",
                                 "OFL-Noto.txt", "OFL-Noto-CJK.txt"):
                    assert (fonts_dir / req_font).is_file(), f"missing {req_font} in CJK build"
            print(f"PASS SMOKE TEST ({edition})!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
