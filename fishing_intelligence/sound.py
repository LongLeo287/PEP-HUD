# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure-Python cozy audio chime synthesizer & non-blocking Windows playback.

Zero external audio libraries, zero third-party/copyrighted sound assets:
- Synthesizes 16-bit PCM mono 44.1 kHz WAV buffers in memory using standard
  ``wave``, ``math``, and ``struct`` with smooth attack/decay envelopes so
  every tone is warm, soft, and click-free.
- Plays asynchronously on Windows via ``winsound.PlaySound(wav, SND_MEMORY | SND_ASYNC)``.
- Safely no-ops on non-Windows hosts or when ``PEP_HUD_MUTE_AUDIO=1``.
"""

from __future__ import annotations

from functools import lru_cache
import io
import math
import os
import struct
import sys
from typing import Callable
import wave


SAMPLE_RATE = 44_100
ORDER_SOUND_TONES: tuple[str, ...] = ("soft_bell", "cozy_chime", "gentle_pop")
DEFAULT_ORDER_SOUND_TONE = "soft_bell"
ORDER_SOUND_VOLUMES: tuple[int, ...] = (25, 50, 60, 75, 100)
DEFAULT_ORDER_SOUND_VOLUME = 60
DEFAULT_ORDER_SOUND_ENABLED = True


def normalize_order_sound_tone(value: object) -> str:
    """Normalize persisted or caller-supplied chime tone name."""
    token = str(value or "").strip().casefold()
    return token if token in ORDER_SOUND_TONES else DEFAULT_ORDER_SOUND_TONE


def normalize_order_sound_volume(value: object) -> int:
    """Clamp chime volume to ``0..100`` (snapping valid ints cleanly)."""
    if isinstance(value, bool) or value is None:
        return DEFAULT_ORDER_SOUND_VOLUME
    try:
        raw = str(value).strip().rstrip("%")
        parsed = int(round(float(raw)))
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_ORDER_SOUND_VOLUME
    return max(0, min(100, parsed))


def _envelope(t: float, duration: float, *, attack: float = 0.012, decay_rate: float = 5.5) -> float:
    """Smooth raised-cosine attack + exponential decay with zero-click tail fade."""
    if t < 0.0 or t >= duration:
        return 0.0
    if t < attack:
        env = 0.5 * (1.0 - math.cos(math.pi * (t / attack)))
    else:
        env = math.exp(-decay_rate * (t - attack))
    tail_fade = min(0.035, duration * 0.2)
    rem = duration - t
    if rem < tail_fade:
        env *= 0.5 * (1.0 - math.cos(math.pi * (rem / tail_fade)))
    return max(0.0, env)


def _tone_sample(tone: str, t: float) -> float:
    two_pi = 2.0 * math.pi
    if tone == "cozy_chime":
        # Gentle 2-note ascending fifth (C5 -> G5) with soft major-third warmth
        s1 = 0.0
        if 0.0 <= t < 0.42:
            e1 = _envelope(t, 0.42, attack=0.014, decay_rate=5.8)
            s1 = e1 * (
                0.74 * math.sin(two_pi * 523.25 * t)
                + 0.20 * math.sin(two_pi * 1046.50 * t)
                + 0.06 * math.sin(two_pi * 659.25 * t)
            )
        s2 = 0.0
        t2 = t - 0.14
        if 0.0 <= t2 < 0.54:
            e2 = _envelope(t2, 0.54, attack=0.015, decay_rate=4.6)
            s2 = e2 * (
                0.76 * math.sin(two_pi * 783.99 * t2)
                + 0.18 * math.sin(two_pi * 1567.98 * t2)
                + 0.06 * math.sin(two_pi * 1174.66 * t2)
            )
        return 0.72 * (s1 + s2)

    if tone == "gentle_pop":
        # Subtle cozy marimba / wood-pop chime (D5 with crisp warm overtone + light second tap)
        s1 = 0.0
        if 0.0 <= t < 0.24:
            e1 = _envelope(t, 0.24, attack=0.008, decay_rate=11.5)
            f1 = 587.33 * (1.0 + 0.018 * math.exp(-38.0 * t))
            s1 = e1 * (
                0.82 * math.sin(two_pi * f1 * t)
                + 0.18 * math.sin(two_pi * (f1 * 2.0) * t) * math.exp(-16.0 * t)
            )
        s2 = 0.0
        t2 = t - 0.095
        if 0.0 <= t2 < 0.26:
            e2 = _envelope(t2, 0.26, attack=0.008, decay_rate=10.0)
            s2 = e2 * (
                0.80 * math.sin(two_pi * 880.0 * t2)
                + 0.14 * math.sin(two_pi * 1760.0 * t2) * math.exp(-18.0 * t2)
            )
        return 0.80 * (s1 + s2)

    # Default: soft_bell (warm honey harmonic bell ping at A5)
    e = _envelope(t, 0.58, attack=0.012, decay_rate=4.8)
    return e * (
        0.70 * math.sin(two_pi * 880.0 * t)
        + 0.22 * math.sin(two_pi * 1760.0 * t) * math.exp(-2.8 * t)
        + 0.08 * math.sin(two_pi * 2640.0 * t) * math.exp(-5.0 * t)
    )


def _tone_duration_seconds(tone: str) -> float:
    if tone == "cozy_chime":
        return 0.68
    if tone == "gentle_pop":
        return 0.36
    return 0.58


@lru_cache(maxsize=32)
def synthesize_chime_wav(
    tone: str = DEFAULT_ORDER_SOUND_TONE,
    volume: int = DEFAULT_ORDER_SOUND_VOLUME,
) -> bytes:
    """Synthesize a 16-bit mono 44.1 kHz WAV buffer for ``tone`` scaled by ``volume``."""
    norm_tone = normalize_order_sound_tone(tone)
    norm_vol = normalize_order_sound_volume(volume)
    duration = _tone_duration_seconds(norm_tone)
    n_samples = max(1, int(round(duration * SAMPLE_RATE)))
    # Cozy headroom (0.42 max full-scale at 100%) so the chime is warm and never startling
    gain = 0.42 * (norm_vol / 100.0)

    pcm = bytearray(n_samples * 2)
    inv_sr = 1.0 / SAMPLE_RATE
    for i in range(n_samples):
        sample = _tone_sample(norm_tone, i * inv_sr) * gain
        clamped = max(-0.98, min(0.98, sample))
        struct.pack_into("<h", pcm, i * 2, int(round(clamped * 32767.0)))

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm)
    return buf.getvalue()


def play_order_complete_chime(
    *,
    tone: str = DEFAULT_ORDER_SOUND_TONE,
    volume: int = DEFAULT_ORDER_SOUND_VOLUME,
    enabled: bool = True,
    play_fn: Callable[[bytes], None] | None = None,
) -> bool:
    """Play the Order Complete Chime asynchronously without blocking UI or gameplay.

    Returns True when playback was dispatched, False when muted/disabled/headless.
    """
    if not enabled:
        return False
    norm_vol = normalize_order_sound_volume(volume)
    if norm_vol <= 0:
        return False
    wav_bytes = synthesize_chime_wav(normalize_order_sound_tone(tone), norm_vol)
    if play_fn is not None:
        play_fn(wav_bytes)
        return True
    if os.environ.get("PEP_HUD_MUTE_AUDIO", "").strip() == "1":
        return False
    if sys.platform != "win32":
        return False
    try:
        import winsound

        winsound.PlaySound(wav_bytes, winsound.SND_MEMORY | winsound.SND_ASYNC)
        return True
    except Exception:
        return False


__all__ = [
    "DEFAULT_ORDER_SOUND_ENABLED",
    "DEFAULT_ORDER_SOUND_TONE",
    "DEFAULT_ORDER_SOUND_VOLUME",
    "ORDER_SOUND_TONES",
    "ORDER_SOUND_VOLUMES",
    "SAMPLE_RATE",
    "normalize_order_sound_tone",
    "normalize_order_sound_volume",
    "play_order_complete_chime",
    "synthesize_chime_wav",
]
