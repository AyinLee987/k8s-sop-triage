"""Two scripted assistant decisions through pinned Holmes dispatch and jq. No model or cluster."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from scripts import log_arguments_repro as upstream
from triage import (
    endpoint_dispatch,
    endpoint_experiment,
    endpoint_retry,
    holmes_io,
    query_review,
    tool_evidence,
    trajectory,
    turn_replay,
)
from triage import endpoint_feedback as feedback

# Never execute text received from the planner, an archive or an argument.
_PREFIX = '.items[] | select(.metadata.labels["cohort"] == "chosen") | '
_INITIAL = _PREFIX + "{owner:.metadata.name, hosts:[.endpoints[]?.addresses[]?.ip]}"
_REPEATED = _PREFIX + "{owner:.metadata.name, peers:[.endpoints[]?.addresses[]?.ip]}"
_CORRECT = _PREFIX + "{owner:.metadata.name, peers:[.endpoints[]?.addresses[]?]}"
_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_KIND = "endpointslices"


def _require(ok):
    if not ok:
        raise ValueError("unexpected dispatch control")


def _params(expr):
    return {**_SCOPE, "kind": _KIND, "jq_expr": expr}


def _fixture():
    document, _, _ = controls._fixtures()
    first, second = document["items"]
    extra = deepcopy(first)
    for item, name in ((first, "first"), (second, "second"), (extra, "excluded")):
        cohort = "other" if item is extra else "chosen"
        item["metadata"] = {"name": name, "labels": {"cohort": cohort}}
    document["items"].insert(1, extra)
    return (json.dumps(document) + "\n").encode("ascii")


def _backend(run, given):
    """Use real jq output in a synthetic Kubernetes tool envelope."""
    program = next(
        (code for code in (_INITIAL, _REPEATED, _CORRECT) if holmes_io._same_json(given, _params(code))), None
    )
    _require(program is not None)
    process = run(program, _fixture())
    diagnostic = controls._diagnostic(process)
    if program == _CORRECT:
        _require(not diagnostic and not process.stderr)
        rows = [holmes_io.parse_object(line) for line in process.stdout.splitlines()]
        # Independent oracle checks aliases, filtering, slice identity and order.
        _require(
            rows
            == [
                {"owner": "first", "peers": ["192.0.2.1", "192.0.2.2"]},
                {"owner": "second", "peers": ["2001:db8::1", "2001:db8::2"]},
            ]
        )
        error = None
    else:
        _require(diagnostic == "jq_index")
        rows = []
        error = "jq expression failed: " + process.stderr.decode("utf8").strip()
    return {
        "scope": {**_SCOPE, "api_version": "discovery.k8s.io/v1", "resource": _KIND},
        "matches_found": len(rows),
        "total_items_processed": 3,
        "results": rows,
        "stderr": error,
        "notes": [],
    }


def _request(number, expr):
    fn = {"name": feedback.TOOL, "arguments": json.dumps(_params(expr))}
    return {"id": f"synthetic-{number}", "type": "function", "function": fn}


def _assistant(*requests):
    return {"role": "assistant", "tool_calls": list(requests)}


def _indices(messages):
    ids = [req["id"] for m in messages if m["role"] == "assistant" for req in m["tool_calls"]]
    return {cid: n for n, cid in enumerate(ids, 1)}


def _plan(messages):
    before = deepcopy(messages)
    choices = endpoint_dispatch.plan(messages, _indices(messages), replay_mode=feedback.MODE)
    _require(messages == before)
    return choices


def _send(api, run, request, history, *, blocked=False, replay_mode=feedback.MODE):
    """The backend double is the only component allowed to invoke jq."""
    return _dispatch(api, lambda given: _backend(run, given), request, history, blocked=blocked, replay_mode=replay_mode)


def _dispatch(api, backend, request, history, *, blocked=False, replay_mode=None):
    """Require exact invocation, serialization and tool reply checks for a synthetic backend."""
    expected = holmes_io.parse_object(request["function"]["arguments"])
    invoked = []

    def invoke(given, context):
        invoked.append(context.tool_call_id)
        _require(not blocked and context.tool_call_id == request["id"] and context.tool_name == feedback.TOOL)
        _require(holmes_io._same_json(given, expected))
        data = backend(given)
        # Holmes can report success even with a top-level jq diagnostic.
        return api.structured_type(status="success", params=given, data=data, return_code=0)

    fake = SimpleNamespace(invoke=invoke, get_parameterized_one_liner=lambda _: "")
    dispatcher = api.invoke.__self__
    dispatcher.tool_executor.get_tool_by_name = lambda *a, **k: fake
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
    worker = SimpleNamespace(id=request["id"], function=SimpleNamespace(**request["function"]))
    # Resolve the method after installing the adapter. api.invoke still points at the old binding.
    call = dispatcher._invoke_llm_tool_call(worker, history, trace_span=span)
    message, client = call.to_llm_message(), call.to_client_dict()
    _require(invoked == ([] if blocked else [request["id"]]))
    _require(message == call.to_llm_message() and feedback.KEY not in json.dumps(client))
    _require(request["id"] == client["tool_call_id"] == message["tool_call_id"])
    _require(client["tool_name"] == message["name"] == feedback.TOOL)
    _require(holmes_io._same_json(client["result"]["params"], expected))
    if blocked:
        _require(
            call.result.status.value == "error"
            and call.result.error.startswith("Refusing to run this tool call")
        )
        _require(feedback.KEY not in message["content"])
    else:
        _require(call.result.status.value == "success")
        state, body = turn_replay.visible_body(expected, message, feedback.TOOL, replay_mode=replay_mode)
        _require(state == "verified" and body == client["result"]["data"])
    return message, client


def _arm(api, run, *, adopt):
    invoked = []

    def measured(code, data):
        invoked.append(code)
        return run(code, data)

    initial = _request(1, _INITIAL)
    messages = [_assistant(initial)]
    first, client = _send(api, measured, initial, [])
    _require(feedback.ADDRESS in first["content"])
    messages.append(first)
    proposed = _request(2, _REPEATED)
    (choice,) = _plan([*messages, _assistant(proposed)])
    _require(choice.call == 2 and choice.status == "offer" and choice.expression == _CORRECT)
    # Both branches simulated the same offer. Only the adopted branch changes
    # the effective assistant message, before both serialization and dispatch.
    effective = _request(choice.call, choice.expression) if adopt else proposed
    _require(effective["id"] == proposed["id"])
    messages.append(_assistant(effective))
    reply, second = _send(api, measured, effective, [client])
    messages.append(reply)
    seen = endpoint_retry.scan(messages, _indices(messages), replay_mode=feedback.MODE)["observations"]
    _require([o["category"] for o in seen] == ["jq_index", "nonempty" if adopt else "jq_index"])
    _require(seen[1].get("addresses", 0) == (4 if adopt else 0))
    answer = '{"root_causes":[]}'
    messages.append({"role": "assistant", "content": answer})
    record = {
        "messages": messages,
        "result": answer,
        "tool_calls": [client, second],
        "endpoint_feedback_mode": feedback.MODE,
        "prompt_version": "v4",
    }
    error, hints = endpoint_experiment.check(record, feedback.MODE)
    _require(error is None and hints == (1 if adopt else 2))
    timeline = turn_replay.project(record, trajectory.review(record))
    _require(timeline["available"] and [e["response"] for e in timeline["events"]] == ["verified"] * 2)
    _require(invoked == [_INITIAL, _CORRECT if adopt else _REPEATED])
    return record, {
        "requests": sum(len(m.get("tool_calls", [])) for m in messages),
        "backend_calls": len(invoked),
        "outer_successes": sum(c["result"]["status"] == "success" for c in record["tool_calls"]),
        "hints": hints,
        "jq_errors": sum(o["category"] == "jq_index" for o in seen),
        "second_slices": timeline["events"][1]["query_facts"]["count"],
        "second_addresses": seen[1].get("addresses", 0),
    }


def _hold(messages, calls, reason):
    rows = _plan(messages)
    _require([r.call for r in rows] == calls)
    _require(all(r.status == "hold" and r.expression is None and r.reason == reason for r in rows))


def _controls(api, run, ignored, adopted):
    messages, archive = adopted["messages"], adopted["tool_calls"]
    _require(messages[:2] == ignored["messages"][:2])
    # Neither an exact repeat nor a correction colliding with a previous
    # request may bypass the original guard. Confirm both denials in Holmes.
    repeated = _request(2, _INITIAL)
    _hold([*messages[:2], _assistant(repeated)], [2], "original_collision")
    _send(api, run, repeated, archive[:1], blocked=True)
    # Reorder the two complete synthetic request/reply pairs so that the
    # latest observation still confirms the fault. Only an older copy of
    # the corrected query prevents a second offer.
    prior = [*messages[2:4], *messages[:2]]
    _hold([*prior, _assistant(_request(3, _REPEATED))], [3], "candidate_collision")
    _send(api, run, _request(3, _CORRECT), archive[::-1], blocked=True)
    batch = _assistant(_request(2, _REPEATED), _request(3, _REPEATED))
    _hold([*messages[:2], batch], [2, 3], "original_collision")
    shifted = _request(2, _REPEATED.replace('"chosen"', '"other"'))
    _hold([*messages[:2], _assistant(shifted)], [2], "different_filter")

    # An edit confined to the worker would produce the same pair of effective
    # results, but the stored assistant would still contain the proposed query.
    broken = deepcopy(adopted)
    broken["messages"][2] = ignored["messages"][2]
    trace = trajectory.review(broken)
    replay = turn_replay.project(broken, trace)
    _require(replay["available"] and replay["events"][1]["response"] == "conflict")
    _require(query_review.assess(broken, trace)[1]["category"] == "unknown")
    _require(endpoint_experiment.check(broken, feedback.MODE) == ("invalid_endpoint_feedback", None))

    # A serializer can omit optional null fields. The literal dictionary guard
    # then misses the repeat, while visible parameters still describe the same query.
    reduced = deepcopy(archive[:1])
    params = reduced[0]["result"]["params"]
    del params["field_selector"]
    _require(api.guard(feedback.TOOL, _params(_INITIAL), reduced) is None)
    reply = dict(messages[1])
    _, marker, text = reply["content"].partition(tool_evidence._END)
    _require(marker)
    reply["content"] = tool_evidence._ECHO + json.dumps(params) + marker + text
    prior = [messages[0], reply]
    visible = endpoint_retry.scan(prior, _indices(prior), replay_mode=feedback.MODE)
    _require(visible["observations"][0].get("issue") == "address_index")
    _hold([*prior, _assistant(repeated)], [2], "original_collision")
    return {
        "exact_repeat_blocked": True,
        "corrected_repeat_blocked": True,
        "peer_collision_held": True,
        "different_filter_held": True,
        "worker_only_rejected": True,
        "omitted_null_guard_miss": True,
        "omitted_null_held": True,
    }


def experiment(api, run):
    feedback.install(type(api.invoke.__self__), api.result_type)
    ignored, baseline = _arm(api, run, adopt=False)
    adopted, changed = _arm(api, run, adopt=True)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": upstream.SHA,
        "jq_version": controls._VERSION,
        "model_calls": 0,
        "hint_ignored": baseline,
        "offer_adopted": changed,
        "controls": _controls(api, run, ignored, adopted),
    }


def reproduce(source, jq):
    with controls._verified_jq(jq) as run:
        return experiment(upstream.load(source), run)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(args.source, args.jq)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as output:
            output.write(encoded)
    except Exception:  # noqa: BLE001 - no expression, path, address or upstream errors in output
        cli.exit(2, "Cannot verify dispatch sources, synthetic controls or output file.\n")
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
