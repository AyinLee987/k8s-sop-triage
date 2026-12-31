import json

import pytest

from scripts.second_service_score import evaluate


def pair(arms):
    truth = {k: {"a": "cpu", "b": "network"} for k in "xy"}
    votes = {
        k: {a + r: ["b"] if a == arms[0] else ["b", "a"] for a in arms for r in "12"}
        for k in truth
    }
    return votes, truth


def singles(arms):
    truth = {str(i): {"t": "other"} for i in range(9)}
    votes = {k: {a + r: ["t"] for a in arms for r in "12"} for k in truth}
    return votes, truth


def test_hint_skips_grid_only_with_four_exact_votes():
    votes, truth = pair("WQ")
    result = evaluate("hint", votes, truth)
    json.dumps(result)
    assert result["next"] == "confirm_hint" and not result["advance"]
    assert result["arms"]["Q"]["exact"] == ["x", "y"]
    assert result["changes"]["counts"]["added"] == 4
    votes["x"]["Q1"] = ["a", "b", "unrelated"]
    result = evaluate("hint", votes, truth)
    assert result["next"] == "grid"
    assert result["changes"]["extra"] == [["x", 1, "unrelated"]]


@pytest.mark.parametrize("picks", [[], ["a"], ["b", "wrong"], ["a", "b"]])
def test_hint_must_reproduce_network_only(picks):
    votes, truth = pair("WQ")
    votes["x"]["W2"] = picks
    result = evaluate("hint", votes, truth)
    assert result["valid"] and result["next"] is None
    assert result["arms"]["W"]["counts"]["empty"] == int(not picks)


def test_grid_requires_cpu_miss_in_each_case_and_all_exact():
    votes, truth = pair("QR")
    votes["x"]["Q1"] = ["a", "b"]
    votes["y"]["Q2"] = []
    result = evaluate("grid", votes, truth)
    assert result["next"] == "confirm_grid" and not result["advance"]
    assert result["arms"]["Q"]["counts"]["miss"] == 4
    votes["x"]["Q2"] = ["a", "wrong"]
    assert evaluate("grid", votes, truth)["next"] is None
    votes["x"]["Q2"] = ["b"]
    votes["y"]["R2"] = ["b"]
    assert evaluate("grid", votes, truth)["next"] is None


@pytest.mark.parametrize(
    ("stage", "arms"), [("confirm_hint", "WQ"), ("confirm_grid", "QR")]
)
def test_confirmation_checks_individual_services_per_repeat(stage, arms):
    votes, truth = singles(arms)
    left, right = arms
    votes["0"][left + "1"] = ["y"]
    votes["0"][right + "1"] = ["t", "y"]
    result = evaluate(stage, votes, truth)
    assert result["advance"] and result["next"] is None
    votes["0"][right + "1"] = ["t", "z"]
    result = evaluate(stage, votes, truth)
    assert result["changes"]["removed"] == [["0", 1, "y"]]
    assert result["changes"]["extra"] == [["0", 1, "z"]]
    assert not result["advance"]
    votes["0"][right + "1"] = ["t"]
    votes["0"][right + "2"] = []
    result = evaluate(stage, votes, truth)
    assert result["changes"]["lost"] == [["0", 2, "t"]]
    assert not result["advance"]


@pytest.mark.parametrize("stage", ["hint", "grid", "confirm_hint", "confirm_grid"])
def test_missing_does_not_credit_gain_or_switch_stage(stage):
    arms = "WQ" if stage.endswith("hint") else "QR"
    votes, truth = (singles if stage.startswith("confirm") else pair)(arms)
    key = next(iter(votes))
    votes[key][arms[0] + "1"] = None
    del votes[key][arms[1] + "2"]
    result = evaluate(stage, votes, truth)
    assert not result["valid"] and not result["advance"] and result["next"] is None
    assert result["arms"][arms[0]]["counts"]["invalid"] == 1
    assert result["changes"]["invalid"] == [[key, 1], [key, 2]]
    assert not any(k == key for k, _, _ in result["changes"]["added"])


def test_partial_confirmation_cannot_advance():
    votes, truth = singles("WQ")
    del votes["0"], truth["0"]
    result = evaluate("confirm_hint", votes, truth)
    assert not result["valid"] and not result["advance"]
