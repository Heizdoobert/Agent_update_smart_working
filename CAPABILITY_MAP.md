1|1|# Capability Map
2|2|
3|3|Authoritative map of the 7 modules and what each exposes. Keep in sync with `README.md` and
4|4|`CHANGELOG.md` when a capability ships. Byte ceilings are the single source of truth:
5|5|`agent_system/core/truncator.py::ContextBudget`.
6|6|
7|7|## Modules
8|8|
9|9|| # | Module | Responsibility | Key exports / entry points |
10|10||---|--------|----------------|---------------------------|
11|11|| 1 | `core/` | Contracts, byte-budget truncation, session identity + token accounting | `contracts.MemoryItem`, `truncator.ContextBudget`, `truncator.Truncator`, `session.SessionManager` |
12|12|| 2 | `reasoning/` | Plan synthesis + memory-guided priors | `AStarPlanner`, `MCTSPlanner`, `ThoughtGraph`, `priors.MemoryPriorEstimator` |
13|13|| 3 | `reflection/` | Score + repair before delivery | `CriticEngine`, `SelfReflector` |
14|14|| 4 | `memory/` | 3-tier store + hybrid retrieval | `semantic.SemanticMemory`, `episodic.EpisodicMemory`, `scratchpad.WorkingScratchpad`, `embedder` |
15|15|| 5 | `skills/` | Discover + inject `SKILL.md` | `scan`, `inject` |
16|16|| 6 | `sdk/` | Brownfield onboarding | `scanner.CodebaseScanner`, `ingestion.KnowledgeIngester` |
17|17|| 7 | `mcp/` | Budgeted stdio MCP gateway | `server.MCPServer`, `tools.CognitiveToolsDispatcher` |
18|18|
19|19|Plus `flow.py` — FLOW_SKILL task-engine bridge (`flow_task_submit` / `flow_plan_approve` human gate).

**Internal / experimental:** `distillation/` — offline batch prompt distillation (teacher→student optimizer);
exports `DistillationEngine`, `PromptCandidate`. Not wired into CLI/MCP; covered by `tests/test_distiller.py`
and `tests/test_tier2_adversarial.py`. Retained as a tested library surface, not a shipped capability.
20|20|
21|21|## Capability → code map
22|22|
23|23|| Capability | Where | Notes |
24|24||---|---|---|
25|25|| Byte-budget truncation (16/32/48/96 KB) | `core/truncator.py` | UTF-8 + code-fence safe; valid JSON under the cap |
26|26|| Hybrid search (BM25 + vectors, RRF) | `memory/semantic.py` | `search(...)`; vector branch skipped when embedder unavailable |
27|27|| Parent-Child ingestion | `sdk/ingestion.py` | docs → short "child" insights linked to `doc_parent:<file>` |
28|28|| Goal → context (budgeted, ordered) | `mcp/tools.py::_tool_agent_context_prepare` | `detail_level = summary\|expanded`; anti lost-in-the-middle ordering |
29|29|| Memory-guided planning | `reasoning/priors.py` | episodic recipe first, then semantic top-2; A* `cost_multipliers`, MCTS `action_priors` |
30|30|| Disable priors | `cli/main.py` `plan --no-memory-priors` | opt-out, defaults on |
31|31|| FLOW human gate | `mcp/tools.py` + `flow.py` | `confirmed=true` required; `flow_plan_approve` = human gate |
32|32|| `agent_reflect` JSON contract | `mcp/tools.py::_tool_agent_reflect` | `{success, status, score, artifact, message, recipe_recorded}`; consistent with `agent_critic`/`agent_plan` |
33|33|| Monotonic Score Guard + Auto-Recipe | `reflection/reflector.py` | score never regresses; recipe recorded via `task_id`/`issue_key` on a resolved reflection |
34|34|| Session Token Accounting | `core/session.py::SessionManager.record_token_usage` | atomic `BEGIN IMMEDIATE` read-modify-write; on by default on the MCP stdio path |
35|35|| MCPServer SessionManager wiring | `mcp/server.py::MCPServer.__init__` | `session_manager` param (default self-constructed) threaded into `CognitiveToolsDispatcher` |
36|36|| Runtime Telemetry | `metrics.py::RuntimeTelemetryCollector` | 9-metric thread-safe snapshot; `compute_runtime_metrics`; surfaced by `agent-system metrics` |
37|37|| Polarity Guard | `memory/semantic.py::SemanticMemory._dedupe_or_none` | Keeps near-duplicates separate on negation or antonym conflicts, or when both issue keys exist and differ. |
38|38|| Per-tool MCP telemetry | `metrics.py::RuntimeTelemetryCollector` | `agent-system metrics --by-tool` reports calls, total/average/maximum bytes, and average/maximum budget utilization per tool in the current process. |
39|39|| Doctor hardening (schema-v2 + priors-smoke) | `doctor.py` | python>=3.14; `memory-db` = 3 core tables; required `schema-v2` (4 semantic columns); 0-LLM `priors-smoke` |
40|40|| Doctor CI gate | `.github/workflows/ci.yml` (test job) | `agent-system doctor --json` exits 1 on any required-check failure (Ubuntu/macOS/Windows) |
41|41|
42|42|## Invariants (do not regress)
43|43|
44|44|1. Every egress string is truncated to its tool's budget and stays valid JSON (`_shape_output`).
45|45|2. `agent_context_prepare` and `expanded` search use `MCP_EXPANDED_BYTES` (49 152); everything else uses `MCP_DEFAULT_BYTES` (16 384).
46|46|3. Hybrid `search` returns top-3 with parent expansion only when `expand_parents=True`; rank 4+ clamps to `INSIGHT_MAX_CHARS`.
47|47|4. Priors are additive and guarded: a `None` plan / empty memory falls back to the legacy planner, byte-identical.
48|48|5. FLOW approval is never self-granted — `confirmed=true` from the user, always.
49|49|