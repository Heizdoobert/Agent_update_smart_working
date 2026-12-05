"""Tests for the MCP gateway upgrade: 16KB/48KB budgets, JSON-safe truncation,
agent_memory_search detail_level, agent_memory_index issue_key, agent_context_prepare."""

import json

import pytest

from agent_system.core.contracts import TraceRecord
from agent_system.core.truncator import ContextBudget
from agent_system.mcp.server import MCPServer
from agent_system.mcp.tools import CognitiveToolsDispatcher, clear_skill_cache
from agent_system.memory import embedder
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory
from agent_system.storage.sqlite_store import SQLiteStore


@pytest.fixture(autouse=True)
def _isolate_default_db(tmp_path, monkeypatch):
    """Every test in this module runs against a throwaway DB.

    ``MCPServer()`` self-constructs a default ``SessionManager`` → ``SQLiteStore``
    whose path falls back to ``~/.agent_system/agent_system.db`` unless
    ``AGENT_SYSTEM_DB_DIR`` is set. Pinning it to ``tmp_path`` guarantees the
    bare ``MCPServer()`` test never creates or writes the user's real store.
    (Test-only guard; production default-on behaviour is unchanged.)
    """
    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Isolated DB + dispatcher with the embedder disabled (keyword-only search)."""
    monkeypatch.setattr(embedder, "embed", lambda t, query=False: None)
    clear_skill_cache()  # module-level registry cache must not leak across tests
    store = SQLiteStore(tmp_path / "mcp.db")
    dispatcher = CognitiveToolsDispatcher(root_path=tmp_path)
    dispatcher._store = store
    return {"tmp": tmp_path, "store": store, "dispatcher": dispatcher, "episodic": EpisodicMemory(store)}


# ── 1. >3KB outputs no longer cut at 3072, and stay valid JSON ──────────────


def test_dispatch_budgets_per_tool(env):
    d = env["dispatcher"]
    assert d._budget_for("agent_scan", {}) == ContextBudget.MCP_DEFAULT_BYTES
    assert d._budget_for("agent_memory_search", {"query": "x"}) == ContextBudget.MCP_DEFAULT_BYTES
    assert (
        d._budget_for("agent_memory_search", {"query": "x", "expand_parents": True})
        == ContextBudget.MCP_EXPANDED_BYTES
    )
    assert (
        d._budget_for("agent_memory_search", {"query": "x", "detail_level": "expanded"})
        == ContextBudget.MCP_EXPANDED_BYTES
    )
    assert d._budget_for("agent_context_prepare", {"goal": "x"}) == ContextBudget.MCP_EXPANDED_BYTES
    assert d._budget_for("agent_plan", {}) == ContextBudget.MCP_DEFAULT_BYTES


def test_shape_output_keeps_json_valid_under_default_budget():
    # 500 x 100 bytes = 50KB of JSON list, forced into the 16KB default budget
    big = [f"item-{i}".ljust(100, "x") for i in range(500)]
    out = CognitiveToolsDispatcher._shape_output(big, ContextBudget.MCP_DEFAULT_BYTES)
    parsed = json.loads(out)
    assert isinstance(parsed, list)
    assert len(parsed) > 20  # far more items survived than the old 3KB cap would allow
    assert len(out.encode("utf-8")) <= ContextBudget.MCP_DEFAULT_BYTES
    # old 3KB cap would have kept only ~29 items; we must be clearly above it
    assert len(parsed) > 29


def test_agent_scan_output_exceeds_3kb_and_still_valid_json(env):
    rules = "\n".join(
        f"- convention number {i}: always validate the incoming payload against the manifest schema before dispatching it to the worker pool and log the result"
        for i in range(20)
    )
    (env["tmp"] / "README.md").write_text(f"# Rules\n\n## Coding rules\n\n{rules}\n")
    out = env["dispatcher"].dispatch("agent_scan", {"root": str(env["tmp"])})
    assert len(out.encode("utf-8")) > 3072, "fixture must genuinely exceed the old 3KB cap"
    parsed = json.loads(out)
    assert "detected_rules" in parsed
    assert len(parsed["detected_rules"]) >= 20
    assert len(out.encode("utf-8")) <= ContextBudget.MCP_DEFAULT_BYTES


def test_memory_search_large_output_valid_json_beyond_3kb(env):
    mem = SemanticMemory(store=env["store"])
    for i in range(8):
        body = f"zebra release pipeline note {i}: " + "context detail " * 40  # ~560 bytes each
        mem.index_document(f"ms-{i}", body, category="core_knowledge")

    # expanded mode: top-3 carry full content; total output must beat the old 3KB cap
    out = env["dispatcher"].dispatch(
        "agent_memory_search", {"query": "zebra release pipeline", "top_k": 8, "detail_level": "expanded"}
    )
    assert len(out.encode("utf-8")) > 3072
    parsed = json.loads(out)
    assert len(parsed) == 8
    for item in parsed:
        for key in ("item_id", "score", "content", "source_task_id", "source_issue_key", "reinforcement_count"):
            assert key in item
    # top-3 (ranks with expansion right) keep full content — no 200-char slice
    for item in parsed[:3]:
        assert "TRUNCATED" not in item["content"]
        assert len(item["content"]) > 200


# ── 2. detail_level=expanded returns full parent context ────────────────────


def test_memory_search_summary_mode_valid_json_beyond_3kb(env):
    mem = SemanticMemory(store=env["store"])
    for i in range(10):
        body = f"knit automation quirk number {i}: " + "repro detail " * 12  # ~160 bytes, each <200-char insight clamp
        mem.index_document(f"sum-{i}", body, category="core_knowledge")

    out = env["dispatcher"].dispatch("agent_memory_search", {"query": "knit automation quirk", "top_k": 10})
    assert len(out.encode("utf-8")) > 3072, "10 clamped insights must no longer be cut at the old 3072-byte cap"
    parsed = json.loads(out)
    assert len(parsed) == 10
    for item in parsed:
        assert len(item["content"]) >= 140  # full clamped insight, not a 200-char hard slice


def test_memory_search_expanded_keeps_full_parent_context(env):
    episodic = EpisodicMemory(env["store"])
    trace_body = "\n".join(f"step-{i} did something measurable for the pipeline" for i in range(60))
    episodic.record_trace(TraceRecord(task_id="task-EXP", step_index=0, action="build", observation=trace_body))
    episodic.record_recipe("ISSUE-7", "re-run the pipeline with --force and clear the stale cache")

    mem = SemanticMemory(store=env["store"])
    mem.index_document("exp-1", "Pipeline failed during deploy phase", metadata={"task_id": "task-EXP", "issue_key": "ISSUE-7"})

    # summary mode: no parent expansion
    out_summary = env["dispatcher"].dispatch("agent_memory_search", {"query": "pipeline failed", "detail_level": "summary"})
    parsed_s = json.loads(out_summary)
    assert len(parsed_s) == 1
    assert "[PARENT TRACE" not in parsed_s[0]["content"]

    # expanded mode: full parent trace + recipe, uncut
    out = env["dispatcher"].dispatch("agent_memory_search", {"query": "pipeline failed", "detail_level": "expanded"})
    parsed = json.loads(out)
    assert len(parsed) == 1
    content = parsed[0]["content"]
    assert "[PARENT TRACE task-EXP]" in content
    assert "[RECOVERY RECIPE ISSUE-7]" in content
    assert "step-59 did something measurable" in content  # tail of trace: not cut at 200 chars
    assert "re-run the pipeline with --force" in content
    assert len(content) > 200
    assert parsed[0]["source_task_id"] == "task-EXP"
    assert parsed[0]["source_issue_key"] == "ISSUE-7"

    # expand_parents flag alone also works (backward-compatible path)
    out_flag = env["dispatcher"].dispatch("agent_memory_search", {"query": "pipeline failed", "expand_parents": True})
    assert "[PARENT TRACE task-EXP]" in json.loads(out_flag)[0]["content"]


# ── 3. agent_context_prepare in both modes ──────────────────────────────────


def _seed_context_env(env):
    episodic = EpisodicMemory(env["store"])
    episodic.record_trace(TraceRecord(task_id="task-CP", step_index=0, action="build", observation="artifact ready, deploy green"))
    episodic.record_recipe("ISSUE-CP", "restart the listener service before re-queueing")
    mem = SemanticMemory(store=env["store"])
    mem.index_document("cp-1", "FLOW listener drops queued tasks when the service is stale",
                       metadata={"task_id": "task-CP", "issue_key": "ISSUE-CP"})
    skill_dir = env["tmp"] / "flow-listener-fix"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: flow-listener-fix\ndescription: Fix stale FLOW listener task queue issues\ntags: [flow, listener]\n---\nRestart the listener.\n"
    )


def test_context_prepare_expanded_mode(env):
    _seed_context_env(env)
    out = env["dispatcher"].dispatch("agent_context_prepare", {"goal": "fix stale flow listener task queue", "root": str(env["tmp"])})
    assert len(out.encode("utf-8")) <= ContextBudget.MCP_EXPANDED_BYTES
    parsed = json.loads(out)
    assert parsed["goal"].startswith("fix stale flow listener")
    assert parsed["detail_level"] == "expanded"
    assert set(parsed) >= {"goal", "detail_level", "memories", "matched_skills", "budget_info"}
    assert len(parsed["memories"]) >= 1
    top = parsed["memories"][0]
    assert "cp-1" in top["item_id"]
    assert "[PARENT TRACE task-CP]" in top["content"]
    assert "[RECOVERY RECIPE ISSUE-CP]" in top["content"]
    assert "restart the listener service" in top["content"]
    assert isinstance(parsed["matched_skills"], list)
    assert parsed["budget_info"]["bytes_used"] <= parsed["budget_info"]["budget_bytes"] == ContextBudget.MCP_EXPANDED_BYTES


def test_context_prepare_summary_mode(env):
    _seed_context_env(env)
    out = env["dispatcher"].dispatch("agent_context_prepare", {"goal": "fix stale flow listener task queue", "detail_level": "summary"})
    parsed = json.loads(out)
    assert parsed["detail_level"] == "summary"
    assert len(parsed["memories"]) >= 1
    # summary mode: no parent expansion, content clamped to insight size
    top = parsed["memories"][0]
    assert "[PARENT TRACE" not in top["content"]
    assert len(top["content"]) <= ContextBudget.INSIGHT_MAX_CHARS + len("\n... [TRUNCATED]") + 2
    assert "matched_skills" in parsed and "budget_info" in parsed


def test_context_prepare_rejects_empty_goal(env):
    out = env["dispatcher"].dispatch("agent_context_prepare", {"goal": "   "})
    assert json.loads(out) == {"error": "empty goal"}


# ── 3b. _match_skills: hybrid discovery, instructions snippet, registry cache ──


def test_match_skills_returns_instructions_snippet_and_reuses_cache(env):
    d = env["dispatcher"]
    skill_dir = env["tmp"] / "cache-warmup-skill"
    skill_dir.mkdir()
    body = "Step one: flush the queue. " * 30  # ~750 chars, exceeds the 200-char snippet
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: queue-flusher\ndescription: Flush stale task queue backlogs\n"
        f"tags: [queue, flush]\n---\n{body}\n",
        encoding="utf-8",
    )

    # Same registry instance on repeated lookups (cache by root)
    r1 = d._get_skill_registry(env["tmp"])
    r2 = d._get_skill_registry(env["tmp"])
    assert r1 is not None and r1 is r2

    # Default (summary): matched skill carries a 200-char instructions snippet
    matches = d._match_skills("flush stale task queue backlog", env["tmp"], expanded=False)
    assert any(m["name"] == "queue-flusher" for m in matches)
    hit = next(m for m in matches if m["name"] == "queue-flusher")
    assert hit["instructions"].startswith("Step one: flush the queue.")
    assert len(hit["instructions"]) <= 200

    # Expanded: full instructions body (registry strips the trailing space)
    full_instructions = d._get_skill_registry(env["tmp"]).get_skill("queue-flusher").instructions
    matches_x = d._match_skills("flush stale task queue backlog", env["tmp"], expanded=True)
    hit_x = next(m for m in matches_x if m["name"] == "queue-flusher")
    assert hit_x["instructions"] == full_instructions
    assert len(hit_x["instructions"]) > 200  # clearly the full body, not the snippet

    # Unknown root with no skills -> empty, no crash
    empty_root = env["tmp"] / "no-skills-here"
    empty_root.mkdir()
    assert d._match_skills("anything at all", empty_root) == []


# ── 4. agent_memory_index: 4KB cap + issue_key linkage ──────────────────────


def test_memory_index_wider_cap_and_issue_key(env):
    long_text = "insight about the mcp gateway budget upgrade: " + "word " * 400  # ~2.8KB, >512 chars
    out = env["dispatcher"].dispatch(
        "agent_memory_index", {"text": long_text, "task_id": "task-idx", "issue_key": "ISSUE-100"}
    )
    assert out == "indexed 1"

    mem = SemanticMemory(store=env["store"])
    res = mem.search("mcp gateway budget upgrade", top_k=1, expand_parents=True)
    assert len(res) == 1
    stored = res[0]
    assert stored.source_task_id == "task-idx"
    assert stored.source_issue_key == "ISSUE-100"
    assert stored.content == long_text, "must no longer be sliced at 512 chars"


def test_memory_index_empty_rejected(env):
    assert env["dispatcher"].dispatch("agent_memory_index", {"text": ""}) == "error: empty text"


# ── 5. Server-level: full MCP path returns valid JSON beyond 3KB ────────────


def test_mcp_server_tool_call_returns_valid_json_over_3kb(env, monkeypatch):
    monkeypatch.setattr(CognitiveToolsDispatcher, "store", property(lambda self: env["store"]))
    mem = SemanticMemory(store=env["store"])
    for i in range(8):
        mem.index_document(f"srv-{i}", f"zebra server doc {i}: " + ("payload detail " * 40))

    server = MCPServer()
    req = {
        "jsonrpc": "2.0",
        "id": 50,
        "method": "tools/call",
        "params": {"name": "agent_memory_search", "arguments": {"query": "zebra server doc", "top_k": 8, "detail_level": "expanded"}},
    }
    raw = server.handle_message(json.dumps(req))
    assert raw is not None
    resp = json.loads(raw)
    assert resp["result"]["isError"] is False
    text = resp["result"]["content"][0]["text"]
    assert len(text.encode("utf-8")) > 3072
    parsed = json.loads(text)
    assert len(parsed) == 8


def test_tools_schema_has_context_prepare():
    names = [t["name"] for t in CognitiveToolsDispatcher().get_tool_definitions()]
    assert "agent_context_prepare" in names
    schema = next(t for t in CognitiveToolsDispatcher().get_tool_definitions() if t["name"] == "agent_context_prepare")
    assert schema["inputSchema"]["required"] == ["goal"]
    assert schema["inputSchema"]["properties"]["detail_level"]["enum"] == ["summary", "expanded"]
    # backward compat: all pre-existing tools still present with their required params
    by_name = {t["name"]: t for t in CognitiveToolsDispatcher().get_tool_definitions()}
    assert by_name["agent_memory_search"]["inputSchema"]["required"] == ["query"]
    assert by_name["agent_scan"]["inputSchema"]["properties"]["root"]["type"] == "string"
    assert by_name["agent_plan"]["inputSchema"]["required"] == ["initial", "goal_key"]


def test_tools_schema_all_tools_declare_optional_session_id():
    # P1-1: every tool must advertise `session_id` so MCP clients can drive
    # Session Token Accounting — but it must stay OPTIONAL (never required).
    tools = CognitiveToolsDispatcher().get_tool_definitions()
    assert tools, "TOOLS_SCHEMA must not be empty"
    for t in tools:
        schema = t["inputSchema"]
        assert "session_id" in schema["properties"], f"{t['name']}: missing session_id in properties"
        assert (
            "session_id" not in schema.get("required", [])
        ), f"{t['name']}: session_id must NOT be required"
        assert schema["properties"]["session_id"]["type"] == "string"


def test_rank4plus_insight_clamped_by_chars_not_bytes(env):
        # P1-2: a 250-char Vietnamese UTF-8 insight at rank 4+ must be clamped to
        # <= 200 CHARS (INSIGHT_MAX_CHARS), NOT cut early by a 200-BYTE budget.
        # Old code: truncate_text(max_bytes=200) -> Vietnamese UTF-8 (~2-3 bytes/char)
        # would cut at ~70-100 chars. New code: truncate_chars(max_chars=200) -> 200 chars.
        from agent_system.core.contracts import MemoryItem

        # Build a 250-char Vietnamese string (genuinely > 200 bytes in UTF-8)
        vn_text = "xây dựng hệ thống kiểm thử tự động cho pipeline phát triển phần mềm"
        # Repeat and slice to exactly 250 chars
        repeated = vn_text * 10
        vn_250 = repeated[:250]
        assert len(vn_250) == 250, "fixture must be exactly 250 chars"
        assert len(vn_250.encode("utf-8")) > 200, "fixture must exceed 200 bytes (proves it's a char-based test)"

        base = MemoryItem(item_id="vn-250", content=vn_250, category="test")
        mem = SemanticMemory(store=env["store"])
        # rank=4 triggers the clamp branch (rank > 3)
        item, _ = mem._finalize_item(base, rank=4, rrf_score=0.5, expand_parents=True)

        # Must be clamped to <= 200 chars (not cut early at ~70-100 chars by byte budget)
        assert len(item.content) <= 200, f"expected <=200 chars, got {len(item.content)}"
        assert len(item.content) > 150, f"cut too early (byte-based truncation?), got {len(item.content)} chars"
        # Truncation marker present
        assert "TRUNCATED" in item.content


# ── 6. Chặng 3: agent_plan memory-guided priors + unreachable-goal JSON ──────


def test_agent_plan_unreachable_goal_returns_clean_json(env):
    # goal_key "never_set" can never be produced by these actions -> plan is None.
    # Previously this crashed with AttributeError on plan.steps.
    out = env["dispatcher"].dispatch(
        "agent_plan",
        {
            "initial": {"ready": False},
            "goal_key": "never_set",
            "actions": [
                {"name": "prepare", "cost": 1.0, "preconditions": {"ready": False}, "effects": {"ready": True}},
            ],
        },
    )
    parsed = json.loads(out)
    assert parsed["plan_id"] is None
    assert parsed["status"] == "unreachable"
    assert parsed["score"] == 0.0
    assert parsed["step_count"] == 0
    assert parsed["steps"] == []
    assert isinstance(parsed["warnings"], list)


def test_agent_plan_avoids_action_with_recovery_recipe(env):
    # Two equal-cost branches; experience (recipe) must steer A* to build_safe.
    env["episodic"].record_recipe(
        "build_risky", "use build_safe instead: build_risky corrupted the artifact index"
    )
    out = env["dispatcher"].dispatch(
        "agent_plan",
        {
            "initial": {"auth": True},
            "goal_key": "done",
            "actions": [
                {"name": "build_safe", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
                {"name": "build_risky", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
            ],
        },
    )
    parsed = json.loads(out)
    assert parsed["plan_id"] is not None
    step_names = [s["action"] for s in parsed["steps"]]
    assert "build_safe" in step_names
    assert "build_risky" not in step_names
    # recovery recipe surfaced as memory_warnings
    assert any(w["action"] == "build_risky" and "build_safe" in w["recipe"] for w in parsed["memory_warnings"])


def test_agent_plan_use_memory_priors_false_skips_recipe_penalty(env):
    env["episodic"].record_recipe(
        "build_risky", "use build_safe instead: build_risky corrupted the artifact index"
    )
    # Flag off -> plain A*, no prior, no memory_warnings key.
    out = env["dispatcher"].dispatch(
        "agent_plan",
        {
            "initial": {"auth": True},
            "goal_key": "done",
            "actions": [
                {"name": "build_safe", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
                {"name": "build_risky", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
            ],
            "use_memory_priors": False,
        },
    )
    parsed = json.loads(out)
    assert parsed["plan_id"] is not None
    assert "memory_warnings" not in parsed
