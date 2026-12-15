# Runtime Truth Baseline

Revision 2 (after HARD GATE 1 FAIL). Amendment numbers refer to the Amendment log in `plan.md`.

## Base commit (amendment 1)

- Base SHA: 38381a7b56b656535eb65d888d7d592e71991e53 (Slice 0 worktree `feat/runtime-truth-s0`, `git status` clean except the `.venv` symlink; see the assumption in the Measurements section)
- Precondition: the operator commits the in-progress Gate 2 fixes in `agent_system/core/truncator.py` and `agent_system/storage/sqlite_store.py` first. Those are concurrent bug fixes, not runtime-truth work. Other modified files (`tests/test_mutation_killers.py`, `tests/test_storage.py`, `tasks/deep-testing/report.md`) are committed or parked by the operator too.
- Clean-tree check (R5): `git status` must be empty, including untracked files. Currently untracked and in scope of the check: `tests/test_gate2_m80_killers.py`, `tasks/deep-testing/source-fix-contract.md`, `tasks/runtime-truth/`, `.venv`. The `tasks/runtime-truth/` planning docs are committed with the base. `.venv` is the only allowed untracked entry; preferred fix is adding `.venv/` to `.gitignore` in the base commit. Whatever is left is recorded here.
- Generator starts only from a committed, clean tree at that SHA.
- Goldens (Slice 0), timeit numbers, and suite counts and time are captured on that SHA only.
- Rationale: at worktree HEAD `6ff34eb` the frozen functions are already edited. `truncate_json` (`agent_system/core/truncator.py:100`) feeds `truncate_payload` (`:189`), so a golden captured on a dirty tree bakes in one side of another agent's change.

## Interpreter (amendment 11)

- Verification interpreter: `.venv/bin/python`, CPython 3.14.10.
- Reason: `pyproject.toml:5` sets `requires-python = ">=3.14"`, and `.github/workflows/ci.yml:15` uses Python 3.14. The `/usr/bin/python3.11` rule in the global protocol cannot import this project. Recorded as an explicit deviation for this repo.

## Corrected claims (evaluation false claims 1 to 10)

| # | Old claim | Corrected fact (file:line) |
|---|---|---|
| 1 | Golden files exist | FALSE. `tests/` has no golden files. Slice 0 creates `tests/golden/mcp_responses.json`. |
| 2 | Slice 5 replays `mcp_seed.txt` | FALSE. The file is 8 bytes (`20261211`). The MCP corpus is the `"mcp"` array of `tests/fuzz_corpus/deep_cases.json` (4 entries). Its entries are `{"text": ...}` JSON-RPC lines, and the test supplies the root (`tests/test_deep_fuzz.py:30`; DB dir env at `:127`). |
| 3 | Replay output is deterministic | FALSE. `agent_system/mcp/tools.py:657` uses `uuid.uuid4().hex[:12]` in `agent_memory_index`. The 4 `deep_cases` entries do not call that tool, so normalization is inert on the current corpus. Slice 5 adds a fixed `tools/call` list to cover it (see plan). |
| 4 | Seeded A*/MCTS determinism | FALSE. `agent_system/reasoning/mcts.py:140,142` use unseeded global `random`. No seed parameter under `agent_system/`. Planner row removed; recorded as residual risk. |
| 5 | Existing telemetry-raise test | FALSE. No test raises from `record_mcp_dispatch`. Its only callers in tests are `tests/test_telemetry_session.py:93,94,105,113,136,173,185,190,682-684,714-716,732,753,774` (non-raising) and the fake at `tests/test_mcp_tools.py:912`. The swallow at `agent_system/mcp/tools.py:358-359` is untested. |
| 6 | Existing gate test for `AGENT_SYSTEM_LLM_PATCH` | FALSE. Gate at `agent_system/reflection/llm_patcher.py:50`. `grep AGENT_SYSTEM_LLM_PATCH tests` returns nothing. No ledger row exists yet. Row added in Slice 1. Gate behavior test: not added (residual risk). |
| 7 | Baseline 943 passed, 1 skipped, 2 xfailed | NOT REPRODUCED. Evaluator collect-only on `6ff34eb`+dirty tree: 913 items. Must be re-measured on the base SHA (Slice 0). |
| 8 | Worktree base is clean | FALSE. Dirty: `agent_system/core/truncator.py` (edits `truncate_json`, frozen), `agent_system/storage/sqlite_store.py:161-175` (edits `_init_db`, frozen), `tests/test_mutation_killers.py`, `tests/test_storage.py`. Fixed by amendment 1. |
| 9 | Worktree branch [VERIFY] | Resolved: worktree branch `test/gate2-work` (HEAD `6ff34eb`). Main checkout: `test/gate2-checkpoint`. |
| 10 | Canary shadow-compare in surface map | Removed from the surface map. Listed in N/A with reason. |

