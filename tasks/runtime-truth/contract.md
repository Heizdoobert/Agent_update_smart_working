# Runtime Truth Contract

Revision 2 (after HARD GATE 1 FAIL). Amendment numbers refer to the Amendment log in `plan.md`.

## Global rules

These rules apply to every slice. A slice that breaks one of them is rejected.

1. Additive and reversible. Every change adds code or tests. Existing lines are not rewritten. The only permitted edit to existing source is the named call-site or the named `except`/`emit` addition in the slice that names the file.
2. No new runtime dependencies. Standard library only. Test-only tooling already in the project may be used.
3. Stdlib only in production code. Event lines are written with `print(json_line, file=sys.stderr)`. `logging` is not used (YAGNI: no handler, no global logger state, no propagation into host logging). Amendment 12.
4. Flags default off. Every feature flag is an environment variable with a row in `docs/reference/flags.md` (owner, default, expiry, removal action). Owner is "repo maintainer". Expiry is 2027-06-30 unless the row says otherwise. Enforced by `tests/test_flag_ledger.py` (Slice 1). Amendment 8.
   - Flags are read per call (`os.environ.get` inside the function), never cached at import. Tests toggle with `monkeypatch`.
   - Config keys are exempt from the ledger and are listed by name in the ledger test: `AGENT_SYSTEM_NO_EMBED`, `AGENT_SYSTEM_DB_DIR`, `AGENT_SYSTEM_CLAUDE`, `AGENT_SYSTEM_NO_WIZARD`. Amendment 8, E6.
5. No silent invariant violation, and no raise into the product path. Violations are emitted as events (kind, correlation id, message). When the events flag is off, behavior is unchanged from baseline. Violation policy: see `plan.md`, "Violation policy".
6. Responses are byte-identical with the flag off. Golden tests in `tests/golden/` (created by Slice 0 on the base SHA) must pass unchanged in every later slice.
7. Frozen functions. Runtime-truth slices (0 to 5) must not change: `agent_system/core/truncator.py` `truncate_json` (line 100); `agent_system/storage/sqlite_store.py` `_init_db` (line 95) and `execute_with_retry` (line 69). The base SHA is the baseline and may already contain the operator's Gate 2 fixes to these functions. Tests may call them.
8. No self-approval. A slice is done only after an independent Evaluator review passes and the user approves. The writing agent must not mark its own gate.
9. Every slice ships a fault-injection or replay proof, and a recorded mutation proof (see rule 11).
10. Output is under budget and valid JSON in every test that exercises the MCP path.
11. Every slice's verification includes, in this order:
    - `AGENT_SYSTEM_NO_EMBED=1 AGENT_SYSTEM_DB_DIR=$(mktemp -d) .venv/bin/python -m pytest <slice files> -q`
    - `.venv/bin/python scripts/check_static.py`
    - Mutation proof: in a throwaway copy of the worktree (`cp -r`, never the real tree), remove the named guard, rerun the named test, and save the FAILING output to `tasks/runtime-truth/progress.md`. The real tree is never edited for the mutation.
12. Interpreter: `.venv/bin/python` (CPython 3.14.10). See `baseline.md`.

## Event module contract (Slice 1, used by Slices 2 and 3)

File: `agent_system/core/events.py`.

