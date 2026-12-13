"""Unit tests for agent_system.core.events (runtime-truth Slice 1)."""

from __future__ import annotations

import io
import json
import sys

import pytest

from agent_system.core import events


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(events.ENV_FLAG, "1")


def _lines(captured: str) -> list[dict[str, object]]:
    return [json.loads(line) for line in captured.splitlines() if line]


def test_flag_off_writes_nothing(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv(events.ENV_FLAG, raising=False)
    events.emit("tool_error", "boom", error="x")
    out, err = capfd.readouterr()
    assert out == "" and err == ""


@pytest.mark.parametrize("value", ["0", "true", "yes", "", "01"])
def test_only_exact_one_enables(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], value: str) -> None:
    monkeypatch.setenv(events.ENV_FLAG, value)
    assert events.enabled() is False
    events.emit("tool_error", "boom")
    assert capfd.readouterr() == ("", "")


def test_flag_is_read_per_call(monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv(events.ENV_FLAG, raising=False)
    events.emit("tool_error", "off")
    monkeypatch.setenv(events.ENV_FLAG, "1")
    events.emit("tool_error", "on")
    out, err = capfd.readouterr()
    assert out == ""
    assert [r["message"] for r in _lines(err)] == ["on"]


def test_enabled_writes_one_json_line_to_stderr(on: None, capfd: pytest.CaptureFixture[str]) -> None:
    events.emit("budget_violation", "output over budget", tool="t", raw_bytes=9000, budget=4096, ok=True)
    out, err = capfd.readouterr()
    assert out == ""
    assert err.count("\n") == 1
    (record,) = _lines(err)
    assert record == {
        "kind": "budget_violation",
        "correlation_id": None,
        "message": "output over budget",
        "tool": "t",
        "raw_bytes": 9000,
        "budget": 4096,
        "ok": True,
    }


def test_correlation_bound_and_reset(on: None, capfd: pytest.CaptureFixture[str]) -> None:
    cid = events.new_correlation_id()
    assert len(cid) == 32 and cid != events.new_correlation_id()
    token = events.bind_correlation(cid)
    events.emit("tool_error", "in request")
    events.reset_correlation(token)
    events.emit("tool_error", "after request")
    records = _lines(capfd.readouterr().err)
    assert [r["correlation_id"] for r in records] == [cid, None]


def test_unknown_kind_dropped_and_counted(on: None, capfd: pytest.CaptureFixture[str]) -> None:
    before = events.dropped_count()
    events.emit("not_a_kind", "x")  # must not raise
    assert events.dropped_count() == before + 1
    assert capfd.readouterr() == ("", "")


def test_unformattable_field_yields_one_event_with_placeholder(on: None, capfd: pytest.CaptureFixture[str]) -> None:
    class Bad:
        def __str__(self) -> str:
            raise RuntimeError("no str")

    before = events.dropped_count()
    events.emit("tool_error", "boom", error=Bad(), tool="t")
    records = _lines(capfd.readouterr().err)
    assert len(records) == 1
    assert records[0]["error"] == "<unformattable: Bad>"
    assert records[0]["tool"] == "t"
    assert events.dropped_count() == before


def test_unformattable_message_yields_placeholder(on: None, capfd: pytest.CaptureFixture[str]) -> None:
    class Bad:
        def __str__(self) -> str:
            raise ValueError("no str")

    events.emit("tool_error", Bad())
    (record,) = _lines(capfd.readouterr().err)
    assert record["message"] == "<unformattable: Bad>"


def test_closed_stderr_dropped_without_stdout(on: None, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    closed = io.StringIO()
    closed.close()
    monkeypatch.setattr(sys, "stderr", closed)
    before = events.dropped_count()
    events.emit("tool_error", "boom")  # must not raise
    assert events.dropped_count() == before + 1
    assert capfd.readouterr().out == ""


def test_none_stderr_dropped_without_stdout(on: None, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "stderr", None)
    before = events.dropped_count()
    events.emit("tool_error", "boom")  # must not raise
    assert events.dropped_count() == before + 1
    assert capfd.readouterr().out == ""


def test_non_int_values_are_strings(on: None, capfd: pytest.CaptureFixture[str]) -> None:
    events.emit("session_accounting_failed", "x", value=1.5, items=[1, 2])
    (record,) = _lines(capfd.readouterr().err)
    assert record["value"] == "1.5"
    assert record["items"] == "[1, 2]"


class _RaisingStream:
    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def write(self, _text: str) -> int:
        raise self._exc

    def flush(self) -> None:
        return None


@pytest.mark.parametrize("exc", [BrokenPipeError("pipe gone"), OSError(5, "io error")])
def test_failing_stderr_write_is_dropped_and_counted(
    on: None, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str], exc: OSError
) -> None:
    monkeypatch.setattr(sys, "stderr", _RaisingStream(exc))
    before = events.dropped_count()
    events.emit("tool_error", "boom")  # must not raise
    assert events.dropped_count() == before + 1
    assert capfd.readouterr() == ("", "")


def test_keyboard_interrupt_from_stderr_propagates(on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "stderr", _RaisingStream(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        events.emit("tool_error", "boom")
