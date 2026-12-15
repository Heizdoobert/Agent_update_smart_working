# ADR 0003 — Redis is optional

- Status: Accepted, 2026-12-15
- Source: A-5.4, A-1.6, A-6.1

## Context

Plan truth is already file-based (`FLOW_SKILL/flow_engine/plan/lifecycle.py:54-55`); Redis holds a best-effort mirror whose failures are only logged (`FLOW_SKILL/flow_engine/plan/lifecycle.py:238-245`). Single tasks, however, need Redis: `submit`/`enqueue` store `task:<id>` there, and the CLI exits with `Failed to reach Redis` when it is unreachable (`FLOW_SKILL/flow_engine/cli.py:212-214`). The owner needs Windows and Linux first (A-1.6), and Redis is not easy to run natively on Windows.

## Decision

Redis becomes optional. Without Redis, FLOW uses the file store for plans and a local file-based queue for single tasks. When Redis is configured, it keeps serving as mirror and queue.

## Consequences

- A local queue implementation is needed for single tasks (`[ASSUMPTION: under FLOW_HOME/incoming_tasks/, which the listener already polls — FLOW_SKILL/flow_engine/engine.py:17]`).
- `flow-task doctor` should report Redis as optional, not as a failure.
- Status queries must not depend on Redis.
