# Deep testing validation report — checkpoint (Gate 2: Evaluator PASS WITH CONDITIONS, EVG5)


**HARD GATE 2: Evaluator PASS WITH CONDITIONS (EVG5, 2026-12-14); doc conditions closed in this commit.** Verdict on HEAD `34d489b` (measured at `4109e38`; `git diff 4109e38 34d489b -- agent_system/` is empty). The EVG5 verdict file is job-local (`/home/alexheiz/.claude/jobs/ae784125/tmp/evg5_gate2_verdict.md`), not in the repo. The four modules that failed raw in EVG4 (session, truncator, sqlite, episodic) pass on equivalence-adjusted numbers; all 141 survivors were re-derived against HEAD source. Condition closure: C1 this status and the table below (unsupported adjusted values withdrawn); C2 ledger header and truncator rows fixed; C3 commit attribution note at the end of this file; C4 18 stale rows marked. Adjusted for reasoning/astar, graph, mcts, transition and scratchpad is withdrawn: no approved ledger rows, so raw values are used.

### Residual risks (EVG5)

- MCTS unseeded RNG (`agent_system/reasoning/mcts.py:140,142`): kill counts can vary between runs (raw 89.6% vs target 85%).
- `reasoning/transition.py`: 40/47 = 85.1%. One more survivor fails the 85% target.
- LLM patcher live call body untested (`reflection/llm_patcher.py`): 100% covers only the non-network path.
- `record_token_usage` defaults to zero on a re-read miss (`test_record_token_usage_defaults_are_zero_when_reread_lacks_keys`); the live race is simulated with store doubles only.
- Timeouts excluded from the raw score: truncator 74, 75, 76, 85, 86 (`truncate_json`, `_omitted` pop loop; real behavioural changes a deadline test could kill); graph 2; ingestion 2; mcp server 1.
- Windows timing sensitivity in `test_round18_stress` (Windows CI leg passed on 34d489b).
- `test_deep_fuzz` deadline sensitivity under host load (passed in EVG5 with another pytest running on the host).
- `core/contracts.py`: mutmut emits no mutants for `@property`; the real `CriticReport.is_passed` has no mutation score (undecorated proxy scored 4/4). Accepted on the operator's statement of 2026-12-14.
- Judgment-class survivors (`ensure_ascii` in session/episodic JSON; sqlite DDL and declared-type case) are accepted as program-observable equivalents; a raw-column assertion test would kill them.

## 1. Summary

Objective: validate unit, integration, end-to-end (E2E), property, fuzz and mutation behavior across the local `agent_system` package, using real SQLite/FTS5, filesystem, CLI and MCP stdio boundaries. Product source and public APIs are outside the Gate 1 edit allowlist. The user authorized implementation; the independent Evaluator approved the concrete Gate 1 contract before this Generator work.

Measured planning baseline: `.venv/bin/python` 3.14.10, pytest 9.2.0, mutmut 3.10.0; **662 tests collected**, then **660 passed, 1 skipped, 1 deselected in 33.08 s** in a temporary store with embedding disabled. The deselected MCP fuzz test passed separately (**1 passed in 0.38 s**) in a disposable copy because it wrote to its source corpus. These are snapshot results, not Gate 2 evidence. The historical dirty `MUTATION_REPORT.md` is excluded from the fresh verdict.

Generator added an independent A* dictionary/Dijkstra oracle and injected-defect shrink proof; actual two-connection SQLite lock retry; source-writing fuzz removal; four replay-first fuzz targets configured for 100 generated cases each with killable workers; and an MCP subprocess path. The independent Evaluator reran three focused property/lock/source-write tests (**3 passed in 2.98 s**) and later lock/corpus/timeout-probe tests (**6 passed in 6.01 s**). Generator reported a disposable injected-defect/timeout-probe run (**2 passed in 5.04 s**) and two green static-gate runs (last about 4.99 s); independent injected-defect execution remained incomplete under host load. The first all-target fuzz attempt had one graph worker timeout at case 9, `{costs:[2,6]}`, after 2 seconds; the exact case later completed in 0.173 seconds. The full-suite attempt stopped at about 20% after three failure marks (exit 130), with node IDs unknown. Later bounded diagnostic `import pytest` timed out **before collection**. All owned sessions were reported reaped. No fresh mutation campaign or three complete repeats occurred.

## 2. Coverage matrix

Codes: **B** = existing test surface included in the planning baseline, with case-level quality still to audit; **F** = Generator-reported focused evidence; **V** = independently rerun focused evidence; **P** = partial or specific gap; **U** = unmeasured/pending; **O** = optional capability unavailable or not yet run. Codes are evidence states, not whole-layer passes. Rows follow the production-source ledger in `contract.md`; detailed case IDs and skip reasons are pending.

| Production surface | Unit | Integration | E2E | Property | Fuzz | Mutation |
|---|---|---|---|---|---|---|
| `core/budget.py`, `contracts.py`, `session.py`, `truncator.py` | B | B | P | V: focused property; shrink F; other P | F: truncator 100/replay claimed | U: ≥90% target |
| `storage/sqlite_store.py` | B | V: real lock; B: reopen | B | B: idempotence | U | U: ≥90% |
| `memory/` semantic, episodic, scratchpad, embedder | B | B: FTS5/search; focused rerun U | B: ingest/search | P | U | U: ≥90%; optional embed O |
| `reasoning/` A*, MCTS, transition, graph, priors | B | B | B | F: independent A* oracle/shrink; MCTS P | F: tiny graphs 100 claimed; transient timeout | U: ≥85% |
| `mcp/` server and tools | B | F: subprocess stdio; Windows unverified | B | P | V: corpus/timeout probe; 100 generated F | U: ≥90% |
| `sdk/` scanner, ingestion, registry, contracts, installer, wizard | B | B: real filesystem/index | B | P | F: scanner/manifest 100/replay claimed | U: ≥85% |
| `skills/registry.py` | B | P | B | U | U | U: ≥85% |
| `reflection/` critic, reflector, adapters, LLM patcher | B | B | P/O: live LLM | B: critic bounds | U | U: ≥85% |
| `distillation/` and `metrics.py` | B | P | P | U | U | U: ≥85% distillation; ≥90% metrics |
| `cli/`, `doctor.py`, `flow.py`, package entry points | B | B | B/O: remote FLOW | U | U | U: ≥80% |

**Matrix completion pending:** per-file source ledger, test node IDs, Linux/macOS/Windows outcomes, exact skip reason, and explicit zero-mutant/capability exclusions. Existing tests alone cannot certify the mapped behavior.

## 3. Invariants, fuzz targets and shrink proof

Required invariants: truncation respects UTF-8 byte caps and promised JSON shape; SQLite writes are atomic/idempotent and survive reopen; FTS5 index/search/upsert has observable results; A* paths are legal and minimum-cost against a test-owned transition oracle; fixed-seed MCTS is deterministic; MCP emits valid JSON-RPC responses/errors with correct IDs and bounds; SDK scanning/ingestion is deterministic and bounded; critic verdict/score thresholds and metrics counters match contracts. Case-level assertion review is pending.

Fuzz target contract: replay all committed cases before at least 100 generated cases **each** for MCP parser, truncator, scanner/manifest and tiny reasoning graphs. Parser/planner per-case deadline 2 s, filesystem/stdio 5 s, batch 30 s, target group 300 s; a timed-out process must be killed and reaped, with seed and input saved. Generator reports `tests/test_deep_fuzz.py` plus `tests/fuzz_corpus/deep_cases.json`, corpus and timeout-probe run **5 passed**, graph-generated run **100 passed in 38.83 s**, and an injected defect shrinking to `"é"` in a disposable module copy. The independent Evaluator later reran the lock plus four corpus cases and timeout probe (**6 passed in 6.01 s**), and inspected replay order, batch/group deadlines, artifacts and unreachable graph cases after Generator fixes. The Evaluator inspected the injected-defect source: it copies the full package, reverses a truncator check, uses Hypothesis to find minimal `"é"`, and asserts the loaded module path is inside the copy. An independent execution of that proof stopped incomplete after >100 seconds under competing load; it must be rerun. Full generated-case counts and all-target fuzz completion remain pending; the graph timeout needs repeat triage.

Final attempt detail: the all-target fuzz command exited 1 in 111.37 s with eight tests passed and graph case 9 `{costs:[2,6]}` failed on the 2-second child deadline. The child process was reaped; the exact case later returned optimal cost 8 in 0.173 s. The temporary artifact was purged by later pytest temp rotation, but the traceback retains the case. Generator's disposable injected-defect plus timeout-probe command passed two tests in 5.04 s. Neither observation resolves the flake or substitutes for independent execution of the shrink proof.

## 4. Mutation report

**Fresh campaign: pending.** No new module score, tested-source path proof, complete mutant ledger, or survivor classification is available for this report draft. Historical dirty `MUTATION_REPORT.md` describes ten modules with 2,928 killed and 1,039 survived (73.8%) and 16 SIGXCPU outcomes excluded, but also says “1,501 survivors”; that inconsistency and the limited ten-module scope prevent its use as a current verdict. Earlier wildcard scoping and subprocess-source issues require a fresh exact-ID/focused-copy run.

Targets and scoring: core/storage/memory/MCP/metrics ≥90%; reasoning/SDK/skills/reflection/distillation ≥85%; CLI/doctor/FLOW/package entry points ≥80%. Ledger includes every `agent_system/**/*.py`, including package `__init__.py`, `core/contracts.py`, `memory/embedder.py`, reflection adapters and `llm_patcher.py`. Raw score = valid killed ÷ (valid killed + survived). Timeout, SIGXCPU, crash and untested remain separate; zero-mutant files show N/A. Independently approved equivalent exclusions may be shown in an adjusted score, never silently removed. A module below target or incomplete after its 30-minute attempt remains a Gate 2 failure or requires user-approved scope adjustment.

| Module/group | Valid killed | Survived | Timeout/crash/untested | Raw score | Target | Survivor triage |
|---|---:|---:|---:|---:|---:|---|
| Every source-ledger row | Pending | Pending | Pending | Pending | 90/85/80% by group | Pending independent review |

## 5. Gaps and exclusions

- **Current:** First all-target fuzz run experienced a transient 2-second graph worker timeout; one quick rerun does not establish stability. Process scheduling vs case complexity needs repeat evidence and a saved input.
- **Current:** The timeout probe's Windows-specific negative-return-code assertion was corrected to inspect an integer poll return code. Windows runtime behavior is still unverified.
- **Current:** The first full-suite attempt stopped at about 20% after three failure marks (exit 130). Node IDs were not captured. Fail-fast broad/narrow attempts also stalled before output and were interrupted. A standalone `timeout 30s .venv/bin/python -u -c 'import faulthandler; faulthandler.dump_traceback_later(8, repeat=True); import pytest; print("pytest imported", flush=True)'` exited **124** after 30 s, before collection. Three stack dumps locate waits in `.venv` pluggy/pygments/`_pytest` file reads/stat. This supports an environment I/O stall for startup attempts; it does not explain the three earlier failure marks.
- **Current:** Evaluator's independent injected-defect/timeout rerun stopped incomplete after >100 seconds with no output during competing load (exit 130); no independent pass is claimed for that rerun. The Generator reports all owned sessions reaped.
- **Current:** Fresh mutation campaign, all-module source ledger, survivor triage and score are pending. Historical mutation data is not credited.
- **Current:** Full-suite repeat runs (three fresh stores), CI macOS/Windows legs and detailed skip reasons are pending. Linux local results do not prove cross-OS behavior.
- **Capability:** Optional `fastembed` and live external FLOW/LLM paths were not exercised in the isolated BM25-only baseline. Their availability and exclusions need measured disposition.
- **Method:** Existing `tests/test_integration_boundaries.py` originally skipped a POSIX pipe test on Windows; a Generator-reported subprocess replacement awaits Windows execution. Existing `tests/test_property_invariants.py` previously shared production transition logic; the replacement oracle awaits independent review.
- **Scope:** Product source, public APIs, CI workflow and unrelated dirty report/test edits are outside this contract. Any product defect is recorded with a reproducer for separate review.

## 6. Flake and runtime evidence

| Run | Environment/result | Runtime | Status |
|---|---|---:|---|
| Planning baseline, source-writing fuzz excluded | Linux local; 660 pass, 1 skip, 1 deselect | 33.08 s | Measured, historical snapshot |
| MCP fuzz in disposable copy | Linux local; 1 pass | 0.38 s | Measured, historical snapshot |
| Generator corpus/timeout probe | Generator-reported 5 pass | 6.26 s | Provisional |
| Generator disposable defect/timeout probe | 2 pass; shrink to `"é"` | 5.04 s | Independent source inspection; execution pending |
| Evaluator focused property/lock/source-write rerun | 3 pass | 2.98 s | Independently measured focused checks |
| Evaluator lock/corpus/timeout-probe rerun | 6 pass | 6.01 s | Independently measured focused checks; Windows issue pending |
| Generator graph 100 cases | Generator-reported 100 pass | 38.83 s | Provisional |
| All-target fuzz attempt | 8 pass, 1 fail: graph case 9 `{costs:[2,6]}` timed out; child reaped; exact case later passed in 0.173 s | 111.37 s | **Flake unresolved** |
| First full-suite attempt | Three failure marks near 20%; stopped exit 130 | Pending | Incomplete; failure IDs unknown |
| Standalone `import pytest` with faulthandler | Exit 124 before collection; three dumps in `.venv` reads/stat | 30 s | Environment startup blocker; earlier failures unexplained |
| Evaluator shrink/timeout rerun | Stopped exit 130 after >100 s with no output during competing load | >100 s | Incomplete, no pass |
| Full suite runs 1–3, fresh stores | Pending | Pending | Gate 2 prerequisite |
| Three-OS CI and doctor | Pending | Pending | Gate 2 prerequisite or explicit gap |

Report p50/p95 per complete run and per fuzz target after three repeats. Preserve failure seed/corpus, stdout/stderr and process exit status. No partial run is counted as stable, and a runtime budget overrun is incomplete.

