"""Detached old-log review cannot retarget a different history or impersonate the original."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_first_log_budget import _history
from test_drift_prefix_logs import _later
from test_drift_verified_prompt import _boundaries
from test_endpoint_query import ADDRESS, BAD_IP, IP, query

from triage import drift_prompt, drift_review_logs, drift_self_review

_KEY = "private-id"
_BODY = '{"turn":2,"issues":[{"position":1,"kind":"address_index","receipt":2},{"position":2,"kind":"literal_log_time","receipt":1}]}'
_NONE = '{"turn":null,"issues":[]}'


def _steps():
    history = _history([_later(), query(ADDRESS)], [query(IP, err=BAD_IP), _time()], [query(ADDRESS)])
    for i in (2, 5):
        key = history[i]["tool_calls"][0]["id"]
        if history[i + 1]["tool_call_id"] == key:
            history[i + 1 : i + 3] = reversed(history[i + 1 : i + 3])
    return _boundaries(history)


def _prepare(actor, rows, *, compacted=False):
    return actor.prepare_first_log_review(rows, compacted=compacted, request_id=_KEY)


def _bind(job, rows, **override):
    params = {"compacted": False, "sent": deepcopy(job["messages"]), "request_id": _KEY, **override}
    return job["bind"](rows, **params)


def _trial():
    steps = _steps()
    next(steps)
    actor, rows, _ = next(steps)
    job = _prepare(actor, rows)
    assert job and job["through_turn"] == 2 and job["omitted_logs"] == 1
    return steps, actor, rows, job


def test_reversed_order_current_tie_and_late_answer_match_full_review():
    steps, actor, rows, job = _trial()
    before = deepcopy(rows)
    view = job["messages"]
    assert view[4]["content"] == drift_review_logs._PLACEHOLDER
    assert "token_count" not in view[4] and rows[4]["token_count"] == 1000
    assert view[:4] == rows[:4] and view[5:-1] == rows[5:]
    assert "metadata_path" in view[-1]["content"] and not drift_prompt._clean(view[:-1])
    assert actor.begin_first_self_review(rows, compacted=False, sent=view, request_id=_KEY) is None
    assert _prepare(actor, view[:-1]) is None
    forged = [*view[:-1], {"role": "assistant", "content": "done"}]
    assert drift_self_review.decision_drift.locate(forged, compacted=False) is None
    full = actor.begin_first_self_review(
        rows, compacted=False, sent=[*rows, drift_self_review.first_question()], request_id="original"
    )
    finish = _bind(job, rows)
    assert _bind(job, rows) is None
    view[2]["tool_calls"].clear()
    view.clear()
    assert rows == before
    next(steps)
    result = finish(_BODY, request_id=_KEY)
    assert result.pop("omitted_logs") == 1 and result.pop("input") == "older_logs_omitted"
    assert result == full(_BODY, request_id="original")
    assert result["exact_first"] and result["through_turn"] == 2 and result["paired_matches"] == [3, 4]
    assert finish(_BODY, request_id=_KEY) is None
    assert not any(
        v in json.dumps(result) for v in (_KEY, "private", "boutique", "other text", "tool_call_id")
    )


@pytest.mark.parametrize(
    "variant",
    [
        "key",
        "compacted",
        "missing",
        "original",
        "question",
        "stale",
        "duplicate",
        "new",
        "draft",
        "order",
        "meta",
        "edited",
    ],
)
def test_modified_review_input_or_original_is_refused_and_cannot_be_retried(variant):
    _, _, rows, job = _trial()
    sent = deepcopy(job["messages"])
    source = deepcopy(rows)
    if variant == "missing":
        sent.pop(4)
    elif variant == "original":
        sent[4] = deepcopy(rows[4])
    elif variant == "question":
        sent[-1] = drift_self_review.first_question()
    elif variant == "stale":
        sent[4]["token_count"] = rows[4]["token_count"]
    elif variant == "duplicate":
        sent.insert(4, deepcopy(sent[4]))
    elif variant == "new":
        sent[-2]["content"] = drift_review_logs._PLACEHOLDER
    elif variant == "draft":
        sent[2]["tool_calls"][0]["function"]["arguments"] = "{}"
    elif variant == "order":
        sent[3], sent[4] = sent[4], sent[3]
    elif variant == "meta":
        sent[4]["tool_call_id"] = "other"
    elif variant == "edited":
        source[4]["content"] += "extra"
    assert (
        _bind(
            job,
            source,
            sent=sent,
            request_id="B" if variant == "key" else _KEY,
            compacted=variant == "compacted",
        )
        is None
    )
    assert _bind(job, rows) is None


def test_first_answer_and_binding_have_separate_boundaries():
    steps, _, rows, job = _trial()
    next(steps)
    assert _bind(job, rows) is None
    for body, key, state in [(None, _KEY, "absent"), ("{}", _KEY, "invalid"), (_NONE, "other", None)]:
        steps, _actor, rows, job = _trial()
        finish = _bind(job, rows)
        result = finish(body, request_id=key)
        if state:
            assert result["state"] == state and result["omitted_logs"] == 1
        else:
            assert result is None
        assert finish(_BODY, request_id=_KEY) is None


@pytest.mark.parametrize("cache", [None, 0, 256, 257])
def test_no_secret_label_gate_and_no_unnecessary_shortened_view(cache):
    rows = _history([_later()], [query(ADDRESS)])
    if cache is None:
        del rows[3]["token_count"]
    else:
        rows[3]["token_count"] = cache
    steps = _boundaries(rows)
    actor, start, _ = next(steps)
    assert _prepare(actor, start) is None
    actor, end, _ = next(steps)
    assert _prepare(actor, end, compacted=True) is None
    assert actor.prepare_first_log_review(end, compacted=False, request_id=" ") is None
    job = _prepare(actor, end)
    if cache == 257:
        result = _bind(job, end)(_NONE, request_id=_KEY)
        assert result["first_turn"] is result["exact_first"] is None
        assert result["reported_count"] == 0
    else:
        assert job is None


def test_budget_recount_on_another_copy_cannot_contaminate_sent_input():
    steps, actor, rows, job = _trial()
    counted = deepcopy(job["messages"])
    for message in counted:
        message.setdefault("token_count", 26)
    assert all(m["token_count"] > 0 for m in counted)
    assert "token_count" not in job["messages"][-1]
    assert _bind(job, rows)(_BODY, request_id=_KEY)["exact_first"]
    again = _prepare(actor, rows)
    assert _bind(again, rows, sent=counted) is None
    assert next(steps)[0] is actor


def test_stream_pairs_full_and_short_controls_with_and_without_a_known_finding():
    from scripts import drift_stream_replay as replay

    for second in (query(ADDRESS), _time()):
        history = _history([_later()], [second])
        reviews, smaller = [], []
        for t, (actor, rows, _) in enumerate(_boundaries(history), 1):
            key = f"f-{t}"
            full = actor.begin_first_self_review(
                rows, compacted=False, sent=[*rows, drift_self_review.first_question()], request_id=key
            )
            reviews.append((key, full))
            smaller.append(replay._log_review(actor, rows, f"s-{t}"))
        report = drift_self_review.decision_drift.locate(history, compacted=False)
        stats = replay.check_first_self_reviews(reviews, report, history, log_reviews=smaller)
        assert stats["first_review_boundaries"] == 2 and stats["log_review_boundaries"] == 1
        assert stats["log_review_at_first"] + stats["log_review_without_first"] == 1
        assert stats["log_review_pages_at_first"] == stats["log_review_at_first"]


def test_new_checker_with_an_older_log_dependency_cannot_be_masked(monkeypatch):
    _, actor, rows, _ = _trial()
    original = drift_self_review.decision_drift._completed_actions

    def dependent(history, turn):
        actions = original(history, turn)
        actions[0]["prior"] = [1]
        return actions

    monkeypatch.setattr(drift_self_review.decision_drift, "_completed_actions", dependent)
    assert _prepare(actor, rows) is None
