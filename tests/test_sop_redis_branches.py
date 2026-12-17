"""Check the Redis reviewer across different branches and container histories."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_redis_branch_replay import APPLICATION, DIRECT, MALFORMED, cluster_for, read
from sop_redis_clear_replay import EXITS
from sop_redis_event_replay import tools_for

from triage.agents import redis_auth_review as review
from triage.agents import sop_steps


@pytest.mark.parametrize("case", [*DIRECT, *APPLICATION, *MALFORMED])
@pytest.mark.parametrize("route", EXITS[1:])
def test_confirmed_failures_survive_free_exit_but_invalid_logs_cannot_create_evidence(case, route):
    row = read(case, route)
    assert row["raised"] == 0
    assert row["held"] == row["reviewed"] == int(case not in MALFORMED)


@pytest.mark.parametrize("case", DIRECT)
def test_direct_exit(case):
    assert read(case, "direct")["reviewed"] == 1


@pytest.mark.parametrize(
    "damage", ["old", "missing_clock", "sidecar", "wrong_name", "ready", "waiting", "duplicate"]
)
def test_no_support_from_unbound_or_prior_probe(damage):
    tools = tools_for(cluster_for("restarted"))
    overview = tools.overview()
    dep = sop_steps.follow_dependency(tools, overview)
    assert review.dependency(dep, NS) == "probe"
    dep = deepcopy(dep)
    pod = dep["pods"][0]
    c = pod["containers"][0]
    if damage == "old":
        c["running_since"] = "2026-11-20T10:05:00.000000001Z"
    elif damage == "missing_clock":
        del c["running_since"]
    elif damage == "sidecar":
        pod["containers"].append({**c, "name": "sidecar"})
        c["ready"] = True
    elif damage == "wrong_name":
        c["name"] = "sidecar"
    elif damage == "ready":
        pod["ready"] = c["ready"] = True
    elif damage == "waiting":
        c["waiting_reason"] = "CrashLoopBackOff"
    else:
        dep["pods"].append(deepcopy(pod))
    assert review.dependency(dep, NS) is None


@pytest.mark.parametrize(
    "damage", ["app", "other", "owner", "sidecar", "foreign", "duplicate", "time", "waiting"]
)
def test_app_failure_stays_bound_to_its_pod_and_only_container(damage):
    tools = tools_for(cluster_for("both"))
    overview = tools.overview()
    app = sop_steps.collect_app_logs(tools, overview)
    assert review.application(app, overview) == "worker"
    pod = next(p for p in overview["pods"] if p["name"] == "worker-7d4b-a")
    c = pod["containers"][0]
    if damage == "app":
        pod["app"] = "api"
    elif damage == "other":
        c["name"] = "sidecar"
    elif damage == "owner":
        pod["owner"] = "ReplicaSet/worker-dead"
    elif damage == "sidecar":
        pod["containers"].append({**c, "name": "sidecar"})
    elif damage == "foreign":
        app["logs"]["Deployment/worker"]["pods"] = ["other"]
    elif damage == "duplicate":
        overview["pods"].append(deepcopy(pod))
    elif damage == "time":
        c["running_since"] = "yesterday"
    else:
        c["waiting_reason"] = "ContainerCreating"
    assert review.application(app, overview) is None
