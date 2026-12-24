# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Extract the reviewed factual subset from local HTTP responses, without network access."""
import argparse
from collections import Counter
import hashlib
import html
import json
from pathlib import Path
import re

from fishing_intelligence.database import LocalDatabase

REVISION = "2b015ab83f1c25aadb34371a2a337622d974c5dc"
PUBLIC = "https://raw.githubusercontent.com/devilr33f/CozyGameData/" + REVISION + "/"
SOURCES = {
    "BIdCfg.json": PUBLIC + "ExcelBinOutput/BIdCfg.json",
    "BItemCfg.json": PUBLIC + "ExcelBinOutput/BItemCfg.json",
    "BCodexCfg.json": PUBLIC + "ExcelBinOutput/BCodexCfg.json",
    "BCropPlantCfg.json": PUBLIC + "ExcelBinOutput/BCropPlantCfg.json",
    "BCropFruitCfg.json": PUBLIC + "ExcelBinOutput/BCropFruitCfg.json",
    "BFlowerDropCfg.json": PUBLIC + "ExcelBinOutput/BFlowerDropCfg.json",
    "BBeachShellCfg.json": PUBLIC + "ExcelBinOutput/BBeachShellCfg.json",
    "TextMapVI.json": PUBLIC + "TextMap/TextMapVI.json",
    "TextMapEN.json": PUBLIC + "TextMap/TextMapEN.json",
    "bugs.html": "https://petitplanetdb.wiki/bugs",
    "gwitems.html": "https://gamewith.ai/petitplanet/vi/items",
}


def extract(raw: Path, database):
    sources = {}

    def read(file):
        meta = json.loads((raw / (file + ".meta")).read_text("utf-8"))
        blob = (raw / file).read_bytes()
        if (meta["status"] != 200 or meta["url"] != SOURCES[file] or meta["final_url"] != meta["url"]
                or hashlib.sha256(blob).hexdigest() != meta["sha256"]):
            raise ValueError(f"Source mismatch for {file}")
        sources["review20-" + Path(file).stem] = {
            "url": meta["url"], "retrieved_at": meta["retrieved_at"], "sha256": meta["sha256"],
            "authority": "community", "revision": REVISION if file.endswith(".json") else meta["retrieved_at"],
            "redistribution": "Owner-local factual review only. Raw responses excluded from distribution.",
            "http_status": meta["status"], "content_type": meta["content_type"], "raw_file": file,
        }
        return json.loads(blob) if file.endswith(".json") else blob.decode("utf-8")

    vi, en = read("TextMapVI.json"), read("TextMapEN.json")
    names = {row[0] for row in database.connection.execute(
        "SELECT canonical_name FROM catalog_entities UNION SELECT alias FROM catalog_entity_aliases"
    )}
    item_counts = Counter(row["id"] for row in read("BItemCfg.json"))
    drops = read("BFlowerDropCfg.json")
    flower_ids = {i for row in drops for i in (row["id"], row["dropid"])}
    # Include non-inventory objects with matching names. They must remain visible to the review.
    identities = {}
    for row in read("BIdCfg.json"):
        key = str(row["textid_name"])
        if vi.get(key) in names or en.get(key) in names or row["id"] in flower_ids:
            item = row["id"]
            if item in identities:
                raise ValueError(f"Duplicate identity {item}")
            identities[item] = dict(textid_name=key, type=row.get("type"), vi=vi.get(key), en=en.get(key),
                                    item_rows=item_counts[item])
    crops = {row["seedid"]: row["fruitidlist"] for row in read("BCropPlantCfg.json")}
    fruits = read("BCropFruitCfg.json")
    crop_plants = {row["fruititemid"]: row["fruitplantid"] for row in fruits}
    flower_plants = {row["dropid"]: row["id"] for row in drops}
    if len(fruits) != len(crop_plants) or len(drops) != len(flower_plants):
        raise ValueError("Ambiguous crop or flower drop row")
    creatures = {row[0] for row in database.connection.execute(
        "SELECT game_item_id FROM catalog_entities WHERE active AND domain IN ('fish','insects','shore_creatures')"
    )}
    scientific = {}
    for entry in read("BCodexCfg.json"):
        item = entry["id"]
        if item in creatures:
            if item in scientific:
                raise ValueError(f"Ambiguous Codex entry {item}")
            key = str(entry["textid_scientificname"])
            scientific[item] = {"textid": key, "vi": vi.get(key), "en": en.get(key)}
    if creatures != scientific.keys():
        raise ValueError("Incomplete Codex evidence")
    beach = {row["id"]: row["materialid"] for row in read("BBeachShellCfg.json") if row["materialid"] in (30050, 30051)}
    gamewith = {}
    for key, label in re.findall(r'<a href="/petitplanet/vi/items/(\d+)">([^<]+)</a>', read("gwitems.html")):
        item = int(key)
        if item in identities:
            if identities[item]["vi"] != html.unescape(label):
                raise ValueError(f"GameWith and localized item names disagree for {item}")
            gamewith[item] = html.unescape(label)
    bugs = {}
    for key, row in re.findall(r'<tr [^>]*data-oid="([^"]+)"[^>]*>(.*?)</tr>', read("bugs.html"), re.S):
        cells = [html.unescape(re.sub(r"<[^>]+>", "", v)).strip() for v in re.findall(r"<td[^>]*>(.*?)</td>", row)]
        name, quality = cells[0], cells[3].split(" · ")[0]
        if name in bugs or quality not in {"Common", "Rare", "Stellar"}:
            raise ValueError(f"Unusable insect row {name}")
        bugs[name] = {"key": key, "quality": quality}
    if len(bugs) != 96 or len(crops) != 17:
        raise ValueError("Incomplete evidence capture")
    return {"schema": 1, "sources": sources, "identities": identities, "crops": crops, "beach": beach,
            "flower_plants": flower_plants, "crop_plants": crop_plants,
            "duplicate_items": sorted(i for i, count in item_counts.items() if count > 1),
            "insects": bugs, "gamewith": gamewith, "scientific": scientific,
            "common_term": {"textid": "1713561980", "vi": vi["1713561980"], "en": en["1713561980"]}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with LocalDatabase.open_catalog(args.catalog) as connection:
        data = extract(args.raw, connection)
    with args.output.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(data, file, ensure_ascii=False, sort_keys=True, indent=2)
        file.write("\n")
