"""Paired trigger positions, with permission errors kept visible to operations."""

from itertools import permutations

import pytest
from test_drift_failure_triggers import _error, _finding

from scripts import drift_trigger_pairs as pairs


def _deny(t, n):
    return {**_error(t, n), "layer": "body"}


def _bad(t, n, layer="body"):
    return {**_error(t, n), "layer": layer, "category": "columns" if layer == "body" else "log_unquoted"}


def test_mixed_batch_and_tied_reference_keep_all_non_denials_in_any_order():
    actions = [_finding(1, 1), _finding(1, 3, True), _finding(2, 4)]
    rows = [_bad(1, 1, "client"), _deny(1, 2), _bad(1, 3)]
    for errors in permutations(rows):
        r = pairs.compare(actions, errors, 3)
        assert [r[k]["exact"] for k in pairs._MODES] == [0, 0, 1, 1]
        assert r["all_to_separate"] == {"gained": 1}
        assert r["separate_to_skip"] == {"both": 1}
        assert r["review_opportunity"] == {"same": 1}
        assert all(r[k]["batches"] == 1 for k in pairs._MODES)


def test_earlier_denial_can_preempt_a_correct_outer_match():
    r = pairs.compare([_finding(2, 2)], [_deny(1, 1), _bad(2, 2, "client")], 3)
    assert r["outer_to_all"] == {"lost": 1}
    assert r["separate"]["first_empty"] == 1
    assert r["separate"]["batches"] == 2
    assert r["skip"]["batches"] == 1
    assert r["separate_to_skip"] == {"gained": 1}
    assert r["review_opportunity"] == {"same": 1}
    assert r["skip"]["first_reachable_at_handoff"] == 1


def test_body_can_help_but_an_extra_concurrent_error_can_also_hurt():
    r = pairs.compare([_finding(1, 1, True)], [_bad(1, 1)], 3)
    assert r["outer_to_all"] == {"gained": 1}
    r = pairs.compare([_finding(1, 1)], [_bad(1, 1, "client"), _bad(1, 2)], 3)
    assert r["outer_to_all"] == {"lost": 1}
    assert not r["skip"]["exact"]


def test_prior_trigger_cannot_see_the_current_draft_and_later_review_can_be_lost():
    issue = [_finding(2, 2)]
    early = [_bad(1, 1)]
    assert pairs.compare(issue, early, 6)["review_opportunity"] == {"already_unreachable": 1}
    errors = early + [_deny(2, 3), _deny(2, 4)]
    r = pairs.compare(issue, errors, 6)
    assert r["review_opportunity"] == {"lost": 1}
    assert r["all"]["batches"] == 2 and r["skip"]["batches"] == 1
    r = pairs.compare(issue, errors + [_bad(5, 5)], 6)
    assert r["review_opportunity"] == {"delayed": 1, "rounds_later_3": 1}
    assert not r["all"]["first_reachable_at_handoff"]
    assert r["skip"]["first_reachable_at_handoff"] == 1


def test_do_not_remove_a_verified_action_if_its_reply_was_a_denial():
    r = pairs.compare([_finding(1, 1)], [_deny(1, 1)], 2)
    assert r["all_to_separate"] == {"lost": 1}
    assert r["review_opportunity"] == {"lost": 1}


def test_no_issue_does_not_mean_an_empty_match_or_a_false_alarm():
    r = pairs.compare([{"issued": None}], [_deny(1, 1), _deny(1, 2)], 2)
    assert "review_opportunity" not in r and "all_to_separate" not in r
    assert r["separate"]["without_target_batches"] == 1
    assert r["all"]["without_target_with_trigger"] == 1
    assert not r["skip"]["without_target_with_trigger"]
    assert all(not r[k]["exact"] for k in pairs._MODES)
    assert not pairs.compare([], [], 2)["all"]["first_empty"]


@pytest.mark.parametrize(
    "errors", [[_deny(1, 2)] * 2, [{**_deny(1, 2), "visible_from": 3}], [{**_deny(1, 2), "layer": "?"}]]
)
def test_reject_inconsistent_input_even_if_filter_would_drop_it(errors):
    with pytest.raises(ValueError):
        pairs.compare([_finding(1, 1)], errors, 3)
