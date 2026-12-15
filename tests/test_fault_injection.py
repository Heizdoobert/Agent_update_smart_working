"""Fault injection for the MCP runtime: raising telemetry and broken stdout (runtime-truth Slice 4).

Two faults are covered here (Slice 4; the flag-on event and the stderr guard were added in the Slice 4 fixup):

- telemetry sink raises during ``dispatch`` (``agent_system/mcp/tools.py``, the
  best-effort ``record_mcp_dispatch`` call);
- stdout write fails during the response write in ``run_stdio``
  (``agent_system/mcp/server.py``, the ``except Exception`` around the loop body).

Covered elsewhere and linked, not duplicated:
- handler raise -> ``isError: true`` result and loop survival:
  ``tests/test_mcp_server.py:402`` and ``:464``;
- SQLite locked -> bounded retry: ``tests/test_integration_boundaries.py:199``;
- oversize output shaped to budget: ``tests/test_mcp_tools.py:63`` and ``:979``.

Flag on or off, a fault must never change the JSON-RPC response bytes or let the
stdio loop exit. Events are only asserted where the plan defines them.
"""

from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_system.core import events
from agent_system.mcp.server import MCPServer

REPO_ROOT = Path(__file__).resolve().parent.parent
CHILD_TIMEOUT = 120  # seconds; a hang fails the test instead of blocking the suite
LOOP_LOG = "Unexpected error in MCP stdio loop: "

CALL_1 = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"agent_critic","arguments":{}}}\n'
CALL_2 = '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"agent_critic","arguments":{}}}\n'
PING_1 = '{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
PING_2 = '{"jsonrpc":"2.0","id":2,"method":"ping"}\n'


@pytest.fixture(autouse=True)
def _isolate_default_db(tmp_path, monkeypatch):
    """Pin the default SQLite store to tmp_path (same convention as tests/test_mcp_server.py)."""
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))


@pytest.fixture(params=[None, "1"], ids=["flag-off", "flag-on"])
def events_flag(request, monkeypatch):
    if request.param is None:
        monkeypatch.delenv(events.ENV_FLAG, raising=False)
    else:
        monkeypatch.setenv(events.ENV_FLAG, request.param)
    return request.param


class _RaisingTelemetry:
    """Telemetry sink that fails on every dispatch."""

    def record_mcp_dispatch(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("telemetry sink is down")


class _SilentTelemetry:
    """Telemetry sink that works; used as the reference for response bytes."""

    def record_mcp_dispatch(self, *args: Any, **kwargs: Any) -> None:
        return None


def _server_with_critic(tmp_path: Path, stdin_text: str, telemetry: Any) -> tuple[MCPServer, io.StringIO, io.StringIO]:
    out, err = io.StringIO(), io.StringIO()
    server = MCPServer(root_path=tmp_path, stdin=io.StringIO(stdin_text), stdout=out, stderr=err)
    server.tools._telemetry = telemetry
    # Instance attribute shadows the `_tool_agent_critic` method; dispatch looks the handler up by name.
    server.tools._tool_agent_critic = lambda args: "critic-ok"
    return server, out, err


# --- Fault 1: telemetry raises -------------------------------------------------


def test_raising_telemetry_keeps_tools_call_response_valid(tmp_path, events_flag):
    before = events.dropped_count()
    server, out, err = _server_with_critic(tmp_path, CALL_1 + CALL_2, _RaisingTelemetry())

    server.run_stdio()

    lines = out.getvalue().splitlines()
    # Exactly one JSON-RPC response per request: no stdout pollution, and the loop reached request 2.
    assert len(lines) == 2
    first, second = (json.loads(line) for line in lines)
    assert first == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": "critic-ok"}], "isError": False},
    }
    assert second["jsonrpc"] == "2.0" and second["id"] == 2 and second["result"]["isError"] is False
    # The telemetry swallow emits no event (plan: telemetry is best-effort and out of the event surface),
    # so nothing is counted as dropped and no event line reaches stderr.
    assert events.dropped_count() == before
    assert '"kind"' not in err.getvalue()


