"""A CLI's own window inside the right pane of agent-top: a process on a pty, and a model of the screen it draws.

This is a security boundary. What the process writes ends here: it only changes cells, a cell only ever holds printable
characters, and everything that is not understood (titles, OSC 52 clipboard, images, modes) is dropped. Nothing of it is
passed on to the real terminal. POSIX only: Windows has no pty in the stdlib.
"""

from __future__ import annotations

import codecs
import contextlib
import os
import re
import signal
import subprocess
import sys
import time
import unicodedata
from functools import lru_cache

from agent_system.observe import chat

Cell = tuple[str, str]  # text ("" = right half of the wide character before it), style
# styles are "" or "pty FG BG FLAGS": a colour is "-" (default), 0..255 or #rrggbb; `_wintui.child_colours` reads them
BLANK: Cell = (" ", "")
MAX_STRING = 4096  # what is kept of an OSC or DCS string; the rest is only skipped
FG, BG = "f8f8/f8f8/f2f2", "2828/2a2a/3636"  # what a CLI is told that asks for our colours
_DROP = ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp")
_LINES = dict(zip("`afgjklmnopqrstuvwxyz{|}~", "◆▒°±┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·", strict=True))  # DEC special graphics
_TOKEN = re.compile(
    r"(?P<text>[^\x00-\x1f\x7f-\x9f]+)|\x1b\[(?P<par>[0-?]*)(?P<mid>[ -/]*)(?P<csi>[@-~])|\x1b(?P<str>[\]PX^_])"
    r"|\x1b(?P<esci>[ -/]*)(?P<esc>[0-OQ-WYZ\\`-~])|(?P<ctl>[\x00-\x1a\x1c-\x1f\x7f-\x9f])"
)
_PARTIAL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*|[ -/]*)\Z")
_STRING_END = re.compile(r"\x07|\x1b|\x18|\x1a")
_FLAGS = {1: "b", 2: "d", 3: "i", 4: "u", 7: "r", 8: "h"}
_OFF = {22: "bd", 23: "i", 24: "u", 27: "r", 28: "h"}


