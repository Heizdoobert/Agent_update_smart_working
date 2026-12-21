"""Map grep hit lines to the innermost enclosing def/class.

Backends: tree-sitter (optional extra ``symbols``) chosen by file extension, and stdlib ``ast`` for ``.py``.
Anything that goes wrong yields ``[]``; callers never see an exception from here.
"""

from __future__ import annotations

import ast
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

MAX_BYTES = 1_000_000


@dataclass(frozen=True)
class Symbol:
    path: str
    start: int
    end: int
    chain: tuple[str, ...]
    hits: tuple[int, ...]


# (start, end, chain) of every def/class in a file
_Span = tuple[int, int, tuple[str, ...]]


def read_source(path: str, cwd: str = ".") -> bytes | None:
    """File bytes, or None if missing, unreadable, over 1 MB or binary (NUL in the first 8 KB)."""
    try:
        full = Path(cwd, path)
        if not full.is_file() or full.stat().st_size > MAX_BYTES:
            return None
        data = full.read_bytes()
    except OSError:
        return None
    return None if b"\x00" in data[:8192] else data


def _ast_spans(data: bytes) -> list[_Span]:
    out: list[_Span] = []

    def walk(node: ast.AST, chain: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                sub = (*chain, child.name)
                start = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                out.append((start, child.end_lineno or child.lineno, sub))
                walk(child, sub)
            else:
                walk(child, chain)

    walk(ast.parse(data), ())
    return out


def _spans(path: str, data: bytes) -> list[_Span]:
    try:
        if path.endswith(".py"):
            return _ast_spans(data)
    except (SyntaxError, ValueError, RecursionError):
        pass
    return []


def enclose(path: str, lines: Sequence[int], cwd: str = ".") -> list[Symbol]:
    """Innermost enclosing symbols for ``lines`` in ``path`` (relative to ``cwd``), ordered by first hit."""
    data = read_source(path, cwd)
    if data is None:
        return []
    spans = _spans(os.fspath(path), data)
    groups: dict[_Span, set[int]] = {}
    for ln in lines:
        inner = [s for s in spans if s[0] <= ln <= s[1]]
        if inner:  # innermost = longest chain, then latest start
            groups.setdefault(max(inner, key=lambda s: (len(s[2]), s[0])), set()).add(ln)
    return [Symbol(path, s, e, c, tuple(sorted(h))) for (s, e, c), h in groups.items()]