Other verified facts used by the plan:
- Stdio loop catches and logs unexpected exceptions: `agent_system/mcp/server.py:141-142`.
- Handler exception returns a `tools/call` result with `isError: true` (not a JSON-RPC `error` object): `server.py:110-119`.
- Session accounting failure prints WARN: `agent_system/mcp/tools.py:374-376`.
- Session RMW atomicity test: `tests/test_tier3_adversarial.py:235` `test_mcp_concurrent_dispatch_isolation` (exercises `SessionManager.record_token_usage`, `agent_system/core/session.py:111`).
- Lock-retry tests: `tests/test_integration_boundaries.py:199` (retry under real lock) and `:251` (non-lock error not retried).
- Oversize output tests: `tests/test_mcp_tools.py:63`, `:979`.
- Handler raise tests: `tests/test_mcp_server.py:402` (`isError` result keeps id), `:464` (stdio survives handler exception).
- Broken stdout: no test. `grep BrokenPipe` hits only the fuzz harness `tests/test_deep_fuzz.py:166`, which is not a stdout-failure test.
- Property tests exist: `tests/test_property_invariants.py` (truncator).
- `dry_run` installer: `agent_system/sdk/installer.py:185,187,202-223`; tested by `tests/test_installer.py`.
- `AGENT_SYSTEM_*` tokens in source: `AGENT_SYSTEM_NO_EMBED` (`agent_system/memory/embedder.py:28`, `doctor.py:112`), `AGENT_SYSTEM_DB_DIR` (`agent_system/storage/sqlite_store.py:22`), `AGENT_SYSTEM_LLM_PATCH` (`agent_system/doctor.py:123`, `agent_system/reflection/llm_patcher.py:50`), `AGENT_SYSTEM_CLAUDE` (`agent_system/reflection/llm_patcher.py:21`), `AGENT_SYSTEM_NO_WIZARD` (`agent_system/sdk/wizard.py:41`). Config (exempt): NO_EMBED, DB_DIR, CLAUDE, NO_WIZARD. Feature flags: LLM_PATCH, EVENTS (new).
- `scripts/check_static.py` exists; CI runs it in a `static` job before tests (`.github/workflows/ci.yml:19`).
- `1977543` removed the unwired feature-flag JSON loader (commit message: "remove unreferenced feature_flags module (C7)").

## Measurements (fill on base SHA in Slice 0; do not invent)

- [ASSUMPTION: the `.venv` symlink is the only untracked entry; the contract does not exempt it by name. `baseline.md` already allows `.venv` as the only untracked entry, so the Generator treated it as allowed. The Evaluator should confirm this reading.]
- Timed runs: three sequential full runs on the base tree (no Slice 0 files present yet), `AGENT_SYSTEM_NO_EMBED=1`, `AGENT_SYSTEM_DB_DIR` and `HYPOTHESIS_STORAGE_DIRECTORY` set to fresh temp dirs, `timeout 900`, `-p no:cacheprovider`. Logs are in the Generator job tmp dir (`s0_` names where new; the base logs are `base1.log`..`base3.log`).
- The Slice 0 tree run (after adding the golden test) is a single run, so it is not a median. Slice 6 uses a median of 3.
- Timeit runs were taken on the base tree after the base suite runs finished. Machine load was not controlled.

