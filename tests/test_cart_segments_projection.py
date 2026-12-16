"""Only measurements in the chosen prefix may constrain an AddItem timing chart."""

import json
from collections import defaultdict
from functools import cache
from itertools import combinations, permutations, product

import pytest

from experiments.business import cart_segments_report as report

OPS = {"s": "store", "c": "caller", "r": "read", "w": "write"}
KEYS = tuple("".join(path) for n in range(4) for path in combinations(OPS, n))
FIELDS = {"observed", "count", "witnesses", "need", "choices"}


def _observe(row, key):
    caller, read, gap, write = row
    return {"s": read + gap + write, "c": caller, "r": read, "w": write}[key]


def _branches(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[_observe(row, key)].append(row)
    return [tuple(group) for group in groups.values()]


@cache
def _depth(rows, remaining):
    if len(rows) == 1:
        return 0
    return min(
        1 + max(_depth(group, remaining.replace(key, "")) for group in _branches(rows, key))
        for key in remaining
    )


def _choice(rows, remaining, key, budget):
    if len(rows) == 1:
        return "done"
    groups = _branches(rows, key)
    worst = max(_depth(group, remaining.replace(key, "")) for group in groups)
    if _depth(rows, remaining) <= budget <= worst:
        return "risk"
    return "useful" if len(groups) > 1 else "redundant"


def _check_extremes(bars, rows):
    # Every printed bar must be feasible. Reconstruct even the unprinted mixed
    # allocations as convex combinations using exact integer numerators.
    assert all(tuple(bar) in rows and all(type(ms) is int for ms in bar) for bar in bars)
    if len(rows) == 1:
        assert bars == [list(rows[0])]
        return
    low = [min(column) for column in zip(*rows, strict=True)]
    moving = [i for i in range(4) if any(row[i] > low[i] for row in rows)]
    extremes = [max(rows, key=lambda row: row[i]) for i in moving]
    assert sorted(map(tuple, bars)) == sorted(extremes)
    for row in rows:
        weights = [row[i] - low[i] for i in moving]
        mass = sum(weights)
        assert mass > 0
        for axis, value in enumerate(row):
            reconstructed = sum(w * bar[axis] for w, bar in zip(weights, extremes, strict=True))
            assert reconstructed == mass * value


def test_every_small_feasible_split_and_pre_query_choice():
    for total in range(6):
        rows = [row for row in product(range(total + 1), repeat=4) if sum(row) == total]
        for path in KEYS:
            groups = defaultdict(list)
            for row in rows:
                groups[tuple(_observe(row, key) for key in path)].append(row)
            remaining = "".join(key for key in OPS if key not in path)
            budget = 3 - len(path)
            for readings, feasible in groups.items():
                observed = dict(zip(path, readings, strict=True))
                history = [(OPS[key], value) for key, value in observed.items()]
                state = report.projection(total, history)
                _check_extremes(state["witnesses"], feasible)
                candidates = tuple(feasible)
                assert state.keys() == FIELDS and state["observed"] == observed
                assert state["count"] == len(feasible)
                assert state["need"] == _depth(candidates, remaining)
                assert state["choices"] == {
                    key: _choice(candidates, remaining, key, budget) for key in remaining if budget
                }


def test_all_ordered_capture_prefixes_share_only_their_visible_measurements():
    rows = json.loads(report.SAMPLE.read_bytes())["rows"]
    seen = {}
    cases = {}
    checked = 0
    for row in rows:
        case = cases[row["request"]] = report._case(row)
        total = row["outer"][1] - row["outer"][0]
        assert case.keys() == {"total", "states"} and case["total"] == total
        assert set(case["states"]) == set(KEYS)
        for size in range(4):
            for order in permutations(OPS, size):
                index = "".join(key for key in OPS if key in order)
                state = case["states"][index]
                observed = {k: row[OPS[k]][1] - row[OPS[k]][0] for k in order}
                history = [(OPS[k], ms) for k, ms in observed.items()]
                assert state.keys() == FIELDS and state["observed"] == observed
                assert state["choices"].keys() == (set(OPS) - set(order) if size < 3 else set())
                assert state == report.projection(total, history)
                evidence = total, tuple(sorted(history))
                assert state == seen.setdefault(evidence, state)
                for bar in state["witnesses"]:
                    assert sum(bar) == total
                    assert {k: _observe(bar, k) for k in order} == observed
                checked += 1
    assert len(cases) == 12 and checked == 12 * 41
    # Same store and read, three different hidden distributions of gap and write.
    trio = [cases[name]["states"] for name in ("S06", "G01", "G03")]
    assert all(states["sr"]["count"] == 201 for states in trio)
    assert len({states["srw"]["observed"]["w"] for states in trio}) == 3


@pytest.mark.parametrize("wrong", ["request", "source"])
def test_foreign_reply_cannot_populate_a_state(monkeypatch, wrong):
    token = object()

    def read(op):
        if wrong == "request":
            return object(), op, 0
        return token, "write" if op != "write" else "read", 0

    monkeypatch.setattr(report.experiment, "_probe", lambda row: (0, token, read))
    with pytest.raises(ValueError):
        report._case({})
