"""agent-top's one window: tree order, plain words, names instead of SIDs, permission rules, targets, resume, /open, close."""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_system.observe import _wbar, _wclaude, _whub, _wintop, _wmap, _wrole, _wteam, _wtrans, chat, forwarder, top
from agent_system.observe._winlive import Ask, Driver, Kid, Limit, Live

SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
SESSION = "12345678-1234-1234-1234-123456789abc"
PASTE = ["\x1b", *"[200~", "\x19", "\r", "\x1b", *"[201~"]


class Fake(Driver):
    def __init__(self, name: str = "claude", why: str | None = None) -> None:
        super().__init__(name)
        self.why = why
        self.prompts: list[tuple[Live, str]] = []

    def launch(self, sid: str) -> list[str]:
        return ["x"]

    def interactive(self, sid: str) -> list[str]:
        return [self.name, "--resume", sid]

    def prompt(self, conv: Live, text: str) -> None:
        self.prompts.append((conv, text))

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        pass

    def interrupt(self, conv: Live) -> None:
        pass

    def stop_kid(self, conv: Live, kid: Kid) -> bool:
        kid.end("stopped")
        return True


class Proc:
    pass


@pytest.fixture(autouse=True)
def no_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))  # not the team of whoever runs the tests
    monkeypatch.setattr(_wtrans, "SESSIONS", str(tmp_path / "sessions"))  # nor the sessions: this path is fixed before HOME is
    monkeypatch.setattr(_wtrans, "JOBS", str(tmp_path / "jobs"))
    monkeypatch.setattr(_wtrans, "ROOT", str(tmp_path / "projects"))

    def start(self: Live) -> bool:
        self.proc = Proc()  # type: ignore[assignment]
        return True

    monkeypatch.setattr(Live, "_start", start)
    monkeypatch.setattr(Live, "pump", lambda self: False)
    monkeypatch.setattr(top, "_uid", lambda: SID)


def app(tmp_path: Path) -> _wintop.App:
    m = _wintop.Model([], {}, "")
    m.backends = {"claude": Fake(), "codex": Fake("codex", "not on PATH")}
    m.poll()
    return _wintop.App(m, str(tmp_path))


def jobs(a: _wintop.App) -> list[_wintop.Job]:
    return cast("list[_wintop.Job]", a.m.jobs())


def say(a: _wintop.App, text: str) -> None:
    a.feed([*text, "\r"])


def new(a: _wintop.App, name: str = "claude") -> None:
    """To Flow, where the text starts a conversation."""
    if a.v.chat:
        a.enter("")
    a.v.target = name


def started(a: _wintop.App, text: str = "fix the parser") -> Live:
    new(a)
    say(a, text)
    return a.m.roots[-1]


def screen(a: _wintop.App, h: int = 40, w: int = 140) -> str:
    return top.plain(a.draw(h, w), h, w)


def ask(conv: Live, who: chat.Conv | None = None, body: str = "echo hi", question: bool = False) -> list[tuple[bool, str]]:
    got: list[tuple[bool, str]] = []
    conv.ask(Ask(str(len(conv.asks)), who or conv, "Bash", body, lambda allow, text: got.append((allow, text)), "why", question))
    return got


def seen(a: _wintop.App, at_end: bool = True, age: float = 1.0) -> None:
    """As after the board drew the request `age` seconds ago."""
    a.current_ask()
    a.panel_drawn(0, 9 if at_end else 5, 9, 80)
    assert a._ask_at is not None
    a._ask_at -= age


def allow(a: _wintop.App, h: int = 40, w: int = 140) -> None:
    """The arrow to "Allow once", a frame, and Enter, as a person does it."""
    a._entered = 0.0
    a.feed(["DOWN"])
    screen(a, h, w)
    a.feed(["\r"])


def deny(a: _wintop.App) -> None:
    """Enter on what is chosen first, on a request that has been there for a moment."""
    a._entered, a._ask_at = 0.0, 0.0
    a.feed(["\r"])


def event(name: str, sec: int, **more: Any) -> dict[str, Any]:
    at = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=60 - sec)  # old rows would be swept as stale
    return {"ts": at.strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "event": name, "session_id": SESSION, "uid": SID, **more}


# -- words --


@pytest.mark.parametrize(
    ("kind", "desc", "tools", "want"),
    [
        ("Explore", "fix it", [], "searcher"),
        ("Plan", "", [], "planner"),
        ("code-reviewer", "", [], "reviewer"),
        ("data-wrangler", "fix it", [], "data-wrangler"),
        ("general-purpose", "fix the failing test", [], "coder"),
        ("general-purpose", "Run tests", [], "tester"),
        ("general-purpose", "", [("Grep", "x"), ("Read", "a.py")], "searcher"),
        ("general-purpose", "", [("Read", "a.py"), ("Edit", "a.py")], "coder"),
        ("main", "", [("Bash", "npm test")], "tester"),
        ("main", "", [("Edit", "docs/a.md")], "docs"),
        ("main", "", [("Agent", "x")], "orchestrator"),
        ("general-purpose", "", [], "helper"),
    ],
)
def test_role(kind: str, desc: str, tools: list[tuple[str, str]], want: str) -> None:
    assert _wrole.role(kind, desc, tools) == want


@pytest.mark.parametrize(
    ("tool", "detail", "want"),
    [
        ("Edit", r"D:\x\chat.py", "editing chat.py"),
        ("Bash", "pytest -q", "running tests"),
        ("Bash", "git log --oneline -3", "running git log"),
        ("Bash", "# set up\nD='/tmp/a b'; . $D/env && timeout -k 5 100 ./bin/build.sh -v all", "running timeout"),
        ("Bash", "sleep 90; tail -5 log", "running tail"),
        ("Bash", "sleep 90", "waiting"),
        ("Bash", "for i in 1 2; do x; done", "running a script"),
        ("Bash", "a=" * 100, "running a command"),
        ("SubagentHandback", "x", "reporting back"),
        ("SendMessage", "x", "writing to another agent"),
        ("mcp__files__read_all", "", "using read_all of files"),
        ("Grep", "x", "searching for 'x'"),
        ("↳ Read", "/a/top.py", "reading top.py"),
    ],
)
def test_now(tool: str, detail: str, want: str) -> None:
    assert _wrole.now(tool, detail) == want


# -- jobs --


