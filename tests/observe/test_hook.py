"""Spool hook: event building, spool selection, rotation, fail-open behaviour.

Runs under py3.11 and py3.14: the hook is imported as a sibling file (the way
the installed standalone copy loads it), not through the agent_system package.
"""

from __future__ import annotations

import datetime as dt
import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

OBS = Path(__file__).resolve().parents[2] / "agent_system" / "observe"
FIXTURE = Path(__file__).parent / "fixtures" / "nested_capture.jsonl"
PY311 = "/usr/bin/python3.11"
WIN = sys.platform == "win32"
sys.path.insert(0, str(OBS))
hook = importlib.import_module("hook")
redact = importlib.import_module("redact")

CAPTURE = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
NOW = dt.datetime(2026, 12, 21, 10, 0, 0, 123456, tzinfo=dt.UTC)


def by(event: str, **kw: Any) -> dict[str, Any]:
    return next(p for p in CAPTURE if p["hook_event_name"] == event and all(p.get(k) == v for k, v in kw.items()))


def test_common_fields_and_ts_format() -> None:
    ev = hook.build_event(by("SessionStart"), NOW)
    assert ev["v"] == 1 and ev["pool"] == "claude" and ev["ts"] == "2026-12-21T10:00:00.123Z"
    assert len(ev["event_id"]) == 32 and ev["event"] == "SessionStart"
    assert ev["uid"] == hook._uid() and (WIN or ev["uid"] == os.getuid()) and isinstance(ev["host"], str) and isinstance(ev["user"], str)
    assert ev["session_id"] == "29990628-e068-481a-9d88-69b6045e0e96"
    assert ev["agent_id"] is None and ev["input"] is None and ev["output"] is None
    assert ev["meta"] == {"source": "startup"}
    assert hook.build_event(by("SessionStart"), NOW)["event_id"] != ev["event_id"]


def test_source_tool_default_and_override() -> None:
    p = by("SessionStart")
    assert hook.build_event(p, NOW)["source_tool"] == "claude-code"
    assert hook.build_event(p, NOW, "codex")["source_tool"] == "codex"
    assert hook.build_event(p, NOW, "opencode")["source_tool"] == "opencode"
    assert hook.build_event(p, NOW, "evil\ntool")["source_tool"] == "unknown"
    assert hook.build_event(p, NOW, "")["source_tool"] == "unknown"


def test_source_tool_cli_arg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    monkeypatch.setenv("AGENT_EVENTS_DIR", str(tmp_path))
    line = json.dumps(by("SessionStart")).encode()
    for argv, want in (
        ([], "claude-code"),
        (["--source-tool", "codex"], "codex"),
        (["--source-tool=opencode"], "opencode"),
        (["--source-tool", "bogus"], "unknown"),
        (["--source-tool"], "claude-code"),
        (["--other", "x"], "claude-code"),
    ):
        monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": io.BytesIO(line)})())
        for f in tmp_path.glob("events-*.jsonl"):
            f.unlink()
        assert hook.main(argv) == 0
        got = [json.loads(x) for f in tmp_path.glob("events-*.jsonl") for x in f.read_text(encoding="utf-8").splitlines()]
        assert [e["source_tool"] for e in got] == [want], argv


def test_main_vs_subagent_fields() -> None:
    main = hook.build_event(by("PreToolUse", tool_name="Agent", agent_id=None), NOW)
    assert main["agent_id"] is None and main["agent_type"] is None and main["model"] == "claude-haiku-5-5"
    assert main["tool_name"] == "Agent" and main["tool_use_id"].startswith("toolu_") and main["prompt_id"]
    sub = hook.build_event(by("PreToolUse", tool_name="Bash"), NOW)
    assert sub["agent_id"] == "a98db1a29e9960ea8" and sub["agent_type"] == "worker-haiku"
    assert json.loads(sub["input"])["command"] == "echo nested-ok"


def test_agent_meta_pre_and_post() -> None:
    pre = hook.build_event(by("PreToolUse", tool_name="Agent"), NOW)
    assert pre["meta"]["description"] == "Nested worker-haiku echo test"
    assert pre["meta"]["subagent_type"] == "worker-haiku"
    assert pre["meta"]["prompt_head"].startswith("Use the Agent tool")
    post = hook.build_event(by("PostToolUse", tool_name="Agent", agent_id=None), NOW)
    m = post["meta"]
    assert m["child_agent_id"] == "a0cd39de946df38f3" and m["child_status"] == "async_launched"
    assert m["resolved_model"] == "claude-haiku-5-5" and m["duration_ms"] == 5
    assert "agentId" in post["output"]


