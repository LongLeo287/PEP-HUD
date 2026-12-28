# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Clean-room Win32 CCD HDR/DPI display probe & pure-NumPy Reinhard HDR->SDR ROI LUT.

Safety & read-only invariants:
- Strictly read-only Win32 queries (``QueryDisplayConfig``, ``DisplayConfigGetDeviceInfo``
  type 1/9/11, ``Shcore.GetDpiForMonitor``). Never modifies OS display or HDR settings.
- 100% fail-safe fallback returning ``hdr_active=False`` on non-Windows, older Windows,
  headless test runners, or any Win32 error.
- Pure-NumPy Reinhard HDR->SDR tone-map LUT operates ONLY on small cropped banner/UID
  ROIs when ``hdr_active=True`` and blown-out highlights are detected (0% GPU shader,
  0ms overhead on SDR screens).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from functools import lru_cache
import sys


_QDC_ONLY_ACTIVE_PATHS = 0x00000002
_DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME = 1
_DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
_DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11
_MDT_EFFECTIVE_DPI = 0
_MONITOR_DEFAULTTONEAREST = 2
_DEFAULT_SDR_WHITE_NITS = 203.0

_DLL_CACHE: dict[tuple[int, str], object] = {}


def _private_win32_dll(name: str):
    factory = getattr(ctypes, "WinDLL", None)
    if factory is None:
        raise OSError(f"ctypes.WinDLL unavailable for {name}")
    if isinstance(factory, type) and issubclass(factory, ctypes.CDLL):
        key = (id(factory), name)
        dll = _DLL_CACHE.get(key)
        if dll is None:
            dll = factory(name, use_last_error=True)
            _DLL_CACHE[key] = dll
        return dll
    return factory(name, use_last_error=True)


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _DISPLAYCONFIG_HEADER(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.UINT),
        ("size", wintypes.UINT),
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]


class _DISPLAYCONFIG_PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("rotation", wintypes.UINT),
        ("scaling", wintypes.UINT),
        ("refreshRate", _DISPLAYCONFIG_RATIONAL),
        ("scanLineOrdering", wintypes.UINT),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _DISPLAYCONFIG_PATH_SOURCE_INFO),
        ("targetInfo", _DISPLAYCONFIG_PATH_TARGET_INFO),
        ("flags", wintypes.UINT),
    ]


class _DISPLAYCONFIG_SOURCE_DEVICE_NAME(ctypes.Structure):
    _fields_ = [("header", _DISPLAYCONFIG_HEADER), ("viewGdiDeviceName", wintypes.WCHAR * 32)]


class _DISPLAYCONFIG_ADVANCED_COLOR_INFO(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_HEADER),
        ("value", wintypes.UINT),
        ("colorEncoding", wintypes.UINT),
        ("bitsPerColorChannel", wintypes.UINT),
    ]


class _DISPLAYCONFIG_SDR_WHITE_LEVEL(ctypes.Structure):
    _fields_ = [
        ("header", _DISPLAYCONFIG_HEADER),
        ("SDRWhiteLevel", wintypes.ULONG),
    ]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


@dataclass(frozen=True, slots=True)
class DisplayHdrDpiInfo:
    """Read-only CCD HDR & monitor DPI telemetry for a target window/monitor."""

    hdr_active: bool
    detail: str
    monitor_handle: int | None = None
    monitor_name: str | None = None
    sdr_white_nits: float = _DEFAULT_SDR_WHITE_NITS
    bits_per_channel: int = 8
    dpi_x: int = 96
    dpi_y: int = 96
    dpi_scale: float = 1.0


def _query_monitor_dpi(hmon: int | None) -> tuple[int, int, float]:
    """Query per-monitor effective DPI via ``Shcore.GetDpiForMonitor`` (fail-safe to 96)."""
    if sys.platform != "win32" or not hmon:
        return (96, 96, 1.0)
    try:
        shcore = _private_win32_dll("shcore")
        get_dpi = getattr(shcore, "GetDpiForMonitor", None)
        if get_dpi is None:
            return (96, 96, 1.0)
        get_dpi.argtypes = (
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(wintypes.UINT),
        )
        get_dpi.restype = ctypes.c_long
        dpi_x = wintypes.UINT(96)
        dpi_y = wintypes.UINT(96)
        if int(get_dpi(wintypes.HANDLE(hmon), _MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y))) == 0:
            dx = max(72, int(dpi_x.value))
            dy = max(72, int(dpi_y.value))
            return (dx, dy, round(dx / 96.0, 4))
    except Exception:
        pass
    return (96, 96, 1.0)


