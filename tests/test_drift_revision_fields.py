"""Projection changes are conditional on the user's task, never an automatic approval."""

import json
from copy import deepcopy

import drift_revision_replay
import pytest
from test_drift_metadata import _REV
from test_log_filter_dispatch import _batch, _request
from test_table_columns import _REPAIRED, _SERVICES

from triage import drift_revision


def _fn(query, resource="services", *, kind="table", **scope):
    name, key = (
        ("kubernetes_tabular_query", "columns") if kind == "table" else ("kubernetes_jq_query", "jq_expr")
    )
    params = {"kind": resource, "namespace": "demo", key: query, **scope}
    return {"name": name, "arguments": json.dumps(params)}


def _review(before, after):
    h = [_batch(_request(9, before["arguments"], name=before["name"]))]
    original = deepcopy((h, after))
    result = drift_revision.compare(h, compacted=False, issued=1, replacement=after)
    assert (h, after) == original
    assert all(
        secret not in repr(result)
        for secret in ("demo", "SENSITIVE", "private", ".spec.", "jq_expr", "metadata.")
    )
    return result


def test_same_alias_cannot_hide_another_source_and_unknown_width_stays_open():
    correct = _review(_fn(_SERVICES), _fn(_REPAIRED))
    assert correct["changes"] == [] and correct["confirm"] == ["service_port"]
    assert correct["before"] == ["invalid_column_path"] and not correct["after"]
    swapped = _review(_fn(_SERVICES), _fn(_REPAIRED.replace(".spec.selector.app", ".metadata.labels.app")))
    assert swapped["changes"] == [
        {"field": "object_label_app", "change": "added"},
        {"field": "selector_app", "change": "removed"},
    ]


@pytest.mark.parametrize("index", ["", "0"])
def test_first_item_and_full_projection_are_different_in_both_directions(index):
    source = _fn(f"N:.metadata.name,P:.spec.ports[{index}].port")
    full = _fn("Alias:.metadata.name,Other:.spec.ports[*].port")
    for a, b, counts in ((source, full, ("first", "all")), (full, source, ("all", "first"))):
        result = _review(a, b)
        assert not result["before"] and not result["after"]
        assert result["changes"] == [
            {"field": "service_port", "change": "changed", "from": counts[0], "to": counts[1]}
        ]


def test_scope_and_projection_are_separate_even_when_filter_text_is_unchanged():
    a = _fn(_REPAIRED, filter_pattern="SENSITIVE", field_selector="metadata.name=edge-a")
    b = _fn("N:.metadata.name", filter_pattern="SENSITIVE", label_selector="app=edge-a")
    r = _review(a, b)
    assert r["confirm"] == ["row_filter"]
    assert {v["field"] for v in r["changes"]} == {
        "field_selector",
        "label_selector",
        "service_port",
        "service_type",
        "selector_app",
    }


@pytest.mark.parametrize(
    "expr",
    [
        ".items[] | select(.spec.replicas) | {n:.metadata.name}",
        ".items[] | {n:.metadata.name,n:.spec.replicas}",
        ".items[] | {n:.metadata.name} | .n",
        ".items[] | {n:.metadata.name,v:.metadata.annotations}",
        ".items[] | {n:.metadata.name,v:.spec.template.spec.containers[].image}",
        ".items[] | {n:.metadata.name,v:.metadata.name}",
        ".items[] | {n:.metadata.name,v:.spec.replicas} # SENSITIVE",
    ],
)
def test_unrecognized_expression_preserves_scope_delta_without_claiming_field_loss(expr):
    a = _fn("N:.metadata.name,R:" + _REV, "replicasets", filter_pattern="SENSITIVE")
    b = _fn(expr, "replicasets", kind="jq")
    r = _review(a, b)
    assert r["state"] == "partial" and r["tool_changed"]
    assert r["confirm"] == ["tool", "row_filter", "projection"]
    assert r["changes"] == [{"field": "filter_pattern", "change": "removed"}]


def test_revision_query_can_keep_an_image_array_but_lose_a_replica_count():
    request = _fn(
        "N:.metadata.name,Q:.status.readyReplicas,I:.spec.template.spec.containers[*].image,R:" + _REV,
        "replicasets",
    )
    other = _fn(
        '.items[] | {name:.metadata.name,rev:.metadata.annotations["deployment.kubernetes.io/revision"],imgs:[.spec.template.spec.containers[]? | .image]}',
        "replicasets",
        kind="jq",
    )
    r = _review(request, other)
    assert r["state"] == "compared" and r["changes"] == [{"field": "ready_replicas", "change": "removed"}]
    assert r["confirm"] == ["tool"] and not r["after"]


def test_frozen_choices_include_a_correct_scope_change_and_an_unsupported_projection():
    rows = drift_revision_replay.synthetic()
    assert len(rows) == 24 and all(not r["peer_delta"] for r in rows.values())
    assert rows["3.3-A"]["chosen_by_key"] and not rows["1.2-A"]["chosen_by_key"]
    assert rows["3.3-A"]["changes"] == rows["1.2-A"]["changes"] == ["service_port"]
    assert rows["1.1-A"]["changes"] == ["ready_replicas"] and not rows["1.1-B"]["changes"]
    assert rows["4.3-B"]["state"] == "partial" and rows["4.3-B"]["changes"] == ["filter_pattern"]
