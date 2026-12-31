"""The link to the Supervisor: a START_BRIEF comes in from its uid only, a PUSHBACK_ALERT goes out before anything cuts it.

No test can chown: the uid that the inbox expects is set to our own (genuine) or another one (forged). What the kernel does
with a real second uid is not tested here.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import signal
import stat
import sys
import time
from pathlib import Path
from typing import Any

import pytest

if sys.platform != "win32":
    import fcntl
from test_wpool import KEY, add, app, chief, config, end, got, hub, job, press, say  # noqa: F401

from agent_system.observe import (
    _wclaude,
    _whub,
    _winboard,
    _winlive,
    _wintop,
    _wintui,
    _wpool,
    _wsuper,
    _wteam,
    _wteamrun,
    _wtrans,
    chat,
    top,
)

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only: intake is off on Windows")
linux = pytest.mark.skipif(sys.platform != "linux", reason="intake needs /proc to see the mount of a file")

BRIEF = "START_BRIEF\nship the Việt release\n"
OWN = "START_BRIEF SB-7\nship\n"
PUMP = _winlive.Live.pump  # the real one: the fixture `hub` replaces it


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


def peek(hub: _wintop.App) -> None:  # noqa: F811
    """One look at the inbox: what is new is asked for, nothing is approved."""
    hub.m.pool.inbox.looked = 0.0
    hub.pump()


def asked(hub: _wintop.App) -> list[_winlive.Ask]:  # noqa: F811
    return [a for r in hub.m.roots for a in r.asks if a.held]


def show(hub: _wintop.App, late: float = 1.0) -> None:  # noqa: F811
    """The user is in the Supervisor session and has had the request on the screen for `late` seconds, scrolled to its end."""
    sup = hub.supervisor()
    assert sup
    if hub.v.target != sup.id or not hub.v.chat:
        hub.enter(sup.id)
    hub.draw(45, 160)
    assert hub.current_ask(), "nothing waits for the user"
    for _ in range(20):
        if not hub._ask_end:
            press(hub, "PGDN")
            hub.draw(45, 160)
    assert hub._ask_end
    hub._ask_at = time.monotonic() - late  # type: ignore[assignment]


def choose(hub: _wintop.App, *keys: str, late: float = 1.0) -> None:  # noqa: F811
    """Real keys on the request that is shown: DOWN, Enter approves; Enter alone denies."""
    show(hub, late)
    hub._entered = 0.0
    for k in keys:
        press(hub, k)
        hub.draw(45, 160)


def approve(hub: _wintop.App) -> None:  # noqa: F811
    """Approve all that waits, and go back to the screen that was there."""
    back = hub.v.target if hub.v.chat else ""
    for _ in list(asked(hub)):
        choose(hub, "DOWN", "ENTER")
    if asked(hub):
        raise AssertionError(f"not approved: {hub.v.msg}")
    if (hub.v.target if hub.v.chat else "") != back:
        hub.enter(back)


def look(hub: _wintop.App) -> None:  # noqa: F811
    peek(hub)
    approve(hub)


def send_now(hub: _wintop.App) -> None:  # noqa: F811
    """Approved while the Chief of Staff works, a brief waits; this is the user's "Send now"."""
    for w in list(hub.m.pool.waits):
        hub.m.pool.send_now(hub, w)


def taken(hub: _wintop.App, conv: _winlive.Live) -> None:  # noqa: F811
    """The CLI echoes what it was prompted with; `Said` has no uids of its own."""
    for text in got(hub, conv):
        conv.fate(text, "taken")


def notes(conv: chat.Conv) -> str:
    return "\n".join(i.text for i in conv.items if i.kind == "note")


def owned(n: int = 1, text: str = OWN) -> str:
    """`text` as it is asked and sent: with the id that agent-top gave as its `n`th of the day."""
    return _wsuper.named(text, f"SB-{time.strftime('%Y%m%d')}-{n:02}")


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
    assert not cos.waiting and [w.text for w in hub.m.pool.waits] == ["START_BRIEF\nsecond\n"]  # not into the running turn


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
    for _ in range(5):
        look(hub)
    held = []  # of the inbox alone: the rest of the process opens and closes its own at any time
    for fd in os.listdir("/proc/self/fd"):
        with contextlib.suppress(OSError):  # the one of this listing is gone by now
            held.append(os.readlink(f"/proc/self/fd/{fd}"))
    assert not [f for f in held if f.startswith(os.path.realpath(box))]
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
    send_now(hub)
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
        assert not hub.m.pool.waits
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
    send_now(hub)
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
    assert len(first.waits) == 1 and not hub.m.pool.waits and first.inbox.locks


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
    send_now(hub)  # into the running turn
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


