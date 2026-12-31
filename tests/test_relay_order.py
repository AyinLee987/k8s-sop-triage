from collections import Counter
from copy import deepcopy
from itertools import permutations

import pytest

from scripts import relay_order as relay

KEYS = [f"FL{i:02}-r{r}" for i in range(1, 15) for r in (1, 2, 3)]


def test_first_is_permutation_independent_of_input_order():
    order = relay.first(KEYS)
    assert order == relay.first(reversed(KEYS))
    assert list(order) == [f"{i:03}" for i in range(1, 43)]
    assert sorted(order.values()) == [[k, "P"] for k in sorted(KEYS)]
    assert list(order.values()) != sorted(order.values())


@pytest.mark.parametrize("n", [6, 12, 42])
def test_each_round_is_balanced_without_repeated_orders(n):
    keys = KEYS[:n]
    schedule = relay.last(keys)
    assert schedule == relay.last(set(keys))
    assert list(schedule) == [f"{i:03}" for i in range(1, 6 * n + 1)]
    jobs = list(schedule.values())
    rounds = []
    for repeat in (1, 2):
        observed = {}
        for i in range(3 * n * (repeat - 1), 3 * n * repeat, 3):
            group = jobs[i : i + 3]
            assert len({k for k, _ in group}) == 1
            assert all(arm[1:] == str(repeat) for _, arm in group)
            observed[group[0][0]] = tuple(arm[0] for _, arm in group)
        assert set(observed) == set(keys)
        assert Counter(observed.values()) == dict.fromkeys(permutations("ABC"), n // 6)
        rounds.append(observed)
    assert all(rounds[0][k] != rounds[1][k] for k in keys)


def test_pool_precedence_and_no_exclusion_of_original_picks():
    names = ["a", "b", "c", "d"]
    initial = {"a": ["a"], "b": ["a", "b", "c"], "c": [], "d": None}
    pools = {"a": ["a"], "b": ["d", "c"], "c": names, "d": []}
    saved = deepcopy((initial, pools, names))
    result = relay.placebo(initial, pools, names)
    assert (initial, pools, names) == saved
    assert result["a"] == ["a"]
    assert result["b"] in (["a", "c", "d"], ["b", "c", "d"])
    assert result["c"] == [] and result["d"] is None


def test_draw_is_keyed_by_ticket_and_length_only():
    names = ["a", "b", "c", "d", "e"]
    initial = {k: ["a", "d"] for k in KEYS}
    pools = {k: ["a", "b", "c", "d"] for k in KEYS}
    draws = relay.placebo(initial, pools, names)
    swapped = {k: ["c", "e"] for k in reversed(KEYS)}
    reversed_pools = {k: pools[k][::-1] for k in reversed(KEYS)}
    assert relay.placebo(swapped, reversed_pools, names[::-1]) == draws
    assert len({tuple(v) for v in draws.values()}) > 1
    for k, value in draws.items():
        assert len(value) == 2 and value == sorted(set(value))
        assert set(value) <= set(pools[k])
        assert relay.placebo({k: initial[k]}, {k: pools[k]}, names)[k] == value


@pytest.mark.parametrize(
    "keys", [[], "abcdef", ["x"] * 6, ["", *KEYS[:5]], [None, *KEYS[:5]]]
)
def test_bad_ticket_keys(keys):
    for method in (relay.first, relay.last):
        with pytest.raises(ValueError):
            method(keys)


def test_incomplete_block():
    with pytest.raises(ValueError):
        relay.last(KEYS[:-1])


@pytest.mark.parametrize(
    "initial,pools,names",
    [
        ({"q": []}, {}, ["a"]),
        ({"q": []}, {"q": []}, []),
        ({"q": ["b", "a"]}, {"q": []}, ["b", "a"]),
        ({"q": ["a", "a"]}, {"q": []}, ["a"]),
        ({"q": ["b"]}, {"q": []}, ["a"]),
        ({"q": ["a"]}, {"q": ["b"]}, ["a"]),
        ({"q": None}, {"q": ["a", "a"]}, ["a"]),
        ({"q": "a"}, {"q": ["a"]}, ["a"]),
        ({"q": []}, {"q": []}, ["a", "a"]),
    ],
)
def test_bad_controls(initial, pools, names):
    with pytest.raises(ValueError):
        relay.placebo(initial, pools, names)