| Measure | Value | Method |
|---|---|---|
| Collected test items | 1611 (base, before Slice 0 files) | `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=$(mktemp -d) .venv/bin/python -m pytest --collect-only -q` |
| Full run result | Base: 1609 passed / 2 skipped / 0 xfailed (3 of 3 runs, rc=0). Slice 0 tree: 1610 passed / 2 skipped / 0 xfailed (rc=0) | `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=$(mktemp -d) .venv/bin/python -m pytest -q` |
| Full run wall time, median of 3 | Base: 264.8 s, 246.2 s, 208.3 s; median 246.2 s. Slice 0 tree, one run: 219.7 s | `time` around the full run above |
| Flag-off lookup cost | 0.74 µs median of 5 (5 timeit runs of 1e6: 0.75, 0.74, 0.59, 0.66, 0.78 µs) | `timeit` on `os.environ.get("AGENT_SYSTEM_EVENTS")`, 1e6 loops, median of 5 |
| Dispatch median (`agent_memory_search`, empty DB) | 1048 µs median of 5 (runs of 200 calls: 1157, 1033, 1085, 974, 1048 µs) | `timeit` on `MCPServer.handle_message` for a fixed `tools/call` |

Thresholds, set from the measurements above:
- Flag off, added cost per dispatch: at most 2 µs. Single threshold (D13), checked at gate review against the Slice 0 measurement; not a CI assertion.
- Flag on, per event: recorded in this file at each gate. Not asserted in CI (shared runners are too noisy for a µs threshold).
- Suite wall time: at most base time × 1.10, measured locally at each gate.
- Suite counts: `passed` = base passed + new tests; `skipped` and `xfailed` unchanged.

## Open questions (resolved in plan)

1. Events opt-in, default off. Resolved.
2. Flag owner "repo maintainer", expiry 2027-06-30. Resolved (amendment 8).
3. `AGENT_SYSTEM_LLM_PATCH` exempt from cost gate. Resolved: it is an existing gate and stays as is.
4. Correlation id server-generated, `null` outside a request. Resolved.
5. Flag-off cost. Measured in Slice 0.
6. Closed-stream behavior. Resolved: drop and count (plan, Violation policy).

## Base re-check (finding 10, 2026-12-13)

- Base SHA `38381a7`, run from `git archive` copy (no worktree), `.venv` symlinked, `AGENT_SYSTEM_NO_EMBED=1`, fresh `AGENT_SYSTEM_DB_DIR` and `HYPOTHESIS_STORAGE_DIRECTORY` (prefix `s0fix_`), `timeout 900`, `-p no:cacheprovider`, one run.
- Result: **1609 passed, 2 skipped**, rc=0. Pytest-reported time 206.54 s; wall time 207 s.
- Log: `/home/alexheiz/.claude/jobs/ae784125/tmp/s0fix_base.log`.
- Known limit: the earlier base logs `base1.log`..`base3.log` were overwritten, so the 264.8 / 246.2 / 208.3 s medians above are not re-checkable from logs. This re-run adds one data point, not a median.

## Normalization note

- The `<ROOT>` normalization in `tests/test_mcp_golden.py` is currently inert: the golden contains no `<ROOT>` tokens. Minor and untested.

## Slice 6 gate measurements (Generator, 2026-12-15)

Superseded by the re-measure section below (user decisions 2026-12-15). The numbers in this section are kept as history.

Machine: 12 CPUs. Load (1-minute average) was NOT quiet for any run: 3.9 to 10.5 at suite start (threshold for quiet: 2). No run claims a quiet-machine pass. [VERIFY]

Interleaved suite runs (base `38381a7` from `git archive`, HEAD `d79e1d2`, the Slice 5 tick; no product code change after it), one full run each, alternating, 3 rounds, `AGENT_SYSTEM_NO_EMBED=1`, fresh `AGENT_SYSTEM_DB_DIR` and `HYPOTHESIS_STORAGE_DIRECTORY`, `timeout 1800`, `-p no:cacheprovider`:

