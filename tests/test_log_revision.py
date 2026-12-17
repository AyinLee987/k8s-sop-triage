"""Public synthetic inputs for two-stage replay with a fixed information budget."""

import json

import pytest

from experiments.log_sample import revision as lab


def _rows(n=44):
    return [
        {
            lab.ID: f"Q{i + 100}",
            lab.PATH: "/" if i != 8 else "/cart",
            lab.METHOD: "GET",
            lab.EVENT: "request complete",
            lab.MS: i * 10,
            lab.STATUS: 200,
        }
        for i in range(n)
    ]


@pytest.mark.parametrize("n", [11, 12, 29, 30, 31, 135])
@pytest.mark.parametrize("pref", list(lab.CHOICES))
@pytest.mark.parametrize("reserve", [False, True])
def test_page_is_bounded_new_sorted_and_never_disregards_abstention(n, pref, reserve):
    rows = _rows(n)
    chosen = lab.pick(rows, pref, reserve)
    assert tuple(sorted(set(chosen))) == chosen
    assert set(chosen) <= set(range(n - 10))
    assert len(chosen) == (0 if pref == "X" else min(n - 10, 20))
    text = lab._display(rows, chosen)
    assert len(text.encode()) <= 4096
    assert [json.loads(line)[0] for line in text.splitlines()] == [i + 1 for i in chosen]


def test_route_reservation_costs_slots_and_does_not_duplicate_an_already_visible_extreme():
    rows = _rows()
    assert lab.pick(rows, "P", False) == tuple(range(14, 34))
    assert lab.pick(rows, "P", True) == (0, 8, *range(16, 34))
    rows[6][lab.STATUS] = 500
    assert 6 in lab.pick(rows, "P", True)


@pytest.mark.parametrize("pref", ["", "PD", "p", "!", None, {}, 1])
def test_no_answer_text_can_be_turned_into_a_query(pref):
    with pytest.raises(ValueError):
        lab.pick(_rows(), pref, False)


def test_same_page_opposite_assignment_identical_first_instructions_and_no_feedback():
    rows = [_rows(40 + i) for i in range(21)]
    for number in (1, 2, 3):
        left, right = (lab.book(rows, n) for n in (number, number + 3))
        assert lab.sheet(left) == lab.sheet(right)
        for label in left:
            assert left[label][0] is right[label][0] and left[label][1] is not right[label][1]
        answers = {label: ["noisy draft"] * 6 + ["P"] for label in left}
        second = lab.sheet(left, answers)
        assert "noisy draft" not in second and second != lab.sheet(right, answers)
        answers.pop("A")
        with pytest.raises(ValueError):
            lab.sheet(left, answers)


def test_key_material_is_absent_and_shown_content_is_fixed():
    rows = [_rows() for _ in range(21)]
    sig = lab.digest(rows)
    rows[0][-1]["private"] = "private data"
    assert lab.digest(rows) == sig
    rows[0][-1][lab.STATUS] = 599
    assert lab.digest(rows) != sig


def test_charge_labels_and_lf_and_stop_before_an_oversized_line(monkeypatch):
    rows = _rows()
    size = len(lab._display(rows, [32, 33]).encode())
    for limit, expected in [(0, ()), (size - 1, (33,)), (size, (32, 33))]:
        monkeypatch.setattr(lab, "CAP", limit)
        assert lab.pick(rows, "P", False) == expected
