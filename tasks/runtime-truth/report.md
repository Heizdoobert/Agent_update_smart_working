# Runtime Truth: Final Report for HARD GATE 2

Branch: `feat/runtime-truth-gate2` (from `origin/feat/runtime-truth-s6` at `7e24a27`). Base: `38381a7`. Generator run: 2026-12-15.

[ASSUMPTION: no 8-section list is defined in `plan.md`, `contract.md`, `docs/THREE-AGENT-HARNESS.md` or `.agent/rules.md` (the harness `report.md` in `docs/THREE-AGENT-HARNESS.md:52` is a different artifact). The fallback list from the task brief is used, in its order.]

This report is evidence for the Evaluator. It does not record a gate verdict. The gate verdict belongs to the independent Evaluator and then to the user (contract rule 8).

## 1. Objective and scope

- Objective (`plan.md`, Goal): make the MCP runtime observable and provably fault-tolerant without changing behavior for existing users. Add an off-by-default stdlib event channel, correlate MCP requests, emit classified events for violations that were only printed or swallowed, and prove containment with fault and replay tests.
- In scope: `agent_system/core/events.py` (new), a call-site and helper in `agent_system/mcp/server.py`, one emit block and one guarded helper in `agent_system/mcp/tools.py`, tests, flag ledger `docs/reference/flags.md`.
- Out of scope (`plan.md`, Scope and N/A): rollout, canary, auto-rollback, metrics export, dashboards, distributed tracing, planner determinism, the removed flag JSON loader (`1977543`), and `truncate_json` / `_init_db` / `execute_with_retry` (contract rule 7).
- Diff vs base, `git diff --stat 38381a7 HEAD -- agent_system tests scripts docs`: 12 files, +1707 / -6. No change to `agent_system/core/truncator.py` or `agent_system/storage/sqlite_store.py`. No change to `tests/golden/` after creation (12 lines added by Slice 0, `c50dfe2`).

## 2. Changes by slice with commits

Commits are from `git log 38381a7..HEAD`. Evaluator verdicts are in `/home/alexheiz/.claude/jobs/ae784125/tmp/`. Approval dates are from `tasks/runtime-truth/todo.md`.

| Slice | Change | Commits (oldest first) | Evaluator verdict | Approval |
|---|---|---|---|---|
| 0 | Golden MCP responses, timing baseline (test only) | `c50dfe2` (Haiku trailer), `bf467f0`, `2c8b54f` | `ev0_slice0_verdict.md` PASS WITH CONDITIONS, closed in `bf467f0` | 2026-12-13 |
| 1 | `events.py`, flag ledger, ledger test | `be7f3cc`, `45a05ef`, `76f0edd` | `ev1_slice1_verdict.md` PASS WITH CONDITIONS, closed in `45a05ef` | 2026-12-13 |
| 2 | Per-request correlation, `tool_error` | `858cae8`, `77cc1de`, `ceebcf7` (no trailer) | `ev2_slice2_verdict.md`, closed in `77cc1de` | 2026-12-14 |
| 3 | `session_accounting_failed`, `budget_violation` | `0226c2d`, `b3851f0`, `76da0a4` | `ev3_slice3_verdict.md`, closed in `b3851f0` (C1 to C3) | 2026-12-14 |
| 4 | Fault-injection tests; fixups F1, F2, F4 (`stdio_write_failed`, `_log` swallow) | `7982935`, `761899a` (Haiku trailer), `c9c7f6d`, `98d15c9` | `ev4_slice4_verdict.md`, `ev4b_fixups_verdict.md` (PASS WITH CONDITIONS, test-only), conditions closed in `c9c7f6d` | 2026-12-15 |
| 5 | Replay determinism test; normalizer narrowed | `52dccc8`, `00f2ae5`, `8e79f05`, `d79e1d2` | `ev5_slice5_verdict.md`, `ev5b_fixups_verdict.md` (on `00f2ae5`). No verdict file for `8e79f05` [VERIFY] | 2026-12-15 |
| 6 | Full gate run, interleaved timing, rollback drill, check reduction | `dbbc4cd`, `6fc6f07`, `f0d8d76` (perf), `7e24a27`, `8e44cee` (this tick) | `ev6c_slice6_verdict.md` PASS WITH CONDITIONS on `f0d8d76`; conditions C1 to C6 addressed in `7e24a27` | 2026-12-15 (verbatim: "duyệt Slice 6, chạy HARD GATE 2") |

