# Independent Evaluator — deep testing

## Gate 1 verdict: PASS (contract approval only)

Reviewed `plan.md`, `contract.md`, `todo.md`, `baseline.md`, `.agent/rules.md`, `docs/THREE-AGENT-HARNESS.md`, `pyproject.toml`, `.github/workflows/ci.yml`, existing property/fuzz/integration tests, and current Git status. The user's “Implement the plan” instruction authorizes implementation. This verdict approves the bounded test plan and the task-specific edit allowlist; it is **not** a claim that the six test layers, mutation targets, or Gate 2 have passed. The Generator may begin only the named Task 2–10 slices. Any product source change, new dependency, CI change, or `pyproject.toml` mutation config change requires the separate review specified in the contract.

The approved allowlist is the named test files in each `todo.md` task, a proposed/reviewed helper under `tests/` if needed, `tests/fuzz_corpus/` for versioned seeds/reproducers, and `tasks/deep-testing/` for evidence/report files. `pyproject.toml` is conditional on separate review and is not approved for immediate editing. Do not modify the already dirty `MUTATION_REPORT.md` or `tests/test_scanner_mutation_killers.py`; do not overwrite concurrent `tests/test_mcts_mutation_killers.py` or `pyproject.toml` edits. This review does not approve staging or committing unrelated work.

## Independent checks and limitations

- `git diff --check` exited 0. My `.venv/bin/python scripts/check_static.py` rerun exited 0: Ruff clean, mypy clean for 47 source files, no-site mypy clean, compileall clean. The baseline's earlier F401 failure in the concurrently created MCTS test was real at capture time, but no longer reproduces after that file changed. Its SHA-256 is now `6988481c02e556e52e0407f0e60985c32d7328174c3e041663da4afc28846412`, versus baseline `1681e7702370fd8400672af77c5b84b09841c1620786a24f1280a199430e0c5c`.
- The other frozen SHA-256 values still match the baseline at this review: `pyproject.toml` `17a09ce60b12e532564c4db5fa3ca6ffcfa279884c835acf281657c24eba7083`, `MUTATION_REPORT.md` `8143f3d53913ab23204539c2090339328ba10f6215de8b3ee6c5cc8ee07183bb`, and `tests/test_scanner_mutation_killers.py` `9b227bf2d1d688dab36e1de50465dfff0e835629ea1b6f67983156ea951cc74d`.
- The Planner's isolated baseline reports 660 passed, 1 skipped, 1 deselected; I did not rerun that full suite for Gate 1. The source-writing fuzz case was run in a disposable copy. The baseline is a historical snapshot, not a live Gate 2 pass. The Generator must capture a fresh status/hash and resolve concurrent file ownership before each slice.
- The historical dirty mutation report has inconsistent survivor counts and covers only ten modules. No historical number is accepted as the new mutation result. The contract correctly assigns every production Python file to a target or explicit zero-mutant/capability disposition.

## Gate 2 acceptance checks

I will independently inspect test oracles against production logic, require a test-owned transition oracle and a disposable injected-defect shrink proof, verify corpus replay before generated fuzz cases, and inspect a process-timeout negative probe. Each named fuzz target needs all corpus cases plus at least 100 new cases, hard per-case/batch/group limits, and saved seed/input for failure. An exhausted budget is incomplete.

Real SQLite lock contention, FTS5, filesystem and subprocess/stdio boundaries must be exercised or marked as measured capability gaps, including the Windows pipe path. Mutation evidence must prove tests import the mutated source, enumerate exact module mutant IDs or a reviewed focused copy, separate valid kills/survivors from timeout/crash/untested outcomes, and leave unapproved equivalent mutants as survivors. I will not pass a module below its target or a partial campaign as complete. Three fresh nonmutation runs, source status, skips, cross-OS evidence and the seven-part report are required before a Gate 2 verdict. Any unresolved cross-OS leg remains explicitly unverified.

## Gate 2 review log and verdict: BLOCKED / NOT ACCEPTED

