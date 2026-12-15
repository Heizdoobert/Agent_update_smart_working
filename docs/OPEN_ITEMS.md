# Open Items Index

Status: Draft for HARD GATE 2. Branch `docs/srs-architecture` (base `origin/main` 806268c).

One flat table covering every `[VERIFY]` and `[ASSUMPTION]` marker in the docs set; related markers share one row. Rows follow the Evaluator's round-2 list (G1–G25), plus the interpretation calls made while applying owner decisions A-7.1 to A-7.5 (G26–G29). Line numbers are current as of this file's creation.

- **Owner**: needs a decision from the owner.
- **Implementer**: engineering or documentation follow-up; no owner decision needed unless the implementer finds a conflict.

| ID | Item | Decides | Locations | Status |
|---|---|---|---|---|
| G1 | FLOW_SKILL citations come from `feature/orchestrator-route` @ b582a35; FLOW_SKILL `main` (faa9fc3) lacks the `plan/` package. Re-verify line numbers once that branch merges. | Implementer | ARCHITECTURE.md:3, API_SPEC.md:3, DATABASE_DESIGN.md:9, STATE_MACHINES.md:9, SRS.md:10, REQUIREMENTS_LEDGER.md:7 | Open |
| G2 | Approval identity mechanism not decided; today `confirmed=true` is a boolean any caller can pass. | Owner | API_SPEC.md:224, ARCHITECTURE.md:181, ADR/0001-hybrid-orchestrator.md:23, RBAC_MATRIX.md:71 (gap 1) | Open |
| G3 | Whether GitHub branch protection is enabled on `main`. | Owner | RBAC_MATRIX.md:34, RBAC_MATRIX.md:72 | Open |
| G4 | `hermes` is allowed (A-5.5) but is not in FLOW `BACKENDS`; how runs labelled `hermes:...` were routed is unknown. | Implementer | SRS.md:130, ARCHITECTURE.md:57, ADR/0006-remove-local-backend.md:20 | Open |
| G5 | Sub-agents assumed not to spawn further agents; nothing blocks a backend CLI from doing so. | Implementer | ADR/0001-hybrid-orchestrator.md:24 | Open |
| G6 | Names of new commands/MCP tools: `flow_plan_cancel`, `flow_plan_pause`, `flow_plan_resume`. | Implementer | API_SPEC.md:222 | Open |
| G7 | FLOW calls `agent_scan` through the CLI (`agent-system scan --json`) rather than MCP. | Implementer | API_SPEC.md:221 | Open |
| G8 | Whether gates (`gate.py`) and SHIP persona calls take a global agent slot (acceptance commands do). | Implementer | ARCHITECTURE.md:267 | Open |
| G9 | Reflector trailing-newline xfail on `main`. | — | ARCHITECTURE.md (Failure handling table, "Reflector edit" row) | Closed: on `main` there is no xfail test; it exists only on `test/gate2-work` (SRS.md KD-01). Marker replaced by a plain note. |
| G10 | No benchmark for the A-6.4 performance targets (MCP ≤ 1 s, search ≤ 200 ms over 10k items). | Implementer | ARCHITECTURE.md:305, SRS.md:168 | Open |
| G11 | Whether CI should install the `embed` extra so the fastembed path is exercised. | Owner | ARCHITECTURE.md:359 | Open |
| G12 | Dedupe check and insert run in separate transactions (race). Accept, or wrap both in `BEGIN IMMEDIATE`. | Owner (accept) / Implementer (fix) | DATABASE_DESIGN.md:216 | Open |
| G13 | `agent_init_auto` writes docs to `<root>/.agent/memory.db`, but search reads the global DB. A-5.1 settles authority, not the write path; pick the route in an ADR. | Implementer + ADR | DATABASE_DESIGN.md:174, DATABASE_DESIGN.md:227 (DB-2) | Open |
| G14 | Selector and candidate list for deleting other-project memories (DB-4). Owner confirms the list before anything is deleted. | Owner | DATABASE_DESIGN.md:229 | Open |
| G15 | Legacy `state.json` values: existing `failed`/`partial` read as `paused` (reason `step_failed`/`partial_steps`). | Owner | DATABASE_DESIGN.md:233 (DB-8) | Open |
| G16 | File layout for single tasks without Redis (`FLOW_HOME/tasks/<tid>.json`, queue in `incoming_tasks/`). | Implementer | DATABASE_DESIGN.md:234 (DB-9), ADR/0003-redis-optional.md:16 | Open |
| G17 | Baseline numbering for the first `user_version` migration. | Implementer | ADR/0004-sqlite-schema-versioning.md:18 | Open |
| G18 | `paused` plans excluded from `CLEANABLE`. | — | STATE_MACHINES.md §2.2 final-state notes | Closed: resolved by ADR 0007 (Consequences); marker removed. |
| G19 | A closed session is flagged, not deleted; whether a write after close is rejected or ignored. | Owner (rule) / Implementer (behaviour) | STATE_MACHINES.md:289, STATE_MACHINES.md:290 | Open |
| G20 | Whether `success_count` on recipes should count only actual fixes. | Owner | STATE_MACHINES.md:342 | Open |
| G21 | Recipes follow the same no-TTL rule as memories (A-3.6). | Owner | STATE_MACHINES.md:344 | Open |
| G22 | No new step status strings: `stuck` and `conflict` stay flags on a `failed` step. | Implementer | STATE_MACHINES.md:215 | Open |
| G23 | The SQLite DB is on a local disk on Windows and Linux (WAL needs it). | Implementer | DATABASE_DESIGN.md:218 | Open |
| G24 | "Local backend" (A-2.6) means Ollama reached through opencode or the `api` backend. | Owner | ADR/0006-remove-local-backend.md:21 | Open |
| G25 | Drop the redundant `idx_traces_task` index. | Implementer | DATABASE_DESIGN.md DB-11 (no marker) | Open |
| G26 | A `plan.json` changed after approval moves the plan to `paused` (reason `plan_changed`) rather than an automatic reject; literal reading of A-7.2. | Owner | STATE_MACHINES.md:108, SRS.md:155 (EC-05) | Open |
| G27 | Runner errors (setup exception, loop exception, resumes over `FLOW_MAX_RESUMES`) pause with reason `runner_error`, and an integration failure after every step is done pauses with reason `integration_failed`; both reason names were chosen by the implementer under A-7.2. | Implementer | STATE_MACHINES.md §2.2, REQUIREMENTS_LEDGER.md A-7.5 note | Open |
| G28 | After a cancel, killed steps keep step status `failed` with `error="cancelled"`; A-7.4 removes only the plan-level `failed`. | Owner | STATE_MACHINES.md:190 | Open |
| G29 | Single flow tasks (`flow_task_submit`) keep their `failed` state; A-7.x is read as applying to plans only. | Owner | STATE_MACHINES.md §4 | Open |
| G30 | `MIGRATION-LOG.md:39` carries a `VERIFY` note. The file predates this docs set and holds other-project history (Supabase / Light-Story), which is out of scope per A-1.2; it is not tracked here. | — | MIGRATION-LOG.md:39 | Out of scope |

Totals: 30 items, 27 open, 2 closed, 1 out of scope. Owner decisions: G2, G3, G11, G12, G14, G15, G19, G20, G21, G24, G26, G28, G29.
