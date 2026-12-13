# Deep testing task list

Status: user approved implementation of the proposed plan; independent **HARD GATE 1 review pending**. This checklist is the task target for this project. Each Generator task is one focused, reviewable slice touching at most five listed test files. Existing unrelated `tasks/plan.md` and `tasks/todo.md` remain untouched. No checkbox below means the Generator has begun.

## Task 1 — Establish baseline and reviewed contract

**Description:** Planner retrieves repo-local RAG read-only, inventories exact source/test surfaces, freezes dirty-file hashes, runs bounded isolated baseline, and presents the matrix, oracles, fuzz deadlines, mutation denominator and edit allowlist.

**Acceptance criteria:** Baseline distinguishes current measured results from historical mutation data; all six layers and production modules are assigned; source-writing fuzz is run only in a disposable copy; external concurrent edits are preserved.

**Verification:** Read `baseline.md`, `plan.md`, `contract.md`; `git status --short`; `.venv/bin/python -m pytest --collect-only -q`; compare recorded hashes and commands.

**Dependencies:** None. **Files:** `tasks/deep-testing/{plan,todo,contract,baseline}.md`. **Scope:** Medium (4 files).

## HARD GATE 1 — Independent Evaluator review

- [ ] Evaluator records PASS/FAIL and exact approved allowlist, commands, limits and any amendments in `tasks/deep-testing/evaluation.md`.
- [ ] If amended, Planner updates contract and obtains independent rereview before Generator changes.
- [ ] User's “Implement the plan” approval is linked; any material new dependency or product scope is returned to user.

## Task 2 — Core and storage unit contracts

**Description:** Make byte, budget, session and transactional contracts assert observable boundaries, including 0/1/exact byte caps and retry policy.

**Acceptance criteria:** A wrong boundary, lost update or non-lock retry causes a focused failure; no production mirror or source edit; case IDs update the matrix.

**Verification:** `.venv/bin/python -m pytest tests/test_contracts.py tests/test_mutation_killers.py tests/test_telemetry_session.py tests/test_storage.py -q`.

**Dependencies:** Gate 1. **Files:** the four tests in the command. **Scope:** Medium.

## Task 3 — Real SQLite and memory boundary

**Description:** Exercise real file-backed SQLite, FTS5 where available, cross-connection lock contention, reopen persistence and semantic upsert/search.

**Acceptance criteria:** Actual lock owner/waiter connections prove retry behavior; FTS5 capability skip is explicit; BM25-only path works with `AGENT_SYSTEM_NO_EMBED=1`; no injected lock exception is sole proof.

**Verification:** `.venv/bin/python -m pytest tests/test_integration_boundaries.py tests/test_memory_upgrade.py tests/test_e2e_ingest_search.py tests/test_semantic_mutation_killers.py -q` with temporary store and external 120-second command timeout.

**Dependencies:** Task 2. **Files:** the four tests in the command. **Scope:** Medium.

## Task 4 — Reasoning and independent oracle

**Description:** Validate A*/MCTS, transitions, graph, and priors on finite states using a test-owned reference transition function and exhaustive shortest-path search.

**Acceptance criteria:** Reference oracle does not call production `get_available_actions`, `step` or `is_applicable`; generated plans are legal and optimal where promised; unreachable goals and fixed-seed behavior are checked.

**Verification:** `.venv/bin/python -m pytest tests/test_planners.py tests/test_thought_graph.py tests/test_property_invariants.py -q`; injected transition defect in disposable copy yields a shrunken counterexample.

**Dependencies:** Task 2. **Files:** the three tests in the command. **Scope:** Medium.

## Task 5 — MCP wire and tool boundaries

**Description:** Verify JSON-RPC validation and stdio framing with real bounded subprocesses on supported OSes, including EOF, error IDs and malformed requests.

**Acceptance criteria:** Every read has a 5-second external process deadline and cleanup; test never blocks on `readline` indefinitely; Windows gets a supported subprocess path or an explicit unresolved coverage gap; tool responses honor byte caps.

**Verification:** `.venv/bin/python -m pytest tests/test_mcp_server.py tests/test_mcp_tools.py tests/test_mcp_e2e.py tests/test_mcp_open_pipe.py -q` with 120-second command timeout.

**Dependencies:** Tasks 2–3. **Files:** the four tests in the command. **Scope:** Medium.

## Task 6 — SDK and skills local journeys

**Description:** Prove scanner → manifest → ingestion/search and installer/registry behavior in temporary projects, including symlinks, invalid encodings, ignored paths and reruns.

**Acceptance criteria:** Durable effects and deterministic manifests asserted; paths bounded to temporary roots; existing dirty `tests/test_scanner_mutation_killers.py` untouched.

**Verification:** `.venv/bin/python -m pytest tests/test_sdk_scanner.py tests/test_sdk_ingestion.py tests/test_sdk_e2e.py tests/test_skills.py -q`.

**Dependencies:** Task 3. **Files:** the four tests in the command. **Scope:** Medium.

## Task 7 — Reflection, distillation and metrics

