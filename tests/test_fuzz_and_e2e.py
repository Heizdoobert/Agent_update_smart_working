"""Fuzzing (seeded, corpus retained) + E2E critical journeys.

Fuzz: feeds adversarial / random bytes into the untrusted-input parsers — the
MCP JSON-RPC wire parser and the truncator — and asserts *no unhandled crash*.
A crash here is a defect: an agent-facing server must turn every malformed
input into a well-formed error, never raise out of handle_message, and never
exceed its byte budget. The outcome of every input is classified as
CRASH / HANG / OK and the run aborts on CRASH/HANG.

E2E: drives the top user journeys through the real stack (CLI -> scanner ->
ingest -> search) end to end, deterministically, on isolated tmp data.
"""

from __future__ import annotations

import json
import math
import os
import random
import string
import threading
from pathlib import Path

import pytest

from agent_system.core.truncator import StructuralTruncator
from agent_system.mcp.server import MCPServer

FUZZ_SEED = 20261211


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")


# ── Fuzz: MCP JSON-RPC wire parser ───────────────────────────────────────────

def _rand_bytes_string(rng: random.Random) -> str:
    pools = [
        string.printable,
        "{}[]:,\"'0123456789 \n\t",
        "\u4e00\u9fff\U0001f600\U0001f680",
        "\x00\x01\x1f\x7f",
    ]
    pool = rng.choice(pools)
    return "".join(rng.choice(pool) for _ in range(rng.randint(0, 400)))


def _rand_rpc(rng: random.Random) -> str:
    kind = rng.random()
    if kind < 0.3:
        return _rand_bytes_string(rng)
    if kind < 0.5:
        # structurally-wrong but valid-ish JSON
        obj = rng.choice([
            [],
            [1, 2, 3],
            "a string",
            42,
            None,
            {"jsonrpc": "2.0"},
            {"jsonrpc": "2.0", "id": rng.choice([1, "x", None, [1], {"a": 1}]), "method": rng.choice(["", "tools/call", "unknown/method", "initialize", "ping", "tools/list"])},
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": rng.choice([None, [], "x", {"name": rng.choice(["nope", "", "agent_memory_search"]), "arguments": rng.choice([None, [], {"q": 1}])}])},
        ])
        return json.dumps(obj)
    if kind < 0.75:
        # malformed JSON fragments
        base = '{"jsonrpc":"2.0","id":1,"method":"ping"}'
        cut = rng.randint(0, len(base))
        return base[:cut]
    # huge payload / deep nesting
    if rng.random() < 0.5:
        return json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": "x", "arguments": {"blob": "a" * rng.randint(1000, 50000)}}})
    depth = rng.randint(10, 200)
    return "[" * depth + "]" * depth


PER_CASE_DEADLINE = 5.0


