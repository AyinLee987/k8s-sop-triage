"""Review a single AddItem timing premise. No edits are applied or sent."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_write_timing_audit as timing
from scripts import dispatch_review as cli
from triage import (
    cart_claim,
    cart_write_qualification,
    cart_write_timing,
    decision_review,
    holmes_io,
)

_require = timing._require


def _preview(messages):
    _require(type(messages) is list and messages and holmes_io._same_json(messages, messages))
    pending = messages[-1]
    _require(decision_review.review(messages)["state"] == "answer")
    clean = {k: v for k, v in pending.items() if k != "token_count"}
    return cart_write_qualification.preview(messages[:-1], clean)


def _verify(history, pending, proposal, stats):
    summary = proposal.summary
    _require(summary["state"] == "review_only" and not hasattr(proposal, "message"))
    old, new = pending["content"].encode(), proposal.content.encode()
    bounds = summary["span"]
    i, a, b = (bounds[k] for k in ("start_byte", "removed_bytes", "inserted_bytes"))
    _require(a > 0 and b > 0 and old[:i] == new[:i] and old[i + a :] == new[i + b :])
    _require(new[:i] + old[i : i + a] + new[i + b :] == old)
    stats["removed_bytes"] += a
    stats["inserted_bytes"] += b
    stats["restored"] += 1
    after = {"role": "assistant", "content": proposal.content}
    before = cart_claim._report(pending)
    revised = cart_claim._report(after)
    index = int(summary["field"].split(".")[1])
    prior = before["root_causes"][index]["cause"]
    changed = revised["root_causes"][index]["cause"]
    _require(changed != prior and "待核假设" in changed and "无法确定加购耗时增量" in changed)
    revised["root_causes"][index]["cause"] = prior
    _require(holmes_io._same_json(before, revised))
    _require(
        not cart_write_timing.review(history, after) and not cart_write_qualification.preview(history, after)
    )
    stats["one_field"] += 1
    stats["repeat_silent"] += 1
    for item in summary["related"]:
        stats["related"] += 1
        stats["preamble"] += int(item["location"].startswith("preamble."))
        stats.update(item["markers"])

    # An independently edited second mention must prevent a one-field draft.
    for other in ("AddItem 已有记录", "需要另查 POST /cart", "加购仍待核对"):
        control = cart_claim._report(pending)
        control["unexplained"].append(other)
        altered = {**pending, "content": json.dumps(control)}
        _require(cart_write_timing.review(history, altered))
        _require(not cart_write_qualification.preview(history, altered))
        stats["other_mention_silent"] += 1
    _require(cart_write_qualification.preview(history, pending) == proposal)


def _freeze(record):
    # Reconfirm historical citations and controls before inspecting the local text.
    measured = timing._freeze(record)
    messages = holmes_io.evidence_history(record)
    stats = Counter(answers=1)
    for i, m in enumerate(messages[:-1]):
        if m["role"] == "assistant":
            _require(not cart_write_qualification.preview(messages[:i], m))
            stats["silent_tools"] += 1
    note = _preview(messages)
    stats["timing_questions"] += measured["counts"]["alerts"]
    if note:
        stats["drafts"] += 1
        _require(stats["timing_questions"] == 1)
        pending = {k: v for k, v in messages[-1].items() if k != "token_count"}
        _verify(messages[:-1], pending, note, stats)
    return {"counts": stats, "total_tokens": measured["total_tokens"]}


def collect():
    rows, labels, checks = timing.audit.dispatch_coverage._checked(_freeze)
    total = Counter()
    for name, row in rows.items():
        total.update(row["counts"])
        total["original_failed_drafts"] += int(bool(row["counts"]["drafts"]) and not labels[name]["passed"])
    return {"version": 1, "counts": total, "sent": 0, **checks}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--learn", action="store_true", help="frozen learning set, counts only")
    group.add_argument("--stdin", action="store_true", help="message array through a stopped answer")
    parser.add_argument(
        "--include-text", action="store_true", help="include private visible draft text for --stdin"
    )
    args = parser.parse_args(argv)
    if args.include_text and not args.stdin:
        parser.error("draft text requires --stdin")
    try:
        if args.learn:
            result = collect()
        else:
            ((_, messages),) = cli._inputs(args)
            draft = _preview(messages)
            result = {"version": 1, "sent": 0, "preview": draft.summary if draft else None}
            if args.include_text and draft:
                result["private_text"] = draft.content
        print(json.dumps(result, ensure_ascii=True, sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never echo a message or local path on failure
        parser.exit(2, "Could not verify the cart timing preview.\n")


if __name__ == "__main__":
    main()
