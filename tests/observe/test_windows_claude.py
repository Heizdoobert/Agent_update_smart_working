"""`_wclaude` against a fake claude that replays the protocol as recorded from claude 2.1.355."""

from __future__ import annotations

import ctypes
import json
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

if sys.platform not in ("win32", "linux"):
    pytest.skip("Windows and Linux only", allow_module_level=True)

from agent_system.observe import _wclaude, _winlive, _wmap, _wteam  # noqa: E402

FAKE = r"""
import json, os, queue, subprocess, sys, threading, time

def out(**d):
    print(json.dumps(d), flush=True)

def read():
    line = sys.stdin.readline()
    if not line:
        sys.exit(0)
    return json.loads(line)

def system(subtype, **d):
    out(type="system", subtype=subtype, session_id="S1", **d)

def result(text="ok", **d):
    out(type="result", subtype="success", is_error=False, session_id="S1", result=text, total_cost_usd=0.5, **d)

def stream(mid, *parts):
    def ev(**e):
        out(type="stream_event", parent_tool_use_id=None, event=e)
    ev(type="message_start", message={"id": mid})
    ev(type="content_block_start", content_block={"type": "text", "text": ""})
    for p in parts:
        ev(type="content_block_delta", delta={"type": "text_delta", "text": p})
    message("assistant", [{"type": "text", "text": "".join(parts)}], mid=mid)

def message(role, content, agent=None, tu=None, mid="m", **d):
    if agent:
        d.update(agent_id=agent, subagent_type="general-purpose", task_description=agent)
    msg = {"role": role, "content": content, "id": mid, "model": "claude-test-" + (agent or "main")}
    out(type=role, parent_tool_use_id=tu, message=msg, **d)

def use(tid, name, inp, **kw):
    message("assistant", [{"type": "tool_use", "id": tid, "name": name, "input": inp}], **kw)

def done(tid, content, error=False, **kw):
    message("user", [{"type": "tool_result", "tool_use_id": tid, "content": content, "is_error": error}], **kw)

def started(key, tu, prompt, kind="local_agent", **d):
    system("task_started", task_id=key, tool_use_id=tu, description=key, subagent_type="general-purpose",
           task_type=kind, prompt=prompt, **d)

def ended(key, status="completed"):
    system("task_updated", task_id=key, patch={"status": status})
    system("task_notification", task_id=key, status="stopped" if status == "killed" else status, summary="s")

def can_use(rid, tool, inp, **d):
    out(type="control_request", request_id=rid,
        request={"subtype": "can_use_tool", "tool_name": tool, "input": inp,
                 "permission_suggestions": [{"type": "addRules"}], **d})

def answer():
    d = read()
    assert d["type"] == "control_response", d
    return d["response"]

while True:
    d = read()
    if d["type"] == "control_request":
        sub = d["request"]["subtype"]
        response = {}
        if sub == "initialize":
            response = {"commands": [
                {"name": "cost", "description": "Show cost\nmore", "argumentHint": "[x]", "aliases": ["usage"]},
                {"name": "__hidden"}, {"name": "agents"}]}
        elif sub == "set_model" and d["request"]["model"] == "bad":
            out(type="control_response",
                response={"subtype": "error", "request_id": d["request_id"], "error": "Model 'bad' not found"})
            continue
        elif sub == "set_model":
            response = {"model": "claude-resolved"}
        elif sub == "set_permission_mode":
            response = {"mode": d["request"]["mode"]}
        elif sub == "side_question":
            response = {"response": "four"}
        elif sub == "get_workspace_diff":
            response = {"diff": None, "noDiffReason": "no-repository"}
        elif sub == "interrupt":
            continue
        out(type="control_response",
            response={"subtype": "success", "request_id": d["request_id"], "response": response})
        continue
    text = d["message"]["content"]
    word = text.split()[0]
    echo = dict(type="user", uuid=d["uuid"], isReplay=True, message=d["message"], parent_tool_use_id=None)
    system("init", model="claude-test", slash_commands=["cost", "clear"], pid=os.getpid())
    if word not in ("notified", "merged"):
        out(**echo)
    if word == "later":
        result()
    if word == "stream":
        stream("m1", "Hel", "lo")
        message("assistant", [{"type": "text", "text": "API Error"}], mid="m2")
        result()
    elif word == "perm":
        use("t1", "Bash", {"command": "echo " + "x" * 30000, "description": "d"})
        can_use("r1", "Bash", {"command": "echo " + "x" * 30000, "description": "d"}, tool_use_id="t1",
                decision_reason="needs approval")
        first = answer()
        done("t1", "ran")
        use("t2", "Write", {"file_path": "a", "content": "x"})
        can_use("r2", "Write", {"file_path": "a", "content": "x"}, tool_use_id="t2")
        second = answer()
        done("t2", second["response"]["message"], True)
        out(type="control_request", request_id="r3", request={"subtype": "hook_callback"})
        third = answer()
        can_use("r4", "Bash", "not a dict")
        fourth = answer()
        stream("m9", json.dumps([first, second, third, fourth]))
        result()
    elif word == "kids":
        use("a1", "Agent", {"description": "fg"})
        started("fg", "a1", "do fg")
        message("user", [{"type": "text", "text": "do fg"}], agent="fg", tu="a1")
        use("a2", "Agent", {"description": "grand"}, agent="fg", tu="a1")
        started("grand", "a2", "do grand", parent_task_id="fg")
        message("assistant", [{"type": "text", "text": "ECHO"}], agent="grand", tu="a2", mid="g1")
        use("b1", "Bash", {"command": "sleep"}, agent="grand", tu="a2")
        started("sh", "b1", None, kind="local_bash", parent_task_id="grand")
        system("task_notification", task_id="sh", status="completed")
        done("b1", "hi", agent="grand", tu="a2")
        ended("grand")
        done("a2", "ECHO", agent="fg", tu="a1")
        ended("fg")
        done("a1", "report")
        use("a3", "Agent", {"description": "bg"})
        started("bg", "a3", "do bg")
        done("a3", "launched")
        stream("m1", "launched")
        result()
        use("b2", "Bash", {"command": "late"}, agent="bg", tu="a3")
        can_use("r1", "Bash", {"command": "late"}, tool_use_id="b2", agent_id="bg")
        allowed = answer()["response"]["behavior"]
        done("b2", allowed, agent="bg", tu="a3")
        message("assistant", [{"type": "text", "text": "CHARLIE"}], agent="bg", tu="a3", mid="b")
        ended("bg")
        system("init", model="claude-test")
        stream("m2", "bg finished")
        result(origin={"kind": "task-notification"})
    elif word == "resume":
        use("s1", "SendMessage", {"to": "fg"})
        started("fg", "s1", "again")
        done("s1", "sent")
        message("assistant", [{"type": "text", "text": "DELTA"}], agent="fg", tu="a1", mid="d")
        ended("fg", "failed")
        result()
    elif word.startswith("The"):  # the relay prompt of agent-top: one SendMessage for it, or none
        to, said = text.split('with to "')[1].split('"')[0], text.split("<message>\n")[1].split("\n</message>")[0]
        if "hold me" in said:
            continue  # the test says what the CLI says next
        if "deny me" in said:
            use("m1", "SendMessage", {"to": to, "message": said})
            done("m1", "Permission for this action was denied by the Claude Code auto mode classifier. "
                 "Reason: [Auto-Mode Bypass]. If you have other tasks, go on. token=sk-ant-" + "a" * 40, True)
        elif "pass on" in said:
            use("m" + to, "SendMessage", {"to": to, "message": said})
            done("m" + to, '{"success": true}')
        result()
    elif word == "notified":
        result("old", origin={"kind": (text.split() + ["task-notification"])[1]}, queued_turn_count=0)
        out(**echo)
        stream("m1", "mine")
        result()
    elif word == "merged":  # the prompt was taken into a turn the CLI started itself: that is the only result
        out(**echo)
        stream("m1", "both")
        result(origin={"kind": "task-notification"}, queued_turn_count=0)
    elif word == "cancel":
        can_use("r1", "Bash", {"command": "a"})
        out(type="control_cancel_request", request_id="r1")
        stream("m1", "withdrawn")
        read()
        result()
    elif word == "ask":
        inp = {"questions": [
            {"question": "Fruit?", "options": [{"label": "Apple", "description": "red"}, {"label": "Banana"}]},
            {"question": "Colors?", "multiSelect": True, "options": [{"label": "Red"}, {"label": "Blue"}]},
        ]}
        can_use("q1", "AskUserQuestion", inp)
        stream("m1", json.dumps(answer()))
        result()
    elif word == "local":
        message("user", "<local-command-stdout>Compacted </local-command-stdout>", isReplay=True)
        out(type="result", subtype="success", is_error=False, session_id="S2", result="", local_command="compact")
    elif word in ("/usr/bin", "/cost"):
        result()
    elif word == "die":
        use("t1", "Bash", {"command": "a"})
        can_use("r1", "Bash", {"command": "a"}, tool_use_id="t1")
        sys.exit(3)
    elif word == "steps":  # messages that come while a tool runs are taken when it ends; one result for all
        use("t1", "Bash", {"command": "sleep"})
        can_use("r1", "Bash", {"command": "sleep"}, tool_use_id="t1")
        more = [read(), read()]
        assert answer()["response"]["behavior"] == "allow"
        done("t1", "slept")
        for m in more:
            out(**{**echo, "uuid": m["uuid"], "message": m["message"]})
        stream("m1", *(m["message"]["content"] + "!" for m in more))
        result()
    elif word == "story":  # one that comes while text is written gets a turn that the CLI starts itself
        def ev(**e):
            out(type="stream_event", parent_tool_use_id=None, event=e)
        ev(type="message_start", message={"id": "m1"})
        ev(type="content_block_start", content_block={"type": "text", "text": ""})
        ev(type="content_block_delta", delta={"type": "text_delta", "text": "Once "})
        more = read()
        ev(type="content_block_delta", delta={"type": "text_delta", "text": "upon"})
        result()
        if text == "story slow":
            assert read()["request"]["subtype"] == "cancel_async_message"
            assert read()["request"]["subtype"] == "interrupt"  # nothing runs: no result
            continue
        out(**{**echo, "uuid": more["uuid"], "message": more["message"]})
        system("init", model="claude-test")
        stream("m2", "second")
        result()
    elif word == "hooked":  # a hook refuses the second message: it is never echoed
        use("t1", "Bash", {"command": "sleep"})
        more = [read(), read()]
        done("t1", "slept")
        system("informational", content="blocked by hook: no\n\nOriginal prompt: " + more[1]["message"]["content"],
               prompt_submit_outcome={"kind": "blocked_by_hook"})
        out(**{**echo, "uuid": more[0]["uuid"], "message": more[0]["message"]})
        result()
    elif word == "busy":
        use("t1", "Bash", {"command": "sleep"})
        more = [read()["uuid"], read()["uuid"]]
        while (d := read())["request"]["subtype"] == "cancel_async_message":
            more.remove(d["request"]["message_uuid"])
        out(type="result", subtype="error_during_execution", is_error=True, session_id="S1", errors=["aborted"])
        if more:  # as the real one does after an interrupt
            system("init", model="claude-test")
            stream("m2", "surprise")
            result()
    elif word == "gone":
        use("t1", "Bash", {"command": "sleep"})
        read()
        sys.exit(0)
    elif word == "background":  # the turn ends, the sub-agent goes on; as recorded from claude 2.1.358
        started("bg", "a1", "p")
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        stream("m1", str(child.pid))
        result()
        lines = queue.Queue()
        def reader():
            for ln in iter(sys.stdin.readline, ""):
                lines.put(ln)
            lines.put("")
        threading.Thread(target=reader, daemon=True).start()
        alive = True
        while line := lines.get():
            d = json.loads(line)
            if d["type"] == "user":
                system("init", model="claude-test")
                stream("m9", "reply")
                result()
            elif d["request"]["subtype"] == "stop_task":
                ended("bg", "killed")
                child.kill()
                alive = False
                system("init", model="claude-test")  # it opens a turn for the lead by itself
                try:
                    more = lines.get(timeout=0.5)
                except queue.Empty:
                    stream("m2", "WOKEN")
                    result(origin={"kind": "task-notification"})
                    continue
                if not more:
                    time.sleep(15)
                    sys.exit(0)
                assert json.loads(more)["request"]["subtype"] == "interrupt"
                out(type="result", subtype="error_during_execution", is_error=True, session_id="S1", errors=["aborted"],
                    origin={"kind": "task-notification"})
        if alive:
            time.sleep(60)  # it does not exit while a sub-agent runs
        sys.exit(0)
    elif word == "owed":  # as recorded from claude 2.1.358: N helpers have ended, M run, and the lead waits in its turn (or is idle)
        _, over, runs, *how = text.split()
        ends, asks = [f"e{i}" for i in range(int(over))], "idle" not in how
        hook = next((h for h in how if h != "idle"), "")  # what becomes of the UserPromptSubmit hook, which takes 1.5 s
        for key in [*ends, *(f"r{i}" for i in range(int(runs)))]:
            started(key, "tu-" + key, "p")
        stream("m1", "helpers started")
        if asks:
            can_use("q1", "Bash", {"command": "a"})
        else:
            result()
        lines = queue.Queue()
        def reader():
            for ln in sys.stdin:
                lines.put(json.loads(ln))
            lines.put(None)
        threading.Thread(target=reader, daemon=True).start()
        open_, in_turn, owed = True, asks, 0
        def take(secs):  # True = an interrupt came
            global open_, owed
            end = time.monotonic() + secs
            while open_ and (left := end - time.monotonic()) > 0:
                try:
                    d = lines.get(timeout=left)
                except queue.Empty:
                    break
                sub = (d or {}).get("request", {}).get("subtype")
                if d is None:
                    open_ = False
                elif d["type"] == "user":
                    system("init", model="claude-test")
                    stream("m8", "reply")
                    result()
                elif sub == "stop_task":
                    ended(d["request"]["task_id"], "killed")
                    owed += 1
                elif sub == "interrupt":
                    return True
            time.sleep(max(0, end - time.monotonic()))
            return False
        for key in ends:
            ended(key)
            owed += 1
        while open_ or owed:
            if in_turn:
                if not take(60):
                    break
                take(0.05)  # what else was asked for
                out(type="result", subtype="error_during_execution", is_error=True, session_id="S1", errors=["aborted"])
                in_turn = False
            if not owed:
                take(0.05)
                continue
            take(0.1)  # it is not yet in the next turn: an interrupt has no effect
            owed -= 1  # one turn for each here, and no word on what it took; the real one may join them
            cut = False
            if hook:  # it runs before `init`, for each report anew, and an interrupt ends it and the turn
                system("hook_started", hook_id=f"h{owed}", hook_name="UserPromptSubmit", hook_event="UserPromptSubmit")
                cut = take(1.5)
                code, outcome = {"slow": (0, "success"), "timeout": (1, "cancelled"), "fail": (1, "error"), "block": (2, "error")}[hook]
                system("hook_response", hook_id=f"h{owed}", hook_name="UserPromptSubmit", hook_event="UserPromptSubmit",
                       stdout="", exit_code=1 if cut else code, outcome="cancelled" if cut else outcome)
            system("init", model="claude-test")
            if hook == "block" and not cut:
                system("informational", content="UserPromptSubmit operation blocked by hook:\\nno",
                       prompt_submit_outcome={"kind": "blocked_by_hook", "prompt_kept": False, "reason": "no"})
                result("", num_turns=0, origin={"kind": "task-notification"})
            elif cut or take(3):
                out(type="result", subtype="error_during_execution", is_error=True, session_id="S1", errors=["aborted"],
                    origin={"kind": "task-notification"})
            else:
                stream(f"w{owed}", "WOKEN")
                result(origin={"kind": "peer"})
        sys.exit(0)
    elif word == "unanswered":  # a helper ends and no turn follows: the running one took its report
        started("bg", "a1", "p")
        ended("bg")
        stream("m1", "all done")
        result()
    elif word == "shell":  # a command of the lead ends after the user has stopped everything
        system("background_tasks_changed", tasks=[{"task_id": "sh", "task_type": "local_bash", "description": "make all"}])
        started("bg", "a1", "p")
        result()
        read()
        ended("bg", "killed")
        ended("sh")
    elif word == "deaf":  # it does not end its sub-agent when asked
        started("bg", "a1", "p")
        stream("m1", "ok")
        result()
        time.sleep(60)
    elif word == "resumed":  # a sub-agent that had ended runs again, and the turn of its lead ends before it does
        started("bg", "a1", "p")
        ended("bg")
        result()
        read()
        system("init", model="claude-test")
        started("bg", "a2", "once more")
        result()
    elif word == "hang":
        started("bg", "a1", "p")
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        stream("m1", str(child.pid))
        while True:
            d = read()
            sub = d["request"]["subtype"]
            if sub == "stop_task":
                ended(d["request"]["task_id"], "killed")
            elif sub == "interrupt":
                out(type="result", subtype="error_during_execution", is_error=True, session_id="S1", errors=["aborted"])
                break
"""


