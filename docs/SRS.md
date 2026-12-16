# Software Requirements Specification: agent-system + FLOW_SKILL

Version 1.0 (draft for HARD GATE 2), 2026-12-15. Describes the `main` branch (A-2.7).

## 1. Purpose

agent-system is a cognitive engine for AI coding agents: memory, planning, self-critique and byte budgets, exposed as a CLI and a stdio MCP server. FLOW_SKILL ("Close_workflow", R-06) is the task engine that turns an approved plan into parallel sub-agent work in git worktrees. The owner treats both as one product (A-1.5). This SRS states what the system does today (**As-Is**) and what discovery decided it must do (**To-Be**).

Conventions:
- **As-Is** requirements cite code. agent-system lines are verified against `main` (806268c). FLOW_SKILL lines are verified against `feature/orchestrator-route` (b582a35); [VERIFY] them against FLOW_SKILL `main`.
- **To-Be** requirements cite an owner answer (`A-x.y`, see [REQUIREMENTS_LEDGER.md](REQUIREMENTS_LEDGER.md)) and are not implemented yet.
- Related documents: [ARCHITECTURE.md](ARCHITECTURE.md), [API_SPEC.md](API_SPEC.md), [DATABASE_DESIGN.md](DATABASE_DESIGN.md), [STATE_MACHINES.md](STATE_MACHINES.md), [RBAC_MATRIX.md](RBAC_MATRIX.md), [ADR/](ADR/).

## 2. Scope

**In scope**
- agent-system package `agent_system/` (core, memory, reasoning, reflection, sdk, skills, storage, mcp, cli, doctor, metrics, flow bridge, distillation).
- FLOW_SKILL plan lifecycle, orchestration and sub-agent execution as far as agent-system drives it (A-1.5).
- Python 3.14 (A-1.7); Windows and Linux first-class, macOS secondary (A-1.6).
- Repo-only distribution via `~/.local/bin/agent-system` pointing at the main checkout (A-6.6).

**Out of scope**
- Material belonging to other projects: Supabase / Light-Story / Pixi rules, `docs/MIGRATION-LOG.md` content, and other projects' memories in the knowledge store (A-1.2, A-3.6).
- PyPI or wheel publishing (A-1.6).
- Multi-user operation, authentication, rate limiting (A-1.1, A-6.7).
- Local LLM backends such as Ollama (A-2.6).

## 3. Actors

| Actor | Description | Source |
|---|---|---|
| Owner | Single human user, sole approver, sole merger to `main` | A-1.1, A-2.4, A-3.4 |
| LLM orchestrator | Agent session (e.g. Claude Code) that takes a `task:[...]`, asks the owner for model choice, interviews, scans, creates the plan and requests approval | A-2.2, A-2.6 |
| Python runner | FLOW `execute.run`, launched detached after approval; schedules steps, merges results, writes reports | A-2.2; `FLOW_SKILL/flow_engine/plan/lifecycle.py:325` |
| Sub-agent | One-shot CLI process executing one step in its own worktree | A-2.5; `FLOW_SKILL/flow_engine/agents.py:464` |
| CI | GitHub Actions static gate + test matrix + doctor gate | R-04 |

Permissions per actor: [RBAC_MATRIX.md](RBAC_MATRIX.md).

## 4. Functional requirements

### 4.1 Memory

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-01 | Index documents into semantic memory and search them with hybrid ranking: SQLite FTS5 (fallback pure-Python BM25) plus optional vectors, fused with RRF (k=60) | As-Is | `agent_system/memory/semantic.py:33,127,245,273`; `agent_system/mcp/tools.py:125,156` |
| FR-02 | Optional embeddings via fastembed; when absent or disabled (`AGENT_SYSTEM_NO_EMBED`) the system works without vectors | As-Is | `agent_system/memory/embedder.py:1,25-32` |
| FR-03 | Record and look up recovery recipes keyed by issue key | As-Is | `agent_system/memory/episodic.py:88,111`; `agent_system/mcp/tools.py:169,181` |
| FR-04 | Record episodic traces per task | As-Is | `agent_system/memory/episodic.py:36,61` |
| FR-05 | Deduplicate memories by content; no TTL | To-Be | A-3.6 |
| FR-06 | Remove other-project memories from the store | To-Be | A-3.6, A-1.2 |
| FR-07 | Global DB is authoritative for memory, recipes, sessions; `.agent/memory.db` is a rebuildable scan index | To-Be (clarifies As-Is) | A-5.1 |

