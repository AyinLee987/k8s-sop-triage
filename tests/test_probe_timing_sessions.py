"""One expression of the numeric intervention per distinct input and two votes per report."""

import json
from copy import deepcopy

import pytest

from scripts import probe_timing_sessions as s


def paper():
    return {
        "ticket": s.q.hp.PROD_FRAME_V3 + s.q.hp.FORMAT_V4,
        "answer": "待复核",
        "probe": s.p.prior.load_inputs()["observations"]["FL08"]["probe"],
        "observed": {"passed_to_grader": True},
        "recovered": [s.p.fixed()["recovered"]],
        "access": {"leak": False},
        "tcp": {
            key: {"success": 12, "failed": 0, "slow": 1, "median_ms": 4}
            for key in s.audit.fx.PORTS
        },
    }


def test_first_four_views_are_identical_to_the_frozen_single_ticket_protocol():
    data = paper()
    old = deepcopy(data)
    for arm in s.p.ARMS:
        assert s.prompt(data, arm) == s.p.variant(data, data["recovered"][0], arm)
    f, g = [json.loads(s.prompt(data, a).removeprefix(s.q.REQUEST)) for a in "FG"]
    assert len(g["附表"]["rows"]) == 16
    for v in g["附表"]["rows"].values():
        if v["mode"] == "grpc":
            assert v.pop("独立TCP建连") == data["tcp"][v["service"]]
    assert g["附表"]["说明"].endswith(s.TCP_NOTE)
    g["附表"]["说明"] = g["附表"]["说明"].removesuffix(s.TCP_NOTE)
    assert f == g and data == old


def test_alias_missing_and_leak_are_never_counted_as_independent():
    group = {k: paper() for k in s.CASES}
    assert len(s.revisions(group).jobs) == 40
    group["H01"]["recovered"] = []
    group["H02"]["tcp"] = None
    group["H03"]["observed"]["passed_to_grader"] = False
    group["H04"]["access"]["leak"] = True
    order, jobs = s.schedule(group)
    assert order["H01"] == {"C": "C", "D": "C", "E": "E", "F": "E", "G": "G"}
    assert "G" not in order["H02"]
    assert not order["H03"] and not order["H04"]
    stage = s.revisions(group)
    assert stage.jobs == jobs and len(jobs) == 14
    assert len(set(map(tuple, jobs.values()))) == 14


def test_grader_gets_only_modified_reference_and_report():
    old = s.q.grade.prompt("FL08", "原稿")
    records = {}
    for case in s.CASES:
        reference = s.reference(case)
        revised = s.grade_prompt(case, "原稿")
        assert (revised == old) == (case in ("H01", "H04"))
        packet = json.loads(revised.removeprefix(s.q.grade.INSTRUCTIONS))
        assert packet["targets"] == ["cartservice", "recommendationservice"]
        assert packet["truth"] == reference and packet["answer"] == "原稿"
        assert packet["truth"]["also"][0]["mechanism"] == s.audit.fx.CASES[case]
        assert s.TCP_NOTE not in revised and case not in revised
        records[case, "original", 1] = "稿件"
        records.update({(case, arm, i): "稿件" for arm in s.ARMS for i in (1, 2)})
    assert s.q.grade._truth("FL08")[1]["mechanism"] == "network"
    grade = s.grades(records)
    assert len(grade.jobs) == len(set(map(tuple, grade.jobs.values()))) == 88
    assert grade.seal()["effort"] == "high"
    with pytest.raises(ValueError):
        s.reference("unregistered")


def test_duplicate_proof_and_wrong_tcp_population_are_rejected():
    x = paper()
    del x["tcp"]["cartservice"]
    with pytest.raises(ValueError):
        s.prompt(x, "G")
    x["recovered"] *= 2
    with pytest.raises(ValueError):
        s.prompt(x, "D")
