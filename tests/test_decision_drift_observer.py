"""Synthetic provider choices only. No client, model, saved investigation or tool execution."""

import pytest
from test_cart_stream import _ARGS
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model
from test_decision_series import EXACT, _pending, root
from test_endpoint_dispatch import _bad
from test_log_filter_guard import CONFLICT
from test_table_dispatch import _prefix, _reduced, _service
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from triage import decision_drift, dispatch_response
from triage.decision_drift_observer import DriftObserver


def _rows():
    batch = [result(params=CONFLICT), result(), result(params=CONFLICT)]
    rows = _raw(batch)["messages"]
    rows[-1] = _pending(root(explains=EXACT))
    return rows


def _session():
    rows = _rows()
    actor = DriftObserver(rows[:2], **_ARGS)
    assert actor.current is None and actor.first == []
    model = _model(rows[2])
    _inspect(actor, model)
    assert actor.current is None and actor.first == []
    _choose(actor, rows[:2], model, tools=_tools())
    assert actor.current == decision_drift.pending(rows[:3], compacted=False)
    assert [e["issued"] for e in actor.first] == [1, 3]
    return actor, rows


def test_direct_answer_can_be_the_first_affected_turn_without_tools():
    history = [{"role": "user", "content": "private question"}]
    actor = DriftObserver(history, **_ARGS)
    answer = _pending(root(explains=EXACT))
    model = _model(answer)
    _inspect(actor, model)
    assert actor.current is None and actor.first == []
    _choose(actor, history, model)
    assert actor.current == decision_drift.pending([*history, answer], compacted=False)
    assert actor.first == actor.current["events"] and actor.first[0]["turn"] == 1
    assert not actor.active


def test_tied_tool_events_survive_a_different_final_issue_and_consumer_edits():
    actor, rows = _session()
    original = actor.first
    actor.current["events"][0]["prior"].append(99)
    actor.first[1]["issued"] = 99
    assert actor.first == original
    final = _model(rows[-1])
    _inspect(actor, final)
    assert actor.current is actor.latest is None and actor.first == []
    _choose(actor, rows[:-1], final)
    assert actor.current == decision_drift.pending(rows, compacted=False)
    assert actor.current["events"][0]["kind"] == "median_conflict"
    assert actor.first == original and not actor.active
    assert SECRET not in repr(vars(actor))
    _choose(actor, rows[:-1], final)
    assert actor.current is actor.latest is None and actor.first == []


@pytest.mark.parametrize("gap", [False, True])
def test_earlier_tool_error_and_field_gap_are_not_events(gap):
    rows = _prefix([_service()], [_reduced()]) if gap else _prefix([_bad()], [_bad()])
    actor = DriftObserver(rows[:2], **_ARGS)
    for i in (2, 4):
        model = _model(rows[i])
        _inspect(actor, model)
        _choose(actor, rows[:i], model, tools=_tools())
        assert actor.current == decision_drift.pending(rows[: i + 1], compacted=False)
        assert actor.first == actor.current["events"]
    assert actor.current["gaps" if gap else "events"][0]["turn"] == 2
    assert bool(actor.first) is not gap


def test_one_folded_choice_observed_once_and_in_order():
    rows = _rows()
    actor = DriftObserver(rows[:2], **_ARGS)
    parts = [_model({"role": "assistant", "tool_calls": [c]}) for c in rows[2]["tool_calls"]]
    parts[0].content = rows[2]["content"]
    _inspect(actor, *parts)
    assert actor.current is None and not actor.first
    _choose(actor, rows[:2], _model(rows[2]), tools=_tools())
    assert actor.observed == 1 and [e["issued"] for e in actor.first] == [1, 3]


@pytest.mark.parametrize(
    "mode", ["unseen", "truncated", "twice", "changed", "compacted", "history", "missing", "user"]
)
def test_unverified_boundary_discards_both_displays_and_preserves_reply(mode):
    actor, rows = _session()
    final = _model(rows.pop())
    if mode != "unseen":
        _inspect(actor, final, reason="length" if mode == "truncated" else "stop")
    if mode == "twice":
        _inspect(actor, final)
    if mode == "changed":
        final.content += "private"
    if mode == "history":
        rows[1]["content"] += "private"
    if mode == "missing":
        rows.pop()
    if mode == "user":
        rows.append({"role": "user", "content": "private"})
    _choose(actor, rows, final, compacted=mode == "compacted")
    assert not actor.active and actor.current is actor.latest is None and actor.first == []


@pytest.mark.parametrize("mode", ["resume", "multi_user", "unadvertised", "compacted"])
def test_ineligible_start_never_publishes_a_tool_event(mode):
    rows = _prefix([result(params=CONFLICT)])
    model = _model(rows.pop())
    if mode == "multi_user":
        rows.append({"role": "user", "content": "private"})
    actor = DriftObserver(rows, **{**_ARGS, "iteration_offset": int(mode == "resume")})
    _inspect(actor, model)
    tools = [] if mode == "unadvertised" else _tools()
    _choose(actor, rows, model, tools=tools, compacted=mode == "compacted")
    assert not actor.active and actor.current is actor.latest is None and actor.first == []


@pytest.mark.parametrize("mode", ["exception", "serialization"])
def test_check_failure_cannot_interrupt_final_delivery_or_leave_stale_events(monkeypatch, mode):
    actor, rows = _session()
    final = _model(rows.pop())
    _inspect(actor, final)
    original = dispatch_response._snapshot

    def changed(message):
        snapshot = original(message)
        if actor.latest is not None:
            snapshot[0]["content"] += "private"
        return snapshot

    if mode == "serialization":
        monkeypatch.setattr(dispatch_response, "_snapshot", changed)
    else:
        monkeypatch.setattr(decision_drift, "_classify", lambda *args: 1 / 0)
    _choose(actor, rows, final)
    assert not actor.active and actor.current is actor.latest is None and actor.first == []
