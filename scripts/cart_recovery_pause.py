"""Observe pending approvals while the pinned stream is doing a cart recovery.

Responses, tool decisions, clocks, and the non-credential approval marker
are synthetic. Do not use this fixture to process a real approval.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from scripts import cart_recovery_stream as stream
from triage import cart_recovery_assist, dispatch_response, holmes_io

_require = stream._require
study = stream.study
window = study.window
_LABELS = {"log": "cart-log-1", "service": "service-check-1", "slice": "service-check-2"}
_MARKER = "synthetic-only"


class _Scenario(stream.case._Envelope):
    def __init__(self, count, side):
        super().__init__(count, "observe")
        self.label = _LABELS[side]
        self.issued = []
        self.done = []

    def bind(self, env, host):
        super().bind(env, host)
        host.find_assistant_tool_call_request = env["find_assistant_tool_call_request"].__get__(host)
        env["mint_token"] = self._mint

    def _mint(self, **kw):
        self.issued.append(kw)
        return _MARKER

    def worker(self, api, tool_to_call, previous_tool_calls, **kw):
        label = tool_to_call.id
        _require(self.gates[label].wait(timeout=15))
        i = len(self.workers)
        _require(label == self.schedule[i] and kw["enable_tool_approval"])
        _require([r["tool_call_id"] for r in previous_tool_calls] == self.done)
        request = [m for m in self.history if m["role"] == "assistant"][-1]
        _require(holmes_io._same_json(self.visible(request), self.expected[len(self.inputs) - 1]))
        (row,) = [q for q in request["tool_calls"] if q["id"] == label]
        _require(holmes_io._same_json(tool_to_call.model_dump(**dispatch_response._WIRE), row))
        self.workers.append(label)
        if label != self.label:
            answer = api.invoke(tool_to_call, previous_tool_calls, **kw)
            self.done.append(label)
            return answer
        args = holmes_io.parse_object(tool_to_call.function.arguments)
        status = type(api.structured_type(status="success").status)
        return api.result_type(
            tool_call_id=label,
            tool_name=tool_to_call.function.name,
            description="synthetic",
            result=api.structured_type(status=status.APPROVAL_REQUIRED, params=args),
        )

    def record(self, event):
        if event.event == "result" and event.data["tool_call_id"] == self.label:
            _require(self.label == self.schedule[len(self.completed)])
            _require(all(m.get("tool_call_id") != self.label for m in self.history))
            self.completed.append(event.data)
            if len(self.completed) < len(self.schedule):
                self.gates[self.schedule[len(self.completed)]].set()
            return
        super().record(event)


def _check_pause(data, label, issued, request):
    (item,) = data["pending_approvals"]
    _require(not data["pending_frontend_tool_calls"] and data["content"] is None)
    (row,) = [r for r in request["tool_calls"] if r["id"] == label]
    name = row["function"]["name"]
    args = row["function"]["arguments"]
    _require(issued == [{"tool_call_id": label, "tool_name": name, "args_json": args}])
    _require(item["tool_call_id"] == label and item["tool_name"] == name)
    _require(holmes_io._same_json(item["params"], holmes_io.parse_object(args)))
    flagged = deepcopy(request)
    (pending,) = [r for r in flagged["tool_calls"] if r["id"] == label]
    pending.update(pending_approval=True, approval_token=_MARKER)
    return flagged


class _PausedPool(stream._Pool):
    paused = False

    def _append(self, history, start, batch):
        sc = self.sc
        if sc.label not in sc.workers:
            return super()._append(history, start, batch)
        at = len(self.cached)
        _require(holmes_io._same_json(sc.history[:at], self.cached))
        shown = [sc.visible(m) for m in sc.history[at:]]
        _require(holmes_io._same_json(shown, [sc.expected[-1], *sc.replies[start:]]))
        # After the last count Holmes adds approval markers in-place.
        # The pre-pause count no longer describes that assistant message.
        before = deepcopy(sc.history)
        (event,) = self.events
        _require(event.event == "pause" and event.data["messages"] is sc.history)
        _require(event.data["num_llm_calls"] == len(sc.inputs))
        flagged = _check_pause(event.data, sc.label, sc.issued, sc.expected[-1])
        flagged["token_count"] = before[at]["token_count"]
        before[at] = flagged
        _require(holmes_io._same_json(sc.history, before))
        _require(sc.done == [x for x in sc.schedule if x != sc.label])
        _require(sc.done == [m["tool_call_id"] for m in sc.replies])
        _require(sc.workers == sc.schedule and len(sc.replies) + 1 == len(sc.completed))
        self.messages.extend(deepcopy(sc.history[at:]))
        history.extend(deepcopy(sc.completed[start:]))
        self.paused = True
        # The host cannot supply a completed batch. Never fake a success
        # or send the pending request a second time.
        raise RuntimeError("synthetic pause")


def _run(ctx, views, mode, side, reverse):
    sc = _Scenario(ctx.count, side)
    pool = _PausedPool(ctx, reverse, scenario=sc)
    session = window._Session(ctx.api, ctx.folder, ctx.template, pool, None)
    try:
        _, _, result = study._drive(session, views, mode)
        _require(pool.paused and result.state == "uncertain")
        _require(result.offered == len(sc.workers) - 1 and result.offered == (1 if side == "log" else 3))
        _require(sc.starts == [r["id"] for m in sc.expected for r in m["tool_calls"]])
        _require(len(sc.inputs) == len(pool.requests) == (2 if side == "log" else 3))
        issued = {r["id"]: r for m in sc.expected for r in m["tool_calls"]}
        receipts = {r["tool_call_id"]: r for r in sc.completed}
        _require(receipts.keys() == issued.keys())
        for reply in sc.replies:
            label = reply["tool_call_id"]
            _require(stream._receipt(issued[label], reply, receipts[label]))
        if side == "log":
            _require(result.service is result.check is result.counts is None and not result.evidence)
        else:
            _require(result.service == session.name and result.evidence)
            _require(result.check.state == "uncertain" and result.check.summary is None)
        _require(_MARKER not in repr(result))
        seen = []
        for data in (pool.messages, sc.history):
            again = cart_recovery_assist.run(data, budget=3, dispatch_batch=seen.append)
            _require(again == cart_recovery_assist.Result("invalid") and not seen)
        return result, Counter(
            pauses=1,
            offered=result.offered,
            steps=len(sc.inputs),
            events=len(sc.completed),
            executed=len(sc.done),
            retries=len(seen),
            stale_counts=int(
                sc.history[len(pool.cached)]["token_count"]
                != stream.case.cache._cost(sc.history[len(pool.cached)])
            ),
        )
    finally:
        pool.events.close()


def reproduce(source, logs_source, jq, cache_source):
    ctx = stream._context(source, logs_source, cache_source)
    groups = {k: Counter() for k in _LABELS}
    with stream.cart.capture.table._sandbox(jq, query_tools=True) as ctx.folder:
        for style in ("exclusion", "completion"):
            for kind in ("quote", "read", "convert"):
                views = study._views(ctx.logs, stream.cart._wire(kind), style)
                for side in _LABELS:
                    for mode in ("selector", "aligned"):
                        arms = [_run(ctx, views, mode, side, reverse) for reverse in (False, True)]
                        _require(arms[0] == arms[1])
                        result, stats = arms[0]
                        if side != "log":
                            _require(result.service == study.control._EXPECTED[kind])
                        groups[side].update(stats)
    _require(not ctx.api.counts.errors and not ctx.api.counts.backend_calls)
    return {
        "synthetic": True,
        "model_calls": 0,
        "schedules": 2,
        "per_schedule": groups,
        "holmes_commit": stream.cart.capture.upstream.SHA,
        "counter_source": stream.case.cache.SHA,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "logs-source", "jq", "cache-source", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a fresh output path")
    try:
        result = reproduce(args.source, args.logs_source, args.jq, args.cache_source)
        encoded = json.dumps(result, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(encoded)
    except Exception:  # noqa: BLE001 - hide raw fixtures and paths
        parser.exit(2, "Could not verify pending recovery checks.\n")
    print(json.dumps(result["per_schedule"]))


if __name__ == "__main__":
    main()
