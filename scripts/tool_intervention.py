"""Exhaustive repairs of small scripted Holmes investigations. No model, cluster or historical requests."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from copy import deepcopy
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from scripts import endpoint_dispatch_repro as endpoint
from scripts import log_arguments_repro as upstream
from scripts import review_pairs
from triage import (
    holmes_io,
    query_arguments,
    query_review,
    tool_evidence,
    tool_localization,
    trajectory,
    turn_replay,
)

# An inner tuple is one assistant decision. Later requests stay in place, even
# if an earlier edit makes the repeated request unnecessary or inadmissible.
_SERIAL = (("log_error",), ("query_error",))
_CASES = {
    "serial": _SERIAL,
    "query_first": _SERIAL[::-1],
    "parallel": (("log_error", "query_error"),),
    "log_recovered": (*_SERIAL, ("log_ok",)),
    "query_recovered": (*_SERIAL, ("query_ok",)),
    "both_recovered": (*_SERIAL, ("log_ok", "query_ok")),
    "query_only": (("log_ok", "query_error"),),
    "log_only": (("query_ok", "log_error"),),
    "clean": (("log_ok", "query_ok"),),
}
_FIX = {"log_error": "log_ok", "query_error": "query_ok"}
_LOG = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "limit": 12,
    "filter": "added",
    "exclude_filter": "health",
    "start_time": "2025-01-01T00:00:00Z",
    "end_time": "2025-01-01T00:01:00Z",
}
_LINE = "2025-01-01T00:00:47Z cart item added quantity=1"
# Frozen synthetic output, checked against the pinned formatter by tool_recovery.
_BAR = "=" * 80
_PAGE = f"""{_LINE}

{_BAR}
LOG QUERY METADATA
{_BAR}
Time Context:
- Query executed at: 2025-01-01T00:02:00Z (UTC)

Query Parameters:
- Pod: frontend-synthetic
- Namespace: boutique
- Log source: Current and previous container logs
- Log time range: 2025-01-01T00:00:00Z (UTC) to 2025-01-01T00:01:00Z (UTC) (1 minute)
  Started: 2 minutes ago | Ended: 1 minute ago

Total logs found before filtering: 1

Filtering Applied:
  1. Include filter: 'added'
     → Matched: 1 logs (100.0% of total)

  2. Exclude filter: 'health'
     → Excluded: 0 logs
     → Remaining: 1 logs

