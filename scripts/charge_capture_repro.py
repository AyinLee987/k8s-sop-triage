"""A controlled comparison of time-aligned synthetic payment fetches and private receipts."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path
from threading import Barrier

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import log_delivery_repro as delivery
from scripts import series_window_repro as windows
from triage import log_observer

_require = delivery._require


def _params(api, case, start, end):
    return api.FetchPodLogsParams(**windows._params(windows._PAY, start, end, case[1]))


def _host(source, enabled, *, full_prefix=False):
    def wire(case):
        text = windows._payment(case[0])
        if not full_prefix:
            return text
        prefix = f"[{windows._PAY}/server] "
        lines = text.splitlines()
        _require(lines and all(row.startswith(prefix) for row in lines))
        return "\n".join("[pod/" + row[1:] for row in lines)

    return delivery._harness(
        source,
        enabled,
        payment_entries=True,
        clock=windows._Clock,
        synthetic_input=wire,
        params_for=_params,
    )


def _check(result, kinds, limit):
    note = result.note
    _require(note and note["check"] == "payment_entries")
    _require(note["shown"] == limit and note["omitted"] == len(kinds) + 1 - limit)
    secret = json.dumps(note) + log_observer.describe(note)
    _require(
        not any(
            token in secret for token in ("synthetic", "2025-", "server", "digest", "request", "hostname")
        )
    )
    cut = len(kinds) + 1 - limit
    for key, text, endpoint in (("hidden", kinds[:cut], 0), ("visible", kinds[cut:], 1)):
        _require(
            note[key]
            == {
                "inside": text.count("C"),
                "endpoint": endpoint,
                "clock_conflict": 0,
                "other": len(text) - text.count("C"),
            }
        )
    return note["visible"]["inside"], note["hidden"]["inside"]


def _compare(plain, observed, cases, *, concurrent=False):
    window = {"start": windows._START, "end": windows._END}
    baseline = [plain(case, **window) for case in cases]
    if concurrent:
        gate = Barrier(len(cases), timeout=20)
        with ThreadPoolExecutor(max_workers=len(cases)) as pool:
            replies = list(pool.map(lambda c: observed(c, gate=gate, **window), cases))
    else:
        replies = [observed(c, **window) for c in cases]
    counts = Counter()
    for a, b, (kinds, limit) in zip(baseline, replies, cases, strict=True):
        delivery._same(a, b)
        visible, hidden = _check(b, kinds, limit)
        counts.update(
            batches=1,
            with_entries=int("C" in kinds),
            page=int(visible > 0),
            with_receipt=int(visible + hidden > 0),
            only_hidden=int(not visible and hidden > 0),
            hidden=hidden,
            visible=visible,
            original_reads=a.reads,
            observed_reads=b.reads,
        )
    return dict(counts), replies


def _binding(replies):
    # The first two messages are byte-identical, even including their request ID.
    first, second, third = replies
    _require(first.message == second.message != third.message)
    _require(first.note["hidden"]["inside"] == 0 and second.note["hidden"]["inside"] == 2)
    checks = 0
    for left in replies:
        for right in replies:
            if left is right:
                continue
            _require(left.receipt.visible(right.request, left.call, left.message) is None)
            _require(left.receipt.visible(left.request, right.call, left.message) is None)
            checks += 2
            # Equal message copies are valid. A response with different bytes must be refused.
            if right.message != left.message:
                _require(left.receipt.visible(left.request, left.call, right.message) is None)
                checks += 1
    return checks


def _paired_host(source, enabled):
    short = _host(source, enabled)
    full = _host(source, enabled, full_prefix=True)

    def compare(case, **options):
        fixture = short(case, **options)
        actual = full(case, **options)
        delivery._same(fixture, actual)
        _require(fixture.note == actual.note)
        return actual

    return compare


def reproduce(source, *, compare_prefixes=False):
    host = _paired_host if compare_prefixes else _host
    plain, observed = host(source, False), host(source, True)
    small = ["".join(bits[:3]) + "T" + "".join(bits[3:]) for bits in product("NC", repeat=5)]
    grid = []
    for limit in range(1, 8):
        result, _ = _compare(plain, observed, [(text, limit) for text in small])
        grid.append({"limit": limit, **result})
    large = [("N" * 81, 80), ("CC" + "N" * 79, 80), ("N" * 79 + "CC", 80)]
    eighty, replies = _compare(plain, observed, large, concurrent=True)
    rejected = _binding(replies)
    controls = []
    for reason, options in (
        ("changed_bounds", {"start": windows._START + 150}),
        ("failed_current", {"previous_only": True}),
        ("clipped", {"budget": len(replies[1].call.result.data) - 1}),
    ):
        kw = {"start": windows._START, "end": windows._END, **options}
        a, b = plain(large[1], **kw), observed(large[1], **kw)
        delivery._same(a, b)
        _require(b.note is None)
        controls.append(reason)
    return {
        "synthetic": True,
        "sha": windows.pinned.SHA,
        "small": grid,
        "eighty": eighty,
        "rejected_swaps": rejected,
        "withheld": controls,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--compare-prefixes", action="store_true", help="Check both prefixes and report one set of counts."
    )
    args = parser.parse_args(argv)
    try:
        result = reproduce(args.source, compare_prefixes=args.compare_prefixes)
    except (ValueError, OSError, ImportError, TypeError, KeyError):
        parser.exit(2, "Could not verify the pinned log delivery comparison.\n")
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
