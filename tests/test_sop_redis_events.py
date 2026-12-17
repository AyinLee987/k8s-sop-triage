"""The Redis probe must belong to the current StatefulSet member in both model branches."""

from copy import deepcopy

import pytest
from fake_cluster import NS, T1, FakeCluster
from sop_redis_event_replay import AUTH, NOISE, STATES, VALID, build, run, tools_for

from triage import redis_events
from triage.agents import RuleBaselineAgent, sop_steps
from triage.tools import summarize_events


@pytest.mark.parametrize("mode", NOISE)
@pytest.mark.parametrize("state", STATES)
def test_no_unbound_probe_claim_or_model_input(state, mode):
    got = run(state, mode)
    assert not got["runtime_claim"] and not got["probe_shown"] and not got["leak"]
    assert got["scripted_replies"] == 1
    # Removing the only usable witness must withhold an otherwise lucky guess.
    assert got["unresolved"] == int(state == "redis_runtime_auth")
    assert got["expected_pair"] == int(state != "redis_runtime_auth")


@pytest.mark.parametrize("mode", VALID)
def test_keep_supported_probe(mode):
    got = run("redis_runtime_auth", mode)
    assert got["expected_pair"] == got["runtime_claim"] == got["probe_shown"] == 1
    assert not got["unresolved"] and not got["leak"]


@pytest.mark.parametrize("damage", ["duplicate", "owner", "controller", "uid", "namespace", "app", "time"])
def test_invalid_instance_cannot_supply_a_probe(damage):
    cluster = build("redis_runtime_auth", "uid_match")
    meta = cluster.pods["redis-0"]["metadata"]
    refs = meta["ownerReferences"]
    if damage == "duplicate":
        refs.append({"kind": "Job", "name": "other", "controller": True})
    elif damage == "owner":
        refs[0].update(kind="ReplicaSet", name="redis-aa")
    elif damage == "controller":
        refs[0]["controller"] = False
    elif damage == "uid":
        meta["uid"] = cluster.events[-1]["involvedObject"]["uid"] = ""
    elif damage == "time":
        meta["creationTimestamp"] = T1.replace("00Z", "00.000000001Z")
    elif damage == "namespace":
        cluster.sts["metadata"]["namespace"] = "other"
    else:
        cluster.sts["metadata"]["name"] = "other"
    tools = tools_for(cluster)
    overview = tools.overview()
    dep = sop_steps.follow_dependency(tools, overview)
    assert not dep["probe_auth_failures"]
    assert "AUTH failed" not in str(dep["events"])


def test_current_instance_and_bad_sibling_are_distinct_even_after_cache_reuse():
    cluster = build("redis_runtime_auth", "uid_match")
    cluster._ev("redis-alt-0", "Unhealthy", AUTH)
    tools = tools_for(cluster)
    overview = tools.overview()
    packet = tools.get_events(object_name="redis")
    before = deepcopy(packet)
    assert len(packet["events"]) == 2
    dep = sop_steps.follow_dependency(tools, overview)
    assert dep["probe_auth_failures"] == ["Readiness probe failed: AUTH failed"]
    assert len(dep["events"]["events"]) == 1
    assert "pod-current" not in repr((dep, packet, overview))
    cached = tools.get_events(object_name="redis")
    assert "note" in cached and {k: v for k, v in cached.items() if k != "note"} == before == packet
    mixed = redis_events.select(packet, dep["pods"] * 2, dep["workload"], NS)
    assert mixed["events"] == [] and packet == before


@pytest.mark.parametrize("field", ["truncated", "error", "namespace"])
def test_no_second_view_when_input_is_incomplete(field):
    tools = tools_for(build("redis_runtime_auth", "plain"))
    dep = sop_steps.follow_dependency(tools, tools.overview())
    receipt = {**dep["events"], field: True}
    assert redis_events.select(receipt, dep["pods"], dep["workload"], NS) == {"error": "unverified_events"}


@pytest.mark.parametrize("state", ["redis_secret_key", "redis_requirepass"])
def test_real_mount_and_config_overrides_stay_ahead_of_probe(state):
    tools = tools_for(FakeCluster(state))
    answer = RuleBaselineAgent().diagnose("check", NS, tools).diagnosis
    assert answer.cause_category == "dependency_config_error" and "运行时" not in answer.cause
    assert answer.object["name"] == ("redis" if state == "redis_requirepass" else "redis-auth")


def test_event_order_by_instant_before_display_cap_and_cutoff():
    base = build("redis_runtime_auth", "plain").events[-1]
    older = {**base, "lastTimestamp": "2026-11-20T18:04:59.999999999+08:00"}
    latest = {**base, "lastTimestamp": "2026-11-20T02:05:00-08:00"}
    rows = summarize_events([older] * 40 + [latest])
    assert len(rows) == 40 and rows[0]["time"] == latest["lastTimestamp"]
    assert summarize_events([older, latest], since=T1) == [rows[0]]
    assert summarize_events([latest], since="invalid") == []
