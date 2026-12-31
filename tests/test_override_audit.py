from collections import Counter

from scripts import override_audit as t


def test_rebalanced_order_and_no_hidden_operation_leak():
    d = t.verified()
    assert len(d["features"]) == 42
    assert all(v["B"]["first"] == v["C"]["first"] for v in d["features"].values())
    assert all(not v["B"]["first"] for k, v in d["features"].items() if k.endswith("M"))
    jobs = list(d["jobs"].values())
    order = []
    for step, start in enumerate([0, 84], 1):
        pairs = {}
        for i in range(start, start + 84, 2):
            key, a = jobs[i]
            other, b = jobs[i + 1]
            assert key == other and a[1] == b[1] == str(step)
            assert {a[0], b[0]} == {"B", "C"}
            pairs[key] = a[0]
        assert Counter(pairs.values()) == {"B": 21, "C": 21}
        order.append(pairs)
    assert all(a != order[1][k] for k, a in order[0].items())


def test_reduced_menu_and_unchanged_review_meaning():
    assert t.RULE.startswith(t.audit.RULE.split("隐藏只影响补充摘要")[0])
    assert "hide_votes" not in t.RULE and "hide_both" not in t.RULE
    assert all(name in t.RULE for name in t.ACTIONS)
