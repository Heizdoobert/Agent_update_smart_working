# reflection.llm_patcher mutation triage (round 4)

Scope: `agent_system/reflection/llm_patcher.py`, mutmut 3.10 run restricted to the
module's 294 mutants (explicit names, since the `llm_patcher.*` glob filter was
unreliable) in a disposable copy. Committed mutmut config unchanged.
Killers: `tests/test_llm_patcher_killers_r4.py`. Production fix series: `889f0fd`,
`cff4748`, `47758ed` (see Production bugs and notes).

## Scores

Score = killed / (total - timeouts). The one hung mutant is `_assign_targets__mutmut_8`;
mutmut reports it as `suspicious` in the after run (CPU-limit timeout in the baseline).

| Measure | Killed | Total | Timeouts | Score |
|---|---|---|---|---|
| Baseline (HEAD 402fd43) | 191 | 294 | 1 | 65.2% |
| After r4 killers (HEAD f7b3210) | 279 | 294 | 1 | 95.2% |
| After `e75b9eb` (2 extra pins, see below) | not re-measured | | | |
| Final Evaluator run (HEAD 47758ed) | 285 | 295 | 1 | 96.9% (285/294, killed + survived) |

Final Evaluator run: 285 killed, 9 survived, 1 timeout, 285 + 9 + 1 = 295 mutants.
The score uses killed / (killed + survived), i.e. 285/294 = 96.9%. Scope note above says
294; that is the score denominator (the timeout is excluded), so the run total is 295.
Excluding the equivalent codec alias `__call____mutmut_69`, the score is 285/293 = 97.3%.
The 9 survivors are the 4 equivalent rows, the 4 killable-not-pinned rows, and
`__call____mutmut_69` (listed below as equivalent). The rows marked "killed by" are killed in the final run.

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
| `_assign_targets__mutmut_8` | (timeout class, hangs) | timeout | real infinite loop, not an equivalent mutant: hangs until the CPU limit; excluded from the score |
| `__call____mutmut_69` | `prompt.encode("UTF-8")` | equivalent | `UTF-8` is the same codec alias as `utf-8`. Surviving in the final run; excluded gives 285/293 = 97.3% |

Equivalence and "killable, not pinned" were argued from the code; for the
equivalent entries no distinguishing input was found (`calls`, `non_dotted_calls`
mutants), and the `_mutation_root_is_import` fallthrough is distinguished only
by a direct private-helper call.

## Survivor classes

- Equivalent (5): non-dotted counter forms, the `calls` guard, and the `UTF-8` codec alias `__call____mutmut_69`. Public behaviour is identical.
- Killable, not pinned (4): private helper fallthrough and scratch prefix. Low security value.
- Killed by the `e75b9eb` pins (6, two verified by hand): dotted-import root binding and constructor defaults.

## Production bugs and notes

Fix series (Evaluator sign-off: PASS-WITH-NOTES):

- `889f0fd`: parser `MemoryError` and `RecursionError` in candidate analysis are treated as unparseable.
- `cff4748`: whole-`_facts` guard; fail-closed root check (`_mutation_root_is_import`); `RecursionError` and `UnicodeDecodeError` on claude stdout decode; UTF-8 stdin for the claude CLI.
- `47758ed`: undecodable claude stdout is treated as non-JSON.

Detail on the first commit:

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
- Notes from the Evaluator:
  - The broad `try` in `_facts` also hides our own `ValueError` and `MemoryError`. Narrow it in a later round if needed.
  - Stdin is assumed UTF-8 for the claude CLI. This is not verified against the real binary, and is not run here (never run the real `claude` binary in tests).
  - Before the fix the reflect run did NOT crash, because `reflector.py` `_apply_fixes` catches `Exception`. Direct `ClaudePatcher` callers did get the exception.
- The `ValueError` branch in `_facts` is effectively dead on 3.14: null bytes
  raise `SyntaxError`. Left in place (harmless, documents intent).
- Observed, not pinned: an unchanged artifact with a trailing newline yields a
  stripped candidate that differs from the artifact, so `produced_candidate` is
  set to True. This over-flags in the safe direction and is not a security bug.
