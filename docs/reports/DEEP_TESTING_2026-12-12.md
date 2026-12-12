# Deep testing report, 2026-12-12 (branch test/deep-validation)

## 1. Summary

- **Verdict: PASS-WITH-NOTES** (Evaluator gate 2 at 144abc3). S5 fix (`dedc8dd`) is signed off by the Evaluator.
- **Layers:** unit killer suites per module, property tests (Hypothesis), fuzz (seeded random inputs, deep fuzz in a separate file), integration (pipes, SQLite threads), E2E (excluded from mutation runs), and mutation testing (mutmut 3.10.0).
- **Suite:** 855 tests collected. Before the S5 fix the run was 853 passed, 1 skipped, 1 xfailed. With the S5 xfail now a passing regression test, the result on dedc8dd is 854 passed, 1 skipped. The full run on the S5 commit (dedc8dd) finished at 854 passed, 1 skipped, rc=0. The 688 baseline is the coordinator's figure and is not re-verified here.
- **Property files:** six test files import Hypothesis (`test_llm_patcher_import_property.py`, `test_mcp_jsonrpc_envelope.py`, `test_paths_containment.py`, `test_property_invariants.py`, `test_retrieval_properties.py`, `test_truncator_json_property.py`). Branch-level additions also include `test_rrf_fusion_order.py` and `test_deep_fuzz.py`.
- **Fuzz targets:** `test_fuzz_mcp_handle_message_no_crash`, `test_fuzz_mcp_json_*`, `test_fuzz_truncator_*` (json, payload, text, budget), `test_fuzz_astar_random_actions_*`, `test_fuzz_thought_graph_*`, `test_seeded_fuzz`.
- **Mutation:** 75.8% (3998 killed of 5273 non-timeout mutants) across 17 measured targets. Target 75% **met**. Seven modules are still below their per-module target (section 4).

## 2. Test Matrix

Scores are the Evaluator campaign at e26e647 (killed / total, timeouts excluded). "n/a" means no dedicated file at that layer.

| Surface | Unit | Integration | E2E | Property | Fuzz | Mutation | Status |
|---|---|---|---|---|---|---|---|
| core.paths | path containment | n/a | n/a | `test_paths_containment.py` | n/a | 5/5 (100%) | pass |
| core.truncator | `test_truncator_killers.py` | n/a | n/a | `test_truncator_json_property.py` | `test_fuzz_truncator_*` | 190/274 (69.3%, target 90) | **below target** |
| mcp.server envelope | `test_mcp_server_killers.py`, `test_mcp_handler_types.py` | `test_mcp_open_pipe.py` | `test_mcp_e2e.py` (excluded from mutmut) | `test_mcp_jsonrpc_envelope.py` | `test_fuzz_mcp_handle_message_no_crash`, `test_fuzz_mcp_json_*` | 189/220 (88.3%, target 80) | pass |
| retrieval / RRF / BM25 | `test_rrf_fusion_order.py` | n/a | n/a | `test_retrieval_properties.py` | n/a | BM25 128/139 (92.1%); semantic 648/862 (75.2%); skills 308/487 (63.2%, target 75) | semantic and BM25 pass; skills **below target** |
| plugin pipe | n/a | `test_plugin_dispatch_pipe.py` | n/a | n/a | n/a | sdk.registry 214/239 (89.5%); sdk.scanner 598/614 (97.4%) | pass |
| llm_patcher `_accept` | `test_llm_patcher.py`, `test_llm_patcher_accept_killers.py` | n/a | n/a | `test_llm_patcher_import_property.py` | n/a | 191/294 (65.2%, target 75) | **below target** |
| session accounting | `test_session_killers.py` | `test_session_token_concurrency.py` (threads on real SQLite) | n/a | n/a | n/a | core.session 294/359 (81.9%) | pass |
| sqlite_store | `test_sqlite_store_killers.py`, `test_storage.py` | retry from a raised transient lock in `test_integration_boundaries.py:171` (simulated, see section 5) | n/a | n/a | n/a | 89/127 (70.1%, target 85) | **below target** |
| semantic memory | `test_memory*.py` | `test_integration_boundaries.py` | n/a | n/a | n/a | 648/862 (75.2%) | pass |
| astar / mcts | `test_mcts_mutation_killers.py` | n/a | n/a | n/a | `test_fuzz_astar_random_actions_*` | astar 85/139 (61.2%, target 80); mcts 212/278 (77.1%, 3 timeouts) | astar **below target**; mcts pass |
| reflector | existing suite | n/a | n/a | n/a | n/a | 331/512 (64.6%) | **below target** |
| ingestion | existing suite | n/a | n/a | n/a | n/a | 340/546 (62.7%, 4 timeouts) | **below target** |
| critic | existing suite | n/a | n/a | n/a | n/a | 169/184 (91.8%) | pass |

## 3. Invariants and Fuzz Targets

Rationale for each group:

