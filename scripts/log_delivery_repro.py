"""Exercise private observations from dispatch to the serialized tool message, without a live backend."""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Barrier, local
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_arguments_repro as upstream
from scripts import log_clipping_repro as clipping
from scripts import log_filter_choice as choices
from scripts import log_observer_repro as trial
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import holmes_io, log_delivery, log_preview


class _Request(SimpleNamespace):
    """A weak-referenceable imitation of the dispatcher's request object."""


def _require(ok):
    if not ok:
        raise ValueError("unexpected tool message comparison")


def _environment(
    source,
    enabled,
    *,
    omitted_levels=False,
    synthetic_input=stages._input,
    payment_entries=False,
    excluded_events=False,
    cart_completions=False,
    current_evidence=False,
    previous_failure=None,
    previous_input=None,
    clock=stages._Clock,
    window_bounds=False,
    precise=False,
):
    # Use only extracted, verified in-memory definitions. The test-only clock
    # makes elapsed times identical across interleaved and sequential runs.
    dispatch = upstream.load(source, clock=SimpleNamespace(time=lambda: 1.0))
    session = dispatch.invoke.__self__
    tool = session.tool_executor.get_tool_by_name("fetch_pod_logs")
    runtime = dispatch.structured_type.get_stringified_data.__globals__
    runtime["truncate_logs"] = clipping.load(source).truncate
    api = pinned._load(source)
    env = api.fetch_pod_logs.__globals__
    if precise:
        from triage import log_precision

        log_precision.install(env)
    env["datetime"] = clock
    env["StructuredToolResult"] = dispatch.structured_type
    env["StructuredToolResultStatus"] = runtime["StructuredToolResultStatus"]
    backend = (
        log_delivery.observe(
            api.fetch_pod_logs,
            omitted_levels=omitted_levels,
            payment_entries=payment_entries,
            excluded_events=excluded_events,
            cart_completions=cart_completions,
            current_evidence=current_evidence,
            window_bounds=window_bounds,
        )
        if enabled
        else api.fetch_pod_logs
    )
    scenario = local()
    session.llm.get_max_token_count_for_single_tool = lambda: scenario.budget

    def fetch(params):
        case, previous_only, calls, gate = scenario.data

        def read(request, previous):
            calls.append(previous)
            if gate is not None and not previous:
                gate.wait()
            if previous_only and not previous:
                return api.LogResult(
                    logs=[], error="unavailable", return_code=1, has_multiple_containers=False
                )
            if previous and not previous_only and previous_failure is not None:
                failure = previous_failure(case) if callable(previous_failure) else previous_failure
                if failure is not None:
                    return api.LogResult(
                        logs=[], error=failure, return_code=1, has_multiple_containers=False
                    )
            text = synthetic_input(case) if previous == previous_only else ""
            if previous and not previous_only and previous_input is not None:
                text = previous_input(case)
            result = api._parse_kubectl_logs(None, text)
            result.return_code = 0
            return result

        return backend(SimpleNamespace(_fetch_kubectl_logs=read), params)

    tool._toolset.fetch_pod_logs = fetch
    return dispatch, scenario, api


def _harness(source, enabled, *, params_for=trial._params, **options):
    dispatch, scenario, api = _environment(source, enabled, **options)
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore)))

    def run(case, *, start=0, end=1000, previous_only=False, budget=50000, gate=None, before=None, via=None):
        calls = []
        scenario.data = (case, previous_only, calls, gate)
        scenario.budget = budget
        params = params_for(api, case, start, end)
        # All runs deliberately reuse an ID. It cannot be the receipt key.
        request = _Request(
            id="same-id",
            function=SimpleNamespace(name="fetch_pod_logs", arguments=json.dumps(params.model_dump())),
        )
        if before is not None:
            before(request)
        if enabled:
            send = log_delivery.dispatch if via is None else via
            call, receipt = send(dispatch.invoke, request, [], trace_span=span)
        else:
            call, receipt = dispatch.invoke(request, [], trace_span=span), None
        _require(sorted(calls) == [False, True] and not call.result.error)
        message = call.to_llm_message()
        note = receipt.visible(request, call, message) if receipt else None
        if receipt:
            _require(
                note and note == receipt.visible(request, call, call.to_llm_message(supports_vision=False))
            )
            _require(receipt.visible(request, call, call.to_llm_message(extra_metadata={"other": 1})) is None)
        return SimpleNamespace(
            call=call,
            request=request,
            receipt=receipt,
            note=note,
            message=message,
            client=call.to_client_dict(),
            reads=len(calls),
        )

    return run


