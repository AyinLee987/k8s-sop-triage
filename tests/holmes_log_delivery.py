"""Inspect only next-call input, using separate in-scope, synthetic Boutique rows."""

from __future__ import annotations

import json
import sys
from contextlib import nullcontext
from itertools import product
from pathlib import Path
from types import SimpleNamespace

from scripts import log_delivery_repro as lab
from triage import holmes_io, log_window_batch
from triage.redecision import require

SERVER = "server"
HELPER = "log-shipper"
PAIR = (SERVER, HELPER)


def lines(labels, ms):
    return "\n".join(
        f"[pod/{lab.stages.POD}/{label}] {lab.pinned._at(ms)} " + ("PRIOR" if ms < 500 else "CURRENT")
        for label in labels
    )


def runtime(source, enabled):
    return lab._environment(
        source,
        enabled,
        window_bounds=True,
        synthetic_input=lambda x: lines(x[0], 750),
        previous_input=lambda x: lines(x[1], 250),
        previous_failure=lambda x: "PRIVATE_UNTRUSTED_ERROR\n" + lines(PAIR, 250) if x[1] is None else None,
    )


def deliver(env, cases, *, compacted=False, limit=20, cap=1024):
    api, worker, schema = env
    params = lab.trial._params(schema, lab.stages.Case((), include=None, limit=limit), 0, 1000).model_dump()
    fn = {"name": "fetch_pod_logs", "arguments": json.dumps(params)}
    calls = [{"id": f"q{i}", "type": "function", "function": fn.copy()} for i in range(len(cases))]
    history = [{"role": "assistant", "tool_calls": calls}]
    watch = log_window_batch.WindowBatch(history, fractional_only=True, source_status=True)
    trace = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lab.upstream._ignore)))
    original = []
    for issued, case in zip(calls, cases, strict=True):
        request = lab._Request(id=issued["id"], function=SimpleNamespace(**issued["function"]))
        reads = []
        worker.data = (case, False, reads, None)
        worker.budget = 50000
        call, ticket = watch.invoke(
            api.invoke, tool_to_call=request, previous_tool_calls=[], trace_span=trace
        )
        msg = call.to_llm_message()
        require(sorted(reads) == [False, True] and not call.result.error)
        watch.accept(call, ticket, msg)
        history.append(msg)
        original.append(call.to_client_dict())
    raw = json.dumps([history, original], allow_nan=False)
    visible = watch.input(history, compacted=compacted, max_added_bytes=cap)
    require(json.dumps([history, original], allow_nan=False) == raw)
    require(visible[0] == history[0] and len(visible) == len(history))
    notes = []
    for x, y in zip(history[1:], visible[1:], strict=True):
        require(
            y["content"].startswith(x["content"]) and holmes_io._same_json(x, {**y, "content": x["content"]})
        )
        notes.append(y["content"][len(x["content"]) :])
    require("PRIVATE_UNTRUSTED_ERROR" not in raw + repr(visible))
    require(
        all(
            not any(token in n for token in (SERVER, HELPER, "CURRENT", "PRIOR", lab.stages.POD))
            for n in notes
        )
    )
    return raw, notes


def report(source):
    baseline = runtime(source, False)
    observed = runtime(source, True)

    def compare(case):
        a, empty = deliver(baseline, [case])
        b, notes = deliver(observed, [case])
        require(a == b and not any(empty))
        return a, notes[0]

    stats = {
        "failure_pairs": 0,
        "failure_visible": 0,
        "false_failure": 0,
        "switch_pairs": 0,
        "switch_visible": 0,
        "false_switch": 0,
    }
    for current in ((), (SERVER,), (HELPER,), PAIR, PAIR[::-1]):
        a, failed = compare((current, None))
        b, quiet = compare((current, ()))
        require(a == b)
        stats["failure_pairs"] += 1
        stats["failure_visible"] += int("前一容器读取失败" in failed)
        stats["false_failure"] += int("读取失败" in quiet)
    for current, n in product(PAIR, (1, 2)):
        other = next(name for name in PAIR if name != current)
        a, switched = compare(((current,) * n, (other,)))
        b, steady = compare(((current,) * n, (current,)))
        require(a == b)
        stats["switch_pairs"] += 1
        stats["switch_visible"] += int("容器标签不同" in switched)
        stats["false_switch"] += int("容器标签不同" in steady)
    batch = [(PAIR, None), ((SERVER,), (HELPER,)), ((SERVER,), None), ((HELPER,), None)]
    original, notices = deliver(observed, batch)
    require(all(notices) and original == deliver(baseline, batch)[0])
    cost = sum(len(note.encode("utf-8")) for note in notices)
    require(0 < cost < 1024)
    require(deliver(observed, batch, cap=cost) == (original, notices))
    require(deliver(observed, batch, compacted=True) == (original, [""] * len(batch)))
    kept = ["", "", notices[2], ""]
    require(deliver(observed, batch, cap=cost - 1) == (original, kept))
    base_cost = len(notices[2].encode("utf-8"))
    require(deliver(observed, batch, cap=base_cost) == (original, kept))
    require(deliver(observed, batch, cap=base_cost - 1) == (original, [""] * len(batch)))
    for n, first in product((5, 6), (False, True)):
        mixed = [((SERVER,), (HELPER,))] * n
        mixed.insert(0 if first else n, ((SERVER,), None))
        pair, group = deliver(observed, mixed)
        require(pair == deliver(baseline, mixed)[0])
        require("前一容器读取失败" in group[0 if first else n])
        require(sum("容器标签不同" in s for s in group) == (n if n == 5 else 0))
        stats[f"mixed_{n}_bytes"] = len("".join(group).encode("utf-8"))
    for case in [((SERVER,), ("unknown",)), (("other/server",), None)]:
        require(not compare(case)[1])
    require(not any(deliver(observed, [((SERVER,), (HELPER,))] * 8)[1]))
    stats["four_notices_bytes"] = cost
    return stats


if __name__ == "__main__":
    print(json.dumps(report(Path(sys.argv[1])), sort_keys=True))
