# State Machines — agent-system + FLOW_SKILL

Status: Draft for HARD GATE 2. Branch `docs/srs-architecture` (base `origin/main` 806268c).
Related: [SRS.md](SRS.md), [RBAC_MATRIX.md](RBAC_MATRIX.md), [ARCHITECTURE.md](ARCHITECTURE.md), [API_SPEC.md](API_SPEC.md), [DATABASE_DESIGN.md](DATABASE_DESIGN.md).

This document owns every lifecycle: plan, step, single task, session, memory item and recovery recipe. Other documents refer to the state names defined here.

Conventions:
- **As-Is** = implemented today, cited as `agent_system/<path>:<line>` or `FLOW_SKILL/flow_engine/<path>:<line>`. FLOW_SKILL citations are from branch `feature/orchestrator-route` at `b582a35`; FLOW_SKILL `main` has no `plan/` package yet. [VERIFY: line numbers against FLOW_SKILL main after the merge.]
- **To-Be** = decided in discovery, cited by answer ID. Not implemented.
- Actors: **Owner** (the single human, A-1.1), **Orchestrator** (the LLM session that plans and asks, A-2.2), **Runner** (the Python process `python -m flow_engine run <pid>`), **Sub-agent** (a one-shot CLI process per step), **Listener** (`flow-task listen`).
- `state.json` is the only status source (A-3.2b). Every transition below is a write to `state.json`, mirrored afterwards to Redis `plan:<pid>` and the engine log.

---

## 1. Plan lifecycle — As-Is

### 1.1 Diagram

```mermaid
stateDiagram-v2
    [*] --> awaiting_approval : create (planner returns a valid plan)
    awaiting_approval --> approved : approve (hash frozen)
    awaiting_approval --> rejected : reject
    approved --> running : runner starts
    approved --> failed : plan.json changed / runner cannot start
    running --> done : all steps done AND integration ok
    running --> partial : some steps done
    running --> failed : no step done / runner exception
    running --> running : resume after stale heartbeat
    running --> failed : resumes over FLOW_MAX_RESUMES
    failed --> approved : retry
    partial --> approved : retry
    done --> [*]
    rejected --> [*]
```

### 1.2 Transition table

| From | To | Trigger | Guard | Actor | Side effects | Source |
|---|---|---|---|---|---|---|
| (none) | awaiting_approval | `flow-task plan` / MCP `flow_plan_create` | the planner reply validates (≤ `FLOW_MAX_STEPS`=8 steps, no cycles) within `FLOW_PLAN_ROUNDS`=4 tries; the `brief`, if given, is complete | Orchestrator → Planner agent | writes `plan.json`, `analysis.md`, `state.json` (all steps `pending`), `plan.md`; mirror | `FLOW_SKILL/flow_engine/plan/lifecycle.py:252-316` |
| (none) | (no plan) | planner fails or never validates | — | — | `PlanError`; no directory state | `lifecycle.py:285-298` |
| awaiting_approval | approved | `flow-task approve` / MCP `flow_plan_approve(confirmed=true)` | status is `awaiting_approval`; plan validates; the repo is clean unless `--allow-dirty` | Owner (via Orchestrator) | `plan_hash`, `approved`, `overlap` warning; spawns a detached runner | `lifecycle.py:371-391`; `agent_system/mcp/tools.py:695-700` |
| awaiting_approval | rejected | `flow-task reject` | status is `awaiting_approval` | Owner | mirror | `lifecycle.py:411-418` |
| approved | failed | runner start | `plan.json` hash ≠ `plan_hash` | Runner | `error`, `finished`; raises `PlanError` | `FLOW_SKILL/flow_engine/plan/execute.py:252-256` |
| approved / running | running | runner start or resume | `run.lock` acquired; status in (`approved`, `running`) | Runner | kills orphan process groups; creates `flow/<pid>` worktree; resets `queued`/`running` steps to `pending`; heartbeat every 5 s | `execute.py:257-294` |
| approved / running | failed | runner start | an exception while setting up | Runner | `error`, `finished`, mirror | `execute.py:281-286` |
| running | done | step loop ends | every step `done` AND `integration.ok` | Runner | integration, then the security, scout, review, verify, claims and ship passes; `report.md`, `STATUS.md`, log | `execute.py:336-359` |
| running | partial | step loop ends | ≥1 step `done`, not all | Runner | same as above | `execute.py:347` |
| running | failed | step loop ends or an exception | no step `done`, or an exception in the loop | Runner | report, status, log | `execute.py:347-349` |
| running / approved | (respawn) | `flow-task recover` or a listener tick | heartbeat older than `FLOW_STALE`=120 s; `run.lock` free | Listener / Owner | `resumes += 1`; kills orphans; spawns a runner | `execute.py:438-480` |
| running / approved | failed | recover | `resumes` > `FLOW_MAX_RESUMES`=10 | Listener / Owner | `error` "runner died N times" | `execute.py:449-454` |
| failed / partial | approved | `flow-task retry` | status in (`failed`, `partial`) | Owner | non-done steps → `pending` (old error kept in `previous`); `retries += 1`; `resumes = 0`; spawns a runner | `lifecycle.py:394-408` |

