"""Replay determinism for the MCP runtime (runtime-truth Slice 5, tests only).

Replays the four ``"mcp"`` entries of ``tests/fuzz_corpus/deep_cases.json`` plus a
fixed ``tools/call`` list in-process, twice. Each run uses a fresh run directory
(DB dir and root), a fresh ``MCPServer``, and ``clear_skill_cache()`` first, since
``_SKILL_REGISTRY_CACHE`` is module-global (contract R1). The two runs must be
byte-identical after ``_normalize``, the only normalizer in this file.

Normalized, and nothing else: the server version (``<VERSION>``), per-run paths
(``<RUN>``), item ids ``ins-<12 hex>`` (``<ID>``), uuids in dashed or 32-hex form
including event correlation ids (``<UUID>``), ISO-8601 timestamps
(``<TIMESTAMP>``), and ``duration_ms`` values (``<DURATION>``).
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path
from typing import Any

import pytest

from agent_system import __version__
from agent_system.mcp import tools as mcp_tools
from agent_system.mcp.server import MCPServer

CORPUS = Path(__file__).parent / "fuzz_corpus" / "deep_cases.json"

_NORMALIZERS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"ins-[0-9a-f]{12}"), "ins-<ID>"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<UUID>"),
    (re.compile(r"\b[0-9a-f]{32}\b"), "<UUID>"),
    (re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?"), "<TIMESTAMP>"),
    (re.compile(r'"duration_ms": \d+(?:\.\d+)?'), '"duration_ms": <DURATION>'),
)


def _normalize(text: str, run_dir: Path) -> str:
    """The single explicit normalizer. Replaces declared volatile values only."""
    text = text.replace(f'"version": "{__version__}"', '"version": "<VERSION>"')
    for candidate in {str(run_dir), str(run_dir.resolve())}:
        text = text.replace(candidate, "<RUN>")
    for pattern, token in _NORMALIZERS:
        text = pattern.sub(token, text)
    return text


def _rpc(req_id: int, method: str, params: dict[str, Any]) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})


def _call(req_id: int, name: str, arguments: dict[str, Any]) -> str:
    return _rpc(req_id, "tools/call", {"name": name, "arguments": arguments})


FIXED_REQUESTS: tuple[str, ...] = (
    _rpc(101, "initialize", {}),
    _rpc(102, "tools/list", {}),
    _rpc(103, "ping", {}),
    _call(104, "agent_memory_index", {"text": "replay probe alpha", "task_id": "replay", "issue_key": "R-1"}),
    _call(105, "agent_memory_index", {"text": "replay probe beta", "task_id": "replay"}),
    _call(106, "agent_memory_search", {"query": "replay probe"}),
    _call(107, "no_such_tool", {}),  # flag on: one tool_error event
)


def _corpus_mcp_texts() -> list[str]:
    cases = json.loads(CORPUS.read_text(encoding="utf-8"))["mcp"]
    assert len(cases) == 4, "deep_cases.json mcp corpus changed size; update this test deliberately"
    return [case["text"] for case in cases]


def _replay(run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """One fresh in-process run. Returns normalized responses, one per request."""
    root = run_dir / "root"
    root.mkdir(parents=True)
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(run_dir / "db"))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    mcp_tools.clear_skill_cache()
    server = MCPServer(root_path=root.resolve(), stderr=io.StringIO())
    out: list[str] = []
    for line in [*_corpus_mcp_texts(), *FIXED_REQUESTS]:
        response = server.handle_message(line)
        out.append(_normalize("<none>" if response is None else response, run_dir))
    return out


def _replay_events(run_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Flag-on run. Returns normalized event lines from sys.stderr, in emission order."""
    capsys.readouterr()
    _replay(run_dir, monkeypatch)
    err = capsys.readouterr().err
    return [_normalize(line, run_dir) for line in err.splitlines() if line.startswith("{")]


def test_replay_flag_off_is_byte_identical(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_EVENTS", raising=False)
    first = _replay(tmp_path / "first", monkeypatch)
    second = _replay(tmp_path / "second", monkeypatch)
    assert len(first) == 4 + len(FIXED_REQUESTS)
    assert first == second


def test_replay_flag_on_events_are_identical(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_EVENTS", "1")
    first = _replay_events(tmp_path / "first", monkeypatch, capsys)
    second = _replay_events(tmp_path / "second", monkeypatch, capsys)
    assert [json.loads(line)["kind"] for line in first] == [json.loads(line)["kind"] for line in second]
    assert first == second
    kinds = [json.loads(line)["kind"] for line in first]
    assert kinds == ["tool_error"], f"expected exactly the unknown-tool event, got {kinds}"
    assert json.loads(first[0])["correlation_id"] == "<UUID>"


def test_flag_on_responses_match_flag_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_EVENTS", raising=False)
    off = _replay(tmp_path / "off", monkeypatch)
    monkeypatch.setenv("AGENT_SYSTEM_EVENTS", "1")
    on = _replay(tmp_path / "on", monkeypatch)
    capsys.readouterr()
    assert on == off


def test_normalizer_erases_only_declared_volatile_values(tmp_path: Path) -> None:
    run = tmp_path / "run"
    same = [
        ('{"item": "ins-aaaaaaaaaaaa"}', '{"item": "ins-bbbbbbbbbbbb"}'),
        ('{"id": "0123456789abcdef0123456789abcdef"}', '{"id": "fedcba9876543210fedcba9876543210"}'),
        (f'{{"version": "{__version__}"}}', '{"version": "<VERSION>"}'),
        ('{"at": "2026-12-15T10:00:00Z"}', '{"at": "2027-01-01T00:00:01.5+07:00"}'),
        ('{"duration_ms": 12.5}', '{"duration_ms": 900}'),
    ]
    for left, right in same:
        assert _normalize(left, run) == _normalize(right, run), (left, right)
    other = tmp_path / "other"
    assert _normalize(f'{{"p": "{run}/db"}}', run) == _normalize(f'{{"p": "{other}/db"}}', other)
    different = [
        ('{"query": "alpha", "id": 7}', '{"query": "beta", "id": 7}'),
        ('{"id": 7}', '{"id": 8}'),
        ('{"item": "ins-0123456789a"}', '{"item": "ins-0123456789b"}'),  # 11 hex: not a volatile id
        ('{"v": "0.9.9"}', '{"v": "0.9.8"}'),  # not the server version
        ('{"text": "indexed 1"}', '{"text": "indexed 2"}'),
    ]
    for left, right in different:
        assert _normalize(left, run) != _normalize(right, run), (left, right)
