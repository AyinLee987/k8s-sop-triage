"""Synthetic two-snapshot retries. Choose on old evidence, score on the next input.

These are constructed streams, not a model of Kubernetes retention or frequency.
D replaces a timestamp deliberately. Unique relative times serve as private row
identities across snapshots. A newly visible in-window match has distance zero.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_neighbor_repro as frames
from scripts.log_neighbor_trial import _evidence
from triage import log_neighbors
from triage.log_precision import MODE

_FIRST = ((-50,), (1900,))
_SHARED = {
    "A": ("unchanged", _FIRST),
    "B": ("one_restart", ((1900,), (121000,))),
    "C": ("two_restarts", ((121000,), (124000,))),
    "D": ("synthetic_replacement", ((-50,), (1020,))),
    "drop_previous": ("previous_missing", ((), (1900,))),
}
# Separate prefix at +1 second. The second case models a late-visible match
# on the inclusive right endpoint, not a claim about real collection order.
_APPEND = {
    "just_after": ("append_after", ((-50,), (1020,))),
    "right_endpoint": ("append_at_endpoint", ((-50,), (1000,))),
}
_OUTCOMES = {
    (True, True): "retained",
    (False, True): "gained",
    (True, False): "lost",
    (False, False): "both_missed",
}


def _require(condition):
    if not condition:
        raise ValueError("inconsistent synthetic snapshot control")


def _read(api, streams, seconds, start=0, end=1000):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(frames.pinned.BASE.timestamp() + seconds, tz)

    with patch.object(frames, "_Clock", Clock):
        result = frames.trial(api, *streams, start=start, end=end, limit=1)
    _require(result["applied"] == [start, end])
    return result


def _nearest(points):
    distances = [max(0, -t, t - 1000) for t in points]
    _require(len(set(points)) == len(points) and distances.count(min(distances)) == 1)
    return points[distances.index(min(distances))]


def _score(result, points, old, nearest):
    # Verify against this retry's exact synthetic rows. Old bounds are not
    # a validity check on a new pair of current and previous sources.
    left, right = result["applied"]
    available = sorted(t for t in points if left <= t <= right)
    kept = result["kept"]
    _require(result["eligible"] == len(available) and kept == available[-1:])
    return {
        "eligible": result["eligible"],
        "shown": len(kept),
        "old_nearest_shown": old in kept,
        "nearest_shown": nearest in kept,
        "in_window_shown": any(0 <= t <= 1000 for t in kept),
    }


def _totals(rows):
    counts = {key: sum(r["outcome"] == key for r in rows) for key in _OUTCOMES.values()}
    return {
        "cases": len(rows),
        **counts,
        "baseline_hits": counts["retained"] + counts["lost"],
        "policy_hits": counts["retained"] + counts["gained"],
        "old_nearest_retained": sum(r["old_nearest_retained"] for r in rows),
        "window_nonempty": sum(r["in_window"] > 0 for r in rows),
    }


def _group(api, quantum, first, seconds, changes):
    # Compute a single decision from the common prefix before any new fetch.
    initial = _read(api, first, seconds)
    summary = _evidence(api, initial)
    plan = log_neighbors.suggest(summary, limit=initial["params"]["limit"], quantum_ms=quantum)
    _require(plan == {"before_ms": 1000 if quantum == 1000 else 100, "after_ms": 0})
    old = _nearest(first[0] + first[1])
    rows, pages = {}, {}
    for key, (change, streams) in changes.items():
        points = streams[0] + streams[1]
        nearest = _nearest(points)
        base = _read(api, streams, 125, -1000, 2000)
        policy = _read(api, streams, 125, -plan["before_ms"], 1000 + plan["after_ms"])
        pages[key] = [r["page"].encode("utf8") for r in (base, policy)]
        baseline_score = _score(base, points, old, nearest)
        policy_score = _score(policy, points, old, nearest)
        rows[key] = {
            "change": change,
            "next_rows": len(points),
            "old_nearest_retained": old in points,
            "nearest": "before" if nearest < 0 else "after" if nearest > 1000 else "inside",
            "in_window": sum(0 <= t <= 1000 for t in points),
            "baseline": baseline_score,
            "policy": policy_score,
            "outcome": _OUTCOMES[baseline_score["nearest_shown"], policy_score["nearest_shown"]],
        }
    group = {
        "initial_rows": len(initial["input"]),
        "policy_expansion": plan,
        "totals": _totals(rows.values()),
        "cases": rows,
    }
    if "D" in rows:
        checks = {
            "A_D_baseline": pages["A"][0] == pages["D"][0],
            "A_D_policy": pages["A"][1] == pages["D"][1],
            "B_C_policy": pages["B"][1] == pages["C"][1],
        }
        _require(
            all(checks.values())
            and rows["A"]["nearest"] == "before"
            and rows["D"]["nearest"] == "after"
            and [rows[k]["outcome"] for k in ("A", "D")] == ["gained", "lost"]
            and [rows[k]["outcome"] for k in ("B", "C")] == ["lost", "both_missed"]
        )
        group["identical_retry_pages"] = checks
    return group


def _study(api, quantum):
    shared = _group(api, quantum, _FIRST, 120, _SHARED)
    append = _group(api, quantum, ((-50,), ()), 1, _APPEND)
    rows = [*shared["cases"].values(), *append["cases"].values()]
    return {"shared": shared, "append": append, "totals": _totals(rows)}


def reproduce(source):
    api = frames.pinned._load(source)
    original = _study(api, 1000)
    frames.pinned.install(api.filter_logs.__globals__)
    frames.pinned.check_loaded(api)
    fixed = _study(api, 1)
    return {
        "version": 1,
        "sha": frames.pinned.SHA,
        "synthetic": True,
        "display_limit": 1,
        "baseline_expansion": {"before_ms": 1000, "after_ms": 1000},
        "modes": {"upstream": original, MODE: fixed},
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
        text = json.dumps(data, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text + "\n")
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        cli.exit(2, "Cannot verify synthetic log snapshot controls or write the report.\n")
    print(json.dumps({name: mode["totals"] for name, mode in data["modes"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
