"""Measure actual whole-batch delivery with and without unavailable previous logs."""

from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from scripts import log_delivery_repro as lab
from triage import drift_prompt, holmes_io, log_window_batch, log_window_capture
from triage.redecision import require


def batch(source, count, failed):
    options = {"previous_failure": "unavailable" if failed else None}
    api, worker, schema = lab._environment(source, True, window_bounds=True, **options)
    before = lab._harness(source, False, **options)
    sample = lab.stages.Case(((500, "error private"), (501, "error private")), limit=1)
    requests, drafts = [], []
    for index in range(count):
        p = lab.trial._params(schema, sample, 500 + index, 830)
        fn = {"name": "fetch_pod_logs", "arguments": json.dumps(p.model_dump())}
        key = f"empty-{index}"
        requests.append(lab._Request(id=key, function=SimpleNamespace(**fn)))
        drafts.append({"id": key, "type": "function", "function": fn})
    history = [{"role": "assistant", "tool_calls": drafts}]
    watch = log_window_batch.WindowBatch(history, fractional_only=True)
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lab.upstream._ignore)))
    descriptions = {}
    for i in reversed(range(count)):
        request = requests[i]
        reads = []
        worker.data = (sample, False, reads, None)
        worker.budget = 50000
        call, ticket = watch.invoke(api.invoke, tool_to_call=request, previous_tool_calls=[], trace_span=span)
        msg = call.to_llm_message()
        require(ticket and call.result.status.value == "no_data" and sorted(reads) == [False, True])
        raw = before(sample, start=500 + i, end=830, before=lambda q, c=request.id: setattr(q, "id", c))
        lab._same(raw, SimpleNamespace(client=call.to_client_dict(), message=msg, reads=len(reads)))
        info = ticket[1].visible(request, call, msg)
        require(info and info["requested_hits"] == max(2 - i, 0) and (info["previous"] == "failed") == failed)
        watch.accept(call, ticket, msg)
        history.append(msg)
        descriptions[i] = f"\n\n{drift_prompt._WINDOW_GUIDE}第 1 轮 #{i + 1}。" + log_window_capture.describe(
            info
        )
    cost = sum(len(s.encode()) for s in descriptions.values())
    saved = deepcopy(history)
    received = watch.input(history, compacted=False)
    require(holmes_io._same_json(saved, history))
    expected = deepcopy(saved)
    if cost <= 1024:
        for i, suffix in descriptions.items():
            expected[count - i]["content"] += suffix
    require(holmes_io._same_json(expected, received))
    delivered = sum(drift_prompt._WINDOW_GUIDE in m["content"] for m in received[1:])
    require(delivered == (count if cost <= 1024 else 0))
    return {"requested_bytes": cost, "delivered": delivered}


def run(source):
    return {("failed" if f else "read"): {n: batch(source, n, f) for n in (2, 3, 4)} for f in (False, True)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
