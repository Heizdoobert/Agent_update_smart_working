"""Shared pytest configuration.

Isolation for the default SQLite store, which lives under ~/.agent_system unless
AGENT_SYSTEM_DB_DIR is set. Two autouse tiers:

* session tier pins HOME/USERPROFILE to a session tmp dir. It runs before any
  module- or session-scoped fixture, which may build a store eagerly
  (e.g. MCPServer -> SessionManager -> SQLiteStore).
* function tier pins HOME/USERPROFILE to a per-test tmp dir and
  AGENT_SYSTEM_DB_DIR to a per-test tmp dir. An AGENT_SYSTEM_DB_DIR already in
  the environment is respected. Tests that set these in their own body still
  override the value through monkeypatch.

Both tiers also unset the variables that name a user's own folders and win over
HOME, so that XDG_CONFIG_HOME and the like cannot lead a test to the real files.
They unset LINES and COLUMNS too: under pytest-xdist a worker inherits "24" and
"80" from GNU readline in the controller, and curses trusts them over the size of
the pty a test made.

Subprocesses inherit the patched os.environ unless they pass an explicit env.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

_UNSET = ("LINES", "COLUMNS",
          "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
          "CLAUDE_CONFIG_DIR", "CODEX_HOME", "HERMES_HOME")


@pytest.fixture(autouse=True, scope="session")
def _isolate_home_session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    home = tmp_path_factory.mktemp("session_home")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(home))
        mp.setenv("USERPROFILE", str(home))
        for name in _UNSET:
            mp.delenv(name, raising=False)
        yield


@pytest.fixture(autouse=True)
def _isolate_agent_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    home = tmp_path_factory.mktemp("isolated_home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in _UNSET:
        monkeypatch.delenv(name, raising=False)
    if sys.platform == "win32":  # client configs and state live here, not under USERPROFILE
        monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
        monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    if not os.environ.get("AGENT_SYSTEM_DB_DIR"):
        monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path_factory.mktemp("agent_db")))
    yield


@pytest.fixture(scope="session")
def make_script() -> Callable[[Path, str], Path]:
    """Install Python source as a program the OS runs by path: a shebang file, or ``<path>.cmd`` on Windows."""

    def make(path: Path, source: str) -> Path:
        if sys.platform == "win32":
            path.with_suffix(".py").write_text(source, encoding="utf-8")
            path = path.with_suffix(".cmd")
            path.write_text(f'@"{sys.executable}" "{path.with_suffix(".py")}" %*\n', encoding="utf-8")
        else:
            path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
            path.chmod(0o755)
        return path

    return make
