"""Synthetic snapshots. Only a visible name, creation time and revision may be paired."""

import json
from copy import deepcopy

import pytest
from test_decision_ports import _selector
from test_endpoint_query import query
from test_table_columns import _table
from test_tool_localization_query import _raw

from scripts import drift_metadata_rows as audit

_KEY = "deployment.kubernetes.io/revision"
_START = "2026-03-02T00:00:00Z"
_OLD = "2026-02-08T00:00:00Z"
_ONE = "private-a"
_TWO = "private-b"
_DIRECT = (
    '.items[] | {n:.metadata.name,created:.metadata.creationTimestamp,r:.metadata.annotations["'
    + _KEY
    + '"]}'
)
_MAP = _DIRECT.replace('["' + _KEY + '"]', "")
_TABLE = "N:.metadata.name,C:.metadata.creationTimestamp,R:.metadata.annotations." + _KEY
_ROW = {"n": _ONE, "created": _START, "r": "7654321"}


def _origin(names=(_ONE, _TWO), *, columns=_TABLE, **kwargs):
    item = _table("replicasets", columns, count=len(names), **kwargs)
    content = item["result"]
    data = json.loads(content["data"])
    data["rows"] = [f"{name}    {_START}    <none>" for name in names]
    content["data"] = json.dumps(data)
    return item


def _page(rows, expr=_DIRECT, *, total=None, version="apps/v1"):
    item = query(expr, rows, kind="replicasets", version=version)
    content = item["result"]
    data = json.loads(content["data"])
    data["total_items_processed"] = total if total is not None else len(rows)
    content["data"] = json.dumps(data)
    return item


def _run(*batches):
    raw = _raw(*batches)
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    (row,) = audit.audit(raw["messages"], raw["tool_calls"])
    assert raw == before
    assert all(key not in json.dumps(row) for key in (_ONE, _TWO, _START, _OLD, "7654321", _KEY))
    return row


def _pick(predicate):
    return _DIRECT.replace(".items[]", ".items[] | select(" + predicate + ")")


def test_earlier_parallel_and_later_are_separate_snapshots_with_different_creation_times():
    old = _page([_ROW])
    together = _page([dict(_ROW, n=_TWO), dict(_ROW, created=_OLD)])
    later = _page([dict(_ROW, r={_KEY: "7654321"}), dict(_ROW, n="neighbor", r={_KEY: "1"})], _MAP)
    row = _run([old], [_origin(), together], [later])
    assert row["shown"] == 2 and row["issued"] == 2 and row["archive"] == 3
    pages = row["pages"]
    assert [p["phase"] for p in pages] == ["earlier", "parallel", "later"]
    assert [p["archive"] for p in pages] == [4, 2, 1]
    assert [p["with_revision"] for p in pages] == [1, 1, 1]
    assert [p["unpaired_original"] for p in pages] == [1, 1, 1]
    assert pages[1]["changed_creation"] == 1 and pages[2]["outside"] == 1


@pytest.mark.parametrize("expr", [_DIRECT, _MAP])
def test_missing_is_not_a_revision_and_is_not_an_unpaired_row(expr):
    value = {"other": "7654321"} if expr == _MAP else None
    (page,) = _run([_origin(pattern="private")], [_page([dict(_ROW, r=value)], expr)])["pages"]
    assert page["without_revision"] == page["same_name_and_creation"] == 1
    assert page["with_revision"] == 0 and page["unpaired_original"] == 1


@pytest.mark.parametrize(
    "predicate,expected",
    [
        ('.metadata.name=="private-a" or .metadata.name=="private-z"', "names"),
        ('.metadata.name=="unrelated"', None),
        ('.metadata.name|test("^private-a$|neighbor")', "pattern"),
        ('.metadata.name|test("^private-b$")', None),
        ('.metadata.name|test("private.*")', None),
        ('.metadata.name|test("private-(a|b)")', None),
        ('.metadata.name|test("")', None),
    ],
)
def test_closed_literal_predicates_filter_rows_without_evaluating_a_query(predicate, expected):
    (page,) = _run([_origin()], [_page([_ROW], _pick(predicate), total=2)])["pages"]
    if expected:
        assert page["selection"] == expected and page["with_revision"] == 1
    else:
        assert page["state"] == "unverified" and "with_revision" not in page


