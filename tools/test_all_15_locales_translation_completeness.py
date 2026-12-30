# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""Strict 15-language translation completeness, official game terminology,
auto-language detection, and live ManagerWindow i18n verification gate."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from fishing_intelligence.activity import ActivityBannerRecognizer
from fishing_intelligence.catch_panel import CatchPanelRecognizer
from fishing_intelligence.database import BUNDLED_CATALOG, LocalDatabase
from fishing_intelligence.i18n import (
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    detect_hud_game_language,
    load_locale_strings,
    t,
    validate_all_locale_packs,
)
from fishing_intelligence.live import detect_game_language_from_hud_frame
from fishing_intelligence.observer import CaptureFrame, OcrResult
from fishing_intelligence.ocr import OnnxOcrProvider
from fishing_intelligence.orders_overlay_render import format_orders_footer_text
from fishing_intelligence.overlay import DesktopOverlay
from fishing_intelligence.overlay_settings import OverlaySettings
from fishing_intelligence.tray import build_tray_menu_items, build_tray_tooltip


_PLACEHOLDER_RE = re.compile(r"\{[^}]+\}")

_UNIVERSAL_EXACT_KEYS: frozenset[str] = frozenset({
    "app.edition_cjk_langs",
    "app.edition_latin_langs",
    "app.name",
    "app.title",
    "app.version_badge",
    "checklist.pin_chip_label",
    "farm_rate.count_unit",
    "orders.col_uid",
    "profiles.col_uid",
    "profiles.field_uid",
    "servers.america",
    "servers.asia",
    "servers.europe",
    "servers.tw_hk_mo",
    "settings.about_link_github",
    "settings.about_link_releases",
    "settings.about_watermark",
    "settings.donate_qr_mbbank",
    "settings.donate_qr_momo",
    "settings.edition_note",
    "update_popup.subtitle",
})

_LOCALE_COGNATE_KEYS: dict[str, frozenset[str]] = {
    "vi": frozenset({
        "presets.livestream",
        "settings.group_overlay",
        "settings.nav_hud_overlay",
    }),
    "es": frozenset({
        "history.col_fauna",
        "settings.tab_general",
    }),
    "id": frozenset({
        "checklist.task.extra_hat_wheel",
        "checklist.task.time_starsea_voyage",
        "history.col_coins",
        "history.col_fauna",
        "history.col_stamina",
        "orders.chime_volume_label",
        "orders.col_status",
        "presets.livestream",
        "presets.minimal",
        "profiles.col_server",
        "profiles.col_star_code",
        "profiles.field_server",
        "profiles.field_star_code",
        "report_issue.cat_bug",
        "settings.goal_metric_coins",
        "settings.group_overlay",
        "settings.session_goal_target",
        "status_bar.coins",
        "status_bar.stamina_current",
    }),
    "fr": frozenset({
        "app.edition_latin",
        "conditions.aut",
        "feedback.type_performance",
        "gather.fruit",
        "orders.btn_pause",
        "orders.chime_volume_label",
        "orders.col_actions",
        "orders.col_code",
        "orders.form_note",
        "presets.livestream",
        "presets.minimal",
        "settings.mode_compact",
        "settings.status_auto_hide_10m",
        "settings.status_auto_hide_1m",
        "settings.status_auto_hide_3m",
        "settings.status_auto_hide_5m",
        "tiers.purple",
    }),
    "de": frozenset({
        "app.edition_latin",
        "checklist.nb_game.exped",
        "conditions.win",
        "conditions.winter",
        "feedback.button",
        "history.farm_rate",
        "orders.btn_pause",
        "orders.col_code",
        "orders.col_status",
        "orders.form_optional",
        "orders.quick_uid_placeholder",
        "presets.livestream",
        "presets.minimal",
        "profiles.col_server",
        "profiles.field_server",
        "report_issue.cat_updater",
        "settings.diag_app_label",
        "settings.group_overlay",
        "settings.nav_hud_overlay",
        "settings.nav_updates",
        "settings.section_updates",
        "settings.theme_system",
        "status_bar.farm_rate",
        "status_bar.telemetry",
        "tiers.gold",
        "tray.tooltip_update_available",
    }),
    "pt": frozenset({
        "history.col_fauna",
        "orders.chime_volume_label",
        "orders.col_status",
        "presets.livestream",
    }),
    "tr": frozenset({
        "presets.minimal",
    }),
    "it": frozenset({
        "app.edition_latin",
        "conditions.aut",
        "feedback.button",
        "history.col_fauna",
        "orders.chime_volume_label",
        "presets.livestream",
        "profiles.col_server",
        "profiles.field_server",
    }),
}

