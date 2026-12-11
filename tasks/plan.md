# Implementation Plan: Static analysis shift-left gate

## Overview
Enforce Python type, lint, and import/export contracts during authoring and at pre-commit, with CI using the same policy. Config and hygiene changes only; preserve runtime behavior, Python >=3.14, and zero mandatory runtime dependencies. Tasks are tracked in `tasks/todo.md`.

Status: user approved proceeding on 2026-12-11. Independent Codex Luna 5.6 Evaluator passed HARD GATE 1 for the revised contract; separate Luna Generator implementation has completed three sprints. The independent Evaluator records overall HARD GATE 2 PASS after optional-boundary correction, shared no-site gate and real isolated editor verification. See `tasks/static-analysis-contract.md` and `tasks/static-analysis-evaluation.md`. This document is not a Planner/Evaluator sign-off. No additional approval is needed for already authorized work; new dependencies require explicit inclusion in Gate 1.

Historical blocker (superseded by the user-authorized Codex model switch): `opencode models custom:ollama-lan` and `opencode models lan` both report provider not found. The user OpenCode configuration contains a `lan` provider using `@ai-sdk/openai-compatible`, endpoint `http://10.69.0.217:11434/v1`, and model `qwen3.8:27b-256k`. A bounded connection probe to `http://10.69.0.217:11434/api/tags` times out (curl exit 28, three-second connect timeout). Both `opencode` and `flow-task` executables exist. The user subsequently authorized Codex Luna 5.6 or Sol 5.6 instead, so this endpoint is no longer a prerequisite. Approval is already granted.

`flow-task where` resolves to an unrelated cleanup plan (`20261210-094834-5798`, awaiting approval). Do not approve, overwrite, or reuse it for this task; keep this task in its separate Codex role contexts. No implementation, commit, provider configuration change, or unrelated plan mutation was performed during this connectivity check.

## Retrieved baseline evidence and confidence
| Source | Finding | Confidence |
|---|---|---|
| `pyproject.toml` | Strict mypy; global missing-import suppression and silent following; Ruff E,F,W,I,UP with documented exceptions | High |
| `.github/workflows/ci.yml` | Ruff -> mypy -> tests/doctor; Python 3.14 on Linux/macOS/Windows | High |
| `.agent/rules.md` | Stale mypy command disables strict optional; specifies memory retrieval/storage | High |
| `docs/THREE-AGENT-HARNESS.md` | Explicit user approval, local-only independent roles, scoped contracts, no self-approval | High |
| Earlier measured baseline | Ruff clean; mypy clean across 47 source files | High for that run; repeat before generation |
| Package `__init__.py` files | Explicit public `__all__` lists exist across packages | High; correctness unverified |
| File/config discovery | No editor settings, pre-commit config, or cycle checker retrieved | Medium; verify again before adding |
| Repo-local memory search | Intake record retrieved; no additional policy evidence | High |

Memory location: `AGENT_SYSTEM_DB_DIR=<repo>/.agent` selects `.agent/agent_system.db`, distinct from `.agent/memory.db`. Do not conflate these stores. Preserve pre-existing untracked `.agent/` contents.

## Baseline gap map
| Module | Type | Lint | Import/export | Severity | Fix |
|---|---|---|---|---|---|
| core, storage, reasoning, skills, distillation | Strict pass in package baseline | Ruff pass | Resolver/cycles/export contracts unverified | Medium | Task 2/3 |
| memory | Strict pass | Ruff pass | Optional fastembed boundary hidden by global suppression | High | Narrow measured exception in Task 2 |
| sdk, cli, mcp, reflection | Strict pass | Ruff pass; E501 exceptions in selected files | Public barrels and dynamic imports require audit | Medium | Task 3 |
| tests | Outside mypy gate | Ruff pass; E501 exception | Test-only imports not covered by package types | Medium | Audit in Task 3; do not claim typed tests |
| editor/hooks | No feedback established | No feedback established | No authoring enforcement retrieved | High | Tasks 4/5 |
| agent instructions | Stale weakening flags | Scope documented | Conflicting commands | High | Task 2 |

