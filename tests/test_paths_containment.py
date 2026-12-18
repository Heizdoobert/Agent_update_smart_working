"""Property and symlink checks for core.paths.is_within_roots.

Contract: roots are passed already resolved (registries resolve them at
construction). The oracle for lexical cases is os.path.normpath plus component
comparison, which is exact for paths without symlinks.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from agent_system.core.paths import is_within_roots

SEGMENT = st.sampled_from(["..", ".", "", "a", "b", "rootx", "root", "sub/..", "x y"])


# Non-existent, already-resolved base: no fixture, so Hypothesis can vary inputs freely.
BASE = Path(tempfile.gettempdir()).resolve() / "probe_base"


def _parts(path: str) -> tuple[str, ...]:
    return Path(path).parts


def _oracle_within(root: Path, candidate: Path) -> bool:
    norm = os.path.normpath(candidate)
    root_parts = _parts(os.path.normpath(root))
    return _parts(norm)[: len(root_parts)] == root_parts


@settings(derandomize=True, deadline=None, max_examples=300)
@given(segments=st.lists(SEGMENT, max_size=6))
def test_lexical_segments_match_component_oracle(segments: list[str]) -> None:
    root = BASE / "root"
    candidate = root.joinpath(*segments)
    assert is_within_roots(candidate, [root]) == _oracle_within(root, candidate)


@settings(derandomize=True, deadline=None, max_examples=300)
@given(segments=st.lists(SEGMENT, max_size=6))
def test_true_implies_a_resolved_root_is_ancestor(segments: list[str]) -> None:
    roots = [BASE / "root", BASE / "other"]
    candidate = roots[0].joinpath(*segments)
    if is_within_roots(candidate, roots):
        resolved = candidate.resolve()
        assert any(resolved == r or r in resolved.parents for r in roots)


def test_root_itself_is_within(tmp_path: Path) -> None:
    root = (tmp_path / "root").resolve()
    root.mkdir()
    assert is_within_roots(root, [root]) is True


def test_sibling_prefix_is_not_within(tmp_path: Path) -> None:
    root = (tmp_path / "root").resolve()
    sibling = (tmp_path / "rootx").resolve()
    root.mkdir()
    sibling.mkdir()
    assert is_within_roots(sibling, [root]) is False
    assert is_within_roots(root / ".." / "rootx", [root]) is False


def test_dotdot_escape_is_not_within(tmp_path: Path) -> None:
    root = (tmp_path / "root").resolve()
    root.mkdir()
    assert is_within_roots(root / ".." / "outside.txt", [root]) is False
    assert is_within_roots(root / "a" / ".." / "inside.txt", [root]) is True


def test_any_of_several_roots_admits(tmp_path: Path) -> None:
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    first.mkdir()
    second.mkdir()
    assert is_within_roots(second / "f.py", [first, second]) is True
    assert is_within_roots(second / "f.py", []) is False


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges on Windows")
def test_symlink_escaping_root_is_rejected(tmp_path: Path) -> None:
    root = (tmp_path / "root").resolve()
    outside = (tmp_path / "outside").resolve()
    root.mkdir()
    outside.mkdir()
    (outside / "secret.py").write_text("x = 1\n", encoding="utf-8")
    (root / "escape").symlink_to(outside, target_is_directory=True)
    assert is_within_roots(root / "escape" / "secret.py", [root]) is False


@pytest.mark.skipif(sys.platform == "win32", reason="symlink creation needs privileges on Windows")
def test_symlink_staying_inside_root_is_admitted(tmp_path: Path) -> None:
    root = (tmp_path / "root").resolve()
    (root / "real").mkdir(parents=True)
    (root / "real" / "f.py").write_text("x = 1\n", encoding="utf-8")
    (root / "alias").symlink_to(root / "real", target_is_directory=True)
    assert is_within_roots(root / "alias" / "f.py", [root]) is True