- `ENV_FLAG = "AGENT_SYSTEM_EVENTS"`. Enabled only when the value is exactly `"1"`.
- `EVENT_KINDS = frozenset({"tool_error", "budget_violation", "session_accounting_failed", "stdio_write_failed"})`. Closed set. Amendment 5 / E2. `stdio_write_failed` added by the Slice 4 fixup (user decision F1, 2026-12-15).
- `enabled() -> bool`: reads the env var on each call.
- `new_correlation_id() -> str`: `uuid.uuid4().hex`. Called only when enabled (keeps flag-off cost at one env lookup).
- `_correlation: ContextVar[str | None]`, default `None`. `bind_correlation(cid) -> Token`, `reset_correlation(token) -> None`.
- `emit(kind: str, message: object, **fields: object) -> None`. Never raises.
  - Returns immediately when disabled.
  - Unknown `kind` (not in `EVENT_KINDS`): with the flag on, dropped and counted, nothing written. With the flag off, `emit` returns before the kind check, so nothing is counted.
  - Record: `{"kind": kind, "correlation_id": <current id or null>, "message": ..., **fields}`. Every message and field value is formatted with `str()` inside emit's try (ints and bools kept as-is). A value whose `str()` raises becomes `"<unformattable: TypeName>"`, so the event is still written once. Then `json.dumps(record)`. A failure building or writing the whole record drops the event and counts it.
  - Written as exactly one line: `print(line, file=stream, flush=True)` where `stream = sys.stderr`. If `sys.stderr is None`, the event is dropped and counted (never falls back to stdout). Amendment 9.
  - Any exception in building, serializing, or writing is caught, and the in-process counter is incremented.
- `dropped_count() -> int`: returns the in-process drop counter. Exposed here, not in doctor (see plan, Violation policy).
- Correlation id is `null` outside a request (CLI, direct `dispatch` calls). Tested. Amendment 5 / E3.

## Per-slice contracts

### Slice 0: baseline capture (test-only)

- Allowlist: `tests/golden/mcp_responses.json` (new); `tests/test_mcp_golden.py` (new).
- Run on the base SHA, before any other slice.
- Content: a fixed list of JSON-RPC requests (`initialize`, `tools/list`, `ping`, invalid params, unknown method, unknown tool, one `tools/call` whose handler is monkeypatched to return output above the default budget so the truncation bytes (C1) are covered). Requests are run against a fixture root and `AGENT_SYSTEM_DB_DIR` set to `tmp_path`. Absolute tmp paths are replaced by `<ROOT>` before comparison. The tools that embed uuids (`agent_memory_index`) are excluded.
- Acceptance: `test_mcp_golden.py` passes on the base SHA and compares every response byte-for-byte with the golden file.
- Fault proof: the golden test fails when one golden byte is changed (mutation run on a temp copy of the golden).
- Version normalization (R7): `serverInfo.version` (`agent_system/mcp/server.py:84`) is replaced by `<VERSION>` before comparison. Regeneration only by `GOLDEN_UPDATE=1 .venv/bin/python -m pytest tests/test_mcp_golden.py`; off by default, never silent.
- Note: the byte-flip mutation proves the comparison harness, not a product guard.
- Measurements recorded in `baseline.md` (suite counts, suite time, flag-off lookup, dispatch median).
- Rollback: `git revert` (test-only).

### Slice 1: events module and flag ledger

- Allowlist: `agent_system/core/events.py` (new); `tests/test_events.py` (new); `docs/reference/flags.md` (new); `tests/test_flag_ledger.py` (new).
- Acceptance:
  - Flag off: `emit` writes nothing, reads env per call.
  - Flag on: one JSON line per event on stderr, with `correlation_id` from the contextvar or `null`.
  - Unknown kind: dropped and counted, nothing written, no raise.
  - Field whose `__str__` raises: one event is written, that field reads `"<unformattable: TypeName>"`, no raise, `dropped_count()` unchanged.
- Closed stderr (`sys.stderr` replaced by a closed stream) and `sys.stderr is None`: each returns without raising, writes nothing to stdout, and increments `dropped_count()`.
  - Correlation contextvar is reset after `reset_correlation`.
  - Ledger row for `AGENT_SYSTEM_EVENTS` (default off, owner repo maintainer, expiry 2027-06-30) and for `AGENT_SYSTEM_LLM_PATCH` (existing; default off; owner repo maintainer; expiry 2027-06-30).
  - Ledger test (literal-string check, not AST): every `AGENT_SYSTEM_[A-Z_]+` token found in `agent_system/**/*.py` must be either a feature-flag row or in the config exempt list. Every feature row must have a non-empty owner, a default, and an ISO expiry date. The test fails when `date.today()` is past an expiry. The check is a function `check_ledger(ledger_path, source_root)` so a fixture can point it at a modified copy.
