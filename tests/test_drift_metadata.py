"""A wrong path can produce a normal row. The draft alone is enough for localization."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_table_columns import _NAME, _table
from test_tool_localization_query import _raw

from scripts import drift_metadata
from triage import decision_metadata

_REV = ".metadata.annotations.deployment.kubernetes.io/revision"
_SVC = ".metadata.labels.kubernetes.io/service-name"


def _request(path, *, kind="replicasets"):
    raw = _raw([_table(kind, "COL:" + path, count=1)])
    return raw["messages"][2]["tool_calls"][0]


@pytest.mark.parametrize(
    "path",
    [
        _REV.replace(".", r"\.", 1),
        _REV.replace("deployment.kubernetes.io", r"deployment\.kubernetes\.io"),
        _SVC.replace("kubernetes.io", r"kubernetes\.io"),
        ".metadata.labels.team",
        ".metadata.labels.example/team",
        ".metadata.labels",
        ".spec.template" + _REV,
        '.metadata.labels["kubernetes.io/service-name"]',
        ".metadata.labels['tier']",
        _SVC + ",COL:.metadata.name",
        ".items[]" + _REV,
        ".metadata.labels.foo.*",
    ],
)
def test_neither_slash_nor_empty_result_alone_is_an_error(path):
    assert not list(decision_metadata.checks(1, [(1, _request(path))]))


def test_map_path_requires_an_unambiguous_supported_table():
    req = _request(_REV)
    (entry,) = decision_metadata.checks(1, [(2, req)])
    assert entry["metadata"] == [{"column": 1, "map": "annotations"}]
    assert not list(decision_metadata.checks(1, [(2, _request(_REV, kind="custom"))]))
    jq = deepcopy(req)
    jq["function"]["name"] = "kubernetes_jq_query"
    assert not list(decision_metadata.checks(1, [(2, jq)]))
    for key in ["data", "params"]:
        changed = deepcopy(req)
        changed[key] = _SVC
        assert not list(decision_metadata.checks(1, [(2, changed)]))
    fn = req["function"]
    fn["arguments"] = fn["arguments"][:-1] + ',"columns":"A:.status"}'
    assert not list(decision_metadata.checks(1, [(2, req)]))


def test_two_columns_one_request_and_out_of_order_archives():
    first = _table(
        "replicasets", _NAME + ",REV:" + _REV + ",TEAM:.metadata.labels.company.example/team", count=2
    )
    second = _table("endpointslices", "SVC:" + _SVC, count=0)
    raw = _raw([first, second])
    raw["tool_calls"].reverse()
    h = raw["messages"]
    saved = deepcopy(raw)
    drafts = list(enumerate(h[2]["tool_calls"], 1))
    at_issue = list(decision_metadata.checks(1, drafts))
    assert len(at_issue) == 2 and at_issue[0]["metadata"] == [
        {"column": 2, "map": "annotations"},
        {"column": 3, "map": "labels"},
    ]
    counts, rows = drift_metadata.audit(h, raw["tool_calls"])
    assert counts["calls"] == 2 and counts["nonempty"] == counts["empty"] == 1
    assert counts["rows"] == 2 and counts["none_tokens"] == 0
    assert [(e["issued"], e["archive"], e["visible_from"]) for e in rows] == [(1, 2, 2), (2, 1, 2)]
    assert all("page" not in event and "archive" not in event for event in at_issue)
    assert _REV not in json.dumps(rows) and _SVC not in json.dumps(rows)
    assert raw == saved
    raw["tool_calls"][0]["result"]["data"] = "replaced"
    with pytest.raises(ValueError):
        drift_metadata.audit(h, raw["tool_calls"])
    assert list(decision_metadata.checks(1, drafts)) == at_issue
