# Runtime Truth Progress

Evidence log for the Generator, one section per slice. Verdicts belong to the Evaluator and the user.

## Slice 0 mutation proof

Throwaway copy of the Slice 0 tree (`tar` copy outside the worktree, `.venv` symlinked). One golden byte flipped in `tests/golden/mcp_responses.json`: the `ping` response `"id": 2` becomes `"id": 9`. Command: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<tmp> .venv/bin/python -m pytest tests/test_mcp_golden.py -q -p no:cacheprovider`. Result: rc=1, test fails.

Failing output (tail):

```
        assert list(actual) == list(expected)
        for name in expected:
>           assert actual[name] == expected[name], f"golden mismatch: {name}"
E           AssertionError: golden mismatch: ping
E           assert '{"jsonrpc": ..."result": {}}' == '{"jsonrpc": ..."result": {}}'
E             
E             - {"jsonrpc": "2.0", "id": 9, "result": {}}
E             ?                          ^
E             + {"jsonrpc": "2.0", "id": 2, "result": {}}
E             ?                          ^

tests/test_mcp_golden.py:88: AssertionError
=========================== short test summary info ============================
FAILED tests/test_mcp_golden.py::test_mcp_responses_match_golden - AssertionE...
1 failed in 0.47s
```

The real tree was not edited for this proof.

## Slice 1 mutation proof

Throwaway copies under the job tmp dir (`s1_m1`..`s1_m3`, made from `tar` of the Slice 1 tree, `.venv` symlinked). The real tree was not edited. Each run: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<tmp> .venv/bin/python -m pytest <files> -q -p no:cacheprovider`. The pytest summary lines below are the evidence; the shell `rc` in the saved files is from `tail`, not pytest.

M1: removed the `if not enabled(): return` check in `emit` (`agent_system/core/events.py`). Result: 7 failed, 16 passed.

```
FAILED tests/test_events.py::test_flag_off_writes_nothing
FAILED tests/test_events.py::test_only_exact_one_enables[0]
FAILED tests/test_events.py::test_only_exact_one_enables[true]
FAILED tests/test_events.py::test_only_exact_one_enables[yes]
FAILED tests/test_events.py::test_only_exact_one_enables[]
FAILED tests/test_events.py::test_only_exact_one_enables[01]
FAILED tests/test_events.py::test_flag_is_read_per_call
7 failed, 16 passed in 0.36s
```

M2: removed the per-field `str()` guard (`try/except` in `_fmt`). Result: 2 failed, 21 passed.

```
FAILED tests/test_events.py::test_unformattable_field_yields_one_event_with_placeholder
FAILED tests/test_events.py::test_unformattable_message_yields_placeholder
2 failed, 21 passed in 0.33s
```

M3: deleted the `AGENT_SYSTEM_EVENTS` row from the temp copy of `docs/reference/flags.md`. Result: 5 failed, 3 passed.

```
FAILED tests/test_flag_ledger.py::test_real_ledger_passes
FAILED tests/test_flag_ledger.py::test_real_ledger_has_slice1_flags
FAILED tests/test_flag_ledger.py::test_expired_row_fails
FAILED tests/test_flag_ledger.py::test_expiry_day_itself_passes
FAILED tests/test_flag_ledger.py::test_missing_owner_and_bad_expiry_fail
5 failed, 3 passed in 0.26s
E   AssertionError: assert ['AGENT_SYSTE...o ledger row'] == []
E     Left contains one more item: 'AGENT_SYSTEM_EVENTS: used in source but has no ledger row'
```

## Slice 1 conditions (C1) — mutant X3

Added `test_failing_stderr_write_is_dropped_and_counted` (BrokenPipeError, OSError) and `test_keyboard_interrupt_from_stderr_propagates` to `tests/test_events.py`.

Mutant X3: in a disposable copy (`tmp/s1fix_mut.*`), the outer `except Exception:` of `emit` narrowed to `except ValueError:`.

```
FAILED tests/test_events.py::test_failing_stderr_write_is_dropped_and_counted[exc0]
FAILED tests/test_events.py::test_failing_stderr_write_is_dropped_and_counted[exc1]
2 failed, 16 passed in 0.20s
```

Unmutated `tests/test_events.py`: 18 passed. X3 killed.

## Slice 2 mutation proof

Throwaway copies `s2_m1`..`s2_m4` under the job tmp dir (tar of the Slice 2 tree, `.venv` symlinked). Command: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<tmp> .venv/bin/python -m pytest tests/test_mcp_correlation.py -q -p no:cacheprovider --tb=line`. Unmutated: 8 passed.

M1: removed the `finally` reset (`token` never reset). Result: 4 failed, 4 passed. Failed: `test_correlation_ids_differ_per_request_and_reset_after`, `test_correlation_is_none_after_successful_request`, `test_flag_off_writes_nothing_and_keeps_error_response`, `test_flag_off_binds_no_correlation_id` (the leaked id also reaches the later flag-off tests).

```
AssertionError: assert ['11173db290d...c4b2eef899c4'] == [None]
4 failed, 4 passed in 0.29s
```

M2: removed the `events.emit("tool_error", ...)` call. Result: 3 failed, 5 passed. Failed: `test_flag_on_handler_error_emits_one_event_with_request_correlation_id`, `test_raising_str_still_gets_error_response_and_one_event`, `test_long_fields_are_capped_in_event_only`.

```
assert 0 == 1
 +  where 0 = len([])
