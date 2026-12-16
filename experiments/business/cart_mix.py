"""Hold the first response constant while varying later traffic seen by a broader query."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from scripts import log_retained_repro as retained
from scripts import log_table_eval
from scripts import log_window_repro as pinned
from triage import cart_focus, holmes_io

from . import cart_cost as cost
from . import cart_filter as f
from . import cart_focus as trial
from . import upstream

_SLOTS = 64
_NOISE = (0, 1, 2, 4, 8, 16, 32, 48, 52, 53, 54, 55, 56, 57, 58, 59, 60, 64)
_PROFILES = ("success", "error")
_ERROR_OR_500 = r'"message":"request error"|' + f._STATUS
_TARGETS = (7, 11, 15)


def _suffix(lines, profile, n):
    f._require(profile in _PROFILES and type(n) is int and 0 <= n <= _SLOTS)
    out = []
    for i in range(n):
        row = holmes_io.parse_object(lines[18 if profile == "success" else 2])
        row["http.req.id"] = str(uuid5(NAMESPACE_URL, f"urn:cart:extra:{i}"))
        row["timestamp"] = pinned._at(1500 + i)
        out.append(json.dumps(row, sort_keys=True, separators=(",", ":")))
    return out + ['{"message":"background"}'] * (_SLOTS - n)


def _check(history, page, arm):
    # The second reply must independently pair the SAME targets. Ground
    # truth here is by source position, not the reviewer's classification.
    extra = trial._exchange(page, "second")
    hits = []
    for line, done in enumerate(_TARGETS, 1):
        match = cart_focus.link(history, 1, line, extra)
        if match:
            ref = match["later"]
            f._require(
                page[2][ref["error_line"] - 1] == done - 1
                and page[2][ref["completion_line"] - 1] == done
                and (ref["rpc"], ref["code"]) == f._OUTCOMES[done // 4]
            )
            hits.append(line)
    expected = [i for i, k in enumerate(_TARGETS, 1) if k in page[2] and k - 1 in page[2]]
    f._require(hits == expected)
    if arm == "group":
        result = cart_focus.link_group(history, 1, extra, limit=60)
        f._require(result and [r["line"] for r in result["recovered"]] == hits and not result["unresolved"])
    return hits


def _one(api, lines, order, profile, n, count):
    original = retained._parse(api, f._wire(lines + _suffix(lines, profile, n), order), f._POD)
    before = retained._fields(original)
    first = f._render(api, original, order, "status", 3)
    f._require(tuple(first[2]) == _TARGETS)
    history, choices = trial._freeze(first)
    f._require(list(choices) == [1, 2, 3])
    plan = cart_focus.group_preview(history, 1, limit=60)
    f._require(plan and plan.completion_lines == (1, 2, 3))
    padded = tuple(range(19, 19 + n))
    conditions = {
        "events": (
            {**first[0], "filter": f._QUERIES["both_events"], "limit": 60},
            f._eligible("both_events") + padded,
        ),
        "error_or_500": (
            {**first[0], "filter": _ERROR_OR_500, "limit": 60},
            f._eligible("both_events")[:-1] + (padded if profile == "error" else ()),
        ),
        "group": (plan.params, tuple(range(4, 16))),
    }
    results = {}
    for arm, (args, positions) in conditions.items():
        page = f._render_checked(api, original, order, args, positions)
        hits = _check(history, page, arm)
        results[arm] = {**cost._meter(page, count), "hits": len(hits)}
    individual = Counter()
    for line, draft in choices.items():
        done = _TARGETS[line - 1]
        page = f._render_checked(api, original, order, draft, tuple(range(done - 3, done + 1)))
        hits = _check(history, page, "one")
        f._require(hits == [line])
        individual.update(cost._meter(page, count))
        individual["hits"] += 1
    results["individual"] = dict(individual)
    f._require(retained._fields(original) == before)
    return first, results


def experiment(api, lines, count):
    f._check(lines)
    batch = cost._longer_ids(lines)
    cache = lru_cache(maxsize=1024)(count)
    trials = []
    initial = None
    try:
        for order_label, indices in f._SEQUENCES.items():
            order = (*indices, *range(19, 19 + _SLOTS))
            for profile in _PROFILES:
                for n in _NOISE:
                    first, stats = _one(api, batch, order, profile, n, cache)
                    if initial is None:
                        initial = first
                    f._require(holmes_io._same_json(list(first), list(initial)))
                    trials.append({"order": order_label, "profile": profile, "extra": n, "strategies": stats})
    finally:
        cache.cache_clear()
    summary = {}
    for name in trials[0]["strategies"]:
        observations = [r["strategies"][name] for r in trials]
        summary[name] = {
            "min_tokens": min(o["total"] for o in observations),
            "max_tokens": max(o["total"] for o in observations),
            "complete": sum(o["hits"] == 3 for o in observations),
            "no_hits": sum(o["hits"] == 0 for o in observations),
        }
    return {"same_initial_response": len(trials), "summary": summary, "trials": trials}


def run(source, holmes, tokenizer, repeats):
    f._require(type(repeats) is int and 1 <= repeats <= 20)
    count = log_table_eval.local_tokenizer(tokenizer)
    api = pinned._load(holmes)
    report = experiment(api, f.capture(source), count)
    for _ in range(repeats - 1):
        f._require(holmes_io._same_json(report, experiment(api, f.capture(source), count)))
    return {
        "version": 1,
        "synthetic": True,
        "revision": upstream.REVISION,
        "holmes": pinned.SHA,
        "tokenizer": log_table_eval.TOKENIZER_SHA,
        "repeats": repeats,
        "panel": report,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--holmes", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("choose a new output")
    try:
        report = run(args.source, args.holmes, args.tokenizer, args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify cart traffic mix.\n")
    print(json.dumps(report["panel"]["summary"]))


if __name__ == "__main__":
    main()