_FORBIDDEN_ENGLISH_WIDGET_TEXTS: frozenset[str] = frozenset({
    "Orders",
    "In Progress (0)",
    "Queue (0)",
    "History (0)",
    "Orders Overlay",
    "Reset Position",
    "+ Add Order",
    "Today: 0 done",
    "No active order",
    "No queued orders",
    "Click \"+ Add Order\" to create a new order or start one from the queue.",
    "The order queue is currently empty.",
    "Game Not Found",
    "Delete Profile",
    "Current Account",
    "UID Not Detected",
    "Search items...",
    "Search settings...",
    "Export Backup",
    "Restore Backup",
    "Reset Defaults",
    "Clear Cache",
    "Clear Temp Files",
    "Apply Retention",
    "Copy Diagnostics",
    "Export Diagnostics ZIP",
    "Phím tắt toàn cục đang hoạt động.",
})


def _collect_widget_texts(widget) -> list[str]:
    texts: list[str] = []
    cls = widget.winfo_class()
    for attr in ("_text", "_placeholder", "_label"):
        v = getattr(widget, attr, None)
        if isinstance(v, str) and v.strip():
            texts.append(v.strip())
    try:
        raw = widget.cget("text")
        if isinstance(raw, str) and raw.strip():
            texts.append(raw.strip())
    except Exception:
        pass
    if cls == "Treeview":
        try:
            for col in widget["columns"]:
                heading = widget.heading(col).get("text", "")
                if heading:
                    texts.append(str(heading).strip())
        except Exception:
            pass
    if cls == "Canvas":
        try:
            for item in widget.find_all():
                if widget.type(item) == "text":
                    ct = widget.itemcget(item, "text")
                    if ct and ct.strip():
                        texts.append(ct.strip())
        except Exception:
            pass
    for child in widget.winfo_children():
        texts.extend(_collect_widget_texts(child))
    return texts


class _FakeHudOcr:
    """Minimal read-only stub OCR provider returning scripted lines for 1-shot HUD probes."""

    def __init__(self, lines_by_call: list[list[tuple[str, float]]], *, rec_lang: str = "latin") -> None:
        self._lines = list(lines_by_call)
        self.recognizer_language = rec_lang
        self.calls = 0

    def read(self, frame, vision) -> OcrResult:
        idx = min(self.calls, len(self._lines) - 1) if self._lines else -1
        self.calls += 1
        lines = tuple(self._lines[idx]) if idx >= 0 else ()
        text = " ".join(txt for txt, _ in lines)
        conf = max((sc for _, sc in lines), default=0.0)
        return OcrResult(
            texts={"hud_lang": text} if text else {},
            confidence=conf,
            field_confidence={"hud_lang": conf} if text else {},
            lines={"hud_lang": lines} if lines else {},
        )


def _dummy_nonblack_frame() -> CaptureFrame:
    payload = bytes([40, 80, 120, 255]) * (1280 * 720)
    return CaptureFrame(
        frame_id="test-hud-lang-frame",
        captured_at=datetime(2026, 12, 29, 0, 0, tzinfo=timezone.utc),
        width=1280,
        height=720,
        payload=payload,
        pixel_format="BGRA32",
    )


