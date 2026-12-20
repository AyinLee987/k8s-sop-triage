"""Observe private cart counters with a pinned fetch and synthetic current and previous readers."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts import log_retained_repro as retained
from scripts import log_window_repro as pinned
from triage import holmes_io, log_observer

from . import cart_filter as f
from . import cart_focus as trial
from . import upstream


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return (pinned.BASE + timedelta(seconds=5)).astimezone(tz)


def _reader(api, rows, split, reads):
    def read(req, previous):
        reads.append((req, previous))
        return api.LogResult(
            logs=list(rows[:split] if previous else rows[split:]),
            error=None,
            return_code=0,
            has_multiple_containers=False,
        )

    return SimpleNamespace(_fetch_kubectl_logs=read)


def _fetch(api, args, rows, split, observe, *, reader=_reader):
    reads = []
    params = api.FetchPodLogsParams(**args)
    tool = reader(api, rows, split, reads)
    before = retained._fields(rows)
    with patch.dict(api.add_metadata.__globals__, datetime=_Clock):
        if observe:
            reply, note = log_observer.profile(api.fetch_pod_logs, tool, params, cart_pairs=True)
        else:
            reply, note = api.fetch_pod_logs(tool, params), None
    f._require(retained._fields(rows) == before and holmes_io._same_json(params.model_dump(), args))
    f._require(len(reads) == 2 and all(p is params and type(flag) is bool for p, flag in reads))
    f._require({flag for _, flag in reads} == {True, False})
    f._require(reply.status == "success" and type(reply.return_code) is int and reply.return_code == 0)
    f._require(holmes_io._same_json(reply.params, args))
    return vars(reply), note


def _rows(api, lines, order, remove):
    cleaned = [line if i not in remove else '{"message":"background"}' for i, line in enumerate(lines)]
    return retained._parse(api, f._wire(cleaned, order), f._POD)


def _variants(api, lines, order, selector, limit):
    original = _rows(api, lines, order, ())
    args, rendered, wanted = f._render(api, original, order, selector, limit)
    targets = [i for i in wanted if i != 18]
    f._require(len(targets) >= 2)
    omitted = targets[0] - 1
    # Keep container clocks, visible bytes and upstream counters unchanged.
    variants = {
        "all": (original, 0, targets),
        "one_absent": (_rows(api, lines, order, (omitted,)), 0, targets[1:]),
        "absent": (_rows(api, lines, order, (2, 6, 10, 14)), 0, []),
        "split": (original, order.index(omitted) + 1, []),
    }
    return args, rendered, len(targets), variants


def _case(api, lines, order, selector, limit):
    args, rendered, count, variants = _variants(api, lines, order, selector, limit)
    results = {}
    for key, (rows, split, kept) in variants.items():
        plain, _ = _fetch(api, args, rows, split, False)
        observed, note = _fetch(api, args, rows, split, True)
        f._require(holmes_io._same_json(plain, observed) and plain["data"] == rendered)
        expected = dict(Counter(f._OUTCOMES[i // 4][0] for i in kept))
        if kept:
            f._require(
                holmes_io._same_json(
                    note,
                    {
                        "current": "read",
                        "previous": "read",
                        "current_rows": 19,
                        "previous_rows": 0,
                        "multiple_containers": False,
                        "total": 19,
                        "check": "cart_pairs",
                        "targets": count,
                        "paired": expected,
                    },
                )
            )
        else:
            f._require(note is None)
        results[key] = sum(note["paired"].values()) if note else 0
    return count, results


def experiment(api, lines):
    f._check(lines)
    panels = {}
    for limit in (3, 60):
        groups = targets = 0
        matched = Counter()
        for _, order in trial._orders():
            for selector in trial._SELECTORS:
                count, results = _case(api, lines, order, selector, limit)
                groups += 1
                targets += count
                matched.update(results)
        panels[str(limit)] = {"groups": groups, "visible_500": targets, "pairs": dict(matched)}
    groups = sum(p["groups"] for p in panels.values())
    visible = sum(p["visible_500"] for p in panels.values())
    matched = Counter()
    for p in panels.values():
        matched.update(p["pairs"])
    f._require(groups == 64 and visible == 216)
    f._require(dict(matched) == {"all": 216, "one_absent": 152, "absent": 0, "split": 0})
    return {
        "summary": {
            "groups": groups,
            "unchanged_replies": groups * len(matched),
            "reads_per_arm": 2 * groups * len(matched),
            "visible_500_per_variant": visible,
            "pairs": dict(matched),
        },
        "by_limit": panels,
    }


def run(source, holmes, repeats):
    f._require(type(repeats) is int and 1 <= repeats <= 20)
    api = pinned._load(holmes)
    result = experiment(api, f.capture(source))
    for _ in range(repeats - 1):
        f._require(holmes_io._same_json(result, experiment(api, f.capture(source))))
    return {
        "version": 1,
        "synthetic": True,
        "revision": upstream.REVISION,
        "holmes": pinned.SHA,
        "repeats": repeats,
        **result,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--holmes", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.holmes, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify cart capture observations.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
