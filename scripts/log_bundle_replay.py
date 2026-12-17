"""Measure request groups and message coverage under the same per-run citation budget."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_investigation_replay as study
from scripts import log_pair_limit, trajectory_cost
from scripts import log_request_replay as replay
from scripts import log_second_page_replay as source
from triage import holmes_io, log_bundle, log_excerpt, retained_requests


def _check(bodies, requests, n, cap, first, pool, screen, scope):
    lines = [s.splitlines() for s in bodies]
    positions = set(screen.indexes)
    source._require(tuple(sorted(positions)) == screen.indexes and len(positions) <= 2 * n)
    text = []
    for p, i in screen.indexes:
        source._require(
            type(p) is int and type(i) is int and 0 <= p < len(lines) and 0 <= i < len(lines[p]) - n
        )
        text.append(f"[p{p + 1} l{i + 1}] {lines[p][i]}")
    payload = "\n".join(text)
    source._require(type(screen.bytes) is int and screen.bytes == len(payload.encode("utf8")) <= cap)
    source._require(screen.extract(bodies) == payload)
    outside = positions - pool
    if scope == "pool":
        source._require(not outside)
    if scope is None:
        source._require(not outside)
        return
    joined = first | positions
    # Test the final coordinates independently of the allocator's internal groups.
    protected = {item.number for item in requests if item.error}
    for item in requests:
        done = {(item.page, i) for i in item.done}
        error = {(item.page, i) for i in item.error}
        keys = done | error
        if not keys & positions:
            continue
        if item.number in protected:
            source._require(bool(done & joined and error & joined))
            if scope == "bridge":
                source._require(bool(keys & joined & (first | pool)))
                outside -= keys
        if scope == "all":
            outside -= keys
    source._require(not outside)


def _score(lines, requests, first, screen, known, initial):
    keys = set(screen.indexes)
    new = study._signals(lines[p][i] for p, i in keys) - known
    found = replay.witnesses(requests, first | keys)
    return {"types": new, **{k: found[k] - initial[k] for k in replay.KINDS}}


def _difference(screen, selected, reference):
    counts = {"bytes": screen.bytes, "lines": len(screen.indexes)}
    for kind, values in selected.items():
        ref = reference[kind]
        counts[kind] = len(values)
        counts[kind + "_hits"] = int(bool(values))
        counts[kind + "_wins"] = int(len(values) > len(ref))
        counts[kind + "_losses"] = int(len(values) < len(ref))
        counts[kind + "_added"] = len(values - ref)
        counts[kind + "_dropped"] = len(ref - values)
    return counts


def compare(bodies, requests, n, *, cap=4096):
    source_set = log_bundle.prepare(bodies, requests, n, cap=cap)
    baseline = replay._view(bodies, n, cap)
    first = baseline["first"]
    pool = baseline["pool"] - first
    source._require(source_set.first == first and source_set.pool == pool)
    screens = {}
    for mode in log_excerpt.MODES:
        screen = log_excerpt.select(bodies, n, byte_cap=cap, mode=mode)
        _check(bodies, requests, n, cap, first, pool, screen, None)
        source._require(first.union(screen.indexes) == baseline[mode])
        screens[mode] = screen
    for scope in log_bundle.SCOPES:
        for schedule in log_bundle.SCHEDULES:
            screen = log_bundle.choose(source_set, scope=scope, schedule=schedule)
            _check(bodies, requests, n, cap, first, pool, screen, scope)
            screens[scope + "_" + schedule] = screen
    # Freeze all actual selections before computing evaluation labels and ceilings.
    limits = {
        scope: log_pair_limit.limit(bodies, requests, n, cap=cap, pool=pool, scope=scope)
        for scope in log_bundle.SCOPES
    }
    source._require(limits["pool"] <= limits["bridge"] <= limits["all"])
    lines = [s.splitlines() for s in bodies]
    known = study._signals(lines[p][i] for p, i in first)
    initial = replay.witnesses(requests, first)
    labels = {key: _score(lines, requests, first, screen, known, initial) for key, screen in screens.items()}
    scores = {key: _difference(screens[key], values, labels["novel"]) for key, values in labels.items()}
    for key, stats in scores.items():
        scope = "pool" if key in log_excerpt.MODES else key.split("_")[0]
        source._require(stats["paired"] <= limits[scope])
    return limits, scores


def _totals(records):
    counts = Counter()
    data = {}
    for raw in records:
        _, bodies, requests = retained_requests.inspect(raw, counts)
        counts["runs"] += 1
        for n in source._LIMITS:
            section = data.setdefault(str(n), {"limits": Counter(), "results": {}})
            limits, scores = compare(bodies, requests, n)
            section["limits"].update(limits)
            for mode, stats in scores.items():
                section["results"].setdefault(mode, Counter()).update(stats)
    return {"version": 1, "byte_cap": 4096, "original": counts, "cohort": data}


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    source._require(tuple(p.name for p in files) == trajectory_cost.FILES)
    return _totals(holmes_io.read_response(p) for p in files)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh path")
    try:
        data = audit()
        encoded = json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as file:
            file.write(encoded)
    except (
        OSError,
        TypeError,
        ValueError,
        KeyError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        parser.exit(2, "Could not verify grouped screen replay.\n")
    print(
        json.dumps(
            [
                data["original"],
                data["cohort"]["10"]["limits"],
                data["cohort"]["10"]["results"]["bridge_balanced"],
            ]
        )
    )


if __name__ == "__main__":
    main()
