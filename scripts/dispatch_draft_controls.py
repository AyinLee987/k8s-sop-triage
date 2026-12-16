"""Replay two synthetic pending batches through pinned Holmes dispatch. No model or cluster."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_dispatch, endpoint_controls
from scripts import endpoint_dispatch_repro as addresses
from scripts import query_argument_controls as queries
from scripts import table_column_controls as tables
from triage import (
    coach_feedback,
    dispatch_draft,
    dispatch_review,
    holmes_io,
    log_precision,
    query_review,
    turn_replay,
)

_LOG = "fetch_pod_logs"
_TABLE = "kubernetes_tabular_query"
_JQ = "kubernetes_jq_query"
_SAMPLE = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "limit": 12,
    "filter": "synthetic",
    "exclude_filter": "health",
    "start_time": "2025-01-01T00:00:00Z",
    "end_time": "2025-01-01T00:01:00Z",
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic batch")


def _call(label, name, args):
    return {"id": label, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _inputs(group, *, correct):
    failure, dropped, repaired = group
    table = _call("columns", _TABLE, tables._params(failure))
    address = _call("address", _JQ, addresses._params(addresses._INITIAL))
    peer = _call("peer", _TABLE, queries._params("table"))
    retry = _call("retry", _JQ, addresses._params(addresses._CORRECT if correct else addresses._REPEATED))
    log = _call("log", _LOG, _SAMPLE)
    follow = _call("follow", _TABLE, tables._params(repaired if correct else dropped))
    if not correct:
        fn = log["function"]
        fn["arguments"] = fn["arguments"].replace('"synthetic"', "synthetic")
    return addresses._assistant(table, address), addresses._assistant(peer, retry, log, follow)


def _data(folder, template, run, group, label, params, *, correct):
    # Choose only handwritten expressions and digest-checked table fixtures. Never run
    # an expression received from a planner, client record or model.
    if label == "peer":
        fixed = queries._compact(queries._params("table"))
        _require(params == fixed)
        out = queries._reply(folder, template, "table", fixed, True)
        _require(holmes_io.parse_object(out)["rows"] == ["north Pending"])
        return out
    if label in {"columns", "follow"}:
        item = group[0 if label == "columns" else 2 if correct else 1]
        _require(params == queries._compact(tables._params(item)))
        out = tables._reply(folder, template, item)
        tables._check_reply(item, out)
        return json.dumps(out)
    _require(label in {"address", "retry"})
    expr = addresses._INITIAL if label == "address" else addresses._CORRECT if correct else addresses._REPEATED
    fixed = addresses._params(expr)
    _require(params == queries._compact(fixed))
    return json.dumps(addresses._backend(run, fixed))


def _dispatch(api, request, earlier, backend):
    name = request["function"]["name"]
    executor = api.invoke.__self__.tool_executor
    original = executor.get_tool_by_name
    reached = []
    if name != _LOG:
        fields = queries._params(query_review.TOOLS[name])
        tool = api.tool_type(
            name=name,
            parameters={
                k: {"type": "string", "required": k in {"kind", query_review._FIELD[query_review.TOOLS[name]]}}
                for k in fields
            },
            get_parameterized_one_liner=lambda _: "",
        )

        def invoke(params, context):
            _require(context.tool_name == name and context.tool_call_id == request["id"])
            reached.append(context.tool_call_id)
            return api.structured_type(status="success", params=params, data=backend(request["id"], params))

        tool._invoke = invoke
        executor.get_tool_by_name = lambda *a, **kw: tool
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
    try:
        call = api.invoke(coach_dispatch._worker(request), earlier, trace_span=span)
        reply, client = call.to_llm_message(), call.to_client_dict()
        _require(client["tool_call_id"] == request["id"] == reply["tool_call_id"])
        _require(client["tool_name"] == name == reply["name"])
        _require(reached == ([] if name == _LOG else [request["id"]]))
        if name != _LOG:
            _require(coach_feedback.bound(request, reply, client))
        return reply, client
    finally:
        executor.get_tool_by_name = original


def _arm(source, folder, template, run, group, *, adopt):
    api = coach_dispatch._dispatcher(source, with_log_line=True)
    first, pending = _inputs(group, correct=False)
    baseline = deepcopy((first, pending))
    reads = []
    history = []

    def backend(label, params):
        reads.append(label)
        return _data(folder, template, run, group, label, params, correct=adopt)

    def send(message):
        # All siblings see only the history of completed batches. Deliver replies in reverse.
        pairs = [_dispatch(api, req, list(history), backend) for req in message["tool_calls"]]
        history.extend(client for _, client in pairs)
        return [reply for reply, _ in reversed(pairs)]

    replies = send(first)
    prefix = [first, *replies, pending]
    decisions = dispatch_review.plan(prefix)
    _require(
        [item.summary["category"] for item in decisions.items] == ["endpoint", "arguments", "table_columns"]
    )
    draft = dispatch_draft.prepare(prefix)
    _require(draft.state == "ready" and draft.positions == (2, 3, 4))
    _require(draft.message == _inputs(group, correct=True)[1])
    effective = draft.message if adopt else pending
    last = send(effective)
    _require((first, pending) == baseline)
    _require(reads == ["columns", "address", "peer", "retry", "follow"])
    _require(api.counts.backend_calls == int(adopt))
    _require(len(history) == 6 and len(last) == 4)
    calls = {r["tool_call_id"]: r for r in history}
    log = calls["log"]["result"]
    if adopt:
        state, shown = turn_replay.visible_body(_SAMPLE, last[1], _LOG)
        _require(state == "verified" and shown == log["data"])
        _require(
            log["status"] == "success" and log["params"] == _SAMPLE and "synthetic log line" in log["data"]
        )
        # Changing only the worker and leaving the old assistant message must not pass reconciliation.
        _require(not coach_feedback.bound(pending["tool_calls"][1], last[2], calls["retry"]))
        _require(not coach_feedback.bound(pending["tool_calls"][3], last[0], calls["follow"]))
    else:
        _require(
            log["status"] == "error"
            and coach_feedback.supports_hint(
                pending["tool_calls"][2], last[1], calls["log"], mode=coach_feedback.ARGUMENT_MODE
            )
        )
    data = {k: holmes_io.parse_object(c["result"]["data"]) for k, c in calls.items() if k != "log"}
    table = data["follow"]
    _require(table["count"] == 2 and data["peer"]["rows"] == ["north Pending"])
    targets = tables._target(group[0]["kind"], table)
    _require(targets == (adopt and group[0]["case"].endswith("_complete")))
    _require(bool(data["retry"]["stderr"]) != adopt)
    _require(bool(data["columns"]["stderr"]) and bool(data["address"]["stderr"]))
    count = sum(len(row["peers"]) for row in data["retry"]["results"])
    _require(count == (4 if adopt else 0))
    stats = {
        "requests": len(history),
        "outer_success": sum(c["result"]["status"] == "success" for c in history),
        "query_errors": sum(bool(r["stderr"]) for r in data.values()),
        "query_reads": len(reads),
        "log_reads": api.counts.backend_calls,
        "addresses": count,
        "table_rows": table["count"],
        "table_target": int(targets),
    }
    return stats, (first, replies, pending, calls["peer"], last[-1])


def _study(source, folder, template, run, items):
    groups = {}
    for item in items:
        groups.setdefault(item["case"], []).append(item)
    _require(len(groups) == 4)
    before, after = Counter(), Counter()
    for group in groups.values():
        plain, original = _arm(source, folder, template, run, group, adopt=False)
        revised, candidate = _arm(source, folder, template, run, group, adopt=True)
        # Each isolated dispatcher owns its status enum type. Compare serialized
        # client records and the actual message text, including field order.
        _require(json.dumps(original, allow_nan=False) == json.dumps(candidate, allow_nan=False))
        before.update(plain)
        after.update(revised)
    _require(
        before
        == {
            "requests": 24,
            "outer_success": 20,
            "query_errors": 12,
            "query_reads": 20,
            "log_reads": 0,
            "addresses": 0,
            "table_rows": 8,
            "table_target": 0,
        }
    )
    _require(
        after
        == {
            "requests": 24,
            "outer_success": 24,
            "query_errors": 8,
            "query_reads": 20,
            "log_reads": 4,
            "addresses": 16,
            "table_rows": 8,
            "table_target": 2,
        }
    )
    return {"pairs": len(groups), "original": dict(before), "adopted": dict(after)}


def reproduce(source, jq, printer):
    items = tables._load(printer)
    template = tables.table._template(source)
    with endpoint_controls._verified_jq(jq) as run, tables.table._sandbox(jq) as folder:
        result = _study(source, folder, template, run, items)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": log_precision.SHA,
        "jq_version": endpoint_controls._VERSION,
        "printer_sha256": tables._DIGEST,
        **result,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "jq", "printer", "out"):
        cli.add_argument("--" + key, type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output path")
    try:
        result = reproduce(args.source, args.jq, args.printer)
        text = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text + "\n")
    except Exception:  # noqa: BLE001 - upstream exceptions can contain arguments
        cli.exit(2, "Cannot verify the fixed controls or write their report.\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
