"""Plain words for what an agent is and what it does, by fixed rules (no model call). Pure functions."""

from __future__ import annotations

import re
from collections.abc import Sequence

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
TIERS = dict(TEAM.values())  # name -> tier
GROUPS = (*TIERS, "other")  # headings of the board
_HEADING = {
    **{kind: name for kind, (name, _) in TEAM.items()},
    **dict.fromkeys(("lead", "orchestrator"), "Chief of Staff"),
    "planner": "Engineering Lead",
    **dict.fromkeys(("searcher", "debugger"), "Researcher"),
    **dict.fromkeys(("coder", "docs"), "Engineer / Builder"),
    "tester": "Independent Reviewer",
}
_WORDS = (  # in this order: the first word of the text that is found decides
    ("debugger", r"debug\w*|diagnos\w*|root cause"),
    ("reviewer", r"review\w*|audit\w*|verif(?:y|ies|ication)"),
    ("planner", r"plan(?:s|ning|ner)?|design\w*|architect\w*"),
    ("tester", r"test(?:s|ing|er)?|pytest|qa"),
    ("docs", r"docs?|document(?:s|ing|ation)?|readme|changelog"),
    ("searcher", r"search\w*|find|explor\w*|locat\w*|investigat\w*|research\w*|map|read"),
    ("orchestrator", r"orchestrat\w*|delegat\w*|coordinat\w*"),
    (
        "coder",
        r"implement\w*|fix\w*|write|writing|add|adding|build\w*|refactor\w*|cod(?:e|er|ing)|edit\w*|creat\w*|updat\w*"
        r"|port(?:s|ing)?|migrat\w*",
    ),
)
_TEST = re.compile(r"\b(pytest|unittest|jest|vitest|(npm|yarn|pnpm|cargo|go|make|dotnet)\s+(run\s+)?test)\b")
_DOC = re.compile(r"\.(md|rst|adoc)\b", re.I)
# parts of a command that only prepare it: a comment, or one of these up to the next separator
_VALUE = r"""(?:"[^"]*"|'[^']*'|\$\([^)]*\)|\$(?!\()|[^\s;&|"'$])*"""
_SET = rf"\w+={_VALUE}"
_SETUP = re.compile(
    r"^(?:\s*(?:#[^\n]*(?:\n|$)|(?:(?:cd|export|source|\.|sleep|set|unset|umask)(?![\w./=-])[^;&|\n]*"
    rf"|{_SET}(?:[ \t]+{_SET})*[ \t]*)(?:&&|;|\n|$)))+"
)
_PREFIX = re.compile(rf"^\s*(?:{_SET}\s+|(?:timeout|nohup|setsid|time|sudo|env)\s+(?:-\S+\s+)*(?:\d+[smhd]?\s+)*)*")
_TOKEN = re.compile(r"""(?:"[^"]*"|'[^']*'|[^\s"'])+""")
_SEPARATOR = re.compile(r"[;|\n]|&&")
_SHELL = ("bash", "shell", "powershell", "command", "exec_command")
_EDIT = ("edit", "write", "multiedit", "notebookedit", "apply_patch", "patch", "file change")
_LOOK = ("read", "grep", "glob", "search", "ls", "list", "view", "notebookread")
_AGENT = ("agent", "task", "spawn_agent", "spawnagent")


def _tool(name: str) -> str:
    return name.removeprefix("↳ ").lower()


def _word(text: str) -> str:
    """The first word of the text that names a role: "fix the failing test" is a coder. "" if there is none."""
    found = [(m.start(), i, word) for i, (word, pat) in enumerate(_WORDS) if (m := re.search(rf"\b(?:{pat})\b", text.lower()))]
    return min(found)[2] if found else ""


def group(role: str) -> str:
    """The heading a role stands under."""
    return _HEADING.get(role) or _HEADING.get(_word(role), "other")


def role(agent_type: str, desc: str, tools: Sequence[tuple[str, str]] = ()) -> str:
    """coder, tester, searcher, planner, reviewer, docs, debugger, orchestrator or helper; an unknown custom type as it is."""
    kind = agent_type.strip().lower()
    if "review" in kind:
        return "reviewer"
    kind = re.sub(r"^worker-(opus|sonnet|haiku|fable)$", "worker", kind)  # a model tier, not a job
    known = {"explore": "searcher", "plan": "planner"}.get(kind)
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


def _program(command: str) -> str:
    """Program and first argument of the first command that does something."""
    rest = _SETUP.sub("", command)
    words = _TOKEN.findall(_SEPARATOR.split(_PREFIX.sub("", rest), maxsplit=1)[0])
    if not words:
        return "waiting" if re.search(r"\bsleep\b", command) else "running a command"
    if words[0] in ("for", "while", "until", "if", "case", "{", "(", "[", "[["):
        return "running a script"
    first = next((w for w in words[1:] if w[0] not in "-<>&012"), "")
    return f"running {_base(words[0])} {first[:40]}".rstrip()


def now(tool: str, detail: str, said: str = "") -> str:
    """One tool call in plain words. `said`: how the agent itself described a shell command."""
    t, what = _tool(tool), detail.strip().split("\n")[0].strip()
    if t in _SHELL:
        if said.strip():
            return said.strip().split("\n")[0]
        return "running tests" if _TEST.search(what) else _program(detail)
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