Final states (As-Is): `done` and `rejected`. `failed` and `partial` can be retried. `clean` treats `done`, `failed`, `partial` and `rejected` as cleanable (`lifecycle.py:421`).

### 1.3 As-Is findings

1. **The SHIP verdict is advisory.** `ship_pass` returns GO or NO-GO (`FLOW_SKILL/flow_engine/plan/ship.py:173-207`, `method.decide` in `FLOW_SKILL/flow_engine/method.py:285-310`), but the final status only checks steps and integration (`execute.py:347`). A plan can therefore be `done` with `ship.decision = NO-GO`. This explains why run `20261209-101230-139f` disagreed with itself (R-07 investigation).
2. **There is no cancel, pause or abort.** You can only `reject` before approval. A running plan cannot be stopped through the engine, short of killing the runner, and then `recover` respawns it.
3. **Budget exhaustion is not a plan state.** Steps fail with `plan budget ... exhausted` or `TOKEN_SPENT` (`execute.py:131-138`, `:308-316`), and the plan ends `partial` or `failed`.
4. **`approved` with no runner.** If `spawn` fails silently (the detached `Popen`, `lifecycle.py:325-333`), the plan stays `approved` until `recover` sees a stale heartbeat. `recover` falls back to the `approved` timestamp (`execute.py:441`).
5. **No path from `failed` or `partial` to `rejected`.** An abandoned plan stays retryable forever. To-Be resolves this: the Owner cancels it (A-7.3).
6. **Runner errors auto-fail.** A setup exception (`execute.py:281-286`), a loop exception (`execute.py:348-349`), a loop that ends with no step done (`execute.py:347`) and too many resumes (`execute.py:449-454`) all set `failed`. An integration failure after every step is done sets `partial` (`execute.py:338-347`). To-Be: `paused` with reason `runner_error`, `step_failed` or `integration_failed` (§2.2).

---

## 2. Plan lifecycle — To-Be

States (fixed names, shared with every document): `awaiting_approval`, `approved`, `running`, `paused`, `done`, `rejected`, `cancelled`.
Final states: `done`, `rejected`, `cancelled` (A-7.3, A-7.4).

A plan never moves to a failure state automatically (A-7.2). Every error, blocker or limit moves it to `paused` with a `reason`, and the Owner decides. The As-Is states `failed`, `partial` and `blocked` do not exist in the To-Be model (A-7.4, A-7.5). The only way to end a plan unsuccessfully is the Owner cancelling it (A-7.3).

`paused.reason` values (A-7.5): `step_failed`, `stuck`, `merge_conflict`, `budget_exhausted`, `ship_no_go`, `partial_steps`, `plan_changed`, `runner_error`, `integration_failed`, `owner_pause`.

### 2.1 Diagram

