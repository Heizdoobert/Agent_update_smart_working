"""_wtrans: reading transcripts of sessions started elsewhere."""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

if sys.platform not in ("win32", "linux"):
    pytest.skip("Windows and Linux only", allow_module_level=True)

from agent_system.observe import _wtrans, chat  # noqa: E402

if sys.platform == "win32":
    from agent_system.observe import _win

SID = "0f8b6c1e-1111-4222-8333-944455556666"
AID = "a1b2c3d4e5f6"
EVIL = "a\x1b]0;owned\x07b\x1b[31mc\x9b32md\u202ee\u2066f\x00g"


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    projects, sessions = tmp_path / "projects", tmp_path / "sessions"
    (projects / "proj").mkdir(parents=True)
    sessions.mkdir()
    monkeypatch.setattr(_wtrans, "ROOT", str(projects))
    monkeypatch.setattr(_wtrans, "SESSIONS", str(sessions))
    monkeypatch.setattr(_wtrans, "LIVE_SECS", 0.0)
    return projects


def stamp(ago: float = 0) -> str:
    return (dt.datetime.now(dt.UTC) - dt.timedelta(seconds=ago)).isoformat()


def rec(typ: str, content: Any, **kw: Any) -> dict[str, Any]:
    msg = {"role": typ, "content": content}
    for k in ("model", "stop_reason"):
        if k in kw:
            msg[k] = kw.pop(k)
    return {"type": typ, "message": msg, "timestamp": stamp(), **kw}


def say(text: str, **kw: Any) -> dict[str, Any]:
    return rec("assistant", [{"type": "text", "text": text}], **{"stop_reason": "end_turn", **kw})


def dump(*records: dict[str, Any]) -> bytes:
    return b"".join(json.dumps(r, ensure_ascii=False).encode() + b"\n" for r in records)


def main_file(root: Path, *records: dict[str, Any]) -> Path:
    p = root / "proj" / f"{SID}.jsonl"
    p.write_bytes(dump(*records))
    return p


def agent_file(root: Path, *records: dict[str, Any], sub: str = "") -> Path:
    d = root / "proj" / SID / "subagents" / sub
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"agent-{AID}.jsonl"
    p.write_bytes(dump(*records))
    return p


def append(p: Path, data: bytes) -> None:
    with p.open("ab") as f:
        f.write(data)


def read(p: Path | str) -> _wtrans.Transcript:
    t = _wtrans.Transcript(str(p))
    t.poll()
    return t


def texts(t: _wtrans.Transcript, kind: str) -> list[str]:
    return [i.text for i in t.items if i.kind == kind]


def shown(t: _wtrans.Transcript) -> str:
    return "\n".join("".join(s for s, _ in ln) for i in t.items for ln in i.lines(100, True))


def junction(link: Path, target: Path) -> None:
    if sys.platform != "win32":
        link.symlink_to(target)
        return
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def created(pid: int) -> str:
    if sys.platform != "win32":
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    from ctypes import byref, wintypes

    h = _wtrans._k32.OpenProcess(0x1000, False, pid)
    t = [wintypes.FILETIME() for _ in range(4)]
    assert h and _wtrans._k32.GetProcessTimes(h, *map(byref, t))
    _wtrans._k32.CloseHandle(h)
    return str((t[0].dwHighDateTime << 32) | t[0].dwLowDateTime)


def register(pid: int, start: str | None = None, sid: str = SID, name: str = "", **kw: Any) -> Path:
    p = Path(_wtrans.SESSIONS) / (name or f"{pid}.json")
    d = {
        "pid": pid,
        "sessionId": sid,
        "procStart": start or created(pid),
        "pidDomain": "win32:host" if sys.platform == "win32" else _wtrans._domain(),
        "kind": "interactive",
        "status": "busy",
    }
    p.write_text(json.dumps({**d, **kw}))
    return p


# ---- find -------------------------------------------------------------------


