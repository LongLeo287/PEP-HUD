# PEP HUD — Copyright (c) 2026 LongLeo (https://github.com/LongLeo287/PEP-HUD)
# SPDX-License-Identifier: AGPL-3.0-or-later
"""100% Read-Only Global Hotkeys Manager using Win32 RegisterHotKey / UnregisterHotKey.

Design invariants:
- Strictly uses standard Win32 ``RegisterHotKey`` / ``UnregisterHotKey`` ONLY.
  NEVER uses ``SetWindowsHookEx``, low-level keyboard hooks, or input injection.
- Runs on a lightweight dedicated daemon thread with thread-scoped Win32
  ``WM_HOTKEY`` delivery (``hWnd=None``), so shortcuts stay responsive even
  when ``ManagerWindow`` is minimized to System Tray, without ever touching
  Tkinter directly from a Win32 callback.
- Validates all bindings strictly so bare alphanumeric / game-control keys
  (e.g. ``W``, ``A``, ``S``, ``D``, ``E``) can never be bound accidentally.
- Detects internal duplicate shortcuts and gracefully reports OS-level
  ``RegisterHotKey`` conflicts (e.g. shortcut already claimed by another app).
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import sys
import threading
from typing import Callable, Mapping


_LOG = logging.getLogger(__name__)

# Canonical action IDs in display order
HOTKEY_ACTION_TOGGLE_OVERLAY = "toggle_overlay"
HOTKEY_ACTION_TOGGLE_STREAMER = "toggle_streamer_mode"
HOTKEY_ACTION_RESCAN_UID_LANG = "rescan_uid_language"

HOTKEY_ACTIONS: tuple[str, ...] = (
    HOTKEY_ACTION_TOGGLE_OVERLAY,
    HOTKEY_ACTION_TOGGLE_STREAMER,
    HOTKEY_ACTION_RESCAN_UID_LANG,
)

DEFAULT_HOTKEY_BINDINGS: dict[str, str] = {
    HOTKEY_ACTION_TOGGLE_OVERLAY: "Ctrl+Shift+H",
    HOTKEY_ACTION_TOGGLE_STREAMER: "Ctrl+Shift+S",
    HOTKEY_ACTION_RESCAN_UID_LANG: "Ctrl+Shift+R",
}

DEFAULT_HOTKEYS_ENABLED = True

# Win32 modifier flags for RegisterHotKey
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

_WM_QUIT = 0x0012
_WM_HOTKEY = 0x0312
_WM_APP = 0x8000
_WM_APP_RELOAD = _WM_APP + 11
_PM_NOREMOVE = 0x0000

_MODIFIER_CANONICAL_ORDER: tuple[tuple[str, int], ...] = (
    ("Ctrl", MOD_CONTROL),
    ("Alt", MOD_ALT),
    ("Shift", MOD_SHIFT),
)

_MODIFIER_ALIASES: dict[str, str] = {
    "ctrl": "Ctrl",
    "control": "Ctrl",
    "control_l": "Ctrl",
    "control_r": "Ctrl",
    "alt": "Alt",
    "alt_l": "Alt",
    "alt_r": "Alt",
    "menu": "Alt",
    "shift": "Shift",
    "shift_l": "Shift",
    "shift_r": "Shift",
}

_FUNCTION_KEYS: dict[str, int] = {f"F{i}": 0x6F + i for i in range(1, 13)}

_SPECIAL_KEYS: dict[str, tuple[str, int]] = {
    "home": ("Home", 0x24),
    "end": ("End", 0x23),
    "insert": ("Insert", 0x2D),
    "ins": ("Insert", 0x2D),
    "delete": ("Delete", 0x2E),
    "del": ("Delete", 0x2E),
    "pageup": ("PageUp", 0x21),
    "prior": ("PageUp", 0x21),
    "pgup": ("PageUp", 0x21),
    "pagedown": ("PageDown", 0x22),
    "next": ("PageDown", 0x22),
    "pgdn": ("PageDown", 0x22),
    "up": ("Up", 0x26),
    "down": ("Down", 0x28),
    "left": ("Left", 0x25),
    "right": ("Right", 0x27),
    "space": ("Space", 0x20),
    "tab": ("Tab", 0x09),
    "pause": ("Pause", 0x13),
    "minus": ("-", 0xBD),
    "-": ("-", 0xBD),
    "equal": ("=", 0xBB),
    "=": ("=", 0xBB),
    "bracketleft": ("[", 0xDB),
    "[": ("[", 0xDB),
    "bracketright": ("]", 0xDD),
    "]": ("]", 0xDD),
    "semicolon": (";", 0xBA),
    ";": (";", 0xBA),
    "apostrophe": ("'", 0xDE),
    "'": ("'", 0xDE),
    "comma": (",", 0xBC),
    ",": (",", 0xBC),
    "period": (".", 0xBE),
    ".": (".", 0xBE),
    "slash": ("/", 0xBF),
    "/": ("/", 0xBF),
    "grave": ("`", 0xC0),
    "`": ("`", 0xC0),
    **{f"kp_{d}": (f"Numpad{d}", 0x60 + d) for d in range(10)},
    **{f"numpad{d}": (f"Numpad{d}", 0x60 + d) for d in range(10)},
}

_SYMBOL_KEYS: frozenset[str] = frozenset({
    "-", "=", "[", "]", ";", "'", ",", ".", "/", "`", "\\",
})

# Shifted punctuation/symbol keysyms emitted by Tk when pressing Shift+<symbol>
_SHIFTED_SYMBOL_KEYSYMS: frozenset[str] = frozenset({
    "question", "underscore", "plus", "braceleft", "braceright",
    "colon", "quotedbl", "less", "greater", "asciitilde",
    "exclam", "at", "numbersign", "dollar", "percent",
    "asciicircum", "ampersand", "asterisk", "parenleft", "parenright",
    "bar", "backslash",
    "?", "_", "+", "{", "}", ":", '"', "<", ">", "~",
    "!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "|", "\\",
    "-", "=", "[", "]", ";", "'", ",", ".", "/", "`",
})

# Pure modifier keysyms ignored while waiting for the non-modifier trigger key
_PURE_MODIFIER_KEYSYMS: frozenset[str] = frozenset({
    "control_l", "control_r", "alt_l", "alt_r", "shift_l", "shift_r",
    "super_l", "super_r", "win_l", "win_r", "meta_l", "meta_r",
    "caps_lock", "num_lock", "scroll_lock",
})


@dataclass(frozen=True, slots=True)
class ParsedHotkey:
    """Validated, canonical representation of a global hotkey binding."""

    modifiers: tuple[str, ...]
    key: str
    mod_mask: int
    vk: int
    canonical: str


@dataclass(frozen=True, slots=True)
class HotkeyRegistrationReport:
    """Result of applying a set of hotkey bindings to the OS."""

    enabled: bool
    registered: dict[str, str]
    conflicts: dict[str, str]  # action -> conflict reason code ("os_conflict" | "duplicate:<other>" | "invalid:<err>")


def default_hotkey_bindings() -> dict[str, str]:
    """Return a fresh copy of the default PEP HUD hotkey bindings."""
    return dict(DEFAULT_HOTKEY_BINDINGS)


def parse_hotkey_combo(combo: object) -> tuple[ParsedHotkey | None, str | None]:
    """Parse and validate a hotkey string like ``'Ctrl+Shift+H'`` or ``'F9'``.

    Returns ``(ParsedHotkey, None)`` on success, ``(None, None)`` for empty/unbound,
    or ``(None, error_code)`` on validation failure:
    - ``"require_modifier"``: bare non-function key (protects game controls like WASD/E).
    - ``"altgr_conflict"``: ``Ctrl+Alt+<key>`` conflicts with Windows ``AltGr`` on European keyboards.
    - ``"shift_symbol_conflict"``: bare ``Shift+<symbol>`` conflicts across international keyboard layouts.
    - ``"incomplete"``: only modifiers provided, missing trigger key.
    - ``"unsupported_key"``: unrecognized or disallowed key token.
    - ``"multiple_keys"``: more than one non-modifier key in combo.
    """
    if combo is None:
        return (None, None)
    raw = str(combo).strip()
    if not raw:
        return (None, None)

    tokens = [tok.strip() for tok in raw.split("+") if tok.strip()]
    if not tokens:
        return (None, None)

    mod_set: set[str] = set()
    key_name: str | None = None
    key_vk: int | None = None
    is_function_key = False
    is_shifted_symbol = False

    for tok in tokens:
        low = tok.casefold()
        if low in _MODIFIER_ALIASES:
            mod_set.add(_MODIFIER_ALIASES[low])
            continue
        if low in ("win", "super", "meta", "cmd", "command", "escape", "esc"):
            return (None, "unsupported_key")
        if key_name is not None:
            return (None, "multiple_keys")

        upper = tok.upper()
        if upper in _FUNCTION_KEYS:
            key_name = upper
            key_vk = _FUNCTION_KEYS[upper]
            is_function_key = True
        elif len(upper) == 1 and "A" <= upper <= "Z":
            key_name = upper
            key_vk = ord(upper)
        elif len(upper) == 1 and "0" <= upper <= "9":
            key_name = upper
            key_vk = ord(upper)
        elif low in _SPECIAL_KEYS:
            key_name, key_vk = _SPECIAL_KEYS[low]
        elif low in _SHIFTED_SYMBOL_KEYSYMS:
            key_name = tok
            key_vk = 0
            is_shifted_symbol = True
        else:
            return (None, "unsupported_key")

    if key_name is None or key_vk is None:
        return (None, "incomplete")

    # International keyboard safety (TanStack/hotkeys rule):
    # 1. Ctrl+Alt+<key> collides with Windows AltGr on European layouts (DE/FR/ES/IT/PT/TR).
    if "Ctrl" in mod_set and "Alt" in mod_set:
        return (None, "altgr_conflict")
    # 2. Bare Shift+<symbol> shifts unpredictably across keyboard layouts.
    if mod_set == {"Shift"} and (key_name in _SYMBOL_KEYS or is_shifted_symbol):
        return (None, "shift_symbol_conflict")
    if is_shifted_symbol:
        return (None, "unsupported_key")

    # Safety rule: standalone F1-F12 is permitted; all other keys require >= 1 modifier
    if not mod_set and not is_function_key:
        return (None, "require_modifier")

    ordered_mods = tuple(name for name, _flag in _MODIFIER_CANONICAL_ORDER if name in mod_set)
    mod_mask = 0
    for name, flag in _MODIFIER_CANONICAL_ORDER:
        if name in mod_set:
            mod_mask |= flag

    canonical = "+".join((*ordered_mods, key_name))
    return (
        ParsedHotkey(
            modifiers=ordered_mods,
            key=key_name,
            mod_mask=mod_mask,
            vk=key_vk,
            canonical=canonical,
        ),
        None,
    )


def format_tk_keypress_to_combo(keysym: str, state: int) -> tuple[str | None, str | None]:
    """Convert a Tkinter ``<KeyPress>`` ``(keysym, state)`` into a canonical combo string.

    Returns ``(None, "cancel")`` for Escape, ``(None, "modifier_only")`` while a
    modifier key itself is pressed, ``(combo, None)`` for a valid combo, or
    ``(None, error_code)`` when invalid (e.g. bare ``W`` -> ``"require_modifier"``).
    """
    sym = str(keysym or "").strip()
    low = sym.casefold()
    if not sym:
        return (None, "unsupported_key")
    if low == "escape":
        return (None, "cancel")
    if low in _PURE_MODIFIER_KEYSYMS:
        return (None, "modifier_only")

    # Tkinter modifier bits on Windows: Shift=0x0001, Control=0x0004, Alt=0x0008 or 0x20000
    mods: list[str] = []
    if state & 0x0004:
        mods.append("Ctrl")
    if state & (0x0008 | 0x20000):
        mods.append("Alt")
    if state & 0x0001:
        mods.append("Shift")

    if mods == ["Shift"] and low in _SHIFTED_SYMBOL_KEYSYMS:
        return (None, "shift_symbol_conflict")

    candidate = "+".join((*mods, sym))
    parsed, err = parse_hotkey_combo(candidate)
    if err is not None:
        return (None, err)
    if parsed is None:
        return (None, "unsupported_key")
    return (parsed.canonical, None)


def normalize_hotkey_bindings(value: object) -> dict[str, str]:
    """Normalize persisted or caller-supplied hotkey bindings safely.

    - Missing action keys fall back to ``DEFAULT_HOTKEY_BINDINGS``.
    - Explicit empty string ``""`` or ``None`` preserves unbound (disabled) state.
    - Invalid strings fall back to the action's default so corrupted JSON never
      breaks startup.
    """
    normalized = default_hotkey_bindings()
    if not isinstance(value, Mapping):
        return normalized
    for action in HOTKEY_ACTIONS:
        if action not in value:
            continue
        raw = value.get(action)
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            normalized[action] = ""
            continue
        parsed, err = parse_hotkey_combo(raw)
        if err is None and parsed is not None:
            normalized[action] = parsed.canonical
        else:
            normalized[action] = DEFAULT_HOTKEY_BINDINGS[action]
    return normalized


def detect_duplicate_bindings(bindings: Mapping[str, str]) -> dict[str, str]:
    """Return ``{action: other_action}`` for any duplicate non-empty canonical combos."""
    seen: dict[str, str] = {}
    duplicates: dict[str, str] = {}
    for action in HOTKEY_ACTIONS:
        combo = str(bindings.get(action, "") or "").strip()
        if not combo:
            continue
        parsed, err = parse_hotkey_combo(combo)
        if err is not None or parsed is None:
            continue
        key = parsed.canonical.casefold()
        if key in seen:
            other = seen[key]
            duplicates[action] = other
            duplicates.setdefault(other, action)
        else:
            seen[key] = action
    return duplicates


class _MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


def _load_user32_hotkeys():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
    user32.UnregisterHotKey.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = (ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    user32.GetMessageW.restype = wintypes.BOOL
    user32.PeekMessageW.argtypes = (
        ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT,
    )
    user32.PeekMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.PostThreadMessageW.restype = wintypes.BOOL
    return user32


def _current_win32_thread_id() -> int:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentThreadId.argtypes = ()
    k32.GetCurrentThreadId.restype = wintypes.DWORD
    return int(k32.GetCurrentThreadId())


class GlobalHotkeyManager:
    """Thread-safe Win32 ``RegisterHotKey`` / ``UnregisterHotKey`` manager.

    For tests (or non-Windows hosts), pass ``register_fn`` and ``unregister_fn``
    to run synchronously without touching the OS message loop.
    """

    def __init__(
        self,
        *,
        on_trigger: Callable[[str], None] | None = None,
        register_fn: Callable[[int, int, int], bool] | None = None,
        unregister_fn: Callable[[int], bool] | None = None,
        enabled: bool = DEFAULT_HOTKEYS_ENABLED,
        bindings: Mapping[str, str] | None = None,
    ) -> None:
        self._on_trigger = on_trigger
        self._custom_register = register_fn
        self._custom_unregister = unregister_fn
        self._lock = threading.RLock()
        self._enabled = bool(enabled)
        self._bindings = normalize_hotkey_bindings(bindings)
        self._id_to_action: dict[int, str] = {}
        self._registered: dict[str, str] = {}
        self._conflicts: dict[str, str] = {}
        self._next_id = 100

        # Dedicated Win32 message-loop thread state (used only when live Win32 mode)
        self._thread: threading.Thread | None = None
        self._win32_tid: int = 0
        self._ready_ev = threading.Event()
        self._reload_done_ev = threading.Event()
        self._stopped = False
        self._user32 = None

    @property
    def enabled(self) -> bool:
        with self._lock:
            return self._enabled

    @property
    def bindings(self) -> dict[str, str]:
        with self._lock:
            return dict(self._bindings)

    @property
    def report(self) -> HotkeyRegistrationReport:
        with self._lock:
            return HotkeyRegistrationReport(
                enabled=self._enabled,
                registered=dict(self._registered),
                conflicts=dict(self._conflicts),
            )

    def _use_live_win32_thread(self) -> bool:
        return (
            sys.platform == "win32"
            and self._custom_register is None
            and self._custom_unregister is None
        )

    def start(self) -> HotkeyRegistrationReport:
        """Start the hotkey manager and register all enabled bindings."""
        with self._lock:
            self._stopped = False
        if not self._use_live_win32_thread():
            return self._apply_bindings_sync()

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self.update(enabled=self._enabled, bindings=self._bindings)
            self._ready_ev.clear()
            self._reload_done_ev.clear()
            self._thread = threading.Thread(
                target=self._win32_loop,
                name="pep-global-hotkeys",
                daemon=True,
            )
            self._thread.start()
        self._ready_ev.wait(timeout=3.0)
        return self.report

    def update(
        self,
        *,
        enabled: bool | None = None,
        bindings: Mapping[str, str] | None = None,
    ) -> HotkeyRegistrationReport:
        """Hot-update enabled state and/or bindings cleanly without restarting."""
        with self._lock:
            if enabled is not None:
                self._enabled = bool(enabled)
            if bindings is not None:
                self._bindings = normalize_hotkey_bindings(bindings)
            is_live = self._use_live_win32_thread()
            tid = self._win32_tid
            alive = self._thread is not None and self._thread.is_alive()

        if not is_live:
            return self._apply_bindings_sync()

        if not alive or not tid:
            return self.start()

        self._reload_done_ev.clear()
        try:
            u32 = self._user32 or _load_user32_hotkeys()
            u32.PostThreadMessageW(wintypes.DWORD(tid), _WM_APP_RELOAD, 0, 0)
            self._reload_done_ev.wait(timeout=2.5)
        except Exception:
            _LOG.debug("Failed to post hotkey reload message", exc_info=True)
        return self.report

    def stop(self) -> None:
        """Unregister all hotkeys cleanly and stop the background thread."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            is_live = self._use_live_win32_thread()
            tid = self._win32_tid
            thread = self._thread

        if not is_live:
            self._unregister_all_sync()
            return

        if tid:
            try:
                u32 = self._user32 or _load_user32_hotkeys()
                u32.PostThreadMessageW(wintypes.DWORD(tid), _WM_QUIT, 0, 0)
            except Exception:
                pass
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        with self._lock:
            self._thread = None
            self._win32_tid = 0
            self._id_to_action.clear()
            self._registered.clear()

    def simulate_hotkey_id(self, hotkey_id: int) -> bool:
        """Invoke the trigger callback for ``hotkey_id`` (useful for deterministic tests)."""
        with self._lock:
            action = self._id_to_action.get(int(hotkey_id))
            cb = self._on_trigger
        if action and callable(cb):
            cb(action)
            return True
        return False

    def _do_register(self, hotkey_id: int, mod_mask: int, vk: int) -> bool:
        if self._custom_register is not None:
            return bool(self._custom_register(hotkey_id, mod_mask, vk))
        if sys.platform != "win32":
            return False
        u32 = self._user32 or _load_user32_hotkeys()
        return bool(u32.RegisterHotKey(None, int(hotkey_id), int(mod_mask | MOD_NOREPEAT), int(vk)))

    def _do_unregister(self, hotkey_id: int) -> bool:
        if self._custom_unregister is not None:
            return bool(self._custom_unregister(hotkey_id))
        if sys.platform != "win32":
            return False
        u32 = self._user32 or _load_user32_hotkeys()
        return bool(u32.UnregisterHotKey(None, int(hotkey_id)))

    def _unregister_all_sync(self) -> None:
        with self._lock:
            ids = list(self._id_to_action.keys())
            self._id_to_action.clear()
            self._registered.clear()
        for hid in ids:
            try:
                self._do_unregister(hid)
            except Exception:
                pass

    def _apply_bindings_sync(self) -> HotkeyRegistrationReport:
        self._unregister_all_sync()
        with self._lock:
            enabled = self._enabled
            bindings = dict(self._bindings)

        registered: dict[str, str] = {}
        conflicts: dict[str, str] = {}
        id_map: dict[int, str] = {}

        if enabled:
            dups = detect_duplicate_bindings(bindings)
            for action in HOTKEY_ACTIONS:
                combo = str(bindings.get(action, "") or "").strip()
                if not combo:
                    continue
                if action in dups:
                    conflicts[action] = f"duplicate:{dups[action]}"
                    continue
                parsed, err = parse_hotkey_combo(combo)
                if err is not None or parsed is None:
                    conflicts[action] = f"invalid:{err or 'unsupported_key'}"
                    continue
                with self._lock:
                    hid = self._next_id
                    self._next_id += 1
                ok = False
                try:
                    ok = self._do_register(hid, parsed.mod_mask, parsed.vk)
                except Exception:
                    ok = False
                if ok:
                    id_map[hid] = action
                    registered[action] = parsed.canonical
                else:
                    conflicts[action] = "os_conflict"
                    _LOG.warning("Global hotkey conflict for %s (%s): already in use", action, parsed.canonical)

        with self._lock:
            self._id_to_action = id_map
            self._registered = registered
            self._conflicts = conflicts
            return HotkeyRegistrationReport(
                enabled=enabled,
                registered=dict(registered),
                conflicts=dict(conflicts),
            )

    def _win32_loop(self) -> None:
        try:
            u32 = _load_user32_hotkeys()
            self._user32 = u32
            self._win32_tid = _current_win32_thread_id()
            # Force creation of this thread's message queue before signaling ready
            msg = _MSG()
            u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, _PM_NOREMOVE)
            self._apply_bindings_sync()
        except Exception:
            _LOG.debug("GlobalHotkeyManager init error", exc_info=True)
        finally:
            self._ready_ev.set()

        try:
            msg = _MSG()
            while not self._stopped:
                ret = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                if msg.message == _WM_APP_RELOAD:
                    self._apply_bindings_sync()
                    self._reload_done_ev.set()
                elif msg.message == _WM_HOTKEY:
                    hid = int(msg.wParam)
                    with self._lock:
                        action = self._id_to_action.get(hid)
                        cb = self._on_trigger
                    if action and callable(cb):
                        try:
                            cb(action)
                        except Exception:
                            _LOG.debug("Hotkey callback failed for %s", action, exc_info=True)
        finally:
            self._unregister_all_sync()
            self._reload_done_ev.set()


__all__ = [
    "DEFAULT_HOTKEYS_ENABLED",
    "DEFAULT_HOTKEY_BINDINGS",
    "GlobalHotkeyManager",
    "HOTKEY_ACTIONS",
    "HOTKEY_ACTION_RESCAN_UID_LANG",
    "HOTKEY_ACTION_TOGGLE_OVERLAY",
    "HOTKEY_ACTION_TOGGLE_STREAMER",
    "HotkeyRegistrationReport",
    "MOD_ALT",
    "MOD_CONTROL",
    "MOD_NOREPEAT",
    "MOD_SHIFT",
    "ParsedHotkey",
    "default_hotkey_bindings",
    "detect_duplicate_bindings",
    "format_tk_keypress_to_combo",
    "normalize_hotkey_bindings",
    "parse_hotkey_combo",
]
