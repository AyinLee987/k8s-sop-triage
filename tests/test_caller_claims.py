import json

import pytest

from scripts import caller_claims as c


@pytest.mark.parametrize(
    "a,b,strict,linked",
    [
        ("single_rec", "single_rec", "yes", "yes"),
        ("single_front", "single_front", "no", "no"),
        ("single_front", "single_rec", "?", "?"),
        ("single_rec", "cross_rec", "?", "yes"),
        ("cross_rec", "cross_rec", "no", "yes"),
        ("single_front", "cross_rec", "no", "?"),
        ("advice", "guess", "no", "no"),
        ("phase", "mixed", "?", "?"),
        ("number", "single_rec", "?", "?"),
    ],
)
def test_scope_of_the_question(a, b, strict, linked):
    assert c.judge(a, b, cross=False) == strict
    assert c.judge(b, a, cross=True) == linked


@pytest.mark.parametrize(
    "a,b,value",
    [
        ("yes", "?", 1),
        ("no", "yes", 2),
        ("?", "yes", -1),
        ("no", "?", -1),
        ("no", "no", 0),
    ],
)
def test_disputed_earlier_claim_cannot_be_skipped(a, b, value):
    assert c.earliest([a, b]) == value


def test_pending_review_keeps_pairing_private(tmp_path):
    group = {"01": ("session", 0, "ABC")}
    (tmp_path / "texts.jsonl").write_text(
        json.dumps({"id": "01", "text": "ABC"}), encoding="utf8"
    )
    result = {
        "id": "01",
        "state": "advice",
        "who": "unknown",
        "list": "none",
        "quote": "AB",
    }
    record = tmp_path / "votes.jsonl"
    record.write_text(json.dumps(result), encoding="utf8")
    assert c.read(tmp_path, group) == {("session", 0): ("advice", "none")}
    for data in (
        [],
        [result, result],
        [dict(result, id="3")],
        [dict(result, quote="AC")],
        [dict(result, who="rec")],
        [dict(result, extra="label")],
    ):
        record.write_text("\n".join(map(json.dumps, data)), encoding="utf8")
        with pytest.raises(ValueError):
            c.read(tmp_path, group)


def test_two_orders_without_replacement():
    records = {
        f"{i:02}": ({"versions": [f"one{i}", f"two{i}", "private"]}, {})
        for i in range(1, 25)
    }
    a, b = [c.packet(records, reader) for reader in "ab"]
    assert len(a) == 48 and a.keys() == b.keys() and a != b
    assert set(a.values()) == set(b.values()) and "private" not in repr(a)
