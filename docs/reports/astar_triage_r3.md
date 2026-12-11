# reasoning.astar mutation triage (round 3)

Scope: `agent_system/reasoning/astar.py`, mutmut 3.10 run restricted to this
module (`mutmut run "agent_system.reasoning.astar.*"`) in a disposable copy.
Committed mutmut config unchanged. Killers: `tests/test_astar_oracle_killers.py`.

## Scores

| Measure | Killed | Total | Score |
|---|---|---|---|
| Baseline (committed tests, HEAD 518c6d2) | 85 | 139 | 61.2% |
| After r3 killers, raw | 127 | 139 | 91.4% |
| After r3 killers, equivalents excluded | 127 | 128 | 99.2% |

Survivors: 12. Eleven are equivalent (argued below). One is killable but not
pinned because it depends on undocumented tie-breaking.

Mutant ids are shown as `AStarPlanner.plan__mutmut_N` (the full mutmut name is
`agent_system.reasoning.astar.xǁAStarPlannerǁplan__mutmut_N`); the
`x__zero_heuristic__mutmut_1` id is shown as `_zero_heuristic__mutmut_1`.

## Triage table

| mutant id | mutation | class | reason |
|---|---|---|---|
| `_zero_heuristic__mutmut_1` | `_zero_heuristic` returns `1.0` instead of `0.0` | equivalent | The default heuristic is a constant. Every `f = g + h` shifts by the same 1.0, so the heap order is unchanged. Only the constant offset in `f` differs, and `f` is never reported. |
| `AStarPlanner.plan__mutmut_5` | `counter = 1` instead of `0` | equivalent | `counter` only breaks ties in the heap. Starting it at 1 shifts every value equally, so the relative order is the same. |
| `AStarPlanner.plan__mutmut_6` | `h_start = None` | equivalent | The start entry is the only element in the heap. It is popped before any push, so `None` is never compared with another `f`. |
| `AStarPlanner.plan__mutmut_15` | `best_cost` starts the start key at `1.0` instead of `0.0` | equivalent | The initial key is `initial_state.state_id` (`"start"` in the tests). Every successor id is produced by `StateNode` apply and has the form `state(...)`, so `"start"` is never a successor key. The only read of that key is the first pop, where `g = 0` and the prune test `0 > 1.0` and `0 > 0.0` are both false. |
| `AStarPlanner.plan__mutmut_40` | `ActionStep(..., status="PENDING")` line removed | equivalent | `ActionStep.status` defaults to `"PENDING"` in `core/contracts.py`, so the value is the same. |
| `AStarPlanner.plan__mutmut_79` | prune check uses `best_cost.get(None, inf)`, so stale entries are never pruned | equivalent | Entries for the same state share `h`, so the lower-`g` entry has the lower `f` and pops first. It expands and relaxes all children before any stale entry pops. A stale expansion can only generate children with `new_g` above the already-relaxed best, so the `new_g < best_cost` test rejects them all. Results and expansion counts are unchanged. |
| `AStarPlanner.plan__mutmut_80` | prune check `best_cost.get(id, None)` | equivalent | Every popped state id is already a key in `best_cost`: the start is set at init and each pushed successor is set at push time. The `None` default is never used, so the comparison never sees `None`. |
| `AStarPlanner.plan__mutmut_82` | prune check `best_cost.get(id, )` | equivalent | `get(id, )` is the same call as `get(id)`, so the default is `None`. As in mutant 80, that default is never used. |
| `AStarPlanner.plan__mutmut_85` | prune default `float("INF")` | equivalent | `float("INF") == math.inf`, so the value is identical to the original. |
| `AStarPlanner.plan__mutmut_119` | push default `float("INF")` | equivalent | Same as mutant 85. |
| `AStarPlanner.plan__mutmut_122` | `counter -= 1` instead of `+= 1` (push site) | killable, not pinned | Changes the order among equal-`f` entries, so it can change which of several equal-cost optimal paths is returned, and the expansion count. Tie-breaking is not documented in `astar.py`, so this test suite does not pin it. The tie fixture asserts only that the returned path is a valid optimal walk, which both orders satisfy. |
| `AStarPlanner.plan__mutmut_123` | `counter += 2` instead of `+= 1` | equivalent | The counter remains strictly increasing, so the relative order of entries is unchanged. |

## Killed by r3 tests (were survivors at baseline)

- `plan__mutmut_59`, `_60`: plan_id time arithmetic. Killed by the fake-clock
  test (`plan_id == "astar_plan_1000500"`).
- `plan__mutmut_68`, `_69`, `_76`, `_77`: elapsed scaling in rationale and
  metadata. Killed by the exact `500.0ms` rationale and `elapsed_ms`.
- `plan__mutmut_27`: elapsed sign. Killed by the fake clock.
- `plan__mutmut_112`: non-strict `<=` on the push check. Killed by the
  equal-cost revisit fixture (expansions 3 vs mutant 4).
- `plan__mutmut_113`: push check `best_cost.get(None, inf)`. Killed by the
  self-loop fixture (expansions 3 vs mutant 4).
- `plan__mutmut_86` (`continue` to `break` on stale entries): killed by the
  stale-frontier test (`S>B>A>G` must still be returned).
- `plan__mutmut_6` and `plan__mutmut_79` were survivors in an earlier pass; the
  current list keeps them as equivalent (above).

## Not pinned, by choice

- `plan__mutmut_122` (tie-break order): undocumented behaviour. Pinning it
  would lock in an implementation detail that the contract does not promise.
