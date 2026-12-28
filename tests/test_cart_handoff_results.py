"""Revalidate every released observation against the corresponding clocks."""

import pytest

from scripts import cart_handoff as task
from scripts import cart_handoff_results as results
from scripts.harness_session import digest


def rows():
    out = []
    for j in task.tasks():
        r = task.grade(j, None)
        r.update(
            first=r["view1"],
            second=r["view2"],
            review=r["view2"],
            early=0,
            fields="-",
            stage=0,
            marked="-",
            tokens=1,
            digest=digest(j),
        )
        out.append(r)
    return out


def test_exact_screen_decisions_are_distinct_from_resolution():
    c = results.summarize(rows())
    assert c["all"]["first_exact"] == 20
    assert c["all"]["with_error"] == 0
    assert c["complete"]["clean_completion"] == 6
    assert c["repeat"]["clean_completion"] == 0
    assert c["pairs"]["second_resolved_delta"] == 6
    assert c["pairs"]["second_both"] == 10


def test_correcting_unsupported_guesses_and_false_alarm():
    data = rows()
    slot = next(
        r
        for r in data
        if r["mode"] == "complete" and r["view1"] == "S??" and r["truth"] == "SLS"
    )
    slot.update(first="SLL", early=1, fields="ar", stage=1, marked="ar", review="SS?")
    again = next(
        r for r in data if r["request"] == slot["request"] and r["mode"] == "repeat"
    )
    again.update(stage=2, marked="g")
    c = results.summarize(data)
    a = c["all"]
    assert a["with_error"] == a["located"] == a["false_alarm"] == 1
    assert a["first_guess_right_fields"] == a["first_guess_wrong_fields"] == 1
    assert a["reread_corrected"] == 2
    assert a["review_lost_supported"] == 2 and a["review_new_error"] == 1
    assert c["pairs"]["review_repeat_only"] == 1
    assert c["pairs"]["review_resolved_delta"] == 5


def test_losing_a_guess_is_not_repairing_it():
    data = rows()
    slot = next(r for r in data if r["mode"] == "repeat" and r["view1"] == "S??")
    slot.update(first="SL?", early=1, fields="a")
    c = results.summarize(data)["repeat"]
    assert c["reread_to_unknown"] == 1 and not c["reread_corrected"]
    assert c["with_error"] == 1 and not c["located"]


def test_keep_missing_turn_in_denominator():
    data = rows()
    data[0].update(
        dict.fromkeys(
            ("first", "second", "review", "early", "fields", "stage", "marked"),
            "invalid",
        )
    )
    count = results.summarize(data)
    assert count["all"]["planned"] == 20 and count["all"]["valid"] == 19
    assert count["pairs"]["invalid"] == 1


@pytest.mark.parametrize(
    "field,bad",
    [
        ("view1", "BAD"),
        ("truth", "???"),
        ("fields", "g"),
        ("marked", "rr"),
        ("stage", 3),
        ("digest", "X"),
        ("mode", "invalid"),
        ("review", "---"),
    ],
)
def test_tampering(field, bad):
    data = rows()
    data[0][field] = bad
    with pytest.raises(ValueError):
        results.summarize(data)


def test_no_unpaired_decisions():
    data = rows()
    for bad in (data[:-1], [*data, data[-1]]):
        with pytest.raises(ValueError):
            results.summarize(bad)
    data[0]["digest"] = data[1]["digest"]
    with pytest.raises(ValueError):
        results.summarize(data)


def test_release_counts_and_resolution_delta():
    counts = results.summarize(results.read())
    combined = counts["all"]
    assert combined["planned"] == combined["valid"] == combined["review_exact"] == 20
    assert combined["first_exact"] == combined["second_exact"] == 20
    assert not combined["with_error"] and not combined["false_alarm"]
    assert counts["complete"]["clean_completion"] == 6
    assert not counts["repeat"]["decidable_gain"]
    assert counts["pairs"]["first_equal"] == 10
    assert counts["pairs"]["review_resolved_delta"] == 6
