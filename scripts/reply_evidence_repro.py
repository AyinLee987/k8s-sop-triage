"""In-memory source substitutions on the FL cohort. Emit only aggregate counts."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import holmes_io, reply_review, reviewer, trajectory

_META = "tool_call_metadata="


def _change_id(text):
    if text.count(_META) != 1:
        raise ValueError("need one metadata header")
    start = text.index(_META) + len(_META)
    _, stop = json.JSONDecoder().raw_decode(text, start)
    header = holmes_io.parse_object(text[start:stop])
    header["tool_call_id"] += "-displaced"
    return text[:start] + json.dumps(header) + text[stop:]


def challenge(raw):
    saved = reviewer.digest(raw)
    trace = trajectory.review(raw)
    if "conversation_history" in raw or reply_review.inspect(raw, trace):
        raise ValueError("expected a single unmodified baseline")
    messages = raw["messages"]
    positions = {m["tool_call_id"]: i for i, m in enumerate(messages) if m.get("role") == "tool"}
    counts = Counter(runs=1, calls=len(raw["tool_calls"]))
    for event, call in zip(trace["events"], raw["tool_calls"], strict=True):
        if event["tool"] not in ("fetch_pod_logs", "boutique_pod_metrics"):
            continue
        if event["status"] == "error":
            counts["original_errors_skipped"] += 1
            continue
        if event["status"] not in ("no_data", "success"):
            raise ValueError("unknown baseline result")
        pos = positions[call["tool_call_id"]]
        original = messages[pos]
        amended = list(messages)
        amended[pos] = {**original, "content": _change_id(original["content"])}
        changed = {**raw, "messages": amended}
        if holmes_io.usage(changed) != holmes_io.usage(raw):
            raise ValueError("usage changed")
        view = reply_review.inspect(changed, trace)
        expected = {key: event[key] for key in ("tool", "status", "call", "turn", "visible_from")}
        if not view or view["rows"] != [{**expected, "reason": "return_id"}]:
            raise ValueError("missed or mislocalized substitution")
        counts[event["tool"]] += 1
        counts[event["status"]] += 1
        counts["localized"] += 1
    if reviewer.digest(raw) != saved:
        raise ValueError("source changed")
    return counts


def reproduce():
    totals = Counter()
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        totals.update(challenge(holmes_io.read_response(path)))
    return {"version": 1, "counts": dict(totals)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    if args.out.exists() or args.out.is_symlink():
        cli.error("use a new filename")
    result = reproduce()
    with args.out.open("x", encoding="utf8", newline="\n") as dest:
        dest.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps(result["counts"]))


if __name__ == "__main__":
    main()
