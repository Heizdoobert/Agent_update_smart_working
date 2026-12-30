"""Tests for the MCP gateway upgrade: 16KB/48KB budgets, JSON-safe truncation,
agent_memory_search detail_level, agent_memory_index issue_key, agent_context_prepare."""

import io
import json
from pathlib import Path

import pytest

from agent_system.core.contracts import TraceRecord
from agent_system.core.truncator import ContextBudget, StructuralTruncator
from agent_system.mcp.server import MCPServer
from agent_system.mcp.tools import CognitiveToolsDispatcher, clear_skill_cache
from agent_system.memory import embedder
from agent_system.memory.episodic import EpisodicMemory
from agent_system.memory.semantic import SemanticMemory, checkout_of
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
    for item in (parsed[0], parsed[-1], parsed[1]):  # ranks 1, 2, 3 in sandwich order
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
    trace_body = "\n".join(f"step-{i} did something measurable for the pipeline" for i in range(40))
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
    assert "step-39 did something measurable" in content  # tail of trace: not cut at 200 chars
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
    assert len(out.encode("utf-8")) <= ContextBudget.RETRIEVAL_PAYLOAD_BYTES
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
    assert parsed["budget_info"]["bytes_used"] <= parsed["budget_info"]["budget_bytes"] == ContextBudget.RETRIEVAL_PAYLOAD_BYTES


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


# ── 7. Exact response contracts per tool (kills key/default/branch mutants) ──

CRITIC_KEYS = {"status", "score", "summary", "diagnostics", "suggestions"}


def _critic(dispatcher, **args):
    return json.loads(dispatcher.dispatch("agent_critic", args))


def test_critic_report_shape_and_diagnostic_fields(env):
    rep = _critic(env["dispatcher"], code="import pdb\n", language="python")
    assert set(rep) == CRITIC_KEYS
    assert rep["status"] == "REJECT"
    assert rep["score"] == 70.0
    assert rep["diagnostics"] == [
        {
            "code": "FORBIDDEN_IMPORT",
            "message": "Import of forbidden module 'pdb' detected.",
            "severity": "ERROR",
            "line": 1,
        }
    ]
    assert rep["suggestions"][0].startswith("[FORBIDDEN_IMPORT] Import of forbidden module 'pdb' detected.")


def test_critic_missing_code_defaults_to_empty_pass(env):
    rep = _critic(env["dispatcher"])
    assert rep["status"] == "PASS"
    assert rep["score"] == 100.0
    assert rep["diagnostics"] == []
    assert rep["suggestions"] == []


def test_critic_strict_flag_controls_annotation_requirement(env):
    d = env["dispatcher"]
    code = "def f(x):\n    return x\n"
    assert _critic(d, code=code)["diagnostics"] == []
    assert _critic(d, code=code, strict=False)["diagnostics"] == []
    strict = _critic(d, code=code, strict=True)
    assert [x["code"] for x in strict["diagnostics"]] == ["MISSING_RETURN_TYPE"]
    assert strict["score"] == 90.0


def test_critic_explicit_language_routes_to_matching_critic(env):
    d = env["dispatcher"]
    # python critic flags forbidden import; markdown critic does not parse code
    assert _critic(d, code="import pdb\n", language="python")["status"] == "REJECT"
    assert _critic(d, code="import pdb\n", language="text")["status"] == "REJECT"
    assert _critic(d, code="import pdb\n", language="markdown")["status"] == "PASS"
    # json critic reports invalid JSON; manifest critic reports missing fields
    assert _critic(d, code="[1, 2", language="json")["diagnostics"][0]["code"] == "INVALID_JSON"
    manifest = _critic(d, code='{"a": 1}', language="manifest")
    assert [x["code"] for x in manifest["diagnostics"]][:1] == ["MISSING_REQUIRED_FIELD"]
    assert _critic(d, code='{"a": 1}', language="json")["status"] == "PASS"


def test_critic_auto_detection_picks_each_language(env):
    d = env["dispatcher"]
    # JSON object: valid JSON passes; as python it is a syntax error
    assert _critic(d, code='{"a": 1}')["status"] == "PASS"
    # Unterminated array: JSON critic says INVALID_JSON; as python it is a syntax error
    assert _critic(d, code="[1, 2")["diagnostics"][0]["code"] == "INVALID_JSON"
    # Manifest keys trigger the manifest critic (missing 'name'), not plain JSON
    assert _critic(d, code='{"entrypoint": "x.py"}')["diagnostics"][0]["code"] == "MISSING_REQUIRED_FIELD"
    # Markdown heading: markdown critic, so broken python inside is not a syntax error
    assert _critic(d, code="# Title\n\ndef f(:\n")["status"] == "PASS"
    # Plain code falls through to the python critic
    assert _critic(d, code="def f(:\n")["diagnostics"][0]["code"] == "PYTHON_SYNTAX_ERROR"


def test_critic_auto_detection_ignores_leading_whitespace(env):
    # strip() before detection: an indented markdown heading still routes to markdown
    assert _critic(env["dispatcher"], code="\n   # Title\n\ndef f(:\n")["status"] == "PASS"


# ── agent_plan: exact payloads, defaults, method and priors switches ────────

PLAN_AB = [{"name": "ab", "preconditions": {"a": True}, "effects": {"b": True}}]


def _plan(dispatcher, **args):
    return dispatcher.dispatch("agent_plan", args)


def test_plan_success_payload_exact(env):
    rep = json.loads(_plan(env["dispatcher"], initial={"a": True}, goal_key="b", actions=PLAN_AB))
    assert set(rep) == {"plan_id", "score", "step_count", "steps"}
    assert rep["plan_id"].startswith("astar_plan_")
    assert rep["score"] == 99.0  # default cost 1.0 -> 100 - 1
    assert rep["step_count"] == 1
    assert rep["steps"] == [{"step_id": "step_1", "action": "ab", "params": {"b": True}}]


