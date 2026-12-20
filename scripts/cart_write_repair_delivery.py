"""Verify a private counterfactual receipt with a pinned dispatcher and in-memory readers only."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier

from scripts import cart_write_repair_audit as audit
from scripts import log_delivery_repro as lab
from triage import log_observer
from triage.redecision import require


def wire(case):
    return "\n".join(f"[pod/{lab.stages.POD}/server] {lab.pinned._at(t)} {s}" for t, s in case.rows)


def cases():
    item, fail, read = audit.event(), audit.event(500), audit.event(method="GET")
    sample = lab.stages.Case(((610, item), (697, fail)), include="POST /cart", exclude="POST", limit=1)
    wide = replace(sample, include="/cart", exclude=None)
    bad = json.dumps({**json.loads(fail), "hostname": "frontend-other"})
    yield "joint", sample, {"start": 500, "end": 830}, "recoverable"
    yield "previous_only", wide, {"previous_only": True}, "recoverable"
    yield "all", replace(wide, limit=2), {}, "covered"
    yield "absent", replace(wide, rows=((610, read),)), {}, "unobserved"
    yield "ties", replace(wide, rows=((610, fail),) * 121), {}, "insufficient"
    yield "either", replace(wide, rows=((610, fail), (640, read))), {}, "recoverable"
    yield "mismatch", replace(wide, rows=((200, bad), (697, item))), {}, None
    yield "opaque", replace(wide, include="POST.*/cart"), {}, None
    yield "clipped", replace(wide, rows=((610, item),) * 50, limit=45), {"budget": 1600}, None


def run(source):
    stats = Counter()

    def pair(**opts):
        return tuple(
            lab._harness(source, flag, cart_completions=True, synthetic_input=wire, **opts)
            for flag in (False, True)
        )

    def check(label, a, b, state):
        lab._same(a, b)
        stats["compared"] += 1
        require(a.note is None and a.receipt is None)
        if state is None:
            require(b.note is None and b.receipt is None)
            stats["withheld"] += 1
            return
        receipt = b.receipt
        require(receipt and b.note["state"] == state)
        require(b.note["check"] == "cart_completions")
        note = log_observer.describe(b.note)
        require(
            all(v not in str(b.note) + note for v in ("http.req", "example", "frontend-", "private", "2025"))
        )
        require(
            receipt.visible(b.request, b.call, {**b.message, "content": b.message["content"] + " "}) is None
        )
        require(receipt.visible(a.request, a.call, a.message) is None)
        require(receipt.visible(b.request, b.call, b.message) == b.note)
        stats[state] += 1
        if label == "joint":
            require([p["changes"] for p in b.note["plans"]] == [["fields", "clear", "outward", "limit120"]])
        if label == "either":
            require(len(b.note["plans"]) == 2)
        if label == "previous_only":
            require("当前容器读取失败" in note)
        if label == "failed":
            require("前一容器读取失败" in note)

    off, on = pair()
    fixtures = list(cases())
    for label, sample, opts, state in fixtures:
        check(label, off(sample, **opts), on(sample, **opts), state)
    for opts, label, count in (
        ({"previous_failure": "private"}, "failed", 2),
        ({"previous_input": wire}, "both", 4),
    ):
        before, after = pair(**opts)
        _, sample, _, _ = fixtures[1]
        a, b = before(sample), after(sample)
        check(label, a, b, "recoverable")
        require(b.note["recognized"] == count)

    def overlap(run):
        barrier = Barrier(2, timeout=10)
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [
                pool.submit(run, c, gate=barrier, **opts) for _, c, opts, _ in fixtures[:1] + fixtures[2:3]
            ]
            return [f.result() for f in jobs]

    first = overlap(off)
    second = overlap(on)
    for a, b, state in zip(first, second, ("recoverable", "covered"), strict=True):
        check("overlap", a, b, state)
    opposite = second[1]
    require(second[0].receipt.visible(opposite.request, opposite.call, opposite.message) is None)
    return dict(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
