import pytest

from scripts import review_shipping_order as a


@pytest.mark.parametrize(
    ("note", "expected"),
    [
        ("nn", "absent"),
        ("uu", "unclear"),
        ("bn", "compatible"),
        ("ba", "compatible"),
        ("na", "compatible"),
        ("bb", "conflict"),
        ("an", "conflict"),
        ("nm", "conflict"),
        ("ma", "conflict"),
    ],
)
def test_order_on_success(note, expected):
    assert a.tag([note, note]) == expected


def test_uncertainty_not_resolved_by_guess():
    assert a.tag(["bb", "bu"]) == "disputed"
    for pair in (["nn"], ["nn", "n"], ["nc", "nn"]):
        with pytest.raises(ValueError):
            a.tag(pair)


def test_screen_is_not_a_contradiction():
    assert a.screen({"gap": "先确认付款是否成功", "request": "再查 ShipOrder"}) == "011"
    assert a.screen({"gap": "配送时长不明", "request": "另查 Charge"}) == "001"
    assert a.screen({"gap": "发货、运费报价", "request": "支付前后都核对"}) == "111"


def test_public_audit():
    d = a.check()
    assert d["summary"]["sources"] == 20
    assert d["summary"]["conflicts"] == ["e27ffdb0d"]
    assert d["summary"]["batches"]["298"]["also_passed"] == 1
    assert d["witness"]["review_span"] == [0, 34]
    del d["panels"][0]["e27ffdb0d"]
    with pytest.raises(ValueError):
        a.derive(d)