- **MCP envelope:** every `handle_message` input returns either `None` (notification or blank) or a JSON-RPC 2.0 dict with `jsonrpc == "2.0"` and either `result` or `error`. The fuzz test catches any escape as a crash. The envelope property test pins the shape for id-less objects.
- **Truncator:** output is always a `str`. JSON payloads stay valid JSON within the byte budget. Omission markers are exact (`_truncated` and `_omitted` keys). Budgets below 2 bytes are outside the contract.
- **RRF fusion:** ordering is pinned at both call sites (semantic and skills). Rank-13 fixtures are needed because the `RRF_K` shift only changes order when ranks are above 5.
- **Session accounting:** concurrent token updates from two threads on a real SQLite file lose no updates.
- **SQLite migration (S5, fixed in `dedc8dd`, signed off by the Evaluator):** indexes on migrated columns are created after the guarded `ALTER TABLE`. Before the fix, opening a legacy `semantic_memories` table failed with `no such column: source_task_id`.
- **S1 (documented behaviour):** `truncate_payload` returns `""` for dict, list or JSON-string payloads when `max_bytes <= 1`, because no valid JSON of those types fits. Callers use budgets of at least 3072 bytes. Pinned by `test_pinned_s1_tiny_budget_returns_empty_string` (`tests/test_truncator_json_property.py`).
- **S2 (owner decision pending):** a JSON-RPC request with `"id": null` gets no reply and is treated as a notification. The spec is ambiguous here. Pinned by `test_pinned_s2_null_id_is_treated_as_notification` (`tests/test_mcp_jsonrpc_envelope.py`).
- **S3 (owner decision pending):** an object-valued `id` is echoed back, although JSON-RPC 2.0 allows only string, number or null. Pinned by `test_pinned_s3_object_id_is_echoed` (`tests/test_mcp_jsonrpc_envelope.py`).
- **S4 (owner decision pending):** a plugin hook that raises `SystemExit` (a `BaseException`) escapes `_dispatch_pipe`, which catches only `Exception`. Pinned by `test_pinned_s4_system_exit_propagates_from_plugin` (`tests/test_plugin_dispatch_pipe.py`).
- **S5 (fixed in `dedc8dd`, signed off by the Evaluator; the diff is exactly the index move, and reverting it makes the regression test fail; suite 854 passed, 1 skipped, 0 xfailed):** a legacy `semantic_memories` table without `source_task_id` crashed `_init_db`, because the indexes were created before the guarded `ALTER`. The indexes now come after migration. Regression test: `tests/test_sqlite_store_killers.py::test_legacy_semantic_table_migrates_with_exact_columns`.

## 4. Mutation Report

Evaluator campaign at e26e647. Full per-module data is in `docs/reports/mutation_2026-12-11.json` (top-level `modules`) and the matching table in `docs/reports/MUTATION_2026-12-11.md`. The original 2026-12-11 campaign numbers are kept under `campaign_2026-12-11_original`.

- Total 5287, killed 3998, survived 1272, no-tests 3, timeouts 14.
- Score 3998 / 5273 = 75.8%. Target 75 met.
- Per-module targets **not met:** core.truncator (69.3 vs 90), reasoning.astar (61.2 vs 80), reflection.llm_patcher (65.2 vs 75), reflection.reflector (64.6 vs 75), sdk.ingestion (62.7 vs 75), skills.registry (63.2 vs 75), storage.sqlite_store (70.1 vs 85).

Triage decisions:

- Truncator `truncate_json_6` and `truncate_json_7` are not equivalent. They change the `_truncated` key asserted in `test_truncator_killers.py` (lines 52, 60). They are recorded as killed.
- Skills both-site RRF +1 is not equivalent. It flips the order when a branch rank is above 5, and `test_skill_fusion_order_rank_above_five_both_sites` kills it. The earlier "equivalent" label is withdrawn.
- Round-2 re-measure (five modules, our worktree, not the Evaluator campaign): mcp.server 76.4 to 89.6, sdk.registry 74.5 to 89.5, sqlite_store 55.1 to 71.7, memory.semantic 75.6 to 76.2, skills.registry 58.7 to 62.0. These are reported separately in the JSON `round2` blocks.

## 5. Gaps and Residual Risk

- **Seven modules below per-module targets** (section 4). The overall target is met; the per-module shortfall is real.
- **Retry test uses a raised error, not real contention.** The retry path is exercised by raising the error, not by a live competing writer. Real lock contention is not covered.
- **`_bounded_handle` daemon thread persists after a hang.** A hung case is reported as a failure, but its daemon thread keeps running for the rest of the process.
- **Fuzz construction hang classified STARTUP_HANG after 60 s.** Reported by the Evaluator. Not reproduced by me.
- **Stubbed internal search branches in RRF tests.** The branch methods are replaced, so the tests pin fusion, ordering and finalisation, not branch search quality.
- **Phase A unexplained failure marks and import stall not reproduced.** Reported by the Evaluator. Not reproduced by me.
- **S2, S3, S4 pending owner decisions.** No change made.
- **S5 signed off by the Evaluator** (`dedc8dd`). See section 3.

