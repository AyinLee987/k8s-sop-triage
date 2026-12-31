"""Invented registration queues only."""

import json
from copy import deepcopy
from fractions import Fraction

import pytest

from scripts.code_review_score import score


def _tickets(*lines):
    """Each line specifies actual service, initial pick, emitter. Dash is unmapped."""
    pages, replies, labels = {}, {}, {}
    for i, (target, pick, raw) in enumerate(lines):
        k = f"k{i}"
        pages[k] = {
            "eligible": True,
            "metrics": [["a_cpu", 10], ["a-db_mem", 10], ["b_latency", 9]],
            "trace": [[raw, "op", [10], [10], 2]],
            "emitter": None if raw == "-" else raw,
        }
        replies[k] = {"service": pick, "dispatch": "hold", "sha": "unused"}
        labels[k] = {"service": target, "fault": "synthetic"}
    return list("abc"), pages, replies, labels


def _positive():
    return _tickets("aaa", "aaa", "bbb", "ccc", "aba", "aba", "bcb", "bcb", "cbc")


def _exact(record):
    return Fraction(record["numerator"], record["denominator"])


def test_main_and_removal_recount_the_queue_with_different_minimum_budgets():
    args = _positive()
    original = deepcopy(args)
    out = score(*args)
    assert args == original and "unused" not in json.dumps(out)
    assert json.loads(json.dumps(out)) == out
    assert out["passed"] and set(out["removed"]) == {"a"}
    row = out["hold"]
    assert row["n"] == 9 and row["k"] == 5
    assert row["slots"] == {"b": 3, "c": 2}
    assert row["caught_services"] == {"a": 2, "b": 2, "c": 1}
    assert row["primary"]["gain"] == row["primary"]["caught"]
    assert _exact(row["random"]) == Fraction(25, 9)
    assert _exact(row["stratified"]) == Fraction(9, 4) + Fraction(4, 3)
    assert row["gap"]["caught"] == ["k4"]
    reduced = out["removed"]["a"]
    assert reduced["strict"] and reduced["k"] == 3 and reduced["n"] == 5
    assert reduced["gap"]["selected"] == ["k2", "k3", "k6"]
    assert _exact(reduced["random"]) == Fraction(9, 5)
    assert _exact(reduced["stratified"]) == Fraction(1, 2) + Fraction(4, 3)


def test_every_tied_mode_is_dropped_separately_and_group_random_ties_fail():
    args = _tickets("aba", "aba", "aba", "aaa", "bcb", "bcb", "bbb", "bbb")
    out = score(*args)
    assert set(out["removed"]) == {"a", "b"}
    assert out["hold"]["strict"]
    assert not out["removed"]["a"]["checks"]["stratified"]
    assert not out["gate"]["robust"] and not out["passed"]


def test_gap_skips_same_service_and_support_backfills_on_the_first_row_only():
    args = _positive()
    pages = args[1]
    pages["k3"]["metrics"][-1][1] = 9.9
    pages["k4"]["trace"][0][2] = [9]
    pages["k4"]["trace"].append(["a", "second", [100], [100], 1])
    pages["k6"]["trace"][0][3] = None
    row = score(args[0], dict(reversed(pages.items())), *args[2:])["hold"]
    assert row["gap"]["selected"] == ["k3", "k0", "k1", "k2", "k4"]
    assert row["supported_first"] == ["k5", "k7", "k8"]
    assert row["supported"]["selected"] == ["k5", "k7", "k8", "k3", "k0"]
    assert row["supported"]["missed"] == ["k4", "k6"]
    assert row["supported"]["disturbed_correct"] == ["k0", "k3"]


def test_missing_truth_candidates_and_unmapped_leaders_still_take_space():
    args = _tickets("zab", "aab", "ab-", "abc", "bcb", "bca", "aaa", "aca")
    pages, replies = args[1:3]
    replies["k5"]["dispatch"] = "send"
    replies["k6"] = None
    pages["k7"]["eligible"] = False
    del replies["k7"]
    out = score(*args)
    assert (out["n"], out["eligible"], out["valid"]) == (8, 7, 6)
    assert out["insufficient"] == ["k7"] and out["missing"] == ["k6"]
    assert out["outside"] == ["k0"] and out["send"]["wrong"] == ["k5"]
    row = out["hold"]
    assert row["n"] == 5 and row["k"] == 4 and row["unmapped"] == ["k2"]
    assert row["selectable_wrong"] == ["k2", "k3", "k4"]
    assert _exact(row["random"]) == Fraction(12, 5)
    main = row["primary"]
    assert main["caught"] == ["k3", "k4"] and main["missed"] == ["k2"]
    assert main["false_positive"] == ["k0", "k1"]
    assert main["disturbed_correct"] == main["loss"] == ["k1"]
    assert main["gain"] == ["k4"] and main["still_wrong"] == ["k0", "k3"]


@pytest.mark.parametrize("lines", [(), ("aaa",), ("aba", "bcb")])
def test_no_useful_priority_if_no_slots_or_entire_queue_selected(lines):
    out = score(*_tickets(*lines))
    assert not out["passed"] and not out["hold"]["strict"]
    assert all(not row["strict"] for row in out["removed"].values())


def test_reject_wrong_eligibility_and_out_of_range_choice():
    args = _positive()
    args[2]["k0"]["service"] = "outside"
    with pytest.raises(ValueError):
        score(*args)
    del args[2]["k0"]
    with pytest.raises(ValueError):
        score(*args)
