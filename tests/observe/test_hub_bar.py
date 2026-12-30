"""The status bar of the hub: where its values come from, what it says when it does not know, and the list of background tasks."""

from __future__ import annotations

import datetime
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _wbar, _wclaude, _wcodex, _winboard, _wintop, _wopencode, _wtrans, _wusage, chat, top
from agent_system.observe._winlive import Ask, Driver, Limit, Live, Task

SID = "0f8b6c1e-1111-4222-8333-944455556666"
SECRET = "ghp_" + "a1B2" * 9


class Alive:
    """A process that is there, and is never asked anything."""


def make(tmp_path: Path, be: Driver | None = None) -> tuple[_wintop.App, Live]:
    be = be or _wclaude.Claude()
    be.why = None
    m = _wintop.Model([], {}, "")
    m.backends = {be.name: be}
    m.poll()
    a = _wintop.App(m, str(tmp_path))
    c = Live(1, be, str(tmp_path), [], lambda *x: None)
    c.add(chat.Item("user", "hello"))
    c.state, c.proc = "done", Alive()  # type: ignore[assignment]
    m.roots.append(c)
    a.v.sel = a.v.target = c.id
    a.v.chat = True
    return a, c


def sent(c: Live) -> list[dict[str, Any]]:
    out = []
    while not c._outbox.empty():
        out.append(json.loads(c._outbox.get() or b"{}"))
    return out


def screen(a: _wintop.App, h: int = 45, w: int = 160) -> list[str]:
    return top.plain(a.draw(h, w), h, w).split("\n")


def bar(a: _wintop.App, h: int = 45, w: int = 160) -> str:
    return screen(a, h, w)[h - 2].strip()