```mermaid
stateDiagram-v2
    [*] --> awaiting_approval : create (brief + models per role)
    awaiting_approval --> approved : Owner approves
    awaiting_approval --> rejected : Owner rejects
    awaiting_approval --> cancelled : Owner cancels
    approved --> running : runner starts
    approved --> paused : plan.json changed after approval (reason plan_changed)
    approved --> paused : runner cannot start (reason runner_error)
    approved --> cancelled : Owner cancels
    running --> paused : step failed / stuck / merge conflict / budget / SHIP NO-GO / partial steps / Owner pauses
    running --> paused : runner exception or too many resumes (reason runner_error)
    running --> paused : all steps done but integration failed (reason integration_failed)
    running --> done : all steps done, integration ok, SHIP GO or off
    running --> cancelled : Owner cancels
    paused --> running : Owner resumes or retries
    paused --> cancelled : Owner cancels
    done --> [*]
    rejected --> [*]
    cancelled --> [*]
```

### 2.2 Transition table (only rows that differ from As-Is)

| From | To | Trigger | Guard | Actor | Side effects | Decision |
|---|---|---|---|---|---|---|
| awaiting_approval | approved | MCP `flow_plan_approve(confirmed=true)` | only the Orchestrator calls it, and only after the Owner's explicit OK in chat; the engine has no identity check (gap, see RBAC_MATRIX.md) | Owner → Orchestrator | audit `approve` row; from here on, sub-agents need no further approval | A-2.4 |
| awaiting_approval / approved / running / paused | cancelled | Owner cancels | plan is not in a final state | Owner | kill the sub-agent process groups; **keep** worktrees and `flow/<pid>` and `flowstep/*` branches; leave open PRs as **draft**; audit `cancel` | A-7.3, A-4.5 |
| approved | paused | runner finds `plan.json` changed after approval (As-Is: `failed`, `execute.py:252`) | — | Runner | reason `plan_changed`; Orchestrator asks the Owner to re-approve or cancel | A-7.2 |
| running | paused | a step has used its retries or hit an agent error | — | Runner | reason `step_failed`; no new steps launched; running steps finish their current attempt; Orchestrator asks the Owner | A-7.2 |
| running | paused | a step is stuck (same failure 3 times) | — | Runner | reason `stuck`; the step keeps the `stuck` flag; audit `stuck_ask`; Orchestrator asks the Owner (never re-plans) | A-3.3, A-7.2 |
| running | paused | the merge-conflict rescue failed | the step was already re-run once on the updated tree | Runner | reason `merge_conflict`; audit `merge_conflict_ask`; Orchestrator asks the Owner | A-4.6, A-7.2 |
| running | paused | budget: `cost_usd + reserved ≥ FLOW_PLAN_MAX_USD` or the token budget is used up | — | Runner | reason `budget_exhausted`; audit `budget_stop`; Orchestrator asks the Owner | A-4.4 |
| running | paused | step loop ends with some steps not done (As-Is: `partial`) | — | Runner | reason `partial_steps` | A-7.5 |
| running | paused | step loop ends with no step done (As-Is: `failed`, `FLOW_SKILL/flow_engine/plan/execute.py:347`) | — | Runner | reason `step_failed` | A-7.2 |
| approved | paused | runner cannot start: exception during setup (As-Is: `failed`, `execute.py:281-286`) | — | Runner | reason `runner_error`; `error` kept; Orchestrator asks the Owner | A-7.2 |
| running | paused | unhandled exception in the runner loop (As-Is: `failed`, `execute.py:348-349`) | — | Runner | reason `runner_error`; `error` kept | A-7.2 |
| running | paused | step loop ends, every step `done`, `integrate()` returns `ok = false` (As-Is: `partial`, `FLOW_SKILL/flow_engine/plan/execute.py:338-347`; SHIP still runs) | — | Runner | reason `integration_failed`; integration error kept in `state.integration`; Orchestrator asks the Owner | A-7.2 |
| running / approved | paused | `recover` finds `resumes` > `FLOW_MAX_RESUMES`=10 (As-Is: `failed`, `execute.py:449-454`) | — | Listener / Owner | reason `runner_error`; error "runner died N times" | A-7.2 |
| running | paused | step loop ends, every step `done`, `ship.decision = NO-GO` (As-Is: `done` or `blocked` per A-3.2b) | — | Runner | reason `ship_no_go`; the report lists the blockers | A-3.2, A-7.5 |
| running | paused | Owner pauses | — | Owner | reason `owner_pause` | A-3.1 |
| paused | running | Owner resumes or retries (`flow-task retry`/resume) | the cause is resolved (budget raised, step fixed, skipped or set to retry, blockers addressed) | Owner | audit `resume`; non-done steps go back to `pending`; SHIP runs again at the end | A-7.2 |
| running | done | step loop ends | every step `done`, integration ok, SHIP GO (or SHIP `off`) | Runner | the sub-agent or Runner pushes `flow/<pid>` and opens **one PR `flow/<pid>` → `main`**; the Owner merges it; audit `push`, `pr_open`. The Orchestrator never pushes or opens the PR | A-3.4, A-2.5, A-7.1 |

