# Architecture — agent-system + FLOW_SKILL

Status: Draft for HARD GATE 2 · Date: 2026-12-15 · Baseline: agent-system `main` @ 806268c, FLOW_SKILL `feature/orchestrator-route` @ b582a35 `[VERIFY: FLOW_SKILL main is faa9fc3; line numbers below come from b582a35]`.

Every statement is labelled:

- **As-Is**: implemented today; cites code (`agent_system/...` or `FLOW_SKILL/flow_engine/...`).
- **To-Be**: decided during discovery; cites an answer ID (`A-x.y`) from [REQUIREMENTS_LEDGER.md](REQUIREMENTS_LEDGER.md). Not implemented unless stated.

Related documents: [SRS.md](SRS.md), [RBAC_MATRIX.md](RBAC_MATRIX.md), [STATE_MACHINES.md](STATE_MACHINES.md), [DATABASE_DESIGN.md](DATABASE_DESIGN.md), [API_SPEC.md](API_SPEC.md), [ADR/](ADR/).

---

## 1. Scope and purpose

agent-system is a single-user (A-1.1), repo-installed (A-1.6) cognitive toolkit for LLM coding agents. It provides planning (A*/MCTS), static critique and self-repair, a three-tier memory, and an MCP server. FLOW_SKILL (GitHub name "Close_workflow", R-06) is the task/plan execution engine that runs sub-agents in git worktrees. FLOW_SKILL is part of the product contract (A-1.5), so both are described here. Only agent-system lives in this repository.

The domain is agent-system only (A-1.2). Material about other projects (Supabase, Light-Story, Pixi) is out of scope.

## 2. System context

```mermaid
flowchart LR
    owner([Owner / single developer])
    client["LLM client session<br/>Claude Code, Cursor, Claude Desktop,<br/>Antigravity, Windsurf, Hermes, OpenCode"]
    as["agent-system<br/>CLI + stdio MCP server"]
    flow["FLOW_SKILL<br/>flow-task CLI + plan runner"]
    backends["Sub-agent backends<br/>claude · agy · opencode · api"]
    git[("git repo + worktrees<br/>GitHub")]
    sqlite[("SQLite<br/>~/.agent_system/agent_system.db")]
    redis[("Redis (optional, To-Be A-5.4)")]
    embed["fastembed model<br/>(optional)"]

    owner -- "task:[...], answers, approval" --> client
    client -- "MCP JSON-RPC over stdio" --> as
    as -- "subprocess flow-task" --> flow
    flow -- "subprocess agent-system memory ..." --> as
    flow -- "one-shot subprocess per step" --> backends
    flow -- "worktree, merge, branch" --> git
    as --> sqlite
    as -. "optional" .-> embed
    flow -. "mirror + task queue" .-> redis
```

As-Is facts behind the diagram:

| Edge | Evidence |
|---|---|
| Client → agent-system over stdio JSON-RPC 2.0, protocol `2024-11-05` | `agent_system/mcp/server.py:15`, `agent_system/mcp/server.py:52` |
| MCP client config writers (Claude Desktop, Cursor, Antigravity, Windsurf, Hermes, OpenCode) | `agent_system/sdk/installer.py:50-87` |
| agent-system → flow-task subprocess | `agent_system/flow.py:12-26` |
| flow-task → agent-system CLI (recall/learn) | `FLOW_SKILL/flow_engine/bridge_client.py:94`, `:126` (R-07) |
| Backends dict: claude, agy, opencode, api | `FLOW_SKILL/flow_engine/agents.py:464` |
| Redis mirror of plan state | `FLOW_SKILL/flow_engine/plan/lifecycle.py:238-245` |
| SQLite default path, `AGENT_SYSTEM_DB_DIR` override | `agent_system/storage/sqlite_store.py:19-25` |

`hermes` is a backend the owner allowed (A-5.5), but it is **not** in the As-Is `BACKENDS` dict (`FLOW_SKILL/flow_engine/agents.py:464`). `[VERIFY: how runs labelled "hermes:..." were routed; possibly through opencode or an env chain]`.

## 3. Containers

```mermaid
flowchart TB
    subgraph AS["agent-system (this repo, Python >= 3.14, zero runtime deps)"]
        cli["cli/main.py<br/>agent-system CLI"]
        mcp["mcp/server.py + mcp/tools.py<br/>15 MCP tools"]
        core["core/<br/>truncator, budget, session, contracts"]
        mem["memory/<br/>semantic, episodic, scratchpad, embedder"]
        rsn["reasoning/<br/>astar, mcts, transition, priors, graph"]
        refl["reflection/<br/>critic, reflector, adapters, llm_patcher"]
        sdk["sdk/<br/>scanner, ingestion, installer, registry, wizard"]
        skl["skills/registry.py"]
        dist["distillation/distiller.py"]
        store["storage/sqlite_store.py"]
        bridge["flow.py (bridge)"]
        ops["doctor.py, metrics.py"]
    end
    subgraph FS["FLOW_SKILL (separate repo)"]
        fcli["cli.py flow-task"]
        life["plan/lifecycle.py<br/>create, approve, spawn"]
        exe["plan/execute.py<br/>runner, DAG, parallel steps"]
        ship["plan/ship.py<br/>scout, review, SHIP"]
        ag["agents.py<br/>backends, slots, policy"]
        eng["engine.py<br/>single tasks, listener, log"]
        bc["bridge_client.py"]
    end
    cli --> core & mem & rsn & refl & sdk & skl & ops
    mcp --> core & mem & rsn & refl & sdk & skl & bridge
    mem --> store
    core --> store
    bridge --> fcli
    fcli --> life --> exe --> ag
    exe --> ship
    fcli --> eng
    bc --> cli
    exe --> bc
```

