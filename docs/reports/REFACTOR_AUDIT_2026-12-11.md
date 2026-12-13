# Refactor Audit — structure, types, dead code, deprecations, patterns (2026-12-11)

Branch: `refactor/audit-structure-types` (from `806268c`). Behavior-preserving refactor only.

## 1. Executive Summary

**Scope.** Structure (module boundaries, god modules), typing (mypy strict, casts, protocols, egress shapes), dead code and duplication, deprecated APIs, and pattern hygiene. Out of scope: plugin hook bus, distillation, reasoning graph, doctor raw SQLite, LLM patcher, metrics split, broad `except` clauses.

**Verdict: PASS-WITH-NOTES.** Refactor is behavior-preserving on every checked surface: the advertised MCP tool schema is byte-identical, CLI help output is identical for every subcommand, and the full test suite is green (651 passed, 1 skipped, up from 649 at baseline; the +2 are new tests). The static gate passes on every commit.

**Top risks (details in section 6):**
1. Accepted output changes: wizard template text, uninstalled-tree version fallback, root reports moved to `docs/reports/` (external links to old root paths break).
2. `tool_count` reports the CLI subcommand count (12), which is not the MCP tool count (15). Docs and a pinning test added on `fix/audit-open-items`; value/label change still needs a user decision (section 6).
3. `reflection/llm_patcher.py` hardening (section 8): the AST check is a heuristic, not a security boundary. LLM-accepted output is untrusted and flagged `llm_patched` / `requires_review`. Known validator gaps remain by decision.
4. Import-time names dropped from some modules (not public API, but any external `from module import <incidental name>` breaks).

## 2. Findings Register

Planner severities are not recorded in this repository, so the Severity column is left as `—`. Evidence references are to the baseline `806268c` unless noted.

| ID | Category | Severity | Evidence | Fix | Status |
|----|----------|----------|----------|-----|--------|
| F-01 | Structure | — | `mcp/tools.py` held all handlers plus schema (769 lines) | Domain mixins in `mcp/handlers/*` over `HandlerBase`; `_tool_` getattr dispatch kept | DONE (`4b207ae`) |
| F-02 | Structure | — | `cli/main.py` held all `cmd_*` (843 lines) | `cli/commands/*.py`; `main.py` re-exports | DONE (`356e465`) |
| F-03a | Structure | — | `memory/semantic.py` polarity guards inline | `memory/polarity.py`; re-export | DONE (`be27c9c`) |
| F-03b | Structure | — | `memory/semantic.py` inline BM25 fallback | `memory/bm25.py`; re-export | DONE (`674394b`) |
| F-04 | Duplication | — | Path whitelist in `sdk/registry.py` and `skills/registry.py`; tokenizer; RRF_K twice | `core/paths.py`, `core/retrieval.py` | DONE (`89abe79`) |
| F-05 | Out of scope | — | Plugin hook bus | — | OUT-OF-SCOPE |
| F-06 | Out of scope | — | `distillation/` | — | OUT-OF-SCOPE |
| F-07 | Out of scope | — | `reasoning/graph.py` | — | OUT-OF-SCOPE |
| F-08 | Types / dead code | — | `clear_skill_cache` used only by tests | Kept: its public import path `agent_system.mcp.tools` must survive; now in `mcp/handlers/context.py` | SKIPPED |
| F-09 | Types | — | `Any`-typed embedder params | `EmbedderProtocol` used in `skills/registry.py` and `mcp/handlers/context.py` | DONE (`710c366`) |
| F-10 | Patterns | — | (planner item, no change planned) | — | ACCEPTED |
| F-11 | Patterns | — | (planner item, no change planned) | — | ACCEPTED |
| F-12 | Types | — | Untyped handler lookup in `dispatch` | `Callable[[dict[str, Any]], object]`; return-shape test `tests/test_mcp_handler_types.py` | DONE (`69cb1ab`) |
| F-13 | Types | — | Embedder protocol missing | `core/contracts.EmbedderProtocol` | DONE (`710c366`) |
| F-14 | Types | — | Protocols not checked against concrete transition model | Type-only conformance check in `reasoning/transition.py` | DONE (`587a11f`) |
| F-15 | Types | — | 4 casts | 2 removed (`cddfbac`, `710c366`); 2 kept with reasons (section 6) | DONE (partial by design) |
| F-16 | Types | — | Untyped egress dicts | TypedDicts: `RecoveryRecipe`, `DoctorCheck`/`DoctorReport`, `RuntimeSnapshot`, `ContextPrepareResult`/`ContextPrepareError`. `session.get_token_accounting` skipped: stored JSON key set not guaranteed on read | DONE (`c90e859`) |
| F-17 | Patterns | — | (planner item, no change planned) | — | ACCEPTED |
| F-18 | Patterns | — | (planner item, no change planned) | — | ACCEPTED |
| F-19 | Deprecation | — | `typing.List` in wizard-generated plugin template | Builtin `list[...]`; template text changes (accepted output change) | DONE (`9eed2aa`) |
| F-20 | Patterns | — | (planner item, no change planned) | — | ACCEPTED |
| F-21 | Portability | — | PEP 758 unparenthesized `except A, B:` in 3 places; fails `compileall` on 3.11 | Parenthesized | DONE (`a4a3577`) |
| F-22 | Patterns | — | (planner item, no change planned) | — | ACCEPTED |
| F-23 | Out of scope | — | Doctor raw SQLite | — | OUT-OF-SCOPE |
| F-24 | Security follow-up | — | `reflection/llm_patcher.py` (see section 8) | Heuristic check plus untrusted-output marking | DONE (`140bab6`..`6adffc2`, section 8) |
| F-25 | Duplication | — | `is_goal` closure duplicated in CLI and MCP | `reasoning/transition.goal_predicate` | DONE (`89abe79`) |
| F-26 | Docs / labels | — | `tool_count(12)` hard-coded in CLI metrics | Derived from parser subcommands (`0941654`, revised via `tool_surface` default; reviewer R1 `976a802`) | DONE |
| F-27 | Docs | — | `metrics.py` docstring listed a source the code never reads | Docstring corrected | DONE (`6989faf`) |
| F-28 | Docs | — | Dashboard tiles that always report `no_data` undocumented | Documented in `cmd_metrics` | DONE (`6989faf`) |
| F-29 | Version / docs | — | Fallback `__version__` 0.5.0+dev vs pyproject 0.5.1; stale test count in `.agent/rules.md` | Fallback to `0.5.1+dev`; rules refreshed (`ecd67a7`, `e232102`, final `651 passed`) | DONE |
| F-30 | Repo hygiene | — | Generated reports at repo root | `git mv` into `docs/reports/` | DONE (`1f81ccd`) |
| F-31 | Patterns | — | (planner item, no change planned) | — | ACCEPTED |
| F-32 | Out of scope | — | Metrics split | — | OUT-OF-SCOPE |

