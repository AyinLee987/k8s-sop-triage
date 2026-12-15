"""Reproduce private EndpointSlice audit counts for the original FL cohort. No jq or cluster needed."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import endpoint_query, holmes_io, trajectory


def summarize(rows):
    issues = [row for row in rows if row["review"] == "check"]
    missing = [row for row in issues if row["issue"] == "port_missing"]
    return {
        "queries": len(rows),
        "runs": len({r["run"] for r in rows}),
        "by_reply": dict(sorted(Counter(r["category"] for r in rows).items())),
        "by_review": dict(sorted(Counter(r["review"] for r in rows).items())),
        "flagged_runs": len({r["run"] for r in issues}),
        "by_issue": dict(sorted(Counter(r["issue"] for r in issues).items())),
        "nested_port_fields": {
            "null": sum(r["endpoint_rows"] for r in missing if r["access"] == "plain"),
            "empty_array": sum(r["endpoint_rows"] for r in missing if r["access"] == "optional"),
        },
        "queries_with_ports_in_same_reply": sum(bool(r["slices_with_ports"]) for r in missing),
        "slices_with_ports_in_same_reply": sum(r["slices_with_ports"] for r in missing),
        "index_errors_also_reading_nested_ports": sum(r.get("also_reads_nested_ports", False) for r in issues),
        "later_address_only_edits": sum("later" in r for r in issues),
    }


def reproduce():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("incomplete learning cohort")
    rows = []
    for path in paths:
        raw = holmes_io.read_response(path)
        trace = trajectory.review(raw)
        rows.extend({"run": path.stem, **r} for r in endpoint_query.assess(raw, trace))
    return {
        "version": 1,
        "runs": len(paths),
        "note": "只计已配对并可核对的 discovery.k8s.io/v1 EndpointSlice jq 查询。端点记录可重复。未判断的表达式不计作正确。未执行历史查询。",
        "summary": summarize(rows),
        "calls": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("use a new filename")
        result = reproduce()
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except (ValueError, TypeError, KeyError, RecursionError, OSError):
        parser.exit(2, "Cannot verify local FL inputs or write a new EndpointSlice review.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
