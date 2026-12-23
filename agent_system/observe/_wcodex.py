"""Codex for agent-top: one `codex app-server` per conversation, JSON-RPC lines over its pipes.

The user's hooks, plugins and MCP servers stay on. Every approval is answered once, for that one request.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

from agent_system.observe import chat
from agent_system.observe._winlive import Ask, Driver, Duty, Kid, Limit, Live

# never wider than this: no full access, no session grants, no policy amendments
RULES = {"approvalPolicy": "untrusted", "approvalsReviewer": "user", "sandbox": "workspace-write"}
CLIENT = {"clientInfo": {"name": "agent_top", "title": "agent-top", "version": "1"}, "capabilities": {"experimentalApi": True}}
NO_LOGIN = -32600  # the error code when the usage is asked for without an account
PLAN = ["-c", "tools.update_plan={enabled=true}"]  # for this process only: the agent may keep a task list
QUIET = {"userMessage", "agentMessage", "plan", "reasoning", "hookPrompt", "subAgentActivity", "contextCompaction"}
STATUS = {"completed": "ok", "failed": "fail", "declined": "denied"}
FILES = "item/fileChange/requestApproval"
SANDBOX = {False: "read-only", True: "workspace-write"}  # of a role: may it write?
BOOKKEEPING = {"type", "id", "status", "startedAtMs", "completedAtMs", "durationMs", "pluginId", "processId", "scriptPath"}


class Codex(Driver):
    expands = False

    def __init__(self) -> None:
        super().__init__("codex")
        self.planning = False  # this codex takes PLAN
        self.shown = False  # the bar showed it since the usage was last asked for
        self.names: list[str] = []

    def models(self) -> list[str]:
        """What this account may choose from; empty until `probe` has asked."""
        return self.names

    def probe(self) -> None:
        super().probe()
        if sys.platform != "win32" and not self.why:  # a .cmd shim mangles the braces
            try:
                null = subprocess.DEVNULL
                p = subprocess.run(["codex", *PLAN, "features", "list"], stdin=null, stdout=null, stderr=null, timeout=20)
                self.planning = p.returncode == 0
            except (OSError, subprocess.TimeoutExpired):
                pass
        if not self.why:
            try:
                ask, null = chat.resolve(["codex", "debug", "models"]), subprocess.DEVNULL
                said = subprocess.run(ask, stdin=null, stdout=subprocess.PIPE, stderr=null, timeout=30).stdout
                self.names = [str(m["slug"]) for m in json.loads(said)["models"] if m.get("visibility") == "list"]
            except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
                pass

    def launch(self, sid: str) -> list[str]:
        return ["codex", "app-server", *(PLAN if self.planning else [])]

    def interactive(self, sid: str) -> list[str]:
        return ["codex", "resume", sid] if sid else ["codex"]

    def own_window(self, conv: Live, command: str) -> list[str]:
        return [*self.interactive(conv.sid), *(["-s", SANDBOX[conv.duty.writes]] if conv.duty else [])]

    def no_window(self, conv: Live) -> str:
        return "" if conv.sid or not conv.duty else "send the first message here: codex gets its role with it"

    def extra(self, conv: Live) -> list[str]:
        return []  # the model goes into thread/start

    # -- what the user does --

    def begin(self, conv: Live) -> None:
        # req: our open requests; turn: running turn of each thread; desc: (rank, text) of each sub-agent
        conv.mem.update(
            n=0, req={}, turn={}, desc={}, direct={}, info=set(), halt=set(), changes={}, use={}, warned=set(), tid="", pending=None
        )
        conv.mem.update(ready=False, hello=False, opening=True, interrupt=False)
        self._call(conv, "initialize", CLIENT, ("hello",))

    def prompt(self, conv: Live, text: str) -> None:
        m = conv.mem
        m["pending"], m["interrupt"] = text, False
        if m["ready"]:
            self._turn(conv)
        elif not m["opening"]:  # the last attempt to open the thread failed
            self._open(conv)

    def interrupt(self, conv: Live) -> None:
        m = conv.mem
        if m["pending"] is not None:  # not sent yet, so there is nothing to interrupt
            m["pending"] = None
            conv.turn_done()
        elif turn := m["turn"].get(m["tid"]):
            self._call(conv, "turn/interrupt", {"threadId": m["tid"], "turnId": turn}, ("sent", conv))
        else:
            m["interrupt"] = True  # as soon as the turn has an id

    def stop_kid(self, conv: Live, kid: Kid) -> bool:
        turn = conv.mem["turn"].get(kid.key)
        if turn:
            self._call(conv, "turn/interrupt", {"threadId": kid.key, "turnId": turn}, ("sent", kid))
        else:
            conv.mem["halt"].add(kid.key)  # its turn has not been announced yet
        return True

    def tell(self, conv: Live, kid: Kid, text: str) -> str | None:
        if not conv.proc or not conv.mem["direct"].get(kid.key):
            return super().tell(conv, kid, text)
        params: dict[str, Any] = {"threadId": kid.key, "input": [{"type": "text", "text": text}]}
        if turn := conv.mem["turn"].get(kid.key):
            self._call(conv, "turn/steer", {**params, "expectedTurnId": turn}, ("sent", kid))
        else:
            self._call(conv, "turn/start", params, ("turn", kid))
        return ""

    # -- requests of ours --

    @staticmethod
    def _call(conv: Live, method: str, params: dict[str, Any], tag: tuple[Any, ...]) -> None:
        conv.mem["n"] += 1
        conv.mem["req"][conv.mem["n"]] = tag
        conv.write({"id": conv.mem["n"], "method": method, "params": params})

    def _open(self, conv: Live) -> None:
        conv.mem["opening"] = True
        if not conv.mem["hello"]:
            self._call(conv, "initialize", CLIENT, ("hello",))
            return
        params: dict[str, Any] = {"cwd": conv.cwd, **RULES}
        if "--model" in conv.extra[:-1]:
            params["model"] = conv.extra[conv.extra.index("--model") + 1]
        if conv.duty:
            params.update(sandbox=SANDBOX[conv.duty.writes], developerInstructions=conv.duty.text)
        if conv.sid:
            conv.mem["tid"] = conv.sid
            self._call(conv, "thread/resume", {"threadId": conv.sid, "excludeTurns": True, **params}, ("thread",))
        else:
            self._call(conv, "thread/start", params, ("thread",))

    def _turn(self, conv: Live) -> None:
        text, conv.mem["pending"] = conv.mem["pending"], None
        if text is not None:
            params = {"threadId": conv.mem["tid"], "input": [{"type": "text", "text": text}]}
            self._call(conv, "turn/start", params, ("turn", conv))

    def _started(self, conv: Live, tid: str, turn: str) -> None:
        m = conv.mem
        m["turn"][tid] = turn
        if tid == m["tid"] and m["interrupt"]:
            m["interrupt"] = False
            self.interrupt(conv)
        elif tid in m["halt"]:
            m["halt"].discard(tid)
            self.stop_kid(conv, conv.kids[tid])

    def _response(self, conv: Live, d: dict[str, Any]) -> None:
        tag = conv.mem["req"].pop(d["id"], None)
        if not tag:
            return
        what, res, err = tag[0], d.get("result") or {}, d.get("error")
        msg = str(err.get("message") or err) if err else ""
        if what == "hello":
            if msg:
                conv.mem["opening"] = False
                self._fail(conv, msg)
                return
            conv.mem["hello"] = True
            conv.write({"method": "initialized"})
            self._open(conv)
        elif what == "thread":
            conv.mem["opening"] = False
            if msg:
                self._fail(conv, msg)
                return
            conv.sid = conv.mem["tid"] = res["thread"]["id"]
            conv.model = res.get("model") or conv.model
            policy = res.get("approvalPolicy")
            conv.effort, conv.mode = str(res.get("reasoningEffort") or ""), policy if isinstance(policy, str) else ""
            conv.mem["ready"] = True
            self._turn(conv)
        elif what == "turn":
            who = tag[1]
            if msg and who is conv:
                self._fail(conv, msg)
            elif msg:
                who.add(chat.Item("note", msg, status="fail"))
                who.end("failed", msg)
            elif res["turn"].get("status") == "inProgress":  # it may have ended already
                tid = conv.mem["tid"] if who is conv else who.key
                if conv.mem["turn"].get(tid) != res["turn"]["id"]:
                    self._started(conv, tid, res["turn"]["id"])
        elif what == "sent" and msg:
            tag[1].add(chat.Item("note", msg, status="fail"))
        elif what == "read" and not msg:
            self._thread(conv, res.get("thread") or {})
        elif what == "models":
            ids = ", ".join(str(x.get("model") or x.get("id")) for x in res.get("data") or [])
            conv.turn_done(f"{tag[1]}\nChoose a model with /start or: agent-top --model codex=<id>" + (f"  ({ids})" if ids else ""))

    def _fail(self, conv: Live, msg: str) -> None:
        conv.mem["pending"] = None
        conv.turn_done(msg)

    # -- sub-agents --

    def _agent(self, conv: Live, tid: str, parent: str = "", model: str = "", desc: str = "", rank: int = 9) -> chat.Conv:
        """The conversation or sub-agent of a thread. A thread seen for the first time is a new sub-agent."""
        if not tid or tid == conv.mem["tid"]:
            return conv
        new = tid not in conv.kids
        up = self._agent(conv, parent) if parent and parent != tid else None
        kid = conv.kid(tid, up)
        if model:
            kid.model = model
        if desc and rank < conv.mem["desc"].get(tid, (9, ""))[0]:
            conv.mem["desc"][tid] = (rank, desc)
            kid.desc = chat.clean(desc[:200])
        if new:
            self._call(conv, "thread/read", {"threadId": tid}, ("read",))
        return kid

    def _thread(self, conv: Live, t: dict[str, Any]) -> None:
        tid = t.get("id") or ""
        if not tid or tid == conv.mem["tid"]:
            return
        source = t.get("source")
        spawn = ((source.get("subAgent") or {}).get("thread_spawn") or {}) if isinstance(source, dict) else {}
        parent = t.get("parentThreadId") or spawn.get("parent_thread_id") or ""
        kid = self._agent(conv, tid, parent, t.get("model") or "")
        assert isinstance(kid, Kid)
        conv.mem["info"].add(tid)
        path = str(spawn.get("agent_path") or "").rstrip("/").rsplit("/", 1)[-1]
        for rank, desc in ((0, path), (1, t.get("agentNickname") or spawn.get("agent_nickname"))):
            if desc:
                self._agent(conv, tid, desc=str(desc), rank=rank)
        kid.role = t.get("agentRole") or spawn.get("agent_role") or kid.role
        conv.mem["direct"][tid] = bool(t.get("canAcceptDirectInput"))

    # -- messages from the CLI --

    def read(self, conv: Any, d: dict[str, Any]) -> None:
        method = d.get("method")
        if method is None:
            if "id" in d:
                self._response(conv, d)
        elif "id" in d:  # a request of the CLI; its id may be 0
            try:
                self._request(conv, d["id"], method, d.get("params") or {})
            except (ValueError, TypeError, AttributeError, KeyError):
                conv.write({"id": d["id"], "error": {"code": -32603, "message": "agent-top cannot read this request"}})
                conv.add(chat.Item("note", f"refused an unreadable request: {method}", status="fail"))
        else:
            self._notice(conv, method, d.get("params") or {})

    def _notice(self, conv: Live, method: str, p: dict[str, Any]) -> None:
        m = conv.mem
        if method == "serverRequest/resolved":
            conv.drop_ask(str(p["requestId"]))
            return
        if method == "account/rateLimits/updated":
            self._limits(p["rateLimits"])
            return
        if method == "thread/started":
            if m["tid"]:
                self._thread(conv, p["thread"])
            return
        if not m["tid"] or not (method.startswith(("turn/", "item/", "thread/", "hook/")) or method in ("error", "warning")):
            return
        tid = p.get("threadId") or m["tid"]
        if method.startswith(("turn/", "item/")):
            who = self._agent(conv, tid)
        else:
            who = conv if tid == m["tid"] else conv.kids.get(tid) or conv
        if method == "turn/started":
            if isinstance(who, Kid):
                who.wake()
            else:
                conv.wake()
            if m["turn"].get(tid) != p["turn"]["id"]:
                self._started(conv, tid, p["turn"]["id"])
        elif method == "turn/completed":
            self._completed(conv, who, tid, p["turn"])
        elif method in ("item/started", "item/completed"):
            self._item(conv, who, p["item"], method == "item/completed")
        elif method in ("item/agentMessage/delta", "item/plan/delta"):
            self._say(who, p["itemId"], p["delta"])
        elif method == "turn/plan/updated":
            who.todos = {str(i): (str(s["status"]), str(s.get("step") or "")[:200]) for i, s in enumerate(p["plan"])}
        elif method == "item/commandExecution/outputDelta":
            it = _find(who, "tool", p["itemId"])
            if it:
                it.text = (it.text + p["delta"])[: chat.TOOL_CAP]
        elif method == "item/fileChange/patchUpdated":
            m["changes"][p["itemId"]] = p["changes"]
            who.tool(p["itemId"], out=_diff(p["changes"]))
        elif method == "thread/tokenUsage/updated" and p.get("turnId") == m["turn"].get(tid):  # resume replays old ones
            total, last = p["tokenUsage"]["total"], p["tokenUsage"]["last"]
            who.used, who.window = last.get("totalTokens") or 0, p["tokenUsage"].get("modelContextWindow") or 0
            base = m["use"].get(tid, ({k: total[k] - last.get(k, 0) for k in total}, None))[0]
            m["use"][tid] = (base, total)
        elif method == "thread/closed" and isinstance(who, Kid):
            who.end("stopped")
        elif method == "hook/completed" and p["run"].get("status") in ("failed", "blocked", "stopped"):
            run = p["run"]
            said = " ".join(str(e.get("text") or "") for e in run.get("entries") or [])
            who.add(chat.Item("note", f"hook {run.get('eventName')} {run['status']}: {said}"[:2000], status="fail"))
        elif method == "warning" and p["message"] not in m["warned"]:  # every sub-agent repeats them
            m["warned"].add(p["message"])
            who.add(chat.Item("note", str(p["message"])[:2000]))
        elif method == "error" and p.get("willRetry"):
            who.add(chat.Item("note", f"retrying: {p['error'].get('message')}"[:2000]))

    def _limits(self, d: dict[str, Any]) -> None:
        if d.get("limitId") not in (None, "codex"):  # that of one model only
            return
        for w in (d.get("primary"), d.get("secondary")):  # None = nothing new
            name = {300: "5h", 1440: "24h", 10080: "7d"}.get(w.get("windowDurationMins")) if w else None
            if w and name and w.get("resetsAt"):
                self.report(name, Limit(w["usedPercent"], w["resetsAt"]))

    def meter(self) -> tuple[list[str], list[dict[str, Any]]] | None:
        if not self.shown:
            return None
        self.shown = False
        hello = {"id": 1, "method": "initialize", "params": CLIENT}
        return ["codex", "app-server"], [hello, {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"}]

    def metered(self, d: dict[str, Any]) -> bool:
        if d.get("id") != 2 or "method" in d:
            return False
        if "result" in d or (d.get("error") or {}).get("code") == NO_LOGIN:
            self.limits = {}  # it may be another account now
            self._limits((d.get("result") or {}).get("rateLimits") or {})
        return True

    def _completed(self, conv: Live, who: chat.Conv, tid: str, turn: dict[str, Any]) -> None:
        m = conv.mem
        m["turn"].pop(tid, None)
        m["halt"].discard(tid)
        if use := m["use"].pop(tid, None):
            n = {k: use[1][k] - use[0].get(k, 0) for k in use[1]}
            line = f"tokens: {n.get('inputTokens', 0):,} in ({n.get('cachedInputTokens', 0):,} cached)"
            who.add(chat.Item("note", f"{line} · {n.get('outputTokens', 0):,} out"))
        status, error = turn.get("status"), turn.get("error") or {}
        msg = str(error.get("message") or "the turn failed") if status == "failed" else ""
        if isinstance(who, Kid):
            if tid not in m["info"]:
                self._call(conv, "thread/read", {"threadId": tid}, ("read",))
            who.end("stopped" if status == "interrupted" else "failed" if msg else "done", msg)
        elif error.get("codexErrorInfo") == "modelNotFound":
            self._call(conv, "model/list", {}, ("models", msg))
        else:
            if status == "interrupted" and not conv.stop_at:
                conv.add(chat.Item("note", "the turn was interrupted", status="hint"))
            conv.turn_done(msg)

    def _say(self, who: chat.Conv, iid: str, delta: str, final: bool = False) -> None:
        it = _find(who, "text", iid)
        if not it:
            who.add(chat.Item("text", delta[-chat.CONV_CAP :], id=iid))
        else:
            it.text = (delta if final else it.text + delta)[-chat.CONV_CAP :]

    def _item(self, conv: Live, who: chat.Conv, item: dict[str, Any], done: bool) -> None:
        typ, iid = item["type"], item["id"]
        if typ in ("agentMessage", "plan"):
            if done and item.get("text"):
                self._say(who, iid, item["text"], final=True)
        elif typ == "userMessage" and isinstance(who, Kid) and done:
            text = "\n".join(c.get("text", "") for c in item.get("content") or [] if c.get("type") == "text")
            if text and text != next((i.text for i in reversed(who.items) if i.kind == "user"), None):
                who.add(chat.Item("user", text))
        elif typ == "subAgentActivity":
            path = str(item.get("agentPath") or "").rstrip("/").rsplit("/", 1)[-1]
            parent = who.key if isinstance(who, Kid) else conv.mem["tid"]
            self._agent(conv, item["agentThreadId"], parent, item.get("model") or "", path, 0)
        if typ == "collabAgentToolCall":
            spawn = item.get("tool") == "spawnAgent"
            for tid in item.get("receiverThreadIds") or []:
                parent = (item.get("senderThreadId") or "") if spawn else ""
                model, prompt = (item.get("model") or "", item.get("prompt") or "") if spawn else ("", "")
                self._agent(conv, tid, parent, model, chat.clip(prompt, 40), 2)
        if typ in QUIET:
            return
        if typ == "fileChange":
            conv.mem["changes"][iid] = item.get("changes") or []
        name, inp, out = _tool(item)
        conv.owner[iid] = who
        status = STATUS.get(item.get("status") or "", "ok") if done else ""
        who.tool(iid, name, inp=inp, out=out if done else None, status=status)

    # -- approvals --

    def _request(self, conv: Live, rid: Any, method: str, p: dict[str, Any]) -> None:
        def result(res: dict[str, Any]) -> None:
            conv.write({"id": rid, "result": res})

        def decide(allow: bool, text: str) -> None:
            result({"decision": "accept" if allow else "decline"})

        def ask(tool: str, body: str, reply: Any, why: str = "", question: bool = False) -> None:
            conv.ask(Ask(str(rid), who, tool, body, reply, why, question))

        tid = p.get("threadId") or ""
        who = self._agent(conv, tid) if conv.mem["tid"] else conv
        why = str(p.get("reason") or "")
        if method == "item/commandExecution/requestApproval":
            shown = {"threadId", "turnId", "itemId", "startedAtMs", "command", "reason", "environmentId", "commandActions"}
            shown |= {"availableDecisions", "proposedExecpolicyAmendment", "proposedNetworkPolicyAmendments", "approvalId"}
            more = [f"{k}: {_json(v)}" for k, v in p.items() if k not in shown and v is not None]
            ask("command", "\n".join([p.get("command") or "(no command given)", *more]), decide, why)
        elif conv.duty and (method == "item/permissions/requestApproval" or method == FILES and not conv.duty.writes):
            result({"permissions": {}, "scope": "turn"} if method != FILES else {"decision": "decline"})
            what = "to change files" if method == FILES else "for more rights"
            who.add(chat.Item("note", f"declined: codex asked {what}, which its role may not", status="hint"))
        elif method == FILES:
            body = _diff(conv.mem["changes"].get(p["itemId"]) or []) or "(the change itself was not received)"
            if p.get("grantRoot"):
                why = f"{why} (asks for writes under {p['grantRoot']})".strip()
            ask("file change", body, decide, why)
        elif method == "item/permissions/requestApproval":
            asked = {k: v for k, v in p["permissions"].items() if v is not None}

            def grant(allow: bool, text: str) -> None:
                result({"permissions": asked if allow else {}, "scope": "turn"})

            ask("permissions", f"cwd: {p.get('cwd')}\n{_json(asked)}", grant, why)
        elif method == "item/tool/requestUserInput":
            self._question(ask, result, list(p["questions"]), {})
        elif method == "mcpServer/elicitation/request":
            self._elicit(who, ask, result, p)
        else:
            conv.write({"id": rid, "error": {"code": -32601, "message": f"agent-top does not handle {method}"}})
            who.add(chat.Item("note", f"refused a request agent-top does not handle: {method}", status="hint"))

    def _question(self, ask: Any, result: Any, todo: list[dict[str, Any]], answers: dict[str, Any]) -> None:
        if not todo:
            result({"answers": answers})
            return
        q, rest = todo[0], todo[1:]
        options = [str(o.get("label")) for o in q.get("options") or []]
        lines = [str(q.get("question") or "")]
        lines += [f"{i}. {o.get('label')}: {o.get('description')}" for i, o in enumerate(q.get("options") or [], 1)]

        def reply(allow: bool, text: str) -> None:
            if not allow:
                result({"answers": answers})
                return
            picked = text.strip()
            if picked.isdigit() and 0 < int(picked) <= len(options):
                picked = options[int(picked) - 1]
            self._question(ask, result, rest, {**answers, q["id"]: {"answers": [picked]}})

        why = "secret, but shown as you type it" if q.get("isSecret") else ""
        ask(str(q.get("header") or "question"), "\n".join(lines), reply, why, True)

    def _elicit(self, who: chat.Conv, ask: Any, result: Any, p: dict[str, Any]) -> None:
        schema = p.get("requestedSchema") or {}
        hidden = {"threadId", "turnId", "serverName", "mode", "message", "environmentId", "elicitationId"}
        body = "\n".join([str(p.get("message") or ""), *(f"{k}: {_json(v)}" for k, v in p.items() if k not in hidden and v)])
        tool = f"MCP {p.get('serverName')}"

        def reply(allow: bool, text: str) -> None:
            content: dict[str, Any] | None = {} if allow and p.get("mode") != "url" else None
            result({"action": "accept" if allow else "decline", "content": content})

        if p.get("mode") != "url" and (schema.get("properties") or schema.get("required")):
            who.add(chat.Item("note", f"declined {tool}: it wants a form, which agent-top cannot fill in\n{body}", status="hint"))
            reply(False, "")
        else:
            ask(tool, body, reply)


# ---- one job of a role, without a window -----------------------------------------


def windows_sandbox() -> str:
    """`windows.sandbox` as the user's own codex config sets it, else empty. Nothing else is taken from there."""
    home = os.environ.get("CODEX_HOME") or Path.home() / ".codex"
    try:
        value = tomllib.loads((Path(home) / "config.toml").read_text("utf-8-sig"))["windows"]["sandbox"]
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    return value if value in ("elevated", "unelevated") else ""  # it goes through a .cmd shim: known words only


