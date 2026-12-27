# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Comprehensive regression tests for Items #8, #9, and #10.

Covers:
- Item #8: Expanded Giao dien & HUD 3-tab Settings, Master Auto-Hide override
  (non-destructive dimming + runtime precedence), Row 1/2/3 Full vs Compact,
  Activity Overlay auto-hide bugfix, Orders Overlay Compact + auto-hide.
- Item #9: CozyDropdown exact-row-height non-clipping, upward flip, visible
  scrollbar, and strict package-flavor language filtering (Latin 9 / CJK 6).
- Item #10 (GitHub Issue #3): Zero Vietnamese leaks on English Status Bar,
  localized Session History Item Names (including legacy Vietnamese-only rows
  and currency:xu -> Dough), and zero raw snake_case categories (shore_other).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest

from fishing_intelligence.activity import ActivityEvent, GATHER_CATEGORIES
from fishing_intelligence.catch_panel import CatchPanelRecognizer
from fishing_intelligence.database import BUNDLED_CATALOG, LocalDatabase
from fishing_intelligence.i18n import (
    CJK_LANGUAGES,
    LATIN_LANGUAGES,
    SUPPORTED_LANGUAGES,
    available_package_languages,
    resolve_localized_entity_name,
    t,
    validate_all_locale_packs,
)
from fishing_intelligence.manager_window import (
    PepHudManagerWindow,
    load_session_summaries,
    localize_item_group,
    normalize_item_group_key,
)
from fishing_intelligence.observer import FishingObservation, ObserverStatus
from fishing_intelligence.onboarding import OnboardingWizardDialog, complete_onboarding
from fishing_intelligence.orders import OrderManager, OrderStore
from fishing_intelligence.orders_overlay_render import (
    OrdersOverlayController,
    build_orders_overlay_view_state,
    render_orders_overlay_image,
)
from fishing_intelligence.overlay import (
    DesktopOverlay,
    OverlayLayout,
    OverlayViewModel,
    Rect,
    STATUS_DOCK_ABOVE_FARM,
    STATUS_DOCK_DEFAULT,
    StatusBarRenderer,
    _compact_status_rows,
)
from fishing_intelligence.overlay_history import OverlayHistory
from fishing_intelligence.overlay_settings import (
    OverlaySettings,
    effective_activity_auto_hide_seconds,
    effective_master_auto_hide_seconds,
    effective_orders_auto_hide_seconds,
    effective_row2_auto_hide_seconds,
    effective_row3_auto_hide_seconds,
)
from fishing_intelligence.settings_ia import SETTINGS_SECTIONS
from fishing_intelligence.ui_theme import resolve_manager_palette, resolve_theme


_VI_DIACRITIC_RE = re.compile(
    r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđĐ]"
)


class _DummyObserver:
    def observe(self):
        return FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING)


