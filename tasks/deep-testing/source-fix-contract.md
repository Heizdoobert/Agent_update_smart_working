# Source fix contract (2026-12-13)

Scope: two product bugs pinned as strict xfail during Gate 2. Only these two source fixes, plus the test edits listed below.

## Bug 1: truncate_json dict branch undercounts `_omitted`

- Repro: `StructuralTruncator.truncate_json({"k1": "x"*10, "k2": "y"*100}, 22)` returned `{"_omitted": "1 keys"}` with both keys dropped. Expected `{"_omitted": "2 keys"}` (22 bytes).
- Root cause: the trim loop in `truncate_json` (dict branch) pops kept keys to fit the `_omitted` indicator but never increments the omitted count.
- Fix: increment `omitted` on each pop and rewrite `_omitted` from the updated count. Single place; `truncate_json` recursion and `truncate_payload` both route through it.
- File: `agent_system/core/truncator.py` (about lines 153-158).
- Callers checked: `truncate_payload` (`core/truncator.py`), `memory/scratchpad.py:82`, `mcp/tools.py:395,399`, recursion at `core/truncator.py:137`. Only the indicator value changes; no signature change.
- Test expectation change: `tests/test_mutation_killers.py::test_truncate_json_omitted_indicator_honest` pinned the buggy value `"1 keys"` for `{"a","b","c","d"}` at budget 30. Output is now `{"a": 1, "_omitted": "3 keys"}`, which matches the 3 dropped keys. Expectation updated to `"3 keys"`.

## Bug 2: `_init_db` creates indexes before ALTER adds their columns

- Repro: open a legacy `semantic_memories` table without `source_task_id` / `source_issue_key` -> `sqlite3.OperationalError: no such column`.
- Root cause: `CREATE INDEX ... ON semantic_memories(source_task_id / source_issue_key)` ran before the ALTER TABLE migration loop.
- Fix: move the two index statements after the ALTER loop. Fresh tables are unaffected (columns already exist from CREATE TABLE).
- File: `agent_system/storage/sqlite_store.py` (about lines 161-175). `_init_db` is called only from `SQLiteStore.__init__`.

## Files

- Product: `agent_system/core/truncator.py`, `agent_system/storage/sqlite_store.py`.
- Tests: `tests/test_mutation_killers.py` (xfail removed from `test_truncate_json_dict_omitted_count_matches_dropped_keys`; `"1 keys"` -> `"3 keys"`; unused `import pytest` removed for ruff F401), `tests/test_storage.py` (xfail removed from `test_legacy_semantic_table_without_source_columns_opens`).

## Acceptance

- The two previously strict-xfail tests pass as plain tests.
- `tests/test_mutation_killers.py tests/test_storage.py tests/test_semantic_mutation_killers.py tests/test_memory_upgrade.py tests/test_property_invariants.py`: 249 passed, exit 0.
- `.venv/bin/python scripts/check_static.py`: exit 0 (ruff, mypy, compileall, AST gate).

## Rollback

Revert the two source hunks and restore the two xfail markers and the `"1 keys"` expectation. `git revert` of the fix commit is the clean path; no schema or data migration is involved (index creation is `IF NOT EXISTS`, and reverting leaves created indexes in place harmlessly).

## Windows newline fixes (user-approved 2026-12-14)

Scope: CI run 49136243011 (sha bb3bc3b) showed Windows-only failures caused by CRLF on disk and by a POSIX-only hook-test harness. Only the items below change; Linux/macOS bytes stay identical.

### Fix 1: MCP stdio emits LF on every OS

- File: `agent_system/mcp/server.py` `MCPServer.run_stdio` (~lines 126-127). Defect: `reconfigure(encoding="utf-8", line_buffering=True)` leaves the platform newline translation in place, so on Windows each JSON-RPC line is written as `\r\n`.
- Failing proof: new `tests/test_mcp_tools.py::test_run_stdio_emits_lf_when_stream_translates_newlines` builds a `TextIOWrapper(newline="\r\n")` (the Windows translation, reproducible on Linux) and expects `\n`. It fails before the fix. The CI test `test_run_stdio_applies_utf8_and_line_buffering_to_text_stdout` is the Windows witness.
- Minimal fix: add `newline="\n"` to the existing `reconfigure` call. The `tools/call` dispatch (~:104-119) is not touched.
- Blast radius: on Linux/macOS `newline` is already `\n`, so the bytes are identical. Only Windows changes.
- Rollback: remove the `newline="\n"` argument (or `git revert` the commit).

### Fix 2: ingestion rules file written with LF

- File: `agent_system/sdk/ingestion.py:142` (`rules_path.write_text(..., newline="\n")`). Defect: `rules_bytes` is computed from the in-memory LF text, but Windows text mode writes CRLF, so `rules_bytes` (403) != `rules.md` size on disk (418). Asserted by `tests/test_mcp_tools.py::test_init_auto_scaffolds_rules_and_reports_manifest`.
- Also `agent_system/sdk/ingestion.py:153` (fallback `AGENTS.md` copy when symlink is refused). Same content as `rules.md`, which is the symlink target and is LF. Fixed for byte parity.
- Not changed (observations): `ingestion.py:171` writes `agent_plugin.json`. Its size is not reported and the test reads back in text mode, so it is not asserted. `sdk/wizard.py:153,169,206` and `sdk/installer.py:105,127,161,181` use the same platform-newline pattern. None assert a reported size or raw bytes; left as-is.
- Blast radius: Linux/macOS byte-identical. Windows rules files become LF, matching the symlink target and the reported size.
- Rollback: drop the `newline="\n"` arguments at lines 142 and 153.

