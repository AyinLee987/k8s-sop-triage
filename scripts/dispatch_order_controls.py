"""Exercise a pinned slice of the Holmes thread pool with fixed, synthetic tool inputs."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import textwrap
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from threading import Barrier, Event, Lock
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_dispatch
from scripts import query_argument_controls as fixtures
from triage import dispatch_draft, log_feedback, log_precision, query_review

_SOURCE = "core/tool_calling_llm.py"
_IDS = ("left", "right")
_SCHEDULES = ("together", "left_first", "right_first")
# Number of expected entries into the synthetic query implementation.
_EXPECTED = {
    "same_compact": (2, 1, 1),
    "same_nullable": (2, 2, 2),
    "same_mixed": (2, 1, 2),
    "different": (2, 2, 2),
    "different_broken": (2, 1, 1),
    "different_repaired": (2, 2, 2),
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected order control")


def _compile(source, status_type):
    # Extract only the ordinary assistant append and worker loop. Never import
    # the upstream package. No input can supply code except these verified bytes.
    checked = log_feedback.verified(source)[_SOURCE]
    lines = checked.decode("utf8").splitlines(keepends=True)
    block = textwrap.dedent("".join(lines[1484:1674]))
    _require(block.startswith("messages.append(") and block.count("executor.submit(") == 1)
    signature = (
        "def drive(self, response_message, messages, tool_calls, all_tool_calls, trace_span):\n"
        "    tools = full_response = limit_result = metadata = stats = None\n"
        "    cancel_event = request_context = None\n"
        "    tool_number_offset = 0\n"
        "    enable_tool_approval = False\n"
    )
    env = {
        "concurrent": concurrent,
        "StructuredToolResultStatus": status_type,
        "StreamMessage": SimpleNamespace,
        "StreamEvents": SimpleNamespace(START_TOOL="start", TOOL_RESULT="result"),
        "extract_bash_session_prefixes_by_agent": lambda _: {},
    }
    exec(compile(signature + textwrap.indent(block, "    "), _SOURCE, "exec", dont_inherit=True), env)  # noqa: S102
    return env["drive"]


def _fixture(kind, case):
    _require(kind in fixtures._TOOL and case in _EXPECTED)
    name = fixtures._TOOL[kind]
    full = fixtures._params(kind)
    compact = fixtures._compact(full)
    other = fixtures._params(kind, changed=True)
    pair = {
        "same_compact": (compact, compact),
        "same_nullable": (full, full),
        "same_mixed": (full, compact),
        "different": (compact, fixtures._compact(other)),
        "different_broken": (full, other),
        "different_repaired": (full, other),
    }[case]
    calls = [
        {"id": label, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        for label, args in zip(_IDS, pair, strict=True)
    ]
    fixed = {"role": "assistant", "tool_calls": calls}
    if case in ("different_broken", "different_repaired"):
        broken = deepcopy(fixed)
        for i, call in enumerate(broken["tool_calls"]):
            call["function"]["arguments"] = fixtures._broken(kind, different=bool(i))
        draft = dispatch_draft.prepare([broken], static_checks=True)
        _require(draft.state == "ready" and draft.positions == (1, 2) and draft.message == fixed)
        return draft.message if case == "different_repaired" else broken
    return fixed


def _response(message):
    # Both the pending history entry and the two workers originate from this object.
    return SimpleNamespace(
        content=None,
        tool_calls=[coach_dispatch._worker(q) for q in message["tool_calls"]],
        model_dump=lambda **_: deepcopy(message),
    )


class _Order:
    """Do not release a delayed worker until the first client result has been recorded."""

    def __init__(self, schedule):
        _require(schedule in _SCHEDULES)
        self.delayed = {"left_first": "right", "right_first": "left"}.get(schedule)
        self.recorded = Event()
        self.gate = Barrier(2)
        self.lock = Lock()
        self.seen = {}
        self.entered = {}

    def worker(self, label, history):
        if label == self.delayed:
            _require(self.recorded.wait(timeout=10))
        with self.lock:
            _require(label in _IDS and label not in self.seen)
            self.seen[label] = tuple(row["tool_call_id"] for row in history)

    def backend(self, label, params):
        with self.lock:
            _require(label in self.seen and label not in self.entered)
            self.entered[label] = deepcopy(params)
        if not self.delayed:
            # Both checks see an empty history. Neither tool may finish until both have entered.
            self.gate.wait(timeout=10)


def _drive(api, drive, kind, message, order):
    history, archive, messages = [], [], []
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
    session = api.invoke.__self__
    name = fixtures._TOOL[kind]
    tool = api.tool_type(
        name=name,
        parameters={
            k: {"type": "string", "required": k in ("kind", query_review._FIELD[kind])}
            for k in fixtures._params(kind)
        },
        get_parameterized_one_liner=lambda _: "",
    )

    def invoke(params, context):
        _require(context.tool_name == name)
        order.backend(context.tool_call_id, params)
        return api.structured_type(status="success", params=params, data="synthetic")

    def worker(tool_to_call, previous_tool_calls, **kwargs):
        _require(previous_tool_calls is history)
        order.worker(tool_to_call.id, previous_tool_calls)
        return api.invoke(tool_to_call, previous_tool_calls, **kwargs)

    def on_tokens(*args):
        return SimpleNamespace(event="count")

    tool._invoke = invoke
    stub = SimpleNamespace(_invoke_llm_tool_call=worker, _emit_token_count=on_tokens)
    original = session.tool_executor.get_tool_by_name
    session.tool_executor.get_tool_by_name = lambda *args, **kwargs: tool
    try:
        events = []
        for event in drive(stub, _response(message), messages, history, archive, span):
            events.append(event.event)
            if event.event == "result":
                _require(event.data is history[-1] and event.data is archive[-1])
                _require(messages[-1]["tool_call_id"] == event.data["tool_call_id"])
                order.recorded.set()
        _require(events == ["count", "start", "start", "result", "result", "count"])
    finally:
        session.tool_executor.get_tool_by_name = original
    _require(messages[0] == message and len(messages) == 3 and len(archive) == len(history) == 2)
    return history


def _trial(api, drive, kind, case, schedule):
    order = _Order(schedule)
    message = _fixture(kind, case)
    initial = deepcopy(message)
    history = _drive(api, drive, kind, message, order)
    ids = [row["tool_call_id"] for row in history]
    _require(set(ids) == set(_IDS) and initial == message)
    expected = {label: () for label in _IDS}
    if order.delayed:
        _require(ids[1] == order.delayed)
        expected[ids[1]] = (ids[0],)
    _require(order.seen == expected)
    blocked = []
    for row in history:
        label, result = row["tool_call_id"], row["result"]
        i = _IDS.index(label)
        args = message["tool_calls"][i]["function"]["arguments"]
        sent = query_review._object(args)
        _require((sent is None) == (case == "different_broken"))
        if label in order.entered:
            _require(result["status"] == "success" and result["data"] == "synthetic")
            _require(result["params"] == order.entered[label] == fixtures._compact(sent or {}))
        else:
            _require(label == order.delayed and result["status"] == "error")
            _require(result["error"].startswith("Refusing to run this tool call"))
            _require(result["params"] == (sent or {}))
            blocked.append(label)
    count = len(order.entered)
    _require(count == _EXPECTED[case][_SCHEDULES.index(schedule)] and len(blocked) + count == 2)
    return {
        "entered": count,
        "empty_params": sum(not p for p in order.entered.values()),
        "blocked": len(blocked),
    }


def reproduce(source):
    api = coach_dispatch._dispatcher(source)
    status = type(api.structured_type(status="success").status)
    drive = _compile(source, status)
    rows = []
    for kind in ("table", "jq"):
        for case in _EXPECTED:
            for schedule in _SCHEDULES:
                counts = _trial(api, drive, kind, case, schedule)
                rows.append({"tool": kind, "case": case, "schedule": schedule, **counts})
    _require(api.counts.backend_calls == 0)
    return {
        "version": 1,
        "synthetic": True,
        "holmes_commit": log_precision.SHA,
        "model_calls": 0,
        "batches": len(rows),
        "requests": 2 * len(rows),
        **{key: sum(r[key] for r in rows) for key in ("entered", "empty_params", "blocked")},
        "rows": rows,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output path")
    try:
        result = reproduce(args.source)
        text = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(text + "\n")
    except Exception:  # noqa: BLE001 - do not expose errors or file paths from a dependency
        cli.exit(2, "Could not verify the synthetic order experiment.\n")
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