def query_display_hdr_dpi(window_handle: int | None = None) -> DisplayHdrDpiInfo:
    """Detect HDR state, real SDR white level (nits), and monitor DPI via Win32 CCD & Shcore.

    Always fails safe to ``hdr_active=False`` on non-Windows, older Windows builds,
    headless environments, or Win32 query errors — never raises.
    """
    if sys.platform != "win32":
        return DisplayHdrDpiInfo(False, "non-windows")
    try:
        user32 = _private_win32_dll("user32")
        monitor_name: str | None = None
        hmon: int | None = None
        if window_handle:
            user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
            user32.MonitorFromWindow.restype = wintypes.HANDLE
            raw_hmon = user32.MonitorFromWindow(wintypes.HWND(int(window_handle)), _MONITOR_DEFAULTTONEAREST)
            hmon = int(raw_hmon) if raw_hmon else None
        else:
            user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
            user32.MonitorFromPoint.restype = wintypes.HANDLE
            raw_hmon = user32.MonitorFromPoint(wintypes.POINT(0, 0), _MONITOR_DEFAULTTONEAREST)
            hmon = int(raw_hmon) if raw_hmon else None

        if hmon:
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.c_void_p)
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            if user32.GetMonitorInfoW(wintypes.HANDLE(hmon), ctypes.byref(info)):
                monitor_name = str(info.szDevice) or None

        dpi_x, dpi_y, dpi_scale = _query_monitor_dpi(hmon)

        user32.GetDisplayConfigBufferSizes.argtypes = (
            wintypes.UINT,
            ctypes.POINTER(wintypes.UINT),
            ctypes.POINTER(wintypes.UINT),
        )
        user32.GetDisplayConfigBufferSizes.restype = wintypes.LONG
        user32.QueryDisplayConfig.argtypes = (
            wintypes.UINT,
            ctypes.POINTER(wintypes.UINT),
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.UINT),
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        user32.QueryDisplayConfig.restype = wintypes.LONG
        user32.DisplayConfigGetDeviceInfo.argtypes = (ctypes.c_void_p,)
        user32.DisplayConfigGetDeviceInfo.restype = wintypes.LONG

        num_paths = wintypes.UINT(0)
        num_modes = wintypes.UINT(0)
        if (
            user32.GetDisplayConfigBufferSizes(
                _QDC_ONLY_ACTIVE_PATHS, ctypes.byref(num_paths), ctypes.byref(num_modes)
            )
            != 0
            or num_paths.value == 0
        ):
            return DisplayHdrDpiInfo(
                False,
                "display-config-unavailable",
                monitor_handle=hmon,
                monitor_name=monitor_name,
                dpi_x=dpi_x,
                dpi_y=dpi_y,
                dpi_scale=dpi_scale,
            )

        paths = (_DISPLAYCONFIG_PATH_INFO * num_paths.value)()
        modes = (ctypes.c_byte * (num_modes.value * 64))()
        if (
            user32.QueryDisplayConfig(
                _QDC_ONLY_ACTIVE_PATHS,
                ctypes.byref(num_paths),
                paths,
                ctypes.byref(num_modes),
                modes,
                None,
            )
            != 0
        ):
            return DisplayHdrDpiInfo(
                False,
                "display-config-query-failed",
                monitor_handle=hmon,
                monitor_name=monitor_name,
                dpi_x=dpi_x,
                dpi_y=dpi_y,
                dpi_scale=dpi_scale,
            )

        matched_bpc = 8
        matched_sdr_nits = _DEFAULT_SDR_WHITE_NITS
        for idx in range(num_paths.value):
            path = paths[idx]
            src_name = _DISPLAYCONFIG_SOURCE_DEVICE_NAME()
            src_name.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_SOURCE_NAME
            src_name.header.size = ctypes.sizeof(_DISPLAYCONFIG_SOURCE_DEVICE_NAME)
            src_name.header.adapterId = path.sourceInfo.adapterId
            src_name.header.id = path.sourceInfo.id
            matched_monitor = monitor_name is None
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(src_name)) == 0 and monitor_name:
                matched_monitor = str(src_name.viewGdiDeviceName).casefold() == monitor_name.casefold()
            if not matched_monitor:
                continue

            # Type 11: SDR white level (1000 == 80 nits per Win32 CCD specification).
            sdr_level = _DISPLAYCONFIG_SDR_WHITE_LEVEL()
            sdr_level.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
            sdr_level.header.size = ctypes.sizeof(_DISPLAYCONFIG_SDR_WHITE_LEVEL)
            sdr_level.header.adapterId = path.targetInfo.adapterId
            sdr_level.header.id = path.targetInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(sdr_level)) == 0 and sdr_level.SDRWhiteLevel > 0:
                # Clamp to sane display luminance range [80..1000] nits.
                matched_sdr_nits = max(80.0, min(1000.0, (float(sdr_level.SDRWhiteLevel) / 1000.0) * 80.0))

            # Type 9: Advanced Color Info (bit 1 == advancedColorEnabled / HDR active).
            color_info = _DISPLAYCONFIG_ADVANCED_COLOR_INFO()
            color_info.header.type = _DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO
            color_info.header.size = ctypes.sizeof(_DISPLAYCONFIG_ADVANCED_COLOR_INFO)
            color_info.header.adapterId = path.targetInfo.adapterId
            color_info.header.id = path.targetInfo.id
            if user32.DisplayConfigGetDeviceInfo(ctypes.byref(color_info)) == 0:
                matched_bpc = max(8, int(color_info.bitsPerColorChannel or 8))
                hdr_enabled = bool(color_info.value & 0x02)
                if hdr_enabled:
                    return DisplayHdrDpiInfo(
                        True,
                        f"hdr-enabled monitor={monitor_name or 'active'} bpc={matched_bpc} "
                        f"sdr_white={matched_sdr_nits:.0f}nits dpi={dpi_x}",
                        monitor_handle=hmon,
                        monitor_name=monitor_name,
                        sdr_white_nits=matched_sdr_nits,
                        bits_per_channel=matched_bpc,
                        dpi_x=dpi_x,
                        dpi_y=dpi_y,
                        dpi_scale=dpi_scale,
                    )

        return DisplayHdrDpiInfo(
            False,
            f"sdr monitor={monitor_name or 'active'} bpc={matched_bpc} dpi={dpi_x}",
            monitor_handle=hmon,
            monitor_name=monitor_name,
            sdr_white_nits=matched_sdr_nits,
            bits_per_channel=matched_bpc,
            dpi_x=dpi_x,
            dpi_y=dpi_y,
            dpi_scale=dpi_scale,
        )
    except Exception as exc:
        return DisplayHdrDpiInfo(False, f"hdr-probe-skipped:{type(exc).__name__}")


