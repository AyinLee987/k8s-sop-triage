"""Compare opt-in level receipts with identical synthetic pinned Holmes dispatches."""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_delivery_repro as delivery
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import log_observer, log_preview

_LOW = '{"severity":"info","message":"private keep ERROR"}'
_HIGH = '{"level":"error","message":"private keep"}'
_UNKNOWN = '{"level":"error","level":"info","message":"private keep"}'


def _require(ok):
    if not ok:
        raise ValueError("inconsistent level observation")


def _wire(case):
    rows = []
    for t, content in case.rows:
        stamp = "" if t is None else pinned._at(t) + " "
        rows.append(f"[{stages.POD}/server] {stamp}{content}")
    return "\n".join(rows)


def _case(a, b):
    # All times equal, including the repeated visible row. Only occurrence
    # positions distinguish the first two selected rows from the displayed last row.
    return stages.Case(((100, a), (100, b), (100, _LOW)), include=None, limit=1)


def _host(source, enabled, compare_prefixes):
    short = delivery._harness(source, enabled, omitted_levels=enabled, synthetic_input=_wire)
    if not compare_prefixes:
        return short
    full = delivery._harness(
        source,
        enabled,
        omitted_levels=enabled,
        synthetic_input=lambda case: delivery._kubectl_prefix(_wire(case), stages.POD),
    )
    return delivery._match_prefixes(short, full)


def _cases():
    return [
        (_case(_HIGH, _HIGH), 2, 0, True),
        (_case(_HIGH, _LOW), 1, 0, True),
        (_case(_LOW, _LOW), 0, 0, False),
        (_case(_LOW, _UNKNOWN), 0, 1, None),
        (_case(_UNKNOWN, _UNKNOWN), 0, 2, None),
        (_case(_HIGH, _UNKNOWN), 1, 1, True),
    ]


def _controls(budget):
    filtered = stages.Case(
        (
            (-1, _HIGH),
            (0, _LOW),
            (200, _HIGH.replace("keep", "skip")),
            (300, _HIGH.replace("keep", "keep drop")),
            (400, _HIGH),
            (1000, _LOW),
            (1001, _HIGH),
        ),
        include="keep",
        exclude="drop",
        limit=1,
    )
    base = _case(_HIGH, _LOW)
    return [
        ("text_and_clock", filtered, {}, True),
        ("unbounded", replace(base, window=False), {}, True),
        ("zero_omitted", replace(base, limit=3), {}, False),
        ("opaque", replace(base, include="ke.*p"), {}, False),
        ("previous_only", base, {"previous_only": True}, False),
        ("missing_clock", replace(base, rows=((None, _HIGH), (100, _LOW))), {}, False),
        ("window_changed", base, {"start": 50, "end": 900}, False),
        ("clipped", base, {"budget": budget}, False),
    ]


def reproduce(source, *, compare_prefixes=False):
    plain = _host(source, False, compare_prefixes)
    observed = _host(source, True, compare_prefixes)
    cases = _cases()
    first = [plain(case) for case, *_ in cases]
    gate = Barrier(len(cases), timeout=20)
    with ThreadPoolExecutor(max_workers=len(cases)) as pool:
        after = list(pool.map(lambda x: observed(x[0], gate=gate), cases))
    swaps = 0
    for before, now, (_, alert, unknown, hint) in zip(first, after, cases, strict=True):
        delivery._same(before, now)
        _require(now.message == after[0].message and now.note["omitted"] == 2)
        _require(
            now.note["levels"]
            == {"alert": alert, "other": 2 - alert - unknown, "unknown": unknown, "hint": hint}
        )
        _require(now.note["levels"]["hint"] is hint)
        text = json.dumps(now.note) + log_observer.describe(now.note)
        _require(not any(v in text for v in ("private", "frontend", "boutique", "server", "2025-", "digest")))
        for other in after:
            if now is other:
                continue
            _require(now.receipt.visible(other.request, other.call, other.message) is None)
            _require(now.receipt.visible(now.request, other.call, now.message) is None)
            _require(now.receipt.visible(other.request, now.call, now.message) is None)
            swaps += 3

    controls = _controls(len(first[0].call.result.data) - 1)
    receipts = {}
    for name, case, kwargs, expected in controls:
        before = plain(case, **kwargs)
        now = observed(case, **kwargs)
        delivery._same(before, now)
        _require(bool(now.receipt) == expected and bool(now.note) == expected)
        _require(log_preview.clipped(now.call.result.data) == (name == "clipped"))
        if expected:
            _require(now.note["omitted"] == 2 and now.note["levels"] == after[1].note["levels"])
        receipts[name] = expected
    count = len(cases) + len(controls)
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "same_message_levels": [a.note["levels"] for a in after],
        "controls": receipts,
        "summary": {
            "pairs": count,
            "reads_per_arm": 2 * count,
            "identical_messages": len(cases),
            "swaps_rejected": swaps,
            "withheld": sum(not v for v in receipts.values()),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument(
        "--compare-prefixes", action="store_true", help="Check both prefixes and report one set of counts."
    )
    args = parser.parse_args(argv)
    try:
        print(json.dumps(reproduce(args.source, compare_prefixes=args.compare_prefixes), sort_keys=True))
    except (OSError, TypeError, ValueError, IndexError, KeyError, AttributeError, RuntimeError):
        parser.exit(2, "Cannot verify the pinned local level experiment.\n")


if __name__ == "__main__":
    main()
