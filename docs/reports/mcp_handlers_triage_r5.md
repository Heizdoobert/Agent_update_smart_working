# MCP handler mixins mutation triage (round 5)

Scope: `agent_system/mcp/handlers/reflection.py`, `project.py`, `reasoning.py`,
`context.py`. mutmut 3.10 run per module
(`mutmut run "agent_system.mcp.handlers.<name>.*" --max-children 3`) in a
disposable copy without `.git`. The committed mutmut config is unchanged.
Killers: `tests/test_mcp_handlers_killers_r5.py`.

Mutant ids are shown as `_tool_<name>__mutmut_N` or `<method>__mutmut_N`
(full name `agent_system.mcp.handlers.<module>.xǁ<Class>ǁ<method>__mutmut_N`).
Counts were taken from `mutmut results --all True` filtered to each module's own
key prefix, not from the whole-repo summary that mutmut prints.

## Scores

Score = killed / (total − timeouts). No timeouts occurred in any run.

| Module | Before (killed/total) | After (killed/total) | Argued equivalent | After, equivalents excluded |
|---|---|---|---|---|
| `reflection` | 93/194 = 47.9% | 191/194 = 98.5% | 3 | 191/191 = 100% |
| `project` | 24/47 = 51.1% | 47/47 = 100% | 0 | 47/47 = 100% |
| `reasoning` | 100/187 = 53.5% | 179/187 = 95.7% | 8 | 179/179 = 100% |
| `context` | 82/136 = 60.3% | 125/136 = 91.9% | 11 | 125/125 = 100% |

Every module is above the 75% target on the raw score. The "before" column
matches the brief's baseline exactly. The "after" column is from the final full
run of each module (`mutmut results --all`, module-filtered). Mutant status in
the after run: every key is killed or survived, with no timeouts or
suspicious results.

## Survivors after round 5 (all triaged)

Each survivor was checked with a distinguishing input before it was argued
equivalent. Where a distinguishing input exists in-process, a killer is written
instead.

| mutant | mutation | class | reason |
|---|---|---|---|
| `_tool_agent_critic__mutmut_8` | `code` default `"XXXX"` (was `""`) | equivalent | Checked in-process for `auto`, `python`, `markdown`, `manifest`, `json` and `text`: the output with a missing `code` is identical to the output with `code="XXXX"`. |
| `_tool_agent_critic__mutmut_20` | `strict` default `None` (was `False`) | equivalent | `PythonAstCritic` only truth-tests `require_type_annotations`. `None` and `False` give the same score (100.0 on an unannotated function). |
| `_tool_agent_critic__mutmut_22` | `args.get("strict", )` (= `None`) | equivalent | Same as `_20`. |
| `_tool_agent_plan__mutmut_26` | `method` default `None` | equivalent | `method` is compared only with `== "mcts"`. Any value other than `"mcts"` takes the A* branch. |
| `_tool_agent_plan__mutmut_28` | `args.get("method", )` (= `None`) | equivalent | Same as `_26`. |
| `_tool_agent_plan__mutmut_31` | `method` default `"XXastarXX"` | equivalent | Same as `_26`. |
| `_tool_agent_plan__mutmut_32` | `method` default `"ASTAR"` | equivalent | Same as `_26`. |
| `_tool_agent_plan__mutmut_34` | `StateNode(None, …)` | equivalent | The initial state id is a label. Generated child ids always start with `state(` (`transition.py`), so no equality test or dict key can tell `None`, `"init"`, `"XXinitXX"` or `"INIT"` apart. |
| `_tool_agent_plan__mutmut_38` | `StateNode("XXinitXX", …)` | equivalent | Same as `_34`. |
| `_tool_agent_plan__mutmut_39` | `StateNode("INIT", …)` | equivalent | Same as `_34`. |
| `_tool_agent_plan__mutmut_44` | `action_defs` initialised to `None` | equivalent | Every path that reads `action_defs` is preceded by an assignment, or tests it with `if not action_defs:`, which treats `None` like `[]`. |
| `_match_skills__mutmut_10` | `search_skills(goal, embedder=…)` with `top_k` dropped | equivalent | `SkillRegistry.search_skills` defaults `top_k` to 5, the value the handler passes. |
| `_tool_agent_context_prepare__mutmut_26` | `detail_level` default `"XXexpandedXX"` | equivalent | The next line maps any value outside `("summary", "expanded")` to `"expanded"`, so the default is normalised to the same value. |
| `_tool_agent_context_prepare__mutmut_27` | `detail_level` default `"EXPANDED"` | equivalent | Same as `_26`. |
| `_tool_agent_context_prepare__mutmut_31` | membership tuple `("summary", "XXexpandedXX")` | equivalent | For input `"expanded"` the tuple test fails, and the value is reset to `"expanded"`. The result is unchanged. |
| `_tool_agent_context_prepare__mutmut_32` | membership tuple `("summary", "EXPANDED")` | equivalent | Same as `_31`. |
| `_tool_agent_context_prepare__mutmut_54` | reorder guard `len(items) >= 2` | equivalent | For two items `[items[0], *items[2:], items[1]]` equals `[items[0], items[1]]`, so the branch is an identity. |
| `_tool_agent_context_prepare__mutmut_61` | `elif len(items) == 3` | equivalent | For two items the replacement `[items[0], items[1]]` is an identity. The three-item case is caught by the first branch. |
| `_tool_agent_context_prepare__mutmut_77` | key `"GOAL"` in the byte-count dict `sized` | equivalent | `sized` only feeds `budget_info.bytes_used`. Changing `goal` to `GOAL` keeps the UTF-8 length, so the count is unchanged. |
| `_tool_agent_context_prepare__mutmut_79` | key `"DETAIL_LEVEL"` in `sized` | equivalent | Same as `_77`: same length, byte count unchanged. |
| `_tool_agent_context_prepare__mutmut_81` | key `"MEMORIES"` in `sized` | equivalent | Same as `_77`. |
| `_tool_agent_context_prepare__mutmut_83` | key `"MATCHED_SKILLS"` in `sized` | equivalent | Same as `_77`. |