3 failed, 5 passed in 0.38s
```

M3: replaced the `if events.enabled():` guard around `bind_correlation` with `if True:`. Result: 1 failed, 7 passed. Failed: `test_flag_off_binds_no_correlation_id`.

```
AssertionError: assert ['6cd708b4e1a...73095612abe0'] == [None]
1 failed, 7 passed in 0.36s
```

M4: removed the `try/except` around `str(exc)` in the helper. Result: 2 failed, 6 passed. Failed: `test_raising_str_still_gets_error_response_and_one_event`, `test_raising_str_with_flag_off_still_gets_error_response`.

```
assert "Error execut...itic': no str" == 'Error execut... Unprintable>'
2 failed, 6 passed in 0.28s
```

All four mutants killed. Real tree not edited for mutation.

## Slice 2 timing (this machine, same session)

- Dispatch `handle_message` (`agent_memory_search`, empty DB), median of 5 x 200 calls: base 45a05ef 589 µs; Slice 2 597 µs. The Slice 0 figure (1048 µs) was taken under different machine load, so it is not directly comparable.
- Helper overhead on a stub dispatch (median of 5 x 1e6): direct 0.034 µs, via `_dispatch_with_correlation` 0.503 µs, so +0.47 µs per dispatch. Flag-off check `events.enabled()` 0.49 µs. Threshold 2 µs (D13) met.

## Slice 2 suite and static

- Full suite (`AGENT_SYSTEM_NO_EMBED=1`, `AGENT_SYSTEM_DB_DIR` and `HYPOTHESIS_STORAGE_DIRECTORY` from `mktemp -d` prefix `s2_`, `timeout 900`, `-p no:cacheprovider`): 1644 passed, 2 skipped, rc=0, 242.8 s. Base 45a05ef collects 1638 items (1636 passed, 2 skipped). Delta +8 = `tests/test_mcp_correlation.py`.
- Golden `tests/test_mcp_golden.py` passes unchanged; `tests/golden/` not touched.
- Static: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` exit 0.

## Slice 2 evaluator conditions (C1, C2, F3; D15 ruling 2026-12-14)

Evidence source: disposable copies under `tmp/s2fix_*` (job tmp dir), `.venv` symlinked. Real tree edited only for the fix and tests.

**Flag-off comparison (C1/D15).** Matrix: 8 exception kinds x 3 tool names = 24 cases (`value_error`, `raising_str`, `int_str` (`__str__` returns int), `plain`, `empty`, `long_msg` 1000 chars, `long_cls` 300-char class name, `astral` 600 chars), run through `handle_message` with flag off. Base 45a05ef vs fix: byte-identical (`cmp` of the JSON dumps). Pre-fix HEAD differed on exactly the 6 raising-`__str__` and non-str-`__str__` cases. Base confirmed first: `raising_str` raises `ValueError("no str")` and `int_str` raises `TypeError` out of `handle_message`; no output written.
Flag on: fix vs pre-fix HEAD, 24 cases, no diffs.

**Mutants (disposable copies of the fixed tree, `tests/test_mcp_correlation.py`).**
- drop `from exc` (F3): 1 failed, 10 passed (`test_flag_on_reraise_chains_original_exception`). Killed.
- remove flag-off bare `raise` (D15): 2 failed, 9 passed. Killed.
- remove `error_type` cap (C2): 1 failed, 10 passed (`test_error_type_is_capped_in_event_only`). Killed.

**Event line size (C2), flag on, measured from `emit` output.** Worst case: three 256-char fields of astral characters (`message`, `error`, `error_type`): 9,338 bytes. Control characters (6 bytes each) with 256 chars in two fields: 3,206 bytes. Pre-fix HEAD with a 300-char astral class name: 9,866 bytes (uncapped `error_type`). Plan corrected accordingly.

**Tests.** Targeted (`test_mcp_correlation.py`, `test_mcp_golden.py`, `test_mcp_server.py`): 51 passed. Golden files unchanged (`tests/golden/` not touched).
Full suite (`AGENT_SYSTEM_NO_EMBED=1`, DB and hypothesis dirs from `mktemp -d` prefix `s2fix_`, `timeout 900`, `-p no:cacheprovider`): 1647 passed, 2 skipped, rc=0, 196 s. Delta vs 858cae8 (1644): +3 (the D15 test is inverted, not added).
Static: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` exit 0.

## Slice 3 mutation proof (Generator)

Throwaway copies `s3_m1`..`s3_m4` under the job tmp dir (tar of the Slice 3 tree without `.git`/`.venv`, `.venv` symlinked). The real tree was not edited for any mutation. Command: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<tmp> HYPOTHESIS_STORAGE_DIRECTORY=<tmp> .venv/bin/python -m pytest tests/test_runtime_invariants.py -q -p no:cacheprovider --tb=line`. Unmutated: 9 passed.

