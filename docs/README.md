# docs/

Documentation for agent-system and its FLOW_SKILL integration. It describes the `main` branch (A-2.7). Each statement is marked As-Is (cites code) or To-Be (cites an owner answer in the ledger).

| Document | Purpose |
|---|---|
| [HANDOVER.md](HANDOVER.md) | Start here to go on with the work: what is finished, install, update and go back, tests, limits, open work |
| [SRS.md](SRS.md) | Scope, actors, functional requirements, business rules, edge cases, known defects, and acceptance criteria |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Components, data flow, orchestration, concurrency and budgets, NFRs, security, deployment, env vars, gap register |
| [API_SPEC.md](API_SPEC.md) | The 15 MCP tools, the `agent-system` CLI, the `flow-task` commands the bridge uses, and planned API changes |
| [DATABASE_DESIGN.md](DATABASE_DESIGN.md) | SQLite ERD and tables, the FLOW file store, optional Redis keys, and migration plan |
| [STATE_MACHINES.md](STATE_MACHINES.md) | Lifecycles of plans, steps, single tasks, sessions, memory items and recovery recipes |
| [RBAC_MATRIX.md](RBAC_MATRIX.md) | Who may do what: owner, orchestrator, runner, sub-agents, CI |
| [REQUIREMENTS_LEDGER.md](REQUIREMENTS_LEDGER.md) | Every code fact (R-xx) and owner answer (A-x.y) captured during discovery |
| [OPEN_ITEMS.md](OPEN_ITEMS.md) | Every open `[VERIFY]` and `[ASSUMPTION]`, grouped, with who decides |
| [SUPERVISOR_LINK.md](SUPERVISOR_LINK.md) | The Supervisor of agent-top and the external one, and [how to start another](SUPERVISOR_LINK.md#starting-another-supervisor) |
| [ADR/](ADR/) | Architecture decision records 0001–0007 |
| [THREE-AGENT-HARNESS.md](THREE-AGENT-HARNESS.md) | Planner/Generator/Evaluator process model (pre-existing) |
| [MIGRATION-LOG.md](MIGRATION-LOG.md) | Pre-existing cross-repo migration history; out of scope for agent-system (A-1.2) |
