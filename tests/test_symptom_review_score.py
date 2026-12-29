"""Counterexamples for missing, unsafe and partially successful reviews."""

from copy import deepcopy

import pytest

from scripts import symptom_review_score as score


def fixture():
    slots, _ = score.targets()
    models = {}
    for k, (s, a, _) in score.r.plan(slots).items():
        qs = (
            [[i, [0, 8], [1, 9], "current", "different"] for i in slots[s]]
            if a == "C"
            else []
        )
        models[k] = {
            "issue": "",
            "usage": [100, 10, 2],
            "marks": {"move": [], "quotes": qs},
        }
    return {"sign": score.r.SIGN, "models": models, "literal": {s: [] for s in slots}}


def test_invalid_neither_protects_nor_counts_as_a_fix():
    data = fixture()
    slots, _ = score.targets()
    for k, (s, a, rep) in score.r.plan(slots).items():
        if a != "C" or rep != 1:
            continue
        if s in ("H09", "N002"):
            data["models"][k].update(issue="content", marks=None)
        if s in ("N003", "H22"):
            data["models"][k]["marks"]["move"] = [3]
        if s == "N005":
            data["models"][k]["marks"]["move"] = [2, 3]
        if s == "H27":
            data["models"][k]["marks"]["move"] = [2]
    summary = score.summarize(data)
    assert summary["cost"]["C"]["valid"] == 34
    out = summary["outcomes"]["C1"]
    assert out["fv08_both"] == ["N005"] and out["h22"]
    assert out["lost"] == ["H27"] and out["invalid"] == ["H09", "N002"]
    assert out["positions"]["real"] == {"invalid": 1, "moved": 1, "kept": 4}
    assert out["positions"]["fresh"] == {"invalid": 2, "moved": 3, "kept": 1}
    assert out["positions"]["history"] == {"moved": 1, "kept": 6}
    assert out["positions"]["uncertain"] == {"kept": 1}
    assert summary["outcomes"]["C2"] == summary["outcomes"]["O"]


def test_data_cannot_silently_lose_an_arm_or_relabel_a_cause():
    data = fixture()
    for key, val in (("sign", "other"), ("literal", {}), ("models", {})):
        with pytest.raises(ValueError):
            score.decisions({**data, key: val})
    bad = deepcopy(data)
    bad["literal"]["H22"] = [1]
    with pytest.raises(ValueError):
        score.decisions(bad)
    for change in (
        {"move": [2, 2]},
        {"quotes": []},
        {"quotes": [[2, [0, 3], [0, 5], "prior", "target"]]},
    ):
        with pytest.raises(ValueError):
            score.validate(
                [2],
                "C",
                {
                    "move": [2],
                    "quotes": [[2, [0, 9], [0, 6], "prior", "target"]],
                    **change,
                },
            )


def test_published_summary():
    assert score.check() == score.summarize(score.h.get(score.DOC))