- Independently reran the first focused slice (independent A* reference, real SQLite lock, MCP fuzz source-write removal): **3 passed in 2.98 s**. The first lock test had a scheduler race; Generator revised it to release the owner only after observing actual contention.
- Independently reran revised real-lock, four corpus replay, and timeout probe checks: **6 passed in 6.01 s**. I reviewed corrections for replay-before-generation, saved failure cases, per-case/batch/group deadlines and unreachable graph inputs. These focused results do not establish 100 generated cases per target or three-run stability.
- Generator reported an initial generated graph case 9 timeout at the 2-second child deadline; the exact case and a later 100-case graph run passed. This remains a flake until repeated runs and scheduling evidence resolve it. A portable timeout-probe return-code assertion was subsequently corrected in source; Windows execution remains unverified.
- I inspected the disposable-copy injected truncator defect: it reverses one byte comparison, Hypothesis finds minimal `"é"`, and the test asserts the loaded module path is the copied source. My independent two-test rerun of this proof and the revised timeout probe made no output for over 100 seconds while a full run competed for host resources; I stopped it (exit 130). **Incomplete**, no pass claimed.
- Generator's first full-suite attempt showed three failure marks by about 20%, then was stopped (exit 130) without node IDs due quiet output. A serial fail-fast rerun also stalled before output. A bounded standalone `import pytest` timed out after 30 seconds before collection, with faulthandler stacks in `.venv` package filesystem reads/stat. This supports an environment I/O stall for the startup attempts; the three earlier failure marks still have no identified cause. The Generator reports all its sessions reaped. Mutation, complete repeats, and Gate 2 remain pending.

**Decision:** Gate 2 is **BLOCKED / NOT ACCEPTED**. Implementation has reviewable test edits and focused successes, but the first full-suite failure marks have no test identities or cause, the graph worker timeout is unresolved, the nonmutation suite has not completed three fresh runs, the fresh all-file mutation campaign has not run, and macOS/Windows legs have no measured result. A 30-second standalone `import pytest` timeout before collection explains why the immediate reruns are unavailable; it does not convert the earlier failures into passes. No mutation target or six-layer matrix row is certified by this verdict.

Final scope inspection via `git status --short` found Generator edits only in `tests/test_fuzz_and_e2e.py`, `tests/test_integration_boundaries.py`, `tests/test_mcp_open_pipe.py`, `tests/test_property_invariants.py`, new `tests/test_deep_fuzz.py` and `tests/fuzz_corpus/deep_cases.json`, all named in the approved tasks. `tasks/deep-testing/` contains role-owned evidence. Separately dirty `MUTATION_REPORT.md`, `pyproject.toml`, `tests/test_scanner_mutation_killers.py`, and new `tests/test_mcts_mutation_killers.py` belong to concurrent work and were not accepted into this task's score. No product source file is shown as modified by the status inspection; this is a path check, not a completed diff audit.

To resume Gate 2, first confirm standalone pytest import and collection responsiveness under a bounded command. Then capture the first failing node with `-x -vv` and trace all three prior failure marks; repeat the exact saved graph case under controlled load and perform three full nonmutation runs in fresh stores. Complete the fresh per-file mutation ledger with tested-source proof, valid kill/survivor/timeout/crash/untested counts and independent equivalence review. Record actual skip reasons, runtime and cross-OS outcomes or explicit unverified gaps, then request a new independent Gate 2 review. RAG Last may record this **blocked** finding as durable knowledge; it must not record a success baseline.

---

## Gate 2 re-evaluation (2026-12-13)

Evaluator: independent re-evaluation of non-reasoning modules. Reasoning modules skipped by instruction. No product, test, or report file was edited. Checks used: `mutmut show` on disposable copies (`core_mine2`, `store_d`, `met_b`, `mcp_final`, `rfl_r1`), source reads, sqlite3/json facts run in Python 3.14, `pytest` on the two source-fix tests (3 passed), and a 3000-case random property check of the truncator fix.

### 1. Equivalent-mutant claims (sample audit)

