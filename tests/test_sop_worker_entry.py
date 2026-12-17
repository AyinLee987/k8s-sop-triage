"""Unverified deployment templates and incomplete sampling cannot establish a web-only worker."""

from copy import deepcopy

import pytest
from sop_worker_entry_replay import _POD, HELD, NS, SUPPORTED, run, setup

from triage.agents import sop_steps, worker_entry
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools


@pytest.mark.parametrize("reply", [None, "wrong_command", "status", "decision"])
@pytest.mark.parametrize("case", HELD)
def test_do_not_claim_a_web_entry_or_all_clear_when_evidence_is_missing(case, reply):
    result, tools = run(case, reply=reply)
    assert result.status == "undetermined" and result.unknowns
    assert "unverified-argument" not in repr(result)
    assert tools.budget.tool_calls == 11 and tools.budget.model_calls == int(reply is not None)


@pytest.mark.parametrize("case", SUPPORTED)
@pytest.mark.parametrize("reply", [None, "wrong_command", "status", "decision", "bad_evidence", "other_object"])
def test_only_matching_citations_can_support_a_web_entry(case, reply):
    result, tools = run(case, reply=reply)
    if reply in (None, "wrong_command"):
        assert result.cause_category == "wrong_command" and result.status == "root_cause_found"
        assert result.object == {"kind": "Deployment", "name": "worker", "namespace": NS}
        assert "uvicorn" in result.evidence[0] and "1 个 worker" in result.evidence[1]
    else:
        assert result.status == "undetermined"
    assert tools.budget.tool_calls == 11


@pytest.mark.parametrize("reply", [None, "wrong_command", "status", "decision"])
def test_no_fault_and_unrelated_proposal_on_healthy_entry(reply):
    result, _ = run("baseline", reply=reply)
    assert result.status == ("undetermined" if reply == "wrong_command" else "no_fault_found")


def _collect(count):
    cluster = setup("web")
    deployment = cluster.deploys["worker"]
    deployment["spec"]["replicas"] = count
    for name in ("readyReplicas", "availableReplicas", "updatedReplicas"):
        deployment["status"][name] = count
    for i in range(1, count):
        name = f"worker-5f1c-copy{i}"
        pod = deepcopy(cluster.pods[_POD])
        pod["metadata"]["name"] = name
        cluster.pods[name] = pod
        cluster.logs[name] = list(cluster.logs[_POD])
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    overview = tools.overview()
    app = sop_steps.collect_app_logs(tools, overview)
    return tools.get_workload("deployment", "worker"), overview, app


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_require_actual_coverage_of_each_worker(count):
    data = _collect(count)
    result = worker_entry.inspect(*data, sop_steps.owner_workload)
    if count <= sop_steps.PODS_PER_WORKLOAD:
        assert result["state"] == "web" and result["pods"] == count
    else:
        assert result["state"] == "unknown"


@pytest.mark.parametrize(
    "change",
    [
        "duplicate_pod",
        "unrelated_owner",
        "sidecar",
        "phase",
        "container_name",
        "app",
        "namespace",
        "hidden",
        "extra",
        "bad_number",
        "missing_activity",
    ],
)
def test_conflicting_container_identity_and_counts_never_become_evidence(change):
    workload, overview, app = _collect(1)
    pod = next(p for p in overview["pods"] if p["name"] == _POD)
    if change == "duplicate_pod":
        overview["pods"].append(deepcopy(pod))
    if change == "unrelated_owner":
        pod["owner"] = "ReplicaSet/other-xyz"
    if change == "sidecar":
        pod["containers"].append(deepcopy(pod["containers"][0]))
    if change == "phase":
        pod["phase"] = "Pending"
    if change == "container_name":
        pod["containers"][0]["name"] = "api"
    if change == "app":
        pod["app"] = "api"
    if change == "namespace":
        overview["namespace"] = "other"
    if change == "hidden":
        workload["containers"][0]["entrypoint_hidden"] = True
    if change == "extra":
        workload["containers"][0]["args"] = ["secret-placeholder"]
    if change == "bad_number":
        workload["ready"] = True
    if change == "missing_activity":
        del app["worker_consuming"]
    saved = deepcopy((workload, overview, app))
    result = worker_entry.inspect(workload, overview, app, sop_steps.owner_workload)
    assert result["state"] == "unknown" and "command" not in result and "secret-placeholder" not in repr(result)
    assert saved == (workload, overview, app)
