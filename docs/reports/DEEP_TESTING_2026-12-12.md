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

## 9. Round 4

Scope: mutation killers and production fixes for the three modules that were still below the 75% per-module target after round 3. Aggregate mutation score is **stale**: not recomputed for round 4.

### Per-module status against the 75% target

Numbers are killed/total with timeouts excluded (`killed / (killed + survived)`).

| Module | Before (campaign) | Round 4 | Target | Status | Triage |
|---|---|---|---|---|---|
| reflection.reflector | 331/512 (64.6%) | 498/512 (97.3%), 0 timeouts | 75 | pass (was below) | `docs/reports/reflector_triage_r4.md` |
| sdk.ingestion | 340/542 (62.7%), 4 timeouts | 497/542 (91.7%), 4 timeouts | 75 | pass (was below) | `docs/reports/ingestion_triage_r4.md` |
| reflection.llm_patcher | 191/294 (65.2%), 1 timeout | 285/294 (96.9%), 1 timeout; 285/293 (97.3%) excluding equivalent alias `__call____mutmut_69` | 75 | pass (was below) | `docs/reports/llm_patcher_triage_r4.md` |

- Ingestion timeouts are real livelocks in the publish loop (`_ingest_documentation_to_memory__mutmut_56`, `_57`, `_98`, `_104`). See S8.
- llm_patcher timeout `_assign_targets__mutmut_8` is a real infinite loop.
- Raw data: `round4` blocks in `docs/reports/mutation_2026-12-11.json`; narrative: `docs/reports/MUTATION_2026-12-11.md` ("Round 4").

### Production fix series (reflection.llm_patcher)

Killers alone were not enough: the mutation work exposed untrusted-output crash paths in `agent_system/reflection/llm_patcher.py`.

- `889f0fd`: parser `MemoryError` and `RecursionError` on large candidates are treated as unparseable.
- `cff4748`: whole-`_facts` guard; fail-closed root check for unanalysable source; `RecursionError` and `UnicodeDecodeError` on claude stdout decode; UTF-8 stdin.
- `47758ed`: undecodable claude stdout is treated as non-JSON.

Evaluator sign-off: **PASS-WITH-NOTES**. Notes:

- The broad `try` in `_facts` also hides our own `ValueError` and `MemoryError`.
- Stdin is assumed UTF-8 for the claude CLI. This is not verified against the real binary, and the tests never run it.
- The `889f0fd` commit message says a reflect run crashed. That is wrong: `reflector.py` `_apply_fixes` catches `Exception`, so the reflect run did not crash. Direct `ClaudePatcher` callers did get the exception. The correction is in the follow-up commit body; history was not rewritten.

### Suite

- Full run `python -m pytest -q -p no:cacheprovider` on the round-4 HEAD (after the three cherry-picks and the docs commits): **1249 passed, 1 skipped, 0 failed**, 136 s.
- No `STARTUP_HANG` failures this run, so no rerun was needed.
- Load average before 0.25, after 5.79 (1-minute value; it includes the run itself).

### Owner decisions pending

Resolved since: see section 10 for the commits and evaluator verdicts on S2–S10.

- **S2, S3, S4 (existing):** see the entries above.
- **S6 (low severity, confirmed bug):** rules dedup runs before the `- ` prefix cleanup at `agent_system/sdk/ingestion.py:230-234`. `"- Use tabs"` and `"Use tabs"` both render and use two of the 8 rule slots. Pinned as current behaviour by `test_rules_dedup_runs_before_prefix_cleanup_current_behaviour`.
- **S7:** a publish-time `OSError` breaks the loop silently at `agent_system/sdk/ingestion.py:287-288` and `305-306`. The previous index stays and nothing is counted. Pinned by `test_document_unreadable_at_publish_time_keeps_previous_index_current_behaviour`.
- **S8:** the publish loop at `agent_system/sdk/ingestion.py:284-316` has no retry bound. It livelocks if a file keeps changing. Low severity; needs a concurrent writer. Causes the four ingestion timeouts.
- **S9 (latent, low):** the reflector join at `agent_system/reflection/reflector.py:282` is non-injective for codes that contain `"|"`.
- **S10 (latent):** the deep-fuzz parent drains child pipes only after READY, so a 64 KB buffer can stall the child. This is the latent `STARTUP_HANG` hazard in `tests/test_deep_fuzz.py`.

## 10. Owner decisions resolved (S2–S10)

