"""Compare two first-tool candidate rules on the fixed FL learning traces. No grading or execution."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_pairs, trajectory_cost
from triage import grading_feedback, holmes_io, tool_localization, trajectory


def _relation(old, new):
    if not old or not new:
        return "previous_only" if old else "evidence_only" if new else "neither"
    if new[0]["turn"] != old[0]["turn"]:
        return "earlier" if new[0]["turn"] < old[0]["turn"] else "later"
    a, b = ({r["call"] for r in candidates} for candidates in (old, new))
    if a == b:
        return "same_calls"
    return "overlap" if a & b else "same_turn_disjoint"


def _candidate(raw):
    if grading_feedback.verified_assignment(raw):
        raise ValueError("expected unassisted traces")
    result = tool_localization.locate(raw)
    previous = trajectory.review(raw)
    old = review_pairs._suspects(previous) if previous["state"] in ("review", "no_flags") else []
    relation = _relation(old, result["first"]) if result["state"] == "ready" else "abstain"
    return {"previous": old, "relation": relation, **result}


def _counts(values):
    return dict(sorted(Counter(values).items()))


def _summarize(rows):
    hits = [h for row in rows for h in row["hits"]]
    return {
        "runs": len(rows),
        "states": _counts(row["state"] for row in rows),
        "previous_with_candidates": sum(row["state"] == "ready" and bool(row["previous"]) for row in rows),
        "with_candidates": sum(bool(row["first"]) for row in rows),
        "tied_first": sum(len(row["first"]) > 1 for row in rows),
        "different_first_visible": sum(row["first"] != row["first_visible"] for row in rows),
        "relations": _counts(row["relation"] for row in rows),
        "calls": len(hits),
        "by_code": _counts(item["code"] for item in hits),
        "by_basis": _counts(item["basis"] for item in hits),
        "withheld": dict(sorted(sum((Counter(row["withheld"]) for row in rows), Counter()).items())),
    }


def _frozen(rows):
    """Join only after all localizations are complete. No file-level grade is returned."""
    from scripts import review_audit

    labels = review_audit.match(
        holmes_io.read_response(review_audit.GRADES / "grades_final.json")["runs"],
        holmes_io.read_response(review_audit.GRADES / "blind_key.json"),
    )
    if labels.keys() != {r["run"] + ".json" for r in rows}:
        raise ValueError("incomplete labels")
    evidence = {key: [] for key in ("both", "previous_only", "evidence_only", "neither", "abstain")}
    for row in rows:
        group = "both" if row["first"] and row["previous"] else row["relation"]
        evidence[group].append(labels[row["run"] + ".json"]["passed"])
    return {
        label: {"passed": sum(group), "failed": len(group) - sum(group)} for label, group in evidence.items()
    }


def audit(*, with_grades=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("expected the full FL learning cohort")
    rows = [{"run": p.stem, **_candidate(holmes_io.read_response(p))} for p in paths]
    summary = _summarize(rows)
    if with_grades:
        summary["frozen_verdicts"] = _frozen(rows)
    return {"version": 1, "summary": summary, "checks": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True, help="new local report file")
    parser.add_argument("--with-grades", action="store_true", help="add only aggregate historical verdicts")
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output file")
    try:
        result = audit(with_grades=args.with_grades)
        payload = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(payload + "\n")
    except (OSError, KeyError, AttributeError, TypeError, ValueError, RecursionError):
        parser.exit(2, "Cannot audit the learning cohort or write the report.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