def test_subagent_start_stop_and_session_end() -> None:
    start = hook.build_event(by("SubagentStart", agent_id="a0cd39de946df38f3"), NOW)
    assert start["agent_id"] == "a0cd39de946df38f3" and start["agent_type"] == "worker-haiku" and start["input"] is None
    stop = hook.build_event(by("SubagentStop", agent_id="a98db1a29e9960ea8"), NOW)
    assert stop["output"] == "nested-ok" or "nested-ok" in stop["output"]
    end = hook.build_event(by("SessionEnd"), NOW)
    assert end["meta"] == {"reason": "other"}
    st = hook.build_event(by("Stop"), NOW)
    assert st["output"].startswith("Subagent")


def test_prompt_and_failure_sources() -> None:
    up = hook.build_event(by("UserPromptSubmit"), NOW)
    assert up["input"].startswith("Use the Agent tool") and up["output"] is None
    fail = hook.build_event(
        {"hook_event_name": "PostToolUseFailure", "session_id": "s", "tool_name": "Bash", "tool_input": {"command": "x"}, "error": "boom"},
        NOW,
    )
    assert fail["output"] == "boom" and json.loads(fail["input"]) == {"command": "x"}


def test_redaction_applied_and_unknown_keys_dropped() -> None:
    p = {
        "hook_event_name": "PreToolUse",
        "session_id": "s",
        "tool_name": "Bash",
        "tool_input": {"command": "curl -H 'Authorization: Bearer abc123xyz' x", "api_key": "k1"},
        "evil_extra": "do-not-forward",
        "env": {"PATH": "x"},
    }
    ev = hook.build_event(p, NOW)
    blob = json.dumps(ev)
    assert "abc123xyz" not in blob and "k1" not in blob and "do-not-forward" not in blob and "evil_extra" not in blob
    assert "[REDACTED]" in ev["input"]


def test_truncation_fields_and_8kb_cap() -> None:
    big = "é" * 5000
    p = {"hook_event_name": "PostToolUse", "session_id": "s", "tool_name": "Bash", "tool_input": {"c": big}, "tool_response": {"o": big}}
    ev = hook.build_event(p, NOW)
    assert ev["truncated"] is True and ev["orig_len"]["input"] > 2048 and len(ev["sha256"]["input"]) == 64
    assert ev["orig_len"]["output"] > 2048 and len(ev["sha256"]["output"]) == 64
    line = hook.encode(ev)
    assert len(line) <= 8192 and line.endswith(b"\n") and line.count(b"\n") == 1
    ev2 = hook.build_event({**p, "cwd": "c" * 9000}, NOW)
    assert len(hook.encode(ev2)) <= 8192


def test_garbage_payload_returns_none() -> None:
    for bad in (b"", b"not json", b"[1,2]", b'"s"', b"{}", b'{"hook_event_name": 5}'):
        assert hook.parse(bad) is None


@pytest.mark.skipif(WIN, reason="one fixed spool dir on Windows, covered by test_windows.test_defaults")
def test_spool_dir_selection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    var = tmp_path / "var"
    monkeypatch.setattr(hook, "VAR_BASE", str(var))
    home = str(tmp_path / "home")
    assert hook.spool_dir({"AGENT_EVENTS_DIR": "/x/y"}, "bob", home) == "/x/y"
    assert hook.spool_dir({}, "bob", home) == f"{home}/.local/state/agent-events"
    (var / "bob").mkdir(parents=True)
    assert hook.spool_dir({}, "bob", home) == str(var / "bob")
    (var / "bob").chmod(0o500)
    try:
        assert hook.spool_dir({}, "bob", home) == f"{home}/.local/state/agent-events"
    finally:
        (var / "bob").chmod(0o700)


