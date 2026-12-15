# Runtime Truth Plan

Status: HARD GATE 1: Evaluator PASS (amendments applied); user approval pending.

Revision 2, after HARD GATE 1 FAIL (see `evaluation.md`). Corrected claims and file:line citations are in `baseline.md`. The contract is in `contract.md`, the task list in `todo.md`.

## Goal

Make the agent-system MCP runtime observable and provably fault-tolerant without changing behavior for existing users. Add a small stdlib-only event channel that is off by default, correlate MCP requests, emit classified events for invariant violations that are currently only printed or swallowed, and prove containment with targeted fault tests and a replay test.

## Base

- Generator starts only from a committed SHA with `git status` empty, including untracked files: 38381a7b56b656535eb65d888d7d592e71991e53 (`git status` clean except the `.venv` symlink). Details in `baseline.md`.
- The operator commits the in-progress `truncator.py` and `sqlite_store.py` fixes first. They are concurrent Gate 2 work, not runtime-truth work.
- Slice 0 captures goldens, timeit numbers, and suite counts and time on that SHA.
- Interpreter: `.venv/bin/python` (CPython 3.14.10), per `pyproject.toml:5` and CI. This overrides the 3.11 default in the global protocol for this repo.

## Scope

In scope:
- `agent_system/core/events.py` (new): stdlib event emitter, off by default, writes one JSON line to stderr.
- Per-request correlation id in `tools/call` (one call-site change, one helper).
- Session-accounting WARN and budget violations emitted as classified events. Existing prints and response bytes unchanged.
- Fault tests for the two faults not already covered (telemetry raise, broken stdout).
- Replay determinism test over the MCP corpus.
- Flag ledger `docs/reference/flags.md` for feature flags, with a test that enforces owner, default, and expiry.

Out of scope:
- Rollout, canary, auto-rollback, metrics export, dashboards, distributed tracing (see N/A).
- Reviving the removed feature-flag JSON loader (`1977543`).
- Changing `truncate_json`, `_init_db`, `execute_with_retry` (contract rule 7).
- Changing response bytes of any tool while the flag is off.
- Seeded planner determinism (no seed exists; see Residual risks).

## Decisions

| # | Decision | Reason |
|---|---|---|
| D1 | Events opt-in: `AGENT_SYSTEM_EVENTS=1`, default off | Contract rule 4 |
| D2 | Events written with `print(..., file=sys.stderr)`; no `logging` | YAGNI. A logging handler adds global logger state and propagation to host logging for one line of output. Amendment 12. |
| D3 | Flags read per call, never cached at import | Tests toggle with `monkeypatch`. Amendment 10 (E5). |
| D4 | Correlation id server-generated (`uuid4().hex`) only when enabled; `null` outside a request | Keeps flag-off cost at one env lookup. Amendment 5 (E3). |
| D5 | Closed event kinds: `tool_error`, `budget_violation`, `session_accounting_failed`, `stdio_write_failed` (added by the Slice 4 fixup, see below). Unknown kind is dropped and counted, never raised | Amendment 5 (E2). |
| D6 | Ledger is for feature flags only. Config keys (`AGENT_SYSTEM_NO_EMBED`, `AGENT_SYSTEM_DB_DIR`, `AGENT_SYSTEM_CLAUDE`, `AGENT_SYSTEM_NO_WIZARD`) are listed as exempt by name in the ledger test | Amendment 8 (E6) |
| D7 | Flag owner "repo maintainer" (role). Expiry 2027-06-30, enforced by the ledger test | Amendment 8 (E4) |
| D8 | Ledger test is a literal-string check (regex over source text), not an AST scanner | Amendment 12 (Y4). Catches every `AGENT_SYSTEM_*` token, which is what a flag needs. |
| D9 | Ledger row lands in Slice 1 with the first flag | Amendment 2 (G1) |
| D10 | Timing (flag-off lookup, flag-on emit, suite time) measured in Slice 0 and recorded, not asserted in CI | Shared runners make µs assertions flaky across the 3-OS matrix. Thresholds still apply at gate review. |
| D11 | Replay adds a fixed `tools/call` list to the 4 `deep_cases` entries | The 4 entries never call `agent_memory_index`, the only uuid source (`agent_system/mcp/tools.py:657`), so the corpus alone tests almost nothing. Extension is in the same test file. |
| D12 | Event fields are formatted with `str()` inside `emit`'s try; a field whose `str()` raises becomes `"<unformattable: TypeName>"` and the event is still written once | Lets the `tool_error` path emit exactly one event even when the exception's `__str__` raises (R2) |
| D13 | One flag-off threshold: 2 µs added per dispatch, checked at gate review against Slice 0's measurement, never in CI | Removes the conflicting 1 µs stop rule (R4) |