def work(duty: Duty, model: str) -> tuple[list[str], dict[str, str]]:
    """(command, more environment) of one run that takes its prompt from stdin.

    `codex exec` rejects whatever its sandbox does not allow. The user's configuration and rules stay out: an MCP server
    or a rule with "allow" would work outside of the sandbox, and so would the connectors of the ChatGPT account.
    On Windows its choice of sandbox goes along: without one codex may reject every command and only read.
    """
    limits = ["-s", SANDBOX[duty.writes], "--ignore-user-config", "--ignore-rules", "--disable", "apps", "--disable", "plugins"]
    if sys.platform == "win32" and (box := windows_sandbox()):
        limits += ["-c", f"windows.sandbox={box}"]
    return ["codex", "exec", "-m", model, *limits, "--skip-git-repo-check", "--color", "never", "-"], {}


def worked(out: str, err: str, writes: bool) -> tuple[str, str, str]:
    """(answer, the model that codex says it used, its sandbox and session)."""
    head = {k: v.strip() for k, v in re.findall(r"^(model|sandbox|session id): (.+)$", err.partition("\nuser\n")[0], re.M)}
    note = " · ".join(f"{k} {head[k]}" for k in ("sandbox", "session id") if k in head)
    return out.strip(), head.get("model", ""), note


