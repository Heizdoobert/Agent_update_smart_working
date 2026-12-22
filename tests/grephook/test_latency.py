"""Latency guards for the hook. No timing asserts: they check what gets imported and which files get read."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_system.grephook import claude
from agent_system.grephook import enclose as enc

ROOT = Path(__file__).resolve().parents[2]


def imported_after(code: str) -> set[str]:
    """Modules loaded by ``code`` in a fresh interpreter running this source tree."""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    script = f"import sys\n{code}\nprint(' '.join(sys.modules))"
    p = subprocess.run([sys.executable, "-S", "-c", script], capture_output=True, text=True, env=env, timeout=60, check=True)
    return set(p.stdout.split())


def test_hook_import_skips_package_metadata() -> None:
    assert "importlib.metadata" not in imported_after("import agent_system.grephook.claude")


def test_version_still_resolves() -> None:
    imported_after("from agent_system import __version__\nassert __version__\nimport agent_system\nassert not hasattr(agent_system, 'nope')")


def test_parse_import_does_not_load_enclose() -> None:
    assert "agent_system.grephook.enclose" not in imported_after("import agent_system.grephook.parse")


def test_non_grep_command_does_not_load_parser() -> None:
    code = (
        "from agent_system.grephook import claude\n"
        "data = {'tool_name': 'Bash', 'tool_input': {'command': 'git log --tags -3'}, 'tool_response': {'stdout': 'a.py:1:x'}}\n"
        "assert claude.build_context(data) == ''"
    )
    assert "agent_system.grephook.parse" not in imported_after(code)


@pytest.mark.parametrize("cmd", ["rg x", "grep -rn x .", "egrep x f", "fgrep x f", "ag x", "ack x", 'r""g x', "\\grep x f", "/usr/bin/rg x"])
def test_prefilter_keeps_every_grep_tool(cmd: str) -> None:
    assert claude._may_grep(cmd)


@pytest.mark.parametrize("numbered", [True, False])
def test_unsupported_files_are_not_read_and_do_not_use_the_budget(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, numbered: bool) -> None:
    names = [f"data{i}.json" for i in range(claude.MAX_FILES + 5)]
    for name in names:
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    num = "2:" if numbered else ""
    out = "".join(f"{n}:{'1:' if numbered else ''}x = 1\n" for n in names) + f"a.py:{num}    return 1\n"
    read: list[str] = []
    real = enc.read_source

    def spy(path: str, cwd: str = ".") -> bytes | None:
        read.append(path)
        return real(path, cwd)

    monkeypatch.setattr(enc, "read_source", spy)
    data = {"cwd": str(tmp_path), "tool_name": "Bash", "tool_input": {"command": "rg x"}, "tool_response": {"stdout": out}}
    assert "a.py:1-2 f <- 2" in claude.build_context(data)
    assert set(read) == {"a.py"}
