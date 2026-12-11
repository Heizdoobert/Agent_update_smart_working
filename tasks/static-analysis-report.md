# Static analysis shift-left report

## Current remediation review — 2026-12-11

This section supersedes the historical completion below for current acceptance.
Separate current Planner, Generator, and Evaluator contexts reopened the gate
after reproducing checker false negatives. Earlier Luna provenance and editor
measurements belong to the retained historical records, not this review.

### 1. Summary

HARD GATE 1 independently passed the bounded repair contract. Implementation
changes are limited to `scripts/check_static.py` and `tests/test_static_gate.py`.
The independent Evaluator passed HARD GATE 2 after 15 standalone remediation
probes, three final graph probes, the final shared gate, and all 36 final
checker/hook tests. The full isolated checkpoint passed 499 tests with one
skip before the final graph-only amendment. Both original and amended HARD
GATE 1 approvals preceded their corresponding Generator work.
No application behavior, public API, dependency, rule suppression, editor
configuration, or production hook change was introduced in this remediation.

### 2. Gap map

| Module | Type | Lint | Import/export | Severity | Fix |
|---|---|---|---|---|---|
| Package source, 47 files | Strict normal/no-site policy retained | E,F,W,I,UP retained | Existing shared gate did not detect negative fixtures | High | Strengthen independent checker contract |
| Local imports and package barrels | Covered by package typing | Existing baseline | Missing relative aliases could silently pass | High | Validate every alias and correct nested package bases |
| Mixed-alias import graph | Existing policy retained | Existing baseline | Child-module alias could hide base-attribute cycle edge | High | Retain each alias target; preserve ordinary child-only barrel behavior |
| Literal public exports | Existing policy retained | Existing baseline | Concatenation unvalidated; conditional/augmented writes could silently pass | High | Evaluate literal list/tuple expressions; report unsupported writes as unverified |
| Optional embedding boundary | Narrow mypy exceptions retained | Existing baseline | Test extras or blanket numpy handling authorized runtime imports | High | Limit optional exception to named embedder boundary; reject elsewhere |
| Checker/hook fixtures | Outside package mypy target | Ruff checked | Hook fixture inherited unrelated system Python | Medium | Use pytest interpreter directory in fixture PATH; add behavioral regression probes |
| Editor and hooks | Settings and activation unchanged | Settings unchanged | Prior live-editor evidence matches current settings hash | Residual | Reuse historical evidence explicitly; no new live-session claim |

### 3. Policy applied

The shared command remains `.venv/bin/python scripts/check_static.py`: Ruff,
strict mypy, no-site/nonincremental strict mypy, compilation, then bounded AST
checks. Strict optional checking, Python >=3.14, zero mandatory dependencies,
and existing justified Ruff exceptions remain in force. Standalone contract
checks use `--root agent_system --imports --exports`.

Relative imports now validate each imported name, including empty `from .`
bases, mixed aliases, and nested barrels. Literal list/list and tuple/tuple
`__all__` concatenation is evaluated without execution. Supported annotated
and augmented assignments are checked; unsupported export writes generate
explicit unverified warnings. Test-only extras cannot authorize application
imports. Only the existing `agent_system.memory.embedder` numpy/fastembed
boundary is exempted, with visible warnings.

The amended graph policy resolves each alias independently: a child-module
alias retains its module edge, and a bound attribute retains the base-module
edge. It does not add an unconditional parent edge to child-only imports.

The blast radius is analysis tooling and its tests. Rollback consists of
reverting only the remediation hunks in those two files. Expected diagnostic
delta: the reproduced missing imports/exports and undeclared runtime imports
fail; uncertain export writes become visible; valid neighbors remain clean.

### 4. Verification matrix

| Check | Before remediation | Current independent evidence | Status |
|---|---|---|---|
| Relative imports | Missing alias silently passed | Negative and valid-neighbor CLI probes behave as required | PASS |
| Literal/dynamic exports | Concatenation or modified exports escaped validation | Literal violations reject; unsupported writes warn | PASS within bounded contract |
| Optional dependency classification | Test-only extras and arbitrary numpy accepted | Rejected outside exact reviewed embedder boundary | PASS |
| Independent CLI probes | Reproduced false negatives | 15 cases satisfy required exits/warnings | PASS |
| Tooling/test Ruff and whitespace | Existing package lint clean | Final changed files and `git diff --check` clean | PASS |
| Shared static gate | Clean despite probe failures | Final graph revision passes Ruff, normal/no-site strict mypy (47 files each), compileall and bounded AST checks | PASS |
| Full isolated test suite | Earlier counts are historical | 499 passed, 1 skipped in 282.72s; 500 collected before graph amendment | PASS checkpoint; not a full run of final graph revision |
| Final graph checker/hook suite | Mixed cycle missed | 36 passed in 57.31s; three independent external graph probes also pass expected outcomes | PASS |
| Editor/hook delivery | Previously verified | Current editor settings hash matches recorded evidence; executable hook active at `.githooks` | Historical behavior reused; current configuration verified |
| Remote macOS/Windows CI | Unexecuted locally | Matrix preserved, no remote run | UNVERIFIED |

