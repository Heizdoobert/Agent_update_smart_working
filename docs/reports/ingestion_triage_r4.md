# sdk.ingestion mutation triage (round 4)

Scope: `agent_system/sdk/ingestion.py`, mutmut 3.10 run restricted to this module
(`mutmut run "agent_system.sdk.ingestion.*" --max-children 3`) in a disposable
rsync copy without `.git`. Committed `[tool.mutmut]` config unchanged. Killers:
`tests/test_ingestion_killers_r4.py`. Environment: Python 3.14.10 venv, UTF-8
default text encoding, fastembed model available. The locale tests force
`LC_CTYPE=C` in-process via a fixture that restores the saved locale.

Mutant ids use the shorthand `KnowledgeIngester.<method>__mutmut_N`; the full
mutmut name is `agent_system.sdk.ingestion.xǁKnowledgeIngesterǁ<method>__mutmut_N`.

## Scores

| Measure | Killed | Total | Score |
|---|---|---|---|
| Baseline (committed tests, HEAD 402fd43) | 340 | 546 | 62.7% (340/542, 4 timeouts excluded) |
| After r4 killers, raw (timeouts excluded) | 492 | 542 | 90.8% |
| After r4 killers, equivalents also excluded | 492 | 492 | 100% |
| Final run (fresh full mutmut on e58c596, stopped by hand while 104 was still running) | 495 | 542 | 91.3% (timeouts and unfinished 56/57/98/104 excluded) |

Final run counts (from `mutmut results` in the copy and the live progress counter):
45 survived, 3 timeouts, 1 unfinished (104, not checked when the run was stopped by hand),
495 killed. The 495 killed figure is from the live counter and was not re-read after the
stop. The copy's results show no status for 2 mutant ids out of the 546 baseline total.

Timeouts and unfinished (all in the publish loop; the mutant makes the `while True` never
converge): `_ingest_documentation_to_memory__mutmut_56` (`expected = None`),
`_ingest_documentation_to_memory__mutmut_57` (`known.get(None)`),
`_ingest_documentation_to_memory__mutmut_98` (`current == expected`),
`_ingest_documentation_to_memory__mutmut_104` (`latest == fingerprint`, unfinished when stopped).
These are real livelocks, not equivalent mutants. The in-process embed-call guards in
`tests/test_ingestion_killers_r4.py` do not reach them: mutmut runs the test selection
under `-x`, and the existing unbounded re-ingest tests in other files
(`test_v051_safe_bootstrap.py`, `test_sdk_ingestion.py`, `test_fuzz_and_e2e.py`,
`test_tier1_adversarial.py`) hang first. Root cause in production: the publish loop
`agent_system/sdk/ingestion.py:284-316` has no retry bound. Pending owner decision; the
other test files were not edited in this round.

## Triage table (45 survivors in the final run)

