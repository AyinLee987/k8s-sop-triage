"""Synthetic clocks only. All samples refer to distinct requests."""

from itertools import combinations_with_replacement, product

import pytest

from triage.window_sensitivity import assess, partition

S = 10**9
HALF = S // 2


@pytest.mark.parametrize("slack", [0, 1, 5, 15, 30])
def test_closed_edges_at_nanosecond_resolution(slack):
    d, w = slack * S, 165 * S

    def classify(t):
        return partition(t, 165, slack)

    assert classify(-d - 1) == "early"
    assert classify(-d) == ("boundary" if d else "interior")
    assert classify(d - 1) == ("boundary" if d else "early")
    assert classify(d) == classify(w - d - HALF) == "interior"
    assert classify(w - d - HALF + 1) == classify(w + d + HALF) == "boundary"
    assert classify(w + d + HALF + 1) == "late"


def test_shared_offset_can_force_an_exclusion_despite_individual_compatibility():
    # Same timestamp can belong to two different requests. Preserve multiplicity.
    left, right = -101, 165 * S + HALF - 101
    rows = [(1, left), (1, left), (1, S), (1, right)]
    assert assess(iter(rows), 165, 1) == {
        "early": 0,
        "late": 0,
        "interior": 1,
        "boundary": 3,
        "shared_outside_min": 0,
    }
    rows[-1] = (1, right + 1)
    assert assess(reversed(rows), 165, 1)["shared_outside_min"] == 1
    rows[-1] = (2, right + 1)
    assert assess(rows, 165, 1)["shared_outside_min"] == 0


@pytest.mark.parametrize("width,slack", [(1, 0), (1, 1), (3, 1)])
def test_against_exhaustive_small_windows_and_independent_pod_clocks(width, slack):
    # Half-second ticks. Every possible membership change lies on this grid.
    w, d = 2 * width, 2 * slack
    offsets = range(-d, d + 1)
    ends = range(-d - 1, w + d + 3)
    independent = [
        (a, b) for a in offsets for b in range(w - d - 1, w + d + 2) if a <= b
    ]
    for end in ends:
        possible = [a <= end <= b for a, b in independent]
        if all(possible):
            kind = "interior"
        elif any(possible):
            kind = "boundary"
        else:
            kind = "early" if end < 0 else "late"
        assert partition(end * HALF, width, slack) == kind

    # Try every shared offset pair directly. The longest allowed window
    # always contains the shorter possibilities for the same offset.
    for size in range(4):
        for rows in combinations_with_replacement(product((1, 2), ends), size):
            expected = min(
                sum(not (ds[p - 1] <= t <= ds[p - 1] + w + 1) for p, t in rows)
                for ds in product(offsets, repeat=2)
            )
            result = assess(((p, t * HALF) for p, t in rows), width, slack)
            assert result["shared_outside_min"] == expected
            assert (
                result["early"] + result["late"]
                <= expected
                <= size - result["interior"]
            )
            assert (
                sum(result[k] for k in ("early", "late", "interior", "boundary"))
                == size
            )


@pytest.mark.parametrize(
    "samples",
    [None, [(1,)], [(0, 0)], [(True, 0)], [("pod", 0)], [(1, False)], [(1, 0.0)]],
)
def test_reject_invalid_input_without_echoing_samples(samples):
    with pytest.raises(ValueError) as exc:
        assess(samples, 165, 1)
    assert repr(samples) not in str(exc.value)


@pytest.mark.parametrize(
    "width,slack", [(0, 0), (-1, 0), (True, 1), (1, 2), (1, False), (1, 0.0)]
)
def test_check_parameters_even_for_empty_input(width, slack):
    with pytest.raises(ValueError):
        assess([], width, slack)
    with pytest.raises(ValueError):
        partition(0, width, slack)