M1: guard removed in `dispatch` (`if events.enabled():` replaced by `if True:`), so raw size is computed with the flag off. Result: 1 failed, 8 passed. Killed by `test_flag_off_never_calls_report_budget`.

```
FAILED tests/test_runtime_invariants.py::test_flag_off_never_calls_report_budget
assert [1] == []
1 failed, 8 passed in 0.42s
```

M2: containment removed from `_report_budget` (outer `except Exception:` narrowed to `except ZeroDivisionError:`, so a serializer RuntimeError escapes). Result: 1 failed, 8 passed. Killed by `test_report_budget_survives_serializer_fault`.

```
FAILED tests/test_runtime_invariants.py::test_report_budget_survives_serializer_fault
RuntimeError: serializer broke once
1 failed, 8 passed in 0.46s
```

M3: session `events.emit("session_accounting_failed", ...)` removed. Result: 3 failed, 6 passed. Killed by the flag-on session tests.

```
FAILED tests/test_runtime_invariants.py::test_flag_on_session_failure_emits_event_and_keeps_warn
FAILED tests/test_runtime_invariants.py::test_flag_on_session_event_inside_request_has_correlation_id
FAILED tests/test_runtime_invariants.py::test_session_event_fields_are_capped_at_256
3 failed, 6 passed in 0.55s
```

M4: 256-char cap dropped from `_event_text`. Result: 1 failed, 8 passed. Killed by `test_session_event_fields_are_capped_at_256`.

```
AssertionError: assert 1000 == 256
1 failed, 8 passed in 0.32s
```

## Slice 3 flag-off byte identity (Generator)

Base tree `77cc1de` extracted with `git archive` to a job tmp dir. Scenario script (`s3_scenario.py`, outside the repo): `MCPServer` with a locked session manager (`RuntimeError("database is locked")`), four `tools/call` requests (small output, oversize dict, oversize str, small output) with `session_id`, flag unset. Same script run against base and the Slice 3 tree, `AGENT_SYSTEM_EVENTS` unset.

- stdout: byte-identical (`cmp`, 16,953 bytes).
- stderr: byte-identical (`cmp`, 292 bytes, four WARN lines).

## Slice 3 timing (Generator, same machine, same session)

Flag-off `dispatch` of a stub `agent_critic` (session manager None, small dict output), `timeit` 200,000 calls x 7 runs, median per process. Two processes per tree, interleaved in time.

| Tree | Median µs/dispatch (process 1) | Median µs/dispatch (process 2) |
|---|---|---|
| base `77cc1de` | 2.466 | 2.750 |
| Slice 3 | 3.408 | 3.752 |

Delta about +0.9 to +1.0 µs per dispatch with the flag off. Within the 2 µs ceiling (D13). The cost is the single `events.enabled()` lookup (Slice 2 measured 0.49 µs for the same lookup). Machine noise is visible in the spread; this is a recorded measurement, not a CI assertion (D10).

## Slice 3 suite and static (Generator)

- Full suite (`AGENT_SYSTEM_NO_EMBED=1`, DB and hypothesis dirs from `mktemp -d` prefix `s3_`, `timeout 900`, `-p no:cacheprovider`): 1656 passed, 2 skipped, rc=0, 423.65 s. Delta vs Slice 2 (1647 passed): +9 = `tests/test_runtime_invariants.py`. Wall time is about 2x the Slice 2 run (196 to 243 s); not investigated here, machine load was not controlled. The suite-time gate (base x 1.10) is for Slice 6.
- Targeted: `tests/test_runtime_invariants.py`, `tests/test_mcp_golden.py`, `tests/test_mcp_correlation.py`: 21 passed.
- Static: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` exit 0.

## Slice 3 evaluator conditions (C1 to C3)

- C1 (flag-off identity, after the fix): scenario `scen.py` (outside the repo) run on base `77cc1de` (`git archive`) and on the fix, `AGENT_SYSTEM_EVENTS` unset. Session managers: none, locked `RuntimeError`, and a `__str__`-raising exception. Outputs: small dict, oversize dict, oversize str, multibyte str, non-serializable dict, plus a direct `dispatch` call. stdout `cmp` identical (excluding the package banner line), stderr `cmp` identical (438 bytes, 6 WARN lines). Direct raising-`__str__` path: `ValueError` escapes on both trees.
- C1 (flag on): same scenario, `AGENT_SYSTEM_EVENTS=1`: 12 `session_accounting_failed` events (locked and unprintable sessions, 6 each), stdout identical to flag-off stdout. Event line precedes the WARN line for the same call (flag on only).
- C2 mutants, disposable copies (`tests/test_runtime_invariants.py`, targeted):
  - O2 (`raw_bytes = len(text)`): 1 failed (`test_budget_event_multibyte_text_measures_bytes[8193-True]`), 14 passed. Killed.
  - O5 (`json.dumps(..., default=str)` in `_report_budget`): 2 failed (`test_budget_event_non_serializable_dict_measures_str[0-False]`, `[1-True]`), 13 passed. Killed.
  - Unmutated: 15 passed.
- C3 timing, flag off, stub `agent_critic`, `dispatch` 200,000 calls x 7 runs, median per process, load average 3.5 to 7 on 12 cores:

| Tree | Process 1 (µs/dispatch) | Process 2 (µs/dispatch) |
|---|---|---|
| base `77cc1de` | 2.620 | 2.490 |
| Slice 3 fix | 3.328 | 3.273 |

  Delta about +0.7 to +0.8 µs (ceiling 2 µs). Re-measure on a quiet machine at the Slice 6 gate.
- C3 suite: `AGENT_SYSTEM_NO_EMBED=1`, DB and hypothesis dirs from `mktemp -d` prefix `s3fix_`, `timeout 900`, `-p no:cacheprovider`: 1662 passed, 2 skipped, rc=0, 189.81 s pytest wall (191 s command wall). Load average 3.5 to 7.9 during the run. Base median 246 s (`baseline.md`). Slice 2 was 196 to 243 s, Slice 3 Generator run 423.65 s under load. Re-measure at gate.
- Static: `scripts/check_static.py` exit 0.

## Slice 4 mutation proof (Generator)

Throwaway copies `s4_m1` and `s4_m2` under the job tmp dir (tar of the Slice 4 tree without `.git`/`.venv`, `.venv` symlinked). The real tree was not edited for any mutation. Command: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<tmp> HYPOTHESIS_STORAGE_DIRECTORY=<tmp> .venv/bin/python -m pytest tests/test_fault_injection.py -q -p no:cacheprovider --tb=line`. Unmutated: 12 passed, 1 xfailed.

