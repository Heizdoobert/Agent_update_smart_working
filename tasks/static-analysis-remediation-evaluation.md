# Independent remediation evaluation

Date: 2026-12-11. Role: separate current Evaluator context.
Earlier Luna provenance belongs to historical evidence; this review does not
claim that model identity or reproduce earlier editor probes.

## Current baseline findings

Read-only CLI fixtures in disposable `/tmp` packages reproduced the following
before remediation:

| Probe | Observed | Required |
|---|---|---|
| `consumer.py: from . import missing`, empty package | Exit 0, no warning | Exit 1 |
| Conditional `__all__ = ["missing"]` | Exit 0, no warning | Reject or explicitly unverified |
| `__all__ = []; __all__ += ["missing"]` | Exit 0, no warning | Reject or explicitly unverified |
| Literal concatenation containing missing export | Exit 0, computed warning | Static literal validation, exit 1 |
| Required runtime `import pytest`, pytest only test extra | Exit 0, no warning | Exit 1 |
| Arbitrary runtime `import numpy`, no dependency | Exit 0, optional warning | Exit 1 outside reviewed boundary |

Relevant implementation locations before remediation are
`scripts/check_static.py:90` (first top-level assignment only), `:157`
(skips symbol checks when ImportFrom.module is absent), `:160` (incorrect
`__init__` filename), and `:145`/`:178` (optional dependency classification).
These are actual contract violations, not merely dynamic-analysis limits.
Therefore the historical overall PASS is insufficient for current acceptance:
**current HARD GATE 2 is REOPENED / FAIL pending remediation.**

`git diff --check` exited 0. Local `core.hooksPath` is `.githooks`.
The shared runner has passed Ruff and normal mypy (47 files); remaining
commands and the isolated full suite are still running at this checkpoint.
The first suite attempt lacked `AGENT_SYSTEM_NO_EMBED=1` and was interrupted
(exit 130); it is not a completed test result. The replacement run uses
both `AGENT_SYSTEM_NO_EMBED=1` and a unique `/tmp` durable-state directory.

## Independent HARD GATE 1 review

Reviewed `tasks/static-analysis-remediation-contract.md` as submitted by the
separate Planner. **HARD GATE 1: PASS for the bounded remediation.**

The contract names exactly two Generator files (`scripts/check_static.py` and
`tests/test_static_gate.py`), prohibits application behavior/API/dependency
changes, retains deterministic CLI exits and standard-library-only analysis,
and specifies positive and negative subprocess probes for every reproduced
bypass. Literal concatenation must be statically checked; unsupported export
writes must be visible as unverified. Optional dependency authorization is
limited to the existing named embedder boundary, with owner/review date;
test-only extras cannot authorize required runtime imports elsewhere.

This is design approval only. The Generator cannot sign off its implementation.
Existing editor/hook evidence may be reused as historical evidence because
their implementation is outside this change; remote OS results and whole-repo
Pylance parity remain unverified. No package installation, suppressions,
application edits, commit or push is approved.

Gate 2 requires fresh independent checker probes, the shared gate, focused and
full isolated tests, tooling lint, and diff-scope checks after generation.

## Pre-generation command completion

The pre-remediation shared command completed with exit 0: Ruff, normal mypy
(47 files), no-site/nonincremental mypy (47 files), compileall, and AST checks.
Python 3.14.10, Ruff 0.17.6, mypy 2.4.1 and pytest 9.2.0 were observed.
This confirms the false negatives evade the existing green gate; it does not
supersede the rejection above. The replacement full-suite attempt also
progressed slowly and was interrupted before completion so fresh tests can
target the generated revision; no new full-suite pass is claimed.

## Generated revision review and independent probes

The Generator changed only its approved checker and regression-test files.
Application modules, dependencies, Ruff/mypy policy, editor files and hook
implementation are unchanged by this remediation. The clarified Coordinator
report scope (append current results, preserve history) is independently
accepted as documentation-only scope; it does not authorize application edits.

