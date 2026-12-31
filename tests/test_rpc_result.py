from types import SimpleNamespace

import pytest

from scripts import rpc_result as r


def test_cost_tallies_only_reported_usage():
    sample = {
        "part": {
            "records": {
                "a": {"usage": [100, 3, 50], "issue": None},
                "b": {"usage": None, "issue": "missing"},
            }
        },
        "seconds": {"a": 1.25, "b": 4.75},
    }
    assert r.cost(sample) == {
        "calls": 2,
        "issues": {"missing": 1},
        "usage_recorded": 1,
        "tokens": [100, 3, 50],
        "median_seconds": 3.0,
        "seconds_sum": 6.0,
    }


def test_rules_preserve_abstentions_and_total_denominator():
    rule = {
        "emitter": "a",
        "operation": "b",
        "increase": "a",
        "lines": None,
        "rate": "a",
    }
    with pytest.raises(ValueError):
        r.cheap({"x": rule}, {})
    out = r.cheap(
        {"x": rule, "y": rule}, {"x": {"service": "a"}, "y": {"service": "b"}}
    )
    assert out["lines"] == {
        "n": 2,
        "answered": 0,
        "hits": 0,
        "missing": ["x", "y"],
        "wrong": [],
    }
    assert out["operation"]["hits"] == 1 and out["operation"]["wrong"] == ["x"]
    assert out["emitter"]["wrong"] == ["y"]


def test_missing_review_is_kept_in_the_denominator(monkeypatch):
    sample = {"service": "a", "dispatch": "send", "sha": "b" * 64}
    monkeypatch.setattr(
        r.lock, "registered", lambda: ({"jobs": {}, "seal": {}}, {("q", "T"): sample})
    )
    monkeypatch.setattr(
        r.lock, "verified", lambda: {"rules": {"q": {}}, "names": ["a"]}
    )
    monkeypatch.setattr(r.lock, "read", lambda *_: {("q", "TL"): sample})
    monkeypatch.setattr(
        r,
        "references",
        SimpleNamespace(
            verified=lambda: {"new_labels": {"q": {"service": "a", "fault": "f"}}}
        ),
    )
    rows, labels, _ = r.stitch({})
    assert rows["q"]["TP"] is None
    score = r.metrics.score(rows, labels, {"q"})["all"]
    assert score["pairs"]["TL_TP"]["unpaired"] == 1
    assert not score["gate"]["T"]["complete"]


def test_missing_and_zero_hit_target_are_distinct():
    pages = {k: {"T": [["frontend", "op"]]} for k in "abc"}
    logs = {k: {"services": {"frontend": [[5, 1], [5, 2]]}} for k in pages}
    logs["a"]["services"]["cart"] = [[1, 0], [1, 0]]
    logs["b"]["services"]["cart"] = [[0, 0], [2, 1]]
    labels = {k: {"service": "cart"} for k in pages}
    joined = {k: {"T": None, "M": {"service": "frontend"}} for k in pages}
    check = r.inspect_inputs(pages, logs, labels, joined)
    assert check["no_target_window"] == ["b", "c"]
    assert check["zero_target_hits_after"] == ["a"]
    assert check["after_hits"] == {"all": 7, "frontend": 6, "target": 1}
    assert check["picked_first_emitter"]["M"] == 3


def test_recompute_every_pair_from_frozen_decisions():
    obj = r.verified()
    assert len(obj["inspection"]["no_target_emitter"]) == 24
    assert len(obj["inspection"]["zero_target_hits_after"]) == 9
    assert obj["inspection"]["after_hits"] == {
        "all": 35449,
        "frontend": 23763,
        "target": 9968,
    }
    assert obj["rules"]["operation"]["hits"] == 30
    score = obj["score"]["all"]
    assert obj["score"]["covered"] == score and score["n"] == 30
    assert score["arms"]["T"]["hits"] == 26 and score["arms"]["M"]["hits"] == 2
    assert len(score["groups"]) == 10 and sum(g["n"] for g in score["groups"]) == 30
    for name, pair in score["pairs"].items():
        candidate, base = name.split("_")
        x, y = score["arms"][candidate], score["arms"][base]
        assert pair["gain"] + pair["loss"] + pair["unchanged"] + pair["unpaired"] == 30
        if not pair["unpaired"]:
            assert pair["net"] == x["hits"] - y["hits"]
            assert (
                pair["new_wrong_send"] - pair["removed_wrong_send"]
                == x["wrong_send"] - y["wrong_send"]
            )
