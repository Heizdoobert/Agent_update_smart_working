# Gate 1 Contract: static-analysis shift-left

Status: **Pending independent Evaluator approval.** This is a planning/contract
artifact only. It authorizes no Generator changes and does not sign off Gate 1.

## Objective and invariants

Move the existing Ruff and mypy checks to authoring, staged-commit, and CI
feedback while adding import/export integrity checks. The work is configuration
and hygiene only: no runtime behavior, public API, Python floor (>=3.14), or
zero mandatory runtime dependencies may change. Existing Ruff exceptions remain
until separately reviewed; no broad formatting or speculative suppressions are
allowed.

The current measured baseline is clean (Python 3.14.10, Ruff 0.17.6,
mypy 2.4.1, pytest 9.2.0):

```text
.venv/bin/ruff check agent_system/ tests/   # exit 0, All checks passed
.venv/bin/mypy agent_system/                # exit 0, 47 source files
```

These are baseline facts, not Gate 1 approval. Tests, import cycles, export
integrity, editor diagnostics, and staged-hook behavior are currently
unverified.

## Exact scope and file allowlist

Changes must stay within the following task-owned paths. A task may touch only
the subset named for it; any additional file requires a new Evaluator review.

| Slice | Allowed paths | Purpose |
|---|---|---|
| Gate 1 contract | `tasks/static-analysis-contract.md` | This contract only |
| Import-aware typing | `pyproject.toml`, `.agent/rules.md`; source files are **none until a measured error names them** | Remove masking of mandatory imports; preserve strict optional checking |
| Import/export gate | `scripts/check_static.py`, `tests/test_static_gate.py`, `pyproject.toml`; package `__init__.py` files are **none until a measured error names them** | Shared runner and package contract checks |
| Editor feedback | `.vscode/settings.json`, `.vscode/tasks.json`, `.vscode/extensions.json`, `README.md` | Opt-in authoring integration and instructions |
| Hook/CI parity | `.githooks/pre-commit`, `scripts/check_static.py`, `.github/workflows/ci.yml`, `README.md`, `tests/test_static_gate.py` | Staged snapshot and CI invocation |

Do not edit `tasks/plan.md`, `tasks/todo.md`, `docs/THREE-AGENT-HARNESS.md`,
source implementations outside the measured typing allowlist, package API
semantics, or unrelated existing work. Preserve all existing `.agent/` data.

## Gate commands and target policy

The shared runner must execute these commands in this order and fail closed.
The final command is a standalone checker and must not invoke the runner again:

```bash
.venv/bin/ruff check agent_system/ tests/
.venv/bin/mypy agent_system/
python -m compileall -q agent_system tests
python scripts/check_static.py --root agent_system --imports --exports
```

The type target is all `agent_system/` source (47 files in the baseline), with
strict mypy and strict optional enabled. Mandatory project imports must be
resolved; the current global `ignore_missing_imports=true` and
`follow_imports="silent"` are not acceptable as the final policy. If the
optional `fastembed` boundary needs an exception, it must be narrow, measured,
documented with owner **repository maintainer** and review date **2027-03-11**,
and tested both with and without the extra.
Tests remain Ruff-scoped but are not claimed to be part of the typed source
target.

Ruff remains exactly `E,F,W,I,UP`, `py314`, line length 140, with the existing
documented per-file exceptions. Do not claim that Ruff import sorting detects
cycles or validates public exports.

`check_static.py` is the approved no-new-dependency implementation boundary.
It must use only Python 3.14 standard-library AST/path tooling, must not import
or execute repository modules, and must check the declared `agent_system/`
target:

1. statically resolve local imports and classify top-level third-party imports
   against declared project/optional dependencies, reporting unresolved local
   and undeclared mandatory imports;
2. construct a directed graph and report every import cycle with an actionable
   module path; and
3. validate literal `__all__` lists/tuples of string constants (including
   literal concatenation) and package-barrel re-exports without execution.
   Computed `__all__`, `getattr`, plugin loading, `importlib` calls, and other
   dynamic boundaries are reported **unverified**, never passed.

Exit semantics are deterministic: 0 means no errors (dynamic warnings allowed),
1 means policy violations, and 2 means invalid CLI/configuration or checker
failure. No dependency is added.

## Editor and hook strategy

Editor tasks/settings must invoke the same shared runner, with diagnostics on
type/save and an explicit task for `--imports --exports`; format-on-save may be
opt-in and must not reformat the repository. Configuration presence is not
evidence: live editor negative/positive probes are Gate 2 work. Without a
connected editor, this remains **unverified**, never pass.

The pre-commit hook must validate the staged snapshot, including partial
staging, and fail closed on tool errors. It must not silently analyze unrelated
working-tree edits or replace an existing hook. Setup, activation, and rollback
must be documented. Hook negative probes and CI execution are Gate 2 evidence;
CI must call the same runner and preserve the existing three-OS Python 3.14
test/doctor matrix.

## Acceptance and evidence required for Gate 1

Independent Evaluator approval is required before any Generator implementation.
The approval record must include:

- exact model provenance: Codex Luna 5.6 (the approved available model);
- this file's allowlist and a diff-scope check;
- command versions and exit codes for Ruff, mypy, import/export checks, and
  the isolated test command `.venv/bin/pytest tests/ -q`;
- the dependency decision: **none** (standard-library AST checker);
- review of the static-only algorithm, literal-only export policy, dynamic
  boundary reporting, and exact CLI/exit semantics; and
- explicit residuals: negative probes, editor live verification, hook behavior,
  and nonlocal CI platforms are Gate 2 evidence and must not be inferred here.

Rollback is limited to reverting task-owned files in the allowlist. No source
behavior change or dependency installation is authorized by this contract.
