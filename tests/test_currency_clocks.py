"""Direct scheduling bounds under calibrated and unknown client/server offsets."""

import pytest
from test_currency_visibility import _fixture

from experiments.business import currency_clocks
from triage.rpc_boundary import measure


def test_distinct_delivery_values_count_once_without_assignment_bias():
    schedules = _fixture()
    result = currency_clocks.analyse(schedules)
    assert result == currency_clocks.analyse(schedules[::-1])
    assert result["splits"] == 211
    policies = result["policies"]
    expected = {
        "calibrated": (111, 111),
        "offset_5_ms": (106, 111),
        "offset_25_ms": (86, 111),
        "uncalibrated": (0, 111),
        "offset_5_stamp_1_ms": (104, 109),
        "uncalibrated_stamp_1_ms": (0, 109),
    }
    assert set(policies) == set(expected)
    for policy, (before, queued) in expected.items():
        assert policies[policy]["lower_bound_at_least_100_ms"] == {
            "before_enqueue": before,
            "queued": queued,
            "handler": 0,
            "after_handler": 0,
        }
    assert policies["calibrated"]["exact"]["before_enqueue"] == 211
    assert policies["uncalibrated"]["exact"]["queued"] == 211
    assert policies["uncalibrated"]["exact"]["before_enqueue"] == 1


@pytest.mark.parametrize("d", [0, 1, 99, 100, 105, 209, 210])
def test_known_and_unknown_clock_intervals_are_nested(d):
    views = {key: currency_clocks._measure(d, key) for key in currency_clocks._POLICIES}
    for tight, loose in [
        ("calibrated", "offset_5_ms"),
        ("offset_5_ms", "offset_25_ms"),
        ("offset_25_ms", "uncalibrated"),
        ("offset_5_ms", "offset_5_stamp_1_ms"),
        ("offset_5_stamp_1_ms", "uncalibrated_stamp_1_ms"),
        ("uncalibrated", "uncalibrated_stamp_1_ms"),
    ]:
        for key, (lo, hi) in views[tight].items():
            a, b = views[loose][key]
            assert a <= lo <= hi <= b
    assert views["uncalibrated"]["queued"] == [210 - d] * 2
    assert views["uncalibrated"]["before_enqueue"] == views["uncalibrated"]["after_handler"] == [0, d]


def test_observations_are_identical_for_opposite_sides_if_offset_is_unknown():
    events = currency_clocks._events(210, 0)
    ms = 1_000_000
    before = measure(events, offset_ns=[-7 * ms] * 2)
    after = measure(events, offset_ns=[-217 * ms] * 2)
    for k in ("client_interval", "server_interval", "queued", "handler"):
        assert before[k] == after[k]
    assert before["before_enqueue"] == after["after_handler"] == [210 * ms] * 2
    assert before["after_handler"] == after["before_enqueue"] == [0, 0]
    assert measure(events)["before_enqueue"] == [0, 210 * ms]


def test_no_combining_different_attempts_of_one_trace():
    events = currency_clocks._events(0, 0)
    events[2] = currency_clocks._events(1, 0)[2]
    assert measure(events) is None
