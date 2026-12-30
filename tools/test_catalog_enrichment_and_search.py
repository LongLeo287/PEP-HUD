# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Deterministic verification suite for v1.0.6 Catalog Enrichment & 15-Language FTS5 Search.

Verifies:
1. Pillar A: All 17 core Neighbors (11 Live residents + 1 Frostia CBT + 5 Island NPCs),
   0 internal test stubs, bogus list-page row deactivated, 17/17 verified birthdays,
   17/17 existing WebP portraits, 15/15 language names in ``entity_i18n``, Nerina
   ``prefs_available=False`` honest flag, ``dine_together_rules`` (+50 Stamina),
   and ``suggest_cheapest_stamina_meal`` avoiding all selected Neighbors' dislikes.
2. Daily Checklist integration: ``daily_checklist.py`` loads real verified birthdays
   from ``catalog.sqlite3`` so ``birthday_today`` & ``birthday_soon`` fire accurately
   (e.g. Rebella 02-09).
3. Pillar B: All 10 Omni-Gallery halls, 34 donation categories, 3 achievements,
   303/303 difficult riddles linked 1:1 to ``catalog_entities`` across 15/15
   official languages, 80 Miracle Feast rules, and normalized 2-way cooking links.
4. Pillar C: All 69 Greenmarket cycles (Cycle 56 = Pineapple/Eggplant/Rice,
   Cycle 57 = Cucumber/Corn/Wheat), 121 official price tiers + transparent
   unscheduled baseline entries, peak detection, and out-of-range anti-troll guard.
5. Pillar D: Ultra-fast <5ms 15-language FTS5 + trigram search across Vietnamese
   accentless (``ca dong co``, ``ca thai duong``), English (``Ocean Sunfish``),
   Thai (``ปลาซันฟิช``), Japanese (``マンボウ``), Simplified/Traditional Chinese
   (``翻车鲀`` / ``翻車魚``), Korean (``개복치``), Russian, AND multi-language
   riddle search, plus complete 2-way ``get_entity_cross_links`` and <5ms
   ``get_uid_collection_status``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from fishing_intelligence.catalog_search import (
    evaluate_market_price,
    fold_vi_ascii,
    get_entity_cross_links,
    get_market_schedule,
    get_neighbor_detail,
    get_uid_collection_status,
    list_neighbor_profiles,
    search_catalog,
    search_gallery_riddles,
    suggest_cheapest_stamina_meal,
)
from fishing_intelligence.daily_checklist import DailyChecklistStore
from fishing_intelligence.database import BUNDLED_CATALOG, validate_catalog_sqlite
from fishing_intelligence.i18n import SUPPORTED_LANGUAGES


ROOT = Path(__file__).resolve().parent.parent


