"""Audit ready EndpointSlice overlaps in FL replies without exposing names of targets or addresses."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    endpoint_overlap,
    holmes_io,
    query_review,
    service_projection,
    trajectory,
    turn_replay,
)


def audit(raw):
    trace = trajectory.review(raw)
    projection = turn_replay.project(raw, trace)
    if not projection.get("available"):
        raise ValueError("unverified chronology")
    services, slices = [], []
    for row, pair in query_review._linked_queries(raw, trace):
        if not pair or row["kind"] != "jq" or row["category"] != "nonempty":
            continue
        params, data = pair
        verified = projection["events"][row["call"] - 1]["response"] == "verified"
        if (
            params["kind"].lower() == "services"
            and verified
            and (check := service_projection.summarize(params, data))
        ):
            services.append((row, {r["service"]: r for r in check["items"]}))
        if params["kind"].lower() != "endpointslices":
            continue
        result = {k: row[k] for k in ("call", "turn", "visible_from")}
        result["state"], view = endpoint_overlap.assess(params, data) if verified else ("unverified", None)
        if view:
            result.update(view)
        slices.append(result)
    for row in slices:
        if row.get("pairs"):
            endpoint_overlap.link_selectors(row, row, services)
    return slices


def reproduce():
    observations = []
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("expected full FL set")
    for path in paths:
        observations.extend({"run": path.stem, **row} for row in audit(holmes_io.read_response(path)))
    states = Counter(r["state"] for r in observations)
    pairs = [pair for row in observations for pair in row.get("pairs", [])]
    distinct = [p for p in pairs if not p["expected_same_app"]]
    timing = Counter(c["timing"] for pair in distinct for c in pair["selector_checks"])
    summary = {
        "runs": len(paths),
        "nonempty_slice_queries": len(observations),
        "states": dict(sorted(states.items())),
        "slices": sum(r.get("slices", 0) for r in observations),
        "ready_members": sum(r.get("ready_members", 0) for r in observations),
        "same_app_pairs": len(pairs) - len(distinct),
        "different_app_pairs": len(distinct),
        "different_app_pairs_with_equal_port": sum(p["with_equal_slice_port"] > 0 for p in distinct),
        "selector_checks": dict(sorted(timing.items())),
    }
    return {"version": 1, "summary": summary, "observations": observations}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("use a new filename")
        data = reproduce()
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        parser.exit(2, "Cannot verify EndpointSlice observations or write the report.\n")
    print(json.dumps(data["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
