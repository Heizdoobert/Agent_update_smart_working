"""A test run must not reach the user's own files through XDG_CONFIG_HOME and the like."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from agent_system.observe import _wteam

NAMES = ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
         "CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME")


def test_probe() -> None:
    assert not [name for name in NAMES if name in os.environ]
    assert _wteam.path().startswith(os.environ["HOME"])


def test_a_run_started_with_these_variables_does_not_see_them(tmp_path: Path) -> None:
    env = {**os.environ, **{name: str(tmp_path / name) for name in NAMES}}
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--basetemp={tmp_path / 'base'}",
         f"{__file__}::test_probe"],
        env=env, cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=120,
    )
    assert run.returncode == 0, run.stdout + run.stderr