M1: telemetry guard removed in `agent_system/mcp/tools.py` (the `try/except Exception: pass` around `self._telemetry.record_mcp_dispatch`, `:372-375` at this tree, called directly). Result: 4 failed, 8 passed, 1 xfailed. Killed by the telemetry tests, flag off and on.

```
FAILED tests/test_fault_injection.py::test_raising_telemetry_keeps_tools_call_response_valid[flag-off]
FAILED tests/test_fault_injection.py::test_raising_telemetry_keeps_tools_call_response_valid[flag-on]
FAILED tests/test_fault_injection.py::test_raising_telemetry_response_bytes_equal_working_telemetry[flag-off]
FAILED tests/test_fault_injection.py::test_raising_telemetry_response_bytes_equal_working_telemetry[flag-on]
4 failed, 8 passed, 1 xfailed in 0.72s
-  "text": "critic-ok"}], "isError": false}}
+  "text": "Error executing tool 'agent_critic': telemetry sink is down"}], "isError": true}}
```

M2: stdio containment removed in `agent_system/mcp/server.py` (`run_stdio` `except Exception as e:` replaced by `except SystemExit: raise`, so a write error escapes the loop). Result: 8 failed, 4 passed, 1 xfailed. Killed by all broken-stdout tests (in-process, flag off and on) and by the real-pipe child tests.

```
FAILED tests/test_fault_injection.py::test_broken_stdout_does_not_escape_run_stdio[flag-off-broken-pipe]
FAILED tests/test_fault_injection.py::test_broken_stdout_does_not_escape_run_stdio[flag-on-closed-stream]
FAILED tests/test_fault_injection.py::test_broken_pipe_on_real_stdout_is_contained_in_child[flag-off]
FAILED tests/test_fault_injection.py::test_broken_pipe_on_real_stdout_is_contained_in_child[flag-on]
8 failed, 4 passed, 1 xfailed in 0.97s
BrokenPipeError: [Errno 32] Broken pipe
assert 120 == 0
```

## Slice 4 real-pipe observation (base behavior, not a loop fault)

Child `MCPServer.run_stdio()` with stdout a pipe whose read end is closed, two `ping` requests on stdin, no `os._exit`: both responses fail with `[Errno 32] Broken pipe`, each logged as `Unexpected error in MCP stdio loop`, the loop reads to EOF. The process then exits with rc 120 from the interpreter shutdown flush (`Exception ignored while flushing sys.stdout`). The test calls `os._exit(0)` after `run_stdio` returns so the assertion covers the loop only. Shutdown rc 120 is recorded here, not asserted.

## Slice 4 flakiness

`tests/test_fault_injection.py` run 5 times in a row: 12 passed, 1 xfailed each run (0.92 to 1.20 s).

## Slice 4 suite and static (Generator)

