# Static analysis gate tasks

Checked items have evidence; unchecked items remain pending. User approval to proceed recorded 2026-12-11; independent Gate 1 review passed for the revised contract, recorded in `static-analysis-evaluation.md`.

User subsequently authorized Codex Luna 5.6 or Sol 5.6 in place of local Ollama roles. Catalog-listed `gpt-5.6-luna` Planner and Evaluator contexts have been started; independent Gate 1 review passed and separate Luna Generator implementation is in progress. The historical Ollama outage no longer blocks this task. The existing FLOW cleanup plan belongs to different work and remains untouched.

## Task 1: Establish Codex gate contract
**Description:** Re-run retrieval and baselines, verify the authorized Codex role model and harness, and obtain independent Planner/Evaluator review of the file allowlist, target policy and analysis-tool selection before generation.

**Acceptance criteria:**
- [x] Codex role/model provenance and independent review are recorded; user approval is linked.
- [x] Contract names exact file scope, tool versions, dependency proposal (or none), exception owners/review dates and rollback.
- [x] HARD GATE 1 passes before implementation; unavailable tools/models are recorded as blockers.

**Verification:** Check the runtime role-model catalog and independent context provenance; `.venv/bin/ruff check agent_system/ tests/`; `.venv/bin/mypy agent_system/`; isolated `.venv/bin/pytest tests/ -q`. Capture exit codes and timings. Build: not applicable to planning.
**Dependencies:** None.
**Files likely touched:** `tasks/plan.md`, `tasks/todo.md`, `spec.md`, `contract.md`, `progress.md` (preserve existing content).
**Estimated scope:** Medium, 3-5 files.

## Task 2: Enforce import-aware strict typing
**Description:** Retain existing strictness, measure failures with mandatory import resolution enabled, fix annotation/import hygiene only and align stale instructions.

**Acceptance criteria:**
- [x] Missing mandatory imports fail; optional fastembed exceptions are narrow and justified; strict optional stays enabled.
- [x] Package mypy and existing Ruff baseline pass without new suppressions or runtime behavior changes.
- [x] `.agent/rules.md` uses canonical commands and current measured evidence.

**Verification:** `.venv/bin/mypy agent_system/`; `.venv/bin/ruff check agent_system/ tests/`; temporary missing-import negative probe then restore; focused `tests/test_mypy_fix.py` and `tests/test_python_floor.py`; full test checkpoint below.
**Dependencies:** Task 1.
**Files likely touched:** `pyproject.toml`, `.agent/rules.md`, up to three measured source files (enumerate in contract before edits; split task if more).
**Estimated scope:** Medium, 2-5 files.

## Task 3: Enforce import/export contracts
**Description:** Use the Gate 1-approved validator to check mandatory dependency declarations, local resolution, cycles, `__all__` integrity and package barrels. Audit public unused exports without deleting external API.

**Acceptance criteria:**
- [x] Approved command reports zero unresolved mandatory imports, cycles and missing exports over declared scope.
- [x] Undeclared dependency and broken barrel negative probes fail; unused public exports have explicit review decisions.
- [x] New dependency additions match Gate 1; dynamic-import and optional-package limitations are documented.

**Verification:** Run the exact validator command chosen in Task 1, plus temporary unresolved/cycle/broken-export/undeclared-import fixtures and meaningful regression checks. Gate 1 selected the no-dependency command `python scripts/check_static.py --root agent_system --imports --exports`. Restore every probe; rerun Ruff/mypy.
**Dependencies:** Tasks 1-2.
**Files likely touched:** `pyproject.toml`, `scripts/check_static.py` (shared runner, if needed), `tests/test_static_gate.py`, at most two package `__init__.py` files (name before editing).
**Estimated scope:** Medium, 3-5 files; split additional hygiene into separately reviewed tasks.

## Checkpoint: Analysis policy
- [x] Independent Gate 1 sign-off exists and tasks 2-3 meet acceptance criteria.
- [x] Ruff, mypy and import/export checks pass; `.venv/bin/pytest tests/ -q` passes with isolated durable-store settings.
- [x] No source behavior changes, broad formatting changes, new suppressions or unapproved dependencies.

## Task 4: Verify editor feedback
**Description:** Integrate approved tools into workspace editor settings and tasks, preserving contributor preferences where practical.

**Acceptance criteria:**
- [x] Lint and type diagnostics appear live on type/save; format-on-save is available without whole-repo churn.
- [x] Import/export checks are accessible from the editor through the shared command.
- [x] Evaluator observes negative and clean probes in an actual isolated editor host and records timing limitations; configuration alone is insufficient.

