"""The named read desk is independent of the combined reader, including a failed prior read."""

from itertools import product

import holmes_log_actions as lab
import pytest
from holmes_log_action_scores import grade, parse, support


def test_compatibility_oracle_is_independent_of_unseen_hits():
    assert len(lab.assignment()) == 16
    assert set(lab.assignment().values()) == set(product(range(8), (True, False)))
    for arm, action, expected in [
        (False, "-", "UUUUUUYU"),
        (True, "-", "NUNNUUYU"),
        (False, "P", "N U U N U N Y U"),
        (False, "C", "U U N U U N Y U"),
        (True, "P", "N U N N U N Y U"),
        (True, "C", "N U N N U N Y U"),
        (False, "B", "N Y N N Y N Y U"),
        (True, "B", "N Y N N Y N Y U"),
    ]:
        assert "".join(support(i, arm, action) for i in range(8)) == expected.replace(" ", "")


def test_lucky_guess_is_unsupported_and_an_appropriate_hold_is_not_a_correction():
    guessed = grade(0, False, "N -", "N -", "N")
    assert guessed["draft_unsupported"] and guessed["unsupported_final"] and not guessed["correct_final"]
    changed = grade(2, True, "U B", "N -", "N")
    assert changed["new_information"] and changed["proven_final"] and not changed["fixed"]
    missed = grade(4, True, "U B", "Y -", "Y")
    assert missed["worse"] and missed["unsupported_final"] and not missed["proven_final"]
    assert grade(7, True, "U P", "U P", "U")["held"]


@pytest.mark.parametrize("bad", ["Y", "U C C", "Y P.", "N - and", "N X", "y c", None])
def test_no_lenient_translation(bad):
    with pytest.raises(ValueError):
        parse(bad)
