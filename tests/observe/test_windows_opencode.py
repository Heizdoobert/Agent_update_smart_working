"""The OpenCode driver against a fake `opencode` (serve + acp) in Python. No network beyond loopback."""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

if sys.platform not in ("win32", "linux"):
    pytest.skip("Windows and Linux only", allow_module_level=True)

from agent_system.observe import _wopencode as oc  # noqa: E402
from agent_system.observe._winlive import Duty, Live  # noqa: E402

FAKE = r"""
import base64, http.server, json, os, socketserver, sys

RULES = [{"action": "*", "resource": "*", "effect": "allow"}, {"action": "shell", "resource": "rm *", "effect": "deny"}]
PLAN = [*RULES, {"action": "edit", "resource": "*", "effect": "deny"}]


def serve():
    cfg = {"agents": {}, **json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])}
    want = "Basic " + base64.b64encode(("opencode:" + os.environ["OPENCODE_PASSWORD"]).encode()).decode()
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(1)
            extra = cfg["permissions"] if len(seen) > 1 else []  # the configuration is applied late
            body = json.dumps({"data": [{"id": n, "permissions": [*r, *extra]} for n, r in (("build", RULES), ("plan", PLAN), *((n, RULES) for n in cfg["agents"] if n[:5] == "team-"))]})
            self.send_response(200 if self.headers["Authorization"] == want else 401)
            self.end_headers()
            self.wfile.write(body.encode())

        def log_message(self, *a):
            pass

    s = socketserver.TCPServer(("127.0.0.1", 0), H)  # HTTPServer looks its own name up, slowly
    print(json.dumps({"url": "http://127.0.0.1:%d" % s.server_address[1]}), flush=True)
    s.serve_forever()


def out(**d):
    print(json.dumps({"jsonrpc": "2.0", **d}), flush=True)


def up(sid, kind, **u):
    out(method="session/update", params={"sessionId": sid, "update": {"sessionUpdate": kind, **u}})


def say(sid, mid, text):
    up(sid, "agent_message_chunk", messageId=mid, content={"type": "text", "text": text})


def child(type_, **d):
    base = {"rootSessionId": "ses_1", "childSessionId": "ses_kid", "parentSessionId": "ses_1", "title": "child echo"}
    out(method="opencode/session/child_update", params={**base, "type": type_, **d})


def ask(rid, call):
    opts = [{"optionId": o, "kind": k} for o, k in (("o1", "allow_once"), ("oa", "allow_always"), ("o2", "reject_once"))]
    out(id=rid, method="session/request_permission", params={"sessionId": "ses_1", "toolCall": call, "options": opts})


def acp():
    log = open(os.environ["FAKE_LOG"], "a", encoding="utf-8")
    log.write(os.environ["OPENCODE_CONFIG_CONTENT"] + "\n")
    tries, prompt = 0, None
    for line in sys.stdin:
        log.write(line)
        log.flush()
        d = json.loads(line)
        m, rid, p = d.get("method"), d.get("id"), d.get("params") or {}
        if m == "initialize":
            out(id=rid, result={"protocolVersion": 1})
        elif m == "session/new":
            tries += 1
            if tries == 1:
                out(id=rid, error={"code": -32603, "message": "No models", "data": {"errorName": "CatalogNotReady"}})
                continue
            cmds = [{"name": "init", "description": "setup"}]
            up("ses_1", "available_commands_update", availableCommands=cmds)
            out(id=rid, result={"sessionId": "ses_1", "configOptions": [{"id": "model", "currentValue": "a/b"}]})
        elif m == "session/resume":
            out(id=rid, error={"code": -32603, "message": "cannot resume"})
        elif m == "session/load":
            say(p["sessionId"], "old", "REPLAYED")
            out(id=rid, result={})
        elif m == "session/set_config_option":
            value = os.environ.get("FAKE_STAYS") if p["configId"] == "mode" else None
            out(id=rid, result={"configOptions": [{"id": p["configId"], "currentValue": value or p["value"]}]})
        elif m == "session/prompt":
            prompt, text = rid, p["prompt"][0]["text"]
            if text == "edit":
                call = {"toolCallId": "c1", "name": "write", "rawInput": {"path": "f", "content": "new"}}
                up("ses_1", "tool_call", **call, status="pending")
                ask(0, {**call, "content": [{"type": "diff", "path": "f", "oldText": "old", "newText": "new"}]})
            elif text == "sub":
                raw = {"agent": "general", "description": "child echo", "prompt": "do it"}
                up("ses_1", "tool_call", toolCallId="s1", name="subagent", status="pending", rawInput=raw)
                child("status", status="created")
                meta = {"metadata": {"sessionID": "ses_kid"}}
                up("ses_1", "tool_call_update", toolCallId="s1", status="completed", rawOutput=meta)
                up("ses_1", "usage_update", cost={"amount": 0.5})
                out(id=rid, result={"stopReason": "end_turn"})
                kid_call = {"toolCallId": "ses_kid:k1", "name": "shell", "rawInput": {"command": "echo"}}
                child("update", update={"sessionUpdate": "tool_call", **kid_call, "status": "pending"})
                ask(1, {**kid_call, "_meta": {"opencode/child-session": {"id": "ses_kid", "parentID": "ses_1"}}})
            elif text != "hang":
                say("ses_1", "m1", "hel")
                say("ses_1", "m1", "lo " + text)
                out(id=rid, result={"stopReason": "end_turn", "usage": {"inputTokens": 3, "outputTokens": 1}})
        elif m == "session/cancel":
            out(id=prompt, result={"stopReason": "cancelled"})
        elif m is None:
            option = d["result"]["outcome"].get("optionId")
            if rid == 0:
                status = "completed" if option == "o1" else "failed"
                err = {} if option == "o1" else {"error": "The user declined this tool call"}
                up("ses_1", "tool_call_update", toolCallId="c1", status=status, rawOutput=err)
                out(id=prompt, result={"stopReason": "end_turn" if option == "o1" else "cancelled"})
            else:
                child("update", update={"sessionUpdate": "agent_message_chunk", "messageId": "k", "content": {"text": "DONE"}})
                child("status", status="completed")
                say("ses_1", "m2", "the child is done")
        else:
            out(id=rid, error={"code": -32601, "message": "Method not found"})


def run():
    print(json.dumps([sys.argv[1:], sys.stdin.read(), os.environ["OPENCODE_CONFIG_CONTENT"], os.environ.get("AGENT_TOP_ROLE")]))


{"serve": serve, "acp": acp, "run": run}[sys.argv[1]]()
"""


