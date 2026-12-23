from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agent_system.grephook import enclose as enc
from agent_system.grephook.enclose import Symbol, enclose

FX = str(Path(__file__).parent / "fixtures")

# (file, hit lines) -> [(start, end, "chain", hits)]
CASES = [
    ("sample.py", [5], [(4, 5, "top", (5,))]),
    ("sample.py", [4], [(4, 5, "top", (4,))]),  # hit on the def line
    ("sample.py", [13], [(12, 13, "Outer.Inner.m", (13,))]),  # nested class method
    ("sample.py", [15], [(15, 17, "Outer.decorated", (15,))]),  # decorator line is part of the def
    ("sample.py", [16], [(15, 17, "Outer.decorated", (16,))]),
    ("sample.py", [21], [(20, 21, "Outer.meth.helper", (21,))]),
    ("sample.py", [9], [(8, 22, "Outer", (9,))]),
    ("sample.py", [25, 1], []),  # module level: skipped
    ("sample.py", [13, 5, 4, 12], [(12, 13, "Outer.Inner.m", (12, 13)), (4, 5, "top", (4, 5))]),  # grouped, order of first hit
    ("sample.ts", [2], [(1, 3, "Shape", (2,))]),
    ("sample.ts", [7], [(7, 9, "Outer.method", (7,))]),
    ("sample.ts", [6], [(5, 10, "Outer", (6,))]),
    ("sample.ts", [13], [(12, 14, "topFn", (13,))]),
    ("sample.ts", [16, 17], [(16, 18, "arrow", (16, 17))]),  # const f = () =>
    ("sample.ts", [20], []),
    ("sample.js", [2], [(1, 3, "plain", (2,))]),
    ("sample.js", [7], [(6, 8, "Widget.render", (7,))]),
    ("sample.js", [12], [(11, 13, "fn", (12,))]),
    ("sample.js", [15], []),
    ("sample.go", [4], [(3, 5, "Server", (4,))]),
    ("sample.go", [8], [(7, 9, "Server.Start", (8,))]),  # method with receiver
    ("sample.go", [12], [(11, 13, "helper", (12,))]),
    ("sample.go", [15], []),
    ("sample.cs", [11], [(9, 12, "Outer.Outer", (11,))]),  # constructor
    ("sample.cs", [14], [(14, 14, "Outer.Prop", (14,))]),
    ("sample.cs", [18], [(16, 19, "Outer.Method", (18,))]),
    ("sample.cs", [25], [(23, 26, "Outer.Inner.M", (25,))]),
    ("sample.cs", [7], [(5, 28, "Outer", (7,))]),
    ("sample.cs", [1], []),
    ("deco.ts", [2], [(1, 12, "Cmp", (2,))]),  # decorator before `export class`
    ("deco.ts", [6], [(1, 12, "Cmp", (6,))]),
    ("deco.ts", [8], [(8, 11, "Cmp.onClick", (8,))]),  # decorator line belongs to the method
    ("deco.ts", [10], [(8, 11, "Cmp.onClick", (10,))]),
]

_LANGS = {".ts": "typescript", ".js": "javascript", ".go": "go", ".cs": "csharp"}


def _need(name: str) -> None:
    lang = _LANGS.get(Path(name).suffix)
    if lang and enc._ts_language(lang) is None:
        pytest.skip(f"tree-sitter grammar {lang} not available (extra `symbols` + cached grammars)")



def sig(syms: list[Symbol]) -> list[tuple[int, int, str, tuple[int, ...]]]:
    return [(s.start, s.end, ".".join(s.chain), s.hits) for s in syms]


@pytest.mark.parametrize(("name", "lines", "want"), CASES)
def test_enclose(name: str, lines: list[int], want: list[tuple[int, int, str, tuple[int, ...]]]) -> None:
    _need(name)
    syms = enclose(name, lines, cwd=FX)
    assert sig(syms) == want
    assert all(s.path == name for s in syms)


def test_tree_sitter_is_active() -> None:
    _need("x.ts")
    _need("x.go")
    _need("x.cs")
    _need("x.js")
    for lang in ("python", "typescript", "javascript", "go", "csharp"):
        assert enc._ts_language(lang) is not None, lang


@pytest.mark.parametrize(("name", "lines", "want"), [c for c in CASES if c[0] == "sample.py"])
def test_ast_fallback_identical(name: str, lines: list[int], want: object, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enc, "_ts_language", lambda _n: None)
    assert sig(enclose(name, lines, cwd=FX)) == want


def test_no_backend_for_non_python(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(enc, "_ts_language", lambda _n: None)
    assert enclose("sample.go", [8], cwd=FX) == []


def test_unknown_extension_and_missing_file(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("def x(): pass\n")
    assert enclose("a.txt", [1], cwd=str(tmp_path)) == []
    assert enclose("nope.py", [1], cwd=str(tmp_path)) == []


def test_guards_big_binary_and_syntax_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "big.py").write_text("def f():\n    pass\n" + "#" * 1_100_000)
    (tmp_path / "bin.py").write_bytes(b"def f():\n    pass\n\x00\x01")
    (tmp_path / "bad.py").write_text("def f(:\n  x\n")
    for n in ("big.py", "bin.py"):
        assert enclose(n, [2], cwd=str(tmp_path)) == []
    monkeypatch.setattr(enc, "_ts_language", lambda _n: None)
    assert enclose("bad.py", [2], cwd=str(tmp_path)) == []


def test_absolute_path_ignores_cwd() -> None:
    p = str(Path(FX) / "sample.py")
    assert sig(enclose(p, [5], cwd="/nonexistent")) == [(4, 5, "top", (5,))]


def test_ctypes_fallback_when_pack_refuses_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """bwrap maps root-owned cache dirs to uid 65534 and the pack refuses them; the grammar must still load."""
    pytest.importorskip("tree_sitter")
    pytest.importorskip("tree_sitter_language_pack")
    if enc._ctypes_language("typescript") is None:
        pytest.skip("not Linux (no user namespaces, no direct load), or cached typescript grammar not present")

    def refuse() -> object:
        raise RuntimeError("Refusing to use cache directory: owned by uid 65534")

    monkeypatch.setattr(enc, "_pack", refuse)
    assert sig(enclose("sample.ts", [7], cwd=FX)) == [(7, 9, "Outer.method", (7,))]


@pytest.mark.skipif(sys.platform == "linux", reason="the direct load exists on Linux only")
def test_direct_grammar_load_fails_closed_off_linux() -> None:
    assert enc._ctypes_language("typescript") is None
