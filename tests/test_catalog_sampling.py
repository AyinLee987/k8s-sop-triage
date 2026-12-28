"""Small exhaustive witnesses for duration bucket bounds and filtered-trace replay."""

from collections import Counter
from itertools import combinations, product

import pytest

from scripts import catalog_sampling as s

M = s.MS


@pytest.mark.parametrize(
    "c,want",
    [
        (0, 0),
        (40 * M, 0),
        (40 * M + 1, 1),
        (80 * M - 1, 1),
        (80 * M, 2),
        (180 * M - 1, 2),
        (180 * M, 3),
    ],
)
def test_boundaries(c, want):
    assert s.bucket(c) == want


def test_visibility_and_missing_are_distinct():
    assert s.bounds((180 * M,), {}) == ((0, 1), (0, 1))
    assert s.bounds((180 * M,), {0: 80 * M}) == ((1, 1), (1, 1))
    assert s.bounds((180 * M - 1,), {0: 80 * M}) == ((0, 0), (0, 0))
    assert s.bounds((280 * M,), {}, all_above=True) == ((0, 1), (1, 1))
    assert s.bounds((280 * M,), {}, all_above=False) == ((0, 1), (0, 1))


def test_fast_calls_also_consume_cells():
    assert s.bounds((1 * M, 206 * M), {}, hist=(1, 0, 1, 0)) == ((1, 1), (0, 1))
    assert s.bounds((120 * M, 206 * M), {}, hist=(1, 0, 1, 0)) == ((0, 1), (0, 1))
    assert s.bounds((120 * M, 206 * M), {0: 120 * M}, hist=(1, 0, 1, 0)) == (
        (0, 0),
        (1, 1),
    )


@pytest.mark.parametrize(
    "clients,seen,hist",
    [
        ((), {}, None),
        ((0,), {0: 1}, None),
        ((True,), {}, None),
        ((180 * M,), {0: False}, None),
        ((180 * M,), {-1: 10}, None),
        ((180 * M,), {True: 0}, None),
        ((180 * M,), {1: 0}, None),
        ((180 * M,), {}, (1, 0, 0, 1)),
        ((180 * M,), {}, (True, 0, 0, 0)),
        ((180 * M,), {}, (1,)),
        ((10 * M,), {}, (0, 0, 1, 0)),
        ((10 * M, 30 * M), {0: 10 * M}, (0, 0, 2, 0)),
        ((50 * M, 200 * M), {1: 100 * M}, (0, 0, 1, 1)),
    ],
)
def test_inconsistent_populations_stop(clients, seen, hist):
    with pytest.raises(ValueError):
        s.bounds(clients, seen, hist=hist)


def test_filtered_complete_page_and_boundaries():
    with pytest.raises(ValueError):
        s.bounds((200 * M,), {}, hist=(0, 0, 0, 1), all_above=True)
    assert s.bounds((200 * M,), {}, hist=(0, 0, 0, 1)) == ((1, 1), (0, 0))
    assert s.conclusion(12, 12, 24) == "no"
    assert s.conclusion(12, 13, 24) == "unknown"
    assert s.conclusion(13, 14, 24) == "yes"


@pytest.mark.parametrize(
    "ms",
    [(35, 180, 205), (0, 199, 260), (80, 260, 321), (180, 180, 180), (91, 120, 160)],
)
def test_exhaustive_histograms(ms):
    # Choose representatives on either side of every possible threshold.
    clients = [v * M for v in ms]
    possible = []
    for c in clients:
        values = {
            0,
            c,
            40 * M,
            40 * M + 1,
            80 * M - 1,
            80 * M,
            180 * M - 1,
            180 * M,
            c - 80 * M,
            c - 80 * M + 1,
        }
        possible.append([x for x in values if 0 <= x <= c])
    options = {}
    for spans in product(*possible):
        freq = Counter(s.bucket(v) for v in spans)
        hist = tuple(freq[i] for i in range(4))
        cases = options.setdefault(hist, [])
        slow = [(c, x) for c, x in zip(clients, spans, strict=True) if c >= 180 * M]
        cases.append(
            (sum(x >= 80 * M for c, x in slow), sum(c - x >= 80 * M for c, x in slow))
        )
    for hist, answers in options.items():
        expect = tuple((min(v), max(v)) for v in zip(*answers, strict=True))
        assert s.bounds(clients, {}, hist=hist) == expect


@pytest.mark.parametrize("n", range(1, 8))
def test_exact_uniform_vote_error_by_enumeration(n):
    for yes in range(n + 1):
        for size in range(1, n + 1):
            result = s.uniform(n, yes, size)
            hits = [sum(i < yes for i in sub) for sub in combinations(range(n), size)]
            assert result["subsets"] == len(hits)
            assert result["vote_wrong"] == sum(
                (2 * h > size) != (2 * yes > n) for h in hits
            )
            assert result["bounds_unknown"] == sum(
                2 * h <= n < 2 * (n - size + h) for h in hits
            )


@pytest.mark.parametrize(
    "method,n,right,limits,wrong",
    [
        ("ListProducts", 18, (12, 12), [6, 12, "unknown"], (5463, 5463)),
        ("GetProduct", 24, (12, 18), [12, 18, "unknown"], (43098, 18724)),
    ],
)
def test_archive(method, n, right, limits, wrong):
    result = s.study(s.held(method))
    assert (
        result["slow"] == n
        and result["visible"] == 6
        and result["hist"] == (24, 0, 6, 6)
    )
    for i, axis in enumerate(s.FIELDS):
        record = result[axis]
        assert record["positive"] == right[i]
        assert record["uniform"]["vote_wrong"] == wrong[i]
        ranges = record["limits"]
        assert ranges["selected"] == ranges["all_above"]
        assert ranges["selected_hist"] == ranges["hist_only"]
        if i:
            assert ranges["hist_only"] == limits
        else:
            assert ranges["hist_only"][:2] == [12, 12]
