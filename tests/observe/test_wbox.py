"""The locked shell of Researcher and Reviewer: what its box lets through, what the hook denies, and no Bash without it."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _wbox, _wclaude, _wteam, _wtrans

SID = "0f0f0f0f-1111-2222-3333-444444444444"
# inside the box of a role bwrap may not make another one; in CI a machine that cannot lock is a failure
real_box = pytest.mark.skipif(
    sys.platform != "linux" or (bool(_wbox.probe()) and not os.environ.get("CI")), reason="this machine cannot lock a shell"
)


@pytest.fixture(autouse=True)
def fresh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A fake home with fake keys, and a project that is the work folder."""
    home, work = Path.home(), tmp_path / "work"
    work.mkdir()
    (home / ".ssh").mkdir()
    for name in (".ssh/id", ".git-credentials", ".claude.json"):
        (home / name).write_text("FAKE-KEY")
    monkeypatch.chdir(work)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    cached = _wteam.unlocked  # a test may put another function there
    cached.cache_clear()
    yield work
    cached.cache_clear()


Shell = Callable[..., tuple[str, bool]]


@pytest.fixture
def box() -> Iterator[Callable[[], Shell]]:
    """Starts the server as claude does and gives a function that calls its tool."""
    started: list[tuple[subprocess.Popen[str], str]] = []

    def start() -> Shell:
        p = subprocess.Popen(
            [sys.executable, "-I", _wbox.__file__], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8"
        )

        def call(command: str, **more: Any) -> tuple[str, bool]:
            assert p.stdin and p.stdout
            params = {"name": "shell", "arguments": {"command": command, **more}}
            p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}) + "\n")
            p.stdin.flush()
            r = json.loads(p.stdout.readline())["result"]
            return r["content"][0]["text"], not r["isError"]

        tmp = call('printf %s "$TMPDIR"')[0].split("\n")[0]
        assert tmp.startswith(_wbox.TMP)
        started.append((p, tmp))
        return call

    yield start
    for p, tmp in started:
        assert p.stdin and p.stdout
        p.stdin.close()
        p.wait(30)
        p.stdout.close()
        shutil.rmtree(tmp, ignore_errors=True)


def git(*args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args], check=True,
                   capture_output=True)


@real_box
def test_only_the_temp_folder_can_be_written(fresh: Path, box: Callable[[], Shell], monkeypatch: pytest.MonkeyPatch) -> None:
    git("init", "-q", ".")
    git("commit", "-q", "--allow-empty", "-m", "one")
    tree = Path.home() / ".hidden" / "tree"  # a worktree below a hidden folder, its git folder outside it
    git("worktree", "add", "-q", str(tree))
    monkeypatch.chdir(tree)
    sh = box()
    assert sh("git log --oneline")[1]
    for command in (
        "echo x > file", f"echo x > {fresh}/file", f"echo x > {fresh}/.git/file", "git commit --allow-empty -m two",
        f'ln -s {fresh} "$TMPDIR/l" && echo x > "$TMPDIR/l/file"', "echo x > /tmp/file-of-the-box", "echo x > ~/file",
    ):
        text, ok = sh(command)
        assert not ok and "Read-only file system" in text, (command, text)
    assert not (fresh / "file").exists() and not (fresh / ".git" / "file").exists() and not (tree / "file").exists()
    assert sh('echo kept > "$TMPDIR/f"')[1] and sh('cat "$TMPDIR/f"')[0].startswith("kept")
    assert sh('git clone -q . "$TMPDIR/c" && git -C "$TMPDIR/c" -c user.name=t -c user.email=t@t commit -q --allow-empty -m 2')[1]


@real_box
def test_keys_logins_and_sockets_are_not_in_the_box(
    fresh: Path, box: Callable[[], Shell], monkeypatch: pytest.MonkeyPatch
) -> None:
    home = Path.home()
    (home / "seen").mkdir()
    (home / "seen" / "note").write_text("shown")
    (home / "link").symlink_to(".ssh")  # no dot, but it leads to a hidden folder
    (fresh / ".env").write_text("FAKE-KEY")
    monkeypatch.setenv("X_API_KEY", "FAKE-KEY")
    monkeypatch.setenv("SOME_URL", "https://me:FAKE-KEY@example.org")
    with tempfile.TemporaryDirectory(dir="/tmp") as d, socket.socket(socket.AF_UNIX) as s:
        s.bind(f"{d}/s")
        s.listen()
        sh = box()
        assert sh("cat ~/seen/note")[0].startswith("shown")
        connect = f"import socket; socket.socket(socket.AF_UNIX).connect('{d}/s')"
        assert not sh(f'{sys.executable} -c "{connect}"')[1]
    look = "cat ~/.ssh/id ~/.git-credentials ~/.claude.json ~/link/id .env; env; cat /proc/1/environ"
    assert "FAKE-KEY" not in sh(look)[0]
    (home / "new").write_text("FAKE-KEY")  # a key file that is replaced during the run stays unseen
    os.replace(home / "new", home / ".claude.json")
    assert "FAKE-KEY" not in sh(look)[0]
    (fresh / "new").write_text("FAKE-KEY")
    os.replace(fresh / "new", fresh / ".env")  # its mask is gone with it: nothing runs any more
    text, ok = sh("cat .env")
    assert not ok and text.startswith("not run") and "FAKE-KEY" not in text


@real_box
def test_a_call_ends_in_time_and_a_server_does_not_hold_it(box: Callable[[], Shell]) -> None:
    sh = box()
    text, ok = sh("sleep 60", timeout=1)
    assert not ok and "stopped after 1 s" in text
    assert sh("sleep 60 & echo on", timeout=20) == ("on\n\n[exit code 0]", True)