Independent tooling/test Ruff and `git diff --check` exit 0. Final reviewed
SHA-256 digests are:

- `scripts/check_static.py`: `a042f1e98e20e11c609f7bc909397a02b9c4f9fb98c098292ebea9036d9b5716`
- `tests/test_static_gate.py`: `51e0b80920cc259aa17de4e7b2b232c8010b7c31a6013d784b243450d69d70f6`

Fifteen independent CLI fixtures (separate from Generator tests) passed all
expected statuses and warning requirements:

| Fixture | Exit | Visible unverified warning |
|---|---:|---|
| Missing relative attribute | 1 | No |
| Mixed present/missing relative attributes | 1 | No |
| Valid relative attribute and sibling module | 0 | No |
| Missing nested barrel re-export | 1 | No |
| Valid nested barrel re-export | 0 | No |
| Literal concatenation with missing export | 1 | No |
| Valid tuple literal concatenation | 0 | No |
| Conditional export assignment | 0 | Yes |
| Augmented missing export | 1 | No |
| Annotated missing export | 1 | No |
| Export mutation call | 0 | Yes |
| Function-local exports ignored | 0 | No |
| Required runtime import from test-only pytest extra | 1 | No |
| Arbitrary runtime numpy import | 1 | No |
| Exact embedder numpy/fastembed boundary | 0 | Yes |

The Generator's initial focused run exposed two pre-existing hook fixture
failures: invoking pytest by venv path does not activate PATH, so bare Python
in actual hook subprocesses resolved to an interpreter without mypy. The
Evaluator independently approved the within-scope fixture correction: retain
stub-tool precedence, then prepend the invoking interpreter's directory to
the hook environment. Production hook behavior is unchanged; documented venv
activation remains necessary. The final independent full suite exercises all
33 focused cases; a duplicate independent focused invocation is unnecessary.

The next focused run exposed an outdated negative-hook assertion requiring
the AST message even though no-site mypy correctly rejected that missing
import first. The independent Evaluator approved accepting either diagnostic
while still requiring the exact missing module and nonzero exit. Because the
first independent generated-revision full run had already collected the old
assertion, it was interrupted (exit 130, no observed failures) and will be
replaced by a final run. Tooling/test Ruff and diff checks passed again after
this assertion-only correction; the checker digest is unchanged.

Historical editor evidence is explicitly reused, not reproduced live here.
The current settings hash equals the recorded isolated VS Code probe hash
`9400657ddfa1ca9a4a9766915d506e0f2adafc36b253e8f10cc568fa52d73deb`.
The executable Git hook remains activated at `.githooks`; fresh full-suite
hook probes verify its behavior in disposable repositories.

At this checkpoint, the shared runner and independent full suite are still
running. **HARD GATE 2 remains PENDING completed verification.**

## Additional graph finding and amended Gate 1

An additional independent fixture reproduced a missed cycle: package
`__init__.py` binds `value` and imports `token` from `.a`; `a.py` imports
`child, value` from the package, with `child.py` present. The current
`_local_targets` keeps only the child-module edge, omitting the bound-attribute
edge back to the package. The CLI exits 0 without warnings. This prevents
unqualified acceptance of static cycle detection, even though the initial
15 remediation probes pass.

Reviewed the separate Planner's final mixed-alias graph amendment.
**Amended HARD GATE 1: PASS.** The same two-file Generator scope is retained;
per-alias graph edges and three concrete positive/negative regression probes
are sufficient for this additional defect. No indiscriminate parent-package
edge is authorized, avoiding artificial barrel cycles.

The verification refinement is independently accepted: the currently running
full suite completes uninterrupted as a pre-amendment checkpoint, followed
by the entire final checker/hook suite, external graph probes, exact shared
runner, tooling Ruff and scope/whitespace checks. Application runtime remains
unchanged, so a duplicate full-suite invocation after this graph-only change
would add no material coverage beyond those focused checks. Final reporting
must explicitly distinguish that checkpoint from tests on the final graph
revision. Gate 2 remains pending both completed checkpoints and final checks.

