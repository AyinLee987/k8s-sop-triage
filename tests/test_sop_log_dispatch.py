"""Correct only known log targets without rewriting the model's actual request."""

from copy import deepcopy
from unittest.mock import patch

import pytest
import sop_log_dispatch as lab
import sop_redis_peer_replay as peer
from fake_cluster import NS
from sop_container_logs import DEFAULT, reader
from sop_container_replay import cluster

from triage.agents import redis_peer, sop_steps, worker_timing


@pytest.mark.parametrize("app", ["worker", "api"])
@pytest.mark.parametrize("handoff", [True, False])
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("previous", [True, False])
@pytest.mark.parametrize("default", [True, False])
@pytest.mark.parametrize("decl", [True, False])
def test_same_model_intent_and_original_arguments(app, handoff, direct, previous, default, decl):
    assert lab.trial(app, handoff, direct, previous, default, decl) == {
        "named": True,
        "signal": direct,
        "correct": True,
        "reads": 1 + int(handoff and previous),
        "cached": int(handoff and not previous),
    }


def scene():
    c, pod = cluster("api", "REDIS_HOST", True)
    c.pods[pod]["metadata"]["annotations"] = {DEFAULT: "helper"}
    return c, pod, reader(c, pod, ["helper-only"])


def test_same_name_across_namespaces_and_before_inventory_is_not_a_verified_cache_hit():
    c, pod, t = scene()
    args = {"pod": pod}
    default = t.dispatch("get_logs", args)
    assert default["lines"] == ["helper-only"] and "container" not in default
    t.dispatch("overview", {})
    other = t.dispatch("get_logs", {**args, "namespace": "another"})
    assert "container" not in other
    receipt = t.dispatch("get_logs", args)
    assert receipt["lines"] == c.logs[pod] and receipt["container"] == "api"
    assert t.budget.duplicate_calls == 0 and t.budget.tool_calls == 4
    assert t.dispatch("get_logs", args)["note"]
    assert t.budget.duplicate_calls == 1
    assert args == {"pod": pod}
    assert [e["args"].get("container") for e in t.trace.events if e.get("name") == "get_logs"] == [
        None,
        None,
        "api",
        "api",
    ]


@pytest.mark.parametrize(
    "damage", ["duplicate", "wrong_owner", "wrong_label", "missing", "conflict", "helper_down", "unknown"]
)
def test_conflicting_status_or_identity_never_silently_uses_default(damage):
    c, pod, t = scene()
    p = c.pods[pod]
    if damage == "duplicate":
        c.pods["copy"] = deepcopy(p)
    elif damage == "wrong_owner":
        p["metadata"]["ownerReferences"][0]["name"] = "api-another"
    elif damage == "wrong_label":
        p["metadata"]["labels"]["app"] = "worker"
    elif damage == "missing":
        p["status"]["containerStatuses"].pop()
    elif damage == "helper_down":
        p["status"]["containerStatuses"][1].update(ready=False)
    elif damage == "unknown":
        p["spec"]["containers"].pop(0)
    t.overview()
    if damage == "conflict":
        p["metadata"]["creationTimestamp"] = "2026-12-01T00:00:00Z"
        t.get_pod(pod)
    reads = t.budget.tool_calls
    assert t.dispatch("get_logs", {"pod": pod})["error"] == "unverified_container"
    assert t.budget.tool_calls == reads and not any("logs" in a for a in t.runner.calls)
    assert t.trace.events[-1]["reason"] == "unverified_container"


def test_mutable_display_copy_cannot_redirect_subsequent_requests():
    _, pod, t = scene()
    for _ in range(2):
        view = t.overview()
        hit = next(p for p in view["pods"] if p["name"] == pod)
        hit["log_container"] = "helper"
        view["pods"].clear()
    detail = t.get_pod(pod)
    detail["log_container"] = "helper"
    before = t.budget.tool_calls
    result = t.dispatch("get_logs", {"pod": pod, "tail": 400})
    assert t.budget.tool_calls == before + 1 and result["container"] == "api"
    assert "--tail=200" in t.runner.calls[-1]
    assert t.trace.events[-2]["name"] == "log_target"
    assert t.trace.events[-1]["args"]["container"] == "api"


@pytest.mark.parametrize("damage", ["pod", "previous", "container", "truncated"])
def test_unbound_named_reply_cannot_enter_model_context(damage):
    _, pod, t = scene()
    t.overview()
    bad = {"pod": pod, "previous": False, "container": "api", "lines": ["unsafe line"]}
    bad[damage] = True if damage in ("previous", "truncated") else "helper"
    with patch.object(t, "get_logs", return_value=bad):
        reply = t.dispatch("get_logs", {"pod": pod})
    assert reply["error"] == "unverified_logs" and "unsafe line" not in repr(reply)


def test_rejected_intent_does_not_reach_selection_or_change_the_tool_schema():
    _, pod, t = scene()
    t.overview()
    reply = t.dispatch("get_logs", {"pod": pod, "container": "helper"})
    assert reply["error"] == "bad_arguments"
    assert t.budget.tool_calls == 1 and not any(e.get("name") == "log_target" for e in t.trace.events)


def test_named_stream_is_not_the_old_single_container_authentication_witness():
    c = peer.fixture("same", branch=True)
    t = reader(c, peer.OLD, [])
    ov = t.overview()
    ab = sop_steps.find_abnormal(ov)[0]
    collector = redis_peer.collect_peers(sop_steps.collect_branch_evidence(t, ab), ov, NS)
    collector.observe(
        {"pod": peer.OLD},
        {"pod": peer.OLD, "previous": False, "container": "helper", "lines": [peer.event()]},
    )
    assert not collector.received[peer.OLD]


def test_same_pod_and_tail_cannot_reuse_verified_worker_history_across_containers():
    name = "worker-xx-yy"
    line = '{"phase":"committed","elapsed_ms":11000}'
    windows = worker_timing.LogWindows(
        {
            "worker_delay_check": {"delay_ms": 10000},
            "logs": {"Deployment/worker": {"pods": [name], "lines": [f"[{name}] {line}"]}},
        },
        NS,
    )
    req = {"pod": name, "tail": 120, "namespace": NS, "previous": False}
    receipt = {"pod": name, "previous": False, "lines": [line]}
    windows.observe({**req, "container": "helper"}, receipt)
    windows.observe(req, {**receipt, "container": "helper"})
    assert not windows.verified
    windows.observe(req, receipt)
    assert (name, 120) in windows.verified
    event = {"type": "tool", "name": "get_logs", "ok": True, "args": req}
    assert not worker_timing._new_worker_read([event], NS, windows)
    assert worker_timing._new_worker_read([{**event, "args": {**req, "container": "helper"}}], NS, windows)
