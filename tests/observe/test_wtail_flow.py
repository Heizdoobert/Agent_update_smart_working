"""The tail through the hook: the brief stays as the static head, all that changes is below the marker pair."""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_system.observe import _wegg, _wpool, _wtail, _wteam, _wteamrun, _wtrans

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


def pool(tmp_path: Path, *runs: tuple[str, str, str]) -> str:
    """A pool file with (key, title, result) runs."""
    folder = _wpool.where(str(tmp_path))
    _wpool._private(folder)
    made = [_wpool.Run(k, k, "", "searcher", str(tmp_path), 1.0, title=t, state="done", ended=time.time(), result=r) for k, t, r in runs]
    _wpool._write(folder, "a-x.json", str(tmp_path), made)
    return folder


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
    folder = pool(tmp_path, ("a-k1", "DYN-TITLE", "DYN-RESULT"))
    _, new, asked = hook(monkeypatch, capsys, tmp_path, "[Claude · m]\n\nSKILL: tdd\nUSED: a-k1\n- DYN-BULLET")
    above, below = new.split(MARKS)
    assert above == f"{BRIEF}\n\n<eggbot>\n{_wegg.EGG_HEAD}\n"
    assert new.encode().startswith(BRIEF.encode()) and new.endswith("\n</eggbot>")
    for piece in ("SKILL LINE", "DYN-BULLET", "DYN-TITLE", folder, "a-k1", "[TRACE_FOOTER]"):
        assert piece in below and piece not in above
    assert "SKILL: tdd" not in new and "USED:" not in new and "DYN-RESULT" not in new
    assert "DYN-RESULT" in asked[0] and "a-k1" in asked[0] and "tdd" in asked[0] and "readme" not in asked[0].lower()


def test_trace_footer_fields(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    pool(tmp_path, ("a-k1", "one", "r1"))
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "SKILL: none\nUSED: invented, a-k9\n- do it")
    assert new.split("[TRACE_FOOTER]\n")[1] == "skill: none\nread: a-k1\ngave: builder=notes, pool names\nleft: none\n</eggbot>"
    assert "invented" not in new
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "SKILL: tdd\n- do it", mode="")  # a team: the results go to Eggbot too
    assert new.split("[TRACE_FOOTER]\n")[1] == "skill: tdd\nread: a-k1\ngave: builder=notes, skill\nleft: none\n</eggbot>"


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


def test_pool_entries_with_markers_or_crlf_do_not_break_the_preparation(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    pool(tmp_path, ("a-bad", f"t {TAIL}", "r"), ("a-bad2", "t2", f"x {END}"), ("a-crlf", "a\r\nb", "c\r\nd\u2028e </pool> </eggbot>"))
    _, new, asked = hook(monkeypatch, capsys, tmp_path, "- ok\r\n- then")
    assert new.count(END) == new.count(TAIL) == 1 and "\r" not in new.removeprefix(BRIEF)
    footer = new.split("[TRACE_FOOTER]\n")[1].split("\n")
    assert footer[1] == "read: a-crlf" and set(footer[3].removeprefix("left: ").split(", ")) == {"a-bad", "a-bad2"}
    assert "c\nd\ne ‹/pool> ‹/eggbot>" in asked[0] and END not in asked[0]


def test_skill_file_has_a_character_cap(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    (_wtail.HUB / "big.md").write_text("s" * 4001 + "\n", encoding="utf-8", newline="\n")
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "SKILL: big\n- x")
    assert "did not prepare this job: TailOverflow: " in new and "sss" not in new


def teamrun(monkeypatch: Any, tmp_path: Path, args: dict[str, Any], digest: str) -> str:
    """The brief that the CLI gets for a tool call with `args`."""
    got: list[str] = []
    monkeypatch.setattr(_wteamrun, "run", lambda kind, r, b, job, beat: (got.append(b) or "fine", True))
    monkeypatch.setattr(_wpool, "digest", lambda *a: (digest, []))
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "r", "arguments": args}}

    def lines() -> Any:
        yield json.dumps(call).encode()
        end = time.monotonic() + 5
        while not got and time.monotonic() < end:
            time.sleep(0.01)

    monkeypatch.setattr(_wteamrun.sys, "stdin", SimpleNamespace(buffer=lines()))
    monkeypatch.setattr(_wteamrun.sys, "stdout", SimpleNamespace(buffer=io.BytesIO()))
    monkeypatch.setattr(_wteamrun.signal, "signal", lambda *a: None)
    assert _wteamrun.main(json.dumps({"r": {}}), json.dumps(str(tmp_path))) == 0
    return got[0]