The reason names `runner_error` and `integration_failed` were chosen by the implementer; the rule that these paths pause comes from A-7.2.

Final-state notes: `cancelled` keeps its artifacts for inspection (A-4.5). `clean` must treat `cancelled` as cleanable and must never delete a `paused` plan (resolved by ADR 0007, Consequences).

Session hook: when a plan enters a final state, its session (`session_id = <pid>`) is closed (§5, A-3.7).

---

## 3. Step lifecycle

### 3.1 As-Is

Real step `status` values: `pending`, `queued`, `running`, `done`, `failed`, `skipped`. `stuck` is a **flag** on a failed step, not a status (`FLOW_SKILL/flow_engine/plan/execute.py:171-175`). The gate, retry and merge-conflict phases happen inside `running`.

```mermaid
stateDiagram-v2
    [*] --> pending : plan created / retry
    pending --> skipped : a dependency failed or was skipped
    pending --> failed : no budget for the per-step reserve / tokens spent
    pending --> queued : deps done AND no file overlap with running steps (checked once per batch)
    queued --> running : worker thread starts do_step
    state running {
        [*] --> attempt
        attempt --> gates : agent replied ok
        gates --> attempt : gates or acceptance failed, retries left
        gates --> merging : gates and acceptance ok, commit
        merging --> attempt : merge conflict, first time (rescue: re-run on the updated tree)
    }
    running --> done : merged into flow/pid
    running --> failed : agent error / retries exhausted / stuck x3 / no changes / symlink escape / second merge conflict / budget
    running --> pending : runner died (reset on resume)
    queued --> pending : runner died (reset on resume)
    done --> [*]
    failed --> [*]
    skipped --> [*]
```

| From | To | Trigger | Guard | Side effects | Source |
|---|---|---|---|---|---|
| pending | skipped | scheduler pass | any dependency `failed` or `skipped` | `error` "a dependency failed" | `execute.py:241-242`, `:302-303` |
| pending | failed | scheduler pass | `tokens_left ≤ 0`, or the free budget is below `FLOW_STEP_USD` and nothing is running | `error` | `execute.py:307-316` |
| pending | queued | scheduler pass | all deps `done`; no file in common with `running_files`; fewer than `FLOW_PARALLEL` (=3) futures | reserves `FLOW_STEP_USD` (=0.40) | `execute.py:235-245`, `:300-320` |
| queued | running | thread starts | — | creates the `flowstep/<pid>/<sid>` worktree from `flow/<pid>` HEAD; memory recall is put in the prompt | `execute.py:104-129` |
| running (attempt) | running (attempt) | gates or acceptance failed | attempts ≤ `FLOW_RETRIES`+1 (=3); not stuck | journal `gate-failed` / `acceptance-failed`; the recipe hint is put in the prompt | `execute.py:130-180` |
| running | failed | stuck | the same failure hash 3 times in a row | `stuck=true`, journal `stuck` | `execute.py:167-175` |
| running | failed | agent error / retries exhausted / budget cap / tokens | — | `uncommitted`, `worktree` kept; a recipe is recorded if none exists | `execute.py:131-150`, `:181-189` |
| running | failed | no diff and no acceptance command | — | — | `execute.py:192-196` |
| running | failed | a changed path escapes via a symlink | — | — | `execute.py:206-210` |
| running | running (rescue) | merge conflict | not already rescued | merge aborted; step re-run once on the updated tree | `execute.py:216-228` |
| running | failed | merge conflict again | rescued | `error` "merge conflict again" | `execute.py:223-226` |
| running | done | `git merge --no-ff` ok | — | `merged`; step worktree and branch removed | `execute.py:229-232` |
| queued / running | pending | runner restart | — | `rescues += "runner died mid-step: restarted"` | `execute.py:273-277` |

