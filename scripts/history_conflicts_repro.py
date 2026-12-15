"""Exercise transcript aliases on in-memory copies of the 24 FL learning traces. Export counts only."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import holmes_io, review_notes, reviewer, trajectory, wording


def _observe(raw):
    if holmes_io.problem(raw):
        raise ValueError("expected a completed investigation")
    trace = trajectory.review(raw)
    notes = review_notes.collect(raw, trace)
    draft = wording.plan(raw, trace, notes["series"], notes["coverage"], None)
    if draft and draft["record_digest"] != reviewer.digest(raw):
        raise ValueError("draft not bound to this copy")
    return trace, notes, draft["edits"] if draft else [], trajectory_cost.audit(raw)


def _reject(raw, expected):
    trace = trajectory.review(raw)
    if (
        holmes_io.problem(raw) != "invalid_history"
        or holmes_io.usage(raw) != expected
        or trajectory.observation_events(raw) is not None
        or trace["state"] != "abstain"
        or trace["turns"]
        or trace["events"]
        or trace["claims"]
        or reviewer.propose(reviewer.packet(trace, "local"))["edits"]
        or any(review_notes.collect(raw, trace).values())
        or wording.preview(raw, None)
    ):
        raise ValueError("conflicting histories leaked evidence or changed usage")
    try:
        trajectory_cost.audit(raw)
    except ValueError:
        return
    raise ValueError("conflicting histories used for context estimates")


def check(raw):
    if "conversation_history" in raw or not raw.get("messages"):
        raise ValueError("expected the original single-history format")
    saved = reviewer.digest(raw)
    baseline = _observe(raw)
    trace, _, edits, _ = baseline
    renamed = dict(raw)
    source = renamed["conversation_history"] = renamed.pop("messages")
    both = {**raw, "conversation_history": [dict(reversed(m.items())) for m in source]}
    if _observe(renamed) != baseline or _observe(both) != baseline:
        raise ValueError("alias or object key order changed the result")

    # Preserve the original question, final answer, call IDs and top-level tool_calls.
    pos = next((i for i, m in enumerate(source) if m.get("role") == "tool"), None)
    if pos is None or type(source[pos].get("token_count")) is not int:
        raise ValueError("expected a counted tool response")
    usage = holmes_io.usage(raw)
    if "total_tokens" not in usage:
        raise ValueError("missing billed usage")
    blocked = Counter()
    for label, change in (
        ("tool_text", {"content": "[synthetic replacement]"}),
        ("tool_count", {"token_count": source[pos]["token_count"] + 1}),
    ):
        other = list(source)
        other[pos] = {**source[pos], **change}
        for a, b in ((source, other), (other, source)):
            _reject({**raw, "messages": a, "conversation_history": b}, usage)
            blocked[label + "_conflicts_blocked"] += 1
            blocked["usage_preserved_on_conflict"] += 1
    if reviewer.digest(raw) != saved:
        raise ValueError("mutated input")
    return {
        "runs": 1,
        "calls": len(trace["events"]),
        "turns": trace["turns"],
        "original_drafts": int(bool(edits)),
        "renamed_unchanged": 1,
        "two_matching_unchanged": 1,
        **blocked,
    }


def reproduce():
    totals = Counter()
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        totals.update(check(holmes_io.read_response(path)))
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
