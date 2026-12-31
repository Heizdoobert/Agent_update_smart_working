"""Conversations started from agent-top: parsers on real CLI output, text layout, and fake CLIs for send/resume/stop."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _wclaude, _winlive, chat, top

FIX = Path(__file__).parent / "fixtures"
posix = pytest.mark.skipif(sys.platform == "win32", reason="process groups and shebang scripts")

FAKE = """#!{py}
import json, os, signal, sys, time
if "--version" in sys.argv:
    sys.exit(0)
def out(**d):
    print(json.dumps(d), flush=True)
prompt = sys.stdin.read()
sid = sys.argv[sys.argv.index("--resume") + 1] if "--resume" in sys.argv else "sid-1"
out(type="system", subtype="init", session_id=sid)
out(type="stream_event", event=dict(type="message_start", message=dict(id="m1")))
out(type="stream_event", event=dict(type="content_block_start", content_block=dict(type="text", text="")))
for part in ("got ", prompt, " resumed" if "--resume" in sys.argv else " new", " events=" + os.environ["AGENT_EVENTS_DIR"]):
    out(type="stream_event", event=dict(type="content_block_delta", delta=dict(type="text_delta", text=part)))
if prompt == "hang":
    try:
        time.sleep(60)
    except KeyboardInterrupt:
        out(type="result", is_error=True, errors=["diagnostic"])
        sys.exit(1)
if prompt == "stubborn":
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    out(type="stream_event", event=dict(type="content_block_delta", delta=dict(type="text_delta", text=" ready")))
    time.sleep(60)
if prompt == "crash":
    sys.exit("boom \\x1b[31mred")
