"""Medians must be calculated on the correct side of the RPC pairing."""

import json
from collections import defaultdict
from itertools import permutations, product
from math import comb
from statistics import median

import pytest
from test_business_timing_pairs_capture import manifest

from experiments.business import rpc_medians as review
from experiments.business import timing_pairs_capture as capture


def test_same_marginals_allow_different_medians_even_for_matching_counts():
    examples = review.example()
    assert examples["GetProduct"] == {
        "difference_of_medians_us": 196_500,
        "possible_medians_us": [9_000, 196_500, 198_000],
        "band": "uncertain",
    }
    assert examples["ListProducts"]["possible_medians_us"] == [9_000, 178_500, 180_000]
    for left in permutations((10_000, 199_000, 390_000)):
        for right in permutations((1_000, 2_500, 190_000)):
            assert review.estimate(left, right) == examples["GetProduct"]


def test_possible_medians_exhaustively_match_generation_from_paired_calls():
    by_input = defaultdict(set)
    levels = [0, 80_000, 120_000, 180_000, 200_000, 400_000]
    attempts = [(c, s) for c, s in product(levels, repeat=2) if c >= s]
    for row in product(attempts, repeat=3):
        clients, servers = zip(*row)
        key = tuple(sorted(clients)), tuple(sorted(servers))
        by_input[key].add(median(c - s for c, s in row))
    for (clients, servers), valid in by_input.items():
        answer = review.estimate(clients, servers)
        assert answer["possible_medians_us"] == sorted(valid)
        assert answer["difference_of_medians_us"] == median(clients) - median(servers)
        band = "short" if max(valid) <= 80_000 else "long" if min(valid) >= 180_000 else "uncertain"
        assert answer["band"] == band


@pytest.mark.parametrize(
    "bad",
    [[], None, (1, 2), [1, 2, 3, 4], [True, 1, 2], [0.0, 2, 2], [0, -1, 3], [1, 2, 60_000_001], ["1", 2, 3]],
)
def test_invalid_input_is_not_a_measurement(bad):
    with pytest.raises(ValueError):
        review.estimate(bad, [0, 0, 0])
    with pytest.raises(ValueError):
        review.estimate([60_000_000] * 3, bad)


def test_no_feasible_assignment_and_mislabeled_attempts_are_not_lower_bounds():
    with pytest.raises(ValueError):
        review.estimate((10, 10, 10), (1, 2, 15))
    with pytest.raises(ValueError):
        review._stats([(10, 12), (12, 10), (25, 20)])
    with pytest.raises(ValueError):
        review._stats([(1, 1)] * 97)


def test_two_compatible_pairings_cannot_be_assumed_interchangeable():
    a = review._stats([(10_000, 1_000), (199_000, 2_500), (390_000, 190_000)])
    b = review._stats([(10_000, 1_000), (199_000, 190_000), (390_000, 2_500)])
    assert a["held_correct"] == b["held_wrong"] == 1
    assert a["fast_as_slow"] == 0 and b["fast_as_slow"] == 1
    assert a["held"] == b["held"] == 1
    assert a["wrong_after"] == b["wrong_after"] == 0


def test_replay_checks_manifest_and_exports_only_counts(tmp_path, capsys):
    root = tmp_path / "private-measurements"
    data = manifest()
    capture.export(data, root)
    review.main(["--lab", str(root)])
    view = capsys.readouterr().out
    (lab,) = json.loads(view)["lab"]
    assert lab["orders"] == len(data) == 22
    assert all(ticket not in view for ticket in data)
    assert "private" not in view and "handler" not in view
    a, b = lab["sample"], lab["recovery"]
    assert a["triplets"] == b["triplets"] == comb(22, 3)
    assert b["held"] == b["changed_median"] == b["truth_short"] - b["triplets"] == 0
    assert a["fast_as_slow"] > 0 and a["slow_as_fast"] > 0
    assert a["held_wrong"] + a["corrected"] == a["fast_as_slow"] + a["slow_as_fast"]
    key = next(iter(data))
    path = root / "tasks" / (key + ".json")
    path.write_text("{}", encoding="utf8")
    with pytest.raises(SystemExit):
        review.main(["--lab", str(root)])
    failure = capsys.readouterr()
    assert not failure.out and key not in failure.err and str(root) not in failure.err
