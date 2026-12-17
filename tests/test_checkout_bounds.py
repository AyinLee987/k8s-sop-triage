"""Verify clock-independent bounds before the controlled shifts are scored."""

from itertools import accumulate, product

import pytest

from experiments.business import checkout_bounds as lab
from triage.checkout_bounds import GapBounds, bound_gap

MS = 1_000_000


def test_all_small_elapsed_time_combinations_are_enclosed():
    for steps in product(range(3), repeat=8):
        row = list(accumulate(steps, initial=7))
        estimates = lab.intervals(row)
        truth = sum(steps[2:5])
        assert all(b.lower_ns == steps[3] <= truth <= b.upper_ns for b in estimates.values())
        assert estimates["both"].upper_ns - truth == steps[0] + steps[6]
        assert estimates["client"].upper_ns - estimates["with_charge"].upper_ns == steps[5]
        assert estimates["with_conversion"].upper_ns - estimates["both"].upper_ns == steps[5]
        assert estimates["with_charge"].upper_ns - estimates["both"].upper_ns == steps[1]


def test_identical_local_observations_span_both_endpoints():
    seen = []
    for left, right in product(range(7), range(5)):
        points = list(accumulate([left, 9, 6 - left, 8, right, 2, 4 - right, 3], initial=0))
        seen.append(points[5] - points[2])
        assert lab.intervals(points) == {
            "client": GapBounds(8, 29),
            "with_charge": GapBounds(8, 27),
            "with_conversion": GapBounds(8, 20),
            "both": GapBounds(8, 18),
        }
    assert sorted(set(seen)) == list(range(8, 19))


@pytest.mark.parametrize(
    "value,status",
    [
        (-3, "too_short"),
        (-2, "compatible"),
        (0, "compatible"),
        (5, "compatible"),
        (7, "compatible"),
        (8, "too_long"),
    ],
)
def test_signed_printed_gap_is_checked_separately(value, status):
    assert GapBounds(0, 5).compare(value, tolerance_ns=2) == status


@pytest.mark.parametrize(
    "value,status", [(0, "at_least"), (1, "at_least"), (2, "unresolved"), (5, "unresolved"), (6, "below")]
)
def test_threshold_is_inclusive(value, status):
    assert GapBounds(1, 5).threshold(value) == status


@pytest.mark.parametrize(
    "field", ["checkout_ns", "conversion_rpc_ns", "charge_rpc_ns", "conversion_server_ns", "charge_server_ns"]
)
@pytest.mark.parametrize("bad", [False, -1, 2.5, "4", {}, []])
def test_malformed_durations_are_rejected(field, bad):
    data = {"checkout_ns": 3, "conversion_rpc_ns": 20, "charge_rpc_ns": 40, field: bad}
    with pytest.raises(ValueError):
        bound_gap(**data)


@pytest.mark.parametrize("left,right", [(4, 0), (0, 5), (10, 10)])
def test_a_contradiction_cannot_borrow_time_from_another_call(left, right):
    with pytest.raises(ValueError):
        bound_gap(
            checkout_ns=500,
            conversion_rpc_ns=3,
            charge_rpc_ns=4,
            conversion_server_ns=left,
            charge_server_ns=right,
        )


@pytest.mark.parametrize("bad", [False, -1, 3.2, None, "0"])
def test_bad_error_allowances_and_cutoffs(bad):
    with pytest.raises(ValueError):
        GapBounds(0, 1).compare(0, tolerance_ns=bad)
    with pytest.raises(ValueError):
        GapBounds(0, 1).threshold(bad)
    with pytest.raises(ValueError):
        GapBounds(1, 0)
    if bad != -1:
        with pytest.raises(ValueError):
            GapBounds(1, 2).compare(bad, tolerance_ns=0)


@pytest.mark.parametrize(
    "bad",
    [None, [], [0] * 8, [0] * 10, [False] + [0] * 8, [0] * 8 + [5_000_000_000], [-1] + [0] * 8, [1] + [0] * 8],
)
def test_order_validation(bad):
    with pytest.raises(ValueError):
        lab.intervals(bad)


def test_location_is_not_decided_by_the_treatment_name():
    row = [0] * 6 + [50 * MS] * 3
    groups = lab.summarize([row] * 25)
    for name in lab._ARMS:
        assert groups["client"][name]["cutoff"] == {"unresolved": 5}
        assert groups["with_conversion"][name] == groups["client"][name]
        assert groups["with_charge"][name] == groups["both"][name]
        assert groups["both"][name]["cutoff"] == {"below": 5}
        assert groups["client"][name]["shifts_ms"]["20"] == {"compatible": 5}
        assert groups["both"][name]["shifts_ms"]["20"] == {"too_long": 5}
        assert groups["both"][name]["shifts_ms"]["0"] == {"compatible": 5}
    with pytest.raises(ValueError):
        lab.summarize([row] * 24)


def test_missing_source_is_not_an_observation(tmp_path, capsys):
    with pytest.raises(SystemExit) as err:
        lab.main(["--source", str(tmp_path)])
    assert err.value.code == 2
    out = capsys.readouterr()
    assert not out.out and str(tmp_path) not in out.err
