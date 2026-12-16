"""Read-only Service/selector checks on the original FL investigations. No saved query execution."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import holmes_io, query_review, service_projection, trajectory, turn_replay


def audit(raw):
    """Count returned rows, not distinct targets, and keep prior RPC observations separate."""
    trace = trajectory.review(raw)
    projection = turn_replay.project(raw, trace)
    if not projection.get("available"):
        raise ValueError("unverified chronology")
    events = projection["events"]
    callers = defaultdict(list)
    for event in events:
        if page := event.get("cart_reply"):
            for group in page["groups"]:
                if group["state"] == "caller":
                    callers[group["rpc"].split(".")[0]].append(
                        {
                            "call": event["call"],
                            "visible_from": event["visible_from"],
                            "rpc": group["rpc"],
                            "code": group["code"],
                        }
                    )

    observations = []
    for row, pair in query_review._linked_queries(raw, trace):
        if not pair or row["category"] != "nonempty" or row["kind"] != "jq":
            continue
        params, data = pair
        if params["kind"].lower() != "services":
            continue
        item = {k: row[k] for k in ("call", "turn", "visible_from")}
        event = events[row["call"] - 1]
        if event["response"] != "verified":
            item["state"], result = "unverified", None
        else:
            item["state"], result = service_projection.assess(params, data)
        if result:
            records = result["items"]
            item["rows"] = len(records)
            item["ports"] = dict(sorted(Counter(r["ports"] for r in records).items()))
            item["differences"] = [
                {
                    **r,
                    # Strictly earlier evidence. A parallel or later tool response
                    # cannot have informed the decision to issue this query.
                    "prior_cart_calls": [c for c in callers[r["service"]] if c["visible_from"] <= row["turn"]],
                }
                for r in records
                if r["changed"] or r["ports"] == "different"
            ]
        observations.append(item)
    return observations


def reproduce():
    results = []
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("expected full FL set")
    for p in paths:
        results.extend({"run": p.stem, **row} for row in audit(holmes_io.read_response(p)))
    states = Counter(r["state"] for r in results)
    counts = Counter()
    for row in results:
        counts.update(row.get("ports", {}))
    different = [(r["run"], d) for r in results for d in r.get("differences", [])]
    summary = {
        "runs": len(paths),
        "linked_nonempty_service_queries": len(results),
        "states": dict(sorted(states.items())),
        "checked_rows": sum(counts.values()),
        "port_fields": dict(sorted(counts.items())),
        "selector_changes": sum(d["changed"] for _, d in different),
        "runs_with_selector_change": len({run for run, d in different if d["changed"]}),
    }
    return {"version": 1, "summary": summary, "observations": results}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("use a new filename")
        report = reproduce()
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            json.dump(report, output, ensure_ascii=False, allow_nan=False, indent=2)
            output.write("\n")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        parser.exit(2, "Cannot verify the FL observations or write the output.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
