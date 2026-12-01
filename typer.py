"""Typer v008 - human-like auto typer (CustomTkinter modern UI).

Paste text, press Start (or F6), click the target window during the
countdown, and the app retypes it with human-like timing + typo correction.

v007: finger-aware keystroke rhythm, more typo kinds, finish-by pacing,
breaks, word rethinks, continue from cursor, live setting changes while
paused, and settings remembered in ~/.typer.json.

v008: redesigned tabbed UI (Figma: Keymeleon UI v008) with live stats and
effects, plus AI touch-up: rule-based spelling/grammar slips and optional
local-AI rewording through Ollama (nothing leaves the computer).

Requirements:
    pip install pyautogui customtkinter

Run:
    python typer.py

Platform notes:
    Windows and macOS are both fully supported: global F6/F7 hotkeys,
    Unicode typing (é, ç, —, emoji…), the focus guard, and typo fixes that
    use each OS's own cursor keys.
    macOS: allow the app you launch from (e.g. Terminal) under System
    Settings → Privacy & Security → Accessibility. F-keys usually need fn.
    Linux: runs with basic typing; hotkeys / focus guard aren't available.
"""

from __future__ import annotations

import json
import queue
import random
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox
from typing import Callable

try:
    import pyautogui
except ImportError:
    pyautogui = None

try:
    import customtkinter as ctk
except ImportError:
    ctk = None

if pyautogui is not None:
    # pyautogui sleeps 0.1 s after *every* call by default, which roughly
    # halved the real typing speed. This app does its own timing.
    pyautogui.PAUSE = 0
    # Keep the fail-safe: slam the mouse into a screen corner to abort a run.
    pyautogui.FAILSAFE = True


# =====================================================================
# Platform layer
#
# Everything OS-specific lives here. The rest of the app only uses:
#   HAS_FOCUS_GUARD / HAS_UNICODE_INPUT / HAS_GLOBAL_HOTKEYS
#   foreground_token()   who has keyboard focus right now (0 = unknown)
#   own_token(widget)    the same kind of value for Typer itself
#   send_unicode(ch)     type any character, or None if unsupported
#   WORD_LEFT_KEYS       hotkey that jumps one word left
#   LINE_END_KEYS        hotkey that jumps to the end of the line
#   GlobalHotkeys        system-wide F6/F7 without a keyboard hook
#   permission_problem() a message if the OS is blocking us, else None
#   UI_FONT / MONO_FONT  native-looking font families
# =====================================================================

IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

HAS_FOCUS_GUARD = False
HAS_UNICODE_INPUT = False
HAS_GLOBAL_HOTKEYS = False
send_unicode: Callable[[str], None] | None = None

if IS_MAC:
    WORD_LEFT_KEYS: tuple[str, ...] = ("option", "left")
    LINE_END_KEYS: tuple[str, ...] = ("command", "right")
    UI_FONT, MONO_FONT = "Helvetica Neue", "Menlo"
    HOTKEY_HINT = "fn+F6 / fn+F7 on most Mac keyboards"
else:
    WORD_LEFT_KEYS = ("ctrl", "left")
    LINE_END_KEYS = ("end",)
    UI_FONT, MONO_FONT = "Segoe UI", "Consolas"
    HOTKEY_HINT = "F6 / F7"


def foreground_token() -> int:
    return 0


def own_token(widget) -> int:
    return 0


def permission_problem() -> str | None:
    return None


class _NoHotkeys:
    """Fallback: no global hotkeys on this OS."""

    def __init__(self, bindings: dict[str, Callable[[], None]]) -> None:
        self.bindings = bindings
        self.error: str | None = None

    def start(self) -> bool:
        self.error = "global hotkeys aren't supported on this OS"
        return False

    def stop(self) -> None:
        pass


GlobalHotkeys = _NoHotkeys


# --------------------------------------------------------------- Windows
if IS_WINDOWS:
    try:
        import ctypes
        from ctypes import wintypes

        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:
        _user32 = None

    if _user32 is not None:
        _GA_ROOT = 2
        _INPUT_KEYBOARD = 1
        _KEYEVENTF_KEYUP = 0x0002
        _KEYEVENTF_UNICODE = 0x0004
        _ULONG_PTR = ctypes.c_size_t

        class _MOUSEINPUT(ctypes.Structure):
            _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                        ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                        ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]

        class _KEYBDINPUT(ctypes.Structure):
            _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                        ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                        ("dwExtraInfo", _ULONG_PTR)]

        class _HARDWAREINPUT(ctypes.Structure):
            _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD),
                        ("wParamH", wintypes.WORD)]

        class _INPUTUNION(ctypes.Union):
            # The mouse member must be present so the union has the right size.
            _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT),
                        ("hi", _HARDWAREINPUT)]

        class _INPUT(ctypes.Structure):
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

        _user32.GetForegroundWindow.restype = wintypes.HWND
        _user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        _user32.GetAncestor.restype = wintypes.HWND
        _user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int)
        _user32.SendInput.restype = wintypes.UINT
        _user32.RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int,
                                           wintypes.UINT, wintypes.UINT)
        _user32.RegisterHotKey.restype = wintypes.BOOL
        _user32.UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
        _user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                        wintypes.UINT, wintypes.UINT)
        _user32.GetMessageW.restype = ctypes.c_int
        _user32.PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT,
                                               wintypes.WPARAM, wintypes.LPARAM)

        def foreground_token() -> int:  # noqa: F811
            try:
                return int(_user32.GetForegroundWindow() or 0)
            except Exception:
                return 0

        def own_token(widget) -> int:  # noqa: F811
            # Tk's winfo_id is a child window; compare its top-level parent.
            try:
                hwnd = int(widget.winfo_id())
                return int(_user32.GetAncestor(hwnd, _GA_ROOT) or hwnd)
            except Exception:
                return 0

        def _win_send_unicode(char: str) -> None:
            raw = char.encode("utf-16-le")
            events = []
            for i in range(0, len(raw), 2):
                code = int.from_bytes(raw[i:i + 2], "little")
                for flags in (_KEYEVENTF_UNICODE,
                              _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP):
                    inp = _INPUT(type=_INPUT_KEYBOARD)
                    inp.u.ki = _KEYBDINPUT(wVk=0, wScan=code, dwFlags=flags,
                                           time=0, dwExtraInfo=0)
                    events.append(inp)
            arr = (_INPUT * len(events))(*events)
            if _user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT)) != len(events):
                raise OSError(ctypes.get_last_error(), "SendInput was blocked")

        class _WinHotkeys(_NoHotkeys):
            """RegisterHotKey: the OS only ever reports our own keys.

            While Typer is open, F6/F7 belong to it (other apps won't
            receive them).
            """

            _VK = {"F6": 0x75, "F7": 0x76}
            _MOD_NOREPEAT = 0x4000
            _WM_HOTKEY = 0x0312
            _WM_QUIT = 0x0012

            def __init__(self, bindings) -> None:
                super().__init__(bindings)
                self._thread_id = 0
                self._ready = threading.Event()

            def start(self) -> bool:
                threading.Thread(target=self._run, name="hotkeys", daemon=True).start()
                self._ready.wait(2.0)
                return self.error is None

            def _run(self) -> None:
                # Hotkeys must be registered on the thread that pumps messages.
                self._thread_id = _kernel32.GetCurrentThreadId()
                callbacks: dict[int, Callable[[], None]] = {}
                failed = []
                for hk_id, (key, cb) in enumerate(self.bindings.items(), start=1):
                    if _user32.RegisterHotKey(None, hk_id, self._MOD_NOREPEAT,
                                              self._VK[key]):
                        callbacks[hk_id] = cb
                    else:
                        failed.append(key)
                if failed:
                    self.error = f"{' and '.join(failed)} already taken by another app"
                self._ready.set()
                msg = wintypes.MSG()
                while _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                    if msg.message == self._WM_HOTKEY and msg.wParam in callbacks:
                        try:
                            callbacks[msg.wParam]()
                        except Exception:
                            pass
                for hk_id in callbacks:
                    _user32.UnregisterHotKey(None, hk_id)

            def stop(self) -> None:
                if self._thread_id:
                    _user32.PostThreadMessageW(self._thread_id, self._WM_QUIT, 0, 0)

        send_unicode = _win_send_unicode
        GlobalHotkeys = _WinHotkeys
        HAS_FOCUS_GUARD = HAS_UNICODE_INPUT = HAS_GLOBAL_HOTKEYS = True


# ----------------------------------------------------------------- macOS
if IS_MAC:
    import ctypes
    import os

    try:
        # Installed automatically alongside pyautogui on macOS.
        import Quartz
    except ImportError:
        Quartz = None
    try:
        from AppKit import NSWorkspace
    except ImportError:
        NSWorkspace = None

    if NSWorkspace is not None:
        def foreground_token() -> int:  # noqa: F811
            # Process ID of the frontmost app.
            try:
                app = NSWorkspace.sharedWorkspace().frontmostApplication()
                return int(app.processIdentifier()) if app is not None else 0
            except Exception:
                return 0

        def own_token(widget) -> int:  # noqa: F811
            return os.getpid()

        HAS_FOCUS_GUARD = True

    if Quartz is not None:
        def _mac_send_unicode(char: str) -> None:
            units = len(char.encode("utf-16-le")) // 2
            for key_down in (True, False):
                event = Quartz.CGEventCreateKeyboardEvent(None, 0, key_down)
                Quartz.CGEventKeyboardSetUnicodeString(event, units, char)
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

        send_unicode = _mac_send_unicode
        HAS_UNICODE_INPUT = True

    try:
        _ax = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
        _ax.AXIsProcessTrusted.restype = ctypes.c_bool
    except OSError:
        _ax = None

    def permission_problem() -> str | None:  # noqa: F811
        if _ax is None or _ax.AXIsProcessTrusted():
            return None
        who = ("Typer" if getattr(sys, "frozen", False)
               else "the app you started Typer from (for example Terminal)")
        return ("macOS is blocking Typer from typing.\n\n"
                "Open System Settings → Privacy & Security → Accessibility and "
                f"turn on {who}, then quit and reopen it.")

    try:
        _carbon = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/Carbon.framework/Carbon")
    except OSError:
        _carbon = None

    if _carbon is not None:
        def _fourcc(code: str) -> int:
            return int.from_bytes(code.encode("ascii"), "big")

        class _EventTypeSpec(ctypes.Structure):
            _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]

        class _EventHotKeyID(ctypes.Structure):
            _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

        _EventHandlerProc = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p,
                                             ctypes.c_void_p, ctypes.c_void_p)
        _carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
        _carbon.InstallEventHandler.argtypes = (
            ctypes.c_void_p, _EventHandlerProc, ctypes.c_ulong,
            ctypes.POINTER(_EventTypeSpec), ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p))
        _carbon.InstallEventHandler.restype = ctypes.c_int32
        _carbon.RemoveEventHandler.argtypes = (ctypes.c_void_p,)
        _carbon.RegisterEventHotKey.argtypes = (
            ctypes.c_uint32, ctypes.c_uint32, _EventHotKeyID, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))
        _carbon.RegisterEventHotKey.restype = ctypes.c_int32
        _carbon.UnregisterEventHotKey.argtypes = (ctypes.c_void_p,)
        _carbon.GetEventParameter.argtypes = (
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_ulong, ctypes.c_void_p, ctypes.c_void_p)
        _carbon.GetEventParameter.restype = ctypes.c_int32

        class _MacHotkeys(_NoHotkeys):
            """Carbon RegisterEventHotKey: no event tap, no Input Monitoring
            permission, and only our own keys are ever reported. Must be
            started on the main (Tk) thread; callbacks arrive there too.
            """

            _KEYCODE = {"F6": 0x61, "F7": 0x62}
            _SIGNATURE = _fourcc("KMLN")

            def __init__(self, bindings) -> None:
                super().__init__(bindings)
                self._callbacks: dict[int, Callable[[], None]] = {}
                self._refs: list[ctypes.c_void_p] = []
                self._handler_ref = ctypes.c_void_p()
                self._proc = _EventHandlerProc(self._on_event)  # keep alive

            def _on_event(self, _call_ref, event, _user) -> int:
                hk = _EventHotKeyID()
                status = _carbon.GetEventParameter(
                    event, _fourcc("----"), _fourcc("hkid"), None,
                    ctypes.sizeof(hk), None, ctypes.byref(hk))
                if status == 0 and hk.signature == self._SIGNATURE:
                    cb = self._callbacks.get(hk.id)
                    if cb is not None:
                        try:
                            cb()
                        except Exception:
                            pass
                return 0

            def start(self) -> bool:
                target = _carbon.GetApplicationEventTarget()
                spec = _EventTypeSpec(_fourcc("keyb"), 5)  # kEventHotKeyPressed
                if _carbon.InstallEventHandler(target, self._proc, 1,
                                               ctypes.byref(spec), None,
                                               ctypes.byref(self._handler_ref)):
                    self.error = "couldn't install the hotkey handler"
                    return False
                failed = []
                for hk_id, (key, cb) in enumerate(self.bindings.items(), start=1):
                    ref = ctypes.c_void_p()
                    status = _carbon.RegisterEventHotKey(
                        self._KEYCODE[key], 0, _EventHotKeyID(self._SIGNATURE, hk_id),
                        target, 0, ctypes.byref(ref))
                    if status == 0:
                        self._callbacks[hk_id] = cb
                        self._refs.append(ref)
                    else:
                        failed.append(key)
                if failed:
                    self.error = f"{' and '.join(failed)} already taken by another app"
                return self.error is None

            def stop(self) -> None:
                for ref in self._refs:
                    _carbon.UnregisterEventHotKey(ref)
                self._refs.clear()
                if self._handler_ref:
                    _carbon.RemoveEventHandler(self._handler_ref)
                    self._handler_ref = ctypes.c_void_p()

        GlobalHotkeys = _MacHotkeys
        HAS_GLOBAL_HOTKEYS = True


