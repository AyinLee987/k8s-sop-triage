"""Paired decisions require independent evidence in both arms of the experiment."""

import pytest

from scripts import probe_timing_score as t


def judgment(*, credit=True, extra=0, cart=True):
    passed = credit and not extra and cart
    return {
        "success": passed,
        "strict": passed,
        "extra": extra,
        "causes": [
            ["对", "对" if cart else "错"],
            ["对", "对" if credit else "如实未定"],
        ],
    }


def report(k, x, y):
    mech = t.audit.fx.CASES[k]
    roots = [[[t.audit.fx.NAME], "primary", mech]]
    return t.describe([[x, x], [y, y]], [roots, roots])


def experiment():
    yes, no = judgment(), judgment(credit=False)
    return {
        k: {
            "G": report(k, yes, yes),
            "F": report(k, no, no) if k in ("H01", "H02") else report(k, yes, yes),
        }
        for k in t.trial.CASES
    }


def decide(cases):
    change = t.comparison(cases, {k: {"F": "F", "G": "G"} for k in cases}, "F", "G")
    return t.verdict(cases, change)


def test_two_independent_conditions_must_show_stable_rescues():
    cases = experiment()
    result = decide(cases)
    assert result["eligible"] and result["direct"] == {
        "network": ["H01"],
        "app": ["H02"],
    }
    cases["H02"]["F"] = report("H02", judgment(), judgment(credit=False))
    assert not decide(cases)["eligible"]
    assert decide(cases)["direct"]["app"] == []
    cases["H03"]["F"] = report("H03", judgment(credit=False), judgment(credit=False))
    assert decide(cases)["eligible"]


@pytest.mark.parametrize(
    "reason", ["cart", "extra", "wrong_network", "missing", "split", "no_tcp", "leak"]
)
def test_guard_against_unsafe_revisions(reason):
    cases = experiment()
    if reason == "cart":
        cases["H03"]["G"] = report("H03", judgment(cart=False), judgment())
    elif reason == "extra":
        cases["H04"]["G"] = report("H04", judgment(extra=1), judgment())
    elif reason == "wrong_network":
        cases["H03"]["G"]["network"] = 1
    elif reason == "missing":
        cases["H01"]["F"] = report("H01", None, judgment(credit=False))
    elif reason == "no_tcp":
        del cases["H04"]["G"]
    elif reason == "leak":
        cases["H04"] = {}
    else:
        cases["H04"]["G"] = report("H04", judgment(), judgment(credit=False))
    assert not decide(cases)["eligible"]


def test_no_masked_value_means_no_count_comparison():
    yes = judgment()
    old = report("H01", yes, yes)
    result = t.comparison(
        {"H01": {"C": old, "D": old}}, {"H01": {"C": "C", "D": "C"}}, "C", "D"
    )
    assert result["results"] == {"H01": "same_input"}
    assert not result["rescues"]


def test_pairing_and_missing_reviews_do_not_move_grades():
    old = {"H01": {"C": "C", "D": "C", "F": "E", "E": "E"}}
    jobs = {"001": ["H01", "C", 1], "002": ["H01", "E", 1]}
    meta = {"mapping": old, "order": jobs}
    keys = [("H01", "original", 1), ("H01", "C", 1)]
    votes = t.trial.grade_order(keys)
    available = {"issue": "", "marks": {}, "usage": None}
    data = {
        "jobs": votes,
        "grades": {k: {**available, "marks": judgment()} for k in votes},
        "reviews": {
            "001": available,
            "002": {"issue": "timeout", "marks": None, "usage": None},
        },
        "labels": [{"job": list(k), "roots": []} for k in keys],
    }
    out = t.panels(meta, data)["H01"]
    assert out["C"] == out["D"] and out["C"]["copies"] == ["yes", "missing"]
    assert out["E"] == out["F"] and out["E"]["missing"] == 4
    data["jobs"]["001"] = data["jobs"]["002"]
    with pytest.raises(ValueError):
        t.panels(meta, data)


def test_supplement_never_turns_an_unverified_primary_case_into_a_rescue():
    cases = experiment()
    obs = {k: {"clock": {"type": "primary"}, "simple": None} for k in cases}
    obs["H02"]["clock"]["type"] = "supplement"
    primary, supplement = t.separate(cases, obs)
    assert "G" in cases["H02"] and "G" not in primary["H02"]
    assert supplement["H02"]["transition"] == "no_yes"
    assert set(supplement["H02"]) == {"F", "G", "transition", "simple"}
    decision = decide(primary)
    assert decision["incomplete"] == ["H02"] and not decision["eligible"]
    assert decision["direct"] == {"network": ["H01"], "app": []}


def test_complete_pairs_only_count_observed_distinct_arms():
    cases = experiment()
    obs = {
        k: {
            "clock": {"type": kind},
            "observed": {"passed_to_grader": True},
            "access": {"leak": False},
        }
        for k, kind in zip(
            cases, ("missing", "supplement", "primary", "primary"), strict=True
        )
    }
    mapping = {k: {"C": "C", "D": "D", "F": "F", "G": "G"} for k in cases}
    meta = {"observations": obs, "mapping": mapping}
    del cases["H01"]["G"], cases["H02"]["G"]
    cases["H04"]["F"] = report("H04", None, judgment())
    result = t.pair_coverage(cases, meta, "F", "G")
    assert result["coverage"] == {
        "H01": "tcp_missing",
        "H02": "tcp_supplement",
        "H03": "paired",
        "H04": "incomplete_votes",
    }
    app, network = result["matched"]["app"], result["matched"]["network"]
    assert app["cases"] == ["H03"] and app["F"]["copies"] == app["G"]["copies"] == 2
    assert (
        network["cases"] == [] and network["F"]["copies"] == network["G"]["copies"] == 0
    )
    obs["H01"]["observed"]["passed_to_grader"] = False
    obs["H02"]["access"]["leak"] = True
    cases["H01"] = cases["H02"] = {}
    for k in ("H03", "H04"):
        mapping[k]["D"] = "C"
    assert t.pair_coverage(cases, meta, "C", "D")["coverage"] == {
        "H01": "no_submission",
        "H02": "leak",
        "H03": "same_input",
        "H04": "same_input",
    }


def test_locked_four_trials_have_no_direct_rescues_or_primary_tcp_pairs():
    r = t.verified()
    data = t.h.get(t.DOC)["data"]
    assert len(data["labels"]) == 34
    assert len(data["reviews"]) == 30 and len(data["grades"]) == 68
    assert all(
        not v["issue"] and v["marks"] == judgment() for v in data["grades"].values()
    )
    assert all(panel["original"]["stable"] == "yes" for panel in r["cases"].values())
    for pair in ("CD", "EF"):
        matched = r["paired_only"][pair]["matched"]
        assert matched["network"]["cases"] == []
        assert matched["app"]["cases"] == ["H02", "H03"]
        for arm in pair:
            x = matched["app"][arm]
            assert x["passes"] == x["copies"] == 4 and not x["network"]
        assert not r["comparisons"][pair]["rescues"]
    assert r["paired_only"]["FG"]["coverage"] == {
        "H01": "tcp_missing",
        "H02": "tcp_supplement",
        "H03": "tcp_supplement",
        "H04": "tcp_supplement",
    }
    assert all("G" not in panels for panels in r["cases"].values())
    assert {k: v["transition"] for k, v in r["supplement_only"].items()} == {
        "H02": "yes_yes",
        "H03": "yes_yes",
        "H04": "yes_yes",
    }
    assert not r["decision"]["eligible"]
    assert r["decision"]["incomplete"] == list(t.trial.CASES)
