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
