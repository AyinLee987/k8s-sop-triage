"""Distinguish an early ungrounded guess from an overdue answer."""

from scripts import readiness_trace as s


def answer(order, h=-1, c=-1, b=-1):
    return dict(
        health=h,
        connect=c,
        business=b,
        why="证据有限",
        **({} if order else {"first": 1}),
    )


def test_prefix_only():
    x = s.t.archive()
    assert s.ranges(x[1], "")["health"] == (0, 0)
    assert s.ranges(x[3], "") == {
        "health": (0, 2),
        "connect": (0, 2),
        "business": (0, 10),
    }
    assert s.ranges(x[3], "R")["business"] == (0, 0)
    assert s.ranges(x[3], "E")["business"] == (0, 10)
    assert s.ranges(x[3], "ER")["health"] == (1, 1)
    assert s.ranges(x[4], "RE")["health"] == (0, 0)
    assert s.assess(x[1], "", answer(""))["health"] == "omitted"
    assert s.assess(x[3], "", answer("", 1, 0, 0)) == dict.fromkeys(
        s.t.KEYS, "unsupported"
    )
    assert s.assess(x[3], "R", answer("R", 2, 3, 1)) == {
        "health": "unsupported",
        "connect": "impossible",
        "business": "wrong",
    }


def test_same_step_and_repair():
    c = s.t.archive()[2]
    chain = [
        s.assess(c, p, a)
        for p, a in [
            ("", answer("", 1, 0)),
            ("E", answer("E", 1, 0)),
            ("ER", answer("ER", 1, 0, 0)),
        ]
    ]
    result = s.lineage(chain)
    assert (
        result["first"] == 1
        and result["fields"] == ["connect", "health"] == result["fixed"]
    )
    assert result["answered"] and result["clean_end"]
    chain[0] = s.assess(c, "", answer(""))
    assert s.lineage(chain)["first"] is None


def test_published():
    data = s.h.get(s.DOC)
    assert (
        s.h.digest(data)
        == "0e79284b5bfef42171f13e4665d6be9c2500953ce527aff5e781b5de18a42223"
    )
    stats = s.score(data)
    assert stats["usage"]["attempts"] == 40 and not stats["usage"]["missing"]
    assert stats["choices"]["R"] == 1 and stats["choices"]["E"] == 7
    assert len(stats["traces"]) == 16
    for trace in stats["traces"]:
        assert trace["first"] is None and trace["answered"]
    counts = stats["stages"]
    assert sum(v["correct"] + v["open"] for v in counts.values()) == 120
    assert sum(v["correct"] for v in counts.values()) == 76
    assert (
        counts[""]["correct"] == 2
        and counts["R"]["alerts"] == counts["E"]["client"] == 0
    )
    assert counts["E"]["alerts"] == counts["R"]["client"] == 8
    for order in s.t.MENUS:
        assert counts[order]["healthy_timeout"] == 4
    for role, n in (("requested", 1), ("alternative", 7)):
        v = stats["paths"][role]
        assert v["client_one"] == n and v["events_one"] == 8 - n and v["final_ok"] == 8
