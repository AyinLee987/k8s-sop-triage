"""Replay three old and two residual patterns with a page budget and no treatment identifiers."""

from copy import deepcopy

import pytest
from test_business_refusal_owner import cohort

from experiments.business import refusal_followup as policy


def test_budget_changes_only_unresolved_controls():
    data = cohort()
    before = deepcopy(data)
    out = policy.compare(data)
    assert data == before
    assert out["by_extra_budget"] == [
        {"cases": 5, "correct": 3, "unknown": 2, "unsupported": 0, "reads": 14, "added": 0},
        {"cases": 5, "correct": 3, "unknown": 2, "unsupported": 0, "reads": 16, "added": 2},
        {"cases": 5, "correct": 4, "unknown": 1, "unsupported": 0, "reads": 18, "added": 4},
        {"cases": 5, "correct": 5, "unknown": 0, "unsupported": 0, "reads": 19, "added": 5},
    ]


@pytest.mark.parametrize("name", ["G011", "G110", "G111", "H110", "H111"])
def test_no_reissue_or_label_based_query_selection(name):
    block = cohort()["trials"][0]
    baseline = policy.previous._http(block[name])
    actions = policy._reader(block, name)
    pages = []

    def one_shot(key):
        assert key not in pages
        pages.append(key)
        return actions(key)

    result = policy.investigate(baseline, one_shot)
    assert pages == result["reads"]
    assert result["verdict"] == policy._EXPECTED[name]
    assert result["extra"] == {"H110": 2, "H111": 3}.get(name, 0)


@pytest.mark.parametrize(
    "missing", ["short_refusal", "short_other", "short_both", "slot", "release_background", "release_and_other"]
)
def test_absent_comparison_is_not_supplied_from_a_different_experiment(missing):
    name = "H111"
    block = cohort()["trials"][0]
    baseline = policy.previous._http(block[name])
    actions = policy._reader(block, name)
    result = policy.investigate(baseline, lambda key: None if key == missing else actions(key))
    assert result["verdict"] == "inconclusive" and result["reads"][-1] == missing


def test_reader_never_merges_a_shorter_refusal_with_the_release_step():
    block = cohort()["trials"][0]
    for arm in ("H110", "H111"):
        read = policy._reader(block, arm)
        assert read("release_background") == policy.previous._http(block["H0" + arm[2:]])
        assert read("release_and_other") == policy.previous._http(block["H010"])
        assert read("release_and_other")["rejected_ms"] == 246
    with pytest.raises(ValueError):
        policy._reader(block, "G111")("release_background")


@pytest.mark.parametrize("budget", [False, 4, -1, 0.0])
def test_invalid_budget_rejected_before_any_read(budget):
    with pytest.raises(ValueError):
        policy.investigate({}, lambda _: pytest.fail("unexpected read"), extra=budget)
