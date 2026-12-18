"""A prior deletion message can justify a name check, never a different log target."""

import json
from copy import deepcopy

import pytest
from test_log_filter_guard import CONFLICT
from test_table_dispatch import _prefix
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import dispatch_comparison
from triage import dispatch_draft, dispatch_review, log_target

_OWNER = "frontend-c749b98c84"
_POD = _OWNER + "-x9k6v"
_ARGS = {**CONFLICT, "pod_name": _POD, "exclude_filter": None}
_TIME = "2026-03-10T11:54:22Z"
_EVENT = {
    "t": _TIME,
    "obj": "ReplicaSet/" + _OWNER,
    "type": "Normal",
    "reason": "SuccessfulDelete",
    "msg": "Deleted pod: " + _POD,
}
_LINE = f"{_TIME} Normal SuccessfulDelete ReplicaSet/{_OWNER} x1: Deleted pod: {_POD}"
_FILTERED = (
    '.items[] | select(.lastTimestamp > "2026-03-10T11:00:00Z" or .eventTime > "2026-03-10T11:00:00Z") | '
    "{t: (.lastTimestamp // .eventTime), type: .type, reason: .reason, obj: .involvedObject.name, msg: .message, count: .count}"
)
_ERROR = f'error: error from server (NotFound): pods "{_POD}" not found in namespace "boutique"'


def _events(row=_EVENT, expr=log_target._OBJECT, *, scope=None, params=None, **body):
    query = {
        "namespace": "boutique",
        "kind": "events",
        "label_selector": None,
        "field_selector": None,
    }
    data = {
        "scope": {
            "resource": "events",
            "namespace": "boutique",
            "api_version": "v1",
            "label_selector": None,
            "field_selector": None,
            **(scope or {}),
        },
        "results": [row],
        "total_items_processed": 1,
        "matches_found": 1,
        "stderr": None,
        "notes": [],
        **body,
    }
    return result(
        name="kubernetes_jq_query",
        params={**query, "jq_expr": expr, **(params or {})},
        body=json.dumps(data),
    )


def _review(prefix):
    before = deepcopy(prefix)
    review = dispatch_review.plan(prefix, static_checks=True)
    assert before == prefix and review.state == "ready"
    assert _POD not in repr(review) and _OWNER not in json.dumps(review.summary())
    return [n for n in review.items if n.summary["category"] == "log_target"]


@pytest.mark.parametrize(
    "event",
    [
        _events(),
        _events(_LINE, log_target._TEXT),
        _events({**_EVENT, "obj": _OWNER, "count": 1}, _FILTERED),
    ],
)
def test_preflight_uses_the_issued_number_not_the_arrival_order(event):
    prefix = _prefix(
        [result(name="other"), event], [result(params=_ARGS), result(params=CONFLICT)]
    )
    assert prefix[3]["name"] == "kubernetes_jq_query"
    assert all(
        n.summary["category"] != "log_target"
        for n in dispatch_review.plan(prefix).items
    )
    (note,) = _review(prefix)
    assert (
        note.summary["prior"] == [2]
        and note.summary["issued"] == 3
        and note.summary["position"] == 1
    )
    assert note.summary["reason"] == "pod_delete_event" and note.params is None
    assert note.summary["action"] == "verify" and "UID" in note.summary["advice"]
    assert dispatch_draft.prepare(prefix, static_checks=True).state == "unchanged"


