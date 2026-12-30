"""First exact proof, broad candidate lists and resolved errors are different."""

import pytest

from scripts import monitor_survivors_score as s

F = s.q.m.FOCUS
LABELS = {"a": "sample", "b": "scope", "c": "quota", "d": "other"}


def check(i, j, *marks):
    return s.measure(
        (F, i, j),
        {"marks": [[n, ok, [], tag] for n, ok, tag in marks], "issue": ""},
        LABELS,
    )


def test_record_order_and_evidence():
    a = check(0, 0, (23, True, "d"), (27, True, "b"), (45, True, "c"))
    assert a["position"] and a["first_line"] and not a["first"] and not a["top"]
    b = check(0, 0, (4, True, "d"), (23, True, "a"))
    assert b["top"] and not b["first"] and not b["first_line"]
    c = check(0, 0, (23, False, "a"))
    assert not c["first"] and not c["top"] and c["bad_quote"] == [23]
    assert s.reduce_pair(a, b) == [23, 0, 1, 2]


def test_next_error_changes_after_fixes():
    assert check(1, 0, (27, True, "b"))["first"]
    assert check(2, 1, (70, True, "c"))["first"]
    a = check(2, 3, (23, True, "d"), (45, True, "c"))
    assert a["target"] is None and not a["first"] and not a["top"]
    assert a["fixed"] == [23, 45] and a["stale"] == [45]
    with pytest.raises(ValueError):
        check(2, 1, (70, True, "b"))


def test_failures_remain_in_denominators():
    rows = {j: {"marks": None, "issue": "exit"} for j in s.q.plan()}
    v = s.score(rows, {})
    assert v["issues"] == {"exit": 64}
    for table in v["totals"].values():
        assert [table[g][0]["assigned"] for g in ("main", "other", "cleared")] == [
            11,
            2,
            3,
        ]
        assert all(r[1:] == [0, 0, 0] for r in table["pairs"].values())
    with pytest.raises(ValueError):
        s.score(rows, LABELS)


def test_anchors_are_not_interchangeable_with_correct_calculations():
    data = s.check()
    score = data["score"]
    assert score["issues"] == {"": 64}
    assert all(not x["bad_quote"] for x in score["detail"].values())
    for arm, expected in (("open", 6), ("check", 4)):
        table = score["totals"][arm]["pairs"]
        main = [v for k, v in table.items() if k.startswith(F + "/") and v[0]]
        assert len(main) == 11 and not any(v[1] == 2 for v in main)
        assert sum(v[2] == 2 for v in main) == expected
    late = {j for j, v in score["detail"].items() if v["target"] in (70, 73)}
    assert len(late) == 8
    assert late == set(data["posthoc"]["late_budget"])
    assert len(late & set(data["posthoc"]["quota_elsewhere"])) == 6
    assert not any(score["detail"][j]["position"] for j in late)


def test_local_sample_has_six_slow_orders():
    t = s.q.papers()[F, 0, 0]
    orders = [r for r in t["rows"] if r[2] == "order_ok"]
    assert len(orders) == 11 and sum(r[3] >= 180 for r in orders) == 6
    assert t["ticket"]["slow"] == 5
    assert orders[-1][1] - orders[0][1] == 213310
