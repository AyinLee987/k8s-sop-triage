"""Check the paired first-contact handoffs without treating ambiguity as error."""

import pytest

from scripts import slow_early_outcomes as score


def test_all_pairs_have_one_table_and_one_decision_per_arm():
    outcomes = score.run()
    plain, guide = outcomes["ordinary"], outcomes["explanation"]
    assert plain["sessions"] == guide["sessions"] == 4
    assert plain["cells"] == guide["cells"] == 24
    assert plain["unique_correct_cells"] == 8 and guide["unique_correct_cells"] == 24
    assert plain["complete_table"] == 0 and guide["complete_table"] == 4
    assert plain["dual_table"] == 3 and plain["reserved_primary"] == 1
    assert plain["complete_decision"] == 0 and guide["complete_decision"] == 4
    assert plain["undecided"] == plain["direction_only"] == 2
    assert plain["incorrect"] == guide["incorrect"] == 0
    assert outcomes["paired"] == {"complete_table_gain": 4, "complete_decision_gain": 4}


@pytest.mark.parametrize("label", ["C1", "D1"])
def test_equal_directions_do_not_validate_the_counts(label):
    outcome = score._check(label, score.answers()[label])
    assert outcome["direction_only"] == 1
    assert not outcome["complete_decision"] and not outcome["undecided"]


@pytest.mark.parametrize(
    "label,turn,old,new",
    [
        ("A1", 0, "#5", "#3"),
        ("D2", 0, "120", "144"),
        ("B2", 0, "Matched 8，Display 7", "Matched 7，Display 8"),
        ("C1", 1, "12 | 240", "10 | 200"),
        ("C2", 1, "10 / 200", "12 / 240"),
        ("B1", 1, "完成总数 200", "完成总数 240"),
    ],
)
def test_substituting_numbers_sources_or_order_is_rejected(label, turn, old, new):
    rounds = score.answers()[label]
    assert old in rounds[turn]
    rounds[turn] = rounds[turn].replace(old, new, 1)
    with pytest.raises(ValueError):
        score._check(label, rounds)


def test_whole_answer_labels_do_not_apply_to_changed_wording(monkeypatch, tmp_path):
    changed = tmp_path / "answers.json"
    original = score.FILE.read_text(encoding="utf8")
    changed.write_text(original.replace("无法确定", "确定"), encoding="utf8")
    monkeypatch.setattr(score, "FILE", changed)
    with pytest.raises(ValueError):
        score.run()
