"""Reproduce selected counters, not original requests, in the isolated Locust environment.

Run this file directly with the disposable Python interpreter from the journey lab.
No socket, service, trace, payment, or cluster is required.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Frontend completion lines and lower bounds, from the visible learning pages only.
DURATIONS = {22: 20005, 23: 18417, 24: 17173, 25: 4153, 26: 18360, 27: 16507, 28: 19629, 29: 18058, 30: 10944}
EXPECTED = {
    "get_early": [307, 5, 277, 6, 18419, 9],
    "get": [308, 5, 276, 6, 18419, 9],
    "post": [293, 4, 219, 8, 20008, 11],
}


def samples(swap):
    """Two constructive examples with the same elapsed totals and equal printed summaries."""
    redirected = {22, 25, 28, 27 if swap else 24}
    values = {"GET": [], "POST": []}
    for line, lower in DURATIONS.items():
        method = "POST" if line in redirected else "GET"
        values[method].append((lower + {"POST": 3, "GET": 2}[method], True))
    # These successful requests are invented only to construct witnesses.
    # A 9-ms sample is kept last, to check the earlier 307-request snapshot.
    if swap:
        get = [6] * 153 + [9] * 129 + [10] * 20
        post = [8] * 146 + [11] + [19] * 25 + [20] * 117
    else:
        get = [6] * 153 + [9] + [13] * 54 + [14] * 94
        post = [8] * 146 + [11] + [15] * 123 + [16] * 19
    values["GET"].extend((v, False) for v in get + [9])
    values["POST"].extend((v, False) for v in post)
    return sorted(redirected), values


# Anonymous non-cart rows of the same three visible snapshots, in display order.
# Only counts and timing columns are compared. No reconstruction of timestamps.
_PRODUCTS = (
    (130, 7, 11),
    (152, 6, 12),
    (142, 6, 13),
    (156, 6, 35),
    (125, 7, 13),
    (159, 7, 13),
    (138, 6, 58),
    (149, 6, 14),
    (136, 6, 12),
)
_COUNTS = (2343, 2345, 2349)


def population(cart):
    """Complete the two cart rows with one set of synthetic successful calls."""
    home = [10] + [14] * 58 + [20] * 58 + [54]
    checkout = [11] + [186] * 44 + [220] * 45 + [294]
    currency = [10] + [15] * 123 + [23] * 122 + [111, 15]
    yield "GET", "/", [(v, False) for v in home]
    yield "GET", "/cart", cart["GET"]
    yield "POST", "/cart", cart["POST"]
    yield "POST", "/cart/checkout", [(v, False) for v in checkout]
    for i, (n, lo, hi) in enumerate(_PRODUCTS):
        if i == 0:
            # The last two calls take the printed mean from 9 down to 8.
            times = [lo] + [9] * (n - 2) + [hi, 7, 7]
        elif i == 8:
            times = [lo] + [7] * 66 + [9] + [10] * 67 + [hi]
        else:
            times = [lo] + [9] * (n // 2) + [10] * (n - 2 - n // 2) + [hi]
            if i in (5, 6):
                times.append(9)
        yield "GET", f"/product/A{i:09d}", [(v, False) for v in times]
    yield "POST", "/setCurrency", [(v, False) for v in currency]


def targets(snapshot):
    """Each snapshot is a prefix of the next within each request series."""
    rows = [
        [118, 0, 17, 10, 54, 14],
        EXPECTED["get" if snapshot == 2 else "get_early"],
        EXPECTED["post"],
        [91, 0, 202, 11, 294, 220],
    ]
    for i, (n, low, high) in enumerate(_PRODUCTS):
        if i == 5 and snapshot >= 1:
            n += 1
        if i == 6 and snapshot == 2:
            n += 1
        if i == 0 and snapshot == 2:
            n += 2
        avg = 8 if i == 8 or (i == 0 and snapshot == 2) else 9
        rows.append([n, 0, avg, low, high, 9])
    rows.append([247 + (snapshot >= 1), 0, 19, 10, 111, 15])
    rows.append([_COUNTS[snapshot], 9, 79, 6, 20008, 10])
    return rows


def _printed(row):
    # Ignore identifiers and rates. Rates depend on the replay's wall clock.
    counts, times, _ = row.to_string().split("|")
    n, failed = counts.split()[-2:]
    return [int(n), int(failed.split("(")[0]), *map(int, times.split())]


def replay():
    import locust
    from locust.stats import RequestStats

    if locust.__version__ != "2.33.2":
        raise ValueError("expected the journey lab Locust version")
    cases = []
    for swap in (False, True):
        post_lines, events = samples(swap)
        stats = RequestStats()
        checks = []
        for step in range(3):
            expected = targets(step)
            entries = []
            for (method, path, items), goal in zip(population(events), expected[:-1], strict=True):
                entry = stats.get(path, method)
                for ms, failed in items[entry.num_requests : goal[0]]:
                    stats.log_request(method, path, ms, 0)
                    if failed:
                        stats.log_error(method, path, "synthetic")
                entries.append(entry)
            printed = [_printed(e) for e in [*entries, stats.total]]
            if printed != expected:
                raise RuntimeError(f"unmatched projection at snapshot {step + 1}: {printed}")
            checks.append({"matched_rows": len(printed), "aggregate": printed[-1]})
        totals = {m: stats.get("/cart", m).total_response_time for m in ("GET", "POST")}
        if totals != {"GET": 85250, "POST": 64300}:
            raise RuntimeError("inconsistent cumulative cart durations")
        cases.append({"post_lines": post_lines, "counters": EXPECTED, "total_ms": totals, "snapshots": checks})
    return {
        "version": locust.__version__,
        "fields": ["n", "failures", "avg", "min", "max", "med"],
        "cases": cases,
    }


def main():
    if not sys.flags.isolated:
        raise SystemExit("run with the lab interpreter and -I")
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args()
    result = replay()
    with args.out.open("x", encoding="utf8", newline="\n") as f:
        json.dump(result, f, indent=2, allow_nan=False)
        f.write("\n")
    print("Matched both assignments with Locust 2.33.2")


if __name__ == "__main__":
    main()
