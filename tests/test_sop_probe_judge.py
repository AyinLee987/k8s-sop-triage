"""Only a J1 API probe decision with the actual source rows can be supported."""

import json
from copy import deepcopy

import pytest
from sop_probe_judge_replay import (
    _API,
    _CATEGORY,
    _PROOF,
    DAMAGE,
    GROUPS,
    NS,
    fixture,
    proposal,
    run,
    trial,
)

from triage.agents import probe_check, sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.schema import Diagnosis
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("case", GROUPS["probes"])
def test_proof_is_visible_before_judgment_and_canonical_afterward(case):
    result, tools, prompt = trial(case)
    assert tools.budget.model_calls == 1 and result.status == "root_cause_found"
    assert result.object == _API and result.cause_category == _CATEGORY
    assert result.evidence == list(_PROOF[case]) and all(row in prompt for row in result.evidence)
    assert "probe setting" not in result.cause
    original = proposal(case)
    original["object"].pop("namespace")
    original["cause"] = "unsupported-extra"
    original["evidence"].reverse()
    original["evidence"].append("unsupported-extra")
    assert run(fixture(case), original)[0] == result


@pytest.mark.parametrize("case", GROUPS["probes"])
@pytest.mark.parametrize("damage", DAMAGE)
def test_mismatched_claim_or_unsupported_clean_bill_stops_without_more_reads(case, damage):
    result, tools, _ = trial(case, damage)
    _, original, _ = trial(case)
    assert result.status == "undetermined" and result.cause_category == "other"
    assert not result.object and result.unknowns and result.evidence == list(_PROOF[case])
    assert sorted(map(str, tools.runner.calls)) == sorted(map(str, original.runner.calls))
    assert tools.budget.model_calls == 1


@pytest.mark.parametrize(
    "case", [*GROUPS["wrong_event"], *GROUPS["unresolved"], *GROUPS["dependencies"], *GROUPS["config"]]
)
def test_no_probe_proof_from_dependency_errors_missing_logs_or_other_pods(case):
    result, tools, _ = trial(case)
    assert result.status == "undetermined" and not result.object and not result.evidence
    assert result.unknowns and tools.budget.model_calls == 1


def test_readiness_configuration_cannot_silence_a_dependency_error():
    cluster = fixture("api_readiness_path")
    cluster.logs["api-9b2c-c"] = [json.dumps({"event": "redis_unavailable", "error_type": "ConnectionError"})]
    result, _, _ = run(cluster, proposal("api_readiness_path"))
    assert result.status == "undetermined" and not result.evidence
    other = {"status": "root_cause_found", "cause_category": "dependency_unreachable", "object": _API}
    assert run(cluster, other)[0] == Diagnosis.from_any(other)


@pytest.mark.parametrize(
    "change", ["truncated", "error", "replica", "status", "event", "ports", "action", "container", "namespace"]
)
def test_independent_checks_reject_bad_workload_facts_without_changing_them(change):
    tools = ReadOnlyTools(FakeRunner(fixture("api_readiness_path").handle), NS, Budget())
    abnormal = sop_steps.find_abnormal(tools.overview())[0]
    original = sop_steps.collect_branch_evidence(tools, abnormal)
    data = deepcopy(original)
    conf = data["workload"]
    spec = conf["containers"][0]
    if change in ("truncated", "error"):
        conf[change] = True
    elif change == "replica":
        data["pod"]["name"] += "-other"
    elif change == "status":
        data["pod"]["containers"] = []
    elif change == "event":
        data["events"]["events"] = []
    elif change == "ports":
        spec["ports"] = [None]
    elif change == "action":
        spec["readinessProbe"]["httpGet"] = "bad"
    elif change == "container":
        conf["containers"] = [None]
    elif change == "namespace":
        conf["namespace"] = "other"
    saved = deepcopy(data)
    assert not probe_check.evidence(abnormal, data, NS)
    assert data == saved
    assert probe_check.evidence(abnormal, original, NS) == list(_PROOF["api_readiness_path"])


@pytest.mark.parametrize(
    "status,category",
    [
        ("undetermined", _CATEGORY),
        ("root_cause_found", "invalid_config_value"),
        ("root_cause_found", "dependency_auth_failed"),
        ("budget_exhausted", _CATEGORY),
    ],
)
def test_unrelated_decisions_and_abstentions_are_not_promoted(status, category):
    diag = Diagnosis(status, category, object=_API)
    assert probe_check.checked(diag, list(_PROOF["probe"]), NS, workload="api") is None
    other = Diagnosis("root_cause_found", _CATEGORY, object={"kind": "StatefulSet", "name": "redis"})
    assert probe_check.checked(other, [], NS, workload="redis") is None
