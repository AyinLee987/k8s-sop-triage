from itertools import combinations_with_replacement, product

import pytest

from scripts import rpc_bucket_bounds as b


def bounds(clients, services, levels=b.EXTRA, missing=None):
    return b.interval(
        len(clients),
        b.above(clients, levels),
        len(services),
        b.above(services, levels),
        missing=missing,
    )


def test_exhaustive_small_populations():
    ms = b.rpc.MS
    values = [1, 50 * ms, 50 * ms + 1, 100 * ms, 100 * ms + 1, 250 * ms, 250 * ms + 1]
    pairs = [(c, s) for c, s in product(values, repeat=2) if c >= s]
    for sample in combinations_with_replacement(pairs, 2):
        cs, ss = zip(*sample, strict=True)
        truth = sum(c - s > 50 * ms for c, s in sample)
        for mask, other in product(range(4), (None, 1, 250 * ms + 1)):
            server = [s for i, s in enumerate(ss) if mask & (1 << i)]
            missing = 2 - len(server)
            if other is not None:
                server.append(other)
            for budget in (missing, None):
                lo, hi = bounds(cs, server, b.BASE, budget)
                left, right = bounds(cs, server, b.EXTRA, budget)
                assert lo <= left <= truth <= right <= hi


def test_equal_counts_can_still_mix_unrelated_calls():
    # Two 160 ms calls actually took 150 ms in their respective handlers.
    # Both are missing and have been replaced by unrelated 1 ms calls.
    cs = [160 * b.rpc.MS] * 2
    ss = [b.rpc.MS] * 2
    assert bounds(cs, ss, missing=0) == (2, 2)  # unjustified completeness claim
    assert bounds(cs, ss, missing=2) == bounds(cs, ss) == (0, 2)
    assert bounds([50 * b.rpc.MS], []) == (0, 0)
    assert bounds([101 * b.rpc.MS], [99 * b.rpc.MS], missing=0) == (0, 1)


def test_strict_vote():
    assert b.decision((1, 1), 2) == "no"
    assert b.decision((1, 2), 2) == "unknown"
    assert b.decision((2, 2), 2) == "yes"


@pytest.mark.parametrize("bad", [True, -1, 3, 1.2])
def test_fail_closed(bad):
    with pytest.raises(ValueError):
        bounds([1, 1], [1, 1], missing=bad)
    with pytest.raises(ValueError):
        b.interval(2, {100: bad, 250: 0}, 2, {100: 0, 250: 0})
    with pytest.raises(ValueError):
        bounds([1, 1], [1], missing=0)
    with pytest.raises(ValueError):
        b.interval(2, {100: 0, 250: 1}, 2, {100: 1, 250: 0})
    with pytest.raises(ValueError):
        b.interval(2, {100: 1, 250: 0}, 2, {100: 1})


def test_replay():
    rows = b.replay()
    assert [x["truth"] for x in rows] == [0, 0, 192, 192, 0, 0, 192, 192, 192, 192]
    assert [r["index"] for r in rows if not r["eligible"]] == [9]
    totals = b.summarize(rows)
    for name, (old, new) in totals.items():
        assert old == {"yes": 0, "no": 0, "unknown": 10, "in_range_decided": 0}
        if name == "unknown":
            assert new == {"yes": 0, "no": 2, "unknown": 8, "in_range_decided": 2}
        else:
            assert new == {"yes": 5, "no": 2, "unknown": 3, "in_range_decided": 7}
    joint = rows[7]["spans"]
    assert joint["both_callers"] == [(14, 192), (147, 192)]
    assert joint["one_caller"] == [(16, 192), (174, 192)]
    assert joint["allow_missing"] == [(0, 192), (127, 192)]
    assert joint["unknown"] == [(0, 192), (0, 192)]
