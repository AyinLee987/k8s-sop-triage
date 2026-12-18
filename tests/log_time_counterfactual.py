"""Hold time and synthetic input fixed across a pinned log tool call and its one-field preview."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_end_time_replay as history

from scripts import log_arguments_repro as upstream
from scripts import log_clipping_repro as clipping
from scripts import log_window_repro as pinned
from triage import dispatch_draft, holmes_io, log_retry_bounds

_NOW = int(pinned.BASE.timestamp()) + 3600
_MARKERS = ("EVENT_OLD", "EVENT_EDGE", "EVENT_RECENT", "EVENT_NOW")
_VISIBLE = _MARKERS[1:]


def _require(ok):
    if not ok:
        raise ValueError("unexpected log replay")


def _session(source, delay=0):
    # Reuse only digest-verified definitions, with no live kube, model or logging adapter.
    clock = SimpleNamespace(time=lambda: _NOW + delay)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.time(), tz)

    dispatch = upstream.load(source, clock=clock)
    api = pinned._load(source)
    session = dispatch.invoke.__self__
    tool = session.tool_executor.get_tool_by_name(history._TOOL)
    runtime = dispatch.structured_type.get_stringified_data.__globals__
    runtime["truncate_logs"] = clipping.load(source).truncate
    api.process_timestamps_to_int.__globals__["time"] = clock
    api.fetch_pod_logs.__globals__.update(
        datetime=Clock,
        logging=SimpleNamespace(
            debug=upstream._ignore,
            error=upstream._ignore,
            warning=upstream._ignore,
            exception=upstream._ignore,
        ),
        StructuredToolResult=dispatch.structured_type,
        StructuredToolResultStatus=runtime["StructuredToolResultStatus"],
    )
    session.llm.get_max_token_count_for_single_tool = lambda: 50000
    span = SimpleNamespace(
        start_span=lambda **kw: nullcontext(SimpleNamespace(log=upstream._ignore))
    )

    def invoke(arguments, lines, previous=()):
        reads = []

        def read(_params, previous):
            reads.append(previous)
            result = api._parse_kubectl_logs(None, "" if previous else lines)
            result.return_code = 0
            return result

        backend = SimpleNamespace(_fetch_kubectl_logs=read)
        tool._toolset.fetch_pod_logs = lambda params: api.fetch_pod_logs(
            backend, params
        )
        fn = SimpleNamespace(name=history._TOOL, arguments=arguments)
        request = SimpleNamespace(id=f"trial-{len(previous)}", function=fn)
        call = dispatch.invoke(request, list(previous), trace_span=span)
        return request, call, reads

    return invoke


def _dispatcher(source, delay=0, *, markers=_MARKERS):
    session = _session(source, delay)

    def invoke(arguments, lines, previous=(), *, expected=None):
        _, call, reads = session(arguments, lines, previous)
        _require(sorted(reads) == [False, True])
        saved, visible = call.to_client_dict(), call.to_llm_message()["content"]
        _require(
            holmes_io._same_json(
                saved["result"]["params"], holmes_io.parse_object(arguments)
            )
        )
        if expected is None:
            _require(
                call.result.status.value == "error"
                and call.result.error == history._TIME_ERROR
            )
            _require(history._TIME_ERROR in visible)
        else:
            _require(call.result.status.value == ("success" if expected else "no_data"))
            _require(not call.result.error and call.result.data)
            for text in (call.result.data, visible):
                _require(
                    all(
                        text.count(token) == int(token in expected)
                        for token in markers
                    )
                )
        return call.result.status.value, saved

    return invoke


def _lines(params, *, outside):
    # The payload is intentionally constructed to pass the include filter. Never execute
    # a regex from the archive unless every branch passed the literal-only scope check.
    for key in ("filter", "exclude_filter"):
        _require(not params[key] or log_retry_bounds._literals(params[key]))
    word = (params["filter"] or "synthetic").split("|")[0]
    lookback = -int(params["start_time"])
    _require(2 <= lookback <= 3600 and params["limit"] >= len(_VISIBLE))
    offsets = (-lookback - 1, -lookback, -1, 0)
    return "\n".join(
        f"[synthetic/server] {pinned._at((3600 + offset) * 1000)} {word} {marker}"
        for offset, marker in zip(offsets, _MARKERS, strict=True)
        if not outside or offset < -lookback
    )


def _exercise(invoke, delayed, original, changed):
    request, fixed = map(holmes_io.parse_object, (original, changed))
    _require(
        request["end_time"] == "null"
        and holmes_io._same_json(fixed, {**request, "end_time": None})
    )
    results = {}
    for name, expected in (("inside", _VISIBLE), ("outside", ())):
        lines = _lines(fixed, outside=name == "outside")
        failure, saved = invoke(original, lines)
        early, first = invoke(changed, lines, expected=expected)
        retry, later = invoke(changed, lines, (saved,), expected=expected)
        _require(
            failure == "error"
            and early == retry == ("success" if expected else "no_data")
        )
        _require(first["result"]["data"] == later["result"]["data"])
        results[name] = {"original": failure, "preview": early, "retry": retry}
        if expected:
            # Separate sensitivity control. Simulate a one-second retry delay on identical logs.
            # Only the explicit end is fixed at the original synthetic decision second.
            anchored = json.dumps({**request, "end_time": pinned._at(3600 * 1000)})
            delayed(changed, lines, (saved,), expected=expected[1:])
            delayed(anchored, lines, (saved,), expected=expected)
            results["rows"] = {
                "immediate": len(expected),
                "open_after_1s": len(expected[1:]),
                "fixed_after_1s": len(expected),
            }
    return results


def _trace(record, invoke, delayed):
    targets = {
        row["issued"]: row
        for kind, row in history._rows(record)
        if kind == "string_null"
    }
    messages = holmes_io.evidence_history(record)
    issued = 0
    for index, message in enumerate(messages):
        for position, request in enumerate(message.get("tool_calls") or (), 1):
            issued += 1
            if issued not in targets:
                continue
            source = targets.pop(issued)
            _require(source["time_notice"] and source["null_time_error"])
            draft = dispatch_draft.preview_open_log_end(
                messages[: index + 1], position=position
            )
            row = {
                "issued": issued,
                "turn": source["turn"],
                "position": position,
                "state": draft.state,
            }
            if draft.state == "ready":
                _require(draft.positions == (position,))
                original = request["function"]["arguments"]
                changed = draft.message["tool_calls"][position - 1]["function"][
                    "arguments"
                ]
                row.update(_exercise(invoke, delayed, original, changed))
            else:
                _require(draft.state == "held" and draft.message is None)
            yield row
    _require(not targets)


def _unknown_start(invoke):
    """Do not let a parse repair silently remove the only remaining time constraint."""
    template = {
        "namespace": "boutique",
        "pod_name": "frontend-synthetic",
        "start_time": "-60",
        "end_time": None,
        "filter": None,
        "exclude_filter": None,
        "limit": 10,
    }
    lines = _lines(template, outside=False)
    cases = (
        ("bad_start", "null", None, None),
        ("bad_both", "null", "null", None),
        ("clear_both", None, None, _MARKERS),
        ("explicit_lookback", "-60", None, _VISIBLE),
    )
    controls = {}
    for name, start, end, expected in cases:
        args = {**template, "start_time": start, "end_time": end}
        state, _ = invoke(json.dumps(args), lines, expected=expected)
        controls[name] = {"status": state, "rows": len(expected) if expected else None}
    return controls


def run(source):
    invoke = _dispatcher(source)
    delayed = _dispatcher(source, delay=1)
    files = history._paths()
    rows = [
        {"trace": i, **row}
        for i, path in enumerate([*files, history._ALERT], 1)
        for row in _trace(holmes_io.read_response(path), invoke, delayed)
    ]
    counts = Counter(row["state"] for row in rows)
    _require(counts == {"ready": 6, "held": 3})
    return {
        "sha": pinned.SHA,
        "synthetic_logs": True,
        "counts": dict(counts),
        "unknown_start": _unknown_start(invoke),
        "requests": rows,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", required=True, type=Path)
    args = cli.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except (
        ImportError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        IndexError,
        OverflowError,
        RecursionError,
    ):
        sys.exit("Could not validate the pinned log controls.")
