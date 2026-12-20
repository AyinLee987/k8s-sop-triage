"""Count pairs, actions and investigations separately. No history fixtures."""

import json

import pytest

from scripts.drift_joint_candidates import candidates


def draft(n, kind="metadata_path", turn=1, **changes):
    return {"issued": n, "kind": kind, "turn": turn, "verified_by": "draft", "verified_from": turn, **changes}


def requests(n):
    return {i: ("private-tool", "private-arguments-" + str(i)) for i in range(1, n + 1)}


def test_parallel_triple_counts_once_and_has_three_unordered_pairs():
    actions = [draft(1), draft(2), draft(3, "literal_log_time")]
    counts, kinds = candidates(actions, requests(3))
    assert counts["eligible_histories"] == 1
    assert counts["eligible_actions"] == counts["eligible_pairs"] == 3
    assert counts["repeated_kind"] == counts["different_kinds"] == 1
    assert counts["multiple_turns"] == 0
    assert kinds == {"metadata_path + metadata_path": 1, "literal_log_time + metadata_path": 2}
    assert candidates(actions[::-1], requests(3)) == (counts, kinds)
    assert "private" not in json.dumps([counts, kinds])


@pytest.mark.parametrize(
    "edits", [{"prior": [1]}, {"verified_by": "reply"}, {"verified_from": 2}, {"turn": 2}]
)
def test_ineligible_does_not_delete_the_other_actions(edits):
    counts, _ = candidates([draft(1), draft(2, **edits), draft(3)], requests(3))
    assert counts["actions"] == 3 and counts["eligible_pairs"] == 1 and counts["eligible_actions"] == 2


def test_repeated_request_and_terminal_are_retained_but_never_paired():
    req = requests(1)
    req[2] = req[1]
    counts, kinds = candidates([draft(1), draft(2), draft(None, "median_conflict", turn=3)], req)
    assert counts["actions"] == 3 and counts["tools"] == 2
    assert counts["multiple_tool_turns"] == counts["eligible_pairs"] == 0
    assert counts["repeated_request"] == counts["parallel"] == counts["multiple_turns"] == 1
    assert not kinds
    assert not candidates([], {})[0]["flagged"]


def test_reject_repeated_counting_of_the_same_position():
    with pytest.raises(ValueError):
        candidates([draft(1), draft(1)], requests(1))