class Fake(_wclaude.Claude):
    def __init__(self, script: Path) -> None:
        super().__init__()
        self.script = script
        self.got: list[dict[str, Any]] = []
        self.errors: list[BaseException] = []
        self.after: list[str] = []  # the state after each result

    def launch(self, sid: str) -> list[str]:
        return [sys.executable, "-u", str(self.script)]

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        self.got.append(d)
        try:
            super().read(conv, d)
        except BaseException as e:  # `Conv._line` would swallow it
            self.errors.append(e)
            raise
        if d.get("type") == "result":
            self.after.append(conv.state)


@pytest.fixture
def conv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_winlive.Live]:
    monkeypatch.setattr("agent_system.observe._wtrans.live_elsewhere", lambda sid, own=(): "")
    monkeypatch.setattr("agent_system.observe._wteam.egg", lambda cfg: None)  # Dr. Eggbot has tests of his own
    script = tmp_path / "fake.py"
    script.write_text(FAKE)
    c = _winlive.Live(1, Fake(script), str(tmp_path), [], lambda *a: None)
    try:
        yield c
        assert not c.backend.errors  # type: ignore[attr-defined]
    finally:
        c.quit()
        pump(c, lambda: c.proc is None)


def pump(c: _winlive.Live, cond: Callable[[], object], secs: float = 20) -> None:
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end, f"timed out: {c.state} {[i.text[:200] for i in c.items]}"
        c.pump()
        time.sleep(0.01)


