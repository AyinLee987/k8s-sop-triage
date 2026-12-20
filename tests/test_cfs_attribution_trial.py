"""Evaluate local disposition choices without publishing transcript or reader text."""

import json
from collections import Counter
from itertools import cycle

import pytest

from scripts import cfs_attribution_trial as pilot


@pytest.fixture
def data():
    return json.loads(pilot._FILE.read_bytes())


def test_identical_observations_the_only_extra_is_a_pair_of_coordinates():
    first, follow = pilot.materials()
    pages = follow["tables"]
    extra = (
        follow["pointers"]
        .removeprefix(pages.removesuffix(pilot._FORMAT))
        .removesuffix("\n\n" + pilot._FORMAT)
    )
    assert extra.splitlines() == [
        "root_causes.1.evidence.1 的周期计数与发出 #33、归档 #33 正文第 6 行相符。参照 root_causes.1.alternatives。",
        "root_causes.2.evidence.1 的周期计数与发出 #33、归档 #33 正文第 11 行相符。参照 root_causes.2.alternatives。",
    ]
    assert follow["review"] == pilot._NEXT + "\n\n" + pilot._FORMAT
    assert "发出 #5，归档 #6" in pages
    for s in (first, *follow.values()):
        assert "-control-plane" not in s and "FL04" not in s
    for k in ("cartservice-id1", "frontend-id3"):
        assert k in first and k in pages


@pytest.mark.parametrize(
    "pattern", [("keep",), ("out", "hold"), ("hold", "out", "keep"), ("keep", "keep", "hold", "out")]
)
def test_balanced_assignments_within_initial_choices(pattern):
    start = dict(zip(pilot._IDS, cycle(pattern)))
    labels = pilot.assign(start)
    assert Counter(labels.values()) == dict.fromkeys(pilot._GROUPS, 3)
    assert labels == pilot.assign(dict(reversed(list(start.items()))))
    for v in pattern:
        per = Counter(labels[i] for i, a in start.items() if a == v)
        counts = [per[g] for g in pilot._GROUPS]
        assert max(counts) - min(counts) <= 1


def test_no_change_is_an_effect_estimate_with_no_first_round_misclassification_events(data):
    for summary in pilot.summarize(data).values():
        assert summary["people"] == 3
        assert summary["cart_hold_to_hold"] == summary["front_hold_to_hold"] == 3
        for n in ("first", "final"):
            assert summary[n + "_both_targets"] == summary[n + "_exclusive"] == summary[n + "_conflict"] == 0
    assert "reason" not in pilot._FILE.read_text()


def test_distinguish_caution_reinstatement_and_exclusion(data):
    rows = list(data["runs"].values())
    rows[0]["final"]["front"] = "keep"
    rows[1]["final"]["cart"] = "out"
    rows[2]["final"]["front"] = "out"
    totals = sum(map(Counter, pilot.summarize(data).values()), Counter())
    assert totals["final_both_targets"] == 1
    assert totals["cart_hold_to_out"] == totals["front_hold_to_out"] == 1
    assert totals["final_cart_hold"] == 8
    assert totals["front_hold_to_hold"] == 7


@pytest.mark.parametrize(
    "k,v",
    [
        ("exclusive", 0),
        ("conflict", None),
        ("cart", "decline"),
        ("front", True),
        ("answer_hash", "bad"),
        ("reason", "raw text"),
    ],
)
def test_reject_unapproved_fields_or_invalid_values(data, k, v):
    next(iter(data["runs"].values()))["first"][k] = v
    with pytest.raises(ValueError):
        pilot.summarize(data)


def test_no_unchecked_swap_between_groups(data):
    next(iter(data["runs"].values()))["follow"] = "0" * 64
    with pytest.raises(ValueError):
        pilot.summarize(data)
