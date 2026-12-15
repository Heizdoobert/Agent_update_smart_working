# ADR 0006 — Remove the local (Ollama) backend; the model is chosen per task

- Status: Accepted, 2026-12-15
- Source: A-2.6, A-3.5, A-5.5

## Context

Three model policies conflict: `docs/THREE-AGENT-HARNESS.md:40` requires a local model only (`custom:ollama-lan` / `qwen3.8:27b-256k`); a task plan routes to Codex; FLOW routes by parent model across claude, agy, opencode and api (`FLOW_SKILL/flow_engine/agents.py:45-47`, `:464-520`). The MCP description of `flow_task_submit` still shows a local model example (`agent_system/mcp/tools.py:194-198`).

## Decision

- The local (Ollama) backend is removed.
- The model is not fixed by policy: the LLM orchestrator's first question to the owner, after taking a task, asks which model each role uses (planner, worker, evaluator, SHIP). The answer is stored in `plan.json` (A-3.5).
- Allowed backends: claude, agy, opencode and hermes. The HTTP `api` backend is allowed only for steps that produce text without editing files (A-5.5).

## Consequences

- `docs/THREE-AGENT-HARNESS.md` rule 4 ("Local LLM only") is superseded.
- Local-model examples are removed from MCP descriptions ([API_SPEC.md](../API_SPEC.md) API-09).
- `hermes` is not an As-Is FLOW backend (`FLOW_SKILL/flow_engine/agents.py:464`); adding it is new work.
- `[ASSUMPTION: "local backend" means Ollama reached through opencode or the HTTP api backend; FLOW code has no Ollama-specific backend]`.
