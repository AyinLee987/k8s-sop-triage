"""Static field selector checks, including misleadingly similar label and filter text."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_table_columns import _PORT, _table
from test_table_literals import table
from test_tool_localization_query import _raw

from triage import decision_columns, query_preflight
from triage import decision_selectors as d


def _error(field="null", label="", resource="/v1, Resource=pods"):
    return (
        f'Error from server (BadRequest): Unable to find "{resource}" that match '
        f'label selector "{label}", field selector "{field}": invalid selector: '
        f"'{field}'; can't understand '{field}'"
    )


def _record(*calls):
    h = _raw(list(calls))["messages"]
    before = deepcopy(h)
    drafts = list(enumerate(h[2]["tool_calls"], 1))
    result = list(d.checks(h[:2], 1, drafts)) + list(d.checks(h[:-1], 2, []))
    assert h == before
    text = json.dumps(result)
    assert all(
        k not in text
        for k in [
            "Resource=",
            "metadata.name",
            "private",
            "boutique",
            "pods",
            "labels",
            "Params used",
            "field selector",
        ]
    )
    return result


@pytest.mark.parametrize("field,label,pattern", list(product((None, "", "null"), repeat=3)))
def test_three_independent_arguments_as_in_the_pinned_template(field, label, pattern):
    rows = _record(table(field=field, label=label, pattern=pattern, error=_error(label=label or "")))
    if field == "null":
        assert rows == [
            {
                "turn": 1,
                "issued": 1,
                "stage": "draft",
                "prior": [],
                "kind": "invalid_field_selector",
                "selector": "literal_null",
            },
            {"turn": 1, "issued": 1, "stage": "reply", "field": "field_selector", "visible_from": 2},
        ]
    else:
        assert not rows


@pytest.mark.parametrize(
    "field",
    [
        "None",
        "NULL",
        "null=",
        "metadata.name=null",
        "status.phase==null",
        "metadata.name!=null",
        "null ",
        " null",
        "metadata.name,other",
        "a=b",
        "metadata.naMe",
        "t",
        "a\\=b",
        "a in (null)",
    ],
)
def test_neither_the_other_arguments_nor_general_bare_words_define_a_finding(field):
    assert not _record(table(field=field, label="null", pattern="null", error=_error()))


def test_standalone_field_control_is_distinct_from_null():
    call = table(field="metadata.name", error=_error("metadata.name"))
    req = _raw([call])["messages"][2]["tool_calls"][0]
    assert query_preflight.risk(req, 1, 1) is None
    draft, reply = _record(call)
    assert draft["selector"] == "missing_operator" and reply["visible_from"] == 2
    req["function"]["arguments"] = json.dumps(
        {"kind": "pods", "field_selector": "metadata.name", "columns": "N:.metadata.name"}
    )
    assert list(d.checks([], 1, [(1, req)])) == [draft]


@pytest.mark.parametrize(
    "error",
    [
        _error(label="null"),
        _error("metadata.name"),
        _error(resource="apps/v1, Resource=deployments"),
        "Error from server (BadRequest): invalid selector",
        "ignored " + _error(),
        _error() + " extra",
        _error() + "\n" + _error(),
    ],
)
def test_mismatched_or_generic_diagnostic_leaves_draft_alone(error):
    (draft,) = _record(table(field="null", error=error))
    assert draft["stage"] == "draft"


def test_two_issues_in_one_request_never_authorize_a_column_edit():
    call = _table("pods", _PORT, field="null", error=_error())
    h = _raw([call, table(field="null", error=_error())])["messages"]
    drafts = list(enumerate(h[2]["tool_calls"], 1))
    cols = list(decision_columns.checks([], 1, drafts))
    fields = list(d.checks([], 1, drafts))
    h[3:5] = reversed(h[3:5])
    assert not list(decision_columns.checks(h[:-1], 2, []))
    replies = list(d.checks(h[:-1], 2, []))
    assert [r["issued"] for r in replies] == [1, 2]
    columns = [{k: v for k, v in c.items() if k != "stage"} for c in cols]
    before = deepcopy(columns)
    combined = d.combine(columns, fields + replies)
    assert columns == before and len(combined) == 2
    assert combined[0] == {**columns[0], "selector": "literal_null"}
    assert combined[1]["kind"] == "invalid_field_selector"
