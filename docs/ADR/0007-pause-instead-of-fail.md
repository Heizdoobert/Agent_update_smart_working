# ADR 0007 — Pause instead of fail; cancel is the only unsuccessful end

- Status: Accepted, 2026-12-15
- Source: A-7.1, A-7.2, A-7.3, A-7.4, A-7.5 (owner decisions on Evaluator defects D4, D5, D15)

## Context

FLOW today ends a plan unsuccessfully in several automatic ways: `failed` when `plan.json` changed after approval or nothing was done, `partial` when only some steps finished, and `done` even when SHIP says NO-GO (`FLOW_SKILL/flow_engine/plan/execute.py:252`, `:347`; `FLOW_SKILL/flow_engine/plan/ship.py:174`). Discovery first added `blocked` for NO-GO (A-3.2b) and kept `partial` retryable (A-3.1b), which left three overlapping "not finished" states and an inconsistent retry rule from `failed` (Evaluator D5). It was also unclear whether the orchestrator itself may commit, push or open PRs (Evaluator D4).

## Decision

- A plan never moves to a failure state automatically. Step error, stuck step, merge-conflict rescue failure, budget exhaustion, SHIP NO-GO, unfinished steps, a plan changed after approval, runner errors (setup exception, loop exception, too many resumes) and an integration failure after every step is done all move it to `paused` with a `reason` (`step_failed`, `stuck`, `merge_conflict`, `budget_exhausted`, `ship_no_go`, `partial_steps`, `plan_changed`, `runner_error`, `integration_failed`, `owner_pause`). The owner resumes or retries a paused plan.
- The `failed`, `partial` and `blocked` plan states are removed. To-Be plan states: `awaiting_approval`, `approved`, `running`, `paused`, `done`, `rejected`, `cancelled`. Terminal: `done`, `rejected`, `cancelled`.
- The owner can cancel from any non-terminal state; `cancelled` is the only unsuccessful terminal state.
- The orchestrator never commits, pushes or opens PRs. Only sub-agents (and the runner on their behalf) do, after owner approval.
- Step-level `failed` stays as a step status; it pauses the plan instead of failing it.

## Consequences

- Every error path in the runner must write `paused` + `reason` to `state.json` instead of `failed`/`partial` (gap G-19 in [ARCHITECTURE.md](../ARCHITECTURE.md)).
- `flow-task retry` and the new resume command accept only `paused` plans; cancel is accepted from every non-terminal state ([API_SPEC.md](../API_SPEC.md) API-04, API-05).
- Plans can stay `paused` indefinitely; the owner must cancel abandoned plans. `paused` plans are not cleanable.
- ADR 0002's "NO-GO sets `blocked`" is superseded by `paused` with reason `ship_no_go`.
- A-7.1 is policy only; nothing technically stops the orchestrator from pushing (gap G-20).
