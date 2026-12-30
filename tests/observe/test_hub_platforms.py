"""PLATFORMS of the hub: Enter opens the CLI itself in the pane, and what is not possible says why."""

from __future__ import annotations

import io
import json
import os
import sys
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _whub, _wintop, _wtrans, chat, top
from agent_system.observe._winlive import Driver, Live

linux = pytest.mark.skipif(sys.platform == "win32", reason="no pty on Windows")
CLI = (
    "import os, sys\nprint(os.path.basename(sys.argv[0]).upper(), 'SCREEN', *sys.argv[1:], os.environ['AGENT_EVENTS_DIR'], flush=True)\n"
    "line = input()\nif line == 'fail': print('Error: 401 Unauthorized\\ntoken sk-ant-api03-' + 'a' * 40 + '\\nplease log in'); sys.exit(1)\n"
    "print('bye')\n"
)
NAMES = ("claude", "ollama", "codex", "opencode", "agy", "cursor-agent", "gh")


class Fake(Driver):
    def __init__(self, name: str, why: str | None = None) -> None:
        super().__init__(name)
        self.why = why

    def interactive(self, sid: str) -> list[str]:
        return [self.name, *(["--resume", sid] if sid else [])]


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _wintop.App:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    monkeypatch.setattr(_wtrans, "SESSIONS", str(tmp_path / "sessions"))
    monkeypatch.setattr(_wtrans, "JOBS", str(tmp_path / "jobs"))
    monkeypatch.setattr(_wtrans, "ROOT", str(tmp_path / "projects"))
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    for name in NAMES:
        (tmp_path / name).write_text(f"#!{sys.executable}\n{CLI}")
        (tmp_path / name).chmod(0o755)
    m = _wintop.Model([], {}, "")
    m.backends = {n: Fake(n) for n in ("claude", "codex", "opencode")}
    a = _wintop.App(m, str(tmp_path))
    for p in a.hub.scan.rows:
        p.ok, p.about = True, "1.2.3"
    return a


def mark(a: _wintop.App, name: str) -> None:
    a.enter("")
    a.hub.area, a.hub.platform = "platforms", NAMES.index(name)


def screen(a: _wintop.App) -> str:
    a.pump()
    return top.plain(a.draw(45, 160), 45, 160)


def until(done: Callable[[], Any], secs: float = 10) -> None:
    end = time.monotonic() + secs
    while not done():
        assert time.monotonic() < end, "timeout"
        time.sleep(0.02)


def opened(a: _wintop.App, name: str) -> None:
    mark(a, name)
    a.feed(["\r"])
    assert a.open, a.v.msg
    a.start_pane(45, 160)
    until(lambda: f"{name.upper()} SCREEN" in screen(a))


@pytest.mark.parametrize("name", ["claude", "codex", "opencode", "agy", "cursor-agent"])
def test_a_platform_opens_at_once_in_the_folder_of_the_hub(app: _wintop.App, tmp_path: Path, name: str) -> None:
    mark(app, name)
    app.feed(["\r"])
    assert app.open == ([name], str(tmp_path), {**chat.private_env(), "AGENT_TOP_EGG": "1"})
    assert app.open[2]["AGENT_EVENTS_DIR"] == os.devnull
    app.feed(["\r"])  # nothing starts twice
    assert len(app.m.roots) == 1 and "just being opened" in app.v.msg


@linux
@pytest.mark.parametrize("name", ["claude", "codex", "opencode", "agy"])
def test_there_and_back_and_there_again(app: _wintop.App, name: str) -> None:
    app.hub.only = app.v.only_run = True  # its row must not be hidden
    opened(app, name)
    pane = app.pane
    assert app.focus and "Ctrl+] back to agent-top" in screen(app)
    app.feed(["\x1d"])
    assert not app.focus and not app.v.chat and app.v.sel == app.pane_job and " Flow " in screen(app)
    mark(app, name)
    app.feed(["\r"])  # the same platform again
    assert app.focus and app.pane is pane and not app.open
    app.feed(["\x1d", "\r"])
    app.feed(["\r"])  # its row in the list
    assert app.v.chat and app.v.target == app.pane_job and not app.focus and app.pane is pane and not app.open
    app.feed([*"/open", "\r"])
    assert app.focus and app.pane is pane
    app.feed(["\x1d"])
    other = "codex" if name != "codex" else "claude"
    mark(app, other)
    app.feed(["\r"])
    assert not app.open and not app.focus and app.v.msg == f"{name} is still open: end it first. /open on its row goes back to it"
    app.feed([*"/stop", "\r"])
    mark(app, other)
    app.feed(["\r"])
    assert not app.open and "still closing" in app.v.msg
    until(lambda: screen(app) and app.pane is None)
    opened(app, other)
    app.close()


@linux
def test_an_unused_conversation_is_taken_again(app: _wintop.App) -> None:
    for _ in range(3):
        opened(app, "codex")
        app.feed([*"x\r"])
        until(lambda: screen(app) and app.pane is None)
    assert len(app.m.roots) == 1
    app.m.roots[0].add(chat.Item("user", "hello"))
    opened(app, "codex")
    assert len(app.m.roots) == 2
    app.close()


