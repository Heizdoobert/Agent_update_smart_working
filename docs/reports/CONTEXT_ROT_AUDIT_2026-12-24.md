# Context rot audit, 2026-12-24

A read-only audit of this repository at commit `73a3ca7` against eight criteria.
The open items are in the [handover](../HANDOVER.md). Nothing proposed here is approved or implemented.
In the paths below, `A/` stands for `agent_system/`.

## Scope and method

- The user asked for an audit of "my system", but the data part of the request was an unfilled placeholder. The lead assumed that this repository is meant. The user has not confirmed it.
- Method: one engineering lead, three researchers and one independent reviewer.
- The reviewer confirmed 9 of 13 claims and corrected 4. The corrections are included here. There was no second review round.
- The pseudo-code was never run. No model quality was measured.

## Who owns the context

The host CLI owns the messages array and the loop. This repository is an MCP server, hooks and a launcher
(`A/observe/_wclaude.py:105-109,188-191`, `A/observe/_wcodex.py:143-151`, `A/observe/_wopencode.py:289-294`;
the single-shot call is `A/reflection/llm_patcher.py:440-486`).

The grades are for this repository only. Not verified: compaction by the host, clearing of old tool results,
tool deferral, result limits of the host and the effect on its cache.

## Grades

| # | Criterion | Grade |
|---|---|---|
| 1 | Memory tiering | Partial |
| 2 | Structured compaction | Missing |
| 3 | Tool output pruning and masking | Partial |
| 4 | Tools chosen by intent | Missing |
| 5 | Sub-agent isolation | Partial |
| 6 | RAG noise and position | Partial |
| 7 | Error preservation and recitation | Partial |
| 8 | Prefix stability and multi-turn evals | Partial |

1. **Memory tiering.** The SQLite long-term stores are separate and used. `WorkingScratchpad` (`A/memory/scratchpad.py`) has no runtime caller. `active_goal` is never put back automatically; only `agent-system session get` prints it.
2. **Compaction.** No rolling summary and no PreCompact hook; `A/core/budget.py:14-15` chooses "no summarization" on purpose. The 30/40% level is dropped at `A/mcp/tools.py:361`. It counts only the output of this server, only when `session_id` is sent, against a fixed window of 256,000, and is stored in the session row. Rewriting the history does not apply here.
3. **Output pruning.** Results are capped at 16,384 bytes, 49,152 when expanded (`A/mcp/tools.py:411-432`); the CLI search gives 3,072 bytes of content. Exception texts are neither capped nor masked (`A/mcp/server.py:123-132`): 500 KB in a raised error gave 500,088 bytes with a fake key visible. Masking of old results does not apply here.
4. **Tools by intent.** All 15 tools are always sent, 9,266 bytes of compact JSON, 1,500 of them for `session_id` (`A/mcp/tools.py:36-46,334-336`). About 2,300 tokens, an estimate from bytes divided by 4.
5. **Isolation.** A role on another CLI runs as its own process and returns only the final answer. The only limit is about 1,000,000 bytes (`A/observe/_wteamrun.py`): with a fake CLI, 990,000 characters passed whole.
6. **RAG.** `top_k` is 3 in the CLI and 5 in MCP (at most 10), with RRF and the order 1,3,4,5,2 (`A/mcp/handlers/context.py:115-116`). No reranker and no relevance floor. `format_for_prompt` (`A/memory/semantic.py:680`) has no production caller. The bodies of skills are outside the memory budget (`context.py:122`), and `budget_info` is computed before truncation.
7. **Errors and recitation.** Recipes come on request or attached to a search hit, never because something failed. No hook restates the goal or the plan: the observe hooks (`A/sdk/installer.py:248-267`) only write a spool line. grephook and Dr. Eggbot add context, but not the goal.
8. **Prefix and evals.** The pool file name `<epoch>-<pid>.json` (`A/observe/_wpool.py:228`) is part of the prompts (`A/observe/_wteam.py:365-371,446`), so they differ between processes. Opening a team conversation in its own CLI window (`A/observe/_wclaude.py:125-137`) drops `--agents` and `--append-system-prompt`. Resuming a foreign session adds no team brief (`A/observe/_wintop.py:1957-1975`). `kv_cache_hit_rate` only gets `(None, None)` (`A/cli/commands/system.py:82`). There is no quality test over 15 or more turns.

## Top 3 risks

The order is a judgement.

**R1. A cut result loses its most important part.** The dict branch of `truncate_json` (`A/core/truncator.py:127-166`)
drops an oversize string and every key after it. Reproduced: `agent_reflect` with 31,345 bytes of faulty code returned
`{"success": true, "status": "PASS", "score": 90.0, "_omitted": "5 keys"}`. Lost were `artifact`, `message`,
`recipe_recorded`, `llm_patched` and `requires_review`. 21 of the 108 package files are over 16,000 bytes.
`tests/test_mcp_handlers_killers_r5.py:480` pins this behaviour.

