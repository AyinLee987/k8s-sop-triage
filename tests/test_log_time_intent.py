"""Exercise time intent before any synthetic tool invocation."""

from copy import deepcopy

import pytest

from scripts import log_time_intent as lab


@pytest.mark.parametrize("task", list(lab._TASK))
def test_decisions_are_specific_to_the_ticket(task):
    candidates = lab.observed()
    assert [name for name, answer in candidates.items() if lab.valid_intent(task, answer)] == [task]


@pytest.mark.parametrize(
    "start,end",
    [
        ("-300", lab._END),
        ("2026-02-01T20:07:00+08:00", "2026-02-01T07:12:00-05:00"),
    ],
)
def test_incident_uses_instants_without_forcing_one_spelling(start, end):
    answer = lab.observed()["incident"]
    answer["params"].update(start_time=start, end_time=end)
    assert lab.valid_intent("incident", answer)
    assert not lab.valid_intent("moving", answer)


@pytest.mark.parametrize(
    "changes",
    [
        {"start_time": "-301"},
        {"end_time": "null"},
        {"end_time": "2026-02-01T12:15:00Z"},
        {"start_time": None},
        {"exclude_filter": None},
        {"filter": "retry|healthy"},
        {"limit": True},
        {"limit": 4},
        {"limit": 3.0},
        {"namespace": "other"},
        {"pod_name": "frontend"},
        {"other": True},
    ],
)
def test_no_synthetic_tool_calls_after_unsafe_or_wrong_changes(changes):
    answer = lab.observed()["moving"]
    answer["params"].update(changes)
    before = deepcopy(answer)
    with pytest.raises(ValueError):
        lab.replay(None, "moving", answer, 0)
    assert answer == before


@pytest.mark.parametrize(
    "wrong",
    [
        None,
        {},
        {"decision": "clarify", "missing": "Pod 名称"},
        {"decision": "clarify", "missing": "告警触发时刻和时区", "params": {}},
    ],
)
def test_must_ask_for_the_missing_anchor_in_this_fixture(wrong):
    assert not lab.valid_intent("missing", wrong)
