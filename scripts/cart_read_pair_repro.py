"""Reproduce the two-read cart handoff using verified Python Holmes and in-memory sources."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

from scripts import cart_changing_logs as lab
from triage import cart_read_pair
from triage.redecision import require


def ask(run, pair, spec, i, *, budget=50000, gate=None, history=None):
    def send(invoke, req, *args, **kwargs):
        draft(history, req)
        return pair.dispatch(history, invoke, req, *args, **kwargs)

    def edit(request):
        request.id = f"read-{i}"

    return run(
        spec.case(),
        start=500 if i == 1 else 0,
        end=1500 if i == 1 else 2000,
        before=edit,
        via=send if pair else None,
        budget=budget,
        gate=gate,
    )


def draft(h, req):
    h.append(
        {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": req.id,
                    "type": "function",
                    "function": {"name": req.function.name, "arguments": req.function.arguments},
                }
            ],
        }
    )


def exercise(root, case):
    h = [{"role": "user", "content": "Inspect the gap."}]
    with cart_read_pair.Followup() as pair:
        for i, spec in enumerate((case.first, case.second), 1):
            run = lab.harness(root, spec)
            ordinary = ask(run, None, spec, i)
            out = ask(run, pair, spec, i, history=h)
            lab.lab._same(ordinary, out)
            require(ordinary.note == out.note)
            lab.validate(spec, out)
            h.append(out.message)
            info = pair.accept(h, out.call, out.receipt, compacted=False)
            if i == 1:
                require(info is None and pair._state == "ready")
            else:
                require(info and pair._state == "closed")
    require(info["first"]["issued"] == 1 and info["second"]["issued"] == 2)
    require((info["gained"], info["not_shown"], info["not_matched"]) == case.gap)
    require("one" not in json.dumps(info) and "frontend" not in json.dumps(info))
    return info


def isolation(root):
    # Both investigations reuse the same dispatcher, visible pages and call IDs.
    cases = (lab.CASES["stable"], lab.CASES["replaced"])
    shared = lab.harness(root, cases[0].first)
    gate = Barrier(2, timeout=10)

    def job(case):
        h = [{"role": "user", "content": "Inspect the gap."}]
        with cart_read_pair.Followup() as pair:
            for i, spec in enumerate((case.first, case.second), 1):
                out = ask(shared, pair, spec, i, gate=gate, history=h)
                lab.validate(spec, out)
                h.append(out.message)
                info = pair.accept(h, out.call, out.receipt, compacted=False)
        require(info and (info["gained"], info["not_shown"], info["not_matched"]) == case.gap)
        return h

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(job, cases)
        require(a == b)

    # Narrowing rejects the comparison but must preserve the second receipt.
    h = [{"role": "user", "content": "Inspect the gap."}]
    with cart_read_pair.Followup() as pair:
        for i, spec in enumerate((cases[0].first, cases[0].second), 1):

            def narrow(*args, **kwargs):
                kwargs["start"] = 600
                return shared(*args, **kwargs)

            run = shared if i == 1 else narrow
            ordinary = ask(run, None, spec, i)
            out = ask(run, pair, spec, i, history=h)
            lab.lab._same(ordinary, out)
            require(out.note and ordinary.note == out.note)
            h.append(out.message)
            require(pair.accept(h, out.call, out.receipt, compacted=False) is None)
        require(pair._state == "closed")


def run(root):
    isolation(root)
    totals = Counter()
    for case in lab.CASES.values():
        info = exercise(root, case)
        totals["pairs"] += 1
        totals["checked_calls"] += 2
        for k in ("targets", "initial", "gained", "not_shown", "not_matched", "additional_shown"):
            totals[k] += info[k]
    return dict(totals)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