## 3. Refactor Plan (commit list, `806268c..HEAD`)

Rollback for any row is `git revert <sha>` on this branch (each commit is independent except where noted in the blast-radius column).

| # | SHA | Item | Rationale | Blast radius | Rollback |
|---|-----|------|-----------|--------------|----------|
| 1 | `a4a3577` | F-21 | Portability: PEP 758 excepts fail on 3.11 tooling | 3 except clauses, no semantic change | `git revert a4a3577` |
| 2 | `be27c9c` | F-03a | Split polarity guards out of semantic store | `memory/semantic.py` re-exports; monkeypatch target kept | `git revert be27c9c` |
| 3 | `674394b` | F-03b | Split BM25 fallback out of semantic store | `PurePythonBM25` re-exported | `git revert 674394b` |
| 4 | `89abe79` | F-04, F-25 | Remove duplicated helpers | Path check, tokenizer, RRF_K, goal predicate | `git revert 89abe79` |
| 5 | `4b207ae` | F-01 | Break up MCP tools god module | MCP dispatch; schema verified byte-identical | `git revert 4b207ae` |
| 6 | `356e465` | F-02 | Break up CLI god module | CLI command modules; entry point unchanged | `git revert 356e465` |
| 7 | `710c366` | F-13, F-09, F-15 (part) | Protocol for embedder; typed skill cache | Skill search typing; cache value type; drops unused hit counter | `git revert 710c366` |
| 8 | `69cb1ab` | F-12 | Typed dispatch lookup; handler return-shape test | Type-only plus new test | `git revert 69cb1ab` |
| 9 | `c90e859` | F-16 | TypedDicts for fixed egress shapes | Annotation-only; context payload size measured on same keys | `git revert c90e859` |
| 10 | `587a11f` | F-14 | Static protocol conformance | Type-only | `git revert 587a11f` |
| 11 | `cddfbac` | F-15 (part) | Declared plugin instance type replaces a cast | Annotation-only | `git revert cddfbac` |
| 12 | `9eed2aa` | F-19 | Builtin `list` in generated template | Generated plugin.py text changes (accepted) | `git revert 9eed2aa` |
| 13 | `0941654` | F-26 | Derive `tool_count` from parser | Metrics value stays 12; parser default `tool_surface` | `git revert 0941654` (also revert `976a802` if reverting the reader) |
| 14 | `1f81ccd` | F-30 | Move generated reports to `docs/reports/` | Repo layout; external links to old root paths break | `git revert 1f81ccd` |
| 15 | `6989faf` | F-27, F-28 | Docs corrections | Docstring and comment only | `git revert 6989faf` |
| 16 | `ecd67a7` | F-29 | Version fallback and rules refresh | Fallback string only when metadata is missing | `git revert ecd67a7` |
| 17 | `976a802` | R1 (review) | Remove dead `getattr` fallback in `cmd_metrics`; add test | Test added; reader uses `args.tool_surface` | `git revert 976a802` |
| 18 | `e232102` | nit (review) | Rules header date | Docs only | `git revert e232102` |
| 19 | `d06f6f9` | M4 (review) | Protocol import under `TYPE_CHECKING` | Type-only | `git revert d06f6f9` |
| 20 | `6dc4797` | docs | Rules test count to 651 | Docs only | `git revert 6dc4797` |
| 21 | this commit (see `git log -1`) | docs | This report | Docs only | `git revert` of that commit |