Survivor classes (22 in total, all equivalent): reflection 3 (falsy `None`
versus `False`, and the critic's `"XXXX"` default), reasoning 8 (method default
normalised to A*, 3 initial-state labels, one `None` initial `action_defs`),
context 11 (skill `top_k` default, 4 detail-level normalisations, 2 reorder
identities for two items, 4 length-preserving key-case changes in the byte-count
dict). No killable survivor was left unpinned.

## Killed in round 5 (were survivors at baseline)

- **Argument defaults and lookup keys.** Each `args.get(...)` default and
  key name is pinned. Where the handler lookup is only reachable with a
  non-string key (`None`, `False`), the test calls `server.tools.dispatch`
  in-process with that key set (`test_*_non_string_keys_are_never_consulted`).
  JSON-RPC cannot send such a key.
- **Output formatting.** Each handler's output is checked as
  `text == json.dumps(json.loads(text), indent=2)`, which kills the `indent`
  mutants.
- **Exact payload dicts.** Success, unresolvable, repaired, UNKNOWN,
  plan, unreachable, budget and error payloads are compared with `==` (key
  renames, value swaps, `None` vs `"UNKNOWN"`).
- **Reflector clamp and kwargs.** `SelfReflector` is wrapped by a recording
  subclass whose `__init__` records the constructor kwargs. The real reflector
  still runs. This pins the default of 3, the clamp to 5, `task_id` and
  `issue_key` stringification, and empty-to-`None` (`_record_reflector`).
- **LLM patch path.** A fake `claude` script is set through
  `AGENT_SYSTEM_CLAUDE` and `AGENT_SYSTEM_LLM_PATCH=1`. Three
  `MUTABLE_DEFAULT_ARG` warnings drive the score to 70, so the patcher runs.
  The test checks `llm_patched`, `requires_review`, recipe recording and the
  candidate artifact. The real claude binary is never run.
- **Project plugin.** A `agent_plugin.json` and a module in the tmp root supply
  the actions when `actions` is absent. The test checks the plan and score
  (98.0). Killed the plugin-registry mutants.
- **Semantic priors.** Insights are indexed into an alternate DB through
  `server.tools._store`. The short "open" insights carry issue keys, so the
  bare query (`goal_context` dropped) finds no usable hit, while the goal-context
  query finds the long "open lamp" insight. The score is 96.55. The test also
  kills mutants that build the semantic memory on the default store.
