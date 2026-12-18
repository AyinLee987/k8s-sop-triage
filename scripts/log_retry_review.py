"""Freeze each log query before seeing its reply, then compare with the recorded outcome."""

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
    holmes_io,
    log_filter_guard,
    log_parallel,
    log_retry,
    query_arguments,
    query_review,
    tool_evidence,
    turn_replay,
)


def _require(condition):
    if not condition:
        raise ValueError("incomplete log retry audit")


def _freeze(messages, indices):
    """Recompute every prefix. No current reply, later request or archive result enters scan."""
    seen, rows, batches = {}, [], 0
    for pos, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        count = 0
        for req in message.get("tool_calls") or []:
            cid = req["id"]
            seen[cid] = indices[cid]
            count += int(req["function"]["name"] == log_retry.TOOL)
        if count:
            before = log_retry.scan(messages[: pos + 1], seen)["decisions"]
            _require(before[: len(rows)] == rows and len(before) == len(rows) + count)
            rows = before
            batches += 1
    return rows, batches


def _refused(raw, params, step, message):
    """Verify a specific guard error after freezing the prefix, never as a successful page."""
    if step["changes"]:
        return False
    return refusal_matches(raw, params[step["call"]], step["call"], step["prior"][0], message)


def refusal_matches(raw, params, call, prior, message):
    """Check both stored parameter sets as well as the specific guard text and error."""
    tool = raw["tool_calls"][call - 1]
    saved = tool["result"]
    before = raw["tool_calls"][prior - 1]["result"]
    # An explicit error makes the ordinary prefix reader abstain. Check the
    # exact refusal independently, including the original echo and call ID.
    if not all(tool_evidence.agrees_with_error(e, log_retry.REPEAT_TEXT) for e in (message, tool, saved)):
        return False
    issue, body = tool_evidence.unpack(
        message.get("content"), params, tool["tool_call_id"], log_retry.TOOL, require_echo=True
    )
    return (
        not issue
        and body == log_retry.REPEAT_TEXT + ":\n\n"
        and saved.get("status") == "error"
        and saved.get("error") == log_retry.REPEAT_TEXT
        and saved.get("data") in (None, "")
        and holmes_io._same_json(saved.get("params"), params)
        and holmes_io._same_json(before.get("params"), params)
    )


def _verified_empty(call, message, params, after, *, text_only=True):
    # Filter contradictions must empty the input before the time window.
    # Parallel comparisons also permit a verified empty result after time filtering.
    if after["kind"] != "empty" or (text_only and after["matched"] != after["excluded"]):
        return False
    name, cid, result = call["tool_name"], call["tool_call_id"], call["result"]
    if (
        name != log_retry.TOOL
        or result.get("status") != "no_data"
        or not query_arguments._single_receipt(call)
        or not holmes_io._same_json(result.get("params"), params)
        or any(
            entry.get("role", "tool") != "tool"
            or entry.get("name", name) != name
            or entry.get("tool_name", name) != name
            or entry.get("tool_call_id", cid) != cid
            or entry.get("images") not in (None, [])
            for entry in (call, message, result)
        )
        or any(entry.get("data") not in (None, "") for entry in (call, message))
        or {"result", "params", "tool_coach_hint", "endpoint_query_hint"}.intersection(message)
        or tool_evidence.result_problem(call, params, message=message)
    ):
        return False
    state, body = turn_replay.visible_body(params, message, name)
    return (
        state == "verified"
        and isinstance(result.get("data"), str)
        and body == result["data"].replace("\r\n", "\n")
    )


def _filters(warnings, frozen, obs, ledger, params, replies, tools):
    prior = {x["call"]: x for x in frozen}
    counts, rows = Counter(), []
    for warning in warnings:
        n = warning["call"]
        step, after, row = prior[n], obs[n], ledger[n]
        _require(warning["turn"] == step["turn"] < after["visible_from"])
        overlap = step["state"] == "compare" and step["bounds"][1] == 0
        verified = warning["source"] == "sent" and _verified_empty(tools[n - 1], replies[n], params[n], after)
        counts.update(
            warnings=1,
            overlap=int(overlap),
            additional=int(not overlap),
            verified_empty=int(verified),
            tokens_once=row["tokens_once"],
            exposure=row["exposure"],
        )
        counts["source_" + warning["source"]] += 1
        counts["state_" + step["state"]] += 1
        if not overlap:
            counts.update(additional_tokens_once=row["tokens_once"], additional_exposure=row["exposure"])
        rows.append(
            {
                "request": warning,
                "previous_state": step["state"],
                "overlap": overlap,
                "visible_from": after["visible_from"],
                "verified_empty": verified,
                "counts": {key: after[key] for key in log_retry.COUNTERS} if verified else None,
            }
        )
    return {"counts": dict(sorted(counts.items())), "warnings": rows}


def _parallel(messages, indices, frozen, observations, params, replies, tools):
    # Assemble each decision independently. Verify it does not change once
    # the current replies and the rest of the investigation are available.
    by_turn = {}
    for row in frozen:
        if row["state"] == "parallel":
            by_turn.setdefault(row["turn"], []).append(row["call"])
    turn = 0
    plans = {}
    for i, msg in enumerate(messages):
        if msg["role"] != "assistant":
            continue
        turn += 1
        if turn in by_turn:
            visible = log_parallel.assess(messages[: i + 1], indices)
            plans.update((n, visible[n]) for n in by_turn[turn])
    _require(plans == log_parallel.assess(messages, indices))
    counts = Counter(decisions=len(plans), warnings=0, confirmed_warnings=0)
    rows = []
    for number, plan in plans.items():
        counts[plan["state"]] += 1
        counts["warnings"] += int(plan["warn"])
        confirmed = all(
            _verified_empty(tools[n - 1], replies[n], params[n], observations[n], text_only=False)
            for n in plan["prior"]
        )
        counts["verified_batches"] += int(confirmed)
        counts["confirmed_warnings"] += int(plan["warn"] and confirmed)
        counts["any_possible"] += int(any(p["state"] == "possible" for p in plan["pages"]))
        rows.append({"call": number, "decision": plan, "verified_empty_batch": confirmed})
    return {"counts": dict(sorted(counts.items())), "rows": rows}


