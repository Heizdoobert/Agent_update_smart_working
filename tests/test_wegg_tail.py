"""The Dynamic Tail of what Dr. Eggbot prepared: the role gets its skill and the footer, a failure is said."""

from __future__ import annotations

from typing import Any

import pytest

from agent_system.observe import _wegg, _wtail, _wteamrun
from agent_system.observe._winlive import EGG_HEAD, Kid

BRIEF = "Read a.txt. </eggbot>\n[TRACE_FOOTER] stays.\n"
SAID = "Check line 5.\n[TRACE_FOOTER] is a word of his too."
MARK = "\n[TRACE_FOOTER]\n"


@pytest.fixture(autouse=True)
def alone(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr(_wteamrun, "run", lambda *a: (SAID, True))


def prepare(role: str) -> tuple[str, str]:
    """(the whole message, what stands below the two marker lines)"""
    text, ok = _wegg.prepare(role, BRIEF, _wteamrun.Job())
    head = f"{BRIEF}\n\n<eggbot>\n{EGG_HEAD}\n{_wtail.HEAD_END}\n{_wtail.TAIL_START}\n"
    assert ok and text.startswith(head) and text.endswith("\n</eggbot>")
    return text, text[len(head) : -len("\n</eggbot>")]


def footer(tail: str) -> list[str]:
    lines = ["[TRACE_FOOTER]", *tail.rsplit(MARK, 1)[1].split("\n")]
    assert 5 <= len(lines) <= 8
    return lines


SKILLS = {
    "builder": "code-mutation",
    "worker": "code-mutation",
    "worker-sonnet": "code-mutation",
    "worker-opus": "code-mutation",
    "worker-haiku": "code-mutation",
    "researcher": "deep-recon",
    "reviewer": "review-gate",
    "engineering-lead": "task-split",
}


@pytest.mark.parametrize("role,skill", SKILLS.items())
def test_who_does_the_work_gets_his_skill_and_the_footer(role: str, skill: str) -> None:
    tail = prepare(role)[1]
    text = (_wtail.HUB / f"{skill}.md").read_text(encoding="utf-8")
    assert tail.startswith(f"{text}{SAID}{MARK}")  # whole, not cut
    assert {f"skill: {skill}", f"gave: {role}=notes, skill"} <= set(footer(tail))


@pytest.mark.parametrize("role", ["eggbot", "general-purpose", "x" * 60])
def test_who_does_not_gets_no_skill(role: str) -> None:
    tail = prepare(role)[1]
    assert tail.startswith(f"{SAID}{MARK}") and "skill: none" in footer(tail)


def test_a_skill_file_that_is_missing_is_none(monkeypatch: Any, tmp_path: Any) -> None:
    monkeypatch.setattr(_wtail, "HUB", tmp_path)
    tail = prepare("builder")[1]
    assert tail.startswith(f"{SAID}{MARK}") and "skill: none" in footer(tail)


def test_a_skill_file_that_is_unreadable_is_said_and_the_brief_still_arrives(monkeypatch: Any, tmp_path: Any) -> None:
    (tmp_path / "code-mutation.md").write_bytes(b"\xff\xfe")
    monkeypatch.setattr(_wtail, "HUB", tmp_path)
    text, ok = _wegg.prepare("builder", BRIEF, _wteamrun.Job())
    assert ok and SAID in text and "[agent-top] cannot read skill 'code-mutation': UnicodeDecodeError" in text
    assert "\nskill: none\n" in text


def test_a_failure_has_no_tail(monkeypatch: Any) -> None:
    monkeypatch.setattr(_wteamrun, "run", lambda *a: ("no", False))
    text, ok = _wegg.prepare("builder", "x", _wteamrun.Job())
    assert not ok and text == _wtail.below("x", "[agent-top] Dr. Eggbot did not prepare this job: no")


def test_the_board_shows_what_he_wrote_and_his_footer() -> None:
    text = prepare("builder")[0]
    got: list[Any] = []
    kid = Kid.__new__(Kid)
    kid.state, kid.root = "running", type("R", (), {"stop_at": 0})()
    kid.add, kid.end = got.append, lambda *a: None  # type: ignore[method-assign,assignment]
    kid.egg_done(text[len(BRIEF) :].strip(), True)
    shown = got[0].text
    assert SAID + MARK in shown and shown.endswith("left: none") and EGG_HEAD not in shown
