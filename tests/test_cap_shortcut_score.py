"""R354 synthetic CPU signatures and predictions."""

import json
from copy import deepcopy

import pytest

from scripts.cap_shortcut_score import evaluate


def row(signature, chosen, split="validation"):
    return {
        "split": split,
        "signature": signature,
        "choices": {
            "threshold": chosen,
            "all_containers": ["proxy"],
            "min": ["cart", "api"],
            "drop": None,
            "empty": [],
        },
    }


@pytest.fixture
def sample():
    truth = {str(i): ["cart"] if i % 2 else [] for i in range(7)}
    cases = {k: row("s" + k, list(v)) for k, v in truth.items()}
    cases["old"] = row("s0", [], "discovery")
    truth["old"] = []
    return cases, truth


def test_gate_is_by_validation_case_not_template(sample):
    cases, truth = sample
    cases["older"] = row("d", [], "discovery")
    truth["older"] = ["missing"]
    before = deepcopy(sample)
    out = evaluate(*sample)
    assert sample == before and out == json.loads(json.dumps(out))
    assert out["passed"] and out["validation"]["methods"]["threshold"]["exact"] == 7
    assert out["discovery"]["methods"]["threshold"]["miss_items"] == [
        ["older", "missing"]
    ]
    assert out["reused"] == ["0"] and len(out["novel"]) == 6
    assert out["templates"]["n"] == 8 and out["all"]["n"] == 9
    assert out["templates"]["members"]["s0"] == ["0", "old"]


def test_tied_min_counts_all_candidates_and_none_is_not_empty(sample):
    result = evaluate(*sample)["validation"]
    methods = result["methods"]
    assert methods["min"]["hit"] == 3 and methods["min"]["extra"] == 11
    assert len(methods["min"]["multiple_cases"]) == 7
    assert result["cpu"]["methods"]["empty"]["miss"] == 3
    assert result["no_cpu"]["methods"]["empty"]["exact"] == 4
    assert methods["drop"]["unknown"] == 7
    assert methods["drop"]["exact"] == methods["drop"]["miss"] == 0


def test_template_conflicts_excluded_and_varying_control_unknown(sample):
    cases, truth = sample
    cases["old"]["choices"]["all_containers"] = []
    cases["1"]["signature"] = "s2"
    out = evaluate(cases, truth)
    t = out["templates"]
    assert t["conflicts"] == {"s2": ["1", "2"]}
    assert t["scored"]["n"] == t["n"] - 1
    assert t["ambiguous"]["all_containers"] == ["s0"]
    assert t["scored"]["methods"]["all_containers"]["unknown"] == 1


@pytest.mark.parametrize("bad", [None, ["x"]])
def test_unverified_or_false_alarm_fails_gate(sample, bad):
    sample[0]["0"]["choices"]["threshold"] = bad
    assert not evaluate(*sample)["passed"]


def test_both_classes_and_size_required(sample):
    cases, truth = sample
    subset = {k: v for k, v in cases.items() if k != "1"}
    assert not evaluate(subset, {k: truth[k] for k in subset})["passed"]
    for k, v in cases.items():
        truth[k] = []
        v["choices"]["threshold"] = []
    assert not evaluate(cases, truth)["passed"]