### 3.1 Component inventory (As-Is)

| Component | Responsibility | Status | Evidence |
|---|---|---|---|
| `core/truncator.py`, `core/budget.py` | Byte budgets for all egress; JSON-safe truncation | Existing | `agent_system/core/truncator.py:23-33` |
| `core/session.py` | Session key/value store, token accounting | Existing | `agent_system/mcp/tools.py:362-375` (caller) |
| `core/contracts.py` | Dataclass contracts (CriticReport, MemoryItem…) | Existing | imported at `agent_system/mcp/tools.py:12` |
| `cli/main.py` | `agent-system` subcommands | Existing | `agent_system/cli/main.py:557-710` |
| `mcp/server.py`, `mcp/tools.py` | JSON-RPC stdio server and tool dispatcher | Existing | `agent_system/mcp/server.py:52-122`, `agent_system/mcp/tools.py:345-375` |
| `memory/semantic.py` | Semantic memory: BM25/FTS5 + optional vectors | Existing | see [DATABASE_DESIGN.md](DATABASE_DESIGN.md) |
| `memory/episodic.py` | Traces and recovery recipes | Existing | `agent_system/memory/episodic.py:25` |
| `memory/scratchpad.py` | Per-task scratch memory | Existing | — |
| `memory/embedder.py` | fastembed wrapper; disabled by `AGENT_SYSTEM_NO_EMBED` | Existing (not exercised in CI) | `agent_system/memory/embedder.py:28` |
| `reasoning/astar.py`, `mcts.py`, `transition.py`, `priors.py` | Planners and memory priors | Existing | used at `agent_system/mcp/tools.py:467-550` |
| `reasoning/graph.py` (ThoughtGraph) | DAG of thoughts | Existing, not wired; kept (A-1.4) | no runtime caller |
| `distillation/distiller.py` | Offline prompt distillation | Existing, not wired; kept (A-1.4) | no runtime caller |
| `reflection/critic.py`, `reflector.py`, `adapters/` | Static critique and rule-based repair | Existing; two known defects (§8) | `agent_system/mcp/tools.py:552-627` |
| `reflection/llm_patcher.py` | `claude -p` repair, off unless `AGENT_SYSTEM_LLM_PATCH=1` | Existing, gated | `agent_system/reflection/llm_patcher.py:18-50` |
| `sdk/*` | Codebase scan, rules ingestion, MCP install, onboarding | Existing | `agent_system/mcp/tools.py:706-727` |
| `storage/sqlite_store.py` | Connection factory (WAL, busy timeout), schema | Existing | `agent_system/storage/sqlite_store.py:31-44`, `:102-180` |
| `flow.py` | Locate and run `flow-task` | Existing | `agent_system/flow.py:12-26` |
| `doctor.py`, `metrics.py` | Health gate, KPI telemetry | Existing | `.github/workflows/ci.yml:36-40` |

"Folder Agent" is the existing `agent_scan` MCP tool (A-3.0), handler `agent_system/mcp/tools.py:706-710`. It is not a separate component.

## 4. Orchestration model

### 4.1 Roles (To-Be, A-2.2)

The orchestrator is **hybrid**:

- **LLM orchestrator** (the client session the owner talks to): recalls memory, runs `agent_scan`, interviews the owner, asks which model each role uses, drafts the plan, shows it, and obtains approval.
- **Python runner** (`FLOW_SKILL/flow_engine/plan/execute.py:248`): executes the approved DAG, spawns sub-agents, merges results, and writes the report.

As-Is, the runner already exists and the LLM side is guided only by the `closed-loop-task-engine` skill and CLAUDE.md rules (R-07). The LLM orchestrator is not enforced by code. See [ADR 0001](ADR/0001-hybrid-orchestrator.md).

Permissions per role are in [RBAC_MATRIX.md](RBAC_MATRIX.md).

### 4.2 Sequence (a): `task:[...]` end to end

