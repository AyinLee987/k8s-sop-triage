"""Endpoint conflict checks must allow ties, missing precision and ambiguity."""

from scripts import handoff_endpoint as t

m = t.m


def event(index, ns):
    return m.Event(ns, ns, 0, 2, 200, False, False, index)


def test_precision_and_ties():
    seq = [
        event(i, k)
        for i, k in enumerate([499999, 500000, 1499999, 1500000, 1999999, 2000000])
    ]
    assert t.endpoint(seq, 2, 0, True, 1) == {
        "before": 1,
        "through": 3,
        "ranks": [2, 3],
        "nth_ns": 500000,
        "ok": True,
    }
    assert t.endpoint(seq, 2, 0, False, 1)["ranks"] == [3, 4, 5]
    assert t.screen(seq, 2, 1)["decision"] == "possible"
    assert t.screen(seq, 2, None) == {"decision": "unknown", "checks": {}}


def test_file_order_is_not_time_order():
    seq = [event(i, k * m.MS) for i, k in enumerate([-2, 2, 1, 4])]
    a = t.screen(seq, 1, 1)
    assert not a["checks"]["container_file_round"]["ok"]
    assert a["checks"]["container_time_round"]["ok"]
    assert a["decision"] == "possible"


def test_one_set_many_explanations():
    seq = [event(i, k * m.MS) for i, k in enumerate([-1, 0, 2, 4])]
    target = {"x": (m.histogram(seq[:2]), m.profile(seq[:2]), 2)}
    result = t.reconstruction(seq, 2, target)["x"]
    assert len(result["sets"]) == 1 and len(result["lanes"]) == 8
    assert all(v == [[0, 0]] for v in result["lanes"].values())


def test_visible_timing():
    data = t.check()
    assert data["delivery"]["B"] == 15
    assert data["notes"]["B"][-1] == [3, "p90_difference", 22, 4, 0]
    a, b, c = (data["screen"][k] for k in "ABC")
    assert [a["decision"], b["decision"], c["decision"]] == [
        "possible",
        "conflict",
        "unknown",
    ]
    assert sum(check["ok"] for check in a["checks"].values()) == 2
    assert len(b["checks"]) == 8 and {x["through"] for x in b["checks"].values()} == {
        506
    }
    r = data["retrospective"]
    assert [len(r[k]["sets"]) for k in "ABC"] == [1, 1, 3]
    assert r["B"]["sets"] == [{"before_start": 5, "omitted": 5, "outside": 5}]
    assert sum(bool(v) for v in r["B"]["lanes"].values()) == 6
