# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read-only Windows process lifecycle, independent of the overlay windows."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import subprocess
import sys
from threading import Thread
import time

from .overlay_history import OverlayHistory, ProcessSession


_EPOCH = datetime(1601, 1, 1, tzinfo=timezone.utc)


def _kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.SetHandleInformation.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD)
    kernel.SetHandleInformation.restype = wintypes.BOOL
    kernel.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    return kernel


def _filetime(value: wintypes.FILETIME) -> int:
    return (value.dwHighDateTime << 32) | value.dwLowDateTime


class WindowsProcess:
    def __init__(self, pid: int | None = None, *, inherited: int | None = None):
        self.kernel = _kernel()
        # SYNCHRONIZE and PROCESS_QUERY_LIMITED_INFORMATION.
        self.handle = inherited or self.kernel.OpenProcess(0x101000, False, pid)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def _times(self) -> tuple[int, int]:
        fields = [wintypes.FILETIME() for _ in range(4)]
        if not self.kernel.GetProcessTimes(self.handle, *(ctypes.byref(field) for field in fields)):
            raise ctypes.WinError(ctypes.get_last_error())
        return _filetime(fields[0]), _filetime(fields[1])

    @property
    def identity(self) -> tuple[datetime, str]:
        created, _ = self._times()
        return _EPOCH + timedelta(microseconds=created // 10), str(created)

    def exit_time(self, *, wait: bool = False) -> datetime | None:
        result = self.kernel.WaitForSingleObject(self.handle, 0xFFFFFFFF if wait else 0)
        if result == 0x102:
            return None
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        _, exited = self._times()
        return _EPOCH + timedelta(microseconds=exited // 10)

    def close(self) -> None:
        self.kernel.CloseHandle(self.handle)

    def keep_exit_watch(self, history: OverlayHistory, session: ProcessSession) -> None:
        """Pass the exact process object to a console-free, lock-guarded waiter."""
        startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [self.handle]})
        if not self.kernel.SetHandleInformation(self.handle, 1, 1):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            watcher = subprocess.Popen(
                [sys.executable, "-m", __spec__.name, str(Path(history.path).resolve()),
                 session.session_id, str(self.handle)], startupinfo=startup, close_fds=True,
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            Thread(target=watcher.wait, name="process-exit-waiter", daemon=True).start()
        finally:
            self.kernel.SetHandleInformation(self.handle, 1, 0)


def _wait(history_path: str, session_id: str, inherited: int) -> None:
    process = WindowsProcess(inherited=inherited)
    key = hashlib.sha256(f"{Path(history_path).resolve()}|{session_id}".encode()).hexdigest()
    ctypes.set_last_error(0)
    mutex = process.kernel.CreateMutexW(None, False, f"Local\\PetitPlanetExit-{key}")
    duplicate = ctypes.get_last_error() == 183
    try:
        if not mutex or duplicate:
            return
        ended_at = process.exit_time(wait=True)
        exited_monotonic = time.monotonic()
        with OverlayHistory(history_path) as history:
            row = history.connection.execute("SELECT * FROM process_sessions WHERE session_id=?", (session_id,)).fetchone()
            if row:
                session = ProcessSession(session_id, row["pid"], datetime.fromisoformat(row["started_at"]),
                                         row["start_source"], row["monotonic_origin"])
                history.finish(session, ended_at, exited_monotonic, source="win32_process_exit")
    finally:
        if mutex:
            process.kernel.CloseHandle(mutex)
        process.close()


def _main(argv: list[str] | None = None) -> int:
    """Run the private inherited-handle watcher protocol.

    The watcher is launched internally with exactly three positional values.
    Help and malformed invocations are handled explicitly so a diagnostic
    ``python -m fishing_intelligence.process_session --help`` never raises an
    unhelpful ``IndexError`` or attempts to touch a Windows process handle.
    """

    args = list(sys.argv[1:] if argv is None else argv)
    usage = "usage: python -m fishing_intelligence.process_session HISTORY_PATH SESSION_ID INHERITED_HANDLE"
    if args in (["-h"], ["--help"]):
        print(usage)
        return 0
    if len(args) != 3:
        print(usage, file=sys.stderr)
        return 2
    try:
        inherited = int(args[2])
    except ValueError:
        print("inherited handle must be an integer", file=sys.stderr)
        return 2
    _wait(args[0], args[1], inherited)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
