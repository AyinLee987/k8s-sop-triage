"""Local-only compact diagnostics, archived agreement and strict original wire keys."""

import json
from copy import deepcopy

import pytest
import service_selector_replay as trial
from test_endpoint_dispatch import CORRECT, FIRST
from test_endpoint_query import BAD_IP, REQUIRED, query
from test_jq_fallback import _error
from test_query_comparison import ITERATE
from test_selector_dispatch_audit import _OMIT, _call
from test_tool_localization_query import _raw

from scripts import dispatch_comparison, review_queue
from triage import (
    coach_feedback,
    decision_pair,
    endpoint_query,
    endpoint_repair,
    tool_coach,
    tool_localization,
    tool_retry_context,
    trajectory,
)


def test_pairs_use_the_same_actual_error_and_both_legacy_serializers_stay_frozen():
    report = trial.collect()["totals"]
    for kind, n in (("service", 12), ("slice", 36)):
        for layout in ("compact", "explicit"):
            row = report[kind + "_" + layout]
            assert row["risk"] == row["advice"] == row["paired"] == n
            assert row.get("label", 0) == (n if kind == "slice" else 0)
            assert row["tool-errors-v1"] == row["tool-errors-v2"] == (n if layout == "explicit" else 0)


@pytest.mark.parametrize("omitted", _OMIT)
@pytest.mark.parametrize("code", ["jq_index", "jq_iterate", "jq_syntax"])
def test_local_cards_archived_localization_and_exact_client_binding_agree(omitted, code):
    if code == "jq_syntax":
        item = query(trial._EXPR, err=_error(trial._EXPR), kind="services", version="v1")
    elif code == "jq_iterate":
        item = query(REQUIRED, err=ITERATE)
    else:
        item = query(FIRST, err=BAD_IP)
    for key in omitted:
        del item["result"]["params"][key]
    raw = _raw([item])
    before = deepcopy(raw)
    trace = trajectory.review(raw)
    h = raw["messages"][:-1]
    (note,) = tool_coach.advise(h)
    assert note.summary["code"] == code and tool_localization.locate(raw)["hits"][0]["code"] == code
    if code != "jq_syntax":
        assert endpoint_query.assess(raw, trace)[0]["category"] == code
        (proposal,) = endpoint_repair.proposals(raw, trace)
        assert proposal.params.keys() == item["result"]["params"].keys()
        assert proposal.params == note.params
    frozen = review_queue.freeze(raw)
    assert frozen["group"] == "tools" and frozen["tools"] == "verified"
    assert frozen["hints"][0].get("local_only", False) == bool(omitted)
    assert ("仅本地复查" in review_queue._display_advice(frozen["hints"][0])) == bool(omitted)
    if code != "jq_iterate":
        (row,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
        assert row["after"] == code and row["static_outcome"] == "exact"
    req = h[-2]["tool_calls"][0]
    reply = h[-1]
    for mode in coach_feedback.MODES:
        assert bool(coach_feedback.hint(req, reply, mode=mode)) == bool(not omitted)
        if omitted:
            assert coach_feedback._restore(req, reply, mode) == (reply, False)
    assert raw == before


@pytest.mark.parametrize("probe", range(4))
@pytest.mark.parametrize(
    "damage",
    [
        "echo",
        "wrong",
        "missing",
        "version",
        "resource",
        "namespace",
        "empty",
        "status",
        "images",
        "alias",
        "header",
        "identity",
        "data",
    ],
)
def test_missing_scope_or_disputed_identity_does_not_restore_a_diagnostic(probe, damage):
    h = trial._batch("cartservice", probe, True, False)
    reply = h[-1]
    req = h[0]["tool_calls"][-1]
    key = "label_selector" if probe == 3 else "field_selector"
    prefix, sep, body = reply["content"].partition('{"scope":')
    data = json.loads(sep + body)
    if damage == "echo":
        args = req["function"]["arguments"]
        prefix = prefix.replace(args, json.dumps(json.loads(args) | {key: None}))
    elif damage == "missing":
        del data["scope"][key]
    elif damage in ("empty", "wrong"):
        data["scope"][key] = "" if damage == "empty" else "app=test"
    elif damage in ("version", "namespace", "resource"):
        data["scope"]["api_version" if damage == "version" else damage] = "other"
    elif damage == "alias":
        reply["params"] = {}
    elif damage == "identity":
        reply["tool_name"] = "other"
    elif damage == "header":
        prefix = prefix.replace(reply["tool_call_id"], "other")
    elif damage == "images":
        reply["images"] = ["image"]
    else:
        reply[damage] = "other"
    reply["content"] = prefix + json.dumps(data)
    assert not tool_coach.advise(h)
    assert not (decision_pair.inspect(h) or {}).get("matches")


def test_local_diagnostic_cannot_certify_changed_saved_keys():
    raw = _raw([_call(FIRST, error=BAD_IP)])
    assert tool_coach.advise(raw["messages"][:-1])
    raw["tool_calls"][0]["result"]["params"]["label_selector"] = None
    assert not tool_localization.locate(raw)["hits"]
    assert review_queue.freeze(raw)["group"] != "tools"


def test_earlier_exact_compact_read_can_be_seen_without_inventing_a_reply():
    q = _call(CORRECT)
    raw = _raw([q])
    req = raw["messages"][-3]["tool_calls"][0]
    reply = raw["messages"][-2]
    args = json.loads(req["function"]["arguments"])
    assert tool_retry_context._response(req, None, req["function"]["name"], args) == "pending"
    assert tool_retry_context._response(req, reply, req["function"]["name"], args) == "empty"
