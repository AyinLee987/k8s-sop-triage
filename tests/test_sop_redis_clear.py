"""A free submission cannot silently erase previously collected Redis authentication evidence."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from fake_cluster import NS, FakeCluster
from sop_redis_clear_replay import (
    CLEAR,
    EXITS,
    JUDGMENTS,
    UNKNOWN,
    WRONG,
    script,
    trial,
)
from sop_redis_event_replay import NOISE, build, tools_for

from triage.agents import CodeSopAgent, redis_auth_review, sop_steps
from triage.llm import FakeLLM


def _answer(cluster, route="direct", **kwargs):
    tools = tools_for(cluster)
    model = FakeLLM(script(route, CLEAR))
    agent = CodeSopAgent(model, review_redis_auth=True, **kwargs)
    result = agent.diagnose("check", NS, tools)
    events = [e for e in tools.trace.events if e["name"] == "redis_auth_review"]
    return result, events


@pytest.mark.parametrize("state", JUDGMENTS)
@pytest.mark.parametrize("route", EXITS)
def test_check_after_the_final_exit_without_an_extra_call(state, route):
    a, p, c, t = trial(state, route, CLEAR, False)
    b, s, d, u = trial(state, route, CLEAR, True)
    assert (p, c, t.model_calls, t.tool_calls, t.duplicate_calls) == (
        s,
        d,
        u.model_calls,
        u.tool_calls,
        u.duplicate_calls,
    )
    assert b.diagnosis.status == "undetermined" and b.stop_reason == a.stop_reason
    if state == "password" and route == "direct":
        assert a == b
        return
    assert a.diagnosis.status == "no_fault_found"
    assert b.diagnosis.object is None and b.diagnosis.evidence and b.diagnosis.unknowns
    source = {"password": "worker", "redis_runtime_auth": "probe"}.get(state, "api")
    assert b.notes == [*a.notes, "redis_auth_review:" + source]


@pytest.mark.parametrize("state", JUDGMENTS)
@pytest.mark.parametrize("route", EXITS[1:])
@pytest.mark.parametrize("answer", [UNKNOWN, WRONG])
def test_not_a_root_validator_or_a_retry_trigger(state, route, answer):
    assert trial(state, route, answer, False)[0] == trial(state, route, answer, True)[0]


@pytest.mark.parametrize("mode", NOISE)
def test_unverified_probe_does_not_activate_a_new_hold(mode):
    result, events = _answer(build("redis_runtime_auth", mode))
    assert not events and not result.notes


@pytest.mark.parametrize("key", ["event", "phase"])
def test_strict_structured_error_does_not_disclose_payload(key):
    c = FakeCluster("secret_rotated")
    c.logs["api-9b2c-c"] = [
        json.dumps({key: "redis_unavailable", "error_type": "AuthenticationError", "private": "hidden-marker"})
    ]
    answer, events = _answer(c, "submit")
    assert len(events) == 1 and events[0]["phase"] == "free" and events[0]["source"] == "api"
    assert "hidden-marker" not in repr((events, answer)) and "redis-auth" not in repr(answer)


@pytest.mark.parametrize(
    "bad",
    [
        "AuthenticationError",
        '{"event":"redis_unavailable","note":"AuthenticationError"}',
        '{"event":"redis_retry","error_type":"AuthenticationError"}',
        '{"event":"redis_unavailable","phase":"done","error_type":"AuthenticationError"}',
        '{"event":"other","event":"redis_unavailable","error_type":"AuthenticationError"}',
        '{"event":"redis_unavailable","error_type":"AuthenticationError","q":1e999}',
        '{"event":"redis_unavailable","error_type":"AuthenticationError","q":NaN}',
        '"AuthenticationError"',
        "AuthenticationError" + "x" * 6200,
    ],
)
def test_quoted_or_conflicting_text_cannot_trigger_a_new_hold(bad):
    c = FakeCluster("secret_rotated")
    c.logs["api-9b2c-c"] = [bad]
    result, events = _answer(c)
    assert not events and not result.notes


@pytest.mark.parametrize("damage", ["namespace", "pod", "owner", "branch", "previous", "truncated", "other"])
def test_disputed_branch(damage):
    tools = tools_for(FakeCluster("secret_rotated"))
    ab = sop_steps.find_abnormal(tools.overview())[0]
    e = deepcopy(sop_steps.collect_branch_evidence(tools, ab))
    assert redis_auth_review.branch(ab, e, NS) == "api"
    if damage == "namespace":
        e["workload"]["namespace"] = "other"
    elif damage == "pod":
        e["logs"]["pod"] = "other"
    elif damage == "owner":
        ab.representative["owner"] = "StatefulSet/api"
    elif damage == "branch":
        ab.branch = "crash"
    elif damage == "previous":
        e["logs"]["previous"] = True
    elif damage == "truncated":
        e["logs"]["truncated"] = True
    else:
        e["previous_logs"] = e["logs"]
    assert redis_auth_review.branch(ab, e, NS) is None


def test_explicit_review_and_child_budget():
    assert "review_redis_auth" not in CodeSopAgent().describe()
    assert CodeSopAgent(review_redis_auth=True).describe()["review_redis_auth"] is True
    with pytest.raises(TypeError):
        CodeSopAgent(review_redis_auth=1)
    answer, events = _answer(FakeCluster("secret_rotated"), "submit", free_model_calls=0)
    assert answer.diagnosis.status == "budget_exhausted" and not events
