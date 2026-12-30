import pytest

from scripts import quota_roster as a


def m(i, t, k, n, d):
    return [[i, t - 1, t], k, i, n, d, 30]


def test_reachable_cycles():
    text = "## 2. 调用关系\n- `frontend` -> `a`\n- `a` -> `frontend`\n- `other` -> `b`\n## 3."
    assert a.reachable(text) == ["a", "frontend"]


def test_membership():
    services = a.inventory()["services"]
    assert len(services) == 11 and "frontend" in services and "redis-cart" in services
    assert not set(services) & {
        "loadgenerator",
        "promo-feed-sync",
        "catalog-crawler",
        "uptime-checker",
    }


def test_not_an_average_of_ratios():
    rows = [
        m(2, 2, "a", 1, 1),
        m(2, 2, "a", 1, 99),
        m(2, 2, "b", 1, 10),
        m(2, 2, "x", 1, 1),
    ]
    assert a.rank(rows, ["a", "b"], "ratio")["selected"] == "b"
    assert a.rank(rows, ["a", "b"], "count")["selected"] == "a"
    assert a.rank(rows, ["a", "b"], "global")["selected"] == "x"


def test_unknown_and_tie():
    rows = [
        m(2, 2, "a", 1, 4),
        m(2, 2, "b", 2, 8),
        m(2, 2, "c", 4, 8),
        m(2, 2, "c", None, None),
    ]
    out = a.rank(rows, list("abc"), "ratio")
    assert (
        out["top"] == ["a", "b"] and out["unknown"] == ["c"] and out["selected"] is None
    )
    assert a.rank([m(2, 2, "a", 0, 1)], ["a"], "count")["selected"] is None


@pytest.mark.parametrize("at,expected", [(None, "a"), (3, "a"), (4, "b"), (7, "b")])
def test_exact_page(at, expected):
    d = {"turns": 7, "readings": [m(1, 2, "a", 1, 1), m(3, 4, "b", 1, 7)]}
    x = a.pick(d, ["a", "b"], at)
    assert x["choices"]["ratio"]["selected"] == expected
    assert x["choices"]["ratio"]["pool"] == [expected]


def test_manifest():
    x = a.verified()
    assert [len(x[k]) for k in a.PHASES] == [42, 14, 7]
    for rows in x.values():
        for item in rows.values():
            assert item["table"][0] <= item["at"] and item["left"] >= 0
            assert len(item["choices"]["ratio"]["pool"]) in (10, 11)
