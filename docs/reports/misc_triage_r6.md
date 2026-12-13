# Mutation triage, round 6 (misc modules)

Scope: `agent_system.doctor`, `agent_system.memory.scratchpad`,
`agent_system.memory.embedder`, `agent_system.mcp.handlers.base`,
`agent_system.mcp.handlers.memory`. Tests: `tests/test_misc_killers_r6.py`.
Tool: mutmut 3.10.0, one `mutmut run "agent_system.<module>.*" --max-children 3`
per module, run in `git archive` copies (no `.git`), `AGENT_SYSTEM_NO_EMBED=1`.

Score = killed / (total - timeouts). Baseline = HEAD `0d7ba1e` (existing tests
only). Final = HEAD of this branch after the third test batch.

## Before / after

| module | base killed | base total | base score | final killed | final total | final score | timeouts |
|---|---:|---:|---:|---:|---:|---:|---:|
| `agent_system.doctor` | 150 | 341 | 44.0% | 305 | 341 | **89.4%** | 0 |
| `agent_system.memory.scratchpad` | 39 | 88 | 44.3% | 81 | 88 | **92.0%** | 0 |
| `agent_system.memory.embedder` | 35 | 79 (1 timeout) | 44.9% | 79 | 79 | **100%** | 0 |
| `agent_system.mcp.handlers.base` | 20 | 23 | 87.0% | 23 | 23 | **100%** | 0 |
| `agent_system.mcp.handlers.memory` | 113 | 153 | 73.9% | 151 | 153 | **98.7%** | 0 |

Scratchpad "no tests" mutants (12 at baseline) count in the total and are
killed or classified in the final run; none remain "no tests".

Baseline note: the doctor baseline measured 44.0%, against the 42.2% in the
round brief. The embedder baseline run was slow because one mutant
(`x_embed__mutmut_8`) blocked on a lock (futex wait) until mutmut's timeout
window ended; no real model load was observed (`AGENT_SYSTEM_NO_EMBED=1` was set
and the new embedder tests replace the optional `fastembed` import with a
fake or an import failure).

## Survivor classes

Remaining survivors after the final run: doctor 36, scratchpad 7, handlers.memory 2.
embedder and handlers.base have none.

### Equivalent (argument given)

**doctor, `_registered` (3):** `x__registered__mutmut_5`, `_7`, `_11`.
A default of `None` (or a call with the default dropped) makes `"agent-system" in None`
raise `TypeError`, which the `except Exception` turns into `False`; the original
`in {}` is also `False`, so the outcome is `False` for every input. `"UTF-8"` is
the same codec as `"utf-8"` (case-insensitive codec lookup).

**doctor, `_priors_smoke_detail` (14):** `_6`, `_7`, `_12`, `_14`, `_15`, `_16`,
`_18`, `_19`, `_20`, `_23`, `_24`, `_25`, `_26`, `_28`.
- `_6`, `_7`: `store or SQLiteStore()` in `SemanticMemory` / `EpisodicMemory`
  (`memory/semantic.py:75`, `memory/episodic.py:27`). `None` resolves to the
  default store, the same DB as the doctor's own store (same `AGENT_SYSTEM_DB_DIR`).
- `_12`: dropping `goal_context=` leaves the default `""`.
- `_14`..`_26`: `MemoryPriorEstimator.estimate` reads only `action.name`;
  `cost`, `preconditions` and `effects` are never read (checked: no `.cost`,
  `.preconditions` or `.effects` access in `reasoning/priors.py`). Distinguishing
  input search: any values of those fields produce the same estimate.
- `_28` (`and` for `or`): both `cost_multipliers` and `action_bonuses` are set
  together for the same action name in both branches (recipe and semantic), so
  `bool(a or b) == bool(a and b)` for every estimate result.

**doctor, `run()` (14):** `x_run__mutmut_20`, `_33`, `_35`, `_38`, `_39`, `_48`,
`_49`, `_63`, `_66`, `_67`, `_218`, `_219`, `_220`, `_230`.
- `_20` (`>` for `>=`): `sys.version_info` is a 5-tuple, so `> (3, 14)` and
  `>= (3, 14)` agree on every interpreter.
- `_33` (`store = ""`) and `_219`, `_220`, `_230`, `_218` (`None` store and
  `is not None`): `None` or `""` makes the store constructors fall back to the
  default `SQLiteStore()`, which raises the same OS/sqlite error text
  (verified by the unopenable-store test, which asserts that text).
- `_35`: `EpisodicMemory(None)`, same default-store argument.
- `_38`, `_39`: `db_detail = ""` is overwritten on every path (`quick_check`
  failure, success, and the `except`), so the initial value is never observed.
- `_48`, `_49`, `_66`, `_67`: SQLite keyword and PRAGMA names are case-insensitive
  (checked: `pragma quick_check` returns `ok`; `PRAGMA QUICK_CHECK` is the same).
- `_63`: `sqlite3.Row` column lookup is case-insensitive (checked: `r["NAME"]`
  and `r["name"]` return the same value).