def texts(c: Any, kind: str = "text") -> list[str]:
    return [i.text for i in c.items if i.kind == kind]


def idle(c: _winlive.Live) -> bool:
    return c.state != "running" and not c.waiting


def turn(c: _winlive.Live, prompt: str) -> None:
    assert c.send(prompt)
    pump(c, lambda: idle(c))


def next_ask(c: _winlive.Live) -> _winlive.Ask:
    pump(c, lambda: c.asks)
    return c.asks[0]


def handle_of(pid: int) -> int:
    if sys.platform != "win32":
        return pid
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = ctypes.c_void_p
    return k32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE


def ended(handle: int) -> bool:
    if sys.platform != "win32":
        end = time.monotonic() + 5
        while Path(f"/proc/{handle}").exists() and time.monotonic() < end:
            time.sleep(0.05)
        return not Path(f"/proc/{handle}").exists()
    k32 = ctypes.WinDLL("kernel32")
    k32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    return k32.WaitForSingleObject(handle, 5000) == 0


def test_diff_is_readable() -> None:
    hunk = {"oldStart": 1, "oldLines": 1, "newStart": 1, "newLines": 2, "lines": [" a", "+b"]}
    got = _wclaude._diff({"perFileStats": [{"path": "f", "added": 1}], "hunks": [{"path": "f", "hunks": [hunk]}]})
    assert got == "f  +1 -0\n\n--- f\n@@ -1,1 +1,2 @@\n a\n+b"


