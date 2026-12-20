"""Synthetic SDK choices. No archive, cluster, model or provider client."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_drift_first_verified import _example
from test_endpoint_query import BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import drift_notice_stream as replay
from triage.drift_notice_observer import NoticeObserver


def _pair():
    rows = _raw([query(IP, err=BAD_IP), query(IP)])["messages"]
    observer = NoticeObserver(rows[:2], **_ARGS)
    model = _model(rows[2])
    _inspect(observer, model)
    _choose(observer, rows[:2], model, tools=_tools())
    return observer, rows


@pytest.mark.parametrize("check", [True, False])
def test_only_a_timely_reply_hook_gets_a_first_notice(check):
    observer, rows = _pair()
    events = [(1, "draft", observer.take_choice_notice())]
    assert events[0][2] == {"state": "quiet"}
    expected = {"state": "first", "turn": 1, "items": [{"issued": 1, "kind": "jq_index"}], "phase": "reply"}
    original = deepcopy(rows)
    if check:
        result = observer.after_replies(rows[:-1], compacted=False)
        assert result == expected and observer.take_choice_notice() is None
        events.append((1, "reply", result))
        repeat = observer.after_replies(rows[:-1], compacted=False)
        assert repeat == {**expected, "state": "prior"}
        repeat["items"].clear()
    model = _model(rows[-1])
    _inspect(observer, model)
    assert observer.take_choice_notice() is None
    assert observer.after_replies(rows[:-1], compacted=False) == {"state": "unverified"}
    _choose(observer, rows[:-1], model)
    prior = observer.take_choice_notice()
    assert prior == {**expected, "state": "prior"}
    events.append((2, "answer", prior))
    assert not observer.active and rows == original
    assert observer.after_replies(rows[:-1], compacted=False) == {"state": "unverified"}
    sent, missed = replay._check(events, 2, prior, replies=check)
    assert (sent is not None) == check and missed == int(not check)
    with pytest.raises(ValueError):
        replay._check(events, 2, prior, replies=not check)
    with pytest.raises(ValueError):
        replay._check([*events[:-1], (2, "answer", expected)], 2, prior, replies=check)


def test_late_sibling_and_consumer_writes_cannot_reissue_the_first_notice():
    rows = _example()["messages"]
    observer = NoticeObserver(rows[:1], **_ARGS)
    model = _model(rows[1])
    _inspect(observer, model)
    _choose(observer, rows[:1], model, tools=_tools())
    expected = {
        "state": "first",
        "turn": 1,
        "items": [{"issued": 2, "kind": "metadata_path"}],
        "phase": "draft",
    }
    first = observer.take_choice_notice()
    assert first == expected
    first["items"].clear()
    assert observer.take_choice_notice() is None
    assert observer.after_replies(rows[:-1], compacted=False) == {**expected, "state": "prior"}


@pytest.mark.parametrize("mode", ["partial", "wrong_tool", "compacted", "other_history", "missing"])
def test_unverified_reads_do_not_use_up_a_first_notice(mode):
    observer, rows = _pair()
    prefix = deepcopy(rows[:-1])
    if mode == "partial":
        prefix.pop()
    if mode == "wrong_tool":
        prefix[-1]["tool_call_id"] = "foreign"
    if mode == "other_history":
        prefix[0]["content"] = "another episode"
    if mode == "missing":
        prefix = prefix[:3]
    assert observer.after_replies(prefix, compacted=mode == "compacted") == {"state": "unverified"}
    assert observer.after_replies(rows[:-1], compacted=False)["state"] == "first"


@pytest.mark.parametrize(
    "mode", ["other_user", "lost_count", "changed_count", "bad_initial", "new_count", "paused", "broken_read"]
)
def test_first_choice_is_bound_to_initial_input_and_failure_never_edits_it(mode, monkeypatch):
    rows = _example()["messages"]
    prefix = deepcopy(rows[:1])
    if mode in ("lost_count", "changed_count", "bad_initial"):
        prefix[0]["token_count"] = True if mode == "bad_initial" else 3
    actor = NoticeObserver(prefix, **_ARGS)
    if mode == "lost_count":
        del prefix[0]["token_count"]
    if mode in ("changed_count", "new_count"):
        prefix[0]["token_count"] = 4
    if mode == "other_user":
        prefix[0]["content"] = "other question"
    if mode == "broken_read":
        monkeypatch.setattr(actor._cursor, "review", lambda *a, **k: 1 / 0)
    model = _model(rows[1])
    _inspect(actor, model)
    _choose(actor, prefix, model, tools=_tools(), compacted=mode == "paused")
    seen = actor.take_choice_notice()
    if mode == "new_count":
        assert seen["state"] == "first" and actor.active
    else:
        assert seen is None and not actor.active
    assert actor.take_choice_notice() is None


def test_read_receipts_seals_order_and_prevents_substitution_at_next_choice():
    observer, rows = _pair()
    assert observer.after_replies(rows[:-1], compacted=False)["state"] == "first"
    rows[3:5] = rows[3:5][::-1]
    assert observer.after_replies(rows[:-1], compacted=False) == {"state": "unverified"}
    model = _model(rows[-1])
    _inspect(observer, model)
    _choose(observer, rows[:-1], model)
    assert observer.take_choice_notice() == {"state": "unverified"}
    assert not observer.active