```mermaid
sequenceDiagram
    autonumber
    actor O as Owner
    participant L as LLM orchestrator
    participant A as agent-system MCP
    participant F as flow-task CLI
    participant R as Plan runner
    O->>L: task:[goal]
    L->>A: agent_memory_search / agent_context_prepare
    A-->>L: memories, recipes, skills
    L->>A: agent_scan(root)
    A-->>L: manifest (stack, test runner, rules)
    L->>O: Which model per role? (planner, worker, evaluator, SHIP)
    O-->>L: model choice
    L->>F: flow-task interview-step (brief Q&A)
    L->>A: flow_plan_create(goal, model)
    A->>F: flow-task plan goal --model m
    F-->>A: plan id + plan text (state awaiting_approval)
    A-->>L: plan
    L->>O: show plan, ask approval
    O-->>L: OK
    L->>A: flow_plan_approve(plan_id, confirmed=true)
    A->>F: flow-task approve pid --confirm
    F->>R: spawn detached runner (state approved, then running)
    loop until done, paused or cancelled
        L->>A: flow_plan_status(plan_id)
        A->>F: flow-task status pid
        F-->>L: per-step status, cost
    end
    R-->>F: report.md
    Note over R,F: To-Be (A-2.5, A-3.4, A-7.1): runner or sub-agent opens PR flow/pid to main, the orchestrator never pushes
    Note over L,O: To-Be (A-7.2): if the plan is paused, L reports the reason and asks O to resume, retry or cancel
    L->>O: report.md (work / files / reason / evidence)
```

As-Is vs To-Be in this sequence:

| Step | As-Is | To-Be |
|---|---|---|
| 5–6 model question | The `flow_task_submit` description asks the LLM to confirm a model (`agent_system/mcp/tools.py:194`). No per-role model question for plans. | Per-role model question first, stored in `plan.json` (A-2.6, A-3.5). |
| 7 interview | CLI only: `flow-task interview-step` (`FLOW_SKILL/flow_engine/cli.py:144-145`); `flow-task plan --brief` exists (`FLOW_SKILL/flow_engine/cli.py:131-133`). | MCP `flow_plan_create` gains `brief` and `models` (A-5.3). |
| 4 `agent_scan` | Called by the LLM only. | FLOW also calls `agent_scan` at plan creation (A-5.7). |
| 13 approval | `confirmed=true` boolean, no identity check (`agent_system/mcp/tools.py:697-701`). | Only the owner approves, and approves the orchestrator's plan (A-2.4). Enforcement mechanism `[VERIFY: not decided; today it is a rule, not a control]`. |
| 17 PR | Result is branch `flow/<pid>`; no PR is created (`FLOW_SKILL/flow_engine/plan/__init__.py:4-5`). | Sub-agents may commit, push, open PRs (A-2.5); one PR `flow/<pid>` → `main`; owner merges (A-3.4). |

### 4.3 Sequence (b): plan execution

```mermaid
sequenceDiagram
    autonumber
    participant R as Runner (execute.run)
    participant S as Slot pool (FLOW_MAX_AGENTS=4, global)
    participant W as Step worktree flowstep/pid/sid
    participant B as Backend (claude/agy/opencode/api)
    participant P as Plan worktree flow/pid
    participant G as GitHub
    R->>R: ThreadPoolExecutor(FLOW_PARALLEL=3)
    loop while steps remain
        R->>R: launchable = deps done and no file overlap with running steps
        par up to 3 steps per plan
            R->>W: git worktree add (branch flowstep/pid/sid)
            R->>S: acquire slot
            R->>B: one-shot prompt (claude -p ... / agy / opencode / api)
            B-->>W: edits
            R->>W: gates + acceptance command
            alt pass
                R->>P: git merge --no-ff (under merge lock)
            else fail
                R->>R: retry (FLOW_RETRIES=2), then stuck or failed, To-Be: plan paused (A-7.2)
            end
            R->>S: release slot
        end
    end
    R->>R: integrate, scout/review/SHIP personas, report.md, STATUS.md
    R-->>G: To-Be: push flow/pid, open PR to main (A-2.5, A-3.4)
```

As-Is evidence: `FLOW_PARALLEL` default 3 (`FLOW_SKILL/flow_engine/plan/execute.py:295-298`); global slots `FLOW_MAX_AGENTS` default 4 (`FLOW_SKILL/flow_engine/agents.py:117-126`); step worktree and branch (`FLOW_SKILL/flow_engine/plan/execute.py:106-112`); merge `--no-ff` into the plan worktree (`FLOW_SKILL/flow_engine/plan/execute.py:217`); plan branch `flow/<pid>` (`FLOW_SKILL/flow_engine/plan/execute.py:365`); retries (`FLOW_SKILL/flow_engine/plan/execute.py:130`); final status (`FLOW_SKILL/flow_engine/plan/execute.py:347`).

The "2–3 sub-agents" limit is the number of concurrently running sub-agents per plan, which `FLOW_PARALLEL=3` already provides (A-2.3). The total number of steps stays bounded only by `FLOW_MAX_STEPS` (default 8, `FLOW_SKILL/flow_engine/plan/lifecycle.py:171`).

### 4.4 Sequence (c): memory recall and recipe learning

```mermaid
sequenceDiagram
    autonumber
    participant F as FLOW (engine / execute)
    participant BC as bridge_client
    participant CLI as agent-system CLI
    participant SM as SemanticMemory
    participant EM as EpisodicMemory
    participant DB as SQLite
    F->>BC: recall(goal) before task, plan, each step
    BC->>CLI: agent-system memory search --query ...
    CLI->>SM: search (FTS5 or pure-Python BM25, optional vectors)
    SM->>DB: SELECT semantic_memories / semantic_fts
    DB-->>F: ranked insights (byte-bounded)
    Note over F: step runs, gates fail or pass
    F->>BC: learn(key, recipe) on gate failure or task end
    BC->>CLI: agent-system memory recipe-record --key --recipe
    CLI->>EM: record_recipe
    EM->>DB: UPSERT recovery_recipes
```

