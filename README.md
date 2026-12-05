1|1|# Agent System
2|2|
3|3|Cognitive engine for AI agents. CLI + zero-dependency MCP server. 3-tier memory, A*/MCTS planning, critic + reflection loop.
4|4|
5|5|## Install
6|6|
7|7|Python **>=3.14** (floor — 3.9–3.13 won't run).
8|8|
9|9|```bash
10|10|pip install -e ".[embed]"     # [embed] = vector search (fastembed); drop if BM25 only
11|11|agent-system install --target mcp   # register MCP: Claude Desktop, Cursor, Windsurf, Antigravity
12|12|agent-system doctor              # health: python>=3.14, schema-v2 tables, priors-smoke, embeddings, clients, flow-task
13|13|```
14|14|
15|15|Env:
16|16|- `AGENT_SYSTEM_DB_DIR` — move DB (default `~/.agent_system/agent_system.db`)
17|17|- `AGENT_SYSTEM_NO_EMBED=1` — force BM25
18|18|- `AGENT_SYSTEM_LLM_PATCH=1` — `reflect` calls Claude to patch what rule-patcher can't
19|19|
20|20|## Core flow
21|21|
22|22|Plan (A*/MCTS), Critic score, Reflect (<=5 rounds), Output. Every output passes Critic before delivery.
23|23|
24|24|## Memory (3-tier) + Context budgeting
25|25|
26|26|Three-tier memory with hybrid retrieval (FTS5 BM25 + optional vectors, RRF fusion):
27|27|
28|28|- **Semantic** — `semantic_memories` + `memory_vectors` + `semantic_fts`. Parent-Child ingestion: docs split by heading into short "child" insights, each linked to a `doc_parent:<file>` parent for trace expansion.
29|29|- **Episodic** — recovery recipes (`recovery_recipes`), keyed lookup.
30|30|- **Scratchpad** — per-step observation, clamped at `SCRATCHPAD_STEP_BYTES`.
31|31|
32|32|**`ContextBudget`** (`core/truncator.py`) — byte ceilings every egress path enforces:
33|33|
34|34|| Constant | Bytes | Use |
35|35||---|---|---|
36|36|| `INSIGHT_MAX_CHARS` | 200 ch | rank-4+ insight clamp in prompts |
37|37|| `SCRATCHPAD_STEP_BYTES` | 16 384 | one scratchpad observation |
38|38|| `EPISODIC_PARENT_BYTES` | 32 768 | expand one parent trace/recipe |
39|39|| `MCP_DEFAULT_BYTES` | 16 384 | default MCP tool egress |
40|40|| `MCP_EXPANDED_BYTES` | 49 152 | `agent_context_prepare` / expanded search |
41|41|| `TOTAL_MEMORY_PROMPT_BYTES` | 98 304 | total memory injection ceiling |
42|42|
43|43|New / upgraded MCP surface (all budgeted, valid JSON under the cap):
44|44|
45|45|- **`agent_context_prepare`** — goal → `{memories, matched_skills, budget_info}`; best-memory-first "anti lost-in-the-middle" ordering; `detail_level = summary|expanded` (`expanded` = `expand_parents`).
46|46|- **`agent_memory_search`** — `detail_level` / `expand_parents` toggle the 48 KB expanded egress.
47|47|- **`agent_reflect`** — returns a structured JSON contract `{success, status, score, artifact, message, recipe_recorded}` (consistent with `agent_critic`/`agent_plan`). Backed by the **Monotonic Score Guard** (never regresses a higher score) + an **Auto-Recipe loop** that records a recovery recipe keyed by `task_id`/`issue_key` when a reflection resolves.
48|48|- **Memory-guided planning priors** — `agent_plan` reads recipes + semantic memory into A*/MCTS priors; CLI `plan --no-memory-priors` to disable.
49|49|- **Polarity Guard** keeps similar memories separate when English or Vietnamese negation or a recognized antonym signals opposing instructions. Distinct nonempty issue keys also prevent a merge.
50|50|- **Per-tool MCP telemetry** — `agent-system metrics --by-tool` shows call counts, payload sizes, and budget utilization by tool for dispatches observed in the current process. A fresh CLI process can show an empty breakdown.
51|51|- **Session Token Accounting** — on by default on the MCP stdio path. `MCPServer` self-constructs a `SessionManager` (or accepts an injected one) and threads it into the dispatcher; dispatches carrying a `session_id` persist token usage (atomic `BEGIN IMMEDIATE`) to the `sessions` table. `agent-system metrics` surfaces a **Runtime Telemetry** section (9 metrics from `RuntimeTelemetryCollector`).
52|52|
53|53|## Modules
54|54|
55|55|| | |
56|56||---|---|
57|57|| `core/` | contracts, truncator (`ContextBudget`), session |
58|58|| `reasoning/` | AStarPlanner, MCTSPlanner, ThoughtGraph, `priors.py` (memory-guided priors) |
59|59|| `reflection/` | CriticEngine + adapters, SelfReflector |
60|60|| `memory/` | Episodic (recipe), Semantic (FTS5 BM25 + opt vectors, parent-child), Scratchpad |
61|61|| `skills/` | scan + inject `SKILL.md` |
62|62|| `sdk/` | codebase scanner, `ingestion.py` (2-tier doc→memory), onboarding wizard |
63|63|| `mcp/` | stdio server, JSON-RPC 2.0, `CognitiveToolsDispatcher` (budgeted egress) |
64|64|| `cli/` | init, scan, mcp, plan, critic, reflect, memory, skill, session |
65|65|| `flow.py` | FLOW_SKILL task-engine bridge |
66|66|
67|67|## FLOW_SKILL
68|68|
69|69|MCP tools: `flow_task_submit` / `flow_task_status`, `flow_plan_create` / `flow_plan_approve` / `flow_plan_status`.
70|70|`flow_plan_approve` = human gate. Sub-agents run in parallel only after approval.
71|71|
72|72|## Test
73|73|
74|74|```bash
75|75|pytest -q
76|76|```
77|77|
78|78|## Docs
79|79|
80|80|- `QUICKSTART.md` — install + usage (verified commands)
81|81|- `docs/PROJECT_MAP.md` · `docs/specs/` · `docs/failure-taxonomy.md`
82|82|- `CAPABILITY_MAP.md` — 7-module map + specs
83|83|- `Archive/bigdata-v04/` — archived, not part of runtime
84|84|
85|
86|**Windows Note:** Use absolute Windows paths for `AGENT_SYSTEM_DB_DIR` (e.g., `D:\tmp\db`) to avoid POSIX path issues in Git Bash.