### 4.2 Planning and reasoning

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-08 | Synthesize an action plan with A* or MCTS from an initial state and goal key | As-Is | `agent_system/reasoning/astar.py:38`; `agent_system/reasoning/mcts.py:60`; `agent_system/cli/main.py:87,610`; `agent_system/mcp/tools.py:41` |
| FR-09 | Keep ThoughtGraph (`reasoning/graph.py`) and Distiller (`distillation/`) as public library APIs | As-Is (no runtime caller) | A-1.4 |

### 4.3 Reflection and critic

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-10 | Audit an artifact against static rules with all configured critics; PASS when average score ≥ 80 and no ERROR diagnostic, else REJECT | As-Is | `agent_system/reflection/critic.py:102,127-135`; `agent_system/mcp/tools.py:76` |
| FR-11 | Self-reflect and auto-patch an artifact, with rollback on regression, persisting insights and recovery recipes | As-Is | `agent_system/reflection/reflector.py:78,103,177,219` |
| FR-12 | LLM patcher (`claude -p`) runs only when `AGENT_SYSTEM_LLM_PATCH=1` | As-Is | `agent_system/reflection/llm_patcher.py:49-50` |
| FR-13 | A critic that raises is recorded as failed and the engine continues with the remaining critics | To-Be | A-4.1 |
| FR-14 | Auto-patching preserves a trailing newline | To-Be | A-4.2 |

### 4.4 Budgets

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-15 | Bound egress with byte budgets: MCP default 16 KB, expanded 48 KB, scratchpad step 16 KB, episodic parent 32 KB, total memory prompt 96 KB; truncation keeps JSON valid | As-Is | `agent_system/core/truncator.py:14-27,187` |
| FR-16 | Track session token usage | As-Is | `agent_system/core/session.py:111,230` |

### 4.5 Scan ("Folder Agent")

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-17 | Scan a codebase root and return manifest, tech stack, test runner, coding rules | As-Is | `agent_system/sdk/scanner.py:72,82`; `agent_system/mcp/tools.py:264,706`; A-3.0 |
| FR-18 | The FLOW engine calls `agent_scan` when a plan is created | To-Be | A-5.7 |

### 4.6 MCP and CLI surface

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-19 | Serve 15 MCP tools over JSON-RPC 2.0 stdio; CLI subcommands doctor, install, init, scan, mcp, plan, critic, reflect, memory, skill, session, metrics | As-Is | `agent_system/mcp/tools.py:41-277`; `agent_system/cli/main.py:560-703` |
| FR-20 | `flow_plan_create` accepts `brief` (interview result) and per-role `models` | To-Be | A-5.3, A-3.5; R-11 |
| FR-21 | Write MCP client config for supported clients (`agent-system install`) | As-Is | `agent_system/cli/main.py:512,565`; `agent_system/sdk/installer.py` |

Full tool contracts: [API_SPEC.md](API_SPEC.md).

### 4.7 Flow lifecycle

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-22 | Create a plan (status `awaiting_approval`), approve it (freeze plan hash), reject it, retry it from `failed`/`partial` | As-Is | `FLOW_SKILL/flow_engine/plan/lifecycle.py:252,304,371,382,397,414`; `agent_system/mcp/tools.py:690,697` |
| FR-23 | Refuse to run a plan whose content changed after approval | As-Is | `FLOW_SKILL/flow_engine/plan/execute.py:252` |
| FR-24 | Plan states are `awaiting_approval`, `approved`, `running`, `paused`, `done`, `rejected`, `cancelled`; terminal = `done`, `rejected`, `cancelled`. The As-Is states `failed`, `partial` and `blocked` are removed; `paused` carries a `reason` | To-Be (adds `paused`, `cancelled`; removes `failed`, `partial`) | A-3.1, A-7.2, A-7.4, A-7.5; transitions in [STATE_MACHINES.md](STATE_MACHINES.md) |
| FR-25 | `state.json` is the single source of truth for plan status; logs and `STATUS.md` are derived from it | To-Be | A-3.2b |
| FR-26 | A SHIP NO-GO moves the plan to `paused` with reason `ship_no_go` | To-Be | A-3.2, A-7.5 |
| FR-27 | Cancel kills running sub-agents, keeps worktrees and branches, leaves PRs open as drafts | To-Be | A-4.5 |
| FR-28 | One session per plan, ended when the plan reaches a terminal state | To-Be | A-3.7 |
| FR-29 | Append-only JSON-lines audit log in `plans/<pid>/journal` recording approval, push, PR, cancel and budget stop with actor, time and commit SHA | To-Be | A-6.3 |
| FR-41 | A plan never moves to a failure state automatically: step error, stuck step, merge-conflict rescue failure, budget exhaustion, SHIP NO-GO, unfinished steps, a plan changed after approval, runner errors (setup exception, loop exception, resumes over `FLOW_MAX_RESUMES`) and an integration failure after every step is done all move it to `paused` with a `reason`; the owner resumes or retries a paused plan | To-Be (today these end `failed`/`partial`/`done`) | A-7.2, A-7.5 |
| FR-42 | The owner can cancel a plan from any non-terminal state (`awaiting_approval`, `approved`, `running`, `paused`); `cancelled` is the only unsuccessful terminal state | To-Be | A-7.3, A-7.4 |

