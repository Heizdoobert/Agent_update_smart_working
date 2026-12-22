"""What the agent-top TUI needs only on Windows (PDCurses through windows-curses)."""

from __future__ import annotations

from typing import Any


def keypad(curses: Any) -> dict[int, str]:
    """PDCurses gives the numeric keypad its own key codes."""
    names = {"PADENTER": "ENTER", "PADSLASH": "/", "PADSTAR": "*", "PADMINUS": "-", "PADPLUS": "+"}
    return {getattr(curses, k): v for k, v in names.items() if hasattr(curses, k)}


def mark_paste(keys: list[str]) -> list[str]:
    """No bracketed paste on Windows: more input right after an Enter, in one read, is a paste, not a send."""
    if any(k in ("\r", "\n") for k in keys[:-1]):
        return ["\x1b", *"[200~", *keys, "\x1b", *"[201~"]
    return keys
