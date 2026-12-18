# core.truncator mutation triage (round 3)

Scope: `agent_system/core/truncator.py`, mutmut 3 run restricted to this module
in a disposable copy (`source_paths` narrowed there only; committed config
unchanged). Killers: `tests/test_truncator_killers_r3.py`.

## Scores

| Measure | Killed | Total | Score |
|---|---|---|---|
| Baseline (committed tests) | 190 | 274 | 69.3% |
| After r3 killers, raw | 212 | 274 | 77.4% |
| After r3 killers, equivalents excluded | 212 | 212 | 100% |

Raw 90% is not reachable: 62 survivors are equivalent, so the ceiling on raw
score is 212/274 = 77.4%. The 90% target is only attainable on the
equivalents-excluded measure, which is 100%.

Survivor triage: 22 killable (killed by new exact-output tests), 62 equivalent.

Equivalence was argued per branch and corroborated by randomized differential
fuzzing (3000 inputs per mutant, original vs mutant output). Equivalent
mutants produced no output difference; killable mutants all did.

Correction to prior triage: "decode errors= variants cannot differ" and
"fallback literals for budget >= 2" are only partly true. Mutants that drop
`errors="ignore"` or use an invalid handler (`truncate_text` 75, 78, 79) raise
on a multibyte cut, and the scalar fallback `'0'` (`truncate_payload` 45)
changes exact output at budget 1-3. These are killed. Codec-spelling and
default-codec variants remain equivalent.

## Triage table

