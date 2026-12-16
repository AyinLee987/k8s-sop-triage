"""Exercise a single isolated Holmes hint adapter using fixed synthetic requests and immutable replies."""

from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from copy import deepcopy
from functools import partial
from itertools import count
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_feedback_repro as replay
from scripts import log_arguments_repro as upstream
from triage import coach_feedback as feedback
from triage import holmes_io, log_arguments


def _require(ok):
    if not ok:
        raise ValueError("unexpected tool dispatch")


_TICK = 1 / 1024  # exactly representable, nonzero synthetic seconds


def _dispatcher(source, *, with_log_line=False):
    # Tool.invoke writes elapsed_seconds into the client record. Independent
    # wall clocks can differ even when the fake backend returns identical data.
    # Supply only these pinned definitions with their own deterministic clock.
    ticks = count()
    clock = SimpleNamespace(time=lambda: next(ticks) * _TICK)
    return upstream.load(source, with_log_line=with_log_line, clock=clock)


def _worker(req):
    return SimpleNamespace(id=req["id"], function=SimpleNamespace(**req["function"]))


def _existing(request, call, *, mode=feedback.MODE):
    """Return the previously recorded result. No tool executor exists on this path."""
    invocations = []
    worker = _worker(request)
    client = deepcopy(call.to_client_dict())
    before = deepcopy(call.to_llm_message())

    def supplied(_, req):
        _require(req is worker)
        invocations.append(True)
        return call

    alternative = feedback.adapt(supplied, type(call), mode=mode)(None, worker)
    shown = alternative.to_llm_message()
    _require(shown == alternative.to_llm_message(supports_vision=False))
    _require(
        alternative.to_llm_message(extra_metadata={"reserved": True}) == call.to_llm_message({"reserved": True})
    )
    _require(holmes_io._same_json(client, alternative.to_client_dict()))
    _require(
        holmes_io._same_json(client, call.to_client_dict())
        and holmes_io._same_json(before, call.to_llm_message())
    )
    _require(invocations == [True])
    return shown


def _cases(*, mode=feedback.MODE):
    _require(mode in feedback.MODES)
    for defect, _, text in upstream._cases():
        actions = [text, text]
        if defect == "unquoted":
            actions.append(log_arguments.diagnose(text).quoted)
        yield "fetch_pod_logs", actions, None, defect != "empty_object"
    for name, text, result in feedback._samples(mode=mode):
        if name != "fetch_pod_logs":
            yield name, [text, text], result, True


def _run(api, name, actions, response):
    session = api.invoke.__self__
    original = session.tool_executor.get_tool_by_name
    count = api.counts.backend_calls
    invoked = []
    if response:

        def invoke(given, context):
            _require(given == response["params"] and context.tool_name == name)
            invoked.append(context.tool_call_id)
            return api.structured_type(**deepcopy(response))

        fake = SimpleNamespace(invoke=invoke, get_parameterized_one_liner=lambda _: "")
        session.tool_executor.get_tool_by_name = lambda *args, **kwargs: fake
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))
    history, result = [], []
    try:
        for i, args in enumerate(actions):
            req = {"id": f"fixed-{i}", "function": {"name": name, "arguments": args}}
            call = session._invoke_llm_tool_call(_worker(req), history, trace_span=span)
            msg, client = deepcopy(call.to_llm_message()), deepcopy(call.to_client_dict())
            _require(holmes_io._same_json(msg, call.to_llm_message(supports_vision=False)))
            _require(
                holmes_io._same_json(client, call.to_client_dict()) and feedback.KEY not in json.dumps(client)
            )
            if i == 2:
                _require(client["result"]["elapsed_seconds"] == _TICK)
            if i == 1:
                _require(
                    call.result.status.value == "error"
                    and call.result.error.startswith("Refusing to run this tool call")
                )
            elif i == 0 and not response:
                _require(call.result.status.value == "error" and call.result.error == log_arguments._MISSING)
            else:
                _require(call.result.status.value == "success" and not call.result.error)
            result.append((req, msg, client))
            history.append(client)
        _require(invoked == (["fixed-0"] if response else []))
        _require(api.counts.backend_calls - count == int(len(actions) == 3))
        return result
    finally:
        session.tool_executor.get_tool_by_name = original