Full tests isolate durable state in `/tmp` and set `AGENT_SYSTEM_NO_EMBED=1`.
Interrupted baseline attempts are not successful test results. Exact current
evidence and independent verdict are recorded in
`static-analysis-remediation-evaluation.md`; the repair scope and retrieval
confidence log are in `static-analysis-remediation-contract.md`. Under the
independently approved verification amendment, the full checkpoint preceded
the final graph edit, while all checker/hook tests and the shared command ran
on the final revision. No full-suite run on that final graph revision is
claimed. Tooling and test Ruff plus whitespace/scope checks passed; the
Evaluator confirmed final implementation hashes were unchanged.

### 5. Residual debt and follow-ups

Dynamic imports/exports, externally consumed unused exports, distribution-to-
import-name mapping beyond the current declarations, full optional embedding
runtime parity, whole-package Pylance parity, and remote OS execution remain
outside the bounded proof. The retained optional boundary and existing lint
exceptions are owned by the repository maintainer, review due 2027-03-11.
Tests remain outside the package mypy target. Unrelated dirty files and
concurrent `mutants/` work are preserved; no staging, commit, or push occurs.

### 6. RAG Last

RAG First retrieved prior policy, planning, and rejection history from the
explicit `.agent/agent_system.db` store. Current repository configs and
independently reproduced probes are high-confidence evidence; earlier editor
and gate claims are historical evidence. The independent HARD GATE 2 PASS
authorizes completion reporting. The final corrected policy is stored as
`agent-system-static-analysis-policy`. Indexing completed successfully, and
`memory search --query "CURRENT REMEDIATION mixed child-module base-attribute" --top-k 3`
returned that exact updated record as the first result, including the
independent PASS, final checks, pre-final full checkpoint, and residual limits.
Both operations used `AGENT_SYSTEM_NO_EMBED=1` and the explicit repository-local
store. Final `git diff --check` also exited 0. RAG Last is complete.

---

The following is the retained historical completion report.

## 1. Summary

Independent Codex Luna 5.6 Planner, Generator and Evaluator contexts were used after the user explicitly replaced local-only Ollama routing. HARD GATE 1 passed. The final independent evaluation records HARD GATE 2 PASS, including live editor diagnostics, correction and format-on-save. The supported shared command is `.venv/bin/python scripts/check_static.py` (or `python scripts/check_static.py` after activating `.venv`). See `static-analysis-evaluation.md` for measured evidence and retained rejection history.

Before: strict package mypy and Ruff already passed; mandatory imports were globally suppressed; there was no retrieved authoring hook or dedicated import/export gate. After: strict mypy resolves mandatory imports, a shared gate runs Ruff, normal mypy, no-site-packages mypy, compilation and bounded AST checks. CI uses the same runner; editor feedback and actual Git hook probes were verified. No new package dependencies or runtime behavior changes were introduced by this task.

## 2. Gap map

| Module | Type | Lint | Import/export | Severity / remaining work |
|---|---|---|---|---|
| core, storage, reasoning, skills, distillation | Strict pass | Pass | Bounded static gate passes | Dynamic/external-consumer usage remains outside proof |
| memory | Normal and no-site strict typing pass | Pass | Static imports/declarations pass | Optional import exceptions narrowed to numpy/fastembed; full embedding parity remains unverified |
| sdk, cli, mcp, reflection | Strict pass | Pass | Static resolution, cycles and literal export checks pass | Dynamic boundaries reported unverified |
| tests | Not in mypy package target | Pass | Negative fixtures cover checker and hooks | Test typing remains outside scope |
| editor | Pylance type error observed | Ruff error observed before save | Shared-gate tasks delivered | Diagnostics cleared; save formatting observed in isolated actual VS Code |
| pre-commit | Shared gate active | Shared gate active | Refuses partial/untracked analysis inputs | Local core.hooksPath=.githooks; existing hooks preserved |

## 3. Policy applied