Claims were checked by reading the `mutmut show` diff against the source. Equivalence arguments were **not** machine-checked for any claim; the judgments below rest on that reading plus the few direct Python checks noted.

| Claim class (module) | Sampled | Verdict | Reason |
|---|---|---|---|
| truncator `truncate_text` #24-26, #101-119 (degraded trim loops) | algebra | ACCEPT | Both paths return <= max_bytes by construction (`target_bytes`, `adjusted_target`, suffix-only fallback). Loops are unreachable, so this is stronger than the "200k random inputs" evidence in the report. |
| truncator `truncate_text` #12 (`>=` to `>`), #44/#86 (`-1` to `+1` sentinel) | 3 | ACCEPT | Suffix-only result is identical; a sentinel of +1 can only mismatch at index 1, which needs len >= 2 and fails the 70% test. |
| truncator `truncate_chars` #4 (`<= 0` to `< 0`) | 1 | ACCEPT | Both return "" for max_chars == 0. |
| truncator `truncate_payload` #4 (`ensure_ascii=None`), #17 (`is_json=None`) | 2 | ACCEPT | `json.dumps(None-flag)` equals False (checked); `if is_json:` is falsy either way. |
| truncator `truncate_json` #7 (`_truncated` to `_TRUNCATED`) | 1 | ACCEPT | Size probe only, same byte length. The emitted indicator uses the original key. |
| truncator `truncate_json` #13 (`<` to `<=`) | 1 | ACCEPT | Candidate always adds an extra element, so the full list can never fit; the branch cannot fire. |
| truncator `truncate_json` #66 (`> 1` to `>= 1`) | 1 | ACCEPT | Empty `keys_to_remove` already breaks. |
| truncator `truncate_json` #36 (`>` to `>=`) | 1 | REJECT as equivalent | Report already calls it killable. Stays a survivor. |
| session `record_token_usage` #16-22, #184-189 | 2 | ACCEPT | `execute_with_retry` always runs `_apply` or raises. `context_usage` never returns None, so the fallback is dead. |
| session `record_token_usage` #194 (`... or True`) | 1 | **REJECT** | Report says the difference needs a race. It does not. Monkeypatching `get_session` to return None is deterministic and kills it (AttributeError vs `{}`). |
| session `record_token_usage` #199, #206 | 2 | ACCEPT | Stored `token_accounting` is always a dict and always has keys after `ta.update`. |
| session `create_session` #10, #14 (`updated_at`) | 2 | ACCEPT | `save_session` overwrites `updated_at` before writing and returning. |
| session SQL keyword/identifier case flips | sampled 1 | ACCEPT | SQLite keywords and `sqlite3.Row` keys are case-insensitive. |
| sqlite `get_connection` #4 (`check_same_thread=None`), #6, #9 (`timeout`) | 3 | ACCEPT | None is falsy (checked). `PRAGMA busy_timeout=5000` overrides `timeout` (checked). |
| sqlite `_init_db` #5 (keyword case), #32, #36, #40 (`text`/`integer` lowercase) | 3 | ACCEPT | Keyword case is irrelevant. `table_info` canonicalises `text` to `TEXT` and `integer` to `INTEGER` (checked). |
| sqlite `_init_db` #31, #35 (`"XXTEXTXX"` type) | 1 | **REJECT** as equivalent | Not equivalent, but killable now. The fix makes the ALTER path reachable. The affinity is still TEXT, so only a `table_info` type assertion kills it. The report's "blocked by product bug" is stale. |
| sqlite `execute_with_retry` #4 (`last_error=""`), retry timing `3**attempt` | 0 | open | Survivors, not claimed equivalent. Timing-only; needs a test with measured backoff or an accepted scope note. |
| episodic `record_trace` #5, `record_recipe` #3 (`ensure_ascii=None`) | 2 | ACCEPT | Falsy flag, same output. |
| episodic `get_traces` #23-40, `lookup_recipe` #10-29 (uppercase `Row` keys) | 3 | ACCEPT | `sqlite3.Row` name lookup is case-insensitive (checked). |
| scratchpad `__init__` #2 (`self._lock` write-only) | 1 | ACCEPT | Grep: `_lock` has no reads. |
| scratchpad `_get_bucket` #4, #5 (dead creation branch) | 2 | ACCEPT, with caveat | Every caller runs `_get_session_lock` first, which keeps `_sessions` and `_session_locks` in step. No delete path exists. The argument depends on the current callers. |
| scratchpad `_fit_value` #2, #11, #14, #21 | 4 | ACCEPT | Equal at exact fit; same codec; falsy flag. |
| semantic `index_document` #37-52, `_finalize_item` #106 (`fallback_bm25` add) | 2 | **REJECT** as equivalence, keep as killable gap | `_keyword_search` rebuilds the index from SQL on every call, so the search output is unaffected. But `fallback_bm25` is a public attribute and `index_document` writes it. A test that asserts the attribute kills these. Not dead code. |
| semantic `_finalize_item` #12, #17, #42; `_dedupe_or_none` #2, #51; `has_polarity` #12, #16 | 5 | ACCEPT | Default-equivalence (200 == max(200, 64)), dead default, NOT NULL content, parity-only. Checked by reading. |
| metrics (all 13 survivors, `met_b`) | 13/13 | ACCEPT | NaN object vs literal; `>` to `>=` on max where equal values assign the same value; `out_tokens < 0` after `not out_tokens`; `calls == 0` unreachable because create and increment share the lock. Note: `Metric` equality with NaN is object-based, so compare fields, not dataclass `==`. |
| mcp tools `_tool_agent_critic` #8, #20; `_tool_agent_plan` #34, #44; `_tool_agent_context_prepare` #55; `_tool_agent_memory_search` #36 | 6 | ACCEPT | Placeholder code parses as valid Python in both cases. `action_defs=None` hits the same `not action_defs` error. `StateNode` root id is not in the payload. `len == 2` reorder is the identity. `bool(None) == bool(False)`. |
| mcp tools `_tool_agent_plan` #100/102, #116-121, #128/129, `_tool_agent_reflect` #34/#41 | listed | NOT accepted | The report already lists these as not proven. Treat as survivors (MCTS tuning mutants need a seeded, observable test). |
| cli/main "help text" 395 survivors | categorical | REJECT as adjustment | `prog` changes the usage line, so not all are equivalent. Raw score is used. Passes raw anyway. |
| doctor, flow, cli/__init__, embedder | none | n/a | No equivalence claims adopted. |
| core/contracts.py "N/A: zero mutatable sites" | source read | **REJECT** | `CriticReport.is_passed` (`==`, `and`, `>= 80.0`) has mutatable sites. Zero mutants means the file was not measured. |
| reflection/skills/sdk/distiller claims | categorical | not adopted | Report gives no per-mutant IDs and does not adjust scores. Raw scores used. |

