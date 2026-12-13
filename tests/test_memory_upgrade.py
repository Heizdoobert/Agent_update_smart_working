"""Upgrade tests: persistent semantic_memories (WAL), semantic dedup, RRF hybrid search, parent-child expansion."""

from __future__ import annotations

import json
import sqlite3
import threading

import pytest

from agent_system.core.contracts import TraceRecord
from agent_system.core.truncator import ContextBudget
from agent_system.memory import embedder
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.scratchpad import WorkingScratchpad
from agent_system.memory.semantic import SemanticMemory
from agent_system.reflection.reflector import SelfReflector
from agent_system.storage.sqlite_store import SQLiteStore

# Deterministic fake embedder vocabulary for RRF tests.
WORDS = ["alpha", "beta", "gamma", "delta"]


def _cos(a, b):
    import math

    d = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return d / (na * nb) if na and nb else 0.0


# ── 1. SQLite WAL persistence ────────────────────────────────────────────


def test_semantic_memories_persist_across_restart_wal(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)  # pure keyword path
    db_path = tmp_path / "m.db"
    store = SQLiteStore(db_path)
    mem = SemanticMemory(store)
    mem.index_document("persist-1", "Deploy pipeline rollback procedure for production releases", metadata={"task_id": "T-PERSIST"})

    # WAL mode must be active
    conn = sqlite3.connect(db_path)
    mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    conn.close()
    assert mode.lower() == "wal"

    # Row must be in the persistent table (not only in-memory)
    conn = sqlite3.connect(db_path)
    row = conn.execute(
        "SELECT item_id, content, source_task_id FROM semantic_memories WHERE item_id = ?;", ("persist-1",)
    ).fetchone()
    conn.close()
    assert row is not None
    assert row[0] == "persist-1"
    assert "rollback" in row[1]
    assert row[2] == "T-PERSIST"

    # Simulate process restart: fresh store + fresh SemanticMemory over the same file
    mem2 = SemanticMemory(SQLiteStore(db_path))
    res = mem2.search("rollback procedure", top_k=1)
    assert len(res) == 1
    assert res[0].item_id == "persist-1"
    assert res[0].source_task_id == "T-PERSIST"


# ── 2. Semantic deduplication (cosine >= 0.90) ───────────────────────────


def test_semantic_dedup_merges_near_duplicates(tmp_path, monkeypatch):
    vec1 = [0.0, 0.0, 0.0, 0.0, 1.0]
    vec2 = [0.1, 0.1, 0.1, 0.1, 1.0]
    assert _cos(vec1, vec2) >= 0.90  # premise

    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    mem = SemanticMemory(SQLiteStore(tmp_path / "d.db"))
    mem.index_document("orig", "Redis restore procedure from backup dump")

    # Now enable a fake embedder: first insert carries no vector, second one does
    def embed_seq(texts, query=False):
        t = texts[0]
        if t.startswith("Redis restore procedure from backup dump"):
            return [list(vec2)]  # near-duplicate of the stored vector
        return [list(vec1)]

    # seed the canonical vector onto the original row
    mem.store.execute_with_retry(
        lambda cur: cur.execute(
            "UPDATE semantic_memories SET embedding = ? WHERE item_id = 'orig';",
            (embedder.pack(vec1),),
        )
    )
    monkeypatch.setattr(embedder, "embed", embed_seq)

    mem.index_document("dup", "Redis restore procedure from backup dump", metadata={"task_id": "T-DUP"})

    conn = sqlite3.connect(str(tmp_path / "d.db"))
    rows = conn.execute("SELECT item_id, reinforcement_count, source_task_id FROM semantic_memories;").fetchall()
    conn.close()
    ids = {r[0] for r in rows}
    assert ids == {"orig"}, f"expected a merge into 'orig', got rows: {rows}"
    orig = next(r for r in rows if r[0] == "orig")
    assert orig[1] == 2  # reinforcement_count incremented 1 -> 2
    assert orig[2] == "T-DUP"  # source_task_id refreshed to the newest write


