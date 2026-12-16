"""Check one local repair record and identify retained trials worth reviewing. No live calls."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import holmes_io, repair_routes


def _flags(comparison):
    """One retained trial can have several reasons to inspect the evidence."""
    if comparison["state"] != "checked":
        return ["incomplete_observation"]
    flags = []
    for label, page in comparison["pages"].items():
        if page["rate"] in {"more_than_double", "new_failure", "no_followup"}:
            flags.append(f"{label} {page['rate']}")
    routes = comparison["routes"]
    if routes["state"] != "checked":
        flags.append("no_route_comparison")
    else:
        slow, total = comparison["http"]["after_slow"]
        if routes["slow_gate"] == "unknown":
            flags.append("missing_route_changes_bounds")
        elif slow * 50 <= total and routes["slow_gate"] == "fail":
            flags.append("passes_only_at_observed_mix")
    return flags


def audit(record):
    data = repair_routes.review(record)
    retained = flagged = 0
    for trial in data["trials"]:
        for item in trial["measurements"]:
            if item["role"] == "retained":
                retained += 1
                item["flags"] = _flags(item["comparison"])
                flagged += bool(item["flags"])
    data["summary"] = {
        "recovery": data["recovery"],
        "polls": len(data["polls"]),
        "with_routes": sum(state == "checked" for state in data["polls"].values()),
        "trials": len(data["trials"]),
        "retained": retained,
        "flagged_retained": flagged,
    }
    return data


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--record", type=Path, required=True, help="one private holmes_loop JSON result")
    cli.add_argument("--out", type=Path, required=True, help="new local JSON file")
    args = cli.parse_args(argv)
    try:
        data = audit(holmes_io.read_response(args.record))
        payload = json.dumps(data, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf-8", newline="\n") as dest:
            dest.write(payload)
    except (ValueError, OSError, RecursionError):
        cli.exit(2, "Cannot verify the repair history or save the new audit file.\n")
    print(json.dumps(data["summary"]))


if __name__ == "__main__":
    main()
