"""Offline coverage, time-origin and gap checks on fabricated readings."""

from copy import deepcopy

import pytest
from test_checkout_receiver_replay import source as source  # noqa: PLC0414

from scripts import checkout_resource_replay as replay

S = replay.SEC
MS = replay.MS


@pytest.fixture
def observations(source):
    windows = []
    for i, order in enumerate(source["windows"]):
        start = i * 125
        order["before"]["at"] += i * 25
        order["after"]["at"] += i * 25
        w = {
            "stage": i + 1,
            **{
                name: (start + delta) * S
                for name, delta in zip(
                    replay.direct.TIMES, [0, 25, 96, 100, 101, 123], strict=True
                )
            },
        }
        for phase, delta, elapsed in [("first", 21, 0), ("last", 102, 1)]:
            w[phase] = {}
            for j, k in enumerate(replay.WATCH):
                a = (start + delta) * S + j * 100 * MS
                w[phase][k] = [
                    a,
                    a + 50 * MS,
                    i + elapsed,
                    100 * i + 80 * elapsed,
                    500 * i + 300 * elapsed,
                ]
        windows.append(w)
    return {
        "orders": source,
        "probe_origin_ns": 24 * S,
        "wall_checked": [True] * len(windows),
        "resources": windows,
    }


def test_synthetic_resource_pages_and_traffic(observations):
    old = deepcopy(observations)
    result = replay.overview(observations)
    assert observations == old
    assert result["valid"] == 88 and result["nonzero"] == 88
    assert result["span_ms"] == [80950, 81050] and result["min_periods"] == 80
    assert result["decisions"]["six_25"] == 10
    assert result["v1"] == 11


@pytest.mark.parametrize(
    "fault",
    [
        lambda v: v["resources"][1]["first"]["L"].__setitem__(2, 0),
        lambda v: v["resources"][0].update(finish=125 * S),
        lambda v: v["resources"][0].update(succeeded=26 * S),
        lambda v: v["resources"][0].update(removed=102 * S),
        lambda v: v["resources"][1]["first"]["A"].__setitem__(0, 125 * S + 1),
        lambda v: v["resources"][1]["last"]["A"].__setitem__(2, 1000),
        lambda v: v["resources"][0]["last"]["B"].__setitem__(3, 0),
        lambda v: v["resources"][0]["last"]["A"].__setitem__(4, 10**15),
        lambda v: v.update(probe_origin_ns=15 * S),
        lambda v: v["wall_checked"].__setitem__(1, 0),
        lambda v: v["resources"].pop(),
    ],
)
def test_coverage_before_release(observations, fault):
    fault(observations)
    with pytest.raises(ValueError):
        replay.analyze(observations)


def test_uniform_origin_removal_preserves_deltas(observations):
    v = observations["resources"][1]
    out = replay.relative(v, v["stable"], v["first"])
    assert out["stable"] == 0
    assert replay.direct.validate(v) == replay.direct.validate(out)


@pytest.mark.parametrize("stage", [6, 11])
def test_adjacent_bookkeeping_marks_only_before_controls(observations, stage):
    before = replay.overview(observations)
    previous = observations["resources"][stage - 2]
    current = observations["resources"][stage - 1]
    previous["finish"] = current["stable"]
    assert replay.overview(observations) == dict(before, tied_control_start=[stage])
    previous["finish"] += 1
    with pytest.raises(ValueError):
        replay.analyze(observations)


def test_control_must_still_follow_last_direct_read(observations):
    previous, current = observations["resources"][4:6]
    previous["finish"] = current["stable"]
    previous["last"][replay.WATCH[-1]][1] = previous["finish"]
    with pytest.raises(ValueError):
        replay.analyze(observations)
