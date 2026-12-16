"""Report actions and observed evidence after verified hints. Never replay a stored request."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import coach_feedback, coach_followup, holmes_io


def _counts(values):
    return dict(sorted(Counter(values).items()))


def summarize(checks):
    """Hints, model decisions and later calls have different denominators."""
    rows = [row for check in checks for row in check["rows"]]
    links = [(n, link) for n, check in enumerate(checks) for row in check["rows"] for link in row["later"]]
    evidence = [(n, link) for n, link in links if link["evidence"] != "none"]
    return {
        "runs": len(checks),
        "with_hints": sum(bool(check["hints"]) for check in checks),
        "hints": len(rows),
        "by_code": _counts(row["code"] for row in rows),
        "decisions_with_hints": sum(len({r["visible_from"] for r in c["rows"]}) for c in checks),
        "next_by_hint": _counts(row["next"] for row in rows),
        "previews": sum(row["action"] == "preview" for row in rows),
        "with_earlier_match": sum(bool(row["earlier"]) for row in rows),
        "with_later_match": sum(any(r["same_preview"] for r in row["later"]) for row in rows),
        "with_immediate_match": sum(
            any(r["same_preview"] and r["turn"] == row["visible_from"] for r in row["later"]) for row in rows
        ),
        "with_repeat": sum(any(r["repeat"] for r in row["later"]) for row in rows),
        "with_repeated_error": sum(any(r["same_error"] for r in row["later"]) for row in rows),
        "later_links": len(links),
        "later_calls": sum(c["later_calls"] for c in checks),
        "shared_calls": sum(len(c["shared_calls"]) for c in checks),
        "matching_calls": len({(n, r["call"]) for n, r in links if r["same_preview"]}),
        "repeat_calls": len({(n, r["call"]) for n, r in links if r["repeat"]}),
        "evidence_state": _counts(r["evidence_state"] for r in rows),
        "evidence_links": _counts(r["evidence"] for _, r in evidence),
        "evidence_calls": len({(n, r["call"]) for n, r in evidence}),
    }


def report(*, archive=None, simulate=None):
    if (archive is None) == (simulate is None):
        raise ValueError("choose one feedback source")
    if simulate is not None:
        from scripts import coach_history_repro, log_arguments_repro

        result_type = log_arguments_repro.load(simulate).result_type
        archive = trajectory_cost.DEFAULT
    paths = trajectory_cost.sources(archive)
    if simulate is not None and tuple(path.name for path in paths) != trajectory_cost.FILES:
        raise ValueError("incomplete reference cohort")
    checks = []
    for path in paths:
        raw = holmes_io.read_response(path)
        if simulate is not None:
            raw, _ = coach_history_repro.audit(raw, result_type)
        checks.append({"run": path.stem, **coach_followup.audit(raw)})
    return {
        "version": 1,
        "mode": coach_feedback.MODE,
        "source": "simulated_headers_unchanged_actions" if simulate is not None else "archive",
        "summary": summarize(checks),
        "checks": checks,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--archive", type=Path, help="one verified FL answer or the complete FL pilot directory"
    )
    source.add_argument(
        "--simulate", type=Path, help="local pinned Holmes source, unchanged historical actions"
    )
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose an unused output file")
    try:
        result = report(archive=args.archive, simulate=args.simulate)
        payload = json.dumps(result, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(payload)
    except Exception:  # noqa: BLE001 - never show local paths, archived messages or query errors
        cli.exit(2, "Cannot verify this coach history or write the comparison.\n")
    print(json.dumps({"source": result["source"], **result["summary"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
