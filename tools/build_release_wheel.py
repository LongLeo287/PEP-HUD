# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Build from just the declared inputs, independent of cached build/lib and egg-info."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib


ROOT = Path(__file__).resolve().parent.parent


def _write_latin_manifest(src_manifest: Path, dst_manifest: Path) -> None:
    """Keep the wheel's assets/manifest.json aligned with its Latin-only bundled fonts."""
    data = json.loads(src_manifest.read_text(encoding="utf-8"))
    assets = data.get("assets")
    if isinstance(assets, dict):
        data["assets"] = {
            k: v for k, v in assets.items()
            if not (isinstance(v, dict) and v.get("kind") == "font" and v.get("edition") == "cjk")
        }
    dst_manifest.parent.mkdir(parents=True, exist_ok=True)
    dst_manifest.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build(output: Path) -> None:
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if any(output.glob("*.whl")):
        raise ValueError("A release requires a fresh wheel directory")
    metadata = ROOT / "pyproject.toml"
    setuptools = tomllib.loads(metadata.read_text(encoding="utf-8"))["tool"]["setuptools"]
    sources = [metadata, *(ROOT / "fishing_intelligence").rglob("*.py")]
    for package, files in setuptools["package-data"].items():
        for name in files:
            if any(ch in name for ch in "*?["):
                matched = sorted(p for p in (ROOT / package).glob(name) if p.is_file())
                if not matched:
                    raise FileNotFoundError(f"package-data pattern matched no files: {package}/{name}")
                sources.extend(matched)
            else:
                sources.append(ROOT / package / name)
    for files in setuptools["data-files"].values():
        for pattern in files:
            if any(ch in pattern for ch in "*?["):
                matched = sorted(p for p in ROOT.glob(pattern) if p.is_file())
                if not matched:
                    raise FileNotFoundError(f"data-files pattern matched no files: {pattern}")
                sources.extend(matched)
            else:
                sources.append(ROOT / pattern)

    with TemporaryDirectory(prefix="pep-wheel-") as directory:
        stage = Path(directory)
        for source in sources:
            rel = source.relative_to(ROOT)
            target = stage / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            if rel.as_posix() == "assets/manifest.json":
                _write_latin_manifest(source, target)
            else:
                shutil.copyfile(source, target)
        subprocess.run(
            [sys.executable, "-m", "pip", "wheel", ".", "--no-index", "--no-cache-dir",
             "--no-deps", "--no-build-isolation", "--wheel-dir", str(output)],
            cwd=stage, check=True,
        )
    wheel, = output.glob("petit_planet_tools-*.whl")
    print("Built clean wheel", wheel)


if __name__ == "__main__":
    build(Path(sys.argv[1]))
