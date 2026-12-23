from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from agent_system.observe import _wcodex, _winlive, chat

pytestmark = pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="Windows and Linux only")

# A fake `codex app-server`: the text of a turn picks what happens. Everything it receives goes to a log.
FAKE = r"""
import json, sys

log = open(sys.argv[1], "a", encoding="utf-8")
turns, direct = 0, sys.argv[2] == "direct"
pending = {}  # server request id -> what follows its answer


def send(**d):
    print(json.dumps(d), flush=True)


def note(method, **params):
    send(method=method, params=params)


def item(tid, done, **it):
    note("item/completed" if done else "item/started", threadId=tid, turnId="u", item=it)


def ask(rid, method, then=None, tid="T", **params):
    pending[rid] = then
    send(id=rid, method=method, params={"threadId": tid, "turnId": "u", "itemId": "i%s" % rid, **params})


def done(tid, turn, status="completed", error=None):
    note("turn/completed", threadId=tid, turn={"id": turn, "status": status, "error": error})


def run(text, turn):
    if text == "hello":
        item("T", False, type="agentMessage", id="m1", text="")
        note("item/agentMessage/delta", threadId="T", itemId="m1", delta="Hel")
        note("item/agentMessage/delta", threadId="T", itemId="m1", delta="lo")
        item("T", True, type="agentMessage", id="m1", text="Hello")
        item("T", False, type="commandExecution", id="c1", command="echo hi", cwd="w", status="inProgress")
        note("item/commandExecution/outputDelta", threadId="T", itemId="c1", delta="hi\n")
        item("T", True, type="commandExecution", id="c1", command="echo hi", cwd="w", status="completed",
             aggregatedOutput="hi\nall\n", exitCode=0)
        one = {"totalTokens": 110, "inputTokens": 100, "cachedInputTokens": 40, "outputTokens": 10}
        two = {k: 2 * v for k, v in one.items()}
        note("thread/tokenUsage/updated", threadId="T", turnId=turn, tokenUsage={"total": one, "last": one})
        note("thread/tokenUsage/updated", threadId="T", turnId=turn, tokenUsage={"total": two, "last": one})
        done("T", turn)
    elif text == "approve":
        def c(a):
            item("T", False, type="fileChange", id="i1", status="inProgress",
                 changes=[{"path": "b.txt", "kind": {"type": "add"}, "diff": "x" * 30000 + "END"}])
            ask(1, "item/fileChange/requestApproval", p)

        def p(a):
            ask(2, "item/permissions/requestApproval", q, cwd="w", permissions={"network": {"enabled": True}, "fileSystem": None})

        def q(a):
            opts = [{"label": "red", "description": "r"}, {"label": "blue", "description": "b"}]
            ask(3, "item/tool/requestUserInput", u, questions=[
                {"id": "a", "header": "Color", "question": "Which?", "options": opts},
                {"id": "b", "header": "Name", "question": "Name?"}])

        def u(a):
            ask(4, "item/tool/call", m)

        def m(a):
            empty = {"type": "object", "properties": {}}
            ask(5, "mcpServer/elicitation/request", f, serverName="s", mode="form", message="Run tool?", requestedSchema=empty)

        def f(a):
            full = {"type": "object", "properties": {"n": {"type": "string"}}}
            ask(6, "mcpServer/elicitation/request", lambda a: done("T", turn), serverName="s", mode="form", message="Name?",
                requestedSchema=full)

        ask(0, "item/commandExecution/requestApproval", c, command="rm -rf " + "y" * 30000, cwd="w")
    elif text == "wider":
        def rights(a):
            ask(2, "item/permissions/requestApproval", lambda a: done("T", turn), cwd="w", permissions={"network": {"enabled": True}})

        ask(1, "item/fileChange/requestApproval", rights)
    elif text == "withdraw":
        send(id=9, method="item/commandExecution/requestApproval", params={"threadId": "T", "command": "ls"})
        note("serverRequest/resolved", threadId="T", requestId=9)
        done("T", turn)
    elif text == "spawn":
        item("T", True, type="subAgentActivity", id="s", kind="started", model="small", agentThreadId="C",
             agentPath="/root/pong")
        note("turn/started", threadId="C", turn={"id": "cu"})
        ask(7, "item/commandExecution/requestApproval", lambda a: done("T", turn), tid="C", command="echo child")
        note("item/agentMessage/delta", threadId="G", itemId="g1", delta="deep")
    elif text == "finish child":
        note("item/agentMessage/delta", threadId="C", itemId="cm", delta="PONG")
        done("C", "cu")
        done("T", turn)
    elif text == "bad model":
        e = {"message": "not supported", "codexErrorInfo": "modelNotFound"}
        note("error", threadId="T", turnId=turn, error=e, willRetry=False)
        done("T", turn, "failed", e)
    elif text.startswith("Relay "):
        done("T", turn)
    elif text == "die":
        sys.exit(3)
    # "slow" stays open until it is interrupted


for line in sys.stdin:
    d = json.loads(line)
    log.write(line)
    log.flush()
    method, p, i = d.get("method"), d.get("params") or {}, d.get("id")
    if method is None:
        then = pending.pop(i, None)
        if then:
            then(d)
    elif method == "initialize":
        send(id=i, result={})
    elif method in ("thread/start", "thread/resume"):
        send(id=i, result={"thread": {"id": "T"}, "model": "small"})
        if method == "thread/resume":
            old = {"totalTokens": 5, "inputTokens": 5, "cachedInputTokens": 0, "outputTokens": 0}
            note("thread/tokenUsage/updated", threadId="T", turnId="old", tokenUsage={"total": old, "last": old})
    elif method == "turn/start":
        turns += 1
        turn = "cu2" if p["threadId"] == "C" else "u%s" % turns
        send(id=i, result={"turn": {"id": turn, "status": "inProgress"}})
        note("turn/started", threadId=p["threadId"], turn={"id": turn})
        if p["threadId"] == "T":
            run(p["input"][0]["text"], turn)
    elif method == "turn/steer":
        send(id=i, result={"turnId": p["expectedTurnId"]})
    elif method == "turn/interrupt":
        send(id=i, result={})
        done(p["threadId"], p["turnId"], "interrupted")
    elif method == "thread/read":
        t = p["threadId"]
        parent = "C" if t == "G" else "T"
        send(id=i, result={"thread": {"id": t, "parentThreadId": parent, "agentNickname": "Euclid" + t,
                                      "agentRole": None, "canAcceptDirectInput": direct, "model": "small"}})
    elif method == "model/list":
        send(id=i, result={"data": [{"model": "small"}, {"model": "big"}]})
"""


