"""Find all feasible owners of detached conversion spans in a closed two-order capture.

A full capture is a lab condition. Membership and completeness cannot be
inferred from a time range, even when exactly four rows are visible.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import permutations, product
from pathlib import Path

from triage.holmes_io import _same_json
from triage.redecision import require

from . import checkout_context as context

CASES = tuple(product((False, True), range(3), range(2)))


def expected(shared, layout, slow):
    """Independent start schedule and clock audit. Do not pass to matching."""
    orders = []
    loose = []
    for i in range(2):
        t = 40 if layout == 2 and i else 0
        tail = 60 if layout == 1 and i else 0
        start = t + 22 + (0 if slow == i else 120)
        local = [[t + 6, t + 12], [start, t + 150]]
        loose.extend(local)
        orders.append(
            {
                "start": t,
                "product_end": t + 6,
                "quote_start": t + 12,
                "quote_end": t + 22,
                "charge_start": t + 150 + tail,
                "paid": t + 152 + tail,
                "local": local,
            }
        )
    return {"shared": shared, "orders": orders, "loose": sorted(loose)}


def project(batch, *, all_calls=False, receipts=()):
    """Project the direct children and just the evidence requested by the caller."""
    orders = []
    for i, order in enumerate(batch["orders"]):
        orders.append({k: v for k, v in order.items() if k != "local" or i in receipts})
    return {
        "shared": batch["shared"],
        "orders": orders,
        **({"loose": batch["loose"], "complete": True} if all_calls else {}),
    }


def _windows(order):
    return ((order["product_end"], order["quote_start"]), (order["quote_end"], order["charge_start"]))


def placements(observation):
    """Ordered slots are item, shipping for each order. Never reuse one observation."""
    require(observation.get("complete") is True)
    orders = observation["orders"]
    calls = observation["loose"]
    require(len(orders) == 2 and len(calls) == 4)
    windows = [w for r in orders for w in _windows(r)]
    result = set()
    for match in permutations(tuple(map(tuple, calls))):
        if not all(lo <= a <= b <= hi for (lo, hi), (a, b) in zip(windows, match, strict=True)):
            continue
        if all(
            "local" not in r or tuple(map(tuple, r["local"])) == match[2 * i : 2 * i + 2]
            for i, r in enumerate(orders)
        ):
            result.add((match[1], match[3]))
    require(result)
    return result


def _where(order, span):
    start, end = span
    lo, hi = _windows(order)[1]
    require(lo <= start <= end <= hi)
    inside = end - start
    outside = hi - lo - inside
    return "inside" if inside > outside else "outside" if inside < outside else "equal"


def classify(observation):
    """Which part of the quote-to-charge gap is larger? None means not identifiable."""
    rows = observation["orders"]
    if observation.get("complete") is not True:
        return tuple(_where(r, r["local"][1]) if "local" in r else None for r in rows)
    possible = placements(observation)

    def decide(i):
        options = {_where(rows[i], p[i]) for p in possible}
        return next(iter(options)) if len(options) == 1 else None

    return tuple(decide(i) for i in range(2))


def summarize(batches):
    require(_same_json(batches, [expected(*case) for case in CASES]))
    views = {
        "parent": {},
        "window": {"all_calls": True},
        "first_receipt": {"receipts": (0,)},
        "window_first": {"all_calls": True, "receipts": (0,)},
        "both_receipts": {"receipts": (0, 1)},
    }
    scores = {}
    for label, kwargs in views.items():
        inputs = [project(batch, **kwargs) for batch in batches]
        answers = [classify(obs) for obs in inputs]
        counts = Counter(correct=0, wrong=0, unknown=0)
        for guesses, (_, _, slow) in zip(answers, CASES, strict=True):
            for i, guess in enumerate(guesses):
                target = "inside" if i == slow else "outside"
                counts["unknown" if guess is None else "correct" if guess == target else "wrong"] += 1
        counts["identical_pairs"] = sum(a == b for a, b in zip(inputs[::2], inputs[1::2], strict=True))
        scores[label] = counts
    return {"pairs": len(batches), "orders": len(batches) * 2, "views": scores}


def measure(source):
    batches = context._run(source, False, "TestCheckoutJoin")
    summarize(batches)
    return batches


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    print(json.dumps(summarize(measure(cli.parse_args().source)), sort_keys=True))