def test_command_has_no_mode_or_bypass_flag() -> None:
    argv = _wclaude.Claude().launch("abc")
    assert argv[-2:] == ["--resume", "abc"]
    assert not [a for a in argv if "permission-mode" in a or "skip" in a or a in ("--bare", "--safe-mode", "--setting-sources")]
    assert _wclaude.Claude().interactive("abc") == ["claude", "--resume", "abc"]


def test_streamed_text_once_commands_and_a_second_turn_on_the_same_process(conv: _winlive.Live) -> None:
    turn(conv, "stream")
    proc = conv.proc
    assert texts(conv) == ["Hello", "API Error"]
    assert (conv.state, conv.sid, conv.cost) == ("done", "S1", 0.5)
    assert conv.model == "claude-test-main"
    assert conv.commands["cost"] == conv.commands["usage"] == "[x] Show cost"
    assert {"clear", "plan", "model", "btw"} <= set(conv.commands) and not {"__hidden", "agents"} & set(conv.commands)
    turn(conv, "stream")
    assert conv.proc is proc and proc is not None
    turn(conv, "local")
    assert texts(conv)[-1] == "Compacted" and (conv.state, conv.sid) == ("done", "S2")


def test_permission_allowed_denied_and_unknown_requests(conv: _winlive.Live) -> None:
    conv.send("perm")
    ask = next_ask(conv)
    assert (ask.tool, ask.who, ask.why, ask.question) == ("Bash", conv, "needs approval", False)
    assert ask.body.startswith("echo " + "x" * 30000 + "\n\n") and '"description": "d"' in ask.body
    conv.answer(ask, True)
    pump(conv, lambda: conv.asks and conv.asks[0].tool == "Write")
    assert json.loads(conv.asks[0].body) == {"file_path": "a", "content": "x"}
    conv.answer(conv.asks[0], False, "no thanks")
    pump(conv, lambda: idle(conv))
    first, second, third, fourth = json.loads(texts(conv)[-1])
    assert set(first["response"]) == {"behavior", "updatedInput"} and first["response"]["behavior"] == "allow"
    assert first["response"]["updatedInput"]["description"] == "d"
    assert second["response"] == {"behavior": "deny", "message": "no thanks"}
    assert third["subtype"] == fourth["subtype"] == "error"
    assert [i.status for i in conv.items if i.kind == "tool"] == ["ok", "fail"]
    assert conv.state == "done"


def test_sub_agents_nested_background_and_woken(conv: _winlive.Live) -> None:
    conv.send("kids")
    pump(conv, lambda: conv.state == "done")
    ask = next_ask(conv)  # from the background sub-agent, after the user's turn ended
    fg, grand, bg = conv.kids.values()
    assert list(conv.kids) == ["fg", "grand", "bg"]  # the shell task is no sub-agent
    assert (grand.parent, grand.depth, fg.depth, ask.who) == (fg, 2, 1, bg)
    assert (bg.state, fg.state, grand.state) == ("running", "done", "done")
    assert (fg.role, fg.desc, fg.model) == ("general-purpose", "fg", "claude-test-fg")
    assert texts(fg, "user") == ["do fg"] and texts(grand, "user") == ["do grand"] and texts(bg, "user") == ["do bg"]
    assert texts(grand) == ["ECHO"]
    assert [(i.name, i.status, i.text) for i in grand.items if i.kind == "tool"] == [("Bash", "ok", "hi")]
    conv.answer(ask, True)
    pump(conv, lambda: "bg finished" in texts(conv) and conv.state == "done")
    assert bg.state == "done" and texts(bg) == ["CHARLIE"]
    assert "ECHO" not in texts(conv) and "CHARLIE" not in texts(conv)

    turn(conv, "resume")
    assert list(conv.kids) == ["fg", "grand", "bg"]
    assert fg.state == "failed" and texts(fg) == ["DELTA"] and texts(fg, "user") == ["do fg", "again"]


@pytest.mark.parametrize("origin", ["task-notification", "peer"])
def test_notification_result_does_not_end_the_user_turn(conv: _winlive.Live, origin: str) -> None:
    conv.send(f"notified {origin}")
    pump(conv, lambda: any(d["type"] == "result" for d in conv.backend.got))  # type: ignore[attr-defined]
    pump(conv, lambda: idle(conv))
    assert texts(conv) == ["mine"]
    assert sum(i.text.startswith("──") for i in conv.items) == 1


def test_prompt_taken_into_a_notification_turn_ends_with_its_result(conv: _winlive.Live) -> None:
    turn(conv, "merged")
    assert texts(conv) == ["both"] and conv.state == "done"


def test_mapped_commands(conv: _winlive.Live) -> None:
    turn(conv, "stream")
    proc, sent = conv.proc, len(conv.backend.got)  # type: ignore[attr-defined]

    def note(prompt: str) -> str:
        turn(conv, prompt)
        assert conv.state == "done"
        return next(i.text for i in reversed(conv.items) if i.kind in ("note", "text") and not i.text.startswith("──"))

    assert note("/model opus") == "model: claude-resolved" and conv.model == "claude-resolved"
    assert note("/model bad") == "/model: Model 'bad' not found"
    assert note("  /plan") == "permission mode: plan"
    assert note("/plan off") == "permission mode: default"
    assert note("/effort low") == "effort: low"
    assert note("/effort huge").startswith("usage: /effort")
    assert note("/btw what is 2+2") == "four"
    assert note("/diff") == "no diff: no-repository"
    assert note("/rename x y") == "session renamed: x y"
    assert "nothing was sent" in note("/resume")  # the window opens claude itself before it comes to this
    assert "/btw" in note("/help")
    assert "nothing was sent" in note("/nosuch arg") and "nothing was sent" in note("/__nope")
    assert conv.proc is proc
    assert not [d for d in conv.backend.got[sent:] if d["type"] == "result"]  # type: ignore[attr-defined]
    turn(conv, "/usr/bin is not a command")
    turn(conv, "/cost")


