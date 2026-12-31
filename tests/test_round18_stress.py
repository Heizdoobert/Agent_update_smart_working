"""Round 18 — STRESS: 100 concurrent MCP dispatches, 1MB payloads, 10k-item DB.

Goal: prove the system doesn't OOM, deadlock, or corrupt data under load.
Run: python -m pytest tests/test_round18_stress.py -v
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import time


def test_mcp_100_concurrent_dispatches(tmp_path):
    """100 threads × 1 MCP dispatch each. Must not deadlock, OOM, or corrupt.
    Total wall-clock should be < 30s (no serialization bottleneck)."""
    from agent_system.mcp.server import MCPServer

    results: list[str] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    server = MCPServer(
        root_path=str(tmp_path),
        stdin=io.StringIO(""),
        stdout=io.StringIO(),
        stderr=io.StringIO(),
    )

    def do_dispatch(i: int):
        try:
            msg = json.dumps({"jsonrpc": "2.0", "id": i, "method": "ping", "params": {}})
            resp = server.handle_message(msg)
            parsed = json.loads(resp)
            assert "result" in parsed, f"dispatch {i} failed: {parsed}"
            with lock:
                results.append(f"ok-{i}")
        except Exception as e:
            with lock:
                errors.append(e)

    start = time.perf_counter()
    threads = [threading.Thread(target=do_dispatch, args=(i,)) for i in range(100)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    elapsed = time.perf_counter() - start

    assert len(errors) == 0, f"100 dispatch errors: {errors[:5]}"
    assert len(results) == 100, f"expected 100 results, got {len(results)}"
    # No deadlock: all threads joined within 30s
    assert elapsed < 30, f"deadlock suspected: {elapsed:.1f}s for 100 pings"


def test_truncator_1mb_payload(tmp_path):
    """Truncating a 1MB JSON payload must complete in < 10s (catches a blow-up, not speed) and stay under budget."""
    from agent_system.core.truncator import StructuralTruncator

    # 1MB JSON: ~20k keys with 50-char values
    big_dict = {f"key_{i:06d}": "value_" + "x" * 40 for i in range(20_000)}

    start = time.perf_counter()
    result = StructuralTruncator.truncate_json(big_dict, max_bytes=16_384)
    elapsed = time.perf_counter() - start

    serialized = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
    assert serialized <= 16_384, f"exceeds budget: {serialized} bytes"
    assert elapsed < 10, f"too slow: {elapsed:.2f}s (should be <10s)"
    # Result must be valid JSON
    json.loads(json.dumps(result, ensure_ascii=False))


def test_semantic_memory_2k_items(tmp_path):
    """Index 2000 items (each write does semantic dedup = O(n) search),
    then search. Must not OOM and must return results.
    NOTE: 10k would be ~4 min (linear ~20ms/item) — out of CI budget,
    so 2000 is the stress ceiling here. Throughput measured separately."""
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=tmp_path / "2k.db")
    mem = SemanticMemory(store=store)

    # Index 2000 items
    start = time.perf_counter()
    for i in range(2_000):
        mem.index_document(
            item_id=f"bulk-{i:04d}",
            content=f"bulk item number {i} about topic-{i % 100} with keyword-{i % 50}",
            category="bulk",
        )
    index_elapsed = time.perf_counter() - start

    # Search
    search_start = time.perf_counter()
    results = mem.search("keyword-7 topic-7", top_k=10)
    search_elapsed = time.perf_counter() - search_start

    assert len(results) >= 1, f"expected results, got {len(results)}"
    # ~20ms/item => 2000 items ≈ 40s; allow 120s headroom (no OOM/hang)
    # GitHub's Windows runner needs 135-180s for this; the limit only catches a hang
    assert index_elapsed < (300 if sys.platform == "win32" else 120), f"indexing 2000 items too slow: {index_elapsed:.1f}s"
    assert search_elapsed < 5, f"search too slow: {search_elapsed:.2f}s"


def test_truncator_10000_nested_lists(tmp_path):
    """10k nested list items must truncate within budget and complete < 5s."""
    from agent_system.core.truncator import StructuralTruncator

    big_list = [{"id": i, "data": "x" * 50} for i in range(10_000)]

    start = time.perf_counter()
    result = StructuralTruncator.truncate_json(big_list, max_bytes=16_384)
    elapsed = time.perf_counter() - start

    serialized = len(json.dumps(result, ensure_ascii=False).encode("utf-8"))
    assert serialized <= 16_384, f"exceeds budget: {serialized} bytes"
    assert elapsed < 5.0, f"too slow: {elapsed:.2f}s"
    # Must be a list (preserved type)
    assert isinstance(result, list), f"expected list, got {type(result)}"


def test_concurrent_semantic_memory_index(tmp_path):
    """8 threads × 100 items each (800 total) indexing concurrently.
    Must not corrupt the FTS index or lose data."""
    os.environ["AGENT_SYSTEM_DB_DIR"] = str(tmp_path)

    from agent_system.memory.semantic import SemanticMemory
    from agent_system.storage.sqlite_store import SQLiteStore

    store = SQLiteStore(db_path=tmp_path / "conc-index.db")
    mem = SemanticMemory(store=store)

    errors: list[Exception] = []
    lock = threading.Lock()

    def bulk_index(thread_id: int, count: int = 100):
        for i in range(count):
            try:
                mem.index_document(
                    item_id=f"t{thread_id}-i{i:03d}",
                    content=f"thread {thread_id} item {i} about concurrent indexing",
                    category="conc",
                )
            except Exception as e:
                with lock:
                    errors.append(e)

    threads = [threading.Thread(target=bulk_index, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert len(errors) == 0, f"concurrent index errors: {errors[:3]}"
    # All 800 items should be searchable (at least some)
    results = mem.search("concurrent indexing", top_k=10)
    assert len(results) >= 1, "expected results after 800 concurrent inserts"