| Round | Base wall (s) | Base result | HEAD wall (s) | HEAD result |
|---|---|---|---|---|
| 1 | 312.2 | 2 failed, 1607 passed, 2 skipped (rc 1, load-induced flakes, see below) | 280.5 | 1686 passed, 2 skipped (rc 0) |
| 2 | 282.5 | 1609 passed, 2 skipped (rc 0) | 271.9 | 1686 passed, 2 skipped (rc 0) |
| 3 | 192.3 | 1609 passed, 2 skipped (rc 0) | 178.5 | 1686 passed, 2 skipped (rc 0) |

- Gate (wall time <= base x 1.10, median of 3): base median 282.5 s, limit 310.8 s. HEAD median 271.9 s. Result: PASS, margin 38.9 s (HEAD is 3.8% below base median). Spread is large (base 192 to 312 s), so the margin is inside the noise. [VERIFY] (not a quiet-machine run).
- Per-test normalized (raw wall / collected passing tests): base 282.5 / 1609 = 0.176 s per test; HEAD 271.9 / 1686 = 0.161 s per test (ratio 0.92). Reported for information; the gate is the raw median above.
- Counts: base 1609 passed, 2 skipped, 0 xfailed (rc 0 in 2 of 3 runs). HEAD 1686 passed, 2 skipped, 0 xfailed (rc 0 in 3 of 3 runs). Delta +77 = the new test files. Skipped and xfailed unchanged.
- Base round 1 flakes (base code, not changed here): `tests/test_deep_fuzz.py::test_seeded_fuzz[graph]` (INCOMPLETE, deadline) and `tests/test_mcp_open_pipe.py::test_mcp_stdio_open_pipe` (TimeoutError), during load avg about 6. The same deadline flake was seen on HEAD in Slice 5 under load up to 9.4. Not seen on HEAD in these three runs.

Micro-measurements (`timeit`, same script on both trees, interleaved, 3 rounds, load 3.5 to 10.5):

| Measure | Base 38381a7 | HEAD d79e1d2 | Note |
|---|---|---|---|
| `os.environ.get("AGENT_SYSTEM_EVENTS")`, median of 5 x 1e6 | 0.47, 0.40, 0.41 us (median 0.41) | 0.46, 0.42, 0.41 us (median 0.41) | same lookup on both trees |
| `events.enabled()`, median of 5 x 1e6 | n/a | 0.45, 0.48, 0.42 us (median 0.45) | one call per gated site |
| `events.emit(...)` with flag off, median of 5 x 1e6 | n/a | 0.59, 0.55, 0.51 us (median 0.55) | no-op path |
| `events.emit(...)` with flag on, stderr to /dev/null, median of 5 x 2e4 | n/a | 2.89 us per event | one stderr line, 3.45 load |
| Dispatch `handle_message` `agent_memory_search` (empty DB), median of 5 x 200 | 672.6, 575.4, 556.1 us (median 575.4) | 577.3, 604.7, 568.7 us (median 577.3) | within-tree spread about 50 us; delta of medians +1.9 us is inside noise |

- Flag-off added cost per dispatch (D13 threshold 2 us): the tools/call path now runs two `events.enabled()` checks (`agent_system/mcp/server.py:150`, `agent_system/mcp/tools.py:366`) plus the `_dispatch_with_correlation` call. Estimated total 0.5 to 1.0 us from the component timings (Slice 2 measured the helper at +0.47 us including one check). [ASSUMPTION: the components are additive; the whole-dispatch medians cannot resolve a 2 us difference under this noise.] Result: PASS against the 2 us threshold.

## Slice 6 gate re-measure (user decisions 2026-12-15)

Governing baseline: the interleaved re-measure below ("Đo lại xen kẽ"). The recorded 246.2 s median above is historical and not reproducible (base logs were overwritten), so it does not govern the gate.

### Suite wall time: 5 interleaved pairs

- Base `38381a7` (`git archive`) and HEAD `dbbc4cd` (`git archive`), alternating base, head, base, head.
- Same command for every run: `env -u AGENT_SYSTEM_EVENTS AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<mktemp -d> HYPOTHESIS_STORAGE_DIRECTORY=<mktemp -d> timeout 1800 .venv/bin/python -m pytest -q -p no:cacheprovider`.
- Uptime (1-minute load) before and after each run: in `s6b_results.tsv` (job tmp dir).

