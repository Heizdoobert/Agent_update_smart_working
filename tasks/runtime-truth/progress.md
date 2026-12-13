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
