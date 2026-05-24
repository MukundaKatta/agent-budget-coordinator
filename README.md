# agent-budget-coordinator

[![PyPI](https://img.shields.io/pypi/v/agent-budget-coordinator.svg)](https://pypi.org/project/agent-budget-coordinator/)
[![Python](https://img.shields.io/pypi/pyversions/agent-budget-coordinator.svg)](https://pypi.org/project/agent-budget-coordinator/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**Compose multiple budget caps into one decision point. First-to-trip wins. Thread-safe. Zero runtime deps.**

Agents almost always need more than one cap. A dollar cap on the run. A wall-clock deadline. A maximum number of LLM calls. A token total across the whole loop. Today those live in separate libraries, and the agent has to wire each one by hand.

`agent-budget-coordinator` gives you a single `Coordinator` that holds N `Constraint` instances. Before each step the agent calls `coord.check()` and gets either an `ok` or a `BudgetExceededError` naming the first constraint that breached, in registration order. After each step the agent calls `coord.record(...)` to add to the running totals.

## Install

```bash
pip install agent-budget-coordinator
```

## Use

```python
from agent_budget_coordinator import Coordinator, Constraint, BudgetExceededError

c = Coordinator()
c.add(Constraint.cost_usd(max_total=5.00))
c.add(Constraint.time_seconds(max_total=300))
c.add(Constraint.call_count(max_total=100))
c.add(Constraint.tokens(max_total=200_000))

for prompt in prompts:
    try:
        c.check()
    except BudgetExceededError as e:
        print(f"stop: {e.constraint_name} hit {e.current:.4g} / {e.limit:.4g}")
        break

    result = call_llm(prompt)
    c.record(cost_usd=result.cost_usd, tokens=result.usage.total_tokens)
```

Every `record()` call auto-increments the `call_count` axis, even a bare `c.record()`. Time accumulates on its own via the monotonic clock that started when you constructed the coordinator.

## Custom field

For axes the built-in factories don't cover (image pixels, audio seconds, tool invocations), use `Constraint.custom`:

```python
c.add(Constraint.custom(name="image_pixels", max_total=10_000_000, field="pixels"))

c.record(pixels=4096 * 4096)  # contributes to image_pixels
c.record(cost_usd=0.10)        # does not (no pixels kwarg passed)
```

The `name` is what `BudgetExceededError.constraint_name` and `Snapshot` use; the `field` selects which `record()` kwarg gets summed.

## Snapshot

```python
s = c.snapshot()
s.spent         # {"cost_usd": 0.12, "tokens": 4500, "call_count": 1, "time_seconds": 12.7}
s.remaining     # {"cost_usd": 4.88, "tokens": 195500, "call_count": 99, "time_seconds": 287.3}
s.tripped       # None, or the name of the first tripped constraint
s.elapsed_seconds  # 12.7
s.call_count    # 1
s.limits        # {"cost_usd": 5.0, ...}
```

`Snapshot` is a frozen dataclass; safe to ship into logs or telemetry.

## on_trip callback

Hook a callback for telemetry. It fires once per coordinator lifetime, re-armed by `reset()`:

```python
def on_trip(constraint, snap):
    log.warning("budget tripped", name=constraint.name, spent=snap.spent, limits=snap.limits)

c = Coordinator(on_trip=on_trip)
```

## reset

`coord.reset()` zeros all spend, resets `call_count`, restarts the time baseline, and re-arms the `on_trip` callback. Useful for windowed budgets or per-episode resets in an agent loop.

## What it does NOT do

- No HTTP. Doesn't call any LLM provider.
- No cost calculation. Use a per-provider calculator (`claude-cost`, `openai-cost`, `bedrock-cost`) and feed the resulting `cost_usd` into `record`.
- No persistence. Counts live in process. For multi-process budgets wrap a Redis or database counter instead.
- No automatic windowing. Call `reset()` from your own scheduler if you want a rolling window. For a true time-windowed token cap, use `llm-budget-window`.

## Siblings

This library composes the single-axis pieces in the same agent-stack family:

- [`token-budget-py`](https://pypi.org/project/token-budget-py/): tokens + USD running total with reserve/commit semantics.
- [`llm-cost-cap`](https://pypi.org/project/llm-cost-cap/): per-call cost gate that rejects expensive prompts up front.
- [`agent-deadline`](https://pypi.org/project/agent-deadline/): wall-clock time deadline.
- [`llm-rate-limit-bucket`](https://pypi.org/project/llm-rate-limit-bucket/): request-rate token bucket.
- [`llm-budget-window`](https://pypi.org/project/llm-budget-window/): time-windowed token cap.

Use those when you only need one axis. Reach for `agent-budget-coordinator` when an agent needs several at once and you want a single `check()` call as the decision point.

## License

MIT
