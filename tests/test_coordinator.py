import threading
import time

import pytest

from agent_budget_coordinator import (
    BudgetExceededError,
    Constraint,
    Coordinator,
    Snapshot,
)

# ---------- empty coordinator + basic registration ----------


def test_empty_coordinator_is_ok():
    c = Coordinator()
    assert c.is_ok() is True
    c.check()  # does not raise
    snap = c.snapshot()
    assert snap.spent == {}
    assert snap.remaining == {}
    assert snap.tripped is None
    assert snap.call_count == 0


def test_add_rejects_non_constraint():
    c = Coordinator()
    with pytest.raises(TypeError):
        c.add("cost_usd")  # type: ignore[arg-type]


def test_add_rejects_duplicate_constraint_name():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=1.0))
    with pytest.raises(ValueError):
        c.add(Constraint.cost_usd(max_total=2.0))


# ---------- cost_usd ----------


def test_cost_usd_constraint_trips_at_cap():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=1.00))
    c.record(cost_usd=0.40)
    c.check()  # under cap
    c.record(cost_usd=0.60)
    with pytest.raises(BudgetExceededError) as exc:
        c.check()
    assert exc.value.constraint_name == "cost_usd"
    assert exc.value.current == pytest.approx(1.00)
    assert exc.value.limit == pytest.approx(1.00)


# ---------- tokens ----------


def test_tokens_constraint_sums_tokens_kwarg():
    c = Coordinator()
    c.add(Constraint.tokens(max_total=1000))
    c.record(tokens=600)
    c.check()
    c.record(tokens=400)
    with pytest.raises(BudgetExceededError) as exc:
        c.check()
    assert exc.value.constraint_name == "tokens"


def test_tokens_constraint_sums_in_and_out_separately():
    c = Coordinator()
    c.add(Constraint.tokens(max_total=1000))
    c.record(tokens_in=300, tokens_out=200)
    c.record(tokens=100, tokens_in=200, tokens_out=200)
    # cumulative tokens: 500 + 500 = 1000
    snap = c.snapshot()
    assert snap.spent["tokens"] == 1000
    with pytest.raises(BudgetExceededError):
        c.check()


# ---------- call_count ----------


def test_call_count_auto_increments_per_record():
    c = Coordinator()
    c.add(Constraint.call_count(max_total=3))
    c.record()
    c.record(cost_usd=0.01)
    c.check()  # 2 calls, still under
    c.record(tokens=10)
    with pytest.raises(BudgetExceededError) as exc:
        c.check()
    assert exc.value.constraint_name == "call_count"
    assert exc.value.current == pytest.approx(3)


def test_call_count_property_matches_snapshot():
    c = Coordinator()
    c.add(Constraint.call_count(max_total=100))
    c.record()
    c.record()
    assert c.call_count == 2
    assert c.snapshot().call_count == 2


# ---------- time_seconds ----------


def test_time_constraint_trips_via_fake_clock():
    fake = {"t": 1000.0}

    def clock() -> float:
        return fake["t"]

    c = Coordinator(_clock=clock)
    c.add(Constraint.time_seconds(max_total=5.0))
    assert c.is_ok() is True
    fake["t"] += 4.99
    assert c.is_ok() is True
    fake["t"] += 0.02  # now 5.01s elapsed
    with pytest.raises(BudgetExceededError) as exc:
        c.check()
    assert exc.value.constraint_name == "time_seconds"


def test_time_constraint_real_clock_passes_briefly():
    c = Coordinator()
    c.add(Constraint.time_seconds(max_total=0.05))
    assert c.is_ok() is True
    time.sleep(0.07)
    assert c.is_ok() is False
    with pytest.raises(BudgetExceededError):
        c.check()


def test_start_at_is_monotonic_timestamp_and_resets():
    c = Coordinator()
    first = c.start_at
    time.sleep(0.01)
    c.reset()
    second = c.start_at
    assert second > first


# ---------- custom field ----------


def test_custom_field_constraint_sums_field():
    c = Coordinator()
    c.add(Constraint.custom(name="image_pixels", max_total=10_000, field="pixels"))
    c.record(pixels=4000)
    c.record(pixels=3000)
    c.check()
    c.record(pixels=3000)
    with pytest.raises(BudgetExceededError) as exc:
        c.check()
    assert exc.value.constraint_name == "image_pixels"


def test_custom_field_constraint_ignores_unrelated_kwargs():
    c = Coordinator()
    c.add(Constraint.custom(name="audio_seconds", max_total=60, field="audio_secs"))
    c.record(cost_usd=99.0, tokens=99_999)  # nothing for audio_secs
    snap = c.snapshot()
    assert snap.spent["audio_seconds"] == 0


def test_custom_constraint_requires_name_and_field():
    with pytest.raises(ValueError):
        Constraint.custom(name="", max_total=1.0, field="x")
    with pytest.raises(ValueError):
        Constraint(name="x", max_total=1.0, kind="custom", field=None)


def test_constraint_rejects_negative_max_total():
    with pytest.raises(ValueError):
        Constraint.cost_usd(max_total=-1.0)


def test_constraint_rejects_unknown_kind():
    with pytest.raises(ValueError):
        Constraint(name="bad", max_total=1.0, kind="bogus")


# ---------- multiple constraints + first-tripped wins ----------


def test_first_tripped_wins_in_registration_order():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=1.0))
    c.add(Constraint.tokens(max_total=100))
    # Trip both in one record; cost_usd was registered first.
    c.record(cost_usd=2.0, tokens=200)
    with pytest.raises(BudgetExceededError) as exc:
        c.check()
    assert exc.value.constraint_name == "cost_usd"