As-Is findings:
1. **Overlapping steps can start together (R-09 defect).** `ready` is computed once from `running_files` (`execute.py:300-301`). The submit loop (`:304-320`) adds each launched step's files to `running_files` at `:320`, but it never re-checks the remaining `ready` steps against them. Two `pending` steps that share a file and have no deps start in the same batch. Confirmed in run `20261209-101230-139f`.
2. A step whose dependency is still `queued` or `running` simply waits. There is no deadlock check, but `validate` rejects cycles (`lifecycle.py:169-211`).
3. `failed` is final for a step within a run. Only plan-level `retry` returns it to `pending`.

### 3.2 To-Be

| Change | Rule | Decision |
|---|---|---|
| Same-file exclusion | Two steps that share any file are never `running` or `queued` at the same time, including within one batch: re-check each `ready` candidate against the updated `running_files` before submitting. | A-4.3 |
| Stuck | stuck → step `failed` with `stuck=true` → **plan `paused`** → the Orchestrator asks the Owner. No automatic re-plan. | A-3.3 |
| Merge conflict | The first conflict still triggers one rescue. If the rescue also conflicts, the plan goes to `paused` and the Orchestrator asks the Owner, instead of failing the step. | A-4.6 |
| Budget | Running out of budget before or inside a step pauses the plan instead of failing the step. The step returns to `pending` and keeps its journal. | A-4.4 |
| Cancel | `running` and `queued` steps are killed (by process group). The step status becomes `failed` with `error="cancelled"`. Worktree and branch are kept. | A-4.5 |
| Step failure | A step-level `failed` status (retries exhausted, agent error) never fails the plan. It moves the plan to `paused` (reason `step_failed`); when the Owner retries, `failed` and `skipped` steps return to `pending`. | A-7.2 |
| Authority | After the plan is approved, sub-agents commit inside their step worktree without asking. Pushing and opening the PR happen once, for `flow/<pid>` (§2.2). | A-2.4, A-2.5, A-3.4 |
| Concurrency | At most `FLOW_PARALLEL` (=3) steps run at once per plan, and at most `FLOW_MAX_AGENTS` (=4) agent slots globally. The total number of steps is still capped only by `FLOW_MAX_STEPS`. | A-2.3 |

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> skipped : dependency failed/skipped
    pending --> queued : deps done AND no shared file with queued/running steps (re-checked per candidate)
    queued --> running
    running --> done : merged
    running --> failed : retries exhausted / agent error / no changes / symlink
    running --> failed_stuck : same failure x3
    running --> conflict_wait : merge rescue failed
    running --> pending : budget exhausted (plan paused)
    failed_stuck --> pending : Owner decides retry step
    conflict_wait --> pending : Owner resolves / decides
    queued --> failed : plan cancelled
    running --> failed : plan cancelled
    failed --> pending : Owner retries (plan was paused)
    skipped --> pending : Owner retries (plan was paused)
    done --> [*]
