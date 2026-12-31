"""Synthetic ticket graphs. Exhaustive small matching oracle enumerates edge subsets."""

from copy import deepcopy
from itertools import combinations
from random import Random

from scripts.reversal_matching import solve


def _edge(u, v, direction="a>b", arm="1"):
    return {
        "gain": f"{u}-{arm}",
        "loss": f"{v}-{arm}",
        "u": u,
        "v": v,
        "direction": direction,
    }


def test_empty_and_no_pair_with_itself():
    assert solve([]) == {"size": 0, "chosen": []}
    assert solve([_edge("x", "x")], True) == {
        "size": 0,
        "chosen": [],
        "by_removal": {"a>b": 0},
    }


def test_odd_cycles_and_alternating_roles_share_global_ticket_capacity():
    edges = [
        _edge(a, b, arm=str(i))
        for i, (a, b) in enumerate(
            ["ab", "bc", "ca", "de", "ef", "fd", "cd", "gh", "hi"]
        )
    ]
    result = solve(edges)
    assert result["size"] == 4
    assert {0, 4, 6} <= set(result["chosen"])
    assert solve(edges[:3])["size"] == 1


def test_parallel_opposite_edges_can_supply_third_direction_in_another_component():
    edges = [
        _edge("a", "b", arm="2"),
        _edge("a", "b", arm="1"),
        _edge("c", "d", "b>c"),
        _edge("e", "f"),
        _edge("f", "e", "c>a"),
    ]
    untouched = deepcopy(edges)
    assert solve(edges)["chosen"] == [1, 2, 3]
    result = solve(edges, examine=True)
    assert result == {
        "size": 3,
        "chosen": [1, 2, 4],
        "by_removal": {"a>b": 2, "b>c": 2, "c>a": 3},
    }
    assert edges == untouched
    reversed_edges = edges[::-1]
    assert [reversed_edges[i] for i in solve(reversed_edges, True)["chosen"]] == [
        edges[i] for i in result["chosen"]
    ]


def test_diversity_may_require_replacing_multiple_cardinality_ties():
    edges = [_edge(a, b) for a, b in ["ab", "cd", "ef"]]
    edges += [_edge("b", "c", "b>c"), _edge("d", "e", "c>d"), _edge("f", "a")]
    result = solve(edges, True)
    assert result["size"] == 3
    assert set(result["chosen"]) == {3, 4, 5}


def test_smaller_three_direction_witness_is_not_admissible():
    edges = [_edge(a, b) for a, b in ["ab", "cd", "ef", "gh"]]
    edges += [_edge("a", "c", "b>c"), _edge("e", "f", "c>d")]
    result = solve(edges, True)
    assert result["size"] == 4
    assert 4 not in result["chosen"]
    assert result["by_removal"] == {"a>b": 2, "b>c": 4, "c>d": 4}


def _brute(edges):
    for size in range(len(edges), -1, -1):
        possibilities = [
            len({e["direction"] for e in group})
            for group in combinations(edges, size)
            if len({e[field] for e in group for field in ("u", "v")}) == 2 * size
        ]
        if possibilities:
            return size, max(possibilities) >= 3


def test_seeded_general_graphs_against_all_edge_subsets():
    rng = Random(400)
    for _ in range(80):
        edges = [
            _edge(*rng.sample("abcdefgh", 2), rng.choice(["a>b", "b>c", "c>a", "a>c"]))
            for _ in range(rng.randrange(1, 11))
        ]
        size, diverse = _brute(edges)
        result = solve(edges, True)
        chosen = [edges[i] for i in result["chosen"]]
        assert size == result["size"] == len(chosen) == solve(edges)["size"]
        assert len({e[x] for e in chosen for x in ("u", "v")}) == 2 * size
        assert (len({e["direction"] for e in chosen}) >= 3) == diverse
        assert result["by_removal"] == {
            d: _brute([e for e in edges if e["direction"] != d])[0]
            for d in {e["direction"] for e in edges}
        }
