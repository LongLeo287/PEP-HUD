# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pure Win32 ``Shell_NotifyIconW`` System Tray icon & custom floating popup menu.

Zero third-party tray daemon bloat: runs a lightweight hidden message-only
Win32 window on a dedicated daemon thread, loads the Petit Planet icon when
available, shows a sleek HoYoPlay-inspired dark/light rounded floating popup
menu on right-click (with native Win32 fallback when headless/standalone), and
opens the Management Window on left double-click.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
from typing import Callable
from uuid import uuid4

from .i18n import APP_VERSION, DEFAULT_LANGUAGE, normalize_language, t
from .ui_theme import ManagerPalette, resolve_live_status, resolve_manager_palette


_LOG = logging.getLogger(__name__)

# Win32 constants
_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_USER = 0x0400
_WM_TRAYICON = _WM_USER + 20
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_WM_CONTEXTMENU = 0x007B
_NIN_BALLOONUSERCLICK = 0x0405

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002
_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004
_NIF_INFO = 0x00000010
_NIIF_INFO = 0x00000001
_NIIF_USER = 0x00000004
_NIIF_NOSOUND = 0x00000010

_MF_STRING = 0x00000000
_MF_GRAYED = 0x00000001
_MF_DISABLED = 0x00000002
_MF_SEPARATOR = 0x00000800

_TPM_LEFTALIGN = 0x0000
_TPM_BOTTOMALIGN = 0x0020
_TPM_RETURNCMD = 0x0100
_TPM_NONOTIFY = 0x0080
_TPM_RIGHTBUTTON = 0x0002

_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x00000010
_LR_DEFAULTSIZE = 0x00000040
_IDI_APPLICATION = 32512
_MONITOR_DEFAULTTONEAREST = 2

# Menu command IDs
CMD_STATUS_HEADER = 1000
CMD_OPEN_MANAGER = 1001
CMD_TOGGLE_THEME = 1002
CMD_RESCAN_UID = 1003
CMD_OPEN_DATA_FOLDER = 1004
CMD_EXIT_APP = 1005
CMD_TOGGLE_OVERLAY = 1006
CMD_CHECK_UPDATES = 1007

_LRESULT = ctypes.c_ssize_t
_WNDPROC = ctypes.WINFUNCTYPE(_LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", _POINT),
    ]


@dataclass(frozen=True, slots=True)
class TrayMenuItem:
    """Declarative menu row used by custom floating popup, Win32 fallback, and tests."""

    command_id: int
    label: str
    flags: int
    separator: bool = False
    icon: str = ""
    kind: str = "action"
    status_dot: str | None = None
    subtitle: str | None = None
    badge: str | None = None


def build_tray_tooltip(
    *,
    attached: bool = False,
    overlay_running: bool | None = None,
    status_error: bool = False,
    locale: str = DEFAULT_LANGUAGE,
    version: str = APP_VERSION,
    update_available: bool = False,
    latest_version: str | None = None,
) -> str:
    """Return a concise localized System Tray tooltip (``PEP HUD · <status>``, clamped for ``szTip``)."""
    lang = normalize_language(locale)
    if update_available and latest_version:
        clean_latest = str(latest_version).strip().lstrip("vV")
        if clean_latest:
            return t("tray.tooltip_update_available", lang, latest=clean_latest)[:127]
    if status_error:
        return t("tray.status_error", lang)[:127]
    if overlay_running is None:
        key = "tray.status_attached" if attached else "tray.status_waiting"
        return t(key, lang)[:127]
    if attached and overlay_running:
        return t("tray.status_attached", lang)[:127]
    if attached and not overlay_running:
        return t("tray.status_stopped", lang)[:127]
    return t("tray.status_waiting", lang)[:127]


def build_tray_menu_items(
    *,
    attached: bool = False,
    overlay_running: bool | None = None,
    status_error: bool = False,
    locale: str = DEFAULT_LANGUAGE,
    version: str = APP_VERSION,
    update_available: bool = False,
) -> tuple[TrayMenuItem, ...]:
    """Return the ordered localized System Tray menu items with live status metadata."""
    lang = normalize_language(locale)
    effective_overlay = bool(attached) if overlay_running is None else bool(overlay_running)
    _state, dot_hex, status_key = resolve_live_status(
        game_running=bool(attached),
        overlay_running=effective_overlay,
        error=bool(status_error),
    )
    status_label = t(status_key, lang)
    overlay_badge = "ON" if effective_overlay else "OFF"
    return (
        TrayMenuItem(
            CMD_STATUS_HEADER,
            status_label,
            _MF_STRING | _MF_GRAYED | _MF_DISABLED,
            icon="status",
            kind="header",
            status_dot=dot_hex,
            subtitle=f"PEP HUD v{version}",
        ),
        TrayMenuItem(0, "", _MF_SEPARATOR, separator=True, kind="separator"),
        TrayMenuItem(CMD_OPEN_MANAGER, t("tray.open_manager", lang), _MF_STRING, icon="window"),
        TrayMenuItem(
            CMD_TOGGLE_OVERLAY,
            t("tray.toggle_overlay", lang),
            _MF_STRING,
            icon="overlay",
            badge=overlay_badge,
        ),
        TrayMenuItem(CMD_TOGGLE_THEME, t("tray.toggle_theme", lang), _MF_STRING, icon="theme"),
        TrayMenuItem(CMD_RESCAN_UID, t("tray.rescan_uid", lang), _MF_STRING, icon="rescan"),
        TrayMenuItem(CMD_OPEN_DATA_FOLDER, t("tray.open_data_folder", lang), _MF_STRING, icon="folder"),
        TrayMenuItem(
            CMD_CHECK_UPDATES,
            t("tray.check_updates", lang),
            _MF_STRING,
            icon="update",
            badge="NEW" if update_available else None,
        ),
        TrayMenuItem(0, "", _MF_SEPARATOR, separator=True, kind="separator"),
        TrayMenuItem(CMD_EXIT_APP, t("tray.exit_app", lang), _MF_STRING, icon="exit", kind="danger"),
    )