```

`failed_stuck` and `conflict_wait` are diagram labels for "`failed` + `stuck=true`" and "`failed` + `conflict=true`" while the plan is `paused`. [ASSUMPTION: no new step status strings; the flags carry the meaning, so `state.json` readers keep working.]

Transitions for the flagged labels (To-Be):

| From | To | Trigger | Guard | Actor | Source |
|---|---|---|---|---|---|
| running | failed + `stuck=true` | same failure 3 times | — | Runner | A-3.3; As-Is detection `FLOW_SKILL/flow_engine/plan/execute.py:171-175` |
| failed + `stuck=true` | pending | Owner chooses "retry step" | plan is `paused` | Owner via Orchestrator | A-3.3 |
| running | failed + `conflict=true` | merge rescue also conflicts | one rescue already tried | Runner | A-4.6 |
| failed + `conflict=true` | pending | Owner resolves the conflict or decides to retry | plan is `paused` | Owner via Orchestrator | A-4.6 |

---

## 4. Single flow task (`flow_task_submit`) — As-Is

Stored in Redis (`FLOW_SKILL/flow_engine/engine.py:78-227`). It has no worktree; it runs in `workdir`.

```mermaid
stateDiagram-v2
    [*] --> queued : submit (task:tid SET, TTL 30d)
    queued --> running : listener picks incoming_tasks/tid.txt / exec
    running --> running : gate failed, retries left, budget left (FLOW_GATE=1)
    running --> done : agent ok (and gates ok when FLOW_GATE=1)
    running --> failed : agent error / retries or budget exhausted / exception
    queued --> unknown : task:tid expired (30 days)
    done --> [*]
    failed --> [*]
```

| From | To | Trigger | Guard | Side effects | Source |
|---|---|---|---|---|---|
| (none) | queued | MCP `flow_task_submit(confirmed=true)` → `flow-task` | `confirmed` is true | `task:<tid>` JSON; with `enqueue`, the `incoming_tasks/<tid>.txt` file | `agent_system/mcp/tools.py:677-685`; `engine.py:78-96` |
| queued | running | `_execute` | `workdir` exists | `taskstate:<tid>` `status=running` | `engine.py:146-168` |
| running | running | gate failed | `FLOW_GATE=1`, attempt ≤ `FLOW_RETRIES`, spent < `FLOW_MAX_USD` (=0.50) | prompt gets the gate output | `engine.py:175-195` |
| running | done / failed | loop exit | `ok` | result (≤4000 chars) in Redis, full text in `logs/<tid>.md`; `bridge.learn` on success; a recipe on retry | `engine.py:192-226` |
| any | failed | exception | — | `taskstate` `failed` | `engine.py:134-143` |
| — | `unknown` (read view) | `status(tid)` | neither key exists | — | `engine.py:99-105` |

`queued` is a **derived** read-view status (the `task:` key exists, `taskstate:` does not). To-Be: the same machine, but persisted as files when Redis is absent (A-5.4, DATABASE_DESIGN.md DB-9).

---

## 5. Session lifecycle

### 5.1 As-Is

```mermaid
stateDiagram-v2
    [*] --> active : create_session / get_or_create / MCP call with session_id
    active --> active : set key / record_token_usage
    active --> [*] : delete_session
```

| From | To | Trigger | Source |
|---|---|---|---|
| (none) | active | `create_session` (default ID = uuid4[:8]); `get_or_create` (CLI `session set`); first MCP call with `session_id` (`record_token_usage` upsert) | `agent_system/core/session.py:71-109`, `:111-228`; `agent_system/cli/main.py:408-412`; `agent_system/mcp/tools.py:361-375` |
| active | active | `session set`, token accounting | `agent_system/core/session.py:54-56`, `:240-256` |
| active | (deleted) | CLI `session delete` | `agent_system/core/session.py:258-263` |

There is no end state, no TTL and no link to a plan. Sessions grow forever unless deleted.

### 5.2 To-Be (A-3.7)

```mermaid
stateDiagram-v2
    [*] --> active : plan created (session_id = pid)
    active --> active : orchestrator writes active_goal, token usage
    active --> closed : plan reaches done / rejected / cancelled
    closed --> [*]
```

| From | To | Trigger | Rule |
|---|---|---|---|
| (none) | active | `flow_plan_create` returns `<pid>` | one session per plan; `session_id = <pid>` |
| active | closed | the plan enters a final state | write `closed_at` and the final plan status into `data_json`; the row is kept (no TTL, A-3.6 spirit) [ASSUMPTION: closed = flagged, not deleted] |
| closed | closed | a write after close | rejected or ignored [VERIFY] |

`paused` plans keep their session `active` (A-7.2).

---

## 6. Memory item lifecycle (`semantic_memories`)

### 6.1 As-Is

```mermaid
stateDiagram-v2
    [*] --> stored : index_document (no near-duplicate)
    stored --> reinforced : index_document, cosine at least 0.90, same issue lineage, no polarity conflict
    reinforced --> reinforced : another near-duplicate (reinforcement_count + 1)
    stored --> stored : INSERT OR REPLACE with the same item_id (count reset to 1)
    stored --> [*] : brownfield doc re-ingested or removed (_clear_document)
    reinforced --> [*] : brownfield doc re-ingested or removed