- Full suite (`AGENT_SYSTEM_NO_EMBED=1`, DB and hypothesis dirs from `mktemp -d` prefix `s4_`, `timeout 900`, `-p no:cacheprovider`): 1674 passed, 2 skipped, 1 xfailed, rc=0, 159.35 s pytest wall. Delta vs the Slice 3 fixed tree (1662 passed, 2 skipped, C3 run): +12 passed, +1 xfailed = the new file.
- Static: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` exit 0.
- Production code, goldens: unchanged (`git diff b3851f0 -- agent_system tests/golden` empty).

## Slice 5 replay determinism (Generator)

- New file: `tests/test_replay_determinism.py` (4 tests). Replays the 4 `"mcp"` entries of `tests/fuzz_corpus/deep_cases.json` plus a fixed list of 7 requests (initialize, tools/list, ping, two `agent_memory_index`, one `agent_memory_search`, one unknown tool), in-process, twice. Each run: fresh run dir (DB and root), fresh `MCPServer`, `clear_skill_cache()` first.
- Normalizer (single function `_normalize`): server version to `<VERSION>`, per-run dir to `<RUN>`, `ins-<12 hex>` to `<ID>`, dashed and 32-hex uuids (including event correlation ids) to `<UUID>`, ISO-8601 timestamps to `<TIMESTAMP>`, `"duration_ms"` values to `<DURATION>`. Its own test proves it erases only those values and keeps differences in non-volatile fields.
- Tests: flag off (two runs byte-identical); flag on (event lines from stderr, same kinds and order, one `tool_error` for the unknown tool, correlation id non-null); flag on responses equal flag off responses.
- Mutation proof (throwaway copies under the job tmp dir, real tree not edited). Each copy: `tests/test_replay_determinism.py` run with `-q`. Result: 2 failed, 2 passed for each mutant.
  - m1 (counter in `ping` response, `server.py`): `FAILED test_replay_flag_off_is_byte_identical`, `FAILED test_flag_on_responses_match_flag_off`; `'{"jsonrpc": "2.0", "id": 7, "result": {"seq": 1}}' != '{"jsonrpc": "2.0", "id": 7, "result": {"seq": 3}}'`.
  - m2 (random shuffle of `TOOLS_SCHEMA` in `tools/list`, `tools.py`): same two failures; first diff at `"id": 102` (`tools/list`).
  - m3 (non-uuid counter id `ins-<n>` instead of `uuid4` at `tools.py:709`): same two failures.
- Nondeterminism in product code: none found. No xfail added.
- Flake check: the file run 5 times in a row, 4 passed each run.
- Full suite (`AGENT_SYSTEM_NO_EMBED=1`, DB and hypothesis dirs from `mktemp -d` prefix `s5_`, `timeout 1800`, `-p no:cacheprovider`): 1684 passed, 2 skipped, rc=0 (EXIT=0), 378.95 s pytest wall.
- Static: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` exit 0.
- Production code, goldens: unchanged (`git diff origin/feat/runtime-truth-s4 -- agent_system tests/golden` empty).

## Slice 5 fixup (Generator, 2026-12-15; Evaluator verdict `ev5_slice5_verdict.md`)

User decisions: normalizer "Giữ, thu hẹp (Recommended)"; hash seed "Thêm check (Recommended)". Tests and docs only. No product code change (`git diff 52dccc8 -- agent_system tests/golden` empty).

- Normalizer narrowed to structural rules (exact list in `contract.md`, Slice 5). Full-text ISO regex removed. User text under non-volatile keys is preserved.
- New tests: `test_replay_is_identical_across_hash_seeds` (two subprocesses, PYTHONHASHSEED 0 and 12345, timeout 180 s each), `test_user_memory_text_survives_normalization`. Flag-on replay now has two `tool_error` events (requests 107 and 109); the test asserts kinds and messages in request order.
- Product nondeterminism under hash seed: none found on the replay set. No xfail added.
- File run 5 times: 6 passed each run (1.0 to 5.5 s).
- Mutants, throwaway copies under the job tmp dir (`s5fix_m2`, `s5fix_eo`, `s5fix_nov`), command `.venv/bin/python -m pytest tests/test_replay_determinism.py -q`:
  - m2 (`ping` returns a set-ordered list, `server.py`): 1 failed, 5 passed. `FAILED test_replay_is_identical_across_hash_seeds`. The in-process tests pass, as the verdict predicted.
  - event-order swap (`events.emit` holds one event and prints the next one first): 1 failed, 5 passed. `FAILED test_replay_flag_on_events_are_identical`: `['another_missing_tool', 'no_such_tool'] != ['no_such_tool', 'another_missing_tool']`.
  - normalizer over-reach (full-text ISO regex put back in `_normalize`): 2 failed, 4 passed. `FAILED test_user_memory_text_survives_normalization` (the user text is rewritten, so the survival assertion fails first) and `FAILED test_normalizer_erases_only_declared_volatile_values` (`'{"content": "freeze 2026-01-01T10:00:00Z"}' == '{"content": "freeze 2027-05-05T18:30:00Z"}'`).

## Slice 5 full-suite record (Generator, 2026-12-15)

Runs of the Slice 5 tree, recorded for Gate 2. Command for each: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=<mktemp -d> HYPOTHESIS_STORAGE_DIRECTORY=<mktemp -d> timeout 1800 .venv/bin/python -m pytest -q -p no:cacheprovider`.

| Tree | Run | Result | EXIT |
|---|---|---|---|
| Slice 5 fixup, first Generator run | full suite | 1684 passed, 2 failed (`test_deep_fuzz` deadline) | 1 |
| Slice 5 fixup, second Generator run | full suite | 1685 passed, 1 failed (`test_deep_fuzz` deadline) | 1 |
| Slice 5 fixup, Evaluator run (`00f2ae5`) | full suite, load avg 3.5 to 9.4 | 1686 passed, 2 skipped | 0 |
| Slice 5 condition fix (this run) | full suite, 175.22 s pytest wall (176 s command wall), load not sampled | 1686 passed, 2 skipped | 0 |

- Known flake, not in scope: the two failing runs were `test_deep_fuzz.py` per-case deadline failures (2 s after READY, `tests/test_deep_fuzz.py:92`). The code is unchanged since c9c7f6d. It is pre-existing and tracked separately; fixing the deadline needs an edit to `test_deep_fuzz.py`, which this slice does not touch.
- Static: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` exit 0.

