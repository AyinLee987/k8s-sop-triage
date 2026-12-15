"""Verify a pinned, opt-in Holmes result serializer without model or Kubernetes access."""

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

from scripts import log_arguments_repro as upstream
from scripts.trajectory_cost import sources
from triage import log_arguments, log_feedback
from triage.holmes_io import history, read_response
from triage.trajectory import review


def _request(key, name, raw):
    return SimpleNamespace(id=key, function=SimpleNamespace(name=name, arguments=raw))


def checks(api):
    """Real dispatch and serialization of bad, repeated and repaired synthetic requests."""
    totals = Counter()
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    for defect, _, raw in upstream._cases():
        request = _request("synthetic", "fetch_pod_logs", raw)
        problem = log_arguments.diagnose(raw)
        expected = log_arguments.hint(problem) if problem else ""
        api.counts.backend_calls = 0
        call = api.invoke(tool_to_call=request, previous_tool_calls=[], trace_span=span)
        message = call.to_llm_message()
        client = call.to_client_dict()
        baseline = api.result_type.model_validate(client)
        old = baseline.to_llm_message()
        if (
            old["content"] + expected != message["content"]
            or baseline.to_client_dict() != client
            or api.counts.backend_calls
            or request.function.arguments != raw
        ):
            raise ValueError("unexpected initial feedback")
        totals[defect] += 1
        again = api.invoke(request, [client], trace_span=span)
        if (
            not again.result.error.startswith("Refusing to run this tool call")
            or type(again) is not api.result_type
            or api.counts.backend_calls
        ):
            raise ValueError("unexpected repeat behavior")
        totals["unchanged_rejections"] += 1
        if problem and problem.quoted:
            corrected = _request("corrected", "fetch_pod_logs", problem.quoted)
            ok = api.invoke(corrected, [client], trace_span=span)
            if (
                type(ok) is not api.result_type
                or api.counts.backend_calls != 1
                or ok.result.params != problem.params
            ):
                raise ValueError("unexpected success behavior")
            totals["unchanged_successes"] += 1
    return dict(totals)


def audit(record, result_type):
    """Verify the recorded response before comparing serializers. No historical tool re-execution."""
    messages = history(record)
    trace = review(record)
    if (
        messages is None
        or type(record.get("num_compactions")) is not int
        or record["num_compactions"] != 0
        or "log_feedback_mode" in record
        or trace["state"] == "record_only"
        or any(f["code"] in ("incomplete_trace", "run_error") for f in trace["findings"])
    ):
        raise ValueError("expected a complete uncompressed baseline")
    known = log_arguments.inspect(record, trace)
    confirmed = {r["call"]: r for r in known["rows"]} if known else {}
    queries = {
        q["id"]: q["function"] for m in messages if m["role"] == "assistant" for q in m.get("tool_calls") or []
    }
    positions = {m["tool_call_id"]: idx for idx, m in enumerate(messages) if m["role"] == "tool"}
    updated = list(messages)
    rows = []
    # A call-local wrapper. Forward only the request and its existing result.
    render = log_feedback.adapt(lambda call, _req: call, result_type)
    for index, raw in enumerate(record["tool_calls"], 1):
        original = result_type.model_validate(raw)
        key = original.tool_call_id
        pos = positions[key]
        expected = original.to_llm_message()
        if any(messages[pos].get(k) != v for k, v in expected.items()):
            raise ValueError("unverified historical response")
        before = original.to_client_dict()
        request = _request(key, queries[key]["name"], queries[key].get("arguments"))
        variant = render(original, request)
        shown = variant.to_llm_message()
        if (
            variant.to_client_dict() != before
            or original.to_client_dict() != before
            or original.to_llm_message() != expected
            or shown != variant.to_llm_message()
        ):
            raise ValueError("mutated or nondeterministic result")
        if index not in confirmed:
            if shown != expected:
                raise ValueError("spurious feedback")
            continue
        hint = log_arguments.hint(log_arguments.diagnose(request.function.arguments))
        if shown != {**expected, "content": expected["content"] + hint}:
            raise ValueError("unexpected hint")
        updated[pos] = shown
        event = trace["events"][index - 1]
        available = event["visible_from"]
        rows.append(
            {
                "call": index,
                "visible_from": available,
                "field": confirmed[index]["field"],
                "defect": confirmed[index]["defect"],
                "bytes": len(hint.encode("utf8")),
                "later_turns": trace["turns"] - available + 1,
            }
        )
    projected = {**record, "log_feedback_mode": log_feedback.MODE}
    for key in ("messages", "conversation_history"):
        if record.get(key):
            projected[key] = updated
    if review(projected) != trace:
        raise ValueError("changed blind screening")
    if known:
        expected_notes = {**known, "rows": [{**r, "feedback": log_feedback.MODE} for r in known["rows"]]}
        if log_arguments.inspect(projected, trace) != expected_notes:
            raise ValueError("altered comparison")
    return {"messages": len(positions), "hints": rows}


def reproduce(source, *, learn=None):
    api = upstream.load(source, feedback=True)
    result = {"sha": upstream.SHA, "mode": log_feedback.MODE, "synthetic": checks(api)}
    if learn is not None:
        paths = sources(learn)
        rows = []
        messages = 0
        for path in paths:
            detail = audit(read_response(path), api.result_type)
            messages += detail["messages"]
            rows.extend({"source": path.stem, **r} for r in detail["hints"])
        result["learning"] = {
            "runs": len(paths),
            "messages": messages,
            "unchanged": messages - len(rows),
            "added_bytes": sum(r["bytes"] for r in rows),
            "carried_bytes": sum(r["bytes"] * r["later_turns"] for r in rows),
            "hints": rows,
        }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source", type=Path)
    group.add_argument("--installed", action="store_true")
    parser.add_argument("--learn", type=Path, help="Optional uncompressed FL pilot cohort")
    args = parser.parse_args(argv)
    try:
        result = reproduce(upstream.installed_root() if args.installed else args.source, learn=args.learn)
    except Exception:  # noqa: BLE001 - never include payloads from validation or upstream errors
        parser.exit(
            2, "Feedback comparison failed. Check pinned files, dependencies and the original FL material.\n"
        )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