@lru_cache(maxsize=16)
def reinhard_hdr_to_sdr_lut(sdr_white_nits: float = _DEFAULT_SDR_WHITE_NITS) -> bytes:
    """Build a cached 256-entry uint8 Reinhard HDR->SDR highlight-shoulder LUT.

    Preserves midtones/shadows cleanly while compressing over-exposed HDR highlights
    using a Reinhard shoulder curve calibrated to the display's SDR white level.
    """
    import numpy as np

    nits = max(80.0, min(1000.0, float(sdr_white_nits)))
    # Higher SDR white slider -> steeper highlight shoulder compression to recover clipped white glyphs.
    white_scale = max(0.85, min(2.5, nits / 203.0))
    x = np.linspace(0.0, 1.0, 256, dtype=np.float32)
    # Convert sRGB-encoded uint8 intensity into linear domain, apply Reinhard shoulder above knee, encode back.
    lin = np.where(x <= 0.04045, x / 12.92, np.power((x + 0.055) / 1.055, 2.4))
    knee = 0.28
    over = np.maximum(0.0, lin - knee)
    boosted = over * (1.25 * white_scale)
    mapped_lin = np.where(
        lin <= knee,
        lin,
        knee + (1.0 - knee) * (boosted / (1.0 + boosted)),
    )
    mapped_lin = np.clip(mapped_lin, 0.0, 1.0)
    srgb = np.where(
        mapped_lin <= 0.0031308,
        12.92 * mapped_lin,
        1.055 * np.power(mapped_lin, 1.0 / 2.4) - 0.055,
    )
    lut = np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)
    # Keep endpoints strictly monotonic and bounded.
    lut[0] = 0
    return lut.tobytes()


