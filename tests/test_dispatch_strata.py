import pytest

from scripts import dispatch_strata as g


def strata():
    rows = {
        k: {
            r: {"dispatch": "hold" if k == "held" else "send", "service": name}
            for r in g.a.ORIGINS
        }
        for k, name in [
            ("a", "red"),
            ("b", "red"),
            ("c", "red"),
            ("d", "blue"),
            ("held", "red"),
        ]
    }
    sources = {}
    for r in g.a.ORIGINS:
        chosen = {
            "first": ["c"],
            "A1": ["b", "a"],
            "B1": ["d"],
            "A2": ["c"],
            "B2": ["d"],
        }[r]
        failed = {
            "first": ["a", "d"],
            "A1": ["a"],
            "B1": ["a", "d"],
            "A2": ["a"],
            "B2": [],
        }[r]
        sources[r] = {
            "send": 4,
            "wrong_cases": failed,
            "methods": {"B": {"selected": chosen}},
        }
    return rows, sources


def test_condition_on_each_origin_and_service():
    x = g.within(*strata(), "B")
    assert x["sources"]["first"]["strata"]["red"] == {
        "n": 3,
        "selected": 1,
        "wrong": 1,
        "caught": 0,
    }
    assert x["first"] == {"expected_visits": 1 / 3, "expected_tickets": 1 / 3}
    assert x["later"]["expected_visits"] == 2
    assert x["later"]["expected_tickets"] == pytest.approx(
        1 + 1 - (1 - 2 / 3) * (1 - 1 / 3)
    )


@pytest.mark.parametrize("selected", [["held"], ["c", "c"], ["other"]])
def test_no_replacements_or_held_slots(selected):
    rows, sources = strata()
    sources["first"]["methods"]["B"]["selected"] = selected
    with pytest.raises(ValueError):
        g.within(rows, sources, "B")
