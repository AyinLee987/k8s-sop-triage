"""Bind diagnosis to the affected replica, event type, branch and matching probe configuration."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_probe_replay import GROUPS, fixture, run

from triage.agents import CodeSopAgent, RuleBaselineAgent, sop_steps
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.llm import ChatResult, FakeLLM
from triage.tools import ReadOnlyTools


def _check(cluster):
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    return RuleBaselineAgent().diagnose("check", NS, tools).diagnosis


@pytest.mark.parametrize("case", GROUPS["probes"])
def test_probe_positive_control_needs_the_actual_setting(case):
    d, tools = run(case)
    assert d.cause_category == "probe_misconfigured" and d.object == {
        "kind": "Deployment",
        "name": "api",
        "namespace": NS,
    }
    issue = next(row for row in tools.trace.events if row.get("name") == "get_events")
    owner = issue["args"]["object_name"]
    assert owner.startswith("api-") and f"Pod/{owner} " in d.evidence[0]
    if case == "api_readiness_path":
        assert "readinessProbe path=/ready" in d.evidence[1]
    elif case == "probe":
        assert "livenessProbe path=/healthz" in d.evidence[1]
    else:
        assert "livenessProbe path=/health/ready" in d.evidence[1] and "Killing" in d.evidence[2]


@pytest.mark.parametrize("case", GROUPS["wrong_event"] + GROUPS["unresolved"])
def test_abstain_when_a_probe_event_is_not_a_configuration_diagnosis(case):
    decision, tools = run(case)
    assert decision.status == "undetermined" and tools.budget.tool_calls == 4
    assert "probe=" not in repr(decision.evidence)
    if case in ("missing", "clipped", "empty", "no_readiness_logs"):
        assert "日志" in repr(decision.unknowns)


@pytest.mark.parametrize("case", GROUPS["config"])
def test_readiness_cannot_replace_a_crash_explanation(case):
    result, _ = run(case)
    assert result.cause_category == "invalid_config_value" and "ValueError" in result.evidence[0]


@pytest.mark.parametrize("case", GROUPS["dependencies"])
def test_current_dependency_line_still_takes_precedence(case):
    result, _ = run(case)
    expected = "dependency_unreachable" if case == "api_host_notready" else "dependency_auth_failed"
    assert result.cause_category == expected and result.object["name"] == "api"


@pytest.mark.parametrize(
    "event_port,configured,expected",
    [
        (8001, 8001, True),
        (8001, 8000, False),
        (8001, 800, False),
        (8001, 80010, False),
        (8001, True, False),
        (8001, "http", False),
    ],
)
def test_connection_refused_requires_that_same_nonstandard_http_port(event_port, configured, expected):
    cluster = fixture("api_readiness_path")
    cluster.deploys["api"]["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"].update(
        path="/health/ready", port=configured
    )
    cluster.pods["api-9b2c-c"]["spec"]["containers"][0]["readinessProbe"]["httpGet"].update(
        path="/health/ready", port=configured
    )
    cluster.events[-1]["message"] = (
        f"Readiness probe failed: dial tcp 192.0.2.2:{event_port}: connect: connection refused"
    )
    result = _check(cluster)
    assert (result.cause_category == "probe_misconfigured") == expected
    if not expected:
        assert result.status == "undetermined"


@pytest.mark.parametrize("change", ["missing", "peer", "path", "count", "wrong_type", "different_action"])
def test_dependency_sensitive_liveness_needs_a_corresponding_restart(change):
    cluster = fixture("liveness_storm")
    event = next(e for e in cluster.events if e["reason"] == "Killing")
    name = event["involvedObject"]["name"]
    if change == "missing":
        cluster.events.remove(event)
    if change == "peer":
        event["involvedObject"]["name"] = name + "-peer"
    if change == "path":
        cluster.deploys["api"]["spec"]["template"]["spec"]["containers"][0]["livenessProbe"]["httpGet"][
            "path"
        ] = "/health/live"
    if change == "count":
        for k in (name, "api-6c9f-b"):
            cluster.pods[k]["status"]["containerStatuses"][0]["restartCount"] = 0
    if change == "wrong_type":
        event["involvedObject"]["kind"] = "Deployment"
    if change == "different_action":
        event["message"] = "Restarting due to another cause"
    assert _check(cluster).cause_category != "probe_misconfigured"


@pytest.mark.parametrize("damage", ["pod", "previous", "truncated", "error", "lines"])
def test_invalid_log_identity_or_body_is_not_a_negative_dependency_check(damage):
    tools = ReadOnlyTools(FakeRunner(fixture("api_readiness_path").handle), NS, Budget())
    original = tools.get_logs

    def fake(*args, **kwargs):
        item = deepcopy(original(*args, **kwargs))
        item[damage] = {
            "pod": "another",
            "previous": True,
            "truncated": True,
            "error": "failed",
            "lines": [None],
        }[damage]
        return item

    tools.get_logs = fake
    decision = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert decision.status == "undetermined" and "日志" in repr(decision.unknowns)


def test_scope_before_the_event_limit_and_before_the_model():
    cluster = fixture("api_readiness_path")
    for _ in range(50):
        cluster._ev("api-6c9f-b", "Unhealthy", "sibling only")
        cluster.events[-1]["lastTimestamp"] = "2026-11-20T10:09:00Z"
    cluster._ev("api-9b2c-c-more", "Unhealthy", "prefix only")
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    ab = sop_steps.find_abnormal(tools.overview())[0]
    evidence = sop_steps.collect_branch_evidence(tools, ab)
    assert [e["object"] for e in evidence["events"]["events"]] == ["Pod/api-9b2c-c"]
    assert _check(cluster).cause_category == "probe_misconfigured"
    model = FakeLLM([ChatResult('{"status":"root_cause_found"}')])
    CodeSopAgent(model).diagnose("check", NS, ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget()))
    content = model.seen[0][-1]["content"]
    assert "Pod/api-9b2c-c" in content
    assert "sibling only" not in content and "prefix only" not in content


@pytest.mark.parametrize("change", ["namespace", "error", "truncated", "https", "host"])
def test_event_scope_and_http_template_must_match(change):
    cluster = fixture("api_readiness_path")
    http = cluster.deploys["api"]["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]
    if change == "https":
        http["scheme"] = "HTTPS"
    if change == "host":
        http["host"] = "unrelated"
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget())
    fetch = tools.get_events

    def changed(*args, **kwargs):
        out = fetch(*args, **kwargs)
        if change == "namespace":
            out["namespace"] = "other"
        if change in ("error", "truncated"):
            out[change] = True
        return out

    tools.get_events = changed
    result = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert result.status == "undetermined"
