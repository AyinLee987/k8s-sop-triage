"""An identical filter contradiction is independent of its target and prior log data."""

import json
from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _inspect, _model
from test_drift_filter_defaults import _CONFLICT
from test_drift_scope_changes import _selected
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts.drift_filter_repeat_replay import _expected
from triage import decision_drift, drift_prompt
from triage.decision_drift_observer import DriftObserver


def _request(**changes):
    return result(params={**_CONFLICT, **changes}, status="no_data")


def _read(actor, rows, selected, compacted=False):
    return actor.repeated_filter_conflicts(rows, selected, compacted=compacted)


def _walk(history):
    actor = DriftObserver(history[:2], **_ARGS)
    seen = []
    for index, m in enumerate(history):
        if m.get("tool_calls"):
            selected = _selected(actor, history, index)
            rows = history[:index]
            saved = deepcopy((rows, selected.model_dump(), actor.current, actor.first_verified))
            item = _read(actor, rows, selected)
            assert saved == (rows, selected.model_dump(), actor.current, actor.first_verified)
            assert item is not None
            seen.append(item)
    assert seen == _expected(history)[0]
    return seen


def test_first_and_latest_batches_include_all_ties_and_no_same_batch_links():
    a, b = _request(), _request(pod_name="frontend-other")
    h = _raw([a, b], [b], [a, b], [b, a])["messages"]
    seen = _walk(h)
    assert seen[0] == {"turn": 1, "links": []}
    assert seen[1]["links"] == [
        {
            "issued": 3,
            "position": 1,
            "earlier_count": 2,
            "earlier": [
                {"turn": 1, "issued": 1, "changed": ["pod_name"]},
                {"turn": 1, "issued": 2, "changed": []},
            ],
        }
    ]
    left, right = seen[-1]["links"]
    assert (left["issued"], left["position"], right["issued"], right["position"]) == (6, 1, 7, 2)
    assert left["earlier_count"] == right["earlier_count"] == 5
    assert [r["issued"] for r in left["earlier"]] == [1, 2, 4, 5]
    h[3:5] = reversed(h[3:5])
    assert _walk(h) == seen
    for text in ("frontend", "TIMEOUT", "retry", "boutique", "private", "tool_call_id"):
        assert text not in json.dumps(seen)


@pytest.mark.parametrize("limit,changes", [(5, ["pod_name"]), (50, ["pod_name", "limit"])])
def test_different_pod_preserves_the_independent_limit_comparison(limit, changes):
    h = _raw([_request(limit=5)], [_request(pod_name="frontend-next", limit=limit)])["messages"]
    assert _walk(h)[1]["links"][0]["earlier"] == [{"turn": 1, "issued": 1, "changed": changes}]


def test_only_position_and_changed_argument_names_are_exposed_not_their_values():
    b = _request(namespace="payments", pod_name="billing-a", limit=1, start_time="-60", end_time=None)
    h = _raw([_request()], [_request(filter="ok"), b])["messages"]
    links = _walk(h)[1]["links"]
    assert links == [
        {
            "issued": 3,
            "position": 2,
            "earlier_count": 1,
            "earlier": [
                {
                    "turn": 1,
                    "issued": 1,
                    "changed": ["namespace", "pod_name", "start_time", "end_time", "limit"],
                }
            ],
        }
    ]
    assert "payments" not in str(links)
    report = decision_drift.locate(h, compacted=False)
    assert not decision_drift.verified_actions(report)[-1]["prior"]


@pytest.mark.parametrize(
    "change",
    [
        {"filter": "retry|TIMEOUT"},
        {"exclude_filter": "TIME|RETRY"},
        {"filter": "connection refused"},
        {"exclude_filter": None},
        {"filter": "(timeout|retry)"},
        {"limit": True},
        {"unknown": 4},
    ],
)
def test_neither_one_changed_string_nor_an_unverified_request_can_link(change):
    a, b = _request(), _request(**change)
    for i, j in ((a, b), (b, a)):
        assert _walk(_raw([i], [j])["messages"])[1]["links"] == []


def test_earlier_draft_alone_is_the_evidence_and_order_is_sealed():
    h = _raw([_request()], [_request(pod_name="frontend-other")], [_request()])["messages"]
    other = deepcopy(h)
    other[3]["content"] = "different synthetic receipt"
    assert _walk(h) == _walk(other)
    actor = DriftObserver(h[:2], **_ARGS)
    _selected(actor, h, 2)
    assert _read(actor, h[:4], _model(h[4])) is None
    chosen = _selected(actor, h, 4)
    assert _read(actor, h[:4], chosen)["links"]
    assert _read(actor, h[:4], chosen, True) is None
    assert _read(actor, h[:3], chosen) is None
    assert _read(actor, other[:4], chosen) is None
    assert _read(actor, h[:5], chosen) is None
    changed = deepcopy(chosen)
    changed.tool_calls[0].function.arguments += " "
    assert _read(actor, h[:4], changed) is None
    _inspect(actor, _model(h[6]))
    assert _read(actor, h[:4], chosen) is None


def test_temporary_review_note_cannot_authorize_a_history_link():
    h = _raw([_request()], [_request()])["messages"]
    h[3]["content"] += drift_prompt._VERIFIED
    actor = DriftObserver(h[:2], **_ARGS)
    _selected(actor, h, 2)
    chosen = _selected(actor, h, 4)
    assert _read(actor, h[:4], chosen) is None
