"""A temporary guide on the latest eligible receipt. No model calls or real logs."""

from copy import deepcopy

import pytest
from test_drift_log_limit_checks import _joint
from test_drift_route_checks import _messages
from test_drift_verified_prompt import _boundaries, _tails
from test_route_counts import success

from scripts import slow_window_prompt as check
from triage import decision_log_limits, drift_prompt

_SUFFIX = "\n\n" + drift_prompt._COUNT_GUIDE + check.trial._HINT


def _apply(actor, h, cap=1024, enabled=True, compacted=False):
    return actor.next_verified_input(h, compacted=compacted, max_added_bytes=cap, log_count_guide=enabled)


def _three():
    messages = _messages(success(), success(three=True), success(matched=29, available=29))
    calls = [m["tool_calls"][0] for m in messages[:-1:2]]
    for req in calls:
        req["type"] = "function"
    return [
        {"role": "user", "content": "ticket"},
        {"role": "assistant", "tool_calls": calls},
        messages[3],
        messages[1],
        messages[5],
        messages[-1],
    ]


@pytest.mark.parametrize("reverse", [True, False])
def test_once_in_actual_arrival_order_skipping_last_tied_page(reverse):
    h = _three()
    if reverse:
        h[2:4] = reversed(h[2:4])
    actor, rows, old = next(_boundaries(h))
    assert old is None
    original = deepcopy(rows)
    cap = len(_SUFFIX.encode())
    assert _apply(actor, rows, cap - 1) is None
    assert _apply(actor, rows, enabled=1) is None
    assert _apply(actor, rows, compacted=True) is None
    assert _apply(actor, rows[:-1]) is None
    display = actor.log_limit_checks(rows, compacted=False)
    display["pages"].clear()
    result = _apply(actor, rows, cap)
    assert _tails(rows, result) == [_SUFFIX]
    assert result[-2]["content"] == rows[-2]["content"] + _SUFFIX
    assert result[-1] == rows[-1] and "token_count" not in result[-2]
    numbers = {req["id"]: i for i, req in enumerate(h[1]["tool_calls"], 1)}
    restored, n = check._restore(rows, result, numbers, {1, 2})
    assert restored == rows and n == cap
    assert not drift_prompt._clean(result)
    assert _apply(actor, result) is None
    assert _apply(actor, [*rows[:2], rows[3], rows[2], rows[4]]) is None
    result[-2]["content"] = "modified"
    assert rows == original and _tails(rows, _apply(actor, rows)) == [_SUFFIX]


def test_explanation_alone_is_not_a_verified_error_or_a_repeat_request():
    actor, history, baseline = next(_boundaries(_joint()))
    original = deepcopy((history, actor.current, actor.first_verified))
    assert baseline is None and actor.first_verified == []
    assert _tails(history, _apply(actor, history)) == [_SUFFIX]
    assert (history, actor.current, actor.first_verified) == original
    assert _apply(actor, history, enabled=False) is None
    assert drift_prompt._prepare(history, 1024, log_count_guide=True) is None


@pytest.mark.parametrize("mode", ["corrupt", "equal", "partial", "echo", "empty", "status"])
def test_bad_or_ambiguous_evidence_cannot_receive_note(mode):
    h = _messages(success(matched=29 if mode == "equal" else 38, available=29))[:-1]
    if mode == "corrupt":
        h[-1]["content"] = h[-1]["content"][:-75]
    elif mode == "partial":
        h[-1]["content"] += drift_prompt._COUNT_GUIDE
    elif mode == "echo":
        h[-1]["content"] = "unbound\n" + h[-1]["content"]
    elif mode == "empty":
        h[-1]["content"] = ""
    elif mode == "status":
        h[-1]["status"] = "error"
    result = drift_prompt._prepare(h, 1024, verified=True, log_count_guide=True)
    assert result is None or not any(
        _SUFFIX in m["content"] for m in result["messages"] if m["role"] == "tool"
    )


def test_existing_notes_take_priority_and_hit_exact_combined_budget(monkeypatch):
    rows = _joint()[:-1]
    pages = decision_log_limits.review(rows)["pages"]
    assert len(pages) == 2
    _, numbers = drift_prompt._checked_history(rows)
    old = {len(rows) - 1: "\n\n" + drift_prompt._VERIFIED + "existing"}
    prior = deepcopy(old)
    budget = len((next(iter(old.values())) + _SUFFIX).encode())

    def run(n):
        return drift_prompt._with_count_guide(rows, 1, numbers, old, n)

    assert run(budget - 1) == old == prior
    combined = run(budget)
    assert combined == {len(rows) - 1: next(iter(old.values())) + _SUFFIX}
    assert old == prior
    monkeypatch.setattr(decision_log_limits, "review", lambda *_: 1 / 0)
    assert run(1024) == prior


def test_verifier_enforces_expected_anchor_and_removes_only_its_guide():
    actor, rows, _ = next(_boundaries(_joint()))
    numbers = {c["id"]: i for i, c in enumerate(rows[1]["tool_calls"], 1)}
    actual = _apply(actor, rows)
    n = numbers[rows[-1]["tool_call_id"]]
    with pytest.raises(ValueError):
        check._restore(rows, actual, numbers, {3 - n})
    actual[-1]["content"] += _SUFFIX
    with pytest.raises(ValueError):
        check._restore(rows, actual, numbers, {n})
    old = "\n\n" + drift_prompt._VERIFIED + "existing"
    actual[-1]["content"] = rows[-1]["content"] + old + _SUFFIX
    restored, _ = check._restore(rows, actual, numbers, {n})
    assert restored[-1]["content"] == rows[-1]["content"] + old
    assert "token_count" not in restored[-1]


@pytest.mark.parametrize(
    "rows",
    [
        None,
        [],
        [{}],
        [{"role": "user"}],
        [
            {"role": "tool", "name": "fetch_pod_logs"},
            {"role": "assistant"},
            {"role": "tool", "name": "other"},
        ],
    ],
)
def test_scanning_stops_at_the_current_choice(rows):
    assert not drift_prompt._log_batch(rows)
    assert drift_prompt._log_batch(
        [{"role": "tool", "name": "fetch_pod_logs"}, {"role": "tool", "name": "other"}]
    )