## Violation policy (amendment 9)

Replaces the earlier "[VERIFY fallback]" line.

- `emit` never raises into the product path.
- If serialization fails, or writing to `sys.stderr` raises (closed stream), or `sys.stderr is None`, the event is dropped and an in-process counter `dropped_count()` is incremented. The event never falls back to stdout, because stdout is the JSON-RPC channel.
- Unknown kind: dropped and counted.
- A field whose `str()` raises is recorded as `"<unformattable: TypeName>"`; the event is still written once (D12).
- Exposure: `events.dropped_count()`, checked by tests. Not wired into `doctor`: `doctor` runs in a separate process, so an in-process counter would always read 0 there. This is the simplest honest equivalent of "exposed via doctor/snapshot" (amendment 9 allows an equivalent that is justified).
- Ceiling: while the flag is on, a closed stderr is silent to the user. Stated as a known limit; the counter is visible only to in-process callers.

## Surface map

| Surface | Assertions | Invariants | Existing proof | New proof (slice) | Flags | Status |
|---|---|---|---|---|---|---|
| MCP tools/call and dispatch (`mcp/server.py:95-119`, `mcp/tools.py:345`) | Output within budget, valid JSON | Handler exceptions contained | `tests/test_mcp_server.py:402,464`; `tests/test_mcp_tools.py:63,979`; `tests/test_deep_fuzz.py` | Correlation + `tool_error` (2); golden (0); replay (5) | `AGENT_SYSTEM_EVENTS` (new) | Planned |
| Session accounting (`mcp/tools.py:372-376`, `core/session.py:111`) | Atomic record of usage | Failure is printed and not raised | `tests/test_tier3_adversarial.py:235` (`test_mcp_concurrent_dispatch_isolation`) | WARN event + no-raise (3) | N/A (event only, follows `AGENT_SYSTEM_EVENTS`) | Planned |
| Telemetry (`mcp/tools.py:372-375`, `metrics.py`) | Snapshot shape stable | Best-effort, never raises | Non-raising uses in `tests/test_telemetry_session.py`; swallow tested in `tests/test_fault_injection.py` | Telemetry raise (4) | N/A | Planned |
| SQLite store (`storage/sqlite_store.py:69,95`) | Lock retry bounded | Non-lock errors not retried | `tests/test_integration_boundaries.py:199,251` | None (linked in 4); no source change | N/A | Existing only |
| Truncator (`core/truncator.py:100,189`) | Valid JSON, bounded | Property tests | `tests/test_property_invariants.py` | Golden covers truncation bytes (0) | N/A | Tests only |
| LLM patcher (`reflection/llm_patcher.py:50`) | Off unless flag set | Never implicit (costs tokens) | No gate test | Ledger row only (1); gate test is residual risk | `AGENT_SYSTEM_LLM_PATCH` (existing, default off) | Ledger only |
| CLI installer (`sdk/installer.py:185-223`) | Dry-run writes nothing | Dry-run plan equals real plan | `tests/test_installer.py` (uses `dry_run`) | None | N/A | Not in scope unless a gap is found |

Removed rows (amendment 7): planner A*/MCTS; canary and shadow-compare. Reasons in N/A.

## N/A

- Canary and rollout: no traffic and no deploy target. Shadow-compare is not a real invariant here.
- Auto-rollback: rollback is unsetting `AGENT_SYSTEM_EVENTS` and `git revert` per slice. No runtime cohort exists.
- Dashboards, SLO, metrics export: no collector. Output is stderr lines only.
- Distributed correlation: single-process stdio loop, so one per-request id is enough.
- Planner determinism (A*, MCTS): `agent_system/reasoning/mcts.py:140,142` use unseeded global `random`, and nothing under `agent_system/` takes a seed. Adding a seed parameter changes planner behavior, which breaks contract rule 1. Residual risk, not a slice.
- Feature-flag JSON loader: removed in `1977543`; flags stay env vars read by their caller.