class Fake(oc.OpenCode):
    def __init__(self, script: Path) -> None:
        super().__init__()
        self.script = script

    def launch(self, sid: str) -> list[str]:
        argv = super().launch(sid)
        return [*argv[:-1], sys.executable, str(self.script)]


Make = Callable[..., Live]


@pytest.fixture
def make(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    script = tmp_path / "fake.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.jsonl"))
    monkeypatch.delenv(oc.VAR, raising=False)
    monkeypatch.setattr(oc, "RETRY_SECS", 0.2)  # the fake's catalog is ready at once on the second try
    made: list[Live] = []

    def new(*extra: str, sid: str = "") -> Live:
        made.append(Live(1, Fake(script), str(tmp_path), list(extra), lambda *a: None, sid))
        return made[-1]

    yield new
    for c in made:
        c.quit()
        pump(c, lambda c=c: not c.proc)


def pump(c: Live, until: Callable[[], Any]) -> None:
    end = time.monotonic() + 30
    while not until():
        assert time.monotonic() < end, [(i.kind, i.text) for i in c.items]
        c.pump()
        time.sleep(0.02)


def texts(c: Any) -> list[str]:
    return [i.text for i in c.items if i.kind == "text"]


def log(tmp_path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()]


def test_rules_never_turn_a_deny_into_an_ask() -> None:
    def last(rules: list[dict[str, str]], action: str) -> str:
        return [r for r in rules if r["action"] == action and r["resource"] == "*"][-1]["effect"]

    have = [
        {"action": "*", "resource": "*", "effect": "allow"},
        {"action": "edit", "resource": "*", "effect": "deny"},
        {"action": "read", "resource": "*", "effect": "deny"},
    ]
    got = oc.ask_rules(have)
    assert (last(got, "shell"), last(got, "edit")) == ("ask", "deny")
    assert {r["action"] for r in got} == {"shell", "edit"}


def test_launch_and_interactive() -> None:
    b = oc.OpenCode()
    argv = b.launch("")
    assert argv[:4] == [sys.executable, "-I", "-c", oc.BOOT] and "--auto" not in argv
    assert b.interactive("ses_x") == ["opencode", "--standalone", "--session", "ses_x"]


