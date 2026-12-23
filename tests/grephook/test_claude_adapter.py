from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_system.grephook import claude
from agent_system.grephook import enclose as enc
from agent_system.grephook.enclose import Symbol

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for f in FIXTURES.glob("sample.*"):
        shutil.copy(f, tmp_path / f.name)
    return tmp_path


def run(stdin: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    return subprocess.run(
        [sys.executable, "-m", "agent_system.grephook.claude"], input=stdin, capture_output=True, text=True, cwd=cwd, env=env, timeout=30
    )


def payload(tool: str, tool_input: dict[str, Any], tool_response: Any, cwd: Path) -> str:
    """Shaped like a real PostToolUse event (docs: code.claude.com/docs/en/hooks)."""
    return json.dumps(
        {
            "session_id": "abc",
            "transcript_path": "/tmp/t.jsonl",
            "cwd": str(cwd),
            "permission_mode": "default",
            "hook_event_name": "PostToolUse",
            "tool_name": tool,
            "tool_input": tool_input,
            "tool_response": tool_response,
            "tool_use_id": "toolu_01",
            "duration_ms": 12,
        }
    )


def bash(cmd: str, stdout: str, cwd: Path) -> str:
    return payload("Bash", {"command": cmd, "description": "d"}, {"stdout": stdout, "stderr": "", "interrupted": False, "isImage": False}, cwd)


def context(proc: subprocess.CompletedProcess[str]) -> str:
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert set(out) == {"hookSpecificOutput"}  # never updatedToolOutput / decision
    assert set(out["hookSpecificOutput"]) == {"hookEventName", "additionalContext"}
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    return str(out["hookSpecificOutput"]["additionalContext"])


def test_bash_rg(tree: Path) -> None:
    ctx = context(run(bash("rg -n 'return' sample.py", "13:            return 1\n", tree), tree))  # single file, no path in output
    assert ctx == f"{claude.HEADER}\nsample.py:12-13 Outer.Inner.m <- 13"


def test_bash_rg_multi_file(tree: Path) -> None:
    for lang in ("typescript", "go"):
        if enc._ts_language(lang) is None:
            pytest.skip("tree-sitter grammars not available")
    out = "sample.py:5:    return x + 1\nsample.py:13:            return 1\nsample.ts:8:    return a + this.inner;\nsample.go:12:\treturn x + 1\n"
    ctx = context(run(bash("rg -n return .", out, tree), tree))
    assert "sample.py:4-5 top <- 5" in ctx
    assert "sample.py:12-13 Outer.Inner.m <- 13" in ctx
    assert "sample.ts:7-9 Outer.method <- 8" in ctx
    assert "sample.go:11-13 helper <- 12" in ctx


def test_bash_single_file_grep_uses_command_path(tree: Path) -> None:
    ctx = context(run(bash("grep -n return sample.py", "5:    return x + 1\n", tree), tree))
    assert "sample.py:4-5 top <- 5" in ctx


def test_bash_rg_without_line_numbers(tree: Path) -> None:
    ctx = context(run(bash("rg return", "sample.py:    return x + 1\n", tree), tree))
    assert "sample.py:4-5 top <- 5" in ctx


def test_cwd_comes_from_payload_not_process(tree: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    ctx = context(run(bash("rg -n return .", "sample.py:5:    return x + 1\n", tree), elsewhere))
    assert "sample.py:4-5 top <- 5" in ctx


@pytest.mark.parametrize("cmd", ["ls -la", "echo hi", "cat sample.py"])
def test_bash_non_grep_is_silent(tree: Path, cmd: str) -> None:
    p = run(bash(cmd, "sample.py:5:    return x + 1\n", tree), tree)
    assert (p.returncode, p.stdout) == (0, "")


def test_bash_module_level_hit_is_silent(tree: Path) -> None:
    p = run(bash("rg -n VALUE sample.py", "25:VALUE = top(2)\n", tree), tree)
    assert (p.returncode, p.stdout) == (0, "")


def test_grep_files_with_matches_is_silent(tree: Path) -> None:
    p = run(payload("Grep", {"pattern": "return", "output_mode": "files_with_matches"}, {"content": "sample.py\n"}, tree), tree)
    assert (p.returncode, p.stdout) == (0, "")


def test_grep_content_mode(tree: Path) -> None:
    if enc._ts_language("typescript") is None:
        pytest.skip("tree-sitter grammars not available")
    resp = {"mode": "content", "content": "sample.py:5:    return x + 1\nsample.ts:13:  return x * 2;\n", "numLines": 2}
    ctx = context(run(payload("Grep", {"pattern": "return", "output_mode": "content", "-n": True}, resp, tree), tree))
    assert "sample.py:4-5 top <- 5" in ctx and "sample.ts:12-14 topFn <- 13" in ctx


def test_grep_content_string_response_and_file_path(tree: Path) -> None:
    ti = {"pattern": "return", "output_mode": "content", "path": "sample.py"}
    ctx = context(run(payload("Grep", ti, "5:    return x + 1\n", tree), tree))
    assert "sample.py:4-5 top <- 5" in ctx


@pytest.mark.parametrize("stdin", ["", "not json", "[]", "null", '{"tool_name": "Bash"}', '{"tool_name": 5, "tool_input": 3}'])
def test_garbage_stdin_exits_zero_silently(tree: Path, stdin: str) -> None:
    p = run(stdin, tree)
    assert (p.returncode, p.stdout) == (0, "")


def test_failed_call_string_tool_response(tree: Path) -> None:
    p = run(payload("Bash", {"command": "rg -n x"}, "Error: command failed", tree), tree)
    assert (p.returncode, p.stdout) == (0, "")


def test_500_hits_are_capped(tree: Path) -> None:
    (tree / "big.py").write_text("".join(f"def f{i}():\n    return {i}\n" for i in range(500)))
    out = "".join(f"big.py:{2 * i + 1}:def f{i}():\n" for i in range(500))
    ctx = context(run(bash("rg -n def big.py", out, tree), tree))
    assert len(ctx) <= 2000
    assert len(ctx.splitlines()) <= 32  # header + 30 symbols + "+N more"
    assert ctx.splitlines()[-1].endswith(" more") and ctx.splitlines()[-1].startswith("+")


def test_render_empty_and_caps() -> None:
    assert claude.render([]) == ""
    syms = [Symbol(f"dir/file{i}.py", i, i + 1, ("Cls", "meth"), (i,)) for i in range(1, 100)]
    out = claude.render(syms)
    assert out.splitlines()[0] == claude.HEADER
    assert out.splitlines()[1] == "dir/file1.py:1-2 Cls.meth <- 1"
    assert out.splitlines()[-1] == "+69 more"
    long = [Symbol("p" * 400 + str(i), 1, 2, ("f",), (1,)) for i in range(20)]
    assert len(claude.render(long)) <= 2000


def test_render_many_hits_in_one_symbol() -> None:
    out = claude.render([Symbol("a.py", 1, 99, ("f",), tuple(range(2, 60)))])
    assert out.splitlines()[1].startswith("a.py:1-99 f <- 2,3,4")
    assert len(out.splitlines()[1]) < 100


def test_file_limit(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude, "MAX_FILES", 1)
    data = json.loads(bash("rg -n return .", "sample.py:5:x\nsample.ts:8:y\n", tree))
    ctx = claude.build_context(data)
    assert "sample.py" in ctx and "sample.ts" not in ctx


def test_deadline_stops_work(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude, "DEADLINE_S", -1.0)
    data = json.loads(bash("rg -n return .", "sample.py:5:x\n", tree))
    assert claude.build_context(data) == ""


def test_grep_tool_single_file_needs_line_numbers(tree: Path) -> None:
    ti = {"pattern": "return", "output_mode": "content", "path": "sample.py", "-n": False}
    p = run(payload("Grep", ti, "10:30 meeting\n", tree), tree)
    assert (p.returncode, p.stdout) == (0, "")


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths in the commands")
def test_cd_reads_the_folder_that_was_searched(tmp_path: Path) -> None:
    here, there = tmp_path / "here", tmp_path / "there"
    for d, name in ((here, "wrong"), (there, "right")):
        d.mkdir()
        (d / "a.py").write_text(f"def {name}():\n    return 1\n", encoding="utf-8")
    hit = "a.py:2:    return 1\n"

    def ctx(cmd: str, out: str = hit) -> str:
        return claude.build_context(json.loads(bash(cmd, out, here)))

    assert "wrong" in ctx("grep -rn return .")
    for cmd in (f"cd {there} && grep -rn return .", f"cd '{there}'; rg -n return", f"cd {there}\ngrep -rn return ."):
        assert "a.py:1-2 right <- 2" in ctx(cmd), cmd
    assert "a.py:1-2 right <- 2" in ctx(f"cd {there} && grep -n return a.py", "2:    return 1\n")
    for cmd in (
        "cd ../there && grep -rn return .",
        'cd "$X" && grep -rn return .',
        f"cd {there} && cd .. && grep -rn return .",
        f"(cd {there} && grep -rn return .)",
        f"cd {tmp_path}/gone; grep -rn return .",
        f"true && cd {there} && grep -rn return .",
        f"git -C {there} grep -n return",
    ):
        assert ctx(cmd) == "", cmd
