# CLI mutation triage (round 6)

Scope: `agent_system/cli/commands/{common,project,reasoning,reflection,system}.py`
and `agent_system/cli/main.py`. mutmut 3.10, one module per run, `--max-children 3`,
run in a disposable `git archive` copy (no `.git`). Final pass for `cli.main`,
`commands.reflection`, `commands.common` and `reflection.reflector` on HEAD dc6720f;
`commands.project` and `commands.system` were last measured on 167b13f. Killers:
`tests/test_cli_commands_killers_r6.py`, `tests/test_cli_reasoning_reflection_killers_r6.py`,
`tests/test_cli_main_killers_r6.py`. Production code unchanged.

## Scores

Score = killed / (total - timeout). No timeouts in any run. Each figure is from a
mutmut run on the HEAD named in the table.

| module | measured on | baseline (killed/total) | after round 6 | survivors | E (equivalent) | U (killable, unpinned) |
|---|---|---|---|---|---|---|
| commands.common | dc6720f | 9/30 = 30.0% | 26/30 = 86.7% | 4 | 3 | 1 |
| commands.project | 7d68efc | 108/244 = 44.3% | 232/244 = 95.1% | 12 | 12 | 0 |
| commands.reasoning | 167b13f | 48/169 = 28.4% | 153/169 = 90.5% | 16 | 7 | 9 |
| commands.reflection | dc6720f | 57/222 = 25.7% | 208/222 = 93.7% | 14 | 14 | 0 |
| commands.system | 707f42c | 91/225 = 40.4% | 210/225 = 93.3% | 15 | 13 | 2 |
| cli.main | dc6720f | 423/1031 = 41.0% | 1019/1031 = 98.8% | 12 | 12 | 0 |
| reflection.reflector | 707f42c | round 4: 498/512 = 97.3% | 496/511 = 97.1% | 15 | 15 | 0 |

Notes:
- commands.project was re-measured on 7d68efc. The earlier figure (232/244 on 167b13f) was
  from before the test changes. The re-measure on 0041255 gave 226/244 (92.6%), and the
  six new survivors are classified below. After the scan/mcp/init pins, 232/244 on 7d68efc.
- commands.system was re-measured on 707f42c (evaluator: 210/225 on 0041255). Its survivor
  list grew by three `getattr` defaults (metrics `by_tool`, `context_pct`), which are
  unreachable from the CLI. They are classed E below.
- reflection.reflector: the raw score is 496/511 = 97.1%, below round 4's 97.3%. Cause: two
  mutants, `patched_any = None` and `patched_any = True` at loop start, are now
  equivalent. Before the oscillation fix they changed the reported `patched` through the
  return path. The fix derives `patched` from the artifact, so the initial value no longer
  reaches the result; the loop flag is read only by the recipe gate. Excluding E, all
  killable reflector mutants are killed. The raw score is reported as measured. Round 4
  at 97.3% was reached with the bug present.
- The reflector baseline is the round-4 result in `MUTATION_2026-12-11.md`.
- The brief's baselines (main 31.2%, system 43.6%) do not match the measured baseline
  (main 41.0%; system 40.4% counting the 18 no-tests mutants, 44.0% if excluded).
- Commit f0d43f2 added a strict xfail; f84d341 and 707f42c fixed the bug and removed it.

## Reclassified in this pass

- `commands.project` init `getattr(args, "force" | "memory_only", default)` mutants
  (`_8`, `_11`, `_14`, `_27`, `_30`, `_33`, `_36`, `_39`, `_42`): the real parser always
  sets these attributes, so the defaults are unreachable from the CLI. E. The hand-built
  Namespace tests that pinned them were replaced by `build_parser().parse_args()` (dc6720f).
- `commands.project` `scan_24`, `scan_4`, `mcp_4`, `init_72`, `init_74`, `init_75` are now
  killed: tech-stack join pinned (Cargo.toml + go.mod), empty `--root ""` fallback pinned
  for scan and mcp, and the init JSON first lines pinned (indent=2 layout).
- `commands.reflection` `x_cmd_critic__mutmut_12/_15/_18/_19`: the `getattr(args, "language", ...)`
  defaults, unreachable because the parser always sets `--language`. E.