def make(tmp_path: Path, mode: str = "relay", extra: list[str] | None = None, sid: str = "") -> tuple[_winlive.Live, Path]:
    script, log = tmp_path / "fake.py", tmp_path / "log.jsonl"
    script.write_text(FAKE)

    class Fake(_wcodex.Codex):
        def launch(self, sid: str) -> list[str]:
            return [sys.executable, "-u", str(script), str(log), mode]

    return _winlive.Live(1, Fake(), str(tmp_path), extra or [], lambda *a: None, sid), log


def pump_until(conv: _winlive.Live, cond, secs: float = 60) -> None:
    end = time.monotonic() + secs
    while not cond():
        assert time.monotonic() < end, f"timed out: {conv.state} {conv.error} {[i.text[:100] for i in conv.items]}"
        conv.pump()
        time.sleep(0.01)


def turn(conv: _winlive.Live, text: str) -> None:
    assert conv.send(text)
    pump_until(conv, lambda: conv.state != "running")


def sent(log: Path) -> list[dict]:
    return [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]


def params(log: Path, method: str) -> list[dict]:
    return [d["params"] for d in sent(log) if d.get("method") == method]


def texts(conv: chat.Conv) -> list[str]:
    return [i.text for i in conv.items]


def close(conv: _winlive.Live) -> None:
    conv.quit()
    pump_until(conv, lambda: conv.proc is None)