def _bounded_handle(server: MCPServer, msg: str, deadline: float) -> str | None:
    """Run handle_message in a daemon thread so a hang fails the test instead of blocking the run."""
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["value"] = server.handle_message(msg)
        except BaseException as exc:  # re-raised in the caller
            box["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(deadline)
    if worker.is_alive():
        raise AssertionError(f"handle_message exceeded {deadline}s on fuzz input {msg[:80]!r}")
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box["value"]  # type: ignore[return-value]


def test_fuzz_mcp_handle_message_no_crash(tmp_path: Path) -> None:
    rng = random.Random(FUZZ_SEED)
    server = MCPServer(root_path=tmp_path, stderr=open(os.devnull, "w"))
    outcomes = {"OK": 0, "CRASH": 0, "BADSHAPE": 0}

    for _ in range(1500):
        msg = _rand_rpc(rng)
        try:
            result = _bounded_handle(server, msg, PER_CASE_DEADLINE)
        except BaseException as exc:  # noqa: BLE001 - the whole point: catch ANY escape
            outcomes["CRASH"] += 1
            raise AssertionError(f"handle_message raised on fuzz input {msg[:80]!r}: {exc!r}") from exc
        # Output contract: either None (notification/blank) or a JSON-RPC envelope.
        if result is None:
            outcomes["OK"] += 1
            continue
        try:
            parsed = json.loads(result)
        except json.JSONDecodeError as exc:
            outcomes["BADSHAPE"] += 1
            raise AssertionError(f"non-JSON response for {msg[:80]!r}: {result[:80]!r}") from exc
        assert isinstance(parsed, dict)
        assert parsed.get("jsonrpc") == "2.0"
        assert "result" in parsed or "error" in parsed
        req = _safe_json(msg)
        if "error" in parsed and req is not None:
            # A request that produced an error echoes its id when it is a string,
            # number or null; any other id is an Invalid Request with id null.
            rid = req.get("id")
            valid = rid is None or (
                isinstance(rid, (str, int, float)) and not isinstance(rid, bool)
                and (not isinstance(rid, float) or math.isfinite(rid))
            )
            assert parsed.get("id") == (rid if valid else None)
        outcomes["OK"] += 1

    assert outcomes["CRASH"] == 0 and outcomes["BADSHAPE"] == 0
    # The versioned seed is replayed by test_deep_fuzz; normal tests never edit it.


def _safe_json(text: str) -> dict | None:
    try:
        val = json.loads(text)
        return val if isinstance(val, dict) else None
    except json.JSONDecodeError:
        return None


def test_fuzz_truncator_payload_never_exceeds_budget() -> None:
    rng = random.Random(FUZZ_SEED + 1)
    for _ in range(2000):
        # Build random JSON-ish structures including giant strings at leaves.
        depth = rng.randint(0, 5)

        def _gen(d: int) -> object:
            if d > depth:
                return "".join(rng.choice(string.printable) for _ in range(rng.randint(0, 3000)))
            r = rng.random()
            if r < 0.3:
                return "".join(rng.choice(string.printable + "```#\n") for _ in range(rng.randint(0, 3000)))
            if r < 0.5:
                return rng.randint(-10**12, 10**12)
            if r < 0.7:
                return [_gen(d + 1) for _ in range(rng.randint(0, 5))]
            return {f"k{i}": _gen(d + 1) for i in range(rng.randint(0, 5))}

        data = _gen(0)
        max_bytes = rng.choice([0, 1, 2, 3, 10, 64, 100, 1024, 4096, 16384])
        out = StructuralTruncator.truncate_payload(data, max_bytes=max_bytes)
        assert isinstance(out, str)
        assert len(out.encode("utf-8")) <= max_bytes, f"payload exceeded budget {max_bytes}: {len(out.encode())}"


# ── E2E: critical journeys through the real stack ────────────────────────────

def test_e2e_ingest_repo_then_search_finds_it(tmp_path: Path) -> None:
    """Journey: point the ingester at a real repo on disk -> index -> search returns its blobs."""
    from agent_system.memory.semantic import SemanticMemory
    from agent_system.sdk.ingestion import KnowledgeIngester
    from agent_system.sdk.scanner import CodebaseScanner
    from agent_system.storage.sqlite_store import SQLiteStore

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "README.md").write_text(
        "# Widget Service\n\nA service that renders widgets.\n\n## Installation\nRun the installer binary.",
        encoding="utf-8",
    )
    (repo / "pyproject.toml").write_text('[project]\nname="widget"\n', encoding="utf-8")

    manifest = CodebaseScanner(root_path=repo).scan()
    db = tmp_path / "e2e.db"
    result = KnowledgeIngester(root_path=repo, db_path=db, memory_only=True).ingest(manifest)
    assert result.success is True
    assert result.chunks_indexed > 0

    mem = SemanticMemory(store=SQLiteStore(db_path=db))
    hits = mem.search("installer binary widget", top_k=5)
    assert hits, "E2E: ingested documentation is not searchable"


def test_e2e_cli_scan_and_rules(tmp_path: Path) -> None:
    """Journey: `agent-system scan` on a real project emits a parseable manifest."""
    from agent_system.cli.main import main

    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "package.json").write_text('{"name":"nodeapp","version":"1.0.0","dependencies":{"react":"18"}}', encoding="utf-8")

    import contextlib
    import io

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = main(["scan", "--root", str(repo), "--json"])
    assert rc == 0
    payload = json.loads(buf.getvalue())
    assert payload["root_path"]
    # A package.json project must be detected as a JavaScript primary language.
    assert payload["primary_language"] == "JavaScript", payload.get("primary_language")
    assert "react" in payload["tech_stack"]
    assert "package.json" in payload["extra_metadata"]["manifest_files"]
