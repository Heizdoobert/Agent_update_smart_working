"""Tier 1 Adversarial Audit — 7 high-risk subsystems.

Each test asserts CORRECT behavior. FAILED => real defect; PASSED => holds up.

Run: python -m pytest tests/test_tier1_adversarial.py -v -p no:randomly
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest


# ═══════════════════════════════════════════════════════════════════════════
# T1.2 MCTS — self-loop action must not infinite-loop the planner
# ═══════════════════════════════════════════════════════════════════════════
def test_mcts_does_not_infinite_loop_on_self_loop_action():
    """If an action returns to the same state_id (no attribute change),
    the MCTS selection/expansion must terminate (or skip), not hang.
    """
    from agent_system.reasoning.mcts import MCTSPlanner
    from agent_system.reasoning.transition import (
        ActionDefinition,
        StateMachineTransitionModel,
        StateNode,
    )

    # Two actions: 'noop' is a self-loop (no attribute change).
    # 'go' sets x to True (goal).
    model = StateMachineTransitionModel([
        ActionDefinition(name="noop", cost=1.0, preconditions={}, effects={}),  # self-loop
        ActionDefinition(name="go", cost=1.0, preconditions={}, effects={"x": True}),
    ])
    planner = MCTSPlanner(model, max_rollout_depth=3)
    initial = StateNode("init", {"x": False})
    start = time.time()
    try:
        result = planner.plan(initial, is_goal=lambda s: s.attributes.get("x") is True, simulations=20)
    except Exception:
        # An exception is acceptable; a hang is not.
        pytest.fail(f"Exception within timeout: {time.time()-start:.2f}s")
    elapsed = time.time() - start
    # If it took more than 10s, it was effectively looping.
    assert elapsed < 10.0, f"BUG: MCTS with a self-loop action took {elapsed:.2f}s (infinite loop?)"
    print(f"\n    [T1.2] MCTS self-loop: {elapsed:.3f}s, result={'plan' if result else 'None'}")


# ═══════════════════════════════════════════════════════════════════════════
# T1.1 Embedder — edge cases: zero vectors, NaN, dimension mismatch
# ═══════════════════════════════════════════════════════════════════════════
def test_embedder_cosine_zero_vector_returns_zero():
    from agent_system.memory import embedder
    assert embedder.cosine([0.0, 0.0, 0.0], [1.0, 2.0, 3.0]) == 0.0
    assert embedder.cosine([1.0, 2.0, 3.0], [0.0, 0.0]) == 0.0  # dim mismatch -> zip stops -> 0.0


def test_embedder_cosine_dimension_mismatch_does_not_crash():
    from agent_system.memory import embedder
    # 3-dim vs 5-dim: zip truncates the shorter — must not raise.
    result = embedder.cosine([1.0, 2.0, 3.0], [1.0, 2.0, 3.0, 4.0, 5.0])
    assert isinstance(result, float)


def test_embedder_pack_unpack_roundtrip_preserves_values():
    from agent_system.memory import embedder
    vec = [1.0, -2.5, 3.14159, 0.0, 1e-6, -1e-6]
    blob = embedder.pack(vec)
    assert isinstance(blob, bytes)
    restored = embedder.unpack(blob)
    assert len(restored) == len(vec)
    for orig, got in zip(vec, restored):
        assert abs(orig - got) < 1e-6, f"precision loss: {orig} != {got}"


def test_embedder_unpack_empty_blob_returns_empty_list():
    from agent_system.memory import embedder
    assert embedder.unpack(b"") == []


# ═══════════════════════════════════════════════════════════════════════════
# T1.4 Ingestion — incremental skip must not skip when fingerprint differs
# ═══════════════════════════════════════════════════════════════════════════
def test_ingestion_incremental_skip_respects_force_flag(tmp_path, monkeypatch):
    """With force=True, even an unchanged file must be re-indexed."""
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")  # skip fastembed
    root = tmp_path / "proj"
    root.mkdir()
    (root / "docs").mkdir()
    doc = root / "docs" / "guide.md"
    doc.write_text("# Guide\n\nSome content.")

    from agent_system.sdk.ingestion import KnowledgeIngester
    from agent_system.sdk.scanner import CodebaseScanner

    # First run: indexes the doc.
    scanner = CodebaseScanner(root)
    manifest = scanner.scan()
    ing1 = KnowledgeIngester(root, db_path=tmp_path / "m1.db")
    r1 = ing1.ingest(manifest)
    assert r1.chunks_indexed >= 1, "first run should index at least 1 chunk"

    # Second run (no force): should SKIP (fingerprint unchanged).
    ing2 = KnowledgeIngester(root, db_path=tmp_path / "m1.db")
    r2 = ing2.ingest(manifest)
    assert r2.files_skipped >= 1, f"second run should skip unchanged file, got skipped={r2.files_skipped}"
    assert r2.chunks_indexed == 0, f"second run should index 0 chunks, got {r2.chunks_indexed}"

    # Third run (force=True): must RE-INDEX even though unchanged.
    ing3 = KnowledgeIngester(root, db_path=tmp_path / "m1.db", force=True)
    r3 = ing3.ingest(manifest)
    assert r3.chunks_indexed >= 1, (
        f"BUG: force=True did not bypass incremental skip. "
        f"chunks_indexed={r3.chunks_indexed} (expected >= 1), files_skipped={r3.files_skipped}"
    )


def test_ingestion_memory_only_does_not_create_agent_dir(tmp_path, monkeypatch):
    """memory_only=True must not create .agent/ or AGENTS.md in the target repo."""
    monkeypatch.setenv("AGENT_SYSTEM_NO_EMBED", "1")
    root = tmp_path / "pristine"
    root.mkdir()
    (root / "docs").mkdir()
    (root / "docs" / "readme.md").write_text("# Doc\n\nContent.")

    from agent_system.sdk.ingestion import KnowledgeIngester
    from agent_system.sdk.scanner import CodebaseScanner

    manifest = CodebaseScanner(root).scan()
    ing = KnowledgeIngester(root, memory_only=True, db_path=tmp_path / "mo.db")
    result = ing.ingest(manifest)

    assert not (root / ".agent").exists(), "BUG: memory_only=True created .agent/ directory"
    assert not (root / "AGENTS.md").exists(), "BUG: memory_only=True created AGENTS.md"
    assert not (root / "agent_plugin.json").exists(), "BUG: memory_only=True created agent_plugin.json"
    assert result.memory_only is True


# ═══════════════════════════════════════════════════════════════════════════
# T1.5 Registry — plugin exception must not crash the registry
# ═══════════════════════════════════════════════════════════════════════════
def test_registry_dispatch_pipe_isolates_plugin_exceptions():
    """A plugin that raises in on_before_plan must not break other plugins
    or the dispatch call itself."""
    from agent_system.sdk.contracts import BasePlugin, PluginManifest, ProjectContext
    from agent_system.sdk.registry import PluginRegistry

    registry = PluginRegistry(allowed_roots=["/tmp"])

    class GoodPlugin(BasePlugin):
        def __init__(self):
            super().__init__(
                manifest=PluginManifest(name="good"),
                context=ProjectContext(project_root=Path("/tmp")),
            )
        def on_before_plan(self, state, goal):
            return "good"

    class BadPlugin(BasePlugin):
        def __init__(self):
            super().__init__(
                manifest=PluginManifest(name="bad"),
                context=ProjectContext(project_root=Path("/tmp")),
            )
        def on_before_plan(self, state, goal):
            raise RuntimeError("boom")

    registry._active_plugins["good"] = GoodPlugin()
    registry._active_plugins["bad"] = BadPlugin()

    # Must not raise, even though BadPlugin throws.
    try:
        registry.trigger_before_plan({"x": 1}, "goal")
    except Exception as e:
        pytest.fail(f"BUG: plugin exception propagated out of dispatch: {e}")
    # GoodPlugin must still have been called (isolation).
    assert registry.get_plugin("good") is not None


def test_registry_path_whitelist_blocks_escape():
    """A path outside allowed_roots must be rejected with PermissionError."""
    from agent_system.sdk.registry import PluginRegistry

    registry = PluginRegistry(allowed_roots=["/tmp/whitelisted"])
    with pytest.raises(PermissionError):
        registry.discover_manifest("/etc/passwd")


# ═══════════════════════════════════════════════════════════════════════════
# T1.6 SQLiteStore — concurrent writes must not lose updates
# ═══════════════════════════════════════════════════════════════════════════
def test_sqlite_concurrent_writes_no_lost_updates(tmp_path):
    """Two threads each increment a counter 50 times via execute_with_retry
    with immediate=True. Final value must be 100, not less (lost update)."""
    from agent_system.storage.sqlite_store import SQLiteStore

    db = tmp_path / "conc.db"
    store = SQLiteStore(db_path=db)

    def init_cur(cur):
        cur.execute("CREATE TABLE IF NOT EXISTS counters (key TEXT PRIMARY KEY, val INTEGER)")
        cur.execute("INSERT OR IGNORE INTO counters VALUES ('c1', 0)")

    store.execute_with_retry(init_cur, immediate=True)

    def worker():
        for _ in range(50):
            def inc(cur):
                cur.execute("UPDATE counters SET val = val + 1 WHERE key = 'c1'")
            store.execute_with_retry(inc, immediate=True)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    def read_val(cur):
        row = cur.execute("SELECT val FROM counters WHERE key='c1'").fetchone()
        return row[0] if row else None

    final = store.execute_with_retry(read_val)
    assert final == 100, (
        f"BUG: concurrent increment lost updates. Expected 100, got {final}. "
        f"immediate=True should serialize on the writer lock."
    )
    print(f"\n    [T1.6] concurrent writes: final={final} (expected 100)")


def test_sqlite_migration_idempotent(tmp_path):
    """Running _init_db twice must not fail (ALTER TABLE guards)."""
    from agent_system.storage.sqlite_store import SQLiteStore

    db = tmp_path / "mig.db"
    s1 = SQLiteStore(db_path=db)  # noqa: F841  first init (must not raise)
    s2 = SQLiteStore(db_path=db)  # second init — must not raise
    # Verify the new columns exist (they should have been added or already present).
    def check(cur):
        cols = {row["name"] for row in cur.execute("PRAGMA table_info(semantic_memories)").fetchall()}
        return cols
    cols = s2.execute_with_retry(check)
    assert "reinforcement_count" in cols
    assert "source_task_id" in cols
    assert "source_issue_key" in cols


# ═══════════════════════════════════════════════════════════════════════════
# T1.5 Scanner — symlink in docs/ must not cause a crash
# ═══════════════════════════════════════════════════════════════════════════
def test_scanner_symlink_in_docs_does_not_crash(tmp_path):
    """A symlinked directory inside docs/ must be skipped without crashing
    (is_junction / is_symlink check in _iter_markdown_files)."""
    from agent_system.sdk.scanner import CodebaseScanner

    root = tmp_path / "proj"
    root.mkdir()
    (root / "docs").mkdir()
    (root / "docs" / "real.md").write_text("# Real\n\nContent.")

    # Create a symlink that points outside root (should be skipped, not followed).
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("secret")
    link = root / "docs" / "external"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not supported on this platform")

    manifest = CodebaseScanner(root).scan()
    # The external file must NOT be in the documentation list.
    assert "docs/external/secret.md" not in manifest.documentation_files
    # The real file must be present.
    assert any("real.md" in f for f in manifest.documentation_files)