def test_find(root: Path) -> None:
    main = main_file(root, say("x"))
    deep = agent_file(root, say("y"), sub="workflows/wf_1")
    assert _wtrans.find(SID) == str(main)
    assert _wtrans.find(SID, AID) == str(deep)
    assert _wtrans.find(SID, "nothere") is None
    newer = root / "other" / f"{SID}.jsonl"
    newer.parent.mkdir()
    newer.write_bytes(b"")
    os.utime(newer, (time.time() + 60,) * 2)
    assert _wtrans.find(SID) == str(newer)


@pytest.mark.parametrize("sid,agent", [("..", ""), (SID + "\n", ""), ("*", ""), (SID, "..\\x"), (SID, "a" * 65), (SID, AID + "\n")])
def test_find_rejects_ids(root: Path, sid: str, agent: str) -> None:
    agent_file(root, say("y"))
    main_file(root)
    assert _wtrans.find(sid, agent) is None


# ---- content ----------------------------------------------------------------


def test_records(root: Path) -> None:
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}
    bad = {"type": "tool_use", "id": "t2", "name": "Read", "input": {}}
    advise = {"type": "server_tool_use", "id": "s1", "name": "advisor", "input": {}}
    p = main_file(
        root,
        rec("user", "first prompt", cwd="C:\\work"),
        rec("user", "META", isMeta=True),
        rec("user", "SUMMARY", isCompactSummary=True),
        rec("user", "<task-notification>NOTIFY</task-notification>"),
        rec("user", "PEER", origin={"kind": "peer"}),
        rec("user", "<local-command-stdout>OUT</local-command-stdout>"),
        rec("user", "<command-name>/model</command-name><command-args>opus</command-args>"),
        rec("user", "SIDE", isSidechain=True),
        {"type": "system", "subtype": "x", "content": "SYSTEM"},
        rec("assistant", [{"type": "thinking", "thinking": "SECRET"}], model="claude-x", stop_reason="tool_use"),
        say("answer", uuid="u1"),
        say("answer", uuid="u1"),
        rec("assistant", [use, bad, advise], stop_reason="tool_use"),
        rec("assistant", [{"type": "advisor_tool_result", "tool_use_id": "s1", "content": {"type": "advisor_result", "text": "ADVICE"}}]),
        rec("user", [{"type": "tool_result", "tool_use_id": "t1", "content": [{"type": "text", "text": "files"}]}]),
        rec("user", [{"type": "tool_result", "tool_use_id": "t2", "content": "no", "is_error": True}]),
        {
            "type": "attachment",
            "attachment": {"type": "queued_command", "commandMode": "prompt", "prompt": "typed later", "origin": {"kind": "human"}},
        },
        rec("user", [{"type": "text", "text": "with picture"}, {"type": "image"}]),
        say("done"),
    )
    t = read(p)
    assert texts(t, "user") == ["first prompt", "/model opus", "typed later", "with picture\n[image]"]
    assert texts(t, "text") == ["answer", "done"]
    tools = {i.id: i for i in t.items if i.kind == "tool"}
    assert (tools["t1"].status, tools["t1"].text, json.loads(tools["t1"].inp)) == ("ok", "files", {"command": "ls"})
    assert (tools["t2"].status, tools["s1"].status) == ("fail", "ok")
    everything = shown(t)
    assert not any(w in everything for w in ("META", "SUMMARY", "NOTIFY", "PEER", "OUT", "SIDE", "SYSTEM", "SECRET"))
    assert (t.n, t.backend.name, t.sid, t.cwd, t.model, t.state) == (0, "claude", SID, "C:\\work", "claude-x", "done")
    assert t.title == "first prompt" and t.proc is None and not t.send("hi") and not t.pump()
    assert not t.poll()


def test_agent_meta(root: Path) -> None:
    p = agent_file(root, rec("user", "task", isSidechain=True, agentId=AID), say("ok", isSidechain=True))
    p.with_suffix(".meta.json").write_text(json.dumps({"agentType": "Explore", "description": "look", "model": "haiku", "finished": True}))
    t = read(p)
    assert (t.role, t.desc, t.model, t.title, t.state, t.sid, t.id) == (
        "Explore", "look", "haiku", "Explore: look", "done", SID, f"read:{SID}/{AID}",
    )  # fmt: skip


