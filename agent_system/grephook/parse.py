"""Recognise grep-like commands and extract ``path -> hit lines`` from their output."""

from __future__ import annotations

import os
import re
import shlex

from agent_system.grephook.enclose import read_source

MAX_LINES = 5000  # output lines inspected
MAX_RELOCATE = 3  # lines a number-less hit may be mapped to
_TOOLS = {"rg", "grep", "egrep", "fgrep", "ag", "ack"}
_SEPARATORS = {"|", "||", "&&", ";", "&", "|&", ";;"}
_NUM = re.compile(r":(\d+):")
_BARE_NUM = re.compile(r"(\d+):")


def _segments(cmd: str) -> list[list[str]] | None:
    """Command split into pipeline/list segments of shell tokens; None if it cannot be tokenised."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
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
    return any(os.path.basename(t) in _TOOLS for t in seg[:4])


def is_grep_command(cmd: str) -> bool:
    segs = _segments(cmd)
    return bool(segs) and any(_is_grep_segment(s) for s in segs or [])


def default_path_from_command(cmd: str, cwd: str) -> str | None:
    """The one file a single-file grep searched (its output then carries no path), else None."""
    segs = _segments(cmd)
    if not segs or not _is_grep_segment(segs[0]):  # grep fed by a pipe numbers the pipe, not a file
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


def parse_hits(text: str, cwd: str, default_path: str | None = None) -> dict[str, list[int]]:
    """Map each searched file (as printed) to its hit line numbers, in order of first appearance.

    Understands ``path:N:text`` (rg -n, grep -rn), ``N:text`` (single file, via ``default_path``) and
    number-less ``path:text`` (rg in a non-tty), which is relocated by exact line text. Context lines
    (``path-N-text``) and ``--`` separators are ignored.
    """
    hits: dict[str, dict[int, None]] = {}
    isfile: dict[str, bool] = {}
    cache: dict[str, list[str] | None] = {}

    def is_file(p: str) -> bool:
        if p not in isfile:
            isfile[p] = bool(p) and os.path.isfile(os.path.join(cwd, p))
        return isfile[p]

    def relocate(path: str, line_text: str) -> list[int]:
        if path not in cache:
            data = read_source(path, cwd)
            cache[path] = None if data is None else data.decode("utf-8", "replace").splitlines()
        lines = cache[path] or []
        return [i + 1 for i, ln in enumerate(lines) if ln == line_text][:MAX_RELOCATE]

    def add(path: str, nums: list[int]) -> None:
        bucket = hits.setdefault(path, {})
        for n in nums:
            bucket[n] = None

    for raw in text.splitlines()[:MAX_LINES]:
        line = raw.rstrip("\r")
        if not line or line == "--":
            continue
        numbered = next((m for m in _NUM.finditer(line) if is_file(line[: m.start()])), None)
        if numbered:
            add(line[: numbered.start()], [int(numbered.group(1))])
        elif default_path and (m := _BARE_NUM.match(line)):
            add(default_path, [int(m.group(1))])
        else:
            for i in (i for i, ch in enumerate(line) if ch == ":"):
                if is_file(line[:i]):
                    add(line[:i], relocate(line[:i], line[i + 1 :]))
                    break
    return {p: list(b) for p, b in hits.items() if b}