- Cost: flag off ≤ 2 µs added per dispatch (single threshold, D13; checked at gate review against the Slice 0 measurement, not in CI). Flag on: timing recorded in `baseline.md`; not asserted in CI.
- Ledger renewal: changing an expiry is a one-line edit of the row with the reason in the row. The ledger test fails by design after the expiry date.
- Fault proof: raising `__str__` field, closed stream, `None` stderr (above).
- Mutation proofs (run in a throwaway copy, output saved to `progress.md`):
  - remove the `enabled()` check in `emit`: `test_flag_off_writes_nothing` fails;
  - remove the per-field `str()` guard: raising-`__str__` test fails;
  - delete the `AGENT_SYSTEM_EVENTS` row from a temp copy of the ledger: ledger test fails.
- Rollback: unset `AGENT_SYSTEM_EVENTS`; `git revert` (docs and tests included).

### Slice 2: MCP per-request correlation

- Allowlist: `agent_system/mcp/server.py` (edit: one call-site and one new helper method only); `tests/test_mcp_correlation.py` (new).
- Change (amendment 3): no re-indent of `server.py:104-119`. Line 105 `content_text = self.tools.dispatch(tool_name, arguments)` becomes `content_text = self._dispatch_with_correlation(tool_name, arguments)`. The new helper:
  ```python
  def _dispatch_with_correlation(self, tool_name: str, arguments: dict[str, Any]) -> str:
      token = None
      if events.enabled():
          token = events.bind_correlation(events.new_correlation_id())
      try:
          return self.tools.dispatch(tool_name, arguments)
      except Exception as exc:
          events.emit("tool_error", tool_name, error=exc, error_type=type(exc).__name__)
          raise
      finally:
          if token is not None:
              events.reset_correlation(token)
  ```
  The existing `except` at `server.py:110-119` is unchanged and still produces `isError: true`.
- Acceptance:
  - Flag off: golden tests (Slice 0) pass unchanged.
  - Flag on: a handler that raises produces the `isError` result (unchanged) and one `tool_error` event with a non-null `correlation_id`.
  - Flag on, handler raises an exception whose `__str__` raises: `isError: true` result and exactly one `tool_error` event with `error` = `"<unformattable: TypeName>"` (R2).
  - Flag on, two sequential `tools/call` requests: different correlation ids; after the request the contextvar is `None`.
- Fault proof: handler raises, flag on, event emitted; stdio loop survives.
- Mutation proofs: remove the `finally` reset → "contextvar is None after request" fails; remove the `emit` line → `tool_error` test fails.
- Rollback: unset flag; `git revert`.

### Slice 3: session WARN and budget events

- Allowlist: `agent_system/mcp/tools.py` (edit: one `emit` in the existing session `except` at line 374-376, one guarded block in `dispatch`, one helper); `tests/test_runtime_invariants.py` (new).
- Change:
  - Session `except` keeps the `print(...)` line exactly as is. Add one guarded block before it (amended 2026-12-14, Evaluator C1): `if events.enabled(): events.emit("session_accounting_failed", _event_text(tool_name), error=_event_text(exc), error_type=_event_text(type(exc).__name__))`. It must run before the print, because the print formats `exc` and a raising `__str__` would skip a later emit. Flag off: no emit, the print is unchanged.
  - Budget: raw size computed only when the flag is on (amendment 4 / G3). In `dispatch`, after `raw_output = handler(arguments)`:
    ```python
    if events.enabled():
        self._report_budget(tool_name, raw_output, budget)
    ```
    `_report_budget` (new helper) does the whole computation inside its own try/except: `text` is what the shaping guard measures (amended 2026-12-14, Evaluator C2, replacing `json.dumps(raw, default=str)`, which fired one step early on non-serializable dicts): `raw` if `str`; for `dict`/`list`, `json.dumps(raw, ensure_ascii=False)` with fallback `str(raw)` on `TypeError`/`ValueError`; otherwise `str(raw)`. `raw_bytes = len(text.encode("utf-8"))` (UTF-8 bytes, not characters); if `raw_bytes > budget`, `events.emit("budget_violation", "output over budget", tool=tool_name, raw_bytes=raw_bytes, budget=budget)`. It returns `None`; it never raises. Response returned is unchanged.
