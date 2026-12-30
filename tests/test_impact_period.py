"""Only the requested row may support either quoted assessment."""

from collections import Counter

import pytest

from scripts import impact_period as q


def paper():
    return {
        "初稿": [
            {"index": 1, "role": "primary", "cause": "headline", "explains": "nothing"},
            {
                "index": 2,
                "role": "secondary",
                "cause": "earlier only",
                "explains": "small today or unknown today",
            },
            {
                "index": 3,
                "role": "secondary",
                "cause": "unrelated",
                "explains": "all global",
            },
        ]
    }


def answer():
    return {
        "items": [
            {"index": 2, "current": "small today", "outside": "earlier only"},
            {"index": 3, "current": "", "outside": ""},
        ]
    }


def test_two_independent_annotations_and_routes():
    marks = q.decode(paper(), "extract", answer())["evidence"]
    assert marks == [[2, ["explains", 0, 11], ["cause", 0, 12]], [3, [], []]]
    assert [q.route(*v[1:]) for v in marks] == ["review", "review"]
    assert q.route(marks[0][1], []) == "keep"
    assert q.route([], marks[0][2]) == "move"


@pytest.mark.parametrize(
    "wrong", ["today", "earlier", False, 2, "   ", "o", "headline", "global"]
)
def test_bad_references(wrong):
    raw = answer()
    raw["items"][0]["current"] = wrong
    if wrong == "earlier":
        raw["items"][0]["index"] = 3
    with pytest.raises(ValueError):
        q.decode(paper(), "extract", raw)


def test_secondary_order_and_missing_row():
    raw = answer()
    raw["items"].reverse()
    with pytest.raises(ValueError):
        q.decode(paper(), "extract", raw)
    raw["items"].pop()
    with pytest.raises(ValueError):
        q.decode(paper(), "extract", raw)


def test_fixed_split_and_pairing():
    d = q.design()
    cases = q.cases()
    assert len(d) == 116 and len(cases) == 29
    assert not {"FL04", "FL09"} & set(cases.values())
    assert Counter(tuple(cell) for cell in d.values()) == Counter(
        (k, a, r) for k in cases for a in q.ARMS for r in (1, 2)
    )
    assert sum(len(q.base.slots()[k]) for k in cases) == 37
