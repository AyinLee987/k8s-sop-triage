"""Measure cart follow-up prefixes without raising the initial log cap.

Use the pinned 19 frontend rows with synthetic debug padding. For each cap,
freeze all budgets on one common first response. Vary the order, volume
and presence of an error only in the evaluator. Count serialized arguments
and full tool contents for the actual additional requests in each prefix.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from functools import lru_cache
from pathlib import Path

from scripts import log_retained_repro as retained
from scripts import log_table_eval
from scripts import log_window_repro as pinned
from triage import cart_batches, cart_focus, holmes_io
from triage.log_preview import split_output

from . import cart_cost as cost
from . import cart_filter as f
from . import cart_focus as trial
from . import cart_verbose as verbose
from . import upstream

_LIMITS = (3, 4, 5, 60)
_COUNTS = (0, 1, 16, 51, 55, 64)
_BUDGETS = range(5)
_CALLS = ("second", "third", "fourth", "fifth")


def _freeze(history):
    """A planner gets two messages. No source coordinates or later responses."""
    plans = [cart_batches.preview(history, 1, budget=b) for b in _BUDGETS]
    single = cart_focus.group_preview(history, 1, events_only=True)
    return plans, single is not None


def _check_plans(first, plans):
    params, _, shown = first
    step = params["limit"] // 3
    lines = tuple(range(1, len(shown) + 1))
    groups = [lines[i : i + step] for i in range(0, len(lines), step)]
    for budget, plan in zip(_BUDGETS, plans, strict=True):
        f._require(plan and [b.completion_lines for b in plan.batches] == groups[:budget])
        f._require(plan.deferred == lines[budget * step :])
        for batch, later in zip(plan.batches, plans[-1].batches):
            # Same request scope and cap; only the evidence filter can differ.
            f._require(batch.issued == 1 and holmes_io._same_json(batch.params, later.params))
            f._require(holmes_io._same_json(batch.params, {**params, "filter": batch.params["filter"]}))


def _observe(api, source, order, rows, targets, batch, issued):
    positions = []
    for line in batch.completion_lines:
        done = targets[line - 1]
        positions.extend((done - 3, done))
        if holmes_io.parse_object(rows[done - 1])["message"] == "request error":
            positions.append(done - 1)
    page = f._render_checked(api, source, order, batch.params, positions)
    _, text, shown = page
    f._require(shown == [i for i in order if i in positions] and len(shown) <= batch.params["limit"])
    f._require(split_output(text)[0].splitlines() == [rows[i] for i in shown])
    recovered, unresolved = [], []
    for line in batch.completion_lines:
        done = targets[line - 1]
        if done - 1 not in shown:
            unresolved.append(line)
            continue
        rpc, code = f._OUTCOMES[done // 4]
        ref = {
            "issued": issued,
            "turn": issued,
            "visible_from": issued + 1,
            "error_line": shown.index(done - 1) + 1,
            "completion_line": shown.index(done) + 1,
            "rpc": rpc,
            "code": code,
        }
        recovered.append({"line": line, "later": ref})
    return trial._exchange(page, _CALLS[issued - 2]), len(shown), recovered, unresolved


def _play(api, source, order, rows, first, plans, count):
    """Read a shared serial prefix once. Verify each budget before opening any later page."""
    history = trial._exchange(first, "first")
    before = retained._fields(source)
    targets = first[2]
    extra, recovered, unresolved, observations = [], [], [], []
    args = replies = displayed = 0
    for budget, plan in zip(_BUDGETS, plans, strict=True):
        start = len(extra) // 2
        for index, draft in enumerate(plan.batches[start:], start):
            exchange, size, hits, missing = _observe(api, source, order, rows, targets, draft, index + 2)
            extra.extend(exchange)
            recovered.extend(hits)
            unresolved.extend(missing)
            displayed += size
            args += count(exchange[0]["tool_calls"][0]["function"]["arguments"])
            replies += count(exchange[1]["content"])
        view = cart_batches.link(history, 1, list(extra), budget=budget)
        expected = {
            "issued": 1,
            "recovered": recovered,
            "unresolved": unresolved,
            "pending": list(plan.deferred),
        }
        f._require(holmes_io._same_json(expected, view))
        observations.append(
            {
                "targets": len(targets),
                "recovered": len(recovered),
                "unresolved": len(unresolved),
                "pending": len(plan.deferred),
                "lookups": len(extra) // 2,
                "rows": displayed,
                "args": args,
                "reply": replies,
                "total": args + replies,
            }
        )
    f._require(retained._fields(source) == before)
    return observations


def _summary(samples):
    result = []
    for budget in _BUDGETS:
        rows = [s[budget] for s in samples]
        total = Counter()
        for row in rows:
            total.update(row)
        f._require(total["targets"] == sum(total[k] for k in ("recovered", "unresolved", "pending")))
        result.append(
            {
                "budget": budget,
                "trials": len(samples),
                **total,
                "min_tokens": min(r["total"] for r in rows),
                "max_tokens": max(r["total"] for r in rows),
            }
        )
    return result


def _panel(api, batch, cap, count):
    targets = f._eligible("status")[-cap:]
    initial, plans, single = None, None, None
    controls = {"intact": [], "one_missing": []}
    for sequence in f._SEQUENCES.values():
        for n in _COUNTS:
            padded, order = verbose._stream(batch, sequence, 15, n)
            for missing in (None, *targets):
                rows = list(padded)
                if missing is not None:
                    rows[missing - 1] = '{"message":"background"}'
                source = retained._parse(api, f._wire(rows, order), f._POD)
                first = f._render(api, source, order, "status", cap)
                f._require(tuple(first[2]) == targets)
                f._require(split_output(first[1])[0].splitlines() == [rows[i] for i in targets])
                if initial is None:
                    initial = trial._exchange(first, "first")
                    plans, single = _freeze(trial._exchange(first, "first"))
                    _check_plans(first, plans)
                f._require(holmes_io._same_json(initial, trial._exchange(first, "first")))
                bucket = controls["intact" if missing is None else "one_missing"]
                bucket.append(_play(api, source, order, rows, first, plans, count))
    return {
        "visible_targets": len(targets),
        "single_group_available": single,
        "same_initial_response": sum(map(len, controls.values())),
        "rendered_followups": sum(s[-1]["lookups"] for samples in controls.values() for s in samples),
        **{name: _summary(samples) for name, samples in controls.items()},
    }


def experiment(api, lines, count):
    f._check(lines)
    batch = cost._longer_ids(lines)
    cache = lru_cache(maxsize=1024)(count)
    try:
        summary = {str(cap): _panel(api, batch, cap, cache) for cap in _LIMITS}
    finally:
        cache.cache_clear()
    return {"orders": list(f._SEQUENCES), "extra": list(_COUNTS), "summary": summary}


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
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - raw telemetry and build errors stay local
        parser.exit(2, "Could not verify capped cart batches.\n")
    print(
        json.dumps(
            {
                cap: {
                    "recovered": [r["recovered"] for r in meta["intact"]],
                    "unresolved_controls": [r["unresolved"] for r in meta["one_missing"]],
                    "token_ranges_per_intact_trial": [
                        [r["min_tokens"], r["max_tokens"]] for r in meta["intact"]
                    ],
                }
                for cap, meta in report["panel"]["summary"].items()
            }
        )
    )


if __name__ == "__main__":
    main()
