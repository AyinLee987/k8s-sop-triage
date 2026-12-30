"""Separate delivery gaps, non-answers and corrections from changes to a good draft."""

import pytest

from scripts import jitter_score as s


def report(key, votes):
    mark = []
    for passed in votes:
        data = {
            "success": passed,
            "strict": passed,
            "extra": 0,
            "causes": [["对", "对"], ["对", "对" if passed else "如实未定"]],
        }
        mark.append([data, data])
    roots = [[[s.audit.fx.NAME], "primary", s.audit.fx.CASES[key]]]
    return s.prior.describe(mark, [roots for _ in votes])


def panels():
    return {
        k: {
            a: report(k, v)
            for a, v in (("original", [True]), ("F", [True, True]), ("G", [True, True]))
        }
        for k in s.CASES
    }


def measured():
    return {
        "route": {k: {"outcome": "correct"} for k in s.CASES},
        "separating": [],
        "incomplete": [],
    }


def test_stable_fix_when_the_first_report_was_already_incorrect():
    cases = panels()
    m = measured()
    assert s.decision(cases, m)["ceiling"]
    cases["H02"]["F"] = report("H02", [False, False])
    g = s.decision(cases, m)
    assert g["prevented"] == g["direct"] == ["H02"]
    assert g["originally_wrong"] == [] and g["expand"]
    cases["H02"]["original"] = report("H02", [False])
    d = s.decision(cases, m)
    assert d["originally_wrong"] == d["rule_also_correct"] == ["H02"]
    assert d["prevented"] == [] and d["meets_pair_gate"]
    cases["H02"]["F"] = report("H02", [False, True])
    assert s.decision(cases, m)["direct"] == []


@pytest.mark.parametrize(
    "case", ["missing", "lost", "cart", "extra", "network", "cue", "no_front"]
)
def test_ineligible_even_when_a_case_is_fixed(case):
    p = panels()
    m = measured()
    p["H01"]["F"] = report("H01", [False, False])
    if case == "missing":
        del p["H03"]["G"]
    elif case == "lost":
        p["H02"]["G"] = report("H02", [True, False])
    elif case == "cart":
        p["H02"]["G"]["details"][0]["credited"] = 1
    elif case == "extra":
        p["H03"]["G"]["extra"] = 1
    elif case == "network":
        p["H03"]["G"]["network"] = 1
    elif case == "cue":
        m["separating"] = ["p50"]
    elif case == "no_front":
        m["incomplete"] = ["long_share"]
    d = s.decision(p, m)
    assert not d["expand"] and d["direct"] == ["H01"]
    assert d["meets_pair_gate"] == (case in ("cue", "no_front"))


def test_reuse_cadence_with_no_assumed_front_and_ambiguous_route():
    ref = s.cadence.load_inputs()
    observations = {k: {"cues": ref[k], "simple": None} for k in s.CASES}
    observations["H01"]["cues"]["front"] = None
    observations["H02"]["simple"] = [s.audit.fx.NAME, "path"]
    observations["H03"]["simple"] = ["cartservice", "service"]
    observations["H04"]["simple"] = [s.audit.fx.NAME, "path"]
    r = s.measurements(observations)
    assert (
        r["incomplete"] == ["long_share"]
        and r["cadence"]["H01"]["start"]["state"] == "no_page"
    )
    assert [r["route"][k]["outcome"] for k in s.CASES] == [
        "unresolved",
        "wrong",
        "wrong",
        "correct",
    ]
    assert "p99" in r["separating"]


def test_release_keeps_initial_location_undecided_and_a_lost_correct_report_separate():
    r = s.verified()
    d = r["decision"]
    assert r["paired"] == ["H02", "H03", "H04"]
    assert d["missing"] == ["H01"] and not d["meets_pair_gate"] and not d["expand"]
    assert d["originally_wrong"] == ["H03"] and d["prevented"] == ["H02"]
    assert d["rule_also_correct"] == d["direct"] == ["H02", "H03"]
    assert not d["lost_stability"] and not any(d["unsafe"].values())
    assert r["measurements"]["separating"] == ["p50", "p99", "spread"]
    assert all(
        m["start"]["state"] == "insufficient"
        for m in r["measurements"]["cadence"].values()
    )
    original = r["cases"]["H03"]["original"]
    assert original["recommendation"] == [["network"]]
    assert original["details"][1]["position"] == {"没定": 1}
    assert original["details"][1]["mechanism"] == {"-": 1}
    for k in ["H02", "H03"]:
        assert r["cases"][k]["F"]["details"][1]["mechanism"] == {"错": 2}
        assert r["cases"][k]["G"]["details"][1]["mechanism"] == {"对": 2}
    reports = [arm for c in r["cases"].values() for arm in c.values()]
    assert sum(len(arm["copies"]) for arm in reports) == 18
    assert sum(arm["details"][0]["credited"] for arm in reports) == 18
    assert not any(
        arm["extra"]
        or arm["missing"]
        or arm["disagreements"]
        or arm["stable"] != arm["strict"]
        for arm in reports
    )
    assert [r["matched_totals"][k]["passes"] for k in ("original", "F", "G")] == [
        2,
        2,
        6,
    ]
