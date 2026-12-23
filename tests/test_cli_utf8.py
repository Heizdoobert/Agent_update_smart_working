"""Console entry points write UTF-8 on Windows, whatever the code page of the pipe."""

from __future__ import annotations

import argparse
import io
import json
import sys

import pytest

from agent_system.cli.main import main
from agent_system.memory import approved
from agent_system.observe import forwarder

TEXT = "\u1ea1"  # not in cp1252


def _cp1252_streams(monkeypatch, platform):
    out, err = (io.TextIOWrapper(io.BytesIO(), encoding="cp1252") for _ in range(2))
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    return out, err


def _written(stream):
    stream.flush()
    return stream.buffer.getvalue().decode("utf-8")


def test_cli_writes_utf8_on_windows(monkeypatch):
    out, err = _cp1252_streams(monkeypatch, "win32")
    with pytest.raises(SystemExit):
        main(["--version"])
    print(TEXT)
    print(TEXT, file=sys.stderr)
    assert TEXT in _written(out)
    assert TEXT in _written(err)


def test_approved_search_writes_utf8_on_windows(monkeypatch, tmp_path):
    out, _ = _cp1252_streams(monkeypatch, "win32")
    monkeypatch.setattr(approved, "approved_search", lambda *a: [])
    monkeypatch.setattr(approved, "asdict", dict)
    approved.main(["--query", "q", "--approved", str(tmp_path / "db")])
    print(TEXT)
    assert TEXT in _written(out)


def test_forwarder_dry_run_writes_utf8_on_windows(monkeypatch):
    out, _ = _cp1252_streams(monkeypatch, "win32")
    monkeypatch.setattr(forwarder, "cycle", lambda *a: (print(json.dumps(TEXT, ensure_ascii=False)) or True, 0))
    # both pick Windows paths from the faked platform, and _win is not imported elsewhere
    monkeypatch.setattr(forwarder, "parse_args", lambda argv: argparse.Namespace(dry_run=True, once=False, state=""))
    monkeypatch.setattr(forwarder, "load_state", lambda path: {})
    assert forwarder.main([]) == 0
    assert TEXT in _written(out)


def test_other_platforms_keep_their_encoding(monkeypatch):
    out, err = _cp1252_streams(monkeypatch, "linux")
    with pytest.raises(SystemExit):
        main(["--version"])
    assert (out.encoding, err.encoding) == ("cp1252", "cp1252")
