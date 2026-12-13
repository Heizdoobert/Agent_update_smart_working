# CLI mutation triage (round 6)

Scope: `agent_system/cli/commands/{common,project,reasoning,reflection,system}.py`
and `agent_system/cli/main.py`. mutmut 3.10, one module per run, `--max-children 3`,
run in a disposable `git archive` copy of HEAD 167b13f (no `.git`). Killers:
`tests/test_cli_commands_killers_r6.py`, `tests/test_cli_reasoning_reflection_killers_r6.py`,
`tests/test_cli_main_killers_r6.py`. Production code unchanged.

## Scores

Score = killed / (total - timeout). No timeouts in any run.

| module | baseline (killed/total) | after round 6 | survivors | equivalent | killable-but-unpinned |
|---|---|---|---|---|---|
| commands.common | 9/30 = 30.0% | 26/30 = 86.7% | 4 | 3 | 1 |
| commands.project | 108/244 = 44.3% | 232/244 = 95.1% | 12 | 6 | 6 |
| commands.reasoning | 48/169 = 28.4% | 153/169 = 90.5% | 16 | 7 | 9 |
| commands.reflection | 57/222 = 25.7% | 212/222 = 95.5% | 10 | 10 | 0 |
| commands.system | 91/225 = 40.4% | 213/225 = 94.7% | 12 | 10 | 2 |
| cli.main | 423/1031 = 41.0% | 1019/1031 = 98.8% | 12 | 12 | 0 |
| total | | | 66 | 48 | 18 |

Notes on the baseline:
- The brief's figures (main 31.2%, system 43.6%) do not match the measured baseline
  (main 41.0%, system 40.4% counting the 18 no-tests mutants in the denominator, 44.0% if
  they are excluded). The measured values are used here.
- Project baseline has 5 no-tests mutants and system has 18. They stay in the denominator.
- Each `after` run was measured on HEAD 167b13f. Commit f0d43f2 only adds an xfail test
  to the reflection test file. It does not change any mutated module.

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

### commands.project (12)

| mutant | mutation | class | reason |
|---|---|---|---|
| `x_cmd_scan__mutmut_24` | tech-stack join separator `'XX, XX'` | U | Needs a manifest whose `tech_stack` has at least 2 entries. The multi-doc fixture yields one entry. Fixture not written. |
| `x_cmd_scan__mutmut_36` | `get("manifest_files", None)` in join | E | `scanner.py:118` always sets `extra_metadata["manifest_files"]`, so the default is never read. |
| `x_cmd_scan__mutmut_38` | `get("manifest_files", )` in join | E | Same as `_36`. |
| `x_cmd_init__mutmut_8` | `getattr(args, "memory_only", None)` in `or` | E | None and False are both falsy in the `or`. The parser always defines `--memory-only`. |
| `x_cmd_init__mutmut_11` | `getattr(args, "memory_only", )` | U | Equal for parser-built Namespaces. A hand-built Namespace without the attribute and without `auto` raises AttributeError in the mutant. Not written. |
| `x_cmd_init__mutmut_14` | `getattr(args, "memory_only", True)` | U | Same class as `_11`. The default True takes the auto branch for a hand-built Namespace. |
| `x_cmd_init__mutmut_27` | `force=getattr(args, "force", None)` | E | `KnowledgeIngester` tests `not self.force` only (`ingestion.py:297`). |
| `x_cmd_init__mutmut_36` | `memory_only=getattr(args, "memory_only", None)` | U | The ingester tests truthiness, but `memory_only` is echoed into init JSON (`project.py:67`). For a hand-built Namespace the output is `null` instead of `false`. Not written. |
| `x_cmd_init__mutmut_72` | `json.dumps(payload, indent=None)` | U | Only the parsed JSON is pinned. The raw text would differ. Killable by an exact stdout assert. Not written. |
| `x_cmd_init__mutmut_74` | `json.dumps(payload, )` | E | Same call with no change. |
| `x_cmd_init__mutmut_75` | `indent=3` | U | Same as `_72`. |
| `x_cmd_install__mutmut_12` | `ensure_ascii=None` | E | `json` checks `if self.ensure_ascii`, so None behaves as False. |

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

### commands.reflection (10)

| mutant | mutation | class | reason |
|---|---|---|---|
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

### commands.system (12)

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

## Bugs and observations

- **BUG (reporting, not fixed).** `agent_system/reflection/reflector.py` max-iteration
  path sets `patched_any = True` after every iteration (around line 326). With a no-op
  patcher and an unfixable artifact (`"def f(a) -> int:\n    return (a\n"`), the result is
  `success=False, patched=True` while `final_artifact` equals the input. The rollback path
  (around line 254) uses the net-effect rule `best_artifact != initial_artifact`, so the
  two paths disagree. Repro:
  `tests/test_cli_reasoning_reflection_killers_r6.py::test_reflector_max_iteration_noop_patcher_reports_not_patched`
  (strict xfail, commit f0d43f2).
- **Observation (current behaviour, not a bug).** The no-LLM reflect run reports
  `patched=True` when the only change is trailing-newline stripping. Under the net-effect
  rule the returned bytes did differ, so the flag is consistent. It is pinned by
  `test_reflect_without_llm_switch_never_calls_the_binary`. Cosmetic only.
- **Observation (design).** `--language text` skips the Python AST checks, so a syntax
  error passes. This follows from the `PythonAstCritic` skip for non-python context.

## Method and limits

- Survivor diffs came from `mutmut show` on the after3 copy. Equivalence arguments were
  checked against the consuming code (`registry.py`, `ingestion.py`, `scanner.py`,
  `metrics.py`, `critic` adapter, `main.py`). No automated distinguishing-input search was
  run beyond the exact-output tests, which already pass under each mutant.
- Locale mutants are argued from the UTF-8 test environment. They are not equivalent
  under other locales, so they stay U.
- Survivor list: `r6-cli-mut/after3-survivors.txt` in the job directory (not committed).
