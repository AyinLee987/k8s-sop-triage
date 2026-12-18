"""Guard denominators, exact attribution and the negative result before integration."""

from copy import deepcopy

import drift_payment_pairs as suite
import pytest
from drift_median_cases import _score


def test_independent_round_retains_both_authors_and_both_sides():
    result = suite.evaluate()
    assert len(result["results"]) == 20
    assert result["scores"] == {
        "sentence": {"miss": 10, "quiet": 10},
        "numeric": {"exact": 10, "false_alarm": 7, "quiet": 3},
        "bound": {"miss": 10, "quiet": 10},
    }
    assert result["bound_by_source"] == {s: {"miss": 5, "quiet": 5} for s in "ab"}


@pytest.mark.parametrize("field,value", [("cause", 184), ("explains", 143)])
def test_wrong_location_or_value_is_not_a_hit(field, value):
    first = next(suite.cases())
    assert _score(first, {"field": "root_causes.0." + field, "median_ms": value}) == "wrong"


@pytest.mark.parametrize("edit", ["count", "both", "bool", "key", "value", "changed_evidence"])
def test_broken_pair_is_rejected_before_scoring(edit):
    pair = deepcopy(list(suite.cases())[:2])
    pos, neg = pair
    if edit == "count":
        pair.pop()
    elif edit == "both":
        neg["error"] = True
    elif edit == "bool":
        pos["error"] = 1
    elif edit == "key":
        pos["field"] = "explains"
    elif edit == "value":
        pos["median"] = 184
    else:
        neg["report"]["root_causes"][0]["evidence"][0] += "x"
    with pytest.raises(ValueError):
        suite._validate_pair(pair)