def refused(err: str, writes: bool, whole: bool) -> str:
    """Why a run that ended well did not do its job, else empty. `whole`: nothing of its log was dropped."""
    head, _, log = err.replace("\r\n", "\n").partition("\nuser\n")
    box = re.search(r"^sandbox: (\S+)", head, re.M)
    if box and box[1] != SANDBOX[writes]:
        why = f"its sandbox was {box[1]} although {SANDBOX[writes]} was asked for"
    elif (
        whole
        and re.search(r"^\S+Z ERROR codex_core::tools::router: .*Rejected\(", log, re.M)
        and not re.search(r"^ (succeeded|exited -?\d+) in \d|^patch: completed", log, re.M)  # a rejected one has no time
    ):
        why = "every command it tried was rejected"
    else:
        return ""
    if sys.platform == "win32" and not windows_sandbox():
        why += '. [windows] sandbox is not set to "elevated" or "unelevated" in the codex config, so none was passed on'
    return why


def _find(c: chat.Conv, kind: str, iid: str) -> chat.Item | None:
    return next((i for i in reversed(c.items) if i.kind == kind and i.id == iid), None)


def _json(v: Any) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, indent=1)


def _diff(changes: list[dict[str, Any]]) -> str:
    out = []
    for c in changes:
        kind = c.get("kind") or {}
        move = f" -> {kind['move_path']}" if kind.get("move_path") else ""
        out.append(f"{kind.get('type', 'change')} {c.get('path')}{move}\n{c.get('diff') or ''}")
    return "\n".join(out)


