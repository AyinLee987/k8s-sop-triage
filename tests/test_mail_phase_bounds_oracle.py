"""R296. Exhaustive integer check of phase ranges with optional observations."""

from collections import defaultdict
from itertools import product

import pytest

from scripts.mail_phase_bounds import bounds

MAX_LOG = 6


def _solutions(eps):
    # All terms are nonnegative and each is at most the true payment interval.
    limit = MAX_LOG + eps
    solutions = defaultdict(set)
    for c, e, r, d, b in product(range(limit + 1), repeat=5):
        total = c + e + r + d + b
        if total > limit:
            continue
        tail = r + d
        payments = range(max(0, total - eps), min(MAX_LOG, total + eps) + 1)
        receipts = range(max(0, tail - eps), min(MAX_LOG, tail + eps) + 1)
        for obs in product(payments, receipts, (None, c), (None, e + r)):
            solutions[obs].add((c, e, r))
    return solutions


@pytest.mark.parametrize("eps", [0, 1, 2])
def test_bounds_against_all_small_integer_solutions(eps):
    solutions = _solutions(eps)
    logs = range(MAX_LOG + 1)
    # Include one value beyond the largest possible duration to test no solution.
    details = (None, *range(MAX_LOG + eps + 2))
    for obs in product(logs, logs, details, details):
        triples = solutions.get(obs)
        expected = None
        if triples:
            expected = [[min(axis), max(axis)] for axis in zip(*triples, strict=True)]
        actual = bounds(*obs, eps)
        assert actual == expected, (obs, eps)
        if actual is not None:
            assert all(type(end) is int for axis in actual for end in axis), (obs, eps)
