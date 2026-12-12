# reflection.reflector mutation triage (round 4)

Scope: `agent_system/reflection/reflector.py`. mutmut 3.10 run restricted to this
module (`mutmut run "agent_system.reflection.reflector.*" --max-children 3`) in a
disposable copy. The committed mutmut config is unchanged. Killers:
`tests/test_reflector_killers_r4.py`.

Mutant ids are shown as `SelfReflector.<method>__mutmut_N` (the full mutmut name is
`agent_system.reflection.reflector.xǁSelfReflectorǁ<method>__mutmut_N`). Module
functions are shown as `<function>__mutmut_N`.

## Scores

| Measure | Killed | Total | Timeouts | Score |
|---|---|---|---|---|
| Baseline (committed tests, HEAD 402fd43) | 331 | 512 | 0 | 64.6% |
| After r4 killers, raw | 498 | 512 | 0 | 97.3% |
| After r4 killers, argued-equivalent excluded | 498 | 498 | 0 | 100% |

Survivors: 14 (all triaged below). Of these, 11 are provably equivalent,
2 are equivalent for the in-repo critics (pure functions of artifact and
context), and 1 is equivalent for identifier codes. The 14 survivors are
not killed because pinning their behaviour would encode assumptions the code
does not promise. No survivor is classed as "killable, not pinned". The two
critic-contract survivors are killable with a non-deterministic critic, which
is outside the contract.

Mutation gate: the full suite was not run, per the round brief. Only
`tests/test_reflector_killers_r4.py`, `tests/test_reflection.py` and
`tests/test_reflection_feedback.py` were run (81 passed). `scripts/check_static.py`
(ruff, mypy, compileall) passed.

## Triage table (survivors after r4)

| mutant id | mutation | class | reason |
|---|---|---|---|
| `_issue_key_from_report__mutmut_13` | sort key `0 if ERROR else 2` (was `else 1`) | equivalent | `sorted` uses only the relative order of keys. The two classes still sort as 0 < other, so the order is unchanged. |
| `SelfReflector._record_insight__mutmut_20` | `encode('UTF-8')` in the insight id | equivalent | `UTF-8` and `utf-8` are the same codec. The bytes and the SHA-256 digest are identical. |
| `SelfReflector._finalize__mutmut_9` | `and len(history) >= 1` (was `> 1`) | equivalent | With one report, `history[0]` is also `history[-1]`, so both branches pick the same report object. |
| `SelfReflector._reflect__mutmut_6` | `best_artifact = None` before the loop | equivalent | Iteration 1 always runs (`max_iterations >= 1`). `best_report is None` is true there, so `best_artifact` is set before any read. |
| `SelfReflector._reflect__mutmut_9` | `_better(candidate, None)` returns `False` (was `True`) | equivalent | `_better` is never called with `None`. Line 261 short-circuits on `best_report is None`. Line 320 runs only after iteration 1 has set `best_report`. The branch is unreachable. |
| `SelfReflector._reflect__mutmut_13` | `cand_score >= best_score` inside the `!=` branch | equivalent | That branch runs only when the scores differ, where `>` and `>=` give the same result. |
| `SelfReflector._reflect__mutmut_46` | non-regression reason `"XXXX"` | equivalent | `reason` is read only on the regressed path (`_rollback(reason, ...)`). For a non-regression it is discarded. |
| `SelfReflector._reflect__mutmut_67` | `range(1, max_iterations + 2)` | equivalent | The loop always exits by `break` at `iteration >= max_iterations` (line 298) before the range end is reached. No iteration past the bound can run. |
| `SelfReflector._reflect__mutmut_74` | `if best_report is None and _better(...)` (was `or`) | equivalent for in-repo critics | Differs only at iteration >= 2, where `_better(report, best)` is already `False`. The current artifact was compared as `next_report` in the previous step, so `best` is at least as good. The in-repo critics are pure functions of the artifact and its context, so the same artifact gets the same report. Killable with a non-deterministic critic (for example a second call returns a higher score for the same artifact). Not pinned, because that would encode critic determinism as a contract. |
| `SelfReflector._reflect__mutmut_84` | `if not history[0].is_passed or patched_any:` (was `and`) | equivalent | Reachable pass states: a pass at iteration 1 has `history[0]` passing and `patched_any` False, so both forms are False. A pass at iteration k >= 2 has `history[0]` failing and `patched_any` True, so both forms are True. |
| `SelfReflector._reflect__mutmut_112` | signature join `"XX|XX"` (was `"|"`) | equivalent for identifier codes | Signature equality is equality of the sorted code lists. Any injective join gives the same equality. The join changes the result only for a code that contains the separator, which the critics never emit. Latent, low severity: the join at reflector.py:282 is not injective for codes containing `"|"`. For example `"x:1|y"` and `["x","y"]` produce the same signature. Not pinned, because that would encode the collision as a contract. |
| `SelfReflector._reflect__mutmut_118` | `encode("UTF-8")` in the content hash | equivalent | Codec alias, same as `_record_insight__mutmut_20`. |
| `SelfReflector._reflect__mutmut_136` | `best if (best != current) or True else current` | equivalent | When `best == current`, both branches return the same value. Otherwise both return `best`. |
| `SelfReflector._reflect__mutmut_186` | `best_report = None` after an improving `next_report` | equivalent for in-repo critics | The next iteration re-evaluates the same artifact and sets `best_report` (line 261) before anything reads it. The in-repo critics are pure functions of the artifact and its context, so the re-evaluated report equals `next_report`. Killable with a non-deterministic critic (a re-evaluation returns a lower score). Not pinned, for the same reason as `_reflect__mutmut_74`. |

