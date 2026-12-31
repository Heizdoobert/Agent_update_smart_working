"""AGENT HUB, the window of agent-top: platforms and roles, the work in the middle, the binding of a role, the text box.

`draw` turns the app's data into draw ops, with the parts of `_winboard`; `Hub` holds which panel has the keys and what
the background threads found on this PC. No curses here, and nothing is run on the screen's thread.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import json
import os
import re
import shutil
import string
import subprocess
import tempfile
import threading
import time
import urllib.request
from collections import Counter
from collections.abc import Callable, Sequence
from functools import lru_cache
from typing import Any

from agent_system.observe import _winboard as wb
from agent_system.observe import _wmap, _wpool, _wsuper, _wteam, _wtree, chat, redact
from agent_system.observe._winlive import Driver, Live
from agent_system.observe._wintui import BAD, BUSY, GOOD, NEEDS, OF_STATE, ROLE
from agent_system.observe._wplaybook import PROTOCOL
from agent_system.observe._wrole import SHORT, SUPERVISOR, TEAM
from agent_system.observe.chat import Line, clean, clip, wid

PIPELINE = (
    (_wteam.CHIEF, "CoS", "cos"),
    ("engineering-lead", "Lead", "lead"),
    ("builder", "Build", "build"),
    ("reviewer", "QA", "qa"),
)
KINDS = tuple(SHORT)
ADD = "+"  # the last row of the Supervisors
# why BINDING does not open these for a Supervisor: it is no role of the team
FIXED = "fixed by agent-top: it only talks and writes briefs"
SHOWN = 3  # rows of Supervisors at most, then the list scrolls
# who has the keys; "input" is the text box and, while it is empty, the list above it
AREAS = ("input", "platforms", "supervisor", "roles", "tabs", "binding", "gate")
TABS = ("Flow", "Diff/Term", "QA Trace", "Kanban")
ROWS = {
    "switch": "on or off",
    "tree": "own git worktree",
    "best": "recommended models for all",
    "start": "start a conversation with the team",
}
# (sign, style) of a role's state, the same on top and in the list
BADGES = {  # the single keys as they are named under PROOF and in the status line
    "Y": "[Y] Confirm & Pass",
    "R": "[R] Re-run",
    "N": "[N] Flag PIP",
    "D": "[D] Full Diff",
    "1": "[1] Chat",
    "2": "[2] Diff",
    "0": "[0] Global Flow",
    "E": "[E] Prompt",
    "X": "[X] Reset",
}
SIGNS = {
    "idle": ("○", "dim"),
    "running": ("◐", BUSY),
    "done": ("✓", GOOD),
    "needs": ("◈", NEEDS),
    "failed": ("✖", BAD),
}
# tokens that fit in the context of a model, as claude 2.1.356 itself says (/context and modelUsage, 2026-12-23).
# What a CLI reports for a conversation goes before this; a model that is not here has no bar.
WINDOWS = {"claude-opus-5-6": 1_000_000, "claude-sonnet-5-6": 1_000_000, "claude-haiku-5-5": 1_000_000}
# the same width each, for a terminal that may not have the signs
ASCII = str.maketrans(
    {"●": "*", "○": "o", "◐": "%", "◓": "%", "◑": "%", "◒": "%", "◈": "#", "✔": "+", "✖": "x", "▶": ">", "❯": ">", "•": "-", "·": "-"}
    | {"▒": "#", "░": ".", "⚙": "*", "─": "-", "│": "|", "├": "|", "└": "`", "┌": "+", "┐": "+", "┘": "+", "╭": "+", "╮": "+"}
    | {"╰": "+", "╯": "+", "▲": "^", "▼": "v", "…": "~", "⇧": "S", "↑": "^", "↓": "v", "←": "<", "→": ">", "⚡": "# "}
    | {"📁": "[]", "➔": ">", "—": "-", "✓": "+", "▓": "#"}
    | {"↳": ">", "␍": "<", "␛": "^", "┤": "|", "┬": "+", "┴": "+", "┼": "+", "◆": "#", "▣": "#"}
)


# ---- what is on this PC ------------------------------------------------------


class Window(Driver):
    """A CLI that takes no messages here: only its own screen, in the pane."""

    def __init__(self, name: str, argv: list[str], leave: str) -> None:
        super().__init__(name)
        self.screen, self.leave, self.why = argv, leave, "it takes no messages here. Enter in PLATFORMS opens its own screen"

    def interactive(self, sid: str) -> list[str]:
        return self.screen


def blank(conv: chat.Conv) -> bool:
    """Nothing was said in it, as far as we know."""
    return all(i.kind == "note" for i in conv.items)


@dataclasses.dataclass
class Platform:
    name: str  # of the command
    label: str
    tag: str
    ok: bool | None = None  # None = still looking
    about: str = "checking"  # its version, or why it cannot be used


def _call(argv: list[str], cwd: str | None = None, secs: float = 20) -> tuple[int, str]:
    """(exit code, output) of a short command without input; -1 if it did not run."""
    path = shutil.which(argv[0])
    if not path:
        return -1, "not installed"
    # the folder says which repository it is, not a variable of the shell that agent-top was started from
    env = {k: v for k, v in os.environ.items() if k not in ("GH_REPO", "GIT_DIR", "GIT_WORK_TREE")}
    env |= {"GIT_OPTIONAL_LOCKS": "0", "GH_PROMPT_DISABLED": "1", "GIT_TERMINAL_PROMPT": "0", "NO_COLOR": "1"}
    try:
        p = subprocess.run([path, *argv[1:]], stdin=subprocess.DEVNULL, capture_output=True, timeout=secs, cwd=cwd, env=env)
    except (OSError, subprocess.TimeoutExpired) as e:
        return -1, type(e).__name__
    return p.returncode, (p.stdout or p.stderr).decode("utf-8", "replace")


def _version(name: str) -> str:
    """Its version, "" if it is not installed or does not start."""
    code, said = _call([name, "--version"])
    words = said.split("\n")[0].split() if code == 0 else []
    return next((clean(w.strip("(),v"))[:20] for w in words if w[:1].isdigit() or w[1:2].isdigit()), "installed" if code == 0 else "")


def _mcp_servers(cwd: str) -> int:
    names: set[str] = set()
    for path in (os.path.expanduser("~/.claude.json"), os.path.join(cwd, ".mcp.json")):
        try:
            with open(path, encoding="utf-8") as f:
                names |= set(json.load(f).get("mcpServers") or {})
        except (OSError, ValueError, AttributeError, TypeError):
            pass
    return len(names)


class Scan:
    """Looks in the background; the screen only reads the attributes."""

    def __init__(self, cwd: str) -> None:
        self.cwd = cwd
        self.claude = Platform("claude", "Claude Code", "CLI")
        self.codex = Platform("codex", "Codex CLI", "CLI")
        self.opencode = Platform("opencode", "OpenCode", "CLI")
        self.ollama = Platform("ollama", "Ollama", "GPU")
        self.agy = Platform("agy", "Antigravity", "CLI")
        self.cursor = Platform("cursor-agent", "Cursor Agent", "CLI")
        self.github = Platform("gh", "GitHub / MCP", "SYS")
        self.rows = [self.claude, self.ollama, self.codex, self.opencode, self.agy, self.cursor, self.github]
        self.models: list[str] = []  # of ollama
        self.gpu: int | None = None  # percent
        self.vram: tuple[int, int] | None = None  # MiB used, MiB of the card
        self.trees: int | None = None  # what `git worktree list` names, the main one too
        self.repo = self.branch = ""  # of the folder; "" = not known
        self.top = ""  # the root of its repository, "" without one
        self.dirty = False
        self._again = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def again(self) -> None:
        self._again.set()

    def _loop(self) -> None:
        for look in (self._clis, self._system):
            threading.Thread(target=look, daemon=True).start()
        while True:
            before = self.gpu, self.vram, self.ollama.ok, self.repo, self.branch, self.trees
            self._gpu()
            self._ollama()
            self._git()
            self.dirty |= before != (self.gpu, self.vram, self.ollama.ok, self.repo, self.branch, self.trees)
            if self._again.wait(5):
                self._again.clear()
                self._clis()
                self._system()

    def _clis(self) -> None:
        for p in (self.claude, self.codex, self.opencode, self.agy, self.cursor):
            version = _version(p.name)
            p.ok, p.about = bool(version), version or "not installed"
            self.dirty = True

    def _system(self) -> None:
        version, servers = _version("gh"), _mcp_servers(self.cwd)
        mcp = f"{servers} MCP server{'s' if servers != 1 else ''} set up"
        logged_in = bool(version) and _call(["gh", "auth", "status"])[0] == 0
        self.github.ok = logged_in
        self.github.about = f"gh {version}, {mcp}" if logged_in else f"gh is {'not logged in' if version else 'not installed'}; {mcp}"
        self.dirty = True

    def _git(self) -> None:
        cwd = self.cwd
        code, said = _call([*GIT, "rev-parse", "--show-toplevel", "--abbrev-ref", "HEAD"], cwd, secs=5)
        top, _, branch = said.strip().partition("\n")
        if code != 0:  # no repository: the folder is still the one that work is done in
            top, branch = "", ""
        name = "~" if cwd == os.path.expanduser("~") else os.path.basename(top or cwd) or cwd
        self.top, self.repo, self.branch = top, clean(name) if os.path.isdir(cwd) else "", clean(branch)
        code, said = _call([*GIT, "worktree", "list", "--porcelain"], cwd, secs=5)
        self.trees = sum(ln.startswith("worktree ") for ln in said.split("\n")) if code == 0 else None
        if cwd != self.cwd:  # asked after writing: the folder may change at any moment before
            self.top, self.repo, self.branch, self.trees = "", "", "", None

    def _gpu(self) -> None:
        code, said = _call(["nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"], secs=5)
        first = [v.strip() for v in said.strip().split("\n")[0].split(",")] if code == 0 else []  # of the first card
        self.gpu = int(first[0]) if first and first[0].isdecimal() else None
        self.vram = (int(first[1]), int(first[2])) if len(first) == 3 and first[1].isdecimal() and first[2].isdecimal() else None
        self.ollama.tag = "GPU" if self.gpu is not None else "CPU"

    def _ollama(self) -> None:
        p = self.ollama
        if not shutil.which("ollama"):
            p.ok, p.about = False, "not installed"
            return
        try:
            local = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # http_proxy is not for this PC
            with local.open("http://127.0.0.1:11434/api/tags", timeout=1) as r:
                names = [str(m["name"]) for m in json.loads(r.read(1 << 20))["models"]]
            self.models = sorted((n for n in names if n == clean(n) and n[:1].isalnum()), key=lambda n: "embed" in n)  # those cannot chat
            p.ok, p.about = True, f"{len(self.models)} models" if self.models else "no model yet. In a terminal: ollama pull NAME"
        except (OSError, ValueError, KeyError, TypeError):
            p.ok, p.about = False, "its server is off. In a terminal: ollama serve"


@dataclasses.dataclass
class Pull:
    """An open pull request whose checks have all finished."""

    folder: str
    repo: str  # [host/]owner/name
    number: int
    title: str
    sha: str
    base: str
    passed: int
    total: int
    skipped: int  # they say nothing, good or bad
    why: str  # it cannot be merged; "" = it can
    note: str = ""


# why GitHub would not merge it, by its mergeStateStatus; one that is not here is not known to be fine
BLOCKS = {
    "CLEAN": "",
    "HAS_HOOKS": "",
    "UNSTABLE": "",  # a check that is not required did not pass: the checks themselves say it
    "DRAFT": "",
    "DIRTY": "it has conflicts",
    "BEHIND": "its branch is behind the base branch",
    "BLOCKED": "a rule of the base branch is not met",
}


def _verdict(c: dict[str, Any]) -> str:
    """How a check ended, "" while it has not."""
    word = str(c.get("conclusion") or c.get("state") or "")
    return "" if (c.get("status") or "COMPLETED") != "COMPLETED" or word in ("PENDING", "EXPECTED") else word


def _latest(checks: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Without the runs that a re-run replaced. The same name in another workflow run (push and pull_request) is another check."""
    last: dict[tuple[str, ...], tuple[tuple[bool, str], dict[str, Any]]] = {}
    for c in checks:
        run = re.search(r"/actions/runs/(\d+)", str(c.get("detailsUrl") or ""))
        key = (str(c.get("name") or c.get("context")), str(c.get("workflowName") or ""), run[1] if run else "")
        when = (not _verdict(c), str(c.get("startedAt") or ""))  # one that has not started yet has no time
        if key not in last or when >= last[key][0]:
            last[key] = when, c
    return [c for _, c in last.values()]


def pull_of(d: dict[str, Any], folder: str) -> Pull | None:
    """What `gh pr view --json` says, None unless it is open and its checks have finished."""
    ends = [_verdict(c) for c in _latest(d.get("statusCheckRollup") or [])]
    sha = str(d["headRefOid"])
    where = re.fullmatch(r"https://([\w.:-]+)/([\w.-]+/[\w.-]+)/pull/\d+", str(d.get("url")))
    if not where:  # nobody could be told where it would be merged
        return None
    repo = where[2] if where[1] == "github.com" else f"{where[1]}/{where[2]}"
    if d.get("state") != "OPEN" or not ends or "" in ends or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        return None  # without a commit id `gh pr merge` would take any head
    passed, skipped = ends.count("SUCCESS"), ends.count("SKIPPED") + ends.count("NEUTRAL")
    words = {"FAILURE": "failed", "ERROR": "failed"}
    bad = Counter(words.get(e, clean(e.lower().replace("_", " "))) for e in ends if e not in ("SUCCESS", "SKIPPED", "NEUTRAL"))
    why = ["it is a draft"] if d.get("isDraft") else []
    if bad:
        why.append("checks: " + ", ".join(f"{n} {word}" for word, n in bad.items()))
    elif not passed:
        why.append("every check was skipped")
    review = {"CHANGES_REQUESTED": "a reviewer wants changes", "REVIEW_REQUIRED": "it needs a review"}.get(str(d.get("reviewDecision")))
    block = BLOCKS.get(str(d.get("mergeStateStatus")), "?")
    if d.get("mergeable") == "CONFLICTING":
        block = BLOCKS["DIRTY"]
    elif d.get("mergeable") != "MERGEABLE" or block == "?":
        block = "GitHub does not know yet whether it can be merged"
    if review:
        why.append(review)
    if block and not (review and block == BLOCKS["BLOCKED"]):  # the review is that rule
        why.append(block)
    base = clean(str(d["baseRefName"]))
    return Pull(folder, repo, int(d["number"]), clean(str(d.get("title"))), sha, base, passed, len(ends), skipped, " · ".join(why))


# no program that the folder's own settings could name is started for it: fsmonitor and hooks here, the others in `_git`
GIT = ("git", "--no-pager", "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}", "-c", "core.quotePath=false")
STATUS = ("status", "--porcelain", "--branch", "--untracked-files=normal", "--ignore-submodules=dirty")
DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--submodule=short", "--ignore-submodules=dirty")
FIELDS = "number,url,title,state,isDraft,headRefOid,baseRefName,mergeable,mergeStateStatus,reviewDecision,statusCheckRollup"
MOST = 5000  # lines of a diff
BYTES = 1 << 20  # of the output of one git command
LONG = 2000  # characters of one line
PATIENCE = 120.0  # seconds for one git command: a disk can be slow


