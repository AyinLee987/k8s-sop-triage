"""A template and a command failure are not enough if we cannot bind the failing Pod."""

from copy import deepcopy

import pytest
from fake_cluster import NS, FakeCluster
from sop_startup_pod_replay import HELD, POD, SUPPORTED, TARGET, citations, run, setup

from triage import entrypoints
from triage.agents import sop_steps, worker_startup
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools, summarize_pod


@pytest.mark.parametrize("state", SUPPORTED)
@pytest.mark.parametrize("model", [True, False])
@pytest.mark.parametrize("case", ["match", *HELD])
def test_require_spec_and_confident_ownership_even_for_exact_model_citations(state, case, model):
    answer, tools, seen = run(state, case, model)
    assert tools.budget.tool_calls == len(tools.runner.calls) == (3 if case == "other_container" else 4)
    assert sum("logs" in a for a in tools.runner.calls) == int(case != "other_container")
    assert tools.budget.model_calls == len(seen) == int(model)
    assert "private_marker" not in repr((answer, tools._cache, tools.trace.events, seen))
    if case == "match":
        assert answer.status == "root_cause_found" and answer.cause_category == "wrong_command"
        assert answer.object == TARGET and answer.evidence == citations(state)
    else:
        assert answer.status == "undetermined" and answer.unknowns


@pytest.mark.parametrize("state", SUPPORTED)
def test_independent_template_and_pod_and_no_mutation(state):
    cluster = FakeCluster(state)
    pod = cluster.pods[POD]
    source = deepcopy(pod)
    template = cluster.deploys["worker"]["spec"]["template"]["spec"]["containers"][0]
    before = summarize_pod(pod)
    assert pod == source and before["containers"][0]["startup_command"] == template["command"]
    template["command"].append("private_marker")
    assert before == summarize_pod(pod)
    before["containers"][0]["startup_command"].append("changed")
    assert pod == source


@pytest.mark.parametrize("state", SUPPORTED)
@pytest.mark.parametrize("damage", ["missing", "tamper", "phase", "truncated", "wrong_container"])
def test_downstream_does_not_treat_absence_as_a_match(state, damage):
    tools = ReadOnlyTools(FakeRunner(setup(state, "match").handle), NS, Budget())
    abnormal = sop_steps.find_abnormal(tools.overview())[0]
    data = sop_steps.collect_branch_evidence(tools, abnormal)
    status = data["pod"]["containers"][0]
    assert worker_startup.evidence(abnormal, data, NS) == citations(state)
    if damage == "missing":
        status.pop("startup_command")
    elif damage == "tamper":
        status["startup_command"] = ["python", "-m", "app.worker"]
    elif damage == "phase":
        data["pod"]["phase"] = "Succeeded"
    elif damage == "truncated":
        data["workload"]["truncated"] = True
    else:
        status["name"] = "api"
    assert worker_startup.evidence(abnormal, data, NS) == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("ownerReferences", None),
        ("ownerReferences", [False]),
        ("ownerReferences", [{}]),
        ("ownerReferences", [{"kind": "ReplicaSet", "name": "worker-7d4b", "controller": 1}]),
        ("name", None),
        ("name", "worker-7d4bb-a"),
    ],
)
def test_only_explicit_replica_controller_and_matching_name(field, value):
    source = setup("command", "match").pods[POD]
    meta = {**source["metadata"], field: value}
    assert entrypoints.failed_worker(meta, source["spec"], source["status"]["containerStatuses"][0]) is None