**Verification:** Open a temporary Python probe; introduce one type mismatch and lint/import failure, observe Problems diagnostics, save, correct, and observe clearing. Run shared command. No build needed for configuration-only slice.
**Dependencies:** Task 3 and analysis checkpoint.
**Files likely touched:** `.vscode/settings.json`, `.vscode/tasks.json`, `.vscode/extensions.json`, `README.md`.
**Estimated scope:** Medium, 3-4 files.

## Task 5: Enforce pre-commit and CI parity
**Description:** Connect the shared command to a portable Git hook and existing CI, keeping hook activation explicit and preserving any installed hooks.

**Acceptance criteria:**
- [x] Clean staged snapshot passes; type/lint/import violations block before commit, including partial-staging cases.
- [x] Local and CI commands share scope and policy; CI's three-platform tests and doctor gate remain intact.
- [x] Hook setup/rollback is documented; tool failures fail closed and actionable output identifies the failed check.

**Verification:** In a disposable Git repository, exercise clean, failing and partially staged commits through the actual hook. Run the shared command in the project; validate CI on supported platforms or mark nonlocal platforms pending.
**Dependencies:** Task 3 and analysis checkpoint.
**Files likely touched:** `scripts/check_static.py`, `.githooks/pre-commit`, `.github/workflows/ci.yml`, `README.md`, `tests/test_static_gate.py`.
**Estimated scope:** Medium, 3-5 files.

## Checkpoint: Authoring gates
- [x] Live editor evidence and staged-snapshot hook evidence recorded.
- [x] Clean tree analysis passes; no temporary probe changes remain.
- [x] Missing editor access or unsupported platforms remain explicit blockers/limitations.

## Task 6: Independent evaluation and RAG Last
**Description:** A separate Codex Evaluator checks final scope, target policy, regression evidence and authoring feedback, then records HARD GATE 2 and durable knowledge.

**Acceptance criteria:**
- [x] Independent provenance and measured verification matrix support Gate 2; failed checks return to Generator rather than self-approval.
- [x] Report contains summary, module gap map, applied policy, before/after matrix and residual debt with owners/review dates.
- [x] Policy/config/pattern knowledge is indexed and retrieved to confirm persistence; no mandatory verification is relabeled pass.

**Verification:** Ruff, strict mypy, approved import/export command, `.venv/bin/pytest tests/ -q`, and isolated `.venv/bin/agent-system doctor --json`; repeat editor/hook probes only when changes warrant. Inspect `git diff --check` and file allowlist. Run memory index then search using the explicit repo-local store. Build/package verification only if packaging metadata changed.
**Dependencies:** Tasks 4-5 and both checkpoints.
**Files likely touched:** `eval.md`, `report.md`, `progress.md`, `tasks/todo.md`, `.agent/agent_system.db` (knowledge record; preserve existing data).
**Estimated scope:** Medium, 4-5 files.

## Checkpoint: Complete
- [x] HARD GATE 2 independently passes; required checks have measured evidence.
- [x] All acceptance criteria complete or explicit user-approved scope adjustment recorded.
- [x] RAG Last retrieval succeeds; final report links artifacts and unresolved debt.

## Earlier checkpoint (superseded by completion below)

Independent Luna Evaluator accepted the static/code subset after sprint 3: strict types, Ruff, AST checks, doctor, 453-test full run plus final 9/9 focused probes. Hook activated at `.githooks` after independent review confirmed no prior hook; no staging or commit performed. Overall HARD GATE 2 remains pending live editor verification. User offered to connect, but the latest session discovery still returns no sessions. Remote OS matrix and optional embedding environment parity remain unverified. See `static-analysis-report.md` and `static-analysis-evaluation.md`.

## Completion evidence

Independent overall HARD GATE 2 PASS after the shared gate includes both normal and no-site mypy47files, Ruff, compilation and bounded AST checks. Actual isolated VS Code proves Ruff/Pylance feedback and clearing plus save formatting. Query timings are not edit latency; this verification refinement was independently accepted and is explicit. Ruff2026.100.0 is installed in the normal profile. Optional fallback tests15pass; final focused checker/hook tests9pass; last full-suite snapshot453pass1skip. Dynamic/API, full embedding parity, remote OS execution and whole-repo Pylance parity remain documented limits, not claimed passes. Concurrent unrelated changes preserved. See report and raw editor JSON.
