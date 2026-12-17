"""Do not infer a diagnosis correction from a numerical change."""

import copy

import pytest

from experiments.log_sample import ledger_score as audit

_ROWS = [(8, "O", 500, 180), (12, "P", 302, 181), (33, "O", 201, 121), (49, "P", 404, 100)]
_KEY = [2, 2, 1, 1, 1, 150.5, 181, 12, 33, 12]


def test_all_three_counterexamples_require_the_first_original_line_number():
    assert audit.reference(_ROWS) == _KEY
    assert audit.reference(list(reversed(_ROWS)) + [(60, "P", 200, 190)])[7:] == [12, 33, 12]
    assert audit.reference([]) == [0] * 5 + [None, None, "U", "U", "U"]
    assert audit.reference(_ROWS[:1])[7:] == ["T", "T", "T"]


@pytest.mark.parametrize("index", range(10))
def test_every_position_requires_a_matching_value_and_type(index):
    bad = _KEY.copy()
    bad[index] = True
    checks = audit.check(_ROWS, bad)
    assert checks.count(False) == 1 and not checks[index]


def test_same_initial_error_can_have_different_followups_and_a_claim_regression():
    groups = [{"A": _ROWS} for _ in range(3)]
    answers = copy.deepcopy(
        {"first": [{"A": _KEY.copy()} for _ in range(6)], "second": [{"A": _KEY.copy()} for _ in range(6)]}
    )
    for i in (0, 3):
        answers["first"][i]["A"][0] = 99
    answers["second"][0]["A"][0] = 100
    answers["second"][3]["A"][9] = "T"
    result = audit.score(groups, answers)
    assert result["paired_numbers"]["shared_error"] == result["paired_numbers"]["only_hint_fixed"] == 1
    assert result["arms"]["hint"]["numbers"]["repair_fraction"] == [1, 1]
    assert result["arms"]["review"]["numbers"]["repair_fraction"] == [0, 1]
    assert result["arms"]["review"]["claims"]["repair_fraction"] is None
    assert result["arms"]["hint"]["claims"]["lost"] == 1
    assert result["arms"]["hint"]["pages"]["wrong"] == 1


def test_an_empty_sheet_or_duplicated_position_cannot_supply_the_score():
    with pytest.raises(ValueError):
        audit.check(_ROWS, [])
    with pytest.raises(ValueError):
        audit.reference(_ROWS + _ROWS)