def roi_has_blown_out_highlights(
    roi_pixels,
    *,
    clip_threshold: int = 245,
    clip_ratio_threshold: float = 0.20,
) -> tuple[bool, float]:
    """Return ``(is_overexposed, clipped_ratio)`` for a small cropped RGB/BGRA ROI."""
    import numpy as np

    arr = np.asarray(roi_pixels)
    if arr.ndim != 3 or arr.shape[2] < 3 or arr.size == 0:
        return (False, 0.0)
    rgb = arr[:, :, :3]
    if np.issubdtype(rgb.dtype, np.floating):
        clipped = (rgb > 1.02).any(axis=2)
    else:
        clipped = (rgb >= int(clip_threshold)).all(axis=2)
    ratio = float(clipped.mean())
    return (ratio >= float(clip_ratio_threshold), ratio)


def tonemap_roi_hdr_bgra(
    roi_pixels,
    *,
    hdr_active: bool = True,
    sdr_white_nits: float = _DEFAULT_SDR_WHITE_NITS,
    clip_threshold: int = 245,
    clip_ratio_threshold: float = 0.20,
    force: bool = False,
):
    """Apply lightweight pure-NumPy Reinhard HDR->SDR LUT ONLY to small over-exposed ROIs.

    - When ``hdr_active=False`` (all SDR displays): immediate O(1) pass-through (0 overhead).
    - When ``hdr_active=True`` on uint8 RGB/BGRA: checks ``roi_has_blown_out_highlights`` first;
      applies cached 256-entry Reinhard LUT only if highlights are blown out (or ``force=True``).
    - When float HDR (FP16/FP32) is provided: applies hue-preserving extended Reinhard -> uint8.
    """
    import numpy as np

    arr = np.asarray(roi_pixels)
    if arr.ndim != 3 or arr.shape[2] < 3:
        raise ValueError("tonemap_roi_hdr_bgra expects an HxWx3 or HxWx4 array")
    if not hdr_active and not force and not np.issubdtype(arr.dtype, np.floating):
        return arr

    if np.issubdtype(arr.dtype, np.floating):
        scale = 80.0 / max(1.0, float(sdr_white_nits))
        lin = np.maximum(0.0, arr[:, :, :3].astype(np.float32) * scale)
        lum = 0.2126 * lin[:, :, 0] + 0.7152 * lin[:, :, 1] + 0.0722 * lin[:, :, 2]
        mapped_lum = lum / (1.0 + lum)
        ratio = np.where(lum > 1e-6, mapped_lum / np.maximum(lum, 1e-6), 0.0)
        sdr_lin = np.clip(lin * ratio[:, :, None], 0.0, 1.0)
        srgb = np.where(
            sdr_lin <= 0.0031308,
            12.92 * sdr_lin,
            1.055 * np.power(sdr_lin, 1.0 / 2.4) - 0.055,
        )
        out_rgb = np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)
        if arr.shape[2] == 4:
            alpha = np.full(arr.shape[:2] + (1,), 255, dtype=np.uint8)
            return np.concatenate((out_rgb, alpha), axis=2)
        return out_rgb

    if not force:
        overexposed, _ = roi_has_blown_out_highlights(
            arr,
            clip_threshold=clip_threshold,
            clip_ratio_threshold=clip_ratio_threshold,
        )
        if not overexposed:
            return arr

    lut = np.frombuffer(reinhard_hdr_to_sdr_lut(round(float(sdr_white_nits), 1)), dtype=np.uint8)
    out_rgb = lut[arr[:, :, :3]]
    if arr.shape[2] == 4:
        return np.concatenate((out_rgb, arr[:, :, 3:4]), axis=2)
    return out_rgb


class _RTL_OSVERSIONINFOW(ctypes.Structure):
    _fields_ = [
        ("dwOSVersionInfoSize", wintypes.DWORD),
        ("dwMajorVersion", wintypes.DWORD),
        ("dwMinorVersion", wintypes.DWORD),
        ("dwBuildNumber", wintypes.DWORD),
        ("dwPlatformId", wintypes.DWORD),
        ("szCSDVersion", wintypes.WCHAR * 128),
    ]