As-Is evidence: recall call sites `FLOW_SKILL/flow_engine/engine.py:173`, `FLOW_SKILL/flow_engine/plan/lifecycle.py:269`, `FLOW_SKILL/flow_engine/plan/execute.py:122`; learn `FLOW_SKILL/flow_engine/engine.py:218-220`, `FLOW_SKILL/flow_engine/plan/execute.py:183`, `FLOW_SKILL/flow_engine/bridge_client.py:126`; CLI side `agent_system/cli/main.py:648-667`. Toggles: `FLOW_RECALL` (`bridge_client.py:96`), `FLOW_LEARN` (`bridge_client.py:116`).

To-Be: memories are deduplicated by content with no TTL, and the other-project memories are removed (A-3.6). Tables are specified in [DATABASE_DESIGN.md](DATABASE_DESIGN.md).

## 5. State and source of truth

- **As-Is**: plan state is files under `FLOW_HOME/plans/<pid>/` (`plan.json`, `state.json`, `report.md`, `STATUS.md`, `journal/<sid>.jsonl`, `run.lock`). `FLOW_HOME` defaults to the FLOW_SKILL checkout (`FLOW_SKILL/flow_engine/engine.py:16`). Redis holds a best-effort mirror (`plan:<pid>` hash, 30-day TTL, `FLOW_SKILL/flow_engine/plan/lifecycle.py:238-245`, `FLOW_SKILL/flow_engine/engine.py:19`) and the single-task queue.
- **To-Be**: `state.json` is the single source of truth; logs and `STATUS.md` are derived (A-3.2b, [ADR 0002](ADR/0002-state-json-source-of-truth.md)). Redis becomes optional; without it, the file store and a local queue are used (A-5.4, [ADR 0003](ADR/0003-redis-optional.md)).
- The full plan and step state machines (To-Be states `awaiting_approval`, `approved`, `running`, `paused`, `done`, `rejected`, `cancelled`; terminal `done`, `rejected`, `cancelled`; A-7.4) are defined in [STATE_MACHINES.md](STATE_MACHINES.md). This document does not redefine them.

## 6. Concurrency, budgets and failure handling

### 6.1 Concurrency

| Mechanism | Value | Evidence / source |
|---|---|---|
| Parallel steps per plan | `FLOW_PARALLEL=3` | As-Is `FLOW_SKILL/flow_engine/plan/execute.py:295` |
| Global agent slots across plans | `FLOW_MAX_AGENTS=4`, BoundedSemaphore + flock per slot | As-Is `FLOW_SKILL/flow_engine/agents.py:111-126` |
| Max steps per plan | `FLOW_MAX_STEPS=8` | As-Is `FLOW_SKILL/flow_engine/plan/lifecycle.py:171` |
| File-overlap guard | A step waits while a running step lists the same file | As-Is `FLOW_SKILL/flow_engine/plan/execute.py:301-320`; **defect R-09**: `ready` is computed once per loop, so two ready steps that share a file can start in the same batch |
| Overlap rule | Steps sharing any file never run concurrently, also within one batch | To-Be A-4.3 |
| SQLite concurrency | WAL, `busy_timeout=5000`, connect timeout 10 s | As-Is `agent_system/storage/sqlite_store.py:33-44` |
| SHIP personas | 3 concurrent read-only calls at plan end | As-Is `FLOW_SKILL/flow_engine/plan/ship.py:174-203` |

Acceptance commands take a global slot (`FLOW_SKILL/flow_engine/plan/execute.py:55`). `[VERIFY: whether gates in gate.py and the SHIP persona calls also take a slot; FLOW_SKILL docs/AGENTIC_GAPS.md gap #11 says gates do not]`. Gap #11 is stale for acceptance: `execute.py:55` already wraps acceptance commands in `agents.slot()`; only gates and SHIP remain to verify.

### 6.2 Budgets and limits

| Limit | Default | Evidence | To-Be |
|---|---|---|---|
| Plan budget | `FLOW_PLAN_MAX_USD=3.0` | `FLOW_SKILL/flow_engine/plan/execute.py:371` | keep; exhaustion → `paused` (A-4.4) |
| Per-step reserve | `FLOW_STEP_USD=0.40` | `FLOW_SKILL/flow_engine/plan/execute.py:372` | keep (A-4.4) |
| Agent timeout | `FLOW_TIMEOUT=600` s, process-group kill | `FLOW_SKILL/flow_engine/engine.py:178` | keep (A-4.4) |
| Step retries | `FLOW_RETRIES=2` | `FLOW_SKILL/flow_engine/plan/execute.py:130` | keep (A-4.4) |
| Token budget | `FLOW_PLAN_MAX_TOKENS` (0 = off) | `FLOW_SKILL/flow_engine/cost.py:111` | — |
| MCP egress | 16 KB default, 48 KB expanded | `agent_system/core/truncator.py:26-27` | — |
| `claude -p` patcher | `--max-budget-usd 0.20`, 120 s | `agent_system/reflection/llm_patcher.py:18-41` | — |