**Description:** Cover critic score/verdict thresholds, reflector provenance, adapter error behavior, distiller output and metrics counters with exact observable assertions.

**Acceptance criteria:** Threshold flips and omitted output fields fail focused tests; optional live LLM patcher is marked unverified unless a real configured service is available; no production edit.

**Verification:** `.venv/bin/python -m pytest tests/test_critic.py tests/test_reflection.py tests/test_distiller.py tests/test_metrics.py -q`.

**Dependencies:** Task 2. **Files:** the four tests in the command. **Scope:** Medium.

## Checkpoint A — Domain slices

- [ ] Update matrix with test node IDs, passes, skips and unresolved gaps; no E treated as pass without execution.
- [ ] In a fresh temporary store run `.venv/bin/python scripts/check_static.py` and `.venv/bin/python -m pytest -q -p no:cacheprovider`, executing the source-writing fuzz test only from a disposable copy until Task 8 fixes it.
- [ ] Record `git diff --check`, status, exact command, exit code and duration; distinguish frozen external baseline lint failure from task-introduced failure.

## Task 8 — Property shrinking and bounded fuzz

**Description:** Remove source-tree corpus writes during ordinary runs, add replay-first corpus testing and killable fuzz workers for MCP, truncator, scanner/manifest and tiny planning graphs.

**Acceptance criteria:** At least 100 cases per named target plus all committed seeds replay; one case is killed after 2 seconds for in-process parsers, 5 seconds for filesystem/stdio cases, and group deadline is 300 seconds. Zero completed cases is incomplete. Record seed and minimized reproducer on failure; demonstrate shrinking through a disposable injected defect. No post-return timing check substitutes for kill deadline.

**Verification:** `.venv/bin/python -m pytest tests/test_property_invariants.py tests/test_round19_fuzz.py tests/test_fuzz_and_e2e.py tests/test_deep_fuzz.py -q` with an external 330-second group timeout; dedicated `-k corpus` replay command in `tests/test_deep_fuzz.py`; run three times in fresh stores.

**Dependencies:** Tasks 4–6. **Files:** the four tests in the command plus `tests/fuzz_corpus/` seed data (maximum five). **Scope:** Medium; split if more files required.

## Checkpoint B — Repeatability

- [ ] Three complete nonmutation runs in fresh stores; report pass/fail/skip counts, seed/corpus, p50/p95 runtime and any variance.
- [ ] Show process-timeout negative probe and shrunk injected-defect counterexample, with both modifications confined to disposable copies.
- [ ] CI target is 10 minutes per Python 3.14 OS leg; overrun is an explicit gap.

## Task 9 — Mutation campaign and survivor triage

**Description:** Run fresh mutmut results by production module, with verified mutant/source mapping and bounded module attempts. The historic dirty `MUTATION_REPORT.md` is not reused as a fresh score.

**Acceptance criteria:** Every named production `.py` file is assigned a target or explicit reviewed exclusion. Raw killed/survived/timeout/crash/untested counts are reported; scores use completed valid mutants only; each survivor is triaged or left explicitly open. Equivalent exclusions need independent approval. Per-module target rates are in `contract.md`.

**Verification:** `.venv/bin/mutmut run` and `.venv/bin/mutmut results` with an exact-ID list or reviewed focused configuration, 30-minute external module deadline; sampled survivor-killing test reruns; then full nonmutation suite. Verify mutated copy is used by selected tests, including subprocess exclusions.

**Dependencies:** Checkpoint B. **Files:** approved focused test files (at most four per module session) and `tasks/deep-testing/mutation-report.md`; `pyproject.toml` only on separately reviewed need. **Scope:** Medium per module; one module/session.

## Task 10 — CLI, doctor and FLOW E2E consolidation

**Description:** Drive installed entry points in isolated projects and stores; check exits, output schemas and durable effects. Exercise local FLOW error/fallback paths and label live remote service paths optional.

**Acceptance criteria:** `scan`, `init`, `search` and `doctor` are checked end to end where supported; no live service result is fabricated; subprocesses have 5-second read/response deadline and cleanup.

**Verification:** `.venv/bin/python -m pytest tests/test_cli.py tests/test_doctor.py tests/test_e2e.py tests/test_wiring.py -q`; `.venv/bin/agent-system doctor --json` with isolated store.

**Dependencies:** Tasks 3, 5–6. **Files:** the four tests in the command. **Scope:** Medium.

## HARD GATE 2 — Independent Evaluator and final report

- [ ] Evaluator audits diff against Gate 1 allowlist, case evidence, mutation denominator, timeouts and survivor decisions; reruns static and full tests and decides PASS/FAIL. Generator never changes Evaluator verdict.
- [ ] Report has seven parts: summary, matrix, invariants/fuzz and shrink proof, mutation, gaps, flake/runtime, RAG Last.
- [ ] After Gate 2, RAG Last indexes into explicit repo-local `.agent/agent_system.db` and retrieves by ID; no knowledge write occurs before final durable finding.
- [ ] Failures return to Generator; after three failed sprints use the harness escalation rule, with no self-approval.