Each item below was approved by the owner and cherry-picked from its fix branch onto `test/deep-validation`. No behaviour changes beyond those listed.

- **S2 (JSON-RPC `id: null`):** a request with `"id": null` now gets a reply. A `notifications/initialized` message with `id` null now gets -32601, which is spec-correct. Commits: `5ddb081`→`4b5b571`. Evaluator: **PASS-WITH-NOTES**.
- **S3 (non-scalar and non-finite ids):** bool, object and array ids return -32600 with id null. Non-finite ids (NaN, Infinity) also return -32600. Commits: `b0107eb`→`78043f2`, `739ca7b`→`abbc853`, test alignment `0367e94`→`7b6fdfb`. Evaluator: **PASS**.
- **S4 (plugin SystemExit):** SystemExit raised by a plugin is contained at dispatch, import, on_load and on_unload. KeyboardInterrupt and GeneratorExit are still not caught. Before the fix this was reproduced as an MCP stdio server exit (code 3). Commits: `55f09ac`→`700af3a`, `ced845c`→`2272966`, `dfd1e7e`→`3889236`. Evaluator: **PASS-WITH-NOTES**.
- **S6 (rules dedup order):** rules are normalised (the `- ` prefix is cleaned) before dedup. This is defensive, because the scanner already dedups. Commit: `3ea9a67`→`822f7c7`. Evaluator: **PASS-WITH-NOTES**.
- **S7 (unreadable documents):** `IngestionResult.documents_failed` is surfaced through a CLI WARNING line, the CLI JSON and the MCP payload. `success` and exit code 0 are unchanged, so scripts that gate only on the exit code will not notice. An optional strict mode is not implemented. Commits: `bffc6f8`→`719c9d4`, `3026a75`→`c49f70a`. Evaluator: **PASS-WITH-NOTES**.
- **S8 (publish retries):** `MAX_PUBLISH_ATTEMPTS = 3`. Exhaustion counts as failed. Commits: `c9845b9`→`fb1272a`, `678a7aa`→`59e872d`. Evaluator: **PASS-WITH-NOTES**.
- **S9 (oscillation signature):** the diagnostic signature is now `json.dumps(sorted(...))`, which is injective. Commit: `096e211`→`3be433f`. Evaluator: **PASS**.
- S10 (deep-fuzz pipes): PASS-WITH-NOTES. Two green full-suite runs on `01da129` (1265 passed, 1 skipped each). `tests/test_deep_fuzz.py` green twice on `c507d2d` (12 passed each). Per-target wall cap 1500 s covers corpus replay and generated cases; each call site is guarded by a fake-clock test that fails on removal. Per-case deadlines and STARTUP_CAP still bound a single stuck case. Caps are sized from loaded probes, not measured bounds.
  - **Commits:** `7d3bba5`→`bee1770`, `3edd315`→`04720d4`, `a1258cc` (diagnostics), `43e079d` (start-up excluded from budgets), `b0a2ab5` (flood cap 20 s), `b71111e` (per-target wall cap), `c507d2d` (cap at call sites and corpus replay).
  - **Red run on `1d25cc8`:** 4 failures, all in `test_deep_fuzz`. `seeded_fuzz[scanner]` and `[graph]` hit STARTUP_HANG at 60 s with empty stderr_tail. `seeded_fuzz[truncator]` hit INCOMPLETE. The stderr-flood test hit STARTUP_HANG at its 3 s cap. Root cause, measured under load: child start-up p50 about 5 s and max about 12 s (against about 0.7 s quiet). The batch budget counted start-up time, and the 3 s flood cap was below loaded p50.
  - **Not reproduced:** the silent 60 s STARTUP_HANG with empty stderr_tail did not recur in 6 quiet and 2 loaded full runs, nor in a 400-spawn probe. Its cause is unknown. A faulthandler dump is now armed at STARTUP_CAP - 5 s (`a1258cc`), so a recurrence captures the child's stack in stderr_tail.

## 11. Final whole-repo mutation score (6bdc88b)

