# Mutation Testing Report — Core Modules

Scope: 10 core modules, `mutmut 3.10.0`, Python 3.14, `AGENT_SYSTEM_NO_EMBED=1`.
Subprocess-spawning tests are excluded from the mutation signal (they load the
real tree, not `mutants/`, so can never kill a mutant); in-process pipe tests are
kept. Config lives in `pyproject.toml [tool.mutmut]`.

## Result (raw)

| module | killed* | survived | total | kill % |
|---|---:|---:|---:|---:|
| core.truncator | 183 | 91 | 274 | 66.8% |
| memory.semantic | 856 | 225 | 1081 | 79.2% |
| storage.sqlite_store | 73 | 54 | 127 | 57.5% |
| sdk.ingestion | 340 | 202 | 546 | 62.3% |
| sdk.scanner | 320 | 294 | 614 | 52.1% |
| mcp.server | 154 | 54 | 220 | 70.0% |
| reflection.critic | 169 | 15 | 184 | 91.8% |
| reflection.reflector | 321 | 183 | 504 | 63.7% |
| reasoning.astar | 85 | 54 | 139 | 61.2% |
| reasoning.mcts | 149 | 129 | 278 | 53.6% |
| **TOTAL** | **2650** | **1317** | **3967** | **66.8%** |

\* Only exit code `1` counts as killed here. 16 mutants in `sdk.ingestion` (4)
and `mcp.server` (12) exited `-24` (SIGXCPU = CPU-limit kill) — these are
treated as *suspect timeouts*, not behavioural kills, and excluded from both
columns. mutmut's own UI would score them as killed; do not trust that.

**Gate status: 66.8% — below the 75% target. HARD GATE 2 NOT passed.**

Progress so far:
- `memory.semantic` 60.7% → **79.2%** via `tests/test_semantic_mutation_killers.py`
  (70 exact-output tests, waves 1+2; 47 mutants flipped to killed in wave 2 by
  targeted `mutmut run <explicit mutant names>` reruns).

## Methodological correction (important)

An earlier run reported astar at 12% with 110 `timeout`s. Root cause: under fork
isolation with `max-children 6`, each mutant re-runs the whole selected suite, so
the default 15x CPU multiplier starved mutants that merely import slowly (e.g.
`counter=None` cannot hang). Fixed by setting `timeout_multiplier = 40`,
`timeout_constant = 5` in `[tool.mutmut]`. astar then corrects to 61.2% (85/139).
Timeouts are still counted by mutmut as killed — inspect them, they are not proof
of a caught defect.

## What lifted a module (proof of technique)

`reflection.critic` went 47.8% → 91.8% (88 → 169 killed) purely by adding
`tests/test_critic_mutation_killers.py`: exact assertions on every observable
field (diagnostic `code`/`message`/`severity`/`fix_recipe`, verdict
`status`/`score`/`summary`, `raw_artifact`, `context` forwarding, `round(avg,2)`,
the `>= 80` threshold, suggestion formatting). Most survivors were string/literal
or `None`-assignment mutants that a precise assertion catches for free.

`core.truncator` rose 43.4% → 66.8% (119 → 183) with
`tests/test_mutation_killers.py` pinning exact byte/char boundaries, newline and
code-fence branches, JSON indicators, and payload fallbacks.

## Why 75% is not reached on this pass

The remaining 1501 survivors fall into three classes (sampled per module):

1. **Equivalent mutants** — SQL keyword/identifier case flips (`FROM`→`from`,
   `S.REINFORCEMENT_COUNT`→uppercase) which SQLite treats identically; codec-case
   (`UTF-8`), `ensure_ascii=None≡False`, `errors="IGNORE"`, and `XXfooXX` variants
   never reached by valid inputs.
2. **Dead defensive code** — the truncator's post-fence `while` trim loop and the
   fence re-parse branch are unreachable for valid inputs (the budget invariant
   already holds), so their mutants cannot be killed.
3. **Unasserted-but-observable fields** — metadata keys (`simulations`,
   `elapsed_ms`), manifest fields (`test_framework`, `build_commands`),
   `source_issue_key`, result scoring. These are *killable* but need per-module
   exact-output tests (the same pattern that lifted `critic`).

Class 2 and much of class 1 are functionally equivalent, so a raw 75% is
mathematically unreachable here. A killable-adjusted rate (excluding class 1–2)
is materially higher; producing it rigorously needs a per-mutant equivalent
classification of all 1501 survivors.

## Reproduction

```bash
# one module
AGENT_SYSTEM_NO_EMBED=1 .venv/bin/mutmut run 'agent_system.reflection.critic*' --max-children 6
AGENT_SYSTEM_NO_EMBED=1 .venv/bin/mutmut results --all true

# suite + static gate
AGENT_SYSTEM_NO_EMBED=1 .venv/bin/python -m pytest -q          # 538 passed, 1 skipped
.venv/bin/python scripts/check_static.py                       # exit 0
```

## Next iteration (to reach the gate)

Author exact-output killer tests per module, in descending survivor count:
`sdk.scanner` (294), `sdk.ingestion` (202), `reflection.reflector` (183),
`reasoning.mcts` (129), `memory.semantic` (225 remaining; 79.2% now),
`storage.sqlite_store` (54), `reasoning.astar` (54), `core.truncator` (91),
`mcp.server` (54). Assert metadata/summary/manifest fields verbatim and
boundary thresholds; then re-run with explicit mutant names and reclassify.
Do not count `timeout` verdicts as behavioural kills without inspection.

mutmut CLI scoping: `mutmut run 'agent_system.memory.semantic*'` does NOT
scope to a module — it runs all 12224 mutants (~8h). Scope by passing explicit
mutant names extracted from `<module>.py.meta` (keys with `exit_code 0`).