def test_append_creates_dir_0700_file_0640_and_appends(tmp_path: Path) -> None:
    d = tmp_path / "a" / "b"
    assert hook.append(str(d), b'{"x":1}\n', NOW) is True
    assert hook.append(str(d), b'{"x":2}\n', NOW) is True
    f = d / "events-20261221.jsonl"
    assert f.read_bytes() == b'{"x":1}\n{"x":2}\n'
    assert WIN or stat.S_IMODE(f.stat().st_mode) == 0o640 and stat.S_IMODE(d.stat().st_mode) == 0o700


@pytest.mark.skipif(WIN, reason="no umask or group bits on Windows; the folder DACL is covered by test_windows")
def test_append_forces_group_read_despite_umask(tmp_path: Path) -> None:
    old = os.umask(0o077)
    try:
        assert hook.append(str(tmp_path / "d"), b"{}\n", NOW) is True
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "d" / "events-20261221.jsonl").stat().st_mode) == 0o640


def test_meta_masks_full_string_before_truncating() -> None:
    secret = "sk-abcdefgh12345678"
    p = {
        "hook_event_name": "PreToolUse",
        "tool_name": "Agent",
        "tool_input": {"prompt": "x" * 195 + secret, "description": "d" * 195 + secret},
    }
    meta = hook.build_event(p, NOW)["meta"]
    for k in ("prompt_head", "description"):
        assert "sk-" not in meta[k] and len(meta[k]) <= 200, (k, meta[k])


def test_read_payload_cap_and_drain() -> None:
    import io

    assert hook.MAX_STDIN == 16 << 20
    small, over = hook.read_payload(io.BytesIO(b"x" * 100), 64)
    assert (len(small), over) == (64, True)
    whole, over = hook.read_payload(io.BytesIO(b"x" * 64), 64)
    assert (len(whole), over) == (64, False)


def test_oversize_payload_head_fields() -> None:
    head = (
        b'{"session_id":"S9","hook_event_name":"PostToolUse","tool_name":"Bash","tool_use_id":"T9","agent_id":"A9","tool_response":"'
        + b"z" * 100
    )
    p = hook.head_payload(head)
    assert p == {"session_id": "S9", "hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_use_id": "T9", "agent_id": "A9"}
    assert hook.head_payload(b"garbage") is None


def _touch(p: Path, size: int, day: dt.datetime) -> None:
    p.write_bytes(b"x" * size)
    os.utime(p, (day.timestamp(), day.timestamp()))


def test_rotation_deletes_old_files_when_new_day_starts(tmp_path: Path) -> None:
    for n in ("20261217", "20261218", "20261219", "20261220"):
        _touch(tmp_path / f"events-{n}.jsonl", 10, NOW)
    (tmp_path / "other.txt").write_text("keep")
    hook.append(str(tmp_path), b"{}\n", NOW)
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["events-20261218.jsonl", "events-20261219.jsonl", "events-20261220.jsonl", "events-20261221.jsonl", "other.txt"]
    # same-day append does not rotate again
    _touch(tmp_path / "events-20261201.jsonl", 10, NOW)
    hook.append(str(tmp_path), b"{}\n", NOW)
    assert (tmp_path / "events-20261201.jsonl").exists()


def test_rotation_size_cap_and_today_file_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook, "MAX_DIR_BYTES", 100)
    monkeypatch.setattr(hook, "MAX_FILE_BYTES", 50)
    _touch(tmp_path / "events-20261219.jsonl", 60, NOW)
    _touch(tmp_path / "events-20261220.jsonl", 60, NOW)
    hook.append(str(tmp_path), b"{}\n", NOW)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["events-20261220.jsonl", "events-20261221.jsonl"]
    today = tmp_path / "events-20261221.jsonl"
    today.write_bytes(b"y" * 51)
    assert hook.append(str(tmp_path), b'{"drop":1}\n', NOW) is False
    assert today.read_bytes() == b"y" * 51


@pytest.mark.skipif(WIN, reason="fakes a POSIX uid; owners are SIDs on Windows")
def test_rotation_skips_files_of_other_uid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _touch(tmp_path / "events-20261201.jsonl", 10, NOW)
    other = os.getuid() + 1
    monkeypatch.setattr(hook.os, "getuid", lambda: other)
    hook.append(str(tmp_path), b"{}\n", NOW)
    assert (tmp_path / "events-20261201.jsonl").exists()


# ---- subprocess: standalone copy under the system interpreter -------------