```

| From | To | Trigger | Guard | Source |
|---|---|---|---|---|
| (none) | stored | `index_document` / `memory index` / MCP `agent_memory_index` / FLOW `bridge.learn` | `_dedupe_or_none` returns None | `agent_system/memory/semantic.py:348-454` |
| stored / reinforced | reinforced | `index_document` | an embedding exists; cosine ≥ `DEDUP_THRESHOLD` (0.90); same or absent `source_issue_key`; no polarity conflict | `agent_system/memory/semantic.py:34`, `:389-401`, `:456-500` |
| stored | stored | `index_document` with an existing `item_id` and no dedupe hit | — | `INSERT OR REPLACE` resets `reinforcement_count` to 1 (`agent_system/memory/semantic.py:404-414`) |
| any (brownfield chunk) | deleted | ingestion sees a changed fingerprint or a missing file | `checkout_documents` fingerprint differs | `agent_system/sdk/ingestion.py:301-312`, `:357-365` |

Findings: there is no delete for non-brownfield memories, no TTL and no decay. Without fastembed there is no dedupe at all. Re-indexing the same `item_id` silently resets its reinforcement count.

### 6.2 To-Be (A-3.6)
- Dedupe by content hash first, checked in the same transaction as the insert, so it works without embeddings. A hit increments `reinforcement_count`. The cosine merge stays as a second level.
- No TTL and no automatic expiry.
- Explicit removal only: the one-off cleanup of other-project memories (DATABASE_DESIGN.md DB-4), and the existing brownfield re-ingest path.

---

## 7. Recovery recipe lifecycle (`recovery_recipes`)

### 7.1 As-Is

```mermaid
stateDiagram-v2
    [*] --> recorded : record_recipe (new issue_key)
    recorded --> reinforced : record_recipe (same issue_key)
    reinforced --> reinforced : record_recipe (same issue_key)
```

| From | To | Trigger | Effect | Source |
|---|---|---|---|---|
| (none) | recorded | `memory recipe-record`, MCP `agent_memory_recipe_record`, FLOW gate failure | `success_count = 1` | `agent_system/memory/episodic.py:88-109` |
| recorded / reinforced | reinforced | the same `issue_key` again | `recipe` and `tags` **overwritten**, `success_count + 1`, `last_used = now` | `agent_system/memory/episodic.py:98-105` |

FLOW records a recipe after a step only when the step passed, or when no recipe exists yet for those failed gates (`FLOW_SKILL/flow_engine/plan/execute.py:182-184`). Single tasks record one after any retry, including a run that is "still failing" (`FLOW_SKILL/flow_engine/engine.py:215-218`). That still-failing text then counts toward `success_count`. [VERIFY: whether `success_count` should count only fixes.]

There is no deletion path. To-Be: unchanged apart from the content dedupe and cleanup rules in §6.2 [ASSUMPTION: recipes fall under the same "no TTL" rule as A-3.6].

---

## 8. Cross-machine invariants

1. `state.json.status` is the plan status. `STATUS.md`, `report.*`, Redis `plan:<pid>` and `flow_engine.log` are derived and may lag (A-3.2b).
2. Only one runner per plan (`run.lock`, `execute.py:257`).
3. An approved plan runs exactly the frozen `plan.json` (hash check, `execute.py:252`). To-Be: `models` are part of that hash (DATABASE_DESIGN.md DB-5).
4. No step writes outside its own worktree (symlink escape check, `execute.py:206`). The merge into `flow/<pid>` is serialized by `mlock` (`execute.py:216`).
5. To-Be: nothing merges into `main` without the Owner (A-3.4).