Total at tip `38365d2`: 26 commits in `38381a7..38365d2`, 25 with a Co-Authored-By trailer. `ceebcf7` has none. (At `8e44cee` the count was 25 commits and 24 trailers.) See section 6 and section 8 for the trailer state.

Final product surface (flag off unless `AGENT_SYSTEM_EVENTS=1`):
- `events.py`: `EVENT_KINDS` closed set of 4 kinds (`tool_error`, `budget_violation`, `session_accounting_failed`, `stdio_write_failed`); `emit` never raises; `dropped_count()`.
- `server.py`: `_dispatch_with_correlation` (`:150`), `_write_response` (`:174`), reads `events.enabled()` per request. Flag-off no-op `tools/call` path makes 2 reads (`server.py:150`, `tools.py:366`) and the write path reads only on failure (`server.py:183`).
- `tools.py:366`: `if events.enabled(): self._report_budget(...)`.

## 3. Safety constraints compliance (master constraints mapped to evidence)

Status key: MET (evidence cited), PARTIAL (met with a named exception), GAP (not met), N/A (reason given).

| Master constraint | Status | Evidence | Gap or note |
|---|---|---|---|
| Additive and reversible | PARTIAL | Contract rule 1; `git diff --stat 38381a7 HEAD` (section 1). Rollback drill in section 7. | Approved flag-off behavior changes: F4 (`_log` swallows `OSError`/`ValueError`, double failure only, `progress.md` Slice 4 F4, `plan.md` "Slice 4 fixup decisions"). F1 moved the stdout write into `_write_response` (`server.py:174`). The flag-off per-request cost is not zero (section 4.4). Flag unset is not a full runtime rollback (section 7). |
| No crash on recoverable input without a degrade policy | PARTIAL | Handler raise becomes `isError: true` (`server.py:110-119`, `test_mcp_server.py:402,464`). Broken stdout: loop continues (`server.py:141-142`, `test_fault_injection.py`). Telemetry raise: swallowed (`tools.py:372-375`, F2). Oversize output shaped (`tools.py:392`). Violation policy in `plan.md`. | GAP: after broken stdout, interpreter shutdown exits 120 (F3, accepted, base behavior, flag-independent; `plan.md` Known limits). GAP: a `__str__` that raises escapes direct `dispatch` (C1 known limit, base behavior). GAP: flag off, a handler exception whose `__str__` raises escapes `handle_message` and writes no response (D15 reverted to baseline by user ruling 2026-12-14, `plan.md` D15). |
| Every violation emits a classified, correlated event | PARTIAL | Closed kind set `events.py` `EVENT_KINDS`; tests `test_events.py`, `test_mcp_correlation.py`, `test_runtime_invariants.py`, `test_fault_injection.py`. Correlation: non-null inside a request (`_dispatch_with_correlation`, `_write_response`); `null` outside a request (contract, tested). | Events are emitted only with `AGENT_SYSTEM_EVENTS=1` (default off, by design). No event for telemetry raise (F2 "Chấp nhận"). Closed stderr or `sys.stderr is None`: event dropped and counted in-process only (`dropped_count()`, not exposed by `doctor`, `plan.md` Violation policy). Unknown kind with flag off: not counted. |
| Every flag has an owner and expiry | MET (scope limited) | `docs/reference/flags.md`: `AGENT_SYSTEM_EVENTS` and `AGENT_SYSTEM_LLM_PATCH`, both default off, owner "repo maintainer", expiry 2027-06-30. `tests/test_flag_ledger.py` enforces the row, owner, default, ISO expiry. Only `events.py:18` defines the new flag token. | Owner is a role, not a named person (D7). Ledger scan covers `agent_system/**/*.py` only (`plan.md` Known limits). `scripts/`, `tests/` and dynamic names are not scanned. |
| No canary without automated rollback triggers | N/A | `plan.md` N/A: no traffic, no deploy target, no canary. | Stated honestly: no canary exists, so no automated rollback trigger exists. Rollback is manual: unset the flag, or `git revert` (section 7). |
| No alert without an SLO anchor, and correlation IDs present | N/A (alerts), PARTIAL (correlation) | `plan.md` N/A: no collector, no dashboards, no SLO. Correlation IDs: `tool_error` and `stdio_write_failed` carry a non-null `correlation_id` inside a request (`test_mcp_correlation.py`, `test_fault_injection.py`). | No alert and no SLO exist. Cost threshold is D13 (2 µs per dispatch, flag off), checked at gate review, not an SLO. Measured range is at or near the threshold (section 4.4). |
| Hermes rule: no self-approval, Generator vs Evaluator per slice | MET (per slice listed) | Generator commits and Evaluator verdicts in section 2. Slice 6: Generator `dbbc4cd` to `7e24a27`; Evaluator `ev6c_slice6_verdict.md`. This gate run is Generator-only. | No gate verdict is written here. Evaluator review of this report and this run is still needed. |
| RAG Last | PENDING | Memory store is not updated by the Generator. | The Operator updates the memory store after the gate. |

