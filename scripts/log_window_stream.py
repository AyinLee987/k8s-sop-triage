"""Check only next-call time notes in the pinned concurrent loop on synthetic log snapshots."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from copy import deepcopy
from importlib.metadata import version
from itertools import product
from pathlib import Path

from scripts import cart_stream_dispatch as loop
from scripts import log_window_receipts as trial
from triage import decision_drift_observer, drift_prompt, holmes_io
from triage.redecision import require


def _batch(pairs):
    lab = trial.study.lab
    calls = []
    for label, p in pairs:
        calls.append(
            {
                "id": label,
                "type": "function",
                "function": {"name": "fetch_pod_logs", "arguments": json.dumps(lab.query(p))},
            }
        )
    return {"role": "assistant", "tool_calls": calls}


class _Shadow:
    def bind(self, env, host):
        env["_new_observer"] = decision_drift_observer.DriftObserver

    def emit(self, messages, *args):
        return loop.Box(event="count")


class _Exchange(loop._Exchange):
    def __init__(self, enabled, case, reverse, combined, compacted, worker):
        pair = _batch(zip(("left", "right"), trial.study.queries(case.wide), strict=True))
        super().__init__(pair, pair, "observed" if enabled else "original", reverse)
        self.entry = _batch([("entry", trial.study.lab.requests(1240)[-1])])
        self.case = case
        self.worker = worker
        self.compacted = compacted
        self.inputs = []
        self.reads = {}
        if combined:
            self.profile = _Shadow()

    def compact(self, **kw):
        result = super().compact(**kw)
        result.conversation_history_compacted = self.compacted and len(self.inputs) == 2
        return result

    def completion(self, *, messages, **kwargs):
        n = len(self.inputs)
        self.inputs.append(deepcopy(messages))
        require(not kwargs["stream"])
        msg = (self.entry, self.original, {"role": "assistant", "content": "done"})[n]
        return loop._response(msg, False)

    def _invoke(self, api, tool_to_call, previous_tool_calls, **kw):
        key = tool_to_call.id
        if key == self.order[1]:
            require(self.first_done.wait(timeout=20))
        reads = []
        self.worker.budget = 50000
        self.worker.data = (self.case, False, reads, None)
        self.reads[key] = reads
        return api.invoke(tool_to_call, previous_tool_calls, **kw)


def _drive(source, programs, enabled, case, reverse, precise, combined, compacted):
    lab = trial.study.lab
    api, worker, _ = trial.delivery._environment(
        source,
        enabled,
        window_bounds=True,
        precise=precise,
        synthetic_input=lambda c: lab.snapshot("short", c.inside, early=c.early),
        clock=lab.forms._Clock,
    )
    actor = _Exchange(enabled, case, reverse, combined, compacted, worker)
    end = actor.drive(programs, api)
    require(end.event == "end" and end.data["content"] == "done" and len(actor.inputs) == 3)
    require(actor.starts == ["entry", "left", "right"] and not actor.issuer)
    require([row["tool_call_id"] for row in actor.results] == ["entry", *actor.order])
    require(len(actor.reads) == 3 and all(sorted(pair) == [False, True] for pair in actor.reads.values()))
    return actor


def _check(before, after, precise, combined, compacted):
    require(before.reads == after.reads)
    # Each isolated dispatcher defines its own status enum. Compare exact client wire bytes.
    require(json.dumps(before.results, allow_nan=False) == json.dumps(after.results, allow_nan=False))
    for original, received in (
        (before.history, after.history),
        (before.inputs[0], after.inputs[0]),
        (before.outputs, after.outputs),
    ):
        require(holmes_io._same_json(original, received))
    total = 0
    for i, (plain, new) in enumerate(zip(before.inputs, after.inputs, strict=True)):
        require(len(plain) == len(new))
        for j, (p, n) in enumerate(zip(plain, new, strict=True)):
            if p["role"] != "tool" or (i == 2 and (j == 1 or compacted)):
                require(holmes_io._same_json(p, n))
                continue
            key = p["tool_call_id"]
            number = ["entry", "left", "right"].index(key) + 1
            require(
                p["content"] in n["content"]
                and n["content"].startswith(p["content"] + "\n\n" + drift_prompt._WINDOW_GUIDE)
            )
            suffix = n["content"][len(p["content"]) :]
            require(f"第 {i} 轮 #{number}。" in suffix and suffix.count(drift_prompt._WINDOW_GUIDE) == 1)
            shifted = key == ("right" if after.case.wide else "left") and not precise
            require(
                ("终点比请求早 301 毫秒" in suffix) == shifted
                and ("起止时间均与请求一致" in suffix) != shifted
            )
            require(
                {k: v for k, v in p.items() if k not in ("content", "token_count")}
                == {k: v for k, v in n.items() if k != "content"}
            )
            total += 1
        if i == 2 and combined and not compacted:
            require(sum(drift_prompt._COUNT_GUIDE in m.get("content", "") for m in new) == 1)
    require(total == (1 if compacted else 3))
    return total


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in loop._VERSIONS.items()))
    stats = Counter()
    for combined in (False, True):
        programs = [
            loop._compile(
                source,
                combined,
                shadow=combined,
                verified_prompt=combined,
                log_display_guide=combined,
                window_bounds=flag,
            )
            for flag in (False, True)
        ]
        cases = [
            (trial.Case(inside, False, wide), rev, precise, False)
            for inside, wide, rev, precise in product((False, True), repeat=4)
        ]
        cases.append((trial.Case(False, True, True), True, False, True))
        for case, rev, precise, compacted in cases:
            before, after = (
                _drive(source, programs, flag, case, rev, precise, combined, compacted)
                for flag in (False, True)
            )
            total = _check(before, after, precise, combined, compacted)
            stats.update(
                pairs=1,
                reversed_pairs=rev,
                compacted_pairs=compacted,
                delivered=total,
                original_guides=combined and not compacted,
                calls_each_arm=len(before.results),
            )
    return {**stats, "live_model_calls": 0, "live_tool_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
