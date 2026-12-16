"""Fully synthetic table requests, visible echoes and archived replies. No queries are run."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import SELECTOR, entry
from test_query_visibility import ERRORS, PRIVATE
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from triage import table_literals

_FIELD = "field_selector"
_LABEL = "label_selector"
_PATTERN = "filter_pattern"
_ALL = [_FIELD, _LABEL, _PATTERN]


def table(
    *rows,
    field=None,
    label=None,
    pattern=None,
    error=None,
    expr=".metadata.name",
    kind="pods",
    namespace="boutique",
    **payload,
):
    """An empty selector may be normalized to null in the returned scope."""
    scope = {"field_selector": field or None, "label_selector": label or None, "namespace": namespace}
    params = {
        **scope,
        "field_selector": field,
        "label_selector": label,
        "filter_pattern": pattern,
        "kind": kind,
    }
    call = entry("table", expr=expr, error=error, rows=len(rows), scope=scope, change=params)
    result = call["result"]
    body = json.loads(result["data"])
    body.update(rows=list(rows), header=None if error else "N")
    result["data"] = json.dumps(body | payload)
    return call


def _inspect(raw):
    before = deepcopy(raw)
    view = table_literals.inspect(raw)
    assert raw == before
    if view is None:
        return None
    assert view["version"] == 1 and view["rows"]
    frozen = deepcopy(view)
    note = table_literals.markdown(view)
    assert isinstance(note, str) and note.strip()
    assert view == frozen
    text = json.dumps(view, ensure_ascii=False, allow_nan=False) + note
    for token in (
        PRIVATE,
        SECRET,
        "private-row",
        "private-filter",
        ".metadata.name",
        ".spec.nodeName",
        "tool_call_id",
        "tool_call_metadata=",
        "invalid selector",
        "Error from server",
    ):
        assert token not in text
    return view


def _selector(**options):
    return table(field="null", error=SELECTOR, **options)


def _empty(**options):
    return table(pattern="null", **options)


def _one(raw):
    [row] = _inspect(raw)["rows"]
    return row


def _comparison(call, turn, visible, cleared, *, count=1, same=True, matches=None):
    return {
        "call": call,
        "turn": turn,
        "visible_from": visible,
        "count": count,
        "cleared": cleared,
        "same_columns": same,
        "matching_rows": matches,
    }


def test_selector_and_empty_probe_share_a_control_without_sharing_their_literal_fields():
    raw = _raw(
        [_selector(label="null", pattern="null"), _empty(label="null")],
        [table("private-row-null-null", "NULL", "annulled", PRIVATE, field="", label="", pattern="")],
    )
    actual = {row["call"]: row for row in _inspect(raw)["rows"]}
    assert actual.keys() == {1, 2}
    for number, category, fields in ((1, "selector", _ALL), (2, "empty", [_LABEL, _PATTERN])):
        assert actual[number] == {
            "call": number,
            "turn": 1,
            "visible_from": 2,
            "category": category,
            "literal": fields,
            "comparisons": [_comparison(3, 2, 3, fields, count=4, matches=2)],
        }


@pytest.mark.parametrize("replacement", [None, ""])
def test_retain_other_selectors_and_distinguish_zero_visible_matches_from_no_comparison(replacement):
    fixed = "app=private-filter"
    later = table("private-row", "NULL", "Null", pattern=replacement, label=fixed, field="")
    raw = _raw([_empty(label=fixed)], [later])
    row = _one(raw)
    assert row["literal"] == [_PATTERN]
    [comparison] = row["comparisons"]
    assert comparison == _comparison(2, 2, 3, [_PATTERN], count=3, matches=0)
    assert type(comparison["matching_rows"]) is int and comparison["same_columns"] is True


def test_clearing_one_field_does_not_require_clearing_unrelated_literals():
    raw = _raw(
        [_selector(label="null", pattern="null")],
        [table("null-value", label="null", pattern="null"), table("private-row", label="null")],
        [table("x-null", "null", pattern="null")],
    )
    row = _one(raw)
    assert row["literal"] == _ALL
    assert sorted(row["comparisons"], key=lambda r: r["call"]) == [
        _comparison(2, 2, 3, [_FIELD]),
        _comparison(3, 2, 3, [_FIELD, _PATTERN], matches=0),
        _comparison(4, 3, 4, [_FIELD, _LABEL], count=2),
    ]


@pytest.mark.parametrize("before,after", [("", None), (None, ""), ("", ""), (None, None)])
def test_empty_and_omitted_selectors_can_interchange_without_being_counted_as_literal_changes(before, after):
    raw = _raw([_empty(field=before, label=after)], [table("null", field=after, label=before)])
    assert _one(raw)["comparisons"] == [_comparison(2, 2, 3, [_PATTERN], matches=1)]


@pytest.mark.parametrize("row", ["private-row", "NULL", "Null", "nul"])
def test_a_retained_literal_filter_must_explain_every_returned_row(row):
    raw = _raw([_selector(pattern="null")], [table("null", row, pattern="null")])
    assert _one(raw)["comparisons"] == []


def test_only_identical_columns_and_single_line_rows_allow_a_visible_substring_count():
    raw = _raw(
        [_empty()],
        [table("private-row-null", expr=".spec.nodeName"), table("null", expr=".metadata.name ")],
        [table("null\nprivate-row"), table("private-row\rnull")],
        [table("private-row-null-null", PRIVATE, "Null")],
    )
    comparisons = sorted(_one(raw)["comparisons"], key=lambda row: row["call"])
    assert comparisons == [
        _comparison(2, 2, 3, [_PATTERN], same=False),
        _comparison(3, 2, 3, [_PATTERN], same=False),
        _comparison(4, 3, 4, [_PATTERN]),
        _comparison(5, 3, 4, [_PATTERN]),
        _comparison(6, 4, 5, [_PATTERN], count=3, matches=1),
    ]


def test_selector_only_has_no_filter_counter_even_when_the_new_row_contains_the_literal():
    raw = _raw([_selector()], [table("private-row-null")])
    assert _one(raw)["comparisons"] == [_comparison(2, 2, 3, [_FIELD])]


@pytest.mark.parametrize("token", [None, "", "Null", "NULL", " null", "null ", "null\n", "x-null", '"null"'])
def test_no_fuzzy_match_or_assumption_that_json_null_is_a_string(token):
    raw = _raw([table(field=token, error=SELECTOR), table(pattern=token)])
    assert _inspect(raw) is None


@pytest.mark.parametrize(
    "source",
    [
        table(label="null", error=SELECTOR),
        table(pattern="null", error=SELECTOR),
        _selector(header="N"),
        _selector(namespace="another"),
        _selector(notes=["private-row"]),
        _empty(field="null"),
        _empty(header=None),
        _empty(header="Unexpected"),
        _empty(count=False),
        _empty(namespace="another"),
        _empty(notes=["private-row"]),
        table(field="null"),
        table(label="null"),
        table("private-row-null", pattern="null"),
        table(field="null", pattern="null", error=ERRORS["table"]),
        table(pattern="null", error="warning: private-row"),
        entry("jq", change={"field_selector": "null"}, scope={"field_selector": "null"}),
    ],
)
def test_unsupported_source_is_never_a_literal_finding(source):
    assert _inspect(_raw([source], [table(PRIVATE)])) is None


@pytest.mark.parametrize(
    "later",
    [
        table(),
        table("private-row", kind="services"),
        table("private-row", namespace="other"),
        table("private-row", notes=["private-row"]),
        table("private-row", error="warning: private-row"),
        table("private-row", count=True),
        table("private-row", count=2),
        table("private-row", header=None),
        table("private-row", header="Unexpected"),
        table("private-row", field="null"),
        table("private-row", field="metadata.name=private-filter"),
        table("private-row", pattern="private-filter"),
        table("private-row", label="app=private-filter"),
        table("private-row", label=" "),
        table(
            "private-row", scope={"namespace": "boutique", "field_selector": None, "label_selector": "wrong"}
        ),
        entry("jq", rows=1),
    ],
)
def test_a_nonempty_table_must_clear_the_field_selector_and_avoid_other_substitutions(later):
    raw = _raw([_selector(label="null", pattern="null")], [later])
    assert _one(raw)["comparisons"] == []


@pytest.mark.parametrize(
    "later",
    [
        table("private-row-null", pattern="null"),
        table("private-row", pattern="other"),
        table("private-row", field="metadata.name=private-filter"),
        table("private-row", label="app=private-filter"),
        table("private-row", label="null"),
    ],
)
def test_a_filter_control_must_remove_the_filter_without_adding_any_other_conditions(later):
    assert _one(_raw([_empty()], [later]))["comparisons"] == []


def test_a_real_selector_cannot_be_dropped_while_clearing_the_literal_filter():
    start = _empty(field="metadata.name=private-filter", label="app=private-filter")
    raw = _raw(
        [start],
        [table(PRIVATE, label="app=private-filter"), table(PRIVATE, field="metadata.name=private-filter")],
    )
    assert _one(raw)["comparisons"] == []


@pytest.mark.parametrize("which", ["start", "later"])
@pytest.mark.parametrize(
    "damage", ["name", "echo", "header_id", "query", "saved", "scope", "image", "status", "code"]
)
def test_evidence_must_be_visible_and_agree_with_both_envelopes(which, damage):
    start, later = _selector(), table("private-row")
    source = start if which == "start" else later
    if damage == "scope":
        result = source["result"]
        body = json.loads(result["data"])
        body["scope"]["field_selector"] = "wrong"
        result["data"] = json.dumps(body)
    raw = _raw([start], [later])
    offset = 0 if which == "start" else 1
    call = raw["tool_calls"][offset]
    msg = raw["messages"][3 + 2 * offset]
    if damage == "name":
        del msg["name"]
    elif damage == "echo":
        msg["content"] = msg["content"].split("\n", 1)[1]
    elif damage == "header_id":
        msg["content"] = msg["content"].replace(msg["tool_call_id"], "wrong", 1)
    elif damage == "query":
        call["result"]["params"]["columns"] = "N:.spec.nodeName"
    elif damage == "saved":
        call["result"]["data"] += " "
    elif damage == "image":
        msg["images"] = [PRIVATE]
    elif damage == "status":
        call["result"]["status"] = "no_data"
    elif damage == "code":
        call["result"]["return_code"] = False
    if which == "start":
        assert _inspect(raw) is None
    else:
        assert _one(raw)["comparisons"] == []


def test_only_requests_issued_after_the_problem_is_visible_can_be_controls():
    raw = _raw([table(PRIVATE)], [_empty(), table(PRIVATE)], [table(PRIVATE)], [table("private-row-null")])
    messages = raw["messages"]
    error = next(m for m in messages if m.get("tool_call_id") == raw["tool_calls"][1]["tool_call_id"])
    messages.remove(error)
    messages.insert(-3, error)
    raw["tool_calls"].reverse()
    row = _one(raw)
    assert (row["call"], row["turn"], row["visible_from"]) == (4, 2, 4)
    assert row["comparisons"] == [_comparison(1, 4, 5, [_PATTERN], matches=1)]


def test_later_controls_are_sorted_by_first_visibility_even_with_reversed_archive_numbers():
    raw = _raw(
        [_empty()],
        [table("null")],
        [table("private-row"), table("private-row-null", "null")],
        [table("NULL")],
    )
    messages = raw["messages"]
    messages.insert(-1, messages.pop(5))
    raw["tool_calls"].reverse()
    row = _one(raw)
    assert row["call"] == 5
    assert row["comparisons"] == [
        _comparison(2, 3, 4, [_PATTERN], count=2, matches=2),
        _comparison(3, 3, 4, [_PATTERN], matches=0),
        _comparison(4, 2, 5, [_PATTERN], matches=1),
        _comparison(1, 4, 5, [_PATTERN], matches=0),
    ]


@pytest.mark.parametrize("damage", ["compressed", "turn_count", "premature", "missing", "conflict"])
def test_an_entire_history_must_be_alignable_before_using_even_well_formed_tables(damage):
    raw = _raw([_empty()], [table("private-row")])
    if damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "turn_count":
        raw["num_llm_calls"] += 1
    elif damage == "premature":
        raw["messages"][4], raw["messages"][5] = raw["messages"][5], raw["messages"][4]
    elif damage == "missing":
        raw["messages"].pop(5)
    else:
        raw["conversation_history"] = deepcopy(raw["messages"])
        raw["conversation_history"][5]["content"] = "private-row"
    assert _inspect(raw) is None
