# Agent System

Cognitive engine for AI agents. CLI + zero-dependency MCP server. 3-tier memory, A*/MCTS planning, critic + reflection loop.

**Current release: v0.5.1** — 445 tests passing, adversarial-audit hardened (Rounds 16–20), rules-quality fixes. See [CHANGELOG.md](CHANGELOG.md).

## Install

Python **>=3.14** (floor — 3.9–3.13 won't run).

```bash
pip install -e ".[embed]"     # [embed] = vector search (fastembed); drop if BM25 only
agent-system install --target mcp   # register MCP: Claude Desktop, Cursor, Windsurf, Antigravity
agent-system doctor              # health: python>=3.14, schema-v2 tables, priors-smoke, embeddings, clients, flow-task
```

Env:
- `AGENT_SYSTEM_DB_DIR` — move DB (default `~/.agent_system/agent_system.db`)
- `AGENT_SYSTEM_NO_EMBED=1` — force BM25
- `AGENT_SYSTEM_LLM_PATCH=1` — `reflect` calls Claude to patch what rule-patcher can't (sends the artifact source to the Anthropic API via the `claude` CLI; the model's output is only accepted if it adds no new imports or calls, so it cannot repair syntax errors and rejects fixes that add or change calls. The AST check is a best-effort heuristic, not a security boundary; accepted LLM output is untrusted, is flagged `llm_patched`/`requires_review`, and must be reviewed before use)

## Core flow

Plan (A*/MCTS), Critic score, Reflect (<=5 rounds), Output. Every output passes Critic before delivery.

## Memory (3-tier) + Context budgeting

Three-tier memory with hybrid retrieval (FTS5 BM25 + optional vectors, RRF fusion):

- **Semantic** — `semantic_memories` + `memory_vectors` + `semantic_fts`. Parent-Child ingestion: docs split by heading into short "child" insights, each linked to a `doc_parent:<file>` parent for trace expansion.
- **Episodic** — recovery recipes (`recovery_recipes`), keyed lookup.
- **Scratchpad** — per-step observation, clamped at `SCRATCHPAD_STEP_BYTES`.

**`ContextBudget`** (`core/truncator.py`) — byte ceilings every egress path enforces:

| Constant | Bytes | Use |
|---|---|---|
| `INSIGHT_MAX_CHARS` | 200 ch | rank-4+ insight clamp in prompts |
| `SCRATCHPAD_STEP_BYTES` | 16 384 | one scratchpad observation |
| `EPISODIC_PARENT_BYTES` | 32 768 | expand one parent trace/recipe |
| `MCP_DEFAULT_BYTES` | 16 384 | default MCP tool egress |
| `MCP_EXPANDED_BYTES` | 49 152 | `agent_context_prepare` / expanded search |
| `TOTAL_MEMORY_PROMPT_BYTES` | 98 304 | total memory injection ceiling |

New / upgraded MCP surface (all budgeted, valid JSON under the cap):

- **`agent_context_prepare`** — goal → `{memories, matched_skills, budget_info}`; best-memory-first "anti lost-in-the-middle" ordering; `detail_level = summary|expanded` (`expanded` = `expand_parents`).
- **`agent_memory_search`** — `detail_level` / `expand_parents` toggle the 48 KB expanded egress.
- **`agent_reflect`** — returns a structured JSON contract `{success, status, score, artifact, message, recipe_recorded}` (consistent with `agent_critic`/`agent_plan`). Backed by the **Monotonic Score Guard** (never regresses a higher score) + an **Auto-Recipe loop** that records a recovery recipe keyed by `task_id`/`issue_key` when a reflection resolves.
- **Memory-guided planning priors** — `agent_plan` reads recipes + semantic memory into A*/MCTS priors; CLI `plan --no-memory-priors` to disable.
- **Polarity Guard** keeps similar memories separate when English or Vietnamese negation or a recognized antonym signals opposing instructions. Distinct nonempty issue keys also prevent a merge.
- **Per-tool MCP telemetry** — `agent-system metrics --by-tool` shows call counts, payload sizes, and budget utilization by tool for dispatches observed in the current process. A fresh CLI process can show an empty breakdown.
- **Session Token Accounting** — on by default on the MCP stdio path. `MCPServer` self-constructs a `SessionManager` (or accepts an injected one) and threads it into the dispatcher; dispatches carrying a `session_id` persist token usage (atomic `BEGIN IMMEDIATE`) to the `sessions` table. `agent-system metrics` surfaces a **Runtime Telemetry** section (9 metrics from `RuntimeTelemetryCollector`).