### 4.8 Orchestration

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-30 | Hybrid orchestration: the LLM orchestrator plans and obtains approval; the Python runner executes | To-Be (runner As-Is) | A-2.2 |
| FR-31 | Execute steps as a DAG; each step runs in its own worktree on `flowstep/<pid>/<sid>` and merges into `flow/<pid>` | As-Is | `FLOW_SKILL/flow_engine/plan/execute.py:106,235,298` |
| FR-32 | At most `FLOW_PARALLEL` (default 3) steps run concurrently per plan and `FLOW_MAX_AGENTS` (default 4) agent processes globally; at most `FLOW_MAX_STEPS` (default 8) steps per plan | As-Is | R-08; A-2.3 |
| FR-33 | Retry a failed step up to `FLOW_RETRIES` (default 2) times; an identical failure 3 times marks it stuck | As-Is | `FLOW_SKILL/flow_engine/plan/execute.py:130,172-174` |
| FR-34 | On a stuck step or a failed merge-conflict rescue, the plan is `paused` and the orchestrator asks the owner | To-Be | A-3.3, A-4.6, A-7.2 |
| FR-35 | After approval, sub-agents may commit, push and open PRs without further approval; they never merge into `main`; the result is one PR `flow/<pid>` → `main` merged by the owner | To-Be | A-2.4, A-2.5, A-3.4 |
| FR-43 | The orchestrator never commits, pushes or opens PRs | To-Be | A-7.1 |
| FR-36 | Recall memory before each step and record a recovery recipe after a first failure | As-Is | `FLOW_SKILL/flow_engine/plan/execute.py:122,176,182-183` |
| FR-37 | Redis is optional; without it, the file store and a local queue are used | To-Be | A-5.4 |

### 4.9 Model selection

| ID | Requirement | Type | Source |
|---|---|---|---|
| FR-38 | The orchestrator's first question after taking a task asks the owner which model each role (planner, worker, evaluator, SHIP) uses | To-Be | A-2.6, A-3.5 |
| FR-39 | The chosen models are stored in `plan.json` and reused on resume | To-Be | A-3.5 |
| FR-40 | Allowed backends: claude, agy, opencode, hermes; the HTTP `api` backend only for steps that do not edit files; no local backend | To-Be (claude, agy, opencode, api exist As-Is; hermes [VERIFY]) | A-5.5, A-2.6; `FLOW_SKILL/flow_engine/agents.py:464` |

## 5. Business rules

