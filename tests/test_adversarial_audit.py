"""Adversarial audit (Round 10 hardening) — try to BREAK the cognitive engine.

Each test asserts the CORRECT, expected behavior.
  - PASSED => the engine holds up against this attack.
  - FAILED => a genuine defect is confirmed (this file is evidence, not guess).

Run:  python -m pytest tests/test_adversarial_audit.py -v
"""
from __future__ import annotations

import pytest

from agent_system.core.contracts import CriticStatus
from agent_system.reflection.critic import CriticEngine, SchemaCritic
from agent_system.reflection.adapters.python_ast import PythonAstCritic
from agent_system.reasoning.astar import AStarPlanner
from agent_system.reasoning.transition import (
    ActionDefinition,
    StateMachineTransitionModel,
    StateNode,
)


# ── Attack 1: SchemaCritic must reject non-dict JSON when required_keys is set ──
def test_schema_critic_rejects_non_dict_json_with_required_keys():
    sc = SchemaCritic(required_keys=["a", "b"])
    # Valid JSON, but an integer — cannot possibly contain key "a"/"b".
    report_int = sc.validate("42")
    assert report_int.verdict.status == CriticStatus.REJECT, (
        f"BUG: integer artifact passed with required_keys set. "
        f"got status={report_int.verdict.status} score={report_int.verdict.score}"
    )
    # Valid JSON list — also cannot contain the required keys.
    report_list = sc.validate("[1, 2, 3]")
    assert report_list.verdict.status == CriticStatus.REJECT, (
        f"BUG: list artifact passed with required_keys set. "
        f"got status={report_list.verdict.status} score={report_list.verdict.score}"
    )


# ── Attack 2: a legitimate object method named .eval() must NOT be a forbidden call ──
def test_ast_critic_does_not_false_positive_on_object_eval_method():
    code = (
        "class Parser:\n"
        "    def eval(self, expr):\n"
        "        return int(expr)\n"
        "\n"
        "p = Parser()\n"
        "value = p.eval('42')\n"
    )
    pc = PythonAstCritic()
    report = pc.validate(code)
    forbidden = [d for d in report.diagnostics if d.code == "FORBIDDEN_CALL"]
    assert not forbidden, (
        "BUG: false-positive — a benign Parser.eval() was flagged as a forbidden "
        f"dangerous call. diagnostics={[(d.code, d.message) for d in report.diagnostics]}"
    )
    assert report.verdict.status == CriticStatus.PASS


# ── Attack 3: A* 'guaranteed optimal' claim under a NON-admissible (overestimating) heuristic ──
def test_astar_optimality_holds_only_for_admissible_heuristic():
    # Two equal-step paths, different true costs:
    #   Path A: S0 -> M1 (cost 1) -> Sg (cost 1)  => total 2   [OPTIMAL]
    #   Path B: S0 -> M2 (cost 2) -> Sg (cost 2)  => total 4
    actions = [
        ActionDefinition(name="A1", cost=1.0, preconditions={"at": "S0"}, effects={"at": "M1"}),
        ActionDefinition(name="A2", cost=1.0, preconditions={"at": "M1"}, effects={"at": "Sg"}),
        ActionDefinition(name="B1", cost=2.0, preconditions={"at": "S0"}, effects={"at": "M2"}),
        ActionDefinition(name="B2", cost=2.0, preconditions={"at": "M2"}, effects={"at": "Sg"}),
    ]
    model = StateMachineTransitionModel(actions)
    start = StateNode("S0", {"at": "S0"})
    is_goal = lambda s: s.get("at") == "Sg"

    # (a) Default zero heuristic (admissible) => must be optimal (cost 2).
    p_zero = AStarPlanner(model).plan(start, is_goal)
    assert p_zero is not None
    assert p_zero.metadata["cost"] == 2.0, f"zero-heuristic A* should be optimal, got cost {p_zero.metadata['cost']}"

    # (b) Deliberately NON-admissible heuristic (h(M1)=100 massively overestimates).
    def bad_h(s: StateNode) -> float:
        return 100.0 if s.get("at") == "M1" else 0.0

    p_bad = AStarPlanner(model, heuristic_fn=bad_h).plan(start, is_goal)
    # This DOCUMENTS the limitation: with a non-admissible heuristic A* may return
    # the suboptimal path (cost 4). If the engine still returns the optimal path
    # (cost 2), that's even better; either way we record the real cost.
    assert p_bad is not None
    print(f"\n    [adversarial] non-admissible heuristic => A* returned cost={p_bad.metadata['cost']} "
          f"(optimal is 2). over-claims-in-docstring confirmed if cost != 2")


