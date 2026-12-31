from scripts import query_path as p
from scripts import query_path_check as audit

LEAD = ("train", "find ts.train")


def test_frozen_counts_match_all_fourteen_leaders():
    d = p.verified()
    assert d["advance"] and d["count"] == 13
    assert [k for k, v in d["cases"].items() if not v["ready"]] == ["t061"]
    assert (
        sum(
            w["links"].get("cross", 0)
            for v in d["cases"].values()
            for w in v["windows"]
        )
        == 22
    )
    assert d["cases"]["t075"]["windows"][1]["selected"]["requests"] == 918
    assert d["cases"]["t046"]["windows"][1]["selected"]["multiple"] == 635


def one(t, sid, parent, name, start, width, service="train"):
    return (t, sid, parent, service, name, start, width)


def run(rows):
    return p.extract(rows, LEAD, 0, audit.check)


def test_coverage_union_and_outer_difference():
    r = run(
        [
            one("t", "client", "", "GET", 5, 240, "travel"),
            one("t", "http", "client", "GET /train", 10, 200),
            one("t", "repo", "http", "repo", 15, 190),
            one("t", "q", "repo", LEAD[1], 20, 95),
            one("t", "q2", "repo", "find ts.alt", 100, 65),
            one("t", "q3", "repo", LEAD[1], 180, 20),
        ]
    )
    w = r["windows"][1]
    assert w["links"] == {"paired": 2} and w["all"]["requests"] == 1
    assert w["all"]["p90_us"] == {
        "http": 200,
        "query": 165,
        "rest": 35,
        "difference": 40,
    }
    assert w["all"]["multiple"] == w["all"]["overlap"] == 1
    assert r["operation"] is None and not r["ready"]


def test_unpaired_stay_in_denominator():
    rows = []
    for t in "abcdefg":
        rows.append(one(t, "q", "h", LEAD[1], 1, 3))
    rows += [
        one("a", "h", "", "GET /train", -1, 100),
        one("b", "h", "", "GET /train", 0, 3),
        one("c", "h", "", "GET /train", 0, 12, "other"),
        one("d", "h", "q", "repo", 1, 3),
        one("e", "h", "", "GET /train", 0, 12),
        one("e", "h", "", "GET /train", 0, 12),
        one("g", "h", "", "GET /train", 0, 12),
    ]
    r = run(rows)["windows"][1]
    assert r["n"] == 7
    assert r["links"] == dict.fromkeys(
        ["cross", "timing", "boundary", "cycle", "duplicate", "missing", "paired"], 1
    )


def test_pre_period_selects_route_even_when_other_route_busier_afterwards():
    rows = []
    for i, stamp in enumerate([-100, -50, 0, 50, 100, 200]):
        route = "GET /api/v1/a" if i in (0, 2) else "GET /api/v1/z"
        rows.extend(
            [
                one(str(i), "h", "", route, stamp, 30),
                one(str(i), "q", "h", LEAD[1], stamp + 10, 10),
            ]
        )
    r = run(rows)
    assert r["operation"] == "GET /api/v1/a"
    assert [w["selected"]["requests"] for w in r["windows"]] == [1, 1]
    assert [w["n"] for w in r["windows"]] == [2, 4]


def test_gate_at_exact_minimum():
    windows = [
        {
            "n": number,
            "links": {"paired": number * 4 // 5},
            "selected": {"requests": minimum},
        }
        for number, minimum in [(125, 100), (25, 20)]
    ]
    assert p.qualifies(windows)
    windows[1]["n"] += 1
    assert not p.qualifies(windows)