- **MCTS parameters.** `MCTSPlanner` is wrapped by a recording subclass. The
  planner is unseeded and random, so the test checks the recorded arguments
  (depth 15, priors `{"open": -10.0}` from a recipe, `simulations=50`), not the
  output.
- **Context memory reorder and budget.** Explicit permutations for three and
  four memories (`[0,2,1]`, `[0,2,3,1]`), and a 3-KB-plus memory set that
  must come back in full. The search is not capped at the 3 KB default.
- **Context skills.** `top_k` 5 with six matching skills. A vector-only
  match, using a monkeypatched constant embedding and cosine. The
  `expanded=False` default of `_match_skills` (direct call, 200-char clamp).

## Security finding (not fixed, per round rules)

**`agent_init_auto` writes outside the server root.** The `root` argument is
passed straight to `CodebaseScanner` and `KnowledgeIngester`, with no
containment check against `self.root_path`. The sibling `agent_plan` pins its
plugin lookup to `allowed_roots=[self.root_path]`, so the intended boundary is
not applied here.

Reproduction (run in a tmp dir, real dispatcher):

```text
dispatch("agent_init_auto", {"root": "<dir outside the server root>"})
-> status SUCCESS; writes agent_plugin.json, .agent/rules.md, .agent/memory.db
   inside that outside directory
```

This is pinned by the strict xfail
`test_init_auto_refuses_root_outside_server_root`. With `--runxfail` it fails
on `assert result["isError"] is True` (the call succeeds). Remove the xfail once
containment is enforced. Severity is a judgement for a reviewer: a
prompt-injected model can make the MCP server create or overwrite files in any
directory the process can write to.

Related, not pinned (open question): `agent_scan` and `agent_context_prepare`
also accept an arbitrary `root` and read it, including its `SKILL.md` and
document files. The read-side boundary was not decided in this round, so no
test pins it either way.

## Observations (pinned as current behaviour, not contracts)

- **Egress budgets are 16 KB and 48 KB, not 3 KB.** `CognitiveToolsDispatcher`
  budgets tool output at `ContextBudget.MCP_DEFAULT_BYTES` (16384) and
  `MCP_EXPANDED_BYTES` (49152) for context calls. The 3 KB value is the
  `StructuralTruncator` fallback. Tests pin the real budgets.
- **Oversized payloads lose their content.** A 60 KB `goal` makes
  `agent_context_prepare` return `{"_omitted": "5 keys"}`. A 3000-line
  artifact makes `agent_reflect` keep only `success`, `status` and `score`, with
  `"_omitted": "5 keys"`. The output is valid JSON within budget.
- **`null` arguments are not defaulted.** `agent_critic` with `code: null` and
  `agent_plan` with a non-dict `initial` return error envelopes, and
  `agent_context_prepare` turns a `null` goal into the literal `"None"`.
- **`max_iterations` below 1 still runs one iteration.** A value of 0 or -1
  reports `Max iteration limit (1)`.
- **Missing `goal_key` becomes `""`.** Only a state holding the `""` key
  counts as reached.
- **Skill registry is cached per root.** A skill added after the first call is
  not seen until `clear_skill_cache()`.

## Process check

- Worktree `/mnt/second_drive/Agent_system/.claude/worktrees/r5-mcp`, branch
  `test/deep-mut-r5-mcp`, from `96ee68b`. Nothing was changed in the main checkout
  or other worktrees.
- mutmut ran only in the disposable copy
  `/home/alexheiz/.claude/jobs/ae784125/tmp/mut-r5-mcp/` (rsync without `.git`).
- Three partial runners were stopped, by PID, before their results were
  complete. The cause was my own capture bug: `mutmut results` hides killed
  mutants without `--all True`, and each module run wipes the previous module's
  metadata. These partial runs are not counted. The full runs are `base`,
  `after1` and `after2`.
- Other sessions' mutmut processes (for example `sdk.installer` and
  `reflection.adapters.python_ast`) were left running and untouched.
- Per-module counts were filtered by key prefix, so each module's total equals
  its own size (194, 47, 187, 136), not the whole repo's 12,491 keys.