@linux
@pytest.mark.parametrize("name", ["codex", "agy"])
def test_the_last_words_of_a_cli_that_failed_are_kept(app: _wintop.App, name: str) -> None:
    opened(app, name)
    app.feed([*"fail\r"])
    until(lambda: screen(app) and app.pane is None)
    assert app.v.msg == f"{name} ended with an error: please log in"
    app.feed(["\x1b"])
    out = screen(app)
    assert "Error: 401 Unauthorized" in out and "please log in" in out and "a" * 40 not in out
    assert app.m.roots[0].state == "failed"


@linux
def test_a_cli_that_ends_by_itself_says_so(app: _wintop.App) -> None:
    opened(app, "agy")
    app.feed([*"x\r"])
    until(lambda: screen(app) and app.pane is None)
    assert app.v.msg == "agy in the pane has ended" and "bye" in [i.text for i in app.m.roots[0].items]


def test_ollama_opens_a_model_or_says_what_is_missing(app: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    scan, answer = app.hub.scan, {"models": [{"name": "nomic-embed-text:latest"}, {"name": "-x"}, {"name": "qwen3:" + "8" * 60}]}
    monkeypatch.setattr(_whub.shutil, "which", lambda name: name)

    class Server:
        def open(self, url: str, timeout: float) -> io.BytesIO:
            if not answer:
                raise ConnectionRefusedError
            return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr(urllib.request, "build_opener", lambda *_: Server())
    mark(app, "ollama")
    scan._ollama()
    app.feed(["\r"])
    assert app.open and app.open[0] == ["ollama", "run", "qwen3:" + "8" * 60]  # its whole name: another one would be downloaded
    app.open = None
    app.enter("")
    mark(app, "ollama")
    for answer, said in (({"models": []}, "ollama pull NAME"), ({}, "its server is off. In a terminal: ollama serve")):  # noqa: B007
        scan._ollama()
        app.feed(["\r"])
        assert not app.open and said in app.v.msg and said[-12:] in screen(app)


@pytest.mark.parametrize(
    ("name", "ok", "about", "said"),
    [
        ("cursor-agent", False, "not installed", "not installed. Install its command `cursor-agent`, then /platforms looks again"),
        ("agy", None, "checking", "still being checked"),
        ("gh", True, "gh 2.1.0", "It has no screen to open"),
    ],
)
def test_what_cannot_be_opened_says_why(app: _wintop.App, name: str, ok: bool | None, about: str, said: str) -> None:
    p = app.hub.scan.rows[NAMES.index(name)]
    p.ok, p.about = ok, about
    mark(app, name)
    assert "[Enter] Open" not in screen(app)
    app.feed(["\r"])
    assert not app.open and said in app.v.msg


def test_a_cli_that_does_not_run_says_why(app: _wintop.App) -> None:
    be = app.m.backends["codex"]
    mark(app, "codex")
    for why, said in (("checking", "still being checked"), ("not on PATH", "Install its command `codex`"), ("exit code 3", "exit code 3")):
        be.why = why
        app.feed(["\r"])
        assert not app.open and said in app.v.msg


def test_a_new_conversation_by_message_needs_no_other_keys(app: _wintop.App) -> None:
    mark(app, "agy")
    assert "in the text box" not in screen(app)
    mark(app, "codex")
    assert "@codex in the" in screen(app)
    app.feed(["\x1b"])
    app.v.sel = "conv:9"
    app.m.backends["opencode"].why = "not on PATH"
    app.feed([*"@"])
    assert [n for n, _ in app.completion() if "new" in n] == ["@claude: new conversation", "@codex: new conversation"]
    app.feed([*"cod"])
    assert app.completion()[0] == ("@codex: new conversation", "the next message starts it")
    app.feed(["RIGHT"])
    assert app.short_target() == "new codex conversation" and app.v.sel is None and not app.v.buf


def test_open_is_never_silent(app: _wintop.App) -> None:
    app.v.target = "codex"  # nothing is there: the platform of the text box
    app.feed([*"/open", "\r"])
    assert app.open and app.open[0] == ["codex"]
    app.open, app.v.msg, app.v.sel = None, "", None
    app.v.target = "main:gone"
    app.m.roots.clear()
    app.feed([*"/open", "\r"])
    assert not app.open and "nothing is selected" in app.v.msg


def test_a_session_that_waits_without_a_row_says_why(app: _wintop.App, monkeypatch: pytest.MonkeyPatch) -> None:
    job = _wintop.Job("main:x", "running", "x")
    monkeypatch.setattr(app, "jobs", lambda: [job])
    app.v.sel = app.v.target = job.id
    app.feed([*"/open", "\r"])
    assert not app.open and "no longer listed" in app.v.msg


def test_a_message_never_goes_to_a_cli_without_a_driver(app: _wintop.App, tmp_path: Path) -> None:
    mark(app, "agy")
    app.feed(["\r"])
    app.open = None
    app.hub.area = "input"
    app.feed([*"hello", "\r"])
    conv = app.m.roots[0]
    assert isinstance(conv, Live) and not conv.proc and not conv.items and app.v.buf == "hello" and "takes no messages here" in app.v.msg


@pytest.mark.parametrize("right", [["RIGHT"], [*"\x1b[C"]])
def test_the_picker_takes_the_chosen_platform(app: _wintop.App, right: list[str]) -> None:
    """An arrow key may also come as the terminal wrote it, right after a CLI had the keys."""
    app.feed([*"/start", "\r"])
    app.feed(right)
    app.feed(["\r"])
    assert app.short_target() == "new codex conversation"


@linux
def test_a_platform_takes_the_place_of_an_attached_session(app: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = "0f8b6c1e-1111-4222-8333-944455556666"
    monkeypatch.setenv("AGENT_EVENTS_DIR", "unused")  # the CLI above prints it
    monkeypatch.setattr(app, "_look_running", lambda job_id: ("", "0f8b6c1e", str(tmp_path)))
    codex = Live(1, app.m.backends["codex"], str(tmp_path), [], app.m.conv_event)  # type: ignore[arg-type]
    app.m.roots.append(codex)
    assert app.attach(f"main:{sid}")
    app.start_pane(45, 160)
    until(lambda: "CLAUDE SCREEN attach 0f8b6c1e" in screen(app))
    app.hub.tab = 1
    app.feed(["\x1d"])
    assert app.hub.tab == 0 and app.v.sel == f"main:{sid}"
    mark(app, "opencode")
    app.feed(["\r"])
    assert "end it first" not in app.v.msg
    until(lambda: app.pump() and bool(app.open))
    assert app.open and app.open[0] == ["opencode"] and not app.attached
    assert not codex.items and codex.state == "new"  # nothing of the attached one is put into another conversation
    app.start_pane(45, 160)
    until(lambda: "OPENCODE SCREEN" in screen(app))
    app.close()


@linux
@pytest.mark.parametrize(("runs", "said"), [("0f8b6c1e", "keeps running"), ("", "has ended")])
def test_an_attached_session_that_is_left_from_inside_goes_back_to_the_list(
    app: _wintop.App, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runs: str, said: str
) -> None:
    row = "main:0f8b6c1e-1111-4222-8333-944455556666"
    monkeypatch.setenv("AGENT_EVENTS_DIR", "unused")  # the CLI above prints it
    monkeypatch.setattr(app, "_look_running", lambda job_id: ("", "0f8b6c1e", str(tmp_path)))
    assert app.attach(row)
    app.start_pane(45, 160)
    until(lambda: "CLAUDE SCREEN" in screen(app))
    monkeypatch.setattr(app, "_look_running", lambda job_id: ("", runs, str(tmp_path)))
    app.feed(["\r"])
    until(lambda: app.pump() and app.pane is None)
    assert said in app.v.msg and app.hub.tab == 0 and app.v.sel == row and not app.focus and not app.m.roots


def test_no_gpu_memory_for_an_ollama_that_is_not_installed(app: _wintop.App) -> None:  # noqa: F811
    scan = app.hub.scan
    scan.vram, scan.ollama.about = (1024, 8192), "not installed"
    assert _whub._count(app.hub, scan.ollama) == "—"
    scan.ollama.about = "its server is off"
    assert _whub._count(app.hub, scan.ollama) == "1.0/8GB"


def test_a_late_scan_does_not_bring_back_the_old_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    scan = _whub.Scan("/old")

    def call(argv: list[str], cwd: str | None = None, secs: float = 20) -> tuple[int, str]:
        scan.cwd = "/new"  # chosen while git was at work
        return 0, "worktree /old\n" if "worktree" in argv else "/old\nmain\n"

    monkeypatch.setattr(_whub, "_call", call)
    scan._git()
    assert (scan.repo, scan.branch, scan.trees) == ("", "", None)


def test_tab_completes_the_folder_of_cd_and_of_the_form(app: _wintop.App, tmp_path: Path) -> None:
    # Windows takes no control character in a name: a zero width space is as unseen there, and `chat.clean` drops both
    one = "one" + ("\u200b" if sys.platform == "win32" else "\x07")
    for name in (f"sub/{one}", "sub/two"):
        (tmp_path / name).mkdir(parents=True)
    app.feed([*"/cd su", "\t"])
    assert app.v.buf == "/cd sub/"
    app.feed(["\t"])
    assert [n for n, _ in app.completion()] == ["one/", "two/"] and "> one/" in screen(app)
    app.feed(["DOWN", "\t"])
    assert app.v.buf == "/cd sub/two/" and not app.completion()
    app.feed(["\x15", *"/start", "\r"])
    assert app.picker
    app.picker.field, app.picker.folder = 2, "sub/"
    app.feed(["\t"])
    assert "> one/" in screen(app)
    app.feed(["\r"])
    assert app.picker.folder == f"sub/{one}/"
