"""Pod password declarations, not values, are compared inside one namespace overview."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from fake_cluster import NS
from sop_overview_replay import inventory
from sop_redis_event_replay import tools_for
from sop_redis_source_replay import FIELD, LABEL, MARKER, MODES, VIEWS, inputs, setup

from triage import redis_source


@pytest.mark.parametrize("view", VIEWS)
@pytest.mark.parametrize("mode", MODES)
def test_only_the_instance_with_an_auth_error_is_cited(view, mode):
    text, facts, counters = inputs(view, mode)
    confirmed = mode in ("direct", "name", "key")
    assert counters["delta"] == int(confirmed)
    assert counters["notice"] == int(confirmed)
    assert counters["another"] == int(mode == "sibling")
    assert "没有覆盖" not in text and "实际使用的密码来源" in text
    if confirmed:
        (row,) = [p for p in facts["pods"] if FIELD in p]
        assert row[FIELD] == {
            "pod": "direct" if mode == "direct" else "other_reference",
            "template": "redis_auth",
        }
        assert row["name"] in text
    if mode == "sibling":
        assert LABEL not in text and FIELD not in text


def _pair(mode="direct"):
    cluster, pod = setup("branch", mode)
    return cluster.deploys["api"], cluster.pods[pod]


@pytest.mark.parametrize("side", [0, 1])
@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "extra",
        "duplicate",
        "alternate",
        "optional",
        "unknown",
        "sidecar",
        "other_container",
        "forward",
        "deleted",
        "namespace",
        "api_version",
    ],
)
def test_incomplete_or_ambiguous_declarations_are_unavailable(side, damage):
    items = _pair()
    target = items[side]
    spec = target["spec"] if side else target["spec"]["template"]["spec"]
    c = spec["containers"][0]
    var = c["env"][0]
    if damage == "missing":
        del c["env"][0]
    elif damage == "extra":
        var["unrelated"] = None
    elif damage == "duplicate":
        c["env"].append(deepcopy(var))
    elif damage == "alternate":
        var.update(value=MARKER, valueFrom={"secretKeyRef": {"name": "a", "key": "b"}})
    elif damage == "optional":
        c["env"][0] = {
            "name": "REDIS_PASSWORD",
            "valueFrom": {"secretKeyRef": {"name": "x", "key": "y", "optional": True}},
        }
    elif damage == "unknown":
        c["env"][0] = {"name": "REDIS_PASSWORD", "valueFrom": {"fieldRef": {}}}
    elif damage == "sidecar":
        spec["containers"].append({"name": "other"})
    elif damage == "other_container":
        c["name"] = "other"
    elif damage == "forward":
        c["env"][0] = {"name": "REDIS_PASSWORD", "valueFrom": {"secretKeyRef": {}, "fieldRef": {}}}
    elif damage == "deleted":
        target["metadata"]["deletionTimestamp"] = "old"
    elif damage == "namespace":
        target["metadata"]["namespace"] = "other"
    else:
        target["apiVersion"] = "other"
    before = deepcopy(items)
    assert not redis_source.differences(items, NS) and items == before


@pytest.mark.parametrize(
    "damage", ["multiple", "false", "owner_name", "owner_kind", "selector", "label", "pod", "deployment"]
)
def test_ambiguous_ownership_never_authorizes_an_observation(damage):
    d, p = _pair()
    items = [d, p]
    owner = p["metadata"]["ownerReferences"][0]
    if damage == "multiple":
        p["metadata"]["ownerReferences"].append(deepcopy(owner))
    elif damage == "false":
        owner["controller"] = False
    elif damage == "owner_name":
        owner["name"] = "api-other"
    elif damage == "owner_kind":
        owner["kind"] = "Deployment"
    elif damage == "selector":
        d["spec"]["selector"]["matchExpressions"] = []
    elif damage == "label":
        p["metadata"]["labels"]["app"] = "other"
    elif damage == "pod":
        items.append(deepcopy(p))
    else:
        items.append(deepcopy(d))
    assert not redis_source.differences(items, NS)


@pytest.mark.parametrize("value", [MARKER, "z" * 8000, "", "$(NAME)"])
def test_no_comparison_of_private_values_even_when_both_appear_direct(value):
    d, p = _pair()
    assert redis_source.differences([d, p], NS)
    d["spec"]["template"]["spec"]["containers"][0]["env"][0] = {"name": "REDIS_PASSWORD", "value": value}
    assert not redis_source.differences([d, p], NS)
    assert inputs("branch", "direct", MARKER) == inputs("branch", "direct", "x" * 8000)


def _overview(cluster, limit):
    tools = tools_for(cluster)
    tools.max_chars = limit
    return tools.overview()


def test_optional_deltas_never_evict_the_original_inventory_or_start_times():
    baseline, _ = setup("branch", "original")
    changed, _ = setup("branch", "direct")
    expected = _overview(baseline, 100000)
    length = len(json.dumps(expected, ensure_ascii=False))
    assert _overview(changed, length) == expected
    assert FIELD in repr(_overview(changed, 100000))
    crowded = inventory("secret_rotated", 17)
    short = _overview(crowded, 6000)
    assert short["omitted_fields"]
    for p in crowded.pods.values():
        if p["metadata"]["labels"]["app"] == "worker":
            p["spec"]["containers"][0]["env"][0] = {"name": "REDIS_PASSWORD", "value": MARKER}
    assert _overview(crowded, 6000) == short
