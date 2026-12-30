"""Recompute selective decisions on six fixed schedules without operational traces."""

from copy import deepcopy

import pytest

from scripts import selective_probe_score as s


def row(passed=True):
    return {
        "success": passed,
        "strict": passed,
        "causes": [["对", "对"] if passed else ["没定", "-"]],
        "extra": 0,
    }


def schedule():
    marks = {}
    for k in s.CASES:
        marks[k] = {}
        for a in s.ARMS:
            z = row(k != "FL10" or a == "C")
            if k == "FL08":
                z["causes"].append(["对", "对"])
            if k == "FV08" and a == "C":
                z.update(extra=1, success=False, strict=False)
            marks[k][a] = [
                [deepcopy(z), deepcopy(z)] for _ in range(1 if a == "original" else 2)
            ]
    return marks


def test_fixed_volume_control_includes_unchanged_successes_and_compensating_losses():
    x = s.summarize(schedule())
    out = s.exact(x, "C", {"FL10", "FL08"})
    assert out["total"]["v4"] == {"yes": 6}
    assert out["vs_original"]["gain"] == ["FL10"]
    assert out["same_volume"]["v4"] == [[4, 4], [5, 7], [6, 4]]
    assert out["same_volume"]["mean"] == "5"
    assert out["same_volume"]["gain"] == out["same_volume"]["loss"] == "1/3"
    assert s.exact(x, "C", set())["same_volume"]["v4"] == [[5, 1]]
    assert s.exact(x, "C", set(s.CASES))["same_volume"]["v4"] == [[5, 1]]
    assert s.endpoint_transitions(x)["B"]["FL10"] == ["没定", "对"]


def test_do_not_credit_new_endpoints_if_positions_split_or_cause_was_lost():
    m = schedule()
    for pair in m["FL08"]["C"]:
        for g in pair:
            g["causes"][0] = ["错", "-"]
            g.update(success=False, strict=False)
    m["FL10"]["C"][0][0] = None
    x = s.summarize(m)
    v = s.decision(x, "C", set(s.CASES))
    assert v["vs_original"]["lost_causes"] == [["FL08", 1]]
    assert not v["vs_original"]["gain"]
    assert v["total"]["v4"] == {"yes": 3, "no": 2, "missing": 1}
    assert s.endpoint_transitions(x)["B"]["FL10"] == ["没定", "missing"]


def test_operators_use_the_same_selection_for_all_rewrites():
    x = s.summarize(schedule())
    observed = {
        k: {"choices": {"failed": [], "slow": []}, "before": {"failed": [], "slow": []}}
        for k in s.CASES
    }
    observed["FL10"]["choices"]["slow"] = ["checkoutservice"]
    observed["FV08"]["choices"]["slow"] = ["cartservice", "frontend"]
    observed["FL05"]["before"]["slow"] = ["frontend"]
    out = s.policies(x, observed)
    assert out["slow"]["selected"] == ["FL10"]
    assert out["slow"]["multiple"] == ["FV08"]
    assert out["slow"]["baseline"] == ["FL05"]
    assert out["slow"]["BC"]["gain"] == ["FL10"]
    assert out["failed"]["selected"] == []
    assert not out["failed"]["BC"]["gain"]
    assert all(v["same_volume"]["count"] == 6 for v in out["slow"]["arms"].values())
    with pytest.raises(ValueError):
        s.exact(x, "C", {"other"})


def test_controls_keep_unavailable_rows_separate_from_no_new_network_claims():
    t = [["frontend"], "secondary", "network"]
    reports = [{"job": ["FL05", a, 1], "roots": z} for a, z in [("B", []), ("C", [t])]]
    r = s.risk({"reports": reports})
    assert r["new_network_labels"] == [["FL05", 1, ["frontend"]]]
    assert len(r["not_comparable"]) == 5
    reports[0]["roots"] = [t]
    assert s.risk({"reports": reports})["new_network_labels"] == []