## 7. RAG Last and verdict

**Independent HARD GATE 2: BLOCKED / NOT ACCEPTED.** The planning RAG First read seven static-analysis records only. RAG Last was intended to store this blocked finding in the explicit repo-local `.agent/agent_system.db` and retrieve it by ID within a bounded CLI deadline. Its measured outcome is recorded below. No result here is a success baseline or SHIP authorization. Resumption needs diagnosis of the environment import stall, the three unidentified failure marks, the graph timeout, a full fresh mutation campaign and three complete runs, followed by independent reevaluation.

**RAG Last CLI index: BLOCKED.** Command: `timeout 30s env AGENT_SYSTEM_DB_DIR=/mnt/second_drive/Agent_system/.agent AGENT_SYSTEM_NO_EMBED=1 .venv/bin/agent-system memory index --id agent-system-deep-testing-blocked-20261211 --category engineering --content <blocked finding>`. It produced no output and exited **124** after 30 seconds. The content described Gate 2 BLOCKED, the graph timeout, unidentified failure marks, `.venv` import stall, missing mutation/repeats and unverified OS legs; it did not claim success. **CLI readback was not attempted** because indexing did not complete. Persistence is unverified; do not claim the ID exists. **RAG Last status: BLOCKED.** The RAG First read observed seven pre-existing records; no existing record was intentionally changed.

## Gate 2 follow-up (2026-12-13)

Scope: test harness only. No product source, CI, `pyproject.toml`, `MUTATION_REPORT.md` or `tests/test_scanner_mutation_killers.py` touched. The Evaluator verdict in `evaluation.md` is unchanged. This is not a Gate 2 pass.

**A. Graph worker timeout `{costs:[2,6]}`: harness timing, not product.**
- Product cost is negligible: planning takes 0.1 ms (`AStarPlanner`, `max_expansions=100`). Worker interpreter start plus `agent_system` imports take about 0.15 s, and unloaded end-to-end spawn is 0.23-0.42 s over 20 sequential runs.
- The old 2 s deadline covered `Popen` startup and imports. Under load, 8 CPU burners plus 4 concurrent graph loops gave 80/80 rc=0 with p50 747 ms, p95 1158 ms, max 1548 ms. Other agents' pytest runs were also active on the host (load avg about 4 on 12 cores).
- Fix: the worker now imports product modules and prints `READY`. The parent pumps stdout/stderr in threads and starts the 2 s (scanner 5 s) case clock only after READY. Startup has its own 30 s `STARTUP_LIMIT`, which reaps the child and saves the case. A hang in the case is still killed at the case deadline.
- Batch/group budget no longer shrinks the per-case deadline. The harness now fails `INCOMPLETE` if remaining budget is below the case deadline, so budget exhaustion cannot be mislabeled as a HANG.

**B. Injected `"é"` shrink proof: no product hang. The test lacked a pristine-code control.**
- Isolated run before edits: `test_injected_truncator_defect_shrinks_in_disposable_copy` passed in 0.63 s. The earlier >100 s stall matched the host and environment stall, not this test. The NTFS-mounted `/mnt/second_drive` and the 30 s bare `import pytest` stall from the earlier report point the same way.
- Change: the probe runs on a pristine copy and must find no counterexample (`NoSuchExample` mapped to `None`). It then runs on the injected copy and must shrink to `"é"`. Each child is bounded by `max_examples=50`, `derandomize=True`, `database=None`, and a 60 s subprocess timeout.
- Sensitivity proof: in a disposable repo copy, the `>=` defect was injected into real `agent_system/core/truncator.py`. The test failed at the pristine-control assertion (`assert 'é' is None`), 1 failed in 0.67 s.

**Files changed**
- `tests/test_deep_fuzz.py:88` STARTUP_LIMIT; `:91` `_case_deadline`; `:95` `_run` (READY handshake, reader threads, reap); `:220` INCOMPLETE check; `:238-244` worker READY.
- `tests/test_property_invariants.py:50` `_SHRINK_PROBE`; `:65` `_shrink_probe`; `:74` injected test with pristine control. Ruff `--fix` removed one extra blank line at the import block.

**Commands and results** (env: `AGENT_SYSTEM_DB_DIR=$T/db HYPOTHESIS_STORAGE_DIRECTORY=$T/hyp AGENT_SYSTEM_NO_EMBED=1`, `$T`=`/home/alexheiz/.claude/jobs/ae784125/tmp`)
- `timeout 300 .venv/bin/python -m pytest tests/test_property_invariants.py::test_injected_truncator_defect_shrinks_in_disposable_copy -q` → 1 passed, 0.63 s (before edit). After edit → 1 passed, 0.79 s.
- Injected defect in disposable repo copy, same command → exit 1, 1 failed, 0.67 s.
- 20 sequential graph worker runs, `{costs:[2,6]}` → rc 0 all, 0.23-0.42 s each, cost 8.0.
- 4 concurrent 20-run loops under 8 burners → 80 rc=0, max 1548 ms (old harness level), before harness change.
- `-k "graph or corpus"`, 4 concurrent pytest runs under 8 burners, after change → exit 0 each, 5 passed, 90-94 s each.
- `-k "corpus or timeout"` → 5 passed, 5.6 s (timeout probe still kills and reaps the child).
- `timeout 600 .venv/bin/python -m pytest tests/test_deep_fuzz.py tests/test_property_invariants.py -q` → exit 0, 18 passed, 134-144 s.
- `timeout 600 .venv/bin/python scripts/check_static.py` → exit 1 on first run (ruff I001 blank line in my edit). After `ruff check --fix` on the two files → exit 0.

**Unresolved**
- Windows and macOS legs are not run; the READY/threaded pipe path is POSIX-tested only.
- Full-suite repeats and the mutation campaign are still pending. The first full-suite failure marks (about 20%) remain unidentified; this follow-up does not explain them.
- The 2 s deadline still covers case execution. Under severe host load a real case could exceed it. That would show as HANG (fail, not a pass), and the artifact is saved for triage.

## Gate 2 mutation campaign (2026-12-13)

**Status: INCOMPLETE and FAILING.** Only the 90% priority group was measured, and only 10 of 47 ledger files were run. Every measured module is below its 90% target. No survivor has an approved equivalence argument. No product, test, config or CI file in the real repo was changed.