| Pair | Base wall (s) | Base result | HEAD wall (s) | HEAD result |
|---|---|---|---|---|
| 1 | 196.4 | 1609 passed, 2 skipped (rc 0) | 252.6 | 1686 passed, 2 skipped (rc 0) |
| 2 | 170.9 | 1609 passed, 2 skipped (rc 0) | 186.8 | 1686 passed, 2 skipped (rc 0) |
| 3 | 246.7 | 1609 passed, 2 skipped (rc 0) | 254.9 | 1686 passed, 2 skipped (rc 0) |
| 4 | 265.4 | EXCLUDED, rc 1 (see below) | 187.6 | 1686 passed, 2 skipped (rc 0) |
| 5 | 214.3 | 1609 passed, 2 skipped (rc 0) | 210.7 | 1686 passed, 2 skipped (rc 0) |

- Excluded runs (rc != 0): base pair 4 only. Failures: `tests/test_deep_fuzz.py::test_seeded_fuzz[graph]` (INCOMPLETE, deadline) and `tests/test_mcp_open_pipe.py::test_mcp_stdio_open_pipe` (TimeoutError). Both are base code and load-induced.
- Median base (4 valid runs): 205.4 s. Median HEAD (5 valid runs): 210.7 s.
- HEAD for this gate: `dbbc4cd`. f0d8d76 changed only the success-path write, so no wall re-run was done for it. The Evaluator ran f0d8d76 once: 196.0 s, within the 225.9 s limit.
- Ratio HEAD / base: 1.026. Gate limit (base x 1.10): 225.9 s. Margin: 15.2 s. **Result: PASS.** Marked [VERIFY]: the machine was not quiet.
- Sensitivity: if base pair 4 were included, base median = 214.3 s and ratio = 0.98. The exclusion does not drive the result.
- Machine load (1-minute) before and after runs ranged from 3.6 to 11.5 on 12 CPUs. Quiet threshold (load < 2) was never met. [VERIFY] remains.

### Rollback drill (plan Rollback section, run in throwaway copies under the job tmp dir). Scope: HEAD `dbbc4cd`.

- (a) HEAD `dbbc4cd`, `AGENT_SYSTEM_EVENTS` unset: full suite `1686 passed, 2 skipped`, rc 0. Golden `tests/test_mcp_golden.py`: `1 passed`, rc 0.
- (b) Revert: throwaway git worktree at `dbbc4cd` on branch `s6b-revert`. Command: `git revert --no-edit 38381a7..dbbc4cd`, 21 commits, rc 0, no conflicts. The repo pre-commit hook ran normally.
  - Check: `git diff --stat 38381a7 HEAD -- agent_system tests scripts docs pyproject.toml` is empty. The reverted product code, tests, and docs match base.
  - Full suite on the reverted tree: `1609 passed, 2 skipped`, rc 0. This is the base level.
- Evaluator dry run (no tests): `git revert` of `38381a7..f0d8d76` (23 commits) is clean. The reverted tree matches base exactly for `agent_system`, `tests`, `scripts`, `docs`, `pyproject.toml`.
- Flag-only rollback (unset `AGENT_SYSTEM_EVENTS`) is sufficient for response bytes: the suite and golden pass with the flag unset. It is NOT a full runtime rollback:
  - the flag-off per-request code cost stays (2.10 µs in-process, see below);
  - the F4 `_log` change (swallow `OSError` and `ValueError` from stderr) is not flag-gated and stays. Documented in `progress.md` (Slice 4 F4). Not re-measured on base in this slice.
  - Full rollback is `git revert` of the slices, as the plan states.

### Flag-off cost per request (replaces the [ASSUMPTION] about additivity)

Measured directly, not summed from components. Script `s6b_micro.py` ran the same stub `tools/call` (`noop`, handler replaced by a constant on both trees) and the same `agent_memory_search` on both trees. Base and HEAD are separate processes, interleaved, 3 rounds. Each round's value is the median of 7 `timeit` repeats. Flag unset.

