"""Record two in-session commitments before asking for retrospective attribution."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import secrets
import subprocess
import time
from pathlib import Path

from scripts import harness_session as h
from scripts import restart_bounds, restart_owner_trial, restart_owner_views
from scripts import restart_selfcheck as task
from scripts.harness_probe import cost
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal
from triage import restart_receipt

READER = Path(restart_receipt.__file__).resolve()
FIXED = Path(task.__file__).resolve()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def args_for(folder):
    args = h.arguments(folder, h.EXECUTOR, True)
    old = h.READER.as_posix()
    if sum(old in arg for arg in args) != 1:
        raise ValueError("unknown reader command")
    return [arg.replace(old, READER.as_posix()) for arg in args]


def run(folder, prompt, replies):
    h.safe(prompt)
    h.safe(h.encode(replies))
    folder.mkdir()
    (folder / "workspace").mkdir()
    for filename, payload in (
        ("schema", task.SHAPE),
        ("input", {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"}),
        ("replies", replies),
    ):
        h.put(folder / f"{filename}.json", payload)
    cmd = args_for(folder)
    then = time.monotonic()
    with (
        (folder / "events.jsonl").open("xb") as out,
        (folder / "err.log").open("xb") as err,
    ):
        try:
            result = subprocess.run(
                cmd,
                cwd=folder / "workspace",
                stdout=out,
                stderr=err,
                input=prompt.encode(),
                timeout=300,
                check=False,
            )
            status = result.returncode
        except subprocess.TimeoutExpired:
            status = "timeout"
    h.put(
        folder / "exit.json",
        {
            "elapsed": round(time.monotonic() - then, 3),
            "status": status,
            "args": h.digest(cmd),
        },
    )


def verify(folder, prompt, replies):
    logs = h.get(folder / "exit.json")
    if (
        h.get(folder / "input.json")
        != {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"}
        or h.get(folder / "replies.json") != replies
        or h.get(folder / "schema.json") != task.SHAPE
        or h.digest(args_for(folder)) != logs["args"]
    ):
        raise ValueError("session inputs changed")
    events = (folder / "events.jsonl").read_bytes()
    if logs["status"] == "timeout":
        return None, {
            "events": sha(folder / "events.jsonl"),
            "usage": {},
            "status": "timeout",
        }
    usage = [
        e["usage"]
        for line in events.splitlines()
        if (e := json.loads(line)).get("type") == "turn.completed"
    ]
    used = (
        cost({"usage": usage[0], "seconds": logs["elapsed"]}) if len(usage) == 1 else {}
    )
    proof = {
        "events": sha(folder / "events.jsonl"),
        "usage": used,
        "status": logs["status"],
    }
    if logs["status"] != 0:
        return None, proof
    try:
        decoded = h.decode(events, folder, True)
    except (ValueError, KeyError, TypeError):
        return None, proof
    reads = decoded["reads"]
    calls = []
    finished = 0
    for line in events.splitlines():
        ev = json.loads(line)
        item = ev.get("item", {})
        if ev.get("type") != "item.completed":
            continue
        if item.get("type") == "mcp_tool_call":
            if finished:
                return None, proof
            calls.append(item)
        if item.get("type") == "agent_message" and item.get("phase") in (
            None,
            "final_answer",
        ):
            finished += 1
    if finished != 1 or len(calls) != 2 or len(reads) != 2:
        return None, proof
    for n, (record, expected, invocation) in enumerate(
        zip(reads, replies, calls, strict=True), 1
    ):
        args = invocation["arguments"]
        if not restart_receipt.validate(args, expected["ticket"], n):
            return None, proof
        text = restart_receipt.text_for(replies, args)
        if record != {
            "issued": n,
            "arguments": args,
            "ok": True,
            "text": text,
        }:
            raise ValueError("archive and transcript disagree")
        if invocation["result"]["content"] != [{"type": "text", "text": text}]:
            raise ValueError("wrong evidence delivery")
    final = decoded["result"]
    if not task.valid(final):
        return None, proof
    return (reads[0]["arguments"], reads[1]["arguments"], final), proof


def execute(root, audit=True):
    root = root.resolve()
    jobs = task.assignments()
    samples = task.data()
    if not audit:
        root.mkdir(exist_ok=True, parents=True)
    sources = [
        READER,
        FIXED,
        Path(__file__),
        Path(h.__file__),
        restart_owner_trial.LEDGER,
        *[
            Path(source.__file__)
            for source in (restart_bounds, restart_owner_trial, restart_owner_views)
        ],
    ]
    plan = {
        "model": h.EXECUTOR,
        "effort": "high",
        "hashes": {p.name: sha(p) for p in sources},
        "assignments": jobs,
    }
    seal(root / "plan.json", plan, audit)
    path = root / "tickets.json"
    if not path.exists() and not audit:
        h.put(path, [[secrets.token_hex(8), secrets.token_hex(8)] for _ in jobs])
    keys = h.get(path)
    if (
        len(keys) != len(jobs)
        or any(len(k) != 2 for k in keys)
        or len({s for k in keys for s in k}) != 2 * len(jobs)
    ):
        raise ValueError("ticket list corrupted")

    def one(n):
        job = jobs[n]
        folder = root / f"slot-{n + 1:02d}"
        query, replies = task.inputs(samples[job["batch"]], job, keys[n])
        if not audit and not folder.exists():
            run(folder, query, replies)
        received, proof = verify(folder, query, replies)
        record = {
            **job,
            **task.commitments(received),
            **{
                k: proof["usage"].get(k, 0)
                for k in ("tokens", "cached", "output", "seconds")
            },
            "digest": proof["events"],
        }
        seal(folder / "record.json", record, audit)
        if not audit:
            print(
                n + 1,
                "verified" if received else "invalid",
                proof["status"],
                flush=True,
            )
        return record

    rows = []
    started = time.monotonic()
    for i in range(0, len(jobs), 2):
        if not audit and (
            time.monotonic() - started > 2400
            or sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
            >= 76_000_000
        ):
            raise RuntimeError("handoff budget reached")
        rows.extend(pairwise(one, (i, i + 1)))
        if not audit and any(
            not x["tokens"] and not y["tokens"] for x, y in itertools.pairwise(rows)
        ):
            raise RuntimeError("consecutive missing CLI completions")
    seal(root / "all.json", rows, audit)
    task.summarize(rows)
    return rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument(
        "--run",
        action="store_true",
        help="Run missing sessions. Default only checks existing data.",
    )
    p.add_argument("--emit", action="store_true", help="Print verified public ledger.")
    args = p.parse_args()
    if args.emit and args.run:
        p.error("audit separately before export")
    rows = execute(args.root, not args.run)
    print(
        json.dumps(
            rows if args.emit else task.summarize(rows), sort_keys=True, indent=2
        )
    )


if __name__ == "__main__":
    main()