@pytest.mark.parametrize(
    "event",
    [
        _events({**_EVENT, "type": "Warning"}),
        _events({**_EVENT, "reason": "Killing"}),
        _events({**_EVENT, "obj": "ReplicaSet/" + _OWNER + "a"}),
        _events({**_EVENT, "obj": _OWNER}),
        _events({**_EVENT, "msg": _EVENT["msg"] + "1"}),
        _events({**_EVENT, "t": "2026-02-30T01:00:00Z"}),
        _events(_LINE + "\n", log_target._TEXT),
        _events(_LINE, log_target._OBJECT),
        _events({**_EVENT, "obj": _OWNER, "count": True}, _FILTERED),
        _events(
            {**_EVENT, "obj": _OWNER, "count": 1},
            _FILTERED.replace("11:00", "11:01", 1),
        ),
        _events(expr=log_target._OBJECT + ' | .reason = "SuccessfulDelete"'),
        _events(scope={"api_version": "apps/v1"}),
        _events(scope={"namespace": "private"}),
        _events(scope={"resource": "deployments"}),
        _events(params={"namespace": "private"}, scope={"namespace": "private"}),
        _events(params={"label_selector": "x"}, scope={"label_selector": "x"}),
        _events(notes=["truncated"]),
        _events(stderr="unknown"),
        _events(total_items_processed=2),
        _events(matches_found=True),
    ],
)
def test_no_substrings_forged_projections_inconsistent_counts_or_other_scopes(event):
    assert not _review(_prefix([event], [result(params=_ARGS)]))


def test_same_batch_future_and_partial_replies_never_supply_the_basis():
    assert not _review(_prefix([_events(), result(params=_ARGS)]))
    prefix = _prefix([_events()], [result(params=_ARGS)])
    prefix[3]["content"] = prefix[3]["content"].replace(
        '"kind": "events"', '"kind": "pods"', 1
    )
    assert not _review(prefix)
    assert not _review(
        _prefix([_events()], [result(params={**_ARGS, "namespace": "other"})])
    )


@pytest.mark.parametrize(
    "change,extra",
    [
        ({"exclude_filter": CONFLICT["exclude_filter"]}, "每一行"),
        ({"start_time": "-60", "end_time": "null"}, "end_time"),
    ],
)
def test_deletion_does_not_hide_filter_or_time_problems(change, extra):
    prefix = _prefix([_events()], [result(params={**_ARGS, **change})])
    (note,) = _review(prefix)
    assert extra in note.summary["advice"]
    assert dispatch_draft.preview_open_log_end(prefix, position=1).state == "unchanged"


def _failure():
    raw = _raw(
        [_events()], [result(params=_ARGS, status="error", body=_ERROR + ":\n\n")]
    )
    raw["tool_calls"][-1]["result"].update(error=_ERROR, data=None, return_code=1)
    return raw


def test_bind_specific_not_found_without_claiming_no_logs_or_counting_a_different_pod():
    raw = _failure()
    call, request, reply = (
        raw["tool_calls"][-1],
        raw["messages"][-3]["tool_calls"][0],
        raw["messages"][-2],
    )
    assert log_target.not_found(call, request, reply)
    (row,) = dispatch_comparison.audit(raw, static_checks=True)["rows"]
    assert (
        row["before"] == "log_target"
        and row["status"] == "error"
        and not row["preview"]
    )


@pytest.mark.parametrize(
    "issue",
    [
        "false",
        "code",
        "status",
        "no_echo",
        "data",
        "other",
        "namespace",
        "suffix",
        "id",
    ],
)
def test_mismatched_receipts_cannot_certify_a_missing_log_target(issue):
    raw = _failure()
    call, request, reply = (
        raw["tool_calls"][-1],
        raw["messages"][-3]["tool_calls"][0],
        raw["messages"][-2],
    )
    saved = call["result"]
    if issue == "false":
        saved["return_code"] = True
    elif issue == "code":
        saved["return_code"] = 0
    elif issue == "status":
        reply["status"] = "success"
    elif issue == "no_echo":
        reply["content"] = _ERROR + ":\n\n"
    elif issue == "data":
        saved["data"] = "private"
    elif issue in {"other", "namespace"}:
        value = _POD if issue == "other" else "boutique"
        saved["error"] = _ERROR.replace(value, "another")
        reply["content"] = reply["content"].replace(_ERROR, saved["error"])
    elif issue == "suffix":
        reply["content"] += "\n"
    else:
        call["tool_call_id"] = "different"
    assert not log_target.not_found(call, request, reply)
