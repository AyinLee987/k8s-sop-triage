"""Trace grade quotes to answer text without changing the score or guessing intent."""

import pytest

from scripts import grade_visibility as g


def sample():
    return (
        "  body claim\n" + g.NOTE + "\narchived cause\n" + "```json\n"
        '{"explanation" : "a brace } here", "root_causes" : [ {"cause":"slow claim","object":"x"} ],'
        '"unexplained":["gap"]}\n```  '
    )


def test_structured_positions():
    text = sample()
    _, ranges = g.fields(text)
    for sub, field in [
        ("archived cause", "annex"),
        ("body claim", "body"),
        ("gap", "unexplained"),
        ("a brace } here", "explanation"),
        ("slow claim", "root_causes"),
        ("claim", "multiple"),
        ("ghost", "absent"),
        ('} ],"unexplained"', "outside"),
    ]:
        pos = g.locate(text, ranges, sub)
        assert pos[0] == field
        if len(pos) == 3:
            i, n = pos[1:]
            assert text.strip()[i : i + n] == sub


def test_repeated_body_and_annex():
    text = sample().replace("body claim", "archived cause")
    _, ranges = g.fields(text)
    assert g.locate(text, ranges, "archived cause") == ["multiple"]
    with pytest.raises(ValueError):
        g.fields(text + "trailing")


def test_whole_pass_is_distinct_from_target_match():
    row = {
        "active": [],
        "success": False,
        "grade": ["对", "对"],
        "quote": ["body", 0, 10],
        "withdrawal_why": False,
        "withdrawal_note": False,
    }
    data = g.summarize({"a": {"removed": [row, row]}})["removed"]
    assert data["not_visible_matched"] == 1 and data["hidden_pass"] == 0
    assert data["hidden_quotes"] == {"body": 2}


def test_invisible_scored_targets():
    values = g.check()["summary"]
    assert values["before"]["quotes"] == {"root_causes": 28}
    assert values["removed"]["hidden_quotes"] == {"body": 1, "explanation": 23}
    assert values["removed"]["visible"] == 0 and values["removed"]["hidden_pass"] == 4
    assert values["other"]["visible"] == values["other"]["matched"] == 3
