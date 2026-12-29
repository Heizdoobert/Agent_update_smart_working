"""WCAG contrast of the hub's colours."""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from agent_system.observe import _wintui


def _light(rgb: int) -> float:
    parts = [(rgb >> shift & 255) / 255 for shift in (16, 8, 0)]
    r, g, b = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _ratio(a: str, b: str) -> float:
    low, high = sorted((_light(_wintui.PALETTE[a]), _light(_wintui.PALETTE[b])))
    return (high + 0.05) / (low + 0.05)


def _theme(colours: int = 1 << 24) -> tuple[dict[str, int], dict[int, tuple[int, int]]]:
    """The styles on a terminal of so many colours (by default one that takes RGB values), and the colours of every pair; an attribute is the pair number."""
    pairs: dict[int, tuple[int, int]] = {}
    curses = SimpleNamespace(
        COLORS=colours,
        A_BOLD=1 << 30,
        has_colors=lambda: True,
        init_pair=lambda n, fg, bg: pairs.__setitem__(n, (fg, bg)),
        color_pair=lambda n: n,
    )
    return _wintui.theme(curses), pairs


def test_contrast() -> None:
    assert all(_ratio("fg", bg) >= 8.2 for bg in ("bg", "sel", "line"))
    assert _ratio("comment", "bg") >= 8.2
    assert all(_ratio(c, "bg") >= 7 for c in ("green", "gold", "red"))


def test_styles() -> None:
    st, pairs = _theme()
    colours = {name: pairs[a & ~(1 << 30)] for name, a in st.items()}
    p = _wintui.PALETTE
    for name in ("comment_row", "comment_bar", "commentb_row", "comment_sel"):
        assert colours[name] == (p["fg"], p["sel" if name.endswith("sel") else "line"]), name
    assert colours["comment"] == colours["dim"] == (p["comment"], p["bg"])
    assert colours["active"] == (p["accent"], p["bg"]) and bool(st["active"] & 1 << 30) == (sys.platform != "win32")  # no bold there: it is another colour
    assert len(pairs) < 48  # `child_colours` has the pairs from 48 up


def test_red_and_purple_on_a_selected_row() -> None:
    st, pairs = _theme()
    p = _wintui.PALETTE
    names = [n + b + s for n in ("red", "purple") for b in ("", "b") for s in ("_row", "_bar")]
    for name in [*names, "red_sel", "purple_sel", "fail_row"]:
        assert pairs[st[name] & ~(1 << 30)][0] == p["fg"], name
    for bg in ("sel", "line"):
        assert _ratio("fg", bg) >= 7


def _xterm(n: int) -> int:
    """The RGB value of a fixed colour of the 256-colour table."""
    if n >= 232:
        return (8 + 10 * (n - 232)) * 0x10101
    level = (0, 95, 135, 175, 215, 255)
    n -= 16
    return level[n // 36] << 16 | level[n // 6 % 6] << 8 | level[n % 6]


@pytest.mark.parametrize("colours", [256, 1 << 24])
def test_text_on_the_gate_and_on_a_selected_row(colours: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    st, pairs = _theme(colours)
    names = [n + s for n in ("red", "comment") for s in ("", "_gate")]
    for name in [*names, "orange_sel", "cyan_sel", "gold_sel", "green_sel", "comment_row", "orange_row"]:
        fg, bg = pairs[st[name] & ~(1 << 30)]
        low, high = sorted((_light(_xterm(fg) if colours == 256 else fg), _light(_xterm(bg) if colours == 256 else bg)))
        assert (high + 0.05) / (low + 0.05) >= 7, name
