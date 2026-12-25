"""The link to the Supervisor: a START_BRIEF comes in from its uid only, a PUSHBACK_ALERT goes out before anything cuts it.

No test can chown: the uid that the inbox expects is set to our own (genuine) or another one (forged). What the kernel does
with a real second uid is not tested here.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import stat
import sys
import time
from pathlib import Path

import pytest

if sys.platform != "win32":
    import fcntl
from test_wpool import KEY, add, app, chief, config, end, got, hub, job, press, say  # noqa: F401

from agent_system.observe import _wclaude, _winlive, _wintop, _wpool, _wsuper, _wteam, _wteamrun, chat

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only: intake is off on Windows")
linux = pytest.mark.skipif(sys.platform != "linux", reason="intake needs /proc to see the mount of a file")

BRIEF = "START_BRIEF\nship the Việt release\n"


def link(hub: _wintop.App, uid: int | None = None) -> Path:  # noqa: F811
    """The inbox of the work folder, as the Supervisor set it up."""
    hub.m.pool.inbox.uid = os.getuid() if uid is None else uid
    box = Path(_wpool.where(hub.v.cwd), "inbox")
    box.mkdir(parents=True, exist_ok=True)
    box.chmod(0o755)
    return box


def drop(box: Path, name: str = "1.md", text: str = BRIEF, mode: int = 0o644) -> Path:
    path = box / name
    path.write_bytes(text.encode())
    path.chmod(mode)
    return path


def look(hub: _wintop.App) -> None:  # noqa: F811
    hub.m.pool.inbox.looked = 0.0
    hub.pump()


def taken(hub: _wintop.App, conv: _winlive.Live) -> None:  # noqa: F811
    """The CLI echoes what it was prompted with; `Said` has no uids of its own."""
    for text in got(hub, conv):
        conv.fate(text, "taken")


def notes(conv: chat.Conv) -> str:
    return "\n".join(i.text for i in conv.items if i.kind == "note")


def out(hub: _wintop.App) -> list[Path]:  # noqa: F811
    return sorted(Path(_wpool.where(hub.v.cwd), "outbox").glob("*.md"))


@linux
def test_supervisor_start_brief_intake(hub: _wintop.App) -> None:  # noqa: F811
    box = link(hub)
    drop(box)
    look(hub)  # no chief yet: it stays
    assert (box / "1.md").exists()
    cos = add(hub)
    look(hub)
    assert got(hub, cos) == [BRIEF]
    taken(hub, cos)
    end(cos)
    look(hub)
    assert got(hub, cos) == [BRIEF]  # once, although the file is still there
    say(hub, cos, "busy now")
    drop(box, "2.md", "START_BRIEF\nsecond\n")
    look(hub)
    assert [p for _, p in cos.waiting] == ["START_BRIEF\nsecond\n"]  # queued


@linux
def test_a_brief_that_was_consumed_is_not_replayed(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    look(hub)
    taken(hub, cos)
    end(cos)
    hub.m.pool = _wpool.Pool()  # agent-top starts again
    link(hub)
    look(hub)
    assert len(got(hub, cos)) == 2


@linux
@pytest.mark.parametrize("forge", ["owner", "group", "other", "symlink", "hardlink", "fifo", "dir-mode", "dir-link", "off"])
def test_a_forged_brief_is_refused(hub: _wintop.App, tmp_path: Path, forge: str) -> None:  # noqa: F811
    box, cos = link(hub, os.getuid() + 1 if forge == "owner" else None), chief(hub)
    if forge in ("symlink", "hardlink"):
        real = drop(tmp_path, "real")
        (os.symlink if forge == "symlink" else os.link)(real, box / "1.md")
    elif forge == "fifo":
        os.mkfifo(box / "1.md")
    elif forge == "dir-link":
        box.rmdir()
        (tmp_path / "other").mkdir(mode=0o755)
        drop(tmp_path / "other")
        box.symlink_to(tmp_path / "other")
    else:
        drop(box, mode={"group": 0o664, "other": 0o646}.get(forge, 0o644))
    if forge == "dir-mode":
        box.chmod(0o775)
    if forge == "off":
        hub.m.pool.inbox.uid = None
    look(hub)
    assert got(hub, cos) == ["the goal"]
    seen = notes(cos).count("refused")
    assert seen == (0 if forge == "off" else 1)
    look(hub)
    assert notes(cos).count("refused") == seen  # once


@linux
@pytest.mark.parametrize("text", ["START_BRIEF\n" + "x\n" * 50, "START_BRIEF\n" + "x" * 9000, "hello\n"])
def test_a_brief_that_is_no_brief_or_too_long_is_an_error(hub: _wintop.App, text: str) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box, text=text)
    look(hub)
    assert got(hub, cos) == ["the goal"] and "BriefError" in notes(cos) and "BriefError" in hub.v.msg


@linux
def test_fifty_lines_are_taken(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box, text="START_BRIEF\n" + "x\n" * 49)
    look(hub)
    assert len(got(hub, cos)) == 2


@linux
@pytest.mark.parametrize("kind", ["fuse", "fuse.sshfs", "fuseblk", "unreadable", "unknown"])
def test_a_brief_on_a_fuse_mount_is_refused(hub: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    table = tmp_path / "mountinfo"  # the real table, with every mount of the given type
    real = Path("/proc/self/mountinfo").read_text().splitlines()
    if kind.startswith("fuse"):
        table.write_text("".join(f"{line.split(' - ')[0]} - {kind} x rw\n" for line in real))
    elif kind == "unknown":
        table.write_text("")
    monkeypatch.setattr(_wsuper, "MOUNTS", str(table))
    look(hub)
    look(hub)
    assert got(hub, cos) == ["the goal"] and notes(cos).count("inbox refused") == 1


@linux
@pytest.mark.parametrize("deep", [0, 1, 2])  # the pool folder, `pool`, the config folder of agent-top
def test_a_symlink_on_the_way_to_the_inbox_is_refused(hub: _wintop.App, deep: int) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    part = box.parents[deep]
    part.rename(part.with_name("moved"))
    part.symlink_to(part.with_name("moved"))
    look(hub)
    look(hub)
    assert got(hub, cos) == ["the goal"] and notes(cos).count("inbox refused") == 1


@linux
@pytest.mark.parametrize("source", ["/dev/loop0", "/dev/loop12p1"])
def test_a_brief_on_a_loop_mount_is_refused(hub: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    table = tmp_path / "mountinfo"
    real = Path("/proc/self/mountinfo").read_text().splitlines()
    table.write_text("".join(f"{line.split(' - ')[0]} - ext4 {source} rw\n" for line in real))
    monkeypatch.setattr(_wsuper, "MOUNTS", str(table))
    look(hub)
    look(hub)
    assert got(hub, cos) == ["the goal"] and notes(cos).count("inbox refused: it is on a loop device") == 1


@linux
def test_a_brief_file_on_a_fuse_mount_is_refused(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    real = _wsuper._on_mount
    monkeypatch.setattr(_wsuper, "_on_mount", lambda fd: "FUSE" if stat.S_ISREG(os.fstat(fd).st_mode) else real(fd))
    look(hub)
    assert got(hub, cos) == ["the goal"] and "1.md refused: FUSE" in notes(cos)


@linux
def test_a_new_file_is_not_the_one_that_was_consumed(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    path = drop(box)
    look(hub)
    taken(hub, cos)
    end(cos)
    look(hub)
    assert "consumed" not in notes(cos)  # what this agent-top took itself is not news
    path.rename(box / "renamed.md")
    look(hub)
    look(hub)
    assert len(got(hub, cos)) == 2 and notes(cos).count("renamed.md skipped: already consumed") == 1
    old = (box / "renamed.md").stat()
    (tmp := drop(box, "tmp")).touch()
    os.utime(tmp, ns=(old.st_atime_ns, old.st_mtime_ns + 1))
    tmp.rename(box / "1.md")  # the same name and text, sent again
    look(hub)
    assert len(got(hub, cos)) == 3


@linux
def test_a_ledger_that_cannot_be_read_turns_intake_off(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    drop(box, "2.md")
    ledger = Path(_wpool.where(hub.v.cwd)).parent / _wsuper.LEDGER
    ledger.write_bytes(b"\xff\n")
    look(hub)
    look(hub)
    assert got(hub, cos) == ["the goal"] and hub.m.pool.inbox.uid is None
    assert notes(cos).count("intake is off") == 1 and "intake is off" in hub.v.msg
    assert ledger.read_bytes() == b"\xff\n"


@linux
def test_a_folder_named_like_a_brief_leaks_no_fd(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    (box / "x.md").mkdir(mode=0o755)
    look(hub)
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(5):
        look(hub)
    assert len(os.listdir("/proc/self/fd")) == before
    assert notes(cos).count("x.md refused: it is no regular file") == 1


def test_the_uid_comes_from_a_file_that_only_root_writes(tmp_path: Path) -> None:
    me = os.getuid()
    conf = drop(tmp_path, "uid", f"{me + 1}\n")
    assert _wsuper.supervisor_uid(str(conf), owner=me) == me + 1
    assert _wsuper.supervisor_uid(str(conf)) is None or me == 0  # it is ours, not root's
    for bad in (str(me), "0", "-1", "x", ""):
        drop(tmp_path, "uid", bad)
        assert _wsuper.supervisor_uid(str(conf), owner=me) is None
    drop(tmp_path, "uid", f"{me + 1}", 0o666)
    assert _wsuper.supervisor_uid(str(conf), owner=me) is None
    assert _wsuper.supervisor_uid(str(tmp_path / "none"), owner=me) is None


def test_pushback_verbatim_to_supervisor(hub: _wintop.App) -> None:  # noqa: F811
    cos = chief(hub)
    report = "PUSHBACK_ALERT\n\n  the spec is wrong: ĐỪNG\n" + "y" * 9000 + f"\nkey {KEY}\n\x1b[31mred\x07\nend"
    job(hub, said=report)
    (path,) = out(hub)
    want = report.replace(KEY, "[REDACTED]").replace("\x1b[31mred\x07", "red")
    assert path.read_bytes() == want.encode()
    assert path.stat().st_mode & 0o777 == 0o640
    hub.pump()
    assert "PUSHBACK_ALERT" in got(hub, cos)[1]  # the Chief of Staff gets it as before


def test_a_pushback_of_forty_lines_is_an_error_and_is_kept_whole(hub: _wintop.App) -> None:  # noqa: F811
    chief(hub)
    report = "PUSHBACK_ALERT\n" + "\n".join(f"line {n}" for n in range(39))
    role = job(hub, said=report)
    (path,) = out(hub)
    assert path.name.startswith("too-long-") and path.read_text() == report
    (run,) = hub.m.pool.runs.values()
    assert "PushbackTooLong" in run.result and "PushbackTooLong" in notes(role)
    out(hub)[0].unlink()
    job(hub, said="PUSHBACK_ALERT\n" + "\n".join(f"line {n}" for n in range(38)))
    assert out(hub)[0].name.startswith("pushback-")


def test_a_pushback_of_a_sub_agent(hub: _wintop.App) -> None:  # noqa: F811
    cos = add(hub)
    say(hub, cos, "the goal")
    kid = cos.kid("k", role="builder", desc="build")
    kid.add(chat.Item("text", "PUSHBACK_ALERT\nno"))
    kid.end()
    assert [p.read_text() for p in out(hub)] == ["PUSHBACK_ALERT\nno"]
    assert isinstance(kid, _winlive.Kid)


@pytest.mark.parametrize("handback", [False, True])
def test_a_pushback_that_the_hook_brings(hub: _wintop.App, tmp_path: Path, handback: bool) -> None:  # noqa: F811
    report = "PUSHBACK_ALERT\n" + "z" * 5000
    d = {"agent_type": "builder", "session_id": "ab12", "cwd": hub.v.cwd, "agent_id": "a1", "last_assistant_message": report}
    if handback:  # the report went through the tool, the last message says nothing of it
        use = {"type": "tool_use", "name": "SubagentHandback", "input": {"message": report}}
        log = tmp_path / "agent.jsonl"
        log.write_text(json.dumps({"type": "assistant", "message": {"content": [use]}}) + "\n")
        d |= {"last_assistant_message": "", "agent_transcript_path": str(log)}
    _wpool.keep(d)
    assert [p.read_text() for p in out(hub)] == [report]
    d["last_assistant_message"] = "PUSHBACK_ALERT\n" + "a\n" * 40
    d.pop("agent_transcript_path", None)
    with pytest.raises(_wsuper.PushbackTooLong):
        _wpool.keep(d)
    assert any("PushbackTooLong" in r.result for r in _wpool.read(_wpool.where(hub.v.cwd)))


def quit_(hub: _wintop.App) -> None:  # noqa: F811
    """agent-top ends and starts again: what the old process had locked is free."""
    for f in getattr(hub.m.pool.inbox, "locks", {}).values():
        f.close()
    hub.m.pool = _wpool.Pool()
    link(hub)


@linux
@pytest.mark.parametrize("how", ["esc", "quit"])
def test_a_brief_that_was_not_received_is_sent_again(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch, how: str) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    say(hub, cos, "busy now")
    drop(box)
    look(hub)
    look(hub)
    queued = [p for _, p in cos.waiting]
    assert queued == [BRIEF]  # once
    if how == "quit":
        cos._unqueue()  # as `quit` does; `quit` itself would close this one for good
        quit_(hub)
        end(cos)
    else:  # Esc
        cos.stop_at, cos.proc = 1.0, None  # no real process to signal
        cos.stop()
        end(cos)
        look(hub)
        assert got(hub, cos) == ["the goal", "busy now"] and not cos.waiting  # not against the Esc
    monkeypatch.setattr(cos.backend, "steer", lambda conv, text: "")  # `undo` would undo the fixtures too
    say(hub, cos, "go on")
    end(cos)
    look(hub)
    assert got(hub, cos)[-1] == BRIEF and "consumed" not in notes(cos)
    taken(hub, cos)
    end(cos)  # received now
    quit_(hub)
    look(hub)
    assert got(hub, cos).count(BRIEF) == 1 and "already consumed" in notes(cos)


@linux
def test_a_steered_brief_is_consumed_only_after_it_was_taken(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    monkeypatch.setattr(cos.backend, "steer", lambda conv, text: "u1")
    say(hub, cos, "busy now")
    drop(box)
    look(hub)
    ledger = Path(_wpool.where(hub.v.cwd)).parent / _wsuper.LEDGER
    cos.finish("done")  # the turn ends, the CLI starts another one for what is unread
    cos.wake()
    look(hub)
    assert ledger.read_text() == "" and len(cos.unread) == 1
    cos.unread.clear()
    cos.fate(BRIEF, "taken")
    end(cos)
    assert ledger.read_text().count("\n") == 1


@linux
def test_two_agent_top_do_not_send_the_same_brief(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    say(hub, cos, "busy now")
    drop(box)
    look(hub)
    first, hub.m.pool = hub.m.pool, _wpool.Pool()  # another one, while the first is alive
    link(hub)
    look(hub)
    assert len(cos.waiting) == 1 and first.inbox.locks


@linux
def test_a_held_ledger_lock_does_not_freeze(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)

    def frozen(*_: object) -> None:
        raise TimeoutError("claim waits for the lock")

    old = signal.signal(signal.SIGALRM, frozen)
    try:
        with open(Path(_wpool.where(hub.v.cwd)).parent / _wsuper.LEDGER, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            signal.alarm(3)
            look(hub)
            signal.alarm(0)
            assert got(hub, cos) == ["the goal"] and not hub.m.pool.why
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)
    look(hub)
    assert got(hub, cos) == ["the goal", BRIEF]


@linux
def test_a_carriage_return_in_a_mount_path_fakes_no_line(hub: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    real = Path("/proc/self/mountinfo").read_text().splitlines()
    ids = [line.split()[0] for line in real]
    fake = "".join(f"0 0 0:0 / /mnt/a\r{n} 1 0:1 / / rw - ext4 /dev/sda1 rw - tmpfs t rw\n" for n in ids)
    table = tmp_path / "mountinfo"
    table.write_bytes((fake + "".join(f"{line.split(' - ')[0]} - fuse x rw\n" for line in real)).encode())
    monkeypatch.setattr(_wsuper, "MOUNTS", str(table))
    look(hub)
    assert got(hub, cos) == ["the goal"] and "FUSE" in notes(cos)


def test_an_old_handback_is_not_sent_again_after_a_resume(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    use = {"type": "tool_use", "id": "h", "name": "SubagentHandback", "input": {"message": "PUSHBACK_ALERT\nno"}}
    lines = [
        {"type": "user", "message": {"content": "the job"}},
        {"type": "assistant", "message": {"content": [use]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "h", "content": "ok"}]}},
    ]
    log = tmp_path / "agent.jsonl"
    log.write_text("".join(json.dumps(x) + "\n" for x in lines))
    d = {"agent_type": "builder", "session_id": "ab12", "cwd": hub.v.cwd, "agent_id": "a1", "agent_transcript_path": str(log)}
    _wpool.keep(d | {"last_assistant_message": ""})
    with log.open("a") as f:
        f.write(json.dumps({"type": "user", "isMeta": True, "message": {"content": "The coordinator sent a message"}}) + "\n")
    _wpool.keep(d | {"last_assistant_message": "fixed"})
    assert [p.read_text() for p in out(hub)] == ["PUSHBACK_ALERT\nno"]


def real(hub: _wintop.App) -> tuple[Path, _winlive.Live, _wclaude.Claude]:  # noqa: F811
    """A Chief of Staff on the real claude driver, in a turn, with no process."""
    box, cos = link(hub), chief(hub)
    say(hub, cos, "busy now")
    cos.backend, cos.proc = _wclaude.Claude(), object()  # type: ignore[assignment]
    cos.backend.why = ""  # not "checking"
    drop(box)
    look(hub)
    return box, cos, cos.backend  # type: ignore[return-value]


def ledger(hub: _wintop.App) -> str:  # noqa: F811
    return (Path(_wpool.where(hub.v.cwd)).parent / _wsuper.LEDGER).read_text()


def result(be: _wclaude.Claude, cos: _winlive.Live, *uids: str, error: bool = False) -> None:
    be._result(cos, {"session_id": "s", "is_error": error, "errors": ["API Error"] if error else [], "user_message_uuids": [*uids]})


@linux
def test_a_failed_turn_does_not_send_a_brief_twice(hub: _wintop.App) -> None:  # noqa: F811
    _, cos, be = real(hub)
    (uid,) = cos.unread
    result(be, cos, error=True)  # the CLI keeps it and takes it in the turn it starts next
    look(hub)
    assert not cos.waiting and len(cos.unread) == 1 and hub.m.pool._flying
    result(be, cos, uid)
    look(hub)
    assert ledger(hub).count("\n") == 1 and not cos.waiting and not cos.unread


@linux
@pytest.mark.parametrize("steered", [True, False])
def test_a_brief_that_a_hook_refuses_is_recorded_as_refused(hub: _wintop.App, steered: bool) -> None:  # noqa: F811
    if steered:
        _, cos, be = real(hub)
    else:  # the brief is the prompt that starts the turn
        box, cos = link(hub), chief(hub)
        be = cos.backend = _wclaude.Claude()  # type: ignore[assignment]
        be.why = ""
        cos.proc = object()  # type: ignore[assignment]
        drop(box)
        look(hub)
    said = f"blocked by hook: no\n\nOriginal prompt: {BRIEF}"
    be._system(cos, {"subtype": "informational", "prompt_submit_outcome": {"kind": "blocked_by_hook"}, "content": said})
    result(be, cos)
    assert ledger(hub).endswith("\trefused\n") and "1.md refused by a hook" in notes(cos)
    assert not marks(hub)
    quit_(hub)
    look(hub)
    assert not cos.waiting and "1.md skipped: refused by a hook" in notes(cos)


@linux
def test_consume_waits_for_the_ledger_lock(hub: _wintop.App) -> None:  # noqa: F811
    _, cos, be = real(hub)
    (uid,) = cos.unread
    path = Path(_wpool.where(hub.v.cwd)).parent / _wsuper.LEDGER
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # another agent-top is claiming
        result(be, cos, uid)
        look(hub)
        assert ledger(hub) == "" and hub.m.pool.inbox.locks  # nobody else can take it meanwhile
    look(hub)
    assert ledger(hub).count("\n") == 1 and not hub.m.pool.inbox.locks


def opening(hub: _wintop.App) -> tuple[_winlive.Live, _wclaude.Claude, str]:  # noqa: F811
    """The brief is the prompt that starts a turn of the real claude driver, written and not yet echoed."""
    box, cos = link(hub), chief(hub)
    be = cos.backend = _wclaude.Claude()  # type: ignore[assignment]
    be.why = ""
    cos.proc = object()  # type: ignore[assignment]
    drop(box)
    look(hub)
    return cos, be, cos.mem["user"]


def echo(be: _wclaude.Claude, cos: _winlive.Live, uid: str) -> None:
    be._message(cos, {"type": "user", "isReplay": True, "uuid": uid, "message": {"role": "user", "content": BRIEF}})


@linux
def test_a_brief_that_is_echoed_after_esc_is_not_sent_again(hub: _wintop.App) -> None:  # noqa: F811
    cos, be, uid = opening(hub)
    cos.stop()
    result(be, cos, error=True)  # of the interrupted turn: it names nothing
    look(hub)
    assert not cos.waiting and hub.m.pool._flying  # in flight until the CLI names it
    echo(be, cos, uid)
    assert ledger(hub).count("\n") == 1 and not hub.m.pool._flying


@linux
@pytest.mark.parametrize("cancelled", [True, False])
def test_a_steered_brief_is_dropped_only_if_the_cli_cancelled_it(hub: _wintop.App, cancelled: bool) -> None:  # noqa: F811
    _, cos, be = real(hub)
    (uid,) = cos.unread
    cos.stop()
    assert not cos.unread and hub.m.pool._flying  # asked, not yet answered
    (rid,) = cos.mem["cancels"]
    be._response(cos, {"subtype": "success", "request_id": rid, "response": {"cancelled": cancelled}})
    assert bool(hub.m.pool._flying) is not cancelled and ledger(hub) == ""


@linux
def test_a_brief_whose_process_ended_without_naming_it_is_unconfirmed(hub: _wintop.App) -> None:  # noqa: F811
    cos, _, _ = opening(hub)
    cos.drop_unread()  # as `pump` does when the process is gone
    assert ledger(hub).count("\n") == 1 and "1.md is unconfirmed" in notes(cos)
    cos.proc = None
    quit_(hub)
    look(hub)
    assert not cos.waiting and not hub.m.pool._flying and "1.md skipped: unconfirmed" in notes(cos)


def marks(hub: _wintop.App) -> list[Path]:  # noqa: F811
    return list(Path(_wpool.where(hub.v.cwd)).glob("unconfirmed-*"))


@linux
def test_a_hard_kill_after_the_send_does_not_send_a_brief_again(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    look(hub)
    assert got(hub, cos) == ["the goal", BRIEF] and len(marks(hub)) == 1
    quit_(hub)  # killed: no event for what was written
    end(cos)
    look(hub)
    look(hub)
    assert got(hub, cos).count(BRIEF) == 1 and notes(cos).count("1.md skipped: unconfirmed") == 1
    assert ledger(hub).count("\n") == 1 and not hub.m.pool.inbox.locks
    quit_(hub)
    look(hub)
    assert notes(cos).count("1.md skipped: unconfirmed") == 2


@linux
def test_a_brief_that_was_taken_leaves_no_mark(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box)
    look(hub)
    taken(hub, cos)
    assert not marks(hub)


@pytest.mark.parametrize(
    ("line", "want"), [("START_BRIEF SB-20261225-03 — Việt", "SB-20261225-03"), ("START_BRIEF", None)]
)
def test_the_id_of_a_brief(line: str, want: str | None) -> None:
    text = f"{line}\nsee SB-1\n"
    assert _wsuper.brief_id(text) == (want or "B-" + hashlib.sha256(text.encode()).hexdigest()[:8])


@linux
def test_an_alert_has_its_ids_until_the_next_turn(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box, text="START_BRIEF SB-7\nship\n")
    look(hub)
    taken(hub, cos)
    kid = cos.kid("k", role="builder", desc="build it")
    kid.add(chat.Item("text", f"PUSHBACK_ALERT\nno, {KEY}"))
    kid.end()
    (path,) = out(hub)
    (run,) = hub.m.pool.runs.values()
    assert (run.brief, run.role, run.title, run.alert_id) == ("SB-7", "builder", "build it", path.stem)
    assert run.alert == "PUSHBACK_ALERT\nno, [REDACTED]"
    assert (kid.brief, kid.alert_id, kid.alert) == (run.brief, run.alert_id, run.alert)
    hub.m.pool.save()
    assert [(r.alert_id, r.brief) for r in _wpool.read(_wpool.where(hub.v.cwd))] == [(path.stem, "SB-7")]
    kid.wake()
    assert not kid.alert and not kid.alert_id and kid.brief == "SB-7"


def test_an_alert_that_the_hook_brings_has_its_id(hub: _wintop.App) -> None:  # noqa: F811
    d = {"agent_type": "builder", "session_id": "ab12", "cwd": hub.v.cwd, "agent_id": "a1", "last_assistant_message": "PUSHBACK_ALERT\nno"}
    _wpool.keep(d)
    (path,) = out(hub)
    (run,) = _wpool.read(_wpool.where(hub.v.cwd))
    assert (run.alert_id, run.alert, run.role) == (path.stem, "PUSHBACK_ALERT\nno", "builder")


def test_a_failed_job_with_a_long_pushback_shows_its_exit_code(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    class Cli:
        def work(self, duty: object, model: str) -> tuple[list[str], dict[str, str]]:
            dump = "print('PUSHBACK_ALERT'); print('x\\n' * 40); raise SystemExit(3)"
            return [sys.executable, "-c", dump], {}

        def worked(self, said: str, err: str, writes: bool) -> tuple[str, str, str]:
            return said.strip(), "", "no cost"

    monkeypatch.setitem(_wteamrun.CLIS, "codex", Cli())
    r = _wteam.duty(_wteam.defaults(), "builder")
    assert r
    role = {"platform": "codex", "model": "m", "text": r.text, "writes": r.writes, "shell": r.shell}
    text, ok = _wteamrun.run("builder", role, "build", _wteamrun.Job(), lambda: None)
    assert not ok and "failed (exit code 3)" in text
    cos = add(hub)
    say(hub, cos, "the goal")
    kid = cos.kid("k", role="builder", desc="build")
    kid.add(chat.Item("text", text))
    kid.end("failed", text.split("\n")[2])
    (path,) = out(hub)
    (run,) = hub.m.pool.runs.values()
    assert path.name.startswith("too-long-") and path.read_text() == text
    assert "exit code 3" in run.result and "PushbackTooLong" not in run.result + notes(kid)
    assert run.alert_id == path.stem


@pytest.mark.parametrize(
    "text",
    ["PUSHBACK_ALERT", "x\n**PUSHBACK_ALERT**\ny", "- \n\n> PUSHBACK_ALERT: 12\n", "see PUSHBACK_ALERT", "PUSHBACK_ALERT now", ""],
)
def test_the_alert_is_matched_as_before_and_fast(text: str) -> None:
    before = re.compile(rf"^[\W\d_]*{_wsuper.ALERT}[\W\d_]*$", re.M)
    assert _wpool._alert(text) == bool(before.search(text))
    started = time.monotonic()
    assert not _wpool._alert("-\n" * 55_000) and time.monotonic() - started < 1


# -- the Supervisor of agent-top ----------------------------------------------


def test_the_supervisor_has_no_tools_and_no_window(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    claude = hub.m.backends["claude"] = _wclaude.Claude()  # type: ignore[assignment]
    claude.why = ""
    sup = hub.supervisor()
    assert sup and sup.supervisor and hub.supervisor() is sup and not sup.proc and not sup.team and not sup.duty
    assert os.listdir(sup.cwd) == [] and stat.S_IMODE(os.stat(sup.cwd).st_mode) == 0o700
    argv = [*claude.launch(""), *claude.extra(sup)]
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv and "--safe-mode" in argv
    assert not {"--bare", "--settings", "--agents"} & set(argv)
    assert claude.no_window(sup) and not claude.no_window(add(hub))
    hub.enter(sup.id)
    press(hub, *"/open", "\r")
    assert hub._pending is None and not hub.open and "no tools" in hub.v.msg


def test_a_folder_that_is_not_empty_is_no_place_for_the_supervisor(hub: _wintop.App, config: Path) -> None:  # noqa: F811
    folder = config.parent / "supervisor"
    folder.mkdir(parents=True)
    (folder / "CLAUDE.md").write_text("x")
    assert hub.supervisor() is None and "empty folder" in hub.v.msg


def test_only_a_key_answers_a_held_request(hub: _wintop.App) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    said: list[bool] = []
    sup.ask(_winlive.Ask("x", sup, "t", "b", lambda allow, text: said.append(allow), held=True))
    sup.proc, sup.stop_at = object(), 1.0  # type: ignore[assignment]
    sup.ask(_winlive.Ask("y", sup, "t", "b", lambda allow, text: said.append(allow), held=True))
    sup.proc, sup.stop_at = None, 0.0
    sup.stop()
    sup.release()
    sup.quit()
    assert said == [] and [a.id for a in sup.asks] == ["x", "y"]