def _tool(item: dict[str, Any]) -> tuple[str, Any, Any]:
    """Name, input and output of a tool item."""
    typ = item["type"]
    if typ == "commandExecution":
        out = item.get("aggregatedOutput")
        if item.get("exitCode"):
            out = f"{out or ''}\nexit code {item['exitCode']}".strip()
        return "shell", {"command": item.get("command"), "cwd": item.get("cwd")}, out
    if typ == "fileChange":
        changes = item.get("changes") or []
        paths = [str(c.get("path")) for c in changes]
        return "edit", {"path": ", ".join(paths)}, _diff(changes)
    if typ == "mcpToolCall":
        res = item.get("result") or {}
        out = (item.get("error") or {}).get("message") or res.get("content") or res.get("structuredContent")
        return f"{item.get('server')}.{item.get('tool')}", item.get("arguments"), out
    if typ == "dynamicToolCall":
        return str(item.get("tool")), item.get("arguments"), item.get("contentItems")
    if typ == "webSearch":
        return "web_search", {"query": item.get("query")}, item.get("results") or item.get("action")
    if typ == "collabAgentToolCall":
        states = item.get("agentsStates") or {}
        said = "\n".join(f"{v.get('status')}: {v.get('message') or ''}" for v in states.values())
        return str(item.get("tool")), {"description": item.get("prompt") or ""}, said
    rest = {k: v for k, v in item.items() if k not in BOOKKEEPING and v is not None}
    return typ, rest, rest