def test_turn_text_tool_tokens_and_second_turn(tmp_path: Path) -> None:
    conv, log = make(tmp_path)
    try:
        turn(conv, "hello")
        assert conv.state == "done" and conv.sid == "T" and conv.model == "small"
        assert [i.text for i in conv.items if i.kind == "text"] == ["Hello"]
        tool = next(i for i in conv.items if i.kind == "tool")
        assert (tool.name, tool.status, tool.text) == ("shell", "ok", "hi\nall\n")
        assert "echo hi" in tool.inp
        assert "tokens: 200 in (80 cached) · 20 out" in texts(conv)
        assert conv.proc
        pid = conv.proc.pid
        turn(conv, "hello")
        assert conv.proc.pid == pid
        start = params(log, "thread/start")
        assert len(start) == 1 and "model" not in start[0]
        assert (start[0]["approvalPolicy"], start[0]["approvalsReviewer"], start[0]["sandbox"]) == (
            "untrusted",
            "user",
            "workspace-write",
        )
    finally:
        close(conv)


def test_model_resume_and_private_extra(tmp_path: Path) -> None:
    conv, log = make(tmp_path, extra=["--model", "big"], sid="T")
    try:
        turn(conv, "hello")
        assert not params(log, "thread/start")
        assert "tokens: 200 in (80 cached) · 20 out" in texts(conv)  # the replayed usage of the old turn is not counted
        resume = params(log, "thread/resume")[0]
        assert resume["threadId"] == "T" and resume["model"] == "big"
        assert resume["sandbox"] == "workspace-write" and resume["approvalPolicy"] == "untrusted"
        assert _wcodex.Codex().extra(conv) == []
        assert _wcodex.Codex().interactive("T") == ["codex", "resume", "T"]
    finally:
        close(conv)


def test_every_request_is_answered_once_and_only_as_asked(tmp_path: Path) -> None:
    conv, log = make(tmp_path)

    def next_ask() -> _winlive.Ask:
        pump_until(conv, lambda: conv.asks)
        assert len(conv.asks) == 1
        return conv.asks[0]

    try:
        conv.send("approve")
        a = next_ask()
        assert a.id == "0" and a.who is conv and a.body.startswith("rm -rf " + "y" * 30000)
        conv.answer(a, True)
        a = next_ask()
        assert a.tool == "file change" and "add b.txt" in a.body and a.body.endswith("END")
        conv.answer(a, False)
        a = next_ask()
        assert a.tool == "permissions" and "network" in a.body
        conv.answer(a, True)
        a = next_ask()
        assert a.question and "2. blue" in a.body
        conv.answer(a, True, "2")
        a = next_ask()
        assert a.tool == "Name"
        conv.answer(a, True, "Bob")
        a = next_ask()
        assert a.tool == "MCP s" and "Run tool?" in a.body
        conv.answer(a, True)
        pump_until(conv, lambda: conv.state != "running")
        replies = {d["id"]: d for d in sent(log) if "method" not in d}
        assert len(replies) == len([d for d in sent(log) if "method" not in d]) == 7
        assert replies[0]["result"] == {"decision": "accept"}
        assert replies[1]["result"] == {"decision": "decline"}
        assert replies[2]["result"] == {"permissions": {"network": {"enabled": True}}, "scope": "turn"}
        assert replies[3]["result"] == {"answers": {"a": {"answers": ["blue"]}, "b": {"answers": ["Bob"]}}}
        assert replies[4]["error"]["code"] == -32601 and "result" not in replies[4]
        assert replies[5]["result"] == {"action": "accept", "content": {}}
        assert replies[6]["result"] == {"action": "decline", "content": None}
        assert any("wants a form" in t for t in texts(conv))
    finally:
        close(conv)


