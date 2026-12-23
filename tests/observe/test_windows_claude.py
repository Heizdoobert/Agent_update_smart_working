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

from agent_system.observe import _wclaude, _winlive  # noqa: E402

FAKE = r"""
import json, os, subprocess, sys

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
    elif word == "notified":
        result("old", origin={"kind": "task-notification"}, queued_turn_count=0)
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

    def launch(self, sid: str) -> list[str]:
        return [sys.executable, "-u", str(self.script)]

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        self.got.append(d)
        try:
            super().read(conv, d)
        except BaseException as e:  # `Conv._line` would swallow it
            self.errors.append(e)
            raise


@pytest.fixture
def conv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_winlive.Live]:
    monkeypatch.setattr("agent_system.observe._wtrans.live_elsewhere", lambda sid, own=(): "")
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


def test_notification_result_does_not_end_the_user_turn(conv: _winlive.Live) -> None:
    conv.send("notified")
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