## Containment

| Layer | Fault class | Guarantee | Status |
|---|---|---|---|
| Stdio loop (`server.py:144-145`, write in `_write_response` at `server.py:174-197`) | Unexpected exception, including broken stdout | Logged to stderr; loop continues; flag on: `stdio_write_failed` event with correlation id (Slice 4 fixup). Stderr also broken: loop continues (approved behavior change, F4) | Existing; broken-stdout and double-failure tests in Slice 4 |
| Tool call (`server.py:104-119`) | Handler exception | `isError: true` result; `tool_error` event when on | Existing (`test_mcp_server.py:402,464`); event in Slice 2 |
| Telemetry (`mcp/tools.py:372-375`) | Exception | Swallowed; flag-on exception: no event (best-effort, F2) | Existing swallow; test in Slice 4 |
| Session accounting (`mcp/tools.py:372-376`) | Store locked or raised | Printed WARN; no raise; event when on | Existing print; event in Slice 3 |
| Store (`sqlite_store.py:69,95`) | Lock contention | Bounded retry; non-lock not retried | Existing; no change |
| Output shaping (`mcp/tools.py:392`) | Oversize output | Shaped to budget; `budget_violation` event when on | Existing shaping; event in Slice 3 |
| Events module (`core/events.py`) | Unserializable, closed or None stderr, unknown kind | Never raises; drop and count | Slice 1 |
| Flags | Unset or any value other than `"1"` | Off; baseline behavior | Slice 1 |

## Cost budget

- Flag off, per dispatch: at most 2 µs added (D13). Single threshold. Measured in Slice 0 and checked at gate review (Slice 6), not a CI assertion. A value above 2 µs fails gate review.
- Flag on, per event: one stderr line. Time recorded in `baseline.md` at gate; not asserted in CI (D10).
- Suite wall time: at most base × 1.10 (local, median of 3).
- No new runtime dependency.

## Rollback

- Operational: unset `AGENT_SYSTEM_EVENTS`. Behavior returns to baseline with no code change.
- Code: `git revert` each slice in reverse order (5 to 1, then 0). Slices touch disjoint allowlists except Slices 2 and 3, which both edit different files (`server.py`, `tools.py`).
- Verification after rollback: full suite passes with the base counts in `baseline.md`.

## Residual risks

- Planner randomness (MCTS unseeded global `random`, `reasoning/mcts.py:140,142`): not tested for determinism. Accepted; out of scope.
- LLM patcher gate (`reflection/llm_patcher.py:50`): no gate test. Accepted; out of scope. Ledger row exists.
- Closed stderr with flag on: events are silent to the user; only `dropped_count()` in-process shows it (Violation policy).
- Replay corpus is small (4 entries); the fixed `tools/call` list extends it (D11). Not a general fuzz claim.

## Open questions

None open. Defaults used are in D1 to D11 and are recorded in `baseline.md`.

## Amendment log