def compute_popup_position(
    cursor_x: int,
    cursor_y: int,
    width: int,
    height: int,
    work_area: tuple[int, int, int, int],
    *,
    margin: int = 8,
) -> tuple[int, int]:
    """Clamp a floating tray menu neatly inside ``work_area`` near ``(cursor_x, cursor_y)``."""
    left, top, right, bottom = work_area
    # Default: appear above-left/aligned near tray cursor (taskbar is typically at bottom)
    x = cursor_x - width + 24
    if x < left + margin:
        x = cursor_x
    if x + width > right - margin:
        x = right - width - margin
    if x < left + margin:
        x = left + margin

    y = cursor_y - height - 8
    if y < top + margin:
        y = cursor_y + 8
    if y + height > bottom - margin:
        y = bottom - height - margin
    if y < top + margin:
        y = top + margin
    return int(x), int(y)


def _monitor_work_area_for_point(x: int, y: int, fallback_w: int, fallback_h: int) -> tuple[int, int, int, int]:
    """Return ``(left, top, right, bottom)`` of the monitor work area containing ``(x, y)``."""
    if sys.platform == "win32":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.MonitorFromPoint.argtypes = (_POINT, wintypes.DWORD)
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO))
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            hmon = user32.MonitorFromPoint(_POINT(x, y), _MONITOR_DEFAULTTONEAREST)
            if hmon:
                mi = _MONITORINFO()
                mi.cbSize = ctypes.sizeof(_MONITORINFO)
                if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                    r = mi.rcWork
                    return (int(r.left), int(r.top), int(r.right), int(r.bottom))
        except Exception:
            pass
    return (0, 0, max(640, int(fallback_w)), max(480, int(fallback_h)))


def _draw_tray_row_icon(
    canvas,
    kind: str,
    cx: float,
    cy: float,
    color: str,
    *,
    accent: str,
) -> None:
    """Draw a crisp 16x16 pure-Canvas vector glyph for each tray popup item."""
    if kind == "window":
        canvas.create_rectangle(cx - 6, cy - 5, cx + 6, cy + 5, outline=color, width=1.5)
        canvas.create_line(cx - 6, cy - 2, cx + 6, cy - 2, fill=color, width=1.4)
    elif kind == "overlay":
        canvas.create_rectangle(cx - 6, cy - 5, cx + 2, cy + 2, outline=color, width=1.5)
        canvas.create_rectangle(cx - 2, cy - 1, cx + 6, cy + 5, outline=accent, width=1.5)
    elif kind == "theme":
        # Crescent moon / sun hybrid glyph
        canvas.create_oval(cx - 5.5, cy - 5.5, cx + 5.5, cy + 5.5, outline=color, width=1.5)
        canvas.create_arc(cx - 5.5, cy - 5.5, cx + 5.5, cy + 5.5, start=90, extent=180, fill=color, outline=color)
    elif kind == "rescan":
        canvas.create_arc(cx - 5.5, cy - 5.5, cx + 5.5, cy + 5.5, start=35, extent=285, style="arc", outline=color, width=1.6)
        canvas.create_polygon(cx + 3.5, cy - 6, cx + 6.5, cy - 2.5, cx + 2, cy - 2, fill=color, outline=color)
    elif kind == "folder":
        canvas.create_polygon(
            cx - 6, cy - 4.5, cx - 1.5, cy - 4.5, cx, cy - 2.5, cx + 6, cy - 2.5,
            cx + 6, cy + 5, cx - 6, cy + 5,
            outline=color, fill="", width=1.5,
        )
    elif kind == "update":
        canvas.create_line(cx, cy - 5.5, cx, cy + 3, fill=color, width=1.6)
        canvas.create_line(cx - 3.5, cy - 0.5, cx, cy + 3.5, cx + 3.5, cy - 0.5, fill=color, width=1.6)
        canvas.create_line(cx - 5.5, cy + 5.5, cx + 5.5, cy + 5.5, fill=color, width=1.5)
    elif kind == "exit":
        canvas.create_arc(cx - 5.5, cy - 5.5, cx + 5.5, cy + 5.5, start=130, extent=280, style="arc", outline=color, width=1.6)
        canvas.create_line(cx, cy - 6.5, cx, cy - 1, fill=color, width=1.7)