def test_withdrawn_request(conv: _winlive.Live) -> None:
    conv.send("cancel")
    pump(conv, lambda: "withdrawn" in texts(conv))
    assert not conv.asks
    conv.write({"type": "x"})
    pump(conv, lambda: idle(conv))


def test_questions_one_after_the_other(conv: _winlive.Live) -> None:
    conv.send("ask")
    first = next_ask(conv)
    assert first.question and "1. Apple - red" in first.body and "2. Banana" in first.body
    conv.answer(first, True, "  ")  # an empty answer asks again
    again = next_ask(conv)
    assert again.body == first.body
    conv.answer(again, True, "2")
    second = next_ask(conv)
    assert second.id == first.id and "Colors?" in second.body
    conv.answer(second, True, "1, 2")
    pump(conv, lambda: idle(conv))
    sent = json.loads(texts(conv)[-1])["response"]
    assert sent["updatedInput"]["answers"] == {"Fruit?": "Banana", "Colors?": "Red, Blue"}
    assert len(sent["updatedInput"]["questions"]) == 2
    conv.send("ask")
    conv.answer(next_ask(conv), True, "a kiwi, please")
    conv.answer(next_ask(conv), False)
    pump(conv, lambda: idle(conv))
    assert json.loads(texts(conv)[-1])["response"]["behavior"] == "deny"


def test_exit_in_the_middle_of_a_turn(conv: _winlive.Live) -> None:
    conv.send("die")
    pump(conv, lambda: conv.proc is None)
    assert conv.state == "failed" and not conv.asks


def test_stop_sub_agent_interrupt_and_quit_leaves_no_process(conv: _winlive.Live) -> None:
    conv.send("hang")
    pump(conv, lambda: texts(conv) and texts(conv)[0].isdigit())
    main = next(d["pid"] for d in conv.backend.got if "pid" in d)  # type: ignore[attr-defined]
    handles = handle_of(main), handle_of(int(texts(conv)[0]))
    assert all(handles)
    conv.kids["bg"].stop()
    pump(conv, lambda: conv.kids["bg"].state == "stopped")
    assert conv.state == "running"
    conv.stop()
    pump(conv, lambda: conv.state != "running")
    assert conv.state == "stopped" and conv.proc is not None
    conv.quit()
    pump(conv, lambda: conv.proc is None)
    assert all(ended(h) for h in handles)
    assert not conv.send("stream")


def background(conv: _winlive.Live) -> tuple[int, int]:
    """A lead that is idle while its sub-agent runs; handles of the CLI and of what the sub-agent started."""
    conv.send("background")
    pump(conv, lambda: conv.state == "done")
    assert conv.busy and conv.kids["bg"].state == "running"
    main = next(d["pid"] for d in conv.backend.got if "pid" in d)  # type: ignore[attr-defined]
    handles = handle_of(main), handle_of(int(texts(conv)[0]))
    assert all(handles)
    return handles


def results(conv: _winlive.Live) -> int:
    return sum(d.get("type") == "result" for d in conv.backend.got)  # type: ignore[attr-defined]


def test_stopped_work_stays_stopped_when_the_cli_opens_a_turn_by_itself(conv: _winlive.Live) -> None:
    background(conv)
    conv.stop()
    pump(conv, lambda: results(conv) == 2 and conv.state != "running")
    assert conv.state == "stopped" and not conv.busy and "WOKEN" not in texts(conv)
    conv.send("again")
    pump(conv, lambda: conv.state == "done")
    assert "reply" in texts(conv) and results(conv) == 3


def test_quit_ends_a_background_sub_agent_of_an_idle_lead(conv: _winlive.Live) -> None:
    handles = background(conv)
    began = time.monotonic()
    conv.quit()
    pump(conv, lambda: conv.proc is None)
    assert time.monotonic() - began < 3 and "WOKEN" not in texts(conv)
    assert all(ended(h) for h in handles)


OWED = [(1, 1), (1, 0), (3, 0), (0, 2)]  # helpers that have ended and the lead has not read, and helpers that run


def in_a_turn(conv: _winlive.Live, over: int, runs: int) -> None:
    conv.send(f"owed {over} {runs}")
    pump(conv, lambda: conv.asks and sum(k.state == "done" for k in conv.kids.values()) == over)
    assert conv.state == "running" and len(conv.kids) == over + runs


@pytest.mark.parametrize("over,runs", OWED)
def test_quit_does_not_wait_for_the_reports_that_the_lead_has_not_read(conv: _winlive.Live, over: int, runs: int) -> None:
    in_a_turn(conv, over, runs)
    began = time.monotonic()
    conv.quit()
    pump(conv, lambda: conv.proc is None)
    assert time.monotonic() - began < 2 and "WOKEN" not in texts(conv)


@pytest.mark.parametrize("over,runs", OWED)
def test_esc_holds_when_the_lead_has_reports_to_read(conv: _winlive.Live, over: int, runs: int) -> None:
    in_a_turn(conv, over, runs)
    conv.stop()
    pump(conv, lambda: results(conv) == 1 + over + runs)
    assert conv.state == "stopped" and not conv.busy and "WOKEN" not in texts(conv)
    turn(conv, "again")
    assert conv.state == "done" and "reply" in texts(conv)


def test_a_lead_is_busy_until_the_last_report_is_answered(conv: _winlive.Live) -> None:
    conv.send("owed 2 0 idle")
    pump(conv, lambda: conv.kids and all(k.state == "done" for k in conv.kids.values()))
    states = []
    pump(conv, lambda: states.append((conv.state, conv.busy)) or results(conv) == 3)
    assert ("done", True) in states and ("done", False) not in states and texts(conv).count("WOKEN") == 2
    pump(conv, lambda: not conv.busy, 3)
    assert conv.state == "done"