def test_six_completed_scenes_match_the_pre_grade_seal_and_unchanged_control_rows():
    d = s.h.get(s.DOC)["data"]
    assert (
        s.h.digest(d["reviews"])
        == "dc74551d5c4a7577e0e6a7aed71b8e34b7a6c7f88cf97158c1afe1f0b6c8b32e"
    )
    assert (
        d["seal"] == "b66d643e5ef7a43ec285b8e2d174533d0345beae938e26eff99a5fa8595d775c"
    )
    assert len(d["reports"]) == 42 and len(d["grades"]) == 84
    assert len(d["reviews"]) == 36
    z = s.verified()
    assert z["stable_network_rescues"] == ["FL10"]
    assert z["endpoints"]["B"]["FL10"] == ["没定", "对"]
    assert z["all"]["C"]["vs_original"]["no_longer_stable"] == ["FL08"]
    assert z["all"]["C"]["vs_original"]["uncertain_causes"] == [["FL08", 2]]
    assert not any(z["control_checks"].values())
    assert [z["all"][arm]["total"]["v4"]["yes"] for arm in s.ARMS] == [5, 4, 4, 5]
    for arm in s.ARMS:
        v = z["all"][arm]["total"]
        assert (
            v["strict"] == v["v4"] and not v["missing"] and not v["judge_disagreements"]
        )
    gate = z["routing"]["slow"]
    assert gate["baseline"] == [] and gate["selected"] == ["FL08", "FL10"]
    assert gate["arms"]["C"]["same_volume"]["v4"] == [[4, 4], [5, 7], [6, 4]]
    assert not z["selective_counts_met"]
    assert z["cost"]["review"]["C"]["slow"]["calls"] == 4
    assert z["cost"]["review"]["C"]["all"]["calls"] == 12
    assert z["routing"]["failed"]["selected"] == ["FL08"]


def test_full_six_job_design_can_be_scored_and_rejects_edited_routes():
    outputs = schedule()
    plain = [
        {
            "service": n,
            "container": "main",
            "mode": "grpc",
            "status": "ok",
            "success": 10,
            "failed": 0,
            "unknown": 0,
            "slow": 0,
        }
        for n in sorted(s.sessions.source.SERVICES)
    ]
    signals = {}
    for k in s.CASES:
        missing = ["adservice"] if k == "FV08" else []
        actual = [deepcopy(r) for r in plain if r["service"] not in missing]
        if k == "FL10":
            next(r for r in actual if r["service"] == "paymentservice")["slow"] = 9
        signals[k] = {
            "observed": {"passed_to_grader": True},
            "absent": missing,
            "probe": {"rows": actual},
            "baseline": {"rows": plain},
            "choices": s.sessions.audit.choose({"rows": actual}),
            "before": {"slow": [], "failed": []},
        }
    names = [
        (k, a, i + 1)
        for k, m in outputs.items()
        for a, copies in m.items()
        for i in range(len(copies))
    ]
    lock = {
        "observations": signals,
        "rule": s.sessions.RULE,
        "runner": s.sessions.audit.RUNNER,
        "assignments": {
            str(j): job for j, job in enumerate(names) if job[1] != "original"
        },
    }
    ledger = {
        "reviews": {
            j: {"issue": "", "usage": [12, 5, 1], "marks": {"refs": []}}
            for j in lock["assignments"]
        },
        "reports": [{"job": key, "roots": []} for key in names],
        "jobs": {
            str(j * 2 + i): [*key, i] for j, key in enumerate(names) for i in (1, 2)
        },
    }
    ledger["grades"] = {
        j: {"issue": "", "usage": [1, 1, 1], "marks": outputs[k][a][copy - 1][r - 1]}
        for j, (k, a, copy, r) in ledger["jobs"].items()
    }
    v = s.score(lock, ledger)
    assert v["selective_counts_met"] and v["stable_network_rescues"] == ["FL10"]
    assert v["cost"]["review"]["C"]["slow"]["tokens"] == [24, 10, 2]
    assert (
        v["cost"]["grade"]["calls"] == 84
        and v["cost"]["review"]["A"]["all"]["calls"] == 12
    )
    signals["FL10"]["choices"]["slow"] = []
    with pytest.raises(ValueError):
        s.score(lock, ledger)
    signals["FL10"]["choices"]["slow"] = ["paymentservice"]
    ledger["jobs"]["1"] = ledger["jobs"]["2"]
    with pytest.raises(ValueError):
        s.score(lock, ledger)
