"""Compare header observations with completed SDK spans on the same synthetic quote panel."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from triage.holmes_io import _same_json

from . import cart_span, catalog_path, upstream

_TEST = "TestCartArrival"


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        return catalog_path._read_result(proc, _TEST, "CART_ARRIVAL ")


def measure(panel):
    if type(panel) is not dict or set(panel) != {"Traces", "Registry", "Linked", "Dropped", "Controls"}:
        raise ValueError("invalid header panel")
    traces = cart_span.measure(panel["Traces"])["summary"]
    count = traces["TapLinked"]
    names = ["paymentservice", "recommendationservice", *(["shippingservice"] * 3)] * 6
    controls = {"arrivals": 12, "unusable_parent": 9, "queue_full": 1, "duplicate_callback": 15, "no_tag": 1}
    if (
        not _same_json(panel["Registry"], names)
        or not _same_json(panel["Controls"], list(controls.values()))
        or not _same_json([panel["Linked"], panel["Dropped"]], [count, count])
    ):
        raise ValueError("unverified arrival coverage")
    return {
        "summary": {
            "panels": count,
            "calls": 3 * count,
            "unchanged_with_probe": count,
            "unchanged_when_full": count,
            "linked_completed_spans": traces["ServerLinked"],
            "linked_headers": panel["Linked"],
            "observed_queue_loss": panel["Dropped"],
        },
        "receivers": dict(sorted(Counter(names).items())),
        "callback_controls": controls,
        "reference": traces,
    }


def run(source, repeats):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid repeats")
    panel = capture(source)
    report = measure(panel)
    for _ in range(1, repeats):
        if not _same_json(panel, capture(source)):
            raise ValueError("inconsistent telemetry")
    return {"version": 1, "synthetic": True, "revision": upstream.REVISION, "repeats": repeats, **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify header observations.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