## Completed full pre-amendment checkpoint

Exact command:

```text
AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=/tmp/agent-system-static-final-frozen-evaluator-20261211 .venv/bin/python -u -m pytest tests/ -v --durations=10
```

**Exit 0: 499 passed, 1 skipped, 500 collected, in 282.72 seconds.**
All 33 checker/hook cases passed, including clean/error/partial/untracked
actual Git-hook probes. The slowest case was packaging's recursive filesystem
traversal (48.16 seconds); CLI/stdio subprocess tests account for other delays.
The current tree includes concurrent added tests, so earlier historical totals
must not be presented as the current count.

This result was obtained before any graph-amendment edit, against checker
`a042f1e98e20e11c609f7bc909397a02b9c4f9fb98c098292ebea9036d9b5716`
and tests `51e0b80920cc259aa17de4e7b2b232c8010b7c31a6013d784b243450d69d70f6`.
The separate Generator is now released for the approved graph amendment;
Gate 2 remains pending final checker/hook tests and shared static verification.

## Final amended revision: independent HARD GATE 2

The final graph implementation resolves aliases individually and retains a
base-module edge for an attribute even when another alias targets a child
module. The separate Generator's changes stay within the two approved files;
no application module, package dependency, rule suppression, editor setting,
or production-hook change is part of this remediation.

Final reviewed SHA-256 digests:

- `scripts/check_static.py`: `25567a82f1f2b7c004e02ee772f06925b61a2079dae29588ad8cee7d767ce01b`
- `tests/test_static_gate.py`: `6365de0474484dc466e8477dde1d989a242f924797de1bed361e48b65eed00e6`

| Final check | Independently measured result |
|---|---|
| `.venv/bin/python -u scripts/check_static.py` | Exit 0: Ruff, normal strict mypy (47 files), no-site/nonincremental mypy (47 files), compileall and AST gate pass |
| `.venv/bin/ruff check scripts/check_static.py tests/test_static_gate.py` | Exit 0 |
| Isolated final `pytest tests/test_static_gate.py -q` | Exit 0: **36 passed in 57.31 seconds** |
| External missed mixed-alias cycle fixture | Exit 1 with `agent_system -> agent_system.a -> agent_system` |
| External acyclic mixed-alias fixture | Exit 0, no warning |
| External child-only barrel fixture | Exit 0, no warning or artificial cycle |
| `git diff --check` | Exit 0 |
| Editor/hook implementation continuity | Editor settings hash matches historical live probe; executable hook remains activated at `.githooks` |

The focused test command uses `AGENT_SYSTEM_NO_EMBED=1` and
`AGENT_SYSTEM_DB_DIR=/tmp/agent-system-static-final-graph-evaluator-20261211`.
It covers all original checker/hook tests plus the new graph regressions.
The shared gate still visibly reports dynamic and exact optional embedder
boundaries as unverified, including both numpy and fastembed.

**HARD GATE 2: PASS for the approved bounded static-analysis remediation.**
This is an independent Evaluator decision after separate Planner and Generator
contexts; it is not Generator or Coordinator self-approval.

Verification is deliberately precise: the completed full-suite checkpoint was
**499 passed, 1 skipped before the final graph-only edit**. The final graph
revision has fresh **36/36 checker/hook tests**, external graph probes and the
entire shared static gate; a final-revision full-suite invocation is not
claimed. This follows the independently approved verification amendment.

Residuals remain explicit: dynamic imports/computed exports, external consumer
usage of public exports, dependency distribution/import-name mapping, complete
optional embedding-runtime parity, remote macOS/Windows CI, numeric edit
latency and whole-repository Pylance parity are unverified. Live editor evidence
is historical and unchanged, not newly observed in this review. No commit,
push, package installation or unrelated worktree cleanup was performed.
Coordinator RAG Last indexing and retrieval remain necessary to close the task.
