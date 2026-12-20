"""Pinned dispatch checks for local positive evidence when --previous fails."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from threading import Barrier

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import charge_capture_repro as pay
from scripts import log_delivery_repro as delivery
from scripts import log_level_repro as levels
from scripts import series_receipt_repro as series
from triage import holmes_io, log_observer, series_receipt
from triage.redecision import require

win = pay.windows
_BOUNDS = {"start": win._START, "end": win._END}


def _readers(root, payment):
    if payment:
        options = {
            "payment_entries": True,
            "clock": win._Clock,
            "params_for": pay._params,
            "synthetic_input": lambda case: delivery._kubectl_prefix(win._payment(case[0]), win._PAY),
        }
    else:
        options = {
            "omitted_levels": True,
            "synthetic_input": lambda case: delivery._kubectl_prefix(levels._wire(case), levels.stages.POD),
        }
    # The failure channel may carry stdout that looks like real log entries.
    error = "private-source\n" + win._payment("CCCC") + "\n" + levels._HIGH
    return tuple(
        delivery._harness(
            root, True, previous_failure=error if failed else None, current_evidence=enabled, **options
        )
        for failed, enabled in product((False, True), repeat=2)
    )


def _probe(readers, case, hits, *, payment=False, before=None, **options):
    both, opted, legacy, partial = readers
    base = both(case, **options)
    unchanged = opted(case, **options)
    old = legacy(case, **options)
    new = partial(case, before=before, **options)
    for response in (unchanged, old, new):
        delivery._same(base, response)
    require(holmes_io._same_json(base.note, unchanged.note) and old.note is None)
    require(bool(new.receipt) == bool(hits))
    if hits:
        kind, key = (
            ("current_payment_entries", "hidden_entries") if payment else ("current_alerts", "hidden_alerts")
        )
        require(holmes_io._same_json(new.note, {"check": kind, "previous": "failed", key: hits}))
        text = log_observer.describe(new.note)
        require("历史未知" in text and "当前" in text and "private" not in text)
    else:
        require(new.note is None)
    return new


def _series(root, readers, smoke):
    api = win.pinned._load(root)
    checkout = win._checkout(api)
    stats = Counter()
    for family, n, cap, variants in series._groups():
        if smoke and (n, cap, family) != (7, 80, "hidden"):
            continue
        pending = series._report(n)
        first = None
        for kinds in variants:
            history = series._prepare(api, checkout, kinds, cap)
            bindings = []
            hidden = kinds[: max(0, len(kinds) + 1 - cap)].count("C")
            response = _probe(
                readers,
                (kinds, cap),
                hidden,
                payment=True,
                **_BOUNDS,
                before=lambda req, out=bindings, h=history, p=pending: out.append(
                    series_receipt.prepare(h, p, req)
                ),
            )
            (bound,) = bindings
            require(
                bound
                and bound.review(
                    history, pending, response.request, response.call, response.message, response.receipt
                )
                is None
            )
            if family == "hidden":
                if first is None:
                    first = response.message
                require(first == response.message)
            stats.update(cases=1, local_only=int(bool(hidden)))
    return dict(stats)


def _levels(readers, smoke):
    cases = levels._cases()
    gate = Barrier(len(cases), timeout=30)
    with ThreadPoolExecutor(max_workers=len(cases)) as pool:
        results = list(pool.map(lambda item: _probe(readers, item[0], item[1], gate=gate), cases))
    swaps = 0
    for a in results:
        require(a.message == results[0].message)
        if a.receipt:
            for b in results:
                if a is not b:
                    require(a.receipt.visible(b.request, b.call, b.message) is None)
                    require(a.receipt.visible(a.request, b.call, a.message) is None)
                    require(a.receipt.visible(b.request, a.call, a.message) is None)
                    swaps += 3
    if not smoke:
        for _, case, kwargs, expected in levels._controls(len(results[0].call.result.data) - 1):
            results.append(_probe(readers, case, int(expected), **kwargs))
    return {"cases": len(results), "local_only": sum(bool(x.note) for x in results), "swaps": swaps}


def _payments(readers):
    small, large = pay._cases()
    stats = Counter()
    for kinds, cap in [*product(small, range(1, 8)), *large]:
        cut = len(kinds) + 1 - cap
        hidden = kinds[:cut].count("C")
        visible = kinds[cut:].count("C")
        response = _probe(readers, (kinds, cap), hidden, payment=True, **_BOUNDS)
        stats.update(
            cases=1,
            local_only=int(bool(hidden)),
            hidden_rows=hidden,
            only_hidden=int(bool(hidden) and not visible),
        )
        if (kinds, cap) == large[1]:
            for kwargs in (
                {"start": win._START + 150},
                {"previous_only": True},
                {"budget": len(response.call.result.data) - 1},
            ):
                _probe(readers, (kinds, cap), 0, payment=True, **{**_BOUNDS, **kwargs})
                stats["withheld_controls"] += 1
    return dict(stats)


def audit(root, *, smoke=False):
    payment = _readers(root, True)
    data = {"series": _series(root, payment, smoke), "levels": _levels(_readers(root, False), smoke)}
    if not smoke:
        data["payments"] = _payments(payment)
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    print(json.dumps(audit(args.source, smoke=args.smoke), sort_keys=True))


if __name__ == "__main__":
    main()
