# Independent static-analysis evaluation

Date: 2026-12-11  
Role: independent Evaluator (Gate 1 review)  
Model provenance: Codex Luna 5.6, as authorized for this review

## Baseline evidence

The required repo-local memory search was run first with
`AGENT_SYSTEM_DB_DIR=/mnt/second_drive/Agent_system/.agent` and returned the
static-analysis intake, local-provider blocker, and planning records.

With durable state isolated through `AGENT_SYSTEM_DB_DIR=/tmp/agent-system-evaluator-db`:

| Check | Result | Version/scope | Time |
|---|---|---|---:|
| Ruff | PASS | ruff 0.17.6; `agent_system/ tests/` | 0.05s |
| mypy | PASS | mypy 2.4.1; 47 files; `agent_system/` | 0.93s |
| pytest | PASS (447 passed, 1 skipped) | pytest 9.2.0; `tests/ -q` | 16.93s |

Python is 3.14.10. No source or configuration files were changed by these
checks.

## Gate 1 review

**Verdict: REJECT / not yet approvable.** This is a concrete contract gap, not
a failure of the current baseline. The repository has planning notes but no
submitted `contract.md` (or equivalent) specifying the Planner proposal to
review. Gate 1 cannot pass until the contract names all of the following:

1. Exact file allowlist for each task, including the shared runner, CI, hook,
   editor settings, tests, and any package `__init__.py` files. “Up to N files”
   is not an allowlist.
2. Pinned/current tool commands and versions. The import/export check must be
   a named command with a declared version; no dependency may be installed or
   added unless explicitly approved in Gate 1. A deferred “[VERIFY]” command
   is insufficient for generation.
3. Exact validation scope: all first-party Python under `agent_system/` for
   unresolved mandatory imports and cycles; every package barrel (`__init__.py`)
   for `__all__` names resolving to exported symbols; `pyproject.toml` for
   declared mandatory dependencies. Tests must be explicitly included or
   explicitly excluded, rather than silently falling outside the contract.
   Dynamic imports and the optional `fastembed` boundary need named limitations
   and a measured exception policy.
4. Negative probes and restoration steps for unresolved imports, cycles,
   broken exports, and undeclared dependencies, plus the clean command and
   expected exit status for each.
5. Exception owners and review dates for every retained Ruff/mypy exception,
   rollback commands, and a statement preserving strict optional checking,
   Python >=3.14, zero mandatory runtime dependencies, and runtime behavior.

## Authoring/editor availability

`/snap/bin/code` exists, but no connected editor session, workspace editor
configuration, or live Problems-panel evidence is available in this context.
Therefore live type-time/save-time diagnostics are **UNVERIFIED**, not passed.
The later editor task must provide a connected-editor negative probe, clean-up
probe, and observed latency; configuration presence alone is not evidence.

## Independent constraints

The existing CI policy is Ruff then plain `mypy agent_system/`, followed by
three-platform tests and `agent-system doctor --json`. Any new shared runner
must preserve those checks and prove staged-snapshot behavior. Existing public
exports must not be removed merely because internal references are absent.
No Gate 1 approval is given for implementation or dependency installation.

## Review of `tasks/static-analysis-contract.md`

Reviewed after Planner submission. **HARD GATE 1: REJECT (revision required).**
The allowlist and target policy are materially clearer, but the contract still
cannot authorize generation:

- It requires `python scripts/check_static.py --imports --exports` while also
  stating that the checker implementation is not approved. A Gate-1 contract
  must either approve a bounded no-dependency design or explicitly defer this
  slice; it cannot require an unavailable command.
- The candidate `import-linter` is unapproved, not installed/versioned, and
  cannot cover `__all__` or dependency declarations. It must be removed from
  the executable contract unless a separate dependency decision approves it.
