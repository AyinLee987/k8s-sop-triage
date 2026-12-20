"""Single-page decisions: needing another read and getting the right answer are separate."""

from itertools import product

import pytest

from scripts import log_window_handoffs as study


def test_full_factorial_and_submitted_utc_bounds():
    deck = study.assignment()
    assert deck.keys() == study._OBSERVED.keys()
    assert set(deck.values()) == set(product((False, True), repeat=3))
    for bounds, ids in study._OBSERVED.values():
        assert ids == tuple(sorted(set(ids)))
        if bounds:
            params = study.retry(bounds)
            assert study.lab._ms(params["start_time"]) <= -150
            assert study.lab._ms(params["end_time"]) >= 300
    for invalid in (("15", "19.001"), ("16", "16"), ("17", "15"), ("16.1234", "17")):
        with pytest.raises(ValueError):
            study.retry(invalid)


@pytest.mark.parametrize("direct", [True, False])
def test_correct_by_chance_is_not_verified(direct):
    gap = {"supports": False}
    actual = study._score(gap, None if direct else gap, study.lab._ONE, study.lab._ONE)
    assert actual["final_right"] == actual["reported_without_coverage"] == 1
    assert actual["recovered_coverage"] == actual["final_wrong"] == 0
    assert actual["extra_reads"] == int(not direct)


def test_do_not_equate_observed_repair_with_a_correct_report():
    fixed = study._score({"supports": False}, {"supports": True}, study.lab._ONE, study.lab._TWO)
    assert fixed["recovered_coverage"] == fixed["final_wrong"] == 1
    assert not fixed["final_right"] and not fixed["reported_without_coverage"]
    held = study._score({"supports": False}, None, None, study.lab._ONE)
    assert held["held"] == 1 and held["reported_without_coverage"] == held["final_wrong"] == 0


def test_first_handoffs_remain_frozen_when_a_followup_finds_an_extra_id():
    assert study.assignment()[8417] == (True, False, False)
    assert study._OBSERVED[8417] == (None, study.lab._ONE)
    assert study._OBSERVED[1763] == (("16.000", "18.000"), study.lab._TWO)
