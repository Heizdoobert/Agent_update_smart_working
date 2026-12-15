# ADR 0002 — `state.json` is the single source of truth for plan status

- Status: Accepted, 2026-12-15
- Source: A-3.2, A-3.2b; amended by A-7.5 (see ADR 0007)

## Context

Plan status is written in several places: `plans/<pid>/state.json` (`FLOW_SKILL/flow_engine/plan/execute.py:347`), the Redis mirror (`FLOW_SKILL/flow_engine/plan/lifecycle.py:238-245`), the engine log (`FLOW_SKILL/flow_engine/plan/execute.py:357`), `STATUS.md`, and the SHIP verdict. In run `20261209-101230-139f` these disagreed: `state.json` said `done`, the log said `partial`, and SHIP said NO-GO (KD-05 in SRS.md). A SHIP NO-GO is advisory today (`FLOW_SKILL/flow_engine/plan/ship.py:174`) and does not change plan status.

## Decision

- `state.json` is the only authoritative status. The log, `STATUS.md` and the Redis mirror are derived from it and are never read back as truth.
- A SHIP NO-GO moves the plan to `paused` with reason `ship_no_go` (A-7.5; originally `blocked` under A-3.2b, superseded, see [ADR 0007](0007-pause-instead-of-fail.md) and [STATE_MACHINES.md](../STATE_MACHINES.md)).

## Consequences

- Any writer that changes status must go through the state file (atomic write) first, then update derived views.
- `flow_plan_status` reports what `state.json` says, including `paused` with reason `ship_no_go` and the blockers ([API_SPEC.md](../API_SPEC.md) API-05).
- Recovery and `retry` read only `state.json`.