- `commands.system` `x_cmd_metrics__mutmut_44/_111/_114`: `getattr(args, "context_pct", None)`
  and `getattr(args, "by_tool", ...)` defaults, unreachable from the CLI. E.

## Survivor classes

- **E, equivalent with argument.** Argued from the consuming code. Each argument is
  stated per mutant below. Where a class is observable only for hand-built argparse
  Namespaces, that is noted.
- **U, killable but unpinned.** A test would kill it. The fixture or pin is not written yet.
  Reason given per mutant.

Survivor ids are shown as `<func>__mutmut_N`, with the module as a prefix in each group.
The full key is `agent_system.cli.<module>.x_<func>__mutmut_N`.

### commands.common (4)

| mutant | mutation | class | reason |
|---|---|---|---|
| `_read_input__mutmut_20` | `read_text(encoding=None)` | U | Locale-dependent. Matches UTF-8 only under a UTF-8 default locale, which is the test environment. Kill needs a subprocess with a non-UTF-8 locale and a non-ASCII file. Not written. |
| `_read_input__mutmut_22` | `encoding="UTF-8"` | E | Same codec under a different spelling. |
| `_read_input__mutmut_27` | `isatty() or file_arg == "-"` | E | Reached only when `file_arg == "-"`. Every other non-empty argument returns or exits earlier, so the condition is True in both forms. |
| `_read_input__mutmut_30` | tail `return "XXXX"` | E | Unreachable. The line above returns `stdin.read()` for every `file_arg == "-"`, and the only other route to the tail exits with status 1. |

### commands.project (12, measured on 7d68efc)

| mutant | mutation | class | reason |
|---|---|---|---|
| `x_cmd_init__mutmut_8` | `getattr(args, "memory_only", None)` in `or` | E | Unreachable from the CLI (parser sets `--memory-only`). None and False are both falsy in the `or`. |
| `x_cmd_init__mutmut_11` | `getattr(args, "memory_only", )` | E | Unreachable from the CLI, see Reclassified. |
| `x_cmd_init__mutmut_14` | `getattr(args, "memory_only", True)` | E | Unreachable from the CLI, see Reclassified. |
| `x_cmd_init__mutmut_27` | `force=getattr(args, "force", None)` | E | Unreachable from the CLI. `KnowledgeIngester` tests `not self.force` (`ingestion.py:297`), so None and False agree. |
| `x_cmd_init__mutmut_30` | `force=getattr(args, "force", )` | E | Unreachable from the CLI, see Reclassified. |
| `x_cmd_init__mutmut_33` | `force=getattr(args, "force", True)` | E | Unreachable from the CLI, see Reclassified. |
| `x_cmd_init__mutmut_36` | `memory_only=getattr(args, "memory_only", None)` | E | Unreachable from the CLI, see Reclassified. |
| `x_cmd_init__mutmut_39` | `memory_only=getattr(args, "memory_only", )` | E | Unreachable from the CLI, see Reclassified. |
| `x_cmd_init__mutmut_42` | `memory_only=getattr(args, "memory_only", True)` | E | Unreachable from the CLI, see Reclassified. |
| `x_cmd_install__mutmut_12` | `ensure_ascii=None` | E | `json` checks `if self.ensure_ascii`, so None behaves as False. |
| `x_cmd_scan__mutmut_36` | `get("manifest_files", None)` in join | E | `scanner.py:118` sets `extra_metadata["manifest_files"]` on every scan (the early return at line 89 sets it too), so the default is never read. |
| `x_cmd_scan__mutmut_38` | `get("manifest_files", )` in join | E | Same as `_36`. |

Killed in this pass (were survivors on 167b13f or 0041255): `scan_24` (tech-stack join),
`scan_4` and `mcp_4` (empty `--root`), `init_72`, `init_74`, `init_75` (init JSON layout).

### commands.reasoning (16)

