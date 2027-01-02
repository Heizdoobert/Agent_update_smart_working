"""The claude driver of `_winlive`: one `claude -p` process per conversation, speaking stream-json both ways.

Permission requests arrive on stdout as `control_request` and are answered on stdin, each only after a key press.
`permission_suggestions` are never sent back: they would persist rules.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import re
import secrets
import time
import uuid
from typing import Any

from agent_system.observe import _winlive, _wmap, _wrole, _wsupers, _wteam, _wusage, chat

_ENDED = {"completed": "done", "failed": "failed", "killed": "stopped", "stopped": "stopped"}  # task status -> kid state
_BAD = (KeyError, TypeError, ValueError, AttributeError, IndexError)
_WINDOWS = {"5h": "five_hour", "7d": "seven_day"}
_KINDS = {"local_bash": "shell", "local_agent": "agent"}
_KEPT = 30  # finished background tasks
_OUT = 1 << 16  # characters of the output of one
_LOCAL = re.compile(r"\s*<local-command-(stdout|stderr)>(.*)</local-command-\1>", re.S)
_SLASH = re.compile(r"/([\w:.-]+)(?:\s+(.*))?\Z", re.S)  # "/usr/bin is broken" is no command
TOOL = "mcp__agent-top-team__"  # of `_wteamrun`, and then the role
_USED = re.compile(r"\[[^\]\n·]+ · (\S+) · ")  # the first line of its answers
_HIDDEN = ("workflow-launch-exec", "agents")  # and names that start with "__"
_EFFORTS = _wteam.EFFORTS
_MAPPED = {  # the CLI refuses these as text ("isn't available in this environment"): each has a control request
    "plan": "[off] plan mode",
    "effort": "|".join((*_EFFORTS, "default")),
    "model": "[NAME] switch the model",
    "btw": "QUESTION ask on the side",
    "diff": "changes in the workspace",
    "rename": "TITLE rename the session",
    "help": "what works here",
}
_OPENS = {  # only claude's own window has these
    "add-dir": "work in one more folder",
    "agents": "manage agent definitions",
    "branch": "go on in a copy of the session",
    "config": "settings",
    "copy": "copy the last answer",
    "doctor": "check the installation",
    "export": "save the conversation",
    "feedback": "report a problem",
    "hooks": "configured hooks",
    "ide": "connect an editor",
    "install-github-app": "set up GitHub Actions",
    "keybindings": "edit the keys",
    "login": "sign in",
    "logout": "sign out",
    "mcp": "MCP servers",
    "memory": "edit CLAUDE.md",
    "permissions": "allow and deny rules",
    "plugin": "plugins",
    "privacy-settings": "privacy",
    "remote-control": "go on from another device",
    "resume": "pick another session",
    "rewind": "go back to an earlier point",
    "sandbox": "sandbox settings",
    "skills": "list the skills",
    "status": "version, account and connection",
    "statusline": "set up the status line",
    "tasks": "background tasks",
    "terminal-setup": "keys of this terminal",
    "theme": "colours",
    "upgrade": "change the plan",
}
_HELP = "Type /name to run a command or skill. Also: " + ", ".join(f"/{n} {h}" for n, h in _MAPPED.items() if n != "help") + "."
_HELP += " These open claude itself, " + _winlive.WHERE + ": " + ", ".join(f"/{n}" for n in _OPENS) + "."


def work(duty: _winlive.Duty, model: str) -> tuple[list[str], dict[str, str]]:
    """(command, more environment) of one run that takes its prompt from stdin: here for Dr. Eggbot, who only reads."""
    argv = ["claude", "-p", "--model", model, "--output-format", "json", "--no-session-persistence", "--safe-mode"]
    argv += ["--max-budget-usd", "0.50", "--tools", "Read,Grep,Glob", "--system-prompt", f"You are {duty.kind}, one role of a team."]
    keep = ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_GLOB_NO_IGNORE")  # who is logged in, what Glob leaves out
    env = chat.child_env()
    return argv, {k: env[k] for k in keep if k in env}


def worked(out: str, err: str, writes: bool) -> tuple[str, str, str]:
    """(answer, the model that did it, what it cost)."""
    try:
        d = json.loads(out)
        if isinstance(d, list):  # with `verbose` in the settings of the user: all messages, the result among them
            d = next((m for m in reversed(d) if m.get("type") == "result"), {})
        cost = d.get("total_cost_usd")
        model = max(d.get("modelUsage") or {"": {}}, key=lambda m: (d.get("modelUsage") or {}).get(m, {}).get("costUSD", 0))
        return str(d.get("result") or d.get("subtype") or "").strip(), model, f"${cost:.4f}" if cost is not None else "cost unknown"
    except _BAD:
        return "", "", "no result"


class Claude(_winlive.Driver):
    efforts = _EFFORTS  # of /effort; its presence also says that /model is a command here
    opens = _OPENS
    own = _MAPPED

    def __init__(self) -> None:
        super().__init__("claude")
        self._seen: tuple[int, int] | None = None  # its settings file, as last read
        self._account: Any = ""  # who is logged in; None = nobody, "" = not looked yet

    def launch(self, sid: str) -> list[str]:
        argv = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
        argv += ["--include-partial-messages", "--forward-subagent-text", "--replay-user-messages", "--permission-prompt-tool", "stdio"]
        return [*argv, *(["--resume", sid] if sid else [])]

    def env(self, conv: _winlive.Live) -> dict[str, str]:
        """Newer models get no task list tools without this, and then nothing tells how far they are."""
        return {"CLAUDE_CODE_ENABLE_TODO_TOOLS": "1", **super().env(conv), _wteam.HUB: "1"}

    def extra(self, conv: _winlive.Live) -> list[str]:
        """With Dr. Eggbot before every sub-agent, as the team stands now. A team has him already, a role has no sub-agents.

        And with the folder notes of `_wmap`. A Supervisor gets neither.
        """
        if conv.supervisor:  # it has no hooks: asked at each start, as the settings may have changed
            return chat.direct(conv.extra, conv.cwd)
        if conv.team or conv.duty:
            return _wmap.with_hook(conv.extra)
        conv.egg = _wteam.egg(_wteam.read()[0])
        return _wmap.with_hook([*conv.extra, "--include-hook-events", "--settings", json.dumps(_wteam.egg_hook("hub"))])

    def no_window(self, conv: _winlive.Live) -> str:
        return "the Supervisor has no tools, and claude's own window would give it all: talk to it here" if conv.supervisor else ""

    def interactive(self, sid: str) -> list[str]:
        return ["claude", "--resume", sid]

    def own_window(self, conv: _winlive.Live, command: str) -> list[str]:
        if conv.sid:
            argv = self.interactive(conv.sid)
        else:
            conv.sid = str(uuid.uuid4())
            argv = ["claude", "--session-id", conv.sid]
            for flag in () if conv.duty else ("--model", "--effort"):
                if flag in conv.extra:
                    argv += conv.extra[(at := conv.extra.index(flag)) : at + 2]
        if conv.duty:
            argv += conv.extra  # its role, and with it its tools
        else:
            argv += _wteam.sleepers(conv.sid)
            argv += ["--settings", json.dumps(_wteam.egg_hook("hub"))]
        return [*(argv if conv.supervisor else _wmap.with_hook(argv)), *([f"/{command}"] if command in _OPENS else [])]

    def reread(self, conv: _winlive.Live) -> bool:
        from agent_system.observe import _wtrans

        path = _wtrans.find(conv.sid)
        if not path:
            return False
        t = _wtrans.Transcript(path)
        t.poll()
        _wtrans.hand_over(t, conv)
        return bool(t.items)

    def refuse(self, conv: _winlive.Live) -> str:
        if not conv.sid:
            return ""
        from agent_system.observe import _wtrans

        return _wtrans.live_elsewhere(conv.sid, (os.getpid(),))

    # -- to the CLI --

    def begin(self, conv: _winlive.Live) -> None:
        conv.mem["asked"] = self._request(conv, {"subtype": "initialize"})
        conv.tasks = conv.tasks or {}

    def prompt(self, conv: _winlive.Live, text: str) -> None:
        if text.lstrip().startswith("/"):
            text = text.lstrip()
            named = _SLASH.match(text)
            if named and named[1] not in _MAPPED and "known" not in conv.mem and "asked" in conv.mem:
                conv.mem["held"] = text  # what is a command is not known yet, and an unknown one would cost a turn
                return
            if (m := _SLASH.match(text)) and self._command(conv, m.group(1), (m.group(2) or "").strip()):
                return
        conv.mem["user"] = uid = self._say(conv, text)  # until the CLI echoes it: then a turn has taken it
        conv.mem.setdefault("sent", {})[uid] = text

    def steer(self, conv: _winlive.Live, text: str) -> str:
        """The CLI takes it when the running tool ends; if only text is still written, it starts a turn for it afterwards."""
        if text.lstrip().startswith("/") or "cmd" in conv.mem or "held" in conv.mem:  # a command, or no turn of the CLI runs
            return ""
        return self._say(conv, text)

    def _taken(self, conv: _winlive.Live, uids: list[Any], what: str = "taken") -> None:
        """The CLI is done with these: a turn has them, or (`what` "refused") a hook refused them."""
        for uid in uids:
            if conv.unread.pop(str(uid), None) is not None:
                conv.mem.pop("between", None)
            if (text := conv.mem.get("sent", {}).pop(str(uid), None)) is not None:
                conv.fate(text, what)

    def _say(self, conv: _winlive.Live, text: str) -> str:
        uid, msg = str(uuid.uuid4()), {"role": "user", "content": text}
        conv.write({"type": "user", "uuid": uid, "message": msg, "parent_tool_use_id": None, "session_id": ""})
        return uid

    def _command(self, conv: _winlive.Live, name: str, arg: str) -> bool:
        """A command that does not go to the CLI as text. False = send it."""
        if name in ("effort", "model") and arg.lower() == "default":
            arg = "default"  # the CLI takes it in any case
        if name == "help":
            self._local(conv, _HELP)
        elif name == "plan":
            self._ask_cli(conv, name, {"subtype": "set_permission_mode", "mode": "default" if arg == "off" else "plan"}, arg)
        elif name in ("effort", "model", "btw", "rename") and (not arg or name == "effort" and arg not in (*_EFFORTS, "default")):
            self._local(conv, f"usage: /{name} {_MAPPED[name]}")
        elif name == "effort":
            level = None if arg == "default" else arg  # None resets it, also over an --effort of the start
            self._ask_cli(conv, name, {"subtype": "apply_flag_settings", "settings": {"effortLevel": level}}, arg)
        elif name == "model":
            self._ask_cli(conv, name, {"subtype": "set_model", "model": arg}, arg)
        elif name == "btw":
            self._ask_cli(conv, name, {"subtype": "side_question", "question": arg}, arg)
        elif name == "diff":
            self._ask_cli(conv, name, {"subtype": "get_workspace_diff"}, arg)
        elif name == "rename":
            self._ask_cli(conv, name, {"subtype": "rename_session", "title": arg}, arg)
        elif "known" in conv.mem and name not in conv.mem["known"]:  # it would go to the model and cost a turn
            self._local(conv, f"unknown command /{name}: nothing was sent. /help lists what works here.")
        else:
            return False
        return True

    def _local(self, conv: _winlive.Live, note: str, failed: bool = False) -> None:
        """The answer to a command that costs no turn."""
        if failed or note.startswith("usage:"):
            conv.mem["refused"] = note  # for the status line
        conv.add(chat.Item("note", note, status="fail" if failed else "hint"))
        conv.turn_done()

    def _ask_cli(self, conv: _winlive.Live, name: str, request: dict[str, Any], arg: str) -> None:
        conv.mem["cmd"] = (self._request(conv, request), name, arg)

    def _answered(self, conv: _winlive.Live, name: str, arg: str, r: dict[str, Any]) -> None:
        if r.get("subtype") != "success":
            self._local(conv, f"/{name}: {r.get('error')}", failed=True)
            return
        got = r.get("response") or {}
        if name == "plan":
            rest = "" if arg in ("", "off") else arg
            if rest:  # "/plan do this": plan mode, then the request
                conv.waiting.insert(0, (rest, rest))
            self._local(conv, f"permission mode: {got.get('mode')}")
        elif name == "model":
            conv.model = got.get("model") or arg  # the effort stays: set_model does not reset it
            self._keep(conv, model="" if arg == "default" else arg)
            self._local(conv, f"model: {conv.model}")
        elif name == "btw":
            conv.add(chat.Item("text", str(got.get("response") or "no answer")))
            conv.turn_done()
        elif name == "diff":
            diff = got.get("diff")
            if diff:
                conv.add(chat.Item("text", f"```\n{_diff(diff)}\n```"))
                conv.turn_done()
            else:
                self._local(conv, f"no diff: {got.get('noDiffReason') or 'no changes'}")
        else:
            if name == "effort":
                conv.effort = "" if arg == "default" else arg
                self._keep(conv, effort=conv.effort)
            self._local(conv, f"{'effort' if name == 'effort' else 'session renamed'}: {arg}")

    def choose(self, conv: _winlive.Live, name: str, value: str) -> None:
        """Model or effort of a Supervisor that has had no turn, "" = default: its start gets it."""
        if name == "effort":
            conv.effort = value
        self._keep(conv, **{name: value})

    def _keep(self, conv: _winlive.Live, **change: str) -> None:
        """What the CLI took for the Supervisor holds for the next start of this window, and for new windows."""
        if conv.supervisor:
            said = dict(zip(conv.extra, conv.extra[1:]))
            choice = {k: said.get(f"--{k}", "") for k in ("model", "effort")} | change
            at = next((i for i, x in enumerate(conv.extra) if x in ("--model", "--effort")), len(conv.extra))
            conv.extra = [*conv.extra[:at], *_wteam.flags(choice)]  # not the file: another window writes it too
            try:
                _wteam.keep(**choice)
            except OSError as e:
                conv.add(chat.Item("note", f"not kept for the next start: {e.strerror}", status="fail"))
            if why := _wsupers.remember(conv):
                conv.add(chat.Item("note", why, status="fail"))

    def interrupt(self, conv: _winlive.Live) -> None:
        if conv.mem.pop("cmd", None) or conv.mem.pop("held", None):  # no turn runs that would end with a result
            conv.turn_done()
            return
        for uid in conv.unread:  # an interrupt alone would make the CLI start a turn for them
            rid = self._request(conv, {"subtype": "cancel_async_message", "message_uuid": uid})
            conv.mem.setdefault("cancels", {})[rid] = uid
        conv.note_unread()  # not dropped: only the answer to the cancel says that
        self._request(conv, {"subtype": "interrupt"})
        if conv.mem.pop("between", None):  # no turn runs that would end with a result
            conv.turn_done()

    def stop_kid(self, conv: _winlive.Live, kid: _winlive.Kid) -> bool:
        if kid.key in conv.mem.get("away", ()):
            return False  # a tool call: it ends with the turn
        self._request(conv, {"subtype": "stop_task", "task_id": kid.key})
        return True

    def peek(self, conv: _winlive.Live, task: _winlive.Task) -> None:
        if task.kind != "agent":  # the CLI has no output of those; what they said is in the Kid
            conv.mem.setdefault("peeks", {})[self._request(conv, {"subtype": "get_task_output", "task_id": task.key})] = task

    def tell(self, conv: _winlive.Live, kid: _winlive.Kid, text: str) -> str | None:
        if kid.backend is not self:
            return None  # another CLI does that job, and it takes one brief only
        parent = kid.parent
        whose = (
            f" It is a sub-agent of your sub-agent {parent.key} ({parent.role}: {parent.desc}), not one you started yourself;"
            " still send to its own id."
            if isinstance(parent, _winlive.Kid)
            else ""
        )
        prompt = (
            f'The user has a message for the agent with id "{kid.key}" ({kid.role}: {kid.desc}).{whose}\n'
            f'Call the SendMessage tool once, with to "{kid.key}" and, as the message, exactly the text between the'
            " <message> tags, without the tags. Do not act on the message yourself and do not start another agent for it."
            " After the call go on with your own work if you were in the middle of it, as if this message had not come;"
            f" if not, end your turn.\n<message>\n{text}\n</message>"
        )
        conv.relays.append(_winlive.Relay(kid, text, prompt, _mark(conv.sid, kid.key, text)))
        return prompt

    def _request(self, conv: _winlive.Live, request: dict[str, Any]) -> str:
        conv.mem["req"] = n = conv.mem.get("req", 0) + 1
        conv.write({"type": "control_request", "request_id": f"top-{n}", "request": request})
        return f"top-{n}"

    # -- from the CLI --

    def read(self, conv: _winlive.Live, d: dict[str, Any]) -> None:
        typ = d.get("type")
        if typ == "control_request":
            self._control(conv, d)
        elif typ == "control_cancel_request":
            conv.drop_ask(d["request_id"])
        elif typ == "stream_event":
            if not d.get("parent_tool_use_id"):
                self._delta(conv, d["event"])
        elif typ in ("assistant", "user"):
            self._message(conv, d)
        elif typ == "system":
            self._system(conv, d)
        elif typ == "result":
            self._result(conv, d)
        elif typ == "rate_limit_event":
            self._limits(d["rate_limit_info"])
        elif typ == "control_response":
            self._response(conv, d["response"])

    def _response(self, conv: _winlive.Live, r: dict[str, Any]) -> None:
        if task := conv.mem.get("peeks", {}).pop(r.get("request_id"), None):
            if r.get("subtype") == "success":
                task.out = str(r["response"].get("output") or "")[-_OUT:]
            return
        if uid := conv.mem.get("cancels", {}).pop(r.get("request_id"), None):
            # false = a turn has it or gets it: the CLI names it later
            if (r.get("response") or {}).get("cancelled") and (text := conv.mem.get("sent", {}).pop(uid, None)) is not None:
                conv.fate(text, "dropped")
                conv.taken_back(text)
            return
        cmd = conv.mem.get("cmd")
        if cmd and r.get("request_id") == cmd[0]:
            del conv.mem["cmd"]
            self._answered(conv, cmd[1], cmd[2], r)
            return
        if r.get("request_id") != conv.mem.get("asked"):
            return
        del conv.mem["asked"]
        self._mode(conv, (r.get("response") or {}).get("current_permission_mode"))
        self._learn(conv, (r.get("response") or {}).get("commands") or [])  # many seconds after the start
        if held := conv.mem.pop("held", ""):
            self.prompt(conv, held)

    @staticmethod
    def _mode(conv: _winlive.Live, mode: Any) -> None:
        conv.mode = mode if isinstance(mode, str) else conv.mode

    def _limits(self, info: dict[str, Any]) -> None:
        for name, key in _WINDOWS.items():
            w = (info.get("unifiedWindows") or {}).get(key) or {}
            if isinstance(w.get("utilization"), (int, float)) and isinstance(w.get("resetsAt"), (int, float)):
                self.report(name, _winlive.Limit(100 * w["utilization"], w["resetsAt"]))

    def look(self) -> None:
        """Any claude of this account writes there what it was last told. The file is private: only these fields are used."""
        path = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~"), ".claude.json")
        try:
            st = os.stat(path)
            if (st.st_mtime_ns, st.st_size) == self._seen:
                return
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
            account = (d.get("oauthAccount") or {}).get("accountUuid")
            cache = d.get("cachedUsageUtilization") or {}
            owner, at, windows = cache.get("accountUuid"), cache.get("fetchedAtMs"), cache.get("utilization") or {}
        except (OSError, ValueError, AttributeError, RecursionError):
            return
        self._seen = st.st_mtime_ns, st.st_size
        if account != self._account:
            if self._account != "":  # the numbers are those of somebody else
                self.limits = {}
            self._account = account
            self.asked = min(self.asked, time.monotonic() - _wusage.EVERY + _wusage.SOON)
        if not account or owner != account or not isinstance(at, (int, float)):
            return
        for name, key in _WINDOWS.items():
            try:
                used, resets = float(windows[key]["utilization"]), windows[key]["resets_at"]
                resets = datetime.datetime.fromisoformat(resets).timestamp() if resets else 0.0
            except _BAD:
                continue
            self.report(name, _winlive.Limit(used, resets, min(at / 1000, time.time())))

    def meter(self) -> tuple[list[str], list[dict[str, Any]]] | None:
        """What /usage shows, without its text. The answer is not used: claude also writes it to the file, with the account."""
        argv = ["claude", "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
        ask = {"type": "control_request", "request_id": "top-usage", "request": {"subtype": "get_usage", "skip_behaviors": True}}
        argv = chat.direct([*argv, "--no-session-persistence", "--safe-mode"], os.path.expanduser("~"))
        return (argv, [ask]) if self._account else None

    def metered(self, d: dict[str, Any]) -> bool:
        return d.get("type") == "control_response"

    def _effort(self, conv: _winlive.Live) -> None:
        """The stream does not say it, but the CLI writes it beside each answer in its transcript."""
        from agent_system.observe import _wtrans

        if conv.sid and (answer := conv.mem.pop("answer", "")):
            path = conv.mem.get("path") or _wtrans.find(conv.sid)
            if path:
                conv.mem["path"] = path
                conv.effort = _wtrans.effort(path, answer) or conv.effort

    def _background(self, conv: _winlive.Live, now: list[dict[str, Any]]) -> None:
        """`now` is all that runs in the background at this moment."""
        tasks = conv.tasks = conv.tasks or {}
        for t in now:
            key, kind, began = str(t["task_id"]), str(t.get("task_type") or "task"), t.get("start_time")
            old = tasks.get(key)
            if not old or old.state != "running":  # a sub-agent can go on after its end
                what = ": ".join(str(t[k]) for k in ("subagent_type", "description") if t.get(k))
                start = began / 1000 if isinstance(began, (int, float)) else 0.0
                tasks[key] = _winlive.Task(key, _KINDS.get(kind, kind.removeprefix("local_")), what, start)
        running = {str(t["task_id"]) for t in now}
        for task in tasks.values():
            if task.state == "running" and task.key not in running:  # how it ended is said before this
                task.state, task.ended = "done", time.time()
        ended = [k for k, t in tasks.items() if t.state != "running"]
        for k in ended[:-_KEPT]:
            del tasks[k]

    def _learn(self, conv: _winlive.Live, commands: list[dict[str, Any]]) -> None:
        if not commands:
            return
        known = conv.mem.setdefault("known", set())
        for c in commands:
            help_ = f"{c.get('argumentHint') or ''} {str(c.get('description') or '').strip().partition(chr(10))[0]}"
            for name in (str(c["name"]), *map(str, c.get("aliases") or [])):
                known.add(name)
                self._offer(conv, name, chat.clip(chat.clean(help_.strip()), 200))
        for name, help_ in _MAPPED.items():
            conv.commands[name] = help_

    def _offer(self, conv: _winlive.Live, name: str, help_: str) -> None:
        if not name.startswith("__") and name not in _HIDDEN:
            conv.commands.setdefault(name, help_)

    def _delta(self, conv: _winlive.Live, ev: dict[str, Any]) -> None:
        if ev["type"] == "message_start":
            self._woke(conv)
            conv.seen.add(ev["message"]["id"])
        elif ev["type"] == "content_block_start" and ev["content_block"]["type"] == "text":
            conv.mem["text"] = conv.add(chat.Item("text", ev["content_block"].get("text") or ""))
        elif ev["type"] == "content_block_start" and ev["content_block"]["type"] == "tool_use":
            block = ev["content_block"]
            conv.owner[block["id"]] = conv
            conv.tool(block["id"], block["name"])
        elif ev["type"] == "content_block_delta" and ev["delta"]["type"] == "text_delta":
            it = conv.mem["text"]  # not always the last item: a message can be sent meanwhile
            it.text = (it.text + ev["delta"]["text"])[-chat.CONV_CAP :]

    def _woke(self, conv: _winlive.Live) -> None:
        if not conv.leaving or conv.hang_up_at:
            conv.wake()

    def _agent(self, conv: _winlive.Live, d: dict[str, Any]) -> chat.Conv:
        """Who a message is from. `agent_id` first: after a resume, `parent_tool_use_id` is still that of the first run."""
        key = d.get("agent_id") or conv.mem.get("by_tool", {}).get(d.get("parent_tool_use_id"))
        if not key:
            return conv
        return conv.kid(key, role=d.get("subagent_type") or "", desc=d.get("task_description") or "")

    def _message(self, conv: _winlive.Live, d: dict[str, Any]) -> None:
        if d.get("isReplay") and d.get("uuid") == conv.mem.get("user"):
            conv.mem["user"] = None
        if d.get("isReplay"):
            self._taken(conv, [d.get("uuid")])
        msg = d["message"]
        who, content = self._agent(conv, d), msg["content"]
        sub = bool(d.get("parent_tool_use_id") or d.get("agent_id"))
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        if who is conv and isinstance(content, str) and (out := _LOCAL.match(content)) and out.group(2).strip():
            conv.add(chat.Item("text", out.group(2).strip()))  # what a command printed without a model turn
        if d["type"] == "assistant":
            model = msg.get("model")
            if isinstance(who, (_winlive.Live, _winlive.Kid)) and isinstance(model, str) and not model.startswith("<"):
                if who is not conv or not sub:
                    who.model = model
                    who.used = chat.tokens(msg.get("usage")) or who.used
                if who is conv and not sub:
                    if not conv.effort:
                        self._effort(conv)  # of the answer before
                    conv.mem["answer"] = str(msg.get("id") or "")
        for b in blocks:
            if b["type"] == "tool_use":
                conv.owner[b["id"]] = who
                who.tool(b["id"], ("↳ " if sub and who is conv else "") + b["name"], inp=b["input"])
                if not self._relayed(conv, who is conv and not sub, b):  # his hook leaves that call as it is
                    self._egg(conv, who, b)
                self._hand_out(conv, who, b)
            elif b["type"] == "tool_result":
                owner = conv.owner.get(b["tool_use_id"], who)
                owner.tool(b["tool_use_id"], out=b.get("content") or "", status="fail" if b.get("is_error") else "ok")
                self._came_back(conv, b)
            elif b["type"] != "text":
                continue
            elif d["type"] == "assistant":
                if sub and who is not conv or not sub and msg.get("id") not in conv.seen:  # main: else already streamed
                    who.add(chat.Item("text", b["text"]))
            elif who is not conv and not any(i.kind == "user" for i in who.items):
                who.add(chat.Item("user", b["text"]))

    @staticmethod
    def _relayed(conv: _winlive.Live, main: bool, b: dict[str, Any]) -> bool:
        """Whether this call carries a message of the user as agent-top asked for it, with its mark for the hook."""
        if not main or b["name"] != "SendMessage":
            return False
        relay = conv.bind(b["id"], b["input"].get("to"), b["input"].get("message"))
        return bool(relay and relay.mark)

    def _egg(self, conv: _winlive.Live, who: chat.Conv, b: dict[str, Any]) -> None:
        """Dr. Eggbot prepares that job first, as a hook of the call (`_wegg`): he has a row before that of the role."""
        far, inp, key = str(b["name"]).removeprefix(TOOL), b["input"], f"egg:{b['id']}"
        role = far if far in conv.away else str(inp.get("subagent_type") or "general-purpose") if b["name"] == "Agent" else ""
        if b["name"] == "SendMessage" and isinstance(inp.get("message"), str) and inp.get("to") != "main":
            role = "sub-agent"
        if not conv.egg or role in ("", "eggbot") or key in conv.kids:
            return
        what = chat.clean(str(inp.get("title") or inp.get("description") or inp.get("summary") or inp.get("to") or "")[:200])
        kid = conv.kid(key, who, "eggbot", f"prepares {_wrole.SHORT.get(role, role)}: {what}")
        kid.show_egg(conv.egg, role, str(inp.get("brief") or inp.get("prompt") or inp.get("message") or ""))
        conv.mem.setdefault("away", set()).add(key)

    @staticmethod
    def _egg_over(conv: _winlive.Live, call: Any, role: _winlive.Kid | None = None) -> None:
        """The call went on. Normally the hook has said before how it went."""
        if egg := conv.kids.get(f"egg:{call}"):
            egg.next = role or egg.next
            egg.egg_done("Dr. Eggbot did not run, or was cut off: the role got its brief as it was.", False)

    def _hook(self, conv: _winlive.Live, d: dict[str, Any]) -> None:
        out = str(d.get("stdout") or "")
        if d.get("hook_event") != "PreToolUse" or not (m := _winlive.EGG_SAID.search(out)) or not (egg := conv.kids.get(f"egg:{m[2]}")):
            return
        new = json.loads(out)["hookSpecificOutput"]["updatedInput"]
        given = next(i.text for i in egg.items if i.kind == "user")
        text = str(new.get("brief") or new.get("prompt") or new.get("message"))
        said = text[len(given) :]
        at = _winlive.EGG_PART.search(said)  # the marker lines may stand before it
        egg.egg_done(said[at.start() if at else 0 :].strip(), m[1] == "prepared")
        if role := conv.kids.get(m[2]):  # its row stands since the call: it shows what the role really gets
            next(i for i in role.items if i.kind == "user").text = text

    def _hand_out(self, conv: _winlive.Live, who: chat.Conv, b: dict[str, Any]) -> None:
        """A tool of `_wteamrun` is a job of a role on another CLI: it gets a row of its own, with that platform and model."""
        kind = str(b["name"]).removeprefix(TOOL)
        if kind == b["name"] or kind not in conv.away or b["id"] in conv.kids:
            return
        inp, (platform, model) = b["input"], conv.away[kind]
        kid = conv.kid(b["id"], who, kind, chat.clean(str(inp.get("title") or "")[:200]))
        kid.backend, kid.model = _winlive.Driver(platform), model
        kid.add(chat.Item("user", str(inp.get("brief") or "")))
        conv.mem.setdefault("away", set()).add(b["id"])
        if egg := conv.kids.get(f"egg:{b['id']}"):
            egg.next = kid

    def _came_back(self, conv: _winlive.Live, b: dict[str, Any]) -> None:
        self._egg_over(conv, b["tool_use_id"])
        for r in [r for r in conv.relays if b["tool_use_id"] in (r.call, r.other)]:
            refused = _refused(b)
            if b["tool_use_id"] == r.other:
                r.other = ""
                if not refused:  # said when the turn ends: the call with the right text may still come
                    r.changed = f"{r.changed}\n\n{r.said}".strip()
                    continue
            elif not refused:
                conv.relayed(r)
                continue
            if r.call and r.call != b["tool_use_id"]:
                continue
            r.call = ""
            if not r.changed:  # the CLI may tell it to call once more
                conv.relayed(r, refused)
                conv.relays.append(dataclasses.replace(r, failed=True, mark=_mark(conv.sid, r.kid.key, r.text)))
        if b["tool_use_id"] not in conv.mem.get("away", ()):
            return
        kid, out = conv.kids[b["tool_use_id"]], chat._text(b.get("content") or "")
        if used := _USED.match(out):  # what the CLI said it used goes before what it was asked for
            kid.model = used[1]
        ended = bool(conv.stop_at) or any(i.kind == "note" and i.text.startswith("denied by you") for i in kid.items)
        bad = bool(b.get("is_error"))
        head, _, said = out.partition("\n") if used else ("", "", out)
        if head:  # not a part of the answer, whose first line is what the board shows as the result
            kid.add(chat.Item("note", head))
        kid.add(chat.Item("text", said.strip("\n")))
        why = [ln for ln in said.split("\n") if ln.strip()]  # it is there as a whole; this is for the note
        kid.end("stopped" if bad and ended else "failed" if bad else "done", why[0][:200] if bad and why and not ended else "")

    def _system(self, conv: _winlive.Live, d: dict[str, Any]) -> None:
        sub = d.get("subtype")
        if sub == "init":  # one per turn, also of a turn the CLI starts itself
            conv.sid = d.get("session_id") or conv.sid
            conv.model = d.get("model") or conv.model
            self._mode(conv, d.get("permissionMode"))
            for name in map(str, d.get("slash_commands") or []):
                conv.mem.get("known", set()).add(name)
                self._offer(conv, name, "")
            self._woke(conv)
        elif sub == "informational" and (d.get("prompt_submit_outcome") or {}).get("kind") == "blocked_by_hook":
            said, sent = str(d.get("content")), conv.mem.get("sent", {})  # it names the message only by its text
            if uid := next((u for u in sent if said.endswith(sent[u])), ""):
                conv.add(chat.Item("note", said, status="fail"))
                self._taken(conv, [uid], "refused")
        elif sub == "hook_started":
            # The hooks of a prompt run before `init`, also for a turn that the CLI opens itself, and may take long. Whatever
            # becomes of them (failed, blocked, timed out, interrupted), `init` and a result follow.
            if d.get("hook_event") == "UserPromptSubmit":
                self._woke(conv)
        elif sub == "hook_response":
            self._hook(conv, d)
        elif sub == "permission_denied":
            conv.owner.get(d["tool_use_id"], conv).tool(d["tool_use_id"], d.get("tool_name") or "", status="denied")
        elif sub == "status":
            self._mode(conv, d.get("permissionMode"))
        elif sub == "compact_boundary":
            conv.used = 0  # not known until the next answer
        elif sub == "background_tasks_changed":
            self._background(conv, d["tasks"])
        elif sub == "task_started":
            self._started(conv, d)
        elif sub in ("task_updated", "task_notification"):
            kid = conv.kids.get(d.get("task_id") or "")  # shell tasks report here too: they are no sub-agents
            patch = d.get("patch") or d
            state = _ENDED.get(patch.get("status") or "")
            task = (conv.tasks or {}).get(d.get("task_id") or "")
            if task and state and task.state == "running":
                task.state, task.ended = state, time.time()
                if task.kind != "agent":
                    conv.shell_at = time.monotonic()
                self.peek(conv, task)  # now, while there is a process that can be asked
                if conv.halted and task.kind == "shell" and state != "stopped":  # the turn for it is ended at once (`Live.wake`)
                    conv.add(chat.Item("note", f"a command in the background has ended, ask for its result: {task.what}", status="hint"))
            if kid and state:
                if kid.state == "running":
                    conv.kid_ended()
                kid.end(state, str(patch.get("error") or "") if state == "failed" else "")

    def _started(self, conv: _winlive.Live, d: dict[str, Any]) -> None:
        if d.get("task_type") != "local_agent":
            return
        key = d["task_id"]
        parent = conv.kids.get(d.get("parent_task_id") or "")
        kid = conv.kid(key, parent, d.get("subagent_type") or "", d.get("description") or "")
        conv.mem.setdefault("by_tool", {}).setdefault(d.get("tool_use_id"), key)
        self._egg_over(conv, d.get("tool_use_id"), kid)
        kid.wake()
        prompt = d.get("prompt")  # a background sub-agent gets no `user` message with it
        last = next((i.text for i in reversed(kid.items) if i.kind == "user"), None)
        if isinstance(prompt, str) and prompt and (last is None or last.strip() != prompt.strip()):
            kid.add(chat.Item("user", prompt))

    def _result(self, conv: _winlive.Live, d: dict[str, Any]) -> None:
        conv.sid = d.get("session_id") or conv.sid
        self._effort(conv)
        if isinstance(d.get("total_cost_usd"), (int, float)):
            conv.cost = d["total_cost_usd"]
        for model, use in (d.get("modelUsage") or {}).items():
            for c in (conv, *conv.kids.values()):
                if getattr(c, "model", "") == model and isinstance(use.get("contextWindow"), int):
                    c.window = use["contextWindow"]
        self._taken(conv, d.get("user_message_uuids") or [])
        own = (d.get("origin") or {}).get("kind") not in ("task-notification", "peer")  # "peer": the report of a sub-agent
        if not own and (conv.mem.get("user") or conv.mem.get("cmd")) and not conv.stop_at:
            return  # what the user sent is still to be answered
        conv.mem["user"] = None
        err = ""
        if d.get("is_error"):
            err = "; ".join(map(str, d.get("errors") or [])) or str(d.get("result") or d.get("subtype"))
        if conv.unread:  # the CLI starts the turn for them itself
            conv.finish("failed" if err else "done", err)
            conv.wake()
            conv.mem["between"] = True
            return
        for key in conv.mem.get("away", ()):  # its answer would have come within the turn
            if conv.kids[key].parent is conv:
                conv.kids[key].end("stopped", "the turn ended without its answer")
        conv.turn_done(err)

    # -- requests of the CLI --

    def _control(self, conv: _winlive.Live, d: dict[str, Any]) -> None:
        rid = d.get("request_id")
        try:
            r = d["request"]
            if r.get("subtype") != "can_use_tool":
                self._refuse_request(conv, rid, f"unsupported request: {r.get('subtype')}")
                return
            self._permission(conv, str(rid), r)
        except _BAD as e:  # unanswered, the CLI would wait for ever
            self._refuse_request(conv, rid, f"malformed request: {type(e).__name__}")

    def _refuse_request(self, conv: _winlive.Live, rid: Any, why: str) -> None:
        conv.write({"type": "control_response", "response": {"subtype": "error", "request_id": rid, "error": why}})

    def _respond(self, conv: _winlive.Live, rid: str, answer: dict[str, Any]) -> None:
        conv.write({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": answer}})

    def _deny(self, conv: _winlive.Live, rid: str, text: str) -> None:
        self._respond(conv, rid, {"behavior": "deny", "message": text or "The user denied this."})

    def _permission(self, conv: _winlive.Live, rid: str, r: dict[str, Any]) -> None:
        tool, inp = str(r["tool_name"]), r["input"]
        if not isinstance(inp, dict):
            raise TypeError("input")
        agent = r.get("agent_id")
        call = str(r.get("tool_use_id") or "")
        self._egg_over(conv, call)
        why, far = str(r.get("decision_reason") or r.get("description") or ""), call in conv.mem.get("away", ())
        who = conv.kids[call] if far else conv.kid(agent) if agent else conv.owner.get(call, conv)
        if far:
            from agent_system.observe import _wteam

            kid = conv.kids[call]
            why = _wteam.handover(kid.role, kid.backend.name, kid.model, conv.trees)
        if tool == "AskUserQuestion" and inp.get("questions"):
            self._question(conv, rid, who, inp, why, {})
            return

        def reply(allow: bool, text: str) -> None:
            if allow:
                self._respond(conv, rid, {"behavior": "allow", "updatedInput": inp})
            else:
                self._deny(conv, rid, text)

        conv.ask(_winlive.Ask(rid, who, tool, _body(inp), reply, why))

    def _question(self, conv: _winlive.Live, rid: str, who: chat.Conv, inp: dict[str, Any], why: str, answers: dict[str, str]) -> None:
        """One Ask per question, all with the request's id, so that a cancel finds whichever is open."""
        questions = inp["questions"]
        q = questions[len(answers)]
        text, options = str(q["question"]), q.get("options") or []
        labels = [str(o["label"]) for o in options]
        many = bool(q.get("multiSelect"))
        lines = [f"Question {len(answers) + 1} of {len(questions)}: {text}" if len(questions) > 1 else text]
        for i, o in enumerate(options, 1):
            lines.append(f"  {i}. {o['label']}" + (f" - {o['description']}" if o.get("description") else ""))
        if options:
            lines.append("Type numbers separated by commas, or your own answer." if many else "Type a number or your own answer.")

        def reply(allow: bool, typed: str) -> None:
            if not allow:
                self._deny(conv, rid, typed)
                return
            if not typed.strip():  # an empty answer would count as answered
                self._question(conv, rid, who, inp, why, answers)
                return
            got = {**answers, text: _pick(typed.strip(), labels, many)}
            if len(got) < len(questions):
                self._question(conv, rid, who, inp, why, got)
            else:
                self._respond(conv, rid, {"behavior": "allow", "updatedInput": {**inp, "answers": got}})

        conv.ask(_winlive.Ask(rid, who, "AskUserQuestion", "\n".join(lines), reply, why, question=True))


