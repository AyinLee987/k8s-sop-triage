from itertools import product

from scripts import cart_probe_starts as t


def brute(spans, p, phases):
    values = [q for phase in phases for q in range(phase - 2 * p, 4 * p, p)]
    used = {frozenset()}
    for x in values:
        used |= {
            s | {i}
            for s in used
            for i, (a, b) in enumerate(spans)
            if a <= x < b and i not in s
        }
    return max(map(len, used))


def test_exact_cells_match_discrete_enumeration():
    p = 11
    for spans in (
        [],
        [(-2, 3), (0, 1), (8, 13), (13, 16)],
        [(10, 13), (12, 15), (21, 22), (22, 24), (22, 23)],
        [(0, 12), (3, 19)],
    ):
        d = t.counts(spans, p)
        scores = [brute(spans, p, [i]) for i in range(p)]
        assert d["best"] == max(scores)
        assert d["mean_numerator"] == sum(scores)
        assert d["sync"] == max(brute(spans, p, [i, i]) for i in range(p))
        assert d["two"] == max(
            brute(spans, p, pair) for pair in product(range(p), repeat=2)
        )


def test_no_reuse_across_overlapping_gets():
    assert t.capacity([[0, 1]]) == 1
    assert t.capacity([[0, 1], [0], [0, 1]]) == 2
    assert t.capacity([[0, 1], [1, 2], [0]]) == 3


def test_cart_services_must_not_share_recommendation_probe_counts():
    d = t.verified()
    assert d["count_owner"] == "recommendationservice" and d["limited"]
    totals = {k: r["total"] for k, r in d["metrics"].items()}
    assert totals["main"] == {
        "size": 29,
        "best": 4,
        "two": 8,
        "sync": 4,
        "mean_numerator": 1823380045,
    }
    assert [totals[m]["best"] for m in ("move", "entire", "uncertain", "all_get")] == [
        6,
        9,
        7,
        10,
    ]
    assert len([x for rows in d["groups"].values() for x in rows if x["fallback"]]) == 4