Display: Showing all 1 logs
{_BAR}"""


def _require(ok):
    if not ok:
        raise ValueError("unexpected intervention outcome")


def _faults(turns):
    """The schedule supplies the injected error coordinates, without consulting a detector."""
    number, faults = 0, {}
    for turn, actions in enumerate(turns, 1):
        for action in actions:
            number += 1
            if action in _FIX:
                faults[number] = turn
    return faults


def _change(turns, edits):
    number, result = 0, []
    for actions in turns:
        batch = []
        for action in actions:
            number += 1
            batch.append(_FIX[action] if number in edits else action)
        result.append(tuple(batch))
    return tuple(result)


def _measure(record):
    trace, found = trajectory.review(record), tool_localization.locate(record)
    _require(found["state"] == "ready")
    return tuple(
        sorted({row["call"] for row in items}) for items in (review_pairs._suspects(trace), found["first"])
    )


def _minimal(trials):
    winners = [item["edits"] for item in trials if item["complete"]]
    return [edits for edits in winners if not any(set(other) < set(edits) for other in winners)]


def _case(turns, execute):
    faults = _faults(turns)
    earliest = min(faults.values(), default=None)
    labels = [k for k, turn in faults.items() if turn == earliest]
    trials = []
    for size in range(len(faults) + 1):
        for edits in combinations(faults, size):
            record, outcome = execute(_change(turns, edits))
            if not edits:
                original = record
            _require(set(outcome) == {"log", "query", "blocked", "complete_from"})
            _require(type(outcome["log"]) is type(outcome["query"]) is bool)
            blocked = outcome["blocked"]
            _require(isinstance(blocked, list) and len(set(blocked)) == len(blocked))
            _require(all(type(n) is int and 1 <= n <= sum(map(len, turns)) for n in blocked))
            complete, when = outcome["log"] and outcome["query"], outcome["complete_from"]
            _require((type(when) is int and 2 <= when <= len(turns) + 1) if complete else when is None)
            trials.append({"edits": list(edits), **outcome, "complete": complete})
    # Predictions cannot decide which interventions to try, or what counts as a repair.
    minimal = _minimal(trials)
    baseline, evidence = _measure(original)
    return {
        "label_calls": labels,
        "baseline_calls": baseline,
        "evidence_calls": evidence,
        "trials": trials,
        "minimal_edits": minimal,
    }


def study(execute):
    cases = {name: _case(turns, execute) for name, turns in _CASES.items()}
    faults = [case for case in cases.values() if case["label_calls"]]
    incomplete = [case for case in cases.values() if not case["trials"][0]["complete"]]
    trials = [trial for row in cases.values() for trial in row["trials"]]
    summary = {
        "cases": len(cases),
        "trials": len(trials),
        "with_faults": len(faults),
        "baseline_first_exact": sum(c["baseline_calls"] == c["label_calls"] for c in faults),
        "evidence_first_exact": sum(c["evidence_calls"] == c["label_calls"] for c in faults),
        "already_complete_with_faults": sum(c["trials"][0]["complete"] for c in faults),
        "incomplete": len(incomplete),
        "some_edit_sufficient": sum(bool(c["minimal_edits"]) for c in incomplete),
        "first_group_sufficient": sum(
            row["complete"] for c in incomplete for row in c["trials"] if row["edits"] == c["label_calls"]
        ),
        "refused_repeats": sum(len(row["blocked"]) for row in trials),
    }
    return {"summary": summary, "cases": cases}


def _log_request(number, action):
    raw = json.dumps(_LOG)
    if action == "log_error":
        raw = raw.replace('"added"', "added")
    fn = {"name": "fetch_pod_logs", "arguments": raw}
    return {"id": f"synthetic-{number}", "type": "function", "function": fn}


def _send_log(api, request, history):
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    worker = SimpleNamespace(id=request["id"], function=SimpleNamespace(**request["function"]))
    call = api.invoke(worker, history, trace_span=span)
    return call.to_llm_message(), call.to_client_dict()


def _send_query(api, run, request, history, blocked):
    executor = api.invoke.__self__.tool_executor
    get_tool = executor.get_tool_by_name
    try:
        return endpoint._send(api, run, request, history, blocked=blocked, replay_mode=None)
    finally:
        executor.get_tool_by_name = get_tool


def _observe(request, message, client, action, repeated, *, expected_log=_PAGE):
    """Require the actual visible target data. A successful wrapper cannot stand in for it."""
    fn, result = request["function"], client["result"]
    _require(query_arguments.receipt_consistent(client, request, message))
    _require(fn["name"] == message["name"] == client["tool_name"])
    # Check the predeclared treatment independently of a self-consistent echo.
    if action in ("log_ok", "log_error"):
        _require(
            fn["name"] == "fetch_pod_logs"
            and fn["arguments"] == _log_request(1, action)["function"]["arguments"]
        )
    else:
        _require(action in ("query_ok", "query_error") and fn["name"] == "kubernetes_jq_query")
        expr = endpoint._CORRECT if action == "query_ok" else endpoint._REPEATED
        _require(holmes_io._same_json(holmes_io.parse_object(fn["arguments"]), endpoint._params(expr)))
    if repeated:
        _require(result["status"] == "error" and result["error"].startswith("Refusing to run this tool call"))
        _require(result["error"] in message["content"] and not result["data"])
        return None
    if action == "log_error":
        _require(result["status"] == "error" and not result["params"])
        _require(result["error"] == 'Tool call failed: Missing param "namespace"')
        _require(result["error"] in message["content"] and not result["data"])
        return None
    params = holmes_io.parse_object(fn["arguments"])
    _require(result["status"] == "success" and holmes_io._same_json(result["params"], params))
    _require(tool_evidence.result_problem(client, params, message=message) is None)
    _require(all(entry.get("images") in (None, []) for entry in (result, client, message)))
    state, body = turn_replay.visible_body(params, message, fn["name"])
    _require(state == "verified" and body == result["data"])
    if action == "log_ok":
        _require(body == expected_log)
        return "log" if body == _PAGE else None
    data = holmes_io.parse_object(body)
    category = query_review._classify("jq", params, data)
    _require(category == ("jq_index" if action == "query_error" else "nonempty"))
    # Exactly three fixture slices were scanned, including the excluded cohort.
    _require(data["total_items_processed"] == 3 and data["scope"]["api_version"] == "discovery.k8s.io/v1")
    if action == "query_error":
        return None
    _require(data["stderr"] is None and data["matches_found"] == 2)
    # The backend also checks these results directly, before Holmes serialization.
    _require(
        data["results"]
        == [
            {"owner": "first", "peers": ["192.0.2.1", "192.0.2.2"]},
            {"owner": "second", "peers": ["2001:db8::1", "2001:db8::2"]},
        ]
    )
    return "query"


def _request(number, action):
    if action in ("log_error", "log_ok"):
        return _log_request(number, action)
    _require(action in ("query_error", "query_ok"))
    expr = endpoint._REPEATED if action == "query_error" else endpoint._CORRECT
    return endpoint._request(number, expr)


def _batch(messages, actions, offset, choose):
    requests = [_request(i, a) for i, a in enumerate(actions, offset + 1)]
    if choose is None:
        return actions, requests
    # Decide on all peers before dispatching any of them. The chooser only
    # gets the visible prefix, never the fixture names, scores or suffix.
    initial = endpoint._assistant(*requests)
    chosen = choose(deepcopy([*messages, initial]))
    actual = chosen["tool_calls"]
    _require(holmes_io._same_json(chosen, {**initial, "tool_calls": actual}))
    _require(type(actual) is list and len(actual) == len(requests))
    selected = []
    for n, (old, new, action) in enumerate(zip(requests, actual, actions, strict=True), offset + 1):
        if not holmes_io._same_json(old, new):
            _require(action in _FIX and holmes_io._same_json(new, _request(n, _FIX[action])))
            action = _FIX[action]
        selected.append(action)
    return tuple(selected), actual


def _execute(api, run, turns, *, log_at=None, choose=None):
    messages, archive, blocked = [], [], []
    evidence, issued = {}, set()
    for turn, actions in enumerate(turns, 1):
        actions, requests = _batch(messages, actions, len(archive), choose)
        replies, pending = [], []
        for number, (action, request) in enumerate(zip(actions, requests, strict=True), len(archive) + 1):
            repeated = action in issued
            expected_log = _PAGE
            if action in ("log_error", "log_ok"):
                log_api, expected_log = log_at(number) if log_at else (api, _PAGE)
                reply, client = _send_log(log_api, request, archive)
            else:
                reply, client = _send_query(api, run, request, archive, repeated)
            if item := _observe(request, reply, client, action, repeated, expected_log=expected_log):
                evidence.setdefault(item, turn + 1)
            if repeated:
                blocked.append(number)
            replies.append(reply)
            pending.append(client)
        # Peers see only earlier turns, and cannot rely on one another's replies.
        issued.update(actions)
        messages.extend([endpoint._assistant(*requests), *reversed(replies)])
        archive.extend(pending)
    answer = '{"root_causes":[]}'
    messages.append({"role": "assistant", "content": answer})
    record = {"messages": messages, "tool_calls": archive, "result": answer, "num_llm_calls": len(turns) + 1}
    decoded = holmes_io.parse_object(json.dumps(record, allow_nan=False))
    return decoded, {
        "log": "log" in evidence,
        "query": "query" in evidence,
        "blocked": blocked,
        "complete_from": max(evidence.values()) if len(evidence) == 2 else None,
    }


def _backend(source, page):
    api = upstream.load(source)

    def fetch(params):
        # A single fixed synthetic backend page, only for the exact intended query.
        _require(holmes_io._same_json(params.model_dump(), _LOG))
        return api.structured_type(status="success", params=params.model_dump(), data=page)

    api.invoke.__self__.tool_executor.get_tool_by_name()._toolset.fetch_pod_logs = fetch
    return api


def reproduce(source, jq):
    api = _backend(source, _PAGE)
    with controls._verified_jq(jq) as run:
        result = study(lambda turns: _execute(api, run, turns))
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": upstream.SHA,
        "jq_version": controls._VERSION,
        **result,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = reproduce(args.source, args.jq)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except Exception:  # noqa: BLE001 - upstream errors may contain arguments
        cli.exit(2, "Cannot verify the pinned tools, synthetic interventions or output file.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