| ID | Rule | Type | Source |
|---|---|---|---|
| BR-01 | Only the owner approves a plan; the orchestrator calls `flow_plan_approve(confirmed=true)` only after the owner's explicit OK. Today this is policy only: `confirmed` carries no identity | To-Be policy / As-Is gap | A-2.4; `agent_system/mcp/tools.py:698` |
| BR-02 | Steps that share any file never run concurrently, including within one launch batch | To-Be | A-4.3; R-09 |
| BR-03 | Budget defaults: $3.00 per plan, $0.40 per step, 600 s timeout, 2 retries | As-Is values | A-4.4; `FLOW_SKILL/flow_engine/plan/execute.py:130,140,371-372` |
| BR-04 | Budget exhaustion moves the plan to `paused` with reason `budget_exhausted` (today: step marked failed) | To-Be | A-4.4; `FLOW_SKILL/flow_engine/plan/execute.py:307-310` |
| BR-05 | A critic exception never aborts the critic run | To-Be | A-4.1 |
| BR-06 | Mutation targets per module: 90% core/memory/storage, 85% reasoning/reflection/sdk, 80% cli/doctor/flow; run on demand; not a release gate | To-Be | A-4.7 |
| BR-07 | Secrets come only from environment variables and are never written to logs or memory | To-Be | A-6.2 |
| BR-08 | As-Is: the patcher binary is `AGENT_SYSTEM_CLAUDE` or `claude` on PATH; relative paths are refused. The former `~/.local/bin/claude.real` fallback is removed (`dd3443a`). To-Be: none further | As-Is | `agent_system/reflection/llm_patcher.py:287-289`; A-6.2 |
| BR-09 | Single version source is `pyproject.toml`; each release gets a CHANGELOG entry and a git tag; the owner owns the CHANGELOG | To-Be | A-6.6 |
| BR-10 | Schema changes use `PRAGMA user_version` with numbered forward-only migrations | To-Be | A-5.2; today ad-hoc `ALTER` at `agent_system/storage/sqlite_store.py:166-174` |

## 6. Edge cases

| ID | Case | Expected behaviour | Type | Source |
|---|---|---|---|---|
| EC-01 | fastembed missing | Search falls back to lexical ranking | As-Is | FR-02 |
| EC-02 | SQLite built without FTS5 | Pure-Python BM25 fallback | As-Is | `agent_system/memory/semantic.py:262` |
| EC-03 | Concurrent writers on the SQLite DB | WAL mode, wait up to 5 s for locks | As-Is | `agent_system/storage/sqlite_store.py:40-42` |
| EC-04 | `flow-task` not installed | Bridge returns an error string, no crash | As-Is | `agent_system/flow.py:24` |
| EC-05 | Plan edited after approval | As-Is: run fails. To-Be: plan `paused` with reason `plan_changed`; owner re-approves or cancels | As-Is / To-Be | FR-23; A-7.2 |
| EC-06 | Dependency of a step fails | Dependent step is marked `skipped` | As-Is | `FLOW_SKILL/flow_engine/plan/execute.py:302-303` |
| EC-07 | Owner cancels mid-run | Kill, keep worktrees and branches, draft PRs | To-Be | A-4.5 |
| EC-08 | Windows host | No sandbox, sub-agents confined to their worktree, warning logged; WSL optional | To-Be | A-6.1 |
| EC-09 | Redis unavailable | File store and local queue continue | To-Be | A-5.4 |
| EC-10 | Resume after crash | Same models as stored in `plan.json` | To-Be | A-3.5 |
| EC-11 | Merge-conflict rescue fails | Plan goes to `paused`; orchestrator asks the owner instead of failing the step | To-Be | A-4.6, FR-34 |

## 7. Non-functional requirements (summary)

Details and rationale in [ARCHITECTURE.md](ARCHITECTURE.md).

- Python 3.14; Windows and Linux required, macOS best effort (A-1.6, A-1.7, A-6.5).
- Non-FLOW MCP call ≤ 1 s; memory search over 10k items ≤ 200 ms (A-6.4) [VERIFY: no benchmark exists yet].
- No auth, no rate limit; trust boundary is the stdio parent; load bounded by `FLOW_MAX_AGENTS` and budgets (A-6.7).
- CI adds FLOW_SKILL tests with `FLOW_PARALLEL=3` and pip-audit (A-6.5).
- Zero runtime dependencies for agent-system (R-02).

## 8. Acceptance criteria

Each criterion is a test that must pass. As-Is criteria should already pass on `main`; To-Be criteria fail until implemented.

