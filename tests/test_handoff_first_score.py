"""Synthetic 60-second tickets. No replay files or model calls."""

import json
from copy import deepcopy

import pytest

from scripts.handoff_first_score import score


def _rank(x="target", y="other", a=0.3, b=0.7):
    return {
        "60": {
            "metric": {"pick": x, "second": a},
            "trace": {"end_known": {"pick": y, "second": b}},
        }
    }


def _sample(n):
    keys = [f"q{i:03d}" for i in range(1, n + 1)]
    return (
        {k: {"service": "other", "dispatch": "send", "extra": "hidden"} for k in keys},
        {k: {"service": "target", "fault": "cpu"} for k in keys},
        {k: _rank() for k in keys},
    )


def test_counts_and_model_wins_use_valid_tickets_only():
    first, labels, ranking = _sample(5)
    first["q001"]["service"] = "target"
    first["q003"] = None
    first["q004"] = {"service": "target", "dispatch": "hold"}
    first["q005"]["dispatch"] = "hold"
    labels["q004"]["fault"] = labels["q005"]["fault"] = "delay"
    ranking.update(
        q001=_rank("other", "target"),
        q002=_rank(a=0.2, b=0.2),
        q003=_rank(y=None),
        q004=_rank(None, "target"),
        q005=_rank("other", "target", 0.0, 1.0),
    )
    saved = deepcopy((first, labels, ranking))
    out = score(first, labels, ranking)
    assert saved == (first, labels, ranking)
    assert "hidden" not in json.dumps(out)
    assert (out["n"], out["valid"], out["missing"]) == (5, 4, ["q003"])
    assert out["all"] == {
        "n": 4,
        "hit": 2,
        "wrong": ["q002", "q005"],
        "services": {"target": 2},
        "faults": {"cpu": 1, "delay": 1},
    }
    assert out["send"]["wrong"] == ["q002"]
    assert out["hold"]["wrong"] == ["q005"]
    assert out["by_service"]["target"]["hit"] == 2
    assert out["by_fault"]["cpu"] == {
        "n": 3,
        "valid": 2,
        "hit": 1,
        "send": 2,
        "send_wrong": 1,
        "hold": 0,
        "hold_wrong": 0,
    }
    assert out["by_fault"]["delay"]["hold_wrong"] == 1
    controls = out["baselines"]
    assert controls["metric"] == {
        "all_hit": 2,
        "valid_hit": 1,
        "win": ["q001", "q004"],
        "loss": ["q002"],
        "unavailable": ["q004"],
    }
    assert controls["trace"] == {
        "all_hit": 3,
        "valid_hit": 3,
        "win": [],
        "loss": ["q005"],
        "unavailable": ["q003"],
    }
    assert controls["combined"] == {
        "all_hit": 3,
        "valid_hit": 2,
        "win": ["q004"],
        "loss": ["q002"],
        "unavailable": ["q004"],
    }


def test_thresholds_count_true_services_among_errors_in_each_group():
    first, labels, ranking = _sample(6)
    first["q006"] = None
    first["q001"]["service"] = "another"
    labels["q001"]["fault"] = "loss"
    assert not score(first, labels, ranking)["advance"]
    labels["q001"]["service"] = "second"
    out = score(first, labels, ranking)
    assert out["advance"] and out["send_eligible"]
    first["q001"]["dispatch"] = "hold"
    first["q006"] = {"service": "other", "dispatch": "send"}
    out = score(first, labels, ranking)
    assert len(out["send"]["wrong"]) == 5
    assert out["advance"] and not out["send_eligible"]
    first["q005"] = first["q006"] = None
    assert not score(first, labels, ranking)["advance"]


def test_no_model_responses_do_not_turn_into_wrong_picks_or_baseline_wins():
    first, labels, ranking = _sample(6)
    labels["q001"]["service"] = "second"
    out = score(dict.fromkeys(first), labels, ranking)
    assert out["valid"] == out["all"]["hit"] == 0
    assert not out["all"]["wrong"] and not out["advance"]
    assert out["baselines"]["metric"]["all_hit"] == 5
    for row in out["baselines"].values():
        assert not row["win"] and not row["loss"] and not row["valid_hit"]


def test_reject_misaligned_inputs_or_invalid_dispatch():
    first, labels, ranking = _sample(1)
    with pytest.raises(ValueError):
        score(first, labels, {})
    first["q001"]["dispatch"] = "maybe"
    with pytest.raises(ValueError):
        score(first, labels, ranking)
