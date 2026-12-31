"""The folder notes of agent-top: what the hook adds to a search, and when the command that writes them is run."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_system.observe import _wmap
from agent_system.storage.sqlite_store import SQLiteStore


def key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A project with notes, and beside it another project and an untagged row, in a store of its own."""
    project, other, store = tmp_path / "project", tmp_path / "other", tmp_path / "store"
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(store))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for d in (project / "src" / "deep", project / "docs", other / "lib"):
        d.mkdir(parents=True)
    SQLiteStore(db_path=store / "agent_system.db")
    conn = sqlite3.connect(store / "agent_system.db")
    rows: list[tuple[Path, str, Path | None]] = [
        (project, "project ~ the whole", project),
        (project / "src", "src/ ~ sources", project),
        (project / "docs", "docs/ ~ texts", None),  # untagged
        (other, "other ~ elsewhere", other),
        (other / "lib", "lib/ ~ not yours", other),
    ]
    for folder, text, root in rows:
        meta = {"root": key(root), "checkout": key(root), "commit": "abc1234"} if root else {}
        conn.execute("INSERT INTO memories VALUES (?,?,?,1.0,0,?)", ("map:" + key(folder), "project_map", text, json.dumps(meta)))
    conn.commit()
    conn.close()
    return project, other


def hook(event: dict[str, Any] | str) -> str:
    """What the command that `with_hook` sets says to claude."""
    settings = json.loads(_wmap.with_hook([])[1])
    run = settings["hooks"]["PostToolUse"][0]["hooks"][0]
    data = event if isinstance(event, str) else json.dumps(event)
    p = subprocess.run([run["command"], *run["args"]], input=data, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0 and not p.stderr
    return json.loads(p.stdout)["hookSpecificOutput"]["additionalContext"] if p.stdout else ""


def event(cwd: Path, tool: str = "Glob", name: str = "PostToolUse", **more: Any) -> dict[str, Any]:
    return {"session_id": "s-1", "hook_event_name": name, "tool_name": tool, "cwd": str(cwd), "tool_input": {}, **more}


def test_a_note_comes_once_for_each_agent_and_only_of_its_own_project(world: tuple[Path, Path]) -> None:
    project, other = world
    found = {"filenames": [str(project / "src" / "deep" / "a.py"), str(project / "docs" / "b.md"), str(other / "lib" / "c.py")]}
    said = hook(event(project, tool_response=found))
    assert said.startswith("[agent-top] Folder notes at abc1234. After ~")
    assert said.split("\n")[1:] == ["project ~ the whole", "src/ ~ sources"]
    assert hook(event(project, tool_response=found)) == ""  # this agent has had them
    content = {"filenames": [], "content": "src/deep/a.py:3:x = 1\n7:y\n"}  # Grep in content mode names the files here
    grep = event(project, "Grep", agent_id="a1", tool_response=content)
    assert "src/ ~ sources" in hook(grep)
    assert hook(grep) == ""
    hook({"session_id": "s-1", "agent_id": "a1", "hook_event_name": "SessionStart", "source": "compact"})
    assert "src/ ~ sources" in hook(grep)
    assert hook(event(project, tool_response=found)) == ""  # the main agent was not compacted
    # a failed search, in a worktree of a role of a team
    tree = project / ".claude" / "worktrees" / "agent-7f"
    failed = event(tree, name="PostToolUseFailure", agent_id="a2", tool_input={"path": str(tree / "src")})
    assert hook(failed).split("\n")[1:] == ["project ~ the whole", "src/ ~ sources"]
    assert hook(event(project.parent, agent_id="a3", tool_response=found)) == ""  # no project of this conversation


def test_a_hook_that_cannot_read_says_nothing(world: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project, _ = world
    assert hook("{broken") == ""
    lock = sqlite3.connect(tmp_path / "store" / "agent_system.db")
    lock.executescript("PRAGMA journal_mode=DELETE; BEGIN EXCLUSIVE;")
    assert hook(event(project)) == ""
    lock.close()
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path / "none"))
    assert hook(event(project)) == "" and not (tmp_path / "none").exists()


