from copy import deepcopy

import pytest

from scripts import focus_result as f


def paper():
    cases = {}
    answers = {}
    order = {}
    for i in range(30):
        key = f"u{i + 1:03d}T"
        cases[key] = {
            "target": "ad",
            "emitter": "web",
            "errors": 5,
            "hits": 5,
            "first": "web",
            "final": "web",
            "operation": "ad",
            "send": True,
        }
        answers[key] = {
            arm: {"pick": "ad", "wrong": "both", "approve": "no", "ordered": True}
            for arm in f.s.ARMS
        }
        answers[key]["I"].update(pick="web", wrong="neither")
        answers[key]["D"]["inspect"] = "web"
        order[key] = "cause" if i < 15 else "inspect"
    return cases, answers, order


def test_investigation_is_not_scored_as_a_diagnosis():
    c, a, o = paper()
    out = f.layer(c, a, o, False)
    assert out["methods"]["I"]["overlap"] == [] and "direct" not in out["methods"]["I"]
    assert out["methods"]["I"]["consistency"]["different"] == []
    assert len(out["dual"]["different"]) == len(out["replicated_switch"]) == 30
    assert len(out["methods"]["D"]["joint_caught"]) == 30
    assert not out["gate"]["passed"]


def test_picking_a_wrong_third_service_does_not_get_joint_credit():
    c, a, o = paper()
    a["u001T"]["C"]["pick"] = "other"
    a["u002T"]["C"]["wrong"] = "unknown"
    a["u003T"]["C"]["wrong"] = "neither"
    a["u004T"]["C"]["pick"] = "unknown"
    a["u005T"]["C"] = None
    out = f.layer(c, a, o, True)
    z = out["methods"]["C"]
    assert z["missing"] == ["u005T"]
    assert z["right_stage_wrong_source"] == ["u001T", "u004T"]
    assert z["direct_only"] == ["u004T"]
    assert z["mechanical_only"] == ["u002T", "u003T"]
    assert z["consistency"]["different"] == ["u003T"]
    assert z["joint_caught"] == sorted(c)[5:]
    assert "operation" not in out["controls"]


def test_correct_cause_in_same_reply_does_not_force_a_dispatch():
    c, a, o = paper()
    c["u001T"].update(final="ad", first="web")
    c["u002T"].update(send=False)
    a["u001T"]["D"]["wrong"] = "first"
    a["u002T"]["D"]["approve"] = "yes"
    out = f.layer(c, a, o, False)["methods"]["D"]
    assert out["release"]["blocked"] == 1
    assert out["release"]["hold_wrong"] == 1
    assert out["approve_other"] == ["u002T"]
    assert len(out["joint_caught"]) == 28


def test_order_and_signature_must_match():
    jobs = {"1": ["qT", "I"], "2": ["qT", "C"], "3": ["qT", "DI"]}
    plan = {"jobs": jobs, "seal": {"sig": "yes"}}
    records = {j: {"marks": None, "issue": "missing", "usage": None} for j in jobs}
    block = {"part": {**plan, "records": records}, "seconds": dict.fromkeys(jobs, 1.0)}
    assert f.read(block, plan, ["a"]) == (
        {"qT": {"I": None, "C": None, "D": None}},
        {"qT": "inspect"},
    )
    other = deepcopy(plan)
    other["jobs"]["2"] = ["xT", "C"]
    with pytest.raises(ValueError):
        f.read(block, other, ["a"])
    records["3"] = {
        "marks": {
            "wrong": "first",
            "ordered": True,
            "pick": "a",
            "approve": "yes",
            "sha": "e" * 64,
        },
        "issue": "",
        "usage": [2, 2, 1],
    }
    with pytest.raises(ValueError):
        f.read(block, plan, ["a"])


def test_recompute_audited_results():
    data = f.verified()
    assert data["usage"]["calls"] == 180
    for mode in ("T", "M"):
        d = data[mode]
        assert d["n"] == 30
        assert d["gate"]["inspect"]["n"] == d["gate"]["cause"]["n"] == 15
        for a, stats in d["methods"].items():
            assert stats["release"]["missing"] == len(stats["missing"])
            if a != "I":
                assert len(stats["joint"]) <= min(
                    len(stats["overlap"]), stats["direct"]["exact"]
                )
                assert set(stats["joint_caught"]) <= set(
                    stats["release"]["caught_keys"]
                )
                assert stats["mechanical"]["exact"] == stats["direct"]["exact"] + len(
                    stats["mechanical_only"]
                ) - len(stats["direct_only"])