## Slice 5 condition fix (Generator, 2026-12-15; Evaluator verdict `ev5b_fixups_verdict.md`)

- Normalizer narrowed from any-depth keyed rules to explicit JSON paths (exact list in `contract.md`, Slice 5). Derived from the real replay output: `result.serverInfo.version` (initialize), top-level `correlation_id` of event lines, `item_id` inside `result.content[].text` payloads (search results). `at`, `ts`, `timestamp`, `created_at`, `updated_at`, `duration_ms` and `item_id` elsewhere do not occur in the output, so their rules were removed, and nested `text` payloads are no longer parsed for any key but `item_id`.
- Evaluator counter-examples are now tests that must compare UNEQUAL (`test_normalizer_erases_only_declared_volatile_values`): nested text array with `duration_ms` (12 vs 900), nested text array with `at` ISO, list under `at`, 32-hex `correlation_id` nested in a text array, and an `at` ISO inside user-shaped content.
- Existing normalizer cases moved to the new paths. Keys removed from the rule set are now in the "different" list.
- File run 5 times: 6 passed each run (0.98 to 1.05 s), see the replay table above for the suite.
- Mutant proof (throwaway copy under `.../tmp/s5cond_mut`, real tree not edited): the any-depth `_scrub` restored in `_normalize`. Result: `test_normalizer_erases_only_declared_volatile_values` fails (first counter-example `{"at": ...}` erased). Run directly against the mutant normalizer, all four nested counter-examples are erased (EQUAL), and against the new normalizer all four compare UNEQUAL.
- Production code and goldens unchanged: `git diff 00f2ae5 -- agent_system tests/golden` empty.

## Slice 6 full gate run (Generator, 2026-12-15)

Tree: `d79e1d2` (Slice 5 tick on top of `8e79f05`). Product code and goldens unchanged. Raw timing log (`s6_timing.txt`, interleaved base/HEAD, load per run):

