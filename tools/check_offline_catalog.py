# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Exercise the installed catalog with socket operations disabled."""

from contextlib import redirect_stdout
import hashlib
import importlib
from importlib.metadata import distribution
import io
import json
from pathlib import Path
import socket
import sys
import tomllib
from zipfile import ZipFile


def deny_network(event, _arguments):
    if event.startswith("socket."):
        raise AssertionError(f"Offline catalog attempted a network operation: {event}")


def verify_installed_package(install: Path, wheel: Path, source: Path) -> None:
    """Check both sides of the archive, including modules missed by CLI help."""
    import fishing_intelligence

    package = "fishing_intelligence"
    installed = Path(fishing_intelligence.__file__).resolve().parent
    assert install in installed.parents, installed
    expected = {p.relative_to(source).as_posix() for p in (source / package).rglob("*.py")}
    actual = {p.relative_to(installed.parent).as_posix() for p in installed.rglob("*.py")}
    assert actual == expected, (expected - actual, actual - expected)
    with ZipFile(wheel) as archive:
        members = {name for name in archive.namelist() if name.endswith(".py")}
        assert members == expected, (expected - members, members - expected)
        for name in sorted(expected | {f"{package}/catalog_data/{file}" for file in
                                       ("catalog.sqlite3", "source-manifest.json")}):
            path = installed.parent / name
            digest = hashlib.sha256((source / name).read_bytes()).digest()
            assert hashlib.sha256(archive.read(name)).digest() == digest, f"wheel differs from source: {name}"
            assert hashlib.sha256(path.read_bytes()).digest() == digest, f"installed file differs: {name}"
            if name.endswith(".py"):
                module = name.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
                assert Path(importlib.import_module(module).__file__).resolve() == path, module

    metadata = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))
    dist = distribution("petit-planet-tools")
    assert install in Path(dist.locate_file("")).resolve().parents or install == Path(dist.locate_file("")).resolve()
    scripts = {entry.name: entry for entry in dist.entry_points if entry.group == "console_scripts"}
    assert {key: item.value for key, item in scripts.items()} == metadata["project"]["scripts"]
    for entry in scripts.values():
        assert callable(entry.load()), entry
    model_dir = install / "models" / "ocr"
    manifest = json.loads((model_dir / "manifest.json").read_text(encoding="utf-8"))
    for artifact in manifest["artifacts"].values():
        assert hashlib.sha256((model_dir / artifact["filename"]).read_bytes()).hexdigest() == artifact["sha256"]
    asset_dir = install / "assets"
    asset_manifest = json.loads((asset_dir / "manifest.json").read_text(encoding="utf-8"))
    for key, asset in asset_manifest["assets"].items():
        assert key != "font_vi_vn", "vi-vn.ttf must never be declared in wheel manifest"
        asset_path = asset_dir / asset["filename"]
        assert asset_path.is_file(), f"missing asset declared in wheel manifest: {asset['filename']}"
        assert asset_path.stat().st_size == asset["size_bytes"], key
        assert hashlib.sha256(asset_path.read_bytes()).hexdigest() == asset["sha256"], key
    print(f"PASS {len(expected)} source/wheel/install module hashes and imports, {len(scripts)} entry points, "
          "catalog and manifest byte equality, OCR model hashes, asset manifest hashes")


def main():
    sys.addaudithook(deny_network)
    try:
        socket.socket()
    except AssertionError:
        pass
    else:
        raise AssertionError("Network guard is inactive")

    from fishing_intelligence.catalog import main as catalog_main
    from fishing_intelligence.catalog_validation import validate_creature_catalog
    from fishing_intelligence.database import BUNDLED_CATALOG, SOURCE_MANIFEST, LocalDatabase

    install = Path(sys.argv[1]).resolve()
    if len(sys.argv) > 2:
        verify_installed_package(install, Path(sys.argv[2]), Path(sys.argv[3]).resolve())
    assert install in BUNDLED_CATALOG.parents
    assert not Path("petit_planet.sqlite3").exists()
    assert not Path("source-manifest.json").exists()
    manifest = json.loads(SOURCE_MANIFEST.read_text(encoding="utf-8"))
    assert hashlib.sha256(BUNDLED_CATALOG.read_bytes()).hexdigest() == manifest["catalog_sha256"]
    print("PASS catalog SHA-256", manifest["catalog_sha256"])

    cases = (
        ("fish", "BAY SALMON", "Cá Hồi Chinook", "shadow_size", "Bóng lớn"),
        ("flowers", "Bách Hợp Mây Tím", "Bách Hợp Mây Tím", "item_color", "Tím"),
        ("crops", "Cà Chua", "Cà Chua", "rank", "Thường"),
        ("shore_creatures", "Cua Pha Lê", "Cua Pha Lê", "appearance_place", "Vùng Triều"),
        ("wood", "Gỗ Ngân Hạnh", "Gỗ Ngân Hạnh", "rank", "1"),
        ("materials", "Nhựa Cây", "Nhựa Cây", "game_item_id", 30031),
        ("insects", "Kabuto Beetle", "Bọ Kabuto", "game_item_id", 44052),
        ("insects", "Bọ Kabuto", "Bọ Kabuto", "appearance_place", "Trên Cành Cây"),
        ("fruits", "Mận", "Mận", "sell_value", 2),
        ("weeds", "Yellow Wildgrass Clump", "Bụi Cỏ Dại Vàng", "game_item_id", None),
        ("event_items", "Mầm Luca", "Mầm Luca", "verification_status", "verified"),
        ("insects", "Ground Beetle", "Bọ Cánh Cứng Đất", "rarity", "q-grey"),
        ("flowers", "White Bellflower", "Hoa Chuông Trắng", "game_item_id", 50215),
        ("materials", "Thạch Anh", "Thạch Anh", "game_item_id", 30129),
        ("resource_nodes", "Mỏ Đá", "Mỏ Đá", "game_item_id", None),
    )
    with LocalDatabase.open_catalog() as database:
        assert database.schema_version == manifest["schema_version"]
        assert database.connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not database.connection.execute("PRAGMA foreign_key_check").fetchall()
        assert database.connection.execute("SELECT count(*) FROM catalog_field_provenance").fetchone()[0] > 10_000
        assert database.connection.execute("SELECT count(*) FROM source_snapshots").fetchone()[0] > 900
        assert database.connection.execute("SELECT count(*) FROM fishing_sessions").fetchone()[0] == 0
        checks = validate_creature_catalog(database.connection)
        assert not checks["issues"], checks["issues"]
        assert checks["unresolved_quality"] == []
        assert checks["gaps"]["insects"]["null:tier_color"] == 31
        assert database.connection.execute(
            "SELECT count(*) FROM catalog_conflicts WHERE resolution='unresolved'"
        ).fetchone()[0] == 0
        assert database.connection.execute(
            "SELECT count(*) FROM catalog_conflicts WHERE resolution='accepted_existing' AND length(resolution_reason)>0"
        ).fetchone()[0] == 67
    for domain, query, name, field, expected in cases:
        output = io.StringIO()
        with redirect_stdout(output):
            assert catalog_main(["--domain", domain, "--query", query, "--normalized"]) == 0
        selected = next(row for row in json.loads(output.getvalue())["query"] if row["canonical_name"] == name)
        assert selected[field] == expected, (name, field, selected[field])
    print("PASS installed catalog, source manifest, integrity and Vietnamese queries with sockets blocked")


if __name__ == "__main__":
    main()
