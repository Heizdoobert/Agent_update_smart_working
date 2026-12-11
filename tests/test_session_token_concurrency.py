"""Two threads accounting tokens on one session in a real SQLite file.

Proves no lost update: the stored totals equal the sum of the per-call
increments, per tool and overall, with real BEGIN IMMEDIATE lock contention
(no mocked store). Threads start together via a Barrier and are joined with a
bounded timeout, so a deadlock fails the test instead of hanging the run.
"""
from __future__ import annotations

import random
import threading
from pathlib import Path

import pytest

from agent_system.core.session import SessionManager, estimate_tokens
from agent_system.storage.sqlite_store import SQLiteStore

JOIN_TIMEOUT = 60.0
CALLS_PER_THREAD = 40


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_two_threads_no_lost_token_updates(tmp_path: Path, seed: int) -> None:
    manager = SessionManager(store=SQLiteStore(db_path=tmp_path / "concurrent.db"))
    session_id = "shared-session"
    manager.create_session(session_id=session_id)

    plans = []
    for thread_index in range(2):
        rng = random.Random(seed * 10 + thread_index)
        plans.append([(rng.randrange(0, 5000), rng.choice(["alpha", "beta"])) for _ in range(CALLS_PER_THREAD)])

    barrier = threading.Barrier(2, timeout=JOIN_TIMEOUT)
    errors: list[BaseException] = []

    def worker(plan: list[tuple[int, str]]) -> None:
        try:
            barrier.wait()
            for out_bytes, tool in plan:
                manager.record_token_usage(session_id, out_bytes, tool_name=tool)
        except BaseException as exc:  # surfaced below; never swallowed
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(plan,), daemon=True) for plan in plans]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=JOIN_TIMEOUT)
    assert not any(thread.is_alive() for thread in threads), "worker still running: possible deadlock"
    assert errors == []

    expected_bytes = sum(b for plan in plans for b, _ in plan)
    expected_tokens = sum(estimate_tokens(b) for plan in plans for b, _ in plan)
    expected_calls = 2 * CALLS_PER_THREAD
    by_tool: dict[str, dict[str, int]] = {}
    for plan in plans:
        for out_bytes, tool in plan:
            slot = by_tool.setdefault(tool, {"bytes": 0, "tokens_est": 0, "calls": 0})
            slot["bytes"] += out_bytes
            slot["tokens_est"] += estimate_tokens(out_bytes)
            slot["calls"] += 1

    session = manager.get_session(session_id)
    assert session is not None
    accounting = session.data["token_accounting"]
    assert accounting["total_bytes"] >= 0
    assert accounting["total_bytes"] == expected_bytes
    assert accounting["total_tokens_est"] == expected_tokens
    assert accounting["tool_calls"] == expected_calls
    assert accounting["by_tool"] == by_tool