## 4. Evidence: tests, mutants, gates

### 4.1 Full suite runs (honest record)

- Command: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=$(mktemp -d) HYPOTHESIS_STORAGE_DIRECTORY=$(mktemp -d) timeout 1800 .venv/bin/python -m pytest -q -p no:cacheprovider`
- Log: `/home/alexheiz/.claude/jobs/ae784125/tmp/g2rt_suite.log`. Uptime before: `g2rt_uptime_before.txt`. Uptime after: `g2rt_uptime_after.txt`.
- Generator run at `38365d2` (tree = `f0d8d76` for `agent_system`): `1687 passed, 2 skipped in 196.55s`, EXIT=0 (one run, no retry).
- Evaluator run at `38365d2` (`evg2rt_suite.log`): `1 failed, 1686 passed, 2 skipped in 273.57s`, EXIT=1. Failure: `tests/test_deep_fuzz.py::test_seeded_fuzz[truncator]`, group deadline "INCOMPLETE ... before case 82". Load-sensitive harness deadline, not a product assertion. `truncator.py` is unchanged. Load 5.12 before, 8.44 after (12 CPUs).
- Both runs are recorded. The suite is not green in a single run on a loaded machine. See section 8 item 2.
- Fix-branch run (`g2rtfix`, tip after the C6 test, see section 8.1): see section 8.1.
- Uptime (load average, 12 CPUs): before `12:25:29 up 1 day, load average: 2.49, 4.11, 5.54`; after `12:28:46, load average: 7.01, 5.99, 6.02` (`g2rt_uptime_before.txt`, `g2rt_uptime_after.txt`) [VERIFY]: load was not quiet (quiet threshold was load below 2, never met in earlier slices).

### 4.2 Static gate, this run

- Command: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` (ruff, mypy, compileall).
- Result: exit 0 (`g2rt_static.log`; ruff, mypy, compileall all clean).

### 4.3 Test count trend (from Evaluator and Generator records)

| Point | Passed | Skipped | Source |
|---|---|---|---|
| Base `38381a7` | 1609 | 2 | `baseline.md` Slice 6 re-measure, pairs 1, 2, 3, 5 |
| Slice 0 | 1610 | 2 | `ev0_slice0_verdict.md` |
| Slice 1 | 1633 | 2 | `ev1_slice1_verdict.md` |
| Slice 2 | 1644 | 2 | `ev2_slice2_verdict.md` |
| Slice 3 | 1656 | 2 | `ev3_slice3_verdict.md` |
| Slice 4 | 1674 (+1 xfailed) then 1677, xfail removed | 2 | `ev4_slice4_verdict.md`, `ev4b_fixups_verdict.md` |
| Slice 5 | 1684, then 1686 | 2 | `ev5_slice5_verdict.md`, `ev5b_fixups_verdict.md` |
| Slice 6 `dbbc4cd` | 1686 | 2 | `baseline.md` |
| Slice 6 `f0d8d76` (Evaluator) | 1687 | 2 | `ev6c_slice6_verdict.md` section 5 |
| This run, `8e44cee` | 1687 | 2 | section 4.1 |

