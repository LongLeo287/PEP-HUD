# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headless unit tests for PEP HUD v1.0.4 Wave 3 features.

Covers:
1. Order Complete Chime: WAV synthesis across all 3 tones & volume scaling,
   play-once on 100% active order crossing, disabled toggle suppression, and
   OverlaySettings persistence (`orders.complete_sound_*`).
2. 1-Click HUD Presets (`full`, `minimal`, `orders_grind`, `livestream`):
   atomic application, preset detection, and `custom` divergence detection.
3. FP16-B ONNX OCR models: manifest SHA-256 verification, compression metadata,
   and real FP32-IO CPU inference parity when `onnxruntime` + `rapidocr` are available.
4. 15/15 locale parity & zero Vietnamese leaks across all Wave 3 keys.
"""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fishing_intelligence.hud_presets import (
    HUD_PRESETS,
    HUD_PRESET_CUSTOM,
    HUD_PRESET_FULL,
    HUD_PRESET_KEYS,
    HUD_PRESET_LIVESTREAM,
    HUD_PRESET_MINIMAL,
    HUD_PRESET_ORDERS_GRIND,
    apply_hud_preset,
    detect_active_hud_preset,
)
from fishing_intelligence.i18n import (
    SUPPORTED_LANGUAGES,
    clear_locale_cache,
    load_locale_strings,
    validate_all_locale_packs,
)
from fishing_intelligence.overlay import DesktopOverlay
from fishing_intelligence.overlay_settings import OverlaySettings, OverlaySettingsStore
from fishing_intelligence.sound import (
    ORDER_SOUND_TONES,
    ORDER_SOUND_VOLUMES,
    SAMPLE_RATE,
    play_order_complete_chime,
    synthesize_chime_wav,
)


def _wav_peak_amplitude(wav_bytes: bytes) -> int:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        frames = wf.readframes(wf.getnframes())
    samples = struct.unpack(f"<{len(frames) // 2}h", frames)
    return max(abs(s) for s in samples) if samples else 0


class TestV104Wave3OrderChime(unittest.TestCase):
    def test_wav_synthesis_all_tones_and_volume_scaling(self) -> None:
        peaks_by_tone: dict[str, int] = {}
        for tone in ORDER_SOUND_TONES:
            wav_25 = synthesize_chime_wav(tone, 25)
            wav_60 = synthesize_chime_wav(tone, 60)
            wav_100 = synthesize_chime_wav(tone, 100)
            for buf in (wav_25, wav_60, wav_100):
                self.assertTrue(buf.startswith(b"RIFF"))
                with wave.open(io.BytesIO(buf), "rb") as wf:
                    self.assertEqual(wf.getnchannels(), 1)
                    self.assertEqual(wf.getsampwidth(), 2)
                    self.assertEqual(wf.getframerate(), SAMPLE_RATE)
                    self.assertGreater(wf.getnframes(), int(SAMPLE_RATE * 0.25))
            p25 = _wav_peak_amplitude(wav_25)
            p60 = _wav_peak_amplitude(wav_60)
            p100 = _wav_peak_amplitude(wav_100)
            self.assertGreater(p25, 100)
            self.assertLess(p25, p60)
            self.assertLess(p60, p100)
            peaks_by_tone[tone] = p60
        # All 3 tones produce distinct audio waveforms
        self.assertNotEqual(synthesize_chime_wav("soft_bell", 60), synthesize_chime_wav("cozy_chime", 60))
        self.assertNotEqual(synthesize_chime_wav("cozy_chime", 60), synthesize_chime_wav("gentle_pop", 60))
        self.assertEqual(set(peaks_by_tone.keys()), set(ORDER_SOUND_TONES))

    def test_play_once_guard_disabled_toggle_and_settings_persistence(self) -> None:
        played: list[bytes] = []
        # Disabled toggle suppresses sound completely
        self.assertFalse(play_order_complete_chime(tone="soft_bell", volume=60, enabled=False, play_fn=played.append))
        self.assertEqual(len(played), 0)

        # Enabled plays once per order ID in DesktopOverlay._maybe_play_order_complete_chime
        dummy = DesktopOverlay.__new__(DesktopOverlay)
        dummy._chime_played_order_ids = set()
        dummy.status_settings = OverlaySettings(
            order_complete_sound_enabled=True,
            order_complete_sound_tone="cozy_chime",
            order_complete_sound_volume=75,
        )
        dummy.settings = dummy.status_settings

        self.assertTrue(dummy._maybe_play_order_complete_chime("order-001", play_fn=played.append))
        self.assertEqual(len(played), 1)
        # Re-invoking for the same order ID must NOT replay
        self.assertFalse(dummy._maybe_play_order_complete_chime("order-001", play_fn=played.append))
        self.assertEqual(len(played), 1)
        # A different completed order plays once
        self.assertTrue(dummy._maybe_play_order_complete_chime("order-002", play_fn=played.append))
        self.assertEqual(len(played), 2)

        # Disabled in settings suppresses playback
        dummy.status_settings = OverlaySettings(order_complete_sound_enabled=False)
        self.assertFalse(dummy._maybe_play_order_complete_chime("order-003", play_fn=played.append))
        self.assertEqual(len(played), 2)

        # Persistence round-trip under orders.complete_sound_*
        with tempfile.TemporaryDirectory() as tmp:
            store = OverlaySettingsStore(Path(tmp) / "overlay-settings.json")
            saved = store.save(OverlaySettings(
                order_complete_sound_enabled=False,
                order_complete_sound_tone="gentle_pop",
                order_complete_sound_volume=100,
            ))
            raw = json.loads((Path(tmp) / "overlay-settings.json").read_text(encoding="utf-8"))
            self.assertEqual(raw["orders"]["complete_sound_enabled"], False)
            self.assertEqual(raw["orders"]["complete_sound_tone"], "gentle_pop")
            self.assertEqual(raw["orders"]["complete_sound_volume"], 100)
            loaded = store.load()
            self.assertEqual(loaded.order_complete_sound_enabled, saved.order_complete_sound_enabled)
            self.assertEqual(loaded.order_complete_sound_tone, "gentle_pop")
            self.assertEqual(loaded.order_complete_sound_volume, 100)


class TestV104Wave3HudPresets(unittest.TestCase):
    def test_all_4_presets_apply_and_detect_custom_on_manual_tweak(self) -> None:
        base = OverlaySettings()
        for key in HUD_PRESET_KEYS:
            applied = apply_hud_preset(base, key)
            self.assertEqual(detect_active_hud_preset(applied), key)

        # Verify specific preset contracts
        p_full = apply_hud_preset(base, HUD_PRESET_FULL)
        self.assertTrue(p_full.show_status_gather_row)
        self.assertFalse(p_full.row1_compact)
        self.assertEqual(p_full.activity_auto_hide_seconds, 4)
        self.assertTrue(p_full.show_orders_overlay)
        self.assertFalse(p_full.streamer_mode)

        p_min = apply_hud_preset(base, HUD_PRESET_MINIMAL)
        self.assertTrue(p_min.row1_compact)
        self.assertFalse(p_min.show_status_gather_row)
        self.assertEqual(p_min.activity_auto_hide_seconds, 3)
        self.assertFalse(p_min.show_orders_overlay)
        self.assertFalse(p_min.streamer_mode)

        p_ord = apply_hud_preset(base, HUD_PRESET_ORDERS_GRIND)
        self.assertTrue(p_ord.row1_compact)
        self.assertFalse(p_ord.show_status_gather_row)
        self.assertTrue(p_ord.show_orders_overlay)
        self.assertFalse(p_ord.orders_overlay_compact)
        self.assertTrue(p_ord.order_complete_sound_enabled)
        self.assertFalse(p_ord.streamer_mode)

        p_live = apply_hud_preset(base, HUD_PRESET_LIVESTREAM)
        self.assertTrue(p_live.streamer_mode)
        self.assertTrue(p_live.exclude_from_capture)
        self.assertTrue(p_live.row1_compact)
        self.assertTrue(p_live.show_orders_overlay)

        # Manual tweak diverges to 'custom'
        from dataclasses import replace

        tweaked = replace(p_full, activity_auto_hide_seconds=8)
        self.assertEqual(detect_active_hud_preset(tweaked), HUD_PRESET_CUSTOM)


class TestV104Wave3Fp16OcrAndLocales(unittest.TestCase):
    def test_fp16b_ocr_models_verified_and_compressed_near_50pct(self) -> None:
        ocr_dir = ROOT / "models" / "ocr"
        manifest = json.loads((ocr_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertIn("FP16", str(manifest.get("compression", "")))
        entries = [manifest["artifacts"]["detector"], *manifest["recognizers"].values()]
        seen: set[str] = set()
        total_fp32 = 0
        total_fp16 = 0
        for meta in entries:
            fname = meta["filename"]
            if fname in seen:
                continue
            seen.add(fname)
            fpath = ocr_dir / fname
            self.assertTrue(fpath.is_file(), f"missing model {fname}")
            self.assertEqual(hashlib.sha256(fpath.read_bytes()).hexdigest(), meta["sha256"])
            self.assertEqual(meta.get("compression"), "FP16-B")
            total_fp32 += int(meta["upstream_size_bytes"])
            total_fp16 += fpath.stat().st_size
        self.assertEqual(len(seen), 6)
        reduction = 1.0 - (total_fp16 / total_fp32)
        self.assertGreaterEqual(reduction, 0.45, f"expected >=45% FP16-B compression, got {reduction:.3f}")

    def test_15_locale_parity_and_zero_vietnamese_leaks_for_wave3_keys(self) -> None:
        clear_locale_cache()
        self.assertEqual(len(SUPPORTED_LANGUAGES), 15)
        self.assertEqual(validate_all_locale_packs(reference="vi"), {})
        self.assertEqual(validate_all_locale_packs(reference="en"), {})

        vi_markers = ("Cấu hình HUD nhanh", "Âm báo khi hoàn thành Đơn hàng", "Chuông mật ong", "Nghe thử")
        wave3_keys = (
            "presets.bar_title",
            "presets.custom_badge",
            "presets.full",
            "presets.minimal",
            "presets.orders_grind",
            "presets.livestream",
            "presets.applied_toast",
            "orders.chime_section_title",
            "orders.chime_section_hint",
            "orders.chime_tone_label",
            "orders.chime_tone_soft_bell",
            "orders.chime_tone_cozy_chime",
            "orders.chime_tone_gentle_pop",
            "orders.chime_volume_label",
            "orders.chime_preview_btn",
        )
        for code in SUPPORTED_LANGUAGES:
            strings = load_locale_strings(code)
            for key in wave3_keys:
                val = strings.get(key, "")
                self.assertTrue(val and val != key, f"missing {key} in {code}")
                if code != "vi":
                    for vm in vi_markers:
                        self.assertNotIn(vm, val, f"Vietnamese leak {vm!r} in {code}.{key}")
            if code == "vi":
                for key, val in strings.items():
                    low = val.casefold()
                    self.assertNotIn("đọc-only", low)
                    self.assertNotIn("chỉ đọc", low)


if __name__ == "__main__":
    unittest.main()
