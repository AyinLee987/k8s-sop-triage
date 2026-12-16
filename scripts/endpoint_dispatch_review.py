"""Freeze EndpointSlice options before each batch. No model, tool or historical query execution."""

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
    endpoint_dispatch,
    endpoint_repair,
    endpoint_retry,
    holmes_io,
    trajectory,
)


def _require(condition):
    if not condition:
        raise ValueError("incomplete dispatch audit")


def _freeze(messages, indices, mode):
    issued, choices, proposed = {}, [], {}
    jq = 0
    for pos, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        batch = message.get("tool_calls") or []
        for req in batch:
            cid = req["id"]
            _require(cid not in issued)
            issued[cid] = indices[cid]
        n = sum(r["function"]["name"] == endpoint_retry._TOOL for r in batch)
        if not n:
            continue
        jq += n
        current = {issued[req["id"]]: req for req in batch}
        for proposal in endpoint_dispatch.plan(messages[: pos + 1], issued, replay_mode=mode):
            choices.append(proposal.summary())
            _require((proposal.status == "offer") == (proposal.expression is not None))
            if proposal.expression is None:
                continue
            req = endpoint_retry._request(current[proposal.call], proposal.call, proposal.turn)
            _require(req and proposal.expression != req.params["jq_expr"])
            proposed[proposal.call] = dict(req.params, jq_expr=proposal.expression)
    _require(issued == indices)
    return jq, choices, proposed


def audit(raw):
    messages = holmes_io.evidence_history(raw)
    indices = {c["tool_call_id"]: n for n, c in enumerate(raw["tool_calls"], 1)}
    mode = raw.get("endpoint_feedback_mode")
    _require(len(indices) == len(raw["tool_calls"]) and messages and messages[-1]["role"] == "assistant")
    count, choices, proposals = _freeze(messages, indices, mode)
    # Now inspect original, unmodified outcomes. These can disprove the
    # prediction. They can never tell us the result of an unexecuted edit.
    _require(not raw.get("record_only"))
    _, ledger = trajectory_cost.audit(raw)
    _require(count == sum(row["tool"] == endpoint_retry._TOOL for row in ledger))
    scan = endpoint_retry.scan(messages, indices, replay_mode=mode)
    _require([r["call"] for r in choices] == [r["call"] for r in scan["decisions"]])
    replies = {r["call"]: r for r in scan["observations"]}
    _require(len(choices) == len(replies))
    later = {item.summary["call"]: item for item in endpoint_repair.proposals(raw, trajectory.review(raw))}
    counts = Counter(jq_requests=count, slice_requests=len(choices))
    outcomes = []
    for choice in choices:
        counts[choice["status"]] += 1
        call, turn = choice["call"], choice["turn"]
        original = replies[call]
        _require(turn < original["visible_from"])
        _require(all(replies[c]["visible_from"] <= turn for c in choice["controls"]))
        if call not in proposals:
            continue
        candidate = later.get(call)
        same_edit = bool(candidate and candidate.params == proposals[call])
        matched = original.get("issue") == "address_index"
        counts["original_address_errors"] += int(matched)
        counts["same_as_later_edit"] += int(same_edit)
        outcomes.append(
            {
                "call": call,
                "visible_from": original["visible_from"],
                "original_address_error": matched,
                "same_as_later_edit": same_edit,
            }
        )
    return {"counts": dict(counts), "dispatch": choices, "original_outcomes": outcomes}


def reproduce():
    totals = Counter()
    runs = {}
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        row = audit(holmes_io.read_response(path))
        totals.update(row["counts"])
        totals["runs"] += 1
        if row["dispatch"]:
            runs[path.stem] = row
    return {"version": 1, "historical_edits_executed": 0, "counts": dict(sorted(totals.items())), "runs": runs}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("use a new filename")
        report = reproduce()
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(encoded)
    except (OSError, KeyError, TypeError, ValueError, IndexError, RecursionError, AttributeError):
        parser.exit(2, "Cannot verify the complete cohort or write the report.\n")
    print(json.dumps(report["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