### Scope and denominator
- Ledger: 47 `.py` files under `agent_system/` (the contract's `rg --files agent_system -g '*.py'` count).
- Measured (90% group): `core/budget.py`, `core/session.py`, `core/truncator.py`, `storage/sqlite_store.py`, `memory/semantic.py`, `memory/episodic.py`, `memory/scratchpad.py`, `mcp/server.py`, `mcp/tools.py`, `metrics.py`.
- Not measured: 37 files, including the 85% and 80% groups, `core/contracts.py`, `memory/embedder.py`, all `__init__.py` files and `__main__.py`. Each needs a run or a reviewed exclusion before Gate 2 can pass.
- Score = killed / (killed + survived). Timeout, crash, suspicious and no-tests are counted separately and are not kills.

### Exact commands
```
# disposable copy (real repo never gets mutants/)
D=/home/alexheiz/.claude/jobs/ae784125/tmp/mut_g2
rsync -a --exclude __pycache__ --exclude .pytest_cache --exclude .mypy_cache --exclude '*.pyc' \
  agent_system tests scripts docs pyproject.toml agent_plugin.json README.md CHANGELOG.md LICENSE $D/
# env (g2_env.sh)
export AGENT_SYSTEM_DB_DIR=/home/alexheiz/.claude/jobs/ae784125/tmp/run_env/db
export HYPOTHESIS_STORAGE_DIRECTORY=/home/alexheiz/.claude/jobs/ae784125/tmp/run_env/hypothesis
export AGENT_SYSTEM_NO_EMBED=1
export PATH=/mnt/second_drive/Agent_system/.venv/bin:$PATH
# baseline in copy (with the same deltas as below)
cd $D && timeout 300 python -m pytest tests -q -p no:cacheprovider --ignore=tests/test_deep_fuzz.py \
  --deselect=tests/test_property_invariants.py::test_injected_truncator_defect_shrinks_in_disposable_copy \
  --deselect=tests/test_integration_boundaries.py::test_mcp_stdio_pipe_roundtrip_real \
  --ignore=tests/test_cli.py ... (pyproject ignore list)   # 597 passed, 1 skipped, 2 deselected, ~9 s
# mutation run (Python 3.14.10, mutmut 3.10.0)
timeout 1800 mutmut run --max-children 4     # exit 0, real 6m19s, user 17m53s
mutmut results ; mutmut show <id> ; mutmut export-cicd-stats
```

### Config deltas (copy only; real `pyproject.toml` untouched)
Saved as `/home/alexheiz/.claude/jobs/ae784125/tmp/g2_pyproject_scope90.toml`.
1. `[tool.mutmut] only_mutate = [the 10 files above]`. The `source_paths` key stays `["agent_system"]`. Restricting `source_paths` to files failed at stats collection with `No module named agent_system.core.contracts`, because mutmut then omits unlisted modules.
2. `pytest_add_cli_args` += `--deselect=tests/test_property_invariants.py::test_injected_truncator_defect_shrinks_in_disposable_copy`. This test reads the mutated source from `mutants/` and fails (`count == 120`), so stats collection aborted.
3. `pytest_add_cli_args` += `--deselect=tests/test_integration_boundaries.py::test_mcp_stdio_pipe_roundtrip_real`. It calls `readline()` on a pipe with no deadline. Mutants that suppress the reply left workers blocked in `anon_pipe_read` for more than 10 minutes, so the first run was killed.
4. `pytest_add_cli_args` += `--ignore=tests/test_deep_fuzz.py`. The uncommitted file stalled indefinitely at `test_seeded_fuzz[mcp]` (case 53 of the copy run, with no process deadline). This is a fuzz-deadline defect for the Evaluator.

### Per-file results (complete run, 4268 mutants)
| File | Group target | Total | Killed | Survived | Timeout | Suspicious | No tests | Crash | Score | Result |
|---|---|---|---|---|---|---|---|---|---|---|
| core/budget.py | 90 | 43 | 29 | 14 | 0 | 0 | 0 | 0 | 67.4% | FAIL |
| core/session.py | 90 | 359 | 262 | 94 | 0 | 0 | 3 | 0 | 73.6% | FAIL |
| core/truncator.py | 90 | 274 | 183 | 91 | 0 | 0 | 0 | 0 | 66.8% | FAIL |
| storage/sqlite_store.py | 90 | 127 | 71 | 56 | 0 | 0 | 0 | 0 | 55.9% | FAIL |
| memory/semantic.py | 90 | 1081 | 856 | 225 | 0 | 0 | 0 | 0 | 79.2% | FAIL |
| memory/episodic.py | 90 | 106 | 68 | 38 | 0 | 0 | 0 | 0 | 64.2% | FAIL |
| memory/scratchpad.py | 90 | 81 | 32 | 37 | 0 | 0 | 12 | 0 | 46.4% | FAIL |
| mcp/server.py | 90 | 220 | 152 | 49 | 0 | 0 | 19 | 0 | 75.6% | FAIL |
| mcp/tools.py | 90 | 946 | 589 | 326 | 0 | 0 | 31 | 0 | 64.4% | FAIL |
| metrics.py | 90 | 1031 | 640 | 391 | 0 | 0 | 0 | 0 | 62.1% | FAIL |
| **Aggregate (10 files)** | 90 | 4268 | 2882 | 1321 | 0 | 0 | 65 | 0 | 68.6% | FAIL |

Notes: `metrics.py` total 1031 is derived as 4268 minus the other nine totals. The killed/survived/no-tests sums match `mutmut export-cicd-stats` (2882 / 1321 / 65). Raw scores; no equivalence adjustment was applied. Equivalent-looking candidates are listed below as pending.

### Survivor triage (sampled; all still open)
Killable gaps, each a behavior change that a test should assert:
- `core/session.py` `record_token_usage`: `usage_action = "continue"` becomes `"CONTINUE"`, and metadata key `last_usage_pct` becomes `LAST_USAGE_PCT`. No test checks the verdict string or key.
- `core/session.py` `get`: `self.data.get(key, default)` becomes `self.data.get(key, )`. Default-value behavior is untested.
- `core/truncator.py` `truncate_text`: `truncated[:-1]` becomes `[:-2]`. Off-by-one trimming is not asserted at exact byte cap.
- `core/truncator.py` code fence parity: `count("```") % 2 == 1` becomes `== 2`, which is never true. Odd-fence payloads are not tested.
- `mcp/server.py` `_json_error`: the `"message"` key is renamed to `"XXmessageXX"`. The JSON-RPC error shape is not asserted exactly.
- `mcp/server.py` `handle_message`: the `"version"` key in the initialize result is renamed. Not asserted.
- `storage/sqlite_store.py` `execute_with_retry`: the busy check `str(e)` becomes `str(None)`, so busy-only errors never match. The bounded retry on a real lock is not asserted for "busy" errors.
- `storage/sqlite_store.py` `__init__`: `db_path.parent.mkdir(parents=True, ...)` loses `parents=True`. A nested missing directory is not tested.
- `storage/sqlite_store.py` `_init_db`: `reinforcement_count` column name mutated to `XXreinforcement_countXX`. The migration path survives, so the migration/column check is weak.

Probably equivalent or timing-only, pending Evaluator review (not counted as equivalent):
- `core/budget.py` `x_context_usage`: `float("nan")` becomes `float("NAN")`. The value is identical.
- `storage/sqlite_store.py`: SQL keyword case changes (`create index if not exists`, `PRAGMA SYNCHRONOUS`). SQLite is case-insensitive here.
- `storage/sqlite_store.py` `get_connection`: `timeout=10.0` becomes `11.0`, and retry `base_delay * 2**attempt` becomes `3**attempt`. Observable only through timing, which tests do not measure.

### Comparison with contract thresholds
- Target is at least 90% for every module in this group. All 10 measured modules FAIL, and the aggregate is 68.6%. Per the contract, a module below target is a Gate 2 failure unless the user approves a scope reduction.
- The 85% and 80% groups are not measured, so there is no verdict for them.
- The score is raw. Equivalence adjustment would need independent Evaluator approval, and none has been given. Even if all listed "probably equivalent" items were approved, the aggregate would stay well below 90%.

### Limitations
- Scope: 10 of 47 files; the 30-minute per-module cap was exceeded for the group and the run was not interrupted.
- Test exclusions (config deltas 2–4) remove the stdio pipe roundtrip, the self-referential truncator shrink test and the in-progress deep fuzz file from kill credit. Mutants in `mcp/server.py` `run_stdio` may survive for that reason.
- `tests/fuzz_corpus/mcp_seed.txt` is written by the existing MCP fuzz test during the copy run. This did not touch the real repo.
- The copy was taken from the working tree at 2026-12-13 with the in-progress uncommitted tests. The real repo's `mutants/` directory (78 MB) was pre-existing, was not read or modified, and was not used as evidence.
- No new killer tests were written. Survivors are reported only.

## Gate 2 MCP killers (2026-12-13)

Scope: `agent_system/mcp/server.py` and `agent_system/mcp/tools.py` only (`only_mutate`), unit files `tests/test_mcp_server.py` and `tests/test_mcp_tools.py`. Stdio roundtrip (`test_mcp_e2e.py`, `test_mcp_open_pipe.py`) and `test_deep_fuzz.py` deselected as in `g2_pyproject_scope90.toml`. Product source unchanged. Measured in fresh copies under `/home/alexheiz/.claude/jobs/ae784125/tmp/mcp_{base,after,after2,after3,final}`, never in the real repo.

| Module | Before (killed / survived / no-tests) | After (killed / survived / no-tests) | Score before | Score after |
|---|---|---|---|---|
| `mcp/server.py` | 155 / 46 / 19 | 218 / 2 / 0 | 77.1% | 99.1% |
| `mcp/tools.py` | 591 / 324 / 31 | 909 / 37 / 0 | 64.6% | 96.1% |

Score = killed / (killed + survived), raw. Both modules are now at or above the 90% target without any equivalence adjustment.

Tests added (all in-process via `handle_message` or `CognitiveToolsDispatcher.dispatch`, temp DBs via `tmp_path`):
- `tests/test_mcp_server.py:269-480`: exact JSON-RPC envelopes (parse error, invalid request, `-32601`/`-32602`, id propagation, `"message"` key), notification logging, initialize/tools-list shape, constructor stream and root defaults, `run_stdio` loop and handler-exception survival.
- `tests/test_mcp_tools.py:430-1315`: exact critic/plan/reflect/memory/context/scan/init payloads, defaults and clamps, auto-detection routing, planner cost/plugin/priors/MCTS branches, flow argv and confirmation-gate messages, dispatch telemetry and session accounting, shape-output rules, and raw two-space indent pins.

Survivors left (37 tools, 2 server). Equivalence is proposed, not approved, so the Evaluator must review it:
- Equivalent (proposed, 26 tools + 2 server):
  - `_tool_agent_plan` 10/12/15: a missing `goal_key` always yields `unreachable`; `goal_context` only feeds semantic priors, which the unreachable payload does not expose.
  - `_tool_agent_plan` 26/28/31/32: `method` is only compared with `"mcts"`, so any other default selects A*.
  - `_tool_agent_plan` 34/38/39: successor state ids are always `state(...)`, so the root id `"init"` never collides.
  - `_tool_agent_plan` 44: `action_defs` is falsy on both paths before the error return.
  - `_tool_agent_context_prepare` 27/28/32/33: an invalid or missing detail level falls back to the literal `"expanded"`.
  - `_tool_agent_context_prepare` 55/62: for exactly 2 items the reorder is the identity.
  - `_tool_agent_memory_search` 36/38: `bool(None) == bool(False)`.
  - `_tool_agent_critic` 8: placeholder `"XXXX"` and `""` both PASS with no diagnostics. `20/22`: `strict=None` is falsy.
  - `_match_skills` 10: `search_skills` already defaults to `top_k=5`. `_match_skills` 1: no code diff (docstring-level).
  - `_get_skill_registry` 11: the cached count is never read. `_shape_output` 6: `str(str)` is identity.
  - `run_stdio` 12/18 (server): `break` becomes `return` at the end of the loop, where nothing follows.
- Leftover (not proven equivalent, 11 tools):
  - `_tool_agent_plan` 100/102: `goal_context=None` changes the semantic query text only. No fixture distinguishes it.
  - `_tool_agent_plan` 116/118-121 and 128/129: MCTS `action_priors`, `max_rollout_depth` and `simulations` are stochastic and tuning-only. A seeded test does not distinguish them.
  - `_tool_agent_reflect` 34/41: `custom_patcher=None` versus `default_patcher()`. Identical output here, but the default patcher is the optional LLM path, which is unverified.

Static gate: `scripts/check_static.py` exits 1 at its ruff step on `tests/test_memory_upgrade.py` (I001 import order, UP012 `encode` argument). That file is modified by another agent and is not in my allowlist. `ruff check` on both of my files passes, and `mypy agent_system/mcp/` and `compileall` pass. Gate 2 still needs the owner of `test_memory_upgrade.py` to fix those two lints.

Pytest: `.venv/bin/python -m pytest tests/test_mcp_server.py tests/test_mcp_tools.py -q` gives 138 passed (with `AGENT_SYSTEM_NO_EMBED=1` and temp DB/hypothesis dirs).

## Gate 2 core killers (2026-12-13)

Scope: `core/budget.py`, `core/session.py`, `core/truncator.py` only. Files edited: `tests/test_mutation_killers.py`, `tests/test_telemetry_session.py` (`tests/test_contracts.py` checked, unchanged). No product source, config, corpus or other agents' files touched.

Method: fresh copy under `/home/alexheiz/.claude/jobs/ae784125/tmp/core_mine` (before, original tests) and `core_mine2` (after). Config = `g2_pyproject_scope90.toml` with `only_mutate` set to the 3 files; `mutmut run --max-children 2` from the `.venv` (mutmut 3.10.0). Score = killed / (killed + survived); no-test, timeout and crash counts are reported separately (no timeouts; 3 no-test session mutants before, 0 after). Per-file counts read from mutmut `exit_code_by_key` meta files. Surviving mutants after the full run were re-checked one by one with `mutmut run <id>` against the final tests.

| File | Mutants | Before K/S | Before score | After K/S | After score (raw) | After, excluding claimed equivalents |
|---|---|---|---|---|---|---|
| core/budget.py | 43 | 29/14 | 67.4% | 42/1 | 97.7% | 100% (1 claimed) |
| core/session.py | 359 | 262/94 (+3 no-test) | 73.6% | 305/54 | 84.9% | 100% (54 claimed) |
| core/truncator.py | 274 | 183/91 | 66.8% | 211/63 | 77.0% | 99.5% (62 claimed, 1 open) — superseded: see "Final per-module table" (#36 now killed) |

Raw scores are below the 90% target for session and truncator. The adjusted column depends on equivalence claims that have NOT been independently approved; treat it as unverified.

### Tests added
- `tests/test_mutation_killers.py` 248-286: `context_usage` no-data (None / window<=0), zero-token safe, inclusive 30/40 edges, level-specific actions, clamp and rounding; window=1 at 496.
- `tests/test_mutation_killers.py` 287-330: exact byte cap (34 + 16-byte suffix), one-byte-under-cap, odd and even fence parity, 70% newline rule.
- `tests/test_mutation_killers.py` 331-359: `truncate_chars` char (not byte) budget, exact length, non-positive budget, suffix >= budget.
- `tests/test_mutation_killers.py` 360-408, 450-464, 502-512, 535-539: `truncate_payload` routing, fallbacks, exact-fit JSON, non-ASCII.
- `tests/test_mutation_killers.py` 409-419, 466-495, 513-534, 540-586: `truncate_json` candidate/indicator boundaries, nested budget thresholds (98/99), long-key drop, zero-omitted case, list count honesty.
- `tests/test_mutation_killers.py` 420-449: fence branch: multibyte cut, last-newline choice, 70% boundary, three-fence odd count.
- `tests/test_mutation_killers.py` 486-495: strict xfail for the product bug below.
- `tests/test_telemetry_session.py` 880-964: `Session.get/set`, `create_session`, `get_session`/`get_or_create`, `save_session` NaN sanitising and upsert, `delete_session`, `list_sessions` order.
- `tests/test_telemetry_session.py` 965-1065: `record_token_usage` verdict "continue", persisted `last_usage_pct` / `last_level` / `last_action` / `last_tool` / `last_budget_bytes`, 100% clamp, `_unknown` key, zero window, corrupt accounting blobs, return-key contract.
- `tests/test_telemetry_session.py` 1066-1094: exact timestamp round trip, default store under `AGENT_SYSTEM_DB_DIR`, partial by_tool slot defaults.

Result: 136 passed, 1 xfailed for the three edited files; `scripts/check_static.py` exit 0 (run with `AGENT_SYSTEM_NO_EMBED=1`, temp DB and hypothesis dirs).

### Product bug found (not fixed; needs its own source contract)
`StructuralTruncator.truncate_json`, dict branch: after the `_omitted` indicator is added, the pop loop removes kept keys to fit the budget, but the count is never recomputed. Repro: `truncate_json({"k1": "x"*10, "k2": "y"*100}, max_bytes=22)` returns `{"_omitted": "1 keys"}`; both keys are dropped. Covered by a strict xfail (`tests/test_mutation_killers.py` ~486). Same undercount shows up for `{"k1","k2","k3"}` at budget 42.

### Equivalent mutants claimed (pending independent Evaluator approval)
- budget `x_context_usage` #9: `float("NAN")` is the same float as `float("nan")`.
- truncator `truncate_text` #24-26, #101-119: the degraded trim loops are unreachable. The kept prefix is always valid UTF-8 within the cap, so the re-trim never runs. 200k seeded random inputs never entered either loop.
- truncator `truncate_text` #6, 11, 16, 19, 32, 35, 59, 74, 77: `"UTF-8"` and default-`utf-8` codec spellings, same codec.
- truncator `truncate_text` #12, #44, 45, 86, 87: suffix-length `>` vs `>=` and `-1`/`+1` newline sentinels produce the same output (text[:0] is empty; -1 never passes the 70% test).
- truncator `truncate_chars` #4, #8: `<= 0` vs `< 0` and `>=` vs `>` give identical output (`suffix[:0]` and `text[:0]` are both empty).
- truncator `truncate_payload` #4, #27: `ensure_ascii=None` is falsy, same as False. #17, #19: assignments in the except branch that are not read later. #33-39, #46, #48-53: fallback strings and final branch are unreachable for dict/list (`'{}'` / `'[]'` always fit first), and `'0'` covers scalars.
- truncator `truncate_json` #7 (key uppercase, same byte length), #13 (all items can never fit when data is oversized, since the candidate includes an indicator), #19, #22, #26 (`_json_bytes(None)` is 4 bytes but the guarded branches are unreachable), #66, #73 (the guard `len>1` guarantees a removable key, so `break`/`return` is dead).
- session `create_session` #10, #14: `save_session` overwrites `updated_at` before returning. #13: `created_at` differs only by microseconds, not testable deterministically.
- session `get_session` #6, #7, #19, #22, #24, #26; `record_token_usage` #28, #29, #35, #38; `delete_session` #6, #7; `list_sessions` #3, #4, #6: SQL keyword and identifier case, and `sqlite3.Row` name lookup, are case-insensitive (checked: `row['SESSION_ID']` works).
- session `record_token_usage` #16-22: initial values are overwritten in `_apply`, which always runs. #184-189: fallback branch after `_apply` is dead. #199 and the `or True` mutant #194: dead when the row exists. The `or True` mutant differs only if another process deletes the row between write and read (race, not deterministically testable).
- session `record_token_usage` #206-231: `ta.update` always writes these keys, so the `.get` defaults are unreachable.
- session JSON options #166-173 and save_session #4-11: `allow_nan` is moot after `_sanitize_floats`; `ensure_ascii` only changes stored text encoding, not the round-tripped value.

### Left open
- truncator `truncate_json` #36 (`>` vs `>=` on the dict candidate): KILLED (see 2026-12-14 close-out below). The earlier equivalence claim was rejected by the Evaluator and is withdrawn.
- Session equivalence claims were argued from the source, not machine-checked. The truncator claims were checked with a seeded random harness (20k inputs per mutant, outputs hashed, 62 of 63 SAME; the one that differed, `truncate_json` #58, is now killed by a test).
- Mutation-copy DB state was disturbed by per-mutant reruns. The per-file counts above come from the full run plus individual reruns of the affected IDs; they are not a single clean run.
- Raw session (84.9%) and truncator (77.0%) scores are below the 90% target. Reaching it needs the equivalence claims approved, or a scope reduction approved by the user.

## Gate 2 storage/memory killers (2026-12-13)

Scope: `storage/sqlite_store.py`, `memory/semantic.py`, `memory/episodic.py`, `memory/scratchpad.py`. Product source untouched. Edited only `tests/test_storage.py`, `tests/test_memory_upgrade.py`, `tests/test_semantic_mutation_killers.py`. Other agents' dirty files were not touched.

Method: fresh copies under `/home/alexheiz/.claude/jobs/ae784125/tmp/store_{a,b2,c,d}` (agent_system, tests, scripts, pyproject with `only_mutate` set to the four files, repo ignore list unchanged). Command: `.venv/bin/python -m mutmut run --max-children 2`, then `mutmut results --all true`. Env: `AGENT_SYSTEM_NO_EMBED=1`, temp DB and hypothesis dirs. Clean-suite baseline in the copy: 825 passed, 1 skipped, 2 xfailed. Final run: `store_d`, 1402 mutants, cicd stats killed 1256 / survived 146 / total 1402.

Scores, killed / (killed + survived), raw:

| Module | Before (mut_g2) | After (store_d) | Survivors | Argued equivalent |
|---|---|---|---|---|
| storage/sqlite_store.py | 55.9% | 81.1% (103/127) | 24 | 21 (+2 blocked, +1 open) |
| memory/semantic.py | 79.2% | 90.7% (981/1081) | 100 | 100 |
| memory/episodic.py | 64.2% | 85.8% (91/106) | 15 | 15 |
| memory/scratchpad.py | 46.4% (12 no-tests) | 92.0% (81/88) | 7 | 7 |

Equivalence-adjusted scores, if the Evaluator approves the claims below, are 97.1% for sqlite (103/106), 100% for semantic, episodic and scratchpad. These adjusted numbers are not accepted until the Evaluator approves them.

Tests added (all real temp SQLite, the embedder replaced by a table lookup where vectors matter):
- `tests/test_storage.py:131-372`: default dir from env and HOME, nested parents, cross-thread connection, WAL and busy_timeout pragmas, deferred vs IMMEDIATE (`in_transaction` probe), backoff schedule 0.05..0.8 with 5 attempts, busy and locked message matching, non-lock error surfaces at once, real writer lock held for 5.5 s then retried (about 5.5 s), legacy reinforcement_count migration with exact column list and idempotent reopen, schema and index presence.
- `tests/test_storage.py:351`: strict xfail reproduction of a product bug (see below).
- `tests/test_memory_upgrade.py:412-720`: scratchpad default session, missing-key defaults, delete, session isolation, copy semantics, clear scope, lock waits for every operation and for a brand-new session, budget boundaries (exact, bytes cut mid-character, multibyte, U+2028 and escape counting), unserializable fallback. Episodic: trace round-trip, raw UTF-8 and explicit timestamp, ordering and task scope, NULL metadata, recipe upsert and tags.
- `tests/test_semantic_mutation_killers.py:855-1420`: persisted row columns, source-key precedence, reload fallback and defaults, checkout-scoped reload, dedupe merge and lineage/polarity scan, vector branch (exact cosine, rounding, filters, query flag, metadata), RRF exact scores, rank-4 clamp, parent trace join and 3 KB cap, migration gating (parametrized), no-FTS5 probe, telemetry default and latency units, category filter and 25-candidate cap on the vector branch.

Product bug (not fixed; source off-limits): `SQLiteStore._init_db` creates `idx_semantic_task_id` and `idx_semantic_issue_key` before `ALTER TABLE` adds `source_task_id` and `source_issue_key`. Opening a legacy `semantic_memories` table without those columns raises `sqlite3.OperationalError: no such column`. Reproduced by the strict xfail at `tests/test_storage.py:351`. Fix contract needed: move the ALTER loop before the index creation. Until then the ALTER branch for the source columns is unreachable, so mutants `_init_db` #31 and #35 cannot be killed.

Equivalent mutants claimed (pending independent Evaluator approval):
- sqlite: `get_connection` #4 (`check_same_thread=None` is falsy, same as False); #6, #9 (`timeout` is overridden by `PRAGMA busy_timeout=5000`); #14, 15, 18, 19, 22, 23 (pragma keyword case). `_init_db` #5, 10, 14, 19, 23, 27, 44, 45, 48 (SQL keyword and identifier case; `sqlite3.Row` names are case-insensitive); #32, 36, 40 (SQLite canonicalises declared type names, so `table_info` reports `TEXT` and `INTEGER`).
- scratchpad: `__init__` #2 (`self._lock` is never read); `_get_bucket` #4, #5 (dead branch: every caller runs `_get_session_lock` first, which creates the bucket); `_fit_value` #2 (`<` vs `<=` at exact fit, since `truncate_text` returns the text unchanged when it fits); #11 (`decode` default encoding is utf-8); #14 (`"UTF-8"` alias); #21 (`ensure_ascii=None` is falsy).
- episodic: `record_trace` #5, `record_recipe` #3 (`ensure_ascii=None` is falsy); `get_traces` #23-40 and `lookup_recipe` #10-29 (uppercase `sqlite3.Row` keys).
- semantic: `has_polarity` #12, 16, 19 (parity only; the change flips both sides); BM25 `_tokenize` #6, `add_document` #5, 7, 8, 16, `search` #4, 30, 32, 33 (dead defaults or guards with identical output); `index_document` #37-52 and in-memory `_finalize` item #106 (`self.fallback_bm25.add_document(item)` is write-only: `search()` rebuilds the index from `semantic_memories` before use); `_load_fallback` #27, 36, 54 (stored score is replaced by BM25 relevance in `search()`); `index_document` #62, 64 (`_dedupe_or_none` ignores `category` and `now`); `index_document` #32 and `_dedupe` #2 (`ensure_ascii=None`; dead default); `_dedupe` #51 (`content` is NOT NULL); `search` #40 (keyword loop cannot see a duplicate id); `_finalize_item` #12, 17 (`truncate_chars` default 200 equals `max(200, 64)`), #42 (`parent=None` is falsy), #87; `truncate_results` #10 (exact fit returns identical content), #36, #37 (`used_bytes` is read only before a break); plus SQL and `sqlite3.Row` case-only mutants in `_ensure_legacy_rows`, `_load_fallback_from_db`, `_dedupe_or_none`, `_vector_search`, `_row_to_item`, `_fetch_trace_text`, `_lookup_recipe`, `_search_fts5`.

Left open:
- sqlite `execute_with_retry` #4: `last_error=""` changes only the message text when `max_retries=0`. Not killed, since pinning the text is low value; not claimed equivalent.
- sqlite `_init_db` #31, #35: blocked by the product bug above.
- Equivalence claims were argued from the source, not machine-checked. The `fallback_bm25` write-only claim holds for all public calls, but a test could read `mem.fallback_bm25.docs` directly; the Evaluator should decide if that counts as observable.
- Raw semantic 90.7% meets the 90% target without equivalence adjustment; sqlite 81.1% and episodic 85.8% fall short on raw numbers and depend on approval of their equivalence claims.
- Timing: `test_real_writer_lock_is_waited_out_then_retried` takes about 5.5 s by design. Edited files: 169 passed, 1 xfailed, three repeat runs; `scripts/check_static.py` exit 0; `git diff --check` clean.

## Gate 2 hang fixes (2026-12-13)

Root cause: the stdio/fuzz harnesses could block forever.
- Unbounded readline: `tests/test_integration_boundaries.py` read the server response with a blocking `readline()`. A hung server stalled the test indefinitely. Now `_read_line_bounded` uses `selectors` with `PIPE_RESPONSE_LIMIT = 10` s.
- Unbounded reap and stdin, plus grandchild orphans: `tests/test_deep_fuzz.py` waited on workers without a limit, fed stdin synchronously, and killed only the direct child. Now workers start with `start_new_session`, `_kill_group` sends SIGKILL via `killpg` and reaps with `REAP_LIMIT = 10` s, stdin is written from a thread, and `_check_group` enforces `GROUP_LIMIT = 300` s per target group, including corpus replay.
- Proof: in a disposable copy, hang mutants fail in 3-31 s with 0 orphan processes left behind.

## Source fixes (2026-12-13)

Both product bugs pinned as strict xfail are fixed. Contract: `tasks/deep-testing/source-fix-contract.md`.
- `agent_system/core/truncator.py` (truncate_json dict trim loop): `_omitted` is now recounted on every popped key. Repro `{"k1","k2"}` at budget 22 gives `{"_omitted": "2 keys"}`.
- `agent_system/storage/sqlite_store.py` (`_init_db`): the two `semantic_memories` source-column indexes are created after the ALTER migration loop. Legacy tables open.
- Tests: xfail removed from `test_truncate_json_dict_omitted_count_matches_dropped_keys` and `test_legacy_semantic_table_without_source_columns_opens`. `test_truncate_json_omitted_indicator_honest` expectation changed from the buggy `"1 keys"` to `"3 keys"`. Unused `import pytest` removed (ruff F401).
- Evidence: the 2 tests pass; the 5-file suite gives 249 passed (exit 0); `scripts/check_static.py` exit 0.
- Rollback: revert the two source hunks and restore the xfail markers.

## Gate 2 80% group (2026-12-13)

Scope: CLI/doctor/FLOW group plus `core/contracts.py` and `memory/embedder.py` (90% target). Killers in the new file `tests/test_gate2_m80_killers.py` only; no product source, `pyproject.toml` or existing test files touched. Run in disposable copies: `g2m80_base` (before) and `g2m80_after` (after), both mutmut 3.10.0, `--max-children 3`, `AGENT_SYSTEM_NO_EMBED=1`, temp DB/hypothesis dirs. The earlier `m80_before` run was incomplete (0 mutants tested; runner killed) and was not used.

| Module | Target | Before killed/total (raw) | After killed/total (raw) | After, equivalents excluded | Verdict |
|---|---|---|---|---|---|
| `cli/main.py` | 80% | 552/2098 (26.3%) | 1178/2098 (56.1%) | 1178/1703 (69.2%) | FAIL |
| `doctor.py` | 80% | 148/341 (43.4%) | 261/341 (76.5%) | 76.5% | FAIL (close) |
| `flow.py` | 80% | 24/39 (61.5%) | 30/39 (76.9%) | 76.9% | FAIL (close) |
| `cli/__init__.py` | 80% | 0/4 (0%, all untested) | 0/4 (0%) | 0% | FAIL (untouched) |
| `memory/embedder.py` | 90% | 26/79 (32.9%) | 47/79 (59.5%) | 59.5% | FAIL |
| `core/contracts.py` | 90% | 0 mutants generated | 0 mutants generated | N/A | N/A (mutmut emits trampolines only) |
| `__init__.py`, `__main__.py`, `cli/__main__.py` | 80% | 0 mutants generated | 0 mutants generated | N/A | N/A (no mutable code) |

Equivalents: 399 `cli/main.py` survivors in the baseline are argparse `help`/`description`/`prog`/`epilog` text only. They were excluded from the adjusted denominator, not from raw counts. 395 still survive after the new tests; the 4 others were killed as a side effect. Reason to treat them as equivalent: they change documentation text, not parsing, defaults or behavior. Note that `prog` also affects the printed usage line; the adjusted figure rests on that judgment and needs approval. The raw figure is the one that counts for the gate.

Killers added (59 pass, 1 skipped): flow resolution and stub-subprocess timeouts; every doctor branch (store failure, connection failure, priors neutral/non-neutral/raise, render layout, MCP-client detection); every `cmd_*` in `cli/main.py` via in-process `main(argv)` with exact stdout/stderr/rc assertions; parser defaults and choices; contracts `is_passed` boundary; embedder pack/unpack, cosine (numpy and pure-Python paths), env short-circuit.

Leftovers (not killed):
- `cli/main.py` 920 survivors, of which 395 are the help-text equivalents above. The remaining ~525 are real gaps, mostly `build_parser` default/choice variants and `cmd_plan`/`cmd_critic` branch and `None`-substitution mutants.
- `doctor.py` 80 survivors (the `x_run` mutants on `ensure_ascii`/`EpisodicMemory` argument swaps and `add()` detail strings); `flow.py` 9; `embedder.py` 32 (the `embed()` fastembed model path and remaining cosine variants).
- `cli/__init__.py`: 4 mutants in `__getattr__`, no test covers the lazy `main` attribute. One assert on `agent_system.cli.main` identity and a bad-name `AttributeError` would likely kill them; not added, since it was not re-measured.
- fastembed: installed in this venv, so the absent-path test is skipped and the embed model path is unverified. Not faked.
- Targets not met. Under the contract, all five measured modules are Gate 2 failures unless scope is reduced by the user.

Caveats: the worktree had another session's uncommitted edits (`truncator.py`, `sqlite_store.py`, `test_mutation_killers.py`, `test_storage.py`) during the runs; both copies were taken from that snapshot, and `test_mutation_killers.py` was re-synced after a mid-run change. The test-order-dependent metrics telemetry test was made independent of the process-wide collector. `scripts/check_static.py` exit 0 (ruff covers `tests/`).

## Gate 2 metrics + 85% group (2026-12-13)

Scope: `metrics.py` (90% group) and the 18 non-`__init__` files of the 85% group. Runs used a disposable copy with `only_mutate` set to these files; the worktree was not mutated. Baseline ran on committed HEAD `core/truncator.py` and `storage/sqlite_store.py` (the worktree held another session's uncommitted edits). Three HEAD-failing tests were deselected in the copy only: `test_mutation_killers.py::test_truncate_json_omitted_indicator_honest`, `test_mutation_killers.py::test_truncate_json_dict_omitted_count_matches_dropped_keys`, `test_storage.py::test_legacy_semantic_table_without_source_columns_opens`. They test the other session's files and do not touch these modules.

Baseline (full run, 25 files, 6419 mutants): killed 3895, survived 2362, no tests 156, timeout 6. The 6 `__init__.py` files produced zero mutants (N/A).

| File | Target | Before (K / S) | Raw before | After | Status |
|---|---|---|---|---|---|
| `metrics.py` | 90 | 633 / 391 (1024 total, 0 no tests) | 61.8% | not re-measured | FAIL |
| `reasoning/astar.py` | 85 | 94 / 45 | 67.6% | not re-measured | FAIL |
| `reasoning/graph.py` | 85 | 136 / 87 (2 timeout) | 61.0% | not re-measured | FAIL |
| `reasoning/mcts.py` | 85 | 152 / 126 | 54.7% | not re-measured | FAIL |
| `reasoning/priors.py` | 85 | 102 / 15 | 87.2% | not re-measured | PASS (raw) |
| `reasoning/transition.py` | 85 | 31 / 16 | 66.0% | not re-measured | FAIL |
| `reflection/critic.py` | 85 | 169 / 15 | 91.8% | not re-measured | PASS (raw) |
| `reflection/llm_patcher.py` | 85 | 1 / 6 (94 no tests) | 14.3% | 101 / 0 (101 of 101 killed) | PASS |
| `reflection/reflector.py` | 85 | 324 / 180 | 64.3% | not re-measured | FAIL |
| `reflection/adapters/config_rules.py` | 85 | 156 / 194 | 44.6% | not re-measured | FAIL |
| `reflection/adapters/python_ast.py` | 85 | 199 / 168 (23 no tests) | 54.2% | not re-measured | FAIL |
| `sdk/contracts.py` | 85 | 20 / 6 | 76.9% | not re-measured | FAIL |
| `sdk/ingestion.py` | 85 | 340 / 202 (4 timeout) | 62.7% | not re-measured | FAIL |
| `sdk/installer.py` | 85 | 253 / 343 | 42.4% | not re-measured | FAIL |
| `sdk/registry.py` | 85 | 175 / 72 | 70.9% | not re-measured | FAIL |
| `sdk/scanner.py` | 85 | 554 / 60 | 90.2% | not re-measured | PASS (raw) |
| `sdk/wizard.py` | 85 | 125 / 120 (39 no tests) | 51.0% | not re-measured | FAIL |
| `skills/registry.py` | 85 | 296 / 206 | 59.0% | not re-measured | FAIL |
| `distillation/distiller.py` | 85 | 135 / 110 | 55.1% | not re-measured | FAIL |

Equivalents claimed: 0. The one `llm_patcher` survivor (join separator with a single diagnostic) was killed by a two-diagnostic test, not excluded.

Killers: `tests/test_gate2_m85_killers.py` (23 pass) covers `llm_patcher.py` only: rule-fixable filtering, prompt shape, CLI argv and env isolation, the binary-selection branches, reply unwrapping and fallbacks, and the `AGENT_SYSTEM_LLM_PATCH` gate. The fake `subprocess.run` means no tokens are spent.

Leftovers: 14 of the 18 85%-group files and `metrics.py` are below target and have no new killers. `reasoning/priors.py`, `reflection/critic.py`, `sdk/scanner.py` and `llm_patcher.py` pass on raw score; the other 14 do not. Unkilled survivors in the failing files total about 2,270, the largest in `sdk/installer.py` (343), `skills/registry.py` (206), `sdk/ingestion.py` (202) and `reflection/adapters/config_rules.py` (194). `sdk/wizard.py` (39) and `reflection/adapters/python_ast.py` (23) still have untested mutants. A user-approved scope reduction is needed before Gate 2 can pass for this group.

`scripts/check_static.py` exit 0 from the worktree (includes ruff over `tests/` and mypy).

## Gate 2 80% group round 2 (2026-12-13)

Killers: `tests/test_gate2_m80_killers.py` (78 pass, 1 skip pre-existing). Re-measured in fresh copies (`m80r2_x` for doctor/flow/embedder, `m80r3_cli` for cli/__init__.py), mutmut, `--max-children 3`.

| File | Target | Before (K / S) | Raw before | After (K / S) | Raw after | Status |
|---|---|---|---|---|---|---|
| `doctor.py` | 80 | 261 / 80 | 76.5% | 303 / 38 | 88.9% | PASS |
| `flow.py` | 80 | 30 / 9 | 76.9% | 39 / 0 | 100% | PASS |
| `cli/__init__.py` | 80 | 0 / 4 (4 no tests) | 0% | 4 / 0 | 100% | PASS |
| `memory/embedder.py` | 90 | 47 / 32 | 59.5% | 79 / 0 | 100% | PASS |

Killers added: doctor inner-probe connect failure, quick_check failure, exact check strings and detail truncation lengths, MCP client name/order, embeddings present (fastembed `find_spec` stubbed), render join, real priors estimator. flow: sibling binary on POSIX and Windows `.exe`. cli/__init__: unknown-name AttributeError message, lazy `main` in a fresh interpreter and in-process. embedder: fastembed stubbed via `sys.modules` (no download), query prefix, load memoization, failed-load memo, numpy spy for cosine.

Equivalents left as survivors (doctor, 38 total): `_registered` default and encoding mutants; `sys.version_info > (3, 14)` (equivalent on 3.14.x); case-insensitive SQLite pragma, table and `Row` key mutants; `EpisodicMemory(None)` (falls back to `SQLiteStore()`).

## Gate 2 metrics killers (2026-12-13)

Scope: `agent_system/metrics.py` only (90% group). Measured in a fresh copy (`only_mutate = metrics.py`, `--max-children 2`); the worktree was not mutated and no existing test file or source was touched.

| File | Target | Before (K / S) | Raw before | After (K / S) | Raw after | Status |
|---|---|---|---|---|---|---|
| `metrics.py` | 90 | 633 / 391 (1024) | 61.8% | 1011 / 13 (1024) | 98.7% | PASS (raw) |

Killers: `tests/test_gate2_metrics_killers.py` (97 pass). Covers exact metric names, levels and action strings, boundary operators (80/60/59, 0.8/0.9, 0.6, 160, 0.95/0.8 util), rounding precision (1 to 5 places), clamps (kv min 100, token min 1.0), no-data guards for every missing or zero argument, `flow_should_handoff` default ceiling, and collector clamping, averages, reset state, lazy singleton and `compute_runtime_metrics` branches.

Equivalents claimed (13 survivors, not counted):
- `_no_data`: `float("NAN")` is the same NaN value.
- `context_usage_pct` (2): the `level == "no_data"` branch rewritten still returns the identical `Metric(name, nan, "no_data", action)`.
- `input_output_ratio`: `out_tokens < 0` after the `not out_tokens` guard is the same for all numbers.
- `record_rrf_search` (`>` to `>=` on max): equal values assign the same max.
- `record_mcp_dispatch` (3 `>` to `>=` on max, 1 `out_bytes >= 0` clamp): equal values assign the same value; `>= 0` maps 0 to 0.
- `snapshot` (4: `(calls) or True`, `else 1`, `else 1.0`): a `by_tool` entry always has `calls >= 1`, so the `calls == 0` branch is unreachable.

Leftovers: none in the raw score. The 13 equivalents above are the only survivors. `scripts/check_static.py` exit 0 from the worktree.

## Gate 2 reflection/skills killers (2026-12-13)

Killers: `tests/test_gate2_reflection_killers.py` (106 pass). No existing test or `agent_system/` source touched. Re-measured in fresh copy `rfl_r1` (`mutmut`, `--max-children 2`, `only_mutate` = the five files). Env `AGENT_SYSTEM_NO_EMBED=1`, tmp dirs, scripted critics and fake embedder/memory sinks, no LLM or network.

| File | Target | Before (K / S, total) | Raw before | After (K / S, total) | Raw after | Status |
|---|---|---|---|---|---|---|
| `reflection/reflector.py` | 85 | 324 / 180 (504) | 64.3% | 473 / 31 (504) | 93.8% | PASS |
| `reflection/adapters/config_rules.py` | 85 | 156 / 194 (350) | 44.6% | 340 / 10 (350) | 97.1% | PASS |
| `reflection/adapters/python_ast.py` | 85 | 222 / 168 (390, 23 no tests) | 54.2% | 352 / 38 (390) | 90.3% | PASS |
| `skills/registry.py` | 85 | 296 / 206 (502) | 59.0% | 455 / 47 (502) | 90.6% | PASS |
| `distillation/distiller.py` | 85 | 135 / 110 (245) | 55.1% | 230 / 15 (245) | 93.9% | PASS |

Leftover survivors: 141 in total (31, 10, 38, 47, 15). Not individually audited in this pass; the 23 former "no tests" python_ast mutants are now classified.

Claimed equivalents (from analysis, not counted as killed, not re-verified per mutant): `cast()` identity; `re.UNICODE` default for str patterns; `list.pop(key)` on existing key; `breakpoint` redundant with literal fallback in forbidden sets; `max(1, ...)` guards; `range(1, max+2)` where the loop breaks at `iteration >= max_iterations`; `avgdl ... or True` when history non-empty; `_regressed` reason unused when not regressed; `diag_sig=None` under deterministic critics; `content_hash[:13]` used for membership only; `UTF-8` vs `utf-8` same codec; `encoding=None` under UTF-8 locale; `df.get(term, default)` when term always present; `fused.get(name, 1.0)` uniform offset.

Pinned observed quirk: `SelfReflector._apply_fixes` drops a trailing newline (`splitlines()` then `join`), so a patch counts as a change and a no-op fix needs an extra iteration. Tests pin the current behaviour; if the trailing newline should be preserved, the tests in this file need updating with the fix.

`scripts/check_static.py` exit 0 from the worktree (ruff over `tests/`, mypy, compileall, AST gate).

## Gate 2 cli/main (2026-12-13)

Scope: `agent_system/cli/main.py` only. Killers are in `tests/test_gate2_cli_killers.py` (177 pass; ruff clean; `scripts/check_static.py` exit 0). Measured in a disposable copy with `only_mutate` set to `cli/main.py`, `--max-children 2`; the worktree was not mutated.

Raw score: before 1178/2098 killed = 56.1% (920 survived); after 1837/2098 killed = 87.5% (261 survived). Target of 80% met. The after survivor breakdown was not recomputed; the earlier 920-survivor split was build_parser 507, cmd_critic 80, cmd_metrics 75, cmd_plan 71, cmd_init 34, cmd_scan 32, cmd_reflect 24, cmd_memory 24, cmd_skill 21, cmd_session 15, cmd_install 14, _read_input 11, main 8, cmd_doctor 3, cmd_mcp 1.

Equivalents: none excluded. The raw number counts every mutant as-is.

Help snapshot (change-detector): `_HELP` pins the rendered `--help` of the root and all 23 subcommands (COLUMNS=80). It kills the argparse help/description text mutants. It is deliberately a change-detector: any help edit must update the table on purpose. It was chosen because it is the only cheap, deterministic way to pin those strings.

Caveat: the copy's suite includes the other agents' `test_gate2_m80_killers.py` and `test_gate2_m85_killers.py`, so the gain is not isolated to the new file. An isolated run was not done.

## Gate 2 sdk killers (2026-12-13)

Scope: `agent_system/sdk/{installer,ingestion,registry,wizard,contracts}.py`. Killers are in `tests/test_gate2_sdk_killers.py` (130 pass; ruff clean; `scripts/check_static.py` exit 0). Measured in a disposable copy with `only_mutate` scoped to the five files, `--max-children 2`; the worktree was not mutated. Source and existing tests were not changed.

| File | Before (raw) | After (killed/(killed+survived)) |
|---|---|---|
| installer.py | 42.4% (253/343 survived) | 94.5% (563 killed / 33 survived of 596) |
| ingestion.py | 62.7% (202 survived) | 90.2% (489 killed / 53 survived; 4 timeouts excluded from kills and denominator) |
| registry.py | 70.9% (72 survived) | 93.5% (231 killed / 16 survived) |
| wizard.py | 51.0% (120 survived) | 93.3% (265 killed / 19 survived) |
| contracts.py | 76.9% (6 survived) | 100% (26 killed / 0 survived) |

Killer techniques: exact dict and text equality for installer outputs; monkeypatched HOME, HERMES_HOME, APPDATA, AGENT_SYSTEM_DB_DIR and AGENT_SYSTEM_NO_EMBED; a spy on `KnowledgeIngester._read_document` with a convergence guard for the race branches; stream stubs for TTY and print-failure paths in the wizard; `Path.symlink_to` and `importlib.util.spec_from_file_location` patches.

Claimed equivalents (not counted): `encoding=None`, omitted encoding, and `"UTF-8"` vs `"utf-8"` (same codec, UTF-8 locale assumed); `ensure_ascii` variants where output is ASCII; SQL keyword and identifier case flips (SQLite is case-insensitive); `cast()` identity; `zip(strict=...)` on equal-length lists; default-argument mutants equal to the default; `mkdir(exist_ok=...)` and `unlink(missing_ok=...)` where a guard makes the call safe; `stored_paths.get(None, rel)` (normcase identity on POSIX); `success=True` and `chunks_skipped=0` removals (dataclass defaults); `or True` guards that are always true given invariants.

Leftovers (not audited per mutant): installer `write_hermes` and `write_managed_block` rstrip variants with trailing spaces, and `inject_mcp_config` `ensure_ascii=True`, indent and invalid-JSON mutants; ingestion memory-only `or True` and literal path mutants; registry `load_plugin` `truncate_text(max_bytes=3073)`, which needs a payload whose truncation point differs between 3072 and 3073 (the first probe did not reach the limit).

## Gate 2 remediation f (2026-12-13)

Scope: the three test files only (`tests/test_gate2_reflection_killers.py`, `tests/test_gate2_cli_killers.py`, `tests/test_integration_boundaries.py`). No production code changed; nothing committed.

1. Reflection trailing-newline defect: the defect-pinning assertions are no longer treated as spec. `test_apply_fixes_preserves_trailing_newline` asserts the correct behaviour (trailing newline preserved) and is marked `xfail(strict=True)`, with a reason naming `_apply_fixes` splitlines()/join as the cause. Two tests that depended on the defect were loosened: `test_fix_then_pass_records_insight_and_recipe` compares `final_artifact.rstrip("\n")`, and `test_unresolvable_diagnostics_stop_immediately` no longer pins `iterations == 2 and patched is True` (the trailing-newline strip counted as a patch). The xfail fails on the assertion, not on an error.
2. CLI `--help` snapshot: `_help_text()` pins `shutil.get_terminal_size` to 80 columns, normalises `optional arguments:` to `options:` (Python <3.10), and normalises CRLF to LF. The prog name is already explicit (`prog="agent-system"` in `agent_system/cli/main.py`), so it does not depend on `sys.argv[0]`. `test_main_no_args_non_interactive_prints_root_help` gets the same width pin and heading normalisation. All 24 snapshot keys are still compared exactly, so the flag, help-string, and metavar mutant kills are kept.
3. Pipe reader portability: `_read_line_bounded` no longer uses `selectors`. A daemon thread does the blocking `os.read` and pushes chunks to a `queue.Queue`, and the caller waits with `get(timeout=remaining)`. `PIPE_RESPONSE_LIMIT = 10` is unchanged. The `sys.platform == "win32"` skip is removed, and the unused `selectors` and `sys` imports are dropped.

Results (run from the worktree, `AGENT_SYSTEM_NO_EMBED=1`, `AGENT_SYSTEM_DB_DIR` and `HYPOTHESIS_STORAGE_DIRECTORY` under a `mktemp -d` in `/home/alexheiz/.claude/jobs/ae784125/tmp`):
- Three edited files: 290 passed, 1 xfailed.
- Full suite (`timeout 900 .venv/bin/python -m pytest -q -p no:cacheprovider -rfEX`): 1609 passed, 2 skipped, 1 xfailed, exit 0, 262.6s.
- `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py`: exit 0 (ruff, mypy, compileall, AST gate; only pre-existing "boundary unverified" warnings).

Caveat: the pipe test's reader thread is a daemon. If a read times out, that thread stays blocked on the fd until the process exits. The test reads one line per pipe, so this does not affect it.

## Gate 2 remediation a/c/d (2026-12-13)

Scope: `core/contracts.py` (a), Evaluator-rejected killable survivors in `sqlite_store`, `session`, `semantic` (c), and report figures that counted timeouts (d). New files: `tests/test_gate2_contracts_killers.py` (11 pass), `tests/test_gate2_remediation_killers.py` (11 pass). No `agent_system/` source changed; no existing test changed by this work; nothing committed. Measurements ran in disposable copies under `tmp/` with mutmut 3.10.0, `g2_pyproject_scope90.toml` base, `--max-children 2`. Score = killed / (killed + survived); timeouts and no-tests are not kills and are not in the score.

### (a) contracts.py

- Real module, before and after: **0 mutants**. mutmut 3.10 skips every `@property` (`file_mutation.py`, decorator rule). `CriticReport.is_passed` is the only logic and is a property, so this is a tool limit, not a scope error. The real score stays N/A.
- Proxy copy (disposable only: body of `is_passed` moved to undecorated `_is_passed_impl`, same logic): 4 mutants (`or`, `!=`, `>` for `>=`, `81.0`). Before (HEAD tests): 4 killed, 0 survived, 100%. After (plus `test_gate2_contracts_killers.py`): 4 killed, 100%. The existing `test_contracts.py` already kills all four, so the new file adds robustness, not kills.
- Killers: threshold table (80.0 inclusive, 79.999 out, 81/100 in), REJECT/WARNING with score 100 out, attribute-not-method, diagnostics do not change the gate.

### (c) Evaluator-rejected survivors

Numbering: the Evaluator's `#31/#35` came from the older `store_d` copy. In the current source the `XXTEXTXX` mutants are `_init_db` **#23** (`source_task_id`) and **#27** (`source_issue_key`). Current #31 (`XXINTEGER DEFAULT 1XX`) and #35 (`XXPRAGMA`) were already killed at HEAD. The mutants are targeted by content below.

| Mutant (current numbering) | HEAD (before) | After | Killer |
|---|---|---|---|
| sqlite `_init_db` #23 `source_task_id` `"XXTEXTXX"` | survived | **killed** | `test_migrated_source_columns_declare_text_and_integer_types` (`PRAGMA table_info` type == `TEXT`) |
| sqlite `_init_db` #27 `source_issue_key` `"XXTEXTXX"` | survived | **killed** | same test |
| sqlite `_init_db` #31 `reinforcement_count` `"XXINTEGER DEFAULT 1XX"` | killed | killed | existing `test_storage.py` legacy tests |
| sqlite `_init_db` #35 `PRAGMA` text | killed | killed | existing |
| session `create_session` #13 (`created_at=now` removed) | survived | **killed** | `test_create_session_stamps_created_and_updated_from_clock` (patched `time.time` = 1000.0) |
| session `record_token_usage` #194 `or True` | survived | **killed** | `test_record_token_usage_does_not_crash_when_reread_returns_none` (get_session -> None), plus store double `test_record_token_usage_when_row_deleted_before_reread` |
| session #199 `ta = None` | survived | **killed** | `test_record_token_usage_when_token_accounting_not_a_dict` (store double writes `"x"`) |
| session #206, 208, 211, 216, 218, 221, 226, 228, 231 (default-value changes) | survived | **all 9 killed** | `test_record_token_usage_defaults_are_zero_when_reread_lacks_keys` (store double writes `{}`, parametrized over `total_bytes`, `total_tokens_est`, `tool_calls`) |
| semantic `index_document` #37, #39, #47, #100, #106 (fallback write fields, `reinforcement_count` 2 to 3, branch inversion) | survived | **killed** | `test_index_document_mirrors_item_into_fallback_bm25`, `test_dedup_merge_keys_fallback_bm25_by_canonical_id` |
| semantic `index_document` #40-44, #48-52 (score/timestamp/metadata/source-key fields of the fallback item) | survived | **killed** (rerun, #40-44, 47-52, 100, 106 all `1`) | mirror test extended to assert `score`, `timestamp`, `metadata`, `source_task_id`, `source_issue_key`, `reinforcement_count` |

Still surviving on purpose (Evaluator-approved equivalents, not killed): `create_session` #10 and #14 (`updated_at` overwritten by `save_session`).

Killers: 11 in `tests/test_gate2_remediation_killers.py`. The session store doubles wrap `execute_with_retry` and fire once, right after the first transaction commits, which simulates a concurrent write between commit and re-read. `record_token_usage` leaves the timing-dependent `or True` case deterministic.

### Scores (raw, killed / (killed + survived), HEAD unless noted)

| Module | HEAD before (K/S) | Raw before | After, with remediation (K/S) | Raw after | Note |
|---|---|---|---|---|---|
| `core/session.py` | 305 / 54 (359) | 85.0% | 317 / 42 (359) | 88.3% | target 90 not reached; 42 remaining include `delete_session`/`list_sessions` case-only mutants and `create_session` #10/#14 |
| `core/truncator.py` | 210 / 65 (+5 timeout) | 76.4% | not re-measured after | - | HEAD numbering (includes the `truncate_json` recount fix); the audit's 77.0% was on the pre-38381a7 copy. Timeouts excluded |
| `storage/sqlite_store.py` | 103 / 24 (127, earlier run; store_d numbering) | 81.1% (earlier) | 105 / 22 (127) | 82.7% | full HEAD sqlite re-run not done; the 81.1% is the earlier figure |
| `memory/semantic.py` | 981 / 100 (1081) | 90.7% | 986 / 95 (1081) | 91.2% | PASS |
| `core/contracts.py` (real) | N/A (0 mutants) | N/A | N/A (0 mutants) | N/A | mutmut skips `@property` |
| `core/contracts.py` (proxy) | 4 / 0 | 100% | 4 / 0 | 100% | see (a) |

Note: the session after figures are from the complete after-run, not the partial killed-only check.

### (d) Timeout-counted figures corrected

- `ingestion.py` (sdk): the "489 killed" figure already excluded timeouts. Checked against `sdk_r2` meta: exit 1 = 489 killed, exit 0 = 53 survived, exit -24 = 4 timeouts. The row said "4 timeouts counted as detected", which was wrong. Corrected to "4 timeouts excluded from kills and denominator"; score 90.2% (489 / 542) stands.
- Other sdk rows rechecked from `sdk_r2` meta, no timeout counted: installer 563/33 (94.5%), registry 231/16 (93.5%), wizard 265/19 (93.3%), contracts 26/0 (100%).
- Not changed: `cli/main.py` "87.5%" row (1837 / 2098 = 87.56%, rounds to 87.6%). Noted, not a timeout issue.

### Verification

- New tests: 22 pass (`contracts` 11, `remediation` 11).
- Full suite (`timeout 900 .venv/bin/python -m pytest tests -q -p no:cacheprovider`, with `AGENT_SYSTEM_NO_EMBED=1` and temp DB/hypothesis dirs): **1631 passed, 2 skipped, 1 xfailed, exit 0**, 177 s. Includes other workers' uncommitted files.
- `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py`: **exit 0**.

### Product bugs found

None new. Observed, not fixed (source off-limits):
- `record_token_usage` returns zeros (not the stored values) when the re-read finds no row or a non-dict `token_accounting`. The write already succeeded, so the return can disagree with storage after a concurrent write. Behavior is pinned as "does not crash, returns defaults" rather than as a correctness claim.
- `SessionManager.record_token_usage` and `create_session` survivors are the documented equivalents above.

## Gate 2 reasoning killers (2026-12-14)

Measured: mutmut 3.10.0 on HEAD `a811050` (`tests/test_gate2_reasoning_killers.py` is already tracked at HEAD), in a disposable copy `tmp/rsn_g2/src` (`git archive HEAD`, base `g2_pyproject_scope90.toml` with `only_mutate` set to the four `agent_system/reasoning/` files). Python 3.14.4 in a fresh venv under `tmp/rsn_g2/venv` (the source uses 3.14-only `except A, B:` syntax, so 3.11 fails at collection). `mutmut run --max-children 2`, 689 mutants, 278 s. No mutmut run in the worktree; `.venv` untouched; no `agent_system/` change; nothing committed. Score = killed / (killed + survived), timeouts excluded. The mutant set matches the earlier before-run denominators (139 / 223+2 / 278 / 47 = 689).

Mutant id = `agent_system.reasoning.<module>.<function>__mutmut_<n>`, shortened here to `<module>:<function>__mutmut_<n>`.

### Scores

| File | Before raw | After raw (K / K+S) | Timeouts (excluded) | Survivors | EQUIVALENT claims | SURVIVOR (no claim) |
|---|---|---|---|---|---|---|
| `reasoning/astar.py` | 67.6 | **93.5** (130 / 139) | 0 | 9 | 7 | 2 |
| `reasoning/graph.py` | 61.0 | **91.5** (204 / 223) | 2 | 19 | 16 | 3 |
| `reasoning/mcts.py` | 54.7 | **89.6** (249 / 278) | 0 | 29 | 8 | 21 |
| `reasoning/transition.py` | 66.0 | **85.1** (40 / 47) | 0 | 7 | 1 | 6 |
| all four | - | **90.7** (623 / 687) | 2 | 64 | 32 | 32 |

Earlier claims that did not hold: `astar:_zero_heuristic__mutmut_1` (witnessed non-equivalent); `graph:prune_subgraph__mutmut_16/26/27` (observable through caller-held pruned `ThoughtNode` objects); all `transition` hash-only claims except `apply` (a set-vs-frozenset membership witness); MCTS uniform-shift and `k=2` claims (IEEE rounding and RNG-stream divergence). Full reasons in the table.

Witness runs (`tmp/rsn_g2/witness.py`, outside the worktree):
- astar: default heuristic 0.0 gives plan `[A2]` (cost 0.3); with heuristic 1.0 it gives `[A1]` (cost 0.30000000000000004). `0.3 + 1.0 == 0.30000000000000004 + 1.0` in IEEE, so the f-tie is broken by the counter.
- transition: `x = StateNode("s", {"x": {1}})`, `y = StateNode("s", {"x": frozenset({1})})`. `x == y` is True, `hash(x) == hash(y)` is False, and `y in {x}` is False at HEAD. The `attr_items = None` mutant makes the hashes equal, so membership becomes True.
- mcts: `evaluation_fn` returning `-inf` gives plan `None` at HEAD with no exception. The `children[1]` mutant would raise `IndexError` on the same path (reasoned from the code, not executed on the mutant).

Residual risk: `mcts.py` uses unseeded `random`. No MCTS survivor is claimed equivalent on statistical grounds. Every MCTS verdict below is either a deterministic argument or SURVIVOR.

### Per-id table

| id | diff | verdict | proof / reason |
|---|---|---|---|
| astar:_zero_heuristic__mutmut_1 | `return 0.0` -> `1.0` | SURVIVOR | Witnessed: plan changes from `[A2]` to `[A1]`. Shift-invariant in exact arithmetic, but `+1.0` merges f values under IEEE rounding, so the counter tie-break can change. |
| astar:plan__mutmut_5 | `counter = 0` -> `1` | EQUIVALENT | Counter is only a unique tie-breaker; every entry is shifted by +1, so the heap order is identical and the value is never output. |
| astar:plan__mutmut_40 | drop `status="PENDING"` | EQUIVALENT | `ActionStep.status` defaults to `"PENDING"` (contracts.py:61). |
| astar:plan__mutmut_79 | prune `best_cost.get(state_id)` -> `get(None)` | SURVIVOR | Equal to HEAD when h is identically 0: a stale entry has strictly larger f, so the better entry pops first; its successors fail `new_g < best_cost`; `expansions` is incremented before the prune in both. Not proven for an arbitrary `heuristic_fn` under IEEE f-ties. Repo callers never pass `heuristic_fn`. |
| astar:plan__mutmut_80 | `get(state_id, inf)` -> `get(state_id, None)` | EQUIVALENT | `best_cost[state_id]` is set at the initial state and at every push, and keys are never deleted, so the default is never read. |
| astar:plan__mutmut_82 | `get(state_id, )` | EQUIVALENT | Same as _80 (default None). |
| astar:plan__mutmut_85 | `float("inf")` -> `float("INF")` | EQUIVALENT | `float()` parses case-insensitively; the value is identical. |
| astar:plan__mutmut_119 | `float("inf")` -> `float("INF")` in relaxation | EQUIVALENT | Same as _85. |
| astar:plan__mutmut_123 | `counter += 1` -> `+= 2` | EQUIVALENT | Counter values are still strictly increasing in push order and used only as unique tie-breakers, so the pop order is identical. |
| graph:_is_reachable__mutmut_3 | `stack.pop()` -> `None` | TIMEOUT (excluded) | Not equivalent: the result is always False, so `add_edge` accepts cycles. Not counted as a kill. |
| graph:_is_reachable__mutmut_7 | `visited.add(curr)` -> `add(None)` | EQUIVALENT (output; perf only) | Graph is acyclic (`add_edge` rejects cycles; induction over edits). Without `visited` the DFS still terminates on a DAG and reaches the same set, so the return value is identical. |
| graph:_is_reachable__mutmut_11 | `_adj.get(curr, set())` -> `get(curr, None)` | EQUIVALENT | `curr` is always a node id, and `_adj` keys equal `nodes` keys (set in `add_node`, popped together in `prune`), so the default is never read. |
| graph:_is_reachable__mutmut_13 | `get(curr, )` | EQUIVALENT | Same as _11. |
| graph:topological_sort__mutmut_11 | `get(curr, set())` -> `get(curr, None)` | EQUIVALENT | The queue holds only node ids, all keys of `_adj`. |
| graph:topological_sort__mutmut_13 | `get(curr, )` | EQUIVALENT | Same as _11. |
| graph:topological_sort__mutmut_21 | `RuntimeError(msg)` -> `RuntimeError(None)` | EQUIVALENT | Dead branch: on an acyclic graph Kahn's pass emits every node, so `len(sorted) != len(nodes)` is never true. |
| graph:topological_sort__mutmut_22 | message -> `"XX...XX"` | EQUIVALENT | Same dead branch as _21. |
| graph:topological_sort__mutmut_23 | message lower-cased | EQUIVALENT | Same dead branch. |
| graph:topological_sort__mutmut_24 | message upper-cased | EQUIVALENT | Same dead branch. |
| graph:prune_subgraph__mutmut_3 | `stack.pop()` -> `None` | TIMEOUT (excluded) | Not equivalent: `to_remove == {None}`, so the target is never removed. Not counted as a kill. |
| graph:prune_subgraph__mutmut_16 | first loop `and` -> `or` | SURVIVOR | Graph-level state is identical, but the body also runs for pruned parents and mutates their `children_ids`. Observable only through caller-held pruned `ThoughtNode` objects. |
| graph:prune_subgraph__mutmut_22 | `_adj.get(nid, set())` -> `get(None, set())` (2nd loop) | EQUIVALENT | Closure: `to_remove` contains every `_adj` successor of each member, so `cid not in to_remove` is always False in the original. The second loop never executes its body, and the mutant iterates nothing. |
| graph:prune_subgraph__mutmut_26 | 2nd loop `and` -> `or` | SURVIVOR | Body now runs for pruned `cid`s and mutates their `parent_ids` (`_rev_adj` is popped later). Observable only through held references. |
| graph:prune_subgraph__mutmut_27 | `cid not in to_remove` -> `cid in to_remove` | SURVIVOR | Same mechanism as _26: the body now runs on pruned nodes. |
| graph:prune_subgraph__mutmut_28 | 2nd loop `in` -> `not in` in `_rev_adj` test | EQUIVALENT | Closure makes `cid not in to_remove` False, so the conjunction is False in both versions. |
| graph:prune_subgraph__mutmut_29 | `discard(nid)` -> `discard(None)` (dead body) | EQUIVALENT | Body is dead by closure. |
| graph:prune_subgraph__mutmut_30 | `in` -> `not in` (dead body) | EQUIVALENT | Dead by closure. |
| graph:prune_subgraph__mutmut_31 | `remove(nid)` -> `remove(None)` (dead body) | EQUIVALENT | Dead by closure. |
| graph:from_dict__mutmut_21 | drop `parent_ids=[]` | EQUIVALENT | `ThoughtNode.parent_ids` defaults to `list` (contracts.py:68). |
| graph:from_dict__mutmut_22 | drop `children_ids=[]` | EQUIVALENT | `ThoughtNode.children_ids` defaults to `list` (contracts.py:69). |
| mcts:plan__mutmut_16 | drop `steps=[]` in early return | EQUIVALENT | `Plan.steps` defaults to `list` (contracts.py:81). |
| mcts:plan__mutmut_51 | `math.log(max(1, visits))` -> `max(2, ...)` | EQUIVALENT | A node's children count never exceeds its visits (each child creation backprops through its parent in the same iteration). At visits=1 there is one child, so selection returns that child whatever `exp_coeff` is. Identical for visits >= 2. |
| mcts:plan__mutmut_55 | `best_node = None` -> `""` | EQUIVALENT | `"" or x` and `None or x` both fall back to `children[0]`; any assignment overrides the initial value. |
| mcts:plan__mutmut_59 | `float("-inf")` -> `float("-INF")` | EQUIVALENT | `float()` is case-insensitive; same value. |
| mcts:plan__mutmut_62 | visits==0 branch: `best_node = c` -> `None` | EQUIVALENT | Dead: each child is created and then backpropagated in its creation iteration, so `visits >= 1` at selection. |
| mcts:plan__mutmut_63 | visits==0 branch: `break` -> `return` | EQUIVALENT | Dead branch, same as _62. |
| mcts:plan__mutmut_67 | priors term `/ (1+visits)` -> `* (1+visits)` | SURVIVOR | Changes selection scores whenever priors are supplied. Rollouts are random; no claim. |
| mcts:plan__mutmut_72 | `priors.get(name, 0.0)` -> default `1.0` (selection) | SURVIVOR | Changes scores for actions absent from priors when priors are set. |
| mcts:plan__mutmut_74 | `(1.0 + visits)` -> `(2.0 + visits)` | SURVIVOR | Changes the prior term when priors are set. |
| mcts:plan__mutmut_76 | `else 0.0` -> `else 1.0` (prior term) | SURVIVOR | Uniform +1.0 on all children in exact arithmetic, but IEEE rounding can flip the strict `>` on near-ties. |
| mcts:plan__mutmut_80 | `total_value / visits` -> `total_value * visits` | SURVIVOR | Changes selection. |
| mcts:plan__mutmut_83 | `score > best_score` -> `>=` | SURVIVOR | On exact ties the later child wins, so the tree differs. |
| mcts:plan__mutmut_88 | fallback `children[0]` -> `children[1]` | SURVIVOR | Fallback is reached when every score is `-inf` (`-inf > -inf` is False). With one child the original picks it; the mutant raises `IndexError`. Reasoned, not run. |
| mcts:plan__mutmut_116 | `sim_reward = 0.0` -> `1.0` | SURVIVOR | Adds +1 per visit to each node's total, a uniform Q shift in exact arithmetic. IEEE rounding can change strict-`>` ties. |
| mcts:plan__mutmut_139 | weights `max(0.1, ...)` -> `max(1.1, ...)` | SURVIVOR | Changes rollout action distribution when priors are set. |
| mcts:plan__mutmut_141 | weights `1.0 +` -> `2.0 +` | SURVIVOR | Same as _139. |
| mcts:plan__mutmut_142 | weights `* 0.1` -> `/ 0.1` | SURVIVOR | Same as _139. |
| mcts:plan__mutmut_143 | weights `get(a.name)` -> `get(None)` | SURVIVOR | Weights become uniform instead of prior-weighted. |
| mcts:plan__mutmut_147 | weights `get` default `0.0` -> `1.0` | SURVIVOR | Weights change for actions absent from priors. |
| mcts:plan__mutmut_148 | weights `* 0.1` -> `* 1.1` | SURVIVOR | Same as _139. |
| mcts:plan__mutmut_155 | drop `k=1` | EQUIVALENT | `random.choices` defaults to `k=1`; identical call and identical RNG draws. |
| mcts:plan__mutmut_156 | `k=1` -> `k=2` | SURVIVOR | The first draw has the same distribution, but each rollout step consumes an extra RNG value, so seeded streams diverge. Not equivalent. |
| mcts:plan__mutmut_165 | `sim_reward += r` -> `= r` | SURVIVOR | Drops earlier step rewards from the rollout reward. |
| mcts:plan__mutmut_166 | `sim_reward += r` -> `-= r` | SURVIVOR | Flips the sign of step rewards. |
| mcts:plan__mutmut_171 | `+= 100.0` -> `= 100.0` (goal) | SURVIVOR | Discards accumulated step rewards when the goal is reached after at least one step. |
| mcts:plan__mutmut_173 | goal reward `100.0` -> `101.0` | SURVIVOR | Shifts the goal reward on goal rollouts only. |
| mcts:plan__mutmut_174 | `sim_reward += eval` -> `= eval` | SURVIVOR | Discards step rewards on non-goal rollouts. |
| mcts:plan__mutmut_181 | `visits += 1` -> `+= 2` | SURVIVOR | `total/visits` changes non-uniformly, and visits choose the final trajectory. |
| mcts:plan__mutmut_213 | drop `status="PENDING"` | EQUIVALENT | `ActionStep.status` defaults to `"PENDING"`. |
| transition:_make_hashable__mutmut_3 | dict values -> `_make_hashable(None)` | SURVIVOR | Planners never hash `StateNode` (they key by `state_id`). Set/dict membership changes only for equal dicts whose values are equal but hash-mismatched (set vs frozenset), a pre-existing hash-contract gap. |
| transition:_make_hashable__mutmut_5 | sequence elements -> `_make_hashable(None)` | SURVIVOR | Same class as _3. |
| transition:_make_hashable__mutmut_7 | `repr(val)` -> `repr(None)` | SURVIVOR | Same class (unhashable values only). |
| transition:__hash____mutmut_1 | `attr_items = None` | SURVIVOR | Witnessed: `x == y`, original hashes differ, `y in {x}` is False; the mutant makes the hashes equal, so membership becomes True. |
| transition:__hash____mutmut_4 | sorted items use `_make_hashable(None)` | SURVIVOR | Same class as _1 (keys only). |
| transition:__hash____mutmut_5 | `return hash(None)` | SURVIVOR | Same class as _1 (constant hash). |
| transition:ActionDefinition.apply__mutmut_13 | drop `is_terminal=False` | EQUIVALENT | `StateNode.is_terminal` defaults to `False`, and `apply` always passed `False`. |

Timeouts are excluded from the score. They are not kills and not equivalences. Both are non-equivalent (see table).

### Verification

- Raw counts from `mutmut results --all true`: astar 130 killed / 9 survived; graph 204 / 19 (+2 timeouts); mcts 249 / 29; transition 40 / 7. Total 623 killed / 64 survived / 2 timeouts = 689.
- Artifacts (outside the worktree): `tmp/rsn_g2/results.txt`, `tmp/rsn_g2/all.txt`, `tmp/rsn_g2/diffs.txt`, `tmp/rsn_g2/run.log`, `tmp/rsn_g2/witness.py`.
- Not done: no fresh test-suite run in the worktree (this section changes only the report).

## Gate 2 final conditions (2026-12-14)

Scope: close the conditions in the Evaluator re-review (`evg2_final_verdict.md`). Test files only: `tests/test_gate2_reflection_killers.py`, `tests/test_gate2_remediation_killers.py`, `tests/test_gate2_sdk_killers.py`. No `agent_system/` change. Disposable copies: `g2fin_*` under `tmp/`. mutmut 3.10.0, base config `g2_pyproject_scope90.toml` with `only_mutate` set per module, `--max-children 4` (3 for the current-tree re-runs). Raw = killed / (killed + survived); timeouts and suspicious excluded.

### Per-condition result

1. **Reflection (mutant 154).** Added `assert isinstance(res.patched, bool)` to `test_unresolvable_diagnostics_stop_immediately`. Replacing the return's `patched_any` with `None` in a disposable copy now fails the test (killed). Current reflector: 473 killed / 31 survived (504), raw 93.8%.
2. **Ingestion CRLF witness (`sdk/ingestion.py:142`, `:153`).** Added two OS-independent tests in `tests/test_gate2_sdk_killers.py`. `_windows_text_mode` patches `Path.open` so `newline=None` writes translate to CRLF, as on Windows. The tests assert on-disk bytes have no `\r`, and that `rules_bytes == len(raw) == st_size`. The AGENTS.md test forces the symlink fallback (`symlink_to` raises). Proof in a disposable copy with the fix reverted: removing `newline="\n"` on line 142 fails both CRLF tests; on line 153 it fails the AGENTS.md test. Restored copy verified byte-identical.
3. **Truncator.** Added `test_truncate_json_counts_keys_dropped_after_oversized_nested_value` (`truncate_json({'k'*80: {...}}, 150) == {'_omitted': '1 keys'}`, HEAD output verified) and `test_truncate_payload_list_at_one_byte_budget_is_empty_string` (HEAD returns `""`, verified). Mutant #49 (`candidate_dict[k] = None`) is now killed; #50 is also killed.
   - **#36 WITHDRAWN: it is killable, not equivalent.** The earlier argument (random search found 0 differences) missed the exact-budget case. Killed by `test_truncate_json_dict_omitted_count_at_exact_budget_116`: `truncate_json({"a": {"x": "y"*100}, "b": 1}, 116) == {"_omitted": "2 keys"}` (HEAD output verified). The `>`→`>=` mutant at `truncator.py:134` fails this test. The brief's "`truncate_payload` fallbacks=None" is not a mutant in this numbering; no such mutant exists in the run.
4. **Scratchpad no-test mutants.** The "12 no-tests" figure comes from the report's "before" column (line 169 above, pre-remediation tests). At a811050 a fresh run gives 88 mutants: 81 killed, 7 survived, 0 no-tests, 0 timeouts. The 7 survivors are all in the EQ claims listed in the storage/memory section above (`__init__` #2, `_get_bucket` #4 and #5, `_fit_value` #2, #11, #14, #21). Raw 92.0%; no-tests counted as survivors: 81/88 = 92.0%, unchanged.
5. **Session `record_token_usage` #16 (`usage_pct = None` to `""`): equivalent.** `execute_with_retry(_apply, immediate=True)` uses the default `max_retries=5`, so the loop runs at least once. It returns only after `_apply` completes; `_apply` assigns `usage_pct` from `context_usage(...)`, which always returns a float (NaN for invalid windows, never None). The initial value is never observable, and the `if usage_pct is None` fallback is dead in both versions.
   - **sqlite `get_connection` #6 and #9 (`timeout=10.0` removed, or changed to 11.0): NOT equivalent. The earlier report claim is withdrawn.** `PRAGMA journal_mode=WAL` runs before `PRAGMA busy_timeout=5000`, so the connect timeout governs the journal-mode switch under contention. Killed by `test_get_connection_uses_ten_second_busy_timeout` (spy on `sqlite3.connect` kwargs; the kwarg is what the code promises, so this is a config pin, not a timing test).
   - **sqlite `execute_with_retry` #4 (`last_error = None` to `""`): killed.** Two tests: `max_retries=0` must report `...retries: None`, and exhaustion must report the last lock error text. Proven in a disposable copy: the mutant fails the zero-attempts test.
   - Three sqlite `_init_db` survivors that were not itemized before (#24, #28: declared type `"text"`; #37: `PRAGMA TABLE_INFO`) are in the same class as the claimed #32/36/40. Checked: SQLite canonicalises declared types (`ALTER TABLE ... text` reads back `TEXT`) and keyword case is irrelevant.
6. **Re-measurement at a811050 (stale modules, copies `g2fin_<name>`, 4 children).** All 10 finished within 40 min:

| Module | Killed / Survived (total) | Raw | Note |
|---|---|---|---|
| core/budget.py | 42 / 1 (43) | 97.7% | verdict figure matches |
| memory/semantic.py | 996 / 85 (1081) | 92.1% | verdict had 91.2% (986/95); figure updated, not explained by a source change |
| memory/episodic.py | 91 / 15 (106) | 85.8% | verdict figure matches |
| memory/scratchpad.py | 81 / 7 (88) | 92.0% | 0 no-tests; see condition 4 |
| mcp/server.py | 218 / 3 (223) | 98.6% | 1 timeout, 1 suspicious; verdict had 218/2 of 220 |
| mcp/tools.py | 909 / 37 (946) | 96.1% | verdict figure matches |
| reasoning/priors.py | 102 / 15 (117) | 87.2% | verdict figure matches |
| reflection/critic.py | 169 / 15 (184) | 91.8% | verdict figure matches |
| cli/main.py | 1837 / 261 (2098) | 87.6% | verdict figure matches |
| skills/registry.py | 455 / 47 (502) | 90.6% | verdict figure matches |

   Modules not re-measured stay marked stale (measured at a811050, verdict run).
7. **Embedder target label: kept at 90%, not changed to 85%.** `contract.md:39` assigns `memory/*` to the 90% group, and `contract.md:35` lists `memory/{semantic,episodic,scratchpad}` at 90%. The contract never names `memory/embedder.py` in the 85% group. The verdict's "85% (contract)" label is not supported by the contract text. Result 79/79 (100%) passes either way. Please confirm with the Evaluator. The same applies to `core/contracts.py` (`core/*` is 90% at `contract.md:39`; the verdict's 85% label is unsupported).
8. **contracts.py N/A (`core/contracts.py`).** Recorded as N/A: mutmut 3.10 emits zero mutants for `@property` bodies, and the only logic (`CriticReport.is_passed`) is a property. The proxy copy (undecorated body) scored 4/4. The coordinator relayed this as a user decision on 2026-12-14. That relay is not user consent I can verify in this session, so the deviation is recorded as "N/A, user-approved deviation (relayed; confirm)".
9. **truncate_json byte cap for max_bytes 0-1 (verdict residual, coordinator request B).** NOT executed in this commit. The coordinator asked for a source fix in `agent_system/core/truncator.py`. The original brief forbids `agent_system/` changes, and the approval came through an agent message, not from the user directly. Needs the user's own confirmation before a source change. The defect is reproduced: `truncate_json({"a": "x"*40}, 0 or 1)` returns `{}`/`[]` (2 bytes), which violates the byte cap. `truncate_payload("[1,2]", 1) == ""` at HEAD. Residual note: open product defect.

### Final per-module table (raw at HEAD unless noted; adjusted = equivalence claims approved in EVG5)

Target per contract line 35/39. Rows for the four modules (session, truncator, sqlite, episodic) and the 13 package files were measured fresh at HEAD `4109e38`; see `equivalence-ledger.md`. "Measured" column: `a811050 (this run)` = fresh mutmut run in this review; `current tree` = re-run after this commit's test edits; `stale (measured at a811050)` = verdict run, not re-run.

| Module | Target | Killed / survived (total) | Raw | Adjusted | Status | Measured |
|---|---|---|---|---|---|---|
| core/budget.py | 90 | 42 / 1 (43) | 97.7% | 97.7% | PASS | a811050 (this run) |
| core/session.py | 90 | 317 / 42 (359) | 88.3% | 100% (42 matched-EQ by content, approved EVG5; incl. record_token_usage #16) | FAIL raw; PASS adjusted (approved EVG5) | 4109e38 (fresh, `equivalence-ledger.md`) |
| core/truncator.py | 90 | 216 / 65 (+5 timeout) | 76.9% | 100% (65 matched-EQ by content, approved EVG5: 62 audit + 3 line-124) | FAIL raw; PASS adjusted (approved EVG5) | 4109e38 (fresh, `equivalence-ledger.md`); supersedes 213/62 = 77.5% |
| core/contracts.py | 90 | 0 real; proxy 4 / 0 | N/A | N/A | N/A — approved directly by the user on 2026-12-14 | stale (measured at a811050; source unchanged, re-run before release) |
| storage/sqlite_store.py | 90 | 108 / 19 (127) | 85.0% | 100% (19 matched-EQ by content, approved EVG5; incl. 3 declared-type) | FAIL raw; PASS adjusted (approved EVG5) | 4109e38 (fresh, `equivalence-ledger.md`) |
| memory/semantic.py | 90 | 996 / 85 (1081) | 92.1% | 92.1% | PASS | a811050 (this run) |
| memory/episodic.py | 90 | 91 / 15 (106) | 85.8% | 100% (15 matched-EQ by content, approved EVG5) | FAIL raw; PASS adjusted (approved EVG5) | 4109e38 (fresh, `equivalence-ledger.md`) |
| memory/scratchpad.py | 90 | 81 / 7 (88; 0 no-tests) | 92.0% | 92.0% (raw; adjusted withdrawn: no approved ledger rows) | PASS | a811050 (this run) |
| memory/embedder.py | 90 | 79 / 0 (79) | 100% | 100% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| mcp/server.py | 90 | 218 / 3 (223; 1 timeout, 1 suspicious) | 98.6% | 98.6% | PASS | a811050 (this run) |
| mcp/tools.py | 90 | 909 / 37 (946) | 96.1% | 96.1% | PASS | a811050 (this run) |
| metrics.py | 90 | 1011 / 13 (1024) | 98.7% | 98.7% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| reasoning/astar.py | 85 | 130 / 9 (139) | 93.5% | 93.5% (raw; adjusted withdrawn: no approved ledger rows) | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| reasoning/graph.py | 85 | 204 / 19 (223; 2 timeout) | 91.5% | 91.5% (raw; adjusted withdrawn: no approved ledger rows) | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| reasoning/mcts.py | 85 | 249 / 29 (278) | 89.6% | 89.6% (raw; adjusted withdrawn: no approved ledger rows; unseeded RNG residual) | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| reasoning/transition.py | 85 | 40 / 7 (47) | 85.1% | 85.1% (raw; adjusted withdrawn: no approved ledger rows) | PASS (narrow) | stale (measured at a811050; source unchanged, re-run before release) |
| reasoning/priors.py | 85 | 102 / 15 (117) | 87.2% | 87.2% | PASS | a811050 (this run) |
| reflection/reflector.py | 85 | 473 / 31 (504) | 93.8% | 93.8% | PASS | current tree |
| reflection/critic.py | 85 | 169 / 15 (184) | 91.8% | 91.8% | PASS | a811050 (this run) |
| reflection/llm_patcher.py | 85 | 101 / 0 (101) | 100% | 100% | PASS (live call untested) | stale (measured at a811050; source unchanged, re-run before release) |
| reflection/adapters/config_rules.py | 85 | 340 / 10 (350) | 97.1% | 97.1% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| reflection/adapters/python_ast.py | 85 | 352 / 38 (390) | 90.3% | 90.3% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| sdk/ingestion.py | 85 | 497 / 53 (552; 2 timeout) | 90.4% | 90.4% | PASS | current tree |
| sdk/installer.py | 85 | 563 / 33 (596) | 94.5% | 94.5% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| sdk/registry.py | 85 | 231 / 16 (247) | 93.5% | 93.5% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| sdk/scanner.py | 85 | 554 / 60 (614) | 90.2% | 90.2% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| sdk/wizard.py | 85 | 265 / 19 (284) | 93.3% | 93.3% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| sdk/contracts.py | 85 | 26 / 0 (26) | 100% | 100% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| skills/registry.py | 85 | 455 / 47 (502) | 90.6% | 90.6% | PASS | a811050 (this run) |
| distillation/distiller.py | 85 | 230 / 15 (245) | 93.9% | 93.9% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| cli/main.py | 80 | 1837 / 261 (2098) | 87.6% | 87.6% | PASS | a811050 (this run) |
| doctor.py | 80 | 303 / 38 (341) | 88.9% | 88.9% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| flow.py | 80 | 39 / 0 (39) | 100% | 100% | PASS | stale (measured at a811050; source unchanged, re-run before release) |
| cli/__init__.py | 80 | 4 / 0 (4) | 100% | 100% | PASS | 4109e38 (fresh, run `rec_pkg_init`; same numbers) |
| agent_system/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/__main__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/cli/__main__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/core/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/distillation/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/mcp/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/memory/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/reasoning/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/reflection/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/reflection/adapters/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/sdk/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/skills/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |
| agent_system/storage/__init__.py | 80 / 85 / 90 (by group) | 0 mutants | N/A | N/A | N/A (0 mutants generated; import or entry file) | 4109e38 (fresh, run `rec_pkg_init`) |

Open items:
- Equivalence claims (`equiv_audit.md` and the sections above) are not accepted until the Evaluator approves them. Adjusted columns depend on that.
- sqlite `get_connection` #6/#9 are killed (claim withdrawn); see condition 5.
- `truncate_json` byte cap for max_bytes 0-1: FIXED in 763b87b (condition 9 closed; see "truncate_json byte cap fix" below).
- Commit trailer: 2d304c1 carries `Co-Authored-By: Claude Haiku 5.5`; the author was Opus 5.5. Not rewritten (no force-push). Later commits use the correct trailer.
- Timeouts and suspicious mutants are excluded from denominators, as before.

## truncate_json byte cap fix (2026-12-14)

- Residual risk closed: `truncate_json` returned `{}` / `[]` (2 bytes) for `max_bytes` 0-1, violating the cap. Fixed in `agent_system/core/truncator.py` (the two fallbacks return `""` when `max_bytes < 2`). Contract: `tasks/deep-testing/source-fix-contract.md`, section "truncate_json byte cap for max_bytes < 2".
- Proof: 16 new `truncate_json` cap tests failed at HEAD and pass now. `truncate_payload` output is byte-identical to HEAD at budgets 0 and 1 (40,000 comparisons) and at budgets >= 2 (`truncate_json` / `truncate_payload` / `truncate_text`, 180,000 comparisons against a HEAD copy, 0 differences).
- Callers: `truncate_payload` only (`mcp/tools.py`, `memory/scratchpad.py`); none uses budgets below 2 in production. Residual: the raw `truncate_json` return at budgets 0-1 is `""`, which is not valid JSON (no JSON value fits in 0-1 bytes).

## 2026-12-14 close-out: budget-2 pin and #36 witness

- Added `test_truncate_json_list_at_two_byte_budget_is_empty_list` (`truncate_json([1,2,3], 2) == []`) and `test_truncate_json_dict_omitted_count_at_exact_budget_116` (#36 witness) in `tests/test_gate2_remediation_killers.py`.
- Disposable copies, new tests run: `>`→`>=` at `truncator.py:134` is KILLED (witness fails, 1 failed / 18 passed). HEAD and the copies pass the other 18.
- `max_bytes >= 2` at `truncator.py:124` → `> 2` and `>= 3`: both SURVIVE. The mutants are equivalent at budget 2. The `[]` fallback is only reached when `max_bytes < 2`, because for budget 2 the empty list already fits and the loop returns it directly. Evidence: 60,000 seeded random nested inputs at budget 2 give an identical output hash for HEAD and both mutants. The brief's expectation that these mutants are killed does not hold. The budget-2 test pins behavior, but it does not kill them. Not yet independently approved as equivalent.

## Superseded figures (2026-12-14 cleanup at HEAD 4109e38)

Older numbers above stay as dated history. Use the final per-module table and `tasks/deep-testing/equivalence-ledger.md`. Superseded:
- session: 84.9% (305/54, copy run at a811050) and the "Adjusted 100% (54 claimed)" note. Current: 88.3% (317/359) at 4109e38.
- truncator: 77.0% (211/63), 77.5% (213/62, +5), and "raw recomputed from 212/63 = 77.1%". Current: 76.9% (216/65, +5 timeouts) at 4109e38.
- sqlite: 81.1% (103/127, store_d copy), "Adjusted 97.1% (103/106)", and "sqlite 81.1%" in the storage/memory section. Current: 85.0% (108/127) raw at 4109e38; adjusted 100% approved EVG5.
- semantic: 90.7% (981/1081). Current verdict run: 92.1% (996/85).
- Equivalence ID lists in the storage/memory and session sections (e.g. sqlite `_init_db` #23/#27, `get_connection` #6/#9, episodic `get_traces` #23-40 and `lookup_recipe` #10-29) are keyed by old ids. Superseded by the content-keyed matches in `equivalence-ledger.md`. `get_connection` #6 and #9 are killed.
- core/contracts.py: "relayed; confirm" is replaced by "N/A — approved directly by the user on 2026-12-14".
- Header status "HARD GATE 2 BLOCKED / NOT ACCEPTED": superseded by "pending Evaluator final verdict".
- Gate 2 close-out item "line-124 mutants not yet independently approved": the Evaluator's verdict (finding 3) confirmed the `> 2` / `>= 3` pair; the ledger proof covers all three line-124 mutants.

## Commit attribution note (EVG5 closure)

- `2d304c1` and `34d489b` carry `Co-Authored-By: Claude Haiku 5.5 <noreply@anthropic.com>`.
- The project convention is `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (used by `4109e38` and `763b87b`).
- Not rewritten: no force-push. New commits on this branch use the project convention.
