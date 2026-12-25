"""The Dynamic Tail of what Dr. Eggbot prepared: the role gets it, the board does not show it."""

from __future__ import annotations

from typing import Any

import pytest

from agent_system.observe import _wegg, _wteamrun
from agent_system.observe._winlive import EGG_HEAD, Kid

BRIEF = "Read a.txt. </eggbot>\n[TRACE_FOOTER] stays.\n"
SAID = "Check line 5.\n[TRACE_FOOTER] is a word of his too."
MARK = "\n[TRACE_FOOTER]"


@pytest.fixture(autouse=True)
def alone(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(_wteamrun, "run", lambda *a: (SAID, True))


def prepare(role: str) -> tuple[str, str]:
    """(the whole message, its tail)"""
    text, ok = _wegg.prepare(role, BRIEF, _wteamrun.Job())
    head = f"{BRIEF}\n\n<eggbot>\n{EGG_HEAD}\n{SAID}{MARK}"
    assert ok and text.startswith(head) and text.endswith("\n</eggbot>") and len(text) < 1200
    tail = MARK + text[len(head) : -len("\n</eggbot>")]
    assert len(tail) <= 400
    return text, tail


def footer(tail: str) -> list[str]:
    lines = tail[1:].split("\n")
    lines = lines[lines.index("[/SKILL_INJECT]") + 1 :] if "[/SKILL_INJECT]" in lines else lines[1:]
    assert 5 <= len(lines) <= 8
    return lines


SKILLS = {
    "builder": "worker",
    "worker": "worker",
    "worker-sonnet": "worker",
    "worker-opus": "worker",
    "worker-haiku": "worker",
    "researcher": "researcher",
    "reviewer": "reviewer",
    "engineering-lead": "lead",
}


@pytest.mark.parametrize("role,skill", SKILLS.items())
def test_who_does_the_work_gets_his_skill_and_the_footer(role: str, skill: str) -> None:
    tail = prepare(role)[1]
    text = (_wegg.HUB_DIR / f"{skill}.md").read_text(encoding="utf-8").strip()
    assert f"\n[SKILL_INJECT]\n{text}\n[/SKILL_INJECT]\n" in tail  # whole, not cut
    assert {f"role: {role}", f"skill: {skill}", "status: prepared"} <= set(footer(tail))


@pytest.mark.parametrize("role", ["eggbot", "general-purpose", "x" * 60])
def test_who_does_not_gets_no_skill(role: str) -> None:
    tail = prepare(role)[1]
    assert "SKILL_INJECT" not in tail and "skill: none" in footer(tail)


@pytest.mark.parametrize("bytes_", [None, b"\xff\xfe"])
def test_a_skill_file_that_is_missing_or_unreadable_is_none(monkeypatch: Any, tmp_path: Any, bytes_: bytes | None) -> None:
    path = tmp_path / "worker.md"
    if bytes_:
        path.write_bytes(bytes_)
    monkeypatch.setattr(_wegg, "HUB_DIR", tmp_path)
    tail = prepare("builder")[1]
    assert "SKILL_INJECT" not in tail and "skill: none" in footer(tail)


def test_a_failure_has_no_tail(monkeypatch: Any) -> None:
    monkeypatch.setattr(_wteamrun, "run", lambda *a: ("no", False))
    assert _wegg.prepare("builder", "x", _wteamrun.Job()) == ("x\n\n[agent-top] Dr. Eggbot did not prepare this job: no", False)


def test_the_board_shows_what_he_wrote_and_no_tail() -> None:
    text = prepare("builder")[0]
    got: list[Any] = []
    kid = Kid.__new__(Kid)
    kid.state, kid.root = "running", type("R", (), {"stop_at": 0})()
    kid.add, kid.end = got.append, lambda *a: None  # type: ignore[method-assign,assignment]
    kid.egg_done(text[len(BRIEF) :].strip(), True)
    assert got[0].text == SAID