def rate(five: float, seven: float, ahead: float = 3600) -> dict[str, Any]:
    now = time.time()
    windows = {
        "five_hour": {"utilization": five, "resetsAt": now + ahead},
        "seven_day": {"utilization": seven, "resetsAt": now + 3 * 86400},
    }
    return {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": windows}}


def system(sub: str, **d: Any) -> dict[str, Any]:
    return {"type": "system", "subtype": sub, **d}


def running(*keys: str, kind: str = "local_bash") -> dict[str, Any]:
    start = (time.time() - 65) * 1000
    return system(
        "background_tasks_changed", tasks=[{"task_id": k, "task_type": kind, "description": f"work {k}", "start_time": start} for k in keys]
    )


def test_every_value_of_a_claude_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, c = make(tmp_path)
    be = c.backend
    assert bar(a) == "ctx - │ effort - │ 5h - │ 7d - │ mode - │ tasks -"
    monkeypatch.setattr(_wtrans, "ROOT", str(tmp_path / "projects"))
    monkeypatch.setattr(_wtrans, "find", lambda sid, agent="": str(tmp_path / "projects" / "p" / f"{sid}.jsonl"))
    (tmp_path / "projects" / "p").mkdir(parents=True)
    be.begin(c)
    rid = sent(c)[0]["request_id"]
    be.read(c, {"type": "control_response", "response": {"request_id": rid, "response": {"current_permission_mode": "plan"}}})
    assert "mode plan" in bar(a) and "tasks 0 running" in bar(a)
    be.read(c, system("init", session_id=SID, model="claude-test", permissionMode="default"))
    be.read(c, rate(0.16, 0.914))
    usage = {"input_tokens": 1000, "cache_read_input_tokens": 49_000}
    be.read(c, {"type": "assistant", "message": {"id": "msg_1", "model": "claude-test", "content": [], "usage": usage}})
    assert "ctx 50k tokens" in bar(a) and "effort -" in bar(a)  # how much fits in is not known yet
    rows = [
        {"type": "assistant", "effort": "high", "message": {"id": "msg_0"}},
        {"type": "assistant", "effort": "low", "message": {"id": "msg_1"}},
    ]
    rows.append({"type": "user", "message": {"content": 'msg_1 "effort"'}})
    (tmp_path / "projects" / "p" / f"{SID}.jsonl").write_text("\n".join(map(json.dumps, rows)))
    be.read(c, {"type": "result", "session_id": SID, "modelUsage": {"claude-test": {"contextWindow": 200_000}}})
    got = bar(a)
    assert "ctx 25% 50k/200k" in got and "effort low" in got and "mode default" in got
    assert "5h 16% resets " in got and "7d 91% resets " in got
    be.read(c, system("status", permissionMode="acceptEdits"))
    be.read(c, system("status", status="requesting"))  # says nothing about the mode
    assert "mode acceptEdits" in bar(a)
    be.read(c, system("compact_boundary"))
    assert "ctx -" in bar(a)
    c.proc = None  # what a CLI in another window does with the session is not told here
    assert "mode ~acceptEdits" in bar(a) and "effort ~low" in bar(a)


def test_effort_changes_only_when_the_cli_took_it(tmp_path: Path) -> None:
    _, c = make(tmp_path)
    be = c.backend
    for ok, want in ((False, ""), (True, "high")):
        c.state = "running"
        be.prompt(c, "/effort high")
        rid = sent(c)[-1]["request_id"]
        be.read(c, {"type": "control_response", "response": {"subtype": "success" if ok else "error", "request_id": rid}})
        assert c.effort == want
    c.state = "running"
    be.prompt(c, "/model other")
    be.read(c, {"type": "control_response", "response": {"subtype": "success", "request_id": sent(c)[-1]["request_id"]}})
    assert c.effort == "high"  # set_model keeps the effort in the CLI


def test_a_usage_window_that_may_be_old_is_marked_or_left_out(tmp_path: Path) -> None:
    a, c = make(tmp_path)
    now = time.time()
    c.backend.limits = {"5h": Limit(40, now + 60, now - _wbar.OLD - 1), "7d": Limit(50, now - 1)}
    assert "5h ~40%" in bar(a) and "7d - " in bar(a)
    c.backend.read(c, {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed"}})  # without numbers nothing changes
    assert "5h ~40%" in bar(a)


def test_a_session_from_elsewhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, c = make(tmp_path)
    c.backend.limits = {"5h": Limit(40, time.time() + 60)}
    monkeypatch.setattr(_wtrans, "ROOT", str(tmp_path / "projects"))
    p = tmp_path / "projects" / "p" / f"{SID}.jsonl"
    p.parent.mkdir(parents=True)
    said = {
        "model": "claude-opus-5-6",
        "content": [{"type": "text", "text": "x"}],
        "usage": {"input_tokens": 100_000},
        "stop_reason": "end_turn",
    }
    rows = [
        {"type": "user", "permissionMode": "default", "message": {"content": "hi"}},
        {"type": "assistant", "effort": "xhigh", "message": said},
        {"type": "permission-mode", "permissionMode": "plan"},
    ]
    p.write_text("\n".join(map(json.dumps, rows)) + "\n")
    t = _wtrans.Transcript(str(p))
    t.poll()
    assert (t.effort, t.mode, t.used) == ("xhigh", "plan", 100_000)
    job = _wintop.Job(f"main:{SID}", "idle", "x", row={"uid": top._uid()}, platform="claude-code")
    monkeypatch.setattr(a.m, "transcript", lambda j: t)
    got = top.plain([(0, 0, "".join(s for s, _ in _wbar.line(a, job, 200)), "")], 1, 200)
    assert "ctx ~10% 100k/1M │ effort ~xhigh │ 5h 40%" in got and "mode ~plan │ tasks -" in got
    monkeypatch.setattr(a.m, "transcript", lambda j: None)
    got = "".join(s for s, _ in _wbar.line(a, job, 200))
    assert got.startswith("ctx - │ effort - │ 5h 40%")  # the usage is that of the account, whatever is known of the session
    for other in ("codex", "opencode", "cursor"):
        job.platform = other
        assert "5h - │ 7d - " in "".join(s for s, _ in _wbar.line(a, job, 200))
    job.platform = "claude-code"
    job.row = {"uid": "somebody"}  # the account of another user is not ours
    assert "".join(s for s, _ in _wbar.line(a, job, 200)) == "ctx - │ effort - │ 5h - │ 7d - │ mode - │ tasks -"


def test_codex_and_opencode_tell_less(tmp_path: Path) -> None:
    a, c = make(tmp_path, _wcodex.Codex())
    c.backend.begin(c)
    c.mem["req"][9] = ("thread",)
    c.backend.read(
        c, {"id": 9, "result": {"thread": {"id": "T"}, "model": "gpt", "reasoningEffort": "medium", "approvalPolicy": "untrusted"}}
    )
    now = int(time.time())
    window = {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": now + 60}
    c.backend.read(c, {"method": "account/rateLimits/updated", "params": {"rateLimits": {"primary": window, "secondary": None}}})
    other = {"limitId": "one-model", "primary": {**window, "usedPercent": 99}}
    c.backend.read(c, {"method": "account/rateLimits/updated", "params": {"rateLimits": other}})
    got = bar(a)
    assert "effort medium" in got and "5h 12%" in got and "7d -" in got and "mode untrusted" in got and "tasks -" in got
    a, c = make(tmp_path, _wopencode.OpenCode())
    _wopencode.OpenCode._options(c, {"configOptions": [{"id": "mode", "currentValue": "build"}]})
    assert "effort - │ 5h - │ 7d - │ mode build │ tasks -" in bar(a)


@pytest.mark.parametrize(("h", "w"), [(45, 160), (40, 120), (24, 80), (20, 60)])
def test_what_goes_first_in_a_narrow_window(tmp_path: Path, h: int, w: int) -> None:
    a, c = make(tmp_path)
    c.used, c.window, c.effort, c.mode, c.tasks = 1_000_000, 1_000_000, "medium", "acceptEdits", {"t": Task("t", "shell", "x", time.time())}
    c.backend.limits = {"5h": Limit(100, time.time() + 60), "7d": Limit(100, time.time() + 3 * 86400)}
    got = bar(a, h, w)
    assert "ctx 100%" in got and "5h 100%" in got and "mode acceptEdits" in got and "tasks 1" in got
    assert ("resets" in got) == (w > 80) and ("7d" in got) == (w >= 80)
    seen = [{s.split()[0] for s in "".join(t for t, _ in _wbar.line(a, a.selected(), n)).split(" │ ")} for n in range(200, 0, -1)]
    assert seen[0] == {"ctx", "effort", "5h", "7d", "mode", "tasks"} and seen[-1] == {"ctx", "5h", "mode"}
    assert all(b <= a_ for a_, b in zip(seen, seen[1:], strict=False))  # nothing comes back in a narrower one


def test_tasks_from_start_to_end(tmp_path: Path) -> None:
    _, c = make(tmp_path)
    be = c.backend
    be.read(c, running("a", "b"))
    be.read(c, running("a", "b", kind="local_agent"))  # still the same ones
    assert c.tasks and [(t.kind, t.state) for t in c.tasks.values()] == [("shell", "running")] * 2
    be.read(c, system("task_updated", task_id="a", patch={"status": "failed"}))
    ask = sent(c)[-1]  # for the last of its output, while the process is there
    assert ask["request"] == {"subtype": "get_task_output", "task_id": "a"}
    be.read(
        c, {"type": "control_response", "response": {"subtype": "success", "request_id": ask["request_id"], "response": {"output": "bye"}}}
    )
    be.read(c, running("b"))
    assert c.tasks["a"].state == "failed" and c.tasks["a"].out == "bye" and c.tasks["a"].ended
    be.read(c, running())
    assert c.tasks["b"].state == "done"
    for n in range(50):
        be.read(c, running(f"n{n}"))
    assert len(c.tasks) == _wclaude._KEPT + 1


@pytest.mark.parametrize(("h", "w"), [(45, 160), (40, 120), (24, 80)])
def test_down_enter_and_esc(tmp_path: Path, h: int, w: int) -> None:
    a, c = make(tmp_path)
    be = c.backend
    be.begin(c)
    be.read(c, running("a", "b"))
    screen(a, h, w)
    a.feed(["NONE"])  # somebody is there: its result counts as seen
    before = screen(a, h, w)
    place = a.v.sel, a.v.target, a.v.chat, a.v.scroll, a.hub.area, a.hub.tab
    a.feed(["UP"])
    assert a.bar.state == ""
    a.feed(["DOWN"])
    assert a.bar.state == "item" and "Enter to view" in bar(a, h, w) and not a.v.caret
    a.feed(["\r"])
    sent(c)
    a.bar.poll()
    asks = [d for d in sent(c) if d["request"]["subtype"] == "get_task_output"]
    a.bar.poll()  # not on every frame
    assert len(asks) == 2 and not sent(c)
    assert c.tasks
    c.tasks["a"].out = f"first\n\x1b[31mred\x1b]0;evil\x07 {SECRET}\nlast"
    ops = a.draw(h, w)
    text = top.plain(ops, h, w)
    assert "Background tasks" in text and "work a" in text and "work b" in text and "running" in text and "01:05" in text
    assert "last" in text and SECRET not in text and all(s.isprintable() for _, _, s, _ in ops)
    a.feed(["DOWN"])
    assert "No output yet" in "\n".join(screen(a, h, w)) and a.bar.at == "b"
    a.feed(["ESC"])
    assert a.bar.state == "item" and "Background tasks" not in "\n".join(screen(a, h, w))
    a.feed(["ESC"])
    assert screen(a, h, w) == before and place == (a.v.sel, a.v.target, a.v.chat, a.v.scroll, a.hub.area, a.hub.tab)


def test_the_item_takes_nothing_else(tmp_path: Path) -> None:
    a, c = make(tmp_path)
    screen(a)
    a.feed(["DOWN"])
    assert a.bar.state == ""  # no task: nothing to go to
    c.backend.read(c, running("a"))
    a.hist, a.hidx = ["old"], 0
    a.feed(["DOWN"])
    assert a.bar.state == "" and a.hidx == 1  # the history first
    a.feed(["DOWN"])
    assert a.bar.state == "item"
    a.feed(["LEFT"])
    a.feed(["RIGHT"])
    assert a.bar.state == "item"  # they are for the items of the bar, not for the text or the screen
    a.feed(["x"])
    assert a.bar.state == "" and a.v.buf == "x"  # text is text
    a.v.buf, a.v.pos = "", 0
    a.feed(["DOWN"])
    a.feed(["\r", "\r"])  # pasted or typed ahead
    assert a.bar.state == "item"
    a.feed(["\r"])
    screen(a, 14, 60)  # without a row for the bar the list still closes
    a.feed(["ESC"])
    a.feed(["ESC"])
    a.feed(["DOWN"])
    assert a.bar.state == ""


def test_a_request_goes_first(tmp_path: Path) -> None:
    a, c = make(tmp_path)
    c.backend.read(c, running("a"))
    screen(a)
    a.feed(["DOWN"])
    a.feed(["\r"])
    got: list[bool] = []
    c.ask(Ask("1", c, "Bash", "rm it", lambda allow, _: got.append(allow)))
    a.feed(["\r"])  # it was meant for the list
    assert not got and a.bar.state == "" and "request came up" in a.v.msg
    a.feed(["DOWN"])
    assert a.bar.state == ""
    a.bar.state = "list"
    text = "\n".join(screen(a))
    assert "PERMISSION" in text and "rm it" in text and "Background tasks" not in text and a.bar.state == ""
    a._entered = a._ask_at = 0.0
    a.feed(["\r"])
    assert got == [False]  # Enter on nothing denies, as ever


def test_the_process_took_its_tasks_with_it(tmp_path: Path) -> None:
    a, c = make(tmp_path)

    class Ends(_wclaude.Claude):
        def launch(self, sid: str) -> list[str]:
            return [sys.executable, "-c", "pass"]

    c.backend, c.proc = Ends(), None
    assert c._start()
    c.backend.read(c, running("a"))
    end = time.monotonic() + 20
    while c.proc and time.monotonic() < end:
        c.pump()
        time.sleep(0.01)
    assert c.tasks and c.tasks["a"].state == "stopped" and "tasks 0 running" in bar(a)


def test_the_pane_leaves_room_for_the_bar() -> None:
    assert _winboard.pane_box(_winboard.BAR, 100)[2] == _winboard.pane_box(_winboard.BAR - 1, 100)[2]


def test_the_bar_and_its_list_stand_in_both_screens_and_esc_there_stops_no_turn(tmp_path: Path) -> None:
    for inside in (True, False):
        a, c = make(tmp_path)
        c.backend.begin(c)
        c.backend.read(c, running("one"))
        c.state = "running"
        if not inside:
            a.enter("")
        assert "tasks 1 running" in bar(a) and a.v.chat == inside
        for _ in range(3):  # what it does in the list or the history goes first
            if not a.bar.state:
                a.feed(["DOWN"])
        assert a.bar.state == "item" and a.selected()
        a.feed(["\r"])
        assert "Background tasks" in "\n".join(screen(a)) and a.v.chat == inside
        for state in ("item", "", ""):
            if a.bar.state:
                a.feed(["\x1b"])
                assert a.bar.state == state and c.state == "running" and a.v.chat == inside


# -- the usage of the account --


def settings(fetched: float, five: Any = 40, resets: float | None = 3600, account: Any = "me", owner: Any = "me") -> Path:
    """What claude keeps in the home of this test. Times are seconds from now."""

    def window(used: Any, ahead: float | None) -> dict[str, Any]:
        at = ahead and datetime.datetime.fromtimestamp(time.time() + ahead, datetime.UTC).isoformat()
        return {"utilization": used, "resets_at": at}

    windows = {"five_hour": window(five, resets), "seven_day": window(50, 3 * 86400), "seven_day_opus": None}
    d: dict[str, Any] = {
        "cachedUsageUtilization": {"accountUuid": owner, "fetchedAtMs": (time.time() + fetched) * 1000, "utilization": windows}
    }
    if account:
        d["oauthAccount"] = {"accountUuid": account}
    p = Path.home() / ".claude.json"
    before = p.stat().st_mtime_ns if p.exists() else 0
    p.write_text(json.dumps(d))
    now = max(p.stat().st_mtime_ns, before + 1_000_000)  # the clock of Windows can give two writes the same time
    os.utime(p, ns=(now, now))
    return p


def test_the_usage_that_claude_keeps_on_disk(tmp_path: Path) -> None:
    a, c = make(tmp_path)
    be = c.backend
    be.look()  # no such file
    assert be.meter() is None and "5h - │ 7d - " in bar(a)
    settings(-8 * 3600)
    be.look()
    assert "5h ~40% resets" in bar(a) and "7d ~50% resets" in bar(a)
    settings(-9 * 3600, resets=-60)
    be.look()
    assert "5h ~40%" in bar(a)  # no newer report than the one before
    settings(-5, five=41, resets=-1)
    be.look()
    assert "5h - │ 7d 50%" in bar(a)  # that window is over
    settings(-4, five=0, resets=None)
    be.look()
    assert "5h 0% │" in bar(a)  # nothing used it since
    be.read(c, rate(0.42, 0.5))
    settings(-3, five=99)
    be.look()
    assert "5h 42%" in bar(a)  # what a session said later stands
    settings(0, five=43)
    time.sleep(0.02)
    be.look()
    be.look()
    assert "5h 43%" in bar(a)
    (Path.home() / ".claude.json").write_text('{"cachedUsage')
    be.look()
    settings(0, five={"no": "number"})
    be.look()
    assert "5h 43%" in bar(a)


def test_never_the_usage_of_another_account(tmp_path: Path) -> None:
    a, c = make(tmp_path)
    be = c.backend
    settings(0, owner="other")
    be.look()
    assert "5h - │ 7d - " in bar(a)
    settings(0, owner=None)
    be.look()
    assert "5h - " in bar(a)
    settings(0)
    be.look()
    be.asked = time.monotonic()
    assert "5h 40%" in bar(a) and be.meter()
    settings(0, account="new")  # logged in as somebody else; claude has not asked for them yet
    be.look()
    assert "5h - " in bar(a) and 0 < be.asked + _wusage.EVERY - time.monotonic() <= _wusage.SOON
    settings(0, account=None)
    be.look()
    assert "5h - " in bar(a) and be.meter() is None


def test_claude_is_asked_without_a_turn_hooks_or_a_transcript() -> None:
    be = _wclaude.Claude()
    settings(0)
    be.look()
    asked = be.meter()
    assert asked and {"--safe-mode", "--no-session-persistence"} < set(asked[0]) and not any("skip-perm" in x for x in asked[0])
    assert [d["type"] for d in asked[1]] == ["control_request"]


FAKE = """
import json, pathlib, sys, time
home = pathlib.Path.home()
with open(home / "asked", "a") as f:
    f.write("x")
mode = sys.argv[1]
print("noise", file=sys.stderr)
if mode == "fails":
    sys.exit(3)
rid = json.loads(sys.stdin.readline())["request_id"]
if mode == "hangs":
    (home / "hangs").touch()
    time.sleep(60)
p = home / ".claude.json"
d = json.loads(p.read_text())
d["cachedUsageUtilization"]["fetchedAtMs"] = time.time() * 1000
d["cachedUsageUtilization"]["utilization"]["five_hour"]["utilization"] = 77
p.write_text(json.dumps(d))
print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": rid}}), flush=True)
sys.stdin.read()
"""


def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> tuple[_wintop.App, Any]:
    a, c = make(tmp_path)
    be = c.backend
    (tmp_path / "fake.py").write_text(FAKE)
    real = be.meter
    monkeypatch.setattr(be, "meter", lambda: (r := real()) and ([sys.executable, str(tmp_path / "fake.py"), mode], r[1]))
    monkeypatch.setattr(_wusage, "LOOK", 0.02)
    monkeypatch.setattr(_wtrans, "SESSIONS", str(tmp_path / "sessions"))  # not the real ones
    settings(-3600)
    return a, be


def wait(what: Any) -> None:
    end = time.monotonic() + 30
    while not what():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_the_usage_is_refreshed_in_the_background(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, _ = fake(tmp_path, monkeypatch, "answers")
    rows = [j.id for j in a.everyone()]
    a.usage.start()
    try:
        wait(lambda: "5h 77%" in bar(a))
        wait(lambda: a.usage.dirty)
        a.m.roots[0].proc = None
        assert a.pump() and not a.usage.dirty
        time.sleep(0.3)
        assert (Path.home() / "asked").read_text() == "x"  # not again before its time
        assert [j.id for j in a.everyone()] == rows
        settings(1, five=78)  # another session was told
        wait(lambda: "5h 78%" in bar(a))
    finally:
        a.usage.close()
    assert not a.usage._thread.is_alive()


def test_a_refresh_that_fails_says_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, be = fake(tmp_path, monkeypatch, "fails")
    said = a.v.msg
    a.usage._see(be)
    assert (Path.home() / "asked").read_text() == "x" and "5h ~40%" in bar(a) and a.v.msg == said
    a.usage._see(be)
    assert (Path.home() / "asked").read_text() == "x"


@pytest.mark.parametrize("how", ["closed", "too long"])
def test_a_refresh_that_hangs_is_ended(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    a, be = fake(tmp_path, monkeypatch, "hangs")
    began = time.monotonic()
    if how == "too long":
        monkeypatch.setattr(_wusage, "PATIENCE", 0.2)
        a.usage._see(be)
        assert "5h ~40%" in bar(a)
    else:
        a.usage.start()
        wait((Path.home() / "hangs").exists)
        a.usage.close()
        assert not a.usage._thread.is_alive()
    assert time.monotonic() - began < 30


def test_the_usage_of_codex_is_asked_for_only_when_it_is_shown(tmp_path: Path) -> None:
    a, c = make(tmp_path, _wcodex.Codex())
    be = c.backend
    assert be.meter() is None
    assert "5h - │ 7d - " in bar(a)
    asked = be.meter()
    assert asked and [d["method"] for d in asked[1]] == ["initialize", "initialized", "account/rateLimits/read"]
    assert be.meter() is None
    now = int(time.time())
    day = {"usedPercent": 30, "windowDurationMins": 1440, "resetsAt": now + 60}
    assert not be.metered({"id": 1, "result": {}}) and not be.metered({"method": "skills/changed"})
    assert be.metered({"id": 2, "result": {"rateLimits": {"limitId": "codex", "primary": day, "secondary": None}}})
    assert "24h 30% resets" in bar(a) and "5h" not in bar(a)
    assert be.metered({"id": 2, "error": {"code": -32603, "message": "no network"}})
    assert "24h 30%" in bar(a)
    assert be.metered({"id": 2, "error": {"code": -32600, "message": "authentication required"}})
    assert "5h - │ 7d - " in bar(a)


def test_the_supervisor_hint_names_alt_p(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    a, _ = make(tmp_path)
    screen(a)
    a.feed(["LEFT", "LEFT"])  # back to Flow, then to the roles
    a.feed(["UP"] * (a.hub.role + 1))  # past the roles above the one the cursor starts on
    assert a.hub.area == "supervisor"
    assert "Alt+P model" in screen(a)[44]  # the status line
    a.feed(["\x1b", "p"])
    assert a.picker and a.picker.who.startswith(f"claude #{a.supervisor().id[-1]}"), a.v.msg  # type: ignore[union-attr]
