# Runtime Truth TODO

Revision 2 (after HARD GATE 1 FAIL).

Common commands (interpreter: `.venv/bin/python`, CPython 3.14.10; see `baseline.md`):

```
AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=$(mktemp -d) .venv/bin/python -m pytest <files> -q
.venv/bin/python scripts/check_static.py
```

Every slice also records a mutation proof (contract rule 11) in `tasks/runtime-truth/progress.md`: throwaway copy, guard removed, failing output saved.

## Preconditions

- [ ] Operator commits the concurrent Gate 2 fixes (`agent_system/core/truncator.py`, `agent_system/storage/sqlite_store.py`, and related test edits).
- [ ] `git status` empty, including untracked files (`tests/test_gate2_m80_killers.py`, `tasks/deep-testing/source-fix-contract.md`, `tasks/runtime-truth/`, `.venv`). `.venv` is the only allowed untracked entry and is recorded in `baseline.md`.
- [x] Base SHA written into `baseline.md` (replace `[FILL AT BASE COMMIT]` and the same placeholder in `plan.md`).

## Slices

- [x] 0. Baseline capture (test-only, on base SHA)

  - Note: approved by user 2026-12-13 (Evaluator PASS WITH CONDITIONS, conditions closed in bf467f0).

  - Description: Create golden responses for a fixed MCP request list and monkeypatched oversize case. `serverInfo.version` normalized to `<VERSION>`; regeneration only with `GOLDEN_UPDATE=1`. Record suite counts, full-run wall time (median of 3), flag-off `os.environ.get` cost, and dispatch median in `baseline.md`.
  - Acceptance: golden test passes on base SHA; measurements filled; no thresholds invented.
  - Verification: `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=$(mktemp -d) .venv/bin/python -m pytest tests/test_mcp_golden.py -q`; `.venv/bin/python scripts/check_static.py`; mutation: flip one golden byte in a temp copy, test fails.
  - Files: `tests/golden/mcp_responses.json` (new), `tests/test_mcp_golden.py` (new)
  - Dependencies: preconditions above.

- [x] 1. Events module and flag ledger

  - Note: approved by user 2026-12-13 (Evaluator PASS WITH CONDITIONS, C1 closed in 45a05ef).

  - Description: `agent_system/core/events.py` per contract "Event module contract" (stdlib `print` to `sys.stderr`, contextvar correlation, closed kind set, drop-and-count). `docs/reference/flags.md` with rows for `AGENT_SYSTEM_EVENTS` and `AGENT_SYSTEM_LLM_PATCH`. `tests/test_flag_ledger.py` literal-string check with config exempt list and expiry enforcement.
  - Acceptance: flag off writes nothing; flag on writes one line per event; a field whose `__str__` raises yields one event with a placeholder; closed stderr and `sys.stderr is None` never raise and never write stdout; unknown kind dropped and counted; ledger test passes on real ledger and fails on temp copy with a row removed.
  - Verification: `... pytest tests/test_events.py tests/test_flag_ledger.py -q`; `check_static.py`; mutations: remove `enabled()` check, remove serialization try, delete ledger row in temp copy.
  - Files: `agent_system/core/events.py` (new), `tests/test_events.py` (new), `docs/reference/flags.md` (new), `tests/test_flag_ledger.py` (new)
  - Dependencies: slice 0.

- [x] 2. MCP per-request correlation

  - Note: approved by user 2026-12-14 (Evaluator PASS WITH CONDITIONS; D15 fixed to baseline per user ruling; C1/C2/F3 closed in 77cc1de).

  - Description: One call-site change at `agent_system/mcp/server.py:105` to `self._dispatch_with_correlation(...)`, plus the helper method. The `try/except` at lines 104-119 is not re-indented.
  - Acceptance: golden tests pass unchanged with flag off; flag on, handler raise gives `isError: true` (unchanged) and one `tool_error` event with non-null correlation id; handler exception whose `__str__` raises still gives `isError: true` and exactly one event (R2); contextvar is `None` after each request.
  - Verification: `... pytest tests/test_mcp_correlation.py tests/test_mcp_golden.py -q`; `check_static.py`; mutations: remove `finally` reset, remove `emit` line.
  - Files: `agent_system/mcp/server.py` (edit), `tests/test_mcp_correlation.py` (new)
  - Dependencies: slice 1.