def test_raising_telemetry_response_bytes_equal_working_telemetry(tmp_path, events_flag):
    raising, raising_out, _ = _server_with_critic(tmp_path, CALL_1, _RaisingTelemetry())
    working, working_out, _ = _server_with_critic(tmp_path, CALL_1, _SilentTelemetry())

    raising.run_stdio()
    working.run_stdio()

    assert raising_out.getvalue() == working_out.getvalue()


# --- Fault 2: broken stdout during the response write --------------------------


class _FailingStdout:
    """Stdout whose every write fails with the given exception (broken pipe, closed stream)."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.attempts = 0

    def write(self, text: str) -> int:
        self.attempts += 1
        raise self.exc

    def flush(self) -> None:
        return None


_STDOUT_FAULTS = [
    pytest.param(BrokenPipeError(32, "Broken pipe"), id="broken-pipe"),
    pytest.param(OSError(9, "Bad file descriptor"), id="oserror"),
    pytest.param(ValueError("I/O operation on closed file"), id="closed-stream"),
]


@pytest.mark.parametrize("fault", _STDOUT_FAULTS)
def test_broken_stdout_does_not_escape_run_stdio(fault, events_flag):
    stdout = _FailingStdout(fault)
    err = io.StringIO()
    server = MCPServer(stdin=io.StringIO(PING_1 + PING_2), stdout=stdout, stderr=err)

    # Must return normally: nothing propagates out of run_stdio.
    server.run_stdio()

    # The loop kept reading and attempted the response for the second request too.
    assert stdout.attempts == 2
    # Base policy (plan "Containment", stdio row): the failure is logged to stderr and the loop continues.
    assert err.getvalue().count(f"{LOOP_LOG}{fault}\n") == 2


def test_broken_stdout_flag_on_emits_classified_correlated_event(monkeypatch, capsys):
    monkeypatch.setenv(events.ENV_FLAG, "1")
    err = io.StringIO()
    server = MCPServer(stdin=io.StringIO(PING_1), stdout=_FailingStdout(BrokenPipeError(32, "Broken pipe")), stderr=err)

    server.run_stdio()

    # Events go to sys.stderr (core/events.py); the plain log line goes to the injected stderr.
    event_lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    assert event_lines, "no classified event line on stderr"
    assert event_lines[0]["kind"] == "stdio_write_failed"
    assert event_lines[0]["correlation_id"] is not None
    assert err.getvalue().count(f"{LOOP_LOG}[Errno 32] Broken pipe\n") == 1


class _FailingStderr:
    """Stderr whose every write fails (closed or EIO), used together with a failing stdout."""

    def write(self, text: str) -> int:
        raise OSError(5, "Input/output error")

    def flush(self) -> None:
        raise OSError(5, "Input/output error")


@pytest.mark.parametrize("flag", [None, "1"], ids=["flag-off", "flag-on"])
def test_stdout_and_stderr_both_failing_keeps_loop_running(monkeypatch, flag, capsys):
    # Approved behavior change (Slice 4 F4): a failing stderr log no longer escapes run_stdio.
    if flag is None:
        monkeypatch.delenv(events.ENV_FLAG, raising=False)
    else:
        monkeypatch.setenv(events.ENV_FLAG, flag)
    stdout = _FailingStdout(BrokenPipeError(32, "Broken pipe"))
    server = MCPServer(stdin=io.StringIO(PING_1 + PING_2 + PING_1), stdout=stdout, stderr=_FailingStderr())

    server.run_stdio()

    assert stdout.attempts == 3


# --- Fault 2 over a real OS pipe (POSIX only) ----------------------------------

# The child stops the loop with os._exit after run_stdio returns. Without it, the interpreter's
# shutdown flush of the still-broken sys.stdout exits with rc 120 (observed at base; not a loop fault).
_CHILD = (
    "import sys\n"
    "import os\n"
    "from agent_system.mcp.server import MCPServer\n"
    "MCPServer(root_path=sys.argv[1]).run_stdio()\n"
    "os._exit(0)\n"
)


def _kill_group(proc: subprocess.Popen) -> None:
    """SIGKILL the child's process group and reap it (pattern from tests/test_deep_fuzz.py)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=10)


