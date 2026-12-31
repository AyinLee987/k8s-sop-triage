from scripts import cart_review_cost as c

MS = c.MS


def item(i, us, ps):
    return {
        "window": 1,
        "seq": i,
        "bounds": {"U": us, "P": ps},
        "fields": None if us is None else [us + 100 * MS, ps, ps + 100 * MS],
        "open": {
            str(t): {"U": us is None or us >= t * MS, "P": ps is None or ps >= t * MS}
            for t in c.t.source.LEVELS
        },
    }


def test_cost_and_unknowns():
    assert c.previous([MS] * 5, [False] * 5) == [True, False, True, False, True]
    assert c.previous([MS] * 5, [False] * 5, True) == [True, False, False, False, False]
    assert c.previous([MS, None, MS], [False, True, False]) == [True, True, True]
    assert c.previous([11 * MS + 1, MS], [False] * 2) == [True, True]
    assert c.previous([11 * MS, MS], [False] * 2) == [True, False]


def test_rank_and_equal():
    assert c.ranked([None, 9, 9, 1], [False, False, False, True], 3) == [
        True,
        True,
        False,
        True,
    ]
    waits = [25 * MS, 25 * MS, None]
    plan = [item(1, 25 * MS, 25 * MS), item(2, 25 * MS, 25 * MS - 1), item(3, MS, MS)]
    r = c.evaluate(waits, plan, 25)
    assert r["P"] == {"opened": [1], "missed": [2], "uncertain": [3]}
    assert r["U"] == {"opened": [1, 2], "missed": [], "uncertain": [3]}


def test_breaches_do_not_disappear():
    plan = [item(1, 26 * MS, 24 * MS), item(2, None, None)]
    actual = [
        {"window": 1, "seq": 1, "invalid": False, "read": [0, 25 * MS]},
        {"window": 1, "seq": 2, "invalid": True},
    ]
    d = c.compare(plan, actual)
    assert d["violations"] == [[1, "P"]]
    assert d["levels"]["25"]["P"] == {"opened": [2], "missed": [1], "uncertain": []}


def test_replay():
    d = c.verified()
    assert not d["retain"]
    assert all(
        not w["violations"] and w["levels"]["25"]["H"]["opened"][0] == 1
        for w in d["windows"]
    )
    assert sum(w["unknown"] for w in d["windows"]) == 4
    assert d["totals"]["25"]["saved"] == [1, 0, 0, 0, 0, 0, 0, 0]
    assert [
        (r[k]["opened"], r[k]["missed"]) for r in [d["totals"]["25"]] for k in c.METHODS
    ] == [(34, 0), (33, 0), (107, 14), (44, 18), (33, 0), (33, 20)]
    for ms, missed in (("25", 14), ("50", 7), ("100", 0)):
        r = d["totals"][ms]
        assert r["H"]["missed"] == missed
        for method in ("U", "P"):
            assert r[method]["uncertain"] == r[method]["missed"] == 0
        for w in d["windows"]:
            methods = w["levels"][ms]
            assert (
                len({len(methods[m]["opened"]) for m in ("rank_prev", "P", "rank_U")})
                == 1
            )
