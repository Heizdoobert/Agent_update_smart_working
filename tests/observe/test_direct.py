"""A run without hooks does not go to a proxy on this machine (`chat.direct`)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_system.observe import _wclaude, _wsuper, chat
from agent_system.sdk import librarian

PROXY = "http://127.0.0.1:8787/x"
DIRECT = {"env": {"ANTHROPIC_BASE_URL": chat.API}}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in list(os.environ):
        if name.startswith(("ANTHROPIC_", "CLAUDE_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/claude")
    return tmp_path


def put(path: Path, env: object = None, **more: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"env": env or {}, **more}), encoding="utf-8")


def added(cwd: Path, *args: str) -> object:
    out = chat.direct(["--safe-mode", *args], str(cwd))
    return json.loads(out[out.index("--settings") + 1]) if "--settings" in out else None


@pytest.mark.parametrize("url", [PROXY, "http://localhost:8787", "http://[::1]:8787", "http://127.5.5.5"])
def test_loopback_goes_direct(home: Path, url: str) -> None:
    put(home / "settings.json", {"ANTHROPIC_BASE_URL": url})
    assert added(home) == DIRECT
    assert chat.direct(["-p"], str(home)) == ["-p"]  # a run with hooks keeps the proxy


@pytest.mark.parametrize("env", [
    {"ANTHROPIC_BASE_URL": "https://gateway.example.com"}, {"ANTHROPIC_BASE_URL": ""},
    {"ANTHROPIC_BASE_URL": PROXY, "ANTHROPIC_API_KEY": "k"}, {"ANTHROPIC_BASE_URL": PROXY, "ANTHROPIC_AUTH_TOKEN": "k"},
    {"ANTHROPIC_BASE_URL": PROXY, "CLAUDE_CODE_USE_VERTEX": "1"},
    {"ANTHROPIC_BASE_URL": PROXY, "ANTHROPIC_CUSTOM_HEADERS": "x-litellm-api-key: k"},
])
def test_gateway_and_key_users_stay(home: Path, env: dict[str, str]) -> None:
    put(home / "settings.json", env)
    assert added(home) is None


def test_the_higher_level_wins(home: Path) -> None:
    repo, tree = home / "repo", home / "tree"
    (repo / ".git" / "worktrees" / "t").mkdir(parents=True)
    put(repo / "sub" / "x")
    put(tree / "x")
    (tree / ".git").write_text(f"gitdir: {repo}/.git/worktrees/t\n", encoding="utf-8")
    put(home / "settings.json", {"ANTHROPIC_BASE_URL": PROXY})
    put(repo / ".claude" / "settings.local.json", {"ANTHROPIC_BASE_URL": "https://gateway.example.com"})
    assert added(repo / "sub") is None and added(tree) is None and added(home) == DIRECT
    put(home / "k" / ".claude" / "settings.json", apiKeyHelper="echo k")
    assert added(home / "k") is None
    put(home / "remote-settings.json", {"ANTHROPIC_BASE_URL": PROXY})  # managed
    assert added(home) is None


def test_settings_are_merged_and_a_broken_file_stops_nothing(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (home / "settings.json").write_text("{", encoding="utf-8")
    assert added(home) is None
    monkeypatch.setenv("ANTHROPIC_BASE_URL", PROXY)
    assert added(home, "--settings", '{"env": {"A": "1"}, "b": 2}') == {"env": {"A": "1", **DIRECT["env"]}, "b": 2}
    assert chat.direct(["--safe-mode", "--settings", "file.json"], str(home)) == ["--safe-mode", "--settings", "file.json"]


def test_supervisor_and_librarian_get_it(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sup = SimpleNamespace(supervisor=True, extra=_wsuper.ARGS, cwd=str(home))
    assert _wclaude.Claude().extra(sup) == _wsuper.ARGS  # type: ignore[arg-type]
    put(home / "settings.json", {"ANTHROPIC_BASE_URL": PROXY})  # asked again at each start
    assert json.dumps(DIRECT) in _wclaude.Claude().extra(sup)  # type: ignore[arg-type]
    ran: list[list[str]] = []
    monkeypatch.setattr(librarian.subprocess, "run", lambda argv, **_: ran.append(argv) or SimpleNamespace(stdout="", returncode=1))
    librarian._ask("x")
    assert json.dumps(DIRECT) in ran[0]