def press_keys(keys: tuple[str, ...]) -> None:
    """Press a single key or a modifier combo like ("command", "right")."""
    assert pyautogui is not None
    if len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)


DEFAULT_SAMPLE = (
    "The quick brown fox jumps over the lazy dog. Pack my box with five dozen liquor jugs!\n\n"
    "This is a sample paragraph to test human-like typing: commas, pauses, and mistakes "
    "included. Try the Start button, then click another window during the countdown."
)

# QWERTY neighbours used to pick a realistic wrong key.
KEY_NEIGHBORS: dict[str, list[str]] = {
    "q": ["w", "a", "s"], "w": ["q", "e", "a", "s", "d"], "e": ["w", "r", "s", "d", "f"],
    "r": ["e", "t", "d", "f", "g"], "t": ["r", "y", "f", "g", "h"], "y": ["t", "u", "g", "h", "j"],
    "u": ["y", "i", "h", "j", "k"], "i": ["u", "o", "j", "k", "l"], "o": ["i", "p", "k", "l", ";"],
    "p": ["o", "[", "l", ";", "'"], "a": ["q", "w", "s", "z", "x"], "s": ["a", "w", "e", "d", "z", "x", "c"],
    "d": ["s", "e", "r", "f", "x", "c", "v"], "f": ["d", "r", "t", "g", "c", "v", "b"],
    "g": ["f", "t", "y", "h", "v", "b", "n"], "h": ["g", "y", "u", "j", "b", "n", "m"],
    "j": ["h", "u", "i", "k", "n", "m", ","], "k": ["j", "i", "o", "l", "m", ",", "."],
    "l": ["k", "o", "p", ";", ",", ".", "/"], "z": ["a", "s", "x"], "x": ["z", "s", "d", "c"],
    "c": ["x", "d", "f", "v"], "v": ["c", "f", "g", "b"], "b": ["v", "g", "h", "n"],
    "n": ["b", "h", "j", "m"], "m": ["n", "j", "k", ","],
}

SENTENCE_END = set(".!?")
CLAUSE_PUNCT = set(",;:")
HOTKEY_START_PAUSE = "F6"
HOTKEY_STOP = "F7"

CORRECTION_IMMEDIATE = "Fix immediately"
CORRECTION_WORD = "Fix at end of word"
CORRECTION_SENTENCE = "Fix at end of sentence"
CORRECTION_PARAGRAPH = "Fix at end of paragraph"
# (chip label, correction mode)
FIX_LABELS: list[tuple[str, str]] = [
    ("Instant", CORRECTION_IMMEDIATE),
    ("End of Word", CORRECTION_WORD),
    ("End of Sentence", CORRECTION_SENTENCE),
    ("End of Paragraph", CORRECTION_PARAGRAPH),
]

# (name, main colour, hover colour)
ACCENT_CHOICES: list[tuple[str, str, str]] = [
    ("Green", "#2ea043", "#3fb950"),
    ("Blue", "#1f6feb", "#388bfd"),
    ("Purple", "#8957e5", "#a371f7"),
    ("Orange", "#d97706", "#f59e0b"),
    ("Red", "#da3633", "#f85149"),
]

ACCENT: dict[str, str] = {"name": "Green", "main": "#2ea043", "hover": "#3fb950"}

# Design tokens (Figma file "Keymeleon UI v008", collection "Keymeleon"; the app was renamed Typer).
C: dict[str, str] = {
    "bg": "#111214", "surface": "#1A1B1E", "surface2": "#232428", "field": "#141518",
    "border": "#2C2E33", "text": "#ECEDEE", "muted": "#9A9CA3", "faint": "#6B6E76",
    "danger": "#F48771", "danger_soft": "#3A2222",
}
TABS = ["Typing", "Humanize", "AI touch-up"]


