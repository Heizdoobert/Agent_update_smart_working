# Requirements Ledger

Status: Draft for HARD GATE 2. Branch `docs/srs-architecture` (base `origin/main` 806268c).

Running record of every requirement captured during discovery (Phase B, 2026-12-15).

- `R-xx`: fact established from code. Line numbers are verified against `main` (806268c) for agent-system and against FLOW_SKILL `feature/orchestrator-route` (b582a35). FLOW_SKILL citations: [VERIFY] against FLOW_SKILL `main` before relying on them.
- `A-x.y`: answer given by the owner in discovery group x. "default" means the owner accepted the default the analyst proposed.
- Status: **Code-confirmed** (true today), **Answered** (decision, To-Be unless also code-confirmed), **Gap** (decided or known, not implemented), **Superseded**.

| ID | Group | Requirement | Source | Status |
|---|---|---|---|---|
| R-01 | 1 | agent-system ships a CLI `agent-system` and a stdio MCP server exposing 15 tools | `pyproject.toml:14`; `agent_system/mcp/tools.py:41-277` | Code-confirmed |
| R-02 | 1 | Zero runtime dependencies; optional extras `embed`, `test`, `mutation` | `pyproject.toml` (`dependencies`, `[project.optional-dependencies]`) | Code-confirmed |
| R-03 | 5 | SQLite store (WAL, busy_timeout 5000 ms) with tables sessions, traces, memories, memory_vectors, semantic_memories, checkout_documents, recovery_recipes, plus optional FTS5 `semantic_fts` | `agent_system/storage/sqlite_store.py:40-42,102-176`; `agent_system/memory/episodic.py:25`; `agent_system/memory/semantic.py:273` | Code-confirmed |
| R-04 | 6 | CI: static gate, then pytest on a Linux + Windows matrix, plus a doctor gate | `.github/workflows/ci.yml` | Code-confirmed |
| R-05 | 1 | Results of `agent-system memory search` are not used as a documentation source (store contains other projects' material) | Docs/history audit | Decision |
| R-06 | 1 | "Close_workflow" is the GitHub name of the FLOW_SKILL repo; the `closed-loop-task-engine` skill in `~/.claude/skills` is byte-identical to `FLOW_SKILL/skills/closed-loop-task-engine/SKILL.md` | `AGENT_SETUP.md:10` (worktree 4fc4-base); `diff -q` | Code-confirmed |
| R-07 | 3 | agent-system ↔ FLOW_SKILL wiring: 12 wired, 3 partial, 1 missing of 16 rows; score = (12 + 0.5 × 3) / 16 = 13.5 / 16 ≈ 84% (a partial row counts half); ≈90% once row 16 is resolved by A-3.0 | Wiring matrix (discovery Q1.3) | Discovery-derived |
| R-08 | 3 | FLOW concurrency: `FLOW_PARALLEL` default 3 per plan, `FLOW_MAX_AGENTS` default 4 global, `FLOW_MAX_STEPS` default 8 | `FLOW_SKILL/flow_engine/plan/execute.py:295`; `FLOW_SKILL/flow_engine/agents.py:119`; `FLOW_SKILL/flow_engine/plan/lifecycle.py:171` | Code-confirmed |
| R-09 | 4 | Defect: steps sharing files can start in the same batch (`ready` computed once per loop, not rechecked inside the batch) | `FLOW_SKILL/flow_engine/plan/execute.py:300-304`; plan 20261209-101230-139f | Code-confirmed (defect) |
| R-10 | 4 | FLOW test fixture removes `FLOW_PARALLEL`/`FLOW_MAX_AGENTS`, so plan tests run with the defaults (3/4); `test_end_to_end_parallel_steps_merge_and_evidence` asserts two steps really run at once. No test declares overlapping `files` on concurrent steps, so the same-file batch bug (R-09) is uncovered | `FLOW_SKILL/tests/conftest.py:92-99`; `FLOW_SKILL/tests/test_plan.py:82-95`; `FLOW_SKILL/tests/test_agents.py:168-188` | Code-confirmed (gap) |
| R-11 | 5 | MCP `flow_plan_create` has no `brief` argument, although FLOW `create()` accepts one | `agent_system/mcp/tools.py:214-225`; `FLOW_SKILL/flow_engine/plan/lifecycle.py:252` | Gap |
| R-12 | 1 | "Folder Agent" has no definition anywhere searched | grep, 0 hits | Superseded by A-3.0 |
| A-0 | — | Documentation is written in English; Current-State Brief and Elicitation Plan approved (HARD GATE 1) | Owner, Gate 1 | Answered |
| A-1.1 | 1 | The only human actor is the owner (single developer, personal use) | Owner | Answered |
| A-1.2 | 1 | Domain is agent-system only; other projects' material (Supabase, Light-Story, Pixi, MIGRATION-LOG content) is out of scope | Owner | Answered |
| A-1.3 | 1 | Next need: measure agent-system wiring to Folder Agent / Close_workflow, and whether it auto-runs 1 orchestrator + max 2-3 sub-agents | Owner | Answered (see R-07, R-08) |
| A-1.4 | 1 | Keep `distillation/` (Distiller) and `reasoning/graph.py` (ThoughtGraph) | Owner | Answered |
| A-1.5 | 1 | FLOW_SKILL is part of the product contract; its plan lifecycle is documented here | Owner | Answered |
| A-1.6 | 1 | Distribution stays repo-only; Windows and Linux are first-class, macOS secondary | Owner | Answered |
| A-1.7 | 1 | Target runtime is Python 3.14 and must work there | Owner | Answered |
| A-2.1 | 2 | "Folder Agent" = new folder-scoped role (read all, write approved paths) | Owner answered "true" | Superseded by A-3.0 |
| A-2.2 | 2 | Hybrid orchestration: an LLM orchestrator plans, interviews and obtains approval; the Python runner executes | Owner | Answered |
| A-2.3 | 2 | "Max 2-3 sub-agents" means concurrent sub-agents; keep `FLOW_PARALLEL=3`; total steps bounded only by `FLOW_MAX_STEPS` | Owner | Answered |
| A-2.4 | 2 | Only the owner approves, and approves the orchestrator's plan; after approval sub-agents need no further approval | Owner | Answered |
| A-2.5 | 2 | Sub-agents may commit, push and open PRs; the engine must support Windows (no Linux-only sandbox dependency) | Owner | Answered / Gap |
| A-2.6 | 2 | Remove the local (Ollama) backend; the model is chosen in the orchestrator's first question to the owner after it takes a task | Owner | Answered |
| A-2.7 | 2 | Documentation describes the `main` branch | Owner | Answered |
| A-3.0 | 3 | "Folder Agent" is the existing `agent_scan` MCP tool | Owner | Answered |
| A-3.1 | 3 | Plan states gain `cancelled` and `paused` | Owner | Answered |
| A-3.1b | 3 | `partial` is retryable (`flow-task retry`), not terminal | Owner (default) | Superseded by A-7.5 (`partial` folded into `paused`, reason `partial_steps`) |
| A-3.2 | 3 | A SHIP NO-GO changes the plan state | Owner | Answered |
| A-3.2b | 3 | `state.json` is the single source of truth; logs and `STATUS.md` are derived; NO-GO sets `blocked` | Owner (default) | Partly superseded: single source of truth stands; "NO-GO sets `blocked`" superseded by A-7.5 (`paused`, reason `ship_no_go`) |
| A-3.3 | 3 | When a step is stuck, the orchestrator asks the owner; no automatic re-plan | Owner (default) | Answered; refined by A-7.2 (plan `paused`, reason `stuck`) |
| A-3.4 | 3 | Sub-agents never merge into `main`; one PR from `flow/<pid>` to `main`; the owner merges | Owner (default) | Answered |
| A-3.5 | 3 | Models are chosen per role (planner, worker, evaluator, SHIP) and stored in `plan.json` | Owner (default) | Answered |
| A-3.6 | 3 | Memories are deduplicated by content, no TTL; other-project memories are removed | Owner (default) | Answered |
| A-3.7 | 3 | One session per plan; the session ends when the plan reaches a terminal state | Owner (default) | Answered |
| A-4.1 | 4 | A critic that throws is recorded as failed; `CriticEngine` continues with the others | Owner (default) | Answered / Gap |
| A-4.2 | 4 | The reflector trailing-newline defect must be fixed | Owner (default) | Answered / Gap |
| A-4.3 | 4 | Steps sharing any file never run concurrently, enforced inside a batch | Owner (default) | Answered / Gap |
| A-4.4 | 4 | Keep $3.00 per plan, $0.40 per step, 600 s timeout, 2 retries; budget exhaustion moves the plan to `paused` | Owner (default) | Answered; still valid under A-7.2 (reason `budget_exhausted`) |
| A-4.5 | 4 | Cancel kills running sub-agents, keeps worktrees and branches, leaves PRs open as drafts | Owner (default) | Answered |
| A-4.6 | 4 | When the single merge-conflict rescue fails, the orchestrator asks the owner | Owner (default) | Answered; refined by A-7.2 (plan `paused`, reason `merge_conflict`) |
| A-4.7 | 4 | Mutation targets are per module (90 core/memory/storage, 85 reasoning/reflection/sdk, 80 cli/doctor/flow), run on demand, not a release gate | Owner (default) | Answered |
| A-5.1 | 5 | The global DB (`~/.agent_system/agent_system.db`) is authoritative for memory, recipes and sessions; `.agent/memory.db` is a rebuildable per-project scan index | Owner (default) | Answered |
| A-5.2 | 5 | Schema versioning via `PRAGMA user_version` with numbered forward-only migrations | Owner (default) | Answered / Gap |
| A-5.3 | 5 | MCP `flow_plan_create` gains `brief` and per-role `models` arguments | Owner (default) | Answered / Gap |
| A-5.4 | 5 | Redis is optional; without it the file store and a local queue are used | Owner (default) | Answered |
| A-5.5 | 5 | Allowed backends: claude, agy, opencode, hermes; the HTTP `api` backend only for text-only (no file edit) steps | Owner (default) | Answered |
| A-5.6 | 5 | Each repo keeps its own config; docs carry one combined env-var table | Owner (default) | Answered |
| A-5.7 | 5 | The FLOW engine calls `agent_scan` when a plan is created | Owner (default) | Answered / Gap |
| A-6.1 | 6 | Windows: native, no sandbox, sub-agents confined to their worktree, warning logged; WSL optional | Owner (default) | Answered |
| A-6.2 | 6 | Secrets only from environment variables, never written to logs or memory; the `claude.real` path becomes configurable via `AGENT_SYSTEM_CLAUDE` | Owner (default) | Answered / Gap |
| A-6.3 | 6 | Append-only JSON-lines audit log in `plans/<pid>/journal` for approval, push, PR, cancel and budget stop (who, what, when, commit SHA) | Owner (default) | Answered / Gap |
| A-6.4 | 6 | Performance: non-FLOW MCP call ≤ 1 s; memory search over 10k items ≤ 200 ms; plan runtime bounded by budget and timeout | Owner (default) | Answered |
| A-6.5 | 6 | CI: Windows and Linux required, macOS allowed to fail; add FLOW_SKILL tests with `FLOW_PARALLEL=3`; add pip-audit; mutation testing stays manual | Owner (default) | Answered / Gap; "macOS allowed to fail" superseded (Owner, 2026-12-30): macOS is not needed and CI no longer runs on it |
| A-6.6 | 6 | Repo-only install via `~/.local/bin/agent-system` → main checkout; single version source `pyproject.toml`; CHANGELOG entry and git tag per release; owner owns CHANGELOG | Owner (default) | Answered |
| A-6.7 | 6 | No MCP auth and no rate limit (stdio parent is trusted); load bounded by `FLOW_MAX_AGENTS=4` and budgets | Owner (default) | Answered |
| A-7.1 | 7 | The orchestrator never commits, pushes or opens PRs; only sub-agents do, after owner approval (Evaluator D4) | Owner, 2026-12-15 | Answered |
| A-7.2 | 7 | A plan never moves to failed automatically: step error, stuck step, merge-conflict rescue failure, budget exhaustion and SHIP NO-GO all move it to `paused` with a `reason`; the owner resumes or retries a paused plan (Evaluator D5) | Owner, 2026-12-15 | Answered |
| A-7.3 | 7 | The only route to a terminal failure is the owner cancelling, allowed from any non-terminal state (`awaiting_approval`, `approved`, `running`, `paused`) to `cancelled` (Evaluator D15) | Owner, 2026-12-15 | Answered |
| A-7.4 | 7 | Keep `cancelled`; remove the `failed` plan state. To-Be plan states: `awaiting_approval`, `approved`, `running`, `paused`, `done`, `rejected`, `cancelled`; terminal: `done`, `rejected`, `cancelled` | Owner, 2026-12-15 | Answered |
| A-7.5 | 7 | `blocked` and `partial` are folded into `paused`; `paused.reason` ∈ `step_failed`, `stuck`, `merge_conflict`, `budget_exhausted`, `ship_no_go`, `partial_steps`, `plan_changed`, `owner_pause`; plus `runner_error` and `integration_failed` (implementer-named under A-7.2). Full ordered list: `step_failed`, `stuck`, `merge_conflict`, `budget_exhausted`, `ship_no_go`, `partial_steps`, `plan_changed`, `runner_error`, `integration_failed`, `owner_pause` | Owner-confirmed reading + A-7.2 | Answered. Note (Evaluator round 2, N1): runner errors (setup exception, loop exception, resumes over `FLOW_MAX_RESUMES`) also pause under A-7.2; the implementer added reason `runner_error` for them. Note (Evaluator round 3, D1): integration failure with every step done (As-Is `partial`, `FLOW_SKILL/flow_engine/plan/execute.py:338-347`) pauses with reason `integration_failed` |
