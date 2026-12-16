"""Audit exclusion risks using only the fixed learning set. Never run any historical expression."""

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
    cart_exclusion,
    holmes_io,
    log_control,
    log_pages,
    log_stages,
    trajectory,
    turn_replay,
)


def audit(raw, *, include_retry=False):
    trace = trajectory.review(raw)
    projection = turn_replay.project(raw, trace)
    args, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, args, allow_abstain=True, conflicts=conflicts)
    if not events or not projection.get("available"):
        raise ValueError("unverified chronology")
    hits = {}
    states = Counter()
    for event in events:
        if event["tool"] != "fetch_pod_logs":
            continue
        i = event["call"]
        params = args.get(i)
        if log_stages._scope(params) != "frontend" or not log_control._identified(
            "boutique", params["pod_name"], "frontend"
        ):
            continue
        if not params["exclude_filter"]:
            states["no_exclusion"] += 1
        elif not cart_exclusion._terms(params):
            states["unsupported"] += 1
        elif risk := cart_exclusion.inspect(params):
            states["risk"] += 1
            hits[i] = {**{key: event[key] for key in ("call", "turn", "visible_from")}, **risk}
        else:
            states["no_error_prefix_overlap"] += 1
    for event, body, footer, _ in log_pages.validated_pages(raw, events, args, ("frontend",)):
        i = event["call"]
        if (
            i not in hits
            or i in conflicts
            or projection["events"][i - 1]["response"] != "verified"
            or not log_pages.archived_output(raw["tool_calls"][i - 1], body, footer, args[i])
        ):
            continue
        if observed := cart_exclusion.reply(args[i], body + footer):
            hits[i]["reply"] = observed
            if include_retry:
                from triage import cart_exclusion_retry

                if plan := cart_exclusion_retry.plan(args[i], body + footer):
                    hits[i]["retry"] = plan
    return states, list(hits.values())


def reproduce(*, include_retry=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("expected full FL set")
    states, results = Counter(), []
    for p in paths:
        counts, rows = audit(holmes_io.read_response(p), include_retry=include_retry)
        states.update(counts)
        results.extend({"run": p.stem, **r} for r in rows)
    report = {
        "version": 2 if include_retry else 1,
        "summary": {
            "runs": len(paths),
            "scoped_frontend_calls": sum(states.values()),
            "states": dict(sorted(states.items())),
            "runs_with_risk": len({r["run"] for r in results}),
            "ping_overlap": sum(r["ping_overlap"] for r in results),
            "linked_pages_with_counts": sum("reply" in r for r in results),
            "with_unpaired": sum("unpaired" in r.get("reply", {}) for r in results),
        },
        "observations": results,
    }
    if include_retry:
        report["summary"]["after_reply"] = dict(
            sorted(Counter(row["retry"]["action"] for row in results if "retry" in row).items())
        )
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--retry", action="store_true", help="check a narrower exclusion without running a query"
    )
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("choose an unused filename")
        report = reproduce(include_retry=True) if args.retry else reproduce()
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    except (OSError, TypeError, KeyError, ValueError, RecursionError):
        parser.exit(2, "Cannot verify frontend exclusions or write the report.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