## Modules

| | |
|---|---|
| `core/` | contracts, truncator (`ContextBudget`), session |
| `reasoning/` | AStarPlanner, MCTSPlanner, ThoughtGraph, `priors.py` (memory-guided priors) |
| `reflection/` | CriticEngine + adapters, SelfReflector |
| `memory/` | Episodic (recipe), Semantic (FTS5 BM25 + opt vectors, parent-child), Scratchpad |
| `skills/` | scan + inject `SKILL.md` |
| `sdk/` | codebase scanner, `ingestion.py` (2-tier doc→memory), onboarding wizard |
| `mcp/` | stdio server, JSON-RPC 2.0, `CognitiveToolsDispatcher` (budgeted egress) |
| `cli/` | init, scan, mcp, plan, critic, reflect, memory, skill, session |
| `flow.py` | FLOW_SKILL task-engine bridge |

## FLOW_SKILL

MCP tools: `flow_task_submit` / `flow_task_status`, `flow_plan_create` / `flow_plan_approve` / `flow_plan_status`.
`flow_plan_approve` = human gate. Sub-agents run in parallel only after approval.

## agent-top (terminal dashboard)

Live view of every agent on this host: agent tree (model, uid, RUN/DONE/FAIL/IDLE, elapsed), task queue
(flow_engine.log tasks + agent-bridge plan steps) and the event log of the selected agent. Stdlib curses, no network;
it reads the observe spools (`~/.local/state/agent-events`, `/var/lib/agent-events/*`, `/var/lib/agent-bridge/events/*`)
with the forwarder readers and the roster logic. Unreadable sources are skipped and shown as `unavailable`.
Metadata only: event type, tool name, Agent `description`, ids. Prompt text and tool input/output never render.

```bash
/usr/bin/python3.11 -m agent_system.observe.top          # or: agent-top   (q quit, j/k select, Tab panel, f running-only)
/usr/bin/python3.11 -m agent_system.observe.top --once   # one plain-text frame to stdout
```

## Test

```bash
pytest -q   # 445 passed, 1 skipped (Python 3.14)
```

## Static gate

Run the shared authoring/CI gate after activating the environment:

```bash
python scripts/check_static.py
python scripts/check_static.py --root agent_system --imports --exports
```

The gate runs Ruff, strict mypy, `compileall`, then a standard-library AST
check for local imports, cycles, declared dependencies, and literal package
exports. Dynamic imports and computed exports are reported as unverified.
Enable the repository hook explicitly with `git config core.hooksPath .githooks`;
first record any existing value with `git config --get core.hooksPath`. It
refuses partial staging or unstaged tracked edits before running the gate.
Restore the recorded value, or unset it only when there was no prior hook path.

## Docs

- `QUICKSTART.md` — install + usage (verified commands)
- `docs/PROJECT_MAP.md` · `docs/specs/` · `docs/failure-taxonomy.md`
- `CAPABILITY_MAP.md` — 7-module map + specs
- `Archive/bigdata-v04/` — archived, not part of runtime

**Windows Note:** Use absolute Windows paths for `AGENT_SYSTEM_DB_DIR` (e.g., `D:\tmp\db`) to avoid POSIX path issues in Git Bash.
