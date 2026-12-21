from __future__ import annotations

import time
from pathlib import Path

import pytest

from agent_system.grephook.parse import default_path_from_command, is_grep_command, parse_hits


@pytest.fixture
def tree(tmp_path: Path) -> str:
    (tmp_path / "src").mkdir()
    (tmp_path / "a.py").write_text("x = 1\ndef foo():\n    return 1\n")
    (tmp_path / "b.py").write_text("y = 2\n")
    (tmp_path / "src" / "c.py").write_text("z = 3\n")
    (tmp_path / "sp ace.py").write_text("w = 4\n")
    (tmp_path / "dup.py").write_text("\n".join(["same"] * 5) + "\n")
    return str(tmp_path)


def test_rg_n(tree: str) -> None:
    assert parse_hits("a.py:2:def foo():\nb.py:1:y = 2\na.py:3:    return 1\n", tree) == {"a.py": [2, 3], "b.py": [1]}


def test_grep_rn_dot_prefix_and_absolute(tree: str) -> None:
    out = f"./src/c.py:1:z = 3\n{tree}/b.py:1:y = 2\n"
    assert parse_hits(out, tree) == {"./src/c.py": [1], f"{tree}/b.py": [1]}


def test_single_file_default_path(tree: str) -> None:
    assert parse_hits("2:def foo():\n3:    return 1\n", tree, default_path="a.py") == {"a.py": [2, 3]}
    assert parse_hits("2:def foo():\n", tree) == {}  # no default path: nothing to attach to


def test_context_lines_and_separators_ignored(tree: str) -> None:
    out = "a.py-1-x = 1\na.py:2:def foo():\na.py-3-foo:12:bar\n--\nb.py-1-y = 2\n"
    assert parse_hits(out, tree) == {"a.py": [2]}


def test_colon_inside_matched_text(tree: str) -> None:
    assert parse_hits("a.py:2:d = {'k':1:3:}\n", tree) == {"a.py": [2]}
    assert parse_hits("sp ace.py:1:w = 4\n", tree) == {"sp ace.py": [1]}


def test_nonexistent_path_and_noise_skipped(tree: str) -> None:
    assert parse_hits("nope.py:3:x\n\nrandom text\nb.py:1:y = 2\nrg: error: foo\n", tree) == {"b.py": [1]}


def test_no_line_numbers_relocated_by_text(tree: str) -> None:
    assert parse_hits("a.py:def foo():\nb.py:y = 2\n", tree) == {"a.py": [2], "b.py": [1]}


def test_relocation_max_three_matches(tree: str) -> None:
    assert parse_hits("dup.py:same\ndup.py:same\n", tree) == {"dup.py": [1, 2, 3]}


def test_relocation_missing_text_gives_nothing(tree: str) -> None:
    assert parse_hits("a.py:not in file\n", tree) == {}


def test_relocation_skips_binary_and_huge_files(tree: str) -> None:
    Path(tree, "bin.py").write_bytes(b"x\x00\ny\n")
    Path(tree, "big.py").write_text("x\n" * 600_000)
    assert parse_hits("bin.py:x\nbig.py:x\n", tree) == {}


@pytest.mark.parametrize(
    "cmd",
    ["rg -n foo", "grep -rn x .", "git grep -n x", "cat a | grep x", "cd x && rg foo", "FOO=1 rg x", "xargs -0 grep -n x",
     "ag foo", "ack foo", "egrep -n a b", "fgrep -n a b", "/usr/bin/rg -n x", "sudo grep -n x f"],
)  # fmt: skip
def test_is_grep_yes(cmd: str) -> None:
    assert is_grep_command(cmd)


@pytest.mark.parametrize(
    "cmd", ["ls -la", "echo hi", "cat grep.txt", "python -m pytest", "git status", "git log --grep x", "rgb foo", "", "echo 'unbalanced"]
)
def test_is_grep_no(cmd: str) -> None:
    assert not is_grep_command(cmd)


def test_default_path_from_command(tree: str) -> None:
    f = default_path_from_command
    assert f("grep -n def a.py", tree) == "a.py"
    assert f("grep -n def a.py | head", tree) == "a.py"
    assert f("rg -n pat 'sp ace.py'", tree) == "sp ace.py"
    assert f("rg -n def a.py b.py", tree) is None  # two files: output would carry paths
    assert f("grep -rn x .", tree) is None
    assert f("sed -n 1,5p a.py | grep -n x", tree) is None  # numbers refer to the pipe, not the file
    assert f("grep -n 'unbalanced a.py", tree) is None


def test_default_path_requires_line_numbers(tree: str) -> None:
    f = default_path_from_command
    assert f("rg def a.py", tree) is None  # no -n: output lines are raw text, `10:30 meeting` is not a hit
    assert f("grep -in def a.py", tree) == "a.py"
    assert f("rg --line-number def a.py", tree) == "a.py"
    assert f("rg --no-heading def a.py", tree) is None


def test_relocation_is_not_fooled_by_form_feed(tree: str) -> None:
    Path(tree, "ff.py").write_text("a\n\x0c\nb\nneedle\n")  # \x0c is not a line break for grep
    assert parse_hits("ff.py:needle\n", tree) == {"ff.py": [4]}


def test_huge_lines_are_bounded(tree: str) -> None:
    t0 = time.monotonic()
    out = parse_hits("x" * 100 + ":" * 100_000 + "\n" + "a.py" + ":" * 100_000 + "\n" + "b.py:1:y = 2\n", tree)
    assert time.monotonic() - t0 < 2
    assert out == {"b.py": [1]}


def test_deadline_stops_parsing(tree: str) -> None:
    assert parse_hits("a.py:2:def foo():\n", tree, deadline=time.monotonic() - 1) == {}
