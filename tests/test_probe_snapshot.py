from itertools import product

import pytest

from scripts import probe_snapshot as p


def test_small_count_completions():
    for n in (4, 5):
        for before in range(5):
            for other in range(4):
                completion = {}
                for slow, x in product(range(n + 1), range(other + 1)):
                    end = 4 + n + other
                    le = end - (4 - before) - slow - x
                    completion.setdefault(le, set()).add(slow)
                for le, valid in completion.items():
                    assert set(p.feasible(4, before, n, end, le)) == valid


@pytest.mark.parametrize(
    "entry",
    [
        (3, 0, 4, 8, 0),
        (5, 6, 6, 12, 12),
        (8, 0, 5, 12, 2),
        (4, 1, 4, 12, 11),
        (5, 3, 6, 12, True),
    ],
)
def test_impossible_and_unverified_cases(entry):
    with pytest.raises(ValueError):
        p.feasible(*entry)


def test_nonunique_windows():
    items = p.archive()
    rows = p.report()
    assert p.h.get(p.DOC) == rows
    stats = p.score(rows)
    assert stats["prior"] == {"wrong": 14, "hold": 4, "clear": 4, "false": 2}
    assert stats["actual"] == {"hit": 18, "clear": 6}
    assert stats["end"] == stats["sure"] == {"hold": 18, "clear": 6}
    assert all(
        row["routes"][lane]["actual"] in {None, *row["routes"][lane]["witnesses"]}
        for row in rows
        for lane in "AB"
    )
    assert rows[3]["spans"]["P"] == [0, 4, 0, 7]
    assert rows[3]["spans"]["X"] == [0, 8, 8, 8]
    assert sum(v[0] == v[1] for x in rows for v in x["spans"].values()) == 21
    for lane in "AB":
        examples = rows[8]["routes"][lane]["witnesses"]
        for target in "PX":
            x = examples[target]
            raw = items[8][1]
            assert all(
                count in p.feasible(*raw[side])
                for side, count in zip(p.SIDES, x, strict=True)
            )
            assert (
                p.pick(
                    "slow",
                    lane,
                    {
                        k: p.source.choice._classify(n, raw[k][2])
                        for k, n in zip(p.SIDES, x, strict=True)
                    },
                )
                == target
            )


def test_reset_rejected_before_reading():
    data = p.source.read(p.source.SOURCE)
    data["windows"][2]["before"]["values"]["P"]["epoch"] = "different"
    with pytest.raises(ValueError):
        p.projection(data)
