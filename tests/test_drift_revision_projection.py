"""Only synthetic drafts. No submitted message, tool execution or automatic replacement."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata import _REV
from test_log_filter_dispatch import _batch, _request
from test_table_columns import _service
from test_table_dispatch import _prefix

from scripts import revision_projection_controls as controls
from triage import drift_repair

_NAME = ".metadata.name"
_COUNT = ".spec.replicas"
_ALL = ".spec.template.spec.containers[*].image"
_FIRST = ".spec.template.spec.containers[0].image"
_DEFAULT = (_NAME, _REV, _COUNT, _ALL)


def _table(*fields, **options):
    columns = ",".join(f"private-col.{i}:{f}" for i, f in enumerate(fields or _DEFAULT))
    params = {"namespace": "sample-ns", "kind": "replicasets", "columns": columns, **options}
    return _request(7, json.dumps(params), name="kubernetes_tabular_query")


def _check(h, n=1):
    before = deepcopy(h)
    result = drift_repair.preview_revision_query(h, issued=n, compacted=False)
    assert before == h
    assert all(v not in repr(result) + repr(result.summary()) for v in ("sample-ns", "private", "jq_expr"))
    assert not hasattr(result, "message")
    return result


@pytest.mark.parametrize("paths", [_DEFAULT, (_COUNT, _ALL, _REV, _NAME), (_REV, _NAME, _FIRST)])
def test_fixed_projection_uses_indices_not_user_aliases(paths):
    h = _prefix([_service()], [_service()])
    h[-1] = _batch(_request(4, "{}", name="other"), _table(*paths, label_selector=None))
    prop = _check(h, 3)
    expressions = {
        _NAME: ".metadata.name",
        _REV: '.metadata.annotations["deployment.kubernetes.io/revision"]',
        _COUNT: ".spec.replicas",
        _ALL: "[.spec.template.spec.containers[]? | .image]",
        _FIRST: ".spec.template.spec.containers[0].image",
    }
    expected = ", ".join(f"c{i}: {expressions[path]}" for i, path in enumerate(paths, 1))
    assert prop.params == {
        "namespace": "sample-ns",
        "kind": "replicasets",
        "jq_expr": ".items[] | {" + expected + "}",
        "label_selector": None,
    }
    assert prop.summary() == {
        "state": "confirm_revision_query",
        "tool": "kubernetes_jq_query",
        "revision_column": paths.index(_REV) + 1,
        "columns": len(paths),
    }
    assert _check(h, 1).state == "invalid"
    assert _check(h, 2).state == "unchanged"
    report = drift_repair.inspect(h, compacted=False)
    assert report["previews"] == [] and report["actions"][0]["check"] == prop.state


@pytest.mark.parametrize(
    "fields",
    [
        (_REV,),
        (_NAME, _REV, _NAME),
        (_NAME, _REV, _REV),
        (_NAME, _REV, _ALL, _FIRST),
        (_NAME, _REV, ".metadata.labels"),
        (_NAME, _REV, ".spec.template.spec.containers[1].image"),
        (_NAME, _REV.replace("revision", "other")),
        (_NAME, _REV, "[.spec.selector.app]"),
    ],
)
def test_no_projection_if_any_field_would_be_lost_or_ambiguous(fields):
    assert not _check([_batch(_table(*fields))]).params


@pytest.mark.parametrize(
    "option",
    [
        {"namespace": None},
        {"namespace": "all.ns"},
        {"namespace": ""},
        {"kind": "deployments"},
        {"filter_pattern": " "},
        {"filter_pattern": "foo"},
        {"label_selector": "team=frontend"},
        {"field_selector": "null"},
        {"field_selector": "metadata.name=frontend"},
    ],
)
def test_no_widening_from_selectors_or_text_filters(option):
    h = [_batch(_table(**option))]
    result = _check(h)
    assert not result.params
    if "filter_pattern" in option:
        assert result.state == "review_row_filter"


def test_an_equivalent_existing_jq_call_blocks_the_suggestion():
    req = _table()
    params = _check([_batch(req)]).params
    peer = _request(
        5, json.dumps({**params, "label_selector": "", "field_selector": None}), name="kubernetes_jq_query"
    )
    assert not _check([_batch(req, peer)]).params


@pytest.mark.parametrize("order", ["nv", *controls._ORDERS])
def test_canned_queries_and_independent_oracle_keep_empty_and_missing_distinct(order):
    fixed = controls._fixed(order)
    assert fixed["kind"] == "replicasets" and "private" not in fixed["jq_expr"]
    expected = [controls._expected(order, v) for _, v in controls._fixtures()]
    assert [v[f"c{order.index('v') + 1}"] for v in expected] == ["17", None, "", "0"]
    assert all(len(v) == len(order) for v in expected)


def test_only_current_unsigned_drafts():
    h = [_batch(_table())]
    assert _check(h, True).state == "invalid"
    assert not drift_repair.preview_revision_query(h, issued=1, compacted=True).params
    h[-1]["approval_token"] = "private"
    assert not _check(h).params
