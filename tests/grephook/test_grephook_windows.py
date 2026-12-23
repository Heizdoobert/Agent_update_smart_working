"""Windows-only behaviour of the grep hook."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_system.grephook.parse import default_path_from_command, is_grep_command

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.mark.parametrize("powershell", [False, True])
def test_drive_path_kept(tmp_path: Path, powershell: bool) -> None:
    f = tmp_path / "a.py"
    f.write_text("x = 1\n")
    assert default_path_from_command(f"rg -n x {f}", str(tmp_path), powershell) == str(f)


@pytest.mark.parametrize("cmd", [r"C:\bin\RG.EXE foo", r'"C:\Program Files\rg.exe" foo', "Grep.exe foo"])
def test_tool_names(cmd: str) -> None:
    assert is_grep_command(cmd, powershell=True)


def test_bash_escapes_still_posix() -> None:
    assert not is_grep_command(r"echo a\;rg")
    assert is_grep_command(r'rg "def foo\(" src')


@pytest.mark.parametrize("cmd", ["rg $x", "rg `n a", "rg a; ls", "rg @args", "rg (gc p)", "% { rg a }", 'rg "$x"', "rg 'a", "ls\nrg a"])
def test_powershell_unsafe_passes_through(cmd: str) -> None:
    assert not is_grep_command(cmd, powershell=True)


def test_powershell_quoted_regex_is_fine() -> None:
    assert is_grep_command(r"""rg 'foo$|(a;b)' "def x\(" .""", powershell=True)


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
def test_entry_point_non_ascii_without_utf8_mode(tmp_path: Path, tool: str) -> None:
    d = tmp_path / "thư mục"
    d.mkdir()
    f = d / "mã.py"
    f.write_text("def chào():\n    return 'xin chào'\n", encoding="utf-8")
    cmd = f'rg -n "chào" "{f.as_posix() if tool == "Bash" else f}"'
    data = {
        "tool_name": tool,
        "cwd": str(tmp_path),
        "tool_input": {"command": cmd},
        "tool_response": {"stdout": "2:    return 'xin chào'\r\n"},
    }
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    env["PYTHONPATH"] = str(Path(__file__).parents[2])
    run = subprocess.run(
        [sys.executable, "-m", "agent_system.grephook.claude"],
        input=json.dumps(data, ensure_ascii=False).encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=60,
        check=True,
    )
    ctx = json.loads(run.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "mã.py:1-2 chào <- 2" in ctx