# The program decides when a hook starts, not by how it ends: `fail` and `timeout` would repeat `slow`.
@pytest.mark.parametrize("hook", ["slow", "block"])
def test_a_lead_is_busy_while_a_prompt_hook_holds_up_the_turn_for_a_report(conv: _winlive.Live, hook: str) -> None:
    conv.send(f"owed 1 0 idle {hook}")
    pump(conv, lambda: conv.kids and all(k.state == "done" for k in conv.kids.values()))
    states = []
    pump(conv, lambda: states.append((conv.state, conv.busy)) or results(conv) == 2)
    assert ("done", False) not in states and texts(conv).count("WOKEN") == (0 if hook == "block" else 1)
    pump(conv, lambda: not conv.busy, 3)
    assert conv.state == "done"


def in_a_hook(conv: _winlive.Live, over: int) -> None:
    conv.send(f"owed {over} 0 idle slow")
    pump(conv, lambda: hooks(conv, "hook_started"))


def hooks(conv: _winlive.Live, subtype: str) -> list[Any]:
    return [d.get("outcome") for d in conv.backend.got if d.get("subtype") == subtype]  # type: ignore[attr-defined]


@pytest.mark.parametrize("over", [1, 3])
def test_quit_does_not_wait_for_a_prompt_hook(conv: _winlive.Live, over: int) -> None:
    in_a_hook(conv, over)
    began = time.monotonic()
    conv.quit()
    pump(conv, lambda: conv.proc is None)
    assert time.monotonic() - began < 1.4 and set(hooks(conv, "hook_response")) == {"cancelled"}


@pytest.mark.parametrize("over", [1, 3])
def test_esc_ends_a_prompt_hook_and_the_turn_after_it(conv: _winlive.Live, over: int) -> None:
    in_a_hook(conv, over)
    conv.stop()
    pump(conv, lambda: results(conv) == 1 + over)
    assert conv.state == "stopped" and not conv.busy and hooks(conv, "hook_response") == ["cancelled"] * over
    turn(conv, "again")
    assert conv.state == "done" and "reply" in texts(conv) and "WOKEN" not in texts(conv)


def test_a_report_that_no_turn_answers_does_not_keep_the_lead_busy(conv: _winlive.Live) -> None:
    conv.send("unanswered")
    pump(conv, lambda: conv.state == "done")
    assert conv.busy
    pump(conv, lambda: not conv.busy, 3)
    assert conv.state == "done" and [i.text.split(" · ")[0] for i in conv.items if i.kind == "note"] == ["── DONE"]


def test_a_command_that_ends_after_esc_is_named(conv: _winlive.Live) -> None:
    conv.send("shell")
    pump(conv, lambda: conv.state == "done")
    assert "── TURN ENDED, 1 helper still running" in conv.items[-1].text
    conv.stop()
    pump(conv, lambda: "ask for its result: make all" in conv.items[-1].text)


def test_asked_twice_to_stop_what_does_not_stop_ends_the_process(conv: _winlive.Live) -> None:
    conv.send("deaf")
    pump(conv, lambda: conv.state == "done")
    conv.stop()
    assert conv.proc and conv.busy
    conv.stop()
    pump(conv, lambda: conv.proc is None, 10)
    assert conv.state == "stopped" and not conv.busy


def test_a_sub_agent_that_runs_again_keeps_its_lead_busy(conv: _winlive.Live) -> None:
    conv.send("resumed")
    pump(conv, lambda: conv.state == "done" and not conv.busy)
    assert conv.kids["bg"].state == "done"
    conv.tell(conv.kids["bg"], "once more")
    pump(conv, lambda: results(conv) == 2 and conv.state == "done")
    assert conv.kids["bg"].state == "running" and conv.busy


def sent(c: _winlive.Live, word: str) -> None:
    """`word` is under way: its turn has begun to show something."""
    c.send(word)
    pump(c, lambda: any(i.kind in ("tool", "text") and (i.name or i.text) for i in c.items))


def test_messages_sent_while_a_tool_runs_go_out_at_once_and_in_order(conv: _winlive.Live) -> None:
    sent(conv, "steps")
    ask = next_ask(conv)
    conv.send("one")
    conv.send("two")
    assert texts(conv, "user") == ["steps", "one", "two"] and not conv.waiting and list(conv.unread.values()) == ["one", "two"]
    time.sleep(0.2)
    conv.pump()
    assert conv.asks == [ask] and conv.state == "running"  # only a key answers it
    conv.answer(ask, True)
    pump(conv, lambda: idle(conv))
    assert texts(conv) == ["one!two!"] and conv.state == "done" and not conv.unread
    assert sum(i.text.startswith("──") for i in conv.items) == 1


def test_message_sent_while_text_is_written_is_not_done_before_its_own_turn(conv: _winlive.Live) -> None:
    sent(conv, "story")
    conv.send("more")
    conv.send("/cost")  # a command waits for the end, also for that of the turn the message gets
    conv.send("later")  # and what was typed after it stays behind it
    assert list(conv.unread.values()) == ["more"] and [w[0] for w in conv.waiting] == ["/cost", "later"]
    pump(conv, lambda: idle(conv) and "later" in texts(conv, "user"))
    said = [i.text.split(" · ")[0] for i in conv.items]
    assert said[:6] == ["story", "Once upon", "more", "── DONE", "second", "── DONE"]  # the message did not cut the text in two
    assert said[6:8] == ["/cost", "── DONE"]
    assert conv.backend.after[0] == "running"  # type: ignore[attr-defined]


def test_a_message_that_a_hook_refuses_does_not_keep_the_turn_open(conv: _winlive.Live) -> None:
    sent(conv, "hooked")
    conv.send("one")
    conv.send("two")
    pump(conv, lambda: idle(conv))
    assert conv.state == "done" and not conv.unread
    assert [i.text for i in conv.items if "blocked by hook" in i.text] == ["blocked by hook: no\n\nOriginal prompt: two"]


def test_stop_takes_back_what_was_not_read(conv: _winlive.Live) -> None:
    sent(conv, "busy")
    conv.send("one")
    conv.send("two")
    conv.stop()
    assert not conv.unread and conv.send("stream") and [w[0] for w in conv.waiting] == ["stream"]  # not into the dying turn
    pump(conv, lambda: idle(conv))
    assert texts(conv) == ["Hello", "API Error"]
    notes = [i.text for i in conv.items if i.kind == "note"]
    assert sum("had not read" in n for n in notes) == 2 and any("STOPPED" in n for n in notes)


