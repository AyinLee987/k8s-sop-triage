"""Log bounds are typed arguments. Only an earlier, matching diagnostic can be cited."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift import _requests
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_log_arguments import FIXED, broken
from test_log_end_time import _ERROR
from test_log_filter_guard import CONFLICT
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from triage import decision_drift
from triage.decision_drift_observer import DriftObserver

_START = {**FIXED, "start_time": "null"}
_END = {**FIXED, "end_time": "null"}
_BOTH = {**_END, "start_time": "null"}


def _time(params=_END):
    return result(params=params, status="error", body=_ERROR + ":\n\n")


def _report(h):
    before = deepcopy(h)
    full = decision_drift.locate(h, compacted=False)
    assert h == before and full
    seen = []
    first = []
    for i, msg in enumerate(h):
        if msg["role"] != "assistant":
            continue
        current = decision_drift.pending(h[: i + 1], compacted=False)
        for item in current.get("time_checks", ()):
            assert item.get("visible_from", item["turn"]) == current["turn"]
            seen.append(item)
        first = first or decision_drift.issues_with_time(current)
    assert full.get("time_checks", []) == seen
    assert first == full.get("first_with_time", full["first_issue"])
    assert not any(
        s in repr(seen) for s in ("boutique", "Unknown string", "pod_name", "filter", "tool_call_id")
    )
    return full


def test_format_evidence_transfers_between_targets_despite_normal_intervening_query():
    other = {**_END, "pod_name": "paymentservice-new", "start_time": "-30", "filter": "unrelated"}
    h = _raw([_time()], [result(params=FIXED)], [_time(other)])["messages"]
    a, b, c, d = _report(h)["time_checks"]
    assert a == {
        "stage": "draft",
        "turn": 1,
        "issued": 1,
        "kind": "literal_log_time",
        "fields": ["end_time"],
        "prior": [],
    }
    assert b == {
        "stage": "reply",
        "turn": 1,
        "issued": 1,
        "visible_from": 2,
        "fields": ["end_time"],
        "state": "matching_text",
    }
    assert c["prior"] == [1] and c["prior_visible_from"] == 2 and c["issued"] == 3
    assert d["visible_from"] == 4
    partial = _report(h[:-2])
    assert partial["time_checks"] == [a, b, c] and partial["first_issue"] == []
    assert "visible_from" not in partial["first_with_time"][0]
    assert decision_drift.pending(h, compacted=True) is None


def test_parallel_failures_reverse_arrival_are_tied_but_not_prior_to_each_other():
    h = _raw([_time(), _time()], [_time()])["messages"]
    for backward in (False, True):
        if backward:
            h[3:5] = reversed(h[3:5])
        report = _report(h)
        steps = report["time_checks"]
        assert [e["issued"] for e in report["first_with_time"]] == [1, 2]
        assert not any(e["prior"] for e in steps[:2])
        assert [e["issued"] for e in steps] == [1, 2, 1, 2, 3, 3]
        assert steps[4]["prior"] == [1, 2]


@pytest.mark.parametrize("first,second", [(_START, _END), (_BOTH, _START), (_END, _BOTH), (_BOTH, _BOTH)])
def test_diagnostic_does_not_identify_a_unique_field_across_ambiguous_bounds(first, second):
    h = _raw([_time(first)], [_time(second)])["messages"]
    steps = _report(h)["time_checks"]
    assert not steps[2]["prior"] and steps[1]["state"] == "matching_text"


@pytest.mark.parametrize(
    "patch",
    [
        {},
        {"end_time": None},
        {"start_time": None},
        {"end_time": "NULL"},
        {"end_time": " null "},
        {"filter": "null"},
        {"exclude_filter": "null"},
        {"pod_name": "unknown-app", "end_time": "null"},
        {"start_time": "bad", "end_time": "null"},
        {"end_time": "null", "limit": True},
        {"namespace": "other", "end_time": "null"},
        {"end_time": "null", "additional": 0},
    ],
)
def test_unsupported_inputs_and_null_search_text_are_not_time_findings(patch):
    report = _report([_requests(("one", {**FIXED, **patch}))])
    assert "time_checks" not in report and "first_with_time" not in report


@pytest.mark.parametrize(
    "fault", ["echo", "header", "success", "failure", "code", "append", "data", "raw", "missing_name"]
)
@pytest.mark.parametrize("parallel", [True, False])
def test_no_proof_from_ambiguous_latest_attempt_even_with_older_matching_error(fault, parallel):
    h = (_raw([_time(), _time()], [_time()]) if parallel else _raw([_time()], [_time()], [_time()]))[
        "messages"
    ]
    cid = [q["id"] for m in h for q in m.get("tool_calls") or []][1]
    bad = next(m for m in h if m.get("tool_call_id") == cid)
    if fault == "echo":
        bad["content"] = bad["content"].replace('"null"', '"not-null"', 1)
    elif fault == "header":
        bad["content"] = bad["content"].replace('"tool_call_id"', '"ambiguous"')
    elif fault == "success":
        bad["status"] = "success"
    elif fault == "failure":
        bad["error"] = "other"
    elif fault == "code":
        bad["return_code"] = False
    elif fault == "append":
        bad["content"] += "extra"
    elif fault == "data":
        bad["data"] = "other"
    elif fault == "raw":
        bad["content"] = _ERROR + ":\n\n"
    else:
        bad.pop("name")
    info = decision_drift.locate(h, compacted=False)
    if info is None:
        assert decision_drift.pending(h, compacted=False) is None
        return
    steps = _report(h)["time_checks"]
    assert not any(e["issued"] == 2 and e["stage"] == "reply" for e in steps)
    assert not steps[-2]["prior"]


def test_original_issue_and_extended_first_action_both_keep_ties():
    msg = _requests(("a", _END), ("b", CONFLICT), ("c", {}))
    msg["tool_calls"][-1]["function"]["arguments"] = broken()
    report = _report([msg])
    assert [x["issued"] for x in report["first_issue"]] == [2, 3]
    assert [x["issued"] for x in report["first_with_time"]] == [1, 2, 3]


def test_observer_only_displays_approved_choice_and_does_not_save_mutations():
    h = _raw([_time()], [_time()])["messages"]
    actor = DriftObserver(h[:2], **_ARGS)
    before = deepcopy(h)
    for i, msg in enumerate(h):
        if msg["role"] != "assistant":
            continue
        model = _model(msg)
        _inspect(actor, model)
        assert actor.first_with_time == []
        _choose(actor, h[:i], model, tools=_tools())
        assert actor.current == decision_drift.pending(h[: i + 1], compacted=False)
        assert actor.first_with_time[0]["issued"] == 1
        actor.first_with_time[0]["fields"].clear()
        assert actor.first_with_time[0]["fields"] == ["end_time"]
    assert before == h