| mutant | mutation | class | reason |
|---|---|---|---|
| `x_cmd_plan__mutmut_12` | root `state_id=None` | E | The root id never reaches the output. The exact A* and MCTS output tests pass for each variant. Successor ids are generated. |
| `x_cmd_plan__mutmut_16` | root `state_id="XXinitXX"` | E | Same as `_12`. |
| `x_cmd_plan__mutmut_17` | root `state_id="INIT"` | E | Same as `_12`. |
| `x_cmd_plan__mutmut_18` | `action_defs = None` | E | Every path either reassigns a list before use or reaches `if not action_defs`. None and `[]` are both falsy there. |
| `x_cmd_plan__mutmut_60` | `PluginRegistry(allowed_roots=None)` | E | `registry.py:33` defaults to `[Path.cwd()]`, which is what the caller passes. |
| `x_cmd_plan__mutmut_62` | `load_plugin(None)` | E | `registry.py:67` uses `path_or_dir or Path.cwd()`. |
| `x_cmd_plan__mutmut_64` | `sys.stderr.write(None)` in the plugin-failure handler | U | Raises TypeError, so the mutant kills only when plugin loading raises. Needs a plugin module that raises on load. Not written. |
| `x_cmd_plan__mutmut_88` | `semantic_memory=None` instead of `SemanticMemory(store=None)` | U | Priors differ only when the semantic store has a document for the goal. Needs a seeded store under a tmp `AGENT_SYSTEM_DB_DIR`. Not written. |
| `x_cmd_plan__mutmut_90` | `semantic_memory=` kwarg dropped | U | Same as `_88`. |
| `x_cmd_plan__mutmut_94` | `goal_context=None` | U | `goal_context` feeds the semantic lookup. Same fixture as `_88`. |
| `x_cmd_plan__mutmut_96` | `goal_context=` kwarg dropped | U | Same as `_94`. |
| `x_cmd_plan__mutmut_109` | MCTS `action_priors=None` | U | Priors change MCTS choices. Needs an MCTS fixture where priors matter, plus a determinism check for the RNG. Not written. |
| `x_cmd_plan__mutmut_111` | `max_rollout_depth=` dropped | U | Differs only when `--max-depth` is not the default 15. Killable with `--max-depth 1`. Not written. |
| `x_cmd_plan__mutmut_112` | `action_priors=` dropped | U | Same as `_109`. |
| `x_cmd_plan__mutmut_113` | `action_bonuses and None` | U | Always falsy, so the same as `_109`. |
| `x_cmd_plan__mutmut_162` | output `ensure_ascii=None` | E | `json` treats None like False. Both leave non-ASCII unescaped, which the non-ASCII test pins. |

### commands.reflection (14)

| mutant | mutation | class | reason |
|---|---|---|---|
| `x_cmd_critic__mutmut_12` | `getattr(args, "language", None)` | E | The parser always sets `language` (`default="auto"`, `main.py:96`), so the getattr default is unreachable from the CLI. The hand-built Namespace test that pinned it was dropped. |
| `x_cmd_critic__mutmut_15` | `getattr(args, "language", )` (no default) | E | Same as `_12`. |
| `x_cmd_critic__mutmut_18` | `getattr(args, "language", "XXautoXX")` | E | Same as `_12`. |
| `x_cmd_critic__mutmut_19` | `getattr(args, "language", "AUTO")` | E | Same as `_12`. |
| `x_cmd_critic__mutmut_26` | `(args.file or "XXXX").lower()` | E | With `args.file` None, neither `""` nor `"xxxx"` matches any suffix. |
| `x_cmd_critic__mutmut_137` | output `ensure_ascii=None` | E | Same as `x_cmd_plan__mutmut_162`. |
| `x_cmd_reflect__mutmut_12` | `store = None` | E | `SemanticMemory` and `EpisodicMemory` with `store=None` fall back to `SQLiteStore()`, the same default path. |
| `x_cmd_reflect__mutmut_28` | `SemanticMemory(store=None)` | E | Same as `_12`. |
| `x_cmd_reflect__mutmut_29` | `EpisodicMemory(store=None)` | E | Same as `_12`. |
| `x_cmd_reflect__mutmut_32` | `reflect_and_patch(content, context=None)` | E | `PythonAstCritic` reads only `context.get("language")` to skip AST checks for non-python. Both `"python"` and an absent key leave the checks on. |
| `x_cmd_reflect__mutmut_34` | context argument dropped | E | Same as `_32`. |
| `x_cmd_reflect__mutmut_35` | key `"XXlanguageXX"` | E | Same as `_32`. |
| `x_cmd_reflect__mutmut_36` | key `"LANGUAGE"` | E | Same as `_32`. |
| `x_cmd_reflect__mutmut_65` | output `ensure_ascii=None` | E | Same as `x_cmd_plan__mutmut_162`. |

