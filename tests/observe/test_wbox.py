"""The locked shell of Researcher and Reviewer: what its box lets through, what the hook denies, and no Bash without it."""

from __future__ import annotations

import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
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


def judge(work: Path, tool: str, **inp: str) -> str:
    """As `guard`, for Read and Grep, in this process: a test can then put TMP where its own files are not."""
    return _wbox._judge_read({"tool_name": tool, "tool_input": inp, "cwd": str(work)}, str(work))[0]


@pytest.fixture
def temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A temp folder of a box; inside a box tmp_path itself lies in the real one."""
    monkeypatch.setattr(_wbox, "TMP", str(tmp_path / "box-"))
    (tmp_path / "box-1").mkdir()
    return tmp_path / "box-1"


def test_read_and_grep_get_what_the_box_shows(fresh: Path, temp: Path) -> None:
    home = Path.home()
    (fresh / "a.py").write_text("x")
    (fresh / ".env").write_text("FAKE-KEY")
    if sys.platform != "win32":
        (fresh / "link").symlink_to(home / ".ssh" / "id")
        assert judge(fresh, "Read", file_path=str(fresh / "link")) == "deny"
        assert judge(fresh, "Read", file_path="/proc/1/environ") == "deny"
        assert judge(fresh, "Read", file_path=str(temp / "f")) == "deny"
    for path in (home / ".ssh" / "id", home / ".claude.json", fresh / ".env"):
        assert judge(fresh, "Read", file_path=str(path)) == "deny", path
    assert judge(fresh, "Grep", path=str(home)) == "deny"
    assert judge(fresh, "Read", file_path=str(fresh / "a.py")) == judge(fresh, "Grep", path=str(fresh)) == ""


@pytest.mark.usefixtures("temp")
def test_grep_path_is_judged_as_the_tool_reads_it(fresh: Path) -> None:
    for path in ("~", "~/.ssh", " ~/.ssh/id\n", f"  {Path.home() / '.ssh'} "):
        assert judge(fresh, "Grep", path=path) == "deny", path


@pytest.mark.usefixtures("temp")
def test_snap_is_not_shown(fresh: Path) -> None:
    logins = Path.home() / "snap" / "firefox" / "logins.json"
    logins.parent.mkdir(parents=True)
    logins.write_text("FAKE-KEY")
    assert judge(fresh, "Read", file_path=str(logins)) == "deny"


@pytest.mark.usefixtures("temp")
def test_a_worktree_hides_the_files_of_the_main_checkout(fresh: Path) -> None:
    git("init", "-q", ".")
    git("commit", "-q", "--allow-empty", "-m", "one")
    for name in (".env", ".mcp.json"):
        (fresh / name).write_text("FAKE-KEY")
    tree = fresh / "tree"
    git("worktree", "add", "-q", str(tree))
    for name in (".env", ".mcp.json"):
        assert judge(tree, "Read", file_path=str(fresh / name)) == "deny", name
    git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(fresh), "sub")
    for name in (".env", ".mcp.json"):
        assert judge(fresh / "sub", "Read", file_path=str(fresh / name)) == "deny", name


@pytest.mark.skipif(sys.platform == "win32", reason="mounts of Linux")
def test_a_second_path_of_a_hidden_file_is_hidden_too(fresh: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disk, second = tmp_path / "disk", tmp_path / "sec ond"  # as if `second` were a bind mount of disk/real
    (disk / "real").mkdir(parents=True)
    second.mkdir()
    (disk / "real" / ".env").write_text("FAKE-KEY")
    os.link(disk / "real" / ".env", second / ".env")
    mounts = tmp_path / "mountinfo"
    point = str(second).replace(" ", "\\040")
    mounts.write_text(f"1 0 9:9 / {disk} rw - ext4 d rw\n2 1 9:9 /real {point} rw - ext4 d rw\n")
    monkeypatch.setattr(_wbox, "MOUNTS", str(mounts))
    assert set(_wbox._secrets(str(disk / "real"))) == {str(disk / "real" / ".env"), str(second / ".env")}


@pytest.mark.skipif(sys.platform == "win32", reason="makes links")
def test_no_other_spelling_reads_in_the_temp_folder(fresh: Path, temp: Path) -> None:
    (fresh / "a.py").write_text("x")
    (temp / "l").symlink_to(fresh / "a.py")
    (fresh / "via").symlink_to(temp)
    for path in (f"/{temp}/l", str(fresh / "via" / "l"), f"/proc/self/root{temp}/l", f"//proc/self/root{fresh}/a.py"):
        assert judge(fresh, "Read", file_path=path) == "deny", path


@pytest.mark.usefixtures("temp")
def test_the_guard_reads_utf8_under_another_code_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                      capsys: pytest.CaptureFixture[str]) -> None:
    home = tmp_path / "D\u0169ng"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id").write_text("FAKE-KEY")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    d = {"tool_name": "Read", "tool_input": {"file_path": str(home / ".ssh" / "id")}, "cwd": str(tmp_path / "work")}
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(d, ensure_ascii=False).encode()), encoding="cp1252"))
    assert _wbox.main("guard") == 0 and '"deny"' in capsys.readouterr().out


@pytest.mark.usefixtures("temp")
@pytest.mark.parametrize("variable", ["", "CLAUDE_CONFIG_DIR"])
def test_of_a_job_folder_only_tmp_is_shown(variable: str, fresh: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    base = tmp_path / "config" if variable else Path.home() / ".claude"
    job = base / "jobs" / "j"
    (job / "tmp").mkdir(parents=True)
    for name in ("state.json", "tmp/f"):
        (job / name).write_text("FAKE-KEY")
    if variable:
        monkeypatch.setenv(variable, str(base))
    assert judge(fresh, "Read", file_path=str(job / "state.json")) == "deny"
    assert judge(fresh, "Read", file_path=str(job / "tmp" / "f")) == ""


@pytest.mark.usefixtures("temp")
def test_grep_leaves_out_env_and_mcp_json(fresh: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def hook_says(**inp: str) -> dict[str, Any]:
        d = {"tool_name": "Grep", "tool_input": inp, "cwd": str(fresh)}
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps(d).encode())))
        assert _wbox.main("guard") == 0
        return json.loads(capsys.readouterr().out)["hookSpecificOutput"]

    said = hook_says(pattern="KEY", glob="*.py", output_mode="content")
    assert said == {"hookEventName": "PreToolUse",  # no decision: what claude would ask or refuse stays so
                    "updatedInput": {"pattern": "KEY", "glob": "*.py !.env !.mcp.json", "output_mode": "content"}}
    assert hook_says(pattern="KEY")["updatedInput"]["glob"] == "!.env !.mcp.json"
    (fresh / "sub").mkdir()
    (fresh / "sub" / ".env").write_text("FAKE-KEY")  # rg searches a file that it is given, whatever the globs say
    assert hook_says(pattern="KEY", path="sub/.env")["permissionDecision"] == "deny"


@pytest.mark.skipif(sys.platform == "win32", reason="the shell and its hook are for Linux")
def test_a_hook_with_if_runs_only_when_its_rule_matches(fresh: Path) -> None:
    hook = {"type": "command", "command": "exit 2", "if": "Bash(rm *)"}
    (Path.home() / ".claude").mkdir()
    settings = {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}}
    (Path.home() / ".claude" / "settings.json").write_text(json.dumps(settings))
    assert guard(fresh, _wbox.TOOL, command="git log") == ""
    assert guard(fresh, _wbox.TOOL, command="cd x && rm -r y") == "deny"
    assert guard(fresh, _wbox.TOOL, command="echo $(date)") == "deny"  # claude runs it where the rule cannot tell


@pytest.mark.skipif(sys.platform == "win32", reason="the shell is for Linux")
def test_a_flood_of_output_and_a_cancelled_call_are_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_wbox, "FLOOD", 100_000)
    text, ok = _wbox._run({"command": "yes", "timeout": 30}, threading.Event())
    assert not ok and "bytes of output" in text and len(text) < 2 * _wbox.MOST
    stop = threading.Event()
    stop.set()
    assert "cancelled" in _wbox._run({"command": "sleep 30"}, stop)[0]


def test_secret_variables_are_removed_and_git_pairs_stay_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pairs = [("user.name", "t"), ("http.extraheader", "Authorization: basic FAKE-KEY"),
             ("url.https://me:FAKE-KEY@example.org/.insteadof", "x:"), ("core.pager", "cat")]
    monkeypatch.setenv("GIT_CONFIG_COUNT", str(len(pairs)))
    for i, (k, v) in enumerate(pairs):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{i}", k)
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{i}", v)
    monkeypatch.setenv("MYSQL_PWD", "FAKE-KEY")
    monkeypatch.setenv("SITE_COOKIE", "FAKE-KEY")
    env = _wbox._env(str(tmp_path))
    assert not any("FAKE-KEY" in k + v for k, v in env.items())
    got = [(env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"]) for i in range(int(env["GIT_CONFIG_COUNT"]))]
    assert got == [("user.name", "t"), ("core.pager", "cat"), ("commit.gpgsign", "false")]
    assert sum(k.startswith("GIT_CONFIG_") and k[-1].isdigit() for k in env) == 2 * len(got)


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
