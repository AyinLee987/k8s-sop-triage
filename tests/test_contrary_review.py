"""Offline checks for pair localization, abstentions and reporting limits."""

import pytest

from scripts import contrary_review as r

PAIR = {
    "root": 0,
    "alt": 1,
    "label": "B",
    "field": "evidence.1",
    "claim": "只能是甲",
    "open": "无法区分",
    "reason": "归属",
}
KEY = ("case", 0, 1)
ITEM = {
    "cause": "原因",
    "explains": "说明",
    "evidence": ["观察", "只能是甲"],
    "alternatives": [{}, {"why_not_ruled_out": "无法区分甲乙"}],
}
REF = ("B", "evidence.1", 0, 4, 0, 4)


def emit(pairs, ref=REF):
    return list(r.classify("case", {KEY[:2]: ITEM}, {KEY: ref}, {"pairs": pairs}))


@pytest.mark.parametrize(
    ("change", "label"),
    [
        ({}, "both"),
        ({"open": "无法"}, "partial"),
        ({"label": "A"}, "different"),
        ({"claim": "无", "open": "无"}, "off"),
        ({"field": "evidence.0", "claim": "观察"}, "different"),
        ({"alt": True}, "invalid"),
        ({"alt": -1}, "invalid"),
        ({"root": 1}, "invalid"),
        ({"reason": ""}, "invalid"),
        ({"field": "evidence.-1"}, "invalid"),
    ],
)
def test_bound_to_alternative_type_field_and_citations(change, label):
    assert emit([PAIR | change])[0][-1] == label


def test_extras_abstentions_and_limit():
    assert emit([])[0][-1] == "empty"
    assert [row[-1] for row in emit([PAIR, PAIR])] == ["both", "repeat"]
    assert emit([PAIR], ("U", "", -1, -1, -1, -1))[0][-1] == "unsettled"
    assert emit([PAIR], ("N", "", -1, -1, -1, -1))[0][-1] == "extra"
    with pytest.raises(ValueError):
        emit([PAIR] * 4)


def test_reference_includes_unknown_without_inventing_a_target():
    from collections import Counter

    refs = r.reference()
    assert Counter(v[0] for v in refs.values()) == {"N": 28, "U": 1, "A": 1, "B": 2}
    assert len({key[0] for key, v in refs.items() if v[0] in ("A", "B")}) == 2


def test_public_review_preserves_a_type_difference_and_one_unsettled_item():
    import csv
    from collections import Counter

    with (r.c.ROOT / "CONTRARY_REVIEW.csv").open(encoding="utf8", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        assert tuple(reader.fieldnames) == r.FIELDS
    refs = r.reference()
    assert len({v["run"] for v in rows}) == len({v["event_sha256"] for v in rows}) == 20
    assert Counter(v["score"] for v in rows) == {
        "both": 2,
        "different": 1,
        "unsettled": 1,
        "empty": 17,
    }
    for v in rows:
        if v["score"] == "empty":
            assert int(v["index"]) == 0
            continue
        key = (v["run"], int(v["root"]), int(v["alt"]))
        ref = refs[key]
        if ref[0] == "U":
            assert v["score"] == "unsettled"
            continue
        assert ref[0] in ("A", "B") and ref[1] == v["field"]
        assert (ref[0] != v["label"]) == (v["score"] == "different")
        assert int(v["left"]) <= ref[2] < ref[3] <= int(v["right"])
        assert int(v["begin"]) <= ref[4] < ref[5] <= int(v["end"])
