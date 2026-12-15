# ADR 0001 — Hybrid orchestrator: LLM plans and approves, Python executes

- Status: Accepted, 2026-12-15
- Source: A-2.2, A-2.3, A-2.4 ([REQUIREMENTS_LEDGER.md](../REQUIREMENTS_LEDGER.md))

## Context

The owner wants "1 orchestrator + max 2–3 sub-agents". As-Is, FLOW_SKILL already runs approved plans with a Python runner (`FLOW_SKILL/flow_engine/plan/execute.py:248`) that spawns one-shot sub-agent processes in worktrees, at most `FLOW_PARALLEL=3` at a time per plan (`FLOW_SKILL/flow_engine/plan/execute.py:295`). The LLM-facing part (memory recall, folder scan, interview, approval) exists only as the `closed-loop-task-engine` skill and CLAUDE.md rules (R-07). Three options were considered: Python runner only, LLM session only, or both.

## Decision

Use both (option c):

- The **LLM orchestrator** (the client session) recalls memory, runs `agent_scan`, asks the owner which model each role uses, interviews, drafts the plan, and obtains the owner's approval.
- The **Python runner** executes the approved DAG, spawns sub-agents, enforces concurrency and budgets, merges, and reports.
- "2–3 sub-agents" means concurrently running sub-agents per plan; `FLOW_PARALLEL=3` stays. The total step count stays bounded by `FLOW_MAX_STEPS` (A-2.3).
- After the owner approves, sub-agents need no further approval (A-2.4).

## Consequences

- No new orchestrator process is built; the existing runner is kept.
- The MCP surface must carry everything the LLM side gathers: `brief` and per-role `models` on `flow_plan_create` (A-5.3, A-3.5). See [API_SPEC.md](../API_SPEC.md) §5.
- Approval is only as strong as the `confirmed=true` convention until an identity mechanism is chosen (`[VERIFY: mechanism not decided]`).
- [ASSUMPTION: sub-agents do not spawn further agents. They are one-shot CLI processes started by `agents.call`, but nothing in FLOW_SKILL blocks a backend CLI from starting its own sub-agents.]
