"""Separate clock resolution, retry width and direction on synthetic empty windows.

Recheck each small control with pinned code. Separately enumerate fixed, simple
integer clocks and compare to the strongest constant action in that matrix.
"""

from __future__ import annotations

import argparse
import json
import sys
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_neighbor_controls as controls
from scripts import log_neighbor_repro as capture
from scripts import log_neighbor_trial as trial
from triage import log_neighbors
from triage.log_precision import MODE

_WIDE = (1000, 1000)


def _options(summary, limit, unit):
    """No future rows, case identity, clock values or labels reach this decision."""
    plan = log_neighbors.suggest(summary, limit=limit, quantum_ms=unit)
    if plan and max(plan.values()) <= 1000:
        step = plan["before_ms"], plan["after_ms"]
    else:
        step = _WIDE
    result = {
        "wide": _WIDE,
        "same_width_both": (max(step),) * 2,
        "same_direction_wide": tuple(1000 * int(bool(v)) for v in step),
        "policy": step,
    }
    if unit == 1:
        result["short"] = (100, 100)
        # This arm only needs one bit from the original text matches.
        near = bool(summary["before"][0] or summary["after"][0])
        result["simple"] = (100, 100) if near else _WIDE
    else:
        # Even with tied nearest buckets, the wider control will certainly
        # miss if its whole display is occupied by more distant later rows.
        evicted = summary["before"][0] > 0 and summary["after"][1] >= limit
        result["simple"] = (1000, 0) if evicted else _WIDE
    return result


def _pairs(bits):
    """All comparisons have identical denominators, including abstentions."""
    actual = bits["policy"]
    data = {}
    for name, other in bits.items():
        matches = list(zip(other, actual, strict=True))
        data[name] = {
            "hits": sum(other),
            "both": sum(a and b for a, b in matches),
            "neither": sum(not a and not b for a, b in matches),
            "policy_only": sum(not a and b for a, b in matches),
            "control_only": sum(a and not b for a, b in matches),
        }
    return data


def _pinned(api, unit):
    bits = {}
    rows = {}
    for name, streams in trial.CASES.items():
        first = capture.trial(api, *streams)
        summary = trial._evidence(api, first)
        options = _options(summary, 1, unit)
        options["request_short"] = (100, 100)
        checks = {}
        for arm, (before, after) in options.items():
            # Each arm uses its own copy of the first request. Do not key
            # a prediction on rerunning a query after seeing a result.
            if arm != "policy":
                prefix = capture.trial(api, *streams)
                if prefix["page"] != first["page"] or prefix["params"] != first["params"]:
                    raise ValueError("unequal prefixes")
            reply = capture.trial(api, *streams, start=-before, end=1000 + after)
            effective = [-reply["applied"][0], reply["applied"][1] - 1000]
            if arm != "request_short" and effective != [before, after]:
                raise ValueError("unrepresentable width")
            nearest = min(max(-t, t - 1000) for t in sum(streams, ()))
            hit = any(max(-t, t - 1000) == nearest for t in reply["kept"])
            bits.setdefault(arm, []).append(hit)
            checks[arm] = {"requested_ms": [before, after], "expanded_ms": effective, "hit": hit}
        rows[name] = checks
    return {"count": len(rows), "comparisons": _pairs(bits), "cases": rows}


def _matrix(groups, limit, unit):
    # All representable constant windows up to one second are equivalent to
    # these actions on this grid. Each edge only changes membership at a row.
    widths = {0}
    for distance in controls._DISTANCES:
        if distance <= 1000:
            widths.add(((distance + unit - 1) // unit) * unit)
    fixed = {k: [] for k in product(sorted(widths), repeat=2) if k != (0, 0)}
    bits = {}
    changed = 0
    for counts, batches in groups.items():
        summary = {"before": list(counts[:5]), "after": list(counts[5:])}
        actions = _options(summary, limit, unit)
        if actions["policy"] != _WIDE:
            changed += len(batches)
        for batch in batches:
            # Compute the display from every constant arm, then look up
            # which action each policy took. No counter-derived target label.
            for step, flags in fixed.items():
                flags.append(controls._seen(batch, *step, limit))
            for name, step in actions.items():
                bits.setdefault(name, []).append(fixed[step][-1])
    winners = max(sum(flags) for flags in fixed.values())
    best = [step for step in fixed if sum(fixed[step]) == winners]
    # Ties are reported. The first action in ascending order determines the
    # paired win/loss counts, not just the largest aggregate.
    bits["best_constant"] = fixed[best[0]]
    return {
        "limit": limit,
        "count": len(bits["policy"]),
        "directed": changed,
        "constant_actions": len(fixed),
        "best_constant_ms": [list(k) for k in best],
        "comparisons": _pairs(bits),
    }


def reproduce(source):
    api = capture.pinned._load(source)
    groups = controls._groups(4)
    modes = {}
    for mode, unit in (("upstream", 1000), (MODE, 1)):
        if unit == 1:
            capture.pinned.install(api.filter_logs.__globals__)
            capture.pinned.check_loaded(api)
        modes[mode] = {
            "pinned": _pinned(api, unit),
            "enumerated": [_matrix(groups, cap, unit) for cap in (1, 2, 3, 4)],
        }
    return {
        "version": 2,
        "synthetic": True,
        "sha": capture.pinned.SHA,
        "max_expansion_per_side_ms": 1000,
        "queries_per_arm": 2,
        "modes": modes,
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
        cli.exit(2, "Cannot verify log retry comparisons or write the report.\n")
    print(
        json.dumps(
            {
                k: {label: counts["hits"] for label, counts in v["pinned"]["comparisons"].items()}
                for k, v in data["modes"].items()
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