def test_tree_order(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.tree = True
    one, two, three = started(a, "one"), started(a, "two"), started(a, "three")
    one.turn_done()
    kid = two.kid("k1", role="general-purpose", desc="search the code")
    inner = two.kid("k2", kid, desc="read a file")
    two.tool("t", "Agent", inp={"description": "search the code"})
    ask(three)
    got = jobs(a)
    assert [(j.id, j.depth) for j in got] == [(three.id, 0), (two.id, 0), (kid.id, 1), (inner.id, 2), (one.id, 0)]
    assert [c.id for c in a.m.convs] == [one.id, two.id, kid.id, inner.id, three.id]
    assert got[0].needs_you == "allow Bash?" and got[1].now == "waiting for 1 helper"
    assert got[2].role == "searcher" and got[4].new and got[4].state == "done"
    a.enter(one.id)
    screen(a)
    a.feed(["NONE"])
    assert not jobs(a)[4].new
    a.enter("")
    a._select(three.id)
    a.feed(["DOWN"])
    assert a.v.sel == two.id and a.v.target == "claude"


def test_running_agents_come_before_old_ones(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.tree = True
    one = started(a, "mine")
    a.m.ingest(event("SessionStart", -4000, meta={"source": "startup"}))
    a.m.ingest(event("UserPromptSubmit", -3995, input="chat"))
    a.m.ingest(event("Stop", -3990))
    got = jobs(a)
    assert [(j.state, j.old) for j in got] == [("running", False), ("idle", True)] and got[0].id == one.id
    a.enter("")
    assert "+ done 0, idle 1" in screen(a)
    a._select("done:fold")
    a.feed(["\r"])
    assert "other: chat" in screen(a)


def test_main_roles_plan_progress_and_stop_message(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a, "hello")
    conv.tool("t", "Edit", inp={"file_path": "a.py"})
    assert jobs(a)[0].role == "chat"
    kid = conv.kid("k1", role="coder", desc="do it")
    assert jobs(a)[0].role == "lead"
    conv.playbook = "bug-fix"
    assert jobs(a)[0].role == "bug-fix"
    conv.backend.name = "codex"
    a.enter(kid.id)
    a.feed(["\x03"])
    assert "if codex #1 stays running" in a.v.msg
    for name, more in (("plan", {"step_count": 3}), ("plan_step", {"step": "s1", "status": "done"})):
        meta = {"plan": "p", "status": "running", **more}
        a.m.ingest({"ts": event("x", 1)["ts"], "pool": "flowexec", "event": name, "meta": meta})
    plan = next(j for j in jobs(a) if j.row)
    assert (plan.role, plan.description, plan.progress) == ("plan", "plan p", (1, 3))


def test_quiet_waits_longer_for_a_command(tmp_path: Path) -> None:
    a = app(tmp_path)
    one = started(a)
    a.pump()
    a.m.active[one.id] = (a.m.active[one.id][0], time.monotonic() - 400)
    assert jobs(a)[0].quiet
    one.tool("t", "Bash", inp={"command": "make"})
    a.pump()
    a.m.active[one.id] = (a.m.active[one.id][0], time.monotonic() - 400)
    assert jobs(a)[0].quiet is None


def test_rows_from_elsewhere_and_no_sid_drawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_wtrans, "find", lambda sid, agent="": None)
    a = app(tmp_path)
    kid = {"agent_id": "a1adcbd3", "agent_type": "general-purpose"}
    a.m.ingest(event("SessionStart", 0, model="sonnet", meta={"source": "startup"}))
    a.m.ingest(event("UserPromptSubmit", 1))
    a.m.ingest(event("SubagentStart", 2, model="sonnet", **kid))
    a.m.ingest(event("PreToolUse", 3, tool_name="Bash", input='{"command": "pytest"}', **kid))
    conv = started(a)
    conv.emit(conv, "PreToolUse", "Read")
    a.m.poll()
    main, sub = (j for j in jobs(a) if j.row)
    assert (sub.depth, sub.now, sub.role) == (1, "running tests", "tester") and main.depth == 0
    lines = ["".join(t for t, _ in e.segs) for e in a.m.stream]
    assert any(x.startswith("tester·sonnet") and x.endswith("$ Bash") for x in lines)
    for job in (main, sub):
        a.enter(job.id)
        drawn = screen(a) + str(a.meta(job)) + a.header() + "".join(lines)
        assert "S-1-5" not in drawn
    assert dict(a.meta(sub))["account"] == "user-1001"
    say(a, "hello")
    assert "folder is not known" in a.v.msg and len(a.m.roots) == 1


# -- permissions --


def test_allow_needs_the_end_seen_time_and_a_lone_key(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    got = ask(conv, body="\n".join(f"line {i}" for i in range(100)))
    a.feed(["DOWN"])  # never drawn
    a.feed(["\r"])
    assert not got and a.ask_row == 0
    screen(a)
    seen(a, at_end=False)
    allow(a)
    assert "end of the request" in a.v.msg
    seen(a)
    a.feed(["DOWN"])
    screen(a)
    a._ask_at = time.monotonic()  # only just appeared
    a._entered = 0.0
    a.feed(["\r"])
    assert not got and "only just appeared" in a.v.msg
    seen(a)
    a.feed(PASTE)
    for keys in (["DOWN", "\r"], ["DOWN", "\r", "x"], ["y"]):
        a._entered = 0.0
        a.feed(keys)
    assert not got and a.v.buf.endswith("y") and a.ask_row == 0  # who types takes the choice back
    a.feed(["\x15"])  # and with a text in the box nothing is chosen
    a.feed(["DOWN"])
    screen(a)
    seen(a)
    a._entered = 0.0
    a.feed(["\r"])
    assert got == [(True, "")] and not conv.asks


def test_default_is_deny_and_the_second_request_waits(tmp_path: Path) -> None:
    a = app(tmp_path)
    one, two = started(a, "one"), started(a, "two")
    second = ask(two)
    a.enter("")
    assert not a.current_ask()  # the list only says that one waits
    a.enter(one.id)
    first, third = ask(one), ask(one)
    shown = a.current_ask()
    panel = a.panel()
    assert panel and "#1" in panel.title and panel.waiting == 2
    assert a.current_ask() is shown
    screen(a)
    a._entered = 0.0
    a.feed(["\r"])
    assert not first  # it has only just appeared
    deny(a)
    assert first == [(False, "")] and not second and not third
    a._entered = 0.0
    a.feed(["\r"])
    assert not third  # it was not on the screen yet
    screen(a)
    deny(a)
    assert third == [(False, "")] and not second  # that of the other session waits there
    a.enter(two.id)
    a.feed(["\x03"])
    assert second == [(False, "")]


def test_question_takes_the_text_and_control_characters_are_shown_safely(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    got = ask(conv, body="a\x1b]0;hidden\x07b\r\u202ec", question=True)
    panel = a.panel()
    assert panel and any("␛]0;hidden" in x for x in panel.lines)
    assert all(t.isprintable() for _, _, t, _ in a.draw(40, 140))
    seen(a)
    say(a, "blue")
    assert got == [(True, "blue")]


# -- targets --


def test_the_platform_relay_and_queue(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    kid = conv.kid("k1", role="coder", desc="do it")
    a.feed(["\t"])
    assert a.v.target == conv.id  # Tab only completes
    new(a)
    a.feed(["\t"])
    assert a.v.target == "claude"
    a.enter(kid.id)
    assert a.header().startswith("Engineer / Builder via claude #1 (relay)")
    say(a, "also this")
    assert a.queued() == "queued: 1 message" and "queued" in a.v.msg
    new(a, "codex")
    say(a, "hi")
    assert "not on PATH" in a.v.msg and len(a.m.roots) == 1


def test_a_message_sent_into_the_turn_is_shown_as_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    conv = started(a)
    ids = iter(("u1", "u2", "u3"))
    monkeypatch.setattr(conv.backend, "steer", lambda c, text: "" if text.startswith("/") else next(ids))
    kid = conv.kid("k1", role="coder", desc="do it")
    say(a, "one")
    assert a.queued() == "sent: claude reads it after the current step" and not a.v.msg
    assert "sent: claude reads it" in screen(a)
    a._select(kid.id)
    say(a, "two")
    assert a.queued().startswith("2 sent: claude reads them") and "queued" not in a.v.msg
    a._select(conv.id)
    say(a, "/compact")
    assert a.queued().endswith(" · queued: 1 message") and a.v.msg.startswith("queued")
    conv.unread.clear()
    assert a.queued() == "queued: 1 message"


def test_picker_model_and_folder(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.feed([*"/start", "\r"])
    assert a.picker and a.picker.platforms[1] == ("codex", "not on PATH")
    a.feed(["RIGHT"])
    assert a.picker.platform == 0  # the unavailable one cannot be chosen
    a.feed(["DOWN", "RIGHT", "\r"])
    assert a.picker is None
    say(a, "go")
    assert a.m.roots[0].extra == ["--model", "opus"]


def test_newline_and_completion(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    conv.commands = {"compact": "shorter", "clear": "forget"}
    a.feed([*"/com", "\t"])
    assert a.v.buf == "/compact "
    a.feed(["\x15", "a", "\n", "b", "\\", "\r", "c"])
    assert a.v.buf == "a\nb\nc"
    a.feed(["UP", "UP", "x"])
    assert a.v.buf == "ax\nb\nc"


# -- resume, /open, close --


def elsewhere(a: _wintop.App, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, live: str = "") -> str:
    class Seen(chat.Conv):
        def __init__(self, path: str) -> None:
            super().__init__(0, chat.backends()["claude"], str(tmp_path), [], lambda *_: None)
            self.items = [chat.Item("user", "old words")]

        def poll(self) -> bool:
            return False

    monkeypatch.setattr(_wtrans, "find", lambda sid, agent="": "t")
    monkeypatch.setattr(_wtrans, "Transcript", Seen)
    monkeypatch.setattr(_wtrans, "live_elsewhere", lambda sid, own=(): live)
    a.m.ingest(event("SessionStart", 0, cwd=str(tmp_path), meta={"source": "startup"}))
    a.m.ingest(event("UserPromptSubmit", 0, cwd=str(tmp_path), input="old words"))
    a.m.ingest(event("SessionEnd", 1, cwd=str(tmp_path)))
    a.enter(f"main:{SESSION}")
    return f"main:{SESSION}"


def test_resume_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    row = elsewhere(a, monkeypatch, tmp_path)
    assert a.header().startswith("sending resumes claude session 12345678")
    say(a, "go on")
    conv = a.m.roots[0]
    assert conv.sid == SESSION and [i.text for i in conv.items][:2] == ["old words", "go on"]
    assert [j.id for j in a.m.jobs()] == [conv.id]
    a.enter(row)
    say(a, "more")
    assert len(a.m.roots) == 1 and conv.waiting


def test_resume_refused_while_it_runs_elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    elsewhere(a, monkeypatch, tmp_path, live="it runs in process 7")
    say(a, "go on")
    assert "not sent: open in another terminal" in a.v.msg and a.v.buf == "go on" and not a.m.roots
    assert "process 7" in screen(a) and a.short_target() == "view only"


def test_open_releases_first_and_close_quits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    conv = started(a)
    conv.sid = SESSION
    conv.turn_done()
    got = ask(conv)
    a.open_cli()
    assert got == [(False, "")] and conv.leaving and a.open is None and "exited" in a.v.msg
    say(a, "x")
    assert "opened in its own CLI" in a.v.msg
    conv.proc, conv.leaving = None, False
    a.pump()
    assert a.open and a.open[0] == ["claude", "--resume", SESSION]

    def quit(self: Live) -> None:
        self.closing, self.proc = True, None

    monkeypatch.setattr(Live, "quit", quit)
    conv.proc = cast(Any, Proc())
    a.close()
    assert conv.closing and not conv.proc


def test_close_waits_and_a_second_interrupt_ends_the_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    a = app(tmp_path)
    conv = started(a)
    signalled: list[int] = []

    def pump(self: Live) -> bool:
        if not signalled:
            raise KeyboardInterrupt
        self.proc = None
        return True

    monkeypatch.setattr(Live, "pump", pump)
    monkeypatch.setattr(Live, "_signal", lambda self: signalled.append(self.kills))
    a.close()
    assert signalled == [2] and not conv.proc
    assert "closing 1 conversation" in capsys.readouterr().out


def test_two_hundred_agents_are_quick(tmp_path: Path) -> None:
    a = app(tmp_path)
    for i in range(200):
        a.m.ingest(event("SubagentStart", i % 60, agent_id=f"agent{i:03d}", agent_type="general-purpose"))
    a.m.jobs()
    took = []
    for _ in range(30):
        t = time.perf_counter()
        assert len(a.m.jobs()) == 201
        took.append(time.perf_counter() - t)
    assert min(took) < 0.01  # the best run: a loaded machine must not fail this


def test_importable_without_windows_names() -> None:
    assert os.sep and _wintop.account("3999999999") == "3999999999"


def test_a_request_must_be_drawn_without_a_gap(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    got = ask(conv, body="\n".join(f"line {i}" for i in range(200)))
    screen(a)
    a._ask_at = 0.0
    a.feed(["PGDN"] * 60)  # one slow frame, many keys
    screen(a)
    allow(a)
    assert not got and "scroll to the end" in a.v.msg
    for _ in range(60):
        a.feed(["PGDN"])
        screen(a)
    screen(a, w=120)  # wrapped anew: what was seen no longer counts
    allow(a, w=120)
    assert not got
    for k in ["PGUP"] * 60 + ["PGDN"] * 60:
        a.feed([k])
        screen(a, w=120)
    allow(a, w=120)
    assert got == [(True, "")]


def test_another_wrap_of_a_request_starts_again(tmp_path: Path) -> None:
    """A low window draws the request in a wider frame: what counts as shown must have been on the screen."""
    a = app(tmp_path)
    got = ask(started(a), body=" ".join(f"w{i:03d}" for i in range(500)))
    missing = {f"w{i:03d}" for i in range(500)}

    def look(h: int) -> None:
        nonlocal missing
        out = screen(a, h, 80)
        missing = {w for w in missing if w not in out}
        assert not (a._ask_end and missing), missing

    look(30)
    a._ask_at = 0.0
    a.feed(["PGDN"] * 60)  # to the first row that was not shown yet, which is another one once it is wrapped anew
    look(17)
    allow(a, 17, 80)
    assert not got and missing
    for _ in range(60):  # goes on where the rows were not shown in this width: at the start
        a.feed(["PGDN"])
        look(17)
    allow(a, 17, 80)
    assert got == [(True, "")]


def test_a_request_out_of_sight_is_not_allowed(tmp_path: Path) -> None:
    a = app(tmp_path)
    got = ask(started(a))
    screen(a, 30, 80)
    assert a._ask_end
    a._ask_at = 0.0
    conv = a.v.target
    a.feed(["LEFT"])  # in the list its row says so, and no key answers it there
    out = screen(a, 30, 80)
    assert "PERMISSION" not in out and "needs you: allow Bash?" in out
    for key in ("DOWN", "UP", "\x19", "\x04"):
        a.feed([key])
    assert not got and not a.v.chat
    a._select(conv)
    a.hub.area = "input"
    a.feed(["\r"])
    assert a.v.target == conv and a.current_ask()
    a._entered = 0.0
    a.feed(["DOWN"])
    a.feed(["\r"])
    assert not got and "only just appeared" in a.v.msg  # seen before does not count
    assert "PERMISSION" in screen(a, 30, 80)
    a._entered = 0.0
    a.feed(["\r"])
    assert not got and "only just appeared" in a.v.msg
    a._ask_at = 0.0
    allow(a, 30, 80)
    assert got == [(True, "")]


@pytest.mark.parametrize("area", _whub.AREAS)
def test_typed_text_never_allows_anything(tmp_path: Path, area: str) -> None:
    a = app(tmp_path)
    got = ask(started(a))
    screen(a)
    a._ask_at = 0.0
    for k in "yYaAmMvV1 ":
        a.hub.area = area
        a.feed([k])
        screen(a)
    a.hub.area = area
    a.feed(["\x1b", *"[200~", *"y\x19Y", "\r", "\x1b", *"[201~"])
    assert not got and len(a.m.roots) == 1 and a.current_ask()


def test_only_ctrl_c_twice_acts_while_the_window_is_too_small(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    got = ask(conv)
    a.feed([*"draft"])
    screen(a)
    a._ask_at = 0.0
    assert screen(a, 13, 80).startswith("terminal too small")
    for keys in (["\x19"], ["\x04"], ["DOWN"], ["\r"], ["\x12"], ["\x0b"], ["\x0f"], ["\x15"], ["\t"], ["UP"], [*"xy"], PASTE, ["\x03"]):
        a.feed(keys)
    assert not got and conv.asks and conv.proc and not conv.waiting and a.open is None
    assert (a.v.buf, a.team, a.picker, a.hub.area, a.quit) == ("draft", None, None, "input", False)
    a.feed(["\x03"])
    assert a.quit


def test_ctrl_c_warns_once_about_unsaved_edits(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.team = _wteam.Editor(a, a.hub.cfg, "builder", "prompt")
    a.feed(["x", "\x03"])
    assert a.team and "without saving" in a.v.msg
    a.feed(["y", "\x03"])  # the warning is for the next key only
    assert a.team
    a.feed(["\x03"])
    assert not a.team and not a.quit


def test_deeply_nested_events_end_nothing(tmp_path: Path) -> None:
    a = app(tmp_path)
    for name in ("PreToolUse", "PostToolUse"):
        a.m.ingest(event(name, 0, tool_name="TodoWrite", input="[" * 2000, output=""))
    a.m.ingest(event("PreToolUse", 1, tool_name=["x"], input={"a": 1}))
    assert jobs(a) and chat._brief("[" * 200_000)
    screen(a)


def test_a_command_of_the_real_cli_opens_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Fake, "opens", {"hooks": "configured hooks"})
    a = app(tmp_path)
    a.v.target = "claude"
    a.feed([*"/ho"])
    where = "takes this terminal" if sys.platform == "win32" else "opens here"  # no pty in the stdlib of Windows
    assert ("hooks", f"claude {where}: configured hooks") in a.completion()
    a.feed(["\x15", *"/hooks", "\r"])  # nothing was said yet: a fresh one in the chosen folder
    conv = a.m.roots[0]
    assert a.open and a.open[1] == str(tmp_path) and "type /hooks there" in a.why and "/exit" in a.why
    assert a.open[2]["AGENT_EVENTS_DIR"] == os.devnull and not conv.proc
    a.open = None
    a.returned(["claude"])
    assert "back from claude" in conv.items[-1].text and conv.state == "new"
    say(a, "work")
    assert conv.state == "running"
    say(a, "/hooks x")
    assert a.open is None and "wait for the turn" in a.v.msg and a.v.buf == "/hooks x" and not conv.waiting
    conv.turn_done()
    a.feed(["\r"])
    assert a.open is None and conv.leaving  # never two processes on one session
    conv.proc, conv.leaving = None, False
    a.pump()
    assert a.open


def test_claude_opens_on_the_command_and_nothing_else() -> None:
    from agent_system.observe import _wteam
    from agent_system.observe._wclaude import Claude

    be, egg = Claude(), _wmap.with_hook(["--settings", json.dumps(_wteam.egg_hook("hub"))])  # Dr. Eggbot and the folder notes
    conv = Live(1, be, "/w", ["--model", "haiku", "--agents", "{}"], lambda *_: None, sid=SESSION)
    assert be.own_window(conv, "hooks") == ["claude", "--resume", SESSION, *egg, "/hooks"]
    assert be.own_window(conv, "nosuch") == ["claude", "--resume", SESSION, *egg]
    conv.sid = ""
    argv = be.own_window(conv, "memory")
    assert argv == ["claude", "--session-id", conv.sid, "--model", "haiku", *egg, "/memory"] and len(conv.sid) == 36


def wait_for_files(a: _wintop.App) -> None:
    end = time.monotonic() + 5
    while not a.completion() and time.monotonic() < end:
        time.sleep(0.02)


def test_at_completes_files_and_picks_agents(tmp_path: Path) -> None:
    (tmp_path / "my dir").mkdir()
    (tmp_path / "my dir" / "auth.py").write_text("")
    a = app(tmp_path)
    conv = started(a, "fix the parser")
    kid = conv.kid("k1", role="coder", desc="fix the lexer")
    a.feed([*"look at @auth"])
    wait_for_files(a)
    assert a.completion() == [("@my dir/auth.py", "")]
    assert "> @my dir/auth.py" in screen(a)
    a.feed(["\t"])
    assert a.v.buf == 'look at @"my dir/auth.py" ' and a.v.pos == len(a.v.buf) and not a.completion()
    a.feed(["\x15", *"see @lex"])
    assert a.completion()[0][0].endswith(": fix the lexer")
    a.feed(["\t"])
    assert a.v.target == conv.id != kid.id and "fix the lexer" in a.v.buf  # it is named, and the text still goes to the session
    a.feed([*"mail@auth"])
    assert not a.completion()
    a.feed(["\x15", *"@auth"])
    assert a.completion()
    a.feed(["ESC"])
    assert not a.completion() and a.v.buf == "@auth"


def test_a_cli_that_does_not_expand_gets_the_plain_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "auth.py").write_text("")
    monkeypatch.setattr(Fake, "expands", False)
    a = app(tmp_path)
    a.v.target = "claude"
    a.feed([*"read @au"])
    wait_for_files(a)
    a.feed(["\t", *"now"])
    assert a.v.buf == "read auth.py now"


def test_progress_parts_of_a_playbook_and_of_helpers(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    one = conv.kid("k1", desc="[reproduce] a failing test")
    one.end("done")
    conv.kid("k2", desc="[cause] why it expires")

    def job() -> _wintop.Job:
        return next(j for j in jobs(a) if j.conv is conv)

    name, parts = a.progress(job())
    assert name == "this request" and [p.state for p in parts] == ["running", "done"]
    conv.playbook = "bug-fix"
    name, parts = a.progress(job())
    assert name == "bug-fix" and [p.state for p in parts[:3]] == ["done", "running", "todo"] and parts[1].role == "Researcher"
    conv.playbook, conv.todos = "", {"1": ("completed", "alpha"), "2": ("inProgress", "beta"), "3": ("pending", "gamma")}
    assert job().progress == (1, 3) and [p.state for p in a.progress(job())[1]] == ["done", "running", "todo"]


def test_mini_titles(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.m.ingest(event("SessionStart", 0, cwd=str(tmp_path / "web")))
    a.m.titles[SESSION] = (time.monotonic(), "Port agent-top")
    assert jobs(a)[0].session_title == "Port agent-top · web"
    a.m.rows[f"main:{SESSION}"]["uid"] = "S-1-5-21-1-1-1-9"  # another account: its folder only
    title = a.m._session(a.m.rows[f"main:{SESSION}"])
    assert "Port" not in title and title.endswith("web")


def test_a_child_id_that_is_no_text_is_ignored(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.m.ingest(event("PostToolUse", 0, tool_name="Agent", meta={"child_agent_id": 5}))
    assert jobs(a)
    screen(a)


def test_tab_takes_the_agent_that_was_shown(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    first = conv.kid("k1", desc="edit parser")
    a.feed([*"@"])
    screen(a)
    conv.kid("k2", desc="review parser")  # it would be the first row now
    a.feed(["\t"])
    assert "edit parser" in a.v.buf and a.v.target == first.root.id


def test_odd_events_of_others_end_nothing(tmp_path: Path) -> None:
    a = app(tmp_path)
    assert forwarder.iso("9999-12-31T23:59:59-14:00").endswith("Z")
    for i in range(1500):  # each the parent of the next
        a.m.ingest(event("PostToolUse", 0, tool_name="Agent", agent_id=f"a{i}", meta={"child_agent_id": f"a{i + 1}"}))
    a.m.ingest(event("SubagentStart", 1, agent_id="conv:1"))
    assert "conv:1" not in a.m.rows and len(jobs(a)) > 1000
    for a.tree in (True, False):
        screen(a)


def test_a_lead_runs_while_its_sub_agents_do(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.m.ingest(event("UserPromptSubmit", 0, input="build it"))
    a.m.ingest(event("PreToolUse", 1, tool_name="Agent", tool_use_id="t", meta={"description": "write it"}))
    a.m.ingest(event("SubagentStart", 2, agent_id="k1", agent_type="worker"))
    a.m.ingest(event("Stop", 3))
    lead = next(j for j in jobs(a) if j.id == f"main:{SESSION}")
    assert lead.state == "running" and lead.now == "waiting for 1 helper"
    assert lead.id in [j.id for j in a.m.jobs(only_run=True)]
    a.m.ingest(event("SubagentStop", 4, agent_id="k1"))
    assert next(j for j in jobs(a) if j.id == lead.id).state == "idle"


def test_stray_end_events_and_sessions_without_a_prompt_are_no_jobs(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.m.ingest(event("SessionStart", 0, meta={"source": "startup"}))
    a.m.ingest(event("SubagentStop", 1, agent_id="k9", agent_type="claude"))
    assert not jobs(a)


def test_a_silent_helper_is_not_one_that_waits_to_start(tmp_path: Path) -> None:
    a = app(tmp_path)
    j = _wintop.Job("x", "stale", "x")
    now = dt.datetime.now(dt.UTC)
    assert a._part(j, "x", now).state == "quiet"
    j.state, j.quiet = "running", 900.0
    assert a._part(j, "x", now).state == "quiet"


def test_a_result_stays_new_until_somebody_is_there(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    conv.add(chat.Item("text", "all good"))
    conv.turn_done()
    for _ in range(3):
        screen(a)
    assert jobs(a)[0].new
    a.feed(["x"])
    assert not jobs(a)[0].new


OTHER = SID[:-1] + "2"


def own_event(name: str, ago: float, **more: Any) -> dict[str, Any]:
    return {**event(name, 0, **more), "ts": stamp(ago)}


def stamp(ago: float) -> str:
    return (dt.datetime.now(dt.UTC) - dt.timedelta(seconds=ago)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def test_what_an_agent_does_in_its_own_words(tmp_path: Path) -> None:
    a = app(tmp_path)

    def now() -> str:
        return jobs(a)[0].now

    call = json.dumps({"command": "D=/tmp/x; . $D/env", "description": "Run the installer"})
    a.m.ingest(own_event("UserPromptSubmit", 200, input="go"))
    assert now() == "thinking 3m"
    a.m.ingest(own_event("PreToolUse", 130, tool_name="Bash", tool_use_id="1", input=call))
    assert now() == "Run the installer 2m"
    a.m.ingest(own_event("PreToolUse", 127, tool_name="Read", tool_use_id="2", input='{"file_path": "/a/b.py"}'))
    a.m.ingest(own_event("PostToolUse", 5, tool_name="Read", tool_use_id="2", input="{}"))
    assert now() == "Run the installer 2m"  # that one is still open
    a.m.ingest(own_event("PostToolUse", 5, tool_name="Bash", tool_use_id="1", input="{}"))
    assert now() == "Run the installer"
    a.m.ended[f"main:{SESSION}"] = ("x", time.time() - 40)
    assert now() == "thinking 40s"
    assert a.m.recent[f"main:{SESSION}"][0] == ("Bash", "D=/tmp/x; . $D/env")  # the role follows from the command
    b = app(tmp_path)
    b.m.ingest({**own_event("PreToolUse", 5, tool_name="Bash", tool_use_id="1", input=call), "uid": OTHER})
    assert "installer" not in jobs(b)[0].now  # another account


def test_a_helpers_result_folds_by_itself_but_a_failure_stays(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.m.born = 0
    a.m.ingest(own_event("UserPromptSubmit", 2000, input="go"))
    for key, ago in (("early", 700), ("late", 500), ("bad", 700)):
        a.m.ingest(own_event("SubagentStart", ago + 5, agent_id=key, agent_type="worker"))
        a.m.ingest(own_event("SubagentStop", ago, agent_id=key))
    a.m.rows["bad"]["status"] = "failed"
    assert {j.id for j in jobs(a) if j.new} == {"late", "bad"}
    a.m.ingest(own_event("SessionEnd", 1))
    assert not next(j for j in jobs(a) if j.id == f"main:{SESSION}").new  # its user closed it


def test_your_turn_is_told_apart_from_idle(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.m.ingest(own_event("UserPromptSubmit", 50, cwd=str(tmp_path), input="go"))
    a.m.ingest(own_event("Stop", 20, cwd=str(tmp_path), output="\nThe report is ready\nmore"))
    j = jobs(a)[0]
    assert (j.state, j.turn, j.new) == ("idle", "The report is ready", True)
    out = screen(a)
    assert "1 your turn" in out and "your turn: The report is ready" in out
    a.feed(["x"])
    assert jobs(a)[0].new  # the list is not the session
    a.feed(["\x15"])
    a.feed(["\r"])
    screen(a)
    a.feed(["LEFT"])
    assert not jobs(a)[0].new and "1 your turn" not in screen(a)
    a.m.ingest(own_event("UserPromptSubmit", 10, cwd=str(tmp_path), input="again"))
    assert not jobs(a)[0].turn
    b = app(tmp_path)
    b.m.ingest({**own_event("UserPromptSubmit", 10, input="go"), "uid": OTHER})
    b.m.ingest({**own_event("Stop", 5, output="secret"), "uid": OTHER})
    assert not jobs(b)[0].turn and "secret" not in screen(b)  # another account


def test_a_session_elsewhere_that_waits_needs_you(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_system.observe import _wtrans

    a = app(tmp_path)
    a.m.ingest(own_event("UserPromptSubmit", 50, cwd=str(tmp_path), input="go"))
    waits = {"for": "permission prompt", "kind": "interactive", "cwd": str(tmp_path), "started": time.time() - 9}
    silent = "00000000-1111-2222-3333-444444444444"
    monkeypatch.setattr(_wtrans, "waiting", lambda: {SESSION.lower(): waits, silent: {**waits, "for": "some new word", "kind": "bg"}})
    a._waited = 0.0
    assert a.pump()
    got = {j.id: j.needs_you for j in jobs(a)}
    assert got == {f"main:{SESSION}": "a permission prompt, in its own terminal", f"main:{silent}": "some new word"}
    assert re.search(r"\b2 needs? you", screen(a).split("\n")[0], re.I)
    a.feed(["\x19"])  # it is never answered from here
    monkeypatch.setattr(_wtrans, "waiting", dict)
    a._waited = 0.0
    a.pump()
    assert [j.needs_you for j in jobs(a)] == [""]
    a.m.rows[f"main:{SESSION}"]["uid"] = OTHER
    a.m.waits = {SESSION.lower(): waits}
    assert [j.needs_you for j in jobs(a)] == [""]  # a row of another account is left as it is


def test_text_for_a_waiting_session_starts_nothing(tmp_path: Path) -> None:
    a = app(tmp_path)
    sid = "00000000-1111-2222-3333-444444444444"
    a.m.waits = {sid: {"for": "permission prompt", "kind": "interactive", "cwd": str(tmp_path), "started": time.time() - 9}}
    a.enter(f"main:{sid}")
    for why in ("open in another terminal", "no longer listed"):  # the second time it does not wait any more and its row is gone
        assert a.short_target() == "view only" and why in screen(a)
        say(a, "yes")
        assert not a.m.roots and a.v.buf == "yes" and why in a.v.msg
        a.m.waits, a.v.buf, a.v.pos, a._resume = {}, "", 0, {}
    started(a, "another")
    a.enter("a-helper-whose-row-is-gone")
    assert "view only" in screen(a) and a.selected() is None and "another" not in screen(a)  # no other one takes its place
    say(a, "yes")
    assert len(a.m.roots) == 1 and "no longer listed" in a.v.msg


@pytest.mark.parametrize("state", ["stale", "idle"])
def test_running_only_keeps_who_needs_you(tmp_path: Path, state: str) -> None:
    a = app(tmp_path)
    a.m.ingest(own_event("UserPromptSubmit", 2400, cwd=str(tmp_path), input="go"))
    a.m.rows[f"main:{SESSION}"]["status"] = state
    assert not a.m.jobs(only_run=True)
    a.m.waits = {SESSION: {"for": "permission prompt", "kind": "interactive", "cwd": "", "started": 0.0}}
    a.v.only_run = True
    assert [j.id for j in a.m.jobs(only_run=True)] == [f"main:{SESSION}"]
    assert re.search(r"\b1 needs? you", screen(a).split("\n")[0], re.I)


def registered(sid: str, **more: Any) -> dict[str, dict[str, Any]]:
    """What the registry says of a background session that is idle."""
    return {sid: {"status": "idle", "bg": True, "for": "", "kind": "bg", "cwd": "", "started": time.time() - 9000, **more}}


def ids(a: _wintop.App) -> list[str]:
    return [j.id for j in a.jobs()]


def test_flow_lists_what_is_live(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.v.only_run = True
    main = f"main:{SESSION}"
    a.m.ingest(event("UserPromptSubmit", 0, input="build it"))
    a.m.ingest(event("SubagentStart", 1, agent_id="k1", agent_type="worker"))
    a.m.ingest(event("SubagentStart", 1, agent_id="k2", agent_type="worker"))
    a.m.ingest(event("SubagentStop", 2, agent_id="k2"))
    a.m.ingest(event("SessionEnd", 3))
    a.m.rows["k1"].update(status="running", ended_at=None)
    assert ids(a) == [main, "k1"]  # with its lead, without the helper that is done
    a.v.sel = "none"
    a.m.rows["k1"]["status"] = "done"
    assert ids(a) == []
    conv = started(a)
    conv.state = "done"
    a.enter("")
    assert ids(a) == [conv.id] and "3 older: /history" in screen(a)
    say(a, "again")
    assert len(ids(a)) == 2 and a.v.only_run  # a message does not bring the history back


@pytest.mark.parametrize("heard", [True, False])
def test_an_idle_background_session_is_live_while_its_process_is(tmp_path: Path, heard: bool) -> None:
    a = app(tmp_path)
    a.v.only_run = True
    if heard:
        a.m.ingest(own_event("UserPromptSubmit", 9000, input="go"))
        a.m.rows[f"main:{SESSION}"]["status"] = "idle"
    a.m.alive = registered(SESSION, bg=False, kind="interactive")
    assert ids(a) == []
    a.m.alive = registered(SESSION)
    assert ids(a) == [f"main:{SESSION}"]
    assert "1 idle" in screen(a) and " old" not in screen(a)  # nor is it folded


def test_a_marked_row_does_not_turn_into_another_one(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    a.enter("")
    a.v.only_run = True
    for sid, chosen in ((SESSION, True), (SESSION.replace("9abc", "9abd"), False)):
        a.v.sel, a.v.auto = (f"main:{sid}", None) if chosen else (None, f"main:{sid}")
        a.m.ingest(event("UserPromptSubmit", 0, input="go", session_id=sid))
        job = a.selected()
        assert job and job.id == f"main:{sid}"
        a.m.ingest(event("SessionEnd", 1, session_id=sid))
        job = a.selected()
        assert job and job.id == f"main:{sid}" and job.state == "done"  # it stays while it is marked
        del a.m.rows[f"main:{sid}"]
        assert a.selected() is None and conv.id in ids(a)
        say(a, "/stop")
        assert conv.state == "running" and "no row is marked" in a.v.msg
    a.feed(["DOWN"])
    assert a.selected() is not None


def test_a_call_without_an_end_does_not_come_back(tmp_path: Path) -> None:
    a = app(tmp_path)

    def pre(ago: float, tool: str, key: str, **inp: str) -> None:
        a.m.ingest(own_event("PreToolUse", ago, tool_name=tool, tool_use_id=key, input=json.dumps(inp)))

    a.m.ingest(own_event("UserPromptSubmit", 900, input="go"))
    pre(850, "Agent", "0", description="look around")
    pre(800, "Bash", "1", command="rm -rf build", description="Delete the build folder")
    for ago, key in ((700, "2"), (30, "3")):
        pre(ago, "Read", key, file_path="/a/b.py")
        a.m.ingest(own_event("PostToolUse", ago - 5, tool_name="Read", tool_use_id=key, input="{}"))
        assert "Delete" not in jobs(a)[0].now
    assert set(a.m.calls[f"main:{SESSION}"]) == {"0"}  # a helper may well work for longer


@pytest.mark.parametrize("tab", ["new", "switch"])
def test_text_after_the_picker_is_text(tmp_path: Path, tab: str) -> None:
    a = app(tmp_path)
    started(a)
    a.hub.area = "roles"
    a.feed([*"/start", "\r"])
    assert a.picker
    a.picker.tab = tab
    a.feed(["\r", *"spa1"])
    assert a.picker is None and a.v.buf == "spa1" and a.hub.area == "input"


JOB = "0123abcd"


def in_background(a: _wintop.App, tmp_path: Path, **more: Any) -> None:
    """The session of `event` runs in a process elsewhere, with one sub-agent."""
    a.m.ingest(event("UserPromptSubmit", 0, cwd=str(tmp_path), input="go"))
    a.m.ingest(event("SubagentStart", 1, agent_id="a1", agent_type="Explore"))
    entry = {"pid": os.getpid(), "sessionId": SESSION, "kind": "bg", "jobId": JOB, "cwd": str(tmp_path), **more}
    folder = tmp_path / "sessions"
    folder.mkdir(exist_ok=True)
    (folder / "1.json").write_text(json.dumps(entry))
    a._select(f"main:{SESSION}")


@pytest.fixture
def alive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_wtrans, "_running", lambda pid, start, domain: 1.0 if pid == os.getpid() else None)


class Posted:
    """Stands for `_wpost.Post`: keeps what it was given, and ends as `result` says."""

    def __init__(self, row: str, sid: str, job: str, cwd: str, text: str) -> None:
        self.row, self.sid, self.job, self.cwd, self.text = row, sid, job, cwd, text
        self.pane: Any = None
        self.entered = False
        self.result: str | None = None

    def pump(self) -> str | None:
        return self.result


@pytest.fixture
def posting(monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_system.observe import _wpost

    monkeypatch.setattr(_wintop, "PTY", True)
    monkeypatch.setattr(_wpost, "Post", Posted)


@pytest.mark.parametrize("key", ["\r", "RIGHT", "CLICK"])
def test_a_background_session_is_read_and_written_to_in_its_conversation(tmp_path: Path, alive: None, posting: None, key: str) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    screen(a)
    y, x = next((y, x) for y, x, _, i in a.v.spots if i == f"main:{SESSION}")
    a.feed([f"CLICK {y} {x}" if key == "CLICK" else key])
    assert a.v.chat and a.v.target == f"main:{SESSION}" and not a.open and not a.refusal(a.v.target)
    a.feed(["\r"])  # an empty message is none, and no way to its screen
    assert not a.open and not a.posts
    say(a, "go on")
    post = a.posts[SESSION]
    assert (post.sid, post.job, post.cwd, post.text) == (SESSION, JOB, str(tmp_path), "go on")
    assert not a.open and not a.m.roots and not a.v.buf and "queued" in screen(a)
    say(a, "and test it")
    assert post.text == "go on\n\nand test it" and len(a.posts) == 1
    post.pane = object()
    assert "sending" in screen(a)
    say(a, "third")
    assert a.v.buf == "third" and "just being typed" in a.v.msg and "third" not in post.text
    post.pane, post.result = None, ""
    a.pump()
    assert not a.posts and a.v.buf == "third"
    a.feed(["\x15", "LEFT"])
    assert not a.v.chat and not a.open


def test_the_screen_of_a_background_session_opens_only_on_request(tmp_path: Path, alive: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    say(a, "/open")
    assert a.open and a.open[:2] == (["claude", "attach", JOB], str(tmp_path)) and not a.m.roots


def test_a_message_that_was_not_delivered_comes_back(tmp_path: Path, alive: None, posting: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    a.feed(["\r"])
    say(a, "go on")
    a.feed(["ESC"])  # it was only queued
    assert not a.posts and a.v.buf == "go on"
    a.feed(["\r"])
    a.posts[SESSION].result = "another text stands in its input already"
    a.pump()
    assert not a.posts and a.v.buf == "go on" and "not sent: another text" in a.v.msg
    a.feed(["\r", "LEFT"])
    a.posts[SESSION].result = "it is no longer there"
    a.pump()
    assert not a.v.buf  # Flow is not where it was typed
    a.enter(f"main:{SESSION}")
    assert a.v.buf == "go on"
    a.feed(["\r"])
    a.posts[SESSION].entered, a.posts[SESSION].result = True, "claude did not take it"
    a.pump()
    assert not a.v.buf and "perhaps not sent" in a.v.msg  # it is not offered for a second time
    a.feed(["UP"])
    assert a.v.buf == "go on"


@pytest.mark.parametrize("text", ["/compact", "!rm -rf x", "& do it"])
def test_what_claude_takes_for_a_command_is_not_typed_unseen(tmp_path: Path, alive: None, posting: None, text: str) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    a.feed(["\r"])
    say(a, text)
    a.feed(["\r"])  # the first one may only have closed the list of commands
    assert not a.posts and not a.open and a.v.buf.strip() == text and "/open" in a.v.msg


def test_nothing_in_a_message_ends_the_paste(tmp_path: Path, alive: None, posting: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    assert a._post(f"main:{SESSION}", "a\x1b[201~\r\x03b\nc")
    assert a.posts[SESSION].text == "a[201~b\nc"


def test_a_session_that_waits_for_the_user_gets_no_message(tmp_path: Path, alive: None, posting: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    a.feed(["\r", *"go on"])
    in_background(a, tmp_path, status="waiting", waitingFor="permission")
    a.feed(["\r"])  # what was looked up a moment ago does not count
    assert not a.posts and a.v.buf == "go on" and a.v.msg == f"not sent: {_wintop.NEEDS_YOU}"
    a.feed(["\x15"])
    assert "waits for your answer: /open" in screen(a) and not a.open
    say(a, "/open")
    assert a.open and a.open[0] == ["claude", "attach", JOB]


def test_without_a_pty_only_the_screen_takes_text(tmp_path: Path, alive: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_wintop, "PTY", False)
    a = app(tmp_path)
    in_background(a, tmp_path)
    a.feed(["\r"])
    say(a, "go on")
    assert not a.posts and not a.open and a.v.buf == "go on" and "on Windows" in a.v.msg


def test_a_session_that_goes_to_the_background_while_it_is_read_takes_text(tmp_path: Path, alive: None, posting: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path, kind="interactive")
    a.feed(["\r"])
    assert a.v.chat and not a.open and "type /bg there" in screen(a)
    say(a, "go on")
    assert a.v.buf == "go on" and not a.posts
    in_background(a, tmp_path)
    a._resume.clear()
    assert a.short_target() == "@claude (running)" and "nobody" not in screen(a) and "view only" not in screen(a)
    a.feed(["\r"])
    assert not a.open and a.posts[SESSION].text == "go on" and not a.m.roots


def test_leaving_the_screen_of_a_session_goes_back_to_its_row(tmp_path: Path, alive: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    say(a, "/open")
    stops: list[float] = []
    a.open, a.pane, a.focus = None, cast(Any, SimpleNamespace(stop_at=None, keys=lambda text: "", stop=stops.append)), True
    a.feed(["\x1d"])
    assert not a.focus and not a.v.chat and a.v.sel == f"main:{SESSION}" and len(stops) == 1  # only the view of it ends


def test_a_sub_agent_leads_to_its_running_lead(tmp_path: Path, alive: None, posting: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    kid = next(j.id for j in jobs(a) if not j.id.startswith("main:"))
    a._select(kid)
    assert a.note(next(j for j in jobs(a) if j.id == kid)).endswith("of its lead")
    a.feed(["\r"])
    assert not a.open and a.v.chat and a.v.target == f"main:{SESSION}" and "lead of that sub-agent: a message goes to it" in a.v.msg
    a.feed(["LEFT"])
    a._select(kid)
    say(a, "/open")
    assert a.open and a.open[0][2] == JOB and "of this sub-agent" in a.why and a.v.sel == a.pane_job == f"main:{SESSION}"


@pytest.mark.parametrize(
    "more",
    [{"kind": "interactive"}, {"jobId": "--help"}, {"jobId": "0123abcd\n"}, {"jobId": "../../ab"}, {"jobId": 7}, {"jobId": None}],
)
def test_a_running_session_without_a_valid_id_is_not_opened(tmp_path: Path, alive: None, more: dict[str, Any]) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path, **more)
    a.feed(["\r"])
    assert not a.open and a.v.chat and ("type /bg there" in screen(a)) == ("kind" in more)
    say(a, "go on")
    assert not a.open and not a.m.roots and a.v.buf == "go on"


def test_a_row_of_another_user_or_a_dead_process_is_not_opened(tmp_path: Path, alive: None) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path, pid=1)
    assert not a.attach(f"main:{SESSION}") and not a.open
    in_background(a, tmp_path)
    a.m.rows[f"main:{SESSION}"]["uid"] = OTHER
    assert not a.attach(f"main:{SESSION}") and not a.open


def ended(a: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str = "", ago: int = 600, **state: Any) -> str:
    """A session that never said it ended, with one sub-agent, and no process. `job`: it was in the background."""
    (tmp_path / "sessions").mkdir()
    monkeypatch.setattr(_wtrans, "find", lambda sid, agent="": str(tmp_path / "t.jsonl"))
    a.m.ingest(own_event("UserPromptSubmit", ago + 9, cwd=str(tmp_path), input="go"))
    a.m.ingest(own_event("SubagentStart", ago + 8, agent_id="a1", agent_type="Explore"))
    a.m.ingest(own_event("Stop", ago))
    if job:
        folder = tmp_path / "jobs" / job
        folder.mkdir(parents=True)
        (folder / "state.json").write_text(json.dumps({"resumeSessionId": SESSION, "cwd": str(tmp_path), **state}))
    a._select(f"main:{SESSION}")
    return next(j.id for j in jobs(a) if not j.id.startswith("main:"))


def test_a_stopped_background_session_is_written_to(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posting: None) -> None:
    for n, on_kid in enumerate((False, True)):
        a, folder = app(tmp_path), tmp_path / str(n)
        folder.mkdir()
        monkeypatch.setattr(_wtrans, "SESSIONS", str(folder / "sessions"))
        monkeypatch.setattr(_wtrans, "JOBS", str(folder / "jobs"))
        kid = ended(a, folder, monkeypatch, JOB, ago=5)  # claude itself starts it: it need not have been quiet
        if on_kid:
            a._select(kid)
        assert "a message goes to the stopped session" in a.note(a.selected()) and not a.refusal(a.v.sel)
        a.feed(["\r"])
        assert not a.open and a.v.target == f"main:{SESSION}" and a.short_target() == "@claude (stopped)"
        say(a, "go on")
        assert not a.open and a.posts[SESSION].job == JOB and not a.m.roots
        say(a, "/open")
        assert a.open and a.open[0] == ["claude", "attach", JOB] and a.pane_job == f"main:{SESSION}" and not a.m.roots
        a.m.backends["claude"].limits = {"5h": Limit(40, time.time() + 60)}  # type: ignore[attr-defined]
        assert "5h 40%" in "".join(s for s, _ in _wbar.line(a, a.selected(), 200))


def test_text_for_a_session_that_was_stopped_since_goes_to_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, posting: None) -> None:
    a = app(tmp_path)
    ended(a, tmp_path, monkeypatch)
    a.enter(f"main:{SESSION}")
    monkeypatch.setattr(_wtrans, "ended_job", lambda sid: (JOB, str(tmp_path)))
    say(a, "go on")
    assert not a.open and a.posts[SESSION].text == "go on" and not a.v.buf and not a.m.roots


@pytest.mark.parametrize(
    ("job", "state"), [("--help", {}), ("0123abcd", {"resumeSessionId": "x"}), ("0123abcd", {"resumeSessionId": None})]
)
def test_a_job_record_that_does_not_fit_is_not_attached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str, state: dict[str, Any]
) -> None:
    a = app(tmp_path)
    ended(a, tmp_path, monkeypatch, job, **state)
    a.feed(["\r"])
    assert not a.open and a.short_target() == "@claude (resume)"


@pytest.mark.parametrize("on_kid", [False, True])
def test_a_session_that_never_said_it_ended_is_resumed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on_kid: bool) -> None:
    a = app(tmp_path)
    kid = ended(a, tmp_path, monkeypatch)
    if on_kid:
        a._select(kid)
    a.feed(["\r"])
    for h, w in ((24, 80), (45, 160)):
        assert "@claude (resume)  type a message: it resumes this session" in screen(a, h, w)
    assert a.v.chat and a.v.target == f"main:{SESSION}" and ("lead of that sub-agent" in a.v.msg) == on_kid and not a.m.roots
    say(a, "go on")
    assert [r.sid for r in a.m.roots] == [SESSION]


def test_a_session_that_may_be_live_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    ended(a, tmp_path, monkeypatch, ago=5)
    a.enter(f"main:{SESSION}")
    say(a, "go on")
    assert "a moment ago" in a.v.msg and not a.m.roots and a.v.buf == "go on"
    a.m.rows[f"main:{SESSION}"]["updated_at"] = "2020-01-01T00:00:00.000000Z"
    monkeypatch.setattr(_wtrans, "find", lambda sid, agent="": None)
    a._resume.clear()
    a.feed(["\r"])
    assert "transcript is not here" in a.v.msg and not a.m.roots
    monkeypatch.setattr(_wtrans, "find", lambda sid, agent="": "t")
    a._resume.clear()
    assert a.refusal(a.v.target) == ""
    monkeypatch.setattr(_wtrans, "live_elsewhere", lambda sid, own=(): "it runs in process 7")  # started since the label was drawn
    a.feed(["\r"])
    assert "in another terminal" in a.v.msg and not a.m.roots and not a.open and a.v.buf == "go on"


def test_a_session_whose_folder_is_gone_says_so(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    ended(a, tmp_path, monkeypatch)
    a.m.info[f"main:{SESSION}"]["cwd"] = str(tmp_path / "gone")
    a.feed(["\r"])
    assert a.v.chat and "its folder is gone" in screen(a)
    say(a, "go on")
    assert "its folder is gone" in a.v.msg and not a.m.roots


# -- /stop --


def pressed(a: _wintop.App, *keys: str) -> str:
    """Each key by itself, a second after the one before it; the last frame."""
    out = ""
    for k in keys:
        a._entered -= 1
        if a.confirm and a.confirm.since is not None:
            a.confirm.since -= 1
        a.feed([k])
        out = screen(a)
    return out


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The commands that were run to stop something."""
    ran: list[list[str]] = []
    monkeypatch.setattr(_whub, "_call", lambda argv, **_: (ran.append(argv), (0, ""))[1])
    return ran


def stop_done(a: _wintop.App) -> None:
    end = time.monotonic() + 5
    while a._stopping and a._stopping[4] is None:
        assert time.monotonic() < end
        time.sleep(0.01)
    a.pump()


@pytest.mark.parametrize("inside", [False, True])
def test_stop_asks_and_then_ends_only_that_background_session(tmp_path: Path, alive: None, stops: list[list[str]], inside: bool) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    if inside:
        a.v.chat, a.v.target = True, f"main:{SESSION}"
    say(a, "/stop")
    out = screen(a)
    title = jobs(a)[0].description
    assert (
        title and f'Stop the background session "{title}"?' in out and JOB in out and "1 sub-agent at work in it" in out and "now: " in out
    )
    assert "❯ No" in out and "  Yes, stop it" in out and not stops
    out = pressed(a, "DOWN")
    assert "❯ Yes, stop it" in out and not stops
    pressed(a, "\r")
    assert a.v.msg.startswith("stopping ")
    stop_done(a)
    assert stops == [["claude", "stop", JOB]]
    assert a._stopping and "stopped:" not in a.v.msg  # claude said yes, but the process is still there
    (tmp_path / "sessions" / "1.json").unlink()
    a.pump()
    assert not a._stopping and a.v.msg == f"stopped: {title}"


@pytest.mark.parametrize(("h", "w"), [(14, 60), (15, 80), (24, 80), (45, 160)])
def test_the_question_of_stop_fits_a_low_window(tmp_path: Path, alive: None, h: int, w: int) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    job = a.selected()
    assert job
    job.description, job.now = "a title of many words " * 9, "a command with many words " * 9
    a._ask_stop(job, JOB, "/a/long/folder" * 20 + "/last")
    out = screen(a, h, w)
    assert "/last" in out
    assert a.confirm and "Stop the background session" in out and JOB in out and "1 sub-agent at work in it" in out
    assert "❯ No" in out and "  Yes, stop it" in out and (h < 24 or "now: " in out)
    a.confirm.lines += ["one more line"] * 40
    assert "not stopped: the window is too low" in screen(a, h, w) and not a.confirm  # said in the same frame


def test_a_question_ends_when_a_cli_gets_the_keys(tmp_path: Path, alive: None, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    say(a, "/stop")
    assert "❯ No" in screen(a) and a.confirm
    monkeypatch.setattr(_whub, "draw", lambda *_: [])
    a.focus = True  # one that was still starting
    a.draw(40, 140)
    assert not a.confirm and a.v.msg == "not stopped"


def test_stop_that_fails_says_so(tmp_path: Path, alive: None, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    monkeypatch.setattr(_whub, "_call", lambda argv, **_: (1, "no such job"))
    say(a, "/stop")
    screen(a)
    pressed(a, "DOWN", "\r")
    stop_done(a)
    assert "it still runs" in a.v.msg and "no such job" in a.v.msg and not a._stopping


@pytest.mark.parametrize(
    "keys",
    [["\r"], ["\x1b"], ["DOWN", "\x1b"], ["DOWN", "UP", "\r"], ["DOWN", "\x03"], ["y", "\r"], ["DOWN", "y"], ["DOWN", "LEFT"], ["\t"]],
)
def test_everything_but_the_chosen_yes_stops_nothing(tmp_path: Path, alive: None, stops: list[list[str]], keys: list[str]) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    say(a, "/stop")
    screen(a)
    pressed(a, *keys)
    assert not a.confirm and not a._stopping and not stops and a.v.msg.startswith("not stopped") | ("y" == keys[0])


def test_pasted_and_held_keys_stop_nothing(tmp_path: Path, alive: None, stops: list[list[str]]) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    for keys in (["DOWN", "\r"], ["\x1b", *"[200~", "DOWN", "\r", "\x1b", *"[201~"], ["DOWN", "\r", "\r"]):
        say(a, "/stop")
        screen(a)
        a._entered -= 1
        assert a.confirm and a.confirm.since
        a.confirm.since -= 1
        a.feed(keys)
        screen(a)
        assert not stops and not a._stopping
        a.confirm = None
    a.feed([*"/stop", "\r", "DOWN", "\r"])  # all in one read
    assert not stops


def test_another_process_than_the_one_named_is_not_stopped(tmp_path: Path, alive: None, stops: list[list[str]]) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path)
    say(a, "/stop")
    screen(a)
    pressed(a, "DOWN")
    in_background(a, tmp_path, jobId="89abcdef")
    pressed(a, "\r")
    assert not stops and not a._stopping and a.v.msg == "not stopped"


@pytest.mark.parametrize(
    ("what", "said"),
    [
        ("terminal", "stop it there"),
        ("helper", "only be stopped in that session"),
        ("other user", "no process runs"),
        ("bad id", "no process"),
    ],
)
def test_what_stop_cannot_stop_is_one_line(tmp_path: Path, alive: None, stops: list[list[str]], what: str, said: str) -> None:
    a = app(tmp_path)
    in_background(a, tmp_path, **{"terminal": {"kind": "interactive"}, "bad id": {"jobId": "--all"}}.get(what, {}))
    if what == "other user":
        a.m.rows[f"main:{SESSION}"]["uid"] = OTHER
    if what == "helper":
        a._select(next(j.id for j in jobs(a) if not j.id.startswith("main:")))
    say(a, "/stop")
    assert said in a.v.msg and not a.confirm and not stops and not a._stopping


def test_stop_leaves_a_stopped_background_session_alone(
    tmp_path: Path, alive: None, stops: list[list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """/open opens it again, but only an id of a process that runs may ever be stopped."""
    a = app(tmp_path)
    ended(a, tmp_path, monkeypatch, JOB)
    row = f"main:{SESSION}"
    a._select(row)
    assert a.ended(row)[1] == JOB and not a._look_running(row)[1]
    say(a, "/stop")
    screen(a)
    assert "no process runs this session" in a.v.msg and not a.confirm and not stops
    say(a, "/open")
    assert a.open and a.open[0] == ["claude", "attach", JOB]


def test_stop_on_a_conversation_from_here_ends_its_turn(tmp_path: Path, stops: list[list[str]], monkeypatch: pytest.MonkeyPatch) -> None:
    turns: list[str] = []
    monkeypatch.setattr(Live, "stop", lambda self: turns.append(self.id))
    a = app(tmp_path)
    conv = started(a)
    kid = conv.kid("k1", role="coder", desc="do it")
    a.enter(kid.id)
    say(a, "/stop")
    assert kid.state == "stopped" and not turns  # never its lead instead
    a.enter("")
    a._select(conv.id)
    say(a, "/stop")
    assert turns == [conv.id] and not a.confirm and not stops
    a.v.sel = None
    a.m.roots.clear()
    say(a, "/stop")
    assert "no row is marked" in a.v.msg


@pytest.mark.parametrize("marked", [True, False])
def test_stop_never_takes_another_row_for_the_marked_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, marked: bool) -> None:
    turns: list[str] = []
    monkeypatch.setattr(Live, "stop", lambda self: turns.append(self.id))
    a = app(tmp_path)
    one, two = started(a, "one"), started(a, "two")
    a.enter("")
    a.v.only_run = True
    a.v.sel, a.v.auto = (one.id, None) if marked else (None, one.id)  # by the user, or by itself
    screen(a)
    a.feed([*"/stop"])
    assert (job := a.selected()) and job.id == one.id
    a.m.roots.remove(one)  # and is no longer listed
    screen(a)
    a.feed(["\r"])
    assert not turns and "no row is marked" in a.v.msg and two.state == "running"
    a._select(two.id)
    say(a, "/stop")
    assert turns == [two.id]


# -- the keys of Claude Code and the commands of the hub --


def test_ctrl_c_interrupts_or_clears_and_the_second_one_leaves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    turns: list[str] = []
    monkeypatch.setattr(Live, "stop", lambda self: turns.append(self.id))
    a = app(tmp_path)
    conv = started(a)
    a.feed([*"half"])
    a.feed(["\x03"])
    assert turns == [conv.id] and a.v.buf == "half" and a.v.msg.endswith("Press Ctrl+C again to go back to Flow")
    a.feed(["\x03"])
    assert not a.v.chat and not a.quit
    a.feed([*"text"])
    a.feed(["\x03"])
    assert a.v.buf == "" and not a.quit and "Press Ctrl+C again to quit; this ends the 1 started here" in a.v.msg
    a.feed(["UP"])
    a.feed(["\x03"])
    assert not a.quit  # another key came between
    assert a.armed
    a.armed = a.armed[0], a.armed[1] - 3
    a.feed(["\x03"])
    assert not a.quit  # too late: it only says it again
    a.feed(["\x04"])
    assert not a.quit and "Press Ctrl+D again" in a.v.msg  # two different keys
    a.feed(["\x04"])
    assert a.quit


def test_ctrl_c_in_flow_never_stops_the_marked_row(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    a.feed(["LEFT"])
    a.feed(["\x03"])
    assert conv.state == "running" and "stopping" not in a.v.msg and not a.quit


def test_esc_twice_clears_and_keeps_the_text_in_the_history(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.feed([*"some words"])
    a.feed(["\x1b"])
    assert a.v.buf == "some words" and "Esc again" in a.v.msg
    a.feed(["\x1b"])
    assert a.v.buf == ""
    a.enter(started(a).id)
    a.feed(["UP"])
    a.feed(["UP"])
    assert a.v.buf == "some words"


@pytest.mark.parametrize("keys", [["\x1b", "\x1b"], ["\x03"]])
def test_up_brings_a_cleared_text_back_in_flow(tmp_path: Path, keys: list[str]) -> None:
    a = app(tmp_path)
    a.feed([*"some words"])
    for k in keys:
        a.feed([k])
    assert not a.v.buf
    a.feed(["UP"])
    assert a.v.buf == "some words" and a.hub.area == "input"
    for k in (*keys, "DOWN", "UP"):  # only right after it: else the arrows are for the list
        a.feed([k])
    assert not a.v.buf


def test_esc_with_nothing_to_close_keeps_the_place(tmp_path: Path) -> None:
    a = app(tmp_path)
    first = started(a, "one")
    started(a, "two")
    first.state = "done"
    a.enter(first.id)
    for _ in range(3):
        a.feed(["\x1b"])
    a.feed(["LEFT"])
    a.feed(["\x1b"])
    assert a.v.sel == first.id


def test_the_keys_that_edit_a_line(tmp_path: Path) -> None:
    a = app(tmp_path)
    for keys, buf, pos in (
        ([*"one two", "\x17"], "one ", 4),
        (["\x19", "\x01"], "one two", 0),
        (["\x0b"], "", 0),
        (["\x19", "\n", *"three", "\x01"], "one two\nthree", 8),
        (["\x04", "\x05"], "one two\nhree", 12),
        (["\x15"], "one two\n", 8),
        (["\x15"], "one two", 7),
        (["\x07", "\x12", "\x18"], "one two", 7),  # not in the hub
    ):
        for k in keys:
            a.feed([k])
        assert (a.v.buf, a.v.pos) == (buf, pos), keys


def test_question_mark_shows_the_shortcuts_until_the_next_key(tmp_path: Path) -> None:
    a = app(tmp_path)
    for h, w in ((14, 60), (24, 80), (45, 160)):
        a.feed(["?"])
        out = screen(a, h, w)
        assert "/ for commands" in out and "Ctrl+C twice to leave" in out and "Esc twice" in out and not a.v.buf, (h, w)
        a.feed(["\x1b"])
        assert "Ctrl+C twice to leave" not in screen(a, h, w)
    a.feed([*"why?"])
    assert a.v.buf == "why?" and not a.help


@pytest.mark.parametrize("chat", [True, False])
@pytest.mark.parametrize(("h", "w"), [(14, 60), (14, 80), (15, 80), (16, 80), (24, 80), (45, 160)])
def test_the_shortcuts_never_leave_a_low_window(tmp_path: Path, h: int, w: int, chat: bool) -> None:
    a = app(tmp_path)
    if chat:
        started(a)
    a.feed(["?"])
    assert min(y for y, *_ in a.draw(h, w)) >= 0
    out = screen(a, h, w)
    assert "/ for commands" in out and "Ctrl+C twice to leave" in out and ("back to Flow" if chat else "to open a row") in out
    assert h < 15 or "Ctrl+L to redraw" in out  # all of them


def test_ctrl_o_and_ctrl_t(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    conv.todos["1"] = ("pending", "a task")
    assert "a task" in screen(a)
    a.feed(["\x14"])
    assert "a task" not in screen(a)
    a.feed(["\x0f"])
    assert a.v.expand and not a.open


def test_commands_of_the_hub(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    for name, there in (
        ("steps", lambda: a.steps_view and a.v.chat),
        ("changes", lambda: a.hub.tab == 1 and not a.v.chat),
        ("trace", lambda: a.hub.tab == 2),
        ("kanban", lambda: a.hub.kanban),
        ("flow", lambda: not a.hub.kanban and not a.hub.tab),
        ("parents", lambda: a.tree),
        ("history", lambda: a.v.only_run),
        ("team", lambda: a.hub.area == "binding"),
        ("platforms", lambda: a.hub.area == "platforms"),
        ("start", lambda: a.picker),
    ):
        say(a, f"/{name}")
        assert there() and not a.v.buf and len(a.m.roots) == 1, name
    a.picker = None
    a.enter(conv.id)
    say(a, "/exit")
    assert not a.v.chat and not a.quit
    say(a, "/stop now")
    assert "takes nothing after its name" in a.v.msg and conv.state == "running"
    a.feed(["\x15"])
    say(a, "/quit")
    assert a.quit


def test_a_name_that_the_cli_has_is_the_cli_s(tmp_path: Path) -> None:
    a = app(tmp_path)
    conv = started(a)
    conv.commands = {"trace": "its own"}
    offered = a._commands()
    assert offered["trace"] == "its own" and offered["hub-trace"].startswith("hub: ")
    say(a, "/trace")
    assert a.v.chat and not a.hub.tab
    say(a, "/hub-trace")
    assert not a.v.chat and a.hub.tab == 2


def test_the_commands_of_the_hub_stand_first_in_the_list(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.feed(["/"])
    n = len(a._mine())
    assert {name for name, _ in a.completion()[:n]} == set(a._mine())


def test_enter_runs_the_marked_command_and_tab_only_completes(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.feed([*"/kanb"])
    a.feed(["\t"])
    assert a.v.buf == "/kanban " and not a.hub.kanban
    a.feed(["\x15", *"/kanb"])
    a.feed(["\r"])
    assert a.hub.kanban and not a.v.buf
    a.feed([*"/cd"])
    a.feed(["\r"])
    assert a.v.buf == "/cd "


def test_enter_only_completes_a_command_that_starts_with_other_letters(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    turns: list[str] = []
    monkeypatch.setattr(Live, "stop", lambda self: turns.append(self.id))
    a = app(tmp_path)
    a._select(started(a).id)
    a.enter("")
    for typed, name in (("/top", "/stop "), ("/xit", "/exit ")):
        say(a, typed)
        assert a.v.buf == name and not turns and not a.quit
        a.feed(["\x15"])
    say(a, "/top")
    a.feed(["\r"])  # seen as a whole now
    assert len(turns) == 1


def test_the_mark_in_the_list_stays_on_its_command(tmp_path: Path) -> None:
    a = app(tmp_path)
    a.feed(["/"])
    names = [n for n, _ in a.completion()]
    for _ in range(names.index("kanban")):
        a.feed(["DOWN"])
    screen(a)
    a.known["claude"] = {"cd": "its own", "changes": "its own"}  # the CLI has just said what it has
    a.feed(["\r"])
    assert a.hub.kanban and not a.v.buf
    a.feed(["/"])
    names = [n for n, _ in a.completion()]
    for _ in range(names.index("hub-cd")):
        a.feed(["DOWN"])
    screen(a)
    a.known["claude"] = {}  # and "hub-cd" is "cd" again
    a.feed(["\r"])
    assert a.v.buf == "/" and "choose again" in a.v.msg


def test_the_plain_frame_names_no_key_that_is_gone(tmp_path: Path) -> None:
    m = _wintop.Model([], {}, "")
    m.poll()
    for chat_on in (True, False):
        out = top.plain(top.frame(m, 40, 140, top.View(cwd=str(tmp_path), chat=chat_on)), 40, 140)
        assert "message for" in out and "Tab:" not in out and "Ctrl-O" not in out


def test_nothing_the_user_reads_has_caret_notation() -> None:
    import ast

    caret = re.compile(r"\^[A-Z\]]")
    folder = Path(_whub.__file__).parent
    for file in folder.glob("*.py"):
        for node in ast.walk(ast.parse(file.read_text("utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not caret.search(node.value), (file.name, node.lineno, node.value)
    text = (folder.parents[1] / "README.md").read_text("utf-8")
    assert "agent-top" in text and not caret.search(text)


@pytest.mark.parametrize("command", ["plan", "model haiku", "diff", "rename x", "effort high", "btw why", "help"])
def test_a_command_of_the_main_conversation_is_not_relayed_from_a_sub_agent(tmp_path: Path, command: str) -> None:
    a = app(tmp_path)
    be = a.m.backends["claude"] = _wclaude.Claude()
    be.why = ""
    conv = started(a)
    kid = conv.kid("k1", role="coder", desc="do it")
    said: list[str] = []
    be.tell = lambda conv, kid, text: said.append(text) or ""  # type: ignore[method-assign, func-returns-value]
    a.enter(kid.id)
    say(a, f"/{command}")
    assert not said and f"nothing sent: /{command.split()[0]} is for the main conversation, claude #{conv.n}" in a.v.msg
    assert a.v.buf == f"/{command}" and a.v.target == kid.id
    a.v.buf, a.v.pos = "", 0
    say(a, "/etc is the folder")  # no command of claude: it is a message
    assert said == ["/etc is the folder"]


@pytest.mark.parametrize("command", ["status", "resume", "hooks", "open"])
def test_what_opens_the_cli_from_a_sub_agent_names_the_main_conversation(tmp_path: Path, command: str) -> None:
    a = app(tmp_path)
    be = a.m.backends["claude"] = _wclaude.Claude()
    be.why = ""
    be.refuse = lambda conv: ""  # type: ignore[method-assign]
    conv = started(a)
    kid = conv.kid("k1", role="coder", desc="do it")
    conv.sid, conv.state = SESSION, "done"
    kid.end("done")  # over a running sub-agent the CLI is not opened (test_background)
    a.enter(kid.id)
    say(a, f"/{command}")
    assert f"opening the main conversation, claude #{conv.n}," in a.v.msg
    conv.proc = None
    assert a._open_pending() and f"the main conversation, claude #{conv.n}," in a.why
    a.open = None
    a.enter(conv.id)
    say(a, f"/{command}")
    assert a.why and "main conversation" not in a.why  # there it is what is on the screen


def test_bell_once_per_event_and_never_for_what_was_there_at_the_start(tmp_path: Path) -> None:
    a = app(tmp_path)
    rang: list[str] = []
    a.beep = lambda: rang.append(a.v.msg)

    def event(sid: str, name: str, ts: dt.datetime | None = None) -> None:
        at = (ts or dt.datetime.now(dt.UTC)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        a.m.ingest({"event": name, "session_id": sid, "uid": SID, "ts": at, "input": "go", "output": "ok", "source_tool": "claude-code"})

    def look() -> int:
        before, a._waited = len(rang), 0.0
        a.pump()
        a.pump()  # a redraw or the next tick must not repeat it
        return len(rang) - before

    long_ago = dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)
    event(SESSION, "UserPromptSubmit", long_ago)
    event(SESSION, "Stop", long_ago)
    assert look() == 0
    other = SESSION.replace("1", "2")
    event(other, "UserPromptSubmit", long_ago)  # read late, as with /history
    event(other, "Stop", long_ago)
    assert look() == 0
    event(SESSION, "UserPromptSubmit")
    assert look() == 0
    event(SESSION, "Stop")
    assert look() == 1 and "finished" in a.v.msg
    event(SESSION, "SessionEnd")  # closing it after its turn is not news
    assert look() == 0

    c = started(a)
    assert look() == 0
    c.state = "failed"
    assert look() == 1
    c.state = "running"
    assert look() == 0
    ask(c)
    assert look() == 1 and "needs you" in a.v.msg


def test_bell_for_a_sub_agent_and_a_session_elsewhere_that_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    waits: dict[str, dict[str, Any]] = {}
    other = SESSION.replace("1", "2")
    monkeypatch.setattr(_wtrans, "waiting", lambda: dict(waits))
    wait = {"for": "permission prompt", "kind": "interactive", "started": time.time(), "cwd": str(tmp_path)}
    waits[SESSION] = wait
    a = app(tmp_path)
    rang: list[str] = []
    a.beep = lambda: rang.append(a.v.msg)

    def look() -> int:
        before, a._waited = len(rang), 0.0
        a.pump()
        a.pump()
        return len(rang) - before

    def event(name: str) -> None:
        at = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        a.m.ingest({"event": name, "session_id": SESSION, "agent_id": "a1", "agent_type": "Explore", "uid": SID, "ts": at})

    assert look() == 0  # it waited already when agent-top started
    waits[other] = wait
    assert look() == 1 and "needs you" in a.v.msg
    del waits[other]
    assert look() == 0
    waits[other] = wait
    assert look() == 1
    event("SubagentStart")
    assert look() == 0
    event("SubagentStop")
    assert look() == 1 and "finished" in a.v.msg