Claims argued but not machine-checked (need a run before adjusted scores count): all session claims beyond the 8 sampled, the truncator loop claims (argued by algebra here), all sqlite/episodic/semantic class claims beyond those listed, and the scratchpad caller invariant.

### 2. Test quality spot-check

- Most killers assert observable outputs (exact envelope, exact JSON, exact CLI stdout/rc, Metric fields). Metrics killers are value/level/action tables, good.
- Private-helper calls appear in sdk (23), reflection (37), and m80 (8) killers. Acceptable only where they assert an observable effect of the helper. Reviewing each is out of scope, so this is a flag, not a verdict.
- **cli `_HELP` snapshot (`tests/test_gate2_cli_killers.py:28`, asserts at 647 and 1373-1376)**: change-detector. Acceptable as a golden test for user-facing help text if the update procedure is documented. Not acceptable as evidence of behavior, and it is not counted as such here. Condition: `format_help` depends on `COLUMNS`, prog name, and argparse version; pin those (the file already sets COLUMNS=80) and run it on all three OS legs before it counts.
- **reflection `_apply_fixes` trailing-newline tests** pin a defect (`splitlines()`+`join` drops the final newline) as the specification. Reject as-is. Either a strict-xfail with a source-fix contract, or a fix.
- Reasoning killers: not reviewed (skipped by instruction).

