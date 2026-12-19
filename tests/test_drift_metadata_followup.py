"""Evidence for a second tool must be a verified projection, not a matching string."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_endpoint_query import query as _query
from test_table_columns import _LABEL, _LABEL_ERROR, _NAME, _table
from test_tool_localization_query import _raw

from scripts import drift_metadata_followup as replay

_KEY = "kubernetes.io/service-name"
_DIRECT = '.items[] | {name: .metadata.name, value: .metadata.labels["kubernetes.io/service-name"]}'
_ENTRY = {"name": "private-slice", "value": "private-web"}


def query(expr, rows, **kwargs):
    """These fixtures project one output row per input unless explicitly testing a conflict."""
    page = _query(expr, rows, **kwargs)
    result = page["result"]
    data = json.loads(result["data"])
    data["total_items_processed"] = len(rows)
    result["data"] = json.dumps(data)
    return page


def _first(**kwargs):
    return _table("endpointslices", _NAME + ",SVC:.metadata.labels." + _KEY, count=1, **kwargs)


def _audit(*batches):
    raw = _raw(*batches)
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    (item,) = replay.audit(raw["messages"], raw["tool_calls"])
    assert raw == before and "private-" not in json.dumps(item)
    return item


def test_separate_earlier_parallel_and_later_with_reversed_archive():
    direct = query(_DIRECT, [_ENTRY])
    row = _audit([direct], [_first(), deepcopy(direct)], [deepcopy(direct)])
    assert row["kind"] == "metadata_path" and row["issued"] == 2 and row["archive"] == 3
    assert [p["phase"] for p in row["peers"]] == ["earlier", "parallel", "later"]
    first, second, last = row["peers"]
    assert "values" not in first and "values" not in second
    assert last["archive"] == 1 and last["same_selectors"]
    assert last["values"] == {"mode": "key", "named": True, "selected": False, "rows": 1, "nonblank": 1}


def test_entire_map_requires_the_exact_key_and_counts_missing_separately():
    expr = '.items[] | select(.metadata.name | test("^private-")) | {n:.metadata.name,svc:.metadata.labels}'
    rows = [{"n": "private-a", "svc": {_KEY: "web"}}, {"n": "private-b", "svc": {"other": "not-target"}}]
    issue = _table("endpointslices", _LABEL, error=_LABEL_ERROR, pattern="private-filter")
    row = _audit([issue], [query(expr, rows)])
    assert row["kind"] == "quoted_key" and row["text_filter"]
    assert row["peers"][0]["values"] == {
        "mode": "map",
        "named": True,
        "selected": True,
        "rows": 2,
        "nonblank": 1,
    }


@pytest.mark.parametrize(
    "expr",
    [
        '.items[] | select(.metadata.labels["kubernetes.io/service-name"]=="x") | {name:.metadata.name}',
        '.items[] | {name:.metadata.name,value:"kubernetes.io/service-name"}',
        _DIRECT.replace("labels", "annotations"),
        _DIRECT.replace("service-name", "service-name-alt"),
        _DIRECT.replace("value:", "value:.other,value:"),
        _DIRECT + ' | {name:.name,value:"decoy"}',
        _DIRECT.replace(".items[]", ".items[] | .spec.template"),
        _DIRECT.replace(".metadata.labels", ".metadata.labels // .other"),
        _DIRECT.replace(".metadata.labels", ".spec.template.metadata.labels"),
        _DIRECT + " #private",
    ],
)
def test_filters_nested_values_and_rewrites_are_not_direct_projections(expr):
    assert replay._projection(expr, "endpointslices") is None


@pytest.mark.parametrize("damage", ["wrong_api", "duplicate", "object", "wrong_key", "blank_name"])
def test_nonempty_is_not_sufficient_for_an_attributed_field(damage):
    rows = [dict(_ENTRY)]
    version = "discovery.k8s.io/v1"
    if damage == "duplicate":
        rows *= 2
    elif damage == "object":
        rows[0]["value"] = {}
    elif damage == "wrong_key":
        rows[0]["unrelated"] = rows[0].pop("value")
    elif damage == "blank_name":
        rows[0]["name"] = ""
    else:
        version = "v1"
    peer = _audit([_first()], [query(_DIRECT, rows, version=version)])["peers"][0]
    assert "values" not in peer


def test_without_name_and_with_changed_selector():
    expr = _DIRECT.replace("name: .metadata.name, ", "")
    peer = _audit([_first(label="tier=backend")], [query(expr, [{"value": "web"}])])["peers"][0]
    assert not peer["same_selectors"] and not peer["values"]["named"] and peer["values"]["nonblank"] == 1


def test_corrupt_archive_cannot_create_a_success():
    raw = _raw([_first()], [query(_DIRECT, [_ENTRY])])
    raw["tool_calls"][1]["result"]["data"] = "replaced"
    with pytest.raises(ValueError):
        replay.audit(raw["messages"], raw["tool_calls"])
