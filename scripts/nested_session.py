"""Record two in-session commitments before asking for retrospective attribution."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import subprocess
import sys
import time
from pathlib import Path

from scripts import harness_session as h
from scripts import nested_decisions as task
from scripts.harness_probe import cost
from scripts.harness_transfer import pairwise
from scripts.p0_step_trial import seal
from triage import nested_receipt

READER = Path(nested_receipt.__file__).resolve()
FIXED = Path(task.__file__).resolve()
SEED = 571228


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def order():
    pairs = [(i, arm) for arm in ("bound", "unbound") for i in range(1, 9)]
    random.Random(SEED).shuffle(pairs)
    return pairs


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
    except (ValueError, KeyError):
        return None, proof
    reads = decoded["reads"]
    calls = []
    finished = False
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
            finished = True
    if len(calls) != 2 or len(reads) != 2:
        return None, proof
    for n, (record, expected, invocation) in enumerate(
        zip(reads, replies, calls, strict=True), 1
    ):
        args = invocation["arguments"]
        if not nested_receipt.validate(args, expected["ticket"], n):
            return None, proof
        if record != {
            "issued": n,
            "arguments": args,
            "ok": True,
            "text": expected["text"],
        }:
            raise ValueError("archive and transcript disagree")
        if invocation["result"]["content"] != [
            {"type": "text", "text": expected["text"]}
        ]:
            raise ValueError("wrong evidence delivery")
    final = decoded["result"]
    if (
        set(final) != set(task.SHAPE["required"])
        or not all(type(final[t]) is bool for t in "abc")
        or final["stage"] not in ("0", "1", "2")
        or not all(final[k] in task.OPTIONS for k in task.KEYS)
        or type(final["reason"]) is not str
        or not final["reason"].strip()
    ):
        return None, proof
    return (*[task.codes(row["arguments"]) for row in reads], final), proof


def execute(root, audit):
    root = root.resolve()
    data = task.material()
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    plan = {
        "model": h.EXECUTOR,
        "effort": "high",
        "script": [sha(s) for s in (READER, FIXED, Path(__file__), Path(h.__file__))],
        "tasks": [
            [i, arm, h.digest(data[i, arm]), task.reference(*data[i, arm])]
            for i, arm in order()
        ],
    }
    seal(root / "plan.json", plan, audit)
    key_path = root / "tickets.json"
    if not key_path.exists() and not audit:
        h.put(key_path, [[task.ticket(), task.ticket()] for _ in plan["tasks"]])
    keys = h.get(key_path)
    if len(keys) != 16 or len({s for pair in keys for s in pair}) != 32:
        raise ValueError("invalid ticket generation")

    def one(n):
        i, arm, _, refs = plan["tasks"][n]
        folder = root / f"slot-{n + 1:02}"
        prompt, replies = task.make_request(*data[i, arm], keys[n])
        if not folder.exists() and not audit:
            run(folder, prompt, replies)
        given, proof = verify(folder, prompt, replies)
        result = (
            task.grade(*given, refs)
            if given
            else dict.fromkeys(
                ("first", "second", "review", "early", "fields", "stage", "marked"),
                "invalid",
            )
        )
        record = {
            "request": i,
            "link": arm,
            "view1": refs[0],
            "view2": refs[1],
            **result,
            "tokens": proof["usage"].get("tokens", ""),
            "output": proof["usage"].get("output", ""),
            "seconds": proof["usage"].get("seconds", ""),
            "digest": proof["events"],
        }
        seal(folder / "record.json", record, audit)
        if not audit:
            print(
                n + 1, "verified" if given else "invalid", proof["status"], flush=True
            )
        return record

    rows = []
    for i in range(0, 16, 2):
        group = pairwise(one, (i, i + 1))
        rows.extend(group)
        if not audit and all(not row["tokens"] for row in group):
            raise RuntimeError(
                "missing CLI completions, review local logs before continuing"
            )
    seal(root / "all.json", rows, audit)
    return sorted(rows, key=lambda r: (r["request"], r["link"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    rows = execute(args.root, not args.run)
    if not args.run:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


if __name__ == "__main__":
    main()
