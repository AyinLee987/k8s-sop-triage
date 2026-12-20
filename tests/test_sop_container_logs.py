"""Prove the log source at the kubectl, cache, and SOP evidence boundaries."""

from copy import deepcopy
from unittest.mock import patch

import pytest
import sop_container_logs as lab
import sop_redis_peer_replay as peers
import sop_worker_sampling_replay as sampling
from fake_cluster import NS
from sop_container_replay import cluster

from triage.agents import redis_peer, sop_steps
from triage.tools import summarize_pod


@pytest.mark.parametrize("app", ["api", "worker"])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("default", [None, "main", "helper"])
@pytest.mark.parametrize("spec_first", [False, True])
@pytest.mark.parametrize("status_first", [False, True])
def test_default_does_not_decide_which_error_the_agents_see(app, direct, default, spec_first, status_first):
    assert lab.trial(app, direct, app if default == "main" else default, spec_first, status_first) == {
        "named": True,
        "positive": direct,
        "signal": direct,
    }


def test_default_main_and_helper_have_different_cached_receipts_even_when_clipped():
    c, pod = cluster("api", "REDIS_HOST", True)
    c.logs[pod] = ["x" * 900, "main ok"]
    tools = lab.reader(c, pod, ["helper log"])
    tools.max_chars = 190
    plain = tools.get_logs(pod)
    main = tools.get_logs(pod, container="api")
    helper = tools.get_logs(pod, container="helper")
    assert main == {**plain, "container": "api"}
    assert main["omitted_earlier_lines"] == 1 and main["lines"] == ["main ok"]
    assert helper["container"] == "helper" and helper["lines"] == ["helper log"]
    assert tools.get_logs(pod, container="api")["lines"] == main["lines"]
    assert len(tools.runner.calls) == 3
    assert [e["args"].get("container") for e in tools.trace.events] == [None, "api", "helper", "api"]


@pytest.mark.parametrize("container", ["", "-h", "a-", "a.b", "a b", "UP", "a" * 64, 42, [], {}])
def test_invalid_container_cannot_reach_the_runner(container):
    c, pod = cluster("worker", "REDIS_HOST", True)
    tools = lab.reader(c, pod, [])
    assert tools.get_logs(pod, container=container)["error"] == "bad_arguments"
    assert not tools.runner.calls and not tools.trace.events


@pytest.mark.parametrize("previous", [False, True])
@pytest.mark.parametrize("app", ["api", "worker"])
@pytest.mark.parametrize("response", ["valid", "other", "missing"])
def test_branch_receipts_require_the_exact_requested_container(previous, app, response):
    c, pod = cluster(app, "REDIS_HOST", True, True, True)
    c.pods[pod]["metadata"]["annotations"][lab.DEFAULT] = "helper"
    c.prev_logs[pod] = ["business previous"]
    tools = lab.reader(c, pod, ["helper current"], ["helper previous"])
    p = summarize_pod(c.pods[pod])
    target = next(row for row in p["containers"] if row["name"] == app)
    target.update(ready=False, restarts=int(previous))
    p.update(ready=False, restarts=int(previous))
    ab = sop_steps.Abnormal("Deployment", app, "crash" if previous else "not_ready", [p])
    original = tools.get_logs

    def read(*args, **kwargs):
        log = original(*args, **kwargs).copy()
        if response == "other":
            log["container"] = "helper"
        elif response == "missing":
            log.pop("container", None)
        return log

    with patch.object(tools, "get_logs", side_effect=read):
        ev = sop_steps.collect_branch_evidence(tools, ab)
    log = ev["previous_logs" if previous else "logs"]
    if response == "valid":
        assert "log_gap" not in ev and log["container"] == app
        assert log["lines"] == (c.prev_logs if previous else c.logs)[pod]
    else:
        assert "log_gap" in ev and log == {"error": "unverified_logs"}


