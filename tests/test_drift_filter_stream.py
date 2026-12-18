"""Hold live evidence to the first decision that can actually see a new receipt."""

from copy import deepcopy

import pytest
from test_decision_drift_observer import _ARGS, _choose, _inspect, _model, _tools
from test_decision_filters import _later, _messages, _origin

from scripts import drift_stream_replay
from triage import decision_drift
from triage.decision_drift_observer import DriftObserver


def _stream(rows):
    actor = DriftObserver([], **_ARGS)
    steps = []
    for i, message in enumerate(rows):
        if message["role"] != "assistant":
            continue
        model = _model(message)
        _inspect(actor, model)
        assert actor.current is None
        _choose(actor, rows[:i], model, tools=_tools() if model.tool_calls else None)
        assert actor.current == decision_drift.pending(rows[: i + 1], compacted=False)
        steps.append(({**deepcopy(actor.current), "seen_issue": actor.first_issue}, actor.first))
        # An external consumer cannot mutate future state.
        if "filter_updates" in actor.current:
            actor.current["filter_updates"][0]["source"] = 100
    return steps


def test_only_new_receipts_display_and_a_later_match_preserves_the_first_problem():
    messages = _messages(_origin(), _later("unrelated"), _later(), _later(other=True))
    steps = _stream(messages)
    assert [step.get("filter_updates", []) and step["filter_updates"][0]["issued"] for step, _ in steps] == [
        [],
        1,
        2,
        3,
        [],
    ]
    assert [steps[i][0]["filter_updates"][0]["original_hits"] for i in (2, 3)] == [0, 1]
    assert all(first == steps[0][1] for _, first in steps)
    counts = drift_stream_replay.check(steps, decision_drift.locate(messages, compacted=False))
    assert counts["filter_rows"] == 2 and counts["filter_origin"] == 1


@pytest.mark.parametrize("damage", ["advanced", "repeated", "omitted", "reversed", "wrong_source", "boolean"])
def test_each_parallel_receipt_must_appear_only_once_per_source_at_the_correct_turn(damage):
    messages = _messages(_origin(), _later("unrelated"), _later(), batch=2)
    expected = decision_drift.locate(messages, compacted=False)
    steps = _stream(messages)
    drift_stream_replay.check(steps, expected)
    first, second, third = [step for step, _ in steps]
    assert [page["issued"] for page in third["filter_updates"]] == [2, 3]
    if damage == "advanced":
        first["filter_updates"] = second.pop("filter_updates")
    elif damage == "repeated":
        third["filter_updates"].extend(second["filter_updates"])
    elif damage == "omitted":
        del third["filter_updates"]
    elif damage == "reversed":
        third["filter_updates"].reverse()
    elif damage == "wrong_source":
        third["filter_updates"][0]["source"] = 2
    elif damage == "boolean":
        third["filter_updates"][0]["original_hits"] = False
    with pytest.raises(ValueError):
        drift_stream_replay.check(steps, expected)


def test_same_batch_pages_cannot_be_displayed_as_responses_to_their_sibling():
    messages = _messages(_origin(), _later(), batch=2)
    steps = _stream(messages)
    assert "filter_updates" not in steps[0][0]
    (only,) = steps[1][0]["filter_updates"]
    assert only["state"] == "origin" and only["source"] == only["issued"] == 1


def test_a_new_impossible_page_can_update_an_earlier_chain_and_start_its_own():
    messages = _messages(_origin(), _origin(0), _later())
    steps = _stream(messages)
    middle = steps[2][0]["filter_updates"]
    assert [(row["source"], row["issued"], row["state"]) for row in middle] == [
        (1, 2, "empty"),
        (2, 2, "origin"),
    ]
    assert [(row["source"], row["issued"]) for row in steps[3][0]["filter_updates"]] == [(1, 3), (2, 3)]
    drift_stream_replay.check(steps, decision_drift.locate(messages, compacted=False))
