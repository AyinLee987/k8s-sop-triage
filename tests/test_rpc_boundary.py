"""Exhaust small integer clocks independently of the difference constraint solver."""

from copy import deepcopy
from itertools import permutations, product

import pytest

from triage import rpc_boundary

STEPS = ("send", "enqueue", "handler_start", "handler_end", "receive")
PAIRS = {
    "client_interval": (0, 4),
    "server_interval": (1, 3),
    "before_enqueue": (0, 1),
    "queued": (1, 2),
    "handler": (2, 3),
    "after_handler": (3, 4),
}


def rows(times=(0, 100, 210, 211, 211), errors=(0, 0, 0, 0, 0)):
    return [
        {
            "trace_id": "a" * 32,
            "attempt_id": "b" * 16,
            "clock_id": "client" if k in (0, 4) else "server",
            "event": key,
            "time_ns": times[k],
            "error_ns": errors[k],
        }
        for k, key in enumerate(STEPS)
    ]


def brute(times, errors, offset):
    values = {name: [] for name in PAIRS}
    for ticks in product(*(range(t - e, t + e + 1) for t, e in zip(times, errors, strict=True))):
        low, high = ticks[0] - ticks[1], ticks[4] - ticks[3]
        if offset is not None:
            low, high = max(low, offset[0]), min(high, offset[1])
        if not ticks[1] <= ticks[2] <= ticks[3]:
            continue
        for shift in range(low, high + 1):
            actual = [ticks[0], *(tick + shift for tick in ticks[1:4]), ticks[4]]
            for name, (i, j) in PAIRS.items():
                values[name].append(actual[j] - actual[i])
    if not values["client_interval"]:
        return None
    return {name: [min(items), max(items)] for name, items in values.items()}


@pytest.mark.parametrize("offset", [None, [-1, 1], [0, 0], [1, 3], [-3, -1]])
@pytest.mark.parametrize("errors", [(0, 0, 0, 0, 0), (1, 0, 1, 0, 1), (0, 1, 0, 1, 0), (1, 1, 1, 1, 1)])
def test_minimum_and_maximum_durations_agree_with_all_feasible_assignments(offset, errors):
    for inside in product(range(3), repeat=3):
        times = (0, *inside, 3)
        assert rpc_boundary.measure(rows(times, errors), offset_ns=offset) == brute(times, errors, offset)


def test_unsynchronized_clocks_leave_two_sides_ambiguous_even_with_exact_handler():
    a = rpc_boundary.measure(rows())
    b = rpc_boundary.measure(rows((4000, 100, 210, 211, 4211)))
    assert (
        a
        == b
        == {
            "before_enqueue": [0, 100],
            "queued": [110, 110],
            "handler": [1, 1],
            "after_handler": [0, 100],
            "client_interval": [211, 211],
            "server_interval": [111, 111],
        }
    )
    assert rpc_boundary.measure(rows(), offset_ns=[-10, 10]) == {
        **a,
        "before_enqueue": [90, 100],
        "after_handler": [0, 10],
    }


def test_event_order_and_epoch_size_do_not_change_submicrosecond_differences():
    epoch = 2**62
    original = rows(tuple(epoch + x for x in (0, 100, 210, 211, 211)))
    before = deepcopy(original)
    for order in permutations(original):
        r = rpc_boundary.measure(list(order), offset_ns=[0, 0])
        assert r["before_enqueue"] == [100, 100] and r["handler"] == [1, 1]
        assert all(type(n) is int for pair in r.values() for n in pair)
    assert original == before


def test_a_shared_clock_is_an_explicit_assumption():
    events = rows()
    for row in events:
        row["clock_id"] = "common"
    assert rpc_boundary.measure(events) == rpc_boundary.measure(rows(), offset_ns=[0, 0])
    assert rpc_boundary.measure(events, offset_ns=[-5, -1]) is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("event", "handler_end"),
        ("event", "other"),
        ("clock_id", "changed"),
        ("clock_id", 1),
        ("clock_id", "private\n"),
        ("attempt_id", "1" * 16),
        ("attempt_id", "0" * 16),
        ("trace_id", "a" * 31),
        ("trace_id", "0" * 32),
        ("trace_id", None),
        ("time_ns", True),
        ("time_ns", 2**63),
        ("time_ns", 1.0),
        ("error_ns", True),
        ("error_ns", -1),
        ("error_ns", None),
        ("free_text", "secret"),
    ],
)
def test_unbound_or_ambiguous_events_never_return_partial_attribution(key, value):
    events = rows()
    events[2][key] = value
    assert rpc_boundary.measure(events) is None


@pytest.mark.parametrize(
    "bad", [[1, 0], [False, True], [0.0, 1], [], [1], [1, 2, 3], (0, 0), {}, 1, "zero", [-(2**63), 0]]
)
def test_malformed_offset_is_not_treated_as_uncalibrated(bad):
    assert rpc_boundary.measure(rows(), offset_ns=bad) is None


def test_no_partial_causal_order_can_supply_a_join_or_hide_a_clock_conflict():
    assert rpc_boundary.measure(rows()[:-1]) is None
    assert rpc_boundary.measure(rows() + [rows()[0]]) is None
    assert rpc_boundary.measure(rows((0, 100, 99, 102, 110))) is None
    assert rpc_boundary.measure(rows((0, 100, 210, 211, 110))) is None
    assert rpc_boundary.measure(rows(), offset_ns=[1, 2]) is None
    assert rpc_boundary.measure(rows((0, 100, 99, 102, 110), (0, 0, 1, 0, 0)))["queued"] == [0, 0]
