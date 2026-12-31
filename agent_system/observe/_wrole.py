"""Plain words for what an agent is and what it does, by fixed rules (no model call). Pure functions."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

# agent types that say nothing about the job
VAGUE = (
    "", "main", "general-purpose", "sub-agent", "subagent", "claude", "codex", "opencode", "agent", "default", "unknown", "fork",
    "worker",
)  # fmt: skip
# the roles of the team, in the order of the tiers: agent type -> (name, tier)
TEAM = {
    "eggbot": ("Dr. Eggbot", "MANAGEMENT"),
    "chief-of-staff": ("Chief of Staff", "MANAGEMENT"),
    "engineering-lead": ("Engineering Lead", "MANAGEMENT"),
    "researcher": ("Researcher", "WORKER"),
    "builder": ("Engineer / Builder", "WORKER"),
    "reviewer": ("Independent Reviewer", "GATEKEEPER"),
}
# the same where there is little room
SHORT = {
    "eggbot": "Eggbot",
    "chief-of-staff": "CoS",
    "engineering-lead": "Eng Lead",
    "researcher": "Researcher",
    "builder": "Builder",
    "reviewer": "QA Reviewer",
}
TIERS = dict(TEAM.values())  # name -> tier
SUPERVISOR = "Supervisor"  # no role of the team: no agent type and no message leads to its heading
GROUPS = (SUPERVISOR, *TIERS, "other")  # headings of the board
_HEADING = {
    **{kind: name for kind, (name, _) in TEAM.items()},
    **dict.fromkeys(("lead", "orchestrator"), "Chief of Staff"),
    "planner": "Engineering Lead",
    **dict.fromkeys(("searcher", "debugger"), "Researcher"),
    **dict.fromkeys(("coder", "docs"), "Engineer / Builder"),
    "tester": "Independent Reviewer",
}
_ALIAS = {  # other names of a role, in lower case with " " for "-", "_" and "."
    "engineering lead": "engineering-lead",
    "eng lead": "engineering-lead",
    "chief of staff": "chief-of-staff",
    "qa reviewer": "reviewer",
    "qa review": "reviewer",
    "dr eggbot": "eggbot",
    "researcher": "researcher",
    "builder": "builder",
}
_WORDS = (  # in this order: the first word of the text that is found decides
    ("eggbot", r"eggbot"),
    ("debugger", r"debug\w*|diagnos\w*|root cause"),
    ("reviewer", r"review\w*|audit\w*|verif(?:y|ies|ication)|validat\w*"),
    ("planner", r"plan(?:s|ning|ner)?|design\w*|architect\w*|scop(?:e|es|ing)"),
    ("tester", r"test(?:s|ing|er)?|pytest|qa"),
    ("docs", r"docs?|document(?:s|ing|ation)?|readme|changelog"),
    ("searcher", r"search\w*|find|explor\w*|locat\w*|investigat\w*|research\w*|map|read|analy[sz]\w*|inspect\w*|trac(?:e|es|ing)"
     r"|gather\w*|examin\w*|scan\w*"),
    ("orchestrator", r"orchestrat\w*|delegat\w*|coordinat\w*"),
    (
        "coder",
        r"implement\w*|fix\w*|write|writing|add|adding|build\w*|refactor\w*|cod(?:e|er|ing)|edit\w*|creat\w*|updat\w*"
        r"|port(?:s|ing)?|migrat\w*|chang\w*|remov\w*|delet\w*|renam\w*|replac\w*|appl(?:y|ies|ying)|patch\w*",
    ),
)
_TEST = re.compile(r"\b(pytest|unittest|jest|vitest|(npm|yarn|pnpm|cargo|go|make|dotnet)\s+(run\s+)?test)\b")
_DOC = re.compile(r"\.(md|rst|adoc)\b", re.I)
# -- shell commands --
_SETUP = ("cd", "export", "source", ".", "sleep", "set", "unset", "umask")  # these only prepare the command
_PREFIX = ("timeout", "nohup", "setsid", "time", "sudo", "env")  # these run the command that follows them
_SCRIPT = ("for", "while", "until", "if", "case", "select", "function", "{", "(", "[", "[[")
_ASSIGN = re.compile(r"\w+(?:\[[^\]]*\])?\+?=")
_DURATION = re.compile(r"\d+(?:\.\d+)?[smhd]?")
_REDIRECT = re.compile(r"&>>?|\d*(?:<<<|<<-?|<>|[<>]&|>>|>\||[<>](?!\())")
_NO_RUN = ("--version", "-V", "--help", "-h", "--collect-only", "--co")  # with these a test program runs no test
_CUT = 200  # callers pass this much of a command, so the last word of a longer one may be incomplete
_SHELL = ("bash", "shell", "powershell", "command", "exec_command", "mcp__agent-top-box__shell")
_EDIT = ("edit", "write", "multiedit", "notebookedit", "apply_patch", "patch", "file change")
_LOOK = ("read", "grep", "glob", "search", "ls", "list", "view", "notebookread")
_AGENT = ("agent", "task", "spawn_agent", "spawnagent")


def _tool(name: str) -> str:
    return name.removeprefix("↳ ").lower()


def _word(text: str) -> str:
    """The first word of the text that names a role: "fix the failing test" is a coder. "" if there is none."""
    found = [(m.start(), i, word) for i, (word, pat) in enumerate(_WORDS) if (m := re.search(rf"\b(?:{pat})\b", text.lower()))]
    return min(found)[2] if found else ""


def _alias(name: str) -> str:
    """The agent type that another name of a role stands for; "" if it is none."""
    return _ALIAS.get(" ".join(re.sub(r"[-_.]", " ", name.lower()).split()), "")


def group(role: str) -> str:
    """The heading a role stands under."""
    return _HEADING.get(role) or _HEADING.get(_alias(role) or _word(role), "other")


def short(heading: str) -> str:
    return next((SHORT[kind] for kind, (name, _) in TEAM.items() if name == heading), heading)


def role(agent_type: str, desc: str, tools: Sequence[tuple[str, str]] = ()) -> str:
    """coder, tester, searcher, planner, reviewer, docs, debugger, orchestrator or helper; an unknown custom type as it is."""
    kind = agent_type.strip().lower()
    if "eggbot" in kind:
        return "eggbot"
    if "review" in kind:
        return "reviewer"
    kind = re.sub(r"^worker-(opus|sonnet|haiku|fable)$", "worker", kind)  # a model tier, not a job
    known = _alias(kind) or {"explore": "searcher", "plan": "planner"}.get(kind)
    if known:
        return known
    if kind not in VAGUE:
        return agent_type.strip()
    return _word(desc) or _from_tools(tools)


def _from_tools(tools: Sequence[tuple[str, str]]) -> str:
    score: dict[str, int] = {}
    for name, detail in tools[-20:]:
        t = _tool(name)
        if t in _SHELL and _TEST.search(detail):
            word = "tester"
        elif t in _EDIT:
            word = "docs" if _DOC.search(detail) else "coder"
        elif t in _AGENT:
            word = "orchestrator"
        elif t in _LOOK:
            word = "searcher"
        else:
            continue
        score[word] = score.get(word, 0) + 1
    for word in ("orchestrator", "tester", "coder", "docs"):  # one such call says more than any amount of reading
        if word in score:
            return word
    return "searcher" if score else "helper"


def _base(path: str) -> str:
    return re.split(r"[\\/]", path.rstrip("\\/"))[-1]


class _Word(NamedTuple):
    raw: str  # as written, quotes included; "" for the target of a redirection
    plain: bool = True  # no quote, escape or substitution in it, and not cut: it may be shown


def _group_end(text: str, i: int) -> int:
    """The end of the quotes, substitution or parentheses that open at i; the end of the text if they are not closed."""
    stack: list[str] = []
    while i < len(text):
        c, top = text[i], stack[-1] if stack else ""
        two = text[i : i + 2]
        if c == "\\" and top != "'":
            i += 2
            continue
        if c == top[-1:]:
            stack.pop()
        elif top not in ("'", "$'"):
            if two in ("$(", "${", "<(", ">(") or (two == "$'" and top != '"'):
                stack.append({"(": ")", "{": "}", "'": "$'"}[two[1]])
                i += 1
            elif c in '"`' or (c == "'" and top not in ('"', "}")):
                stack.append(c)
            elif c == "(" and top in ("", ")"):
                stack.append(")")
        i += 1
        if not stack:
            return i
    return len(text)


def _word_end(text: str, i: int) -> tuple[int, bool]:
    """Where the word that starts at i ends, and whether it is plain."""
    plain = True
    while i < len(text):
        if text.startswith("()", i) and text[i - 1] != "=":
            break  # a function: its name ends here
        if text[i] in "'\"`(" or text[i : i + 2] in ("$(", "${", "$'", "<(", ">("):
            i, plain = _group_end(text, i), False
        elif text[i] in " \t\r\n;|&<>)":
            break
        elif text[i] == "\\" and text[i + 1 : i + 2] in tuple(" \t\n;|&<>()'\"`$#\\"):
            i, plain = i + 2, False
        else:
            i += 1
    return min(i, len(text)), plain


def _after_heredocs(text: str, i: int, ends: list[tuple[str, bool]]) -> int:
    """i is the start of a line: skip the bodies of the heredocs that the line before it opened."""
    for end, tabs in ends:
        while i < len(text):
            stop = text.find("\n", i)
            stop = len(text) if stop < 0 else stop
            line = text[i:stop]
            i = stop + 1
            if (line.lstrip("\t") if tabs else line) == end:
                break
    return i


def _commands(text: str) -> list[tuple[str, list[_Word]]]:
    """The commands of a shell line, each with the separator before it. One pass; unclosed quotes run to the end."""
    found: list[tuple[str, list[_Word]]] = [("", [])]
    heredocs: list[tuple[str, bool]] = []
    redirect, i = "", 0
    while i < len(text):
        c, words = text[i], found[-1][1]
        if c in " \t\r)":
            i += 1
        elif text.startswith("\\\n", i):
            i += 2
        elif c == "#":
            i = text.find("\n", i)
            if i < 0:
                break
        elif m := _REDIRECT.match(text, i):
            redirect, i = m.group(), m.end()
        elif c in ";|&\n":
            i += 2 if text[i : i + 2] in ("||", "&&", "|&", ";;") else 1
            if words:
                found.append(("||" if text[i - 2 : i] == "||" else c, []))
            if c == "\n":
                i, heredocs = _after_heredocs(text, i, heredocs), []
            redirect = ""
        elif c == "(" and (not words or text.startswith("()", i)):  # a subshell or a function
            words.append(_Word("("))
            i += 1
        else:
            end, plain = _word_end(text, i)
            if redirect:
                words.append(_Word("", False))
                if redirect.lstrip("0123456789") in ("<<", "<<-"):
                    heredocs.append((re.sub(r"[\\'\"]", "", text[i:end]), redirect.endswith("-")))
            else:
                words.append(_Word(text[i:end], plain and not (end == len(text) >= _CUT)))
            redirect, i = "", end
    return [f for f in found if f[1]]


def _unwrapped(words: list[_Word]) -> list[_Word]:
    """The command without assignments and wrappers; only the wrapper if its options hide where the command starts."""
    wrapper, i = "", 0
    while i < len(words):
        w = words[i]
        if w.raw in ("", "!") or _ASSIGN.match(w.raw):
            i += 1
            continue
        if wrapper and w.raw.startswith("-"):
            break
        if not w.plain or _base(w.raw) not in _PREFIX:
            return words[i:]
        wrapper, i = _base(w.raw), i + 1
        if wrapper == "timeout":
            if i == len(words) or not _DURATION.fullmatch(words[i].raw):
                break
            i += 1
    return [_Word(wrapper)] if wrapper else []


def _is_test(name: str, words: list[_Word]) -> bool:
    args = [w.raw if w.plain else "" for w in words[1:]]
    if any(a in _NO_RUN for a in args):
        return False
    if re.fullmatch(r"python[\d.]*|py", name):
        return args[:1] == ["-m"] and args[1:2] in (["pytest"], ["unittest"])
    if name in ("npm", "yarn", "pnpm", "cargo", "go", "make", "dotnet"):
        what = "".join((args[1:] if args[:1] == ["run"] else args)[:1])
        return what == "test" or what.startswith("test:")
    return name in ("pytest", "jest", "vitest")


def _short(text: str) -> str:
    return text if len(text) <= 40 else text[:40] + "…"


def _program(command: str) -> str:
    """Program and first argument of the first command that does something. Nothing quoted and no assigned value."""
    waits, commands = False, _commands(command)
    for n, (before, all_words) in enumerate(commands):
        words = _unwrapped(all_words)
        if any(w.raw == "(" for w in words[:2]) or (words and words[0].raw in _SCRIPT):
            return "running a script"
        if not words or words[0].raw in _SETUP or before in ("||", "|"):  # the last: it depends on setup that was skipped
            waits = waits or (bool(words) and words[0].raw == "sleep")
            continue
        more = " and more" if n + 1 < len(commands) else ""
        name = _base(words[0].raw)
        if not words[0].plain or not name or name.startswith("$") or "=" in words[0].raw:
            return "running a command" + more
        if _is_test(name, words):
            return "running tests" + more
        first = words[1] if len(words) > 1 else _Word("")
        url_login = "://" in first.raw and "@" in first.raw
        shown = first.plain and first.raw and first.raw[0] != "-" and "=" not in first.raw and not url_login
        return f"running {_short(name)}{' ' + _short(first.raw) if shown else ''}{more}"
    return "waiting" if waits else "running a command"


def now(tool: str, detail: str, said: str = "") -> str:
    """One tool call in plain words. `said`: how the agent itself described a shell command."""
    t, what = _tool(tool), detail.strip().split("\n")[0].strip()
    if t in _SHELL:
        if said.strip():
            return said.strip().split("\n")[0]
        return _program(detail)
    if t in _EDIT:
        return f"editing {_base(what)}" if what else "editing a file"
    if t in ("read", "notebookread", "view"):
        return f"reading {_base(what)}" if what else "reading a file"
    if t in ("grep", "glob", "search"):
        return f"searching for '{what[:40]}'" if what else "searching"
    if t in ("ls", "list"):
        return "listing files"
    if t in _AGENT:
        return f"starting a helper: {what[:40]}" if what else "starting a helper"
    if t in ("webfetch", "web_fetch", "websearch", "web_search"):
        return f"looking up {what[:40]}" if what else "looking something up"
    if t == "askuserquestion":
        return "asking you a question"
    if t == "subagenthandback":
        return "reporting back"
    if t == "sendmessage":
        return "writing to another agent"
    name = tool.removeprefix("↳ ")
    if name.startswith("mcp__") and name.count("__") > 1:
        _, server, name = name.split("__", 2)
        return f"using {name} of {server}"
    return f"using {name}" if name else ""