- The contract's Gate-1 evidence list requires negative probes for missing
  imports, cycles, exports, undeclared imports, and partial staging. Those are
  implementation/Gate-2 verification probes, not pre-generation approval
  evidence. Gate 1 should specify their exact future fixtures and expected
  statuses, while Gate 2 records execution.
- The shared command invokes `scripts/check_static.py`, which risks recursively
  invoking itself if the script wraps the shared command. The contract must
  define one non-recursive entry point and identify which layer invokes Ruff,
  mypy, compileall, and the AST checks.

For approval, the revision must choose one bounded outcome: (a) approve an
AST-only checker using the standard library, with explicit limitations for
dynamic imports/optional `fastembed`, exact target paths, and no dependency;
or (b) defer import/export implementation and remove it from the authorized
generation slice. In either case, move probe execution to Gate 2 and retain
the connected-editor result as **UNVERIFIED**.

## Revised contract review (2026-12-11)

The Planner revision was independently reviewed. **HARD GATE 1: PASS.** The
contract now provides an exact allowlist, approves a no-dependency Python 3.14
AST/path checker, forbids repository-module execution, defines
`--root agent_system --imports --exports` and non-recursive exit semantics,
and explicitly treats computed/dynamic exports and imports as unverified.
It also moves negative probes, hook behavior, editor diagnostics, and
non-local CI evidence to Gate 2, as required.

This is design approval only. Generation remains constrained to the listed
paths; the implementation must preserve the declared exit codes, make dynamic
warnings visible without calling them passes, and demonstrate the deferred
probes at Gate 2. No dependency installation is approved. Live editor access
remains **UNVERIFIED**.

## Gate 2 checkpoint (implementation observed)

The generated checker and five focused tests were exercised independently:

- `python scripts/check_static.py --root agent_system --imports --exports`:
  **FAIL (exit 1)**. It reports false missing re-exports for `__version__` in
  `cli/main.py`, `doctor.py`, and `mcp/server.py`; the symbol is defined in
  `agent_system/__init__.py` inside a `try`/`except` assignment. The checker
  therefore does not yet pass the clean repository and must return to the
  Generator.
- `pytest tests/test_static_gate.py -q`: **PASS (5 passed)** in 0.21s, but
  these fixtures do not cover the real package's conditional binding or all
  declared contract boundaries.
- The worktree also contains tracked edits to `CAPABILITY_MAP.md` and
  `agent_system/metrics.py`, which were clean at baseline and are outside the
  approved allowlist. They require attribution/removal or an explicit scope
  decision before Gate 2 can pass.

Gate 2 verdict: **FAIL / return to Generator**. Editor live feedback remains
**UNVERIFIED** because no connected editor session exists. No files were
modified by this evaluation.

## Gate 2 re-check (Generator sprint 2)

Ruff, mypy (47 files), the stdlib AST checker (`--root agent_system --imports
--exports`), isolated `agent-system doctor --json`, and `git diff --check` all
PASS. Full isolated pytest passes **453 tests, 1 skipped in 18.15s**. A
`from agent_system import missing` fixture is rejected with exit 1. The
checker now handles guarded `__version__` bindings; the hook refuses partial
tracked staging and untracked analysis inputs.

Gate 2 remains **FAIL / pending**: the hook test covers only a failing partial
staging commit, not clean and ordinary failing commits required by the
contract; the approved three `.vscode` files remain blanket-ignored because
the narrow `.gitignore` exception is not yet applied; and live editor
diagnostics remain **UNVERIFIED**. Concurrent `CAPABILITY_MAP.md` and
`agent_system/metrics.py` edits are preserved and excluded from this task's
attribution.

## Final Gate 2 review (Generator sprint 3)

Focused hook coverage passes **9/9**, including clean, ordinary static-error,
partial-staging, and untracked-input commit probes. `.gitignore` now exposes
exactly the three approved editor files while re-ignoring other `.vscode`
contents; `git check-ignore` confirms deliverability. This is an approved
deliverability-only scope extension.