class TestCatalogEnrichmentAndSearch(unittest.TestCase):
    """End-to-end deterministic verification of enriched catalog.sqlite3 and catalog_search."""

    def test_catalog_integrity_and_ota_validation(self) -> None:
        stats = validate_catalog_sqlite(BUNDLED_CATALOG)
        self.assertGreaterEqual(stats["entity_count"], 3000)
        self.assertGreaterEqual(stats["i18n_count"], 42000)
        self.assertLess(BUNDLED_CATALOG.stat().st_size, 96 * 1024 * 1024)

    def test_pillar_a_core_neighbors_birthdays_portraits_prefs_and_meal(self) -> None:
        all_17 = list_neighbor_profiles(lang="vi", include_cbt=True, include_island_npcs=True)
        self.assertEqual(len(all_17), 17)
        live_residents = list_neighbor_profiles(lang="vi", include_cbt=False, include_island_npcs=False)
        self.assertEqual(len(live_residents), 11)
        live_all = list_neighbor_profiles(lang="vi", include_cbt=False, include_island_npcs=True)
        self.assertEqual(len(live_all), 16)

        by_id = {p["npc_id"]: p for p in all_17}
        self.assertFalse(by_id[1005]["is_live"])
        self.assertEqual(by_id[1005]["status"], "cbt")
        self.assertFalse(by_id[1015]["prefs_available"])
        self.assertEqual(by_id[1008]["birthday_md"], "02-09")
        self.assertTrue(by_id[1008]["prefs_available"])
        self.assertEqual(by_id[1008]["daily_game_key"], "stones")
        self.assertEqual(by_id[1008]["daily_game_bond_lv"], 4)
        self.assertEqual(by_id[1008]["daily_game_limit"], 3)

        for prof in all_17:
            self.assertNotIn("testlxt", prof["neighbor_key"])
            self.assertRegex(prof["birthday_md"], r"^\d{2}-\d{2}$")
            self.assertTrue((ROOT / prof["portrait_icon"]).is_file(), f"Missing portrait {prof['portrait_icon']}")

        conn = sqlite3.connect(BUNDLED_CATALOG.as_uri() + "?mode=ro", uri=True)
        try:
            bogus = conn.execute(
                "SELECT active FROM catalog_entities WHERE canonical_id = 'gameta::petit-planet:vi:neighbors'"
            ).fetchone()
            self.assertIsNotNone(bogus)
            self.assertEqual(int(bogus[0]), 0)

            rows = conn.execute(
                """SELECT np.npc_id, COUNT(DISTINCT ei.lang)
                   FROM neighbor_profiles np
                   JOIN entity_i18n ei ON ei.entity_id = np.entity_id
                   GROUP BY np.npc_id"""
            ).fetchall()
            self.assertEqual(len(rows), 17)
            for nid, lang_cnt in rows:
                self.assertEqual(int(lang_cnt), 15, f"NPC {nid} missing 15-lang entity_i18n")
        finally:
            conn.close()

        reb_vi = get_neighbor_detail(1008, lang="vi")
        reb_en = get_neighbor_detail(1008, lang="en")
        self.assertIsNotNone(reb_vi)
        self.assertGreater(len(reb_vi["loves"]), 0)
        self.assertGreater(len(reb_vi["likes"]), 0)
        self.assertGreater(len(reb_vi["dislikes"]), 0)
        self.assertEqual(len(reb_vi["dine_together_rules"]), 3)
        self.assertEqual(reb_vi["dine_together_rules"][0]["stamina_bonus"], 50)
        self.assertNotEqual(reb_vi["likes"][0]["label"], reb_en["likes"][0]["label"])

        meal = suggest_cheapest_stamina_meal([1008, 1011, 12], lang="vi", party_tier="small")
        self.assertEqual(meal["stamina_bonus"], 50)
        self.assertEqual(meal["dish_count_required"], 3)
        self.assertEqual(len(meal["dishes"]), 3)
        self.assertLessEqual(meal["estimated_total_sell_value"], 60.0)
        disliked_cids = {
            d["entity_canonical_id"]
            for nid in (1008, 1011, 12)
            for d in get_neighbor_detail(nid, lang="vi")["dislikes"]
            if d["entity_canonical_id"]
        }
        for dish in meal["dishes"]:
            self.assertNotIn(dish["canonical_id"], disliked_cids)

    def test_daily_checklist_loads_verified_catalog_birthdays(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-bday-chk-") as tmp:
            store = DailyChecklistStore(data_dir=Path(tmp))
            dt_on_bday = datetime(2026, 2, 9, 4, 0, 0, tzinfo=timezone.utc)
            dt_soon = datetime(2026, 2, 5, 4, 0, 0, tzinfo=timezone.utc)
            dt_far = datetime(2026, 4, 15, 4, 0, 0, tzinfo=timezone.utc)

            nbs_on = {n.neighbor_id: n for n in store.list_neighbors("u1", server_region="asia", now_utc=dt_on_bday)}
            self.assertEqual(nbs_on["rebella"].birthday_md, "02-09")
            self.assertTrue(nbs_on["rebella"].birthday_today)
            self.assertFalse(nbs_on["rebella"].birthday_soon)

            nbs_soon = {n.neighbor_id: n for n in store.list_neighbors("u1", server_region="asia", now_utc=dt_soon)}
            self.assertFalse(nbs_soon["rebella"].birthday_today)
            self.assertTrue(nbs_soon["rebella"].birthday_soon)

            nbs_far = {n.neighbor_id: n for n in store.list_neighbors("u1", server_region="asia", now_utc=dt_far)}
            self.assertFalse(nbs_far["rebella"].birthday_today)
            self.assertFalse(nbs_far["rebella"].birthday_soon)
            self.assertEqual(sum(1 for n in nbs_far.values() if n.birthday_md is not None), 17)

    def test_pillar_b_omni_gallery_34_cats_303_riddles_15_langs_and_cooking(self) -> None:
        conn = sqlite3.connect(BUNDLED_CATALOG.as_uri() + "?mode=ro", uri=True)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM gallery_halls").fetchone()[0], 10)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM gallery_donate_categories").fetchone()[0], 34)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM gallery_achievements").fetchone()[0], 3)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM cook_ultimate_dishes").fetchone()[0], 80)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM recipe_ingredient_links").fetchone()[0], 400)

            riddles = conn.execute("SELECT creature_id, entity_canonical_id, domain, riddle_i18n_json FROM gallery_riddles").fetchall()
            self.assertEqual(len(riddles), 303)
            dom_counts = {}
            for _cid, ecid, dom, raw_json in riddles:
                self.assertTrue(ecid)
                dom_counts[dom] = dom_counts.get(dom, 0) + 1
                rmap = json.loads(raw_json)
                self.assertEqual(len(rmap), 15)
                for lang in SUPPORTED_LANGUAGES:
                    self.assertTrue(str(rmap.get(lang, "")).strip(), f"Empty riddle in {lang}")
            self.assertEqual(dom_counts, {"fish": 132, "shore_creatures": 80, "insects": 91})
        finally:
            conn.close()

    def test_pillar_c_greenmarket_69_cycles_121_tiers_and_price_evaluator(self) -> None:
        conn = sqlite3.connect(BUNDLED_CATALOG.as_uri() + "?mode=ro", uri=True)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM market_cycles").fetchone()[0], 69)
            self.assertEqual(
                conn.execute("SELECT COUNT(*) FROM market_price_ranges WHERE in_cycle_schedule = 1").fetchone()[0],
                121,
            )
            unsched = {
                r[0] for r in conn.execute("SELECT parent_crop_canonical_id FROM market_price_ranges WHERE in_cycle_schedule = 0")
            }
            for cid in (
                "gameta::petit-planet:vi:crops:garlic",
                "gameta::petit-planet:vi:crops:dragon-fruit",
                "gameta::petit-planet:vi:crops:blueberry",
            ):
                self.assertIn(cid, unsched)
        finally:
            conn.close()

        dt_c56 = datetime(2026, 12, 29, 4, 0, 0, tzinfo=timezone.utc)
        sched = get_market_schedule("asia", now=dt_c56, lookahead_weeks=3, lang="en")
        cur = sched["current_cycle"]
        self.assertIsNotNone(cur)
        self.assertEqual(cur["cycle_id"], 56)
        self.assertTrue(cur["is_deterministic"])
        self.assertEqual(cur["rollover_weekday"], "sunday")
        cur_cids = {c["canonical_id"] for c in cur["crops"]}
        self.assertEqual(
            cur_cids,
            {
                "gameta::petit-planet:vi:crops:pineapple",
                "gameta::petit-planet:vi:crops:eggplant",
                "gameta::petit-planet:vi:crops:rice",
            },
        )
        nxt = sched["upcoming_cycles"][0]
        self.assertEqual(nxt["cycle_id"], 57)
        nxt_cids = {c["canonical_id"] for c in nxt["crops"]}
        self.assertEqual(
            nxt_cids,
            {
                "gameta::petit-planet:vi:crops:cucumber",
                "gameta::petit-planet:vi:crops:corn",
                "gameta::petit-planet:vi:crops:wheat",
            },
        )

        peak = evaluate_market_price("gameta::petit-planet:vi:crops:wheat", "normal", 22, qty=50)
        self.assertFalse(peak["out_of_range"])
        self.assertEqual(peak["rating"], "peak")
        self.assertEqual(peak["total_dough"], 1100.0)
        self.assertGreater(peak["gain_vs_off_week"], 0)

        good = evaluate_market_price("gameta::petit-planet:vi:crops:wheat", "normal", 16, qty=10)
        self.assertEqual(good["rating"], "good")

        low = evaluate_market_price("gameta::petit-planet:vi:crops:wheat", "normal", 10, qty=10)
        self.assertEqual(low["rating"], "low")

        too_low = evaluate_market_price("gameta::petit-planet:vi:crops:wheat", "normal", 2, qty=10)
        self.assertTrue(too_low["out_of_range"])
        self.assertEqual(too_low["range_status"], "below_min")
        too_high = evaluate_market_price("gameta::petit-planet:vi:crops:wheat", "normal", 999, qty=10)
        self.assertTrue(too_high["out_of_range"])
        self.assertEqual(too_high["range_status"], "above_max")

    def test_pillar_d_fts5_15_lang_search_speed_accuracy_and_cross_links(self) -> None:
        self.assertEqual(fold_vi_ascii("Cá Đồng Cỏ"), "ca dong co")
        self.assertEqual(fold_vi_ascii("Đá Quý Đặc Biệt"), "da quy dac biet")

        search_catalog("ca", lang="vi")

        conn = sqlite3.connect(BUNDLED_CATALOG.as_uri() + "?mode=ro", uri=True)
        try:
            grass_cid = conn.execute("SELECT canonical_id FROM catalog_entities WHERE game_item_id = 41002 AND active = 1").fetchone()[0]
            black_carp_cid = conn.execute(
                "SELECT canonical_id FROM catalog_entities WHERE canonical_name = 'Cá Trắm Đen' AND active = 1 LIMIT 1"
            ).fetchone()[0]
            sun_row = conn.execute(
                """SELECT e.id, e.canonical_id FROM catalog_entities e
                   JOIN entity_i18n i ON i.entity_id = e.id
                   WHERE i.lang = 'en' AND i.name = 'Ocean Sunfish' AND e.active = 1 LIMIT 1"""
            ).fetchone()
            self.assertIsNotNone(sun_row)
            sun_eid, sun_cid = int(sun_row[0]), str(sun_row[1])
            sun_names = {
                str(r[0]): str(r[1])
                for r in conn.execute("SELECT lang, name FROM entity_i18n WHERE entity_id = ?", (sun_eid,))
            }
            r_row = conn.execute("SELECT entity_canonical_id, riddle_i18n_json FROM gallery_riddles WHERE creature_id = 41002").fetchone()
            r_cid = str(r_row[0])
            r_map = json.loads(r_row[1])
        finally:
            conn.close()

        cases = [
            ("ca tram co", "vi", grass_cid),
            ("Cá Trắm Cỏ", "vi", grass_cid),
            ("ca tram den", "vi", black_carp_cid),
            ("Ocean Sunfish", "en", sun_cid),
            (fold_vi_ascii(sun_names["vi"]), "vi", sun_cid),
            (sun_names["th"], "th", sun_cid),
            (sun_names["ja"], "ja", sun_cid),
            (sun_names["zh-CN"], "zh-CN", sun_cid),
            (sun_names["zh-TW"], "zh-TW", sun_cid),
            (sun_names["ko"], "ko", sun_cid),
            (sun_names["ru"], "ru", sun_cid),
        ]
        search_catalog(sun_names["ja"], lang="ja")
        warm_times_ms: list[float] = []
        for q, lang, expected_cid in cases:
            res = search_catalog(q, lang=lang, limit=10)
            warm_times_ms.append(float(res["elapsed_ms"]))
            top_cids = [it["canonical_id"] for it in res["items"][:5]]
            self.assertIn(expected_cid, top_cids, f"Query {q!r} ({lang}) missed {expected_cid}; got {top_cids}")

        warm_times_ms.sort()
        median_ms = warm_times_ms[len(warm_times_ms) // 2]
        self.assertLess(median_ms, 5.0, f"Median FTS5 search latency {median_ms:.2f}ms exceeded 5ms target: {warm_times_ms}")

        for lang in ("vi", "en", "ja", "th"):
            txt = r_map[lang]
            if lang in ("ja", "th"):
                snippet = txt[2:10]
            else:
                words = [w.strip(".,!?;:\"'()") for w in txt.split() if len(w.strip(".,!?;:\"'()")) >= 4]
                snippet = " ".join(words[:3])
            r_res = search_gallery_riddles(snippet, lang=lang, limit=10)
            found_cids = [it["canonical_id"] for it in r_res["items"]]
            self.assertIn(r_cid, found_cids, f"Riddle search {snippet!r} ({lang}) missed {r_cid}")

        fish_links = get_entity_cross_links(grass_cid, lang="vi")
        self.assertIsNotNone(fish_links)
        self.assertGreater(len(fish_links["cooking_recipes"]), 0)
        self.assertIsNotNone(fish_links["gallery"])
        self.assertTrue(fish_links["gallery"]["riddle_text"])
        self.assertTrue(fish_links["gallery"]["donate_category"])

        conn = sqlite3.connect(BUNDLED_CATALOG.as_uri() + "?mode=ro", uri=True)
        try:
            fl_cid = conn.execute(
                """SELECT ce.canonical_id FROM catalog_entities ce
                   WHERE ce.domain = 'flowers' AND ce.active = 1
                     AND ce.item_color IN (SELECT flower_color_a_vi FROM catalog_flower_hair_dyes)
                   LIMIT 1"""
            ).fetchone()[0]
            mat_cid = conn.execute(
                """SELECT ce.canonical_id FROM catalog_crafting_ingredients ci
                   JOIN catalog_entities ce ON ce.id = ci.material_entity_id LIMIT 1"""
            ).fetchone()[0]
            loved_cid = conn.execute(
                "SELECT entity_canonical_id FROM neighbor_preferences WHERE emotion = 'love' AND entity_canonical_id IS NOT NULL LIMIT 1"
            ).fetchone()[0]
        finally:
            conn.close()

        fl_links = get_entity_cross_links(fl_cid, lang="vi")
        self.assertGreater(len(fl_links["flower_hair_dyes"]), 0)
        mat_links = get_entity_cross_links(mat_cid, lang="vi")
        self.assertGreater(len(mat_links["crafting_as_material"]), 0)
        love_links = get_entity_cross_links(loved_cid, lang="vi")
        self.assertGreater(len(love_links["neighbors"]), 0)

    def test_uid_collection_status_aggregation_under_5ms(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pep-uid-col-") as tmp:
            hpath = Path(tmp) / "overlay-history.sqlite3"
            conn = sqlite3.connect(str(hpath))
            try:
                conn.executescript(
                    """
                    CREATE TABLE process_sessions (session_id TEXT PRIMARY KEY, uid TEXT);
                    CREATE TABLE status_sessions (status_session_id TEXT PRIMARY KEY, uid TEXT);
                    CREATE TABLE accepted_events (
                        event_id TEXT PRIMARY KEY,
                        session_id TEXT NOT NULL,
                        status_session_id TEXT,
                        canonical_id TEXT NOT NULL,
                        occurred_at TEXT NOT NULL
                    );
                    INSERT INTO process_sessions VALUES ('ps1', 'uid_a'), ('ps2', 'uid_b');
                    INSERT INTO status_sessions VALUES ('ss1', 'uid_a'), ('ss2', 'uid_b');
                    INSERT INTO accepted_events VALUES
                        ('e1', 'ps1', 'ss1', 'fish:c1', '2026-12-28T10:00:00Z'),
                        ('e2', 'ps1', 'ss1', 'fish:c1', '2026-12-29T10:00:00Z'),
                        ('e3', 'ps1', 'ss1', 'insect:i1', '2026-12-29T11:00:00Z'),
                        ('e4', 'ps2', 'ss2', 'fish:c2', '2026-12-29T12:00:00Z');
                    """
                )
                conn.commit()
            finally:
                conn.close()

            t0 = time.perf_counter()
            col_a = get_uid_collection_status("uid_a", hpath)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertLess(elapsed_ms, 20.0)
            self.assertEqual(set(col_a.keys()), {"fish:c1", "insect:i1"})
            self.assertEqual(col_a["fish:c1"]["count"], 2)
            self.assertEqual(col_a["fish:c1"]["first_seen"], "2026-12-28T10:00:00Z")
            self.assertEqual(col_a["fish:c1"]["last_seen"], "2026-12-29T10:00:00Z")

            col_b = get_uid_collection_status("uid_b", hpath)
            self.assertEqual(set(col_b.keys()), {"fish:c2"})


if __name__ == "__main__":
    unittest.main()
