"""Inspect only synthetic query prefixes, without a tool archive or a future answer."""

import json
from copy import deepcopy

import pytest
from test_query_comparison import SELECTOR, entry
from test_query_visibility import PRIVATE
from test_table_literals import table
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from triage import tool_coach, tool_evidence


def _empty(**kwargs):
    return table(pattern="null", **kwargs)


def _prefix(*turns):
    return _raw(*turns)["messages"][:-1]


def _advise(messages):
    before = deepcopy(messages)
    items = tool_coach.advise_table_filters(messages)
    assert isinstance(items, tuple)
    saved = deepcopy(items)
    for item in items:
        assert isinstance(item, tool_coach.Advice) and item.params is None
        row = item.summary
        assert (row["code"], row["action"], row["edits"]) == ("literal_filter", "verify", [])
        assert type(row["literal_label"]) is bool
        note = tool_coach.describe(item)
        assert "null" in note
        if row["literal_label"]:
            assert "标签" in note
        public = repr(item) + json.dumps(row, ensure_ascii=False, allow_nan=False) + note
        for marker in (SECRET, PRIVATE, "private-", ".metadata.name", "tool_call_id", "tool_call_metadata"):
            assert marker not in public
    assert messages == before and items == saved
    return [(r["issued"], r["turn"], r["visible_from"], r["literal_label"]) for r in (i.summary for i in items)]


@pytest.mark.parametrize("label", [None, "", "app=private-filter", "null", "app=null"])
def test_verify_only_without_broadening_any_selector(label):
    messages = _prefix([_empty(field="metadata.name=private-name", label=label, expr=".spec.private-field")])
    assert not _advise(messages[:-1])
    assert _advise(messages) == [(1, 1, 2, label == "null")]
    assert not tool_coach.advise(messages) and not tool_coach.advise_query_arguments(messages)


@pytest.mark.parametrize("pattern", [None, "", "NULL", "Null", "null ", " null", "null|other", "^null$", 0])
def test_exact_lowercase_string_only(pattern):
    assert not _advise(_prefix([table(pattern=pattern, label="null")]))


@pytest.mark.parametrize(
    "invalid",
    [
        table("private-nullable", pattern="null"),
        _empty(field="null"),
        _empty(field="null", error=SELECTOR),
        _empty(namespace="private-other"),
        _empty(notes=[PRIVATE]),
        _empty(stderr=PRIVATE),
        _empty(header=None),
        _empty(header="unexpected"),
        _empty(count=False),
        _empty(count=0.0),
        _empty(count=1),
        _empty(scope=None),
        _empty(scope={"namespace": "boutique", "label_selector": "null", "field_selector": None}),
        entry("jq"),
    ],
)
def test_malformed_or_unrelated_result_does_not_hide_a_parallel_match(invalid):
    assert _advise(_prefix([invalid, _empty()])) == [(2, 1, 2, False)]


def test_reverse_order_partial_and_delayed_replies_use_the_current_decision_boundary():
    sys, user, a, third, second, first, b, fourth = _prefix(
        [_empty(), table(), _empty(label="null")], [_empty()]
    )
    partial = [sys, user, a, third, second]
    assert _advise(partial) == [(3, 1, 2, True)]
    assert _advise((*partial, first)) == [(1, 1, 2, False), (3, 1, 2, True)]
    assert not _advise([*partial, b])
    assert _advise([*partial, b, fourth, first]) == [(1, 1, 3, False), (4, 2, 3, False)]
    assert not _advise([*partial, b, fourth, first, first])
    assert not _advise([sys, user, first, a, third])


@pytest.mark.parametrize(
    "part,key,value",
    [
        ("request", "tool_call_id", PRIVATE),
        ("request", "params", {}),
        ("function", "tool_name", PRIVATE),
        ("function", "arguments", '{"filter_pattern":"null","filter_pattern":null}'),
        ("reply", "name", PRIVATE),
        ("reply", "tool_name", PRIVATE),
        ("reply", "status", "error"),
        ("reply", "error", PRIVATE),
        ("reply", "images", [PRIVATE]),
        ("reply", "data", PRIVATE),
        ("reply", "result", {}),
        ("reply", "return_code", False),
    ],
)
def test_conflicting_message_fields_block_only_that_suggestion(part, key, value):
    messages = _prefix([_empty(), _empty(label="null")])
    request = messages[2]["tool_calls"][0]
    parts = {"request": request, "function": request["function"], "reply": messages[-1]}
    parts[part][key] = value
    assert _advise(messages) == [(2, 1, 2, True)]


@pytest.mark.parametrize("change", ["bare", "no_echo", "different_filter", "duplicate", "id", "trailing"])
def test_require_exact_echo_unique_metadata_and_complete_body(change):
    messages = _prefix([_empty()])
    reply = messages[-1]
    text = reply["content"]
    _, _, payload = text.partition(tool_evidence._META)
    _, end = json.JSONDecoder().raw_decode(payload)
    reply["content"] = {
        "bare": payload[end:],
        "no_echo": tool_evidence._META + payload,
        "different_filter": text.replace('"filter_pattern": "null"', '"filter_pattern": null', 1),
        "duplicate": text.replace('"count": 0', '"count": 0, "count": 0', 1),
        "id": text.replace(reply["tool_call_id"], PRIVATE, 1),
        "trailing": text + "{}",
    }[change]
    assert reply["content"] != text
    assert not _advise(messages)