def test_dedup_below_threshold_inserts_new_row(tmp_path, monkeypatch):
    vec1 = [1.0, 0.0, 0.0, 0.0, 0.0]
    vec2 = [0.0, 1.0, 0.0, 0.0, 0.0]
    assert _cos(vec1, vec2) < 0.90

    def embed_seq(texts, query=False):
        t = texts[0]
        if "quantum" in t.lower():
            return [list(vec2)]
        return [list(vec1)]

    monkeypatch.setattr(embedder, "embed", embed_seq)
    mem = SemanticMemory(SQLiteStore(tmp_path / "d2.db"))
    mem.index_document("q1", "Quantum computing qubit coherence basics")
    mem.index_document("r1", "Redis restore procedure from dump")  # dissimilar -> separate row

    conn = sqlite3.connect(str(tmp_path / "d2.db"))
    ids = {r[0] for r in conn.execute("SELECT item_id FROM semantic_memories;").fetchall()}
    conn.close()
    assert ids == {"q1", "r1"}


# ── 3. Hybrid RRF search: with and without embedder ──────────────────────


def _count_embed(texts, query=False):
    """Deterministic bag-of-words fake embedder: vector = term occurrence counts."""
    out = []
    for t in texts:
        v = []
        for w in WORDS:
            v.append(float(t.lower().count(w)))
        out.append(v)
    return out