def _mark(sid: str, to: str, text: str) -> str:
    """The file that lets the hook of Dr. Eggbot know this message of the user. "" = not written: he prepares it as a job."""
    name = _wteam.relay_mark(sid, to, text) + secrets.token_hex(4)
    try:
        os.makedirs(os.path.dirname(name), mode=0o700, exist_ok=True)
        _wteam.relay_marks(os.path.dirname(name))  # to delete the old ones
        with open(name, "x"):
            pass
    except OSError:
        return ""
    return name


def _refused(b: dict[str, Any]) -> str:
    """Why a SendMessage call did not deliver, short and masked; "" = it did."""
    from agent_system.observe import _wpool

    said = chat._text(b.get("content") or "")
    if not b.get("is_error") and '"success":false' not in said.replace(" ", ""):
        return ""
    said = _wpool.masked(said).strip()
    if "auto mode" in said:
        m = re.search(r"Reason: (.+?)(?:\.\s|\.?$)", said, re.M)
        return f"auto mode blocked it{f' ({chat.clip(m[1], 120)})' if m else ''}"
    return f"the call failed: {chat.clip(said.split(chr(10))[0], 160).rstrip('.')}"


def _diff(diff: dict[str, Any]) -> str:
    out = [f"{f['path']}  +{f.get('added', 0)} -{f.get('removed', 0)}" for f in diff.get("perFileStats") or []]
    for f in diff.get("hunks") or []:
        out += ["", f"--- {f['path']}"]
        for h in f.get("hunks") or []:
            out += [f"@@ -{h['oldStart']},{h['oldLines']} +{h['newStart']},{h['newLines']} @@", *map(str, h.get("lines") or [])]
    return "\n".join(out)


def _pick(typed: str, labels: list[str], many: bool) -> str:
    """Option numbers become their labels; anything else is the user's own answer."""
    parts = [p.strip() for p in typed.split(",")] if many else [typed]
    if all(p.isdecimal() and 0 < int(p) <= len(labels) for p in parts):
        return ", ".join(labels[int(p) - 1] for p in parts)
    return typed


def _body(inp: dict[str, Any]) -> str:
    """The whole input, a shell command first and as it is."""
    cmd = inp.get("command")
    if not isinstance(cmd, str):
        return json.dumps(inp, ensure_ascii=False, indent=2)
    rest = {k: v for k, v in inp.items() if k != "command"}
    return cmd + ("\n\n" + json.dumps(rest, ensure_ascii=False, indent=2) if rest else "")