class TestAll15LocalesTranslationCompleteness(unittest.TestCase):
    def test_15_locales_key_placeholder_and_zero_english_leaks(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(), {})

        en = load_locale_strings("en")
        en_keys = set(en.keys())
        en_placeholders = {k: sorted(_PLACEHOLDER_RE.findall(v)) for k, v in en.items()}

        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            self.assertEqual(set(strings.keys()), en_keys, f"Key mismatch in {code}.json")
            empty_keys = [k for k, v in strings.items() if not str(v).strip()]
            self.assertEqual(empty_keys, [], f"Empty strings in {code}.json: {empty_keys}")

            for key, en_ph in en_placeholders.items():
                actual_ph = sorted(_PLACEHOLDER_RE.findall(strings[key]))
                self.assertEqual(
                    actual_ph,
                    en_ph,
                    f"Placeholder mismatch in {code}.json[{key}]: {strings[key]!r} vs EN {en[key]!r}",
                )

            if code == "vi":
                bad_vi = [
                    k for k, v in strings.items()
                    if "chỉ đọc" in v.casefold() or "đọc-only" in v.casefold()
                ]
                self.assertEqual(bad_vi, [], f"Forbidden VI phrasing found: {bad_vi}")

            if code != "en":
                allowed = _UNIVERSAL_EXACT_KEYS | _LOCALE_COGNATE_KEYS.get(code, frozenset())
                leaked = [
                    (k, strings[k])
                    for k in sorted(en_keys)
                    if strings[k] == en[k] and k not in allowed
                ]
                self.assertEqual(
                    leaked,
                    [],
                    f"Untranslated English leaks in {code}.json ({len(leaked)}): {leaked[:15]}",
                )

    def test_official_game_terminology_and_catalog_15_languages(self) -> None:
        with sqlite3.connect(BUNDLED_CATALOG) as con:
            rows = dict(con.execute("SELECT lang, COUNT(*) FROM entity_i18n GROUP BY lang").fetchall())
        for code in SUPPORTED_LANGUAGES:
            self.assertGreaterEqual(
                rows.get(code, 0),
                2000,
                f"Expected >= 2000 official entity_i18n rows for {code}, got {rows.get(code, 0)}",
            )

        expected_galaxy = {
            "th": ("เหอเซี่ย", "ทัฟเฟ่"),
            "ja": ("ヘシャ", "タファ"),
            "ko": ("헤샤", "타파"),
            "zh-CN": ("禾夏", "塔法"),
            "zh-TW": ("禾夏", "塔法"),
            "ru": ("Хэся", "Тафис"),
        }
        for code, (hexia, taffeh) in expected_galaxy.items():
            self.assertIn(hexia, t("conditions.star_island_hexia", code))
            self.assertIn(taffeh, t("conditions.star_island_taffeh", code))

        for code in ("th", "ja", "zh-CN", "zh-TW", "ko", "ru"):
            self.assertNotEqual(format_orders_footer_text("active", 2, locale=code), "2 queued orders")
            self.assertNotEqual(format_orders_footer_text("idle", 0, locale=code), "No orders yet")
            items = build_tray_menu_items(attached=False, overlay_running=False, locale=code)
            labels = [it.label for it in items if it.label]
            self.assertNotIn("Game Not Found", labels)
            self.assertNotIn("Check for Updates", labels)
            self.assertNotIn("Toggle Overlay", labels)
            tip = build_tray_tooltip(attached=False, overlay_running=False, locale=code)
            self.assertNotIn("Game Not Found", tip)

    def test_15_language_hud_auto_detection_and_disambiguation(self) -> None:
        backpack_only = {
            "vi": ["Ba Lô"],
            "en": ["Backpack"],
            "id": ["Ransel"],
            "fr": ["Sac à dos"],
            "de": ["Rucksack"],
            "tr": ["Sırt Çantası"],
            "it": ["Zaino"],
            "ja": ["バッグ"],
            "ko": ["배낭"],
            "ru": ["Рюкзак"],
            "th": ["กระเป๋า"],
        }
        for code, lines in backpack_only.items():
            det, _hits = detect_hud_game_language(lines)
            self.assertEqual(det, code, f"Backpack-only detection failed for {code}")

        self.assertEqual(detect_hud_game_language(["Mochila"])[0], None)
        self.assertEqual(detect_hud_game_language(["背包"])[0], None)

        top_right = {
            "es": ["Mochila", "Centro de eventos"],
            "pt": ["Mochila", "Central de eventos"],
            "zh-CN": ["背包", "活动中心"],
            "zh-TW": ["背包", "活動中心"],
        }
        for code, lines in top_right.items():
            det, _hits = detect_hud_game_language(lines)
            self.assertEqual(det, code, f"Top-right disambiguation failed for {code}")

    def test_installed_nonlatin_1shot_probe_and_live_ocr_hot_switch(self) -> None:
        frame = _dummy_nonblack_frame()
        latin_stub = _FakeHudOcr([[("", 0.0)], [("", 0.0)]], rec_lang="latin")
        thai_stub = _FakeHudOcr([[("กระเป๋า", 0.96)]], rec_lang="thai")
        det, hits = detect_game_language_from_hud_frame(
            frame,
            latin_stub,
            allowed_languages=SUPPORTED_LANGUAGES,
            fallback_ocr_providers=[(thai_stub, ("th",))],
        )
        self.assertEqual(det, "th")
        self.assertIn("กระเป๋า", hits)

        ov = DesktopOverlay.__new__(DesktopOverlay)
        ov.settings = OverlaySettings(language="vi", game_language="auto")
        ov.status_settings = OverlaySettings(language="vi", game_language="auto")
        ov._settings_store = None
        ov._status_settings_store = None
        ov._detected_game_language = None
        ov._detected_game_language_source = None

        old_ocr = mock.MagicMock(spec=OnnxOcrProvider)
        old_ocr.recognizer_language = "latin"
        new_ocr = mock.MagicMock(spec=OnnxOcrProvider)
        new_ocr.recognizer_language = "thai"

        ov.observer = SimpleNamespace(_ocr=old_ocr)
        primary_actor = SimpleNamespace(ocr=old_ocr)
        ownership_res = SimpleNamespace(ocr=old_ocr)
        ov.catch_panel_adapter = SimpleNamespace(
            ocr=old_ocr,
            _primary_actor=primary_actor,
            ownership_resolver=ownership_res,
            _slot_ocr_cache={"slot0": ("stale",)},
        )
        ov.hud_metrics_adapter = SimpleNamespace(ocr=old_ocr)
        ov.current_fish_adapter = SimpleNamespace(ocr=old_ocr)
        ov.uid_adapter = SimpleNamespace(ocr=old_ocr)
        ov._save_hud_metrics = lambda: None
        ov._refresh_ui_font_for_language = lambda _lang: None
        ov._rerender_visible_surfaces_for_settings = lambda **_kw: None

        with LocalDatabase(BUNDLED_CATALOG, read_only=True) as db:
            ov.catch_panel_recognizer = CatchPanelRecognizer(db, game_language="auto")
            ov.activity_banner_recognizer = ActivityBannerRecognizer(db, game_language="auto")

            with mock.patch("fishing_intelligence.ocr.catch_panel_ocr_provider", return_value=new_ocr):
                changed = ov._apply_detected_game_language("th", source="hud_top_right", rerender=False)

            self.assertTrue(changed)
            self.assertEqual(ov._detected_game_language, "th")
            self.assertEqual(ov._active_app_language(), "th")
            self.assertIs(ov.observer._ocr, new_ocr)
            self.assertIs(ov.catch_panel_adapter.ocr, new_ocr)
            self.assertIs(primary_actor.ocr, new_ocr)
            self.assertIs(ownership_res.ocr, new_ocr)
            self.assertIs(ov.hud_metrics_adapter.ocr, new_ocr)
            self.assertIs(ov.current_fish_adapter.ocr, new_ocr)
            self.assertIs(ov.uid_adapter.ocr, new_ocr)
            self.assertEqual(ov.catch_panel_adapter._slot_ocr_cache, {})
            self.assertEqual(ov.catch_panel_recognizer.detected_game_language, "th")
            self.assertEqual(ov.activity_banner_recognizer.detected_game_language, "th")

            for lang, rec_name in (("ja", "japan"), ("zh-CN", "ch"), ("ru", "cyrillic"), ("vi", "latin")):
                mock_rec = mock.MagicMock(spec=OnnxOcrProvider)
                mock_rec.recognizer_language = rec_name
                ov.settings = OverlaySettings(language=lang, game_language=lang)
                with mock.patch("fishing_intelligence.ocr.catch_panel_ocr_provider", return_value=mock_rec):
                    reloaded = ov._hot_reload_ocr_for_language(lang)
                ov._sync_recognizer_game_language()
                self.assertTrue(reloaded, f"OCR did not hot-reload for {lang}")
                self.assertIs(ov.catch_panel_adapter.ocr, mock_rec)
                self.assertEqual(ov.catch_panel_recognizer.game_language, lang)
                self.assertEqual(ov.activity_banner_recognizer.game_language, lang)

    def test_live_manager_window_zero_english_leaks_in_th_ja_zh_cn(self) -> None:
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding

        with tempfile.TemporaryDirectory(prefix="pep-i18n-15-") as td:
            data_dir = Path(td)
            complete_onboarding(data_dir, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=data_dir,
                edition="unified",
                enable_tray=False,
                run_onboarding=False,
                auto_check_on_startup=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.window.withdraw()
                self.assertTrue(app.evaluate_detected_game_language_prompt("th"))
                self.assertEqual(app._lang_autoprompt_code, "th")

                for lang in ("th", "ja", "zh-CN"):
                    app.language = lang
                    app._rebuild_preserving_state()
                    app.root.update_idletasks()
                    app.root.update()

                    for tab_name, tab_widget in (
                        ("orders", app.tab_orders),
                        ("history", app.tab_history),
                        ("profiles", app.tab_profiles),
                        ("settings", app.tab_settings),
                    ):
                        app.notebook.select(tab_widget)
                        app.root.update_idletasks()
                        texts = _collect_widget_texts(tab_widget)
                        leaks = sorted({txt for txt in texts if txt in _FORBIDDEN_ENGLISH_WIDGET_TEXTS})
                        self.assertEqual(
                            leaks,
                            [],
                            f"Leftover English/VI strings in {lang} {tab_name} tab: {leaks}",
                        )

                    footer_texts = _collect_widget_texts(app._footer)
                    footer_leaks = sorted({txt for txt in footer_texts if txt in _FORBIDDEN_ENGLISH_WIDGET_TEXTS})
                    self.assertEqual(
                        footer_leaks,
                        [],
                        f"Leftover English strings in {lang} footer: {footer_leaks}",
                    )
                    self.assertNotEqual(getattr(app.live_status_pill, "_text", ""), "Game Not Found")
                    self.assertNotEqual(getattr(app._main_nav_items[3], "_label", ""), "Orders")
            finally:
                try:
                    app.exit_application(cleanup_staged_update=True)
                except Exception:
                    try:
                        app.root.destroy()
                    except Exception:
                        pass

    def test_all_15_locales_checklist_overlay_pil_fonts_and_instant_ui_switch(self) -> None:
        from fishing_intelligence.checklist_overlay_render import (
            render_checklist_overlay_image,
            resolve_checklist_overlay_state,
        )
        from fishing_intelligence.daily_checklist import DailyChecklistStore
        from fishing_intelligence.hud_render import (
            _load_pil_font,
            pil_font_has_glyph,
            render_activity_layered_image,
            render_status_bar_image,
        )
        from fishing_intelligence.manager_window import PepHudManagerWindow
        from fishing_intelligence.onboarding import complete_onboarding
        from fishing_intelligence.ui_theme import resolve_theme

        clear_locale_cache()
        en_overlay_title = t("checklist.overlay_title", "en")
        en_snow = t("checklist.task.planet_snowmen", "en")
        script_ranges = {
            "th": (0x0E00, 0x0E7F, "\u0e01"),
            "ru": (0x0400, 0x04FF, "\u0414"),
            "ko": (0xAC00, 0xD7AF, "\ud55c"),
            "ja": (0x3040, 0x9FFF, "\u3042"),
            "zh-CN": (0x4E00, 0x9FFF, "\u4e2d"),
            "zh-TW": (0x4E00, 0x9FFF, "\u7e41"),
        }
        tok = resolve_theme("dark")
        fixed_utc = datetime(2026, 4, 15, 10, 0, 0, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory(prefix="pep-15lang-pil-", ignore_cleanup_errors=True) as td:
            d = Path(td)
            store = DailyChecklistStore(data_dir=d)
            for code in SUPPORTED_LANGUAGES:
                ct = t("checklist.overlay_title", code)
                sn = t("checklist.task.planet_snowmen", code)
                self.assertTrue(ct and ct != "checklist.overlay_title", code)
                if code != "en":
                    self.assertNotEqual(ct, en_overlay_title, f"{code} fell back to English title")
                    self.assertNotEqual(sn, en_snow, f"{code} fell back to English task")
                if code in script_ranges:
                    lo, hi, probe = script_ranges[code]
                    self.assertTrue(any(lo <= ord(c) <= hi for c in ct), f"{code} missing script in {ct!r}")
                    fnt = _load_pil_font(22, locale=code, data_dir=d)
                    self.assertTrue(pil_font_has_glyph(fnt, probe), f"{code} PIL font lacks glyph {probe!r}")
                vis, all_p = store.build_overlay_items_pair("u1", server_region="asia", now_utc=fixed_utc, locale=code)
                st = resolve_checklist_overlay_state(
                    visible_items=vis, all_pinned_items=all_p, seconds_to_reset=3600, daily_period_key="2026-04-15",
                )
                rendered = render_checklist_overlay_image(st, tok, scale=1.0, locale=code, data_dir=d)
                self.assertGreater(rendered.width, 120, code)
                self.assertGreater(rendered.height, 80, code)
                if code != "en":
                    self.assertNotIn("Daily Tasks", rendered.rendered_strings, code)
                act_img, _ = render_activity_layered_image(
                    320, 72, tok, title=ct, meta_lines=(sn,), scale=1.0, locale=code,
                )
                self.assertIsNotNone(act_img, code)
                st_img = render_status_bar_image(260, 44, (), tok, scale=1.0, locale=code)
                self.assertIsNotNone(st_img, code)

            complete_onboarding(d, language="vi", shortcut_requested=False)
            app = PepHudManagerWindow(
                data_dir=d,
                edition="unified",
                enable_tray=False,
                run_onboarding=False,
                auto_check_on_startup=False,
                game_running_fn=lambda: False,
                overlay_running_fn=lambda: False,
            )
            try:
                app.window.withdraw()
                for code in ("th", "ja", "zh-CN", "ko", "ru", "fr", "vi"):
                    disp = app._lang_code_to_display[code]
                    app._lang_choice_var.set(disp)
                    app._on_language_changed()
                    self.assertEqual(app.language, code, f"UI switch failed for {code}")
                    self.assertEqual(app._coerce_language_for_build(code), code)
            finally:
                app.exit_application(stop_running_overlay=False)

        det_th, hits_th = detect_hud_game_language(["ฤดูหิมะโปรย", "กิจกรรม", "กระเป๋าเป้", "รอยเท้า"])
        self.assertEqual(det_th, "th")
        self.assertTrue(len(hits_th) >= 2)


if __name__ == "__main__":
    unittest.main()