## Architecture decisions
- Retain `strict=true`, strict optional checking, Python 3.14, and existing Ruff scope. Do not add TypeScript tooling.
- Start from measured errors: remove global missing-import suppression only after isolating optional dependencies; prefer normal import following if clean. No speculative flags or new suppressions.
- Preserve documented Ruff exceptions initially. Record rationale, owner and review date for retained debt; any rule relaxation needs Evaluator sign-off.
- Gate 1 approves a bounded standard-library AST/path import graph and literal export checker, with no new dependencies and no repository module execution. Dynamic boundaries remain explicitly unverified. Do not claim Ruff import sorting detects cycles or all unused public exports; preserve external public API.
- Public exports may serve external consumers: do not remove them based solely on lack of internal uses. Dynamic imports require explicit audit boundaries.
- Provide one fail-fast local command, reused by editor tasks, Git hook, and CI. Pre-commit validates the staged snapshot, or refuses partial staging clearly; checking only the working tree is insufficient.
- Editor integration must prove type-time or save-time diagnostics in a connected editor; configuration presence alone is insufficient. Do not automatically reformat the repository.
- User override on 2026-12-11: use Codex `gpt-5.6-luna` for independent Planner and Evaluator contexts. The runtime model catalog offers Luna 5.6, but no Sol 5.6. This supersedes local-only Ollama routing for this task; retain hard gates, role independence and per-task file allowlists. Generator will also use a separate Luna 5.6 context after Gate 1; the root assistant coordinates and cannot approve its own work.

## Ordered task index
1. Establish Codex harness evidence and Gate 1 contract.
2. Enforce import-aware strict typing and align instructions.
3. Enforce import/export contracts.
4. Establish editor feedback.
5. Enforce pre-commit and CI parity.
6. Independently verify, report, and store durable knowledge.

Dependency graph: 1 -> 2 -> 3; 3 -> 4 and 5; 4 + 5 -> 6. Tasks 4 and 5 may be prepared independently after the common check command is fixed; mutations and gate decisions remain sequential.

## Atomic changes, risk and rollback
| Task | Rationale / blast radius | Rollback | Expected diagnostic delta |
|---|---|---|---|
| 1 | Establish truthful independent sign-offs; planning artifacts only | Revert task-owned planning edits | No source diagnostic change |
| 2 | Stop masking missing imports; package typing and agent command | Revert only Task 2 hunks | Initially unknown; measure, then zero unresolved mandatory imports and zero new type errors |
| 3 | Catch cycles and broken public contracts; analysis tooling and hygiene only | Revert Task 3 tooling/hygiene hunks | Initially unknown; require zero unresolved/cyclic imports and missing exports; unused public API needs review |
| 4 | Surface errors while authoring; workspace editor config only | Revert editor config and disable task-owned integration | Deliberate temporary violations appear; restored tree clean |
| 5 | Block bad commits and CI divergence; hooks/runner/CI | Restore prior hook path and revert task-owned files | Deliberate bad staged snapshot rejected; clean snapshot passes |
| 6 | Independent evidence and knowledge | Correct records; never overwrite a rejection as pass | Zero regression; report unknowns as unverified |

## Checkpoints
- After Tasks 1-3: Gate 1 signed before generation; type/lint/import commands pass; no behavior change; independent review of exceptions.
- After Tasks 4-5: live editor and staged-snapshot negative probes pass; runner works on supported platforms; no broad format churn.
- Task 6: HARD GATE 2 is independent. Failures return to Generator, at most three sprints before escalation under the harness.

## Risks and open requirements
| Risk | Impact | Mitigation |
|---|---|---|
| Requested role model unavailable | High | Use catalog-listed gpt-5.6-luna as authorized; do not silently substitute another model |
| No connected editor | High | Resolved through independently approved actual isolated VS Code host; retain behavioral proof |
| No approved cycle/export tool yet | High | Resolve tool choice in Task 1; no dependency installed before approval |
| Optional embed package leaks Any/import failures | Medium | Verify both base and optional environments; narrow exception only if justified |
| Cycles need semantic refactors | High | Stop and rescope; config/hygiene-only constraint wins |
| Git hook partial staging or path replacement | High | Preserve existing hooks; test staged snapshot behavior and document activation |

At planning time, tests, cycles, exports and editor feedback had not yet been verified. Final verification is in the completion report. Hermes-specific policy beyond retrieved harness rules remains [VERIFY]; do not invent it.

## Final disposition

HARD GATE 2 PASS is recorded independently in `static-analysis-evaluation.md`. Approved scope refinements included narrow editor-file ignore exceptions, safe local hook activation, exact optional `numpy`/`fastembed` module overrides, import-alias hygiene in `agent_system/memory/embedder.py`, and a shared no-site-packages mypy check. This task added no package dependencies. Live verification used an isolated actual VS Code host rather than requiring a connected document session; raw evidence is `editor-diagnostics-evidence.json`. Query timings do not measure edit latency. Remaining dynamic/API, optional full embedding, remote-platform and whole-repo Pylance limits are in `static-analysis-report.md`.
