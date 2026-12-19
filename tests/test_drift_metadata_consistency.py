"""Check synthetic jq receipts as data, without evaluating any stored expression."""

import json

import pytest
from test_decision_ports import _selector
from test_drift_metadata_followup import _DIRECT as LABEL
from test_drift_metadata_followup import _ENTRY, _first
from test_drift_metadata_followup import _KEY as SERVICE
from test_drift_metadata_rows import _KEY, _MAP, _ROW, _origin, _page, _pick
from test_endpoint_query import query
from test_tool_localization_query import _raw

from scripts import drift_prefix_metadata as meta
from triage import decision_drift


def _trace(source, page):
    history = _raw([source], [page])["messages"]
    record = decision_drift.locate(history, compacted=False)
    assert record and len(record["metadata_checks"]) == 1
    return meta.trace(history, record["metadata_checks"])


def _slice(expr=LABEL, row=_ENTRY, *, total=1, **scope):
    page = query(expr, [row])
    result = page["result"]
    data = json.loads(result["data"])
    data["total_items_processed"] = total
    data["scope"].update(scope)
    result["data"] = json.dumps(data)
    return page


@pytest.mark.parametrize(
    "predicate,allowed",
    [
        ('.metadata.name=="private-b"', False),
        ('.metadata.name=="private-a"', True),
        ('.metadata.name=="private-b" or .metadata.name=="private-a"', True),
        ('.metadata.name|test("^private-b$|^neighbor")', False),
        ('.metadata.name|test("^private-b$|^private-a$")', True),
    ],
)
def test_named_revision_rows_must_satisfy_the_selection(predicate, allowed):
    pages = _trace(_origin(), _page([_ROW], _pick(predicate), total=2))
    if allowed:
        [page] = pages
        assert page["projection"]["selected"] and page["comparison"]["with_revision"] == 1
    else:
        assert pages == []


@pytest.mark.parametrize(
    "field,allowed",
    [
        ("metadata.name=private-a", True),
        ("metadata.name==private-b", False),
        ("metadata.name!=private-a", False),
        ("metadata.namespace=elsewhere", False),
        ("metadata.namespace==boutique,metadata.name=private-a", True),
    ],
)
def test_server_field_selector_must_also_admit_the_reported_object(field, allowed):
    page = _selector(_page([_ROW]), "field_selector", field, field)
    assert bool(_trace(_origin(field=field), page)) is allowed


def test_one_contradictory_name_invalidates_the_whole_page():
    expr = _pick('.metadata.name=="private-a"')
    assert not _trace(_origin(), _page([_ROW, dict(_ROW, n="private-b")], expr))


@pytest.mark.parametrize("name,allowed", [("private-slice", True), ("other", False)])
def test_check_named_slices_even_without_a_creation_time(name, allowed):
    expr = LABEL.replace(".items[]", '.items[] | select(.metadata.name=="private-slice")')
    pages = _trace(_first(), _slice(expr, dict(_ENTRY, name=name), total=2))
    assert bool(pages) is allowed


@pytest.mark.parametrize(
    "omitted",
    [("field_selector",), ("label_selector",), ("field_selector", "label_selector")],
)
def test_omitted_slice_selectors_are_confirmed_by_null_scope(omitted):
    page = _slice()
    for key in omitted:
        assert page["result"]["params"].pop(key) is None
    [item] = _trace(_first(), page)
    assert (item["prior_issued"], item["issued"], item["visible_from"]) == (1, 2, 3)
    assert item["projection"]["nonblank"] == 1


@pytest.mark.parametrize(
    "key,value",
    [("field_selector", "metadata.name=private-slice"), ("label_selector", "app=x")],
)
def test_an_omitted_selector_cannot_be_inferred_from_a_nonempty_scope(key, value):
    page = _slice(**{key: value})
    del page["result"]["params"][key]
    assert not _trace(_first(), page)


@pytest.mark.parametrize("other", ["text", {"nested": True}, 1, None])
def test_entire_metadata_maps_must_have_only_string_values(other):
    rs = _page([dict(_ROW, r={_KEY: "1", "other": other})], _MAP)
    labels = LABEL.replace('["' + SERVICE + '"]', "")
    es = _slice(labels, dict(_ENTRY, value={SERVICE: "private-web", "other": other}))
    results = [bool(_trace(_origin(), rs)), bool(_trace(_first(), es))]
    assert results == [isinstance(other, str)] * 2


@pytest.mark.parametrize("total", [1, 2])
def test_unfiltered_one_row_per_object_requires_matching_counts(total):
    rs = _trace(_origin(), _page([_ROW], total=total))
    es = _trace(_first(), _slice(total=total))
    assert [bool(rs), bool(es)] == [total == 1] * 2


@pytest.mark.parametrize("value", ["0", "01", str(2**63), "unknown"])
def test_nonblank_annotation_is_visible_without_asserting_a_valid_revision(value):
    [page] = _trace(_origin(), _page([dict(_ROW, r=value)]))
    assert page["projection"]["nonblank"] == 1
    text = meta.describe(page)
    assert "读到发布版本" not in text and "行有版本号" not in text
