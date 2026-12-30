"""Labels evaluate the fixed policy, but may not choose who is referred."""

from itertools import product

from scripts import handoff_referral as t


def test_decisions_are_label_blind_and_do_not_add_edits():
    for pair in product((True, False, None), repeat=2):
        truth = dict(zip([2, 3], pair, strict=True))
        v = t.record("guard", truth, [2], [2, 3])
        assert v["decision"] == "accept"
        assert v["items"]["3"][1] == "unproposed"
        u = t.record("guard", truth, [2, 3], [2])
        assert u["manual"] and all(row[1] == "review" for row in u["items"].values())


def test_empty_invalid_and_disabled_are_distinct():
    assert t.route("guard", None, []) == ("invalid", 0)
    assert t.route("guard", [], None) == ("unchanged", 0)
    assert t.route("guard", [2], None) == ("unconfirmed", 1)
    assert t.route("keep", None, None) == ("unchanged", 0)


def test_do_not_reward_an_unseen_item():
    r = t.record("guard", {2: True, 3: True}, [3], [])
    a = t.aggregate({"q": r})
    assert a["first"] == [0, 0, 1]
    assert a["untagged_review_extra"] == 1
    assert a["items"]["review"] == [1, 0, 0]
    assert a["items"]["unproposed"] == [1, 0, 0]


def test_review_exposure_and_remaining_risk():
    data = t.check()
    for i, r in enumerate(data):
        g = r["guard"]["summary"]
        assert g["auto_harm_range"] == [0, 1]
        assert g["review_papers"] == [12, 10][i]
        assert g["added"] == [19, 16][i]
        assert g["items"]["auto"] == [6 + i, 0, 1]
        assert sum(g["first"][:2]) == 11
        assert r["repeat"]["summary"]["items"]["auto"][1] == 1
        assert sum(g["items"][s][0] for s in t.STATES) == 17
