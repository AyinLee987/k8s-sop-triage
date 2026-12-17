"""Verify prefix-local failure bounds and retraction on conflicting request identities."""

from __future__ import annotations

from copy import deepcopy

import pytest
from test_cart_stream import _plain
from test_decision_correction import _feed
from test_decision_observer import _inspect, _new
from test_decision_rank_guard import _TEMPLATES, _example
from test_log_claim import _page
from test_log_recheck import INCLUDE, POD, _history, _row
from test_symptom_scope import fixture

from scripts import monitor_log_audit as audit
from triage import monitor_log_scope as scope


def _case(*batches, positive=False, reverse=False):
    return fixture(positive)[0]["messages"] + _history(*batches, reverse=reverse)[:-1]


def _review(history):
    before = deepcopy(history)
    result = scope.review(history)
    assert before == history
    for word in ("private", INCLUDE, POD, "2025-", "http.req", "session", "未定位"):
        assert word not in repr(result)
    return result


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("positive", [False, True])
@pytest.mark.parametrize("revision", _TEMPLATES)
def test_visible_excess_never_identifies_which_record_was_not_counted(positive, reverse, revision):
    prefix, _ = _example(positive, revision, (200, 200, 200), True)
    data = _case([_page(), _page(503, "other")], [_page(compact=True), _page(200, "success")], reverse=reverse)
    data[0] = prefix[0]
    note = _review(data)
    assert note["sources"] == [{"turn": 1, "issued": i, "first_line": 1, "distinct": 1} for i in (1, 2)]
    assert note["visible_5xx"] == 2 and note["monitor_5xx"] == int(positive)
    assert note["through_turn"] == 2 and note["unaccounted_min"] == 2 - int(positive)
    assert ("不能据此判断具体哪几笔" in note["advice"]) == positive


@pytest.mark.parametrize("reverse", [False, True])
def test_threshold_and_simultaneous_conflict_cannot_fire_from_a_partial_batch(reverse):
    data = _case([_page()], [_page(503, "two"), _page(200, "two")], positive=True, reverse=reverse)
    for n in range(len(data) + 1):
        assert _review(data[:n]) is None
    assert audit._timeline(iter(data)) == [None, None]


def test_retract_count_on_same_id_conflict_and_keep_only_new_witness():
    data = _case([_page()], [_page(200)], [_page(502, "new")])
    first, withdrawn, next_note = audit._timeline(iter(data))
    assert first == _review(data[:3]) and withdrawn is None
    assert next_note["sources"] == [{"turn": 3, "issued": 3, "first_line": 1, "distinct": 1}]
    result = audit._aggregate([first, withdrawn, next_note])
    assert result["retractions"] == result["before_last_batch"] == result["ever"] == 1
    assert result["positive_snapshots"] == result["remaining_batches"] == 2
    retired = audit._aggregate([first, withdrawn])
    assert retired["ever"] and not retired["final"] and not retired["visible_5xx"]


@pytest.mark.parametrize(
    "bad", ["invalid", "duplicate", "mixed", "no_summary", "paused", "other_id", "status", "changed", "after"]
)
def test_ignore_inconsistent_measurement_incomplete_history_or_unverified_logs(bad):
    data = _case([_page()])
    if bad == "invalid":
        data[0] = _example(False, None, (20, 200, 200), True)[0][0]
    elif bad == "duplicate":
        data[0]["content"] += "\n" + data[0]["content"]
    elif bad == "mixed":
        data.insert(0, {"role": "user", "content": "先前数据作废"})
    elif bad == "no_summary":
        data[0]["role"] = "system"
    elif bad == "paused":
        data[1]["pending_approval"] = False
    elif bad == "other_id":
        data[-1]["tool_call_id"] = "missing"
    elif bad == "status":
        data[-1]["status"] = "error"
    elif bad == "changed":
        data[-1]["content"] = data[-1]["content"].replace(INCLUDE, "changed", 1)
    else:
        data = _case([_page()], [_row("empty")])
        data.insert(3, {"role": "user", "content": "上次的监控无效"})
    assert _review(data) is None


@pytest.mark.parametrize("row", [_page(499), _page(200), _page(multi=True), _row("empty"), _row("repeat_text")])
def test_only_distinct_observed_frontend_5xx(row):
    assert _review(_case([row])) is None


def test_audit_cannot_see_the_next_message_until_the_batch_has_been_checked(monkeypatch):
    data = _case([_page(), _row("empty")], [_page(503, "another")], reverse=True)
    original = scope.review
    seen = []

    def check(messages):
        seen.append(len(messages))
        return original(messages)

    def history():
        yield from data[:4]
        assert seen == [4]
        yield from data[4:]

    monkeypatch.setattr(scope, "review", check)
    notes = audit._timeline(history())
    assert seen == [4, 6] and [n["visible_5xx"] for n in notes] == [1, 2]
    with pytest.raises(ValueError):
        audit._timeline(iter(data[:-1]))


def test_host_snapshot_replaces_itself_and_never_retains_a_previous_alert():
    data = _case([_page()], [_page(200)])
    guard = _new()
    assert guard.monitor_scope(data[:3], compacted=False) is None
    assert not _feed(guard, data[:1], data[1])[0]
    before = deepcopy(guard.latest)
    note = guard.monitor_scope(data[:3], compacted=False)
    assert note and note == _review(data[:3])
    note["sources"].clear()
    assert guard.monitor_scope(data[:3], compacted=False) == _review(data[:3])
    assert guard.latest == before
    assert guard.monitor_scope(data[:3], compacted=True) is None
    changed = deepcopy(data[:3])
    changed[0]["content"] += " "
    assert guard.monitor_scope(changed, compacted=False) is None
    assert not _feed(guard, data[:3], data[3])[0]
    assert guard.monitor_scope(data, compacted=False) is None
    assert guard.active and "private" not in repr(vars(guard))


def test_no_host_notice_for_an_incomplete_batch_or_while_choosing():
    data = _case([_page(), _row("empty")], [_page(503, "other")])
    guard = _new()
    _feed(guard, data[:1], data[1])
    assert not guard.monitor_scope(data[:3], compacted=False)
    assert guard.monitor_scope(data[:4], compacted=False)
    _inspect(guard, _plain(data[4]))
    assert not guard.monitor_scope(data[:4], compacted=False)
