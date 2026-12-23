"""The team of agent-top: six roles, what the user set for each, and what a new claude session gets from it.

The state is one JSON object, role -> {model, active, prompt, constraints}, in `path()`. The Chief of Staff is the main
session; the others are its sub-agents. It calls all of them itself: a sub-agent that may start agents at all may start
any kind, also one that edits files (claude 2.1.356 ignores `Agent(name)` there), so the Engineering Lead may not.
"""

from __future__ import annotations

import contextlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import unicodedata
from collections.abc import Mapping
from typing import Any, NamedTuple

from agent_system.observe import _winboard as wb
from agent_system.observe import top
from agent_system.observe._wplaybook import EDIT, READ, SHELL
from agent_system.observe._wrole import TEAM
from agent_system.observe.chat import Line, clean, clip

NAME = "team"  # in the playbook field of the picker
CHIEF = "chief-of-staff"
MODELS = ("opus", "sonnet", "haiku")  # aliases: claude picks the newest version the account may use
LIMIT = 4000  # characters of one text
MAX_FILE = 256 * 1024
MAX_ARG = 130_000  # bytes: Linux takes 131072 for one argument
MAX_LINE = 30_000  # UTF-16 units: Windows takes 32767 for the whole command
FLOW = ((CHIEF, "Chief of Staff"), ("engineering-lead", "Eng Lead"), ("researcher", "Researcher"), ("builder", "Builder"),
        ("reviewer", "Reviewer"))  # fmt: skip

Config = dict[str, dict[str, Any]]


class Role(NamedTuple):
    badge: str
    duty: str  # and boundary, in at most 56 characters
    model: str  # the recommended one
    tools: tuple[str, ...]  # what it can do at all; empty = those of the session
    prompt: str
    constraints: str


ROLES: dict[str, Role] = {
    "eggbot": Role(
        "Meta-Agent",
        "Designs agents, guardrails; mends prompts. On request.",
        "opus",
        READ,
        "You design agents and repair the instructions of agents that fail.\n"
        "For a new agent, return its name, duty, boundary, model, tools, system prompt and hard constraints.\n"
        "For a failing agent, name the sentence or the gap that caused the failure and return the corrected text in full.\n"
        "Prefer a limit on tools to a sentence that asks for restraint.",
        "- Return text only: the user decides what is put in place.\n- Never widen the tools or rights of an agent without saying so.",
    ),
    CHIEF: Role(
        "Coordinator",
        "Scopes your goal, hands out work. Told not to do it.",
        "opus",
        (),
        "You take the user's goal, settle its scope and hand the work to your team.\n"
        "Restate the goal and what counts as done before you hand out anything. Ask the user if the goal is unclear.\n"
        "Judge what comes back, send it back if it falls short, and answer the user yourself.",
        "- Do not write code, edit files or research the code yourself: hand it out.\n"
        "- Commit, push or publish only if the user asks for it.",
    ),
    "engineering-lead": Role(
        "Lead",
        "Cuts work into tasks with checks. Cannot write files.",
        "opus",
        READ,
        "You break a technical goal down into tasks.\n"
        "Return a numbered list. Each task has its kind (research or build), the files it may touch, what it depends on and a check "
        "that passes or fails.\n"
        "Choose the smallest design that meets the goal, and name the data shape before the logic.",
        "- Never write code: describe the change and its check.\n- Two tasks that may run at the same time never touch the same file.",
    ),
    "researcher": Role(
        "Specialist",
        "Digs, gathers data, reproduces bugs. Told not to fix.",
        "sonnet",
        (*READ, *SHELL),
        "You find facts: how the code works, what the data says, how a bug is reproduced.\n"
        "Return each fact with path:line or with the exact command and its output. Label a guess as a guess.\n"
        "Say what you looked for and did not find.",
        "- Do not change files of the project, also not through the shell.\n- Report the cause of a bug; do not fix it.",
    ),
    "builder": Role(
        "Specialist",
        "Writes code. Told to stay in the spec and given files.",
        "sonnet",
        (*READ, *EDIT, *SHELL),
        "You write code to the given spec, in the style of the code around it.\n"
        "Make the smallest change that meets the spec, and run its check before you return.\n"
        "Return the files changed and the output of that check.",
        "- Stay inside the files you were given; report anything else you find.\n- If the spec is wrong or unclear, stop and say so.",
    ),
    "reviewer": Role(
        "Gatekeeper",
        "Tests in a clean context, with proof. Told not to fix.",
        "opus",
        (*READ, *SHELL),
        "You decide whether the work passes, from what you see yourself and not from what others report.\n"
        "Read the change, run the real thing and its tests, and try to break it.\n"
        "Return the verdict first, pass or fail, then the evidence: each command with its output, each finding with path:line.",
        "- No evidence, no pass. An unclear result is a fail.\n- Do not mend what you find, also not through the shell.",
    ),
}


