"""agent-top goes on drawing and answering while a disk that it watches is slow. The slowness is a double: nothing depends on
the speed of the machine."""

from __future__ import annotations

import argparse
import builtins
import contextlib
import json
import os
import select
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from test_wpool import Said

from agent_system.observe import _wintop, _wpool, forwarder, top

SLOW = 0.5  # seconds for every look at the watched folder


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
    kept = tmp_path / "home" / ".config" / "agent-top" / "supervisors.json"  # a Supervisor of the last time, on that disk
    kept.parent.mkdir(parents=True)
    kept.write_text(json.dumps({"supervisors": [{"name": "shop", "folder": str(tmp_path / "disk" / "shop")}]}))
    (tmp_path / "disk" / "shop").mkdir()
    put(log, range(3))
    m = _wintop.Model([], {"flow": str(log)}, "")
    m.backends = {"claude": Said("claude")}
    app = _wintop.App(m, str(project), {})
    getattr(m, "read_aside", lambda: None)()
    until(m, lambda: "flow:flow:task:t00002" in seen(m))
    app.pump()
    app.draw(40, 160)  # the first look at a folder may wait for the disk
    slow_down(monkeypatch, tmp_path / "disk")
    began = time.monotonic()
    app.restore_sups()  # a hung mount holds up neither the start nor a frame
    app.pump()
    app.draw(40, 160)
    assert [r.name for r in m.roots] == ["shop"] and time.monotonic() - began < SLOW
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
        time.sleep(0.3)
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


def test_nothing_is_pruned_before_the_history_is_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log, more, calls = tmp_path / "flow_engine.log", threading.Event(), []
    plan = {"event": "plan", "plan": "p", "status": "running", "ts": "2026-01-01T00:00:00Z"}
    now = {**plan, "status": "approved", "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    log.write_text(f"{json.dumps(plan)}\n{json.dumps(now)}\n", encoding="utf-8")
    real = forwarder.collect

    def in_parts(args: Any, *a: Any) -> Any:
        if args.flow_logs:
            calls.append(1)
            if len(calls) == 2:
                more.wait(20)
        return real(args, *a)

    monkeypatch.setattr(forwarder, "collect", in_parts)
    monkeypatch.setattr(forwarder, "MAX_EVENTS", 1)
    m = top.Model([], {"flow": str(log)}, "")
    m.read_aside()
    row = "flow:flow:plan:p"
    until(m, lambda: row in m.rows)
    assert m.rows[row]["started_at"].startswith("2026-01-01")
    more.set()
    until(m, lambda: m.rows[row]["updated_at"][:10] == now["ts"][:10])
    assert m.rows[row]["started_at"].startswith("2026-01-01")


def test_a_folder_that_hangs_does_not_stop_the_flow_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hung, free = threading.Event(), threading.Event()
    monkeypatch.setattr(_wpool, "refresh", lambda: (hung.set(), free.wait()))
    log = tmp_path / "flow_engine.log"
    put(log, range(1))
    m = _wintop.Model([], {"flow": str(log)}, "")
    m.read_aside()
    until(m, lambda: "flow:flow:task:t00000" in seen(m))
    assert hung.wait(20)
    time.sleep(1)  # a quiet round of the reader is over, so it would hang too if it did the looking
    put(log, range(1, 2))
    until(m, lambda: "flow:flow:task:t00001" in seen(m))
    free.set()


def test_a_bad_line_is_left_out_and_the_next_ones_come(tmp_path: Path) -> None:
    log = tmp_path / "flow_engine.log"
    deep = '{"event":"exec","x":' + "[" * 100_000 + "]" * 100_000 + "}\n"
    lone = '{"event":"exec","task_id":"a\\ud800b"}\n'
    log.write_text(line(0) + deep + lone + line(1), encoding="utf-8")
    events, new = forwarder.collect(argparse.Namespace(spool=[], flow_logs={"flow": str(log)}, bridge=""), {"files": {}})
    # how deep is too deep depends on the system: where the nested line can be read, it is an event without a task
    assert [e["meta"]["task_id"] for e in events if "task_id" in e["meta"]] == ["t00000", "t00001"]
    assert new[str(log)]["offset"] == log.stat().st_size


_TUI = """
import os, sys, threading
from agent_system.observe import _wintop, _wpool, forwarder, top

mode, a, b, link = sys.argv[1:]
if mode == "dies":
    real = forwarder.collect
    def collect(*args):
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("boom")
        return real(*args)
    forwarder.collect = collect
assert _wpool.where(link) == _wpool.where(a)
os.unlink(link)
os.symlink(b, link)

class App(_wintop.App):
    def pump(self):
        if mode == "dies":
            self.quit = "agent-top-flow stopped" in self.v.msg
        else:  # only the thread beside the screen looks again where a folder that is known leads
            self.quit = _wpool.where(link) == _wpool.where(b)
        return super().pump()

top.run_tui(App(_wintop.Model([], {"flow": "no-log"}, ""), a))
"""


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo terminal")
@pytest.mark.parametrize("mode", ["reads", "dies"])
def test_the_screen_reads_aside_and_says_when_that_stops(tmp_path: Path, mode: str) -> None:
    a, b, link = tmp_path / "a", tmp_path / "b", tmp_path / "link"
    a.mkdir()
    b.mkdir()
    link.symlink_to(a, target_is_directory=True)
    env = {**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "TERM": "xterm"}
    master, slave = os.openpty()
    argv = [sys.executable, "-c", _TUI, mode, str(a), str(b), str(link)]
    env["PYTHONPATH"] = str(Path(__file__).parents[2])
    with open(tmp_path / "err", "w+b") as err:
        child = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=err, env=env, cwd=tmp_path, start_new_session=True)
        os.close(slave)
        end = time.monotonic() + 30
        try:
            while child.poll() is None and time.monotonic() < end:
                if select.select([master], [], [], 0.1)[0]:
                    with contextlib.suppress(OSError):  # it has closed its side
                        os.read(master, 1 << 16)
        finally:
            child.kill()
            child.wait()
            os.close(master)
        err.seek(0)
        assert child.returncode == 0, err.read().decode(errors="replace")[-2000:]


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
