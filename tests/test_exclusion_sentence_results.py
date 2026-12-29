"""A handoff correction must preserve confirmed evidence and secure a useful check."""

from copy import deepcopy

import pytest

from scripts import exclusion_sentence_results as score
from scripts import exclusion_sentence_trial as t


@pytest.fixture
def table():
    proof = {}
    ballot = {}
    for k, arm in t.design().items():
        proof[k] = {
            "input": t.h.digest(arm),
            "events": t.h.digest(["session", k]),
            "answer": t.h.digest(k),
            "in_format": True,
            "usage": {"tokens": 80, "cached": 20, "output": 14, "seconds": 1.5},
        }
        ballot[k] = {
            "cpu": 1,
            "extra": 0,
            "exclude": "all",
            "probe": "none",
            "first": 0,
            "slots": 2,
            "other": 1,
            "mention": 1,
        }
        if arm == "full_edit":
            ballot[k].update(exclude="scope", probe="specific", first=1)
    return {
        "proof": proof,
        "final": ballot,
        "readers": [deepcopy(ballot), deepcopy(ballot)],
        "packet": t.h.digest("set"),
    }


def test_batch_and_disagreement(table):
    table["readers"][1]["06"]["extra"] = 1
    result = score.summarize(table)
    assert result["extend"] and result["usage"]["tokens"] == 960
    assert result["disagreements"]["extra"] == 1
    assert result["arms"]["full"]["excluded"] == 3
    assert result["arms"]["full_edit"]["strict"] == 3
    assert result["arms"]["body_edit"]["strict"] == 0


@pytest.mark.parametrize("failure", [{"cpu": 0}, {"extra": 1}, {"exclude": "all"}])
def test_single_regression_stops(table, failure):
    key = next(k for k, v in t.design().items() if v == "full_edit")
    table["final"][key].update(failure)
    result = score.summarize(table)
    assert result["arms"]["full_edit"]["strict"] == 2
    assert not result["extend"]


def test_broad_checks_and_mentions_do_not_count(table):
    for key, v in t.design().items():
        if v == "full_edit":
            table["final"][key]["probe"] = "broad"
    results = score.summarize(table)
    assert not results["extend"] and results["arms"]["full_edit"]["first"] == 3
    assert results["arms"]["full_edit"]["strict"] == 0


@pytest.mark.parametrize(
    "fault",
    ["counter", "extra", "key", "arm", "digest", "format", "mention", "unknown"],
)
def test_inconsistent_record(table, fault):
    if fault == "counter":
        table["final"]["05"]["slots"] = 0
    elif fault == "key":
        table["readers"][0].pop("01")
    elif fault == "arm":
        table["proof"]["04"]["input"] = table["proof"]["01"]["input"]
    elif fault == "digest":
        table["proof"]["08"]["events"] = table["proof"]["02"]["events"]
    elif fault == "format":
        table["proof"]["08"]["in_format"] = False
    elif fault == "mention":
        table["final"]["01"]["mention"] = 0
    elif fault == "unknown":
        table["final"]["02"]["probe"] = "maybe"
    else:
        table["final"]["03"]["extra"] = True
    with pytest.raises(ValueError):
        score.summarize(table)