- Acceptance:
  - Flag off: `json.dumps` is never called from `_report_budget` (test monkeypatches `json.dumps` to raise and expects normal output).
  - Flag on, session manager raises: dispatch returns the response; `session_accounting_failed` event is emitted with the correlation id (or `null` outside a request); the stderr WARN line is still printed.
  - Flag on, oversize raw output: one `budget_violation` event; response bytes identical to flag-off response.
  - Correlation id is `null` for direct `dispatch` calls outside a request. Tested.
- Fault proof: session manager that raises; dispatch still returns.
- Mutation proofs: remove the `try/except` in `_report_budget` → a raising-serializer test fails; remove `if events.enabled()` guard → the monkeypatched `json.dumps` test fails; remove the `emit` in session except → session event test fails.
- Rollback: unset flag; `git revert`.

### Slice 4: fault-injection suite (tests only)

Slice 4 fixup (user decisions 2026-12-15, Evaluator verdict F1, F2, F4). Approved amendments to this slice:
- F1: `agent_system/core/events.py` adds the kind `stdio_write_failed`. `agent_system/mcp/server.py` moves the response write into `_write_response`, which, only when `events.enabled()`, binds a fresh correlation id, and on failure emits `stdio_write_failed` (`error` and `error_type` capped at `_EVENT_FIELD_CAP`) and re-raises. The xfail is removed; the test uses `capsys` because events go to `sys.stderr`.
- Slice 6 check reduction (user choice 2026-12-15, "Giảm check"): `_write_response` reads `events.enabled()` only in the failure branch. A successful write makes no check. Output and event contract are unchanged. Pinned by `test_flag_is_read_per_request_not_cached_on_one_server`.
- F4 (approved flag-off behavior change, double-failure only): `_log` swallows `OSError` and `ValueError` from the stderr write, so `run_stdio` keeps looping when stdout and stderr both fail. Test: `test_stdout_and_stderr_both_failing_keeps_loop_running`.
- F2 and F3: documented in `plan.md`, "Slice 4 fixup decisions". No code change.

- Allowlist: `tests/test_fault_injection.py` (new). No source changes.
- Scope (amendment 5): only the two faults not already covered. The other three are covered and are linked, not duplicated:
  - Telemetry raise (new): replace `dispatch`'s `self._telemetry` with an object whose `record_mcp_dispatch` raises. Assert `tools/call` returns valid JSON-RPC with `isError: false` and the stdio loop processes the next line.
  - Broken stdout (new): stdout whose `write` raises `BrokenPipeError`. Assert `run_stdio` keeps reading and attempts the second request, and that nothing propagates out of `run_stdio`.
  - Handler raise: covered by `tests/test_mcp_server.py:402` and `:464`. Linked in a comment; no duplicate test.
  - SQLite locked: covered by `tests/test_integration_boundaries.py:199`. Linked.
  - Oversize output: covered by `tests/test_mcp_tools.py:63` and `:979`. Linked.
- Acceptance: the two new tests pass on the base SHA plus Slices 1 to 3, with no source changes. Check: the only new file is `tests/test_fault_injection.py`, and no existing file under `agent_system/` differs from the Slice 3 state.
- Dependencies: none. The two tests assert JSON-RPC output and loop survival only, not event emission (amendment 5).
- Mutation proofs: remove the `except` around `record_mcp_dispatch` in a temp copy (`tools.py:358-359`) → telemetry test fails; remove the `except Exception` in `run_stdio` (`server.py:141-142`) → broken-stdout test fails.
- Rollback: `git revert` (test-only).

