"""Exercise the pinned Holmes serializer and dispatcher with optional synthetic metadata only."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_retry_review, trajectory_cost
from scripts import log_arguments_repro as upstream
from triage import (
    endpoint_experiment,
    endpoint_query,
    holmes_io,
    query_review,
    trajectory,
    turn_replay,
)
from triage import endpoint_feedback as feedback


def _require(test):
    if not test:
        raise ValueError("unexpected replay outcome")


def _request(cid, fn):
    return SimpleNamespace(id=cid, function=SimpleNamespace(name=fn["name"], arguments=fn.get("arguments")))


def checks(api):
    """The tool double returns constants. The dispatcher and repeated-call check come from pinned code."""
    feedback.check_loaded(api.result_type, api.structured_type)
    params, data = feedback.sample()
    history, invocations = [], []

    def invoke(given, context):
        _require(given == params and context.tool_name == feedback.TOOL)
        invocations.append(context.tool_call_id)
        return api.structured_type(status="success", params=given, data=data, return_code=0)

    fake = SimpleNamespace(invoke=invoke, get_parameterized_one_liner=lambda _: "")
    dispatcher = api.invoke.__self__
    dispatcher.tool_executor.get_tool_by_name = lambda *a, **k: fake
    feedback.install(type(dispatcher), api.result_type)
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
    for cid in ("original", "duplicate"):
        request = _request(cid, {"name": feedback.TOOL, "arguments": json.dumps(params)})
        call = dispatcher._invoke_llm_tool_call(request, history, trace_span=span)
        msg = call.to_llm_message()
        client = call.to_client_dict()
        _require(msg == call.to_llm_message() and feedback.KEY not in json.dumps(client))
        if cid == "original":
            _require(call.result.status.value == "success" and feedback.ADDRESS in msg["content"])
            history.append(client)
        else:
            _require(
                call.result.status.value == "error"
                and call.result.error.startswith("Refusing to run this tool call")
            )
            _require(feedback.KEY not in msg["content"])
    _require(invocations == ["original"])
    return {"requests": 2, "synthetic_invocations": 1, "repeat_blocked": True, "hints": 1}


def _render(original, request, result_type):
    count = 0

    def invoke(_, incoming):
        nonlocal count
        _require(incoming is request)
        count += 1
        return original

    clone = feedback.adapt(invoke, result_type)(None, request)
    message = clone.to_llm_message()
    _require(count == 1 and clone.to_client_dict() == original.to_client_dict())
    _require(message == clone.to_llm_message() and message == clone.to_llm_message(supports_vision=False))
    return message


def _next(queries, row):
    later = [q for q in queries if q["turn"] >= row["visible_from"]]
    if not later:
        return None
    choice = min(later, key=lambda q: (q["turn"], q["call"]))
    return {k: choice[k] for k in ("call", "turn")}


def audit(raw, result_type):
    """Render stored results. Never dispatch any stored tool request."""
    costs = trajectory_cost.audit(raw)
    trace = trajectory.review(raw)
    messages = holmes_io.history(raw)
    _require(messages and "endpoint_feedback_mode" not in raw)
    updated = list(messages)
    requests, positions = {}, {}
    for pos, message in enumerate(messages):
        if message["role"] == "assistant":
            for req in message.get("tool_calls") or []:
                requests[req["id"]] = req["function"]
        elif message["role"] == "tool":
            positions[message["tool_call_id"]] = pos
    observed = query_review.assess(raw, trace)
    eligible = [
        i
        for i, call in enumerate(raw["tool_calls"], 1)
        if call["tool_name"] in query_review.TOOLS and call["result"].get("status") == "success"
    ]
    _require([r["call"] for r in observed] == eligible and all(r["category"] != "unknown" for r in observed))
    queries = endpoint_query.assess(raw, trace)
    expected = {r["call"]: r for r in queries if r["review"] == "check" and r["issue"] != "untested_address"}
    rows = []
    for n, saved in enumerate(raw["tool_calls"], 1):
        call = result_type.model_validate(saved)
        cid = call.tool_call_id
        request = _request(cid, requests[cid])
        pos = positions[cid]
        before = call.to_llm_message()
        _require(all(messages[pos].get(k) == v for k, v in before.items()))
        client = call.to_client_dict()
        rendered = _render(call, request, result_type)
        _require(call.to_llm_message() == before and call.to_client_dict() == client)
        if n not in expected:
            _require(before == rendered)
            continue
        row = expected[n]
        hint = feedback.advice(query_review._object(request.function.arguments), client["result"]["data"])
        _require(hint and rendered == call.to_llm_message(extra_metadata={feedback.KEY: hint}))
        _require(rendered["content"].endswith(client["result"]["data"]))
        delta = len(rendered["content"].encode("utf8")) - len(before["content"].encode("utf8"))
        _require(delta > 0)
        updated[pos] = {**messages[pos], **rendered}
        rows.append(
            {
                "call": n,
                "issue": row["issue"],
                "visible_from": row["visible_from"],
                "added_bytes": delta,
                "later_turns": trace["turns"] - row["visible_from"] + 1,
                "next_query": _next(queries, row),
            }
        )
    projected = {**raw, "endpoint_feedback_mode": feedback.MODE}
    for key in ("messages", "conversation_history"):
        if raw.get(key):
            projected[key] = updated
    _require(len(rows) == len(expected))
    _require(trace == trajectory.review(projected))
    _require(queries == endpoint_query.assess(projected, trace))
    _require(endpoint_experiment.check(raw, None) == (None, None))
    _require(endpoint_experiment.check(projected, feedback.MODE) == (None, len(rows)))
    _require(observed == query_review.assess(projected, trace))
    # Counter fields are deliberately held fixed for this replay. Only byte deltas are new measurements.
    _require(trajectory_cost.audit(projected) == costs)
    # Recomputing the optional visible hint must leave the message facts and
    # dispatch-time comparisons intact, even when a mistake is repeated.
    baseline = turn_replay.project(raw, trace)
    _require(baseline["available"] and turn_replay.project(projected, trace) == baseline)
    _require(endpoint_retry_review.audit(raw) == endpoint_retry_review.audit(projected))
    return {"messages": len(positions), "hints": rows}


def reproduce(source):
    api = upstream.load(source)
    synthetic = checks(api)
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    rows = []
    messages = 0
    for path in paths:
        detail = audit(holmes_io.read_response(path), api.result_type)
        messages += detail["messages"]
        rows.extend({"run": path.stem, **item} for item in detail["hints"])
    return {
        "version": 1,
        "sha": upstream.SHA,
        "mode": feedback.MODE,
        "synthetic": synthetic,
        "note": "历史回包仅在内存中重新序列化，未执行历史请求。字节增量按未压缩历史估算。后续有查询不代表提示被采纳。",
        "summary": {
            "runs": len(paths),
            "messages": messages,
            "unchanged": messages - len(rows),
            "hints": len(rows),
            "affected_runs": len({r["run"] for r in rows}),
            "by_issue": dict(sorted(Counter(r["issue"] for r in rows).items())),
            "with_later_query": sum(r["next_query"] is not None for r in rows),
            "distinct_next_queries": len(
                {(r["run"], r["next_query"]["call"]) for r in rows if r["next_query"]}
            ),
            "added_bytes": sum(r["added_bytes"] for r in rows),
            "carried_bytes": sum(r["added_bytes"] * r["later_turns"] for r in rows),
        },
        "hints": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", type=Path)
    group.add_argument("--installed", action="store_true")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("use a new filename")
        result = reproduce(upstream.installed_root() if args.installed else args.source)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - upstream validation errors can include original tool messages
        parser.exit(2, "Cannot verify pinned sources, dependencies, original FL replies or output path.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