- Python >=3.14 and existing strict mypy policy preserved; removed global `ignore_missing_imports` and silent following. Retained narrow optional-module overrides for `numpy`, `numpy.*`, `fastembed`, `fastembed.*`; mandatory imports remain checked. The shared no-site-packages run now catches failures masked by installed extras. Stale weakening command corrected in `.agent/rules.md`.
- Existing Ruff E,F,W,I,UP baseline and documented exceptions retained. No new blanket suppressions or package dependencies. Optional overrides narrow the original global exception; `_numpy` import/`_np` assignment hygiene removes a pre-existing missing-stub redefinition without suppressing that rule.
- `python scripts/check_static.py` is the shared command. Standalone AST mode: `python scripts/check_static.py --root agent_system --imports --exports`.
- AST checks use the standard library and do not execute repository modules. They cover declared dependency roots, static local resolution, import cycles, literal `__all__` and static re-exports. Computed/dynamic boundaries are explicitly unverified; public APIs were preserved.
- Editor recommendations, workspace tasks and Python Ruff format-on-save are deliverable through narrow ignore exceptions. Live feedback was observed with Python 2026.14.0, Pylance 2026.4.1 and Ruff 2026.100.0 in VS Code 1.149.1. Ruff was then installed in the normal user extension profile. See `editor-diagnostics-evidence.json`; its copied editor settings have the same SHA-256 as the repository, and the copied Ruff policy tables match. Diagnostic timings are query/wait measurements, not edit-to-feedback latency. Whole-repository Pylance parity is not claimed.
- Repository hook is activated through local `core.hooksPath=.githooks` after independent review confirmed no existing hook/path. Rollback: `git config --local --unset core.hooksPath`. Git hook probes use actual commits. The hook refuses worktree/index ambiguity rather than silently claiming to validate a staged snapshot it has not checked. Existing hook paths must be preserved; README documents activation and rollback.

## 4. Verification matrix

| Check | Before | Independently verified after | Status |
|---|---|---|---|
| Ruff | Clean | Clean | PASS |
| Strict mypy | Clean locally, 47 files with import masking | Both normal and no-site runs clean, 47 files; mandatory imports checked | PASS |
| Optional environment boundary | HEAD config has pre-existing no-redef; initial hardening exposes 3 no-site errors | Narrow optional exceptions plus alias hygiene resolve all 3 | PASS |
| Bounded AST import/export gate | Absent | Clean; missing-import/conditional-export regression exercised | PASS within stated limits |
| Full isolated tests | 447 passed, 1 skipped | 453 passed, 1 skipped on sprint-2 full run | PASS; final hook additions checked separately |
| Final focused checker/hook tests | Absent | 9/9 | PASS |
| Doctor | Not measured at intake | Isolated check passes | PASS |
| Editor config delivery | Absent | Three workspace files visible to Git | PASS |
| Live editor type/save diagnostics | Unverified; Ruff extension absent | Ruff before save; Pylance type error on save; both clear; formatting observed | PASS |
| Optional fallback focused tests | Not measured at intake | 15 passing tests after alias hygiene | PASS |
| macOS/Windows CI execution | Not executed locally | Matrix retained; remote run not performed | UNVERIFIED |

## 5. Residual debt and follow-ups

- Live verification used an actual isolated VS Code development host with copied repository policy. No manual opening of the existing user workspace was required. This proves feedback behavior; whole-repository Pylance strictness and numeric edit-to-diagnostic latency remain unmeasured.
- Dynamic imports/computed exports and externally consumed unused public exports are not fully decidable by the bounded checker. Preserve API; audit these boundaries explicitly when changed.
- Existing lint exceptions remain debt. Owner role: repository maintainer; review by 2027-03-11. No rule relaxation was introduced.
- Static typing passes with and without site packages; full runtime model/embedding parity and remote three-platform execution remain unverified.
- Concurrent edits to `CAPABILITY_MAP.md`, `agent_system/metrics.py`, `agent_system/mcp/server.py`, added fuzz/property tests, and test/mutation sections of `pyproject.toml` were observed after baseline, attributed to other work and preserved untouched by this task.
- No commit or push was performed. The unrelated FLOW cleanup plan was left untouched; this task used separate native Codex role contexts.

## 6. RAG Last

Model override, Gate 1 design, baseline evidence and progress were indexed in the explicit repo-local `.agent/agent_system.db` store. This store is distinct from `.agent/memory.db`. Final policy/report state was indexed as `agent-system-static-analysis-policy` and retrieved successfully after hook activation. The final stored record retains the independent PASS verdict and remaining limitations.

Official verification references: [VS Code extension testing](https://code.visualstudio.com/api/working-with-extensions/testing-extension), [VS Code diagnostic API](https://code.visualstudio.com/api/references/vscode-api), and [Ruff editor setup](https://docs.astral.sh/ruff/editors/setup/). These support the test method; repository outcomes are supported by the independent evaluation and raw evidence.
