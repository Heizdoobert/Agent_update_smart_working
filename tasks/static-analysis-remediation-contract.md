# Static-analysis remediation contract

Date: 2026-12-11. Role: Planner in a separate current agent context.
Current model provenance is not separately verified; earlier Luna model claims
belong to historical records. **HARD GATE 1: pending independent Evaluator review.**
This document does not authorize its own implementation.

## Retrieved evidence and confidence

The coordinator retrieved the repository-local memory store first with
`AGENT_SYSTEM_DB_DIR=/mnt/second_drive/Agent_system/.agent` and
`.venv/bin/agent-system memory search --query "static analysis shift-left gate policy" --top-k 3`,
then retrieved the policy record. The store contains the earlier completed
policy and retained rejection history. `.agent/agent_system.db` is distinct
from `.agent/memory.db` and both must be preserved.

| Source | Finding | Confidence |
|---|---|---|
| `pyproject.toml`, `.github/workflows/ci.yml` | Python >=3.14, strict mypy, Ruff E/F/W/I/UP, shared CI runner | High: current files |
| `.vscode/*`, `.githooks/pre-commit` | Existing authoring integration and fail-closed hook | High: current configuration; live behavior is historical evidence |
| `tasks/static-analysis-evaluation.md`, `tasks/editor-diagnostics-evidence.json` | Earlier independent gates and actual editor probes recorded | High as historical records; not a new reproduction |
| `scripts/check_static.py` and independent Evaluator temporary fixtures | Missing relative imported names, conditional/augmented `__all__`, and optional-runtime dependency classification can incorrectly pass | High: current code and reproduced probes |
| Existing memory policy | Earlier completion predates these newly reproduced false negatives | High as retrieved history; superseded for current acceptance |

## Scope and invariants

Restore the bounded static contract without changing application behavior,
public APIs, mandatory or optional dependency declarations, Python floor,
Ruff/mypy rules, hook activation, or editor configuration. No dependency
installation, suppression, broad formatting, source refactor, commit, or push.
Checker implementation must remain standard-library AST/path analysis and must
never import or execute analyzed modules.

Exact file allowlist by role:

| Role | Writable files |
|---|---|
| Planner | `tasks/static-analysis-remediation-contract.md` only |
| Generator | `scripts/check_static.py`, `tests/test_static_gate.py` only |
| Independent Evaluator | `tasks/static-analysis-remediation-evaluation.md` only |
| Coordinator report/knowledge | `tasks/static-analysis-report.md` (append current six-part remediation report and point its opening status to that addendum; preserve historical evidence); `.agent/agent_system.db` through memory index only |

Existing dirty/untracked work belongs to the user and must be preserved. No
`agent_system/` application module may change. Any expansion requires a new
independent contract review. Tests create disposable fixtures under `/tmp`.
The earlier `tasks/static-analysis-evaluation.md` remains unchanged; the new
independent evaluation belongs in the dedicated remediation evaluation file.

## Atomic changes

| Change | Rationale and blast radius | Expected diagnostic delta | Rollback |
|---|---|---|---|
| Consistent local `ImportFrom` resolution | Validate every imported name, including `from . import name`, mixed existing/missing aliases, and package-relative bases; fix `__init__` versus `__init__.py` mismatch. Tooling only. | Missing names exit 1; valid sibling/package exports remain exit 0 | Restore only this change's hunks from the pre-generation snapshot |
| Literal exports and visible uncertain writes | Evaluate literal list/tuple concatenation without execution; handle module-level annotated assignment and augmentation when statically supported. Conditional, computed, mutation-call, or other unsupported module-level writes must produce `unverified`, never silent success. Exclude writes inside functions/classes from module export bindings. | Literal missing exports exit 1; supported valid literals exit 0; unsupported writes exit 0 with explicit warning | Restore only this change's hunks |
| Narrow optional dependency boundary | Prevent test/mutation extras and blanket numpy handling from authorizing required imports in runtime modules. Permit only known optional embedder imports (`numpy`, `fastembed`) in `agent_system.memory.embedder`, visibly reported as unverified. Mandatory dependency declarations remain authoritative. Other optional imports must fail as undeclared mandatory imports unless a separately reviewed guard-analysis policy is added. | Unguarded optional/test-only imports elsewhere exit 1; known existing embedder remains clean with explicit warnings | Restore only this change's hunks |
| Regression fixtures | Exercise each actual bypass plus valid neighbors through the standalone CLI; preserve existing hook/checker tests. No implementation-mirroring tests. | New negative probes reject or warn as specified; existing suite remains green | Restore test hunks only |

The narrow embedder boundary is retained debt, owned by repository maintainer,
review due 2027-03-11. It must not exempt arbitrary modules or arbitrary imports.
Dependency distribution-to-import name mapping beyond current declarations
remains a documented limitation; do not add a speculative resolver.

## Gate 2 acceptance probes

