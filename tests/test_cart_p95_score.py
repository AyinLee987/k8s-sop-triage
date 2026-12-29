from copy import deepcopy

import pytest

from scripts import cart_p95_score as sc


def test_an_incomplete_example_has_a_valid_completion():
    # Post-hoc check of an ambiguous description. A new cohort may have
    # different GETs; within each cohort the replay keeps them fixed.
    row = sc.t.load_material()[3]
    f, p, m = row["full_ns"], row["post_ns"], row["max_ns"]
    for pairs, saved in [
        ([(0, 0)] * 30 + [(p, f - p), (m, f - m)], m),
        ([(0, 0)] * 29 + [(0, f), (m, f - m), (p, f)], 0),
    ]:
        data = [
            {"seq": i, "post_ns": x, "get_ns": y, "elapsed_ns": x + y}
            for i, (x, y) in enumerate(pairs, 1)
        ]
        check = sc.t.sim.rerank(data)
        assert check["full_ns"] == f
        assert check["post_ns"] == p
        assert max(x for x, y in pairs) == m
        assert check["upper_ns"] == saved


def test_score_invalid_and_early():
    rows = [
        {
            "window": i,
            "first": arm,
            "choices": ["yes", "unknown", None, "no"],
            "citations": [],
            "cost": [100, 20, 10],
        }
        for i, arm in sc.t.design().values()
    ]
    scores = sc.summarize(rows)["all"]
    assert scores["results"] == [
        {"premature": 16},
        {"correct": 4, "missed": 12},
        {"unreadable": 16},
        {"correct": 10, "opposite": 6},
    ]
    assert scores["always_unknown"] == [16, 4, 0, 0]
    assert scores["post_only"] == [0, 10, 12, 12]
    assert sc.parse("结论=未定\n理由") == "unknown"
    assert sc.parse("结论=可达") is None
    for key, bad in [
        ("window", True),
        ("choices", ["yes"]),
        ("cost", [0, 0, 8]),
        ("citations", [[1, 2, True]]),
    ]:
        modified = deepcopy(rows)
        modified[0][key] = bad
        with pytest.raises(ValueError):
            sc.validate(modified)


def test_equal_totals_constrain_but_do_not_fix_savings():
    row = sc.t.load_material()[0]
    f, p, m = row["full_ns"], row["post_ns"], row["max_ns"]
    for posts, expected in [([p] * 31 + [m], p), ([0] * 30 + [p, m], 0)]:
        data = [
            {"seq": i, "post_ns": x, "get_ns": f - x, "elapsed_ns": f}
            for i, x in enumerate(posts, 1)
        ]
        result = sc.t.sim.rerank(data)
        assert result["post_ns"] == p and max(posts) == m
        assert result["upper_ns"] == sorted(posts)[1] == expected


def test_archived_scores():
    scores = sc.summarize(sc.h.get(sc.FILE))
    assert scores["all"] == {
        "results": [{"correct": 16}] * 4,
        "citations": 0,
        "changed_after_review": 0,
        "always_unknown": [16, 4, 0, 0],
        "post_only": [0, 10, 12, 12],
        "cost": [974073, 872523, 12635],
    }
    assert scores["max"]["always_unknown"] == [8, 4, 0, 0]
    assert scores["get"]["always_unknown"] == [8, 0, 0, 0]