def test_plan_chooses_cheaper_action_and_reports_its_cost(env):
    actions = [
        {"name": "dear", "cost": 5, "preconditions": {"a": True}, "effects": {"b": True}},
        {"name": "cheap", "cost": 1, "preconditions": {"a": True}, "effects": {"b": True}},
    ]
    rep = json.loads(_plan(env["dispatcher"], initial={"a": True}, goal_key="b", actions=actions))
    assert rep["steps"][0]["action"] == "cheap"
    assert rep["score"] == 99.0
    only_dear = json.loads(_plan(env["dispatcher"], initial={"a": True}, goal_key="b", actions=actions[:1]))
    assert only_dear["score"] == 95.0


def test_plan_action_without_preconditions_or_effects_defaults_cleanly(env):
    rep = json.loads(_plan(env["dispatcher"], initial={}, goal_key="b", actions=[{"name": "free", "effects": {"b": True}}]))
    assert rep["steps"][0]["action"] == "free"
    assert rep["score"] == 99.0


def test_plan_goal_value_defaults_to_true_and_is_overridable(env):
    d = env["dispatcher"]
    actions = [{"name": "unset", "preconditions": {}, "effects": {"c": False}}]
    # default goal_value True: an effect of False does not satisfy the goal
    default = json.loads(_plan(d, initial={}, goal_key="c", actions=actions))
    assert default["status"] == "unreachable"
    explicit = json.loads(_plan(d, initial={}, goal_key="c", goal_value=False, actions=actions))
    assert explicit["steps"][0]["action"] == "unset"


def test_plan_unreachable_payload_exact(env):
    actions = [{"name": "ab", "preconditions": {"a": False}, "effects": {"b": True}}]
    rep = json.loads(_plan(env["dispatcher"], initial={"a": True}, goal_key="b", actions=actions))
    assert rep == {"plan_id": None, "status": "unreachable", "score": 0.0, "step_count": 0, "steps": [], "warnings": []}


def test_plan_without_actions_or_plugin_returns_error_text(env):
    d = env["dispatcher"]
    expected = "Error: No actions provided via arguments or project plugin."
    assert _plan(d, initial={"a": True}, goal_key="b") == expected
    assert _plan(d, initial={"a": True}, goal_key="b", actions=[]) == expected


def test_plan_method_mcts_uses_mcts_planner_and_default_is_astar(env):
    d = env["dispatcher"]
    assert json.loads(_plan(d, initial={"a": True}, goal_key="b", actions=PLAN_AB))["plan_id"].startswith("astar_plan_")
    mcts = json.loads(_plan(d, initial={"a": True}, goal_key="b", actions=PLAN_AB, method="mcts"))
    assert mcts["plan_id"].startswith("mcts_plan_")
    assert mcts["steps"][0]["step_id"] == "mcts_step_1"
    unknown = json.loads(_plan(d, initial={"a": True}, goal_key="b", actions=PLAN_AB, method="bogus"))
    assert unknown["plan_id"].startswith("astar_plan_")