INTERPRETERS = [i for i in (PY311, sys.executable) if os.path.exists(i)]


@pytest.fixture
def installed(tmp_path: Path) -> Path:
    d = tmp_path / "lib"
    d.mkdir()
    for n in ("hook.py", "redact.py", "roster.py", "_win.py"):
        if (OBS / n).exists():
            shutil.copy(OBS / n, d / n)
    return d


def run_hook(py: str, installed: Path, stdin: bytes, env_dir: str | None, cwd: Path) -> tuple[subprocess.CompletedProcess[bytes], float]:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(cwd)}
    if WIN:  # Python cannot start without it
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    if env_dir is not None:
        env["AGENT_EVENTS_DIR"] = env_dir
    t = time.perf_counter()
    r = subprocess.run([py, "-s", "-P", str(installed / "hook.py")], input=stdin, capture_output=True, env=env, cwd=cwd, timeout=10)
    return r, time.perf_counter() - t


@pytest.mark.parametrize("py", INTERPRETERS)
def test_subprocess_spools_capture_no_stdout(py: str, installed: Path, tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    elapsed = []
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        r, dt_s = run_hook(py, installed, line.encode(), str(spool), tmp_path)
        assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
        elapsed.append(dt_s)
    lines = [json.loads(x) for f in spool.glob("events-*.jsonl") for x in f.read_text(encoding="utf-8").splitlines()]
    assert [e["event"] for e in lines] == [p["hook_event_name"] for p in CAPTURE]
    assert max(elapsed) < 2.0, elapsed  # generous: slow disks / loaded CI


@pytest.mark.parametrize("py", INTERPRETERS)
def test_subprocess_garbage_and_unwritable_exit_zero_silent(py: str, installed: Path, tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    for junk in (b"", b"\xff\xfe garbage", b"{" * 1000, b"[1]", b"null", b"x" * (2 << 20)):
        r, _ = run_hook(py, installed, junk, str(spool), tmp_path)
        assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    assert not list(spool.glob("events-*")) if spool.exists() else True
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        good = FIXTURE.read_text(encoding="utf-8").splitlines()[0].encode()
        for target in (str(ro / "sub"), "/proc/nope/x", str(ro)):
            r, _ = run_hook(py, installed, good, target, tmp_path)
            assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    finally:
        ro.chmod(0o700)


@pytest.mark.parametrize("py", INTERPRETERS)
def test_subprocess_missing_sibling_still_silent_exit_zero(py: str, tmp_path: Path) -> None:
    d = tmp_path / "lib"
    d.mkdir()
    shutil.copy(OBS / "hook.py", d / "hook.py")  # redact.py intentionally absent
    r, _ = run_hook(py, d, b"{}", str(tmp_path / "s"), tmp_path)
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""


@pytest.mark.parametrize("py", INTERPRETERS)
def test_subprocess_oversize_stdin_emits_metadata_only_event(py: str, installed: Path, tmp_path: Path) -> None:
    spool = tmp_path / "spool"
    body = (
        b'{"session_id":"S1","hook_event_name":"PostToolUse","tool_name":"Bash","tool_use_id":"T1","tool_response":"'
        + b"q" * ((16 << 20) + 5000)
        + b'"}'
    )
    r, _ = run_hook(py, installed, body, str(spool), tmp_path)
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    (ev,) = [json.loads(x) for f in spool.glob("events-*.jsonl") for x in f.read_text(encoding="utf-8").splitlines()]
    assert ev["event"] == "PostToolUse" and ev["session_id"] == "S1" and ev["tool_name"] == "Bash" and ev["tool_use_id"] == "T1"
    assert ev["truncated"] is True and ev["input"] is None and ev["output"] is None


@pytest.mark.parametrize("py", INTERPRETERS)
def test_subprocess_stdlib_not_shadowed_by_install_dir(py: str, installed: Path, tmp_path: Path) -> None:
    (installed / "hashlib.py").write_text("raise ImportError('shadowed')\n")
    spool = tmp_path / "spool"
    good = FIXTURE.read_text(encoding="utf-8").splitlines()[0].encode()
    r, _ = run_hook(py, installed, good, str(spool), tmp_path)
    assert r.returncode == 0 and r.stdout == b"" and r.stderr == b""
    assert len(list(spool.glob("events-*.jsonl"))) == 1