| # | Evaluator amendment | Change in this revision |
|---|---|---|
| 1 | Clean base SHA; goldens and timing on it | Base section; Slice 0 captures goldens, timing, counts on base SHA (`baseline.md`) |
| 2 | Slice 1 includes `flags.md` and `test_flag_ledger.py` | Slice 1 allowlist (`contract.md`), D9 |
| 3 | Helper method for `tools/call`; no re-indent | Slice 2: `_dispatch_with_correlation`; `server.py:105` call-site only |
| 4 | Raw size only when flag on; event kinds; `null` correlation | Slice 3 `_report_budget` behind `enabled()`; event contract; D4, D5 |
| 5 | Telemetry raise and broken stdout only; link existing tests | Slice 4 scope; existing tests linked |
| 6 | Replay `deep_cases` `"mcp"` in-process; normalize uuid; drop `mcp_seed.txt` | Slice 5; D11; `baseline.md` claim 2 and 3 |
| 7 | Remove planner and canary rows; N/A and residual risk | Surface map; N/A; Residual risks |
| 8 | Owner, expiry enforced, feature-only ledger with config list | D6, D7; Slice 1 ledger test |
| 9 | Concrete violation policy | Violation policy section; counter via `dropped_count()` (doctor wiring declined, reason given) |
| 10 | Static gate and mutation proof per slice | Contract rule 11; `todo.md` per slice |
| 11 | Interpreter `.venv` 3.14.10 | Base section; `baseline.md` Interpreter |
| 12 | `print` vs `logging`; literal-string ledger check | D2, D8 |
| False claims 1-10 | Fixed | `baseline.md` Corrected claims table |
| Extra | Surface map, containment, and cost section updated to new facts | This file |
| R1 | Replay order-dependent via `_SKILL_REGISTRY_CACHE` (`tools.py:312`) | Slice 5 calls `clear_skill_cache()` (`tools.py:315`) before each run (contract) |
| R2 | Helper formatting `exc` can raise before `emit` | Helper passes `error=exc`; `emit` formats inside its try (D12); Slice 2 test with raising `__str__` |
| R3 | Rule 7 vs operator-committed base edits | Rule 7 scoped to runtime-truth slices 0-5; base may contain operator fixes (contract) |
| R4 | Two flag-off thresholds (1 µs stop vs 2 µs) | Single 2 µs threshold, gate-review check (D13, Cost budget) |
| R5 | Clean-tree precondition ignored untracked files | Precondition requires `git status` empty incl. untracked (todo.md, baseline.md) |
| R6 | Citation `test_deep_fuzz.py:25-30` wrong | Root at `:30`, DB dir at `:127` (contract Slice 5, baseline claim 2) |
| R7 | Golden breaks on version bump (`server.py:84`) | `serverInfo.version` normalized to `<VERSION>`; regen only with `GOLDEN_UPDATE=1` (contract Slice 0) |

## Slice 4 fixup decisions (user, 2026-12-15; Evaluator verdict `ev4_slice4_verdict.md`)

- F1 (user chose "Thêm event"): new kind `stdio_write_failed` in `EVENT_KINDS`. Emitted from `_write_response` only when `events.enabled()`, when the stdout write or flush raises. The write runs under a fresh correlation id, so `correlation_id` is not null. The plain stderr line `Unexpected error in MCP stdio loop: ...` is kept unchanged. The write failure is re-raised to the loop, so the loop still logs once and continues. Flag off: the write path reads `events.enabled()` only on failure (Slice 6 check reduction, 2026-12-15), so a successful write adds no check, and output is byte-identical.
- F2 (user chose "Chấp nhận"): flag-on exception. A telemetry raise is swallowed with no event and no `dropped_count()` change. "Best-effort, never raises" is the telemetry invariant, and telemetry is outside the event surface. Pinned by `test_raising_telemetry_keeps_tools_call_response_valid`.
- F3 (Evaluator ruling, accepted; recorded in Known limits): shutdown rc 120 after broken stdout. Base interpreter flush behavior, flag-independent. The test child uses `os._exit(0)` to isolate the loop from this.
- F4 (user chose "Sửa _log"): approved flag-off behavior change, limited to the double-failure case. `_log` swallows `OSError` and `ValueError` from the stderr write, so a broken stderr no longer escapes `run_stdio` (before: the exception escaped and the loop exited). Pinned by `test_stdout_and_stderr_both_failing_keeps_loop_running` (flag off and on). This is the only flag-off output change in runtime-truth, and it is a stop-crash fix, not a byte change.

## Known limits and Slice 2 notes (from Slice 1 verdict)

- No size cap on event lines. A huge `message` or field yields a huge stderr line while the flag is on. Ceiling is not set yet: Slice 2 call sites must cap `message` and string fields (value to be chosen in Slice 2).
- Signature misuse (missing positional `message`, `message=` as keyword) raises `TypeError` at the call site. "Never raises" covers runtime data only.
- Flag off: an unknown kind is not counted (`emit` returns before the kind check). Flag on: counted.
- Ledger scan covers `agent_system/**/*.py` string literals only. Flags read from `scripts/`, `tests/`, non-`.py` files, or dynamically built names are not covered. Widen the scan to `scripts/` in Slice 2, or keep this as a known limit.
- Shutdown exit code 120 after broken stdout (Slice 4 F3, accepted): when the stdout pipe reader is gone and buffered data remains, the base interpreter's shutdown flush prints `BrokenPipeError` and exits 120. Flag-independent; the loop does not raise. Only a host that treats a nonzero exit from a disconnected stdio child as a crash sees it. Not fixed here (product change, out of scope).
- `_dropped += 1` is not atomic on free-threaded CPython builds. Fine on the pinned 3.14.10 GIL build. Revisit if the free-threaded build is adopted.