## Killed in r4 (were survivors at baseline)

167 baseline survivors are now killed. They fall into these groups.

- Insight and recipe text (`_build_insight`, `_record_recovery_recipe`): exact
  strings, the 5-diagnostic and 3-suggestion caps, the 3-diagnostic recipe cap,
  the 3072 and 4096 byte budgets, the `" -> "` and `", "` joins, the tag dedupe.
- Insight persistence (`_record_insight`): item id length (10 hex), category,
  metadata keys, and the clamp to `ContextBudget.INSIGHT_MAX_CHARS` (killed by
  lowering the budget with monkeypatch, which shows the clamp is not hard-coded).
- `_finalize` base-report choice: failure distils the last report, success after
  a patch distils the first failing report.
- `_reflect` tie-break (`_better`): equal score with fewer errors replaces best,
  equal errors keeps the earlier best, more errors never replaces best. The
  error counting uses ERROR severity exactly.
- Monotonic score guard: new `PYTHON_SYNTAX_ERROR` rolls back, existing syntax
  error is not a regression, exact rollback fields and message.
- Oscillation and signatures: oscillation returns best when current differs,
  content and diagnostics both in the signature. The content hash is pinned to
  12 hex chars by `test_oscillation_signature_width_is_twelve_hex_chars_current_behaviour`
  (mutant `_reflect__mutmut_119`, `[:13]`, killed: two artifacts with equal
  12-char SHA-256 prefixes, found by the evaluator, oscillate at iteration 2).
- Terminal results: exact messages for pass, unresolvable, max iteration, and
  rollback. Exact `iterations`, `history` length, `patched`, and `recipe_recorded`.
- `reflect_and_patch` forwards `context` to every evaluation.
- `_apply_fixes`: forbidden import, forbidden call (`eval`/`exec`/`breakpoint`,
  `builtins.` prefix, `getattr(builtins, '...')` lookup), missing return type
  (trailing spaces, indentation), bare except (column anchor, untrusted negative
  column, `column=None` fallback, lookalike text in comments), out-of-range lines,
  unknown codes not rewritten.

## Pinned as current behaviour (labelled in the test file)

These pins cover behaviour that is coded but not documented as a contract.
Each is labelled "CURRENT BEHAVIOUR" in `tests/test_reflector_killers_r4.py`.

- `test_issue_key_fallback_returns_first_ordered_code_current_behaviour`: when no
  ERROR carries a code, the first ordered diagnostic's code is returned, even when
  it is `""`.
- `test_finalize_without_history_has_no_insight_current_behaviour`: an empty
  history gives no insight and `recipe_recorded=False`.
- `test_same_artifact_with_different_diagnostics_is_not_oscillation_current_behaviour`:
  the state signature combines content and diagnostics.
- `test_bare_except_anchor_preserves_space_before_colon_current_behaviour`:
  a trusted column keeps `except :` spacing (`except Exception :`).
- `test_bare_except_column_zero_is_trusted_current_behaviour`: column 0 is a trusted anchor.
- `test_bare_except_negative_column_is_untrusted_and_falls_back`: a negative
  column falls back to the colon-only match (explicit in the code comment).
- `test_oscillation_signature_width_is_twelve_hex_chars_current_behaviour`: the
  signature uses a 12-char content hash, so 48-bit prefix collisions oscillate.

## Notes for the reviewer

- No production bug was found. No failing test was needed.
- `_issue_key_from_report` can return `""`, and `_record_recovery_recipe` would then
  record a recipe under key `""`. No critic in this repo emits an empty code, so
  this is not reachable through the current critics. It is pinned as current
  behaviour above, so it is visible if the contract is later tightened.
