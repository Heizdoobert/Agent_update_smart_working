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

Subprocesses inherit the patched os.environ unless they pass an explicit env.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True, scope="session")
def _isolate_home_session(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    home = tmp_path_factory.mktemp("session_home")
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("HOME", str(home))
        mp.setenv("USERPROFILE", str(home))
        yield


@pytest.fixture(autouse=True)
def _isolate_agent_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    home = tmp_path_factory.mktemp("isolated_home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    if not os.environ.get("AGENT_SYSTEM_DB_DIR"):
        monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path_factory.mktemp("agent_db")))
    yield
