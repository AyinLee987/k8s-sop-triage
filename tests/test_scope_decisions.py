"""Synthetic only. The observer sees complete prefixes and the index sees no future replies."""

from copy import deepcopy

import pytest
from test_monitor_population import _case, _order

from scripts import scope_decisions as audit


def _example():
    return _case(
        [_order(i) for i in range(4)],
        [_order(4), _order(1)],
        [_order(1, 17), _order(0, 18)],
        reverse=True,
    )


@pytest.mark.parametrize(
    ("text", "state"),
    [
        (None, "no_visible_text"),
        (" \n", "no_visible_text"),
        ("private", "visible_text"),
    ],
)
def test_first_complete_batch_and_only_the_next_action(text, state, monkeypatch):
    messages = _example()
    messages[9].update(content=text, reasoning_content="private")
    before = deepcopy(messages)
    observed = []
    inspect = audit.monitor_population.inspect

    def check(prefix):
        observed.append(len(prefix))
        return inspect(prefix)

    def guarded():
        yield from messages[:9]
        assert observed == [6, 9]
        yield messages[9]
        pytest.fail("read a later reply")

    monkeypatch.setattr(audit.monitor_population, "inspect", check)
    row = audit._first(guarded())
    assert row == {
        "state": state,
        "through_turn": 2,
        "source_issued": [1, 2, 3, 4, 5],
        "unaccounted_min": 1,
        "next_turn": 3,
        "next_issued": [7, 8],
        "batch_size": 2,
    }
    assert audit._first(messages) == row
    assert messages == before


def test_missing_action_and_answer_are_not_commands_without_text():
    messages = _example()
    assert audit._first(messages[:6]) == {"state": "missing"}
    final = {"role": "assistant", "content": "private answer"}
    assert audit._first([*messages[:6], final]) == {"state": "no_verified_conflict"}
    for extra in ([], [final]):
        row = audit._first(messages[:9] + extra)
        assert row["state"] == "missing" and row["through_turn"] == 2
        assert "private" not in repr(row)


@pytest.mark.parametrize(
    "bad", ["partial", "duplicate", "reused", "invalid_content", "changed", "blocked"]
)
def test_no_substitution_or_private_diagnostics(monkeypatch, bad):
    messages = _example()
    if bad == "partial":
        del messages[8]
    if bad == "duplicate":
        messages[8] = messages[7]
    if bad == "reused":
        messages[9]["tool_calls"][0]["id"] = messages[1]["tool_calls"][0]["id"]
    if bad == "invalid_content":
        messages[9]["content"] = [{"reasoning": "private"}]

    def fake(args):
        if bad == "blocked":
            raise OSError("private")
        yield args.run, messages

    monkeypatch.setattr(audit.archive, "_inputs", fake)
    monkeypatch.setattr(audit, "_FIRST", {"FL02-r1": 1 if bad == "changed" else 2})
    assert audit._read("FL02-r1") == {"state": "missing"}


def test_read_only_the_fixed_cohort_and_keep_missing_in_denominator(monkeypatch):
    seen = []

    def fake(args):
        assert args.stdin is False
        seen.append(args.run)
        if args.run == "FL02-r2":
            raise ValueError("private")
        final = {"role": "assistant", "content": "private answer"}
        yield (
            args.run,
            _example() if args.run == "FL02-r1" else [*_example()[:6], final],
        )

    monkeypatch.setattr(audit.archive, "_inputs", fake)
    monkeypatch.setattr(audit, "_FIRST", {"FL02-r1": 2, "FL02-r2": 3})
    data = audit.report()
    assert tuple(f"{run}.json" for run in seen) == audit.trajectory_cost.FILES
    assert "private" not in repr(data)
    assert data["counts"] == {
        "runs": 24,
        "expected": 2,
        "expected_missing": 1,
        "visible_text": 0,
        "no_visible_text": 1,
        "missing": 1,
        "no_verified_conflict": 22,
    }
