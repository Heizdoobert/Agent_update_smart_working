# CLI memory and session mutation triage (round 5)

Scope: `agent_system/cli/commands/memory.py` (`cmd_memory`, `cmd_skill`) and
`agent_system/cli/commands/session.py` (`cmd_session`). mutmut 3.10 ran once per
module in a disposable copy (`mutmut run "agent_system.cli.commands.<module>.*" --max-children 3`).
Killers: `tests/test_cli_memory_killers_r5.py` and `tests/test_cli_session_killers_r5.py`.

## Scores

| Module | Before (brief) | mutmut after | Hand-verified after | Score |
|---|---|---|---|---|
| `commands.memory` | 0 / 153 (no-tests) | 147 killed, 6 survived, 0 timeouts | 150 killed, 3 equivalent | 150 / 153 = 98.0% |
| `commands.session` | 0 / 58 (no-tests) | 57 killed, 1 survived, 0 timeouts | 57 killed, 1 equivalent | 57 / 58 = 98.3% |

The "before" figures come from the round brief. No baseline run was made.
Equivalent survivors are excluded from the denominator only after the argument
below is checked. The "hand-verified" column counts the three memory mutants
killed by the extra tests in commit `50ec8f6`. Those were checked by applying
each mutant by hand to a scratch copy and running the two killer files. No
mutant was re-run singly through mutmut.

## Survivor table

| mutant | mutation | class | reason |
|---|---|---|---|
| `x_cmd_memory__mutmut_39` | `json.dumps(..., ensure_ascii=None)` (was `False`) | equivalent | `json.dumps` tests `ensure_ascii` for truthiness. `None` and `False` are both falsy, so the output is identical. Checked on non-ASCII, nested lists, U+2028 and `{}`: identical output. |
| `x_cmd_memory__mutmut_70` | same, in `recipe-get` | equivalent | Same argument as `_39`. |
| `x_cmd_skill__mutmut_44` | same, in `skill get` | equivalent | Same argument as `_39`. |
| `x_cmd_skill__mutmut_47` | `ensure_ascii` kwarg dropped (default `True`) | killed | `test_skill_get_emits_non_ascii_unescaped` (commit `50ec8f6`). Non-ASCII description and body are escaped under the mutant. Hand-verified. |
| `x_cmd_skill__mutmut_49` | `ensure_ascii=True` | killed | Same test as `_47`. Hand-verified. |
| `x_cmd_skill__mutmut_56` | `args.names.split(None)` (was `split(",")`) | killed | `test_skill_inject_splits_on_commas_without_spaces` (commit `50ec8f6`). Whitespace split turns `beta,alpha` into one name. Hand-verified. |
| `x_cmd_session__mutmut_27` | `ensure_ascii=None` in `session get` | equivalent | Same argument as `_39`. |

## Notes

- Every `ensure_ascii=None` survivor is an equivalent mutant (`None` is falsy, like `False`), not an untested behaviour. A test would only encode a truthiness detail.
- No production bugs found.
- `skill inject` splits on the comma character only. Whitespace inside names is stripped by `.strip()`, not by the split. The killer test covers names without spaces.
