import json

import pytest

from scripts.skip_review_random import matched


def test_nonmonotonic_reviews_and_fixed_ineligible_site():
    keep = {k: k in "bce" for k in "abcde"}
    review = {k: k in "ade" for k in "abcde"}
    result = matched(set("abcd"), set("ad"), set("abe"), keep, review)
    assert json.loads(json.dumps(result)) == {
        "total": 4,
        "at_least": 1,
        "fraction": 0.25,
        "observed": 5,
        "mean": 3.0,
        "better": True,
        "histogram": {"1": 1, "3": 2, "5": 1},
    }
    tie = matched(set("abcd"), set("ac"), set("ab"), keep, review)
    assert tie["at_least"] == 3 and not tie["better"]


def test_unique_allocation_even_when_budget_below_eligible():
    keep = {"a": True, "b": False}
    result = matched({"a", "b"}, {"a"}, {"a"}, keep, {"a": False, "b": True})
    assert result["total"] == result["at_least"] == 1
    assert result["observed"] == result["mean"] == 0
    assert not result["better"]


def test_no_tcp_and_repeated_outcomes_count_each_combination():
    keep = dict.fromkeys("abcd", False)
    result = matched(set(keep), set("ab"), set(), keep, {**keep, "c": True})
    assert result["histogram"] == {"0": 3, "1": 3}
    assert result["at_least"] == 6 and result["mean"] == 0.5
    assert not result["better"]


def test_no_eligible_sites_keeps_baseline():
    keep = {"a": True, "b": False}
    result = matched(set(), set(), {"a"}, keep, keep)
    assert result["histogram"] == {"1": 1}
    assert result["fraction"] == 1 and not result["better"]


def test_ineligible_site_cannot_change_or_be_selected():
    keep = {"a": False}
    with pytest.raises(ValueError):
        matched(set(), set(), set(), keep, {"a": True})
    with pytest.raises(ValueError):
        matched(set(), {"a"}, set(), keep, keep)
