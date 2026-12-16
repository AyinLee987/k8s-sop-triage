"""Compare segment inference with explicit integer allocations and adaptive query trees."""

from collections import defaultdict
from functools import cache
from itertools import combinations, permutations, product

import pytest

from triage.cart_segment_review import infer

SEGMENTS = ("caller", "read", "gap", "write")
OPS = ("store", "caller", "read", "write")


def _observe(row, op):
    caller, read, gap, write = row
    return {
        "store": read + gap + write,
        "caller": caller,
        "read": read,
        "write": write,
    }[op]


@cache
def _depth(rows, available):
    """Choose the first query, then optimize each possible reply independently."""
    if len(rows) == 1:
        return 0
    depths = []
    for op in available:
        branches = defaultdict(list)
        for row in rows:
            branches[_observe(row, op)].append(row)
        if len(branches) > 1:
            rest = tuple(other for other in available if other != op)
            depths.append(
                1 + max(_depth(tuple(group), rest) for group in branches.values())
            )
    return min(depths)


def _check(total, adjacent, history, rows, remaining):
    supports = {
        tuple(name for name, value in zip(SEGMENTS, row, strict=True) if value > 0)
        for row in rows
    }
    answer = dict(zip(SEGMENTS, rows[0], strict=True)) if len(rows) == 1 else None
    depth = _depth(tuple(rows), remaining)
    for order in permutations(history):
        case = total, adjacent, order
        actual = infer(total, list(order), adjacent=adjacent)
        assert actual["assignments"] == len(rows), case
        assert sorted(actual["causes"]) == sorted(map(list, supports)), case
        assert actual["answer_ms"] == answer, case
        assert actual["reads_needed"] == depth, case


@pytest.mark.parametrize("adjacent", [False, True])
def test_small_totals_against_all_allocations_and_possible_query_orders(adjacent):
    for total in range(7):
        values = range(total + 1)
        rows = [
            row
            for row in product(values, repeat=4)
            if sum(row) == total and (not adjacent or row[2] == 0)
        ]
        for size in range(len(OPS) + 1):
            for ops in combinations(OPS, size):
                groups = defaultdict(list)
                for row in rows:
                    groups[tuple(_observe(row, op) for op in ops)].append(row)
                remaining = tuple(op for op in OPS if op not in ops)
                # Include individually impossible measurements and incompatible combinations.
                for replies in product(range(total + 2), repeat=size):
                    history = list(zip(ops, replies, strict=True))
                    if replies in groups:
                        _check(total, adjacent, history, groups[replies], remaining)
                    else:
                        with pytest.raises(ValueError):
                            infer(total, history, adjacent=adjacent)