def test_the_hook_joins_the_settings_that_are_there_and_leaves_the_list_as_it_is() -> None:
    args = ["--model", "haiku", "--settings", json.dumps({"hooks": {"PostToolUse": [{"matcher": "x"}]}, "a": 1})]
    before = list(args)
    out = _wmap.with_hook(args)
    settings = json.loads(out[3])
    assert args == before and out[:3] == before[:3] and len(out) == 4 and settings["a"] == 1
    assert [h["matcher"] for h in settings["hooks"]["PostToolUse"]] == ["x", "Glob|Grep|Read"]
    alone = _wmap.with_hook(["--model", "haiku"])
    assert alone[2] == "--settings" and set(json.loads(alone[3])["hooks"]) == {"PostToolUse", "PostToolUseFailure", "SessionStart"}


class Run:
    """In the place of the command: it says what the test puts in, when the test lets it end."""

    all: list[Run] = []

    def __init__(self, argv: list[str], stdout: Any, **_: Any) -> None:
        self.argv, self.out, self.code = argv, stdout, None
        Run.all.append(self)

    def poll(self) -> int | None:
        return self.code

    def end(self, note: str) -> None:
        self.out.write((json.dumps({"folders": 3, "commit": "abc1234", "note": note}) + "\n").encode())
        self.code = 0


def test_a_run_after_the_first_message_one_at_a_time_and_later_after_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    Run.all, clock = [], [1000.0]
    monkeypatch.setattr(_wmap.subprocess, "Popen", Run)
    monkeypatch.setattr(_wmap.shutil, "which", lambda name: name)
    monkeypatch.setattr(_wmap.time, "monotonic", lambda: clock[0])

    def conv(cwd: str) -> Any:
        return SimpleNamespace(backend=SimpleNamespace(name="claude"), supervisor=False, cwd=cwd, items=[])

    a, b = conv("/a"), conv("/b")
    app: Any = SimpleNamespace(maps=_wmap.Maps(), m=SimpleNamespace(roots=[a, b]))
    assert not _wmap.tick(app) and not Run.all  # nothing was said yet
    a.items = b.items = [SimpleNamespace(kind="user")]
    _wmap.tick(app)
    _wmap.tick(app)
    assert [r.argv[-4:] for r in Run.all] == [["memory", "map", "--root", "/a"]] and app.maps.line("/a") == "updating"
    Run.all[0].end("")
    _wmap.tick(app)  # takes it in, and starts the other one
    assert app.maps.line("/a") == "3 folders, abc1234" and Run.all[-1].argv[-1] == "/b"
    a.items = []
    for wait in (1200, 2400, 3600, 3600):
        Run.all[-1].end("no git")
        _wmap.tick(app)
        assert app.maps.line("/b") == "failed (no git)"
        runs = len(Run.all)
        clock[0] += wait - 1
        _wmap.tick(app)
        assert len(Run.all) == runs
        clock[0] += 1
        _wmap.tick(app)
        assert len(Run.all) == runs + 1


def test_no_temp_folder_does_not_end_the_window_and_a_lock_is_no_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    conv: Any = SimpleNamespace(backend=SimpleNamespace(name="claude"), supervisor=False, cwd="/a", items=[SimpleNamespace(kind="user")])
    app: Any = SimpleNamespace(maps=_wmap.Maps(), m=SimpleNamespace(roots=[conv]))
    monkeypatch.setattr(_wmap.shutil, "which", lambda name: name)

    def none() -> None:
        raise OSError("no temp folder")

    monkeypatch.setattr(_wmap.tempfile, "TemporaryFile", none)
    assert _wmap.tick(app) and app.maps.line("/a") == "failed (OSError)"
    app.maps.folder = "/b"
    with monkeypatch.context() as said:
        said.setattr(_wmap, "stop", lambda m: None)
        app.maps.out = io.BytesIO(b'{"note": "locked"}')
        _wmap._done(app.maps, 0.0, "")
    assert app.maps.line("/b") == "updating elsewhere" and app.maps.due["/b"] == _wmap.EVERY