Skipped count is unchanged (2) from base. No xfail is left.

### 4.4 Flag-off cost (D13 ceiling 2.00 µs per dispatch, flag off)

Source: `baseline.md`, "Slice 6 gate re-measure" and "Check reduction re-measure".

| Measurement | Per-request path delta | Note |
|---|---|---|
| Before check reduction (`dbbc4cd`), Generator | +2.10 µs (FAIL) | `baseline.md` "Flag-off cost per request" |
| After check reduction (`f0d8d76`), Generator, 3 rounds | +1.34 µs (PASS, margin 0.66 µs) | `baseline.md` "Check reduction re-measure" |
| After check reduction, Evaluator, 2 batches of 3 rounds | +1.70 and +1.66 µs (PASS, margin 0.3 to 0.6 µs) | `ev6c_slice6_verdict.md` section 3, `baseline.md` C2 |

Combined range: +1.34 to +1.70 µs. Result: PASS against 2.00 µs, but [VERIFY]: load was 1.7 to 7.7 on 12 CPUs, never quiet. The stdio column is too noisy to gate on (`baseline.md`). Flag-on cost: 2.89 µs per event with stderr to `/dev/null` (`progress.md`, Slice 6 full gate run, known limit).

### 4.5 Suite wall time (gate: HEAD median <= base median x 1.10)

Source: `baseline.md`, "Slice 6 gate re-measure", interleaved pairs.
- Base median 205.4 s (4 valid runs; pair 4 excluded, rc 1, load flakes). HEAD median 210.7 s (5 valid runs). Ratio 1.026. Limit 225.9 s. **PASS** [VERIFY, load not quiet].
- The Evaluator's single `f0d8d76` run was 196.0 s (`ev6c_slice6_verdict.md` section 5).

### 4.6 Mutation proofs (throwaway copies, real tree never edited)

| Slice | Mutant | Result | Source |
|---|---|---|---|
| 1 | Remove `enabled()` in `emit` | 7 failed | `ev1_slice1_verdict.md` (reproduced) |
| 1 | Remove per-field `str()` guard | 2 failed | `ev1_slice1_verdict.md` |
| 1 | Narrow outer `except` to `ValueError` (X3) | Survived, then killed after the fix | `ev1_slice1_verdict.md`, closed in `45a05ef` |
| 2 | Remove `finally` reset / remove `emit` / unconditional bind / remove `str()` guard | 4 / 3 / 1 / 2 failed | `ev2_slice2_verdict.md` |
| 2 | Drop `from exc` (X1) | Survived (F3), then tested | `ev2_slice2_verdict.md`, closed in `77cc1de` |
| 3 | Narrow outer `except` to `ZeroDivisionError` (M2), O2 `len(text)`, O5 `default=str` | Killed | `ev3_slice3_verdict.md`, closed in `b3851f0` |
| 4 | Telemetry guard removed / containment narrowed / F4 reverted | 4 / 11 / 2 failed | `ev4b_fixups_verdict.md` |
| 4 | X2 flag-off print survives by accident; X3 correlation leak survives; X4 `_log` catches `Exception` | Survived, then conditions 1 to 3 | `ev4b_fixups_verdict.md`, closed in `c9c7f6d` |
| 5 | Set-ordered `ping` list (hash-seed) | Survived in-process, killed by cross-process test | `ev5_slice5_verdict.md`, `ev5b_fixups_verdict.md` (`00f2ae5`) |
| 5 | Event swap, full-text ISO regex | Killed | `ev5b_fixups_verdict.md` |
| 6 | Sticky first-read flag cache in `server.py` (mut1) | Caught: 4 failed, 51 passed; new test alone fails | `ev6c_slice6_verdict.md` section 7 |
| 6 | Skip emit on mid-write flag flip (mut2) | Survived in Evaluator run. Killed by `test_mid_write_flag_flip_emits_stdio_write_failed` (section 8.1) | `ev6c_slice6_verdict.md`, `plan.md` Slice 6 known limits |

