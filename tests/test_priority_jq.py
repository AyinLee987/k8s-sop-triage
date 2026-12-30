"""Ensure query-risk hints cannot consume a second interruption or use future replies."""

import json

import pytest

from scripts import priority_jq as study


def test_same_batch_union_can_add_an_extra_alert_but_no_future_statement():
    risks = {2: study.ADDRESS, 3: study.FALLBACK, 5: study.ADDRESS}
    order = {1: 1, 2: 1, 3: 2, 4: 3, 5: 4}
    assert study.merge(order, [1], risks, study.SCHEMES["both"]) == [1, 2]
    assert study.merge(order, [1], risks, (study.FALLBACK,)) == [1]
    assert study.merge(order, [4], risks, (study.ADDRESS,)) == [2]
    assert study.merge(order, [], risks, ()) == []
    with pytest.raises(ValueError):
        study.merge(order, [1, 4], risks, ())


def test_extra_empty_warning_loses_exactness_but_not_coverage():
    rows = [
        {"turn": 1, "issued": 1, "outcome": "bad_time"},
        {"turn": 1, "issued": 2, "outcome": "empty"},
    ]
    choices = study.selected(rows, {"base": [1], "both": [1, 2]})
    assert choices["base"]["label"] == "exact"
    assert choices["both"] == {
        "ids": [1, 2],
        "label": "partial",
        "unrejected": 1,
        "covers": True,
    }


@pytest.mark.parametrize(
    ("diagnostic", "ok"),
    [
        (
            'jq expression failed. jq: error (at <stdin>:1): Cannot index string with string "ip"',
            True,
        ),
        (
            'jq expression failed. jq: error (at <stdin>:1): Cannot index string with string "other"',
            False,
        ),
        (
            "jq expression failed. jq: error (at <stdin>:1): null (null) has no keys",
            False,
        ),
        ("jq expression failed. jq: error: syntax error, unexpected //,", False),
    ],
)
def test_diagnostic_must_name_the_same_symptom(diagnostic, ok):
    text = json.dumps({"stderr": diagnostic})
    assert study.confirm(study.ADDRESS, "jq_runtime", text) is ok
    assert not study.confirm(study.ADDRESS, "empty", text)


def test_risk_summary_retains_counterexample_and_primary_sensitivity():
    data = study.verified()
    for k in ("pilot", "learn"):
        group = data[k]
        assert study.summarize(group["cases"]) == group["summary"]
        assert study.sensitivity(group["cases"]) == group["sensitivity"]
    assert data["learn"]["sensitivity"]["new_coverage"] == 2
    assert data["pilot"]["summary"]["both"]["gains"] == 2
    assert data["learn"]["summary"]["both"]["losses"] == 1
    assert data["learn"]["summary"]["both"]["only_unrejected"] == 0