### Fix 3 (test-side): `test_full_ingest_tier1_and_tier2_exact` CRLF fixture

- File: `tests/test_gate2_sdk_killers.py:582`. Diagnosis: the CI message `1.0` vs `1` is not the defect. `traces.reward` is `REAL`, so SQLite returns `1.0` on every OS, and `1 == 1.0` in Python. The first real diff is `observation '# Intro\r\n'` vs `'# Intro\n'`. The fixture wrote the source with `write_text`, which becomes CRLF on Windows, and the observation and sha256 fingerprint (`checkout_documents`) are computed from raw bytes.
- Minimal fix: write the fixture with `write_bytes(raw.encode("utf-8"))`. Product unchanged; reading CRLF documents faithfully is correct behavior.
- Blast radius: test only; Linux/macOS bytes identical.
- Rollback: restore `write_text`.

### Fix 4 (test-side): static gate hook tests on CI

- File: `tests/test_static_gate.py::_hook_repo` (~:206-225). Defects: (a) `check_static.py` runs `sys.executable -m mypy`, and the CI test job has no mypy, so `No module named mypy`; (b) the `ruff`/`mypy` stubs are extensionless `#!/bin/sh` files, which Windows cannot execute (`[WinError 2]`); (c) `env` adds `"PATH"` next to the inherited `"Path"` key on Windows, producing a duplicate environment entry.
- Minimal fix: stubs are `sh` scripts on POSIX and `.cmd` files on Windows; add a `mypy/` stub package in the hook repo root so `python -m mypy` (cwd is on `sys.path`) resolves to an exit-0 stub; build the env with one case-insensitive `PATH` key. The hook is unchanged. Only the AST gate and compileall run for real, which is what the error-commit test asserts.
- Blast radius: test only. `.githooks/pre-commit` is not edited.
- Rollback: restore the previous `_hook_repo`.

## truncate_json byte cap for max_bytes < 2 (user-approved 2026-12-14)

Scope: user approved, in the operator message of 2026-12-14, a separate contract for this defect ("sửa truncate_json theo contract riêng"). Only the item below changes.

- File: `agent_system/core/truncator.py`. Defect: `truncate_json` returns `{}` (dict branch, final fallback, ~line 150) or `[]` (list branch, ~line 127) for `max_bytes` 0-1. Both serialize to 2 bytes, so the cap is violated. `truncate_payload` already returns `""` for these budgets.
- Failing proof: new tests in `tests/test_gate2_remediation_killers.py` (`test_truncate_json_honors_byte_cap_below_two`, 16 cases: 8 dict/list/nested/empty inputs x budgets 0 and 1). The rendered output (str as-is, otherwise JSON) must be at most `max_bytes` bytes. 16 failed at HEAD. `test_truncate_payload_honors_byte_cap_below_two` (16 cases) passes at HEAD and pins the existing behavior.
- Minimal fix: the two cap-violating fallbacks return `""` when `max_bytes < 2` (list: `[] if max_bytes >= 2 else ""`; dict: `""`, reachable only when `max_bytes < 2` because `{}` is returned earlier otherwise). Output chosen: `""`, the same sentinel `truncate_payload` returns for tiny budgets, so no new value type.
- Blast radius: for `max_bytes >= 2` the code path is unchanged. Proof: 180,000 comparisons against a HEAD copy (60,000 random dict/list/nested inputs x budgets 2-400, for `truncate_json` and `truncate_payload`, plus 60,000 `truncate_text` pairs) with 0 differences. For budgets 0 and 1, `truncate_payload` output is byte-identical to HEAD (40,000 comparisons, 0 differences). Only the direct return value of `truncate_json` changes at budgets 0-1.
- Callers checked (grep `truncate_json|truncate_payload` in `agent_system/`): `truncate_json` is called only by `truncate_payload` and by its own recursion (`core/truncator.py`, budget always > 64, so unaffected). `truncate_payload` is called from `mcp/tools.py:395,399` (`_shape_output`, budgets 16384/49152) and `memory/scratchpad.py:82` (budget of the scratchpad). None passes a budget below 2 in production code. `truncate_payload` wraps the returned `""` as before, so no caller sees a change. No caller calls `json.loads` on `truncate_json` output directly.
- Tradeoff: at budgets 0-1 no JSON value fits (`0` is the only 1-byte JSON value, and nothing fits 0 bytes), so `truncate_json` cannot return valid JSON there. `""` keeps the cap and matches `truncate_payload`. Its JSON rendering is `'""'` (2 bytes), so a caller that calls `json.dumps` on the raw `truncate_json` result would still exceed the cap. No in-repo caller does this.
- Rollback: revert the two `return` lines in `core/truncator.py` to `return []` / `return {}`, and remove the new tests. `git revert` of the fix commit is the clean path. No data or schema involved.