class Repo:
    """The changes and the pull request of one folder at a time, read in the background."""

    def __init__(self) -> None:
        self.want, self.changes_too = "", False
        self.head: dict[str, str] = {}  # folder -> its branch and what is not in git yet, or why there is nothing
        self.changes: dict[str, tuple[str, ...]] = {}  # only of a folder that could be read
        self.reading = ("", 0.0)  # the folder that git works on, and since when
        self.shown = ""  # the folder on the screen
        self.pulls: dict[str, tuple[float, Pull | None]] = {}
        self.preview: tuple[int, list[str]] | None = None  # number, lines
        self.said = ""  # the end of a merge, for the person
        self.merging: Pull | None = None
        self.dirty = False
        self._wake = threading.Event()
        self._turn = threading.Event()  # the same for the changes: GitHub does not keep them waiting

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()
        threading.Thread(target=self._read_loop, daemon=True).start()

    def look(self, folder: str, changes: bool) -> None:
        if (folder, changes) != (self.want, self.changes_too):
            self.want, self.changes_too = folder, changes
            self._wake.set()
            self._turn.set()

    def pull(self, folder: str) -> Pull | None:
        return self.pulls.get(folder, (0.0, None))[1]

    def _loop(self) -> None:
        while True:
            folder = self.want
            if folder and time.monotonic() - self.pulls.get(folder, (-1e9, None))[0] > 60:
                self.read_pull(folder)
            self._wake.wait(3)
            self._wake.clear()

    def _read_loop(self) -> None:
        while True:
            self._turn.clear()
            folder, began = self.want, time.monotonic()
            if folder and self.changes_too:
                self.reading = folder, began
                try:
                    self.read_changes(folder)
                except (OSError, ValueError) as e:  # no room for a file in /tmp, or a folder name that cannot be one
                    self.head[folder], self.dirty = f"cannot be read: {_line(str(e))}", True
                self.reading = "", 0.0
            self._turn.wait(max(3, time.monotonic() - began))  # a slow disk gets a rest as long as the work was

    def _git(self, folder: str, *args: str) -> tuple[int, str]:
        """(exit code, output) of git in a folder; -1 if it did not run or not to its end, then the output says why.

        Given up when another folder is wanted. Enough output ends it too, with code 0."""
        path = shutil.which("git")
        if not path:
            return -1, "git is not installed"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith(("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"))}
        # nothing is written, and nothing fetched: a remote can name programs as well
        env |= {
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_ALLOW_PROTOCOL": "none",
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C.UTF-8",
        }
        off: list[str] = []
        if args[0] in ("status", "diff"):  # they run the filters of changed files, and only by name can those be turned off
            code, said = self._git(folder, "config", "-z", "--name-only", "--get-regexp", r"^filter\.")
            if code not in (0, 1) or len(said) >= BYTES // 4:
                return code or -1, said if code else "its git settings are too long"
            names = {k[7 : k.rindex(".")] for k in said.split("\0") if k.count(".") > 1}
            if any("=" in n for n in names):  # -c would take it for another name; the variables that can say it need git 2.31
                return -1, "not read: its git settings name a filter that cannot be turned off"
            for n in names:
                off += ["-c", f"filter.{n}.clean=", "-c", f"filter.{n}.process=", "-c", f"filter.{n}.required=false"]
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:  # not pipes: a git that hangs holds nobody here
            try:
                p = subprocess.Popen([path, *GIT[1:], *off, *args], stdin=subprocess.DEVNULL, stdout=out, stderr=err, cwd=folder, env=env)
            except OSError as e:
                return -1, "this folder is gone" if not os.path.isdir(folder) else f"git does not start here: {e.strerror}"
            end, why = time.monotonic() + PATIENCE, ""
            while p.poll() is None and not why:
                if self.want != folder:
                    why = "another folder is wanted"
                elif time.monotonic() > end:
                    why = f"git did not answer in {PATIENCE:.0f} s"
                elif os.fstat(out.fileno()).st_size > BYTES:
                    break
                else:
                    time.sleep(0.02)
            code = p.returncode
            if p.returncode is None:
                p.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    p.wait(1)
                code = -1 if why else 0
            for f in (out, err):
                f.seek(0)
            said = os.fsdecode(out.read(BYTES)) if args[0] == "config" else out.read(BYTES).decode("utf-8", "replace")
            return code, why or said or ("" if code == 0 else err.read(4096).decode("utf-8", "replace"))

    def _fork(self, folder: str) -> str:
        """The commit at which the branch of a worktree left that of the main folder, "" if git does not say."""
        code, said = self._git(folder, "worktree", "list", "--porcelain")
        first = said.split("\n\n")[0].split("\n")  # the main folder comes first
        main = next((ln[5:] for ln in first if ln.startswith("HEAD ")), "")
        if code or not main:
            return ""
        code, said = self._git(folder, "merge-base", "HEAD", main)
        return "" if code else said.strip()

    def read_changes(self, folder: str) -> None:
        code, status = self._git(folder, *STATUS)
        lines: list[str] | None = None
        if code:
            head = "not a git folder" if "not a git repository" in status else _line(status).removeprefix("fatal: ")
        else:
            first, *rest = status.rstrip("\n").split("\n")
            new = [ln[3:] for ln in rest if ln.startswith("??")]
            branch, base = first.removeprefix("## "), "HEAD"
            if branch == "HEAD (no branch)":
                branch = f"detached at {self._git(folder, 'rev-parse', '--short', 'HEAD')[1].strip()}"
            elif branch.startswith("No commits yet on "):  # compared with the empty tree, which each hash function names differently
                base = self._git(folder, "hash-object", "-t", "tree", "--stdin")[1].strip()
            head = f"{branch} · {len(rest) - len(new)} changed, {len(new)} new"
            fork = self._fork(folder) if base == "HEAD" and _wtree.note(folder) else ""
            if fork:  # a role commits its work: against HEAD that would be gone
                base, head = fork, f"{head} · diff from {fork[:7]}"
            lines = [f"new file  {redact.mask_text(n)}" for n in new[:20]]
            lines += [f"new file  … and {len(new) - 20} more"] if len(new) > 20 else []
            if fork or len(rest) > len(new):
                if folder not in self.changes:
                    self.head[folder], self.dirty = redact.mask_text(head), True
                code, diff = self._git(folder, *DIFF, base, "--")
                if code:
                    head += f" · no diff: {_line(diff).removeprefix('fatal: ')}"
                    lines = None
                else:
                    text = mask_lines(diff.rstrip("\n"))
                    lines += text[:MOST]
                    if len(text) > MOST or len(diff.encode()) >= BYTES:
                        lines.append("… the diff is longer: the rest is not shown")
        if self.want != folder:
            return
        head = redact.mask_text(head)
        got = None if lines is None else tuple(lines)
        if got is None and code == -1:  # a slow moment: what was read before stays
            got = self.changes.get(folder)
        if (head, got) != (self.head.get(folder), self.changes.get(folder)):
            self.changes.pop(folder, None)
            self.head[folder], self.dirty = head, True
            if got is not None:
                self.changes[folder] = got
                for old in list(self.changes)[:-8]:
                    self.changes.pop(old, None)
                    self.head.pop(old, None)

    def read_pull(self, folder: str) -> None:
        self.pulls[folder], self.dirty = (time.monotonic(), self._pull(folder)), True

    def _pull(self, folder: str) -> Pull | None:
        code, branch = _call([*GIT, "rev-parse", "--abbrev-ref", "HEAD"], folder)
        if code or branch.strip() in ("HEAD", "main", "master"):
            return None
        code, said = _call(["gh", "pr", "view", "--json", FIELDS], folder, 30)
        try:
            got = pull_of(json.loads(said), folder) if code == 0 else None
        except (ValueError, KeyError, TypeError, AttributeError):
            return None
        if got and _call([*GIT, "rev-parse", "HEAD"], folder)[1].strip() != got.sha:
            got.note = "this folder is not at its last commit"
        return got

    def show(self, p: Pull) -> None:
        mine = self.preview = p.number, ["loading…"]

        def work() -> None:
            code, said = _call(["gh", "pr", "diff", str(p.number), "--repo", p.repo], p.folder, 60)
            if self.preview is mine:  # else it was closed, or another one was asked for
                self.preview = p.number, mask_lines(said)[:MOST] if code == 0 else [f"cannot be shown: {_line(said)}"]
                self.dirty = True

        threading.Thread(target=work, daemon=True).start()

    def merge(self, p: Pull) -> None:
        """Only from `Hub.char`, after the second confirmation. What was shown can be a minute old: it is read again first,
        and GitHub itself refuses if the head is another commit by then."""

        def work() -> None:
            now = self._pull(p.folder)
            if now != p:
                self.pulls[p.folder] = time.monotonic(), now
                self.said = f"PR #{p.number} is not merged: it changed since it was shown, look at it again"
            else:
                which = str(p.number), "--repo", p.repo
                code, said = _call(["gh", "pr", "merge", *which, "--merge", "--match-head-commit", p.sha], p.folder, 120)
                # it can also have gone to a merge queue, or be done although no answer came in time
                state = _call(["gh", "pr", "view", *which, "--json", "state", "--jq", ".state"], p.folder)[1].strip()
                if state == "MERGED":
                    self.said = f"PR #{p.number} is merged"
                elif code == 0:
                    self.said = f"PR #{p.number}: GitHub took the merge, but it is not done yet"
                else:
                    self.said = f"PR #{p.number} is not merged: {_line(said)}"
                self.pulls.pop(p.folder, None)
            self.merging, self.dirty = None, True
            self._wake.set()

        self.merging = p
        threading.Thread(target=work, daemon=True).start()


_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z ]{0,32}PRIVATE KEY-----|PuTTY-User-Key-File-\d:")
_KEY_END = re.compile(r"-----END [A-Z ]{0,32}PRIVATE KEY-----|Private-(?:MAC|Hash):.*")
_KEY_HEAD = re.compile(
    r"[-+ ]?\s*(?:(?:Proc-Type|DEK-Info|Encryption|Comment|Public-Lines|Private-Lines|Key-Derivation|Argon2-[A-Za-z]+): [^;(){}]*)?"
)
_BASE64 = string.ascii_letters + string.digits + "+/="
_KEY_DATA = re.compile(r"""[\s"'(]*([A-Za-z0-9+/=]+)(?:\\n)?[\s"'+,;)\\]*""")


def mask_lines(text: str) -> list[str]:
    """The lines of a diff without secrets. Each is masked by itself, and none is ever left out: a pattern that went on
    into the next lines would hide code from the person who is about to merge it."""
    lines, out, inside = text.split("\n"), [], False
    for i, ln in enumerate(lines):
        if _KEY_BEGIN.search(ln):
            inside = not _KEY_END.search(ln)
        elif inside:
            sign = ln[:1] if ln[:1] in ("+", "-", " ") else ""
            data = _KEY_DATA.fullmatch(ln, len(sign))
            # a line of a key is long; only its last one can be as short as a word of code
            last = i + 1 == len(lines) or lines[i + 1][:1] != ln[:1] or _KEY_END.search(lines[i + 1])
            if end := _KEY_END.search(ln):
                ln, inside = sign[: end.start()] + ln[len(sign) : end.start()].rstrip(_BASE64) + redact.REDACTED + ln[end.end() :], False
            elif data and (len(data[1]) >= 20 or last):
                ln = sign + redact.REDACTED
            else:
                inside = bool(_KEY_HEAD.fullmatch(ln))
        out.append(redact.mask_text(ln))
    return out


def _line(text: str) -> str:
    return redact.mask_text(clean(next((ln for ln in text.split("\n") if ln.strip()), "no reason given")))[:200]


# ---- the state of the window -------------------------------------------------


CONFIRM = (0.5, 20.0)  # seconds in which a question can be answered with yes: not at once, and not when it is forgotten
TOGETHER = "Enter ignored: it came together with other input"


@dataclasses.dataclass
class Confirm:
    """A question before something that cannot be taken back: No is chosen until an arrow moves to the other row."""

    lines: list[str]
    yes: str
    no: str  # said when it is not done
    holds: Callable[[], bool]  # still the same thing as the one on the screen
    run: Callable[[], None]
    asks: list[Any]  # requests for permission that were there before it: a new one ends it
    spare: str = ""  # one of `lines` that a low window goes without
    row: int = 0  # 0 = No
    drawn: bool = False  # as a whole, with this row chosen
    since: float | None = None  # when that was first so
    keep: str = "No"  # the name of row 0
    more: tuple[tuple[str, Callable[[], None]], ...] = ()  # the rows below `yes`
    centred: bool = False  # in the middle of the window, not over its bottom


