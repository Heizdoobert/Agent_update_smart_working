"""A message for a background session of claude, typed into its prompt on a hidden screen. The claude here is a small stand-in."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import pytest

if sys.platform == "win32":
    pytest.skip("no pty on Windows", allow_module_level=True)

from agent_system.observe import _wpane, _wpost, _wtrans, chat

SID, JOB = "0f8b6c1e-1111-4222-8333-944455556666", "0f8b6c1e"
RULE = "─" * 40
# draws the prompt of claude, or a dialog, and writes down each text that Enter sent, or that Enter came to the dialog
CLAUDE = r"""
import os, re, sys, tty
kind, out = sys.argv[1:3]
tty.setraw(0)
box = "a draft" if kind == "draft" else ""
def draw():
    dim = "\x1b[2mtry this\x1b[0m" if not box else box.replace("\n", "\r\n  ")
    cursor = "\x1b[?25h" + "\x1b[A\r" if kind != "dialog" else "\x1b[?25l"
    body = f"{RULE}\r\n❯\xa0{dim}\r\n{RULE}" if kind != "dialog" else f"{RULE}\r\n  Allow this?\r\n❯ 1. Yes"
    os.write(1, ("\x1b[?2004h\x1b[2J\x1b[H❯ an old message\r\n" + body + cursor).encode())
RULE = "─" * 40
draw()
while data := os.read(0, 65536).decode():
    if m := re.search(r"\x1b\[200~(.*)\x1b\[201~", data, re.S):
        box += "" if kind == "deaf" else m[1]
    if data.endswith("\r"):
        open(out, "a").write(("DIALOG" if kind == "dialog" else box) + "|")
        box = ""
    draw()
"""


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """(kind of screen, what the registry says) -> a message on its way, the argv that was started, and the file of the stand-in."""
    seen: list[list[str]] = []
    status = {"now": "idle"}

    def make(kind: str, says: str = "idle", text: str = "go on") -> tuple[_wpost.Post, list[list[str]], Path, dict[str, str]]:
        def resolve(argv: list[str]) -> list[str]:
            seen.append(argv)
            return [sys.executable, "-c", CLAUDE, kind, str(tmp_path / "got")]

        status["now"] = says
        monkeypatch.setattr(chat, "resolve", resolve)
        monkeypatch.setattr(_wtrans, "running", lambda sid: (JOB, "") if status["now"] != "stopped" else None)
        monkeypatch.setattr(_wtrans, "ended_job", lambda sid: (JOB, ""))
        monkeypatch.setattr(_wtrans, "alive", lambda: {SID: {"status": status["now"]}})
        monkeypatch.setattr(_wpost, "TEXT_SECS", 0.4)
        # a dialog is only left when this runs out; every other screen needs room for a slow start of the stand-in
        monkeypatch.setattr(_wpost, "OPEN_SECS", 1.5 if kind == "dialog" else 20)
        monkeypatch.setattr(_wpost, "STEP_SECS", 1.0)
        return _wpost.Post(f"main:{SID}", SID, JOB, str(tmp_path), text), seen, tmp_path / "got", status

    return make


def finish(post: _wpost.Post, secs: float = 30) -> str | None:
    end, why = time.monotonic() + secs, None
    while why is None and time.monotonic() < end:
        why = post.pump()
        time.sleep(0.01)
    return why


@pytest.mark.parametrize("text", ["go on", "two\nlines", "xin chào @README.md", "???", "ends with \\"])
def test_a_message_is_typed_and_sent_once(claude: Any, text: str) -> None:
    post, argv, got, _ = claude("prompt", "shell", text)
    assert finish(post) == "" and got.read_text() == f"{text} |"
    assert argv == [["claude", "attach", JOB]] and post.pane and post.pane.ended()


def test_a_running_turn_is_waited_for_without_a_screen(claude: Any) -> None:
    for says in ("busy", "waiting"):
        post, argv, got, status = claude("prompt", says)
        assert finish(post, 0.8) is None and not argv and not post.pane
    status["now"] = "idle"
    assert finish(post) == "" and got.read_text() == "go on |"


@pytest.mark.parametrize(("kind", "why"), [("dialog", "something else"), ("draft", "another text"), ("deaf", "something came between")])
def test_enter_goes_only_to_a_prompt_that_shows_the_text(claude: Any, kind: str, why: str) -> None:
    """Whatever the registry says."""
    post, _, got, _ = claude(kind)
    assert why in (finish(post) or "") and not got.exists() and not post.entered


def test_a_turn_that_begins_after_the_paste_gets_no_enter(claude: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    post, _, got, status = claude("prompt")
    keys = _wpane.Pane.keys

    def then_busy(pane: _wpane.Pane, text: str) -> str | None:
        status["now"] = "waiting"
        return keys(pane, text)

    monkeypatch.setattr(_wpane.Pane, "keys", then_busy)
    assert "something came between" in (finish(post) or "") and not got.exists()


def test_a_session_of_another_job_gets_nothing(claude: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    post, argv, _, _ = claude("prompt")
    monkeypatch.setattr(_wtrans, "running", lambda sid: ("ffffffff", ""))
    assert finish(post) == "it is no longer there" and not argv


def test_the_prompt_is_told_from_everything_else() -> None:
    def shown(body: str, modes: str = "\x1b[?2004h") -> str | None:
        s = _wpane.Screen(8, 40)
        s.feed((modes + body).encode())
        return _wpost.prompt(s)

    up = "\x1b[A\x1b[3G"
    assert shown(f"{RULE}\r\n❯\xa0\r\n{RULE}{up}") == ""
    assert shown(f"{RULE}\r\n❯\xa0\x1b[2mtry it\x1b[0m\r\n{RULE}{up}") == ""  # a suggestion
    assert shown(f"{RULE}\r\n❯\xa0a\r\n  b\r\n{RULE}{up}") is not None
    assert shown(f"{RULE}\r\n❯\xa0\r\n{RULE}{up}\x1b[?25l") is None  # a dialog hides the cursor
    assert shown(f"{RULE}\r\n❯\xa0\r\n{RULE}{up}", "") is None  # a paste would come as keys
    assert shown(f"{RULE}\r\n!\xa0\r\n{RULE}{up}") is None and shown("❯\xa0") is None and shown("") is None
