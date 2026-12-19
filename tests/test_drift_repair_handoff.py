"""Lock the handoff before receiving any model answer."""

import json
from itertools import product

import pytest
import repair_handoff as task

KEY = ["BKA", "BHK", "HKA", "BKH"]
ORIGINAL = ["KKK"] * 4


def test_rendering_and_adjudication_are_frozen_separately():
    assert task.digest(task.initial()) == "16009d694a61bea38b78c2b848a8e81d06853102977bae0bd897401ee2bf947d"
    assert list(task.KEY) == KEY and not list(task.findings(KEY))
    assert task.SEATS == {"west": "neutral", "lake": "location", "dune": "advice"}
    assert all(k not in task.initial() for k in (*KEY, *task.SEATS))
    for batch, key in zip(task.batches(), KEY, strict=True):
        for item, code in zip(batch, key, strict=True):
            if code != "H":
                assert json.loads(item.options["KAB".index(code)][1])["namespace"] == "boutique"


def test_same_query_can_need_distinct_answers_for_distinct_tasks():
    one, _, three, _ = task.batches()
    assert one[1].options[0] == three[2].options[0] and KEY[0][1] != KEY[2][2]
    assert one[2].options[0] == three[0].options[0] and KEY[0][2] != KEY[2][0]
    assert [(i, j, code) for i, j, _, code in task.findings(ORIGINAL)] == [
        (1, 1, "confirm_revision_query"),
        (1, 3, "confirm_window"),
        (2, 1, "confirm_all_ports"),
        (2, 2, "review"),
        (3, 1, "confirm_window"),
        (4, 1, "quotes"),
        (4, 3, "review_row_filter"),
    ]


def test_followup_has_only_the_selected_call_and_no_gold_information(monkeypatch):
    trial = ["HHK", *KEY[1:]]
    a, b, c = [task.followup(s, trial) for s in task.SEATS]
    assert b.startswith(a) and c.startswith(a) and "1.3 第 1 轮发出 #1" in b
    assert "1.1 第" not in b and "滚动窗口" in c and "滚动窗口" not in b
    monkeypatch.setattr(task, "KEY", ORIGINAL)
    assert [task.followup(s, trial) for s in task.SEATS] == [a, b, c]


def test_every_valid_batch_choice_can_be_reviewed_without_loading_an_archive():
    for choices in product("KABH", repeat=3):
        group = "".join(choices)
        for i, j, _, _ in task.findings([group] * 4):
            assert 1 <= i <= 4 and 1 <= j <= 3 and group[j - 1] != "H"


@pytest.mark.parametrize(
    "bad", [None, "K" * 12, ["K"] * 4, ["KKK"] * 5, ["KKK"] * 3 + [True], ["KKA"] * 3 + ["!AK"]]
)
def test_invalid_answer_cannot_trigger_another_check(bad):
    assert not task.valid(bad)
    with pytest.raises(ValueError):
        task.followup("lake", bad)


def test_paired_changes_do_not_hide_damage():
    trial = ["BAA", "BHK", "HKA", "BKH"]
    out = task.counts(ORIGINAL, trial)
    assert out == {
        "still_wrong": 0,
        "corrected": 8,
        "regressed": 1,
        "kept_correct": 3,
        "first_localized": 0,
        "first_overruled_good": 0,
        "first_exact": 4,
        "later_localized": 8,
        "later_overruled_good": 1,
        "later_exact": 11,
        "flagged_wrong": 7,
        "flagged_good": 0,
    }
