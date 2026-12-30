# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
# Watermark: PEP-WM-v1:TG9uZ0xlbzI4NyB8IFBFUC1IVUQgfCBBR1BMLTMuMA==
"""PyInstaller bootstrap entry point for PEP-HUD.exe."""

from __future__ import annotations

import ctypes
import sys


def _attach_console_if_cli() -> None:
    """Attach to parent console when invoked with CLI flags under GUI subsystem."""
    if sys.platform == "win32" and (sys.stdout is None or sys.stderr is None):
        if any(flag in sys.argv[1:] for flag in ("--version", "--self-check", "--help", "-h")):
            try:
                if ctypes.windll.kernel32.AttachConsole(-1):
                    if sys.stdout is None:
                        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace")
                    if sys.stderr is None:
                        sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace")
            except Exception:
                pass


def main() -> int:
    _attach_console_if_cli()
    from fishing_intelligence.app_main import main as app_main

    return int(app_main())


if __name__ == "__main__":
    raise SystemExit(main())
