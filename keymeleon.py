"""Keymeleon v007 - human-like auto typer (CustomTkinter modern UI).

Paste text, press Start (or F6), click the target window during the
countdown, and the app retypes it with human-like timing + typo correction.

v007: finger-aware keystroke rhythm, more typo kinds, finish-by pacing,
breaks, word rethinks, continue from cursor, live setting changes while
paused, and settings remembered in ~/.keymeleon.json.

Requirements:
    pip install pyautogui customtkinter

Run:
    python keymeleon.py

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
#   own_token(widget)    the same kind of value for Keymeleon itself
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

            While Keymeleon is open, F6/F7 belong to it (other apps won't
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
        who = ("Keymeleon" if getattr(sys, "frozen", False)
               else "the app you started Keymeleon from (for example Terminal)")
        return ("macOS is blocking Keymeleon from typing.\n\n"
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
    (checked in test_keymeleon.py).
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


SETTINGS_PATH = Path.home() / ".keymeleon.json"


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


class KeymeleonApp(ctk.CTk if ctk is not None else tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Keymeleon")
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
        self._restore_settings(load_settings())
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
        # --- Header: title + accent colour picker
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=24, pady=(22, 6))
        title = ctk.CTkLabel(header, text="Keymeleon",
                             font=ctk.CTkFont(size=24, weight="bold"))
        title.pack(side="left")

        self.accent_dot = ctk.CTkButton(
            header, text="", width=28, height=28, corner_radius=14,
            fg_color=ACCENT["main"], hover_color=ACCENT["hover"],
            border_width=2, border_color="#3a3a3a",
            command=self._toggle_accent_palette, cursor="hand2",
        )
        self.accent_dot.pack(side="right", pady=(6, 0))
        Tooltip(self.accent_dot, "Accent color: click to change it.")
        self.accent_palette = ctk.CTkFrame(header, fg_color="transparent")

        self._palette_open = False
        self.accent_minis = {}
        for name, main, hover in ACCENT_CHOICES:
            m = ctk.CTkButton(
                self.accent_palette, text="", width=20, height=20,
                corner_radius=10,
                fg_color=main, hover_color=hover,
                border_width=2,
                border_color="white" if name == ACCENT["name"] else main,
                command=lambda n=name: self._set_accent(n),
                cursor="hand2",
            )
            m.pack(side="left", padx=3)
            Tooltip(m, name, delay_ms=100)
            self.accent_minis[name] = m

        # --- Settings card
        card = ctk.CTkFrame(self, corner_radius=14, border_width=1,
                            fg_color="#232323", border_color="#333333")
        card.pack(fill="x", padx=24, pady=(8, 4))
        card.grid_columnconfigure((0, 1, 2), weight=1, uniform="set")

        def info_bubble(parent) -> None:
            q = ctk.CTkButton(
                parent, text="?", width=22, height=22,
                corner_radius=11, font=ctk.CTkFont(size=11, weight="bold"),
                fg_color="#2e2e2e", hover_color="#3d3d3d",
                text_color="#9a9a9a", border_width=1,
                border_color="#3a3a3a", cursor="hand2",
            )
            q.pack(side="left", padx=(7, 0))
            return q

        def header_with_tip(parent, row, col, text, tip, colspan=1):
            frm = ctk.CTkFrame(parent, fg_color="transparent")
            frm.grid(row=row, column=col, columnspan=colspan, sticky="w",
                     padx=14, pady=(10, 2))
            ctk.CTkLabel(frm, text=text, font=ctk.CTkFont(size=12),
                         text_color="#9a9a9a").pack(side="left")
            Tooltip(info_bubble(frm), tip)
            return frm

        def make_field(parent, row, col, label_text, default, tip):
            header_with_tip(parent, row * 2, col, label_text, tip)
            entry = ctk.CTkEntry(parent, corner_radius=9, height=32,
                                 font=ctk.CTkFont(size=14),
                                 fg_color="#1a1a1a", border_color="#3a3a3a")
            entry.grid(row=row * 2 + 1, column=col, sticky="ew", padx=12, pady=(0, 2))
            entry.insert(0, default)
            return entry

        self.error_entry = make_field(
            card, 0, 0, "Typos  (% of chars)", "2",
            "How often a keystroke goes wrong: rolled per letter/number. A typo hits a "
            "neighboring key (or swaps a pair), then gets fixed using one of your armed "
            "Fix-typos timings.\n\n2% is about one typo every 10 words. 0 = perfect typing.",
        )
        self.wpm_entry = make_field(
            card, 0, 1, "Speed  (WPM)", "120",
            "Target speed in words per minute (5 characters = 1 word). Each keystroke still "
            "varies ±40% and punctuation adds pauses, so the measured speed lands close to "
            "this number.",
        )
        header_with_tip(
            card, 0, 2, "Countdown  (sec)",
            "Seconds after Start to click into the target window before typing begins. "
            "F7 cancels mid-countdown.",
        )
        self.countdown_entry = ctk.CTkEntry(
            card, corner_radius=9, height=32, font=ctk.CTkFont(size=14),
            fg_color="#1a1a1a", border_color="#3a3a3a",
        )
        self.countdown_entry.grid(row=1, column=2, sticky="ew", padx=12, pady=(0, 2))
        self.countdown_entry.insert(0, "1")

        # Live plain-English hints under the typo / speed fields
        self.typos_hint_label = ctk.CTkLabel(card, text="", anchor="w",
                                             font=ctk.CTkFont(size=11),
                                             text_color="#8a8a8a")
        self.typos_hint_label.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 2))
        self.speed_hint_label = ctk.CTkLabel(card, text="", anchor="w",
                                             font=ctk.CTkFont(size=11),
                                             text_color="#8a8a8a")
        self.speed_hint_label.grid(row=2, column=1, sticky="ew", padx=14, pady=(0, 2))

        # Wait-after fields (row 3/4), folded away by default to save height:
        # the Style presets already set them.
        self._wait_widgets: list = []
        self.waits_button = ctk.CTkButton(
            card, text="", width=10, height=22, fg_color="transparent",
            hover_color="#2e2e2e", text_color="#9a9a9a", font=ctk.CTkFont(size=11),
            command=lambda: self._show_waits(not self._waits_shown), cursor="hand2",
        )
        self.waits_button.grid(row=2, column=2, sticky="w", padx=8, pady=(0, 2))
        self._waits_shown = True
        self._wait_widgets.append(header_with_tip(
            card, 3, 1, "Wait after Sentence  (sec)",
            "Extra pause after . ! ? on top of the normal keystroke timing. Scaled randomly "
            "each time, so sentences breathe instead of ticking evenly.",
        ))
        self.sent_entry = ctk.CTkEntry(
            card, corner_radius=9, height=32, font=ctk.CTkFont(size=14),
            fg_color="#1a1a1a", border_color="#3a3a3a",
        )
        self.sent_entry.grid(row=4, column=1, sticky="ew", padx=12, pady=(0, 10))
        self._wait_widgets.append(self.sent_entry)
        self.sent_entry.insert(0, "1")

        self._wait_widgets.append(header_with_tip(
            card, 3, 2, "Wait after Paragraph  (sec)",
            "Extra pause after a newline, before starting the next paragraph. Structured "
            "lines (lists, indented code) earn a little more.",
        ))
        self.para_entry = ctk.CTkEntry(
            card, corner_radius=9, height=32, font=ctk.CTkFont(size=14),
            fg_color="#1a1a1a", border_color="#3a3a3a",
        )
        self.para_entry.grid(row=4, column=2, sticky="ew", padx=12, pady=(0, 10))
        self._wait_widgets.append(self.para_entry)
        self.para_entry.insert(0, "3")

        self._wait_widgets.append(header_with_tip(
            card, 3, 0, "Wait after Punct.  (sec)",
            "Extra pause after commas, semicolons, and colons. Same scale as the sentence wait.",
        ))
        self.punct_entry = ctk.CTkEntry(
            card, corner_radius=9, height=32, font=ctk.CTkFont(size=14),
            fg_color="#1a1a1a", border_color="#3a3a3a",
        )
        self.punct_entry.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 10))
        self._wait_widgets.append(self.punct_entry)
        self.punct_entry.insert(0, "1")

        self._show_waits(False)

        # Fix-typos chips (multi-select)
        header_with_tip(
            card, 5, 0, "Fix typos  (pick any)",
            "When typos get repaired. Arm any combo: each typo randomly uses one armed "
            "timing:\n\n• Instant: wrong key, immediate backspace.\n• End of Word / "
            "Sentence / Paragraph: keeps typing, jumps back with arrow keys, fixes just "
            "that character, jumps forward again.\n\nDelayed fixes rely on arrow keys, "
            "word-jump and end-of-line keys behaving normally. Apps with auto-complete, "
            "auto-closing brackets or soft word-wrap can confuse them; use Instant there.",
            colspan=3,
        )
        fix_frame = ctk.CTkFrame(card, fg_color="transparent")
        fix_frame.grid(row=6, column=0, columnspan=3, sticky="ew",
                       padx=12, pady=(0, 10))
        fix_frame.grid_columnconfigure((0, 1, 2, 3), weight=1, uniform="fix")

        # Start in sync with the "Natural" style that's shown as selected.
        self.fix_selected = {
            label: label in PROFILES["Natural"]["modes"] for label, _m in FIX_LABELS
        }
        self.fix_chips = {}
        for i, (label, _mode) in enumerate(FIX_LABELS):
            chip = ctk.CTkButton(
                fix_frame, text=label,
                command=lambda l=label: self._toggle_fix(l),
                height=34, corner_radius=17,
                font=ctk.CTkFont(size=13),
                border_width=1, cursor="hand2",
            )
            chip.grid(row=0, column=i, sticky="ew", padx=4, pady=3)
            self.fix_chips[label] = chip
        self._refresh_fix_chips()

        # Style presets
        header_with_tip(
            card, 7, 0, "Style",
            "One-click personas that fill in speed, typo rate, fix timings, and how often "
            "it pauses to 'think':\n\n• Careful: slow, rare typos, instant fixes.\n"
            "• Natural: everyday pace, mixed fix timing.\n• Rushed: fast, sloppy, fixes at "
            "word/sentence ends.\n• Hunt-and-peck: very slow, frequent searching pauses.",
        )
        self.style_seg = ctk.CTkSegmentedButton(
            card, values=["Careful", "Natural", "Rushed", "Hunt-and-peck"],
            command=self._apply_profile,
            corner_radius=9, height=32, font=ctk.CTkFont(size=13),
            fg_color="#1a1a1a", selected_color=ACCENT["main"],
            selected_hover_color=ACCENT["hover"], unselected_color="#1a1a1a",
            unselected_hover_color="#2e2e2e",
        )
        self.style_seg.grid(row=8, column=0, columnspan=3, sticky="ew",
                            padx=12, pady=(0, 4))
        self.style_seg.set("Natural")

        # Finish-by + human extras (row 9/10)
        header_with_tip(
            card, 9, 0, "Finish in  (min)",
            "Optional. Enter minutes (e.g. 25) and Keymeleon paces itself to finish "
            "the text in that much typing time, waits, typo fixes and breaks "
            "included. It overrides Speed. Time you spend paused doesn't count.\n\n"
            "Leave empty to type at the Speed setting.",
        )
        self.finish_entry = ctk.CTkEntry(
            card, corner_radius=9, height=32, font=ctk.CTkFont(size=14),
            fg_color="#1a1a1a", border_color="#3a3a3a", placeholder_text="off",
        )
        self.finish_entry.grid(row=10, column=0, sticky="ew", padx=12, pady=(0, 14))
        header_with_tip(
            card, 9, 1, "Human extras",
            "• Take breaks: every 3–8 minutes of typing, at the end of a sentence, "
            "it stops for 10–60 seconds like a person stretching.\n"
            "• Rethink words: now and then it deletes the last word or two and "
            "retypes them, so a document's edit history looks like real writing.",
            colspan=2,
        )
        extras = ctk.CTkFrame(card, fg_color="transparent")
        extras.grid(row=10, column=1, columnspan=2, sticky="w", padx=12, pady=(0, 14))
        self.breaks_var = ctk.BooleanVar(value=False)
        self.breaks_switch = ctk.CTkSwitch(
            extras, text="Take breaks", variable=self.breaks_var,
            progress_color=ACCENT["main"], font=ctk.CTkFont(size=12),
        )
        self.breaks_switch.pack(side="left", padx=(0, 14))
        self.rethink_var = ctk.BooleanVar(value=False)
        self.rethink_switch = ctk.CTkSwitch(
            extras, text="Rethink words", variable=self.rethink_var,
            progress_color=ACCENT["main"], font=ctk.CTkFont(size=12),
        )
        self.rethink_switch.pack(side="left")
        self.finish_entry.bind("<KeyRelease>", lambda _e: self._update_hints())

        self.error_entry.bind("<KeyRelease>", lambda _e: self._update_hints())
        self.wpm_entry.bind("<KeyRelease>", lambda _e: self._update_hints())
        # Snap out-of-range values back when the field loses focus
        self.error_entry.bind("<FocusOut>", lambda _e: self._clamp_hints())
        self.wpm_entry.bind("<FocusOut>", lambda _e: self._clamp_hints())

        # --- Char / word counter

        # --- Text box
        self.text_input = ctk.CTkTextbox(
            self, wrap="word", corner_radius=14, border_width=1,
            fg_color="#1e1e1e", border_color="#333333",
            text_color="#e8e8e8", font=ctk.CTkFont(family=MONO_FONT, size=13),
            height=240,
        )
        self.text_input.insert("1.0", DEFAULT_SAMPLE)
        self.text_input.bind("<KeyRelease>", lambda _e: self._update_counts())
        # Tag used to colour the characters already typed
        self.text_input.tag_config("done", foreground=ACCENT["main"])

        # --- Paste / Clear toolbar
        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        small_btn = dict(
            height=28, corner_radius=14, font=ctk.CTkFont(size=12),
            fg_color="transparent", border_width=1,
            border_color="#3a3a3a", text_color="#9a9a9a",
            hover_color="#2e2e2e", cursor="hand2",
        )
        self.paste_button = ctk.CTkButton(toolbar, text="Paste", width=90,
                                          command=self._paste_clipboard, **small_btn)
        self.paste_button.pack(side="right", padx=(6, 0))
        self.clear_button = ctk.CTkButton(toolbar, text="Clear", width=90,
                                          command=self._clear_text, **small_btn)
        self.clear_button.pack(side="right")
        self.from_cursor_button = ctk.CTkButton(
            toolbar, text="▶  From cursor", width=120,
            command=self._start_from_cursor, **small_btn)
        self.from_cursor_button.pack(side="left")
        self.counts_label = ctk.CTkLabel(toolbar, text="0 chars  ·  0 words",
                                         font=ctk.CTkFont(size=12),
                                         text_color="#8a8a8a")
        self.counts_label.pack(side="left", padx=12)
        Tooltip(self.from_cursor_button,
                "Start typing from where the text cursor is, instead of from the top. "
                "After Stop, the cursor sits right where typing stopped, so this "
                "carries on seamlessly. Shortcut: Ctrl+Shift+Enter.")

        # --- Progress + status
        self.progress = ctk.CTkProgressBar(self, height=8, corner_radius=4,
                                           fg_color="#2a2a2a",
                                           progress_color=ACCENT["main"])
        self.progress.set(0)
        self.status_label = ctk.CTkLabel(
            self, text="Paste text, press Start, then click the target window.",
            font=ctk.CTkFont(size=12),
            text_color="#8a8a8a", anchor="w",
        )

        # --- Start / Pause / Stop
        btns = ctk.CTkFrame(self, fg_color="transparent")
        self.start_button = ctk.CTkButton(
            btns, text="▶  Start   (F6)", command=self.start_typing,
            width=170, height=44, corner_radius=22,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color=ACCENT["main"], hover_color=ACCENT["hover"], text_color="white",
        )
        self.start_button.pack(side="left", padx=8)
        Tooltip(self.start_button,
                f"Global hotkeys work from any app: {HOTKEY_HINT} start/pause "
                "and stop. Inside this window: Ctrl+Enter starts, Esc stops. "
                "Emergency stop: flick the mouse into a screen corner.")
        self.pause_button = ctk.CTkButton(
            btns, text="Pause  (F6)", command=self.toggle_pause,
            width=140, height=44, corner_radius=22,
            font=ctk.CTkFont(size=14),
            fg_color="#2e2e2e", hover_color="#3d3d3d",
            text_color="#e8e8e8", state="disabled",
        )
        self.pause_button.pack(side="left", padx=8)
        self.stop_button = ctk.CTkButton(
            btns, text="Stop  (F7)", command=self.stop_typing,
            width=120, height=44, corner_radius=22,
            font=ctk.CTkFont(size=14),
            fg_color="#2e2e2e", hover_color="#5e2c2c",
            text_color="#f48771", state="disabled",
        )
        self.stop_button.pack(side="left", padx=8)

        # --- Footer switches
        footer = ctk.CTkFrame(self, fg_color="transparent")
        self.topmost_var = ctk.BooleanVar(value=False)
        self.topmost_switch = ctk.CTkSwitch(
            footer, text="Always on top",
            variable=self.topmost_var,
            command=self._apply_topmost,
            progress_color=ACCENT["main"],
            font=ctk.CTkFont(size=12),
        )
        self.topmost_switch.pack(side="left", padx=10)
        self.focus_guard_var = ctk.BooleanVar(value=HAS_FOCUS_GUARD)
        self._sync_focus_guard()
        self.focus_guard_switch = ctk.CTkSwitch(
            footer, text="Pause if focus leaves target",
            variable=self.focus_guard_var, command=self._sync_focus_guard,
            font=ctk.CTkFont(size=12),
            progress_color=ACCENT["main"],
            state="normal" if HAS_FOCUS_GUARD else "disabled",
        )
        self.focus_guard_switch.pack(side="left", padx=10)
        Tooltip(
            self.focus_guard_switch,
            "Safety net: if another window steals focus mid-run (a popup, a stray click), "
            "typing auto-pauses instead of spraying keystrokes into the wrong place. Click "
            "the target and press F6 to resume.",
        )

        # In-window shortcuts
        self.bind("<Control-Return>", lambda _e: self.start_typing())
        self.bind("<Control-Shift-Return>", lambda _e: self._start_from_cursor())
        if IS_MAC:
            self.bind("<Command-Return>", lambda _e: self.start_typing())
            self.bind("<Command-Shift-Return>", lambda _e: self._start_from_cursor())
        self.bind("<Escape>", lambda _e: self.stop_typing())

        # Layout: bottom controls are packed first, from the bottom up, so on
        # short screens the text box shrinks instead of Start getting cut off.
        footer.pack(side="bottom", pady=(0, 16))
        btns.pack(side="bottom", pady=10)
        self.status_label.pack(side="bottom", fill="x", padx=28, pady=(0, 4))
        self.progress.pack(side="bottom", fill="x", padx=28, pady=(8, 2))
        toolbar.pack(side="bottom", fill="x", padx=28, pady=(0, 2))
        self.text_input.pack(fill="both", expand=True, padx=24, pady=6)

    def _show_waits(self, show: bool) -> None:
        if show == self._waits_shown:
            return
        self._waits_shown = show
        for widget in self._wait_widgets:
            widget.grid() if show else widget.grid_remove()
        self.waits_button.configure(
            text="Fine-tune pauses  ▾" if show else "Fine-tune pauses  ▸")

    def _sync_focus_guard(self) -> None:
        if self.focus_guard_var.get():
            self.controller.focus_guard.set()
        else:
            self.controller.focus_guard.clear()

    def _apply_topmost(self) -> None:
        self.attributes("-topmost", bool(self.topmost_var.get()))

    def _toggle_accent_palette(self) -> None:
        if self._palette_open:
            self.accent_palette.pack_forget()
            self._palette_open = False
            return
        self.accent_palette.pack(side="right", padx=(0, 10), pady=(6, 0))
        self._palette_open = True

    def _set_accent(self, name: str) -> None:
        for n, main, hover in ACCENT_CHOICES:
            if n == name:
                ACCENT.update({"name": n, "main": main, "hover": hover})
                break
        self.accent_dot.configure(fg_color=ACCENT["main"],
                                  hover_color=ACCENT["hover"])
        for mini_name, mini in self.accent_minis.items():
            mini_main = {n: md for n, md, _h in ACCENT_CHOICES}[mini_name]
            mini.configure(border_color="white" if mini_name == ACCENT["name"]
                           else mini_main)
        self.start_button.configure(fg_color=ACCENT["main"],
                                    hover_color=ACCENT["hover"])
        self.progress.configure(progress_color=ACCENT["main"])
        self.style_seg.configure(selected_color=ACCENT["main"],
                                 selected_hover_color=ACCENT["hover"])
        for switch in (self.topmost_switch, self.focus_guard_switch,
                       self.breaks_switch, self.rethink_switch):
            switch.configure(progress_color=ACCENT["main"])
        self._refresh_fix_chips()
        self.text_input.tag_config("done", foreground=ACCENT["main"])
        if self._palette_open:
            self.accent_palette.pack_forget()
            self._palette_open = False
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
            if idx > 0:
                tb.tag_add("done", "1.0", f"1.0+{idx}c")
            if follow and idx > 0:
                tb.mark_set("insert", f"1.0+{idx}c")
                tb.see("insert")
        except Exception:
            return

    def _clear_paint(self) -> None:
        try:
            self.text_input.tag_remove("done", "1.0", "end")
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
                warn = "  (faster than humanly plausible!)" if wpm > 200 else ""
                self.speed_hint_label.configure(
                    text=f"finish-by pace: ~{wpm:.0f} WPM{warn}")
                return
            wpm = float(self.wpm_entry.get())
            error_rate = float(self.error_entry.get()) / 100.0
            lo, hi = wpm_to_delays(wpm, error_rate)
            avg_ms = (lo + hi) / 2.0 * 1000
            self.speed_hint_label.configure(
                text=f"~{avg_ms:.0f} ms/key  ({lo:.2f}–{hi:.2f}s)")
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
        for label, chip in self.fix_chips.items():
            if self.fix_selected[label]:
                chip.configure(fg_color=ACCENT["main"], hover_color=ACCENT["hover"],
                               text_color="white", border_color=ACCENT["main"])
            else:
                chip.configure(fg_color="#1a1a1a", hover_color="#2e2e2e",
                               text_color="#9a9a9a", border_color="#3a3a3a")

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
            show_waits=self._waits_shown,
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
        if isinstance(data.get("show_waits"), bool):
            self._show_waits(data["show_waits"])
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
        self.progress.set(start_index / len(text))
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
        if reason == "done":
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
            # User never left Keymeleon: don't type into ourselves.
            with c.lock:
                c.pause_event.set()
                c.pause_began = time.time()
            self._ui_call(self._auto_pause_ui,
                          "Paused — you're still focused on Keymeleon. Click the "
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
        self.from_cursor_button.configure(
            state="normal" if enabled and not paused else "disabled")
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
            self.progress.set(idx / total)
        self._paint_progress(follow=not paused)
        if not paused and not c.stop_event.is_set():
            if note:
                self.status_label.configure(text=note)
            elif idx < total:
                active = c.active_seconds()
                extra = ""
                if active >= 3 and typed > 0:
                    rate = (typed / 5.0) / (active / 60.0)
                    eta_s = (int(max(0.0, finish - active)) if finish
                             else int((total - idx) / 5.0 / rate * 60.0))
                    extra = f" · {rate:.0f} WPM · ~{eta_s // 60}:{eta_s % 60:02d} left"
                    if pace:
                        extra += f" · {pace}"
                self.status_label.configure(
                    text=f"Typing… {idx}/{total} ({idx / total:.0%}){extra}")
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
    app = KeymeleonApp()
    app.mainloop()


if __name__ == "__main__":
    main()
