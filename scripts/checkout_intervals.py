"""Local FL only. No inference, cluster access, free-form report or raw log export."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.trajectory_cost import DEFAULT, FILES, sources
from triage.checkout_intervals import analyze
from triage.trajectory import _unique_fields

RUNS = tuple(Path(name).stem for name in FILES)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", choices=RUNS, help="one whitelisted FL run (default: all 24)")
    parser.add_argument("--unfiltered-only", action="store_true", help="require unfiltered log pages")
    parser.add_argument("--samples", action="store_true", help="include relative intervals per request")
    args = parser.parse_args(argv)
    output = {}
    try:
        paths = sources(DEFAULT / (args.run + ".json") if args.run else DEFAULT)
        for path in paths:
            record = json.loads(path.read_bytes(), object_pairs_hook=_unique_fields)
            row = analyze(record, unfiltered_only=args.unfiltered_only)
            samples = row["samples"]
            row["counts"] = {name: sum(name + "_call" in item for item in samples)
                             for name in ("frontend", "checkout", "shipping", "payment")}
            row["counts"]["with_filters"] = sum(bool(item["filtered_calls"]) for item in samples)
            if not args.samples:
                del row["samples"]
            output[path.stem] = row
    except (OSError, ValueError, RecursionError):
        print("Incomplete or invalid FL input.", file=sys.stderr)
        return 2
    print(json.dumps(output, indent=2, allow_nan=False))
    return int(any(row["state"] == "abstain" for row in output.values()))


if __name__ == "__main__":
    raise SystemExit(main())
