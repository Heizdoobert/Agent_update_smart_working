"""The colours of the agent-top TUI (Catppuccin Mocha), and what it needs only on Windows (PDCurses through windows-curses)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from functools import lru_cache
from typing import Any


def keypad(curses: Any) -> dict[int, str]:
    """PDCurses gives the numeric keypad, and Enter with Ctrl or Shift, key codes of their own."""
    names = {"PADENTER": "ENTER", "PADSLASH": "/", "PADSTAR": "*", "PADMINUS": "-", "PADPLUS": "+"}
    names["ALT_P"] = "TUNE"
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


def forget_colours(scr: Any, other: int, base: int) -> None:
    """After another program had the screen. PDCurses writes a colour only where it differs from the last one it wrote,
    and Windows Terminal has dropped that one by then: every cell up to the first change kept the terminal's own
    background. So end one frame on another background; the next one then has to name its own."""
    scr.bkgd(" ", other)
    scr.clear()
    scr.refresh()
    scr.bkgd(" ", base)


# One meaning, one colour, on neutral greys: first the backgrounds ("sel" a selected row, "gate" a question) and the greys
# of text and frames, then the states and the roles of the team. All else is white or grey. A state or a role that has to be
# found at a glance is dark text on its colour: the "_chip" styles.
PALETTE = {
    "bg": 0x161616,
    "line": 0x2C2C2C,
    "sel": 0x393939,
    "gate": 0x332A12,
    "fg": 0xF2F2F2,
    "comment": 0xB4B4B4,
    "border": 0x808080,
    "dark": 0x5A5A5A,
    "gold": 0xFFE03A,
    "red": 0xFF7A73,
    "green": 0x3FE06A,
    "run": 0x4DE3FF,
    "sup": 0xC58CFF,
    "cos": 0xFF85C8,
    "lead": 0x6CA8FF,
    "build": 0xFF9F43,
    "qa": 0x2CCFB0,
    "res": 0xD6B98C,
    "egg": 0xC3A3C3,
}
# where the closest of the 256 colours is not the best one: a red that is no orange, a darker gate
_X256 = {"red": 210, "gate": 235}
# the colour of a role by its names, the same on every screen
ROLE = {"Supervisor": "sup", "Dr. Eggbot": "egg", "Chief of Staff": "cos", "Engineering Lead": "lead", "Researcher": "res"}
ROLE |= {"Engineer / Builder": "build", "Independent Reviewer": "qa"}
ROLE |= {"Eggbot": "egg", "CoS": "cos", "Eng Lead": "lead", "Builder": "build", "QA Reviewer": "qa"}
# the colour of a state, the same on every screen; yellow ("gold") only for what the user has to act on
BUSY = "run"
GOOD = "green"
BAD = "red"
NEEDS = "gold"
OF_STATE = {"running": BUSY, "done": GOOD, "failed": BAD, "needs": NEEDS}  # of a job, task or part
# style name -> colour, bold; every name also comes as name_row and name_bar
_STYLES = {
    "": ("fg", False),
    "dim": ("comment", False),
    "dark": ("dark", False),
    "border": ("border", False),
    "b": ("fg", True),
    "bold": ("fg", True),
    "hi": ("fg", True),
    "fail": ("red", True),
    "code": ("fg", False),
    "active": ("fg", True),  # the frame of the active card; bold, so it shows without colour
    # titles, hints and marks, which tell no state and no role
    **{n + b: ("fg", bool(b)) for n in ("pink", "yel", "cyan", "orange", "cost") for b in ("", "b")},
    **{n + b: ("comment", bool(b)) for n in ("purple", "model", "folder") for b in ("", "b")},
    "purpleb": ("fg", True),
    **{n + b: (n, bool(b)) for n in (*PALETTE,)[5:] if n not in ("border", "dark") for b in ("", "b")},
}
_ON_GATE = ("", "bold", "comment", "gold", "goldb", "green", "red")


def true_colour() -> Callable[[], None]:
    """Call before curses starts, and what it returns right after: curses then reads a copy of the terminal's description
    that takes RGB values as colour numbers, if the terminal says it can (COLORTERM). Nothing in the terminal is
    redefined, and the children get the old environment."""
    old = {k: os.environ.get(k) for k in ("TERM", "TERMINFO")}
    name, able = old["TERM"] or "", os.environ.get("COLORTERM") in ("truecolor", "24bit")
    if sys.platform == "win32" or not able or not name.endswith("-256color") or not (shutil.which("tic") and shutil.which("infocmp")):
        return lambda: None
    folder = tempfile.mkdtemp(prefix="agent-top-")

    def back() -> None:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(folder, ignore_errors=True)

    try:
        text = subprocess.run(["infocmp", "-1", "-x", name], capture_output=True, text=True, timeout=5, check=True).stdout
        drop = ("ccc", "initc", "oc", "colors", "pairs", "setaf", "setab", "RGB")
        lines = [ln for ln in text.split("\n") if ln.strip() and not ln.startswith("#")]
        lines = [ln for ln in lines if ln.strip(" \t,").split("=")[0].split("#")[0] not in drop]
        rgb = "%p1%{65536}%/%d;%p1%{256}%/%{255}%&%d;%p1%{255}%&%dm"
        more = ("RGB", "colors#0x1000000", "pairs#0x7fff", f"setaf=\\E[38;2;{rgb}", f"setab=\\E[48;2;{rgb}")
        source = "\n".join([*lines, *(f"\t{x}," for x in more)]) + "\n"
        subprocess.run(["tic", "-x", "-o", folder, "-"], input=source, capture_output=True, text=True, timeout=5, check=True)
        os.environ["TERMINFO"] = folder
    except (OSError, subprocess.SubprocessError):
        pass  # then it is the closest of 256 colours
    return back


@lru_cache(maxsize=4096)
def _nearest(rgb: int) -> int:
    """The closest of the 240 fixed colours of the 256-colour table (cube and grey ramp)."""
    levels = (0, 95, 135, 175, 215, 255)
    table = [(16 + 36 * r + 6 * g + b, (levels[r], levels[g], levels[b])) for r in range(6) for g in range(6) for b in range(6)]
    table += [(232 + i, (8 + 10 * i,) * 3) for i in range(24)]
    want = (rgb >> 16, rgb >> 8 & 255, rgb & 255)
    return min(table, key=lambda t: sum((a - b) ** 2 for a, b in zip(t[1], want, strict=True)))[0]


# the first 16 colours, for a child on a terminal that takes RGB values only
_FIRST: tuple[int, ...] = (0x45475A, 0xF38BA8, 0xA6E3A1, 0xF9E2AF, 0x89B4FA, 0xF5C2E7, 0x94E2D5, 0xBAC2DE)
_FIRST += (0x6C7086, 0xF38BA8, 0xA6E3A1, 0xF9E2AF, 0x89B4FA, 0xF5C2E7, 0x94E2D5, 0xCDD6F4)


def child_colours(curses: Any) -> Callable[[str], int]:
    """Curses attributes for the styles of `_wpane.Screen`, in the colours this terminal has."""
    if not curses.has_colors():
        return lambda style: _flags(curses, style.split(" ")[3]) if style.startswith("pty ") else 0
    number = _numbers(curses)
    first = 96 if curses.COLORS >= 256 else 48  # `theme` has the lower ones
    last = min(curses.COLOR_PAIRS, 256) - 1  # a pair above 255 does not fit an attribute
    pairs: dict[tuple[int, int], int] = {}

    def colour(text: str, default: str) -> int:
        if text == "-":
            return number[default]
        rgb = int(text[1:], 16) if text[0] == "#" else None
        if curses.COLORS > 0xFFFF:
            n = int(text) if rgb is None else 0
            return rgb if rgb is not None else _rgb(n) if n > 15 else _FIRST[n]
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
    """A colour number for every name of the palette: defined exactly if the console allows it, else the closest one."""
    if curses.COLORS > 0xFFFF:
        return dict(PALETTE)
    if curses.COLORS >= 256:
        if sys.platform == "win32" and curses.can_change_color():  # elsewhere the terminal would keep our palette after a crash
            # from 16 up: the user's 16 colours stay as they are. It is also the only way that works when Windows
            # Terminal is the default terminal: there a redefined colour below 16 is not shown.
            try:
                for n, rgb in enumerate(PALETTE.values(), 16):
                    curses.init_color(n, *(round(c * 1000 / 255) for c in (rgb >> 16, rgb >> 8 & 255, rgb & 255)))
                return {name: n for n, name in enumerate(PALETTE, 16)}
            except curses.error:
                pass
        return {name: _X256.get(name) or _nearest(rgb) for name, rgb in PALETTE.items()}
    eight = {"bg": curses.COLOR_BLACK, "gate": curses.COLOR_BLACK, "line": curses.COLOR_BLUE, "sel": curses.COLOR_BLUE}
    eight["run"] = curses.COLOR_CYAN
    eight |= {"gold": curses.COLOR_YELLOW, "red": curses.COLOR_RED, "green": curses.COLOR_GREEN}
    eight |= dict.fromkeys(ROLE.values(), curses.COLOR_MAGENTA)  # too few to tell the roles apart
    return {name: eight.get(name, curses.COLOR_WHITE) for name in PALETTE}


def theme(curses: Any) -> dict[str, int]:
    """The styles of run_tui's palette() in this palette, plus those of the hub. Call after start_color."""
    if not curses.has_colors():
        dim, rev, bold = curses.A_DIM, curses.A_REVERSE, curses.A_BOLD
        # cyan is the frame of the panel that has the keys: many of these terminals have no dim for the others
        plain = {k: bold if b else dim if c in ("comment", "dark", "border") else 0 for k, (c, b) in _STYLES.items()}
        plain["base"] = 0
        st = {k + s: a | f for k, a in plain.items() for s, f in (("", 0), ("_bar", 0), ("_gate", 0), ("_row", rev), ("_sel", rev | bold))}
        st |= {f"{k}_chip{s}": rev | bold for k in _STYLES for s in ("", "_row", "_sel")}
        return {**st, "badge": rev, "tab": rev}
    number = _numbers(curses)
    # PDCurses makes bold by setting bit 8 of the colour number: with 256 colours that is another colour altogether
    bold = curses.A_BOLD if curses.COLORS < 256 or sys.platform != "win32" else 0
    pairs: dict[tuple[int, int], int] = {}

    def pair(fg: str, bg: str) -> int:
        if curses.COLORS < 256 and bg in ("line", "sel"):  # a blue row: cyan and magenta cannot be read on it
            fg = "fg"
        key = number[fg], number[bg]
        if key not in pairs:
            pairs[key] = len(pairs) + 1
            curses.init_pair(pairs[key], *key)
        return int(curses.color_pair(pairs[key]))

    st = {}
    for name, (colour, b) in _STYLES.items():
        for suffix, bg in (("", "bg"), ("_row", "line"), ("_bar", "line"), ("_sel", "sel")):
            st[name + suffix] = pair(colour, bg) | (bold if b else 0)
    for name in ("comment", *(*PALETTE,)[8:]):
        for bg in ("", "_row", "_sel"):
            # with 8 colours bold black is dark grey on some consoles
            st[f"{name}_chip{bg}"] = pair("bg", name) | (bold if curses.COLORS >= 256 else 0)
    st["code"] = pair("fg", "line")
    for name in _ON_GATE:
        st[f"{name}_gate"] = pair(_STYLES[name][0], "gate") | (bold if _STYLES[name][1] else 0)
    return {
        **st,
        "badge": pair("bg", "fg") | bold,
        "tab": pair("bg", "fg") | bold,
        "base_sel": pair("fg", "sel"),
        "base_gate": pair("fg", "gate"),
        "base_row": pair("fg", "line"),
        "base_bar": pair("fg", "line"),
    }
