"""Map grep hit lines to the innermost enclosing def/class.

Backends: tree-sitter (optional extra ``symbols``) chosen by file extension, and stdlib ``ast`` for ``.py``.
Anything that goes wrong yields ``[]``; callers never see an exception from here.
"""

from __future__ import annotations

import ast
import ctypes
import functools
import importlib
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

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


_LANG = {".py": "python", ".ts": "typescript", ".tsx": "tsx", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
         ".go": "go", ".cs": "csharp"}  # fmt: skip
_JS_DEFS = {"function_declaration", "generator_function_declaration", "method_definition", "class_declaration", "interface_declaration"}
_DEFS = {
    "python": {"function_definition", "class_definition"},
    "javascript": _JS_DEFS,
    "typescript": _JS_DEFS | {"abstract_class_declaration"},
    "tsx": _JS_DEFS | {"abstract_class_declaration"},
    "go": {"function_declaration", "method_declaration", "type_spec"},
    "csharp": {"class_declaration", "struct_declaration", "interface_declaration", "record_declaration", "enum_declaration",
               "method_declaration", "constructor_declaration", "property_declaration"},
}  # fmt: skip
_FUNC_VALUES = {"arrow_function", "function_expression", "function"}


@functools.cache
def _pack() -> Any:
    # optional extra `symbols`; imported lazily (importlib: the static gate rejects undeclared static imports)
    tslp = importlib.import_module("tree_sitter_language_pack")

    return tslp.pack_with_config(tslp.PackConfig())


def prefetch() -> None:
    """Download the grammars of every extension in ``_LANG``: for install.sh and CI, never called by the hook."""
    _pack().download(sorted(set(_LANG.values())))


def _ts_language(name: str) -> Any | None:
    """Grammar from the local cache only; the hook must never touch the network. None if unavailable."""
    if os.environ.get("GREPHOOK_NO_TREE_SITTER"):  # force the ast fallback (benchmarks, debugging)
        return None
    try:
        return _pack().language_cache_only(name)
    except Exception:
        pass
    try:  # the pack refuses a cache dir it sees as foreign-owned (bwrap userns maps root to 65534); load it ourselves
        return _ctypes_language(name)
    except Exception:
        return None


# grammar -> exported symbol in libtree_sitter_<symbol>.so, as the pack names them
_SYMBOL = {"python": "python_orchard", "javascript": "javascript_orchard", "typescript": "typescript", "tsx": "tsx", "go": "go",
           "csharp": "c_sharp"}  # fmt: skip
_OVERFLOW_UID = 65534  # how an unprivileged user namespace shows root-owned files
_CAPSULE = b"tree_sitter.Language"  # module constant: the capsule keeps a pointer to this name


def _ctypes_language(name: str) -> Any | None:
    """Grammar loaded straight from the pack's cache dir by exact filename; no download, no input-derived path."""
    # user namespaces, the case this covers, are Linux-only; elsewhere the pack is the only loader (on Windows the
    # owner and DACL of the library are not checked here, so it must stay closed)
    if sys.platform != "linux":
        return None
    tslp = importlib.import_module("tree_sitter_language_pack")
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    libs = Path(cache, "tree-sitter-language-pack", f"v{tslp.__version__}", "libs")
    sym = _SYMBOL[name]
    so = libs / f"libtree_sitter_{sym}.so"
    for p in (libs, so):  # owner bar of the pack plus the userns view of root; never world-writable
        st = p.stat()
        if st.st_uid not in (os.getuid(), 0, _OVERFLOW_UID) or st.st_mode & 0o002:
            return None
    fn = getattr(ctypes.CDLL(str(so)), f"tree_sitter_{sym}")
    fn.restype = ctypes.c_void_p
    new_capsule = ctypes.pythonapi.PyCapsule_New  # a capsule, not an int: tree_sitter deprecates Language(int)
    new_capsule.restype, new_capsule.argtypes = ctypes.py_object, (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p)
    return importlib.import_module("tree_sitter").Language(new_capsule(fn(), _CAPSULE, None))


def _text(node: Any) -> str:
    return bytes(node.text).decode("utf-8", "replace")


def _type_ids(node: Any) -> list[Any]:
    found = [c for c in node.children if c.type == "type_identifier"]
    for c in node.children:
        found += _type_ids(c)
    return found


def _names(node: Any, lang: str) -> tuple[str, ...] | None:
    """Chain segment(s) this node adds, or None if it is not a def."""
    if node.type == "variable_declarator" and lang != "python":
        value, name = node.child_by_field_name("value"), node.child_by_field_name("name")
        return (_text(name),) if value is not None and name is not None and value.type in _FUNC_VALUES else None
    if node.type not in _DEFS[lang]:
        return None
    name = node.child_by_field_name("name")
    if name is None:
        return None
    if lang == "go" and node.type == "method_declaration":
        recv = node.child_by_field_name("receiver")
        types = [] if recv is None else _type_ids(recv)
        return (*([_text(types[0])] if types else []), _text(name))
    return (_text(name),)


def _ts_spans(data: bytes, lang: str, language: Any, hits: Sequence[int]) -> list[_Span]:
    tree_sitter = importlib.import_module("tree_sitter")
    out: list[_Span] = []

    def rows(node: Any) -> tuple[int, int]:
        start = node.start_point.row
        par = node.parent
        if par is not None and par.type == "decorated_definition":  # python
            start = par.start_point.row
        elif par is not None and par.type == "export_statement":  # ts: `@Component(...) export class X`
            start = min([start, *(c.start_point.row for c in par.children if c.type == "decorator")])
        prev = node.prev_sibling
        while prev is not None and prev.type == "decorator":  # ts/js: decorators are preceding siblings
            start = min(start, prev.start_point.row)
            prev = prev.prev_sibling
        return start + 1, node.end_point.row + 1

    def walk(node: Any, chain: tuple[str, ...]) -> None:
        for ch in node.children:
            s, e = rows(ch)
            if not any(s <= h <= e for h in hits):  # only descend where a hit lives: cost ~ depth, not file size
                continue
            names = _names(ch, lang)
            sub = chain if names is None else (*chain, *names)
            if names is not None:
                out.append((s, e, sub))
            walk(ch, sub)

    walk(tree_sitter.Parser(language).parse(data).root_node, ())
    return out


def supported(path: str) -> bool:
    """Whether the extension has a backend; other files can never yield a symbol."""
    return os.path.splitext(path)[1].lower() in _LANG


def _spans(path: str, data: bytes, hits: Sequence[int]) -> list[_Span]:
    lang = _LANG.get(os.path.splitext(path)[1].lower())
    if lang is None:
        return []
    try:
        language = _ts_language(lang)
        if language is not None:
            return _ts_spans(data, lang, language, hits)
    except Exception:  # fall through to ast for py
        pass
    try:
        return _ast_spans(data) if lang == "python" else []
    except (SyntaxError, ValueError, RecursionError):
        return []


def enclose(path: str, lines: Sequence[int], cwd: str = ".") -> list[Symbol]:
    """Innermost enclosing symbols for ``lines`` in ``path`` (relative to ``cwd``), ordered by first hit."""
    data = read_source(path, cwd)
    if data is None:
        return []
    spans = _spans(path, data, lines)
    groups: dict[_Span, set[int]] = {}
    for ln in lines:
        inner = [s for s in spans if s[0] <= ln <= s[1]]
        if inner:  # innermost = longest chain, then latest start
            groups.setdefault(max(inner, key=lambda s: (len(s[2]), s[0])), set()).add(ln)
    return [Symbol(path, s, e, c, tuple(sorted(h))) for (s, e, c), h in groups.items()]
