"""Repeat the scoring step without asking a model for another opinion."""

import copy
import json

import pytest

from experiments.log_sample import claim_trial as trial
from triage.holmes_io import read_response


def annotations():
    return read_response(trial.FIXTURES / "visible_annotations.json")


def test_blind_input_has_only_sentences_and_opaque_tickets():
    labels = trial.cases()
    plain = trial.inputs()
    assert len(plain) == 116 and set(plain) == set(annotations())
    assert all(plain[k] == v["why"] for k, v in labels.items())
    assert all(len(k) == 9 and k.isalnum() for k in plain)
    assert not any(key in json.dumps(plain) for key in ("conflicts", "rationale", "visible_holdout"))


def test_saved_predictions_use_the_same_pair_and_reproduce_the_counts():
    answers = annotations()
    original = copy.deepcopy(answers)
    data = trial.evaluate(answers)
    assert answers == original
    matrices = data["matrices"]
    assert matrices["visible_holdout"]["expanded"] == {"tp": 1, "fp": 1, "fn": 29, "tn": 29}
    for bank, tp, positive, negative in [("visible_holdout", 14, 30, 30), ("visible_claims", 21, 24, 32)]:
        assert matrices[bank]["extracted"] == {"tp": tp, "fp": 0, "fn": positive - tp, "tn": negative}
        assert matrices[bank]["direct"] == {"tp": positive, "fp": 0, "fn": 0, "tn": negative}
        assert matrices[bank]["both"] == matrices[bank]["extracted"]
        assert len(data["disputed_tickets"][bank]) == positive - tp


@pytest.mark.parametrize("bad", ["missing", "extra", "unrecognized", "wrong_key", "wrong_shape"])
def test_corrupt_annotations_fail_closed(bad):
    data = annotations()
    key = next(iter(data))
    if bad == "missing":
        del data[key]
    elif bad == "extra":
        data["other"] = data[key]
    elif bad == "unrecognized":
        data[key]["direct"] = "maybe"
    elif bad == "wrong_key":
        data[key]["explanation"] = "hidden"
    else:
        data[key] = []
    with pytest.raises(ValueError):
        trial.evaluate(data)
