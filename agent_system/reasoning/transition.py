"""State and Transition models for planning and reasoning."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any


def _make_hashable(val: Any) -> Any:
    if isinstance(val, dict):
        return tuple(sorted((k, _make_hashable(v)) for k, v in val.items()))
    if isinstance(val, (list, set, tuple)):
        return tuple(_make_hashable(x) for x in val)
    try:
        hash(val)
        return val
    except TypeError:
        return repr(val)


@dataclass(frozen=True)
class StateNode:
    """Immutable state representation for search algorithms."""
    state_id: str
    attributes: dict[str, Any] = field(default_factory=dict)
    is_terminal: bool = False

    def get(self, key: str, default: Any = None) -> Any:
        return self.attributes.get(key, default)

    def __hash__(self) -> int:
        attr_items = tuple(
            sorted((k, _make_hashable(v)) for k, v in self.attributes.items())
        )
        return hash((self.state_id, attr_items, self.is_terminal))

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, StateNode):
            return False
        return (
            self.state_id == other.state_id
            and self.attributes == other.attributes
            and self.is_terminal == other.is_terminal
        )


@dataclass
class ActionDefinition:
    """Action definition with preconditions, effects, and execution cost."""
    name: str
    cost: float = 1.0
    preconditions: dict[str, Any] = field(default_factory=dict)
    effects: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def is_applicable(self, state: StateNode) -> bool:
        """Check if action preconditions are met by current state attributes."""
        return all(state.get(k) == v for k, v in self.preconditions.items())

    def apply(self, state: StateNode) -> StateNode:
        """Apply action effects to produce new state."""
        new_attrs = dict(state.attributes)
        new_attrs.update(self.effects)
        # Unique, collision-free deterministic state id. The old implementation
        # flattened to ",".join(f"{k}={v}"), which is NOT injective: distinct
        # states {"x=1":"2"} and {"x":"1=2"} both yielded "state(x=1=2)", so A*'s
        # best_cost[state_id] dedup conflated them and could prune a valid path.
        # repr() of a tuple of (key, value) pairs is injective, so distinct
        # attribute dicts always map to distinct ids (deterministic within a run).
        attr_sig = repr(tuple(sorted(new_attrs.items())))
        return StateNode(
            state_id=f"state({attr_sig})",
            attributes=new_attrs,
            is_terminal=False,
        )


class StateMachineTransitionModel:
    """Domain-agnostic transition model for discrete state-space planning."""

    def __init__(self, actions: list[ActionDefinition]) -> None:
        self.actions = actions

    def get_available_actions(self, state: StateNode) -> list[ActionDefinition]:
        """Return actions whose preconditions are satisfied."""
        return [a for a in self.actions if a.is_applicable(state)]

    def step(
        self, state: StateNode, action: ActionDefinition
    ) -> tuple[StateNode, float, bool, dict[str, Any]]:
        """Transition state by applying action. Reward is negative of cost."""
        next_state = action.apply(state)
        cost = action.cost
        reward = -cost
        return next_state, reward, next_state.is_terminal, {}


if TYPE_CHECKING:
    from agent_system.core.contracts import ActionSpace, TransitionModel

    def _static_conformance(model: StateMachineTransitionModel) -> None:
        # Type-only check (never executed): mypy fails here if the concrete model
        # drifts from the core ActionSpace / TransitionModel protocols.
        _space: ActionSpace = model
        _transition: TransitionModel = model


def goal_predicate(goal_key: str, goal_val: Any) -> Callable[[StateNode], bool]:
    """Build a goal test: True when ``state[goal_key] == goal_val``."""

    def is_goal(state: StateNode) -> bool:
        return bool(state.get(goal_key) == goal_val)

    return is_goal
