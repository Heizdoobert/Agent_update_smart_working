"""The chat of a chosen role: its conversation or the diff of its worktree, and the PROOF line."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from test_hub_changes import git
from test_hub_sizes import crowd, drawn, make

from agent_system.observe import _whub, _wintop, chat


@pytest.fixture(autouse=True)
def own_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A worktree of agent-top with one commit of its own."""
    main = tmp_path / "repo"
    main.mkdir()
    git(main, "init", "-q", "-b", "main")
    (main / "a.py").write_bytes(b"one\ntwo\n")
    git(main, "add", ".")
    git(main, "commit", "-qm", "first")
    d = main / ".claude" / "worktrees" / "agent-top-builder-1"
    git(main, "worktree", "add", "-q", "-b", d.name, str(d), "HEAD")
    (d / "a.py").write_bytes(b"one\n2\nthree\n")
    git(d, "commit", "-qam", "work")
    return d


def app(tmp_path: Path, tree: Path, monkeypatch: pytest.MonkeyPatch) -> _wintop.App:
    a = make(tmp_path, crowd())
    monkeypatch.setattr(a, "folder", lambda job: str(tree))
    talk = [chat.Item("user", "do it"), chat.Item("text", "done it")]
    talk[0].__dict__["at"] = time.mktime((2026, 1, 1, 9, 5, 0, 0, 0, -1))
    monkeypatch.setattr(a, "items", lambda job: talk)
    a.hub.role, a.hub.only = _whub.KINDS.index("builder"), True
    a.hub.repo.want = str(tree)
    a.hub.repo.read_changes(str(tree))
    return a


def test_the_committed_work_of_a_role_is_proven(tmp_path: Path, tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path, tree, monkeypatch)
    out = drawn(a, 60, 200)
    assert "▣ BUILDER CHAT & VERIFY" in out and "[1] Chat" in out and "[2] Diff" in out
    assert "PROOF: a.py (+2 -1) │ Tests: — │ Guardrails: Lint — · Types — · Dep —" in out
    assert "[09:05] you ➔ Builder:" in out and "➔ you:" not in out  # the reply has no known time
    assert "+three" in out and "only Builder, Esc shows all" in out
    y, x, _, _ = next(s for s in a.v.spots if s[3] == "face:1")
    a._click(y, x)
    out = drawn(a, 60, 200)
    assert a.hub.face == 1 and "GUARDRAILS AUDIT VERIFICATION" in out and "diff --git a/a.py b/a.py" in out
    assert all(f"{name:<12}—" in out for name in ("Lint", "Typecheck", "DepGraph", "Unit Tests"))


def test_keys_scroll_the_chat_and_go_through_the_conversations(tmp_path: Path, tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = app(tmp_path, tree, monkeypatch)
    drawn(a, 20, 100)
    a.feed(["PGUP"])
    assert a.v.scroll > 0
    a.feed(["END"])
    assert a.v.scroll == 0
    seen = {a.selected().id}
    a.feed(["DOWN"])
    drawn(a, 20, 100)
    seen.add(a.selected().id)
    assert len(seen) == 2 and {j.group for j in a.jobs()} == {a.selected().group}


@pytest.mark.parametrize("face", [0, 1])
@pytest.mark.parametrize(("h", "w"), [(14, 60), (20, 80), (24, 89), (30, 120), (60, 200)])
def test_every_size_draws(tmp_path: Path, tree: Path, monkeypatch: pytest.MonkeyPatch, h: int, w: int, face: int) -> None:
    a = app(tmp_path, tree, monkeypatch)
    a.hub.face = face
    out = drawn(a, h, w)  # `drawn` checks that nothing goes over the edge
    assert "CHAT" in out and "a.py (+2 -1)" in out


@pytest.mark.parametrize(("h", "w"), [(24, 80), (30, 125)])
def test_messages_and_diff_rows_come_first(tmp_path: Path, tree: Path, monkeypatch: pytest.MonkeyPatch, h: int, w: int) -> None:
    a = app(tmp_path, tree, monkeypatch)
    ready = _whub.Pull(str(tree), "o/r", 12, "work", "abc", "main", 3, 3, 0, "")
    a.hub.repo.pulls[str(tree)] = 0.0, ready
    out = drawn(a, h, w)
    assert "QA GATE" in out and "do it" in out and "done it" in out, out
    a.hub.face = 1
    out = drawn(a, h, w)
    assert "+three" in out or "-two" in out, out  # the changed lines, not only the head of the diff
