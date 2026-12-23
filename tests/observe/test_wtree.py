"""A git worktree of its own for the Builder: only when it is switched on, only in a git repository, never removed or merged."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from test_team import Fake, app, bind, config, press, row, screen  # noqa: F401
from test_wpool import chief, end, got, hub, say  # noqa: F401

from agent_system.observe import _wintop, _wpool, _wteam, _wteamrun, _wtree


def git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    return subprocess.run(["git", *who, *args], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("a")
    git(tmp_path, "add", "sub")
    git(tmp_path, "commit", "-q", "-m", "one")
    return tmp_path


def trees(folder: Path) -> list[str]:
    return [ln for ln in git(folder, "worktree", "list", "--porcelain").split("\n") if ln.startswith("worktree ")][1:]


def team(platform: str = "claude", on: bool = True) -> _wteam.Config:
    cfg = _wteam.defaults()
    cfg["builder"] = _wteam.bound(cfg["builder"], platform, "sonnet" if platform == "claude" else "gpt-a")
    if on:
        cfg["builder"]["worktree"] = True
    return cfg


def test_the_file_takes_it_only_for_a_role_that_writes() -> None:
    assert "worktree" not in json.dumps(_wteam.defaults()) and _wteam.problem(team()) == ""
    bad = team()
    bad["builder"]["worktree"] = "yes"
    assert "not true or false" in _wteam.problem(bad)
    bad = _wteam.defaults()
    bad["reviewer"]["worktree"] = True
    assert "writes no files" in _wteam.problem(bad)


def test_claude_makes_those_of_its_own_sub_agents() -> None:
    args = _wteam.launch_args(team())
    agents, more = (json.loads(args[args.index(flag) + 1]) for flag in ("--agents", "--settings"))
    assert [k for k, a in agents.items() if "isolation" in a] == ["builder"] and agents["builder"]["isolation"] == "worktree"
    assert more["worktree"] == {"baseRef": "head"} and "Never merge it" in args[-1]
    assert "isolation" not in " ".join(_wteam.solo_args(team(), "builder"))  # agent-top makes that one
    plain = team(on=False)
    assert _wteam.launch_args(plain) == _wteam.launch_args(_wteam.defaults())
    assert "isolation" not in _wteam.agents_json(plain, ["builder"], team=True) and "worktree" not in _wteam.brief(plain)


def test_without_a_repository_or_a_commit_there_is_none(tmp_path: Path, repo: Path) -> None:
    assert _wteam.apart(team(), str(repo)) == (team(), "")
    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-q")
    cfg, why = _wteam.apart(team(), str(empty))
    assert cfg == team(on=False) and "no git repository with a commit" in why
    assert _wtree.make(str(empty), "builder")[0] == ""


def test_a_worktree_starts_from_the_last_commit_in_the_same_folder(repo: Path) -> None:
    (repo / "sub" / "a.txt").write_text("not committed")
    one, two = (Path(_wtree.make(str(repo / "sub"), "builder")[0]) for _ in range(2))
    assert one != two and one.name == "sub" and (one / "a.txt").read_text() == "a"
    assert _wpool.where(str(one)) == _wpool.where(str(repo / "sub")) != _wpool.where(str(repo))
    name = one.parent.name
    assert git(one, "branch", "--show-current") == name and name in _wtree.note(str(one)) and _wtree.note(str(repo)) == ""


def test_binding_switches_it_and_start_works_there(config: Path, repo: Path, hub: _wintop.App) -> None:  # noqa: F811
    cos = chief(hub)
    hub.enter("")
    bind(hub, "reviewer")
    assert "own git worktree" not in str(hub.hub.entries())
    bind(hub, "builder")
    row(hub, "tree")
    assert json.loads(config.read_text())["builder"]["worktree"] is True and "you merge" in hub.v.msg
    assert "own git worktree: on" in screen(hub, 80)
    for _ in range(2):  # nothing was said in it: the second START makes no other one
        hub.enter("")
        bind(hub, "builder", "start")
        press(hub, "\r")
    conv = hub.m.roots[-1]
    assert len(trees(repo)) == 1 and _wtree.home(conv.cwd) != conv.cwd and conv.cwd in hub.v.msg
    assert conv.duty and "worktree of your own" in conv.duty.text
    say(hub, conv, "build it")
    (Path(conv.cwd) / "new.txt").write_text("work")
    end(conv, "built")
    hub.m.pool.pump(hub)
    assert conv.cwd in got(hub, cos)[-1] and "Nothing was merged" in got(hub, cos)[-1]  # the lead knows where it is
    assert (Path(conv.cwd) / "new.txt").exists() and not (repo / "new.txt").exists()
    hub.enter("")
    bind(hub, "builder")
    row(hub, "tree")
    assert "worktree" not in config.read_text() and len(trees(repo)) == 1  # what is there stays


def test_start_says_why_there_is_none(config: Path, tmp_path: Path, app: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    _wteam.save(team(), None)
    bind(app, "builder", "start")
    monkeypatch.setattr(_wtree, "can", lambda cwd: True)
    monkeypatch.setattr(_wtree, "make", lambda cwd, role: ("", "no room"))
    press(app, "\r")
    assert not app.m.roots and "not started" in app.v.msg and "no room" in app.v.msg  # not in the shared folder instead
    monkeypatch.setattr(_wtree, "can", lambda cwd: False)
    press(app, "\r")
    assert app.m.roots[0].cwd == str(tmp_path) and "no git repository" in app.v.msg


@pytest.mark.skipif(sys.platform not in ("win32", "linux"), reason="as test_wteamrun")
def test_a_job_on_another_platform_writes_there(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = repo.parent / f"{repo.name}-bin"
    fake.mkdir()
    (fake / "fake.py").write_text("import sys\nsys.stdin.read()\nopen('new.txt', 'w').write('work')\nprint('built')\n")
    if sys.platform == "win32":
        (fake / "codex.cmd").write_text(f'@"{sys.executable}" "%~dp0fake.py" %*\n')
    else:
        (fake / "codex").write_text(f"#!/bin/sh\nexec '{sys.executable}' '{fake}/fake.py'\n")
        (fake / "codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("CODEX_HOME", str(fake))
    entry = json.loads(_wteam._server(team("codex")))["mcpServers"][_wteam.SERVER]
    p = subprocess.Popen([entry["command"], *entry["args"]], cwd=repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert p.stdin and p.stdout
        call = {"id": 1, "method": "tools/call", "params": {"name": "builder", "arguments": {"title": "t", "brief": "build"}}}
        p.stdin.write(json.dumps(call).encode() + b"\n")
        p.stdin.flush()
        result = json.loads(p.stdout.readline())["result"]
    finally:
        p.communicate(timeout=30)
    (tree,) = [Path(t.removeprefix("worktree ")) for t in trees(repo)]
    text = result["content"][0]["text"]
    assert not result["isError"] and "built" in text and f"branch {tree.name}" in text
    assert (tree / "new.txt").exists() and not (repo / "new.txt").exists()


def test_the_request_of_a_job_names_the_worktree() -> None:
    assert "new git worktree" in _wteam.handover("builder", "codex", "m", True) and _wteamrun.CLIS
    assert "worktree" not in _wteam.handover("builder", "codex", "m")
