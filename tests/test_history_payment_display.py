import pytest

from scripts import history_payment_display as d


def test_consistent_order_and_ties():
    seq = [(1, 0, [12, 30], ""), (1, 1, [3, 27], ""), (2, 0, [3, 19], "")]
    assert d.select(seq, "report") == seq[:1]
    assert d.select(seq, "root") == [seq[0], seq[2]]
    assert d.select(seq, "position") == [seq[1]]
    assert d.select([], "position") == []
    with pytest.raises(ValueError):
        d.select(seq, "n/a")


def test_checked_display():
    result = d.compare(d.h.get(d.a.DOC), d.h.get(d.FILE))
    c = result["display"]
    assert {k: v["alerts"] for k, v in c.items()} == {
        "all": 407,
        "report": 32,
        "position": 32,
        "root": 56,
        "two": 112,
    }
    assert c["all"]["strict"] == c["root"]["strict"] == 2
    assert c["position"]["line"] == 1
    assert c["report"]["strict"] == c["position"]["strict"] == 0
    assert c["all"]["ship_hit"] == 0 and len(result["previous"]) == 2
    assert result["shipping"] == {"endpoint": 6, "rpc": 6, "fraction": 6}
    assert c["root"]["true"] == 46
