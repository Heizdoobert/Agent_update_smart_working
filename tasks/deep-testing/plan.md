# Deep testing validation implementation plan

Status: **Gate 1 independent review pending**. The user's “Implement the plan” instruction authorizes the proposed deep-testing project and persistence of this planning contract. It does not replace the independent Gate 1 review required by `docs/THREE-AGENT-HARNESS.md`. Generator test edits start only after that review. This Planner cannot approve either gate.

## Goal and scope

Validate unit, integration, end-to-end (E2E), property, fuzz and mutation behavior across the local `agent_system` product. Prove real SQLite/FTS5, filesystem, subprocess/stdio, CLI and package boundaries. Keep product source and public API unchanged. A failing test that demonstrates a product defect is reported separately for independent review before any production fix. `fastembed` and remote FLOW/LLM environments are optional capability branches; absent dependencies/services are recorded as unverified rather than passed.

The repo-local RAG store `.agent/agent_system.db` was queried read-only before planning. Its seven records concern completed static-analysis work and provide no deep-testing baseline. `.agent/memory.db` is a separate project store. RAG Last will use the explicit repo-local store after Gate 2. Existing static-analysis `tasks/plan.md` and `tasks/todo.md` are completed historical records, so this task uses `tasks/deep-testing/` and leaves them intact.

Current dirty files `MUTATION_REPORT.md` and `tests/test_scanner_mutation_killers.py` are outside the edit allowlist. Do not reset, stage, overwrite or fold them into a new mutation score. Existing mutation numbers in the dirty report are historical, not a fresh validated baseline.

## Coverage matrix at intake

Legend: **E** existing named test surface (quality/coverage unverified), **P** partial or methodological weakness identified by inspection, **G** explicit gap, **O** optional environment. An E is not a passing result. Task numbers map to `todo.md`.

| Area / production files | Unit | Integration | E2E | Property | Fuzz | Mutation | Work |
|---|---|---|---|---|---|---|---|
| Core budget/contracts/session/truncator | E | E | P | P | P | P | 2, 8, 9 |
| Storage `sqlite_store.py` | E | P | E | P | G | P | 2, 3, 9 |
| Memory semantic/episodic/scratchpad/embedder | E | E | E | G | G | P | 3, 8, 9 |
| Reasoning A*/MCTS/transition/graph/priors | E | E | E | P | P | P | 4, 8, 9 |
| MCP server/tools/stdio | E | P | E | G | P | P | 5, 8, 9 |
| SDK scanner/ingestion/registry/contracts/installer/wizard | E | E | E | G | G | P | 6, 8, 9 |
| Skills registry | E | P | E | G | G | G | 7, 9 |
| Reflection critic/reflector/adapters/LLM patcher | E | E | P/O | P | G | P | 7, 9 |
| Distillation, metrics | E | P | P | G | G | G | 7, 9 |
| CLI, doctor, FLOW | E | E | E/O | G | G | G | 10, 9 |

Existing representative files: `tests/test_property_invariants.py`, `tests/test_round19_fuzz.py`, `tests/test_fuzz_and_e2e.py`, `tests/test_integration_boundaries.py`, `tests/test_e2e_ingest_search.py`, `tests/test_mcp_e2e.py`, `tests/test_sdk_e2e.py`, `tests/test_mutation_killers.py`, `tests/test_semantic_mutation_killers.py`, `tests/test_critic_mutation_killers.py`. The matrix is updated after each checkpoint with case IDs, skips and measured outcomes.

## Architecture and order

Use exact `.venv/bin/python`, `.venv/bin/pytest` and `.venv/bin/mutmut` tools. Isolate each run with a temporary `AGENT_SYSTEM_DB_DIR`, `HYPOTHESIS_STORAGE_DIRECTORY` and `AGENT_SYSTEM_NO_EMBED=1`; use `tmp_path` for test files. The existing MCP fuzz test writes `tests/fuzz_corpus/mcp_seed.txt` at run time, so execute it only in a disposable repository copy until Task 8 fixes that behavior. Use external process deadlines for any test able to hang; a post-return elapsed-time check does not enforce a deadline. Capture command, exit code, seed/corpus, count, skip reason and runtime.

Dependency order: 1 intake → independent Gate 1 → 2–7 bounded domain slices (3 before 5/6 where needed) → checkpoint A → 8 property/fuzz hardening → checkpoint B → 9 mutation campaign → 10 CLI/E2E consolidation → independent Gate 2 → seven-part report and RAG Last. Mutation may reveal missing tests, returning only affected slices to Generator. Every task touches no more than five named test/config/report files; split any overflow before editing.

Normal three-OS CI target: 10 minutes for nonmutation tests. Property starting cap: 300 examples per property. Fuzz starting cap: five minutes per target group, with subprocess kill deadlines per case/batch. Mutation attempt cap: 30 minutes per module; exceeding a cap means **incomplete**, not pass. Measured budgets may be revised through independent review, not silently. CI remains Python 3.14 on Ubuntu/macOS/Windows with static, pytest and doctor gates. Mutation is a separate campaign and must record complete vs incomplete results.

## Checkpoints and risks

- **Gate 1:** independent Evaluator signs the file scope, matrix, oracles, real-boundary methods, deadlines, mutation score and exclusions before Generator edits. User has approved implementation of the proposed plan; a material scope/dependency expansion returns to user review.
- **Checkpoint A (after domain slices):** static gate and full isolated suite, matrix and skip inventory, no source edits or overwritten user changes.
- **Checkpoint B (after property/fuzz):** three repeat runs in fresh stores, minimal counterexample from an injected defect in a disposable copy, corpus replay and process deadline proof, p50/p95 runtime and flake triage.
- **Gate 2:** independent Evaluator reruns and audits evidence. Only a separate context can pass/fail. Failures return to Generator, at most three sprints before harness escalation.

Risks: legacy tests may have false oracle sharing; OS pipe tests can hang and Windows may skip; fuzz writes source tree; mutmut may credit CPU timeouts as kills; per-module mutation targets may be infeasible within budget; optional embedding and live FLOW may be unavailable. Mitigations and honest disposition are specified in `contract.md` and `todo.md`.

Final report sections: (1) summary/verdict, (2) module × six-layer matrix, (3) invariants/fuzz targets and shrink proof, (4) mutation score and survivor triage, (5) gaps/exclusions, (6) flakes/runtime across repeat runs and OS, (7) RAG Last indexed record and retrieval proof.
