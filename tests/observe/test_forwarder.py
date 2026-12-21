"""Forwarder: tailing, flow-log adapter, POST/commit semantics, secret handling."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import forwarder, hook

FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"
CAPTURE = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
SECRET = "s3cr3t-VALUE-0123456789"
T0 = dt.datetime(2026, 12, 21, 10, 0, 0, tzinfo=dt.UTC)
SID = "29990628-e068-481a-9d88-69b6045e0e96"


# ---- local receiver --------------------------------------------------------


class Receiver:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.location: str | None = None
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length", 0))
                outer.requests.append({"headers": dict(self.headers), "body": json.loads(self.rfile.read(n) or b"{}"), "path": self.path})
                self.send_response(outer.status)
                if outer.location:
                    self.send_header("Location", outer.location)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=lambda: self.server.serve_forever(poll_interval=0.01), daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/webhook/agent-events"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def rx() -> Iterator[Receiver]:
    r = Receiver()
    yield r
    r.close()


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Path]:
    spool = tmp_path / "spool"
    spool.mkdir()
    secret = tmp_path / "secret"
    secret.write_text(SECRET + "\n")
    secret.chmod(0o600)
    return {"spool": spool, "secret": secret, "state": tmp_path / "state" / "state.json", "root": tmp_path}


def argv(env: dict[str, Path], rx: Receiver | None, *extra: str, flow: str | None = None) -> list[str]:
    a = ["--spool", str(env["spool"]), "--flow-log", flow or f"none={env['root'] / 'absent.log'}",
         "--secret-file", str(env["secret"]), "--state", str(env["state"]), *extra]  # fmt: skip
    if rx:
        a += ["--url", rx.url]
    return a


def spool_lines(n: int | None = None, start: int = 0) -> list[bytes]:
    evs = [hook.build_event(p, T0 + dt.timedelta(milliseconds=100 * i)) for i, p in enumerate(CAPTURE)]
    return [hook.encode(e) for e in evs][start : (start + n) if n else None]


# ---- read_new --------------------------------------------------------------


def test_read_new_partial_lines_and_resume(tmp_path: Path) -> None:
    f = tmp_path / "a.jsonl"
    f.write_bytes(b"one\ntwo\nthr")
    lines, st = forwarder.read_new(str(f), None, 100, 1 << 20)
    assert lines == [(0, b"one"), (4, b"two")] and st is not None and st["offset"] == 8
    again, st2 = forwarder.read_new(str(f), st, 100, 1 << 20)
    assert again == [] and st2 == st
    with open(f, "ab") as fh:
        fh.write(b"ee\nfour\n")
    more, st3 = forwarder.read_new(str(f), st, 100, 1 << 20)
    assert more == [(8, b"three"), (14, b"four")] and st3 is not None and st3["offset"] == 19


def test_read_new_caps_and_missing(tmp_path: Path) -> None:
    f = tmp_path / "a"
    f.write_bytes(b"a\nb\nc\n")
    lines, st = forwarder.read_new(str(f), None, 2, 1 << 20)
    assert [x[1] for x in lines] == [b"a", b"b"] and st is not None and st["offset"] == 4
    assert forwarder.read_new(str(tmp_path / "nope"), None, 2, 100) == ([], None)
    f.write_bytes(b"x" * 50)  # one oversized line without newline: skipped, not stuck
    lines, st = forwarder.read_new(str(f), None, 5, 10)
    assert lines == [] and st is not None and st["offset"] == 10


def test_read_new_inode_change_and_truncation_restart(tmp_path: Path) -> None:
    f = tmp_path / "a"
    f.write_bytes(b"one\ntwo\n")
    _, st = forwarder.read_new(str(f), None, 10, 1000)
    f.unlink()
    f.write_bytes(b"NEW\nBIGGERFILEXXXXXXXXXXXX\n")  # new inode, larger than old offset
    lines, st2 = forwarder.read_new(str(f), st, 10, 1000)
    assert lines[0] == (0, b"NEW") and st2 is not None and st2["offset"] > 0
    g = tmp_path / "b"
    g.write_bytes(b"aaaa\nbbbb\n")
    _, st = forwarder.read_new(str(g), None, 10, 1000)
    with open(g, "r+b") as fh:  # truncate in place (same inode)
        fh.truncate(0)
        fh.write(b"c\n")
    lines, _ = forwarder.read_new(str(g), st, 10, 1000)
    assert lines == [(0, b"c")]


# ---- flow-log adapter ------------------------------------------------------

WHO = {"host": "h", "uid": 1, "user": "u"}


def flow(line: str, offset: int = 0, path: str = "/x/logs/flow_engine.log", pool: str = "flow_skill", cache: dict[str, Any] | None = None) -> Any:
    return forwarder.flow_event(pool, path, 7, offset, line.encode(), WHO, {} if cache is None else cache)


def test_flow_json_exec_event() -> None:
    line = json.dumps({"ts": "2026-11-09T02:47:50.413894+00:00", "event": "exec", "task_id": "1794192464898246420", "model": "haiku",
                       "status": "done", "duration_ms": 5461, "cost_usd": 0.001, "backend": "claude:haiku", "attempts": 1, "workdir": "/w",
                       "input_tokens": 4})  # fmt: skip
    ev = flow(line)
    assert ev["pool"] == "flow_skill" and ev["event"] == "exec" and ev["ts"] == "2026-11-09T02:47:50.413Z"
    assert ev["model"] == "haiku" and ev["agent_type"] == "claude:haiku" and ev["cwd"] == "/w"
    assert ev["meta"] == {"task_id": "1794192464898246420", "status": "done", "duration_ms": 5461, "cost_usd": 0.001,
                          "backend": "claude:haiku", "attempts": 1}  # fmt: skip
    assert ev["host"] == "h" and ev["uid"] == 1 and ev["truncated"] is False


def test_flow_text_line_and_legacy_form() -> None:
    ev = flow("[2026-11-06T07:00:31Z] [TASK:1793948431557054717] task:[Kiểm tra stream] -> ✅ Task stored in Redis with ID 1793948431557054717")
    assert ev["event"] == "task_submitted" and ev["input"] == "task:[Kiểm tra stream]" and ev["ts"] == "2026-11-06T07:00:31.000Z"
    assert ev["meta"] == {"task_id": "1793948431557054717"}
    cur = flow("[2026-11-06T07:00:31Z] [TASK:12] do it -> stored")
    assert cur["input"] == "do it"


def test_flow_text_line_is_redacted_and_truncated() -> None:
    ev = flow("[2026-11-06T07:00:31Z] [TASK:12] API_TOKEN=abc123 " + "y" * 5000 + " -> stored")
    assert "abc123" not in json.dumps(ev) and ev["truncated"] is True and len(ev["input"].encode()) <= 2048
    ev2 = flow(json.dumps({"ts": "2026-11-06T07:00:31Z", "event": "exec", "task_id": "1", "error": "Bearer topsecretvalue failed"}))
    assert "topsecretvalue" not in json.dumps(ev2)


def test_flow_garbage_skipped() -> None:
    for bad in ("", "   ", "not a log line", "refused x.txt: not human-approved", "{broken json", "[1,2]", '{"no_event": 1}',
                '{"event": ""}', "[2026-01-01T00:00:00Z] [TASK:abc] bad id"):  # fmt: skip
        assert flow(bad) is None, bad
    assert forwarder.flow_event("p", "/f", 1, 0, b"\xff\xfe{\x00", WHO, {}) is None


def test_flow_event_id_stable_and_distinct() -> None:
    line = '{"ts": "2026-11-09T02:47:50Z", "event": "exec", "task_id": "1"}'
    a, b = flow(line, 0), flow(line, 0)
    assert a["event_id"] == b["event_id"] and len(a["event_id"]) == 32
    assert flow(line, 5)["event_id"] != a["event_id"]
    assert flow(line, 0, path="/other")["event_id"] != a["event_id"]
    assert forwarder.flow_event("flow_skill", "/x/logs/flow_engine.log", 8, 0, line.encode(), WHO, {})["event_id"] != a["event_id"]


def test_flow_plan_events_read_plan_json_best_effort(tmp_path: Path) -> None:
    pid = "20261209-101230-139f"
    logs = tmp_path / "logs"
    (tmp_path / "plans" / pid).mkdir(parents=True)
    logs.mkdir()
    (tmp_path / "plans" / pid / "plan.json").write_text(json.dumps({"goal": "Ship it", "steps": [{"id": "s1", "title": "Step one"}, "junk"]}))
    path, cache = str(logs / "flow_engine.log"), {}
    step = flow(json.dumps({"ts": "2026-11-09T10:57:59Z", "event": "plan_step", "plan": pid, "step": "s1", "status": "done"}), path=path, cache=cache)
    assert step["meta"] == {"plan": pid, "step": "s1", "status": "done", "goal": "Ship it", "title": "Step one"}
    plan = flow(json.dumps({"ts": "2026-11-09T10:58:08Z", "event": "plan", "plan": pid, "status": "failed"}), path=path, cache=cache)
    assert plan["meta"]["goal"] == "Ship it" and "title" not in plan["meta"]
    nope = flow(json.dumps({"ts": "2026-11-09T10:58:08Z", "event": "plan", "plan": "../../etc", "status": "failed"}), path=path)
    assert "goal" not in nope["meta"]
    missing = flow(json.dumps({"ts": "2026-11-09T10:58:08Z", "event": "plan", "plan": "nonexistent", "status": "done"}), path=path)
    assert missing["meta"] == {"plan": "nonexistent", "status": "done"}
    (tmp_path / "plans" / "bad").mkdir()
    (tmp_path / "plans" / "bad" / "plan.json").write_text("{not json")
    assert "goal" not in flow(json.dumps({"ts": "2026-11-09T10:58:08Z", "event": "plan", "plan": "bad"}), path=path)["meta"]


# ---- spool events ----------------------------------------------------------


def test_spool_event_validation_and_remask() -> None:
    good = json.loads(spool_lines(1)[0])
    good["input"] = "x Bearer leakedvalue y"
    good["meta"] = {"api_key": "k"}
    ev = forwarder.spool_event(json.dumps(good).encode())
    assert ev is not None and "leakedvalue" not in ev["input"] and ev["meta"] == {"api_key": "[REDACTED]"}
    assert forwarder.spool_event(b"nope") is None and forwarder.spool_event(b"[]") is None
    assert forwarder.spool_event(b'{"ts": "x"}') is None
    assert forwarder.spool_event(b'{"event_id":"a","ts":"t","event":"e","pad":"' + b"x" * 20000 + b'"}') is None


def test_default_spools(tmp_path: Path) -> None:
    var = tmp_path / "var"
    (var / "agent").mkdir(parents=True)
    (var / "flowexec").mkdir()
    (var / "flowexec").chmod(0o300)  # not readable
    (var / "file").write_text("x")
    try:
        assert forwarder.default_spools("/home/u", str(var)) == ["/home/u/.local/state/agent-events", str(var / "agent")]
    finally:
        (var / "flowexec").chmod(0o700)


# ---- cycle / POST ----------------------------------------------------------


def test_once_posts_events_and_roster_then_commits(env: dict[str, Path], rx: Receiver, capsys: pytest.CaptureFixture[str]) -> None:
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines()))
    assert forwarder.main(argv(env, rx, "--once")) == 0
    assert len(rx.requests) == 1
    req = rx.requests[0]
    assert req["headers"]["X-Agent-Events-Secret"] == SECRET and req["path"] == "/webhook/agent-events"
    body = req["body"]
    assert [e["event"] for e in body["events"]] == [p["hook_event_name"] for p in CAPTURE]
    assert {r["agent_id"] for r in body["roster"]} == {f"main:{SID}", "a0cd39de946df38f3", "a98db1a29e9960ea8"}
    st = json.loads(env["state"].read_text())
    assert st["files"][str(env["spool"] / "events-20261221.jsonl")]["offset"] > 0 and f"main:{SID}" in st["roster"]
    assert stat.S_IMODE(env["state"].stat().st_mode) == 0o600
    assert list(env["state"].parent.iterdir()) == [env["state"]]  # no tmp leftovers
    # nothing new: no further POST
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(rx.requests) == 1
    # appended later: only the new line is sent
    with open(env["spool"] / "events-20261221.jsonl", "ab") as f:
        f.write(spool_lines(1)[0])
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(rx.requests) == 2
    assert len(rx.requests[1]["body"]["events"]) == 1
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and SECRET not in env["state"].read_text()


def test_post_failure_does_not_advance_and_retry_is_not_double_counted(env: dict[str, Path], rx: Receiver) -> None:
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines()))
    rx.status = 500
    assert forwarder.main(argv(env, rx, "--once")) == 1
    assert not env["state"].exists() and len(rx.requests) == 1
    rx.status = 200
    assert forwarder.main(argv(env, rx, "--once")) == 0
    rows = {r["agent_id"]: r for r in rx.requests[-1]["body"]["roster"]}
    assert rows["a0cd39de946df38f3"]["tool_calls"] == 2 and rows[f"main:{SID}"]["tool_calls"] == 1
    assert len(rx.requests[-1]["body"]["events"]) == len(CAPTURE)  # same events re-sent, ids stable
    first = {e["event_id"] for e in rx.requests[0]["body"]["events"]}
    assert first == {e["event_id"] for e in rx.requests[-1]["body"]["events"]}


def test_unreachable_server_fails_without_state(env: dict[str, Path], rx: Receiver, capsys: pytest.CaptureFixture[str]) -> None:
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(3)))
    url = rx.url
    rx.close()
    a = argv(env, None, "--once") + ["--url", url]
    assert forwarder.main(a) == 1 and not env["state"].exists()
    assert SECRET not in capsys.readouterr().err


def test_redirect_never_forwards_secret(env: dict[str, Path], rx: Receiver) -> None:
    other = Receiver()
    try:
        rx.status, rx.location = 307, other.url
        (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(2)))
        assert forwarder.main(argv(env, rx, "--once")) == 1
        assert other.requests == []
    finally:
        other.close()


def test_batch_cap_200_events_and_resume(env: dict[str, Path], rx: Receiver) -> None:
    line = spool_lines(1)[0]
    (env["spool"] / "events-20261221.jsonl").write_bytes(line * 250)
    assert forwarder.main(argv(env, rx, "--once")) == 0
    assert len(rx.requests[0]["body"]["events"]) == 200
    assert forwarder.main(argv(env, rx, "--once")) == 0
    assert len(rx.requests[1]["body"]["events"]) == 50


def test_partial_spool_line_waits(env: dict[str, Path], rx: Receiver) -> None:
    f = env["spool"] / "events-20261221.jsonl"
    full = spool_lines(2)
    f.write_bytes(full[0] + full[1][:30])
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(rx.requests[0]["body"]["events"]) == 1
    f.write_bytes(full[0] + full[1])
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(rx.requests[1]["body"]["events"]) == 1


def test_flow_log_end_to_end_with_roster(env: dict[str, Path], rx: Receiver) -> None:
    log = env["root"] / "logs" / "flow_engine.log"
    log.parent.mkdir()
    log.write_text(
        "[2026-12-21T07:00:31Z] [TASK:111] task:[Do X] -> stored\n"
        '{"ts":"2026-12-21T07:01:00+00:00","event":"exec","task_id":"111","model":"haiku","status":"done","backend":"claude:haiku"}\n'
        "garbage line\n"
    )
    assert forwarder.main(argv(env, rx, "--once", flow=f"close_workflow={log}")) == 0
    body = rx.requests[0]["body"]
    assert [e["event"] for e in body["events"]] == ["task_submitted", "exec"]
    (row,) = body["roster"]
    assert row["agent_id"] == "flow:close_workflow:task:111" and row["status"] == "done" and row["role"] == "Do X"
    assert row["model_tier"] == "haiku"


def test_dry_run_prints_batch_without_post_or_state(env: dict[str, Path], rx: Receiver, capsys: pytest.CaptureFixture[str]) -> None:
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(4)))
    env["secret"].unlink()  # dry-run needs no secret
    assert forwarder.main(argv(env, rx, "--dry-run")) == 0
    out = capsys.readouterr()
    body = json.loads(out.out)
    assert len(body["events"]) == 4 and body["roster"] and rx.requests == [] and not env["state"].exists()


# ---- secret file -----------------------------------------------------------


@pytest.mark.parametrize("mode", [0o640, 0o644, 0o666, 0o400, 0o700])
def test_secret_file_bad_mode_refused(env: dict[str, Path], rx: Receiver, capsys: pytest.CaptureFixture[str], mode: int) -> None:
    env["secret"].chmod(mode)
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(2)))
    assert forwarder.main(argv(env, rx, "--once")) != 0
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and "0600" in out.err
    assert rx.requests == [] and not env["state"].exists()


def test_secret_file_missing_symlink_empty_refused(env: dict[str, Path], rx: Receiver, capsys: pytest.CaptureFixture[str]) -> None:
    link = env["root"] / "link"
    link.symlink_to(env["secret"])
    for target in (env["root"] / "absent", link):
        a = argv(env, rx, "--once")
        a[a.index("--secret-file") + 1] = str(target)
        assert forwarder.main(a) != 0
    empty = env["root"] / "empty"
    empty.write_text("\n")
    empty.chmod(0o600)
    a = argv(env, rx, "--once")
    a[a.index("--secret-file") + 1] = str(empty)
    assert forwarder.main(a) != 0
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err


def test_secret_owned_by_other_uid_refused(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.getuid()
    monkeypatch.setattr(forwarder.os, "getuid", lambda: real + 1)
    with pytest.raises(forwarder.SecretError) as e:
        forwarder.read_secret(str(env["secret"]))
    assert SECRET not in str(e.value)


def test_read_secret_ok(env: dict[str, Path]) -> None:
    assert forwarder.read_secret(str(env["secret"])) == SECRET


# ---- state -----------------------------------------------------------------


def test_load_state_tolerates_garbage(tmp_path: Path) -> None:
    p = tmp_path / "s.json"
    for content in ("", "{bad", "[1]"):
        p.write_text(content)
        assert forwarder.load_state(str(p)) == {"files": {}, "roster": {}, "pending": {}}
    assert forwarder.load_state(str(tmp_path / "none")) == {"files": {}, "roster": {}, "pending": {}}


def test_state_prunes_missing_files_and_old_rows(env: dict[str, Path], rx: Receiver) -> None:
    old = {"agent_id": "flow:x:task:1", "status": "done", "updated_at": "2020-01-01T00:00:00.000Z"}
    env["state"].parent.mkdir()
    env["state"].write_text(json.dumps({"files": {"/gone/file": {"inode": 1, "offset": 5}}, "roster": {"flow:x:task:1": old}, "pending": {}}))
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(1)))
    assert forwarder.main(argv(env, rx, "--once")) == 0
    st = json.loads(env["state"].read_text())
    assert "/gone/file" not in st["files"] and "flow:x:task:1" not in st["roster"]


def test_default_flow_log_paths_and_replacement() -> None:
    a = forwarder.parse_args([])
    assert a.flow_logs == forwarder.DEFAULT_FLOW_LOGS
    assert a.url == "http://127.0.0.1:5678/webhook/agent-events" and a.interval == 2.0
    b = forwarder.parse_args(["--flow-log", "a=/x/y", "--flow-log", "b=/p=q"])
    assert b.flow_logs == {"a": "/x/y", "b": "/p=q"}


# ---- service loop and standalone install -----------------------------------


class _Stop(Exception):
    pass


def test_loop_backoff_doubles_to_cap_and_resets(env: dict[str, Path], rx: Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(2)))
    rx.status = 500
    sleeps: list[float] = []

    def fake_sleep(s: float) -> None:
        sleeps.append(s)
        if len(sleeps) == 8:
            rx.status = 200
        if len(sleeps) == 10:
            raise _Stop

    monkeypatch.setattr(forwarder.time, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        forwarder.main(argv(env, rx, "--interval", "3"))
    assert sleeps[:7] == [2, 4, 8, 16, 32, 60, 60]
    assert sleeps[8:] == [3, 3]  # success resets to the poll interval; idle cycles do not POST
    assert len(rx.requests) == 9


def test_standalone_install_under_system_python(env: dict[str, Path], rx: Receiver, tmp_path: Path) -> None:
    py = "/usr/bin/python3.11"
    if not os.path.exists(py):
        pytest.skip("no system python3.11")
    lib = tmp_path / "lib"
    lib.mkdir()
    for n in ("forwarder.py", "redact.py", "roster.py"):
        shutil.copy(Path(forwarder.__file__).parent / n, lib / n)
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines()))
    base = [py, "-s", "-P", str(lib / "forwarder.py"), *argv(env, rx)]
    dry = subprocess.run([*base, "--dry-run"], capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin"})
    assert dry.returncode == 0 and len(json.loads(dry.stdout)["events"]) == len(CAPTURE) and dry.stderr == ""
    once = subprocess.run([*base, "--once"], capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin"})
    assert once.returncode == 0 and SECRET not in once.stdout + once.stderr and len(rx.requests) == 1