Code/static Gate 2: **PASS with explicit residuals**. Ruff, mypy, AST, pytest,
doctor, hook probes, and scope checks are green. The hook is opt-in
(`core.hooksPath` is unset); README documents activation and rollback, so
enforcement is not claimed until contributors opt in. No connected editor
session exists, so live diagnostics are **UNVERIFIED**, not passed. Overall
Gate 2 remains **PENDING editor access**. Concurrent `CAPABILITY_MAP.md` and
`agent_system/metrics.py` edits remain outside this task's attribution.

## Operational hook activation

Independent readback confirms `git config --local --get core.hooksPath` is
`.githooks`; `.githooks/pre-commit` is executable and no pre-existing
`.git/hooks/pre-commit` was replaced. This is reversible local operational
state, not a tracked deliverable. Rollback is
`git config --local --unset core.hooksPath`. Editor live diagnostics remain
unverified.

## Editor verification scope decision

The bounded editor plan is approved: use a temporary `/tmp` repository/probe,
temporary restored contents, an isolated VS Code `--user-data-dir` and
`--extensions-dir`, and a separate `--new-window`; do not touch the existing
automationFactory workspace. `ms-python.python` and
`ms-python.vscode-pylance` are already installed. Install only the
Gate-1-recommended `charliermarsh.ruff` extension in the isolated test
directory, then (after a successful probe) in the normal user extension
profile to make authoring lint actually available. No Python/runtime package
installation is authorized.

The evaluator must observe raw type and Ruff diagnostics appear, save/type-time
feedback, their clearing after correction, and format-on-save behavior without
repository churn. Until that probe and normal-profile installation occur,
live editor feedback remains **UNVERIFIED**.

## Optional-environment regression

An independent CI-like run of `.venv/bin/mypy --no-site-packages
--no-incremental agent_system/` found three errors in the optional
`agent_system/memory/embedder.py` boundary: missing `numpy`, `_np` redefinition,
and missing `fastembed`. This reopens the static Gate-2 subset until fixed.
The approved remedy is narrowly scoped to that module: suppress only measured
optional-import resolution there and remove the `_np` redefinition by alias
hygiene; no global missing-import suppression or mandatory dependency is
approved. The no-site-packages command must be rerun and pass before final
Gate-2 acceptance.

The surgical fix is independently verified: normal mypy and
`--no-site-packages --no-incremental` both pass all 47 files, and the embedder
Ruff check passes. I approve adding the no-site mypy command immediately
after normal mypy in the shared runner to prevent CI extras from masking this
boundary; no dependency or source-scope expansion is approved.

The isolated VS Code result shows trusted Python diagnostics: Ruff 2026.100.0
reports `F821`, Pylance 2026.4.1 reports the type mismatch and undefined name,
both clear after correction, and Ruff format-on-save changes `answer:int=1` to
`answer: int = 1`. Normal-profile Ruff 2026.100.0 is installed. The recorded
zero-millisecond values are query-time only, not edit latency; only
`settings.json` was copied to the probe. This passes the behavioral editor
test without claiming whole-repo Pylance parity with mypy.

## Final overall Gate 2 verdict

The exact shared command `.venv/bin/python scripts/check_static.py` was run
independently and **PASSed**: Ruff, normal mypy (47 files), no-site/non-
incremental mypy (47 files), compileall, and the bounded AST checker all
completed successfully. Dynamic import/export and optional-boundary warnings
remain explicitly reported as unverified. `git diff --check` passed.

With the raw isolated VS Code diagnostics/clearing/formatting evidence and
normal-profile Ruff installation independently confirmed, **HARD GATE 2:
PASS**, with residual limitations: dynamic/external API boundaries, optional
embedding parity beyond the no-site check, remote OS matrix execution, and
Pylance whole-repository parity are not claimed. The shared command requires
the activated `.venv`; bare system Python lacking mypy fails closed as
documented.

