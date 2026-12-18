"""Rollout controls: a probe verdict must match the API Pod's own launch configuration."""

from copy import deepcopy

import pytest
from sop_probe_binding_replay import pair
from sop_probe_launch_replay import CHANGES, MARKER, VALID, launch
from sop_probe_privacy_replay import _case
from sop_probe_replay import GROUPS
from test_sop_probe import _check

from triage.tools import summarize_pod


@pytest.mark.parametrize("case", GROUPS["probes"])
@pytest.mark.parametrize("change", VALID + CHANGES)
def test_each_probe_target_comes_from_the_same_container(case, change):
    cluster = launch(case, change)
    saved = deepcopy(cluster.pods)
    code, rule, text, tools, checks = pair(case, cluster)
    assert cluster.pods == saved
    assert MARKER not in repr((text, code, rule, tools._cache, checks._cache))
    assert ("探针核对" in text) == (change in VALID)
    for item in (code, rule):
        assert (item.cause_category == "probe_misconfigured") == (change in VALID)
        assert (item.status == "undetermined") == (change in CHANGES)


@pytest.mark.parametrize("port", [None, 8000, 8002, True, "http", "8001"])
def test_refused_port_must_also_be_configured_on_the_pod(port):
    cluster = _case("refused", MARKER)
    assert _check(cluster).cause_category == "probe_misconfigured"
    cluster.pods["api-9b2c-c"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]["port"] = port
    assert _check(cluster).status == "undetermined"


def test_target_projection_is_small_and_only_copies_public_values():
    cluster = launch("api_readiness_path", "untouched")
    pod = cluster.pods["api-9b2c-c"]
    target = summarize_pod(pod)["probe_targets"]
    assert target == {"readinessProbe": {"path": "/ready", "port": "http", "http_port": 8000}}
    target["readinessProbe"]["port"] = 9000
    assert summarize_pod(pod)["probe_targets"]["readinessProbe"]["port"] == "http"
    assert "probe_targets" not in summarize_pod(launch("api_readiness_path", "right_path").pods["api-9b2c-c"])