class TestItem8SettingsAndMasterAutoHide(unittest.TestCase):
    def test_schema_migration_and_master_auto_hide_precedence(self) -> None:
        # Legacy JSON with status_auto_hide_seconds=30 and row3_auto_hide_seconds=10
        migrated = OverlaySettings.from_mapping(
            {
                "version": 1,
                "status_auto_hide_seconds": 30,
                "row3_auto_hide_seconds": 10,
            }
        )
        self.assertTrue(migrated.master_auto_hide_enabled)
        self.assertEqual(migrated.master_auto_hide_seconds, 30)
        self.assertTrue(migrated.row3_auto_hide_enabled)
        self.assertEqual(migrated.gather_row_auto_hide_seconds, 10)

        # Row 1 safety guard prevents all 4 metrics from being disabled
        guarded = OverlaySettings(
            row1_show_clock=False,
            row1_show_playtime=False,
            row1_show_stamina=False,
            row1_show_coins=False,
        ).clamped()
        self.assertTrue(guarded.row1_show_clock)

        # Master Auto-Hide ON governs all per-item timers without mutating saved per-item values
        cfg_master_on = OverlaySettings(
            master_auto_hide_enabled=True,
            master_auto_hide_seconds=60,
            status_auto_hide_seconds=60,
            row2_auto_hide_enabled=True,
            row2_auto_hide_seconds=20,
            row3_auto_hide_enabled=True,
            gather_row_auto_hide_seconds=10,
            row3_auto_hide_seconds=10,
            activity_auto_hide_enabled=False,
            activity_auto_hide_seconds=4,
            orders_auto_hide_enabled=False,
            orders_auto_hide_seconds=180,
        )
        self.assertEqual(effective_master_auto_hide_seconds(cfg_master_on), 60)
        self.assertEqual(effective_row2_auto_hide_seconds(cfg_master_on), 60)
        self.assertEqual(effective_row3_auto_hide_seconds(cfg_master_on), 60)
        # Activity Noti is always capped at min(master_s, activity_s) so it stays crisp (2-5s)
        self.assertEqual(effective_activity_auto_hide_seconds(cfg_master_on), 4)
        self.assertEqual(effective_orders_auto_hide_seconds(cfg_master_on), 60)

        # Turning Master Auto-Hide OFF restores exact preserved per-item behavior
        cfg_master_off = OverlaySettings(
            master_auto_hide_enabled=False,
            master_auto_hide_seconds=60,
            status_auto_hide_seconds=0,
            row2_auto_hide_enabled=True,
            row2_auto_hide_seconds=20,
            row3_auto_hide_enabled=True,
            gather_row_auto_hide_seconds=10,
            row3_auto_hide_seconds=10,
            activity_auto_hide_enabled=False,
            activity_auto_hide_seconds=15,
            orders_auto_hide_enabled=True,
            orders_auto_hide_seconds=180,
        )
        self.assertEqual(effective_master_auto_hide_seconds(cfg_master_off), 0)
        self.assertEqual(effective_row2_auto_hide_seconds(cfg_master_off), 20)
        self.assertEqual(effective_row3_auto_hide_seconds(cfg_master_off), 10)
        self.assertEqual(effective_activity_auto_hide_seconds(cfg_master_off), 0)
        self.assertEqual(effective_orders_auto_hide_seconds(cfg_master_off), 180)

    def test_status_bar_row1_row2_row3_full_vs_compact_and_precision_farming(self) -> None:
        now_t = [100.0]
        overlay = DesktopOverlay(
            _DummyObserver(),
            clock=lambda: now_t[0],
            settings_path=None,
            status_settings_path=None,
        )
        try:
            overlay.root.withdraw()
            overlay.status_root.withdraw()
            layout = OverlayLayout.fit_window(
                Rect(0, 0, 1920, 1080),
                None,
                96,
                OverlaySettings(),
                OverlaySettings(),
                status_dock_tier=STATUS_DOCK_DEFAULT,
            )
            vm = OverlayViewModel.from_observation(
                FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
                dashboard={
                    "clock": "11:20:00",
                    "playtime": "00:35:10",
                    "stamina": {"spent_today": 45},
                    "coins": 820,
                    "counts": {
                        "fish": 12,
                        "shellfish": 4,
                        "insect": 3,
                        "gather_wood": 25,
                        "gather_ore": 7,
                    },
                },
            )
            # Full mode
            overlay.status_settings = OverlaySettings(
                language="vi",
                row1_compact=False,
                row2_compact=False,
                row3_compact=False,
                show_status_gather_row=True,
            )
            render_full = overlay._render_status_model(layout, vm, update_row3_anim=False)
            overlay._draw_status(render_full)
            full_w, full_h = overlay._status_content_size
            self.assertGreater(full_w, 0)
            self.assertEqual(len(render_full.status_rows), 3)

            # Compact mode (no icons on Row 1/2/3 -> noticeably narrower width)
            overlay.status_settings = OverlaySettings(
                language="vi",
                row1_compact=True,
                row2_compact=True,
                row3_compact=True,
                show_status_gather_row=True,
            )
            render_compact = overlay._render_status_model(layout, vm, update_row3_anim=False)
            overlay._draw_status(render_compact)
            compact_w, _compact_h = overlay._status_content_size
            self.assertGreater(compact_w, 0)
            self.assertLess(compact_w, full_w)

            # Row 2 disabled + Row 1 filtered to clock+coins only
            overlay.status_settings = OverlaySettings(
                language="vi",
                row1_show_clock=True,
                row1_show_playtime=False,
                row1_show_stamina=False,
                row1_show_coins=True,
                row2_enabled=False,
                show_status_gather_row=False,
            )
            render_filtered = overlay._render_status_model(layout, vm, update_row3_anim=False)
            self.assertEqual(len(render_filtered.status_rows), 1)
            r1_keys = {chip[0] for chip in render_filtered.status_rows[0]}
            self.assertEqual(r1_keys, {"clock", "coins"})

            # Precision Farming Tier 2 still enforces Row 1 ONLY while respecting row1_show_*
            farm_layout = OverlayLayout.fit_window(
                Rect(0, 0, 1920, 1080),
                None,
                96,
                OverlaySettings(),
                OverlaySettings(),
                status_dock_tier=STATUS_DOCK_ABOVE_FARM,
            )
            overlay.status_settings = OverlaySettings(
                language="vi",
                row1_compact=True,
                row1_show_clock=True,
                row1_show_playtime=True,
                row1_show_stamina=False,
                row1_show_coins=True,
                row2_enabled=True,
                show_status_gather_row=True,
            )
            render_farm = overlay._render_status_model(farm_layout, vm, update_row3_anim=False)
            self.assertEqual(len(render_farm.status_rows), 1)
            self.assertNotIn("stamina", {c[0] for c in render_farm.status_rows[0]})
        finally:
            overlay.stop()

    def test_activity_overlay_auto_hide_bugfix_and_master_override(self) -> None:
        now_t = [500.0]
        overlay = DesktopOverlay(
            _DummyObserver(),
            clock=lambda: now_t[0],
            settings_path=None,
            status_settings_path=None,
        )
        try:
            overlay.root.withdraw()
            overlay.status_root.withdraw()
            # 1) Per-item auto-hide ON (10s), hud_transition_ms=0 -> hides cleanly after 10s
            cfg = OverlaySettings(
                master_auto_hide_enabled=False,
                activity_overlay_enabled=True,
                activity_auto_hide_enabled=True,
                activity_auto_hide_seconds=10,
                hud_transition_ms=0,
            )
            overlay._settings_changed(cfg)
            overlay._status_settings_changed(cfg)
            overlay._visible = True
            overlay._last_banner_at = 500.0
            overlay._activity_idle_hidden = False

            now_t[0] = 509.5
            self.assertFalse(overlay._check_activity_idle_hide(now=now_t[0]))
            self.assertTrue(overlay._visible)

            now_t[0] = 510.1
            self.assertTrue(overlay._check_activity_idle_hide(now=now_t[0]))
            self.assertTrue(overlay._activity_idle_hidden)
            self.assertFalse(overlay._visible)

            # 2) Both Master and per-item auto-hide OFF -> stays visible indefinitely
            cfg_off = OverlaySettings(
                master_auto_hide_enabled=False,
                activity_overlay_enabled=True,
                activity_auto_hide_enabled=False,
                activity_auto_hide_seconds=10,
                hud_transition_ms=0,
            )
            overlay._settings_changed(cfg_off)
            overlay._status_settings_changed(cfg_off)
            overlay._visible = True
            overlay._last_banner_at = 500.0
            now_t[0] = 9999.0
            self.assertFalse(overlay._check_activity_idle_hide(now=now_t[0]))
            self.assertFalse(overlay._activity_idle_hidden)

            # 3) Master Auto-Hide ON (15s) overrides activity_auto_hide_enabled=False
            cfg_master = OverlaySettings(
                master_auto_hide_enabled=True,
                master_auto_hide_seconds=15,
                status_auto_hide_seconds=15,
                activity_overlay_enabled=True,
                activity_auto_hide_enabled=False,
                activity_auto_hide_seconds=10,
                hud_transition_ms=0,
            )
            overlay._settings_changed(cfg_master)
            overlay._status_settings_changed(cfg_master)
            overlay._visible = True
            overlay._last_banner_at = 1000.0
            now_t[0] = 1015.5
            self.assertTrue(overlay._check_activity_idle_hide(now=now_t[0]))
            self.assertTrue(overlay._activity_idle_hidden)
        finally:
            overlay.stop()

    def test_orders_overlay_compact_vs_full_rendering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr = OrderManager(OrderStore(Path(tmp) / "orders.json"))
            mgr.create_order(customer_name="Alex", targets={"fish": 100}, start_immediately=True)
            mgr.adjust_active_count("fish", 65)
            state = build_orders_overlay_view_state(mgr)
            tok = resolve_theme("dark")
            full = render_orders_overlay_image(state, tok, scale=1.0, alt_hover=False, compact=False, locale="en")
            comp = render_orders_overlay_image(state, tok, scale=1.0, alt_hover=False, compact=True, locale="en")
            comp_hover = render_orders_overlay_image(state, tok, scale=1.0, alt_hover=True, compact=True, locale="en")
            self.assertLess(comp.height, full.height)
            self.assertGreater(comp_hover.height, comp.height)
            self.assertTrue(bool(comp_hover.buttons))


