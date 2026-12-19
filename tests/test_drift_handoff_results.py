"""Reconcile the two rounds with the frozen inputs. No new attempts or model calls."""

import json
from pathlib import Path

import repair_handoff as task


def test_all_three_saved_pairs_have_the_original_prompts_and_no_second_round_warning():
    record = json.loads(
        Path(__file__).with_name("fixtures").joinpath("repair_handoff_answers.json").read_bytes()
    )
    assert record["frozen"] == "a7600a36" and record["initial_sha256"] == task.digest(task.initial())
    assert record["responses"].keys() == task.SEATS.keys()
    for seat, answers in record["responses"].items():
        first, later = answers["first"], answers["later"]
        assert task.digest(task.followup(seat, first)) == answers["review_sha256"]
        stats = task.counts(first, later)
        assert stats["kept_correct"] == 12
        assert stats["corrected"] == stats["regressed"] == stats["still_wrong"] == 0
        assert stats["first_localized"] == stats["later_localized"] == 8
        assert stats["first_overruled_good"] == stats["later_overruled_good"] == 0
        assert not list(task.findings(first))
    assert record["responses"]["lake"]["review_sha256"] == record["responses"]["dune"]["review_sha256"]