class Hub:
    """Which panel has the keys, and what they do there. Whoever has them, letters and digits are text for the text box;
    after Esc on an empty box the next key is an action."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.area = "input"
        self.tab = 0
        self.kanban = False
        self.pool = False  # its results are shown in place of the list
        self.scroll = 0  # of the tabs 2 and 3
        self.platform = 0
        self.sup_shown = False  # the left panel of the last frame had the whole row of the Supervisor
        self.sup_at = ""  # the marked row of the Supervisors while they have the keys: a `tag`, or ADD
        self.role = KINDS.index("builder")  # whose binding is shown
        self.of_sup = ""  # the `tag` of the Supervisor that BINDING serves while it has the keys; "" = it serves the role
        self.only = False  # the middle shows that role alone
        self.face = 0  # of the chat of that role: 0 = Chat, 1 = Diff
        self.jump = True  # the diff of that chat is to start where its changed lines are on the screen
        self.acting = False  # Esc was pressed on an empty box: the next key may be one of `keys`
        self.pip: set[str] = set()  # kinds of roles that are flagged; only as long as this window
        self._mark = ("start", "")  # the marked entry of BINDING
        self.held = (("", ""), 0)  # the entry clicked there and the screen row it stood in: it stays under the mouse
        self.find = ""  # what was typed there: only the models with all its words are listed
        self.erased = False  # Backspace emptied it: the input method sends the whole syllable next, in one read
        self.scan, self.repo = Scan(app.v.cwd), Repo()
        self.cfg, self.bad, self.seen = _wteam.read()
        self.small = False  # the window is too small to show anything
        self.alone = False  # the key came by itself, not with other input
        self.gate: Pull | None = None  # as it was last drawn
        self.gate_job = ""  # that was selected then
        self.gate_row = 0
        self.most = 0  # `scroll` at the end of what tab 2 or 3 shows
        self.mark = ("", "", 0)  # QA Trace: the job, the command at the top of what is shown, and its line then

    @property
    def kind(self) -> str:
        return KINDS[self.role]

    @property
    def no_claude(self) -> str:
        """Why no session can be started with claude, "" if one can."""
        return str(getattr(self.app.m.backends.get("claude"), "why", "not installed") or "")

    def start(self) -> None:
        self.scan.start()
        self.repo.start()

    def pump(self) -> bool:
        if self.scan.cwd != self.app.v.cwd:  # another folder was chosen: what was read is not about it
            self.scan.cwd, self.scan.repo, self.scan.branch, self.scan.trees = self.app.v.cwd, "", "", None
            self.scan.top = ""
        dirty = self.scan.dirty or self.repo.dirty
        self.scan.dirty = self.repo.dirty = False
        if self.repo.said:
            self.app.v.msg, self.repo.said = self.repo.said, ""
        return dirty

    # -- the team --

    def save(self, cfg: _wteam.Config) -> bool:
        """Once: what `_wteam.save` refuses is said and not tried again."""
        v = self.app.v
        try:
            self.seen, moved = _wteam.save(cfg, self.seen)
        except (OSError, ValueError) as e:
            v.msg = f"not saved: {getattr(e, 'strerror', None) or e}".replace("reopen it", "/team reads it again")
            return False
        self.cfg, self.bad = {k: dict(own) for k, own in cfg.items()}, ""
        v.msg = f"saved; the old file is now {moved}" if moved else "saved: the next session with the team gets it (/start, playbook team)"
        return True

    def change(self, kind: str = "", **own: Any) -> bool:
        new = {k: {**old, **own} if k == (kind or self.kind) else old for k, old in self.cfg.items()}
        return self.save({k: {f: v for f, v in own.items() if f != "effort" or v} for k, own in new.items()})  # "" = default

    def show_team(self) -> None:
        self.cfg, self.bad, self.seen = _wteam.read()
        self.area, self.app.v.msg, self.find, self.of_sup = "binding", self.bad, "", ""

    def recommend(self) -> None:
        cfg = {k: dict(own) for k, own in self.cfg.items()}
        _wteam.recommend(cfg)
        new = [f"{SHORT[k]} {own['model']}" for k, own in cfg.items() if own["model"] != self.cfg[k]["model"]]
        if not new and not self.bad:
            self.app.v.msg = "every role has its recommended model already"
        elif self.save(cfg):
            self.app.v.msg += f"; recommended models: {', '.join(new) or 'no change'}"

    def _stale(self) -> bool:
        if self.bad or _wteam.read()[2] != self.seen:
            self.app.v.msg = (
                f"{self.bad}; the row for the recommended models saves them"
                if self.bad
                else "team.json changed on disk: /team reads it again"
            )
            return True
        return False

    def start_role(self) -> bool:
        """A conversation that has the role of BINDING itself, on its platform. The first message goes into the text box.
        False if it did not start; the status line says why."""
        app, v, own = self.app, self.app.v, self.cfg[self.kind]
        name = _wteam.platform(own)
        if self.kind == _wteam.CHIEF:  # it is the lead: with it the team starts
            return self.start_team()
        elif why := _wteam.refusal(self.kind, name, app.m.backends):
            v.msg = f"{_wteam.PLATFORMS[name]} cannot run this role: {why}"
        elif not self._stale():
            cfg, bad = _wteam.apart(self.cfg, v.cwd) if own.get("worktree") else (self.cfg, "")
            be, extra, roots = app.m.backends[name], _wteam.solo_args(cfg, self.kind), app.m.roots
            root = next((r for r in roots if r.duty and r.duty.kind == self.kind and blank(r) and not (r.sid or r.proc)), None)
            cwd = v.cwd
            if cfg[self.kind].get("worktree"):
                old = root.cwd if root else ""
                if old != cwd and _wtree.note(old) and _wpool.where(old) == _wpool.where(cwd) and os.path.isdir(old):
                    cwd = old  # nothing was said in it: it still has its own
                else:  # shortcut: the window waits for git, seconds in a very big repository
                    cwd, bad = _wtree.make(v.cwd, self.kind)
                if not cwd:  # never in the shared folder instead
                    v.msg = f"not started, no git worktree for it: {bad}"
                    return False
            if not root:
                root = Live(app.m.number(), be, cwd, extra, app.m.conv_event)
                roots.append(root)
            root.backend, root.extra, root.cwd, root.duty = be, extra, cwd, _wteam.duty(cfg, self.kind)
            root.egg = _wteam.egg(self.cfg) if self.kind != "eggbot" else None
            root.model, root.effort = own["model"], own.get("effort", "")
            v.only_run = self.only = False  # else its row may be hidden on the way back
            app.enter(root.id)
            v.msg = f"{TEAM[self.kind][0]} on {_wteam.PLATFORMS[name]} {own['model']}: type its task, Enter sends it"
            v.msg += _wteam.BEYOND.get(name, "")
            if none := _wteam.no_shell(cfg, [self.kind]):
                v.msg = f"{none}. {v.msg}"
            if said := f"in the git worktree {cwd}" if cwd != v.cwd else bad:
                v.msg = f"{said}. {v.msg}"
            return True
        return False

    def start_team(self) -> bool:
        app, v = self.app, self.app.v
        if self.no_claude:
            v.msg = f"claude is not available: {self.no_claude}"
            return False
        if self._stale():
            return False
        if not _wteam.launch_args(self.cfg):
            v.msg = "every role of the team is off: switch one on first"
            return False
        app.choice["claude"] = app.choice.get("claude", ("", ""))[0], _wteam.NAME
        v.target, v.sel, v.scroll, self.area = "claude", None, 0, "input"
        v.msg = "type the goal: a new claude conversation starts with the team"
        for kind, (name, _) in _wteam.away(self.cfg).items():
            if why := _wteam.refusal(kind, name, app.m.backends):
                v.msg = f"type the goal, but {SHORT[kind]} cannot work on {_wteam.PLATFORMS[name]} now: {why}"
        if none := _wteam.no_shell(self.cfg):
            v.msg = f"{none}. {v.msg}"
        return True

    def role_setup(self, kind: str) -> tuple[str, str, str]:
        """(model, effort, folder) of the newest conversation of that role, else what one would start with; "" folder =
        not known."""
        mine = [j for j in self.app.everyone() if j.conv and j.group == TEAM[kind][0]]
        if mine:
            conv = max(mine, key=lambda j: j.began).conv
            root = getattr(conv, "root", None)
            apart = root is not None and root.trees and _wteam.can_apart(kind)
            return wb.model_of(conv), conv.effort, "" if apart else str(conv.cwd)
        own = self.cfg[kind]
        return wb.short_model(str(own["model"])), str(own.get("effort", "")), "" if own.get("worktree") else self.app.v.cwd

    @property
    def bound(self) -> str | None:
        """The row of the Supervisors that BINDING serves ("" = none is there yet, or ADD); None = it serves a role."""
        if self.area == "supervisor":
            return self.sup_cursor()
        return self.of_sup if self.area == "binding" and self.of_sup else None

    def bound_sup(self) -> Any:
        tag = self.bound
        return next((s for s in open_sups(self.app) if s.tag == tag), None) if tag else None

    def bind_sup(self, sup: Any) -> None:
        """BINDING gets the keys, for that Supervisor."""
        self.area, self.of_sup, self.sup_at, self.find, self._mark = "binding", sup.tag, sup.tag, "", ("start", "")

    def click_binding(self, kind: str, text: str) -> None:
        """A click on an entry of BINDING. Without the keys it only gives them to BINDING and marks the entry; with them it
        is Enter on it. The entry is found by what it says: the list may be another one than the one that was drawn."""
        had = self.area == "binding"
        if not had:
            if sup := self.bound_sup():
                self.bind_sup(sup)
            elif self.bound is None:
                self.show_team()
        if any(e[:2] == (kind, text) for e in self.entries()):
            self._mark = (kind, text)
            rows = [y for y, _, _, hit in self.app.v.spots if hit == f"bind:{kind}:{text}"]
            self.held = (self._mark, min(rows))
            if had:
                self._enter()

    def _sup_entries(self, sup: Any) -> list[tuple[str, str, bool, str]]:
        effort = _sup_choice(sup)[1] or "default"
        found = [("find", "", False, ""), *(("model", m, m == self._sup_model(sup), "") for m in self.models() if self._found(m))]
        if self.find:
            return found
        return [
            ("start", "", False, ""),
            ("platform", f"{self.scan.claude.label} ({self.scan.claude.tag})", True, "a Supervisor runs on Claude only"),
            *found,
            *(("effort", e, e == effort, "") for e in ("default", *_wteam.EFFORTS)),
            ("constraints", "", False, FIXED),
            ("prompt", "", False, FIXED),
        ]

    def _sup_model(self, sup: Any) -> str:
        """The name in the list that its model is."""
        now = _sup_choice(sup)[0] or "default"
        return next((m for m in ("default", *_wteam.MODELS) if m in now), now)

    def entries(self) -> list[tuple[str, str, bool, str]]:
        """(kind, text, chosen, why it cannot be used) of what BINDING lets one choose."""
        if self.bound is not None:  # a Supervisor, or none where one was: never a role in its place
            sup = self.bound_sup()
            return self._sup_entries(sup) if sup else []
        own, scan = self.cfg[self.kind], self.scan
        name = _wteam.platform(own)
        out = [("start", "", False, "")]
        out += [("platform", f"{p.label} ({p.tag})", p.name == name, self._no_role(p)) for p in scan.rows if p is not scan.github]
        found = [("find", "", False, ""), *(("model", m, m == own["model"], "") for m in self.models() if self._found(m))]
        if self.find:  # the rest is back when the search is over
            return found
        out += found
        out += [("constraints", "", False, ""), ("prompt", "", False, ""), ("reset", "", False, "")]
        rows = [(key, text) for key, text in ROWS.items() if key != "tree" or _wteam.can_apart(self.kind)]
        return [*out, *(("team", text, False, self.no_claude if key == "start" else "") for key, text in rows)]

    def models(self) -> list[str]:
        if sup := self.bound_sup():
            names = ["default", *_wteam.MODELS]
            return ([] if self._sup_model(sup) in names else [self._sup_model(sup)]) + names
        own = self.cfg[self.kind]
        names = _wteam.models(_wteam.platform(own), self.app.m.backends)  # the chosen one is there also when the list is not
        return ([] if own["model"] in names else [own["model"]]) + names

    def _found(self, model: str) -> bool:
        return all(word in model.lower() for word in self.find.lower().split())

    def search(self, k: str) -> bool:
        """A typed character in BINDING looks for a model; False if it is text for the box at the bottom, or a command."""
        if self.area != "binding" or self.app.v.chat or (not self.find and k in "/@? "):
            return False
        self.erased = False
        self._look_for((self.find + k)[:100])
        return True

    def _look_for(self, text: str) -> None:
        """The first model found is marked, so that Enter takes it."""
        self.find = text
        found = [e[:2] for e in self.entries() if e[0] == "model" and (text or e[2])]
        self._mark = found[0] if found else ("find", "")

    def search_key(self, k: str) -> bool:
        """The keys that change what was typed in BINDING. They never reach a draft in the box at the bottom."""
        if self.area != "binding" or self.app.v.chat or k not in ("BACKSPACE", "WORD", "CLEAR", *(["ESC"] if self.find else [])):
            return False
        if self.find:
            rest = {"BACKSPACE": self.find[:-1], "WORD": self.find.rstrip().rpartition(" ")[0]}
            self._look_for(rest.get(k, ""))
            self.erased = k == "BACKSPACE" and not self.find
        return True

    @property
    def bind(self) -> int:
        """Where the marked entry stands now: its list may have come late or be another one. Gone, it is the model in use."""
        entries = self.entries()
        if not entries:
            return 0
        at = [i for i, e in enumerate(entries) if e[:2] == self._mark]
        return at[0] if at else next((i for i, e in enumerate(entries) if e[0] == "model" and e[2]), entries.index(("find", "", False, "")))

    @bind.setter
    def bind(self, at: int) -> None:
        for entry in self.entries()[at : at + 1]:
            self._mark = entry[:2]

    def _tree(self) -> None:
        own, v = dict(self.cfg[self.kind]), self.app.v
        on = not own.pop("worktree", False)  # off is not written down: such a file is as it always was
        if self.save({**self.cfg, self.kind: {**own, "worktree": True} if on else own}):
            v.msg = "saved: each new job of it gets a git worktree and a branch from the last commit; you merge" if on else v.msg

    def _no_role(self, p: Platform) -> str:
        if p is self.scan.claude:
            return p.about if p.ok is False else ""
        why = _wteam.refusal(self.kind, p.name, self.app.m.backends)
        return f"{p.label} cannot run this role: {why}" if why else ""

    def _platform(self, label: str) -> None:
        """Bind the role to a platform, with its recommended model or the first one of that platform's list."""
        name = next(p.name for p in self.scan.rows if f"{p.label} ({p.tag})" == label)
        own = self.cfg[self.kind]
        if name != _wteam.platform(own):
            model = _wteam.ROLES[self.kind].model if name == "claude" else _wteam.models(name, self.app.m.backends)[0]
            self.save({**self.cfg, self.kind: _wteam.bound(own, name, model)})
            self.find = ""

    # -- keys --

    def hear(self, keys: list[str]) -> None:
        """Before anything is done with what came in."""
        if keys:
            self.alone = len(keys) == 1

    @property
    def chatting(self) -> bool:
        """The middle is the chat of one role."""
        return self.only and not (self.kanban or self.tab or self.pool)

    def show_face(self, face: int) -> None:
        self.face, self.scroll, self.app.v.scroll, self.area, self.jump = face, 0, 0, "input", True

    # -- single keys --

    def ready(self) -> bool:
        """A letter or digit can be a key: nothing is typed and nothing else has the keys."""
        app, v = self.app, self.app.v
        busy = app.picker or app.team or app.confirm or app.bar.state or app.focus or app.panel()
        busy = busy or any(r.asks for r in getattr(app.m, "roots", ()))  # a request that waits, shown or not
        return not (v.chat or v.buf or self.find or self.small or self.area == "binding" or busy)

    def keys(self) -> list[str]:
        """The single keys that change or do something now."""
        if not self.ready():
            return []
        out = ["0"] if self.only or self.kanban or self.tab or self.pool else []
        if not self.chatting:
            return out + ["Y"] * bool(self._card() and not self._no_pass()[1]) + ["N"] * bool(self._flaggable())
        out += ["2", "D"] if not self.face else ["1"]
        out += ["E", "X"]
        job = self.app.selected()
        if job and self._said(job) and not self._no_resend(job):
            out.append("R")
        if not self._no_pass()[1]:
            out.append("Y")
        return [*out, "N"]

    def arm(self) -> bool:
        """Esc on an empty box: action mode, if a key would act now. A panel that has the keys is left first. Where 0 is
        the only key, Esc closes that view itself."""
        self.acting = self.area == "input" and self.armable
        return self.acting

    @property
    def armable(self) -> bool:
        return any(k != "0" for k in self.keys())

    @property
    def armed(self) -> bool:
        """Action mode, and there is still a key for it: the keys are named as such."""
        return self.acting and self.armable

    def press(self, k: str) -> bool:
        """Do what the key `k` stands for in action mode; False if it is text."""
        k = k.upper()
        if not (len(k) == 1 and k in "012DERXYN" and self.ready() and (k == "0" or self.chatting or k in "YN" and self._card())):
            return False
        if k == "N" and not self._flaggable():
            return False
        if k == "0":
            self.flow()
        elif k in "12D":
            self.show_face(int(k != "1"))
        elif k == "E":
            self.app.team = _wteam.Editor(self.app, self.cfg, self.kind, "prompt")
        else:
            {"R": self.rerun, "X": self.reset, "Y": self.confirm_pass, "N": self.flag}[k]()
        return True

    def _card(self) -> bool:
        """The selected card of the Kanban view waits for the user: [Y] is a key there too."""
        job = self.app.selected()
        return bool(self.kanban and not self.pool and job and job.needs_you)

    def _flaggable(self) -> str:
        """The kind of role that [N] would flag, "" if it is no key here."""
        if self.chatting:
            return self.kind
        job = self.app.selected()
        if not (self._card() and (job.conv or self.app.m.transcript(job))):  # a card with nothing to read has nothing to reject
            return ""
        return next((k for k in KINDS if TEAM[k][0] == job.group), "")

    def flag(self) -> None:
        """[N], Dr. Eggbot's PIP: a new rule for the role, or a stronger model. Nothing is run again from here."""
        app, kind = self.app, self._flaggable()
        model = str(self.cfg[kind]["model"])
        up = {"haiku": "sonnet", "sonnet": "opus"}.get(model) if _wteam.platform(self.cfg[kind]) == "claude" else None

        def rule() -> None:
            was, before = kind in self.pip, self.cfg[kind]["constraints"]

            def closed() -> None:  # no rule was saved: no flag
                if not was and self.cfg[kind]["constraints"] == before:
                    self.pip.discard(kind)

            self.pip.add(kind)
            app.team = _wteam.Editor(app, self.cfg, kind, "constraints")
            app.team.closed = closed

        def escalate() -> None:
            if self.change(kind, model=up):
                self.pip.add(kind)

        app.confirm = Confirm(
            [f"Dr. Eggbot: put {SHORT[kind]} ({model}) on a PIP?", "It counts from a new session [X]; nothing runs again by itself."],
            "Add a guardrail rule",
            "not flagged",
            lambda: self._flaggable() == kind and self.cfg[kind]["model"] == model,
            rule,
            app._asks(),
            keep="Cancel",
            more=((f"Escalate the model to {up}", escalate),) if up else (),
            centred=True,
        )

    def flow(self) -> None:
        """The list of all roles."""
        self.view(0)
        self.only = False

    def _said(self, job: Any) -> str:
        """The last message of the user in that conversation; not what was only relayed for a sub-agent."""
        said = (i.text for i in reversed(self.app.items(job)) if i.kind == "user" and not i.text.startswith("[relay to "))
        return str(next(said, ""))

    def _no_resend(self, job: Any) -> str:
        app = self.app
        if not any(c.id == job.id for c in app.m.convs) and app._lead(job.id) != job.id:
            return "it is a sub-agent of a session elsewhere: only its lead takes text"
        return str(app.refusal(job.id))

    def _outdated(self, conv: Any) -> bool:
        """Its role is flagged, and that session started with other rules or another model than BINDING has now.
        What it started with is in its duty and its arguments; a session that tells neither counts as current."""
        kind, root = self.kind, getattr(conv, "root", conv)
        if kind not in self.pip or root is None:
            return False
        own, duty, extra = self.cfg[kind], getattr(root, "duty", None), list(getattr(root, "extra", ()))
        args = dict(zip(extra, extra[1:], strict=False))
        nows: set[str] = set()  # the text as BINDING builds it now, in each way it is handed to a session
        if duty and duty.kind == kind:  # without the note on a worktree: a folder without git has none
            was, model = duty.text, args.get("--model")
            nows = {_wteam.duty(self.cfg, kind).text}
        elif not getattr(root, "team", False):
            return False
        elif kind == _wteam.CHIEF:  # it is the lead: its text is a part of what it was told
            head = f"You are the {TEAM[kind][0]}.\n"
            _, found, told = args.get("--append-system-prompt", "").replace(_wteam.APART, "").partition(head)
            # what `brief` puts after the text of the lead; to its end, not only as a part: a removed rule counts too
            marks = ("\n" + PROTOCOL, "\n\nYour team, by subagent_type:", "\n\nThese run on another platform", "\n\nRules:")
            told = told[: min((i for m in marks if (i := told.rfind(m)) >= 0), default=len(told))]
            text = _wteam._text(own).replace(_wteam.APART, "")
            return bool(found) and bool(told != text or args.get("--model", own["model"]) != own["model"])
        else:  # a role of a team: with claude in --agents, on another CLI in the server of those
            roles = json.loads(args.get("--agents", "{}"))
            if kind in roles:
                nows = {json.loads(_wteam.agents_json(self.cfg, [kind]))[kind]["prompt"]}
            elif "--mcp-config" in args:
                roles = json.loads(json.loads(args["--mcp-config"])["mcpServers"][_wteam.SERVER]["args"][4])
                nows = {_wteam.duty(self.cfg, kind).text}
            if kind not in roles:
                return False
            was, model = roles[kind].get("prompt", roles[kind].get("text", "")), roles[kind]["model"]
        return bool(model != own["model"]) or was.replace(_wteam.APART, "") not in {t.replace(_wteam.APART, "") for t in nows}

    def rerun(self) -> None:
        app, v, job = self.app, self.app.v, self.app.selected()
        said = self._said(job) if job else ""
        why = self._no_resend(job) if job and said else "it has no message from you to send again"
        if not job or why:
            v.msg = f"nothing to re-run: {why if job else 'this role has no conversation yet'}"
            return

        kind, fresh = self.kind, self._outdated(job.conv)

        def holds() -> bool:
            now = app.selected()
            same = bool(self.chatting and now and now.id == job.id and self._said(now) == said)
            return same and self._outdated(job.conv) == fresh

        def run() -> None:
            if fresh:
                if v.buf:
                    v.msg = "not sent: there is text in the box already, send or clear it first"
                    return
                v.buf, v.pos = said, len(said)  # it stays there if nothing starts
                app._fresh(kind, said)
                return
            app.enter(job.id)
            if v.buf:
                v.msg = "not sent: there is text in its box already, send or clear it first"
                return
            v.buf, v.pos = said, len(said)
            app.send()

        ask = [f"Send your last message to {SHORT[kind]} again?", f'"{wb._cut(_masked(said).split(chr(10))[0], 200)}"']
        yes = "Yes, send it again"
        if fresh:
            ask[0] = f"Start a fresh {SHORT[kind]} session and send your last message there?"
            ask.append("Its rules or model changed. Nothing is deleted.")
            yes = "Yes, start it fresh"
        app.confirm = Confirm(ask, yes, "not sent", holds, run, app._asks())

    def reset(self) -> None:
        app, kind = self.app, self.kind

        def run() -> None:
            if kind == _wteam.CHIEF:  # its goal is typed in Flow: the letters of it are no keys
                self.only = False
            self.start_role()

        ask = [f"Start {SHORT[kind]} with a fresh context, in a new conversation?", "Nothing is deleted: the old one stays listed."]
        app.confirm = Confirm(ask, "Yes, start it fresh", "not reset", lambda: self.kind == kind, run, app._asks())

    def _no_pass(self) -> tuple[Pull | None, str]:
        """The pull request that [Y] would merge, and why it cannot be, "" if it can."""
        app, pull, job = self.app, self.gate, self.app.selected()
        if not job:
            return None, "this role has no conversation yet"
        if not pull or self.gate_job != job.id or pull.folder != app.folder(job):
            return None, "no pull request of its folder with finished checks is on the screen"
        if pull.why:
            return pull, f"PR #{pull.number}: {pull.why}"
        return pull, "a merge is under way" if self.repo.merging else ""

    def confirm_pass(self) -> None:
        """[Y]: the user passes the work, so its pull request is merged, after the two questions of every merge."""
        pull, why = self._no_pass()
        if pull and not why:
            self._merge(pull)
        else:
            self.app.v.msg = f"nothing to pass: {why}"

    def view(self, tab: int) -> None:
        """One of `TABS`."""
        self.tab, self.kanban, self.scroll, self.repo.preview = tab % 3, tab == 3, 0, None
        self.area, self.pool = "input", False

    def look_again(self) -> None:
        self.scan.again()
        self.area = "platforms"
        self.app.v.msg = "looking for platforms again: one that was installed since appears here as usable"

    def key(self, k: str) -> bool:
        """A named key in Flow; False if it means here what it always does."""
        app, v, reads = self.app, self.app.v, self.pool or bool(self.tab) and not self.kanban or self.chatting and self.face == 1
        if v.chat or (v.buf and self.area == "input"):
            return False
        pages = {"PGUP": -app.page, "PGDN": app.page, "HOME": -(1 << 30), "END": 1 << 30}
        if reads and k in (*pages, "WHEELUP", "WHEELDOWN"):
            self.scroll = max(0, min(self.most, self.scroll + pages.get(k, -3 if k == "WHEELUP" else 3)))
        elif self.chatting and k in (*pages, "WHEELUP", "WHEELDOWN"):  # its scroll counts from the end
            v.scroll = max(0, min(1 << 30, v.scroll - pages.get(k, -3 if k == "WHEELUP" else 3)))
        elif k in pages:
            app._move(pages[k])
        elif k == "ESC" and self.area != "input":
            self.area = ("supervisor" if self.of_sup else "roles") if self.area == "binding" else "input"
        elif k == "ESC" and (self.kanban or self.tab or self.only or self.pool):
            if self.kanban or self.tab or self.pool:
                self.view(0)
            else:
                self.only = False
        elif k in ("UP", "DOWN"):
            self._move(1 if k == "DOWN" else -1)
        elif k in ("LEFT", "RIGHT"):
            self._side(1 if k == "RIGHT" else -1)
        elif k in ("RENAME", "CLOSE") and self.area == "supervisor":
            if sup := self.sup_marked():
                self._sup_key(k, sup)
        elif k == "ENTER" and self.pool and self.area == "input":
            pass  # the list is not on the screen: no row of it is opened
        elif k == "ENTER" and self.area != "input":
            if self.alone:
                self._enter()
            else:
                v.msg = TOGETHER
        else:
            return False
        return True

    def _sup_key(self, k: str, sup: Any) -> None:
        """Ctrl+R names it anew; Ctrl+X stops its turn, and a second one right after closes it."""
        app, v = self.app, self.app.v
        if k == "RENAME":
            app.rename_form(sup)
        elif app._again(f"CLOSE {sup.tag}"):
            app.close_sup(sup)
        else:
            stops = sup.busy
            if stops:
                sup.stop()
            v.msg = f"{'stopping its turn. ' if stops else ''}Press Ctrl+X again to close {sup.name}"

    def _marked(self) -> Any:
        job = self.app.selected()
        return self.app.v.sel if wb.is_fold(self.app.v.sel) else job and job.id, self.scroll

    def _move(self, step: int) -> None:
        """Up and Down: inside a panel, and from its first or last row to the next one."""
        if self.area == "platforms":
            if self.platform + step >= len(self.scan.rows):
                self.area, self.sup_at = "supervisor", self.sup_keys()[0]
            self.platform = max(0, min(len(self.scan.rows) - 1, self.platform + step))
        elif self.area == "supervisor":
            keys = self.sup_keys()
            at = keys.index(self.sup_cursor()) + step
            if 0 <= at < len(keys):
                self.sup_at = keys[at]
            else:
                self.area, self.sup_at = "platforms" if step < 0 else "roles", ""  # passing through marks none
                if step > 0:  # down from above the list is its first row, not the one that was marked before
                    self._to_role(0)
        elif self.area == "roles":
            if self.role + step < 0:
                self.area, self.sup_at = "supervisor", self.sup_home()
            elif self.role + step < len(KINDS):
                self._to_role(self.role + step)
        elif self.area == "binding":
            self.bind = (self.bind + step) % max(1, len(self.entries()))  # a list of models can be long: up from the top is the end
        elif self.area == "tabs":
            self.area = "input" if step > 0 else "tabs"
        elif self.area == "gate":
            if self.gate_row + step < 0:
                self.area = "input"
            self.gate_row = max(0, min(len(self.choices()) - 1, self.gate_row + step))
        else:
            before = self._marked()
            self._row(step)
            if before == self._marked():
                self.area = "tabs" if step < 0 else "gate" if self.gate else "input"
                self.gate_row = 0

    def _to_role(self, role: int) -> None:
        self.role, self.only = role, True
        self.scroll = self.app.v.scroll = 0
        if wb.is_fold(self.app.v.sel):  # a line of the list that the chat does not have
            self.app.v.sel = None

    def _row(self, step: int) -> None:
        app = self.app
        if self.pool:
            self.scroll = max(0, min(self.most, self.scroll + step))
        elif self.kanban or self.tab == 2 or self.chatting:
            if self.chatting:  # from one conversation of the role to the next
                jobs = app.jobs()
            else:
                jobs = [j for column in lanes(app.jobs()) for j in column] if self.kanban else reviews(app.everyone())
            ids, job = [j.id for j in jobs], app.selected()
            if ids:
                at = ids.index(job.id) + step if job and job.id in ids else 0
                app._select(ids[max(0, min(len(ids) - 1, at))])
        elif self.tab == 1:
            self.scroll = max(0, min(self.most, self.scroll + step))
        else:
            app._move(step)

    def _side(self, step: int) -> None:
        """Left and Right: the panel beside it, another tab or column; Right on a row of the list opens it."""
        if self.area == "tabs":
            self.view(max(0, min(3, (3 if self.kanban else self.tab) + step)))
            self.area = "tabs"
        elif self.area == "binding":
            self.area = ("supervisor" if self.of_sup else "roles") if step < 0 else "binding"
        elif self.area == "roles" and step > 0:
            self.show_team()
        elif self.area == "supervisor" and step > 0 and (sup := self.sup_marked()):
            self.bind_sup(sup)
        elif self.area in ("platforms", "supervisor", "roles"):
            self.area = "input" if step > 0 else self.area
        elif self.area == "input":
            before = self._marked()
            if self.kanban:
                self._across(step)
            if step < 0 and before == self._marked():
                self.area = "roles"
            elif step > 0 and not (self.kanban or self.pool):
                self.open_row()

    def _across(self, step: int) -> None:
        """To the next column of the Kanban view that has a job, in the same place from the top."""
        columns, job = lanes(self.app.jobs()), self.app.selected()
        at = [(k, i) for k, column in enumerate(columns) for i, j in enumerate(column) if job and j.id == job.id]
        k, i = at[0] if at else (-1, 0)
        for column in columns[k + 1 :] if step > 0 or not at else columns[:k][::-1]:
            if column:
                self.app._select(column[min(i, len(column) - 1)].id)
                return

    def _enter(self) -> None:
        app, v = self.app, self.app.v
        if self.area == "platforms":
            self.open(self.scan.rows[self.platform].name)
        elif self.area == "supervisor":
            if self.sup_cursor() == ADD:
                app.add_form()
            elif sup := self.sup_marked():
                self.show_sup(sup)
            else:
                self.open_supervisor()
        elif self.area == "roles":
            self.show_team()
        elif self.area == "tabs":
            self.area = "input"
        elif self.area == "gate":
            self._gate_enter()
        elif self.area == "binding" and (entries := self.entries()):
            kind, text, chosen, why = entries[self.bind]
            sup = self.bound_sup()
            if why:
                v.msg = why
            elif sup and kind == "start":
                self.show_sup(sup)
            elif sup and kind in ("model", "effort"):
                if not chosen:
                    app.set_sup(sup, kind, text)
                self.find = ""
            elif kind == "start":
                self.start_role()
            elif kind == "reset":
                self.reset()
            elif kind == "platform":
                self._platform(text)
            elif kind == "find":
                v.msg = f"no model here has {self.find.strip()} in its name" if self.find else "type a part of the name of a model"
            elif kind == "model":
                self.change(model=text)
                self.find = ""
            elif text == ROWS["best"]:
                self.recommend()
            elif text == ROWS["start"]:
                self.start_team()
            elif text == ROWS["tree"]:
                self._tree()
            elif kind == "team":
                self.change(active=not self.cfg[self.kind]["active"])
                if self.kind == "reviewer" and not self.cfg["reviewer"]["active"]:
                    v.msg += ". Nobody checks the work now"
            else:
                app.team = _wteam.Editor(app, self.cfg, self.kind, kind)

    def open_supervisor(self) -> None:
        """The one whose brief waits longest, else the last used. It answers no request."""
        app = self.app
        roots = getattr(app.m, "roots", ())
        held = [ask for root in roots for ask in root.asks if ask.held]
        if target := min(held, key=lambda ask: ask.since).who if held else app.supervisor():
            self.show_sup(target)

    def show_sup(self, sup: Any) -> None:
        app = self.app
        app.v.only_run = self.only = False  # else its row may be hidden on the way back
        app.enter(sup.id)

    def sup_keys(self) -> list[str]:
        """The rows of the Supervisors as they are drawn; "" = the one that is not there yet."""
        app = self.app
        return [*([s.tag for s, _ in sup_order(app, app.everyone())] or [""]), ADD]

    def sup_home(self) -> str:
        """The row that is marked when nobody has chosen one: the last used."""
        keys = self.sup_keys()
        return next((t for t in (self.sup_at, self.app.last_sup) if t != ADD and t in keys), keys[0])

    def sup_cursor(self) -> str:
        return self.sup_at if self.sup_at in self.sup_keys() else self.sup_home()

    def sup_marked(self) -> Any:
        at = self.sup_cursor() if self.area == "supervisor" else self.sup_home()
        return next((s for s in open_sups(self.app) if s.tag == at), None)

    def open_row(self) -> None:
        app = self.app
        if wb.is_fold(app.v.sel) and not self.tab and not self.kanban:
            app.toggle_fold()
        elif job := app.selected():
            app.enter(job.id)

    def closed(self, p: Platform) -> str:
        """Why the screen of a platform cannot be opened, "" if it can."""
        be = self.app.m.backends.get(p.name)
        why = str(be.why or "") if be else "" if p.ok else p.about
        if p is self.scan.github:
            return f"{p.about}. It has no screen to open: the hub itself uses gh for pull requests"
        if why == "checking":
            return "still being checked: try again in a moment"
        if why in ("not installed", "not on PATH"):
            return f"{why}. Install its command `{p.name}`, then /platforms looks again"
        return why or (p.about if p is self.scan.ollama and not self.scan.models else "")

    def open(self, name: str) -> None:
        """The CLI's own screen, in the pane."""
        app, scan = self.app, self.scan
        p = next(p for p in scan.rows if p.name == name)
        if why := self.closed(p):
            app.v.msg = f"{p.label}: {why}"
        elif p is scan.ollama:  # ponytail: the newest model; `/load NAME` there takes another
            app.open_new(Window(name, [name, "run", scan.models[0]], "/bye"))
        else:
            app.open_new(app.m.backends.get(name) or Window(name, [name], "/exit"))

    def choices(self) -> list[str]:
        """What can be done with the pull request on the screen."""
        return ["Preview the changes", "Send back", *(["Merge"] if self.gate and not self.gate.why and not self.repo.merging else [])]

    def _gate_enter(self) -> None:
        app, v, pull, names = self.app, self.app.v, self.gate, self.choices()
        if not pull:
            self.area = "input"
            return
        name = names[min(self.gate_row, len(names) - 1)]
        if name == "Merge":
            self._merge(pull)
        elif name != "Send back":
            self.view(1)
            self.repo.show(pull)
        else:
            mine = (j for j in app.everyone() if j.conv and j.group == TEAM["builder"][0] and app.folder(j) == pull.folder)
            app.enter(next((j.id for j in mine), self.gate_job))  # without a builder: the session that the gate is for
            if v.buf:
                v.msg = "there is text in its box already: send or clear it first"
                return
            v.buf = f"PR #{pull.number} goes back to you{': ' + pull.why if pull.why else ''}. What to change: "
            v.pos = len(v.buf)

    def _merge(self, pull: Pull) -> None:
        """Two questions, both about this pull request as it is now, with this head commit."""
        app, job = self.app, self.gate_job
        if app._asks():
            app.v.msg = "not merged: a session waits for your permission first"
            return

        def holds() -> bool:
            return self.gate == pull == self.repo.pull(pull.folder) and self.gate_job == job and not self.repo.merging

        def merge() -> None:
            self.repo.merge(pull)
            app.v.msg = f"merging PR #{pull.number}…"

        def again() -> None:
            sure = [f"Merge PR #{pull.number} now, commit {pull.sha[:12]}?", "It cannot be taken back from here."]
            app.confirm = Confirm(sure, "Yes, merge it now", "not merged", holds, merge, app._asks())

        ask = [f"Merge PR #{pull.number} ({pull.sha[:12]}) into {pull.base} of {pull.repo}?", f'title: "{pull.title}"']
        app.confirm = Confirm(ask, "Yes, ask me once more", "not merged", holds, again, app._asks())