## Slice 2 decisions (Generator, 2026-12-13)

- Event field cap: 256 characters per string field of `tool_error` (the `message` tool name and the `error` text), applied at the Slice 2 call site in `agent_system/mcp/server.py` (`_EVENT_FIELD_CAP`). Rationale: an event line is diagnostic; 256 chars covers typical exception text. `error_type` (the exception class name) is capped at the same 256. Measured worst case per line, flag on, three 256-char fields of astral-plane characters: 9,338 bytes (`ensure_ascii` writes each astral char as 12 bytes). The earlier 3.2 KB estimate was wrong: it counted two fields of control characters (6 bytes each) and no `error_type`. Uncapped `error_type` at HEAD measured 9,866 bytes with a 300-char class name and grows without bound; the cap bounds it. The 3 KB budget is not met by the event line; this is accepted for a diagnostic, flag-on-only line (C2 ruling, 2026-12-14). The response text is not capped. The cap is not in `events.py` (a Slice 1 file, outside the Slice 2 allowlist), so no stop was needed.
- Deviation (D14): the helper formats `str(exc)` itself inside its own try, not `emit`. The capped text must exist before `emit` is called, and the caller's `{exc!s}` needs the same safe text. `emit` still formats its own fields inside its own try (D12).
- Deviation (D15, flag-off response change for one case): a handler exception whose `__str__` raises used to escape `handle_message`, so no response line was written (verified at 45a05ef). The helper now re-raises `RuntimeError(text) from exc`, so the normal `isError: true` response is written with flag on and off. Normal exceptions produce the same response text as before. User ruling D15 (2026-12-14): fix to baseline. Flag off is now a bare `raise` as the first statement of the `except` block, so flag-off behavior is byte-identical to 45a05ef (a raising `__str__` escapes `handle_message` again, no response, no event). Flag on keeps the `isError: true` response with `<unformattable: TypeName>`.
- Slice 3 note: `session_accounting_failed` carries `error=exc` in the planned design. Its `error` field must use the same `_EVENT_FIELD_CAP` (256) applied to the formatted text, not the raw object, and `error_type` must be capped the same way. Do not emit an uncapped field.

## Slice 3 evaluator conditions (2026-12-14)

- C1: `session_accounting_failed` is emitted before the WARN print (flag on only). Known limit: with flag on, stderr order is event line, then WARN line. Flag off: stdout and stderr byte-identical to 77cc1de (scenario with locked, raising-`__str__`, and no session manager; oversize str, dict, unicode, and non-serializable outputs; direct dispatch).
- C1 known limit: a session exception whose `__str__` raises still escapes direct `dispatch` (base behavior, flag on and off). Flag on, the event is emitted first with `error` `<unformattable: TypeName>`. Inside a request, the server contains the escape as before.
- C2: budget measure = the shaping guard's measure (`ensure_ascii=False` serialization, UTF-8 bytes). Pinned by multibyte and non-serializable boundary tests. Mutants O2 (`len(text)`) and O5 (`default=str`) are killed.
- Known limit carried from Slice 2 notes: the ledger scan still covers `agent_system/**/*.py` only.

## Slice 6 known limits (Evaluator conditions C6, follow-up)

- Mid-write flag flip (C6): the flag is read only when the stdout write fails. If `AGENT_SYSTEM_EVENTS` turns on DURING a failing write, `stdio_write_failed` is emitted. Before f0d8d76 it was not. Flag off during the write: no change. Benign: env flips mid-request are not a supported operation. Pinned by test_mid_write_flag_flip_emits_stdio_write_failed (tests/test_fault_injection.py); mutant mut2 (skip the emit on mid-write flip) fails it.
- Follow-up, not a blocker: `agent_system/mcp/tools.py:366` still reads `events.enabled()` as the guard for `_report_budget` (`json.dumps` on the raw output). This is the per-request floor for the current design. Removing it needs a dispatch signature change (flag passed in), which the 2-argument test fakes do not allow. Revisit only if the flag-off cost is re-opened.