def _synthetic(source, *, mode=feedback.MODE):
    plain, trial = _dispatcher(source), _dispatcher(source)
    feedback.check_loaded(trial.result_type, trial.structured_type, mode=mode)
    dispatcher = type(trial.invoke.__self__)
    feedback.install(dispatcher, trial.result_type, mode=mode)
    try:
        feedback.install(dispatcher, trial.result_type, mode=mode)
    except ValueError:
        pass
    else:
        raise ValueError("duplicate adapter")
    sent = groups = repeats = notes = log_reads = query_reads = 0
    for name, actions, response, needs_hint in _cases(mode=mode):
        baseline = _run(plain, name, actions, response)
        alternative = _run(trial, name, actions, response)
        for i, ((request, before, client), (other, shown, actual)) in enumerate(
            zip(baseline, alternative, strict=True)
        ):
            # Each isolated dispatcher defines its own status enum class.
            # Compare the exact JSON sent to the client, including key order.
            _require(
                request == other and json.dumps(client, allow_nan=False) == json.dumps(actual, allow_nan=False)
            )
            clean, tagged = feedback.visible(request, shown, mode=mode)
            _require(holmes_io._same_json(clean, before) and tagged == (needs_hint and i == 0))
            if tagged:
                _require(feedback.supports_hint(request, clean, actual, mode=mode))
                notes += 1
            sent += 1
            repeats += int(i == 1)
        groups += 1
        log_reads += int(len(actions) == 3)
        query_reads += int(bool(response))
    expected = (11, 26, 11, 10, 4, 4) if mode == feedback.ARGUMENT_MODE else (9, 22, 9, 8, 4, 2)
    _require((groups, sent, repeats, notes, log_reads, query_reads) == expected)
    return {
        "cases": groups,
        "requests_per_arm": sent,
        "blocked_per_arm": repeats,
        "log_reads_per_arm": log_reads,
        "query_reads_per_arm": query_reads,
        "hints": notes,
    }


def reproduce(source, *, mode=feedback.MODE):
    synthetic = _synthetic(source, mode=mode)
    comparison = replay.reproduce(source, render=partial(_existing, mode=mode), mode=mode)
    return {
        "version": 1,
        "sha": upstream.SHA,
        "mode": mode,
        "model_calls": 0,
        "synthetic": synthetic,
        "archived_serialization": comparison["summary"],
    }


def _archive(steps):
    """Use only the synthetic steps produced here. Simulate the CLI's JSON round trip."""
    history, tools = [{"role": "user", "content": "synthetic"}], []
    for request, shown, client in steps:
        history.extend([{"role": "assistant", "tool_calls": [request]}, shown])
        tools.append(client)
    history.append({"role": "assistant", "content": "synthetic"})
    raw = {
        "prompt_version": "v4",
        "result": "synthetic",
        "messages": history,
        "tool_calls": tools,
        "num_llm_calls": len(tools) + 1,
        "num_compactions": 0,
    }
    data = holmes_io.parse_object(json.dumps(raw, allow_nan=False))
    _require(not holmes_io.problem(data))
    return data


def receipts(source, *, mode=feedback.MODE):
    """Test the full receipt separately from the reachability-only backend in the dispatcher comparison."""
    from triage import coach_experiment, grading_feedback

    active = _dispatcher(source, with_log_line=True)
    plain = _dispatcher(source, with_log_line=True)
    empty = _dispatcher(source)
    for api in (active, empty):
        feedback.check_loaded(api.result_type, api.structured_type, mode=mode)
        feedback.install(type(api.invoke.__self__), api.result_type, mode=mode)
    runs = calls = hints = rejected = 0
    assignment = {coach_experiment.MODE: mode}
    for name, actions, response, expected in _cases(mode=mode):
        baseline = _archive(_run(plain, name, actions, response))
        alternative = _archive(_run(active, name, actions, response)) | assignment
        _require(not grading_feedback.verified_assignment(baseline))
        _require(
            grading_feedback.verified_assignment(alternative)
            == {**assignment, coach_experiment.COUNT: int(expected)}
        )
        _require(holmes_io._same_json(baseline["tool_calls"], alternative["tool_calls"]))
        _require(holmes_io._same_json(baseline["messages"], holmes_io.evidence_history(alternative)))
        if len(actions) == 3:
            missing = _archive(_run(empty, name, actions, response)) | assignment
            _require(coach_experiment.check(missing, mode) == ("invalid_coach_feedback", None))
            rejected += 1
        runs += 1
        calls += len(actions)
        hints += int(expected)
    totals = (11, 26, 10, 4) if mode == feedback.ARGUMENT_MODE else (9, 22, 8, 4)
    _require((runs, calls, hints, rejected) == totals)
    return {
        "version": 1,
        "sha": upstream.SHA,
        "mode": mode,
        "model_calls": 0,
        "synthetic": {
            "runs_per_arm": runs,
            "requests_per_arm": calls,
            "verified_hints": hints,
            "without_hint": runs - hints,
            "missing_log_rejected": rejected,
        },
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    cli.add_argument(
        "--receipts-only", action="store_true", help="verify synthetic receipts without any FL files"
    )
    cli.add_argument("--query-arguments", action="store_true", help="install the v2 query hint adapter")
    cli.add_argument("--out", required=True, type=Path)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        run = receipts if args.receipts_only else reproduce
        result = run(args.source, mode=feedback.ARGUMENT_MODE) if args.query_arguments else run(args.source)
        data = json.dumps(result, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(data)
    except Exception:  # noqa: BLE001 - isolate archive details
        cli.exit(2, "Cannot verify the dispatcher, reply projection or output.\n")
    print(json.dumps(result["synthetic"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
