"""Measure gains and losses under equal row caps on anonymous, projected single pages."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from itertools import chain
from pathlib import Path

from experiments.log_sample import revision as task
from experiments.log_sample import revision_score as score

_LIMITS = (1, 2, 4, 8, 12, 20)


def _protect(rows, original):
    """Retain errors and the first maximum in each latency bucket already observed."""
    keys = {}
    cut = len(rows) - task.FIRST
    for i in chain(original, range(cut, len(rows))):
        row = rows[i]
        if row[task.EVENT] == "request error":
            yield i
        if row[task.EVENT] != "request complete":
            continue
        if row[task.STATUS] >= 400:
            yield i
            continue
        key = row[task.METHOD], row[task.PATH], row[task.STATUS], row[task.MS] >= 180
        if key not in keys or row[task.MS] > rows[keys[key]][task.MS]:
            keys[key] = i
    yield from keys.values()


def guarded(rows, preference, limit):
    """Use spare slots for extremes without dropping protected evidence from the original view."""
    original = task.pick(rows, preference, False, limit=limit)
    if not original:
        return original
    order = chain(_protect(rows, original), task._extremes(rows), task._priority(rows, preference))
    candidate = task._fill(rows, order, limit)
    return original if len(candidate) < len(original) else candidate


def _available(rows, extra, top):
    seen = set(range(len(rows) - task.FIRST, len(rows))).union(extra)
    evidence, peak = score._evidence(rows, seen)
    kinds = {name for name, group in zip(score._KINDS, evidence, strict=True) if group}
    return kinds, int(top is not None and peak == top)


def compare(rows, preference, limit):
    """Count a target once per page, separating the full-page maximum from ordinary evidence."""
    all_groups, top = score._evidence(rows, range(len(rows)))
    start, peak = _available(rows, (), top)
    hidden = sum(map(bool, all_groups)) - len(start)
    counts = Counter(pages=1, hidden=hidden, hidden_peak=int(top is not None) - peak)
    choices = {
        "original": task.pick(rows, preference, False, limit=limit),
        "reserve": task.pick(rows, preference, True, limit=limit),
        "protected": guarded(rows, preference, limit),
    }
    baseline, old_peak = _available(rows, choices["original"], top)
    for key, extra in choices.items():
        size = len(task._display(rows, extra).encode())
        task._require(size <= task.CAP and len(extra) <= limit)
        found, got_peak = _available(rows, extra, top)
        counts[key + "_lines"] += len(extra)
        counts[key + "_bytes"] += size
        counts[key + "_found"] += len(found - start)
        counts[key + "_peak"] += got_peak - peak
        counts[key + "_gain"] += len(found - baseline)
        counts[key + "_loss"] += len(baseline - found)
        counts[key + "_peak_gain"] += int(got_peak > old_peak)
        counts[key + "_peak_loss"] += int(got_peak < old_peak)
        if key == "protected":
            task._require(baseline <= found and got_peak >= old_peak)
    return counts


def replay():
    counts = Counter()
    pages = list(task._available(counts))
    result = {}
    for limit in _LIMITS:
        for mode in "PDT":
            groups = {"first": Counter(), "later": Counter()}
            for rows, first in pages:
                groups["first" if first else "later"].update(compare(rows, mode, limit))
            result[f"{mode}-{limit}"] = {**groups, "all": groups["first"].copy()}
            result[f"{mode}-{limit}"]["all"].update(groups["later"])
    return {"pages": counts, "groups": result}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path)
    args = cli.parse_args(argv)
    result = replay()
    if args.out:
        task.write(args.out, json.dumps(result, sort_keys=True, indent=2) + "\n")
    print(result["pages"])
    for label, groups in result["groups"].items():
        v = groups["all"]
        print(
            label,
            *(
                tuple(v[prefix + "_" + m] for m in ("found", "peak", "loss", "peak_loss"))
                for prefix in ("original", "reserve", "protected")
            ),
        )


if __name__ == "__main__":
    main()
