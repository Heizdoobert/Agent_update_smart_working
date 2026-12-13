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