def test_stop_between_two_turns_does_not_wait_for_a_result(conv: _winlive.Live) -> None:
    sent(conv, "story slow")
    conv.send("more")
    pump(conv, lambda: any(i.text.startswith("──") for i in conv.items))
    assert conv.state == "running"
    conv.stop()
    assert conv.state == "stopped" and not conv.stop_at
    turn(conv, "stream")
    assert conv.state == "done"


def test_unread_message_of_a_process_that_ended_is_named(conv: _winlive.Live) -> None:
    sent(conv, "gone")
    conv.send("one")
    pump(conv, lambda: conv.proc is None)
    assert conv.state == "failed" and not conv.unread
    assert any("had not read" in i.text and "one" in i.text for i in conv.items if i.kind == "note")


def test_nothing_goes_out_while_a_mapped_command_is_answered(conv: _winlive.Live) -> None:
    turn(conv, "stream")
    conv.send("/model opus")
    conv.send("stream")
    assert [w[0] for w in conv.waiting] == ["stream"] and not conv.unread
    pump(conv, lambda: idle(conv))
    assert texts(conv)[-2:] == ["Hello", "API Error"]


def test_relay_prompt_names_the_parent_of_a_grandchild(conv: _winlive.Live) -> None:
    child = conv.kid("c1", role="r", desc="boss")
    grand = conv.kid("g1", child, role="r", desc="small")
    assert "sub-agent of" not in conv.backend.tell(conv, child, "hi")
    said = conv.backend.tell(conv, grand, "hi")
    assert "SendMessage" in said and '"g1"' in said and "sub-agent c1" in said and "<message>\nhi\n</message>" in said


