"""Count decisions and tool context after the first visible Service observations on FL."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import query_exposure, trajectory_cost
from triage import (
    grading_feedback,
    holmes_io,
    service_log_followup,
    service_milestones,
    trajectory,
)

_KEYS = ("selector", "shared", "aligned")


def _after(rows, turns, visible):
    """A decision at V can use the entire previous batch. Reuse of it starts at V+1."""
    if type(visible) is not int or not 1 <= visible <= turns:
        raise ValueError("invalid evidence turn")
    known = [r for r in rows if r["turn"] < visible]
    new = [r for r in rows if r["turn"] >= visible]
    basis = sum(r["tokens_once"] for r in known)
    new_once = sum(r["tokens_once"] for r in new)
    new_reused = sum(r["reused"] for r in new)
    carried = basis * (turns - visible)
    return {
        "later_decisions": turns - visible,
        "later_tool_batches": len({r["turn"] for r in new}),
        "requests": len(new),
        "tools": dict(sorted(Counter(r["tool"] for r in new).items())),
        "repeated_request": sum(bool(r["prior_sent"]) for r in new),
        "unparsed": sum(r["argument_change"] in ("invalid", "unavailable") for r in new),
        "visible_tokens": basis,
        "carried": carried,
        "new_once": new_once,
        "new_reused": new_reused,
        "subsequent_tool_context": carried + new_once + new_reused,
    }


def audit(raw, *, with_logs=False):
    if grading_feedback.FIELDS.intersection(raw):
        raise ValueError("not an original run")
    report = service_milestones.inspect(raw)
    usage, rows = trajectory_cost.audit(raw, request_audit=True)
    turns = report["turns"]
    count = len(raw["tool_calls"])
    costs = query_exposure._index(rows, count)
    trace = trajectory.review(raw)
    events = query_exposure._index(trace["events"], count)
    if (
        usage["tool_context_mismatches"]
        or usage["llm_calls"] != turns
        or len(costs) != count
        or events.keys() != costs.keys()
    ):
        raise ValueError("unverified context accounting")
    for call, row in costs.items():
        event = events[call]
        if (
            event["turn"] != row["turn"]
            or event["visible_from"] != row["turn"] + 1
            or event["tool"] != row["tool"]
            or row["uses"] != turns - row["turn"]
        ):
            raise ValueError("unverified tool timing")
    for point in report["first"].values():
        point["followup"] = _after(rows, turns, point["visible_from"])
    if with_logs:
        point = report["first"].get("aligned")
        report["logs"] = []
        if point:
            logs = service_log_followup.inspect(raw, trace, point["visible_from"])
            expected = {
                n
                for n, row in costs.items()
                if row["turn"] >= point["visible_from"] and row["tool"] == "fetch_pod_logs"
            }
            if set(query_exposure._index(logs, count)) != expected:
                raise ValueError("inconsistent follow-up log count")
            for row in logs:
                costs_row = costs[row["call"]]
                row.update(tokens_once=costs_row["tokens_once"], exposure=costs_row["exposure"])
            report["logs"] = logs
    return report


def cohort(runs):
    summary = {
        "runs": len(runs),
        "expected_shared_pairs": sum(r["expected_shared_pairs"] for r in runs.values()),
    }
    for key in _KEYS:
        by_tool, totals = Counter(), Counter()
        count = 0
        for run in runs.values():
            if key not in run["first"]:
                continue
            count += 1
            row = run["first"][key]["followup"]
            by_tool.update(row["tools"])
            totals.update({k: v for k, v in row.items() if k != "tools"})
        summary[key] = {"runs": count, "tools": dict(sorted(by_tool.items())), **totals}
    return summary


def reproduce(*, with_logs=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("incomplete cohort")
    runs = {p.stem: audit(holmes_io.read_response(p), with_logs=with_logs) for p in paths}
    summary = cohort(runs)
    if with_logs:
        summary["logs"] = service_log_followup.summary([row for run in runs.values() for row in run["logs"]])
    return {"version": 2 if with_logs else 1, "summary": summary, "runs": runs}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--logs", action="store_true", help="check log receipts after both observations")
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(with_logs=args.logs)
        text = json.dumps(report, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(text)
    except (
        ValueError,
        KeyError,
        IndexError,
        TypeError,
        RecursionError,
        OverflowError,
        AttributeError,
        OSError,
    ):
        cli.exit(2, "Unable to verify the FL observations or write the report.\n")
    print(json.dumps(report["summary"], allow_nan=False))


if __name__ == "__main__":
    main()