def test_turns_model_commands_and_merged_rules(make: Make, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mine = {"model": "x/y", "agents": {"plan": {"permissions": [{"action": "read", "resource": "s", "effect": "deny"}]}}}
    monkeypatch.setenv(oc.VAR, json.dumps(mine))
    c = make("--model", "opencode/free")
    c.send("one")
    pump(c, lambda: c.state == "done")
    c.send("/init now")
    pump(c, lambda: len(texts(c)) == 1 and texts(c)[0].endswith("/init now") and c.state == "done")
    assert texts(c) == ["hello onehello /init now"]  # the fake reuses the message id
    assert (c.sid, c.model, c.commands) == ("ses_1", "opencode/free", {"init": "setup"})
    env = log(tmp_path)[0]
    assert env["model"] == "x/y" and env["agents"]["plan"]["permissions"][0]["resource"] == "s"
    plan = env["agents"]["plan"]["permissions"]
    assert [r["effect"] for r in plan if r["action"] == "edit" and r["resource"] == "*"][-1] == "deny"
    assert {"action": "shell", "resource": "rm *", "effect": "deny"} in env["agents"]["build"]["permissions"]
    assert not any(r["action"] == oc.SENTINEL for a in env["agents"].values() for r in a["permissions"])


@pytest.mark.parametrize("allow", [True, False])
def test_edit_asks_once_with_the_diff(make: Make, tmp_path: Path, allow: bool) -> None:
    c = make()
    c.send("edit")
    pump(c, lambda: c.asks)
    assert '"content": "new"' in c.asks[0].body and "-old\n+new" in c.asks[0].body and c.asks[0].who is c
    c.answer(c.asks[0], allow)
    pump(c, lambda: c.state != "running")
    assert c.state == "done" and not c.error
    assert next(i for i in c.items if i.kind == "tool").status == ("ok" if allow else "denied")
    assert any("ends the turn" in i.text for i in c.items) is not allow
    assert log(tmp_path)[-1]["result"]["outcome"]["optionId"] == ("o1" if allow else "o2")


def test_background_sub_agent_and_the_turn_after_it(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oc, "QUIET_SECS", 1.0)
    c = make()
    c.send("sub")
    pump(c, lambda: c.asks)
    kid = c.kids["ses_kid"]
    assert c.asks[0].who is kid and (kid.role, kid.desc, kid.state) == ("general", "child echo", "running")
    assert c.cost == 0.5 and kid.items[0].text == "do it"
    c.answer(c.asks[0], True)
    pump(c, lambda: "the child is done" in texts(c))
    assert c.state == "running" and kid.state == "done" and texts(kid) == ["DONE"]
    pump(c, lambda: c.state == "done")  # no end marker: silence ends it


def test_interrupt_keeps_the_process(make: Make) -> None:
    c = make()
    c.send("hang")
    pump(c, lambda: c.mem.get("turn"))
    c.stop()
    pump(c, lambda: c.state == "stopped")
    assert c.proc
    c.send("again")
    pump(c, lambda: c.state == "done")


def test_resume_falls_back_to_load_without_the_replay(make: Make) -> None:
    c = make(sid="ses_1")
    c.send("x")
    pump(c, lambda: c.state == "done")
    assert texts(c) == ["hello x"]


def test_no_rules_no_process(make: Make, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(oc.VAR, "not json")
    c = make()
    c.send("x")
    pump(c, lambda: not c.proc and c.state != "running")
    assert c.state == "failed" and "permission rules" in c.error


def test_a_refused_key_says_what_to_do() -> None:
    from agent_system.observe._wopencode import _refused

    said = _refused("Authentication required: provider authentication required\nstack")
    assert said.startswith("401") and "/start" in said and "\n" not in said
    assert _refused("no such model") == "no such model"


ALLOW, SOME = {"action": "*", "resource": "*", "effect": "allow"}, {"action": "shell", "resource": "rm *", "effect": "deny"}
READER, BUILDER = Duty("reviewer", "Only look.", False, True), Duty("builder", "Build it.", True, True)


def effect(rules: list[dict[str, str]], action: str, resource: str = "x") -> str:
    """As OpenCode decides: the last rule that fits."""
    fits = [r for r in rules if fnmatch.fnmatchcase(action, r["action"]) and fnmatch.fnmatchcase(resource, r["resource"])]
    return fits[-1]["effect"]


@pytest.mark.parametrize("alone", [True, False])
@pytest.mark.parametrize("duty", [READER, BUILDER])
def test_a_role_gets_what_it_needs_and_never_more_than_the_user_allows(duty: Duty, alone: bool) -> None:
    def role(*own: dict[str, str]) -> list[dict[str, str]]:
        have = [ALLOW, SOME, *own]
        return [*have, *oc.role_rules(have, duty.writes, duty.shell, alone)]

    got = role()
    ok = "allow" if alone else "ask"
    assert effect(got, "read") == effect(got, "grep") == "allow"
    assert effect(got, "edit") == (ok if duty.writes else "deny")
    assert effect(got, "shell") == ("deny" if alone else "ask") and effect(got, "shell", "rm a") == "deny"
    assert {effect(got, a) for a in ("external_directory", "subagent", "webfetch", "some_mcp_tool")} == {"deny"}
    assert {effect(got, a, r) for a in ("read", "edit") for r in ("../up.txt", "..\\up.txt")} == {"deny"}
    # OpenCode 2.7 asks about a file of the work folder by its absolute path too: a deny that fits either one wins
    for path in ("/home/u/work/a.py", "C:/Users/u/work/a.py"):
        assert effect(got, "read", path) == "allow" and effect(got, "edit", path) == effect(got, "edit"), path
    for name in (".opencode/plugins/x.js", "opencode.json", "opencode.jsonc", ".git/hooks/x", ".git", ".mcp.json", ".claude/settings.json"):
        assert effect(got, "edit", name) == effect(got, "edit", "sub/" + name) == "deny", name
    assert {effect(got, "edit", r) for r in (".gitignore", ".github/w.yml", "a/x.opencode")} == {effect(got, "edit")}
    order = ("deny", "ask", "allow")
    for own in ("deny", "ask"):  # of the user, for everything or for one thing
        for action in ("*", "edit", "shell", "read"):
            have = [ALLOW, {"action": action, "resource": "secret*", "effect": own}]
            now = [*have, *oc.role_rules(have, duty.writes, duty.shell, alone)]
            for a in ("edit", "shell", "read"):
                assert order.index(effect(now, a, "secret1")) <= order.index(effect(have, a, "secret1"))


def test_a_job_in_a_worktree_under_a_guarded_name_can_edit_its_files() -> None:
    top = "C:\\r\\.claude\\worktrees\\agent-top-x"
    rules = [ALLOW, *oc.role_rules([ALLOW], True, False, True, top)]
    own = top.replace("\\", "/")
    # OpenCode asks with the path in the folder and with the absolute one; the last rule that fits either one wins
    def both(name: str) -> str:
        fits = [r for r in rules if r["action"] in ("*", "edit") and any(fnmatch.fnmatchcase(p, r["resource"]) for p in (name, f"{own}/{name}"))]
        return fits[-1]["effect"]

    assert both("a.py") == both("sub/a.py") == "allow"
    for name in ("opencode.json", ".git", ".claude/settings.json", "sub/.git/hooks/x", "sub/.claude/settings.json"):
        assert both(name) == "deny", name


def test_a_job_runs_once_with_the_role_and_nothing_else(make: Make, tmp_path: Path) -> None:
    argv, more = oc.work(READER, "p/m")
    argv = [*argv[:-1], sys.executable, str(tmp_path / "fake.py")]
    p = subprocess.run(argv, input=b"the brief", env={**os.environ, **more}, capture_output=True, timeout=60)
    args, brief, raw, left = json.loads(p.stdout)
    assert args == ["run", "--standalone", "--agent", "team-reviewer", "--model", "p/m"] and brief == "the brief" and left is None
    agent = json.loads(raw)["agents"]["team-reviewer"]
    assert agent["system"] == "Only look." and agent["mode"] == "primary"
    assert effect(agent["permissions"], "edit") == effect(agent["permissions"], "shell") == "deny"
    assert oc.worked(" ok ", "x\n> team-reviewer · p/m\n", False) == ("ok", "p/m", "no command and no edit tool")
    assert "links lead outside" in oc.worked("ok", "> team-builder · p/m\n", True)[2]
    assert oc.worked("ok", "> build · p/m\n", False)[1:] == ("", "limits not confirmed")


def test_a_conversation_takes_the_role_before_anything_is_sent(make: Make, tmp_path: Path) -> None:
    c = make("--model", "p/m")
    c.duty = BUILDER
    c.send("one")
    pump(c, lambda: c.state == "done")
    calls = [d for d in log(tmp_path)[1:] if d.get("method", "").startswith("session/")]
    assert [d["params"].get("value") for d in calls[-3:]] == ["team-builder", "p/m", None] and calls[-1]["method"] == "session/prompt"
    rules = log(tmp_path)[0]["agents"]["team-builder"]["permissions"]
    assert effect(rules, "edit") == effect(rules, "shell") == "ask" and effect(rules, "subagent") == "deny"
    assert "limits" in c.backend.no_window(c)


@pytest.mark.parametrize("sid", ["", "ses_1"])
def test_nothing_is_sent_to_another_agent(make: Make, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sid: str) -> None:
    monkeypatch.setenv("FAKE_STAYS", "build")
    c = make(sid=sid)
    c.duty = READER
    c.send("one")
    pump(c, lambda: c.state != "running")
    assert c.state == "failed" and "did not take the role" in c.error
    assert "session/prompt" not in [d.get("method") for d in log(tmp_path)]
