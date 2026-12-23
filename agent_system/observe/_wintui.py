"""The Dracula theme of the agent-top TUI, and what it needs only on Windows (PDCurses through windows-curses)."""

from __future__ import annotations

import sys
from collections.abc import Callable
from functools import lru_cache
from typing import Any


def keypad(curses: Any) -> dict[int, str]:
    """PDCurses gives the numeric keypad, and Enter with Ctrl or Shift, key codes of their own."""
    names = {"PADENTER": "ENTER", "PADSLASH": "/", "PADSTAR": "*", "PADMINUS": "-", "PADPLUS": "+"}
    names |= {"CTL_ENTER": "\n", "CTL_PADENTER": "\n", "SHF_PADENTER": "\n"}
    return {getattr(curses, k): v for k, v in names.items() if hasattr(curses, k)}


def mark_paste(keys: list[str]) -> list[str]:
    """No bracketed paste on Windows: more input right after an Enter, in one read, is a paste, not a send."""
    if any(k in ("\r", "\n") for k in keys[:-1]):
        return ["\x1b", *"[200~", *keys, "\x1b", *"[201~"]
    return keys


def window_size() -> tuple[int, int] | None:
    """Rows and columns of the console window as it is now (not of its buffer), or None without a console."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("size", wintypes._COORD), ("cursor", wintypes._COORD), ("attr", wintypes.WORD)]
        _fields_ += [("window", wintypes.SMALL_RECT), ("largest", wintypes._COORD)]

    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateFileW.restype = wintypes.HANDLE
    # a handle of the buffer that is shown now: curses may have made a buffer of its own
    out = wintypes.HANDLE(kernel.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None))
    info = Info()
    ok = kernel.GetConsoleScreenBufferInfo(out, ctypes.byref(info))
    kernel.CloseHandle(out)
    if not ok:
        return None
    return info.window.Bottom - info.window.Top + 1, info.window.Right - info.window.Left + 1


def resized(curses: Any, scr: Any) -> bool:
    """Make curses the size of the window if it is not; True if it was not. A safeguard beside KEY_RESIZE: if that one
    event is lost (something else read or flushed the console's input), nothing else would ever correct the size. It
    does not make a repaint faster, which in some consoles takes seconds."""
    size = window_size()
    if size is None or size == scr.getmaxyx():
        return False
    before = scr.getmaxyx()
    try:
        curses.resize_term(0, 0)
    except curses.error:
        return False  # tried again at the next tick
    return bool(scr.getmaxyx() != before)  # no repaint every tick for a size curses will not take


# Dracula (draculatheme.com)
DRACULA = {
    "bg": 0x282A36,
    "line": 0x44475A,
    "fg": 0xF8F8F2,
    "comment": 0x6272A4,
    "cyan": 0x8BE9FD,
    "green": 0x50FA7B,
    "orange": 0xFFB86C,
    "pink": 0xFF79C6,
    "purple": 0xBD93F9,
    "red": 0xFF5555,
    "yellow": 0xF1FA8C,
}
# style name -> colour, bold; every name also comes as name_row and name_bar
_STYLES = {
    "": ("fg", False),
    "dim": ("comment", False),
    "dark": ("line", False),
    "b": ("fg", True),
    "bold": ("fg", True),
    "pink": ("pink", False),
    "pinkb": ("pink", True),
    "yel": ("yellow", False),
    "yelb": ("yellow", True),
    "hi": ("yellow", True),
    "fail": ("red", True),
    "code": ("cyan", False),
    **{n + b: (n, bool(b)) for n in ("green", "orange", "purple", "cyan", "red", "comment") for b in ("", "b")},
}


@lru_cache(maxsize=4096)
def _nearest(rgb: int) -> int:
    """The closest of the 240 fixed colours of the 256-colour table (cube and grey ramp)."""
    levels = (0, 95, 135, 175, 215, 255)
    table = [(16 + 36 * r + 6 * g + b, (levels[r], levels[g], levels[b])) for r in range(6) for g in range(6) for b in range(6)]
    table += [(232 + i, (8 + 10 * i,) * 3) for i in range(24)]
    want = (rgb >> 16, rgb >> 8 & 255, rgb & 255)
    return min(table, key=lambda t: sum((a - b) ** 2 for a, b in zip(t[1], want, strict=True)))[0]


def child_colours(curses: Any) -> Callable[[str], int]:
    """Curses attributes for the styles of `_wpane.Screen`, in the colours this terminal has."""
    if not curses.has_colors():
        return lambda style: _flags(curses, style.split(" ")[3]) if style.startswith("pty ") else 0
    number = _numbers(curses)
    first, last = 48, min(curses.COLOR_PAIRS, 256) - 1  # `theme` has the lower ones; a pair above 255 does not fit an attribute
    pairs: dict[tuple[int, int], int] = {}

    def colour(text: str, default: str) -> int:
        if text == "-":
            return number[default]
        rgb = int(text[1:], 16) if text[0] == "#" else None
        if curses.COLORS >= 256:
            return int(text) if rgb is None else _nearest(rgb)
        if rgb is None:
            n = int(text)
            if n < 16:
                return n % 8
            rgb = _rgb(n)
        return sum(bit for bit, shift in ((1, 16), (2, 8), (4, 0)) if (rgb >> shift & 255) > 110)

    def attribute(style: str) -> int:
        if not style.startswith("pty "):
            style = "pty - - "
        _, fg, bg, flags = style.split(" ")
        key = colour(fg, "fg"), colour(bg, "bg")
        if key not in pairs:
            if first + len(pairs) > last:
                if first > last:
                    return _flags(curses, flags)
                pairs.clear()  # start again: the whole screen is drawn anew each time
            pairs[key] = first + len(pairs)
            curses.init_pair(pairs[key], *key)
        return int(curses.color_pair(pairs[key])) | _flags(curses, flags)

    return attribute


def _flags(curses: Any, flags: str) -> int:
    known = {"b": curses.A_BOLD, "d": curses.A_DIM, "u": curses.A_UNDERLINE, "r": curses.A_REVERSE, "h": curses.A_INVIS}
    known["i"] = getattr(curses, "A_ITALIC", 0)
    return sum(known[f] for f in flags)


def _rgb(n: int) -> int:
    """Colour 16..255 of the 256-colour table."""
    if n >= 232:
        return (8 + 10 * (n - 232)) * 0x10101
    levels, n = (0, 95, 135, 175, 215, 255), n - 16
    return levels[n // 36] << 16 | levels[n // 6 % 6] << 8 | levels[n % 6]


def _numbers(curses: Any) -> dict[str, int]:
    """A colour number for every Dracula name: defined exactly if the console allows it, else the closest one."""
    if curses.COLORS >= 256:
        if sys.platform == "win32" and curses.can_change_color():  # elsewhere the terminal would keep our palette after a crash
            # from 16 up: the user's 16 colours stay as they are. It is also the only way that works when Windows
            # Terminal is the default terminal: there a redefined colour below 16 is not shown.
            try:
                for n, rgb in enumerate(DRACULA.values(), 16):
                    curses.init_color(n, *(round(c * 1000 / 255) for c in (rgb >> 16, rgb >> 8 & 255, rgb & 255)))
                return {name: n for n, name in enumerate(DRACULA, 16)}
            except curses.error:
                pass
        return {name: _nearest(rgb) for name, rgb in DRACULA.items()}
    blue, red, green = curses.COLOR_BLUE, curses.COLOR_RED, curses.COLOR_GREEN
    cyan, magenta, yellow, white = curses.COLOR_CYAN, curses.COLOR_MAGENTA, curses.COLOR_YELLOW, curses.COLOR_WHITE
    eight = (curses.COLOR_BLACK, blue, white, cyan, cyan, green, yellow, magenta, magenta, red, yellow)
    return dict(zip(DRACULA, eight, strict=True))


def theme(curses: Any) -> dict[str, int]:
    """The styles of run_tui's palette() in Dracula colours, plus those the Windows board uses. Call after start_color."""
    if not curses.has_colors():
        plain = {k: curses.A_BOLD if b else curses.A_DIM if c in ("comment", "line") else 0 for k, (c, b) in _STYLES.items()}
        st = {k + s: a for k, a in plain.items() for s in ("", "_row", "_bar")}
        return {**st, "badge": curses.A_REVERSE, "tab": curses.A_REVERSE, "base_row": 0, "base_bar": 0}
    number = _numbers(curses)
    # PDCurses makes bold by setting bit 8 of the colour number: with 256 colours that is another colour altogether
    bold = curses.A_BOLD if curses.COLORS < 256 or sys.platform != "win32" else 0
    pairs: dict[tuple[int, int], int] = {}

    def pair(fg: str, bg: str) -> int:
        key = number[fg], number[bg]
        if key not in pairs:
            pairs[key] = len(pairs) + 1
            curses.init_pair(pairs[key], *key)
        return int(curses.color_pair(pairs[key]))

    st = {}
    for name, (colour, b) in _STYLES.items():
        for suffix, bg in (("", "bg"), ("_row", "line"), ("_bar", "line")):
            fg = "comment" if colour == bg else colour  # a line drawn on the current line stays visible
            st[name + suffix] = pair(fg, bg) | (bold if b else 0)
    return {
        **st,
        "badge": pair("bg", "pink") | bold,
        "tab": pair("bg", "purple") | bold,
        "base_row": pair("fg", "line"),
        "base_bar": pair("fg", "line"),
    }
