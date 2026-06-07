"""Core Coordinator implementation."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class BudgetExceededError(Exception):
    """Raised when a registered constraint is tripped.

    Attributes:
        constraint_name: which constraint tripped (e.g. "cost_usd", "tokens").
        current: the current accumulated value for that constraint.
        limit: the configured max_total for that constraint.
        reason: short human-readable summary.
    """

    def __init__(
        self,
        constraint_name: str,
        current: float,
        limit: float,
        reason: str | None = None,
    ) -> None:
        self.constraint_name = constraint_name
        self.current = current
        self.limit = limit
        self.reason = reason or (
            f"constraint '{constraint_name}' tripped: {current:.6g} >= {limit:.6g}"
        )
        super().__init__(self.reason)


# Constraint kinds. Kept as plain strings to keep the dataclass frozen and
# trivially serializable.
_KIND_COST = "cost_usd"
_KIND_TOKENS = "tokens"
_KIND_CALL_COUNT = "call_count"
_KIND_TIME = "time_seconds"
_KIND_CUSTOM = "custom"

_BUILTIN_KINDS = {_KIND_COST, _KIND_TOKENS, _KIND_CALL_COUNT, _KIND_TIME}


@dataclass(frozen=True)
class Constraint:
    """A single budget cap registered on a Coordinator.

    Use the factory classmethods rather than constructing directly:

      * `Constraint.cost_usd(max_total)`
      * `Constraint.tokens(max_total)`
      * `Constraint.call_count(max_total)`
      * `Constraint.time_seconds(max_total)`
      * `Constraint.custom(name, max_total, field)`

    Attributes:
        name: display name surfaced through BudgetExceededError and Snapshot.
        max_total: cap value; trips when accumulated value reaches or exceeds it.
        kind: internal discriminator (one of cost_usd / tokens / call_count /
            time_seconds / custom).
        field: for `custom` constraints, the record() kwarg to sum.
    """

    name: str
    max_total: float
    kind: str
    field: str | None = None

    def __post_init__(self) -> None:
        if self.max_total < 0:
            raise ValueError("max_total must be >= 0")
        if self.kind not in _BUILTIN_KINDS and self.kind != _KIND_CUSTOM:
            raise ValueError(f"unknown constraint kind: {self.kind}")
        if self.kind == _KIND_CUSTOM and not self.field:
            raise ValueError("custom constraints require a non-empty field name")

    @classmethod
    def cost_usd(cls, max_total: float) -> Constraint:
        """Cap on cumulative `cost_usd` summed across `record()` calls."""
        return cls(name=_KIND_COST, max_total=float(max_total), kind=_KIND_COST)

    @classmethod
    def tokens(cls, max_total: float) -> Constraint:
        """Cap on cumulative tokens. Sums `tokens`, plus `tokens_in` and
        `tokens_out` if passed separately on `record()`."""
        return cls(name=_KIND_TOKENS, max_total=float(max_total), kind=_KIND_TOKENS)

    @classmethod
    def call_count(cls, max_total: float) -> Constraint:
        """Cap on number of `record()` calls. Auto-increments per call."""
        return cls(name=_KIND_CALL_COUNT, max_total=float(max_total), kind=_KIND_CALL_COUNT)

    @classmethod
    def time_seconds(cls, max_total: float) -> Constraint:
        """Cap on wall-clock seconds since coordinator start (monotonic).

        Note: time accumulates on its own; calling `record()` is not required
        to trip it.
        """
        return cls(name=_KIND_TIME, max_total=float(max_total), kind=_KIND_TIME)

    @classmethod
    def custom(cls, name: str, max_total: float, field: str) -> Constraint:
        """Cap on a user-defined numeric `field` summed across `record()`
        calls. Use a unique `name` for the constraint; `field` selects which
        record kwarg to add up."""
        if not name:
            raise ValueError("custom constraint requires a non-empty name")
        return cls(name=name, max_total=float(max_total), kind=_KIND_CUSTOM, field=field)


@dataclass(frozen=True)
class Snapshot:
    """Point-in-time view of coordinator state. Returned by `snapshot()`."""

    spent: dict[str, float]
    remaining: dict[str, float]
    tripped: str | None
    elapsed_seconds: float
    call_count: int
    limits: dict[str, float] = field(default_factory=dict)


# Callback signature for `on_trip`. Takes the constraint that tripped and a
# snapshot taken at trip time. Kept simple: any exception raised by the
# callback is propagated through the BudgetExceededError path.
OnTripCallback = Callable[[Constraint, Snapshot], None]


class Coordinator:
    """Compose multiple budget caps into one decision point.

    Add as many `Constraint` instances as you need. `check()` raises on the
    first tripped constraint (in registration order); `record()` accumulates
    spend; `snapshot()` is a point-in-time view; `reset()` zeros spend and
    restarts the time baseline.

    Thread-safe. All public mutating / reading methods take a `threading.Lock`
    held for only the microseconds of a counter update.
    """

    def __init__(
        self,
        *,
        on_trip: OnTripCallback | None = None,
        _clock: Callable[[], float] | None = None,
    ) -> None:
        # `_clock` is an internal seam used by tests to drive a fake monotonic
        # clock. Defaults to `time.monotonic`.
        self._clock = _clock or time.monotonic
        self._on_trip = on_trip
        self._on_trip_fired = False
        self._lock = threading.Lock()
        self._constraints: list[Constraint] = []
        # Accumulators keyed by constraint name. Time is computed from
        # `start_at` rather than accumulated.
        self._spent: dict[str, float] = {}
        # Track each registered custom field independently so two custom
        # constraints with the same field share the running sum.
        self._call_count = 0
        self._start_at = self._clock()

    # ---- registration ----

    def add(self, constraint: Constraint) -> None:
        """Register a constraint. Constraints are checked in registration
        order; the first one tripped wins."""
        if not isinstance(constraint, Constraint):
            raise TypeError("add() expects a Constraint")
        with self._lock:
            for existing in self._constraints:
                if existing.name == constraint.name:
                    raise ValueError(f"constraint name '{constraint.name}' already registered")
            self._constraints.append(constraint)
            # Initialize accumulator entry for sum-based constraints. Time and
            # call_count have their own counters.
            if constraint.kind in (_KIND_COST, _KIND_TOKENS, _KIND_CUSTOM):
                self._spent.setdefault(constraint.name, 0.0)

    # ---- accumulators ----

    def record(self, **fields: Any) -> None:
        """Accumulate usage from this call.

        Recognized kwargs:
          * `cost_usd`: float, added to any cost_usd constraint.
          * `tokens`: int, added to any tokens constraint.
          * `tokens_in`, `tokens_out`: int, added to any tokens constraint
            (in addition to `tokens` if both are passed).
          * any other kwarg matching a custom constraint's `field`.

        Each call increments `call_count` by 1 regardless of which fields are
        passed (so a bare `record()` is a valid "I made a call" tick).

        This method does NOT raise on trip. Call `check()` before the next
        real action to enforce the caps.
        """
        with self._lock:
            cost = float(fields.get("cost_usd", 0.0) or 0.0)
            tokens_total = (
                int(fields.get("tokens", 0) or 0)
                + int(fields.get("tokens_in", 0) or 0)
                + int(fields.get("tokens_out", 0) or 0)
            )
            if cost < 0 or tokens_total < 0:
                raise ValueError("record amounts must be non-negative")
            # Validate all custom field values up front so a bad value never
            # leaves the coordinator partially mutated. record() is atomic:
            # either every accumulator (and call_count) advances, or none do.
            custom_increments: list[tuple[str, float]] = []
            for c in self._constraints:
                if c.kind != _KIND_CUSTOM:
                    continue
                val = fields.get(c.field)
                if val is None:
                    continue
                fv = float(val)
                if fv < 0:
                    raise ValueError(f"record field '{c.field}' must be non-negative")
                custom_increments.append((c.name, fv))
            # All inputs validated; apply mutations.
            self._call_count += 1
            for c in self._constraints:
                if c.kind == _KIND_COST and cost:
                    self._spent[c.name] += cost
                elif c.kind == _KIND_TOKENS and tokens_total:
                    self._spent[c.name] += tokens_total
            for name, fv in custom_increments:
                self._spent[name] += fv

    # ---- enforcement ----

    def check(self) -> None:
        """Raise `BudgetExceededError` for the first tripped constraint, in
        registration order. Pure read; safe to call repeatedly."""
        tripped, current, limit = self._first_tripped_locked_safe()
        if tripped is None:
            return
        # Build a snapshot under the lock so the callback sees consistent data.
        snap = self.snapshot()
        # Fire on_trip exactly once per coordinator lifetime (until reset).
        cb = None
        with self._lock:
            if self._on_trip is not None and not self._on_trip_fired:
                self._on_trip_fired = True
                cb = self._on_trip
        if cb is not None:
            cb(tripped, snap)
        raise BudgetExceededError(tripped.name, current, limit)

    def is_ok(self) -> bool:
        """Non-raising variant of `check()`. Returns True iff no constraint
        is currently tripped."""
        tripped, _current, _limit = self._first_tripped_locked_safe()
        return tripped is None

    # ---- introspection ----

    def snapshot(self) -> Snapshot:
        """Atomic snapshot of spent / remaining / tripped / elapsed_seconds."""
        with self._lock:
            elapsed = self._clock() - self._start_at
            spent: dict[str, float] = {}
            remaining: dict[str, float] = {}
            limits: dict[str, float] = {}
            tripped_name: str | None = None
            for c in self._constraints:
                limits[c.name] = c.max_total
                current = self._current_value_locked(c, elapsed)
                spent[c.name] = current
                remaining[c.name] = max(0.0, c.max_total - current)
                if tripped_name is None and current >= c.max_total:
                    tripped_name = c.name
            return Snapshot(
                spent=spent,
                remaining=remaining,
                tripped=tripped_name,
                elapsed_seconds=elapsed,
                call_count=self._call_count,
                limits=limits,
            )

    @property
    def start_at(self) -> float:
        """Monotonic timestamp captured at construction (or last `reset()`)."""
        return self._start_at

    @property
    def call_count(self) -> int:
        """Number of `record()` calls since construction (or last `reset()`)."""
        return self._call_count

    def reset(self) -> None:
        """Zero all spend, reset call count, restart the time baseline, and
        re-arm the `on_trip` callback for the next trip."""
        with self._lock:
            for k in list(self._spent.keys()):
                self._spent[k] = 0.0
            self._call_count = 0
            self._start_at = self._clock()
            self._on_trip_fired = False

    # ---- internal helpers ----

    def _current_value_locked(self, c: Constraint, elapsed: float) -> float:
        """Return the current accumulated value for constraint `c`. Caller
        must hold the lock (except in the safe-check fast path below, which
        re-takes the lock itself)."""
        if c.kind == _KIND_TIME:
            return elapsed
        if c.kind == _KIND_CALL_COUNT:
            return float(self._call_count)
        return self._spent.get(c.name, 0.0)

    def _first_tripped_locked_safe(
        self,
    ) -> tuple[Constraint | None, float, float]:
        """Find the first tripped constraint, taking the lock briefly. Returns
        (constraint, current, limit) or (None, 0.0, 0.0)."""
        with self._lock:
            elapsed = self._clock() - self._start_at
            for c in self._constraints:
                current = self._current_value_locked(c, elapsed)
                if current >= c.max_total:
                    return c, current, c.max_total
        return None, 0.0, 0.0
