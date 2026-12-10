"""Keyboard-shortcut simulation for ``keys``-mode buttons.

Types a combo (e.g. ``"a"``, ``"ctrl+shift+a"``) into the focused window via
Windows' ``SendInput`` API — the same mechanism every macro tool uses, so no
extra dependency is needed. Before each combo is typed the bridge brings the
Bitwig Studio window to the front, so strokes never land in whatever app
happens to have focus; if Bitwig isn't running the combo is dropped instead.

Bitwig side: assign the combo you want to type under Dashboard → Settings →
Shortcuts (Bitwig 6 lets every program function be bound to a key combo).
"""
from __future__ import annotations

import ctypes
import sys
from typing import Dict, List, Optional

IS_WINDOWS = sys.platform == "win32"

# Modifier tokens -> virtual-key codes.
_MODIFIERS: Dict[str, int] = {
    "ctrl": 0x11, "control": 0x11,
    "shift": 0x10,
    "alt": 0x12,
    "win": 0x5B, "cmd": 0x5B, "super": 0x5B,
}

# Named non-modifier keys.
_NAMED_KEYS: Dict[str, int] = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D,
    "esc": 0x1B, "escape": 0x1B, "tab": 0x09,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "comma": 0xBC, "period": 0xBE, "dot": 0xBE, "minus": 0xBD,
    "hyphen": 0xBD, "plus": 0xBB, "equal": 0xBB,
    "bracketleft": 0xDB, "bracketright": 0xDD,
    "backslash": 0xDC, "slash": 0xBF, "semicolon": 0xBA,
    "quote": 0xDE, "backquote": 0xC0, "grave": 0xC0,
}
for _n in range(1, 25):                      # F1 = 0x70 ... F24 = 0x87
    _NAMED_KEYS[f"f{_n}"] = 0x6F + _n

# Single punctuation characters typed literally ("," "." "-" ...). "+" must
# be written "plus": a bare "+" would be read as a combo separator.
_PUNCT: Dict[str, int] = {
    ",": 0xBC, ".": 0xBE, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD,
    "\\": 0xDC, "/": 0xBF, ";": 0xBA, "'": 0xDE, "`": 0xC0,
}


def parse_combo(text: str) -> Optional[List[int]]:
    """Parse ``"ctrl+shift+a"`` into a list of virtual key codes.

    Modifiers may appear in any order and are pressed first; the last
    non-modifier token is the key itself. Case-insensitive. Returns ``None``
    when the text holds no usable key (empty, unknown token, modifiers only).
    """
    tokens = [t.strip().lower() for t in text.split("+") if t.strip()]
    if not tokens:
        return None
    mods = set()
    key: Optional[int] = None
    for tok in tokens:
        if tok in _MODIFIERS:
            mods.add(_MODIFIERS[tok])
            continue
        code = _vk_for_token(tok)
        if code is None:
            return None
        key = code
    if key is None:
        return None
    # Canonical modifier order (by key code) so "shift+ctrl+a" and
    # "ctrl+shift+a" parse identically.
    return sorted(mods) + [key]


def _vk_for_token(tok: str) -> Optional[int]:
    if tok in _NAMED_KEYS:
        return _NAMED_KEYS[tok]
    if len(tok) == 1:
        if "a" <= tok <= "z":
            return ord(tok.upper())
        if "0" <= tok <= "9":
            return ord(tok)
        if tok in _PUNCT:
            return _PUNCT[tok]
    return None


# ---- SendInput plumbing (Windows only) ----------------------------------

if IS_WINDOWS:
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort),
                    ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_ulong),
                    ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong))]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", ctypes.c_ulong),
                    ("wParamL", ctypes.c_ushort),
                    ("wParamH", ctypes.c_ushort)]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT),
                    ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("union", _INPUTUNION)]

    _INPUT_KEYBOARD = 1
    _KEYEVENTF_KEYUP = 0x0002

    def _send_vk_sequence(codes: List[int]) -> None:
        """Press modifiers, tap the key, release everything (key first)."""
        events = [(c, 0) for c in codes]
        events += [(c, _KEYEVENTF_KEYUP) for c in reversed(codes)]
        arr = (_INPUT * len(events))()
        for i, (vk, flags) in enumerate(events):
            arr[i].type = _INPUT_KEYBOARD
            arr[i].union.ki.wVk = vk
            arr[i].union.ki.dwFlags = flags
        _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))

    def find_bitwig_window() -> Optional[int]:
        """HWND of the first visible window titled "Bitwig Studio...", or None."""
        found: List[int] = []
        proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p,
                                  ctypes.c_void_p)

        def _cb(hwnd, _lparam):
            if not _user32.IsWindowVisible(hwnd):
                return True
            length = _user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value.startswith("Bitwig Studio"):
                found.append(int(hwnd))
                return False
            return True

        _user32.EnumWindows(proc(_cb), 0)
        return found[0] if found else None

    def _bring_to_front(hwnd: int) -> bool:
        """Force ``hwnd`` foreground (AttachThreadInput lifts the Windows
        restriction that blocks SetForegroundWindow from background apps)."""
        if _user32.GetForegroundWindow() == hwnd:
            return True
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, 9)         # SW_RESTORE
        fg = _user32.GetForegroundWindow()
        fg_thread = _user32.GetWindowThreadProcessId(fg, None)
        my_thread = _kernel32.GetCurrentThreadId()
        attached = False
        if fg_thread and fg_thread != my_thread:
            attached = bool(_user32.AttachThreadInput(my_thread, fg_thread,
                                                      True))
        try:
            _user32.BringWindowToTop(hwnd)
            _user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                _user32.AttachThreadInput(my_thread, fg_thread, False)
        return _user32.GetForegroundWindow() == hwnd


def send_combo(text: str) -> bool:
    """Type ``text`` (e.g. ``"ctrl+shift+a"``) into the focused window.

    Bitwig Studio is brought to the front first; when it isn't running (or
    can't be focused) the combo is dropped rather than typed blind. Returns
    True when the keystrokes were delivered.
    """
    codes = parse_combo(text)
    if not codes:
        return False
    if not IS_WINDOWS:
        print(f"[keys] keyboard simulation needs Windows; "
              f"combo {text!r} dropped")
        return False
    hwnd = find_bitwig_window()
    if hwnd is None:
        print(f"[keys] Bitwig window not found; combo {text!r} dropped")
        return False
    if not _bring_to_front(hwnd):
        print(f"[keys] could not focus Bitwig; combo {text!r} dropped")
        return False
    _send_vk_sequence(codes)
    return True