| mutant id | class | reason / killing test |
|---|---|---|
| `truncate_chars__mutmut_4` | equivalent | `max_chars<0` vs `<=0`: at 0 both paths return "" (suffix[:0] or text[:0]+suffix) |
| `truncate_chars__mutmut_8` | equivalent | `len(suffix)>max` vs `>=`: at equality text[:0]+suffix equals suffix[:max] |
| `truncate_json__mutmut_7` | equivalent | key case changed (`_TRUNCATED`), same byte length; candidate used only for size check |
| `truncate_json__mutmut_8` | killable | `len(data)+len(trimmed)` inflates omitted-count digits; candidate size changes at boundary / test: `test_list_candidate_exactly_at_budget_is_kept` |
| `truncate_json__mutmut_10` | killable | `>=` instead of `>` on candidate size: candidate exactly at budget must be kept / test: `test_list_candidate_exactly_at_budget_is_kept` |
| `truncate_json__mutmut_13` | equivalent | `len(trimmed)<=len(data)` vs `<`: trimmed is always < len(data) on this path, so both true |
| `truncate_json__mutmut_19` | equivalent | `_json_bytes(None)>budget` pops everything for budget<4; the real indicator never fits below 27 bytes, so both return [] |
| `truncate_json__mutmut_21` | killable | `>=` in pop loop: indicator exactly at budget must not be popped / test: `test_list_candidate_exactly_at_budget_is_kept` |
| `truncate_json__mutmut_22` | equivalent | `_json_bytes(None)<=budget`: loop postcondition already guarantees trimmed+indicator fits (or trimmed empty -> final [] check) |
| `truncate_json__mutmut_26` | equivalent | final size check on trimmed: trimmed is [] or already fits, so the `return []` outcome is identical |
| `truncate_json__mutmut_36` | killable | `>=` in dict candidate check: candidate exactly at budget must be kept / test: `test_dict_candidate_exactly_at_budget_is_kept` |
| `truncate_json__mutmut_40` | killable | budget subtracts `None` size (4) instead of trimmed size: nested sub budget wrong / test: `test_nested_sub_truncation_budget_excludes_prior_keys` |
| `truncate_json__mutmut_41` | killable | budget off by one (-33): nested sub-truncation output changes / test: `test_nested_list_sub_truncation_uses_full_budget` |
| `truncate_json__mutmut_42` | killable | `budget >= 64` recurses when budget is exactly 64 / test: `test_nested_budget_exactly_64_is_not_recursed` |
| `truncate_json__mutmut_43` | killable | `budget > 65` skips recursion when budget is exactly 65 / test: `test_nested_list_sub_truncation_uses_full_budget` |
| `truncate_json__mutmut_44` | killable | sub-truncation replaced by None: stored value differs / test: `test_nested_list_sub_truncation_uses_full_budget` |
| `truncate_json__mutmut_45` | killable | recursion called on None: stored value differs / test: `test_nested_list_sub_truncation_uses_full_budget` |
| `truncate_json__mutmut_49` | killable | candidate check uses size with None: long key lets oversized nested sub be stored / test: `test_long_key_nested_sub_must_fit_whole_candidate` |
| `truncate_json__mutmut_50` | killable | `_json_bytes(None) <= max` always true: oversized nested sub stored (long key) / test: `test_long_key_nested_sub_must_fit_whole_candidate` |
| `truncate_json__mutmut_51` | killable | `<` instead of `<=` on candidate with exact-budget sub: nested sub dropped / test: `test_dict_candidate_size_boundary_uses_exact_omitted_count` |
| `truncate_json__mutmut_52` | killable | nested sub stored as None in trimmed_dict / test: `test_nested_list_sub_truncation_uses_full_budget` |
| `truncate_json__mutmut_58` | killable | `omitted >= 0` adds `_omitted: 0 keys` when nothing was omitted / test: `test_nested_list_sub_truncation_uses_full_budget` |
| `truncate_json__mutmut_66` | equivalent | `len>=1`: keys_to_remove is empty at len 1 (only _omitted), same break |
| `truncate_json__mutmut_67` | killable | pop loop stops at len>2: oversized dict with one key kept instead of degraded / test: `test_dict_candidate_exactly_at_budget_is_kept` |
| `truncate_json__mutmut_73` | equivalent | `return` in `if not keys_to_remove` is unreachable: loop needs len>1 so a non-_omitted key exists |
| `truncate_payload__mutmut_4` | equivalent | `ensure_ascii=None` is falsy, identical to False in json.dumps |
| `truncate_payload__mutmut_12` | killable | `<` instead of `<=`: JSON text exactly at budget re-serialized (spacing changes size) -> '{}' / test: `test_json_text_exactly_at_budget_is_returned_verbatim` |
| `truncate_payload__mutmut_17` | equivalent | `is_json=None` only in except branch; read only by truthiness |
| `truncate_payload__mutmut_19` | equivalent | `parsed=""` only in except branch; parsed is read only when is_json is true |
| `truncate_payload__mutmut_27` | equivalent | `ensure_ascii=None` is falsy, identical to False in json.dumps |
| `truncate_payload__mutmut_33` | equivalent | dead: dict/list fallbacks run only if truncate_json returned >budget bytes, which its postcondition forbids |
| `truncate_payload__mutmut_34` | equivalent | dead: dict/list fallbacks run only if truncate_json returned >budget bytes, which its postcondition forbids |
| `truncate_payload__mutmut_35` | equivalent | dead: dict/list fallbacks run only if truncate_json returned >budget bytes, which its postcondition forbids |
| `truncate_payload__mutmut_37` | equivalent | dead: dict/list fallbacks run only if truncate_json returned >budget bytes, which its postcondition forbids |
| `truncate_payload__mutmut_38` | equivalent | dead: dict/list fallbacks run only if truncate_json returned >budget bytes, which its postcondition forbids |
| `truncate_payload__mutmut_39` | equivalent | dead: dict/list fallbacks run only if truncate_json returned >budget bytes, which its postcondition forbids |
| `truncate_payload__mutmut_45` | killable | scalar fallback literal '0' mutated: at budget 1 original returns '0' (mutant ''); at budget 2-3 mutant returns '{}' instead of '0'. Contract-equivalent (both valid JSON within budget) but exact output differs / test: `test_scalar_fallback_literal_is_zero_for_one_byte_budget` |
| `truncate_payload__mutmut_46` | equivalent | dead: '{}' fallback reached only when budget<1, where 2-byte literal never fits either |
| `truncate_payload__mutmut_48` | equivalent | dead: trailing return needs budget<2 (guarded) or a fallback that always fits for budget>=2 |
| `truncate_payload__mutmut_49` | equivalent | dead: trailing return needs budget<2 (guarded) or a fallback that always fits for budget>=2 |
| `truncate_payload__mutmut_50` | equivalent | dead: trailing return needs budget<2 (guarded) or a fallback that always fits for budget>=2 |
| `truncate_payload__mutmut_51` | equivalent | dead: trailing return needs budget<2 (guarded) or a fallback that always fits for budget>=2 |
| `truncate_payload__mutmut_52` | equivalent | dead: trailing return needs budget<2 (guarded) or a fallback that always fits for budget>=2 |
| `truncate_payload__mutmut_53` | equivalent | dead: trailing return needs budget<2 (guarded) or a fallback that always fits for budget>=2 |
| `truncate_text__mutmut_6` | equivalent | codec spelling: "UTF-8" and "utf-8" are the same codec |
| `truncate_text__mutmut_11` | equivalent | codec spelling: "UTF-8" and "utf-8" are the same codec |
| `truncate_text__mutmut_12` | equivalent | `len(suffix)>=budget` vs `>`: both paths return the suffix unchanged when suffix==budget |
| `truncate_text__mutmut_16` | equivalent | `decode(errors=...)` without codec: default codec is utf-8, identical call |
| `truncate_text__mutmut_19` | equivalent | codec spelling: "UTF-8" and "utf-8" are the same codec |
| `truncate_text__mutmut_24` | equivalent | dead: suffix-path `while` never entered; decoded prefix of <=budget bytes is always <=budget |
| `truncate_text__mutmut_25` | equivalent | dead: suffix-path `while` never entered; decoded prefix of <=budget bytes is always <=budget |
| `truncate_text__mutmut_26` | equivalent | dead: suffix-path `while` never entered; decoded prefix of <=budget bytes is always <=budget |
| `truncate_text__mutmut_32` | equivalent | `decode(errors=...)` without codec: default codec is utf-8, identical call |
| `truncate_text__mutmut_35` | equivalent | codec spelling: "UTF-8" and "utf-8" are the same codec |
| `truncate_text__mutmut_44` | equivalent | `!= +1` sentinel: rfind can return 1 only when len<=1.43, so the threshold already fails |
| `truncate_text__mutmut_45` | equivalent | `!= -2` sentinel: rfind never returns -2; -1 already fails `>= 0.7*len` |
| `truncate_text__mutmut_59` | equivalent | codec spelling: "UTF-8" and "utf-8" are the same codec |
| `truncate_text__mutmut_74` | equivalent | `decode(errors=...)` without codec: default codec is utf-8, identical call |
| `truncate_text__mutmut_75` | killable | `decode("utf-8", )` drops errors="ignore"; multibyte cut in fence path raises UnicodeDecodeError / test: `test_fence_marker_path_cuts_multibyte_char_without_raising` |
| `truncate_text__mutmut_77` | equivalent | codec spelling: "UTF-8" and "utf-8" are the same codec |
| `truncate_text__mutmut_78` | killable | invalid error handler name; fence-path multibyte cut raises LookupError / test: `test_fence_marker_path_cuts_multibyte_char_without_raising` |
| `truncate_text__mutmut_79` | killable | `errors="IGNORE"` (wrong case) is an unknown handler; LookupError on same cut / test: `test_fence_marker_path_cuts_multibyte_char_without_raising` |
| `truncate_text__mutmut_86` | equivalent | `!= +1` sentinel: rfind can return 1 only when len<=1.43, so the threshold already fails |
| `truncate_text__mutmut_87` | equivalent | `!= -2` sentinel: rfind never returns -2; -1 already fails `>= 0.7*len` |
| `truncate_text__mutmut_88` | killable | `>` instead of `>=` at 70%: newline exactly at 0.7*len must be trimmed (fence path) / test: `test_fence_path_newline_break_at_exactly_70_percent_is_taken` |
| `truncate_text__mutmut_101` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_102` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_103` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_104` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_105` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_106` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_107` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_108` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_109` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_110` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_111` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_112` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_113` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_114` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_115` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_116` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_117` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_118` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |
| `truncate_text__mutmut_119` | equivalent | dead: degraded-path `while len(result)>budget` never entered; result<=budget by construction (fence path adds exactly marker+suffix) |

Note on the dead-code claims: the degraded-path `while` in `truncate_text` and
the suffix-path `while` are unreachable because every construction path
produces output of at most `max_bytes` bytes. The dict/list fallbacks in
`truncate_payload` are unreachable because `truncate_json` postcondition is
<= budget for dict and list inputs.