def test_session_running_elsewhere_is_refused(conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent_system.observe._wtrans.live_elsewhere", lambda sid, own=(): "running elsewhere")
    conv.sid = "abc"
    conv.send("stream")
    assert conv.proc is None and conv.state == "failed" and conv.error == "running elsewhere"


def outside(conv: _winlive.Live) -> tuple[Callable[..., None], Callable[..., None]]:
    """(the lead calls the tool of a role on Codex, its answer comes)."""
    conv.away, conv.state = {"builder": ("codex", "gpt-x")}, "running"

    def call(tid: str, kind: str = "builder") -> None:
        use = {"type": "tool_use", "id": tid, "name": _wclaude.TOOL + kind, "input": {"title": "fix it", "brief": "the brief"}}
        conv.backend.read(conv, {"type": "assistant", "message": {"content": [use]}})

    def answer(tid: str, text: str, bad: bool = False) -> None:
        got = {"type": "tool_result", "tool_use_id": tid, "content": [{"type": "text", "text": text}], "is_error": bad}
        conv.backend.read(conv, {"type": "user", "message": {"content": [got]}})

    return call, answer


def test_a_job_on_another_platform_has_its_own_row(conv: _winlive.Live) -> None:
    call, answer = outside(conv)
    call("t1")
    kid = conv.kids["t1"]
    assert (kid.role, kid.desc, kid.state, kid.backend.name, kid.model) == ("builder", "fix it", "running", "codex", "gpt-x")
    assert conv.tell(kid, "more") is False and texts(kid, "user") == ["the brief"]
    answer("t1", "[Codex · gpt-real · sandbox workspace-write]\n\nall done")
    assert (kid.state, kid.model, kid.error) == ("done", "gpt-real", "") and texts(kid) == ["all done"]
    assert texts(kid, "note")[0] == "[Codex · gpt-real · sandbox workspace-write]"
    call("t2")
    answer("t2", "[Codex · gpt-x · model as asked for, not confirmed · ]\n\nCodex failed (exit code 1).\nno such model", bad=True)
    assert (conv.kids["t2"].state, conv.kids["t2"].error) == ("failed", "Codex failed (exit code 1).")
    call("t3", "reviewer")  # not one of this conversation's roles
    assert "t3" not in conv.kids
    call("t4")
    conv.backend.read(conv, {"type": "result", "is_error": False})
    assert (conv.kids["t4"].state, conv.state) == ("stopped", "done")


def test_the_request_for_an_outside_job_is_on_its_row(conv: _winlive.Live) -> None:
    call, answer = outside(conv)
    call("t1")
    ask = {"subtype": "can_use_tool", "tool_name": _wclaude.TOOL + "builder", "input": {"brief": "b"}, "tool_use_id": "t1"}
    conv.backend.read(conv, {"type": "control_request", "request_id": "r", "request": ask})
    kid = conv.kids["t1"]
    assert conv.asks[0].who is kid and conv.asks[0].why == _wteam.handover("builder", "codex", "gpt-x")
    conv.answer(conv.asks[0], False)
    answer("t1", "The user denied this.", bad=True)
    assert (kid.state, kid.error) == ("stopped", "")
    call("t2")
    conv.stop_at = 1.0  # the user stopped the turn
    answer("t2", "The tool use was rejected", bad=True)
    assert conv.kids["t2"].state == "stopped"


def test_a_role_goes_along_into_a_resumed_session_and_its_own_window(conv: _winlive.Live) -> None:
    be, role = conv.backend, ["--model", "haiku", "--agents", "{}", "--agent", "reviewer"]
    conv.sid, conv.extra, conv.duty = "S1", role, _winlive.Duty("reviewer", "t", False, True)
    assert _wclaude.Claude().launch("S1")[-2:] == ["--resume", "S1"]
    assert be.extra(conv) == _wmap.with_hook(role)  # and the hook of the folder notes
    assert be.own_window(conv, "") == ["claude", "--resume", "S1", *_wmap.with_hook(role)]


def relay(conv: _winlive.Live, key: str, text: str) -> _winlive.Kid:
    kid = conv.kid(key, role="r", desc=key)
    assert conv.tell(kid, text)
    return kid


def notes(kid: _winlive.Kid) -> str:
    return "\n".join(i.text for i in kid.items if i.kind == "note")


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("deny me", "auto mode blocked it ([Auto-Mode Bypass]). Nothing was sent."),
        ("keep it", "claude #1 ended its turn without sending it. Nothing was sent."),
    ],
)
def test_a_message_that_did_not_arrive_is_said_where_it_was_typed(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str, why: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    turn(conv, "stream")
    conv.team = True
    kid = relay(conv, "a1", text)
    pump(conv, lambda: idle(conv))
    assert f"NOT DELIVERED: {why} If you still want it, tell the Chief of Staff in its own chat" in notes(kid)
    assert conv.relay_news.startswith("NOT DELIVERED to r: a1") and why in conv.relay_news
    assert not conv.relays and not list((tmp_path / "cfg" / "agent-top" / "relays").iterdir())


def test_open_relays_of_the_same_text_are_not_mixed_up(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    turn(conv, "stream")
    conv.egg = ("claude", "haiku")
    one, two = conv.kid("a1", role="r", desc="one"), relay(conv, "a2", "pass on")
    assert conv.tell(one, "pass on") and [r.kid.key for r in conv.relays] == ["a2", "a1"]
    pump(conv, lambda: idle(conv) and not conv.relays)
    assert "delivered: claude #1 sent it" in notes(one) and "delivered: claude #1 sent it" in notes(two)
    assert not conv.relay_news and not any(k.startswith("egg:") for k in conv.kids)  # his hook leaves those calls


def held(conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, text: str) -> _winlive.Kid:
    """A relay whose turn goes on: the parent has the prompt and has not called yet."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    turn(conv, "stream")
    kid = relay(conv, "a1", text)
    pump(conv, lambda: not conv.mem.get("sent"))
    return kid


def said(conv: _winlive.Live, tid: str, message: str, refused: bool | None = False) -> None:
    """The parent calls SendMessage; `refused` None = no result comes."""
    inp = {"to": "a1", "message": message}
    use = {"type": "tool_use", "id": tid, "name": "SendMessage", "input": inp}
    conv.backend.read(conv, {"type": "assistant", "message": {"id": tid, "content": [use]}})
    if refused is None:
        return
    back = "auto mode cannot determine the safety of SendMessage right now." if refused else '{"success": true}'
    result = {"type": "tool_result", "tool_use_id": tid, "content": back, "is_error": refused}
    conv.backend.read(conv, {"type": "user", "message": {"content": [result]}})


def over(conv: _winlive.Live) -> None:
    conv.backend.read(conv, {"type": "result", "subtype": "success", "is_error": False, "session_id": "S1", "result": "ok"})


def test_a_second_call_that_works_takes_the_notice_back(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    said(conv, "c1", "hold me", None)
    assert _wteam.relay_taken("S1", "a1", "hold me")  # as the hook does for the first call
    result = {"type": "tool_result", "tool_use_id": "c1", "content": "try again", "is_error": True}
    conv.backend.read(conv, {"type": "user", "message": {"content": [result]}})
    assert "NOT DELIVERED" in notes(kid)
    assert _wteam.relay_taken("S1", "a1", "hold me")  # the second one goes unchanged too
    said(conv, "c2", "hold me")
    over(conv)
    assert "delivered: claude #1 sent it at the second try: do not send it again" in notes(kid)
    assert conv.relay_news.startswith("DELIVERED to r: a1 after all") and not conv.relays


@pytest.mark.parametrize(
    ("refused", "head"), [(False, "CHANGED ON THE WAY"), (True, "NOT DELIVERED: auto mode blocked it"), (None, "NOT CONFIRMED")]
)
def test_a_changed_text_is_reported_by_what_became_of_it(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, refused: bool | None, head: str
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    said(conv, "c1", '"hold me"', refused)
    over(conv)
    assert head in notes(kid) and conv.relay_news.startswith(head.split(":")[0]) and not conv.relays
    assert ("NOT DELIVERED" in notes(kid)) == (refused is True) and ('\n"hold me"' in notes(kid)) == (refused is False)


def test_the_same_text_typed_again_after_a_denial_is_not_reported_lost(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    said(conv, "c1", "hold me", True)
    assert "NOT DELIVERED" in notes(kid)
    conv.relay_news = ""  # as the status line takes it
    assert conv.tell(kid, "hold me")
    pump(conv, lambda: not conv.mem.get("sent"))
    said(conv, "c2", "hold me")
    over(conv)
    assert notes(kid).split("\n")[-1].startswith("delivered: claude #1 sent it")
    assert "NOT DELIVERED" not in conv.relay_news and not conv.relays


def test_two_messages_merged_into_one_call_are_not_reported_lost(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    assert conv.tell(kid, "hold me too")
    pump(conv, lambda: not conv.mem.get("sent"))
    said(conv, "c1", "hold me, and hold me too")
    over(conv)
    assert notes(kid).count("CHANGED ON THE WAY") == 2 and "Nothing was sent" not in notes(kid)
    assert not conv.relays


def test_a_process_that_ends_during_the_call_leaves_it_open(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    said(conv, "c1", "hold me", None)
    assert conv.proc
    conv.proc.kill()
    pump(conv, lambda: conv.proc is None)
    assert "NOT CONFIRMED: the process of claude #1 ended before the call was answered" in notes(kid)
    assert "NOT DELIVERED" not in notes(kid)


def test_of_the_same_text_twice_the_one_that_was_not_taken_back_stays(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    assert conv.tell(kid, "hold me")
    assert len(conv.relays) == 2
    conv.taken_back(conv.relays[1].prompt)
    assert len(conv.relays) == 1 and notes(kid).count("taken back") == 1
    assert _wteam.relay_taken("S1", "a1", "hold me")  # the other one still has its mark


def test_the_same_text_twice_keeps_a_mark_for_the_second_call(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    assert conv.tell(kid, "hold me")
    pump(conv, lambda: not conv.mem.get("sent"))
    Path(conv.relays[1].mark).unlink()  # the hook takes any of the two for the first call
    said(conv, "c1", "hold me")
    assert _wteam.relay_taken("S1", "a1", "hold me")
    said(conv, "c2", "hold me")
    assert not conv.relays and notes(kid).count("delivered: claude #1 sent it") == 2


def test_a_prompt_that_the_cli_gives_back_is_reported(
    conv: _winlive.Live, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    kid = held(conv, monkeypatch, tmp_path, "hold me")
    conv.mem["sent"] = {"u1": conv.relays[0].prompt}  # as if the CLI had not taken it yet
    back = {"subtype": "success", "request_id": "r9", "response": {"cancelled": True}}
    conv.mem["cancels"] = {"r9": "u1"}
    conv.backend.read(conv, {"type": "control_response", "response": back})
    assert "it was taken back before claude #1 got it" in notes(kid) and not conv.relays