| FR/BR | Acceptance criterion |
|---|---|
| FR-01 | Index 3 documents, search a term present in one; that document ranks first; result is ≤ 16 KB |
| FR-02 | With `AGENT_SYSTEM_NO_EMBED=1`, index and search succeed and no vector is stored |
| FR-03 | `recipe-record` then `recipe-get` with the same key returns the recipe |
| FR-04 | Recorded traces for a task id are returned in step order |
| FR-05 | Indexing identical content twice yields one memory row |
| FR-06 | After cleanup, searches for other-project markers (e.g. "Light-Story", "Close_workflow ARCHITECTURE v3.0") return no hits |
| FR-07 | Deleting `.agent/memory.db` and re-running `agent-system scan` restores it; global DB untouched |
| FR-08 | `agent-system plan` with A* and with MCTS returns a plan reaching the goal key on a fixture state |
| FR-09 | `from agent_system.reasoning import ThoughtGraph` and Distiller import and their unit tests pass |
| FR-10 | Artifact with one ERROR diagnostic is REJECT even if the average score ≥ 80 |
| FR-11 | A patch that lowers the score is rolled back to the best artifact |
| FR-12 | Without `AGENT_SYSTEM_LLM_PATCH=1`, no subprocess is spawned |
| FR-13 | With one critic raising, `CriticEngine` returns a report containing the other critics' diagnostics and a failure entry |
| FR-14 | Patching an artifact ending in `\n` returns an artifact ending in `\n` |
| FR-15 | Any MCP tool result is ≤ 16 KB by default (≤ 48 KB expanded) and parses as JSON when JSON was produced |
| FR-16 | Token usage recorded for a session is returned by `get_token_accounting` |
| FR-17 | `agent_scan` on a repo with `pyproject.toml` reports Python and pytest |
| FR-18 | Creating a plan produces a scan record before the planner call |
| FR-19 | `tools/list` returns exactly the 15 documented tools |
| FR-20 | `flow_plan_create` with `brief` and `models` stores both in `plan.json` |
| FR-21 | `agent-system install` writes a config that registers `agent-system mcp` |
| FR-22 | Plan created → `awaiting_approval`; approve → `approved`; reject from `awaiting_approval` → `rejected`; As-Is retry allowed only from `failed`/`partial` (To-Be: resume/retry only from `paused`, see FR-41) |
| FR-23 | Editing `plan.json` after approval makes the run fail |
| FR-24 | Every To-Be transition in STATE_MACHINES.md §2 is accepted and every other transition is refused; no plan ever has status `failed`, `partial` or `blocked` |
| FR-25 | When `state.json` and the log disagree, `flow-task status` reports `state.json` |
| FR-26 | A SHIP NO-GO leaves the plan `paused` with reason `ship_no_go` |
| FR-27 | Cancel during a run: no agent process remains, worktrees and branches exist, PR is draft |
| FR-28 | Session for a plan exists while non-terminal and is closed at terminal state |
| FR-29 | Approval, push, PR, cancel and budget stop each append one journal line with actor, timestamp and SHA |
| FR-30 | End-to-end `task:[...]` produces a plan shown to the owner before any step runs |
| FR-31 | Two independent steps produce two `flowstep/<pid>/<sid>` branches merged into `flow/<pid>` |
| FR-32 | With 5 ready independent steps, never more than 3 run at once (test with `FLOW_PARALLEL=3`, not 1) |
| FR-33 | A step failing identically 3 times is marked stuck |
| FR-34 | A stuck step leaves the plan `paused` (reason `stuck`), produces an owner question and no automatic re-plan |
| FR-35 | No code path merges into `main`; the run ends with one PR from `flow/<pid>` |
| FR-36 | A step's first failure followed by a pass records a recipe |
| FR-37 | With Redis stopped, a plan runs to completion |
| FR-38 | The orchestrator's first message after taking a task is the model question |
| FR-39 | Resuming a plan uses the models in `plan.json` |
| FR-40 | Configuring a local/Ollama backend is refused; `api` on a file-editing step is refused |
| FR-41 | Inject each failure (agent error, stuck x3, second merge conflict, budget exhausted, NO-GO, unfinished steps, edited `plan.json`, runner exception, resumes over the limit, integration failure with every step done): the plan ends `paused` with the matching `reason`, never `failed`; owner resume returns it to `running` |
| FR-42 | Cancel from each of `awaiting_approval`, `approved`, `running`, `paused` reaches `cancelled`; cancel from `done`, `rejected`, `cancelled` is refused |
| FR-43 | In a full run, every push and PR in the audit journal has a sub-agent or runner actor, never the orchestrator |
| BR-01 | Documented as policy; test: `flow_plan_approve` without `confirmed=true` is refused |
| BR-02 | Two ready steps sharing a file in the same batch: only one starts |
| BR-03 | Defaults read from env match the documented values |
| BR-04 | Exhausting the plan budget leaves the plan `paused` with reason `budget_exhausted` |
| BR-05 | Same as FR-13 |
| BR-06 | Mutation run reports per-module scores against the targets |
| BR-07 | Grep of logs and DB after a run finds no value of any secret env var |
| BR-08 | With `AGENT_SYSTEM_CLAUDE` set, the patcher uses that path |
| BR-09 | `agent_system.__version__` equals the `pyproject.toml` version |
| BR-10 | Opening an old DB applies pending migrations and sets `user_version` |

