from scripts import checkout_query_replay as a


def test_no_new_cost_for_declining_an_option():
    one = {"base": "??-", "relations": {"count": "M", "all": "M", "preserve": "mixed"}}
    assert set(a.apply(one, "logs").values()) == {"logs"}
    assert set(a.apply(one, None).values()) == {None}
    assert a.apply(one, "C") == {"preserve": "C", "count": "M", "all": "M"}
    assert set(a.apply({**one, "base": "---"}, "C").values()) == {"logs"}


def test_prospective_choices():
    d = a.check()
    assert len(d["ledger"]) == 72
    assert set(d["ledger"]["44"].values()) == {None}
    assert set(d["ledger"]["29"].values()) == {"logs"}
    assert d["counts"]["preserve"]["lost_visible"] == 0
    assert sum(v["records"] for v in d["effects"].values()) == 72
