"""OpenCode for agent-top: one `opencode acp` per conversation, Agent Client Protocol lines over its pipes.

Shell and edit ask; a user rule that denies them still denies. A later rule wins in OpenCode and OPENCODE_CONFIG_CONTENT comes
after the user's own files, so a plain "ask everything" would undo a deny. The process started here therefore reads the
effective rules of every agent from a private `opencode serve` first, then repeats them per agent with allow turned into ask.
Every approval is answered once, for that one request.
"""

from __future__ import annotations

import base64
import difflib
import fnmatch
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_system.observe import chat
from agent_system.observe._winlive import Ask, Driver, Duty, Kid, Live

VAR = "OPENCODE_CONFIG_CONTENT"
SENTINEL = "agent-top-probe"  # a rule no tool has: once an agent lists it, the configuration has been applied to it
ASKED = ("shell", "edit")
ROLE = "AGENT_TOP_ROLE"  # environment of the launcher: the role of this process, as JSON
READS = ("read", "grep", "glob")  # all that a role may do besides ASKED, like the tools of `_wteam.ROLES`
# paths above the work folder; no "/*" or "?:*" here: OpenCode 2.7 also holds a file's absolute path against these rules,
# so such a pattern denies every file of the work folder. What lies outside the project is external_directory's to deny.
ABOVE = ("..", "../*", "..\\*")
# what the next agent or git in that folder runs or obeys. OpenCode compares without case only where the system does
GUARDED = (".opencode", "opencode.json", "opencode.jsonc", ".claude", ".mcp.json", ".codex", ".agents", ".git")
PROBE_SECS = 240
QUIET_SECS = 30.0  # a turn that OpenCode started by itself has no end marker: silence this long ends it
RETRIES, RETRY_SECS = 10, 3.0  # CatalogNotReady
CHILD_UPDATES = "opencode/child-session-updates"
CLIENT = {
    "protocolVersion": 1,
    "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False, "_meta": {CHILD_UPDATES: True}},
    "clientInfo": {"name": "agent-top", "version": "1"},
}
KID_STATES = {"completed": "done", "failed": "failed", "cancelled": "stopped", "interrupted": "stopped"}
BOOT = "import sys; sys.path.insert(0, sys.argv[1]); from agent_system.observe._wopencode import main; sys.exit(main(sys.argv[2:]))"

# ---- the launcher: runs in the conversation's own process, inside its job --------


def ask_rules(rules: list[dict[str, str]]) -> list[dict[str, str]]:
    """Rules to append after `rules`: shell and edit ask where they were allowed, and stay denied where they were denied."""
    out = [{"action": a, "resource": "*", "effect": "ask"} for a in ASKED]
    for r in rules:
        effect = "ask" if r["effect"] == "allow" else r["effect"]
        out += [{"action": a, "resource": r["resource"], "effect": effect} for a in ASKED if fnmatch.fnmatchcase(a, r["action"])]
    return out


def role_rules(rules: list[dict[str, str]], writes: bool, shell: bool, alone: bool, folder: str = "") -> list[dict[str, str]]:
    """Rules to append after `rules` for a role: nothing but what it needs, and of that only what the user's rules let it do.

    `alone`: nobody can answer, so there are no commands at all (OpenCode has no sandbox for them) and an edit is not asked for.
    """
    may = (*READS, *(["edit"] if writes else []), *(["shell"] if shell and not alone else []))
    out = [{"action": "*", "resource": "*", "effect": "deny"}]
    for r in rules:
        effect = "ask" if r["effect"] == "allow" and not alone else r["effect"]
        out += [
            {"action": a, "resource": r["resource"], "effect": effect if a in ASKED else r["effect"]}
            for a in may
            if fnmatch.fnmatchcase(a, r["action"])
        ]
    # in a git repository all of it is "inside" for OpenCode, also what lies above the work folder
    above = [{"action": a, "resource": r, "effect": "deny"} for a in ("read", "edit") for r in ABOVE]
    # a work folder that lies under such a name (a job's .claude/worktrees) would be denied whole by its absolute path:
    # there the ones below it are named from the folder on
    own = folder.replace("\\", "/").rstrip("/")
    below = f"{own}/*" if any(f"/{n}/" in f"{own}/" for n in GUARDED) else "*"
    names = [r for n in GUARDED for r in (n, f"{n}/*", f"{below}/{n}", f"{below}/{n}/*")]
    if below != "*":
        names += [f"{own}/{r}" for n in GUARDED for r in (n, f"{n}/*")]
    settings = [{"action": "edit", "resource": r, "effect": "deny"} for r in names]
    return [*out, *above, *settings, {"action": "external_directory", "resource": "*", "effect": "deny"}]


