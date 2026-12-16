"""One baseline query and one retry per arm on fixed, local, synthetic log streams.

The planner gets verified counts, distance buckets and the original display
limit. Individual container times are reserved for scoring the result.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_neighbor_repro as source_trial
from triage import log_neighbors, log_stages
from triage.log_precision import MODE

# One synthetic clock, one previous and one current source. The controls
# include both sides of ambiguous pairs and cases known to require abstention.
CASES = {
    "coarse_left": ((-50,), (1900,)),
    "coarse_right": ((-900,), (1050,)),
    "far_left": ((-50,), (5100,)),
    "far_right": ((-4100,), (1050,)),
    "same_bin_left": ((-50,), (1060,)),
    "same_bin_right": ((-60,), (1050,)),
    "later_eviction": ((-800,), (1050, 1800)),
    "earlier_cluster": ((-80, -50), (1750,)),
    "later_cluster": ((-800,), (1040, 1090)),
    "overflow": ((-32000,), (45000,)),
}
_BASELINE = {"before_ms": 1000, "after_ms": 1000}


def _require(condition):
    if not condition:
        raise ValueError("inconsistent synthetic log neighbor experiment")


def _evidence(api, first):
    """Recover text matches from the SAME parsed batch. No extra log fetch."""
    params = first["params"]
    page = log_stages.parse_page(params, first["page"])
    _require(
        page
        and page["stage"] == "time"
        and first["status"] == "no_data"
        and first["eligible"] == 0
        and not first["kept"]
        and first["applied"] == [0, 1000]
        and len(first["input"]) == page["total"]
    )
    without_time = api.FetchPodLogsParams(**{**params, "start_time": None, "end_time": None, "limit": None})
    rows, n, fallback, other, removed, excluded = api.filter_logs(list(first["input"]), without_time)
    _require(
        not fallback
        and not other
        and page["matched"] == page["total"] - removed
        and page["excluded"] == excluded
        and n == len(rows) == page["outside"]
    )
    left, right = first["applied"]
    return log_neighbors.summarize(
        [row.timestamp_ms for row in rows],
        left_ms=source_trial.BASE_MS + left,
        right_ms=source_trial.BASE_MS + right,
        expected=n,
    )


def _score(api, streams, plan, summary):
    a, b = streams
    start, end = -plan["before_ms"], 1000 + plan["after_ms"]
    result = source_trial.trial(api, a, b, start=start, end=end, limit=1)
    _require(result["applied"] == [start, end])
    low, high = log_neighbors.eligible(summary, **plan)
    _require(low <= result["eligible"] <= high)

    def gap(t):
        return max(-t, t - 1000)

    nearest = min(map(gap, a + b))
    shown = result["kept"]
    _require(nearest > 0 and len(shown) <= 1)
    return {
        **plan,
        "before_limit_bounds": [low, high],
        "eligible": result["eligible"],
        "shown": len(shown),
        "nearest_shown": any(gap(t) == nearest for t in shown),
    }


def _study(api, quantum_ms):
    rows = {}
    totals = {
        "cases": 0,
        "decisions": 0,
        "abstentions": 0,
        "baseline_hits": 0,
        "policy_hits": 0,
        "gained": 0,
        "lost": 0,
    }
    for key, streams in CASES.items():
        # Independent, equal-budget arms with exactly equal first queries.
        left = source_trial.trial(api, *streams)
        right = source_trial.trial(api, *streams)
        _require(left["params"] == right["params"] and left["page"] == right["page"])
        summary = _evidence(api, right)
        plan = log_neighbors.suggest(summary, limit=right["params"]["limit"], quantum_ms=quantum_ms)
        if plan:
            _require(sum(v > 0 for v in plan.values()) == 1 and max(plan.values()) <= 1000)
        control = _score(api, streams, _BASELINE, summary)
        treatment = _score(api, streams, plan or _BASELINE, summary)
        base, changed = control["nearest_shown"], treatment["nearest_shown"]
        _require(changed if plan else treatment == control)
        totals["cases"] += 1
        totals["decisions"] += int(bool(plan))
        totals["abstentions"] += int(not plan)
        totals["baseline_hits"] += int(base)
        totals["policy_hits"] += int(changed)
        totals["gained"] += int(changed and not base)
        totals["lost"] += int(base and not changed)
        rows[key] = {
            "buckets": summary,
            "distances_ms": log_neighbors.nearest(summary),
            "decision": "directed" if plan else "fallback",
            "baseline": control,
            "policy": treatment,
        }
    _require(rows["same_bin_left"]["buckets"] == rows["same_bin_right"]["buckets"])
    return {"quantum_ms": quantum_ms, "totals": totals, "cases": rows}


def reproduce(source):
    pinned = source_trial.pinned
    api = pinned._load(source)
    before = _study(api, 1000)
    pinned.install(api.filter_logs.__globals__)
    pinned.check_loaded(api)
    fixed = _study(api, 1)
    for name, row in before["cases"].items():
        _require(row["baseline"] == fixed["cases"][name]["baseline"])
    return {
        "version": 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "queries_per_arm": 2,
        "display_limit": 1,
        "extra_local_text_passes_per_treatment": 1,
        "bucket_edges_ms": list(log_neighbors.EDGES),
        "modes": {"upstream": before, MODE: fixed},
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        data = reproduce(args.source)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(data, indent=2, allow_nan=False) + "\n")
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        cli.exit(2, "Cannot verify paired synthetic log trials or write the report.\n")
    print(json.dumps({key: mode["totals"] for key, mode in data["modes"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
