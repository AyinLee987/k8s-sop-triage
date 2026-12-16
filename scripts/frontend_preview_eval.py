"""Measure candidate first-page savings and same-page error evidence on fixed FL logs. No model calls."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_table_eval, trajectory_cost
from triage import (
    frontend_history,
    frontend_preview,
    holmes_io,
    log_pages,
    log_preview,
    trajectory,
)

MODES = ("diverse", "guarded", "details")
TARGETS = (10, 20, 40)


def _selected(body, params, target, mode):
    if mode == "details":
        return frontend_preview.select(body, params, target)
    return log_preview.select(body, target, mode)


def _slow(lines):
    return sum(
        row.get("message") == "request complete" and log_preview.latency(row) >= 180
        for row in map(log_preview.parse, lines)
    )


def _plan(message, body, footer, params, target, mode, count, before, editable):
    full = log_preview.select(body, max(1, len(body.splitlines())))
    if not editable:
        return full, 0, False
    returned = body + footer
    if not returned or not message.endswith(returned):
        raise ValueError("missing exact tool message suffix")
    page = _selected(body, params, target, mode)
    if len(page.indexes) == page.count:
        return full, 0, False
    rendered = message[: -len(returned)] + page.extract(body) + footer
    saved = before - count(rendered)
    if saved <= 0:
        return full, 0, True
    return page, saved, False


def compare(message, body, footer, params, uses, target, mode, count, *, editable):
    """Compare raw line selections before adding line numbers. Measure the rendered message with its footer."""
    before = count(message)
    lines = body.splitlines(keepends=True)
    failures, pairs = frontend_preview.failures(body, params)
    slow = _slow(lines)
    stats = Counter(
        pages=1,
        editable=int(editable),
        before=before,
        carried=before * uses,
        slow=slow,
        errors=len(failures),
        paired=len(pairs),
        shortened=0,
        over_target=0,
        reverted=0,
        omitted_slow=0,
        lost_errors=0,
        lost_pairs=0,
        added_errors=0,
        added_pairs=0,
        removed=0,
        carried_removed=0,
    )
    page, saved, reverted = _plan(message, body, footer, params, target, mode, count, before, editable)
    if not saved:
        stats.update(reverted=int(reverted))
        return stats
    kept = [lines[i] for i in page.indexes]
    shown, matched = frontend_preview.failures("".join(kept), params)
    if mode == "details" and (shown != failures or matched != pairs or _slow(kept) != slow):
        raise ValueError("protected evidence changed")
    stats.update(
        shortened=1,
        over_target=int(len(kept) > target),
        omitted_slow=slow - _slow(kept),
        lost_errors=len(failures - shown),
        added_errors=len(shown - failures),
        lost_pairs=len(pairs - matched),
        added_pairs=len(matched - pairs),
        removed=saved,
        carried_removed=saved * uses,
    )
    return stats


def _history(pages, turns, savings):
    rows = frontend_history.inspect(pages, turns)
    exposure = sum((turns + 1 - p.visible_from) * savings[p.call] for p in pages)
    totals = Counter(
        pages=len(pages),
        turns=turns,
        shortened=sum(s > 0 for s in savings.values()),
        removed_before_repair=exposure,
        restored_pages=len(rows[-1]["restored"]),
    )
    drift = ("added_errors", "added_pairs", "lost_errors", "lost_pairs")
    for row in rows:
        totals.update(
            turns_with_pages=int(bool(row["pages"])),
            changed_turns=int(any(row[key] for key in drift)),
            repair_turns=int(bool(row["restore"])),
            restored_cost=sum(savings[c] for c in row["restored"]),
        )
        totals.update(page_exposures=row["pages"])
        totals.update({key: row[key] for key in ("errors", "pairs", *drift)})
    totals["removed_after_repair"] = exposure - totals["restored_cost"]
    totals["changed_runs"] = int(totals["changed_turns"] > 0)
    return totals


def _record(data, count, totals, stats, *, history):
    plans = {key: ([], {}) for key in totals} if history else {}

    args = {}
    events = trajectory.observation_events(data, log_args=args)
    if not events:
        raise ValueError("cannot align tool calls")
    usage, calls = trajectory_cost.audit(data)
    messages = {m["tool_call_id"]: m["content"] for m in holmes_io.history(data) if m["role"] == "tool"}
    logs = {}
    for row in calls:
        if row["tool"] != "fetch_pod_logs":
            continue
        call = row["call"]
        tool = data["tool_calls"][call - 1]
        message = messages[tool["tool_call_id"]]
        size = count(message)
        stats.update(logs=1, before=size, carried=size * row["uses"])
        logs[call] = (tool, message, row)
    for event, body, footer, _ in log_pages.validated_pages(data, events, args, {"frontend"}):
        call = event["call"]
        tool, message, row = logs[call]
        params = args[call]
        editable = row["matched"] and log_pages.archived_output(tool, body, footer, params)
        for (target, mode), table in totals.items():
            if history:
                turns = usage["llm_calls"]
                visible = event["visible_from"]
                if visible != row["turn"] + 1 or row["uses"] != turns + 1 - visible:
                    raise ValueError("inconsistent page visibility")
                pages, savings = plans[target, mode]
                page, saved, _ = _plan(
                    message, body, footer, params, target, mode, count, count(message), editable
                )
                pages.append(
                    frontend_history.Reply(call, visible, event["target"], params["pod_name"], body, page)
                )
                savings[call] = saved
            else:
                table.update(
                    compare(message, body, footer, params, row["uses"], target, mode, count, editable=editable)
                )
    for key, (pages, savings) in plans.items():
        totals[key].update(_history(pages, usage["llm_calls"], savings))


def evaluate(count=None, *, history=False):
    unit = "reference_tokens" if count else "utf8_bytes"
    totals = {(target, mode): Counter() for target in TARGETS for mode in MODES}
    stats = Counter()
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        _record(holmes_io.read_response(path), count or log_table_eval._count, totals, stats, history=history)
        stats.update(runs=1)
    return {
        "unit": unit,
        "all_logs": dict(stats),
        ("history" if history else "frontend"): [
            {"target": t, "mode": m, **row} for (t, m), row in totals.items()
        ],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--tokenizer", type=Path, help="optional pinned local vocabulary")
    parser.add_argument(
        "--history", action="store_true", help="check cross-page conflicts before each decision"
    )
    args = parser.parse_args(argv)
    try:
        count = log_table_eval.local_tokenizer(args.tokenizer) if args.tokenizer else None
        output = evaluate(count, history=args.history)
    except (
        OSError,
        ImportError,
        KeyError,
        TypeError,
        AttributeError,
        ValueError,
        RecursionError,
        OverflowError,
    ):
        parser.error("failed to verify the fixed learning inputs or local vocabulary")
    print(json.dumps(output, sort_keys=True, allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
