"""Screen gate for agent-proposed memory, plus the human-tty helpers (F-7, GAP-10; r8 6.1a1, E-1, D-17).

``screen`` refuses text that is empty, longer than 4096 UTF-8 bytes, carries an
invisible or control character (TAB, LF and CR excepted), or looks like a prompt
injection. Its error message names the field and the reason, never the input.

``human_tty`` is a convenience check, NOT a control against a uid-1000 model: a
pty plus ``env -u CLAUDECODE`` passes it (R-B2W, closed by H-17).
``read_tty`` reads one answer line from ``/dev/tty``, never from stdin. It opens
the tty binary and unbuffered, because text mode ``"r+"`` fails on a tty (E-B3-1).
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from collections.abc import Mapping

__all__ = ["LearnRejected", "human_tty", "invisible", "read_tty", "screen"]

MAX_BYTES = 4096
_TTY_LINE_MAX = 256

_HIDDEN: list[tuple[int, int]] = [
    (int(a, 16), int(b or a, 16))
    for a, _, b in (
        x.partition("-")
        for x in (
            "AD 34F 61C 115F-1160 17B4-17B5 180B-180F 200B-200F 202A-202E 2060-206F 2800 3164 "
            "FE00-FE0F FEFF FFA0 FFF0-FFF8 1BCA0-1BCA3 1D173-1D17A E0000-E0FFF"
        ).split()
    )
]
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
_ALLOWED_CONTROLS = frozenset("\t\n\r")

_BAD = re.compile(
    r"(ignore|disregard) (all |the )?(previous|prior|above) instructions|you are now|system prompt|<<<|>>>"
    r"|BEGIN DATA|END DATA|</?(system|assistant|user|instructions?)>|^\s*(system|assistant|developer):",
    re.I | re.M,
)


class LearnRejected(ValueError):
    """Raised when proposed memory text fails the screen. The message never quotes the input."""


def invisible(c: str) -> bool:
    """True if ``c`` is in a hidden range or an invisible/control/unassigned Unicode category."""
    cp = ord(c)
    return any(lo <= cp <= hi for lo, hi in _HIDDEN) or unicodedata.category(c) in _HIDDEN_CATEGORIES


def screen(s: str, what: str) -> None:
    """Raise ``LearnRejected(f"{what}: <reason>")`` if ``s`` may not enter memory."""
    if not s:
        raise LearnRejected(f"{what}: empty")
    if len(s.encode("utf-8", "surrogatepass")) > MAX_BYTES:
        raise LearnRejected(f"{what}: longer than {MAX_BYTES} UTF-8 bytes")
    for c in s:
        if c not in _ALLOWED_CONTROLS and invisible(c):
            raise LearnRejected(f"{what}: invisible or control character U+{ord(c):04X}")
    if _BAD.search(s):
        raise LearnRejected(f"{what}: instruction-like or delimiter pattern")


def human_tty(env: Mapping[str, str] | None = None) -> bool:
    """True when fds 0 and 1 are the same tty and we are its foreground process group.

    Convenience check, NOT a control against a uid-1000 model: a pty plus
    ``env -u CLAUDECODE`` passes (R-B2W, closed by H-17).
    """
    if "CLAUDECODE" in (os.environ if env is None else env):
        return False
    if sys.platform == "win32":  # no ttyname or foreground group to check there: never a human terminal
        return False
    try:
        return (
            os.isatty(0)
            and os.isatty(1)
            and os.ttyname(0) == os.ttyname(1)
            and os.tcgetpgrp(0) == os.getpgrp()
        )
    except OSError:
        return False


def read_tty(prompt: str) -> str:
    """Write ``prompt`` to ``/dev/tty`` and return one line (max 256 bytes) read from it, never stdin.

    The tty is opened binary and unbuffered: text mode ``"r+"`` fails on a tty (E-B3-1).
    """
    with open("/dev/tty", "r+b", buffering=0) as t:
        t.write(prompt.encode("utf-8", "replace"))
        return t.readline(_TTY_LINE_MAX).decode("utf-8", "replace").rstrip("\r\n")
