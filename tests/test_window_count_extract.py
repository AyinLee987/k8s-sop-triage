import pytest

from scripts import window_count_extract as x
from scripts import window_count_preview as p


@pytest.mark.parametrize(
    "token,value",
    [
        ("一千零六", 1006),
        ("一百零三", 103),
        ("九百八十七", 987),
        ("二十", 20),
        ("两千五百", 2500),
        ("十七", 17),
        ("一百一十四", 114),
        ("一千二", None),
        ("1,983", 1983),
        ("2，130", 2130),
        ("1000.5", None),
        ("1,23", None),
        ("1a", None),
        ("五五五", 555),
        ("九九万", None),
    ],
)
def test_numerals(token, value):
    assert x.integer(token) == value


TEXT = "近期下单慢。\n最近六分钟，结账服务 checkoutservice 有四十七行日志。"
ENTRY = {
    "service": "checkoutservice",
    "duration": "六",
    "number": "四十七",
    "quote": TEXT.splitlines()[-1],
}


def test_validate_and_bind():
    status, ref = x.anchor(TEXT, ENTRY)
    assert status == "accepted"
    assert TEXT[ref.left : ref.right] == ENTRY["quote"] and ref.line == 2
    assert ref.seconds == 360 and ref.value == 47
    for k in [0, 1]:
        page = p.Page(
            1,
            1,
            2,
            "checkoutservice",
            "checkoutservice-abcd-afr",
            360,
            0,
            47,
            47,
            k,
            False,
        )
        assert (p.bind(ref, [page], set()) is not None) == bool(k)


@pytest.mark.parametrize(
    ("entry", "error"),
    [
        ({"quote": "有四十七行日志。"}, "service"),
        ({"number": "47"}, "terms"),
        ({"duration": "七"}, "terms"),
        ({"duration": "四十七"}, "terms"),
        ({"number": "六"}, "terms"),
        ({"service": "frontend"}, "service"),
        ({"quote": " "}, "shape"),
        ({"quote": TEXT + "改写"}, "quote"),
        ({"number": True}, "shape"),
        ({"other": 1}, "shape"),
    ],
)
def test_do_not_repair_bad_extractions(entry, error):
    assert x.anchor(TEXT, ENTRY | entry) == (error, None)


def test_repeat_or_unknown():
    assert x.anchor(TEXT + TEXT, ENTRY) == ("quote", None)
    assert x.extract(TEXT, {"claims": []}) == ({}, [])
    assert x.extract(TEXT, None) == ({"invalid": 1}, [])


def test_table_boundary():
    from scripts import window_count_assessment as m

    page, control = m.paired("checkoutservice", 6, 47)
    assert page.high == 46 and control.high == 47
    frame = (TEXT, "checkoutservice", 6, 47, True)
    assert m.test_page(TEXT, {"claims": [ENTRY]}, frame) == (
        1,
        1,
        1,
        1,
        0,
        0,
        1,
        0,
        0,
        "",
        "",
    )
    rejected = ENTRY | {"quote": "内容改过了"}
    assert m.test_page(TEXT, {"claims": [rejected]}, frame)[:4] == (1, 1, 0, 0)
    assert m.test_page(TEXT, None, frame)[:4] == (1, 0, 0, 0)
    with pytest.raises(ValueError):
        m.test_page(TEXT + "!", None, frame)


def test_holdout_is_still_frozen():
    from scripts import window_count_assessment as m

    samples = m.labels()
    assert len(samples) == 36 and sum(item[-1] for item in samples.values()) == 18
    for text, svc, minutes, value, _ in samples.values():
        assert svc in text and minutes > 0 and value > 1


def test_published_holdout():
    from scripts import window_count_assessment as m

    decisions = m.verify()
    assert {k for k, (want, _, got, *_) in decisions.items() if want and not got} == {
        "a06",
        "c03",
    }
    assert {k for k, (want, _, got, *_) in decisions.items() if got and not want} == {
        "a10"
    }
    assert all(
        not rule and not same_rule and not same_model
        for _, rule, _, same_rule, same_model in decisions.values()
    )