Use actual subprocess CLI fixtures with a minimal package and project metadata.
Expected exit semantics remain 0 for no static errors (explicit dynamic warnings
allowed), 1 for policy violations, 2 for invalid configuration/checker failure.

1. Empty package plus `consumer.py: from . import missing` exits 1. A valid
   sibling import and a valid exported attribute each exit 0. Mixed valid and
   missing aliases exit 1. Relative imports inside a nested package barrel use
   the correct package base and reject missing symbols.
2. `__all__ = ["present"] + ["missing"]` rejects the missing binding (1);
   valid list/list and tuple/tuple literal concatenation pass (0). Annotation
   assignment and `__all__ += ["missing"]` either reject statically (1) or
   explicitly warn `unverified` (0), with no silent clean result. Conditional
   assignments and `__all__.append("missing")` likewise reject or warn.
   A computed expression remains explicitly unverified. A function-local
   `__all__` must not affect module exports.
3. A runtime module with `import pytest`, where pytest is declared only in
   `[project.optional-dependencies].test`, exits 1. An arbitrary runtime
   module with `import numpy` exits 1. Both `import` and `from` forms must obey
   the same classification. Existing optional embedder imports remain accepted
   only at the exact reviewed boundary and emit `unverified` warnings.
4. Existing unresolved import, cycle, missing export, conditional `__version__`,
   valid barrel, and actual Git hook regression tests retain expected behavior.
5. Shared runner passes with existing dynamic warnings visible:
   `.venv/bin/python scripts/check_static.py`. It runs Ruff, normal strict
   mypy, no-site/nonincremental mypy, compilation, and standalone AST checks.
6. `.venv/bin/pytest tests/test_static_gate.py -q` passes, then full isolated
   `AGENT_SYSTEM_DB_DIR=<unique /tmp path> AGENT_SYSTEM_NO_EMBED=1 .venv/bin/pytest tests/ -q`
   passes. `git diff --check` passes. New tooling file itself receives
   `.venv/bin/ruff check scripts/check_static.py` because the shared runner's
   existing lint scope is only `agent_system/ tests/`.

Evaluator independently records exact command results, fixture outcomes,
versions, file-scope review and HARD GATE 2 verdict. Rejection returns to the
separate Generator; the coordinator and Generator cannot approve themselves.
Existing live editor/hook evidence may be reused because their implementation
is unchanged, explicitly marked historical. Remote OS execution, whole-package
Pylance parity, dynamic imports/exports, and externally consumed unused APIs
remain unverified; none may be relabeled pass.

After independent acceptance, the coordinator updates the six-part report and
indexes the corrected policy, configs, resolved patterns, and retained limits
in the explicit local knowledge store, then retrieves the record. RAG Last is
required for completion. If Gate 2 rejects, store that rejection instead of
claiming completion.

## Amendment: mixed-alias import graph edges

Status: **pending independent Evaluator approval before generation**. During
Gate 2 probing, an additional deterministic static false negative was
reproduced: `agent_system/__init__.py` binds `value = 1` and imports `token`
from `.a`; `a.py` imports `child, value` from `agent_system`; `child.py`
exists. The checker selects the child-module edge and loses the base-package
edge for the attribute, so the real graph cycle is silently omitted.

This amendment adds no writable files: the Generator still changes only
`scripts/check_static.py` and `tests/test_static_gate.py`. Resolve each
`ImportFrom` alias separately for the graph. A submodule alias points to that
submodule; an alias resolved as a bound attribute points to the base module;
missing aliases remain rejected. Mixed alias lists retain both kinds of
edges. Do not add a base edge indiscriminately to every submodule import,
which would create false cycles for ordinary package-barrel imports.

Required disposable CLI regression probes:

- The reproduced mixed-alias fixture above exits 1 and includes an actionable
  `agent_system -> agent_system.a -> agent_system` cycle (rotation accepted).
- A corresponding acyclic mixed-alias fixture exits 0, demonstrating that
  valid attributes and sibling module imports remain supported.
- A child-only barrel import remains exit 0; no artificial package edge is
  introduced solely because its base package exists.

Blast radius is static graph construction and its tests only. Expected delta:
the missed cycle becomes a rejection, while the clean repository remains
accepted. Rollback restores only amendment-owned hunks to the approved
pre-amendment snapshot. No runtime, configuration, suppression, dependency,
editor, or hook changes are authorized. Under the independent Evaluator's
bounded verification decision, existing uninterrupted full-suite execution
finishes as a pre-amendment checkpoint. The final graph revision then requires
the entire checker/hook suite (including the new graph probes), exact shared
runner, tooling Ruff, diff check and file-scope review. This amendment refines
acceptance item 6 for this graph-only final change: no duplicate full-suite run
is required because application runtime is unchanged. The report must state
clearly that the full checkpoint preceded the final graph edit and must not
claim a full-suite run on the final graph revision. The independent Evaluator
records amended Gate 1 and Gate 2 decisions; this Planner does not self-approve.