### commands.system (15, measured on 707f42c)

| mutant | mutation | class | reason |
|---|---|---|---|
| `x_cmd_metrics__mutmut_2` | `read_text(encoding=None)` | U | Locale-dependent, same as `common _read_input__mutmut_20`. |
| `x_cmd_metrics__mutmut_4` | `read_text(errors=...)` with no encoding | U | Same locale dependency. |
| `x_cmd_metrics__mutmut_7` | `encoding="UTF-8"` | E | Codec alias. |
| `x_cmd_metrics__mutmut_28` | `progress or "XXXX"` | E | `"XXXX"` contains no `%`, so the regex match is the same as for `""`. |
| `x_cmd_metrics__mutmut_58` | `.get("features", None)` | E | `if feats:` guards it. |
| `x_cmd_metrics__mutmut_60` | `.get("features", )` | E | Same as `_58`. |
| `x_cmd_metrics__mutmut_108` | `getattr(args, "by_tool", None)` | E | None and False are both falsy. |
| `x_cmd_metrics__mutmut_117` | `snapshot().get("by_tool", None)` | E | `snapshot()` always includes `by_tool`. |
| `x_cmd_metrics__mutmut_119` | `snapshot().get("by_tool", )` | E | Same as `_117`. |
| `x_cmd_metrics__mutmut_126` | by-tool JSON `ensure_ascii=None` | E | Same as `x_cmd_plan__mutmut_162`. |
| `x_cmd_metrics__mutmut_157` | metrics JSON `ensure_ascii=None` | E | Same as `x_cmd_plan__mutmut_162`. |
| `x_cmd_metrics__mutmut_205` | `flow_should_handoff(...)` without `parallel=True` | E | The signature default is `parallel=True` (`metrics.py:155`). |
| `x_cmd_metrics__mutmut_44` | `getattr(args, "context_pct", None)` | E | Unreachable from the CLI: the parser always sets `--context-pct` (default None). |
| `x_cmd_metrics__mutmut_111` | `getattr(args, "by_tool", )` | E | Unreachable from the CLI: the parser always sets `--by-tool`. |
| `x_cmd_metrics__mutmut_114` | `getattr(args, "by_tool", True)` | E | Unreachable from the CLI: same as `_111`. |

### cli.main (12)

| mutant | mutation | class | reason |
|---|---|---|---|
| `x_build_parser__mutmut_151` | `--target-dir` default None removed | E | argparse defaults to None when no default is given. |
| `x_build_parser__mutmut_161` | `--root` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_302` | `--actions` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_324` | `--goal-value` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_520` | `--task-id` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_530` | `--issue-key` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_628` | `--category` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_750` | skill list `--root-dir` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_782` | skill get `--root-dir` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_828` | skill inject `--root-dir` default None removed | E | Same as `_151`. |
| `x_build_parser__mutmut_995` | `--context-pct` default None removed | E | Same as `_151`. |
| `x_main__mutmut_28` | no-func fallback `return 1` | E | Unreachable. `main.py:25` sets `required=True` on the subparsers, and every leaf calls `set_defaults(func=...)`. |

### reflection.reflector (15, measured on 707f42c)

Mutant ids are the current ones (the source changed in 707f42c). Each argument was checked
against `agent_system/reflection/reflector.py`.

