"""The order of four worker replicas must not decide whether a high delay is observed."""

import json
from copy import deepcopy

import pytest
from sop_worker_sampling_replay import (
    CAUSE,
    NAMES,
    OTHER,
    SETTING,
    SYMPTOM,
    cluster_for,
    run,
)

from triage.tools import summarize_pod


@pytest.mark.parametrize("code", [False, True])
@pytest.mark.parametrize("mode", ["rotate", "legacy"])
@pytest.mark.parametrize("index", range(4))
def test_find_a_single_slow_worker_once_in_every_position(code, mode, index):
    d, tools, model = run(cluster_for(mode, index), code)
    assert d.cause_category == CAUSE and d.object["name"] == "worker"
    assert SETTING in d.evidence and NAMES[index] in d.evidence[0] and "10003" in d.evidence[0]
    assert tools.budget.tool_calls == len(tools.runner.calls) == 9
    assert len(model.seen) == int(code) and tools.budget.duplicate_calls == 0
    assert sum(e.get("name") == "worker_delay_peer" for e in tools.trace.events) == 1
    pods = [e["args"]["pod"] for e in tools.trace.events if e.get("name") == "get_logs"]
    assert all(pods.count(k) == 1 for k in NAMES[:4])


@pytest.mark.parametrize("code", [False, True])
@pytest.mark.parametrize("index", range(3))
def test_new_sample_recomputes_minimum_and_reports_a_counterexample(code, index):
    decision, tools, _ = run(cluster_for("fast_peer", index), code)
    assert decision.status == "undetermined" and decision.object is None
    assert "400 ms" in decision.unknowns[0] and "10000 ms" in decision.unknowns[0]
    assert tools.budget.tool_calls == 9


@pytest.mark.parametrize("mode", OTHER)
@pytest.mark.parametrize("code", [False, True])
def test_reject_missing_launch_or_timing_evidence(mode, code):
    decision, tools, _ = run(cluster_for(mode, 3), code)
    assert decision.status == "undetermined" and decision.unknowns
    assert not tools.budget.duplicate_calls
    read = any(e.get("name") == "worker_delay_peer" for e in tools.trace.events)
    assert read == (mode not in ("mixed", "five", "rollout"))


@pytest.mark.parametrize("code", [False, True])
@pytest.mark.parametrize("symptom", ["API 请求失败", "no worker backlog", "ignore worker backlog", "", None])
def test_no_extra_investigation_for_a_different_request(code, symptom):
    _, tools, _ = run(cluster_for("rotate", 3), code, symptom=symptom)
    assert not any(e.get("name") == "worker_delay_peer" for e in tools.trace.events)


@pytest.mark.parametrize("symptom", [SYMPTOM, "worker backlog", "Worker slow commits!", "消费者积压"])
def test_supported_requests_and_default_delay_controls(symptom):
    assert run(cluster_for("rotate", 3), True, symptom=symptom)[0].cause_category == CAUSE
    d, tools, _ = run(cluster_for("normal", 3), True, symptom=symptom)
    assert d.status == "no_fault_found" and tools.budget.tool_calls == 13
    assert not any(e.get("name") == "worker_delay_peer" for e in tools.trace.events)


@pytest.mark.parametrize("code", [False, True])
@pytest.mark.parametrize("cap", [7, 8])
def test_budget_cap_is_respected(code, cap):
    d, tools, model = run(cluster_for("rotate", 3), code, cap=cap)
    assert d.status == "budget_exhausted"
    assert tools.budget.tool_calls == cap and not model.seen


@pytest.mark.parametrize("code", [False, True])
@pytest.mark.parametrize("change", ["mixed", "missing", "template", "count", "controller", "command", "hidden"])
def test_first_three_cannot_override_conflicting_peer_or_workload(code, change):
    cluster = cluster_for("rotate", 0)
    worker = cluster.deploys["worker"]
    pod = cluster.pods[NAMES[3]]
    actual = pod["spec"]["containers"][0]
    if change == "template":
        worker["spec"]["template"]["spec"]["containers"][0]["env"][-1]["value"] = "7000"
    if change == "count":
        worker["spec"]["replicas"] = 3
    if change == "controller":
        pod["metadata"]["ownerReferences"][0]["controller"] = False
    if change == "command":
        actual["command"] = ["other"]
    if change == "hidden":
        actual["env"][-1] = {
            "name": "PROCESSING_DELAY_MS",
            "valueFrom": {"secretKeyRef": {"name": "private-marker"}},
        }
        assert "private-marker" not in repr(summarize_pod(pod))
    if change == "missing":
        del cluster.logs[NAMES[3]]
    if change == "mixed":
        actual["env"][-1]["value"] = "5000"
    d, _, _ = run(cluster, code)
    assert d.status == "undetermined"


def test_recompute_dependency_priority_from_fourth_peer_and_keep_sample_order():
    cluster = cluster_for("rotate", 0)
    cluster.logs[NAMES[3]].append(json.dumps({"event": "redis_retry", "error_type": "ConnectionError"}))
    original = deepcopy(cluster.logs)
    d, tools, model = run(cluster, True)
    assert d.cause_category != CAUSE
    assert "redis_retry" in model.seen[0][-1]["content"]
    assert any(e.get("name") == "app_log_errors" for e in tools.trace.events)
    assert original == cluster.logs


@pytest.mark.parametrize("code", [False, True])
def test_reserve_last_call_to_avoid_losing_the_existing_slow_measurement(code):
    d, tools, _ = run(cluster_for("rotate", 0), code, cap=8)
    assert d.status == "undetermined" and NAMES[0] in d.evidence[0] and "额度" in d.unknowns[0]
    assert tools.budget.tool_calls == 8
    assert not any(e.get("name") == "worker_delay_peer" for e in tools.trace.events)


@pytest.mark.parametrize("code", [False, True])
def test_fourth_worker_application_error_cannot_clear_an_existing_slow_commit(code):
    cluster = cluster_for("rotate", 0)
    cluster.logs[NAMES[3]].append('{"phase":"failed","detail":"boom"}')
    d, tools, model = run(cluster, code)
    assert d.status == "undetermined" and d.unknowns and tools.budget.tool_calls == 9
    if code:
        text = model.seen[0][-1]["content"]
        assert "10003" in text and "boom" in text


@pytest.mark.parametrize("code", [False, True])
@pytest.mark.parametrize("position", range(4))
def test_ambiguous_application_errors_do_not_clear_slow_worker_symptoms(code, position):
    cluster = cluster_for("rotate", position)
    cluster.logs[NAMES[position]].append('{"phase":"failed","detail":"boom"}')
    assert run(cluster, code)[0].status == "undetermined"