def audit(raw, *, check_filters=False, parallel=False):
    messages = holmes_io.history(raw)
    _require(messages and messages[-1].get("role") == "assistant")
    indices = {c["tool_call_id"]: i for i, c in enumerate(raw["tool_calls"], 1)}
    _require(len(indices) == len(raw["tool_calls"]))
    warnings = log_filter_guard.planned(messages, indices) if check_filters else []
    frozen, batches = _freeze(messages, indices)
    full = log_retry.scan(messages, indices)
    _require(full["decisions"] == frozen)
    # Only retrospective reporting reads the ledger and archived status.
    _, rows = trajectory_cost.audit(raw)
    ledger = {r["call"]: r for r in rows if r["tool"] == log_retry.TOOL}
    obs = {r["call"]: r for r in full["observations"]}
    _require(
        len(obs) == len(ledger) == len(frozen) and obs.keys() == ledger.keys() == {d["call"] for d in frozen}
    )
    params = {
        indices[req["id"]]: query_review._object(req["function"]["arguments"])
        for message in messages
        if message["role"] == "assistant"
        for req in message.get("tool_calls") or []
        if req["function"]["name"] == log_retry.TOOL
    }
    replies = {indices[m["tool_call_id"]]: m for m in messages if m["role"] == "tool"}
    unverified = set()
    counts = Counter(log_requests=len(frozen), prefixes=batches)
    comparisons = []
    for step in frozen:
        call = step["call"]
        after, row = obs[call], ledger[call]
        _require(row["turn"] == step["turn"] < after["visible_from"])
        counts["state_" + step["state"]] += 1
        if after["kind"] == "empty":
            tool = raw["tool_calls"][call - 1]
            issue = tool_evidence.result_problem(tool, params[call], message=replies[call])
            # A broken ledger or parameter link still invalidates the audit.
            # A status conflict can mask a second, independent parameter mismatch.
            _require(row["status"] == "no_data")
            if issue:
                if "params" in tool["result"]:
                    _require(
                        tool_evidence.parameters_match(log_retry.TOOL, params[call], tool["result"]["params"])
                    )
                unverified.add(call)
                counts["unverified_empty"] += 1
            else:
                counts["verified_empty"] += 1
        if step["state"] != "compare":
            continue
        (prior,) = step["prior"]
        before = obs[prior]
        _require(before["kind"] == "empty" and before["visible_from"] == step["visible_from"] <= step["turn"])
        _require(row["status"] in ("success", "no_data", "error"))
        zero = step["bounds"][1] == 0
        category = "zero" if zero else "possible"
        counts[category] += 1
        counts[category + "_" + row["status"]] += 1
        if zero:
            for key in ("tokens_once", "exposure"):
                counts["flagged_" + key] += row[key]
            counts["reason_" + step["reason"]] += 1
        outcome = {k: row[k] for k in ("status", "tokens_once", "exposure")}
        if call in unverified:
            outcome["empty_unverified"] = True
        if prior in unverified:
            outcome["previous_empty_unverified"] = True
        elif _refused(raw, params, step, replies[call]):
            counts["repeat_refusal"] += 1
            outcome["repeat_refusal"] = True
        comparisons.append({"request": step, "previous": before, "reply": after, "recorded": outcome})
    report = {"counts": dict(sorted(counts.items())), "comparisons": comparisons}
    if check_filters:
        report["filter_checks"] = _filters(warnings, frozen, obs, ledger, params, replies, raw["tool_calls"])
    if parallel:
        report["parallel"] = _parallel(messages, indices, frozen, obs, params, replies, raw["tool_calls"])
    return report


def reproduce(*, check_filters=False, parallel=False):
    totals, runs = Counter(), {}
    filters, extra = Counter(), Counter()
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        run = audit(holmes_io.read_response(path), check_filters=check_filters, parallel=parallel)
        if parallel:
            extra.update(run["parallel"]["counts"])
        if check_filters:
            filters.update(run["filter_checks"]["counts"])
            filters["with_warnings"] += bool(run["filter_checks"]["warnings"])
        totals.update(run["counts"])
        totals["runs"] += 1
        totals["with_comparison"] += bool(run["comparisons"])
        totals["with_zero"] += bool(run["counts"].get("zero"))
        runs[path.stem] = run
    report = {"version": 1, "counts": dict(sorted(totals.items())), "runs": runs}
    if check_filters:
        report["filter_checks"] = dict(sorted(filters.items()))
    if parallel:
        report["parallel"] = dict(sorted(extra.items()))
    return report


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument(
        "--check-filters", action="store_true", help="also check contradictions before the first reply"
    )
    cli.add_argument("--parallel", action="store_true", help="check every prior page independently")
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        options = {k: True for k in ("check_filters", "parallel") if getattr(args, k)}
        data = reproduce(**options)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(data, indent=2, allow_nan=False) + "\n")
    except (OSError, TypeError, ValueError, KeyError, IndexError, RecursionError, AttributeError):
        cli.exit(2, "Cannot verify the complete log cohort or write the report.\n")
    summary = "parallel" if args.parallel else "filter_checks" if args.check_filters else "counts"
    print(json.dumps(data[summary]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