out(type="result", is_error=False, session_id=sid, total_cost_usd=0.5)
time.sleep(0.3)  # the real CLI also lives on for a moment after its result
"""


def conv(backend: str = "claude") -> chat.Conv:
    c = chat.Conv(1, chat.backends()[backend], ".", [], lambda *_: None)
    c.state = "running"
    return c


def replay(name: str, backend: str) -> chat.Conv:
    c = conv(backend)
    for line in (FIX / name).read_bytes().splitlines():
        c._line(line)
    return c


def shown(c: chat.Conv, width: int = 90, expand: bool = False) -> str:
    return "\n".join("".join(t for t, _ in ln) for ln in c.lines(width, expand))


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = tmp_path / "bin" / "claude"
    fake.parent.mkdir()
    fake.write_text(FAKE.format(py=sys.executable))
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent))
    m = top.Model([], {}, "")
    m.backends = chat.backends()
    for b in m.backends.values():
        b.probe()
    a = top.App(m, str(tmp_path))
    yield a
    a.close()
    assert not any(c.proc for c in m.convs)


def until(a: top.App, cond: Any, sec: float = 15) -> None:
    end = time.monotonic() + sec
    while not cond():
        assert time.monotonic() < end, [shown(c) for c in a.m.convs]
        a.pump()
        time.sleep(0.01)


# ---- parsers (all fixtures are real CLI output, trimmed: claude 2.1.355, opencode 2.5.0) ----


def test_claude_stream() -> None:
    c = replay("claude_stream.jsonl", "claude")
    assert [(i.name, i.status) for i in c.items if i.kind == "tool"] == [("Read", "ok"), ("Bash", "ok")]
    assert [i.text for i in c.items if i.kind == "text"] == [
        "Done. `a.txt` contains `hello`. `touch b.txt` created `/tmp/agent-top-scratch/b.txt` (0 bytes)."
    ]
    assert c.state == "done" and c.sid.startswith("fc9d20e6") and c.cost and c.cost > 0
    assert "touch b.txt && ls" in shown(c) and "hello\n" not in shown(c)  # one line per tool call …
    assert "│ 1    hello" in shown(c, expand=True)  # … until expanded


def test_claude_denied_permission_hints_at_the_real_cli() -> None:
    c = replay("claude_denied.jsonl", "claude")
    assert c.state == "permission" and "permission needed" in shown(c) and "/open" in shown(c)


def test_opencode_run_and_denied() -> None:
    c = replay("opencode_run.jsonl", "opencode")
    assert [(i.name, i.status) for i in c.items if i.kind == "tool"] == [("shell", "ok"), ("read", "ok")]
    assert c.sid.startswith("ses_") and "echo hi" in shown(c) and "done" in shown(c)
    assert replay("opencode_denied.jsonl", "opencode").denied
    c = conv("opencode")
    c._line(b'{"type":"error","sessionID":"ses_1","error":{"type":"provider.no-route","message":"Model unavailable: nope/nope"}}')
    assert c.state == "failed" and "Model unavailable" in shown(c)


def test_parsers_survive_garbage() -> None:
    for name in ("claude", "opencode"):
        c = conv(name)
        for line in (
            b"",
            b"plain",
            b"[]",
            b'{"type":"assistant"}',
            b'{"type":"stream_event","event":null}',
            b'{"type":"tool_use"}',
            b"\xff{",
        ):
            c._line(line)
        assert c.state == "running"


# ---- text ----


def test_clean_removes_everything_a_terminal_could_obey() -> None:
    assert chat.clean("a\x1b[31mb\x1b]52;c;eA==\x07c\x1bPq\x1b\\d\r\x9b2J\u202e\u200b\ttab") == "abcd2J    tab"
    assert chat.clean("Tie\u0302\u0301ng Vie\u0323\u0302t 漢字") == "Tiếng Việt 漢字"


def test_wrap_counts_cells() -> None:
    for text in ("漢字" * 30, "Tiếng Việt có dấu " * 9, "x" * 200, "a 漢 " * 40):
        lines = chat.wrap([(text, "")], 21, "  ")
        assert all(chat.wid("".join(t for t, _ in ln)) <= 21 for ln in lines) and len(lines) > 3
        assert "".join(t for ln in lines for t, _ in ln).replace(" ", "") == text.replace(" ", "")


def test_fmt_headings_bold_lists_code() -> None:
    lines = chat.fmt("## Title\n- one **two** `x`\n1. n\n```py\n# not a heading\n```\nend", 40)
    assert lines[0] == [("Title", "hi")] and ("two", "bold") in lines[1] and ("x", "code") in lines[1]
    assert ["".join(t for t, _ in ln) for ln in lines] == ["Title", "• one two x", "1. n", "│ # not a heading", "end"]


def test_conversation_memory_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat, "CONV_CAP", 1000)
    c = conv()
    for i in range(50):
        c.add(chat.Item("text", f"{i:03d}" + "x" * 97))
    assert len(c.items) == 10 and c.items[-1].text.startswith("049")


def test_a_cli_gets_glob_without_ignored_files_unless_the_user_says_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLAUDE_CODE_GLOB_NO_IGNORE", raising=False)
    assert chat.private_env()["CLAUDE_CODE_GLOB_NO_IGNORE"] == "false"
    assert _wclaude.work(_winlive.Duty("eggbot", "", False, False), "haiku")[1]["CLAUDE_CODE_GLOB_NO_IGNORE"] == "false"  # Dr. Eggbot runs without the rest
    monkeypatch.setenv("CLAUDE_CODE_GLOB_NO_IGNORE", "true")
    assert chat.private_env()["CLAUDE_CODE_GLOB_NO_IGNORE"] == "true"


# ---- the prompt line and fake CLIs ----


@posix
def test_send_streams_and_resumes(app: Any) -> None:
    app.feed(list("chào 漢字") + ["\r"])
    c = app.m.convs[0]
    until(app, lambda: c.state == "done")
    assert f"got chào 漢字 new events={os.devnull}" in shown(c) and "$0.5000" in shown(c)
    assert app.v.chat and app.v.target == c.id and app.v.buf == ""
    app.feed(list("again") + ["\r"])  # at once, while the first process is still shutting down
    until(app, lambda: "got again resumed" in shown(c) and c.state == "done")
    assert len(app.m.convs) == 1
    app.m.poll()
    screen = top.plain(top.frame(app.m, 40, 100, app.v), 40, 100)
    assert "got chào 漢字 new" in screen and "CLAUDE #1" in screen
    app.feed(["\x14"])
    assert "got again" not in "".join(t for e in app.m.stream for t, _ in e.segs)  # the shell stream stays metadata only
    if c.proc:  # else a loaded machine read the result and the exit at once
        app.feed(["\x0f"])
        assert app.open is None and "shutting down" in app.v.msg  # never two processes on one session
    until(app, lambda: not c.proc)
    app.feed(["\x0f"])
    assert app.open[0] == ["claude", "--resume", "sid-1"] and app.open[2]["AGENT_EVENTS_DIR"] == os.devnull


@posix
def test_stop_only_the_selected_conversation(app: Any) -> None:
    for text in ("hang", "stubborn"):
        app.v.target = "claude"
        app.feed([*text, "\r"])
    a, b = app.m.convs
    until(app, lambda: "got hang new" in shown(a) and "ready" in shown(b))
    app.feed(["\x03"])  # b is selected; it ignores SIGINT and gets SIGTERM 3 s later
    until(app, lambda: b.state == "stopped")
    assert a.state == "running" and "STOPPED" in shown(b)
    a.stop()
    until(app, lambda: a.state != "running")
    assert a.state == "stopped" and "diagnostic" not in shown(a)  # the real CLI calls an interrupt an error
    app.feed(["x", "\r"])
    until(app, lambda: b.state == "done")  # a stopped conversation can go on


@posix
def test_crash_shows_the_error(app: Any) -> None:
    app.feed([*"crash", "\r"])
    until(app, lambda: app.m.convs[0].state == "failed")
    assert "FAILED" in shown(app.m.convs[0]) and "boom red" in shown(app.m.convs[0])


@posix
def test_missing_and_broken_backends(app: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app.feed(["\t"])
    assert app.v.target == "opencode" and app.m.backends["opencode"].why == "not on PATH"
    app.feed([*"hi", "\r"])
    assert not app.m.convs and "not on PATH" in app.v.msg and app.v.buf == "hi"  # the text is not lost
    broken = Path(os.environ["PATH"]) / "opencode"
    broken.write_text("echo 'Error: postinstall script was not run.' >&2\nexit 1\n")
    broken.chmod(0o755)
    later = tmp_path / "later"
    later.mkdir()
    (later / "opencode").write_text("#!/bin/sh\nexit 0\n")
    (later / "opencode").chmod(0o755)
    monkeypatch.setenv("PATH", f"{broken.parent}:{later}")  # a working one further down PATH must not be used silently
    app.m.backends["opencode"].probe()
    app.feed(["\x15"])
    assert "unavailable: Error: postinstall script was not run." in top.plain(top.frame(app.m, 30, 100, app.v), 30, 100)


def test_line_editing(tmp_path: Path) -> None:
    m = top.Model([], {}, "")
    m.backends = chat.backends()
    a = top.App(m, str(tmp_path))
    a.feed(list("một hai") + ["\x17", "LEFT", "\x7f", "é"])
    assert a.v.buf == "mộé "
    a.feed(["\x1b"])
    assert a.v.buf == ""
    a.feed(list("\x1b[200~line 1\rline 2\x1b[201~"))  # a paste does not send
    assert a.v.buf == "line 1\nline 2" and not m.convs
    a.feed(list("\x1b[1;5D\x1b[F"))  # unknown key sequences type nothing
    assert a.v.buf == "line 1\nline 2"
    a.feed(["\x15", *f"/cd {tmp_path.parent}", "\r"])
    assert a.v.cwd == str(tmp_path.parent) and not m.convs
    a.feed(["UP"])
    assert a.v.buf.startswith("/cd ")
    a.feed(["DOWN", "\x11"])
    assert a.v.buf == "" and a.quit


@posix
def test_foreign_sessions_open_only_when_finished_and_own(tmp_path: Path) -> None:
    m = top.Model([], {}, "")
    m.backends = chat.backends()
    sid = "29990628-e068-481a-9d88-69b6045e0e96"

    def ev(name: str, uid: int) -> dict[str, Any]:
        return {"ts": "2026-12-21T10:00:00.000Z", "event": name, "session_id": sid, "uid": uid, "cwd": str(tmp_path), "meta": {}}

    uid = os.getuid()
    for end, owner, ok in ((False, uid, False), (True, uid, True), (True, uid + 1, False)):
        m.rows.clear()
        for name in ("UserPromptSubmit", "SessionEnd")[: 1 + end]:
            m.ingest(ev(name, owner))
        a = top.App(m, str(tmp_path))
        a.feed(["\x0f"])
        assert bool(a.open) is ok
        if a.open:
            assert a.open[:2] == (["claude", "--resume", sid], str(tmp_path)) and json.dumps(a.open[0])
