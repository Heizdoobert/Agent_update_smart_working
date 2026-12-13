# sdk.installer, sdk.wizard and reflection.adapters triage (mutation round 5)

Scope: `agent_system/sdk/installer.py`, `agent_system/sdk/wizard.py`,
`agent_system/reflection/adapters/config_rules.py`,
`agent_system/reflection/adapters/python_ast.py`. Base commit 96ee68b. Tests only:
no production file changed.

Tool: mutmut 3.10.0, Python 3.14, one full run per module in a disposable rsync
copy (no `.git`), `mutmut run "agent_system.<module>.*" --max-children 3`,
`timeout 3600`. Mutant status read from `mutmut results` (survivors) and
`mutmut results --all true` (all statuses). Killers:
`tests/test_sdk_installer_wizard_killers_r5.py` and
`tests/test_reflection_adapters_killers_r5.py`.

## Scores

Score = killed / (total - timeouts). Every mutant ended as killed or survived.
Timeouts 0, suspicious 0, no-tests 0 after the round (the wizard had 39 no-tests
mutants before, all now covered).

| Module | Before killed/total | Before | After killed/total | After | Target | Survivors after |
|---|---|---|---|---|---|---|
| sdk.installer | 253/596 | 42.4% | 573/596 | 96.1% | 75 | 23 |
| sdk.wizard | 125/284 | 44.0% | 265/284 | 93.3% | 75 | 19 |
| reflection.adapters.config_rules | 144/350 | 41.1% | 341/350 | 97.4% | 75 | 9 |
| reflection.adapters.python_ast | 191/390 | 49.0% | 370/390 | 94.9% | 75 | 20 |

Before counts are the baseline of this worktree at 96ee68b (run before any new
test was added). They match the survivor and no-test counts in
`docs/reports/MUTATION_2026-12-11.md`.

Mutmut runs ("after"), in order of execution: pass 1 with the first killer set,
pass 2 with the survivor-class additions, pass 3 with the final Hermes case.
The table reports pass 3. Totals sum to module size: installer 573+23=596,
wizard 265+19=284, config_rules 341+9=350, python_ast 370+20=390.

## Survivor classes (pass 3, 71 mutants)

Every survivor was checked for a distinguishing input before it was accepted.
Classes below sum to 71 (installer 23, wizard 19, config_rules 9, python_ast 20).