```
== bench base1
uptime: up 23:19,  1 user,  load average: 5.44, 3.83, 4.99 | loadavg: 5.44 3.83 4.99 | nproc: 12
{"tree": "/home/alexheiz/.claude/jobs/ae784125/tmp/s6_base", "get_us": 0.46703603699279483, "dispatch_med_us": 672.6368149975315, "dispatch_runs_us": [573.8, 858.3, 845.6, 672.6, 544.9]}
== bench head1
uptime: up 23:19,  1 user,  load average: 5.17, 3.80, 4.97 | loadavg: 5.17 3.80 4.97 | nproc: 12
{"tree": "/mnt/second_drive/Agent_system/.claude/worktrees/agent-a5a497580afb77fbd", "get_us": 0.45775605698872823, "enabled_us": 0.4513102880009683, "emit_off_us": 0.5866872119950131, "dispatch_med_us": 577.2687850549119, "dispatch_runs_us": [622.5, 577.3, 620.6, 547.1, 540.9]}
== suite base1 /home/alexheiz/.claude/jobs/ae784125/tmp/s6_base
uptime: up 23:20,  1 user,  load average: 4.68, 3.74, 4.94 | loadavg: 4.68 3.74 4.94 | nproc: 12
WALL_base1=312.174886741
uptime: up 23:25,  1 user,  load average: 3.93, 6.31, 6.00 | loadavg: 3.93 6.31 6.00 | nproc: 12
2 failed, 1607 passed, 2 skipped in 311.68s (0:05:11)
EXIT=1
== suite head1 /mnt/second_drive/Agent_system/.claude/worktrees/agent-a5a497580afb77fbd
uptime: up 23:25,  1 user,  load average: 3.93, 6.31, 6.00 | loadavg: 3.93 6.31 6.00 | nproc: 12
WALL_head1=280.462062429
uptime: up 23:30,  1 user,  load average: 5.52, 6.86, 6.37 | loadavg: 5.52 6.86 6.37 | nproc: 12
1686 passed, 2 skipped in 279.91s (0:04:39)
EXIT=0
== bench base2
uptime: up 23:30,  1 user,  load average: 5.52, 6.86, 6.37 | loadavg: 5.52 6.86 6.37 | nproc: 12
{"tree": "/home/alexheiz/.claude/jobs/ae784125/tmp/s6_base", "get_us": 0.3959231560002081, "dispatch_med_us": 575.4086749948328, "dispatch_runs_us": [575.4, 590.7, 565.8, 571.3, 584.7]}
== bench head2
uptime: up 23:30,  1 user,  load average: 6.09, 6.95, 6.40 | loadavg: 6.09 6.95 6.40 | nproc: 12
{"tree": "/mnt/second_drive/Agent_system/.claude/worktrees/agent-a5a497580afb77fbd", "get_us": 0.41670655700727366, "enabled_us": 0.47923449199879536, "emit_off_us": 0.5536598000035156, "dispatch_med_us": 604.6503600373399, "dispatch_runs_us": [604.7, 606.7, 626.6, 584.8, 574.8]}
== suite base2 /home/alexheiz/.claude/jobs/ae784125/tmp/s6_base
uptime: up 23:30,  1 user,  load average: 5.48, 6.77, 6.35 | loadavg: 5.48 6.77 6.35 | nproc: 12
WALL_base2=282.537604564
uptime: up 23:35,  1 user,  load average: 10.48, 9.21, 7.50 | loadavg: 10.48 9.21 7.50 | nproc: 12
1609 passed, 2 skipped in 270.53s (0:04:30)
EXIT=0
== suite head2 /mnt/second_drive/Agent_system/.claude/worktrees/agent-a5a497580afb77fbd
uptime: up 23:35,  1 user,  load average: 10.48, 9.21, 7.50 | loadavg: 10.48 9.21 7.50 | nproc: 12
WALL_head2=271.852710659
uptime: up 23:39,  1 user,  load average: 6.10, 10.55, 8.84 | loadavg: 6.10 10.55 8.84 | nproc: 12
1686 passed, 2 skipped in 270.84s (0:04:30)
EXIT=0
== bench base3
uptime: up 23:39,  1 user,  load average: 6.10, 10.55, 8.84 | loadavg: 6.10 10.55 8.84 | nproc: 12
{"tree": "/home/alexheiz/.claude/jobs/ae784125/tmp/s6_base", "get_us": 0.41305145899241325, "dispatch_med_us": 556.0579249868169, "dispatch_runs_us": [569.3, 539.9, 565.0, 556.1, 550.7]}
== bench head3
uptime: up 23:39,  1 user,  load average: 6.10, 10.55, 8.84 | loadavg: 6.10 10.55 8.84 | nproc: 12
{"tree": "/mnt/second_drive/Agent_system/.claude/worktrees/agent-a5a497580afb77fbd", "get_us": 0.4084726589935599, "enabled_us": 0.42065704001288395, "emit_off_us": 0.5089766669989331, "dispatch_med_us": 568.725849952898, "dispatch_runs_us": [568.7, 579.9, 577.9, 539.2, 561.0]}
== suite base3 /home/alexheiz/.claude/jobs/ae784125/tmp/s6_base
uptime: up 23:39,  1 user,  load average: 5.77, 10.33, 8.79 | loadavg: 5.77 10.33 8.79 | nproc: 12
WALL_base3=192.284095769
uptime: up 23:43,  1 user,  load average: 4.14, 7.79, 8.10 | loadavg: 4.14 7.79 8.10 | nproc: 12
1609 passed, 2 skipped in 191.78s (0:03:11)
EXIT=0
== suite head3 /mnt/second_drive/Agent_system/.claude/worktrees/agent-a5a497580afb77fbd
uptime: up 23:43,  1 user,  load average: 4.14, 7.79, 8.10 | loadavg: 4.14 7.79 8.10 | nproc: 12
WALL_head3=178.491175155
uptime: up 23:45,  1 user,  load average: 5.93, 7.69, 8.04 | loadavg: 5.93 7.69 8.04 | nproc: 12
1686 passed, 2 skipped in 177.95s (0:02:57)
EXIT=0
DONE
```

- HEAD suite, 3 of 3 runs: `1686 passed, 2 skipped`, EXIT=0.
- Static: `PATH=$PWD/.venv/bin:$PATH .venv/bin/python scripts/check_static.py` exit 0 (mypy and compileall run inside it).
- Golden and product diff: `git diff origin/feat/runtime-truth-s5 -- agent_system tests/golden` empty.
- Plan deliverables for Slice 6 (todo.md): full run and static, counts and time compared with base, flag-off golden unchanged, flag-on and flag-off timings recorded. Done. Rollback drill: not in the Slice 6 todo entry; not run here (plan Rollback section lists it as a verification, to confirm at the gate).
- Gate result: wall time PASS (HEAD median 271.9 s vs limit 310.8 s), but the machine was not quiet (load 3.9 to 10.5), so it is marked [VERIFY].
- Known limit: the flag-on figure (2.89 us) was taken with stderr to /dev/null, not a terminal or pipe.

## Slice 6 gate re-run and rollback drill (Generator, 2026-12-15, user decisions)

Scope: docs and tests only. No product code change. Slice 6 is NOT ticked in `todo.md`.

- Gate baseline: interleaved re-measure (5 pairs). Full table and gate result in `baseline.md`, "Slice 6 gate re-measure". Suite wall, medians: base 205.4 s (4 valid runs), HEAD 210.7 s (5 valid runs), ratio 1.026, limit 1.10. PASS, margin 15.2 s. [VERIFY]: load not quiet.
- Excluded from median: base pair 4 (rc 1, `test_deep_fuzz` INCOMPLETE and `test_mcp_open_pipe` TimeoutError), listed in `baseline.md`.
- Flag-off per-request cost, measured: +2.10 us in-process (ceiling 2 us, FAIL), stdio +2.65 us per request. Not fixed in product code; decision for the user.
- Rollback drill:
  - (a) HEAD `dbbc4cd`, flag unset, full suite: 1686 passed, 2 skipped, rc 0. Golden test: 1 passed, rc 0.
  - (b) Throwaway worktree `s6b-revert` from `dbbc4cd`, then `git revert --no-edit 38381a7..dbbc4cd` (21 commits, rc 0, no conflicts). Product diff vs base is empty. Full suite: 1609 passed, 2 skipped, rc 0 (base level). The throwaway worktree and branch were removed after the run.
  - Flag-only rollback: sufficient for response bytes (suite and golden pass with flag unset). Not a full runtime rollback: flag-off cost stays, and F4 (`_log` swallow, not flag-gated) stays.