As-Is, when the plan budget cannot cover a step reserve, the step is marked `failed` (`FLOW_SKILL/flow_engine/plan/execute.py:306-313`). To-Be, the plan moves to `paused` and waits for the owner (A-4.4).

### 6.3 Failure handling

| Failure | As-Is | To-Be |
|---|---|---|
| Step fails gates/acceptance | Retry up to `FLOW_RETRIES`; same failure 3 times → `stuck`; then step `failed` (`FLOW_SKILL/flow_engine/plan/execute.py:169-187`) | Stuck step → plan `paused` (reason `stuck`), orchestrator asks the owner; no automatic re-plan (A-3.3, A-7.2) |
| Merge conflict | One rescue re-run, then `failed` (`FLOW_SKILL/flow_engine/plan/execute.py:217-224`) | After the rescue fails, plan `paused` (reason `merge_conflict`), ask the owner (A-4.6, A-7.2) |
| Backend transient error | Retries with backoff and fallback chain; pinned models never fall back (`FLOW_SKILL/flow_engine/agents.py:530-584`) | unchanged |
| Runner crash | `flow-task recover`, resume up to `FLOW_MAX_RESUMES=10`, stale heartbeat `FLOW_STALE=120` s (`FLOW_SKILL/flow_engine/plan/execute.py:438-480`); setup exception, loop exception or resumes over the limit set `failed` (`execute.py:281-286,348-349,449-454`) | Recovery unchanged, but every one of those paths sets `paused` with reason `runner_error` instead of `failed` (A-7.2, ADR 0007) |
| A critic throws | Exception propagates out of `CriticEngine.evaluate` (`agent_system/reflection/critic.py:127`); test skipped at `tests/test_round17_integration.py:209` | Record that critic as failed, continue with the rest (A-4.1) |
| Reflector edit | `_apply_fixes` drops the trailing newline (`agent_system/reflection/reflector.py:312`; on `main` the defect has no xfail test; the strict xfail exists only on `test/gate2-work` (SRS.md KD-01)) | Must be fixed (A-4.2) |
| SHIP NO-GO | Advisory only (`FLOW_SKILL/flow_engine/plan/ship.py:174`); plan status unaffected | Plan `paused` with reason `ship_no_go` (A-3.2, A-7.5) |
| Owner cancels | No cancel command (no `cancel` branch in `FLOW_SKILL/flow_engine/cli.py:94-217`) | `cancelled` from any non-terminal state: kill running sub-agents, keep worktrees and branches, leave PRs open as drafts (A-3.1, A-4.5, A-7.3) |
| flow-task missing | Clear error string, no crash (`agent_system/flow.py:22-24`) | unchanged |

## 7. Non-functional requirements

### 7.1 Performance (To-Be, A-6.4)

- MCP calls that do not touch FLOW respond in ≤ 1 s.
- Memory search over 10 000 items in ≤ 200 ms.
- No hard limit on plan runtime; budgets and timeouts (§6.2) bound it.

`[VERIFY: no benchmark exists yet for either target]`.

### 7.2 Security

| Concern | As-Is | To-Be |
|---|---|---|
| MCP authentication | None. Trust comes from the parent process over stdio (`agent_system/mcp/server.py:124`). No HTTP listener. | Unchanged: no auth, no rate limit; load is bounded by `FLOW_MAX_AGENTS=4` and budgets (A-6.7) |
| Approval gate | Boolean `confirmed=true` on `flow_task_submit` and `flow_plan_approve` (`agent_system/mcp/tools.py:681`, `:698`); FLOW also requires `--confirm` (`FLOW_SKILL/flow_engine/cli.py:153`) | Owner-only approval of the orchestrator's plan; sub-agents fully authorised after approval (A-2.4) |
| Sub-agent sandbox | Linux bubblewrap only; read-only root, writable worktree; without bwrap only a post-step escaping-path check (`FLOW_SKILL/flow_engine/sandbox.py:1-12`, `:39-52`) | Windows: native, no sandbox, worktree-only writes, warning logged; WSL optional (A-6.1, [ADR 0005](ADR/0005-windows-without-sandbox.md)) |
| Secrets | FLOW strips secret env vars from sub-agents (`FLOW_SKILL/flow_engine/sandbox.py:5`); `llm_patcher` gives the claude child an env allowlist only (`agent_system/reflection/llm_patcher.py:72-78`, `_child_env` at `:298`): exact names plus `ANTHROPIC_*`, `CLAUDE_*`, `XDG_*`; no `NO_SANDBOX` injection; the child runs in an empty scratch cwd | Secrets only from env, never written to logs or memory; binary is `AGENT_SYSTEM_CLAUDE` or `claude` on PATH and must be absolute (`_resolve_binary`, `:287`); the hard-coded `~/.local/bin/claude.real` fallback was removed (`dd3443a`) (A-6.2) |
| Audit log | No dedicated audit log; per-step journal `plans/<pid>/journal/<sid>.jsonl` (`FLOW_SKILL/flow_engine/plan/execute.py:149-174`); engine log `logs/flow_engine.log` | Append-only JSON-lines audit of approve, push, PR, cancel and budget stop with actor, time and commit SHA (A-6.3) |