def test_second_constraint_trips_when_first_under_cap():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=10.0))
    c.add(Constraint.tokens(max_total=100))
    c.record(cost_usd=0.1, tokens=200)
    with pytest.raises(BudgetExceededError) as exc:
        c.check()
    assert exc.value.constraint_name == "tokens"


def test_check_does_not_raise_when_under_all_caps():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=5.0))
    c.add(Constraint.tokens(max_total=10_000))
    c.add(Constraint.call_count(max_total=10))
    c.record(cost_usd=0.5, tokens=1000)
    c.record(cost_usd=0.5, tokens=1000)
    c.check()
    assert c.is_ok()


# ---------- snapshot ----------


def test_snapshot_contains_spent_remaining_tripped_elapsed():
    fake = {"t": 0.0}

    def clock() -> float:
        return fake["t"]

    c = Coordinator(_clock=clock)
    c.add(Constraint.cost_usd(max_total=5.00))
    c.add(Constraint.time_seconds(max_total=300))
    c.add(Constraint.call_count(max_total=100))
    c.add(Constraint.tokens(max_total=200_000))
    fake["t"] = 12.7
    c.record(cost_usd=0.12, tokens=4500)
    s = c.snapshot()
    assert isinstance(s, Snapshot)
    assert s.spent["cost_usd"] == pytest.approx(0.12)
    assert s.spent["tokens"] == 4500
    assert s.remaining["cost_usd"] == pytest.approx(4.88)
    assert s.remaining["time_seconds"] == pytest.approx(287.3)
    assert s.remaining["call_count"] == 99
    assert s.remaining["tokens"] == 195_500
    assert s.tripped is None
    assert s.elapsed_seconds == pytest.approx(12.7)
    assert s.call_count == 1
    assert s.limits["cost_usd"] == pytest.approx(5.00)


def test_snapshot_reports_tripped_constraint_name():
    c = Coordinator()
    c.add(Constraint.call_count(max_total=1))
    c.record()
    s = c.snapshot()
    assert s.tripped == "call_count"


# ---------- reset ----------


def test_reset_zeroes_spend_and_restarts_time_and_rearms_callback():
    seen: list[tuple[str, Snapshot]] = []

    def cb(constraint, snap):
        seen.append((constraint.name, snap))

    c = Coordinator(on_trip=cb)
    c.add(Constraint.cost_usd(max_total=1.0))
    c.record(cost_usd=2.0)
    with pytest.raises(BudgetExceededError):
        c.check()
    assert len(seen) == 1
    # reset and prove things zero out
    c.reset()
    snap = c.snapshot()
    assert snap.spent["cost_usd"] == 0.0
    assert snap.tripped is None
    assert c.call_count == 0
    # callback re-arms after reset
    c.record(cost_usd=2.0)
    with pytest.raises(BudgetExceededError):
        c.check()
    assert len(seen) == 2


# ---------- on_trip callback ----------


def test_on_trip_fires_once_per_lifetime_until_reset():
    calls: list[tuple[str, float, float]] = []

    def cb(constraint, snap):
        calls.append((constraint.name, snap.spent.get(constraint.name, 0.0), snap.elapsed_seconds))

    c = Coordinator(on_trip=cb)
    c.add(Constraint.cost_usd(max_total=0.5))
    c.record(cost_usd=1.0)
    for _ in range(3):
        with pytest.raises(BudgetExceededError):
            c.check()
    assert len(calls) == 1
    assert calls[0][0] == "cost_usd"


# ---------- record argument hygiene ----------


def test_record_rejects_negative_cost():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=1.0))
    with pytest.raises(ValueError):
        c.record(cost_usd=-0.01)


def test_record_rejects_negative_tokens():
    c = Coordinator()
    c.add(Constraint.tokens(max_total=1000))
    with pytest.raises(ValueError):
        c.record(tokens=-1)


def test_record_rejects_negative_custom_field():
    c = Coordinator()
    c.add(Constraint.custom(name="pixels", max_total=1000, field="pixels"))
    with pytest.raises(ValueError):
        c.record(pixels=-1)


def test_record_is_atomic_when_a_field_is_rejected():
    # A rejected record must not partially mutate state: no accumulator and
    # not call_count should advance if any field is invalid.
    c = Coordinator()
    c.add(Constraint.custom(name="a", max_total=100, field="fa"))
    c.add(Constraint.custom(name="b", max_total=100, field="fb"))
    with pytest.raises(ValueError):
        c.record(fa=10, fb=-5)
    snap = c.snapshot()
    assert snap.spent["a"] == 0.0
    assert snap.spent["b"] == 0.0
    assert snap.call_count == 0
    # A subsequent valid record applies fully.
    c.record(fa=10, fb=20)
    snap = c.snapshot()
    assert snap.spent["a"] == 10.0
    assert snap.spent["b"] == 20.0
    assert snap.call_count == 1


def test_record_negative_cost_does_not_increment_call_count():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=1.0))
    with pytest.raises(ValueError):
        c.record(cost_usd=-0.01)
    assert c.call_count == 0
    assert c.snapshot().spent["cost_usd"] == 0.0


# ---------- thread safety ----------


def test_concurrent_records_sum_correctly():
    c = Coordinator()
    c.add(Constraint.cost_usd(max_total=999.0))

    def worker():
        c.record(cost_usd=0.10)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    snap = c.snapshot()
    assert snap.spent["cost_usd"] == pytest.approx(1.0)
    assert snap.call_count == 10
