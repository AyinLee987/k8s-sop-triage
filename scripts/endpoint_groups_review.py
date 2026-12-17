"""Count per-trace evidence groups on the fixed FL cohort, without running queries."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import endpoint_groups, holmes_io, tool_followup


def review(raw, *, detailed=False):
    view = endpoint_groups.inspect(raw, detailed=detailed)
    legacy = tool_followup.audit(raw)
    old = [r for r in legacy["rows"] if r["code"] in ("jq_index", "jq_iterate")]
    numbers = [e["call"] for g in view["groups"] for e in g["errors"]]
    if view["state"] != legacy["state"] or sorted(numbers) != sorted(r["call"] for r in old):
        raise ValueError("unaligned endpoint comparison")
    return view


def summarize(rows):
    groups = [group for row in rows for group in row["groups"]]
    pages = [page for g in groups for page in g["pages"]]
    timing = Counter(prior=0, together=0, in_flight=0, later=0)
    timing.update(t["relation"] for page in pages for t in page["timing"])
    return {
        "runs": len(rows),
        "ready": sum(view["state"] == "ready" for view in rows),
        "affected": sum(bool(view["groups"]) for view in rows),
        "errors": sum(len(g["errors"]) for g in groups),
        "groups": len(groups),
        "recurring_groups": sum(len(g["errors"]) > 1 for g in groups),
        "coverage": dict(Counter(g["coverage"] for g in groups)),
        "references": dict(timing),
        "distinct_pages": sum(len({p["call"] for g in v["groups"] for p in g["pages"]}) for v in rows),
    }


def audit(*, detailed=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("expected the full FL cohort")
    result = summarize([review(holmes_io.read_response(path), detailed=detailed) for path in paths])
    if detailed:
        result["port_fields"] = "requested"
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--port-fields", action="store_true", help="distinguish explicit port attributes")
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            raise ValueError("expected a new output")
        report = audit(detailed=args.port_fields)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, allow_nan=False, indent=2, sort_keys=True) + "\n")
    except (OSError, *endpoint_groups._INVALID):
        parser.exit(2, "Could not verify grouped endpoint review.\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
