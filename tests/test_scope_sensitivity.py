"""Only synthetic traces. Separate report shape, all secondary roles and actual proposal eligibility."""

import json
from copy import deepcopy

import pytest
from test_claim_focus_guards import _answer
from test_review_scope_trial import _case

from scripts.scope_sensitivity import _compare, select
from triage import claim_focus


def _check(raw, roles, *, shape, trial, secondary, readable=True):
    original = deepcopy(raw)
    result = select(raw)
    assert raw == original
    assert result["readable"] is readable
    assert result["roles"] == roles
    assert result["shape"] == shape
    assert result["trial"] == trial
    assert result["secondary"] == secondary


@pytest.mark.parametrize("card", [True, False], ids=["payment", "shipping"])
def test_qualifying_investigation_selects_the_second_item_without_editing_the_original(card):
    _check(_case(card), ["primary", "secondary"], shape=[2], trial=[2], secondary=[2])


@pytest.mark.parametrize("damage", ["no_failure", "nonzero", "confirmed_effect", "ambiguous"])
def test_same_report_shape_without_sufficient_support_for_the_trial(damage):
    raw = _case(False)
    report = json.loads(raw["result"])
    if damage == "no_failure":
        # The first query now shows the same successful checkout as the comparison page.
        result = raw["tool_calls"][0]["result"]
        result["data"] = raw["messages"][2]["content"] = raw["messages"][4]["content"]
    elif damage == "nonzero":
        raw["tool_calls"][0]["result"]["return_code"] = 1
    elif damage == "confirmed_effect":
        report["explanation"] = "复测确认 shippingservice 导致下单额外延迟 120 毫秒。"
    else:
        report["root_causes"][1]["object"] = "shippingservice（frontend）"
    _answer(raw, report)
    _check(raw, ["primary", "secondary"], shape=[2], trial=[], secondary=[2])


def test_even_a_separated_failure_cannot_move_when_another_field_refers_to_its_number():
    raw = _case(False)
    report = json.loads(raw["result"])
    report["explanation"] = "另见根因二。"
    _answer(raw, report)
    assert claim_focus.project(raw)["state"] == "separated"
    _check(raw, ["primary", "secondary"], shape=[2], trial=[], secondary=[2])


@pytest.mark.parametrize(
    ("layout", "roles", "selected"),
    [
        ("multiple", ["primary", "secondary", "secondary"], [2, 3]),
        ("reversed", ["secondary", "primary"], [1]),
        ("single", ["primary"], []),
    ],
)
def test_secondary_baseline_is_independent_of_count_and_position(layout, roles, selected):
    raw = _case(False)
    report = json.loads(raw["result"])
    roots = report["root_causes"]
    if layout == "multiple":
        roots.append({**roots[1], "object": "frontend", "explains": "另一次观察。"})
    elif layout == "reversed":
        roots.reverse()
    else:
        roots.pop()
    _answer(raw, report)
    _check(raw, roles, shape=[], trial=[], secondary=selected)


@pytest.mark.parametrize("raw", [{"result": "not valid JSON"}, {**_case(True), "record_only": True}])
def test_blocked_investigations_do_not_contribute_even_to_the_shape_baseline(raw):
    _check(raw, [], shape=[], trial=[], secondary=[], readable=False)


@pytest.mark.parametrize(
    ("matches", "total", "passed", "bounds", "eligible"),
    [
        (True, 1, False, [True, True], (1, 1)),
        (True, 1, False, [False, True], (0, 1)),
        (True, 1, False, [False, False], (0, 0)),
        (True, 2, False, [True, True], (0, 0)),
        (False, 1, False, [True, True], (0, 0)),
        (False, 0, True, [True, True], (0, 0)),
    ],
)
def test_no_credit_for_unmatched_extra_remaining_extra_or_mechanism_error(
    matches, total, passed, bounds, eligible
):
    trace = select(_case(True))
    frozen = {
        "original_pass": passed,
        "extras": total,
        "roots": [{"role": "primary", "same_service": False}, {"role": "secondary", "same_service": matches}],
        "without_extras": bounds,
    }
    result = _compare({"hidden-name": trace}, {"hidden-name": frozen})
    assert "hidden-name" not in json.dumps(result)
    assert result["new_judgments"] == 0
    assert result["secondary_in_readable_pass"] == int(passed)
    assert result["different_shape_and_trial"] == 0
    for row in result["policies"].values():
        assert row["unmatched_claims"] == int(not matches)
        assert row["selected_pass"] == int(passed)
        assert (row["eligible_low"], row["eligible_high"]) == eligible