def _same(left, right):
    # The isolated imports have distinct Enum classes. Check exact serialized
    # bytes, including the status value and the deterministic elapsed time.
    _require(json.dumps(left.client, allow_nan=False) == json.dumps(right.client, allow_nan=False))
    _require(holmes_io._same_json(left.message, right.message))
    _require(json.dumps(left.message, allow_nan=False) == json.dumps(right.message, allow_nan=False))
    _require(left.reads == right.reads == 2)


def _kubectl_prefix(text, pod):
    """Match kubectl --prefix on every synthetic row before parsing."""
    lines = text.splitlines()
    _require(lines and all(row.startswith(f"[{pod}/server] ") for row in lines))
    return "\n".join("[pod/" + row[1:] for row in lines)


def _match_prefixes(short, full):
    """Report one set of reads after comparing both independent executions."""

    def compare(case, **options):
        fixture = short(case, **options)
        actual = full(case, **options)
        _same(fixture, actual)
        _require(holmes_io._same_json(fixture.note, actual.note))
        return actual

    return compare


def reproduce(source):
    original = _harness(source, False)
    observed = _harness(source, True)
    cases = list(choices.examples())
    cases.append(("source", cases[0][1]))
    plain = [original(case, previous_only=expected == "source") for expected, case in cases]
    gate = Barrier(len(cases), timeout=20)

    def worker(pair):
        expected, case = pair
        return observed(case, previous_only=expected == "source", gate=gate)

    with ThreadPoolExecutor(max_workers=len(cases)) as pool:
        concurrent = list(pool.map(worker, cases))
    swaps = 0
    for i, ((expected, _), before, after) in enumerate(zip(cases, plain, concurrent, strict=True)):
        _same(before, after)
        _require(after.message == concurrent[0].message and after.note["check"] == expected)
        for j, other in enumerate(concurrent):
            if i != j:
                _require(not after.receipt.visible(other.request, other.call, other.message))
                _require(not after.receipt.visible(other.request, after.call, after.message))
                _require(not after.receipt.visible(after.request, other.call, after.message))
                swaps += 3
    controls = []
    for first in ("error", "ok"):
        case = stages.Case(((0, first + " x" + "x" * 300), (581, "error")), limit=1)
        base = original(case, start=500, end=830)
        for cut in (0, 1):
            budget = len(base.call.result.data) - cut
            before = original(case, start=500, end=830, budget=budget)
            after = observed(case, start=500, end=830, budget=budget)
            _same(before, after)
            _require(log_preview.clipped(after.call.result.data) == bool(cut))
            if cut:
                _require(after.receipt is None and after.note is None)
            else:
                _require(after.note["check"] == "precision")
            controls.append(
                {
                    "status": after.call.result.status.value,
                    "clipped": bool(cut),
                    "receipt": bool(after.receipt),
                }
            )
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "size_unit": "character",
        "concurrent": [entry.note["check"] for entry in concurrent],
        "controls": controls,
        "summary": {
            "pairs": len(cases) + len(controls),
            "swaps_rejected": swaps,
            "identical_messages": len(concurrent),
            "clipped_withheld": sum(r["clipped"] for r in controls),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        report = reproduce(args.source)
    except Exception:  # noqa: BLE001 - do not print upstream paths or payloads
        parser.error("could not verify isolated log delivery")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
