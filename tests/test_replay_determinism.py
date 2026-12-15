"""Replay determinism for the MCP runtime (runtime-truth Slice 5, tests only).

Replays the four ``"mcp"`` entries of ``tests/fuzz_corpus/deep_cases.json`` plus a
fixed ``tools/call`` list in-process, twice. Each run uses a fresh per-run root and
DB dir, a fresh ``MCPServer``, and ``clear_skill_cache()`` first, since
``_SKILL_REGISTRY_CACHE`` is module-global (contract R1). The two runs must be
byte-identical after ``_normalize``. A third test replays in two subprocesses with
different ``PYTHONHASHSEED`` values, which an in-process replay cannot see.

Normalization is structural: the response (or event) line is parsed as JSON and
only these known keys are rewritten. User-supplied text sits under other keys and
is never rewritten.

- ``version`` equal to the server version -> ``<VERSION>``
- per-run root and DB paths (textual, exact run-dir strings only) -> ``<RUN>``
- ``item_id`` fully matching ``ins-[0-9a-f]{12}`` -> ``ins-<ID>``
- ``correlation_id`` fully matching a dashed or 32-hex uuid -> ``<UUID>``
- ``at``, ``ts``, ``timestamp``, ``created_at``, ``updated_at`` fully matching ISO-8601 -> ``<TIMESTAMP>``
- ``duration_ms`` holding a number -> ``<DURATION>``
- the ``text`` key of a tool result is parsed as JSON when it is a JSON array or
  object, normalized the same way, and re-serialized (tool results nest JSON in text)
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_system import __version__
from agent_system.mcp import tools as mcp_tools
from agent_system.mcp.server import MCPServer

CORPUS = Path(__file__).parent / "fuzz_corpus" / "deep_cases.json"
TESTS_DIR = Path(__file__).parent
REPO_ROOT = TESTS_DIR.parent

_ITEM_RE = re.compile(r"ins-[0-9a-f]{12}")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32}")
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?")
_TIMESTAMP_KEYS = frozenset({"at", "ts", "timestamp", "created_at", "updated_at"})


def _scrub(node: Any, key: str | None) -> Any:
    """Rewrite volatile values under known keys only. Everything else is kept as is."""
    if isinstance(node, dict):
        return {k: _scrub(v, k) for k, v in node.items()}
    if isinstance(node, list):
        return [_scrub(v, key) for v in node]
    if isinstance(node, bool) or node is None:
        return node
    if key == "version" and node == __version__:
        return "<VERSION>"
    if key == "duration_ms" and isinstance(node, (int, float)):
        return "<DURATION>"
    if isinstance(node, str):
        if key == "text" and node[:1] in "[{":
            try:
                nested = json.loads(node)
            except ValueError:
                return node
            return json.dumps(_scrub(nested, None))
        if key == "item_id" and _ITEM_RE.fullmatch(node):
            return "ins-<ID>"
        if key == "correlation_id" and _UUID_RE.fullmatch(node):
            return "<UUID>"
        if key in _TIMESTAMP_KEYS and _ISO_RE.fullmatch(node):
            return "<TIMESTAMP>"
    return node


def _normalize(text: str, run_dir: Path) -> str:
    """The single normalizer. Declared volatile values only; see the module docstring."""
    if text == "<none>":
        return text
    for candidate in {str(run_dir), str(run_dir.resolve())}:
        text = text.replace(candidate, "<RUN>")
    return json.dumps(_scrub(json.loads(text), None))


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
    _call(107, "no_such_tool", {}),  # flag on: tool_error event #1
    _call(108, "agent_memory_search", {"query": "replay probe"}),  # flag on: no event
    _call(109, "another_missing_tool", {}),  # flag on: tool_error event #2, at a later position
)


def _corpus_mcp_texts() -> list[str]:
    cases = json.loads(CORPUS.read_text(encoding="utf-8"))["mcp"]
    assert len(cases) == 4, "deep_cases.json mcp corpus changed size; update this test deliberately"
    return [case["text"] for case in cases]


def _replay(
    run_dir: Path, monkeypatch: pytest.MonkeyPatch, requests: tuple[str, ...] = FIXED_REQUESTS
) -> list[str]:
    """One fresh in-process run. Returns normalized responses, one per request."""
    root = run_dir / "root"
    root.mkdir(parents=True)
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(run_dir / "db"))
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    mcp_tools.clear_skill_cache()
    server = MCPServer(root_path=root.resolve(), stderr=io.StringIO())
    out: list[str] = []
    for line in [*_corpus_mcp_texts(), *requests]:
        response = server.handle_message(line)
        out.append(_normalize("<none>" if response is None else response, run_dir))
    return out


def _replay_events(run_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """Flag-on run. Returns normalized event lines from sys.stderr, in emission order."""
    capsys.readouterr()
    _replay(run_dir, monkeypatch)
    err = capsys.readouterr().err
    return [_normalize(line, run_dir) for line in err.splitlines() if line.startswith("{")]


_CHILD = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import test_replay_determinism as replay

class _Env:
    def setenv(self, key, value):
        os.environ[key] = value
    def delenv(self, key, raising=True):
        os.environ.pop(key, None)

os.environ.pop("AGENT_SYSTEM_EVENTS", None)
Path(sys.argv[3]).write_text(json.dumps(replay._replay(Path(sys.argv[2]), _Env())), encoding="utf-8")
"""


