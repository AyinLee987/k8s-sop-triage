"""Score changes against what each reader could see in that round."""

import pytest
from test_log_revision import _rows

from experiments.log_sample import revision as lab
from experiments.log_sample import revision_score as score


@pytest.mark.parametrize("reply", [True, False, "1", 1.0, [1], None, {"row": 1}, [1, True], [True, 2], [2, 1]])
def test_wrong_types_and_reversed_pairs_never_witness_a_claim(reply):
    assert not score._judge(reply, {1, 2}, True)
    assert not score._judge(reply, {(1, 2)}, True)
    assert not score._peak(reply, (1, 2))


def test_threshold_and_checkout_rules_and_pair_order():
    rows = _rows(11)
    for i in (0, 1, 2):
        rows[i].update({lab.METHOD: "POST", lab.PATH: "/cart/checkout"})
    rows[0][lab.MS] = 180
    rows[1][lab.STATUS] = 500
    rows[2][lab.MS] = 180
    rows[2][lab.STATUS] = 400
    rows[6][lab.MS] = 180
    rows[5].update({lab.ID: rows[1][lab.ID], lab.EVENT: "request error"})
    rows[7][lab.EVENT] = "request error"
    groups, peak = score._evidence(rows, range(11))
    assert groups == ({2}, {1}, {2}, {7}, {(2, 6)})
    assert peak == (1, 180)
    assert score._judge([2, 6], groups[-1], False)
    assert not score._judge([2, 8], groups[-1], False)
    assert score._evidence(rows, [1, 7])[0][-1] == set()


def test_two_corrected_items_one_regression_and_real_new_evidence():
    rows = _rows(11)
    rows[0][lab.STATUS] = 500
    rows[9][lab.MS] = 190
    first = ["U", True, "U", 10, "N", [10, 90], "P"]
    second = [1, "N", "U", 10, "N", [10, 190]]
    counts, peaks, cases = score._measure(rows, first, second, False)
    assert counts["fixed"] == 2 and counts["lost"] == 1 and counts["both"] == 2
    assert counts["premature_no_first"] == 1 and counts["premature_no_final"] == 0
    assert counts["unknown_to_cited"] == 1 and counts["unknown_to_absent"] == 0
    assert peaks["fixed"] == 1
    assert cases == {"failed": True}


def test_more_evidence_can_change_a_peak_without_correcting_an_error():
    rows = _rows(31)
    rows[0][lab.MS] = 501
    first = ["U", "U", "U", 30, "U", [31, 300], "T"]
    second = ["U", "U", "U", 30, "U", [1, 501]]
    counts, peaks, cases = score._measure(rows, first, second, False)
    assert counts["both"] == 5
    assert peaks["changed_visible"] == peaks["both"] == 1
    assert peaks["first_global"] == 0 and peaks["final_global"] == 1
    assert not cases


def test_declining_second_screen_does_not_make_a_negative_conclusion_possible():
    rows = _rows(30)
    first = ["U", "U", "U", 30, "U", [30, 290], "X"]
    counts, peaks, cases = score._measure(rows, first, ["N", "N", "N", 30, "N", [30, 290]], True)
    assert counts["lost"] == counts["premature_no_final"] == 4
    assert counts["whole"] == counts["extra"] == counts["bytes"] == 0
    assert not cases
    assert peaks["both"] == 1


@pytest.mark.parametrize("reply", [None, [], "U", {}, ["U"] * 5, [None] * 7])
def test_missing_or_malformed_second_round_gets_no_credit(reply):
    rows = _rows(24)
    counts, peaks, _ = score._measure(rows, ["U", "U", "U", 24, "U", [24, 230], "P"], reply, False)
    assert counts["lost"] == 5 and peaks["lost"] == 1