### 3. Source fixes

- `agent_system/core/truncator.py` (+2 lines, `omitted += 1` and rewrite `_omitted` on each pop): **ACCEPT**. Matches the contract's single-site fix. `tests/test_mutation_killers.py` expectation change `"1 keys"` to `"3 keys"` is correct for `{"a","b","c","d"}` at 30 bytes. Random check: 3000 dict cases, 0 count mismatches. Residual, not caused by this fix: `truncate_json` returns `{}` (2 bytes) for `max_bytes` 0-1, so 31 of 3000 random cases exceed the cap. The contract says every egress respects the cap. Raise as a separate source contract.
- `agent_system/storage/sqlite_store.py` (two `CREATE INDEX` moved after the ALTER loop, `IF NOT EXISTS`): **ACCEPT**. Fresh and legacy opens are both covered by the un-xfailed test. Index creation is idempotent on every open. The test file diffs match the contract.
- Pytest on the three un-xfailed tests: 3 passed in 2.15 s.

### 4. Per-module scores (non-reasoning)

Raw = killed/(killed+survived), timeouts never counted as kills. Adjusted = only sampled/argued-accepted equivalents, per Section 1.

| Module | Killed/total | Raw | Target | Adjusted | Verdict |
|---|---|---|---|---|---|
| core/budget.py | 42/43 | 97.7 | 90 | 100 (1 claim ACCEPT) | PASS |
| core/session.py | 305/359 | 85.0 | 90 | 99.7 if remaining 45 claims audited; 1 survivor (#194) is killable | **FAIL** (raw) |
| core/truncator.py | 211/274 | 77.0 | 90 | 99.5 if remaining 53 claims audited; #36 open | **FAIL** (raw) |
| core/contracts.py | not measured | - | 90 | - | **FAIL** (unmeasured; N/A rejected) |
| storage/sqlite_store.py | 103/127 | 81.1 | 90 | 97.2 (103/106) with #31/#35 killable and #4 open | **FAIL** (raw) |
| memory/semantic.py | 981/1081 | 90.7 | 90 | 90.7 (attribute-level claims not adopted) | PASS |
| memory/episodic.py | 91/106 | 85.8 | 90 | 100 if remaining 10 claims audited | **FAIL** (raw) |
| memory/scratchpad.py | 81/88 | 92.0 | 90 | 92.0 | PASS (denominator changed 81 to 88 between runs; re-check) |
| memory/embedder.py | 79/79 | 100 | 90 | 100 | PASS (fastembed stubbed; real path unverified) |
| mcp/server.py | 218/220 | 99.1 | 90 | 99.1 | PASS |
| mcp/tools.py | 909/946 | 96.1 | 90 | 96.1 | PASS |
| metrics.py | 1011/1024 | 98.7 | 90 | 100 (13/13 accepted) | PASS |
| cli/main.py | 1837/2098 | 87.6 | 80 | 87.6 (help-text adjustment rejected) | PASS |
| doctor.py | 303/341 | 88.9 | 80 | 88.9 | PASS |
| flow.py | 39/39 | 100 | 80 | 100 | PASS |
| cli/__init__.py | 4/4 | 100 | 80 | 100 | PASS |
| reflection/critic.py | 169/184 | 91.8 | 85 | pre-killer baseline | PASS (stale) |
| reflection/llm_patcher.py | 101/101 | 100 | 85 | 100 | PASS (no LLM; fake subprocess) |
| reflection/reflector.py | 473/504 | 93.8 | 85 | 93.8 | PASS |
| reflection/adapters/config_rules.py | 340/350 | 97.1 | 85 | 97.1 | PASS |
| reflection/adapters/python_ast.py | 352/390 | 90.3 | 85 | 90.3 | PASS |
| skills/registry.py | 455/502 | 90.6 | 85 | 90.6 | PASS |
| distillation/distiller.py | 230/245 | 93.9 | 85 | 93.9 | PASS |
| sdk/contracts.py | 26/26 | 100 | 85 | 100 | PASS |
| sdk/ingestion.py | 485/538 (report 489 included 4 timeouts; corrected) | 90.1 | 85 | 90.1 | PASS (report figure 90.2 was wrong) |
| sdk/installer.py | 563/596 | 94.5 | 85 | 94.5 | PASS |
| sdk/registry.py | 231/247 | 93.5 | 85 | 93.5 | PASS |
| sdk/scanner.py | 554/614 | 90.2 | 85 | pre-killer baseline | PASS (stale) |
| sdk/wizard.py | 265/284 | 93.3 | 85 | 93.3 | PASS |

Note: `core/contracts.py`, `__init__.py`, and `__main__.py` files are in the ledger. The `__init__.py`/`__main__.py` zero-mutant N/A is accepted on the mutmut result, not re-derived.

### 5. Residual open items

- **Cross-OS**: Windows and macOS legs were not run. `tests/test_integration_boundaries.py:143` `_read_line_bounded` uses `selectors.DefaultSelector` on a pipe fd. On Windows, `select` accepts only sockets, so this leg will likely fail. Unverified.
- **Three original failure marks** (first full-suite attempt, ~20%, node IDs not captured): still unexplained. The follow-up did not identify them. Re-run with `-x -vv`, or capture junit XML.
- `_apply_fixes` trailing-newline quirk: see Section 2. Pinned as spec.
- **MCTS unseeded random** in the tools path (`_tool_agent_plan` simulations=50): mutants 116-129 cannot be killed deterministically without a seed hook. Reasoning module excluded here, but the MCP tool path is affected.
- `truncate_json` cap violation at budgets 0-1 (see Section 3).
- Graph-worker timeout flake: fix addresses harness startup, but the 2 s case deadline can still trip under severe load. Recorded as HANG, not pass, so safe.
- Equivalence arguments for session, truncator, sqlite, and episodic are not machine-checked for every claim.

### Gate 2 verdict (non-reasoning modules): **FAIL**

Four modules are below their 90% raw target (core/session 85.0, core/truncator 77.0, storage/sqlite_store 81.1, memory/episodic 85.8). core/contracts.py is unmeasured, and its N/A claim is wrong. Each would reach target only after the remaining equivalence claims are audited and approved, or after a user-approved scope reduction. Mutation survivors that are now killable (sqlite `_init_db` #31/#35; session #194; semantic `fallback_bm25` attribute) need killers.

Conditions to re-evaluate as PASS WITH CONDITIONS:
1. Measure `core/contracts.py` with `only_mutate`. Add killers for `is_passed` boundary and status equality.
2. Audit the remaining session (45), truncator (53), sqlite (18), and episodic (10) equivalence claims with mutant diffs, or ask the user for scope reduction on those four modules.
3. Kill sqlite `_init_db` #31/#35 (`table_info` type assertion) and session #194 (monkeypatch `get_session` to None). Add the `fallback_bm25` attribute assertions.
4. Fix the ingestion report figure to 485/538 (90.1) and keep timeouts out of kills.
5. Identify the three original failure marks. Run three fresh full-suite passes and the Windows/macOS legs, or record them as unverified gaps in the report.
6. Pin or remove the `_apply_fixes` trailing-newline test; make `_HELP` snapshot OS/argparse-stable or drop it as behavior evidence.

## HARD GATE 2 — Final Evaluator verdict (EVG5, 2026-12-14)

**Verdict: PASS WITH CONDITIONS.** HEAD `34d489b`, measured at `4109e38`; `git diff 4109e38 34d489b -- agent_system/` is empty. The evaluator review was adversarial and read-only; the full verdict is job-local (`/home/alexheiz/.claude/jobs/ae784125/tmp/evg5_gate2_verdict.md`).

### Condensed findings

1. Source and inputs verified: `agent_system/` identical between `4109e38` and `34d489b`; result counts match the ledger (session 317/42, truncator 216/65 +5 timeout, sqlite 108/19, episodic 91/15).
2. All 141 survivors re-derived against HEAD source, including the `763b87b` truncator change. Mapping checked by script against mutmut diffs and audit rows.
3. Judgment-class equivalences accepted and flagged: 4 `ensure_ascii` survivors (session 7, 10, 169, 172) and 9 sqlite DDL/declared-type survivors. Strict reading: session 98.7%, sqlite 92.3%, both still at or above 90.
4. Line-124 truncator proof (`> 2` / `>= 3`) re-derived and confirmed.
5. Unsupported adjusted values for reasoning (astar, graph, mcts, transition) and scratchpad have no approved ledger rows; raw values are used.
6. `core/contracts.py` N/A (mutmut emits no mutants for `@property`), accepted on the operator's statement.
7. Full local suite (disposable copy): 1673 passed, 2 skipped, 1 xfailed. `scripts/check_static.py` exit 0. CI run 49206029201 on `34d489b`: all jobs success.

### Final per-module table (copied from the EVG5 verdict)

| Module | Target | Killed / survived (total) | Raw | Adjusted (evg5) | Status | Measured |
Adjusted = killed / (killed + survivors not approved). "stale" = measured at a811050, source unchanged since (finding 9, C4). Adjusted for non-ledger modules equals raw because no approved equivalents exist for them.

| core/budget.py | 90 | 42 / 1 (43) | 97.7% | 97.7% | PASS | a811050 (this run) |
| core/session.py | 90 | 317 / 42 (359) | 88.3% | 100.0% (all 42 survivors approved; see ledger) | PASS (adjusted); raw FAIL | evg5 re-derived |
| core/truncator.py | 90 | 216 / 65 (281) | 76.9% | 100.0% (all 65 survivors approved; see ledger) | PASS (adjusted); raw FAIL | evg5 re-derived |
| core/contracts.py | 90 | 0 real; proxy 4 / 0 | N/A | N/A | N/A — approved directly by the user on 2026-12-14 | stale (measured at a811050) |
| storage/sqlite_store.py | 90 | 108 / 19 (127) | 85.0% | 100.0% (all 19 survivors approved; see ledger) | PASS (adjusted); raw FAIL | evg5 re-derived |
| memory/semantic.py | 90 | 996 / 85 (1081) | 92.1% | 92.1% | PASS | a811050 (this run) |
| memory/episodic.py | 90 | 91 / 15 (106) | 85.8% | 100.0% (all 15 survivors approved; see ledger) | PASS (adjusted); raw FAIL | evg5 re-derived |
| memory/scratchpad.py | 90 | 81 / 7 (88; 0 no-tests) | 92.0% | = raw (report adjusted claim not approved) | PASS | a811050 (this run) |
| memory/embedder.py | 90 | 79 / 0 (79) | 100% | 100% | PASS | stale (measured at a811050) |
| mcp/server.py | 90 | 218 / 3 (223; 1 timeout, 1 suspicious) | 98.6% | 98.6% | PASS | a811050 (this run) |
| mcp/tools.py | 90 | 909 / 37 (946) | 96.1% | 96.1% | PASS | a811050 (this run) |
| metrics.py | 90 | 1011 / 13 (1024) | 98.7% | 98.7% | PASS | stale (measured at a811050) |
| reasoning/astar.py | 85 | 130 / 9 (139) | 93.5% | = raw (report adjusted claim not approved) | PASS | stale (measured at a811050) |
| reasoning/graph.py | 85 | 204 / 19 (223; 2 timeout) | 91.5% | = raw (report adjusted claim not approved) | PASS | stale (measured at a811050) |
| reasoning/mcts.py | 85 | 249 / 29 (278) | 89.6% | = raw (report adjusted claim not approved) | PASS | stale (measured at a811050) |
| reasoning/transition.py | 85 | 40 / 7 (47) | 85.1% | = raw (report adjusted claim not approved) | PASS (narrow) | stale (measured at a811050) |
| reasoning/priors.py | 85 | 102 / 15 (117) | 87.2% | 87.2% | PASS | a811050 (this run) |
| reflection/reflector.py | 85 | 473 / 31 (504) | 93.8% | 93.8% | PASS | current tree |
| reflection/critic.py | 85 | 169 / 15 (184) | 91.8% | 91.8% | PASS | a811050 (this run) |
| reflection/llm_patcher.py | 85 | 101 / 0 (101) | 100% | 100% | PASS (live call untested) | stale (measured at a811050) |
| reflection/adapters/config_rules.py | 85 | 340 / 10 (350) | 97.1% | 97.1% | PASS | stale (measured at a811050) |
| reflection/adapters/python_ast.py | 85 | 352 / 38 (390) | 90.3% | 90.3% | PASS | stale (measured at a811050) |
| sdk/ingestion.py | 85 | 497 / 53 (552; 2 timeout) | 90.4% | 90.4% | PASS | current tree |
| sdk/installer.py | 85 | 563 / 33 (596) | 94.5% | 94.5% | PASS | stale (measured at a811050) |
| sdk/registry.py | 85 | 231 / 16 (247) | 93.5% | 93.5% | PASS | stale (measured at a811050) |
| sdk/scanner.py | 85 | 554 / 60 (614) | 90.2% | 90.2% | PASS | stale (measured at a811050) |
| sdk/wizard.py | 85 | 265 / 19 (284) | 93.3% | 93.3% | PASS | stale (measured at a811050) |
| sdk/contracts.py | 85 | 26 / 0 (26) | 100% | 100% | PASS | stale (measured at a811050) |
| skills/registry.py | 85 | 455 / 47 (502) | 90.6% | 90.6% | PASS | a811050 (this run) |
| distillation/distiller.py | 85 | 230 / 15 (245) | 93.9% | 93.9% | PASS | stale (measured at a811050) |
| cli/main.py | 80 | 1837 / 261 (2098) | 87.6% | 87.6% | PASS | a811050 (this run) |
| doctor.py | 80 | 303 / 38 (341) | 88.9% | 88.9% | PASS | stale (measured at a811050) |
| flow.py | 80 | 39 / 0 (39) | 100% | 100% | PASS | stale (measured at a811050) |
| cli/__init__.py | 80 | 4 / 0 (4) | 100% | 100% | PASS | 4109e38 (fresh, run `rec_pkg_init`; same numbers) |
| agent_system/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/__main__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/cli/__main__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/core/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/distillation/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/mcp/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/memory/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/reasoning/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/reflection/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/reflection/adapters/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/sdk/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/skills/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/storage/__init__.py | 80/85/90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants) | 4109e38 (fresh, run `rec_pkg_init`) |

### Conditions and closure

- C1 (report status, withdraw unsupported adjusted values): closed in `tasks/deep-testing/report.md`.
- C2 (ledger header HEAD, truncator `count("```")` rendering): closed in `tasks/deep-testing/equivalence-ledger.md`. Session #16 keeps its GFM-escaped `\|`, which GitHub renders as `|`; not separately changed.
- C3 (trailers on `2d304c1`, `34d489b` carry Haiku 5.5): documented in `report.md`; not rewritten.
- C4 (18 stale rows measured at a811050): marked in `report.md`; re-run before release.
- Optional, not done here: raw-column assertion test for `sessions.data_json` non-ASCII text and sqlite DDL type text, to kill the judgment-class survivors.

### Residual risks

- MCTS unseeded RNG (`reasoning/mcts.py:140,142`); raw 89.6% vs 85% target.
- `reasoning/transition.py` 40/47 = 85.1%; one more survivor fails the target.
- LLM patcher live call untested (`reflection/llm_patcher.py`).
- `record_token_usage` defaults on a re-read miss (simulated with store doubles).
- Timeouts excluded from the score (truncator 74, 75, 76, 85, 86; graph 2; ingestion 2; mcp server 1).
- Windows timing: `test_round18_stress`.
- `test_deep_fuzz` deadline sensitivity under host load.
- `core/contracts.py` `CriticReport.is_passed` has no real mutation score (proxy 4/4).