## 4. Verification Matrix

| Check | Before (`806268c`) | After | Status |
|-------|--------------------|-------|--------|
| ruff (`check agent_system tests`) | 0 errors | 0 errors | PASS |
| mypy strict | 0 errors, 47 files | 0 errors, 67 files | PASS |
| AST gate warnings (`check_static.py`) | 14 | 14 | PASS (unchanged, all "dynamic getattr / optional dependency boundary unverified") |
| `compileall` Python 3.14 | pass | pass | PASS |
| `compileall` Python 3.11 | FAIL (3 PEP 758 excepts) | pass | PASS (fixed by F-21) |
| pytest | 649 passed, 1 skipped (~1 s per targeted run; full ~30 s) | 651 passed, 1 skipped (full run ~27–32 s) | PASS (+2 new tests) |
| `TOOLS_SCHEMA` JSON | — | byte-identical to baseline (`json.dumps`, same key order) | PASS |
| CLI `--help` and per-subcommand help | — | identical for `--help`, doctor, install, init, plan, critic, reflect, memory, skill, session, scan, mcp, metrics | PASS |
| Function bodies, AST-hash compare by name | 326 functions | 305 identical bodies matched; 21 changed or new (reviewed as equivalent; see list below) | PASS-WITH-REVIEW |
| Test-file changes | — | additions only (`tests/test_mcp_handler_types.py`, one test appended to `tests/test_metrics.py`); no assertion removed or loosened | PASS |
| Ignores / casts added | — | none (`type: ignore`, `noqa`, `cast` count unchanged or lower) | PASS |

The 21 changed bodies (by name): `_cached_vector`, `_get`, `_get_skill_registry`, `_is_path_whitelisted`, `_keyword_rank`, `_tokenize`, `_tool_agent_context_prepare`, `_tool_agent_plan`, `build_parser`, `cmd_metrics`, `cmd_plan`, `dispatch`, `is_goal`, `load_plugin`, `lookup_recipe`, `run`, `search_skills`. Each change is an annotation, an import-path change, a delegation to a shared helper, a TypedDict return annotation, or the `tool_surface` / `goal_predicate` substitutions. The 21-body review was performed by the independent Evaluator; the AST comparison above was re-run for this report.

## 5. Deprecation Map

- No deprecated stdlib APIs found. An import walk under `-W error::DeprecationWarning` was reported clean by the Evaluator.
- Only two deprecation-adjacent items were changed:
  - PEP 758 unparenthesized `except A, B:` clauses were parenthesized for portability (F-21).
  - `typing.List` in the wizard-generated template was replaced by builtin `list[...]` (F-19). `tests/test_sdk_e2e.py` still uses `typing.List` in its own fixture code; that is test code, not template text, and was left alone.

## 6. Residual Risks and Follow-ups

**Accepted output changes**
- Wizard-generated `plugin.py` text now uses `list[...]` and no longer imports `typing.List`. Behavior is identical on Python 3.14.
- `agent_system.__version__` fallback is `0.5.1+dev` in trees without installed metadata (was `0.5.0+dev`).
- Generated reports moved to `docs/reports/`. External links to root `eval.md` and `AUDIT_PLAN.md` break. Historical mentions in `CHANGELOG.md` and `tasks/todo.md` were not rewritten.

**Dropped incidental names (not public API)**
- Some module-level names that were only incidental imports are no longer present in `agent_system.cli.main`, `agent_system.mcp.tools`, `agent_system.memory.semantic`, and `agent_system.skills.registry`. The documented public names are all preserved. Any code that imported incidental names such as `flow` or `SemanticMemory` from `agent_system.mcp.tools` must import them from their home module.