def test_withdrawn_request_is_dropped(tmp_path: Path) -> None:
    conv, log = make(tmp_path)
    try:
        turn(conv, "withdraw")
        assert conv.state == "done" and not conv.asks
        assert not [d for d in sent(log) if "method" not in d]
    finally:
        close(conv)


def test_sub_agents_appear_ask_and_are_relayed_to(tmp_path: Path) -> None:
    conv, log = make(tmp_path)
    try:
        conv.send("spawn")
        pump_until(conv, lambda: conv.asks and "G" in conv.kids and conv.kids["G"].parent is conv.kids.get("C"))
        kid, deep = conv.kids["C"], conv.kids["G"]
        assert conv.asks[0].who is kid
        assert (kid.role, kid.desc, kid.model, kid.state, kid.depth) == ("sub-agent", "pong", "small", "running", 1)
        assert deep.desc == "EuclidG" and deep.depth == 2 and texts(deep)[0] == "deep"
        conv.answer(conv.asks[0], True)
        pump_until(conv, lambda: conv.state != "running")
        assert kid.state == "running"  # only its own turn ends it
        assert kid.send("psst")
        pump_until(conv, lambda: conv.state != "running")
        assert "psst" in params(log, "turn/start")[-1]["input"][0]["text"]
        assert params(log, "turn/start")[-1]["threadId"] == "T"
        turn(conv, "finish child")
        assert kid.state == "done" and "PONG" in texts(kid)
    finally:
        close(conv)


def test_direct_sub_agent_is_told_steered_stopped_and_woken(tmp_path: Path) -> None:
    conv, log = make(tmp_path, "direct")
    try:
        conv.send("spawn")
        pump_until(conv, lambda: conv.asks and conv.mem["direct"].get("C"))
        conv.answer(conv.asks[0], True)
        pump_until(conv, lambda: conv.state != "running")
        kid = conv.kids["C"]
        kid.send("more")
        pump_until(conv, lambda: params(log, "turn/steer"))
        assert params(log, "turn/steer")[0]["expectedTurnId"] == "cu"
        kid.stop()
        pump_until(conv, lambda: kid.state == "stopped")
        assert params(log, "turn/interrupt") == [{"threadId": "C", "turnId": "cu"}]
        kid.send("again")
        assert kid.state == "running"
        pump_until(conv, lambda: conv.mem["turn"].get("C") == "cu2")
        assert params(log, "turn/start")[-1]["threadId"] == "C"
    finally:
        close(conv)


def test_stop_is_not_an_error_and_the_process_goes_on(tmp_path: Path) -> None:
    conv, log = make(tmp_path)
    try:
        conv.send("slow")
        conv.stop()  # before the handshake: nothing is sent
        assert conv.state == "stopped"
        turn(conv, "hello")
        conv.send("slow")
        pump_until(conv, lambda: conv.mem["turn"].get("T"))
        pid = conv.proc.pid
        conv.stop()
        pump_until(conv, lambda: conv.state != "running")
        assert conv.state == "stopped" and not conv.error
        turn(conv, "hello")
        assert conv.state == "done" and conv.proc.pid == pid
        assert "slow" in [p["input"][0]["text"] for p in params(log, "turn/start")]
    finally:
        close(conv)


def test_model_not_found_says_how_to_choose(tmp_path: Path) -> None:
    conv, _ = make(tmp_path)
    try:
        turn(conv, "bad model")
        assert conv.state == "failed"
        assert "agent-top --model codex=" in conv.error and "small, big" in conv.error
    finally:
        close(conv)


def test_exit_in_a_turn_fails_and_the_next_message_resumes(tmp_path: Path) -> None:
    conv, log = make(tmp_path)
    try:
        conv.send("die")
        pump_until(conv, lambda: conv.proc is None)
        assert conv.state == "failed"
        turn(conv, "hello")
        assert params(log, "thread/resume")[0]["threadId"] == "T" and conv.state == "done"
    finally:
        close(conv)
    assert conv.proc is None and os.path.exists(log)


READER, BUILDER = _winlive.Duty("reviewer", "Only look.", False, True), _winlive.Duty("builder", "Build it.", True, True)