class TrayFloatingMenu:
    """HoYoPlay-inspired pure-Tk/Canvas/PIL rounded dark/light System Tray popup menu."""

    def __init__(
        self,
        master,
        *,
        on_command: Callable[[int], None],
    ) -> None:
        self._master = master
        self._on_command = on_command
        self._top = None
        self._bg_photo = None
        self._row_photos: list[object] = []
        self._hovered_cmd: int | None = None
        self._row_rects: list[tuple[int, float, float, float, float, TrayMenuItem]] = []
        self._canvas = None
        self._palette: ManagerPalette = resolve_manager_palette("dark")
        self._items: tuple[TrayMenuItem, ...] = ()
        self._width = 276
        self._height = 280
        self._chroma_key = "#010203"

    @property
    def is_open(self) -> bool:
        if self._top is None:
            return False
        try:
            return bool(self._top.winfo_exists() and self._top.winfo_viewable())
        except Exception:
            return False

    def close(self) -> None:
        top = self._top
        self._top = None
        self._canvas = None
        self._bg_photo = None
        self._row_photos.clear()
        self._row_rects.clear()
        self._hovered_cmd = None
        if top is not None:
            try:
                top.destroy()
            except Exception:
                pass

    def _build_rounded_card_photo(self, width: int, height: int, palette: ManagerPalette):
        try:
            from PIL import Image, ImageDraw, ImageTk
        except ImportError:
            return None
        s = 2
        pad = 2
        img = Image.new("RGBA", (width * s, height * s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        radius = 14 * s
        # Main card fill + crisp border
        draw.rounded_rectangle(
            (pad * s, pad * s, (width - pad) * s - 1, (height - pad) * s - 1),
            radius=radius,
            fill=palette.popup_bg,
            outline=palette.popup_border,
            width=max(2, s),
        )
        # Composite onto chroma key background for transparent rounded outer corners on Windows
        bg_rgb = Image.new("RGB", (width * s, height * s), self._chroma_key)
        bg_rgb.paste(img, mask=img.split()[3])
        final = bg_rgb.resize((width, height), Image.Resampling.LANCZOS)
        return ImageTk.PhotoImage(final, master=self._top)

    def _measure_dimensions(self, items: tuple[TrayMenuItem, ...]) -> tuple[int, int]:
        max_px = 172
        height = 12
        try:
            import tkinter.font as tkfont
            f_main = tkfont.Font(root=self._master, family=self._palette.font_family, size=9)
            f_bold = tkfont.Font(root=self._master, family=self._palette.font_family, size=9, weight="bold")
        except Exception:
            f_main = f_bold = None
        for item in items:
            if item.kind == "header":
                height += 42
                tw = f_bold.measure(item.label) if f_bold else len(item.label) * 8
                max_px = max(max_px, tw + 46)
            elif item.separator:
                height += 8
            else:
                height += 29
                tw = f_main.measure(item.label) if f_main else len(item.label) * 7
                extra = 48 if item.badge in ("ON", "OFF") else (24 if item.badge else 12)
                max_px = max(max_px, tw + 44 + extra)
        width = max(214, min(268, int(max_px)))
        return width, height

    def show(
        self,
        cursor_x: int,
        cursor_y: int,
        *,
        items: tuple[TrayMenuItem, ...],
        theme: str = "dark",
        grab_focus: bool = True,
    ) -> tuple[int, int, int, int]:
        """Display the rounded floating popup near ``(cursor_x, cursor_y)`` and return its geometry."""
        import tkinter as tk

        self.close()
        self._palette = resolve_manager_palette(theme)
        self._items = tuple(items)
        self._width, self._height = self._measure_dimensions(self._items)

        top = tk.Toplevel(self._master)
        self._top = top
        top.withdraw()
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.configure(bg=self._chroma_key)
        if sys.platform == "win32":
            try:
                top.wm_attributes("-transparentcolor", self._chroma_key)
            except tk.TclError:
                top.configure(bg=self._palette.popup_bg)
                self._chroma_key = self._palette.popup_bg
        else:
            top.configure(bg=self._palette.popup_bg)
            self._chroma_key = self._palette.popup_bg

        canvas = tk.Canvas(
            top,
            width=self._width,
            height=self._height,
            bg=self._chroma_key,
            highlightthickness=0,
            bd=0,
        )
        canvas.pack(fill="both", expand=True)
        self._canvas = canvas

        self._render_canvas()

        canvas.bind("<Motion>", self._on_motion)
        canvas.bind("<Leave>", self._on_leave)
        canvas.bind("<ButtonRelease-1>", self._on_click)
        top.bind("<Escape>", lambda _e: self.close())
        if grab_focus:
            top.bind("<FocusOut>", self._on_focus_out)

        work_area = _monitor_work_area_for_point(
            cursor_x,
            cursor_y,
            top.winfo_screenwidth(),
            top.winfo_screenheight(),
        )
        px, py = compute_popup_position(cursor_x, cursor_y, self._width, self._height, work_area)
        top.geometry(f"{self._width}x{self._height}+{px}+{py}")
        top.deiconify()
        top.lift()
        if grab_focus:
            try:
                top.focus_force()
            except Exception:
                pass
            if sys.platform == "win32":
                try:
                    hwnd = int(top.winfo_id())
                    user32 = ctypes.WinDLL("user32", use_last_error=True)
                    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
                    user32.SetForegroundWindow.restype = wintypes.BOOL
                    user32.SetForegroundWindow(wintypes.HWND(hwnd))
                except Exception:
                    pass
        return (px, py, self._width, self._height)

    def _render_canvas(self) -> None:
        canvas = self._canvas
        if canvas is None:
            return
        p = self._palette
        w, h = self._width, self._height
        canvas.delete("all")
        self._row_rects.clear()

        self._bg_photo = self._build_rounded_card_photo(w, h, p)
        if self._bg_photo is not None:
            canvas.create_image(0, 0, anchor="nw", image=self._bg_photo)
        else:
            canvas.create_rectangle(2, 2, w - 2, h - 2, fill=p.popup_bg, outline=p.popup_border, width=1.5)

        y = 6
        font_main = (p.font_family, 9)
        font_bold = (p.font_family, 9, "bold")
        font_sub = (p.font_family, 8)
        font_badge = (p.font_family, 7, "bold")

        for item in self._items:
            if item.kind == "header":
                dot_col = item.status_dot or p.status_amber_dot
                # Compact live status dot + header text
                canvas.create_oval(13, y + 7, 25, y + 19, fill=p.card_alt, outline="")
                canvas.create_oval(16, y + 10, 22, y + 16, fill=dot_col, outline="")
                canvas.create_text(
                    30, y + 13,
                    text=item.label,
                    anchor="w",
                    fill=p.fg,
                    font=font_bold,
                )
                if item.subtitle:
                    canvas.create_text(
                        30, y + 29,
                        text=item.subtitle,
                        anchor="w",
                        fill=p.muted,
                        font=font_sub,
                    )
                y += 42
            elif item.separator:
                canvas.create_line(12, y + 4, w - 12, y + 4, fill=p.divider, width=1)
                y += 8
            else:
                rx1, ry1, rx2, ry2 = 6, y + 1, w - 6, y + 28
                hovered = self._hovered_cmd == item.command_id
                is_danger = item.kind == "danger"
                if hovered:
                    fill_col = p.danger_bg if is_danger else p.popup_hover
                    # Rounded highlight pill on hover
                    r = 7
                    canvas.create_oval(rx1, ry1, rx1 + 2 * r, ry1 + 2 * r, fill=fill_col, outline="")
                    canvas.create_oval(rx2 - 2 * r, ry1, rx2, ry1 + 2 * r, fill=fill_col, outline="")
                    canvas.create_oval(rx1, ry2 - 2 * r, rx1 + 2 * r, ry2, fill=fill_col, outline="")
                    canvas.create_oval(rx2 - 2 * r, ry2 - 2 * r, rx2, ry2, fill=fill_col, outline="")
                    canvas.create_rectangle(rx1 + r, ry1, rx2 - r, ry2, fill=fill_col, outline="")
                    canvas.create_rectangle(rx1, ry1 + r, rx2, ry2 - r, fill=fill_col, outline="")

                fg_col = p.danger_fg if is_danger else p.fg
                icon_col = p.danger_fg if is_danger else (p.accent_gold if hovered else p.fg_secondary)
                cy = (ry1 + ry2) / 2
                _draw_tray_row_icon(canvas, item.icon, 21, cy, icon_col, accent=p.accent_gold)
                canvas.create_text(
                    36, cy,
                    text=item.label,
                    anchor="w",
                    fill=fg_col,
                    font=font_main,
                )
                if item.badge:
                    if item.badge == "ON":
                        b_bg, b_fg, b_txt = p.status_green_bg, p.status_green_fg, "ON"
                        dot = p.status_green_dot
                    elif item.badge == "OFF":
                        b_bg, b_fg, b_txt = p.pill_bg, p.muted, "OFF"
                        dot = None
                    else:
                        b_bg, b_fg, b_txt = p.status_red_dot, "#FFFFFF", "●"
                        dot = None
                    bx2 = rx2 - 6
                    if b_txt in ("ON", "OFF"):
                        bx1 = bx2 - 38
                        by1, by2 = cy - 9, cy + 9
                        br = 9
                        canvas.create_oval(bx1, by1, bx1 + 2 * br, by2, fill=b_bg, outline="")
                        canvas.create_oval(bx2 - 2 * br, by1, bx2, by2, fill=b_bg, outline="")
                        canvas.create_rectangle(bx1 + br, by1, bx2 - br, by2, fill=b_bg, outline="")
                        if dot is not None:
                            canvas.create_oval(bx1 + 6, cy - 3, bx1 + 12, cy + 3, fill=dot, outline="")
                            canvas.create_text(bx1 + 24, cy, text=b_txt, fill=b_fg, font=font_badge)
                        else:
                            canvas.create_text((bx1 + bx2) / 2, cy, text=b_txt, fill=b_fg, font=font_badge)
                    else:
                        canvas.create_oval(bx2 - 9, cy - 4.5, bx2, cy + 4.5, fill=b_bg, outline="")

                self._row_rects.append((item.command_id, rx1, ry1, rx2, ry2, item))
                y += 29

    def _hit_test(self, x: float, y: float) -> int | None:
        for cmd, x1, y1, x2, y2, _item in self._row_rects:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return cmd
        return None

    def _on_motion(self, event) -> None:
        cmd = self._hit_test(event.x, event.y)
        if cmd != self._hovered_cmd:
            self._hovered_cmd = cmd
            if self._canvas is not None:
                self._canvas.configure(cursor="hand2" if cmd is not None else "")
            self._render_canvas()

    def _on_leave(self, _event) -> None:
        if self._hovered_cmd is not None:
            self._hovered_cmd = None
            if self._canvas is not None:
                self._canvas.configure(cursor="")
            self._render_canvas()

    def _on_click(self, event) -> None:
        cmd = self._hit_test(event.x, event.y)
        self.close()
        if cmd is not None:
            self._on_command(cmd)

    def _on_focus_out(self, _event) -> None:
        # Close smoothly once focus leaves the floating popup
        top = self._top
        if top is None:
            return
        try:
            if top.focus_get() is None:
                self.close()
        except Exception:
            self.close()


def _configure_win32_apis():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

    user32.RegisterClassExW.argtypes = (ctypes.POINTER(_WNDCLASSEXW),)
    user32.RegisterClassExW.restype = wintypes.ATOM
    user32.UnregisterClassW.argtypes = (wintypes.LPCWSTR, wintypes.HINSTANCE)
    user32.UnregisterClassW.restype = wintypes.BOOL
    user32.CreateWindowExW.argtypes = (
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    )
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = _LRESULT
    user32.DestroyWindow.argtypes = (wintypes.HWND,)
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.PostMessageW.restype = wintypes.BOOL
    user32.PostQuitMessage.argtypes = (ctypes.c_int,)
    user32.PostQuitMessage.restype = None
    user32.GetMessageW.argtypes = (ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = (ctypes.POINTER(_MSG),)
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = (ctypes.POINTER(_MSG),)
    user32.DispatchMessageW.restype = _LRESULT
    user32.RegisterWindowMessageW.argtypes = (wintypes.LPCWSTR,)
    user32.RegisterWindowMessageW.restype = wintypes.UINT
    user32.CreatePopupMenu.argtypes = ()
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = (wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = (
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
    )
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = (wintypes.HMENU,)
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = (ctypes.POINTER(_POINT),)
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.LoadIconW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR)
    user32.LoadIconW.restype = wintypes.HICON
    user32.LoadImageW.argtypes = (
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    )
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.DestroyIcon.argtypes = (wintypes.HICON,)
    user32.DestroyIcon.restype = wintypes.BOOL

    shell32.Shell_NotifyIconW.argtypes = (wintypes.DWORD, ctypes.POINTER(_NOTIFYICONDATAW))
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    return user32, kernel32, shell32


def compose_tray_icon_image(
    icon_path: Path | None,
    *,
    has_update: bool = False,
    size: int = 32,
):
    """Compose a crisp RGBA tray icon image, optionally adding a top-right red update dot."""
    from PIL import Image, ImageDraw

    sz = max(16, int(size))
    resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", 1)
    base = None
    if icon_path is not None and Path(icon_path).is_file():
        try:
            with Image.open(Path(icon_path)) as raw:
                base = raw.convert("RGBA").resize((sz, sz), resampling)
        except Exception:
            base = None
    if base is None:
        base = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        d0 = ImageDraw.Draw(base)
        d0.ellipse((2, 2, sz - 3, sz - 3), fill=(52, 138, 167, 255), outline=(245, 196, 81, 255), width=max(1, sz // 16))
    if not has_update:
        return base

    # 4x-supersampled high-contrast red dot + crisp white outer halo on top-right
    sc = 4
    w = h = sz * sc
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    r_outer = max(4 * sc, round(sz * 0.22 * sc))
    r_inner = max(3 * sc, round(r_outer * 0.72))
    cx = w - r_outer - max(1, round(sz * 0.03 * sc))
    cy = r_outer + max(1, round(sz * 0.03 * sc))
    # Subtle dark outer shadow for light taskbars + bright white ring for dark taskbars + vibrant red dot
    draw.ellipse((cx - r_outer - sc, cy - r_outer - sc, cx + r_outer + sc, cy + r_outer + sc), fill=(20, 20, 20, 145))
    draw.ellipse((cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer), fill=(255, 255, 255, 255))
    draw.ellipse((cx - r_inner, cy - r_inner, cx + r_inner, cy + r_inner), fill=(239, 68, 68, 255))
    dot_layer = overlay.resize((sz, sz), resampling)
    return Image.alpha_composite(base, dot_layer)


def _load_tray_hicon(user32, icon_path: Path | None, *, has_update: bool = False) -> tuple[int, bool]:
    """Load tray HICON (clean Logo A1 or dynamically badged with top-right red update dot)."""
    if has_update:
        try:
            fd, tmp_name = tempfile.mkstemp(prefix="pep_hud_tray_upd_", suffix=".ico")
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                img32 = compose_tray_icon_image(icon_path, has_update=True, size=32)
                img16 = compose_tray_icon_image(icon_path, has_update=True, size=16)
                img32.save(tmp_path, format="ICO", append_images=[img16], sizes=[(32, 32), (16, 16)])
                handle = user32.LoadImageW(
                    None, str(tmp_path), _IMAGE_ICON, 0, 0, _LR_LOADFROMFILE | _LR_DEFAULTSIZE,
                )
                if handle:
                    return int(handle), True
            finally:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        except Exception:
            _LOG.debug("tray badged icon composition fell back to clean icon", exc_info=True)
    if icon_path is not None and icon_path.is_file():
        src = Path(icon_path)
        if src.suffix.lower() == ".ico":
            handle = user32.LoadImageW(None, str(src), _IMAGE_ICON, 0, 0, _LR_LOADFROMFILE | _LR_DEFAULTSIZE)
            if handle:
                return int(handle), True
        else:
            try:
                from PIL import Image

                fd, tmp_name = tempfile.mkstemp(prefix="pep_hud_tray_", suffix=".ico")
                os.close(fd)
                tmp_path = Path(tmp_name)
                try:
                    with Image.open(src) as img:
                        rgba = img.convert("RGBA")
                        rgba.save(tmp_path, format="ICO", sizes=[(16, 16), (32, 32)])
                    handle = user32.LoadImageW(
                        None, str(tmp_path), _IMAGE_ICON, 0, 0, _LR_LOADFROMFILE | _LR_DEFAULTSIZE,
                    )
                    if handle:
                        return int(handle), True
                finally:
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
            except Exception:
                _LOG.debug("tray PNG->ICO conversion fell back to default icon", exc_info=True)
    default_icon = user32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(_IDI_APPLICATION), wintypes.LPCWSTR))
    return int(default_icon or 0), False


class Win32SystemTray:
    """Lightweight pure-Win32 System Tray icon with custom dark/light popup menu."""

    def __init__(
        self,
        *,
        on_open_manager: Callable[[], None] | None = None,
        on_toggle_overlay: Callable[[], None] | None = None,
        on_toggle_theme: Callable[[], None] | None = None,
        on_rescan_uid: Callable[[], None] | None = None,
        on_open_data_folder: Callable[[], None] | None = None,
        on_check_updates: Callable[[], None] | None = None,
        on_exit: Callable[[], None] | None = None,
        on_show_popup: Callable[[int, int], None] | None = None,
        dispatch: Callable[[Callable[[], None]], None] | None = None,
        icon_path: Path | None = None,
        locale: str = DEFAULT_LANGUAGE,
        attached: bool = False,
        overlay_running: bool | None = None,
        status_error: bool = False,
        update_available: bool = False,
        version: str = APP_VERSION,
    ) -> None:
        self._callbacks: dict[int, Callable[[], None] | None] = {
            CMD_OPEN_MANAGER: on_open_manager,
            CMD_TOGGLE_OVERLAY: on_toggle_overlay,
            CMD_TOGGLE_THEME: on_toggle_theme,
            CMD_RESCAN_UID: on_rescan_uid,
            CMD_OPEN_DATA_FOLDER: on_open_data_folder,
            CMD_CHECK_UPDATES: on_check_updates,
            CMD_EXIT_APP: on_exit,
        }
        self._on_show_popup = on_show_popup
        self._dispatch = dispatch
        self._icon_path = Path(icon_path) if icon_path is not None else None
        self._locale = normalize_language(locale)
        self._attached = bool(attached)
        self._overlay_running: bool | None = overlay_running
        self._status_error = bool(status_error)
        self._update_available = bool(update_available)
        self._latest_version: str | None = None
        self._version = version

        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._hicon: int = 0
        self._owns_hicon: bool = False
        self._icon_added: bool = False
        self._running: bool = False
        self._class_name = f"PEPHUDTray_{uuid4().hex[:12]}"
        self._wndproc_ref = None
        self._user32 = None
        self._kernel32 = None
        self._shell32 = None
        self._taskbar_created_msg: int = 0

    @property
    def running(self) -> bool:
        return self._running

    def menu_items(self) -> tuple[TrayMenuItem, ...]:
        """Return the current localized context menu items."""
        with self._lock:
            return build_tray_menu_items(
                attached=self._attached,
                overlay_running=self._overlay_running,
                status_error=self._status_error,
                locale=self._locale,
                version=self._version,
                update_available=self._update_available,
            )

    def tooltip(self) -> str:
        """Return the current localized tooltip text."""
        with self._lock:
            return build_tray_tooltip(
                attached=self._attached,
                overlay_running=self._overlay_running,
                status_error=self._status_error,
                locale=self._locale,
                version=self._version,
                update_available=self._update_available,
                latest_version=self._latest_version,
            )

    def handle_command(self, command_id: int) -> bool:
        """Invoke the callback registered for ``command_id`` (safe from any thread)."""
        callback = self._callbacks.get(command_id)
        if callback is None:
            return False
        if self._dispatch is not None:
            self._dispatch(callback)
        else:
            callback()
        return True

    def start(self) -> bool:
        """Start the Win32 System Tray message loop on a background daemon thread."""
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._running:
                return True
            self._ready.clear()
            self._thread = threading.Thread(target=self._run_loop, name="pep-hud-tray", daemon=True)
            self._thread.start()
        self._ready.wait(timeout=3.0)
        return self._running

    def update_status(
        self,
        *,
        attached: bool | None = None,
        overlay_running: bool | None = None,
        status_error: bool | None = None,
        locale: str | None = None,
        update_available: bool | None = None,
        latest_version: str | None = None,
    ) -> None:
        """Update live attachment/overlay status, update red dot/tooltip, and/or locale."""
        with self._lock:
            changed = False
            badge_changed = False
            if attached is not None and bool(attached) != self._attached:
                self._attached = bool(attached)
                changed = True
            if overlay_running is not None and bool(overlay_running) != self._overlay_running:
                self._overlay_running = bool(overlay_running)
                changed = True
            if status_error is not None and bool(status_error) != self._status_error:
                self._status_error = bool(status_error)
                changed = True
            if update_available is not None and bool(update_available) != self._update_available:
                self._update_available = bool(update_available)
                changed = True
                badge_changed = True
            if update_available is False and self._latest_version is not None:
                self._latest_version = None
                changed = True
            elif latest_version is not None:
                clean_lv = str(latest_version).strip().lstrip("vV") or None
                if clean_lv != self._latest_version:
                    self._latest_version = clean_lv
                    changed = True
            if locale is not None:
                norm = normalize_language(locale)
                if norm != self._locale:
                    self._locale = norm
                    changed = True
            if not changed or not self._icon_added or not self._hwnd or self._shell32 is None:
                return
            if badge_changed and self._user32 is not None:
                old_hicon, old_owned = self._hicon, self._owns_hicon
                new_hicon, new_owned = _load_tray_hicon(
                    self._user32, self._icon_path, has_update=self._update_available,
                )
                if new_hicon:
                    self._hicon, self._owns_hicon = new_hicon, new_owned
                    if old_owned and old_hicon and old_hicon != new_hicon:
                        try:
                            self._user32.DestroyIcon(wintypes.HICON(old_hicon))
                        except Exception:
                            pass
            tip = build_tray_tooltip(
                attached=self._attached,
                overlay_running=self._overlay_running,
                status_error=self._status_error,
                locale=self._locale,
                version=self._version,
                update_available=self._update_available,
                latest_version=self._latest_version,
            )
            nid = self._make_nid(tip=tip)
            try:
                self._shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid))
            except Exception:
                _LOG.debug("Shell_NotifyIconW(NIM_MODIFY) failed", exc_info=True)

    def show_balloon(self, title: str, message: str, *, silent: bool = True) -> bool:
        """Show a native Windows system-tray balloon/toast notification via ``Shell_NotifyIconW``."""
        if sys.platform != "win32":
            return False
        clean_title = str(title or "").strip()[:63]
        clean_msg = str(message or "").strip()[:255]
        if not clean_msg:
            return False
        with self._lock:
            if not self._icon_added or not self._hwnd or self._shell32 is None:
                return False
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = wintypes.HWND(self._hwnd)
            nid.uID = 1
            nid.uFlags = _NIF_INFO | _NIF_ICON
            nid.hIcon = wintypes.HICON(self._hicon)
            nid.szInfoTitle = clean_title
            nid.szInfo = clean_msg
            flags = (_NIIF_USER if self._hicon else _NIIF_INFO)
            if silent:
                flags |= _NIIF_NOSOUND
            nid.dwInfoFlags = flags
            if self._hicon:
                nid.hBalloonIcon = wintypes.HICON(self._hicon)
            try:
                return bool(self._shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid)))
            except Exception:
                _LOG.debug("Shell_NotifyIconW(NIF_INFO) failed", exc_info=True)
                return False

    def stop(self) -> None:
        """Remove the tray icon and cleanly exit the Win32 message loop (idempotent)."""
        thread: threading.Thread | None = None
        with self._lock:
            hwnd = self._hwnd
            user32 = self._user32
            thread = self._thread
            if hwnd and user32 is not None:
                try:
                    user32.PostMessageW(wintypes.HWND(hwnd), _WM_CLOSE, 0, 0)
                except Exception:
                    pass
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._running = False
            self._thread = None

    def _make_nid(self, *, tip: str | None = None) -> _NOTIFYICONDATAW:
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = wintypes.HWND(self._hwnd)
        nid.uID = 1
        nid.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
        nid.uCallbackMessage = _WM_TRAYICON
        nid.hIcon = wintypes.HICON(self._hicon)
        nid.szTip = (tip if tip is not None else self.tooltip())[:127]
        return nid

    def _add_icon(self, *, tip: str | None = None) -> bool:
        if not self._hwnd or self._shell32 is None:
            return False
        nid = self._make_nid(tip=tip)
        ok = bool(self._shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)))
        self._icon_added = ok
        return ok

    def handle_taskbar_created(self) -> bool:
        """Recover the Win32 System Tray icon automatically after ``explorer.exe`` restarts.

        Re-creates the icon handle with current update red-dot state (if available)
        and re-adds the icon via ``Shell_NotifyIconW(NIM_ADD)`` with the current
        localized tooltip.
        """
        with self._lock:
            if self._user32 is not None and self._icon_path is not None:
                try:
                    new_hicon, new_owned = _load_tray_hicon(
                        self._user32,
                        self._icon_path,
                        has_update=self._update_available,
                    )
                    if new_hicon:
                        old_hicon, old_owned = self._hicon, self._owns_hicon
                        self._hicon, self._owns_hicon = new_hicon, new_owned
                        if old_owned and old_hicon and old_hicon != new_hicon:
                            try:
                                self._user32.DestroyIcon(wintypes.HICON(old_hicon))
                            except Exception:
                                pass
                except Exception:
                    _LOG.debug("TaskbarCreated icon refresh skipped", exc_info=True)
            tip = build_tray_tooltip(
                attached=self._attached,
                overlay_running=self._overlay_running,
                status_error=self._status_error,
                locale=self._locale,
                version=self._version,
                update_available=self._update_available,
                latest_version=self._latest_version,
            )
            return self._add_icon(tip=tip)

    def _remove_icon(self) -> None:
        if self._icon_added and self._hwnd and self._shell32 is not None:
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = wintypes.HWND(self._hwnd)
            nid.uID = 1
            try:
                self._shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(nid))
            except Exception:
                pass
        self._icon_added = False

    def _show_context_menu(self) -> None:
        if not self._hwnd or self._user32 is None:
            return
        pt = _POINT()
        self._user32.GetCursorPos(ctypes.byref(pt))
        # Prefer custom rounded dark/light floating popup menu when attached to Tk host
        if self._on_show_popup is not None:
            x, y = int(pt.x), int(pt.y)
            popup_cb = self._on_show_popup
            if self._dispatch is not None:
                self._dispatch(lambda px=x, py=y: popup_cb(px, py))
            else:
                popup_cb(x, y)
            return

        # Fallback Win32 TrackPopupMenu when running standalone without a Tk host
        menu = self._user32.CreatePopupMenu()
        if not menu:
            return
        try:
            for item in self.menu_items():
                if item.separator:
                    self._user32.AppendMenuW(menu, _MF_SEPARATOR, 0, None)
                else:
                    label = f"{item.label} · {item.subtitle}" if item.subtitle else item.label
                    self._user32.AppendMenuW(menu, item.flags, item.command_id, label)
            self._user32.SetForegroundWindow(wintypes.HWND(self._hwnd))
            selected = int(self._user32.TrackPopupMenu(
                menu,
                _TPM_LEFTALIGN | _TPM_BOTTOMALIGN | _TPM_RETURNCMD | _TPM_NONOTIFY | _TPM_RIGHTBUTTON,
                pt.x,
                pt.y,
                0,
                wintypes.HWND(self._hwnd),
                None,
            ))
            self._user32.PostMessageW(wintypes.HWND(self._hwnd), 0, 0, 0)
            if selected:
                self.handle_command(selected)
        finally:
            self._user32.DestroyMenu(menu)

    def _run_loop(self) -> None:
        hinstance = None
        registered = False
        try:
            user32, kernel32, shell32 = _configure_win32_apis()
            self._user32, self._kernel32, self._shell32 = user32, kernel32, shell32
            hinstance = kernel32.GetModuleHandleW(None)
            self._taskbar_created_msg = int(user32.RegisterWindowMessageW("TaskbarCreated"))
            self._hicon, self._owns_hicon = _load_tray_hicon(
                user32, self._icon_path, has_update=self._update_available,
            )

            @_WNDPROC
            def _wndproc(hwnd, msg, wparam, lparam):
                if msg == _WM_TRAYICON:
                    event = int(lparam) & 0xFFFF
                    if event == _WM_LBUTTONDBLCLK:
                        self.handle_command(CMD_OPEN_MANAGER)
                        return 0
                    if event == _NIN_BALLOONUSERCLICK:
                        self.handle_command(CMD_CHECK_UPDATES if self._update_available else CMD_OPEN_MANAGER)
                        return 0
                    if event in (_WM_RBUTTONUP, _WM_CONTEXTMENU):
                        self._show_context_menu()
                        return 0
                elif self._taskbar_created_msg and msg == self._taskbar_created_msg:
                    self.handle_taskbar_created()
                    return 0
                elif msg == _WM_CLOSE:
                    self._remove_icon()
                    user32.DestroyWindow(wintypes.HWND(hwnd))
                    return 0
                elif msg == _WM_DESTROY:
                    self._remove_icon()
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wndproc_ref = _wndproc
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = _wndproc
            wc.hInstance = hinstance
            wc.hIcon = wintypes.HICON(self._hicon)
            wc.lpszClassName = self._class_name
            if not user32.RegisterClassExW(ctypes.byref(wc)):
                _LOG.warning("RegisterClassExW failed for tray (err=%s)", ctypes.get_last_error())
                return
            registered = True

            hwnd = user32.CreateWindowExW(
                0, self._class_name, "PEP HUD Tray", 0,
                0, 0, 0, 0, None, None, hinstance, None,
            )
            if not hwnd:
                _LOG.warning("CreateWindowExW failed for tray (err=%s)", ctypes.get_last_error())
                return
            self._hwnd = int(hwnd)
            if not self._add_icon():
                _LOG.warning("Shell_NotifyIconW(NIM_ADD) failed (err=%s)", ctypes.get_last_error())
                user32.DestroyWindow(wintypes.HWND(self._hwnd))
                self._hwnd = 0
                return

            self._running = True
            self._ready.set()

            msg = _MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            _LOG.debug("Win32SystemTray loop terminated with error", exc_info=True)
        finally:
            self._remove_icon()
            if self._owns_hicon and self._hicon and self._user32 is not None:
                try:
                    self._user32.DestroyIcon(wintypes.HICON(self._hicon))
                except Exception:
                    pass
            self._hicon = 0
            self._owns_hicon = False
            if registered and self._user32 is not None:
                try:
                    self._user32.UnregisterClassW(self._class_name, hinstance)
                except Exception:
                    pass
            self._hwnd = 0
            self._running = False
            self._ready.set()


__all__ = [
    "CMD_CHECK_UPDATES",
    "CMD_EXIT_APP",
    "CMD_OPEN_DATA_FOLDER",
    "CMD_OPEN_MANAGER",
    "CMD_RESCAN_UID",
    "CMD_STATUS_HEADER",
    "CMD_TOGGLE_OVERLAY",
    "CMD_TOGGLE_THEME",
    "TrayFloatingMenu",
    "TrayMenuItem",
    "Win32SystemTray",
    "build_tray_menu_items",
    "build_tray_tooltip",
    "compose_tray_icon_image",
    "compute_popup_position",
]