**Casts kept (deliberate)**
- `sdk/registry.py` `trigger_critic_report`: `cast("CriticReport", result)`. The value is the output of plugin pipe hooks. `isinstance` narrowing would change behavior when a plugin returns a non-`CriticReport` value.
- `skills/registry.py` tag parsing: `cast("list[str]", raw_tags)`. `isinstance` cannot narrow element types of `list[Any]`.

**Kept by decision**
- F-08: `clear_skill_cache` stays in production (`mcp/handlers/context.py`, re-exported). Its public import path must survive, and tests depend on it.
- F-16 `session.get_token_accounting`: not typed as a TypedDict, because the stored JSON key set is not guaranteed on read.

**Labeling mismatch (docs fixed 2026-12-13; value decision open)**
- `tool_count` in CLI metrics reports the number of CLI subcommands (12). The MCP surface exposes 15 tools (`TOOLS_SCHEMA`).
- Fixed: the `tool_count` docstring states it is the CLI subcommand count; `tests/test_metrics.py::test_tool_count_pins_cli_and_mcp_surfaces_separately` pins 12 (CLI) and 15 (MCP).
- **Decision needed:** the thresholds (<15 safe, >30 prune) and the action text describe exposed MCP tools. Options: (a) feed `len(TOOLS_SCHEMA)` into the metric (value changes 12 to 15, JSON output changes); (b) rename the metric to `cli_subcommand_count` (JSON key changes); (c) keep as is. Not changed without that decision.

**`reflection/llm_patcher.py` (follow-up in section 8)**
- The AST validator is a best-effort heuristic and is not a security boundary. The four known gaps (name rebinding, argument flow, import-time reach, decorators) were closed on 2026-12-13 by user decision; see the 2026-12-13 section below.
- Mitigated: LLM-accepted output is flagged `llm_patched` and `requires_review` on CLI and MCP; the CLI prints a stderr warning.
- Mitigated: child runs in an empty scratch cwd, uses an env allowlist, requires an absolute binary path, and makes at most one model call per patcher instance.
- Fixed 2026-12-13 (user decision): cross-run spend cap of 0.40 USD. Ledger `$AGENT_SYSTEM_DB_DIR/llm_patch_spend.json` (default `~/.agent_system`), see the 2026-12-13 section below.
- Fixed 2026-12-13: the module docstring claimed API keys are not forwarded; the child does receive `ANTHROPIC_*` and `CLAUDE_*` on purpose (needed to authenticate). Docs corrected to match behavior; `test_child_env_is_allowlisted` pins it.

**Test-suite issue (main checkout, not this branch)**
- The user's uncommitted deep-fuzz test `test_seeded_fuzz[mcp]` hangs on case 21 in the main checkout. This branch does not contain that test.

**Toolchain conflict**
- CLAUDE.md specifies Python 3.11 for tooling; the repository floor is Python 3.14. Tooling and the static gate run on the 3.14 venv. The 3.11 `compileall` check now passes for `agent_system/`.

**Tooling note**
- `scripts/check_static.py` exits 2 with `No such file or directory: 'mypy'` when `.venv/bin` is not on `PATH`. This is a tooling error, not a gate failure.

## 7. RAG Record

Recorded to the agent-system memory after the branch was verified:
- Recipe `refactor-audit-mixin-split`: how the MCP dispatcher was split into domain mixins over `HandlerBase` while keeping getattr `_tool_` dispatch and re-exports, and how it was verified (schema byte-compare, CLI help diff, AST body-hash compare).
- Recipe `static-gate-path-mypy`: `check_static.py` exit 2 with "No such file: mypy" means the venv `bin` is not on `PATH`. It is not a gate failure.
- Recorded and indexed through `agent-system memory recipe-record` and `agent-system memory index` (outputs in the hand-off message).

## 8. llm_patcher security hardening (follow-up)

Scope: `agent_system/reflection/llm_patcher.py`, `reflection/reflector.py`, CLI `reflect`, MCP `agent_reflect`, and their tests. Commits `140bab6..6adffc2` (11 commits, including superseded intermediate commits).

