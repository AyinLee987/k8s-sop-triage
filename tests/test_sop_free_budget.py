"""Exercise shared execution limits through actual offline branch and free loops."""

import pytest
from sop_free_budget_replay import GROUPS, STATES, run

from triage.budget import Budget, BudgetExceeded


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("case", [c for group in GROUPS.values() for c in group])
def test_total_limits_and_exact_submission(state, case):
    row = run(state, case)
    assert row["respected"] == 1
    assert row["submitted"] == int(case in GROUPS["permitted"])
    assert row["over_models"] == row["over_tools"] == row["over_duplicates"] == 0
    if case == "model_one":
        assert row["models"] == 1
        assert row["tools"] == STATES[state][0]


def test_chained_phases_cannot_refresh_elapsed_time_or_previous_calls(monkeypatch):
    now = 120.0
    monkeypatch.setattr("triage.budget.time.monotonic", lambda: now)
    parent = Budget(
        started=100.0,
        total_seconds=30,
        per_call_timeout=8,
        max_tool_calls=5,
        max_model_calls=4,
        max_duplicate_calls=2,
    )
    assert parent.charge_model() == 8
    parent.charge_tool()
    parent.note_duplicate()
    first = parent.child(2, 1)
    assert (first.max_tool_calls, first.max_model_calls, first.max_duplicate_calls) == (2, 1, 1)
    assert first.charge_model() == 8
    first.charge_tool()
    first.note_duplicate()
    with pytest.raises(BudgetExceeded, match="max_model_calls"):
        first.charge_model()
    parent.absorb(first)
    now = 126.0
    second = parent.child(20, 20)
    assert second.remaining() == parent.remaining() == 4
    assert (second.max_tool_calls, second.max_model_calls, second.max_duplicate_calls) == (3, 2, 0)
    assert second.charge_model() == 4
    assert second.charge_tool() == 4
    with pytest.raises(BudgetExceeded, match="no_progress"):
        second.note_duplicate()
    now = 130.0
    with pytest.raises(BudgetExceeded, match="deadline"):
        second.charge_tool()
    parent.absorb(second)
    assert (parent.tool_calls, parent.model_calls, parent.duplicate_calls) == (3, 3, 2)


def test_nested_calls_use_the_tighter_limit_and_block_before_charging():
    p = Budget(max_tool_calls=1, max_model_calls=2, max_duplicate_calls=1)
    child = p.child(8, 1)
    nested = child.child(8, 8)
    for op in ("charge_tool", "charge_model", "note_duplicate"):
        getattr(nested, op)()
        with pytest.raises(BudgetExceeded):
            getattr(nested, op)()
    child.absorb(nested)
    p.absorb(child)
    assert (p.tool_calls, p.model_calls, p.duplicate_calls) == (1, 1, 1)
    last = p.child(4, 4)
    assert (last.max_tool_calls, last.max_model_calls, last.max_duplicate_calls) == (0, 1, 0)
