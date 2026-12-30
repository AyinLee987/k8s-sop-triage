"""Check joint missingness and shared offset endpoints against exhaustive integer search."""

from itertools import product
from random import Random

import pytest

from scripts import order_recommendation as q


def oracle(front, recs, skew, limit, thresholds):
    feasible = [[] for _ in range(limit + 1)]
    size = min(5, len({p for _, ids in recs for p in ids}))
    for offset in range(-skew, skew + 1):
        options = []
        for _, entry, end, t in front:
            use = [
                j
                for j, (time, ids) in enumerate(recs)
                if entry <= time + offset <= end
                and t not in ids
                and (t != q.ORDER or len(ids) >= size)
            ]
            options.append([None, *use])
        for chunk in product(*options):
            taken = [x for x in chunk if x is not None]
            if len(taken) != len(set(taken)):
                continue
            delays = [
                recs[x][0] + offset - row[1] if x is not None else None
                for row, x in zip(front, chunk, strict=True)
                if row[-1] == q.ORDER
            ]
            for budget in range(chunk.count(None), limit + 1):
                feasible[budget].append(delays)
    items = []
    for outcomes in feasible:
        if not outcomes:
            items.append(None)
            continue
        counts = [
            min(sum(x is not None and x > t for x in values) for values in outcomes)
            for t in thresholds
        ]
        orders = []
        for values in zip(*outcomes, strict=True):
            real = [x for x in values if x is not None]
            orders.append(
                [min(real, default=None), max(real, default=None), None in values]
            )
        items.append({"minimum": counts, "orders": orders})
    return items


def test_randomized_all_matching_options():
    rng = Random(2026123274)
    for _ in range(160):
        skew = rng.randrange(4)
        recs = sorted(
            [(-5, ("x",)), (24, ("x",))]
            + [
                (rng.randrange(2, 16), rng.choice([("a", "x"), ("a",)]))
                for _ in range(rng.randint(1, 4))
            ]
        )
        front = []
        for _i in range(rng.randint(1, 4)):
            entry = rng.randint(1, 10)
            front.append(
                (
                    0,
                    entry,
                    rng.randint(entry, 17),
                    rng.choice([q.ORDER, q.ORDER, "a", "view user cart"]),
                )
            )
        args = (front, recs, skew, 2, [0, 2, 7])
        assert q.bounds(*args) == oracle(*args)


def test_no_reuse_no_solution_and_strict_threshold():
    group = [(0, 1, 6, q.ORDER)] * 2
    rec = [(-2, ("a",)), (4, ("a",)), (10, ("a",))]
    result = q.bounds(group, rec, 1, 1, [1, 2])
    assert result == [None, {"minimum": [1, 0], "orders": [[2, 4, True], [2, 4, True]]}]
    rec[1] = (8, ("a",))
    assert q.bounds(group, rec, 1, 2, [1])[2]["orders"] == [[None, None, True]] * 2
    with pytest.raises(q.d.WorkLimit):
        q.bounds(group * 50, rec, 1, 2, [1])


def test_intervals_before_list_must_include_left_boundary():
    group = [(0, 2, 5, q.ORDER)]
    rec = [(-10, ("a",)), (1, ("a",)), (11, ("a",))]
    assert q.bounds(group, rec, 3, 0, [0]) == [
        {"minimum": [0], "orders": [[0, 2, False]]}
    ]


def test_signed_historical_sensitivity():
    data = q.check()
    assert [v["turn"] for v in data.values()] == [8, 5]
    for row in data.values():
        assert row["skew"]["0"][0]["minimum"] == [1, 1]
        for cases in row["skew"].values():
            assert cases[1]["minimum"] == [0, 0]
            assert all(x[2] for x in cases[1]["orders"])
    assert [v["skew"]["100"][0]["minimum"] for v in data.values()] == [[0, 0], [1, 0]]