- [x] 3. Session WARN and budget events

  - Note: approved by user 2026-12-14 (Evaluator PASS WITH CONDITIONS; C1/C2/C3 closed in b3851f0).

  - Description: In `agent_system/mcp/tools.py`: one `emit` after the existing session WARN print (`:374-376`), and `_report_budget` called only when `events.enabled()`. Raw size computed inside `_report_budget` only.
  - Acceptance: flag off, `json.dumps` not called by the budget path (monkeypatch test); flag on with raising session manager, dispatch still returns, event emitted, WARN still printed; flag on oversize output emits one `budget_violation` with unchanged response; `null` correlation id outside a request.
  - Verification: `... pytest tests/test_runtime_invariants.py tests/test_mcp_golden.py -q`; `check_static.py`; mutations: remove try in `_report_budget`, remove `enabled()` guard, remove session `emit`.
  - Files: `agent_system/mcp/tools.py` (edit), `tests/test_runtime_invariants.py` (new)
  - Dependencies: slice 1.

- [x] 4. Fault-injection suite (tests only)

  - Note: approved by user 2026-12-15 ("duyệt Slice 4"; fixups F1 to F4 applied, see `plan.md`).

  - Description: Two new tests only: telemetry raise (`tools.py:358-359` path) and broken stdout (`server.py:141-142` path). Handler raise, SQLite locked, and oversize output are linked to existing tests (`tests/test_mcp_server.py:402,464`; `tests/test_integration_boundaries.py:199`; `tests/test_mcp_tools.py:63,979`).
  - Acceptance: both new tests pass with no source changes; each asserts valid JSON-RPC and loop survival.
  - Verification: `... pytest tests/test_fault_injection.py -q`; `check_static.py`; mutations: remove telemetry `except`, remove stdio `except` (temp copy).
  - Files: `tests/test_fault_injection.py` (new)
  - Dependencies: none (asserts output, not events).

- [x] 5. Replay determinism (tests only)

  - Note: approved by user 2026-12-15 ("duyệt Slice 5"; normalizer narrowed and hash-seed check added, see `plan.md`).

  - Description: Replay `deep_cases.json` `"mcp"` (4 entries) plus a fixed `tools/call` list that includes `agent_memory_index`, in-process, twice. Each run: `clear_skill_cache()` (`tools.py:315`, R1), fresh DB dir, fresh server. Normalize `ins-[0-9a-f]{12}` to `ins-<ID>`. `mcp_seed.txt` is not used.
  - Acceptance: run 1 and run 2 byte-equal after normalization.
  - Verification: `... pytest tests/test_replay_determinism.py -q`; `check_static.py`; mutation: non-deterministic id in temp copy of `tools.py:657`.
  - Files: `tests/test_replay_determinism.py` (new)
  - Dependencies: slices 0 and 2.

- [x] 6. Full gate run (no new files)

  - Note: approved by user 2026-12-15 ("duyệt Slice 6, chạy HARD GATE 2"; Evaluator PASS WITH CONDITIONS on f0d8d76, check reduction in 7e24a27, see `progress.md`).

  - Description: Full `pytest -q` and `check_static.py` on the final tree. Compare with `baseline.md` counts and time.
  - Acceptance: `passed` = base passed + new tests; `skipped` and `xfailed` unchanged; wall time ≤ base × 1.10; flag-off golden unchanged; flag-on and flag-off event timings recorded.
  - Verification: as above, plus the full run output saved to `progress.md`.
  - Dependencies: slices 0 to 5.

## HARD GATE 1 (plan)

- [ ] Plan, contract, todo, and baseline written and consistent.
- [ ] Surface map covers all surfaces named in the source, with N/A reasons.
- [ ] Independent Evaluator review passed (not the writing agent).
- [ ] User approved the plan.

## HARD GATE 2 (per slice, before merge)

- [ ] Slice allowlist respected; no files changed outside it.
- [ ] Acceptance met; verification command passes.
- [ ] `check_static.py` passes.
- [ ] Mutation proof recorded in `progress.md` (failing output).
- [ ] Fault-injection or replay proof present and passing.
- [ ] Flag off: golden and baseline output unchanged.
- [ ] Flag default off and recorded in `docs/reference/flags.md` (from slice 1 onward).
- [ ] Baseline suite count unchanged or increased only by the new tests.
- [ ] Independent Evaluator review passed.
- [ ] User approved the slice.
