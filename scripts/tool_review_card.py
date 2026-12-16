"""Measure token counts and indistinguishable local actions at the same FL review points."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_table_eval, review_queue_audit, trajectory_cost
from triage import holmes_io
from triage import tool_review_card as card


def _collisions(rows):
    groups = defaultdict(Counter)
    for observation, reference in rows:
        key = json.dumps(observation, sort_keys=True, separators=(",", ":"))
        groups[key][reference] += 1
    ambiguous = [items for items in groups.values() if len(items) > 1]
    return {
        "entries": len(rows),
        "distinct": len(groups),
        "conflicting_groups": len(ambiguous),
        "conflicting_entries": sum(sum(counts.values()) for counts in ambiguous),
        "minimum_disagreements": sum(sum(counts.values()) - max(counts.values()) for counts in ambiguous),
    }


def _message(msg):
    # This comparison excludes hidden generation details and private usage fields.
    common = {"role": msg["role"], "content": msg["content"]}
    if msg["role"] == "assistant" and msg.get("tool_calls"):
        common["tool_calls"] = [_request(r) for r in msg["tool_calls"]]
    if msg["role"] == "tool":
        common.update({k: msg[k] for k in ("tool_call_id", "name") if k in msg})
    return common


def _request(req):
    fn = req["function"]
    return {"id": req["id"], "function": {k: fn[k] for k in ("name", "arguments")}}


def _inspect(messages, count, sizes, rows):
    turns = points = issues = 0
    for i, msg in enumerate(messages):
        if msg["role"] != "assistant":
            continue
        turns += 1
        prefix = messages[:i]
        items = card._items(prefix)
        if not items:
            continue
        points += 1
        issues += len(items)
        # Never save the source text or use a tool result from a later turn.
        full = [_message(m) for m in prefix]
        selected = [{"request": _request(req), "reply": _message(reply)} for _, req, reply in items]
        sizes["prefix"].append(count(card._prompt(full)))
        sizes["affected"].append(count(card._prompt(selected)))
        for mode in ("basic", "shape"):
            data = card._project(items, shapes=mode == "shape")
            sizes[mode].append(count(card._prompt(data)))
            for entry, (advice, _, _) in zip(data["issues"], items, strict=True):
                info = advice.summary
                card._require(info["visible_from"] == turns)
                signature = (info["action"], tuple(info["edits"]), info.get("review_ready", False))
                rows[mode].append((entry, signature))
    return turns, points, issues


def collect(tokenizer):
    count = log_table_eval.local_tokenizer(tokenizer)
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    card._require(tuple(p.name for p in files) == trajectory_cost.FILES and len(files) == 24)
    screens, digests, rows, sizes = {}, {}, defaultdict(list), defaultdict(list)
    totals = Counter()
    for path in files:
        payload = holmes_io.read_payload(path)
        raw = holmes_io.parse_object(payload)
        usage, _ = trajectory_cost.audit(raw)
        screens[path.name] = {"total_tokens": usage["total_tokens"]}
        digests[path.name] = sha256(payload).hexdigest()
        history = holmes_io.evidence_history(raw)
        turns, points, issues = _inspect(history, count, sizes, rows)
        totals.update(
            {
                "runs": 1,
                "affected_runs": int(points > 0),
                "decisions": turns,
                "review_points": points,
                "issues": issues,
            }
        )
    _, checks = review_queue_audit.checked_grades(screens, digests, verify_snapshot=True)
    card._require(checks["snapshot"]["files"] == 27 and totals["review_points"] > 0)
    return {
        "version": 1,
        "snapshot": checks["snapshot"],
        "tokenizer_sha256": log_table_eval.TOKENIZER_SHA,
        "counts": dict(totals),
        "tokens": {
            key: {"total": sum(ns), "smallest": min(ns), "largest": max(ns)} for key, ns in sizes.items()
        },
        "conflicts": {mode: _collisions(entries) for mode, entries in rows.items()},
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--tokenizer", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        report = collect(args.tokenizer)
        data = json.dumps(report, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(data)
    except Exception:  # noqa: BLE001 - private messages and tokenizer diagnostics must stay local
        cli.exit(2, "Could not verify review cards or write a new report.\n")
    print(json.dumps(report["counts"]))


if __name__ == "__main__":
    main()