### 7.3 Portability

- Python ≥ 3.14 is required and must work (A-1.7; `pyproject.toml:5`).
- Windows and Linux are first-class; macOS is secondary (A-1.6). `flow.py` already resolves `flow-task.exe` on Windows (`agent_system/flow.py:14`); FLOW forces UTF-8 consoles for Windows (`FLOW_SKILL/flow_engine/cli.py:95-97`).

## 8. Deployment and release

### 8.1 Install (As-Is)

- Repo-only (A-1.6). No PyPI package. No Docker.
- `~/.local/bin/agent-system` is a shell launcher that sets `PYTHONPATH` to the **main checkout** (`/mnt/second_drive/Agent_system`) and `AGENT_SYSTEM_DB_DIR`, then runs `python -m agent_system.cli.main` from a Python 3.14 venv (falls back to the checkout's `.venv`). Documentation targets `main` (A-2.7).
- `~/.local/bin/flow-task` / `/usr/local/bin/flow-task` exec `FLOW_SKILL/run_task.sh`.
- MCP clients are registered by `agent-system install` (`agent_system/sdk/installer.py`).

```mermaid
flowchart LR
    dev["Owner workstation<br/>(Linux or Windows)"]
    subgraph host[" "]
        l1["~/.local/bin/agent-system<br/>launcher"]
        l2["flow-task launcher"]
        main["Agent_system main checkout"]
        fs["FLOW_SKILL checkout<br/>plans/, logs/"]
        db[("~/.agent_system/agent_system.db")]
        rd[("Redis (optional To-Be)")]
    end
    dev --> l1 --> main --> db
    dev --> l2 --> fs
    fs -.-> rd
    main -->|flow.py| l2
    fs -->|bridge_client| l1
```

### 8.2 CI

| Item | As-Is (`.github/workflows/ci.yml`) | To-Be (A-6.5) |
|---|---|---|
| Static gate | `scripts/check_static.py` on Ubuntu, py3.14 (lines 10-19) | unchanged |
| Tests | `pytest -q` on Ubuntu, Windows, `fail-fast: false` (lines 21-34) | Required: Windows + Linux. macOS is not run in CI (owner, 2026-12-30) |
| Doctor gate | `agent-system doctor --json` (lines 36-40) | unchanged |
| FLOW_SKILL tests | Not run in this repo's CI. In FLOW's own suite the fixture removes `FLOW_PARALLEL`/`FLOW_MAX_AGENTS` so defaults apply (`conftest.py:92-99`), and `test_plan.py:82-95` covers concurrent steps; overlapping-`files` steps are not tested (R-10) | Run FLOW_SKILL tests in CI on Windows + Linux; add a test for concurrent steps with overlapping `files` |
| Dependency audit | None | Add `pip-audit` |
| Mutation testing | Manual | Stays manual; per-module targets 90/85/80 (A-4.7) |
| fastembed path | `.[test]` excludes `embed`, so the embedder is not exercised | `[VERIFY: whether CI should install the embed extra]` |

### 8.3 Release (To-Be, A-6.6)

- Version lives only in `pyproject.toml` (As-Is: `version = "0.5.1"`, `pyproject.toml:3`; `__init__` fallback and `init.sh` disagree).
- Each release: CHANGELOG entry + git tag. The owner owns the CHANGELOG.

### 8.4 Trust boundary and Close_workflow

This repository holds the B1 host setup and the agent-side tooling. The plan runner and the approval CLI live in the [Close_workflow](https://github.com/Heizdoobert/Close_workflow) repo (`flow_engine/flowexec/`, `flow_engine/agentbridge/`, `deploy/b2/`). Neither repo works as the full boundary alone. Nothing here runs until a human applies the setup scripts on the host.

- **B1, from this repo** (`deploy/trust_boundary/b1/b1_setup.sh`, run as root from a root-owned `/root/stage-<40hex>` copy): creates the uids `agent` and `flowexec`, the group `bridgew` and the bridge directories under `/var/lib/agent-bridge`. It also creates one root-owned bare staging repo per name in `Agent_system` and `Close_workflow`, installs the agent and worker policy files and the nft table `inet agent_bridge` (see [CHANGELOG](../CHANGELOG.md)). The third identity is the human account, which is not a sandbox uid.
- **B2, from Close_workflow** (`deploy/b2/b2_setup.sh`, same staged-copy rule): copies the code to `/opt/flowexec/close_workflow` and `/opt/agent-bridge`, installs the `flowexec` systemd units and the `agent-bridge` CLI, adds an `agent-bridge` entry to the managed MCP file, and writes `/etc/flowexec/repos.list` (`Agent_system`, `Close_workflow`) if absent. The staged directory name carries the commit it was copied from. This repo does not install Close_workflow.
- **Submit:** a Claude session running as uid `agent` calls the MCP tool `plan_submit`, which only writes a validated, write-once plan file into `/var/lib/agent-bridge/plans`. The plan names a repo from `repos.list`.
- **Approve:** the human runs `agent-bridge approve <sha>` on a real terminal and types the first 12 hex of the sha. This writes a single-use grant. The tty check is a convenience, not a control: until H-17 closes the uid-1000 model sessions, a uid-1000 process can still write grants (residual R-B2W; probe P21 prints it).
- **Run:** `flowexec` consumes the grant, runs each step in a bubblewrap worker on a checkout of the listed repo, scans reports and commits for secrets, and pushes only to the staging repo as `agent/<plan>/<step>`. Every step is recorded in a hash-chained ledger (`agent-bridge ledger verify <plan>`).
- **Merge:** the human fetches the staging branches, reviews them and merges.
- **Observability:** `agent_system/observe/` spools Claude Code hook events and the forwarder also tails the `flow_engine.log` of FLOW_SKILL and Close_workflow, then posts to a local n8n (`deploy/observe/`, `127.0.0.1:5678`). It is optional and has its own host install.

Verified for B2 exit on 2026-12-21: two demo plans ended `DONE`, probes P1..P22 ran with 0 failures, and the B2 exit gate passed. B3 and B4 are not built.

## 9. Configuration

Each repository keeps its own configuration (A-5.6). FLOW_SKILL reads env > `.env` > `config.toml` (`FLOW_SKILL/flow_engine/engine.py:33-34`). This combined table lists the variables found in code.

### 9.1 agent-system

| Variable | Default | Purpose | Evidence |
|---|---|---|---|
| `AGENT_SYSTEM_DB_DIR` | `~/.agent_system` | SQLite directory | `agent_system/storage/sqlite_store.py:22` |
| `AGENT_SYSTEM_NO_EMBED` | unset | Disable fastembed vectors | `agent_system/memory/embedder.py:28` |
| `AGENT_SYSTEM_LLM_PATCH` | unset | `1` enables the `claude -p` patcher | `agent_system/reflection/llm_patcher.py:49-50` |
| `AGENT_SYSTEM_CLAUDE` | unset: `claude` on PATH; must be an absolute path | Claude binary for the patcher | `agent_system/reflection/llm_patcher.py:287` |
| `AGENT_SYSTEM_NO_WIZARD` | unset | Skip onboarding wizard | `agent_system/sdk/wizard.py:41` |
| `FLOW_TASK_BIN` | interpreter dir, then PATH | Path to `flow-task` | `agent_system/flow.py:13-15` |
| `HERMES_HOME` | `~/.hermes` | Hermes config location for `install` | `agent_system/sdk/installer.py:75-76` |

### 9.2 FLOW_SKILL (main ones)

| Variable | Default | Purpose | Evidence (`FLOW_SKILL/flow_engine/...`) |
|---|---|---|---|
| `FLOW_HOME` | FLOW_SKILL checkout | Root for plans/, logs/, incoming_tasks/ | `engine.py:16` |
| `FLOW_PARALLEL` | 3 | Parallel steps per plan | `plan/execute.py:295` |
| `FLOW_MAX_AGENTS` | 4 | Global agent slots | `agents.py:119` |
| `FLOW_SLOT_DIR` | `<tempdir>/flow-agent-slots` | Slot lock files | `agents.py:126` |
| `FLOW_MAX_STEPS` | 8 | Max plan steps | `plan/lifecycle.py:171` |
| `FLOW_PLAN_MAX_USD` | 3.0 | Plan budget | `plan/execute.py:371` |
| `FLOW_STEP_USD` | 0.40 | Per-step reserve | `plan/execute.py:372` |
| `FLOW_PLAN_MAX_TOKENS` | 0 (off) | Plan token budget | `cost.py:111` |
| `FLOW_RETRIES` | 2 | Step retries | `plan/execute.py:130` |
| `FLOW_TIMEOUT` | 600 | Agent timeout (s) | `engine.py:178` |
| `FLOW_ACCEPT_TIMEOUT` | 300 | Acceptance command timeout (s) | `plan/execute.py:54` |
| `FLOW_GATE_TESTS_TIMEOUT` | 1200 | Gate test timeout (s) | `gate.py:205` |
| `FLOW_MAX_RESUMES` | 10 | Runner resumes | `plan/execute.py:450` |
| `FLOW_STALE` | 120 | Heartbeat staleness (s) | `plan/execute.py:465` |
| `FLOW_SANDBOX_REQUIRED`, `FLOW_GATE_SANDBOX` | unset | Sandbox policy | `plan/execute.py:45`, `:52` |
| `FLOW_BACKENDS`, `FLOW_CODE_BACKENDS`, `FLOW_EXPLORER_BACKENDS`, `FLOW_DEFAULT_BACKEND` | policy | Backend chains per role | `agents.py:506-520` |
| `FLOW_PARENT_MODEL`, `FLOW_CODE_MODEL`, `FLOW_GENERAL_MODEL`, `FLOW_AGY_MODEL` | see `agents.py:45-47` | Model routing | `agents.py:45-62` |
| `FLOW_POLICY`, `FLOW_REQUIRE_MODEL`, `FLOW_ASK_USER` | `""`, unset, 1 | Routing policy and model prompt | `agents.py:473-506` |
| `FLOW_MODEL`, `FLOW_MAX_USD` | haiku, 0.50 | Single-task model and budget | `engine.py:149-150` |
| `FLOW_RECALL`, `FLOW_LEARN` | 1, 1 | Memory bridge toggles | `bridge_client.py:96`, `:116` |
| `FLOW_REVIEW`, `FLOW_SCOUT`, `FLOW_SHIP`, `FLOW_CLAIMS` (+ `_USD`, `_BYTES`) | 1 | End-of-plan passes and budgets | `plan/ship.py:77-189` |
| `FLOW_MAP`, `FLOW_PLAN_ROUNDS`, `FLOW_PLAN_USD` | 1, 4, 0.30 | Planner passes | `plan/lifecycle.py:272-285` |
| `FLOW_INTERVIEW_ROUNDS`, `FLOW_INTERVIEW_USD` | 8, 0.10 | Interview limits | `interview.py:111-117` |
| `FLOW_API_BASE_URL`, `FLOW_API_*`, `FLOW_PRICE_*` | — | HTTP `api` backend | `api.py:116-132`, `apiclient.py:53-87`, `apiprice.py:19` |
| `FLOW_CLAUDE`, `FLOW_AGY`, `FLOW_OPENCODE` | — | Backend binary paths | `agents.py:98`, `:386`, `:423` |
| `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD` | localhost, 6379 | Redis | `engine.py:69`, `cli.py:50` |
| `FLOW_WORKDIR`, `FLOW_EXEC` | — | Caller directory; listener exec flag | `cli.py:91`, `:217` |

To-Be, backends allowed are claude, agy, opencode and hermes; the HTTP `api` backend only for steps that produce text without editing files (A-5.5). The local (Ollama) backend is removed (A-2.6, [ADR 0006](ADR/0006-remove-local-backend.md)).

## 10. Gap register (As-Is vs To-Be)

| # | Gap | As-Is evidence | Target | Source |
|---|---|---|---|---|
| G-01 | LLM orchestrator role exists only as skill/rules text | R-07 | Hybrid orchestrator | A-2.2 |
| G-02 | Approval has no identity check | `agent_system/mcp/tools.py:697-701` | Owner-only approval | A-2.4 |
| G-03 | No per-role model question; no `models` in `plan.json` | `agent_system/mcp/tools.py:214-224` | Per-role models stored in `plan.json` | A-2.6, A-3.5 |
| G-04 | MCP `flow_plan_create` lacks `brief`, `models` | `agent_system/mcp/tools.py:214-224` | Add both | A-5.3 |
| G-05 | FLOW does not call `agent_scan` | R-07 row 5 | Call at plan creation | A-5.7 |
| G-06 | Same-file steps can start together | `FLOW_SKILL/flow_engine/plan/execute.py:301-320` (R-09) | Never concurrent | A-4.3 |
| G-07 | No `paused`, `cancelled` states; SHIP NO-GO advisory | `FLOW_SKILL/flow_engine/plan/execute.py:347` | New states per [STATE_MACHINES.md](STATE_MACHINES.md) | A-3.1, A-3.2, A-7.4 |
| G-08 | Budget exhaustion fails steps | `FLOW_SKILL/flow_engine/plan/execute.py:306-313` | `paused` | A-4.4 |
| G-09 | Stuck step / failed merge rescue fail without asking | `FLOW_SKILL/flow_engine/plan/execute.py:173-224` | Plan `paused`, ask the owner | A-3.3, A-4.6, A-7.2 |
| G-10 | No push / PR automation | `FLOW_SKILL/flow_engine/plan/__init__.py:4-5` | Push + PR `flow/<pid>` → `main` | A-2.5, A-3.4 |
| G-11 | Redis required for single tasks | `FLOW_SKILL/flow_engine/cli.py:212-214` | Optional | A-5.4 |
| G-12 | Sandbox Linux-only | `FLOW_SKILL/flow_engine/sandbox.py:1-12` | Windows native, worktree-only, warning | A-6.1 |
| G-13 | No audit log of privileged actions | §7.2 | Append-only JSON lines | A-6.3 |
| G-14 | Schema has no version | `agent_system/storage/sqlite_store.py:166-174` | `PRAGMA user_version` + forward-only migrations | A-5.2 |
| G-15 | Critic crash, reflector newline defects | §6.3 | Degrade; fix | A-4.1, A-4.2 |
| G-16 | No FLOW test for concurrent steps with overlapping `files` (default parallel path itself is tested) | R-10 | Add that test; run FLOW tests in CI | A-6.5, A-4.3 |
| G-17 | `hermes` backend not implemented | `FLOW_SKILL/flow_engine/agents.py:464` | Allowed backend | A-5.5 |
| G-18 | Version string in three places | §8.3 | Single source `pyproject.toml` | A-6.6 |
| G-19 | FLOW auto-fails plans: the runner sets `failed` or `partial` (and `failed` on a changed `plan.json`) | `FLOW_SKILL/flow_engine/plan/execute.py:252,347` | Never auto-fail; every such path moves the plan to `paused` with a `reason`; only owner cancel ends a plan unsuccessfully | A-7.2, A-7.3, A-7.4, A-7.5 |
| G-20 | Orchestrator commit/push/PR is not technically blocked | — | Orchestrator never commits, pushes or opens PRs (policy) | A-7.1 |
