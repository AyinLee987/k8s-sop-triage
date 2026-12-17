"""Unreadable output has never passed the normal value-specific privacy filters."""

from __future__ import annotations

import json

import pytest
from fake_cluster import NS
from sop_error_privacy_replay import MARKS, MODES, TARGETS, Damaged, damaged

from triage.budget import Budget
from triage.kube import FakeRunner, KubeResult
from triage.tools import ReadOnlyTools

EXPECTED = {"timeout": "timeout", "forbidden": "forbidden", "failed": "kubectl_failed", "partial": "bad_output"}


@pytest.mark.parametrize(
    "mode,target", [(mode, key) for mode in MODES for key in TARGETS if (mode, key) != ("partial", "logs")]
)
def test_error_category_survives_including_in_nested_service_response(mode, target):
    name, args = TARGETS[target]
    pairs = []
    for marker in MARKS:
        tools = ReadOnlyTools(FakeRunner(Damaged(target, mode, marker).handle), NS, Budget())
        first = tools.dispatch(name, args)
        cached = tools.dispatch(name, args)
        assert tools.budget.duplicate_calls == 1
        assert tools.budget.tool_calls == 1
        assert len(tools.runner.calls) == (2 if target == "endpointslices" else 1)
        issue = first["endpoints_error"] if target == "endpointslices" else first
        assert issue["error"] == EXPECTED[mode]
        assert "invented-canary" not in repr((first, cached, tools._cache, tools.trace.events))
        pairs.append((first, cached, tools._cache))
    assert pairs[0] == pairs[1]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    "name,args",
    [
        ("overview", {}),
        ("get_pod", {"name": "redis-0"}),
        ("get_workload", {"kind": "deployment", "name": "api"}),
        ("get_configmap", {"name": "app-config"}),
    ],
)
def test_only_fixed_error_text_on_object_reads(mode, name, args):
    tools = ReadOnlyTools(FakeRunner(lambda _: damaged(mode, MARKS[0])), NS, Budget())
    issue = tools.dispatch(name, args)
    assert issue["error"] == EXPECTED[mode]
    assert MARKS[0] not in repr((issue, tools._cache, tools.trace.events))
    assert len(tools.runner.calls) == 1


@pytest.mark.parametrize(
    "raw",
    [
        "[]",
        "null",
        '{"name":"x","name":"y"}',
        '{"nested":{"x":1,"x":2}}',
        '{"x":NaN}',
        '{"x":1e999}',
        '{"x":"\\ud800"}',
        '{"x":' + "[" * 525 + "1" + "]" * 525 + "}",
        '{"fragment":"invented-canary-a",',
        '{"x":' + "9" * 10000 + "}",
    ],
)
def test_not_a_unique_valid_json_object(raw):
    tools = ReadOnlyTools(FakeRunner(lambda _: KubeResult(True, raw)), NS, Budget())
    packet = tools.get_pod("redis-0")
    assert packet == {"error": "bad_output", "message": "Invalid kubectl JSON object"}
    assert "canary" not in json.dumps(tools.trace.events)


def test_success_with_diagnostics_on_stderr_never_exposes_them():
    data = json.dumps({"kind": "Pod", "metadata": {"name": "redis-0"}})
    tools = ReadOnlyTools(FakeRunner(lambda _: KubeResult(True, data, MARKS[0])), NS, Budget())
    view = tools.get_pod("redis-0")
    assert view["name"] == "redis-0"
    assert MARKS[0] not in repr((tools._cache, tools.trace.events))