## 9. Known defects

| ID | Defect | Evidence | Requirement |
|---|---|---|---|
| KD-01 | Reflector `_apply_fixes` drops the trailing newline (`splitlines`/`join`) | `agent_system/reflection/reflector.py:322,378`; tracked as strict xfail only on branch `test/gate2-work` (`tests/test_gate2_reflection_killers.py:296`, not on `main`) | FR-14 |
| KD-02 | A throwing critic propagates out of `CriticEngine` (no try/except around `critic.validate`); the test is skipped | `agent_system/reflection/critic.py:127-128`; `tests/test_round17_integration.py:209` | FR-13 |
| KD-03 | Steps sharing files can start in the same batch | `FLOW_SKILL/flow_engine/plan/execute.py:300-304`; plan 20261209-101230-139f | BR-02 |
| KD-04 | Default parallel path is tested (fixture removes the knobs, so defaults 3/4 apply; `test_plan.py:82-95` asserts concurrent steps), but no test covers concurrent steps that declare overlapping `files`, so R-09 is unguarded | `FLOW_SKILL/tests/conftest.py:92-99`; `FLOW_SKILL/tests/test_plan.py:82-95` | FR-32 |
| KD-05 | Run 139f final status inconsistent: `state.json` done, `logs/flow_engine.log` partial, SHIP NO-GO | FLOW_SKILL `plans/20261209-101230-139f/` | FR-25, FR-26 |
| KD-06 | MCP `flow_plan_create` has no `brief` argument, so the interview result cannot reach FLOW over MCP (R-11) | `agent_system/mcp/tools.py:214-225` | FR-20 |

## 10. Use-case flow (To-Be)

This diagram shows the target flow decided in discovery (A-2.2 to A-6.7). It is not the current behaviour; see STATE_MACHINES.md for As-Is.

```mermaid
flowchart TD
    A([Owner sends task:...]) --> B[Orchestrator asks model per role]
    B --> C[Orchestrator recalls memory + agent_scan]
    C --> D[Interview gives brief]
    D --> E[flow_plan_create brief, models]
    E --> F{Owner approves?}
    F -- no --> R([rejected])
    F -- yes --> G[flow_plan_approve confirmed=true]
    G --> H[Python runner: DAG, at most 3 concurrent sub-agents]
    H --> I{Step outcome}
    I -- step failed / stuck / rescue failed / budget exhausted / runner error --> P([paused, reason])
    I -- some steps not done --> P
    G -. plan.json changed after approval .-> P
    P -- owner asked --> Q[Owner resumes or retries]
    Q --> H
    P -. owner cancels .-> X
    I -- all steps done --> J[Merge into flow/pid, SHIP review]
    J -- NO-GO or integration failed --> P
    J -- GO --> L[PR from flow/pid to main]
    L --> M([Owner merges])
    H -. owner cancels .-> X([cancelled])
```

## Appendix A. Traceability matrix

