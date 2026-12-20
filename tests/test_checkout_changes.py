from collections import defaultdict
from dataclasses import replace
from itertools import combinations_with_replacement, product

import pytest

from experiments.business import checkout_changes as changes
from experiments.business import checkout_components as lab
from experiments.business import checkout_witness as witness


def case(n, i, forward):
    return lab.view(lab.expected(n, i, forward))


def test_same_visible_measurements_can_hide_a_switch_in_either_direction():
    for n in lab.CARTS:
        for i, j in ((8, 10), (11, 12)):
            a = case(n, i, False)
            b = case(n, j, False)
            assert a == b
            assert changes.compare(a, b)["nondecreasing"] == ()
            assert changes.compare(a, b)["serial"] is None
            a = case(n, i, True)
            b = case(n, j, True)
            assert changes.compare(a, b)["serial"] == (lab.OUTSIDE,)
            assert changes.compare(b, a)["serial"] == ("Convert",)


def test_never_greedily_bind_one_visible_item_to_the_first_line():
    v = lab.View(3, 100, (("GetCart", 0, 0), ("GetProduct", 80, 100)))
    assert changes.compare(lab.View(3, 0, ()), v)["serial"] is None
    # With just one line the only product call is known. The 80 ms
    # before it are necessarily outside any direct client call.
    v = replace(v, lines=1)
    assert changes.compare(lab.View(1, 0, ()), v)["serial"] == (lab.OUTSIDE,)


def test_gap_order_can_certify_an_external_wait_while_missing_a_product_call():
    normal = case(1, 0, True)
    later = case(1, 10, True)
    partial = replace(later, calls=later.calls[:1] + later.calls[2:])
    picks = changes.compare(normal, partial)
    assert picks["budget"] is None
    assert picks["serial"] == (lab.OUTSIDE,)


def test_independent_oracle_enumerates_every_timeline_with_two_ticks():
    # Construct whole timelines FIRST. Do not generate candidate allocations
    # with the matching or gap logic being tested.
    paths = defaultdict(set)
    names = lab.methods(1)
    for endpoints in combinations_with_replacement(range(3), 2 * len(names)):
        calls = tuple(zip(names, endpoints[::2], endpoints[1::2], strict=True))
        totals = {k: 0 for k in lab.BASE}
        for name, left, right in calls:
            totals[name] += right - left
        totals[lab.OUTSIDE] = 2 - sum(totals.values())
        amounts = tuple(totals.values())
        for mask in range(1 << len(names)):
            shown = tuple(v for i, v in enumerate(calls) if mask & (1 << i))
            paths[lab.View(1, 2, shown)].add(amounts)
    keys = (*lab.BASE, lab.OUTSIDE)
    refs = [lab.View(1, 2, ()), lab.View(1, 2, (("Convert", 1, 2),)), lab.View(1, 2, (("Charge", 0, 2),))]
    for view, options in paths.items():
        measured = changes.envelope(view, True)
        for ref in refs:
            possibilities = set()
            for cur, base in product(options, paths[ref]):
                changeset = tuple(a - b for a, b in zip(cur, base, strict=True))
                possibilities.add(
                    tuple(
                        sorted(
                            k for k, v in zip(keys, changeset, strict=True) if v > 0 and v == max(changeset)
                        )
                    )
                )
            expected = next(iter(possibilities)) if len(possibilities) == 1 else None
            assert changes.certify(changes.envelope(ref, True), measured) == expected
            evidence = witness.alternatives(ref, view)
            outcomes = set()
            for completed in evidence:
                for v, p in zip((ref, view), completed, strict=True):
                    totals = witness.replay(v, p)
                    assert tuple(totals[k] for k in keys) in paths[v]
                outcomes.add(lab._leaders(witness.growth(ref, view, completed)))
            assert outcomes <= possibilities
            assert len(evidence) == len(outcomes) == min(2, len(possibilities))


@pytest.mark.parametrize("forward", [False, True])
def test_all_directions_and_dropouts(forward):
    rows = [lab.expected(n, i, forward) for n in lab.CARTS for i in range(13)]
    results = changes.score(rows, forward)
    intact = results["intact"]
    assert intact["nondecreasing"]["wrong"] == (0 if forward else 18)
    assert intact["serial"] == intact["budget"]
    assert intact["serial"]["exact"] == (312 if forward else 134)
    if forward:
        assert results["one"]["budget"]["exact"] == 1382
        assert results["one"]["serial"]["exact"] == 1654
        assert results["line"]["budget"]["exact"] == 271
        assert results["line"]["serial"]["exact"] == 359
    for group, scores in results.items():
        for rule, record in scores.items():
            assert sum(record.values()) == {"intact": 312, "one": 2496, "line": 624}[group]
            if rule in ("budget", "serial"):
                assert record["wrong"] == 0