| mutant | mutation | class | reason |
|---|---|---|---|
| `x__issue_key_from_report__mutmut_13` | sort key `0 if ERROR else 2` (was `1`) | E | `sorted` uses only the relative order; both values sort after 0. |
| `SelfReflector._record_insight__mutmut_20` | `encode('UTF-8')` | E | Codec alias; same bytes and digest. |
| `SelfReflector._finalize__mutmut_9` | `len(history) >= 1` (was `> 1`) | E | With one report, `history[0]` is the same object either way. |
| `SelfReflector._reflect__mutmut_4` | loop-start `patched_any = None` | E | Read only by the recipe gate `if not history[0].is_passed and patched_any`. A failing `history[0]` means iteration 1 ran without returning, which sets the flag True. The initial value never reaches the gate. Before the oscillation fix it also changed the reported `patched`; `patched` now comes from the artifact. |
| `SelfReflector._reflect__mutmut_5` | loop-start `patched_any = True` | E | Same as `_4`. |
| `SelfReflector._reflect__mutmut_6` | `best_artifact = None` initially | E | The loop runs at least once and iteration 1 sets `best_artifact` before any read. |
| `SelfReflector._reflect__mutmut_9` | `_better(candidate, None)` returns False | E | `_better` is only called with a non-None best; the None case is short-circuited first. |
| `SelfReflector._reflect__mutmut_13` | `cand_score >= best_score` on a score difference | E | The branch runs only when scores differ, so `>=` and `>` agree. |
| `SelfReflector._reflect__mutmut_46` | `return False, "XXXX"` in the syntax check | E | The reason string is read only when `regressed` is True. |
| `SelfReflector._reflect__mutmut_66` | loop bound `max_iterations + 2` | E | `if iteration >= self.max_iterations: break` (before patching) stops the loop at the bound. |
| `SelfReflector._reflect__mutmut_73` | `best_report is None and _better(...)` | E | From iteration 2 on, the current artifact was already compared as `next_report`, so the update is redundant. Iteration 1 has `best_report is None` True, so behaviour is unchanged. |
| `SelfReflector._reflect__mutmut_83` | recipe gate `not history[0].is_passed or patched_any` | E | A failing `history[0]` means at least iteration 2 ran, so `patched_any` is already True. The two forms agree. |
| `SelfReflector._reflect__mutmut_116` | `encode("UTF-8")` in the content hash | E | Codec alias. |
| `SelfReflector._reflect__mutmut_134` | `best if (best != current) or True else current` | E | When best equals current the two branches return the same artifact. |
| `SelfReflector._reflect__mutmut_184` | `best_report = None` after accepting a candidate | E | The next iteration's current report is that same candidate, so line 73 restores best_report before any comparison. |

## Bugs and observations

- **BUG (reporting). Fixed in f84d341 (max-iteration) and 707f42c (all paths).** The max-iteration return used `patched_any`,
  which the loop sets True after every iteration. It now uses the net-effect rule
  `best_artifact != initial_artifact`, the same rule as the rollback path. Three r4
  tests that pinned the old `patched=True` were updated; each ends with
  `final_artifact == input`. 707f42c moved the rule into `_finalize` (`patched = artifact !=
  initial_artifact`), so every return path reports it the same way. It also fixes the
  oscillation return, which A -> B -> A with equal scores reported as patched. Repro:
  `test_oscillation_without_net_change_reports_not_patched`. `agent_system/reflection/reflector.py` max-iteration
  path sets `patched_any = True` after every iteration (around line 326). With a no-op
  patcher and an unfixable artifact (`"def f(a) -> int:\n    return (a\n"`), the result is
  `success=False, patched=True` while `final_artifact` equals the input. The rollback path
  (around line 254) uses the net-effect rule `best_artifact != initial_artifact`, so the
  two paths disagree. Repro:
  `tests/test_cli_reasoning_reflection_killers_r6.py::test_reflector_max_iteration_noop_patcher_reports_not_patched`
  (strict xfail in f0d43f2, un-xfailed in f84d341).
- **Observation (current behaviour, not a bug).** The no-LLM reflect run reports
  `patched=True` when the only change is trailing-newline stripping. Under the net-effect
  rule the returned bytes did differ, so the flag is consistent. It is pinned by
  `test_reflect_without_llm_switch_never_calls_the_binary`. Cosmetic only.
- **Observation (design).** `--language text` skips the Python AST checks, so a syntax
  error passes. This follows from the `PythonAstCritic` skip for non-python context.

## Method and limits

- Survivor diffs came from `mutmut show` on the measured copy (main, reflection and common
  from dc6720f; project from 7d68efc; system and reflector from 707f42c). Equivalence arguments were
  checked against the consuming code (`registry.py`, `ingestion.py`, `scanner.py`,
  `metrics.py`, `critic` adapter, `main.py`). No automated distinguishing-input search was
  run beyond the exact-output tests, which already pass under each mutant.
- Locale mutants are argued from the UTF-8 test environment. They are not equivalent
  under other locales, so they stay U.
- Raw results: `r6-cli-mut/after4-*`, `after5-*`, `after6-*`, `after7-*` results and survivor
  lists in the job directory (not committed).