@pytest.mark.skipif(os.name != "posix", reason="closed-read-end pipe semantics (EPIPE) are POSIX-only")
@pytest.mark.parametrize("flag", ["0", "1"], ids=["flag-off", "flag-on"])
def test_broken_pipe_on_real_stdout_is_contained_in_child(tmp_path, flag):
    (tmp_path / "db").mkdir()
    env = dict(
        os.environ,
        AGENT_SYSTEM_NO_EMBED="1",
        AGENT_SYSTEM_DB_DIR=str(tmp_path / "db"),
        **{events.ENV_FLAG: flag},
    )
    # Real pipe with no reader: the child's stdout writes fail with EPIPE.
    read_fd, write_fd = os.pipe()
    os.close(read_fd)
    try:
        proc = subprocess.Popen(
            [sys.executable, "-c", _CHILD, str(tmp_path)],
            stdin=subprocess.PIPE,
            stdout=write_fd,
            stderr=subprocess.PIPE,
            env=env,
            cwd=str(REPO_ROOT),
            start_new_session=True,
        )
    finally:
        os.close(write_fd)
    try:
        _, err = proc.communicate(input=(PING_1 + PING_2).encode("utf-8"), timeout=CHILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        pytest.fail("stdio child hung after broken stdout; reaped")

    text = err.decode("utf-8", errors="replace")
    assert proc.returncode == 0, text
    assert "Traceback" not in text, text
    assert text.count(f"{LOOP_LOG}[Errno 32] Broken pipe") == 2


# --- Slice 4 evaluator conditions (test-only) ----------------------------------


def test_broken_stdout_flag_off_emits_no_event_line(monkeypatch, capsys):
    # Flag off: no classified event may reach stderr (kills a mutant that prints events unconditionally).
    monkeypatch.delenv(events.ENV_FLAG, raising=False)
    server = MCPServer(stdin=io.StringIO(PING_1), stdout=_FailingStdout(BrokenPipeError(32, "Broken pipe")), stderr=io.StringIO())

    server.run_stdio()

    for line in capsys.readouterr().err.splitlines():
        if line.startswith("{"):
            assert "kind" not in json.loads(line), line


def test_broken_stdout_flag_on_does_not_leak_correlation(monkeypatch):
    # Flag on: the correlation id bound for the failed write must be reset before run_stdio returns.
    monkeypatch.setenv(events.ENV_FLAG, "1")
    server = MCPServer(stdin=io.StringIO(PING_1 + PING_2), stdout=_FailingStdout(BrokenPipeError(32, "Broken pipe")), stderr=io.StringIO())

    server.run_stdio()

    assert events._correlation.get() is None


def test_mid_write_flag_flip_emits_stdio_write_failed(monkeypatch, capsys):
    # Pins current behavior (Evaluator C6): the flag is read at write-failure time, not at write start.
    # Flag off when the write begins; the stub turns it on just before raising, so the failure path sees it on.
    monkeypatch.delenv(events.ENV_FLAG, raising=False)

    class _FlipOnWriteStdout(_FailingStdout):
        def write(self, text: str) -> int:
            monkeypatch.setenv(events.ENV_FLAG, "1")
            return super().write(text)

    stdout = _FlipOnWriteStdout(BrokenPipeError(32, "Broken pipe"))
    server = MCPServer(stdin=io.StringIO(PING_1), stdout=stdout, stderr=io.StringIO())

    server.run_stdio()

    assert stdout.attempts == 1
    event_lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    assert len(event_lines) == 1, event_lines
    assert event_lines[0]["kind"] == "stdio_write_failed"
    assert event_lines[0]["correlation_id"] is not None


def test_log_propagates_non_oserror_from_stderr(tmp_path):
    # _log only swallows OSError/ValueError; any other failure of the stderr write must propagate.
    class _RuntimeErrorStderr:
        def write(self, text: str) -> int:
            raise RuntimeError("stderr exploded")

        def flush(self) -> None:
            return None

    server = MCPServer(root_path=tmp_path, stdin=io.StringIO(""), stdout=io.StringIO(), stderr=_RuntimeErrorStderr())

    with pytest.raises(RuntimeError, match="stderr exploded"):
        server._log("probe")