@pytest.mark.parametrize(("duty", "box"), [(READER, "read-only"), (BUILDER, "workspace-write")])
@pytest.mark.parametrize("sid", ["", "T"])
def test_a_role_has_its_sandbox_and_instructions_also_after_a_resume(tmp_path: Path, duty: _winlive.Duty, box: str, sid: str) -> None:
    conv, log = make(tmp_path, extra=["--model", "big"], sid=sid)
    conv.duty = duty
    assert ("first message" in conv.backend.no_window(conv)) == (not sid)
    try:
        turn(conv, "hello")
        (p,) = params(log, "thread/resume" if sid else "thread/start")
        assert (p["sandbox"], p["developerInstructions"], p["model"]) == (box, duty.text, "big")
        assert p["approvalPolicy"] == "untrusted" and p["approvalsReviewer"] == "user"
        assert conv.backend.own_window(conv, "") == ["codex", "resume", "T", "-s", box] and not conv.backend.no_window(conv)
        conv.send("wider")
        pump_until(conv, lambda: conv.asks or conv.state != "running")
        assert bool(conv.asks) == duty.writes  # a role that only reads cannot be given a file change
        if conv.asks:
            conv.answer(conv.asks[0], True)
        pump_until(conv, lambda: conv.state != "running")
        got = {d["id"]: d["result"] for d in sent(log) if "result" in d}
        assert got == {1: {"decision": "accept" if duty.writes else "decline"}, 2: {"permissions": {}, "scope": "turn"}}
    finally:
        close(conv)


@pytest.mark.parametrize(
    ("config", "passed"),
    [
        ('[windows]\nsandbox = "elevated"', "elevated"),
        ('[windows]\nsandbox = "unelevated"', "unelevated"),
        ('sandbox_mode = "danger-full-access"', ""),
        ('[windows]\nsandbox = "danger-full-access"', ""),
        ('[windows]\nsandbox = ["elevated"]', ""),
        ("windows = 1", ""),
        ("[windows", ""),
        (None, ""),
    ],
)
@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_only_the_windows_sandbox_of_the_user_goes_along(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: str | None, passed: str, platform: str
) -> None:
    if config is not None:
        (tmp_path / "config.toml").write_text(config)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", platform)
    argv, _ = _wcodex.work(BUILDER, "small")
    want = [f"windows.sandbox={passed}"] if passed and platform == "win32" else []
    assert [a for a in argv if a.startswith("windows.")] == want and ("-c" in argv) == bool(want)
    assert "--ignore-user-config" in argv and argv[-1] == "-"
    why = _wcodex.refused("sandbox: read-only\nuser\n", True, True)
    assert ("is not set" in why) == (platform == "win32" and not passed)


def test_a_log_with_a_gap_does_not_say_that_all_was_rejected() -> None:
    err = "sandbox: read-only\nuser\n2026-01-01T0Z ERROR codex_core::tools::router: error=Rejected(x)\n"
    assert _wcodex.refused(err, False, True) and not _wcodex.refused(err, False, False)


def test_one_job_without_a_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    for duty, box in ((READER, "read-only"), (BUILDER, "workspace-write")):
        argv, more = _wcodex.work(duty, "small")
        assert argv[:4] == ["codex", "exec", "-m", "small"] and argv[argv.index("-s") + 1] == box and argv[-1] == "-" and not more
        assert " --disable apps --disable plugins " in " ".join(argv)
        assert {"--ignore-user-config", "--ignore-rules"} < set(argv) and not [
            a for a in argv if "yolo" in a or "bypass" in a or "auto" in a
        ]
    err = "OpenAI Codex\n--------\nmodel: small-1\nsandbox: read-only\nsession id: s\n--------\nuser\nmodel: other\n"
    assert _wcodex.worked(" ok\n", err, False) == ("ok", "small-1", "sandbox read-only · session id s")
    assert _wcodex.worked("", "boom", False) == ("", "", "")