def test_name_selection_has_a_distinct_denominator_and_does_not_fill_missing_targets():
    expr = _pick(
        '.metadata.name=="private-a" or .metadata.name=="private-b" or .metadata.name=="private-a"'
        ' or .metadata.name=="outside"'
    )
    (page,) = _run([_origin()], [_page([_ROW, dict(_ROW, n="outside", r=None)], expr)])["pages"]
    assert page["explicit_targets"] == {"requested": 3, "in_original": 2, "returned": 2, "with_revision": 1}
    assert page["outside"] == page["unpaired_original"] == page["with_revision"] == 1
    assert "explicit_targets" not in _run([_origin()], [_page([_ROW])])["pages"][0]


def test_all_requested_names_can_be_found_without_covering_the_original_table():
    expr = _pick('.metadata.name=="private-a"')
    (page,) = _run([_origin()], [_page([_ROW], expr)])["pages"]
    assert page["explicit_targets"] == {"requested": 1, "in_original": 1, "returned": 1, "with_revision": 1}
    assert page["unpaired_original"] == 1


@pytest.mark.parametrize(
    "page",
    [
        _page([_ROW, _ROW]),
        _page([_ROW], total=3),
        _page([_ROW], version="v1"),
        _page([dict(_ROW, n="Private")]),
        _page([dict(_ROW, created="2026-02-29T00:00:00Z")]),
        _page([dict(_ROW, r="0")]),
        _page([dict(_ROW, r="01")]),
        _page([dict(_ROW, r=str(2**63))]),
        _page([dict(_ROW, r=123)]),
        _page([dict(_ROW, r={"wrong": "1"})]),
        _page([dict(_ROW, r={_KEY: "1", "other": {"x": True}})], _MAP),
        _page(
            [dict(_ROW, r={_KEY: "1", "other": "x"}, extra="y")],
            _MAP[:-1] + ',extra:.metadata.annotations["other"]}',
        ),
        _page([_ROW], _DIRECT.replace(".metadata.name", ".metadata.namespace")),
        _page([_ROW], _DIRECT.replace(".metadata.creationTimestamp", ".metadata.resourceVersion")),
        _page([_ROW], _DIRECT.replace(".metadata.annotations", ".spec.template.metadata.annotations")),
        _page([_ROW], _DIRECT.replace(".metadata.name", "(.metadata.name|tostring)")),
        _page([_ROW], _DIRECT.replace("n:", "n:.metadata.name,n:")),
        _page([_ROW], _DIRECT.replace(_KEY, "unrelated")),
        _page([_ROW], _DIRECT + "| {n:.created,created:.n,r:.r}"),
    ],
)
def test_unverifiable_peers_never_count_as_zero_or_as_recovered(page):
    (peer,) = _run([_origin()], [page])["pages"]
    assert peer["state"] == "unverified" and "with_revision" not in peer


@pytest.mark.parametrize(
    "origin",
    [
        _origin((_ONE, _ONE)),
        _origin(("private x",)),
        _origin(("Uppercase",)),
        _origin(columns=_TABLE.replace(".metadata.name", ".metadata.namespace")),
        _origin(columns=_TABLE.replace(".metadata.creationTimestamp", ".metadata.uid")),
    ],
)
def test_cannot_bind_table_yields_no_denominator(origin):
    row = _run([origin], [_page([_ROW])])
    assert row["state"] == "unverified" and "shown" not in row


def test_no_original_rows_and_no_transfer_across_scopes():
    assert _run([_origin(())], [_page([_ROW])])["state"] == "empty"
    assert _run([_origin(namespace="another")], [_page([_ROW])])["pages"] == []
    assert _run([_origin(label="app=private")], [_page([_ROW])])["state"] == "unverified"
    altered = _selector(_page([_ROW]), "label_selector", "app=private", "app=private")
    (page,) = _run([_origin()], [altered])["pages"]
    assert page["state"] == "other_selectors" and "with_revision" not in page


@pytest.mark.parametrize("namespace", ["*", "   ", "bad.space", "Unsafe", "x" * 64])
def test_invalid_namespace_does_not_qualify_as_one_scope(namespace):
    assert _run([_origin(namespace=namespace)])["state"] == "unverified"


def test_mutated_receipt_is_rejected_even_when_the_source_appears_later():
    raw = _raw([_page([_ROW])], [_origin()])
    raw["tool_calls"][0]["result"]["data"] = "{}"
    with pytest.raises(ValueError):
        audit.audit(raw["messages"], raw["tool_calls"])
