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
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

# Machine/session-wide overlay identifiers shared across all install directories
# so launching PEP HUD from two different folders can never run duplicate overlays.
OVERLAY_INSTANCE_MUTEX = r"Local\PetitPlanetFishingIntelligenceOverlay"
GLOBAL_OVERLAY_STOP_EVENT = r"Local\PEPHUD.OverlayStop.Global"


def _scope_key() -> str:
    user_path = os.path.normcase(str(default_history_path().resolve()))
    return sha256(user_path.encode("utf-8")).hexdigest()[:32]


def _event_name() -> str:
    return f"Local\\PEPTools.OverlayStop.{_scope_key()}"


def _uid_rescan_event_name() -> str:
    return f"Local\\PEPTools.OverlayUidRescan.{_scope_key()}"


def _visibility_toggle_event_name() -> str:
    return f"Local\\PEPTools.OverlayVisibilityToggle.{_scope_key()}"


def _kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, result, args in (
        ("CreateEventW", wintypes.HANDLE, (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)),
        ("OpenEventW", wintypes.HANDLE, (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)),
        ("OpenMutexW", wintypes.HANDLE, (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)),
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
    scoped_handle = kernel.CreateEventW(None, True, False, _event_name())
    if not scoped_handle:
        raise ctypes.WinError(ctypes.get_last_error())
    global_handle = kernel.CreateEventW(None, True, False, GLOBAL_OVERLAY_STOP_EVENT)
    try:
        def _is_stopped() -> bool:
            if kernel.WaitForSingleObject(scoped_handle, 0) == 0:
                return True
            if global_handle and kernel.WaitForSingleObject(global_handle, 0) == 0:
                return True
            return False

        yield _is_stopped
    finally:
        if global_handle:
            kernel.CloseHandle(global_handle)
        kernel.CloseHandle(scoped_handle)


def request_overlay_stop() -> bool:
    if sys.platform != "win32":
        return False
    kernel = _kernel32()
    signaled = False
    for ev_name in (_event_name(), GLOBAL_OVERLAY_STOP_EVENT):
        handle = kernel.OpenEventW(_EVENT_MODIFY_STATE | _SYNCHRONIZE, False, ev_name)
        if not handle:
            error = ctypes.get_last_error()
            if error == 2:
                continue
            if ev_name == _event_name():
                raise ctypes.WinError(error)
            continue
        try:
            if kernel.SetEvent(handle):
                signaled = True
        finally:
            kernel.CloseHandle(handle)
    return signaled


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


@contextmanager
def overlay_visibility_toggle_listener():
    """Auto-reset Win32 event allowing global hotkeys to hide/show overlays without stopping tracking."""
    if sys.platform != "win32":
        yield lambda: False
        return
    kernel = _kernel32()
    handle = kernel.CreateEventW(None, False, False, _visibility_toggle_event_name())
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield lambda: kernel.WaitForSingleObject(handle, 0) == 0
    finally:
        kernel.CloseHandle(handle)


def request_overlay_visibility_toggle() -> bool:
    """Signal the running overlay process to toggle visibility of all overlay surfaces."""
    if sys.platform != "win32":
        return False
    kernel = _kernel32()
    handle = kernel.OpenEventW(_EVENT_MODIFY_STATE | _SYNCHRONIZE, False, _visibility_toggle_event_name())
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
    """Read-only probe checking whether any PEP HUD overlay instance is currently active."""
    if sys.platform != "win32":
        return False
    try:
        kernel = _kernel32()
        for ev_name in (_event_name(), GLOBAL_OVERLAY_STOP_EVENT):
            handle = kernel.OpenEventW(_SYNCHRONIZE, False, ev_name)
            if handle:
                kernel.CloseHandle(handle)
                return True
        mutex_handle = kernel.OpenMutexW(_SYNCHRONIZE, False, OVERLAY_INSTANCE_MUTEX)
        if mutex_handle:
            kernel.CloseHandle(mutex_handle)
            return True
        return False
    except OSError:
        return False


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class OverlayChildJob:
    """Windows Job Object with ``JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE``.

    Attaching the spawned Overlay child process to this job ensures Windows
    kernel automatically cleans up the child if the Manager crashes or exits
    abnormally — preventing orphaned background ``PEP-HUD.exe`` processes.
    """

    def __init__(self) -> None:
        self._handle: int = 0
        self._kernel32 = None

    def _k32(self):
        if self._kernel32 is None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
            k32.CreateJobObjectW.restype = wintypes.HANDLE
            k32.SetInformationJobObject.argtypes = (
                wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
            )
            k32.SetInformationJobObject.restype = wintypes.BOOL
            k32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
            k32.AssignProcessToJobObject.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = (wintypes.HANDLE,)
            k32.CloseHandle.restype = wintypes.BOOL
            self._kernel32 = k32
        return self._kernel32

    def _ensure_created(self) -> bool:
        if sys.platform != "win32":
            return False
        if self._handle:
            return True
        try:
            k32 = self._k32()
            job = k32.CreateJobObjectW(None, None)
            if not job:
                return False
            info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
            info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            ok = k32.SetInformationJobObject(
                wintypes.HANDLE(job),
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
            if not ok:
                k32.CloseHandle(wintypes.HANDLE(job))
                return False
            self._handle = int(job)
            return True
        except OSError:
            return False

    def assign(self, proc) -> bool:
        """Assign a ``subprocess.Popen`` child process to the KILL_ON_JOB_CLOSE job."""
        if sys.platform != "win32" or proc is None:
            return False
        proc_handle = getattr(proc, "_handle", None)
        if not proc_handle:
            return False
        if not self._ensure_created():
            return False
        try:
            return bool(
                self._k32().AssignProcessToJobObject(
                    wintypes.HANDLE(self._handle),
                    wintypes.HANDLE(int(proc_handle)),
                )
            )
        except OSError:
            return False

    def close(self) -> None:
        """Close the job handle (automatically terminating any assigned child processes)."""
        if sys.platform == "win32" and self._handle and self._kernel32 is not None:
            try:
                self._kernel32.CloseHandle(wintypes.HANDLE(self._handle))
            except Exception:
                pass
        self._handle = 0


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


def find_running_game_pid(process_name: str = "PetitPlanet.exe") -> int | None:
    """Read-only Toolhelp32 lookup returning the running game PID or ``None``."""
    if sys.platform != "win32":
        return None
    target = process_name.strip().casefold()
    if not target:
        return None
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
            return None
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = kernel.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if str(entry.szExeFile).casefold() == target:
                    return int(entry.th32ProcessID)
                ok = kernel.Process32NextW(snap, ctypes.byref(entry))
            return None
        finally:
            kernel.CloseHandle(snap)
    except OSError:
        return None


def is_game_running(process_name: str = "PetitPlanet.exe") -> bool:
    """Read-only Toolhelp32 process check (zero memory access, zero game activation)."""
    return find_running_game_pid(process_name) is not None


__all__ = [
    "GLOBAL_OVERLAY_STOP_EVENT",
    "OVERLAY_INSTANCE_MUTEX",
    "OverlayChildJob",
    "find_running_game_pid",
    "is_game_running",
    "is_overlay_running",
    "overlay_stop_listener",
    "overlay_uid_rescan_listener",
    "request_overlay_stop",
    "request_overlay_uid_rescan",
]
