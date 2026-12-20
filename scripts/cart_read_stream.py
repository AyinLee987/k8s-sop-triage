"""Check a one-use supplement in the unmodified pinned Holmes stream with local tools.

Model responses, token accounting and compaction are fixtures. Use only for a
fresh isolated stream with exactly two consecutive single-call drafts.
"""

from __future__ import annotations

import argparse
import json
import os
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path

from scripts import cart_changing_logs as lab
from scripts import cart_stream_dispatch as loop
from triage import cart_read_pair, drift_prompt, holmes_io
from triage.redecision import require


def _draft(schema, spec, index):
    start, end = (500, 1500) if index == 1 else (0, 2000)
    params = lab.lab.trial._params(schema, spec.case(), start, end)
    fn = {"name": "fetch_pod_logs", "arguments": json.dumps(params.model_dump())}
    return {
        "role": "assistant",
        "tool_calls": [{"type": "function", "id": f"read-{index}", "function": fn}],
    }


class _Exchange(loop._Exchange):
    def __init__(self, spec, worker, schema, owner, mode):
        second = _draft(schema, spec.second, 2)
        super().__init__(second, second, "original", False, split=False)
        self.entry = _draft(schema, spec.first, 1)
        self.worker = worker
        self.specs = {"read-1": spec.first, "read-2": spec.second}
        self.owner = owner
        self.mode = mode
        self.inputs, self.reads, self.counted = [], {}, []
        self.pending = None
        self.profile = loop.Box(bind=self.bind, emit=self.emit)

    def bind(self, env, host):
        if self.owner:
            env["parse_messages_tags"] = self.prepare

    def prepare(self, history):
        if self.pending is None:
            return history
        request, call, receipt = self.pending
        self.pending = None
        require(request.id == "read-2")
        return self.owner.input(history, call, receipt, compacted=self.compacted)

    def emit(self, messages, *args):
        self.counted.append(deepcopy(messages))
        if self.pending and self.pending[0].id == "read-1":
            request, call, receipt = self.pending
            require(request.id == messages[-1]["tool_call_id"])
            require(self.owner.accept(messages, call, receipt, compacted=self.compacted) is None)
            self.pending = None
        return loop.Box(event="count")

    def compact(self, **kw):
        result = super().compact(**kw)
        turn = len(self.inputs)
        self.compacted = self.mode == f"compact{turn}"
        result.conversation_history_compacted = self.compacted
        if self.compacted and self.owner:
            self.owner.close()
        if self.mode == f"replace{turn}":
            result.messages = deepcopy(result.messages)
        return result

    def completion(self, *, messages, **kwargs):
        n = len(self.inputs)
        self.inputs.append(deepcopy(messages))
        require(not kwargs["stream"])
        return loop._response((self.entry, self.original, {"role": "assistant", "content": "done"})[n], False)

    def _invoke(self, api, tool_to_call, previous_tool_calls, **kw):
        key = tool_to_call.id
        reads = []
        self.worker.budget = 50000
        spec = self.specs[key]
        self.worker.data = (loop.Box(rows=spec.case().rows, spec=spec), False, reads, None)
        self.reads[key] = reads
        if not self.owner:
            return api.invoke(tool_to_call, previous_tool_calls, **kw)
        call, receipt = self.owner.dispatch(self.history, api.invoke, tool_to_call, previous_tool_calls, **kw)
        self.pending = (tool_to_call, call, receipt)
        return call


def drive(root, program, case, owner, mode, *, exchange=_Exchange):
    # Use the matching worker's previous container, including a simulated read error.
    api, worker, schema = lab.lab._environment(
        root,
        True,
        cart_completions=True,
        synthetic_input=lab.delivery.wire,
        previous_input=lambda c: c.spec.prior(c),
        previous_failure=lambda c: "unavailable" if c.spec.previous is None else None,
    )
    actor = exchange(case, worker, schema, owner, mode)
    terminal = actor.drive((program, program), api)
    require(terminal.event == "end" and terminal.data["content"] == "done")
    require(len(actor.inputs) == 3 and actor.pending is None and not actor.issuer)
    require(actor.starts == ["read-1", "read-2"] == [row["tool_call_id"] for row in actor.results])
    require(len(actor.reads) == 2 and all(sorted(v) == [False, True] for v in actor.reads.values()))
    return actor


def compare(root, program, case, mode="normal"):
    before = drive(root, program, case, None, mode)
    with cart_read_pair.Followup() as owner:
        after = drive(root, program, case, owner, mode)
        require(owner._state == "closed")
    require(json.dumps(before.results) == json.dumps(after.results))
    for field in ("history", "counted", "outputs", "reads"):
        require(holmes_io._same_json(getattr(before, field), getattr(after, field)))
    require(holmes_io._same_json(before.inputs[:2], after.inputs[:2]))
    if mode != "normal":
        require(holmes_io._same_json(before.inputs, after.inputs))
        return 0
    last, new = before.inputs[-1], after.inputs[-1]
    require(holmes_io._same_json(last[:-1], new[:-1]))
    content = last[-1]["content"]
    require(new[-1]["content"].startswith(content + "\n\n" + drift_prompt._CART_FOLLOWUP))
    note = new[-1]["content"][len(content) :]
    require(note.count(drift_prompt._CART_FOLLOWUP) == 1 and "首查 #1，补查 #2" in note)
    require(all(s not in note for s in ("frontend", "2025", "read-", "500", "302", "one", "two")))
    gained, hidden, missing = case.gap
    if lab._keys(case.first.inputs()):
        require(f"新增核实 {gained} 行" in note)
    else:
        require("不能推断没有请求" in note)
    require((f"未展示 {hidden} 行" in note) == bool(hidden))
    require((f"缺少 {missing} 行匹配" in note) == bool(missing))
    require(("补查前一容器读取失败" in note) == (case.second.previous is None))
    require(0 < len(note.encode()) <= 1024)
    return len(note.encode())


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    program = loop._compile(source, False)
    sizes = [compare(source, program, case) for case in lab.CASES.values()]
    controls = ["compact0", "compact1", "compact2", "replace1", "replace2"]
    for mode in controls:
        require(not compare(source, program, lab.CASES["stable"], mode))
    return {
        "delivered": len(sizes),
        "withheld": len(controls),
        "paired_streams": len(sizes) + len(controls),
        "max_bytes": max(sizes),
        "live_model_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