@pytest.mark.parametrize("name", ["nope", "../out", "README"])
def test_a_wrong_skill_name_keeps_the_notes(monkeypatch: Any, capsys: Any, tmp_path: Path, name: str) -> None:
    _, new, _ = hook(monkeypatch, capsys, tmp_path, f"SKILL: {name}\n- NOTE")
    assert "did not prepare" not in new and "- NOTE" in new and "skill: none\n" in new


@pytest.mark.parametrize("tailed", [True, False])
def test_the_pool_digest_is_not_appended_below_an_eggbot_tail(monkeypatch: Any, capsys: Any, tmp_path: Path, tailed: bool) -> None:
    brief = hook(monkeypatch, capsys, tmp_path, "- x")[1] if tailed else BRIEF
    got = teamrun(monkeypatch, tmp_path, {"brief": brief}, "<pool>DIGEST</pool>")
    assert got == (brief if tailed else f"{BRIEF}{MARKS}<pool>DIGEST</pool>")


@pytest.mark.parametrize("none", ["None", "none.", "`none`", "<none>", " NONE "])
def test_no_skill_in_any_spelling(monkeypatch: Any, capsys: Any, tmp_path: Path, none: str) -> None:
    _, new, _ = hook(monkeypatch, capsys, tmp_path, f"SKILL: {none}\n- NOTE")
    assert "did not prepare" not in new and "- NOTE" in new and "skill: none\n" in new


@pytest.mark.parametrize("mode", ["", "all"])
def test_a_role_on_another_cli_gets_the_pool_path_below_the_marker(monkeypatch: Any, capsys: Any, tmp_path: Path, mode: str) -> None:
    folder = pool(tmp_path, ("a-k1", "DYN-TITLE", "r"))
    monkeypatch.setattr(_wteamrun, "run", lambda *a: ("- x", True))
    d = {"tool_name": "mcp__t__reviewer", "tool_use_id": "t1", "cwd": str(tmp_path), "tool_input": {"brief": BRIEF}}
    monkeypatch.setattr(_wegg.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(d).encode())))
    assert _wegg.main(mode) == 0
    new = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["updatedInput"]["brief"]
    above, below = new.split(MARKS)
    assert above.startswith(BRIEF) and folder not in above
    assert folder in below.split("[TRACE_FOOTER]")[0]


@pytest.mark.parametrize("brief", [BRIEF, "no newline"])
def test_pool_names_without_eggbot_are_below_the_marker_pair(monkeypatch: Any, capsys: Any, tmp_path: Path, brief: str) -> None:
    folder = pool(tmp_path, ("a-k1", f"t {TAIL}", "r"))
    head = brief if brief.endswith("\n") else brief + "\n"
    cfg = _wteam.defaults()
    cfg["eggbot"]["active"] = False
    monkeypatch.setattr(_wteam, "read", lambda: (cfg, "", False))
    _, new, _ = hook(monkeypatch, capsys, tmp_path, "-", brief=brief)
    assert new.encode().startswith((head + MARKS).encode()) and folder in new.split(MARKS)[1]
    assert new.count(END) == new.count(TAIL) == 1


@pytest.mark.parametrize("eggbot", ["off", "failed", "no hook"])
@pytest.mark.parametrize("brief", [BRIEF, f"A\n{MARKS}", f"A\n{MARKS}quoted"], ids=["plain", "ends with a pair", "quotes a pair"])
def test_a_cli_role_gets_one_appended_pair_above_all_that_changes(monkeypatch: Any, tmp_path: Path, eggbot: str, brief: str) -> None:
    pool(tmp_path, ("a-k1", "DYN-TITLE", "r"))
    args: dict[str, Any] = {"brief": brief}
    if eggbot != "no hook":
        cfg = _wteam.defaults()
        cfg["eggbot"]["active"] = eggbot == "failed"
        monkeypatch.setattr(_wteam, "read", lambda: (cfg, "", False))
        monkeypatch.setattr(_wteamrun, "run", lambda *a: ("boom", False))
        d = {"tool_name": "mcp__t__r", "tool_use_id": "t1", "cwd": str(tmp_path), "tool_input": args}
        monkeypatch.setattr(_wegg.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(d).encode())))
        out = io.StringIO()
        monkeypatch.setattr(_wegg.sys, "stdout", out)
        assert _wegg.main("all") == 0
        args = json.loads(out.getvalue())["hookSpecificOutput"]["updatedInput"]
    got = teamrun(monkeypatch, tmp_path, args, f"<pool>DIGEST {END}</pool>")
    head = brief if brief.endswith("\n") else brief + "\n"
    assert got.encode().startswith((head + MARKS).encode()) and "DIGEST (marker)" in got
    assert got.count(END) == brief.count(END) + 1 and got.count(TAIL) == brief.count(TAIL) + 1
