from scripts import path_result as r


def test_transition_does_not_turn_hold_into_a_confident_error():
    group = {"first": {"service": "x", "dispatch": "hold"}}
    group.update({m: {"service": "y", "dispatch": "send"} for m in r.workload.ORIGINS})
    group["A1"] = {"service": "z", "dispatch": "hold"}
    assert r.transition(group, "z")["A1"] == {
        "from": "hold_wrong",
        "to": "hold_right",
        "changed": True,
    }
    rec = r.transitions({"k": group}, {"k": "z"})
    assert rec["sent_wrong"] == {"k": ["B1", "A2", "B2"]}


def test_contradiction_cost_counts_only_sent_and_distinct_choices():
    rows = {
        "k": {
            arm: {"service": s, "dispatch": a}
            for arm, s, a in zip(
                r.workload.ORIGINS,
                "zyxx",
                ["send", "send", "hold", "send"],
                strict=True,
            )
        }
    }
    results = r.suggestions(
        {"k": {"suggestion": {"service": "y", "basis": "shared"}}}, rows, {"k": "x"}
    )
    counts = results["outside"]
    assert (
        counts["agree"],
        counts["could_fix"],
        counts["could_spoil"],
        counts["both_wrong_different"],
    ) == (1, 0, 1, 1)
    assert results["details"]["k"]["could_spoil"] == ["B2"]


def test_must_be_strictly_better_with_held_out_suggestions():
    cost = {
        "methods": {
            "C": {"caught": 3, "delayed": 1, "remaining": 0},
            "B": {"delayed": 2},
        },
        "matched": {"riskA": {"expected": 2}, "riskB": {"expected": 2.5}},
        "wrong": 3,
    }
    adv = {"outside": {"issued": 0}, "all": {"incorrect": []}}
    assert r.decisions(cost, adv)["advance_review"]
    assert not r.decisions(cost, adv)["advance_advice"]
    adv["outside"]["issued"] = 3
    assert r.decisions(cost, adv)["advance_advice"]
    adv["all"]["incorrect"] = ["q014"]
    assert not r.decisions(cost, adv)["advance_advice"]
    cost["methods"]["B"]["delayed"] = 1
    assert not r.decisions(cost, adv)["advance_review"]
    cost["methods"]["B"]["delayed"] = 2
    cost["matched"]["riskB"]["expected"] = 3
    assert not r.decisions(cost, adv)["advance_review"]


def test_dispatch_report_is_reproducible_without_raw_traces():
    doc = r.verified()
    norm = doc["modes"]["normalized"]
    assert doc["transitions"]["sent_wrong"] == {
        "q014": ["B1", "A2"],
        "q049": ["A1", "B1", "A2", "B2"],
    }
    assert (
        norm["advice"]["all"]["could_spoil"] == norm["advice"]["all"]["could_fix"] == 6
    )
    assert norm["advice"]["outside"]["could_fix"] == 0
    assert not doc["decisions"]["advance_advice"]
    assert not doc["decisions"]["advance_review"]
    assert norm["cost"]["total"]["c_budget"] == 171
    assert [norm["cost"]["total"]["methods"][m]["delayed"] for m in "BPC"] == [
        129,
        181,
        165,
    ]
    assert norm["advice"]["by_basis"]["shared"]["hit"] == 25
    assert doc["modes"]["literal"]["cost"]["total"]["methods"]["C"]["caught"] == 0
