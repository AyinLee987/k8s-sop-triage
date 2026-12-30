import pytest

from scripts import checkout_query_order as a


def test_equal_log_opposite_choice():
    pairs = a.pairs(190, 1, 20, 50)
    assert ("+--", "?--") in pairs and ("-?-", "-+-") in pairs
    assert a.compare(pairs) == {
        "preserve": "mixed",
        "count": "mixed",
        "all": "mixed",
        "opposite": True,
    }
    for (x, y), v in a.worlds(190, 1, 20, 50).items():
        _, c, e, r, d = v
        assert abs(sum(v) - 190) <= 20 and abs(r + d - 1) <= 20
        assert a.cells(190, 1, 20, c, e + r, 50) == (x, y)


def test_full_order_preference_can_sacrifice_a_decided_segment():
    cmp = a.compare({("+?-", "???"), ("??-", "++-")})
    assert cmp["all"] == "M" and cmp["preserve"] == "mixed"
    assert a.suggest("???", cmp, "C", "preserve") == "C"
    assert a.suggest("???", cmp, "C", "all") == "M"
    assert a.suggest("???", cmp, "logs", "count") == "logs"
    assert a.suggest("---", cmp, "M", "preserve") == "logs"


def test_missing_clock_and_invalid_inputs():
    assert a.pairs(None, None, 20, 50) == {
        (x, y) for x in ("+??", "-??") for y in ("?--", "???")
    }
    for values in ((1, None, 0, 5), (1, 2, -1, 5), (1, 1, 0, 0)):
        with pytest.raises(ValueError):
            a.pairs(*values)
    assert not a.pairs(30, 40, 1, 10)


def test_actual_pair_lies_in_each_previous_set():
    ref = a.b.check()
    data = a.derive()
    for ms in data:
        for r, truth in zip(data[ms]["rows"], ref[ms]["rows"], strict=True):
            assert (truth["C"][0], truth["M"][0]) in {
                (v[0], v[1]) for v in r["possible"]
            }
            assert truth["logs"][0] == r["base"]


def test_replay():
    d = a.check()
    assert d["20"]["counts"]["opposite"]["True"] == 37
    assert d["20"]["counts"]["preserve"] == {"mixed": 49, "tie": 11, "M": 12}
    assert d["50"]["counts"]["preserve"] == {"mixed": 72}
