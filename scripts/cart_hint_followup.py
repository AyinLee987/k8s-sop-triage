"""Count actions following verified cart hints, or align hypothetical hints with unchanged historical actions."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import cart_feedback, cart_hint_followup, holmes_io


def _counts(rows, field):
    return dict(sorted(Counter(row[field] for row in rows if field in row).items()))


def _recovery_summary(checks):
    targets = [r for c in checks for r in c["requests"]]
    pages = {
        (c["run"], r["evidence"]["call"]) for c in checks for r in c["requests"] if r["state"] == "recovered"
    }
    found = [r["evidence"] for r in targets if r["state"] == "recovered"]
    return {
        "requests": len(targets),
        "by_state": _counts(targets, "state"),
        "recovered_requests": len(found),
        "recovered_pages": len(pages),
        "recovered_runs": len({run for run, _ in pages}),
        "by_method": _counts(found, "method"),
        "by_rpc": _counts(found, "rpc"),
    }


def report(*, archive=None, simulate=None, recovery=False):
    if type(recovery) is not bool:
        raise ValueError("recovery must be a boolean")
    if (archive is None) == (simulate is None):
        raise ValueError("choose one feedback source")
    if simulate is not None:
        from scripts import cart_history_repro, log_arguments_repro

        result_type = log_arguments_repro.load(simulate).result_type
        archive = trajectory_cost.DEFAULT
    checks = []
    for path in trajectory_cost.sources(archive):
        data = holmes_io.read_response(path)
        if simulate is not None:
            data, _ = cart_history_repro.audit(data, result_type)
        if recovery:
            from triage import cart_hint_recovery

            hints, requests = cart_hint_recovery.followup(data)
            checks.append({"run": path.stem, "hints": hints, "requests": requests})
        else:
            checks.append({"run": path.stem, "hints": cart_hint_followup.audit(data)})
    rows = [row for check in checks for row in check["hints"]]
    # Several replies may first be visible at the same model decision.
    decisions = {(check["run"], row["visible_from"]): row["next"] for check in checks for row in check["hints"]}
    return {
        "version": 1,
        "mode": cart_feedback.MODE,
        "source": "simulated_headers_unchanged_actions" if simulate is not None else "archive",
        "summary": {
            **({"recovery": _recovery_summary(checks)} if recovery else {}),
            "runs": len(checks),
            "runs_with_hints": sum(bool(c["hints"]) for c in checks),
            "hints": len(rows),
            "by_kind": _counts(rows, "kind"),
            "decisions_with_new_hints": len(decisions),
            "next_decision": dict(sorted(Counter(decisions.values()).items())),
            "ping_matches": _counts(rows, "match"),
            "retry_outcomes": _counts(rows, "outcome"),
            "comparisons_with_resolved": sum(bool(r.get("evidence", {}).get("resolved")) for r in rows),
        },
        "checks": checks,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--archive", type=Path, help="one FL experiment answer or a complete FL experiment directory"
    )
    source.add_argument(
        "--simulate", type=Path, help="pinned Holmes source for offline controls on historical FL"
    )
    parser.add_argument("--out", type=Path, required=True, help="new local JSON file")
    parser.add_argument(
        "--recovery",
        action="store_true",
        help="also count first verified caller pairs, including different query strategies",
    )
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose an unused output file")
    try:
        result = report(archive=args.archive, simulate=args.simulate, recovery=args.recovery)
        payload = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(payload + "\n")
    except (
        OSError,
        ImportError,
        AttributeError,
        KeyError,
        TypeError,
        ValueError,
        RecursionError,
        RuntimeError,
    ):
        parser.exit(2, "Cannot verify this cart hint history or write the report.\n")
    print(json.dumps({"source": result["source"], **result["summary"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
