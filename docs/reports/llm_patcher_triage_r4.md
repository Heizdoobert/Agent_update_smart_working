# reflection.llm_patcher mutation triage (round 4)

Scope: `agent_system/reflection/llm_patcher.py`, mutmut 3.10 run restricted to the
module's 294 mutants (explicit names, since the `llm_patcher.*` glob filter was
unreliable) in a disposable copy. Committed mutmut config unchanged.
Killers: `tests/test_llm_patcher_killers_r4.py`. Production fix: `889f0fd`.

## Scores

Score = killed / (total - timeouts). The one hung mutant is `_assign_targets__mutmut_8`;
mutmut reports it as `suspicious` in the after run (CPU-limit timeout in the baseline).

| Measure | Killed | Total | Timeouts | Score |
|---|---|---|---|---|
| Baseline (HEAD 402fd43) | 191 | 294 | 1 | 65.2% |
| After r4 killers (HEAD f7b3210) | 279 | 294 | 1 | 95.2% |
| After `e75b9eb` (2 extra pins, see below) | not re-measured | | | |

Survivors in the after run: 14 (plus the 1 timeout). 

## Survivor table

| mutant id | mutation | class | reason |
|---|---|---|---|
| `_facts__mutmut_8` | `alias.name.split(".")[0]` -> `split(None)[0]` | killed by `e75b9eb` | `test_dotted_import_binds_only_its_root_name`; mutant checked by hand, test fails on it |
| `_facts__mutmut_9` | `split(".")` -> `split("XX.XX")` | killed by `e75b9eb` (expected) | same binding error as above; same test, not run separately |
| `_facts__mutmut_25` | `non_dotted_calls += 1` -> `= 1` | equivalent | only truthiness is read (`if after.non_dotted_calls`); any non-dotted call yields a nonzero value in both forms |
| `_facts__mutmut_26` | `+= 1` -> `-= 1` | equivalent | counter goes 0 -> -1 -> -2 ..., never returns to 0, so truthiness is the same |
| `_facts__mutmut_27` | `+= 1` -> `+= 2` | equivalent | counter goes 0 -> 2 -> 4 ..., never 0 again; same truthiness |
| `_mutation_root_is_import__mutmut_12` | final `return False` -> `return True` | killable, not pinned | unreachable from `_accept`: target always comes from the same `_assign_targets` walk. A direct call with a target absent from the source (e.g. `_mutation_root_is_import("x = 1", "bogus", set())`) would kill it; private helper, not pinned |
| `__init____mutmut_1` | default `model="haiku"` -> `"XXhaikuXX"` | killed by `e75b9eb` (expected) | `test_class_constructor_defaults_are_pinned` (`ClaudePatcher()` directly; the old tests used `claude_patcher()`, which passes the values explicitly) |
| `__init____mutmut_2` | `"haiku"` -> `"HAIKU"` | killed by `e75b9eb` (expected) | same test |
| `__init____mutmut_3` | `max_usd=0.20` -> `1.2` | killed by `e75b9eb` | same test; mutant checked by hand, test fails on it |
| `__init____mutmut_4` | `timeout=120` -> `121` | killed by `e75b9eb` (expected) | same test |
| `__call____mutmut_11` | `self.calls += 1` -> `= 1` | equivalent | the line is reached only after `if self.calls >= 1: return`, so `calls` is 0 there and `0 + 1 == 1` |
| `__call____mutmut_27` | `prefix="llm-patch-"` -> `prefix=None` | killable, not pinned | scratch dir name is cosmetic; observable only as the child's cwd basename in the fake's record. Not a security property |
| `__call____mutmut_28` | prefix -> `"XXllm-patch-XX"` | killable, not pinned | same as above |
| `__call____mutmut_29` | prefix -> `"LLM-PATCH-"` | killable, not pinned | same as above |
| `_assign_targets__mutmut_8` | (timeout class, hangs) | timeout | not a survivor: hangs until the CPU limit; excluded from the score |

Equivalence and "killable, not pinned" were argued from the code; for the
equivalent entries no distinguishing input was found (`calls`, `non_dotted_calls`
mutants), and the `_mutation_root_is_import` fallthrough is distinguished only
by a direct private-helper call.

## Survivor classes

- Equivalent (4): non-dotted counter forms and the `calls` guard. Public behaviour is identical.
- Killable, not pinned (4): private helper fallthrough and scratch prefix. Low security value.
- Killed by the `e75b9eb` pins (6, two verified by hand): dotted-import root binding and constructor defaults.

## Production bugs and notes

- `889f0fd`: `_facts` let `MemoryError` and `RecursionError` escape on
  100k-character candidates (Python 3.14 `ast.parse` overflow). Direct
  `ClaudePatcher` callers got the exception. A reflect run did not crash:
  `reflector.py` `_apply_fixes` catches `Exception` around the custom patcher.
  The `889f0fd` commit message says the run crashed; that is wrong. The
  correction is in the follow-up commit body (history not rewritten).
- Follow-up fix: the same class in the other analysis paths. `_facts` now
  covers the whole analysis (`ast.dump` and recursive `_dotted` raise
  RecursionError on deep call chains, e.g. `"x = a" + "()" * 3000`).
  `_mutation_root_is_import` fails closed on unanalysable source. The
  `json.loads` of claude stdout also catches RecursionError (deep nesting).
- The `ValueError` branch in `_facts` is effectively dead on 3.14: null bytes
  raise `SyntaxError`. Left in place (harmless, documents intent).
- Observed, not pinned: an unchanged artifact with a trailing newline yields a
  stripped candidate that differs from the artifact, so `produced_candidate` is
  set to True. This over-flags in the safe direction and is not a security bug.