@pytest.mark.parametrize("bad", ["owner", "spec", "duplicate", "status", "missing", "wrong", "response"])
def test_unknown_log_stream_becomes_an_explicit_gap(bad):
    c, pod = cluster("worker", "REDIS_HOST", True)
    p = c.pods[pod]
    if bad == "spec":
        p["spec"]["containers"].pop(0)
    elif bad == "duplicate":
        p["spec"]["containers"].append(deepcopy(p["spec"]["containers"][0]))
    elif bad == "status":
        p["status"]["containerStatuses"].pop(0)
    tools = lab.reader(c, pod, ["ConnectionError"])
    overview = tools.overview()
    summary = next(row for row in overview["pods"] if row["name"] == pod)
    if bad == "owner":
        summary["owner"] = "ReplicaSet/api-bad"
    elif bad == "missing":
        del summary["log_container"]
    elif bad == "wrong":
        summary["log_container"] = "api"
    original = tools.get_logs

    def read(name, **kwargs):
        log = original(name, **kwargs)
        return {**log, "container": "helper"} if name == pod else log

    with patch.object(tools, "get_logs", side_effect=read):
        evidence = sop_steps.collect_app_logs(tools, overview)
    assert not evidence["dependency_lines"]
    assert len(evidence["log_gaps"]) == 1 and pod in evidence["log_gaps"][0]
    assert any(pod in a and "logs" in a for a in tools.runner.calls) == (bad == "response")


def test_one_status_does_not_entitle_peer_review_to_use_default_stream():
    c = peers.fixture("same", branch=True)
    p = c.pods[peers.OLD]
    p["spec"]["containers"] = [{"name": "helper"}, {"name": "api"}]
    tools = lab.reader(c, peers.OLD, ["helper-only"])
    overview = tools.overview()
    assert peers.OLD not in redis_peer.replicas(overview, NS)
    sample = sop_steps.collect_app_logs(tools, overview)
    assert "helper-only" not in repr(sample)
    assert any("logs" in a and peers.OLD in a and "-c" in a for a in tools.runner.calls)


def test_single_worker_with_different_default_cannot_supply_an_unbound_fourth_log():
    c = sampling.cluster_for("rotate", 3)
    last = sampling.NAMES[3]
    p = c.pods[last]
    p["metadata"]["annotations"] = {lab.DEFAULT: "helper"}
    p["spec"]["initContainers"] = [{"name": "helper"}]
    tools = lab.reader(c, last, ["helper-only"])
    sample = sop_steps.collect_app_logs(tools, tools.overview(), symptom=sampling.SYMPTOM)
    assert "gap" in sample["worker_delay_check"]
    assert not any(last in a and "logs" in a for a in tools.runner.calls)


def test_cached_named_stream_survives_mutations_and_omits_the_note_before_dropping_lines():
    c, pod = cluster("api", "REDIS_HOST", True)
    c.logs[pod] = ["a" * 90]
    tools = lab.reader(c, pod, [])
    tools.max_chars = 182
    first = tools.get_logs(pod, container="api")
    assert not first.get("truncated")
    pristine = deepcopy(first)
    first["lines"].append("helper-only")
    repeat = tools.get_logs(pod, container="api")
    assert repeat == pristine
    repeat["lines"].clear()
    assert tools.get_logs(pod, container="api") == pristine
    assert len(tools.runner.calls) == 1


def test_previous_worker_absence_does_not_describe_a_requested_helper():
    c, pod = cluster("worker", "REDIS_HOST", True)
    tools = lab.reader(c, pod, [])
    tools.runner.handler = c.handle  # Force the same worker-specific BadRequest for both arguments.
    helper = tools.get_logs(pod, container="helper", previous=True)
    assert helper["error"] == "kubectl_failed"
    assert tools.get_logs(pod, container="worker", previous=True)["error"] == "no_previous_container_id"
    assert tools.get_logs(pod, container="worker")["lines"] == c.logs[pod]
    assert len(tools.runner.calls) == 3