def reviews(jobs: Sequence[Any]) -> list[Any]:
    """The jobs of the reviewer, the newest first."""
    return sorted((j for j in jobs if j.group == TEAM["reviewer"][0]), key=lambda j: -j.began)


LANES = (("WAITING", "comment"), ("RUNNING", BUSY), ("NEEDS YOU", NEEDS), ("DONE", GOOD))


# the name of its role on a card of the Kanban view
LABELS = {
    "eggbot": "EGGBOT",
    "chief-of-staff": "COS",
    "engineering-lead": "ENG LEAD",
    "researcher": "RESEARCH",
    "builder": "BUILDER",
    "reviewer": "QA REVIEW",
}


def lanes(jobs: Sequence[Any]) -> tuple[list[Any], ...]:
    """The columns of the Kanban view; what waits for long is left out."""
    out: tuple[list[Any], ...] = ([], [], [], [])
    for j in jobs:
        if j.needs_you or (getattr(j, "alert", "") and j.new):
            out[2].append(j)
        elif j.state == "running":
            out[1].append(j)
        elif j.state in wb.FINISHED:
            out[3].append(j)
        elif not j.old:
            out[0].append(j)
    out[3].sort(key=lambda j: -j.active)
    return out


def state_of(kind: str, jobs: Sequence[Any]) -> str:
    """What a role is doing: what needs you goes before what runs, and that before what is done."""
    mine = [j for j in jobs if getattr(j, "group", "") == TEAM[kind][0]]
    if any(getattr(j, "alert", "") and j.new for j in mine):
        return "failed"
    if any(j.needs_you for j in mine):
        return "needs"
    if any(j.state == "running" for j in mine):
        return "running"
    if any(j.state == "failed" and j.new for j in mine):
        return "failed"
    return "done" if any(j.state in wb.FINISHED for j in mine) else "idle"


# ---- the frame ---------------------------------------------------------------

Rect = tuple[int, int, int, int]  # row, column, rows, columns


def _clock(secs: float | None) -> str:
    if secs is None:
        return ""
    s = max(0, int(secs))
    return f"{s // 60:02d}:{s % 60:02d}" if s < 3600 else f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


PIPE_FRESH = 3600  # seconds; work of the top line that ended earlier is not the current one


@lru_cache(maxsize=1024)
def _resolve(folder: str) -> str:
    return os.path.normcase(_wtree.home(os.path.realpath(folder)))


def _place(folder: str) -> str:
    return _wpool.seen(folder) or _resolve(folder)  # that of a kept Supervisor must not wait for its disk


def here(app: Any, job: Any) -> bool:
    """Does that job work in the folder of the top line: in its repository, without one in exactly it. Unknown is no."""
    if job.conv:
        folder = str(getattr(job.conv, "project", "") or job.conv.cwd)
    else:  # only compared, never looked into, so that of another user counts too
        info, main = app.m.info, f"main:{(job.row or {}).get('session_id')}"
        folder = str((info.get(job.id) or info.get(main) or {}).get("cwd") or "")
    if not folder:
        return False
    top = app.hub.scan.top
    root, at = _place(top or app.v.cwd), _place(folder)
    return at == root or bool(top) and at.startswith(root.rstrip(os.sep) + os.sep)


def _top(c: wb._Canvas, app: Any, jobs: Sequence[Any], job: Any) -> None:
    bar: Line = [("  │  " if c.w >= 120 else " │ ", "dark")]
    old = time.time() - PIPE_FRESH
    # a brief that waits needs you wherever the window is: nothing else would count it
    away = sum(bool(j.needs_you) and getattr(j.conv, "supervisor", False) and not here(app, j) for j in jobs)
    # nor would a pushback of another Supervisor: of a brief, or in its folder
    folders = {_wpool.where(s.project) for s in open_sups(app)}
    far = sum(
        bool(getattr(j, "alert", "") and j.new and not here(app, j))
        and bool(getattr(j, "brief", "") or ((at := app.folder(j)) and _wpool.where(at) in folders))
        for j in jobs
    )
    jobs = [j for j in jobs if here(app, j) and (j.state not in wb.FINISHED or j.new or j.active > old)]
    pipe: Line = []
    for i, (kind, name, style) in enumerate(PIPELINE):
        state = state_of(kind, jobs)
        sign, colour = SIGNS[state]
        if state == "done":
            colour = wb.done_colour([j for j in jobs if getattr(j, "group", "") == TEAM[kind][0]])
        if i:
            pipe.append((" ➔ " if c.w >= 90 else "➔", "comment"))
        pipe += [(name, style + "_chip"), (" ", ""), (sign, colour)]
    needs = away + sum(bool(j.needs_you) for j in jobs)
    # a paused brief stays until the user acts; one with an open request is counted as that
    needs += sum(not s.asks and any(w.paused for w in app.m.pool.waits_of(s)) for s in open_sups(app))
    pushed = far + sum(bool(getattr(j, "alert", "")) and j.new for j in jobs)
    # sessions that ended their turn and that nobody opened since; the results of helpers are for their lead
    turns = sum(j.new and (wb._own(j) or bool(getattr(j, "turn", ""))) for j in jobs)
    steps = [p for j in jobs if not j.old and (p := getattr(j, "progress", None)) and p[1]]
    done = f"{sum(p[0] for p in steps)}/{sum(p[1] for p in steps)}" if steps else "—"
    cost = app.cost()
    took = _clock(wb._secs(job, dt.datetime.now(dt.UTC))) if job and here(app, job) else ""
    scan = app.hub.scan
    repo, branch = wb._cut(scan.repo or "—", 24), wb._cut(scan.branch or "—", 24)
    parts: dict[str, Line] = {
        # PDCurses holds the wide ⚡ in one cell and writes cells of one colour in one go, which moves what follows by one:
        # the sign keeps a colour of its own
        "title": [("⚡", "comment"), (" AGENT HUB", "cyanb")],
        "repo": [("📁 " + repo, "")],
        "branch": [(f" ({branch})", "comment")],
        "push": [(f"{pushed} PUSHBACK", BAD + "_chip")] if pushed else [],
        "pipe": pipe,
        "need": [(f"{needs} NEED YOU", NEEDS + "_chip") if needs else ("0 need you" if app.m.loaded else "— need you", "dim")],
        "turn": [(f"{turns} your turn", "purpleb")] if turns else [],
        "tasks": [("Tasks ", "comment"), (done, "")],
        "cost": [("$—" if cost is None else f"${cost:.2f}", "cost")],
        "took": [("selected ", "comment"), (took, "")] if took else [("—", "")],
    }

    def line() -> Line:
        out: Line = []
        for key, part in parts.items():
            if part:
                out += [*(bar if out and key != "branch" else []), *part]
        return out

    # in a narrow window these go, the first first; the team and who needs you stay
    for gone in ("branch", "took", "tasks", "repo", "cost", "turn"):
        if wb._width(line()) <= c.w - 2:
            break
        parts[gone] = []
    c.put(0, 1, line(), c.w - 1)
    c.raw(1, 1, "─" * (c.w - 2), "dark")