def defaults() -> Config:
    return {k: {"model": r.model, "active": True, "prompt": r.prompt, "constraints": r.constraints} for k, r in ROLES.items()}


def recommend(cfg: Config) -> None:
    """Set the recommended model of every role, in place."""
    for kind, r in ROLES.items():
        cfg[kind]["model"] = r.model


def models(backends: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(model, why it cannot be used for a role now; "" = it can). Other CLIs that cannot run are left out."""
    claude: str | None = getattr(backends.get("claude"), "why", "not installed")
    why = f"claude is unavailable: {clean(claude)}" if claude and claude != "checking" else ""
    out = [(m, why) for m in MODELS]
    for name, be in backends.items():
        if name != "claude" and not be.why:
            fn = getattr(be, "models", None)
            own = [clean(str(m)) for m in fn()] if fn else []
            out += [(f"{name} {m}".rstrip(), "needs its own CLI, not wired yet") for m in own or [""]]
    return out


# ---- the file ---------------------------------------------------------------


class _Bad(ValueError):
    """Why the file is not used."""


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON lets the last of two equal keys win: a role could be on although the file says off."""
    out = dict(pairs)
    if len(out) < len(pairs):
        raise _Bad("a key stands there twice")
    return out


def path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or (os.environ.get("APPDATA") if sys.platform == "win32" else "") or ""
    return os.path.join(base if os.path.isabs(base) else os.path.expanduser("~/.config"), "agent-top", "team.json")


def problem(d: Any) -> str:
    """Why this is no team, "" if it is one."""
    if not isinstance(d, dict):
        return "it is no JSON object"
    for k in d:
        if k not in ROLES:
            return f"unknown role {clip(clean(k), 30)}"
    for k in ROLES:
        own = d.get(k)
        if not isinstance(own, dict) or own.keys() != {"model", "active", "prompt", "constraints"}:
            return f"{k} needs model, active, prompt and constraints"
        if own["model"] not in MODELS:
            return f"unknown model for {k}"
        if not isinstance(own["active"], bool):
            return f"active of {k} is not true or false"
        for field in ("prompt", "constraints"):
            text = own[field]
            bad = (unicodedata.category(c) in ("Cc", "Cs") for c in text if c not in "\n\t") if isinstance(text, str) else (True,)
            if any(bad) or len(text) > LIMIT:
                return f"{field} of {k} is no plain text of at most {LIMIT} characters"
        if not own["prompt"].strip():
            return f"prompt of {k} is empty"
    args = launch_args({k: {**own, "active": True} for k, own in d.items()})  # so that switching a role on cannot break it
    if max(len(a.encode()) for a in args) > MAX_ARG:
        return "the texts together are too long for a command"
    if sys.platform == "win32" and len(subprocess.list2cmdline(args).encode("utf-16-le")) // 2 > MAX_LINE:
        return "the texts together are too long for a Windows command"
    return ""


def read() -> tuple[Config, str, object]:
    """The saved team, or the defaults and why the file is not used; and what was on disk, for `save` (None = no file)."""
    name = path()
    seen: object = None
    try:
        st = os.stat(name)
        seen = (st.st_ino, st.st_mtime_ns, st.st_size)  # for what cannot be read, or not whole
        if not stat.S_ISREG(st.st_mode):
            raise _Bad("it is no file")
        with open(name, "rb") as f:
            raw = f.read(MAX_FILE + 1)
        if len(raw) > MAX_FILE:
            raise _Bad("it is too big")
        seen = raw
        d = json.loads(raw, object_pairs_hook=_once)
        why = problem(d)
    except FileNotFoundError:
        return defaults(), "", None
    except OSError as e:
        why = str(e.strerror)
    except _Bad as e:
        why = str(e)
    except (ValueError, RecursionError):
        why = "it is no JSON"
    return (defaults(), f"team.json not used, defaults shown: {why}", seen) if why else (d, "", seen)


def load() -> tuple[Config, str]:
    """The saved team, or the defaults and why the file is not used. It is never written here."""
    return read()[:2]


def save(cfg: Config, seen: object) -> tuple[object, str]:
    """Whole or not at all, for this account only. `seen` is what `read` or the last `save` gave: another file is never lost.

    Gives what is on disk now, and the name a file that was not valid was moved to ("" if none). Raises OSError, or
    ValueError if `load` would not take the team, the file is a link, or it changed since `seen`: then nothing is written.
    """
    if why := problem(cfg):
        raise ValueError(why)
    name, raw, bad = path(), json.dumps(cfg, ensure_ascii=False, indent=2).encode(), ""
    os.makedirs(os.path.dirname(name), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(name), prefix=".team-")  # mode 600
    try:
        with open(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        # ponytail: no lock, so a write of another program in the next few microseconds is lost
        if os.path.islink(name):
            raise ValueError("team.json is a link, nothing saved")
        _, why, now = read()
        if now != seen:
            raise ValueError("team.json changed on disk, nothing saved: reopen it")
        if why:
            if not os.path.isfile(name):
                raise ValueError("team.json is no file, nothing saved")
            n = 1
            while os.path.lexists(bad := f"{name}.bad{n if n > 1 else ''}"):
                n += 1
            os.rename(name, bad)
        os.replace(tmp, name)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return raw, os.path.basename(bad)


# ---- what claude gets -------------------------------------------------------


def _text(own: dict[str, Any]) -> str:
    limits: str = own["constraints"].strip()
    return str(own["prompt"]).strip() + (f"\n\nHard constraints:\n{limits}" if limits else "")


def _members(cfg: Config) -> list[str]:
    return [k for k in ROLES if k != CHIEF and cfg[k]["active"]]


def agents_json(cfg: Config) -> str:
    """The active sub-agents, for `claude --agents`."""
    out = {}
    for k in _members(cfg):
        r = ROLES[k]
        out[k] = {"description": f"{TEAM[k][0]}. {r.duty}", "prompt": _text(cfg[k]), "tools": r.tools, "model": cfg[k]["model"]}
    return json.dumps(out, ensure_ascii=False)


def brief(cfg: Config) -> str:
    """What the main session is told."""
    on = _members(cfg)
    out = ["# Team"]
    if cfg[CHIEF]["active"]:
        out += [f"You are the {TEAM[CHIEF][0]}.", _text(cfg[CHIEF])]
    steps = {
        "engineering-lead": "turns the goal into a task list. The list comes back to you: you hand out its tasks.",
        "researcher": "does the research tasks.",
        "builder": "does the build tasks, one agent per task.",
        "reviewer": "checks the result. Give it the goal, the paths and the checks, not anybody's opinion of the work. "
        "If it fails, hand the findings back and have the result checked again.",
    }
    flow = [f"{k} {text}" for k, text in steps.items() if k in on]
    if on:
        out += ["", "Your team, by subagent_type:", *(f"- {k}: {TEAM[k][0]}. {ROLES[k].duty}" for k in on)]
    if flow:
        out += ["", "Order of work:", *(f"{i}. {x}" for i, x in enumerate(flow, 1))]
    out += ["", "Rules:"]
    if on:
        out += [
            "- Hand out work with the Agent tool. subagent_type is exactly one of the names above, never another one.",
            "- Never set model in an Agent call: each agent has its own.",
            "- Set run_in_background to false, and start a step only when the one before is done.",
            "- An agent knows only its brief: give it the goal, the paths, the results so far and what counts as done.",
            "- Agents of your team cannot start agents. A greeting or a short question needs none of them.",
        ]
    if "eggbot" in on:
        out.append("- eggbot is outside the order of work: call it only when the user asks for it.")
    if "reviewer" not in on:
        out.append("- Nobody checks the work in this team: say so to the user when you report a result.")
    return "\n".join([*out, "- End with what was done, the evidence for it, and what is still open."])


def launch_args(cfg: Config) -> list[str]:
    """Extra arguments for claude; none if every role is off."""
    on, chief = _members(cfg), cfg[CHIEF]
    if not on and not chief["active"]:
        return []
    args = ["--model", chief["model"]] if chief["active"] else []
    return [*args, *(["--agents", agents_json(cfg)] if on else []), "--append-system-prompt", brief(cfg)]


# ---- the screen -------------------------------------------------------------


def limits(kind: str) -> str:
    """What the tools of a role really allow, the caveat first: a narrow line cuts off the end."""
    tools = ROLES[kind].tools
    if not tools:
        return "can do all the session can, also edit files; only told not to"
    if set(EDIT) & set(tools):
        say = "can write any file, not only the given ones"
    else:
        say = "can write files through the shell; no Edit/Write" if set(SHELL) & set(tools) else "cannot write files"
    return f"{say}. Tools: {', '.join(tools)}"


class Screen:
    """The open screen: a draft of the team, and the keys. Nothing is written before `s`."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.saved, self.bad, self.seen = read()
        self.cfg: Config = {k: dict(v) for k, v in self.saved.items()}
        self.row = 0
        self.field = ""  # prompt | constraints, while one is edited: its text is then in v.buf
        self.kept = ("", 0)  # what stood in the input box
        self.sure = False  # Esc was pressed once with changes that are not saved
        self.roomy = True

    @property
    def kind(self) -> str:
        return list(ROLES)[self.row]

    @property
    def dirty(self) -> bool:
        return self.cfg != self.saved

    def _open(self, field: str) -> None:
        v = self.app.v
        if not self.field:
            self.kept = v.buf, v.pos
        self.field, v.buf = field, self.cfg[self.kind][field]
        v.pos = len(v.buf)

    def _store(self) -> None:
        v, own = self.app.v, self.cfg[self.kind]
        own[self.field] = v.buf
        if not own["prompt"].strip():
            own["prompt"] = ROLES[self.kind].prompt
            v.msg = "an empty prompt goes back to the built-in one"

    def key(self, k: str) -> None:
        if self.field:
            self._edit_key(k)
            return
        v, own, sure, self.sure = self.app.v, self.cfg[self.kind], self.sure, False
        if k in ("UP", "DOWN"):
            self.row = max(0, min(len(ROLES) - 1, self.row + (1 if k == "DOWN" else -1)))
        elif k in ("LEFT", "RIGHT"):
            own["model"] = MODELS[(MODELS.index(own["model"]) + (1 if k == "RIGHT" else -1)) % len(MODELS)]
        elif k == "ENTER":
            self._open("prompt")
        elif k in ("ESC", "TEAM"):
            if self.dirty and not sure:
                self.sure, v.msg = True, "not saved: s saves, Esc again drops the changes"
            else:
                self.app.team = None

    def _edit_key(self, k: str) -> None:
        v = self.app.v
        if k in ("ESC", "TEAM"):
            self._store()
            self.field, (v.buf, v.pos) = "", self.kept
        elif k == "TAB":
            self._store()
            self._open("constraints" if self.field == "prompt" else "prompt")
        elif k in ("ENTER", "NEWLINE"):
            self.insert("\n")
        elif k in ("UP", "DOWN"):
            self.app._line_move(1 if k == "DOWN" else -1)
        elif k == "HOME":
            v.pos = v.buf.rfind("\n", 0, v.pos) + 1
        elif k == "END":
            end = v.buf.find("\n", v.pos)
            v.pos = len(v.buf) if end < 0 else end
        elif k == "CLEAR":
            v.buf, v.pos = "", 0
        elif k in ("BACKSPACE", "DELETE", "WORD", "LEFT", "RIGHT"):
            top.App._key(self.app, k)

    def insert(self, k: str) -> None:
        """A character that is no named key."""
        v = self.app.v
        if self.field:
            if len(v.buf) < LIMIT:
                top.App._insert(self.app, k)
            else:
                v.msg = f"at most {LIMIT} characters"
            return
        if self.app.paste:  # pasted text is no command
            return
        self.sure = False
        own = self.cfg[self.kind]
        if k == " ":
            own["active"] = not own["active"]
        elif k == "r":
            recommend(self.cfg)
            v.msg = "recommended models are set" + (": s saves" if self.dirty else "")
        elif k == "s":
            try:
                self.seen, moved = save(self.cfg, self.seen)
            except (OSError, ValueError) as e:
                v.msg = f"cannot save: {getattr(e, 'strerror', None) or e}"
                return
            self.saved, self.bad = {n: dict(x) for n, x in self.cfg.items()}, ""
            v.msg = f"saved; the old file is now {moved}" if moved else f"saved in {top._tilde(path())}"
        elif k == "n":
            if self.bad:
                v.msg = f"{self.bad}. s saves them"
            elif self.dirty:
                v.msg = "save it first: a session gets the saved team"
            elif read()[2] != self.seen:
                v.msg = "team.json changed on disk: reopen this screen first"
            elif "claude" not in self.app.m.backends:
                v.msg = "claude is not available"
            else:
                model = self.app.choice.get("claude", ("", ""))[0]
                self.app.choice["claude"] = (model, NAME)
                v.target, v.sel, v.scroll, self.app.team = "claude", None, 0, None
                v.msg = "type the goal: a new claude conversation starts with the team"

    # -- drawing --

    def draw(self, h: int, w: int) -> list[top.Op]:
        """The whole window, at least 60x14."""
        c = wb._Canvas(h, w)
        self.app.v.cursor = (0, 0)
        wb._header(c, self.app, self.app.jobs())
        (self._editor if self.field else self._roles)(c)
        return c.ops

    def _box(self, c: wb._Canvas, title: Line, keys: list[str], corner: str = "") -> None:
        text = "  ".join(keys)
        c.box(1, 0, c.h - 1, c.w, "purple", title, [(text, "comment")], [(f" {corner} ", "pink")] if corner else None)

    def _roles(self, c: wb._Canvas) -> None:
        wide, self.roomy = c.w >= 80, c.w >= 100
        title: Line = [("TEAM", "purpleb"), ("  for the next session started" if wide else "  next session", "comment")]
        if self.dirty:
            title.append(("  not saved", "orangeb"))
        keys = ["←→ model", "Space on/off", "Enter edit", "s save", "Esc back"]
        self._box(c, title, [*(["↑↓ role"] if wide else []), *keys], "r recommended  n start")
        x, end, y, stop = 2, c.w - 2, 2, c.h - 2  # the last row is for messages and the flow
        two = stop - y >= 2 * len(ROLES) + 3 + 3
        gaps = stop - y >= 28
        tier = ""
        for i, (kind, r) in enumerate(ROLES.items()):
            name, where = TEAM[kind]
            own = self.cfg[kind]
            me = i == self.row
            if where != tier:
                tier = where
                y += gaps and i > 0
                c.put(y, x, self._tier(where), end)
                y += 1
            bg = "_row" if me else ""
            if me:
                for k in range(1 + two):
                    c.raw(y + k, 1, " " * (c.w - 2), "base_row")
            on = own["active"]
            line: Line = [
                ("> " if me else "  ", "pinkb"),
                ("[on]  " if on else "[off] ", "greenb" if on else "comment"),
                (f"{name:<21}", "bold" if on else "comment"),
                (f"{r.badge:<12}", "purple" if on else "comment"),
                (f"{'< ' if me else '  '}{own['model']:<6}{' >' if me else '  '}", "cyanb" if on else "comment"),
            ]
            if own["model"] != r.model and wide:
                line.append((f"  recommended: {r.model}", "comment"))
            c.put(y, x, line, end, bg)
            y += 1
            if two:
                c.put(y, x + 8, [(r.duty, "" if on else "comment")], end, bg)
                y += 1
        y += gaps
        if two:
            self._details(c, y, stop, x, end)
        elif y < stop:
            c.put(y, x, [(ROLES[self.kind].duty, "")], end)
        c.put(stop, x, self._last(), c.w - 1)

    def _tier(self, tier: str) -> Line:
        if tier == "GATEKEEPER" and not self.cfg["reviewer"]["active"]:
            return [(tier, "pinkb"), ("  ! off: nobody checks the work", "orangeb")]
        lead = self.cfg["engineering-lead"]["active"]
        who = "the chief" if self.cfg[CHIEF]["active"] else "the session"
        work = f"  ▼ {who} hands out {'the tasks of the lead' if lead else 'the tasks'}"
        return [(tier, "pinkb"), ({"WORKER": work, "GATEKEEPER": "  ▼ checks the result"}.get(tier, ""), "comment")]

    def _last(self) -> Line:
        if self.app.v.msg or self.bad:
            return [(self.app.v.msg or self.bad, "yel")]
        names = [label for kind, label in FLOW if self.cfg[kind]["active"]]
        text = " > ".join(names).replace("Researcher > Builder", "Researcher/Builder")
        alone = "   Dr. Eggbot: only when you ask" if self.cfg["eggbot"]["active"] and self.roomy else ""
        return [(text or "nobody is in the flow", "cyan"), (alone, "comment")]

    def _details(self, c: wb._Canvas, y: int, stop: int, x: int, end: int) -> None:
        own, room = self.cfg[self.kind], max(1, (stop - y - 4) // 2)
        usable, others = self._models()
        rows: list[Line] = [[("models      ", "purple"), *usable], [(" " * 12, ""), *others]]
        rows.append([("tools       ", "purple"), (limits(self.kind), "")])
        if room > 2:
            rows.append([])
        for field in ("prompt", "constraints"):
            lines = [ln for t in own[field].split("\n") for ln in wb._panel_rows(wb.Panel("", [clean(t)], ""), end - x - 12)]
            if len(lines) > room:
                lines = [*lines[: room - 1], clip(lines[room - 1], end - x - 15).rstrip(" .") + "..."]
            rows += [[(f"{field if i == 0 else '':<12}", "purple"), (ln, "")] for i, ln in enumerate(lines)]
        for i, row in enumerate(rows[: stop - y]):
            c.put(y + i, x, row, end)

    def _models(self) -> tuple[Line, Line]:
        """Those that can be chosen, and those of the other CLIs."""
        known = models(self.app.m.backends)
        usable: Line = [(f"{m}  ", "cyanb" if m == self.cfg[self.kind]["model"] else "") for m, _ in known[: len(MODELS)]]
        if known[0][1]:
            usable.append((clip(known[0][1], 60), "orange"))
        others = known[len(MODELS) :]
        return usable, [(f"{', '.join(m for m, _ in others)}: {others[0][1]}", "comment")] if others else []

    def _editor(self, c: wb._Canvas) -> None:
        v = self.app.v
        self._box(c, [("EDIT  ", "purpleb"), (TEAM[self.kind][0], "bold")], ["Tab prompt/constraints", "Enter new line", "Esc done"])
        inner = c.h - 5  # without the borders and two labels
        small = max(2, inner // 3)
        y, width = 2, c.w - 4
        for field in ("prompt", "constraints"):
            me = field == self.field
            text = v.buf if me else self.cfg[self.kind][field]
            label = "SYSTEM PROMPT" if field == "prompt" else "HARD CONSTRAINTS"
            head: Line = [(label, "pinkb" if me else "comment")]
            if me:
                head += [(f"  {len(text)}/{LIMIT}", "comment"), (f"  {v.msg}", "yel")]
            c.put(y, 2, head, c.w - 2)
            size = inner - small if me else small
            rows, row, col = wb._input_rows(text, v.pos if me else 0, width - 1)
            first = max(0, min(row - size + 1, len(rows) - size)) if me else 0
            for i, ln in enumerate(rows[first : first + size]):
                c.put(y + 1 + i, 2, [(ln, "" if me else "comment")], c.w - 2)
            if me:
                v.cursor = (y + 1 + row - first, min(2 + col, c.w - 3))
            y += 1 + size