- Job scripts and logs: `/home/alexheiz/.claude/jobs/ae784125/tmp/` (prefix `s6b_`): `s6b_scripts/run_all.sh`, `s6b_results.tsv`, `s6b_micro.json`, `s6b_micro.out`, `s6b_*.log`.
- Remaining [VERIFY]: quiet machine (never met, load 3.6 to 11.5); micro-measurement noise and the stdio figure.

## Slice 6 check reduction (Generator, 2026-12-15, user choice "Giảm check")

- Scope: `agent_system/mcp/server.py` (`_write_response`), one new test in `tests/test_mcp_correlation.py`. Flag-off output unchanged. F4 `_log` untouched. Slice 6 NOT ticked.
- Change: the write path reads `events.enabled()` only when the write raises. Success path: no check. Flag-off no-op request: 3 reads become 2 (the 3rd read in `tools.py:366` is outside the scope and is left as a follow-up; see `baseline.md`, "Check reduction re-measure").
- Caching: no cross-request caching. The flag is still read per request; the new test toggles the env on one server between requests.
- Test added: `test_flag_is_read_per_request_not_cached_on_one_server`. It records the correlation id seen by dispatch and checks the event's `correlation_id`, so it fails alone under a sticky cache.
- Mutant (throwaway copy, `s6c_mut`): every `events.enabled()` in `server.py` routed through a process-wide first-read cache. Grouped run (4 files): 4 failed, 45 passed. Isolated new test: 1 failed. Before the test was tightened, the new test passed under the mutant and the flag-off tests caught it; that is why the correlation assertion was added.
- Targeted files, 3 runs each: 55 passed, rc 0 each (`test_fault_injection`, `test_mcp_correlation`, `test_events`, `test_replay_determinism`, `test_mcp_golden`).
- Static gate: `.venv/bin/python scripts/check_static.py` exit 0 (ruff, mypy, compileall).
- Full suite at f0d8d76, Evaluator run: EXIT=0, 1687 passed, 2 skipped, 196.0 s (load 6.2 at start, 4.7 at end). The new test accounts for +1 over dbbc4cd (1686).
- Full suite at f0d8d76, Generator run: EXIT=1, 1685 passed, 2 failed (load-induced flakes: `test_deep_fuzz[graph]`, `test_mcp_open_pipe`). Both passed in isolation. Same flakes reproduce on base 38381a7 under load (`s6b_pair4_base.log`). Not product failures.
- Commit trailers (C5): `761899a` and `c50dfe2` (pre-Slice-6) carry a Haiku 5.5 trailer, `ceebcf7` (pre-Slice-6) has none. Slice 5 and 6 commits carry Opus 5.5. No history rewrite; the PR description records the trailer state.
- Measurements: `baseline.md`, "Check reduction re-measure". Per-request +1.34 us vs 2.00 us ceiling. [VERIFY]: load not quiet.

## HARD GATE 2 Evaluator conditions (fix branch g2rt-fix, from 38365d2)

- C6 (user choice "Thêm test"): `test_mid_write_flag_flip_emits_stdio_write_failed` in `tests/test_fault_injection.py`. Flag off at write start; the stdout stub sets `AGENT_SYSTEM_EVENTS=1` just before raising. Expects one `stdio_write_failed` event with non-null `correlation_id`. Passes on the real tree.
- Mutant mut2 (throwaway copy; `server.py` `_write_response` captures `events.enabled()` before the write): the new test FAILS (`tests/test_fault_injection.py:300`, `1 failed`). The mutant is killed.
- Load flakes (user choice "Pass, theo dõi riêng"): at `38365d2`, `tests/test_deep_fuzz.py` alone round 1 `9 passed` (163 s, EXIT=0), round 2 `9 passed` (170 s, EXIT=0); `tests/test_mcp_open_pipe*` alone `1 passed` (EXIT=0). All three flakes are pre-existing and load-only (report section 8 item 2).
- Machine load at the full-suite start: 9.27 (uptime before the run). See report section 9.
- No product code changed under `agent_system/`. The only product-tree diff is `.gitignore` (`.venv/` line changed to `.venv`, duplicate `.venv/` removed in the Virtual Environments block; from `bf467f0`, previously undisclosed).
- Approval records: HARD GATE 1 "duyệt plan runtime-truth, bắt đầu Slice 0" (verbatim, chat). Slice approvals in chat: "duyệt Slice N, bắt đầu Slice N+1". Gate 2 start: "duyệt Slice 6, chạy HARD GATE 2".
- Doc: report folded section 9 into 8.1 (8 sections), SHIP GO line recorded, Gate 1 confirmation added (user 2026-12-15).
