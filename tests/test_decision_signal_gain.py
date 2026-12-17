"""Associate a notice with its own receipt, not a neighbouring call in a batch."""

from copy import deepcopy
from itertools import product

import pytest
from test_decision_monitor_value import _rows

from scripts import decision_signal_gain as lab


def note(turn, width=0, notices=(), replies=(), candidate=None, offset=0, **options):
    return {
        "state": "tools" if width else "answer",
        "requests": width,
        "turn": turn,
        "notices": [{"position": p, "issued": offset + p} for p in notices],
        "reply_issues": [{"issued": n} for n in replies],
        "candidate": {"state": "candidate", "position": candidate} if candidate else None,
        **options,
    }


def test_siblings_reverse_order_and_issued_offset():
    for p, q in product((1, 2, 3), repeat=2):
        data = [note(1, 2), note(2, 3, notices=[p], candidate=p, offset=2), note(3, replies=[q + 2, 2, 1])]
        saved = deepcopy(data)
        seen = lab._observe(iter(data))
        assert saved == data
        assert seen["first"] == {
            "dispatch": 2,
            "receipt": 3,
            "same_call": 3 if q == p else None,
            "context": None,
            "any": 2,
        }


@pytest.mark.parametrize("key", lab._CONTEXT)
def test_context_checks_are_separate_and_do_not_print_text(key):
    data = [note(1, 2), note(2, **{key: {"text": "private data"}})]
    seen = lab._observe(data)
    assert seen["first"]["context"] == seen["first"]["any"] == 2
    assert "private" not in repr(seen)
    assert all(seen["first"][k] is None for k in ("same_call", "dispatch", "receipt"))


def test_only_extra_investigations_count_and_stop_time_can_be_later():
    rows, labels = _rows(["TF", "F", ""])
    for row, notes in zip(
        rows.values(),
        [
            [note(1, 1, [1]), note(2, replies=[1])],
            [note(1, 2, candidate=2), note(2, 1, replies=[2]), note(3)],
            [note(1, 1), note(2, replies=[1], cart_gap=True)],
        ],
        strict=True,
    ):
        row.update(lab._observe(notes))
    saved = deepcopy(rows)
    data = lab.summarize(rows, labels)
    assert rows == saved and data["decisions"] == 7
    assert data["base"]["failed"] == 1 and data["outside"]["passed"] == 1
    summaries = data["profiles"]
    assert summaries["any"]["added"]["runs"] == 2 and summaries["any"]["added"]["failed"] == 1
    assert summaries["receipt"]["all"]["runs"] == 3 and summaries["receipt"]["added_before_answer"]["runs"] == 1
    assert (
        summaries["context"]["added"]["runs"] == 1 and not summaries["context"]["added_before_answer"]["runs"]
    )
    assert summaries["same_call"]["added"]["runs"] == summaries["same_call"]["added"]["failed"] == 1
    assert "q0-r1" not in repr(data)


@pytest.mark.parametrize(
    "notes",
    [
        [],
        [note(1, 1)],
        [note(2)],
        [note(1), note(2)],
        [note(1, 1, replies=[1]), note(2)],
        [note(1, 2), note(2, replies=[True])],
        [note(1, 2), note(2, replies=[3])],
        [note(1, 1, candidate=2), note(2)],
        [note(1, notices=[1])],
    ],
)
def test_orphan_and_non_causal_positions_are_invalid(notes):
    with pytest.raises(ValueError):
        lab._observe(notes)


def test_declared_number_must_agree_with_batch_offset():
    initial = note(1, 3)
    next_turn = note(2, 2, notices=[1])
    next_turn["notices"][0]["issued"] = 3
    with pytest.raises(ValueError):
        lab._observe([initial, next_turn, note(3)])
