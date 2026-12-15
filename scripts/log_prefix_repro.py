"""Replay local repeat checks with recorded result parameters and the original turn boundaries."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_arguments_repro as upstream
from scripts.trajectory_cost import sources
from triage.holmes_io import read_response
from triage.log_arguments import diagnose, inspect
from triage.trajectory import review

TOOL = "fetch_pod_logs"
REFUSAL = "Refusing to run this tool call"
FIELDS = ("queries", "blocked", "peer_sensitive", "inconsistent", "result_differs")


def _history(record, trace):
    if (
        type(record.get("num_compactions")) is not int
        or record["num_compactions"] != 0
        or trace["state"] == "record_only"
        or any(f["code"] in ("incomplete_trace", "run_error") for f in trace["findings"])
        or any(e["visible_from"] != e["turn"] + 1 for e in trace["events"])
    ):
        raise ValueError("requires an uncompressed, linked investigation with complete batches")
    calls = record["tool_calls"]
    for call in calls:
        result = call.get("result")
        # Even a different tool with a malformed result can make the upstream
        # check catch an exception and allow a call. Do not treat that as a pass.
        if (
            not isinstance(call.get("tool_name"), str)
            or not isinstance(result, dict)
            or "params" not in result
            or (result["params"] is not None and not isinstance(result["params"], dict))
        ):
            raise ValueError("unusable previous result")
    return [{"tool_name": c["tool_name"], "result": {"params": c["result"]["params"]}} for c in calls]


def _read_arguments(raw):
    if not isinstance(raw, str) or len(raw) > 65536:
        raise ValueError("unavailable arguments")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}  # upstream dispatcher uses an empty object on a parser error
    if not isinstance(parsed, dict):
        raise TypeError("unsupported argument shape")
    return parsed


def _bounds(api, params, prior, peers):
    """Check both extremes of the shared history. A duplicate cannot disappear on append."""
    errors = api.counts.errors
    low = api.guard(TOOL, params, prior)
    high = api.guard(TOOL, params, prior + peers) if peers else low
    if api.counts.errors != errors or (low and not high):
        raise ValueError("inconclusive repeat check")
    return low, high


def _refusal(result):
    error = result.get("error")
    return isinstance(error, str) and error.startswith(REFUSAL)


def _check(api, raw, result, prior, peers, origins):
    params = _read_arguments(raw)
    low, high = _bounds(api, params, prior, peers)
    blocked = _refusal(result)
    if blocked:
        # Two same-turn refusals cannot be each other's first duplicate.
        source = low or _bounds(api, params, origins, [])[0]
        consistent = bool(
            source
            and result["status"] == "error"
            and result["error"] == source.error
            and result["params"] == params
        )
    else:
        consistent = not low
    return {
        "queries": 1,
        "blocked": int(blocked),
        "peer_sensitive": int(bool(low) != bool(high)),
        "inconsistent": int(not consistent),
        "result_differs": int(result["params"] != params),
    }


def _invoke(api, raw, history, expected):
    # _step never appends for this stage. Each branch owns a fresh history.
    errors = api.counts.errors
    result = upstream._step(api, raw, "alternative", list(history), expected)
    if api.counts.errors - errors != int(result["status"] == "missing_namespace"):
        raise ValueError("unexpected dispatch error")
    if result["warnings"] != int(not expected) or result["backend_calls"] != int(
        result["status"] == "reached_backend"
    ):
        raise ValueError("unexpected dispatcher counters")
    return result["status"]


def _experiment(api, row, raw, prior, peers, original):
    problem = diagnose(raw)
    if not problem or row["field"] != problem.key:
        raise ValueError("changed request")
    completed = prior + peers + [original]

    def dispatch(text, expected):
        first = _invoke(api, text, prior, expected)
        last = _invoke(api, text, prior + peers, expected) if peers else first
        return {"earlier_turns": first, "with_peers": last}

    unmodified = dispatch(raw, {})
    if "missing_namespace" not in unmodified.values():
        raise ValueError("original outcome conflicts with history")
    note = {
        "turn": row["turn"],
        "call": row["call"],
        "field": row["field"],
        "defect": row["defect"],
        "previous": len(prior),
        "parallel": len(peers),
        "original": unmodified,
        "retry_original": _invoke(api, raw, completed, {}),
        "replace": None,
        "retry_quoted": None,
    }
    if problem.quoted:
        note["replace"] = dispatch(problem.quoted, problem.params)
        note["retry_quoted"] = _invoke(api, problem.quoted, completed, problem.params)
    return note


def _branch_effect(api, row, request, note, history, events, requests):
    """Hold the future requests fixed for a mechanical check, never score a hypothetical diagnosis."""
    controls = [c for c in row["comparisons"] if c["exact"]]
    if not controls or not note["replace"] or set(note["replace"].values()) != {"reached_backend"}:
        return []
    params = diagnose(request).params
    changed = history.copy()
    changed[row["call"] - 1] = {"tool_name": TOOL, "result": {"params": params}}
    effects = []
    for c in controls:
        future = c["call"]
        new = _read_arguments(requests[future])
        previous = [e["call"] - 1 for e in events if e["turn"] < c["turn"]]
        old, updated = [bool(_bounds(api, new, [h[i] for i in previous], [])[0]) for h in (history, changed)]
        effects.append({"call": future, "before_blocked": old, "replaced_blocked": updated})
    return effects


def analyze(api, record):
    trace = review(record)
    history = _history(record, trace)
    by_id = {
        q["id"]: q["function"].get("arguments")
        for m in record.get("messages") or record["conversation_history"]
        if m.get("role") == "assistant"
        for q in m.get("tool_calls") or []
    }
    requests = {i: by_id[c["tool_call_id"]] for i, c in enumerate(record["tool_calls"], 1)}
    events = trace["events"]
    confirmed = inspect(record, trace)
    targets = {r["call"]: r for r in confirmed["rows"]} if confirmed else {}
    totals = Counter(dict.fromkeys(FIELDS, 0))
    rows, eligible = [], []
    with api.lock:
        for event in events:
            if event["tool"] != TOOL:
                continue
            i, turn = event["call"], event["turn"]
            prior = [history[e["call"] - 1] for e in events if e["turn"] < turn]
            ids = [e["call"] - 1 for e in events if e["turn"] == turn and e["call"] != i]
            peers = [history[j] for j in ids]
            origins = [history[j] for j in ids if not _refusal(record["tool_calls"][j]["result"])]
            totals.update(
                _check(api, requests[i], record["tool_calls"][i - 1]["result"], prior, peers, origins)
            )
            if i in targets:
                eligible.append((i, prior, peers))
        # A calibration failure anywhere in this run invalidates its projections.
        if totals["inconsistent"]:
            return {"calibration": dict(totals), "cases": []}
        for i, prior, peers in eligible:
            row = targets[i]
            note = _experiment(api, row, requests[i], prior, peers, history[i - 1])
            note["later_identical"] = _branch_effect(api, row, requests[i], note, history, events, requests)
            rows.append(note)
    return {"calibration": dict(totals), "cases": rows}


def learning(api, source):
    paths = sources(source)
    totals = Counter()
    rows = []
    rejected = []
    for path in paths:
        result = analyze(api, read_response(path))
        totals.update(result["calibration"])
        if result["calibration"]["inconsistent"]:
            rejected.append(path.stem)
        rows.extend({"source": path.stem, **r} for r in result["cases"])
    return {
        "sha": upstream.SHA,
        "runs": len(paths),
        "calibration": dict(totals),
        "inconsistent_runs": rejected,
        "cases": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", type=Path)
    group.add_argument("--installed", action="store_true")
    parser.add_argument(
        "--learn", type=Path, required=True, help="One FL pilot file or the approved FL directory"
    )
    args = parser.parse_args(argv)
    try:
        api = upstream.load(upstream.installed_root() if args.installed else args.source)
        result = learning(api, args.learn)
    except Exception:  # noqa: BLE001 - no raw arguments or upstream exception text
        parser.exit(2, "Inconclusive replay. Verify source, dependencies and complete uncompressed FL input.\n")
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