Note: `progress.md` and `baseline.md` record the Generator mutation logs; the table above uses the Evaluator's re-runs where they exist.

### 4.7 Replay and fault proofs

- Fault-injection: `tests/test_fault_injection.py` (telemetry raise, broken stdout, double failure). Linked existing tests: `tests/test_mcp_server.py:402,464`, `tests/test_integration_boundaries.py:199`, `tests/test_mcp_tools.py:63,979`.
- Replay: `tests/test_replay_determinism.py`. In-process and cross-process (`PYTHONHASHSEED` 0 and 12345). Normalizer narrowed to declared JSON paths in `8e79f05`.
- Golden: `tests/test_mcp_golden.py` passes unchanged in every slice (`ev6c_slice6_verdict.md` section 2: flag-off stdout and stderr identical to base for 38381a7, 6fc6f07, f0d8d76).

## 5. Decisions and approvals log

| Date | Decision | Source |
|---|---|---|
| 2026-12-13 | Slice 0 and Slice 1 approved | `todo.md` |
| 2026-12-14 | Slice 2 and Slice 3 approved | `todo.md` |
| 2026-12-14 | D15: a raising `__str__` with flag off returns to baseline (no response written) | `plan.md` D15 |
| 2026-12-15 | F1: new kind `stdio_write_failed` ("Thêm event") | `plan.md` Slice 4 fixup decisions |
| 2026-12-15 | F2: telemetry raise with flag on stays without event ("Chấp nhận") | `plan.md` |
| 2026-12-15 | F4: `_log` swallows OSError and ValueError ("Sửa _log"), flag-off behavior change, double failure only | `plan.md` |
| 2026-12-15 | Interleaved re-measure for the wall-time gate ("Đo lại xen kẽ") | `baseline.md` |
| 2026-12-15 | Check reduction in `_write_response` ("Giảm check") | `progress.md`, `f0d8d76` |
| 2026-12-15 | Normalizer narrowed to declared paths ("Giữ, thu hẹp") | `progress.md` Slice 5 fixup, `8e79f05` |
| 2026-12-15 | Slice 4 and Slice 5 approved | `todo.md` |
| 2026-12-15 | Slice 6 approved and HARD GATE 2 run requested, verbatim "duyệt Slice 6, chạy HARD GATE 2" | task brief, `8e44cee` |
| (chat) | HARD GATE 1 user approval: verbatim "duyệt plan runtime-truth, bắt đầu Slice 0" | user chat; recorded in this report and `progress.md` (fix commit) |
| (chat) | Each slice approved in chat with "duyệt Slice N, bắt đầu Slice N+1" (Slice 0 to 5 as listed above) | user chat; `todo.md` notes |
| (chat) | Gate 2 start: verbatim "duyệt Slice 6, chạy HARD GATE 2" | user chat; `todo.md` Slice 6 note |
| 2026-12-15 | Decisions for the Evaluator conditions: C6 = "Thêm test (Recommended)"; load flakes = "Pass, theo dõi riêng (Recommended)"; report = "Chấp nhận + thêm SHIP (Recommended)" | user chat (2026-12-15) |

Gate 1 approval confirmation: Confirmed by user 2026-12-15: 'duyệt SHIP runtime-truth, xác nhận câu duyệt Gate 1 đúng'. Evaluator re-check verdict: `/home/alexheiz/.claude/jobs/ae784125/tmp/evg2rt2_verdict.md` (HARD GATE 2: PASS once these doc fixes land). Mini-verdict for `8e79f05`: PASS.

## 6. Known limits and residual risks

