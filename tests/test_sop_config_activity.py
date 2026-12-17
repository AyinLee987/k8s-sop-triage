"""ConfigMap manager times are hints, never fallback key-update timestamps."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from fake_cluster import NS, FakeCluster

from triage.budget import Budget
from triage.kube import FakeRunner, KubeResult
from triage.tools import ReadOnlyTools, summarize_configmap

START = "2026-03-09T10:02:00Z"
STAMP = "2026-03-09T10:02:00.000000001Z"
LAST = "2026-03-09T12:01:00+01:00"
TREE = {"f:data": {"f:KEY_PREFIX": {}}}


def _entry(stamp=STAMP, tree=TREE):
    return {
        "fieldsType": "FieldsV1",
        "operation": "Update",
        "apiVersion": "v1",
        "manager": "private-client",
        "time": stamp,
        "fieldsV1": deepcopy(tree),
    }


def _cm(entries):
    return {
        "metadata": {
            "name": "app-config",
            "namespace": NS,
            "creationTimestamp": START,
            "managedFields": entries,
        },
        "data": {"KEY_PREFIX": "test"},
    }


def test_one_requested_map_asks_for_ownership_only_on_the_existing_read():
    tools = ReadOnlyTools(FakeRunner(FakeCluster("config_drift").handle), NS, Budget())
    app = tools.get_configmap("app-config")
    assert app["namespace"] == NS and app["key_prefix_activity"] == "2026-11-20T10:02:00Z"
    assert tools.get_configmap("app-config")["note"]
    other = tools.get_configmap("redis-config")
    assert "key_prefix_activity" not in other and other["last_updated"] is None
    one, two = tools.runner.calls
    assert one == ["-n", NS, "get", "configmap", "app-config", "--show-managed-fields", "-o", "json"]
    assert two == ["-n", NS, "get", "configmap", "redis-config", "-o", "json"]
    assert tools.budget.tool_calls == 2 and tools.budget.duplicate_calls == 1
    assert "fieldsV1" not in repr(app) and "kubectl" not in repr(app)


@pytest.mark.parametrize(
    "entry", [None, [], {}, False, [{}], [None], [_entry("bad")], [_entry("2026-03-09T10:02:01")]]
)
def test_missing_or_damaged_clocks_never_use_creation(entry):
    record = summarize_configmap(_cm(entry))
    assert record["last_updated"] is None and "key_prefix_activity" not in record


@pytest.mark.parametrize("reverse", [False, True])
def test_unrelated_updates_cannot_replace_the_key_hint(reverse):
    entries = [
        _entry(),
        _entry(LAST, {"f:metadata": {"f:labels": {}}}),
        _entry("2026-03-09T18:00:00+08:00", {"f:data": {"f:OTHER": {}}}),
    ]
    if reverse:
        entries.reverse()
    source = _cm(entries)
    saved = deepcopy(source)
    result = summarize_configmap(source)
    assert source == saved and result["last_updated"] == LAST and result["key_prefix_activity"] == STAMP
    assert all(key not in str(result) for key in ("private-client", "fieldsV1", "f:labels"))


@pytest.mark.parametrize(
    "patch",
    [
        {"time": START},
        {"time": "2026-03-09T10:01:00Z"},
        {"operation": "Apply"},
        {"apiVersion": "v2"},
        {"subresource": "status"},
        {"fieldsType": "FieldsV2"},
        {"manager": ""},
        {"fieldsV1": None},
        {"fieldsV1": {"f:data": {"f:KEY_PREFIX": {}, "f:READ_BLOCK_MS": {}}}},
        {"fieldsV1": {**TREE, "f:metadata": {}}},
        {"fieldsV1": {"f:data": {"f:KEY_PREFIX": None}}},
        {"fieldsV1": {"f:data": "ambiguous"}},
        {"fieldsV1": {"f:data": {"f:CONSUMER_GROUP": {}}}},
    ],
)
def test_activity_requires_unique_specific_entry(patch):
    record = summarize_configmap(_cm([{**_entry(), **patch}]))
    assert "key_prefix_activity" not in record


@pytest.mark.parametrize("case", ["multiple", "clipped", "no_key", "no_creation", "unrelated"])
def test_no_key_evidence_for_other_or_ambiguous_read(case):
    source = _cm([_entry()])
    if case == "multiple":
        source["metadata"]["managedFields"].append(_entry(LAST))
    if case == "clipped":
        source["data"]["KEY_PREFIX"] = "x" * 2001
    if case == "no_key":
        source["data"] = {}
    if case == "no_creation":
        del source["metadata"]["creationTimestamp"]
    if case == "unrelated":
        source["metadata"]["name"] = "redis-config"
    result = summarize_configmap(source)
    assert "key_prefix_activity" not in result
    assert (result.get("clipped_keys") == ["KEY_PREFIX"]) == (case == "clipped")


@pytest.mark.parametrize(
    "patch",
    [
        {"kind": "Secret"},
        {"apiVersion": "v9"},
        {"data": None},
        {"data": {"x": True}},
        {"metadata": None},
        {"metadata": {"name": "app-config", "namespace": "other"}},
        {"metadata": {"namespace": NS, "name": "other"}},
    ],
)
def test_only_matching_configmap_can_supply_the_clock(patch):
    row = {"kind": "ConfigMap", "apiVersion": "v1", **_cm([_entry()]), **patch}
    tools = ReadOnlyTools(FakeRunner(lambda args: KubeResult(True, json.dumps(row))), NS, Budget())
    response = tools.get_configmap("app-config")
    assert response["error"] == "bad_output" and "data" not in response and "private" not in repr(response)