def test_nothing_hostile_survives(root: Path) -> None:
    use = {"type": "tool_use", "id": "t1", "name": EVIL, "input": {"command": EVIL}}
    p = agent_file(
        root,
        rec("user", EVIL, cwd=EVIL),
        rec("assistant", [{"type": "text", "text": EVIL}, use], model=EVIL),
        rec("user", [{"type": "tool_result", "tool_use_id": "t1", "content": EVIL}]),
        say(EVIL, isApiErrorMessage=True),
    )
    p.with_suffix(".meta.json").write_text(json.dumps({"agentType": EVIL, "description": EVIL}))
    t = read(p)
    out = shown(t) + t.role + t.desc + t.model + t.title + t.cwd
    closed = "\n".join("".join(s for s, _ in ln) for i in t.items for ln in i.lines(100, False))
    assert "owned" not in closed + t.role + t.desc + t.model + t.title + t.cwd and t.desc  # the expanded input is JSON: escapes stay text
    assert not set(out) & set("\x1b\x07\x00\x9b\u202e\u2066")


def test_half_line_and_split_character(root: Path) -> None:
    line = dump(say("h\u00e9llo"))
    cut = line.index("\u00e9".encode()) + 1
    p = main_file(root)
    append(p, line[:cut])
    t = read(p)
    assert t.items == []
    append(p, line[cut:])
    assert t.poll() and texts(t, "text") == ["h\u00e9llo"]


def test_only_new_bytes_truncation_and_replacement(root: Path) -> None:
    p = main_file(root, say("one"))
    t = read(p)
    append(p, b"not json\n[1]\n" + b"[" * 100_000 + b"\n" + dump(say("two")))
    assert t.poll() and texts(t, "text") == ["one", "two"]
    p.write_bytes(dump(say("cut")))  # shorter, same file
    assert t.poll() and texts(t, "text") == ["cut"] and "replaced or cut" in shown(t)
    p.write_bytes(dump(say("rewritten in place, and longer than before")))
    assert t.poll() and texts(t, "text") == ["rewritten in place, and longer than before"]
    new = p.with_name("new")
    new.write_bytes(p.read_bytes() + dump(say("swapped")))
    os.replace(new, p)
    assert t.poll() and texts(t, "text")[-1] == "swapped" and len(texts(t, "text")) == 2


@pytest.mark.parametrize("extra", [0, 3])
def test_tail(root: Path, monkeypatch: pytest.MonkeyPatch, extra: int) -> None:
    keep = dump(say("two"), say("three"))
    monkeypatch.setattr(_wtrans, "TAIL", len(keep) + extra)  # exactly at a line, and inside one
    t = read(main_file(root, say("one"), say("two"), say("three")))
    assert texts(t, "text") == ["two", "three"] and "older text is not shown" in texts(t, "note")[0]


def test_long_lines(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat, "LINE_CAP", 500)
    monkeypatch.setattr(_wtrans, "STEP", 400)
    p = main_file(root)
    t = read(p)
    append(p, dump(say("x" * 2000), say("after")))
    for _ in range(12):
        t.poll()
    assert texts(t, "text") == ["after"] and len(texts(t, "note")) == 1


