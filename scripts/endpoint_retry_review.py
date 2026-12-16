"""Compare dispatch-only EndpointSlice checks with later visible results. No replayed queries."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import endpoint_retry, holmes_io, trajectory


def _require(valid):
    if not valid:
        raise ValueError("incomplete retry audit")


def _freeze(messages, indices, replay_mode):
    """Stop at every jq batch, including unparseable and unrelated requests."""
    issued, rows, checked = {}, [], 0
    for pos, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        count = 0
        for req in message.get("tool_calls") or []:
            cid = req["id"]
            issued[cid] = indices[cid]
            count += int(req["function"]["name"] == "kubernetes_jq_query")
        if count:
            prefix = endpoint_retry.scan(messages[: pos + 1], issued, replay_mode=replay_mode)
            _require(prefix["decisions"][: len(rows)] == rows)
            rows = prefix["decisions"]
            checked += count
    return rows, checked


def _length_mentions(raw, messages, indices, numbers):
    """Look only for literal coincidences in the parsed terminal report, not reasoning."""
    report = trajectory.parse_report(raw)
    if not report or messages[-1].get("content") != raw.get("result", raw.get("analysis")):
        return {"checked": False}
    text = json.dumps(report, ensure_ascii=False)
    digits = set(re.findall(r"[0-9]+", text))
    actions, aliases, values = {}, 0, set()
    for message in messages:
        if message["role"] == "assistant":
            for req in message.get("tool_calls") or []:
                call = indices[req["id"]]
                if call in numbers:
                    actions[call] = endpoint_retry._request(req, call, 0)
        elif message["role"] == "tool":
            call = indices[message["tool_call_id"]]
            if call not in numbers:
                continue
            action = actions[call]
            data, category = endpoint_retry._reply(action, message, replay_mode=raw.get("endpoint_feedback_mode"))
            _require(category == "nonempty")
            key = action.shape.length_key
            aliases += int(key in text)
            rows = data["results"][0] if action.shape.wrapped else data["results"]
            _require(len(rows) == numbers[call])
            values.update(str(row[key]) for row in rows)
    return {
        "checked": True,
        "aliases_present": aliases,
        "distinct_values": len(values),
        "numeric_overlaps": len(values & digits),
    }


def audit(raw):
    # Prediction never receives the answer, usage data, response status or
    # tool archive. Preserve the original call numbers as coordinates only.
    messages = holmes_io.evidence_history(raw)
    _require(messages and messages[-1].get("role") == "assistant")
    indices = {c["tool_call_id"]: i for i, c in enumerate(raw["tool_calls"], 1)}
    _require(len(indices) == len(raw["tool_calls"]))
    mode = raw.get("endpoint_feedback_mode")
    frozen, checked = _freeze(messages, indices, mode)
    replay = endpoint_retry.scan(messages, indices, replay_mode=mode)
    _require(replay["decisions"] == frozen)
    decisions = {d["call"]: d for d in frozen}
    replies = {obs["call"]: obs for obs in replay["observations"]}
    _require(decisions.keys() == replies.keys() and len(decisions) == len(frozen))
    _, costs = trajectory_cost.audit(raw)
    ledger = {r["call"]: r for r in costs}
    _require(checked == sum(row["tool"] == "kubernetes_jq_query" for row in costs))
    totals = Counter(jq_requests=checked, slice_requests=len(frozen))
    comparisons = []
    for call, step in decisions.items():
        _require(step["turn"] == ledger[call]["turn"] < replies[call]["visible_from"])
        _require(all(replies[c]["visible_from"] <= step["turn"] for c in step["prior"]))
        totals["initial_observations" if step["relation"] == "first" else "followups"] += 1
        if step["relation"] != "same_filter":
            continue
        totals["same_filter"] += 1
        if step["risks"]:
            totals["dispatch_warnings"] += 1
        if step["repeated"]:
            totals["repeat_warnings"] += 1
        observation = replies[call]
        matched = observation.get("issue") in step["risks"]
        repeated = observation.get("issue") in step["repeated"]
        ambiguous = observation.get("risk_only") in step["risks"]
        if ambiguous:
            totals["ambiguous_issues"] += 1
        if step["ambiguous_prior"]:
            totals["warnings_after_ambiguous_issue"] += 1
        if matched:
            totals["matching_issues"] += 1
        if repeated:
            totals["repeated_issues"] += 1
        if step["risks"]:
            for k in ("tokens_once", "exposure"):
                totals["warned_" + k] += ledger[call][k]
        comparisons.append(
            {
                "call": call,
                "matched": matched,
                "ambiguous": ambiguous,
                "repeated": repeated,
                "tokens_once": ledger[call]["tokens_once"],
                "exposure": ledger[call]["exposure"],
            }
        )
    lengths = {c: r["serialized_lengths"] for c, r in replies.items() if r.get("serialized_lengths")}
    result = {
        "counts": dict(totals),
        "dispatch": frozen,
        "observations": replay["observations"],
        "same_filter_checks": comparisons,
    }
    if lengths:
        result["terminal_overlap"] = _length_mentions(raw, messages, indices, lengths)
    return result


def reproduce():
    totals = Counter()
    runs = {}
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        item = audit(holmes_io.read_response(path))
        totals.update(item["counts"])
        totals["runs"] += 1
        if item["dispatch"]:
            runs[path.stem] = item
    return {"version": 2, "counts": dict(sorted(totals.items())), "runs": runs}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        result = reproduce()
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    except (OSError, TypeError, ValueError, KeyError, IndexError, RecursionError, AttributeError):
        cli.exit(2, "Cannot verify the complete cohort or write the report.\n")
    print(json.dumps(result["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