**R2. Retrieval does not filter, and cutting removes the wrong item.** An unrelated text that shared one word came back
with the same score as a top hit (0.016393). The list branch (`A/core/truncator.py:109-125`) keeps the front, so
rank 2, which stands last, is lost before ranks 3 to 5. One oversized memory can leave none (synthetic data only).
On a copy of the real database the list was cut in 0 of 250 default queries and in 7 of 250 with `all:true`.
Oversized skills push out skills, not memories.

**R3. The role answer is not capped** (criterion 5).

The missing restatement of the goal is a real gap too, but its effect was not measured.

## Measurements

250 queries each, in bytes:

| Call | Median | p95 | Max |
|---|---|---|---|
| MCP memory search | 2,743 | 11,692 | 15,329 |
| `agent_context_prepare` | 4,911 | 13,597 | 19,648 |

These are keyword only (`AGENT_SYSTEM_NO_EMBED=1`), so production with vector search may differ.
13 related test files: 545 passed. Some of them pin the faulty behaviour.

## Proposals

In order of priority. None is approved or implemented. The pseudo-code was never run.

### P1. Keep the small keys when a dict is cut

In the dict branch of `truncate_json`. It affects every tool. The pinned test at
`tests/test_mcp_handlers_killers_r5.py:480` has to change.

```text
room = max_bytes; kept = {}; omitted = []
for k in keys sorted by size of value, smallest first:
    if kept + {k: v} + {"_omitted_keys": omitted} fits:   kept[k] = v
    elif v is list or dict and room left is useful:       kept[k] = truncate_json(v, room left)
    else:                                                  omitted.append(k)   # an oversize string stays out whole
result = {k: kept[k] for k in original key order if k in kept}
if omitted: result["_omitted_keys"] = omitted
# the names count against the budget too; keep the tiny-budget fallback
```

### P2. Mask and cut exception texts

At `A/mcp/server.py:123`. Mask first, then cut, so that a cut secret does not slip past the patterns.

```text
except Exception as exc:
    text = redact.mask_text(f"Error executing tool '{tool_name}': {exc!s}")[:2000]
    return isError result with text
```

### P3. Cut memories by rank, cap skills apart

In `A/mcp/handlers/context.py`. `bytes_used` must equal the size of the payload. The budget tests in
`tests/test_mcp_tools.py` and `tests/test_mcp_handlers_killers_r5.py` are affected; line 982 of the latter pins
the collapse on an oversized goal.

```text
hits = drop hits below a floor on raw cosine or BM25   # not on the RRF score
items = [cap(payload(h), PER_MEMORY) for h in hits]    # still in rank order
kept = []
for item in items:
    if json_bytes(kept + [item]) <= MEMORY_BUDGET: kept.append(item)
    else: break                                        # the lowest ranks go first
memories = kept[:1] + kept[2:] + kept[1:2]
skills = cut skills to SKILL_BUDGET
budget_info = measure the JSON bytes of the final payload
```

No reranker until its effect is measured.

### P4. Shorten a long role answer

For an answer over about 12,000 characters give the head, the tail and the path of a private, masked file.
Do it in `main.call` of `A/observe/_wteamrun.py`, because `run()` is shared with Dr. Eggbot.
Keep the first line (`A/observe/_wclaude.py:28,548` parse it) and the note about the worktree.
The pool keeps only 4,000 characters, so it cannot be the target.

### P5. Restate the state

A new synchronous script for `SessionStart` and `UserPromptSubmit` that prints a small state: goal, decisions,
plan, `last_error`, next. Not `A/observe/hook.py`, which promises to write nothing to stdout.
Missing today: a link between the session id of the host and the id that holds `active_goal`.
`tests/test_installer.py:173-187` expects exactly 9 events. The policies in `deploy/trust_boundary/policy`
set `allowManagedHooksOnly`, so the script may not run there.

### P6. Stable prompts

Name the pool folder in the prompts, not the file. Do not rename the file of each process: it prevents lost updates.
Pass the team arguments again when the conversation opens in its own CLI window.
`tests/observe/test_wpool.py:250-258` must change; check `tests/observe/test_team.py:451`.

### P7. Test long conversations

Plant a goal, 3 decisions and 1 known error in turns 1 to 5, and ask again at turns 15, 30 and 50,
with and without P5. It costs paid model calls, so ask the user first.
Compute the cache rate from `cache_read_input_tokens` (`A/observe/chat.py:223`).

### Rejected and later

- Rejected: appending the context level to the dispatch output. It breaks the JSON contract and tests, and the number misleads.
- Rejected: a fixed name for the pool file.
- Later: choosing tools by intent.

## Repeat the measurements safely

Opening the memory store writes to it. So copy `agent_system.db` into a `mktemp` folder and set
`AGENT_SYSTEM_DB_DIR` to it, `HOME` to a scratch folder, `AGENT_SYSTEM_NO_EMBED=1` and `AGENT_SYSTEM_LLM_PATCH=0`.
Use `.venv` (Python 3.14). Scripts left in `/tmp/audit456.5mwOSa/` may be gone.
