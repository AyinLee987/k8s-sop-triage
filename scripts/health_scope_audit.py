"""Count health checks visible in the FL learning trajectories, without changing any historical measurement."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import trajectory_cost
from triage.frontend_failures import visible_log_pages
from triage.holmes_io import read_response
from triage.request_sample import page_completions
from triage.traffic_scope import HEALTH_SESSIONS, is_health, recorded_scope
from triage.trajectory import observation_events


def _add(seen, req, item):
    if seen.setdefault(req, item) != item:
        seen[req] = None  # A conflicting identifier stays ambiguous even if a third copy appears.


def _summary(seen):
    valid = [item for item in seen.values() if item]
    health = [item for item in valid if is_health(item.path, item.session)]
    slow = sum(item.ms >= 180 for item in valid)
    slow_health = sum(item.ms >= 180 for item in health)
    n, filtered = len(valid), len(valid) - len(health)

    def gates(total, count):
        return {
            "at_least_30": total >= 30,
            "at_most_2_percent_slow": count * 50 <= total if total else None,
            "over_5_percent_slow": count * 20 > total if total else None,
        }

    old = gates(n, slow)
    new = gates(filtered, slow - slow_health)
    return {
        "visible_completions": n,
        "health": len(health),
        "readiness": sum(item.session == HEALTH_SESSIONS[0] for item in health),
        "liveness": sum(item.session == HEALTH_SESSIONS[1] for item in health),
        "health_non_200": sum(item.status != 200 for item in health),
        "slow_health": slow_health,
        "remaining": filtered,
        "slow_remaining": slow - slow_health,
        "changed_checks": [key for key in old if old[key] != new[key]],
    }


def audit(records):
    """Treat these as visible fragments only. No assumed overlap with the original monitor sample."""
    union, runs = {}, []
    for name, record in records:
        if name + ".json" not in trajectory_cost.FILES or recorded_scope(record) is not None:
            raise ValueError("expected an original learning trace")
        events = observation_events(record)
        if events is None:
            raise ValueError("unverified trace")
        run, pages = {}, []
        for event, body, _ in visible_log_pages(record, events, ("frontend",)):
            page = {}
            for req, item in page_completions(record, event, body):
                for scope in (page, run, union):
                    _add(scope, req, item)
            pages.append({"call": event["call"], **_summary(page)})
        runs.append(
            {
                "trace": name,
                "pages": len(pages),
                "changed_pages": [p for p in pages if p["changed_checks"]],
                **_summary(run),
            }
        )
    return {
        "source": "visible_frontend_fragments_only",
        "traces": len(runs),
        "affected_traces": sum(bool(row["health"]) for row in runs),
        "pages": sum(row["pages"] for row in runs),
        "distinct": _summary(union),
        "runs": runs,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Optional new file for aggregate evidence")
    args = parser.parse_args(argv)
    try:
        paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
        report = audit((p.stem, read_response(p)) for p in paths)
        payload = json.dumps(report, indent=2) + "\n"
        if args.out is None:
            print(payload, end="")
        else:
            with args.out.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(payload)
    except (OSError, ValueError, KeyError, RecursionError, TypeError):
        parser.exit(2, "Cannot audit these learning traces or create the output file.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
