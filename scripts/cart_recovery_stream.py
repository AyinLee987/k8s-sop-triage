"""Drive one unmodified pinned Holmes stream with successive evidence-dependent batches.

Only deterministic synthetic completions and in-process tool fixtures. No
archived histories, prompts, cluster, external model, or real credentials.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path
from threading import Event
from types import SimpleNamespace as Box
from unittest.mock import patch

from scripts import cart_recovery_dispatch as study
from scripts import dispatch_stream_case as case
from triage import (
    cart_decision,
    cart_service_assist,
    coach_feedback,
    holmes_io,
    service_decision,
)

loop = case.loop
window = study.window
cart = study.cart
_require = study._require


def _answer(messages):
    # This code sees the actual next-completion input. No reference to the
    # selected plan, to backend labels, or to the fixture's hidden state.
    _require(len(messages) in (4, 7))
    recovered = cart_decision.link(messages[:2], messages[2:4], budget=1)
    _require(recovered is not None)
    counts = {k: len(v) for k, v in recovered.items()}
    selected = cart_service_assist.select(messages[:4])
    if len(messages) == 4:
        _require(selected.state in ("no_pair", "ambiguous"))
        reason = (
            "ambiguous" if selected.state == "ambiguous" else "conflict" if counts["conflict"] else "unresolved"
        )
        return {"counts": counts, "state": reason}
    _require(selected.state == "selected" and not counts["unresolved"] and not counts["conflict"])
    summary = service_decision.preview(messages, selected.service, budget=0).summary
    return {
        "counts": counts,
        "state": "checked",
        "service": selected.service,
        "need": summary["need"],
        "mapping": summary["mapping"],
        "selector": summary["selector"],
        "ready": summary["target_ready"],
        "basis": {side: [ref["issued"] for ref in refs] for side, refs in summary["evidence"].items()},
        "pairs": [[w.issued, w.error_line, w.completion_line] for w in selected.witnesses],
    }


def _expected(result):
    answer = {"counts": result.counts, "state": result.state}
    if result.state == "checked":
        summary = result.check.summary
        answer.update(
            service=result.service,
            need=summary["need"],
            mapping=summary["mapping"],
            selector=summary["selector"],
            ready=summary["target_ready"],
            basis={"service": [3], "slice": [4]},
            pairs=[[w.lookup_call, w.error_line, w.completion_line] for w in result.evidence],
        )
    return answer


def _receipt(row, reply, call):
    if row["function"]["name"] == loop._LOG:
        return study.cart_recovery_assist.cart_decision_review._confirmed(call, row, reply)
    return coach_feedback.bound(row, reply, call)


class _Pool:
    """Advance the same generator only through the next completed tool batch."""

    def __init__(self, ctx, reverse, *, scenario=None):
        self.reverse = reverse
        self.sc = scenario if scenario is not None else case._Envelope(ctx.count, "observe")
        self.messages = []
        api = ctx.api
        env = loop._load(ctx.program, type(api.structured_type(status="success").status))
        env.update(
            compact_if_necessary=lambda messages, **kw: loop._Exchange.compact(
                Box(arm="direct"), messages=messages
            )
        )
        host = Box(
            max_steps=4,
            llm=Box(model="synthetic", completion=self._completion),
            _get_tools=lambda: [{"function": {"name": k}} for k in (loop._LOG, loop._JQ)],
            _invoke_llm_tool_call=lambda **kw: self.sc.worker(api, **kw),
            _emit_token_count=self.sc.mark,
        )
        self.sc.bind(env, host)
        span = Box(log=loop._ignore, start_span=lambda **kw: nullcontext(Box(log=loop._ignore)))
        self.events = env["_call_stream"](host, loop._Stats(), trace_span=span, enable_tool_approval=True)
        self.cached = []
        self.requests = []

    def _completion(self, *, messages, **kwargs):
        _require(holmes_io._same_json(messages, self.cached))
        if len(self.sc.inputs) == len(self.sc.batches):
            self.sc.answer = json.dumps(_answer(deepcopy(messages)), sort_keys=True, allow_nan=False)
        return self.sc.completion(messages=messages, **kwargs)

    def _extend(self, batch):
        sc = self.sc
        _require(len(sc.inputs) == len(sc.batches) in (1, 2))
        _require(sc.schedule == sc.workers and len(sc.completed) == len(sc.schedule))
        item = deepcopy(batch)
        sc.decorate(item)
        labels = [r["id"] for r in item["tool_calls"]]
        _require(len(labels) == len(set(labels)) == len(sc.inputs) and set(labels).isdisjoint(sc.gates))
        sc.batches.append(item)
        sc.expected.append(deepcopy(item))
        if self.reverse:
            labels.reverse()
        sc.schedule.extend(labels)
        sc.gates.update({k: Event() for k in labels})
        sc.gates[labels[0]].set()

    def send(self, api, batch, expected, history, backend):
        sc = self.sc
        _require(holmes_io._same_json(batch, expected) and holmes_io._same_json(history, sc.completed))
        if not sc.inputs:
            sc.prepare([batch], [expected], self.reverse)
        else:
            self._extend(batch)
        start = len(history)
        self.requests.append(deepcopy(batch))
        executor = api.invoke.__self__.tool_executor
        tools = case.pool._tools(api, backend)
        tools[loop._LOG] = executor.get_tool_by_name(loop._LOG)
        with patch.object(executor, "get_tool_by_name", lambda name, **kw: tools[name]):
            for event in self.events:
                sc.record(event)
                if event.event == "count" and sc.emissions == 2 * len(self.requests):
                    break
            else:
                raise ValueError("missing batch")
        _require(len(sc.inputs) == len(self.requests) and len(sc.completed) == len(sc.schedule))
        self._append(history, start, batch)

    def _append(self, history, start, batch):
        sc = self.sc
        at = len(self.cached)
        _require(holmes_io._same_json(sc.history[:at], self.cached))
        rendered = [sc.visible(m) for m in sc.history[at:]]
        _require(holmes_io._same_json(rendered, [sc.expected[-1], *sc.replies[start:]]))
        # Only copy the undecorated request after matching the decorated
        # transcript, including indexes, refusal field and token caches.
        self.cached = deepcopy(sc.history)
        self.messages.extend([deepcopy(batch), *deepcopy(rendered[1:])])
        history.extend(deepcopy(sc.completed[start:]))

    def finish(self, result):
        sc = self.sc
        count, terminal = self.events
        _require(count.event == "count" and terminal.event == "end")
        records = sc.verify(terminal.data, _receipt)
        _require(len(records) == 1 + result.offered and holmes_io._same_json(sc.history[:-1], self.cached))
        answer = holmes_io.parse_object(terminal.data["content"])
        _require(holmes_io._same_json(answer, _expected(result)))
        return Counter(steps=len(sc.inputs), count_events=sc.emissions, terminal_reads=1, tools=len(records))


def _run(ctx, views, mode, reverse):
    pool = _Pool(ctx, reverse)
    session = window._Session(ctx.api, ctx.folder, ctx.template, pool, None)
    try:
        data = study._arm(session, views, mode)
        stats = pool.finish(data[2])
        return (*data, stats)
    finally:
        pool.events.close()


def _context(source, logs_source, cache_source):
    _require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    _require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    return Box(
        template=cart.capture.queries._templates(source)["jq"],
        api=cart.capture.coach_dispatch._dispatcher(source),
        program=loop._compile(source, False),
        count=case.cache.load(cache_source),
        logs=cart.logs_trial.pinned._load(logs_source),
    )


def reproduce(source, logs_source, jq, cache_source):
    ctx = _context(source, logs_source, cache_source)
    groups = {}
    with cart.capture.table._sandbox(jq, query_tools=True) as ctx.folder:
        for style in ("exclusion", "completion"):
            totals = Counter()
            first = None
            for kind in cart._CASES:
                views = study._views(ctx.logs, cart._wire(kind), style)
                for mode in study.control._MODES:
                    arms = [_run(ctx, views, mode, reverse) for reverse in (False, True)]
                    _require(arms[0] == arms[1])
                    entry, query, result, cost, stats = arms[0]
                    if first is None:
                        first = deepcopy([entry, query])
                    _require(holmes_io._same_json(first, [entry, query]))
                    outcome = study._score(style, kind, mode, result, cost)
                    totals.update(stats)
                    totals.update(cost)
                    totals.update(cases=1, **{outcome: 1})
            groups[style] = totals
    _require(not ctx.api.counts.errors and not ctx.api.counts.backend_calls)
    return {
        "synthetic": True,
        "model_calls": 0,
        "schedules": 2,
        "per_schedule": groups,
        "dependencies": loop._VERSIONS,
        "holmes_commit": cart.capture.upstream.SHA,
        "counter_source": case.cache.SHA,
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
        parser.exit(2, "Could not verify synthetic recovery stream.\n")
    print(json.dumps(result["per_schedule"]))


if __name__ == "__main__":
    main()