def test_rrf_with_embedder_ranks_semantic_hit_first(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", _count_embed)
    mem = SemanticMemory(SQLiteStore(tmp_path / "h.db"))
    mem.index_document("a", "alpha beta quantum computing notes")
    mem.index_document("b", "alpha alpha quantum physics lab")
    mem.index_document("c", "gamma delta unrelated filler text")

    res = mem.search("alpha quantum", top_k=2)
    # b has alpha x2 -> wins both keyword and vector branch
    assert res[0].item_id == "b"
    assert res[1].item_id == "a"
    # RRF scores must be present and ordered descending
    assert res[0].score >= res[1].score
    assert res[0].score > 0


def test_rrf_without_embedder_falls_back_to_keyword(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)  # embedder unavailable
    mem = SemanticMemory(SQLiteStore(tmp_path / "h2.db"))
    mem.index_document("a", "css button color styling guide")
    mem.index_document("b", "redis restore from dump procedure")
    mem.index_document("c", "restore button after css update")

    res = mem.search("redis restore", top_k=1)
    assert res[0].item_id == "b"  # 100% keyword branch, no crash

    # Both b and c share "restore" -> both must be returned, b first (also has 'redis')
    res2 = mem.search("restore", top_k=2)
    assert {r.item_id for r in res2} == {"b", "c"}
    assert res2[0].item_id == "b"


def test_rrf_vector_branch_lifts_keyword_invisible_doc(tmp_path, monkeypatch):
    """Prove the vector branch contributes: a doc with NO keyword match for the
    query still surfaces because its embedding is close to the query embedding."""

    def embed_by_marker(texts, query=False):
        out = []
        for t in texts:
            tl = t.lower()
            if "neuralnetmark" in tl:
                out.append([1.0, 0.0])
            elif "neural network" in tl:
                out.append([1.0, 0.0])
            elif "lecture" in tl:
                out.append([0.05, 0.1])
            elif "lab" in tl:
                out.append([0.0, 0.1])
            else:  # the query itself
                out.append([1.0, 0.0])
        return out

    monkeypatch.setattr(embedder, "embed", embed_by_marker)
    mem = SemanticMemory(SQLiteStore(tmp_path / "h4.db"))
    mem.index_document("A", "deep learning neural network neuralnetmark")   # keyword-invisible, vector-strong
    mem.index_document("B", "quantum physics lab bmark")                    # keyword hit
    mem.index_document("C", "quantum physics lecture cmark")                # keyword hit

    # Hybrid: A must appear even though it shares no keyword with the query
    res = mem.search("quantum physics lab", top_k=3)
    assert "A" in {r.item_id for r in res}, "vector branch must lift a keyword-invisible doc"

    # Control: with the embedder disabled, A is invisible (pure keyword ranking)
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    mem2 = SemanticMemory(SQLiteStore(tmp_path / "h4b.db"))
    mem2.index_document("A", "deep learning neural network neuralnetmark")
    mem2.index_document("B", "quantum physics lab bmark")
    mem2.index_document("C", "quantum physics lecture cmark")
    res2 = mem2.search("quantum physics lab", top_k=3)
    assert "A" not in {r.item_id for r in res2}, "keyword-only search must not surface A"


# ── 4. Parent-child expansion + ContextBudget ────────────────────────────


def test_parent_child_expansion_and_budget(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    store = SQLiteStore(tmp_path / "p.db")
    episodic = EpisodicMemory(store)
    episodic.record_trace(TraceRecord(task_id="task-P1", step_index=0, action="build", observation="artifact ready"))
    episodic.record_trace(TraceRecord(task_id="task-P1", step_index=1, action="deploy", observation="green", done=True))
    episodic.record_recipe("ISSUE-9", "re-run pipeline with --force flag")

    mem = SemanticMemory(store)
    # Only one doc, so it is guaranteed top-1 -> expansion applies
    mem.index_document("p1", "Deploy zebra release failed", metadata={"task_id": "task-P1", "issue_key": "ISSUE-9"})

    res = mem.search("deploy zebra release", top_k=1, expand_parents=True)
    assert len(res) == 1
    top = res[0]
    # Top-1 expansion must contain the parent trace AND the recipe
    assert "[PARENT TRACE task-P1]" in top.content
    assert "[RECOVERY RECIPE ISSUE-9]" in top.content
    assert "build" in top.content and "artifact ready" in top.content
    assert "re-run pipeline with --force flag" in top.content
    # Trace text (parent portion) is truncated to EPISODIC_PARENT_BYTES
    trace_portion = top.content.split("[PARENT TRACE task-P1]")[1]
    assert len(trace_portion.encode("utf-8")) <= ContextBudget.EPISODIC_PARENT_BYTES


def test_rank4_and_beyond_clamped_to_insight_size(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    store = SQLiteStore(tmp_path / "p2.db")
    episodic = EpisodicMemory(store)
    # Parent traces exist for task-A/B/C (so top-3 expansion can show them);
    # d4 has no parent -> rank 4 must be a plain clamped insight.
    for tid in ("task-A", "task-B", "task-C"):
        episodic.record_trace(TraceRecord(task_id=tid, step_index=0, action=f"act-{tid}", observation=f"obs-{tid}"))

    mem = SemanticMemory(store)
    for i, tid in enumerate(["task-A", "task-B", "task-C", None], start=1):
        meta = {"task_id": tid} if tid else {}
        mem.index_document(f"d{i}", f"zebra shared term number {i}", metadata=meta)

    res = mem.search("zebra shared", top_k=4, expand_parents=True)
    assert len(res) == 4
    # Rank 4 (last) must be clamped to insight size and carry no parent block
    last = res[-1]
    assert last.source_task_id is None
    assert "[PARENT TRACE" not in last.content
    assert len(last.content) <= ContextBudget.INSIGHT_MAX_CHARS + len("\n... [TRUNCATED]") + 2
    # At least one of the top-3 was expanded with a parent trace
    expanded = [r for r in res[:3] if r.source_task_id and "[PARENT TRACE" in r.content]
    assert len(expanded) >= 1


def test_vector_only_hit_still_expands_parent_trace(tmp_path, monkeypatch):
    """A hit that surfaces ONLY via the vector branch (zero keyword overlap) must
    still carry its source_task_id and expand its parent trace.

    Regression guard: _vector_search built MemoryItem without source_task_id, so a
    vector-only top hit silently skipped parent expansion despite expand_parents.
    """
    # Query words share NO token with any doc; the fake embedder maps the query
    # and D1 onto the same unit vector (cosine 1.0) and decoys orthogonally.
    def embed_by_marker(texts, query=False):
        out = []
        for t in texts:
            tl = t.lower()
            if "rollback" in tl:            # D1 -> target vector
                out.append([1.0, 0.0])
            elif "quantum" in tl:           # D2 decoy -> orthogonal
                out.append([0.0, 1.0])
            else:                           # query "zorp quibble" + D3 -> target vector / zero
                out.append([1.0, 0.0] if "zorp" in tl else [0.0, 0.0])
        return out

    monkeypatch.setattr(embedder, "embed", embed_by_marker)
    store = SQLiteStore(tmp_path / "vp.db")
    episodic = EpisodicMemory(store)
    # Parent trace carries a sentinel only present in the original doc, not the chunk.
    episodic.record_trace(
        TraceRecord(task_id="task-VEC", step_index=0, action="build",
                    observation="VECTOR-PARENT-SENTINEL artifact ready", done=True)
    )

    mem = SemanticMemory(store)
    mem.index_document("D1", "deploy rollback procedure", metadata={"task_id": "task-VEC"})
    mem.index_document("D2", "quantum physics lab notes", metadata={"task_id": "task-D2"})
    mem.index_document("D3", "unrelated lecture filler", metadata={})

    # "zorp quibble" matches nothing by keyword -> D1 can only rank via the vector branch.
    res = mem.search("zorp quibble", top_k=1, expand_parents=True)
    assert len(res) == 1
    top = res[0]
    assert top.item_id == "D1", "vector-only hit must be the top result"
    assert top.source_task_id == "task-VEC", "vector-only hit must retain source_task_id"
    assert "[PARENT TRACE task-VEC]" in top.content, "parent expansion must run on vector-only hits"
    assert "VECTOR-PARENT-SENTINEL" in top.content, "parent text must come from the traces table"


def test_format_for_prompt_ordering_anti_lost_in_middle(tmp_path, monkeypatch):
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    store = SQLiteStore(tmp_path / "f.db")
    mem = SemanticMemory(store)
    for i in range(1, 5):
        mem.index_document(f"ord-{i}", f"zebra subject uniqueword{i} body text", metadata={"task_id": f"t{i}"})

    res = mem.search("zebra subject", top_k=4, expand_parents=True)
    assert len(res) == 4
    block = mem.format_for_prompt(results=res, query="zebra subject")
    assert block, "prompt block must not be empty"

    # Top-1 first, Top-2 last, rest in the middle
    first_block = block.split("\n\n## Long-term Memory")[0]
    assert f"(item: {res[0].item_id})" in first_block
    assert block.rstrip().endswith(f"{res[1].content}".splitlines()[-1]) or f"(item: {res[1].item_id})" in block.rsplit("## Long-term Memory", 1)[-1]

    # Total block must respect the 256k-model prompt budget
    assert len(block.encode("utf-8")) <= ContextBudget.TOTAL_MEMORY_PROMPT_BYTES


# ── 5. Reflection loop attaches source_task_id / source_issue_key ────────


def test_reflector_persists_insight_with_parent_keys(tmp_path, monkeypatch):
    from agent_system.reflection.adapters.python_ast import PythonAstCritic
    from agent_system.reflection.critic import CriticEngine

    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    store = SQLiteStore(tmp_path / "r.db")
    calls: list[dict] = []

    class RecordingMemory:
        def __init__(self, real):
            self._real = real

        def index_document(self, item_id, content, category="general", score=1.0, metadata=None):
            calls.append({"item_id": item_id, "content": content, "category": category, "metadata": metadata or {}})
            return self._real.index_document(item_id, content, category, score, metadata)

    mem = RecordingMemory(SemanticMemory(store))
    critic = CriticEngine([PythonAstCritic()])
    reflector = SelfReflector(critic, max_iterations=1, semantic=mem, task_id="task-R1", issue_key="ISSUE-R1")
    result = reflector.reflect_and_patch("import pdb\n\ndef f():\n    return pdb")

    assert result.success is False
    assert result.insight_id is not None
    assert len(calls) == 1
    assert calls[0]["metadata"].get("source_task_id") == "task-R1"
    assert calls[0]["metadata"].get("source_issue_key") == "ISSUE-R1"

    # ...and the row must be retrievable with its parent keys
    res = mem._real.search("pdb", top_k=1)
    assert res and res[0].source_task_id == "task-R1"


# ── Scratchpad per-step budget (SCRATCHPAD_STEP_BYTES) ─────────────────────────

def test_scratchpad_small_values_unaffected(tmp_path):
    from agent_system.memory.scratchpad import WorkingScratchpad

    pad = WorkingScratchpad()
    pad.set("counter", 1)
    pad.set("flag", True)
    pad.set("name", "data_pipeline")
    pad.set("cfg", {"a": 1, "b": [1, 2, 3]})
    assert pad.get("counter") == 1
    assert pad.get("flag") is True
    assert pad.get("name") == "data_pipeline"
    assert pad.get("cfg") == {"a": 1, "b": [1, 2, 3]}


def test_scratchpad_oversized_str_clamped_to_step_budget(tmp_path):
    from agent_system.core.truncator import ContextBudget
    from agent_system.memory.scratchpad import WorkingScratchpad

    big = "x" * (ContextBudget.SCRATCHPAD_STEP_BYTES * 3)
    pad = WorkingScratchpad()
    pad.set("obs", big)
    stored = pad.get("obs")
    assert isinstance(stored, str)
    assert len(stored.encode("utf-8")) <= ContextBudget.SCRATCHPAD_STEP_BYTES
    assert "[TRUNCATED]" in stored


def test_scratchpad_oversized_structured_clamped_without_crash(tmp_path):
    from agent_system.core.truncator import ContextBudget
    from agent_system.memory.scratchpad import WorkingScratchpad

    big_list = ["y" * 2000 for _ in range(20)]  # ~40KB JSON
    pad = WorkingScratchpad()
    pad.set("trace", big_list)
    stored = pad.get("trace")
    # Truncator returns truncated text (or JSON string) — must fit budget and not crash
    assert len(str(stored).encode("utf-8")) <= ContextBudget.SCRATCHPAD_STEP_BYTES


# ── Gate 2 mutation killers: WorkingScratchpad and EpisodicMemory ─────────
# Observable boundaries: byte budget (exact / +1 / multibyte / split sequence),
# session isolation and lock scope, copy semantics, and real SQLite round-trips
# including raw-column checks for the JSON encoding and boolean storage.

_BUDGET = ContextBudget.SCRATCHPAD_STEP_BYTES


def test_scratchpad_default_session_matches_explicit_default_name():
    pad = WorkingScratchpad()
    pad.set("k", "v")
    assert pad.get("k", session_id="default") == "v"
    assert pad.has("k", session_id="default") is True
    assert pad.export_dict() == pad.export_dict("default") == {"k": "v"}


def test_scratchpad_get_and_has_missing_keys_use_default():
    pad = WorkingScratchpad()
    assert pad.get("missing") is None
    assert pad.get("missing", "fallback") == "fallback"
    assert pad.get("missing", default=0, session_id="s") == 0
    assert pad.has("missing") is False


def test_scratchpad_delete_reports_presence_and_removes_only_that_key():
    pad = WorkingScratchpad()
    pad.set("a", 1)
    pad.set("b", 2)
    assert pad.delete("a") is True
    assert pad.has("a") is False
    assert pad.get("b") == 2
    assert pad.delete("a") is False
    assert pad.delete("never-set") is False


def test_scratchpad_sessions_are_isolated_and_delete_is_scoped():
    pad = WorkingScratchpad()
    pad.set("k", "default-val")
    pad.set("k", "s-val", session_id="s")
    assert pad.get("k") == "default-val"
    assert pad.get("k", session_id="s") == "s-val"
    assert pad.delete("k", session_id="s") is True
    assert pad.has("k", session_id="s") is False
    assert pad.get("k") == "default-val"
    assert pad.export_dict("s") == {}


def test_scratchpad_export_is_detached_copy_and_unknown_session_is_empty():
    pad = WorkingScratchpad()
    pad.set("a", 1)
    assert pad.export_dict("never-seen") == {}
    snapshot = pad.export_dict()
    snapshot["a"] = 99
    snapshot["ghost"] = True
    assert pad.export_dict() == {"a": 1}


def test_scratchpad_clear_is_scoped_to_one_session():
    pad = WorkingScratchpad()
    pad.set("a", 1)
    pad.set("a", 2, session_id="s")
    pad.clear("s")
    assert pad.export_dict("s") == {}
    assert pad.export_dict() == {"a": 1}
    pad.clear()
    assert pad.export_dict() == {}
    pad.clear("never-seen")
    assert pad.export_dict("never-seen") == {}


@pytest.mark.parametrize("op", ["set", "get", "has", "delete", "export_dict", "clear"])
def test_scratchpad_operations_wait_for_their_own_session_lock(op):
    # Another thread holds session "s"; an operation on "s" must block until release,
    # while the default session is not affected. Deterministic: a blocked worker
    # cannot finish before the holder releases.
    pad = WorkingScratchpad()
    pad.set("k", "v", session_id="s")
    holding = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with pad.session("s"):
            holding.set()
            release.wait(10)

    calls = {
        "set": lambda: pad.set("k", "w", session_id="s"),
        "get": lambda: pad.get("k", session_id="s"),
        "has": lambda: pad.has("k", session_id="s"),
        "delete": lambda: pad.delete("k", session_id="s"),
        "export_dict": lambda: pad.export_dict("s"),
        "clear": lambda: pad.clear("s"),
    }
    done = threading.Event()

    def worker() -> None:
        calls[op]()
        done.set()

    holder_thread = threading.Thread(target=holder)
    holder_thread.start()
    assert holding.wait(10)
    worker_thread = threading.Thread(target=worker, daemon=True)
    worker_thread.start()
    blocked = not done.wait(0.3)
    release.set()
    holder_thread.join(10)
    worker_thread.join(10)
    assert blocked, f"{op} on session 's' ran while another thread held session 's'"
    assert done.is_set()


def test_scratchpad_scalars_and_small_values_pass_through_unchanged():
    pad = WorkingScratchpad()
    pad.set("n", 5)
    pad.set("flag", False)
    pad.set("none", None)
    pad.set("small", {"k": "v"})
    assert pad.get("n") == 5
    assert pad.get("flag") is False
    assert pad.has("none") is True and pad.get("none") is None
    assert pad.get("small") == {"k": "v"}


def test_scratchpad_exact_budget_values_are_not_truncated():
    pad = WorkingScratchpad()
    pad.set("text", "a" * _BUDGET)
    pad.set("bytes", b"b" * _BUDGET)
    payload = {"k": "x" * (_BUDGET - len('{"k": ""}'))}
    assert len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) == _BUDGET
    pad.set("payload", payload)
    assert pad.get("text") == "a" * _BUDGET
    assert pad.get("bytes") == b"b" * _BUDGET
    assert pad.get("payload") == payload


def test_scratchpad_oversized_bytes_are_cut_with_marker_and_no_decode_crash():
    # 3-byte characters: the budget cut lands inside a character, which errors="ignore" drops.
    pad = WorkingScratchpad()
    pad.set("b", "€".encode() * _BUDGET)
    got = pad.get("b")
    assert got.endswith("… [TRUNCATED]")
    assert got[: -len("… [TRUNCATED]")] == "€" * (_BUDGET // 3)


def test_scratchpad_oversized_multibyte_text_is_clamped_to_budget():
    pad = WorkingScratchpad()
    pad.set("t", "é" * _BUDGET)  # 2 bytes per character
    got = pad.get("t")
    assert isinstance(got, str)
    assert _BUDGET // 2 < len(got.encode("utf-8")) <= _BUDGET
    assert "�" not in got


def test_scratchpad_budget_counts_utf8_bytes_not_json_escapes():
    # ~0.75 budget as UTF-8 but ~1.5 budget once JSON escapes it: must be kept whole.
    value = {"t": "ệ" * (_BUDGET // 4)}
    assert len(json.dumps(value, ensure_ascii=False).encode("utf-8")) <= _BUDGET
    assert len(json.dumps(value).encode("utf-8")) > _BUDGET
    pad = WorkingScratchpad()
    pad.set("v", value)
    assert pad.get("v") == value


class _Opaque:
    def __repr__(self) -> str:
        return "OPAQUE" + "x" * (2 * _BUDGET)


def test_scratchpad_json_path_counts_utf8_bytes_for_raw_unicode_separators():
    # U+2028 is 3 bytes raw in JSON but 6 chars once repr()-escaped: the JSON
    # payload fits the budget and must be returned whole, not via the repr fallback.
    value = {"sep": "\u2028" * 4000}
    assert len(json.dumps(value, ensure_ascii=False).encode("utf-8")) <= _BUDGET
    assert len(str(value).encode("utf-8")) > _BUDGET
    pad = WorkingScratchpad()
    pad.set("sep", value)
    assert pad.get("sep") == value


def test_scratchpad_first_use_of_session_keeps_one_lock():
    # A brand-new session: the holder's lock must be the one later callers contend on.
    pad = WorkingScratchpad()
    holding = threading.Event()
    release = threading.Event()

    def holder() -> None:
        with pad.session("fresh"):
            holding.set()
            release.wait(10)

    holder_thread = threading.Thread(target=holder)
    holder_thread.start()
    assert holding.wait(10)
    done = threading.Event()
    worker_thread = threading.Thread(target=lambda: (pad.set("k", "v", session_id="fresh"), done.set()), daemon=True)
    worker_thread.start()
    blocked = not done.wait(0.3)
    release.set()
    holder_thread.join(10)
    worker_thread.join(10)
    assert blocked, "a write to a brand-new session bypassed the lock held by session()"


def test_scratchpad_unserializable_structure_falls_back_to_repr_and_clamps():
    pad = WorkingScratchpad()
    pad.set("o", {"o": _Opaque()})
    got = pad.get("o")
    assert isinstance(got, str)
    assert got.startswith("{'o': OPAQUE")
    assert _BUDGET // 2 < len(got.encode("utf-8")) <= _BUDGET  # clamped to the budget, not a smaller default


def test_episodic_trace_roundtrip_preserves_every_field(tmp_path):
    mem = EpisodicMemory(SQLiteStore(tmp_path / "ep.db"))
    original = TraceRecord(
        task_id="T-1",
        step_index=2,
        action="grep",
        observation="3 hits",
        reward=0.5,
        done=True,
        timestamp=1234.5,
        metadata={"tool": "grep", "n": 3},
    )
    mem.record_trace(original)
    assert mem.get_traces("T-1") == [original]


def test_episodic_trace_storage_encoding_and_explicit_timestamp(tmp_path):
    store = SQLiteStore(tmp_path / "ep.db")
    mem = EpisodicMemory(store)
    mem.record_trace(TraceRecord("T-2", 0, "a", "o", done=False, timestamp=77.25, metadata={"lang": "Việt"}))
    mem.record_trace(TraceRecord("T-2", 1, "b", "o", done=True))  # timestamp 0.0 -> stamped now
    conn = sqlite3.connect(str(store.db_path))
    try:
        rows = conn.execute("SELECT step_index, done, timestamp, metadata_json FROM traces WHERE task_id='T-2' ORDER BY step_index").fetchall()
    finally:
        conn.close()
    assert rows[0][:3] == (0, 0, 77.25)
    assert rows[0][3] == '{"lang": "Việt"}'  # raw UTF-8, not \u escapes
    assert rows[1][1] == 1
    assert rows[1][2] > 1_000_000_000  # wall-clock stamp, not 0.0 or None


def test_episodic_traces_ordered_by_step_and_scoped_to_task(tmp_path):
    mem = EpisodicMemory(SQLiteStore(tmp_path / "ep.db"))
    mem.record_trace(TraceRecord("T-3", 2, "c", "o", timestamp=3.0))
    mem.record_trace(TraceRecord("T-3", 0, "a", "o", timestamp=1.0))
    mem.record_trace(TraceRecord("T-3", 1, "b", "o", timestamp=2.0))
    mem.record_trace(TraceRecord("OTHER", 0, "z", "o", timestamp=9.0))
    assert [t.step_index for t in mem.get_traces("T-3")] == [0, 1, 2]
    assert [t.action for t in mem.get_traces("T-3")] == ["a", "b", "c"]
    assert mem.get_traces("unknown-task") == []


def test_episodic_null_metadata_row_reads_as_empty_dict(tmp_path):
    store = SQLiteStore(tmp_path / "ep.db")
    mem = EpisodicMemory(store)
    conn = sqlite3.connect(str(store.db_path))
    conn.execute(
        "INSERT INTO traces (task_id, step_index, action, observation, reward, done, timestamp, metadata_json) "
        "VALUES ('T-4', 0, 'a', 'o', 0.0, 0, 1.0, NULL)"
    )
    conn.commit()
    conn.close()
    (trace,) = mem.get_traces("T-4")
    assert trace.metadata == {}


def test_episodic_recipe_record_lookup_and_reinforcement(tmp_path):
    mem = EpisodicMemory(SQLiteStore(tmp_path / "ep.db"))
    assert mem.lookup_recipe("E-1") is None
    mem.record_recipe("E-1", "restart worker", tags=["infra", "Việt"])
    first = mem.lookup_recipe("E-1")
    assert first is not None
    assert first["issue_key"] == "E-1"
    assert first["recipe"] == "restart worker"
    assert first["tags"] == ["infra", "Việt"]
    assert first["success_count"] == 1
    assert first["last_used"] > 1_000_000_000

    mem.record_recipe("E-1", "restart worker v2")
    second = mem.lookup_recipe("E-1")
    assert second["recipe"] == "restart worker v2"
    assert second["tags"] == []  # tags replaced by the new (default empty) list
    assert second["success_count"] == 2
    assert second["last_used"] >= first["last_used"]


def test_episodic_recipe_tags_stored_as_utf8_and_null_tags_read_empty(tmp_path):
    store = SQLiteStore(tmp_path / "ep.db")
    mem = EpisodicMemory(store)
    mem.record_recipe("E-2", "r", tags=["Việt"])
    conn = sqlite3.connect(str(store.db_path))
    raw_tags = conn.execute("SELECT tags_json FROM recovery_recipes WHERE issue_key='E-2'").fetchone()[0]
    conn.execute(
        "INSERT INTO recovery_recipes (issue_key, recipe, tags_json, success_count, last_used) "
        "VALUES ('E-3', 'r3', NULL, 1, 1.0)"
    )
    conn.commit()
    conn.close()
    assert raw_tags == '["Việt"]'
    assert mem.lookup_recipe("E-3")["tags"] == []
