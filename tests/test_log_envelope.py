"""Avoid guessing which set of arguments an adapter will execute."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED
from test_table_dispatch import _prefix
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from scripts import dispatch_comparison
from triage import dispatch_draft, dispatch_review, log_envelope

_FULL = {**FIXED, "limit": 1}
_COPY = {**_FULL, "arguments": json.dumps(_FULL)}
_OTHER = {**_FULL, "pod_name": "private-other"}


def test_decoder_fallback_has_a_platform_independent_depth_budget():
    assert log_envelope.invalid_json("[" * 32)
    assert not log_envelope.invalid_json("[" * 33)
    assert not log_envelope.invalid_json('{"a":[' * 17)
    assert log_envelope.invalid_json(json.dumps('"\\"' + "[" * 200) + ",")
    assert not log_envelope.invalid_json(json.dumps({"filter": "[" * 200}))


def _notices(prefix):
    before = deepcopy(prefix)
    review = dispatch_review.plan(prefix, static_checks=True)
    assert review.state == "ready"
    assert dispatch_draft.prepare(prefix, static_checks=True) == dispatch_draft.Draft(
        "unchanged"
    )
    assert before == prefix
    public = repr(review) + json.dumps(review.summary(), ensure_ascii=False)
    assert SECRET not in public and _OTHER["pod_name"] not in public
    assert _FULL["pod_name"] not in public
    assert all(
        n.params is None and n.summary["action"] == "verify" for n in review.items
    )
    return [n.summary for n in review.items]


@pytest.mark.parametrize("inner", [_OTHER, json.dumps(_OTHER), {**_FULL, "limit": 2}])
def test_disagreeing_copies_never_select_an_inner_or_outer_target(inner):
    raw = _prefix([result(params={**_FULL, "arguments": inner})])
    (item,) = _notices(raw)
    assert item["reason"] == "nested_conflict" and not item["prior"]
    assert not dispatch_review.plan(raw).items


@pytest.mark.parametrize(
    "params",
    [
        {"arguments": _FULL},
        {"arguments": json.dumps(_FULL)},
        {**_FULL, "arguments": "{broken"},
        {**_FULL, "arguments": '{"a":1,"a":1}'},
        {**_FULL, "arguments": {**_FULL, "limit": True}},
        {**_FULL, "arguments": {**_FULL, "limit": 1.0}},
        {**_FULL, "arguments": None},
        {**_COPY, "extra": 1},
    ],
)
def test_unparseable_or_incomplete_copies_are_not_coerced(params):
    (item,) = _notices(_prefix([result(params=params)]))
    assert item["reason"] == "nested_ambiguous"


@pytest.mark.parametrize("inner", [_FULL, json.dumps(_FULL, sort_keys=True)])
def test_equal_copy_alone_is_not_a_failure_but_a_repeated_request_needs_review(inner):
    item = result(params={**_FULL, "arguments": inner})
    assert not _notices(_prefix([item]))
    assert not _notices(_prefix([result(params=_OTHER)], [item]))
    assert not _notices(_prefix([result(params=_FULL, name="other")], [item]))
    for previous in (result(params=_FULL), item):
        (row,) = _notices(_prefix([previous], [item]))
        assert (
            row["reason"] == "nested_repeat"
            and row["prior"] == [1]
            and row["issued"] == 2
        )
    for batch in ([item, result(params=_FULL)], [result(params=_FULL), item]):
        (row,) = _notices(_prefix(batch))
        assert row["reason"] == "nested_repeat" and row["prior"] == []
    assert len(_notices(_prefix([item, item]))) == 2


def _history():
    raw = _raw([result(params=_FULL)], [result(params=_FULL)])
    call = raw["tool_calls"][-1]
    req = raw["messages"][-3]["tool_calls"][0]
    req["function"]["arguments"] = json.dumps(_COPY)
    reply = raw["messages"][-2]
    return raw, call, req, reply


def test_independent_copy_evidence_requires_full_outer_data_and_visible_receipt():
    raw, call, req, reply = _history()
    pristine = deepcopy(raw)
    assert log_envelope.bound_copy(call, req, reply)
    (row,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
    assert row["before"] == "log_envelope" and row["status"] == "success"
    assert row["issued"] == 2 and not row["preview"]
    assert raw == pristine


@pytest.mark.parametrize(
    "where",
    ["inner", "outer", "params", "echo", "body", "tool", "status", "error", "channel"],
)
def test_normalized_receipt_cannot_rescue_an_unverified_copy(where):
    _, call, req, reply = _history()
    if where == "inner":
        req["function"]["arguments"] = json.dumps(
            {**_COPY, "arguments": json.dumps(_OTHER)}
        )
    elif where == "outer":
        req["function"]["arguments"] = json.dumps({**_COPY, "limit": True})
    elif where == "params":
        call["result"]["params"]["limit"] = True
    elif where == "echo":
        reply["content"] = reply["content"].replace('"limit": 1', '"limit": 2', 1)
    elif where == "body":
        reply["content"] += "\n"
    elif where == "tool":
        req["function"]["name"] = "other"
    elif where == "status":
        call["result"]["status"] = "error"
    elif where == "error":
        reply["error"] = SECRET
    else:
        call["data"] = SECRET
    assert not log_envelope.bound_copy(call, req, reply)
