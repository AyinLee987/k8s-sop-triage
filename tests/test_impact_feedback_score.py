"""Two independent pairs are required; a flip on the wrong side is a loss."""

import pytest

from scripts import impact_feedback_score as s


def test_no_cross_pass_pair_or_unsettled_credit():
    old = {
        "a": ["current", "outside"],
        "b": ["outside", "outside"],
        "c": ["conflict", "outside"],
        "d": ["outside", "outside"],
    }
    added = {
        "a": ["current", "neither"],
        "b": ["current", "current"],
        "c": ["current", "missing"],
        "d": ["current", "outside"],
    }
    data = s.paired(old, added)
    assert [d["passed"] for d in data["trials"]] == [["b", "d"], ["b"]]
    assert data["both"] == ["b"]
    with pytest.raises(ValueError):
        s.paired(old, {})


def test_missing_does_not_drop_a_position():
    rows = {j: {"issue": "events", "marks": None} for j in s.q.design()}
    g = s.score(rows)["groups"]
    for name, n in (("FV08", 3), ("FL09", 8)):
        for arm in s.q.ARMS:
            paired = g[name][arm]["pair"]
            assert not paired["both"]
            assert all(t["states"] == {"missing/missing": n} for t in paired["trials"])
    assert len(g["advertising"]["base"]["added"]["both"]["missing"]) == 3
    assert len(g["keep"]["source"]["old"]["both"]["missing"]) == 3
    rows["001"]["issue"] = ""
    with pytest.raises(ValueError):
        s.score(rows)


def test_target_cannot_borrow_an_advertising_excerpt():
    # Hold the ad classification constant, change only the payment slot.
    jobs = s.q.design()
    rows = {}
    slots = [item for entries in s.before.groups().values() for item in entries]
    for j, (slot, arm, _) in jobs.items():
        k, m = slot.rsplit("_", 1)
        labels = []
        for i in sorted(n for key, n in slots if key == k):
            excerpt = ["cause", 2, 6]
            outside = arm == "source" and i == s.q.q.target(k) and m == "old"
            labels.append([i, [], excerpt] if outside else [i, excerpt, []])
        rows[j] = {"marks": {"evidence": labels}, "issue": ""}
    g = s.score(rows)["groups"]
    assert len(g["FV08"]["source"]["pair"]["both"]) == 3
    assert len(g["FL09"]["source"]["pair"]["both"]) == 8
    assert not g["FV08"]["base"]["pair"]["both"]
    assert len(g["advertising"]["source"]["old"]["both"]["current"]) == 3


def test_reported_outcome_and_reconnects_are_scored_separately():
    data = s.check()
    g = data["score"]["groups"]
    assert data["usage"]["reconnects"] == 2
    assert data["score"]["issues"] == {"": 106, "events": 2}
    assert [len(g[name]["source"]["pair"]["both"]) for name in s.SITES] == [2, 4]
    assert [
        sum(len(g[name]["source"]["pair"]["trials"][i]["passed"]) for name in s.SITES)
        for i in (0, 1)
    ] == [8, 7]
    for a in s.q.ARMS:
        for name, n in (("FV08", 3), ("FL09", 8)):
            assert len(g[name][a]["added"]["both"]["current"]) == n
            assert not g[name]["base"]["pair"]["both"]
        assert g["unrated"][a]["old"]["paired"]["H17"][0] == "missing"
    assert g["keep"]["source"]["old"]["paired"]["FL08-r3"] == ["outside", "current"]