**scratchpad (7):**
- `__init__` `_lock = None`: `self._lock` is never read (`grep`: only the
  assignment; all code uses `_meta_lock` or `_get_session_lock`).
- `_get_bucket` `_4`, `_5` (writes in the `sid not in self._sessions` branch):
  the key invariant holds in the original code: `sid in _session_locks` iff
  `sid in _sessions`, because every path that creates one creates the other
  under the meta lock (`__init__`, `_get_session_lock`, `_get_bucket`), and every
  caller runs `_get_session_lock` first. So the branch is unreachable and no
  input distinguishes these mutants. (The `_get_session_lock` mutant that breaks
  this invariant is killed; see below.)
- `_fit_value` `_2` (`<` for `<=` on str): `truncate_text` returns its input
  unchanged when `len(utf8) <= max_bytes` (`core/truncator.py:49-50`), so at the
  exact boundary both branches return the same string object. Checked for all
  str lengths around the budget.
- `_fit_value` `_11` (`decode(errors=...)` without `"utf-8"`) and `_14`
  (`"UTF-8"`): the default codec is UTF-8; `"UTF-8"` is the same codec.
- `_fit_value` `_21` (`ensure_ascii=None`): `json.dumps` tests the flag only for
  truthiness; checked on empty, non-BMP, lone-surrogate, newline, and quote
  samples, where `ensure_ascii=None` and `False` agree.

**handlers.memory (2):** `_tool_agent_memory_search` `expand_parents` default
`None` (`_36`) and the call with the default dropped (`_38`): `bool(None) == False`,
so the result matches the original `False` default for every argument shape.

### Killable but unpinned (reason given)

**doctor, `_registered` `_9`** (`read_text(encoding=None)`): equivalent under a
UTF-8 locale (this environment, and Python 3.14 defaults on Linux); under a
non-UTF-8 locale a latin-1 config file decodes differently. Pinning it needs a
locale change in the test process, which is not done here.

**doctor, `_priors_smoke_detail` `_10`, `_27`** (`goal_context=None` / `"XXXX"`):
the goal is joined into the semantic search query, so a decoy document that
matches only the goal words could push the named document out of the top-k
results. Probes with decoy documents did not control the BM25/RRF ordering
(the named document stayed in the top `SEMANTIC_TOP_K = 2` results). Pinning it
needs a deterministic ranking fixture, not built here.

**doctor, `run()` `_77`, `_78`** (`Connection failed` branch): reached only if
`sqlite3.connect`, `quick_check` or `COUNT(*)` raises after `SQLiteStore()`
initialized. On-disk corruption probes gave a `quick_check` result (the
integrity branch, which is pinned) rather than an exception. Reaching the
branch needs a mocked `sqlite3` boundary, which the brief rules out.

**scratchpad, session-lock arguments** (`get`, `has`, `delete`, `export_dict`,
`set`, `clear`): now killed by the lock-blocking tests, so these are not
survivors in the final run. Noted only because `delete` is check-then-act and
the lock is the only thing protecting it.

### Reclassified: killed by the fresh-session lock test

- `_get_session_lock` `if sid not in self._sessions` -> `if sid in ...`
  (`scratchpad.py:37`, mutant `_5`). Previously listed as equivalent; that was
  wrong. On a fresh id the lock is created but the bucket is not, and the
  following `_get_bucket` call replaces the lock object. A holder of
  `session("x")` then no longer excludes a second thread's `set("x")`.
  Killed by `test_scratchpad_first_session_use_holds_the_same_lock`. The kill was
  verified by applying the mutant by hand in a scratch copy: the test fails
  under the mutant and passes on the unmutated code. Scratchpad after the fix:
  81/88 killed (92.0%).

### Killed in this round

Doctor: legacy `semantic_memories` (missing `embedding`), corrupt DB
(integrity failure, missing-column join, schema detail), priors neutral vs
non-neutral (recipe and semantic paths), registered client names, unopenable
store (error text truncated at 200 / 160 / 120 with a 200-byte path name),
llm-patcher and embeddings switches. Scratchpad: budget boundary for str, bytes
and dict/list (JSON preserved, ASCII escapes not counted, default-budget
mutants), session isolation, and session-lock blocking. Embedder: fallback
paths, cosine float32 exact value, pure-Python path, pack/unpack. Handlers:
envelopes for index, search (top-k clamp, filter, expansion, rank-4 clamp),
recipes (defaults, exact messages), `HandlerBase` root and store caching.

## Bugs

None found in production code. Current behaviours pinned but not part of any
contract (no xfail added):
- `embedder.unpack` raises `struct.error` for blobs whose length is not a
  multiple of 4.
- `embedder.cosine` on ragged inputs (pure-Python fallback) zips the dot product
  but takes each norm over the full vector: `1 / sqrt(1 + 25)` for
  `([1, 0], [1, 0, 5])`.

## Verification

Suite and static gate results, DB mtime and process checks: see the final report.
