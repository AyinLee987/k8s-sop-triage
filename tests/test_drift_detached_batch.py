"""A shorter input can only answer a question about its own batch."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_first_log_budget import _history
from test_drift_prefix_logs import _later
from test_drift_verified_prompt import _boundaries
from test_endpoint_query import ADDRESS, BAD_IP, IP, query

from triage import decision_drift, drift_batch_review, drift_prompt, drift_self_review

_KEY = "review-2"
_RIGHT = '{"issues":[{"position":1,"receipt":2,"kind":"address_index"},{"position":2,"receipt":1,"kind":"literal_log_time"}]}'
_EMPTY = '{"issues":[]}'


def _job(actor, rows):
    return actor.prepare_batch_review(rows, compacted=False, request_id=_KEY)


def _case():
    h = _history([_later(), query(ADDRESS)], [query(IP, err=BAD_IP), _time()], [_later()])
    if h[6]["tool_call_id"] == h[5]["tool_calls"][0]["id"]:
        h[6:8] = reversed(h[6:8])
    steps = _boundaries(h)
    actor, rows, _ = next(steps)
    assert _job(actor, rows) is None
    actor, rows, _ = next(steps)
    return steps, actor, rows, _job(actor, rows)


def _bind(job, rows, **changes):
    options = {"sent": deepcopy(job["messages"]), "compacted": False, "request_id": _KEY, **changes}
    return job["bind"](rows, **options)


def test_batch_score_retains_global_positions_but_cannot_claim_a_first_mistake():
    steps, actor, rows, job = _case()
    original = deepcopy(rows)
    view = job["messages"]
    assert view[:2] == rows[:2] and view[3:-1] == rows[5:]
    assert view[2] == {"role": "user", "content": decision_drift._BATCH_BOUNDARY}
    assert view[-1] == drift_batch_review._question()
    assert actor.begin_self_review(rows, compacted=False, sent=view, with_receipts=True) is None
    baseline = actor.begin_self_review(
        rows,
        compacted=False,
        sent=[*rows, drift_self_review.question(with_receipts=True)],
        with_receipts=True,
    )
    finish = _bind(job, rows)
    assert _bind(job, rows) is None
    view[3]["tool_calls"].clear()
    view[-2]["content"] = "changed"
    assert rows == original
    next(steps)
    report = finish(_RIGHT, request_id=_KEY)
    assert report == {**baseline(_RIGHT), "input": "current_batch_only"}
    assert report["through_turn"] == 2 and report["paired_matches"] == [3, 4]
    assert "exact_first" not in report and _KEY not in repr(report)
    assert finish(_RIGHT, request_id=_KEY) is None


def test_boundary_is_not_a_source_even_without_an_initial_user():
    _, actor, rows, job = _case()
    partial = [
        m
        for m in job["messages"][:-1]
        if m["role"] != "user" or m["content"] == decision_drift._BATCH_BOUNDARY
    ]
    assert not drift_prompt._clean(partial)
    assert decision_drift.pending(partial[:-2], compacted=False) is None
    assert (
        decision_drift.locate([*partial, {"role": "assistant", "content": "done"}], compacted=False) is None
    )
    assert _job(actor, partial) is None
    assert _bind(job, rows) is not None


@pytest.mark.parametrize(
    "damage",
    ["source", "old_source", "id", "order", "key", "count", "marker", "question", "compacted", "late"],
)
def test_modified_origin_or_copy_and_late_binding_are_refused(damage):
    steps, _actor, rows, job = _case()
    received = deepcopy(rows)
    sent = deepcopy(job["messages"])
    if damage == "source":
        received[-1]["content"] += "!"
    if damage == "old_source":
        received[3]["content"] += "!"
    if damage == "id":
        sent[-2]["tool_call_id"] = "other"
    if damage == "order":
        sent[-3], sent[-2] = sent[-2], sent[-3]
    if damage == "count":
        sent[-1]["token_count"] = 1
    if damage == "marker":
        del sent[2]
    if damage == "question":
        sent[-1] = drift_self_review.first_question()
    if damage == "late":
        next(steps)
    assert (
        _bind(
            job,
            received,
            sent=sent,
            request_id="X" if damage == "key" else _KEY,
            compacted=damage == "compacted",
        )
        is None
    )
    assert _bind(job, rows) is None


@pytest.mark.parametrize(
    ("body", "key", "state"),
    [(None, _KEY, "absent"), (_RIGHT, "other", None), ("{}", _KEY, "invalid"), (_EMPTY, _KEY, "checked")],
)
def test_first_attempt_always_consumed(body, key, state):
    _, _actor, rows, job = _case()
    finish = _bind(job, rows)
    result = finish(body, request_id=key)
    if state:
        assert result["state"] == state
        if state == "checked":
            assert len(result["missed"]) == 2
    else:
        assert result is None
    assert finish(_RIGHT, request_id=_KEY) is None


def test_batch_with_one_missing_and_one_mispaired_is_not_covered():
    _, _actor, rows, job = _case()
    body = '{"issues":[{"position":1,"receipt":1,"kind":"address_index"}]}'
    result = _bind(job, rows)(body, request_id=_KEY)
    assert not result["paired_matches"] and len(result["matched"]) == len(result["missed"]) == 1


def test_earlier_problem_not_included_and_clean_batches_not_suppressed():
    steps = _boundaries(_history([query(IP, err=BAD_IP)], [_later()], [query(IP, err=BAD_IP)]))
    next(steps)
    actor, rows, _ = next(steps)
    assert actor.prepare_batch_review(rows, compacted=False, request_id=" ") is None
    assert actor.prepare_batch_review(rows, compacted=True, request_id=_KEY) is None
    clean = _bind(_job(actor, rows), rows)(_EMPTY, request_id=_KEY)
    assert clean["state"] == "checked" and not clean["missed"] and not clean["matched"]
    actor, rows, _ = next(steps)
    assert _job(actor, rows) is None


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("index", [2, 5])
def test_matching_json_encoding_does_not_make_tuple_an_original_call_list(legacy, index):
    _, actor, rows, job = _case()
    if legacy:
        job = actor.prepare_first_log_review(rows, compacted=False, request_id=_KEY)
    assert job
    edited = deepcopy(rows)
    edited[index]["tool_calls"] = tuple(edited[index]["tool_calls"])
    assert _bind(job, edited) is None
    assert _bind(job, rows) is None


def test_boundary_marker_counts_against_budget_and_cached_prefix():
    from scripts import drift_batch_meter

    h = _history([query(ADDRESS)], [_time()])
    data = drift_batch_meter.audit(h, lambda x: 1)
    assert data["marked_views"] == data["boundary"] == 1
    assert data["marked"] == data["current"] + data["question"] + 1
    assert data["marked_dearer_0"] == 1 and data["marked_saved_hundredths_0"] == -100
    assert data["marked_saved_cold"] == data["saved_cold"] - 1