def _config(env: dict[str, str]) -> dict[str, Any]:
    """The user's own OPENCODE_CONFIG_CONTENT, which ours is merged into."""
    raw = env.get(VAR, "").strip()
    d = json.loads(raw) if raw else {}
    if not isinstance(d, dict):
        raise ValueError(f"{VAR} is not a JSON object")
    return d


def effective_rules(command: list[str], env: dict[str, str]) -> dict[str, list[dict[str, str]]]:
    """Agent id -> its permission rules, asked from a private server that dies with this call."""
    mine = _config(env)
    mine["permissions"] = [*(mine.get("permissions") or []), {"action": SENTINEL, "resource": "*", "effect": "ask"}]
    password = secrets.token_urlsafe(24)
    p = subprocess.Popen(
        [*command, "serve", "--stdio", "--port", "0"],
        env={**env, VAR: json.dumps(mine), "OPENCODE_PASSWORD": password},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    timer = threading.Timer(PROBE_SECS, p.kill)  # also ends a readline that would wait for ever
    timer.daemon = True
    timer.start()
    try:
        assert p.stdout
        url = json.loads(p.stdout.readline())["url"]
        if urllib.parse.urlsplit(url).hostname != "127.0.0.1":
            raise ValueError("the server is not local")
        query = urllib.parse.urlencode({"location[directory]": os.getcwd()})
        auth = "Basic " + base64.b64encode(f"opencode:{password}".encode()).decode()
        request = urllib.request.Request(f"{url}/api/agent?{query}", headers={"Authorization": auth})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        end = time.monotonic() + PROBE_SECS
        while time.monotonic() < end and p.poll() is None:
            with opener.open(request, timeout=PROBE_SECS) as r:
                agents = json.load(r)["data"]
            if agents and all(any(x["action"] == SENTINEL for x in a["permissions"]) for a in agents):
                return {a["id"]: a["permissions"] for a in agents}
            time.sleep(1)
        raise TimeoutError("the server did not load its configuration")
    finally:
        timer.cancel()
        p.kill()
        p.wait()


def main(command: list[str]) -> int:
    """`opencode acp` on this process's own pipes, with the ask rules in its environment; or one job of a role (`work`)."""
    env = dict(os.environ)
    run = ["acp"]
    try:
        role = json.loads(env.pop(ROLE, "") or "{}")
        if role:
            mine = _config(env)
            about = {"description": role["kind"], "mode": "primary", "system": role["text"], "permissions": []}
            mine["agents"] = {**(mine.get("agents") or {}), agent_name(role["kind"]): about}
            env[VAR] = json.dumps(mine)
        rules = effective_rules(command, env)
        mine = _config(env)
        agents = mine.setdefault("agents", {})
        for name, have in rules.items():
            agent = agents.setdefault(name, {})
            agent["permissions"] = [*(agent.get("permissions") or []), *ask_rules(have)]
        if role:
            alone, name = bool(role.get("model")), agent_name(role["kind"])
            agents[name]["permissions"] = role_rules(rules[name], role["writes"], role["shell"], alone, os.getcwd())
            if alone:
                run = ["run", "--standalone", "--agent", name, "--model", role["model"]]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        # without the rules, nothing is started: shell and edit would run unasked, or a deny would be lost
        print(f"agent-top cannot read OpenCode's permission rules: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    return subprocess.run([*command, *run], env={**env, VAR: json.dumps(mine)}).returncode


def agent_name(kind: str) -> str:
    return f"team-{kind}"  # not the name of an agent that the user has


def launcher() -> list[str]:
    return [sys.executable, "-I", "-c", BOOT, str(Path(__file__).resolve().parents[2]), executable()]


def work(duty: Duty, model: str) -> tuple[list[str], dict[str, str]]:
    """(command, more environment) of one run that takes its prompt from stdin; `opencode run` rejects what would be asked."""
    return launcher(), {ROLE: json.dumps({**duty._asdict(), "model": model})}


def worked(out: str, err: str, writes: bool) -> tuple[str, str, str]:
    """(answer, the model that opencode says it used, its limits)."""
    used = re.findall(r"^> team-[\w-]+ · (\S+)\s*$", err, re.M)
    did = "no command tool, edits by rules (links lead outside)" if writes else "no command and no edit tool"
    return out.strip(), used[-1] if used else "", did if used else "limits not confirmed"


def executable() -> str:
    """The real opencode.exe behind the npm shim, else the shim."""
    found = shutil.which("opencode") or "opencode"
    real = Path(found).parent / "node_modules" / "@opencode" / "cli" / "bin" / "opencode.exe"
    return str(real) if found.lower().endswith((".cmd", ".bat")) and real.is_file() else found


# ---- the driver ----------------------------------------------------------------


class OpenCode(Driver):
    expands = False

    def __init__(self) -> None:
        super().__init__("opencode")
        self.names: list[str] = []

    def models(self) -> list[str]:
        """What is set up here, as provider/model; empty until `probe` has asked."""
        return self.names

    def probe(self) -> None:
        super().probe()
        if not self.why:
            try:
                null = subprocess.DEVNULL
                p = subprocess.run([executable(), "models", "--standalone"], stdin=null, stdout=subprocess.PIPE, stderr=null, timeout=60)
                self.names = [n for n in p.stdout.decode("utf-8", "replace").split() if "/" in n]
            except (OSError, subprocess.TimeoutExpired):
                pass

    def launch(self, sid: str) -> list[str]:
        return launcher()

    def env(self, conv: Live) -> dict[str, str]:
        return {**super().env(conv), **({ROLE: json.dumps(conv.duty._asdict())} if conv.duty else {})}

    def no_window(self, conv: Live) -> str:
        return "opencode cannot open a role in its own screen: the limits of the role would be lost there" if conv.duty else ""

    def interactive(self, sid: str) -> list[str]:
        return ["opencode", "--standalone", *(["--session", sid] if sid else [])]

    def extra(self, conv: Live) -> list[str]:
        return []  # the model goes through session/set_config_option

    # -- what the user does --

    def begin(self, conv: Live) -> None:
        # req: our open requests; turn: id of the running prompt; spawn: subagent call id -> its input
        conv.mem.update(n=0, req={}, turn=None, pending=None, ready=False, opening=True, replay=False, tries=0)
        conv.mem.update(spawn={}, rejected=False, ticking=False, last=0.0)
        conv.add(chat.Item("note", "starting opencode: reading its permission rules, this can take a few minutes", status=""))
        self._call(conv, "initialize", CLIENT, "hello")

    def prompt(self, conv: Live, text: str) -> None:
        m = conv.mem
        m["pending"] = text
        if m["ready"]:
            self._turn(conv)
        elif not m["opening"]:  # the last attempt to open the session failed
            m["opening"], m["tries"] = True, 0
            self._open(conv)

    def interrupt(self, conv: Live) -> None:
        if conv.mem["pending"] is not None:  # not sent yet
            conv.mem["pending"] = None
            conv.turn_done()
            return
        self._cancel(conv, conv.sid)
        if conv.mem["turn"] is None:  # a turn of its own: nothing will answer the cancel
            conv.turn_done()

    def stop_kid(self, conv: Live, kid: Kid) -> bool:
        return False  # session/cancel on a child session does not reach it

    @staticmethod
    def _cancel(conv: Live, sid: str) -> None:
        conv.write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})

    # -- requests of ours --

    @staticmethod
    def _call(conv: Live, method: str, params: dict[str, Any], tag: str) -> int:
        conv.mem["n"] += 1
        n: int = conv.mem["n"]
        conv.mem["req"][n] = tag
        conv.write({"jsonrpc": "2.0", "id": n, "method": method, "params": params})
        return n

    def _open(self, conv: Live) -> None:
        params: dict[str, Any] = {"cwd": conv.cwd, "mcpServers": []}
        if conv.sid:
            tag = "load" if conv.mem["replay"] else "resume"
            self._call(conv, f"session/{tag}", {"sessionId": conv.sid, **params}, tag)
        else:
            self._call(conv, "session/new", params, "new")

    def _choose(self, conv: Live) -> None:
        if "--model" in conv.extra[:-1]:
            model = conv.extra[conv.extra.index("--model") + 1]
            self._call(conv, "session/set_config_option", {"sessionId": conv.sid, "configId": "model", "value": model}, "model")
        else:
            self._ready(conv)

    def _ready(self, conv: Live) -> None:
        conv.mem.update(ready=True, opening=False)
        self._turn(conv)

    def _turn(self, conv: Live) -> None:
        text, conv.mem["pending"] = conv.mem["pending"], None
        if text is not None:
            conv.mem["rejected"] = False
            params = {"sessionId": conv.sid, "prompt": [{"type": "text", "text": text}]}
            conv.mem["turn"] = self._call(conv, "session/prompt", params, "prompt")

    def _fail(self, conv: Live, msg: str) -> None:
        conv.mem.update(pending=None, opening=False)
        conv.turn_done(msg)

    @staticmethod
    def _later(conv: Live, secs: float, d: dict[str, Any]) -> None:
        """Write `d` after a pause, unless that process is gone by then."""
        mem = conv.mem
        timer = threading.Timer(secs, lambda: conv.write(d) if conv.mem is mem else None)
        timer.daemon = True
        timer.start()

    def _tick(self, conv: Live) -> None:
        """A request nobody implements: its answer brings the clock back to the thread that reads."""
        conv.mem["ticking"] = True
        self._later(conv, QUIET_SECS / 3, {"jsonrpc": "2.0", "id": "tick", "method": "agent_top/tick", "params": {}})

    def _response(self, conv: Live, d: dict[str, Any]) -> None:
        m = conv.mem
        if d["id"] == "tick":
            m["ticking"] = False
            if m["turn"] is None and conv.state == "running":
                busy = conv.asks or any(i.kind == "tool" and i.status == "run" for i in conv.items)
                if busy or time.monotonic() - m["last"] < QUIET_SECS:
                    self._tick(conv)
                else:
                    conv.turn_done()
            return
        tag = m["req"].pop(d["id"], None)
        if not tag:
            return
        res, err = d.get("result") or {}, d.get("error") or {}
        msg = _refused(str(err.get("message") or err)) if err else ""
        if tag == "hello":
            if msg:
                self._fail(conv, msg)
            else:
                self._open(conv)
        elif tag in ("new", "resume", "load"):
            if (err.get("data") or {}).get("errorName") == "CatalogNotReady" and m["tries"] < RETRIES:
                m["tries"] += 1
                m["n"] += 1
                m["req"][m["n"]] = tag
                params = {"cwd": conv.cwd, "mcpServers": [], **({"sessionId": conv.sid} if conv.sid else {})}
                self._later(conv, RETRY_SECS, {"jsonrpc": "2.0", "id": m["n"], "method": f"session/{tag}", "params": params})
            elif msg and tag == "resume":
                m["replay"] = True  # `load` sends the whole history again, which is already on screen
                self._open(conv)
            elif msg:
                m["replay"] = False
                self._fail(conv, msg)
            else:
                m["replay"] = False
                conv.sid = res.get("sessionId") or conv.sid
                self._options(conv, res)
                if conv.duty:
                    params = {"sessionId": conv.sid, "configId": "mode", "value": agent_name(conv.duty.kind)}
                    self._call(conv, "session/set_config_option", params, "role")
                else:
                    self._choose(conv)
        elif tag == "role":
            now = [o.get("currentValue") for o in res.get("configOptions") or [] if o.get("id") == "mode"]
            if conv.duty and now == [agent_name(conv.duty.kind)]:
                self._choose(conv)
            else:  # without it, another agent with other limits would do the work
                self._fail(conv, f"opencode did not take the role: {msg or 'it stays with another agent'}")
        elif tag == "model":
            if msg:
                self._fail(conv, msg)
            else:
                self._options(conv, res)
                self._ready(conv)
        elif tag == "prompt":
            m["turn"] = None
            self._ended(conv, res, msg)

    def _ended(self, conv: Live, res: dict[str, Any], msg: str) -> None:
        if use := res.get("usage"):
            line = f"tokens: {use.get('inputTokens', 0):,} in ({use.get('cachedReadTokens', 0):,} cached)"
            conv.add(chat.Item("note", f"{line} · {use.get('outputTokens', 0):,} out"))
        reason = res.get("stopReason")
        if reason == "cancelled" and not conv.stop_at:
            why = "you denied a step, which ends the turn" if conv.mem["rejected"] else "the turn was cancelled"
            conv.add(chat.Item("note", why, status="hint"))
        elif reason not in (None, "end_turn", "cancelled"):
            conv.add(chat.Item("note", f"the turn ended: {reason}", status="hint"))
        conv.turn_done(msg)

    @staticmethod
    def _options(conv: Live, res: dict[str, Any]) -> None:
        for o in res.get("configOptions") or []:
            if o.get("id") == "model":
                conv.model = str(o.get("currentValue") or conv.model)
            elif o.get("id") == "mode":
                conv.mode = str(o.get("currentValue") or "")

    # -- messages from the CLI --

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        method, p = d.get("method"), d.get("params") or {}
        if method is None:
            if "id" in d:
                self._response(conv, d)
        elif "id" in d:  # a request of the CLI; its id may be 0
            if method == "session/request_permission":
                try:
                    self._request(conv, d["id"], p)
                    return
                except (ValueError, TypeError, AttributeError, KeyError):
                    conv.add(chat.Item("note", "refused an unreadable permission request", status="fail"))
            conv.write({"jsonrpc": "2.0", "id": d["id"], "error": {"code": -32601, "message": f"agent-top cannot answer {method}"}})
        elif method == "session/update" and not conv.mem["replay"]:
            # the command list may come before the answer that names the session
            if p.get("sessionId") == conv.sid or p["update"].get("sessionUpdate") == "available_commands_update":
                self._update(conv, conv, p["update"])
        elif method == "opencode/session/child_update" and not conv.mem["replay"] and p.get("rootSessionId") == conv.sid:
            self._child(conv, p)

    def _child(self, conv: Live, p: dict[str, Any]) -> None:
        kid = self._kid(conv, p["childSessionId"], p.get("parentSessionId") or "", p.get("title") or "")
        if p.get("type") == "status":
            status = str(p.get("status"))
            if status in KID_STATES:
                kid.end(KID_STATES[status])
            else:
                kid.wake()
        elif p.get("type") == "update":
            self._update(conv, kid, p["update"])

    def _kid(self, conv: Live, key: str, parent: str, title: str) -> Kid:
        """The child session. Until the parent's tool call names it, the call is found by its description = the child's title."""
        if key in conv.kids:
            return conv.kids[key]
        spawned: dict[str, dict[str, Any]] = conv.mem["spawn"]
        call = next((c for c in spawned.values() if not c.get("kid") and c.get("description") == title), {})
        kid = conv.kid(key, conv.kids.get(parent), str(call.get("agent") or ""), chat.clean(title[:200]))
        if call:
            call["kid"] = key
            if call.get("prompt"):
                kid.add(chat.Item("user", str(call["prompt"])))
        return kid

    def _update(self, conv: Live, who: chat.Conv, u: dict[str, Any]) -> None:
        kind = u.get("sessionUpdate")
        if who is conv and kind in ("agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update"):
            conv.mem["last"] = time.monotonic()
            if conv.mem["turn"] is None and not conv.mem["opening"] and not conv.leaving:
                conv.wake()  # the CLI goes on by itself, e.g. a background sub-agent has finished
                if not conv.mem["ticking"]:
                    self._tick(conv)
        if kind == "agent_message_chunk":
            self._say(who, str(u.get("messageId")), u["content"].get("text") or "")
        elif kind in ("tool_call", "tool_call_update"):
            self._tool(conv, who, u)
        elif kind == "plan":
            who.todos = {str(i): (str(e["status"]), str(e.get("content") or "")[:200]) for i, e in enumerate(u["entries"])}
        elif kind == "usage_update" and who is conv:
            conv.used, conv.window = u.get("used") or 0, u.get("size") or 0
            amount = (u.get("cost") or {}).get("amount")
            conv.cost = amount if isinstance(amount, (int, float)) else conv.cost
        elif kind == "available_commands_update":
            conv.commands = {c["name"]: str(c.get("description") or "") for c in u.get("availableCommands") or []}
        elif kind == "config_option_update":
            self._options(conv, u)

    @staticmethod
    def _say(who: chat.Conv, mid: str, text: str) -> None:
        it = next((i for i in reversed(who.items) if i.kind == "text" and i.id == mid), None)
        if it:
            it.text = (it.text + text)[-chat.CONV_CAP :]
        elif text:
            who.add(chat.Item("text", text[-chat.CONV_CAP :], id=mid))

    def _tool(self, conv: Live, who: chat.Conv, u: dict[str, Any]) -> None:
        tid, raw, meta = u["toolCallId"], u.get("rawInput") or {}, u.get("rawOutput") or {}
        conv.owner[tid] = who
        if u.get("name") == "subagent" or tid in conv.mem["spawn"]:
            call = conv.mem["spawn"].setdefault(tid, {})
            call.update(raw)
            if key := (meta.get("metadata") or {}).get("sessionID"):  # the exact join
                call["kid"] = key
                kid = self._kid(conv, key, who.key if isinstance(who, Kid) else "", str(call.get("description") or ""))
                kid.role = str(call.get("agent") or kid.role)
                kid.desc = chat.clean(str(call.get("description") or kid.desc)[:200])
                if call.get("prompt") and not any(i.kind == "user" for i in kid.items):
                    kid.items.insert(0, chat.Item("user", str(call["prompt"])))
        status, out = u.get("status"), _content(u.get("content") or [])
        error = str(meta.get("error") or "")
        shown = {"completed": "ok", "failed": "denied" if "declined" in error or "ermission" in error else "fail"}.get(str(status), "")
        who.tool(tid, str(u.get("name") or ""), inp=raw, out=out or error or None if shown else None, status=shown)

    # -- approvals --

    def _request(self, conv: Live, rid: Any, p: dict[str, Any]) -> None:
        call = p["toolCall"]
        options = {o["kind"]: o["optionId"] for o in p["options"]}
        child = (call.get("_meta") or {}).get("opencode/child-session")
        who: chat.Conv = self._kid(conv, child["id"], child.get("parentID") or "", child.get("title") or "") if child else conv
        body = json.dumps(call.get("rawInput") or {}, ensure_ascii=False, indent=1)
        if diff := _content([c for c in call.get("content") or [] if c.get("type") == "diff"]):
            body = f"{body}\n\n{diff}"

        def reply(allow: bool, text: str) -> None:
            option = options.get("allow_once" if allow else "reject_once")  # never an "always"
            if not allow and who is conv:
                conv.mem["rejected"] = True
            outcome = {"outcome": "selected", "optionId": option} if option else {"outcome": "cancelled"}
            conv.write({"jsonrpc": "2.0", "id": rid, "result": {"outcome": outcome}})

        conv.ask(Ask(str(rid), who, str(call.get("name") or call.get("kind") or "tool"), body, reply))


def _refused(msg: str) -> str:
    """An error that is about the provider's key says what to do about it."""
    if not re.search(r"\b401\b|authenticat|unauthorized", msg, re.I):
        return msg
    first = msg.strip().split("\n")[0][:120]
    return f"401, the key of this model is refused ({first}): pick another model with /start or renew the key"


def _content(blocks: Sequence[dict[str, Any]]) -> str:
    out = []
    for b in blocks:
        if b.get("type") == "diff":
            old, new = str(b.get("oldText") or "").splitlines(), str(b.get("newText") or "").splitlines()
            out.append("\n".join(difflib.unified_diff(old, new, str(b.get("path")), str(b.get("path")), lineterm="")))
        else:
            c = b.get("content") or {}
            out.append(str(c.get("text") or f"[{c.get('type')}]"))
    return "\n".join(out)
