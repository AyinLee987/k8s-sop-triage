"""Check coach receipts and evidence using new, in-memory FL histories. No dispatch or model calls."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import (
    endpoint_dispatch_review,
    endpoint_evidence_review,
    endpoint_retry_review,
    trajectory_cost,
    turn_replay_repro,
)
from scripts import log_arguments_repro as upstream
from triage import (
    blind_history,
    grading_feedback,
    holmes_io,
    query_arguments,
    query_review,
    tool_checklist,
    tool_evidence,
    tool_localization,
    trajectory,
    turn_replay,
)
from triage import coach_experiment as experiment
from triage import coach_feedback as feedback


def _require(ok):
    if not ok:
        raise ValueError("unexpected coach evidence")


def _replace(data, messages):
    return {**data, **{key: messages for key in ("messages", "conversation_history") if key in data}}


def _controls(data, position, original):
    messages = holmes_io.history(data)
    tagged = messages[position]
    key = json.dumps(feedback.KEY)
    for label, text in (
        ("omitted", original[position]["content"]),
        ("duplicate", tagged["content"].replace(key, key + ':"bad",' + key, 1)),
        ("substituted", tagged["content"].replace(key + ': "', key + ': "bad ', 1)),
    ):
        _require(text != tagged["content"])
        damaged = list(messages)
        damaged[position] = {**tagged, "content": text}
        trial = _replace(data, damaged)
        _require(experiment.check(trial, data[experiment.MODE]) == ("invalid_coach_feedback", None))
        expected = list(original)
        expected[position] = {**original[position], "content": tool_evidence._META}
        _require(holmes_io._same_json(holmes_io.evidence_history(trial), expected))
        yield label


def audit(raw, result_type, *, mode=feedback.MODE):
    """Preserve the historical counters. They cannot measure the cost of an unobserved interaction."""
    _require(mode in feedback.MODES and not grading_feedback.verified_assignment(raw))
    messages = holmes_io.history(raw)
    requests = {r["id"]: r for m in messages if m["role"] == "assistant" for r in m.get("tool_calls") or ()}
    calls = {c["tool_call_id"]: c for c in raw["tool_calls"]}
    updated, positions = list(messages), []
    for i, msg in enumerate(messages):
        if msg["role"] != "tool":
            continue
        cid = msg["tool_call_id"]
        call = result_type.model_validate(calls[cid])
        plain = call.to_llm_message()
        _require(all(holmes_io._same_json(msg.get(k), v) for k, v in plain.items()))
        if shown := feedback.trial(requests[cid], call, mode=mode):
            updated[i] = {**msg, **shown}
            positions.append(i)
    data = _replace({**raw, experiment.MODE: mode}, updated)
    fields = grading_feedback.verified_assignment(data)
    _require(fields == {experiment.MODE: mode, experiment.COUNT: len(positions)})
    _require(holmes_io._same_json(holmes_io.evidence_history(data), messages))
    _require(trajectory_cost.audit(raw) == trajectory_cost.audit(data))
    rejected = Counter()
    for i in positions:
        rejected.update(_controls(data, i, messages))
    return data, {"messages": len(calls), "hints": len(positions), "rejected": dict(rejected)}


def compare(raw, trial):
    before, after = trajectory.review(raw), trajectory.review(trial)
    _require(holmes_io._same_json(before, after))
    for read in (turn_replay.project, query_review.assess):
        _require(holmes_io._same_json(read(raw, before), read(trial, after)))
    for read in (
        blind_history.project,
        tool_localization.locate,
        tool_localization.supplement,
        tool_checklist.inspect,
        query_arguments.inspect,
        endpoint_retry_review.audit,
        endpoint_dispatch_review.audit,
        endpoint_evidence_review.audit,
    ):
        _require(holmes_io._same_json(read(raw), read(trial)))
    return turn_replay_repro.check(trial)


def reproduce(source, *, mode=feedback.MODE):
    _require(mode in feedback.MODES)
    result_type = upstream.load(source).result_type
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    rows, rejected, prefixes = [], Counter(), Counter()
    for path in paths:
        raw = holmes_io.read_response(path)
        data, row = audit(raw, result_type, mode=mode)
        rejected.update(row.pop("rejected"))
        prefixes.update(compare(raw, data))
        rows.append({"run": path.stem, **row})
    totals = {
        "runs": len(rows),
        "without_hint": sum(row["hints"] == 0 for row in rows),
        "messages": sum(row["messages"] for row in rows),
        "hints": sum(row["hints"] for row in rows),
        "rejected": dict(sorted(rejected.items())),
        "prefix_checks": prefixes["prefix_checks"],
    }
    return {"version": 1, "sha": upstream.SHA, "mode": mode, "summary": totals, "checks": rows}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--query-arguments", action="store_true", help="verify v2 including unquoted query values")
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        mode = feedback.ARGUMENT_MODE if args.query_arguments else feedback.MODE
        result = reproduce(args.source, mode=mode)
        report = json.dumps(result, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(report)
    except Exception:  # noqa: BLE001 - keep private paths, inputs and serializer errors local
        cli.exit(2, "Cannot verify histories or write the report.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
