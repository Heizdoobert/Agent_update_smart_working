# Capability Map

Authoritative map of the 7 modules and what each exposes. Keep in sync with `README.md` and
`CHANGELOG.md` when a capability ships. Byte ceilings are the single source of truth:
`agent_system/core/truncator.py::ContextBudget`.

## Modules

| # | Module | Responsibility | Key exports / entry points |
|---|--------|----------------|---------------------------|
| 1 | `core/` | Contracts, byte-budget truncation, session identity + token accounting | `contracts.MemoryItem`, `truncator.ContextBudget`, `truncator.Truncator`, `session.SessionManager` |
| 2 | `reasoning/` | Plan synthesis + memory-guided priors | `AStarPlanner`, `MCTSPlanner`, `ThoughtGraph`, `priors.MemoryPriorEstimator` |
| 3 | `reflection/` | Score + repair before delivery | `CriticEngine`, `SelfReflector` |
| 4 | `memory/` | 3-tier store + hybrid retrieval | `semantic.SemanticMemory`, `episodic.EpisodicMemory`, `scratchpad.WorkingScratchpad`, `embedder` |
| 5 | `skills/` | Discover + inject `SKILL.md` | `scan`, `inject` |
| 6 | `sdk/` | Brownfield onboarding | `scanner.CodebaseScanner`, `ingestion.KnowledgeIngester` |
| 7 | `mcp/` | Budgeted stdio MCP gateway | `server.MCPServer`, `tools.CognitiveToolsDispatcher` |

Plus `flow.py` — FLOW_SKILL task-engine bridge (`flow_task_submit` / `flow_plan_approve` human gate).

## Capability → code map

| Capability | Where | Notes |
|---|---|---|
| Byte-budget truncation (16/32/48/96 KB) | `core/truncator.py` | UTF-8 + code-fence safe; valid JSON under the cap |
| Hybrid search (BM25 + vectors, RRF) | `memory/semantic.py` | `search(...)`; vector branch skipped when embedder unavailable |
| Parent-Child ingestion | `sdk/ingestion.py` | docs → short "child" insights linked to `doc_parent:<file>` |
| Goal → context (budgeted, ordered) | `mcp/tools.py::_tool_agent_context_prepare` | `detail_level = summary\|expanded`; anti lost-in-the-middle ordering |
| Memory-guided planning | `reasoning/priors.py` | episodic recipe first, then semantic top-2; A* `cost_multipliers`, MCTS `action_priors` |
| Disable priors | `cli/main.py` `plan --no-memory-priors` | opt-out, defaults on |
| FLOW human gate | `mcp/tools.py` + `flow.py` | `confirmed=true` required; `flow_plan_approve` = human gate |
| `agent_reflect` JSON contract | `mcp/tools.py::_tool_agent_reflect` | `{success, status, score, artifact, message, recipe_recorded}`; consistent with `agent_critic`/`agent_plan` |
| Monotonic Score Guard + Auto-Recipe | `reflection/reflector.py` | score never regresses; recipe recorded via `task_id`/`issue_key` on a resolved reflection |
| Session Token Accounting | `core/session.py::SessionManager.record_token_usage` | atomic `BEGIN IMMEDIATE` read-modify-write; on by default on the MCP stdio path |
| MCPServer SessionManager wiring | `mcp/server.py::MCPServer.__init__` | `session_manager` param (default self-constructed) threaded into `CognitiveToolsDispatcher` |
| Runtime Telemetry | `metrics.py::RuntimeTelemetryCollector` | 9-metric thread-safe snapshot; `compute_runtime_metrics`; surfaced by `agent-system metrics` |
| Polarity Guard | `memory/semantic.py::SemanticMemory._dedupe_or_none` | Keeps near-duplicates separate on negation or antonym conflicts, or when both issue keys exist and differ. |
| Per-tool MCP telemetry | `metrics.py::RuntimeTelemetryCollector` | `agent-system metrics --by-tool` reports calls, total/average/maximum bytes, and average/maximum budget utilization per tool in the current process. |
| Doctor hardening (schema-v2 + priors-smoke) | `doctor.py` | python>=3.14; `memory-db` = 3 core tables; required `schema-v2` (4 semantic columns); 0-LLM `priors-smoke` |
| Doctor CI gate | `.github/workflows/ci.yml` (test job) | `agent-system doctor --json` exits 1 on any required-check failure (Ubuntu/macOS/Windows) |

## Invariants (do not regress)

1. Every egress string is truncated to its tool's budget and stays valid JSON (`_shape_output`).
2. `agent_context_prepare` and `expanded` search use `MCP_EXPANDED_BYTES` (49 152); everything else uses `MCP_DEFAULT_BYTES` (16 384).
3. Hybrid `search` returns top-3 with parent expansion only when `expand_parents=True`; rank 4+ clamps to `INSIGHT_MAX_CHARS`.
4. Priors are additive and guarded: a `None` plan / empty memory falls back to the legacy planner, byte-identical.
5. FLOW approval is never self-granted — `confirmed=true` from the user, always.
