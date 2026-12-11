# Deep testing baseline evidence

Captured 2026-12-11 UTC with read-only RAG retrieval and isolated test stores. This is a planning baseline, not a Gate 1 or Gate 2 verdict. Commands used the project `.venv`, because plain `python` resolves Python 3.14.4 with pytest 9.0.2 and no mutmut, while `.venv/bin/python` is Python 3.14.10, pytest 9.2.0 and mutmut 3.10.0.

## Intake and provenance

- Repo-local read-only query: `sqlite3.connect("file:.agent/agent_system.db?mode=ro", uri=True)` and `SELECT item_id, category, substr(content,1,900) FROM memories ORDER BY item_id`. Seven records were returned, all related to prior static-analysis work. No memory write was made.
- Existing `tasks/plan.md` and `tasks/todo.md` have no unchecked task entries and document completed static-analysis work. They remain untouched. `tasks/deep-testing/` is the dedicated plan target.
- Initial `git status --short`: `M MUTATION_REPORT.md`, `M tests/test_scanner_mutation_killers.py`. During intake, concurrent external edits added `M pyproject.toml` and `A tests/test_mcts_mutation_killers.py`; other actor also staged some files. Planner did not edit these files or stage anything. Status is volatile until coordination freezes a Generator snapshot.
- Frozen content hashes at 08:19 UTC: `pyproject.toml` `17a09ce60b12e532564c4db5fa3ca6ffcfa279884c835acf281657c24eba7083`; `MUTATION_REPORT.md` `8143f3d53913ab23204539c2090339328ba10f6215de8b3ee6c5cc8ee07183bb`; `tests/test_scanner_mutation_killers.py` `9b227bf2d1d688dab36e1de50465dfff0e835629ea1b6f67983156ea951cc74d`; `tests/test_mcts_mutation_killers.py` `1681e7702370fd8400672af77c5b84b09841c1620786a24f1280a199430e0c5c`.

## Measured commands

| Command and isolation | Outcome | Limitation |
|---|---|---|
| `.venv/bin/python -m pytest --collect-only -q` | Exit 0; 662 tests collected in 13.08 s | Collected before the concurrent new MCTS test appeared; count is a snapshot. Collection alone proves no behavior. |
| `AGENT_SYSTEM_DB_DIR=<fresh tmp>/db HYPOTHESIS_STORAGE_DIRECTORY=<fresh tmp>/hypothesis AGENT_SYSTEM_NO_EMBED=1 timeout 420s .venv/bin/python -m pytest -q -p no:cacheprovider -k 'not test_fuzz_mcp_handle_message_no_crash'` | Exit 0; **660 passed, 1 skipped, 1 deselected in 33.08 s** | Source-writing MCP fuzz test deliberately excluded. Optional embedding and external FLOW/LLM unverified. Skip reason must be captured from pytest `-rs` at the next checkpoint. Test suite may drift under concurrent edits. |
| Copy `agent_system/`, `tests/`, `pyproject.toml` into fresh `/tmp`; isolated temp store; `timeout 90s .venv/bin/python -m pytest -q -p no:cacheprovider <copy>/tests/test_fuzz_and_e2e.py::test_fuzz_mcp_handle_message_no_crash` | Exit 0; **1 passed in 0.38 s** | The test writes `<copy>/tests/fuzz_corpus/mcp_seed.txt`; it did not write the source checkout. This proves one seeded fuzz run, not hard per-case hang enforcement or corpus replay. |
| `.venv/bin/python scripts/check_static.py` | Nonzero; Ruff F401 in new `tests/test_mcts_mutation_killers.py:12`: unused `pytest` import. | The file appeared concurrently and is outside this Planner's edit allowlist. Static baseline is red; do not treat as deep-testing regression or fix it without coordination. |

The historical, currently dirty `MUTATION_REPORT.md` reports 10-module raw killed/survived totals 2,928/1,039 (73.8%) with 16 SIGXCPU outcomes excluded, and states its Gate 2 failed below a former 75% target. It also says “remaining 1501 survivors”, inconsistent with its table total of 1,039; this discrepancy requires a fresh source/mutant ledger, not arithmetic correction by assumption. The report documents that wildcard `mutmut run` arguments did not scope by module and that subprocess tests can load the real source instead of mutated copies. No mutation run was performed in this planning phase.

## Known methodological gaps to resolve

`tests/test_property_invariants.py` uses `deadline=None` and its A* reference calls production `StateMachineTransitionModel` transitions, making that oracle partially shared. `tests/test_round19_fuzz.py` uses simple seeded random cases and its A* fuzz branch accepts any result; its robustness assertions need independent expected behavior. `tests/test_integration_boundaries.py` simulates a lock exception for retry and its pipe test skips Windows; actual cross-connection contention and a supported Windows subprocess path remain gaps. `tests/test_fuzz_and_e2e.py` detects a “hang” only after the call returns and writes a corpus seed into the test source directory. These files are existing surfaces, not evidence that their listed properties are proven.

Gate 1 review must reconcile the concurrent static failure and baseline drift before accepting a Generator test diff. All command outcomes above are local Linux results; macOS and Windows CI runs are not yet measured.
