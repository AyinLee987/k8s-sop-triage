"""Test visible support separately from correctness across the finite request panel."""

import json

import pytest
from test_cart_retry_probe import sample

from experiments.business import cart_retry_decisions as study
from experiments.business import cart_retry_desk as desk
from experiments.business.cart_retry_probe import Conditions


@pytest.fixture
def panel():
    return {t: sample(t) for t in desk.ALL}


@pytest.fixture
def data():
    return json.loads(study.DATA.read_text(encoding="utf-8"))


def test_recheck_frozen_sol_queries_and_astra_review(data, panel):
    assert study.summarize(panel, data) == {
        "tickets": 7,
        "first": {
            "supported": 25,
            "hold": 3,
            "complete_reports": 4,
            "wrong_reports": 0,
            "justified_reports": 7,
            "trials": 5,
        },
        "final": {
            "supported": 28,
            "complete_reports": 7,
            "wrong_reports": 0,
            "justified_reports": 7,
            "trials": 11,
        },
        "transitions": {
            "supported_to_supported": 25,
            "hold_to_supported": 3,
            "review_addition": 3,
            "review_unchanged": 4,
        },
    }


@pytest.mark.parametrize("key", ["actor", "judge", "effort"])
def test_different_role_metadata_rejected(data, panel, key):
    data[key] = "other"
    with pytest.raises(ValueError):
        study.summarize(panel, data)


def test_double_barrier_hides_failure_duration_even_after_single_change(panel, data):
    trial = Conditions(True, True, True)
    record = data["investigations"]["7823"]
    a = record["replies"][0]
    receipts = record["receipts"]
    assert study.possible(panel, receipts[:3]) == {trial, Conditions(False, True, True)}
    assert study.possible(panel, receipts[:4]) == {trial}
    assert study.score(panel, trial, receipts[:3], a)["fix"] == "hold"
    assert study.score(panel, trial, receipts[:4], a)["fix"] == "miss"
    assert study.score(panel, trial, receipts[:3], dict(a, fix="both"))["fix"] == "guess"
    assert study.score(panel, trial, receipts[:3], dict(a, fix="none"))["fix"] == "wrong"
    assert study.score(panel, trial, receipts[:4], dict(a, fix="both"))["fix"] == "supported"


@pytest.mark.parametrize(
    "key,value", [("n", True), ("disable", 0), ("early", 1), ("fix", "all"), ("basis", "")]
)
def test_strict_answer_schema(panel, data, key, value):
    data["investigations"]["3296"]["replies"][0][key] = value
    with pytest.raises(ValueError):
        study.summarize(panel, data)


@pytest.mark.parametrize(
    "key,value", [("trial_HTTP", 500), ("step", True), ("case", "open"), ("action", "open")]
)
def test_discard_inconsistent_or_leaking_receipts(panel, data, key, value):
    data["investigations"]["3296"]["receipts"][2][key] = value
    with pytest.raises(ValueError):
        study.summarize(panel, data)


def test_matched_ticket_required_not_just_valid_in_another_environment(panel, data):
    data["investigations"]["9241"] = data["investigations"]["3296"]
    with pytest.raises(ValueError):
        study.summarize(panel, data)


def test_actual_unrestricted_attempts_not_logical_span_count(data, panel):
    record = data["investigations"]["9742"]
    t = Conditions(False, False, False)
    assert study.truth(panel, t) == {"n": 3, "disable": False, "early": False, "fix": "none"}
    assert len(study.possible(panel, record["receipts"][:1])) == 7
    assert study.possible(panel, record["receipts"][:2]) == {t}
    record["replies"][0]["n"] = 1
    total = study.summarize(panel, data)
    assert total["first"]["wrong_reports"] == 1
    assert total["transitions"]["wrong_to_supported"] == 1


def test_no_hidden_success_by_only_reporting_live_tickets(panel, data):
    del panel[Conditions(True, False, False)]
    with pytest.raises(ValueError):
        study.summarize(panel, data)