def test_plan_memory_warnings_appear_only_when_priors_flag_on(env):
    env["episodic"].record_recipe("build_risky", "use build_safe instead")
    actions = [
        {"name": "build_safe", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
        {"name": "build_risky", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
    ]
    d = env["dispatcher"]
    on = json.loads(_plan(d, initial={"auth": True}, goal_key="done", actions=actions))
    assert on["memory_warnings"] == [{"action": "build_risky", "recipe": "use build_safe instead"}]
    off = json.loads(_plan(d, initial={"auth": True}, goal_key="done", actions=actions, use_memory_priors=False))
    assert "memory_warnings" not in off
    # the flag is a strict boolean check: a truthy non-bool string keeps priors off
    assert "memory_warnings" in json.loads(
        _plan(d, initial={"auth": True}, goal_key="done", actions=actions, use_memory_priors=1)
    )


def test_plan_unreachable_with_priors_carries_warnings_list(env):
    env["episodic"].record_recipe("ghost", "do not use ghost")
    actions = [{"name": "ghost", "preconditions": {"a": False}, "effects": {"b": True}}]
    rep = json.loads(_plan(env["dispatcher"], initial={"a": True}, goal_key="b", actions=actions))
    assert rep["status"] == "unreachable"
    assert rep["warnings"] == [{"action": "ghost", "recipe": "do not use ghost"}]


# ── agent_reflect: argument plumbing and payload fields ─────────────────────


class _FakeReflectResult:
    def __init__(self, history):
        self.history = history
        self.success = True
        self.final_artifact = "ARTIFACT"
        self.message = "MESSAGE"
        self.recipe_recorded = False
        self.llm_patched = False  # Line B: LLM-accepted output marker
        self.requires_review = False


class _SpyReflector:
    instances: list = []
    history: list = []

    def __init__(self, engine, **kwargs):
        self.kwargs = kwargs
        self.code = None
        _SpyReflector.instances.append(self)

    def reflect_and_patch(self, code):
        self.code = code
        return _FakeReflectResult(_SpyReflector.history)


@pytest.fixture
def spy_reflector(monkeypatch):
    _SpyReflector.instances = []
    _SpyReflector.history = []
    monkeypatch.setattr("agent_system.mcp.handlers.reflection.SelfReflector", _SpyReflector)
    return _SpyReflector


def _reflect(env, **args):
    return json.loads(env["dispatcher"].dispatch("agent_reflect", args))


def test_reflect_passes_defaults_to_reflector(env, spy_reflector):
    _reflect(env, code="x = 1\n")
    kwargs = spy_reflector.instances[0].kwargs
    assert kwargs["max_iterations"] == 3
    assert kwargs["task_id"] is None
    assert kwargs["issue_key"] is None
    assert spy_reflector.instances[0].code == "x = 1\n"


def test_reflect_clamps_iterations_to_five_and_keeps_zero(env, spy_reflector):
    _reflect(env, code="x = 1\n", max_iterations=9)
    _reflect(env, code="x = 1\n", max_iterations=0)
    assert [s.kwargs["max_iterations"] for s in spy_reflector.instances] == [5, 0]


def test_reflect_stringifies_ids_and_treats_empty_as_none(env, spy_reflector):
    _reflect(env, code="x = 1\n", task_id=123, issue_key="ISSUE-9")
    _reflect(env, code="x = 1\n", task_id="", issue_key="")
    first, second = (s.kwargs for s in spy_reflector.instances)
    assert first["task_id"] == "123" and first["issue_key"] == "ISSUE-9"
    assert second["task_id"] is None and second["issue_key"] is None


def test_reflect_payload_without_history_is_unknown_with_null_score(env, spy_reflector):
    rep = _reflect(env, code="x = 1\n")
    assert rep == {
        "success": True,
        "status": "UNKNOWN",
        "score": None,
        "artifact": "ARTIFACT",
        "message": "MESSAGE",
        "recipe_recorded": False,
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_real_pass_payload_is_exact(env):
    rep = _reflect(env, code="def f(x):\n    return x\n")
    assert rep == {
        "success": True,
        "status": "PASS",
        "score": 100.0,
        "artifact": "def f(x):\n    return x\n",
        "message": "Achieved passing compliance score (100.0/100) on iteration 1.",
        "recipe_recorded": False,
        "llm_patched": False,
        "requires_review": False,
    }


def test_reflect_records_recipe_under_issue_key_when_repaired(env):
    rep = _reflect(env, code="import pdb\ndef f(): pass\n", issue_key="RX-1", task_id="T-9")
    assert rep["success"] is True
    assert rep["recipe_recorded"] is True
    recipe = EpisodicMemory(env["store"], checkout=checkout_of(env["tmp"])).lookup_recipe("RX-1")
    assert recipe is not None
    assert "FORBIDDEN_IMPORT" in recipe["recipe"]


# ── agent_memory_search: clamping, filters, item schema ────────────────────


def test_memory_search_top_k_defaults_and_clamps(env):
    mem = SemanticMemory(store=env["store"])
    for i in range(12):
        mem.index_document(f"tk-{i}", f"quokka habitat note {i}")
    d = env["dispatcher"]

    def count(**extra):
        return len(json.loads(d.dispatch("agent_memory_search", {"query": "quokka habitat", **extra})))

    assert count() == 5
    assert count(top_k=3) == 3
    assert count(top_k=50) == 10
    assert count(top_k=0) == 1


def test_memory_search_item_schema_and_category_filter(env):
    mem = SemanticMemory(store=env["store"])
    mem.index_document("cat-a", "quokka habitat rule", category="alpha")
    mem.index_document("cat-b", "quokka habitat rule two", category="beta")
    d = env["dispatcher"]
    rows = json.loads(d.dispatch("agent_memory_search", {"query": "quokka habitat rule", "category": "alpha"}))
    assert [r["item_id"] for r in rows] == ["cat-a"]
    assert set(rows[0]) == {
        "item_id",
        "score",
        "category",
        "content",
        "source_task_id",
        "source_issue_key",
        "reinforcement_count",
    }
    assert rows[0]["category"] == "alpha"
    assert rows[0]["content"] == "quokka habitat rule"


def test_memory_search_summary_detail_does_not_expand_parents(env):
    episodic = EpisodicMemory(env["store"])
    episodic.record_trace(TraceRecord(task_id="task-S", step_index=0, action="build", observation="green build"))
    SemanticMemory(store=env["store"]).index_document("sum-1", "lemur burrow log", metadata={"task_id": "task-S"})
    d = env["dispatcher"]
    summary = json.loads(d.dispatch("agent_memory_search", {"query": "lemur burrow", "detail_level": "summary"}))
    assert "[PARENT TRACE" not in summary[0]["content"]
    expanded = json.loads(d.dispatch("agent_memory_search", {"query": "lemur burrow", "detail_level": "expanded"}))
    assert "[PARENT TRACE task-S]" in expanded[0]["content"]


# ── agent_memory_index: defaults and the 4 KiB stored-text cap ─────────────


def test_memory_index_defaults_to_bridge_task_and_core_category(env):
    env["dispatcher"].dispatch("agent_memory_index", {"text": "tapir migration insight"})
    row = SemanticMemory(store=env["store"]).search("tapir migration", top_k=1, expand_parents=False)[0]
    assert row.source_task_id == "bridge"
    assert row.source_issue_key is None
    assert row.category == "core_knowledge"


def test_memory_index_caps_stored_text_at_exactly_4096_bytes(env):
    env["dispatcher"].dispatch("agent_memory_index", {"text": "tapir " * 2000})
    row = SemanticMemory(store=env["store"]).search("tapir", top_k=1, expand_parents=False, max_bytes=ContextBudget.MCP_EXPANDED_BYTES)[0]
    assert len(row.content.encode("utf-8")) == 4096
    assert row.content.endswith("[TRUNCATED]")


def test_memory_index_exact_confirmation_text(env):
    assert env["dispatcher"].dispatch("agent_memory_index", {"text": "short note about okapi"}) == "indexed 1"


# ── recovery recipes: exact messages ───────────────────────────────────────


def test_recipe_record_and_lookup_exact_messages(env):
    d = env["dispatcher"]
    assert d.dispatch("agent_memory_recipe_record", {"key": "ERR-1", "recipe": "restart worker"}) == (
        "Successfully recorded recovery recipe for key 'ERR-1'."
    )
    assert d.dispatch("agent_memory_recipe_get", {"key": "ERR-1"}) == "restart worker"
    assert d.dispatch("agent_memory_recipe_get", {"key": "ERR-2"}) == "No recipe found for key 'ERR-2'."
    assert d.dispatch("agent_memory_recipe_get", {}) == "No recipe found for key ''."


# ── agent_scan: root resolution and manifest pass-through ──────────────────


def test_scan_defaults_to_dispatcher_root_and_honours_explicit_root(env):
    (env["tmp"] / "pyproject.toml").write_text('[project]\nname = "scan-probe"\n')
    d = env["dispatcher"]
    default = json.loads(d.dispatch("agent_scan", {}))
    assert default["root_path"] == str(env["tmp"].resolve())
    assert default["primary_language"] == "Python"
    other = env["tmp"] / "other"
    other.mkdir()
    explicit = json.loads(d.dispatch("agent_scan", {"root": str(other)}))
    assert explicit["root_path"] == str(other.resolve())


# ── flow_* tools: exact argv, confirmation gate, timeouts ──────────────────


@pytest.fixture
def flow_calls(monkeypatch):
    from agent_system import flow

    calls = []

    def fake_run(*args, **kwargs):
        calls.append((args, kwargs))
        return "FLOW-OUT"

    monkeypatch.setattr(flow, "run", fake_run)
    return calls


def test_flow_task_submit_argv(env, flow_calls):
    d = env["dispatcher"]
    assert d.dispatch("flow_task_submit", {"message": "  fix build  ", "model": " m1 "}) == "FLOW-OUT"
    assert d.dispatch("flow_task_submit", {"message": "fix build"}) == "FLOW-OUT"
    assert d.dispatch("flow_task_submit", {"message": "fix build", "confirmed": False}) == "FLOW-OUT"
    assert d.dispatch("flow_task_submit", {"message": "   "}) == "error: empty message"
    assert flow_calls == [
        (("enqueue", "fix build", "--model", "m1", "--confirm"), {}),
        (("enqueue", "fix build", "--confirm"), {}),
        (("enqueue", "fix build", "--confirm"), {}),
    ]


def test_flow_plan_create_argv_and_timeout(env, flow_calls):
    d = env["dispatcher"]
    assert d.dispatch("flow_plan_create", {"goal": "  build api  ", "model": "gpt-x"}) == "FLOW-OUT"
    assert d.dispatch("flow_plan_create", {"goal": "build api"}) == "FLOW-OUT"
    assert d.dispatch("flow_plan_create", {"goal": " "}) == "error: empty goal"
    assert flow_calls == [
        (("plan", "build api", "--model", "gpt-x"), {"timeout": 400}),
        (("plan", "build api"), {"timeout": 400}),
    ]


def test_flow_plan_approve_argv(env, flow_calls):
    d = env["dispatcher"]
    assert d.dispatch("flow_plan_approve", {"plan_id": "P1"}) == "FLOW-OUT"
    assert d.dispatch("flow_plan_approve", {"plan_id": "P1", "confirmed": False}) == "FLOW-OUT"
    assert d.dispatch("flow_plan_approve", {}) == "FLOW-OUT"
    assert flow_calls == [
        (("approve", "P1", "--confirm"), {}),
        (("approve", "P1", "--confirm"), {}),
        (("approve", "", "--confirm"), {}),
    ]


def test_flow_gated_tools_have_no_confirmed_argument():
    from agent_system.mcp import tools

    schemas = {t["name"]: t["inputSchema"] for t in tools.TOOLS_SCHEMA}
    for name in ("flow_task_submit", "flow_plan_approve"):
        assert "confirmed" not in schemas[name]["properties"]
        assert "confirmed" not in schemas[name]["required"]


def test_flow_gated_tools_alone_require_user_interaction():
    reply = MCPServer().handle_message('{"jsonrpc":"2.0","id":1,"method":"tools/list"}')
    marked = {
        t["name"]: t["_meta"]["anthropic/requiresUserInteraction"]
        for t in json.loads(reply)["result"]["tools"]
        if "_meta" in t
    }
    assert marked.keys() == {"flow_task_submit", "flow_plan_approve"}
    assert all(v is True for v in marked.values())


def test_flow_status_tools_pass_ids_through(env, flow_calls):
    d = env["dispatcher"]
    assert d.dispatch("flow_task_status", {"task_id": "T1"}) == "FLOW-OUT"
    assert d.dispatch("flow_plan_status", {"plan_id": "P9"}) == "FLOW-OUT"
    assert d.dispatch("flow_task_status", {}) == "FLOW-OUT"
    assert flow_calls == [(("status", "T1"), {}), (("status", "P9"), {}), (("status", ""), {})]


# ── agent_context_prepare: ordering, modes, budget accounting ──────────────


def test_context_prepare_orders_best_first_then_tail_then_second(env):
    mem = SemanticMemory(store=env["store"])
    for i in range(3):
        mem.index_document(f"ord-{i}", f"basalt column survey note {i}")
    raw = SemanticMemory(store=env["store"]).search(
        "basalt column survey", top_k=5, expand_parents=True, max_bytes=ContextBudget.MCP_EXPANDED_BYTES
    )
    assert len(raw) == 3
    out = json.loads(env["dispatcher"].dispatch("agent_context_prepare", {"goal": "basalt column survey", "root": str(env["tmp"])}))
    got = [m["item_id"] for m in out["memories"]]
    assert got == [raw[0].item_id, raw[2].item_id, raw[1].item_id]


def test_context_prepare_detail_level_defaults_and_invalid_values(env):
    d = env["dispatcher"]
    base = {"goal": "basalt column survey", "root": str(env["tmp"])}
    assert json.loads(d.dispatch("agent_context_prepare", base))["detail_level"] == "expanded"
    assert json.loads(d.dispatch("agent_context_prepare", {**base, "detail_level": "bogus"}))["detail_level"] == "expanded"
    assert json.loads(d.dispatch("agent_context_prepare", {**base, "detail_level": "summary"}))["detail_level"] == "summary"


def test_context_prepare_budget_info_counts_raw_utf8_bytes(env):
    goal = "sửa lỗi basalt column"  # non-ASCII: must be counted as raw UTF-8, not \u escapes
    out = json.loads(env["dispatcher"].dispatch("agent_context_prepare", {"goal": goal, "root": str(env["tmp"])}))
    payload = {k: v for k, v in out.items() if k != "budget_info"}
    assert out["budget_info"]["bytes_used"] == len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    assert out["budget_info"]["budget_bytes"] == ContextBudget.RETRIEVAL_PAYLOAD_BYTES


def test_context_prepare_empty_goal_detail_and_matched_skills_shape(env):
    d = env["dispatcher"]
    out = json.loads(d.dispatch("agent_context_prepare", {"goal": "basalt column survey", "root": str(env["tmp"])}))
    assert set(out) == {"goal", "detail_level", "memories", "matched_skills", "budget_info"}
    assert out["goal"] == "basalt column survey"


# ── _match_skills: skill entry shape ───────────────────────────────────────


def test_match_skills_entry_omits_instructions_when_body_is_empty(env):
    skill_dir = env["tmp"] / "empty-body-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: emptyone\ndescription: totally empty body skill zebra\n---\n")
    matches = env["dispatcher"]._match_skills("zebra totally empty body", env["tmp"])
    hit = next(m for m in matches if m["name"] == "emptyone")
    assert set(hit) == {"name", "description", "path"}
    assert Path(hit["path"]).parts[-2:] == ("empty-body-skill", "SKILL.md")


# ── dispatch(): telemetry, session accounting, error and output shaping ────


class _TelemetrySpy:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def record_mcp_dispatch(self, tool, out_bytes, budget):
        if self.fail:
            raise RuntimeError("telemetry down")
        self.calls.append((tool, out_bytes, budget))


class _SessionSpy:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def record_token_usage(self, sid, out_bytes, *, tool_name, budget_bytes):
        if self.fail:
            raise RuntimeError("database is locked")
        self.calls.append((sid, out_bytes, tool_name, budget_bytes))


def _dispatcher(env, **kwargs):
    d = CognitiveToolsDispatcher(root_path=env["tmp"], **kwargs)
    d._store = env["store"]
    return d


def test_dispatch_reports_output_bytes_and_budget_to_telemetry(env):
    tele = _TelemetrySpy()
    d = _dispatcher(env, telemetry=tele)
    out = d.dispatch("agent_memory_recipe_get", {"key": "nope"})
    assert tele.calls == [("agent_memory_recipe_get", len(out.encode("utf-8")), ContextBudget.MCP_DEFAULT_BYTES)]


def test_dispatch_telemetry_failure_is_swallowed(env):
    d = _dispatcher(env, telemetry=_TelemetrySpy(fail=True))
    assert d.dispatch("agent_memory_recipe_get", {"key": "nope"}) == "No recipe found for key 'nope'."


def test_dispatch_records_token_usage_only_for_nonblank_string_session_ids(env):
    sess = _SessionSpy()
    d = _dispatcher(env, session_manager=sess, telemetry=_TelemetrySpy())
    out = d.dispatch("agent_memory_recipe_get", {"key": "nope", "session_id": "s-1"})
    assert sess.calls == [("s-1", len(out.encode("utf-8")), "agent_memory_recipe_get", ContextBudget.MCP_DEFAULT_BYTES)]
    d.dispatch("agent_memory_recipe_get", {"key": "nope", "session_id": "   "})
    d.dispatch("agent_memory_recipe_get", {"key": "nope", "session_id": 7})
    d.dispatch("agent_memory_recipe_get", {"key": "nope"})
    assert len(sess.calls) == 1


def test_dispatch_session_accounting_failure_warns_on_stderr_and_still_returns(env, capsys):
    d = _dispatcher(env, session_manager=_SessionSpy(fail=True), telemetry=_TelemetrySpy())
    out = d.dispatch("agent_memory_recipe_get", {"key": "nope", "session_id": "s-2"})
    assert out == "No recipe found for key 'nope'."
    assert "[agent_system] WARN: session token accounting failed: database is locked" in capsys.readouterr().err


def test_dispatch_unknown_tool_error_is_exact(env):
    with pytest.raises(ValueError) as exc:
        env["dispatcher"].dispatch("nonexistent_tool", {})
    assert str(exc.value) == "Unknown tool: 'nonexistent_tool'"


def test_shape_output_plain_text_uses_text_truncation(env):
    text = "word " * 200
    out = CognitiveToolsDispatcher._shape_output(text, 64)
    assert out == StructuralTruncator.truncate_text(text, max_bytes=64)
    assert len(out.encode("utf-8")) <= 64
    assert out.endswith("[TRUNCATED]")


def test_shape_output_json_text_stays_valid_json_when_cut(env):
    big = json.dumps({"items": ["zebra " * 50 for _ in range(10)]})
    out = CognitiveToolsDispatcher._shape_output(big, 200)
    assert len(out.encode("utf-8")) <= 200
    json.loads(out)


def test_shape_output_structured_and_scalar_values(env):
    assert json.loads(CognitiveToolsDispatcher._shape_output({"a": 1}, 100)) == {"a": 1}
    assert json.loads(CognitiveToolsDispatcher._shape_output([1, 2], 100)) == [1, 2]
    assert CognitiveToolsDispatcher._shape_output(42, 100) == "42"


# ── Batch 2: branch and default-argument kills (planner, context, flow, skills) ──


def _write_project_plugin(root):
    (root / "plugin.py").write_text(
        "from agent_system.reasoning.transition import ActionDefinition\n"
        "from agent_system.sdk.contracts import BasePlugin\n\n"
        "class PlanBotPlugin(BasePlugin):\n"
        "    def get_actions(self):\n"
        "        return [ActionDefinition(name='plugin_step', cost=1.0, preconditions={'ready': True}, effects={'done': True})]\n",
        encoding="utf-8",
    )
    manifest = {"name": "planbot", "version": "0.1.0", "entrypoint": "plugin:PlanBotPlugin"}
    (root / "agent_plugin.json").write_text(json.dumps(manifest), encoding="utf-8")


def test_plan_falls_back_to_project_plugin_actions_when_none_supplied(env):
    _write_project_plugin(env["tmp"])
    rep = json.loads(_plan(_dispatcher(env), initial={"ready": True}, goal_key="done", use_memory_priors=False))
    assert [s["action"] for s in rep["steps"]] == ["plugin_step"]
    assert rep["score"] == 99.0


def test_plan_missing_initial_state_defaults_to_empty_state(env):
    rep = json.loads(_plan(env["dispatcher"], goal_key="b", actions=[{"name": "free", "effects": {"b": True}}]))
    assert rep["steps"][0]["action"] == "free"


def test_plan_action_without_effects_never_reaches_goal(env):
    actions = [{"name": "idle", "preconditions": {}}]
    rep = json.loads(_plan(env["dispatcher"], initial={}, goal_key="b", actions=actions))
    assert rep == {"plan_id": None, "status": "unreachable", "score": 0.0, "step_count": 0, "steps": [], "warnings": []}


def test_plan_priors_failure_degrades_to_plain_planner(env, monkeypatch):
    class _Broken:
        def __init__(self, **kwargs):
            pass

        def estimate(self, *args, **kwargs):
            raise RuntimeError("storage offline")

    monkeypatch.setattr("agent_system.mcp.handlers.reasoning.MemoryPriorEstimator", _Broken)
    rep = json.loads(_plan(env["dispatcher"], initial={"a": True}, goal_key="b", actions=PLAN_AB))
    assert rep["steps"][0]["action"] == "ab"
    assert "memory_warnings" not in rep


def test_plan_reinforced_semantic_experience_steers_equal_cost_choice(env):
    mem = SemanticMemory(store=env["store"])
    mem.index_document("exp-fast", "build_fast completed the done goal successfully")
    mem.index_document("exp-fast", "build_fast completed the done goal successfully")  # reinforcement_count -> 2
    actions = [
        {"name": "build_slow", "cost": 1.0, "preconditions": {"a": True}, "effects": {"done": True}},
        {"name": "build_fast", "cost": 1.0, "preconditions": {"a": True}, "effects": {"done": True}},
    ]
    rep = json.loads(_plan(env["dispatcher"], initial={"a": True}, goal_key="done", actions=actions))
    assert rep["steps"][0]["action"] == "build_fast"


def test_plan_recipe_cost_multiplier_beats_listing_order(env):
    # The risky action is listed first: only the recipe's cost multiplier can prefer build_safe.
    env["episodic"].record_recipe("build_risky", "use build_safe instead")
    actions = [
        {"name": "build_risky", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
        {"name": "build_safe", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
    ]
    rep = json.loads(_plan(env["dispatcher"], initial={"auth": True}, goal_key="done", actions=actions))
    assert [s["action"] for s in rep["steps"]] == ["build_safe"]


def test_plan_payload_and_critic_reflect_scan_use_two_space_indent(env):
    d = env["dispatcher"]
    raw_plan = _plan(d, initial={"a": True}, goal_key="b", actions=PLAN_AB)
    assert raw_plan == json.dumps(json.loads(raw_plan), indent=2)
    raw_critic = d.dispatch("agent_critic", {"code": "import pdb\n"})
    assert raw_critic == json.dumps(json.loads(raw_critic), indent=2)
    raw_scan = d.dispatch("agent_scan", {"root": str(env["tmp"])})
    assert raw_scan == json.dumps(json.loads(raw_scan), indent=2)


def test_critic_json_like_text_that_is_invalid_json_routes_to_json_critic(env):
    # Valid python would not be a syntax error for '{"a": 1}', but unclosed braces are JSON errors.
    assert _critic(env["dispatcher"], code='{"a": 1')["diagnostics"][0]["code"] == "INVALID_JSON"


def test_critic_rules_path_alone_routes_to_manifest_critic(env):
    rep = _critic(env["dispatcher"], code='{"rules_path": "rules.md"}')
    assert "MISSING_REQUIRED_FIELD" in {x["code"] for x in rep["diagnostics"]}


def test_critic_missing_code_key_matches_explicit_empty_string(env):
    d = env["dispatcher"]
    assert _critic(d) == _critic(d, code="")


def test_reflect_missing_code_is_passed_as_empty_string(env, spy_reflector):
    _reflect(env)
    assert spy_reflector.instances[0].code == ""


def test_memory_search_missing_query_matches_nothing_even_for_placeholder_words(env):
    SemanticMemory(store=env["store"]).index_document("placeholder-1", "None XXXX placeholder note")
    assert json.loads(env["dispatcher"].dispatch("agent_memory_search", {})) == []


def test_recipe_record_defaults_missing_key_and_recipe_to_empty(env):
    d = env["dispatcher"]
    assert d.dispatch("agent_memory_recipe_record", {"recipe": "x"}) == "Successfully recorded recovery recipe for key ''."
    assert d.dispatch("agent_memory_recipe_record", {"key": "EMPTY-RECIPE"}) == (
        "Successfully recorded recovery recipe for key 'EMPTY-RECIPE'."
    )
    assert d.dispatch("agent_memory_recipe_get", {"key": "EMPTY-RECIPE"}) == ""


def test_memory_index_missing_text_is_rejected_and_ids_have_12_hex_chars(env):
    d = env["dispatcher"]
    assert d.dispatch("agent_memory_index", {}) == "error: empty text"
    import re

    d.dispatch("agent_memory_index", {"text": "okapi stripe pattern"})
    row = SemanticMemory(store=env["store"]).search("okapi stripe", top_k=1, expand_parents=False)[0]
    assert re.fullmatch(r"ins-[0-9a-f]{12}", row.item_id)


def test_context_prepare_missing_goal_is_empty_goal_error(env):
    assert json.loads(env["dispatcher"].dispatch("agent_context_prepare", {})) == {"error": "empty goal"}


def test_context_prepare_defaults_root_to_dispatcher_root(env):
    _seed_context_env(env)
    out = json.loads(env["dispatcher"].dispatch("agent_context_prepare", {"goal": "fix stale flow listener task queue"}))
    assert "flow-listener-fix" in [s["name"] for s in out["matched_skills"]]


def test_context_prepare_root_outside_dispatcher_is_refused(env, tmp_path_factory):
    # fix/r6-root-containment: an explicit `root` outside the allowed roots is refused, not used for skills.
    other = tmp_path_factory.mktemp("hermit-root")
    skill_dir = other / "hermit-crab-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: hermit-crab\ndescription: hermit crab molting guidance\n---\nBody.\n")
    d = env["dispatcher"]
    goal = "hermit crab molting guidance"
    without = json.loads(d.dispatch("agent_context_prepare", {"goal": goal}))
    assert "hermit-crab" not in [s["name"] for s in without["matched_skills"]]
    with pytest.raises(PermissionError, match="Security violation"):
        d.dispatch("agent_context_prepare", {"goal": goal, "root": str(other)})


def test_context_prepare_expanded_skill_carries_full_body_and_summary_clamps(env):
    skill_dir = env["tmp"] / "long-body-skill"
    skill_dir.mkdir()
    body = "Step: reseat the gasket. " * 40  # well over 200 chars
    (skill_dir / "SKILL.md").write_text(f"---\nname: gasket-long\ndescription: gasket reseat procedure\n---\n{body}\n")
    d = env["dispatcher"]
    base = {"goal": "gasket reseat procedure", "root": str(env["tmp"])}
    expanded = next(s for s in json.loads(d.dispatch("agent_context_prepare", base))["matched_skills"] if s["name"] == "gasket-long")
    assert len(expanded["instructions"]) > 200
    summary = json.loads(d.dispatch("agent_context_prepare", {**base, "detail_level": "summary"}))
    clamped = next(s for s in summary["matched_skills"] if s["name"] == "gasket-long")
    assert len(clamped["instructions"]) <= 200


def test_context_prepare_returns_top_five_memories_at_most(env):
    mem = SemanticMemory(store=env["store"])
    for i in range(7):
        mem.index_document(f"many-{i}", f"basalt cluster record {i}")
    out = json.loads(env["dispatcher"].dispatch("agent_context_prepare", {"goal": "basalt cluster record", "root": str(env["tmp"])}))
    assert len(out["memories"]) == 5


def test_context_prepare_two_memories_keep_relevance_order(env):
    mem = SemanticMemory(store=env["store"])
    mem.index_document("pair-0", "granite pair note zero")
    mem.index_document("pair-1", "granite pair note one")
    raw = SemanticMemory(store=env["store"]).search(
        "granite pair note", top_k=5, expand_parents=True, max_bytes=ContextBudget.MCP_EXPANDED_BYTES
    )
    assert len(raw) == 2
    out = json.loads(env["dispatcher"].dispatch("agent_context_prepare", {"goal": "granite pair note", "root": str(env["tmp"])}))
    assert [m["item_id"] for m in out["memories"]] == [raw[0].item_id, raw[1].item_id]


def test_context_prepare_expanded_memory_is_not_clamped_to_search_default(env):
    episodic = EpisodicMemory(env["store"])
    episodic.record_trace(TraceRecord(task_id="task-BIG", step_index=0, action="build", observation="x" * 6000))
    SemanticMemory(store=env["store"]).index_document("big-1", "marmot ledger entry", metadata={"task_id": "task-BIG"})
    out = json.loads(env["dispatcher"].dispatch("agent_context_prepare", {"goal": "marmot ledger entry", "root": str(env["tmp"])}))
    size = len(json.dumps(out["memories"][0], ensure_ascii=False).encode("utf-8"))
    assert ContextBudget.RETRIEVAL_ITEM_BYTES - 500 < size <= ContextBudget.RETRIEVAL_ITEM_BYTES


def test_dispatch_reports_context_prepare_expanded_budget_to_telemetry(env):
    tele = _TelemetrySpy()
    d = _dispatcher(env, telemetry=tele)
    d.dispatch("agent_context_prepare", {"goal": "anything", "root": str(env["tmp"])})
    assert tele.calls[-1][0] == "agent_context_prepare"
    assert tele.calls[-1][2] == ContextBudget.MCP_EXPANDED_BYTES


def test_dispatcher_defaults_root_store_and_telemetry(tmp_path, monkeypatch):
    from agent_system.metrics import get_default_telemetry
    from agent_system.storage.sqlite_store import SQLiteStore

    monkeypatch.setenv("AGENT_SYSTEM_DB_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    d = CognitiveToolsDispatcher()
    assert d.root_path == tmp_path.resolve()
    assert d._telemetry is get_default_telemetry()
    assert isinstance(d.store, SQLiteStore)
    assert d.store is d.store


def test_match_skills_passes_top5_and_embedder_to_registry(env, monkeypatch):
    from agent_system.skills import registry as registry_mod

    sentinel = object()
    seen = []

    def spy(self, query, top_k=5, embedder=None):
        seen.append((query, top_k, embedder))
        return []

    monkeypatch.setattr(registry_mod.SkillRegistry, "search_skills", spy)
    monkeypatch.setattr(CognitiveToolsDispatcher, "_skill_embedder", staticmethod(lambda: sentinel))
    assert env["dispatcher"]._match_skills("some goal", env["tmp"]) == []
    assert seen == [("some goal", 5, sentinel)]


def test_match_skills_search_failure_yields_empty_list(env, monkeypatch):
    from agent_system.skills import registry as registry_mod

    def explode(self, query, top_k=5, embedder=None):
        raise RuntimeError("index corrupt")

    monkeypatch.setattr(registry_mod.SkillRegistry, "search_skills", explode)
    assert env["dispatcher"]._match_skills("some goal", env["tmp"]) == []


def test_flow_empty_arguments_are_exact(env, flow_calls):
    d = env["dispatcher"]
    assert d.dispatch("flow_task_submit", {}) == "error: empty message"
    assert d.dispatch("flow_plan_create", {}) == "error: empty goal"
    assert d.dispatch("flow_plan_status", {}) == "FLOW-OUT"
    assert flow_calls == [(("status", ""), {})]


# ── Batch 3: reflect artifact/format, MCTS priors, unreachable format, init_auto ──


def test_reflect_repaired_artifact_text_is_exact(env):
    rep = _reflect(env, code="import pdb\ndef f(): pass\n")
    assert rep["artifact"] == "# [Self-Reflection: removed forbidden import] # import pdb\ndef f(): pass"


def test_reflect_payload_uses_two_space_indent(env):
    raw = env["dispatcher"].dispatch("agent_reflect", {"code": "def f(x):\n    return x\n"})
    assert raw == json.dumps(json.loads(raw), indent=2)


def test_plan_unreachable_payload_uses_two_space_indent(env):
    actions = [{"name": "ab", "preconditions": {"a": False}, "effects": {"b": True}}]
    raw = _plan(env["dispatcher"], initial={"a": True}, goal_key="b", actions=actions)
    assert raw == json.dumps(json.loads(raw), indent=2)


def test_plan_mcts_prefers_safe_action_when_recipe_marks_risky_one(env):
    # MCTS samples with the module-level RNG; seed it so the check is deterministic.
    import random

    env["episodic"].record_recipe("build_risky", "use build_safe instead")
    actions = [
        {"name": "build_risky", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
        {"name": "build_safe", "cost": 1.0, "preconditions": {"auth": True}, "effects": {"done": True}},
    ]
    random.seed(20261213)
    rep = json.loads(_plan(env["dispatcher"], initial={"auth": True}, goal_key="done", actions=actions, method="mcts"))
    assert rep["plan_id"].startswith("mcts_plan_")
    assert [s["action"] for s in rep["steps"]] == ["build_safe"]


def test_init_auto_scaffolds_rules_and_reports_manifest(env):
    root = env["tmp"] / "brownfield"
    root.mkdir()
    (root / "pyproject.toml").write_text('[project]\nname = "brown"\n')
    out = json.loads(env["dispatcher"].dispatch("agent_init_auto", {"root": str(root)}))
    assert set(out) == {"status", "rules_path", "rules_bytes", "chunks_indexed", "documents_failed", "manifest"}  # documents_failed: fix/s6-s8
    assert out["documents_failed"] == 0
    assert out["status"] == "SUCCESS"
    rules = Path(out["rules_path"])
    assert rules.is_file()
    assert out["rules_bytes"] == rules.stat().st_size
    assert isinstance(out["chunks_indexed"], int)
    assert out["manifest"]["primary_language"] == "Python"
    assert out["manifest"]["root_path"] == str(root.resolve())


def test_init_auto_defaults_root_to_dispatcher_root(env):
    (env["tmp"] / "pyproject.toml").write_text('[project]\nname = "defaults"\n')
    out = json.loads(env["dispatcher"].dispatch("agent_init_auto", {}))
    assert out["manifest"]["root_path"] == str(env["tmp"].resolve())


def test_run_stdio_applies_utf8_and_line_buffering_to_text_stdout():
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="ascii", line_buffering=False)
    inp = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
    MCPServer(stdin=inp, stdout=out, stderr=io.StringIO()).run_stdio()
    assert out.encoding == "utf-8"
    assert out.line_buffering is True
    assert raw.getvalue() == b'{"jsonrpc": "2.0", "id": 1, "result": {}}\n'


def test_run_stdio_emits_lf_when_stream_translates_newlines():
    # Windows text streams translate "\n" to "\r\n"; simulate that on any OS.
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="utf-8", newline="\r\n")
    inp = io.StringIO('{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
    MCPServer(stdin=inp, stdout=out, stderr=io.StringIO()).run_stdio()
    assert raw.getvalue() == b'{"jsonrpc": "2.0", "id": 1, "result": {}}\n'


def test_init_auto_payload_uses_two_space_indent(env):
    raw = env["dispatcher"].dispatch("agent_init_auto", {"root": str(env["tmp"])})
    assert raw == json.dumps(json.loads(raw), indent=2)


@pytest.mark.parametrize(
    "head, verdict",
    [("x = 1\n", "is the same as"), ("try:\n    pass\nexcept:\n    pass\n", "differs from")],
)
def test_reflect_oversize_artifact_is_said_to_be_left_out(env, head, verdict):
    code = head + "y = 1\n" * 6000
    out = env["dispatcher"].dispatch("agent_reflect", {"code": code})
    assert len(out.encode("utf-8")) <= ContextBudget.MCP_DEFAULT_BYTES
    payload = json.loads(out)
    assert "_omitted" not in payload
    assert payload["artifact"].startswith("[ARTIFACT LEFT OUT: its ")
    assert f"It {verdict} the input. Send the code in smaller parts.]" in payload["artifact"]
    assert "y = 1" not in payload["artifact"]