def test_the_model_kept_for_the_supervisor(hub: _wintop.App, config: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    wrote: list[dict[str, Any]] = []

    def window(old: _wintop.App | None = None) -> tuple[_wintop.App, _winlive.Live]:
        if not (win := old):  # a new one, with nothing of the old
            win = _wintop.App(_wintop.Model([], {}, ""), hub.v.cwd)
        claude = win.m.backends["claude"] = _wclaude.Claude()  # type: ignore[assignment]
        claude.why = ""
        sup = win.supervisor()
        assert sup
        monkeypatch.setattr(sup, "write", wrote.append)
        monkeypatch.setattr(win.m.pool, "send", lambda root, text: not root.backend.prompt(root, text))
        return win, sup

    def start(sup: _winlive.Live) -> list[str]:  # what follows the fixed arguments at a start of its process
        argv = sup.backend.extra(sup)
        assert argv[: len(_wsuper.ARGS)] == _wsuper.ARGS
        return argv[len(_wsuper.ARGS) :]

    def command(sup: _winlive.Live, name: str, arg: str, ok: bool = True) -> dict[str, Any]:
        assert sup.backend._command(sup, name, arg)  # type: ignore[attr-defined]
        request = wrote[-1]["request"]
        answer = {"subtype": "success" if ok else "error", "request_id": sup.mem["cmd"][0], "error": "no"}
        sup.backend.read(sup, {"type": "control_response", "response": answer})
        return request

    def pick(win: _wintop.App, sup: _winlive.Live, model: str, effort: str) -> list[dict[str, Any]]:
        before = len(wrote)
        win._tune_conv(sup)
        p = win.picker
        assert p
        win.picker = None
        p.apply(p.models.index(model) if model else p.row, p.efforts.index(effort) if effort else p.effort)
        sent = [w["request"] for w in wrote[before:]]
        for _ in sent:  # one command waits for its answer at a time
            answer = {"subtype": "success", "request_id": sup.mem.pop("cmd")[0]}
            sup.backend._answered(sup, *("model", model) if sent.pop(0)["subtype"] == "set_model" else ("effort", effort), answer)  # type: ignore[attr-defined]
        return [w["request"] for w in wrote[before:]]

    set_model = {"subtype": "set_model", "model": "sonnet"}

    def set_effort(level: str | None) -> dict[str, Any]:
        return {"subtype": "apply_flag_settings", "settings": {"effortLevel": level}}

    win, sup = window(hub)
    assert start(sup) == []
    assert command(sup, "effort", "max") == set_effort("max")
    assert command(sup, "model", "sonnet") == set_model
    assert sup.effort == "max" and _wteam.chosen() == {"model": "sonnet", "effort": "max"}  # the CLI keeps it too
    command(sup, "model", "haiku", ok=False)
    command(sup, "effort", "low", ok=False)
    want = ["--model", "sonnet", "--effort", "max"]
    assert start(sup) == want
    other, second = window()
    assert start(second) == want and second.effort == "max" and _winboard.model_of(second) == "sonnet"
    assert command(second, "effort", "default") == set_effort(None)
    assert second.effort == "" and start(second) == ["--model", "sonnet"]
    assert start(sup) == want and sup.effort == "max"  # the first window starts with what it still shows
    assert command(second, "model", "default") == {"subtype": "set_model", "model": "default"}
    assert start(second) == [] and _wteam.chosen() == {"model": "", "effort": ""}
    assert command(sup, "effort", "high") == set_effort("high")
    assert _wteam.chosen() == {"model": "sonnet", "effort": "high"}  # of the window that changed last
    assert os.listdir(sup.cwd) == [] and "--model" not in sup.backend.extra(add(hub))

    file = config.parent / "supervisor.json"
    file.unlink()
    win, sup = window()
    command(sup, "effort", "max")
    assert pick(win, sup, "", "default") == [set_effort(None)]  # no set_model: the default model is not pinned
    assert start(sup) == [] and _wteam.chosen() == {"model": "", "effort": ""}
    command(sup, "effort", "max")
    assert pick(win, sup, "sonnet", "") == [set_model]
    assert start(sup) == ["--model", "sonnet", "--effort", "max"]

    for bad in ('{"model": "--tools", "effort": "huge"}', '{"model": 1, "effort": []}', "[1]", "{", "[" * 4000):
        file.write_text(bad)
        assert start(window()[1]) == [], bad


def test_default_in_any_case_is_the_reset(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    claude = hub.m.backends["claude"] = _wclaude.Claude()  # type: ignore[assignment]
    claude.why = ""
    sup = hub.supervisor()
    assert sup
    wrote: list[dict[str, Any]] = []
    monkeypatch.setattr(sup, "write", wrote.append)
    for name, arg, sent in (("model", "Default", {"model": "default"}), ("effort", "DEFAULT", {"settings": {"effortLevel": None}})):
        _wteam.keep(model="sonnet", effort="max")
        assert claude._command(sup, name, arg)
        assert sent.items() <= wrote[-1]["request"].items()
        claude._answered(sup, name, sup.mem.pop("cmd")[2], {"subtype": "success"})
        assert _wteam.chosen()[name] == ""
    Path(_wteam._choice_path()).write_text(json.dumps({"model": "Default", "effort": "Default"}))  # saved by an older build
    assert _wteam.chosen() == {"model": "", "effort": ""}


def test_the_row_of_a_supervisor_that_is_not_open_shows_what_it_starts_with(hub: _wintop.App) -> None:  # noqa: F811
    _wteam.keep(model="claude-sonnet-5-5", effort="low")
    assert _whub._sup_choice(None) == ("sonnet-5-5", "low")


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


# -- the Approve gate ----------------------------------------------------------


def told(hub: _wintop.App, answer: str) -> _winlive.Live:  # noqa: F811
    """A turn of the Supervisor that ends with that answer."""
    sup = hub.supervisor()
    assert sup
    say(hub, sup, "write it")
    end(sup, answer)
    hub.pump()
    return sup


def offer(hub: _wintop.App, how: str) -> str:  # noqa: F811
    """A brief that waits, `own` of the Supervisor here or from the `inbox`; its text."""
    if how == "own":
        told(hub, f"Here it is:\n```\n{OWN}```\n")
        return owned()
    drop(link(hub))
    peek(hub)
    return BRIEF


@pytest.mark.parametrize("how", ["own", pytest.param("inbox", marks=linux)])
def test_a_brief_reaches_the_chief_of_staff_only_by_the_key_and_once(hub: _wintop.App, how: str) -> None:  # noqa: F811
    cos = chief(hub)
    text = offer(hub, how)
    for _ in range(3):
        peek(hub)
    assert got(hub, cos) == ["the goal"] and [a.body for a in asked(hub)] == [text] and not cos.waiting
    (ask,) = asked(hub)
    brief = _wsuper.brief_id(text)
    assert ask.tool == f"START_BRIEF {brief}" and hub.m._conv_job(ask.who, time.monotonic()).needs_you.startswith(
        f"WAITING_HUMAN_APPROVAL {brief}"
    )
    show(hub)
    panel = hub.panel()
    assert panel and panel.choices == ("Deny", "Approve") and panel.row == 0
    choose(hub, "DOWN", "ENTER")
    assert got(hub, cos) == ["the goal", text] and not asked(hub)
    press(hub, "DOWN", "ENTER", "ENTER")
    peek(hub)
    assert got(hub, cos) == ["the goal", text] and not cos.waiting


@pytest.mark.parametrize("how", ["own", pytest.param("inbox", marks=linux)])
@pytest.mark.parametrize("guard", ["early", "held", "unread"])
def test_the_guards_of_the_request_hold_a_brief(hub: _wintop.App, how: str, guard: str) -> None:  # noqa: F811
    cos = chief(hub)
    if guard == "unread":
        long = "START_BRIEF SB-7\n" + "x\n" * 49
        if how == "own":
            told(hub, long)
        else:
            drop(link(hub), text=long)
            peek(hub)
        sup = hub.supervisor()
        assert sup
        hub.enter(sup.id)
        hub.draw(20, 100)
        hub._ask_at = time.monotonic() - 1
        assert not hub._ask_end
        press(hub, "DOWN")
        hub.draw(20, 100)
        hub._entered = 0.0
        press(hub, "ENTER")
    else:
        offer(hub, how)
        show(hub, late=0.4 if guard == "early" else 1.0)
        press(hub, "DOWN")
        hub.draw(45, 160)
        hub._entered = time.monotonic() if guard == "held" else 0.0
        press(hub, "ENTER")
    assert got(hub, cos) == ["the goal"] and len(asked(hub)) == 1
    words = {"early": "only just appeared", "held": "only just appeared", "unread": "scroll to the end"}
    assert words[guard] in hub.v.msg


@pytest.mark.parametrize("how", ["own", pytest.param("inbox", marks=linux)])
def test_a_denied_brief_is_gone(hub: _wintop.App, how: str) -> None:  # noqa: F811
    cos = chief(hub)
    offer(hub, how)
    choose(hub, "ENTER")  # Deny is chosen
    peek(hub)
    assert got(hub, cos) == ["the goal"] and not asked(hub) and not cos.waiting
    if how == "inbox":
        assert ledger(hub).count("\n") == 1 and not marks(hub)
        quit_(hub)
        peek(hub)
        assert got(hub, cos) == ["the goal"] and not asked(hub) and "already consumed" in notes(cos)


@linux
@pytest.mark.parametrize("how", ["esc", "dead", "release", "quit"])
def test_nothing_but_a_key_answers_a_brief(hub: _wintop.App, monkeypatch: pytest.MonkeyPatch, how: str) -> None:  # noqa: F811
    cos = chief(hub)
    offer(hub, "inbox")
    sup = hub.supervisor()
    assert sup
    if how == "esc":
        hub.enter(sup.id)
        hub.draw(45, 160)
        press(hub, "ESC", "ESC")
        sup.stop()
    elif how == "dead":
        sup.proc = object()  # type: ignore[assignment]
        monkeypatch.setattr(chat.Conv, "pump", lambda self: bool(setattr(self, "proc", None)) or True)
        PUMP(sup)
        assert not sup.proc
    elif how == "release":
        sup.proc = object()  # type: ignore[assignment]
        sup.release()
    else:
        for r in hub.m.roots:
            r.quit()
    peek(hub)
    assert got(hub, cos) == ["the goal"] and len(asked(hub)) == 1 and ledger(hub) == "" and not marks(hub)
    quit_(hub)  # agent-top starts again: its requests are gone with it, the file is still there
    sup.asks.clear()
    if how == "quit":
        hub.m.roots.clear()
        cos = chief(hub)
    peek(hub)
    assert [a.body for a in asked(hub)] == [BRIEF] and BRIEF not in got(hub, cos)


@pytest.mark.parametrize("where", ["user", "steered", "alert", "earlier", "stopped", "hand-over"])
def test_only_what_the_supervisor_wrote_in_this_turn_is_offered(
    hub: _wintop.App,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    where: str,
) -> None:
    cos = chief(hub)
    sup = hub.supervisor()
    assert sup
    if where == "user":
        say(hub, sup, OWN.strip())
        end(sup, "what about it?")
    elif where == "steered":
        monkeypatch.setattr(sup.backend, "steer", lambda conv, text: "u1")
        say(hub, sup, "write it")
        sup.send(OWN)
        assert sup.items[-1].kind == "user"
        end(sup, "noted")
    elif where == "alert":
        sup.send(f"[agent-top] PUSHBACK_ALERT alert_id=a\n{OWN}")
        end(sup, "noted")
    elif where == "earlier":
        told(hub, OWN)
        choose(hub, "ENTER")
        told(hub, "nothing new")
    elif where == "stopped":
        say(hub, sup, "write it")
        sup.add(chat.Item("text", OWN))
        sup.stop_at = 1.0
        end(sup)
    else:
        say(hub, sup, "write it")
        old = chat.Conv(9, sup.backend, "", [], lambda conv, name, tool: None)
        old.items[:] = [chat.Item("user", "x"), chat.Item("text", OWN)]
        _wtrans.hand_over(old, sup)
        end(sup)
    hub.pump()
    assert not asked(hub) and got(hub, cos) == ["the goal"]


@pytest.mark.parametrize("answer", [f"{OWN}{OWN}", "START_BRIEF SB-7\n" + "x\n" * 50, "START_BRIEF SB-7\n" + "x" * 9000])
def test_an_answer_that_is_no_one_brief_is_said(hub: _wintop.App, answer: str) -> None:  # noqa: F811
    sup = told(hub, answer)
    assert not asked(hub) and "no brief to approve" in notes(sup) and "no brief to approve" in hub.v.msg


def test_a_new_version_of_a_brief_replaces_the_old_one(hub: _wintop.App) -> None:  # noqa: F811
    cos = chief(hub)
    told(hub, OWN)
    show(hub)
    press(hub, "DOWN")
    assert hub.ask_row == 1
    sup = hub.supervisor()
    assert sup
    sup.send("shorter")  # the box takes no text while a request waits
    end(sup, "START_BRIEF\nship it better\n")
    better = owned(2, "START_BRIEF\nship it better\n")
    hub.pump()
    hub._entered = 0.0
    hub.draw(45, 160)
    press(hub, "ENTER")  # meant for the old one
    assert [a.body for a in asked(hub)] == [better] and hub.ask_row == 0
    assert f"Brief {_wsuper.brief_id(owned())} withdrawn, not sent: {_wsuper.brief_id(better)} replaces it" in notes(sup)
    assert got(hub, cos) == ["the goal"]
    choose(hub, "DOWN", "ENTER")
    assert got(hub, cos) == ["the goal", better]
    cos.fate(got(hub, cos)[-1], "taken")
    end(cos)
    hub.m.pool = _wpool.Pool()  # also a later agent-top knows what was sent
    told(hub, "START_BRIEF\nship it better\n")
    assert "THE SAME TEXT WAS SENT BEFORE" in asked(hub)[0].why


@linux
def test_the_text_that_was_shown_is_not_sent_once_the_file_is_changed(hub: _wintop.App) -> None:  # noqa: F811
    cos = chief(hub)
    box = link(hub)
    drop(box)
    peek(hub)
    drop(box, text="START_BRIEF\nsomething else\n")
    choose(hub, "DOWN", "ENTER")
    assert got(hub, cos) == ["the goal"] and "gone or was changed" in hub.v.msg  # neither text


def test_approve_starts_a_chief_of_staff_with_the_brief_alone(hub: _wintop.App) -> None:  # noqa: F811
    job(hub)  # a result that waits in the pool
    sup = told(hub, OWN)
    assert [r.role for r in hub.m.pool.runs.values()] == ["researcher"] and not [r for r in hub.m.roots if r.team]
    assert "none is open yet" in asked(hub)[0].why
    choose(hub, "DOWN", "ENTER")
    (cos,) = [r for r in hub.m.roots if r.team]
    assert got(hub, cos) == [owned()] and hub.v.target == sup.id and not asked(hub)


def test_a_chief_of_staff_is_started_in_the_folder_of_the_supervisor(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    # was: refused with "/cd there". The Supervisor is bound to its folder, so where the window is does not matter.
    told(hub, OWN)
    home, other = hub.v.cwd, another(hub, tmp_path)
    choose(hub, "DOWN", "ENTER")
    (cos,) = [r for r in hub.m.roots if r.team]
    assert got(hub, cos) == [owned()] and cos.cwd == home and hub.v.cwd == other


def test_a_brief_of_the_supervisor_that_is_not_received_waits_again(
    hub: _wintop.App,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cos = add(hub)
    say(hub, cos, "busy now")
    told(hub, OWN)
    choose(hub, "DOWN", "ENTER")
    send_now(hub)
    assert [p for _, p in cos.waiting] == [owned()]
    cos._unqueue()
    (wait,) = hub.m.pool.waits
    assert wait.paused == "it was not received" and "was not received" in notes(wait.sup) and not hub.m.pool._flying
    end(cos, "done")
    hub.pump()
    assert owned() not in got(hub, cos)  # only the user sends it on
    start, cos.proc = cos._start, None
    monkeypatch.setattr(cos, "_start", lambda: False)  # as with a session that is live in another terminal
    send_now(hub)  # it cannot start: not received, said at once
    assert hub.m.pool.waits == [wait] and "not received" in hub.v.msg and not hub.m.pool._flying
    monkeypatch.setattr(cos, "_start", start)
    cos.state = "done"
    send_now(hub)
    cos.fate(owned(), "unconfirmed")  # it may have been received: it is never sent again
    assert not hub.m.pool.waits and not hub.m.pool._flying and got(hub, cos).count(owned()) == 1


# -- the pushback on the board -------------------------------------------------


def helper(hub: _wintop.App, said: str, role: str = "builder") -> _winlive.Live:  # noqa: F811
    """A Chief of Staff with the brief SB-7 and a helper that ended with that answer, long ago enough to be folded."""
    cos = add(hub)
    say(hub, cos, "the goal")
    cos.brief = "SB-7"
    kid = cos.kid("k", role=role, desc="build it")
    kid.add(chat.Item("text", said))
    kid.end()
    hub.enter("")
    hub.pump()
    hub.m.active[kid.id] = (hub.m.active[kid.id][0], time.monotonic() - _wintop.FRESH - 1)
    return cos


def job_of(hub: _wintop.App, title: str = "build it") -> _wintop.Job:  # noqa: F811
    return next(j for j in hub.m.jobs() if j.description == title)  # type: ignore[return-value]


def test_a_pushback_is_red_on_the_board(hub: _wintop.App) -> None:  # noqa: F811
    helper(hub, "PUSHBACK_ALERT\nthe spec is wrong")
    j = job_of(hub)
    (run,) = hub.m.pool.runs.values()
    assert j.new and not j.needs_you and (j.alert_id, j.brief) == (run.alert_id, "SB-7")
    assert _winboard._sign(j) == ("!", "red", "pushback") and j.id in [x.id for x in hub.m.live(hub.m.jobs())]
    assert j.id in [x.id for x in _whub.lanes(hub.m.jobs())[2]]
    assert _whub.state_of("builder", hub.m.jobs()) == "failed"
    text = top.plain(hub.draw(45, 200), 45, 200)
    assert f"PUSHBACK_ALERT {run.alert_id} SB-7 the spec is wrong" in text and "1 PUSHBACK" in text
    assert "1 PUSHBACK" in top.plain(hub.draw(24, 60), 24, 60)
    hub.hub.kanban, hub.v.sel = True, j.id
    card = top.plain(hub.draw(45, 160), 45, 160)
    assert not hub.hub._card() and "Y" not in hub.hub.keys() and "N" not in hub.hub.keys() and "Merge" not in card
    hub.m.looked[j.id] = j.token  # opened
    assert not job_of(hub).new and _winboard._sign(job_of(hub))[1] == "red"
    assert "PUSHBACK" not in top.plain(hub.draw(45, 200), 45, 200).split("\n")[0]


def test_a_plain_helper_that_is_done_is_no_pushback(hub: _wintop.App) -> None:  # noqa: F811
    helper(hub, "done, all green")
    j = job_of(hub)
    assert not j.alert and not j.new and _winboard._sign(j)[2] == "done" and not _whub.lanes(hub.m.jobs())[2]
    assert j.id not in [x.id for x in hub.m.live(hub.m.jobs())] and _whub.state_of("builder", hub.m.jobs()) == "done"
    assert "PUSHBACK" not in top.plain(hub.draw(45, 200), 45, 200)


# -- the pushback in the Supervisor session -------------------------------------


def alerts(hub: _wintop.App, sup: _winlive.Live) -> list[str]:  # noqa: F811
    return [t for t in got(hub, sup) if t.startswith("[agent-top] PUSHBACK_ALERT")]


def test_a_pushback_goes_to_the_open_supervisor_once(hub: _wintop.App) -> None:  # noqa: F811
    helper(hub, f"PUSHBACK_ALERT\nno, {KEY}")
    (run,) = hub.m.pool.runs.values()
    hub.pump()
    assert not [r for r in hub.m.roots if r.supervisor]  # none is started for it
    sup = hub.supervisor()
    assert sup
    hub.pump()
    (said,) = alerts(hub, sup)
    assert f"alert_id={run.alert_id} brief_id=SB-7 role=builder job=build it\n" in said
    assert "no, [REDACTED]" in said and KEY not in said
    end(sup, OWN)
    hub.pump()
    hub.pump()
    assert len(alerts(hub, sup)) == 1 and [a.body for a in asked(hub)] == [owned()]
    assert all(owned() not in got(hub, r) for r in hub.m.roots if r.team)  # asked, not sent


@pytest.mark.parametrize("why", ["stopped", "asks", "running"])
def test_a_pushback_waits_until_the_supervisor_is_free(hub: _wintop.App, why: str) -> None:  # noqa: F811
    if why == "asks":
        sup = told(hub, OWN)
    else:
        found = hub.supervisor()
        assert found
        sup = found
        say(hub, sup, "hello")
        if why == "stopped":
            sup.stop_at = 1.0
            end(sup)
    helper(hub, "PUSHBACK_ALERT\nno")
    hub.pump()
    assert not alerts(hub, sup)
    if why == "asks":
        choose(hub, "ENTER")
        hub.pump()
        assert len(alerts(hub, sup)) == 1


def test_a_pushback_of_a_session_outside_agent_top(hub: _wintop.App) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    d = {"agent_type": "builder", "session_id": "ab12", "cwd": hub.v.cwd, "agent_id": "a1"}
    hub.m.born -= 1
    _wpool.keep(d | {"last_assistant_message": f"PUSHBACK_ALERT\nno {KEY}"})
    hub.m.pool._watched = 0.0
    hub.pump()
    (run,) = hub.m.pool.alerts.values()
    (said,) = alerts(hub, sup)
    assert f"alert_id={run.alert_id} " in said and "role=builder" in said and KEY not in said
    ev = {"uid": os.getuid(), "session_id": "ab12", "agent_id": "a1", "agent_type": "builder"}
    for event, ago in (("SubagentStart", 2), ("SubagentStop", 0)):
        ts = dt.datetime.now(dt.UTC) - dt.timedelta(seconds=ago)
        hub.m.ingest(ev | {"event": event, "ts": ts.isoformat()})
    j = next(j for j in hub.m.jobs() if j.id == "a1")
    assert j.alert_id == run.alert_id and j.new and _winboard._sign(j)[2] == "pushback"  # type: ignore[attr-defined, arg-type]
    end(sup, "noted")
    hub.m.pool._watched, hub.m.pool._stamps = 0.0, {}
    hub.pump()
    assert len(alerts(hub, sup)) == 1


# -- the area of the Supervisor ------------------------------------------------


@pytest.mark.parametrize(("h", "w"), [(45, 160), (24, 80), (14, 60)])
def test_the_area_of_the_supervisor(hub: _wintop.App, h: int, w: int) -> None:  # noqa: F811
    def shot() -> str:
        return top.plain(hub.draw(h, w), h, w)

    hub.m.pool.inbox.uid = None
    add(hub)
    assert "SUPERVISOR ●" not in shot() and "PUSHBACK_ALERT" not in shot()  # nothing to tell of
    told(hub, OWN)
    helper(hub, "PUSHBACK_ALERT\nno")
    hub.enter("")
    (run,) = hub.m.pool.runs.values()
    text = shot()
    if h < 20:
        assert "SUPERVISOR ●" not in text
        return
    assert ("SUPERVISOR ● claude #" in text) != hub.hub.sup_shown and f"WAITING_HUMAN_APPROVAL {_wsuper.brief_id(owned())}" in text
    assert f"PUSHBACK_ALERT {run.alert_id} · SB-7" in text
    sup = hub.supervisor()
    assert sup
    row = next(n for n, line in enumerate(text.split("\n")) if f"WAITING_HUMAN_APPROVAL {_wsuper.brief_id(owned())}" in line and "SUPERVISOR" not in line)
    x = next(a for y, a, b, i in hub.v.spots if y == row and i == sup.id)
    hub._click(row, x)
    assert hub.v.chat and hub.v.target == sup.id


def test_the_area_names_a_brief_that_runs_and_a_link_from_outside(hub: _wintop.App) -> None:  # noqa: F811
    hub.m.pool.inbox.uid = None
    cos = add(hub)
    say(hub, cos, "the goal")
    cos.brief = "SB-9"
    hub.enter("")
    assert "brief SB-9" not in top.plain(hub.draw(45, 160), 45, 160)  # no Supervisor, no uid, no alert: nothing
    hub.m.pool.inbox.uid = os.getuid() + 1
    text = top.plain(hub.draw(45, 160), 45, 160)
    assert "not started" in text and "not started: /supervisor" not in text and f"brief SB-9 running · CoS #{cos.n}" in text


# -- model, effort and folder of each role --------------------------------------


def test_every_role_shows_its_model_effort_and_folder(hub: _wintop.App) -> None:  # noqa: F811
    cos = add(hub)
    hub.enter(cos.id)
    assert "claude #1 · CoS · model default · effort default · " in hub.header()
    cos.model, cos.effort, cos.extra = "claude-opus-4-8-20260101", "high", ["--model", "sonnet"]
    cos.cwd = "/srv/a/very/long/way/to/the/project"
    hub.header_width = 52
    line = hub.header()
    hub.header_width = 200
    assert chat.wid(line) <= 52 and "opus-4-8 · effort high · …" in line and line.endswith("project")  # reported wins
    cos.model, cos.effort, cos.cwd = "", "", hub.v.cwd
    assert "sonnet · effort default" in hub.header()  # asked for

    hub.enter("")
    told(hub, OWN)
    sup = hub.supervisor()
    assert sup
    hub.enter("")
    assert _winboard.tail(cos.cwd, 12)[1:] in top.plain(hub.draw(45, 60), 45, 60).split("SUPERVISOR", 1)[1]
    hub.enter(sup.id)
    hub.header_width = 52
    assert "Supervisor · default · effort default · …" in hub.header()
    hub.header_width = 200
    assert "Supervisor" in hub.header() and hub.header().endswith(top._tilde(cos.cwd))  # not its own empty folder
    show(hub)
    panel = hub.panel()
    assert panel
    assert panel.lines[1:4] == [f"CoS: claude #{cos.n}", "sonnet · effort default", f"folder: {_winboard.tail(cos.cwd, 40)}"]
    cos.model, cos.effort = "claude-haiku-5-5", "low"  # read anew, also while the brief waits
    assert "haiku-5-5 · effort low" in hub.panel().lines  # type: ignore[union-attr]
    assert not got(hub, cos)  # nothing went without the key

    hub.enter("")
    hub.hub.area = "roles"
    text = top.plain(hub.draw(45, 60), 45, 60)
    assert "haiku-5-5 · effort low" in text and "sonnet · effort default" in text
    assert "agent-top/super" not in text  # the Supervisor is no role of the team


# -- the row of the Supervisor in the left panel --------------------------------


def test_the_supervisor_row_stands_above_the_roles_and_opens(hub: _wintop.App) -> None:  # noqa: F811
    def shot() -> str:
        return top.plain(hub.draw(45, 160), 45, 160)

    for own in hub.hub.cfg.values():
        own["active"] = False
    text = shot()
    assert text.index("SUPERVISOR") < text.index("not started") < text.index("+ add") < text.index("TEAM ROLES")
    hub.hub.area, hub.hub.role = "roles", 0
    hub.feed(["UP"])
    assert hub.hub.area == "supervisor"
    hub.supervisor().backend.efforts = ("low", "high")  # type: ignore[union-attr]  # as claude has
    hub.feed(["\x1b", "p"])
    assert hub.picker and hub.picker.who.startswith("claude #"), hub.v.msg  # Alt+P, as on a role
    hub.picker = None
    told(hub, OWN)
    cos = add(hub)
    hub.enter("")
    assert "brief waits" in shot()
    hub.hub.area = "supervisor"
    hub._entered = 0.0
    press(hub, "\r")
    sup = hub.supervisor()
    assert sup and hub.v.chat and hub.v.target == sup.id and asked(hub) and not got(hub, cos)


def test_a_low_window_cuts_the_supervisor_before_a_role(hub: _wintop.App) -> None:  # noqa: F811
    hub.hub.area = "roles"
    seen = set()
    for n in range(len(_whub.KINDS)):
        hub.hub.role = n
        text = top.plain(hub.draw(14, 160), 14, 160)
        assert "SUPERVISOR" not in text
        seen |= {kind for kind in _whub.KINDS if _whub.SHORT[kind] in text.split("TEAM ROLES", 1)[1]}
    assert seen == set(_whub.KINDS)
    hub.hub.area = "supervisor"
    assert "not started" in top.plain(hub.draw(14, 160), 14, 160)  # it has the keys


def test_the_box_and_the_delivery_follow_a_link_that_changed(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    a, b, way = tmp_path / "a", tmp_path / "b", tmp_path / "way"
    a.mkdir()
    b.mkdir()
    way.symlink_to(a, target_is_directory=True)
    first, second = add(hub, cwd=str(a)), add(hub, cwd=str(b))
    sup = hub.supervisor()
    assert sup and _wpool.where(str(way)) == _wpool.where(str(a))  # remembered from here on
    way.unlink()
    way.symlink_to(b, target_is_directory=True)
    hub.m.pool._hold(hub, sup, OWN, "1.md", "", str(way), "k")
    ask = asked(hub)[0]
    assert f"claude #{second.n}" in ask.why
    way.unlink()
    way.symlink_to(a, target_is_directory=True)  # changed again while the box is open
    ask.reply(True, "")
    assert not got(hub, first) and not got(hub, second) and "now leads to" in hub.v.msg
    way.unlink()
    way.symlink_to(b, target_is_directory=True)  # back to the folder that the box named
    asked(hub)[0].reply(True, "")
    assert got(hub, second) and not got(hub, first)


def test_a_pushback_is_not_told_by_an_old_memory_of_a_link(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    a, b, way = Path(hub.v.cwd), tmp_path / "b", tmp_path / "way"
    b.mkdir()
    way.symlink_to(a, target_is_directory=True)
    helper(hub, "PUSHBACK_ALERT\nno")  # of the folder `a`
    sup = hub.supervisor()
    assert sup and _wpool.where(str(way)) == _wpool.where(str(a))  # remembered from here on
    sup.project = str(way)
    way.unlink()
    way.symlink_to(b, target_is_directory=True)
    hub.pump()
    assert not alerts(hub, sup) and hub.m.pool._push  # it leads to `b` now: the pushback waits


# -- the Supervisor is no role of the team, and it keeps its folder ------------


def another(hub: _wintop.App, tmp_path: Path, name: str = "other") -> str:  # noqa: F811
    """The window is now in another folder."""
    folder = tmp_path / name
    folder.mkdir(exist_ok=True)
    hub.v.cwd = str(folder)
    return str(folder)


def send(hub: _wintop.App, text: str) -> None:  # noqa: F811
    hub.v.buf, hub.v.pos = text, len(text)
    hub.send()


def said(conv: _winlive.Live) -> list[str]:
    return [i.text for i in conv.items if i.kind == "user"] + [shown for shown, _ in conv.waiting]


def header_line(hub: _wintop.App) -> str:  # noqa: F811
    return top.plain(hub.draw(45, 160), 45, 160)


@pytest.mark.parametrize("first", ["fix the login bug", "review the plan", "hello"])
def test_the_supervisor_has_a_heading_of_its_own(hub: _wintop.App, first: str) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    say(hub, sup, first)
    jobs = hub.everyone()
    assert [j.group for j in jobs if j.conv is sup] == ["Supervisor"]
    assert {_whub.state_of(kind, jobs) for kind in _whub.KINDS} == {"idle"}
    rows = _winboard._role_rows(hub, hub.jobs(), None)  # type: ignore[arg-type]
    assert [r.text[0][0] for r in rows if r.text and r.text[0][1] == "sup_chip"] == [" SUPERVISOR "]


@pytest.mark.parametrize("to", ["@builder", "@eggbot", "@lead", "@research", "@qa", "@cos"])
def test_a_message_to_a_role_never_reaches_the_supervisor(hub: _wintop.App, to: str) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    say(hub, sup, "fix and review the plan, research it")
    end(sup, "ok")
    hub.enter(sup.id)
    send(hub, f"{to} go on")
    assert got(hub, sup) == ["fix and review the plan, research it"] and not sup.waiting
    (new,) = [r for r in hub.m.roots if r is not sup]
    assert said(new) == ["go on"]  # shown in it, also while Dr. Eggbot still prepares it


def test_an_open_role_gets_it_not_the_newer_supervisor(hub: _wintop.App) -> None:  # noqa: F811
    send(hub, "@builder one")
    builder = hub.m.roots[-1]
    sup = hub.supervisor()
    assert sup
    say(hub, sup, "fix the build")
    send(hub, "@builder two")
    assert "two" in said(builder) and got(hub, sup) == ["fix the build"]
    assert len(hub.m.roots) == 2


@pytest.mark.parametrize("moved", [False, True])
def test_a_waiting_brief_needs_you_and_the_cost_counts(hub: _wintop.App, tmp_path: Path, moved: bool) -> None:  # noqa: F811
    sup = told(hub, OWN)
    sup.cost = 1.25
    if moved:
        another(hub, tmp_path)
    hub.enter("")  # Flow: its top line
    assert "1 NEED YOU" in header_line(hub)
    assert hub.cost() == (None if moved else 1.25)  # the total is that of the folder of the top line


def test_a_brief_goes_to_the_folder_of_the_supervisor_not_of_the_window(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    cos = chief(hub)
    sup = hub.supervisor()
    assert sup and sup.project == hub.v.cwd
    say(hub, sup, "write it")
    other = another(hub, tmp_path)
    say(hub, sup, "and add tests")  # steered into the running turn
    end(sup, f"Here it is:\n```\n{OWN}```\n")
    hub.pump()
    there = chief(hub)
    assert there.cwd == other and f"to the Chief of Staff of {cos.cwd}" in asked(hub)[0].why
    choose(hub, "DOWN", "ENTER")
    assert got(hub, cos) == ["the goal", owned()] and got(hub, there) == ["the goal"]


def test_a_pushback_while_the_window_is_elsewhere_gets_a_brief_for_its_folder(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    home = hub.v.cwd
    another(hub, tmp_path)
    hub.m.pool._watched = 0.0
    hub.m.pool._stamps.clear()
    Path(_wpool.where(home)).mkdir(parents=True, exist_ok=True)
    hub.pump()
    assert _wpool.where(home) in hub.m.pool._stamps  # its pushbacks from outside are looked for
    told(hub, OWN)
    assert f"of {home}:" in asked(hub)[0].why


def test_cd_elsewhere_does_not_move_the_supervisor(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    home = sup.project
    hub.enter("")
    send(hub, f"/cd {another(hub, tmp_path)}")
    assert sup.project == home and hub.v.cwd != home
    hub.enter(sup.id)
    assert hub.header().endswith(top._tilde(home))
    assert _winboard.tail(home, 12)[1:] in header_line(hub)
    hub.enter("")
    # the SUPERVISOR row of the left panel; in a low window the area above the list instead
    for size, head in (((45, 160), "◈ SUPERVISOR"), ((26, 160), "SUPERVISOR ●")):
        lines = top.plain(hub.draw(*size), *size).split("\n")
        at = next(n for n, line in enumerate(lines) if head in line)
        shown = "\n".join(lines[at : at + 4])
        assert re.search(r"not_mov0(?![/\w])", shown), shown  # its folder, not that of the window, ".../other"


def test_cd_in_the_supervisor_binds_it_only_while_it_is_free(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    home, other = sup.project, str(tmp_path / "other")
    Path(home, "sub").mkdir()
    another(hub, tmp_path)
    hub.enter(sup.id)
    send(hub, "/cd sub")  # from its folder, not from that of the window
    assert sup.project == hub.v.cwd == os.path.join(home, "sub") and not hub.v.buf
    say(hub, sup, "write it")
    send(hub, f"/cd {other}")
    assert sup.project == os.path.join(home, "sub") and "turn" in hub.v.msg and hub.v.buf
    end(sup, f"```\n{OWN}```\n")
    hub.pump()
    hub._cd(f"/cd {other}")
    assert sup.project == os.path.join(home, "sub") and "brief" in hub.v.msg
    hub.v.buf = ""
    choose(hub, "ENTER")  # denied
    send(hub, "/cd /nowhere-at-all")
    assert sup.project == hub.v.cwd == os.path.join(home, "sub") and "no such directory" in hub.v.msg
    hub.v.buf = ""
    send(hub, f"/cd {other}")
    assert sup.project == other


def test_a_brief_for_a_folder_that_is_gone_is_kept(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    home = another(hub, tmp_path, "gone")
    told(hub, OWN)
    another(hub, tmp_path)
    os.rmdir(home)
    choose(hub, "DOWN", "ENTER")
    assert f"{home} is gone" in hub.v.msg and [a.body for a in asked(hub)] == [owned()]
    assert not [r for r in hub.m.roots if r.team]


def test_a_stray_file_in_the_supervisor_folder_is_named(hub: _wintop.App, config: Path) -> None:  # noqa: F811
    folder = config.parent / "supervisor"
    folder.mkdir(parents=True)
    (folder / "notes.txt").write_text("x")
    assert hub.supervisor() is None and "notes.txt" in hub.v.msg and str(folder) in hub.v.msg


def test_the_supervisor_is_told_only_pushbacks_of_its_project(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    home = sup.project
    there = another(hub, tmp_path)
    away = job(hub, "builder", "PUSHBACK_ALERT\nthe other project", name="claude", cwd=there)
    job(hub, "builder", "PUSHBACK_ALERT\nits own project", name="claude", cwd=home)
    hub.pump()
    (told_,) = alerts(hub, sup)
    assert "its own project" in told_
    end(sup, "noted")
    hub.pump()
    assert len(alerts(hub, sup)) == 1 and [r.folder for r in hub.m.pool._push.values()] == [there]  # it waits
    assert there in [r.folder for r in hub.m.pool.alerted]  # Telegram gets it all the same
    j = next(j for j in hub.m.jobs() if j.conv is away)
    assert _winboard._sign(j)[1:] == ("red", "pushback")


def test_a_pushback_after_cd_gets_no_brief_for_the_new_folder(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = told(hub, OWN)
    choose(hub, "DOWN", "ENTER")
    (cos,) = [r for r in hub.m.roots if r.team]
    other = another(hub, tmp_path)
    hub.enter(sup.id)
    send(hub, f"/cd {other}")  # while the Chief of Staff of the old folder still works
    assert sup.project == other and cos.state == "running"
    end(cos, "PUSHBACK_ALERT\nno")
    hub.pump()
    assert hub.m.pool.alerted and not alerts(hub, sup)


def test_cd_in_the_supervisor_is_ours_also_if_claude_has_one(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = hub.supervisor()
    assert sup
    sup.commands = {"cd": "Move this session to a new working directory"}
    home, other = sup.project, another(hub, tmp_path)
    hub.v.cwd = home
    hub.enter(sup.id)
    send(hub, f"/cd {other}")
    assert sup.project == other and not got(hub, sup)
    send(hub, f"/hub-cd {home}")
    assert sup.project == home and not got(hub, sup)


def test_approve_refuses_a_folder_that_became_a_link(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    home = another(hub, tmp_path, "a")
    told(hub, OWN)
    other = another(hub, tmp_path, "b")
    os.rmdir(home)
    os.symlink(other, home)
    choose(hub, "DOWN", "ENTER")
    assert f"now leads to {os.path.realpath(other)}" in hub.v.msg and [a.body for a in asked(hub)] == [owned()]
    assert not [r for r in hub.m.roots if r.team]


# -- the id of a brief, its author and the name on the box ---------------------


def test_agent_top_gives_each_brief_its_id(hub: _wintop.App) -> None:  # noqa: F811
    pool = os.path.dirname(_wpool.where(hub.v.cwd))
    Path(pool).mkdir(parents=True, exist_ok=True)
    Path(pool, "ids").write_text("in the way")
    sup = told(hub, OWN)  # the model wrote an id of its own
    hub.pump()
    assert not asked(hub) and notes(sup).count("No brief id can be made") == 1 and "the brief is kept" in hub.v.msg
    Path(pool, "ids").unlink()
    Path(pool, "ids").mkdir()
    Path(pool, "ids", _wsuper.brief_id(owned())).touch()  # another window, or an earlier start, has the first one
    hub.m.pool._tried.clear()
    hub.pump()
    (ask,) = asked(hub)
    assert ask.body == owned(2) and ask.tool == f"START_BRIEF {_wsuper.brief_id(owned(2))}"
    assert f"Supervisor {sup.name} · to the Chief of Staff of {hub.v.cwd}" in ask.why
    choose(hub, "ENTER")
    told(hub, "START_BRIEF\n" + "x" * 8175)  # fits as written, not with its id
    assert not asked(hub) and "with its id: more than 8192 bytes" in notes(sup)


@linux
def test_an_external_brief_keeps_its_id_and_its_pushback_is_not_told(hub: _wintop.App) -> None:  # noqa: F811
    box, cos = link(hub), chief(hub)
    drop(box, text=OWN)
    peek(hub)
    assert [(a.body, a.why.split(" · ")[0]) for a in asked(hub)] == [(OWN, "external Supervisor")]
    approve(hub)
    taken(hub, cos)
    end(cos, "PUSHBACK_ALERT\nno")
    hub.pump()
    sup = hub.supervisor()
    assert sup
    assert hub.m.pool.alerted or hub.m.pool._queued  # red and on Telegram all the same
    assert not alerts(hub, sup) and not hub.m.pool._push


def test_a_pushback_goes_to_the_author_of_its_brief(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sup = told(hub, "START_BRIEF ship the release\nnow\n")
    choose(hub, "DOWN", "ENTER")
    (cos,) = [r for r in hub.m.roots if r.team]
    taken(hub, cos)
    home, sup.project = sup.project, another(hub, tmp_path)  # `/cd` since
    end(cos, "PUSHBACK_ALERT\nno")
    hub.pump()
    (said_,) = alerts(hub, sup)
    assert f"brief_id={_wsuper.brief_id(owned())} " in said_ and "brief_title=ship the release\n" in said_
    assert f"That brief was for {home}; your briefs now go to {sup.project}" in said_
    end(sup, "noted")
    sup.closing = True  # its author is gone: nobody else is told, and it holds up no other
    say(hub, cos, "again")
    end(cos, "PUSHBACK_ALERT\nstill no")
    job(hub, "builder", "PUSHBACK_ALERT\nof no brief", name="claude", cwd=sup.project)
    new = hub.supervisor()
    assert new and new is not sup
    hub.pump()
    (only,) = alerts(hub, new)
    assert "of no brief" in only and len(hub.m.pool._push) == 1


# -- several Supervisors --------------------------------------------------------


def two(hub: _wintop.App, tmp_path: Path) -> tuple[_winlive.Live, _winlive.Live]:  # noqa: F811
    """A Supervisor of the start folder and one of `game`."""
    one = hub.supervisor()
    other = hub.add_supervisor(another(hub, tmp_path, "game"))
    assert one and other and one is not other
    hub.enter("")
    return one, other


def rows(hub: _wintop.App, h: int = 45) -> str:  # noqa: F811
    """The left panel."""
    return "\n".join(line.split("│")[1] for line in top.plain(hub.draw(h, 160), h, 160).split("\n") if line.startswith("│"))


def test_one_supervisor_for_each_folder_from_the_add_row_and_the_command(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one = hub.supervisor()
    assert one
    hub.hub.area, hub.hub.sup_at = "supervisor", _whub.ADD
    hub._entered = 0.0
    press(hub, "\r")
    assert hub.picker and hub.picker.folder == hub.v.cwd  # the folder of the window, to be taken or changed
    (tmp_path / "a" / "game").mkdir(parents=True)
    hub.picker.folder = str(tmp_path / "a" / "game")
    press(hub, "\r")
    game = hub._in_supervisor()
    assert game and game.name == "game" and game.project.endswith("game") and game.id != one.id
    send(hub, "/supervisor new")  # of the folder of the window, which has one
    assert hub._in_supervisor() is one and "has the folder" in hub.v.msg
    another(hub, tmp_path, "game")
    send(hub, "/supervisor new")
    third = hub._in_supervisor()
    assert third and third.name == "game 2"
    send(hub, "/supervisor GAME")
    assert hub._in_supervisor() is game
    assert len(_whub.open_sups(hub)) == 3 and all(s.proc is None for s in _whub.open_sups(hub))  # nothing is started


def test_each_row_has_its_own_state_and_what_needs_the_user_is_first(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    say(hub, game, "write it")
    end(game, f"```\n{OWN}```\n")
    hub.pump()
    choose(hub, "DOWN", "ENTER")
    (cos,) = [r for r in hub.m.roots if r.team]
    end(cos, "PUSHBACK_ALERT\nno")  # the brief of `game` was refused
    say(hub, one, "write it too")
    hub.enter("")
    shown = rows(hub)
    assert re.search(r"game +pushback", shown) and re.search(rf"{one.name[:12]}\S* +working", shown), shown
    assert shown.index("pushback") < shown.index("working")
    end(one, "```\nSTART_BRIEF\nmore\n```\n")
    hub.pump()
    shown = rows(hub)
    assert shown.count("brief waits") == 1 and shown.index("brief waits") < shown.index("pushback"), shown
    hub.hub.open_supervisor()
    assert hub._in_supervisor() is one  # its brief waits


def test_a_click_and_the_keys_of_a_row_are_about_that_row(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    for s in (one, game):
        s.backend.efforts = ("low", "high")  # type: ignore[union-attr]  # as claude has
    hub.draw(45, 160)
    y, x = next((y, a) for y, a, _, i in hub.v.spots if i == f"sup:{game.tag}")
    hub._click(y, x)
    assert hub._in_supervisor() is game
    hub.feed(["LEFT"])  # back on its row
    assert hub.hub.area == "supervisor" and hub.hub.sup_marked() is game
    hub.feed(["\x1b", "p"])
    assert hub.picker and hub.picker.who == f"claude #{game.n}"
    hub.picker = None
    hub.feed(["\x12"])  # Ctrl+R: a form, not the box of its chat, where Enter may answer a brief
    assert hub.picker and hub.picker.folder == "game"
    hub.feed(["\x15", *"web", "\r"])
    assert game.name == "web" and not hub.picker
    hub.enter(game.id)
    send(hub, "/rename close")
    assert game.name == "web" and "commands" in hub.v.msg
    send(hub, "/rename api")
    assert game.name == "api" and not got(hub, game)


def test_closing_a_supervisor_asks_for_its_brief_and_touches_no_other(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    for s in (one, game):
        say(hub, s, "write it")
        end(s, f"```\nSTART_BRIEF\nfor {s.name}\n```\n")
        hub.pump()
    hub.enter("")
    hub.hub.area, hub.hub.sup_at = "supervisor", game.tag
    hub.feed(["\x18"])
    assert not hub.confirm and not game.closing and "Ctrl+X again" in hub.v.msg
    hub.feed(["\x18"])
    q = hub.confirm
    assert q and q.keep == "Keep it open" and q.row == 0

    def answer(*keys: str) -> None:
        hub.draw(45, 160)
        assert hub.confirm
        hub.confirm.since = time.monotonic() - 1
        hub._entered = 0.0
        press(hub, *keys)

    answer("\r")
    assert not game.closing and [a for a in game.asks if a.held]
    send(hub, "/supervisor close")  # the marked row
    answer("DOWN")
    answer("\r")
    assert game.closing and not game.asks and "denied by you" in notes(game)
    assert not one.closing and [a.body.split("\n")[1] for a in asked(hub)] == [f"for {one.name}"]
    assert not [r for r in hub.m.roots if r.team]  # nothing was sent
    assert _whub.open_sups(hub) == [one]


def test_a_number_is_not_given_twice_after_one_was_closed(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    hub.close_sup(one)  # nothing was said in it: it is gone
    new = hub.add_supervisor(str(tmp_path))
    assert new and one not in hub.m.roots and new.id not in (one.id, game.id)
    hub.enter(new.id)
    hub.close_sup(new)  # the last of them, on the screen
    again = hub.add_supervisor(str(tmp_path))
    assert again and again.id not in (one.id, game.id, new.id) and not hub.v.chat


def test_cd_to_the_folder_of_another_supervisor_is_refused(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    home = one.project
    hub.enter(one.id)
    send(hub, f"/cd {game.project}")
    assert one.project == home and "game has the folder" in hub.v.msg and hub.v.cwd == game.project


@linux
def test_an_inbox_brief_is_asked_by_the_supervisor_of_its_folder(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    box = link(hub)  # of the start folder
    cos = add(hub)
    other, one = hub.add_supervisor(another(hub, tmp_path, "game")), hub.add_supervisor(cos.cwd)
    assert one and other
    drop(box)
    peek(hub)
    assert [a.who for a in asked(hub)] == [one]


def test_a_low_window_says_in_one_line_that_supervisors_are_there(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, _ = two(hub, tmp_path)
    say(hub, one, "write it")
    end(one, f"```\n{OWN}```\n")
    hub.pump()
    hub.enter("")
    hub.hub.area = "roles"
    shown = rows(hub, 16)
    assert "SUPERVISOR 2 · 1 waits" in shown and "Global Flow" not in shown, shown  # a narrow panel: the short form
    y, x = next((y, a) for y, a, _, i in hub.v.spots if i == "sup:*")
    hub._click(y, x)
    assert hub._in_supervisor() is one


def test_closing_asks_also_for_a_brief_without_an_id_yet(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    say(hub, game, "write it")
    end(game, f"```\n{OWN}```\n")  # offered, and no look has given it an id
    hub.close_sup(game)
    assert hub.confirm and not game.closing
    hub.confirm.run()
    hub.pump()
    assert game.closing and not asked(hub)


def test_a_pushback_for_a_closed_supervisor_stays_red_and_is_not_kept(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    say(hub, game, "write it")
    end(game, f"```\n{OWN}```\n")
    hub.pump()
    choose(hub, "DOWN", "ENTER")
    (cos,) = [r for r in hub.m.roots if r.team]
    taken(hub, cos)
    hub.close_sup(game)
    end(cos, "PUSHBACK_ALERT\nno")
    hub.enter("")
    hub.pump()
    assert not hub.m.pool._push and hub.m.pool.alerted  # Telegram gets it
    assert "1 PUSHBACK" in header_line(hub) and "pushback" not in rows(hub)  # not on the row of another


def test_a_key_in_the_title_of_a_brief_is_masked(hub: _wintop.App) -> None:  # noqa: F811
    for n, brief in enumerate((f"START_BRIEF use {KEY}\nnow\n", f"START_BRIEF\nuse {KEY}\n")):
        sup = told(hub, brief)
        choose(hub, "DOWN", "ENTER")
        (cos,) = [r for r in hub.m.roots if r.team]
        taken(hub, cos)
        end(cos, "PUSHBACK_ALERT\nno")
        hub.pump()
        hub.m.pool.save()
        said_ = alerts(hub, sup)[n]
        assert "brief_title=use " in said_ and KEY[:30] not in said_  # the title is cut: a part is a leak too
        assert KEY[:30] not in Path(_wpool.where(hub.v.cwd), hub.m.pool.name).read_text()
        end(sup, "noted")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX files")
def test_the_file_of_sent_briefs_is_no_link_and_no_fifo(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    sent = Path(os.path.dirname(_wpool.where(hub.v.cwd)), "supervisor.sent")
    sent.parent.mkdir(parents=True, exist_ok=True)
    victim = tmp_path / "victim"
    victim.write_text(_wsuper.same(OWN) + "\n")
    sent.symlink_to(victim)
    assert not _wpool._remembered(hub.v.cwd)
    with pytest.raises(OSError):
        _wpool._remember(hub.v.cwd, "START_BRIEF\nother\n")
    assert victim.read_text() == _wsuper.same(OWN) + "\n"
    sent.unlink()
    os.mkfifo(sent)

    def hung(*_: object) -> None:
        raise AssertionError("the FIFO hangs the screen")

    before = signal.signal(signal.SIGALRM, hung)
    signal.alarm(5)
    try:
        assert not _wpool._remembered(hub.v.cwd)
        with pytest.raises(OSError):
            _wpool._remember(hub.v.cwd, OWN)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def test_cd_is_refused_while_a_brief_waits_for_its_id(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    pool = Path(os.path.dirname(_wpool.where(hub.v.cwd)))
    pool.mkdir(parents=True, exist_ok=True)
    (pool / "ids").write_text("in the way")
    sup = told(hub, OWN)
    home, other = sup.project, tmp_path / "other"
    other.mkdir()
    hub.enter(sup.id)
    press(hub, *f"/cd {other}", "\r")
    assert sup.project == home and "a brief waits" in hub.v.msg


@pytest.mark.parametrize("author", ["closed", "external"])
def test_after_a_message_of_the_user_a_pushback_is_routed_by_folder(hub: _wintop.App, author: str) -> None:  # noqa: F811
    if author == "closed":
        sup = told(hub, OWN)
        choose(hub, "DOWN", "ENTER")
        (cos,) = [r for r in hub.m.roots if r.team]
        taken(hub, cos)
        sup.closing = True
    else:
        if sys.platform != "linux":
            pytest.skip("the intake of files is Linux only")
        box, cos = link(hub), chief(hub)
        drop(box, text=OWN)
        peek(hub)
        approve(hub)
        taken(hub, cos)
    end(cos, "done")
    was = cos.brief_by, cos.brief_external
    say(hub, cos, "/compact")
    end(cos, "done")
    assert (cos.brief_by, cos.brief_external) == was != ("", False)
    new = hub.supervisor()
    assert new
    say(hub, cos, "my own work")
    end(cos, "PUSHBACK_ALERT\nno")
    hub.pump()
    assert len(alerts(hub, new)) == 1
    end(new, "START_BRIEF\nanother\n")
    hub.pump()
    hub.pump()
    choose(hub, "DOWN", "ENTER")
    taken(hub, cos)
    assert cos.brief_by == new.tag and not cos.brief_external


@linux
def test_a_brief_of_the_supervisor_leaves_the_one_from_the_inbox_waiting(hub: _wintop.App) -> None:  # noqa: F811
    chief(hub)
    drop(link(hub))
    peek(hub)
    sup = hub.supervisor()
    assert sup
    sup.send("write it")  # not `say`: its Enter would answer the request
    end(sup, OWN)
    hub.pump()
    assert [a.body for a in asked(hub)] == [BRIEF, owned()]


def test_a_brief_without_an_id_holds_up_no_other_supervisor(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    Path(_wpool.where(one.project)).parent.mkdir(parents=True, exist_ok=True)
    Path(_wpool.where(one.project)).write_text("in the way")  # the pool of its folder cannot be made
    for s in (one, game):
        say(hub, s, "write it")
        end(s, f"```\n{OWN}```\n")
        hub.pump()
    assert [a.who for a in asked(hub)] == [game]


def test_close_is_about_the_marked_row_and_a_held_key_closes_one(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    web = hub.add_supervisor(another(hub, tmp_path, "web"))
    assert web
    hub.hub.sup_at = one.tag
    hub.enter(web.id)  # the last used is the marked one, not one that was marked before
    hub.enter("")
    assert hub.hub.sup_marked() is web
    hub.enter(web.id)
    hub.feed(["LEFT", "UP"])  # the mark is on `game`, `web` was used last
    assert hub.hub.sup_marked() is game
    hub.feed([*"/supervisor close", "\r"])
    assert game.closing and not one.closing and not web.closing
    hub.hub.area, hub.hub.sup_at = "supervisor", one.tag
    hub.feed(["\x18", "\x18", "\x18", "\x18"])
    assert one.closing and not web.closing


def test_a_waiting_box_names_it_anew_and_bare_supervisor_opens_it(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    one, game = two(hub, tmp_path)
    say(hub, one, "write it")
    end(one, f"```\n{OWN}```\n")
    hub.pump()
    hub.enter(game.id)  # the last used is not the one whose brief waits
    hub.enter("")
    send(hub, "/supervisor")
    assert hub._in_supervisor() is one
    body = asked(hub)[0].body
    send(hub, "/rename api")
    assert asked(hub)[0].why.startswith("Supervisor api · ") and asked(hub)[0].body == body


def test_the_top_line_counts_a_pushback_of_another_folder(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    _, game = two(hub, tmp_path)
    hub.v.cwd = str(tmp_path)
    say(hub, game, "write it")
    end(game, f"```\n{OWN}```\n")
    hub.pump()
    choose(hub, "DOWN", "ENTER")
    (cos,) = [r for r in hub.m.roots if r.team]
    hub.v.cwd = another(hub, tmp_path, "elsewhere")
    end(cos, "PUSHBACK_ALERT\nno")
    hub.enter("")
    hub.pump()
    assert "1 PUSHBACK" in header_line(hub)


# -- a brief approved while the Chief of Staff works ---------------------------


def busy_chief(hub: _wintop.App) -> _winlive.Live:  # noqa: F811
    cos = chief(hub)
    say(hub, cos, "busy now")
    return cos


def approved(hub: _wintop.App, how: str = "own") -> str:  # noqa: F811
    """A brief of that kind, approved by the keys; its text."""
    text = offer(hub, how)
    choose(hub, "DOWN", "ENTER")
    assert not asked(hub), hub.v.msg
    return text


def click(hub: _wintop.App, word: str, late: float = 1.0) -> None:  # noqa: F811
    hub.draw(24, 80)
    hub.wait_seen = (hub.wait_seen[0], hub.wait_seen[1] - late)
    y, x = next((y, a) for y, a, _, hit in hub.v.spots if hit == f"wait:{word}")
    press(hub, f"CLICK {y} {x}")


def test_approved_briefs_wait_and_go_one_per_turn_in_their_order(hub: _wintop.App) -> None:  # noqa: F811
    cos = busy_chief(hub)
    told(hub, OWN)
    choose(hub, "DOWN", "ENTER")
    told(hub, "START_BRIEF\nsecond\n")
    choose(hub, "DOWN", "ENTER")
    first, second = owned(), owned(2, "START_BRIEF\nsecond\n")
    assert got(hub, cos) == ["the goal", "busy now"] and not cos.waiting and not cos.unread
    assert [w.text for w in hub.m.pool.waits] == [first, second] and not cos.brief  # not its author yet
    job(hub)  # a result that the Chief of Staff does not have yet
    end(cos, "done")
    hub.pump()
    hub.pump()
    assert got(hub, cos)[2:] == [first]  # the brief goes before pool results
    taken(hub, cos)
    assert cos.brief == _wsuper.brief_id(first) and cos.brief_by == hub.supervisor().tag  # type: ignore[union-attr]
    end(cos, "done")
    hub.pump()
    assert got(hub, cos)[2:] == [first, second] and not hub.m.pool.waits


def test_a_double_click_acts_on_one_brief(hub: _wintop.App) -> None:  # noqa: F811
    cos = busy_chief(hub)
    for text in (OWN, "START_BRIEF\nsecond\n"):
        told(hub, text)
        choose(hub, "DOWN", "ENTER")
    hub.enter(hub.supervisor().id)  # type: ignore[union-attr]
    click(hub, "back")
    y, x = next((y, a) for y, a, _, hit in hub.v.spots if hit == "wait:back")
    press(hub, f"CLICK {y} {x}")  # on the old frame
    assert len(hub.m.pool.waits) == 1
    click(hub, "back", late=0.0)  # the next brief has only just appeared
    assert len(hub.m.pool.waits) == 1 and "Click again" in hub.v.msg
    end(cos, "done")
    hub.pump()
    press(hub, f"CLICK {y} {x}")  # it went by itself
    assert not hub.m.pool.waits and got(hub, cos)[-1] == owned(2, "START_BRIEF\nsecond\n")


@linux
def test_an_inbox_brief_is_marked_only_when_it_is_really_sent(hub: _wintop.App) -> None:  # noqa: F811
    cos = busy_chief(hub)
    text = approved(hub, "inbox")
    look(hub)
    assert not marks(hub) and not ledger(hub) and not asked(hub)  # not asked a second time either
    end(cos, "done")
    hub.pump()
    assert got(hub, cos)[-1] == text and marks(hub)
    taken(hub, cos)
    assert ledger(hub).count("\n") == 1 and not marks(hub)


@linux
@pytest.mark.parametrize("change", ["removed", "newer"])
def test_an_inbox_brief_that_changed_while_it_waited_is_not_sent(hub: _wintop.App, change: str) -> None:  # noqa: F811
    cos = busy_chief(hub)
    box = link(hub)
    drop(box, text=OWN)
    peek(hub)
    choose(hub, "DOWN", "ENTER")
    assert hub.m.pool.waits
    if change == "removed":
        (box / "1.md").unlink()
    else:
        drop(box, "2.md", OWN + "again\n")
        peek(hub)
        assert not hub.m.pool.waits and ledger(hub).count("\n") == 1  # withdrawn at once
    end(cos, "done")
    hub.pump()
    assert got(hub, cos) == ["the goal", "busy now"] and not hub.m.pool.waits
    assert ("gone or was changed" if change == "removed" else "a newer file has that id") in notes(hub.supervisor())  # type: ignore[arg-type]


@pytest.mark.parametrize("how", ["own", pytest.param("inbox", marks=linux)])
@pytest.mark.parametrize("word", ["send", "back"])
def test_send_now_and_take_back_on_the_screen_of_its_supervisor(
    hub: _wintop.App,  # noqa: F811
    tmp_path: Path,
    how: str,
    word: str,
) -> None:
    cos = busy_chief(hub)
    one, game = two(hub, tmp_path)
    say(hub, game, "write it")
    end(game, "```\nSTART_BRIEF\nof the other\n```\n")
    hub.pump()
    choose(hub, "DOWN", "ENTER")  # it starts a Chief of Staff of `game`, which is at work: its own brief waits next
    (other,) = [r for r in hub.m.roots if r.team and r is not cos]
    told_ = "START_BRIEF\nfor game\n"
    say(hub, game, "another")
    end(game, told_)
    hub.pump()
    choose(hub, "DOWN", "ENTER")
    hub.v.cwd = one.project
    hub.enter(one.id)
    text = approved(hub, how)
    text = owned(3) if how == "own" else text  # the other two have the first ids
    hub.enter(one.id)
    click(hub, word)
    assert [w.sup for w in hub.m.pool.waits] == [game] and not asked(hub)
    assert [p for _, p in cos.waiting] == ([text] if word == "send" else [])  # `Said` cannot steer: it is queued
    if word == "back":
        assert "taken back by you: not sent" in notes(hub.supervisor())  # type: ignore[arg-type]
        if how == "inbox":
            assert ledger(hub).count("\n") == 1 and not hub.m.pool.inbox.locks


def test_enter_on_an_empty_line_chooses_for_a_waiting_brief(hub: _wintop.App) -> None:  # noqa: F811
    cos = busy_chief(hub)
    text = approved(hub)
    hub.enter(hub.supervisor().id)  # type: ignore[union-attr]
    hub._entered = 0.0
    press(hub, "\r")
    assert hub.confirm and hub.confirm.keep == "Keep it waiting"
    hub.draw(24, 80)
    hub.confirm.since -= 1.0
    press(hub, "DOWN")
    hub.draw(24, 80)
    hub.confirm.since -= 1.0
    hub._entered = 0.0
    press(hub, "\r")
    assert [p for _, p in cos.waiting] == [text] and not hub.m.pool.waits


@pytest.mark.parametrize("state", ["stopped", "failed"])
def test_after_esc_or_a_failure_only_the_user_sends_it(hub: _wintop.App, state: str) -> None:  # noqa: F811
    cos = busy_chief(hub)
    text = approved(hub)
    if state == "stopped":
        cos.stop_at = time.monotonic() + 9  # Esc: the turn has not ended yet
        hub.pump()
        assert hub.m.pool.waits[0].paused
    end(cos, "", "boom" if state == "failed" else "")
    hub.pump()
    say(hub, cos, "go on")
    end(cos, "done")
    hub.pump()
    assert text not in got(hub, cos) and hub.m.pool.waits[0].paused
    hub.enter("")
    assert "1 NEED YOU" in header_line(hub) and "brief paused" in rows(hub)
    send_now(hub)
    assert got(hub, cos)[-1] == text


def test_a_waiting_brief_is_yellow_only_when_it_is_paused(hub: _wintop.App) -> None:  # noqa: F811
    busy_chief(hub)
    approved(hub)
    wait = hub.m.pool.waits[0]
    for wait.paused, row, box in (("", _wintui.BUSY, "bold_gate"), ("you stopped the CoS", _wintui.NEEDS + "b", "goldb_gate")):
        hub.enter("")
        assert {s for _, _, t, s in hub.draw(45, 160) if t.startswith(f"{wait.brief} ") and " min" in t} == {row}
        hub.enter(wait.sup.id)
        assert {s for _, _, t, s in hub.draw(45, 160) if "APPROVED, NOT SENT" in t} == {box}


def test_it_waits_for_background_sub_agents_and_says_so(hub: _wintop.App) -> None:  # noqa: F811
    cos = busy_chief(hub)
    kid = cos.kid("k1", role="builder")
    kid.wake()
    end(cos, "started them")
    text = approved(hub)
    assert "sub-agent builder" in hub.m.pool.waits_for(hub, hub.m.pool.waits[0])
    kid.end()
    hub.pump()
    assert got(hub, cos)[-1] == text


@pytest.mark.parametrize("what", ["closed", "moved"])
def test_a_chief_of_staff_or_folder_that_changed_asks_again(hub: _wintop.App, tmp_path: Path, what: str) -> None:  # noqa: F811
    real_, other = tmp_path / "real", tmp_path / "other"
    real_.mkdir()
    other.mkdir()
    (tmp_path / "work").symlink_to(real_)
    hub.v.cwd = str(tmp_path / "work")
    cos = busy_chief(hub)
    approved(hub)
    if what == "closed":
        cos.closing = True
    else:
        (tmp_path / "work").unlink()
        (tmp_path / "work").symlink_to(other)
    end(cos, "done")
    hub.pump()
    assert got(hub, cos) == ["the goal", "busy now"] and not hub.m.pool.waits
    again = "Approve it again" if what == "closed" else "until it leads there again"
    assert [a.body for a in asked(hub)] == [owned()] and again in notes(hub.supervisor())  # type: ignore[arg-type]


def test_a_newer_brief_leaves_the_approved_one_and_cd_and_close_ask(hub: _wintop.App, tmp_path: Path) -> None:  # noqa: F811
    cos = busy_chief(hub)
    approved(hub)
    sup = told(hub, "START_BRIEF\nsecond\n")
    assert len(hub.m.pool.waits) == 1 and "IS APPROVED AND STILL WAITS" in asked(hub)[0].why
    choose(hub, "ENTER")  # Deny the newer one
    was = sup.project
    say(hub, sup, f"/cd {another(hub, tmp_path)}")
    assert sup.project == was and "send it or take it back" in hub.v.msg
    hub.close_sup(sup)
    assert hub.confirm and not sup.closing
    hub.confirm.run()
    assert sup.closing and not hub.m.pool.waits and got(hub, cos) == ["the goal", "busy now"]


@linux
def test_quitting_says_it_and_a_restart_sends_nothing_by_itself(
    hub: _wintop.App,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(_wintop, "EXIT_SECS", -4)  # no process is there to wait for, nor for the 4 s on top of it
    cos = busy_chief(hub)
    text = approved(hub, "inbox")
    hub.enter("")
    press(hub, "CANCEL")
    assert "an approved brief that waits is not sent" in hub.v.msg
    hub.close()
    assert "was approved and not sent" in capsys.readouterr().out
    quit_(hub)
    hub.m.roots.clear()
    cos = chief(hub)
    peek(hub)
    assert text not in got(hub, cos) and [a.body for a in asked(hub)] == [text]  # asked anew
