"""Stress a single cart ID with extra synthetic debug lines before its completion.

Start from the 19 pinned frontend records with the same UUID substitution
as cart_mix. A fixed number of source slots keeps the status-only first
reply invariant. The two follow-up drafts receive that reply alone.
"""

from __future__ import annotations

import argparse
import json
from datetime import timedelta
from functools import lru_cache
from pathlib import Path

from scripts import log_retained_repro as retained
from scripts import log_table_eval
from scripts import log_window_repro as pinned
from triage import cart_focus, holmes_io
from triage.log_preview import split_output
from triage.log_time import timestamp_ns

from . import cart_cost as cost
from . import cart_filter as f
from . import cart_focus as trial
from . import upstream

_TARGETS = (7, 11, 15)
_LIMIT = 60
_SLOTS = 64
_COUNTS = range(_SLOTS + 1)
_ARMS = ("group", "events_only")


def _stream(lines, sequence, done, n):
    """Number original source positions 0..18 even after interleaving the extra slots."""
    f._require(type(done) is int and done in _TARGETS and type(n) is int and 0 <= n <= _SLOTS)
    error, completion = (holmes_io.parse_object(lines[i]) for i in (done - 1, done))
    identity = {k: error[k] for k in ("http.req.id", "http.req.method", "http.req.path", "session")}
    f._require(all(completion[k] == v for k, v in identity.items()))
    start = timestamp_ns(error["timestamp"])
    end = timestamp_ns(completion["timestamp"])
    f._require(
        start == timestamp_ns(pinned._at(1000 + done - 1)) and end is not None and end > start + n * 1000
    )
    rows = list(lines)
    for i in range(1, n + 1):
        # The pinned application clocks have a millisecond between the
        # two markers. Space the synthetic diagnostics one microsecond apart.
        when = pinned.BASE + timedelta(milliseconds=1000 + done - 1, microseconds=i)
        stamp = when.isoformat(timespec="microseconds").replace("+00:00", "Z")
        row = {**identity, "message": "cart diagnostic", "severity": "debug", "timestamp": stamp}
        rows.append(json.dumps(row, sort_keys=True, separators=(",", ":")))
    rows.extend(['{"message":"background"}'] * (_SLOTS - n))
    offset = sequence.index(done)
    f._require(sequence.index(done - 1) < offset)
    order = (*sequence[:offset], *range(19, 19 + _SLOTS), *sequence[offset:])
    return rows, order


def _positions(n, events_only):
    if events_only:
        return tuple(i for done in _TARGETS for i in (done - 3, done - 1, done))
    return (*range(4, 16), *range(19, 19 + n))


def _verify(history, page, rows, events_only):
    # The selectors were derived solely from the first three completions.
    # Verify the actual returned positions and citations against the source.
    args, text, shown = page
    body, _ = split_output(text)
    f._require(body.splitlines() == [rows[i] for i in shown])
    ids = {holmes_io.parse_object(rows[i])["http.req.id"] for i in _TARGETS}
    for raw in body.splitlines():
        row = holmes_io.parse_object(raw)
        f._require(row["http.req.id"] in ids)
        if events_only:
            f._require(row["message"] in ("request started", "request error", "request complete"))
    extra = trial._exchange(page, "second")
    match = cart_focus.link_group(history, 1, extra, limit=_LIMIT, events_only=events_only)
    f._require(match and args["limit"] == _LIMIT and match["issued"] == 1 and match["followup"] == 2)
    expected = [k for k, done in enumerate(_TARGETS, 1) if done in shown and done - 1 in shown]
    missing = [k for k in (1, 2, 3) if k not in expected]
    f._require(holmes_io._same_json([r["line"] for r in match["recovered"]], expected))
    f._require(holmes_io._same_json(match["unresolved"], missing))
    for item in match["recovered"]:
        done = _TARGETS[item["line"] - 1]
        ref = item["later"]
        f._require(
            ref["issued"] == 2
            and ref["visible_from"] == 3
            and type(ref["error_line"]) is int
            and type(ref["completion_line"]) is int
            and 1 <= ref["error_line"] < ref["completion_line"] <= len(shown)
            and shown[ref["error_line"] - 1] == done - 1
            and shown[ref["completion_line"] - 1] == done
            and (ref["rpc"], ref["code"]) == f._OUTCOMES[done // 4]
        )
    return missing


def _one(api, batch, sequence, done, n, count):
    rows, order = _stream(batch, sequence, done, n)
    source = retained._parse(api, f._wire(rows, order), f._POD)
    before = retained._fields(source)
    first = f._render(api, source, order, "status", 3)
    f._require(tuple(first[2]) == _TARGETS)
    f._require(split_output(first[1])[0].splitlines() == [rows[i] for i in _TARGETS])
    history = trial._exchange(first, "first")
    strategies = {}
    for name in _ARMS:
        events_only = name == "events_only"
        draft = cart_focus.group_preview(history, 1, limit=_LIMIT, events_only=events_only)
        f._require(draft and draft.completion_lines == (1, 2, 3))
        eligible = _positions(n, events_only)
        page = f._render_checked(api, source, order, draft.params, eligible)
        missing = _verify(history, page, rows, events_only)
        strategies[name] = {
            **cost._meter(page, count),
            "omitted": len(eligible) - len(page[2]),
            "hits": 3 - len(missing),
            "unresolved": missing,
        }
    f._require(retained._fields(source) == before)
    return first, strategies


def _summary(trials, name):
    obs = [t["strategies"][name] for t in trials]
    return {
        "targets": 3 * len(obs),
        "recovered": sum(o["hits"] for o in obs),
        "unresolved": sum(len(o["unresolved"]) for o in obs),
        "other_targets_lost": sum(
            k != t["verbose_line"] for t, o in zip(trials, obs, strict=True) for k in o["unresolved"]
        ),
        "complete": sum(o["hits"] == 3 for o in obs),
        "no_hits": sum(o["hits"] == 0 for o in obs),
        "first_loss": {
            order: min(
                (t["extra"] for t in trials if t["order"] == order and t["strategies"][name]["unresolved"]),
                default=None,
            )
            for order in f._SEQUENCES
        },
        "min_tokens": min(o["total"] for o in obs),
        "max_tokens": max(o["total"] for o in obs),
        "total_tokens": sum(o["total"] for o in obs),
    }


def experiment(api, lines, count):
    f._check(lines)
    batch = cost._longer_ids(lines)
    cache = lru_cache(maxsize=1024)(count)
    initial, trials = None, []
    try:
        for label, order in f._SEQUENCES.items():
            for line, done in enumerate(_TARGETS, 1):
                for n in _COUNTS:
                    first, stats = _one(api, batch, order, done, n, cache)
                    if initial is None:
                        initial = first
                    f._require(holmes_io._same_json(list(first), list(initial)))
                    trials.append({"order": label, "verbose_line": line, "extra": n, "strategies": stats})
    finally:
        cache.cache_clear()
    return {
        "same_initial_response": len(trials),
        "limit": _LIMIT,
        "summary": {name: _summary(trials, name) for name in _ARMS},
        "trials": trials,
    }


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
        parser.exit(2, "Could not verify cart request diagnostics.\n")
    print(json.dumps(report["panel"]["summary"]))


if __name__ == "__main__":
    main()