@lru_cache(maxsize=4096)
def _cells(ch: str) -> int:
    """Cells of one character: 0 = it joins the one before, -1 = it is not shown."""
    kind = unicodedata.category(ch)
    if kind in _DROP or "\ufe00" <= ch <= "\ufe0f":
        return -1
    if kind in ("Mn", "Me"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in "WF" else 1


class Screen:
    """Just enough of an xterm for claude, codex, opencode and the editors they start."""

    def __init__(self, rows: int, cols: int) -> None:
        self.rows, self.cols = max(2, rows), max(2, cols)
        self.reply = b""  # answers to queries, for the process
        self._decode = codecs.getincrementaldecoder("utf-8")("replace")
        self._reset()

    def _reset(self) -> None:
        self.grid = self._empty()
        self.other: list[list[Cell]] | None = None  # the main screen while the alternate one is shown
        self.y = self.x = 0
        self.top, self.bottom = 0, self.rows - 1
        self.wrap = False  # the last column was written: the next character starts a new line
        self.fg = self.bg = "-"
        self.flags = ""
        self.pen = ""
        self.saved: dict[bool, tuple[int, int, str, str, str]] = {}
        self.modes: set[int] = {7, 25}
        self.insert = False
        self.sets, self.shift = ["B", "B"], 0
        self._held = ""  # an escape sequence that is not complete yet
        self._string: list[str] | None = None  # its kind, and what is kept of it

    def _empty(self) -> list[list[Cell]]:
        return [[BLANK] * self.cols for _ in range(self.rows)]

    def resize(self, rows: int, cols: int) -> None:
        rows, cols = max(2, rows), max(2, cols)
        cut = max(0, self.y - rows + 1)  # the line with the cursor stays
        for g in (self.grid, self.other):
            if g is None:
                continue
            del g[:cut]
            del g[rows:]
            for row in g:
                if len(row) > cols and row[cols][0] == "":
                    row[cols - 1] = BLANK
                del row[cols:]
                row += [BLANK] * (cols - len(row))
            g += [[BLANK] * cols for _ in range(rows - len(g))]
        self.rows, self.cols = rows, cols
        self.y, self.x, self.wrap = min(self.y - cut, rows - 1), min(self.x, cols - 1), False
        self.top, self.bottom = 0, rows - 1

    def feed(self, data: bytes) -> None:
        text = self._held + self._decode.decode(data)
        self._held = ""
        at = 0
        while at < len(text):
            if self._string is not None:
                m = _STRING_END.search(text, at)
                self._string[1] += text[at : m.start() if m else len(text)][: MAX_STRING - len(self._string[1])]
                if not m:
                    return
                if m[0] == "\x1b" and m.end() == len(text):  # is it the end, or a new sequence?
                    self._held = "\x1b"
                    return
                (kind, body), self._string = self._string, None
                at = m.end()
                if m[0] == "\x1b":
                    if text[at] != "\\":
                        at -= 1
                        continue
                    at += 1
                if m[0] in "\x07\x1b":
                    self._command(kind, body)
                continue
            m = _TOKEN.match(text, at)
            if not m:
                if _PARTIAL.match(text, at) and len(text) - at < 256:
                    self._held = text[at:]
                    return
                at = m2.end() if (m2 := re.compile(r"\x1b\[?[ -?]*").match(text, at)) else at + 1  # not a sequence: dropped
                continue
            at = m.end()
            if m["text"]:
                self._print(m["text"])
            elif m["csi"]:
                self._csi(m["par"], m["mid"], m["csi"])
            elif m["str"]:
                self._string = [m["str"], ""]
            elif m["esc"]:
                self._esc(m["esci"], m["esc"])
            else:
                self._control(m["ctl"])

    # -- text --

    def _print(self, text: str) -> None:
        if self.sets[self.shift] == "0":
            text = "".join(_LINES.get(ch, ch) for ch in text)
        for ch in text:
            n = 1 if " " <= ch <= "~" else _cells(ch)
            if n < 0:
                continue
            if n == 0:
                x = self.x if self.wrap else self.x - 1
                if x > 0 and self.grid[self.y][x][0] == "":
                    x -= 1
                if x >= 0 and 0 < len(self.grid[self.y][x][0]) < 4:
                    was = self.grid[self.y][x]
                    self.grid[self.y][x] = (was[0] + ch, was[1])
                continue
            if self.wrap or self.x + n > self.cols:
                if 7 in self.modes:
                    self.x = 0
                    self._down()
                else:
                    self.x = self.cols - n
                self.wrap = False
            row = self.grid[self.y]
            if self.insert:
                self._blank_half(row, self.x)
                self._blank_half(row, self.cols - n)
                row[self.x : self.x] = [BLANK] * n
                del row[self.cols :]
            self._blank_half(row, self.x)
            self._blank_half(row, self.x + n)
            row[self.x] = (ch, self.pen)
            if n == 2:
                row[self.x + 1] = ("", self.pen)
            self.x += n
            if self.x >= self.cols:
                self.x, self.wrap = self.cols - 1, True

    @staticmethod
    def _blank_half(row: list[Cell], x: int) -> None:
        """A wide character that is cut at x leaves two blanks, never half of itself."""
        if 0 < x < len(row) and row[x][0] == "":
            row[x - 1], row[x] = (" ", row[x - 1][1]), (" ", row[x][1])

    def _control(self, c: str) -> None:
        if c == "\r":
            self.x, self.wrap = 0, False
        elif c in "\n\x0b\x0c":
            self._down()
        elif c == "\b":
            self.x, self.wrap = max(0, self.x - 1), False
        elif c == "\t":
            self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
        elif c in "\x0e\x0f":
            self.shift = int(c == "\x0e")

    def _down(self) -> None:
        self.wrap = False
        if self.y == self.bottom:
            self._scroll(self.top, 1)
        elif self.y < self.rows - 1:
            self.y += 1

    def _scroll(self, top: int, n: int) -> None:
        """The lines top..bottom of the region go up by n, or down if n is negative."""
        size = self.bottom - top + 1
        if size <= 0:
            return
        fresh = [self._void() for _ in range(min(abs(n), size))]
        part = self.grid[top : self.bottom + 1]
        self.grid[top : self.bottom + 1] = part[n:] + fresh if n > 0 else fresh + part[: size - len(fresh)]

    def _void(self) -> list[Cell]:
        return [self._space()] * self.cols

    def _space(self) -> Cell:
        """Erased cells keep the background, not the rest."""
        return (" ", f"pty - {self.bg} " if self.bg != "-" else "")

    # -- sequences --

    def _esc(self, mid: str, c: str) -> None:
        if mid in ("(", ")"):
            self.sets[mid == ")"] = c
        elif mid:
            return
        elif c == "7":
            self._save()
        elif c == "8":
            self._restore()
        elif c in "DE":
            self.x = 0 if c == "E" else self.x
            self._down()
        elif c == "M":
            self.wrap = False
            if self.y == self.top:
                self._scroll(self.top, -1)
            else:
                self.y = max(0, self.y - 1)
        elif c == "c":
            self._reset()

    def _save(self) -> None:
        self.saved[self.other is not None] = (self.y, self.x, self.fg, self.bg, self.flags)

    def _restore(self) -> None:
        y, x, self.fg, self.bg, self.flags = self.saved.get(self.other is not None, (0, 0, "-", "-", ""))
        self.y, self.x, self.wrap = min(y, self.rows - 1), min(x, self.cols - 1), False
        self._style()

    def _command(self, kind: str, body: str) -> None:
        """Of all strings only the question for our colours is answered. OSC 52 (clipboard) and titles end here."""
        if kind == "]" and body in ("10;?", "11;?"):
            self._say(f"\x1b]{body[:2]};rgb:{FG if body[1] == '0' else BG}\x1b\\")

    def _say(self, text: str) -> None:
        if len(self.reply) < 4096:  # a process that asks without reading gets no more
            self.reply += text.encode()

    def _csi(self, par: str, mid: str, c: str) -> None:
        mark = par[:1] if par[:1] in "<=>?" else ""
        if c == "m" and not mark and not mid:
            self._sgr(par)
            return
        nums = [min(int(p), 9999) if p.isdigit() and len(p) < 6 else 0 for p in par[len(mark) :].replace(":", ";").split(";")]
        if mid:
            if mid == "$" and c == "p" and mark == "?":
                self._say(f"\x1b[?{nums[0]};0$y")
            return
        if mark == "?" and c in "hl":
            for n in nums:
                self._mode(n, c == "h")
        elif mark == "?" and c == "n" and nums[0] == 6:
            self._say(f"\x1b[?{self.y + 1};{self.x + 1}R")
        elif mark == ">" and c == "c":
            self._say("\x1b[>0;0;0c")
        elif not mark:
            self._plain(c, nums)

    def _plain(self, c: str, nums: list[int]) -> None:
        n = max(1, nums[0])
        row = self.grid[self.y]
        if c in "ABCDEFGHade`f":
            self.wrap = False
            up = self.top if self.y >= self.top else 0
            down = self.bottom if self.y <= self.bottom else self.rows - 1
            if c in "AF":
                self.y = max(up, self.y - n)
            elif c in "BEe":
                self.y = min(down, self.y + n)
            elif c in "Ca":
                self.x = min(self.cols - 1, self.x + n)
            elif c == "D":
                self.x = max(0, self.x - n)
            elif c in "Hfd":
                first, last = (self.top, self.bottom) if 6 in self.modes else (0, self.rows - 1)
                self.y = min(last, first + n - 1)
                if c != "d":
                    self.x = min(self.cols, max(1, nums[1] if len(nums) > 1 else 1)) - 1
            if c in "EF":
                self.x = 0
            elif c in "G`":
                self.x = min(self.cols, n) - 1
        elif c == "J":
            if nums[0] == 0:
                self._erase(row, self.x, self.cols)
                self.grid[self.y + 1 :] = [self._void() for _ in range(self.rows - self.y - 1)]
            elif nums[0] == 1:
                self._erase(row, 0, self.x + 1)
                self.grid[: self.y] = [self._void() for _ in range(self.y)]
            elif nums[0] == 2:
                self.grid[:] = [self._void() for _ in range(self.rows)]
        elif c == "K":
            self._erase(row, 0 if nums[0] else self.x, self.x + 1 if nums[0] == 1 else self.cols)
            self.wrap = False
        elif c == "X":
            self._erase(row, self.x, min(self.cols, self.x + n))
        elif c in "P@":
            n = min(n, self.cols - self.x)
            self._blank_half(row, self.x)
            if c == "P":
                self._blank_half(row, self.x + n)
                del row[self.x : self.x + n]
                row += [self._space()] * n
            else:
                self._blank_half(row, self.cols - n)
                row[self.x : self.x] = [self._space()] * n
                del row[self.cols :]
            self.wrap = False
        elif c in "LM":
            if self.top <= self.y <= self.bottom:
                self._scroll(self.y, n if c == "M" else -n)
                self.x, self.wrap = 0, False
        elif c in "ST":
            self._scroll(self.top, n if c == "S" else -n)
        elif c == "r":
            top, bottom = n - 1, min(self.rows, nums[1] if len(nums) > 1 and nums[1] else self.rows) - 1
            if top < bottom:
                self.top, self.bottom = top, bottom
                self.y, self.x, self.wrap = top if 6 in self.modes else 0, 0, False
        elif c == "b":
            x = self.x if self.wrap else self.x - 1
            if x >= 0 and row[x][0]:
                self._print(row[x][0][0] * min(n, self.cols))
        elif c == "s":
            self._save()
        elif c == "u":
            self._restore()
        elif c in "hl" and nums[0] == 4:
            self.insert = c == "h"
        elif c == "n":
            self._say("\x1b[0n" if nums[0] == 5 else f"\x1b[{self.y + 1};{self.x + 1}R" if nums[0] == 6 else "")
        elif c == "c" and nums[0] == 0:
            self._say("\x1b[?62;22c")
        elif c == "t" and nums[0] == 18:
            self._say(f"\x1b[8;{self.rows};{self.cols}t")

    def _erase(self, row: list[Cell], a: int, b: int) -> None:
        self._blank_half(row, a)
        self._blank_half(row, b)
        row[a:b] = [self._space()] * (b - a)

    def _mode(self, n: int, on: bool) -> None:
        if n in (47, 1047, 1049):
            if on == (self.other is not None):
                return
            if on:
                if n == 1049:
                    self._save()
                self.other, self.grid = self.grid, self._empty()
            else:
                assert self.other is not None
                self.grid, self.other = self.other, None
                if n == 1049:
                    self._restore()
            self.top, self.bottom, self.wrap = 0, self.rows - 1, False
        elif n == 1048:
            self._save() if on else self._restore()
        elif on:
            self.modes.add(n)
            if len(self.modes) > 200:
                self.modes = {7, 25}
        else:
            self.modes.discard(n)
        if n == 6:
            self.y, self.x, self.wrap = self.top if on else 0, 0, False

    def _sgr(self, par: str) -> None:
        groups = [[int(v) if v.isdigit() and len(v) < 6 else 0 for v in p.split(":")] for p in par.split(";")]
        i = 0
        while i < len(groups):
            g = groups[i]
            n = g[0]
            i += 1
            if n in (38, 48, 58):
                if len(g) > 1:  # 38:2::R:G:B, 38:2:R:G:B or 38:5:N
                    v = [g[1], *(g[-3:] if g[1] == 2 else g[2:3])]
                else:
                    kind = groups[i][0] if i < len(groups) else 0
                    size = {2: 4, 5: 2}.get(kind, 1)
                    v = [x[0] for x in groups[i : i + size]]
                    i += size
                colour = ""
                if len(v) == 4 and v[0] == 2:
                    colour = "#" + "".join(f"{min(x, 255):02x}" for x in v[1:])
                elif len(v) == 2 and v[0] == 5:
                    colour = str(min(v[1], 255))
                if colour and n == 38:
                    self.fg = colour
                elif colour and n == 48:
                    self.bg = colour
            elif n == 0:
                self.fg = self.bg = "-"
                self.flags = ""
            elif n == 4 and len(g) > 1 and g[1] == 0:
                self.flags = self.flags.replace("u", "")
            elif n in _FLAGS:
                self.flags = "".join(sorted({*self.flags, _FLAGS[n]}))
            elif n in _OFF:
                self.flags = "".join(f for f in self.flags if f not in _OFF[n])
            elif 30 <= n <= 37 or 90 <= n <= 97:
                self.fg = str(n - 30 if n < 90 else n - 82)
            elif 40 <= n <= 47 or 100 <= n <= 107:
                self.bg = str(n - 40 if n < 100 else n - 92)
            elif n == 39:
                self.fg = "-"
            elif n == 49:
                self.bg = "-"
        self._style()

    def _style(self) -> None:
        self.pen = f"pty {self.fg} {self.bg} {self.flags}" if self.flags or self.fg != "-" or self.bg != "-" else ""

    # -- for the board --

    def runs(self, y: int) -> list[Cell]:
        """Row y as pieces of one style each."""
        out: list[Cell] = []
        for text, style in self.grid[y]:
            if out and out[-1][1] == style:
                out[-1] = (out[-1][0] + text, style)
            else:
                out.append((text, style))
        return out

    def last(self) -> int:
        """The last row with something on it, or with the cursor."""
        return max([self.y, *(y for y, row in enumerate(self.grid) if any(c != BLANK for c in row))])

    def said(self) -> str:
        """Its last line of text."""
        lines = ("".join(t for t, _ in row).strip() for row in reversed(self.grid))
        return next((ln for ln in lines if ln), "")


# what must not lead the CLI to believe it talks to the outer terminal and may use its extras
_OUTER = (
    "TERM_PROGRAM",
    "KITTY_",
    "WEZTERM_",
    "GHOSTTY_",
    "ITERM_",
    "VTE_",
    "TMUX",
    "STY",
    "ZELLIJ",
    "KONSOLE_",
    "ALACRITTY_",
    "COLORTERM",
)
_CTTY = "import fcntl, os, sys, termios; fcntl.ioctl(0, termios.TIOCSCTTY, 0); os.execv(sys.argv[1], sys.argv[1:])"
_MOUSE = re.compile(r"\x1b\[<(\d+);(\d+);(\d+)([Mm])|\x1b\[M(?s:...)")
_CUT = re.compile(r"\x1b(?:\[(?:2(?:0[01]?)?)?)?\Z")
BACK = "\x1d"  # ^]
PUMP_SECS = 0.05
MAX_REPLY = 65_536


class Pane:
    """One CLI on a pty of its own, as leader of its own session and process group."""

    def __init__(self, argv: list[str], cwd: str, env: dict[str, str], rows: int, cols: int) -> None:
        """OSError if it cannot be started."""
        import pty

        argv = chat.resolve(argv)
        if not os.path.isabs(argv[0]):
            raise FileNotFoundError(2, "not found on PATH")
        env = {k: v for k, v in env.items() if not k.startswith(_OUTER)} | {"TERM": "xterm-256color"}
        self.screen = Screen(rows, cols)
        self.at = (0, 0)  # where its first cell is drawn, for the mouse
        self.shown = True
        self.fd, slave = pty.openpty()
        try:
            self._winsize()
            self._no_suspend(slave)
            os.set_blocking(self.fd, False)
            # a controlling terminal without preexec_fn, which is unsafe here: this process has threads
            helper = [sys.executable, "-I", "-S", "-c", _CTTY, *argv]
            self.proc = subprocess.Popen(helper, cwd=cwd, env=env, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        except BaseException:
            os.close(self.fd)
            raise
        finally:
            os.close(slave)
        self.stop_at = 0.0
        self.paste = False
        self._held = ""
        self.closed = False  # it is always "readable" then: do not wait for it
        self._out = b""

    def _winsize(self) -> None:
        import termios

        termios.tcsetwinsize(self.fd, (self.screen.rows, self.screen.cols))

    @staticmethod
    def _no_suspend(slave: int) -> None:
        """No key suspends the CLI: there is no shell here that could wake it. macOS has a second such key, Ctrl+Y."""
        import termios

        off = os.fpathconf(slave, "PC_VDISABLE")
        mode = termios.tcgetattr(slave)
        mode[6][termios.VSUSP] = bytes([off & 255])
        if sys.platform == "darwin":
            mode[6][getattr(termios, "VDSUSP", 11)] = bytes([off & 255])
        termios.tcsetattr(slave, termios.TCSANOW, mode)

    def resize(self, rows: int, cols: int) -> None:
        if (max(2, rows), max(2, cols)) != (self.screen.rows, self.screen.cols) and self.fd >= 0:
            self.screen.resize(rows, cols)
            self._winsize()

    def keys(self, text: str) -> str | None:
        """Send what was typed, up to Ctrl+]. Returns what came after that key, None without it."""
        rest = None
        out = ""
        text, self._held = self._held + text, ""
        if m := _CUT.search(text):  # a marker cut by the end of a read; a lone Esc is held only inside a paste
            last = self.paste if (at := max(text.rfind("\x1b[200~"), text.rfind("\x1b[201~"))) < 0 else text[at + 4] == "0"
            if last or len(m[0]) > 2:
                text, self._held = text[: m.start()], m[0]
        parts = re.split(r"(\x1b\[20[01]~|\x1d)", text)
        for i, part in enumerate(parts):
            if part in ("\x1b[200~", "\x1b[201~"):
                self.paste = part[4] == "0"
                part = part if 2004 in self.screen.modes else ""
            elif part == BACK and not self.paste:
                rest, self._held = "".join(parts[i + 1 :]) + self._held, ""
                break
            elif not self.paste:
                part = _MOUSE.sub(self._mouse, part).replace("\x1a", "")  # claude suspends itself on Ctrl+Z, and no shell wakes it
                if 1 in self.screen.modes:
                    part = re.sub(r"\x1b\[([ABCDHF])", "\x1bO\\1", part)
            out += part
        self._out += out.encode("utf-8", "replace")
        self._write()
        return rest

    def _mouse(self, m: re.Match[str]) -> str:
        y, x = (int(m[3]) - self.at[0], int(m[2]) - self.at[1]) if m[1] else (0, 0)
        inside = 1 <= y <= self.screen.rows and 1 <= x <= self.screen.cols
        if inside and 1006 in self.screen.modes and self.screen.modes & {1000, 1002, 1003}:
            return f"\x1b[<{m[1]};{x};{y}{m[4]}"
        return ""

    def _write(self) -> None:
        if self._out and self.fd >= 0:
            with contextlib.suppress(OSError):  # full: the rest goes later; or it is gone, which `pump` sees
                self._out = self._out[os.write(self.fd, self._out[:65536]) :]

    def pump(self) -> bool:
        """Read what it drew. True if there was something."""
        got = 0
        end = time.monotonic() + PUMP_SECS
        while self.fd >= 0 and time.monotonic() < end:  # the keys are not kept waiting by a flood
            try:
                data = os.read(self.fd, 4096)
            except BlockingIOError:
                break
            except OSError:
                data = b""
            self.closed = not data  # nobody has the terminal open; that may change
            if not data:
                break
            got += len(data)
            self.screen.feed(data)
        if len(self._out) < MAX_REPLY:  # a process that asks and never reads gets no more answers
            self._out += self.screen.reply
        self.screen.reply = b""
        self._write()
        if self.stop_at and time.monotonic() > self.stop_at:
            self._signal(signal.SIGKILL)
        return got > 0

    def ended(self) -> bool:
        """True once it has exited; what it left running in its group is killed then."""
        if self.fd < 0:
            return True
        chat._end_group(self.proc)
        if self.proc.poll() is None:
            return False
        self.pump()
        os.close(self.fd)
        self.fd = -1
        return True

    def stop(self, secs: float) -> None:
        """Ask it to exit; it is killed after `secs`."""
        if self.stop_at:
            self.stop_at = min(self.stop_at, time.monotonic() + secs)
            return
        self.stop_at = time.monotonic() + secs
        self._signal(signal.SIGTERM)

    def _signal(self, sig: int) -> None:
        if self.fd >= 0 and self.proc.returncode is None:
            with contextlib.suppress(OSError):
                os.killpg(self.proc.pid, sig)
