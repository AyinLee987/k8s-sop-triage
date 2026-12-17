"""Compare intact pre-dispatch opportunities with a separate final answer on the original path."""

from itertools import accumulate, product

import pytest
from test_decision_coverage import _screen

from scripts import decision_opportunities as lab


def _row(widths, turn, *, answer=False):
    row = _screen(None, 0)
    row.update(through=tuple(accumulate(widths)), turns=len(widths) + 1)
    for key in lab._PROFILES:
        row["first"][key] = turn
        row["alerts"][key] = int(bool(turn))
    if answer:
        row["first"]["answer_preview"] = row["turns"]
        row["alerts"]["answer_preview"] = 1
    return row


def _prepare(*rows):
    screens = {f"FL01-r{i}.json": row for i, row in enumerate(rows, 1)}
    lab._prepare(screens)
    return screens


@pytest.mark.parametrize("lengths", list(product(range(4), repeat=3)))
def test_whole_batches_never_exceed_the_minimum_number_of_calls(lengths):
    batches = [([2, 1, 4][:a]) for a in lengths]
    rows = [_row(b, 1 if b else None) for b in batches]
    _prepare(*rows)
    for row, batch in zip(rows, batches, strict=True):
        assert row["caps"]["turns"] == row["caps"]["calls"] == row["caps"]["equal_batches"] == min(lengths)
        for key in lab._PROFILES:
            assert row["hits"][key]["both"] is bool(min(lengths))
            assert row["hits"][key]["full"] is bool(batch)


def test_two_different_siblings_can_determine_the_minimum_turns_and_calls():
    a = _row([2, 4], 2)
    b = _row([1, 1, 1], 2, answer=True)
    c = _row([1, 1, 3, 1], 3)
    rows = _prepare(a, b, c)
    assert a["caps"] == {"full": 2, "turns": 2, "calls": 1, "both": 1, "equal_batches": 1}
    assert b["caps"] == {"full": 3, "turns": 2, "calls": 3, "both": 2, "equal_batches": 1}
    assert c["caps"] == {"full": 4, "turns": 2, "calls": 2, "both": 2, "equal_batches": 1}
    labels = {k: {"passed": r is a} for k, r in rows.items()}
    data = lab.summarize(rows, labels)
    assert data["answer"] == {"runs": 1, "failed": 1}
    assert data["budgets"]["equal_batches"] == {"batches": 3, "calls": 4}
    assert data["budgets"]["both"] == {"batches": 5, "calls": 6}
    for profile in data["profiles"].values():
        assert profile["full"] == {"runs": 3, "failed": 2, "also_answer": 1}
        assert profile["both"] == {"runs": 1, "failed": 1, "also_answer": 1}
        assert profile["equal_batches"] == {"runs": 0, "failed": 0, "also_answer": 0}
    assert "FL01" not in lab.render(data) + repr(data)


def test_overlarge_first_batch_can_leave_no_equal_opportunities_or_false_final_hits():
    rows = [_row([6], 1), _row([2], None, answer=True), _row([1, 1], 3)]
    _prepare(*rows)
    assert not rows[0]["caps"]["calls"]
    for row in rows:
        assert row["caps"]["equal_batches"] == 0
        assert not row["hits"]["observer"]["both"]
    assert not rows[2]["hits"]["observer"]["full"]
    assert rows[1]["answer"]


@pytest.mark.parametrize("bad", [(0,), (True,), (2, 1), (1, 1), (-2,), (1, 3.0)])
def test_counts_must_be_strictly_increasing(bad):
    a = _row([1] * len(bad), None)
    a["through"] = bad
    with pytest.raises(ValueError):
        _prepare(a, _row([], None), _row([], None))


def test_all_joint_limits_are_frozen_before_opening_any_grade(monkeypatch):
    rows = {f"FL01-r{i}.json": _row([i, 2], 2) for i in range(1, 4)}
    monkeypatch.setattr(lab.dispatch_coverage, "_screens", lambda _: (rows, {}))

    def checked(frozen, digests, *, verify_snapshot):
        assert verify_snapshot and not digests
        assert all(row["caps"]["equal_batches"] == 1 for row in frozen.values())
        assert all(not row["hits"]["observer"]["equal_batches"] for row in frozen.values())
        return {key: {"passed": False} for key in frozen}, {}

    monkeypatch.setattr(lab.review_queue_audit, "checked_grades", checked)
    assert lab.collect()["runs"] == 3
