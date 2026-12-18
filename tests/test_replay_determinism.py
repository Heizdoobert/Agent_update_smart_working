"""Replay determinism for the MCP runtime (runtime-truth Slice 5, tests only).

Replays the four ``"mcp"`` entries of ``tests/fuzz_corpus/deep_cases.json`` plus a
fixed ``tools/call`` list in-process, twice. Each run uses a fresh per-run root and
DB dir, a fresh ``MCPServer``, and ``clear_skill_cache()`` first, since
``_SKILL_REGISTRY_CACHE`` is module-global (contract R1). The two runs must be
byte-identical after ``_normalize``. A third test replays in two subprocesses with
different ``PYTHONHASHSEED`` values, which an in-process replay cannot see.

Normalization is path-based: the response (or event) line is parsed as JSON and
only these exact JSON paths are rewritten, the paths where volatile values occur in
the replay output. Any other key at any depth is kept as is, so user-supplied text
is never rewritten, even when it looks like a timestamp, uuid or JSON.

- ``result.serverInfo.version`` equal to the server version -> ``<VERSION>``
- per-run root and DB paths (textual, exact run-dir strings only) -> ``<RUN>``
- ``correlation_id`` at the top level of an event line, fully matching a dashed or
  32-hex uuid -> ``<UUID>``
- ``result.content[].text`` of a tool result, when it is a JSON array or object: parsed,
  and ``item_id`` (on the object, or on each object element of the array) fully
  matching ``ins-[0-9a-f]{12}`` -> ``ins-<ID>``; re-serialized afterwards

No other rule exists. ``at``, ``duration_ms``, ``ts``, ``created_at`` and
``updated_at`` do not occur in the replay output, so they are not rewritten. If one
appears later, the replay comparison fails and the rule must be added on purpose.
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


def _scrub_payload(node: Any) -> Any:
    """Tool-result payload (parsed from ``content[].text``): ``item_id`` on the object or on each object element."""
    targets = node if isinstance(node, list) else [node]
    for target in targets:
        if isinstance(target, dict) and isinstance(target.get("item_id"), str):
            if _ITEM_RE.fullmatch(target["item_id"]):
                target["item_id"] = "ins-<ID>"
    return node


def _scrub_response(obj: Any) -> Any:
    """Rewrite volatile values at the declared JSON paths only. Everything else is kept as is."""
    if not isinstance(obj, dict):
        return obj
    result = obj.get("result")
    if isinstance(result, dict):
        info = result.get("serverInfo")
        if isinstance(info, dict) and info.get("version") == __version__:
            info["version"] = "<VERSION>"
        content = result.get("content")
        for item in content if isinstance(content, list) else []:
            text = item.get("text") if isinstance(item, dict) else None
            if isinstance(text, str) and text[:1] in "[{":
                try:
                    payload = json.loads(text)
                except ValueError:
                    continue
                item["text"] = json.dumps(_scrub_payload(payload))
    cid = obj.get("correlation_id")
    if isinstance(cid, str) and _UUID_RE.fullmatch(cid):
        obj["correlation_id"] = "<UUID>"
    return obj


def _normalize(text: str, run_dir: Path) -> str:
    """The single normalizer. Declared volatile values only; see the module docstring."""
    if text == "<none>":
        return text
    for candidate in {str(run_dir), str(run_dir.resolve())}:
        text = text.replace(candidate, "<RUN>")
    return json.dumps(_scrub_response(json.loads(text)))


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


def _tool_text(payload: str) -> str:
    """A ``tools/call`` result whose ``content[0].text`` holds ``payload`` as a JSON string."""
    return json.dumps({"result": {"content": [{"type": "text", "text": payload}], "isError": False}})


def test_normalizer_erases_only_declared_volatile_values(tmp_path: Path) -> None:
    run = tmp_path / "run"
    same = [
        (_tool_text('[{"item_id": "ins-aaaaaaaaaaaa"}]'), _tool_text('[{"item_id": "ins-bbbbbbbbbbbb"}]')),
        (_tool_text('{"item_id": "ins-aaaaaaaaaaaa"}'), _tool_text('{"item_id": "ins-bbbbbbbbbbbb"}')),
        ('{"correlation_id": "0123456789abcdef0123456789abcdef"}', '{"correlation_id": "fedcba9876543210fedcba9876543210"}'),
        (
            '{"correlation_id": "0123abcd-0123-4abc-8abc-0123456789ab"}',
            '{"correlation_id": "fedcba98-7654-4321-8abc-fedcba987654"}',
        ),
        (
            f'{{"result": {{"serverInfo": {{"version": "{__version__}"}}}}}}',
            '{"result": {"serverInfo": {"version": "<VERSION>"}}}',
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
        ('{"result": {"serverInfo": {"version": "0.9.9"}}}', '{"result": {"serverInfo": {"version": "0.9.8"}}}'),
        ('{"serverInfo": {"version": "0.9.9"}}', '{"serverInfo": {"version": "0.9.8"}}'),  # not the path
        ('{"text": "indexed 1"}', '{"text": "indexed 2"}'),
        ('{"content": "freeze 2026-01-01T10:00:00Z"}', '{"content": "freeze 2027-05-05T18:30:00Z"}'),  # user key
        ('{"note": "0123456789abcdef0123456789abcdef"}', '{"note": "fedcba9876543210fedcba9876543210"}'),
        # Not declared paths: volatile-looking keys are compared strictly.
        ('{"at": "2026-12-15T10:00:00Z"}', '{"at": "2027-01-01T00:00:01.5+07:00"}'),
        ('{"updated_at": "2026-12-15T10:00:00"}', '{"updated_at": "2027-01-01T00:00:01"}'),
        ('{"duration_ms": 12.5}', '{"duration_ms": 900}'),
        ('{"duration": 12}', '{"duration": 900}'),
        ('{"result": {"item_id": "ins-aaaaaaaaaaaa"}}', '{"result": {"item_id": "ins-bbbbbbbbbbbb"}}'),  # not a payload
        (
            '{"text": "[{\\"content\\": \\"at 2026-01-01T10:00:00Z\\"}]"}',
            '{"text": "[{\\"content\\": \\"at 2027-05-05T18:30:00Z\\"}]"}',
        ),
        # Counter-examples from the Evaluator verdict (ev5b): each must now compare unequal.
        (_tool_text('[{"duration_ms": 12}]'), _tool_text('[{"duration_ms": 900}]')),
        (_tool_text('[{"at": "2026-12-15T10:00:00Z"}]'), _tool_text('[{"at": "2027-01-01T00:00:01Z"}]')),
        (_tool_text('{"at": ["2026-12-15T10:00:00Z"]}'), _tool_text('{"at": ["2027-01-01T00:00:01Z"]}')),
        ('{"at": ["2026-12-15T10:00:00Z"]}', '{"at": ["2027-01-01T00:00:01Z"]}'),
        (
            _tool_text('[{"correlation_id": "0123456789abcdef0123456789abcdef"}]'),
            _tool_text('[{"correlation_id": "fedcba9876543210fedcba9876543210"}]'),
        ),
        (
            _tool_text('[{"content": "at 2026-12-15T10:00:00Z"}]'),
            _tool_text('[{"content": "at 2027-01-01T00:00:01Z"}]'),
        ),
    ]
    for left, right in different:
        assert _normalize(left, run) != _normalize(right, run), (left, right)
