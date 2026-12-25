"""The left and right cards of the hub: real values are read back, unknown ones are "—"."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from test_hub_sizes import drawn, job, make, own_config  # noqa: F401  (own_config is a fixture)

from agent_system.observe import _whub, _winboard, _wteam


def row(out: str, start: str) -> str:
    return next(ln for ln in out.split("\n") if start in ln).split("│")[1]


@pytest.mark.parametrize(("w", "left", "right"), [(89, 0, 0), (90, 26, 0), (119, 26, 0), (120, 26, 28), (200, 40, 44)])
def test_widths(w: int, left: int, right: int) -> None:
    x, width, rw = _winboard.columns(w)
    assert (max(0, x - 1), rw) == (left, right) and x + width + (rw + 1 if rw else 0) == w


def test_nothing_known_is_a_dash(tmp_path: Path) -> None:
    a = make(tmp_path, [])
    a.m.alive, a.hub.scan.gpu = {}, None
    out = drawn(a, 45, 160)
    for label in ("Claude Code", "Codex CLI", "Ollama", "GitHub / MCP"):
        assert re.search(rf"{label} +—", row(out, label)), label
    for label in ("Folder:", "Ctx:", "Tokens:", "Cost:"):
        assert re.search(rf"{label} —", out), label
    assert "PIP" not in out and "[E]" not in out and "[X]" not in out


def test_known_values_are_read_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = tmp_path / ".claude" / "worktrees" / "agent-top-builder-ab12"
    one = job(1, "running")
    a = make(tmp_path, [one])
    a.m.alive = {"a": {}, "b": {}}
    said = {"nvidia-smi": "34, 6349, 8192\n", "worktree": "worktree /a\nHEAD x\n\nworktree /b\n"}
    monkeypatch.setattr(_whub, "_call", lambda argv, *_, **__: (0, said.get(argv[0], said["worktree"])))
    a.hub.scan._gpu()
    a.hub.scan._git()
    conv: Any = type("Conv", (), {"used": 740_000, "window": 1_000_000, "model": ""})()
    monkeypatch.setattr(a.m, "transcript", lambda j: conv)
    monkeypatch.setattr(a, "folder", lambda j: str(tree))
    a.hub.pip.add("builder")
    out = drawn(a, 45, 160)
    assert "2 procs" in row(out, "Claude Code") and "6.2/8GB" in row(out, "Ollama") and "2 wt" in row(out, "GitHub / MCP")
    assert "Worktree: agent-top-builder" in out and "Ctx: ▓▓▓▓▓▓▓░░░ 74%" in out and "Tokens: 740.0k tk" in out
    assert "Cost: —" in out and re.search(r"Builder PIP +\[Claude\]", out)
    assert _wteam.defaults()["builder"]["model"] in out and "ACTIONS & RULES" in drawn(a, 60, 160)
    a.ascii = True
    assert any(text == "#######... 74%" for _, _, text, _ in a.draw(45, 160))


def test_the_card_with_the_keys_has_the_active_frame(tmp_path: Path) -> None:
    a = make(tmp_path, [])
    for area in ("roles", "binding", "tabs"):
        a.hub.area = area
        assert sum(style == "active" and text.startswith("╭") for _, _, text, style in a.draw(45, 160)) == 1, area