def test_state_needs_a_live_process(root: Path) -> None:
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}
    p = main_file(root, rec("user", "go"), rec("assistant", [use], stop_reason="tool_use"))
    reg = register(os.getpid())
    t = read(p)
    assert t.state == "running" and t.items[-1].status == "run" and time.monotonic() - t.started > 0
    reg.unlink()
    assert t.poll() and t.state == "stopped" and t.items[-1].status == "fail"
    append(p, dump(rec("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "late"}])))
    assert t.poll() and (t.items[-1].status, t.items[-1].text) == ("ok", "late")


def test_work_older_than_the_process_is_dead(root: Path) -> None:
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}
    register(os.getpid())
    p = main_file(root, rec("assistant", [use], stop_reason="tool_use", timestamp=stamp(10**6)))
    assert read(p).state == "stopped"


def test_local_command_leaves_the_session_idle(root: Path) -> None:
    register(os.getpid())
    p = main_file(root, rec("user", "<command-name>/model</command-name>"), rec("user", "<local-command-stdout>ok</local-command-stdout>"))
    assert read(p).state == "done"


def test_path_on_another_drive(root: Path) -> None:
    refused(_wtrans.Transcript(f"Q:\\x\\{SID}.jsonl"), "")


def test_impossible_timestamp(root: Path) -> None:
    t = read(main_file(root, say("a", timestamp="0001-01-01T00:00:00"), say("b", timestamp="9999-12-31T23:59:59")))
    assert texts(t, "text") == ["a", "b"]


# ---- refusals ---------------------------------------------------------------


def refused(t: _wtrans.Transcript, why: str) -> None:
    for _ in range(3):
        t.poll()
    (note,) = t.items
    assert note.kind == "note" and why in note.text and "PRIVATE" not in note.text


@pytest.mark.parametrize("level", ["project", "subagents"])
def test_junction(root: Path, tmp_path: Path, level: str) -> None:
    real = agent_file(root, say("PRIVATE"))
    link = root / "proj" if level == "project" else root / "proj" / SID / "subagents"
    moved = tmp_path / "moved"
    link.rename(moved)
    junction(link, moved)
    assert _wtrans.find(SID, AID) is None
    refused(_wtrans.Transcript(str(real)), "a folder on the way is a link")


def test_hard_link(root: Path, tmp_path: Path) -> None:
    p = main_file(root, say("PRIVATE"))
    os.link(p, tmp_path / "second")
    refused(_wtrans.Transcript(str(p)), "hard link")


def test_foreign_owner(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    p = main_file(root, say("PRIVATE"))
    if sys.platform == "win32":
        monkeypatch.setattr(_win, "_my_owners", lambda: frozenset({"S-1-5-18"}))
    else:
        other = os.getuid() + 1
        monkeypatch.setattr(os, "getuid", lambda: other)
    refused(_wtrans.Transcript(str(p)), "another user")
    assert _wtrans.find(SID) is None


def test_outside_and_missing(root: Path, tmp_path: Path) -> None:
    out = tmp_path / f"{SID}.jsonl"
    out.write_bytes(dump(say("PRIVATE")))
    refused(_wtrans.Transcript(str(out)), "outside")
    refused(_wtrans.Transcript(str(root / "proj" / ".." / ".." / out.name)), "")
    refused(_wtrans.Transcript(str(root / "proj" / f"{SID}.jsonl")), "not there")


def test_read_only(root: Path) -> None:
    p = main_file(root, say("x"))
    os.chmod(p, 0o444)
    before = (p.read_bytes(), p.stat().st_mtime_ns)
    assert texts(read(p), "text") == ["x"]
    assert (p.read_bytes(), p.stat().st_mtime_ns) == before
    os.chmod(p, 0o666)


# ---- live_elsewhere ---------------------------------------------------------


def test_live(root: Path) -> None:
    assert _wtrans.live_elsewhere(SID) == ""
    me = os.getpid()
    register(me)
    assert str(me) in _wtrans.live_elsewhere(SID.upper())
    assert _wtrans.live_elsewhere(SID, {me}) == ""
    register(me, start="134000000000000000")  # the pid was reused
    assert _wtrans.live_elsewhere(SID) == ""
    for kw in ({"procStart": "Mon Dec 23"}, {"pidDomain": "wsl:x", "procStart": "134000000000000000"}):
        register(me, **kw)
        assert _wtrans.live_elsewhere(SID)  # cannot be compared


def test_exited_process_with_open_handle(root: Path) -> None:
    proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    register(proc.pid)
    assert _wtrans.live_elsewhere(SID)
    proc.communicate(b"")
    assert _wtrans.live_elsewhere(SID) == ""


@pytest.mark.parametrize(
    "raw",
    [
        f'{{"sessionId": "{SID}", "pid": ',
        f'{{"sessionId": "{SID}"}}',
        f'{{"sessionId": "{SID}", "pid": true}}',
        f'["{SID}"]',
    ],
)
def test_damaged_entry_naming_the_session(root: Path, raw: str) -> None:
    (Path(_wtrans.SESSIONS) / "1.json").write_text(raw)
    assert "damaged" in _wtrans.live_elsewhere(SID)


def test_damaged_entry_of_a_live_pid_or_of_nobody(root: Path) -> None:
    (Path(_wtrans.SESSIONS) / "x.json").write_text("garbage")
    assert _wtrans.live_elsewhere(SID) == ""
    (Path(_wtrans.SESSIONS) / f"{os.getpid()}.json").write_text("")
    assert "damaged" in _wtrans.live_elsewhere(SID)


def test_registry_refused_or_missing(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reg = register(os.getpid(), sid="other")
    os.link(reg, tmp_path / "second")
    assert "cannot be read" in _wtrans.live_elsewhere(SID)
    monkeypatch.setattr(_wtrans, "SESSIONS", str(tmp_path / "none"))
    assert "cannot be read" in _wtrans.live_elsewhere(SID)


def test_key_files_are_never_opened(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (Path(_wtrans.SESSIONS) / f"1.{SID}.key").write_text(SID)
    register(os.getpid())
    opened: list[str] = []
    if sys.platform == "win32":
        real = _win.open_regular
        monkeypatch.setattr(_win, "open_regular", lambda path, owner: opened.append(path) or real(path, owner))
    else:
        real_open = os.open

        def spy(path: str, flags: int, **kw: Any) -> int:
            if not flags & os.O_DIRECTORY:
                opened.append(path)
            return real_open(path, flags, **kw)

        monkeypatch.setattr(os, "open", spy)
    assert _wtrans.live_elsewhere(SID)
    assert opened and all(p.endswith(".json") for p in opened)


def test_unclosed_tags_take_no_time() -> None:
    began = time.monotonic()
    text = "<system-reminder>" * 100_000
    assert _wtrans._no_reminders(text) == text and _wtrans._tagged("<command-name>" * 100_000, "command-name") == ""
    assert time.monotonic() - began < 1
    assert _wtrans._no_reminders("a<system-reminder>x</system-reminder>b<system-reminder>c") == "ab<system-reminder>c"
    assert _wtrans._tagged("<command-name>/x</command-name>", "command-name") == "/x"


def test_who_waits_for_a_person(root: Path) -> None:
    register(os.getpid(), status="waiting", waitingFor="permission prompt\x1b[2J", kind="interactive")
    got = _wtrans.waiting()
    assert list(got) == [SID.lower()] and got[SID.lower()]["for"].startswith("permission prompt") and "\x1b" not in str(got)
    for kw in ({"status": "busy"}, {"status": 5}, {"status": "something new"}, {"status": "waiting", "start": "1"}):
        register(os.getpid(), **kw)  # type: ignore[arg-type]
        assert not _wtrans.waiting(), kw  # an unknown word, or a process that only has the number of the one that waited
    register(os.getpid(), status="waiting", startedAt=1 << 80)
    assert _wtrans.waiting()[SID.lower()] == {"for": "", "kind": "interactive", "cwd": "", "started": 0.0}
    (Path(_wtrans.SESSIONS) / "7.json").write_text("[" * 5000)
    (Path(_wtrans.SESSIONS) / "8.json").write_text("[]")
    assert len(_wtrans.waiting()) == 1


def test_who_waits_must_be_a_process_that_can_be_told(root: Path) -> None:
    proc = subprocess.Popen([sys.executable, "-c", ""])
    start = created(os.getpid())
    proc.wait()
    me = os.getpid()
    cases: list[tuple[int, dict[str, Any]]] = [
        (proc.pid, {"pidDomain": "other:host"}),
        (me, {"pidDomain": "other:host"}),
        (me, {"procStart": None}),
        (me, {"pidDomain": None}),
        (1 << 31, {}),
    ]
    kept = []
    for pid, kw in cases:
        reg = register(pid, start=start, status="waiting", **kw)
        if _wtrans.waiting():
            kept.append((pid, kw))
        reg.unlink()
    assert not kept  # nothing would ever take their "needs you" away
    register(me, pidDomain="other:host")
    assert _wtrans.live_elsewhere(SID)  # the guard against a second resume still counts them as alive


def test_a_live_process_that_waits_is_reported(root: Path) -> None:
    register(os.getpid(), status="waiting", waitingFor="a question")
    assert _wtrans.waiting()[SID.lower()]["for"] == "a question"