| Path | Base median | HEAD median | Delta |
|---|---|---|---|
| `handle_message`, noop tools/call | 6.79 us | 8.01 us | +1.22 us |
| `handle_message` + response write, noop (the per-request path) | 6.80 us | 8.90 us | **+2.10 us** |
| `handle_message` + response write, `agent_memory_search` (empty DB) | 559.3 us | 572.3 us | +13 us, inside noise (rounds span 539 to 595 us) |
| Stdio round trip per request (`run_stdio` on pipes, N=20000 minus N=0, 3 rounds) | 9.01 us | 11.66 us | +2.65 us |

- Round-by-round, the no-op path deltas are +2.00, +2.09, +2.38 us.
- Ceiling (D13): 2 us added per dispatch, checked at gate review. **Result: FAIL.** The no-op path is +2.10 us against a 2.00 us ceiling. The stdio path is also above the ceiling. The 0.5 to 1.0 us estimate in the earlier section was wrong.
- Decomposition: correlation helper and two `events.enabled()` checks account for about 1.2 us. The `_write_response` wrapper and one `enabled()` check account for about 0.9 us.
- No product code was changed. Whether to accept, or to reduce the flag-off checks (a product change), is a decision for the user.
- Caveats: load 3 to 7 (1-minute) during the micro runs. The stdio figure is one start per N and subtracts startup, so it is the least precise. [VERIFY].


### Check reduction re-measure (Generator, 2026-12-15, user choice "Giảm check")

Change: `_write_response` reads `events.enabled()` only in the failure branch. Flag-off `enabled()` calls on the no-op `tools/call` path go from 3 to 2: `server.py` dispatch (1), `tools.py:366` budget check (1), write path (0). Counted with a monkeypatch script on base-tree and new-tree copies (`s6c_count.py`).

- Not done: the 3rd read in `tools.py:366` (`if events.enabled(): self._report_budget(...)`) is outside the file scope of this change. Removing it needs a dispatch signature or per-request state change, which the existing tests that monkeypatch `dispatch` with 2-argument fakes do not allow without edits. Left as a follow-up decision.
- Measured interleaved, base `38381a7` (`s6b_base`) vs new tree (this HEAD), flag unset, 3 rounds, same script `s6b_micro.py`. Load (1-minute) 1.7 to 2.1, 5-minute 3.4 to 3.5, 12 CPUs.

| Path | Base median | New median | Delta (median) | Per-round deltas |
|---|---|---|---|---|
| `handle_message`, noop tools/call | 6.66 us | 8.25 us | +1.60 us | +1.60, +1.29, +1.71 |
| `handle_message` + response write, noop (per-request path) | 6.95 us | 8.28 us | **+1.34 us** | +1.40, +1.21, +1.34 |
| Stdio round trip per request (N=20000 minus N=0) | 9.98 us | 10.64 us | +0.66 us | +0.42, -1.07, +2.74 |

- Previous measure (same table above): per-request path +2.10 us, stdio +2.65 us. New per-request path +1.34 us against the 2.00 us ceiling. **Result: PASS, margin 0.66 us. [VERIFY]**: load is not below 2 for all rounds, and the stdio column is too noisy to gate on (per-round spread of 3.8 us).
- Evaluator micro re-run at f0d8d76 (independent, base 38381a7 vs f0d8d76, 2 batches of 3 interleaved rounds): per-request median +1.70 us (batch 1: base 6.88, head 8.59) and +1.66 us (batch 2). Rounds +1.37 to +1.72 us. Margin to the 2.00 us ceiling: 0.3 to 0.6 us. Load 4.9 to 7.7 on 12 CPUs. Combined range with the +1.34 us above: +1.34 to +1.70 us. **[VERIFY]** kept: no quiet-machine run.
- The `handle_message` alone column moved from +1.22 us to +1.60 us although that path makes the same reads as before. This is machine noise, which is why the per-request path is the gate figure.
- Tests (this HEAD): targeted files `test_fault_injection`, `test_mcp_correlation`, `test_events`, `test_replay_determinism`, `test_mcp_golden`: 55 passed, 3 runs each, rc 0 each.
- Full suite and static gate: see `progress.md`, "Slice 6 check reduction".
