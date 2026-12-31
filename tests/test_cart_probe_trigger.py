from itertools import product

from scripts import cart_probe_trigger as t


def test_inclusive_cooldown_and_ambiguous_calls_match_exact_enumeration():
    timers = [
        (1, 3, "hit"),
        (5, 6, "short"),
        (7, 9, "unknown"),
        (10, 13, "hit"),
        (14, 15, "hit"),
    ]
    for gap, cap in product([0, 4, 5, 8], [1, 3, 5]):
        actual = {(-gap, -gap, (0, 0, 0, 0))}
        for row in timers:
            actual = t.advance(actual, *row, gap, cap)
        observed = {(tick, v) for a, b, v in actual for tick in range(a, b + 1)}
        expected = set()
        ranges = [
            [*range(a, b + 1)] + ([None] if k == "unknown" else [])
            for a, b, k in timers
        ]
        for picks in product(*ranges):
            last = -gap
            counts = [0, 0, 0, 0]
            for (_, _, field), tick in zip(timers, picks, strict=True):
                if tick is not None and tick >= last + gap and sum(counts) < cap:
                    counts[t.FIELDS.index(field)] += 1
                    last = tick
            expected.add((last, tuple(counts)))
        assert observed == expected


def test_cancelled_before_or_at_dispatch():
    r = {"duration": 25 * t.MS, "earliest": 0, "latest": 500}
    assert t.trigger(r, 25 * t.MS) is None
    assert t.trigger(r, 20 * t.MS)[2] == "hit"
    assert t.trigger(r, 20 * t.MS + 1)[2] == "tight"


def test_missed_threshold_no_expansion():
    d = t.verified()
    assert not d["advance"]
    main = d["results"]["main"]
    assert main["bounds"]["hit"] == [11, 12] and main["bounds"]["sent"] == [13, 14]
    assert main["wins"] == ["1", "4", "6", "7"]
    assert d["results"]["all"]["bounds"]["hit"] == [29, 29]
    assert d["results"]["double_lag"]["bounds"]["hit"] == [11, 12]
