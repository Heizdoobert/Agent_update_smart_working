"""Recognise grep-like commands and extract ``path -> hit lines`` from their output."""

from __future__ import annotations

import itertools
import os
import re
import shlex
import sys
import time
from collections.abc import Callable

MAX_LINES = 5000  # output lines inspected
MAX_RELOCATE = 3  # lines a number-less hit may be mapped to
MAX_TEXT = 262_144  # bytes of grep output inspected
MAX_LINE = 4096  # chars of one output line inspected (PATH_MAX); minified js/json lines can be huge
MAX_SPLITS = 8  # candidate path/text splits tried per line
_TOOLS = {"rg", "grep", "egrep", "fgrep", "ag", "ack"}
_SEPARATORS = {"|", "||", "&&", ";", "&", "|&", ";;"}
_CD = {"cd", "chdir", "pushd", "popd", "set-location", "sl", "push-location", "pop-location"}
_NUM = re.compile(r":(\d+):")
_BARE_NUM = re.compile(r"(\d+):")
# Git Bash: an unquoted drive path (D:\src\a.py) whose backslashes must survive POSIX lexing
_DRIVE_PATH = re.compile(r"""(?<![^\s=<>])[A-Za-z]:\\[^\s'"|;&<>()]*""")
_PS_SINGLE = re.compile(r"'[^']*'")
_PS_DOUBLE = re.compile(r'"[^"`$]*"')
_PS_UNSAFE = re.compile(r"[`$@;(){}\r\n\"']")  # a quote left over is unbalanced or an unsafe double-quoted string


def _segments(cmd: str, powershell: bool = False) -> list[list[str]] | None:
    """Command split into pipeline/list segments of shell tokens; None if it cannot be tokenised."""
    if powershell:
        rest = _PS_DOUBLE.sub(" ", _PS_SINGLE.sub(" ", cmd.strip()))
        if _PS_UNSAFE.search(rest):
            return None
    elif sys.platform == "win32":
        cmd = _DRIVE_PATH.sub(lambda m: m.group().replace("\\", "\\\\"), cmd)
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        if powershell:  # backslash is literal in PowerShell
            lex.escape = ""
        tokens = list(lex)
    except ValueError:
        return None
    segs: list[list[str]] = [[]]
    for t in tokens:
        if t in _SEPARATORS:
            segs.append([])
        else:
            segs[-1].append(t)
    return [s for s in segs if s]


def _is_grep_segment(seg: list[str]) -> bool:
    # a grep tool within the first few tokens covers `sudo rg`, `FOO=1 rg`, `xargs -0 grep`, `git grep`
    return any(_tool_name(t) in _TOOLS for t in seg[:4])


def _tool_name(token: str) -> str:
    if sys.platform == "win32":  # `C:\\bin\\RG.EXE` is rg
        return token.replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe")
    return os.path.basename(token)


def is_grep_command(cmd: str, powershell: bool = False) -> bool:
    segs = _segments(cmd, powershell)
    return bool(segs) and any(_is_grep_segment(s) for s in segs or [])


def search_dir(cmd: str, cwd: str, powershell: bool = False) -> str | None:
    """The folder the grep ran in: ``cwd``, or X after a leading ``cd /absolute/X``. None when it cannot be told.

    A relative ``cd`` is not followed: the hook's cwd may already be the folder after it.
    """
    segs = _segments(cmd, powershell) or []
    moves = sum(t.lower() in _CD for seg in segs for t in seg)
    if any(_tool_name(a) == "git" and b.startswith("-C") for seg in segs for a, b in itertools.pairwise(seg)):
        return None
    if not moves:
        return cwd
    first = segs[0]
    if moves == 1 and first[0].lower() in _CD and len(first) > 1 and os.path.isabs(first[1]) and os.path.isdir(first[1]):
        return first[1]
    return None


def _has_line_numbers(seg: list[str]) -> bool:
    return any(t == "--line-number" or (t.startswith("-") and not t.startswith("--") and "n" in t[1:]) for t in seg)


def default_path_from_command(cmd: str, cwd: str, powershell: bool = False) -> str | None:
    """The one file a single-file grep (run with -n) searched; its output then carries no path. Else None."""
    segs = _segments(cmd, powershell)
    if segs and len(segs[0]) == 2 and segs[0][0].lower() in _CD:  # cwd is search_dir()
        segs = segs[1:]
    if not segs or not _is_grep_segment(segs[0]) or not _has_line_numbers(segs[0]):  # a pipe-fed grep numbers the pipe
        return None
    files: list[str] = []
    skip = False
    for t in segs[0][1:]:
        if skip:
            skip = False
        elif t and set(t) <= set("<>&"):  # redirection: its target is not an input
            skip = True
        elif os.path.isfile(os.path.join(cwd, t)) and t not in files:
            files.append(t)
    return files[0] if len(files) == 1 else None


def parse_hits(
    text: str,
    cwd: str,
    default_path: str | None = None,
    deadline: float | None = None,
    wanted: Callable[[str], bool] | None = None,
) -> dict[str, list[int]]:
    """Map each searched file (as printed) to its hit line numbers, in order of first appearance.

    Understands ``path:N:text`` (rg -n, grep -rn), ``N:text`` (single file, via ``default_path``) and
    number-less ``path:text`` (rg in a non-tty), which is relocated by exact line text. Context lines
    (``path-N-text``) and ``--`` separators are ignored. Work is bounded by size caps and ``deadline`` (time.monotonic).
    Paths rejected by ``wanted`` are dropped without being read.
    """
    hits: dict[str, dict[int, None]] = {}
    isfile: dict[str, bool] = {}
    cache: dict[str, list[str] | None] = {}

    def is_file(p: str) -> bool:
        if p not in isfile:
            isfile[p] = bool(p) and os.path.isfile(os.path.join(cwd, p))
        return isfile[p]

    def relocate(path: str, line_text: str) -> list[int]:
        if wanted is not None and not wanted(path):
            return []
        if path not in cache:
            from agent_system.grephook.enclose import read_source  # lazy: most grep output carries line numbers

            data = read_source(path, cwd)
            cache[path] = None if data is None else [ln.rstrip("\r") for ln in data.decode("utf-8", "replace").split("\n")]
        lines = cache[path] or []
        return [i + 1 for i, ln in enumerate(lines) if ln == line_text][:MAX_RELOCATE]

    def add(path: str, nums: list[int]) -> None:
        bucket = hits.setdefault(path, {})
        for n in nums:
            bucket[n] = None

    for raw in text[:MAX_TEXT].split("\n")[:MAX_LINES]:
        if deadline is not None and time.monotonic() > deadline:
            break
        line = raw[:MAX_LINE].rstrip("\r")
        if not line or line == "--":
            continue
        numbered = next((m for m in itertools.islice(_NUM.finditer(line), MAX_SPLITS) if is_file(line[: m.start()])), None)
        if numbered:
            add(line[: numbered.start()], [int(numbered.group(1))])
        elif default_path and (m := _BARE_NUM.match(line)):
            add(default_path, [int(m.group(1))])
        else:
            for i in itertools.islice((i for i, ch in enumerate(line) if ch == ":"), MAX_SPLITS):
                if is_file(line[:i]):
                    add(line[:i], relocate(line[:i], line[i + 1 :]))
                    break
    return {p: list(b) for p, b in hits.items() if b and (wanted is None or wanted(p))}