- Whole repo: 8060 killed of 12477 non-timeout mutants (12491 total, 14 timeouts, 371 no tests, 1 suspicious, 4045 survived). **Score 64.6%**.
- The 17 campaign targets, all re-measured in this run: 4666 of 5320 non-timeout mutants killed, **87.9%**. core.truncator is still below its 90 target (77.4, raw ceiling).
- No module dropped more than 2 points against its latest verified number. Per-module table, timeout ids, survivors in the five touched modules and the run details: [MUTATION_2026-12-11.md, Final section](file:///mnt/second_drive/Agent_system/.claude/worktrees/agent-a344d0c51cdaba2b1/docs/reports/MUTATION_2026-12-11.md). Raw data: `final_6bdc88b` in `mutation_2026-12-11.json`.

## 12. Round 5 — coverage gaps

Branch fix/r5-boundaries. Per-module before/after and the mutation numbers are in [MUTATION_2026-12-11.md, Round 5](file:///mnt/second_drive/Agent_system/.claude/worktrees/r5-fix/docs/reports/MUTATION_2026-12-11.md) and the `round5` block of `mutation_2026-12-11.json`.

- Coverage gaps closed (killer suites `test_*_killers_r5.py`): cli.commands.memory 0% to 98.0% (150/153), cli.commands.session 98.3% (57/58), mcp.handlers reflection 98.5%, project 100% (coverage run), reasoning 95.7%, context 91.9%, adapters.config_rules 97.4%, adapters.python_ast 94.9%, sdk.installer 98.4% (624/634, mutmut, HEAD b3d7290), sdk.wizard 94.7% (mutmut, HEAD 7ac36a9), mcp.handlers project 100% (mutmut 55/55, HEAD 8e5a018).
- Equivalent survivors: cli memory and session `ensure_ascii` None vs False (4 each); 22 in mcp handlers; installer and wizard `encoding="UTF-8"` spellings, ASCII-only manifest writes, falsy `ensure_ascii=None`.
- Class B (locale-default encoding) is killable in-process under `LC_CTYPE=C`: `tests/test_sdk_encoding_c_locale_r5.py`, 8 tests, same fixture as the ingestion r4 killers. No subprocess.
- Gaps closed after the first pass: the installer broken-config path is pinned for all 5 JSON targets (8e5a018; `_run_config_write` 8/8 killed); the `mcp.handlers.project` root-containment error text is pinned (8e5a018).
- Real gaps still open: installer 10 survivors (not triaged this round); cli.commands.project 108/244 (44.3%), 131 survivors, not a round-5 target.

### Fixes in this round (owner-approved)
- `9f3f5dc` agent_init_auto refuses a root outside the server root. It had written `agent_plugin.json` and `.agent/*` outside it.
- `63865f2` installer refuses to overwrite an unparseable MCP client config; the other targets still install.
- `7ac36a9` cmd_install prints "Installation finished with errors: N target(s) failed." when a target fails. Success output is unchanged.
- `b3d7290` follow-up to `63865f2`: a UTF-8 BOM before a valid JSON object now merges (the file is rewritten as plain UTF-8, BOM dropped); an unreadable config (OSError) fails only its own target. The same commit carries a behaviour-identical `str()` in `reflection/adapters/python_ast.py` that clears a pre-existing mypy str-bytes error blocking the static gate.
- Note: `b3d7290`'s subject is misleading; it holds the installer BOM/OSError follow-up above, not only the mypy fix. Its `str()` edit in `python_ast.py` was reverted in a follow-up commit (`git checkout 8e5a018 -- agent_system/reflection/adapters/python_ast.py`); the static gate passes with venv tools.

### Owner decisions pending
- `agent_scan` and `agent_context_prepare` read any root.
- `_HERMES_BLOCK.sub(count=1)` leaves duplicate blocks.
- `PythonAstCritic([])` falls back to defaults.
- `visit_FunctionDef` column is cosmetic.
- 14 existing test files write to the real `~/.agent_system`, because `sqlite_store.py:22` falls back to `Path.home()` when `AGENT_SYSTEM_DB_DIR` is unset. Recommended: an autouse conftest isolation fixture (not done; needs owner OK).

### Evaluator notes (weak tests)
- Embedder stub at `tests/test_mcp_handlers_killers_r5.py:1189-1190`; constructor-kwarg recording at `:1131`, `:1147`; odd-behaviour pins at `:371`, `:380`, `:724`; inequality-only assertion at `tests/test_cli_session_killers_r5.py:155`.
- Evaluator verdicts: cli PASS; mcp PASS-WITH-NOTES; sdk PASS-WITH-NOTES. Suites green on each branch.

### Evaluator verdicts (round 5 commits)
- `9f3f5dc` PASS. `63865f2` PASS-WITH-NOTES; its notes (BOM refused, unreadable config) are fixed in `b3d7290`. `7ac36a9` PASS.

### Open notes (not fixed)
- `agent_init_auto`: a relative root resolves against the process cwd. This is an over-refusal, not a bypass; not pinned by a test.
- `scan` uses the raw root after the containment check: a small TOCTOU window.
- 8 locale tests skip under `PYTHONUTF8=1`.
- Installer writes are non-atomic (pre-existing): a crash mid-write can truncate a client config.
- Hermes and rules-file writes are not wrapped by `_run_config_write`: an OSError there still propagates out of `install_agent_environment`.

## 13. Round 6

Integration branch test/deep-validation (round 6 branches cherry-picked in order: test/r6-db-isolation, fix/r6-root-containment, fix/r6-installer-writes, test/deep-mut-r6-misc, test/deep-mut-r6-cli; one integration commit for the CLI exit-code contract). Per-module numbers are in [MUTATION_2026-12-11.md, Round 6](file:///mnt/second_drive/Agent_system/.claude/worktrees/agent-a344d0c51cdaba2b1/docs/reports/MUTATION_2026-12-11.md) and the `round6` block of `mutation_2026-12-11.json`.

### Owner-approved production fixes
- Root containment: `HandlerBase._resolve_root` is used by `agent_scan`, `agent_init_auto` and `agent_context_prepare`. A relative root resolves against the server root, a root outside the server root is refused, and the resolved path is the one used. Tool descriptions in `mcp/tools.py` now state the contract.
- Installer per-target failures: Hermes and rules writes now fail only their own target. The exit code is 1 and the summary ends with "Installation finished with errors: N target(s) failed." when any target (rules included) fails.
- Installer atomic writes: temp file, fsync, `os.replace`. The file mode is kept, a symlink target is replaced and the link is kept. Non-UTF-8 files fail only their target.
- Reflector: `patched` is now the net effect on every return path (f84d341, 707f42c).

### Test infrastructure
- `tests/conftest.py` adds session and per-function autouse isolation of `HOME` and `AGENT_SYSTEM_DB_DIR`. The full suite run with `HOME` set to a sandbox no longer creates `.agent_system` in it. This closes the round 5 open item on the real `~/.agent_system`.
- `tests/test_cli_commands_killers_r6.py::test_install_rules_failure_alone_fails_exit_code` now asserts the integrated contract (rc 1, exact final line).

### Scores (before → after, measured)
| Module | Before | After |
|---|---|---|
| cli.commands common | 30.0 | 86.7 |
| cli.commands project | 44.3 | 95.1 |
| cli.commands reasoning | 28.4 | 90.5 |
| cli.commands reflection | 25.7 | 93.7 |
| cli.commands system | 40.4 | 93.3 |
| cli.main | 41.0 | 98.8 |
| doctor | 44.0 | 89.4 |
| memory.scratchpad | 44.3 | 92.0 |
| memory.embedder | 44.9 | 100 |
| mcp.handlers.base | 87.0 | 100 (33/33 with the helper) |
| mcp.handlers.memory | 73.9 | 98.7 |
| mcp.handlers.project | — | 100 (45/45) |
| mcp.handlers.context | — | 92.5 (124/134) |
| sdk.installer | — | 99.1 (673/679) |
| reflection.reflector | 97.3 (r4) | 97.1 (496/511) |

The reflector score dropped slightly from round 4 because the fix made 2 loop-flag mutants equivalent. This is accepted; no vanity metric was chased.

### Evaluator verdicts
- All branches PASS or PASS-WITH-NOTES.
- 26 root bypass inputs are refused.
- Installer atomicity held under ENOSPC, EIO, EXDEV and ELOOP.
- Triage correction: scratchpad `_5` was wrongly classed as equivalent; it is now killed.
- CLI score mismatch corrected in the triage records.

### Open (owner decision)
- The installer does not preserve file owner, ACLs or hard links. There is no parent-directory fsync. SIGKILL may leave a hidden `.tmp`. Concurrency is last-writer-wins.
- `agent_init_auto` creates a nonexistent directory inside the root.
- The reflector recipe gate can record a no-op recipe, but only with a nondeterministic critic.
- `embedder.unpack` raises `struct.error` on a bad blob length, and the cosine ragged-input behaviour is pinned as current.
- `sdk.installer` `ensure_ascii=None` survivor: non-ASCII config bytes are not pinned.
- 18 + 5 killable-but-unpinned survivors are listed in the triage documents.
- Locale-encoding survivors in `cli.system` remain.