| Req | Code evidence | Owner answer | Ledger |
|---|---|---|---|
| FR-01 | `agent_system/memory/semantic.py:33,127,245,273` | — | R-03 |
| FR-02 | `agent_system/memory/embedder.py:25-32` | — | R-02 |
| FR-03 | `agent_system/memory/episodic.py:88,111` | — | R-03 |
| FR-04 | `agent_system/memory/episodic.py:36,61` | — | R-03 |
| FR-05 | — | A-3.6 | A-3.6 |
| FR-06 | — | A-3.6, A-1.2 | R-05 |
| FR-07 | — | A-5.1 | A-5.1 |
| FR-08 | `agent_system/reasoning/astar.py:38`; `agent_system/reasoning/mcts.py:60` | — | R-01 |
| FR-09 | `agent_system/reasoning/__init__.py` | A-1.4 | A-1.4 |
| FR-10 | `agent_system/reflection/critic.py:102,127-135` | — | R-01 |
| FR-11 | `agent_system/reflection/reflector.py:177,219` | — | R-01 |
| FR-12 | `agent_system/reflection/llm_patcher.py:49-50` | — | — |
| FR-13 | `agent_system/reflection/critic.py:127-128` | A-4.1 | A-4.1 |
| FR-14 | `agent_system/reflection/reflector.py:322,378` | A-4.2 | A-4.2 |
| FR-15 | `agent_system/core/truncator.py:14-27` | — | — |
| FR-16 | `agent_system/core/session.py:111,230` | — | R-03 |
| FR-17 | `agent_system/sdk/scanner.py:82`; `agent_system/mcp/tools.py:264,706` | A-3.0 | A-3.0 |
| FR-18 | — | A-5.7 | R-07 |
| FR-19 | `agent_system/mcp/tools.py:41-277`; `agent_system/cli/main.py:560-703` | — | R-01 |
| FR-20 | `agent_system/mcp/tools.py:214-225` | A-5.3, A-3.5 | R-11 |
| FR-21 | `agent_system/cli/main.py:512` | — | — |
| FR-22 | `FLOW_SKILL/flow_engine/plan/lifecycle.py:252,371,397,414` | A-1.5 | — |
| FR-23 | `FLOW_SKILL/flow_engine/plan/execute.py:252` | — | — |
| FR-24 | `FLOW_SKILL/flow_engine/plan/lifecycle.py:304,421` | A-3.1, A-7.2, A-7.4, A-7.5 | A-3.1b, A-3.2b superseded |
| FR-25 | — | A-3.2b | KD-05 |
| FR-26 | — | A-3.2, A-7.5 | KD-05 |
| FR-27 | — | A-4.5 | — |
| FR-28 | none (To-Be) | A-3.7 | — |
| FR-29 | — | A-6.3 | — |
| FR-30 | `FLOW_SKILL/flow_engine/plan/lifecycle.py:325` | A-2.2 | — |
| FR-31 | `FLOW_SKILL/flow_engine/plan/execute.py:106,235,298` | — | — |
| FR-32 | `FLOW_SKILL/flow_engine/plan/execute.py:295`; `FLOW_SKILL/flow_engine/agents.py:119`; `FLOW_SKILL/flow_engine/plan/lifecycle.py:171` | A-2.3 | R-08 |
| FR-33 | `FLOW_SKILL/flow_engine/plan/execute.py:130,172-174` | — | — |
| FR-34 | — | A-3.3, A-4.6, A-7.2 | — |
| FR-35 | — | A-2.4, A-2.5, A-3.4 | — |
| FR-36 | `FLOW_SKILL/flow_engine/plan/execute.py:122,182-183` | — | R-07 |
| FR-37 | — | A-5.4 | — |
| FR-38 | none (To-Be); today `flow_plan_create` takes only the caller's own `model` (`agent_system/mcp/tools.py:214-225`) | A-2.6, A-3.5 | — |
| FR-39 | — | A-3.5 | — |
| FR-40 | `FLOW_SKILL/flow_engine/agents.py:464` | A-5.5, A-2.6 | — |
| FR-41 | none (To-Be); As-Is auto-fail at `FLOW_SKILL/flow_engine/plan/execute.py:252,281-286,338-349,449-454` | A-7.2, A-7.5 | — |
| FR-42 | none (To-Be) | A-7.3, A-7.4 | — |
| FR-43 | none (To-Be) | A-7.1 | — |
| BR-01 | `agent_system/mcp/tools.py:698` | A-2.4 | — |
| BR-02 | `FLOW_SKILL/flow_engine/plan/execute.py:300-304` | A-4.3 | R-09 |
| BR-03 | `FLOW_SKILL/flow_engine/plan/execute.py:130,140,371-372` | A-4.4 | — |
| BR-04 | `FLOW_SKILL/flow_engine/plan/execute.py:307-310` | A-4.4 | — |
| BR-05 | `agent_system/reflection/critic.py:127-128` | A-4.1 | — |
| BR-06 | — | A-4.7 | — |
| BR-07 | — | A-6.2 | — |
| BR-08 | `agent_system/reflection/llm_patcher.py:20` | A-6.2 | — |
| BR-09 | `pyproject.toml:3` | A-6.6 | — |
| BR-10 | `agent_system/storage/sqlite_store.py:166-174` | A-5.2 | — |
