# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Local Windows events for read-only overlay lifecycle and UID rescan control."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha256
import os
import sys

from .overlay_history import default_history_path


_SYNCHRONIZE = 0x00100000
_EVENT_MODIFY_STATE = 0x0002
_TH32CS_SNAPPROCESS = 0x00000002
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


def _scope_key() -> str:
    user_path = os.path.normcase(str(default_history_path().resolve()))
    return sha256(user_path.encode("utf-8")).hexdigest()[:32]


def _event_name() -> str:
    return f"Local\\PEPTools.OverlayStop.{_scope_key()}"


def _uid_rescan_event_name() -> str:
    return f"Local\\PEPTools.OverlayUidRescan.{_scope_key()}"


def _kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, result, args in (
        ("CreateEventW", wintypes.HANDLE, (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)),
        ("OpenEventW", wintypes.HANDLE, (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)),
        ("SetEvent", wintypes.BOOL, (wintypes.HANDLE,)),
        ("WaitForSingleObject", wintypes.DWORD, (wintypes.HANDLE, wintypes.DWORD)),
        ("CloseHandle", wintypes.BOOL, (wintypes.HANDLE,)),
    ):
        function = getattr(kernel, name)
        function.restype, function.argtypes = result, args
    return kernel


@contextmanager
def overlay_stop_listener():
    kernel = _kernel32()
    handle = kernel.CreateEventW(None, True, False, _event_name())
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield lambda: kernel.WaitForSingleObject(handle, 0) == 0
    finally:
        kernel.CloseHandle(handle)


def request_overlay_stop() -> bool:
    if sys.platform != "win32":
        return False
    kernel = _kernel32()
    handle = kernel.OpenEventW(_EVENT_MODIFY_STATE | _SYNCHRONIZE, False, _event_name())
    if not handle:
        error = ctypes.get_last_error()
        if error == 2:
            return False
        raise ctypes.WinError(error)
    try:
        if not kernel.SetEvent(handle):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    finally:
        kernel.CloseHandle(handle)


@contextmanager
def overlay_uid_rescan_listener():
    """Auto-reset Win32 event allowing the Management Window / Tray to arm UID rescan."""
    if sys.platform != "win32":
        yield lambda: False
        return
    kernel = _kernel32()
    # bManualReset=False -> auto-reset so WaitForSingleObject(handle, 0) == 0 consumes once.
    handle = kernel.CreateEventW(None, False, False, _uid_rescan_event_name())
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield lambda: kernel.WaitForSingleObject(handle, 0) == 0
    finally:
        kernel.CloseHandle(handle)


def request_overlay_uid_rescan() -> bool:
    """Signal the running overlay process to re-arm single-shot UID OCR."""
    if sys.platform != "win32":
        return False
    kernel = _kernel32()
    handle = kernel.OpenEventW(_EVENT_MODIFY_STATE | _SYNCHRONIZE, False, _uid_rescan_event_name())
    if not handle:
        error = ctypes.get_last_error()
        if error == 2:
            return False
        raise ctypes.WinError(error)
    try:
        if not kernel.SetEvent(handle):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    finally:
        kernel.CloseHandle(handle)


def is_overlay_running() -> bool:
    """Read-only probe checking whether a PEP HUD overlay listener is currently active."""
    if sys.platform != "win32":
        return False
    try:
        kernel = _kernel32()
        handle = kernel.OpenEventW(_SYNCHRONIZE, False, _event_name())
        if not handle:
            return False
        kernel.CloseHandle(handle)
        return True
    except OSError:
        return False


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def is_game_running(process_name: str = "PetitPlanet.exe") -> bool:
    """Read-only Toolhelp32 process check (zero memory access, zero game activation)."""
    if sys.platform != "win32":
        return False
    target = process_name.strip().casefold()
    if not target:
        return False
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
        kernel.Process32FirstW.restype = wintypes.BOOL
        kernel.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W))
        kernel.Process32NextW.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel.CloseHandle.restype = wintypes.BOOL

        snap = kernel.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        if not snap or snap == _INVALID_HANDLE_VALUE:
            return False
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = kernel.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if str(entry.szExeFile).casefold() == target:
                    return True
                ok = kernel.Process32NextW(snap, ctypes.byref(entry))
            return False
        finally:
            kernel.CloseHandle(snap)
    except OSError:
        return False


__all__ = [
    "is_game_running",
    "is_overlay_running",
    "overlay_stop_listener",
    "overlay_uid_rescan_listener",
    "request_overlay_stop",
    "request_overlay_uid_rescan",
]
