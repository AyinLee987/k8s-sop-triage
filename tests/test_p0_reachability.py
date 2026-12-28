"""Synthetic branch and observability checks, independent of any archived run."""

import json
from itertools import permutations

import pytest

from scripts.p0_reachability import compatible, diagnose


def request(start, elapsed):
    return {"send": start, "done": start + elapsed, "elapsed": elapsed}


def fixture(tag="Q", new_gap=True):
    elapsed = 7 if tag == "H" else 210
    obs = {"pair": [request(0, elapsed), request(2, elapsed)], "new_gap": new_gap}
    cards = {
        "direct": request(100, 8 if tag in "HR" else 110),
        "callbacks": [-1, 212] if tag == "B" else list(range(-1, elapsed + 6, 5)),
        "peak": 310,
    }
    return obs, cards


def test_compatible_never_needs_unread_cards_or_labels():
    obs, cards = fixture()
    assert compatible(obs, {}, []) == set("BQR")
    assert compatible(obs, {"peak": 310}, ["peak"]) == set("BQR")
    assert compatible(obs, {"peak": 0}, ["peak"]) == set("BQR")
    assert compatible(obs, {"callbacks": cards["callbacks"]}, ["callbacks"]) == set(
        "QR"
    )
    assert compatible(obs, {"direct": cards["direct"]}, ["direct"]) == set("BQ")
    assert compatible(dict(obs, new_gap=False), {}, []) == set("QR")
    assert compatible(dict(obs, new_gap=False), cards, ["direct"]) == {"Q"}


def test_hidden_cards_change_the_retrospective_label_not_the_visible_target():
    without_gap = diagnose(*fixture("Q"), ["peak", "direct"], "BQ")
    with_gap = diagnose(*fixture("B"), ["peak", "direct"], "BQ")
    assert without_gap == {
        "available": "BQ",
        "actual": "first",
        "reachable": [True, False, False],
        "possible": ["first", "second"],
        "visible": "unknown",
    }
    assert with_gap == dict(without_gap, actual="second", reachable=[True, True, False])
    # When direct is read first both surviving mechanisms need the timeline.
    for tag in "BQ":
        result = diagnose(*fixture(tag), ["direct", "peak"], "BQ")
        assert result["actual"] == result["visible"] == "second"
        assert result["possible"] == ["second"]


def test_observable_targets_agree_with_exhaustive_synthetic_completions():
    # Group all indistinguishable transcripts, without using any location
    # labels in the grouping key. Different hidden worlds may lose at
    # different steps, but their visible targets must agree.
    for size in range(3):
        for reads in permutations(("direct", "callbacks", "peak"), size):
            groups = {}
            for tag in "HRBQ":
                obs, cards = fixture(tag)
                shown = [cards[name] for name in reads]
                key = json.dumps([obs, shown])
                groups.setdefault(key, []).append(diagnose(obs, cards, reads, "Q"))
            for group in groups.values():
                targets = sorted({entry["actual"] for entry in group})
                expected = targets[0] if len(targets) == 1 else "unknown"
                assert all(entry["possible"] == targets for entry in group)
                assert all(entry["visible"] == expected for entry in group)


def test_early_submission_and_lucky_guess_are_not_proof():
    obs, cards = fixture()
    for keep in ("Q", "R", "BQR"):
        result = diagnose(obs, cards, [], keep)
        assert result["actual"] == result["visible"] == "submit"
        assert result["reachable"] == [True]
    for tag, target in [("R", "submit"), ("B", "submit"), ("Q", "first")]:
        result = diagnose(*fixture(tag), ["peak"], "BQR")
        assert result["actual"] == target
        assert result["possible"] == ["first", "submit"]
        assert result["visible"] == "unknown"


@pytest.mark.parametrize("tag", list("HRBQ"))
def test_two_informative_queries_in_either_order_leave_only_submission(tag):
    obs, cards = fixture(tag)
    for reads in permutations(["callbacks", "direct"]):
        exact = diagnose(obs, cards, reads, tag)
        assert exact["actual"] == exact["visible"] == "none"
        assert exact["available"] == tag
        assert exact["reachable"] == [True, True, True]
        assert json.loads(json.dumps(exact)) == exact
        wrong = diagnose(obs, cards, reads, "HRBQ")
        assert wrong["actual"] == wrong["visible"] == "submit"


def test_already_unique_can_stop_or_read_more():
    for reads in ([], ["peak"], ["callbacks", "peak"]):
        result = diagnose(*fixture("H"), reads, "H")
        assert result["actual"] == result["visible"] == "none"
        assert all(result["reachable"])
    assert diagnose(*fixture("R"), ["direct"], "R")["visible"] == "none"
    assert diagnose(*fixture("B"), ["callbacks"], "B")["visible"] == "none"


def test_only_the_intersection_counts_and_thresholds_are_not_rounded():
    obs, cards = fixture()
    # A long interval outside the calls only covers their first 8 shared ms.
    cards["callbacks"] = [-220, *range(10, 211, 10)]
    assert compatible(obs, cards, ["callbacks"]) == {"Q", "R"}
    cards["callbacks"] = [-1, 102, *range(112, 213, 10)]
    assert compatible(obs, cards, ["callbacks"]) == {"B"}
    cards["callbacks"][1] = 101.999
    assert compatible(obs, cards, ["callbacks"]) == set("BQR")
    cards["direct"] = request(100, 40)
    assert compatible(obs, cards, ["direct"]) == set("BQR")
    cards["direct"] = request(100, 60)
    assert compatible(obs, cards, ["direct"]) == set("BQ")


def test_no_common_interval_cannot_be_reconstructed_by_a_hidden_timeline():
    obs, cards = fixture()
    obs["pair"][1] = request(210, 210)
    cards["callbacks"] = None
    result = diagnose(obs, cards, ["direct"], "BQ")
    assert result["actual"] == result["visible"] == "unreachable"
    assert result["reachable"] == [False, False]
    assert compatible(obs, cards, ["callbacks"]) == set("BQR")


def test_exact_timer_boundary_uses_the_displayed_decimal_timestamps():
    obs, cards = fixture()
    cards["callbacks"] = [0, 34.1, 134.1, 172.1, 208.1, 230.1]
    assert compatible(obs, cards, ["callbacks"]) == {"B"}


@pytest.mark.parametrize(
    "reads", [["unknown"], ["peak", "peak"], ["peak", "direct", "callbacks"], "direct"]
)
def test_bad_queries(reads):
    with pytest.raises(ValueError):
        compatible(*fixture(), reads)


@pytest.mark.parametrize("keep", ["", "BB", "rx", "Q ", [], 1, None])
def test_bad_submission(keep):
    with pytest.raises(ValueError):
        diagnose(*fixture(), [], keep)


def test_bad_or_conflicting_cards_fail_even_if_unread_in_diagnose():
    obs, cards = fixture("B")
    for patch in (
        {"direct": request(100, 5)},  # Contradicts the long in-flight gap.
        {"direct": dict(cards["direct"], done=155)},
        {"callbacks": [5, 211]},
        {"callbacks": [0, 2, 2, 211]},
        {"callbacks": None},
        {"peak": float("nan")},
    ):
        with pytest.raises(ValueError):
            diagnose(obs, dict(cards, **patch), [], "B")
    with pytest.raises(ValueError, match="conflicting"):
        compatible(dict(obs, new_gap=False), cards, ["callbacks"])
    with pytest.raises(ValueError):
        diagnose(dict(obs, new_gap=1), cards, [], "B")