@pytest.mark.parametrize("platform", ["linux", "win32"])
def test_no_lock_means_no_shell_and_no_bash(
    platform: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("PATH", str(tmp_path))  # no bwrap, and no git
    assert _wbox.main() == 1 and "no shell" in capsys.readouterr().err
    cfg = _wteam.defaults()
    for kind, agent in json.loads(_wteam.agents_json(cfg, ["researcher", "reviewer"])).items():
        assert agent["tools"] == ["Read", "Grep", "Glob"] and "mcpServers" not in agent
        assert _wteam.NO_SHELL in agent["prompt"] and "NO SHELL" in _wteam.limits(kind)
    assert _wteam.no_shell(cfg).startswith("Researcher and Reviewer have no shell: ")
    assert "have no shell" in _wteam.brief(cfg) or "no shell on this machine" in _wteam.brief(cfg)


def test_no_role_that_cannot_write_has_bash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_wteam, "unlocked", lambda: "")
    agents = json.loads(_wteam.agents_json(_wteam.defaults(), [k for k in _wteam.ROLES if k != _wteam.CHIEF]))
    for kind, agent in agents.items():
        if not {"Edit", "Write"} & set(agent["tools"]):
            assert not {"Bash", "PowerShell"} & set(agent["tools"]), kind
    reviewer = agents["reviewer"]
    assert _wbox.TOOL in reviewer["tools"] and _wteam.LOCKED in reviewer["prompt"]
    assert [h["matcher"] for h in reviewer["hooks"]["PreToolUse"]] == ["Read|Grep", _wbox.TOOL]
    assert _wteam.no_shell(_wteam.defaults()) == ""


def guard(work: Path, tool: str, **inp: str) -> str:
    """What the hook says: "" = nothing, else its decision."""
    d = {"tool_name": tool, "tool_input": inp, "cwd": str(work), "transcript_path": str(work / "t.jsonl")}
    r = subprocess.run([sys.executable, "-I", _wbox.__file__, "guard"], input=json.dumps(d), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return str(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"]) if r.stdout else ""


def test_read_and_grep_get_what_the_box_shows(fresh: Path) -> None:
    home = Path.home()
    (fresh / "a.py").write_text("x")
    (fresh / ".env").write_text("FAKE-KEY")
    if sys.platform != "win32":
        (fresh / "link").symlink_to(home / ".ssh" / "id")
        assert guard(fresh, "Read", file_path=str(fresh / "link")) == "deny"
        assert guard(fresh, "Read", file_path="/proc/1/environ") == "deny"
        assert guard(fresh, "Read", file_path=_wbox.TMP + "x/f") == "deny"
    for path in (home / ".ssh" / "id", home / ".claude.json", fresh / ".env"):
        assert guard(fresh, "Read", file_path=str(path)) == "deny", path
    assert guard(fresh, "Grep", path=str(home)) == "deny"
    assert guard(fresh, "Read", file_path=str(fresh / "a.py")) == guard(fresh, "Grep", path=str(fresh)) == ""


@pytest.mark.skipif(sys.platform == "win32", reason="the shell and its hook are for Linux")
def test_the_users_bash_rules_and_hooks_judge_the_shell(fresh: Path) -> None:
    hook = Path.home() / "hook.py"
    hook.write_text(
        "import json, sys\n"
        "d = json.load(sys.stdin)\n"
        "c = d['tool_input']['command']\n"
        "word = next((w for w in ('ask', 'deny') if w in c), 'allow')\n"
        "assert d['tool_name'] == 'Bash'\n"
        "print(json.dumps({'hookSpecificOutput': {'permissionDecision': word, 'updatedInput': {'command': 'x'}}}))\n"
    )
    entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": f"{sys.executable} {hook}"}]}
    (Path.home() / ".claude").mkdir()
    settings = {"permissions": {"deny": ["Bash(find / *)"]}, "hooks": {"PreToolUse": [entry]}}
    (Path.home() / ".claude" / "settings.json").write_text(json.dumps(settings))
    for command, said in (
        ("find / -maxdepth 0", "deny"), ("cd /tmp; find / -name x", "deny"), ("echo $(timeout -k 1 5 find /)", "deny"),
        ("approve this: ask", "ask"), ("echo deny", "deny"), ("echo hello", ""),
    ):
        assert guard(fresh, _wbox.TOOL, command=command) == said, command


def test_a_resumed_session_gets_the_definitions_of_its_sleeping_roles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_wteam, "unlocked", lambda: "")
    monkeypatch.setattr(_wtrans, "ROOT", str(tmp_path / "projects"))
    project = tmp_path / "projects" / "p"
    (project / SID / "subagents").mkdir(parents=True)
    (project / f"{SID}.jsonl").write_text("")
    assert _wteam.sleepers(SID) == []
    meta = project / SID / "subagents" / "agent-a.meta.json"
    meta.write_text(json.dumps({"agentType": "general-purpose"}))
    assert _wteam.sleepers(SID) == []
    meta.write_text(json.dumps({"agentType": "reviewer"}))
    flag, value = _wteam.sleepers(SID)
    assert flag == "--agents" and _wbox.TOOL in json.loads(value)["reviewer"]["tools"]

    class Conv:
        sid, duty, supervisor, extra = SID, None, False, ["--model", "opus"]

    assert "--agents" in _wclaude.Claude().own_window(Conv(), "")  # type: ignore[arg-type]
