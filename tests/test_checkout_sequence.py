"""Independent per-event enumeration, including tied endpoints and clock shifts."""

from collections import Counter
from itertools import product

import pytest

from scripts import checkout_sequence as seq


def brute(events, wanted, width, slack):
    costs = []
    for start in range(-slack - width - 1, 9 + slack):
        options = []
        for t, _ in events:
            choices = set()
            for error in range(-slack, slack + 1):
                if t + error in (start, start + width):
                    choices.update((True, False))
                else:
                    choices.add(start < t + error < start + width)
            options.append(choices)
        for mask in product(*options):
            assigned = Counter(
                v for keep, (_, v) in zip(mask, events, strict=True) if keep
            )
            costs.append(((assigned - wanted).total(), (wanted - assigned).total()))
    return {
        "skip_if_visible": min((s for s, m in costs if m == 0), default=None),
        "unseen_if_no_skip": min(m for s, m in costs if s == 0),
        "unseen_if_at_most_one_skip": min(m for s, m in costs if s <= 1),
    }


@pytest.mark.parametrize("width", [1, 3, 8])
@pytest.mark.parametrize("slack", [0, 1, 3])
@pytest.mark.parametrize(
    "events",
    [
        [],
        [(0, 0), (0, 1), (1, 0), (3, 2), (5, 0)],
        [(0, 1), (1, 2), (3, 2), (4, 1), (8, 0)],
        [(0, 1), (1, 1), (4, 0), (4, 2), (4, 0)],
    ],
)
def test_sweep_matches_explicit_membership(events, width, slack):
    wanted = Counter([0, 0, 1])
    expected = brute(events, wanted, width, slack)
    assert seq.fixed(events, wanted, width, slack) == expected
    shifted = [(t + 10**18, v) for t, v in reversed(events)]
    assert seq.fixed(shifted, wanted, width, slack) == expected


def test_choices_need_not_have_the_same_minimizer():
    events = [(0, 0), (1, 2), (2, 1), (9, 0)]
    assert seq.free(events, Counter([0, 1])) == {"span_ns": 2, "skip": 0}
    assert seq.free(events, Counter([0, 0, 0])) == {"span_ns": None, "skip": None}


def test_an_earlier_success_between_failures_also_counts():
    fail, success = (500, 10), (200, 10)
    wanted = Counter([fail, fail])
    events = [(0, fail), (2, success), (4, fail)]
    assert seq.free(events, wanted) == {"span_ns": 4, "skip": 1}
    assert seq.fixed(events, wanted, 4, 0) == {
        "skip_if_visible": 1,
        "unseen_if_no_skip": 1,
        "unseen_if_at_most_one_skip": 0,
    }
    assert seq.fixed(events, wanted, 3, 0)["skip_if_visible"] is None
    assert seq.fixed(events, wanted, 4, 1)["skip_if_visible"] == 0


def test_tied_edges_are_optional_not_double_counted():
    events = [(0, 1), (0, 1), (0, 2)]
    assert seq.free(events, Counter([1, 1])) == {"span_ns": 0, "skip": 0}
    assert seq.fixed(events, Counter([1, 1, 1]), 10, 8)["unseen_if_no_skip"] == 1