**Fixed findings**
- Model output could add imports or calls and was accepted. Now: exact-call allowlist via AST dump, new-import rejection, non-dotted callee rejection, and rejection of dangerous names and new dunder attributes (`dd3443a`, `53c3153`).
- Attribute or subscript assignments rooted in imported names could rebind module functions. Now rejected (`dd3443a`).
- Child process inherited the caller's project settings. Now runs in an empty `tempfile.TemporaryDirectory` cwd (`140bab6`).
- Full parent environment was forwarded. Now an allowlist of names and prefixes (`140bab6`); tests cover that secrets are dropped and proxy and API variables are kept.
- `claude.real` path and `NO_SANDBOX` injection removed. A relative binary path is refused (`dd3443a`).
- JSON parse failures and non-zero exits were silent. Now logged by exit status only; the output is never logged (`dd3443a`, `53c3153`).
- Unparseable original was sent to the model. Now parsed first; no model call or binary lookup happens for it (`fa71863`).
- No per-run spend cap. Now at most one model call per `ClaudePatcher` instance (`18102eb`; the reflect path builds one patcher per run). Tests: `test_one_model_call_per_reflect_run`, `test_second_patch_call_on_same_patcher_is_capped`.
- Output was trusted. Now LLM-accepted output sets `ReflectionResult.llm_patched` and `requires_review`; CLI prints `LLM-patched output: review before use` to stderr; JSON and MCP payloads gain `llm_patched` and `requires_review` (`0da0520`).

**Decision: untrusted output**
- The AST validator in `_accept` is a best-effort heuristic and not a security boundary. Output that passes it is treated as untrusted: flagged, warned, and to be reviewed before use. Still in force after 2026-12-13.
- **Reversed 2026-12-13:** the earlier "do not extend the heuristic" decision is withdrawn by the user. The validator was extended for the four gaps below.

**Former known gaps (closed 2026-12-13; pinned by `test_gap_*` in `tests/test_llm_patcher.py`)**
- Name rebinding of an imported callable (`run = os.system`): rejected, a new binding of an import name or a new assignment whose value is rooted in an import.
- Argument flow: a new binding of a name read by any call's arguments is rejected.
- Import-time reach: call comparison is by multiplicity, so a duplicated call is rejected.
- Decorators: a new decorator is rejected.
- Still not detected: changes to an existing object's state through an unchanged call, and walrus/comprehension bindings outside the statement forms listed in the module docstring.

**Tests**
- Full suite: 688 passed, 1 skipped, 0 xfailed (was 676 passed, 1 skipped, 4 xfailed before `0da0520`; the four xfail cases were later converted to `test_known_gap_*`, and on 2026-12-13 to `test_gap_*` detection tests). Baseline `806268c`: 649 passed, 1 skipped.
- New provenance tests: rule-only fixes are not flagged (CLI and MCP); LLM-accepted fixes are flagged on both CLI and MCP paths. All use a fake `claude` via `AGENT_SYSTEM_CLAUDE` and `AGENT_SYSTEM_DB_DIR` isolation. The real `claude` binary is never called.
- `check_static.py`: exit 0, 14 warnings (unchanged).

**Residual risks**
- The heuristic can be bypassed; reviewers must treat `requires_review` output as untrusted.
- Cross-run spend ledger is local and file-based. Deleting the ledger resets the total; a corrupt ledger fails closed.

## 9. Open items closed (branch `fix/audit-open-items`, 2026-12-13)

- Item 1 (`tool_count` label): docs corrected and a test pins CLI 12 and MCP 15. Metric value and JSON key unchanged, pending the decision in section 6.
- Item 2 (llm_patcher): the false env-forwarding claim in the docs was fixed (behavior unchanged). Later the same day, on user decision: the cross-run spend cap and the four validator gaps were closed (see below).
- Baseline on this branch: 688 passed, 1 skipped (the 651 figure above predates the section 8 commits).

## 10. 2026-12-13 user decisions implemented

- **Item 1 (`tool_count`):** user chose option (c), keep as is. No change beyond the docstring and pin test from `a04ee35`.
- **Cross-run spend cap, 0.40 USD:** `SPEND_CAP_USD` in `agent_system/reflection/llm_patcher.py`, not overridable (no config mechanism exists). Ledger `$AGENT_SYSTEM_DB_DIR/llm_patch_spend.json`, default `~/.agent_system/` (same convention as `storage/sqlite_store.py`), with `.lock` sidecar. Each call reserves `max_usd` (0.20) before it runs, then settles to the reported `total_cost_usd`. Missing ledger = zero spend. Corrupt, invalid, or unwritable ledger = refuse the model call (fail closed, logged). Per-instance cap unchanged. POSIX-only (`fcntl`).
- **Validator gaps closed:** `_accept` now checks multiplicity of calls (module-level reach), new decorators, new bindings of imported names, new aliases of imported names, and new bindings read by call arguments (argument flow). Each rule is pinned by a `test_gap_*` test that asserts the specific rejection reason.
