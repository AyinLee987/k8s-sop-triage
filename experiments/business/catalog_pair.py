"""Order two client timing checks on crossed, independent virtual-clock trials.

This experiment asks where two *entire* waits occurred. A double match is not
a common cause. No clock, request identity or dependency is shared across runs.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path

from . import checkout_context, checkout_paid_wait, recommendation_wait, upstream

_MS = 1_000_000
_CHECKOUT = "checkout"
_PRODUCT = "recommendations"
_ORDERS = {
    "checkout_first": (_CHECKOUT, _PRODUCT),
    "recommendations_first": (_PRODUCT, _CHECKOUT),
    "read_both": (_CHECKOUT, _PRODUCT),
}


def probe(paid_ns, after_list_ns, read, *, policy):
    """Only the two intervals and requested GetProduct client durations are visible.

    Expect a single-item checkout and exactly five recommendations. A partial
    delay is outside the single-wait controls. Never treat missing data as zero.
    """
    if policy not in _ORDERS:
        raise ValueError("unknown timing policy")
    limits = {_CHECKOUT: (paid_ns, 1), _PRODUCT: (after_list_ns, 5)}
    if any(type(n) is not int or n <= 0 for n in (paid_ns, after_list_ns)):
        return None
    results = []
    for side in _ORDERS[policy]:
        total, count = limits[side]
        durations = read(side)
        if (
            type(durations) is not tuple
            or len(durations) != count
            or not all(type(n) is int and 0 <= n <= total for n in durations)
            or sum(durations) not in (0, total)
        ):
            return None
        results.append(sum(durations) == total)
        if not results[-1] and policy != "read_both":
            return False
    return all(results)


def _reader(checkout, details, counts):
    # The reader carries no case label or server timings.
    def read(side):
        values = {_CHECKOUT: checkout, _PRODUCT: details}[side]
        counts["groups"] += 1
        counts["durations"] += len(values)
        return values

    return read


def _measure(pairs, policy):
    counts = Counter(tp=0, fp=0, fn=0, tn=0, unknown=0, groups=0, durations=0)
    for paid, listed, checkout, details, expected in pairs:
        result = probe(paid, listed, _reader(checkout, details, counts), policy=policy)
        if result is None:
            counts["unknown"] += 1
        else:
            counts[("t" if result == expected else "f") + ("p" if result else "n")] += 1
    return dict(counts)


def compare(frontend, orders):
    """Validate complete controlled runs before projecting the two observed intervals."""
    if (
        type(frontend) is not dict
        or frontend.keys() != {"cases", "revision", "clock"}
        or frontend["revision"] != upstream.REVISION
        or frontend["clock"] != "testing/synctest"
    ):
        raise ValueError("incompatible frontend trial")
    recommendation_wait._check(frontend["cases"])
    report = checkout_paid_wait.summarize(orders)
    steps = report["steps"]
    if (
        report["revision"] != upstream.REVISION
        or steps[1] != "GetProduct"
        or steps[5] != "Charge"
        or steps.count("GetProduct") != 1
    ):
        raise ValueError("incompatible checkout trial")
    pairs = []
    # Only complete waits before or including Charge and after the list marker.
    # Derive the scoring key from the independent injection plans, never elapsed time.
    for batch in range(len(report["batches"])):
        offset = batch * (len(steps) + 1) + 1
        for step, order in zip(steps[:6], orders[offset : offset + 6], strict=True):
            for page in frontend["cases"]:
                if page["case"] == "control":
                    continue
                pairs.append(
                    (
                        order["paid_ns"],
                        page["marker_to_complete_ms"] * _MS,
                        (order["client_ns"][1],),
                        tuple(n * _MS for n in page["detail_rpc_ms"]),
                        step == "GetProduct" and page["case"] == "five_details",
                    )
                )
    policies = {name: _measure(pairs, name) for name in _ORDERS}
    if any(_measure(reversed(pairs), name) != policies[name] for name in _ORDERS):
        raise ValueError("order-dependent measurement")
    return {
        "revision": upstream.REVISION,
        "independent_virtual_trials": True,
        "pairs": len(pairs),
        "interval_pairs": len({(paid, listed) for paid, listed, *_ in pairs}),
        "double_matches": sum(p[-1] for p in pairs),
        "checkout_only_screen": sum(bool(sum(p[2])) for p in pairs),
        "recommendations_only_screen": sum(bool(sum(p[3])) for p in pairs),
        "policies": policies,
    }


def run(source: Path):
    frontend = recommendation_wait.run(source)
    orders = checkout_context._run(source, False, "TestCheckoutPaidWait")
    return compare(frontend, orders)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = run(args.source)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        parser.exit(2, "Could not verify both client timing trials.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