| Class | Count | Mutants (`__mutmut_N`) | Why it survives |
|---|---|---|---|
| A. Codec alias `"UTF-8"` for `"utf-8"` | 11 | installer hermes 14, 57; opencode 11, 52; managed block 12, 47; mcp config 13, 46; wizard run 103, 147, 163 | Same codec under another spelling, identical bytes. |
| B. Locale default: `encoding=None` or argument dropped | 18 | installer hermes 12, 53, 55; opencode 9, 38, 40; managed block 10, 43, 45; mcp config 11, 32, 34; wizard run 99, 101, 138, 140, 159, 161 | `None` or no argument selects the locale codec. Killable in-process: `locale.setlocale(LC_CTYPE, "C")` makes `open()` default to ASCII (checked on 3.14 with `sys.flags.utf8_mode == 0`), so a file holding non-ASCII text (`ệ ầ ü`) is written by the original and raises `UnicodeEncodeError` (or `UnicodeDecodeError` on read) under the mutant. Pinned in `tests/test_sdk_encoding_c_locale_r5.py` (8 tests, same fixture as `tests/test_ingestion_killers_r4.py`). A scratch copy with every `encoding="utf-8"` dropped from installer.py and wizard.py fails 7 of 8 tests; the one passing test writes ASCII-only content, so the drop is equivalent there. |
| C. `ensure_ascii=None` | 2 | opencode 44; mcp config 38 | `None` is falsy; `json.dumps` treats it as `False`. Identical output. |
| D. `j >= i` in managed block | 1 | installer managed block 24 | `find(RULES_BEGIN) == find(RULES_END)` cannot happen; the markers differ at their 10th character. |
| E. Redundant `"breakpoint"` default element | 4 | python_ast `PythonAstAuditor.__init__` 14, 15; `PythonAstCritic.__init__` 16, 17 | Every read of `forbidden_calls` is paired with the literal `{"eval","exec","breakpoint"}` set, so the default element is never the only reason for a flag. |
| F. `severity="ERROR"` keyword removed | 11 | markdown 50; plugin 24, 54, 78, 105, 131; python_ast visit_Import 15, visit_ImportFrom 15, visit_Call 56, visit_ExceptHandler 11, critic validate 62 | `DiagnosticItem.severity` defaults to `"ERROR"`, so the diagnostic is unchanged. |
| G. Threshold changed but unreachable | 2 | markdown 96 (61.0); plugin 211 (default 60 instead of 80) | Reachable scores without an ERROR are 100, 85, 80, 65 (markdown) and 100, 90, 80 (plugin). No reachable no-error score lies in [60,61) or [60,80). An ERROR rejects either way. |
| H. Threshold kwarg removed (same as default 60) | 1 | markdown 92 | Same value as the default. |
| I. `is_interactive` defaults and `lambda: None` | 3 | wizard 8, 25, 36 | `bool(None and x)` and `bool(False and x)` are both False. `"XXXX"` is not one of `1/true/yes`. |
| J. Rollback swallows errors | 3 | wizard `_rollback` 2, 3, 4 | Only the `OSError` kind changes, and `_rollback` catches every exception. Same final state. |
| K. Guarded `mkdir` flags | 3 | wizard run 87, 89, 91 | `agent_dir.mkdir` runs only under `if not agent_dir.exists()`, so `exist_ok` never matters there. The `parents` mutants are killed. |
| L. Critic criteria never empty | 1 | wizard run 126 | `_ask` returns the default `strict_types` on empty input, so the `else []` branch is unreachable. |
| M. `diagnostics=[]` removed | 2 | python_ast critic validate 6, 41 | `CriticReport.diagnostics` defaults to a new empty list. |
| N. `is_python_expected = None` | 1 | python_ast critic validate 32 | `if not is_python_expected` treats `None` like `False`. |
| O. `call_name = ""` | 1 | python_ast visit_Call 1 | `if call_name:` treats `""` like `None`. |
| P. `or` fallbacks on always-set values | 2 | python_ast critic validate 89 (`fix_recipe or "XXXX"`), 133 (`line or "XX?XX"`) | `fix_recipe` is always set for `PYTHON_SYNTAX_ERROR`. Auditor diagnostics always set `line`. |
| Q. `getattr(default, ...)` fallbacks | 4 | python_ast visit_FunctionDef 53, 56, 62, 65 | Default expression nodes always carry `lineno` and `col_offset`, so the fallback to the def node never fires. |
| R. `round(score, 3)` | 1 | python_ast critic validate 152 | Scores are integer-valued floats, so rounding to 2 or 3 digits gives the same value. |

Final call: no survivor is a killable behaviour left unpinned. Classes A to R are
equivalent (A, C, D, E to R are equivalent for every input). Class B is no longer
equivalent: it is killed in-process under a C LC_CTYPE (see row B).

### Residual after the round-5 mutmut re-run (HEAD 7ac36a9)

Measured with mutmut 3.10 on a copy of HEAD (per-module key-prefix counts):
installer 615 killed / 14 survived (629); wizard 269 / 15 (284).

Class B is fully resolved: every dropped-`encoding` mutant is killed. The class-B
survivors that remain are equivalent:
- `encoding="UTF-8"` spelling (same codec): installer 7, wizard 1.
- Manifest writes (`json.dumps(..., indent=2)` is ASCII-only, so any codec works): wizard 138, 140, 147 (`encoding=None` and dropped argument included).
- `ensure_ascii=None` (falsy, same as `False`): installer 38, 32.

Not class B, real gap, not fixed in this round:
- `install_agent_environment` `_run_config_write(None, ...)` (installer 46, 81, 151, 222): the broken-config path is pinned only for Cursor. Under the mutant a refused Antigravity, Claude Desktop, Windsurf or OpenCode config raises `TypeError` instead of marking that target FAILED. Killable with a broken-config test per target.
- `mcp.handlers.project` `_tool_agent_init_auto` 13 and 14: the root-containment message text (fix 9f3f5dc) is not pinned exactly.


## Killed in this round

- Path literals and platform branches (`sys.platform` checks, `APPDATA`, `HERMES_HOME`
  empty-string fallback), exact path strings.
- Hermes YAML: exact new-file text, append into an existing `mcp_servers:` block,
  blank-line separators, replacement that keeps the following top-level key,
  sibling servers preserved, first-block-only replacement (current behaviour),
  trailing spaces and `X` characters kept, two missing directory levels.
- OpenCode and MCP JSON: exact text, invalid JSON discarded (current behaviour),
  non-dict `mcp`/`mcpServers` replaced with siblings kept, `ensure_ascii` off for
  non-ASCII text, file mode preserved.
