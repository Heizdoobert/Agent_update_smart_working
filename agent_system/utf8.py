"""UTF-8 output on Windows for the console entry points."""

from __future__ import annotations

import io
import sys


def utf8_stdio() -> None:
    """A Windows pipe is in the ANSI code page, which has no Vietnamese. Linux is left as it is."""
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if isinstance(stream, io.TextIOWrapper):  # not None (pythonw) or a replaced stream
                stream.reconfigure(encoding="utf-8", errors="backslashreplace")
