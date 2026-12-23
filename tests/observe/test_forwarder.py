"""Forwarder: tailing, flow-log adapter, POST/commit semantics, secret handling."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agent_system.observe import forwarder, hook

FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"
CAPTURE = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
SECRET = "s3cr3t-VALUE-0123456789"
T0 = dt.datetime(2026, 12, 21, 10, 0, 0, tzinfo=dt.UTC)
SID = "29990628-e068-481a-9d88-69b6045e0e96"
WIN = sys.platform == "win32"
OTHER: Any = "S-1-5-21-1-2-3-4242" if WIN else 4242  # an owner that is not us and has no account name
secret_files = pytest.mark.skipif(WIN, reason="the forwarder refuses to read a secret file on Windows (see test_secret_refused_on_windows)")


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
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    if WIN:  # POSTing is off there; hand the loop a secret so that tailing, batching and commits are still tested
        monkeypatch.setattr(forwarder, "read_secret", lambda path: SECRET)
    spool = tmp_path / "spool"
    spool.mkdir()
    secret = tmp_path / "secret"
    secret.write_text(SECRET + "\n")
    secret.chmod(0o600)
    return {"spool": spool, "secret": secret, "state": tmp_path / "state" / "state.json", "root": tmp_path}


def argv(env: dict[str, Path], rx: Receiver | None, *extra: str, flow: str | None = None) -> list[str]:
    a = ["--spool", str(env["spool"]), "--flow-log", flow or f"none={env['root'] / 'absent.log'}",
         "--secret-file", str(env["secret"]), "--state", str(env["state"]), "--bridge", str(env["root"] / "no-bridge"), *extra]  # fmt: skip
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
    f.write_bytes(b"x" * (forwarder.READ_CAP + 50))  # one oversized line without newline: skipped, not stuck
    lines, st = forwarder.read_new(str(f), None, 5, 1 << 20)
    assert lines == [] and st is not None and st["offset"] == forwarder.READ_CAP
    f.write_bytes(b"x" * 50)  # a short unterminated line is just a partial line: wait for the newline
    lines, st = forwarder.read_new(str(f), None, 5, 10)
    assert lines == [] and st is not None and st["offset"] == 0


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


def flow(
    line: str, offset: int = 0, path: str = "/x/logs/flow_engine.log", pool: str = "flow_skill", cache: dict[str, Any] | None = None
) -> Any:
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
    ev = flow(
        "[2026-11-06T07:00:31Z] [TASK:1793948431557054717] task:[Kiểm tra stream] -> ✅ Task stored in Redis with ID 1793948431557054717"
    )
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


def test_f13_plan_id_regex_rejects_dotdot_and_leading_dot(tmp_path: Path) -> None:
    (tmp_path / "logs").mkdir()
    path = str(tmp_path / "logs" / "flow_engine.log")
    for pid, ok in (("-lead-dash", True), ("a.b-c_9", True), ("a..b", False), ("..", False), (".hidden", False), ("a/b", False)):
        d = tmp_path / "plans" / pid
        if ok or "/" not in pid:
            d.mkdir(parents=True, exist_ok=True)
            (d / "plan.json").write_text(json.dumps({"goal": "G"}))
        ev = flow(json.dumps({"ts": "2026-11-09T10:58:08Z", "event": "plan", "plan": pid}), path=path)
        assert ("goal" in ev["meta"]) is ok, pid


def test_flow_plan_events_read_plan_json_best_effort(tmp_path: Path) -> None:
    pid = "20261209-101230-139f"
    logs = tmp_path / "logs"
    (tmp_path / "plans" / pid).mkdir(parents=True)
    logs.mkdir()
    (tmp_path / "plans" / pid / "plan.json").write_text(
        json.dumps({"goal": "Ship it", "steps": [{"id": "s1", "title": "Step one"}, "junk"]})
    )
    path, cache = str(logs / "flow_engine.log"), {}
    step = flow(
        json.dumps({"ts": "2026-11-09T10:57:59Z", "event": "plan_step", "plan": pid, "step": "s1", "status": "done"}),
        path=path,
        cache=cache,
    )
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


def test_spool_event_source_tool_is_allowlisted() -> None:
    base = json.loads(spool_lines(1)[0])
    base.pop("source_tool", None)

    def get(**kw: object) -> object:
        ev = forwarder.spool_event(json.dumps({**base, **kw}).encode())
        assert ev is not None
        return ev["source_tool"]

    assert get() == "claude-code"  # old spool line without the field
    assert get(source_tool=None) == "claude-code"
    assert get(source_tool="codex") == "codex" and get(source_tool="opencode") == "opencode"
    assert get(source_tool="rm -rf") == "unknown" and get(source_tool={"a": 1}) == "unknown" and get(source_tool=7) == "unknown"


@pytest.mark.skipif(WIN, reason="one fixed spool dir on Windows, covered by test_windows.test_defaults")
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
    st = json.loads(env["state"].read_text(encoding="utf-8"))
    assert st["files"][str(env["spool"] / "events-20261221.jsonl")]["offset"] > 0 and f"main:{SID}" in st["roster"]
    assert WIN or stat.S_IMODE(env["state"].stat().st_mode) == 0o600
    assert list(env["state"].parent.iterdir()) == [env["state"]]  # no tmp leftovers
    # nothing new: no further POST
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(rx.requests) == 1
    # appended later: only the new line is sent
    with open(env["spool"] / "events-20261221.jsonl", "ab") as f:
        f.write(spool_lines(1)[0])
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(rx.requests) == 2
    assert len(rx.requests[1]["body"]["events"]) == 1
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and SECRET not in env["state"].read_text(encoding="utf-8")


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


@secret_files
@pytest.mark.parametrize("mode", [0o640, 0o644, 0o666, 0o400, 0o700])
def test_secret_file_bad_mode_refused(env: dict[str, Path], rx: Receiver, capsys: pytest.CaptureFixture[str], mode: int) -> None:
    env["secret"].chmod(mode)
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(2)))
    assert forwarder.main(argv(env, rx, "--once")) != 0
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and "0600" in out.err
    assert rx.requests == [] and not env["state"].exists()


@secret_files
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


@secret_files
def test_secret_owned_by_other_uid_refused(env: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    real = os.getuid()
    monkeypatch.setattr(forwarder.os, "getuid", lambda: real + 1)
    with pytest.raises(forwarder.SecretError) as e:
        forwarder.read_secret(str(env["secret"]))
    assert SECRET not in str(e.value)


@secret_files
def test_read_secret_ok(env: dict[str, Path]) -> None:
    assert forwarder.read_secret(str(env["secret"])) == SECRET


@pytest.mark.skipif(not WIN, reason="Windows only")
def test_secret_refused_on_windows(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    secret = tmp_path / "secret"
    secret.write_text(SECRET, encoding="utf-8")
    with pytest.raises(forwarder.SecretError):
        forwarder.read_secret(str(secret))
    assert forwarder.main(["--once", "--spool", str(tmp_path), "--secret-file", str(secret), "--state", str(tmp_path / "s.json")]) == 2
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err and not (tmp_path / "s.json").exists()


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
    env["state"].write_text(
        json.dumps({"files": {"/gone/file": {"inode": 1, "offset": 5}}, "roster": {"flow:x:task:1": old}, "pending": {}})
    )
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(1)))
    assert forwarder.main(argv(env, rx, "--once")) == 0
    st = json.loads(env["state"].read_text(encoding="utf-8"))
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
    for n in ("forwarder.py", "redact.py", "roster.py", "_win.py"):
        shutil.copy(Path(forwarder.__file__).parent / n, lib / n)
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines()))
    base = [py, "-s", "-P", str(lib / "forwarder.py"), *argv(env, rx)]
    dry = subprocess.run([*base, "--dry-run"], capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin"})
    assert dry.returncode == 0 and len(json.loads(dry.stdout)["events"]) == len(CAPTURE) and dry.stderr == ""
    once = subprocess.run([*base, "--once"], capture_output=True, text=True, timeout=30, env={"PATH": "/usr/bin"})
    assert once.returncode == 0 and SECRET not in once.stdout + once.stderr and len(rx.requests) == 1


# ---- review fixes: B1 budget, B2 hostile spool files, F4, F11, F12, F14, F24 ----


def big_event(i: int, pad: int) -> bytes:
    ev = json.loads(spool_lines(1)[0])
    ev["event_id"] = f"big{i:04d}"
    ev["input"], ev["meta"] = "i" * 1900, {"note": "n" * pad}
    return json.dumps(ev, separators=(",", ":")).encode() + b"\n"


def sent_ids(rx: Receiver) -> list[str]:
    return [e["event_id"] for r in rx.requests for e in r["body"]["events"]]


def test_b1_budget_smaller_than_next_line_never_loses_an_event(env: dict[str, Path], rx: Receiver) -> None:
    pad = (forwarder.MAX_BYTES - 1000 - 70 * len(big_event(0, 0))) // 70
    a = b"".join(big_event(i, pad) for i in range(70))  # leaves ~1 KB of the 512 KB batch budget
    assert forwarder.MAX_BYTES - 2000 < len(a) <= forwarder.MAX_BYTES - 500 and len(big_event(0, pad)) < 8192
    (env["spool"] / "events-20261220.jsonl").write_bytes(a)
    (env["spool"] / "events-20261221.jsonl").write_bytes(big_event(999, 800))  # ~3 KB
    for _ in range(3):
        assert forwarder.main(argv(env, rx, "--once")) == 0
    ids = sent_ids(rx)
    assert sorted(ids) == sorted([f"big{i:04d}" for i in range(70)] + ["big0999"]), len(ids)
    assert "big0999" not in {e["event_id"] for e in rx.requests[0]["body"]["events"]}  # F12: order kept


def test_b1_read_new_leaves_offset_when_budget_exhausted(tmp_path: Path) -> None:
    f = tmp_path / "a"
    f.write_bytes(b"aaaa\n" + b"b" * 3000 + b"\n")
    lines, st = forwarder.read_new(str(f), None, 10, 100)
    assert lines == [(0, b"aaaa")] and st is not None and st["offset"] == 5
    lines, st2 = forwarder.read_new(str(f), st, 10, 100)  # budget < next line: nothing moves
    assert lines == [] and st2 is not None and st2["offset"] == 5
    lines, st3 = forwarder.read_new(str(f), st, 10, 5000)
    assert [len(x[1]) for x in lines] == [3000] and st3 is not None and st3["offset"] == f.stat().st_size


def in_thread(fn: Any, timeout: float = 5.0) -> Any:
    out: list[Any] = []
    t = threading.Thread(target=lambda: out.append(fn()), daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), "hung"
    return out[0]


@pytest.mark.skipif(WIN, reason="no FIFOs in the Windows file system")
def test_b2_fifo_does_not_hang(env: dict[str, Path], rx: Receiver) -> None:
    fifo = env["spool"] / "events-20261221.jsonl"
    os.mkfifo(fifo)
    (env["spool"] / "events-20261222.jsonl").write_bytes(b"".join(spool_lines(2)))
    assert in_thread(lambda: forwarder.main(argv(env, rx, "--once"))) == 0
    assert len(rx.requests[0]["body"]["events"]) == 2  # the regular file is still served
    # swapped in after the listing (race): read_new itself refuses it
    assert in_thread(lambda: forwarder.read_new(str(fifo), None, 5, 100, owner=os.getuid())) == ([], None)


def test_b2_symlink_hardlink_and_foreign_owner_skipped(
    env: dict[str, Path], rx: Receiver, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "bashrc"
    target.write_bytes(b"".join(spool_lines(2)))
    (env["spool"] / "events-20261220.jsonl").symlink_to(target)
    other = tmp_path / "other_spool_file"
    other.write_bytes(b"".join(spool_lines(3)))
    os.link(other, env["spool"] / "events-20261221.jsonl")  # nlink 2
    (env["spool"] / "events-20261222.jsonl").write_bytes(b"".join(spool_lines(1)))
    assert forwarder.main(argv(env, rx, "--once")) == 0
    assert len(rx.requests[0]["body"]["events"]) == 1
    err = capsys.readouterr().err
    assert str(env["spool"] / "events-20261220.jsonl") in err and "events-20261221" in err
    assert "event_id" not in err and "session" not in err  # paths only, no content
    uid = forwarder._owner(str(env["spool"]))
    mine = env["spool"] / "events-20261222.jsonl"
    assert forwarder.read_new(str(mine), None, 5, 1 << 20, owner=uid)[1] is not None
    assert forwarder.read_new(str(mine), None, 5, 1 << 20, owner=OTHER) == ([], None)  # foreign owner
    assert forwarder.read_new(str(env["spool"] / "events-20261220.jsonl"), None, 5, 1 << 20, owner=uid) == ([], None)


def test_f4_spool_event_rebuilt_from_allowlist_with_trusted_uid_user() -> None:
    forged = json.loads(spool_lines(1)[0])
    forged.update(uid=0, user="root", host="h" * 500, pool="flow_skill", evil="x", sha256={"input": "a" * 500, "zz": 1},
                  session_id="s" * 1000, agent_id=["not", "a", "str"], v=9, truncated="yes")  # fmt: skip
    forged["meta"] = {"api_key": "k", "ok": "v"}
    ev = forwarder.spool_event(json.dumps(forged).encode(), OTHER)
    assert ev is not None and "evil" not in ev and "zz" not in ev["sha256"]
    assert ev["uid"] == OTHER and ev["user"] == str(OTHER) and ev["pool"] == "claude" and ev["v"] == 1
    assert len(ev["host"]) <= 128 and len(ev["session_id"]) <= 256 and ev["agent_id"] is None and ev["truncated"] is False
    assert len(ev["sha256"].get("input", "")) <= 64 and ev["meta"] == {"api_key": "[REDACTED]", "ok": "v"}
    me = forwarder.ident()["uid"]
    mine = forwarder.spool_event(json.dumps(forged).encode(), me)
    assert mine is not None and mine["user"] == forwarder._user_of(me) and (WIN or mine["user"] == forwarder._user())
    assert set(mine) <= {"v", "event_id", "ts", "host", "uid", "user", "pool", "source_tool", "session_id", "agent_id", "agent_type", "event", "tool_name",
                         "tool_use_id", "prompt_id", "model", "cwd", "transcript_path", "input", "output", "meta", "truncated", "orig_len", "sha256"}  # fmt: skip


def test_f4_spool_event_repacks_text_and_fits() -> None:
    forged = json.loads(spool_lines(1)[0])
    forged["input"] = "k" * 5000
    forged["output"] = "API_TOKEN=abc123 " + "o" * 3000
    forged["meta"] = {"a": "m" * 3000, "b": "m" * 3000, "c": "m" * 3000}
    forged["meta"] = {"a": "m" * 2500, "b": "m" * 2500}
    ev = forwarder.spool_event(json.dumps(forged).encode(), OTHER)
    assert ev is not None and "abc123" not in json.dumps(ev) and len(ev["input"].encode()) <= 2048 and ev["truncated"] is True
    assert len(json.dumps(ev, ensure_ascii=False).encode()) <= 8192


def test_f4_forged_uid_in_file_is_replaced_end_to_end(env: dict[str, Path], rx: Receiver) -> None:
    f = json.loads(spool_lines(1)[0])
    f.update(uid=0, user="root")
    (env["spool"] / "events-20261221.jsonl").write_bytes(json.dumps(f).encode() + b"\n")
    assert forwarder.main(argv(env, rx, "--once")) == 0
    (e,) = rx.requests[0]["body"]["events"]
    owner = forwarder._owner(str(env["spool"]))  # us, or Administrators in an elevated Windows session
    assert e["uid"] == owner and e["user"] == forwarder._user_of(owner) and (WIN or owner == os.getuid())
    assert all(r["uid"] == owner for r in rx.requests[0]["body"]["roster"])


def flow_log_file(env: dict[str, Path], text: str) -> Path:
    log = env["root"] / "logs" / "flow_engine.log"
    log.parent.mkdir(exist_ok=True)
    log.write_text(text)
    return log


def flow_ids(env: dict[str, Path], log: Path, state: dict[str, Any]) -> list[str]:
    args = forwarder.parse_args(argv(env, None, flow=f"flow_skill={log}"))
    return [e["event_id"] for e in forwarder.collect(args, state)[0]]


def test_f11_event_ids_stable_across_restarts_and_distinct_for_replaced_content(env: dict[str, Path]) -> None:
    line = '{"ts":"2026-12-21T07:01:00+00:00","event":"exec","task_id":"1","status":"done"}\n'
    log = flow_log_file(env, line * 2)
    fresh = lambda: {"files": {}, "roster": {}, "pending": {}}  # noqa: E731
    a, b = flow_ids(env, log, fresh()), flow_ids(env, log, fresh())
    assert a == b and len(set(a)) == 2
    log.write_text(line.replace('"1"', '"2"') * 2)  # same inode, same size, other content
    assert not set(flow_ids(env, log, fresh())) & set(a)


def test_f11_same_inode_rewrite_restarts_at_zero(env: dict[str, Path]) -> None:
    f = env["root"] / "x.log"
    f.write_bytes(b"AAAA\nBBBB\n")
    _, st = forwarder.read_new(str(f), None, 10, 1000)
    with open(f, "r+b") as fh:  # same inode, not shorter, different head
        fh.write(b"ZZZZ\nYYYY\nWWWW\n")
    lines, _ = forwarder.read_new(str(f), st, 10, 1000)
    assert [x[1] for x in lines] == [b"ZZZZ", b"YYYY", b"WWWW"]
    _, st = forwarder.read_new(str(f), None, 10, 1000)
    with open(f, "ab") as fh:  # plain append keeps the offset
        fh.write(b"NEW\n")
    assert [x[1] for x in forwarder.read_new(str(f), st, 10, 1000)[0]] == [b"NEW"]


def test_f11_old_state_without_fingerprint_still_loads(tmp_path: Path) -> None:
    f = tmp_path / "a"
    f.write_bytes(b"one\ntwo\n")
    lines, _ = forwarder.read_new(str(f), {"inode": f.stat().st_ino, "offset": 4}, 10, 1000)
    assert [x[1] for x in lines] == [b"two"]


def test_f14_state_saved_only_when_changed_and_dir_fsynced(env: dict[str, Path], rx: Receiver, monkeypatch: pytest.MonkeyPatch) -> None:
    (env["spool"] / "events-20261221.jsonl").write_bytes(b"".join(spool_lines(3)))
    saves: list[str] = []
    real = forwarder.save_state
    monkeypatch.setattr(forwarder, "save_state", lambda p, s: (saves.append(p), real(p, s))[1])
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(saves) == 1
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(saves) == 1  # nothing changed
    with open(env["spool"] / "events-20261221.jsonl", "ab") as f:
        f.write(b"garbage\n")  # offset moves, no event: state still changes
    assert forwarder.main(argv(env, rx, "--once")) == 0 and len(saves) == 2


def test_f14_directory_fsynced_after_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kinds: list[str] = []
    real = os.fsync

    def spy(fd: int) -> None:
        kinds.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file")
        real(fd)

    monkeypatch.setattr(forwarder.os, "fsync", spy)
    forwarder.save_state(str(tmp_path / "d" / "s.json"), {"files": {}, "roster": {}, "pending": {}})
    assert kinds == (["file"] if WIN else ["file", "dir"])  # a folder cannot be fsynced on Windows


def test_f24_standalone_sibling_import_appends_to_sys_path() -> None:
    src = Path(forwarder.__file__).read_text(encoding="utf-8")
    assert "sys.path.append(" in src and "sys.path.insert(" not in src


# ---- agent-bridge: plans, grants, flowexec ledgers ----------------------------

PSHA = "a" * 64
PLAN = {"plan_version": 1, "plan_id": "demo-1", "title": "Demo plan", "repo": "r", "base_commit": "b" * 40,
        "steps": [{"id": "a", "brief": "do the A thing", "model": "haiku"}, {"id": "b", "brief": "do B", "model": "sonnet"}]}  # fmt: skip


def lline(seq: int, typ: str, text: str = "", job: str | None = None, ts: float = 1766300000.0, prev: str = PSHA) -> str:
    d: dict[str, Any] = {"seq": seq, "ts": ts + seq, "type": typ, "text": text, "prev_sha256": prev}
    if job:
        d["job_id"] = job
    return json.dumps(d, sort_keys=True) + "\n"


@pytest.fixture
def bridge(tmp_path: Path) -> Path:
    b = tmp_path / "bridge"
    for d in ("plans", "grants", "reports/demo-1"):
        (b / d).mkdir(parents=True)
    return b


def bargv(env: dict[str, Path], rx: Receiver, b: Path | str, *extra: str) -> list[str]:
    return [*argv(env, rx, *extra), "--bridge", str(b)]  # the later --bridge wins


def sent(rx: Receiver, i: int = -1) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    body = rx.requests[i]["body"]
    return body["events"], {r["agent_id"]: r for r in body["roster"]}


def test_ledger_full_run_maps_to_plan_and_step_rows(env: dict[str, Path], rx: Receiver, bridge: Path) -> None:
    (bridge / "plans" / PSHA).write_text(json.dumps(PLAN))
    (bridge / "grants" / PSHA).write_text("grant contents must never be read")
    (bridge / "grants" / PSHA).chmod(0)  # names only: an unreadable grant still counts
    led = bridge / "reports" / "demo-1" / "ledger.jsonl"
    led.write_text(lline(1, "decision", "granted by uid 1000 until 1.0") + lline(2, "job_start", "tier=haiku", "a")
                   + lline(3, "job_start", "tier=sonnet", "b") + lline(4, "job_done", "pushed br", "a")
                   + lline(5, "job_failed", "FAILED_WORKER: push: CalledProcessError", "b") + lline(6, "close", "a=DONE b=FAILED_WORKER c=NOT_RUN"))  # fmt: skip
    assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0
    evs, rows = sent(rx)
    assert [e["event"] for e in evs] == ["plan", "plan", "plan", "plan_step", "plan_step", "plan_step", "plan_step", "plan", "plan_step"]
    assert {e["pool"] for e in evs} == {"flowexec"} and {e["source_tool"] for e in evs} == {"flowexec"}
    assert [e["meta"].get("status") for e in evs[:3]] == ["submitted", "granted", "running"]
    plan = rows["flow:flowexec:plan:demo-1"]
    assert plan["status"] == "failed" and plan["role"] == "Demo plan" and plan["parent_id"] is None and plan["ended_at"]
    a, b, c = (rows[f"flow:flowexec:step:demo-1/{s}"] for s in "abc")
    assert (a["status"], b["status"], c["status"]) == ("done", "failed", "skipped")
    assert a["parent_id"] == b["parent_id"] == plan["agent_id"] and a["role"] == "haiku: do the A thing" and a["source_tool"] == "flowexec"
    assert b["last_action"] == "step failed FAILED_WORKER" and a["ended_at"] and b["ended_at"]
    assert all(set(e["meta"]) <= {"plan", "step", "status", "reason", "title", "goal", "seq", "ledger_type", "step_count"} for e in evs)


def test_ledger_is_live_resumes_by_offset_and_picks_up_new_plans(env: dict[str, Path], rx: Receiver, bridge: Path) -> None:
    (bridge / "plans" / PSHA).write_text(json.dumps(PLAN))
    led = bridge / "reports" / "demo-1" / "ledger.jsonl"
    led.write_text(lline(1, "decision", "granted") + lline(2, "job_start", "t", "a"))
    assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0
    evs, rows = sent(rx)
    assert [e["meta"]["status"] for e in evs] == ["submitted", "running", "running"]
    assert rows["flow:flowexec:step:demo-1/a"]["status"] == "running"
    assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0 and len(rx.requests) == 1  # nothing new: no POST
    with led.open("a") as f:
        f.write(lline(3, "job_done", "pushed", "a"))
    # a second plan appears while the forwarder is running
    other = json.dumps({**PLAN, "plan_id": "demo-2"})
    (bridge / "plans" / ("b" * 64)).write_text(other)
    (bridge / "reports" / "demo-2").mkdir()
    (bridge / "reports" / "demo-2" / "ledger.jsonl").write_text(lline(1, "decision", "granted", prev="b" * 64))
    assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0
    evs, rows = sent(rx)
    assert sorted(rows) == ["flow:flowexec:plan:demo-1", "flow:flowexec:plan:demo-2", "flow:flowexec:step:demo-1/a"]
    assert rows["flow:flowexec:step:demo-1/a"]["status"] == "done" and rows["flow:flowexec:plan:demo-2"]["status"] == "running"
    assert len(evs) == 3


def test_ledger_handover_child_quota_and_all_done(env: dict[str, Path], rx: Receiver, bridge: Path) -> None:
    (bridge / "plans" / PSHA).write_text(json.dumps(PLAN))
    led = bridge / "reports" / "demo-1" / "ledger.jsonl"
    led.write_text(lline(1, "decision") + lline(2, "job_start", "t", "a") + lline(3, "job_start", "child of a tier=haiku", "a.1")
                   + lline(4, "quota", "wait 60s", "a") + lline(5, "handover", "context cut", "a") + lline(6, "job_start", "t", "a.h1")
                   + lline(7, "job_done", "child done", "a.1") + lline(8, "job_done", "pushed", "a.h1") + lline(9, "close", "a=DONE"))  # fmt: skip
    assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0
    _, rows = sent(rx)
    assert set(rows) == {"flow:flowexec:plan:demo-1", "flow:flowexec:step:demo-1/a", "flow:flowexec:step:demo-1/a.1"}
    assert rows["flow:flowexec:step:demo-1/a.1"]["role"] == "child of a" and rows["flow:flowexec:step:demo-1/a.1"]["status"] == "done"
    assert rows["flow:flowexec:step:demo-1/a"]["status"] == "done" and rows["flow:flowexec:plan:demo-1"]["status"] == "done"


def test_ledger_redacts_and_skips_garbage_and_bad_names(env: dict[str, Path], rx: Receiver, bridge: Path) -> None:
    key = "sk-ant-" + "A" * 40
    (bridge / "plans" / PSHA).write_text(json.dumps({**PLAN, "title": f"t {key}"}))
    (bridge / "plans" / "not-a-sha").write_text(json.dumps(PLAN))
    (bridge / "plans" / ("c" * 64)).write_text("not json")
    led = bridge / "reports" / "demo-1" / "ledger.jsonl"
    led.write_text("garbage\n" + lline(1, "job_failed", f"FAILED_SECRET: token={key}", "a") + '{"type": 5}\n' + lline(2, "nope", "x"))
    (bridge / "reports" / "..evil").mkdir()
    (bridge / "reports" / "..evil" / "ledger.jsonl").write_text(lline(1, "decision"))
    assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0
    evs, _ = sent(rx)
    assert key not in json.dumps(evs) and [e["event"] for e in evs] == ["plan", "plan_step", "plan"]
    assert evs[1]["meta"]["reason"] == "FAILED_SECRET"


def test_bridge_unreadable_or_absent_or_disabled_is_skipped_silently(
    env: dict[str, Path], rx: Receiver, bridge: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (bridge / "plans" / PSHA).write_text(json.dumps(PLAN))
    (bridge / "reports" / "demo-1" / "ledger.jsonl").write_text(lline(1, "decision"))
    for b in (str(bridge / "missing"), ""):
        assert forwarder.main(bargv(env, rx, b, "--once")) == 0
    assert rx.requests == []
    if not WIN and os.getuid() != 0:  # chmod 000 does not lock a folder on Windows
        (bridge / "reports").chmod(0)
        try:
            assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0
        finally:
            (bridge / "reports").chmod(0o755)
        assert [e["meta"]["status"] for e in sent(rx)[0]] == ["submitted"]  # plans/ names still work; no ledger
    assert "skipping" not in capsys.readouterr().err


def test_ledger_symlink_refused(env: dict[str, Path], rx: Receiver, bridge: Path, tmp_path: Path) -> None:
    real = tmp_path / "real.jsonl"
    real.write_text(lline(1, "decision"))
    (bridge / "reports" / "demo-1" / "ledger.jsonl").symlink_to(real)
    assert forwarder.main(bargv(env, rx, bridge, "--once")) == 0 and rx.requests == []


def test_default_bridge_arg_and_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_BRIDGE_DIR", raising=False)
    assert forwarder.parse_args([]).bridge == (forwarder.VAR_BRIDGE if sys.platform == "win32" else "/var/lib/agent-bridge")
    monkeypatch.setenv("AGENT_BRIDGE_DIR", "/x")
    assert forwarder.parse_args([]).bridge == "/x"