## 6. Flake and Runtime

- Suite runtime on this machine: 127 s and 128 s for the first two runs, 208 s for the third. The repo sits on an ntfs-3g mount, which likely explains the variance. The Evaluator reports three identical runs and a range of about 140 to 210 s.
- Mutation campaign: about 22 to 40 minutes wall (the original campaign took 22 min at 4.1 mutants/s). The Evaluator's e26e647 run is the authoritative one.
- Deep fuzz (`tests/test_deep_fuzz.py`): about 140 s. It is excluded from mutmut because it runs in a subprocess.
- Config for mutmut: `test_deep_fuzz.py` is ignored and `test_property_invariants.py::test_injected_truncator_defect_shrinks_in_disposable_copy` is deselected (commit `a291ebe`). Timeouts are reported separately and not counted as killed.

## 7. RAG Last

Recorded to the real semantic store, keys:

- `mutmut-config-deep-fuzz`: mutmut needs `--ignore` for `test_deep_fuzz` and a deselect for the disposable-copy test. Timeouts are reported separately. Run in an rsync copy without `.git`.
- `fuzz-child-ready-deadline`: start the deadline after the child reports READY, since a cold ntfs import can take about 60 s.
- `rrf-rank-above-five-fixture`: an RRF `RRF_K` shift only flips order when ranks are above 5. Use the rank-13 fixture.
- `sqlite-index-after-alter`: create indexes on migrated columns after the guarded ALTER migration.

Indexed: this report, under id `deep-testing-2026-12-12`.

## 8. Round 3 (branch test/deep-validation, generator round 3)

Per-module status against target. Numbers are killed/total, timeouts excluded. Aggregate mutation score is **stale**: it is not recomputed for round 3.

| Module | Round 3 | Target | Status | Detail |
|---|---|---|---|---|
| storage.sqlite_store | 109/127 (85.8%) | 85 | pass | 18 survivors, behavior-equivalent and text-only (`sqlite_master.sql` keeps DDL case); killable only by asserting DDL text, not done |
| reasoning.astar | 128/139 (92.1%) | 80 | pass | `docs/reports/astar_triage_r3.md`; 11 survivors all equivalent |
| core.truncator | 212/274 (77.4% raw; 100% with equivalents excluded) | 90 | raw below target, unreachable | `docs/reports/truncator_triage_r3.md`; raw ceiling 77.4 |
| skills.registry | 439/487 (90.1%) | 75 | pass | Evaluator measure; replaces the claimed 425 |
| reflection.reflector | not re-measured | 75 | below target (64.6, baseline) | not attempted |
| sdk.ingestion | not re-measured | 75 | below target (62.7, baseline) | not attempted |
| reflection.llm_patcher | not re-measured | 75 | below target (65.2, baseline) | not attempted |

Raw data: `docs/reports/mutation_2026-12-11.json` (`round3` blocks); narrative: `docs/reports/MUTATION_2026-12-11.md` ("Round 3").

### Suite

- Full suite at HEAD 0cbebdd (includes the astar tie-break pin): 989 passed, 1 skipped, 3 failed (805 s, load average up to 54).
- The 3 failures are STARTUP_HANG-class deep-fuzz cases (see below). Rerun alone under load ~16: `test_seeded_fuzz[mcp]`, `[scanner]`, `[graph]` all pass (3 passed, 165 s).
- Counting: 989 + 3 flaky = 992 collected non-skipped tests; 989 is the count with the flake excluded from pass.

### Flake: STARTUP_HANG in `tests/test_deep_fuzz.py`

- Failures vary by run. Run at 04f3df3: `test_corpus_replay[scanner]`, `test_seeded_fuzz[mcp]`, `test_seeded_fuzz[truncator]` (STARTUP_HANG). Run at 0cbebdd: `test_seeded_fuzz[mcp]` (INCOMPLETE), `[scanner]` and `[graph]` (HANG). All are child-process timeouts in the same harness.
- Load at failure: run at 04f3df3 about 14; run at 0cbebdd 1-minute load 38.3 and 5-minute load 54.3 (04:05, just after the 805 s run; other agents' pytest and mutmut jobs were active).
- Pass alone: at 0cbebdd the three failing cases were rerun alone at load ~16 and all passed (3 passed, 165 s). At 04f3df3 the earlier three also passed alone (101 s).
- Not reproduced on an idle machine. No clean full-suite run without the flake exists, so no "clean run" claim is made.
- Child startup measured at 0.37 to 0.74 s. The 60 s cap therefore means blocked, not slow.
- Latent hazard: stdout and stderr pipes are not drained before READY. A 64 KB buffer can fill and stall the child.
- Decision: no quarantine. Owner: test infra. Plan: add STARTUP_HANG diagnostics (capture child stderr and pid state on timeout), then repeat the deep-fuzz file 10 times under load.