Carried from `plan.md` (Known limits, Residual risks, Slice 6 known limits):
- Flag-off per-request cost is 1.34 to 1.70 µs against a 2.00 µs ceiling, not quiet-machine measured [VERIFY].
- Mid-write flag flip (C6): if `AGENT_SYSTEM_EVENTS` turns on during a failing write, `stdio_write_failed` is emitted. Pinned by `test_mid_write_flag_flip_emits_stdio_write_failed` (`tests/test_fault_injection.py`). Env flips mid-request are not a supported operation.
- `tools.py:366` still reads `events.enabled()` per request (follow-up, see section 8).
- Closed stderr with flag on: silent to the user. Only `dropped_count()` shows it, in-process.
- No size cap on the event line beyond a 256-character cap per string field. Worst measured line 9,338 bytes (`progress.md` Slice 2 decisions). The 3 KB budget is not met for event lines; accepted as a flag-on diagnostic (C2 ruling 2026-12-14).
- Shutdown exit 120 after broken stdout (F3). Base interpreter behavior.
- `_dropped += 1` is not atomic on free-threaded CPython. Fine on pinned 3.14.10 GIL build.
- Planner randomness: `reasoning/mcts.py:140,142` uses unseeded global `random`. Not tested. Accepted, out of scope.
- LLM patcher gate (`reflection/llm_patcher.py:50`): no gate test. Ledger row only.
- Replay corpus: 4 `deep_cases` entries plus a fixed list. Not a general fuzz claim.
- Ledger scan covers `agent_system/**/*.py` only.
- Machine load: no run in this slice was taken on a quiet machine.

## 7. Rollback procedure and drill results

Procedure (`plan.md` Rollback):
- Operational: unset `AGENT_SYSTEM_EVENTS`. Behavior returns to baseline without code change, for response bytes.
- Code: `git revert` each slice in reverse order (5 to 1, then 0), or `git revert 38381a7..HEAD` on a branch.
- After rollback: full suite passes with base counts (1609 passed, 2 skipped).

Drill results (`baseline.md`, "Rollback drill"; `progress.md`, Slice 6 gate re-run):
- (a) Flag-only, HEAD `dbbc4cd`, `AGENT_SYSTEM_EVENTS` unset: full suite 1686 passed, 2 skipped, rc 0. Golden test 1 passed, rc 0.
- (b) Full revert, throwaway worktree `s6b-revert` from `dbbc4cd`: `git revert --no-edit 38381a7..dbbc4cd` (21 commits, rc 0, no conflicts). Product diff vs base empty. Suite 1609 passed, 2 skipped, rc 0. Throwaway branch removed.
- (c) Evaluator dry run, `git revert` of `38381a7..f0d8d76` (23 commits, no tests): clean, tree matches base for `agent_system`, `tests`, `scripts`, `docs`, `pyproject.toml` (`ev6c_slice6_verdict.md` section 6).

Gaps in the drill:
- The full test-run drill covers `dbbc4cd`, not `f0d8d76`. Check reduction (`f0d8d76`) was verified by the Evaluator's dry run and by the targeted suite (55 passed, 3 runs). [VERIFY]
- Flag-only rollback is not a full runtime rollback: flag-off per-request cost stays, and F4 (`_log`) is not gated and stays. Full rollback is the `git revert`.

## 8. Follow-ups and RAG Last status

Follow-ups (none is a gate blocker, per the Evaluator and `plan.md`):
1. `agent_system/mcp/tools.py:366`: the flag read guarding `_report_budget` is the per-request floor. Removing it needs a dispatch signature change that the 2-argument test fakes do not allow. Revisit only if flag-off cost is re-opened.
2. Load-only flakes, all pre-existing, tracked as a separate follow-up (user choice "Pass, theo dõi riêng"; deadline tuning out of scope):
   - `tests/test_deep_fuzz.py::test_seeded_fuzz[graph]` (2 s deadline after READY, `test_deep_fuzz.py:92`). Reproduces on base `38381a7` under load (`s6b_pair4_base.log`).
   - `tests/test_deep_fuzz.py::test_seeded_fuzz[truncator]` (group deadline, seen in the Evaluator full run at `38365d2`).
   - `tests/test_mcp_open_pipe.py::test_mcp_stdio_open_pipe` (TimeoutError). Reproduces on base under load.
   - Isolated reruns at `38365d2`: deep_fuzz alone, round 1 `9 passed` (163 s, EXIT=0), round 2 `9 passed` (170 s, EXIT=0); `tests/test_mcp_open_pipe*` alone `1 passed` (EXIT=0). Logs `g2rtfix_deepfuzz_r1.log`, `g2rtfix_deepfuzz_r2.log`, `g2rtfix_mcp_open_pipe.log`.