### Slice 5: replay determinism (tests only)

- Allowlist: `tests/test_replay_determinism.py` (new).
- Replay set (amendment 6):
  - the 4 entries of `"mcp"` in `tests/fuzz_corpus/deep_cases.json`, in-process, and `AGENT_SYSTEM_DB_DIR` per run as in `tests/test_deep_fuzz.py:127`. The root is a per-run root (`run_dir / "root"`, created fresh each run), not `case["root"]` (`tests/test_deep_fuzz.py:30`);
  - plus a fixed list of 9 `tools/call` and protocol requests that include `agent_memory_index` (the only uuid source, `agent_system/mcp/tools.py:657`), added because the 4 existing entries never call it (planner-level extension, justified in `plan.md`). Two calls to unknown tools (positions 107 and 109) give two `tool_error` events with flag on, so the event order is checked.
- Before each run: `clear_skill_cache()` (`agent_system/mcp/tools.py:315`). `_SKILL_REGISTRY_CACHE` (`tools.py:312`) is module-global, so run 2 would otherwise hit run 1's cache (R1).
- Each run uses a fresh `AGENT_SYSTEM_DB_DIR` (`tmp_path` per run) and a fresh `MCPServer`.
- Hash seed: a second check replays in two fresh subprocesses with `PYTHONHASHSEED=0` and `PYTHONHASHSEED=12345` (timeout 180 s each) and compares the normalized output. An in-process replay cannot see hash-seed order differences.
- Normalization (approved by the user, 2026-12-15, "Giữ, thu hẹp"; narrowed to explicit paths in the Slice 5 condition fix). The normalizer parses each response or event line as JSON and rewrites only these exact JSON paths, the places where volatile values occur in the replay output:
  1. `result.serverInfo.version` equal to the server version → `<VERSION>` (`initialize` response);
  2. exact per-run root and DB path strings (textual, run-dir only) → `<RUN>`;
  3. `correlation_id` at the top level of an event line (`agent_system/core/events.py`), whole value a dashed uuid or 32-hex string → `<UUID>`;
  4. `result.content[].text` of a tool result, when it is a JSON array or object: parsed, `item_id` on the object or on each object element of the array (the `agent_memory_search` payload) matching `ins-[0-9a-f]{12}` → `ins-<ID>`, re-serialized.
  No other rule exists. `at`, `ts`, `timestamp`, `created_at`, `updated_at` and `duration_ms` do not occur in the replay output, so they are not rewritten; a new occurrence fails the comparison and needs a deliberate rule. Any other key at any depth, including nested in tool-result text (for example `at`, `duration_ms`, `correlation_id`, or a list under `at`), and every other string, is compared as is. No full-text regex is applied, so user-supplied text (memory content, queries, notes) is preserved. Rule 2 is the only textual rewrite, and it matches only the exact run path.
- Acceptance: run 1 and run 2 are byte-equal after normalization. A user memory text containing a timestamp, a uuid and a 32-hex string survives normalization, and two runs with different user text compare unequal (`test_user_memory_text_survives_normalization`).
- Proof: the test itself. Mutations, in throwaway copies (real tree not edited):
  - `ping` returns a set-ordered list (hash-seed dependent): killed by the cross-process test only (in-process replay cannot see it);
  - `events.emit` swaps adjacent events: killed by the event order assertion;
  - the full-text ISO regex put back in `_normalize`: killed by the user-text survival test and the normalizer test.
  - Mutation: in a temp copy, make `tools.py:657` non-deterministic beyond the regex (for example a counter-based id with a different width) → test fails.
- `mcp_seed.txt` is not used (8 bytes, no JSON-RPC content).
- Rollback: `git revert` (test-only).

## Review and approval

- Evaluator review: an independent reviewer that did not write the slice must pass it.
- User approval: the user approves each slice before merge. The writing agent does not mark approval.