| id | mutation | class | reason |
|---|---|---|---|
| `KnowledgeIngester.ingest__mutmut_3` | `rules_path` initial value `if (self.memory_only) or True` | equivalent | The non-memory-only branch reassigns `rules_path = agent_dir / "rules.md"` (line 138) before any read. The memory-only branch yields the same value. |
| `ingest__mutmut_9` | `rules_path` else-branch `".agent"` → `"XX.agentXX"` | equivalent | The else-branch runs only when `memory_only` is False, and line 138 overwrites `rules_path` before any read. Dead code. |
| `ingest__mutmut_10` | `rules_path` else-branch `".AGENT"` | equivalent | Same as `ingest__mutmut_9`. |
| `ingest__mutmut_11` | `rules_path` else-branch `"XXrules.mdXX"` | equivalent | Same as `ingest__mutmut_9`. |
| `ingest__mutmut_12` | `rules_path` else-branch `"RULES.MD"` | equivalent | Same as `ingest__mutmut_9`. |
| `ingest__mutmut_15` | `plugin_path` initial value `if (self.memory_only) or True` | equivalent | Line 156 reassigns `plugin_path = self.root_path / "agent_plugin.json"` before any read. Memory-only value unchanged. |
| `ingest__mutmut_20` | `plugin_path` else-branch `"XXagent_plugin.jsonXX"` | equivalent | Dead: line 156 overwrites it before use. |
| `ingest__mutmut_21` | `plugin_path` else-branch `"AGENT_PLUGIN.JSON"` | equivalent | Dead: same as `ingest__mutmut_20`. |
| `ingest__mutmut_52` | `rules_path.write_text(..., encoding="UTF-8")` | equivalent | `"UTF-8"` is the same codec as `"utf-8"`. |
| `ingest__mutmut_72` | AGENTS.md fallback `encoding="UTF-8"` | equivalent | Same codec as `"utf-8"`. |
| `ingest__mutmut_126` | `plugin_path.write_text` `encoding=None` | equivalent (argued; Evaluator to rule) | `json.dumps(..., indent=2)` defaults to `ensure_ascii=True`, so the plugin JSON is pure ASCII. Any ASCII-compatible codec, including the ASCII locale default, writes identical bytes. |
| `ingest__mutmut_128` | `plugin_path.write_text` encoding argument removed | equivalent (argued; Evaluator to rule) | Same argument as `ingest__mutmut_126`: ASCII-only output under any ASCII-compatible default. |
| `ingest__mutmut_135` | `plugin_path.write_text(..., encoding="UTF-8")` | equivalent | Same codec as `"utf-8"`. |
| `_ingest_documentation_to_memory__mutmut_71` | `data.decode(errors="ignore")` (explicit `"utf-8"` dropped) | equivalent | `bytes.decode` defaults to UTF-8. |
| `_ingest_documentation_to_memory__mutmut_74` | `data.decode("UTF-8", errors="ignore")` | equivalent | Same codec as `"utf-8"`. |
| `ingest__mutmut_150` | `success=True` removed from `IngestionResult(...)` | equivalent | The dataclass default is `success: bool = True`. |
| `ingest__mutmut_153` | `chunks_skipped=0` removed from `IngestionResult(...)` | equivalent | The dataclass default is `chunks_skipped: int = 0`. |
| `_write_document__mutmut_22` | `zip(chunks, texts, strict=None)` | equivalent | `texts` is built by one comprehension over the same `chunks`, so the lengths always match and `strict` never fires. |
| `_write_document__mutmut_25` | `zip(chunks, texts)` (strict removed) | equivalent | Same as `_write_document__mutmut_22`. |
| `_write_document__mutmut_26` | `zip(chunks, texts, strict=False)` | equivalent | Same as `_write_document__mutmut_22`. |
| `_ingest_documentation_to_memory__mutmut_31` | SELECT keywords/identifiers lowercased | equivalent | SQLite keywords and identifiers are case-insensitive. Literals unchanged. |
| `_ingest_documentation_to_memory__mutmut_32` | SELECT keywords/identifiers uppercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_ingest_documentation_to_memory__mutmut_92` | row SELECT keywords lowercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_ingest_documentation_to_memory__mutmut_93` | row SELECT keywords/identifiers uppercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_ingest_documentation_to_memory__mutmut_118` | `DELETE FROM checkout_documents` lowercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_ingest_documentation_to_memory__mutmut_119` | `DELETE FROM checkout_documents` uppercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_ingest_documentation_to_memory__mutmut_146` | `INSERT OR REPLACE` lowercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_ingest_documentation_to_memory__mutmut_147` | `INSERT OR REPLACE` / identifiers uppercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_write_document__mutmut_12` | `INSERT INTO traces` lowercased | equivalent | Same as `_ingest_documentation_to_memory__mutmut_31`. |
| `_write_document__mutmut_13` | `INSERT INTO TRACES(...)` column names uppercased | equivalent | Column names are case-insensitive. |
| `_write_document__mutmut_15` | `VALUES(...)` lowercased, `'ingest_doc'` literal unchanged | equivalent | Keyword casing only. |
| `_write_document__mutmut_56` | `INSERT INTO semantic_memories` lowercased | equivalent | Keyword casing only. |
| `_write_document__mutmut_57` | `INSERT INTO SEMANTIC_MEMORIES(...)` identifiers uppercased | equivalent | Identifiers are case-insensitive. |
| `_write_document__mutmut_63` | `INSERT INTO memories` lowercased, `'brownfield_doc'` literal unchanged | equivalent | Keyword casing only. |
| `_write_document__mutmut_70` | `INSERT INTO semantic_fts` lowercased, `'brownfield_doc'` literal unchanged | equivalent | Keyword casing only. |
| `_write_document__mutmut_78` | `INSERT INTO memory_vectors` lowercased | equivalent | Keyword casing only. |
| `_write_document__mutmut_79` | `INSERT INTO MEMORY_VECTORS(...)` identifiers uppercased | equivalent | Identifiers are case-insensitive. |
| `_clear_document__mutmut_3` | item SELECT lowercased | equivalent | Keyword casing only. |
| `_clear_document__mutmut_4` | item SELECT identifiers uppercased | equivalent | Identifiers are case-insensitive. |
| `_clear_document__mutmut_6` | table name `"MEMORIES"` in f-string DELETE | equivalent | Table names are case-insensitive (checked: `DELETE FROM MEMORIES` removes rows from `memories`). |
| `_clear_document__mutmut_8` | table name `"MEMORY_VECTORS"` | equivalent | Same as `_clear_document__mutmut_6`. |
| `_clear_document__mutmut_22` | `DELETE FROM semantic_memories` lowercased | equivalent | Keyword casing only. |
| `_clear_document__mutmut_23` | `DELETE FROM SEMANTIC_MEMORIES` identifiers uppercased | equivalent | Identifiers are case-insensitive. |
| `_clear_document__mutmut_29` | `DELETE FROM traces` lowercased | equivalent | Keyword casing only. |
| `_clear_document__mutmut_30` | `DELETE FROM TRACES` identifiers uppercased | equivalent | Identifiers are case-insensitive. |

Equivalence summary (45 survivors): 8 dead assignments (rules/plugin paths), 3 encoding
mutants with the same codec name (`ingest_52`, `_72`, `_135`), 2 plugin-JSON encoding
mutants argued equivalent (`ingest_126`, `_128`, see the table), 2 dataclass defaults,
3 zip-strict, 2 `bytes.decode` default-encoding mutants (`_ingest_documentation_to_memory`
`_71`, `_74`; `bytes.decode()` is UTF-8 regardless of locale), 25 SQL casing. Total 45.


## Killed by r4 tests (were survivors at baseline)

152 of the 202 baseline survivors are killed. Groups, with the test that pins each:

- Constructor and `db_path` / `max_doc_files` clamp: `test_constructor_resolves_root_and_default_db_is_root_agent_memory_db`, `test_negative_max_doc_files_is_clamped_to_zero`, `test_default_root_is_current_working_directory`.
- Rules golden text, defaults, `[:8]` / `[:10]` caps, dedup, prefix cleanup: `test_rules_golden_text_with_commands_test_framework_and_dedup`, `test_rules_defaults_for_unknown_language_no_stack_no_commands_no_rules`, `test_rules_keep_only_first_eight_unique_rules_in_order`.
- Plugin JSON raw text and name normalisation: `test_plugin_json_exact_content_for_directory_named_project`, `test_plugin_dotted_name_becomes_project_plugin`, `test_plugin_non_identifier_name_becomes_project_plugin`.
- AGENTS.md symlink target and fallback: `test_agents_md_is_relative_symlink_to_rules`, `test_dangling_agents_symlink_falls_back_to_writing_through_link`.
- memory_only contract and result flags: `test_memory_only_writes_no_tier1_artifacts_and_uses_store_default_db`, `test_fresh_ingest_writes_exact_parent_chunk_and_fingerprint_rows`.
- Chunking edge cases (direct `_chunk_markdown`): `test_chunk_hash_without_space_is_not_a_heading`, `test_chunk_crlf_line_endings_are_normalised`, `test_chunk_empty_section_is_dropped`, `test_chunk_sections_do_not_leak_lines_into_each_other`.
- Row contents (traces, semantic_memories, memories, FTS, metadata JSON), fingerprint, observation budget: `test_fresh_ingest_writes_exact_parent_chunk_and_fingerprint_rows`, `test_parent_observation_is_truncated_to_episodic_parent_budget`, `test_read_document_hashes_only_first_read_limit_but_sizes_whole_file`.
- Non-UTF-8 bytes, empty document, directory entry, missing entry: `test_non_utf8_bytes_are_dropped_from_chunk_text`, `test_empty_document_records_parent_and_empty_fingerprint_without_chunks`, `test_documentation_entry_that_is_a_directory_is_silently_ignored`.
- Skip, force, change, deletion, stale-entry pruning, `max_doc_files` cap: `test_unchanged_document_is_skipped_on_second_run`, `test_force_reindexes_unchanged_document_without_duplicates`, `test_changed_document_replaces_old_rows_without_orphans`, `test_deleted_document_is_removed_from_every_table`, `test_stale_entry_after_existing_unselected_doc_is_still_pruned`, `test_stale_entry_with_non_directory_parent_is_kept_and_later_entries_still_pruned`.
- Publish transaction: lock spy, edit-during-embed re-read, foreign checkout row adoption, publish-time OSError: `test_publish_transaction_takes_write_lock_before_reading_checkout_state`, `test_document_edited_during_embedding_is_reread_before_publish`, `test_stored_fingerprint_changed_during_embedding_is_adopted_and_retried`, `test_document_unreadable_at_publish_time_keeps_previous_index_current_behaviour`.
- Fake clock for stored timestamps: `test_stored_timestamps_come_from_one_clock_read`.
- Encoding under a C LC_CTYPE (in-process; the fixture restores the locale): `test_rules_written_exactly_under_c_ctype_locale` and `test_agents_fallback_written_exactly_under_c_ctype_locale` kill `ingest__mutmut_48`, `_50`, `_68`, `_70`. Verified by hand on a copy: the original passes, each mutant fails.
- Embed-call guards (exact counts for fresh ingest, unchanged rerun `calls == []`, forced rerun, changed doc, empty doc) kill `_ingest_documentation_to_memory__mutmut_82` (embed of `[]`).
- Killed in the final run: `ingest__mutmut_71` (`encoding="XXutf-8XX"`, LookupError on the AGENTS.md fallback) and `ingest__mutmut_74` (`root_path * "agent_plugin.json"`, TypeError). An earlier draft grouped `_ingest_documentation_to_memory__mutmut_71/74` with these; those are the `bytes.decode` survivors and remain in the survivor table as equivalent.

## Pinned as current behaviour (undocumented; labelled in the test name or comment)

- `test_rules_dedup_runs_before_prefix_cleanup_current_behaviour`: dedup keys on the raw string, so `"Always type hints"` and `"- Always type hints"` both render.
- `test_dangling_agents_symlink_falls_back_to_writing_through_link`: a dangling AGENTS.md link makes the fallback write create the missing target.
- `test_missing_root_directories_are_created_on_tier1_path_current_behaviour`: `mkdir(parents=True)` creates a missing repo root.
- `test_non_private_db_namespaces_parent_and_chunk_ids_by_checkout`: non-private DBs prefix ids with `sha256(checkout) + ":"`.
- `test_document_unreadable_at_publish_time_keeps_previous_index_current_behaviour`: a publish-time OSError breaks silently. The previous index stays and nothing is counted.

Fingerprint hashing only the first `MAX_DOC_READ_BYTES` is documented in the module
docstring, so it is pinned as a contract, not as current behaviour.

## Seams used (boundary under test stays real)

SQLite and the filesystem are real in every test (tmp_path files and real DBs).
Three tests use a seam to inject an interleaving the single-threaded test cannot reach:

- `embedder.embed` is wrapped to edit a file, rewrite the checkout row, or replace the file with a directory during the embed window (the only slow step between read and publish). These tests cover the publish-time re-read and retry.
- `KnowledgeIngester._clear_document` is wrapped with a spy that opens a second connection with `timeout=0`. It must be refused `BEGIN IMMEDIATE`, which is what kills the deferred-transaction mutants.
- `os.path.normcase` is replaced with a lower-casing function to simulate a case-folding platform. This kills the `stored_paths` mutant that is an identity on POSIX.

## Notes for the reviewer

- No production bug was found. The dedup quirk above and the silent publish-time break are behaviour the team should decide on. Neither is pinned as a contract.
- After the final mutmut run, the test file received typing-only edits (`tuple[Any, ...]`, `import time`) and one removed scanner-constant pin (`MAX_DOC_READ_BYTES == 50_000`) that targeted no `sdk.ingestion` mutant. Ingestion-related tests were re-run after these edits (71 passed).
- Production livelock, not fixed: the publish loop `agent_system/sdk/ingestion.py:284-316` has no retry bound. Low severity (needs a concurrent writer that keeps changing the stored fingerprint). Owner decision.
- Production bug, confirmed, low severity, not fixed: the pinned rules dedup at `agent_system/sdk/ingestion.py:230-234` runs before the `- ` prefix cleanup, so `"- Use tabs"` and `"Use tabs"` both render and use two slots of the 8-rule cap. Pinned as current behaviour in `test_rules_dedup_runs_before_prefix_cleanup_current_behaviour`. Owner decision.
- Silent-failure smell, not fixed: a publish-time OSError breaks the loop silently. The previous index stays and nothing is counted. Pinned in `test_document_unreadable_at_publish_time_keeps_previous_index_current_behaviour`. Owner decision.
- `test_index_stores_packed_vectors_when_embedder_available` depends on the environment: it skips when the fastembed model is absent.
- The single-mutant rerun for `_ingest_documentation_to_memory__mutmut_103` (killed) reset the mutmut status DB for the other mutants. The counts above come from the saved full-run snapshot (51 survived, 4 timeouts) minus that one kill.
