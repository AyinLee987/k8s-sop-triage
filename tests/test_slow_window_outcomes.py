"""A retained decision, an abstention and a corrected table have separate denominators."""

import pytest

from scripts import slow_window_outcomes as score


def test_same_ticket_has_one_ordinary_and_one_explained_review():
    results = score.run()
    ordinary, explained, all_rows = (results[k] for k in ("ordinary", "explanation", "all"))
    assert ordinary + explained == all_rows
    assert ordinary["sessions"] == explained["sessions"] == 4
    assert all_rows["before_unknown"] == 7 and all_rows["before_correct"] == 1
    assert all_rows["spontaneous_with_source"] == all_rows["harmed"] == 0
    assert ordinary["complete"] == 0 and ordinary["after_correct"] == 1
    assert ordinary["after_unknown"] == 3 and ordinary["reframed"] == 1
    assert explained["complete"] == explained["after_correct"] == 4
    assert explained["corrected_table"] == 1 and explained["resolved_dual"] == 3
    assert all_rows["first_matched"] == 3 and all_rows["first_pending"] == 2
    assert all_rows["corrected_without_reserve"] == 0


@pytest.mark.parametrize(
    "old,new",
    [("#2", "#5"), ("144", "120"), ("1 of 120", "1 of 144"), ("| 120 |", "| 144 |"), ("第一轮", "第二轮")],
)
def test_substituting_numbers_sources_or_round_breaks_the_review(old, new):
    rounds = score.answers()["B2"]
    assert old in rounds[-1]
    rounds[-1] = rounds[-1].replace(old, new, 1)
    with pytest.raises(ValueError):
        score._check("B2", rounds)


def test_numbers_must_still_match_the_original_issuer_when_handing_off():
    rounds = score.answers()["B2"]
    rounds[0] = rounds[0].replace("#3", "#5", 1)
    with pytest.raises(ValueError):
        score._check("B2", rounds)


def test_conflicting_numbers_are_not_a_single_correct_decision():
    before = score.answers()["A1"]
    data = score._check("A1", before)
    assert data["before_unknown"] and data["resolved_dual"] and not data["corrected_table"]
    unresolved = score._check("B1", score.answers()["B1"])
    assert unresolved["first_referenced"] and not unresolved["complete"]