3. Quiet-machine re-measure: flag-off per-request cost (1.34 to 1.70 µs vs 2.00 µs) and suite wall time, both marked [VERIFY].
4. Trailer note (PR description): `761899a` (Slice 4 fixup) and `c50dfe2` (Slice 0 golden) carry "Claude Haiku 5.5"; `ceebcf7` (Slice 2 tick) has no trailer. Pre-existing history, not rewritten (Evaluator C5). Slice 1 to 6 commits carry Opus 5.5. This tick, `8e44cee`, and the gate commit carry Opus 5.5 as the task requires.
5. Mid-write flag flip (C6): now pinned by `test_mid_write_flag_flip_emits_stdio_write_failed` (section 8.1). It is still a known limit: env flips mid-request are not supported.
6. Condition 4 (Evaluator verdict for `8e79f05`, the replay normalizer narrowing): independent re-check scheduled (Operator-owned). No verdict file exists yet.
7. HARD GATE 1 user approval: recorded in section 5 (chat approval, verbatim).

RAG Last: pending (Operator records to memory store after this commit).

### 8.1 HARD GATE 2 fix run (branch `g2rt-fix`, from `38365d2`)

Scope: test and doc only. `git diff 38365d2 -- agent_system` is empty.

- C6 (user choice "Thêm test"): new test `test_mid_write_flag_flip_emits_stdio_write_failed` in `tests/test_fault_injection.py`. It passes on the real tree.
- Mutant mut2 (throwaway copy, skip the emit when the flag flips mid-write): the new test FAILS (`1 failed`). Mutant killed.
- Load flakes (user choice "Pass, theo dõi riêng"). Pre-existing, load-only, tracked as a separate follow-up; deadline tuning out of scope. At `38365d2`, run alone: `tests/test_deep_fuzz.py` round 1 `9 passed` (163 s, EXIT=0), round 2 `9 passed` (170 s, EXIT=0); `tests/test_mcp_open_pipe*` `1 passed` (EXIT=0). Three flakes listed: `deep_fuzz[graph]`, `deep_fuzz[truncator]`, `mcp_open_pipe`.
- Full suite on the fix tree (uptime before `12:46:22`, load 9.27; after `12:49:46`, load 8.06; 12 CPUs): `1688 passed, 2 skipped in 202.92s`, EXIT=0. The load was not quiet.
- Static gate `scripts/check_static.py` (ruff, mypy, compileall): EXIT=0.
- `.gitignore` disclosure (not in the earlier diff filter): `.venv/` changed to `.venv` in the Virtual Environments block, and a duplicate `.venv/` line removed in the later block (from `bf467f0`).
- Commit count at `38365d2`: 26 commits in `38381a7..38365d2`, 25 with a Co-Authored-By trailer (`ceebcf7` has none).
- Telemetry swallow citation: `tools.py:372-375` (was `358-359`).
- Approvals recorded in section 5: HARD GATE 1 "duyệt plan runtime-truth, bắt đầu Slice 0"; each slice "duyệt Slice N, bắt đầu Slice N+1"; Gate 2 start "duyệt Slice 6, chạy HARD GATE 2".
- Condition 4 (Evaluator verdict for `8e79f05`, the replay normalizer narrowing, test-only): independent re-check scheduled (Operator-owned).

8-section fallback: [ASSUMPTION] as in the header. Sections 1 to 8 above (section 8.1 folded into section 8.1).

SHIP: GO, runtime-truth HARD GATE 2 PASS on feat/runtime-truth-gate2 at d7be854. Flag off by default. Rollback: unset AGENT_SYSTEM_EVENTS, or git revert 38381a7..HEAD. Open: load flakes (deep_fuzz graph/truncator, mcp_open_pipe) tracked separately; quiet-machine [VERIFY]; trailers recorded, not rewritten. Decided by user 2026-12-15.