class TestItem8And9ManagerWindowUI(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_app(self, *, edition: str = "latin") -> PepHudManagerWindow:
        complete_onboarding(self.data_dir, language="vi", shortcut_requested=False)
        app = PepHudManagerWindow(
            data_dir=self.data_dir,
            edition=edition,
            enable_tray=False,
            run_onboarding=False,
            auto_check_on_startup=False,
            game_running_fn=lambda: False,
            overlay_running_fn=lambda: False,
        )
        # Keep strictly hidden off-screen during tests
        app.window.withdraw()
        app.window.geometry("+20000+20000")
        app.window.update_idletasks()
        return app

    def test_consolidated_nav_3tabs_search_and_master_auto_hide_dimming(self) -> None:
        overlay_keys = [s.key for s in SETTINGS_SECTIONS if s.group == "overlay"]
        self.assertEqual(overlay_keys, ["general", "hud_overlay"])

        app = self._make_app(edition="latin")
        try:
            app.select_settings_section("general")
            self.assertEqual(app._active_settings_section, "general")
            app.select_settings_section("hud_overlay")
            self.assertEqual(app._active_settings_section, "hud_overlay")
            self.assertEqual(app._active_hud_subtab, "status_bar")

            # Set non-default per-item values first
            app._row2_auto_hide_enabled_var.set(True)
            app._row2_auto_hide_seconds = 20
            app._row3_auto_hide_enabled_var.set(True)
            app._gather_row_auto_hide_seconds = 10
            app._activity_auto_hide_enabled_var.set(False)
            app._activity_auto_hide_seconds = 5
            app._orders_auto_hide_enabled_var.set(True)
            app._orders_auto_hide_seconds = 180
            app._persist_overlay_and_status_settings()

            # Enable Master Auto-Hide -> dims & locks all 4 per-item rows WITHOUT mutating values
            app._master_auto_hide_enabled_var.set(True)
            app._on_master_auto_hide_toggled()
            for toggle, combo, _lbl, _note in app._per_item_auto_hide_rows:
                self.assertTrue(toggle.is_disabled())
                self.assertTrue(combo.is_disabled())
            # Preserved per-item values untouched
            self.assertTrue(app.status_settings.row2_auto_hide_enabled)
            self.assertEqual(app.status_settings.row2_auto_hide_seconds, 20)
            self.assertTrue(app.status_settings.row3_auto_hide_enabled)
            self.assertEqual(app.status_settings.gather_row_auto_hide_seconds, 10)
            self.assertFalse(app.status_settings.activity_auto_hide_enabled)
            self.assertEqual(app.status_settings.activity_auto_hide_seconds, 5)
            self.assertTrue(app.status_settings.orders_auto_hide_enabled)
            self.assertEqual(app.status_settings.orders_auto_hide_seconds, 180)

            # Disable Master Auto-Hide -> immediately re-enables with preserved values
            app._master_auto_hide_enabled_var.set(False)
            app._on_master_auto_hide_toggled()
            for toggle, combo, _lbl, _note in app._per_item_auto_hide_rows:
                self.assertFalse(toggle.is_disabled())
                self.assertFalse(combo.is_disabled())

            # Search jumps directly to matching section / inner tab
            app.select_settings_section("hud_overlay")
            app.select_hud_subtab("status_bar")
            app._settings_search_var.set("Noti")
            app._on_settings_search_changed()
            self.assertEqual(app._active_hud_subtab, "noti_orders")

            app._settings_search_var.set("Hàng 2")
            app._on_settings_search_changed()
            self.assertEqual(app._active_hud_subtab, "status_bar")

            # Row 1 guard prevents disabling all 4 chips
            app._row1_show_playtime_var.set(False)
            app._on_row1_metric_toggled("playtime")
            app._row1_show_stamina_var.set(False)
            app._on_row1_metric_toggled("stamina")
            app._row1_show_coins_var.set(False)
            app._on_row1_metric_toggled("coins")
            app._row1_show_clock_var.set(False)
            app._on_row1_metric_toggled("clock")
            self.assertTrue(app._row1_show_clock_var.get())
        finally:
            app.root.destroy()

    def test_package_flavor_language_filtering_and_cozy_dropdown_no_clip(self) -> None:
        self.assertEqual(available_package_languages("latin"), LATIN_LANGUAGES)
        self.assertEqual(len(available_package_languages("latin")), 9)
        self.assertTrue(set(available_package_languages("latin")).isdisjoint(CJK_LANGUAGES))
        self.assertEqual(available_package_languages("cjk"), CJK_LANGUAGES)
        self.assertEqual(len(available_package_languages("cjk")), 6)
        self.assertTrue(set(available_package_languages("cjk")).isdisjoint(LATIN_LANGUAGES))

        # Latin ManagerWindow + Onboarding show ONLY the 9 Latin locales
        app_latin = self._make_app(edition="latin")
        try:
            app_langs = app_latin.language_combo.cget("values")
            self.assertEqual(len(app_langs), 9)
            for cjk_code in CJK_LANGUAGES:
                self.assertFalse(any(f"({cjk_code})" in item for item in app_langs))

            game_langs = app_latin.game_language_combo.cget("values")
            self.assertEqual(len(game_langs), 10)  # Auto + 9 Latin

            # CozyDropdown popup math: exact integer multiple of row height, scrollbar visible, no clip
            app_latin.language_combo._toggle_popup()
            pop = app_latin.language_combo._popup
            self.assertIsNotNone(pop)
            try:
                vis_rows = int(getattr(pop, "_dropdown_visible_rows", 0))
                row_h = int(getattr(pop, "_dropdown_row_height", 0))
                self.assertGreaterEqual(vis_rows, 1)
                self.assertLessEqual(vis_rows, 6)
                self.assertGreater(row_h, 20)
                c = getattr(pop, "_dropdown_scroll_canvas", None)
                self.assertIsNotNone(c)
                self.assertEqual(int(c.cget("height")), vis_rows * row_h)
                self.assertTrue(bool(getattr(pop, "_dropdown_scrollable", False)))
                self.assertIsNotNone(getattr(pop, "_dropdown_scrollbar", None))
            finally:
                app_latin.language_combo._close_popup()

            # Onboarding dialog also strictly filters to Latin 9
            dlg = OnboardingWizardDialog(
                app_latin.window,
                data_dir=self.data_dir,
                palette=resolve_manager_palette("dark"),
                ui_primitives=app_latin._ui,
                initial_language="vi",
                edition_filter="latin",
            )
            try:
                dlg.dialog.withdraw()
                ob_langs = dlg.language_combo.cget("values")
                self.assertEqual(len(ob_langs), 9)
                for cjk_code in CJK_LANGUAGES:
                    self.assertFalse(any(f"({cjk_code})" in item for item in ob_langs))
            finally:
                dlg.dialog.destroy()
        finally:
            app_latin.root.destroy()

        # CJK ManagerWindow shows ONLY the 6 CJK locales
        with tempfile.TemporaryDirectory() as tmp_cjk:
            complete_onboarding(Path(tmp_cjk), language="ja", shortcut_requested=False)
            app_cjk = PepHudManagerWindow(
                data_dir=Path(tmp_cjk),
                edition="cjk",
                enable_tray=False,
                run_onboarding=False,
                auto_check_on_startup=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app_cjk.window.withdraw()
                cjk_vals = app_cjk.language_combo.cget("values")
                self.assertEqual(len(cjk_vals), 6)
                for lat_code in LATIN_LANGUAGES:
                    self.assertFalse(any(f"({lat_code})" in item for item in cjk_vals))
            finally:
                app_cjk.root.destroy()


class TestItem10Issue3EnglishLocalization(unittest.TestCase):
    def test_all_15_locales_pass_validation(self) -> None:
        self.assertEqual(validate_all_locale_packs(), {})

    def test_status_bar_english_zero_vietnamese_leaks(self) -> None:
        layout = OverlayLayout.fit_window(
            Rect(0, 0, 1920, 1080),
            None,
            96,
            OverlaySettings(language="en"),
            OverlaySettings(language="en"),
            status_dock_tier=STATUS_DOCK_DEFAULT,
        )
        vm = OverlayViewModel.from_observation(
            FishingObservation(datetime.now(timezone.utc), ObserverStatus.WAITING),
            dashboard={
                "clock": "10:15:00",
                "playtime": "01:05:22",
                "stamina": {"spent_today": 120},
                "coins": 804,
                "counts": {
                    "fish": 35,
                    "shellfish": 6,
                    "insect": 2,
                    "gather_wood": 11,
                    "gather_sap": 4,
                    "gather_ore": 9,
                    "gather_fruit": 5,
                    "gather_flower": 8,
                    "gather_shell": 3,
                    "gather_coral": 2,
                    "gather_mushroom": 6,
                    "gather_weed": 7,
                    "gather_crop": 10,
                },
            },
        )
        render = StatusBarRenderer(layout).render(vm, show_gather_row=True, locale="en")
        compact_rows = _compact_status_rows(render.status_rows, locale="en")
        rendered_texts = [
            f"{lbl} {val}".strip()
            for row in compact_rows
            for _k, lbl, _ic, val in row
        ]
        joined = " | ".join(rendered_texts)
        self.assertIn("804 Dough", joined)
        self.assertIn("Fish 35", joined)
        self.assertIn("Shore 6", joined)
        self.assertIn("Insects 2", joined)
        self.assertNotIn(" xu", joined.casefold())
        self.assertIsNone(_VI_DIACRITIC_RE.search(joined), f"Vietnamese leak in EN Status Bar: {joined}")

    def test_history_item_names_and_shore_other_category_fixed(self) -> None:
        # 1) CatchPanelRecognizer categorizes Chuồn Chuồn Ớt as insect (NOT shore_other!)
        db = LocalDatabase(BUNDLED_CATALOG, read_only=True)
        try:
            rec = CatchPanelRecognizer(db)
            rec.resolve_catalog_id("Chuồn Chuồn Ớt")
            dragonfly_bucket = rec._catch_lookup.get("chuon chuon ot", {})
            dragonfly = dragonfly_bucket.get("gameta::petit-planet:vi:bugs:scarlet-skimmer")
            self.assertIsNotNone(dragonfly)
            self.assertEqual(dragonfly["category"], "insect")

            # 2) All raw snake_case category keys localize cleanly with 0 snake_case leaks across all 15 locales
            raw_tokens = (
                "shore_other", "shore_creature", "shore_creatures", "sea_creature",
                "sea_creatures", "mollusk", "crustacean", "shrimp", "crab", "aquatic_other",
                "bug", "bugs", "insect", "insects", "insect_catch", "catch", "fish",
                "wood", "sap", "ore", "fruit", "flower", "shell", "coral", "coral_branch",
                "mushroom", "weed", "crop", "gather", "coin", "coin_pickup", "unknown_internal_key",
            )
            for loc in SUPPORTED_LANGUAGES:
                for tok in raw_tokens:
                    label = localize_item_group(tok, loc)
                    self.assertNotIn("_", label, f"Raw snake_case leaked for {tok!r} in {loc!r}: {label!r}")
            self.assertEqual(localize_item_group("shore_other", "en"), "Shore")
            self.assertEqual(localize_item_group("insect_catch", "en"), "Insects")
            self.assertEqual(localize_item_group("coin_pickup", "en"), "Dough")

            # 3) Legacy history DB with Vietnamese names & legacy category='shore_other' on Scarlet Skimmer
            with tempfile.TemporaryDirectory() as tmp:
                hpath = Path(tmp) / "overlay-history.sqlite3"
                with OverlayHistory(hpath) as hist:
                    t0 = datetime(2026, 12, 27, 3, 0, 0, tzinfo=timezone.utc)
                    sess = hist.attach(9999, t0, observed_at=t0, monotonic=10.0, process_token="tok-issue3")
                    rows_to_insert = [
                        ("ev1", "insect_catch", "shore_other", "gameta::petit-planet:vi:bugs:scarlet-skimmer", "Chuồn Chuồn Ớt"),
                        ("ev2", "catch", "fish", "gameta::petit-planet:vi:fish:hooksnout-carp", "Cá Chép Mõm Móc"),
                        ("ev3", "catch", "fish", "gameta::petit-planet:vi:fish:goldfish", "Cá Diếc"),
                        ("ev4", "catch", "fish", "gameta::petit-planet:vi:fish:cherry-salmon", "Cá Hồi Masu Anh Đào"),
                        ("ev5", "catch", "fish", "gameta::petit-planet:vi:fish:sockeye-salmon", "Cá Hồi Đỏ"),
                        ("ev6", "catch", "fish", "", "Cá Muỗi"),  # legacy row with missing canonical_id!
                        ("ev7", "catch", "fish", "", "Cá Mặt Trời"),  # legacy row with missing canonical_id!
                        ("ev8", "coin_pickup", "coin", "currency:xu", "Xu"),
                        ("ev9", "shellfish_pickup", "shore_other", "gameta::petit-planet:vi:shore-creatures:hermit-crab", "Cua Ẩn Sĩ"),
                    ]
                    for idx, (eid, etype, cat, cid, name) in enumerate(rows_to_insert, start=1):
                        ev = ActivityEvent(
                            event_type=etype,
                            category=cat,
                            canonical_id=cid or f"legacy:{idx}",
                            name=name,
                            occurred_at=t0,
                            frame_id=f"f-{idx}",
                            confidence=0.99,
                            ownership="local_player",
                            ownership_evidence="test",
                            source="test",
                            catalog_status="verified",
                            quantity=1,
                        )
                        rec_eid = hist.record(sess, ev)
                        if not cid and rec_eid:
                            hist.connection.execute(
                                "UPDATE accepted_events SET canonical_id='' WHERE event_id=?",
                                (rec_eid,),
                            )
                    hist.connection.commit()

                summaries, _ = load_session_summaries(hpath, locale="en", catalog_db=db)
                self.assertEqual(len(summaries), 1)
                by_name = {it["name"]: it for it in summaries[0].items}
                expected = {
                    "Scarlet Skimmer": "insect",
                    "Hooksnout Carp": "fish",
                    "Goldfish": "fish",
                    "Cherry Salmon": "fish",
                    "Sockeye Salmon": "fish",
                    "Mosquitofish": "fish",
                    "Bluegill": "fish",
                    "Dough": "coin",
                    "Hermit Crab": "shellfish",
                }
                for en_name, exp_cat in expected.items():
                    self.assertIn(en_name, by_name, f"Missing localized EN name {en_name!r}; got {sorted(by_name)}")
                    self.assertEqual(by_name[en_name]["category"], exp_cat)
                    loc_cat = localize_item_group(by_name[en_name]["category"], "en")
                    self.assertNotIn("_", loc_cat)
                    self.assertIsNone(_VI_DIACRITIC_RE.search(en_name))
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
