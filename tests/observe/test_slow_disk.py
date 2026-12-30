"""agent-top goes on drawing and answering while a disk that it watches is slow. The slowness is a double: nothing depends on
the speed of the machine."""

from __future__ import annotations

import builtins
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import _wintop, _wpool, forwarder, top

SLOW = 2.0  # seconds for every look at the watched folder


def line(n: int) -> str:
    step = {"event": "exec", "task_id": f"t{n:05}", "ts": f"2026-01-01T{n // 3600:02}:{n // 60 % 60:02}:{n % 60:02}Z"}
    return json.dumps(step) + "\n"


def put(log: Path, numbers: range, mode: str = "a") -> None:
    with open(log, mode, encoding="utf-8") as f:
        f.write("".join(map(line, numbers)))


def seen(m: top.Model) -> list[str]:
    return [e.key for e in m.stream]


def until(m: top.Model, what: Any, secs: float = 20) -> None:
    end = time.monotonic() + secs
    while not what():
        assert time.monotonic() < end, "never came"
        m.poll(2)
        time.sleep(0.02)


def slow_down(monkeypatch: pytest.MonkeyPatch, watched: Path) -> None:
    def wrap(where: Any, name: str) -> None:
        real = getattr(where, name)

        def late(path: Any = ".", *a: Any, **k: Any) -> Any:
            if isinstance(path, (str, os.PathLike)) and os.fspath(path).startswith(str(watched)):
                time.sleep(SLOW)
            return real(path, *a, **k)

        monkeypatch.setattr(where, name, late)

    for name in ("open", "stat", "lstat", "access", "scandir", "listdir"):
        wrap(os, name)
    for name in ("realpath", "exists", "isdir", "isfile"):
        wrap(os.path, name)
    wrap(builtins, "open")


def test_keys_and_screen_do_not_wait_for_a_slow_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))
    project, log = tmp_path / "disk" / "project", tmp_path / "disk" / "flow_engine.log"
    project.mkdir(parents=True)
    put(log, range(3))
    m = _wintop.Model([], {"flow": str(log)}, "")
    app = _wintop.App(m, str(project), {})
    getattr(m, "read_aside", lambda: None)()
    until(m, lambda: "flow:flow:task:t00002" in seen(m))
    app.pump()
    app.draw(40, 160)  # the first look at a folder may wait for the disk
    slow_down(monkeypatch, tmp_path / "disk")
    add = f"open({str(log)!r}, 'a').write({line(3)!r})"  # the writer is another program
    subprocess.run([sys.executable, "-c", add], check=True)
    worst, frames, end = 0.0, 0, time.monotonic() + 30
    while "flow:flow:task:t00003" not in seen(m) or frames < 20:
        assert time.monotonic() < end
        began = time.monotonic()
        m.pool._watched = 0  # its look once a second, in every round
        m.poll(2)
        app.pump()
        app.feed(["x"])
        app.draw(40, 160)
        app.feed(["BACKSPACE"])
        worst, frames = max(worst, time.monotonic() - began), frames + 1
        assert worst < 0.1, f"a key waited {worst:.2f} s"
        time.sleep(0.02)


def test_flow_events_come_whole_in_order_and_once(tmp_path: Path) -> None:
    log = tmp_path / "flow_engine.log"
    many = forwarder.MAX_EVENTS * 3 + 7
    put(log, range(many))
    m = top.Model([], {"flow": str(log), "none": str(tmp_path / "missing.log")}, "")
    m.read_aside()

    def got(n: int) -> None:
        until(m, lambda: len(m.stream) >= n)
        time.sleep(0.8)
        m.poll(2)
        assert seen(m) == [f"flow:flow:task:t{i:05}" for i in range(n)]

    got(many)
    assert m.src == [("flow", True), ("none", False)]
    put(log, range(many, many + 3))
    got(many + 3)
    log.rename(tmp_path / "old.log")  # rotated
    put(log, range(many + 3, many + 5))
    got(many + 5)
    log.unlink()
    until(m, lambda: ("flow", False) in m.src)
    put(log, range(many + 5, many + 6))
    got(many + 6)


def test_history_that_comes_late_goes_to_its_place_and_is_not_typed(tmp_path: Path) -> None:
    log = tmp_path / "flow_engine.log"
    put(log, range(2))
    m = top.Model([], {"flow": str(log)}, "")
    m.stream.append(top.Entry("2027-01-01T00:00:00.000Z", "newer", [("x", "")]))
    m.loaded = True
    m.read_aside()
    until(m, lambda: len(m.stream) == 3)
    assert seen(m) == ["flow:flow:task:t00000", "flow:flow:task:t00001", "newer"] and m.untyped == 0


def test_a_reading_that_hangs_does_not_keep_the_program(tmp_path: Path) -> None:
    code = (
        "import os, sys, time\n"
        "from agent_system.observe import forwarder, top\n"
        "import threading\n"
        "real = forwarder.collect\n"
        "forwarder.collect = lambda *a: real(*a) if threading.current_thread() is threading.main_thread() else time.sleep(600)\n"
        "m = top.Model([], {'flow': sys.argv[1]}, '')\n"
        "m.read_aside(); time.sleep(0.2); m.poll(2); print('out')\n"
    )
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path / "log")], capture_output=True, text=True, timeout=30, check=True)
    assert done.stdout.strip() == "out"


def test_a_link_that_changed_is_seen_and_a_brief_looks_again(tmp_path: Path) -> None:
    a, b, link = tmp_path / "a", tmp_path / "b", tmp_path / "link"
    a.mkdir()
    b.mkdir()
    try:
        link.symlink_to(a, target_is_directory=True)
    except OSError:
        pytest.skip("no symbolic links here")
    assert _wpool.where(str(link)) == _wpool.where(str(a))
    link.unlink()
    link.symlink_to(b, target_is_directory=True)
    assert _wpool.where(str(link)) == _wpool.where(str(a))  # remembered
    assert _wpool.where(str(link), True) == _wpool.where(str(b))  # as a brief is delivered
    link.unlink()
    link.symlink_to(a, target_is_directory=True)
    seeker = threading.Thread(target=_wpool.refresh)  # as the other thread does
    seeker.start()
    seeker.join()
    assert _wpool.where(str(link)) == _wpool.where(str(a))
