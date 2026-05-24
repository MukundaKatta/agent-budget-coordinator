"""agent-budget-coordinator - compose multiple budget caps into one decision point.

Agents typically need more than one cap: a dollar cap, a wall-clock deadline,
a call-count limit, and a token total. Today those live in separate libraries
and the agent has to wire each one. This package gives you a single
`Coordinator` that holds N `Constraint` instances and trips on the first one
that breaches.

    from agent_budget_coordinator import Coordinator, Constraint, BudgetExceededError

    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=5.00))
    c.add(Constraint.time_seconds(max_total=300))
    c.add(Constraint.call_count(max_total=100))
    c.add(Constraint.tokens(max_total=200_000))

    # Before a call:
    c.check()  # raises BudgetExceededError(constraint_name, current, limit) on first trip

    # After a call:
    c.record(cost_usd=0.12, tokens=4500)

    # Atomic introspection:
    s = c.snapshot()
    s.spent       # {"cost_usd": 0.12, "tokens": 4500, ...}
    s.remaining   # {"cost_usd": 4.88, "tokens": 195500, ...}
    s.tripped     # None or the name of the first tripped constraint

Sibling to `token-budget-py`, `llm-cost-cap`, `agent-deadline`, and
`llm-rate-limit-bucket`.
"""

from agent_budget_coordinator.coordinator import (
    BudgetExceededError,
    Constraint,
    Coordinator,
    OnTripCallback,
    Snapshot,
)

__version__ = "0.1.0"

__all__ = [
    "BudgetExceededError",
    "Constraint",
    "Coordinator",
    "OnTripCallback",
    "Snapshot",
    "__version__",
]
