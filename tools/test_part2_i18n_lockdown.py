# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Focused regression tests for Part 2 remaining P0/P1 audit lockdown fixes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
import tkinter as tk
import unittest

from fishing_intelligence.activity import ActivityEvent
from fishing_intelligence.catch_panel import PanelOwnership
from fishing_intelligence.database import BUNDLED_CATALOG, LocalDatabase
from fishing_intelligence.i18n import localize_condition_term, validate_all_locale_packs
from fishing_intelligence.launcher_profiles import ProfileStore, ProfileValidationError, validate_uid
from fishing_intelligence.manager_window import PepHudManagerWindow
from fishing_intelligence.orders_overlay_render import format_orders_footer_text
from fishing_intelligence.overlay import (
    ActivityPanelRenderer,
    DesktopOverlay,
    OverlayLayout,
    OverlayViewModel,
    map_activity_to_farm_timer_category,
)
from fishing_intelligence.overlay_settings import OverlaySettings


class Part2AuditLockdownTests(unittest.TestCase):
    def test_app_language_decoupled_from_detected_game_language(self) -> None:
        ov = DesktopOverlay.__new__(DesktopOverlay)
        # When game_language == "auto", verified live detected game language auto-switches overlays
        ov.settings = OverlaySettings(language="vi", game_language="auto")
        ov.status_settings = None
        ov._detected_game_language = "en"
        self.assertEqual(ov._active_app_language(), "en")
        ov._detected_game_language = "vi"
        self.assertEqual(ov._active_app_language(), "vi")
        # When game_language is explicitly pinned (not "auto"), overlays strictly follow app_language
        ov.settings = OverlaySettings(language="en", game_language="en")
        ov._detected_game_language = "vi"
        self.assertEqual(ov._active_app_language(), "en")
        # When no game language is detected yet, overlays follow app_language
        ov.settings = OverlaySettings(language="en", game_language="auto")
        ov._detected_game_language = None
        self.assertEqual(ov._active_app_language(), "en")

    def test_insect_event_type_prioritized_over_legacy_shore_other_category(self) -> None:
        self.assertEqual(map_activity_to_farm_timer_category("insect_catch", "shore_other"), "insects")
        self.assertEqual(map_activity_to_farm_timer_category("shellfish_pickup", "fish"), "shore_creatures")
        self.assertEqual(map_activity_to_farm_timer_category("catch", "shore_other"), "fish")

        layout = OverlayLayout.compact_default(1920, 1080)
        vm = OverlayViewModel(
            session_state="active", current_fish=None, catch_count=None,
            stamina_before=None, stamina_after=None, stamina_delta=None,
            food_item=None, food_count=None, confidence=0.99, status="ok",
        )
        ev = ActivityEvent(
            event_type="insect_catch",
            category="shore_other",
            canonical_id="insect:scarlet-skimmer",
            name="Chuồn Chuồn Ớt",
            occurred_at=datetime(2026, 12, 27, 4, 0, tzinfo=timezone.utc),
            frame_id="f-bug",
            confidence=0.99,
            ownership=PanelOwnership.LOCAL_PLAYER,
            ownership_evidence="local",
            source="live_ocr",
        )
        render = ActivityPanelRenderer(layout).render(vm, ev, locale="en")
        self.assertEqual(render.activity_sprite_key, "insect")

    def test_inactive_canonical_id_resolves_via_game_item_id_sibling(self) -> None:
        with LocalDatabase() as db:
            db.connection.execute(
                "CREATE TABLE IF NOT EXISTS entity_i18n (entity_id INTEGER, lang TEXT, name TEXT)"
            )
            cols = {r[1] for r in db.connection.execute("PRAGMA table_info(catalog_entities)")}
            if "game_item_id" not in cols:
                db.connection.execute("ALTER TABLE catalog_entities ADD COLUMN game_item_id TEXT")
            src = db.add_source_reference(kind="json", owner_provided=True)
            active_id = db.add_catalog_entity("Cá Diếc", domain="fish", source_reference_id=src)
            inactive_id = db.add_catalog_entity("Cá Diếc Cũ", domain="fish", source_reference_id=src)
            db.connection.execute("UPDATE catalog_entities SET game_item_id='10042', active=1 WHERE id=?", (active_id,))
            db.connection.execute("UPDATE catalog_entities SET game_item_id='10042', active=0 WHERE id=?", (inactive_id,))
            db.connection.execute(
                "INSERT INTO entity_i18n(entity_id, lang, name, source_url, fetched_at, sha256) "
                "VALUES (?, 'en', 'Crucian Carp', 'https://example.test/en', '2026-12-27T00:00:00Z', '0'*64)"
                .replace("'0'*64", "'" + ("0" * 64) + "'"),
                (active_id,),
            )
            db.connection.commit()
            inactive_cid = db.connection.execute("SELECT canonical_id FROM catalog_entities WHERE id=?", (inactive_id,)).fetchone()[0]
            self.assertEqual(db.localized_entity_name(inactive_cid, "en"), "Crucian Carp")

    def test_new_condition_terms_translate_to_english(self) -> None:
        cases = {
            "Toàn Khu Vực": "All Areas",
            "Đặc Sản Đảo Sao": "Star Island Specialty",
            "Đặc Sản Đảo Sao Khu H83 Hexia": "Hexia (H83) Star Island Specialty",
            "Đặc Sản Đảo Sao Khu T31 Taffeh": "Taffeh (T31) Star Island Specialty",
            "Đặc Sản Đảo Sao Mùa Tuyết Phủ": "Snowy Season Star Island Specialty",
            "Thời Tiết Bất Kỳ": "Any Weather",
            "Trời mưa": "Rain",
            "Trời Tuyết": "Snow",
        }
        for vi_term, expected_en in cases.items():
            self.assertEqual(localize_condition_term(vi_term, "en"), expected_en)

    def test_orders_footer_uses_locale_keys(self) -> None:
        self.assertEqual(format_orders_footer_text("active", 1, locale="en"), "1 queued order")
        self.assertEqual(format_orders_footer_text("active", 3, locale="en"), "3 queued orders")
        self.assertEqual(format_orders_footer_text("active", 0, locale="en"), "No queued orders")
        self.assertEqual(format_orders_footer_text("idle", 0, locale="en"), "No orders yet")
        self.assertEqual(format_orders_footer_text("active", 2, locale="vi"), "Còn 2 đơn chờ")
        self.assertEqual(format_orders_footer_text("idle", 0, locale="vi"), "Chưa có đơn nào")

    def test_profile_validation_errors_have_locale_codes(self) -> None:
        with self.assertRaises(ProfileValidationError) as ctx:
            validate_uid("0000")
        self.assertEqual(ctx.exception.code, "profiles.err_invalid_uid")
        with tempfile.TemporaryDirectory() as td:
            store = ProfileStore(Path(td) / "profiles.sqlite3")
            with self.assertRaises(ProfileValidationError) as ctx2:
                store.save("", "123456")
            self.assertEqual(ctx2.exception.code, "profiles.err_invalid_label")

    def test_open_updates_from_tray_selects_settings_tab_and_locales_valid(self) -> None:
        self.assertEqual(validate_all_locale_packs(), {})
        with tempfile.TemporaryDirectory() as td:
            root = tk.Tk()
            root.withdraw()
            root.geometry("+20000+20000")
            app = PepHudManagerWindow(
                data_dir=Path(td),
                master=root,
                enable_tray=False,
                auto_check_on_startup=False,
                run_onboarding=False,
                check_updates_fn=lambda **_kw: None,
            )
            try:
                app.window.withdraw()
                app.notebook.select(app.tab_orders)
                app.open_updates_from_tray()
                app.window.withdraw()
                self.assertEqual(app.notebook.index(app.notebook.select()), app.notebook.index(app.tab_settings))
                self.assertEqual(app._active_settings_section, "updates")
            finally:
                root.destroy()


if __name__ == "__main__":
    unittest.main()