- Managed rules block: exact new-file and append text, in-place replacement with
  the tail left stripped, first BEGIN and first END used (current behaviour), END
  without BEGIN appended (current behaviour), tail leading spaces and `X` kept.
- `resolve_command` candidate order, directory candidate skipped, `.exe` suffix on
  Windows, `shutil.which` answers only for the real name, bare fallback.
- `install_agent_environment`: exact result lists for all targets, exact file set
  written per target (all, mcp, rules, agy, antigravity, each client, unknown),
  Claude Desktop skipped without a platform path, dry run writes nothing, defaults
  (`target="all"`, `dry_run=False`), override instruction counted in bytes.
- Wizard: exact stdout of a full run, exact prompt text, defaults, identifier
  retry message, action-name filter, empty action list, critic criteria flow,
  exact manifest and `plugin.py` text, exact rules text, KeyboardInterrupt and EOF
  messages, unexpected error message, rollback of created files (children before
  parent, pre-existing `.agent` kept, non-empty directory kept), rollback when the
  success message fails, missing target tree created, `is_interactive` env and TTY
  rules, `_ask` prompt, default and validator behaviour, EOF exact message.
- `MarkdownRulesCritic`: H1 detection (`# ` only), fence parity, budget boundary in
  UTF-8 bytes, 3072 default, stacked violations (score 25), None artifact,
  `_build_rule_critic_report` threshold, default threshold 60, clamp, status
  precedence, suggestion filter.
- `PluginManifestCritic`: exact diagnostics for each rule, JSON syntax and
  non-object paths with exact messages, semver anchors, stringified name and
  version, `rules_path` falsy and `.md` case, WARNING at the 80 boundary, stacked
  scores (40, 20).
- `PythonAstAuditor`: import and from-import exact diagnostics (every field),
  submodule and alias handling, nested columns, builtins container calls, getattr
  indirection, custom forbidden sets with literal names still flagged (current
  behaviour), subscript and lambda callees do not crash, return annotations
  (default off), async variants, method and nested recursion, mutable defaults
  (line and column of the default), bare except at depth.
- `PythonAstCritic`: non-string bypass, non-Python bypass on syntax error only,
  exact syntax-error messages and offsets, score 70/60/90/80 boundaries and
  clamp, status at 80, empty list falls back to defaults (current behaviour), float
  type of `score`.

## Bugs and findings

No production bug was confirmed. No failing test was added, so the stop rule was
not triggered.

Items for a decision (pinned as current behaviour, not fixed):

1. `inject_mcp_config` and `inject_opencode_mcp_json` replace an unparsable config
   file wholesale (test names end in `_current_behaviour`). A single syntax slip,
   such as a trailing comma in `claude_desktop_config.json`, drops every other key
   in that file. Likely a data-loss risk worth a decision (refuse, back up, or warn).
2. `_HERMES_BLOCK.sub(..., count=1)` replaces only the first `agent-system:` block.
   Duplicates are left in place (pinned).
3. `PythonAstAuditor.visit_FunctionDef` uses `... or node.col_offset`. A default
   that starts at column 0 reports the `def` column. Cosmetic, no crash.
4. `PythonAstCritic(forbidden_modules=[])` and `forbidden_calls=[]` fall back to the
   defaults, so an empty list cannot relax the policy (fail-closed, pinned).

## Process check

- Worktree `/mnt/second_drive/Agent_system/.claude/worktrees/r5-sdk`, branch
  `test/deep-mut-r5-sdk`, created from 96ee68b. The main checkout and the other
  worktrees were not touched.
- All mutmut runs in `/home/alexheiz/.claude/jobs/ae784125/tmp/mut-r5-sdk`
  (rebuilt from the worktree before each run, no `.git`). Logs and result dumps:
  `/home/alexheiz/.claude/jobs/ae784125/tmp/r5_*`.
- Full runs only. No single-mutant re-runs.
- Each run and every new test used a tmp HOME, tmp project and tmp
  `AGENT_SYSTEM_DB_DIR`. The real `claude` binary and `agent-system init/scan/index`
  were never run.
- `scripts/check_static.py` (ruff, mypy, compileall) passes on the commit.
- No `type: ignore`, `noqa`, `cast`, `--no-verify` or `--amend`.
- The other session's mutmut run (`agent_system.mcp.handlers.reflection`, PID
  1773298) was observed and left alone.
