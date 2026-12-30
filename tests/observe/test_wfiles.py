""" "@" completion: the token, the names below a folder, their order, and what is put into the input."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path

import pytest

from agent_system.observe import _wfiles as wf

needs_git = pytest.mark.skipif(not shutil.which("git"), reason="no git")
posix = pytest.mark.skipif(sys.platform == "win32", reason="such names or links are not possible there")


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root, check=True, capture_output=True)


def make(root: Path, *names: str) -> None:
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x")


def wait(files: wf.Files, folder: Path, want: str) -> list[str]:
    end = time.monotonic() + 10
    while want not in (names := files.get(str(folder))) and time.monotonic() < end:
        time.sleep(0.01)
    assert want in names
    return list(names)


@pytest.fixture
def no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)


@pytest.mark.parametrize(
    ("marked", "want"),
    [
        ("@|", (0, 1, "")),
        ("see @src/a|", (4, 10, "src/a")),
        ("see @sr|c/a now", (4, 10, "sr")),
        ("a\n@b|", (2, 4, "b")),
        ("@a@b|", (0, 4, "a@b")),
        ("@a @b|", (3, 5, "b")),
        ('@"ghi chú/t|', (0, 11, "ghi chú/t")),
        ('@"ghi| chú" x', (0, 10, "ghi")),
        ('@"a b"|', (0, 6, "a b")),
        ('@"gh| please "now"', (0, 4, "gh")),
        ('@"|', (0, 2, "")),
        ("|@a", None),
        ("@a |", None),
        ("me@example.com|", None),
        ("a@b|", None),
        ("(@a|", None),
        ("|", None),
    ],
)
def test_token(marked: str, want: tuple[int, int, str] | None) -> None:
    pos = marked.index("|")
    assert wf.token(marked.replace("|", ""), pos) == want


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("src/a.py", "@src/a.py "),
        ("src/", "@src/ "),
        ("a b.txt", '@"a b.txt" '),
        ("chú", '@"chú" '),
        ("x)", '@"x)" '),
        ("thư mục/", '@"thư mục/" '),
    ],
)
def test_insert(path: str, text: str) -> None:
    assert wf.insert("see @sr now", (4, 7), path) == (f"see {text}now", 4 + len(text))
    assert wf.insert("@", (0, 1), path) == (text, len(text))
    new, pos = wf.insert("@", (0, 1), path)
    assert wf.token(new, pos - 1) == (0, pos - 1, path)  # what was put in is one token again


def test_match_order_and_limit() -> None:
    names = ["lib/xtop.py", "top/", "top/a.py", "src/top.py", "Top.md", "src/deep/top.py", "other"]
    assert wf.match(names, "top", 9) == ["Top.md", "top/", "src/top.py", "src/deep/top.py", "top/a.py", "lib/xtop.py"]
    assert wf.match(names, "top", 2) == ["Top.md", "top/"]
    assert wf.match(names, "src/t", 9) == ["src/top.py"]
    assert wf.match(names, "", 2) == ["other", "Top.md"]
    assert wf.match(names, "zz", 9) == []
    composed = "ghi chú.txt"
    assert wf.match([unicodedata.normalize("NFD", composed)], "CHÚ", 9) == [unicodedata.normalize("NFD", composed)]


def test_match_is_fast_on_a_huge_list() -> None:
    names = [f"packages/part{i % 500}/src/module_{i}.py" for i in range(50_000)]
    for typed in ("", "m", "module_49", "nothing"):
        began = time.perf_counter()
        wf.match(names, typed, 50)
        assert time.perf_counter() - began < 1  # far above the real time: only a blow-up fails here


@needs_git
def test_repo_lists_what_is_not_ignored(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    make(tmp_path, "src/a.py", "gone.txt", "new/ghi chú.txt", "build/out.o", ".hidden")
    (tmp_path / ".gitignore").write_text("build/\n")
    git(tmp_path, "add", "src", "gone.txt")
    (tmp_path / "gone.txt").unlink()
    assert wf.load(str(tmp_path)) == [".gitignore", ".hidden", "new/", "new/ghi chú.txt", "src/", "src/a.py"]
    assert wf.load(str(tmp_path / "src")) == ["a.py"]
    assert wf.load(str(tmp_path / "build")) == ["out.o"]  # git has nothing to say about an ignored folder


@needs_git
@posix
def test_repo_cannot_run_a_program(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")
    make(tmp_path, "a")
    git(tmp_path, "add", "a")
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch '{tmp_path}/ran'\n")
    hook.chmod(0o755)
    git(tmp_path, "config", "core.fsmonitor", str(hook))
    assert wf.load(str(tmp_path)) == ["a", "hook.sh"]
    assert not (tmp_path / "ran").exists()


def test_no_git_walks_and_skips(tmp_path: Path, no_git: None) -> None:
    make(tmp_path, "a b.txt", "thư mục/tệp.txt", ".git/x", "node_modules/x", "s/__pycache__/x", ".venv/x")
    assert wf.load(str(tmp_path)) == ["a b.txt", "s/", "thư mục/", "thư mục/tệp.txt"]


def test_not_a_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wf, "_git", lambda _folder: [])
    make(tmp_path, "d/f")
    assert wf.load(str(tmp_path)) == ["d/", "d/f"]
    assert wf.load(str(tmp_path / "missing")) == []


@posix
def test_links_are_listed_but_not_followed(tmp_path: Path, no_git: None) -> None:
    make(tmp_path, "d/f")
    (tmp_path / "d/loop").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "self").symlink_to("self")
    assert wf.load(str(tmp_path)) == ["d/", "d/f", "d/loop", "self"]


@posix
@pytest.mark.parametrize("repo", [False, pytest.param(True, marks=needs_git)])
def test_names_that_cannot_be_typed_are_left_out(tmp_path: Path, repo: bool) -> None:
    if repo:
        git(tmp_path, "init", "-q")
    nfd = unicodedata.normalize("NFD", "chú.txt")
    make(tmp_path, "ok", nfd, "a\x1b[2Jb", "a\nb", "a\tb", 'a"b', "a\u202eb", "a\u200bb", "bad\x07/inner")
    if sys.platform != "darwin":  # it refuses such a name
        with open(os.fsencode(tmp_path) + b"/\xff", "wb"):
            pass
    shown = unicodedata.normalize("NFC", nfd) if repo and sys.platform == "darwin" else nfd  # git composes names there
    assert wf.load(str(tmp_path)) == sorted(["ok", shown])


def test_caps(tmp_path: Path, no_git: None, monkeypatch: pytest.MonkeyPatch) -> None:
    make(tmp_path, *(f"d{i}/f" for i in range(20)))
    monkeypatch.setattr(wf, "CAP", 10)
    assert len(wf.load(str(tmp_path))) == 10
    monkeypatch.setattr(wf, "SECS", -1.0)
    assert wf.load(str(tmp_path)) == []


@posix
def test_a_hanging_git_is_killed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make(tmp_path, "f", "bin/git")
    (tmp_path / "bin/git").write_text("#!/bin/sh\nexec sleep 60\n")
    (tmp_path / "bin/git").chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: str(tmp_path / "bin/git"))
    monkeypatch.setattr(wf, "SECS", 0.3)
    began = time.monotonic()
    assert "f" in wf.load(str(tmp_path))
    assert time.monotonic() - began < 10


def test_files_loads_in_the_background_and_refreshes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    go, real, calls = threading.Event(), wf.load, []

    def slow(folder: str) -> list[str]:
        calls.append(folder)
        go.wait(10)
        return real(folder)

    monkeypatch.setattr(wf, "load", slow)
    make(tmp_path, "one")
    files = wf.Files()
    assert not files.get(str(tmp_path)) and not files.get(str(tmp_path))
    go.set()
    wait(files, tmp_path, "one")
    make(tmp_path, "two")
    assert "two" not in files.get(str(tmp_path)) and len(calls) == 1  # still fresh
    files._lists[str(tmp_path)].busy = False
    files._lists[str(tmp_path)].due = 0.0
    wait(files, tmp_path, "two")


def test_files_keeps_the_old_list_on_an_error_and_few_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make(tmp_path, "one")
    files = wf.Files()
    wait(files, tmp_path, "one")
    entry = files._lists[str(tmp_path)]

    def broken(_folder: str) -> list[str]:
        raise ValueError

    monkeypatch.setattr(wf, "load", broken)
    entry.load(str(tmp_path))
    assert "one" in entry.names and not entry.busy
    for i in range(wf.FOLDERS + 3):
        files.get(f"{tmp_path}/{i}")
    assert len(files._lists) == wf.FOLDERS


@pytest.mark.skipif(sys.platform == "win32" or not shutil.which("git"), reason="needs git and sh")
@pytest.mark.parametrize("newer", [True, False])
def test_a_program_named_by_the_repository_never_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newer: bool) -> None:
    repo, ran = tmp_path / "repo", tmp_path / "ran"
    (repo / "sub").mkdir(parents=True)
    (repo / "sub/.gitignore").write_text("*.log\n")
    (repo / "top.txt").write_text("x")
    evil = tmp_path / "evil.sh"
    evil.write_text(f"#!/bin/sh\necho run >> {ran}\nexit 1\n")
    evil.chmod(0o755)

    def git(*args: str) -> str:
        argv = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args]
        return subprocess.run(argv, cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "x")
    blob = git("rev-parse", "HEAD:sub/.gitignore")
    git("config", "core.repositoryformatversion", "1")
    for key, value in (
        ("extensions.partialClone", "origin"), ("remote.origin.promisor", "true"), ("remote.origin.url", "ssh://h/x"),
        ("core.sshCommand", str(evil)), ("ssh.variant", "simple"), ("core.fsmonitor", str(evil)),
    ):  # fmt: skip
        git("config", key, value)
    git("-c", "core.fsmonitor=false", "update-index", "--skip-worktree", "sub/.gitignore")
    ran.unlink(missing_ok=True)
    (repo / "sub/.gitignore").unlink()
    (repo / "sub/new.txt").write_text("z")
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    if not newer:  # a git that does not know the variable
        real = subprocess.Popen
        monkeypatch.setattr(
            subprocess, "Popen", lambda *a, **k: real(*a, **{**k, "env": {x: y for x, y in k["env"].items() if x != "GIT_NO_LAZY_FETCH"}})
        )
    assert "top.txt" in wf.load(str(repo))
    assert not ran.exists()


def test_tab_on_a_folder_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make(tmp_path, "alpha/x", "beta1/x", "beta2/x", ".hid/x", "bfile")
    cwd = str(tmp_path)
    assert wf.dirs(cwd, "al") == ("alpha/", "", [])
    assert wf.dirs(cwd, "b") == ("beta", "", ["beta1/", "beta2/"])
    assert wf.dirs(cwd, "")[2] == ["alpha/", "beta1/", "beta2/"] and wf.dirs(cwd, ".")[0] == ".hid/"
    assert wf.dirs(cwd, "no/such") == ("no/such", "no/", []) and wf.dirs(cwd, "a\0/b")[2] == []
    monkeypatch.setenv("HOME", cwd)
    monkeypatch.setenv("USERPROFILE", cwd)
    assert wf.dirs("/", "~")[0] == "~/" and wf.dirs("/", "~/al")[0] == "~/alpha/"
    monkeypatch.setattr(wf, "DIR_SCAN", 0)
    assert wf.dirs(cwd, "al") == ("al", "", [])