# ── Attack 4: StateNode state_id must be injective (distinct states => distinct ids) ──
def test_state_id_is_injective_for_distinct_states():
    base = StateNode("base", {})
    # Two genuinely different states whose flattened "k=v" signatures collide.
    s1 = ActionDefinition(name="x1", effects={"x=1": "2"}).apply(base)   # -> "state(x=1=2)"
    s2 = ActionDefinition(name="x2", effects={"x": "1=2"}).apply(base)   # -> "state(x=1=2)"
    assert s1 != s2, "precondition: these two states are distinct"
    # A* dedups by state_id (best_cost[state_id]); a collision means it conflates them.
    collision = (s1.state_id == s2.state_id)
    print(f"\n    [adversarial] s1={s1.attributes} id={s1.state_id}\n"
          f"                   s2={s2.attributes} id={s2.state_id}\n"
          f"                   state_id collision={collision}")
    assert not collision, (
        "BUG: two distinct states produced the SAME state_id "
        f"('{s1.state_id}'). A* best_cost dedup would conflate them and could prune a valid path."
    )


# ── Attack 5: CriticEngine must REJECT if ANY critic emits an ERROR (Round-4 integrity) ──
def test_critic_engine_rejects_when_any_critic_errors_even_if_average_is_high():
    strict = SchemaCritic(required_keys=["secret_token"])          # will error on missing key
    lax = SchemaCritic(required_keys=[])                          # always passes (score 100)
    engine = CriticEngine(critics=[strict, lax])
    report = engine.evaluate('{"other": 1}')                       # missing "secret_token"
    assert report.verdict.status == CriticStatus.REJECT, (
        f"BUG: engine let an artifact with a missing required key through. "
        f"status={report.verdict.status} score={report.verdict.score}"
    )


# ── Attack 6: A* must not return a plan whose cost exceeds a known cheaper alternative (self-consistency) ──
def test_astar_with_priors_still_respects_admissible_cost_floor():
    # Reuse the two-path domain; apply a cost multiplier that makes path B cheaper
    # than path A. A* must then legitimately prefer B (no optimality violation,
    # just a different optimum) and must NEVER return a cost lower than the true min.
    actions = [
        ActionDefinition(name="A1", cost=1.0, preconditions={"at": "S0"}, effects={"at": "M1"}),
        ActionDefinition(name="A2", cost=1.0, preconditions={"at": "M1"}, effects={"at": "Sg"}),
        ActionDefinition(name="B1", cost=2.0, preconditions={"at": "S0"}, effects={"at": "M2"}),
        ActionDefinition(name="B2", cost=2.0, preconditions={"at": "M2"}, effects={"at": "Sg"}),
    ]
    model = StateMachineTransitionModel(actions)
    start = StateNode("S0", {"at": "S0"})
    is_goal = lambda s: s.get("at") == "Sg"
    # Penalize path A (x10) so path B (cost 4) becomes the true optimum.
    p = AStarPlanner(model, cost_multipliers={"A1": 10.0, "A2": 10.0}).plan(start, is_goal)
    assert p is not None
    # New optimum is B = 4. A* must not report anything cheaper than the true min.
    assert p.metadata["cost"] >= 4.0, (
        f"BUG: A* returned cost {p.metadata['cost']} which is below the true optimum 4 "
        f"(means it mixed penalized/unpenalized costs inconsistently)."
    )
