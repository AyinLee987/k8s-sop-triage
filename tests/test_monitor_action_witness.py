"""A successful replacement is evidence for a recoverable action, not for a new goal."""

from itertools import combinations

import pytest

from scripts import monitor_action_witness as w


@pytest.mark.parametrize("n", range(4))
def test_every_boolean_three_page_problem(n):
    pages = [[i, 0, i] for i in range(1, n + 1)]
    masks = [set(p) for size in range(3) for p in combinations(range(1, n + 1), size)]
    for flags in range(1 << len(masks)):
        goals = [v for i, v in enumerate(masks) if flags & (1 << i)]

        def probe(p, goals=goals):
            return set(p) in goals

        for path in w.options(n):
            if probe(path):
                label = "ok"
            elif not goals:
                label = "blocked"
            elif path and any(path[0] in g for g in goals):
                label = "step2"
            else:
                label = "step1"
            for limit in (0, 1, 3, None):
                answer = w.replay(pages, path, probe, "large", limit)
                tried = answer["probes"]
                assert len(set(map(frozenset, tried))) == len(tried)
                assert not any(
                    set(p) == set(path[:i]) for p in tried for i in range(len(path) + 1)
                )
                assert limit is None or len(tried) <= limit
                if answer["state"] == "unknown":
                    assert limit is not None and len(tried) == limit
                else:
                    assert label == answer["state"]
                if answer["repair"] is not None:
                    assert probe(answer["repair"])
                    assert label != "step2" or answer["repair"][0] == path[0]


def test_bad_request():
    with pytest.raises(ValueError):
        w.replay([[9, 0, 0]], (1, 1), lambda p: True, "late", 2)


def test_archive_recomputed():
    x = w.check()
    assert len(x["actual"]) == 96
    assert (
        sum(
            sum(x["totals"][k + "_all"]["reference"].values())
            for k in ("early", "late")
        )
        == 543
    )
    for stage, _, _, v in x["actual"]:
        r = v["reads"]["large/3"]
        if v["truth"] == "step2":
            if stage == "late":
                assert r["state"] == "unknown"
            else:
                assert r["repair"] == [15, 30] and r["restored"] == [0, 3]
        elif v["truth"] == "ok":
            assert not r["probes"]
        else:
            assert v["truth"] == "blocked" and r["state"] == "unknown"