def _replay_in_subprocess(tmp: Path, hash_seed: str) -> list[str]:
    """Replay in a fresh interpreter with a fixed PYTHONHASHSEED. Bounded by a timeout."""
    out_file = tmp / f"out-{hash_seed}.json"
    env = {**os.environ, "PYTHONHASHSEED": hash_seed, "PYTHONPATH": str(REPO_ROOT)}
    env.pop("AGENT_SYSTEM_EVENTS", None)
    proc = subprocess.run(
        [sys.executable, "-c", _CHILD, str(TESTS_DIR), str(tmp / f"run-{hash_seed}"), str(out_file)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, f"replay child failed (seed {hash_seed}): {proc.stderr[-2000:]}"
    return json.loads(out_file.read_text(encoding="utf-8"))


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
    assert first == second
    events = [json.loads(line) for line in first]
    assert [event["kind"] for event in events] == ["tool_error", "tool_error"]
    # The message is the tool name. Order is checked against the request order (107 before 109).
    assert [event["message"] for event in events] == ["no_such_tool", "another_missing_tool"]
    assert all(event["correlation_id"] == "<UUID>" for event in events)


def test_flag_on_responses_match_flag_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("AGENT_SYSTEM_EVENTS", raising=False)
    off = _replay(tmp_path / "off", monkeypatch)
    monkeypatch.setenv("AGENT_SYSTEM_EVENTS", "1")
    on = _replay(tmp_path / "on", monkeypatch)
    capsys.readouterr()
    assert on == off


def test_replay_is_identical_across_hash_seeds(tmp_path: Path) -> None:
    """Two fresh interpreters with different PYTHONHASHSEED values must agree after normalization."""
    seed_zero = _replay_in_subprocess(tmp_path, "0")
    seed_other = _replay_in_subprocess(tmp_path, "12345")
    assert len(seed_zero) == 4 + len(FIXED_REQUESTS)
    assert seed_zero == seed_other


def test_user_memory_text_survives_normalization(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """User text that looks like a timestamp, uuid or 32-hex string is data, not a volatile value."""
    monkeypatch.delenv("AGENT_SYSTEM_EVENTS", raising=False)
    samples = (
        ("deploy freeze 2026-01-01T10:00:00Z ref 0123456789abcdef0123456789abcdef uuid 6f1d2c3a-4b5e-4f70-8a9b-0c1d2e3f4a5b", "a"),
        ("deploy freeze 2027-05-05T18:30:00Z ref fedcba9876543210fedcba9876543210 uuid a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d", "b"),
    )
    outputs: list[str] = []
    for text, label in samples:
        requests = (
            _call(201, "agent_memory_index", {"text": text, "task_id": "survive"}),
            _call(202, "agent_memory_search", {"query": "deploy freeze"}),
        )
        normalized = _replay(tmp_path / label, monkeypatch, requests)
        assert text in normalized[-1], "search did not return the user text verbatim"
        outputs.append(normalized[-1])
    assert outputs[0] != outputs[1]


def test_normalizer_erases_only_declared_volatile_values(tmp_path: Path) -> None:
    run = tmp_path / "run"
    same = [
        ('{"result": {"item_id": "ins-aaaaaaaaaaaa"}}', '{"result": {"item_id": "ins-bbbbbbbbbbbb"}}'),
        ('{"correlation_id": "0123456789abcdef0123456789abcdef"}', '{"correlation_id": "fedcba9876543210fedcba9876543210"}'),
        (
            '{"correlation_id": "0123abcd-0123-4abc-8abc-0123456789ab"}',
            '{"correlation_id": "fedcba98-7654-4321-8abc-fedcba987654"}',
        ),
        (f'{{"serverInfo": {{"version": "{__version__}"}}}}', '{"serverInfo": {"version": "<VERSION>"}}'),
        ('{"at": "2026-12-15T10:00:00Z"}', '{"at": "2027-01-01T00:00:01.5+07:00"}'),
        ('{"updated_at": "2026-12-15T10:00:00"}', '{"updated_at": "2027-01-01T00:00:01"}'),
        ('{"duration_ms": 12.5}', '{"duration_ms": 900}'),
        (
            '{"result": {"content": [{"type": "text", "text": "[{\\"item_id\\": \\"ins-aaaaaaaaaaaa\\"}]"}]}}',
            '{"result": {"content": [{"type": "text", "text": "[{\\"item_id\\": \\"ins-bbbbbbbbbbbb\\"}]"}]}}',
        ),
        (f'{{"p": "{run}/db"}}', f'{{"p": "{run}/db"}}'),
    ]
    for left, right in same:
        assert _normalize(left, run) == _normalize(right, run), (left, right)
    other = tmp_path / "other"
    assert _normalize(f'{{"p": "{run}/db"}}', run) == _normalize(f'{{"p": "{other}/db"}}', other)
    different = [
        ('{"query": "alpha", "id": 7}', '{"query": "beta", "id": 7}'),
        ('{"id": 7}', '{"id": 8}'),
        ('{"item_id": "ins-0123456789a"}', '{"item_id": "ins-0123456789b"}'),  # 11 hex: not a volatile id
        ('{"serverInfo": {"version": "0.9.9"}}', '{"serverInfo": {"version": "0.9.8"}}'),  # not the server version
        ('{"text": "indexed 1"}', '{"text": "indexed 2"}'),
        ('{"content": "freeze 2026-01-01T10:00:00Z"}', '{"content": "freeze 2027-05-05T18:30:00Z"}'),  # user key
        ('{"note": "0123456789abcdef0123456789abcdef"}', '{"note": "fedcba9876543210fedcba9876543210"}'),
        ('{"duration": 12}', '{"duration": 900}'),  # not duration_ms
        (
            '{"text": "[{\\"content\\": \\"at 2026-01-01T10:00:00Z\\"}]"}',
            '{"text": "[{\\"content\\": \\"at 2027-05-05T18:30:00Z\\"}]"}',
        ),
    ]
    for left, right in different:
        assert _normalize(left, run) != _normalize(right, run), (left, right)
