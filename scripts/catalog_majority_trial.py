"""Run the prespecified six sessions, then repeat only on a premature or reversed claim."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import secrets
import time
from pathlib import Path

from scripts import catalog_majority as task
from scripts import harness_session as h
from scripts import majority_session
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal


def execute(root, audit=True):
    root = root.resolve()
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    jobs = task.plan(1) + task.plan(2)
    reader = majority_session.READER
    sources = [
        Path(__file__),
        reader,
        reader.with_name("nested_receipt.py"),
        task.sampling.source.LEDGER,
        *(
            Path(x.__file__)
            for x in (task, task.sampling, task.sampling.source, h, majority_session)
        ),
    ]
    spec = {
        "model": h.EXECUTOR,
        "effort": "high",
        "jobs": jobs,
        "inputs": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sources},
    }
    seal(root / "plan.json", spec, audit)
    path = root / "tickets.json"
    if not audit and not path.exists():
        h.put(path, [[secrets.token_hex(8), secrets.token_hex(8)] for _ in jobs])
    tickets = h.get(path)
    task.require(
        len(tickets) == len(jobs)
        and all(len(pair) == 2 for pair in tickets)
        and len({key for pair in tickets for key in pair}) == 2 * len(jobs)
    )

    def one(n):
        folder = root / f"slot-{n + 1:02d}"
        job = jobs[n]
        prompt, replies = task.show(job, tickets[n])
        received, proof = majority_session.one(
            folder, prompt, replies, task.SHAPE, audit=audit
        )
        record = {
            **job,
            **task.encode(received),
            "digest": proof["events"],
            **{
                k: proof["usage"].get(k, 0)
                for k in ("tokens", "cached", "output", "seconds")
            },
        }
        seal(folder / "record.json", record, audit)
        if not audit:
            print(
                n + 1,
                "ok" if record["first"] else "invalid",
                proof["status"],
                flush=True,
            )
        return record

    rows = []
    began = time.monotonic()
    for i in range(0, len(jobs), 2):
        if i == 6:
            trigger = task.expand(rows)
            seal(
                root / "decision.json",
                {"repeat": trigger, "first_six": h.digest(rows)},
                audit,
            )
            if not trigger:
                break
        if not audit and (
            time.monotonic() - began > 1480
            or sum(x.stat().st_size for x in root.rglob("*") if x.is_file())
            > 18_000_000
        ):
            raise RuntimeError("session budget reached")
        rows.extend(pairwise(one, (i, i + 1)))
        if not audit and any(
            not x["tokens"] and not y["tokens"] for x, y in itertools.pairwise(rows)
        ):
            raise RuntimeError("missing consecutive receipts")
    task.require(
        {p.name for p in root.glob("slot-*")}
        == {f"slot-{i + 1:02d}" for i in range(len(rows))}
    )
    task.evaluate(rows)
    seal(root / "all.json", rows, audit)
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--run", action="store_true")
    mode.add_argument("--emit", action="store_true")
    args = p.parse_args()
    rows = execute(args.root, not args.run)
    print(
        json.dumps(rows if args.emit else task.evaluate(rows), sort_keys=True, indent=2)
    )


if __name__ == "__main__":
    main()