def _first(at: int, total: int, room: int) -> int:
    """The first of `room` visible rows, so that row `at` is one of them."""
    return max(0, min(at - room // 2, total - room))


def _title(text: str, style: str, mine: bool) -> Line:
    return [("▶ " if mine else "◈ ", style + "b_bar"), (text, style + "b_bar")]


def _count(hub: Hub, p: Platform) -> str:
    """What of a platform is at work or in use on this PC, "—" if that is not known."""
    scan, m = hub.scan, hub.app.m
    if p is scan.ollama:
        return f"{scan.vram[0] / 1024:.1f}/{scan.vram[1] / 1024:.0f}GB" if scan.vram and p.about != "not installed" else "—"
    if p is scan.github:
        return f"{scan.trees} wt" if scan.trees is not None else "—"
    # claude: the registry of its processes. The others: only what was started here, so none is not "0"
    ours = (r for r in getattr(m, "roots", ()) if r.proc and r.backend.name == p.name)
    n = len(getattr(m, "alive", ())) if p is scan.claude else sum(1 for _ in ours)
    return f"{n} proc{'s' if n != 1 else ''}" if n else "—"


def _platforms(c: wb._Canvas, hub: Hub, r: Rect, gap: int) -> int:
    """The list from row r[0] on; the rows used."""
    y, x, height, width = r
    mine, end, at = hub.area == "platforms", x + width, y
    c.raw(y, x, " " * width, "base_bar")
    c.put(y, x + 1, _title("PLATFORMS (PC LOCAL)", "cyan", mine), end)
    y += 1 + gap
    rows, room = hub.scan.rows, max(0, height - 1 - gap)
    first = _first(hub.platform, len(rows), room)
    for i, p in enumerate(rows[first : first + room], first):
        me = mine and i == hub.platform
        bg = "_sel" if me else ""
        if me:
            c.raw(y, x, " " * width, "base_sel")
        c.put(
            y,
            x + 1,
            [("● " if p.ok else "○ ", ("" if p.ok else "comment") + bg), (p.label, ("" if p.ok else "comment") + bg)],
            end,
            "",
        )
        count, tag = _count(hub, p), f"[{p.tag}]"
        both = f"{count} {tag}"
        right = both if wid(p.label) + wid(both) + 5 <= width else count if count != "—" else tag  # a narrow card: the count
        c.put(y, end - wid(right) - 1, [(right, "comment" + bg)], end)
        y += 1
    p = hub.scan.rows[hub.platform]
    if mine and gap:
        be = hub.app.m.backends.get(p.name)
        about = p.about + (f". @{p.name} in the text box: a message to it" if be and not be.why else "")
        for a, b in wb._layout(about, width - 4)[:2]:
            c.put(y, x + 3, [(about[a:b], "" if p.ok else BUSY if p.ok is None else NEEDS)], end)
            y += 1
    return y - at


def _sup_choice(sup: Any) -> tuple[str, str]:
    """(model, effort) of the Supervisor; with none open, what one would start with."""
    if sup:
        return wb.model_of(sup), sup.effort
    kept = _wteam.chosen()
    return wb.short_model(kept["model"]), kept["effort"]


def open_sups(app: Any) -> list[Any]:
    """The Supervisors of this window, in the order in which they were added."""
    return [r for r in getattr(app.m, "roots", ()) if r.supervisor and not r.closing]


def _standing(app: Any, sup: Any, jobs: Sequence[Any], alone: bool) -> tuple[int, str, str, str]:
    """(how much it needs the user, the less the more; sign; word; style) of one Supervisor; None = not there yet."""

    def mine(j: Any) -> bool:
        """A pushback is of the Supervisor that wrote the brief; else of the one of that folder, or of the only one."""
        run = app.m.pool.runs.get(app.m.pool._key(j.conv)) if j.conv else None
        if run and run.brief_by:
            return bool(run.brief_by == sup.tag)
        if alone:
            return True
        if run and run.brief_external:
            return False
        folder = app.folder(j)
        return bool(folder) and bool(_wpool.where(folder) == _wpool.where(sup.project))

    if sup and any(ask.held for ask in sup.asks):
        return 0, "needs", "brief waits", NEEDS
    if any(getattr(j, "alert", "") and j.new and mine(j) for j in jobs):
        return 1, "failed", "pushback", BAD
    if sup and sup.gone:
        return 2, "failed", "not found", BAD
    if waits := sup and app.m.pool.waits_of(sup):
        if any(w.paused for w in waits):
            return 0, "needs", "brief paused", NEEDS
        return 3, "running", "brief queued", BUSY
    if not sup or (sup.state == "new" and not sup.proc):
        return 5, "idle", "not started", "comment"
    if sup.state == "failed":
        return 2, "failed", "failed", BAD
    if sup.busy:
        return 3, "running", "working", BUSY
    if sup.state != "done":
        return 5, "idle", "idle", "comment"
    unread = any(j.conv is sup and j.new for j in jobs)
    return (4, "done", "done", GOOD) if unread else (5, "done", "done", "comment")


def sup_order(app: Any, jobs: Sequence[Any]) -> list[tuple[Any, tuple[int, str, str, str]]]:
    """The open Supervisors, what needs the user first."""
    sups = open_sups(app)
    return sorted(((s, _standing(app, s, jobs, len(sups) == 1)) for s in sups), key=lambda one: one[1][0])


def _sup_row(c: wb._Canvas, hub: Hub, r: Rect, gap: int, jobs: Sequence[Any]) -> int:
    """The Supervisors, outside the team, above the roles; the rows used. A low window cuts them before a role."""
    y, x, height, width = r
    app, mine, end = hub.app, hub.bound is not None, x + width
    order = sup_order(app, jobs)
    rows: list[tuple[str, Any, Any]] = [(s.tag, s, stand) for s, stand in order]
    if not rows:
        rows = [("", None, _standing(app, None, jobs, True))]
    keys = [key for key, _, _ in rows] + [ADD]
    at = hub.sup_cursor() if mine else hub.sup_home()
    detail = mine or bool(order)  # of the marked row: model, effort and folder
    more = len(rows) > SHOWN
    body = min(len(rows), SHOWN) + more + 1 + detail
    for per in (3, 2, 1):
        if height - (1 + gap + body + gap) - 1 - gap >= per * len(KINDS) + 1:
            room = body
            break
    else:
        room = height - 3 * gap - len(KINDS) - 3
        if room < 2:  # a blank row less, so that `+ add` is seen under the first one
            gap = 0
            room = height - len(KINDS) - 3
        if room < 1:
            if not mine:
                return 0
            gap, room = 0, max(1, min(body, height - 3))  # it has the keys: it has to be seen
    if room < body and detail and room >= body - 1:
        detail, body = False, body - 1
    mark = keys.index(at) if mine and at in keys else 0  # without the keys: what needs the user is at the top
    if room >= body:
        first = _first(min(mark, len(rows) - 1), len(rows), SHOWN)
        shown = [*(key for key, _, _ in rows[first : first + SHOWN]), ADD]
        hidden = len(rows) - min(len(rows), SHOWN)
    else:
        n = max(1, room - 1)
        detail = False
        first = _first(mark, len(keys), n)
        shown = keys[first : first + n]
        hidden = len(rows) - sum(key != ADD for key in shown) if room > 1 else 0
    title = f"SUPERVISOR {len(order)}" if len(order) > 1 else "SUPERVISOR"
    c.raw(y, x, " " * width, "base_bar")
    c.put(y, x + 1, _title(title, "sup", mine), end)
    top_, y = y, y + 1 + gap
    of = {key: (sup, stand) for key, sup, stand in rows}
    more_line = f"… {hidden} more"
    if waits := sum(stand[2] == "brief waits" for key, _, stand in rows if key not in shown):
        said = f"{more_line} · {waits} wait{'s' if waits == 1 else ''}"
        more_line = said if wid(said) + 3 <= width else more_line
    for key in shown:
        me = mine and key == at
        bg = "_sel" if me else ""
        if me:
            c.raw(y, x, " " * width, "base" + bg)
        if key == ADD:
            if hidden:
                c.put(y, x + 3, [(more_line, "comment")], end)
                y, hidden = y + 1, 0
                if me:
                    c.raw(y, x, " " * width, "base" + bg)
            c.put(y, x + 3, [("+ add", ("" if me else "comment") + bg)], end)
        else:
            sup, (_, sign, word, style) = of[key]
            name = sup.name if sup else os.path.basename(app.v.cwd) or app.v.cwd
            icon, colour = SIGNS[sign]
            word_at = end - wid(word) - 1
            colour = colour if not me or colour != "dim" else "comment"
            c.put(y, x + 1, [(icon + " ", colour + bg), (wb._cut(name, max(1, word_at - x - 4)), ("supb" if bg else "sup") + bg)], end)
            c.put(y, word_at - 1, [(f" {word} ", style + bg if style == "comment" else f"{style}_chip")], end)
        app.v.spots.append((y, x, end, f"sup:{key}"))
        y += 1
        if detail and key == at and key != ADD:
            sup = of[key][0]
            model, effort = _sup_choice(sup)
            what = f"{model or 'default'}/{clean(effort) or 'default'}"
            if not effort and width - 5 - wid(what) < 10:  # a narrow panel: the folder goes before "/default"
                what = model or "default"
            below: Line = [(what, "model" + bg), (" " + wb.tail(_wpool.bound(app, sup), max(6, width - 5 - wid(what))), "folder" + bg)]
            if me:
                c.raw(y, x, " " * width, "base" + bg)
            c.put(y, x + 3, below, end - 1)
            app.v.spots.append((y, x, end, f"supset:{key}"))  # on its model and effort: to change them
            y += 1
    if hidden:
        c.put(y, x + 3, [(more_line, "comment")], end)
        y += 1
    hub.sup_shown = detail or (not order and room >= body)
    return y - top_ + gap


def _roles(c: wb._Canvas, hub: Hub, r: Rect, gap: int, jobs: Sequence[Any]) -> None:
    used = _sup_row(c, hub, r, gap, jobs)
    y, x, height, width = r
    y, height = y + used, height - used
    mine, end = hub.area == "roles", x + width
    c.raw(y, x, " " * width, "base_bar")
    c.put(y, x + 1, _title("TEAM ROLES (PLAYBOOK)", "purple", mine), end)
    y += 1 + gap
    room = max(0, height - 1 - gap)
    if room > len(KINDS):
        room -= 1
        row = y + room
        sups = open_sups(hub.app)
        waits = sum(any(a.held for a in sup.asks) or bool(hub.app.m.pool.waits_of(sup)) for sup in sups)
        if not used and (len(sups) > 1 or waits):  # no room for their rows: one line says that they are there
            text = f"SUPERVISOR {len(sups)}"
            if waits:
                said = f"{text} · {waits} brief{'s wait' if waits > 1 else ' waits'}"
                text = said if wid(said) + 4 <= width else f"{text} · {waits} waits"
            c.put(row, x + 1, _title(text, "sup", False), end)
            hub.app.v.spots.append((row, x, end, "sup:*"))
        else:
            c.put(row, x + 1, [("[0] Global Flow View", "cyan")], end)
            hub.app.v.spots.append((row, x, end, "flow"))
    per = 3 if room >= 3 * len(KINDS) else 2 if room >= 2 * len(KINDS) else 1  # rows of a role
    first = _first(hub.role, len(KINDS), room)
    for i, kind in enumerate(KINDS[first : first + room], first):
        me, on = i == hub.role and hub.bound is None, hub.cfg[kind]["active"]
        bg = "_sel" if me else ""
        if me:
            c.raw(y, x, " " * width, "base" + bg)
        state = state_of(kind, jobs)
        sign, style = SIGNS[state]
        if state == "done":
            style = wb.done_colour([j for j in jobs if getattr(j, "group", "") == TEAM[kind][0]])
        text = ROLE[SHORT[kind]] if on else "comment"
        tag = f"[{_wteam.PLATFORMS[_wteam.platform(hub.cfg[kind])]}]" if on else "[off]"
        name: Line = [(sign + " ", (style if bg != "_sel" or style != "dim" else "comment") + bg), (SHORT[kind], text + bg)]
        name += [(" PIP", "red" + bg)] if kind in hub.pip else []
        at = c.put(y, x + 1, name, end)
        c.put(y, end - len(tag) - 1, [(tag, (NEEDS if state == "needs" else "comment") + bg)], end)
        model, effort, folder = hub.role_setup(kind)
        if per > 1:
            if per == 3:
                lines = [[(wb.setup_of(model, effort), "model")], [(wb.tail(folder, width - 4), "folder")]]
            else:  # model/effort folder
                what = f"{model}/{clean(effort) or 'default'}"
                lines = [[(what, "model"), (" " + wb.tail(folder, max(6, width - 5 - wid(what))), "folder")]]
            for below in lines:
                y += 1
                if me:
                    c.raw(y, x, " " * width, "base" + bg)
                c.put(y, x + 3, below, end - 1, bg)
        elif at + wid(model) + 1 < end - len(tag) - 1:
            c.put(y, at + 1, [(model, "model" + bg)], end)
        y += 1


def _left(c: wb._Canvas, hub: Hub, r: Rect, jobs: Sequence[Any], one: bool) -> None:
    y, x, height, width = r
    c.box(y, x, height, width, "active" if hub.area in ("platforms", "supervisor", "roles") else "border", [], [])
    y, x, height, width = y + 1, x + 1, height - 2, width - 2
    if one or height < len(hub.scan.rows) + len(KINDS) + 3:  # not both: the one that has the keys
        inner, gap = (y, x, height, width), int(height >= 12)
        if hub.area == "platforms":
            _platforms(c, hub, inner, gap)
        else:
            _roles(c, hub, inner, gap, jobs)
        return
    gap = int(height >= 24)
    used = _platforms(c, hub, (y, x, height - len(KINDS) - 2, width), gap)
    line = y + used + gap
    c.raw(line, x + 1, "─" * (width - 2), "dark")
    _roles(c, hub, (line + 1 + gap, x, y + height - line - 1 - gap, width), gap, jobs)


def _telemetry(hub: Hub, width: int) -> list[Line]:
    """Where the role of BINDING works and what its conversation holds: of the selected job if it is that role's, else its newest."""
    app, sup = hub.app, hub.bound_sup()
    if sup:
        job, folder, conv = None, sup.project, sup
    else:
        mine = [j for j in app.everyone() if getattr(j, "group", "") == TEAM[hub.kind][0]]
        chosen = app.selected()
        job = next((j for j in mine if chosen and j.id == chosen.id), max(mine, key=lambda j: getattr(j, "began", 0.0), default=None))
        folder = app.folder(job) if job else ""
        conv = (job.conv or app.m.transcript(job)) if job else None
    tree = os.path.basename(folder.rstrip("/\\")) if folder else "—"
    fits = context(job, conv)
    bar = "—"
    if fits:
        share = min(1.0, fits[0] / fits[1])
        full = round(share * 10)
        bar = f"{'▓' * full}{'░' * (10 - full)} {share:.0%}"
    used = conv.used if conv else 0
    tokens = f"{used / 1000:.1f}k tk" if used >= 1000 else f"{used} tk" if used else "—"
    cost = sup.cost if sup else job.conv.cost if job and job.conv else None  # only a conversation started here has one
    place = "Worktree: " if folder and not sup and _wtree.note(folder) else "Folder: "  # `note` reads the disk
    state: list[Line] = []
    if sup:
        _, _, word, style = _standing(app, sup, app.everyone(), len(open_sups(app)) == 1)
        state = [[("State: ", "comment"), (word, style)]]
    notes: list[Line] = []
    if hub.kind == _wteam.CHIEF and job and (said := app.maps.line(_wmap.home(job.conv.cwd if job.conv else folder))):
        notes = [[("Map: ", "comment"), (wb._cut(clean(said), width - 7), "")]]
    return [
        *state,
        [(place, "comment"), (wb._cut(tree, width - len(place) - 2), "folder")],
        [("Ctx: ", "comment"), (bar, "")],
        [("Tokens: ", "comment"), (tokens, "")],
        [("Cost: ", "comment"), ("—" if cost is None else f"${cost:.2f}", "cost")],
        *notes,
    ]


def _binding(c: wb._Canvas, hub: Hub, r: Rect) -> None:
    y, x, height, width = r
    sup, of_sup = hub.bound_sup(), hub.bound is not None
    mine, own = hub.area == "binding", hub.cfg[hub.kind]
    c.box(y, x, height, width, "active" if mine else "border", [], [])
    y, x, width, stop = y + 1, x + 1, width - 2, y + height - 1
    end, gap, on = x + width, int(height >= 27), own["active"]
    tight = height < 14  # what can be chosen needs the rows
    state, name = "  on" if on else "  off", TEAM[hub.kind][0]
    if len(name) + 2 + len(state) >= width:  # the long name would push on/off out
        name = SHORT[hub.kind]
    who: Line = [(f" {name} ", ROLE[TEAM[hub.kind][0]] + "_chip"), (state, "" if on else "comment")]
    if of_sup:
        who = [("Supervisor ", "sup"), (sup.name if sup else "", "supb")]
    if mine and hub.find and (sup or not of_sup):  # here it is on the screen in every window, wherever the list stands
        names = hub.models()
        count = f"  {sum(map(hub._found, names))} of {len(names)}"
        typed = hub.find[-max(1, width - 9 - len(count) - 11 * tight) :]
        who = [("Find: ", "cyan"), (typed + "_", "bold"), (count, "comment")]
    title = "BINDING" if tight else "BINDING & TELEMETRY"
    c.raw(y, x, " " * width, "base_bar")
    c.put(y, x + 1, [("▶ " if mine else "⚙ ", "orangeb_bar"), (title, "orangeb_bar"), *([("  ", ""), *who] if tight else [])], end)
    if not tight:
        c.put(y + 1, x + 1, who, end)
    # what the role can do is always there as a whole: one with a shell must not look as if it could only read
    where = "claude" if of_sup else _wteam.platform(own)
    tools = f"none, {FIXED}" if of_sup else _wteam.limits(hub.kind, where)
    foot: list[Line] = [
        *([] if tight else [[]]),
        [("TOOLS", "comment")],
        *([("  " + tools[a:b], "")] for a, b in wb._layout(tools, width - 4)),
    ]
    stop -= len(foot)
    if stop <= y:  # what it can do stays whole, without its heading
        del foot[0]
        stop += 1
    for i, ln in enumerate(foot):
        c.put(stop + i, x + 1, ln, end)
    y += 1 if tight else 2 + gap

    for a, b in wb._layout(hub.bad, width - 2) if hub.bad and not of_sup else ():
        c.put(y, x + 1, [(hub.bad[a:b], NEEDS)], end)
        y += 1
    if of_sup and not sup:  # `+ add`, or none yet: there is nothing to show, and no role in its place
        for i, (a, b) in enumerate(wb._layout("No Supervisor is marked. Enter on + add makes one.", width - 2)[: max(0, stop - y)]):
            c.put(y + i, x + 1, [("No Supervisor is marked. Enter on + add makes one."[a:b], "comment")], end)
        return
    lines: list[tuple[Line, str]] = [(ln, "") for ln in _telemetry(hub, width)]  # and the background of its row
    lines += [([], "")] * gap
    clicks: dict[int, str] = {}  # line -> `kind:text` of its entry; a heading has none
    at, before = 0, ""
    marked = hub.bind if mine else -1
    for i, (kind, text, chosen, why) in enumerate(hub.entries()):
        me = i == marked
        bg = "_sel" if me else "_row" if chosen else ""
        if kind == "model":
            before = "model"  # `find` has its heading
        if kind != before:
            lines += [([], "")] * (gap if before else 0)
        start, entry = len(lines), f"{kind}:{text}"  # `text` is another one further down
        if kind == "find":
            at = len(lines) if me else at
            lines.append(([("MODEL", "comment"), ("" if hub.find else "  type to search", "cyan" + bg)], bg))
            if hub.find and me and not any(map(hub._found, hub.models())):
                lines.append(([("  none found, Esc clears", "comment")], ""))
                at += 1
        elif kind in ("platform", "model", "effort"):
            if kind != before:
                lines.append(([(kind.upper(), "comment")], ""))
                start = len(lines)
            at = len(lines) if me else at
            best = "  recommended" if not sup and where == "claude" and text == _wteam.ROLES[hub.kind].model else ""
            tone = "comment" if why else "model" if kind == "model" else ""
            lines.append(([("▶ " if chosen else "  ", bg), (text, tone + bg), (best, "comment" + bg)], bg))
        elif kind == "team":
            at = len(lines) if me else at
            text = ("switch it off" if on else "switch it on") if text == ROWS["switch"] else text
            text += f": {'on' if own.get('worktree') else 'off'}" if text == ROWS["tree"] else ""
            lines.append(([("  " + text, ("comment" if why else "bold" if me else "") + bg)], bg))
        else:
            at = len(lines) if me else at
            if kind == "constraints":
                lines.append(([("ACTIONS & RULES", "comment")], ""))
                start = len(lines)
                at = len(lines) if me else at
            name = {"start": "START", "constraints": "RULES", "reset": "Reset Role Context"}.get(kind, "PROMPT")
            if hub.chatting and hub.armed and kind in ("prompt", "reset"):
                name = f"[{'E' if kind == 'prompt' else 'X'}] {name}"
            edits = "  Enter asks first" if kind == "reset" else "  Enter edits"
            does = f"  Enter: on {_wteam.PLATFORMS[where]}" if kind == "start" else edits if me else ""
            if sup:
                does = "  Enter: its chat" if kind == "start" else "  fixed" if why else ""
            lines.append(([(name, ("bold" if me else "comment") + bg), (does, "cyan" + bg)], bg))
            mark = "• " if kind == "constraints" else "  "
            for rule in (why if sup else own.get(kind, "")).split("\n"):
                text = clean(rule.strip().removeprefix("-").strip())
                for k, (a, b) in enumerate(wb._layout(text, width - 4) if text else ()):
                    lines.append(([(mark if k == 0 else "  ", "comment"), (text[a:b], "")], ""))
        clicks.update((n, entry) for n in range(start, len(lines)))
        before = kind
    room = max(0, stop - y)
    first = max(0, min(at - room // 2, len(lines) - room)) if mine else 0
    if mine and hub.held[0] == hub._mark:  # a second click there must not find another entry
        first = max(0, at - max(0, min(hub.held[1] - y, room - 1)))
    for i, (line, bg) in enumerate(lines[first : first + room]):
        if i == room - 1 and first + room < len(lines) and not (mine and first + i == at):
            line, bg = [("  …", "comment")], ""
        if bg:
            c.raw(y + i, x, " " * width, "base" + bg)
        c.put(y + i, x + 1, line, end)
        if first + i in clicks and line != [("  …", "comment")]:
            hub.app.v.spots.append((y + i, x, end, f"bind:{clicks[first + i]}"))


def _tabs(c: wb._Canvas, hub: Hub, r: Rect, jobs: Sequence[Any]) -> None:
    y, x, _, width = r
    at = x
    for i, name in enumerate(TABS):
        me = i == (3 if hub.kanban else hub.tab)
        name = name if width >= 60 or not (hub.kanban or hub.only) else name.split("/")[0].split(" ")[0]
        at = c.put(
            y,
            at,
            [
                (
                    f"{'▶' if me and hub.area == 'tabs' else ' '}{name} ",
                    ("bold_sel" if hub.area == "tabs" else "bold_row") if me else "comment",
                )
            ],
            x + width,
        )
    running = sum(wb._sign(j)[0] == "*" for j in jobs)  # not one that is quiet
    notes = [(f"  {running} running", BUSY)] if running else []
    if hub.only and (hub.kanban or not hub.tab):
        twice = " (2x)" if hub.armable and not hub.armed else ""  # the first Esc arms the actions
        notes = [(f"  only {SHORT[hub.kind]}{more}", "cyan") for more in ("" if hub.kanban else f", Esc shows all{twice}", "")]
    note: Line = next(([n] for n in notes if at + wid(n[0]) <= x + width), [])
    c.put(y, x + width - wb._width(note), note, x + width)
    c.raw(y + 1, x, "─" * width, "dark")


def _lines(c: wb._Canvas, hub: Hub, lines: Sequence[Line], r: Rect) -> None:
    """A long text, `hub.scroll` lines down; where that is stands in the row above."""
    y, x, height, width = r
    if height < 1:
        return
    hub.app.page = max(1, height - 1)
    hub.most = max(0, len(lines) - height)
    hub.scroll = max(0, min(hub.scroll, hub.most))
    for i, ln in enumerate(lines[hub.scroll : hub.scroll + height]):
        c.put(y + i, x, ln, x + width)
    if len(lines) > height:
        text = f" {hub.scroll + 1}-{hub.scroll + height} of {len(lines)} · PgUp/PgDn"
        c.put(y - 1, x + width - len(text), [(text, "comment")], x + width)


def _coloured(ln: str) -> Line:
    style = {"+": "green", "-": "red", "@": "cyan"}.get(ln[:1], "bold" if ln.startswith(("diff ", "new file")) else "")
    return [(ln, style)]


@lru_cache(maxsize=8)
def _diff_rows(lines: tuple[str, ...], width: int) -> list[Line]:
    """The rows of a diff. A long line goes on in the next row; what cannot be seen in a file is named."""
    out: list[Line] = []
    for ln in lines:
        ln = ln[:LONG] + " …" if len(ln) > LONG else ln.removesuffix("\r")
        ln = clean(ln if ln.isprintable() else wb._reveal(ln))
        out += [_coloured(ln)] if wid(ln) <= width else chat.wrap(_coloured(ln), width, " ")
    return out


def _changes(c: wb._Canvas, app: Any, job: Any, r: Rect) -> None:
    """The CLI that is open for this job, else the changes in its folder, or those of the pull request."""
    y, x, height, width = r
    repo, folder = app.hub.repo, app.folder(job) if job else ""
    if app.pane and app.pane.shown and height >= 3 and not repo.preview:
        wb._window(c, app, y, x, width, height)
        return
    if repo.shown != folder:
        repo.shown, app.hub.scroll = folder, 0
    if repo.preview:
        head: Line = [(f"PR #{repo.preview[0]}", "goldb"), ("  all its changes", "comment")]
        lines = tuple(repo.preview[1])
    elif not folder:
        c.put(y, x, [("The folder of this agent is not known, or it belongs to another user.", "comment")], x + width)
        return
    else:
        busy, since = repo.reading
        secs = time.monotonic() - since if busy == folder else 0
        wait = f"reading… {secs:.0f} s" if secs > 1.5 else "" if folder in repo.head else "reading…"
        head = [(f"  {repo.head.get(folder, '')}", "comment"), (f"  {wait}" if wait else "", BUSY)]
        lines = repo.changes.get(folder, ())
    rows = _diff_rows(lines, width)
    room = width - (32 if len(rows) > height - 1 else 0)  # where in the text one is stands on the right
    if not repo.preview:
        short = clean(folder)
        while wid(short) > max(6, room - wb._width(head)):  # the end of its name says most
            short = "…" + short[2:]
        head.insert(0, (short, "bold"))
    c.put(y, x, head, x + room)
    if not rows and not repo.preview and folder in repo.changes:
        c.put(y + 2, x, [("Nothing here that is not committed. /open shows the real CLI of a finished session.", "comment")], x + width)
    _lines(c, app.hub, rows, (y + 1, x, height - 1, width))


SNIPPET = 8  # rows of a diff in the chat of a role
TALK = 9  # rows the conversation or the diff of a role keeps before PROOF and the keys get any


@lru_cache(maxsize=4)
def _proof(lines: tuple[str, ...]) -> tuple[list[str], int, int, int, tuple[str, ...]]:
    """(changed files, lines added, deleted, how many of the files are new and not counted, the first hunk) of `read_changes`."""
    files: list[str] = []
    new: list[str] = []
    added = gone = hunks = 0
    inside = False
    first: list[str] = []
    for ln in lines:
        if ln.startswith("new file  "):
            new.append(ln[10:])
        elif ln.startswith("diff --git "):
            files.append(ln.rpartition(" b/")[2])
            inside = False
        elif ln.startswith("@@"):
            inside, hunks = True, hunks + 1
        elif inside:
            added += ln.startswith("+")
            gone += ln.startswith("-")
        if inside and hunks == 1 and len(first) < SNIPPET:
            first.append(ln)
    return files + new, added, gone, len(new), tuple(first)


def _checks(pull: Pull | None) -> Line:
    """What the checks of the pull request of this very commit say, "—" without one."""
    if not pull or pull.note:
        return [("—", "comment")]
    good = pull.passed + pull.skipped == pull.total
    return [(f"{pull.passed}/{pull.total} {'✔' if good else '✖'}", GOOD if good else BAD)]


def _proofs(lines: tuple[str, ...] | None, pull: Pull | None, width: int) -> list[Line]:
    """The PROOF line of the chat of a role, in as many rows as it needs."""
    files, added, gone, new, _ = _proof(lines or ())
    what: Line = [("—", "comment")]
    if files:
        cut = any(ln.startswith("… the diff is longer") for ln in lines or ())
        count = "new, not counted" if new == len(files) else f"+{added} -{gone}{'…' if cut else ''}"
        more = f" +{len(files) - 1} more" if len(files) > 1 else ""
        what = [(wb._cut(files[0], max(8, width - 32)) + more, "bold"), (f" ({count})", "")]
    parts: list[Line] = [
        [("PROOF: ", "purpleb"), *what],
        [("Tests: ", "comment"), *_checks(pull)],
        [("Guardrails: Lint — · Types — · Dep —", "comment")],
    ]
    rows: list[Line] = [parts[0]]
    for part in parts[1:]:
        if wb._width(rows[-1]) + 3 + wb._width(part) <= width:
            rows[-1] = [*rows[-1], (" │ ", "dark"), *part]
        else:
            rows.append(part)
    return rows


def _role_chat(c: wb._Canvas, app: Any, job: Any, r: Rect) -> None:
    """The chat of the role that was chosen, or the diff of its folder, above what proves its work."""
    y, x, height, width = r
    hub, repo, end = app.hub, app.hub.repo, x + width
    if height < 1:
        return
    role, folder = SHORT[hub.kind], app.folder(job) if job else ""
    at = max(x, end - 17)  # both tabs
    c.put(y, x, [(wb._cut(f"▣ {role.upper()} CHAT & VERIFY", at - x - 1), ROLE.get(role, "") + "b")], at)
    for face, name in enumerate(("[1] Chat", "[2] Diff")):
        stop = c.put(y, at, [(name, "bold_row" if face == hub.face else "comment")], end)
        app.v.spots.append((y, at, stop, f"face:{face}"))
        at = stop + 1
    lines = repo.changes.get(folder) if folder else None
    pull = repo.pull(folder) if folder else None
    proof = _proofs(lines, pull, width)[: max(1, min(3, height // 4))] if height > 1 else []
    keys = hub.keys() if height > 5 else []
    armed = hub.armed
    badges: list[str] = []
    for badge in (BADGES[k] for k in "YRDN" if k in keys):
        if badges and wid(badges[-1]) + 2 + wid(badge) <= width:
            badges[-1] += "  " + badge
        else:
            badges.append(badge)
    if hub.armable and not armed:
        proof.append([("[Esc] Actions", "comment")])
    else:
        proof += [[(row, "goldb")] for row in badges]
    proof = proof[: max(1, height - 1 - TALK)]  # in a low window the last of them go; PROOF itself stays
    for i, ln in enumerate(proof):
        c.put(y + height - len(proof) + i, x, ln, end)
    y, height = y + 1, height - 1 - len(proof)
    if not job:
        if height > 0:
            c.put(y, x, [(f"No conversation of {role} yet.", "comment")], end)
    elif hub.face:
        if repo.shown != folder:
            repo.shown, hub.scroll, hub.jump = folder, 0, True
        said = repo.head.get(folder, "reading…") if folder else "the folder of this agent is not known"
        audit: list[Line] = [[("GUARDRAILS AUDIT VERIFICATION", "purpleb")]]
        audit += [[(f"  {name:<12}", "comment"), ("—", "comment")] for name in ("Lint", "Typecheck", "DepGraph")]
        audit.append([("  Unit Tests  ", "comment"), *_checks(pull)])
        diff = _diff_rows(lines, width) if lines else [[("no diff to show", "comment")]]
        # the audit is all "—": where it would leave no room for the diff, it goes below it
        rows = [*audit, [], *diff] if height >= len(audit) + TALK else [*diff, [], *audit]
        if height > 1 and hub.jump and lines:  # in a low window the head of a diff would fill all of it
            hub.jump = False
            changed = (
                i for i, ln in enumerate(rows) if ln and ln[0][0][:1] in ("+", "-") and not ln[0][0].startswith(("+++", "---"))
            )
            if (at := next(changed, 0)) + 3 > height - 1:
                hub.scroll = at - (height > 3)
        if height > 1:
            c.put(y, x, [(said, "comment")], end - (32 if len(rows) > height - 1 else 0))
            _lines(c, hub, rows, (y + 1, x, height - 1, width))
    elif height >= 4:
        files, *_, hunk = _proof(lines or ())
        room = max(0, min(SNIPPET, height - TALK - 4))  # what the messages leave
        extra = [[("DIFF ", "purpleb"), (files[0], "bold")], *_diff_rows(hunk, width)[:room], []] if hunk and room else []
        wb._conversation(c, app, job, y, x, width, height, role, extra)


@lru_cache(maxsize=512)
def _masked(text: str) -> str:
    """Text of a session as it may be shown: without secrets, which an escape sequence in the middle would hide."""
    return _wpool.masked(text)


@lru_cache(maxsize=512)
def _evidence(name: str, inp: str, text: str) -> tuple[str, list[str]]:
    """(a command, the last lines it printed). All of it is masked before anything is cut."""
    try:
        d = json.loads(inp)
        if redact.sensitive_input(name, d):
            return "it reads or writes a file with secrets: not shown", []
        d = {k: _masked(said.strip()) for k, v in d.items() if (said := wb.plain(v))}
        command = wb._target(json.dumps(d)) + (" …" if "\n" in d.get("command", "") else "")
    except (ValueError, AttributeError, TypeError, RecursionError):  # it is still being written
        command = wb._target(_masked(inp))
    return command, [ln for ln in _masked(text).split("\n") if ln.strip()][-2:]


@lru_cache(maxsize=16)
def _result(text: str, width: int) -> list[Line]:
    return chat.fmt(_masked(text).strip("\n"), width)


def _trace(c: wb._Canvas, app: Any, job: Any, everyone: Sequence[Any], r: Rect) -> None:
    """The reviewers' jobs, and of one of them the result with every command it ran."""
    y, x, height, width = r
    hub, jobs = app.hub, reviews(everyone)
    if not jobs:
        c.put(y, x, [("No reviewer has worked yet.", "comment")], x + width)
        return
    ids = [j.id for j in jobs]
    at = ids.index(job.id) if job and job.id in ids else 0
    if not (job and job.id in ids) and hub.scroll and hub.mark[0] in ids:  # a new job does not take away what is being read
        at = ids.index(hub.mark[0])
    room = min(len(jobs), max(1, height // 3))
    first = max(0, min(at - room // 2, len(jobs) - room))
    for i, j in enumerate(jobs[first : first + room], first):
        bg = "_row" if i == at else ""
        if bg:
            c.raw(y, x, " " * width, "base_row")
        kind = "needs" if j.needs_you else j.state if j.state in SIGNS else "done" if j.state in wb.FINISHED else "idle"
        if getattr(j, "alert", "") and not j.needs_you:
            kind = "failed"
        sign, style = SIGNS[kind]
        if kind == "done" and j.state == "stopped":
            style = "comment"
        secs = wb._secs(j, dt.datetime.now(dt.UTC))
        tail = f" {wb._ago(secs) if secs is not None else '':>6}"
        said = [(_masked(j.description), "bold" + bg), (f"  {_masked(j.result or j.now)}", "comment" + bg)]
        c.put(y, x, [(f"{sign} ", style + bg), *said], x + width - 7)
        c.put(y, x + width - 7, [(tail, "comment" + bg)], x + width)
        y += 1
    j, items = jobs[at], app.items(jobs[at])
    c.raw(y, x, "─" * width, "dark")
    lines: list[Line] = [[("RESULT", "purpleb"), (f"  {j.state}", OF_STATE.get(j.state, "comment"))]]
    last = next(filter(None, map(_wpool._said, reversed(items))), "")
    if last:
        lines += _result(last, width)
    else:
        lines += [[(_masked(i.text), "comment")] for i in items if i.kind == "note"] or [[("none yet", "comment")]]
    runs = [i for i in items if i.kind == "tool" and wb._kind(i.name) == "run"]
    many = f"{len(runs)} command{'s' if len(runs) != 1 else ''} it ran, the newest first"
    if items and all(i.kind == "note" for i in items):
        many = "not known"
    lines += [[], [("EVIDENCE", "purpleb"), (f"  {many}", "comment")]]
    starts = {"": 0}
    for run in reversed(runs):
        starts[run.id] = len(lines)
        sign, style = {"ok": ("✔", GOOD), "run": ("◐", BUSY)}.get(run.status, ("✖", BAD))
        command, out = _evidence(run.name, run.inp, run.text)
        lines.append([(f"{sign} ", style), ("$ ", "comment"), (command, "")])
        lines += [[("    " + ln, "comment")] for ln in out]
    shown, run_id, was = hub.mark
    if shown != j.id:
        hub.scroll = 0
    elif hub.scroll:  # newer commands came above the one that is being read
        hub.scroll += starts.get(run_id, was) - was
    _lines(c, hub, lines, (y + 1, x, height - (y + 1 - r[0]), width))
    top = max((n, i) for i, n in starts.items() if n <= hub.scroll)
    hub.mark = j.id, top[1], top[0]


def _kanban(c: wb._Canvas, hub: Hub, jobs: Sequence[Any], job: Any, r: Rect) -> None:
    y, x, height, width = r
    now_keys = hub.keys()
    armed = hub.armed
    merge, flag = "Y" in now_keys, "N" in now_keys
    labels = {SUPERVISOR: "SUPERVISOR", **{TEAM[kind][0]: label for kind, label in LABELS.items()}}
    columns, now = lanes(jobs), dt.datetime.now(dt.UTC)
    heads = [wid(name) + len(str(len(column))) + 3 for (name, _), column in zip(LANES, columns, strict=True)]
    full = sum(map(bool, columns)) or len(LANES)
    # an empty column is as wide as its heading, the others share the rest
    share = (width - sum(n for n, column in zip(heads, columns, strict=True) if not column)) // full if any(columns) else width // full
    at = x
    for k, ((name, style), column) in enumerate(zip(LANES, columns, strict=True)):
        size = share if column or not any(columns) else heads[k]
        end = at + size - 2
        if k:
            for yy in range(y, y + height):
                c.raw(yy, at - 1, "│", "dark")
        style = wb.done_colour(column) if name == "DONE" else style
        c.raw(y, at, " " * (end - at), style + "_chip")
        c.put(y, at, [(name, style + "_chip"), (f" {len(column)}", style + "_chip")], end)
        # a card has a frame where the column has the rows and cells for one; in a lower window it goes without
        edge = int(height >= 6 and end - at >= 6)
        inner = end - at - 2 * edge
        cards, most = [], 2 if inner >= 20 else 3  # rows of a title
        for j in column:
            keys: list[str] = []
            if edge and j.needs_you:
                marked = bool(job and j.id == job.id)
                keys = ["[Y] Merge"] * (armed and merge and marked) + ["[Enter] Chat"] + ["[N] PIP"] * (armed and flag and marked)
                keys += ["[Esc] Actions"] * (not armed and marked and (merge or flag))
                if wid("  ".join(keys)) <= inner:
                    keys = ["  ".join(keys)]
                keys = keys[: max(0, height - 6)]
            fit = max(1, min(most, height - 5 - len(keys))) if edge else most
            title = clean(j.description or wb.team(j))
            spans = [(a, b) for a, b in wb._layout(title, inner) if a < b]
            lines = [title[a:b].strip() for a, b in spans[:fit]]
            if len(spans) > fit:
                lines[-1] = wb._cut(title[spans[fit - 1][0] :].strip(), inner)
            cards.append((lines, keys))
        here = next((i for i, j in enumerate(column) if job and j.id == job.id), 0)
        sizes = [len(t) + len(keys) + 1 + 2 * edge for t, keys in cards]
        air = int(not edge and sum(sizes) + len(sizes) <= height - 1)
        first, room = 0, height - 1 - (sum(sizes) + air * len(sizes) > height - 1)
        while first < here and sum(sizes[first : here + 1]) > room:
            first += 1
        yy, i = y + 1, first
        while i < len(column) and yy + sizes[i] <= y + 1 + room:
            j, bg = column[i], "_row" if job and column[i].id == job.id else ""
            lines, keys = cards[i]
            if edge:
                tint = ROLE.get(wb.team(j), "comment")
                frame, label = NEEDS if j.needs_you else "border", labels.get(j.group, "")
                top: Line = [(label, tint + "_chip")] if label and wid(label) + 6 <= end - at else []
                c.box(yy, at, sizes[i], end - at, frame, top, [])
            if bg:
                for n in range(yy + edge, yy + sizes[i] - edge):
                    c.raw(n, at + edge, " " * inner, "base_row")
            left, right, row = at + edge, end - edge, yy + edge
            for text in lines:
                c.put(row, left, [(text, ROLE.get(wb.team(j), "") + "b" + bg)], right)
                row += 1
            sign, colour, _ = wb._sign(j)
            secs = wb._secs(j, now)
            what: Line = [(wb._ROUND.get(sign, sign + " "), colour + bg), (wb.team(j, True), ROLE.get(wb.team(j), "comment") + bg)]
            what += [
                (f" {wb._ago(secs)}" if secs is not None else "", "comment" + bg),
                (f" {j.needs_you or j.now or j.result}", "comment" + bg),
            ]
            c.put(row, left, what, right)
            for n, text in enumerate(keys, 1):
                c.put(row + n, left, [(text, NEEDS + bg)], right)
            yy += sizes[i] + air
            i += 1
        above, below = f"▲ {first} " if first else "", f"▼ {len(column) - i} more" if i < len(column) else ""
        if above or below:
            c.put(y + height - 1, at, [(above + below, "comment")], end)
        at += size


def _pool(c: wb._Canvas, app: Any, job: Any, r: Rect) -> None:
    """What each role of the team was given, who does it, what came out and whether the Chief of Staff has it."""
    y, x, height, width = r
    pool, cwd = app.m.pool, (app.folder(job) if job else "") or app.v.cwd
    head: Line = [("Pool of the roles", "cyanb")]
    for chief in [r for r in app.m.roots if r.team and not r.closing]:
        n, state = pool.auto.get(chief.id, 0), "running" if chief.busy else chief.state
        head.append((f"  CoS {chief.backend.name} #{chief.n} {state}, by itself {n} of {_wpool.MOST}", "comment"))
    if pool.why:
        head.append((f"  not saved: {pool.why}", "yel"))
    c.put(y, x, head, x + width)
    lines: list[Line] = [
        [(f"Report of brief {r.brief} ({r.state}): ", "comment"), (pool.reported(app, r), GOOD if r.chief == "received" else BUSY)]
        for r in reversed(getattr(pool, "reports", {}).values())
        if _wpool.where(r.folder) == _wpool.where(cwd)
    ]
    lines += [[]] if lines else []
    for run in pool.shown(cwd):
        sign, style = SIGNS.get("needs" if run.needs else run.state, ("○", "comment"))
        secs = _clock((run.ended or time.time()) - run.began)
        name, tint = SHORT.get(run.role, run.role), ROLE.get(SHORT.get(run.role, ""), "")
        lines.append([(f"{sign} ", style), (name, tint + "b"), (f"  {run.platform} {run.model}", "comment")])
        lines[-1] += [(f"  {run.needs or run.state} {secs}", style), (f"  {wb._cut(run.folder, 40)}", "folder")]
        lines.append([(f"  {run.title}", "bold")])
        if said := [ln for ln in run.result.split("\n") if ln.strip()]:
            text = " / ".join(said)
            spans = wb._layout(text, width - 4)
            lines += [[(f"  {text[a:b]}", "")] for a, b in spans[:3]]
            if len(spans) > 3:
                lines[-1].append((" …", "comment"))
        if chief_has := pool.chief(app, run):
            style = {"received": GOOD, "sent": BUSY}.get(run.chief, NEEDS if chief_has.startswith("waiting, none") else "comment")
            lines.append([("  Chief of Staff: ", "comment"), (chief_has, style)])
        lines.append([])
    empty: Line = [("no role has had a job yet: /team starts the team or one role of it", "comment")]
    _lines(c, app.hub, lines or [empty], (y + 2, x, height - 2, width))


def _panel_size(height: int, rows: int) -> int:
    return min(height, max(min(height, 6), min(rows + 2, height * 2 // 3)))


def _gate(c: wb._Canvas, app: Any, r: Rect, job: Any) -> int:
    """A request for permission, else a pull request with finished checks, at the bottom of the panel; the rows used."""
    y, x, height, width = r
    hub, p = app.hub, app.panel()
    if p:
        if height < 14:  # no room for its frame
            rows = wb._panel_rows(p, width - 4)
            size = _panel_size(height, len(rows))
            place = len(f"lines {len(rows)}-{len(rows)} of {len(rows)} · PgUp/PgDn") + 1 if len(rows) > size - 2 else 0
            count = len(f"(1 of {p.waiting}) ") if p.waiting > 1 else 0
            if count + wid(clean(p.title)) + place > width - 6:  # its frame cuts it, and the tool is part of the request
                rows = [p.title[a:b] for a, b in wb._layout(p.title, width - 4)] + rows
                size = _panel_size(height, len(rows))
            wb._panel(c, app, p, y + height - size, x, width, size, rows)
            return size
        name = f"◈ PERMISSION · {p.title}" + (f"  1 of {p.waiting}" if p.waiting > 1 else "")
        names = [name[a:b] for a, b in wb._layout(name, width - 8)]  # the tool is part of the request
        text: list[Line] = [[(t, "goldb_gate")] for t in names[:3]]
        rows = [*names[3:], *wb._panel_rows(p, width - 8)]
        body = max(2, min(len(rows), height * 2 // 3 - len(text) - 4 - len(p.choices)))
        app.panel_scroll = max(0, min(app.panel_scroll, len(rows) - body))
        first = app.panel_scroll
        text += [[(t, "_gate")] for t in rows[first : first + body]]
        if len(rows) > body:
            text.append([(f"lines {first + 1}-{first + body} of {len(rows)} · PgUp/PgDn", "gold_gate")])
        size = _shade(c, r, [*text, *([(t, "bold_gate")] for t in p.options()), [(p.keys, "comment_gate" if p.choices else "bold_gate")]])
        app.panel_drawn(first, min(len(rows), first + body), len(rows), width - 4)  # wrapped narrower than by `_panel`
        return size
    if waits := app.v.chat and not app.confirm and app.m.pool.waits_of(app._in_supervisor()):  # else its frame shows below
        return _waiting(c, app, r, waits)
    pull = hub.repo.pull(app.folder(job)) if job and height >= 12 else None
    if not pull:
        return 0
    hub.gate, hub.gate_job = pull, job.id
    word = "MERGING" if hub.repo.merging == pull else "NOT READY" if pull.why else "READY"
    skipped = f", {pull.skipped} skipped" if pull.skipped else ""
    name = f"◈ QA GATE · PR #{pull.number} {word} · {pull.repo}"
    # in a low view of one role its messages and its diff come first: only the name and why it is not ready stay
    low = hub.chatting and height < 20 and hub.area != "gate"
    tint = "bold_gate" if word == "MERGING" else "goldb_gate"  # a merge under way does not wait for the user
    lines: list[Line] = [[(name[a:b], tint)] for a, b in wb._layout(name, width - 8)[: 1 if low else None]]
    if not low:
        lines.append([(f"{pull.passed}/{pull.total} checks passed{skipped} · {pull.title}", "_gate" if word == "MERGING" else "gold_gate")])
    bad = " · ".join(filter(None, (pull.why, pull.note)))
    lines += [[(bad[a:b], "red_gate")] for a, b in (wb._layout(bad, width - 8)[: 1 if low else 3] if bad else ())]
    if hub.area == "gate":
        rows = hub.choices()
        hub.gate_row = min(hub.gate_row, len(rows) - 1)
        lines += [[(f"{'❯' if i == hub.gate_row else ' '} {name}", "bold_gate")] for i, name in enumerate(rows)]
    else:
        lines.append([(f"↓ below the last row: {', '.join(hub.choices())}", "comment_gate")])
    return _shade(c, r, lines)


def _waiting(c: wb._Canvas, app: Any, r: Rect, waits: Sequence[Any]) -> int:
    """The approved brief that waits, at the bottom of the chat of its Supervisor, with its two choices; the rows used."""
    y, x, height, width = r
    first, send, back = waits[0], "[Send now]", "[Take back]"
    if app.wait_seen[0] is not first:  # a click counts for this one only, and not at once
        app.wait_seen = (first, time.monotonic())
    more = f" (+{len(waits) - 1} more)" if len(waits) > 1 else ""
    why = app.m.pool.waits_for(app, first)
    # yellow only for a paused one: the others are sent by themselves
    head, tone, frame = ("goldb_gate", "gold_gate", "gold_gate") if first.paused else ("bold_gate", "_gate", "comment_gate")
    lines: list[Line] = [[(f"◈ APPROVED, NOT SENT · {first.brief}{more}", head)]]
    lines += [[(why[a:b], tone)] for a, b in wb._layout(why, width - 8)[:2]]
    lines.append([(clean(_wsuper.title(first.text)), "comment_gate")])
    lines.append([(send, "bold_gate"), ("   ", "_gate"), (back, "bold_gate"), ("   or Enter on an empty line", "comment_gate")])
    size = _shade(c, r, lines, frame)
    row, at = y + height - 2, x + 3  # the last line inside the frame of `_shade`
    app.v.spots.append((row, at, at + len(send), "wait:send"))
    app.v.spots.append((row, at + len(send) + 3, at + len(send) + 3 + len(back), "wait:back"))
    return size


def _confirm(c: wb._Canvas, app: Any, r: Rect) -> None:
    """The question of `app.confirm`, over the bottom of `r`. It counts as shown only as a whole.
    The sign of the chosen row is left out of what it quotes."""
    q = app.confirm
    width = min(r[3], 76) if q.centred else r[3]
    lines: list[Line] = []
    for left_out in ((), (q.spare,), (q.spare, "keys")):
        asked = (clean(ln).replace("❯", "") for ln in q.lines if ln not in left_out)
        lines = [[(ln[a:b], "goldb_gate")] for ln in asked for a, b in wb._layout(ln, width - 8)]
        names = (q.keep, q.yes, *(n for n, _ in q.more))
        lines += [[(f"{'❯' if i == q.row else ' '} {name}", "bold_gate")] for i, name in enumerate(names)]
        lines += [] if "keys" in left_out else [[(f"↑/↓ to choose · Enter to confirm · Esc: {q.keep.lower()}", "comment_gate")]]
        if len(lines) + 2 <= r[2]:
            break
    else:
        app.confirm, app.v.msg = None, f"{q.no}: the window is too low for the question"
        c.raw(c.h - 1, 0, " " * (c.w - 1), "")  # the status line was drawn before
        _status(c, app)
        return
    if q.centred:
        r = ((r[2] - len(lines) - 2) // 2, (r[3] - width) // 2, len(lines) + 2, width)
    _shade(c, r, lines)
    q.drawn, q.since = True, q.since or time.monotonic()


def _help(c: wb._Canvas, app: Any, r: Rect) -> None:
    """What `?` shows, as Claude Code does. A low window leaves out the last ones, and none is too long for two columns at 80."""
    rows = ["/ for commands", "Ctrl+C twice to leave", "Esc twice to clear the text"]
    if app.v.chat:
        rows += ["Enter to send", "Esc to interrupt", "← on an empty line: back to Flow"]
    else:
        rows += [
            "Enter or → to open a row",
            "← to the roles, ↑ to platforms",
            "↑ above the first row: the tabs",
            "Enter with text: new conversation",
        ]
    rows += ["↑/↓ to choose, or earlier texts", "@ for files, in Flow a platform", "\\ + Enter or Ctrl+J: a new line"]
    rows += ["Ctrl+O to show all detail", "Ctrl+T to toggle the tasks", "Ctrl+U/K/W cut, Ctrl+Y pastes"]
    rows += ["Ctrl+A/E start, end of the line", "Ctrl+L to redraw", "Alt+P: model and effort", "? for shortcuts"]
    if not (app.v.chat or app.v.buf):  # they are keys only then
        rows += ["empty input, Esc, then one key:", "0 all, 1 2 D views", "E prompt, R re-run, X reset", "Y confirm & pass, N flag PIP"]
    rows += ["@role text: send it to that role"]
    most = max(map(wid, rows)) + 3
    columns = max(1, (r[3] - 8) // most)
    del rows[max(1, r[2] - 2) * columns :]
    high = -(-len(rows) // columns)
    _shade(c, r, [[(("".join(t + " " * (most - wid(t)) for t in rows[i::high])).rstrip(), "_gate")] for i in range(high)])


def _shade(c: wb._Canvas, r: Rect, lines: Sequence[Line], frame: str = "gold_gate") -> int:
    """The gate at the bottom of `r`, framed, on its own background; the rows used."""
    y, x, height, width = r
    size, left, end = len(lines) + 2, x + 1, x + width - 2
    y += height - size
    for i in range(size):
        c.raw(y + i, x, " " * width, "base_gate")
    c.raw(y, left, "╭" + "─" * (width - 4) + "╮", frame)
    c.raw(y + size - 1, left, "╰" + "─" * (width - 4) + "╯", frame)
    for i, ln in enumerate(lines, y + 1):
        c.raw(i, left, "│", frame)
        c.raw(i, end, "│", frame)
        c.put(i, x + 3, ln, end - 1)
    return size


def _input(c: wb._Canvas, app: Any, y: int, height: int, text: tuple[list[str], int, int], who: str) -> None:
    hub, v, w = app.hub, app.v, c.w
    rows, row, col = text
    mine = hub.area == "input" and not app.picker and not app.bar.state and not app.confirm
    keys = _fit(_box_keys(app), w - 8)
    armed = hub.armed
    c.box(y, 0, height, w, "gold" if armed else "active" if mine else "border", [], [(keys, "dim")] if keys else [])
    app.header_width = w - 8
    info: Line = [(wb._cut(app.header(), w - 8), "dim")]
    c.put(y, w - 4 - wb._width(info), [(" ", ""), *info, (" ", "")], w - 1)
    x = 5 + wid(who)
    body = height - 2
    first = max(0, min(row - body + 1, len(rows) - body))
    if not first:
        c.put(y + 1, 2, [("❯ ", "b"), (who, "")], w - 2)
    for i, ln in enumerate(rows[first : first + body]):
        c.put(y + 1 + i, x, [(ln, "")], w - 1)
    if not v.buf and not app.picker and not app.confirm:
        shown = app.selected() if hub.chatting and not v.chat else None
        target = shown.id if shown else v.target if v.chat else ""
        why = hub._no_resend(shown) if shown else app.refusal(target) if target else ""  # the reason Enter would give
        say = why or ("type a message" if target else "type its first message") + ": it resumes this session" * ("(resume" in who)
        say, style = say if mine else "" if hub.kanban else "type a message", "yel" if why else "dim"
        if armed:
            say, style = "ACTION: press one key, or Esc to go back", "goldb"
        c.put(y + 1, x + 1, [(say, style)], w - 2)
    v.caret = mine or bool(app.picker and app.picker.tab == "new" and app.picker.field in (1, 2))
    if mine:
        v.cursor = (y + 1 + row - first, min(x + col, w - 2))


def _fit(keys: list[str], width: int) -> str:
    while len("  ".join(keys)) > width:
        del keys[-2]
    return "  ".join(keys)


def _box_keys(app: Any) -> list[str]:
    return [] if app.picker or app.confirm else ["/ for commands", "@ for files", "Alt+P model", "? for shortcuts"]


# the messages that ask the user to act; at the end only, a title or an error text may hold the same words
_ACT = re.compile(
    r"needs you( \(\+\d+ more\))?$|^a request (waits|came up): |a brief waits: answer it first$"
    r"|: a session waits for your permission first$|^it waits for your answer: "
    r"|send it( on)? or take it back( at Supervisor .*)?$"
)


def _status(c: wb._Canvas, app: Any) -> None:
    scan, v, y = app.hub.scan, app.v, c.h - 1
    if app.focus:
        c.put(y, 1, [("Ctrl+] back to agent-top", "pinkb"), (f"   the keys go to {app.pane_hint}", "comment")], c.w - 1)
        return
    queued = app.queued()
    if v.msg or queued:
        room = c.w - 2 - (wid(queued) + 3 if queued else 0)
        tone = NEEDS if _ACT.search(v.msg) else "yel"  # what the user has to act on
        c.put(y, 1, [(wb._cut(v.msg, room), tone), ("   " if v.msg and queued else "", ""), (queued, "cyan")], c.w - 1)
        return
    bar = ("  │  ", "dark")
    why = app.hub.no_claude
    ready = "checking" if why == "checking" else "off" if why else "Ready"
    dot = "" if not why else BUSY if why == "checking" else "comment"
    left: list[Line] = [[("● " if not why else "○ ", dot), (f"Claude: {ready}", "")]]
    if scan.ollama.about != "not installed":
        left.append([(f"Ollama: {'Ready' if scan.ollama.ok else 'checking' if scan.ollama.ok is None else 'off'}", "")])
    if scan.gpu is not None:
        left.append([(f"GPU {scan.gpu}%", "")])
    hints, gap = _hints(app), " │ "
    # in a narrow window the words get short first
    usual = [h for h in hints if h[0] not in BADGES.values()]
    if sum(wb._width(ln) + 5 for ln in left) + wb._width(usual) + 3 * len(usual) > c.w + 1:
        hints, gap = [("[↑↓] Choose", "") if h[0] == "[↑/↓] Switch Chat" else h for h in hints], "  "
    # in a narrow window the keys stay, those that matter most the longest
    order = [*(BADGES[k] for k in "EX10D2NRY"), "Ctrl+R", "Ctrl+X", "GPU", "Ollama", "[↑]", "Claude", "[←]", "[Enter]"]
    order.insert(order.index("Ctrl+R"), "Alt+P")  # the box at the bottom names it too
    if app.hub.armed or app.hub.area == "supervisor":  # the keys are what action mode is for: the state of the platforms goes first
        order = ["GPU", "Ollama", "Claude", *order]
    for gone in order:
        if sum(wb._width(ln) + 5 for ln in left) + wb._width(hints) + len(gap) * len(hints) <= c.w - 2:
            break
        left = [ln for ln in left if not ln[-1][0].startswith(gone)]
        hints = [h for h in hints if not h[0].startswith(gone)]
    row = [seg for ln in left for seg in (*ln, bar)] + [seg for h in hints for seg in (h, (gap, "dark"))]
    c.put(y, 1, row[:-1], c.w - 1)


def _hints(app: Any) -> Line:
    """The keys that do something now, and what."""
    hub, v = app.hub, app.v
    if app.picker or app.confirm or app.bar.state:  # they have keys of their own
        return []
    if hub.area == "input" and v.buf and not app.panel() and app.completion():
        return [(k, "") for k in ("[↑↓] Choose", "[Enter] Take it", "[Esc] Close the list")]
    if v.chat:
        view_only = bool(app.refusal(v.target))
        runs = getattr(getattr(app.selected(), "conv", None), "busy", False)
        keys = [*([] if v.buf else ["[←] Back to Flow"]), *(["[Esc] Interrupt"] if runs else [])]
        keys += [] if app.panel() else ["[↑↓] Scroll" if view_only and not v.buf else "[↑↓] History"]
        if not (v.buf or app.panel()) and app.m.pool.waits_of(app._in_supervisor()):
            keys.insert(0, "[Enter] Send or take back")
    elif v.buf:
        keys = ["[Enter] Start it", "[Esc Esc] Clear"]
    else:
        act = "" if hub.area == "platforms" and hub.closed(hub.scan.rows[hub.platform]) else "[Enter] Open"
        entry = next((e[:2] for e in hub.entries()[hub.bind :]), ("", "")) if hub.area == "binding" else ("", "")
        starts = entry in (("start", ""), ("team", ROWS["start"]))
        none = entry[0] == "find" or hub.area == "binding" and not entry[0]  # nothing here for Enter
        does = "" if none else "[Enter] Open" if starts and hub.of_sup else "[Enter] Start it" if starts else "[Enter] Change"
        keys = {
            "platforms": ["[↑↓] Choose", act, "[→] Back to the list"],
            "supervisor": ["[↑↓] Choose", "[Enter] Add", "[Esc] Back to the list"]
            if hub.area == "supervisor" and hub.sup_cursor() == ADD
            else [
                *(["[→] BINDING"] if hub.sup_marked() else []),
                *("Alt+P model", "Ctrl+R name", "Ctrl+X close", "[↑↓] Choose", "[Enter] Open", "[Esc] Back to the list"),
            ],
            "roles": ["[↑↓] Choose", "[→] BINDING: model, prompt", "[Esc] Back to the list"],
            "tabs": ["[←→] View", "[↓] Into it"],
            "binding": ["[↑↓] Choose", does, "[Esc] Clear the search" if hub.find else "[Esc] Back"],
            "gate": ["[↑↓] Choose", "[Enter] Do it", "[Esc] Back"],
        }.get(hub.area) or [
            "[↑↓] Scroll" if hub.tab == 1 or hub.pool else "[↑↓] Choose" if hub.tab or hub.kanban else "[↑/↓] Switch Chat",
            "" if hub.pool else "[Enter] Open",
            "[←→] Column" if hub.kanban else "[←] Roles",
            "[↑] Tabs",
        ]
        if hub.area == "input" and (hub.kanban or hub.tab or hub.pool):
            keys.append("[Esc] Close this view")
    now = hub.keys()
    if hub.armed:
        return [("ACTION", "goldb"), *((BADGES[k], "") for k in "YRN120EX" if k in now), ("[Esc] Back", "")]
    if hub.armable and hub.area == "input":
        keys = [k for k in keys if k != "[Esc] Close this view"] + ["[Esc] Actions"]
    return [(k, "") for k in keys if k]


def draw(app: Any, h: int, w: int) -> list[Any]:
    v, hub = app.v, app.hub
    v.cursor, v.caret, v.spots = (0, 0), False, []
    hub.sup_shown = False
    hub.small = h < 14 or w < 60
    if hub.small:
        small = clip(f"terminal too small ({w}x{h}), need 60x14. Ctrl+C twice quits", w)
        return [(0, 0, small, "hi")] if h > 0 and small else []
    c = wb._Canvas(h, w)
    c.round = True
    if not app.m.loaded:  # what is chosen while the history still loads would stay
        v.auto = None
    everyone = app.everyone()
    jobs = app.jobs()
    job = app.selected()
    app.bar.look(job)
    v.moving = any(wb.moves(j) for j in everyone) or app.bar.state == "list"
    if app.pane:
        app.pane.resize(*wb.pane_box(h, w)[2:])  # one size, with and without the keys: it does not draw all anew each time
        app.pane.shown = app.focus or bool(job and job.id == app.pane_job)
    app.bar.shown = h >= (34 if app.panel() and not app.focus else wb.BAR)  # in a low window a request needs the row
    foot = 1 + int(app.bar.shown)
    if app.bar.shown and not app.team:
        c.put(h - 2, 1, app.bar.line(job, w - 2), w - 1)
    if app.focus:
        wb._window(c, app, 0, 0, w, h - foot)
        _status(c, app)
        return _finish(app, c)
    inside = v.chat and not app.team  # a session: nothing else has the keys
    if not inside:
        _top(c, app, everyone, job)

    if app.team:
        app.team.draw(c)
        v.caret = True
        return _finish(app, c)

    who = clip(app.short_target(), w // 3)
    text = wb._input_rows(v.buf, v.pos, w - 7 - wid(who))
    high = max(1, min(6 if h >= 24 else 3, len(text[0]))) + 2
    air = int(h > 45 and not inside)
    y, stop = 2 + air, h - foot - high - air  # the panels are between
    _input(c, app, h - foot - high, high, text, who)
    if app.picker:
        _status(c, app)
        hits = app.completion()  # the folders Tab offers, below the form
        n = max(0, min(len(hits), 6, stop - y - 6))
        if n:
            wb._completion(c, app, hits, stop - n, n)
        wb._picker(c, app, app.picker, y, stop - y - n)
        return _finish(app, c)
    hits = [] if hub.area != "input" else app.completion()
    if hits:  # nothing lies over a panel: what a request shows must be seen
        n = max(0, min(len(hits), 6, stop - y - 5))  # some rows at every size: the keys go through this list
        stop -= n
        if n:
            wb._completion(c, app, hits, stop, n)
    if inside:
        hub.gate = None
        stop -= _gate(c, app, (0, 0, stop, w), None)
        if app.bar.state == "list":
            app.bar.draw(c, (0, 1, stop, w - 2))
        elif stop >= 4:
            wb._conversation(c, app, job, 0, 1, w - 2, stop)
        _status(c, app)
        return _finish(app, c)
    height = stop - y
    x, width, rw = wb.columns(w, height < 10)
    if hub.area == "binding" and height < 14:  # too low for a narrow column
        x, rw = 0, 0
    lw = x - 1 if x else w
    middle = bool(x) or hub.area in ("input", "tabs", "gate")
    if (x and (rw or hub.area != "binding")) or (not middle and hub.area != "binding"):
        _left(c, hub, (y, 0, height, lw), everyone, not x)
    if rw or hub.area == "binding":
        _binding(c, hub, (y, w - rw, height, rw) if rw else (y, 0, height, lw))
    hub.gate = None
    hub.repo.look(app.folder(job) if job else "", hub.tab == 1 or hub.chatting)
    if middle:
        c.box(y, x, height, width, "active" if hub.area in ("tabs", "gate") else "border", [], [])
        y, x, height, width = y + 1, x + 2, height - 2, width - 4
        if height >= 8:
            _tabs(c, hub, (y, x, height, width), everyone)
            y, height = y + 2 + air, height - 2 - air
        used = _supervisor(c, app, everyone, (y, x, height, width))
        y, height = y + used, height - used
        height -= _gate(c, app, (y, x, height, width), job)
        inner = (y, x, height, width)
        if height < 1:
            pass
        elif app.bar.state == "list":
            app.bar.draw(c, inner)
        elif hub.pool:
            _pool(c, app, job, inner)
        elif hub.kanban:
            _kanban(c, hub, jobs, job, inner)
        elif hub.tab == 1:
            _changes(c, app, job, inner)
        elif hub.tab == 2:
            _trace(c, app, job, everyone, inner)
        elif hub.only:
            _role_chat(c, app, job, inner)
        else:
            wb._board(c, app, jobs, job, y, x, width, height)
    _status(c, app)  # last: which keys it names depends on the gate drawn above
    return _finish(app, c)


def _supervisor(c: wb._Canvas, app: Any, jobs: Sequence[Any], r: Rect) -> int:
    """The area of the Supervisor, on top of the middle: the link, the brief that waits or runs, the newest pushback not seen.
    The link is left out while the left panel has it.
    Each row leads to its conversation. Returns the rows it took; 0 if there is nothing to tell of or the window is low."""
    y, x, height, width = r
    roots = getattr(app.m, "roots", ())
    order = sup_order(app, jobs)
    sup = order[0][0] if order else None  # the one that needs the user most
    alerted = [j for j in jobs if getattr(j, "alert", "")]
    inbox = getattr(getattr(app.m, "pool", None), "inbox", None)
    if height < 12 or not (sup or getattr(inbox, "uid", None) is not None or alerted):
        return 0
    rows: list[tuple[str, Line]] = []
    if not app.hub.sup_shown or len(order) > 1:
        state: Line = [("○ not started: /supervisor", "comment")]
        if sup and sup.state == "failed":
            state = [("✖ failed", BAD)]
        elif sup:
            now = "running" if sup.busy else sup.state  # not a green "done" while its helpers run
            name = f"{sup.name}: " if len(order) > 1 else ""
            state = [(f"● {name}{sup.backend.name} #{sup.n} {now}", {"done": GOOD, "running": BUSY}.get(now, ""))]
        rows.append((sup.id if sup else "", [("SUPERVISOR ", "supb"), *state]))
        setup = wb.setup_of(*_sup_choice(sup))
        folder = wb.tail(_wpool.bound(app, sup), width - wid(setup) - 5)
        rows.append((sup.id if sup else "", [(f"  {setup}", "model"), (" · ", "comment"), (folder, "folder")]))
    held = [ask for root in roots for ask in root.asks if ask.held]
    running = next((root for root in roots if root.team and root.brief and root.busy), None)
    if held:
        first = min(held, key=lambda ask: ask.since)
        more = f" (+{len(held) - 1})" if len(held) > 1 else ""
        of = f" · {first.who.name}" if len(order) > 1 else ""
        which = f" {_wsuper.brief_id(first.body)}{more}{of}"
        rows.append((first.who.id, [("WAITING_HUMAN_APPROVAL", NEEDS + "_chip"), (which, NEEDS + "b")]))
    elif waits := getattr(getattr(app.m, "pool", None), "waits", []):
        wait = next((w for w in waits if w.paused), waits[0])
        said = f"{wait.brief} {app.m.pool.waits_for(app, wait)}"
        rows.append((wait.sup.id, [(said, NEEDS + "b" if wait.paused else BUSY)]))
    elif running:
        rows.append((running.id, [(f"brief {running.brief} running · CoS #{running.n}", BUSY)]))
    if reports := getattr(getattr(app.m, "pool", None), "reports", None):
        run = next(reversed(reports.values()))
        to = next((root.id for root in roots if root.supervisor and root.tag == run.brief_by), "")
        rows.append((to, [(f"brief {run.brief} {run.state} · {app.m.pool.reported(app, run)}", GOOD if run.chief == "received" else BUSY)]))
    if new := [j for j in alerted if j.new]:
        j = max(new, key=lambda j: j.active)
        what = " · ".join(filter(None, (j.alert_id, j.brief, f"{j.role}: {_masked(j.description)}")))
        rows.append((j.id, [("PUSHBACK_ALERT", BAD + "_chip"), (f" {what}", BAD)]))
    for n, (target, line) in enumerate(rows):
        c.put(y + n, x, line, x + width)
        if target:
            app.v.spots.append((y + n, x, x + width, target))
    return len(rows)


def _finish(app: Any, c: wb._Canvas) -> list[Any]:
    if app.hub.area == "gate" and not app.hub.gate:
        app.hub.area = "input"
    free = max(1, c.h - 5 - int(app.bar.shown))
    if app.confirm:
        _confirm(c, app, (0, 0, free, c.w))
    elif app.help:
        _help(c, app, (0, 0, free, c.w))
    return [(y, x, text.translate(ASCII), style) for y, x, text, style in c.ops] if app.ascii else c.ops


def context(job: Any, conv: chat.Conv | None) -> tuple[int, int] | None:
    """(tokens in the context of a conversation, how many fit), or None if one of them is not known."""
    if not conv or not conv.used:
        return None
    window = conv.window or WINDOWS.get(str(getattr(conv, "model", "")), 0)
    return (conv.used, window) if window else None
