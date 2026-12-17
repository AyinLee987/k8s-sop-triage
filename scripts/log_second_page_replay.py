"""Replay a smaller first view of already verified FL log messages, with one bounded expansion.

The policies receive an immutable local body, never an unseen service,
a benchmark label or a list of the six business signals used for scoring.
Only aggregate numeric results leave the evaluator.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    grading_feedback,
    holmes_io,
    log_handoff,
    log_preview,
    log_second_page,
    log_severity,
)

_STRATEGIES = log_second_page.STRATEGIES
_LIMITS = (5, 10, 20)
_CAPS = (None, 4096)
_KINDS = ("alert", "slow", "failed")


def _require(ok):
    if not ok:
        raise ValueError("invalid retained log experiment")


def _labels(lines):
    """Score by source occurrence, never count an already-visible type twice."""
    tags = {}
    rows = {k: set() for k in _KINDS}
    for i, line in enumerate(lines):
        for signal in log_preview.log_signals(line):
            tags.setdefault(signal, set()).add(i)
        if log_severity._group(line) == "alert":
            rows["alert"].add(i)
        try:
            item = holmes_io.parse_object(line)
        except (ValueError, RecursionError, OverflowError):
            continue
        if item.get("message") != "request complete":
            continue
        status = item.get("http.resp.status")
        if type(status) is int and 500 <= status < 600:
            rows["failed"].add(i)
        if log_preview.latency(item) >= 180:
            rows["slow"].add(i)
    return tags, rows


def _score(lines, choice, n, cap, labels):
    cut = len(lines) - n
    initial = set(range(cut, len(lines)))
    _require(choice.first == tuple(sorted(initial)))
    selected = set(choice.indexes)
    _require(choice.indexes == tuple(sorted(selected)) and len(selected) <= 2 * n)
    _require(all(type(i) is int and 0 <= i < len(lines) for i in selected))
    payload = "\n".join(lines[i] for i in choice.indexes)
    _require(choice.bytes == len(payload.encode("utf8")) and (cap is None or choice.bytes <= cap))
    extra = selected - initial
    tags, rows = labels
    hidden = [hits for hits in tags.values() if not initial & hits]
    found = sum(bool(extra & hits) for hits in hidden)
    scores = {
        "pages": 1,
        "rows": len(selected),
        "extra": len(extra),
        "repeat": len(selected & initial),
        "bytes": choice.bytes,
        "blank": int(not selected),
        "hidden": len(hidden),
        "found": found,
        "eligible": int(bool(hidden)),
        "hit": int(bool(found)),
        "complete": int(bool(hidden) and found == len(hidden)),
    }
    for key in _KINDS:
        candidates = rows[key] - initial
        scores[key + "_hidden"] = len(candidates)
        scores[key + "_found"] = len(extra & candidates)
    return scores


def _choices(body):
    """All policies see an identical page. Do not score or return a partial set of methods."""
    lines = body.splitlines()
    if len(lines) <= min(_LIMITS):
        return []
    choices = []
    for n in _LIMITS:
        if len(lines) <= n:
            continue
        for cap in _CAPS:
            for strategy in _STRATEGIES:
                choice = log_second_page.plan(body, n, strategy, byte_cap=cap)
                _require(choice.extract(body) == "\n".join(lines[i] for i in choice.indexes))
                choices.append((n, cap, strategy, choice))
    labels = _labels(lines)
    return [(n, cap, policy, _score(lines, c, n, cap, labels)) for n, cap, policy, c in choices]


def _pages(raw, counts):
    _require(not grading_feedback.FIELDS.intersection(raw))
    report = log_handoff.inspect(raw)
    _require(report is not None)
    for row in report["rows"]:
        counts["calls"] += 1
        if row["state"] not in ("displayed", "omitted"):
            continue
        counts["nonempty"] += 1
        if row["multiple_containers"]:
            counts["multi"] += 1
            continue
        saved = raw["tool_calls"][row["call"] - 1]["result"]["data"]
        body, footer = log_preview.split_output(saved.replace("\r\n", "\n").lstrip("\n"))
        if not footer or log_preview.clipped(body) or len(body.splitlines()) != row["shown"]:
            counts["unaligned"] += 1
            continue
        if (
            len(body.encode("utf8")) > log_second_page.MAX_BYTES
            or len(body.splitlines()) > log_second_page.MAX_LINES
            or not all(s.strip() for s in body.splitlines())
        ):
            counts["unsupported"] += 1
            continue
        counts["retained"] += 1
        yield row["state"], body


def _totals(records):
    # Do not persist per-call or per-investigation identifiers. Only count
    # how many runs improve, tie or regress relative to plain expansion.
    counts = Counter()
    totals = {}
    wins = {}
    for raw in records:
        counts["runs"] += 1
        run = {}
        for state, body in _pages(raw, counts):
            for n, cap, policy, score in _choices(body):
                for group in ("all", state):
                    key = (n, cap, group)
                    run.setdefault(key, {}).setdefault(policy, Counter()).update(score)
        for key, arms in run.items():
            _require(set(arms) == set(_STRATEGIES))
            comparison = arms["expand"]
            for policy, stats in arms.items():
                _require(
                    all(
                        stats[k] == comparison[k]
                        for k in ("pages", "hidden", "eligible", "alert_hidden", "failed_hidden", "slow_hidden")
                    )
                )
                totals.setdefault(key, {}).setdefault(policy, Counter()).update(stats)
                if comparison["hidden"]:
                    margin = stats["found"] - comparison["found"]
                    wins.setdefault(key, {}).setdefault(policy, Counter())[
                        "better" if margin > 0 else "worse" if margin < 0 else "equal"
                    ] += 1
    rows = []
    for (n, cap, group), arms in totals.items():
        rows.append(
            {
                "first_rows": n,
                "byte_cap": cap,
                "original": group,
                "results": arms,
                "vs_expand": wins.get((n, cap, group), {}),
            }
        )
    return {"version": 1, "counts": dict(counts), "conditions": rows}


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    return _totals(holmes_io.read_response(p) for p in files)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("use a fresh destination")
    try:
        report = audit()
        text = json.dumps(report, sort_keys=True, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(text)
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
        cli.exit(2, "Could not verify the retained log study.\n")
    print(json.dumps(report["counts"]))


if __name__ == "__main__":
    main()