def mix(a: str, b: str, t: float) -> str:
    """Blend hex colour a toward b by t (0 = a, 1 = b)."""
    pa = [int(a[i:i + 2], 16) for i in (1, 3, 5)]
    pb = [int(b[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02x}" for x, y in zip(pa, pb))

PROFILES: dict[str, dict] = {
    "Careful": {"wpm": "80", "typos": "1",
                "modes": ["Instant"], "think_p": 0.005,
                "sent": "1.5", "para": "4", "punct": "1.5"},
    "Natural": {"wpm": "120", "typos": "2",
                "modes": ["Instant", "End of Word"], "think_p": 0.01,
                "sent": "1", "para": "3", "punct": "1"},
    "Rushed": {"wpm": "170", "typos": "5",
               "modes": ["End of Word", "End of Sentence"], "think_p": 0.02,
               "sent": "0.3", "para": "1", "punct": "0.3"},
    "Hunt-and-peck": {"wpm": "35", "typos": "0.5",
                      "modes": ["Instant"], "think_p": 0.03,
                      "sent": "2", "para": "5", "punct": "2"},
}


def type_single_char(char: str) -> None:
    """Type one character, handling Enter/Tab and non-ASCII explicitly."""
    assert pyautogui is not None
    if char == "\n":
        pyautogui.press("enter")
    elif char == "\t":
        pyautogui.press("tab")
    elif char.isascii() and char.isprintable():
        pyautogui.write(char)
    elif send_unicode is not None:
        # pyautogui silently drops anything it has no key for (é, ç, —, “…).
        send_unicode(char)
    else:
        pyautogui.write(char)  # best effort on platforms without a Unicode path


# Touch-typing finger for each key (0-3 left hand, 4-7 right hand).
FINGER: dict[str, int] = {
    key: finger
    for finger, keys in enumerate(("qaz", "wsx", "edc", "rfvtgb",
                                   "yhnujm", "ik,", "ol.", "p;/"))
    for key in keys
}


def rhythm_factor(prev: str, char: str) -> float:
    """How much slower/faster this keystroke is than average, given the last one.

    Real typists roll quickly across alternating hands, stall when one finger
    has to hit two different keys in a row, and hesitate at the start of a word.
    These average ~1.0 over English text, so wpm_to_delays() still holds
    (checked in test_typer.py).
    """
    if char.isalnum() and not prev.isalnum():
        return 1.15                         # first letter of a word
    a, b = FINGER.get(prev.lower()), FINGER.get(char.lower())
    if a is None or b is None:
        return 1.0
    if prev.lower() == char.lower():
        return 0.9                          # same key twice: quick double tap
    if (a < 4) != (b < 4):
        return 0.85                         # alternating hands
    if a == b:
        return 1.3                          # same finger, different key
    return 1.0


def neighbor_key(char: str) -> str:
    """A realistic wrong key next to `char` on QWERTY, matching its case."""
    wrong = random.choice(KEY_NEIGHBORS[char.lower()])
    return wrong.upper() if char.isupper() else wrong


def pick_typo(text: str, idx: int) -> str | None:
    """Kind of instantly-fixed typo for text[idx], or None if none fits.

    neighbor: hit the key next door.   swap: type the pair reversed.
    skip: jump ahead a letter.          double: hit the key twice.
    """
    char = text[idx]
    nxt = text[idx + 1] if idx + 1 < len(text) else ""
    options: list[str] = []
    if char.lower() in KEY_NEIGHBORS:
        options += ["neighbor"] * 3
    if char.isalpha() and nxt.isalpha():
        options += ["swap", "skip"]
    if char.isalpha():
        options.append("double")
    return random.choice(options) if options else None


def rethink_start(text: str, end: int, words: int) -> int | None:
    """Index where the last `words` words before `end` begin, same line only.

    text[:end] must end in a space (we just typed it). Returns None when there
    aren't enough plain words on this line to delete and retype.
    """
    line = text[text.rfind("\n", 0, end) + 1:end]
    if not line.endswith(" ") or "\t" in line:
        return None
    body = line.rstrip(" ")
    parts = body.split(" ")
    if len(parts) < words or not all(parts[-words:]):
        return None
    span = len(" ".join(parts[-words:])) + (len(line) - len(body))
    return end - span


PACE_MIN, PACE_MAX = 0.4, 2.5        # delay multiplier limits for finish-by
BREAK_EVERY = (180.0, 480.0)         # seconds of typing between breaks
BREAK_LENGTH = (10.0, 60.0)          # seconds per break
BREAK_SHARE = 35.0 / (330.0 + 35.0)  # average fraction of time spent on breaks
RETHINK_P = 0.015                    # chance per word to delete and retype


def pace_scale(left_chars: int, left_secs: float, unit_spc: float,
               breaks: bool = False) -> float:
    """Delay multiplier that finishes `left_chars` in `left_secs`.

    unit_spc is the measured seconds per char at multiplier 1.0. Time for
    breaks still to come is set aside first.
    """
    if left_chars <= 0 or unit_spc <= 0:
        return 1.0
    if breaks:
        left_secs *= 1.0 - BREAK_SHARE
    if left_secs <= 0:
        return PACE_MIN
    return min(PACE_MAX, max(PACE_MIN, left_secs / left_chars / unit_spc))


SETTINGS_PATH = Path.home() / ".typer.json"
LEGACY_SETTINGS_PATH = Path.home() / ".keymeleon.json"   # before the rename


def load_settings(path: Path = SETTINGS_PATH) -> dict:
    """Saved settings, or {} if the file is missing or unreadable."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(data: dict, path: Path = SETTINGS_PATH) -> None:
    try:
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass  # read-only home etc.: settings just won't persist


def human_delay(char: str, min_speed: float, max_speed: float,
                think_p: float = 0.01, sent_wait: float = 1.0,
                para_wait: float = 3.0, punct_wait: float = 1.0,
                prev: str = "") -> float:
    """Punctuation-aware delay: base uniform + human-like multipliers."""
    base = random.uniform(min_speed, max_speed) * rhythm_factor(prev, char)
    if char in SENTENCE_END:
        base = base * 6.0 + sent_wait * random.uniform(0.7, 1.3)
    elif char == "\n":
        base = base * 5.0 + para_wait * random.uniform(0.7, 1.3)
    elif char in CLAUSE_PUNCT:
        base = base * 3.0 + punct_wait * random.uniform(0.7, 1.3)
    elif char == " ":
        base *= 1.1
    elif char.isupper():
        base += random.uniform(0.0, 0.05)
    if random.random() < think_p:
        base += random.uniform(0.4, 1.0)
    return max(0.0, base)


def structure_pause(text: str, newline_idx: int) -> float:
    """Extra beat after a newline when the next line is structured.

    Indented lines, bullets (-, *, >, #), and numbered items (1., 2))
    make humans pause to parse structure. Deeper indent = longer look.
    Returns 0.0 for plain prose continuations.
    """
    j = newline_idx + 1
    indent = 0
    while j < len(text) and text[j] in (" ", "\t"):
        indent += 4 if text[j] == "\t" else 1
        j += 1
    rest = text[j:j + 4]
    bulleted = rest.startswith(("- ", "* ", "> ", "# ", "//")) or (
        len(rest) >= 3 and rest[0].isdigit() and rest[1:3] in (". ", ") ")
    )
    if not indent and not bulleted:
        return 0.0
    level = min(indent // 4 + (1 if bulleted else 0), 4)
    return 0.2 + 0.08 * level + random.uniform(0.0, 0.25)


def wpm_to_delays(wpm: float, error_rate: float) -> tuple[float, float]:
    """Convert a target WPM into a (min, max) per-char delay range."""
    if wpm <= 0:
        raise ValueError("WPM must be positive")
    target_per_char = 12.0 / wpm
    avg = (target_per_char - error_rate * 0.12 - 0.02) / 1.35
    avg = max(0.0, avg)
    return (avg * 0.6, avg * 1.4)


# =====================================================================
# Touch-up: change the text itself before typing it.
# Spelling/grammar slips are rule-based (instant, no AI needed). Rewording
# uses an optional small local model through Ollama (stdlib HTTP only).
# Unlike keystroke typos, these changes are NOT corrected while typing.
# =====================================================================

# correct -> common real-world misspelling
MISSPELLINGS: dict[str, str] = {
    "receive": "recieve", "definitely": "definately", "separate": "seperate",
    "because": "becuase", "believe": "beleive", "occurred": "occured",
    "until": "untill", "which": "wich", "really": "realy", "beginning": "begining",
    "tomorrow": "tommorow", "necessary": "neccessary", "government": "goverment",
    "environment": "enviroment", "argument": "arguement", "embarrass": "embarass",
    "accommodate": "accomodate", "achieve": "acheive", "address": "adress",
    "apparently": "apparantly", "calendar": "calender", "existence": "existance",
    "friend": "freind", "interesting": "intresting", "probably": "probaly",
    "different": "diffrent", "especially": "especialy", "knowledge": "knowlege",
    "library": "libary", "restaurant": "restaraunt", "weird": "wierd",
    "truly": "truely", "writing": "writting", "piece": "peice", "the": "teh",
    "with": "wiht", "about": "abuot", "people": "poeple", "should": "shoud",
    "would": "woudl", "government's": "goverment's", "surprise": "suprise",
    "basically": "basicly", "finally": "finaly", "usually": "usualy",
    "immediately": "immediatly", "successful": "succesful", "occasion": "ocassion",
}

# (pattern, replacement): mistakes people actually make. \b-bounded, case kept.
GRAMMAR_SLIPS: list[tuple[str, str]] = [
    (r"it's", "its"), (r"its", "it's"), (r"you're", "your"), (r"they're", "their"),
    (r"there", "their"), (r"than", "then"), (r"could have", "could of"),
    (r"should have", "should of"), (r"would have", "would of"), (r"affect", "effect"),
    (r"fewer", "less"), (r"whom", "who"), (r"a lot", "alot"), (r"lose", "loose"),
    (r"don't", "dont"), (r"can't", "cant"), (r"doesn't", "doesnt"),
    (r"I'm", "im"), (r"each other", "eachother"),
]

STRENGTHS = {"Light": 0.35, "Medium": 0.65, "Heavy": 1.0}


def _match_case(model: str, word: str) -> str:
    if model.isupper() and len(model) > 1:
        return word.upper()
    if model[:1].isupper():
        return word[:1].upper() + word[1:]
    return word


def _generic_misspelling(word: str, rng: random.Random) -> str | None:
    """A plausible slip for words not in MISSPELLINGS: drop a double letter,
    flip ie/ei, or swap two middle letters."""
    low = word.lower()
    for i in range(len(low) - 1):
        if low[i] == low[i + 1] and low[i].isalpha():
            return word[:i] + word[i + 1:]
    for a, b in (("ie", "ei"), ("ei", "ie")):
        if a in low:
            i = low.index(a)
            return word[:i] + _match_case(word[i:i + 2], b) + word[i + 2:]
    if len(word) >= 7:
        i = rng.randint(2, len(word) - 4)
        return word[:i] + word[i + 1] + word[i] + word[i + 2:]
    return None


def add_slips(text: str, spelling: bool, grammar: bool, strength: float,
              rng: random.Random | None = None) -> str:
    """Plant realistic spelling and/or grammar mistakes in text.

    strength 0-1 scales how many: at 1.0 about one spelling slip per ~25
    words and most grammar opportunities taken; at 0.35 roughly a third of that.
    """
    import re
    rng = rng or random.Random()
    if grammar:
        for pattern, repl in GRAMMAR_SLIPS:
            rx = re.compile(r"\b" + pattern + r"\b", re.IGNORECASE)
            text = rx.sub(lambda m: (_match_case(m.group(0), repl)
                                     if rng.random() < 0.55 * strength else m.group(0)),
                          text)
        # Drop the odd comma before a conjunction ("…, and" -> "… and").
        text = re.sub(r", (and|but|so|or)\b",
                      lambda m: (" " + m.group(1)) if rng.random() < 0.4 * strength
                      else m.group(0), text)
    if spelling:
        words = list(re.finditer(r"[A-Za-z][A-Za-z']+", text))
        budget = max(1, round(len(words) / 25 * strength)) if words else 0
        known = [m for m in words if m.group(0).lower() in MISSPELLINGS]
        other = [m for m in words if len(m.group(0)) >= 6 and m not in known]
        rng.shuffle(known)
        rng.shuffle(other)
        picks: dict[int, str] = {}
        for m in known + other:
            if len(picks) >= budget:
                break
            w = m.group(0)
            slip = (_match_case(w, MISSPELLINGS[w.lower()]) if w.lower() in MISSPELLINGS
                    else _generic_misspelling(w, rng))
            if slip and slip != w:
                picks[m.start()] = slip
        for m in sorted(words, key=lambda m: -m.start()):
            if m.start() in picks:
                text = text[:m.start()] + picks[m.start()] + text[m.end():]
    return text


def changed_spans(old: str, new: str) -> list[tuple[int, int]]:
    """(start, end) char ranges in `new` that differ from `old`, word-level."""
    import difflib
    import re
    tok = lambda s: [(m.start(), m.end(), m.group(0)) for m in re.finditer(r"\S+", s)]
    a, b = tok(old), tok(new)
    sm = difflib.SequenceMatcher(a=[t[2] for t in a], b=[t[2] for t in b], autojunk=False)
    spans = []
    for op, _i1, _i2, j1, j2 in sm.get_opcodes():
        if op in ("replace", "insert") and j2 > j1:
            spans.append((b[j1][0], b[j2 - 1][1]))
    return spans


OLLAMA_URL = "http://127.0.0.1:11434"
AI_MODEL = "qwen2.5:0.5b"     # ~400 MB, fast on any recent laptop CPU
AI_MODEL_SIZE = "≈400 MB"


def _ollama(path: str, payload: dict | None = None, timeout: float = 120.0):
    """POST (or GET when payload is None) to the local Ollama server."""
    import urllib.request
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(OLLAMA_URL + path, data=data,
                                 headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=timeout)


def ai_status(model: str = AI_MODEL) -> str:
    """'ready', 'no-model' (Ollama runs, model missing) or 'off'."""
    try:
        with _ollama("/api/tags", timeout=1.5) as r:
            names = {m.get("name") for m in json.load(r).get("models", [])}
    except Exception:
        return "off"
    return "ready" if model in names or f"{model}:latest" in names else "no-model"


def ai_pull(progress: Callable[[str], None], model: str = AI_MODEL) -> None:
    """Download the model through Ollama, reporting progress text. Raises on failure."""
    with _ollama("/api/pull", {"model": model, "stream": True}, timeout=3600) as r:
        for line in r:
            msg = json.loads(line or b"{}")
            if msg.get("error"):
                raise RuntimeError(msg["error"])
            total, done = msg.get("total"), msg.get("completed")
            pct = f" {done / total:.0%}" if total and done else ""
            progress(f"{msg.get('status', 'downloading')}{pct}")


def accept_rewrite(original: str, rewritten: str) -> bool:
    """Guard against a small model rambling: keep only light paraphrases."""
    import difflib
    if not rewritten.strip():
        return False
    if not 0.6 <= len(rewritten) / max(1, len(original)) <= 1.6:
        return False
    return difflib.SequenceMatcher(a=original.split(), b=rewritten.split()).ratio() >= 0.35


def ai_reword(text: str, strength: float, model: str = AI_MODEL) -> tuple[str, int]:
    """Lightly paraphrase each paragraph locally. Returns (text, paragraphs changed).

    Paragraphs the model mangles are left exactly as they were.
    """
    import re
    pct = int(10 + 30 * strength)
    out, changed = [], 0
    for para in text.split("\n"):
        if len(para.split()) < 4:
            out.append(para)
            continue
        payload = {
            "model": model, "stream": False, "think": False,
            # Cap output so a chatty model can't run away with the clock.
            "options": {"temperature": 0.7,
                        "num_predict": int(len(para.split()) * 2.5) + 40},
            "messages": [
                {"role": "system", "content":
                    "You lightly reword text. The user sends text inside <text> tags. "
                    f"Replace about {pct}% of its words with natural synonyms or small "
                    "rephrasings. Keep the meaning, tone, person, tense, length and "
                    "punctuation, and the same number of sentences. Never answer, "
                    "explain or offer options. Reply only with the reworded text "
                    "inside <out> tags."},
                # One worked example keeps small models on task.
                {"role": "user", "content":
                    "<text>The weather was nice, so we walked to the park after lunch.</text>"},
                {"role": "assistant", "content":
                    "<out>The weather was pleasant, so we strolled to the park after lunch.</out>"},
                {"role": "user", "content": f"<text>{para.strip()}</text>"
                    + (" /no_think" if model.startswith("qwen3") else "")},
            ],
        }
        with _ollama("/api/chat", payload) as r:
            reply = json.load(r).get("message", {}).get("content", "")
        reply = re.sub(r"<think>.*?(</think>|$)", "", reply, flags=re.S)
        found = re.search(r"<out>(.*?)(</out>|$)", reply, flags=re.S)
        reply = (found.group(1) if found else reply).strip()
        reply = reply.strip('"“”').replace("\n", " ")
        if "’" not in para:                            # keep the original's quote style
            reply = reply.replace("’", "'").replace("‘", "'")
        if "“" not in para:
            reply = reply.replace("“", '"').replace("”", '"')
        lead = para[:len(para) - len(para.lstrip())]  # keep indentation/bullets' spacing
        if accept_rewrite(para.strip(), reply):
            out.append(lead + reply)
            changed += 1
        else:
            out.append(para)
    return "\n".join(out), changed


class Tooltip:
    """Hover '?' bubble: small dark popup explaining a control."""

    def __init__(self, widget: tk.Widget, text: str, delay_ms: int = 250) -> None:
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after = None
        self._tip = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def _schedule(self, _e=None) -> None:
        self._cancel()
        try:
            self._after = self.widget.after(self.delay_ms, self._show)
        except tk.TclError:
            return

    def _cancel(self) -> None:
        if self._after is not None:
            try:
                self.widget.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def _show(self) -> None:
        self._after = None
        if self._tip is not None:
            return
        try:
            x = self.widget.winfo_rootx() + self.widget.winfo_width() + 10
            y = self.widget.winfo_rooty() - 6
        except tk.TclError:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except tk.TclError:
            pass
        tip.configure(bg="#1a1a1a")
        tk.Label(tip, text=self.text, justify="left", wraplength=260,
                 bg="#1a1a1a", fg="#e8e8e8", font=(UI_FONT, 10),
                 padx=10, pady=8, relief="solid", borderwidth=1).pack()
        tip.geometry(f"+{x}+{y}")
        self._tip = tip

    def _hide(self, _e=None) -> None:
        self._cancel()
        if self._tip is not None:
            try:
                self._tip.destroy()
            except tk.TclError:
                pass
            self._tip = None


@dataclass
class RunSettings:
    """Everything the typing worker needs. Swapped whole on resume, never mutated."""
    error_rate: float
    min_speed: float
    max_speed: float
    correction_modes: list[str]
    think_p: float
    sent_wait: float
    para_wait: float
    punct_wait: float
    finish_secs: float = 0.0    # 0 = no finish-by target
    breaks: bool = False
    rethinks: bool = False


class TypingController:
    """Thread-safe typing state shared between UI and worker thread."""

    def __init__(self) -> None:
        self.settings: RunSettings | None = None
        self.start_index = 0      # where this run began (continue-from-cursor)
        self.note = ""            # countdown / break message that beats the progress line
        self.pace_note = ""       # finish-by status from the worker
        self.result: dict = {}    # live run counters (typos, rethinks, breaks)
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self.lock = threading.Lock()
        self.current_index = 0
        self.current_text = ""
        self.typing_thread = None
        self.is_typing = False
        self.generation = 0
        self.run_started_at = 0.0
        self.paused_total = 0.0
        self.pause_began = None
        # Read by the worker thread instead of Tk variables (Tk isn't thread-safe).
        self.focus_guard = threading.Event()
        self.own_token = 0

    def active_seconds(self) -> float:
        base = time.time() - self.run_started_at - self.paused_total
        if self.pause_began is not None:
            base -= time.time() - self.pause_began
        return max(0.0, base)


if ctk is not None:
    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")


class TyperApp(ctk.CTk if ctk is not None else tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Typer")
        height = max(700, min(990, self.winfo_screenheight() - 80))
        self.geometry(f"690x{height}")
        self.minsize(560, 700)
        self.controller = TypingController()
        self._poll_after_id = None
        self.think_p = PROFILES["Natural"]["think_p"]
        # Background threads never touch Tk directly; they queue calls here
        # and the Tk thread runs them (see _ui_call / _pump_ui_queue).
        self._ui_queue: queue.Queue = queue.Queue()
        self._hotkeys = GlobalHotkeys({
            HOTKEY_START_PAUSE: lambda: self._ui_call(self._hotkey_start_pause),
            HOTKEY_STOP: lambda: self._ui_call(self.stop_typing),
        })

        if ctk is None:
            messagebox.showerror(
                "Missing dependency",
                "customtkinter is not installed.\n\nRun:\n    pip install customtkinter",
            )
        if pyautogui is None:
            messagebox.showerror(
                "Missing dependency",
                "pyautogui is not installed.\n\nRun:\n    pip install pyautogui",
            )

        self._build_ui()
        self._restore_settings(load_settings() or load_settings(LEGACY_SETTINGS_PATH))
        self._set_status("Paste text, press Start, then click the target window.")
        self._register_hotkeys()
        self._update_counts()
        self._update_hints()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._pump_ui_queue()
        problem = permission_problem()
        if problem:
            self.after(400, lambda: messagebox.showwarning("Permission needed", problem))

    # ---------------------------------------------------- thread plumbing
    def _ui_call(self, fn: Callable, *args, **kwargs) -> None:
        """Run fn on the Tk thread. Safe to call from any thread."""
        self._ui_queue.put((fn, args, kwargs))

    def _pump_ui_queue(self) -> None:
        while True:
            try:
                fn, args, kwargs = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args, **kwargs)
            except Exception as exc:  # keep the pump alive
                self.status_label.configure(text=f"Internal error: {exc}")
        self.after(30, self._pump_ui_queue)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        """Layout from the Typer Figma file: tabs on top, editor, status, actions."""
        def font(size: int, weight: str = "normal"):
            return ctk.CTkFont(size=size, weight=weight)

        self.configure(fg_color=C["bg"])

        # ---------------------------------------------------------- header
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=24, pady=(18, 10))
        self.logo = tk.Canvas(header, width=34, height=34, bg=C["bg"],
                              highlightthickness=0, bd=0)
        self.logo.pack(side="left")
        titles = ctk.CTkFrame(header, fg_color="transparent")
        titles.pack(side="left", padx=12)
        ctk.CTkLabel(titles, text="Typer", font=font(22, "bold"),
                     text_color=C["text"], height=26).pack(anchor="w")
        ctk.CTkLabel(titles, text="Human-like auto typer", font=font(12),
                     text_color=C["faint"], height=16).pack(anchor="w")
        dots = ctk.CTkFrame(header, fg_color="transparent")
        dots.pack(side="right")
        self.accent_minis = {}
        for name, main, hover in ACCENT_CHOICES:
            dot = ctk.CTkButton(dots, text="", width=18, height=18, corner_radius=9,
                                fg_color=main, hover_color=hover, border_width=2,
                                border_color=C["bg"], cursor="hand2",
                                command=lambda n=name: self._set_accent(n))
            dot.pack(side="left", padx=3)
            Tooltip(dot, f"{name} accent", delay_ms=100)
            self.accent_minis[name] = dot

        # ------------------------------------------------------------ tabs
        self.tab_seg = ctk.CTkSegmentedButton(
            self, values=TABS, command=self._show_tab, height=34, corner_radius=17,
            font=font(13, "bold"), fg_color=C["field"], text_color=C["text"],
            selected_color=C["surface2"], selected_hover_color=C["surface2"],
            unselected_color=C["field"], unselected_hover_color=C["surface"],
        )
        self.tab_seg.pack(fill="x", padx=24)
        self.settings_card = ctk.CTkFrame(self, corner_radius=14, border_width=1,
                                          fg_color=C["surface"], border_color=C["border"])
        self.settings_card.pack(fill="x", padx=24, pady=(10, 0))
        self.tabs = {name: ctk.CTkFrame(self.settings_card, fg_color="transparent")
                     for name in TABS}

        # --------------------------------------------------- small builders
        def info_bubble(parent):
            q = ctk.CTkButton(parent, text="?", width=18, height=18, corner_radius=9,
                              font=font(10, "bold"), fg_color=C["surface2"],
                              hover_color=C["border"], text_color=C["faint"],
                              cursor="hand2")
            q.pack(side="left", padx=(6, 0))
            return q

        def field(parent, col, label, tip, default="", hint=""):
            box = ctk.CTkFrame(parent, fg_color="transparent")
            box.grid(row=0, column=col, sticky="ew", padx=6)
            top = ctk.CTkFrame(box, fg_color="transparent")
            top.pack(fill="x")
            ctk.CTkLabel(top, text=label, font=font(12), text_color=C["muted"],
                         height=18).pack(side="left")
            Tooltip(info_bubble(top), tip)
            entry = ctk.CTkEntry(box, height=34, corner_radius=9, font=font(14),
                                 fg_color=C["field"], border_color=C["border"],
                                 border_width=1, text_color=C["text"])
            entry.pack(fill="x", pady=(5, 2))
            entry.insert(0, default)
            hint_lbl = ctk.CTkLabel(box, text=hint, font=font(11), height=14,
                                    text_color=C["faint"], anchor="w")
            hint_lbl.pack(fill="x")
            return entry, hint_lbl

        def section(parent, text, tip=None):
            frm = ctk.CTkFrame(parent, fg_color="transparent")
            frm.pack(fill="x", padx=6, pady=(12, 6))
            ctk.CTkLabel(frm, text=text, font=font(12), text_color=C["muted"],
                         height=18).pack(side="left")
            if tip:
                Tooltip(info_bubble(frm), tip)

        def chips(parent, labels, command):
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", padx=2)
            row.grid_columnconfigure(tuple(range(len(labels))), weight=1, uniform="chip")
            out = {}
            for i, label in enumerate(labels):
                chip = ctk.CTkButton(row, text=label, height=34, corner_radius=17,
                                     font=font(13), border_width=1, cursor="hand2",
                                     command=lambda l=label: command(l))
                chip.grid(row=0, column=i, sticky="ew", padx=4)
                out[label] = chip
            return out

        def segmented(parent, values, command=None):
            seg = ctk.CTkSegmentedButton(
                parent, values=values, command=command, height=34, corner_radius=17,
                font=font(13), fg_color=C["field"], text_color=C["text"],
                selected_color=ACCENT["main"], selected_hover_color=ACCENT["hover"],
                unselected_color=C["field"], unselected_hover_color=C["surface2"],
            )
            seg.pack(fill="x", padx=6)
            return seg

        def note(parent, text):
            lbl = ctk.CTkLabel(parent, text=text, font=font(11), text_color=C["faint"],
                               justify="left", anchor="w", wraplength=600)
            lbl.pack(fill="x", padx=6, pady=(8, 0))
            return lbl

        def grid_row(parent, cols):
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", pady=(4, 0))
            row.grid_columnconfigure(tuple(range(cols)), weight=1, uniform="f")
            return row

        # ------------------------------------------------------ Typing tab
        tab = self.tabs["Typing"]
        row = grid_row(tab, 3)
        self.error_entry, self.typos_hint_label = field(
            row, 0, "Typos  (% of chars)",
            "How often a keystroke goes wrong: rolled per letter/number. A typo hits a "
            "neighboring key, swaps a pair, doubles a key or skips one, then gets fixed "
            "using one of your armed Fix-typos timings.\n\n2% is about one typo every "
            "10 words. 0 = perfect typing.", "2")
        self.wpm_entry, self.speed_hint_label = field(
            row, 1, "Speed  (WPM)",
            "Target speed in words per minute (5 characters = 1 word). Each keystroke "
            "varies with finger movement and punctuation adds pauses, so the measured "
            "speed lands close to this number.", "120")
        self.countdown_entry, _ = field(
            row, 2, "Countdown  (sec)",
            "Seconds after Start to click into the target window before typing begins. "
            "F7 cancels mid-countdown.", "1", "time to click the target")
        section(tab, "Fix typos",
                "When typos get repaired. Arm any combo: each typo randomly uses one "
                "armed timing:\n\n• Instant: wrong key, immediate backspace.\n• End of "
                "Word / Sentence / Paragraph: keeps typing, jumps back with arrow keys, "
                "fixes just that character, jumps forward again.\n\nDelayed fixes rely "
                "on arrow keys behaving normally. Apps with auto-complete or "
                "auto-closing brackets can confuse them; use Instant there.")
        self.fix_selected = {label: label in PROFILES["Natural"]["modes"]
                             for label, _m in FIX_LABELS}
        self.fix_chips = chips(tab, [l for l, _m in FIX_LABELS], self._toggle_fix)
        section(tab, "Style",
                "One-click personas that fill in speed, typo rate, fix timings, pauses "
                "and how often it stops to 'think'.")
        self.style_seg = segmented(tab, list(PROFILES), self._apply_profile)
        self.style_seg.set("Natural")

        # ---------------------------------------------------- Humanize tab
        tab = self.tabs["Humanize"]
        row = grid_row(tab, 4)
        self.finish_entry, self.finish_hint_label = field(
            row, 0, "Finish in (min)",
            "Optional. Enter minutes (e.g. 25) and Typer paces itself to finish the "
            "text in that much typing time, waits, typo fixes and breaks included. It "
            "overrides Speed. Time you spend paused doesn't count.\n\nLeave empty to "
            "type at the Speed setting.")
        self.finish_entry.configure(placeholder_text="off")
        self.punct_entry, _ = field(row, 1, "Wait: punct.",
                                    "Extra pause (seconds) after , ; : — scaled randomly "
                                    "each time.", "1", "after , ; :")
        self.sent_entry, _ = field(row, 2, "Wait: sentence",
                                   "Extra pause (seconds) after . ! ? so sentences "
                                   "breathe instead of ticking evenly.", "1", "after . ! ?")
        self.para_entry, _ = field(row, 3, "Wait: paragraph",
                                   "Extra pause (seconds) after a new line. Lists and "
                                   "indented lines earn a little more.", "3", "after a new line")
        section(tab, "Human extras")
        extras = ctk.CTkFrame(tab, fg_color="transparent")
        extras.pack(fill="x", padx=6)
        self.breaks_var = ctk.BooleanVar(value=False)
        self.breaks_switch = ctk.CTkSwitch(extras, text="Take breaks",
                                           variable=self.breaks_var, font=font(13),
                                           progress_color=ACCENT["main"])
        self.breaks_switch.pack(side="left", padx=(0, 24))
        self.rethink_var = ctk.BooleanVar(value=False)
        self.rethink_switch = ctk.CTkSwitch(extras, text="Rethink words",
                                            variable=self.rethink_var, font=font(13),
                                            progress_color=ACCENT["main"])
        self.rethink_switch.pack(side="left")
        note(tab, "Breaks: 10–60 s every 3–8 min, at a sentence end. Rethinks: now and "
                  "then deletes the last word or two and retypes them, so a document's "
                  "edit history looks like real writing.")

        # ------------------------------------------------- AI touch-up tab
        tab = self.tabs["AI touch-up"]
        self.engine_row = ctk.CTkFrame(tab, fg_color=mix(ACCENT["main"], C["surface"], 0.82),
                                       corner_radius=10)
        self.engine_row.pack(fill="x", padx=6, pady=(4, 0))
        self.engine_dot = ctk.CTkLabel(self.engine_row, text="●", font=font(12),
                                       text_color=C["faint"], width=14)
        self.engine_dot.pack(side="left", padx=(12, 6), pady=6)
        self.engine_label = ctk.CTkLabel(self.engine_row, text="Checking for local AI…",
                                         font=font(12), text_color=C["text"], anchor="w")
        self.engine_label.pack(side="left", fill="x", expand=True)
        self.engine_button = ctk.CTkButton(self.engine_row, text="Check again", width=110,
                                           height=26, corner_radius=13, font=font(12),
                                           fg_color=C["surface2"], hover_color=C["border"],
                                           text_color=C["text"], command=self._ai_action)
        self.engine_button.pack(side="right", padx=8, pady=6)
        section(tab, "Change the text before typing",
                "• Reword some words: a small AI model on this computer swaps some words "
                "for synonyms (needs the free Ollama app; nothing leaves your machine).\n"
                "• Spelling slips: plants realistic misspellings (recieve, definately…).\n"
                "• Grammar slips: its/it's, their/there, could of, a missing comma…\n\n"
                "Unlike keystroke typos, these stay in the typed text.")
        self.ai_selected = {"Reword some words": True, "Spelling slips": True,
                            "Grammar slips": False}
        self.ai_chips = chips(tab, list(self.ai_selected), self._toggle_ai_option)
        section(tab, "Strength")
        self.strength_seg = segmented(tab, list(STRENGTHS))
        self.strength_seg.set("Light")
        apply_row = ctk.CTkFrame(tab, fg_color="transparent")
        apply_row.pack(fill="x", padx=6, pady=(12, 0))
        self.touch_button = ctk.CTkButton(
            apply_row, text="✦  Touch up text", height=40, corner_radius=20,
            font=font(14, "bold"), fg_color=ACCENT["main"], hover_color=ACCENT["hover"],
            text_color="white", command=self._touch_up)
        self.touch_button.pack(side="left", fill="x", expand=True)
        self.undo_button = ctk.CTkButton(
            apply_row, text="Undo", width=96, height=40, corner_radius=20, font=font(14),
            fg_color=C["surface2"], hover_color=C["border"], text_color=C["text"],
            state="disabled", command=self._undo_touch_up)
        self.undo_button.pack(side="left", padx=(10, 0))
        note(tab, "Changed words light up in the editor. Spelling and grammar slips work "
                  "without AI; rewording needs the optional local model.")
        self._undo_stack: list[str] = []
        self._refresh_fix_chips()

        # ----------------------------------------------------- editor card
        editor = ctk.CTkFrame(self, corner_radius=14, border_width=1,
                              fg_color=C["surface"], border_color=C["border"])
        toolbar = ctk.CTkFrame(editor, fg_color="transparent")
        toolbar.pack(fill="x", padx=12, pady=(10, 2))
        ghost = dict(height=28, corner_radius=14, font=font(12), fg_color=C["surface"],
                     border_width=1, border_color=C["border"], text_color=C["muted"],
                     hover_color=C["surface2"], cursor="hand2")
        self.from_cursor_button = ctk.CTkButton(toolbar, text="▶  From cursor", width=118,
                                                command=self._start_from_cursor, **ghost)
        self.from_cursor_button.pack(side="left")
        Tooltip(self.from_cursor_button,
                "Start typing from where the text cursor is, instead of from the top. "
                "After Stop, the cursor sits right where typing stopped, so this "
                "carries on seamlessly. Shortcut: Ctrl+Shift+Enter.")
        self.counts_label = ctk.CTkLabel(toolbar, text="", font=font(12),
                                         text_color=C["faint"])
        self.counts_label.pack(side="left", padx=12)
        self.paste_button = ctk.CTkButton(toolbar, text="Paste", width=74,
                                          command=self._paste_clipboard, **ghost)
        self.paste_button.pack(side="right", padx=(6, 0))
        self.clear_button = ctk.CTkButton(toolbar, text="Clear", width=74,
                                          command=self._clear_text, **ghost)
        self.clear_button.pack(side="right")
        self.text_input = ctk.CTkTextbox(
            editor, wrap="word", corner_radius=0, border_width=0, fg_color=C["surface"],
            text_color=C["text"], font=ctk.CTkFont(family=MONO_FONT, size=13),
            scrollbar_button_color=C["border"], height=120, undo=True)
        self.text_input.pack(fill="both", expand=True, padx=8, pady=(0, 10))
        self.text_input.insert("1.0", DEFAULT_SAMPLE)
        self.text_input.bind("<KeyRelease>", lambda _e: self._update_counts())
        self._config_text_tags()

        # ----------------------------------------------------- status card
        status = ctk.CTkFrame(self, corner_radius=14, border_width=1,
                              fg_color=C["surface"], border_color=C["border"])
        self.progress = ctk.CTkProgressBar(status, height=8, corner_radius=4,
                                           fg_color=C["surface2"],
                                           progress_color=ACCENT["main"])
        self.progress.pack(fill="x", padx=14, pady=(14, 8))
        self.progress.set(0)
        self._shown_progress = 0.0
        line = ctk.CTkFrame(status, fg_color="transparent")
        line.pack(fill="x", padx=12, pady=(0, 10))
        self.status_dot = ctk.CTkLabel(line, text="●", font=font(12), width=12,
                                       text_color=C["faint"])
        self.status_dot.pack(side="left", padx=(2, 6))
        self.stat_labels = {}
        for key, caption in (("typos", "TYPOS"), ("left", "LEFT"), ("wpm", "WPM")):
            box = ctk.CTkFrame(line, fg_color=C["surface2"], corner_radius=10)
            box.pack(side="right", padx=(6, 0))
            val = ctk.CTkLabel(box, text="—", font=font(15, "bold"),
                               text_color=C["text"], height=18, width=46)
            val.pack(padx=10, pady=(6, 0))
            ctk.CTkLabel(box, text=caption, font=font(9), text_color=C["faint"],
                         height=12).pack(padx=10, pady=(0, 6))
            self.stat_labels[key] = val
        self.status_label = ctk.CTkLabel(line, text="", font=font(12), anchor="w",
                                         justify="left", text_color=C["muted"],
                                         wraplength=380)
        self.status_label.pack(side="left", fill="x", expand=True)

        # ---------------------------------------------------------- actions
        actions = ctk.CTkFrame(self, fg_color="transparent")
        big = dict(height=46, corner_radius=23, font=font(14, "bold"))
        self.start_button = ctk.CTkButton(
            actions, text="▶  Start   F6", command=self.start_typing,
            fg_color=ACCENT["main"], hover_color=ACCENT["hover"], text_color="white",
            border_width=2, border_color=ACCENT["main"], **big)
        self.start_button.pack(side="left", fill="x", expand=True)
        Tooltip(self.start_button,
                f"Global hotkeys work from any app: {HOTKEY_HINT} start/pause "
                "and stop. Inside this window: Ctrl+Enter starts, Esc stops. "
                "Emergency stop: flick the mouse into a screen corner.")
        self.pause_button = ctk.CTkButton(
            actions, text="Pause  (F6)", command=self.toggle_pause, width=130,
            fg_color=C["surface2"], hover_color=C["border"], text_color=C["text"],
            state="disabled", **big)
        self.pause_button.pack(side="left", padx=(10, 0))
        self.stop_button = ctk.CTkButton(
            actions, text="Stop  (F7)", command=self.stop_typing, width=116,
            fg_color=C["surface2"], hover_color=C["danger_soft"], text_color=C["danger"],
            state="disabled", **big)
        self.stop_button.pack(side="left", padx=(10, 0))

        # ----------------------------------------------------------- footer
        footer = ctk.CTkFrame(self, fg_color="transparent")
        self.topmost_var = ctk.BooleanVar(value=False)
        self.topmost_switch = ctk.CTkSwitch(
            footer, text="Always on top", variable=self.topmost_var,
            command=self._apply_topmost, progress_color=ACCENT["main"], font=font(12))
        self.topmost_switch.pack(side="left", padx=12)
        self.focus_guard_var = ctk.BooleanVar(value=HAS_FOCUS_GUARD)
        self._sync_focus_guard()
        self.focus_guard_switch = ctk.CTkSwitch(
            footer, text="Pause if focus leaves target", variable=self.focus_guard_var,
            command=self._sync_focus_guard, font=font(12), progress_color=ACCENT["main"],
            state="normal" if HAS_FOCUS_GUARD else "disabled")
        self.focus_guard_switch.pack(side="left", padx=12)
        Tooltip(self.focus_guard_switch,
                "Safety net: if another window steals focus mid-run (a popup, a stray "
                "click), typing auto-pauses instead of spraying keystrokes into the "
                "wrong place. Click the target and press F6 to resume.")

        # Events
        for entry in (self.error_entry, self.wpm_entry, self.finish_entry):
            entry.bind("<KeyRelease>", lambda _e: self._update_hints())
        self.error_entry.bind("<FocusOut>", lambda _e: self._clamp_hints())
        self.wpm_entry.bind("<FocusOut>", lambda _e: self._clamp_hints())
        self.bind("<Control-Return>", lambda _e: self.start_typing())
        self.bind("<Control-Shift-Return>", lambda _e: self._start_from_cursor())
        if IS_MAC:
            self.bind("<Command-Return>", lambda _e: self.start_typing())
            self.bind("<Command-Shift-Return>", lambda _e: self._start_from_cursor())
        self.bind("<Escape>", lambda _e: self.stop_typing())

        # Bottom-up packing: on short screens the editor shrinks, not Start.
        footer.pack(side="bottom", pady=(8, 14))
        actions.pack(side="bottom", fill="x", padx=24, pady=(10, 0))
        status.pack(side="bottom", fill="x", padx=24, pady=(10, 0))
        editor.pack(fill="both", expand=True, padx=24, pady=(10, 0))

        self._draw_logo()
        self._paint_accent_minis()
        self._show_tab("Typing")
        self._pulse()

    # ------------------------------------------------------- look & effects
    def _draw_logo(self) -> None:
        """Gradient disc (accent → blue), drawn line by line on a Canvas."""
        cv, r = self.logo, 17
        cv.delete("all")
        for x in range(34):
            half = max(0.0, r * r - (x - r + 0.5) ** 2) ** 0.5
            if half:
                cv.create_line(x, r - half, x, r + half,
                               fill=mix(ACCENT["main"], "#388bfd", x / 33))
        cv.create_text(r, r, text="T", fill="white", font=(UI_FONT, 15, "bold"))

    def _paint_accent_minis(self) -> None:
        for name, dot in self.accent_minis.items():
            dot.configure(border_color=C["text"] if name == ACCENT["name"] else C["bg"])

    def _config_text_tags(self) -> None:
        tb = self.text_input
        tb.tag_config("done", foreground=ACCENT["main"])
        tb.tag_config("fresh", foreground=mix(ACCENT["hover"], "#ffffff", 0.45))
        tb.tag_config("changed", background=mix(ACCENT["main"], C["surface"], 0.6))

    def _show_tab(self, name: str) -> None:
        for tab_name, frame in self.tabs.items():
            if tab_name == name:
                frame.pack(fill="x", padx=10, pady=(4, 14))
            else:
                frame.pack_forget()
        self.tab_seg.set(name)
        # Brief accent flash on the card border as the panel swaps.
        self.settings_card.configure(border_color=ACCENT["main"])
        self.after(220, lambda: self.settings_card.configure(border_color=C["border"]))
        if name == "AI touch-up":
            self._ai_refresh()

    def _pulse(self) -> None:
        """Heartbeat effects: status dot while typing, Start glow in countdown."""
        c = self.controller
        self._pulse_on = not getattr(self, "_pulse_on", False)
        if c.is_typing and c.pause_event.is_set():
            dot = "#d29922"                                   # amber: paused
        elif c.is_typing:
            dot = ACCENT["hover"] if self._pulse_on else mix(ACCENT["main"], C["surface"], 0.5)
        else:
            dot = getattr(self, "_idle_dot", C["faint"])
        self.status_dot.configure(text_color=dot)
        counting = c.is_typing and c.note.startswith("Starting")
        self.start_button.configure(
            border_color=(ACCENT["hover"] if counting and self._pulse_on else ACCENT["main"]),
            fg_color=(ACCENT["hover"] if counting and self._pulse_on else ACCENT["main"]))
        self.after(450, self._pulse)

    def _fade_changed(self, step: int = 0) -> None:
        """Fade the touch-up highlight back into the editor background."""
        steps = 12
        if step >= steps:
            self.text_input.tag_remove("changed", "1.0", "end")
            self.text_input.tag_config("changed",
                                       background=mix(ACCENT["main"], C["surface"], 0.6))
            return
        self.text_input.tag_config(
            "changed", background=mix(ACCENT["main"], C["surface"], 0.6 + 0.4 * step / steps))
        self.after(90, lambda: self._fade_changed(step + 1))

    # --------------------------------------------------------- AI touch-up
    def _toggle_ai_option(self, label: str) -> None:
        self.ai_selected[label] = not self.ai_selected[label]
        self._refresh_fix_chips()

    def _ai_refresh(self) -> None:
        """Check Ollama in the background and update the engine row."""
        if getattr(self, "_ai_busy", False):
            return
        def work():
            state = ai_status()
            self._ui_call(self._ai_show_state, state)
        threading.Thread(target=work, name="ai-status", daemon=True).start()

    def _ai_show_state(self, state: str, detail: str = "") -> None:
        self._ai_state = state
        texts = {
            "ready": (f"Local AI ready · {AI_MODEL} · runs offline", ACCENT["hover"], "Check again"),
            "no-model": (f"Ollama found · model {AI_MODEL} not downloaded ({AI_MODEL_SIZE})",
                         "#d29922", "Download"),
            "off": ("Local AI is off · install the free Ollama app to enable rewording",
                    C["faint"], "Get Ollama"),
            "busy": (detail or "Working…", "#d29922", "Please wait"),
        }
        text, color, button = texts[state]
        self.engine_label.configure(text=text)
        self.engine_dot.configure(text_color=color)
        self.engine_button.configure(text=button,
                                     state="disabled" if state == "busy" else "normal")

    def _ai_action(self) -> None:
        state = getattr(self, "_ai_state", "off")
        if state == "off":
            import webbrowser
            webbrowser.open("https://ollama.com/download")
            self._set_status("Install Ollama, open it, then press Check again.")
            self.engine_button.configure(text="Check again")
            self._ai_state = "recheck"
        elif state == "no-model":
            if not messagebox.askyesno(
                    "Download AI model",
                    f"Download {AI_MODEL} ({AI_MODEL_SIZE}) through Ollama?\n\n"
                    "It's a one-time download and runs fully offline afterwards."):
                return
            self._ai_busy = True
            self._ai_show_state("busy", "Downloading model…")

            def work():
                try:
                    ai_pull(lambda msg: self._ui_call(self._ai_show_state, "busy",
                                                      f"Downloading {AI_MODEL}: {msg}"))
                    state, err = ai_status(), None
                except Exception as exc:
                    state, err = ai_status(), exc
                self._ai_busy = False
                self._ui_call(self._ai_show_state, state)
                if err:
                    self._set_status(f"Model download failed: {err}")
            threading.Thread(target=work, name="ai-pull", daemon=True).start()
        else:
            self._ai_refresh()

    def _touch_up(self) -> None:
        if self.controller.is_typing or getattr(self, "_ai_busy", False):
            return
        opts = self.ai_selected
        if not any(opts.values()):
            self._set_status("Pick at least one touch-up option.")
            return
        original = self.text_input.get("1.0", "end-1c")
        if not original.strip():
            self._set_status("Nothing to touch up: the editor is empty.")
            return
        strength = STRENGTHS.get(self.strength_seg.get(), 0.35)
        reword = opts["Reword some words"]
        if reword and getattr(self, "_ai_state", "") != "ready":
            reword = False
            if not (opts["Spelling slips"] or opts["Grammar slips"]):
                messagebox.showinfo("Local AI needed",
                                    "Rewording needs the local AI model. Use the button "
                                    "in the AI touch-up tab to set it up.")
                return
        self._ai_busy = True
        self.touch_button.configure(state="disabled", text="✦  Working…")

        def work():
            text, note = original, ""
            try:
                if reword:
                    self._ui_call(self._ai_show_state, "busy", "Rewording with local AI…")
                    text, n = ai_reword(text, strength)
                    note = f"reworded {n} paragraph{'s' if n != 1 else ''}"
                text = add_slips(text, opts["Spelling slips"], opts["Grammar slips"],
                                 strength)
                err = None
            except Exception as exc:
                err = exc
            self._ai_busy = False
            self._ui_call(self._apply_touch_up, original, text, note, err, reword)
        threading.Thread(target=work, name="touch-up", daemon=True).start()

    def _apply_touch_up(self, original: str, text: str, note: str,
                        err: Exception | None, reworded: bool) -> None:
        self.touch_button.configure(state="normal", text="✦  Touch up text")
        if reworded:
            self._ai_refresh()
        if err is not None:
            self._set_status(f"Touch-up failed: {err}")
            return
        if self.text_input.get("1.0", "end-1c") != original:
            self._set_status("The text changed while touching up — try again.")
            return
        spans = changed_spans(original, text)
        if not spans:
            self._set_status("Touch-up found nothing to change. Try a stronger setting.")
            return
        self._undo_stack.append(original)
        self.undo_button.configure(state="normal")
        self.text_input.delete("1.0", "end")
        self.text_input.insert("1.0", text)
        for start, end in spans:
            self.text_input.tag_add("changed", f"1.0+{start}c", f"1.0+{end}c")
        self.after(1800, self._fade_changed)
        self._update_counts()
        bits = [b for b in (note, f"{len(spans)} change{'s' if len(spans) != 1 else ''}") if b]
        self._set_status("Touched up: " + ", ".join(bits) + ". Undo restores the original.")

    def _undo_touch_up(self) -> None:
        if not self._undo_stack or self.controller.is_typing:
            return
        self.text_input.delete("1.0", "end")
        self.text_input.insert("1.0", self._undo_stack.pop())
        self.undo_button.configure(state="normal" if self._undo_stack else "disabled")
        self._update_counts()
        self._set_status("Touch-up undone.")

    def _sync_focus_guard(self) -> None:
        if self.focus_guard_var.get():
            self.controller.focus_guard.set()
        else:
            self.controller.focus_guard.clear()

    def _apply_topmost(self) -> None:
        self.attributes("-topmost", bool(self.topmost_var.get()))

    def _set_accent(self, name: str) -> None:
        for n, main, hover in ACCENT_CHOICES:
            if n == name:
                ACCENT.update({"name": n, "main": main, "hover": hover})
                break
        self._paint_accent_minis()
        self._draw_logo()
        for btn in (self.start_button, self.touch_button):
            btn.configure(fg_color=ACCENT["main"], hover_color=ACCENT["hover"])
        self.start_button.configure(border_color=ACCENT["main"])
        self.progress.configure(progress_color=ACCENT["main"])
        for seg in (self.style_seg, self.strength_seg):
            seg.configure(selected_color=ACCENT["main"], selected_hover_color=ACCENT["hover"])
        for switch in (self.topmost_switch, self.focus_guard_switch,
                       self.breaks_switch, self.rethink_switch):
            switch.configure(progress_color=ACCENT["main"])
        self.engine_row.configure(fg_color=mix(ACCENT["main"], C["surface"], 0.82))
        self._refresh_fix_chips()
        self._config_text_tags()
        if getattr(self, "_ai_state", None) in ("ready", "no-model", "off"):
            self._ai_show_state(self._ai_state)
        self._set_status(f"Accent: {ACCENT['name']}.")

    def _paste_clipboard(self) -> None:
        """Paste clipboard: replace sample text, else insert at cursor."""
        try:
            clip = self.clipboard_get()
        except tk.TclError:
            self._set_status("Clipboard is empty.")
            return
        if not clip:
            self._set_status("Clipboard is empty.")
            return
        current = self.text_input.get("1.0", "end-1c")
        if current.strip() == DEFAULT_SAMPLE.strip():
            self.text_input.delete("1.0", "end")
            self.text_input.insert("1.0", clip)
        else:
            self.text_input.insert("insert", clip)
        self._update_counts()
        self._set_status(f"Pasted {len(clip)} chars from clipboard.")

    def _clear_text(self) -> None:
        self.text_input.delete("1.0", "end")
        self._update_counts()
        self._set_status("Cleared. Paste some text to type.")

    def _auto_pause_ui(self, msg: str) -> None:
        self.pause_button.configure(text="Resume  (F6)")
        self._toggle_ui_state(True, paused=True)
        self._set_status(msg)

    def _get_text_stats(self, text: str) -> tuple[int, int]:
        return len(text), len(text.split())

    def _update_counts(self) -> None:
        try:
            text = self.text_input.get("1.0", "end-1c")
        except Exception:
            return
        n_chars, n_words = self._get_text_stats(text)
        self.counts_label.configure(text=f"{n_chars} chars  ·  {n_words} words")
        self._update_speed_hint()  # finish-by pace depends on text length

    def _paint_progress(self, follow: bool) -> None:
        """Dim typed chars; optionally move the cursor + scroll to it.

        Cursor-following only while actively typing (never while paused,
        so it can't yank the caret away mid-edit).
        """
        c = self.controller
        try:
            tb = self.text_input
            with c.lock:
                idx = min(c.current_index, len(c.current_text))
            tb.tag_remove("done", "1.0", "end")
            tb.tag_remove("fresh", "1.0", "end")
            if idx > 0:
                tb.tag_add("done", "1.0", f"1.0+{idx}c")
                # The last few typed characters glow brighter, like a cursor trail.
                tb.tag_add("fresh", f"1.0+{max(0, idx - 4)}c", f"1.0+{idx}c")
            if follow and idx > 0:
                tb.mark_set("insert", f"1.0+{idx}c")
                tb.see("insert")
        except Exception:
            return

    def _clear_paint(self) -> None:
        try:
            self.text_input.tag_remove("done", "1.0", "end")
            self.text_input.tag_remove("fresh", "1.0", "end")
        except Exception:
            return

    def _update_hints(self) -> None:
        self._update_speed_hint()
        self._update_typos_hint()

    def _update_typos_hint(self) -> None:
        """Plain-English readout of the typo rate, live as you type."""
        try:
            pct = float(self.error_entry.get())
            r = pct / 100.0
            if r <= 0:
                text = "perfect typing, no typos"
            else:
                # Chance a 5-letter word contains at least one typo
                p_word = 1.0 - (1.0 - r) ** 5
                n = 1.0 / p_word
                text = ("a typo almost every word" if n < 1.5
                        else f"about 1 typo every {n:.0f} words")
            self.typos_hint_label.configure(text=text)
        except (ValueError, AttributeError):
            return

    def _finish_minutes(self) -> float | None:
        """The Finish-in field as minutes, or None when empty/invalid."""
        try:
            minutes = float(self.finish_entry.get())
        except (ValueError, AttributeError, tk.TclError):
            return None
        return minutes if minutes > 0 else None

    def _update_speed_hint(self) -> None:
        try:
            minutes = self._finish_minutes()
            if minutes:
                n = len(self.text_input.get("1.0", "end-1c"))
                wpm = n / 5.0 / minutes
                warn = " — too fast!" if wpm > 200 else ""
                self.finish_hint_label.configure(text=f"pace ≈ {wpm:.0f} WPM{warn}")
                self.speed_hint_label.configure(text="set by Finish in (Humanize tab)")
                return
            self.finish_hint_label.configure(text="")
            wpm = float(self.wpm_entry.get())
            error_rate = float(self.error_entry.get()) / 100.0
            lo, hi = wpm_to_delays(wpm, error_rate)
            avg_ms = (lo + hi) / 2.0 * 1000
            self.speed_hint_label.configure(
                text=f"~{avg_ms:.0f} ms per key")
        except (ValueError, IndexError, AttributeError):
            return

    @staticmethod
    def _clamp_entry(entry: ctk.CTkEntry, lo: float, hi: float) -> None:
        """Snap out-of-range numbers back into range (max included)."""
        try:
            val = float(entry.get())
        except (ValueError, tk.TclError):
            return
        clamped = min(max(val, lo), hi)
        if clamped != val:
            entry.delete(0, "end")
            entry.insert(0, str(int(clamped)) if clamped == int(clamped) else str(clamped))

    def _clamp_hints(self) -> None:
        self._clamp_entry(self.error_entry, 0, 20)
        self._clamp_entry(self.wpm_entry, 5, 250)
        self._update_hints()

    def _toggle_fix(self, label: str) -> None:
        self.fix_selected[label] = not self.fix_selected[label]
        self._refresh_fix_chips()

    def _refresh_fix_chips(self) -> None:
        """Paint every toggle chip (fix timings and AI options) on/off."""
        for chips, selected in ((self.fix_chips, self.fix_selected),
                                (getattr(self, "ai_chips", {}), getattr(self, "ai_selected", {}))):
            for label, chip in chips.items():
                if selected[label]:
                    chip.configure(fg_color=ACCENT["main"], hover_color=ACCENT["hover"],
                                   text_color="white", border_color=ACCENT["main"])
                else:
                    chip.configure(fg_color=C["field"], hover_color=C["surface2"],
                                   text_color=C["muted"], border_color=C["border"])

    def _apply_profile(self, name: str) -> None:
        """One click fills WPM + typos + fix timing + pause-proneness."""
        prof = PROFILES.get(name)
        if not prof:
            return
        for entry, val in ((self.wpm_entry, prof["wpm"]),
                           (self.error_entry, prof["typos"]),
                           (self.sent_entry, prof["sent"]),
                           (self.para_entry, prof["para"]),
                           (self.punct_entry, prof["punct"])):
            entry.delete(0, "end")
            entry.insert(0, val)
        for label, _mode in FIX_LABELS:
            self.fix_selected[label] = label in prof["modes"]
        self._refresh_fix_chips()
        self.think_p = float(prof["think_p"])
        self._update_hints()
        self._set_status(f"Style: {name} — {prof['wpm']} WPM, "
                         f"{prof['typos']}% typos, "
                         f"{' + '.join(m.lower() for m in prof['modes'])} fixes.")

    # ----------------------------------------------------- saved settings
    def _setting_entries(self) -> dict:
        return {"typos": self.error_entry, "wpm": self.wpm_entry,
                "countdown": self.countdown_entry, "sent": self.sent_entry,
                "para": self.para_entry, "punct": self.punct_entry,
                "finish": self.finish_entry}

    def _collect_settings(self) -> dict:
        data = {key: entry.get() for key, entry in self._setting_entries().items()}
        data.update(
            fixes=[label for label, on in self.fix_selected.items() if on],
            style=self.style_seg.get(), accent=ACCENT["name"],
            topmost=bool(self.topmost_var.get()),
            focus_guard=bool(self.focus_guard_var.get()),
            breaks=bool(self.breaks_var.get()),
            rethinks=bool(self.rethink_var.get()),
            tab=self.tab_seg.get(), strength=self.strength_seg.get(),
            ai_options=[label for label, on in self.ai_selected.items() if on],
        )
        return data

    def _restore_settings(self, data: dict) -> None:
        """Apply saved settings, skipping anything missing or malformed."""
        for key, entry in self._setting_entries().items():
            value = data.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                entry.delete(0, "end")
                if str(value):
                    entry.insert(0, str(value))
        fixes = data.get("fixes")
        if isinstance(fixes, list) and any(l in self.fix_selected for l in fixes):
            for label in self.fix_selected:
                self.fix_selected[label] = label in fixes
            self._refresh_fix_chips()
        if data.get("style") in PROFILES:
            self.style_seg.set(data["style"])
            self.think_p = float(PROFILES[data["style"]]["think_p"])
        if data.get("accent") in {n for n, _m, _h in ACCENT_CHOICES} \
                and data["accent"] != ACCENT["name"]:
            self._set_accent(data["accent"])
        for key, var in (("topmost", self.topmost_var), ("breaks", self.breaks_var),
                         ("rethinks", self.rethink_var),
                         ("focus_guard", self.focus_guard_var)):
            if isinstance(data.get(key), bool):
                var.set(data[key])
        if isinstance(data.get("ai_options"), list):
            for label in self.ai_selected:
                self.ai_selected[label] = label in data["ai_options"]
            self._refresh_fix_chips()
        if data.get("strength") in STRENGTHS:
            self.strength_seg.set(data["strength"])
        if data.get("tab") in TABS:
            self._show_tab(data["tab"])
        if not HAS_FOCUS_GUARD:
            self.focus_guard_var.set(False)
        self._apply_topmost()
        self._sync_focus_guard()

    def _set_status(self, msg: str) -> None:
        # Worker threads call this too, so always go through the UI queue.
        self._ui_call(self.status_label.configure, text=msg)

    # ------------------------------------------------------------ hotkeys
    def _register_hotkeys(self) -> None:
        if not self._hotkeys.start():
            self._set_status(f"Global hotkeys off: {self._hotkeys.error}. "
                             "Use the buttons, Ctrl+Enter or Esc.")

    def _hotkey_start_pause(self) -> None:
        if not self.controller.is_typing:
            self.start_typing()
        else:
            self.toggle_pause()

    # ------------------------------------------------------- run control
    def _parse_inputs(self, start_index: int = 0) -> tuple[str, int, RunSettings]:
        text = self.text_input.get("1.0", "end-1c")
        countdown = int(float(self.countdown_entry.get()))
        correction_modes = [mode for label, mode in FIX_LABELS
                            if self.fix_selected[label]]
        if not text[start_index:].strip():
            raise ValueError("empty")
        self._clamp_entry(self.error_entry, 0, 20)
        self._clamp_entry(self.wpm_entry, 5, 250)
        error_pct = float(self.error_entry.get())
        error_rate = error_pct / 100.0
        wpm = float(self.wpm_entry.get())
        sent_wait = float(self.sent_entry.get())
        para_wait = float(self.para_entry.get())
        punct_wait = float(self.punct_entry.get())
        if not (1 <= countdown <= 30):
            raise ValueError("Countdown must be 1-30s")
        if not correction_modes:
            raise ValueError("Arm at least one fix-typos chip")
        if not (0 <= sent_wait <= 5 and 0 <= para_wait <= 5
                and 0 <= punct_wait <= 5):
            raise ValueError("Waits must be between 0 and 5s")
        finish_secs = 0.0
        if self.finish_entry.get().strip():
            minutes = float(self.finish_entry.get())
            if not (0 < minutes <= 600):
                raise ValueError("Finish in must be between 0 and 600 minutes")
            finish_secs = minutes * 60.0
            # Starting estimate only; the pace controller corrects it live.
            wpm = min(300.0, max(5.0, (len(text) - start_index) / 5.0 / minutes))
        min_speed, max_speed = wpm_to_delays(wpm, error_rate)
        return text, countdown, RunSettings(
            error_rate=error_rate, min_speed=max(0.0, min_speed),
            max_speed=max_speed, correction_modes=correction_modes,
            think_p=self.think_p, sent_wait=sent_wait, para_wait=para_wait,
            punct_wait=punct_wait, finish_secs=finish_secs,
            breaks=bool(self.breaks_var.get()),
            rethinks=bool(self.rethink_var.get()),
        )

    def _parse_or_complain(self, start_index: int = 0):
        """_parse_inputs, showing a dialog and returning None on bad input."""
        try:
            return self._parse_inputs(start_index)
        except ValueError as exc:
            if str(exc) == "empty":
                messagebox.showwarning("Warning", "There's no text left to type!")
            else:
                messagebox.showerror("Error", f"Invalid input: {exc}")
            return None

    def _start_from_cursor(self) -> None:
        if self.controller.is_typing:
            return
        self.start_typing(len(self.text_input.get("1.0", "insert")))

    def start_typing(self, start_index: int = 0) -> None:
        if self.controller.is_typing:
            return
        if pyautogui is None:
            messagebox.showerror("Missing dependency", "pip install pyautogui first.")
            return
        parsed = self._parse_or_complain(start_index)
        if parsed is None:
            return
        text, countdown, settings = parsed
        save_settings(self._collect_settings())

        problem = permission_problem()
        if problem:
            messagebox.showwarning("Permission needed", problem)
            return

        c = self.controller
        c.stop_event.clear()
        c.pause_event.clear()
        self._sync_focus_guard()
        c.own_token = own_token(self)
        with c.lock:
            c.current_text = text
            c.current_index = c.start_index = start_index
            c.settings = settings
            c.note = c.pace_note = ""
            c.run_started_at = time.time()
            c.paused_total = 0.0
            c.pause_began = None
        c.is_typing = True
        self._toggle_ui_state(False)
        self._shown_progress = start_index / len(text)
        self.progress.set(self._shown_progress)
        for label in self.stat_labels.values():
            label.configure(text="—")
        self._idle_dot = C["faint"]
        self._clear_paint()

        c.typing_thread = threading.Thread(
            target=self._type_text_worker, args=(countdown,),
            name="typing", daemon=True,
        )
        c.typing_thread.start()
        self._poll_progress()

    def toggle_pause(self) -> None:
        c = self.controller
        if not c.is_typing:
            return
        if c.pause_event.is_set():
            # Resume: pick up settings changed while paused (stay paused if
            # they're invalid) and any edits made to the text.
            parsed = self._parse_or_complain(min(c.start_index, c.current_index))
            if parsed is None:
                return
            with c.lock:
                c.settings = parsed[2]
                new_text = self.text_input.get("1.0", "end-1c")
                typed = c.current_text[:c.current_index]
                c.current_text = new_text
                c.current_index = min(c.current_index, len(new_text))
                # Only invalidate a pending typo fix if the part that was
                # already typed changed; edits further ahead are harmless.
                if new_text[:len(typed)] != typed:
                    c.generation += 1
                if c.pause_began is not None:
                    c.paused_total += time.time() - c.pause_began
                    c.pause_began = None
            c.pause_event.clear()
            self.pause_button.configure(text="Pause  (F6)")
            self._toggle_ui_state(False)
            self._set_status("Resumed — typing…")
        else:
            c.pause_event.set()
            with c.lock:
                c.pause_began = time.time()
            self.pause_button.configure(text="Resume  (F6)")
            self._toggle_ui_state(True, paused=True)
            self._set_status("Paused — edit text, then Resume (F6).")

    def stop_typing(self) -> None:
        c = self.controller
        if not c.is_typing and not c.stop_event.is_set():
            return
        c.stop_event.set()

    def _finish(self, reason: str, stats: dict | None = None) -> None:
        c = self.controller
        c.is_typing = False
        c.pause_event.clear()
        with c.lock:
            c.pause_began = None
            c.note = c.pace_note = ""
            total = len(c.current_text)
            done = min(c.current_index, total)
            typed_text = c.current_text[c.start_index:done]
        self._toggle_ui_state(True)
        self._clear_paint()
        # Leave the caret exactly where typing stopped, for "From cursor".
        try:
            self.text_input.mark_set("insert", f"1.0+{done}c")
            self.text_input.see("insert")
        except tk.TclError:
            pass
        stats = stats or {}
        self._idle_dot = ACCENT["hover"] if reason == "done" else C["faint"]
        if reason == "done":
            self._shown_progress = 1.0
            self.progress.set(1.0)
            if "wpm" in stats:
                extras = ""
                if stats.get("rethinks"):
                    extras += f"\nWords rethought: {stats['rethinks']}"
                if stats.get("breaks"):
                    extras += f"\nBreaks taken: {stats['breaks']}"
                self._set_status(
                    f"Done — {len(typed_text)} chars in {stats['elapsed_str']}, "
                    f"{stats['wpm']:.0f} WPM, {stats['typos']} typos fixed."
                )
                messagebox.showinfo(
                    "Run complete",
                    f"Typed {len(typed_text)} chars ({len(typed_text.split())} "
                    f"words) in {stats['elapsed_str']} active.\nEffective speed: "
                    f"{stats['wpm']:.0f} WPM\nTypos planted & fixed: "
                    f"{stats['typos']}{extras}",
                )
            else:
                self._set_status(f"Done — typed {done}/{total} chars.")
        elif reason == "stopped":
            self._set_status(f"Stopped at {done}/{total} chars.")
        elif reason == "error":
            self._set_status(f"Stopped at {done}/{total} chars: {stats.get('error')}")
        if stats.get("warning"):
            messagebox.showwarning("Heads up", stats["warning"])
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None

    # ------------------------------------------------------ worker helpers
    # Everything below runs on the typing thread. It must not touch Tk
    # widgets or variables directly: use self._set_status / self._ui_call.

    def _interruptible_sleep(self, seconds: float) -> bool:
        # Sleep in small slices so Stop reacts quickly. False if stopped.
        c = self.controller
        end = time.time() + seconds
        while time.time() < end:
            if c.stop_event.is_set():
                return False
            time.sleep(min(0.05, max(0.0, end - time.time())))
        return not c.stop_event.is_set()

    def _correction_boundary_reached(self, mode: str, just_typed: str) -> bool:
        if mode == CORRECTION_WORD:
            return just_typed in (" ", "\n", "\t")
        if mode == CORRECTION_SENTENCE:
            return just_typed in (".", "!", "?", "\n")
        if mode == CORRECTION_PARAGRAPH:
            return just_typed == "\n"
        return False

    @staticmethod
    def _word_hops_back(text: str, start: int, stop: int) -> tuple[int, int]:
        """Simulate word-left hops (Ctrl+Left / Option+Left) from `start`, down to/past `stop`.

        Returns (hops, landing). Mirrors standard word-stop behavior
        (skip separators, then skip a word run) — only trustworthy for
        simple text (letters/digits/spaces), which callers must ensure.
        """
        pos = max(0, min(start, len(text)))
        hops = 0
        while pos > stop:
            i = pos
            while i > 0 and not text[i - 1].isalnum():
                i -= 1
            while i > 0 and text[i - 1].isalnum():
                i -= 1
            if i >= pos:
                break
            pos = i
            hops += 1
            if hops > 200:
                break
        return hops, pos

    def _fix_pending_error(self, pending_pos: int, end_pos: int,
                           min_speed: float, max_speed: float,
                           think_p: float = 0.01) -> bool:
        """Jump back, fix just the typo, jump forward again.

        Distance-tiered so it reads human instead of robotic:
        - close (<=3 chars): careful single Left taps.
        - plain words, far: word-left hops + a few fine-tune Rights
          (visibly jumps word by word, like a real user).
        - other far spans: fast burst-taps for the bulk, 3 slow landing
          taps, plus an occasional 1-char overshoot-and-back wobble.
        - return on the same line: one end-of-line press (End / Cmd+Right). Multi-line spans
          fall back to burst Rights.
        Only ever touches the one wrong character.
        Returns False if stopped. Typing errors propagate to the worker.
        """
        c = self.controller
        with c.lock:
            text = c.current_text
        pending_pos = max(0, min(pending_pos, len(text)))
        end_pos = max(pending_pos, min(end_pos, len(text)))
        n_back = end_pos - pending_pos
        if n_back <= 0 or pending_pos >= len(text):
            return not c.stop_event.is_set()
        correct = text[pending_pos]
        span = text[pending_pos:end_pos]

        assert pyautogui is not None

        def tap(key: str, fast: bool = False) -> bool:
            if c.stop_event.is_set():
                return False
            pyautogui.press(key)
            gap = (random.uniform(0.02, 0.05) if fast
                   else random.uniform(min_speed, max_speed))
            return self._interruptible_sleep(gap)

        def travel(key: str, steps: int) -> bool:
            """Burst the bulk, land the last 3 carefully."""
            slow = min(steps, 3)
            for _ in range(steps - slow):
                if not tap(key, fast=True):
                    return False
            for _ in range(slow):
                if not tap(key):
                    return False
            return True

        # "Notice" the mistake before going back for it.
        if not self._interruptible_sleep(random.uniform(0.25, 0.6)):
            return False

        # Walk the cursor back to just after the wrong character.
        stop = pending_pos + 1
        simple = bool(span) and all(ch.isalnum() or ch == " " for ch in span)
        hopped = False
        if simple and n_back - 1 > 3:
            hops, landing = self._word_hops_back(text, end_pos, stop)
            if hops >= 2 and hops + (stop - landing) < n_back - 1:
                for _ in range(hops):
                    if c.stop_event.is_set():
                        return False
                    press_keys(WORD_LEFT_KEYS)
                    if not self._interruptible_sleep(random.uniform(0.08, 0.18)):
                        return False
                for _ in range(stop - landing):
                    if not tap("right"):
                        return False
                hopped = True
        if not hopped and not travel("left", n_back - 1):
            return False

        # Occasional overshoot-and-back wobble.
        if n_back >= 3 and random.random() < 0.2:
            if not (tap("left") and tap("right")):
                return False

        # Replace the one wrong character.
        if not tap("backspace"):
            return False
        type_single_char(correct)
        if not self._interruptible_sleep(
                human_delay(correct, min_speed, max_speed, think_p)):
            return False

        # Return to where typing left off.
        if "\n" not in span:
            if c.stop_event.is_set():
                return False
            press_keys(LINE_END_KEYS)
            if not self._interruptible_sleep(random.uniform(min_speed, max_speed)):
                return False
        elif not travel("right", n_back - 1):
            return False
        return not c.stop_event.is_set()

    # ------------------------------------------------------- typing worker
    def _type_text_worker(self, countdown: int) -> None:
        """Thread entry point: countdown, run the typing loop, report back."""
        c = self.controller
        for remaining in range(countdown, 0, -1):
            if c.stop_event.is_set():
                break
            with c.lock:
                c.note = (f"Starting in {remaining}… click the target window! "
                          f"({HOTKEY_STOP} cancels)")
            if not self._interruptible_sleep(1.0):
                break
        with c.lock:
            c.note = ""
            # The countdown isn't typing time (matters for finish-by).
            c.run_started_at = time.time()
            c.paused_total = 0.0
            if c.pause_began is not None:
                c.pause_began = time.time()
        if c.stop_event.is_set():
            self._ui_call(self._finish, "stopped")
            return

        failsafe = getattr(pyautogui, "FailSafeException", ())
        result = {"typos": 0, "dropped_fix": False, "rethinks": 0, "breaks": 0,
                  "unfixed": None}
        c.result = result
        try:
            self._type_loop(result)
        except failsafe:
            c.stop_event.set()
            self._ui_call(self._finish, "error", {
                "error": "mouse moved to a screen corner (pyautogui fail-safe)."})
            return
        except Exception as exc:
            c.stop_event.set()
            self._ui_call(self._finish, "error", {"error": f"typing failed: {exc}"})
            return

        stats: dict = {}
        if result["dropped_fix"]:
            stats["warning"] = ("A typo couldn't be corrected because already-typed "
                                "text was edited during a pause. Check the output "
                                "for one wrong letter.")
        if result["unfixed"] is not None:
            stats["warning"] = (f"Stopped before fixing a typo at character "
                                f"{result['unfixed'] + 1}. Check the output for "
                                "one wrong letter.")
        if c.stop_event.is_set():
            self._ui_call(self._finish, "stopped", stats)
            return
        with c.lock:
            done = min(c.current_index, len(c.current_text)) - c.start_index
        active = max(c.active_seconds(), 0.5)
        mins, secs = divmod(int(active), 60)
        stats.update(typos=result["typos"], rethinks=result["rethinks"],
                     breaks=result["breaks"],
                     wpm=(done / 5.0) / (active / 60.0),
                     elapsed_str=f"{mins}:{secs:02d}")
        self._ui_call(self._finish, "done", stats)

    def _type_loop(self, result: dict) -> None:
        c = self.controller
        with c.lock:
            s: RunSettings = c.settings

        # Finish-by pace controller: every delay is multiplied by `scale`;
        # `unit` is the measured seconds per char at scale 1.0.
        scale = 1.0
        unit: float | None = None
        mark_t = c.active_seconds()
        with c.lock:
            mark_idx = c.current_index
        next_break = random.uniform(*BREAK_EVERY)

        def delay_for(ch: str, prev: str) -> float:
            return scale * human_delay(ch, s.min_speed, s.max_speed, s.think_p,
                                       s.sent_wait, s.para_wait, s.punct_wait, prev)

        # The window focused when the countdown ends is the typing target.
        target = foreground_token() if HAS_FOCUS_GUARD else 0
        if target and target == c.own_token:
            # User never left Typer: don't type into ourselves.
            with c.lock:
                c.pause_event.set()
                c.pause_began = time.time()
            self._ui_call(self._auto_pause_ui,
                          "Paused — you're still focused on Typer. Click the "
                          "target window, then press F6.")

        pending_pos = None    # index of a typo waiting for a delayed fix
        pending_mode = None
        with c.lock:
            pending_gen = c.generation

        while True:
            with c.lock:
                idx = c.current_index
                text = c.current_text
            if idx >= len(text) or c.stop_event.is_set():
                break

            # Focus guard: auto-pause if another window grabs focus.
            if (HAS_FOCUS_GUARD and target and c.focus_guard.is_set()
                    and not c.pause_event.is_set()):
                if foreground_token() not in (0, target):
                    with c.lock:
                        c.pause_event.set()
                        c.pause_began = time.time()
                    self._ui_call(self._auto_pause_ui,
                                  "Auto-paused — focus left the target window. "
                                  "Click it again, then press F6.")

            while c.pause_event.is_set() and not c.stop_event.is_set():
                time.sleep(0.1)
            if c.stop_event.is_set():
                break

            # Text and settings may have changed while paused; re-read them.
            with c.lock:
                idx = c.current_index
                text = c.current_text
                if c.settings is not s:
                    s = c.settings
                    scale, unit = 1.0, None
                    mark_t, mark_idx = c.active_seconds(), idx
            if idx >= len(text):
                break
            char = text[idx]
            prev = text[idx - 1] if idx else ""
            lo, hi = s.min_speed * scale, s.max_speed * scale

            if s.error_rate > 0 and pending_pos is None and random.random() < s.error_rate:
                effective = random.choice(s.correction_modes)

                if effective == CORRECTION_IMMEDIATE:
                    kind = pick_typo(text, idx)
                    if kind == "swap":
                        if not self._do_transposition_error(
                                char, text[idx + 1], lo, hi, s.think_p):
                            break
                        result["typos"] += 1
                        with c.lock:
                            c.current_index += 2
                        continue
                    if kind == "double":
                        type_single_char(char)
                        if not (self._interruptible_sleep(delay_for(char, prev))
                                and self._type_and_erase(char, lo, hi)):
                            break
                        result["typos"] += 1
                        with c.lock:
                            c.current_index += 1
                        continue
                    if kind in ("neighbor", "skip"):
                        wrong = neighbor_key(char) if kind == "neighbor" else text[idx + 1]
                        if not self._type_and_erase(wrong, lo, hi):
                            break
                        result["typos"] += 1
                    # fall through: type the correct char normally

                elif char.lower() in KEY_NEIGHBORS:
                    # Delayed fix: hit the wrong key, keep going, repair later.
                    type_single_char(neighbor_key(char))
                    if not self._interruptible_sleep(delay_for(char, prev)):
                        break
                    result["typos"] += 1
                    with c.lock:
                        pending_pos = c.current_index
                        pending_mode = effective
                        pending_gen = c.generation
                        c.current_index = min(c.current_index + 1,
                                              len(c.current_text))
                    continue

            # Normal keystroke
            type_single_char(char)
            if not self._interruptible_sleep(delay_for(char, prev)):
                break
            if char == "\n":
                extra = structure_pause(text, idx) * scale
                if extra > 0 and not self._interruptible_sleep(extra):
                    break

            with c.lock:
                c.current_index = min(c.current_index + 1, len(c.current_text))
                cur_idx = c.current_index
                cur_gen = c.generation

            # Typed text was edited during a pause: the typo's position in
            # the target no longer lines up, so it can't be fixed safely.
            if pending_pos is not None and cur_gen != pending_gen:
                pending_pos = None
                pending_mode = None
                result["dropped_fix"] = True

            if (pending_pos is not None
                    and self._correction_boundary_reached(pending_mode, char)):
                if not self._fix_pending_error(pending_pos, cur_idx, lo, hi, s.think_p):
                    break
                pending_pos = None
                pending_mode = None

            if char == " " and s.rethinks and pending_pos is None \
                    and random.random() < RETHINK_P:
                start = rethink_start(text, cur_idx, 1 if random.random() < 0.6 else 2)
                if start is not None and cur_idx - start <= 40:
                    if not self._rethink(text, start, cur_idx, delay_for):
                        break
                    result["rethinks"] += 1

            if s.finish_secs and char in (" ", "\n"):
                now = c.active_seconds()
                n = cur_idx - mark_idx
                if n >= 12 and now > mark_t:
                    sample = (now - mark_t) / n / scale
                    unit = sample if unit is None else unit * 0.7 + sample * 0.3
                    mark_t, mark_idx = now, cur_idx
                    scale = pace_scale(len(text) - cur_idx, s.finish_secs - now,
                                       unit, s.breaks)
                    pace = ("behind pace — typing as fast as allowed"
                            if scale <= PACE_MIN else
                            "well ahead — slowed right down"
                            if scale >= PACE_MAX else "on pace")
                    with c.lock:
                        c.pace_note = pace

            if (s.breaks and (char in SENTENCE_END or char == "\n")
                    and c.active_seconds() >= next_break):
                length = random.uniform(*BREAK_LENGTH)
                if s.finish_secs:
                    # Don't let a break wreck the deadline.
                    left = s.finish_secs - c.active_seconds()
                    length = min(length, max(0.0, left * 0.05))
                if length >= 3:
                    if not self._take_break(length):
                        break
                    result["breaks"] += 1
                next_break = c.active_seconds() + random.uniform(*BREAK_EVERY)
                # Breaks aren't typing speed: keep them out of the pace sample.
                mark_t, mark_idx = c.active_seconds(), cur_idx

        # Fix any typo still outstanding at the end of the text.
        if pending_pos is not None and not c.stop_event.is_set():
            with c.lock:
                cur_idx = c.current_index
            if self._fix_pending_error(pending_pos, cur_idx, s.min_speed * scale,
                                       s.max_speed * scale, s.think_p):
                pending_pos = None
        result["unfixed"] = pending_pos

    def _take_break(self, seconds: float) -> bool:
        """Sit idle for a while, counting down in the status line. False if stopped."""
        c = self.controller
        end = time.time() + seconds
        try:
            while (left := end - time.time()) > 0:
                with c.lock:
                    c.note = (f"Taking a break like a human… {int(left) // 60}:"
                              f"{int(left) % 60:02d} left  ({HOTKEY_STOP} stops)")
                if not self._interruptible_sleep(min(1.0, left)):
                    return False
            return True
        finally:
            with c.lock:
                c.note = ""

    def _rethink(self, text: str, start: int, end: int,
                 delay_for: Callable[[str, str], float]) -> bool:
        """Hesitate, delete text[start:end], hesitate, retype it. False if stopped.

        If stopped halfway, current_index is moved to match what's actually
        on screen, so "From cursor" carries on without gaps.
        """
        c = self.controller
        assert pyautogui is not None
        pos = end

        def stopped() -> bool:
            with c.lock:
                c.current_index = pos
            return False

        if not self._interruptible_sleep(random.uniform(0.4, 1.2)):
            return False
        for _ in range(end - start):
            if c.stop_event.is_set():
                return stopped()
            pyautogui.press("backspace")
            pos -= 1
            if not self._interruptible_sleep(random.uniform(0.04, 0.09)):
                return stopped()
        if not self._interruptible_sleep(random.uniform(0.3, 0.9)):
            return stopped()
        for i in range(start, end):
            if c.stop_event.is_set():
                return stopped()
            type_single_char(text[i])
            pos += 1
            if not self._interruptible_sleep(delay_for(text[i], text[i - 1] if i else "")):
                return stopped()
        return True

    def _type_and_erase(self, wrong: str, min_speed: float, max_speed: float) -> bool:
        """Type a wrong character, notice, backspace it. False if stopped."""
        c = self.controller
        if c.stop_event.is_set():
            return False
        type_single_char(wrong)
        # Sometimes the mistake takes a moment to notice.
        pause = (random.uniform(0.25, 0.7) if random.random() < 0.3
                 else random.uniform(min_speed, max_speed))
        if not self._interruptible_sleep(pause) or c.stop_event.is_set():
            return False
        assert pyautogui is not None
        pyautogui.press("backspace")
        return self._interruptible_sleep(random.uniform(min_speed, max_speed))

    def _do_transposition_error(self, first: str, second: str,
                                min_speed: float, max_speed: float,
                                think_p: float = 0.01) -> bool:
        """Type a pair swapped, erase both, retype correctly. False if stopped."""
        c = self.controller
        if c.stop_event.is_set():
            return False
        assert pyautogui is not None
        type_single_char(second)
        if not self._interruptible_sleep(random.uniform(min_speed, max_speed)):
            return False
        type_single_char(first)
        if not self._interruptible_sleep(random.uniform(0.2, 0.5)):
            return False
        pyautogui.press("backspace")
        pyautogui.press("backspace")
        if not self._interruptible_sleep(random.uniform(min_speed, max_speed)):
            return False
        type_single_char(first)
        if not self._interruptible_sleep(random.uniform(min_speed, max_speed)):
            return False
        type_single_char(second)
        if not self._interruptible_sleep(
                human_delay(second, min_speed, max_speed, think_p)):
            return False
        return not c.stop_event.is_set()

    # ---------------------------------------------------------- UI state
    def _toggle_ui_state(self, enabled: bool, paused: bool = False) -> None:
        io_state = "normal" if enabled or paused else "disabled"
        self.text_input.configure(state=io_state)
        self.error_entry.configure(state=io_state)
        self.wpm_entry.configure(state=io_state)
        self.countdown_entry.configure(state=io_state)
        self.sent_entry.configure(state=io_state)
        self.para_entry.configure(state=io_state)
        self.punct_entry.configure(state=io_state)
        for chip in self.fix_chips.values():
            chip.configure(state=io_state)
        self.style_seg.configure(state=io_state)
        self.paste_button.configure(state=io_state)
        self.clear_button.configure(state=io_state)
        self.finish_entry.configure(state=io_state)
        self.breaks_switch.configure(state=io_state)
        self.rethink_switch.configure(state=io_state)
        idle = "normal" if enabled and not paused else "disabled"
        self.from_cursor_button.configure(state=idle)
        self.touch_button.configure(state=idle)
        for chip in self.ai_chips.values():
            chip.configure(state=idle)
        self.strength_seg.configure(state=idle)
        self.undo_button.configure(state=idle if self._undo_stack else "disabled")
        if paused:
            self.start_button.configure(state="disabled")
            self.pause_button.configure(state="normal")
            self.stop_button.configure(state="normal")
        elif enabled:
            self.start_button.configure(state="normal")
            self.pause_button.configure(state="disabled", text="Pause  (F6)")
            self.stop_button.configure(state="disabled")
        else:
            self.start_button.configure(state="disabled")
            self.pause_button.configure(state="normal", text="Pause  (F6)")
            self.stop_button.configure(state="normal")

    def _poll_progress(self) -> None:
        c = self.controller
        if not c.is_typing:
            return
        with c.lock:
            idx = c.current_index
            total = len(c.current_text)
            paused = c.pause_event.is_set()
            typed = idx - c.start_index
            note, pace = c.note, c.pace_note
            finish = c.settings.finish_secs if c.settings else 0.0
        if total > 0:
            # Ease the bar toward the real position instead of jumping.
            self._shown_progress += (idx / total - self._shown_progress) * 0.35
            self.progress.set(self._shown_progress)
        self._paint_progress(follow=not paused)
        self.stat_labels["typos"].configure(text=str(c.result.get("typos", 0)))
        if not paused and not c.stop_event.is_set():
            if note:
                self.status_label.configure(text=note)
            elif idx < total:
                active = c.active_seconds()
                tail = f" · {pace}" if pace else ""
                if active >= 3 and typed > 0:
                    rate = (typed / 5.0) / (active / 60.0)
                    eta_s = (int(max(0.0, finish - active)) if finish
                             else int((total - idx) / 5.0 / rate * 60.0))
                    self.stat_labels["wpm"].configure(text=f"{rate:.0f}")
                    self.stat_labels["left"].configure(
                        text=f"{eta_s // 60}:{eta_s % 60:02d}")
                self.status_label.configure(
                    text=f"Typing… {idx} / {total}  ({idx / total:.0%}){tail}")
        self._poll_after_id = self.after(100, self._poll_progress)

    def _on_close(self) -> None:
        save_settings(self._collect_settings())
        c = self.controller
        c.stop_event.set()
        c.pause_event.clear()
        self._hotkeys.stop()
        self.destroy()


def main() -> None:
    if ctk is None:
        raise SystemExit("pip install customtkinter")
    app = TyperApp()
    app.mainloop()


if __name__ == "__main__":
    main()
