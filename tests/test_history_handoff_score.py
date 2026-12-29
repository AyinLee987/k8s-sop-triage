import pytest

from scripts import history_handoff_score as a


def test_span():
    body = "ordinary evidence\n" * 74 + "对下单延迟贡献 0% 无影响，窗口之外。"
    i = body.index("贡献")
    assert not a.correct_span("shipping", body, None)
    assert not a.correct_span("shipping", body, [i + 1, i + 8])
    assert a.correct_span("shipping", body, [i - 3, i + 9])
    assert a.correct_span("shipping", body, [body.index("窗口"), len(body)])
    assert not a.cited(body, None)
    with pytest.raises(ValueError):
        a.cited(body, [0, 10])
    assert a.cited(body, [i - 3, i + 9])


def test_pairs_do_not_count_targets_or_missing():
    def row(x, y):
        return {"D": {"action": x}, "B": {"action": y}}

    rows = {
        ("FL10-r3", 1, 2): row("keep", "withdraw"),
        ("FV02-r1", 1, 2): row("keep", "verify"),
        ("FV02-r2", 1, 1): row("verify", "absent"),
        ("FV02-r3", 1, 2): row("verify", "withdraw"),
    }
    d = a.pair(rows, "D", "B")
    assert d["counts"] == {"keep>verify": 1, "unpaired": 1}
    assert d["shifts"] == [["FV02-r1", 1, 2, "keep", "verify"]]


def test_unstarted_has_no_hit_or_release():
    result = a.evaluate({"results": {}, "read": {}})
    assert not result["advance"] and not result["valid"]
    assert result["arms"]["D"]["all"]["absent"] == 18
    assert result["pairs"]["A>B"]["counts"]["unpaired"] == 18


def test_matched_arms_preserve_decisions_and_strict_locations():
    result = a.evaluate(a.h.get(a.DOC))
    arms = result["arms"]
    assert not result["valid"] and not result["advance"]
    assert result["cost"]["valid"] == 48
    assert [arms[k]["shipping"]["joint"] for k in a.t.ARMS] == [0, 2, 0, 2]
    assert [arms[k]["target"]["strict"] for k in a.t.ARMS] == [2, 0, 0, 0]
    assert [arms[k]["target"]["joint"] for k in a.t.ARMS] == [1, 0, 0, 0]
    assert all(
        v["target"]["line"] == 2 and not v["all"]["withdraw"] for v in arms.values()
    )
    assert [arms[k]["all"]["verify"] for k in a.t.ARMS] == [11, 8, 10, 9]
    assert sum(v["payment"]["verify"] for v in arms.values()) == 23
    assert (
        arms["S"]["validity"]["uncited_keep"]
        == arms["D"]["validity"]["uncited_verify"]
        == 1
    )
    assert result["pairs"]["A>B"]["counts"]["verify>keep"] == 2
