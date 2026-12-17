"""Synthetic canaries should disappear before any response, budget clipping or cache."""

from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_probe_privacy_replay import CHANNELS, PROVEN, SITES, _case, trial
from test_sop_probe import _check

from triage import config_privacy as privacy
from triage.budget import Budget
from triage.kube import FakeRunner
from triage.tools import ReadOnlyTools, summarize_container_spec, summarize_events

_MARK = "synthetic-probe-test"


@pytest.mark.parametrize("site", SITES)
def test_mask_at_source_and_keep_only_valid_proof(site):
    left, counts = trial(site, _MARK)
    right, others = trial(site, _MARK + "-different-length")
    assert counts == others and counts["supported"] == int(site in PROVEN)
    assert not counts["unsupported"] and counts["undetermined"] == int(site not in PROVEN)
    assert set(left) == set(CHANNELS) and left == right and _MARK not in repr(left)


@pytest.mark.parametrize("site", SITES)
def test_mask_before_budget_clipping_or_cache(site):
    cluster = _case(site, _MARK * 800)
    tools = ReadOnlyTools(FakeRunner(cluster.handle), NS, Budget(), max_chars=300)

    def read():
        if site in ("event", "refused"):
            return tools.get_events(object_name="api-9b2c-c")
        return tools.get_workload("deployment", "api")

    first, second = read(), read()
    if site not in ("event", "refused"):
        assert first.get("truncated")
    assert "note" in second and tools.budget.tool_calls == 1
    assert _MARK not in repr((first, second, tools._cache, tools.trace.events))


@pytest.mark.parametrize("key", ["readinessProbe", "startupProbe", "livenessProbe"])
def test_retain_structure_without_nested_values_or_mutation(key):
    probe = {
        "timeoutSeconds": 2,
        "periodSeconds": 3,
        "failureThreshold": 1,
        "httpGet": {
            "port": "http",
            "path": "/health/ready",
            "scheme": "HTTP",
            "host": _MARK,
            "httpHeaders": [{"name": _MARK, "value": _MARK}, {"name": "X-Key", "value": _MARK}],
        },
    }
    saved = deepcopy(probe)
    summary = summarize_container_spec({key: probe})[key]
    assert summary == {
        "timeoutSeconds": 2,
        "periodSeconds": 3,
        "failureThreshold": 1,
        "httpGet": {
            "port": "http",
            "path": "/health/ready",
            "scheme": "HTTP",
            "host": privacy.HIDDEN,
            "httpHeaderCount": 2,
        },
    }
    summary["httpGet"]["port"] = 55
    assert probe == saved


@pytest.mark.parametrize("path", ["/?a=", "/a#", "/ready/", "https://", "/health/live%3f", "/"])
def test_path_values_cannot_become_evidence_of_a_deviation(path):
    cluster = _case("path", _MARK)
    http = cluster.deploys["api"]["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]["httpGet"]
    http["path"] = path + _MARK
    assert _check(cluster).status == "undetermined"


@pytest.mark.parametrize("other", ["exec", "grpc", "tcpSocket"])
def test_conflicting_probe_handlers_veto_http_diagnosis(other):
    cluster = _case("tcp", _MARK)
    probe = cluster.deploys["api"]["spec"]["template"]["spec"]["containers"][0]["readinessProbe"]
    probe[other] = {"port": _MARK, "host": _MARK, "service": _MARK, "command": [_MARK]}
    assert _check(cluster).status == "undetermined"
    assert _MARK not in repr(privacy.probe(probe))


@pytest.mark.parametrize("prefix", ["Readiness", "Liveness", "Startup"])
@pytest.mark.parametrize(
    "detail",
    [
        "AUTH failed: WRONGPASS ",
        "invalid password ",
        "WRONGPASS ",
        "NOAUTH ",
        "HTTP probe failed with statuscode: 404 ",
        "bad body\n",
        "AuthenticationError: ",
    ],
)
def test_event_details_never_create_an_http_match_or_expose_auth_values(prefix, detail):
    raw = {"message": prefix + " probe failed: " + detail + _MARK, "reason": "Unhealthy"}
    message = summarize_events([raw])[0]["message"]
    assert _MARK not in message and "statuscode: 404" not in message
    assert message.startswith(prefix + " probe failed: ")
    assert privacy.event_message("Unhealthy", message) == message


@pytest.mark.parametrize("addr", ["[2001:db8::1]", "192.0.2.1"])
def test_connection_refusals_are_minimized_without_confusing_ports(addr):
    content = f'Readiness probe failed: Get "http://{addr}:8081/?key={_MARK}": dial tcp {addr}:8081: connect: connection refused'
    clean = privacy.event_message("Unhealthy", content)
    assert _MARK not in clean and addr not in clean and ":8081: connect: connection refused" in clean
    assert privacy.event_message("Unhealthy", clean) == clean
    assert _MARK not in privacy.event_message("Unhealthy", content + " " + _MARK)
    assert privacy.event_message("FailedMount", "missing key") == "missing key"