def _query_windows_version_fast() -> tuple[int, int, int]:
    """Read OS major/minor/build via ``ntdll.RtlGetVersion`` in <1ms (zero subprocesses)."""
    if sys.platform != "win32":
        return (0, 0, 0)
    try:
        ntdll = _private_win32_dll("ntdll")
        rtl_ver = getattr(ntdll, "RtlGetVersion", None)
        if rtl_ver is not None:
            rtl_ver.argtypes = (ctypes.POINTER(_RTL_OSVERSIONINFOW),)
            rtl_ver.restype = ctypes.c_long
            info = _RTL_OSVERSIONINFOW()
            info.dwOSVersionInfoSize = ctypes.sizeof(_RTL_OSVERSIONINFOW)
            if int(rtl_ver(ctypes.byref(info))) == 0:
                return (int(info.dwMajorVersion), int(info.dwMinorVersion), int(info.dwBuildNumber))
    except Exception:
        pass
    try:
        v = sys.getwindowsversion()
        return (int(v.major), int(v.minor), int(v.build))
    except Exception:
        return (0, 0, 0)


def _format_aspect_ratio(width: int, height: int) -> str:
    """Return a clean human-readable aspect ratio (e.g. ``16:9``, ``16:10``, ``4:3``, ``21:9``)."""
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        return "unknown"
    ratio = w / h
    known = (
        (4.0 / 3.0, "4:3"),
        (16.0 / 10.0, "16:10"),
        (16.0 / 9.0, "16:9"),
        (21.0 / 9.0, "21:9"),
        (32.0 / 9.0, "32:9"),
        (5.0 / 4.0, "5:4"),
        (3.0 / 2.0, "3:2"),
    )
    for target, label in known:
        tol = 0.08 if label == "21:9" else 0.035
        if abs(ratio - target) <= tol:
            return label
    import math

    g = math.gcd(w, h)
    return f"{w // g}:{h // g}"


def collect_fast_env_snapshot(
    window_handle: int | None = None,
    *,
    client_size: tuple[int, int] | None = None,
) -> dict[str, object]:
    """Collect zero-PII Win32 display/OS environment metadata in <10ms (zero subprocesses).

    Never invokes ``powershell.exe`` or ``wmic.exe`` and never includes hostname,
    username, UID, monitor serials, or local file paths.
    """
    major, minor, build = _query_windows_version_fast()
    display_count = 1
    screen_w, screen_h = 0, 0
    if sys.platform == "win32":
        try:
            user32 = _private_win32_dll("user32")
            user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
            user32.GetSystemMetrics.restype = ctypes.c_int
            display_count = max(1, int(user32.GetSystemMetrics(80) or 1))  # SM_CMONITORS
            screen_w = max(0, int(user32.GetSystemMetrics(0) or 0))
            screen_h = max(0, int(user32.GetSystemMetrics(1) or 0))
        except Exception:
            pass

    hdr_info = query_display_hdr_dpi(window_handle)
    cw, ch = (0, 0)
    if client_size is not None and len(client_size) == 2:
        cw, ch = max(0, int(client_size[0])), max(0, int(client_size[1]))
    elif window_handle and sys.platform == "win32":
        try:
            user32 = _private_win32_dll("user32")
            rect = wintypes.RECT()
            user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
            user32.GetClientRect.restype = wintypes.BOOL
            if user32.GetClientRect(wintypes.HWND(int(window_handle)), ctypes.byref(rect)):
                cw = max(0, int(rect.right - rect.left))
                ch = max(0, int(rect.bottom - rect.top))
        except Exception:
            pass
    if cw <= 0 or ch <= 0:
        cw, ch = screen_w, screen_h

    return {
        "os_major": major,
        "os_minor": minor,
        "os_build": build,
        "dpi_scale": round(float(hdr_info.dpi_scale), 4),
        "dpi_x": int(hdr_info.dpi_x),
        "hdr_active": bool(hdr_info.hdr_active),
        "bits_per_channel": int(hdr_info.bits_per_channel),
        "display_count": int(display_count),
        "client_aspect_ratio": _format_aspect_ratio(cw, ch),
    }


__all__ = [
    "DisplayHdrDpiInfo",
    "collect_fast_env_snapshot",
    "query_display_hdr_dpi",
    "reinhard_hdr_to_sdr_lut",
    "roi_has_blown_out_highlights",
    "tonemap_roi_hdr_bgra",
]
