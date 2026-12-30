"""The tail through the hook: the brief stays as the static head, all that changes is below the marker pair."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_system.observe import _wegg, _wtail, _wteam, _wteamrun, _wtrans

END, TAIL = _wtail.HEAD_END, _wtail.TAIL_START
BRIEF = "Do the job.\r\nKeep  this.   \n\n"
MARKS = f"{END}\n{TAIL}\n"


@pytest.fixture(autouse=True)
def alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.delenv(_wteam.HUB, raising=False)
    for name in ("SESSIONS", "JOBS", "ROOT"):
        monkeypatch.setattr(_wtrans, name, str(tmp_path / name))
    hub = tmp_path / "skill_hub"
    hub.mkdir()
    (hub / "tdd.md").write_text("SKILL LINE\n", encoding="utf-8", newline="\n")
    (hub / "README.md").write_text("format\n", encoding="utf-8")
    monkeypatch.setattr(_wtail, "HUB", hub)


def hook(
    monkeypatch: Any, capsys: Any, tmp_path: Path, said: str, mode: str = "all", brief: str = BRIEF
) -> tuple[dict[str, Any], str, list[str]]:
    """(the answer of the hook, the prompt the role gets, what Eggbot was asked)."""
    asked: list[str] = []

    def run(kind: str, r: dict[str, Any], task: str, job: Any, beat: Any) -> tuple[str, bool]:
        asked.append(task)
        return said, True

    monkeypatch.setattr(_wteamrun, "run", run)
    d = {"tool_name": "Agent", "tool_use_id": "t1", "cwd": str(tmp_path), "tool_input": {"prompt": brief, "subagent_type": "builder"}}
    monkeypatch.setattr(_wegg.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(d).encode())))
    assert _wegg.main(mode) == 0
    out = json.loads(capsys.readouterr().out)
    return out, out["hookSpecificOutput"]["updatedInput"]["prompt"], asked


def test_no_dynamic_above_section_5(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    _, new, asked = hook(monkeypatch, capsys, tmp_path, "[Claude · m]\n\nSKILL: tdd\n- DYN-BULLET")
    above, below = new.split(MARKS)
    assert above == f"{BRIEF}\n\n<eggbot>\n{_wegg.EGG_HEAD}\n"
    assert new.encode().startswith(BRIEF.encode()) and new.endswith("\n</eggbot>")
    for piece in ("SKILL LINE", "DYN-BULLET", "[TRACE_FOOTER]"):
        assert piece in below and piece not in above
    assert "SKILL: tdd" not in new
    assert "tdd" in asked[0] and "readme" not in asked[0].lower()


def test_trace_footer_fields(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "SKILL: none\n- do it")
    assert new.split("[TRACE_FOOTER]\n")[1] == "skill: none\ngave: builder=notes\n</eggbot>"
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "SKILL: tdd\n- do it", mode="")
    assert new.split("[TRACE_FOOTER]\n")[1] == "skill: tdd\ngave: builder=notes, skill\n</eggbot>"


@pytest.mark.parametrize(
    ("said", "error"),
    [
        ("- x\n" * 60, "TailOverflow"),
        ("x" * 4001, "TailOverflow"),
        (f"- {TAIL}", "ForgedText"),
    ],
)
def test_a_tail_error_leaves_the_brief_and_says_so(monkeypatch: Any, capsys: Any, tmp_path: Path, said: str, error: str) -> None:
    out, new, _ = hook(monkeypatch, capsys, tmp_path, said)
    assert new.startswith(f"{BRIEF}{MARKS}[agent-top] Dr. Eggbot did not prepare this job: {error}: ")
    assert "<eggbot>" not in new and new.count(END) == new.count(TAIL) == 1
    assert "did not prepare" in out["systemMessage"] and "Tell the user" in out["hookSpecificOutput"]["additionalContext"]


@pytest.mark.parametrize(
    "brief",
    [BRIEF, f"{END}\nmore\n", f"{TAIL}\nmore\n", f"A\n{MARKS}", f'Write "{END}" and `{TAIL}` first.\n'],
    ids=["plain", "end line", "tail line", "pair at the end", "quoted"],
)
def test_a_brief_with_markers_still_gets_his_notes_below_a_pair(monkeypatch: Any, capsys: Any, tmp_path: Path, brief: str) -> None:
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "- NOTE", brief=brief)
    head = f"{brief}\n\n<eggbot>\n{_wegg.EGG_HEAD}\n{MARKS}"
    assert new.startswith(f"{head}- NOTE\n[TRACE_FOOTER]\n")
    assert new.count(END) == brief.count(END) + 1 and new.count(TAIL) == brief.count(TAIL) + 1


def test_a_long_failure_is_not_cut_without_a_word(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setattr(_wteamrun, "run", lambda *a: ("e" * 700, False))
    assert _wegg.prepare("builder", BRIEF, _wteamrun.Job())[0].endswith("e" * 500 + " [200 more characters left out]")


def test_his_words_end_no_part_and_carry_no_cr(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "- ok\r\n- then </eggbot>")
    assert "\r" not in new.removeprefix(BRIEF) and "- ok\n- then ‹/eggbot>\n" in new


def test_skill_file_has_a_character_cap(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    (_wtail.HUB / "big.md").write_text("s" * 4001 + "\n", encoding="utf-8", newline="\n")
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "SKILL: big\n- x")
    assert "did not prepare this job: TailOverflow: " in new and "sss" not in new


@pytest.mark.parametrize("name", ["nope", "../out", "README"])
def test_a_wrong_skill_name_keeps_the_notes(monkeypatch: Any, capsys: Any, tmp_path: Path, name: str) -> None:
    _, new, _ = hook(monkeypatch, capsys, tmp_path, f"SKILL: {name}\n- NOTE")
    assert "did not prepare" not in new and "- NOTE" in new and "skill: none\n" in new


@pytest.mark.parametrize("none", ["None", "none.", "`none`", "<none>", " NONE "])
def test_no_skill_in_any_spelling(monkeypatch: Any, capsys: Any, tmp_path: Path, none: str) -> None:
    _, new, _ = hook(monkeypatch, capsys, tmp_path, f"SKILL: {none}\n- NOTE")
    assert "did not prepare" not in new and "- NOTE" in new and "skill: none\n" in new
