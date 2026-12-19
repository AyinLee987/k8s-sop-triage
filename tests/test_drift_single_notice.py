"""Check first-notice timing, ties and abstentions without any archived investigation."""

from itertools import permutations

import pytest
from test_drift_trigger_pairs import _bad, _deny

from scripts import drift_single_notice as single


def _p(t, i):
    return {"turn": t, "issued": i}


def test_an_earlier_denial_precedes_next_draft_regardless_of_visible_from():
    drafts = [_p(2, 2)]
    frozen = single.freeze(drafts, drafts, [_deny(1, 1)], 3)
    totals = single.score(frozen, drafts, drafts, 3)
    assert frozen["combined"] == single.Notice(1, frozenset({1}), "reply")
    assert frozen["combined_skip_denied"] == single.Notice(2, frozenset({2}), "draft")
    assert totals["combined"]["earlier"] == totals["combined_skip_denied"]["exact_before_dispatch"] == 1
    assert totals["draft_to_combined"]["lost"] == totals["combined_to_combined_skip_denied"]["gained"] == 1


def test_draft_cannot_be_updated_to_take_credit_for_a_concurrent_later_receipt():
    earlier = _p(1, 2)
    frozen = single.freeze([earlier], [earlier], [_bad(1, 1)], 2)
    targets = [earlier, _p(1, 1)]
    totals = single.score(frozen, targets, [earlier], 2)
    assert totals["combined"]["partial"] == totals["errors"]["partial"] == 1
    assert totals["combined_wait"]["exact"] == 1
    assert totals["combined_wait"]["exact_before_dispatch"] == 0
    assert totals["combined_to_combined_wait"]["gained"] == 1
    assert totals["cohort"]["with_metadata"] == 1


def test_waiting_can_also_add_an_unrelated_denial_to_the_first_batch():
    early = [_p(1, 1)]
    frozen = single.freeze(early, [], [_deny(1, 2)], 2)
    totals = single.score(frozen, early, [], 2)
    assert totals["combined"]["exact_without_metadata"] == 1
    assert totals["combined_wait"]["different"] == 1
    assert totals["combined_to_combined_wait"] == {"lost": 1}


def test_all_simultaneous_drafts_survive_overlap_and_reordered_replies():
    draft = [_p(1, 1), _p(1, 2)]
    errors = [_bad(1, 1), _bad(1, 2, "client"), _bad(2, 3)]
    for order in permutations(errors):
        frozen = single.freeze(draft, draft[:1], order, 3)
        assert frozen["combined"].issued == frozen["errors"].issued == {1, 2}
        assert frozen["outer"].issued == {2}
        assert frozen["metadata_errors"].issued == {1}
        totals = single.score(frozen, draft, draft[:1], 3)
        assert totals["metadata_errors"]["partial"] == totals["errors_to_metadata_errors"]["lost"] == 1


def test_unverified_and_terminal_only_investigations_stay_outside_the_reference():
    empty = single.freeze([], [], [_deny(2, 5)], 3)
    totals = single.score(empty, [{"turn": 3, "issued": None}], [], 3)
    assert totals["cohort"]["with_target"] == 0
    assert totals["combined"]["sent"] == totals["combined"]["outside"] == 1
    assert totals["combined_skip_denied"]["outside_quiet"] == 1
    assert "draft_to_combined" not in totals


def test_an_early_problem_without_a_tool_error_and_a_later_draft_only_finding():
    late = [_p(2, 2)]
    notices = single.freeze(late, [], [], 3)
    totals = single.score(notices, [_p(1, 1), *late], [], 3)
    assert totals["errors"]["silent"] == totals["draft"]["later"] == 1


@pytest.mark.parametrize(
    "drafts,errors",
    [
        ([_p(1, 1)], [_bad(2, 1)]),
        ([_p(3, 5)], []),
        ([_p(True, 1)], []),
        ([_p(1, False)], []),
        ([], [_deny(1, 1), _bad(1, 1)]),
        ([], [{**_bad(1, 1), "visible_from": 3}]),
        ([], [{**_bad(1, 1), "layer": "other"}]),
    ],
)
def test_corrupt_arrival_or_conflicting_identity_is_never_scored(drafts, errors):
    with pytest.raises(ValueError, match="unverified"):
        single.freeze(drafts, [], errors, 3)
