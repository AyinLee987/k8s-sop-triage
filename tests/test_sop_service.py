"""Exercise the real decision path with controlled Service faults and incomplete reads."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from fake_cluster import NS, FakeCluster

from triage.agents import CodeSopAgent, RuleBaselineAgent, sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import MAX_CHARS, ReadOnlyTools


def _tools(state, damage):
    cluster = FakeCluster("healthy" if state == "client_only" else state)
    if state == "client_only":
        cluster._clients_lose_redis()

    def handle(args):
        if "service" not in args or "redis" not in args:
            return cluster.handle(args)
        obj = cluster._service_obj("redis")
        if damage == "other":
            return cluster._json(cluster._service_obj("api"))
        if damage == "namespace":
            obj["metadata"]["namespace"] = "elsewhere"
        if damage == "api":
            obj["apiVersion"] = "v2"
        if damage == "kind":
            obj["kind"] = "ConfigMap"
        if damage == "missing":
            return cluster._notfound("service", "redis")
        if damage == "truncated":
            obj["spec"]["selector"] = {f"label-{j}": "value" * 10 for j in range(140)}
        if damage == "ports":
            obj["spec"]["ports"] = [None]
        if damage == "name":
            del obj["metadata"]["name"]
        return cluster._json(obj)

    return ReadOnlyTools(FakeRunner(handle), NS, Budget())


_DAMAGED = ("other", "namespace", "api", "kind", "missing", "truncated", "ports", "name")


@pytest.mark.parametrize("damage", _DAMAGED)
@pytest.mark.parametrize("state", ["healthy", "client_only", "redis_target_port", "redis_down"])
def test_bad_service_receipt_does_not_identify_a_fault_or_clear_the_service(state, damage):
    tools = _tools(state, damage)
    result = RuleBaselineAgent().diagnose("test", NS, tools).diagnosis
    assert tools.budget.tool_calls == {"healthy": 11, "redis_down": 5}.get(state, 8)
    if state == "redis_down":
        assert result.cause_category == "dependency_down" and result.object["kind"] == "StatefulSet"
        assert "desired=0" in repr(result.evidence)
        return
    assert result.status == "undetermined"
    assert result.object is None or result.object["kind"] != "Service"
    assert "service/redis" in repr(result.unknowns)
    assert all(t not in repr(result.to_dict()) for t in ("selector=", "label-1", "targetPort="))
    if damage == "truncated":
        assert len(tools.get_service("redis")["content"]) == MAX_CHARS
    else:
        assert not any("kubernetes.io/service-name=redis" in args for args in tools.runner.calls)


@pytest.mark.parametrize(
    "state, expected",
    [
        ("client_only", "undetermined"),
        ("healthy", "no_fault_found"),
        ("redis_down", "dependency_down"),
        ("redis_target_port", "service_misconfigured"),
        ("selector", "service_misconfigured"),
    ],
)
def test_distinguish_object_and_concrete_support_not_just_the_category(state, expected):
    tools = _tools(state, "")
    decision = RuleBaselineAgent().diagnose("test", NS, tools).diagnosis
    assert (decision.cause_category if decision.status == "root_cause_found" else decision.status) == expected
    if state in ("redis_target_port", "selector"):
        name, fact = ("redis", "targetPort=6380") if state == "redis_target_port" else ("api", "selector=")
        assert decision.object == {"kind": "Service", "name": name, "namespace": NS}
        assert f"service/{name} {fact}" in decision.evidence[0]
    if state == "healthy":
        assert tools.budget.tool_calls == 11 and not decision.unknowns


@pytest.mark.parametrize("damage", ["other", "truncated", "missing", ""])
@pytest.mark.parametrize(
    "decision",
    [
        {"decision": "no_fault"},
        {"status": "no_fault_found", "cause_category": "no_fault"},
        {},
        {"decision": "unexpected"},
    ],
)
def test_judgment_cannot_clear_an_unobserved_service(damage, decision):
    tools = _tools("healthy", damage)
    model = FakeLLM([ChatResult(json.dumps(decision))])
    result = CodeSopAgent(model).diagnose("test", NS, tools).diagnosis
    assert tools.budget.tool_calls == 11 and tools.budget.model_calls == 1
    message = model.seen[0][-1]["content"]
    assert ("service_unknowns" in message) == bool(damage)
    confirmed = decision.get("decision") == "no_fault" or decision.get("status") == "no_fault_found"
    assert result.status == ("no_fault_found" if confirmed and not damage else "undetermined")
    assert "selector=None" not in message and "label-1" not in message


@pytest.mark.parametrize(
    "damage", [{"error": "bad_output"}, {"truncated": True}, {"name": "api"}, {"name": None}]
)
def test_no_misbound_fact_even_for_injected_tool_adapters(damage):
    row = {
        "name": "redis",
        "selector": {"app": "other"},
        "ports": [{"targetPort": 6380}],
        "ready_endpoints": [],
    }
    row.update(damage)
    assert not sop_steps.service_issues(row, "redis")


@pytest.mark.parametrize(
    "patch",
    [
        {"selector": None},
        {"selector": {"app": False}},
        {"ports": None},
        {"ports": [{}]},
        {"ports": [{"targetPort": False}]},
        {"ports": [{"targetPort": 0}]},
        {"ready_endpoints": None},
        {"ready_endpoints": [""]},
        {"ready_endpoints": [], "endpoints_error": {}},
    ],
)
def test_absence_and_wrong_types_do_not_imply_configuration_drift(patch):
    row = _tools("healthy", "").get_service("redis")
    row.update(patch)
    original = deepcopy(row)
    issues, gaps = sop_steps._service_check(row, "redis")
    assert not issues and gaps and row == original


def test_independent_fields_remain_usable_after_a_partial_read():
    row = _tools("redis_target_port", "").get_service("redis")
    del row["selector"]
    del row["ready_endpoints"]
    issues, gaps = sop_steps._service_check(row, "redis")
    assert len(issues) == 1 and "targetPort=6380" in issues[0]
    assert len(gaps) == 2
